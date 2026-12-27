//! SAO i åtta bitar med NEON: sexton punkter i taget, som byte hela vägen.
//! Tillägget slås upp i en tabell och läggs på med en instruktion som själv
//! stannar vid 0 och 255.
use super::sao::{Kind, SIDE};
use std::arch::aarch64::*;

/// Tillägg för ett träd om `w` gånger `h` punkter, från `source` (med `SIDE`
/// mellan raderna och en punkt runt om) till `to`. `offsets` är tillägget för
/// varje edgeIdx från 0, eller för de fyra banden.
pub(super) fn shift(to: &mut [u8], stride: usize, [w, h]: [usize; 2], source: &[u8], kind: Kind, offsets: [i8; 8]) {
    assert!((1..=64).contains(&w) && (1..=64).contains(&h) && w <= stride && (h - 1) * stride + w <= to.len());
    assert!(source.len() == SIDE * SIDE);
    // SAFETY: alla processorer med aarch64 har NEON. Rutan i bilden är prövad
    // ovan. En rad i `source` läses från plats 1 och högst 64 punkter framåt,
    // uppräknat till sexton, och det finns en rad före och en efter.
    unsafe {
        let from = source.as_ptr().add(SIDE + 1);
        match kind {
            Kind::Band(first) => {
                // Bandet är de fem översta bitarna i punkten.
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
                    // En jämförelse som stämmer är -1.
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
/// Rutan ska finnas i `to`, och `each` får läsa sexton punkter från var
/// sextonde plats i raderna från `from`, eller de sexton sista.
#[inline(always)]
unsafe fn rows(to: &mut [u8], stride: usize, w: usize, h: usize, from: *const u8, each: impl Fn(*const u8) -> uint8x16_t) {
    let to = to.as_mut_ptr();
    for j in 0..h {
        // SAFETY: lovat av den som anropar.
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
                // De sista sexton. Några görs två gånger, men `source` ändras inte.
                vst1q_u8(to.add(w - 16), each(from.add(w - 16)));
            }
        }
    }
}
