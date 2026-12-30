//! Writes random but valid AAC frames, for what no encoder does, and
//! compares audio.
use crate::common::ffmpeg;
use dopeplayer::audio::aac::huffman::Canonical;
use dopeplayer::audio::aac::{Decoder, Format, Framing, tables};
use std::sync::OnceLock;

pub struct Random(pub u32);

impl Random {
    pub fn below(&mut self, limit: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        (self.0 >> 4) as usize % limit
    }

    pub fn one_in(&mut self, count: usize) -> bool {
        self.below(count) == 0
    }
}

#[derive(Default, Clone)]
pub struct Writer {
    bits: Vec<bool>,
}

impl Writer {
    pub fn put(&mut self, value: usize, size: u32) {
        self.bits.extend((0..size).rev().map(|i| value >> i & 1 == 1));
    }

    pub fn len(&self) -> usize {
        self.bits.len()
    }

    pub fn add(&mut self, other: &Writer) {
        self.bits.extend(&other.bits);
    }

    pub fn align(&mut self) {
        self.bits.resize(self.bits.len().next_multiple_of(8), false);
    }

    pub fn bytes(&self) -> Vec<u8> {
        self.bits.chunks(8).map(|c| c.iter().enumerate().fold(0, |v, (i, &b)| v | u8::from(b) << (7 - i))).collect()
    }
}

/// The codewords for a codebook, with the value as index.
pub fn codes(book: &Canonical) -> Vec<(u32, usize)> {
    let mut codes = vec![(0, 0); book.order.len()];
    for (length, code, value) in book.codes() {
        codes[usize::from(value)] = (length, code as usize);
    }
    codes
}

fn spectrum() -> &'static Vec<Vec<(u32, usize)>> {
    static CODES: OnceLock<Vec<Vec<(u32, usize)>>> = OnceLock::new();
    CODES.get_or_init(|| tables::SPECTRUM.iter().map(codes).collect())
}

fn factor(out: &mut Writer, step: i32) {
    static CODES: OnceLock<Vec<(u32, usize)>> = OnceLock::new();
    let (size, code) = CODES.get_or_init(|| codes(&tables::SCALE_FACTORS))[(step + 60) as usize];
    out.put(code, size);
}

/// What may be chosen at random.
#[derive(Clone, Copy)]
pub struct Allow {
    pub noise: bool,
    pub tns: bool,
    /// Only the lowest bands, so that SBR has something above.
    pub bands: usize,
    /// Only long windows of the same shape, with audio in all bands.
    pub plain: bool,
}

pub const ALL: Allow = Allow { noise: false, tns: true, bands: 99, plain: false };

#[derive(Clone)]
struct Window {
    sequence: usize,
    shape: usize,
    bands: usize,
    groups: Vec<usize>,
}

/// The windows of a channel must follow each other in the right order.
#[derive(Default)]
pub struct Source {
    sequence: usize,
    noises: usize,
}

impl Source {
    fn window(&mut self, random: &mut Random, rate_index: usize, allow: Allow) -> Window {
        self.sequence = match self.sequence {
            0 | 3 => usize::from(random.one_in(4)),
            1 => 2,
            _ => 2 + usize::from(random.one_in(2)),
        };
        if allow.plain {
            self.sequence = 0;
        }
        let short = self.sequence == 2;
        let all = tables::bands(rate_index, short).0.len() - 1;
        let bands = if allow.plain { all } else { random.below(all + 1) }.min(allow.bands);
        let mut groups = vec![1];
        for _ in 1..if short { 8 } else { 1 } {
            if random.one_in(2) { groups.push(1) } else { *groups.last_mut().unwrap() += 1 }
        }
        Window { sequence: self.sequence, shape: if allow.plain { 0 } else { random.below(2) }, bands, groups }
    }

    /// individual_channel_stream.
    fn channel(&mut self, random: &mut Random, rate: usize, allow: Allow, shared: Option<&Window>, intensity: bool) -> Writer {
        let mut out = Writer::default();
        let own = if shared.is_none() { Some(self.window(random, rate, allow)) } else { None };
        let window = own.as_ref().or(shared).unwrap();
        let mut at = 80 + random.below(60) as i32;
        out.put(at as usize, 8);
        if own.is_some() {
            put_window(&mut out, window);
        }
        let short = window.sequence == 2;
        let mut books = Vec::new();
        for _ in &window.groups {
            let mut row = Vec::new();
            while row.len() < window.bands {
                let book = match random.below(16) {
                    _ if allow.plain => 1 + random.below(10),
                    12 => 0,
                    13 if !allow.noise => 11,
                    14 | 15 if !intensity => 9,
                    book => book,
                };
                let length = random.below((window.bands - row.len()).min(40)) + 1;
                out.put(book, 4);
                let (size, full) = if short { (3, 7) } else { (5, 31) };
                (0..length / full).for_each(|_| out.put(full, size));
                out.put(length % full, size);
                row.resize(row.len() + length, book);
            }
            books.push(row);
        }
        let (mut noise, mut position, mut first) = (at - 90, 0, true);
        for &book in books.iter().flatten() {
            match book {
                0 => {}
                13 => {
                    self.noises += 1;
                    let next = 20 + random.below(30) as i32;
                    if std::mem::take(&mut first) {
                        out.put((next - noise + 256) as usize, 9);
                    } else {
                        factor(&mut out, next - noise);
                    }
                    noise = next;
                }
                14 | 15 => {
                    let next = random.below(41) as i32 - 20;
                    factor(&mut out, next - position);
                    position = next;
                }
                _ => {
                    let next = if allow.plain { 110 + random.below(16) } else { 80 + random.below(61) } as i32;
                    factor(&mut out, next - at);
                    at = next;
                }
            }
        }
        let offsets = tables::bands(rate, short).0;
        // The pulses must land in bands that are actually sent.
        let pulses = !short && window.bands > 8 && books[0].iter().all(|b| (1..12).contains(b));
        out.put(usize::from(pulses), 1);
        if pulses {
            out.put(3, 2);
            out.put(random.below(2), 6);
            (0..4).for_each(|_| out.put(random.below(8) << 4 | random.below(16), 9));
        }
        let tns = allow.tns && random.one_in(3);
        out.put(usize::from(tns), 1);
        if tns {
            for _ in 0..if short { 8 } else { 1 } {
                let count = random.below(if short { 2 } else { 4 });
                out.put(count, if short { 1 } else { 2 });
                let fine = random.below(2);
                if count > 0 {
                    out.put(fine, 1);
                }
                for _ in 0..count {
                    let (length, order) = if short { (4, 3) } else { (6, 5) };
                    out.put(random.below(1 << length), length);
                    let filters = random.below(if short { 8 } else { 13 });
                    out.put(filters, order);
                    if filters > 0 {
                        out.put(random.below(2), 1);
                        let compress = random.below(2);
                        out.put(compress, 1);
                        let size = 3 + fine - compress;
                        // Long filters with large numbers amplify rounding errors
                        // a thousandfold, in all decoders. They only get small ones.
                        for _ in 0..filters {
                            let value = if filters < 3 { random.below(1 << size) } else { random.below(4).wrapping_sub(2) };
                            out.put(value & ((1 << size) - 1), size as u32);
                        }
                    }
                }
            }
        }
        out.put(0, 1);
        for (row, &count) in books.iter().zip(&window.groups) {
            for (band, &book) in row.iter().enumerate() {
                let width = count * usize::from(offsets[band + 1] - offsets[band]);
                if (1..12).contains(&book) {
                    put_levels(&mut out, random, book, width);
                }
            }
        }
        out
    }

    pub fn single(&mut self, random: &mut Random, rate: usize, allow: Allow) -> Writer {
        self.channel(random, rate, allow, None, false)
    }

    pub fn pair(&mut self, other: &mut Source, random: &mut Random, rate: usize, allow: Allow) -> Writer {
        let mut out = Writer::default();
        // A shared window only works when both are at the same place in the sequence.
        let shared = self.sequence == other.sequence && !random.one_in(4);
        out.put(usize::from(shared), 1);
        let mode = random.below(3);
        if shared {
            let window = self.window(random, rate, allow);
            other.sequence = self.sequence;
            put_window(&mut out, &window);
            // When all bands are coupled at once FFmpeg flips the sign of bands with
            // direction. Neither the standard nor FAAD2 does that, so it is not compared.
            out.put(mode, 2);
            if mode == 1 {
                (0..window.bands * window.groups.len()).for_each(|_| out.put(random.below(2), 1));
            }
            out.add(&self.channel(random, rate, allow, Some(&window), false));
            out.add(&other.channel(random, rate, allow, Some(&window), mode < 2));
        } else {
            out.add(&self.channel(random, rate, allow, None, false));
            out.add(&other.channel(random, rate, allow, None, false));
        }
        out
    }
}

/// A coupled element, and the same thing that can be computed without coupling.
pub struct Coupled {
    pub element: Writer,
    /// The audio that is added, as an ordinary element.
    pub alone: Writer,
    /// How much of it goes into left and right.
    pub gains: [f32; 2],
}

impl Source {
    /// Couples to the pair `target`.
    pub fn coupling(&mut self, random: &mut Random, rate: usize, allow: Allow, target: usize) -> Coupled {
        let mut out = Writer::default();
        let independent = !allow.plain;
        out.put(usize::from(independent), 1);
        out.put(0, 3);
        out.put(1, 1);
        out.put(target, 4);
        let sides = random.below(4);
        out.put(sides, 2);
        out.put(if independent { 1 } else { random.below(2) }, 1);
        let signed = random.below(2);
        out.put(signed, 1);
        let scale = random.below(4);
        out.put(scale, 2);
        let window = self.window(random, rate, allow);
        let mut alone = Writer::default();
        alone.put(120, 8);
        put_window(&mut alone, &window);
        // Only one codebook, so that the bands are easy to count.
        for _ in window.groups.iter().filter(|_| window.bands > 0) {
            alone.put(9, 4);
            let (size, full) = if window.sequence == 2 { (3, 7) } else { (5, 31) };
            (0..window.bands / full).for_each(|_| alone.put(full, size));
            alone.put(window.bands % full, size);
        }
        let cells = window.bands * window.groups.len();
        (0..cells).for_each(|_| factor(&mut alone, random.below(3) as i32 - 1));
        alone.put(0, 3);
        let offsets = tables::bands(rate, window.sequence == 2).0;
        for &count in &window.groups {
            put_levels(&mut alone, random, 9, count * usize::from(offsets[window.bands]));
        }
        out.add(&alone);
        let mut gains = [[1.0, 1.0], [0.0, 1.0], [1.0, 0.0], [1.0, 1.0]][sides];
        if sides == 3 {
            let step = random.below(17) as i32 - 8;
            let common = independent || random.one_in(2);
            if !independent {
                out.put(usize::from(common), 1);
            }
            factor(&mut out, step);
            if !common {
                (1..cells).for_each(|_| factor(&mut out, 0));
            }
            let (sign, size) = if signed == 1 { ([1.0, -1.0][(step & 1) as usize], step >> 1) } else { (1.0, step) };
            gains[1] = sign * (-(size as f32) * [0.125, 0.25, 0.5, 1.0][scale]).exp2();
        }
        Coupled { element: out, alone, gains }
    }
}

/// program_config_element without a number in front. The lists are (pair, number).
pub fn layout(rate: usize, parts: [&[(bool, usize)]; 3], lfe: &[usize], coupled: &[usize]) -> Writer {
    let mut out = Writer::default();
    out.put(1, 2);
    out.put(rate, 4);
    parts.iter().for_each(|p| out.put(p.len(), 4));
    out.put(lfe.len(), 2);
    out.put(0, 3);
    out.put(coupled.len(), 4);
    out.put(0, 3);
    for &(pair, tag) in parts.into_iter().flatten() {
        out.put(usize::from(pair) << 4 | tag, 5);
    }
    lfe.iter().for_each(|&tag| out.put(tag, 4));
    coupled.iter().for_each(|&tag| out.put(tag, 5));
    out
}

fn put_window(out: &mut Writer, window: &Window) {
    out.put(0, 1);
    out.put(window.sequence, 2);
    out.put(window.shape, 1);
    if window.sequence == 2 {
        out.put(window.bands, 4);
        for (at, &count) in window.groups.iter().enumerate() {
            if at > 0 {
                out.put(0, 1);
            }
            (1..count).for_each(|_| out.put(1, 1));
        }
    } else {
        out.put(window.bands, 6);
        out.put(0, 1);
    }
}

fn put_levels(out: &mut Writer, random: &mut Random, book: usize, width: usize) {
    let codes = &spectrum()[book - 1];
    let (count, base, signed) = match book {
        1 | 2 => (4, 3, true),
        3 | 4 => (4, 3, false),
        5 | 6 => (2, 9, true),
        7 | 8 => (2, 8, false),
        9 | 10 => (2, 13, false),
        _ => (2, 17, false),
    };
    for _ in 0..width / count {
        // All codewords equally often, even those that never pay off.
        let value = random.below(codes.len());
        out.put(codes[value].1, codes[value].0);
        if signed {
            continue;
        }
        let digits: Vec<usize> = (0..count).rev().map(|i| value / usize::pow(base, i as u32) % base).collect();
        digits.iter().filter(|&&d| d > 0).for_each(|_| out.put(random.below(2), 1));
        if book == 11 {
            for _ in digits.iter().filter(|&&d| d == 16) {
                let size = 4 + random.below(9) as u32;
                out.put((1 << (size - 4)) - 1, size - 4);
                out.put(0, 1);
                out.put(random.below(1 << size), size);
            }
        }
    }
}

/// Ends a frame and puts ADTS around it.
pub fn adts(rate: usize, channels: usize, crc: bool, blocks: &[Writer]) -> Vec<u8> {
    let mut body = Vec::new();
    let count = blocks.len();
    if crc {
        body.extend(vec![0x55; 2 * count]);
    }
    for block in blocks {
        let mut block = block.clone();
        block.put(7, 3);
        body.extend(block.bytes());
        if crc && count > 1 {
            body.extend([0x55; 2]);
        }
    }
    let mut out = Writer::default();
    out.put(0xfff, 12);
    out.put(usize::from(!crc), 4);
    out.put(1, 2);
    out.put(rate, 4);
    out.put(channels, 4);
    out.put(0, 4);
    out.put(body.len() + 7, 13);
    out.put(0x7ff, 11);
    out.put(count - 1, 2);
    let mut out = out.bytes();
    out.extend(body);
    out
}

/// Puts LATM and LOAS around frames, with a chosen AudioSpecificConfig.
pub fn loas(config: &Writer, frames: &[Writer]) -> Vec<u8> {
    let mut out = Vec::new();
    for frame in frames {
        let mut body = Writer::default();
        body.put(0b001, 3);
        body.put(0, 13);
        body.add(config);
        body.put(0xff, 11);
        body.put(0, 2);
        let mut frame = frame.clone();
        frame.put(7, 3);
        frame.align();
        let size = frame.len() / 8;
        (0..size / 255).for_each(|_| body.put(255, 8));
        body.put(size % 255, 8);
        body.add(&frame);
        body.align();
        let mut head = Writer::default();
        head.put(0x2b7, 11);
        head.put(body.len() / 8, 13);
        head.add(&body);
        out.extend(head.bytes());
    }
    out
}

pub fn reference(stream: &[u8], format: &str) -> Vec<f32> {
    ffmpeg(&["-f", format, "-i", "pipe:0", "-f", "f32le"], stream)
        .chunks_exact(4)
        .map(|b| f32::from_le_bytes(b.try_into().unwrap()))
        .collect()
}

pub struct Played {
    pub format: Option<Format>,
    pub pcm: Vec<f32>,
    pub decoder: Decoder,
}

pub fn play(stream: &[u8], framing: Framing, chunk: usize) -> Played {
    let mut decoder = Decoder::new(framing);
    let (mut format, mut pcm) = (None, Vec::new());
    let mut take = |decoder: &mut Decoder, end| {
        while let Some((f, samples)) = decoder.next_frame(end) {
            format = Some(f);
            pcm.extend(samples);
        }
    };
    for part in stream.chunks(chunk) {
        decoder.push(part);
        take(&mut decoder, false);
    }
    take(&mut decoder, true);
    Played { format, pcm, decoder }
}

pub fn worst(ours: &[f32], theirs: &[f32]) -> f32 {
    ours.iter().zip(theirs).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max)
}

/// The largest difference in proportion to how loud the audio is at that moment.
pub fn worst_relative(ours: &[f32], theirs: &[f32], channels: usize) -> f32 {
    let size = 1024 * channels;
    let frames = ours.chunks(size).zip(theirs.chunks(size));
    frames.map(|(a, b)| worst(a, b) / b.iter().fold(1e-9, |m: f32, v| m.max(v.abs()))).fold(0.0, f32::max)
}

pub fn energy(pcm: &[f32], channel: usize, channels: usize) -> f64 {
    pcm[channel..].iter().step_by(channels).map(|v| f64::from(v * v)).sum()
}

/// The ADTS frames in a stream, without their headers.
pub fn frames(stream: &[u8]) -> Vec<&[u8]> {
    let (mut at, mut frames) = (0, Vec::new());
    while at < stream.len() {
        let size = usize::from(stream[at + 3] & 3) << 11 | usize::from(stream[at + 4]) << 3 | usize::from(stream[at + 5] >> 5);
        frames.push(&stream[at + 7..at + size]);
        at += size;
    }
    frames
}
