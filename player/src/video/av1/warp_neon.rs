//! Förvrängningen (7.11.3.5) för aarch64 med NEON, en bit om 8x8 i taget. Den
//! ger samma tal som `block_warp` i `warp`, som är förlagan. Varje läsning
//! och skrivning går genom en skiva av rätt längd.
//!
//! Varje utdata har sitt eget filter och räknas för sig: åtta tal gånger
//! åtta tappar blir fyra delsummor om 32 bitar, och delsummorna för fyra
//! utdata läggs ihop parvis till ett register. Vågrätt görs en kolumn i
//! taget, uppifrån och ned: då ligger de åtta tal som det lodräta steget
//! behöver för en utdata efter varandra i minnet.
//!
//! Funktionerna är märkta med NEON för att få använda det utan `unsafe`;
//! `unsafe` gäller bara pekarna.
use super::super::plane::{Pixel, PlaneRef, same};
use super::{Shear, WARP_WORDS, WarpTarget, edge_row};
use std::arch::aarch64::*;

/// Tal om 16 bitar som får läsas rakt av.
trait Word: Copy {}
impl Word for u16 {}
impl Word for i16 {}

#[target_feature(enable = "neon")]
#[inline]
fn load_b8(from: &[u8]) -> uint8x8_t {
    let from = &from[..8];
    // SAFETY: skivan är 8 byte.
    unsafe { vld1_u8(from.as_ptr()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn load_w8<T: Word>(from: &[T]) -> int16x8_t {
    let from = &from[..8];
    // SAFETY: skivan är 16 byte.
    unsafe { vld1q_s16(from.as_ptr().cast()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_w4(to: &mut [i16], value: int16x4_t) {
    let to = &mut to[..4];
    // SAFETY: skivan är 8 byte.
    unsafe { vst1_s16(to.as_mut_ptr(), value) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_w8(to: &mut [i16], value: int16x8_t) {
    let to = &mut to[..8];
    // SAFETY: skivan är 16 byte.
    unsafe { vst1q_s16(to.as_mut_ptr(), value) }
}

/// Filtret för läget `s` (sx eller sy i 7.11.3.5, med avrundningen redan
/// lagd till).
#[target_feature(enable = "neon")]
#[inline]
fn filter(s: i32) -> int16x8_t {
    // En byte är alltid en plats i tabellen, vad som än står i `s`.
    let number = ((s >> super::WARPEDDIFF_PREC_BITS) + super::WARPEDPIXEL_PREC_SHIFTS) as u8;
    load_w8(&WARP_WORDS[usize::from(number)])
}

/// Åtta tal gånger åtta tappar, som fyra delsummor.
#[target_feature(enable = "neon")]
#[inline]
fn dot(samples: int16x8_t, taps: int16x8_t) -> int32x4_t {
    vmlal_high_s16(vmull_s16(vget_low_s16(samples), vget_low_s16(taps)), samples, taps)
}

/// Summorna för fyra utdata ur deras delsummor.
#[target_feature(enable = "neon")]
#[inline]
fn sums(parts: [int32x4_t; 4]) -> int32x4_t {
    vpaddq_s32(vpaddq_s32(parts[0], parts[1]), vpaddq_s32(parts[2], parts[3]))
}

/// Radens femton punkter som tal om 16 bitar.
#[target_feature(enable = "neon")]
#[inline]
fn widen<P: Pixel>(taps: &[P], out: &mut [i16; 15]) {
    if let Some(taps) = same::<P, u8>(taps) {
        store_w8(&mut out[..8], vreinterpretq_s16_u16(vmovl_u8(load_b8(&taps[..8]))));
        store_w8(&mut out[7..], vreinterpretq_s16_u16(vmovl_u8(load_b8(&taps[7..15]))));
    } else if let Some(taps) = same::<P, u16>(taps) {
        store_w8(&mut out[..8], load_w8(&taps[..8]));
        store_w8(&mut out[7..], load_w8(&taps[7..15]));
    }
}

/// En bit om 8x8 till `pred`, som är `w` bred, med bitens övre vänstra hörn
/// på plats `at`: Round2( summa, round1 ) - bias. `shear` ska vara så liten
/// att filtrens index ryms i tabellen (se `warp_block`), och `last_x` och
/// `last_y` ska ligga i planet.
///
/// När beta är noll har en kolumn samma filter på alla rader vågrätt, och
/// när delta är noll har den det lodrätt: då hämtas filtren en gång. Så är
/// det för en avbildning som bara förstorar.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn warp_piece<P: Pixel>(
    src: &PlaneRef<'_, P>,
    last_x: i32,
    last_y: i32,
    target: &WarpTarget,
    shear: &Shear,
    round0: u32,
    round1: u32,
    bias: i32,
    pred: &mut [i16],
    w: usize,
    at: usize,
) {
    let ix4 = target.ix4.clamp(-8, i64::from(last_x) + 8) as i32;
    let iy4 = target.iy4.clamp(-8, i64::from(last_y) + 8) as i32;
    let round = 1 << (super::WARPEDDIFF_PREC_BITS - 1);

    // Fönstret om femton rader och femton punkter. En sextonde rad med
    // nollor fyller ut, så att raderna går jämnt upp i fyra.
    let inside = ix4 - 7 >= 0 && ix4 + 7 <= last_x;
    let mut window = [[0i16; 15]; 16];
    for (out, i1) in window.iter_mut().zip(-7i32..8) {
        let line = src.row((iy4 + i1).clamp(0, last_y) as usize);
        if inside {
            widen(&line[(ix4 - 7) as usize..(ix4 + 8) as usize], out);
        } else {
            widen(&edge_row(line, ix4, last_x), out);
        }
    }

    // Vågrätt: femton tal per kolumn, som ryms i 16 bitar.
    let shift = vdupq_n_s32(-(round0 as i32));
    let mut columns = [[0i16; 16]; 8];
    for (column, i2) in columns.iter_mut().zip(-4i32..4) {
        let c = (i2 + 4) as usize;
        let base = target.sx4.wrapping_add(round).wrapping_add(shear.alpha.wrapping_mul(i2));
        // Gäller alla rader när beta är noll.
        let mut taps = filter(base);
        for i in (0..16).step_by(4) {
            let mut parts = [vdupq_n_s32(0); 4];
            for (k, part) in parts.iter_mut().enumerate() {
                if shear.beta != 0 {
                    taps = filter(base.wrapping_add(shear.beta.wrapping_mul((i + k) as i32 - 7)));
                }
                *part = dot(load_w8(&window[i + k][c..c + 8]), taps);
            }
            // Det avrundande skiftet är Round2.
            store_w4(&mut column[i..i + 4], vmovn_s32(vrshlq_s32(sums(parts), shift)));
        }
    }

    // Lodrätt, en rad i taget.
    let add = vdupq_n_s32(((1 << round1) >> 1) - (bias << round1));
    let shift = vdupq_n_s32(-(round1 as i32));
    let mut taps = [vdupq_n_s16(0); 8];
    for (r, i1) in (-4i32..4).enumerate() {
        if r == 0 || shear.delta != 0 {
            let base = target.sy4.wrapping_add(round).wrapping_add(shear.delta.wrapping_mul(i1));
            for (tap, i2) in taps.iter_mut().zip(-4i32..4) {
                *tap = filter(base.wrapping_add(shear.gamma.wrapping_mul(i2)));
            }
        }
        let part = |c: usize| dot(load_w8(&columns[c][r..r + 8]), taps[c]);
        let low = vshlq_s32(vaddq_s32(sums([part(0), part(1), part(2), part(3)]), add), shift);
        let high = vshlq_s32(vaddq_s32(sums([part(4), part(5), part(6), part(7)]), add), shift);
        store_w8(&mut pred[at + r * w..at + r * w + 8], vcombine_s16(vmovn_s32(low), vmovn_s32(high)));
    }
}
