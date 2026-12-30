//! Windows Media Audio Lossless: every bit back, in 16 or 24 bits. What could not be predicted is
//! stored with Rice codes. The prediction is made by filters that learn as they go, first within the
//! channel and then between the channels.
use super::aac::Speaker;
use super::bits::Bits;
use super::mp2::Format;
use super::wmapro::{frame_bits, speakers};
use crate::demux::windows::Wave;

const CHANNELS: usize = 8;
/// More audio than this from a single packet means a damaged packet.
const MOST: usize = 1 << 22;
/// A frame never spans more packets than this.
const SPANNED: u32 = 64;
/// This many samples pass before a filter moves its memory back.
const ROOM: usize = 1024;
/// How much a filter changes for the latest sample. Double after a restart.
const SPEED: i16 = 8;

/// Predicts the next sample from the previous ones in the same channel.
struct Filter {
    order: usize,
    shift: u32,
    weights: Vec<i16>,
    /// The latest sample first, from `at`.
    past: Vec<i32>,
    /// Which direction each sample was in, times how much it may change its weight.
    turns: Vec<i16>,
    at: usize,
}

impl Filter {
    fn new(order: usize, shift: u32) -> Self {
        Self { order, shift, weights: vec![0; order], past: vec![0; order + ROOM], turns: vec![0; order + ROOM], at: ROOM }
    }

    /// After the tile with the restart the old samples also change half as much. In 16 bits this only
    /// applies to the remainder when the tile is not a multiple of the filter. That is what FFmpeg does,
    /// and it was found by measuring.
    fn calm(&mut self, length: usize, depth: u32) {
        let count = if depth == 16 { (length - 1) % self.order + 1 } else { self.order };
        self.turns[self.at..self.at + count].iter_mut().for_each(|t| *t >>= 1);
    }

    /// Turns residuals into audio.
    fn run(&mut self, values: &mut [i32], speed: i16, limit: i32) {
        let order = self.order;
        for value in values {
            let rest = *value;
            let guess = guess(&self.weights, &self.past[self.at..self.at + order], 0, self.shift);
            *value = rest.wrapping_add(guess);
            turn(&mut self.weights, &self.turns[self.at..self.at + order], rest);
            if self.at == 0 {
                self.past.copy_within(..order, ROOM);
                self.turns.copy_within(..order, ROOM);
                self.at = ROOM;
            }
            self.at -= 1;
            self.past[self.at] = (*value).clamp(-limit, limit - 1);
            self.turns[self.at] = value.signum() as i16 * speed;
            // Older samples change less.
            self.turns[self.at + order / 16] >>= 2;
            self.turns[self.at + order / 8] >>= 1;
        }
    }
}

fn guess(weights: &[i16], past: &[i32], more: i32, shift: u32) -> i32 {
    let sum = weights.iter().zip(past).fold(more, |sum, (&w, &p)| sum.wrapping_add(i32::from(w).wrapping_mul(p)));
    sum.wrapping_add(1 << shift >> 1) >> shift
}

/// Changes the weights in the direction that would have given a smaller residual.
fn turn(weights: &mut [i16], turns: &[i16], rest: i32) {
    match rest.signum() {
        1 => weights.iter_mut().zip(turns).for_each(|(w, t)| *w = w.wrapping_add(*t)),
        -1 => weights.iter_mut().zip(turns).for_each(|(w, t)| *w = w.wrapping_sub(*t)),
        _ => {}
    }
}

/// Predicts a channel from the previous samples of all channels, and from those at the same sample
/// that are already done.
struct Across {
    shift: u32,
    /// This many values from the past: the order times the channels.
    span: usize,
    /// `span` for each channel, and then one row for each channel for the same sample.
    weights: Vec<i16>,
    now: Vec<i16>,
    past: Vec<i32>,
    turns: Vec<i16>,
    at: usize,
}

impl Across {
    /// `values` has `frame` values for each channel. Only those in `coded` are recomputed.
    fn run(&mut self, values: &mut [i32], frame: usize, part: std::ops::Range<usize>, coded: u32, limit: i32) {
        let channels = values.len() / frame;
        let span = self.span;
        for n in part {
            let mut now = [0i32; CHANNELS];
            let mut signs = [0i16; CHANNELS];
            for c in (0..channels).filter(|c| coded >> c & 1 != 0) {
                let value = &mut values[c * frame + n];
                let rest = *value;
                let weights = &mut self.weights[c * span..][..span];
                let own = &mut self.now[c * channels..][..c];
                let same = own.iter().zip(&now).fold(0i32, |sum, (&w, &v)| sum.wrapping_add(i32::from(w).wrapping_mul(v)));
                *value = rest.wrapping_add(guess(weights, &self.past[self.at..self.at + span], same, self.shift));
                turn(weights, &self.turns[self.at..self.at + span], rest);
                turn(own, &signs, rest);
                now[c] = *value;
                signs[c] = value.signum() as i16;
            }
            if self.at < channels {
                self.past.copy_within(self.at..self.at + span, ROOM);
                self.turns.copy_within(self.at..self.at + span, ROOM);
                self.at = ROOM;
            }
            self.at -= channels;
            for c in 0..channels {
                self.past[self.at + c] = now[c].clamp(-limit, limit - 1);
                self.turns[self.at + c] = signs[c];
            }
        }
    }
}

/// Everything stated in a tile where it is possible to start.
struct Start {
    /// The last step: each sample gets a part of the previous ones added.
    echo: Vec<i32>,
    echo_shift: u32,
    /// Two channels as mid and difference.
    mixed: bool,
    across: Option<Across>,
    filters: Vec<Vec<Filter>>,
    /// How fast the average for the Rice codes changes.
    pace: u32,
    step: i32,
}

/// A tile that is read but not computed. The values are in `Decoder::values`.
struct Tile {
    length: usize,
    start: Option<Box<Start>>,
    /// The values are the audio as it is.
    raw: bool,
    coded: u32,
    /// This many zeros at the end of each value.
    padding: u32,
}

/// Why a frame could not be read.
enum Lost {
    /// There may be more in the next packet.
    Short,
    Damaged,
    /// After a seek nothing can be read until the next restart.
    Waiting,
}

struct Frame {
    tiles: Vec<Tile>,
    first: usize,
    last: usize,
    averages: [u64; CHANNELS],
    pace: u32,
    mixed: bool,
    ready: bool,
}

pub struct Decoder {
    pub format: Format,
    speakers: Vec<Speaker>,
    depth: u32,
    block: usize,
    width: u32,
    /// Samples in a frame, and how many halvings the shortest tile is.
    frame: usize,
    halvings: u32,
    prefixed: bool,
    dimmed: bool,
    /// One more flag in each tile.
    newer: bool,
    /// The latest restart. Before there is one nothing can be computed.
    start: Option<Box<Start>>,
    averages: [u64; CHANNELS],
    echoes: Vec<[i32; 16]>,
    values: Vec<i32>,
    held: Vec<u8>,
    held_bits: usize,
    number: Option<u32>,
    /// This many packets in a row that were only a continuation.
    spanned: u32,
    pub damaged: u64,
}

impl Decoder {
    /// `private` is a whole WAVEFORMATEX.
    pub fn new(private: &[u8]) -> Result<Self, String> {
        let wave = Wave::parse(private).ok_or("WMA Lossless lacks its description")?;
        let extra = private.get(18..).filter(|e| e.len() >= 16).ok_or("WMA Lossless lacks its description")?;
        let word = |at: usize| u16::from_le_bytes([extra[at], extra[at + 1]]);
        let (channels, rate) = (wave.info.channels as usize, wave.info.rate as usize);
        let (depth, flags) = (u32::from(word(0)), word(14));
        let mask = u32::from(word(2)) | u32::from(word(4)) << 16;
        if !(1..=CHANNELS).contains(&channels) || !(4000..=192_000).contains(&rate) || !matches!(depth, 16 | 24) {
            return Err(format!("WMA Lossless with {channels} channels at {rate} Hz and {depth} bits is not supported"));
        }
        let bits = frame_bits(rate, flags);
        let halvings = u32::from(flags >> 3 & 7);
        if bits < halvings + 5 {
            return Err(format!("WMA Lossless with the flags {flags:#x} at {rate} Hz is not supported"));
        }
        let block = (wave.block as usize).max(2);
        let frame = 1 << bits;
        Ok(Self {
            format: Format { rate: rate as u32, channels },
            speakers: speakers(mask, channels),
            depth, block,
            width: block.ilog2() + 4,
            frame, halvings,
            prefixed: flags & 0x40 != 0,
            dimmed: flags & 0x80 != 0,
            newer: flags & 0x100 != 0,
            start: None, averages: [0; CHANNELS], echoes: vec![[0; 16]; channels], values: vec![0; frame * channels],
            held: Vec::new(), held_bits: 0, number: None, spanned: 0, damaged: 0,
        })
    }

    pub fn speakers(&self) -> &[Speaker] {
        &self.speakers
    }

    /// The next packet does not belong with the previous one. The audio is silent until the next restart.
    pub fn reset(&mut self) {
        self.lose();
        self.start = None;
    }

    fn lose(&mut self) {
        self.held.clear();
        self.held_bits = 0;
        self.number = None;
    }

    /// The frames that were completed, interleaved. A packet may be only a continuation.
    pub fn decode(&mut self, packet: &[u8]) -> Vec<f32> {
        let mut out = Vec::new();
        for packet in packet.chunks(self.block) {
            if self.packet(packet, &mut out).is_none() {
                self.damaged += 1;
                self.reset();
            }
        }
        out
    }

    fn packet(&mut self, packet: &[u8], out: &mut Vec<f32>) -> Option<()> {
        let mut bits = Bits::new(packet);
        let end = packet.len() * 8;
        let number = bits.take(4);
        bits.skip(2);
        let spill = bits.take(self.width) as usize;
        if self.number.is_some_and(|last| (last + 1) & 15 != number) {
            // Some packet in between is missing. Then nothing is right until the next restart.
            self.damaged += 1;
            self.reset();
        }
        self.number = Some(number);
        if spill > bits.left() {
            if self.held_bits == 0 {
                // After a seek it belongs to something that has not been read.
                return self.start.is_none().then_some(());
            }
            self.hold(&mut bits, end)?;
            // The last packet of the file also says when the frame ends in it.
            self.spanned += 1;
            let held = std::mem::take(&mut self.held);
            match self.frame(&held, 0, out) {
                Ok(_) => self.held_bits = 0,
                Err(Lost::Short) if self.spanned < SPANNED => self.held = held,
                Err(lost) => {
                    self.held_bits = 0;
                    self.broken(lost, out);
                }
            }
            return Some(());
        }
        self.spanned = 0;
        let first = bits.at + spill;
        if self.held_bits > 0 {
            self.hold(&mut bits, first)?;
            let held = std::mem::take(&mut self.held);
            self.held_bits = 0;
            // Here it should be whole.
            if let Err(lost) = self.frame(&held, 0, out) {
                self.broken(lost, out);
            }
            self.held = held;
            self.held.clear();
        }
        bits.at = first;
        while out.len() <= MOST {
            match self.frame(packet, bits.at, out) {
                Ok((next, more)) => {
                    bits.at = next;
                    if !more {
                        return Some(());
                    }
                }
                Err(Lost::Short) => return self.hold(&mut bits, end),
                Err(lost) => {
                    // Where the next one starts cannot be known.
                    self.broken(lost, out);
                    return Some(());
                }
            }
        }
        None
    }

    /// Saves the bits up to `end`.
    fn hold(&mut self, bits: &mut Bits, end: usize) -> Option<()> {
        // No frame needs more than twice the values as they are.
        if self.held_bits + end - bits.at > 2 * self.values.len() * self.depth as usize + (1 << 17) {
            return None;
        }
        while bits.at < end {
            let free = 8 - self.held_bits % 8;
            let count = free.min(end - bits.at);
            if free == 8 {
                self.held.push(0);
            }
            let part = (bits.take(count as u32) << (free - count)) as u8;
            *self.held.last_mut()? |= part;
            self.held_bits += count;
        }
        Some(())
    }

    /// A damaged frame is silent, and so is everything after it until the next restart.
    fn broken(&mut self, lost: Lost, out: &mut Vec<f32>) {
        self.damaged += u64::from(!matches!(lost, Lost::Waiting));
        self.start = None;
        out.resize(out.len() + self.values.len(), 0.0);
    }

    /// Reads the whole frame before anything is computed, because the continuation may be in the next
    /// packet. Gives where it ended and whether another one follows.
    fn frame(&mut self, data: &[u8], from: usize, out: &mut Vec<f32>) -> Result<(usize, bool), Lost> {
        let mut bits = Bits::new(data);
        bits.at = from;
        let length = if self.prefixed { bits.take(self.width) as usize } else { 0 };
        let mut values = std::mem::take(&mut self.values);
        let read = self.read(&mut bits, &mut values);
        let more = bits.flag();
        let result = match read {
            _ if bits.overrun() => Err(Lost::Short),
            None if self.start.is_none() => Err(Lost::Waiting),
            None => Err(Lost::Damaged),
            Some(frame) => {
                self.play(frame, &mut values, out);
                Ok((if length > 0 { bits.at.max(from + length) } else { bits.at }, more))
            }
        };
        self.values = values;
        result
    }

    fn read(&self, bits: &mut Bits, values: &mut [i32]) -> Option<Frame> {
        let lengths = self.tiles(bits)?;
        if self.dimmed {
            // How much to attenuate for anyone who wants more even audio.
            bits.skip(8);
        }
        let mut trim = [0; 2];
        if bits.flag() {
            for part in &mut trim {
                if bits.flag() {
                    *part = bits.take(self.frame.ilog2() + 1) as usize;
                }
            }
        }
        let mut frame = Frame {
            tiles: Vec::with_capacity(lengths.len()),
            first: trim[0].min(self.frame), last: 0, averages: self.averages,
            pace: self.start.as_ref().map_or(0, |s| s.pace), mixed: self.start.as_ref().is_some_and(|s| s.mixed), ready: self.start.is_some(),
        };
        frame.last = self.frame - trim[1].min(self.frame - frame.first);
        let mut at = 0;
        for length in lengths {
            let tile = self.tile(bits, &mut frame, values, at..at + length).filter(|_| !bits.overrun())?;
            frame.tiles.push(tile);
            at += length;
        }
        Some(frame)
    }

    /// How the frame is split. All channels must be split alike: something else can be expressed, but
    /// does not occur in any tested file.
    fn tiles(&self, bits: &mut Bits) -> Option<Vec<usize>> {
        let same = bits.flag();
        let shortest = self.frame >> self.halvings;
        let channels = self.format.channels as u32;
        let (mut out, mut left) = (Vec::new(), self.frame);
        while left > 0 {
            let last = left == shortest;
            if self.halvings > 0 && !same && channels > 1 && !last && bits.take(channels) != (1 << channels) - 1 {
                return None;
            }
            let length = if last { left } else { (bits.take(self.halvings) as usize + 1) * shortest };
            left = left.checked_sub(length)?;
            out.push(length);
        }
        Some(out)
    }

    fn tile(&self, bits: &mut Bits, frame: &mut Frame, values: &mut [i32], part: std::ops::Range<usize>) -> Option<Tile> {
        let channels = self.format.channels;
        let start = if bits.flag() { Some(Box::new(self.start(bits)?)) } else { None };
        if let Some(start) = &start {
            (frame.pace, frame.mixed, frame.ready) = (start.pace, start.mixed, true);
            frame.averages = [0; CHANNELS];
        }
        let length = part.len();
        let mut tile = Tile { length, start, raw: bits.flag(), coded: 0, padding: 0 };
        let row = |c: usize| c * self.frame + part.start..c * self.frame + part.end;
        if tile.raw {
            tile.padding = if bits.flag() { bits.take(5) } else { 0 };
            let depth = self.depth.checked_sub(tile.padding).filter(|&d| d > 0)?;
            for c in 0..channels {
                values[row(c)].iter_mut().for_each(|v| *v = bits.signed(depth));
            }
            return Some(tile);
        }
        if !frame.ready {
            // How long the codes are depends on what came before.
            return None;
        }
        for c in 0..channels {
            tile.coded |= u32::from(bits.flag()) << c;
        }
        if self.newer && bits.flag() {
            // One more filter, which FFmpeg does not compute either. The audio would then be wrong.
            return None;
        }
        tile.padding = if bits.flag() { bits.take(5) } else { 0 };
        if tile.padding > self.depth {
            return None;
        }
        for c in 0..channels {
            let values = &mut values[row(c)];
            if tile.coded >> c & 1 == 0 {
                values.fill(0);
                continue;
            }
            if bits.flag() {
                // Where the sound strikes. FFmpeg does not use it.
                bits.skip(length.ilog2() as usize);
            }
            let mut values = values.iter_mut();
            if tile.start.is_some() {
                frame.averages[c] = u64::from(bits.take(self.depth)) << (frame.pace + 1);
                *values.next()? = bits.signed(self.depth + u32::from(frame.mixed));
            }
            rests(bits, &mut frame.averages[c], frame.pace, values)?;
        }
        Some(tile)
    }

    /// What is stated at a restart.
    fn start(&self, bits: &mut Bits) -> Option<Start> {
        let channels = self.format.channels;
        if bits.flag() {
            // Arithmetic coding. No file with it is known, and FFmpeg does not support it.
            return None;
        }
        let [echo, mixed, across] = std::array::from_fn(|_| bits.flag());
        let (mut echoes, mut echo_shift) = (Vec::new(), 0);
        if echo {
            let order = bits.take(4) + 1;
            echo_shift = bits.take(4);
            echoes = (0..order).map(|_| bits.take(echo_shift) as i32 + 1).collect();
        }
        let across = across.then(|| {
            let span = (bits.take(4) as usize + 1) * 2 * channels;
            let shift = bits.take(4);
            let mut out = Across {
                shift, span, weights: vec![0; span * channels], now: vec![0; channels * channels],
                past: vec![0; span + ROOM], turns: vec![0; span + ROOM], at: ROOM,
            };
            if bits.flag() {
                let wide = bits.take(bit_length(shift)) + 2;
                out.weights.iter_mut().for_each(|w| *w = bits.take(wide) as i16);
                for c in 0..channels {
                    out.now[c * channels..][..c].iter_mut().for_each(|w| *w = bits.take(wide) as i16);
                }
            }
            out
        });
        let told = bits.flag();
        let mut filters = Vec::with_capacity(channels);
        for _ in 0..channels {
            let count = bits.take(3) as usize + 1;
            let orders: Vec<usize> = (0..count).map(|_| (bits.take(7) as usize + 1) * 8).collect();
            if orders.iter().any(|&o| o > 256) || bits.overrun() {
                return None;
            }
            let mut own: Vec<Filter> = orders.into_iter().map(|order| Filter::new(order, bits.take(4))).collect();
            for filter in own.iter_mut().filter(|_| told) {
                let count = bits.take(filter.order.next_power_of_two().ilog2()) as usize + 1;
                let wide = bits.take(bit_length(filter.shift));
                let up = filter.shift.saturating_sub(wide);
                filter.weights.get_mut(..count)?.iter_mut().for_each(|w| *w = (bits.take(wide + 2) << up) as i16);
            }
            filters.push(own);
        }
        let pace = bits.take(3);
        Some(Start { echo: echoes, echo_shift, mixed, across, filters, pace, step: bits.take(8) as i32 + 1 })
    }

    /// Computes audio from a frame that has been read.
    fn play(&mut self, frame: Frame, values: &mut [i32], out: &mut Vec<f32>) {
        let channels = self.format.channels;
        let limit = 1i32 << (self.depth - 1);
        let mut at = 0;
        for tile in frame.tiles {
            let part = at..at + tile.length;
            at += tile.length;
            let row = |c: usize| c * self.frame + part.start..c * self.frame + part.end;
            let speed = if tile.start.is_some() { 2 * SPEED } else { SPEED };
            if tile.start.is_some() {
                self.start = tile.start;
                self.echoes.fill([0; 16]);
            }
            let left = 32 - self.depth;
            if tile.raw {
                for c in 0..channels {
                    values[row(c)].iter_mut().for_each(|v| *v <<= tile.padding);
                }
            } else if let Some(start) = &mut self.start {
                for c in (0..channels).filter(|c| tile.coded >> c & 1 != 0) {
                    for filter in start.filters[c].iter_mut().rev() {
                        filter.run(&mut values[row(c)], speed, limit);
                    }
                }
                if let Some(across) = &mut start.across {
                    across.run(values, self.frame, part.clone(), tile.coded, limit);
                }
                if start.mixed && channels == 2 {
                    let (left, right) = values.split_at_mut(self.frame);
                    for (a, b) in left[part.clone()].iter_mut().zip(&mut right[part.clone()]) {
                        *a = a.wrapping_sub(*b >> 1);
                        *b = b.wrapping_add(*a);
                    }
                }
                for c in 0..channels {
                    let values = &mut values[row(c)];
                    if !start.echo.is_empty() {
                        echo(&start.echo, start.echo_shift, &mut self.echoes[c], values);
                    }
                    let scale = |v: i32| v.wrapping_mul(start.step).wrapping_shl(tile.padding) << left >> left;
                    values.iter_mut().for_each(|v| *v = scale(*v));
                }
            } else {
                // After a seek nothing can be computed until the next restart.
                (0..channels).for_each(|c| values[row(c)].fill(0));
            }
            if speed != SPEED
                && let Some(start) = &mut self.start
            {
                start.filters.iter_mut().flatten().for_each(|f| f.calm(tile.length, self.depth));
            }
        }
        self.averages = frame.averages;
        let from = out.len();
        let scale = 1.0 / limit as f32;
        out.resize(from + (frame.last - frame.first) * channels, 0.0);
        for (c, values) in values.chunks_exact(self.frame).enumerate() {
            let own = out[from..].iter_mut().skip(c).step_by(channels);
            own.zip(&values[frame.first..frame.last]).for_each(|(o, &v)| *o = v as f32 * scale);
        }
    }
}

fn bit_length(value: u32) -> u32 {
    32 - value.leading_zeros()
}

/// Each sample gets a part of the previous ones in the same channel added.
fn echo(weights: &[i32], shift: u32, past: &mut [i32; 16], values: &mut [i32]) {
    for value in values {
        let sum = weights.iter().zip(&*past).fold(0i32, |sum, (w, p)| sum.wrapping_add(w.wrapping_mul(*p)));
        *value = value.wrapping_add(sum >> shift);
        past.copy_within(..15, 1);
        past[0] = *value;
    }
}

/// Rice codes whose length follows the average of what has come.
fn rests<'a>(bits: &mut Bits, average: &mut u64, pace: u32, values: impl Iterator<Item = &'a mut i32>) -> Option<()> {
    for value in values {
        let mean = (*average + (1 << pace)) >> (pace + 1);
        let wide = mean.max(1).next_power_of_two().ilog2();
        let mut high = bits.peek32().leading_ones();
        if high == 32 {
            // So many ones that the rest is given as a number.
            bits.skip(32);
            loop {
                let more = bits.peek32().leading_ones();
                bits.skip(more as usize);
                high += more;
                if more < 32 {
                    break;
                }
            }
            bits.skip(1);
            let size = bits.take(5) + 1;
            high = high.wrapping_add(bits.take(size));
        } else {
            bits.skip(high as usize + 1);
        }
        if wide > 31 || bits.overrun() {
            return None;
        }
        let number = high << wide | bits.take(wide);
        *value = (number >> 1) as i32 ^ -((number & 1) as i32);
        *average = *average + u64::from(number) - (*average >> pace);
    }
    Some(())
}
