//! Extensions that make the core's channels better: XBR (6.3) has finer bands and X96
//! (6.2) bands up to double the rate.
use super::super::bits::Bits;
use super::core::{self, BANDS, BOOKS, Bands, Header, Part};
use super::tables;

pub const WIDE: usize = 2 * BANDS;

fn level(index: usize, fine: bool) -> Option<f32> {
    tables::LEVELS.get(if fine { index } else { 2 * index }).map(|&v| v as f32)
}

/// Adds what was missing to the bands in a group of channels. `finer` is what has
/// been added so far, since the prediction in the core must not see it.
pub fn finer(
    bits: &mut Bits, header: &Header, active: &[usize], fine: &[bool], transients: bool, parts: &[Part],
    bands: &mut [Vec<[f32; BANDS]>],
) -> Option<()> {
    let mut at = 0;
    for part in parts {
        let sizes: Vec<u32> = active.iter().map(|_| bits.take(2) + 2).collect();
        let mut allocation = vec![[0usize; BANDS]; active.len()];
        for ((allocation, &active), &size) in allocation.iter_mut().zip(active).zip(&sizes) {
            allocation[..active].iter_mut().for_each(|a| *a = bits.take(size) as usize);
        }
        let sizes: Vec<u32> = active.iter().map(|_| bits.take(3)).collect();
        if sizes.contains(&0) || allocation.iter().flatten().any(|&a| a > 26) {
            return None;
        }
        let late = |c: usize, n: usize| if transients { part.transient[c][n] } else { 0 };
        let mut scales = vec![[[0.0f32; 2]; BANDS]; active.len()];
        for (c, scales) in scales.iter_mut().enumerate() {
            for n in (0..active[c]).filter(|&n| allocation[c][n] > 0) {
                scales[n][0] = level(bits.take(sizes[c]) as usize, fine[c])?;
                if late(c, n) > 0 {
                    scales[n][1] = level(bits.take(sizes[c]) as usize, fine[c])?;
                }
            }
        }
        for step in 0..part.parts {
            for (c, bands) in bands.iter_mut().enumerate() {
                for n in (0..active[c]).filter(|&n| allocation[c][n] > 0) {
                    let kind = allocation[c][n];
                    let mut values = [0; 8];
                    core::samples(bits, kind, [u8::MAX; 10], &mut values)?;
                    let after = late(c, n) > 0 && step >= late(c, n);
                    let scale = tables::FINE_STEPS[kind] as f32 / (1 << 22) as f32 * scales[c][n][usize::from(after)];
                    for (slot, value) in bands[at + 8 * step..].iter_mut().zip(values) {
                        slot[n] += value as f32 * scale;
                    }
                }
            }
            if (step + 1 == part.parts || header.checks) && bits.take(16) != 0xffff {
                return None;
            }
        }
        at += 8 * part.parts;
    }
    (!bits.overrun()).then_some(())
}

/// A group of channels in X96. The bands are then added to the core's. `before` is the
/// active bands in earlier groups, whose bands also come first in `all`.
/// Gives the active bands in this one.
#[allow(clippy::too_many_arguments)]
pub fn wide(
    bits: &mut Bits, header: &Header, revision: u32, substream: bool, parts: &[Part], noise: &mut u32,
    before: &[usize], all: &mut [Bands<WIDE>],
) -> Option<Vec<usize>> {
    let base = before.len();
    let bands = &mut all[base..];
    let start = bits.at;
    let size = if substream { bits.take(7) as usize + 1 } else { 0 };
    let high = bits.flag();
    let first = if revision < 8 { bits.take(5) as usize } else { BANDS };
    let list = |bits: &mut Bits, size: u32| -> Vec<usize> { bands.iter().map(|_| bits.take(size) as usize).collect() };
    let active: Vec<usize> = list(bits, 6).iter().map(|v| v + 1).collect();
    let source: Vec<Option<usize>> = list(bits, 3).iter().map(|&v| core::source(v, base)).collect();
    let scale_books = list(bits, 3);
    let books = list(bits, 3);
    let mut select = vec![[0u8; 10]; bands.len()];
    for (n, size) in [1, 2, 2, 2, 2, 3, 3, 3, 3, 3].into_iter().enumerate().take(if high { 10 } else { 6 }) {
        select.iter_mut().for_each(|s| s[n] = bits.take(size) as u8);
    }
    if source.iter().enumerate().any(|(c, s)| s.is_some_and(|s| s >= base + bands.len() || s == base + c))
        || scale_books.iter().any(|&s| s > 5)
        || first > 27 && revision < 8
    {
        return None;
    }
    if substream {
        bits.at = start + 8 * size;
    } else if header.crc {
        bits.skip(16);
    }
    bands.iter_mut().for_each(|b| b.next(header.slots, header.remembers));
    let together: Vec<usize> = before.iter().chain(&active).copied().collect();
    let steps = if header.lossless { &tables::FINE_STEPS } else { &tables::STEPS };
    let mut at = 0;
    for part in parts.iter().map(|p| p.parts) {
        let bands = &mut all[base..];
        let mut predicted = vec![[None; WIDE]; bands.len()];
        let mut flags = vec![[false; WIDE]; bands.len()];
        for (flags, &active) in flags.iter_mut().zip(&active) {
            flags[first.min(active)..active].iter_mut().for_each(|f| *f = bits.flag());
        }
        for (predicted, flags) in predicted.iter_mut().zip(&flags) {
            for (p, _) in predicted.iter_mut().zip(flags).filter(|(_, f)| **f) {
                *p = Some(bits.take(12) as usize);
            }
        }
        let mut allocation = vec![[0usize; WIDE]; bands.len()];
        for (c, allocation) in allocation.iter_mut().enumerate() {
            let mut sum = 0;
            for a in &mut allocation[first.min(active[c])..active[c]] {
                sum = match books[c] {
                    7 => bits.take(3 + u32::from(high)) as i32,
                    book => sum + core::sample(bits, if high { 8 } else { 6 }, book)?,
                };
                *a = usize::try_from(sum).ok().filter(|&a| a < if high { 16 } else { 8 })?;
            }
        }
        let mut scales = vec![[0.0f32; WIDE]; bands.len()];
        for (c, scales) in scales.iter_mut().enumerate() {
            let mut sum = 0;
            for scale in &mut scales[first.min(active[c])..active[c]] {
                sum = match scale_books[c] {
                    5 => bits.take(6) as i32,
                    book => sum + i32::from(BOOKS.scales[book].take(bits)? as i8),
                };
                *scale = level(usize::try_from(sum).ok()?, false)?;
            }
        }
        let shared = core::joint::<WIDE>(bits, &source, &together)?;
        if header.crc {
            bits.skip(16);
        }
        for (c, bands) in bands.iter_mut().enumerate() {
            for n in first..active[c] {
                let scale = scales[c][n];
                match allocation[c][n] {
                    0 => (at..at + 8 * part).for_each(|slot| {
                        // The noise is not stated, only how strong it is.
                        *noise = noise.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                        bands.set(slot, n, (*noise as i32 >> 8) as f32 / (1 << 24) as f32 * scale);
                    }),
                    1 => (at..at + 8 * part).step_by(16).for_each(|slot| {
                        let vector = tables::shape(bits.take(10) as usize);
                        for (slot, v) in (slot..at + 8 * part).zip(&vector[..16]) {
                            bands.set(slot, n, f32::from(*v) / 16.0 * scale);
                        }
                    }),
                    _ => {}
                }
            }
        }
        for step in 0..part {
            let now = at + 8 * step;
            for (c, bands) in bands.iter_mut().enumerate() {
                for n in first..active[c] {
                    if let Some(kind) = allocation[c][n].checked_sub(1).filter(|&k| k > 0) {
                        let mut values = [0; 8];
                        core::samples(bits, kind, select[c], &mut values)?;
                        let scale = steps[kind] as f32 / (1 << 22) as f32 * scales[c][n];
                        (now..).zip(values).for_each(|(slot, v)| bands.set(slot, n, v as f32 * scale));
                    }
                    if let Some(index) = predicted[c][n] {
                        bands.predict(now, n, tables::predictor(index));
                    }
                }
            }
            if (step + 1 == part || header.checks) && bits.take(16) != 0xffff {
                return None;
            }
        }
        for (c, source) in source.iter().enumerate() {
            let Some(source) = *source else { continue };
            for n in active[c]..together[source] {
                let [from, to] = all.get_disjoint_mut([source, base + c]).ok()?;
                to.copy(from, at..at + 8 * part, n, shared[c][n]);
            }
        }
        at += 8 * part;
    }
    (!bits.overrun()).then_some(active)
}
