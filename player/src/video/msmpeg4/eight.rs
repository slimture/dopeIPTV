//! What only WMV8 has: the picture header, split blocks and motion in quarter pixels. The bits
//! are described by Michael Niedermayer ("DIVX3 / MS-MPEG4v1-v3 / WMV7-8", 2003), and the
//! transform by Microsoft (US 7 263 232, figure 21).
use super::tables;
use super::{ordered, three};
use crate::video::Plane;
use crate::video::mpeg2::bits::Bits;
use crate::video::mpeg4::motion::{Vector, View};
use crate::video::vc1::vlc::Vlc;
use std::sync::LazyLock;

pub static MACROBLOCKS: LazyLock<[Vlc; 3]> = LazyLock::new(|| tables::EIGHT.each_ref().map(|t| ordered(t.iter().map(|m| m.0))));

/// What is in the track's description, for the whole film.
#[derive(Clone, Copy, Default)]
pub struct Film {
    pub rate: u32,
    quarters: bool,
    /// The edges between the blocks are smoothed.
    pub smooth: bool,
    splits: bool,
    /// Pictures without motion can be coded in an entirely different way.
    pub other: bool,
    pub choice: bool,
    pub each: bool,
    /// The number of slices.
    pub slices: usize,
}

impl Film {
    pub fn new(private: &[u8]) -> Option<Self> {
        let bits = &mut Bits::new(private.get(..4)?);
        bits.skip(5);
        let rate = bits.take(11);
        let [quarters, smooth, splits, other, choice, each] = std::array::from_fn(|_| bits.flag());
        Some(Self { rate, quarters, smooth, splits, other, choice, each, slices: bits.take(3) as usize }).filter(|f| f.slices > 0)
    }
}

/// How the blocks are split: whole, in height or in width.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Split {
    /// It is said for each macroblock.
    Each,
    Whole,
    Rows,
    Columns,
}

impl Split {
    pub fn read(bits: &mut Bits) -> Self {
        [Self::Whole, Self::Rows, Self::Columns][three(bits)]
    }
}

/// What is only said in pictures with motion.
pub struct Moving {
    pub skipped: Vec<bool>,
    pub table: usize,
    pub quarters: bool,
    pub split: Split,
}

impl Moving {
    pub fn read(bits: &mut Bits, film: &Film, quant: i32, (wide, high): (usize, usize)) -> Self {
        let mut skipped = vec![false; wide * high];
        match bits.take(2) {
            0 => {}
            1 => skipped.iter_mut().for_each(|s| *s = bits.flag()),
            2 => {
                for row in skipped.chunks_mut(wide) {
                    let all = bits.flag();
                    row.iter_mut().for_each(|s| *s = all || bits.flag());
                }
            }
            _ => {
                for x in 0..wide {
                    let all = bits.flag();
                    skipped[x..].iter_mut().step_by(wide).for_each(|s| *s = all || bits.flag());
                }
            }
        }
        let table = match quant {
            ..=10 => [0, 2, 1],
            ..=20 => [1, 0, 2],
            _ => [2, 1, 0],
        }[three(bits)];
        let quarters = film.quarters && bits.flag();
        let split = match film.splits {
            false => Split::Whole,
            true if !bits.flag() => Split::Each,
            true => Split::read(bits),
        };
        Self { skipped, table, quarters, split }
    }
}

/// The motion when it goes far outside the picture, and whether it can still go another
/// quarter. FFmpeg stops it one block before the picture and at the visible edge after it, and
/// there it becomes whole.
pub fn near(at: Vector, v: Vector, size: i32, limits: Vector) -> (Vector, bool) {
    let kept: Vector = std::array::from_fn(|n| {
        let place = at[n] + (v[n] >> 1);
        if place > -size && place < limits[n] { v[n] } else { 2 * (place.clamp(-size, limits[n]) - at[n]) }
    });
    (kept, (1 - size..limits[0]).contains(&(at[0] + (v[0] >> 1))))
}

/// Between two pixels, from four.
fn between(a: u8, b: u8, c: u8, d: u8) -> u8 {
    let [a, b, c, d] = [a, b, c, d].map(i32::from);
    ((9 * (b + c) - a - d + 8) >> 4).clamp(0, 255) as u8
}

/// Like `View::half`, but with four pixels in the filter. `right` moves another quarter to the
/// right.
pub fn quarter(view: &View, at: Vector, v: Vector, right: bool, out: &mut [u8], step: usize) {
    const W: usize = 16;
    let mut spare = [[0; W + 3]; W + 3];
    let (area, stride) = view.area(at[0] + (v[0] >> 1) - 1, at[1] + (v[1] >> 1) - 1, W + 3, W + 3, &mut spare);
    // The rows as they are, and halfway between two pixels sideways.
    let whole: [[u8; W + 1]; W + 3] = std::array::from_fn(|y| std::array::from_fn(|x| area[y * stride + x + 1]));
    let across: [[u8; W]; W + 3] = std::array::from_fn(|y| {
        let line = &area[y * stride..][..W + 3];
        std::array::from_fn(|x| between(line[x], line[x + 1], line[x + 2], line[x + 3]))
    });
    fn down<const N: usize>(from: &[[u8; N]; W + 3], half: bool) -> [[u8; N]; W] {
        std::array::from_fn(|y| if half { std::array::from_fn(|x| between(from[y][x], from[y + 1][x], from[y + 2][x], from[y + 3][x])) } else { from[y + 1] })
    }
    // Up when it is exactly halfway.
    let mean = |a: u8, b: u8| (a | b) - ((a ^ b) >> 1);
    let half = v[1] & 1 != 0;
    let (whole, across) = (down(&whole, half), down(&across, half));
    for (y, line) in out.chunks_mut(step).take(W).enumerate() {
        for (x, pixel) in line[..W].iter_mut().enumerate() {
            *pixel = match (v[0] & 1, right) {
                (0, false) => whole[y][x],
                (0, true) => mean(whole[y][x], across[y][x]),
                (_, false) => across[y][x],
                (_, true) => mean(across[y][x], whole[y][x + 1]),
            };
        }
    }
}

/// Eight values, with three extra bits left in one of the directions.
fn eight(v: [i32; 8], shift: u32) -> [i32; 8] {
    const W: [i32; 8] = [0, 2841, 2676, 2408, 0, 1609, 1108, 565];
    let [first, less, last] = if shift == 8 { [11, 0, 8] } else { [8, 3, 14] };
    let round = 1 << less >> 1;
    let (a, b) = ((v[0] << first) + (1 << last >> 1), v[4] << first);
    let half = W[6] * (v[2] + v[6]) + round;
    let (low, high) = ((half - (W[2] + W[6]) * v[6]) >> less, (half + (W[2] - W[6]) * v[2]) >> less);
    let outer = W[7] * (v[1] + v[7]) + round;
    let (p, q) = ((outer + (W[1] - W[7]) * v[1]) >> less, (outer - (W[1] + W[7]) * v[7]) >> less);
    let inner = W[3] * (v[5] + v[3]) + round;
    let (r, s) = ((inner - (W[3] - W[5]) * v[5]) >> less, (inner - (W[3] + W[5]) * v[3]) >> less);
    let turned = |v: i32| 181i32.wrapping_mul(v).wrapping_add(128) >> 8;
    let odd = [p + r, turned(p - r + q - s), turned(p - r - q + s), q + s];
    let even = [a + b + high, a - b + low, a - b - low, a + b - high];
    let one = |v: i32| i32::from((v >> last) as i16);
    std::array::from_fn(|n| if n < 4 { one(even[n] + odd[n]) } else { one(even[7 - n] - odd[7 - n]) })
}

/// A whole block (US 7 263 232, figure 21).
pub fn whole(block: &[i32; 64]) -> [i32; 64] {
    let mut out = [0; 64];
    for (to, line) in out.chunks_exact_mut(8).zip(block.chunks_exact(8)) {
        to.copy_from_slice(&eight(std::array::from_fn(|n| i32::from(line[n] as i16)), 8));
    }
    for x in 0..8 {
        eight(std::array::from_fn(|y| out[8 * y + x]), 14).into_iter().enumerate().for_each(|(y, v)| out[8 * y + x] = v);
    }
    out
}

/// Cosine in eight or four steps, for each frequency and pixel.
const fn waves<const N: usize>(sizes: [i32; N]) -> [[i32; N]; N] {
    let mut out = [[0; N]; N];
    let (mut k, mut x) = (0, 0);
    while k < N {
        let turn = (2 * x + 1) * k % (4 * N);
        let near = if turn > 2 * N { 4 * N - turn } else { turn };
        // The fourth part, where cosine is zero, never comes up.
        out[k][x] = if near > N { -sizes[2 * N - near] } else { sizes[near] };
        x += 1;
        if x == N {
            (k, x) = (k + 1, 0);
        }
    }
    out
}

/// The numbers and the rounding are measured from FFmpeg, because they are not in the
/// descriptions. The first is that of the average, as cosine for a quarter turn.
const LONG: [[i32; 8]; 8] = waves([16383, 22725, 21407, 19266, 16383, 12873, 8867, 4520]);
const SHORT: [[i32; 4]; 4] = waves([2896, 3784, 2896, 1567]);
const SHORT_FIRST: [[i32; 4]; 4] = waves([11585, 15137, 11585, 6270]);

/// First the rows and then the columns in half a block. `first` and `last` are the rounding and
/// how many bits are dropped.
fn half<const W: usize, const H: usize>(block: &[i32; 32], wide: &[[i32; W]; W], first: (i32, u32), high: &[[i32; H]; H], last: (i32, u32)) -> [[i32; W]; H] {
    let mut rows = [[first.0; W]; H];
    for (row, line) in rows.iter_mut().zip(block.chunks_exact(W)) {
        for (&v, wave) in line.iter().zip(wide).filter(|v| *v.0 != 0) {
            row.iter_mut().zip(wave).for_each(|(sum, w)| *sum = sum.wrapping_add(i32::from(v as i16) * w));
        }
        row.iter_mut().for_each(|v| *v = i32::from((*v >> first.1) as i16));
    }
    let mut out = [[last.0; W]; H];
    for (row, wave) in rows.iter().zip(high) {
        for (line, w) in out.iter_mut().zip(wave) {
            line.iter_mut().zip(row).for_each(|(sum, v)| *sum = sum.wrapping_add(v * w));
        }
    }
    out.iter_mut().flatten().for_each(|v| *v >>= last.1);
    out
}

/// Eight wide and four high.
pub fn low(block: &[i32; 32]) -> [[i32; 8]; 4] {
    half(block, &LONG, (1 << 10, 11), &SHORT, (1 << 16, 17))
}

/// Four wide and eight high.
pub fn narrow(block: &[i32; 32]) -> [[i32; 4]; 8] {
    half(block, &SHORT_FIRST, (1 << 9, 10), &LONG, (32 * LONG[0][0], 20))
}

/// Adds the differences to a part of the plane.
pub fn add<const W: usize>(plane: &mut Plane, start: usize, lines: &[[i32; W]]) {
    for (line, row) in plane.data[start..].chunks_mut(plane.stride).zip(lines) {
        line.iter_mut().zip(row).for_each(|(pixel, &v)| *pixel = (i32::from(*pixel) + v).clamp(0, 255) as u8);
    }
}
