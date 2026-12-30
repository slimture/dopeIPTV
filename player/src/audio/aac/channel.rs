//! One channel's data in a frame: reading, rescaling, noise, stereo and TNS.
use super::filterbank::Sequence;
use super::huffman::{Bits, books};
use super::tables;
use std::f32::consts::PI;
use std::ops::Range;
use std::sync::OnceLock;

/// The frame is broken, or violates the standard.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Broken;

pub const ZERO: u8 = 0;
pub const NOISE: u8 = 13;
pub const INTENSITY_OUT: u8 = 14;
pub const INTENSITY_IN: u8 = 15;

pub const MAX_BANDS: usize = 51;
/// One value for each window group and band.
pub type Grid<T> = [[T; MAX_BANDS]; 8];

/// Windows and bands, can be shared by two channels.
#[derive(Clone)]
pub struct Info {
    pub sequence: Sequence,
    pub shape: usize,
    pub bands: usize,
    /// The first window and the count, for each group.
    pub groups: Vec<(usize, usize)>,
    pub offsets: &'static [u16],
    pub(super) tns_bands: usize,
}

impl Info {
    pub fn read(bits: &mut Bits, rate_index: usize) -> Result<Self, Broken> {
        bits.skip(1);
        let sequence = [Sequence::Long, Sequence::Start, Sequence::Short, Sequence::Stop][bits.take(2) as usize];
        let shape = bits.take(1) as usize;
        let short = sequence == Sequence::Short;
        let (offsets, tns_bands) = tables::bands(rate_index, short);
        let bands = bits.take(if short { 4 } else { 6 }) as usize;
        let mut groups = vec![(0, 1)];
        if short {
            for window in 1..8 {
                if bits.flag() {
                    groups.last_mut().unwrap().1 += 1;
                } else {
                    groups.push((window, 1));
                }
            }
        } else if bits.flag() {
            return Err(Broken); // Prediction does not exist in LC.
        }
        if bands >= offsets.len() {
            return Err(Broken);
        }
        Ok(Self { sequence, shape, bands, groups, offsets, tns_bands })
    }

    /// All groups and bands that are sent.
    pub fn cells(&self) -> impl Iterator<Item = (usize, usize)> + use<> {
        let bands = self.bands;
        (0..self.groups.len()).flat_map(move |g| (0..bands).map(move |b| (g, b)))
    }

    /// Where a band is in the spectrum, one piece for each window in the group.
    pub fn ranges(&self, group: usize, band: usize) -> impl Iterator<Item = Range<usize>> + use<> {
        let (first, count) = self.groups[group];
        let (low, high) = (usize::from(self.offsets[band]), usize::from(self.offsets[band + 1]));
        (first..first + count).map(move |w| w * 128 + low..w * 128 + high)
    }
}

struct Filter {
    window: usize,
    range: Range<usize>,
    backwards: bool,
    factors: Vec<f32>,
}

pub struct Channel {
    pub info: Info,
    pub books: Grid<u8>,
    pub factors: Grid<i16>,
    filters: Vec<Filter>,
    pub spectrum: Vec<f32>,
}

/// All values that can be sent, to the power of four thirds.
pub(super) fn powers() -> &'static [f32] {
    static POWERS: OnceLock<Vec<f32>> = OnceLock::new();
    POWERS.get_or_init(|| (0..=8191).map(|q| f64::from(q).powf(4.0 / 3.0) as f32).collect())
}

fn gain(factor: i16) -> f32 {
    (f32::from(factor) * 0.25).exp2()
}

/// Number of values in a code word, whether the signs are in the code, and the largest value.
pub(super) const SHAPES: [(usize, bool, i32); 11] = [
    (4, true, 1), (4, true, 1), (4, false, 2), (4, false, 2), (2, true, 4), (2, true, 4),
    (2, false, 7), (2, false, 7), (2, false, 12), (2, false, 12), (2, false, 16),
];

impl Channel {
    /// `info` when two channels share windows.
    pub fn read(bits: &mut Bits, rate_index: usize, info: Option<Info>) -> Result<Self, Broken> {
        let global = bits.take(8) as i32;
        let info = match info {
            Some(info) => info,
            None => Info::read(bits, rate_index)?,
        };
        let long = info.sequence != Sequence::Short;
        let books = read_books(bits, &info)?;
        let factors = read_factors(bits, &info, &books, global)?;
        let pulses = if bits.flag() {
            if !long {
                return Err(Broken);
            }
            read_pulses(bits, &info)?
        } else {
            Vec::new()
        };
        let filters = if bits.flag() { read_filters(bits, &info)? } else { Vec::new() };
        if bits.flag() {
            return Err(Broken); // Gain control belongs to SSR.
        }
        let mut levels = [0i16; 1024];
        read_levels(bits, &info, &books, &mut levels)?;
        for (at, amount) in pulses {
            levels[at] += if levels[at] > 0 { amount } else { -amount };
        }
        let mut spectrum = vec![0.0; 1024];
        let powers = powers();
        for (g, b) in info.cells() {
            if books[g][b] == ZERO || books[g][b] >= NOISE {
                continue;
            }
            let gain = gain(factors[g][b] - 100);
            for range in info.ranges(g, b) {
                for (out, &level) in spectrum[range.clone()].iter_mut().zip(&levels[range]) {
                    let power = powers[usize::from(level.unsigned_abs()).min(8191)] * gain;
                    *out = if level < 0 { -power } else { power };
                }
            }
        }
        Ok(Self { info, books, factors, filters, spectrum })
    }

    /// Bands that are only sent as a strength are filled with noise.
    pub fn add_noise(&mut self, seed: &mut u32) {
        for (g, b) in self.info.cells() {
            if self.books[g][b] == NOISE {
                for range in self.info.ranges(g, b) {
                    let band = &mut self.spectrum[range];
                    let mut energy = 0.0;
                    for value in &mut *band {
                        *seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                        *value = (*seed as i32 >> 8) as f32;
                        energy += *value * *value;
                    }
                    let scale = gain(self.factors[g][b]) / energy.max(1.0).sqrt();
                    band.iter_mut().for_each(|v| *v *= scale);
                }
            }
        }
    }

    pub fn shape_noise(&mut self) {
        for filter in &self.filters {
            let spectrum = &mut self.spectrum[filter.window * 128..][filter.range.clone()];
            let order = filter.factors.len();
            for i in 0..spectrum.len() {
                let mut value = spectrum[if filter.backwards { spectrum.len() - 1 - i } else { i }];
                for (k, factor) in filter.factors.iter().enumerate().take(order.min(i)) {
                    let before = i - 1 - k;
                    let at = if filter.backwards { spectrum.len() - 1 - before } else { before };
                    value -= factor * spectrum[at];
                }
                let at = if filter.backwards { spectrum.len() - 1 - i } else { i };
                spectrum[at] = value;
            }
        }
    }
}

fn read_books(bits: &mut Bits, info: &Info) -> Result<Grid<u8>, Broken> {
    let mut books = [[ZERO; MAX_BANDS]; 8];
    let size = if info.sequence == Sequence::Short { 3 } else { 5 };
    for row in books.iter_mut().take(info.groups.len()) {
        let mut at = 0;
        while at < info.bands {
            let book = bits.take(4) as u8;
            let mut length = 0;
            loop {
                let part = bits.take(size) as usize;
                length += part;
                if part != (1 << size) - 1 {
                    break;
                }
            }
            if book == 12 || at + length > info.bands || bits.overrun() {
                return Err(Broken);
            }
            row[at..at + length].fill(book);
            at += length;
        }
    }
    Ok(books)
}

fn read_factors(bits: &mut Bits, info: &Info, books: &Grid<u8>, global: i32) -> Result<Grid<i16>, Broken> {
    let mut factors = [[0; MAX_BANDS]; 8];
    let (mut factor, mut noise, mut position) = (global, global - 90, 0);
    let mut first_noise = true;
    for (g, b) in info.cells() {
        let mut step = || super::huffman::books().factors.read(bits) as i32 - 60;
        factors[g][b] = match books[g][b] {
            ZERO => 0,
            NOISE => {
                noise += if std::mem::take(&mut first_noise) { bits.take(9) as i32 - 256 } else { step() };
                noise.clamp(-100, 155) as i16
            }
            INTENSITY_OUT | INTENSITY_IN => {
                position += step();
                position.clamp(-155, 100) as i16
            }
            _ => {
                factor += step();
                if !(0..256).contains(&factor) {
                    return Err(Broken);
                }
                factor as i16
            }
        };
    }
    Ok(factors)
}

/// Peaks that are added afterwards: position and size.
fn read_pulses(bits: &mut Bits, info: &Info) -> Result<Vec<(usize, i16)>, Broken> {
    let count = bits.take(2) + 1;
    let start = bits.take(6) as usize;
    let mut at = usize::from(*info.offsets[..info.offsets.len() - 1].get(start).ok_or(Broken)?);
    (0..count)
        .map(|_| {
            at += bits.take(5) as usize;
            let amount = bits.take(4) as i16;
            if at < 1024 { Ok((at, amount)) } else { Err(Broken) }
        })
        .collect()
}

fn read_filters(bits: &mut Bits, info: &Info) -> Result<Vec<Filter>, Broken> {
    let short = info.sequence == Sequence::Short;
    let mut filters = Vec::new();
    let bands = info.offsets.len() - 1;
    for window in 0..if short { 8 } else { 1 } {
        let count = bits.take(if short { 1 } else { 2 });
        if count == 0 {
            continue;
        }
        let fine = bits.take(1);
        let mut top = bands;
        for _ in 0..count {
            let length = bits.take(if short { 4 } else { 6 }) as usize;
            let order = bits.take(if short { 3 } else { 5 }) as usize;
            let bottom = top.saturating_sub(length);
            if order > if short { 7 } else { 12 } {
                return Err(Broken);
            }
            if order > 0 {
                let backwards = bits.flag();
                let size = 3 + fine - bits.take(1);
                // The angles for positive and negative numbers are divided differently.
                let half = (1 << (2 + fine)) as f32;
                let mut factors: Vec<f32> = Vec::with_capacity(order);
                for m in 0..order {
                    let raw = (bits.take(size) << (32 - size)) as i32 >> (32 - size);
                    let steps = if raw >= 0 { half - 0.5 } else { half + 0.5 };
                    let reflection = (raw as f32 * PI / 2.0 / steps).sin();
                    let old = factors.clone();
                    for (i, factor) in factors.iter_mut().enumerate() {
                        *factor += reflection * old[m - 1 - i];
                    }
                    factors.push(reflection);
                }
                let limit = info.tns_bands.min(info.bands);
                let edge = |band: usize| usize::from(info.offsets[band.min(limit)]);
                if edge(bottom) < edge(top) {
                    filters.push(Filter { window, range: edge(bottom)..edge(top), backwards, factors });
                }
            }
            top = bottom;
        }
    }
    Ok(filters)
}

fn read_levels(bits: &mut Bits, info: &Info, books: &Grid<u8>, levels: &mut [i16; 1024]) -> Result<(), Broken> {
    /// The values of the code words, computed in advance.
    static DIGITS: OnceLock<Vec<Vec<[i16; 4]>>> = OnceLock::new();
    let digits = DIGITS.get_or_init(|| {
        let digits = |&(count, signed, most): &(usize, bool, i32)| {
            let (base, low) = if signed { (2 * most + 1, most) } else { (most + 1, 0) };
            (0..base.pow(count as u32))
                .map(|code| {
                    std::array::from_fn(|i| {
                        if i < count { (code / base.pow((count - 1 - i) as u32) % base - low) as i16 } else { 0 }
                    })
                })
                .collect()
        };
        SHAPES.iter().map(digits).collect()
    });
    for (g, b) in info.cells() {
        let book = books[g][b];
        if book == ZERO || book >= NOISE {
            continue;
        }
        let which = usize::from(book) - 1;
        let (count, signed, _) = SHAPES[which];
        let (code, digits) = (&books_for(which), &digits[which]);
        for range in info.ranges(g, b) {
            for out in levels[range].chunks_exact_mut(count) {
                let values = &digits[code.read(bits)];
                for (out, &value) in out.iter_mut().zip(values) {
                    *out = if !signed && value != 0 && bits.flag() { -value } else { value };
                }
                if book == 11 {
                    for out in out.iter_mut().filter(|v| v.abs() == 16) {
                        let mut size = 4;
                        while bits.flag() {
                            size += 1;
                            if size > 12 {
                                return Err(Broken);
                            }
                        }
                        *out = out.signum() * (bits.take(size) as i16 + (1 << size));
                    }
                }
            }
        }
        if bits.overrun() {
            return Err(Broken);
        }
    }
    Ok(())
}

fn books_for(which: usize) -> &'static super::huffman::Book {
    &books().spectrum[which]
}

/// How a channel pair is coupled, for each group and band.
pub struct Pairing {
    pub used: Grid<bool>,
    /// All bands are coupled without it being stated for each one.
    pub all: bool,
}

/// Converts back from mid and side, and from one channel with a direction.
pub fn unpair(left: &mut Channel, right: &mut Channel, pairing: &Pairing) {
    let info = left.info.clone();
    for (g, b) in info.cells() {
        let (used, a, c) = (pairing.used[g][b], left.books[g][b], right.books[g][b]);
        let intensity = c == INTENSITY_IN || c == INTENSITY_OUT;
        if !intensity && !(used && (a == NOISE) == (c == NOISE)) {
            continue;
        }
        let sign = if (c == INTENSITY_OUT) != (used && !pairing.all) { -1.0 } else { 1.0 };
        let scale = if intensity { sign * gain(-right.factors[g][b]) } else { gain(right.factors[g][b] - left.factors[g][b]) };
        for range in info.ranges(g, b) {
            let (l, r) = (&mut left.spectrum[range.clone()], &mut right.spectrum[range]);
            if intensity || c == NOISE {
                // Coupled noise is the same noise in both, each with its own strength.
                r.iter_mut().zip(l).for_each(|(r, l)| *r = *l * scale);
            } else {
                for (l, r) in l.iter_mut().zip(r) {
                    (*l, *r) = (*l + *r, *l - *r);
                }
            }
        }
    }
}
