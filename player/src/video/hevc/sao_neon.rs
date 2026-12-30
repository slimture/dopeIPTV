//! SAO in eight bits with NEON: sixteen pixels at a time, as bytes all the way. The offset is
//! looked up in a table and added with an instruction that itself stops at 0 and 255.
use super::sao::{Kind, SIDE};
use std::arch::aarch64::*;

/// Offsets for a CTU of `w` by `h` pixels, from `source` (with `SIDE` between the rows and one
/// pixel around it) to `to`. `offsets` is the offset for each edgeIdx from 0, or for the four
/// bands.
pub(super) fn shift(to: &mut [u8], stride: usize, [w, h]: [usize; 2], source: &[u8], kind: Kind, offsets: [i8; 8]) {
    assert!((1..=64).contains(&w) && (1..=64).contains(&h) && w <= stride && (h - 1) * stride + w <= to.len());
    assert!(source.len() == SIDE * SIDE);
    // SAFETY: all aarch64 processors have NEON. The area in the picture is checked above. A row in
    // `source` is read from position 1 and at most 64 pixels onwards, rounded up to sixteen, and
    // there is one row before and one after.
    unsafe {
        let from = source.as_ptr().add(SIDE + 1);
        match kind {
            Kind::Band(first) => {
                // The band is the top five bits of the pixel.
                let mut table = [0i8; 32];
                for (k, &offset) in offsets[..4].iter().enumerate() {
                    table[(first + k) & 31] = offset;
                }
                let table = vld1q_s8_x2(table.as_ptr());
                rows(to, stride, w, h, from, |from| {
                    let value = vld1q_u8(from);
                    vsqaddq_u8(value, vqtbl2q_s8(table, vshrq_n_u8::<3>(value)))
                });
            }
            Kind::Edge(steps) => {
                assert!(steps.iter().all(|step| step.unsigned_abs() <= SIDE + 1));
                let table = vcombine_s8(vld1_s8(offsets.as_ptr()), vdup_n_s8(0));
                rows(to, stride, w, h, from, |from| {
                    let (value, a, b) = (vld1q_u8(from), vld1q_u8(from.offset(steps[0])), vld1q_u8(from.offset(steps[1])));
                    // A comparison that holds is -1.
                    let under = vaddq_u8(vcgtq_u8(a, value), vcgtq_u8(b, value));
                    let over = vaddq_u8(vcgtq_u8(value, a), vcgtq_u8(value, b));
                    let index = vaddq_u8(vsubq_u8(under, over), vdupq_n_u8(2));
                    vsqaddq_u8(value, vqtbl1q_s8(table, index))
                });
            }
        }
    }
}

/// # Safety
/// The area must exist in `to`, and `each` may read sixteen pixels from every sixteenth
/// position in the rows from `from`, or the last sixteen.
#[inline(always)]
unsafe fn rows(to: &mut [u8], stride: usize, w: usize, h: usize, from: *const u8, each: impl Fn(*const u8) -> uint8x16_t) {
    let to = to.as_mut_ptr();
    for j in 0..h {
        // SAFETY: guaranteed by the caller.
        unsafe {
            let (from, to) = (from.add(j * SIDE), to.add(j * stride));
            if w < 16 {
                let mut dots = [0u8; 16];
                vst1q_u8(dots.as_mut_ptr(), each(from));
                to.copy_from_nonoverlapping(dots.as_ptr(), w);
                continue;
            }
            let mut i = 0;
            while i + 16 <= w {
                vst1q_u8(to.add(i), each(from.add(i)));
                i += 16;
            }
            if i < w {
                // The last sixteen. Some are done twice, but `source` does not change.
                vst1q_u8(to.add(w - 16), each(from.add(w - 16)));
            }
        }
    }
}
