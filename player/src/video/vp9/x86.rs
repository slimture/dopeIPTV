//! SSE2, which all x86-64 has, and AVX2.
use std::arch::asm;
use std::arch::x86_64::*;

use super::frame::Pixel;
use super::motion::{BYTE_FILTERS, Fetch, TEMP, filters};
use super::recon::{Recon, Spot};
use super::seam::{self, Seams};
use super::simd::{Eight, Eights, Engine, Portable, Steps, fetch_eights, seam_bytes};
use super::transform::{self, Lanes, Sink};

/// Packs to half as many bits, saturated. Written as instructions: from
/// Rust's own functions the compiler (1.98) makes up to five more, in the
/// hottest loops.
macro_rules! packs {
    ($($name:ident $wide:ident $op:literal $vex:literal;)*) => {$(
        /// With `VEX`, AVX must exist.
        #[inline(always)]
        pub(super) fn $name<const VEX: bool>(a: __m128i, b: __m128i) -> __m128i {
            let mut out = a;
            // SAFETY: the instructions read only the two registers.
            unsafe {
                if VEX {
                    asm!(concat!($vex, " {0}, {0}, {1}"), inout(xmm_reg) out, in(xmm_reg) b, options(pure, nomem, nostack, preserves_flags));
                } else {
                    asm!(concat!($op, " {0}, {1}"), inout(xmm_reg) out, in(xmm_reg) b, options(pure, nomem, nostack, preserves_flags));
                }
            }
            out
        }
        #[inline]
        #[target_feature(enable = "avx2")]
        pub(super) fn $wide(a: __m256i, b: __m256i) -> __m256i {
            let out;
            // SAFETY: as above, and AVX2 exists.
            unsafe { asm!(concat!($vex, " {}, {}, {}"), out(ymm_reg) out, in(ymm_reg) a, in(ymm_reg) b, options(pure, nomem, nostack, preserves_flags)) };
            out
        }
    )*};
}

packs! {
    // From sixteen signed bits to bytes.
    to_bytes to_bytes_wide "packuswb" "vpackuswb";
    // From 32 bits to sixteen signed.
    to_words to_words_wide "packssdw" "vpackssdw";
}

/// From 32 bits to sixteen unsigned.
#[inline]
#[target_feature(enable = "avx2")]
fn to_plain_wide(a: __m256i, b: __m256i) -> __m256i {
    let out;
    // SAFETY: the instruction reads only the two registers, and AVX2 exists.
    unsafe { asm!("vpackusdw {}, {}, {}", out(ymm_reg) out, in(ymm_reg) a, in(ymm_reg) b, options(pure, nomem, nostack, preserves_flags)) };
    out
}

/// The halves packed one after the other, unsigned.
#[inline]
#[target_feature(enable = "avx2")]
fn to_plain(v: __m256i) -> __m128i {
    let (a, b) = (_mm256_castsi256_si128(v), _mm256_extracti128_si256::<1>(v));
    let out;
    // SAFETY: as above.
    unsafe { asm!("vpackusdw {}, {}, {}", out(xmm_reg) out, in(xmm_reg) a, in(xmm_reg) b, options(pure, nomem, nostack, preserves_flags)) };
    out
}

/// Eight numbers. With `VEX` AVX2 exists.
#[derive(Clone, Copy)]
pub struct Sse<const VEX: bool>(__m128i);

/// Two factors in pairs, for `madd`.
#[inline(always)]
fn pair(a: i32, b: i32) -> i32 {
    a & 0xffff | b << 16
}

// SSE2 always exists on x86-64. That is why the calls below are safe; `unsafe`
// concerns only the pointers.
#[allow(unused_unsafe)]
impl<const VEX: bool> Eight for Sse<VEX> {
    #[inline(always)]
    unsafe fn load<P: Pixel>(from: *const P) -> Self {
        // SAFETY: promised by the caller.
        unsafe {
            if P::BYTES == 1 {
                Self(_mm_unpacklo_epi8(_mm_loadl_epi64(from.cast()), _mm_setzero_si128()))
            } else {
                Self(_mm_loadu_si128(from.cast()))
            }
        }
    }
    #[inline(always)]
    unsafe fn store<P: Pixel>(self, to: *mut P) {
        // SAFETY: promised by the caller.
        unsafe {
            if P::BYTES == 1 {
                _mm_storel_epi64(to.cast(), to_bytes::<VEX>(self.0, self.0));
            } else {
                _mm_storeu_si128(to.cast(), self.0);
            }
        }
    }
    #[inline(always)]
    fn all(value: i16) -> Self {
        Self(unsafe { _mm_set1_epi16(value) })
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        Self(unsafe { _mm_add_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        Self(unsafe { _mm_sub_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn plus_full(self, o: Self) -> Self {
        Self(unsafe { _mm_adds_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        Self(unsafe { _mm_mullo_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn least(self, o: Self) -> Self {
        Self(unsafe { _mm_min_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn most(self, o: Self) -> Self {
        Self(unsafe { _mm_max_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn above(self, o: Self) -> Self {
        Self(unsafe { _mm_cmpgt_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn and(self, o: Self) -> Self {
        Self(unsafe { _mm_and_si128(self.0, o.0) })
    }
    #[inline(always)]
    fn without(self, mask: Self) -> Self {
        Self(unsafe { _mm_andnot_si128(mask.0, self.0) })
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        Self(unsafe { _mm_or_si128(self.0, o.0) })
    }
    #[inline(always)]
    fn down<const N: i32>(self) -> Self {
        Self(unsafe { _mm_srai_epi16::<N>(self.0) })
    }
    #[inline(always)]
    fn down_plain<const N: i32>(self) -> Self {
        Self(unsafe { _mm_srli_epi16::<N>(self.0) })
    }
    #[inline(always)]
    fn any(self) -> bool {
        unsafe { _mm_movemask_epi8(_mm_cmpeq_epi8(self.0, _mm_setzero_si128())) != 0xffff }
    }
    #[inline(always)]
    fn turn(b: [Self; 8]) -> [Self; 8] {
        unsafe {
            let b = b.map(|v| v.0);
            let (lo, hi) = (|x: usize, y: usize| _mm_unpacklo_epi16(b[x], b[y]), |x: usize, y: usize| _mm_unpackhi_epi16(b[x], b[y]));
            let (a0, a1, a2, a3) = (lo(0, 1), hi(0, 1), lo(2, 3), hi(2, 3));
            let (a4, a5, a6, a7) = (lo(4, 5), hi(4, 5), lo(6, 7), hi(6, 7));
            let (c0, c1) = (_mm_unpacklo_epi32(a0, a2), _mm_unpackhi_epi32(a0, a2));
            let (c2, c3) = (_mm_unpacklo_epi32(a1, a3), _mm_unpackhi_epi32(a1, a3));
            let (c4, c5) = (_mm_unpacklo_epi32(a4, a6), _mm_unpackhi_epi32(a4, a6));
            let (c6, c7) = (_mm_unpacklo_epi32(a5, a7), _mm_unpackhi_epi32(a5, a7));
            [
                _mm_unpacklo_epi64(c0, c4),
                _mm_unpackhi_epi64(c0, c4),
                _mm_unpacklo_epi64(c1, c5),
                _mm_unpackhi_epi64(c1, c5),
                _mm_unpacklo_epi64(c2, c6),
                _mm_unpackhi_epi64(c2, c6),
                _mm_unpacklo_epi64(c3, c7),
                _mm_unpackhi_epi64(c3, c7),
            ]
            .map(Self)
        }
    }
}

#[allow(unused_unsafe)]
impl<const VEX: bool> Steps for Sse<VEX> {
    #[inline(always)]
    fn products(a: Self, by_a: i32, b: Self, by_b: i32) -> Self {
        unsafe {
            let by = _mm_set1_epi32(pair(by_a, by_b));
            let half = _mm_set1_epi32(8192);
            let one = |v| _mm_srai_epi32::<14>(_mm_add_epi32(_mm_madd_epi16(v, by), half));
            Self(to_words::<VEX>(one(_mm_unpacklo_epi16(a.0, b.0)), one(_mm_unpackhi_epi16(a.0, b.0))))
        }
    }
    #[inline(always)]
    fn products4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self {
        unsafe {
            let (ab, cd) = (_mm_set1_epi32(pair(by_a, by_b)), _mm_set1_epi32(pair(by_c, by_d)));
            let half = _mm_set1_epi32(8192);
            let one = |x, y| {
                let sum = _mm_add_epi32(_mm_madd_epi16(x, ab), _mm_madd_epi16(y, cd));
                _mm_srai_epi32::<14>(_mm_add_epi32(sum, half))
            };
            let low = one(_mm_unpacklo_epi16(a.0, b.0), _mm_unpacklo_epi16(c.0, d.0));
            let high = one(_mm_unpackhi_epi16(a.0, b.0), _mm_unpackhi_epi16(c.0, d.0));
            Self(to_words::<VEX>(low, high))
        }
    }
    #[inline(always)]
    unsafe fn pack(from: *const i32) -> Self {
        // SAFETY: promised by the caller.
        unsafe { Self(to_words::<VEX>(_mm_loadu_si128(from.cast()), _mm_loadu_si128(from.add(4).cast()))) }
    }
    #[inline(always)]
    unsafe fn add_four(self, to: *mut u8) {
        // SAFETY: promised by the caller.
        unsafe {
            let old = _mm_cvtsi32_si128(to.cast::<i32>().read_unaligned());
            let sum = _mm_adds_epi16(self.0, _mm_unpacklo_epi8(old, _mm_setzero_si128()));
            to.cast::<i32>().write_unaligned(_mm_cvtsi128_si32(to_bytes::<VEX>(sum, sum)));
        }
    }
}

/// Sixteen numbers of sixteen bits.
#[derive(Clone, Copy)]
pub struct Sixteen(__m256i);

impl Lanes for Sixteen {
    const COUNT: usize = 16;
    type Block = [Self; 64];
    #[inline(always)]
    unsafe fn load(from: *const i32) -> Self {
        // SAFETY: promised by the caller.
        unsafe {
            let packed = to_words_wide(_mm256_loadu_si256(from.cast()), _mm256_loadu_si256(from.add(8).cast()));
            Self(_mm256_permute4x64_epi64::<0xd8>(packed))
        }
    }
    #[inline(always)]
    fn zero() -> Self {
        // SAFETY: used only where AVX2 exists, like the rest.
        Self(unsafe { _mm256_setzero_si256() })
    }
    #[inline(always)]
    fn add(self, o: Self) -> Self {
        Self(unsafe { _mm256_add_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn sub(self, o: Self) -> Self {
        Self(unsafe { _mm256_sub_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn neg(self) -> Self {
        Self::zero().sub(self)
    }
    #[inline(always)]
    fn scale(self, by: i32) -> Self {
        Self::dot2(self, by, Self::zero(), 0)
    }
    #[inline(always)]
    fn dot2(a: Self, by_a: i32, b: Self, by_b: i32) -> Self {
        unsafe {
            let by = _mm256_set1_epi32(pair(by_a, by_b));
            let half = _mm256_set1_epi32(8192);
            let one = |v| _mm256_srai_epi32::<14>(_mm256_add_epi32(_mm256_madd_epi16(v, by), half));
            Self(to_words_wide(one(_mm256_unpacklo_epi16(a.0, b.0)), one(_mm256_unpackhi_epi16(a.0, b.0))))
        }
    }
    #[inline(always)]
    fn dot4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self {
        unsafe {
            let (ab, cd) = (_mm256_set1_epi32(pair(by_a, by_b)), _mm256_set1_epi32(pair(by_c, by_d)));
            let half = _mm256_set1_epi32(8192);
            let one = |x, y| {
                let sum = _mm256_add_epi32(_mm256_madd_epi16(x, ab), _mm256_madd_epi16(y, cd));
                _mm256_srai_epi32::<14>(_mm256_add_epi32(sum, half))
            };
            let low = one(_mm256_unpacklo_epi16(a.0, b.0), _mm256_unpacklo_epi16(c.0, d.0));
            let high = one(_mm256_unpackhi_epi16(a.0, b.0), _mm256_unpackhi_epi16(c.0, d.0));
            Self(to_words_wide(low, high))
        }
    }
    #[inline(always)]
    fn transpose(block: &mut [Self]) {
        // SAFETY: the type is used only when AVX2 exists.
        unsafe { turn_16(block.try_into().unwrap()) }
    }
}

/// Two times eight numbers for the deblocking filters: the first eight in the low half.
// The type is used only where AVX2 exists. That is why the calls are safe; the rest of
// `unsafe` concerns the pointers.
impl Eight for Sixteen {
    #[inline(always)]
    unsafe fn load_two<P: Pixel>(from: [*const P; 2]) -> Self {
        // SAFETY: promised by the caller.
        unsafe {
            if P::BYTES == 1 {
                let both = _mm_unpacklo_epi64(_mm_loadl_epi64(from[0].cast()), _mm_loadl_epi64(from[1].cast()));
                Self(_mm256_cvtepu8_epi16(both))
            } else {
                Self(_mm256_loadu2_m128i(from[1].cast(), from[0].cast()))
            }
        }
    }
    #[inline(always)]
    unsafe fn store_two<P: Pixel>(self, to: [*mut P; 2]) {
        // SAFETY: promised by the caller.
        unsafe {
            let (low, high) = (_mm256_castsi256_si128(self.0), _mm256_extracti128_si256::<1>(self.0));
            if P::BYTES == 1 {
                let both = to_bytes::<true>(low, high);
                _mm_storel_epi64(to[0].cast(), both);
                _mm_storel_epi64(to[1].cast(), _mm_unpackhi_epi64(both, both));
            } else {
                _mm_storeu_si128(to[0].cast(), low);
                _mm_storeu_si128(to[1].cast(), high);
            }
        }
    }
    #[inline(always)]
    fn two(values: [i16; 2]) -> Self {
        Self(unsafe { _mm256_set_m128i(_mm_set1_epi16(values[1]), _mm_set1_epi16(values[0])) })
    }
    #[inline(always)]
    unsafe fn load<P: Pixel>(from: *const P) -> Self {
        // SAFETY: promised by the caller: sixteen pixels here.
        unsafe { Self::load_two([from, from.add(8)]) }
    }
    #[inline(always)]
    unsafe fn store<P: Pixel>(self, to: *mut P) {
        // SAFETY: promised by the caller: sixteen pixels here.
        unsafe { self.store_two([to, to.add(8)]) }
    }
    #[inline(always)]
    fn all(value: i16) -> Self {
        Self(unsafe { _mm256_set1_epi16(value) })
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        Self(unsafe { _mm256_add_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        Self(unsafe { _mm256_sub_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn plus_full(self, o: Self) -> Self {
        Self(unsafe { _mm256_adds_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        Self(unsafe { _mm256_mullo_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn least(self, o: Self) -> Self {
        Self(unsafe { _mm256_min_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn most(self, o: Self) -> Self {
        Self(unsafe { _mm256_max_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn above(self, o: Self) -> Self {
        Self(unsafe { _mm256_cmpgt_epi16(self.0, o.0) })
    }
    #[inline(always)]
    fn and(self, o: Self) -> Self {
        Self(unsafe { _mm256_and_si256(self.0, o.0) })
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        Self(unsafe { _mm256_or_si256(self.0, o.0) })
    }
    #[inline(always)]
    fn without(self, mask: Self) -> Self {
        Self(unsafe { _mm256_andnot_si256(mask.0, self.0) })
    }
    #[inline(always)]
    fn down<const N: i32>(self) -> Self {
        Self(unsafe { _mm256_srai_epi16::<N>(self.0) })
    }
    #[inline(always)]
    fn down_plain<const N: i32>(self) -> Self {
        Self(unsafe { _mm256_srli_epi16::<N>(self.0) })
    }
    #[inline(always)]
    fn any(self) -> bool {
        unsafe { _mm256_testz_si256(self.0, self.0) == 0 }
    }
    /// Each group of eight separately.
    #[inline(always)]
    fn turn(b: [Self; 8]) -> [Self; 8] {
        // SAFETY: the type is used only when AVX2 exists.
        unsafe { turn_halves(b.map(|v| v.0)).map(Self) }
    }
    #[inline(always)]
    unsafe fn put_four<P: Pixel>(columns: [Self; 8], to: [*mut P; 2], stride: usize) {
        // SAFETY: promised by the caller, and the type is used only when AVX2 exists.
        unsafe {
            if P::BYTES == 1 {
                for (y, v) in Self::turn(columns).into_iter().enumerate() {
                    v.store_two(to.map(|to| to.add(y * stride)));
                }
                return;
            }
            let [_, _, a, b, c, d, _, _] = columns.map(|v| v.0);
            let (ab, cd) = ([_mm256_unpacklo_epi16(a, b), _mm256_unpackhi_epi16(a, b)], [_mm256_unpacklo_epi16(c, d), _mm256_unpackhi_epi16(c, d)]);
            for i in 0..2 {
                for (j, two) in [_mm256_unpacklo_epi32(ab[i], cd[i]), _mm256_unpackhi_epi32(ab[i], cd[i])].into_iter().enumerate() {
                    for (to, two) in to.into_iter().zip([_mm256_castsi256_si128(two), _mm256_extracti128_si256::<1>(two)]) {
                        let to = to.add((4 * i + 2 * j) * stride + 2);
                        _mm_storel_epi64(to.cast(), two);
                        _mm_storeh_pd(to.add(stride).cast(), _mm_castsi128_pd(two));
                    }
                }
            }
        }
    }
}

impl Sink<u8> for Sixteen {
    #[inline(always)]
    unsafe fn add_to(self, to: *mut u8, _: usize, _: i32, _: i32) {
        // Only 16x16 and 32x32 come here, and they are shifted six steps.
        // SAFETY: promised by the caller.
        unsafe {
            let v = _mm256_srai_epi16::<6>(_mm256_adds_epi16(self.0, _mm256_set1_epi16(32)));
            let sum = _mm256_adds_epi16(v, _mm256_cvtepu8_epi16(_mm_loadu_si128(to.cast())));
            let packed = to_bytes::<true>(_mm256_castsi256_si128(sum), _mm256_extracti128_si256::<1>(sum));
            _mm_storeu_si128(to.cast(), packed);
        }
    }
}

/// Eight numbers of 32 bits, with products of 64, for more than eight bits.
#[derive(Clone, Copy)]
pub struct Long(__m256i);

impl Long {
    #[inline(always)]
    fn sum<const N: usize>(terms: [(Self, i32); N]) -> Self {
        // SAFETY: used only where AVX2 exists, like the rest.
        unsafe {
            let half = _mm256_set1_epi64x(8192);
            let (mut even, mut odd) = (half, half);
            for (v, by) in terms {
                let by = _mm256_set1_epi32(by);
                even = _mm256_add_epi64(even, _mm256_mul_epi32(v.0, by));
                odd = _mm256_add_epi64(odd, _mm256_mul_epi32(_mm256_srli_epi64::<32>(v.0), by));
            }
            // Only the lowest 32 bits of the answer are needed.
            let (even, odd) = (_mm256_srli_epi64::<14>(even), _mm256_slli_epi64::<18>(odd));
            Self(_mm256_blend_epi32::<0xaa>(even, odd))
        }
    }
}

impl Lanes for Long {
    const COUNT: usize = 8;
    type Block = [Self; 128];
    #[inline(always)]
    unsafe fn load(from: *const i32) -> Self {
        // SAFETY: promised by the caller.
        Self(unsafe { _mm256_loadu_si256(from.cast()) })
    }
    #[inline(always)]
    fn zero() -> Self {
        Self(unsafe { _mm256_setzero_si256() })
    }
    #[inline(always)]
    fn add(self, o: Self) -> Self {
        Self(unsafe { _mm256_add_epi32(self.0, o.0) })
    }
    #[inline(always)]
    fn sub(self, o: Self) -> Self {
        Self(unsafe { _mm256_sub_epi32(self.0, o.0) })
    }
    #[inline(always)]
    fn neg(self) -> Self {
        Self::zero().sub(self)
    }
    #[inline(always)]
    fn scale(self, by: i32) -> Self {
        Self::sum([(self, by)])
    }
    #[inline(always)]
    fn dot2(a: Self, by_a: i32, b: Self, by_b: i32) -> Self {
        Self::sum([(a, by_a), (b, by_b)])
    }
    #[inline(always)]
    fn dot4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self {
        Self::sum([(a, by_a), (b, by_b), (c, by_c), (d, by_d)])
    }
    #[inline(always)]
    fn transpose(block: &mut [Self]) {
        // SAFETY: the type is used only when AVX2 exists.
        unsafe { turn_8(block.try_into().unwrap()) }
    }
}

impl Sink<u16> for Long {
    #[inline(always)]
    unsafe fn add_to(self, to: *mut u16, count: usize, shift: i32, max: i32) {
        // SAFETY: promised by the caller.
        unsafe {
            let sum = _mm256_add_epi32(self.0, _mm256_set1_epi32(1 << (shift - 1)));
            let v = _mm256_sra_epi32(sum, _mm_cvtsi32_si128(shift));
            let old = if count == 4 { _mm_loadl_epi64(to.cast()) } else { _mm_loadu_si128(to.cast()) };
            let v = _mm256_add_epi32(v, _mm256_cvtepu16_epi32(old));
            let v = _mm256_min_epi32(_mm256_max_epi32(v, _mm256_setzero_si256()), _mm256_set1_epi32(max));
            let v = to_plain(v);
            if count == 4 { _mm_storel_epi64(to.cast(), v) } else { _mm_storeu_si128(to.cast(), v) }
        }
    }
}

/// For processors without AVX2.
#[derive(Clone, Copy)]
pub struct Sse2;

impl Engine<u8> for Sse2 {
    type Eight = Sse<false>;
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut u8, stride: usize, max: i32) {
        // SAFETY: promised by the caller.
        unsafe {
            match tx {
                0 => transform::inverse::<u8, Eights<Sse<false>>, 4>(coefs, live, kind, to, stride, max),
                1 => transform::inverse::<u8, Eights<Sse<false>>, 8>(coefs, live, kind, to, stride, max),
                2 => transform::inverse::<u8, Eights<Sse<false>>, 16>(coefs, live, kind, to, stride, max),
                _ => transform::inverse::<u8, Eights<Sse<false>>, 32>(coefs, live, kind, to, stride, max),
            }
        }
    }
    unsafe fn fetch(f: Fetch, from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize) {
        // SAFETY: promised by the caller.
        unsafe { fetch_eights::<Sse<false>>(f, from, from_stride, to, to_stride) }
    }
    unsafe fn seam(at: *mut u8, stride: usize, upright: bool, s: Seams, _: u8) {
        // SAFETY: promised by the caller.
        unsafe { seam_bytes::<seam::x86::Sse>(at, stride, upright, s) }
    }
}

impl Engine<u16> for Sse2 {
    type Eight = Sse<false>;
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut u16, stride: usize, max: i32) {
        // SAFETY: promised by the caller.
        unsafe { <Portable as Engine<u16>>::inverse(coefs, tx, live, kind, to, stride, max) }
    }
    unsafe fn fetch(f: Fetch, from: *const u16, from_stride: usize, to: *mut u16, to_stride: usize) {
        // SAFETY: promised by the caller.
        unsafe { <Portable as Engine<u16>>::fetch(f, from, from_stride, to, to_stride) }
    }
}

#[derive(Clone, Copy)]
pub struct Avx2;

#[inline(never)]
#[target_feature(enable = "avx2")]
unsafe fn intra<P: Pixel, const N: usize>(recon: &Recon<P>, spot: &Spot, to: *mut P) {
    // SAFETY: promised by the caller.
    unsafe { recon.intra::<N>(spot, to) }
}

macro_rules! sizes {
    ($($name:ident $pixel:ty, $lanes:ty, $size:literal;)*) => {$(
        #[target_feature(enable = "avx2")]
        unsafe fn $name(coefs: &[i32; 1024], live: (usize, usize), kind: u8, to: *mut $pixel, stride: usize, max: i32) {
            // SAFETY: promised by the caller.
            unsafe { transform::inverse::<$pixel, $lanes, $size>(coefs, live, kind, to, stride, max) }
        }
    )*};
}

sizes! {
    small_4 u8, Eights<Sse<true>>, 4;
    small_8 u8, Eights<Sse<true>>, 8;
    small_16 u8, Sixteen, 16;
    small_32 u8, Sixteen, 32;
    long_4 u16, Long, 4;
    long_8 u16, Long, 8;
    long_16 u16, Long, 16;
    long_32 u16, Long, 32;
}

/// Transposes eight times eight numbers in each half.
#[inline]
#[target_feature(enable = "avx2")]
fn turn_halves(r: [__m256i; 8]) -> [__m256i; 8] {
    let (lo, hi) = (|x: usize, y: usize| _mm256_unpacklo_epi16(r[x], r[y]), |x: usize, y: usize| _mm256_unpackhi_epi16(r[x], r[y]));
    let (a0, a1, a2, a3) = (lo(0, 1), hi(0, 1), lo(2, 3), hi(2, 3));
    let (a4, a5, a6, a7) = (lo(4, 5), hi(4, 5), lo(6, 7), hi(6, 7));
    let (c0, c1) = (_mm256_unpacklo_epi32(a0, a2), _mm256_unpackhi_epi32(a0, a2));
    let (c2, c3) = (_mm256_unpacklo_epi32(a1, a3), _mm256_unpackhi_epi32(a1, a3));
    let (c4, c5) = (_mm256_unpacklo_epi32(a4, a6), _mm256_unpackhi_epi32(a4, a6));
    let (c6, c7) = (_mm256_unpacklo_epi32(a5, a7), _mm256_unpackhi_epi32(a5, a7));
    [
        _mm256_unpacklo_epi64(c0, c4),
        _mm256_unpackhi_epi64(c0, c4),
        _mm256_unpacklo_epi64(c1, c5),
        _mm256_unpackhi_epi64(c1, c5),
        _mm256_unpacklo_epi64(c2, c6),
        _mm256_unpackhi_epi64(c2, c6),
        _mm256_unpacklo_epi64(c3, c7),
        _mm256_unpackhi_epi64(c3, c7),
    ]
}

/// Transposes a square: rows become columns. A function of its own, so that the inner
/// steps get AVX2 and can be inlined.
#[inline]
#[target_feature(enable = "avx2")]
fn turn_16(b: &mut [Sixteen; 16]) {
    // Four squares of eight times eight: rows i and i + 8 in the same register.
    let half = |low: bool| -> [__m256i; 8] {
        let r: [__m256i; 8] = std::array::from_fn(|i| {
            if low {
                _mm256_permute2x128_si256::<0x20>(b[i].0, b[i + 8].0)
            } else {
                _mm256_permute2x128_si256::<0x31>(b[i].0, b[i + 8].0)
            }
        });
        turn_halves(r)
    };
    let (low, high) = (half(true), half(false));
    for i in 0..8 {
        (b[i], b[i + 8]) = (Sixteen(low[i]), Sixteen(high[i]));
    }
}

/// Transposes a square: rows become columns. A function of its own, so that the inner
/// steps get AVX2 and can be inlined.
#[inline]
#[target_feature(enable = "avx2")]
fn turn_8(b: &mut [Long; 8]) {
    let (lo, hi) = (|x: usize, y: usize| _mm256_unpacklo_epi32(b[x].0, b[y].0), |x: usize, y: usize| _mm256_unpackhi_epi32(b[x].0, b[y].0));
    let a = [lo(0, 1), hi(0, 1), lo(2, 3), hi(2, 3), lo(4, 5), hi(4, 5), lo(6, 7), hi(6, 7)];
    let c = [
        _mm256_unpacklo_epi64(a[0], a[2]),
        _mm256_unpackhi_epi64(a[0], a[2]),
        _mm256_unpacklo_epi64(a[1], a[3]),
        _mm256_unpackhi_epi64(a[1], a[3]),
        _mm256_unpacklo_epi64(a[4], a[6]),
        _mm256_unpackhi_epi64(a[4], a[6]),
        _mm256_unpacklo_epi64(a[5], a[7]),
        _mm256_unpackhi_epi64(a[5], a[7]),
    ];
    for i in 0..4 {
        b[i] = Long(_mm256_permute2x128_si256::<0x20>(c[i], c[i + 4]));
        b[i + 4] = Long(_mm256_permute2x128_si256::<0x31>(c[i], c[i + 4]));
    }
}

impl Engine<u8> for Avx2 {
    type Eight = Sse<true>;
    const WIDE: bool = true;
    #[inline(always)]
    unsafe fn intra<const N: usize>(recon: &Recon<u8>, spot: &Spot, to: *mut u8) {
        // SAFETY: promised by the caller.
        unsafe { intra::<u8, N>(recon, spot, to) }
    }
    #[inline(always)]
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut u8, stride: usize, max: i32) {
        // SAFETY: promised by the caller.
        unsafe { [small_4, small_8, small_16, small_32][usize::from(tx & 3)](coefs, live, kind, to, stride, max) }
    }
    #[inline(always)]
    unsafe fn fetch(f: Fetch, from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize) {
        // SAFETY: promised by the caller.
        unsafe { fetch_small(f, from, from_stride, to, to_stride) }
    }
    #[inline(always)]
    unsafe fn seam(at: *mut u8, stride: usize, upright: bool, s: Seams, _: u8) {
        // SAFETY: promised by the caller.
        unsafe {
            if upright {
                if s.kinds as u16 == 0 {
                    let s = Seams { kinds: s.kinds >> 16, levels: s.levels >> 16, limits: s.limits >> 16 };
                    seam::x86::upright_two(at.add(16 * stride), stride, s);
                } else if s.kinds >> 16 == 0 {
                    seam::x86::upright_two(at, stride, s);
                } else {
                    seam::x86::upright(at, stride, s);
                }
            } else if s.kinds >> 16 == 0 {
                seam::x86::flat_two(at, stride, s);
            } else {
                seam::x86::flat(at, stride, s);
            }
        }
    }
}

impl Engine<u16> for Avx2 {
    type Eight = Sse<true>;
    const WIDE: bool = true;
    #[inline(always)]
    unsafe fn intra<const N: usize>(recon: &Recon<u16>, spot: &Spot, to: *mut u16) {
        // SAFETY: promised by the caller.
        unsafe { intra::<u16, N>(recon, spot, to) }
    }
    #[inline(always)]
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut u16, stride: usize, max: i32) {
        // SAFETY: promised by the caller.
        unsafe { [long_4, long_8, long_16, long_32][usize::from(tx & 3)](coefs, live, kind, to, stride, max) }
    }
    #[inline(always)]
    unsafe fn fetch(f: Fetch, from: *const u16, from_stride: usize, to: *mut u16, to_stride: usize) {
        // SAFETY: promised by the caller.
        unsafe { fetch_large(f, from, from_stride, to, to_stride) }
    }
}

/// The taps in a filter, two at a time as bytes: for PMADDUBSW.
#[inline]
#[target_feature(enable = "avx2")]
fn byte_taps(filter: &[i8; 8]) -> [__m256i; 4] {
    let two = |i: usize| _mm256_set1_epi16(i16::from_ne_bytes([filter[2 * i], filter[2 * i + 1]].map(|tap| tap as u8)));
    [two(0), two(1), two(2), two(3)]
}

/// Sixteen sums of eight products, rounded and shifted seven steps. `pairs`
/// is the pixels belonging to each of the pairs of taps.
#[inline]
#[target_feature(enable = "avx2")]
fn byte_sum(pairs: [__m256i; 4], taps: &[__m256i; 4]) -> __m256i {
    let a = _mm256_maddubs_epi16(pairs[0], taps[0]);
    let b = _mm256_maddubs_epi16(pairs[1], taps[1]);
    let c = _mm256_maddubs_epi16(pairs[2], taps[2]);
    let d = _mm256_maddubs_epi16(pairs[3], taps[3]);
    // The two in the middle are largest. The largest is added last, so that the sum
    // stops at 32767 only when the answer is above 255 anyway.
    let sum = _mm256_adds_epi16(_mm256_add_epi16(a, d), _mm256_min_epi16(b, c));
    _mm256_mulhrs_epi16(_mm256_adds_epi16(sum, _mm256_max_epi16(b, c)), _mm256_set1_epi16(256))
}

/// Eight pixels in a row with eight horizontal taps each, in each half.
#[inline]
#[target_feature(enable = "avx2")]
fn byte_row(from: __m256i, taps: &[__m256i; 4]) -> __m256i {
    let two = |first: i8| {
        let one = _mm_setr_epi8(0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8);
        _mm256_shuffle_epi8(from, _mm256_broadcastsi128_si256(_mm_add_epi8(one, _mm_set1_epi8(first))))
    };
    byte_sum([two(0), two(2), two(4), two(6)], taps)
}

/// Writes `WIDE` pixels: 4, 8, 16 or 32, or the average with those
/// already there.
///
/// # Safety
/// `WIDE` pixels must be readable and writable.
#[inline]
#[target_feature(enable = "avx2")]
unsafe fn put<const WIDE: usize, const AVERAGE: bool>(v: __m256i, to: *mut u8) {
    let low = _mm256_castsi256_si128(v);
    // SAFETY: promised by the caller.
    unsafe {
        match WIDE {
            4 => {
                let to = to.cast::<i32>();
                let v = if AVERAGE { _mm_avg_epu8(low, _mm_cvtsi32_si128(to.read_unaligned())) } else { low };
                to.write_unaligned(_mm_cvtsi128_si32(v));
            }
            8 => {
                let v = if AVERAGE { _mm_avg_epu8(low, _mm_loadl_epi64(to.cast())) } else { low };
                _mm_storel_epi64(to.cast(), v);
            }
            16 => {
                let v = if AVERAGE { _mm_avg_epu8(low, _mm_loadu_si128(to.cast())) } else { low };
                _mm_storeu_si128(to.cast(), v);
            }
            _ => {
                let v = if AVERAGE { _mm256_avg_epu8(v, _mm256_loadu_si256(to.cast())) } else { v };
                _mm256_storeu_si256(to.cast(), v);
            }
        }
    }
}

/// Eight horizontal taps for each pixel. `from` is the first tap for the first one.
///
/// # Safety
/// As `motion::fetch`. At most nine pixels are read past what the filter needs.
#[target_feature(enable = "avx2")]
unsafe fn along<const WIDE: usize, const AVERAGE: bool>(filter: &[i8; 8], from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize, wide: usize, high: usize) {
    let taps = byte_taps(filter);
    // SAFETY: promised by the caller.
    unsafe {
        let two = |a: *const u8, b: *const u8| _mm256_loadu2_m128i(b.cast(), a.cast());
        if WIDE <= 8 {
            for y in (0..high).step_by(2) {
                let (row, line) = (from.add(y * from_stride), to.add(y * to_stride));
                let more = y + 1 < high;
                let v = byte_row(two(row, if more { row.add(from_stride) } else { row }), &taps);
                let v = to_bytes_wide(v, v);
                put::<WIDE, AVERAGE>(v, line);
                if more {
                    put::<WIDE, AVERAGE>(_mm256_castsi128_si256(_mm256_extracti128_si256::<1>(v)), line.add(to_stride));
                }
            }
            return;
        }
        for y in 0..high {
            let (row, line) = (from.add(y * from_stride), to.add(y * to_stride));
            if WIDE == 16 {
                let v = byte_row(two(row, row.add(8)), &taps);
                let v = to_bytes::<true>(_mm256_castsi256_si128(v), _mm256_extracti128_si256::<1>(v));
                put::<16, AVERAGE>(_mm256_castsi128_si256(v), line);
                continue;
            }
            for x in (0..wide).step_by(32) {
                let row = row.add(x);
                let first = byte_row(two(row, row.add(16)), &taps);
                let second = byte_row(two(row.add(8), row.add(24)), &taps);
                put::<32, AVERAGE>(to_bytes_wide(first, second), line.add(x));
            }
        }
    }
}

/// Eight vertical taps for each pixel. The rows are combined two by two, and
/// the same pair is enough for several rows.
///
/// # Safety
/// As `motion::fetch`, with `from` three rows up, and eight or sixteen
/// pixels on each row.
#[target_feature(enable = "avx2")]
unsafe fn down<const WIDE: usize, const AVERAGE: bool>(filter: &[i8; 8], from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize, wide: usize, high: usize) {
    let taps = byte_taps(filter);
    // SAFETY: promised by the caller.
    unsafe {
        if WIDE <= 8 {
            // Row y with y + 1 in the low half, y + 1 with y + 2 in the high one.
            let row = |y: usize| _mm_loadl_epi64(from.add(y * from_stride).cast());
            let two = |y: usize| {
                let middle = row(y + 1);
                _mm256_set_m128i(_mm_unpacklo_epi8(middle, row(y + 2)), _mm_unpacklo_epi8(row(y), middle))
            };
            let mut pairs = [two(0), two(2), two(4), two(4)];
            for y in (0..high).step_by(2) {
                let line = to.add(y * to_stride);
                if y + 1 == high {
                    // The row after the last one must not be read.
                    let last = _mm256_castsi128_si256(_mm_unpacklo_epi8(row(y + 6), row(y + 7)));
                    let v = byte_sum([pairs[0], pairs[1], pairs[2], last], &taps);
                    put::<WIDE, AVERAGE>(to_bytes_wide(v, v), line);
                    return;
                }
                pairs[3] = two(y + 6);
                let v = byte_sum(pairs, &taps);
                let v = to_bytes_wide(v, v);
                put::<WIDE, AVERAGE>(v, line);
                put::<WIDE, AVERAGE>(_mm256_castsi128_si256(_mm256_extracti128_si256::<1>(v)), line.add(to_stride));
                pairs = [pairs[1], pairs[2], pairs[3], pairs[3]];
            }
            return;
        }
        if WIDE == 16 {
            let row = |y: usize| _mm_loadu_si128(from.add(y * from_stride).cast());
            let two = |y: usize| {
                let (a, b) = (row(y), row(y + 1));
                _mm256_set_m128i(_mm_unpackhi_epi8(a, b), _mm_unpacklo_epi8(a, b))
            };
            let mut pairs = [two(0), two(1), two(2), two(3), two(4), two(5)];
            for y in 0..high {
                let last = two(y + 6);
                let v = byte_sum([pairs[0], pairs[2], pairs[4], last], &taps);
                let v = to_bytes::<true>(_mm256_castsi256_si128(v), _mm256_extracti128_si256::<1>(v));
                put::<16, AVERAGE>(_mm256_castsi128_si256(v), to.add(y * to_stride));
                pairs = [pairs[1], pairs[2], pairs[3], pairs[4], pairs[5], last];
            }
            return;
        }
        for x in (0..wide).step_by(32) {
            for y in 0..high {
                let row = |i: usize| _mm256_loadu_si256(from.add((y + i) * from_stride + x).cast());
                let rows = [row(0), row(1), row(2), row(3), row(4), row(5), row(6), row(7)];
                let low = |i: usize| _mm256_unpacklo_epi8(rows[2 * i], rows[2 * i + 1]);
                let high = |i: usize| _mm256_unpackhi_epi8(rows[2 * i], rows[2 * i + 1]);
                let low = byte_sum([low(0), low(1), low(2), low(3)], &taps);
                let high = byte_sum([high(0), high(1), high(2), high(3)], &taps);
                put::<32, AVERAGE>(to_bytes_wide(low, high), to.add(y * to_stride + x));
            }
        }
    }
}

/// # Safety
/// As `motion::fetch`, the width is 4, 8, 16, 32 or 64, and nine pixels
/// past what the filter needs on each row in `from` are readable.
#[target_feature(enable = "avx2")]
unsafe fn fetch_small(f: Fetch, from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize) {
    // SAFETY: promised by the caller.
    unsafe {
        match (f.wide, f.average) {
            (4, false) => fetch_wide::<4, 8, false>(f, from, from_stride, to, to_stride),
            (8, false) => fetch_wide::<8, 8, false>(f, from, from_stride, to, to_stride),
            (16, false) => fetch_wide::<16, 16, false>(f, from, from_stride, to, to_stride),
            (_, false) => fetch_wide::<32, 32, false>(f, from, from_stride, to, to_stride),
            (4, true) => fetch_wide::<4, 8, true>(f, from, from_stride, to, to_stride),
            (8, true) => fetch_wide::<8, 8, true>(f, from, from_stride, to, to_stride),
            (16, true) => fetch_wide::<16, 16, true>(f, from, from_stride, to, to_stride),
            (_, true) => fetch_wide::<32, 32, true>(f, from, from_stride, to, to_stride),
        }
    }
}

/// `fetch_small` for one width, where 32 is also 64. `FIRST` is the width in the
/// first pass when there are two.
///
/// # Safety
/// As `fetch_small`.
#[inline]
#[target_feature(enable = "avx2")]
unsafe fn fetch_wide<const WIDE: usize, const FIRST: usize, const AVERAGE: bool>(
    f: Fetch,
    from: *const u8,
    from_stride: usize,
    to: *mut u8,
    to_stride: usize,
) {
    let filters = &BYTE_FILTERS[usize::from(f.filter).min(4)];
    let (wide, high) = (f.wide.min(TEMP), f.high.min(TEMP));
    let (row, column) = (&filters[f.fx & 15], &filters[f.fy & 15]);
    // SAFETY: promised by the caller.
    unsafe {
        match (f.fx, f.fy) {
            (0, 0) => {
                for y in 0..high {
                    let (from, to) = (from.add(y * from_stride), to.add(y * to_stride));
                    match WIDE {
                        4 => put::<4, AVERAGE>(_mm256_castsi128_si256(_mm_cvtsi32_si128(from.cast::<i32>().read_unaligned())), to),
                        8 => put::<8, AVERAGE>(_mm256_castsi128_si256(_mm_loadl_epi64(from.cast())), to),
                        16 => put::<16, AVERAGE>(_mm256_castsi128_si256(_mm_loadu_si128(from.cast())), to),
                        _ => {
                            put::<32, AVERAGE>(_mm256_loadu_si256(from.cast()), to);
                            if wide > 32 {
                                put::<32, AVERAGE>(_mm256_loadu_si256(from.add(32).cast()), to.add(32));
                            }
                        }
                    }
                }
            }
            (_, 0) => along::<WIDE, AVERAGE>(row, from.sub(3), from_stride, to, to_stride, wide, high),
            (0, _) => down::<WIDE, AVERAGE>(column, from.sub(3 * from_stride), from_stride, to, to_stride, wide, high),
            _ => {
                // The rows are packed tightly when the block is narrow.
                let step = wide.max(16);
                let mut temp = [const { std::mem::MaybeUninit::<u8>::uninit() }; TEMP * (TEMP + 7)];
                let temp: *mut u8 = temp.as_mut_ptr().cast();
                let source = from.sub(3 * from_stride + 3);
                along::<FIRST, false>(row, source, from_stride, temp, step, wide, high + 7);
                down::<WIDE, AVERAGE>(column, temp, step, to, to_stride, wide, high);
            }
        }
    }
}

/// Writes sixteen pixels, clamped to `max`, or the average with those
/// already there.
///
/// # Safety
/// Sixteen pixels must be readable and writable.
#[inline]
#[target_feature(enable = "avx2")]
unsafe fn put_words<const AVERAGE: bool>(v: __m256i, max: __m256i, to: *mut u16) {
    let v = _mm256_min_epu16(v, max);
    // SAFETY: promised by the caller.
    unsafe {
        let v = if AVERAGE { _mm256_avg_epu16(v, _mm256_loadu_si256(to.cast())) } else { v };
        _mm256_storeu_si256(to.cast(), v);
    }
}

/// Four sums of products together, rounded and shifted seven steps.
#[inline]
#[target_feature(enable = "avx2")]
fn word_total(a: __m256i, b: __m256i, c: __m256i, d: __m256i) -> __m256i {
    let sum = _mm256_add_epi32(_mm256_add_epi32(a, b), _mm256_add_epi32(c, d));
    _mm256_srai_epi32::<7>(_mm256_add_epi32(sum, _mm256_set1_epi32(64)))
}

/// Like `along`, for blocks that are 16 pixels wide or more.
///
/// # Safety
/// As `along`.
#[target_feature(enable = "avx2")]
unsafe fn along_words<const AVERAGE: bool>(
    filter: &[i16; 8],
    max: __m256i,
    from: *const u16,
    from_stride: usize,
    to: *mut u16,
    to_stride: usize,
    (wide, high): (usize, usize),
) {
    let taps = word_taps(filter);
    let mix = _mm256_broadcastsi128_si256(_mm_setr_epi8(0, 1, 8, 9, 2, 3, 10, 11, 4, 5, 12, 13, 6, 7, 14, 15));
    for y in 0..high {
        for x in (0..wide).step_by(16) {
            // SAFETY: promised by the caller.
            unsafe {
                let from = from.add(y * from_stride + x);
                // Every other pixel, beginning at `first`: the pairs are already
                // side by side.
                let half = |first: usize| {
                    let one = |i: usize| _mm256_madd_epi16(_mm256_loadu_si256(from.add(first + 2 * i).cast()), taps[i]);
                    word_total(one(0), one(1), one(2), one(3))
                };
                let v = _mm256_shuffle_epi8(to_plain_wide(half(0), half(1)), mix);
                put_words::<AVERAGE>(v, max, to.add(y * to_stride + x));
            }
        }
    }
}

/// Like `down`, for blocks that are 16 pixels wide or more. Each pair of
/// rows is interleaved once and is enough for four rows.
///
/// # Safety
/// As `down`.
#[target_feature(enable = "avx2")]
unsafe fn down_words<const AVERAGE: bool>(
    filter: &[i16; 8],
    max: __m256i,
    from: *const u16,
    from_stride: usize,
    to: *mut u16,
    to_stride: usize,
    (wide, high): (usize, usize),
) {
    let taps = word_taps(filter);
    for x in (0..wide).step_by(16) {
        // SAFETY: promised by the caller.
        unsafe {
            let row = |y: usize| _mm256_loadu_si256(from.add(y * from_stride + x).cast());
            let mut pairs = [[_mm256_setzero_si256(); 2]; 8];
            let mut last = row(0);
            for y in 0..6 {
                let next = row(y + 1);
                pairs[y] = [_mm256_unpacklo_epi16(last, next), _mm256_unpackhi_epi16(last, next)];
                last = next;
            }
            for y in 0..high {
                let next = row(y + 7);
                let new = [_mm256_unpacklo_epi16(last, next), _mm256_unpackhi_epi16(last, next)];
                last = next;
                let half = |i: usize| {
                    let one = |n: usize| _mm256_madd_epi16(pairs[(y + 2 * n) & 7][i], taps[n]);
                    word_total(one(0), one(1), one(2), _mm256_madd_epi16(new[i], taps[3]))
                };
                let v = to_plain_wide(half(0), half(1));
                put_words::<AVERAGE>(v, max, to.add(y * to_stride + x));
                pairs[(y + 6) & 7] = new;
            }
        }
    }
}

/// `fetch_large` when the block is 16 pixels wide or more.
///
/// # Safety
/// As `motion::fetch`, and one pixel past what the filter needs.
#[target_feature(enable = "avx2")]
unsafe fn fetch_words<const AVERAGE: bool>(f: Fetch, from: *const u16, from_stride: usize, to: *mut u16, to_stride: usize) {
    let filters = filters(f.filter);
    let max = _mm256_set1_epi16(f.max as i16);
    let size = (f.wide.min(TEMP), f.high.min(TEMP));
    let (row, column) = (&filters[f.fx & 15], &filters[f.fy & 15]);
    // SAFETY: promised by the caller.
    unsafe {
        match (f.fx, f.fy) {
            (0, 0) => {
                for y in 0..size.1 {
                    for x in (0..size.0).step_by(16) {
                        put_words::<AVERAGE>(_mm256_loadu_si256(from.add(y * from_stride + x).cast()), max, to.add(y * to_stride + x));
                    }
                }
            }
            (_, 0) => along_words::<AVERAGE>(row, max, from.sub(3), from_stride, to, to_stride, size),
            (0, _) => down_words::<AVERAGE>(column, max, from.sub(3 * from_stride), from_stride, to, to_stride, size),
            _ => {
                let mut temp = [const { std::mem::MaybeUninit::<u16>::uninit() }; TEMP * (TEMP + 7)];
                let temp: *mut u16 = temp.as_mut_ptr().cast();
                along_words::<false>(row, max, from.sub(3 * from_stride + 3), from_stride, temp, size.0, (size.0, size.1 + 7));
                down_words::<AVERAGE>(column, max, temp, size.0, to, to_stride, size);
            }
        }
    }
}

#[target_feature(enable = "avx2")]
unsafe fn fetch_large(f: Fetch, from: *const u16, from_stride: usize, to: *mut u16, to_stride: usize) {
    // SAFETY: promised by the caller, and AVX2 exists.
    unsafe {
        let max = f.max as i16;
        if f.wide >= 16 {
            if f.average {
                fetch_words::<true>(f, from, from_stride, to, to_stride);
            } else {
                fetch_words::<false>(f, from, from_stride, to, to_stride);
            }
            return;
        }
        let filters = filters(f.filter);
        let high = f.high.min(TEMP);
        let (row, column) = (&filters[f.fx & 15], &filters[f.fy & 15]);
        match (f.fx, f.fy) {
            (0, 0) => {
                for y in 0..high {
                    let v = _mm_loadu_si128(from.add(y * from_stride).cast());
                    put_large(v, to.add(y * to_stride), f.wide, f.average);
                }
            }
            (_, 0) => along_large(row, max, f.average, from.sub(3), from_stride, to, to_stride, f.wide, high),
            (0, _) => down_large(column, max, f.average, from.sub(3 * from_stride), from_stride, to, to_stride, f.wide, high),
            _ => {
                let mut temp = [const { std::mem::MaybeUninit::<u16>::uninit() }; 8 * (TEMP + 7)];
                let temp: *mut u16 = temp.as_mut_ptr().cast();
                along_large(row, max, false, from.sub(3 * from_stride + 3), from_stride, temp, 8, 8, high + 7);
                down_large(column, max, f.average, temp, 8, to, to_stride, f.wide, high);
            }
        }
    }
}

/// The taps in a filter, two at a time: for PMADDWD.
#[inline]
#[target_feature(enable = "avx2")]
fn word_taps(filter: &[i16; 8]) -> [__m256i; 4] {
    let two = |i: usize| _mm256_set1_epi32(pair(filter[2 * i].into(), filter[2 * i + 1].into()));
    [two(0), two(1), two(2), two(3)]
}

/// Like `byte_sum` with larger pixels: eight answers, clamped to `max`.
#[inline]
#[target_feature(enable = "avx2")]
fn word_sum(pairs: [__m256i; 4], taps: &[__m256i; 4], max: i16) -> __m128i {
    let one = |i: usize| _mm256_madd_epi16(pairs[i], taps[i]);
    let sum = _mm256_add_epi32(_mm256_add_epi32(one(0), one(1)), _mm256_add_epi32(one(2), one(3)));
    let v = _mm256_srai_epi32::<7>(_mm256_add_epi32(sum, _mm256_set1_epi32(64)));
    let v = to_plain(v);
    _mm_min_epu16(v, _mm_set1_epi16(max))
}

/// Like `put`, with 4 or 8 pixels.
///
/// # Safety
/// `wide` pixels must be readable and writable.
#[inline]
#[target_feature(enable = "avx2")]
unsafe fn put_large(v: __m128i, to: *mut u16, wide: usize, average: bool) {
    // SAFETY: promised by the caller.
    unsafe {
        if wide == 4 {
            let old = if average { _mm_loadl_epi64(to.cast()) } else { v };
            _mm_storel_epi64(to.cast(), _mm_avg_epu16(v, old));
        } else {
            let old = if average { _mm_loadu_si128(to.cast()) } else { v };
            _mm_storeu_si128(to.cast(), _mm_avg_epu16(v, old));
        }
    }
}

/// Like `along`, for blocks 4 or 8 pixels wide.
///
/// # Safety
/// As `along`.
#[allow(clippy::too_many_arguments)]
#[target_feature(enable = "avx2")]
unsafe fn along_large(
    filter: &[i16; 8],
    max: i16,
    average: bool,
    from: *const u16,
    from_stride: usize,
    to: *mut u16,
    to_stride: usize,
    wide: usize,
    high: usize,
) {
    let taps = word_taps(filter);
    let each = _mm256_broadcastsi128_si256(_mm_setr_epi8(0, 1, 2, 3, 2, 3, 4, 5, 4, 5, 6, 7, 6, 7, 8, 9));
    for y in 0..high {
        // SAFETY: promised by the caller.
        unsafe {
            let row = from.add(y * from_stride);
            // The first four pixels in the low half, the rest in the high one.
            let two = |i: usize| {
                let both = _mm256_loadu2_m128i(row.add(2 * i + 4).cast(), row.add(2 * i).cast());
                _mm256_shuffle_epi8(both, each)
            };
            put_large(word_sum([two(0), two(1), two(2), two(3)], &taps, max), to.add(y * to_stride), wide, average);
        }
    }
}

/// Like `down`, for blocks 4 or 8 pixels wide.
///
/// # Safety
/// As `down`.
#[allow(clippy::too_many_arguments)]
#[target_feature(enable = "avx2")]
unsafe fn down_large(
    filter: &[i16; 8],
    max: i16,
    average: bool,
    from: *const u16,
    from_stride: usize,
    to: *mut u16,
    to_stride: usize,
    wide: usize,
    high: usize,
) {
    let taps = word_taps(filter);
    // SAFETY: promised by the caller.
    unsafe {
        let row = |y: usize| _mm_loadu_si128(from.add(y * from_stride).cast());
        let two = |y: usize| {
            let (a, b) = (row(y), row(y + 1));
            _mm256_set_m128i(_mm_unpackhi_epi16(a, b), _mm_unpacklo_epi16(a, b))
        };
        let mut pairs = [two(0), two(1), two(2), two(3), two(4), two(5)];
        for y in 0..high {
            let last = two(y + 6);
            put_large(word_sum([pairs[0], pairs[2], pairs[4], last], &taps, max), to.add(y * to_stride), wide, average);
            pairs = [pairs[1], pairs[2], pairs[3], pairs[4], pairs[5], last];
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::vp9::motion;

    fn next(seed: &mut u64) -> u64 {
        *seed ^= *seed << 13;
        *seed ^= *seed >> 7;
        *seed ^= *seed << 17;
        *seed
    }

    /// All sizes, filters and positions between the pixels against the plain version,
    /// with random pixels and with the largest beside the smallest.
    #[test]
    fn hamtade_block_blir_som_i_den_enkla_koden() {
        fn run<P: Pixel>(max: i32)
        where
            Avx2: Engine<P>,
        {
            const STRIDE: usize = 160;
            let mut seed = 7;
            for round in 0..12000 {
                let wide = 4 << (next(&mut seed) % 5);
                let high = [4, 8, 16, 32, 64, 5, 7][(next(&mut seed) % 7) as usize];
                let f = Fetch {
                    wide,
                    high,
                    filter: (next(&mut seed) % 5) as u8,
                    fx: (next(&mut seed) % 16) as usize * usize::from(!next(&mut seed).is_multiple_of(4)),
                    fy: (next(&mut seed) % 16) as usize * usize::from(!next(&mut seed).is_multiple_of(4)),
                    average: next(&mut seed).is_multiple_of(2),
                    max,
                };
                let f = if f.filter == 4 { Fetch { fx: f.fx & 14, fy: f.fy & 14, ..f } } else { f };
                let mut some = |_| match round % 3 {
                    0 => P::from_i32(next(&mut seed) as i32 & max),
                    _ => P::from_i32(if next(&mut seed).is_multiple_of(2) { max } else { 0 }),
                };
                let from: Vec<P> = (0..STRIDE * 80).map(&mut some).collect();
                let mut plain: Vec<P> = (0..STRIDE * 72).map(&mut some).collect();
                let mut fast = plain.clone();
                // SAFETY: the block and its surroundings fit, and AVX2 exists.
                unsafe {
                    let from = from.as_ptr().add(4 * STRIDE + 8);
                    motion::fetch(f, from, STRIDE, plain.as_mut_ptr().add(16), STRIDE);
                    <Avx2 as Engine<P>>::fetch(f, from, STRIDE, fast.as_mut_ptr().add(16), STRIDE);
                }
                let same = plain.iter().zip(&fast).all(|(a, b)| a.to_i32() == b.to_i32());
                assert!(same, "{wide}x{high} filter {} läge {} {} {} {max}", f.filter, f.fx, f.fy, f.average);
            }
        }
        if is_x86_feature_detected!("avx2") {
            run::<u8>(255);
            run::<u16>(1023);
            run::<u16>(4095);
        }
    }
}
