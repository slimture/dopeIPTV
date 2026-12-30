//! The inter prediction kernels for x86-64 with AVX2. They give the same
//! numbers as the plain code in `inter`, which is the model. Every read and
//! write goes through a slice of the right length, so nothing lands outside.
//!
//! Here finished predictions are weighted together, with and without a mask, and written to the
//! picture; the filters are in `motion_x86.rs`. Every kernel returns how many columns it did; the
//! rest, when the width does not divide evenly, is done by the plain code.
use super::super::plane::{Pixel, PlaneMut, PlaneRef, same, same_mut};
use std::arch::x86_64::*;

/// 16-bit numbers that may be read and written directly.
trait Word: Copy {}
impl Word for u16 {}
impl Word for i16 {}

#[target_feature(enable = "avx2")]
#[inline]
fn load_b4(from: &[u8]) -> __m128i {
    let from: [u8; 4] = from[..4].try_into().unwrap();
    _mm_cvtsi32_si128(i32::from_le_bytes(from))
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_b8(from: &[u8]) -> __m128i {
    let from: [u8; 8] = from[..8].try_into().unwrap();
    _mm_cvtsi64_si128(i64::from_le_bytes(from))
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_b16(from: &[u8]) -> __m128i {
    let from = &from[..16];
    // SAFETY: the slice is 16 bytes.
    unsafe { _mm_loadu_si128(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_b32(from: &[u8]) -> __m256i {
    let from = &from[..32];
    // SAFETY: the slice is 32 bytes.
    unsafe { _mm256_loadu_si256(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_w4<T: Word>(from: &[T]) -> __m128i {
    let from = &from[..4];
    // SAFETY: the slice is 8 bytes.
    unsafe { _mm_loadl_epi64(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_w8<T: Word>(from: &[T]) -> __m128i {
    let from = &from[..8];
    // SAFETY: the slice is 16 bytes.
    unsafe { _mm_loadu_si128(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_w16<T: Word>(from: &[T]) -> __m256i {
    let from = &from[..16];
    // SAFETY: the slice is 32 bytes.
    unsafe { _mm256_loadu_si256(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_b4(to: &mut [u8], value: __m128i) {
    to[..4].copy_from_slice(&_mm_cvtsi128_si32(value).to_le_bytes());
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_b8(to: &mut [u8], value: __m128i) {
    to[..8].copy_from_slice(&_mm_cvtsi128_si64(value).to_le_bytes());
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_b16(to: &mut [u8], value: __m128i) {
    let to = &mut to[..16];
    // SAFETY: the slice is 16 bytes.
    unsafe { _mm_storeu_si128(to.as_mut_ptr().cast(), value) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_b32(to: &mut [u8], value: __m256i) {
    let to = &mut to[..32];
    // SAFETY: the slice is 32 bytes.
    unsafe { _mm256_storeu_si256(to.as_mut_ptr().cast(), value) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_w4<T: Word>(to: &mut [T], value: __m128i) {
    let to = &mut to[..4];
    // SAFETY: the slice is 8 bytes.
    unsafe { _mm_storel_epi64(to.as_mut_ptr().cast(), value) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_w8<T: Word>(to: &mut [T], value: __m128i) {
    let to = &mut to[..8];
    // SAFETY: the slice is 16 bytes.
    unsafe { _mm_storeu_si128(to.as_mut_ptr().cast(), value) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn store_w16<T: Word>(to: &mut [T], value: __m256i) {
    let to = &mut to[..16];
    // SAFETY: the slice is 32 bytes.
    unsafe { _mm256_storeu_si256(to.as_mut_ptr().cast(), value) }
}

/// Sixteen 16-bit numbers to bytes, saturated to 0..255, in order.
#[target_feature(enable = "avx2")]
#[inline]
fn pack_bytes(value: __m256i) -> __m128i {
    _mm_packus_epi16(_mm256_castsi256_si128(value), _mm256_extracti128_si256::<1>(value))
}

/// `put_clip` in `inter`.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn put_clip<P: Pixel>(pred: &[i16], w: usize, h: usize, shift: u32, dst: &mut PlaneMut<'_, P>, x: usize, y: usize, max: i32) -> usize {
    let top = if P::BYTES == 1 { 255 } else { i32::from(i16::MAX) };
    if !(0..=top).contains(&max) || shift > 14 {
        return 0;
    }
    let half = _mm256_set1_epi16(((1 << shift) >> 1) as i16);
    let count = _mm_cvtsi32_si128(shift as i32);
    let half_half = _mm256_castsi256_si128(half);
    let round = |value: __m256i| _mm256_sra_epi16(_mm256_add_epi16(value, half), count);
    let round_half = |value: __m128i| _mm_sra_epi16(_mm_add_epi16(value, half_half), count);
    let mut done = 0;
    for (r, line) in pred.chunks_exact(w).take(h).enumerate() {
        let mut c = 0;
        if P::BYTES == 1 {
            let Some(row) = same_mut::<P, u8>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = _mm256_set1_epi8(max as u8 as i8);
            let max_half = _mm256_castsi256_si128(max);
            while c + 32 <= w {
                let (a, b) = (round(load_w16(&line[c..c + 16])), round(load_w16(&line[c + 16..c + 32])));
                let value = _mm256_permute4x64_epi64::<0xD8>(_mm256_packus_epi16(a, b));
                store_b32(&mut row[c..c + 32], _mm256_min_epu8(value, max));
                c += 32;
            }
            if c + 16 <= w {
                let value = pack_bytes(round(load_w16(&line[c..c + 16])));
                store_b16(&mut row[c..c + 16], _mm_min_epu8(value, max_half));
                c += 16;
            }
            if c + 8 <= w {
                let value = round_half(load_w8(&line[c..c + 8]));
                store_b8(&mut row[c..c + 8], _mm_min_epu8(_mm_packus_epi16(value, value), max_half));
                c += 8;
            }
            if c + 4 <= w {
                let value = round_half(load_w4(&line[c..c + 4]));
                store_b4(&mut row[c..c + 4], _mm_min_epu8(_mm_packus_epi16(value, value), max_half));
                c += 4;
            }
        } else {
            let Some(row) = same_mut::<P, u16>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = _mm256_set1_epi16(max as i16);
            let (zero, max_half) = (_mm256_setzero_si256(), _mm256_castsi256_si128(max));
            while c + 16 <= w {
                let value = round(load_w16(&line[c..c + 16]));
                store_w16(&mut row[c..c + 16], _mm256_min_epi16(_mm256_max_epi16(value, zero), max));
                c += 16;
            }
            if c + 8 <= w {
                let value = round_half(load_w8(&line[c..c + 8]));
                store_w8(&mut row[c..c + 8], _mm_min_epi16(_mm_max_epi16(value, _mm_setzero_si128()), max_half));
                c += 8;
            }
            if c + 4 <= w {
                let value = round_half(load_w4(&line[c..c + 4]));
                store_w4(&mut row[c..c + 4], _mm_min_epi16(_mm_max_epi16(value, _mm_setzero_si128()), max_half));
                c += 4;
            }
        }
        done = c;
    }
    done
}

/// `put_weighted` in `inter`. The average for eight bits is computed in 16 bits:
/// the sum of two predictions fits there (the test
/// `forutsagelsen_ryms_i_16_bitar`). Everything else is multiplied with pmaddwd.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn put_weighted<P: Pixel>(
    pred0: &[i16],
    pred1: &[i16],
    w: usize,
    h: usize,
    weights: (i32, i32),
    shift: u32,
    bias: i32,
    dst: &mut PlaneMut<'_, P>,
    x: usize,
    y: usize,
    max: i32,
) -> usize {
    let top = if P::BYTES == 1 { 255 } else { 65535 };
    let small = |v: i32| (-(1 << 15)..1 << 15).contains(&v);
    if !(0..=top).contains(&max) || !small(weights.0) || !small(weights.1) || !small(bias) || shift > 30 {
        return 0;
    }
    let add = (weights.0 + weights.1) * bias + ((1 << shift) >> 1);
    let count = _mm_cvtsi32_si128(shift as i32);
    let narrow = P::BYTES == 1 && weights == (1, 1) && small(add);
    let add16 = _mm256_set1_epi16(add as i16);
    let add = _mm256_set1_epi32(add);
    let pair = _mm256_set1_epi32((weights.1 << 16) | (weights.0 & 0xffff));
    let (add16_half, add_half, pair_half) = (_mm256_castsi256_si128(add16), _mm256_castsi256_si128(add), _mm256_castsi256_si128(pair));
    // Sixteen numbers from each prediction to sixteen 16-bit numbers, saturated.
    let mean = |a: __m256i, b: __m256i| _mm256_sra_epi16(_mm256_add_epi16(_mm256_add_epi16(a, b), add16), count);
    let mean_half = |a: __m128i, b: __m128i| _mm_sra_epi16(_mm_add_epi16(_mm_add_epi16(a, b), add16_half), count);
    let weigh = |pairs: __m256i| _mm256_sra_epi32(_mm256_add_epi32(_mm256_madd_epi16(pairs, pair), add), count);
    let weigh_half = |pairs: __m128i| _mm_sra_epi32(_mm_add_epi32(_mm_madd_epi16(pairs, pair_half), add_half), count);
    let mut done = 0;
    for (r, (line0, line1)) in pred0.chunks_exact(w).zip(pred1.chunks_exact(w)).take(h).enumerate() {
        let mut c = 0;
        if P::BYTES == 1 {
            let Some(row) = same_mut::<P, u8>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = _mm256_set1_epi8(max as u8 as i8);
            let max_half = _mm256_castsi256_si128(max);
            if narrow {
                while c + 32 <= w {
                    let a = mean(load_w16(&line0[c..c + 16]), load_w16(&line1[c..c + 16]));
                    let b = mean(load_w16(&line0[c + 16..c + 32]), load_w16(&line1[c + 16..c + 32]));
                    let value = _mm256_permute4x64_epi64::<0xD8>(_mm256_packus_epi16(a, b));
                    store_b32(&mut row[c..c + 32], _mm256_min_epu8(value, max));
                    c += 32;
                }
                if c + 16 <= w {
                    let value = pack_bytes(mean(load_w16(&line0[c..c + 16]), load_w16(&line1[c..c + 16])));
                    store_b16(&mut row[c..c + 16], _mm_min_epu8(value, max_half));
                    c += 16;
                }
                if c + 8 <= w {
                    let value = mean_half(load_w8(&line0[c..c + 8]), load_w8(&line1[c..c + 8]));
                    store_b8(&mut row[c..c + 8], _mm_min_epu8(_mm_packus_epi16(value, value), max_half));
                    c += 8;
                }
                if c + 4 <= w {
                    let value = mean_half(load_w4(&line0[c..c + 4]), load_w4(&line1[c..c + 4]));
                    store_b4(&mut row[c..c + 4], _mm_min_epu8(_mm_packus_epi16(value, value), max_half));
                    c += 4;
                }
            } else {
                while c + 16 <= w {
                    let (a, b) = (load_w16(&line0[c..c + 16]), load_w16(&line1[c..c + 16]));
                    let value = _mm256_packs_epi32(weigh(_mm256_unpacklo_epi16(a, b)), weigh(_mm256_unpackhi_epi16(a, b)));
                    store_b16(&mut row[c..c + 16], _mm_min_epu8(pack_bytes(value), max_half));
                    c += 16;
                }
                if c + 8 <= w {
                    let (a, b) = (load_w8(&line0[c..c + 8]), load_w8(&line1[c..c + 8]));
                    let value = _mm_packs_epi32(weigh_half(_mm_unpacklo_epi16(a, b)), weigh_half(_mm_unpackhi_epi16(a, b)));
                    store_b8(&mut row[c..c + 8], _mm_min_epu8(_mm_packus_epi16(value, value), max_half));
                    c += 8;
                }
                if c + 4 <= w {
                    let (a, b) = (load_w4(&line0[c..c + 4]), load_w4(&line1[c..c + 4]));
                    let value = weigh_half(_mm_unpacklo_epi16(a, b));
                    let value = _mm_packs_epi32(value, value);
                    store_b4(&mut row[c..c + 4], _mm_min_epu8(_mm_packus_epi16(value, value), max_half));
                    c += 4;
                }
            }
        } else {
            let Some(row) = same_mut::<P, u16>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = _mm256_set1_epi16(max as u16 as i16);
            let max_half = _mm256_castsi256_si128(max);
            while c + 16 <= w {
                let (a, b) = (load_w16(&line0[c..c + 16]), load_w16(&line1[c..c + 16]));
                let value = _mm256_packus_epi32(weigh(_mm256_unpacklo_epi16(a, b)), weigh(_mm256_unpackhi_epi16(a, b)));
                store_w16(&mut row[c..c + 16], _mm256_min_epu16(value, max));
                c += 16;
            }
            if c + 8 <= w {
                let (a, b) = (load_w8(&line0[c..c + 8]), load_w8(&line1[c..c + 8]));
                let value = _mm_packus_epi32(weigh_half(_mm_unpacklo_epi16(a, b)), weigh_half(_mm_unpackhi_epi16(a, b)));
                store_w8(&mut row[c..c + 8], _mm_min_epu16(value, max_half));
                c += 8;
            }
            if c + 4 <= w {
                let (a, b) = (load_w4(&line0[c..c + 4]), load_w4(&line1[c..c + 4]));
                let value = weigh_half(_mm_unpacklo_epi16(a, b));
                store_w4(&mut row[c..c + 4], _mm_min_epu16(_mm_packus_epi32(value, value), max_half));
                c += 4;
            }
        }
        done = c;
    }
    done
}

/// `put_average_pixels` in `inter`: pavgb and pavgw are exactly
/// ( a + b + 1 ) >> 1.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn put_average_pixels<P: Pixel>(
    src0: &PlaneRef<'_, P>,
    at0: (usize, usize),
    src1: &PlaneRef<'_, P>,
    at1: (usize, usize),
    w: usize,
    h: usize,
    dst: &mut PlaneMut<'_, P>,
    x: usize,
    y: usize,
    max: i32,
) -> usize {
    let top = if P::BYTES == 1 { 255 } else { 65535 };
    if !(0..=top).contains(&max) {
        return 0;
    }
    let mut done = 0;
    for r in 0..h {
        let mut c = 0;
        if P::BYTES == 1 {
            let line0 = &same::<P, u8>(src0.row(at0.1 + r)).unwrap_or_default()[at0.0..at0.0 + w];
            let line1 = &same::<P, u8>(src1.row(at1.1 + r)).unwrap_or_default()[at1.0..at1.0 + w];
            let Some(row) = same_mut::<P, u8>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = _mm256_set1_epi8(max as u8 as i8);
            let max_half = _mm256_castsi256_si128(max);
            while c + 32 <= w {
                let value = _mm256_avg_epu8(load_b32(&line0[c..c + 32]), load_b32(&line1[c..c + 32]));
                store_b32(&mut row[c..c + 32], _mm256_min_epu8(value, max));
                c += 32;
            }
            if c + 16 <= w {
                let value = _mm_avg_epu8(load_b16(&line0[c..c + 16]), load_b16(&line1[c..c + 16]));
                store_b16(&mut row[c..c + 16], _mm_min_epu8(value, max_half));
                c += 16;
            }
            if c + 8 <= w {
                let value = _mm_avg_epu8(load_b8(&line0[c..c + 8]), load_b8(&line1[c..c + 8]));
                store_b8(&mut row[c..c + 8], _mm_min_epu8(value, max_half));
                c += 8;
            }
            if c + 4 <= w {
                let value = _mm_avg_epu8(load_b4(&line0[c..c + 4]), load_b4(&line1[c..c + 4]));
                store_b4(&mut row[c..c + 4], _mm_min_epu8(value, max_half));
                c += 4;
            }
        } else {
            let line0 = &same::<P, u16>(src0.row(at0.1 + r)).unwrap_or_default()[at0.0..at0.0 + w];
            let line1 = &same::<P, u16>(src1.row(at1.1 + r)).unwrap_or_default()[at1.0..at1.0 + w];
            let Some(row) = same_mut::<P, u16>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = _mm256_set1_epi16(max as u16 as i16);
            let max_half = _mm256_castsi256_si128(max);
            while c + 16 <= w {
                let value = _mm256_avg_epu16(load_w16(&line0[c..c + 16]), load_w16(&line1[c..c + 16]));
                store_w16(&mut row[c..c + 16], _mm256_min_epu16(value, max));
                c += 16;
            }
            if c + 8 <= w {
                let value = _mm_avg_epu16(load_w8(&line0[c..c + 8]), load_w8(&line1[c..c + 8]));
                store_w8(&mut row[c..c + 8], _mm_min_epu16(value, max_half));
                c += 8;
            }
            if c + 4 <= w {
                let value = _mm_avg_epu16(load_w4(&line0[c..c + 4]), load_w4(&line1[c..c + 4]));
                store_w4(&mut row[c..c + 4], _mm_min_epu16(value, max_half));
                c += 4;
            }
        }
        done = c;
    }
    done
}

/// The first `N` numbers (16, 8 or 4) in the lower part of a register.
#[target_feature(enable = "avx2")]
#[inline]
fn words<const N: usize, T: Word>(from: &[T]) -> __m256i {
    match N {
        16 => load_w16(from),
        8 => _mm256_zextsi128_si256(load_w8(from)),
        _ => _mm256_zextsi128_si256(load_w4(from)),
    }
}

/// Like `words` for bytes, which become 16-bit numbers.
#[target_feature(enable = "avx2")]
#[inline]
fn wide<const N: usize>(from: &[u8]) -> __m256i {
    _mm256_cvtepu8_epi16(match N {
        16 => load_b16(from),
        8 => load_b8(from),
        _ => load_b4(from),
    })
}

/// The first `N` pixels in `row` as 16-bit numbers.
#[target_feature(enable = "avx2")]
#[inline]
fn points<const N: usize, P: Pixel>(row: &[P]) -> __m256i {
    if let Some(row) = same::<P, u8>(row) {
        wide::<N>(row)
    } else {
        words::<N, u16>(same::<P, u16>(row).unwrap_or_default())
    }
}

/// Writes the first `N` numbers, which are within the bit depth, as pixels.
#[target_feature(enable = "avx2")]
#[inline]
fn put<const N: usize, P: Pixel>(row: &mut [P], value: __m256i) {
    if let Some(row) = same_mut::<P, u8>(row) {
        let bytes = pack_bytes(value);
        match N {
            16 => store_b16(row, bytes),
            8 => store_b8(row, bytes),
            _ => store_b4(row, bytes),
        }
    } else if let Some(row) = same_mut::<P, u16>(row) {
        match N {
            16 => store_w16(row, value),
            8 => store_w8(row, _mm256_castsi256_si128(value)),
            _ => store_w4(row, _mm256_castsi256_si128(value)),
        }
    }
}

/// Runs `$step::<N>(c)` over `$w` columns, sixteen, eight and four at a time.
/// Gives how many columns that was.
macro_rules! across {
    ($w:expr, $step:ident) => {{
        let mut c = 0;
        while c + 16 <= $w {
            $step!(16, c);
            c += 16;
        }
        if c + 8 <= $w {
            $step!(8, c);
            c += 8;
        }
        if c + 4 <= $w {
            $step!(4, c);
            c += 4;
        }
        c
    }};
}

/// `blend_two` in `inter`.
#[target_feature(enable = "avx2")]
pub(super) fn blend_two<P: Pixel>(line0: &[i16], line1: &[i16], mask: &[u8], shift: u32, bias: i32, max: i32, row: &mut [P]) -> usize {
    if P::BYTES > 2 || !(0..=if P::BYTES == 1 { 255 } else { 32767 }).contains(&max) || !(1..=16).contains(&shift) {
        return 0;
    }
    let add = _mm256_set1_epi32(64 * bias + ((1 << shift) >> 1));
    let count = _mm_cvtsi32_si128(shift as i32);
    let (all, top) = (_mm256_set1_epi16(64), _mm256_set1_epi16(max as i16));
    let weigh = |pairs: __m256i, weights: __m256i| _mm256_sra_epi32(_mm256_add_epi32(_mm256_madd_epi16(pairs, weights), add), count);
    macro_rules! step {
        ($n:literal, $c:ident) => {
            let (a, b, m) = (words::<$n, i16>(&line0[$c..]), words::<$n, i16>(&line1[$c..]), wide::<$n>(&mask[$c..]));
            let rest = _mm256_sub_epi16(all, m);
            let low = weigh(_mm256_unpacklo_epi16(a, b), _mm256_unpacklo_epi16(m, rest));
            let high = weigh(_mm256_unpackhi_epi16(a, b), _mm256_unpackhi_epi16(m, rest));
            let value = _mm256_max_epi16(_mm256_packs_epi32(low, high), _mm256_setzero_si256());
            put::<$n, P>(&mut row[$c..], _mm256_min_epi16(value, top));
        };
    }
    across!(row.len(), step)
}

/// `blend_over` in `inter`.
#[target_feature(enable = "avx2")]
pub(super) fn blend_over<P: Pixel>(line: &[i16], mask: &[u8], post: u32, bias: i32, max: i32, row: &mut [P]) -> usize {
    let half = bias + ((1 << post.min(15)) >> 1);
    if P::BYTES > 2 || !(0..=if P::BYTES == 1 { 255 } else { 32767 }).contains(&max) || post > 14 || !(0..1 << 15).contains(&half) {
        return 0;
    }
    // The number plus bias and half, in 32 bits: the sum always fits there.
    let (ones, unit) = (_mm256_set1_epi16(1), _mm256_set1_epi32(half << 16 | 1));
    let count = _mm_cvtsi32_si128(post as i32);
    let (all, top) = (_mm256_set1_epi16(64), _mm256_set1_epi16(max as i16));
    let round = |pairs: __m256i| _mm256_sra_epi32(_mm256_madd_epi16(pairs, unit), count);
    let weigh = |pairs: __m256i, weights: __m256i| {
        _mm256_srai_epi32::<6>(_mm256_add_epi32(_mm256_madd_epi16(pairs, weights), _mm256_set1_epi32(32)))
    };
    macro_rules! step {
        ($n:literal, $c:ident) => {
            let (line, m) = (words::<$n, i16>(&line[$c..]), wide::<$n>(&mask[$c..]));
            let new = _mm256_packs_epi32(round(_mm256_unpacklo_epi16(line, ones)), round(_mm256_unpackhi_epi16(line, ones)));
            let new = _mm256_min_epi16(_mm256_max_epi16(new, _mm256_setzero_si256()), top);
            let (old, rest) = (points::<$n, P>(&row[$c..]), _mm256_sub_epi16(all, m));
            let value = if P::BYTES == 1 {
                // With eight bits the sum fits in 16.
                let sum = _mm256_add_epi16(_mm256_mullo_epi16(old, m), _mm256_mullo_epi16(new, rest));
                _mm256_srai_epi16::<6>(_mm256_add_epi16(sum, _mm256_set1_epi16(32)))
            } else {
                _mm256_packs_epi32(
                    weigh(_mm256_unpacklo_epi16(old, new), _mm256_unpacklo_epi16(m, rest)),
                    weigh(_mm256_unpackhi_epi16(old, new), _mm256_unpackhi_epi16(m, rest)),
                )
            };
            put::<$n, P>(&mut row[$c..], value);
        };
    }
    across!(row.len(), step)
}

/// `difference_mask` in `inter`: 7.11.3.12 for as many pixels as divide
/// evenly.
#[target_feature(enable = "avx2")]
pub(super) fn difference_mask(pred0: &[i16], pred1: &[i16], mask: &mut [u8], round: u32, mask_type: bool) -> usize {
    if !(1..=15).contains(&round) {
        return 0;
    }
    let count = _mm_cvtsi32_si128(round as i32 - 1);
    let (base, all, zero) = (_mm256_set1_epi16(38), _mm256_set1_epi16(64), _mm256_setzero_si256());
    macro_rules! step {
        ($n:literal, $c:ident) => {
            let (a, b) = (words::<$n, i16>(&pred0[$c..]), words::<$n, i16>(&pred1[$c..]));
            // The difference can be larger than 32767, but fits unsigned.
            let diff = _mm256_sub_epi16(_mm256_max_epi16(a, b), _mm256_min_epi16(a, b));
            let diff = _mm256_avg_epu16(_mm256_srl_epi16(diff, count), zero);
            let value = _mm256_min_epi16(_mm256_add_epi16(base, _mm256_srli_epi16::<4>(diff)), all);
            put::<$n, u8>(&mut mask[$c..], if mask_type { _mm256_sub_epi16(all, value) } else { value });
        };
    }
    across!(mask.len(), step)
}

/// The average of four mask values, two from each row: `halve_mask` in
/// `inter`.
#[target_feature(enable = "avx2")]
pub(super) fn halve_mask(upper: &[u8], lower: &[u8], out: &mut [u8]) -> usize {
    let ones = _mm_set1_epi8(1);
    let mean = |a: __m128i, b: __m128i| {
        let sum = _mm_add_epi16(_mm_maddubs_epi16(a, ones), _mm_maddubs_epi16(b, ones));
        _mm_avg_epu16(_mm_srli_epi16::<1>(sum), _mm_setzero_si128())
    };
    let mut c = 0;
    while c + 16 <= out.len() {
        let at = |i: usize| mean(load_b16(&upper[2 * c + i..]), load_b16(&lower[2 * c + i..]));
        store_b16(&mut out[c..], _mm_packus_epi16(at(0), at(16)));
        c += 16;
    }
    if c + 8 <= out.len() {
        let value = mean(load_b16(&upper[2 * c..]), load_b16(&lower[2 * c..]));
        store_b8(&mut out[c..], _mm_packus_epi16(value, value));
        c += 8;
    }
    if c + 4 <= out.len() {
        let value = mean(load_b8(&upper[2 * c..]), load_b8(&lower[2 * c..]));
        store_b4(&mut out[c..], _mm_packus_epi16(value, value));
        c += 4;
    }
    c
}
