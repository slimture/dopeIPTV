//! Uppskalningen på bredden (7.16) för aarch64 med NEON. Ger samma tal som den
//! enkla koden i `superres`, som är förlagan, för alla värden. Varje läsning
//! och skrivning går genom ett fält av rätt längd.
use std::arch::aarch64::*;

use super::super::consts::*;
use super::super::plane::{Pixel, same, same_mut};
use super::super::tables::UPSCALE_FILTER;

/// Som `upscale_row_plain`, åtta punkter i taget. Punkter vid radens kanter,
/// de som blir över och andra sorters punkter går den enkla vägen.
#[target_feature(enable = "neon")]
pub(super) fn upscale_row<P: Pixel>(src: &[P], dst: &mut [P], src_x: i64, step_x: i64, pixel_max: i32) {
    if let Some(src) = same::<P, u8>(src) {
        if let Some(dst) = same_mut::<P, u8>(dst) {
            // SAFETY: fältet är 8 byte.
            let load = |from: &[u8; 8]| vreinterpretq_s16_u16(vmovl_u8(unsafe { vld1_u8(from.as_ptr()) }));
            let store = |to: &mut [u8; 8], value: uint16x8_t| {
                // Den enkla koden tar de låga åtta bitarna, vad värdet än är.
                // SAFETY: fältet är 8 byte.
                unsafe { vst1_u8(to.as_mut_ptr(), vmovn_u16(value)) }
            };
            return upscale_with(src, dst, src_x, step_x, pixel_max, 0, load, store);
        }
    } else if let Some(src) = same::<P, u16>(src) {
        if let Some(dst) = same_mut::<P, u16>(dst) {
            let load = |from: &[u16; 8]| {
                // SAFETY: fältet är 16 byte.
                let px = unsafe { vld1q_u16(from.as_ptr()) };
                // Talen ska kunna gångras som tal med tecken: 32768 dras ifrån här.
                vreinterpretq_s16_u16(veorq_u16(px, vdupq_n_u16(1 << 15)))
            };
            let store = |to: &mut [u16; 8], value: uint16x8_t| {
                // SAFETY: fältet är 16 byte.
                unsafe { vst1q_u16(to.as_mut_ptr(), value) }
            };
            // Varje filters tal har summan 128: så mycket för litet blir varje summa.
            return upscale_with(src, dst, src_x, step_x, pixel_max, 128 << 15, load, store);
        }
    }
    super::upscale_row_plain(src, dst, src_x, step_x, pixel_max)
}

/// `load` ger ett fönsters åtta punkter som tal om 16 bitar, och `bias` är
/// det som ska läggas till varje summa för det `load` har dragit ifrån.
/// `store` skriver åtta tal om 16 bitar som punkter.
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
    // Fönstret och filtret för punkten vid `x`, om hela fönstret ligger i raden.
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
            // En punkts åtta produkter, lagda ihop till fyra delsummor.
            let products = |j: usize| {
                // SAFETY: fältet är 16 byte.
                let (px, taps) = (load(w[j].0), unsafe { vld1q_s16(w[j].1.as_ptr()) });
                vmlal_high_s16(vmull_s16(vget_low_s16(px), vget_low_s16(taps)), px, taps)
            };
            // Delsummorna läggs ihop två och två: fyra punkters summor i ordning.
            let four = |j: usize| {
                let sums = vpaddq_s32(vpaddq_s32(products(j), products(j + 1)), vpaddq_s32(products(j + 2), products(j + 3)));
                // Round2( sum, FILTER_BITS ), och inget under noll.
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
