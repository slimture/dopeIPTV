//! Vertical edges in eight bits with NEON: the 8x8 square is transposed as bytes,
//! before the numbers are widened and after they have been narrowed. That is half as
//! many registers to shuffle as with sixteen bits.
use std::arch::aarch64::*;

/// Transposes 64 bytes, eight rows in four registers. Each round interleaves
/// the two halves, and moves the top bit of the number to the bottom. After three rounds
/// row and column have changed places.
#[inline(always)]
unsafe fn turn(mut rows: [uint8x16_t; 4]) -> [uint8x16_t; 4] {
    for _ in 0..3 {
        let [a, b, c, d] = rows;
        // SAFETY: all processors with aarch64 have NEON.
        rows = unsafe { [vzip1q_u8(a, c), vzip2q_u8(a, c), vzip1q_u8(b, d), vzip2q_u8(b, d)] };
    }
    rows
}

/// Eight pixels from eight rows. The answer is the columns, in sixteen bits.
///
/// # Safety
/// Eight bytes must be readable from `from` on each of eight rows.
#[inline(always)]
pub(super) unsafe fn columns(from: *const u8, stride: usize) -> [[i16; 8]; 8] {
    let mut out = [[0i16; 8]; 8];
    // SAFETY: guaranteed by the caller.
    unsafe {
        let pair = |y: usize| {
            let low = vld1q_dup_u64(from.add(y * stride).cast());
            vreinterpretq_u8_u64(vld1q_lane_u64::<1>(from.add((y + 1) * stride).cast(), low))
        };
        for (out, both) in out.chunks_exact_mut(2).zip(turn([pair(0), pair(2), pair(4), pair(6)])) {
            vst1q_s16(out[0].as_mut_ptr(), vreinterpretq_s16_u16(vmovl_u8(vget_low_u8(both))));
            vst1q_s16(out[1].as_mut_ptr(), vreinterpretq_s16_u16(vmovl_high_u8(both)));
        }
    }
    out
}

/// The reverse: writes back the columns. The numbers must fit in a byte.
///
/// # Safety
/// Like `columns`, for writing.
#[inline(always)]
pub(super) unsafe fn put_columns(columns: &[[i16; 8]; 8], to: *mut u8, stride: usize) {
    // SAFETY: guaranteed by the caller.
    unsafe {
        let pair = |x: usize| {
            let (a, b) = (vld1q_s16(columns[x].as_ptr()), vld1q_s16(columns[x + 1].as_ptr()));
            vuzp1q_u8(vreinterpretq_u8_s16(a), vreinterpretq_u8_s16(b))
        };
        for (y, both) in turn([pair(0), pair(2), pair(4), pair(6)]).into_iter().enumerate() {
            let both = vreinterpretq_u64_u8(both);
            vst1q_lane_u64::<0>(to.add(2 * y * stride).cast(), both);
            vst1q_lane_u64::<1>(to.add((2 * y + 1) * stride).cast(), both);
        }
    }
}
