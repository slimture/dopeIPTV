//! The AVX2 instructions that the kernels use, made from two 128-bit registers
//! with SSSE3 and SSE4.1. The kernels (`*_x86.rs`) are written once, with
//! AVX2, and build.rs builds them once more against this for processors
//! that lack it. The names and the answers are the same as in `std::arch`; what
//! already exists with 128 bits is taken from there.
//!
//! That every function gives the same answer as the instruction is tested at the bottom.
#![allow(non_camel_case_types)]
pub use std::arch::x86_64::*;

/// The lower half first, as in memory.
#[derive(Clone, Copy)]
#[repr(C)]
pub struct __m256i(__m128i, __m128i);

/// Instructions that do the same thing in both halves.
macro_rules! both {
    ($($name:ident($($arg:ident),+) = $half:ident;)+) => {$(
        #[inline]
        #[target_feature(enable = "sse4.1")]
        pub fn $name($($arg: __m256i),+) -> __m256i {
            __m256i($half($($arg.0),+), $half($($arg.1),+))
        }
    )+};
}

both! {
    _mm256_abs_epi16(a) = _mm_abs_epi16;
    _mm256_add_epi16(a, b) = _mm_add_epi16;
    _mm256_add_epi32(a, b) = _mm_add_epi32;
    _mm256_add_epi8(a, b) = _mm_add_epi8;
    _mm256_adds_epi16(a, b) = _mm_adds_epi16;
    _mm256_adds_epi8(a, b) = _mm_adds_epi8;
    _mm256_adds_epu8(a, b) = _mm_adds_epu8;
    _mm256_and_si256(a, b) = _mm_and_si128;
    _mm256_andnot_si256(a, b) = _mm_andnot_si128;
    _mm256_avg_epu16(a, b) = _mm_avg_epu16;
    _mm256_avg_epu8(a, b) = _mm_avg_epu8;
    _mm256_blendv_epi8(a, b, mask) = _mm_blendv_epi8;
    _mm256_cmpeq_epi16(a, b) = _mm_cmpeq_epi16;
    _mm256_cmpgt_epi16(a, b) = _mm_cmpgt_epi16;
    _mm256_hadd_epi16(a, b) = _mm_hadd_epi16;
    _mm256_hadd_epi32(a, b) = _mm_hadd_epi32;
    _mm256_madd_epi16(a, b) = _mm_madd_epi16;
    _mm256_maddubs_epi16(a, b) = _mm_maddubs_epi16;
    _mm256_max_epi16(a, b) = _mm_max_epi16;
    _mm256_max_epi32(a, b) = _mm_max_epi32;
    _mm256_max_epu8(a, b) = _mm_max_epu8;
    _mm256_min_epi16(a, b) = _mm_min_epi16;
    _mm256_min_epi32(a, b) = _mm_min_epi32;
    _mm256_min_epu16(a, b) = _mm_min_epu16;
    _mm256_min_epu8(a, b) = _mm_min_epu8;
    _mm256_mulhrs_epi16(a, b) = _mm_mulhrs_epi16;
    _mm256_mullo_epi16(a, b) = _mm_mullo_epi16;
    _mm256_mullo_epi32(a, b) = _mm_mullo_epi32;
    _mm256_or_si256(a, b) = _mm_or_si128;
    _mm256_packs_epi16(a, b) = _mm_packs_epi16;
    _mm256_packs_epi32(a, b) = _mm_packs_epi32;
    _mm256_packus_epi16(a, b) = _mm_packus_epi16;
    _mm256_packus_epi32(a, b) = _mm_packus_epi32;
    _mm256_shuffle_epi8(a, b) = _mm_shuffle_epi8;
    _mm256_sign_epi16(a, b) = _mm_sign_epi16;
    _mm256_sub_epi16(a, b) = _mm_sub_epi16;
    _mm256_sub_epi32(a, b) = _mm_sub_epi32;
    _mm256_sub_epi8(a, b) = _mm_sub_epi8;
    _mm256_subs_epi16(a, b) = _mm_subs_epi16;
    _mm256_subs_epu16(a, b) = _mm_subs_epu16;
    _mm256_subs_epu8(a, b) = _mm_subs_epu8;
    _mm256_unpackhi_epi16(a, b) = _mm_unpackhi_epi16;
    _mm256_unpackhi_epi32(a, b) = _mm_unpackhi_epi32;
    _mm256_unpackhi_epi64(a, b) = _mm_unpackhi_epi64;
    _mm256_unpackhi_epi8(a, b) = _mm_unpackhi_epi8;
    _mm256_unpacklo_epi16(a, b) = _mm_unpacklo_epi16;
    _mm256_unpacklo_epi32(a, b) = _mm_unpacklo_epi32;
    _mm256_unpacklo_epi64(a, b) = _mm_unpacklo_epi64;
    _mm256_unpacklo_epi8(a, b) = _mm_unpacklo_epi8;
    _mm256_xor_si256(a, b) = _mm_xor_si128;
}

/// The same with a constant, which applies in each half separately.
macro_rules! both_by {
    ($($name:ident($($arg:ident),+) = $half:ident;)+) => {$(
        #[inline]
        #[target_feature(enable = "sse4.1")]
        pub fn $name<const N: i32>($($arg: __m256i),+) -> __m256i {
            __m256i($half::<N>($($arg.0),+), $half::<N>($($arg.1),+))
        }
    )+};
}

both_by! {
    _mm256_alignr_epi8(a, b) = _mm_alignr_epi8;
    _mm256_blend_epi16(a, b) = _mm_blend_epi16;
    _mm256_shuffle_epi32(a) = _mm_shuffle_epi32;
    _mm256_slli_epi32(a) = _mm_slli_epi32;
    _mm256_slli_si256(a) = _mm_slli_si128;
    _mm256_srai_epi16(a) = _mm_srai_epi16;
    _mm256_srai_epi32(a) = _mm_srai_epi32;
    _mm256_srli_epi16(a) = _mm_srli_epi16;
    _mm256_srli_epi32(a) = _mm_srli_epi32;
    _mm256_srli_si256(a) = _mm_srli_si128;
}

/// Shifts where the count is in a register.
macro_rules! both_count {
    ($($name:ident = $half:ident;)+) => {$(
        #[inline]
        #[target_feature(enable = "sse4.1")]
        pub fn $name(a: __m256i, count: __m128i) -> __m256i {
            __m256i($half(a.0, count), $half(a.1, count))
        }
    )+};
}

both_count! {
    _mm256_sll_epi16 = _mm_sll_epi16;
    _mm256_sra_epi16 = _mm_sra_epi16;
    _mm256_sra_epi32 = _mm_sra_epi32;
    _mm256_srl_epi16 = _mm_srl_epi16;
}

/// The same number in all positions.
macro_rules! splat {
    ($($name:ident($sort:ty) = $half:ident;)+) => {$(
        #[inline]
        #[target_feature(enable = "sse4.1")]
        pub fn $name(value: $sort) -> __m256i {
            __m256i($half(value), $half(value))
        }
    )+};
}

splat! {
    _mm256_set1_epi16(i16) = _mm_set1_epi16;
    _mm256_set1_epi32(i32) = _mm_set1_epi32;
    _mm256_set1_epi64x(i64) = _mm_set1_epi64x;
    _mm256_set1_epi8(i8) = _mm_set1_epi8;
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_setzero_si256() -> __m256i {
    __m256i(_mm_setzero_si128(), _mm_setzero_si128())
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_setr_epi32(a: i32, b: i32, c: i32, d: i32, e: i32, f: i32, g: i32, h: i32) -> __m256i {
    __m256i(_mm_setr_epi32(a, b, c, d), _mm_setr_epi32(e, f, g, h))
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_setr_epi64x(a: i64, b: i64, c: i64, d: i64) -> __m256i {
    __m256i(_mm_set_epi64x(b, a), _mm_set_epi64x(d, c))
}

#[inline]
#[target_feature(enable = "sse4.1")]
#[rustfmt::skip]
#[allow(clippy::too_many_arguments)]
pub fn _mm256_setr_epi8(
    a0: i8, a1: i8, a2: i8, a3: i8, a4: i8, a5: i8, a6: i8, a7: i8,
    a8: i8, a9: i8, a10: i8, a11: i8, a12: i8, a13: i8, a14: i8, a15: i8,
    b0: i8, b1: i8, b2: i8, b3: i8, b4: i8, b5: i8, b6: i8, b7: i8,
    b8: i8, b9: i8, b10: i8, b11: i8, b12: i8, b13: i8, b14: i8, b15: i8,
) -> __m256i {
    __m256i(
        _mm_setr_epi8(a0, a1, a2, a3, a4, a5, a6, a7, a8, a9, a10, a11, a12, a13, a14, a15),
        _mm_setr_epi8(b0, b1, b2, b3, b4, b5, b6, b7, b8, b9, b10, b11, b12, b13, b14, b15),
    )
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_set_m128i(high: __m128i, low: __m128i) -> __m256i {
    __m256i(low, high)
}

/// The upper half is undefined in `std::arch`; here it is zero.
#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_castsi128_si256(a: __m128i) -> __m256i {
    __m256i(a, _mm_setzero_si128())
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_zextsi128_si256(a: __m128i) -> __m256i {
    __m256i(a, _mm_setzero_si128())
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_castsi256_si128(a: __m256i) -> __m128i {
    a.0
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_broadcastsi128_si256(a: __m128i) -> __m256i {
    __m256i(a, a)
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_extracti128_si256<const N: i32>(a: __m256i) -> __m128i {
    if N & 1 == 0 { a.0 } else { a.1 }
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_inserti128_si256<const N: i32>(a: __m256i, half: __m128i) -> __m256i {
    if N & 1 == 0 { __m256i(half, a.1) } else { __m256i(a.0, half) }
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_cvtepu8_epi16(a: __m128i) -> __m256i {
    __m256i(_mm_cvtepu8_epi16(a), _mm_unpackhi_epi8(a, _mm_setzero_si128()))
}

#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_testz_si256(a: __m256i, b: __m256i) -> i32 {
    _mm_testz_si128(_mm_or_si128(_mm_and_si128(a.0, b.0), _mm_and_si128(a.1, b.1)), _mm_set1_epi8(-1))
}

/// Each four-bit field in `N` chooses a half: 0 and 1 from `a`, 2 and 3 from
/// `b`, and with bit 3 set it becomes zeros.
#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_permute2x128_si256<const N: i32>(a: __m256i, b: __m256i) -> __m256i {
    let half = |n: i32| match n & 15 {
        0 | 4 => a.0,
        1 | 5 => a.1,
        2 | 6 => b.0,
        3 | 7 => b.1,
        _ => _mm_setzero_si128(),
    };
    __m256i(half(N), half(N >> 4))
}

/// Four 64-bit numbers in the order given by `N`, two bits each.
#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_permute4x64_epi64<const N: i32>(a: __m256i) -> __m256i {
    let half = |n: i32| {
        let from = |n: i32| if n & 2 == 0 { a.0 } else { a.1 };
        let (first, second) = (from(n), from(n >> 2));
        match (n & 1, n >> 2 & 1) {
            (0, 0) => _mm_unpacklo_epi64(first, second),
            (1, 1) => _mm_unpackhi_epi64(first, second),
            (0, _) => _mm_blend_epi16::<0xF0>(first, second),
            _ => _mm_alignr_epi8::<8>(second, first),
        }
    };
    __m256i(half(N), half(N >> 4))
}

/// Eight 32-bit numbers in the order given by the three lowest bits in
/// `order`.
#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_permutevar8x32_epi32(a: __m256i, order: __m256i) -> __m256i {
    // The bytes of the numbers from one half, and ones at the top where the other half applies.
    let half = |order: __m128i| {
        let four = _mm_mullo_epi32(_mm_and_si128(order, _mm_set1_epi32(3)), _mm_set1_epi32(0x0404_0404));
        let bytes = _mm_add_epi8(four, _mm_set1_epi32(0x0302_0100));
        let upper = _mm_cmpgt_epi32(_mm_and_si128(order, _mm_set1_epi32(4)), _mm_setzero_si128());
        _mm_blendv_epi8(_mm_shuffle_epi8(a.0, bytes), _mm_shuffle_epi8(a.1, bytes), upper)
    };
    __m256i(half(order.0), half(order.1))
}

/// 32-bit numbers from `b` where the bit in `N` is set, otherwise from `a`.
#[inline]
#[target_feature(enable = "sse4.1")]
pub fn _mm256_blend_epi32<const N: i32>(a: __m256i, b: __m256i) -> __m256i {
    let mask = |n: i32| {
        let word = |k: i32| -(n >> k & 1);
        _mm_setr_epi32(word(0), word(1), word(2), word(3))
    };
    __m256i(_mm_blendv_epi8(a.0, b.0, mask(N)), _mm_blendv_epi8(a.1, b.1, mask(N >> 4)))
}

/// # Safety
/// 32 bytes must be readable from `from`.
#[inline]
#[target_feature(enable = "sse4.1")]
pub unsafe fn _mm256_loadu_si256(from: *const __m256i) -> __m256i {
    let from = from.cast::<__m128i>();
    // SAFETY: the caller's promise.
    unsafe { __m256i(_mm_loadu_si128(from), _mm_loadu_si128(from.add(1))) }
}

/// # Safety
/// 16 bytes must be readable from `high` and from `low`.
#[inline]
#[target_feature(enable = "sse4.1")]
pub unsafe fn _mm256_loadu2_m128i(high: *const __m128i, low: *const __m128i) -> __m256i {
    // SAFETY: the caller's promise.
    unsafe { __m256i(_mm_loadu_si128(low), _mm_loadu_si128(high)) }
}

/// # Safety
/// 32 bytes must be writable from `to`.
#[inline]
#[target_feature(enable = "sse4.1")]
pub unsafe fn _mm256_storeu_si256(to: *mut __m256i, a: __m256i) {
    let to = to.cast::<__m128i>();
    // SAFETY: the caller's promise.
    unsafe {
        _mm_storeu_si128(to, a.0);
        _mm_storeu_si128(to.add(1), a.1);
    }
}

#[cfg(test)]
mod tests {
    use std::arch::is_x86_feature_detected as has;
    use std::arch::x86_64 as real;

    type Bytes = [u8; 32];

    fn next(state: &mut u64) -> u64 {
        *state ^= *state << 13;
        *state ^= *state >> 7;
        *state ^= *state << 17;
        *state
    }

    /// Random bytes, with extra many of the numbers where something saturates.
    fn random(state: &mut u64) -> Bytes {
        std::array::from_fn(|_| {
            let r = next(state) >> 20;
            match r & 7 {
                0 => 0x80,
                1 => 0x7f,
                2 => 0xff,
                3 => 0,
                _ => (r >> 8) as u8,
            }
        })
    }

    #[target_feature(enable = "avx2")]
    fn real_in(a: Bytes) -> real::__m256i {
        // SAFETY: the array is 32 bytes.
        unsafe { real::_mm256_loadu_si256(a.as_ptr().cast()) }
    }

    #[target_feature(enable = "avx2")]
    fn real_out(a: real::__m256i) -> Bytes {
        let mut out = [0; 32];
        // SAFETY: the array is 32 bytes.
        unsafe { real::_mm256_storeu_si256(out.as_mut_ptr().cast(), a) };
        out
    }

    #[target_feature(enable = "sse4.1")]
    fn ours_in(a: Bytes) -> super::__m256i {
        // SAFETY: the array is 32 bytes.
        unsafe { super::_mm256_loadu_si256(a.as_ptr().cast()) }
    }

    #[target_feature(enable = "sse4.1")]
    fn ours_out(a: super::__m256i) -> Bytes {
        let mut out = [0; 32];
        // SAFETY: the array is 32 bytes.
        unsafe { super::_mm256_storeu_si256(out.as_mut_ptr().cast(), a) };
        out
    }

    /// Every instruction with the same random bytes on both paths.
    #[test]
    fn varje_funktion_ar_som_instruktionen() {
        if !has!("avx2") {
            return;
        }
        #[target_feature(enable = "avx2")]
        fn run(state: &mut u64) {
            let (a, b, c) = (random(state), random(state), random(state));
            let count = (next(state) % 18) as i32;
            macro_rules! same {
                ($($name:ident $(::<$n:literal>)? ($($arg:ident),+);)+) => {$(
                    let expected = real_out(real::$name$(::<$n>)?($(real_in($arg)),+));
                    let got = ours_out(super::$name$(::<$n>)?($(ours_in($arg)),+));
                    assert_eq!(got, expected, "{} {a:?} {b:?} {c:?}", stringify!($name $($n)?));
                )+};
            }
            same! {
                _mm256_abs_epi16(a); _mm256_add_epi16(a, b); _mm256_add_epi32(a, b); _mm256_add_epi8(a, b);
                _mm256_adds_epi16(a, b); _mm256_adds_epi8(a, b); _mm256_adds_epu8(a, b);
                _mm256_and_si256(a, b); _mm256_andnot_si256(a, b); _mm256_avg_epu16(a, b); _mm256_avg_epu8(a, b);
                _mm256_blendv_epi8(a, b, c); _mm256_cmpeq_epi16(a, b); _mm256_cmpeq_epi16(a, a); _mm256_cmpgt_epi16(a, b);
                _mm256_hadd_epi16(a, b); _mm256_hadd_epi32(a, b); _mm256_madd_epi16(a, b); _mm256_maddubs_epi16(a, b);
                _mm256_max_epi16(a, b); _mm256_max_epi32(a, b); _mm256_max_epu8(a, b); _mm256_min_epi16(a, b);
                _mm256_min_epi32(a, b); _mm256_min_epu16(a, b); _mm256_min_epu8(a, b); _mm256_mulhrs_epi16(a, b);
                _mm256_mullo_epi16(a, b); _mm256_mullo_epi32(a, b); _mm256_or_si256(a, b); _mm256_packs_epi16(a, b);
                _mm256_packs_epi32(a, b); _mm256_packus_epi16(a, b); _mm256_packus_epi32(a, b);
                _mm256_shuffle_epi8(a, b); _mm256_sign_epi16(a, b); _mm256_sub_epi16(a, b); _mm256_sub_epi32(a, b);
                _mm256_sub_epi8(a, b); _mm256_subs_epi16(a, b); _mm256_subs_epu16(a, b); _mm256_subs_epu8(a, b);
                _mm256_unpackhi_epi16(a, b); _mm256_unpackhi_epi32(a, b); _mm256_unpackhi_epi64(a, b);
                _mm256_unpackhi_epi8(a, b); _mm256_unpacklo_epi16(a, b); _mm256_unpacklo_epi32(a, b);
                _mm256_unpacklo_epi64(a, b); _mm256_unpacklo_epi8(a, b); _mm256_xor_si256(a, b);
                _mm256_alignr_epi8::<8>(a, b); _mm256_alignr_epi8::<3>(a, b); _mm256_blend_epi16::<0xAA>(a, b);
                _mm256_blend_epi16::<0x17>(a, b); _mm256_shuffle_epi32::<0x1B>(a); _mm256_slli_epi32::<16>(a);
                _mm256_slli_si256::<5>(a); _mm256_srai_epi16::<3>(a); _mm256_srai_epi32::<10>(a);
                _mm256_srli_epi16::<4>(a); _mm256_srli_epi32::<16>(a); _mm256_srli_si256::<7>(a);
                _mm256_permutevar8x32_epi32(a, b);
                _mm256_blend_epi32::<0xF0>(a, b); _mm256_blend_epi32::<0xA6>(a, b); _mm256_blend_epi32::<0x01>(a, b);
                _mm256_permute2x128_si256::<0x20>(a, b); _mm256_permute2x128_si256::<0x31>(a, b);
                _mm256_permute2x128_si256::<0x21>(a, b); _mm256_permute2x128_si256::<0x03>(a, b);
                _mm256_permute2x128_si256::<0x08>(a, b); _mm256_permute2x128_si256::<0x81>(a, b);
                _mm256_permute4x64_epi64::<0xD8>(a); _mm256_permute4x64_epi64::<0x4E>(a); _mm256_permute4x64_epi64::<0x1B>(a);
                _mm256_permute4x64_epi64::<0x00>(a); _mm256_permute4x64_epi64::<0xB1>(a); _mm256_permute4x64_epi64::<0xFF>(a);
                _mm256_permute4x64_epi64::<0x10>(a); _mm256_permute4x64_epi64::<0x93>(a);
            }
            macro_rules! by_count {
                ($($name:ident)+) => {$(
                    let expected = real_out(real::$name(real_in(a), real::_mm_cvtsi32_si128(count)));
                    assert_eq!(ours_out(super::$name(ours_in(a), real::_mm_cvtsi32_si128(count))), expected, stringify!($name));
                )+};
            }
            by_count! { _mm256_sll_epi16 _mm256_sra_epi16 _mm256_sra_epi32 _mm256_srl_epi16 }

            // What takes or gives a half or a number.
            let half = real::_mm256_castsi256_si128(real_in(b));
            let value = next(state);
            macro_rules! equal {
                ($($name:ident $(::<$n:literal>)? ($($arg:expr),*);)+) => {$(
                    let expected = real_out(real::$name$(::<$n>)?($($arg),*));
                    assert_eq!(ours_out(super::$name$(::<$n>)?($($arg),*)), expected, stringify!($name));
                )+};
            }
            let e = |i: usize| a[i] as i8;
            let w = |i: usize| i32::from_le_bytes([a[4 * i], a[4 * i + 1], a[4 * i + 2], a[4 * i + 3]]);
            equal! {
                _mm256_setzero_si256();
                _mm256_set1_epi16(value as i16); _mm256_set1_epi32(value as i32);
                _mm256_set1_epi64x(value as i64); _mm256_set1_epi8(value as i8);
                _mm256_setr_epi32(w(0), w(1), w(2), w(3), w(4), w(5), w(6), w(7));
                _mm256_setr_epi64x(value as i64, 2, -3, i64::from(w(0)));
                _mm256_setr_epi8(
                    e(0), e(1), e(2), e(3), e(4), e(5), e(6), e(7), e(8), e(9), e(10), e(11), e(12), e(13), e(14), e(15),
                    e(16), e(17), e(18), e(19), e(20), e(21), e(22), e(23), e(24), e(25), e(26), e(27), e(28), e(29), e(30), e(31)
                );
                _mm256_set_m128i(half, real::_mm_setzero_si128()); _mm256_zextsi128_si256(half);
                _mm256_broadcastsi128_si256(half); _mm256_cvtepu8_epi16(half);
            }
            let wide = |half| real_out(real::_mm256_zextsi128_si256(half));
            assert_eq!(wide(super::_mm256_castsi256_si128(ours_in(a))), wide(real::_mm256_castsi256_si128(real_in(a))));
            assert_eq!(wide(super::_mm256_castsi256_si128(super::_mm256_castsi128_si256(half))), wide(half));
            assert_eq!(wide(super::_mm256_extracti128_si256::<0>(ours_in(a))), wide(real::_mm256_extracti128_si256::<0>(real_in(a))));
            assert_eq!(wide(super::_mm256_extracti128_si256::<1>(ours_in(a))), wide(real::_mm256_extracti128_si256::<1>(real_in(a))));
            assert_eq!(ours_out(super::_mm256_inserti128_si256::<0>(ours_in(a), half)), real_out(real::_mm256_inserti128_si256::<0>(real_in(a), half)));
            assert_eq!(ours_out(super::_mm256_inserti128_si256::<1>(ours_in(a), half)), real_out(real::_mm256_inserti128_si256::<1>(real_in(a), half)));
            // Few bits set, so that both answers occur.
            let mut few = [0; 32];
            few[(value % 32) as usize] = 1 << (value >> 8 & 7);
            assert_eq!(super::_mm256_testz_si256(ours_in(a), ours_in(few)), real::_mm256_testz_si256(real_in(a), real_in(few)));
            // SAFETY: the arrays are 32 bytes.
            unsafe {
                let (low, high) = (a.as_ptr().cast(), b.as_ptr().cast());
                assert_eq!(ours_out(super::_mm256_loadu2_m128i(high, low)), real_out(real::_mm256_loadu2_m128i(high, low)));
            }
        }
        let mut state = 0x9e37_79b9_7f4a_7c15;
        for _ in 0..2000 {
            // SAFETY: AVX2 is available, and then SSE4.1 is too.
            unsafe { run(&mut state) };
        }
    }
}
