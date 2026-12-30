//! What several of the aarch64 kernels have in common.
use std::arch::aarch64::*;

/// `sum` plus the upper eight numbers in `a` times those in `b`: `vmlal_high_s8`,
/// written as the instruction. If `b` is the same throughout a loop, the compiler
/// otherwise puts its upper half in a register of its own outside the loop, and then
/// needs one more move of `a` for each multiplication.
#[target_feature(enable = "neon")]
#[inline]
pub(super) fn mlal_high_s8(mut sum: int16x8_t, a: int8x16_t, b: int8x16_t) -> int16x8_t {
    // SAFETY: NEON exists, and the instruction touches only the three registers.
    unsafe {
        std::arch::asm!(
            "smlal2 {sum:v}.8h, {a:v}.16b, {b:v}.16b",
            sum = inout(vreg) sum,
            a = in(vreg) a,
            b = in(vreg) b,
            options(pure, nomem, nostack, preserves_flags),
        );
    }
    sum
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn instruktionen_ar_som_den_i_biblioteket() {
        let mut seed = 0x2545_f491_4f6c_dd1du64;
        for round in 0..2000 {
            let mut bytes = [0u8; 48];
            for byte in &mut bytes {
                seed ^= seed << 13;
                seed ^= seed >> 7;
                seed ^= seed << 17;
                // Often an extreme value.
                *byte = if seed >> 60 < 4 { [0x80, 0x7f, 0xff, 0][(seed >> 40) as usize % 4] } else { (seed >> 32) as u8 };
            }
            // SAFETY: NEON exists on all aarch64, and the array is 48 bytes.
            let same = unsafe {
                let at = |i: usize| vld1q_s8(bytes.as_ptr().add(16 * i).cast());
                let (sum, a, b) = (vreinterpretq_s16_s8(at(0)), at(1), at(2));
                vminvq_u16(vceqq_s16(mlal_high_s8(sum, a, b), vmlal_high_s8(sum, a, b)))
            };
            assert_eq!(same, u16::MAX, "varv {round}");
        }
    }
}
