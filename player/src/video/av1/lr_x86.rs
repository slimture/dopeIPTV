//! Loop restoration for x86-64 with AVX2. The two steps of the Wiener filter are written
//! by hand and give the same numbers as the plain code in `lr`, which is the model.
//! The rest is the plain code built once more with AVX2 turned on. Every
//! read and write goes through an array of the right length.
use std::arch::x86_64::*;

use super::super::plane::{Pixel, same_mut};
use super::{BoxPass, Source};

/// Sixteen 16-bit numbers from an array.
#[target_feature(enable = "avx2")]
#[inline]
fn load_u16(from: &[u16; 16]) -> __m256i {
    // SAFETY: the array is 32 bytes.
    unsafe { _mm256_loadu_si256(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_i16(from: &[i16; 16]) -> __m256i {
    // SAFETY: the array is 32 bytes.
    unsafe { _mm256_loadu_si256(from.as_ptr().cast()) }
}

/// Two filter taps side by side in every 32 bits, the way `_mm256_madd_epi16`
/// wants them. The numbers must fit in 16 bits.
#[target_feature(enable = "avx2")]
#[inline]
fn pair(first: i32, second: i32) -> __m256i {
    _mm256_set1_epi32((first & 0xffff) | (second << 16))
}

/// Like `wiener_h_plain`, sixteen pixels at a time and the rest with the plain
/// code. The values in `src` must be at most 4095, and the filter taps and the limits
/// must fit in 16 bits, as `Source::load` and `wiener_coefficients` give them.
#[target_feature(enable = "avx2")]
pub(super) fn wiener_h(src: &[u16], filter: &[i32; 7], round0: u32, range: (i32, i32), out: &mut [i16]) {
    let whole = out.len().min(src.len().saturating_sub(6)) / 16 * 16;
    let (c01, c23) = (pair(filter[0], filter[1]), pair(filter[2], filter[3]));
    let half = _mm256_set1_epi32(1 << (round0 - 1));
    let shift = _mm_cvtsi32_si128(round0 as i32);
    let (low, high) = (_mm256_set1_epi16(range.0 as i16), _mm256_set1_epi16(range.1 as i16));
    for (i, out) in out[..whole].as_chunks_mut::<16>().0.iter_mut().enumerate() {
        let window: &[u16; 22] = src[16 * i..][..22].try_into().unwrap();
        let at = |k: usize| load_u16(window[k..k + 16].try_into().unwrap());
        // The filter is symmetric: the pixels at the same distance from the center
        // are added first. The sum is at most 8190.
        let (outer, middle, inner) =
            (_mm256_add_epi16(at(0), at(6)), _mm256_add_epi16(at(1), at(5)), _mm256_add_epi16(at(2), at(4)));
        let centre = at(3);
        let sum = |pairs_a: __m256i, pairs_b: __m256i| {
            let sum = _mm256_add_epi32(_mm256_madd_epi16(pairs_a, c01), _mm256_madd_epi16(pairs_b, c23));
            _mm256_sra_epi32(_mm256_add_epi32(sum, half), shift)
        };
        // Pixels 0..4 and 8..12 in the first, and 4..8 and 12..16 in the
        // second: that is the order `_mm256_packs_epi32` puts back.
        let first = sum(_mm256_unpacklo_epi16(outer, middle), _mm256_unpacklo_epi16(inner, centre));
        let second = sum(_mm256_unpackhi_epi16(outer, middle), _mm256_unpackhi_epi16(inner, centre));
        let value = _mm256_min_epi16(_mm256_max_epi16(_mm256_packs_epi32(first, second), low), high);
        // SAFETY: the array is 32 bytes.
        unsafe { _mm256_storeu_si256(out.as_mut_ptr().cast(), value) };
    }
    super::wiener_h_plain(&src[whole..], filter, round0, range, &mut out[whole..]);
}

/// Like `wiener_v_plain`, sixteen pixels at a time and the rest with the plain
/// code. The filter taps must fit in 16 bits and `pixel_max` be at most 65535.
#[target_feature(enable = "avx2")]
pub(super) fn wiener_v<P: Pixel>(rows: [&[i16]; 7], filter: &[i32; 7], round1: u32, pixel_max: i32, out: &mut [P]) {
    let w = out.len();
    let rows = [&rows[0][..w], &rows[1][..w], &rows[2][..w], &rows[3][..w], &rows[4][..w], &rows[5][..w], &rows[6][..w]];
    // The rows at the same distance from the center have the same filter tap and are
    // paired. They cannot be added first: the intermediate values reach up to 24575.
    let taps = [pair(filter[0], filter[0]), pair(filter[1], filter[1]), pair(filter[2], filter[2]), pair(filter[3], 0)];
    let half = _mm256_set1_epi32(1 << (round1 - 1));
    let shift = _mm_cvtsi32_si128(round1 as i32);
    let max = _mm256_set1_epi16(pixel_max as i16);
    // Sixteen pixels from `x`, as 16-bit numbers within 0..=pixel_max.
    let sixteen = |x: usize| {
        let at = |t: usize| load_i16(rows[t][x..x + 16].try_into().unwrap());
        let (outer, middle, inner, centre) = ((at(0), at(6)), (at(1), at(5)), (at(2), at(4)), (at(3), _mm256_setzero_si256()));
        let sum = |outer: __m256i, middle: __m256i, inner: __m256i, centre: __m256i| {
            let sum = _mm256_add_epi32(
                _mm256_add_epi32(_mm256_madd_epi16(outer, taps[0]), _mm256_madd_epi16(middle, taps[1])),
                _mm256_add_epi32(_mm256_madd_epi16(inner, taps[2]), _mm256_madd_epi16(centre, taps[3])),
            );
            _mm256_sra_epi32(_mm256_add_epi32(sum, half), shift)
        };
        // Pixels 0..4 and 8..12 in the first, and 4..8 and 12..16 in the
        // second: that is the order `_mm256_packus_epi32` puts back.
        let first = sum(
            _mm256_unpacklo_epi16(outer.0, outer.1),
            _mm256_unpacklo_epi16(middle.0, middle.1),
            _mm256_unpacklo_epi16(inner.0, inner.1),
            _mm256_unpacklo_epi16(centre.0, centre.1),
        );
        let second = sum(
            _mm256_unpackhi_epi16(outer.0, outer.1),
            _mm256_unpackhi_epi16(middle.0, middle.1),
            _mm256_unpackhi_epi16(inner.0, inner.1),
            _mm256_unpackhi_epi16(centre.0, centre.1),
        );
        _mm256_min_epu16(_mm256_packus_epi32(first, second), max)
    };
    let mut whole = 0;
    if let Some(out) = same_mut::<P, u8>(out) {
        for out in out.as_chunks_mut::<16>().0 {
            // The plain code takes the low eight bits, whatever the value is.
            let low = _mm256_and_si256(sixteen(whole), _mm256_set1_epi16(0xff));
            let bytes = _mm256_permute4x64_epi64::<0b1000>(_mm256_packus_epi16(low, low));
            // SAFETY: the array is 16 bytes.
            unsafe { _mm_storeu_si128(out.as_mut_ptr().cast(), _mm256_castsi256_si128(bytes)) };
            whole += 16;
        }
    } else if let Some(out) = same_mut::<P, u16>(out) {
        for out in out.as_chunks_mut::<16>().0 {
            // SAFETY: the array is 32 bytes.
            unsafe { _mm256_storeu_si256(out.as_mut_ptr().cast(), sixteen(whole)) };
            whole += 16;
        }
    }
    let rest = [
        &rows[0][whole..],
        &rows[1][whole..],
        &rows[2][whole..],
        &rows[3][whole..],
        &rows[4][whole..],
        &rows[5][whole..],
        &rows[6][whole..],
    ];
    super::wiener_v_plain(rest, filter, round1, pixel_max, &mut out[whole..]);
}

// From here on the plain code, built with AVX2.

#[target_feature(enable = "avx2")]
pub(super) fn load<P: Pixel>(src: &Source<P>, y: isize, xs: (usize, usize), out: &mut [u16]) {
    src.load_plain(y, xs, out)
}

#[target_feature(enable = "avx2")]
pub(super) fn box_h5(src: &[u16], sum: &mut [u32], sq: &mut [u32]) {
    super::box_h5_plain(src, sum, sq)
}

#[target_feature(enable = "avx2")]
pub(super) fn box_h3(src: &[u16], sum: &mut [u32], sq: &mut [u32]) {
    super::box_h3_plain(src, sum, sq)
}

#[target_feature(enable = "avx2")]
pub(super) fn add5(ring: &[u32], first: usize, out: &mut [u32]) {
    super::add5_plain(ring, first, out)
}

#[target_feature(enable = "avx2")]
pub(super) fn add3(ring: &[u32], first: usize, out: &mut [u32]) {
    super::add3_plain(ring, first, out)
}

#[target_feature(enable = "avx2")]
pub(super) fn sgr_ab(sq: &[u32], sum: &[u32], pass: &BoxPass, bit_depth: u32, a_out: &mut [u32], b_out: &mut [u32]) {
    super::sgr_ab_plain(sq, sum, pass, bit_depth, a_out, b_out)
}

#[target_feature(enable = "avx2")]
pub(super) fn weigh_565(v: &[u32], out: &mut [u32]) {
    super::weigh_565_plain(v, out)
}

#[target_feature(enable = "avx2")]
pub(super) fn weigh_343_444(v: &[u32], out343: &mut [u32], out444: &mut [u32]) {
    super::weigh_343_444_plain(v, out343, out444)
}

#[target_feature(enable = "avx2")]
pub(super) fn sgr_flt<P: Pixel, const N: usize>(a: [&[u32]; N], b: [&[u32]; N], px: &[P], shift: i32, out: &mut [i32]) {
    super::sgr_flt_plain(a, b, px, shift, out)
}

#[target_feature(enable = "avx2")]
pub(super) fn sgr_mix<P: Pixel>(px: &[P], flt: (Option<&[i32]>, Option<&[i32]>), w: [i32; 3], pixel_max: i32, out: &mut [P]) {
    super::sgr_mix_plain(px, flt, w, pixel_max, out)
}
