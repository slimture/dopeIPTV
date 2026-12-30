//! The CELT part of Opus (RFC 6716, section 4.3): energy and shape per band, and
//! back to audio with a short overlap.
use super::allocation;
use super::celt_tables::*;
use super::range::Range;
use super::shape::{Shapes, noise, normalize};
use crate::audio::dct::Dct4;
use std::f32::consts::PI;

const BANDS: usize = 21;
const OVERLAP: usize = 120;
/// The postfilter and the concealment audio can need audio this much older.
const HISTORY: usize = 2048;
const LONGEST: usize = 960;
const SILENT: f32 = -28.0;

#[derive(Clone, Copy, Default)]
struct Comb {
    period: usize,
    gain: f32,
    taps: usize,
}

impl Comb {
    fn weights(&self) -> [f32; 3] {
        const TAPS: [[f32; 3]; 3] =
            [[0.306_640_63, 0.217_041_02, 0.129_638_67], [0.463_867_19, 0.268_066_4, 0.0], [0.799_804_7, 0.100_097_656, 0.0]];
        TAPS[self.taps].map(|t| t * self.gain)
    }

    fn echo(&self, sound: &[f32], at: usize, w: &[f32; 3]) -> f32 {
        let x = &sound[at - self.period - 2..][..5];
        w[0] * x[2] + w[1] * (x[1] + x[3]) + w[2] * (x[0] + x[4])
    }
}

struct Channel {
    /// Filtered audio, and after it the overlap that is waiting for the next frame.
    sound: Vec<f32>,
    emphasis: f32,
}

/// Always for two channels, since the next frame can have two even if the output has one.
type Energy = [[f32; BANDS]; 2];

pub struct Celt {
    channels: Vec<Channel>,
    energy: Energy,
    /// The energy of the two latest frames, to repair blocks that became empty.
    before: Energy,
    earlier: Energy,
    /// The postfilter in the frame before the latest, and in the latest.
    combs: [Comb; 2],
    seed: u32,
    window: [f32; OVERLAP],
    transforms: Vec<Dct4>,
    lost: usize,
}

impl Celt {
    pub fn new(channels: usize) -> Self {
        let window = std::array::from_fn(|n| {
            let inner = (PI / 2.0 * (n as f32 + 0.5) / OVERLAP as f32).sin();
            (PI / 2.0 * inner * inner).sin()
        });
        let mut celt = Self {
            channels: Vec::new(),
            energy: [[0.0; BANDS]; 2],
            before: [[SILENT; BANDS]; 2],
            earlier: [[SILENT; BANDS]; 2],
            combs: Default::default(),
            seed: 0,
            window,
            transforms: (0..4).map(|log| Dct4::new(OVERLAP << log, 1.0)).collect(),
            lost: 0,
        };
        celt.channels.resize_with(channels, || Channel {
            sound: vec![0.0; HISTORY + LONGEST + OVERLAP],
            emphasis: 0.0,
        });
        celt
    }

    pub fn reset(&mut self) {
        for c in &mut self.channels {
            c.sound.fill(0.0);
            c.emphasis = 0.0;
        }
        self.energy = [[0.0; BANDS]; 2];
        (self.before, self.earlier) = ([[SILENT; BANDS]; 2], [[SILENT; BANDS]; 2]);
        self.combs = Default::default();
        self.seed = 0;
        self.lost = 0;
    }

    /// The window that two sounds are cross-faded with. The squares always add up to one.
    pub fn window(&self) -> &[f32; OVERLAP] {
        &self.window
    }

    /// Adds a frame of 2.5 ms times 2^`log` to `out`. `coded` is the number of
    /// channels in the frame, and bands outside `bands` are left empty.
    pub fn decode(&mut self, range: &mut Range, coded: usize, log: usize, bands: std::ops::Range<usize>, out: &mut [f32]) {
        let (start, end) = (bands.start, bands.end);
        let size = OVERLAP << log;
        let mut energy = self.energy;
        if coded == 1 {
            energy[0] = std::array::from_fn(|band| energy[0][band].max(energy[1][band]));
        }
        let total = range.total();
        let silent = range.used() >= total || range.used() == 1 && range.flag(15);
        if silent {
            range.skip_all();
        }
        let mut comb = Comb::default();
        if start == 0 && range.used() + 16 <= total && range.flag(1) {
            let octave = range.uniform(6);
            comb.period = ((16 << octave) + range.raw(4 + octave) - 1) as usize;
            comb.gain = 0.09375 * (range.raw(3) + 1) as f32;
            if range.used() + 2 <= total {
                comb.taps = range.symbol_of(&[2, 1, 1], 4);
            }
        }
        let short = log > 0 && range.used() + 3 <= total && range.flag(3);
        let alone = range.used() + 3 <= total && range.flag(3);
        coarse_energy(range, &mut energy[..coded], start..end, log, alone);
        let changes = resolution(range, start..end, log, short);
        let spread = if range.used() + 4 <= total { range.symbol_of(&[7, 2, 21, 2], 32) } else { 2 };
        let (shares, repair) = allocation::read(range, start, end, coded, log, short);
        for band in start..end {
            let bits = shares.fine[band];
            if bits > 0 {
                for energy in &mut energy[..coded] {
                    energy[band] += (range.raw(bits as u32) as f32 + 0.5) / (1 << bits) as f32 - 0.5;
                }
            }
        }

        let mut shapes = [[0.0; LONGEST]; 2];
        let mut filled = [[0u32; BANDS]; 2];
        let blocks = if short { 1 << log } else { 1 };
        let budget = total * 8 - if repair { 8 } else { 0 };
        let mut reader =
            Shapes { range, spread, seed: self.seed, left: 0, band: 0, intensity: shares.intensity };
        read_shapes(&mut reader, &shares, &changes, start..end, coded, log, blocks, budget, &mut shapes, &mut filled);
        self.seed = reader.seed;
        let repair = repair && range.raw(1) == 1;

        // Left-over bits make the energy slightly finer.
        let mut left = total - range.used();
        for later in [false, true] {
            for band in start..end {
                if left < coded as i32 || shares.fine[band] >= 8 || shares.later[band] != later {
                    continue;
                }
                for energy in &mut energy[..coded] {
                    let sign = range.raw(1) as f32 - 0.5;
                    energy[band] += sign / (2 << shares.fine[band]) as f32;
                    left -= 1;
                }
            }
        }
        if repair {
            self.refill(&mut shapes, &filled, &energy, &shares.shape, start..end, coded, log);
        }
        if silent {
            energy = [[SILENT; BANDS]; 2];
        }

        for (c, shape) in shapes[..coded].iter_mut().enumerate() {
            for band in 0..BANDS {
                let place = &mut shape[EDGES[band] << log..EDGES[band + 1] << log];
                if silent || !(start..end).contains(&band) {
                    place.fill(0.0);
                } else {
                    let gain = (energy[c][band] + MEANS[band]).min(32.0).exp2();
                    place.iter_mut().for_each(|v| *v *= gain);
                }
            }
        }
        let [left_shape, right_shape] = &mut shapes;
        match (coded, self.channels.len()) {
            (1, 2) => right_shape.copy_from_slice(left_shape),
            (2, 1) => left_shape.iter_mut().zip(right_shape.iter()).for_each(|(l, r)| *l = 0.5 * (*l + r)),
            _ => {}
        }
        for (channel, shape) in self.channels.iter_mut().zip([left_shape, right_shape]) {
            let transform = &mut self.transforms[if short { 0 } else { log }];
            channel.synthesize(&mut shape[..size], blocks, transform, &self.window);
            channel.filter(size, &[self.combs[0], self.combs[1], comb], &self.window);
        }
        self.combs = if log > 0 { [comb, comb] } else { [self.combs[1], comb] };

        if coded == 1 {
            energy[1] = energy[0];
        }
        for c in 0..2 {
            for band in 0..BANDS {
                let now = energy[c][band];
                let (before, earlier) = (&mut self.before[c][band], &mut self.earlier[c][band]);
                if !(start..end).contains(&band) {
                    (energy[c][band], *before, *earlier) = (0.0, SILENT, SILENT);
                } else if short {
                    *before = before.min(now);
                } else {
                    (*before, *earlier) = (now, *before);
                }
            }
        }
        self.energy = energy;
        self.seed = range.state();
        self.lost = 0;
        self.output(size, out);
    }

    /// Evens out the treble and adds the frame to `out`.
    fn output(&mut self, size: usize, out: &mut [f32]) {
        let count = self.channels.len();
        for (c, channel) in self.channels.iter_mut().enumerate() {
            let sound = &channel.sound[HISTORY..HISTORY + size];
            for (out, x) in out.iter_mut().skip(c).step_by(count).zip(sound) {
                let y = x + channel.emphasis;
                channel.emphasis = 0.850_006_1 * y;
                *out += y * (1.0 / 32768.0);
            }
            channel.sound.copy_within(size..HISTORY + size + OVERLAP, 0);
        }
    }

    /// Blocks that did not get any pulses are filled with weak noise, otherwise the gaps are heard.
    #[allow(clippy::too_many_arguments)]
    fn refill(
        &mut self, shapes: &mut [[f32; LONGEST]; 2], filled: &[[u32; BANDS]; 2], energy: &Energy,
        bits: &[i32; BANDS], bands: std::ops::Range<usize>, coded: usize, log: usize,
    ) {
        for band in bands {
            let width = EDGES[band + 1] - EDGES[band];
            let depth = (1 + bits[band]) / width as i32 >> log;
            let limit = 0.5 * (-0.125 * depth as f32).exp2();
            let unit = 1.0 / ((width << log) as f32).sqrt();
            for c in 0..coded {
                let other = if coded == 1 { 1 } else { c };
                let last = |energy: &Energy| energy[c][band].max(energy[other][band]);
                let lowest = last(&self.before).min(last(&self.earlier));
                let mut level = 2.0 * (-(energy[c][band] - lowest).max(0.0)).exp2();
                if log == 3 {
                    level *= std::f32::consts::SQRT_2;
                }
                let level = level.min(limit) * unit;
                let place = &mut shapes[c][EDGES[band] << log..EDGES[band + 1] << log];
                let mut changed = false;
                for block in (0..1 << log).filter(|b| filled[c][band] >> b & 1 == 0) {
                    for v in place.iter_mut().skip(block).step_by(1 << log) {
                        *v = if noise(&mut self.seed) & 0x8000 != 0 { level } else { -level };
                    }
                    changed = true;
                }
                if changed {
                    normalize(place, 1.0);
                }
            }
        }
    }

    /// Adds concealment audio for a lost frame to `out`: the latest
    /// period is repeated and fades away.
    pub fn conceal(&mut self, size: usize, out: &mut [f32]) {
        let fade = [0.9f32, 0.7, 0.4, 0.15, 0.0][self.lost.min(4)];
        self.lost += 1;
        let mut mix = vec![0.0f32; HISTORY];
        for channel in &self.channels {
            mix.iter_mut().zip(&channel.sound).for_each(|(m, s)| *m += s);
        }
        let period = period(&mix);
        for channel in &mut self.channels {
            let sound = &mut channel.sound;
            let step = fade.powf(1.0 / LONGEST as f32);
            let mut level = 1.0;
            for at in HISTORY..HISTORY + size + OVERLAP {
                level *= step;
                let from = at - period * ((at - HISTORY) / period + 1);
                sound[at] = sound[from] * level;
            }
            // The overlap must look as if an ordinary frame had left it.
            let tail: [f32; OVERLAP] = std::array::from_fn(|i| sound[HISTORY + size + i]);
            for i in 0..OVERLAP {
                let (down, up) = (self.window[OVERLAP - 1 - i], self.window[i]);
                sound[HISTORY + size + i] = down * (down * tail[i] + up * tail[OVERLAP - 1 - i]);
            }
        }
        self.combs = Default::default();
        self.output(size, out);
    }
}

/// The shift between 2 and 15 ms where the audio resembles itself the most.
fn period(sound: &[f32]) -> usize {
    const SHORT: usize = 100;
    const LONG: usize = 720;
    let recent = &sound[sound.len() - LONG..];
    let likeness = |lag: usize, step: usize| {
        let old = &sound[sound.len() - LONG - lag..sound.len() - lag];
        let (mut cross, mut energy) = (0.0, 1e-9);
        for (a, b) in recent.iter().step_by(step).zip(old.iter().step_by(step)) {
            cross += a * b;
            energy += b * b;
        }
        if cross > 0.0 { cross * cross / energy } else { 0.0 }
    };
    let best = |lags: &mut dyn Iterator<Item = usize>, step: usize| {
        lags.map(|lag| (likeness(lag, step), lag)).fold((0.0, LONG), |a, b| if b.0 > a.0 { b } else { a }).1
    };
    let near = best(&mut (SHORT..=LONG).step_by(4), 4);
    best(&mut (near.saturating_sub(4).max(SHORT)..=(near + 4).min(LONG)), 1)
}

impl Channel {
    fn synthesize(&mut self, shape: &mut [f32], blocks: usize, transform: &mut Dct4, window: &[f32; OVERLAP]) {
        let size = shape.len() / blocks;
        let mut part = [0.0; LONGEST];
        let part = &mut part[..size];
        for block in 0..blocks {
            part.iter_mut().enumerate().for_each(|(k, v)| *v = shape[k * blocks + block]);
            transform.run(part);
            let out = &mut self.sound[HISTORY + block * size..][..size + OVERLAP];
            const HALF: usize = OVERLAP / 2;
            for i in 0..HALF {
                let v = part[size - HALF + i];
                out[i] += window[i] * v;
                out[OVERLAP - 1 - i] -= window[OVERLAP - 1 - i] * v;
            }
            for i in OVERLAP..size {
                out[i] = -part[size + HALF - 1 - i];
            }
            for i in 0..HALF {
                out[size + i] = -part[HALF - 1 - i] * window[OVERLAP - 1 - i];
                out[size + HALF + i] = -part[i] * window[HALF - 1 - i];
            }
        }
    }

    /// Reinforces the pitch. `combs` is for the two previous frames and this one.
    fn filter(&mut self, size: usize, combs: &[Comb; 3], window: &[f32; OVERLAP]) {
        for (at, pair) in [(0, &combs[..2]), (OVERLAP, &combs[1..])] {
            let end = if at == 0 { OVERLAP } else { size };
            let (old, new) = (pair[0], pair[1]);
            if old.gain == 0.0 && new.gain == 0.0 {
                continue;
            }
            let (from, to) = (old.weights(), new.weights());
            for i in at..end {
                let now = HISTORY + i;
                let mut sum = 0.0;
                let fade = window.get(i - at).map_or(1.0, |w| w * w);
                if old.gain != 0.0 && fade < 1.0 {
                    sum += (1.0 - fade) * old.echo(&self.sound, now, &from);
                }
                if new.gain != 0.0 {
                    sum += fade * new.echo(&self.sound, now, &to);
                }
                self.sound[now] += sum;
            }
        }
    }
}

/// An integer where small ones are the most likely. `zero` is the probability of zero, out of 32768.
fn laplace(range: &mut Range, zero: u32, decay: u32) -> i32 {
    // Far out every number and sign always has at least 1 of 32768.
    const RESERVED: u32 = 32;
    let at = range.find(32768);
    let (mut low, mut width, mut value) = (0, zero, 0);
    if at >= zero {
        value = 1;
        low = zero;
        width = ((32768 - RESERVED - zero) * (16384 - decay) >> 15) + 1;
        while width > 1 && at >= low + 2 * width {
            low += 2 * width;
            width = ((2 * width - 2) * decay >> 15) + 1;
            value += 1;
        }
        if width <= 1 {
            let more = (at - low) / 2;
            value += more as i32;
            low += 2 * more;
        }
        if at < low + width {
            value = -value;
        } else {
            low += width;
        }
    }
    range.update(low, (low + width).min(32768), 32768);
    value
}

fn coarse_energy(range: &mut Range, energy: &mut [[f32; BANDS]], bands: std::ops::Range<usize>, log: usize, alone: bool) {
    const TIME: [f32; 4] = [29440.0, 26112.0, 21248.0, 16384.0];
    const FREQUENCY: [f32; 4] = [30147.0, 22282.0, 12124.0, 6554.0];
    let (time, frequency) = if alone { (0.0, 4915.0) } else { (TIME[log], FREQUENCY[log]) };
    let odds = &ENERGY[2 * log + alone as usize];
    let mut carried = [0.0f32; 2];
    for band in bands {
        for (energy, carried) in energy.iter_mut().zip(&mut carried) {
            let left = range.total() - range.used();
            let step = if left >= 15 {
                let at = 2 * band.min(20);
                laplace(range, (odds[at] as u32) << 7, (odds[at + 1] as u32) << 6)
            } else if left >= 2 {
                [0, -1, 1][range.symbol_of(&[2, 1, 1], 4)]
            } else if left >= 1 {
                -(range.flag(1) as i32)
            } else {
                -1
            } as f32;
            let old = energy[band].max(-9.0);
            energy[band] = (time / 32768.0 * old + *carried + step).max(SILENT);
            *carried += step * (1.0 - frequency / 32768.0);
        }
    }
}

/// Per band: steps towards better resolution in frequency, or in time when negative.
fn resolution(range: &mut Range, bands: std::ops::Range<usize>, log: usize, short: bool) -> [i32; BANDS] {
    // Tables 60 to 63, and the choice between two tables.
    const LONG: [[[i32; 2]; 2]; 4] = [[[0, -1], [0, -1]], [[0, -1], [0, -2]], [[0, -2], [0, -3]], [[0, -2], [0, -3]]];
    const SHORT: [[[i32; 2]; 2]; 4] = [[[0, -1], [0, -1]], [[1, 0], [1, -1]], [[2, 0], [1, -1]], [[3, 0], [1, -1]]];
    let tables = if short { &SHORT[log] } else { &LONG[log] };
    let mut cost = if short { 2 } else { 4 };
    let mut total = range.total();
    let choice = log > 0 && range.used() + cost < total;
    total -= choice as i32;
    let (mut now, mut ever) = (0, 0);
    let mut picks = [0; BANDS];
    for band in bands.clone() {
        if range.used() + cost <= total {
            now ^= range.flag(cost as u32) as usize;
            ever |= now;
        }
        picks[band] = now;
        cost = if short { 4 } else { 5 };
    }
    let other = choice && tables[0][ever] != tables[1][ever] && range.flag(1);
    picks.map(|pick| tables[other as usize][pick])
}

#[allow(clippy::too_many_arguments)]
fn read_shapes(
    reader: &mut Shapes, shares: &allocation::Allocation, changes: &[i32; BANDS], bands: std::ops::Range<usize>,
    coded: usize, log: usize, blocks: usize, budget: i32, shapes: &mut [[f32; LONGEST]; 2],
    filled: &mut [[u32; BANDS]; 2],
) {
    let start = bands.start;
    let edge = |band: usize| EDGES[band] << log;
    let all = (1u32 << blocks) - 1;
    // The bands at full size, which higher bands can imitate.
    let mut source = [[0.0f32; LONGEST]; 2];
    let (mut from, mut move_on) = (0, true);
    let mut balance = shares.balance;
    let mut separate = shares.separate;
    let [x_all, y_all] = shapes;
    for band in bands.clone() {
        let (low, high) = (edge(band), edge(band + 1));
        let n = high - low;
        let used = reader.range.used_eighths();
        if band != start {
            balance -= used;
        }
        reader.left = budget - used - 1;
        reader.band = band;
        let mut bits = 0;
        if band < shares.coded {
            let share = balance / (shares.coded - band).min(3) as i32;
            bits = (reader.left + 1).min(shares.shape[band] + share).clamp(0, 16383);
        }
        if (low >= n + edge(start) || band == start + 1) && (move_on || from == 0) {
            from = band;
        }
        if band == start + 1 {
            // The first band can be too narrow, and then the end of it is repeated.
            let first = low - edge(start);
            if n > first {
                for source in &mut source {
                    source.copy_within(low + first - n..low, low);
                }
            }
        }
        let change = changes[band];
        let mut fill = [all; 2];
        let mut low_at = None;
        if from != 0 && (reader.spread != 3 || blocks > 1 || change < 0) {
            let at = edge(from).saturating_sub(n).max(edge(start));
            low_at = Some(at);
            let mut first = from - 1;
            while edge(first) > at {
                first -= 1;
            }
            let mut last = from;
            while last < band && edge(last) < at + n {
                last += 1;
            }
            fill = std::array::from_fn(|c| (first..last).fold(0, |mask, b| mask | filled[c.min(coded - 1)][b]));
        }
        if separate && band == shares.intensity {
            separate = false;
            let [a, b] = &mut source;
            a[edge(start)..low].iter_mut().zip(&b[edge(start)..low]).for_each(|(a, b)| *a = 0.5 * (*a + b));
        }
        let (x, y) = (&mut x_all[low..high], &mut y_all[low..high]);
        let mut keep = [[0.0; 176]; 2];
        let [keep_x, keep_y] = &mut keep;
        let old = |c: usize| low_at.map(|at| &source[c][at..at + n]);
        let log = log as i32;
        let mask = if separate {
            let first = reader.mono(x, bits / 2, blocks, old(0), log, change, Some(&mut keep_x[..n]), 1.0, fill[0]);
            let second = reader.mono(y, bits / 2, blocks, old(1), log, change, Some(&mut keep_y[..n]), 1.0, fill[1]);
            [first, second]
        } else {
            let fill = fill[0] | fill[1];
            let keep = Some(&mut keep_x[..n]);
            let mask = if coded == 2 {
                reader.stereo(x, y, bits, blocks, old(0), log, change, keep, fill)
            } else {
                reader.mono(x, bits, blocks, old(0), log, change, keep, 1.0, fill)
            };
            [mask; 2]
        };
        for c in 0..2 {
            source[c][low..high].copy_from_slice(&keep[c][..n]);
            filled[c][band] = mask[c];
        }
        balance += shares.shape[band] + used;
        move_on = bits > (n as i32) << 3;
    }
}
