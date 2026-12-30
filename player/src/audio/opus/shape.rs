//! The shape in each band: pulses, splitting in two, stereo and folding from lower
//! bands (RFC 6716, section 4.3.4).
use super::celt_tables::*;
use super::range::Range;
use std::f32::consts::FRAC_1_SQRT_2;
use std::sync::LazyLock;

/// The most numbers in a band, and the most pulses.
const WIDEST: usize = 176;
const MOST: usize = 128;

/// The number of ways to put k pulses on n numbers, V(n, k).
static WAYS: LazyLock<Vec<[u32; MOST + 1]>> = LazyLock::new(|| {
    let mut rows = vec![[0u32; MOST + 1]; WIDEST + 1];
    rows[0][0] = 1;
    for n in 1..=WIDEST {
        rows[n][0] = 1;
        for k in 1..=MOST {
            rows[n][k] = rows[n - 1][k].saturating_add(rows[n][k - 1]).saturating_add(rows[n - 1][k - 1]);
        }
    }
    rows
});

pub fn noise(seed: &mut u32) -> u32 {
    *seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
    *seed
}

pub fn normalize(x: &mut [f32], gain: f32) {
    let energy: f32 = x.iter().map(|v| v * v).sum();
    let scale = gain / (energy + 1e-15).sqrt();
    x.iter_mut().for_each(|v| *v *= scale);
}

/// Multiplies numbers with a 15-bit fraction, rounded.
fn times15(a: i32, b: i32) -> i32 {
    (a * b + (1 << 14)) >> 15
}

/// cos(pi/2 x) where x goes to 16384. All decoders must get the same number.
fn cosine(x: i32) -> i32 {
    let square = (4096 + x * x) >> 13;
    let inner = times15(square, 8277 + times15(-626, square));
    1 + 32767 - square + times15(square, -7651 + inner)
}

/// log2(tan) with an 11-bit fraction, from sine and cosine.
fn log_tangent(sine: i32, cosine: i32) -> i32 {
    let part = |v: i32| {
        let width = 32 - v.leading_zeros() as i32;
        let v = v << (15 - width);
        width * 2048 + times15(v, 7932 + times15(v, -2597))
    };
    part(sine) - part(cosine)
}

/// One step of Hadamard's transform on `stride` interleaved sequences.
fn haar(x: &mut [f32], stride: usize) {
    for pair in x.chunks_exact_mut(2 * stride) {
        let (low, high) = pair.split_at_mut(stride);
        for (a, b) in low.iter_mut().zip(high) {
            (*a, *b) = ((*a + *b) * FRAC_1_SQRT_2, (*a - *b) * FRAC_1_SQRT_2);
        }
    }
}

/// Where block number i ends up when the blocks are ordered by how fast they alternate.
fn sequency(count: usize) -> &'static [usize] {
    match count {
        2 => &[1, 0],
        4 => &[3, 0, 2, 1],
        8 => &[7, 0, 4, 3, 6, 1, 5, 2],
        _ => &[15, 0, 8, 7, 12, 3, 11, 4, 14, 1, 9, 6, 13, 2, 10, 5],
    }
}

/// Puts interleaved blocks after one another, or back.
fn regroup(x: &mut [f32], blocks: usize, by_change: bool, apart: bool) {
    let mut copy = [0.0; WIDEST];
    let copy = &mut copy[..x.len()];
    copy.copy_from_slice(x);
    let size = x.len() / blocks;
    for block in 0..blocks {
        let place = if by_change { sequency(blocks)[block] } else { block };
        for i in 0..size {
            let (mixed, whole) = (i * blocks + block, place * size + i);
            if apart {
                x[whole] = copy[mixed];
            } else {
                x[mixed] = copy[whole];
            }
        }
    }
}

fn rotate(x: &mut [f32], stride: usize, cos: f32, sin: f32) {
    let len = x.len();
    let mut turn = |i: usize| {
        let (a, b) = (x[i], x[i + stride]);
        x[i + stride] = cos * b + sin * a;
        x[i] = cos * a - sin * b;
    };
    (0..len - stride).for_each(&mut turn);
    (0..(len - stride).saturating_sub(stride)).rev().for_each(&mut turn);
}

/// Spreads out few pulses so that they do not sound like tones.
fn spread_out(x: &mut [f32], blocks: usize, pulses: usize, spread: usize) {
    let len = x.len();
    if spread == 0 || 2 * pulses >= len {
        return;
    }
    let gain = len as f32 / (len + [15, 10, 5][spread - 1] * pulses) as f32;
    let (sin, cos) = (std::f32::consts::FRAC_PI_4 * gain * gain).sin_cos();
    let size = len / blocks;
    // The root of the size, rounded.
    let mut stride = 0;
    if len >= 8 * blocks {
        stride = 1;
        while (stride * stride + stride) * blocks + (blocks >> 2) < len {
            stride += 1;
        }
    }
    for block in x.chunks_exact_mut(size) {
        if stride > 0 {
            rotate(block, stride, sin, cos);
        }
        rotate(block, 1, cos, sin);
    }
}

/// The row in the cost table. The first number is how many steps it has.
fn costs(log: i32, band: usize) -> &'static [u8] {
    let start = COST_START[(log + 1) as usize * 21 + band].max(0) as usize;
    &COST[start..start + COST[start] as usize + 1]
}

/// The step whose cost is closest to `bits`.
fn step_for(costs: &[u8], bits: i32) -> usize {
    let bits = bits - 1;
    let (mut low, mut high) = (0, costs.len() - 1);
    for _ in 0..6 {
        let middle = (low + high).div_ceil(2);
        if costs[middle] as i32 >= bits {
            high = middle;
        } else {
            low = middle;
        }
    }
    let below = if low == 0 { -1 } else { costs[low] as i32 };
    if bits - below <= costs[high] as i32 - bits { low } else { high }
}

fn cost(costs: &[u8], step: usize) -> i32 {
    if step == 0 { 0 } else { costs[step] as i32 + 1 }
}

/// How two halves share the energy.
struct Split {
    /// The angle, where 16384 is all the way to the second half.
    angle: i32,
    first: f32,
    second: f32,
    /// How many more bits the first half is to have.
    more: i32,
    spent: i32,
    opposite: bool,
}

pub struct Shapes<'r, 'd> {
    pub range: &'r mut Range<'d>,
    pub spread: usize,
    pub seed: u32,
    /// Eighths of a bit left of the frame.
    pub left: i32,
    pub band: usize,
    /// The first band where only one shape is sent for both channels.
    pub intensity: usize,
}

impl Shapes<'_, '_> {
    #[allow(clippy::too_many_arguments)]
    fn split(&mut self, n: usize, bits: i32, blocks: usize, outer: usize, log: i32, stereo: bool, fill: &mut u32) -> Split {
        let most = WIDTH_LOG[self.band] + log * 8;
        let offset = (most >> 1) - if stereo && n == 2 { 16 } else { 4 };
        let mut steps = steps(n as i32, bits, offset, most, stereo);
        if stereo && self.band >= self.intensity {
            steps = 1;
        }
        let before = self.range.used_eighths();
        let (mut angle, mut opposite) = (0, false);
        if steps > 1 {
            let raw = if stereo && n > 2 {
                self.stepped(steps)
            } else if outer > 1 || stereo {
                self.range.uniform(steps + 1)
            } else {
                self.triangular(steps)
            };
            angle = (raw * 16384 / steps) as i32;
        } else if stereo && bits > 16 && self.left > 16 {
            opposite = self.range.flag(2);
        }
        let spent = self.range.used_eighths() - before;
        let low = (1 << blocks) - 1;
        let (first, second, more) = match angle {
            0 => {
                *fill &= low;
                (32767, 0, -16384)
            }
            16384 => {
                *fill &= low << blocks;
                (0, 32767, 16384)
            }
            _ => {
                let (first, second) = (cosine(angle), cosine(16384 - angle));
                (first, second, times15((n as i32 - 1) << 7, log_tangent(second, first)))
            }
        };
        Split { angle, first: first as f32 / 32768.0, second: second as f32 / 32768.0, more, spent, opposite }
    }

    /// The first half of the angles are three times as likely as the rest.
    fn stepped(&mut self, steps: u32) -> u32 {
        let half = steps / 2;
        let edge = 3 * (half + 1);
        let total = edge + half;
        let at = self.range.find(total);
        if at < edge {
            let value = at / 3;
            self.range.update(3 * value, 3 * value + 3, total);
            value
        } else {
            self.range.update(at, at + 1, total);
            half + 1 + at - edge
        }
    }

    /// Angles in the middle are the most likely, and they fall off linearly in both directions.
    fn triangular(&mut self, steps: u32) -> u32 {
        let half = steps / 2;
        let total = (half + 1) * (half + 1);
        let at = self.range.find(total);
        let (mut value, mut low) = (0, 0);
        loop {
            let weight = if value <= half { value + 1 } else { steps + 1 - value };
            if at < low + weight || value == steps {
                self.range.update(low, low + weight, total);
                return value;
            }
            low += weight;
            value += 1;
        }
    }

    /// Fills `x` and gives which blocks got something.
    #[allow(clippy::too_many_arguments)]
    fn part(&mut self, x: &mut [f32], bits: i32, blocks: usize, low: Option<&[f32]>, log: i32, gain: f32, mut fill: u32) -> u32 {
        let n = x.len();
        if log >= 0 && n > 2 {
            let row = costs(log, self.band);
            if bits > row[row.len() - 1] as i32 + 12 {
                return self.halves(x, bits, blocks, low, log - 1, gain, fill);
            }
        }
        let row = costs(log, self.band);
        let mut step = step_for(row, bits);
        self.left -= cost(row, step);
        while self.left < 0 && step > 0 {
            self.left += cost(row, step);
            step -= 1;
            self.left -= cost(row, step);
        }
        if step > 0 {
            let pulses = if step < 8 { step } else { (8 + (step & 7)) << ((step >> 3) - 1) };
            return self.pulses(x, pulses, blocks, gain);
        }
        let all = (1 << blocks) - 1;
        fill &= all;
        if fill == 0 {
            x.fill(0.0);
            return 0;
        }
        match low {
            Some(low) => {
                for (x, low) in x.iter_mut().zip(low) {
                    *x = low + if noise(&mut self.seed) & 0x8000 != 0 { 1.0 / 256.0 } else { -1.0 / 256.0 };
                }
            }
            None => {
                x.iter_mut().for_each(|x| *x = (noise(&mut self.seed) as i32 >> 20) as f32);
                fill = all;
            }
        }
        normalize(x, gain);
        fill
    }

    #[allow(clippy::too_many_arguments)]
    fn halves(&mut self, x: &mut [f32], bits: i32, outer: usize, low: Option<&[f32]>, log: i32, gain: f32, mut fill: u32) -> u32 {
        if outer == 1 {
            fill = (fill & 1) | fill << 1;
        }
        let n = x.len() / 2;
        let blocks = outer.div_ceil(2);
        let split = self.split(n, bits, blocks, outer, log, false, &mut fill);
        let bits = bits - split.spent;
        let mut more = split.more;
        // Short blocks: give more to what comes after an attack.
        if outer > 1 && split.angle & 0x3fff != 0 {
            if split.angle > 8192 {
                more -= more >> (4 - log);
            } else {
                more = (more + ((n as i32) << 3 >> (5 - log))).min(0);
            }
        }
        let mut first_bits = ((bits - more) / 2).min(bits).max(0);
        let mut second_bits = bits - first_bits;
        self.left -= split.spent;
        let (first, second) = x.split_at_mut(n);
        let (low1, low2) = (low.map(|l| &l[..n]), low.map(|l| &l[n..]));
        let before = self.left;
        let (gain1, gain2) = (gain * split.first, gain * split.second);
        let shift = outer / 2;
        if first_bits >= second_bits {
            let mask = self.part(first, first_bits, blocks, low1, log, gain1, fill);
            let spare = first_bits - (before - self.left);
            if spare > 24 && split.angle != 0 {
                second_bits += spare - 24;
            }
            mask | self.part(second, second_bits, blocks, low2, log, gain2, fill >> blocks) << shift
        } else {
            let mask = self.part(second, second_bits, blocks, low2, log, gain2, fill >> blocks) << shift;
            let spare = second_bits - (before - self.left);
            if spare > 24 && split.angle != 16384 {
                first_bits += spare - 24;
            }
            mask | self.part(first, first_bits, blocks, low1, log, gain1, fill)
        }
    }

    fn pulses(&mut self, x: &mut [f32], count: usize, blocks: usize, gain: f32) -> u32 {
        let n = x.len();
        let ways = &*WAYS;
        let mut index = self.range.uniform(ways[n][count]) as u64;
        let mut left = count;
        let mut energy = 0;
        for (j, out) in x.iter_mut().enumerate() {
            let (shorter, whole) = (&ways[n - j - 1], &ways[n - j]);
            let mut edge = (shorter[left] as u64 + whole[left] as u64) / 2;
            let negative = index >= edge;
            if negative {
                index -= edge;
            }
            let before = left;
            edge -= shorter[left] as u64;
            while edge > index {
                left -= 1;
                edge -= shorter[left] as u64;
            }
            index -= edge;
            let value = (before - left) as i32;
            energy += value * value;
            *out = if negative { -value } else { value } as f32;
        }
        let size = n / blocks;
        let mask = if blocks == 1 {
            1
        } else {
            let some = |b: &usize| x[b * size..(b + 1) * size].iter().any(|v| *v != 0.0);
            (0..blocks).filter(some).fold(0, |mask, b| mask | 1 << b)
        };
        let scale = gain / (energy as f32).sqrt();
        x.iter_mut().for_each(|v| *v *= scale);
        spread_out(x, blocks, count, self.spread);
        mask
    }

    fn single(&mut self, x: &mut [f32]) {
        let mut negative = false;
        if self.left >= 8 {
            negative = self.range.raw(1) == 1;
            self.left -= 8;
        }
        x[0] = if negative { -1.0 } else { 1.0 };
    }

    /// A band in one channel. `change` is steps towards better resolution in
    /// frequency, or in time when it is negative. The shape is also put in `keep`.
    #[allow(clippy::too_many_arguments)]
    pub fn mono(
        &mut self, x: &mut [f32], bits: i32, mut blocks: usize, low: Option<&[f32]>, log: i32, mut change: i32,
        keep: Option<&mut [f32]>, gain: f32, mut fill: u32,
    ) -> u32 {
        let n = x.len();
        if n == 1 {
            self.single(x);
            if let Some(keep) = keep {
                keep[0] = x[0];
            }
            return 1;
        }
        let long = blocks == 1;
        let mut copy = [0.0; WIDEST];
        let mut low = low.map(|low| {
            copy[..n].copy_from_slice(low);
            &mut copy[..n]
        });
        let joined = change.max(0) as usize;
        for k in 0..joined {
            if let Some(low) = &mut low {
                haar(low, 1 << k);
            }
            // Two blocks become one: it has something if either of them does.
            fill = (0..8).filter(|b| fill >> (2 * b) & 3 != 0).fold(0, |mask, b| mask | 1 << b);
        }
        blocks >>= joined;
        let mut size = n / blocks;
        let mut cut = 0;
        while size.is_multiple_of(2) && change < 0 {
            if let Some(low) = &mut low {
                haar(low, blocks);
            }
            fill |= fill << blocks;
            blocks *= 2;
            size /= 2;
            cut += 1;
            change += 1;
        }
        if blocks > 1 && let Some(low) = &mut low {
            regroup(low, blocks << joined, long, true);
        }
        let mut mask = self.part(x, bits, blocks, low.as_deref(), log, gain, fill);
        if blocks > 1 {
            regroup(x, blocks << joined, long, false);
        }
        for _ in 0..cut {
            blocks /= 2;
            mask |= mask >> blocks;
            haar(x, blocks);
        }
        for k in 0..joined {
            mask = (0..8).filter(|b| mask >> b & 1 != 0).fold(0, |all, b| all | 3 << (2 * b));
            haar(x, 1 << k);
        }
        blocks <<= joined;
        if let Some(keep) = keep {
            let scale = (n as f32).sqrt();
            keep.iter_mut().zip(x.iter()).for_each(|(k, x)| *k = x * scale);
        }
        mask & ((1 << blocks) - 1)
    }

    /// A band where the channels share the bits.
    #[allow(clippy::too_many_arguments)]
    pub fn stereo(
        &mut self, x: &mut [f32], y: &mut [f32], bits: i32, blocks: usize, low: Option<&[f32]>, log: i32,
        change: i32, keep: Option<&mut [f32]>, mut fill: u32,
    ) -> u32 {
        let n = x.len();
        if n == 1 {
            self.single(x);
            self.single(y);
            if let Some(keep) = keep {
                keep[0] = x[0];
            }
            return 1;
        }
        let whole = fill;
        let split = self.split(n, bits, blocks, blocks, log, true, &mut fill);
        let bits = bits - split.spent;
        self.left -= split.spent;
        let mask;
        if n == 2 {
            let both = split.angle != 0 && split.angle != 16384;
            let side_bits = if both { 8 } else { 0 };
            self.left -= side_bits;
            let swap = split.angle > 8192;
            let (main, other) = if swap { (&mut *y, &mut *x) } else { (&mut *x, &mut *y) };
            let sign = if both && self.range.raw(1) == 1 { -1.0 } else { 1.0 };
            mask = self.mono(main, bits - side_bits, blocks, low, log, change, keep, 1.0, whole);
            // The other is always perpendicular, so only the side is needed.
            other[0] = -sign * main[1];
            other[1] = sign * main[0];
            for (x, y) in x.iter_mut().zip(y.iter_mut()) {
                let (middle, side) = (split.first * *x, split.second * *y);
                (*x, *y) = (middle - side, middle + side);
            }
        } else {
            let mut middle_bits = ((bits - split.more) / 2).min(bits).max(0);
            let mut side_bits = bits - middle_bits;
            let before = self.left;
            if middle_bits >= side_bits {
                let first = self.mono(x, middle_bits, blocks, low, log, change, keep, 1.0, fill);
                let spare = middle_bits - (before - self.left);
                if spare > 24 && split.angle != 0 {
                    side_bits += spare - 24;
                }
                mask = first | self.mono(y, side_bits, blocks, None, log, change, None, split.second, fill >> blocks);
            } else {
                let second = self.mono(y, side_bits, blocks, None, log, change, None, split.second, fill >> blocks);
                let spare = side_bits - (before - self.left);
                if spare > 24 && split.angle != 16384 {
                    middle_bits += spare - 24;
                }
                mask = second | self.mono(x, middle_bits, blocks, low, log, change, keep, 1.0, fill);
            }
            merge(x, y, split.first);
        }
        if split.opposite {
            y.iter_mut().for_each(|y| *y = -*y);
        }
        mask
    }
}

/// How finely the angle is divided.
fn steps(n: i32, bits: i32, offset: i32, most: i32, stereo: bool) -> u32 {
    let numbers = if stereo && n == 2 { 2 } else { 2 * n - 1 };
    let bits = ((bits + numbers * offset) / numbers).min(bits - most - 32).min(64);
    if bits < 4 {
        return 1;
    }
    // 2^(x/8) with a 14-bit fraction.
    const POWERS: [u32; 8] = [16384, 17866, 19483, 21247, 23170, 25267, 27554, 30048];
    let steps = POWERS[bits as usize & 7] >> (14 - (bits >> 3));
    steps.div_ceil(2) * 2
}

/// Mid and side to left and right, with full energy in both.
fn merge(x: &mut [f32], y: &mut [f32], middle: f32) {
    let cross: f32 = middle * x.iter().zip(y.iter()).map(|(x, y)| x * y).sum::<f32>();
    let side: f32 = y.iter().map(|y| y * y).sum();
    let (left, right) = (middle * middle + side - 2.0 * cross, middle * middle + side + 2.0 * cross);
    if left < 6e-4 || right < 6e-4 {
        y.copy_from_slice(x);
        return;
    }
    let (left, right) = (1.0 / left.sqrt(), 1.0 / right.sqrt());
    for (x, y) in x.iter_mut().zip(y) {
        let (m, s) = (middle * *x, *y);
        (*x, *y) = (left * (m - s), right * (m + s));
    }
}
