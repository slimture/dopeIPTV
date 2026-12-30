//! The registers for itx_simd.rs with AVX2. Everything that reads or writes memory
//! goes through slices, so that a wrong length causes a panic.
//!
//! The arithmetic with 16 bits: Round2( v * c, 12 ) is ( v * 8c + 2^14 ) >> 15,
//! that is, PMULHRSW with 8c, as long as 8c fits in 16 signed bits. All
//! constants are below 4096, so it does. And Round2( v, n ) is PMULHRSW
//! with 2^(15 - n) for n > 0.
use super::super::super::plane::{Pixel, same_mut};
use super::super::{Clip, Num, SINPI_1_9, SINPI_2_9, SINPI_3_9, SINPI_4_9};
use super::{Narrow, Put, Reg, identity_narrow, identity_shifted};
use std::arch::x86_64::*;

/// Eight 16-bit numbers.
#[derive(Clone, Copy)]
pub struct Eight(__m128i);

/// Sixteen 16-bit numbers. Rows 0 to 7 are in the low half and 8
/// to 15 in the high one.
#[derive(Clone, Copy)]
pub struct Sixteen(__m256i);

/// Eight 32-bit numbers.
#[derive(Clone, Copy)]
pub struct Long(__m256i);

/// Two constants the way PMADDWD wants them: a for the first number in every
/// pair and b for the second.
#[inline(always)]
const fn pair(a: i32, b: i32) -> i32 {
    (a & 0xffff) | (b << 16)
}

/// Columns of eight numbers transposed to rows, in each half separately if the registers
/// have two.
macro_rules! turn {
    ($t:expr, $lo16:ident, $hi16:ident, $lo32:ident, $hi32:ident, $lo64:ident, $hi64:ident) => {{
        let t = $t;
        let (a0, a1) = ($lo16(t[0], t[1]), $hi16(t[0], t[1]));
        let (a2, a3) = ($lo16(t[2], t[3]), $hi16(t[2], t[3]));
        let (a4, a5) = ($lo16(t[4], t[5]), $hi16(t[4], t[5]));
        let (a6, a7) = ($lo16(t[6], t[7]), $hi16(t[6], t[7]));
        let (b0, b1) = ($lo32(a0, a2), $hi32(a0, a2));
        let (b2, b3) = ($lo32(a1, a3), $hi32(a1, a3));
        let (b4, b5) = ($lo32(a4, a6), $hi32(a4, a6));
        let (b6, b7) = ($lo32(a5, a7), $hi32(a5, a7));
        [
            $lo64(b0, b4),
            $hi64(b0, b4),
            $lo64(b1, b5),
            $hi64(b1, b5),
            $lo64(b2, b6),
            $hi64(b2, b6),
            $lo64(b3, b7),
            $hi64(b3, b7),
        ]
    }};
}

/// Four numbers at position `at`, which are zeroed. Zero outside the slice.
#[inline]
#[target_feature(enable = "avx2")]
fn take4(from: &mut [i32], at: usize) -> __m128i {
    match from.get_mut(at..at + 4) {
        // SAFETY: the slice has four numbers, that is, sixteen bytes.
        Some(part) => unsafe {
            let v = _mm_loadu_si128(part.as_ptr().cast());
            _mm_storeu_si128(part.as_mut_ptr().cast(), _mm_setzero_si128());
            v
        },
        None => _mm_setzero_si128(),
    }
}

/// Eight numbers at position `at`, which are zeroed. Zero outside the slice.
#[inline]
#[target_feature(enable = "avx2")]
fn take8(from: &mut [i32], at: usize) -> __m256i {
    match from.get_mut(at..at + 8) {
        // SAFETY: the slice has eight numbers, that is, 32 bytes.
        Some(part) => unsafe {
            let v = _mm256_loadu_si256(part.as_ptr().cast());
            _mm256_storeu_si256(part.as_mut_ptr().cast(), _mm256_setzero_si256());
            v
        },
        None => _mm256_setzero_si256(),
    }
}

/// Adds eight numbers to the pixels with saturation: four or eight bytes.
#[inline]
#[target_feature(enable = "avx2")]
fn add_eight(v: __m128i, row: &mut [u8]) {
    let sum = |p| {
        let sum = _mm_adds_epi16(_mm_cvtepu8_epi16(p), v);
        _mm_packus_epi16(sum, sum)
    };
    if let Ok(row) = <&mut [u8; 4]>::try_from(&mut *row) {
        let out = sum(_mm_cvtsi32_si128(i32::from_le_bytes(*row)));
        *row = _mm_cvtsi128_si32(out).to_le_bytes();
    } else if let Ok(row) = <&mut [u8; 8]>::try_from(row) {
        let out = sum(_mm_cvtsi64_si128(i64::from_le_bytes(*row)));
        *row = _mm_cvtsi128_si64(out).to_le_bytes();
    }
}

/// Adds eight numbers to four or eight 16-bit pixels and clips.
#[inline]
#[target_feature(enable = "avx2")]
fn add_eight_wide(v: __m128i, row: &mut [u16], max: i32) {
    let sum = |p| _mm_min_epi16(_mm_max_epi16(_mm_adds_epi16(p, v), _mm_setzero_si128()), _mm_set1_epi16(max as i16));
    if let Some(row) = row.first_chunk_mut::<8>() {
        // SAFETY: the array has eight numbers.
        unsafe { _mm_storeu_si128(row.as_mut_ptr().cast(), sum(_mm_loadu_si128(row.as_ptr().cast()))) };
    } else if let Some(row) = row.first_chunk_mut::<4>() {
        // SAFETY: the array has four numbers, and only they are touched.
        unsafe { _mm_storel_epi64(row.as_mut_ptr().cast(), sum(_mm_loadl_epi64(row.as_ptr().cast()))) };
    }
}

/// `Num` for 16 bits. Everything is clipped to 16 bits when it is stored, and that is
/// also the limit `r` for both rows and columns with an 8-bit picture.
macro_rules! num16 {
    ($name:ident, $zero:expr, $set16:ident, $set32:ident, $lo:ident, $hi:ident, $madd:ident, $add32:ident, $sra32:ident, $sra16:ident,
     $packs:ident, $mulhrs:ident, $adds:ident, $subs:ident, $avg:ident, $xor:ident) => {
        impl $name {
            /// Round2( a * k.0 + b * k.1 + c * k.2 + d * k.3, 12 ) with saturation.
            #[inline(always)]
            fn four(t: [Self; 4], k: [i32; 4]) -> Self {
                // SAFETY: AVX2 is available, see `Reg`.
                unsafe {
                    let (first, second) = ($set32(pair(k[0], k[1])), $set32(pair(k[2], k[3])));
                    let half = $set32(1 << 11);
                    let one = |ab, cd| $sra32::<12>($add32($add32($madd(ab, first), $madd(cd, second)), half));
                    $name($packs(
                        one($lo(t[0].0, t[1].0), $lo(t[2].0, t[3].0)),
                        one($hi(t[0].0, t[1].0), $hi(t[2].0, t[3].0)),
                    ))
                }
            }
        }

        impl Narrow for $name {
            #[inline(always)]
            fn scaled(self, k: i32) -> Self {
                debug_assert!(i16::try_from(k).is_ok());
                // SAFETY: AVX2 is available, see `Reg`.
                unsafe { $name($mulhrs(self.0, $set16(k as i16))) }
            }

            #[inline(always)]
            fn middle(self, other: Self) -> Self {
                // SAFETY: AVX2 is available, see `Reg`.
                unsafe {
                    // PAVGW computes unsigned: both are moved up by 2^15.
                    let up = $set16(i16::MIN);
                    $name($xor($avg($xor(self.0, up), $xor(other.0, up)), up))
                }
            }

            #[inline(always)]
            fn halved(self) -> Self {
                // SAFETY: AVX2 is available, see `Reg`.
                unsafe { $name($sra16::<1>(self.0)) }
            }
        }

        impl Num for $name {
            const ZERO: Self = $name($zero);

            #[inline(always)]
            fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self) {
                // SAFETY: AVX2 is available, see `Reg`.
                unsafe {
                    let (lo, hi) = ($lo(a.0, b.0), $hi(a.0, b.0));
                    let half = $set32(1 << 11);
                    let part = |k| {
                        let one = |v| $sra32::<12>($add32($madd(v, k), half));
                        $name($packs(one(lo), one(hi)))
                    };
                    (part($set32(pair(cos, -sin))), part($set32(pair(sin, cos))))
                }
            }

            #[inline(always)]
            fn rot0(a: Self, cos: i32, sin: i32) -> (Self, Self) {
                (a.scaled(cos * 8), a.scaled(sin * 8))
            }

            #[inline(always)]
            fn had(a: Self, b: Self, _: Clip) -> (Self, Self) {
                // SAFETY: AVX2 is available, see `Reg`.
                unsafe { ($name($adds(a.0, b.0)), $name($subs(a.0, b.0))) }
            }

            #[inline(always)]
            fn negate(self) -> Self {
                Self::had(Self::ZERO, self, Clip::signed(16)).1
            }

            // The steps in 7.13.2.6 expanded into one sum for each answer.
            #[inline(always)]
            fn adst4(t: [Self; 4]) -> [Self; 4] {
                [
                    Self::four(t, [SINPI_1_9, SINPI_3_9, SINPI_4_9, SINPI_2_9]),
                    Self::four(t, [SINPI_2_9, SINPI_3_9, -SINPI_1_9, -SINPI_4_9]),
                    Self::four(t, [SINPI_3_9, 0, -SINPI_3_9, SINPI_3_9]),
                    Self::four(t, [SINPI_4_9, -SINPI_3_9, SINPI_2_9, -SINPI_1_9]),
                ]
            }

            #[inline(always)]
            fn identity<const N: usize>(self) -> Self {
                identity_narrow::<Self, N>(self)
            }
        }
    };
}

num16!(
    Eight,
    // SAFETY: all bit patterns are valid.
    unsafe { std::mem::transmute::<[i16; 8], __m128i>([0; 8]) },
    _mm_set1_epi16,
    _mm_set1_epi32,
    _mm_unpacklo_epi16,
    _mm_unpackhi_epi16,
    _mm_madd_epi16,
    _mm_add_epi32,
    _mm_srai_epi32,
    _mm_srai_epi16,
    _mm_packs_epi32,
    _mm_mulhrs_epi16,
    _mm_adds_epi16,
    _mm_subs_epi16,
    _mm_avg_epu16,
    _mm_xor_si128
);
num16!(
    Sixteen,
    // SAFETY: all bit patterns are valid.
    unsafe { std::mem::transmute::<[i16; 16], __m256i>([0; 16]) },
    _mm256_set1_epi16,
    _mm256_set1_epi32,
    _mm256_unpacklo_epi16,
    _mm256_unpackhi_epi16,
    _mm256_madd_epi16,
    _mm256_add_epi32,
    _mm256_srai_epi32,
    _mm256_srai_epi16,
    _mm256_packs_epi32,
    _mm256_mulhrs_epi16,
    _mm256_adds_epi16,
    _mm256_subs_epi16,
    _mm256_avg_epu16,
    _mm256_xor_si256
);

impl Put<i16> for Eight {
    #[inline(always)]
    fn put_rows(t: &[Self; 8], res: &mut [i16], stride: usize) {
        // SAFETY: AVX2 is available, see `Reg`. Every write goes to a slice of
        // eight numbers.
        unsafe {
            let rows = turn!(
                t.map(|v| v.0),
                _mm_unpacklo_epi16,
                _mm_unpackhi_epi16,
                _mm_unpacklo_epi32,
                _mm_unpackhi_epi32,
                _mm_unpacklo_epi64,
                _mm_unpackhi_epi64
            );
            for (i, row) in rows.into_iter().enumerate() {
                _mm_storeu_si128(res[i * stride..][..8].as_mut_ptr().cast(), row);
            }
        }
    }
}

impl Reg for Eight {
    type Elem = i16;
    const NOTHING: i16 = 0;
    const LANES: usize = 8;

    #[inline(always)]
    fn take_rows(coefs: &mut [i32], tw: usize, at: usize) -> ([Self; 8], bool) {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe {
            let mut any = _mm_setzero_si128();
            let mut rows = [_mm_setzero_si128(); 8];
            for (i, row) in rows.iter_mut().enumerate() {
                // The packing clips to 16 bits, as 7.12.3 does.
                *row = if tw == 4 {
                    _mm_packs_epi32(take4(coefs, i * tw + at), _mm_setzero_si128())
                } else {
                    let v = take8(coefs, i * tw + at);
                    _mm_packs_epi32(_mm256_castsi256_si128(v), _mm256_extracti128_si256::<1>(v))
                };
                any = _mm_or_si128(any, *row);
            }
            let t = turn!(
                rows,
                _mm_unpacklo_epi16,
                _mm_unpackhi_epi16,
                _mm_unpacklo_epi32,
                _mm_unpackhi_epi32,
                _mm_unpacklo_epi64,
                _mm_unpackhi_epi64
            );
            (t.map(Eight), _mm_testz_si128(any, any) == 0)
        }
    }

    #[inline(always)]
    fn load(from: &[i16]) -> Self {
        // SAFETY: AVX2 is available, see `Reg`, and the slice has eight numbers.
        unsafe { Eight(_mm_loadu_si128(from[..8].as_ptr().cast())) }
    }

    #[inline(always)]
    fn clipped(self, _: Clip) -> Self {
        self
    }

    #[inline(always)]
    fn rect(self) -> Self {
        self.scaled(2896 * 8)
    }

    #[inline(always)]
    fn rounded(self, n: u32) -> Self {
        if n == 0 { self } else { self.scaled(1 << (15 - n)) }
    }

    #[inline(always)]
    fn identity_rounded<const N: usize>(self, n: u32) -> Self {
        identity_shifted::<Self, N>(self, n)
    }

    #[inline(always)]
    fn add_to<P: Pixel>(self, row: &mut [P], max: i32) {
        if let Some(row) = same_mut::<P, u8>(row) {
            // SAFETY: AVX2 is available, see `Reg`.
            unsafe { add_eight(self.0, row) }
        } else if let Some(row) = same_mut::<P, u16>(row) {
            // SAFETY: as above.
            unsafe { add_eight_wide(self.0, row, max) }
        }
    }
}

impl Put<i16> for Sixteen {
    #[inline(always)]
    fn put_rows(t: &[Self; 8], res: &mut [i16], stride: usize) {
        // SAFETY: AVX2 is available, see `Reg`. Every write goes to a slice of
        // eight numbers.
        unsafe {
            let rows = turn!(
                t.map(|v| v.0),
                _mm256_unpacklo_epi16,
                _mm256_unpackhi_epi16,
                _mm256_unpacklo_epi32,
                _mm256_unpackhi_epi32,
                _mm256_unpacklo_epi64,
                _mm256_unpackhi_epi64
            );
            for (i, row) in rows.into_iter().enumerate() {
                _mm_storeu_si128(res[i * stride..][..8].as_mut_ptr().cast(), _mm256_castsi256_si128(row));
                _mm_storeu_si128(res[(i + 8) * stride..][..8].as_mut_ptr().cast(), _mm256_extracti128_si256::<1>(row));
            }
        }
    }
}

impl Reg for Sixteen {
    type Elem = i16;
    const NOTHING: i16 = 0;
    const LANES: usize = 16;

    #[inline(always)]
    fn take_rows(coefs: &mut [i32], tw: usize, at: usize) -> ([Self; 8], bool) {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe {
            let mut any = _mm256_setzero_si256();
            let mut rows = [_mm256_setzero_si256(); 8];
            for (i, row) in rows.iter_mut().enumerate() {
                *row = if tw == 4 {
                    let both = _mm256_set_m128i(take4(coefs, (i + 8) * tw + at), take4(coefs, i * tw + at));
                    _mm256_packs_epi32(both, _mm256_setzero_si256())
                } else {
                    let (upper, lower) = (take8(coefs, i * tw + at), take8(coefs, (i + 8) * tw + at));
                    // The packing takes half registers: 0 2 1 3 puts them right.
                    _mm256_permute4x64_epi64::<0b11_01_10_00>(_mm256_packs_epi32(upper, lower))
                };
                any = _mm256_or_si256(any, *row);
            }
            let t = turn!(
                rows,
                _mm256_unpacklo_epi16,
                _mm256_unpackhi_epi16,
                _mm256_unpacklo_epi32,
                _mm256_unpackhi_epi32,
                _mm256_unpacklo_epi64,
                _mm256_unpackhi_epi64
            );
            (t.map(Sixteen), _mm256_testz_si256(any, any) == 0)
        }
    }

    #[inline(always)]
    fn load(from: &[i16]) -> Self {
        // SAFETY: AVX2 is available, see `Reg`, and the slice has sixteen numbers.
        unsafe { Sixteen(_mm256_loadu_si256(from[..16].as_ptr().cast())) }
    }

    #[inline(always)]
    fn clipped(self, _: Clip) -> Self {
        self
    }

    #[inline(always)]
    fn rect(self) -> Self {
        self.scaled(2896 * 8)
    }

    #[inline(always)]
    fn rounded(self, n: u32) -> Self {
        if n == 0 { self } else { self.scaled(1 << (15 - n)) }
    }

    #[inline(always)]
    fn identity_rounded<const N: usize>(self, n: u32) -> Self {
        identity_shifted::<Self, N>(self, n)
    }

    #[inline(always)]
    fn add_to<P: Pixel>(self, row: &mut [P], max: i32) {
        if let Some(row) = same_mut::<P, u8>(row) {
            let row = &mut row[..16];
            // SAFETY: AVX2 is available, see `Reg`, and the slice has sixteen bytes.
            unsafe {
                let p = _mm256_cvtepu8_epi16(_mm_loadu_si128(row.as_ptr().cast()));
                let sum = _mm256_adds_epi16(p, self.0);
                let out = _mm_packus_epi16(_mm256_castsi256_si128(sum), _mm256_extracti128_si256::<1>(sum));
                _mm_storeu_si128(row.as_mut_ptr().cast(), out);
            }
        } else if let Some(row) = same_mut::<P, u16>(row) {
            let row = &mut row[..16];
            // SAFETY: as above, and the slice has sixteen numbers.
            unsafe {
                let sum = _mm256_adds_epi16(_mm256_loadu_si256(row.as_ptr().cast()), self.0);
                let out = _mm256_min_epi16(_mm256_max_epi16(sum, _mm256_setzero_si256()), _mm256_set1_epi16(max as i16));
                _mm256_storeu_si256(row.as_mut_ptr().cast(), out);
            }
        }
    }
}

/// Eight rows of eight 32-bit numbers, transposed.
#[inline]
#[target_feature(enable = "avx2")]
fn turn_long(t: [__m256i; 8]) -> [__m256i; 8] {
    let (a0, a1) = (_mm256_unpacklo_epi32(t[0], t[1]), _mm256_unpackhi_epi32(t[0], t[1]));
    let (a2, a3) = (_mm256_unpacklo_epi32(t[2], t[3]), _mm256_unpackhi_epi32(t[2], t[3]));
    let (a4, a5) = (_mm256_unpacklo_epi32(t[4], t[5]), _mm256_unpackhi_epi32(t[4], t[5]));
    let (a6, a7) = (_mm256_unpacklo_epi32(t[6], t[7]), _mm256_unpackhi_epi32(t[6], t[7]));
    let (b0, b1) = (_mm256_unpacklo_epi64(a0, a2), _mm256_unpackhi_epi64(a0, a2));
    let (b2, b3) = (_mm256_unpacklo_epi64(a1, a3), _mm256_unpackhi_epi64(a1, a3));
    let (b4, b5) = (_mm256_unpacklo_epi64(a4, a6), _mm256_unpackhi_epi64(a4, a6));
    let (b6, b7) = (_mm256_unpacklo_epi64(a5, a7), _mm256_unpackhi_epi64(a5, a7));
    [
        _mm256_permute2x128_si256::<0x20>(b0, b4),
        _mm256_permute2x128_si256::<0x20>(b1, b5),
        _mm256_permute2x128_si256::<0x20>(b2, b6),
        _mm256_permute2x128_si256::<0x20>(b3, b7),
        _mm256_permute2x128_si256::<0x31>(b0, b4),
        _mm256_permute2x128_si256::<0x31>(b1, b5),
        _mm256_permute2x128_si256::<0x31>(b2, b6),
        _mm256_permute2x128_si256::<0x31>(b3, b7),
    ]
}

impl Long {
    #[inline(always)]
    fn plus(self, other: Self) -> Self {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe { Long(_mm256_add_epi32(self.0, other.0)) }
    }

    #[inline(always)]
    fn minus(self, other: Self) -> Self {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe { Long(_mm256_sub_epi32(self.0, other.0)) }
    }

    #[inline(always)]
    fn times(self, k: i32) -> Self {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe { Long(_mm256_mullo_epi32(self.0, _mm256_set1_epi32(k))) }
    }
}

/// Like `V`: modulo 2^32, and clipped only where the standard clips.
impl Num for Long {
    // SAFETY: all bit patterns are valid.
    const ZERO: Self = Long(unsafe { std::mem::transmute::<[i32; 8], __m256i>([0; 8]) });

    #[inline(always)]
    fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self) {
        (a.times(cos).minus(b.times(sin)).rounded(12), a.times(sin).plus(b.times(cos)).rounded(12))
    }

    #[inline(always)]
    fn rot0(a: Self, cos: i32, sin: i32) -> (Self, Self) {
        (a.times(cos).rounded(12), a.times(sin).rounded(12))
    }

    #[inline(always)]
    fn had(a: Self, b: Self, r: Clip) -> (Self, Self) {
        (a.plus(b).clipped(r), a.minus(b).clipped(r))
    }

    #[inline(always)]
    fn negate(self) -> Self {
        Self::ZERO.minus(self)
    }

    #[inline(always)]
    fn adst4(t: [Self; 4]) -> [Self; 4] {
        let sum = |k: [i32; 4]| {
            let x = t[0].times(k[0]).plus(t[1].times(k[1])).plus(t[2].times(k[2]).plus(t[3].times(k[3])));
            // The sum may fill all 32 bits: the half is added afterwards.
            // SAFETY: AVX2 is available, see `Reg`.
            unsafe {
                let half = _mm256_and_si256(_mm256_srli_epi32::<11>(x.0), _mm256_set1_epi32(1));
                Long(_mm256_add_epi32(_mm256_srai_epi32::<12>(x.0), half))
            }
        };
        let middle = t[0].minus(t[2]).plus(t[3]);
        // SAFETY: AVX2 is available, see `Reg`.
        let third = unsafe {
            let x = middle.times(SINPI_3_9);
            let half = _mm256_and_si256(_mm256_srli_epi32::<11>(x.0), _mm256_set1_epi32(1));
            Long(_mm256_add_epi32(_mm256_srai_epi32::<12>(x.0), half))
        };
        [
            sum([SINPI_1_9, SINPI_3_9, SINPI_4_9, SINPI_2_9]),
            sum([SINPI_2_9, SINPI_3_9, -SINPI_1_9, -SINPI_4_9]),
            third,
            sum([SINPI_4_9, -SINPI_3_9, SINPI_2_9, -SINPI_1_9]),
        ]
    }

    #[inline(always)]
    fn identity<const N: usize>(self) -> Self {
        match N {
            4 => self.plus(self.times(1697).rounded(12)),
            8 => self.plus(self),
            16 => self.plus(self).plus(self.times(3394).rounded(12)),
            _ => self.times(4),
        }
    }
}

impl Put<i32> for Long {
    #[inline(always)]
    fn put_rows(t: &[Self; 8], res: &mut [i32], stride: usize) {
        // SAFETY: AVX2 is available, see `Reg`. Every write goes to a slice of
        // eight numbers.
        unsafe {
            for (i, row) in turn_long(t.map(|v| v.0)).into_iter().enumerate() {
                _mm256_storeu_si256(res[i * stride..][..8].as_mut_ptr().cast(), row);
            }
        }
    }
}

impl Put<i16> for Long {
    #[inline(always)]
    fn put_rows(t: &[Self; 8], res: &mut [i16], stride: usize) {
        // SAFETY: AVX2 is available, see `Reg`. Every write goes to a slice of
        // eight numbers.
        unsafe {
            for (i, v) in turn_long(t.map(|v| v.0)).into_iter().enumerate() {
                let row = _mm_packs_epi32(_mm256_castsi256_si128(v), _mm256_extracti128_si256::<1>(v));
                _mm_storeu_si128(res[i * stride..][..8].as_mut_ptr().cast(), row);
            }
        }
    }
}

impl Reg for Long {
    type Elem = i32;
    const NOTHING: i32 = 0;
    const LANES: usize = 8;

    #[inline(always)]
    fn take_rows(coefs: &mut [i32], tw: usize, at: usize) -> ([Self; 8], bool) {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe {
            let mut any = _mm256_setzero_si256();
            let mut rows = [_mm256_setzero_si256(); 8];
            for (i, row) in rows.iter_mut().enumerate() {
                *row = if tw == 4 {
                    _mm256_zextsi128_si256(take4(coefs, i * tw + at))
                } else {
                    take8(coefs, i * tw + at)
                };
                any = _mm256_or_si256(any, *row);
            }
            (turn_long(rows).map(Long), _mm256_testz_si256(any, any) == 0)
        }
    }

    #[inline(always)]
    fn load(from: &[i32]) -> Self {
        // SAFETY: AVX2 is available, see `Reg`, and the slice has eight numbers.
        unsafe { Long(_mm256_loadu_si256(from[..8].as_ptr().cast())) }
    }

    #[inline(always)]
    fn clipped(self, r: Clip) -> Self {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe { Long(_mm256_min_epi32(_mm256_max_epi32(self.0, _mm256_set1_epi32(r.lo)), _mm256_set1_epi32(r.hi))) }
    }

    #[inline(always)]
    fn rect(self) -> Self {
        self.times(2896).rounded(12)
    }

    #[inline(always)]
    fn rounded(self, n: u32) -> Self {
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe {
            let sum = _mm256_add_epi32(self.0, _mm256_set1_epi32((1 << n) >> 1));
            Long(_mm256_sra_epi32(sum, _mm_cvtsi32_si128(n as i32)))
        }
    }

    #[inline(always)]
    fn identity_rounded<const N: usize>(self, n: u32) -> Self {
        self.identity::<N>().rounded(n)
    }

    #[inline(always)]
    fn add_to<P: Pixel>(self, row: &mut [P], max: i32) {
        let Some(row) = same_mut::<P, u16>(row) else { return };
        // SAFETY: AVX2 is available, see `Reg`.
        unsafe {
            // The answers of the columns are clipped to at most 18 bits and shifted
            // four steps, so the packing to 16 bits changes nothing that would not
            // have been clipped anyway, and the sum may saturate.
            let v = _mm_packs_epi32(_mm256_castsi256_si128(self.0), _mm256_extracti128_si256::<1>(self.0));
            add_eight_wide(v, row, max);
        }
    }
}
