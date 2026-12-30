//! Windows Media Audio Professional: up to eight channels, 96 kHz and 24 bits. A frame is split into
//! tiles of different lengths, separately in each channel. Channels with the same tiles can be mixed
//! with a matrix, and the strength is given band by band.
mod tables;

use super::aac::Speaker;
use super::bits::{Bits, Codes};
use super::dct::Dct4;
use super::mp2::Format;
use crate::demux::windows::Wave;
use std::array::from_fn;
use std::f32::consts::PI;
use std::sync::LazyLock;
use tables::{END, ESCAPE};

/// The boundaries between the bands of hearing, in hertz. The last ones are above Zwicker's.
const EDGES: [usize; 28] = [
    100, 200, 300, 400, 510, 630, 770, 920, 1080, 1270, 1480, 1720, 2000, 2320, 2700, 3150, 3700, 4400, 5300, 6400, 7700, 9500, 12000, 15500,
    20675, 28575, 41375, 63875,
];
const CHANNELS: usize = 8;
/// The shortest tile is 64 samples.
const SHORTEST: u32 = 6;
/// More audio than this from a single packet means a damaged packet.
const MOST: usize = 1 << 22;

static CODES: LazyLock<All> = LazyLock::new(|| {
    let ordered = |lengths: &mut dyn Iterator<Item = (u16, u8)>| {
        let mut next = 0u32;
        let codes = lengths.map(|(value, length)| {
            let code = next >> (24 - length);
            next += 1 << (24 - length);
            (value, code, length)
        });
        Codes::new(&codes.collect::<Vec<_>>())
    };
    let plain = |table: &[(u8, u16)]| ordered(&mut table.iter().map(|&(length, value)| (value, length)));
    let placed = |table: &[(u8, u16, u16)]| ordered(&mut table.iter().zip(0..).map(|(&(length, ..), n)| (n, length)));
    All {
        four: plain(tables::FOUR),
        two: plain(tables::TWO),
        one: plain(tables::ONE),
        first_scales: plain(tables::FIRST_SCALES),
        more_scales: placed(tables::MORE_SCALES),
        runs: [placed(tables::SPARSE), placed(tables::LESS_SPARSE)],
    }
});

struct All {
    four: Codes,
    two: Codes,
    one: Codes,
    first_scales: Codes,
    more_scales: Codes,
    runs: [Codes; 2],
}

/// What depends on how long a tile is.
struct Size {
    bits: u32,
    /// Where each band starts, and the end.
    edges: Vec<usize>,
    transform: Dct4,
    /// The rising half of the window.
    slope: Vec<f32>,
}

#[derive(Default)]
struct Channel {
    /// The lengths of the tiles in the frame, as steps in `sizes`, and which one is next.
    tiles: Vec<usize>,
    tile: usize,
    /// How far into the frame it has come.
    at: usize,
    /// The strength as last given in the frame, for tiles of that length.
    told: Vec<i32>,
    told_size: usize,
    /// The strength in this tile, and how many decibels a step is.
    scales: Vec<i32>,
    step: i32,
    /// The audio that is half finished. What comes out starts first, and the frame half a frame in.
    wave: Vec<f32>,
    /// The length of the tile before, in steps in `sizes`.
    before: usize,
}

/// Channels mixed together in a tile.
struct Group {
    members: Vec<usize>,
    /// One row for each output channel. None when they are separate.
    matrix: Option<Vec<f32>>,
    /// Which bands it applies to, one bit for each.
    bands: u32,
}

pub struct Decoder {
    pub format: Format,
    speakers: Vec<Speaker>,
    /// The length of the packets in bytes, and how many bits the length of a frame is given with.
    block: usize,
    width: u32,
    /// The frame has its length first, and a strength for anyone who wants to attenuate.
    prefixed: bool,
    dimmed: bool,
    /// The whole frame first.
    sizes: Vec<Size>,
    channels: Vec<Channel>,
    /// The scale for the integers, which follows from how many bits the original had.
    scale: f32,
    /// The beginning of a frame that continues in the next packet, and how many bits it is.
    held: Vec<u8>,
    held_bits: usize,
    /// The number of the packet.
    number: Option<u32>,
    spectra: [Vec<f32>; CHANNELS],
    pub damaged: u64,
}

impl Decoder {
    /// `private` is a whole WAVEFORMATEX.
    pub fn new(private: &[u8]) -> Result<Self, String> {
        let wave = Wave::parse(private).ok_or("WMA Pro lacks its description")?;
        let extra = private.get(18..).filter(|e| e.len() >= 16).ok_or("WMA Pro lacks its description")?;
        let word = |at: usize| u16::from_le_bytes([extra[at], extra[at + 1]]);
        let (channels, rate) = (wave.info.channels as usize, wave.info.rate as usize);
        let (depth, flags) = (word(0), word(14));
        let mask = u32::from(word(2)) | u32::from(word(4)) << 16;
        if !(1..=CHANNELS).contains(&channels) || !(4000..=192_000).contains(&rate) || !(1..=32).contains(&depth) {
            return Err(format!("WMA Pro with {channels} channels at {rate} Hz and {depth} bits is not supported"));
        }
        let frame_bits = frame_bits(rate, flags);
        let halvings = u32::from(flags >> 3 & 7);
        if frame_bits > 13 || halvings > 5 || frame_bits < halvings + SHORTEST {
            return Err(format!("WMA Pro with the flags {flags:#x} at {rate} Hz is not supported"));
        }
        let sizes: Vec<Size> = (0..=halvings).map(|n| Size::new(frame_bits - n, rate)).collect();
        let frame = 1usize << frame_bits;
        let block = (wave.block as usize).max(2);
        Ok(Self {
            format: Format { rate: rate as u32, channels },
            speakers: speakers(mask, channels), block,
            width: block.ilog2() + 4,
            prefixed: flags & 0x40 != 0,
            dimmed: flags & 0x80 != 0,
            sizes,
            channels: (0..channels).map(|_| Channel { wave: vec![0.0; 2 * frame], ..Channel::default() }).collect(),
            // 90 decibels for 16 bits, and full scale is one.
            scale: 10f32.powf(4.5 * f32::from(depth) / 16.0) / (depth as f32 - 1.0).exp2(),
            held: Vec::new(), held_bits: 0, number: None, spectra: Default::default(), damaged: 0,
        })
    }

    pub fn speakers(&self) -> &[Speaker] {
        &self.speakers
    }

    /// The next packet does not belong with the previous one.
    pub fn reset(&mut self) {
        self.lose();
        for channel in &mut self.channels {
            channel.wave.fill(0.0);
            channel.before = 0;
        }
    }

    fn lose(&mut self) {
        self.held.clear();
        self.held_bits = 0;
        self.number = None;
    }

    /// The frames that were completed, interleaved. A packet may be only a continuation.
    pub fn decode(&mut self, packet: &[u8]) -> Vec<f32> {
        let mut out = Vec::new();
        // A container can put several in one, and all are equally long.
        for packet in packet.chunks(self.block) {
            if self.packet(packet, &mut out).is_none() {
                self.damaged += 1;
                self.lose();
            }
        }
        out
    }

    fn packet(&mut self, packet: &[u8], out: &mut Vec<f32>) -> Option<()> {
        let mut bits = Bits::new(packet);
        let end = packet.len() * 8;
        let number = bits.take(4);
        // Always one and zero. What they say is not known.
        bits.skip(2);
        let spill = bits.take(self.width) as usize;
        if self.number.is_some_and(|last| (last + 1) & 15 != number) && self.held_bits > 0 {
            // Some packet in between is missing, and the frame with it.
            self.damaged += 1;
            self.held_bits = 0;
            self.held.clear();
        }
        self.number = Some(number);
        if spill > bits.left() {
            if self.held_bits == 0 {
                return None;
            }
            // Only a continuation. The last packet of the file says so also when the frame ends in it.
            self.hold(&mut bits, end)?;
            if self.prefixed && Bits::new(&self.held).take(self.width) as usize <= self.held_bits {
                let held = std::mem::take(&mut self.held);
                self.held_bits = 0;
                self.frame(&held, 0, out);
            }
            return Some(());
        }
        let first = bits.at + spill;
        if self.held_bits > 0 {
            self.hold(&mut bits, first)?;
            let held = std::mem::take(&mut self.held);
            self.held_bits = 0;
            self.frame(&held, 0, out);
            self.held = held;
            self.held.clear();
        }
        bits.at = first;
        while bits.at < end {
            if out.len() > MOST {
                return None;
            }
            if !self.prefixed {
                // Without a length the only way to know where the frame ends is to read it.
                let (next, more) = self.frame(packet, bits.at, out)?;
                bits.at = next;
                if !more {
                    break;
                }
                continue;
            }
            let from = bits.at;
            let length = bits.take(self.width) as usize;
            bits.at = from;
            if end - from < self.width as usize || from + length > end {
                self.hold(&mut bits, end)?;
                break;
            }
            if length <= self.width as usize {
                // The packet is padded with zeros.
                return (length == 0).then_some(());
            }
            self.frame(packet, from, out);
            bits.at = from + length;
            let last = from + length - 1;
            if packet[last / 8] >> (7 - last % 8) & 1 == 0 {
                break;
            }
        }
        Some(())
    }

    /// Saves the bits up to `end`.
    fn hold(&mut self, bits: &mut Bits, end: usize) -> Option<()> {
        // A frame cannot be longer than the longest that can be expressed.
        if self.held_bits + end - bits.at > 2 << self.width {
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

    /// Reads a frame and gives the audio, also when something in it was damaged: then it is silent where
    /// it ended. Gives where it ended and whether another one follows.
    fn frame(&mut self, data: &[u8], from: usize, out: &mut Vec<f32>) -> Option<(usize, bool)> {
        let mut bits = Bits::new(data);
        bits.at = from;
        let frame = 1usize << self.sizes[0].bits;
        let told = self.prefixed.then(|| from + bits.take(self.width) as usize);
        for channel in &mut self.channels {
            (channel.tile, channel.at) = (0, 0);
            channel.tiles.clear();
            channel.told.clear();
        }
        let trim = self.tiles(&mut bits).filter(|_| !bits.overrun() && told.is_none_or(|end| bits.at < end));
        let whole = trim.is_some() && self.play(&mut bits, told);
        let after = bits.at;
        let more = bits.flag();
        let whole = whole && !bits.overrun() && told.is_none_or(|end| bits.at <= end);
        if !whole {
            self.damaged += 1;
            // What was not read is silent, and the audio before it fades out.
            for c in 0..self.channels.len() {
                let mut left = frame - self.channels[c].at;
                while left > 0 {
                    // All tiles are powers of two of the shortest.
                    let size = (0..self.sizes.len()).find(|&n| 1 << self.sizes[n].bits <= left).unwrap_or(self.sizes.len() - 1);
                    left = left.saturating_sub(1 << self.sizes[size].bits);
                    self.overlap(c, size, false);
                }
            }
        }

        let channels = self.channels.len();
        let [first, last] = if whole { trim.unwrap_or([0; 2]) } else { [0; 2] };
        let first = first.min(frame);
        let last = frame - last.min(frame - first);
        let start = out.len();
        out.resize(start + (last - first) * channels, 0.0);
        for (c, channel) in self.channels.iter_mut().enumerate() {
            out[start..].iter_mut().skip(c).step_by(channels).zip(&channel.wave[first..last]).for_each(|(o, &v)| *o = v);
            channel.wave.copy_within(frame.., 0);
            channel.wave[frame..].fill(0.0);
        }
        (whole || told.is_some()).then_some((after + 1, more))
    }

    /// How the frame is split, and how much to remove at the start and the end.
    fn tiles(&mut self, bits: &mut Bits) -> Option<[usize; 2]> {
        let frame = 1usize << self.sizes[0].bits;
        let halvings = self.sizes.len() as u32 - 1;
        let shortest = frame >> halvings;
        // `at` is how far each channel has been split.
        let mut at = [0; CHANNELS];
        let at = &mut at[..self.channels.len()];
        let same = halvings == 0 || bits.flag();
        loop {
            let from = *at.iter().min()?;
            if from == frame {
                break;
            }
            if bits.overrun() {
                return None;
            }
            let next = at.iter().filter(|&&a| a == from).count();
            let chosen: [bool; CHANNELS] = from_fn(|c| at.get(c) == Some(&from) && (same || next == 1 || frame - from == shortest || bits.flag()));
            let size = if frame - from == shortest {
                halvings
            } else if halvings.is_power_of_two() {
                // The whole frame, or how many times it is halved.
                if bits.flag() { 1 + bits.take(halvings.ilog2()) } else { 0 }
            } else {
                bits.take(halvings.ilog2() + 1)
            };
            if size > halvings {
                return None;
            }
            for (c, a) in at.iter_mut().enumerate().filter(|a| chosen[a.0]) {
                *a += frame >> size;
                if *a > frame {
                    return None;
                }
                self.channels[c].tiles.push(size as usize);
            }
        }
        if at.len() > 1 && bits.flag() && bits.flag() {
            // A matrix for those with fewer speakers than channels. We have our own.
            bits.skip(4 * at.len() * at.len());
        }
        if self.dimmed {
            // How much to attenuate for anyone who wants more even audio.
            bits.skip(8);
        }
        let mut trim = [0; 2];
        if bits.flag() {
            for part in &mut trim {
                if bits.flag() {
                    *part = bits.take(self.sizes[0].bits + 1) as usize;
                }
            }
        }
        Some(trim)
    }

    /// All tiles in the frame. False when something could not be read.
    fn play(&mut self, bits: &mut Bits, end: Option<usize>) -> bool {
        let frame = 1usize << self.sizes[0].bits;
        loop {
            // The channel that has come the shortest way, and those that have identical tiles there.
            let Some(at) = self.channels.iter().map(|c| c.at).min().filter(|&at| at < frame) else { return true };
            let next = |c: &Channel| c.tiles.get(c.tile).copied().filter(|_| c.at == at);
            let Some(size) = self.channels.iter().find_map(next) else { return false };
            let members: Vec<usize> = (0..self.channels.len()).filter(|&c| next(&self.channels[c]) == Some(size)).collect();
            let mut spectra = std::mem::take(&mut self.spectra);
            let read = self.tile(bits, size, &members, &mut spectra).filter(|_| !bits.overrun() && end.is_none_or(|e| bits.at < e));
            self.spectra = spectra;
            let Some(heard) = read else { return false };
            for &c in &members {
                self.overlap(c, size, heard);
            }
        }
    }

    /// One tile in the channels `members`. False when it is silent.
    fn tile(&mut self, bits: &mut Bits, size: usize, members: &[usize], spectra: &mut [Vec<f32>; CHANNELS]) -> Option<bool> {
        let length_bits = self.sizes[size].bits;
        let length = 1usize << length_bits;
        let bands = self.sizes[size].edges.len() - 1;
        if bits.flag() {
            // Something that came later, or padding.
            let mut more = bits.take(2);
            if more == 0 {
                let wide = bits.take(4);
                more = bits.take(wide) + 1;
            }
            bits.skip(more as usize);
        }
        if bits.flag() {
            return None;
        }
        let groups = if self.channels.len() > 1 { self.groups(bits, members, bands)? } else { Vec::new() };
        let coded: Vec<bool> = members.iter().map(|_| bits.flag()).collect();
        if !coded.contains(&true) {
            return Some(false);
        }

        // How many values are given four by four. Otherwise until they become sparse.
        let mut dense = vec![None; members.len()];
        if bits.flag() {
            for count in &mut dense {
                *count = Some(bits.take(length_bits - 1) as usize * 4).filter(|&n| n <= length);
                (*count)?;
            }
        }
        let mut level = bits.signed(6);
        if level == 31 || level == -32 {
            loop {
                let more = bits.take(5) as i32;
                level += if level < 0 { -more } else { more };
                if more != 31 {
                    break;
                }
            }
        }
        let mut levels = vec![level; members.len()];
        if members.len() > 1 {
            let wide = bits.take(3);
            for level in &mut levels {
                if bits.flag() {
                    *level += 1 + bits.take(wide) as i32;
                }
            }
        }
        for &c in members {
            self.scales(bits, c, size)?;
        }
        for (n, &c) in members.iter().enumerate() {
            let spectrum = &mut spectra[c];
            spectrum.clear();
            spectrum.resize(length, 0.0);
            if coded[n] {
                numbers(bits, dense[n], spectrum)?;
            }
        }

        let edges = &self.sizes[size].edges;
        for group in &groups {
            self.mix(group, edges, spectra);
        }
        for (&c, level) in members.iter().zip(levels) {
            let channel = &self.channels[c];
            let strongest = channel.scales.iter().max()?;
            for (band, scale) in edges.windows(2).zip(&channel.scales) {
                let decibel = level - (strongest - scale) * channel.step;
                // An encoder never has steps this strong. Then it is a damaged packet.
                if decibel > 400 {
                    return None;
                }
                let gain = 10f32.powf(decibel as f32 * 0.05) * self.scale;
                spectra[c][band[0]..band[1]].iter_mut().for_each(|v| *v *= gain);
            }
            // Values this large do not occur in any audio, and the next step must cope with them.
            if !spectra[c].iter().all(|v| v.abs() < 1e9) {
                return None;
            }
        }
        Some(true)
    }

    /// Which channels are mixed with which.
    fn groups(&self, bits: &mut Bits, members: &[usize], bands: usize) -> Option<Vec<Group>> {
        if bits.flag() {
            return None;
        }
        let pair = self.channels.len() == 2;
        let mut left = members.to_vec();
        let mut groups = Vec::new();
        for _ in members {
            let mut chosen = Vec::new();
            if left.len() > 2 {
                left.retain(|&c| {
                    let own = bits.flag();
                    if own {
                        chosen.push(c);
                    }
                    !own
                });
            } else {
                chosen.append(&mut left);
            }
            let count = chosen.len();
            let matrix = match count {
                2 if bits.flag() => {
                    // There is one more, but what it means is not known.
                    if bits.flag() {
                        return None;
                    }
                    None
                }
                2 => {
                    let k = if pair { 1.0 } else { 181.0 / 256.0 };
                    Some(vec![k, -k, k, k])
                }
                3.. if bits.flag() => Some(if bits.flag() { turned(bits, count) } else { cosine(count) }),
                _ => None,
            };
            let mut on = u32::MAX;
            if matrix.is_some() && !bits.flag() {
                on = (0..bands).fold(0, |on, n| on | u32::from(bits.flag()) << n);
            }
            groups.push(Group { members: chosen, matrix, bands: on });
            if left.is_empty() {
                break;
            }
        }
        Some(groups)
    }

    fn mix(&self, group: &Group, edges: &[usize], spectra: &mut [Vec<f32>; CHANNELS]) {
        let Some(matrix) = &group.matrix else { return };
        let count = group.members.len();
        for (n, band) in edges.windows(2).enumerate() {
            if group.bands >> n & 1 == 0 {
                if self.channels.len() == 2 {
                    // The band is not mixed, but as strong as if it were.
                    for &c in &group.members {
                        spectra[c][band[0]..band[1]].iter_mut().for_each(|v| *v *= 181.0 / 128.0);
                    }
                }
                continue;
            }
            for at in band[0]..band[1] {
                let mut told = [0.0; CHANNELS];
                for (t, &c) in told.iter_mut().zip(&group.members) {
                    *t = spectra[c][at];
                }
                for (row, &c) in matrix.chunks_exact(count).zip(&group.members) {
                    spectra[c][at] = row.iter().zip(&told).map(|(m, t)| m * t).sum();
                }
            }
        }
    }

    /// The strength in each band. In the first tile of the frame it is always given. After that it can be
    /// as before, or change a little.
    fn scales(&mut self, bits: &mut Bits, c: usize, size: usize) -> Option<()> {
        let edges = &self.sizes[size].edges;
        let bands = edges.len() - 1;
        let channel = &mut self.channels[c];
        let changed = channel.tile == 0 || bits.flag();
        channel.scales.clear();
        if channel.told.is_empty() {
            // If nothing at all is given, everything is equally strong. FFmpeg then takes something from an
            // earlier frame.
            channel.scales.resize(bands, 0);
            if !changed {
                channel.step = 1;
                return Some(());
            }
            channel.step = bits.take(2) as i32 + 1;
            let mut last = 0;
            for scale in &mut channel.scales {
                last += i32::from(CODES.first_scales.take(bits)?) - 60;
                *scale = last;
            }
        } else {
            // The tile can have another length than the one the strength was given for. Then the band where the
            // middle of the new one lies applies.
            let old = &self.sizes[channel.told_size];
            for band in edges.windows(2) {
                let middle = ((band[0] + band[1] - 1) / 2) << old.bits >> self.sizes[size].bits;
                let from = old.edges[1..old.edges.len() - 1].partition_point(|&e| e <= middle);
                channel.scales.push(channel.told[from]);
            }
            if !changed {
                return Some(());
            }
            let mut at = 0;
            while at < bands {
                let (_, mut run, mut value) = tables::MORE_SCALES[usize::from(CODES.more_scales.take(bits)?)];
                if value == END {
                    break;
                }
                if value == ESCAPE {
                    value = bits.take(8) as u16;
                    run = bits.take(5) as u16;
                }
                at += usize::from(run);
                let scale = channel.scales.get_mut(at)?;
                *scale += if bits.flag() { i32::from(value) } else { -i32::from(value) };
                at += 1;
            }
        }
        channel.told.clone_from(&channel.scales);
        channel.told_size = size;
        Some(())
    }

    /// Transforms a tile to audio and lays it over the end of the previous one.
    fn overlap(&mut self, c: usize, size: usize, heard: bool) {
        let half_frame = 1usize << self.sizes[0].bits >> 1;
        let channel = &mut self.channels[c];
        let length = 1usize << self.sizes[size].bits;
        let from = half_frame + channel.at;
        // The shorter of the two decides how long the crossfade is.
        let shared = size.max(channel.before);
        let slope = &self.sizes[shared].slope;
        let over = slope.len();
        channel.wave[from - over / 2..from + over / 2].iter_mut().zip(slope.iter().rev()).for_each(|(v, s)| *v *= s);
        channel.wave[from + over / 2..].fill(0.0);
        if heard {
            let spectrum = &mut self.spectra[c][..length];
            self.sizes[size].transform.run(spectrum);
            let slope = &self.sizes[shared].slope;
            let half = length / 2;
            let edge = (length - over) / 2;
            let wave = &mut channel.wave[from - half..from + length + half];
            for (n, v) in wave[..length].iter_mut().enumerate().skip(edge) {
                let own = if n < half { spectrum[n + half] } else { -spectrum[length + half - 1 - n] };
                *v += own * slope.get(n - edge).unwrap_or(&1.0);
            }
            // The end is faded out when the next tile is known.
            for (n, v) in wave[length..].iter_mut().enumerate() {
                *v = if n < half { -spectrum[half - 1 - n] } else { -spectrum[n - half] };
            }
        }
        channel.before = size;
        channel.at += length;
        channel.tile += 1;
    }
}

/// The values in a tile: four by four, two by two or one by one, and when they become sparse how many
/// zeros there are in between.
fn numbers(bits: &mut Bits, dense: Option<usize>, out: &mut [f32]) -> Option<()> {
    let length = out.len();
    let sparse = usize::from(bits.flag());
    let sign = |bits: &mut Bits, value: u32| if bits.flag() { -(value as f32) } else { value as f32 };
    let mut at = 0;
    let mut zeros = 0;
    while at < dense.unwrap_or(length) {
        let mut values = [0; 4];
        match CODES.four.take(bits)? {
            ESCAPE => {
                for pair in values.chunks_exact_mut(2) {
                    match CODES.two.take(bits)? {
                        ESCAPE => {
                            for value in pair {
                                *value = match CODES.one.take(bits)? {
                                    ESCAPE => 100u32.checked_add(large(bits))?,
                                    value => value.into(),
                                };
                            }
                        }
                        both => pair.copy_from_slice(&[u32::from(both) >> 4, u32::from(both) & 15]),
                    }
                }
            }
            all => values = from_fn(|n| u32::from(all) >> (12 - 4 * n) & 15),
        }
        let mut thin = false;
        for (v, value) in out[at..].iter_mut().zip(values) {
            if value == 0 {
                zeros += 1;
                thin |= zeros > length >> 8;
            } else {
                *v = sign(bits, value);
                zeros = 0;
            }
        }
        at += 4;
        if thin && dense.is_none() {
            break;
        }
    }
    let table = [tables::SPARSE, tables::LESS_SPARSE][sparse];
    while at < length {
        let (_, run, value) = table[usize::from(CODES.runs[sparse].take(bits)?)];
        let (mut run, mut value) = (usize::from(run), u32::from(value));
        if value == END.into() {
            break;
        }
        if value == ESCAPE.into() {
            value = large(bits);
            run = match bits.flag() {
                false => 0,
                true if !bits.flag() => bits.take(2) as usize + 1,
                true if !bits.flag() => bits.take(length.ilog2()) as usize + 4,
                true => return None,
            };
        }
        at += run;
        *out.get_mut(at)? = sign(bits, value);
        at += 1;
    }
    Some(())
}

/// A value that does not fit in the tables, with as many bits as it needs.
fn large(bits: &mut Bits) -> u32 {
    let wide = match bits.peek32() >> 29 {
        0..4 => (1, 8),
        4..6 => (2, 16),
        6 => (3, 24),
        _ => (3, 31),
    };
    bits.skip(wide.0);
    bits.take(wide.1)
}

/// A matrix from angles: first the signs, and then one rotation for each pair of channels.
fn turned(bits: &mut Bits, count: usize) -> Vec<f32> {
    let angles: Vec<f32> = (0..count * (count - 1) / 2).map(|_| PI * (bits.take(6) as f32 - 32.0) / 64.0).collect();
    let mut out = vec![0.0; count * count];
    for n in 0..count {
        out[n * count + n] = if bits.flag() { 1.0 } else { -1.0 };
    }
    let pairs = (1..count).flat_map(|b| (0..b).map(move |a| (a, b)));
    for ((a, b), angle) in pairs.zip(angles) {
        let (sin, cos) = angle.sin_cos();
        for column in 0..count {
            let (x, y) = (out[a * count + column], out[b * count + column]);
            out[a * count + column] = cos * x + sin * y;
            out[b * count + column] = cos * y - sin * x;
        }
    }
    out
}

/// The ready-made matrix: a cosine transform, rounded to 256ths.
fn cosine(count: usize) -> Vec<f32> {
    let size = count as f32;
    (0..count)
        .flat_map(|row| (0..count).map(move |column| (row, column)))
        .map(|(row, column)| {
            // Three channels are left, right and center, and the center belongs in between.
            let place = if count == 3 { [0, 2, 1][row] } else { row } as f32;
            let level = if column == 0 { 1.0 / size } else { 2.0 / size }.sqrt();
            (level * ((2.0 * place + 1.0) * column as f32 * PI / (2.0 * size)).cos() * 256.0 + 0.5).floor() / 256.0
        })
        .collect()
}

/// How many samples a frame has, as a power of two.
pub(super) fn frame_bits(rate: usize, flags: u16) -> u32 {
    let bits = match rate {
        ..=16_000 => 9,
        ..=22_050 => 10,
        ..=48_000 => 11,
        ..=96_000 => 12,
        _ => 13,
    };
    match flags >> 1 & 3 {
        0 => bits,
        1 => bits + 1,
        2 => bits - 1,
        _ => bits - 2,
    }
}

/// The speakers that the bits in the mask stand for, in the same order as in WAV.
pub(super) fn speakers(mask: u32, channels: usize) -> Vec<Speaker> {
    use Speaker::*;
    const ORDER: [Speaker; 11] = [
        FrontLeft, FrontRight, FrontCenter, Lfe, BackLeft, BackRight, FrontLeftOfCenter, FrontRightOfCenter, BackCenter, SideLeft, SideRight,
    ];
    let own: Vec<Speaker> = ORDER.into_iter().enumerate().filter(|(n, _)| mask >> n & 1 != 0).map(|(_, s)| s).collect();
    if own.len() == channels { own } else { super::layout::wave(channels).to_vec() }
}

impl Size {
    fn new(bits: u32, rate: usize) -> Self {
        let length = 1usize << bits;
        let mut edges = vec![0];
        for hertz in EDGES {
            // Always multiples of four.
            let edge = (2 * length * hertz + 2 * rate) / (4 * rate) * 4;
            if edge >= length {
                break;
            }
            if edge > edges[edges.len() - 1] {
                edges.push(edge);
            }
        }
        edges.push(length);
        let slope = (0..length).map(|n| ((n as f32 + 0.5) * PI / (2 * length) as f32).sin()).collect();
        Self { bits, edges, transform: Dct4::new(length, 2.0 / length as f32), slope }
    }
}
