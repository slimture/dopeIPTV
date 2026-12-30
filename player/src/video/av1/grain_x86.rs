//! The heavy loops of film grain for x86-64 with AVX2 (7.18.3.5). They give the same
//! numbers as the loops in `grain`, which is the reference. Every load and store
//! goes through a slice of the right length. A kernel does as many whole vectors as
//! fit and says how many pixels that was; the reference does the rest.
use super::{ChromaMix, Grain};
use super::super::plane::Pixel;
use super::Folded;
use std::arch::x86_64::*;

/// Numbers that may be read directly as bytes.
trait Plain: Copy {}
impl Plain for u8 {}
impl Plain for u16 {}
impl Plain for i16 {}

#[target_feature(enable = "avx2")]
#[inline]
fn load<T: Plain>(from: &[T]) -> __m256i {
    let from = &from[..32 / size_of::<T>()];
    // SAFETY: the slice is 32 bytes.
    unsafe { _mm256_loadu_si256(from.as_ptr().cast()) }
}

#[target_feature(enable = "avx2")]
#[inline]
fn store<T: Plain>(to: &mut [T], value: __m256i) {
    let to = &mut to[..32 / size_of::<T>()];
    // SAFETY: the slice is 32 bytes.
    unsafe { _mm256_storeu_si256(to.as_mut_ptr().cast(), value) }
}

/// ScalingLut for 32 bytes at once.
#[target_feature(enable = "avx2")]
#[inline]
fn lookup(x: __m256i, lut: &Folded) -> __m256i {
    let mirrored = _mm256_xor_si256(x, _mm256_set1_epi8(-1));
    let mut found = _mm256_setzero_si256();
    for part in 0..8 {
        // After the saturated addition the top bit is clear only for
        // values below the upper limit of the part, and pshufb gives zero when it is
        // set. The four lowest bits are untouched.
        let lift = _mm256_set1_epi8(0x70 - 16 * part as i8);
        let low = _mm256_shuffle_epi8(load(&lut.0[part]), _mm256_adds_epu8(x, lift));
        let high = _mm256_shuffle_epi8(load(&lut.0[8 + part]), _mm256_adds_epu8(mirrored, lift));
        found = _mm256_xor_si256(found, _mm256_xor_si256(low, high));
    }
    found
}

/// `noise_row` in the reference: the template is copied block by block, and the block's first
/// pixels are blended with what the block to the left wrote past its edge.
#[target_feature(enable = "avx2")]
pub fn noise_row<const STEP: usize>(noise: &mut [i16], grain: &[i16], starts: &[usize], down: usize, overlap: bool, leftmost: bool, limits: (i32, i32)) {
    // The weights for the pairs (old, new) in the first two pixels. In a
    // subsampled plane only the first one is blended.
    let weights = if STEP == 32 { _mm_set_epi16(0, 0, 0, 0, 27, 17, 17, 27) } else { _mm_set_epi16(0, 0, 0, 0, 0, 0, 22, 23) };
    let half = _mm_set1_epi32(16);
    let (min, max) = (_mm_set1_epi16(limits.0 as i16), _mm_set1_epi16(limits.1 as i16));
    for (block, (out, pair)) in noise.chunks_exact_mut(STEP).zip(starts.windows(2)).enumerate() {
        let from = pair[1] + down;
        let template = &grain[from..from + STEP];
        let mut first = load(template);
        if overlap && !(leftmost && block == 0) {
            let left = pair[0] + down + STEP;
            let old = &grain[left..left + 2];
            let old = _mm_cvtsi32_si128(i32::from(old[0] as u16) | (i32::from(old[1]) << 16));
            let new = _mm256_castsi256_si128(first);
            let sum = _mm_madd_epi16(_mm_unpacklo_epi16(old, new), weights);
            let sum = _mm_srai_epi32::<5>(_mm_add_epi32(sum, half));
            // What saturates here is outside the limits and gets clipped anyway.
            let mixed = _mm_min_epi16(_mm_max_epi16(_mm_packs_epi32(sum, sum), min), max);
            let mixed = if STEP == 32 { mixed } else { _mm_blend_epi16::<1>(new, mixed) };
            first = _mm256_blend_epi32::<1>(first, _mm256_castsi128_si256(mixed));
        }
        store(out, first);
        if STEP == 32 {
            store(&mut out[16..], load(&template[16..]));
        }
    }
}

/// The noise is applied to a row with eight bits: the scale is looked up by `index`,
/// and then as `add_noise` in the reference. `up` is how far ScalingLut is to be
/// moved up for Round2 to become what pmulhrsw computes, 4 to 7.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub fn add_noise_bytes(dst: &mut [u8], src: &[u8], index: &[u8], noise: &[i16], lut: &Folded, up: u32, min: u8, max: u8) -> usize {
    let zero = _mm256_setzero_si256();
    let up = _mm256_set1_epi16(1 << (up & 7));
    let (min, max) = (_mm256_set1_epi8(min as i8), _mm256_set1_epi8(max as i8));
    let mut done = 0;
    let rows = dst.chunks_exact_mut(32).zip(src.chunks_exact(32)).zip(index.chunks_exact(32)).zip(noise.chunks_exact(32));
    for (((dst, src), index), noise) in rows {
        let scale = lookup(load(index), lut);
        // Bytes become words within each half of the register, so the noise is arranged
        // the same way: pixels 0 to 7 and 16 to 23 in the one.
        let (first, second) = (load(noise), load(&noise[16..]));
        let noise_low = _mm256_permute2x128_si256::<0x20>(first, second);
        let noise_high = _mm256_permute2x128_si256::<0x31>(first, second);
        let scale_low = _mm256_mullo_epi16(_mm256_unpacklo_epi8(scale, zero), up);
        let scale_high = _mm256_mullo_epi16(_mm256_unpackhi_epi8(scale, zero), up);
        let pixels = load(src);
        let low = _mm256_add_epi16(_mm256_unpacklo_epi8(pixels, zero), _mm256_mulhrs_epi16(scale_low, noise_low));
        let high = _mm256_add_epi16(_mm256_unpackhi_epi8(pixels, zero), _mm256_mulhrs_epi16(scale_high, noise_high));
        let sum = _mm256_packus_epi16(low, high);
        store(dst, _mm256_min_epu8(_mm256_max_epu8(sum, min), max));
        done += 32;
    }
    done
}

/// `add_noise` in the reference for 16-bit pixels.
#[target_feature(enable = "avx2")]
pub fn add_noise_words(dst: &mut [u16], src: &[u16], scale: &[i16], noise: &[i16], min: i16, max: i16) -> usize {
    let (min, max) = (_mm256_set1_epi16(min), _mm256_set1_epi16(max));
    let mut done = 0;
    let rows = dst.chunks_exact_mut(16).zip(src.chunks_exact(16)).zip(scale.chunks_exact(16)).zip(noise.chunks_exact(16));
    for (((dst, src), scale), noise) in rows {
        let sum = _mm256_add_epi16(load(src), _mm256_mulhrs_epi16(load(scale), load(noise)));
        store(dst, _mm256_min_epi16(_mm256_max_epi16(sum, min), max));
        done += 16;
    }
    done
}

/// The overlap between two rows: `blend` in the reference for every pixel.
#[target_feature(enable = "avx2")]
pub fn blend_rows(noise: &mut [i16], old: &[i16], weights: (i32, i32), limits: (i32, i32)) -> usize {
    let weights = _mm256_set1_epi32((weights.1 << 16) | (weights.0 & 0xffff));
    let half = _mm256_set1_epi32(16);
    let (min, max) = (_mm256_set1_epi16(limits.0 as i16), _mm256_set1_epi16(limits.1 as i16));
    let mut done = 0;
    for (new, old) in noise.chunks_exact_mut(16).zip(old.chunks_exact(16)) {
        let (o, n) = (load(old), load(new));
        let low = _mm256_madd_epi16(_mm256_unpacklo_epi16(o, n), weights);
        let high = _mm256_madd_epi16(_mm256_unpackhi_epi16(o, n), weights);
        let low = _mm256_srai_epi32::<5>(_mm256_add_epi32(low, half));
        let high = _mm256_srai_epi32::<5>(_mm256_add_epi32(high, half));
        // What saturates here is outside the limits and gets clipped anyway.
        let mixed = _mm256_packs_epi32(low, high);
        store(new, _mm256_min_epi16(_mm256_max_epi16(mixed, min), max));
        done += 16;
    }
    done
}

/// averageLuma for eight-bit pixels: the mean of each pair.
#[target_feature(enable = "avx2")]
pub fn average_bytes(average: &mut [u8], luma: &[u8]) -> usize {
    let (zero, ones) = (_mm256_setzero_si256(), _mm256_set1_epi8(1));
    let mut done = 0;
    for (average, luma) in average.chunks_exact_mut(32).zip(luma.chunks_exact(64)) {
        let first = _mm256_avg_epu16(_mm256_maddubs_epi16(load(luma), ones), zero);
        let second = _mm256_avg_epu16(_mm256_maddubs_epi16(load(&luma[32..]), ones), zero);
        store(average, _mm256_permute4x64_epi64::<0xd8>(_mm256_packus_epi16(first, second)));
        done += 32;
    }
    done
}

/// averageLuma for 16-bit pixels.
#[target_feature(enable = "avx2")]
pub fn average_words(average: &mut [u16], luma: &[u16]) -> usize {
    let low = _mm256_set1_epi32(0xffff);
    let mut done = 0;
    for (average, luma) in average.chunks_exact_mut(16).zip(luma.chunks_exact(32)) {
        let (first, second) = (load(luma), load(&luma[16..]));
        let even = _mm256_packus_epi32(_mm256_and_si256(first, low), _mm256_and_si256(second, low));
        let odd = _mm256_packus_epi32(_mm256_srli_epi32::<16>(first), _mm256_srli_epi32::<16>(second));
        store(average, _mm256_permute4x64_epi64::<0xd8>(_mm256_avg_epu16(even, odd)));
        done += 16;
    }
    done
}

/// The reference built once more with AVX2 enabled: the compiler then computes
/// eight pixels at a time.
#[target_feature(enable = "avx2")]
pub fn mix_index<P: Pixel>(index: &mut [P], src: &[P], mix: ChromaMix, pixel_max: i32) {
    super::mix_index_row(index, src, mix, pixel_max);
}

/// The reference built once more with AVX2 enabled.
#[target_feature(enable = "avx2")]
#[allow(clippy::too_many_arguments)]
pub fn auto_regression(
    grain: &mut Grain,
    width: usize,
    height: usize,
    coeffs: &[u8],
    lag: usize,
    shift: u32,
    luma: Option<(&Grain, usize, usize)>,
    limits: (i32, i32),
) {
    super::auto_regression_rows(grain, width, height, coeffs, lag, shift, luma, limits);
}
