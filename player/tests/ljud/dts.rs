//! DTS against FFmpeg. Frames of our own have what FFmpeg's encoder does not do: all codebooks,
//! prediction, vectors, copied bands, sudden sounds and the extensions.
use crate::common::ffmpeg;
use crate::tools::*;
use dopeplayer::audio::{dts::Decoder, layout};
use tables::Code;

#[allow(dead_code)]
#[path = "../../src/audio/dts/tables.rs"]
mod tables;

const BOOKS: [(usize, usize); 10] =
    [(0, 1), (1, 3), (4, 3), (7, 3), (10, 3), (13, 7), (20, 7), (27, 7), (34, 7), (41, 7)];
const BLOCKS: [(usize, usize); 7] = [(3, 7), (5, 10), (7, 12), (9, 13), (13, 15), (17, 17), (25, 19)];

/// All channels in WAV order, the sample rate and how many frames were damaged.
fn ours(data: &[u8], chunk: usize) -> (Vec<f32>, u32, u64) {
    let (mut decoder, mut pcm, mut rate) = (Decoder::new(), Vec::new(), 0);
    let mut take = |decoder: &mut Decoder, end: bool| {
        while let Some(frame) = decoder.next_frame(end) {
            let (format, sound) = frame.unwrap();
            rate = format.rate;
            let order = layout::order(decoder.speakers());
            pcm.extend(sound.chunks(format.channels).flat_map(|f| order.iter().map(|&c| f[c]).collect::<Vec<_>>()));
        }
    };
    for part in data.chunks(chunk) {
        decoder.push(part);
        take(&mut decoder, false);
    }
    take(&mut decoder, true);
    (pcm, rate, decoder.damaged)
}

fn theirs(data: &[u8]) -> Vec<f32> {
    floats(&ffmpeg(&["-cpuflags", "0", "-flags2", "skip_manual", "-f", "dts", "-i", "pipe:0", "-c:a", "pcm_f32le", "-f", "f32le"], data))
}

fn crc(data: &[u8]) -> u64 {
    data.iter().fold(0xffff, |crc, &byte| {
        (0..8).fold(crc ^ u64::from(byte) << 8, |c, _| (c << 1 ^ if c >> 15 & 1 != 0 { 0x1021 } else { 0 }) & 0xffff)
    })
}

fn code(w: &mut Writer, book: Code, wanted: i32) {
    let mut at = 0u32;
    for &(value, size) in book {
        if i32::from(value) == wanted {
            return w.put(u64::from(at >> (32 - size)), size.into());
        }
        at = at.wrapping_add(1 << (32 - size));
    }
    panic!("{wanted} finns inte");
}

/// How a group of channels is to be coded, at random.
struct Set {
    channels: usize,
    active: Vec<usize>,
    vectors: Vec<usize>,
    /// The code for the channel to copy from, and its active bands.
    source: Vec<Option<(usize, usize)>>,
    transient: Vec<usize>,
    scales: Vec<usize>,
    allocation: Vec<usize>,
    select: Vec<[usize; 10]>,
}

impl Set {
    fn new(random: &mut Random, channels: usize, joint: bool) -> Self {
        let mut list = |from: usize, count: usize| -> Vec<usize> { (0..channels).map(|_| from + random.next() % count).collect() };
        let active = list(2, 31);
        let mut vectors = list(1, 32);
        vectors.iter_mut().zip(&active).for_each(|(v, a)| *v = (*v).min(*a));
        let mut source = vec![None; channels];
        if joint && channels > 1 {
            source[channels - 1] = Some((1, active[0]));
        }
        let (transient, scales, allocation) = (list(0, 4), list(0, 7), list(0, 7));
        let select = (0..channels).map(|_| std::array::from_fn(|n| random.next() % [2, 4, 4, 4, 4, 8, 8, 8, 8, 8][n])).collect();
        Self { channels, active, vectors, source, transient, scales, allocation, select }
    }

    fn header(&self, w: &mut Writer, random: &mut Random) {
        self.active.iter().for_each(|&v| w.put(v as u64 - 2, 5));
        self.vectors.iter().for_each(|&v| w.put(v as u64 - 1, 5));
        self.source.iter().for_each(|s| w.put(s.map_or(0, |s| s.0) as u64, 3));
        for (list, size) in [(&self.transient, 2), (&self.scales, 3), (&self.allocation, 3)] {
            list.iter().for_each(|&v| w.put(v as u64, size));
        }
        for n in 0..10 {
            self.select.iter().for_each(|s| w.put(s[n] as u64, [1, 2, 2, 2, 2, 3, 3, 3, 3, 3][n]));
        }
        for n in 0..10 {
            self.select.iter().filter(|s| s[n] < BOOKS[n].1).for_each(|_| w.put(random.next() as u64 % 4, 2));
        }
    }
}

/// Eight samples in a band, preferably small.
fn samples(w: &mut Writer, random: &mut Random, kind: usize, book: usize) {
    if kind <= 10 && book < BOOKS[kind - 1].1 {
        let codes = tables::SAMPLES[BOOKS[kind - 1].0 + book];
        (0..8).for_each(|_| code(w, codes, codes[random.next() % codes.len()].0.into()));
    } else if let Some(&(levels, size)) = BLOCKS.get(kind - 1) {
        (0..2).for_each(|_| w.put((random.next() % levels.pow(4)) as u64, size));
    } else {
        (0..8).for_each(|_| w.put(random.next() as u64, kind - 3));
    }
}

/// What applies to the whole frame.
struct Frame {
    slots: usize,
    dynamics: bool,
    crc: bool,
    checks: bool,
    bass: usize,
    rate: u64,
    /// Sum and difference instead of left and right, front and back.
    sums: u64,
    exact: bool,
    /// How many steps the strengths can vary above the lowest.
    loud: i32,
}

/// Strengths in steps of 2.2 dB, so low that nothing goes above full scale.
const LOWEST: i32 = 10;

/// A new strength. Those that are differences are kept near the middle.
fn scale(w: &mut Writer, random: &mut Random, kind: usize, last: &mut i32, most: i32) {
    match kind {
        5 => {
            *last = LOWEST + (random.next() as i32 & 0xffff) % most;
            w.put(*last as u64, 6);
        }
        6 => w.put((LOWEST * 2) as u64 + random.next() as u64 % (2 * most as u64), 7),
        _ => {
            let next = LOWEST + (random.next() as i32 & 0xffff) % most;
            code(w, tables::SCALES[kind], next - *last);
            *last = next;
        }
    }
}

/// A subframe. Returns where the strength changes in each band.
fn subframe(w: &mut Writer, random: &mut Random, frame: &Frame, set: &Set, parts: usize, core: bool) -> Vec<Vec<usize>> {
    let predicted: Vec<Vec<bool>> =
        set.active.iter().map(|&a| (0..a).map(|_| random.next().is_multiple_of(5)).collect()).collect();
    predicted.iter().flatten().for_each(|&p| w.put(p.into(), 1));
    predicted.iter().flatten().filter(|p| **p).for_each(|_| predictor(w, random));
    let mut kinds = Vec::new();
    for c in 0..set.channels {
        let list: Vec<usize> = (0..set.vectors[c])
            .map(|_| random.next() % match set.allocation[c] { 5 => 16, 6 => 27, _ => 13 })
            .collect();
        for &kind in &list {
            match set.allocation[c] {
                5 => w.put(kind as u64, 4),
                6 => w.put(kind as u64, 5),
                book => {
                    // The codebooks go from one to twelve.
                    code(w, tables::ALLOCATION[book], kind.max(1) as i32);
                }
            }
        }
        kinds.push(list.iter().map(|&k| if set.allocation[c] < 5 { k.max(1) } else { k }).collect::<Vec<_>>());
    }
    let mut late: Vec<Vec<usize>> = kinds.iter().map(|k| vec![0; k.len()]).collect();
    if parts > 1 {
        for (c, late) in late.iter_mut().enumerate() {
            for (late, _) in late.iter_mut().zip(&kinds[c]).filter(|(_, k)| **k > 0) {
                *late = random.next() % 4;
                code(w, tables::TRANSIENT[set.transient[c]], *late as i32);
            }
        }
    }
    for c in 0..set.channels {
        let mut last = 0;
        for n in 0..set.active[c] {
            let count = kinds[c].get(n).map_or(1, |&k| usize::from(k > 0) * (1 + usize::from(late[c][n] > 0)));
            (0..count).for_each(|_| scale(w, random, set.scales[c], &mut last, frame.loud));
        }
    }
    let books: Vec<Option<usize>> = set.source.iter().map(|s| s.map(|_| random.next() % 7)).collect();
    books.iter().flatten().for_each(|&b| w.put(b as u64, 3));
    for c in 0..set.channels {
        let (Some((_, end)), Some(book)) = (set.source[c], books[c]) else { continue };
        for _ in set.active[c]..end {
            let value = (random.next() & 0xffff) as i32 % 33 - 16;
            match book {
                5 => w.put((random.next() % 40) as u64, 6),
                6 => w.put((random.next() % 65) as u64, 7),
                _ => code(w, tables::SCALES[book], value),
            }
        }
    }
    if core && frame.dynamics {
        w.put(random.next() as u64, 8);
    }
    if frame.crc {
        w.put(0, 16);
    }
    for c in 0..set.channels {
        (set.vectors[c]..set.active[c]).for_each(|_| w.put(random.next() as u64, 10));
    }
    if core && frame.bass > 0 {
        (0..2 * frame.bass * parts).for_each(|_| w.put(random.next() as u64, 8));
        w.put(20 + random.next() as u64 % 60, 8);
    }
    for part in 0..parts {
        for c in 0..set.channels {
            for &kind in kinds[c].iter().filter(|k| **k > 0) {
                samples(w, random, kind, set.select[c].get(kind - 1).copied().unwrap_or(0));
            }
        }
        if part + 1 == parts || frame.checks {
            w.put(0xffff, 16);
        }
    }
    late
}

/// A prediction that does not grow too much if the same weights apply for long.
fn predictor(w: &mut Writer, random: &mut Random) {
    loop {
        let index = random.next() % 4096;
        let weights = tables::predictor(index);
        let mut past = [1.0f32, 0.0, 0.0, 0.0];
        let calm = (0..300).all(|_| {
            let next = past.iter().zip(weights).map(|(p, w)| p * w).sum();
            past = [next, past[0], past[1], past[2]];
            next.abs() < 3.0
        });
        if calm {
            return w.put(index as u64, 12);
        }
    }
}

fn zeros(w: &mut Writer, to: usize) {
    (w.bits..to).for_each(|_| w.put(0, 1));
}

fn align(w: &mut Writer, size: usize) {
    zeros(w, w.bits.next_multiple_of(size));
}

/// Replaces numbers that are already written.
fn change(w: &mut Writer, at: usize, value: u64, count: usize) {
    for n in 0..count {
        let mask = 0x80 >> ((at + n) % 8);
        w.data[(at + n) / 8] &= !mask;
        if value >> (count - 1 - n) & 1 != 0 {
            w.data[(at + n) / 8] |= mask;
        }
    }
}

/// The extensions a frame is to have.
#[derive(Clone, Copy, PartialEq, Debug)]
enum Extra {
    None,
    /// XCH: one more behind.
    Center,
    /// XXCH: two more.
    Pair,
    /// X96: bands up to double the sample rate.
    Wide,
    /// XBR: finer bands, in an extension substream.
    Finer,
}

/// A frame with random content. `keep` says whether it looks back at the previous one.
fn frame(random: &mut Random, frame: &Frame, arrangement: usize, keep: bool, extra: Extra) -> Vec<u8> {
    let channels = [1, 2, 2, 2, 2, 3, 3, 4, 4, 5][arrangement];
    let mut w = Writer::default();
    w.put(0x7ffe_8001, 32);
    w.put(0b1_11111, 6);
    w.put(frame.crc.into(), 1);
    w.put(frame.slots as u64 - 1, 7);
    let size = w.bits;
    w.put(0, 14);
    w.put(arrangement as u64, 6);
    w.put(frame.rate, 4);
    w.put(15, 5);
    w.put(0, 1);
    w.put(frame.dynamics.into(), 1);
    w.put(0, 3);
    w.put(match extra { Extra::Pair => 6, Extra::Wide => 2, _ => 0 }, 3);
    w.put(matches!(extra, Extra::Center | Extra::Pair | Extra::Wide).into(), 1);
    w.put(frame.checks.into(), 1);
    w.put(frame.bass as u64, 2);
    w.put(keep.into(), 1);
    if frame.crc {
        w.put(0, 16);
    }
    w.put(frame.exact.into(), 1);
    w.put(7, 4);
    w.put(0, 2);
    w.put(0b101, 3);
    w.put(frame.sums, 2);
    w.put(0, 4);
    let (mut parts, mut late) = (Vec::new(), Vec::new());
    while parts.iter().sum::<usize>() * 8 < frame.slots {
        parts.push((1 + random.next() % 4).min(frame.slots / 8 - parts.iter().sum::<usize>()));
    }
    let set = Set::new(random, channels, true);
    w.put(parts.len() as u64 - 1, 4);
    w.put(channels as u64 - 1, 3);
    set.header(&mut w, random);
    if frame.crc {
        w.put(0, 16);
    }
    for &part in &parts {
        w.put(part as u64 - 1, 2);
        w.put(0, 3);
        late.push(subframe(&mut w, random, frame, &set, part, true));
    }
    align(&mut w, 32);
    if extra == Extra::Wide {
        wide(&mut w, random, frame, channels, &parts);
    } else if matches!(extra, Extra::Center | Extra::Pair) {
        let start = w.bits;
        let count = if extra == Extra::Center { 1 } else { 2 };
        let mut more = Set::new(random, count, false);
        let mut sizes = (0, 0);
        if extra == Extra::Center {
            w.put(0x5a5a_5a5a, 32);
            sizes.0 = w.bits;
            w.put(0, 10);
            w.put(1, 4);
            w.put(0, 3);
            // Copies front left, which is the core's second channel.
            more.source[0] = Some((2, set.active[1]));
        } else {
            w.put(0x4700_4a03, 32);
            // Back right copies back left: two is the group's first.
            more.source[1] = Some((2, more.active[0]));
            let head = 32 + 6 + 1 + 5 + 2 + 14 + 9 + 4;
            let head = usize::div_ceil(head, 8) + 2;
            w.put(head as u64 - 1, 6);
            w.put(0, 1);
            w.put(8, 5);
            w.put(0, 2);
            sizes.0 = w.bits;
            w.put(0, 14);
            // The core's places: the center, the front and the sides.
            w.put(if frame.bass > 0 { 0b11_1111 } else { 0b1_1111 }, 9);
            w.put(0, 4);
            zeros(&mut w, start + 8 * head);
            sizes.1 = w.bits;
            // Where the group starts.
            let at = w.bits;
            let own = 7 + 3 + 3 + 1;
            let own: usize = own + 2 * (5 + 5 + 3 + 2 + 3 + 3 + 24);
            let rates: usize = more.select.iter().map(|s| (0..10).filter(|&n| s[n] < BOOKS[n].1).count() * 2).sum();
            let own = (own + rates).div_ceil(8) + 2;
            w.put(own as u64 - 1, 7);
            w.put(1, 3);
            w.put(0b110, 3);
            w.put(0, 1);
            more.header(&mut w, random);
            zeros(&mut w, at + 8 * own - 16);
            let sum = crc(&w.data[at / 8..]);
            w.put(sum, 16);
        }
        if extra == Extra::Center {
            more.header(&mut w, random);
            if frame.crc {
                w.put(0, 16);
            }
        }
        for &part in &parts {
            subframe(&mut w, random, frame, &more, part, false);
        }
        align(&mut w, 32);
        // XCH must be at least this long.
        zeros(&mut w, start + 96 * 8);
        let end = w.bits;
        if extra == Extra::Center {
            change(&mut w, sizes.0, (end - start) as u64 / 8, 10);
        } else {
            change(&mut w, sizes.0, (end - sizes.1) as u64 / 8 - 1, 14);
            let sum = crc(&w.data[start / 8 + 4..sizes.1 / 8 - 2]);
            change(&mut w, sizes.1 - 16, sum, 16);
        }
    }
    // There are no frames shorter than this.
    zeros(&mut w, 96 * 8);
    let length = w.data.len();
    assert!(length <= 1 << 14, "{length}");
    change(&mut w, size, length as u64 - 1, 14);
    if extra == Extra::Finer {
        let data = finer(random, frame, &set, &parts, &late);
        let speakers = [1, 2, 2, 2, 2, 3, 0x12, 0x13, 6, 7][arrangement] | if frame.bass > 0 { 8 } else { 0 };
        w.data.extend(substream(0x20, &data, channels + usize::from(frame.bass > 0), speakers, None));
    }
    w.data
}

/// Finer bands on top of the core's. `late` is where the core's strength changes.
fn finer(random: &mut Random, frame: &Frame, set: &Set, parts: &[usize], late: &[Vec<Vec<usize>>]) -> Vec<u8> {
    let transients = random.next().is_multiple_of(2);
    let active: Vec<usize> = (0..set.channels).map(|_| 1 + random.next() % 32).collect();
    let mut body = Writer::default();
    for (&count, late) in parts.iter().zip(late) {
        let sizes: Vec<usize> = (0..set.channels).map(|_| 2 + random.next() % 4).collect();
        sizes.iter().for_each(|&s| body.put(s as u64 - 2, 2));
        let kinds: Vec<Vec<usize>> = active.iter().zip(&sizes)
            .map(|(&a, &size)| (0..a).map(|_| random.next() % (1 << size).min(20)).collect()).collect();
        for (kinds, &size) in kinds.iter().zip(&sizes) {
            kinds.iter().for_each(|&k| body.put(k as u64, size));
        }
        (0..set.channels).for_each(|_| body.put(6, 3));
        let late = |c: usize, n: usize| transients && late[c].get(n).is_some_and(|&l| l > 0);
        for (c, kinds) in kinds.iter().enumerate() {
            for n in (0..kinds.len()).filter(|&n| kinds[n] > 0) {
                (0..1 + usize::from(late(c, n))).for_each(|_| body.put(5 + random.next() as u64 % 40, 6));
            }
        }
        for part in 0..count {
            kinds.iter().flatten().filter(|k| **k > 0).for_each(|&k| samples(&mut body, random, k, usize::MAX));
            if part + 1 == count || frame.checks {
                body.put(0xffff, 16);
            }
        }
    }
    align(&mut body, 32);
    let mut w = Writer::default();
    w.put(0x655e_315e, 32);
    let head = usize::div_ceil(6 + 2 + 14 + 1 + 3 + 2 + 5 * set.channels, 8) + 6;
    w.put(head as u64 - 1, 6);
    w.put(0, 2);
    w.put(body.data.len() as u64 - 1, 14);
    w.put(transients.into(), 1);
    w.put(set.channels as u64 - 1, 3);
    w.put(0, 2);
    active.iter().for_each(|&a| w.put(a as u64 - 1, 5));
    zeros(&mut w, 8 * head - 16);
    w.put(crc(&w.data[4..]), 16);
    [w.data, body.data].concat()
}

/// Bands from a random one and up, in the frame of its own.
fn wide(w: &mut Writer, random: &mut Random, frame: &Frame, channels: usize, parts: &[usize]) {
    let start = w.bits;
    let high = random.next().is_multiple_of(2);
    let first = random.next() % 28;
    let list = |random: &mut Random, count: usize| -> Vec<usize> { (0..channels).map(|_| random.next() % count).collect() };
    let active: Vec<usize> = list(random, 33).iter().map(|v| 32 + v).collect();
    let (scales, books) = (list(random, 6), list(random, if high { 8 } else { 4 }));
    // In the low resolution there are three books, and seven is without a book.
    let books: Vec<usize> = books.iter().map(|&b| if !high && b == 3 { 7 } else { b }).collect();
    let joint = channels > 1 && random.next().is_multiple_of(2);
    w.put(0x1d95_f262, 32);
    let size = w.bits;
    w.put(0, 12);
    w.put(1, 4);
    w.put(high.into(), 1);
    w.put(first as u64, 5);
    active.iter().for_each(|&a| w.put(a as u64 - 1, 6));
    (0..channels).for_each(|c| w.put((joint && c + 1 == channels).into(), 3));
    scales.iter().for_each(|&s| w.put(s as u64, 3));
    books.iter().for_each(|&b| w.put(b as u64, 3));
    let select: Vec<[usize; 10]> =
        (0..channels).map(|_| std::array::from_fn(|n| random.next() % [2, 4, 4, 4, 4, 8, 8, 8, 8, 8][n])).collect();
    for n in 0..if high { 10 } else { 6 } {
        select.iter().for_each(|s| w.put(s[n] as u64, [1, 2, 2, 2, 2, 3, 3, 3, 3, 3][n]));
    }
    if frame.crc {
        w.put(0, 16);
    }
    for &count in parts {
        let predicted: Vec<bool> =
            active.iter().flat_map(|&a| first..a).map(|_| random.next().is_multiple_of(8)).collect();
        predicted.iter().for_each(|&p| w.put(p.into(), 1));
        predicted.iter().filter(|p| **p).for_each(|_| predictor(w, random));
        // Zero is random noise, which no one else has the same.
        let kinds: Vec<Vec<usize>> = active.iter()
            .map(|&a| (first..a).map(|_| 1 + random.next() % if high { 15 } else { 7 }).collect()).collect();
        for (c, kinds) in kinds.iter().enumerate() {
            let (kind, size) = if high { (8, 4) } else { (6, 3) };
            let codes = tables::SAMPLES[BOOKS[kind - 1].0 + books[c] % 7];
            let mut last = 0;
            for &kind in kinds {
                if books[c] == 7 {
                    w.put(kind as u64, size);
                } else {
                    code(w, codes, kind as i32 - last);
                    last = kind as i32;
                }
            }
        }
        for c in 0..channels {
            let mut last = 0;
            (first..active[c]).for_each(|_| scale(w, random, scales[c], &mut last, frame.loud));
        }
        if joint {
            w.put(5, 3);
            (active[channels - 1]..active[0]).for_each(|_| w.put((random.next() % 40) as u64, 6));
        }
        if frame.crc {
            w.put(0, 16);
        }
        for kinds in &kinds {
            for _ in kinds.iter().filter(|k| **k == 1) {
                (0..count.div_ceil(2)).for_each(|_| w.put(random.next() as u64, 10));
            }
        }
        for part in 0..count {
            for (c, kinds) in kinds.iter().enumerate() {
                for kind in kinds.iter().filter(|k| **k > 1).map(|k| k - 1) {
                    samples(w, random, kind, select[c].get(kind - 1).copied().unwrap_or(0));
                }
            }
            if part + 1 == count || frame.checks {
                w.put(0xffff, 16);
            }
        }
    }
    align(w, 32);
    let length = (w.bits - start) as u64 / 8;
    assert!(length <= 4096);
    change(w, size, length - 1, 12);
}

/// An extension substream with a single kind of content. `sync` exists only for lossless.
pub fn substream(mask: u64, data: &[u8], channels: usize, speakers: u64, sync: Option<usize>) -> Vec<u8> {
    let head = 64;
    let mut w = Writer::default();
    w.put(0x6458_2025, 32);
    w.put(0, 8 + 2);
    w.put(1, 1);
    w.put(head - 1, 12);
    w.put(head + data.len() as u64 - 1, 20);
    // One presentation with one sound, and no mixing.
    w.put(1, 1);
    w.put(0, 2 + 3 + 1 + 3 + 3);
    w.put(1, 1);
    w.put(1, 8);
    w.put(0, 1);
    w.put(data.len() as u64 - 1, 20);
    // The description of the sound.
    let start = w.bits;
    w.put(30, 9);
    w.put(0, 3 + 3);
    w.put(23, 5);
    w.put(0, 4);
    w.put(channels as u64 - 1, 8);
    w.put(1, 1);
    w.put(0, usize::from(channels > 2) + usize::from(channels > 6));
    w.put(1, 1);
    w.put(3, 2);
    w.put(speakers, 16);
    w.put(0, 3 + 2 + 2);
    w.put(mask, 12);
    match mask {
        0x200 => {
            w.put(data.len() as u64 - 1, 20);
            w.put(sync.is_some().into(), 1);
            if let Some(at) = sync {
                w.put(0, 4 + 5 + 1);
                w.put(at as u64, 20);
            }
        }
        _ => w.put(data.len() as u64 - 1, 14),
    }
    assert!(w.bits < start + 31 * 8);
    zeros(&mut w, head as usize * 8 - 16);
    let sum = crc(&w.data[5..]);
    w.put(sum, 16);
    [w.data, data.to_vec()].concat()
}

/// All frames in a stream are equally long but have different content.
#[test]
fn slumpade_ramar_som_ffmpeg() {
    let mut random = Random(5);
    let mut worst_seen = [0f32; 2];
    for round in 0..100 {
        let extra = [Extra::None, Extra::Center, Extra::Wide, Extra::Pair, Extra::Finer][round % 5];
        let arrangement = if matches!(extra, Extra::Center | Extra::Pair) { 9 } else { round / 2 % 10 };
        let mut flag = || random.next().is_multiple_of(2);
        let slots = match extra {
            Extra::Center => 8,
            Extra::Wide => [8, 16][round / 5 % 2],
            _ => [8, 16, 24][round % 3],
        };
        let shape = Frame {
            slots,
            dynamics: flag(),
            crc: flag(),
            checks: flag(),
            // FFmpeg forgets a part of the bass between frames this short, and
            // delays it half a sample more at double the sample rate.
            bass: if slots == 8 || extra == Extra::Wide { 0 } else { round / 3 % 3 },
            rate: if extra == Extra::Wide { [8, 13][round / 5 % 2] } else { [1, 2, 3, 6, 7, 8, 11, 12, 13][round % 9] },
            // FFmpeg does not do this together with more channels.
            sums: if extra == Extra::None { round as u64 / 5 % 4 } else { 0 },
            exact: extra != Extra::Wide && flag(),
            loud: 32,
        };
        let mut data = Vec::new();
        for n in 0..4 {
            let keep = n > 0 && random.next().is_multiple_of(2);
            data.extend(frame(&mut random, &shape, arrangement, keep, extra));
        }
        let (ours, _, damaged) = ours(&data, 1000);
        let theirs = theirs(&data);
        let peak = theirs.iter().fold(0f32, |m, v| m.max(v.abs()));
        let off = worst(&ours, &theirs) / peak;
        let name = format!("{round}: uppställning {arrangement}, {extra:?}, {slots} block, exakt filter {}", shape.exact);
        assert_eq!((ours.len(), damaged), (theirs.len(), 0), "{name}");
        // FFmpeg's filter for exact reconstruction is not quite the one in the text.
        assert!(off < if shape.exact { 1e-3 } else { 2e-4 }, "{name}: {off:e}");
        worst_seen[usize::from(shape.exact)] = worst_seen[usize::from(shape.exact)].max(off);
    }
    println!("Störst skillnad av toppnivån: {worst_seen:?}");
}

fn unsigned(value: i32) -> u32 {
    (value << 1 ^ value >> 31) as u32
}

fn size(values: &[i32]) -> usize {
    32 - values.iter().map(|&v| unsigned(v)).max().unwrap_or(0).leading_zeros() as usize
}

/// A lossless stream, and the sound in it if it can be known without decoding.
/// With a core the lossless part is what is to be added to it.
pub fn lossless(random: &mut Random, round: usize, core: bool) -> (Vec<u8>, Option<Vec<i32>>) {
    lossless_bass(random, round, core, 0)
}

/// `bass` is how the core sends the bass channel, or zero without it.
fn lossless_bass(random: &mut Random, round: usize, core: bool, bass: usize) -> (Vec<u8>, Option<Vec<i32>>) {
    let depth = [16, 24, 24, 20][round % 4];
    let (rate, samples) = [(6, 256), (12, 128), (13, 512), (7, 256), (12, 64)][round % 5];
    let mut segments = [1, 2, 4, 8][random.next() % 4];
    let (rate, samples) = if core { [(12, 256), (13, 512)][round / 2 % 2] } else { (rate, samples) };
    if core {
        segments = 2;
    }
    let many = !core && round % 3 == 2;
    let masks: &[u64] = match (many, core) {
        (true, _) => &[0b110, 0b11_1001],
        (_, true) if bass > 0 => &[[0b10_0110, 0b11_1111][round % 2]],
        (_, true) => &[[0b110, 0b1_1111][round % 2]],
        _ => &[[0b1, 0b110, 0b11_1111][round / 3 % 3]],
    };
    let channels: Vec<usize> = masks.iter().map(|m| m.count_ones() as usize).collect();
    let mixed = many && random.next().is_multiple_of(2);
    let adaptive = random.next().is_multiple_of(2);
    let split = random.next().is_multiple_of(2);
    let gone = if split && random.next().is_multiple_of(2) { 1 } else { 0 };
    let checks = random.next() % 3;
    let width: u32 = if depth > 16 { 24 } else { 16 };
    let field = if width > 16 || many { 5 } else { 4 };
    let (mut stream, mut sound) = (Vec::new(), Vec::new());
    for number in 0..3 {
        let (mut headers, mut parts) = (Vec::new(), Vec::new());
        let mut truth = Vec::new();
        for (set, &channels) in channels.iter().enumerate() {
            let length = segments * samples;
            let mut w = Writer::default();
            w.put(0, 10);
            w.put(channels as u64 - 1, 4);
            w.put(if core { 0 } else { (1 << channels) - 1 }, channels);
            w.put(depth - 1, 5);
            w.put(width as u64 - 1, 5);
            w.put(rate, 4);
            w.put(0, 4);
            // The first group is the one that is enough by itself. The others are mixed into it.
            w.put((set == 0).into(), 1);
            w.put((mixed && set > 0).into(), 1);
            if mixed && set > 0 {
                w.put(0b11, 2);
                for _ in 0..2 {
                    w.put(256 + 200 + random.next() as u64 % 42, 9);
                    for _ in 0..channels {
                        let code = random.next() as u64 % 242;
                        w.put(code + 256 * (random.next() as u64 % 2), 9);
                    }
                }
            } else {
                w.put(1, 1);
            }
            w.put(1, 1);
            w.put(masks[set], 6);
            // Which channels are pairs, and how similar they are.
            let mut order: Vec<usize> = (0..channels).collect();
            let paired = random.next().is_multiple_of(2);
            let mut pairs = vec![0i32; channels / 2];
            w.put(paired.into(), 1);
            if paired {
                (1..channels).for_each(|n| order.swap(n, random.next() % (n + 1)));
                order.iter().for_each(|&o| w.put(o as u64, (usize::BITS - (channels - 1).leading_zeros()) as usize));
                for pair in &mut pairs {
                    *pair = random.next() as i32 % 20;
                    w.put((*pair != 0).into(), 1);
                    if *pair != 0 {
                        w.put(unsigned(*pair).into(), 7);
                    }
                }
            }
            let low_bits: Vec<usize> = (0..channels).map(|_| if split { random.next() % 5 } else { 0 }).collect();
            let shifts: Vec<usize> = low_bits.iter().map(|&b| b + gone - usize::from(gone > 0 && b > 0)).collect();
            // Slow oscillations and a little noise.
            let loud = f32::exp2(depth as f32 - 7.0 - if number == 1 { 6.0 } else { 0.0 });
            let mut signal: Vec<Vec<i32>> = (0..channels).map(|c| {
                let speed = 0.01 + (random.next() % 100) as f32 / 500.0;
                (0..length).map(|n| {
                    let noise = (random.next() % 1000) as f32 / 2000.0;
                    ((((n * (c + 1)) as f32 * speed).sin() + noise) * loud) as i32 >> shifts[c]
                }).collect()
            }).collect();
            let lows: Vec<Vec<i32>> =
                low_bits.iter().map(|&b| (0..length).map(|_| random.next() as i32 & ((1 << b) - 1)).collect()).collect();
            truth.extend((0..channels).map(|c| {
                signal[c].iter().zip(&lows[c]).map(|(&v, &l)| (v << shifts[c]) + (l << gone)).collect::<Vec<i32>>()
            }));
            signal = order.iter().map(|&o| signal[o].clone()).collect();
            for (pair, &weight) in signal.chunks_exact_mut(2).zip(&pairs) {
                let [base, other] = pair else { continue };
                other.iter_mut().zip(&*base).for_each(|(o, &b)| *o -= (weight * b + 4) >> 3);
            }
            let orders: Vec<usize> = (0..channels).map(|_| if adaptive { random.next() % 16 } else { 0 }).collect();
            let fixed: Vec<usize> = (0..channels).map(|_| random.next() % 4).collect();
            orders.iter().for_each(|&o| w.put(o as u64, 4));
            orders.iter().zip(&fixed).filter(|(o, _)| **o == 0).for_each(|(_, &f)| w.put(f as u64, 2));
            for &order in &orders {
                (0..order).for_each(|_| w.put(unsigned(random.next() as i32 % 40).into(), 8));
            }
            for (c, signal) in signal.iter_mut().enumerate() {
                if orders[c] > 0 {
                    signal.iter_mut().for_each(|v| *v = random.next() as i32 % 100);
                    continue;
                }
                for _ in 0..fixed[c] {
                    (1..length).rev().for_each(|n| signal[n] = signal[n].wrapping_sub(signal[n - 1]));
                }
            }
            let low_size = (low_bits.iter().sum::<usize>() * samples).div_ceil(8);
            if split {
                w.put(low_size as u64, 20);
                low_bits.iter().for_each(|&b| w.put(b as u64, 4));
                low_bits.iter().for_each(|_| w.put(gone as u64, 4));
            }
            let head = w.bits.div_ceil(8) + 2;
            zeros(&mut w, 8 * head - 16);
            change(&mut w, 0, head as u64 - 1, 10);
            w.put(crc(&w.data), 16);
            headers.extend(w.data);

            // The sound, part by part.
            let mut list = Vec::new();
            for segment in 0..segments {
                let mut w = Writer::default();
                let part: Vec<&[i32]> = signal.iter().map(|s| &s[segment * samples..][..samples]).collect();
                if segment > 0 {
                    w.put(0, 1);
                }
                let same = random.next().is_multiple_of(3);
                w.put(same.into(), 1);
                let count = if same { 1 } else { channels };
                let rice: Vec<bool> = (0..count).map(|_| random.next().is_multiple_of(2)).collect();
                let loose: Vec<bool> = rice.iter().map(|&r| r && !same && random.next().is_multiple_of(2)).collect();
                // The start of the frame cannot be predicted, and is coded separately.
                let most = orders.iter().max().copied().unwrap();
                let start = |c: usize| if segment > 0 { 0 } else if same { most } else { orders[c] };
                let need = |p: usize, first: bool| {
                    let of = |c: usize| size(if first { &part[c][..start(c)] } else { &part[c][start(c)..] });
                    let need = if same { (0..channels).map(of).max().unwrap() } else { of(p) };
                    // A single bit cannot be written without a book, and Rice gets shorter with fewer bits.
                    if rice[p] { need.saturating_sub(2) } else if need == 0 { 0 } else { need.max(2) }
                };
                let large: Vec<usize> = (0..count).map(|p| if same { 0 } else { size(&part[p][start(p)..]).max(1) }).collect();
                for p in 0..count {
                    w.put(rice[p].into(), 1);
                    if !same && rice[p] {
                        w.put(loose[p].into(), 1);
                        if loose[p] {
                            w.put(large[p] as u64 - 1, field);
                        }
                    }
                }
                let sizes: Vec<[usize; 2]> = (0..count).map(|p| [need(p, true), need(p, false)]).collect();
                for p in 0..count {
                    let put = |w: &mut Writer, size: usize| w.put(if rice[p] { size } else { size.saturating_sub(1) } as u64, field);
                    if segment == 0 {
                        put(&mut w, sizes[p][0]);
                    }
                    put(&mut w, sizes[p][1]);
                }
                for c in 0..channels {
                    let p = if same { 0 } else { c };
                    let value = |w: &mut Writer, v: i32, size: usize| {
                        let v = unsigned(v);
                        if rice[p] {
                            zeros(w, w.bits + (v >> size) as usize);
                            w.put(1, 1);
                        }
                        w.put(v.into(), size);
                    };
                    let (first, rest) = part[c].split_at(start(c));
                    first.iter().for_each(|&v| value(&mut w, v, sizes[p][0]));
                    let places = samples.trailing_zeros() as usize;
                    let alone: Vec<usize> = (0..rest.len()).filter(|&n| loose[p] && n % 50 == 7).collect();
                    if loose[p] {
                        w.put(alone.len() as u64, places);
                        alone.iter().for_each(|&n| w.put(n as u64, places));
                    }
                    for (n, &v) in rest.iter().enumerate() {
                        if alone.contains(&n) {
                            w.put(unsigned(v).into(), large[p]);
                        } else {
                            value(&mut w, v, sizes[p][1]);
                        }
                    }
                }
                align(&mut w, 8);
                if checks > 0 {
                    w.put(crc(&w.data), 16);
                }
                if low_size > 0 {
                    let mut low = Writer::default();
                    for (&bits, lows) in low_bits.iter().zip(&lows) {
                        lows[segment * samples..][..samples].iter().for_each(|&l| low.put(l as u64, bits));
                    }
                    align(&mut low, 8);
                    if checks > 1 {
                        low.put(crc(&low.data), 16);
                    }
                    w.data.extend(low.data);
                }
                list.push(w.data);
            }
            parts.push(list);
        }
        let mut navi = Writer::default();
        let mut body = Vec::new();
        for segment in 0..segments {
            for set in &parts {
                navi.put(set[segment].len() as u64 - 1, 20);
                body.extend(&set[segment]);
            }
        }
        align(&mut navi, 8);
        navi.put(crc(&navi.data), 16);
        let mut w = Writer::default();
        w.put(0x41a2_9547, 32);
        w.put(0, 4);
        let head = usize::div_ceil(4 + 8 + 5 + 20 + 4 + 4 + 4 + 5 + 2 + 1 + 5 + 4 * usize::from(split), 8) + 6;
        w.put(head as u64 - 1, 8);
        w.put(19, 5);
        let total = (head + headers.len() + navi.data.len() + body.len()).next_multiple_of(4);
        w.put(total as u64 - 1, 20);
        w.put(masks.len() as u64 - 1, 4);
        w.put(segments.trailing_zeros().into(), 4);
        w.put(samples.trailing_zeros().into(), 4);
        w.put(19, 5);
        w.put(checks as u64, 2);
        w.put(split.into(), 1);
        w.put(5, 5);
        w.put(0, 4 * usize::from(split));
        zeros(&mut w, 8 * head - 16);
        w.put(crc(&w.data[4..]), 16);
        let mut data = [w.data, headers, navi.data, body].concat();
        data.resize(total, 0);
        let speakers = [0, 1, 2, 10, 0, 7, 15][channels.iter().sum::<usize>()];
        if core {
            let arrangement = if channels[0] < 5 { 2 } else { 9 };
            // Quiet, so that FFmpeg's integers are enough also in the bands.
            let shape = Frame {
                slots: 16, dynamics: false, crc: false, checks: false, bass, rate: 13, sums: 0, exact: false, loud: 24,
            };
            stream.extend(frame(random, &shape, arrangement, number > 0, Extra::None));
        }
        stream.extend(substream(0x200, &data, channels.iter().sum(), speakers, Some(0)));
        // Left, right, center, bass and back.
        let places: Vec<u32> = masks.iter().flat_map(|m| (0..6).filter(move |n| m >> n & 1 != 0)).collect();
        let places: Vec<usize> = [1, 2, 0, 5, 3, 4].iter().filter_map(|p| places.iter().position(|q| q == p)).collect();
        for n in 0..segments * samples {
            sound.extend(places.iter().map(|&p| truth[p][n] << (24 - depth)));
        }
    }
    (stream, (!mixed && !adaptive && !core).then_some(sound))
}

#[test]
fn forlustfritt_bit_for_bit() {
    let mut random = Random(77);
    let mut known = 0;
    for round in 0..120 {
        let (data, sound) = lossless(&mut random, round, false);
        let (ours, _, damaged) = ours(&data, 777);
        assert_eq!(damaged, 0, "{round}");
        assert!(ours == theirs(&data), "{round}");
        if let Some(sound) = sound {
            assert!(ours == sound.iter().map(|&v| v as f32 / (1 << 23) as f32).collect::<Vec<_>>(), "{round}");
            known += 1;
        }
    }
    assert!(known > 30, "{known}");
}

/// The core is computed with roundings that the text does not state, so a few samples
/// end up on the other side of a rounding.
#[test]
fn det_som_saknades_i_karnan() {
    let mut random = Random(78);
    let (mut count, mut different) = (0, 0);
    for round in 0..40 {
        let (data, _) = lossless(&mut random, round, true);
        let (ours, rate, damaged) = ours(&data, 777);
        let theirs = theirs(&data);
        assert_eq!((ours.len(), damaged, rate), (theirs.len(), 0, [48_000, 96_000][round / 2 % 2]), "{round}");
        // One step in the coarsest sound, 16 bits without the four lowest.
        assert!(worst(&ours, &theirs) < 5e-4, "{round}");
        count += ours.len();
        different += ours.iter().zip(&theirs).filter(|(a, b)| (*a - *b).abs() > 3e-6).count();
    }
    println!("{different} av {count} prov skiljer mer än 3e-6");
    assert!(different < count / 33);
}

/// With the bass sent with every 64th sample. FFmpeg cannot handle every 128th here.
#[test]
fn basen_i_det_forlustfria() {
    let mut random = Random(79);
    let mut most = 0f32;
    for round in 0..16 {
        let (data, _) = lossless_bass(&mut random, round, true, 2);
        let (ours, rate, damaged) = ours(&data, 777);
        let theirs = theirs(&data);
        let channels = [3, 6][round % 2];
        assert_eq!((ours.len(), damaged, rate), (theirs.len(), 0, [48_000, 96_000][round / 2 % 2]), "{round}");
        let bass = |list: &[f32]| list.iter().skip([2, 3][round % 2]).step_by(channels).copied().collect::<Vec<_>>();
        let (ours, theirs) = (bass(&ours), bass(&theirs));
        let loud = theirs.iter().fold(0f32, |m, v| m.max(v.abs()));
        println!("{round}: {:e} av {loud:e}", worst(&ours, &theirs));
        most = most.max(worst(&ours, &theirs));
    }
    assert!(most < 1e-4, "{most:e}");
}

/// FFmpeg's encoder, which only makes the core.
pub fn encoded(rate: u32, layout: &str, kbit: u32, seconds: f32) -> Vec<u8> {
    encode(&source(rate, layout, seconds), &format!("-c:a dca -strict -2 -b:a {kbit}k -f dts"))
}

#[test]
fn ffmpegs_kodare() {
    std::thread::scope(|scope| {
        for (rate, layout, kbit) in [
            (48_000, "mono", 384), (48_000, "stereo", 768), (48_000, "stereo", 1536), (44_100, "stereo", 1411),
            (32_000, "stereo", 512), (48_000, "quad(side)", 1024), (48_000, "5.0(side)", 1509),
            (48_000, "5.1(side)", 768), (48_000, "5.1(side)", 1509), (44_100, "5.1(side)", 1411),
        ] {
            scope.spawn(move || {
                let data = encoded(rate, layout, kbit, 1.0);
                let (ours, our_rate, damaged) = ours(&data, 4000);
                let theirs = theirs(&data);
                let worst = worst(&ours, &theirs);
                println!("{rate} {layout} {kbit}: {worst:e}");
                assert_eq!((ours.len(), our_rate, damaged), (theirs.len(), rate, 0), "{rate} {layout} {kbit}");
                assert!(worst < 2e-6, "{rate} {layout} {kbit}: {worst:e}");
            });
        }
    });
}

/// 14 bits in each 16, as on a disc, with the sign in the top two.
fn fourteen(data: &[u8]) -> Vec<u8> {
    let mut bits = data.iter().flat_map(|b| (0..8).rev().map(move |n| b >> n & 1)).peekable();
    let mut out = Vec::new();
    while bits.peek().is_some() {
        let word = (0..14).fold(0u16, |w, _| w << 1 | u16::from(bits.next().unwrap_or(0)));
        out.extend((word | if word & 0x2000 != 0 { 0xc000 } else { 0 }).to_be_bytes());
    }
    out
}

fn swapped(data: &[u8]) -> Vec<u8> {
    data.chunks(2).flat_map(|w| [w.get(1).copied().unwrap_or(0), w[0]]).collect()
}

/// The frames in a stream that has only cores.
pub fn frames(data: &[u8]) -> Vec<&[u8]> {
    let size = |at: usize| ((usize::from(data[at + 5]) & 3) << 12 | usize::from(data[at + 6]) << 4 | usize::from(data[at + 7]) >> 4) + 1;
    let mut at = 0;
    let next = || (at + 8 <= data.len()).then(|| {
        let frame = &data[at..at + size(at)];
        at += frame.len();
        frame
    });
    std::iter::from_fn(next).collect()
}

#[test]
fn alla_ordningar_av_bitar() {
    let data = encoded(48_000, "5.1(side)", 1509, 0.5);
    let (plain, ..) = ours(&data, 4000);
    let small: Vec<u8> = frames(&data).iter().flat_map(|f| fourteen(f)).collect();
    for (name, data) in [("omvänd", swapped(&data)), ("14 bitar", small.clone()), ("14 omvänd", swapped(&small))] {
        for chunk in [1, 1000, 1 << 20] {
            let (pcm, _, damaged) = ours(&data, chunk);
            assert_eq!(damaged, 0, "{name}");
            assert!(pcm == plain, "{name} {chunk}: {} {}", pcm.len(), plain.len());
        }
        assert!(worst(&theirs(&data), &plain) < 2e-6, "{name}");
    }
}

/// As in a film: TS and MKV, stereo out, and the start anywhere.
#[test]
fn i_ts_och_mkv() {
    for (layout, kbit) in [("stereo", 768), ("5.1(side)", 1509)] {
        let source = source(48_000, layout, 1.5);
        let args = format!("-c:a dca -strict -2 -b:a {kbit}k");
        let data = encode(&source, &format!("{args} -f dts"));
        let plain = play_plain(&data);
        for format in ["mpegts", "matroska"] {
            let file = encode(&source, &format!("{args} -f {format}"));
            let (track, packets) = demux(&file, 5000);
            assert_eq!(track.codec, dopeplayer::demux::Codec::Dts, "{format}");
            let played = play_packets(&track, &packets);
            assert_eq!(played.errors, Vec::<String>::new());
            assert!(played.pcm == plain, "{format} {layout}: {} {}", played.pcm.len(), plain.len());
            assert!(play(&file, 188).pcm == plain, "{format} {layout}");

            // After a seek everything is as before when the filters have filled.
            let later = play_packets(&track, &packets[20..]);
            let start = plain.len() - later.pcm.len();
            assert!(later.pcm.len() >= (packets.len() - 21) * 512 * 2);
            let settled = 2 * 512 * 3;
            assert!(worst(&later.pcm[settled..], &plain[start + settled..]) < 1e-5, "{format} {layout}");

            // A lost packet is noticed only for a short while.
            let mut lost = packets.clone();
            let gone = frames(&lost.remove(10).data).len();
            let lost = play_packets(&track, &lost);
            assert_eq!(lost.pcm.len(), plain.len() - gone * 512 * 2);
            let end = lost.pcm.len() - 60_000;
            assert!(worst(&lost.pcm[end..], &plain[plain.len() - 60_000..]) < 1e-5);
        }
    }
}

fn play_plain(data: &[u8]) -> Vec<f32> {
    let mut decoder = dopeplayer::audio::decoder::Decoder::new(dopeplayer::demux::Codec::Dts, &[]).unwrap();
    decoder.push(data);
    std::iter::from_fn(|| decoder.next_frame(true)).flat_map(|s| s.unwrap().pcm).collect()
}

/// The core must play even if the extension substream is broken or unknown.
#[test]
fn okand_eller_trasig_tillaggsstrom() {
    let data = encoded(48_000, "5.1(side)", 1509, 0.5);
    let (plain, ..) = ours(&data, 4000);
    let mut random = Random(3);
    let noise: Vec<u8> = (0..400).map(|_| random.next() as u8).collect();
    for (name, broken, mask) in [("okänt innehåll", false, 0x400), ("aldrig början på XLL", false, 0x200), ("trasigt XBR", true, 0x20)] {
        let stream: Vec<u8> = frames(&data)
            .iter()
            .flat_map(|f| [f.to_vec(), vec![0; f.len().next_multiple_of(4) - f.len()], substream(mask, &noise, 6, 15, None)].concat())
            .collect();
        for chunk in [100, 1 << 20] {
            let (pcm, _, damaged) = ours(&stream, chunk);
            assert!(pcm == plain, "{name}: {} {}", pcm.len(), plain.len());
            assert_eq!(damaged > 0, broken, "{name}");
        }
    }
}

/// The decoder may never hang, crash or give more sound than the frames can have.
#[test]
fn skadade_ramar() {
    let mut random = Random(41);
    let shape = |random: &mut Random| Frame {
        slots: [8, 16, 24][random.next() % 3], dynamics: false, crc: false, checks: true, bass: random.next() % 3,
        rate: 13, sums: 0, exact: false, loud: 30,
    };
    for round in 0..150 {
        let mut data = Vec::new();
        match round % 6 {
            5 => data = lossless(&mut random, round, round % 4 < 2).0,
            kind => {
                let extra = [Extra::None, Extra::Center, Extra::Pair, Extra::Wide, Extra::Finer][kind];
                let shape = Frame { slots: 8, ..shape(&mut random) };
                (0..4).for_each(|n| data.extend(frame(&mut random, &shape, 9, n > 0, extra)));
            }
        }
        for _ in 0..4 {
            let mut broken = data.clone();
            for _ in 0..1 + random.next() % 12 {
                let at = random.next() % broken.len();
                broken[at] = random.next() as u8;
            }
            let mut decoder = Decoder::new();
            let (mut count, mut done) = (0, 0);
            for part in broken.chunks(1 + random.next() % 5000) {
                decoder.push(part);
                while let Some(frame) = decoder.next_frame(false) {
                    done += 1;
                    let Ok((_, pcm)) = frame else { continue };
                    count += pcm.len();
                    assert!(pcm.iter().all(|v| v.is_finite()));
                }
            }
            assert!(done <= broken.len() / 10 && count <= done * 8192 * 32, "{done} {count}");
        }
    }
    let data = encode(&source(48_000, "5.1(side)", 1.0), "-c:a dca -strict -2 -b:a 1509k -f mpegts");
    let (track, packets) = demux(&data, 5000);
    damage(&track, &packets, 40, 4096);
}

/// The filter in the text gives back what went in. It is the reference where FFmpeg's is a different one.
#[test]
fn det_exakta_filtret() {
    let whole: Vec<f64> = tables::EXACT.iter().copied().chain(tables::EXACT.iter().rev().map(|v| -v)).map(f64::from).collect();
    let with = |band: usize, shift: usize| {
        let sum = |from: usize| {
            let part: Vec<f64> = whole[from..].iter().step_by(64).copied().collect();
            part.iter().zip(&part[shift..]).map(|(x, y)| x * y).sum::<f64>()
        };
        sum(band) + sum(band + 32)
    };
    for band in 0..32 {
        for shift in 0..8 {
            let wanted = if shift == 0 { with(0, 0) } else { 0.0 };
            assert!((with(band, shift) - wanted).abs() < with(0, 0) * 1e-6, "{band} {shift}");
        }
    }
}
