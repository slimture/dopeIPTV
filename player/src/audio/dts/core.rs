//! The core in DTS (clause 5), and the extra channels that are coded the same way.
use super::super::bits::{Bits, Codes};
use super::tables::{self, Code};
use std::ops::Range;
use std::sync::LazyLock;

pub const BANDS: usize = 32;
/// The prediction in each band looks at this many earlier samples.
const PAST: usize = 4;

pub struct Books {
    transient: Vec<Codes>,
    pub scales: Vec<Codes>,
    allocation: Vec<Codes>,
    samples: Vec<Codes>,
}

pub static BOOKS: LazyLock<Books> = LazyLock::new(|| {
    let build = |list: &[Code]| {
        list.iter()
            .map(|codes| Codes::ordered(&codes.iter().map(|&(v, l)| (v as u8, l)).collect::<Vec<_>>()))
            .collect()
    };
    Books {
        transient: build(&tables::TRANSIENT),
        scales: build(&tables::SCALES),
        allocation: build(&tables::ALLOCATION),
        samples: build(&tables::SAMPLES),
    }
});

/// For quantization 1 to 10: the first of its codebooks, and how many there are.
const SAMPLE_BOOKS: [(usize, usize); 10] =
    [(0, 1), (1, 3), (4, 3), (7, 3), (10, 3), (13, 7), (20, 7), (27, 7), (34, 7), (41, 7)];
/// For quantization 1 to 7: levels, and bits for four samples in a single code.
const BLOCKS: [(u32, u32); 7] = [(3, 7), (5, 10), (7, 12), (9, 13), (13, 15), (17, 17), (25, 19)];

pub struct Header {
    /// Blocks of 32 samples per channel in the frame.
    pub slots: usize,
    /// The whole frame with extensions, in bytes.
    pub size: usize,
    pub arrangement: u32,
    pub rate: u32,
    pub lossless: bool,
    dynamics: bool,
    pub crc: bool,
    /// What the extension is, if there is one.
    pub extension: Option<u32>,
    pub checks: bool,
    /// The bass channel's values per subsubframe, times two.
    pub bass: usize,
    pub remembers: bool,
    pub exact: bool,
    /// Left and right, and back left and right, sent as sum and difference.
    pub front: bool,
    pub back: bool,
    /// Speech is this many decibels below full scale (table 5-20).
    pub dialogue: u8,
}

impl Header {
    pub const SIZE: usize = 16;

    pub fn read(bits: &mut Bits) -> Option<Self> {
        bits.skip(32);
        let _normal = bits.flag();
        bits.skip(5);
        let crc = bits.flag();
        let slots = bits.take(7) as usize + 1;
        let size = bits.take(14) as usize + 1;
        let arrangement = bits.take(6);
        let rate = [
            0, 8000, 16_000, 32_000, 0, 0, 11_025, 22_050, 44_100, 0, 0, 12_000, 24_000, 48_000, 0, 0,
        ][bits.take(4) as usize];
        let lossless = bits.take(5) == 31;
        bits.skip(1);
        let dynamics = bits.flag();
        bits.skip(3);
        let kind = bits.take(3);
        let extension = bits.flag().then_some(kind);
        let checks = bits.flag();
        let bass = bits.take(2) as usize;
        let remembers = bits.flag();
        if crc {
            bits.skip(16);
        }
        let exact = bits.flag();
        let version = bits.take(4);
        bits.skip(5);
        let (front, back) = (bits.flag(), bits.flag());
        let dialogue = match (version, bits.take(4) as u8) {
            // The stream says how much it is to be lowered, and 31 is the target.
            (6, value) => 15 - value,
            (7, value) => 31 - value,
            _ => 31,
        };
        let fine = slots > 5 && size > 95 && rate > 0 && bass < 3 && version <= 7;
        fine.then_some(Self {
            slots, size, arrangement, rate, lossless, dynamics, crc, extension, checks, bass, remembers, exact,
            front: front || arrangement == 3, back, dialogue,
        })
    }
}

/// The channel that a band is copied from. In the core and XCH, one is the first
/// channel of all, but in XXCH and X96, two is the first in the group. The text does
/// not say so, but the samples in FATE do.
pub fn source(code: usize, offset: usize) -> Option<usize> {
    (code + offset.saturating_sub(1)).checked_sub(1).filter(|_| code > 0)
}

/// How a group of channels is coded.
pub struct Set {
    /// Bands with audio, and the first band with predefined vectors.
    pub active: Vec<usize>,
    vectors: Vec<usize>,
    /// The channel that high bands are copied from, counted from the core's first.
    source: Vec<Option<usize>>,
    transient: Vec<usize>,
    pub scales: Vec<usize>,
    allocation: Vec<usize>,
    select: Vec<[u8; 10]>,
    adjust: Vec<[f32; 10]>,
}

impl Set {
    /// `before` is the number of channels in the earlier groups, and `offset` says
    /// how the sources are counted (see `source`).
    pub fn read(bits: &mut Bits, channels: usize, before: usize, offset: usize) -> Option<Self> {
        let list = |bits: &mut Bits, size: u32| -> Vec<usize> { (0..channels).map(|_| bits.take(size) as usize).collect() };
        let active: Vec<usize> = list(bits, 5).iter().map(|v| v + 2).collect();
        let vectors: Vec<usize> = list(bits, 5).iter().map(|v| v + 1).collect();
        let source: Vec<Option<usize>> = list(bits, 3).iter().map(|&v| source(v, offset)).collect();
        let transient = list(bits, 2);
        let scales = list(bits, 3);
        let allocation = list(bits, 3);
        let mut select = vec![[0; 10]; channels];
        let mut adjust = vec![[1.0; 10]; channels];
        let size = |n: usize| [1, 2, 2, 2, 2, 3, 3, 3, 3, 3][n];
        for n in 0..10 {
            select.iter_mut().for_each(|s| s[n] = bits.take(size(n)) as u8);
        }
        for n in 0..10 {
            for (select, adjust) in select.iter().zip(&mut adjust) {
                if usize::from(select[n]) < SAMPLE_BOOKS[n].1 {
                    adjust[n] = [1.0, 1.125, 1.25, 1.4375][bits.take(2) as usize];
                }
            }
        }
        let fine = active.iter().all(|&a| a <= BANDS)
            && source.iter().enumerate().all(|(c, s)| s.is_none_or(|s| s < before + channels && s != before + c))
            && scales.iter().chain(&allocation).all(|&s| s < 7)
            && !bits.overrun();
        fine.then_some(Self { active, vectors, source, transient, scales, allocation, select, adjust })
    }

    pub fn channels(&self) -> usize {
        self.active.len()
    }
}

/// The bands in a channel, with the four latest time points from the previous frame first.
pub struct Bands<const N: usize = BANDS> {
    data: Vec<f32>,
}

impl<const N: usize> Bands<N> {
    pub fn new() -> Self {
        Self { data: vec![0.0; PAST * N] }
    }

    /// Makes room for a new frame.
    pub fn next(&mut self, slots: usize, remembers: bool) {
        let kept = self.data.len() - PAST * N;
        self.data.copy_within(kept.., 0);
        self.data.truncate(PAST * N);
        if !remembers {
            self.data.fill(0.0);
        }
        self.data.resize((PAST + slots) * N, 0.0);
    }

    pub fn slot(&self, slot: usize) -> &[f32; N] {
        self.data[(PAST + slot) * N..].first_chunk().unwrap()
    }

    pub fn set(&mut self, slot: usize, band: usize, value: f32) {
        self.data[(PAST + slot) * N + band] = value;
    }

    /// Adds the prediction to eight time points.
    pub fn predict(&mut self, first: usize, band: usize, weights: [f32; PAST]) {
        for slot in first..first + 8 {
            let at = (PAST + slot) * N + band;
            let sum: f32 = weights.iter().enumerate().map(|(k, w)| w * self.data[at - (k + 1) * N]).sum();
            self.data[at] += sum;
        }
    }

    /// Copies a band from another channel.
    pub fn copy(&mut self, other: &Self, slots: Range<usize>, band: usize, scale: f32) {
        for slot in slots {
            self.set(slot, band, other.slot(slot)[band] * scale);
        }
    }
}

/// The bass channel's values in a frame.
#[derive(Default)]
pub struct BassValues {
    pub list: Vec<f32>,
    /// Compute in integers, as when the lossless part was encoded.
    pub whole: bool,
}

/// A subframe: the number of subsubframes of eight time points, and when the bands suddenly become
/// stronger.
pub struct Part {
    pub parts: usize,
    pub transient: Vec<[usize; BANDS]>,
}

/// Decodes a subframe from the time point `at`. `parts` is the number of subsubframes of
/// eight time points. `bands` and `active` have earlier groups too, and this
/// one ends them. No answer means that the rest is broken.
fn subframe(
    bits: &mut Bits, header: &Header, set: &Set, active: &[usize], parts: usize, at: usize, bands: &mut [Bands],
    mut bass: Option<&mut BassValues>,
) -> Option<Part> {
    let books = &*BOOKS;
    let channels = set.channels();
    let before = active.len() - channels;
    let mut predicted = vec![[None; BANDS]; channels];
    let mut flags = vec![[false; BANDS]; channels];
    for (flags, &active) in flags.iter_mut().zip(&set.active) {
        flags[..active].iter_mut().for_each(|f| *f = bits.flag());
    }
    for (predicted, flags) in predicted.iter_mut().zip(&flags) {
        for (p, _) in predicted.iter_mut().zip(flags).filter(|(_, f)| **f) {
            *p = Some(bits.take(12) as usize);
        }
    }
    let mut allocation = vec![[0u8; BANDS]; channels];
    for (c, allocation) in allocation.iter_mut().enumerate() {
        for a in &mut allocation[..set.vectors[c]] {
            *a = match set.allocation[c] {
                5 => bits.take(4) as u8,
                6 => bits.take(5) as u8,
                book => books.allocation[book].take(bits)? as u8,
            };
            if *a > 26 {
                return None;
            }
        }
    }
    let mut transient = vec![[0usize; BANDS]; channels];
    if parts > 1 {
        for c in 0..channels {
            for n in (0..set.vectors[c]).filter(|&n| allocation[c][n] > 0) {
                transient[c][n] = books.transient[set.transient[c]].take(bits)?.into();
            }
        }
    }
    let mut scales = vec![[[0.0f32; 2]; BANDS]; channels];
    for c in 0..channels {
        let mut sum = 0i32;
        let mut next = |bits: &mut Bits| {
            let kind = set.scales[c];
            sum = match kind {
                5 => bits.take(6) as i32,
                6 => bits.take(7) as i32,
                _ => sum + i32::from(books.scales[kind].take(bits)? as i8),
            };
            let index = if kind == 6 { sum } else { 2 * sum };
            tables::LEVELS.get(usize::try_from(index).ok()?).map(|&v| v as f32)
        };
        for n in 0..set.vectors[c] {
            if allocation[c][n] > 0 {
                scales[c][n][0] = next(bits)?;
                if transient[c][n] > 0 {
                    scales[c][n][1] = next(bits)?;
                }
            }
        }
        for n in set.vectors[c]..set.active[c] {
            scales[c][n][0] = next(bits)?;
        }
    }
    let shared = joint::<BANDS>(bits, &set.source, active)?;
    if bass.is_some() && header.dynamics {
        bits.skip(8);
    }
    if header.crc {
        bits.skip(16);
    }

    for c in 0..channels {
        for n in set.vectors[c]..set.active[c] {
            let vector = tables::shape(bits.take(10) as usize);
            for (m, &v) in vector[..8 * parts].iter().enumerate() {
                bands[before + c].set(at + m, n, f32::from(v) / 16.0 * scales[c][n][0]);
            }
        }
    }
    if let Some(bass) = bass.as_mut().filter(|_| header.bass > 0) {
        let values: Vec<i32> = (0..2 * header.bass * parts).map(|_| bits.signed(8)).collect();
        let scale = *tables::LEVELS.get(bits.take(8) as usize)? as f32 * 0.035;
        if bass.whole {
            let scale = (scale * 16.0).round();
            bass.list.extend(values.iter().map(|&v| (v as f32 * scale / 16.0).floor()));
        } else {
            bass.list.extend(values.iter().map(|&v| v as f32 * scale));
        }
    }
    let steps = if header.lossless { &tables::FINE_STEPS } else { &tables::STEPS };
    for part in 0..parts {
        for c in 0..channels {
            for n in 0..set.vectors[c] {
                let kind = usize::from(allocation[c][n]);
                let mut values = [0i32; 8];
                let mut scale = 0.0;
                if kind > 0 {
                    samples(bits, kind, set.select[c], &mut values)?;
                    let late = transient[c][n] > 0 && part >= transient[c][n];
                    scale = steps[kind] as f32 / (1 << 22) as f32 * scales[c][n][usize::from(late)];
                    scale *= set.adjust[c].get(kind - 1).copied().unwrap_or(1.0);
                }
                let first = at + 8 * part;
                let bands = &mut bands[before + c];
                for (m, &v) in values.iter().enumerate() {
                    bands.set(first + m, n, v as f32 * scale);
                }
                if let Some(index) = predicted[c][n] {
                    bands.predict(first, n, tables::predictor(index));
                }
            }
        }
        for c in 0..channels {
            for n in set.vectors[c]..set.active[c] {
                if let Some(index) = predicted[c][n] {
                    bands[before + c].predict(at + 8 * part, n, tables::predictor(index));
                }
            }
        }
        if (part + 1 == parts || header.checks) && bits.take(16) != 0xffff {
            return None;
        }
    }
    for c in 0..channels {
        let Some(source) = set.source[c] else { continue };
        for n in set.active[c]..active[source] {
            let [from, to] = bands.get_disjoint_mut([source, before + c]).ok()?;
            to.copy(from, at..at + 8 * parts, n, shared[c][n]);
        }
    }
    (!bits.overrun()).then_some(Part { parts, transient })
}

/// The strength of the bands that are copies of another channel.
pub fn joint<const N: usize>(bits: &mut Bits, source: &[Option<usize>], active: &[usize]) -> Option<Vec<[f32; N]>> {
    let books: Vec<u32> = source.iter().map(|s| if s.is_some() { bits.take(3) } else { 0 }).collect();
    let mut shared = vec![[0.0; N]; source.len()];
    let before = active.len() - source.len();
    for (c, source) in source.iter().enumerate() {
        let Some(source) = *source else { continue };
        for n in active[before + c]..active[source] {
            let index = match books[c] {
                5 => bits.take(6) as i32,
                6 => bits.take(7) as i32,
                7 => return None,
                book => i32::from(BOOKS.scales[book as usize].take(bits)? as i8),
            };
            shared[c][n] = *tables::JOINT.get(usize::try_from(index + 64).ok()?)?;
        }
    }
    Some(shared)
}

/// A number from one of the codebooks for samples.
pub fn sample(bits: &mut Bits, kind: usize, book: usize) -> Option<i32> {
    Some((BOOKS.samples[SAMPLE_BOOKS[kind - 1].0 + book].take(bits)? as i8).into())
}

/// Eight samples in a band.
pub fn samples(bits: &mut Bits, kind: usize, select: [u8; 10], values: &mut [i32; 8]) -> Option<()> {
    let book = select.get(kind - 1).map_or(0, |&s| s.into());
    match SAMPLE_BOOKS.get(kind - 1) {
        Some(&(first, count)) if book < count => {
            let codes = &BOOKS.samples[first + book];
            for value in values {
                *value = (codes.take(bits)? as i8).into();
            }
        }
        _ => match BLOCKS.get(kind - 1) {
            Some(&(levels, size)) => {
                for four in values.chunks_exact_mut(4) {
                    let mut code = bits.take(size);
                    for value in four {
                        *value = (code % levels) as i32 - (levels / 2) as i32;
                        code /= levels;
                    }
                    if code > 0 {
                        return None;
                    }
                }
            }
            None => values.iter_mut().for_each(|v| *v = bits.signed(kind as u32 - 3)),
        },
    }
    Some(())
}

/// The core of a frame. The extensions follow the same division.
pub fn frame(
    bits: &mut Bits, header: &Header, set: &Set, subframes: usize, bands: &mut [Bands], bass: &mut BassValues,
) -> Option<Vec<Part>> {
    bands.iter_mut().for_each(|b| b.next(header.slots, header.remembers));
    let (mut at, mut parts) = (0, Vec::new());
    for _ in 0..subframes {
        let count = bits.take(2) as usize + 1;
        bits.skip(3);
        if at + 8 * count > header.slots {
            return None;
        }
        parts.push(subframe(bits, header, set, &set.active, count, at, bands, Some(bass))?);
        at += 8 * count;
    }
    Some(parts)
}

/// More channels, with the same division as the core.
pub fn extra(
    bits: &mut Bits, header: &Header, set: &Set, active: &[usize], parts: &[Part], bands: &mut [Bands],
) -> Option<Vec<Part>> {
    let own = active.len() - set.channels();
    bands[own..].iter_mut().for_each(|b| b.next(header.slots, header.remembers));
    let (mut at, mut list) = (0, Vec::new());
    for part in parts {
        list.push(subframe(bits, header, set, active, part.parts, at, bands, None)?);
        at += 8 * part.parts;
    }
    Some(list)
}

/// The audio header in the core: the number of subframes and how the channels are coded.
pub fn set(bits: &mut Bits, header: &Header) -> Option<(usize, Set)> {
    let subframes = bits.take(4) as usize + 1;
    let channels = bits.take(3) as usize + 1;
    let set = Set::read(bits, channels, 0, 0)?;
    if header.crc {
        bits.skip(16);
    }
    Some((subframes, set))
}
