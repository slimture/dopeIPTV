//! The horizontal upscaling (7.16) for aarch64 with NEON. Gives the same numbers as the
//! plain code in `superres`, which is the model for it, for all values. Every load
//! and store goes through an array of the right length.
use std::arch::aarch64::*;

use super::super::consts::*;
use super::super::plane::{Pixel, same, same_mut};
use super::super::tables::UPSCALE_FILTER;

/// Like `upscale_row_plain`, eight pixels at a time. Pixels at the edges of the row,
/// those left over and pixels of other kinds take the plain path.
#[target_feature(enable = "neon")]
pub(super) fn upscale_row<P: Pixel>(src: &[P], dst: &mut [P], src_x: i64, step_x: i64, pixel_max: i32) {
    if let Some(src) = same::<P, u8>(src) {
        if let Some(dst) = same_mut::<P, u8>(dst) {
            // SAFETY: the array is 8 bytes.
            let load = |from: &[u8; 8]| vreinterpretq_s16_u16(vmovl_u8(unsafe { vld1_u8(from.as_ptr()) }));
            let store = |to: &mut [u8; 8], value: uint16x8_t| {
                // The plain code takes the low eight bits, whatever the value is.
                // SAFETY: the array is 8 bytes.
                unsafe { vst1_u8(to.as_mut_ptr(), vmovn_u16(value)) }
            };
            return upscale_with(src, dst, src_x, step_x, pixel_max, 0, load, store);
        }
    } else if let Some(src) = same::<P, u16>(src) {
        if let Some(dst) = same_mut::<P, u16>(dst) {
            let load = |from: &[u16; 8]| {
                // SAFETY: the array is 16 bytes.
                let px = unsafe { vld1q_u16(from.as_ptr()) };
                // It must be possible to multiply the numbers as signed: 32768 is subtracted here.
                vreinterpretq_s16_u16(veorq_u16(px, vdupq_n_u16(1 << 15)))
            };
            let store = |to: &mut [u16; 8], value: uint16x8_t| {
                // SAFETY: the array is 16 bytes.
                unsafe { vst1q_u16(to.as_mut_ptr(), value) }
            };
            // The numbers of each filter sum to 128: that is how much too small each sum becomes.
            return upscale_with(src, dst, src_x, step_x, pixel_max, 128 << 15, load, store);
        }
    }
    super::upscale_row_plain(src, dst, src_x, step_x, pixel_max)
}

/// `load` gives the eight pixels of a window as 16-bit numbers, and `bias` is
/// what must be added to each sum for what `load` has subtracted.
/// `store` writes eight 16-bit numbers as pixels.
#[target_feature(enable = "neon")]
#[inline]
#[allow(clippy::too_many_arguments)]
fn upscale_with<T: Pixel>(
    src: &[T],
    dst: &mut [T],
    mut src_x: i64,
    step_x: i64,
    pixel_max: i32,
    bias: i32,
    load: impl Fn(&[T; 8]) -> int16x8_t,
    store: impl Fn(&mut [T; 8], uint16x8_t),
) {
    // The window and the filter for the pixel at `x`, if the whole window lies in the row.
    let window = |x: i64| -> Option<(&[T; 8], &[i16; 8])> {
        let first = usize::try_from((x >> SUPERRES_SCALE_BITS) - i64::from(SUPERRES_FILTER_OFFSET)).ok()?;
        let filter = &UPSCALE_FILTER[((x & i64::from(SUPERRES_SCALE_MASK)) >> SUPERRES_EXTRA_BITS) as usize];
        Some((src.get(first..)?.first_chunk()?, filter))
    };
    let bias = vdupq_n_s32(bias);
    let max = vdupq_n_u16(pixel_max as u16);
    let (chunks, rest) = dst.as_chunks_mut::<8>();
    for out in chunks {
        let at = |j: i64| window(src_x + j * step_x);
        let all = (|| Some([at(0)?, at(1)?, at(2)?, at(3)?, at(4)?, at(5)?, at(6)?, at(7)?]))();
        if let Some(w) = all {
            // The eight products of a pixel, added up to four partial sums.
            let products = |j: usize| {
                // SAFETY: the array is 16 bytes.
                let (px, taps) = (load(w[j].0), unsafe { vld1q_s16(w[j].1.as_ptr()) });
                vmlal_high_s16(vmull_s16(vget_low_s16(px), vget_low_s16(taps)), px, taps)
            };
            // The partial sums are added two by two: the sums of four pixels in order.
            let four = |j: usize| {
                let sums = vpaddq_s32(vpaddq_s32(products(j), products(j + 1)), vpaddq_s32(products(j + 2), products(j + 3)));
                // Round2( sum, FILTER_BITS ), and nothing below zero.
                vqrshrun_n_s32::<FILTER_BITS>(vaddq_s32(sums, bias))
            };
            store(out, vminq_u16(vcombine_u16(four(0), four(4)), max));
        } else {
            super::upscale_row_plain(src, out, src_x, step_x, pixel_max);
        }
        src_x += 8 * step_x;
    }
    super::upscale_row_plain(src, rest, src_x, step_x, pixel_max);
}
