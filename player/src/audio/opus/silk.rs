//! The SILK part of Opus (RFC 6716, section 4.2): speech at 8, 12 or 16 kHz.
use super::range::Range;
use super::silk_tables::*;

/// The pitch can point this far back, at 16 kHz.
const REACH: usize = 288 + 2 + 16;
const LONGEST: usize = 320;

#[derive(Clone)]
struct Channel {
    /// The audio so far, before and after it is clipped to -1..1.
    clean: Vec<f32>,
    clipped: Vec<f32>,
    /// LSF in the previous frame, if there is one.
    lsf: Option<[i32; 16]>,
    gain: Option<i32>,
    /// The pitch in the previous frame, if it was voiced.
    lag: Option<i32>,
    /// What the concealment audio builds on.
    last: Last,
}

#[derive(Clone, Default)]
struct Last {
    filter: [f32; 16],
    lag: usize,
    gain: f32,
    voiced: bool,
    lost: i32,
    seed: u32,
}

impl Channel {
    fn new() -> Self {
        Self {
            clean: vec![0.0; REACH + LONGEST],
            clipped: vec![0.0; REACH + LONGEST],
            lsf: None,
            gain: None,
            lag: None,
            last: Last::default(),
        }
    }

    fn move_on(&mut self, size: usize) {
        for sound in [&mut self.clean, &mut self.clipped] {
            sound.copy_within(size..size + REACH, 0);
        }
    }
}

/// What is read the same way in a frame and in a backup copy.
#[derive(Clone, Copy)]
struct Kind {
    active: bool,
    /// The first frame of its kind, or after one that was not sent.
    fresh: bool,
    /// Whether the scale for the long-term prediction is sent.
    scaled: bool,
}

pub struct Silk {
    channels: [Channel; 2],
    /// Thousands of values per second.
    rate: usize,
    stereo: bool,
    weights: [i32; 2],
    /// Two values of mid and one of side from the previous frame.
    middle: [f32; 2],
    side: f32,
    side_skipped: bool,
}

fn log2(v: i32) -> i32 {
    32 - v.leading_zeros() as i32
}

impl Silk {
    pub fn new() -> Self {
        Self {
            channels: [Channel::new(), Channel::new()],
            rate: 0,
            stereo: false,
            weights: [0; 2],
            middle: [0.0; 2],
            side: 0.0,
            side_skipped: false,
        }
    }

    pub fn reset(&mut self) {
        *self = Self::new();
    }

    /// All frames in a packet: `parts` frames of `size` values at `rate` kHz.
    /// Mono gives the same audio in both channels.
    pub fn decode(&mut self, range: &mut Range, rate: usize, size: usize, parts: usize, stereo: bool) -> Vec<[f32; 2]> {
        if rate != self.rate {
            self.channels = [Channel::new(), Channel::new()];
            self.rate = rate;
        }
        if stereo && !self.stereo {
            self.channels[1] = Channel::new();
            (self.weights, self.side, self.side_skipped) = ([0; 2], 0.0, false);
        }
        self.stereo = stereo;
        let count = 1 + stereo as usize;
        let mut active = [[false; 3]; 2];
        let mut spare = [[false; 3]; 2];
        for c in 0..count {
            active[c][..parts].fill_with(|| range.flag(1));
            spare[c][0] = range.flag(1);
        }
        for spare in &mut spare[..count] {
            if spare[0] && parts > 1 {
                let flags = range.symbol(LBRR[parts - 2]);
                *spare = std::array::from_fn(|i| flags >> i & 1 == 1);
            }
        }
        // The backup copy of the previous packet is only read to get past it.
        let mut unused = [Channel::new(), Channel::new()];
        for i in 0..parts {
            for c in 0..count {
                if !spare[c][i] {
                    continue;
                }
                if stereo && c == 0 {
                    read_weights(range);
                    if !spare[1][i] {
                        range.symbol(MID_ONLY);
                    }
                }
                let fresh = i == 0 || !spare[c][i - 1];
                if fresh {
                    unused[c].lag = None;
                }
                let kind = Kind { active: true, fresh, scaled: fresh };
                unused[c].read(range, rate, size, kind);
            }
        }
        for channel in &mut self.channels {
            channel.lag = None;
        }

        let mut out = Vec::with_capacity(size * parts);
        for i in 0..parts {
            let mut weights = [0; 2];
            let mut middle_only = false;
            if stereo {
                weights = read_weights(range);
                middle_only = !active[1][i] && range.symbol(MID_ONLY) == 1;
            }
            let kind = Kind { active: active[0][i], fresh: i == 0, scaled: i == 0 };
            let frame = self.channels[0].read(range, rate, size, kind);
            self.channels[0].build(&frame, rate, size);
            if stereo && !middle_only {
                if self.side_skipped {
                    self.channels[1] = Channel::new();
                }
                let fresh = i == 0 || self.side_skipped;
                let kind = Kind { active: active[1][i], fresh, scaled: i == 0 };
                let frame = self.channels[1].read(range, rate, size, kind);
                self.channels[1].build(&frame, rate, size);
            } else {
                self.channels[1].clipped[REACH..].fill(0.0);
            }
            self.side_skipped = middle_only;
            self.unmix(weights, size, &mut out);
        }
        out
    }

    /// Concealment audio for a lost frame.
    pub fn conceal(&mut self, size: usize, parts: usize) -> Vec<[f32; 2]> {
        let mut out = Vec::with_capacity(size * parts);
        for _ in 0..parts {
            self.channels[0].extend(self.rate, size);
            if self.stereo && !self.side_skipped {
                self.channels[1].extend(self.rate, size);
            } else {
                self.channels[1].clipped[REACH..].fill(0.0);
            }
            self.unmix(self.weights, size, &mut out);
        }
        out
    }

    /// Mid and side to left and right, one value late.
    fn unmix(&mut self, weights: [i32; 2], size: usize, out: &mut Vec<[f32; 2]>) {
        let ramp = 8 * self.rate;
        let [middle, side] = &self.channels;
        let (middle, side) = (&middle.clipped[REACH..][..size], &side.clipped[REACH..][..size]);
        let [mut old2, mut old1] = self.middle;
        let mut side1 = self.side;
        for i in 0..size {
            let weight = |k: usize| {
                let part = i.min(ramp) as f32 / ramp as f32;
                (self.weights[k] as f32 + part * (weights[k] - self.weights[k]) as f32) / 8192.0
            };
            if self.stereo {
                let low = (old2 + 2.0 * old1 + middle[i]) / 4.0;
                let side = side1 + weight(0) * low + weight(1) * old1;
                out.push([(old1 + side).clamp(-1.0, 1.0), (old1 - side).clamp(-1.0, 1.0)]);
            } else {
                out.push([old1; 2]);
            }
            (old2, old1, side1) = (old1, middle[i], side[i]);
        }
        (self.middle, self.side, self.weights) = ([old2, old1], side1, weights);
        for channel in &mut self.channels {
            channel.move_on(size);
        }
    }
}

fn read_weights(range: &mut Range) -> [i32; 2] {
    let both = range.symbol(STEREO[0]);
    let mut pick = |high: usize| {
        let index = range.symbol(STEREO[1]) + 3 * high;
        let part = range.symbol(STEREO[2]) as i32;
        let (low, high) = (STEREO_WEIGHTS[index], STEREO_WEIGHTS[index + 1]);
        low + ((high - low) * 6554 >> 16) * (2 * part + 1)
    };
    let first = pick(both / 5);
    let second = pick(both % 5);
    [first - second, second]
}

/// Everything in a frame except what follows from the frames before.
struct Frame {
    gains: [f32; 4],
    /// The filter in both halves of the frame.
    filters: [[f32; 16]; 2],
    /// Whether the first half has its own.
    mixed: bool,
    voiced: bool,
    lags: [usize; 4],
    taps: [[f32; 5]; 4],
    scale: f32,
    pulses: [f32; LONGEST],
}

impl Channel {
    fn read(&mut self, range: &mut Range, rate: usize, size: usize, kind: Kind) -> Frame {
        let wide = rate == 16;
        let order = if wide { 16 } else { 10 };
        let parts = size / (5 * rate);
        let kind_of = range.symbol(FRAME_TYPE[kind.active as usize]);
        let (signal, high_offset) = (kind_of / 2, kind_of % 2 == 1);
        let voiced = signal == 2;

        let mut gains = [0.0; 4];
        for (part, out) in gains[..parts].iter_mut().enumerate() {
            let gain = if part == 0 && kind.fresh {
                let index = (range.symbol(GAIN_HIGH[signal]) * 8 + range.symbol(&[32; 8])) as i32;
                index.max(self.gain.map_or(0, |g| g - 16))
            } else {
                let delta = range.symbol(GAIN_DELTA) as i32;
                let last = self.gain.unwrap_or(0);
                (2 * delta - 16).max(last + delta - 4).clamp(0, 63)
            };
            self.gain = Some(gain);
            *out = power((0x1D1C71 * gain >> 16) + 2090) as f32 / 65536.0;
        }

        let lsf = read_lsf(range, wide, voiced);
        let mut part = 4;
        if parts == 4 {
            part = range.symbol(LSF_INTERPOLATION) as i32;
        }
        let last = self.lsf.replace(lsf);
        let whole = filter(&lsf[..order]);
        let mut filters = [whole; 2];
        let mut mixed = false;
        if let Some(last) = last
            && part < 4
        {
            let between: [i32; 16] = std::array::from_fn(|k| last[k] + (part * (lsf[k] - last[k]) >> 2));
            filters[0] = filter(&between[..order]);
            mixed = true;
        }

        let (mut lags, mut taps, mut scale) = ([0; 4], [[0.0; 5]; 4], 0.0);
        if voiced {
            let (low, high) = (2 * rate as i32, 18 * rate as i32);
            let mut lag = None;
            if let Some(last) = self.lag.filter(|_| !kind.fresh) {
                let delta = range.symbol(LAG_DELTA) as i32;
                lag = (delta > 0).then(|| last + delta - 9);
            }
            let lag = lag.unwrap_or_else(|| {
                let coarse = range.symbol(LAG_HIGH) as i32;
                coarse * (rate as i32 / 2) + range.symbol(LAG_LOW[rate / 4 - 2]) as i32 + low
            });
            self.lag = Some(lag);
            let contours = 2 * (rate > 8) as usize + (parts == 4) as usize;
            let contour = range.symbol(CONTOUR[contours]);
            let offsets: &[i8] = match contours {
                0 => &CONTOUR_NARROW_10[contour],
                1 => &CONTOUR_NARROW_20[contour],
                2 => &CONTOUR_WIDE_10[contour],
                _ => &CONTOUR_WIDE_20[contour],
            };
            for (out, &offset) in lags.iter_mut().zip(offsets) {
                *out = (lag + offset as i32).clamp(low, high) as usize;
            }
            let book = range.symbol(PERIODICITY);
            for out in &mut taps[..parts] {
                let index = range.symbol(LTP[book]);
                let row = [&LTP_0[..], &LTP_1, &LTP_2][book][index];
                *out = row.map(|t| t as f32 / 128.0);
            }
            scale = 15565.0;
            if kind.scaled {
                scale = [15565.0, 12288.0, 8192.0][range.symbol(LTP_SCALE)];
            }
            scale /= 16384.0;
        } else {
            self.lag = None;
        }
        let seed = range.symbol(&[64; 4]) as u32;
        let offset = [[25, 60], [25, 60], [8, 25]][signal][high_offset as usize];
        let signs = 14 * signal + 7 * high_offset as usize;
        let pulses = read_pulses(range, size, voiced, &SIGN[signs..signs + 7], offset, seed);
        Frame { gains, filters, mixed, voiced, lags, taps, scale, pulses }
    }

    /// Puts the frame's audio after the old.
    fn build(&mut self, frame: &Frame, rate: usize, size: usize) {
        let step = 5 * rate;
        let order = if rate == 16 { 16 } else { 10 };
        // What goes into the filter, with the old part computed backwards from the audio.
        let mut input = [0.0f32; REACH + LONGEST];
        for (part, pulses) in frame.pulses[..size].chunks_exact(step).enumerate() {
            let filter = &frame.filters[(part >= 2 || !frame.mixed) as usize][..order];
            let gain = frame.gains[part];
            let start = REACH + part * step;
            let predict = |sound: &[f32], i: usize| -> f32 {
                sound[i - order..i].iter().rev().zip(filter).map(|(s, a)| s * a).sum()
            };
            if frame.voiced {
                let lag = frame.lags[part];
                let (whole, scale) =
                    if part >= 2 && frame.mixed { (REACH + 2 * step, 1.0) } else { (REACH, frame.scale) };
                for i in start - lag - 2..start {
                    input[i] = if i < whole {
                        scale * (self.clipped[i] - predict(&self.clipped, i)).clamp(-1.0, 1.0) / gain
                    } else {
                        (self.clean[i] - predict(&self.clean, i)) / gain
                    };
                }
            }
            for (k, &pulse) in pulses.iter().enumerate() {
                let i = start + k;
                let mut value = pulse;
                if frame.voiced {
                    let old = &input[i - frame.lags[part] - 2..][..5];
                    value += old.iter().rev().zip(&frame.taps[part]).map(|(o, t)| o * t).sum::<f32>();
                }
                input[i] = value;
                let sound = gain * value + predict(&self.clean, i);
                self.clean[i] = sound;
                self.clipped[i] = sound.clamp(-1.0, 1.0);
            }
        }
        let parts = size / step;
        self.last = Last {
            filter: frame.filters[1],
            lag: frame.lags[parts - 1],
            gain: frame.gains[parts - 1] * energy(&frame.pulses[size - step..size]),
            voiced: frame.voiced,
            lost: 0,
            seed: self.last.seed,
        };
    }

    /// Continues like the previous frame, weaker and weaker.
    fn extend(&mut self, rate: usize, size: usize) {
        let last = &mut self.last;
        let order = if rate == 16 { 16 } else { 10 };
        let level = 0.8f32.powi(last.lost.min(40));
        // The filter is contracted so that it is sure to die away.
        let mut shrink = 1.0;
        let filter: [f32; 16] = std::array::from_fn(|k| {
            shrink *= 0.985;
            last.filter[k] * shrink
        });
        for i in REACH..REACH + size {
            let fade = level * (1.0 - 0.2 * (i - REACH) as f32 / size as f32);
            last.seed = last.seed.wrapping_mul(196_314_165).wrapping_add(907_633_515);
            let noise = last.seed as i32 as f32 / i32::MAX as f32 * 1.7;
            let mut value = noise * last.gain * fade;
            value += self.clean[i - order..i].iter().rev().zip(&filter).map(|(s, a)| s * a).sum::<f32>();
            if last.voiced && last.lag > 0 {
                value = 0.1 * value + 0.9 * fade * self.clipped[i - last.lag];
            }
            let value = value.clamp(-1.0, 1.0);
            (self.clean[i], self.clipped[i]) = (value, value);
        }
        last.lost += 1;
        self.lag = None;
    }
}

fn energy(x: &[f32]) -> f32 {
    (x.iter().map(|v| v * v).sum::<f32>() / x.len() as f32).sqrt()
}

/// 2^(v/128), computed as in the standard.
fn power(v: i32) -> i32 {
    let (whole, part) = (v >> 7, v & 127);
    (1 << whole) + ((-174 * part * (128 - part) >> 16) + part) * ((1 << whole) >> 7)
}

fn read_lsf(range: &mut Range, wide: bool, voiced: bool) -> [i32; 16] {
    let first = range.symbol(LSF_FIRST[2 * wide as usize + voiced as usize]);
    let (order, step): (usize, i32) = if wide { (16, 9830) } else { (10, 11796) };
    let (codes, weights, base, spacing): (&[u8], &[u8], &[u8], &[i32]) = if wide {
        (&LSF_SECOND_WIDE[first], &LSF_PREDICTION_WIDE[first], &LSF_WIDE[first], &LSF_SPACING_WIDE)
    } else {
        (&LSF_SECOND_NARROW[first], &LSF_PREDICTION_NARROW[first], &LSF_NARROW[first], &LSF_SPACING_NARROW)
    };
    let mut second = [0; 16];
    for (out, &code) in second.iter_mut().zip(codes) {
        let mut index = range.symbol(LSF_SECOND[code as usize]) as i32 - 4;
        if index.abs() == 4 {
            index += index.signum() * range.symbol(LSF_MORE) as i32;
        }
        *out = index;
    }
    let mut lsf = [0; 16];
    let mut above = 0;
    for k in (0..order).rev() {
        let guess = if k + 1 < order {
            above * LSF_PREDICTION[weights[k] as usize][k] as i32 >> 8
        } else {
            0
        };
        above = guess + (((second[k] << 10) - second[k].signum() * 102) * step >> 16);
        let at = |k: usize| base[k] as i32;
        let below = if k > 0 { at(k - 1) } else { 0 };
        let over = if k + 1 < order { at(k + 1) } else { 256 };
        let square = (1024 / (at(k) - below) + 1024 / (over - at(k))) << 16;
        let i = log2(square);
        let part = square >> (i - 8) & 127;
        let root = (if i & 1 == 1 { 32768 } else { 46214 }) >> ((32 - i) >> 1);
        let weight = root + (213 * part * root >> 16);
        lsf[k] = ((at(k) << 7) + (above << 14) / weight).clamp(0, 32767);
    }
    stabilize(&mut lsf[..order], spacing);
    lsf
}

/// Makes sure that the values increase, with at least `spacing` between them.
fn stabilize(lsf: &mut [i32], spacing: &[i32]) {
    let order = lsf.len();
    for _ in 0..20 {
        let room = |i: usize| {
            let (low, high) = (if i > 0 { lsf[i - 1] } else { 0 }, if i < order { lsf[i] } else { 32768 });
            high - low - spacing[i]
        };
        let worst = (0..=order).min_by_key(|&i| room(i)).unwrap_or(0);
        if room(worst) >= 0 {
            return;
        }
        if worst == 0 {
            lsf[0] = spacing[0];
        } else if worst == order {
            lsf[order - 1] = 32768 - spacing[order];
        } else {
            let half = spacing[worst] >> 1;
            let lowest = half + spacing[..worst].iter().sum::<i32>();
            let highest = 32768 - half - spacing[worst + 1..].iter().sum::<i32>();
            let center = ((lsf[worst - 1] + lsf[worst] + 1) >> 1).min(highest).max(lowest);
            lsf[worst - 1] = center - half;
            lsf[worst] = lsf[worst - 1] + spacing[worst];
        }
    }
    lsf.sort_unstable();
    let mut last = 0;
    for (v, space) in lsf.iter_mut().zip(spacing) {
        *v = (*v).max((last + space).min(32767));
        last = *v;
    }
    let mut next = 32768;
    for (v, space) in lsf.iter_mut().zip(&spacing[1..]).rev() {
        *v = (*v).min(next - space);
        next = *v;
    }
}

/// From LSF to a filter that is sure to be stable.
fn filter(lsf: &[i32]) -> [f32; 16] {
    let order = lsf.len();
    let places: &[u8] = if order == 16 { &LSF_ORDER_WIDE } else { &LSF_ORDER_NARROW };
    let mut cosines = [0i64; 16];
    for (&v, &place) in lsf.iter().zip(places) {
        let (i, part) = ((v >> 8) as usize, v & 255);
        cosines[place as usize] = (COSINE[i] * 256 + (COSINE[i + 1] - COSINE[i]) * part + 4 >> 3) as i64;
    }
    let half = order / 2;
    // The two polynomials are symmetric, so only the first half is computed.
    let polynomial = |first: usize| {
        let mut p = [0i64; 10];
        (p[0], p[1]) = (1 << 16, -cosines[first]);
        for k in 1..half {
            let old = p;
            let c = cosines[2 * k + first];
            for j in 0..=k + 1 {
                let same = if j == k + 1 { old[k - 1] } else { old[j] };
                let two = if j >= 2 { old[j - 2] } else { 0 };
                let one = if j >= 1 { old[j - 1] } else { 0 };
                p[j] = same + two - (c * one + 32768 >> 16);
            }
        }
        p
    };
    let (p, q) = (polynomial(0), polynomial(1));
    let mut a = [0i64; 16];
    for k in 0..half {
        let (difference, sum) = (q[k + 1] - q[k], p[k + 1] + p[k]);
        a[k] = -difference - sum;
        a[order - k - 1] = difference - sum;
    }
    let a = &mut a[..order];
    let widen = |a: &mut [i64], first: i64| {
        let mut chirp = first;
        for a in a {
            *a = *a * chirp >> 16;
            chirp = first * chirp + 32768 >> 16;
        }
    };
    let mut fits = false;
    for _ in 0..10 {
        let (at, most) = a.iter().enumerate().fold((0, -1), |m, (k, v)| if v.abs() > m.1 { (k, v.abs()) } else { m });
        let most = (most + 16 >> 5).min(163838);
        if most <= 32767 {
            fits = true;
            break;
        }
        widen(a, 65470 - ((most - 32767) << 14) / (most * (at as i64 + 1) >> 2));
    }
    if !fits {
        a.iter_mut().for_each(|a| *a = (*a + 16 >> 5).clamp(-32768, 32767) << 5);
    }
    for round in 0..16 {
        if stable(a) {
            break;
        }
        widen(a, 65536 - (2 << round));
    }
    let mut out = [0.0; 16];
    out.iter_mut().zip(a).for_each(|(out, a)| *out = (*a + 16 >> 5) as f32 / 4096.0);
    out
}

/// Works out the reflections. All of them must be clearly below one.
fn stable(a: &[i64]) -> bool {
    let mut row = [0i64; 16];
    row.iter_mut().zip(a).for_each(|(r, a)| *r = (*a + 16 >> 5) << 12);
    if row.iter().sum::<i64>() > 4096 << 12 {
        return false;
    }
    let mut inverse = 1i64 << 30;
    for k in (0..a.len()).rev() {
        if row[k].abs() > 16773022 {
            return false;
        }
        let reflection = -row[k] << 7;
        let left = (1 << 30) - (reflection * reflection >> 32);
        inverse = (inverse * left >> 32) << 2;
        if inverse < 107374 {
            return false;
        }
        // One divided by `left`, first coarsely and then corrected once.
        let width = log2(left as i32) as i64;
        let coarse = ((1 << 29) - 1) / (left >> (width - 15));
        let error = (1 << 29) - ((left << (31 - width)) * coarse >> 16);
        let gain = (coarse << 16) + (error * coarse >> 13);
        let old = row;
        for n in 0..k {
            let value = old[n] - (old[k - n - 1] * reflection + (1 << 30) >> 31);
            let value = value.clamp(i32::MIN as i64, i32::MAX as i64) * gain + (1 << (width - 1)) >> width;
            if i32::try_from(value).is_err() {
                return false;
            }
            row[n] = value;
        }
    }
    true
}

fn read_pulses(range: &mut Range, size: usize, voiced: bool, signs: &[[u8; 2]], offset: i32, mut seed: u32) -> [f32; LONGEST] {
    let blocks = size.div_ceil(16);
    let level = range.symbol(RATE_LEVEL[voiced as usize]);
    let mut counts = [(0, 0); LONGEST / 16];
    for (count, extra) in &mut counts[..blocks] {
        *count = range.symbol(PULSES[level]);
        while *count == 17 {
            *extra += 1;
            *count = range.symbol(PULSES[if *extra == 10 { 10 } else { 9 }]);
        }
    }
    let mut pulses = [0i32; LONGEST];
    for (block, &(count, _)) in pulses.chunks_exact_mut(16).zip(&counts[..blocks]) {
        place(range, block, count);
    }
    for (block, &(_, extra)) in pulses.chunks_exact_mut(16).zip(&counts[..blocks]) {
        for pulse in block {
            for _ in 0..extra {
                *pulse = 2 * *pulse + range.symbol(LSB) as i32;
            }
        }
    }
    for (block, &(count, _)) in pulses.chunks_exact_mut(16).zip(&counts[..blocks]) {
        for pulse in block.iter_mut().filter(|p| **p != 0) {
            if range.symbol(&signs[count.min(6)]) == 0 {
                *pulse = -*pulse;
            }
        }
    }
    let mut out = [0.0; LONGEST];
    for (out, &pulse) in out[..size].iter_mut().zip(&pulses) {
        let value = pulse * 256 - pulse.signum() * 20 + offset;
        seed = seed.wrapping_mul(196_314_165).wrapping_add(907_633_515);
        *out = if seed >> 31 == 1 { -value } else { value } as f32 / 8_388_608.0;
        seed = seed.wrapping_add(pulse as u32);
    }
    out
}

/// Divides the pulses between the halves until each one has its place.
fn place(range: &mut Range, block: &mut [i32], count: usize) {
    if count == 0 {
        return;
    }
    let tables = match block.len() {
        16 => &SPLIT_16,
        8 => &SPLIT_8,
        4 => &SPLIT_4,
        2 => &SPLIT_2,
        _ => {
            block[0] = count as i32;
            return;
        }
    };
    let left = range.symbol(tables[count - 1]);
    let (a, b) = block.split_at_mut(block.len() / 2);
    place(range, a, left);
    place(range, b, count - left);
}
