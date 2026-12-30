//! MPEG audio layer 3, MP3 (ISO 11172-3 and 13818-3, and the unofficial 2.5).
//! The frames are found in `mp2`; here a frame becomes 32 frequency bands per sample.
mod codes;
mod tables;

use super::bits::{Bits, Codes};
use super::mp2::Header;
use std::f64::consts::PI;
use tables::{Bands, bands};

const LINES: usize = 576;
/// A frame may fetch bits from this far back in the stream.
const RESERVOIR: usize = 511;

/// Silence that the encoder says it has added, in samples per channel.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Padding {
    pub start: usize,
    pub end: usize,
}

/// A granule for one channel, the way it is stated in the frame header.
#[derive(Default, Clone, Copy)]
struct Granule {
    bits: usize,
    pairs: usize,
    gain: i32,
    compress: usize,
    /// 0 to 3, where 2 is three short blocks.
    kind: u8,
    mixed: bool,
    tables: [u8; 3],
    /// Where the second and third regions start.
    regions: [usize; 2],
    sub_gain: [i32; 3],
    preflag: bool,
    /// The scale factors are counted in half or whole steps.
    coarse: bool,
    second_quads: bool,
}

impl Granule {
    /// This many lines belong to long blocks, and there are this many long and short bands.
    fn split(&self, bands: &Bands, low: bool) -> (usize, usize) {
        match (self.kind, self.mixed) {
            (2, false) => (0, 0),
            (2, true) => {
                // Mixed blocks always have long blocks in the two lowest subbands.
                let long = if low { 6 } else { 8 };
                (usize::from(bands.long[long]), long)
            }
            _ => (LINES, 22),
        }
    }
}

struct Channel {
    /// The second half of the previous granule.
    overlap: [f32; LINES],
    /// The scale factors in the previous granule: they can apply again.
    scales: [u8; 40],
}

pub struct Layer3 {
    reservoir: Vec<u8>,
    channels: [Channel; 2],
    pairs: Vec<Option<Codes>>,
    quads: Codes,
    /// Value to the power of 4/3.
    powers: Vec<f32>,
    /// Cosines and windows for long blocks of each kind, and for short ones.
    long: [Vec<[f32; 18]>; 4],
    short: [[f32; 6]; 12],
    alias: [(f32, f32); 8],
    /// From the encoder's own frame, if there was one.
    pub padding: Option<Padding>,
}

impl Layer3 {
    pub fn new() -> Self {
        use codes::*;
        let mut pairs: Vec<Option<Codes>> = (0..32).map(|_| None).collect();
        for (n, codes) in [
            (1, T1), (2, T2), (3, T3), (5, T5), (6, T6), (7, T7), (8, T8), (9, T9), (10, T10), (11, T11),
            (12, T12), (13, T13), (15, T15), (16, T16), (24, T24),
        ] {
            pairs[n] = Some(Codes::ordered(codes));
        }
        let quads: Vec<_> = tables::QUADS.iter().zip(0..).map(|(&(code, length), n)| (n, code, length)).collect();
        let sine = |n: f64, size: f64| (PI / size * (n + 0.5)).sin();
        let window = |kind: usize, i: usize| match (kind, i) {
            (1, 18..=23) | (3, 12..=17) => 1.0,
            (1, 24..=29) => sine(i as f64 - 18.0, 12.0),
            (1, 30..) | (3, 0..=5) => 0.0,
            (3, 6..=11) => sine(i as f64 - 6.0, 12.0),
            _ => sine(i as f64, 36.0),
        };
        let cosine = |n: usize, i: usize, k: usize| {
            (PI / (2 * n) as f64 * ((2 * i + 1 + n / 2) * (2 * k + 1)) as f64).cos()
        };
        Self {
            reservoir: Vec::new(),
            channels: std::array::from_fn(|_| Channel { overlap: [0.0; LINES], scales: [0; 40] }),
            pairs,
            quads: Codes::new(&quads),
            powers: (0..8207).map(|v| f64::from(v).powf(4.0 / 3.0) as f32).collect(),
            long: std::array::from_fn(|kind| {
                (0..36).map(|i| std::array::from_fn(|k| (cosine(36, i, k) * window(kind, i)) as f32)).collect()
            }),
            short: std::array::from_fn(|i| {
                std::array::from_fn(|k| (cosine(12, i, k) * sine(i as f64, 12.0)) as f32)
            }),
            alias: tables::ALIAS.map(|c| {
                let length = (1.0 + c * c).sqrt();
                ((1.0 / length) as f32, (c / length) as f32)
            }),
            padding: None,
        }
    }

    /// Something was lost before the next frame.
    pub fn reset(&mut self) {
        self.reservoir.clear();
        for channel in &mut self.channels {
            channel.overlap = [0.0; LINES];
        }
    }

    /// The first frame is often the encoder's notes and no audio.
    pub(super) fn note(&mut self, h: &Header, frame: &[u8]) -> bool {
        let body = &frame[h.body().min(frame.len())..];
        let side = side_length(h);
        // Another encoder writes its notes in the same place for all kinds.
        if frame.get(36..).is_some_and(|d| d.starts_with(b"VBRI")) {
            return true;
        }
        let Some(tag) = body.get(side..) else { return false };
        if !tag.starts_with(b"Xing") && !tag.starts_with(b"Info") || body[..side].iter().any(|&b| b != 0) {
            return false;
        }
        let flags = tag.get(7).copied().unwrap_or(0);
        let at = 8 + [4, 4, 100, 4].iter().zip(0..).filter(|(_, n)| flags >> n & 1 != 0).map(|(s, _)| s).sum::<usize>();
        // After the name of the encoder: delay and padding, twelve bits each.
        if let Some(d) = tag.get(at + 21..at + 24) {
            let both = usize::from(d[0]) << 16 | usize::from(d[1]) << 8 | usize::from(d[2]);
            self.padding = Some(Padding { start: both >> 12, end: both & 0xfff });
        }
        true
    }

    /// 32 frequency bands for each channel and time point. False if the frame could not be decoded.
    pub(super) fn decode(&mut self, h: &Header, frame: &[u8], mut out: impl FnMut(usize, usize, &[f32; 32])) -> bool {
        let channels = h.format.channels;
        let parts = if h.half_rate { 1 } else { 2 };
        let side = side_length(h);
        let start = h.body();
        let main = frame.get(start + side..).unwrap_or(&[]);
        let (back, reuse, granules) = side_info(h, frame.get(start..start + side).unwrap_or(&[]));
        let from = self.reservoir.len().checked_sub(back);
        self.reservoir.extend_from_slice(main);
        let mut whole = from.is_some() && granules.is_some();
        let granules = granules.unwrap_or_default();
        let data = std::mem::take(&mut self.reservoir);
        let mut bits = Bits::new(&data[from.unwrap_or(0)..]);
        for part in 0..parts {
            let mut lines = [[0.0f32; LINES]; 2];
            let mut filled = [0; 2];
            for ch in 0..channels {
                if !whole {
                    break;
                }
                let granule = &granules[part][ch];
                let end = bits.at + granule.bits;
                let kept = if part == 1 { reuse[ch] } else { 0 };
                let limits = self.scale_factors(h, granule, ch, kept, &mut bits);
                match self.values(h, granule, ch, &mut bits, end, &mut lines[ch]) {
                    Some(count) if !bits.overrun() && end <= data.len() * 8 => filled[ch] = count,
                    _ => {
                        whole = false;
                        lines = [[0.0; LINES]; 2];
                        break;
                    }
                }
                bits.at = end;
                if ch == 1 {
                    let [left, right] = &mut lines;
                    self.stereo(h, granule, &limits, filled[1], left, right);
                    filled = [filled[0].max(filled[1]); 2];
                }
            }
            for (ch, lines) in lines.iter_mut().enumerate().take(channels) {
                let granule = Granule { ..granules[part][ch] };
                self.hybrid(h, &granule, ch, lines, |n, bands| out(ch, part * 18 + n, bands));
            }
        }
        self.reservoir = data;
        let extra = self.reservoir.len().saturating_sub(RESERVOIR);
        self.reservoir.drain(..extra);
        whole
    }

    /// Gives for the right channel which value in each band means "no position".
    fn scale_factors(&mut self, h: &Header, g: &Granule, ch: usize, reuse: u8, bits: &mut Bits) -> [u8; 40] {
        let scales = &mut self.channels[ch].scales;
        let mut limits = [7u8; 40];
        let layout = match (g.kind, g.mixed) {
            (2, false) => 1,
            (2, true) => 2,
            _ => 0,
        };
        if h.half_rate {
            let c = g.compress;
            let (sizes, counts) = if ch == 1 && h.intensity {
                let c = c >> 1;
                match c {
                    0..180 => ([c / 36, c % 36 / 6, c % 6, 0], 3),
                    180..244 => ([(c - 180) >> 4, (c - 180) >> 2 & 3, (c - 180) & 3, 0], 4),
                    _ => ([(c - 244) / 3, (c - 244) % 3, 0, 0], 5),
                }
            } else {
                match c {
                    0..400 => ([(c >> 4) / 5, (c >> 4) % 5, c >> 2 & 3, c & 3], 0),
                    400..500 => ([((c - 400) >> 2) / 5, ((c - 400) >> 2) % 5, (c - 400) & 3, 0], 1),
                    _ => ([(c - 500) / 3, (c - 500) % 3, 0, 0], 2),
                }
            };
            scales.fill(0);
            let mut at = 0;
            for (size, count) in sizes.into_iter().zip(tables::SCALE_COUNTS[counts][layout]) {
                for _ in 0..count {
                    scales[at] = bits.take(size as u32) as u8;
                    // Without bits the position is always the center.
                    limits[at] = if size == 0 { u8::MAX } else { (1 << size) - 1 };
                    at += 1;
                }
            }
        } else {
            let (low, high) = tables::SCALE_BITS[g.compress & 15];
            let (first, all) = [(11, 21), (18, 36), (17, 35)][layout];
            if layout > 0 {
                for (n, scale) in scales.iter_mut().enumerate().take(all) {
                    *scale = bits.take(if n < first { low } else { high }) as u8;
                }
            } else {
                for (group, range) in [0..6, 6..11, 11..16, 16..21].into_iter().enumerate() {
                    if reuse >> (3 - group) & 1 == 0 {
                        let size = if range.start < first { low } else { high };
                        scales[range].fill_with(|| bits.take(size) as u8);
                    }
                }
            }
            scales[all..].fill(0);
        }
        limits
    }

    /// Reads and scales the values. Gives how many lines are not zero.
    fn values(
        &self, h: &Header, g: &Granule, ch: usize, bits: &mut Bits, end: usize, lines: &mut [f32; LINES],
    ) -> Option<usize> {
        let bands = bands(h.format.rate);
        let (long_lines, long) = g.split(bands, h.half_rate);
        // The scale for each line, computed band by band.
        let mut gains = [0.0f32; LINES];
        let scales = &self.channels[ch].scales;
        let step = if g.coarse { 4 } else { 2 };
        let gain = |quarters: i32| 2f64.powf(f64::from(quarters) / 4.0) as f32;
        let base = g.gain - 210 - if h.middle { 2 } else { 0 };
        for band in 0..long {
            let extra = if g.preflag { tables::PRETAB[band] } else { 0 };
            let scale = if band < 21 { scales[band] } else { 0 };
            let range = usize::from(bands.long[band])..usize::from(bands.long[band + 1]);
            gains[range].fill(gain(base - step * i32::from(scale + extra)));
        }
        if long_lines < LINES {
            let skip = if long > 0 { 3 } else { 0 };
            for band in skip..13 {
                let (from, to) = (usize::from(bands.short[band]), usize::from(bands.short[band + 1]));
                for window in 0..3 {
                    let scale = if band < 12 { scales[long + (band - skip) * 3 + window] } else { 0 };
                    let at = 3 * from + window * (to - from);
                    gains[at..at + to - from]
                        .fill(gain(base - 8 * g.sub_gain[window] - step * i32::from(scale)));
                }
            }
        }

        let mut filled = 0;
        let big = 2 * g.pairs;
        let mut at = 0;
        for (n, table) in g.tables.into_iter().enumerate() {
            let stop = [g.regions[0], g.regions[1], LINES][n].min(big);
            if table == 0 {
                at = at.max(stop);
                continue;
            }
            let (codes, extra) = match table {
                0..16 => (self.pairs[usize::from(table)].as_ref()?, 0),
                16..24 => (self.pairs[16].as_ref()?, tables::LINBITS[usize::from(table) - 16]),
                _ => (self.pairs[24].as_ref()?, tables::LINBITS[usize::from(table) - 16]),
            };
            while at < stop {
                let pair = codes.take(bits)?;
                for value in [pair >> 4, pair & 15] {
                    if value != 0 {
                        let more = if value == 15 { bits.take(extra.into()) } else { 0 };
                        let power = self.powers[usize::from(value) + more as usize] * gains[at];
                        lines[at] = if bits.flag() { -power } else { power };
                        filled = at + 1;
                    }
                    at += 1;
                }
                if bits.at > end {
                    return None;
                }
            }
        }
        while at + 4 <= LINES && bits.at < end {
            let before = bits.clone();
            let quad = if g.second_quads { 15 - bits.take(4) as u16 } else { self.quads.take(bits)? };
            let mut four = [0.0; 4];
            for (n, line) in four.iter_mut().enumerate() {
                if quad >> (3 - n) & 1 != 0 {
                    *line = if bits.flag() { -gains[at + n] } else { gains[at + n] };
                }
            }
            if bits.at > end {
                // Padding, not a value.
                *bits = before;
                break;
            }
            lines[at..at + 4].copy_from_slice(&four);
            if quad != 0 {
                filled = at + 4 - quad.trailing_zeros() as usize;
            }
            at += 4;
        }
        Some(filled)
    }

    /// From mid and side, or one channel and a position, to left and right.
    fn stereo(
        &self, h: &Header, g: &Granule, limits: &[u8; 40], filled: usize, left: &mut [f32; LINES],
        right: &mut [f32; LINES],
    ) {
        let middle = |left: &mut [f32], right: &mut [f32]| {
            for (l, r) in left.iter_mut().zip(right) {
                (*l, *r) = (*l + *r, *l - *r);
            }
        };
        if !h.intensity {
            if h.middle {
                middle(left, right);
            }
            return;
        }
        let bands = bands(h.format.rate);
        let (long_lines, long) = g.split(bands, h.half_rate);
        let scales = &self.channels[1].scales;
        let skip = if long > 0 { 3 } else { 0 };
        // The last band that the right channel uses in each of the short blocks.
        let last = [0, 1, 2].map(|window| {
            (skip..13).rev().find(|&band| {
                let (from, to) = (usize::from(bands.short[band]), usize::from(bands.short[band + 1]));
                let at = 3 * from + window * (to - from);
                right[at..at + to - from].iter().any(|&v| v != 0.0)
            })
        });
        let mut place = |range: std::ops::Range<usize>, scale: Option<usize>| {
            let (left, right) = (&mut left[range.clone()], &mut right[range]);
            let pair = scale.filter(|&n| scales[n] != limits[n]).map(|n| {
                let position = scales[n];
                let (l, r) = if h.half_rate {
                    // One of the sides is lowered, in steps of 1.5 or 3 dB.
                    let step = if g.compress & 1 != 0 { -0.5f64 } else { -0.25 };
                    let lower = (step * f64::from(position.div_ceil(2))).exp2();
                    if position % 2 == 1 { (lower, 1.0) } else { (1.0, lower) }
                } else {
                    let angle = f64::from(position) * PI / 12.0;
                    let (sine, cosine) = angle.sin_cos();
                    (sine / (sine + cosine), cosine / (sine + cosine))
                };
                // Left is already lowered if the rest is mid and side.
                let undo = if h.middle { std::f64::consts::SQRT_2 } else { 1.0 };
                ((l * undo) as f32, (r * undo) as f32)
            });
            match pair {
                Some((l, r)) => {
                    for (a, b) in left.iter_mut().zip(right) {
                        (*a, *b) = (*a * l, *a * r);
                    }
                }
                None if h.middle => middle(left, right),
                None => {}
            }
        };
        // The position is only stated for the bands above the last one that the right channel uses.
        let mut open = true;
        if long_lines < LINES {
            for band in skip..13 {
                let (from, to) = (usize::from(bands.short[band]), usize::from(bands.short[band + 1]));
                for (window, last) in last.iter().enumerate() {
                    let at = 3 * from + window * (to - from);
                    // The topmost band has no position of its own, but takes the one below.
                    let scale = long + (band.min(11) - skip) * 3 + window;
                    place(at..at + to - from, last.is_none_or(|last| band > last).then_some(scale));
                }
            }
            open = last.iter().all(|l| l.is_none());
        }
        for band in 0..long {
            let (from, to) = (usize::from(bands.long[band]), usize::from(bands.long[band + 1]));
            place(from..to, (open && from >= filled).then_some(band.min(20)));
        }
    }

    /// From 576 lines to 18 samples in each of 32 subbands.
    fn hybrid(
        &mut self, h: &Header, g: &Granule, ch: usize, lines: &mut [f32; LINES], mut out: impl FnMut(usize, &[f32; 32]),
    ) {
        let bands = bands(h.format.rate);
        let (long_lines, long) = g.split(bands, h.half_rate);
        if long_lines < LINES {
            // The short blocks come after one another in each band: interleave them.
            let unordered = *lines;
            for band in if long > 0 { 3 } else { 0 }..13 {
                let (from, to) = (usize::from(bands.short[band]), usize::from(bands.short[band + 1]));
                for n in 0..to - from {
                    for window in 0..3 {
                        lines[3 * (from + n) + window] = unordered[3 * from + window * (to - from) + n];
                    }
                }
            }
        }
        let smooth = match (g.kind, g.mixed) {
            (2, false) => 0,
            (2, true) => 1,
            _ => 31,
        };
        for edge in 1..=smooth {
            for (n, &(near, far)) in self.alias.iter().enumerate() {
                let (a, b) = (18 * edge - 1 - n, 18 * edge + n);
                (lines[a], lines[b]) = (lines[a] * near - lines[b] * far, lines[b] * near + lines[a] * far);
            }
        }
        let mut slots = [[0.0f32; 32]; 18];
        let overlap = &mut self.channels[ch].overlap;
        for band in 0..32 {
            let input: &[f32; 18] = lines[18 * band..].first_chunk().unwrap();
            let kept: &mut [f32; 18] = overlap[18 * band..].first_chunk_mut().unwrap();
            let mut time = [0.0f32; 36];
            let kind = if g.mixed && band < 2 { 0 } else { g.kind };
            if input.iter().all(|&v| v == 0.0) {
                // Nothing to compute.
            } else if kind == 2 {
                for window in 0..3 {
                    for (i, row) in self.short.iter().enumerate() {
                        time[6 + 6 * window + i] +=
                            row.iter().enumerate().map(|(k, c)| c * input[3 * k + window]).sum::<f32>();
                    }
                }
            } else {
                for (value, row) in time.iter_mut().zip(&self.long[usize::from(kind)]) {
                    *value = row.iter().zip(input).map(|(c, v)| c * v).sum();
                }
            }
            for n in 0..18 {
                let value = time[n] + kept[n];
                slots[n][band] = if n % 2 == 1 && band % 2 == 1 { -value } else { value };
                kept[n] = time[18 + n];
            }
        }
        for (n, bands) in slots.iter().enumerate() {
            out(n, bands);
        }
    }
}

fn side_length(h: &Header) -> usize {
    match (h.half_rate, h.format.channels) {
        (false, 1) => 17,
        (false, _) => 32,
        (true, 1) => 9,
        (true, _) => 17,
    }
}

/// How far back the bits start, which scale factors apply again, and the
/// granules. No granules if something is impossible.
fn side_info(h: &Header, data: &[u8]) -> (usize, [u8; 2], Option<[[Granule; 2]; 2]>) {
    let channels = h.format.channels;
    let mut bits = Bits::new(data);
    let mut reuse = [0; 2];
    let back = if h.half_rate {
        let back = bits.take(8);
        bits.skip(channels);
        back
    } else {
        let back = bits.take(9);
        bits.skip(if channels == 1 { 5 } else { 3 });
        reuse[..channels].fill_with(|| bits.take(4) as u8);
        back
    };
    let bands = bands(h.format.rate);
    let mut granules = [[Granule::default(); 2]; 2];
    let mut sound = true;
    for part in granules.iter_mut().take(if h.half_rate { 1 } else { 2 }) {
        for g in part.iter_mut().take(channels) {
            g.bits = bits.take(12) as usize;
            g.pairs = bits.take(9) as usize;
            g.gain = bits.take(8) as i32;
            g.compress = bits.take(if h.half_rate { 9 } else { 4 }) as usize;
            if bits.flag() {
                g.kind = bits.take(2) as u8;
                g.mixed = bits.flag();
                g.tables = [bits.take(5) as u8, bits.take(5) as u8, 0];
                g.sub_gain = [0; 3].map(|_| bits.take(3) as i32);
                let first = match g.kind {
                    2 if h.format.rate == 8000 => 72,
                    2 => 36,
                    _ => bands.long[8].into(),
                };
                g.regions = [first, LINES];
                sound &= g.kind != 0;
            } else {
                g.tables = [0; 3].map(|_| bits.take(5) as u8);
                let first = bits.take(4) as usize + 1;
                let second = first + bits.take(3) as usize + 1;
                g.regions = [first, second].map(|n| bands.long[n.min(22)].into());
            }
            g.preflag = if h.half_rate { g.compress >= 500 } else { bits.flag() };
            g.coarse = bits.flag();
            g.second_quads = bits.flag();
            sound &= g.pairs <= LINES / 2 && !g.tables.iter().any(|t| matches!(t, 4 | 14));
        }
    }
    if h.half_rate && h.intensity {
        granules[0][1].preflag = false;
    }
    (back as usize, reuse, (sound && !bits.overrun()).then_some(granules))
}
