//! Uppskalningen på bredden (7.16) för x86-64 med AVX2. Ger samma tal som den
//! enkla koden i `superres`, som är förlagan, för alla värden. Varje läsning
//! och skrivning går genom ett fält av rätt längd.
use std::arch::x86_64::*;

use super::super::consts::*;
use super::super::plane::{Pixel, same, same_mut};
use super::super::tables::UPSCALE_FILTER;

/// Som `upscale_row_plain`, åtta punkter i taget. Punkter vid radens kanter,
/// de som blir över och andra sorters punkter går den enkla vägen.
#[target_feature(enable = "avx2")]
pub(super) fn upscale_row<P: Pixel>(src: &[P], dst: &mut [P], src_x: i64, step_x: i64, pixel_max: i32) {
    if let Some(src) = same::<P, u8>(src) {
        if let Some(dst) = same_mut::<P, u8>(dst) {
            let pair = |a: &[u8; 8], b: &[u8; 8]| {
                // SAFETY: fälten är 8 byte var.
                let (a, b) = unsafe { (_mm_loadl_epi64(a.as_ptr().cast()), _mm_loadl_epi64(b.as_ptr().cast())) };
                _mm256_cvtepu8_epi16(_mm_unpacklo_epi64(a, b))
            };
            let store = |to: &mut [u8; 8], value: __m128i| {
                // Den enkla koden tar de låga åtta bitarna, vad värdet än är.
                let low = _mm_and_si128(value, _mm_set1_epi16(0xff));
                // SAFETY: fältet är 8 byte.
                unsafe { _mm_storel_epi64(to.as_mut_ptr().cast(), _mm_packus_epi16(low, low)) }
            };
            return upscale_with(src, dst, src_x, step_x, pixel_max, 0, pair, store);
        }
    } else if let Some(src) = same::<P, u16>(src) {
        if let Some(dst) = same_mut::<P, u16>(dst) {
            let pair = |a: &[u16; 8], b: &[u16; 8]| {
                // SAFETY: fälten är 16 byte var.
                let both = unsafe { _mm256_loadu2_m128i(b.as_ptr().cast(), a.as_ptr().cast()) };
                // Talen ska kunna gångras som tal med tecken: 32768 dras ifrån här.
                _mm256_xor_si256(both, _mm256_set1_epi16(i16::MIN))
            };
            let store = |to: &mut [u16; 8], value: __m128i| {
                // SAFETY: fältet är 16 byte.
                unsafe { _mm_storeu_si128(to.as_mut_ptr().cast(), value) }
            };
            // Varje filters tal har summan 128: så mycket för litet blir varje summa.
            return upscale_with(src, dst, src_x, step_x, pixel_max, 128 << 15, pair, store);
        }
    }
    super::upscale_row_plain(src, dst, src_x, step_x, pixel_max)
}

/// `pair` ger åtta punkter ur vardera fönstret som tal om 16 bitar, det
/// första i registrets nedre halva, och `bias` är det som ska läggas till
/// varje summa för det `pair` har dragit ifrån. `store` skriver åtta tal om
/// 16 bitar som punkter.
#[target_feature(enable = "avx2")]
#[inline]
#[allow(clippy::too_many_arguments)]
fn upscale_with<T: Pixel>(
    src: &[T],
    dst: &mut [T],
    mut src_x: i64,
    step_x: i64,
    pixel_max: i32,
    bias: i32,
    pair: impl Fn(&[T; 8], &[T; 8]) -> __m256i,
    store: impl Fn(&mut [T; 8], __m128i),
) {
    // Fönstret och filtret för punkten vid `x`, om hela fönstret ligger i raden.
    let window = |x: i64| -> Option<(&[T; 8], &[i16; 8])> {
        let first = usize::try_from((x >> SUPERRES_SCALE_BITS) - i64::from(SUPERRES_FILTER_OFFSET)).ok()?;
        let filter = &UPSCALE_FILTER[((x & i64::from(SUPERRES_SCALE_MASK)) >> SUPERRES_EXTRA_BITS) as usize];
        Some((src.get(first..)?.first_chunk()?, filter))
    };
    let half = _mm256_set1_epi32((1 << (FILTER_BITS - 1)) + bias);
    let max = _mm_set1_epi16(pixel_max as i16);
    let (chunks, rest) = dst.as_chunks_mut::<8>();
    for out in chunks {
        let at = |j: i64| window(src_x + j * step_x);
        let all = (|| Some([at(0)?, at(1)?, at(2)?, at(3)?, at(4)?, at(5)?, at(6)?, at(7)?]))();
        if let Some(w) = all {
            // Punkt j i nedre halvan och punkt j + 4 i övre: fyra delsummor var.
            let products = |j: usize| {
                // SAFETY: fälten är 16 byte var.
                let taps = unsafe { _mm256_loadu2_m128i(w[j + 4].1.as_ptr().cast(), w[j].1.as_ptr().cast()) };
                _mm256_madd_epi16(pair(w[j].0, w[j + 4].0), taps)
            };
            // Delsummorna läggs ihop två och två tills punkterna ligger i ordning.
            let sums = _mm256_hadd_epi32(
                _mm256_hadd_epi32(products(0), products(1)),
                _mm256_hadd_epi32(products(2), products(3)),
            );
            let value = _mm256_srai_epi32::<FILTER_BITS>(_mm256_add_epi32(sums, half));
            let value = _mm256_permute4x64_epi64::<0b1000>(_mm256_packus_epi32(value, value));
            store(out, _mm_min_epu16(_mm256_castsi256_si128(value), max));
        } else {
            super::upscale_row_plain(src, out, src_x, step_x, pixel_max);
        }
        src_x += 8 * step_x;
    }
    super::upscale_row_plain(src, rest, src_x, step_x, pixel_max);
}
