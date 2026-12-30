//! The transforms in registers of their own: the passes in 7.13.3 and the addition to the picture.
//! The kernels are the same as in the plain version (`Num` in itx.rs).
//!
//! With 8 bits in the picture everything that is stored fits in 16 bits (the plain pass
//! otherwise clips it to that), so every register holds twice as many rows
//! or columns as with 32. With 10 this applies to the columns, and to the rows when
//! the numbers are small (see `small`). The rest is computed with 32 bits (`Long`). The rows are
//! transposed eight columns at a time, both on the way in and out, and the answers of the columns
//! are added directly to the picture.
use super::super::plane::{Pixel, PlaneMut};
use super::*;
use std::mem::MaybeUninit;

#[cfg(target_arch = "x86_64")]
#[path = "itx_x86.rs"]
mod arch;
#[cfg(target_arch = "aarch64")]
#[path = "itx_neon.rs"]
mod arch;

/// The path this code is built for.
#[cfg(target_arch = "x86_64")]
pub const LEVEL: Level = Level::Avx2;
#[cfg(target_arch = "aarch64")]
pub const LEVEL: Level = Level::Neon;

/// A register with one position in T for `LANES` rows or columns.
///
/// The functions use instructions that exist only on the path `LEVEL`. They
/// are reached only through `block`, which requires it.
trait Reg: Num {
    /// How the residual is stored between the passes.
    type Elem: Copy;
    const NOTHING: Self::Elem;
    const LANES: usize;

    /// Columns `at` to `at + 8` from the first `LANES` rows in `coefs`,
    /// one register per column, and whether any of the numbers is nonzero. What is
    /// read is zeroed. With `tw` 4 there are only four columns. What lies
    /// outside `coefs` is zero.
    fn take_rows(coefs: &mut [i32], tw: usize, at: usize) -> ([Self; 8], bool);

    fn load(from: &[Self::Elem]) -> Self;

    /// 7.12.3: clipped to `r`.
    fn clipped(self, r: Clip) -> Self;

    /// Round2( v * 2896, 12 )
    fn rect(self) -> Self;

    /// Round2( v, n )
    fn rounded(self, n: u32) -> Self;

    /// The identity of length N and `rounded` in one step. The doublings in it
    /// may become larger than what fits in the register, but not the answer after
    /// the clipping to the limits of the columns. `n` is 0 to 2.
    fn identity_rounded<const N: usize>(self, n: u32) -> Self;

    /// Adds the numbers to the pixels, 4 or `LANES`, and clips to `max`.
    fn add_to<P: Pixel>(self, row: &mut [P], max: i32);
}

/// How a register is put in `res` between the passes, as numbers of the type `E`.
trait Put<E>: Reg {
    /// Writes eight columns to `LANES` rows of `stride` numbers. The numbers are
    /// clipped to the limits of the columns and fit in E.
    fn put_rows(t: &[Self; 8], res: &mut [E], stride: usize);
}

/// What a 16-bit `Num` can do besides the steps of the kernels.
trait Narrow: Num {
    /// ( v * k + 2^14 ) >> 15, where k fits in 16 bits.
    fn scaled(self, k: i32) -> Self;
    /// ( a + b + 1 ) >> 1 without the sum having to fit.
    fn middle(self, other: Self) -> Self;
    /// v >> 1
    fn halved(self) -> Self;
}

/// `Num::identity` where what does not fit is saturated. Enough for the columns: a
/// saturated number is still larger than the whole bit depth after the shift.
#[inline(always)]
fn identity_narrow<T: Narrow, const N: usize>(v: T) -> T {
    let add = |a: T, b: T| T::had(a, b, Clip::signed(16)).0;
    match N {
        4 => add(v, v.scaled(1697 * 8)),
        8 => add(v, v),
        16 => add(add(v, v), v.scaled(3394 * 8)),
        _ => add(add(v, v), add(v, v)),
    }
}

/// `Reg::identity_rounded`. m is the part of the product that is not the whole of v.
/// For N = 16 and n = 2, ( 2v + m + 2 ) >> 2 equals
/// ( v + ( m >> 1 ) + 1 ) >> 1: the bit of m that is dropped cannot change
/// the whole part.
#[inline(always)]
fn identity_shifted<T: Narrow, const N: usize>(v: T, n: u32) -> T {
    let add = |a: T, b: T| T::had(a, b, Clip::signed(16)).0;
    match (N, n) {
        (4, 1) => v.middle(v.scaled(1697 * 8)),
        (8, 1) | (32, 2) => v,
        (8, 2) => v.scaled(1 << 14),
        (16, 1) => add(v, v.scaled(3394 * 8).scaled(1 << 14)),
        (16, 2) => v.middle(v.scaled(3394 * 8).halved()),
        (32, 1) => add(v, v),
        (_, 0) => identity_narrow::<T, N>(v),
        // Not in the standard's table of shifts.
        _ => identity_narrow::<T, N>(v).scaled(1 << (15 - n)),
    }
}

/// Whether the path computes this bit depth.
pub fn fits<P: Pixel>(bit_depth: u8) -> bool {
    if bit_depth == 8 { P::BYTES == 1 } else { P::BYTES == 2 }
}

#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn dct<T: Num, const N: usize, const HALVED: usize>(t: &mut [T; N], r: Clip) {
    inverse_dct::<T, N, HALVED>(t, r)
}

#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn adst8<T: Num>(t: &mut [T; 8], r: Clip) {
    inverse_adst8(t, r)
}

#[inline(never)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn adst16<T: Num>(t: &mut [T; 16], r: Clip) {
    inverse_adst16(t, r)
}

/// The choice in 7.13.3 when the numbers from position `known` on are zero.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn transform<T: Num, const N: usize>(kind: Kind, t: &mut [T; N], r: Clip, known: usize) {
    match (kind, N) {
        (Kind::Dct, 32..) if known <= N / 8 => dct::<T, N, 3>(t, r),
        (Kind::Dct, 16..) if known <= N / 4 => dct::<T, N, 2>(t, r),
        (Kind::Dct, 8..) if known <= N / 2 => dct::<T, N, 1>(t, r),
        (Kind::Dct, _) => dct::<T, N, 0>(t, r),
        (Kind::Adst, 4) => {
            if let Some(t) = t.first_chunk_mut() {
                *t = T::adst4(*t);
            }
        }
        (Kind::Adst, 8) => {
            if let Some(t) = t.first_chunk_mut() {
                adst8(t, r);
            }
        }
        (Kind::Adst, 16) => {
            if let Some(t) = t.first_chunk_mut() {
                adst16(t, r);
            }
        }
        (Kind::Identity, _) => {
            for v in t {
                *v = v.identity::<N>();
            }
        }
        (Kind::Adst | Kind::Wht, _) => {}
    }
}

/// `row_pass` in itx.rs. `res` has `stride` numbers per row, at least eight, and is
/// zero when it gets here.
#[inline]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn rows_of<R: Put<E>, const N: usize, E>(tx: &Tx, coefs: &mut [i32], rows: usize, res: &mut [E], stride: usize) {
    let tw = N.min(32);
    for (coefs, res) in coefs[..rows * tw].chunks_mut(R::LANES * tw).zip(res.chunks_mut(R::LANES * stride)) {
        let mut t = [R::ZERO; N];
        let mut known = 0;
        for at in (0..tw).step_by(8) {
            let (columns, any) = R::take_rows(coefs, tw, at);
            if any {
                known = (at + 8).min(tw);
                for (v, column) in t[at..known].iter_mut().zip(columns) {
                    let v_in = column.clipped(tx.row_clamp);
                    *v = if tx.rect { v_in.rect() } else { v_in };
                }
            }
        }
        if known == 0 {
            continue;
        }
        if tx.row == Kind::Identity {
            for v in &mut t[..known] {
                *v = v.identity_rounded::<N>(tx.row_shift).clipped(tx.col_clamp);
            }
        } else {
            transform(tx.row, &mut t, tx.row_clamp, known);
            for v in &mut t {
                *v = v.rounded(tx.row_shift).clipped(tx.col_clamp);
            }
        }
        if tx.flip_lr {
            t.reverse();
        }
        let (parts, rest) = t.as_chunks::<8>();
        for (at, part) in parts.iter().enumerate() {
            R::put_rows(part, &mut res[at * 8..], stride);
        }
        // Only the blocks that are four wide.
        if let Some(rest) = rest.first_chunk::<4>() {
            let [a, b, c, d] = *rest;
            R::put_rows(&[a, b, c, d, R::ZERO, R::ZERO, R::ZERO, R::ZERO], res, stride);
        }
    }
}

/// `col_pass` in itx.rs and the last step in 7.12.3.
#[inline]
#[allow(clippy::too_many_arguments)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn columns_of<R: Reg, const N: usize, P: Pixel>(
    dst: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    tx: &Tx,
    rows: usize,
    res: &[R::Elem],
    stride: usize,
    max: i32,
) {
    let w = 1usize << tx.log2w;
    for at in (0..w).step_by(R::LANES) {
        let mut t = [R::ZERO; N];
        for (v, row) in t.iter_mut().zip(res.chunks(stride)).take(rows) {
            *v = R::load(&row[at..]);
        }
        transform(tx.col, &mut t, tx.col_clamp, rows);
        for (i, v) in t.iter().enumerate() {
            let line = if tx.flip_ud { N - 1 - i } else { i };
            v.rounded(tx.col_shift).add_to(dst.row_mut(x + at, y + line, w.min(R::LANES)), max);
        }
    }
}

/// Both passes with registers `R` for the rows and `C` for the columns. `AREA` is
/// at least the width times the height, each counted as at least eight.
#[inline(never)]
#[allow(clippy::too_many_arguments)]
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
fn passes<R: Put<C::Elem>, C: Reg, P: Pixel, const AREA: usize>(
    dst: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    tx: &Tx,
    coefs: &mut [i32],
    rows: usize,
    max: i32,
) {
    let mut res = [const { MaybeUninit::<C::Elem>::uninit() }; AREA];
    let stride = (1usize << tx.log2w).max(8);
    // The columns read only the rows that count, so only those need to be zero.
    // A whole 64x64 block is 16 kB, and usually it has only a few rows.
    // The rows are done in groups of `LANES`, so it is whole groups.
    let used = &mut res[..(rows.next_multiple_of(R::LANES) * stride).min(AREA)];
    used.fill(MaybeUninit::new(C::NOTHING));
    // SAFETY: all positions in `used` were just written.
    let res = unsafe { &mut *(std::ptr::from_mut(used) as *mut [C::Elem]) };
    by_length!(tx.log2w, rows_of [R] [_] (tx, coefs, rows, res, stride));
    by_length!(tx.log2h, columns_of [C] [P] (dst, x, y, tx, rows, res, stride, max));
}

/// How large the sum of a row's coefficients may be, unsigned, for
/// the row to be computed with 16 bits even though the picture has 10.
///
/// Every number in the kernels is a sum of the coefficients times factors that are
/// at most 2 (tested in `inget_vaxer_mer_an_dubbelt`). Everything is then below
/// 32000 plus a little rounding, so neither saturation nor clipping happens on the
/// way, and the answer is the same as with 32 bits.
pub const SMALL: u32 = 16000;

/// Whether the coefficients are this small in all rows of `tw` numbers.
#[inline(always)]
fn small(coefs: &[i32], tw: usize) -> bool {
    // With the cap per number the sum cannot wrap around.
    coefs.chunks_exact(tw).all(|row| row.iter().map(|c| c.unsigned_abs().min(SMALL + 1)).sum::<u32>() <= SMALL)
}

/// `plain::block` on this path, for bit depths that `fits` accepts and without WHT.
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
pub fn block<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, y: usize, tx: &Tx, coefs: &mut [i32], rows: usize, max: i32) {
    use arch::{Eight, Long, Sixteen};
    let area = 1usize << (tx.log2w.max(3) + tx.log2h.max(3));
    if max > 1023 {
        return match area {
            ..=64 => passes::<Long, Long, P, 64>(dst, x, y, tx, coefs, rows, max),
            ..=256 => passes::<Long, Long, P, 256>(dst, x, y, tx, coefs, rows, max),
            ..=1024 => passes::<Long, Long, P, 1024>(dst, x, y, tx, coefs, rows, max),
            _ => passes::<Long, Long, P, 4096>(dst, x, y, tx, coefs, rows, max),
        };
    }
    // With 10 bits the rows get 18, but the columns 16 as with 8.
    if max != 255 && !small(&coefs[..rows << tx.log2w.min(5)], 1 << tx.log2w.min(5)) {
        return match (tx.log2w > 3, area) {
            (false, _) => passes::<Long, Eight, P, 256>(dst, x, y, tx, coefs, rows, max),
            (true, ..=256) => passes::<Long, Sixteen, P, 256>(dst, x, y, tx, coefs, rows, max),
            (true, ..=1024) => passes::<Long, Sixteen, P, 1024>(dst, x, y, tx, coefs, rows, max),
            (true, _) => passes::<Long, Sixteen, P, 4096>(dst, x, y, tx, coefs, rows, max),
        };
    }
    match (tx.log2w > 3, rows > 8) {
        (false, false) => passes::<Eight, Eight, P, 256>(dst, x, y, tx, coefs, rows, max),
        (false, true) => passes::<Sixteen, Eight, P, 256>(dst, x, y, tx, coefs, rows, max),
        (true, false) if area <= 256 => passes::<Eight, Sixteen, P, 256>(dst, x, y, tx, coefs, rows, max),
        (true, true) if area <= 256 => passes::<Sixteen, Sixteen, P, 256>(dst, x, y, tx, coefs, rows, max),
        (true, false) => passes::<Eight, Sixteen, P, 4096>(dst, x, y, tx, coefs, rows, max),
        (true, true) => passes::<Sixteen, Sixteen, P, 4096>(dst, x, y, tx, coefs, rows, max),
    }
}

/// `add_dc` built for this path.
#[cfg_attr(target_arch = "x86_64", target_feature(enable = "avx2"))]
#[cfg_attr(target_arch = "aarch64", target_feature(enable = "neon"))]
pub fn dc<P: Pixel>(dst: &mut PlaneMut<P>, x: usize, y: usize, w: usize, h: usize, dc: i32, max: i32) {
    add_dc(dst, x, y, w, h, dc, max)
}
