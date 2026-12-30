//! The building blocks for lf_simd.rs with NEON: sixteen 16-bit numbers as two
//! registers of eight. Everything that reads or writes pixels goes through
//! slices, so that a wrong length causes a panic.
use super::super::super::plane::{Pixel, same, same_mut};
use std::arch::aarch64::*;

/// A half: eight numbers.
pub type H = int16x8_t;

/// Sixteen 16-bit numbers: the first eight and the last eight.
#[derive(Clone, Copy)]
pub struct W(H, H);

#[inline]
#[target_feature(enable = "neon")]
pub fn splat(value: i16) -> W {
    let half = vdupq_n_s16(value);
    W(half, half)
}

#[inline]
#[target_feature(enable = "neon")]
pub fn zero() -> W {
    splat(0)
}

#[inline]
#[target_feature(enable = "neon")]
pub fn zero_h() -> H {
    vdupq_n_s16(0)
}

/// One number for each quarter: four lines in a row get the same.
#[inline]
#[target_feature(enable = "neon")]
pub fn units(values: [i16; 4]) -> W {
    W(
        vcombine_s16(vdup_n_s16(values[0]), vdup_n_s16(values[1])),
        vcombine_s16(vdup_n_s16(values[2]), vdup_n_s16(values[3])),
    )
}

#[inline]
#[target_feature(enable = "neon")]
pub fn add(a: W, b: W) -> W {
    W(vaddq_s16(a.0, b.0), vaddq_s16(a.1, b.1))
}

#[inline]
#[target_feature(enable = "neon")]
pub fn sub(a: W, b: W) -> W {
    W(vsubq_s16(a.0, b.0), vsubq_s16(a.1, b.1))
}

/// |a - b| for numbers below 32768.
#[inline]
#[target_feature(enable = "neon")]
pub fn absd(a: W, b: W) -> W {
    W(vabdq_s16(a.0, b.0), vabdq_s16(a.1, b.1))
}

/// The smallest, signed.
#[inline]
#[target_feature(enable = "neon")]
pub fn min(a: W, b: W) -> W {
    W(vminq_s16(a.0, b.0), vminq_s16(a.1, b.1))
}

/// The largest, signed.
#[inline]
#[target_feature(enable = "neon")]
pub fn max(a: W, b: W) -> W {
    W(vmaxq_s16(a.0, b.0), vmaxq_s16(a.1, b.1))
}

/// Ones in all bits where a > b, signed.
#[inline]
#[target_feature(enable = "neon")]
pub fn gt(a: W, b: W) -> W {
    W(vreinterpretq_s16_u16(vcgtq_s16(a.0, b.0)), vreinterpretq_s16_u16(vcgtq_s16(a.1, b.1)))
}

#[inline]
#[target_feature(enable = "neon")]
pub fn and(a: W, b: W) -> W {
    W(vandq_s16(a.0, b.0), vandq_s16(a.1, b.1))
}

#[inline]
#[target_feature(enable = "neon")]
pub fn or(a: W, b: W) -> W {
    W(vorrq_s16(a.0, b.0), vorrq_s16(a.1, b.1))
}

/// b where the mask is zero, otherwise zero.
#[inline]
#[target_feature(enable = "neon")]
pub fn andnot(mask: W, b: W) -> W {
    W(vbicq_s16(b.0, mask.0), vbicq_s16(b.1, mask.1))
}

/// a where the mask is set, otherwise b.
#[inline]
#[target_feature(enable = "neon")]
pub fn select(mask: W, a: W, b: W) -> W {
    W(vbslq_s16(vreinterpretq_u16_s16(mask.0), a.0, b.0), vbslq_s16(vreinterpretq_u16_s16(mask.1), a.1, b.1))
}

/// Unsigned right shift.
#[inline]
#[target_feature(enable = "neon")]
pub fn shr<const N: i32>(a: W) -> W {
    let half = |h: H| vreinterpretq_s16_u16(vshrq_n_u16::<N>(vreinterpretq_u16_s16(h)));
    W(half(a.0), half(a.1))
}

/// Signed right shift.
#[inline]
#[target_feature(enable = "neon")]
pub fn sar<const N: i32>(a: W) -> W {
    W(vshrq_n_s16::<N>(a.0), vshrq_n_s16::<N>(a.1))
}

/// Whether any bit is set.
#[inline]
#[target_feature(enable = "neon")]
pub fn any(mask: W) -> bool {
    vmaxvq_u16(vreinterpretq_u16_s16(vorrq_s16(mask.0, mask.1))) != 0
}

/// Alternating numbers from a and b, within each half: first the four low ones, then the
/// four high ones.
#[inline]
#[target_feature(enable = "neon")]
pub fn zip16(a: W, b: W) -> (W, W) {
    (W(vzip1q_s16(a.0, b.0), vzip1q_s16(a.1, b.1)), W(vzip2q_s16(a.0, b.0), vzip2q_s16(a.1, b.1)))
}

/// Like `zip16` with two numbers at a time.
#[inline]
#[target_feature(enable = "neon")]
pub fn zip32(a: W, b: W) -> (W, W) {
    let pairs = |h: H| vreinterpretq_s32_s16(h);
    let lo = |a: H, b: H| vreinterpretq_s16_s32(vzip1q_s32(pairs(a), pairs(b)));
    let hi = |a: H, b: H| vreinterpretq_s16_s32(vzip2q_s32(pairs(a), pairs(b)));
    (W(lo(a.0, b.0), lo(a.1, b.1)), W(hi(a.0, b.0), hi(a.1, b.1)))
}

/// Like `zip16` with four numbers at a time.
#[inline]
#[target_feature(enable = "neon")]
pub fn zip64(a: W, b: W) -> (W, W) {
    let fours = |h: H| vreinterpretq_s64_s16(h);
    let lo = |a: H, b: H| vreinterpretq_s16_s64(vzip1q_s64(fours(a), fours(b)));
    let hi = |a: H, b: H| vreinterpretq_s16_s64(vzip2q_s64(fours(a), fours(b)));
    (W(lo(a.0, b.0), lo(a.1, b.1)), W(hi(a.0, b.0), hi(a.1, b.1)))
}

/// The low halves of a and b.
#[inline]
#[target_feature(enable = "neon")]
pub fn lo_lo(a: W, b: W) -> W {
    W(a.0, b.0)
}

/// The high halves of a and b.
#[inline]
#[target_feature(enable = "neon")]
pub fn hi_hi(a: W, b: W) -> W {
    W(a.1, b.1)
}

#[inline]
#[target_feature(enable = "neon")]
pub fn join(lo: H, hi: H) -> W {
    W(lo, hi)
}

/// Eight numbers from the start of the slice.
#[inline]
#[target_feature(enable = "neon")]
fn load_words(words: &[u16]) -> H {
    let words = &words[..8];
    // SAFETY: the slice has eight numbers of two bytes.
    vreinterpretq_s16_u16(unsafe { vld1q_u16(words.as_ptr()) })
}

/// Eight numbers to the start of the slice.
#[inline]
#[target_feature(enable = "neon")]
fn store_words(words: &mut [u16], value: H) {
    let words = &mut words[..8];
    // SAFETY: the slice has eight numbers of two bytes.
    unsafe { vst1q_u16(words.as_mut_ptr(), vreinterpretq_u16_s16(value)) }
}

/// Eight pixels as eight numbers.
#[inline]
#[target_feature(enable = "neon")]
pub fn load8<P: Pixel>(row: &[P]) -> H {
    let row = &row[..8];
    if let Some(bytes) = same::<P, u8>(row) {
        // SAFETY: the slice has eight bytes.
        vreinterpretq_s16_u16(vmovl_u8(unsafe { vld1_u8(bytes.as_ptr()) }))
    } else if let Some(words) = same::<P, u16>(row) {
        load_words(words)
    } else {
        let mut words = [0u16; 8];
        for (word, pixel) in words.iter_mut().zip(row) {
            *word = pixel.to_i32() as u16;
        }
        load_words(&words)
    }
}

/// Sixteen pixels as sixteen numbers.
#[inline]
#[target_feature(enable = "neon")]
pub fn load16<P: Pixel>(row: &[P]) -> W {
    let row = &row[..16];
    if let Some(bytes) = same::<P, u8>(row) {
        // SAFETY: the slice has sixteen bytes.
        let all = unsafe { vld1q_u8(bytes.as_ptr()) };
        W(vreinterpretq_s16_u16(vmovl_u8(vget_low_u8(all))), vreinterpretq_s16_u16(vmovl_high_u8(all)))
    } else {
        W(load8(&row[..8]), load8(&row[8..]))
    }
}

/// Eight numbers as eight pixels. The numbers must fit in the pixel.
#[inline]
#[target_feature(enable = "neon")]
fn store8<P: Pixel>(row: &mut [P], value: H) {
    let row = &mut row[..8];
    if let Some(bytes) = same_mut::<P, u8>(row) {
        // SAFETY: the slice has eight bytes.
        unsafe { vst1_u8(bytes.as_mut_ptr(), vmovn_u16(vreinterpretq_u16_s16(value))) }
    } else if let Some(words) = same_mut::<P, u16>(row) {
        store_words(words, value)
    } else {
        let mut words = [0u16; 8];
        store_words(&mut words, value);
        for (pixel, word) in row.iter_mut().zip(words) {
            *pixel = P::from_i32(i32::from(word));
        }
    }
}

/// Sixteen numbers as sixteen pixels. The numbers must fit in the pixel.
#[inline]
#[target_feature(enable = "neon")]
pub fn store16<P: Pixel>(row: &mut [P], value: W) {
    let row = &mut row[..16];
    if let Some(bytes) = same_mut::<P, u8>(row) {
        let packed = vcombine_u8(vmovn_u16(vreinterpretq_u16_s16(value.0)), vmovn_u16(vreinterpretq_u16_s16(value.1)));
        // SAFETY: the slice has sixteen bytes.
        unsafe { vst1q_u8(bytes.as_mut_ptr(), packed) }
    } else {
        let (lo, hi) = row.split_at_mut(8);
        store8(lo, value.0);
        store8(hi, value.1);
    }
}

/// The preparation for `store_lo` and `store_hi`. Here they do everything themselves.
#[inline]
#[target_feature(enable = "neon")]
pub fn narrow<P: Pixel>(value: W) -> W {
    value
}

/// Eight pixels from the low half of what `narrow` gave.
#[inline]
#[target_feature(enable = "neon")]
pub fn store_lo<P: Pixel>(row: &mut [P], packed: W) {
    store8(row, packed.0);
}

/// Eight pixels from the high half of what `narrow` gave.
#[inline]
#[target_feature(enable = "neon")]
pub fn store_hi<P: Pixel>(row: &mut [P], packed: W) {
    store8(row, packed.1);
}
