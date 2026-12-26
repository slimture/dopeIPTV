//! Det som flera av kärnorna för aarch64 har gemensamt.
use std::arch::aarch64::*;

/// `sum` plus de åtta övre talen i `a` gånger dem i `b`: `vmlal_high_s8`,
/// skriven som instruktionen. Är `b` lika i en hel slinga lägger kompilatorn
/// annars dess övre halva i ett eget register utanför slingan, och behöver då
/// en flytt till av `a` för varje gångring.
#[target_feature(enable = "neon")]
#[inline]
pub(super) fn mlal_high_s8(mut sum: int16x8_t, a: int8x16_t, b: int8x16_t) -> int16x8_t {
    // SAFETY: NEON finns, och instruktionen rör bara de tre registren.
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
                // Ofta ett ytterläge.
                *byte = if seed >> 60 < 4 { [0x80, 0x7f, 0xff, 0][(seed >> 40) as usize % 4] } else { (seed >> 32) as u8 };
            }
            // SAFETY: NEON finns på alla aarch64, och fältet är 48 byte.
            let same = unsafe {
                let at = |i: usize| vld1q_s8(bytes.as_ptr().add(16 * i).cast());
                let (sum, a, b) = (vreinterpretq_s16_s8(at(0)), at(1), at(2));
                vminvq_u16(vceqq_s16(mlal_high_s8(sum, a, b), vmlal_high_s8(sum, a, b)))
            };
            assert_eq!(same, u16::MAX, "varv {round}");
        }
    }
}
