//! What the encoder's lanes.rs computes with, for aarch64: eight numbers at a time with NEON.
use std::arch::aarch64::*;
use std::ops::{Add, BitAnd, Sub};

// SAFETY, for the whole file: NEON is part of aarch64, and that is checked
// here. The instructions may therefore be used without asking the processor.
// Where something more is required, it is stated at that place.
const _: () = assert!(cfg!(target_feature = "neon"));

/// Eight bytes.
#[derive(Clone, Copy)]
pub struct Bytes(pub uint8x8_t);

/// Eight numbers of sixteen bits.
#[derive(Clone, Copy)]
pub struct Wide(pub int16x8_t);

impl Bytes {
    #[inline(always)]
    pub fn load(s: &[u8]) -> Bytes {
        let s: &[u8; 8] = s[..8].try_into().unwrap();
        // SAFETY: eight bytes are readable.
        Bytes(unsafe { vld1_u8(s.as_ptr()) })
    }

    /// Four bytes, and zeros after them.
    #[inline(always)]
    pub fn load4(s: &[u8]) -> Bytes {
        let mut all = [0; 8];
        all[..4].copy_from_slice(&s[..4]);
        Bytes::load(&all)
    }

    #[inline(always)]
    pub fn store(self, d: &mut [u8]) {
        let d: &mut [u8; 8] = (&mut d[..8]).try_into().unwrap();
        // SAFETY: eight bytes are writable.
        unsafe { vst1_u8(d.as_mut_ptr(), self.0) }
    }

    #[inline(always)]
    pub fn store4(self, d: &mut [u8]) {
        let mut all = [0; 8];
        self.store(&mut all);
        d[..4].copy_from_slice(&all[..4]);
    }

    /// (a + b + 1) >> 1.
    #[inline(always)]
    pub fn avg(self, other: Bytes) -> Bytes {
        Bytes(unsafe { vrhadd_u8(self.0, other.0) })
    }

    #[inline(always)]
    pub fn wide(self) -> Wide {
        Wide(unsafe { vreinterpretq_s16_u16(vmovl_u8(self.0)) })
    }
}

impl Wide {
    #[inline(always)]
    pub fn zero() -> Wide {
        Wide::splat(0)
    }

    #[inline(always)]
    pub fn splat(v: i16) -> Wide {
        Wide(unsafe { vdupq_n_s16(v) })
    }

    #[inline(always)]
    pub fn shl<const N: i32>(self) -> Wide {
        Wide(unsafe { vshlq_n_s16::<N>(self.0) })
    }

    /// Signed.
    #[inline(always)]
    pub fn shr<const N: i32>(self) -> Wide {
        Wide(unsafe { vshrq_n_s16::<N>(self.0) })
    }

    /// The low sixteen bits of the product.
    #[inline(always)]
    pub fn mul(self, other: Wide) -> Wide {
        Wide(unsafe { vmulq_s16(self.0, other.0) })
    }

    /// Clip1 for eight bits.
    #[inline(always)]
    pub fn bytes(self) -> Bytes {
        Bytes(unsafe { vqmovun_s16(self.0) })
    }
}

impl Add for Wide {
    type Output = Wide;

    #[inline(always)]
    fn add(self, other: Wide) -> Wide {
        Wide(unsafe { vaddq_s16(self.0, other.0) })
    }
}

impl Sub for Wide {
    type Output = Wide;

    #[inline(always)]
    fn sub(self, other: Wide) -> Wide {
        Wide(unsafe { vsubq_s16(self.0, other.0) })
    }
}

impl BitAnd for Wide {
    type Output = Wide;

    #[inline(always)]
    fn bitand(self, other: Wide) -> Wide {
        Wide(unsafe { vandq_s16(self.0, other.0) })
    }
}

/// j from six rows of b1 (8-245 and 8-247): 1, -5, 20, 20, -5, 1 in 32
/// bits, and then Clip1((v + 512) >> 10).
#[inline(always)]
pub fn centre(rows: [Wide; 6]) -> Bytes {
    let (outer, near, mid) = ((rows[0] + rows[5]).0, (rows[1] + rows[4]).0, (rows[2] + rows[3]).0);
    unsafe {
        // Four numbers at a time. The shift rounds and lets nothing below 0 through.
        let half = |outer: int16x4_t, near: int16x4_t, mid: int16x4_t| vqrshrun_n_s32::<10>(vmlal_n_s16(vmlsl_n_s16(vmovl_s16(outer), near, 5), mid, 20));
        let low = half(vget_low_s16(outer), vget_low_s16(near), vget_low_s16(mid));
        let high = half(vget_high_s16(outer), vget_high_s16(near), vget_high_s16(mid));
        Bytes(vqmovn_u16(vcombine_u16(low, high)))
    }
}
