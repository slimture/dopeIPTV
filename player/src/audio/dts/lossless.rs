//! XLL, the lossless extension (clause 8). The audio is either all here
//! or as what the core lacked.
//!
//! The text does not say how the bands above 48 kHz are put together. Of audio at 176.4 or
//! 192 kHz therefore only the first band is played, at half the rate (8.2.5).
use super::super::bits::Bits;
use super::crc;

const SYNC: u32 = 0x41a2_9547;
/// The core is clipped there, as it was when what it lacked was computed.
const MAX: f32 = (1 << 23) as f32;
/// More than this is never waiting to be decoded.
const MOST: usize = 1 << 21;

/// Collects the frames. A large frame can start long before it is to be played.
#[derive(Default)]
pub struct Buffer {
    data: Vec<u8>,
    synced: bool,
    wait: u32,
}

impl Buffer {
    pub fn clear(&mut self) {
        *self = Self::default();
    }

    /// Takes what is in an extension stream and gives the frame that is to be decoded now.
    pub fn next(&mut self, data: &[u8], sync: Option<(u32, usize)>) -> Option<Vec<u8>> {
        if !self.synced {
            let (delay, offset) = sync?;
            self.data = data.get(offset..)?.to_vec();
            (self.synced, self.wait) = (true, delay);
        } else {
            self.data.extend_from_slice(data);
        }
        if self.wait > 0 {
            self.wait -= 1;
            if self.data.len() > MOST {
                self.clear();
            }
            return None;
        }
        let zeros = self.data.iter().take(4).take_while(|b| **b == 0).count();
        self.data.drain(..zeros);
        let size = size(&self.data).filter(|&s| s <= self.data.len());
        let Some(size) = size else {
            self.clear();
            return None;
        };
        Some(self.data.drain(..size).collect())
    }
}

/// The size of the frame, if it starts here.
fn size(data: &[u8]) -> Option<usize> {
    let mut bits = Bits::new(data);
    if bits.take(32) != SYNC {
        return None;
    }
    bits.skip(4);
    let head = bits.take(8) as usize + 1;
    let field = bits.take(5) + 1;
    let size = bits.take(field) as usize + 1;
    (head > 6 && size > head && crc(data.get(4..head)?) == 0).then_some(size)
}

/// How a group has been mixed into the earlier ones: for each such channel how much
/// it was lowered, and the share of each channel in the group.
#[derive(Default)]
struct Mix {
    /// The inverse of the lowering, times 2^16.
    raise: Vec<i64>,
    /// Times 2^15, for the channels in the group in turn.
    parts: Vec<Vec<i64>>,
}

pub struct Set {
    /// Places as in table 6-22, or none if they are not speakers.
    pub places: Vec<u32>,
    /// One bit per channel: zero means that the core is to be added.
    whole: u32,
    pub bits: u32,
    rate: u32,
    primary: bool,
    layered: bool,
    skipped: bool,
    mix: Option<Mix>,
    order: Vec<usize>,
    pairs: Vec<i64>,
    adaptive: Vec<Vec<i64>>,
    fixed: Vec<usize>,
    low_size: usize,
    /// Bits in the low part, and bits that have been removed from it.
    low: Vec<(u32, u32)>,
    /// Bits that the low part takes.
    shifts: Vec<u32>,
    field: u32,
    pub data: Vec<Vec<i32>>,
    lows: Vec<Vec<i32>>,
    bands: usize,
}

pub struct Frame {
    pub rate: u32,
    pub sets: Vec<Set>,
    pub damaged: bool,
}

/// C.9 and D.11: strengths from -60 dB to 0, times 2^15.
fn strength(code: u32) -> Option<f64> {
    let index = f64::from((code & 0xff).checked_sub(1)?);
    let level = match index {
        ..=60.0 => index / 2.0 - 60.0,
        ..=120.0 => (index - 60.0) / 4.0 - 30.0,
        ..=240.0 => (index - 120.0) / 8.0 - 15.0,
        _ => return None,
    };
    // The table has the square root of a half there, and not -3 dB.
    Some(if index == 216.0 { 0.5f64.sqrt() } else { 10f64.powf(level / 20.0) })
}

fn coefficient(code: u32) -> Option<i64> {
    if code & 0xff == 0 {
        return Some(0);
    }
    let value = (strength(code)? * 32768.0).round() as i64;
    Some(if code & 0x100 != 0 { value } else { -value })
}

/// The inverse of a lowering, times 2^16. The sign in the stream does not apply here.
pub fn raise(code: u32) -> Option<i64> {
    Some((65536.0 / strength(code).filter(|_| code & 0xff > 40)?).round() as i64)
}

/// How much of a channel is to be subtracted from another after the raise, times 2^15.
pub fn undo(raise: i64, code: u32) -> Option<i64> {
    let value = coefficient(code)?;
    // Measured against FFmpeg: half is rounded away from zero, below zero too.
    Some(((raise * value.abs() + (1 << 15)) >> 16) * value.signum())
}

impl Mix {
    fn read(bits: &mut Bits, to: usize, from: usize) -> Option<Self> {
        let mut mix = Self::default();
        for _ in 0..to {
            let raise = raise(bits.take(9))?;
            mix.parts.push((0..from).map(|_| undo(raise, bits.take(9))).collect::<Option<_>>()?);
            mix.raise.push(raise);
        }
        Some(mix)
    }
}

fn signed(value: u32) -> i32 {
    (value >> 1) as i32 ^ -((value & 1) as i32)
}

struct Common {
    segments: usize,
    samples: usize,
    size_field: u32,
    checks: u32,
    split: bool,
    mask: u32,
    fixed_low: u32,
    speakers: bool,
    sets: usize,
}

/// Everything that is needed for the first band. The rest of the header is skipped.
fn set(data: &[u8], common: &Common, before: &[Set]) -> Option<(usize, Set)> {
    let mut bits = Bits::new(data);
    let bits = &mut bits;
    let size = bits.take(10) as usize + 1;
    if size < 8 || crc(data.get(..size)?) != 0 {
        return None;
    }
    let channels = bits.take(4) as usize + 1;
    let whole = bits.take(channels as u32);
    let resolution = bits.take(5) + 1;
    let width = bits.take(5) + 1;
    let rate = [
        8000, 16_000, 32_000, 64_000, 128_000, 22_050, 44_100, 88_200, 176_400, 352_800, 12_000, 24_000, 48_000,
        96_000, 192_000, 384_000,
    ][bits.take(4) as usize];
    bits.skip(2);
    let skipped = bits.take(2) > 0 && !bits.flag();
    let (mut primary, mut layered, mut mix, mut places) = (true, true, None, Vec::new());
    if common.speakers {
        primary = bits.flag();
        let coefficients = bits.flag();
        let embedded = coefficients && bits.flag();
        let kind = if coefficients && primary { bits.take(3) as usize } else { 0 };
        layered = bits.flag();
        if coefficients && primary {
            let to = [1, 2, 2, 3, 3, 4, 4, 0][kind];
            bits.skip(9 * to * channels);
        } else if coefficients {
            let lower = before.iter().filter(|s| !s.skipped && (s.primary || layered && s.layered));
            let read = Mix::read(bits, lower.map(|s| s.data.len()).sum(), channels)?;
            mix = embedded.then_some(read);
        }
        if bits.flag() {
            let mask = bits.take(common.mask);
            places = (0..32).filter(|n| mask >> n & 1 != 0).collect();
            if places.len() != channels {
                return None;
            }
        } else {
            bits.skip(25 * channels);
        }
    } else if bits.flag() {
        let size = 6 + 2 * bits.take(3) as usize;
        for _ in 0..bits.take(2) + 1 {
            let active = bits.take(channels as u32).count_ones() as usize;
            let speakers = bits.take(6) as usize + 1;
            let mask = bits.flag();
            bits.skip(if mask { common.mask as usize } else { 0 });
            bits.skip(speakers * (active * size + if mask { 0 } else { 25 }));
        }
    }
    let bands = if rate > 96_000 { 2 + 2 * usize::from(bits.flag()) } else { 1 };
    let mut order: Vec<usize> = (0..channels).collect();
    let mut pairs = vec![0; channels / 2];
    if bits.flag() {
        let size = usize::BITS - (channels - 1).leading_zeros();
        order.iter_mut().for_each(|o| *o = bits.take(size) as usize);
        for pair in &mut pairs {
            if bits.flag() {
                *pair = signed(bits.take(7)).into();
            }
        }
    }
    let orders: Vec<usize> = (0..channels).map(|_| bits.take(4) as usize).collect();
    let fixed = orders.iter().map(|&o| if o == 0 { bits.take(2) as usize } else { 0 }).collect();
    let adaptive = orders.iter().map(|&o| weights(&(0..o).map(|_| signed(bits.take(8))).collect::<Vec<_>>()));
    let adaptive = adaptive.collect::<Option<Vec<_>>>()?;
    let mut low = vec![(0, 0); channels];
    let mut low_size = 0;
    if common.split {
        low_size = bits.take(common.size_field) as usize;
        low.iter_mut().for_each(|l| l.0 = bits.take(4));
        low.iter_mut().for_each(|l| l.1 = bits.take(4));
    }
    let mut seen = 0u32;
    order.iter().for_each(|&o| seen |= 1 << o);
    if bits.at > 8 * size - 16 || resolution > 24 || seen != (1 << channels) - 1 {
        return None;
    }
    let field = match width {
        ..=8 => 3,
        ..=16 => 4,
        _ => 5,
    };
    // That more bands also give one more bit is seen in streams, not read in the text.
    let field = if (common.sets > 1 || bands > 1) && field < 5 { field + 1 } else { field };
    let data = vec![vec![0; common.segments * common.samples]; channels];
    let lows = if common.split { data.clone() } else { Vec::new() };
    let shifts = low.iter().map(|&(size, gone)| match common.fixed_low {
        0 => size + gone - u32::from(gone > 0 && size > 0),
        fixed => fixed,
    });
    let shifts = shifts.collect();
    let set = Set {
        places, whole, bits: resolution, rate, primary, layered, skipped, mix, order, pairs, adaptive, fixed,
        low_size, low, shifts, field, data, lows, bands,
    };
    Some((size, set))
}

/// From reflections to weights, the latest sample first.
fn weights(steps: &[i32]) -> Option<Vec<i64>> {
    let mut list: Vec<i64> = Vec::with_capacity(steps.len());
    for &step in steps {
        let value = i64::from(*REFLECTION.get(step.unsigned_abs() as usize)?);
        let value = if step < 0 { -value } else { value };
        let old = list.clone();
        for (new, other) in list.iter_mut().zip(old.iter().rev()) {
            *new += (value * other + (1 << 15)) >> 16;
        }
        list.push(value);
    }
    Some(list)
}

fn rice(bits: &mut Bits, size: u32) -> Option<u32> {
    let mut zeros = 0;
    loop {
        let next = bits.peek32().leading_zeros();
        zeros += next;
        bits.skip(next as usize);
        if next < 32 {
            break;
        }
        if bits.overrun() {
            return None;
        }
    }
    bits.skip(1);
    Some(zeros.checked_shl(size).unwrap_or(0) | bits.take(size))
}

/// How the samples are coded. Some of it can carry over from one part of the frame to the next.
#[derive(Clone, Default)]
struct Coding {
    rice: bool,
    /// Samples that are too large have this many bits, if they are coded separately.
    large: u32,
    first: u32,
    size: u32,
    /// Samples at the start of the frame that are not predicted.
    start: usize,
}

impl Set {
    fn segment(&mut self, data: &[u8], common: &Common, segment: usize, coding: &mut Vec<Coding>) -> Option<()> {
        let channels = self.data.len();
        let mut bits = Bits::new(data);
        let bits = &mut bits;
        if segment == 0 || !bits.flag() {
            let same = bits.flag();
            *coding = vec![Coding::default(); if same { 1 } else { channels }];
            for c in coding.iter_mut() {
                c.rice = bits.flag();
                if !same && c.rice && bits.flag() {
                    c.large = bits.take(self.field) + 1;
                }
            }
            let most = self.adaptive.iter().map(Vec::len).max()?;
            for (n, c) in coding.iter_mut().enumerate() {
                let size = |bits: &mut Bits| {
                    let size = bits.take(self.field);
                    size + u32::from(!c.rice && size > 0)
                };
                if segment == 0 {
                    c.first = size(bits);
                    c.start = if same { most } else { self.adaptive[n].len() };
                }
                c.size = size(bits);
            }
        }
        let count_size = common.samples.trailing_zeros();
        for (channel, out) in self.data.iter_mut().enumerate() {
            let c = coding.get(channel).or(coding.first())?;
            let start = if segment == 0 { c.start.min(common.samples) } else { 0 };
            let out = &mut out[segment * common.samples..][..common.samples];
            let (first, rest) = out.split_at_mut(start);
            for v in first {
                *v = signed(if c.rice { rice(bits, c.first)? } else { bits.take(c.first) });
            }
            if !c.rice {
                rest.iter_mut().for_each(|v| *v = signed(bits.take(c.size)));
                continue;
            }
            rest.fill(0);
            if c.large > 0 {
                for _ in 0..bits.take(count_size) {
                    *rest.get_mut(bits.take(count_size) as usize)? = 1;
                }
            }
            for v in rest {
                *v = signed(if *v == 0 { rice(bits, c.size)? } else { bits.take(c.large) });
            }
        }
        if bits.overrun() {
            return None;
        }
        if common.split && self.low_size > 0 {
            let check = if common.checks > 1 { 2 } else { 0 };
            let start = data.len().checked_sub(self.low_size + check)?;
            let mut bits = Bits::new(&data[start..]);
            for (channel, &(size, gone)) in self.low.iter().enumerate().filter(|(_, l)| l.0 > 0) {
                let out = &mut self.lows[channel][segment * common.samples..][..common.samples];
                out.iter_mut().for_each(|v| *v = (bits.take(size) << gone) as i32);
            }
        }
        Some(())
    }

    /// From what deviated from the prediction to samples, in the right order.
    fn finish(&mut self, common: &Common) {
        for ((data, weights), &fixed) in self.data.iter_mut().zip(&self.adaptive).zip(&self.fixed) {
            for _ in 0..fixed {
                let mut sum = 0i32;
                for v in data.iter_mut() {
                    sum = sum.wrapping_add(*v);
                    *v = sum;
                }
            }
            for n in weights.len()..if weights.is_empty() { 0 } else { data.len() } {
                let past = data[n - weights.len()..n].iter().rev();
                let sum: i64 = past.zip(weights).map(|(&v, w)| i64::from(v).wrapping_mul(*w)).fold(0, i64::wrapping_add);
                let guess = (sum.wrapping_add(1 << 15) >> 16).clamp(-(1 << 23), (1 << 23) - 1);
                data[n] = data[n].wrapping_sub(guess as i32);
            }
        }
        for (pair, &weight) in self.data.chunks_exact_mut(2).zip(&self.pairs).filter(|(_, w)| **w != 0) {
            let [base, other] = pair else { continue };
            for (o, &b) in other.iter_mut().zip(&*base) {
                *o = o.wrapping_add(((weight * i64::from(b) + 4) >> 3) as i32);
            }
        }
        let mut sorted = vec![Vec::new(); self.data.len()];
        for (data, &place) in self.data.drain(..).zip(&self.order) {
            sorted[place] = data;
        }
        self.data = sorted;
        for (channel, data) in self.data.iter_mut().enumerate().filter(|_| common.split) {
            let shift = self.shifts[channel];
            data.iter_mut().zip(&self.lows[channel]).for_each(|(v, l)| *v = (*v << shift).wrapping_add(*l));
        }
    }
}

/// Decodes a frame. `speakers` says whether the channels are speakers.
pub fn frame(data: &[u8], speakers: bool) -> Option<Frame> {
    let mut bits = Bits::new(data);
    let total = size(data)?;
    bits.skip(36);
    let head = bits.take(8) as usize + 1;
    let field = bits.take(5) + 1;
    bits.skip(field as usize);
    let sets = bits.take(4) as usize + 1;
    let (segments, samples) = (1usize << bits.take(4), 1usize << bits.take(4));
    let size_field = bits.take(5) + 1;
    let checks = bits.take(2);
    let split = bits.flag();
    let mask = bits.take(5) + 1;
    let fixed_low = if split { bits.take(4) } else { 0 };
    let common = Common { segments, samples, size_field, checks, split, mask, fixed_low, speakers, sets };
    if samples > 512 || segments * samples > 8192 {
        return None;
    }
    let (mut at, mut list) = (head, Vec::<Set>::new());
    for _ in 0..sets {
        let (size, set) = set(data.get(at..total)?, &common, &list)?;
        at += size;
        list.push(set);
    }
    // The size of each part. Only the first band's is needed.
    let mut bits = Bits::new(data);
    bits.at = 8 * at;
    let mut sizes = Vec::with_capacity(segments * sets);
    let bands = list.iter().map(|s| s.bands).max()?;
    for band in 0..bands {
        for _ in 0..segments {
            // The whole size of the part is not sent, although the code in the text reads it.
            for _ in list.iter().filter(|s| s.bands > band) {
                let size = bits.take(size_field) as usize + 1;
                if band == 0 {
                    sizes.push(size);
                }
            }
        }
    }
    bits.align();
    let end = bits.at / 8 + 2;
    if crc(data.get(at..end)?) != 0 {
        return None;
    }
    at = end;
    let mut coding = vec![Vec::new(); sets];
    let mut broken = vec![false; sets];
    for (n, size) in sizes.into_iter().enumerate() {
        let (segment, set) = (n / sets, n % sets);
        let part = at.checked_add(size).filter(|&end| end <= total).map(|end| &data[at..end]);
        at = at.saturating_add(size);
        if !broken[set] {
            let done = part.and_then(|part| list[set].segment(part, &common, segment, &mut coding[set]));
            broken[set] = done.is_none();
        }
    }
    for (set, &broken) in list.iter_mut().zip(&broken) {
        if broken {
            set.data.iter_mut().chain(&mut set.lows).for_each(|d| d.fill(0));
        } else {
            set.finish(&common);
        }
    }
    // The first band has at most 96 kHz.
    let rate = match list[0].rate {
        ..=96_000 => list[0].rate,
        ..=192_000 => list[0].rate / 2,
        _ => list[0].rate / 4,
    };
    Some(Frame { rate, sets: list, damaged: broken.contains(&true) })
}

impl Frame {
    /// Adds the core, as 24-bit integers, and separates what has been
    /// mixed together. Gives the audio in the same units, and `false` if a channel in the
    /// core was missing.
    pub fn join(mut self, core: impl Fn(u32) -> Option<Vec<f32>>) -> (super::Planes, bool) {
        let rate = self.sets[0].rate;
        self.sets.retain(|s| !s.skipped && s.rate == rate);
        let mut complete = true;
        let mixes: Vec<usize> = (0..self.sets.len()).filter(|&n| self.sets[n].mix.is_some()).collect();
        let mut end: usize = self.sets.iter().map(|s| s.data.len()).sum();
        for n in (0..self.sets.len()).rev() {
            let (lower, later) = self.sets.split_at_mut(n + 1);
            let set = &mut lower[n];
            let first = end - set.data.len();
            for (c, data) in set.data.iter_mut().enumerate().filter(|(c, _)| set.whole >> c & 1 == 0) {
                let Some(mut plane) = set.places.get(c).and_then(|&p| core(p)) else {
                    complete = false;
                    continue;
                };
                let clip = |plane: &mut Vec<f32>| plane.iter_mut().for_each(|v| *v = v.clamp(-MAX, MAX - 1.0));
                clip(&mut plane);
                for mix in later.iter().filter_map(|s| s.mix.as_ref()) {
                    let raise = mix.raise[first + c] as f32 / 65536.0;
                    plane.iter_mut().for_each(|v| *v *= raise);
                    // Measured against FFmpeg. The text says nothing about it.
                    if mix.parts[first + c].iter().all(|&p| p == 0) {
                        clip(&mut plane);
                    }
                }
                // Measured against FFmpeg: the core is only added to the high part, and is rounded to it.
                let shift = set.shifts[c];
                let scale = 1.0 / (1 << (24 - set.bits + shift)) as f32;
                for (v, core) in data.iter_mut().zip(plane) {
                    *v = v.wrapping_add(((core * scale).round() as i32) << shift);
                }
            }
            end = first;
        }
        for &n in &mixes {
            let (lower, from) = self.sets.split_at_mut(n);
            let Some(mix) = &from[0].mix else { continue };
            for (out, parts) in lower.iter_mut().flat_map(|s| &mut s.data).zip(&mix.parts) {
                for (&part, data) in parts.iter().zip(&from[0].data) {
                    for (o, &v) in out.iter_mut().zip(data) {
                        *o = o.wrapping_sub(((part * i64::from(v) + (1 << 14)) >> 15) as i32);
                    }
                }
            }
        }
        let plain: Vec<u32> = match self.sets.iter().map(|s| s.data.len()).sum() {
            1 => vec![0],
            _ => vec![1, 2],
        };
        let mut planes = super::Planes::new();
        for set in self.sets {
            let scale = (1 << (24 - set.bits)) as f32;
            for (c, data) in set.data.into_iter().enumerate() {
                let place = set.places.get(c).or(plain.get(planes.len())).copied().unwrap_or(31);
                // More than this does not fit in the audio that was encoded.
                let most = 1 << (set.bits - 1);
                planes.push((place, data.into_iter().map(|v| v.clamp(-most, most - 1) as f32 * scale).collect()));
            }
        }
        (planes, complete)
    }
}

/// The reflections in clause 8.5.4, times 2^16.
static REFLECTION: [u16; 128] = [
    0, 3070, 5110, 7140, 9156, 11154, 13132, 15085, 17010, 18904, 20764, 22588, 24373, 26117, 27818, 29474, 31085,
    32648, 34164, 35631, 37049, 38418, 39738, 41008, 42230, 43404, 44530, 45609, 46642, 47630, 48575, 49477, 50337,
    51157, 51937, 52681, 53387, 54059, 54697, 55302, 55876, 56421, 56937, 57426, 57888, 58326, 58741, 59132, 59502,
    59852, 60182, 60494, 60789, 61066, 61328, 61576, 61809, 62029, 62236, 62431, 62615, 62788, 62951, 63105, 63250,
    63386, 63514, 63635, 63749, 63855, 63956, 64051, 64140, 64224, 64302, 64376, 64446, 64512, 64573, 64631, 64686,
    64737, 64785, 64830, 64873, 64913, 64950, 64986, 65019, 65050, 65079, 65107, 65133, 65157, 65180, 65202, 65222,
    65241, 65259, 65275, 65291, 65306, 65320, 65333, 65345, 65357, 65368, 65378, 65387, 65396, 65405, 65413, 65420,
    65427, 65434, 65440, 65446, 65451, 65456, 65461, 65466, 65470, 65474, 65478, 65481, 65485, 65488, 65491,
];
