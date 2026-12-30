//! The registers for itx_simd.rs with NEON: eight 16-bit numbers for 8 bits in
//! the picture, and four 32-bit ones for more. Everything that reads or writes memory goes through
//! slices, so that a wrong length causes a panic.
//!
//! Round2( v * c, 12 ) is SQRDMULH with 8c: ( 2 * v * 8c + 2^15 ) >> 16. All
//! constants are below 4096, so 8c fits in 16 signed bits.
use super::super::super::plane::{Pixel, same_mut};
use super::super::{Clip, Num, SINPI_1_9, SINPI_2_9, SINPI_3_9, SINPI_4_9};
use super::{Narrow, Put, Reg, identity_narrow, identity_shifted};
use std::arch::aarch64::*;

/// Eight 16-bit numbers.
#[derive(Clone, Copy)]
pub struct Eight(int16x8_t);

/// There are no wider registers.
pub type Sixteen = Eight;

/// Four 32-bit numbers. With thirty-two registers a whole pass of length
/// sixteen fits, which it does not with two registers per number.
#[derive(Clone, Copy)]
pub struct Long(int32x4_t);

/// Rows become columns in eight by eight numbers.
#[inline]
#[target_feature(enable = "neon")]
fn turn(t: [int16x8_t; 8]) -> [int16x8_t; 8] {
    // First 16-bit numbers, then 32-bit pairs and finally 64-bit halves.
    let two = |a: int16x8_t, b: int16x8_t| {
        (vreinterpretq_s32_s16(vtrn1q_s16(a, b)), vreinterpretq_s32_s16(vtrn2q_s16(a, b)))
    };
    let ((a0, a1), (a2, a3)) = (two(t[0], t[1]), two(t[2], t[3]));
    let ((a4, a5), (a6, a7)) = (two(t[4], t[5]), two(t[6], t[7]));
    let four = |a: int32x4_t, b: int32x4_t| {
        (vreinterpretq_s64_s32(vtrn1q_s32(a, b)), vreinterpretq_s64_s32(vtrn2q_s32(a, b)))
    };
    let ((b0, b2), (b1, b3)) = (four(a0, a2), four(a1, a3));
    let ((b4, b6), (b5, b7)) = (four(a4, a6), four(a5, a7));
    let low = |a, b| vreinterpretq_s16_s64(vtrn1q_s64(a, b));
    let high = |a, b| vreinterpretq_s16_s64(vtrn2q_s64(a, b));
    [low(b0, b4), low(b1, b5), low(b2, b6), low(b3, b7), high(b0, b4), high(b1, b5), high(b2, b6), high(b3, b7)]
}

/// Four numbers at position `at`, clipped to 16 bits. They are zeroed. Zero outside
/// the slice.
#[inline]
#[target_feature(enable = "neon")]
fn take4(from: &mut [i32], at: usize) -> int16x4_t {
    match from.get_mut(at..at + 4) {
        // SAFETY: the slice has four numbers.
        Some(part) => unsafe {
            let v = vld1q_s32(part.as_ptr());
            vst1q_s32(part.as_mut_ptr(), vdupq_n_s32(0));
            vqmovn_s32(v)
        },
        None => vdup_n_s16(0),
    }
}

impl Eight {
    /// Round2( a * k.0 + b * k.1 + c * k.2 + d * k.3, 12 ) with saturation.
    #[inline(always)]
    fn four(t: [Self; 4], k: [i32; 4]) -> Self {
        let k = k.map(|k| k as i16);
        // SAFETY: all aarch64 processors have NEON.
        unsafe {
            let low = |i: usize| vget_low_s16(t[i].0);
            let mut a = vmull_n_s16(low(0), k[0]);
            let mut b = vmull_high_n_s16(t[0].0, k[0]);
            for i in 1..4 {
                a = vmlal_n_s16(a, low(i), k[i]);
                b = vmlal_high_n_s16(b, t[i].0, k[i]);
            }
            Eight(vqrshrn_high_n_s32::<12>(vqrshrn_n_s32::<12>(a), b))
        }
    }
}

impl Narrow for Eight {
    #[inline(always)]
    fn scaled(self, k: i32) -> Self {
        // SAFETY: all aarch64 processors have NEON.
        unsafe { Eight(vqrdmulhq_n_s16(self.0, k as i16)) }
    }

    #[inline(always)]
    fn middle(self, other: Self) -> Self {
        // SAFETY: as above.
        unsafe { Eight(vrhaddq_s16(self.0, other.0)) }
    }

    #[inline(always)]
    fn halved(self) -> Self {
        // SAFETY: as above.
        unsafe { Eight(vshrq_n_s16::<1>(self.0)) }
    }
}

impl Num for Eight {
    // SAFETY: all bit patterns are valid.
    const ZERO: Self = Eight(unsafe { std::mem::transmute::<[i16; 8], int16x8_t>([0; 8]) });

    #[inline(always)]
    fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self) {
        // SAFETY: all aarch64 processors have NEON.
        unsafe {
            let part = |k: i32, l: i32| {
                let (k, l) = (k as i16, l as i16);
                let low = vmlal_n_s16(vmull_n_s16(vget_low_s16(a.0), k), vget_low_s16(b.0), l);
                let high = vmlal_high_n_s16(vmull_high_n_s16(a.0, k), b.0, l);
                Eight(vqrshrn_high_n_s32::<12>(vqrshrn_n_s32::<12>(low), high))
            };
            (part(cos, -sin), part(sin, cos))
        }
    }

    #[inline(always)]
    fn rot0(a: Self, cos: i32, sin: i32) -> (Self, Self) {
        (a.scaled(cos * 8), a.scaled(sin * 8))
    }

    #[inline(always)]
    fn had(a: Self, b: Self, _: Clip) -> (Self, Self) {
        // SAFETY: all aarch64 processors have NEON.
        unsafe { (Eight(vqaddq_s16(a.0, b.0)), Eight(vqsubq_s16(a.0, b.0))) }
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

impl Put<i16> for Eight {
    #[inline(always)]
    fn put_rows(t: &[Self; 8], res: &mut [i16], stride: usize) {
        // SAFETY: as above, and every write goes to a slice of eight numbers.
        unsafe {
            for (i, row) in turn(t.map(|v| v.0)).into_iter().enumerate() {
                vst1q_s16(res[i * stride..][..8].as_mut_ptr(), row);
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
        // SAFETY: all aarch64 processors have NEON.
        unsafe {
            let mut any = vdupq_n_s16(0);
            let mut rows = [any; 8];
            for (i, row) in rows.iter_mut().enumerate() {
                let low = take4(coefs, i * tw + at);
                let high = if tw == 4 { vdup_n_s16(0) } else { take4(coefs, i * tw + at + 4) };
                *row = vcombine_s16(low, high);
                any = vorrq_s16(any, *row);
            }
            (turn(rows).map(Eight), vmaxvq_u16(vreinterpretq_u16_s16(any)) != 0)
        }
    }

    #[inline(always)]
    fn load(from: &[i16]) -> Self {
        // SAFETY: as above, and the slice has eight numbers.
        unsafe { Eight(vld1q_s16(from[..8].as_ptr())) }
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
        if let Some(row) = same_mut::<P, u16>(row) {
            // SAFETY: all aarch64 processors have NEON.
            let sum = |p| unsafe {
                let sum = vqaddq_s16(vreinterpretq_s16_u16(p), self.0);
                vreinterpretq_u16_s16(vminq_s16(vmaxq_s16(sum, vdupq_n_s16(0)), vdupq_n_s16(max as i16)))
            };
            if let Some(row) = row.first_chunk_mut::<8>() {
                // SAFETY: the array has eight numbers.
                unsafe { vst1q_u16(row.as_mut_ptr(), sum(vld1q_u16(row.as_ptr()))) };
            } else if let Some(row) = row.first_chunk_mut::<4>() {
                // SAFETY: the array has four numbers, and only they are touched.
                unsafe {
                    let p = vcombine_u16(vld1_u16(row.as_ptr()), vdup_n_u16(0));
                    vst1_u16(row.as_mut_ptr(), vget_low_u16(sum(p)));
                }
            }
            return;
        }
        let Some(row) = same_mut::<P, u8>(row) else { return };
        // SAFETY: all aarch64 processors have NEON.
        let sum = |p: [u8; 8]| unsafe {
            let p = vreinterpretq_s16_u16(vmovl_u8(vcreate_u8(u64::from_le_bytes(p))));
            vget_lane_u64::<0>(vreinterpret_u64_u8(vqmovun_s16(vqaddq_s16(p, self.0)))).to_le_bytes()
        };
        if let Ok(row) = <&mut [u8; 8]>::try_from(&mut *row) {
            *row = sum(*row);
        } else if let Ok(row) = <&mut [u8; 4]>::try_from(row) {
            let [a, b, c, d, ..] = sum([row[0], row[1], row[2], row[3], 0, 0, 0, 0]);
            *row = [a, b, c, d];
        }
    }
}

/// Four rows of four 32-bit numbers, transposed.
#[inline]
#[target_feature(enable = "neon")]
fn turn_long(t: [int32x4_t; 4]) -> [int32x4_t; 4] {
    let two = |a: int32x4_t, b: int32x4_t| {
        (vreinterpretq_s64_s32(vtrn1q_s32(a, b)), vreinterpretq_s64_s32(vtrn2q_s32(a, b)))
    };
    let ((a0, a1), (a2, a3)) = (two(t[0], t[1]), two(t[2], t[3]));
    let low = |a, b| vreinterpretq_s32_s64(vtrn1q_s64(a, b));
    let high = |a, b| vreinterpretq_s32_s64(vtrn2q_s64(a, b));
    [low(a0, a2), low(a1, a3), high(a0, a2), high(a1, a3)]
}

/// Four 32-bit numbers at position `at`, which are zeroed. Zero outside the slice.
#[inline]
#[target_feature(enable = "neon")]
fn take_long(from: &mut [i32], at: usize) -> int32x4_t {
    match from.get_mut(at..at + 4) {
        // SAFETY: the slice has four numbers.
        Some(part) => unsafe {
            let v = vld1q_s32(part.as_ptr());
            vst1q_s32(part.as_mut_ptr(), vdupq_n_s32(0));
            v
        },
        None => vdupq_n_s32(0),
    }
}

impl Long {
    /// Round2( a * k + b * l, 12 ), modulo 2^32 as in `V`: the half is added
    /// before the shift, because SRSHR computes the sum with one more bit.
    #[inline(always)]
    fn two(a: Self, k: i32, b: Self, l: i32) -> Self {
        // SAFETY: all aarch64 processors have NEON.
        unsafe { Long(vshrq_n_s32::<12>(vmlaq_n_s32(vmlaq_n_s32(vdupq_n_s32(1 << 11), a.0, k), b.0, l))) }
    }

    /// Round2( v * k, 12 ), modulo 2^32.
    #[inline(always)]
    fn one(self, k: i32) -> Self {
        // SAFETY: as above.
        unsafe { Long(vshrq_n_s32::<12>(vmlaq_n_s32(vdupq_n_s32(1 << 11), self.0, k))) }
    }

    #[inline(always)]
    fn plus(self, other: Self) -> Self {
        // SAFETY: as above.
        unsafe { Long(vaddq_s32(self.0, other.0)) }
    }

    #[inline(always)]
    fn minus(self, other: Self) -> Self {
        // SAFETY: as above.
        unsafe { Long(vsubq_s32(self.0, other.0)) }
    }
}

/// Like `V`: modulo 2^32, and clipped only where the standard clips.
impl Num for Long {
    // SAFETY: all bit patterns are valid.
    const ZERO: Self = Long(unsafe { std::mem::transmute::<[i32; 4], int32x4_t>([0; 4]) });

    #[inline(always)]
    fn rot(a: Self, b: Self, cos: i32, sin: i32) -> (Self, Self) {
        (Self::two(a, cos, b, -sin), Self::two(a, sin, b, cos))
    }

    #[inline(always)]
    fn rot0(a: Self, cos: i32, sin: i32) -> (Self, Self) {
        (a.one(cos), a.one(sin))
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
        // The sums may fill all 32 bits. There SRSHR is the right one:
        // the half must not overflow.
        // SAFETY: all aarch64 processors have NEON.
        let sum = |k: [i32; 4]| unsafe {
            let mut x = vmulq_n_s32(t[0].0, k[0]);
            for i in 1..4 {
                x = vmlaq_n_s32(x, t[i].0, k[i]);
            }
            Long(vrshrq_n_s32::<12>(x))
        };
        let middle = t[0].minus(t[2]).plus(t[3]);
        [
            sum([SINPI_1_9, SINPI_3_9, SINPI_4_9, SINPI_2_9]),
            sum([SINPI_2_9, SINPI_3_9, -SINPI_1_9, -SINPI_4_9]),
            // SAFETY: as above.
            unsafe { Long(vrshrq_n_s32::<12>(vmulq_n_s32(middle.0, SINPI_3_9))) },
            sum([SINPI_4_9, -SINPI_3_9, SINPI_2_9, -SINPI_1_9]),
        ]
    }

    #[inline(always)]
    fn identity<const N: usize>(self) -> Self {
        let double = self.plus(self);
        match N {
            4 => self.plus(self.one(1697)),
            8 => double,
            16 => double.plus(self.one(3394)),
            _ => double.plus(double),
        }
    }
}

impl Put<i32> for Long {
    #[inline(always)]
    fn put_rows(t: &[Self; 8], res: &mut [i32], stride: usize) {
        let [a, b, c, d, e, f, g, h] = t.map(|v| v.0);
        // SAFETY: as above, and every row is written to a slice of eight numbers.
        unsafe {
            let (left, right) = (turn_long([a, b, c, d]), turn_long([e, f, g, h]));
            for (i, (left, right)) in left.into_iter().zip(right).enumerate() {
                let row = &mut res[i * stride..][..8];
                vst1q_s32(row[..4].as_mut_ptr(), left);
                vst1q_s32(row[4..].as_mut_ptr(), right);
            }
        }
    }
}

impl Put<i16> for Long {
    #[inline(always)]
    fn put_rows(t: &[Self; 8], res: &mut [i16], stride: usize) {
        let [a, b, c, d, e, f, g, h] = t.map(|v| v.0);
        // SAFETY: as above, and every row is written to a slice of eight numbers.
        unsafe {
            let (left, right) = (turn_long([a, b, c, d]), turn_long([e, f, g, h]));
            for (i, (left, right)) in left.into_iter().zip(right).enumerate() {
                let row = &mut res[i * stride..][..8];
                vst1q_s16(row.as_mut_ptr(), vcombine_s16(vqmovn_s32(left), vqmovn_s32(right)));
            }
        }
    }
}

impl Reg for Long {
    type Elem = i32;
    const NOTHING: i32 = 0;
    const LANES: usize = 4;

    #[inline(always)]
    fn take_rows(coefs: &mut [i32], tw: usize, at: usize) -> ([Self; 8], bool) {
        // SAFETY: all aarch64 processors have NEON.
        unsafe {
            let mut any = vdupq_n_s32(0);
            let (mut left, mut right) = ([any; 4], [any; 4]);
            for i in 0..4 {
                left[i] = take_long(coefs, i * tw + at);
                if tw != 4 {
                    right[i] = take_long(coefs, i * tw + at + 4);
                }
                any = vorrq_s32(any, vorrq_s32(left[i], right[i]));
            }
            let ([a, b, c, d], [e, f, g, h]) = (turn_long(left), turn_long(right));
            ([a, b, c, d, e, f, g, h].map(Long), vmaxvq_u32(vreinterpretq_u32_s32(any)) != 0)
        }
    }

    #[inline(always)]
    fn load(from: &[i32]) -> Self {
        // SAFETY: as above, and the slice has four numbers.
        unsafe { Long(vld1q_s32(from[..4].as_ptr())) }
    }

    #[inline(always)]
    fn clipped(self, r: Clip) -> Self {
        // SAFETY: as above.
        unsafe { Long(vminq_s32(vmaxq_s32(self.0, vdupq_n_s32(r.lo)), vdupq_n_s32(r.hi))) }
    }

    #[inline(always)]
    fn rect(self) -> Self {
        self.one(2896)
    }

    #[inline(always)]
    fn rounded(self, n: u32) -> Self {
        // SAFETY: as above. A negative count shifts right.
        unsafe { Long(vshlq_s32(vaddq_s32(self.0, vdupq_n_s32((1 << n) >> 1)), vdupq_n_s32(-(n as i32)))) }
    }

    #[inline(always)]
    fn identity_rounded<const N: usize>(self, n: u32) -> Self {
        self.identity::<N>().rounded(n)
    }

    #[inline(always)]
    fn add_to<P: Pixel>(self, row: &mut [P], max: i32) {
        let Some(row) = same_mut::<P, u16>(row) else { return };
        let row = &mut row[..4];
        // SAFETY: as above, and the slice has four numbers.
        unsafe {
            let sum = vaddq_s32(self.0, vreinterpretq_s32_u32(vmovl_u16(vld1_u16(row.as_ptr()))));
            let kept = vminq_s32(vmaxq_s32(sum, vdupq_n_s32(0)), vdupq_n_s32(max));
            vst1_u16(row.as_mut_ptr(), vmovn_u32(vreinterpretq_u32_s32(kept)));
        }
    }
}
