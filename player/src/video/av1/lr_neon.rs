//! Loop restoration för aarch64 med NEON: Wienerfiltrets två steg, som ger
//! samma tal som den enkla koden i `lr`, som är förlagan. Resten av filtren
//! är den enkla koden, som på aarch64 alltid byggs med NEON. Varje läsning
//! och skrivning går genom ett fält av rätt längd.
use std::arch::aarch64::*;

use super::super::plane::{Pixel, same_mut};

/// Åtta tal om 16 bitar ur ett fält.
#[target_feature(enable = "neon")]
#[inline]
fn load_u16(from: &[u16; 8]) -> uint16x8_t {
    // SAFETY: fältet är 16 byte.
    unsafe { vld1q_u16(from.as_ptr()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn load_i16(from: &[i16; 8]) -> int16x8_t {
    // SAFETY: fältet är 16 byte.
    unsafe { vld1q_s16(from.as_ptr()) }
}

/// Som `wiener_h_plain`, åtta punkter i taget och resten med den enkla
/// koden. Värdena i `src` ska vara högst 4095 och filtertalen och gränserna
/// rymmas i 16 bitar, som `Source::load` och `wiener_coefficients` ger dem.
#[target_feature(enable = "neon")]
pub(super) fn wiener_h(src: &[u16], filter: &[i32; 7], round0: u32, range: (i32, i32), out: &mut [i16]) {
    let whole = out.len().min(src.len().saturating_sub(6)) / 8 * 8;
    let taps = [filter[0] as i16, filter[1] as i16, filter[2] as i16, filter[3] as i16];
    let half = vdupq_n_s32(1 << (round0 - 1));
    // Ett skift åt höger är ett negativt skift åt vänster.
    let shift = vdupq_n_s32(-(round0 as i32));
    let (low, high) = (vdupq_n_s16(range.0 as i16), vdupq_n_s16(range.1 as i16));
    for (i, out) in out[..whole].as_chunks_mut::<8>().0.iter_mut().enumerate() {
        let window: &[u16; 14] = src[8 * i..][..14].try_into().unwrap();
        let at = |k: usize| vreinterpretq_s16_u16(load_u16(window[k..k + 8].try_into().unwrap()));
        // Filtret är symmetriskt: punkterna på samma avstånd från mitten
        // läggs ihop först. Summan är högst 8190.
        let (outer, middle, inner, centre) = (vaddq_s16(at(0), at(6)), vaddq_s16(at(1), at(5)), vaddq_s16(at(2), at(4)), at(3));
        let first = vmlal_n_s16(half, vget_low_s16(outer), taps[0]);
        let first = vmlal_n_s16(first, vget_low_s16(middle), taps[1]);
        let first = vmlal_n_s16(first, vget_low_s16(inner), taps[2]);
        let first = vmlal_n_s16(first, vget_low_s16(centre), taps[3]);
        let second = vmlal_high_n_s16(half, outer, taps[0]);
        let second = vmlal_high_n_s16(second, middle, taps[1]);
        let second = vmlal_high_n_s16(second, inner, taps[2]);
        let second = vmlal_high_n_s16(second, centre, taps[3]);
        let value = vcombine_s16(vqmovn_s32(vshlq_s32(first, shift)), vqmovn_s32(vshlq_s32(second, shift)));
        let value = vminq_s16(vmaxq_s16(value, low), high);
        // SAFETY: fältet är 16 byte.
        unsafe { vst1q_s16(out.as_mut_ptr(), value) };
    }
    super::wiener_h_plain(&src[whole..], filter, round0, range, &mut out[whole..]);
}

/// Som `wiener_v_plain`, åtta punkter i taget och resten med den enkla
/// koden. Filtertalen ska rymmas i 16 bitar och `pixel_max` vara högst 65535.
#[target_feature(enable = "neon")]
pub(super) fn wiener_v<P: Pixel>(rows: [&[i16]; 7], filter: &[i32; 7], round1: u32, pixel_max: i32, out: &mut [P]) {
    let w = out.len();
    let rows = [&rows[0][..w], &rows[1][..w], &rows[2][..w], &rows[3][..w], &rows[4][..w], &rows[5][..w], &rows[6][..w]];
    // Raderna på samma avstånd från mitten har samma filtertal. De kan inte
    // läggas ihop först: mellanvärdena når upp till 24575.
    let taps = [filter[0], filter[1], filter[2], filter[3], filter[2], filter[1], filter[0]].map(|tap| tap as i16);
    let half = vdupq_n_s32(1 << (round1 - 1));
    let shift = vdupq_n_s32(-(round1 as i32));
    let max = vdupq_n_u16(pixel_max as u16);
    // Åtta punkter från `x`, som tal om 16 bitar inom 0..=pixel_max.
    let eight = |x: usize| {
        let (mut first, mut second) = (half, half);
        for (row, tap) in rows.iter().zip(taps) {
            let row = load_i16(row[x..x + 8].try_into().unwrap());
            first = vmlal_n_s16(first, vget_low_s16(row), tap);
            second = vmlal_high_n_s16(second, row, tap);
        }
        let value = vcombine_u16(vqmovun_s32(vshlq_s32(first, shift)), vqmovun_s32(vshlq_s32(second, shift)));
        vminq_u16(value, max)
    };
    let mut whole = 0;
    if let Some(out) = same_mut::<P, u8>(out) {
        for out in out.as_chunks_mut::<8>().0 {
            // Den enkla koden tar de låga åtta bitarna, vad värdet än är.
            let bytes = vmovn_u16(eight(whole));
            // SAFETY: fältet är 8 byte.
            unsafe { vst1_u8(out.as_mut_ptr(), bytes) };
            whole += 8;
        }
    } else if let Some(out) = same_mut::<P, u16>(out) {
        for out in out.as_chunks_mut::<8>().0 {
            // SAFETY: fältet är 16 byte.
            unsafe { vst1q_u16(out.as_mut_ptr(), eight(whole)) };
            whole += 8;
        }
    }
    let rest = [
        &rows[0][whole..],
        &rows[1][whole..],
        &rows[2][whole..],
        &rows[3][whole..],
        &rows[4][whole..],
        &rows[5][whole..],
        &rows[6][whole..],
    ];
    super::wiener_v_plain(rest, filter, round1, pixel_max, &mut out[whole..]);
}
