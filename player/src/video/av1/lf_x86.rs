//! Byggstenarna till lf_simd.rs med AVX2: sexton tal om 16 bitar i ett
//! register, som två halvor om åtta. Allt som läser eller skriver
//! bildpunkter går genom skivor, så att fel längd ger panik.
use super::super::super::plane::{Pixel, same, same_mut};
use std::arch::x86_64::*;

/// Sexton tal om 16 bitar.
pub type W = __m256i;
/// En halva: åtta tal.
pub type H = __m128i;

#[inline]
#[target_feature(enable = "avx2")]
pub fn splat(value: i16) -> W {
    _mm256_set1_epi16(value)
}

#[inline]
#[target_feature(enable = "avx2")]
pub fn zero() -> W {
    _mm256_setzero_si256()
}

#[inline]
#[target_feature(enable = "avx2")]
pub fn zero_h() -> H {
    _mm_setzero_si128()
}

/// Ett tal för var fjärdedel: fyra linjer i rad får samma.
#[inline]
#[target_feature(enable = "avx2")]
pub fn units(values: [i16; 4]) -> W {
    let four = _mm_set_epi16(0, 0, 0, 0, values[3], values[2], values[1], values[0]);
    #[rustfmt::skip]
    let spread = _mm256_setr_epi8(
        0, 1, 0, 1, 0, 1, 0, 1, 2, 3, 2, 3, 2, 3, 2, 3,
        4, 5, 4, 5, 4, 5, 4, 5, 6, 7, 6, 7, 6, 7, 6, 7,
    );
    _mm256_shuffle_epi8(_mm256_broadcastsi128_si256(four), spread)
}

#[inline]
#[target_feature(enable = "avx2")]
pub fn add(a: W, b: W) -> W {
    _mm256_add_epi16(a, b)
}

#[inline]
#[target_feature(enable = "avx2")]
pub fn sub(a: W, b: W) -> W {
    _mm256_sub_epi16(a, b)
}

/// |a - b| för tal under 32768.
#[inline]
#[target_feature(enable = "avx2")]
pub fn absd(a: W, b: W) -> W {
    _mm256_abs_epi16(_mm256_sub_epi16(a, b))
}

/// Det minsta, med tecken.
#[inline]
#[target_feature(enable = "avx2")]
pub fn min(a: W, b: W) -> W {
    _mm256_min_epi16(a, b)
}

/// Det största, med tecken.
#[inline]
#[target_feature(enable = "avx2")]
pub fn max(a: W, b: W) -> W {
    _mm256_max_epi16(a, b)
}

/// Ettor i alla bitar där a > b, med tecken.
#[inline]
#[target_feature(enable = "avx2")]
pub fn gt(a: W, b: W) -> W {
    _mm256_cmpgt_epi16(a, b)
}

#[inline]
#[target_feature(enable = "avx2")]
pub fn and(a: W, b: W) -> W {
    _mm256_and_si256(a, b)
}

#[inline]
#[target_feature(enable = "avx2")]
pub fn or(a: W, b: W) -> W {
    _mm256_or_si256(a, b)
}

/// b där masken är noll, annars noll.
#[inline]
#[target_feature(enable = "avx2")]
pub fn andnot(mask: W, b: W) -> W {
    _mm256_andnot_si256(mask, b)
}

/// a där masken är satt, annars b.
#[inline]
#[target_feature(enable = "avx2")]
pub fn select(mask: W, a: W, b: W) -> W {
    _mm256_blendv_epi8(b, a, mask)
}

/// Skift åt höger utan tecken.
#[inline]
#[target_feature(enable = "avx2")]
pub fn shr<const N: i32>(a: W) -> W {
    _mm256_srli_epi16::<N>(a)
}

/// Skift åt höger med tecken.
#[inline]
#[target_feature(enable = "avx2")]
pub fn sar<const N: i32>(a: W) -> W {
    _mm256_srai_epi16::<N>(a)
}

/// Om någon bit är satt.
#[inline]
#[target_feature(enable = "avx2")]
pub fn any(mask: W) -> bool {
    _mm256_testz_si256(mask, mask) == 0
}

/// Vartannat tal ur a och b, inom var halva: först de fyra låga, sedan de
/// fyra höga.
#[inline]
#[target_feature(enable = "avx2")]
pub fn zip16(a: W, b: W) -> (W, W) {
    (_mm256_unpacklo_epi16(a, b), _mm256_unpackhi_epi16(a, b))
}

/// Som `zip16` med två tal i taget.
#[inline]
#[target_feature(enable = "avx2")]
pub fn zip32(a: W, b: W) -> (W, W) {
    (_mm256_unpacklo_epi32(a, b), _mm256_unpackhi_epi32(a, b))
}

/// Som `zip16` med fyra tal i taget.
#[inline]
#[target_feature(enable = "avx2")]
pub fn zip64(a: W, b: W) -> (W, W) {
    (_mm256_unpacklo_epi64(a, b), _mm256_unpackhi_epi64(a, b))
}

/// De låga halvorna av a och b.
#[inline]
#[target_feature(enable = "avx2")]
pub fn lo_lo(a: W, b: W) -> W {
    _mm256_permute2x128_si256::<0x20>(a, b)
}

/// De höga halvorna av a och b.
#[inline]
#[target_feature(enable = "avx2")]
pub fn hi_hi(a: W, b: W) -> W {
    _mm256_permute2x128_si256::<0x31>(a, b)
}

#[inline]
#[target_feature(enable = "avx2")]
pub fn join(lo: H, hi: H) -> W {
    _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(lo), hi)
}

/// Sexton bildpunkter som sexton tal.
#[inline]
#[target_feature(enable = "avx2")]
pub fn load16<P: Pixel>(row: &[P]) -> W {
    let row = &row[..16];
    if let Some(bytes) = same::<P, u8>(row) {
        // SAFETY: skivan har sexton byte.
        _mm256_cvtepu8_epi16(unsafe { _mm_loadu_si128(bytes.as_ptr().cast()) })
    } else if let Some(words) = same::<P, u16>(row) {
        // SAFETY: skivan har sexton tal om två byte.
        unsafe { _mm256_loadu_si256(words.as_ptr().cast()) }
    } else {
        let mut words = [0u16; 16];
        for (word, pixel) in words.iter_mut().zip(row) {
            *word = pixel.to_i32() as u16;
        }
        // SAFETY: fältet har sexton tal om två byte.
        unsafe { _mm256_loadu_si256(words.as_ptr().cast()) }
    }
}

/// Talen i var halva som bildpunkter i halvans början, för `store_lo` och
/// `store_hi`. Talen ska rymmas i bildpunkten.
#[inline]
#[target_feature(enable = "avx2")]
pub fn narrow<P: Pixel>(value: W) -> W {
    if std::any::TypeId::of::<P>() != std::any::TypeId::of::<u8>() {
        return value;
    }
    #[rustfmt::skip]
    let even = _mm256_setr_epi8(
        0, 2, 4, 6, 8, 10, 12, 14, -1, -1, -1, -1, -1, -1, -1, -1,
        0, 2, 4, 6, 8, 10, 12, 14, -1, -1, -1, -1, -1, -1, -1, -1,
    );
    _mm256_shuffle_epi8(value, even)
}

/// Sexton tal som sexton bildpunkter. Talen ska rymmas i bildpunkten.
#[inline]
#[target_feature(enable = "avx2")]
pub fn store16<P: Pixel>(row: &mut [P], value: W) {
    let row = &mut row[..16];
    if let Some(bytes) = same_mut::<P, u8>(row) {
        let packed = _mm256_permute4x64_epi64::<0b1000>(narrow::<u8>(value));
        // SAFETY: skivan har sexton byte.
        unsafe { _mm_storeu_si128(bytes.as_mut_ptr().cast(), _mm256_castsi256_si128(packed)) }
    } else if let Some(words) = same_mut::<P, u16>(row) {
        // SAFETY: skivan har sexton tal om två byte.
        unsafe { _mm256_storeu_si256(words.as_mut_ptr().cast(), value) }
    } else {
        let mut words = [0u16; 16];
        // SAFETY: fältet har sexton tal om två byte.
        unsafe { _mm256_storeu_si256(words.as_mut_ptr().cast(), value) }
        for (pixel, word) in row.iter_mut().zip(words) {
            *pixel = P::from_i32(i32::from(word));
        }
    }
}

/// Åtta bildpunkter som åtta tal.
#[inline]
#[target_feature(enable = "avx2")]
pub fn load8<P: Pixel>(row: &[P]) -> H {
    let row = &row[..8];
    if let Some(bytes) = same::<P, u8>(row) {
        // SAFETY: skivan har åtta byte.
        _mm_cvtepu8_epi16(unsafe { _mm_loadl_epi64(bytes.as_ptr().cast()) })
    } else if let Some(words) = same::<P, u16>(row) {
        // SAFETY: skivan har åtta tal om två byte.
        unsafe { _mm_loadu_si128(words.as_ptr().cast()) }
    } else {
        let mut words = [0u16; 8];
        for (word, pixel) in words.iter_mut().zip(row) {
            *word = pixel.to_i32() as u16;
        }
        // SAFETY: fältet har åtta tal om två byte.
        unsafe { _mm_loadu_si128(words.as_ptr().cast()) }
    }
}

/// Åtta bildpunkter ur en halva som `narrow` har packat.
#[inline]
#[target_feature(enable = "avx2")]
fn store8<P: Pixel>(row: &mut [P], packed: H) {
    let row = &mut row[..8];
    if let Some(bytes) = same_mut::<P, u8>(row) {
        // SAFETY: skivan har åtta byte.
        unsafe { _mm_storel_epi64(bytes.as_mut_ptr().cast(), packed) }
    } else if let Some(words) = same_mut::<P, u16>(row) {
        // SAFETY: skivan har åtta tal om två byte.
        unsafe { _mm_storeu_si128(words.as_mut_ptr().cast(), packed) }
    } else {
        let mut words = [0u16; 8];
        // SAFETY: fältet har åtta tal om två byte.
        unsafe { _mm_storeu_si128(words.as_mut_ptr().cast(), packed) }
        for (pixel, word) in row.iter_mut().zip(words) {
            *pixel = P::from_i32(i32::from(word));
        }
    }
}

/// Åtta bildpunkter ur den låga halvan av det `narrow` gav.
#[inline]
#[target_feature(enable = "avx2")]
pub fn store_lo<P: Pixel>(row: &mut [P], packed: W) {
    store8(row, _mm256_castsi256_si128(packed));
}

/// Åtta bildpunkter ur den höga halvan av det `narrow` gav.
#[inline]
#[target_feature(enable = "avx2")]
pub fn store_hi<P: Pixel>(row: &mut [P], packed: W) {
    store8(row, _mm256_extracti128_si256::<1>(packed));
}
