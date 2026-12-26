//! Filmkornets tunga slingor för aarch64 med NEON (7.18.3.5). De ger samma
//! tal som slingorna i `grain`, som är förlagan. Varje läsning och skrivning
//! går genom en skiva av rätt längd. En kärna gör så många hela vektorer som
//! ryms och säger hur många punkter det blev; resten gör förlagan.
use std::arch::aarch64::*;

#[target_feature(enable = "neon")]
#[inline]
fn load_u8(from: &[u8]) -> uint8x16_t {
    let from: &[u8; 16] = from[..16].try_into().unwrap();
    // SAFETY: fältet är 16 byte.
    unsafe { vld1q_u8(from.as_ptr()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn load_u16(from: &[u16]) -> uint16x8_t {
    let from: &[u16; 8] = from[..8].try_into().unwrap();
    // SAFETY: fältet är 16 byte.
    unsafe { vld1q_u16(from.as_ptr()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn load_s16(from: &[i16]) -> int16x8_t {
    let from: &[i16; 8] = from[..8].try_into().unwrap();
    // SAFETY: fältet är 16 byte.
    unsafe { vld1q_s16(from.as_ptr()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_u8(to: &mut [u8], value: uint8x16_t) {
    let to: &mut [u8; 16] = (&mut to[..16]).try_into().unwrap();
    // SAFETY: fältet är 16 byte.
    unsafe { vst1q_u8(to.as_mut_ptr(), value) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_u16(to: &mut [u16], value: uint16x8_t) {
    let to: &mut [u16; 8] = (&mut to[..8]).try_into().unwrap();
    // SAFETY: fältet är 16 byte.
    unsafe { vst1q_u16(to.as_mut_ptr(), value) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_s16(to: &mut [i16], value: int16x8_t) {
    let to: &mut [i16; 8] = (&mut to[..8]).try_into().unwrap();
    // SAFETY: fältet är 16 byte.
    unsafe { vst1q_s16(to.as_mut_ptr(), value) }
}

/// `noise_row` i förlagan: mallen kopieras ruta för ruta, och rutans första
/// punkter vägs ihop med det som rutan till vänster skrev förbi sin kant.
#[target_feature(enable = "neon")]
pub fn noise_row<const STEP: usize>(noise: &mut [i16], grain: &[i16], starts: &[usize], down: usize, overlap: bool, leftmost: bool, limits: (i32, i32)) {
    // Vikterna för de två första punkterna. I ett förminskat plan är det
    // bara den första som blandas.
    let (old_weights, new_weights): (u64, u64) = if STEP == 32 { (27 | 17 << 16, 17 | 27 << 16) } else { (23, 22) };
    let (old_weights, new_weights) = (vcreate_s16(old_weights), vcreate_s16(new_weights));
    let (min, max) = (vdup_n_s16(limits.0 as i16), vdup_n_s16(limits.1 as i16));
    for (block, (out, pair)) in noise.chunks_exact_mut(STEP).zip(starts.windows(2)).enumerate() {
        let from = pair[1] + down;
        let template = &grain[from..from + STEP];
        for (out, template) in out.chunks_exact_mut(8).zip(template.chunks_exact(8)) {
            store_s16(out, load_s16(template));
        }
        if overlap && !(leftmost && block == 0) {
            let left = pair[0] + down + STEP;
            let old = &grain[left..left + 2];
            let old = vcreate_s16(u64::from(old[0] as u16) | u64::from(old[1] as u16) << 16);
            let new = vcreate_s16(u64::from(template[0] as u16) | u64::from(template[1] as u16) << 16);
            let sum = vmlal_s16(vmull_s16(old, old_weights), new, new_weights);
            // Det som mättas här ligger utanför gränserna och klipps ändå.
            let mixed = vmin_s16(vmax_s16(vqrshrn_n_s32::<5>(sum), min), max);
            out[0] = vget_lane_s16::<0>(mixed);
            if STEP == 32 {
                out[1] = vget_lane_s16::<1>(mixed);
            }
        }
    }
}

/// Bruset läggs på en rad med åtta bitar: skalan slås upp efter `index` i
/// ScalingLut, och sedan som `add_noise` i förlagan. `up` är hur långt
/// ScalingLut ska flyttas upp för att Round2 ska bli det sqrdmulh räknar,
/// 4 till 7.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub fn add_noise_bytes(dst: &mut [u8], src: &[u8], index: &[u8], noise: &[i16], lut: &[u8; 256], up: u32, min: u8, max: u8) -> usize {
    // Tabellen i fyra delar om 64 värden, det mesta ett uppslag rymmer.
    let parts: [uint8x16x4_t; 4] = [0, 64, 128, 192].map(|at| {
        let part: &[u8; 64] = lut[at..at + 64].try_into().unwrap();
        // SAFETY: fältet är 64 byte.
        unsafe { vld1q_u8_x4(part.as_ptr()) }
    });
    let part_size = vdupq_n_u8(64);
    let up = vdupq_n_s16((up & 7) as i16);
    let (min, max) = (vdupq_n_u8(min), vdupq_n_u8(max));
    let mut done = 0;
    let rows = dst.chunks_exact_mut(16).zip(src.chunks_exact(16)).zip(index.chunks_exact(16)).zip(noise.chunks_exact(16));
    for (((dst, src), index), noise) in rows {
        // Ett värde utanför delen lämnar det som redan står: noll efter
        // det första uppslaget, och sedan svaret från delen som stämde.
        let mut at = load_u8(index);
        let mut scale = vqtbl4q_u8(parts[0], at);
        for part in &parts[1..] {
            at = vsubq_u8(at, part_size);
            scale = vqtbx4q_u8(scale, *part, at);
        }
        let scale_low = vreinterpretq_s16_u16(vshlq_u16(vmovl_u8(vget_low_u8(scale)), up));
        let scale_high = vreinterpretq_s16_u16(vshlq_u16(vmovl_high_u8(scale), up));
        let low = vreinterpretq_u16_s16(vqrdmulhq_s16(scale_low, load_s16(noise)));
        let high = vreinterpretq_u16_s16(vqrdmulhq_s16(scale_high, load_s16(&noise[8..])));
        let pixels = load_u8(src);
        let low = vreinterpretq_s16_u16(vaddw_u8(low, vget_low_u8(pixels)));
        let high = vreinterpretq_s16_u16(vaddw_high_u8(high, pixels));
        let sum = vqmovun_high_s16(vqmovun_s16(low), high);
        store_u8(dst, vminq_u8(vmaxq_u8(sum, min), max));
        done += 16;
    }
    done
}

/// `add_noise` i förlagan för bildpunkter om 16 bitar. `scale` får inte
/// vara negativ: annars mättar sqrdmulh där förlagan slår runt.
#[target_feature(enable = "neon")]
pub fn add_noise_words(dst: &mut [u16], src: &[u16], scale: &[i16], noise: &[i16], min: i16, max: i16) -> usize {
    let (min, max) = (vdupq_n_s16(min), vdupq_n_s16(max));
    let mut done = 0;
    let rows = dst.chunks_exact_mut(8).zip(src.chunks_exact(8)).zip(scale.chunks_exact(8)).zip(noise.chunks_exact(8));
    for (((dst, src), scale), noise) in rows {
        let sum = vaddq_s16(vreinterpretq_s16_u16(load_u16(src)), vqrdmulhq_s16(load_s16(scale), load_s16(noise)));
        store_u16(dst, vreinterpretq_u16_s16(vminq_s16(vmaxq_s16(sum, min), max)));
        done += 8;
    }
    done
}

/// Överlappet mellan två rader: `blend` i förlagan för varje punkt.
#[target_feature(enable = "neon")]
pub fn blend_rows(noise: &mut [i16], old: &[i16], weights: (i32, i32), limits: (i32, i32)) -> usize {
    let (old_weight, new_weight) = (weights.0 as i16, weights.1 as i16);
    let (min, max) = (vdupq_n_s16(limits.0 as i16), vdupq_n_s16(limits.1 as i16));
    let mut done = 0;
    for (new, old) in noise.chunks_exact_mut(8).zip(old.chunks_exact(8)) {
        let (o, n) = (load_s16(old), load_s16(new));
        let low = vmlal_n_s16(vmull_n_s16(vget_low_s16(o), old_weight), vget_low_s16(n), new_weight);
        let high = vmlal_high_n_s16(vmull_high_n_s16(o, old_weight), n, new_weight);
        // Det som mättas här ligger utanför gränserna och klipps ändå.
        let mixed = vqrshrn_high_n_s32::<5>(vqrshrn_n_s32::<5>(low), high);
        store_s16(new, vminq_s16(vmaxq_s16(mixed, min), max));
        done += 8;
    }
    done
}

/// averageLuma för bildpunkter om åtta bitar: medelvärdet av två och två.
#[target_feature(enable = "neon")]
pub fn average_bytes(average: &mut [u8], luma: &[u8]) -> usize {
    let mut done = 0;
    for (average, luma) in average.chunks_exact_mut(16).zip(luma.chunks_exact(32)) {
        let luma: &[u8; 32] = luma.try_into().unwrap();
        // SAFETY: fältet är 32 byte.
        let pairs = unsafe { vld2q_u8(luma.as_ptr()) };
        store_u8(average, vrhaddq_u8(pairs.0, pairs.1));
        done += 16;
    }
    done
}

/// averageLuma för bildpunkter om 16 bitar.
#[target_feature(enable = "neon")]
pub fn average_words(average: &mut [u16], luma: &[u16]) -> usize {
    let mut done = 0;
    for (average, luma) in average.chunks_exact_mut(8).zip(luma.chunks_exact(16)) {
        let luma: &[u16; 16] = luma.try_into().unwrap();
        // SAFETY: fältet är 32 byte.
        let pairs = unsafe { vld2q_u16(luma.as_ptr()) };
        store_u16(average, vrhaddq_u16(pairs.0, pairs.1));
        done += 8;
    }
    done
}
