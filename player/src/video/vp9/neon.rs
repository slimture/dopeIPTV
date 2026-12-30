//! NEON, which all aarch64 has.
use std::arch::aarch64::*;

use super::frame::Pixel;
use super::motion::{Fetch, two_steps};
use super::seam::{self, Seams};
use super::simd::{Eight, Eights, Engine, Portable, Steps, fetch_eights, seam_bytes};
use super::transform;

#[derive(Clone, Copy)]
pub struct Neon(int16x8_t);

// NEON always exists on aarch64. That is why the calls below are safe; `unsafe`
// concerns only the pointers.
#[allow(unused_unsafe)]
impl Eight for Neon {
    #[inline(always)]
    unsafe fn load<P: Pixel>(from: *const P) -> Self {
        // SAFETY: promised by the caller.
        unsafe {
            if P::BYTES == 1 {
                Self(vreinterpretq_s16_u16(vmovl_u8(vld1_u8(from.cast()))))
            } else {
                Self(vreinterpretq_s16_u16(vld1q_u16(from.cast())))
            }
        }
    }
    #[inline(always)]
    unsafe fn store<P: Pixel>(self, to: *mut P) {
        // SAFETY: promised by the caller.
        unsafe {
            if P::BYTES == 1 {
                vst1_u8(to.cast(), vqmovun_s16(self.0));
            } else {
                vst1q_s16(to.cast(), self.0);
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
    fn times(self, o: Self) -> Self {
        Self(unsafe { vmulq_s16(self.0, o.0) })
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
    fn and(self, o: Self) -> Self {
        Self(unsafe { vandq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn without(self, mask: Self) -> Self {
        Self(unsafe { vbicq_s16(self.0, mask.0) })
    }
    #[inline(always)]
    fn or(self, o: Self) -> Self {
        Self(unsafe { vorrq_s16(self.0, o.0) })
    }
    #[inline(always)]
    fn down<const N: i32>(self) -> Self {
        Self(unsafe { vshrq_n_s16::<N>(self.0) })
    }
    #[inline(always)]
    fn down_plain<const N: i32>(self) -> Self {
        Self(unsafe { vreinterpretq_s16_u16(vshrq_n_u16::<N>(vreinterpretq_u16_s16(self.0))) })
    }
    #[inline(always)]
    fn any(self) -> bool {
        unsafe { vmaxvq_u16(vreinterpretq_u16_s16(self.0)) != 0 }
    }
    #[inline(always)]
    fn turn(b: [Self; 8]) -> [Self; 8] {
        unsafe {
            // Three rounds where rows i and i + 4 are interleaved.
            let round = |b: [Self; 8]| -> [Self; 8] {
                std::array::from_fn(|i| {
                    let (x, y) = (b[i / 2].0, b[i / 2 + 4].0);
                    Self(if i % 2 == 0 { vzip1q_s16(x, y) } else { vzip2q_s16(x, y) })
                })
            };
            round(round(round(b)))
        }
    }
}

#[allow(unused_unsafe)]
impl Steps for Neon {
    #[inline(always)]
    fn products(a: Self, by_a: i32, b: Self, by_b: i32) -> Self {
        unsafe {
            let (by_a, by_b) = (by_a as i16, by_b as i16);
            let low = vmlal_n_s16(vmull_n_s16(vget_low_s16(a.0), by_a), vget_low_s16(b.0), by_b);
            let high = vmlal_high_n_s16(vmull_high_n_s16(a.0, by_a), b.0, by_b);
            Self(vqrshrn_high_n_s32::<14>(vqrshrn_n_s32::<14>(low), high))
        }
    }
    #[inline(always)]
    fn products4(a: Self, by_a: i32, b: Self, by_b: i32, c: Self, by_c: i32, d: Self, by_d: i32) -> Self {
        unsafe {
            let all = [(a.0, by_a as i16), (b.0, by_b as i16), (c.0, by_c as i16), (d.0, by_d as i16)];
            let (mut low, mut high) = (vdupq_n_s32(0), vdupq_n_s32(0));
            for (v, by) in all {
                low = vmlal_n_s16(low, vget_low_s16(v), by);
                high = vmlal_high_n_s16(high, v, by);
            }
            Self(vqrshrn_high_n_s32::<14>(vqrshrn_n_s32::<14>(low), high))
        }
    }
    #[inline(always)]
    unsafe fn pack(from: *const i32) -> Self {
        // SAFETY: promised by the caller.
        unsafe { Self(vqmovn_high_s32(vqmovn_s32(vld1q_s32(from)), vld1q_s32(from.add(4)))) }
    }
    #[inline(always)]
    unsafe fn add_four(self, to: *mut u8) {
        // SAFETY: promised by the caller.
        unsafe {
            let old = vcreate_u8(to.cast::<u32>().read_unaligned().into());
            let sum = vqaddq_s16(self.0, vreinterpretq_s16_u16(vmovl_u8(old)));
            to.cast::<u32>().write_unaligned(vget_lane_u32::<0>(vreinterpret_u32_u8(vqmovun_s16(sum))));
        }
    }
}

impl Engine<u8> for Neon {
    type Eight = Self;
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut u8, stride: usize, max: i32) {
        // SAFETY: promised by the caller.
        unsafe {
            match tx {
                0 => transform::inverse::<u8, Eights<Self>, 4>(coefs, live, kind, to, stride, max),
                1 => transform::inverse::<u8, Eights<Self>, 8>(coefs, live, kind, to, stride, max),
                2 => transform::inverse::<u8, Eights<Self>, 16>(coefs, live, kind, to, stride, max),
                _ => transform::inverse::<u8, Eights<Self>, 32>(coefs, live, kind, to, stride, max),
            }
        }
    }
    unsafe fn fetch(f: Fetch, from: *const u8, from_stride: usize, to: *mut u8, to_stride: usize) {
        // SAFETY: promised by the caller.
        unsafe { fetch_eights::<Self>(f, from, from_stride, to, to_stride) }
    }
    unsafe fn seam(at: *mut u8, stride: usize, upright: bool, s: Seams, _: u8) {
        // SAFETY: promised by the caller.
        unsafe { seam_bytes::<seam::neon::Neon>(at, stride, upright, s) }
    }
}

impl Engine<u16> for Neon {
    type Eight = Self;
    unsafe fn inverse(coefs: &[i32; 1024], tx: u8, live: (usize, usize), kind: u8, to: *mut u16, stride: usize, max: i32) {
        // SAFETY: promised by the caller.
        unsafe { <Portable as Engine<u16>>::inverse(coefs, tx, live, kind, to, stride, max) }
    }
    unsafe fn fetch(f: Fetch, from: *const u16, from_stride: usize, to: *mut u16, to_stride: usize) {
        // SAFETY: promised by the caller.
        unsafe {
            two_steps!(u16, f, from, from_stride, to, to_stride, 8, |filter, average, from, step, to| {
                let (mut low, mut high) = (vdupq_n_s32(0), vdupq_n_s32(0));
                for (i, &tap) in filter.iter().enumerate() {
                    // At most twelve bits, so they fit when signed.
                    let v = vreinterpretq_s16_u16(vld1q_u16(from.add(i * step)));
                    low = vmlal_n_s16(low, vget_low_s16(v), tap);
                    high = vmlal_high_n_s16(high, v, tap);
                }
                let v = vqrshrun_high_n_s32::<7>(vqrshrun_n_s32::<7>(low), high);
                let mut v = vminq_u16(v, vdupq_n_u16(f.max as u16));
                if average {
                    v = vrhaddq_u16(v, vld1q_u16(to));
                }
                vst1q_u16(to, v);
            });
        }
    }
}
