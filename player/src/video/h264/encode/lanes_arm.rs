//! What the encoder computes with beyond what is in the decoder's neon.rs. NEON is part of
//! aarch64, see SAFETY there.
pub use crate::video::h264::decode::neon::{Bytes, Wide, centre};
use std::arch::aarch64::*;

/// Eight sums of differences, enough for sixteen rows.
#[derive(Clone, Copy)]
pub struct Sum(uint16x8_t);

impl Sum {
    #[inline(always)]
    pub fn zero() -> Sum {
        Sum(unsafe { vdupq_n_u16(0) })
    }

    #[inline(always)]
    pub fn sad(self, a: Row, b: Row) -> Sum {
        Sum(unsafe { vpadalq_u8(self.0, vabdq_u8(a.0, b.0)) })
    }

    #[inline(always)]
    pub fn all(self) -> u32 {
        unsafe { vaddlvq_u16(self.0) }
    }
}

/// Sixteen bytes.
#[derive(Clone, Copy)]
pub struct Row(uint8x16_t);

impl Row {
    #[inline(always)]
    pub fn load(s: &[u8]) -> Row {
        let s: &[u8; 16] = s[..16].try_into().unwrap();
        // SAFETY: sixteen bytes are readable.
        Row(unsafe { vld1q_u8(s.as_ptr()) })
    }

    #[inline(always)]
    pub fn store(self, d: &mut [u8]) {
        let d: &mut [u8; 16] = (&mut d[..16]).try_into().unwrap();
        // SAFETY: sixteen bytes are writable.
        unsafe { vst1q_u8(d.as_mut_ptr(), self.0) }
    }

    #[inline(always)]
    pub fn join(low: Bytes, high: Bytes) -> Row {
        Row(unsafe { vcombine_u8(low.0, high.0) })
    }

    #[inline(always)]
    pub fn halves(self) -> [Wide; 2] {
        unsafe { [Bytes(vget_low_u8(self.0)).wide(), Bytes(vget_high_u8(self.0)).wide()] }
    }

    #[inline(always)]
    pub fn avg(self, other: Row) -> Row {
        Row(unsafe { vrhaddq_u8(self.0, other.0) })
    }
}

impl Wide {
    #[inline(always)]
    pub fn load(s: &[i16]) -> Wide {
        let s: &[i16; 8] = s[..8].try_into().unwrap();
        // SAFETY: eight numbers are readable.
        Wide(unsafe { vld1q_s16(s.as_ptr()) })
    }

    #[inline(always)]
    pub fn store(self, d: &mut [i16]) {
        let d: &mut [i16; 8] = (&mut d[..8]).try_into().unwrap();
        // SAFETY: eight numbers are writable.
        unsafe { vst1q_s16(d.as_mut_ptr(), self.0) }
    }

    #[inline(always)]
    pub fn abs(self) -> Wide {
        Wide(unsafe { vabsq_s16(self.0) })
    }

    /// The high sixteen bits of the product, unsigned.
    #[inline(always)]
    pub fn high(self, other: Wide) -> Wide {
        unsafe {
            let (a, b) = (vreinterpretq_u16_s16(self.0), vreinterpretq_u16_s16(other.0));
            let (low, high) = (vmull_u16(vget_low_u16(a), vget_low_u16(b)), vmull_high_u16(a, b));
            Wide(vreinterpretq_s16_u16(vuzp2q_u16(vreinterpretq_u16_u32(low), vreinterpretq_u16_u32(high))))
        }
    }

    /// Unsigned shift down, by a count that is not known in advance.
    #[inline(always)]
    pub fn down(self, count: u32) -> Wide {
        Wide(unsafe { vreinterpretq_s16_u16(vshlq_u16(vreinterpretq_u16_s16(self.0), vdupq_n_s16(-(count as i16)))) })
    }

    /// With the sign of `of`.
    #[inline(always)]
    pub fn signed(self, of: Wide) -> Wide {
        unsafe {
            let s = vshrq_n_s16::<15>(of.0);
            Wide(vsubq_s16(veorq_s16(self.0, s), s))
        }
    }

    #[inline(always)]
    pub fn or(self, other: Wide) -> Wide {
        Wide(unsafe { vorrq_s16(self.0, other.0) })
    }

    /// Is there anything other than zero in the first four numbers, and in the last four?
    #[inline(always)]
    pub fn filled(self) -> [bool; 2] {
        unsafe {
            let v = vreinterpretq_u64_s16(self.0);
            [vgetq_lane_u64::<0>(v) != 0, vgetq_lane_u64::<1>(v) != 0]
        }
    }

    /// The products, summed.
    #[inline(always)]
    pub fn dot(self, other: Wide) -> i32 {
        unsafe { vaddvq_s32(vmlal_high_s16(vmull_s16(vget_low_s16(self.0), vget_low_s16(other.0)), self.0, other.0)) }
    }
}

/// Two 4x4 blocks next to each other: the rows of each become columns.
#[inline(always)]
pub fn turn4(r: [Wide; 4]) -> [Wide; 4] {
    unsafe {
        let pair = |a: Wide, b: Wide| (vreinterpretq_s32_s16(vtrn1q_s16(a.0, b.0)), vreinterpretq_s32_s16(vtrn2q_s16(a.0, b.0)));
        let ((a, b), (c, d)) = (pair(r[0], r[1]), pair(r[2], r[3]));
        [vtrn1q_s32(a, c), vtrn1q_s32(b, d), vtrn2q_s32(a, c), vtrn2q_s32(b, d)].map(|v| Wide(vreinterpretq_s16_s32(v)))
    }
}

/// Eight rows become eight columns.
#[inline(always)]
pub fn turn8(r: [Wide; 8]) -> [Wide; 8] {
    let ([a0, a1, a2, a3], [b0, b1, b2, b3]) = (turn4([r[0], r[1], r[2], r[3]]), turn4([r[4], r[5], r[6], r[7]]));
    let low = |a: Wide, b: Wide| Wide(unsafe { vcombine_s16(vget_low_s16(a.0), vget_low_s16(b.0)) });
    let high = |a: Wide, b: Wide| Wide(unsafe { vcombine_s16(vget_high_s16(a.0), vget_high_s16(b.0)) });
    [low(a0, b0), low(a1, b1), low(a2, b2), low(a3, b3), high(a0, b0), high(a1, b1), high(a2, b2), high(a3, b3)]
}
