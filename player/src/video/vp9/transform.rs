//! From coefficients to the residual that is added to the picture (8.7).
use std::mem::MaybeUninit;

use super::frame::Pixel;
use super::steps;

/// Several numbers computed alike at once: one row or column each.
/// Every step in the standard is the sum of two or four products, which
/// is rounded and shifted 14 steps.
pub trait Lanes: Copy {
    const COUNT: usize;
    /// Room for 32 times 32 numbers.
    type Block;
    /// # Safety
    /// `COUNT` numbers must be readable.
    unsafe fn load(from: *const i32) -> Self;
    fn zero() -> Self;
    fn add(self, other: Self) -> Self;
    fn sub(self, other: Self) -> Self;
    fn neg(self) -> Self;
    fn scale(self, by: i32) -> Self;
    fn dot2(a: Self, by_a: i32, b: Self, by_b: i32) -> Self;
    #[allow(clippy::too_many_arguments)]
    fn dot4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self;
    /// Swaps rows and columns in `COUNT` times `COUNT` numbers.
    fn transpose(block: &mut [Self]);
}

/// One kind of pixels to add the result to.
pub trait Sink<P>: Lanes {
    /// Adds the numbers, rounded and shifted, to the `count` first pixels.
    ///
    /// # Safety
    /// `count` pixels must be readable and writable.
    unsafe fn add_to(self, to: *mut P, count: usize, shift: i32, max: i32);
}

/// Without SIMD: one number at a time.
#[derive(Clone, Copy)]
pub struct Plain(i32);

fn round(sum: i64) -> Plain {
    Plain(((sum + 8192) >> 14) as i32)
}

impl Plain {
    fn times(self, by: i32) -> i64 {
        i64::from(self.0) * i64::from(by)
    }
}

impl Lanes for Plain {
    const COUNT: usize = 1;
    type Block = [Self; MAX * MAX];
    unsafe fn load(from: *const i32) -> Self {
        // SAFETY: promised by the caller.
        Self(unsafe { *from })
    }
    fn zero() -> Self {
        Self(0)
    }
    fn add(self, o: Self) -> Self {
        Self(self.0.wrapping_add(o.0))
    }
    fn sub(self, o: Self) -> Self {
        Self(self.0.wrapping_sub(o.0))
    }
    fn neg(self) -> Self {
        Self(self.0.wrapping_neg())
    }
    fn scale(self, by: i32) -> Self {
        round(self.times(by))
    }
    fn dot2(a: Self, by_a: i32, b: Self, by_b: i32) -> Self {
        round(a.times(by_a) + b.times(by_b))
    }
    fn dot4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self {
        round(a.times(by_a) + b.times(by_b) + c.times(by_c) + d.times(by_d))
    }
    fn transpose(_: &mut [Self]) {}
}

impl<P: Pixel> Sink<P> for Plain {
    unsafe fn add_to(self, to: *mut P, _: usize, shift: i32, max: i32) {
        // SAFETY: promised by the caller.
        unsafe {
            let value = to.read().to_i32() + (self.0.wrapping_add(1 << (shift - 1)) >> shift);
            to.write(P::from_i32(value.clamp(0, max)));
        }
    }
}

/// 8.7.1.6, with the products gathered for each result.
#[inline(always)]
fn adst4<V: Lanes>(t: &mut [V]) {
    let [a, b, c, d] = [t[0], t[1], t[2], t[3]];
    t[0] = V::dot4(a, 5283, b, 13377, c, 15212, d, 9929);
    t[1] = V::dot4(a, 9929, b, 13377, c, -5283, d, -15212);
    t[2] = V::dot4(a, 13377, c, -13377, d, 13377, d, 0);
    t[3] = V::dot4(a, 15212, b, -13377, c, 9929, d, -5283);
}

/// A transform in one direction. `live` is how many of the first numbers may
/// be nonzero.
#[inline(always)]
fn line<V: Lanes>(t: &mut [V], adst: bool, live: usize) {
    match (t.len(), adst) {
        (4, false) => steps::dct4_4(t),
        (4, true) => adst4(t),
        (8, false) if live <= 4 => steps::dct8_4(t),
        (8, false) => steps::dct8_8(t),
        (8, true) => steps::adst8(t),
        (16, false) if live <= 4 => steps::dct16_4(t),
        (16, false) if live <= 8 => steps::dct16_8(t),
        (16, false) => steps::dct16_16(t),
        (16, true) => steps::adst16(t),
        (_, _) if live <= 8 => steps::dct32_8(t),
        (_, _) if live <= 16 => steps::dct32_16(t),
        (_, _) => steps::dct32_32(t),
    }
}

/// The widest block.
pub const MAX: usize = 32;

/// The whole transform (8.7.2) of a block of `N` times `N`. The coefficients
/// are laid out column by column, `high` and `wide` are how many rows and
/// columns may have any, and `kind` is as in `TX_TYPE`.
///
/// # Safety
/// `to` must hold the block, and `COUNT` pixels on each row.
#[inline(always)]
pub unsafe fn inverse<P: Pixel, V: Sink<P>, const N: usize>(
    coefs: &[i32],
    (wide, high): (usize, usize),
    kind: u8,
    to: *mut P,
    stride: usize,
    max: i32,
) {
    assert!(coefs.len() >= N * N.max(V::COUNT) && N <= MAX && wide <= N && high <= N);
    // Not zeroed: everything read in the second pass is written in the first.
    let mut middle = MaybeUninit::<V::Block>::uninit();
    let middle: *mut V = middle.as_mut_ptr().cast();
    const { assert!(size_of::<V::Block>() == size_of::<V>() * MAX * MAX.div_ceil(V::COUNT)) };
    // The rows, `COUNT` at a time. The result is transposed right away.
    for (part, rows) in (0..high).step_by(V::COUNT).enumerate() {
        let mut t = [V::zero(); N];
        for (x, t) in t[..wide].iter_mut().enumerate() {
            // SAFETY: within `coefs`, because `rows + COUNT` is at most N or COUNT.
            *t = unsafe { V::load(coefs.as_ptr().add(x * N + rows)) };
        }
        line(&mut t, kind & 2 != 0, wide);
        // Blocks of COUNT times COUNT: rows of eights one after another.
        for (group, columns) in (0..N).step_by(V::COUNT).enumerate() {
            let mut square = [V::zero(); 16];
            let square = &mut square[..V::COUNT];
            let count = V::COUNT.min(N);
            square[..count].copy_from_slice(&t[columns..columns + count]);
            V::transpose(square);
            for (i, v) in square[..count].iter().enumerate() {
                // SAFETY: `part * COUNT + i` is less than MAX, and `group`
                // less than MAX / COUNT.
                unsafe { middle.add((part * V::COUNT + i) + group * MAX).write(*v) };
            }
        }
    }
    let shift = (N.trailing_zeros() as i32 + 2).min(6);
    for (group, columns) in (0..N).step_by(V::COUNT).enumerate() {
        let mut t = [V::zero(); N];
        let live = high.next_multiple_of(V::COUNT).min(N);
        for (i, t) in t[..live].iter_mut().enumerate() {
            // SAFETY: the first `live` in the group were written above: `high` rounded
            // up to whole passes.
            *t = unsafe { middle.add(group * MAX + i).read() };
        }
        line(&mut t, kind & 1 != 0, high);
        for (y, v) in t.iter().enumerate() {
            // SAFETY: promised by the caller.
            unsafe { v.add_to(to.add(y * stride + columns), N, shift, max) };
        }
    }
}

/// Only the first coefficient: the same number everywhere.
///
/// # Safety
/// `to` must hold the block.
#[inline(always)]
pub unsafe fn constant<P: Pixel, const N: usize>(dc: i32, to: *mut P, stride: usize, max: i32) {
    let once = |v: i32| ((i64::from(v) * 11585 + 8192) >> 14) as i32;
    let shift = (N.trailing_zeros() + 2).min(6);
    let value = (once(once(dc)) + (1 << (shift - 1))) >> shift;
    for y in 0..N {
        // SAFETY: promised by the caller.
        P::lift(unsafe { std::slice::from_raw_parts_mut(to.add(y * stride), N) }, value, max);
    }
}

/// Lossless (8.7.1.10), always 4x4. The coefficients are laid out column
/// by column.
///
/// # Safety
/// `to` must hold the block.
pub unsafe fn lossless<P: Pixel>(coefs: &[i32; 16], to: *mut P, stride: usize, max: i32) {
    fn line(t: [i32; 4], shift: u32) -> [i32; 4] {
        let [mut a, mut c, mut d, mut b] = t.map(|v| v >> shift);
        a = a.wrapping_add(c);
        d = d.wrapping_sub(b);
        let e = a.wrapping_sub(d) >> 1;
        b = e.wrapping_sub(b);
        c = e.wrapping_sub(c);
        [a.wrapping_sub(b), b, c, d.wrapping_add(c)]
    }
    let rows: [[i32; 4]; 4] = std::array::from_fn(|y| line(std::array::from_fn(|x| coefs[x * 4 + y]), 2));
    for x in 0..4 {
        for (y, value) in line(std::array::from_fn(|y| rows[y][x]), 0).into_iter().enumerate() {
            // SAFETY: promised by the caller.
            unsafe {
                let to = to.add(y * stride + x);
                to.write(P::from_i32(to.read().to_i32().wrapping_add(value).clamp(0, max)));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The standard's steps verbatim, with its names (8.7.1.1 to 8.7.1.3).
    fn dct(t: &mut [f64]) {
        let n = t.len();
        let input = t.to_vec();
        for (i, out) in t.iter_mut().enumerate() {
            let term = |(k, x): (usize, &f64)| {
                let scale = if k == 0 { std::f64::consts::FRAC_1_SQRT_2 } else { 1.0 };
                x * scale * ((2 * i + 1) as f64 * k as f64 * std::f64::consts::PI / (2 * n) as f64).cos()
            };
            *out = input.iter().enumerate().map(term).sum();
        }
    }

    #[test]
    fn stegen_blir_en_cosinustransform() {
        for n in [4usize, 8, 16, 32] {
            for live in [n / 4, n / 2, n].into_iter().filter(|&l| l >= 4) {
                let input: Vec<i32> = (0..n).map(|i| if i < live { (i as i32 * 7919 % 801) - 400 } else { 0 }).collect();
                let mut exact: Vec<f64> = input.iter().map(|&v| f64::from(v)).collect();
                dct(&mut exact);
                let mut t: Vec<Plain> = input.iter().map(|&v| Plain(v)).collect();
                line(&mut t, false, live);
                for (a, b) in t.iter().zip(&exact) {
                    assert!((f64::from(a.0) - b).abs() < 6.0, "{n} {live}: {} mot {b}", a.0);
                }
            }
        }
    }
}
