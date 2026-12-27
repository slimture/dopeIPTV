//! Lodräta kanter i åtta bitar med NEON: rutan om 8x8 spegelvänds som byte,
//! innan talen breddas och efter att de har smalnats av. Det är hälften så
//! många register att flytta om som med sexton bitar.
use std::arch::aarch64::*;

/// Spegelvänder 64 byte, åtta rader i fyra register. Varje varv flätar ihop
/// de två halvorna, och flyttar numrets översta bit längst ner. Efter tre varv
/// har rad och kolumn bytt plats.
#[inline(always)]
unsafe fn turn(mut rows: [uint8x16_t; 4]) -> [uint8x16_t; 4] {
    for _ in 0..3 {
        let [a, b, c, d] = rows;
        // SAFETY: alla processorer med aarch64 har NEON.
        rows = unsafe { [vzip1q_u8(a, c), vzip2q_u8(a, c), vzip1q_u8(b, d), vzip2q_u8(b, d)] };
    }
    rows
}

/// Åtta punkter ur åtta rader. Svaret är kolumnerna, i sexton bitar.
///
/// # Safety
/// Åtta byte ska gå att läsa från `from` på var och en av åtta rader.
#[inline(always)]
pub(super) unsafe fn columns(from: *const u8, stride: usize) -> [[i16; 8]; 8] {
    let mut out = [[0i16; 8]; 8];
    // SAFETY: lovat av den som anropar.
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

/// Tvärtom: skriver tillbaka kolumnerna. Talen ska rymmas i en byte.
///
/// # Safety
/// Som `columns`, för att skriva.
#[inline(always)]
pub(super) unsafe fn put_columns(columns: &[[i16; 8]; 8], to: *mut u8, stride: usize) {
    // SAFETY: lovat av den som anropar.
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
