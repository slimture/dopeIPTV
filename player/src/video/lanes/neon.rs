//! NEON, which all aarch64 processors have. That is why the calls are safe; `unsafe` only
//! concerns the pointers, which the caller answers for.
use super::{Bytes, Lanes, Reals, Work};
use std::arch::aarch64::*;

#[derive(Clone, Copy)]
pub struct Neon(int16x8_t);

/// A call of its own, which is not inlined into the caller.
#[inline(never)]
fn apart<W: Work>(work: W) -> W::Out {
    // SAFETY: all aarch64 processors have NEON.
    unsafe { work.run::<Neon, Neon>() }
}

#[allow(unused_unsafe)]
impl Lanes for Neon {
    const N: usize = 8;
    type Long = [int32x4_t; 2];
    type Couple = [int16x8_t; 2];
    type Factors = int16x4_t;
    type Reals = [float32x4_t; 2];
    type Bytes = uint8x16_t;
    const WEAVES: bool = false;

    #[inline(always)]
    unsafe fn enter<W: Work>(work: W) -> W::Out {
        apart(work)
    }
    #[inline(always)]
    unsafe fn mix_bytes(a: *const u8, b: *const u8, by: Self::Factors) -> [Self; 2] {
        // SAFETY: guaranteed by the caller.
        unsafe { [Self::mix_half(a, b, by), Self::mix_half(a.add(8), b.add(8), by)] }
    }
    #[inline(always)]
    unsafe fn mix_half(a: *const u8, b: *const u8, by: Self::Factors) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let (a, b) = (Self::read_dots(a), Self::read_dots(b));
            Self(vmlaq_lane_s16::<1>(vmulq_lane_s16::<0>(a.0, by), b.0, by))
        }
    }
    #[inline(always)]
    unsafe fn beside_two(from: [*const u8; 2], by: Self::Factors) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { Self::mix_half(from[0], from[0].add(1), by) }
    }
    #[inline(always)]
    unsafe fn read_columns(from: [*const u8; 2], along: usize) -> [Self; 4] {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let zero = vdup_n_u8(0);
            let mut c = uint8x8x4_t(zero, zero, zero, zero);
            macro_rules! rows {
                ($($i:literal)*) => { $(c = vld4_lane_u8::<$i>(from[0].add($i * along), c);)* };
            }
            rows!(0 1 2 3 4 5 6 7);
            [c.0, c.1, c.2, c.3].map(|v| Self(vreinterpretq_s16_u16(vmovl_u8(v))))
        }
    }
    #[inline(always)]
    unsafe fn write_columns(columns: [Self; 2], to: [*mut u8; 2], along: usize) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let pair = uint8x8x2_t(vqmovun_s16(columns[0].0), vqmovun_s16(columns[1].0));
            macro_rules! rows {
                ($($i:literal)*) => { $(vst2_lane_u8::<$i>(to[0].add($i * along), pair);)* };
            }
            rows!(0 1 2 3 4 5 6 7);
        }
    }
    #[inline(always)]
    unsafe fn write_bytes(rows: [Self; 2], to: *mut u8) {
        // SAFETY: guaranteed by the caller.
        unsafe { vst1q_u8(to, vqmovun_high_s16(vqmovun_s16(rows[0].0), rows[1].0)) }
    }

    #[inline(always)]
    unsafe fn read(from: *const i16) -> Self {
        // SAFETY: guaranteed by the caller.
        Self(unsafe { vld1q_s16(from) })
    }
    #[inline(always)]
    unsafe fn write(self, to: *mut i16) {
        // SAFETY: guaranteed by the caller.
        unsafe { vst1q_s16(to, self.0) }
    }
    #[inline(always)]
    unsafe fn read_dots<P: Copy>(from: *const P) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 { Self(vreinterpretq_s16_u16(vmovl_u8(vld1_u8(from.cast())))) } else { Self(vld1q_s16(from.cast())) }
        }
    }
    #[inline(always)]
    unsafe fn write_dots<P: Copy>(self, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe { if size_of::<P>() == 1 { vst1_u8(to.cast(), vqmovun_s16(self.0)) } else { vst1q_s16(to.cast(), self.0) } }
    }
    #[inline(always)]
    unsafe fn write_four<P: Copy>(self, to: *mut P) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                to.cast::<u32>().write_unaligned(vget_lane_u32::<0>(vreinterpret_u32_u8(vqmovun_s16(self.0))));
            } else {
                vst1_s16(to.cast(), vget_low_s16(self.0));
            }
        }
    }
    #[inline(always)]
    unsafe fn read_four<P: Copy>(from: *const P) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if size_of::<P>() == 1 {
                let four = vcreate_u8(u64::from(from.cast::<u32>().read_unaligned()));
                Self(vreinterpretq_s16_u16(vmovl_u8(four)))
            } else {
                Self(vcombine_s16(vld1_s16(from.cast()), vdup_n_s16(0)))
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
                let one = vrhadd_u8(vqmovun_s16(self.0), vld1_u8(with.cast()));
                vst1_u8(to.cast(), vrhadd_u8(one, vld1_u8(to.cast_const().cast())));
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
                vst1_u8(to.cast(), vrhadd_u8(vqmovun_s16(self.0), vld1_u8(with.cast())));
            } else {
                self.mean(Self::read_dots(with)).write_dots(to);
            }
        }
    }
    #[inline(always)]
    fn all(value: i16) -> Self {
        Self(unsafe { vdupq_n_s16(value) })
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        Self(unsafe { vaddq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        Self(unsafe { vsubq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn plus_full(self, o: Self) -> Self {
        Self(unsafe { vqaddq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn minus_full(self, o: Self) -> Self {
        Self(unsafe { vqsubq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn mean(self, o: Self) -> Self {
        Self(unsafe { vreinterpretq_s16_u16(vrhaddq_u16(vreinterpretq_u16_s16(self.0), vreinterpretq_u16_s16(o.0))) })
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        Self(unsafe { vmulq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn scale(self, o: Self) -> Self {
        Self(unsafe { vqrdmulhq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn least(self, o: Self) -> Self {
        Self(unsafe { vminq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn most(self, o: Self) -> Self {
        Self(unsafe { vmaxq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn above(self, o: Self) -> Self {
        Self(unsafe { vreinterpretq_s16_u16(vcgtq_s16(self.0, o.0)) })
    }
    #[inline(always)]
    fn same(self, o: Self) -> Self {
        Self(unsafe { vreinterpretq_s16_u16(vceqq_s16(self.0, o.0)) })
    }
    #[inline(always)]
    fn and(self, o: Self) -> Self {
        Self(unsafe { vandq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        Self(unsafe { vorrq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn without(self, mask: Self) -> Self {
        Self(unsafe { vbicq_s16(self.0, mask.0) })
    }
    #[inline(always)]
    fn down<const B: i32>(self) -> Self {
        Self(unsafe { vshlq_s16(self.0, vdupq_n_s16(-B as i16)) })
    }
    #[inline(always)]
    fn fall(self, count: u32) -> Self {
        Self(unsafe { vreinterpretq_s16_u16(vshlq_u16(vreinterpretq_u16_s16(self.0), vdupq_n_s16(-(count as i16)))) })
    }
    // Each value becomes the position of its two bytes in the table.
    #[inline(always)]
    fn pick(self, table: &[i16; 8]) -> Self {
        // SAFETY: the table is 16 bytes.
        unsafe {
            let places = vaddq_s16(vmulq_n_s16(self.0, 0x0202), vdupq_n_s16(0x0100));
            Self(vreinterpretq_s16_s8(vqtbl1q_s8(vreinterpretq_s8_s16(vld1q_s16(table.as_ptr())), vreinterpretq_u8_s16(places))))
        }
    }
    #[inline(always)]
    fn uneven() -> Self {
        Self(unsafe { vreinterpretq_s16_u32(vdupq_n_u32(0xffff_0000)) })
    }
    #[inline(always)]
    fn swap2(self) -> Self {
        Self(unsafe { vrev32q_s16(self.0) })
    }
    #[inline(always)]
    fn pairs(self) -> u32 {
        unsafe {
            let bits: [i32; 4] = [0, 1, 2, 3];
            vaddvq_u32(vshlq_u32(vshrq_n_u32::<31>(vreinterpretq_u32_s16(self.0)), vld1q_s32(bits.as_ptr())))
        }
    }
    #[inline(always)]
    fn halves(a: i16, _b: i16) -> Self {
        Self::all(a)
    }
    #[inline(always)]
    fn cross4(self) -> Self {
        unsafe {
            let (even, odd) = (vuzp1q_s16(self.0, self.0), vuzp2q_s16(self.0, self.0));
            Self(vreinterpretq_s16_s32(vzip1q_s32(vreinterpretq_s32_s16(even), vreinterpretq_s32_s16(odd))))
        }
    }
    #[inline(always)]
    fn any(self) -> bool {
        unsafe { vmaxvq_u16(vreinterpretq_u16_s16(self.0)) != 0 }
    }
    #[inline(always)]
    fn total(self) -> i32 {
        unsafe { vaddlvq_s16(self.0) }
    }
    #[inline(always)]
    fn swap4(self) -> Self {
        Self(unsafe { vrev64q_s16(self.0) })
    }
    #[inline(always)]
    fn first4(self) -> Self {
        Self(unsafe { vcombine_s16(vdup_laneq_s16::<0>(self.0), vdup_laneq_s16::<4>(self.0)) })
    }
    #[inline(always)]
    fn mirror(self) -> Self {
        unsafe {
            let turned = vrev64q_s16(self.0);
            Self(vextq_s16::<4>(turned, turned))
        }
    }
    #[inline(always)]
    fn turn8(b: [Self; 8]) -> [Self; 8] {
        unsafe {
            let pair = |i: usize| (vreinterpretq_s32_s16(vtrn1q_s16(b[i].0, b[i + 1].0)), vreinterpretq_s32_s16(vtrn2q_s16(b[i].0, b[i + 1].0)));
            let ((a0, a1), (a2, a3), (a4, a5), (a6, a7)) = (pair(0), pair(2), pair(4), pair(6));
            let four = |a, b| (vreinterpretq_s64_s32(vtrn1q_s32(a, b)), vreinterpretq_s64_s32(vtrn2q_s32(a, b)));
            let ((c0, c2), (c1, c3), (c4, c6), (c5, c7)) = (four(a0, a2), four(a1, a3), four(a4, a6), four(a5, a7));
            let low = |a, b| Self(vreinterpretq_s16_s64(vtrn1q_s64(a, b)));
            let high = |a, b| Self(vreinterpretq_s16_s64(vtrn2q_s64(a, b)));
            [low(c0, c4), low(c1, c5), low(c2, c6), low(c3, c7), high(c0, c4), high(c1, c5), high(c2, c6), high(c3, c7)]
        }
    }

    #[inline(always)]
    fn turn4(b: [Self; 4]) -> [Self; 4] {
        unsafe {
            let (a0, a1) = (vreinterpretq_s32_s16(vtrn1q_s16(b[0].0, b[1].0)), vreinterpretq_s32_s16(vtrn2q_s16(b[0].0, b[1].0)));
            let (a2, a3) = (vreinterpretq_s32_s16(vtrn1q_s16(b[2].0, b[3].0)), vreinterpretq_s32_s16(vtrn2q_s16(b[2].0, b[3].0)));
            [
                Self(vreinterpretq_s16_s32(vtrn1q_s32(a0, a2))),
                Self(vreinterpretq_s16_s32(vtrn1q_s32(a1, a3))),
                Self(vreinterpretq_s16_s32(vtrn2q_s32(a0, a2))),
                Self(vreinterpretq_s16_s32(vtrn2q_s32(a1, a3))),
            ]
        }
    }
    #[inline(always)]
    fn firsts(a: Self, b: Self) -> Self {
        Self(unsafe { vcombine_s16(vget_low_s16(a.0), vget_low_s16(b.0)) })
    }
    #[inline(always)]
    fn seconds(a: Self, b: Self) -> Self {
        Self(unsafe { vcombine_s16(vget_high_s16(a.0), vget_high_s16(b.0)) })
    }

    #[inline(always)]
    fn long(value: i32) -> Self::Long {
        [unsafe { vdupq_n_s32(value) }; 2]
    }
    #[inline(always)]
    fn long_plus(a: Self::Long, b: Self::Long) -> Self::Long {
        unsafe { [vaddq_s32(a[0], b[0]), vaddq_s32(a[1], b[1])] }
    }
    #[inline(always)]
    fn long_minus(a: Self::Long, b: Self::Long) -> Self::Long {
        unsafe { [vsubq_s32(a[0], b[0]), vsubq_s32(a[1], b[1])] }
    }
    #[inline(always)]
    fn close(a: Self::Long, shift: u32) -> Self {
        unsafe {
            let shift = vdupq_n_s32(-(shift as i32));
            Self(vqmovn_high_s32(vqmovn_s32(vshlq_s32(a[0], shift)), vshlq_s32(a[1], shift)))
        }
    }
    // The rows do not need to be interleaved: each row is multiplied on its own.
    #[inline(always)]
    fn couple(a: Self, b: Self) -> Self::Couple {
        [a.0, b.0]
    }
    #[inline(always)]
    fn factors(a: i16, b: i16) -> Self::Factors {
        unsafe { vset_lane_s16::<1>(b, vdup_n_s16(a)) }
    }
    #[inline(always)]
    unsafe fn factors_at(from: *const i16) -> Self::Factors {
        // SAFETY: guaranteed by the caller.
        unsafe { vreinterpret_s16_s32(vdup_n_s32(from.cast::<i32>().read_unaligned())) }
    }
    #[inline(always)]
    fn gather(sum: Self::Long, [a, b]: Self::Couple, by: Self::Factors) -> Self::Long {
        unsafe {
            let low = vmlal_lane_s16::<0>(sum[0], vget_low_s16(a), by);
            let high = vmlal_high_lane_s16::<0>(sum[1], a, by);
            [vmlal_lane_s16::<1>(low, vget_low_s16(b), by), vmlal_high_lane_s16::<1>(high, b, by)]
        }
    }
    #[inline(always)]
    unsafe fn slide(from: *const i16, by: &[Self::Factors]) -> Self::Long {
        let mut sum = Self::long(0);
        for (k, &by) in by.iter().enumerate() {
            // SAFETY: guaranteed by the caller.
            let rows = unsafe { [vld1q_s16(from.add(2 * k)), vld1q_s16(from.add(2 * k + 1))] };
            sum = Self::gather(sum, rows, by);
        }
        sum
    }
    #[inline(always)]
    fn byte_factors(a: i8, b: i8) -> Self::Factors {
        Self::factors(a.into(), b.into())
    }
    #[inline(always)]
    unsafe fn slide_bytes(from: *const u8, by: &[Self::Factors]) -> [Self; 2] {
        // SAFETY: guaranteed by the caller.
        unsafe { [Self::slide_half(from, by), Self::slide_half(from.add(8), by)] }
    }
    #[inline(always)]
    unsafe fn slide_half(from: *const u8, by: &[Self::Factors]) -> Self {
        // SAFETY: guaranteed by the caller. The rows are one byte apart.
        unsafe { Self::drop_half(from, 1, by) }
    }
    #[inline(always)]
    unsafe fn drop_bytes(from: *const u8, stride: usize, by: &[Self::Factors]) -> [Self; 2] {
        // SAFETY: guaranteed by the caller.
        unsafe { [Self::drop_half(from, stride, by), Self::drop_half(from.add(8), stride, by)] }
    }
    #[inline(always)]
    unsafe fn weave_half(a: *const u8, b: *const u8) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { Self(vreinterpretq_s16_u8(vcombine_u8(vzip1_u8(vld1_u8(a), vld1_u8(b)), vzip2_u8(vld1_u8(a), vld1_u8(b))))) }
    }
    #[inline(always)]
    fn gather_woven(self, rows: Self, by: Self::Factors) -> Self {
        unsafe {
            let a = vandq_s16(rows.0, vdupq_n_s16(0xff));
            let b = vreinterpretq_s16_u16(vshrq_n_u16::<8>(vreinterpretq_u16_s16(rows.0)));
            Self(vmlaq_lane_s16::<1>(vmlaq_lane_s16::<0>(self.0, a, by), b, by))
        }
    }
    #[inline(always)]
    unsafe fn drop_half(from: *const u8, stride: usize, by: &[Self::Factors]) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let mut sum = vdupq_n_s16(0);
            for (k, &by) in by.iter().enumerate() {
                let row = |k: usize| vreinterpretq_s16_u16(vmovl_u8(vld1_u8(from.add(k * stride))));
                sum = vmlaq_lane_s16::<0>(sum, row(2 * k), by);
                sum = vmlaq_lane_s16::<1>(sum, row(2 * k + 1), by);
            }
            Self(sum)
        }
    }
}

#[allow(unused_unsafe)]
impl Reals for [float32x4_t; 2] {
    #[inline(always)]
    fn all(value: f32) -> Self {
        [unsafe { vdupq_n_f32(value) }; 2]
    }
    #[inline(always)]
    fn read(from: &[f32; 8]) -> Self {
        // SAFETY: the array has eight values.
        unsafe { [vld1q_f32(from.as_ptr()), vld1q_f32(from.as_ptr().add(4))] }
    }
    #[inline(always)]
    fn plus(self, o: Self) -> Self {
        unsafe { [vaddq_f32(self[0], o[0]), vaddq_f32(self[1], o[1])] }
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        unsafe { [vsubq_f32(self[0], o[0]), vsubq_f32(self[1], o[1])] }
    }
    #[inline(always)]
    fn times(self, o: Self) -> Self {
        unsafe { [vmulq_f32(self[0], o[0]), vmulq_f32(self[1], o[1])] }
    }
    #[inline(always)]
    fn keep(self, to: &mut [f32; 8]) {
        // SAFETY: the array has eight values.
        unsafe {
            vst1q_f32(to.as_mut_ptr(), self[0]);
            vst1q_f32(to.as_mut_ptr().add(4), self[1]);
        }
    }
    #[inline(always)]
    unsafe fn lay(self, to: *mut u8, add: bool) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let [a, b] = self.plus(Self::all(1024.5));
            let whole = Neon(vcombine_s16(vqmovn_s32(vcvtq_s32_f32(a)), vqmovn_s32(vcvtq_s32_f32(b)))).plus_full(Lanes::all(-1024));
            (if add { whole.plus_full(Lanes::read_dots(to)) } else { whole }).write_dots(to);
        }
    }
}

#[allow(unused_unsafe)]
impl Bytes for uint8x16_t {
    #[inline(always)]
    fn all(value: u8) -> Self {
        unsafe { vdupq_n_u8(value) }
    }
    #[inline(always)]
    unsafe fn read<const HALF: bool>(from: *const u8) -> Self {
        // SAFETY: guaranteed by the caller.
        unsafe { if HALF { vcombine_u8(vld1_u8(from), vdup_n_u8(0)) } else { vld1q_u8(from) } }
    }
    #[inline(always)]
    unsafe fn write<const HALF: bool>(self, to: *mut u8) {
        // SAFETY: guaranteed by the caller.
        unsafe { if HALF { vst1_u8(to, vget_low_u8(self)) } else { vst1q_u8(to, self) } }
    }
    #[inline(always)]
    fn mean(self, o: Self) -> Self {
        unsafe { vrhaddq_u8(self, o) }
    }
    #[inline(always)]
    fn minus(self, o: Self) -> Self {
        unsafe { vsubq_u8(self, o) }
    }
    #[inline(always)]
    fn and(self, o: Self) -> Self {
        unsafe { vandq_u8(self, o) }
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        unsafe { vorrq_u8(self, o) }
    }
    #[inline(always)]
    fn differ(self, o: Self) -> Self {
        unsafe { veorq_u8(self, o) }
    }
}
