//! Rörelse för hela bilden (GMC, ISO 14496-2, 7.8): upp till tre av bildens hörn
//! säger vart de har flyttat sig, och varje punkt följer med.
use super::motion::View;
use super::tables::TABLES;
use crate::video::mpeg2::bits::Bits;

/// Hur mycket punkterna har flyttat sig, i halva bildpunkter.
#[derive(Clone, Copy, Default)]
pub struct Trajectory([[i32; 2]; 3]);

impl Trajectory {
    pub fn parse(bits: &mut Bits, points: usize) -> Option<Self> {
        let mut this = Self::default();
        for value in this.0.iter_mut().take(points).flatten() {
            let size = u32::from(TABLES.sprite.read(bits)?);
            if size > 0 {
                let code = bits.take(size) as i32;
                *value = if code >> (size - 1) != 0 { code } else { code + 1 - (1 << size) };
            }
            bits.skip(1);
        }
        Some(this)
    }
}

/// Var en punkt hämtas: `start`, och så mycket mer för varje steg åt höger och
/// nedåt, allt förstorat med `1 << shift`.
#[derive(Clone, Copy)]
struct Plane {
    start: [i64; 2],
    right: [i64; 2],
    down: [i64; 2],
    shift: u32,
}

pub struct Warp {
    planes: [Plane; 2],
    /// Log2 av delarna en bildpunkt räknas i.
    accuracy: u32,
}

/// Till närmaste heltal, och från noll när det är mitt emellan.
fn round_div(a: i64, b: i64) -> i64 {
    (a.abs() + b / 2) / b * a.signum()
}

impl Warp {
    /// 7.8.4 och 7.8.5. Bilden börjar i noll, så de termerna är borta.
    pub fn new(trajectory: &Trajectory, (points, accuracy): (usize, u32), (width, height): (usize, usize)) -> Self {
        let (w, h) = (width as i64, height as i64);
        let s = 1i64 << accuracy;
        let r = 16 / s;
        let d = trajectory.0.map(|p| p.map(i64::from));
        // Hörnen i den förra bilden: uppe till vänster, uppe till höger, nere till vänster.
        let corner = |x: i64, y: i64, more: usize| {
            let moved = |axis: usize| d[0][axis] + if more > 0 { d[more][axis] } else { 0 };
            [s / 2 * (2 * x + moved(0)), s / 2 * (2 * y + moved(1))]
        };
        let zero = corner(0, 0, 0);
        let still = |start: [i64; 2]| Plane { start, right: [s, 0], down: [0, s], shift: 0 };
        let flat = [still(zero), still(zero.map(|v| v >> 1 | v & 1))];
        if points < 2 {
            return Self { planes: flat, accuracy };
        }
        // Hörnen flyttas ut till en bild vars sidor är tvåpotenser, i sextondelar.
        let (alpha, beta) = (width.next_power_of_two().ilog2(), height.next_power_of_two().ilog2());
        let (w2, h2) = (1i64 << alpha, 1i64 << beta);
        let one = corner(w, 0, 1);
        let out = |zero: i64, other: i64, length: i64, whole: i64, along: bool| {
            let base = if along { 16 * length } else { 0 };
            let extra = if along { 16 * whole } else { 0 };
            extra + round_div((length - whole) * r * zero + whole * (r * other - base), length)
        };
        let right = [out(zero[0], one[0], w, w2, true), out(zero[1], one[1], w, w2, false)];
        let across = [right[0] - r * zero[0], right[1] - r * zero[1]];
        let rho = 4 - accuracy;
        let (across, down, shift) = if points == 2 {
            // Bara vridning och storlek: nedåt är som åt höger, ett kvarts varv vridet.
            (across, [-across[1], across[0]], alpha + rho)
        } else {
            let two = corner(0, h, 2);
            let low = [out(zero[0], two[0], h, h2, false), out(zero[1], two[1], h, h2, true)];
            let least = alpha.min(beta);
            let down = [0, 1].map(|n| (low[n] - r * zero[n]) << (alpha - least));
            (across.map(|v| v << (beta - least)), down, alpha + beta + rho - least)
        };
        let luma = Plane { start: zero.map(|z| (z << shift) + (1 << (shift - 1))), right: across, down, shift };
        // Färgens punkter ligger mitt emellan ljusets, i dubbelt så stora steg.
        let whole = 1i64 << (shift - rho);
        let start = |n: usize| across[n] + down[n] + 2 * whole * r * zero[n] - 16 * whole + (1 << (shift + 1));
        let chroma = Plane { start: [start(0), start(1)], right: across.map(|v| 4 * v), down: down.map(|v| 4 * v), shift: shift + 2 };
        Self { planes: [luma, chroma], accuracy }
    }

    /// Ett block på `size` punkter, i ljuset (0) eller i en av färgerna (1).
    pub fn fetch(&self, plane: usize, from: &View, (x, y): (usize, usize), size: usize, rounding: i32, out: &mut [u8]) {
        let p = &self.planes[plane];
        let s = 1i32 << self.accuracy;
        let half = (1 << (2 * self.accuracy - 1)) - rounding;
        let (right, bottom) = (from.width as i64 - 1, from.height as i64 - 1);
        for (row, line) in out.chunks_exact_mut(size).enumerate() {
            let mut at = [0, 1].map(|n| p.start[n] + p.right[n] * x as i64 + p.down[n] * (y + row) as i64);
            for pixel in line {
                let [f, g] = at.map(|v| v >> p.shift);
                let (i, j) = (f >> self.accuracy, g >> self.accuracy);
                let (fx, fy) = ((f & i64::from(s - 1)) as i32, (g & i64::from(s - 1)) as i32);
                let get = |x: i64, y: i64| {
                    i32::from(from.data[from.start + y.clamp(0, bottom) as usize * from.step + x.clamp(0, right) as usize])
                };
                let above = (s - fx) * get(i, j) + fx * get(i + 1, j);
                let below = (s - fx) * get(i, j + 1) + fx * get(i + 1, j + 1);
                *pixel = (((s - fy) * above + fy * below + half) >> (2 * self.accuracy)) as u8;
                at = [at[0] + p.right[0], at[1] + p.right[1]];
            }
        }
    }

    /// Blockets rörelse i genomsnitt, som grannarna förutsäger sina ur.
    pub fn average(&self, (x, y): (usize, usize), quarter: bool, f_code: u32) -> [i16; 2] {
        let p = &self.planes[0];
        let finer = u32::from(quarter);
        let limit = 1i64 << (f_code + 4);
        let mut sum = [0i64; 2];
        for row in 0..16 {
            for column in 0..16 {
                let (i, j) = ((x + column) as i64, (y + row) as i64);
                let place = [i, j];
                for n in 0..2 {
                    sum[n] += ((p.start[n] + p.right[n] * i + p.down[n] * j) >> p.shift) - (place[n] << self.accuracy);
                }
            }
        }
        let down = self.accuracy + 8 - 1 - finer;
        sum.map(|v| round_div(v, 1 << down).clamp(-limit, limit - 1) as i16)
    }
}
