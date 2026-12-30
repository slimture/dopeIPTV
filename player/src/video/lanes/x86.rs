//! SSE4.1 and AVX2. In AVX2 most instructions compute in two halves of eight values separately.
//! `couple` and `close` split and pack the same way, so the order comes back by itself.
use super::{Bytes, Lanes, Reals, Work};
use std::arch::asm;
use std::arch::x86_64::*;

/// # Safety
/// The processor must have SSSE3 and SSE4.1.
#[target_feature(enable = "ssse3,sse4.1")]
pub unsafe fn run_sse41<W: Work>(work: W) -> W::Out {
    // SAFETY: guaranteed by the caller.
    unsafe { work.run::<Sse<false>, Sse<false>>() }
}

/// # Safety
/// The processor must have AVX2, BMI1, BMI2 and LZCNT.
#[target_feature(enable = "avx2,bmi1,bmi2,lzcnt")]
pub unsafe fn run_avx2<W: Work>(work: W) -> W::Out {
    // SAFETY: guaranteed by the caller. SSE4.1 comes with AVX2.
    unsafe { work.run::<Avx, Sse<true>>() }
}

/// Like `run_sse41`, but never inlined into the caller.
///
/// # Safety
/// The processor must have SSSE3 and SSE4.1.
#[inline(never)]
#[target_feature(enable = "ssse3,sse4.1")]
unsafe fn enter_sse41<W: Work>(work: W) -> W::Out {
    // SAFETY: guaranteed by the caller.
    unsafe { work.run::<Sse<false>, Sse<false>>() }
}

/// Like `run_avx2`, but never inlined into the caller.
///
/// # Safety
/// The processor must have AVX2, BMI1, BMI2 and LZCNT.
#[inline(never)]
#[target_feature(enable = "avx2,bmi1,bmi2,lzcnt")]
unsafe fn enter_avx2<W: Work>(work: W) -> W::Out {
    // SAFETY: as in `run_avx2`.
    unsafe { work.run::<Avx, Sse<true>>() }
}

/// `VEX` is true within AVX2, where the instructions are written in a different way.
#[derive(Clone, Copy)]
pub struct Sse<const VEX: bool>(__m128i);
#[derive(Clone, Copy)]
pub struct Avx(__m256i);

// SAFETY in the whole file: `Lanes` is only called from within `Work::run`, that is through
// the functions above, where the processor has the instructions. The caller answers for the
// pointers.
macro_rules! both {
    ([$($head:tt)*] $me:ty, $vec:ty, $n:literal, $load:ident, $store:ident, $zero:ident, $set16:ident, $set32:ident,
     $add16:ident, $sub16:ident, $adds:ident, $subs:ident, $avg:ident, $mullo:ident, $mulhrs:ident, $min:ident, $max:ident, $gt:ident, $eq:ident,
     $and:ident, $or:ident, $andnot:ident, $srai:ident, $lowsh:ident, $highsh:ident,
     $add32:ident, $sub32:ident, $sra:ident, $srl16:ident, $shufb:ident, $unlo8:ident, $unhi8:ident, $unlo16:ident, $unhi16:ident,
     $unlo32:ident, $unhi32:ident, $unlo64:ident, $unhi64:ident, $madd:ident, $maddubs:ident, $reals:ty,
     { $($own:tt)* }) => {
        $($head)* Lanes for $me {
            const N: usize = $n;
            type Long = [$vec; 2];
            type Couple = [$vec; 2];
            type Factors = $vec;
            type Reals = $reals;
            type Bytes = __m128i;
            const WEAVES: bool = true;

            #[inline(always)]
            unsafe fn read(from: *const i16) -> Self {
                // SAFETY: guaranteed by the caller.
                Self(unsafe { $load(from.cast()) })
            }
            #[inline(always)]
            unsafe fn write(self, to: *mut i16) {
                // SAFETY: guaranteed by the caller.
                unsafe { $store(to.cast(), self.0) }
            }
            #[inline(always)]
            fn all(value: i16) -> Self {
                Self(unsafe { $set16(value) })
            }
            #[inline(always)]
            fn plus(self, o: Self) -> Self {
                Self(unsafe { $add16(self.0, o.0) })
            }
            #[inline(always)]
            fn minus(self, o: Self) -> Self {
                Self(unsafe { $sub16(self.0, o.0) })
            }
            #[inline(always)]
            fn plus_full(self, o: Self) -> Self {
                Self(unsafe { $adds(self.0, o.0) })
            }
            #[inline(always)]
            fn minus_full(self, o: Self) -> Self {
                Self(unsafe { $subs(self.0, o.0) })
            }
            #[inline(always)]
            fn mean(self, o: Self) -> Self {
                Self(unsafe { $avg(self.0, o.0) })
            }
            #[inline(always)]
            fn times(self, o: Self) -> Self {
                Self(unsafe { $mullo(self.0, o.0) })
            }
            #[inline(always)]
            fn scale(self, o: Self) -> Self {
                Self(unsafe { $mulhrs(self.0, o.0) })
            }
            #[inline(always)]
            fn round5(self) -> Self {
                // (v * 1024 + 2^14) >> 15
                self.scale(Self::all(1 << 10))
            }
            #[inline(always)]
            fn least(self, o: Self) -> Self {
                Self(unsafe { $min(self.0, o.0) })
            }
            #[inline(always)]
            fn most(self, o: Self) -> Self {
                Self(unsafe { $max(self.0, o.0) })
            }
            #[inline(always)]
            fn above(self, o: Self) -> Self {
                Self(unsafe { $gt(self.0, o.0) })
            }
            #[inline(always)]
            fn same(self, o: Self) -> Self {
                Self(unsafe { $eq(self.0, o.0) })
            }
            #[inline(always)]
            fn and(self, o: Self) -> Self {
                Self(unsafe { $and(self.0, o.0) })
            }
            #[inline(always)]
            fn or(self, o: Self) -> Self {
                Self(unsafe { $or(self.0, o.0) })
            }
            #[inline(always)]
            fn without(self, mask: Self) -> Self {
                Self(unsafe { $andnot(mask.0, self.0) })
            }
            #[inline(always)]
            fn down<const B: i32>(self) -> Self {
                Self(unsafe { $srai::<B>(self.0) })
            }
            #[inline(always)]
            fn fall(self, count: u32) -> Self {
                Self(unsafe { $srl16(self.0, _mm_cvtsi32_si128(count as i32)) })
            }
            // Each value becomes the position of its two bytes in the table.
            #[inline(always)]
            fn pick(self, table: &[i16; 8]) -> Self {
                // SAFETY: the table is 16 bytes.
                unsafe {
                    let places = $add16($mullo(self.0, $set16(0x0202)), $set16(0x0100));
                    Self($shufb(Self::twice(_mm_loadu_si128(table.as_ptr().cast())), places))
                }
            }
            #[inline(always)]
            fn cross4(self) -> Self {
                Self(unsafe { $highsh::<0b11_01_10_00>($lowsh::<0b11_01_10_00>(self.0)) })
            }
            #[inline(always)]
            fn uneven() -> Self {
                Self(unsafe { $set32(-0x1_0000) })
            }
            #[inline(always)]
            fn swap2(self) -> Self {
                Self(unsafe { $highsh::<0b10_11_00_01>($lowsh::<0b10_11_00_01>(self.0)) })
            }
            #[inline(always)]
            fn swap4(self) -> Self {
                Self(unsafe { $highsh::<0b00_01_10_11>($lowsh::<0b00_01_10_11>(self.0)) })
            }
            #[inline(always)]
            fn first4(self) -> Self {
                Self(unsafe { $highsh::<0>($lowsh::<0>(self.0)) })
            }
            #[inline(always)]
            fn turn8(b: [Self; 8]) -> [Self; 8] {
                unsafe {
                    let b = b.map(|v| v.0);
                    let (a0, a1) = ($unlo16(b[0], b[1]), $unhi16(b[0], b[1]));
                    let (a2, a3) = ($unlo16(b[2], b[3]), $unhi16(b[2], b[3]));
                    let (a4, a5) = ($unlo16(b[4], b[5]), $unhi16(b[4], b[5]));
                    let (a6, a7) = ($unlo16(b[6], b[7]), $unhi16(b[6], b[7]));
                    let (c0, c1, c2, c3) = ($unlo32(a0, a2), $unhi32(a0, a2), $unlo32(a1, a3), $unhi32(a1, a3));
                    let (c4, c5, c6, c7) = ($unlo32(a4, a6), $unhi32(a4, a6), $unlo32(a5, a7), $unhi32(a5, a7));
                    let (d0, d1, d2, d3) = ($unlo64(c0, c4), $unhi64(c0, c4), $unlo64(c1, c5), $unhi64(c1, c5));
                    let (d4, d5, d6, d7) = ($unlo64(c2, c6), $unhi64(c2, c6), $unlo64(c3, c7), $unhi64(c3, c7));
                    [d0, d1, d2, d3, d4, d5, d6, d7].map(Self)
                }
            }

            #[inline(always)]
            fn turn4(b: [Self; 4]) -> [Self; 4] {
                unsafe {
                    let (a0, a1) = ($unlo16(b[0].0, b[2].0), $unhi16(b[0].0, b[2].0));
                    let (a2, a3) = ($unlo16(b[1].0, b[3].0), $unhi16(b[1].0, b[3].0));
                    let (c0, c1, c2, c3) = ($unlo16(a0, a2), $unhi16(a0, a2), $unlo16(a1, a3), $unhi16(a1, a3));
                    [Self($unlo64(c0, c2)), Self($unhi64(c0, c2)), Self($unlo64(c1, c3)), Self($unhi64(c1, c3))]
                }
            }
            #[inline(always)]
            fn firsts(a: Self, b: Self) -> Self {
                Self(unsafe { $unlo64(a.0, b.0) })
            }
            #[inline(always)]
            fn seconds(a: Self, b: Self) -> Self {
                Self(unsafe { $unhi64(a.0, b.0) })
            }

            #[inline(always)]
            fn long(value: i32) -> Self::Long {
                [unsafe { $set32(value) }; 2]
            }
            #[inline(always)]
            fn long_plus(a: Self::Long, b: Self::Long) -> Self::Long {
                unsafe { [$add32(a[0], b[0]), $add32(a[1], b[1])] }
            }
            #[inline(always)]
            fn long_minus(a: Self::Long, b: Self::Long) -> Self::Long {
                unsafe { [$sub32(a[0], b[0]), $sub32(a[1], b[1])] }
            }
            #[inline(always)]
            fn close(a: Self::Long, shift: u32) -> Self {
                unsafe {
                    let shift = _mm_cvtsi32_si128(shift as i32);
                    Self(Self::pack($sra(a[0], shift), $sra(a[1], shift)))
                }
            }
            #[inline(always)]
            fn couple(a: Self, b: Self) -> Self::Couple {
                unsafe { [$unlo16(a.0, b.0), $unhi16(a.0, b.0)] }
            }
            #[inline(always)]
            fn factors(a: i16, b: i16) -> Self::Factors {
                unsafe { $set32(i32::from(b) << 16 | i32::from(a) & 0xffff) }
            }
            #[inline(always)]
            unsafe fn factors_at(from: *const i16) -> Self::Factors {
                // SAFETY: guaranteed by the caller.
                unsafe { $set32(from.cast::<i32>().read_unaligned()) }
            }
            #[inline(always)]
            fn gather(sum: Self::Long, rows: Self::Couple, by: Self::Factors) -> Self::Long {
                unsafe { [$add32(sum[0], $madd(rows[0], by)), $add32(sum[1], $madd(rows[1], by))] }
            }
            // Even and odd positions are computed separately, and then interleaved.
            #[inline(always)]
            unsafe fn slide(from: *const i16, by: &[Self::Factors]) -> Self::Long {
                // SAFETY: guaranteed by the caller.
                unsafe {
                    let mut sum = [$zero(); 2];
                    for (k, &by) in by.iter().enumerate() {
                        for (i, sum) in sum.iter_mut().enumerate() {
                            *sum = $add32(*sum, $madd($load(from.add(2 * k + i).cast()), by));
                        }
                    }
                    [$unlo32(sum[0], sum[1]), $unhi32(sum[0], sum[1])]
                }
            }
            #[inline(always)]
            fn byte_factors(a: i8, b: i8) -> Self::Factors {
                unsafe { $set16(i16::from_le_bytes([a as u8, b as u8])) }
            }
            #[inline(always)]
            unsafe fn slide_bytes(from: *const u8, by: &[Self::Factors]) -> [Self; 2] {
                // SAFETY: guaranteed by the caller.
                unsafe {
                    let mut sum = [$zero(); 2];
                    for (k, &by) in by.iter().enumerate() {
                        for (i, sum) in sum.iter_mut().enumerate() {
                            *sum = $add16(*sum, $maddubs($load(from.add(2 * k + i).cast()), by));
                        }
                    }
                    Self::order($unlo16(sum[0], sum[1]), $unhi16(sum[0], sum[1]))
                }
            }
            #[inline(always)]
            fn gather_woven(self, rows: Self, by: Self::Factors) -> Self {
                Self(unsafe { $add16(self.0, $maddubs(rows.0, by)) })
            }
            #[inline(always)]
            unsafe fn drop_bytes(from: *const u8, stride: usize, by: &[Self::Factors]) -> [Self; 2] {
                // SAFETY: guaranteed by the caller.
                unsafe {
                    let mut sum = [$zero(); 2];
                    for (k, &by) in by.iter().enumerate() {
                        let a = $load(from.add(2 * k * stride).cast());
                        let b = $load(from.add((2 * k + 1) * stride).cast());
                        sum[0] = $add16(sum[0], $maddubs($unlo8(a, b), by));
                        sum[1] = $add16(sum[1], $maddubs($unhi8(a, b), by));
                    }
                    Self::order(sum[0], sum[1])
                }
            }
            $($own)*
        }
    };
}

/// Like `Sse::pack`, for sixteen values.
///
/// # Safety
/// The processor must have AVX2, BMI1, BMI2 and LZCNT.
#[target_feature(enable = "avx2,bmi1,bmi2,lzcnt")]
#[inline]
unsafe fn pack_wide(a: __m256i, b: __m256i) -> __m256i {
    let out;
    // SAFETY: the instruction only reads the two registers, and exists in AVX2.
    unsafe { asm!("vpackssdw {}, {}, {}", out(ymm_reg) out, in(ymm_reg) a, in(ymm_reg) b, options(pure, nomem, nostack, preserves_flags)) };
    out
}

/// Four bytes from eight rows, as columns: the first two and the last two.
///
/// # Safety
/// The processor must have SSE4.1, and the bytes be readable.
#[inline(always)]
unsafe fn columns(from: *const u8, along: usize) -> [__m128i; 2] {
    // SAFETY: guaranteed by the caller.
    unsafe {
        let four = |first: usize| {
            let row = |i: usize| from.add((first + i) * along).cast::<i32>().read_unaligned();
            let rows = _mm_insert_epi32::<1>(_mm_cvtsi32_si128(row(0)), row(1));
            let rows = _mm_insert_epi32::<3>(_mm_insert_epi32::<2>(rows, row(2)), row(3));
            _mm_shuffle_epi8(rows, _mm_setr_epi8(0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15))
        };
        let (a, b) = (four(0), four(4));
        [_mm_unpacklo_epi32(a, b), _mm_unpackhi_epi32(a, b)]
    }
}

/// Eight pairs of bytes, each to its own row.
///
/// # Safety
/// The processor must have SSE4.1, and the bytes be writable.
#[inline(always)]
unsafe fn write_pairs(pairs: __m128i, to: *mut u8, along: usize) {
    // SAFETY: guaranteed by the caller.
    unsafe {
        macro_rules! put {
            ($($i:literal)*) => {
                $(to.add($i * along).cast::<u16>().write_unaligned(_mm_extract_epi16::<$i>(pairs) as u16);)*
            };
        }
        put!(0 1 2 3 4 5 6 7);
    }
}

impl<const VEX: bool> Sse<VEX> {
    /// From 32 to 16 bits, clipped. Written as an instruction: from Rust's own function the
    /// compiler (1.98) makes five more, in the hottest loops.
    #[inline(always)]
    fn pack(a: __m128i, b: __m128i) -> __m128i {
        let mut out = a;
        // SAFETY: the instructions only read the two registers. With `VEX` there is AVX2, otherwise
        // SSE2 is enough.
        unsafe {
            if VEX {
                asm!("vpackssdw {0}, {0}, {1}", inout(xmm_reg) out, in(xmm_reg) b, options(pure, nomem, nostack, preserves_flags));
            } else {
                asm!("packssdw {0}, {1}", inout(xmm_reg) out, in(xmm_reg) b, options(pure, nomem, nostack, preserves_flags));
            }
        }
        out
    }

    /// From 16 bits to bytes, clipped to 0..=255.
    #[inline(always)]
    fn pack_bytes(a: __m128i, b: __m128i) -> __m128i {
        let mut out = a;
        // SAFETY: as in `pack`.
        unsafe {
            if VEX {
                asm!("vpackuswb {0}, {0}, {1}", inout(xmm_reg) out, in(xmm_reg) b, options(pure, nomem, nostack, preserves_flags));
            } else {
                asm!("packuswb {0}, {1}", inout(xmm_reg) out, in(xmm_reg) b, options(pure, nomem, nostack, preserves_flags));
            }
        }
        out
    }

    #[inline(always)]
    fn order(low: __m128i, high: __m128i) -> [Self; 2] {
        [Self(low), Self(high)]
    }

    #[inline(always)]
    fn twice(value: __m128i) -> __m128i {
        value
    }
}

impl Avx {
    #[inline(always)]
    fn pack(a: __m256i, b: __m256i) -> __m256i {
        unsafe { pack_wide(a, b) }
    }

    #[inline(always)]
    fn twice(value: __m128i) -> __m256i {
        unsafe { _mm256_broadcastsi128_si256(value) }
    }

    /// From two halves each to the first values and the last.
    #[inline(always)]
    fn order(low: __m256i, high: __m256i) -> [Self; 2] {
        unsafe { [Self(_mm256_permute2x128_si256::<0x20>(low, high)), Self(_mm256_permute2x128_si256::<0x31>(low, high))] }
    }
}

both!([impl<const VEX: bool>] Sse<VEX>, __m128i, 8, _mm_loadu_si128, _mm_storeu_si128, _mm_setzero_si128, _mm_set1_epi16, _mm_set1_epi32,
    _mm_add_epi16, _mm_sub_epi16, _mm_adds_epi16, _mm_subs_epi16, _mm_avg_epu16, _mm_mullo_epi16, _mm_mulhrs_epi16, _mm_min_epi16, _mm_max_epi16, _mm_cmpgt_epi16, _mm_cmpeq_epi16,
    _mm_and_si128, _mm_or_si128, _mm_andnot_si128, _mm_srai_epi16, _mm_shufflelo_epi16, _mm_shufflehi_epi16,
    _mm_add_epi32, _mm_sub_epi32, _mm_sra_epi32, _mm_srl_epi16, _mm_shuffle_epi8, _mm_unpacklo_epi8, _mm_unpackhi_epi8, _mm_unpacklo_epi16, _mm_unpackhi_epi16,
    _mm_unpacklo_epi32, _mm_unpackhi_epi32, _mm_unpacklo_epi64, _mm_unpackhi_epi64, _mm_madd_epi16, _mm_maddubs_epi16, [__m128; 2],
{
    #[inline(always)]
    unsafe fn enter<W: Work>(work: W) -> W::Out {
        // SAFETY: guaranteed by the caller.
        unsafe { if VEX { enter_avx2(work) } else { enter_sse41(work) } }
    }
    #[inline(always)]
    unsafe fn mix_bytes(a: *const u8, b: *const u8, by: Self::Factors) -> [Self; 2] {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let (a, b) = (_mm_loadu_si128(a.cast()), _mm_loadu_si128(b.cast()));
            [Self(_mm_maddubs_epi16(_mm_unpacklo_epi8(a, b), by)), Self(_mm_maddubs_epi16(_mm_unpackhi_epi8(a, b), by))]
        }
    }
    #[inline(always)]
    unsafe fn mix_half(a: *const u8, b: *const u8, by: Self::Factors) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { Self(_mm_maddubs_epi16(_mm_unpacklo_epi8(_mm_loadl_epi64(a.cast()), _mm_loadl_epi64(b.cast())), by)) }
    }
    #[inline(always)]
    unsafe fn beside_two(from: [*const u8; 2], by: Self::Factors) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let near = _mm_loadu_si128(from[0].cast());
            Self(_mm_maddubs_epi16(_mm_unpacklo_epi8(near, _mm_srli_si128::<1>(near)), by))
        }
    }
    #[inline(always)]
    unsafe fn six_beside(from: *const u8) -> Self {
        // SAFETY: guaranteed by the caller: bytes 0 to 7, and 5 to 12 after them, so that nothing is
        // read outside the thirteen.
        unsafe {
            let near = _mm_castsi128_pd(_mm_loadl_epi64(from.cast()));
            let line = _mm_castpd_si128(_mm_loadh_pd(near, from.add(5).cast()));
            let ends = _mm_shuffle_epi8(line, _mm_setr_epi8(0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 11));
            let middle = _mm_shuffle_epi8(line, _mm_setr_epi8(2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 11, 11, 12, 12, 13));
            let after = _mm_shuffle_epi8(line, _mm_setr_epi8(4, 5, 5, 6, 6, 7, 7, 11, 11, 12, 12, 13, 13, 14, 14, 15));
            let sum = _mm_add_epi16(_mm_maddubs_epi16(ends, Self::byte_factors(1, -5)), _mm_maddubs_epi16(after, Self::byte_factors(-5, 1)));
            Self(_mm_add_epi16(sum, _mm_maddubs_epi16(middle, Self::byte_factors(20, 20))))
        }
    }
    #[inline(always)]
    unsafe fn read_columns(from: [*const u8; 2], along: usize) -> [Self; 4] {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let [near, far] = columns(from[0], along);
            [near, _mm_srli_si128::<8>(near), far, _mm_srli_si128::<8>(far)].map(|v| Self(_mm_cvtepu8_epi16(v)))
        }
    }
    #[inline(always)]
    unsafe fn write_columns(columns: [Self; 2], to: [*mut u8; 2], along: usize) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let packed = Self::pack_bytes(columns[0].0, columns[1].0);
            write_pairs(_mm_unpacklo_epi8(packed, _mm_srli_si128::<8>(packed)), to[0], along);
        }
    }
    #[inline(always)]
    unsafe fn write_bytes(rows: [Self; 2], to: *mut u8) {
        // SAFETY: guaranteed by the caller.
        unsafe { _mm_storeu_si128(to.cast(), Self::pack_bytes(rows[0].0, rows[1].0)) }
    }
    #[inline(always)]
    unsafe fn read_dots<P: Copy>(from: *const P) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 { Self(_mm_cvtepu8_epi16(_mm_loadl_epi64(from.cast()))) } else { Self(_mm_loadu_si128(from.cast())) }
        }
    }
    #[inline(always)]
    unsafe fn write_dots<P: Copy>(self, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 { _mm_storel_epi64(to.cast(), Self::pack_bytes(self.0, self.0)) } else { _mm_storeu_si128(to.cast(), self.0) }
        }
    }
    #[inline(always)]
    unsafe fn write_four<P: Copy>(self, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                to.cast::<i32>().write_unaligned(_mm_cvtsi128_si32(Self::pack_bytes(self.0, self.0)));
            } else {
                _mm_storel_epi64(to.cast(), self.0);
            }
        }
    }
    #[inline(always)]
    unsafe fn read_four<P: Copy>(from: *const P) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                Self(_mm_unpacklo_epi8(_mm_cvtsi32_si128(from.cast::<i32>().read_unaligned()), _mm_setzero_si128()))
            } else {
                Self(_mm_loadl_epi64(from.cast()))
            }
        }
    }
    #[inline(always)]
    unsafe fn read_two<P: Copy>(from: [*const P; 2]) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { Self::read_dots(from[0]) }
    }
    #[inline(always)]
    unsafe fn write_two<P: Copy>(self, to: [*mut P; 2]) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.write_dots(to[0]) }
    }
    #[inline(always)]
    unsafe fn write_means<P: Copy>(self, with: *const P, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                let one = _mm_avg_epu8(Self::pack_bytes(self.0, self.0), _mm_loadl_epi64(with.cast()));
                _mm_storel_epi64(to.cast(), _mm_avg_epu8(one, _mm_loadl_epi64(to.cast())));
            } else {
                self.mean(Self::read_dots(with)).write_mean(to, to);
            }
        }
    }
    #[inline(always)]
    unsafe fn write_mean<P: Copy>(self, with: *const P, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                _mm_storel_epi64(to.cast(), _mm_avg_epu8(Self::pack_bytes(self.0, self.0), _mm_loadl_epi64(with.cast())));
            } else {
                self.mean(Self::read_dots(with)).write_dots(to);
            }
        }
    }
    #[inline(always)]
    fn pairs(self) -> u32 {
        unsafe { _mm_movemask_ps(_mm_castsi128_ps(self.0)) as u32 }
    }
    #[inline(always)]
    fn halves(a: i16, _b: i16) -> Self {
        Self::all(a)
    }
    #[inline(always)]
    fn any(self) -> bool {
        unsafe { _mm_testz_si128(self.0, self.0) == 0 }
    }
    #[inline(always)]
    fn total(self) -> i32 {
        unsafe {
            let four = _mm_madd_epi16(self.0, _mm_set1_epi16(1));
            let two = _mm_add_epi32(four, _mm_unpackhi_epi64(four, four));
            _mm_cvtsi128_si32(_mm_add_epi32(two, _mm_shuffle_epi32::<1>(two)))
        }
    }
    #[inline(always)]
    fn mirror(self) -> Self {
        Self(unsafe { _mm_shuffle_epi32::<0b01_00_11_10>(self.swap4().0) })
    }
    #[inline(always)]
    unsafe fn slide_half(from: *const u8, by: &[Self::Factors]) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let mut sum = [_mm_setzero_si128(); 2];
            for (k, &by) in by.iter().enumerate() {
                for (i, sum) in sum.iter_mut().enumerate() {
                    *sum = _mm_add_epi16(*sum, _mm_maddubs_epi16(_mm_loadl_epi64(from.add(2 * k + i).cast()), by));
                }
            }
            Self(_mm_unpacklo_epi16(sum[0], sum[1]))
        }
    }
    #[inline(always)]
    unsafe fn weave_half(a: *const u8, b: *const u8) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { Self(_mm_unpacklo_epi8(_mm_loadl_epi64(a.cast()), _mm_loadl_epi64(b.cast()))) }
    }
    #[inline(always)]
    unsafe fn drop_half(from: *const u8, stride: usize, by: &[Self::Factors]) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let mut sum = _mm_setzero_si128();
            for (k, &by) in by.iter().enumerate() {
                let a = _mm_loadl_epi64(from.add(2 * k * stride).cast());
                let b = _mm_loadl_epi64(from.add((2 * k + 1) * stride).cast());
                sum = _mm_add_epi16(sum, _mm_maddubs_epi16(_mm_unpacklo_epi8(a, b), by));
            }
            Self(sum)
        }
    }
});

both!([impl] Avx, __m256i, 16, _mm256_loadu_si256, _mm256_storeu_si256, _mm256_setzero_si256, _mm256_set1_epi16, _mm256_set1_epi32,
    _mm256_add_epi16, _mm256_sub_epi16, _mm256_adds_epi16, _mm256_subs_epi16, _mm256_avg_epu16, _mm256_mullo_epi16, _mm256_mulhrs_epi16, _mm256_min_epi16, _mm256_max_epi16, _mm256_cmpgt_epi16, _mm256_cmpeq_epi16,
    _mm256_and_si256, _mm256_or_si256, _mm256_andnot_si256, _mm256_srai_epi16, _mm256_shufflelo_epi16, _mm256_shufflehi_epi16,
    _mm256_add_epi32, _mm256_sub_epi32, _mm256_sra_epi32, _mm256_srl_epi16, _mm256_shuffle_epi8, _mm256_unpacklo_epi8, _mm256_unpackhi_epi8, _mm256_unpacklo_epi16, _mm256_unpackhi_epi16,
    _mm256_unpacklo_epi32, _mm256_unpackhi_epi32, _mm256_unpacklo_epi64, _mm256_unpackhi_epi64, _mm256_madd_epi16, _mm256_maddubs_epi16, __m256,
{
    #[inline(always)]
    unsafe fn enter<W: Work>(work: W) -> W::Out {
        // SAFETY: guaranteed by the caller.
        unsafe { enter_avx2(work) }
    }
    #[inline(always)]
    unsafe fn mix_bytes(a: *const u8, b: *const u8, by: Self::Factors) -> [Self; 2] {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let (a, b) = (_mm256_loadu_si256(a.cast()), _mm256_loadu_si256(b.cast()));
            Self::order(_mm256_maddubs_epi16(_mm256_unpacklo_epi8(a, b), by), _mm256_maddubs_epi16(_mm256_unpackhi_epi8(a, b), by))
        }
    }
    #[inline(always)]
    unsafe fn mix_half(a: *const u8, b: *const u8, by: Self::Factors) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let [low, high] = Sse::<true>::mix_bytes(a, b, _mm256_castsi256_si128(by));
            Self(_mm256_set_m128i(high.0, low.0))
        }
    }
    #[inline(always)]
    unsafe fn beside_two(from: [*const u8; 2], by: Self::Factors) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let both = _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(_mm_loadu_si128(from[0].cast())), _mm_loadu_si128(from[1].cast()));
            let pairs = _mm256_broadcastsi128_si256(_mm_setr_epi8(0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8));
            Self(_mm256_maddubs_epi16(_mm256_shuffle_epi8(both, pairs), by))
        }
    }
    #[inline(always)]
    unsafe fn six_beside(from: *const u8) -> Self {
        // SAFETY: guaranteed by the caller: bytes 0 to 15 in one half and 5 to 20 in the other, so
        // that nothing is read outside the twenty-one.
        unsafe {
            let line = _mm256_inserti128_si256::<1>(_mm256_castsi128_si256(_mm_loadu_si128(from.cast())), _mm_loadu_si128(from.add(5).cast()));
            // The sums of the second half start at byte 8, which is at position 3.
            let pairs = _mm256_setr_epi8(
                0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11,
            );
            macro_rules! step {
                ($by:literal) => {
                    _mm256_shuffle_epi8(line, _mm256_add_epi8(pairs, _mm256_set1_epi8($by)))
                };
            }
            let (ends, middle, after) = (step!(0), step!(2), step!(4));
            let sum = _mm256_add_epi16(_mm256_maddubs_epi16(ends, Self::byte_factors(1, -5)), _mm256_maddubs_epi16(after, Self::byte_factors(-5, 1)));
            Self(_mm256_add_epi16(sum, _mm256_maddubs_epi16(middle, Self::byte_factors(20, 20))))
        }
    }
    #[inline(always)]
    unsafe fn read_columns(from: [*const u8; 2], along: usize) -> [Self; 4] {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let ([a, b], [c, d]) = (columns(from[0], along), columns(from[1], along));
            [_mm_unpacklo_epi64(a, c), _mm_unpackhi_epi64(a, c), _mm_unpacklo_epi64(b, d), _mm_unpackhi_epi64(b, d)].map(|v| Self(_mm256_cvtepu8_epi16(v)))
        }
    }
    #[inline(always)]
    unsafe fn write_columns(columns: [Self; 2], to: [*mut u8; 2], along: usize) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let packed = _mm256_packus_epi16(columns[0].0, columns[1].0);
            let rows = _mm256_unpacklo_epi8(packed, _mm256_srli_si256::<8>(packed));
            write_pairs(_mm256_castsi256_si128(rows), to[0], along);
            write_pairs(_mm256_extracti128_si256::<1>(rows), to[1], along);
        }
    }
    #[inline(always)]
    unsafe fn write_bytes(rows: [Self; 2], to: *mut u8) {
        // SAFETY: guaranteed by the caller.
        unsafe { _mm256_storeu_si256(to.cast(), _mm256_permute4x64_epi64::<0b11_01_10_00>(_mm256_packus_epi16(rows[0].0, rows[1].0))) }
    }
    #[inline(always)]
    unsafe fn read_dots<P: Copy>(from: *const P) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 { Self(_mm256_cvtepu8_epi16(_mm_loadu_si128(from.cast()))) } else { Self(_mm256_loadu_si256(from.cast())) }
        }
    }
    #[inline(always)]
    unsafe fn write_dots<P: Copy>(self, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                let packed = Sse::<true>::pack_bytes(_mm256_castsi256_si128(self.0), _mm256_extracti128_si256::<1>(self.0));
                _mm_storeu_si128(to.cast(), packed);
            } else {
                _mm256_storeu_si256(to.cast(), self.0);
            }
        }
    }
    #[inline(always)]
    unsafe fn write_four<P: Copy>(self, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe { Sse::<true>(_mm256_castsi256_si128(self.0)).write_four(to) }
    }
    #[inline(always)]
    unsafe fn read_four<P: Copy>(from: *const P) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { Self(_mm256_zextsi128_si256(Sse::<true>::read_four(from).0)) }
    }
    #[inline(always)]
    unsafe fn read_two<P: Copy>(from: [*const P; 2]) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                let low = _mm_loadl_epi64(from[0].cast());
                Self(_mm256_cvtepu8_epi16(_mm_unpacklo_epi64(low, _mm_loadl_epi64(from[1].cast()))))
            } else {
                Self(_mm256_inserti128_si256::<1>(_mm256_castsi128_si256(_mm_loadu_si128(from[0].cast())), _mm_loadu_si128(from[1].cast())))
            }
        }
    }
    #[inline(always)]
    unsafe fn write_two<P: Copy>(self, to: [*mut P; 2]) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let (low, high) = (_mm256_castsi256_si128(self.0), _mm256_extracti128_si256::<1>(self.0));
            if size_of::<P>() == 1 {
                let packed = Sse::<true>::pack_bytes(low, high);
                _mm_storel_epi64(to[0].cast(), packed);
                _mm_storeh_pd(to[1].cast(), _mm_castsi128_pd(packed));
            } else {
                _mm_storeu_si128(to[0].cast(), low);
                _mm_storeu_si128(to[1].cast(), high);
            }
        }
    }
    #[inline(always)]
    unsafe fn write_means<P: Copy>(self, with: *const P, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                let packed = Sse::<true>::pack_bytes(_mm256_castsi256_si128(self.0), _mm256_extracti128_si256::<1>(self.0));
                let one = _mm_avg_epu8(packed, _mm_loadu_si128(with.cast()));
                _mm_storeu_si128(to.cast(), _mm_avg_epu8(one, _mm_loadu_si128(to.cast())));
            } else {
                self.mean(Self::read_dots(with)).write_mean(to, to);
            }
        }
    }
    #[inline(always)]
    unsafe fn write_mean<P: Copy>(self, with: *const P, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                let packed = Sse::<true>::pack_bytes(_mm256_castsi256_si128(self.0), _mm256_extracti128_si256::<1>(self.0));
                _mm_storeu_si128(to.cast(), _mm_avg_epu8(packed, _mm_loadu_si128(with.cast())));
            } else {
                self.mean(Self::read_dots(with)).write_dots(to);
            }
        }
    }
    #[inline(always)]
    fn pairs(self) -> u32 {
        unsafe { _mm256_movemask_ps(_mm256_castsi256_ps(self.0)) as u32 }
    }
    #[inline(always)]
    fn halves(a: i16, b: i16) -> Self {
        Self(unsafe { _mm256_set_m128i(_mm_set1_epi16(b), _mm_set1_epi16(a)) })
    }
    #[inline(always)]
    fn any(self) -> bool {
        unsafe { _mm256_testz_si256(self.0, self.0) == 0 }
    }
    #[inline(always)]
    fn total(self) -> i32 {
        unsafe {
            let eight = _mm256_madd_epi16(self.0, _mm256_set1_epi16(1));
            let four = _mm_add_epi32(_mm256_castsi256_si128(eight), _mm256_extracti128_si256::<1>(eight));
            let two = _mm_add_epi32(four, _mm_unpackhi_epi64(four, four));
            _mm_cvtsi128_si32(_mm_add_epi32(two, _mm_shuffle_epi32::<1>(two)))
        }
    }
    #[inline(always)]
    fn mirror(self) -> Self {
        Self(unsafe { _mm256_permute4x64_epi64::<0b00_01_10_11>(self.swap4().0) })
    }
    #[inline(always)]
    unsafe fn slide_half(from: *const u8, by: &[Self::Factors]) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let mut sum = [_mm_setzero_si128(); 2];
            for (k, &by) in by.iter().enumerate() {
                for (i, sum) in sum.iter_mut().enumerate() {
                    let row = _mm_loadu_si128(from.add(2 * k + i).cast());
                    *sum = _mm_add_epi16(*sum, _mm_maddubs_epi16(row, _mm256_castsi256_si128(by)));
                }
            }
            Self(_mm256_set_m128i(_mm_unpackhi_epi16(sum[0], sum[1]), _mm_unpacklo_epi16(sum[0], sum[1])))
        }
    }
    #[inline(always)]
    unsafe fn weave_half(a: *const u8, b: *const u8) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let (a, b) = (_mm_loadu_si128(a.cast()), _mm_loadu_si128(b.cast()));
            Self(_mm256_set_m128i(_mm_unpackhi_epi8(a, b), _mm_unpacklo_epi8(a, b)))
        }
    }
    #[inline(always)]
    unsafe fn drop_half(from: *const u8, stride: usize, by: &[Self::Factors]) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let mut sum = [_mm_setzero_si128(); 2];
            for (k, &by) in by.iter().enumerate() {
                let a = _mm_loadu_si128(from.add(2 * k * stride).cast());
                let b = _mm_loadu_si128(from.add((2 * k + 1) * stride).cast());
                sum[0] = _mm_add_epi16(sum[0], _mm_maddubs_epi16(_mm_unpacklo_epi8(a, b), _mm256_castsi256_si128(by)));
                sum[1] = _mm_add_epi16(sum[1], _mm_maddubs_epi16(_mm_unpackhi_epi8(a, b), _mm256_castsi256_si128(by)));
            }
            Self(_mm256_set_m128i(sum[1], sum[0]))
        }
    }
});

impl Reals for [__m128; 2] {
    #[inline(always)]
    fn all(value: f32) -> Self {
        [unsafe { _mm_set1_ps(value) }; 2]
    }
    #[inline(always)]
    fn read(from: &[f32; 8]) -> Self {
        // SAFETY: the array has eight values.
        unsafe { [_mm_loadu_ps(from.as_ptr()), _mm_loadu_ps(from.as_ptr().add(4))] }
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        unsafe { [_mm_add_ps(self[0], o[0]), _mm_add_ps(self[1], o[1])] }
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        unsafe { [_mm_sub_ps(self[0], o[0]), _mm_sub_ps(self[1], o[1])] }
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        unsafe { [_mm_mul_ps(self[0], o[0]), _mm_mul_ps(self[1], o[1])] }
    }
    #[inline(always)]
    fn keep(self, to: &mut [f32; 8]) {
        // SAFETY: the array has eight values.
        unsafe {
            _mm_storeu_ps(to.as_mut_ptr(), self[0]);
            _mm_storeu_ps(to.as_mut_ptr().add(4), self[1]);
        }
    }
    #[inline(always)]
    unsafe fn lay(self, to: *mut u8, add: bool) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let up = Self::all(1024.5);
            let [a, b] = self.plus(up);
            let whole = Sse::<false>(Sse::<false>::pack(_mm_cvttps_epi32(a), _mm_cvttps_epi32(b))).plus_full(Lanes::all(-1024));
            (if add { whole.plus_full(Lanes::read_dots(to)) } else { whole }).write_dots(to);
        }
    }
}

impl Reals for __m256 {
    #[inline(always)]
    fn all(value: f32) -> Self {
        unsafe { _mm256_set1_ps(value) }
    }
    #[inline(always)]
    fn read(from: &[f32; 8]) -> Self {
        // SAFETY: the array has eight values.
        unsafe { _mm256_loadu_ps(from.as_ptr()) }
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        unsafe { _mm256_add_ps(self, o) }
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        unsafe { _mm256_sub_ps(self, o) }
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        unsafe { _mm256_mul_ps(self, o) }
    }
    #[inline(always)]
    fn keep(self, to: &mut [f32; 8]) {
        // SAFETY: the array has eight values.
        unsafe { _mm256_storeu_ps(to.as_mut_ptr(), self) }
    }
    #[inline(always)]
    unsafe fn lay_two(rows: [Self; 2], to: [*mut u8; 2], add: bool) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let [a, b] = rows.map(|r| _mm256_cvttps_epi32(r.plus(Self::all(1024.5))));
            // The packing interleaves the halves, and the order is put right afterwards.
            let whole = Avx(_mm256_permute4x64_epi64::<0b11_01_10_00>(Avx::pack(a, b))).plus_full(Lanes::all(-1024));
            (if add { whole.plus_full(Lanes::read_two(to.map(|p| p.cast_const()))) } else { whole }).write_two(to);
        }
    }
    #[inline(always)]
    unsafe fn lay(self, to: *mut u8, add: bool) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let whole = _mm256_cvttps_epi32(self.plus(Self::all(1024.5)));
            let whole = Sse::<true>::pack(_mm256_castsi256_si128(whole), _mm256_extracti128_si256::<1>(whole));
            let whole = Sse::<true>(whole).plus_full(Lanes::all(-1024));
            (if add { whole.plus_full(Lanes::read_dots(to)) } else { whole }).write_dots(to);
        }
    }
}

impl Bytes for __m128i {
    #[inline(always)]
    fn all(value: u8) -> Self {
        unsafe { _mm_set1_epi8(value as i8) }
    }
    #[inline(always)]
    unsafe fn read<const HALF: bool>(from: *const u8) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { if HALF { _mm_loadl_epi64(from.cast()) } else { _mm_loadu_si128(from.cast()) } }
    }
    #[inline(always)]
    unsafe fn write<const HALF: bool>(self, to: *mut u8) {
        // SAFETY: guaranteed by the caller.
        unsafe { if HALF { _mm_storel_epi64(to.cast(), self) } else { _mm_storeu_si128(to.cast(), self) } }
    }
    #[inline(always)]
    fn mean(self, o: Self) -> Self {
        unsafe { _mm_avg_epu8(self, o) }
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        unsafe { _mm_sub_epi8(self, o) }
    }
    #[inline(always)]
    fn and(self, o: Self) -> Self {
        unsafe { _mm_and_si128(self, o) }
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        unsafe { _mm_or_si128(self, o) }
    }
    #[inline(always)]
    fn differ(self, o: Self) -> Self {
        unsafe { _mm_xor_si128(self, o) }
    }
}
