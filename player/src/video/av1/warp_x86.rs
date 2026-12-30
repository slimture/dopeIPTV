//! The warp (7.11.3.5) for x86-64 with AVX2, one 8x8 block at a time. It
//! gives the same numbers as `block_warp` in `warp`, which is the model.
//! Every read and write goes through a slice of the right length.
//!
//! Every output has its own filter. The eight filters for a row are fetched
//! from the table and rearranged, so that the taps two by two for all eight
//! outputs are in the same register and can be multiplied with pmaddwd. Even
//! columns are in the lower half of the register and odd ones in the upper:
//! what they are multiplied with horizontally is then two ordinary reads from
//! the row. Horizontally the taps are already next to each other, and then it
//! is enough to add along the row (`row_of_words`, and `rows_of_bytes` for
//! bytes).
use super::super::plane::{Pixel, PlaneRef, same};
use super::{Shear, WARP_WORDS, WarpTarget, edge_row};
use std::arch::x86_64::*;

#[target_feature(enable = "avx2")]
#[inline]
fn load_b16(from: &[u8; 16]) -> __m128i {
    // SAFETY: the array is 16 bytes.
    unsafe { _mm_loadu_si128(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn load_b32(from: &[u8; 32]) -> __m256i {
    // SAFETY: the array is 32 bytes.
    unsafe { _mm256_loadu_si256(from.as_ptr().cast()) }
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
fn store_w8(to: &mut [i16], value: __m128i) {
    let to = &mut to[..8];
    // SAFETY: the slice is 16 bytes.
    unsafe { _mm_storeu_si128(to.as_mut_ptr().cast(), value) }
}

/// 16-bit numbers that may be read as they are.
trait Word: Copy {}
impl Word for u16 {}
impl Word for i16 {}

/// Two 128-bit registers as one of 256, the first one lowest.
#[target_feature(enable = "avx2")]
#[inline]
fn join(low: __m128i, high: __m128i) -> __m256i {
    _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(low), high)
}

/// The number of the filter in the table for position `sx`. Whatever `sx`
/// holds, the number fits in a byte, and the tables have 256 entries.
fn filter_number(sx: i32) -> u8 {
    ((sx >> super::WARPEDDIFF_PREC_BITS) + super::WARPEDPIXEL_PREC_SHIFTS) as u8
}

/// `filter_number` for eight positions, in the same order.
#[target_feature(enable = "avx2")]
#[inline]
fn filter_numbers(sx: __m256i) -> [u8; 8] {
    let offs = _mm256_add_epi32(_mm256_srai_epi32::<{ super::WARPEDDIFF_PREC_BITS }>(sx), _mm256_set1_epi32(super::WARPEDPIXEL_PREC_SHIFTS));
    let bytes = _mm256_packus_epi16(_mm256_packs_epi32(offs, offs), offs);
    let both = _mm_unpacklo_epi32(_mm256_castsi256_si128(bytes), _mm256_extracti128_si256::<1>(bytes));
    _mm_cvtsi128_si64(both).to_le_bytes()
}

/// The filters for eight outputs, where `sx` holds the positions (sx or sy in
/// 7.11.3.5, with the rounding already added) for the columns in register order.
/// Gives the taps two by two: pair `k` for all eight in register `k`.
#[target_feature(enable = "avx2")]
#[inline]
fn coefficients(sx: __m256i) -> [__m256i; 4] {
    let at = filter_numbers(sx);
    let filter = |i: usize| load_w8(&WARP_WORDS[usize::from(at[i])]);
    let rows = [join(filter(0), filter(4)), join(filter(1), filter(5)), join(filter(2), filter(6)), join(filter(3), filter(7))];
    let (a, b) = (_mm256_unpacklo_epi32(rows[0], rows[1]), _mm256_unpackhi_epi32(rows[0], rows[1]));
    let (c, d) = (_mm256_unpacklo_epi32(rows[2], rows[3]), _mm256_unpackhi_epi32(rows[2], rows[3]));
    [_mm256_unpacklo_epi64(a, c), _mm256_unpackhi_epi64(a, c), _mm256_unpacklo_epi64(b, d), _mm256_unpackhi_epi64(b, d)]
}

/// Like `coefficients` when all eight outputs have the same position `sx`, and
/// therefore the same filter.
#[target_feature(enable = "avx2")]
#[inline]
fn same_coefficients(sx: i32) -> [__m256i; 4] {
    let filter = load_w8(&WARP_WORDS[usize::from(filter_number(sx))]);
    let filter = join(filter, filter);
    [
        _mm256_shuffle_epi32::<0x00>(filter),
        _mm256_shuffle_epi32::<0x55>(filter),
        _mm256_shuffle_epi32::<0xAA>(filter),
        _mm256_shuffle_epi32::<0xFF>(filter),
    ]
}

/// The first two outputs in each half of the register, and the last two: bytes
/// `j` to `j + 7` for output `j`, in the same order as `WARP_BYTES`.
const fn byte_masks() -> [[u8; 32]; 2] {
    let mut masks = [[0u8; 32]; 2];
    let mut out = 0;
    while out < 8 {
        let mut t = 0;
        while t < 8 {
            // Outputs 0, 1 | 4, 5 in the first mask and 2, 3 | 6, 7 in the second.
            masks[out / 2 % 2][16 * (out / 4) + 8 * (out % 2) + t] = (out + super::BYTE_ORDER[t]) as u8;
            t += 1;
        }
        out += 1;
    }
    masks
}

static BYTE_MASKS: [[u8; 32]; 2] = byte_masks();

/// How much lower than in the standard the intermediate result in `rows_of_bytes` is.
const LOWER: i32 = super::BYTE_SUM_MID >> 3;

/// The horizontal step for bytes, with round0 = 3: `pairs[ i ]` becomes rows i
/// and i + 1 interleaved, columns 0 to 3 in the lower half and 4 to 7 in
/// the upper, all `LOWER` too low so that it fits in 16 bits.
///
/// Every output is eight bytes times eight taps, two outputs in each half of
/// a register. pmaddubsw and two horizontal additions then give the sum without
/// the filters having to be rearranged.
#[target_feature(enable = "avx2")]
#[inline]
fn rows_of_bytes(line: impl Fn(i32) -> __m128i, base: i32, shear: &Shear) -> [__m256i; 14] {
    let masks = [load_b32(&BYTE_MASKS[0]), load_b32(&BYTE_MASKS[1])];
    let steps = _mm256_mullo_epi32(_mm256_setr_epi32(-4, -3, -2, -1, 0, 1, 2, 3), _mm256_set1_epi32(shear.alpha));
    let filters = |i1: i32| {
        let base = base + shear.beta * i1;
        if shear.alpha == 0 {
            return [_mm256_set1_epi64x(super::WARP_BYTES[usize::from(filter_number(base))]); 2];
        }
        let f = filter_numbers(_mm256_add_epi32(_mm256_set1_epi32(base), steps)).map(|n| super::WARP_BYTES[usize::from(n)]);
        [_mm256_setr_epi64x(f[0], f[1], f[4], f[5]), _mm256_setr_epi64x(f[2], f[3], f[6], f[7])]
    };
    let mut coef = [_mm256_setzero_si256(); 2];
    // Each row by itself: the two half sums for every output.
    let mut rows = [_mm256_setzero_si256(); 16];
    for (row, i1) in rows[..15].iter_mut().zip(-7..) {
        if i1 == -7 || shear.beta != 0 {
            coef = filters(i1);
        }
        let taps = _mm256_broadcastsi128_si256(line(i1));
        *row = _mm256_hadd_epi16(
            _mm256_maddubs_epi16(_mm256_shuffle_epi8(taps, masks[0]), coef[0]),
            _mm256_maddubs_epi16(_mm256_shuffle_epi8(taps, masks[1]), coef[1]),
        );
    }
    let round = _mm256_set1_epi16((4 - super::BYTE_SUM_MID) as i16);
    let weave = _mm256_broadcastsi128_si256(_mm_setr_epi8(0, 1, 8, 9, 2, 3, 10, 11, 4, 5, 12, 13, 6, 7, 14, 15));
    let mut pairs = [_mm256_setzero_si256(); 14];
    let mut prev = _mm256_setzero_si256();
    for k in 0..8 {
        // Row 2 * k in the lower eight bytes of each half and the next one in the upper.
        let two = _mm256_srai_epi16::<3>(_mm256_add_epi16(_mm256_hadd_epi16(rows[2 * k], rows[2 * k + 1]), round));
        if k > 0 {
            pairs[2 * k - 1] = _mm256_shuffle_epi8(_mm256_alignr_epi8::<8>(two, prev), weave);
        }
        if k < 7 {
            pairs[2 * k] = _mm256_shuffle_epi8(two, weave);
        }
        prev = two;
    }
    pairs
}

/// The filters for a row in the horizontal step: register `k` has them for outputs
/// `2 * k` and `2 * k + 1`. `base` is the position in the middle of the row and `steps`
/// the shear times the distance of the columns to it, the even columns first.
#[target_feature(enable = "avx2")]
#[inline]
fn whole_filters(base: i32, step: i32, steps: __m256i) -> [__m256i; 4] {
    if step == 0 {
        return [_mm256_broadcastsi128_si256(load_w8(&WARP_WORDS[usize::from(filter_number(base))])); 4];
    }
    let at = filter_numbers(_mm256_add_epi32(_mm256_set1_epi32(base), steps));
    let mut out = [_mm256_setzero_si256(); 4];
    for (k, out) in out.iter_mut().enumerate() {
        *out = join(load_w8(&WARP_WORDS[usize::from(at[k])]), load_w8(&WARP_WORDS[usize::from(at[k + 4])]));
    }
    out
}

/// The sums for a row of eight outputs, the even ones lowest: output `j` is
/// pixels `j` to `j + 7` times its filter. Two horizontal additions
/// add them up, so the filters do not have to be rearranged.
#[target_feature(enable = "avx2")]
#[inline]
fn row_of_words(taps: &[u16; 15], coef: &[__m256i; 4]) -> __m256i {
    let mut sums = [_mm256_setzero_si256(); 4];
    for (k, sum) in sums.iter_mut().enumerate() {
        *sum = _mm256_madd_epi16(join(load_w8(&taps[2 * k..2 * k + 8]), load_w8(&taps[2 * k + 1..2 * k + 9])), coef[k]);
    }
    _mm256_hadd_epi32(_mm256_hadd_epi32(sums[0], sums[1]), _mm256_hadd_epi32(sums[2], sums[3]))
}

/// An 8x8 block to `pred`, which is `w` wide, with the top left corner of the block
/// at `at`: Round2( sum, round1 ) - bias. For bytes `round0` must be
/// 3, as the standard has it for eight bits. `shear` must be small enough
/// for the filter indices to fit in the table (see `warp_block`), and `last_x` and
/// `last_y` must be inside the plane.
///
/// When beta or delta is zero all rows have the same filter, and when alpha
/// or gamma is zero all columns in a row have the same: then they are fetched
/// once. That is the case for a transform that only scales.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub(super) fn warp_piece<P: Pixel>(
    src: &PlaneRef<'_, P>,
    last_x: i32,
    last_y: i32,
    target: &WarpTarget,
    shear: &Shear,
    round0: u32,
    round1: u32,
    bias: i32,
    pred: &mut [i16],
    w: usize,
    at: usize,
) {
    let ix4 = target.ix4.clamp(-8, i64::from(last_x) + 8) as i32;
    let iy4 = target.iy4.clamp(-8, i64::from(last_y) + 8) as i32;
    let round = 1 << (super::WARPEDDIFF_PREC_BITS - 1);
    let bytes = P::BYTES == 1;
    let ramp = if bytes { _mm256_setr_epi32(-4, -3, -2, -1, 0, 1, 2, 3) } else { _mm256_setr_epi32(-4, -2, 0, 2, -3, -1, 1, 3) };
    // The filters for a row: `base` is the position in the middle of the row, `step` the shear
    // between the columns and `steps` that times the distance of the columns from the middle.
    let filters = |base: i32, step: i32, steps: __m256i| {
        if step == 0 { same_coefficients(base) } else { coefficients(_mm256_add_epi32(_mm256_set1_epi32(base), steps)) }
    };

    let inside = ix4 - 7 >= 0 && ix4 + 7 <= last_x;
    let row = |i1: i32| src.row((iy4 + i1).clamp(0, last_y) as usize);
    let mut coef = [_mm256_setzero_si256(); 4];
    let pairs = if bytes {
        debug_assert_eq!(round0, 3);
        let line = |i1: i32| {
            let line = same::<P, u8>(row(i1)).unwrap_or_default();
            // Sixteen bytes if they exist, otherwise the fifteen that are needed.
            if inside && let Some(sixteen) = line[(ix4 - 7) as usize..].first_chunk::<16>() {
                return load_b16(sixteen);
            }
            let mut sixteen = [0; 16];
            sixteen[..15].copy_from_slice(&edge_row(line, ix4, last_x));
            load_b16(&sixteen)
        };
        rows_of_bytes(line, target.sx4 + round, shear)
    } else {
        // Fifteen rows of eight numbers, which fit in 16 bits. Two consecutive rows
        // are put in each 32-bit lane, the way the vertical step wants
        // them.
        let steps = _mm256_mullo_epi32(ramp, _mm256_set1_epi32(shear.alpha));
        let half = _mm256_set1_epi32((1 << round0) >> 1);
        let count = _mm_cvtsi32_si128(round0 as i32);
        let mut pairs = [_mm256_setzero_si256(); 14];
        let mut prev = _mm256_setzero_si256();
        for (i, i1) in (-7i32..8).enumerate() {
            let line = same::<P, u16>(row(i1)).unwrap_or_default();
            let edge;
            let taps = if inside {
                line[(ix4 - 7) as usize..].first_chunk::<15>().unwrap()
            } else {
                edge = edge_row(line, ix4, last_x);
                &edge
            };
            if i == 0 || shear.beta != 0 {
                coef = whole_filters(target.sx4 + round + shear.beta * i1, shear.alpha, steps);
            }
            let row = _mm256_sra_epi32(_mm256_add_epi32(row_of_words(taps, &coef), half), count);
            if i > 0 {
                pairs[i - 1] = _mm256_blend_epi16::<0xAA>(prev, _mm256_slli_epi32::<16>(row));
            }
            prev = row;
        }
        pairs
    };

    // Vertical.
    let steps = _mm256_mullo_epi32(ramp, _mm256_set1_epi32(shear.gamma));
    // The taps sum to 128, so what is missing horizontally is added here.
    let lower = if bytes { LOWER * 128 } else { 0 };
    let add = _mm256_set1_epi32(((1 << round1) >> 1) - (bias << round1) + lower);
    let count = _mm_cvtsi32_si128(round1 as i32);
    for (r, i1) in (-4i32..4).enumerate() {
        if r == 0 || shear.delta != 0 {
            coef = filters(target.sy4 + round + shear.delta * i1, shear.gamma, steps);
        }
        let mut sum = add;
        for k in 0..4 {
            sum = _mm256_add_epi32(sum, _mm256_madd_epi16(pairs[r + 2 * k], coef[k]));
        }
        let sum = _mm256_sra_epi32(sum, count);
        let (low, high) = (_mm256_castsi256_si128(sum), _mm256_extracti128_si256::<1>(sum));
        let value = if bytes {
            _mm_packs_epi32(low, high)
        } else {
            // Even columns lowest and odd ones highest: interleave them.
            _mm_blend_epi16::<0xAA>(low, _mm_slli_epi32::<16>(high))
        };
        store_w8(&mut pred[at + r * w..at + r * w + 8], value);
    }
}
