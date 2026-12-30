//! CDEF for aarch64 with NEON. Gives the same numbers as the plain code in `cdef`, which
//! is the reference, also for values that no stream can give. Every load and
//! store goes through an array of the right length.
use std::arch::aarch64::*;

use super::super::neon::mlal_high_s8;
use super::super::plane::{Pixel, PlaneMut, PlaneRef, same, same_mut, same_plane, same_plane_mut};
use super::super::tables::{CDEF_DIRECTIONS, DIV_TABLE};
use super::{Area, Block, MISSING, NARROW_FIRST, Place, STRIDE, Strength, Taps, WIDE_FIRST, cdef_filter_with, strongest};

/// `cdef_filter` with the steps of this file.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn cdef_filter<P: Pixel>(
    src: &PlaneRef<P>,
    dst: &mut PlaneMut<P>,
    area: &Area,
    x0: usize,
    y0: usize,
    w: usize,
    h: usize,
    taps: &Taps,
) {
    if let (true, 4 | 8, 4 | 8) = (surrounded(src, area, x0, y0, w, h), w, h) {
        if let (Some(src), Some(dst)) = (same_plane::<P, u8>(src), same_plane_mut::<P, u8>(dst))
            && few_bits(taps)
        {
            let (from, to) = ((src.ptr(x0, y0), src.stride() as isize), (whole(dst, x0, y0, w, h), dst.stride() as isize));
            // SAFETY: `surrounded` has checked that everything within two pixels of
            // the block exists in `src`, and `whole` that the block exists in `dst`.
            return unsafe {
                match (w == 8, taps.primary.threshold != 0, taps.secondary.threshold != 0) {
                    (true, true, true) => bytes::<true, true, true>(from, to, h, taps),
                    (true, true, false) => bytes::<true, true, false>(from, to, h, taps),
                    (true, false, _) => bytes::<true, false, true>(from, to, h, taps),
                    (false, true, true) => bytes::<false, true, true>(from, to, h, taps),
                    (false, true, false) => bytes::<false, true, false>(from, to, h, taps),
                    (false, false, _) => bytes::<false, false, true>(from, to, h, taps),
                }
            };
        }
        if let (Some(src), Some(dst)) = (same_plane::<P, u16>(src), same_plane_mut::<P, u16>(dst)) {
            let (from, to) = ((src.ptr(x0, y0), src.stride() as isize), (whole(dst, x0, y0, w, h), dst.stride() as isize));
            // SAFETY: as above.
            return unsafe {
                match (w == 8, taps.primary.threshold != 0, taps.secondary.threshold != 0) {
                    (true, true, true) => words::<true, true, true>(from, to, h, taps),
                    (true, true, false) => words::<true, true, false>(from, to, h, taps),
                    (true, false, _) => words::<true, false, true>(from, to, h, taps),
                    (false, true, true) => words::<false, true, true>(from, to, h, taps),
                    (false, true, false) => words::<false, true, false>(from, to, h, taps),
                    (false, false, _) => words::<false, false, true>(from, to, h, taps),
                }
            };
        }
    }
    cdef_filter_with(
        src,
        dst,
        area,
        x0,
        y0,
        w,
        h,
        taps,
        |src, x0, y0, wide, h, block| build_inside(src, x0, y0, wide, h, block),
        |inside, block, wide, groups, taps, out| filter_block(inside, block, wide, groups, taps, out),
        |dst, x0, y0, wide, h, out| write_whole(dst, x0, y0, wide, h, out),
    );
}

/// Is the block far enough inside the picture that everything within two pixels exists?
#[inline(always)]
fn surrounded<P: Pixel>(src: &PlaneRef<P>, area: &Area, x0: usize, y0: usize, w: usize, h: usize) -> bool {
    let (width, height) = (area.width.min(src.width()), area.height.min(src.height()));
    x0 >= 2 && y0 >= 2 && x0.saturating_add(w + 2) <= width && y0.saturating_add(h + 2) <= height
}

/// Pointer to the block in `dst`, which must hold all of it.
#[inline(always)]
fn whole<P: Pixel>(dst: &mut PlaneMut<P>, x0: usize, y0: usize, w: usize, h: usize) -> *mut P {
    let _ = dst.ptr(x0 + w - 1, y0 + h - 1);
    dst.ptr(x0, y0)
}

/// Does everything fit in bytes? It does for all strengths a stream can give in 8 bits.
#[inline(always)]
fn few_bits(taps: &Taps) -> bool {
    taps.primary.threshold <= 15 && taps.secondary.threshold <= 15
}

/// How far away in the plane the pixels in a direction are, for k = 0 and 1.
/// They always exist both ways.
#[inline(always)]
fn steps(dir: usize, stride: isize) -> [isize; 2] {
    let at = |k: usize| {
        let [dy, dx] = CDEF_DIRECTIONS[dir & 7][k];
        isize::from(dy) * stride + isize::from(dx)
    };
    [at(0), at(1)]
}

/// Sixteen bytes: two rows of eight (`WIDE`) or four rows of four.
///
/// # Safety
/// The rows must be readable.
#[target_feature(enable = "neon")]
#[inline]
unsafe fn load_bytes<const WIDE: bool>(from: *const u8, stride: isize) -> uint8x16_t {
    // SAFETY: promised by the caller.
    unsafe {
        if WIDE {
            return vcombine_u8(vld1_u8(from), vld1_u8(from.offset(stride)));
        }
        let row = |i: isize| from.offset(i * stride).cast::<u32>();
        let rows = vld1q_lane_u32::<1>(row(1), vld1q_dup_u32(row(0)));
        vreinterpretq_u8_u32(vld1q_lane_u32::<3>(row(3), vld1q_lane_u32::<2>(row(2), rows)))
    }
}

/// # Safety
/// The rows must be writable.
#[target_feature(enable = "neon")]
#[inline]
unsafe fn store_bytes<const WIDE: bool>(to: *mut u8, stride: isize, value: uint8x16_t) {
    // SAFETY: promised by the caller.
    unsafe {
        if WIDE {
            vst1_u8(to, vget_low_u8(value));
            vst1_u8(to.offset(stride), vget_high_u8(value));
            return;
        }
        let (row, value) = (|i: isize| to.offset(i * stride).cast::<u32>(), vreinterpretq_u32_u8(value));
        vst1q_lane_u32::<0>(row(0), value);
        vst1q_lane_u32::<1>(row(1), value);
        vst1q_lane_u32::<2>(row(2), value);
        vst1q_lane_u32::<3>(row(3), value);
    }
}

/// 7.15.3 for a block in eight bits, eight (`WIDE`) or four pixels wide
/// and `h` high, read straight from the picture sixteen pixels at a time.
///
/// Everything except the weighted sum fits in bytes: a constrained difference is at most 15
/// (`few_bits`), and at most four are added before they are weighted.
///
/// Without `PRI` or `SEC` neither the largest nor the smallest value is needed: the weights
/// are then together 12 of 16, so the result always ends up between the pixel itself
/// and those around it.
///
/// # Safety
/// The block and everything within two pixels of it must be readable, and the block
/// writable. `h` must be four or eight.
#[target_feature(enable = "neon")]
unsafe fn bytes<const WIDE: bool, const PRI: bool, const SEC: bool>(
    (from, stride): (*const u8, isize),
    (to, to_stride): (*mut u8, isize),
    h: usize,
    taps: &Taps,
) {
    let one = vdupq_n_s8(1);
    let set = |strength: &Strength| {
        let weights = [vdupq_n_s8(strength.weights[0] as i8), vdupq_n_s8(strength.weights[1] as i8)];
        (vdupq_n_u8(strength.threshold as u8), vdupq_n_s8(-(strength.shift as i8)), weights)
    };
    let (primary, secondary) = (set(&taps.primary), set(&taps.secondary));
    let along = [steps(taps.dir, stride)];
    let across = [steps(taps.dir + 2, stride), steps(taps.dir + 6, stride)];
    for y in (0..h as isize).step_by(if WIDE { 2 } else { 4 }) {
        // SAFETY (the whole loop): promised by the caller.
        unsafe {
            let from = from.offset(y * stride);
            let x = load_bytes::<WIDE>(from, stride);
            let (mut max, mut min) = (x, x);
            let (mut low, mut high) = (vdupq_n_s16(0), vdupq_n_s16(0));
            let mut class = |(threshold, shift, weights): (uint8x16_t, int8x16_t, [int8x16_t; 2]), steps: &[[isize; 2]]| {
                // constrain(p - x), added to the sum.
                let mut add = |sum: int8x16_t, at: isize| {
                    let p = load_bytes::<WIDE>(from.offset(at), stride);
                    let size = vabdq_u8(p, x);
                    let room = vqsubq_u8(threshold, vshlq_u8(size, shift));
                    // 1 or -1.
                    let sign = vorrq_s8(vreinterpretq_s8_u8(vcltq_u8(p, x)), one);
                    if PRI && SEC {
                        (max, min) = (vmaxq_u8(max, p), vminq_u8(min, p));
                    }
                    vmlaq_s8(sum, vreinterpretq_s8_u8(vminq_u8(room, size)), sign)
                };
                let (mut near, mut far) = (vdupq_n_s8(0), vdupq_n_s8(0));
                for step in steps {
                    near = add(near, step[0]);
                    near = add(near, -step[0]);
                    far = add(far, step[1]);
                    far = add(far, -step[1]);
                }
                for (part, weight) in [(near, weights[0]), (far, weights[1])] {
                    low = vmlal_s8(low, vget_low_s8(part), vget_low_s8(weight));
                    high = mlal_high_s8(high, part, weight);
                }
            };
            if PRI {
                class(primary, &along);
            }
            if SEC {
                class(secondary, &across);
            }
            // (8 + sum - (sum < 0)) >> 4, which fits in a byte.
            let less = |sum: int16x8_t| vsraq_n_s16::<15>(sum, sum);
            let change = vrshrn_high_n_s16::<4>(vrshrn_n_s16::<4>(less(low)), less(high));
            let mut value = vsqaddq_u8(x, change);
            if PRI && SEC {
                value = vminq_u8(vmaxq_u8(value, min), max);
            }
            store_bytes::<WIDE>(to.offset(y * to_stride), to_stride, value);
        }
    }
}

/// Eight 16-bit pixels: one row (`WIDE`) or two rows of four.
///
/// # Safety
/// The rows must be readable.
#[target_feature(enable = "neon")]
#[inline]
unsafe fn load_words<const WIDE: bool>(from: *const u16, stride: isize) -> uint16x8_t {
    // SAFETY: promised by the caller.
    unsafe { if WIDE { vld1q_u16(from) } else { vcombine_u16(vld1_u16(from), vld1_u16(from.offset(stride))) } }
}

/// Like `bytes` for 16-bit pixels, eight at a time. The pixels must be
/// at most 32767.
///
/// # Safety
/// Like `bytes`.
#[target_feature(enable = "neon")]
unsafe fn words<const WIDE: bool, const PRI: bool, const SEC: bool>(
    (from, stride): (*const u16, isize),
    (to, to_stride): (*mut u16, isize),
    h: usize,
    taps: &Taps,
) {
    let one = vdupq_n_s16(1);
    let set = |strength: &Strength| (vdupq_n_u16(strength.threshold as u16), vdupq_n_s16(-(strength.shift as i16)), strength.weights);
    let (primary, secondary) = (set(&taps.primary), set(&taps.secondary));
    let along = [steps(taps.dir, stride)];
    let across = [steps(taps.dir + 2, stride), steps(taps.dir + 6, stride)];
    for y in (0..h as isize).step_by(if WIDE { 1 } else { 2 }) {
        // SAFETY (the whole loop): promised by the caller.
        unsafe {
            let from = from.offset(y * stride);
            let x = load_words::<WIDE>(from, stride);
            let (mut max, mut min) = (x, x);
            let mut total = vdupq_n_s16(0);
            let mut class = |(threshold, shift, weights): (uint16x8_t, int16x8_t, [i16; 2]), steps: &[[isize; 2]]| {
                let mut add = |sum: int16x8_t, at: isize| {
                    let p = load_words::<WIDE>(from.offset(at), stride);
                    let size = vabdq_u16(p, x);
                    let room = vqsubq_u16(threshold, vshlq_u16(size, shift));
                    // 1 or -1.
                    let sign = vorrq_s16(vreinterpretq_s16_u16(vcltq_u16(p, x)), one);
                    if PRI && SEC {
                        (max, min) = (vmaxq_u16(max, p), vminq_u16(min, p));
                    }
                    vmlaq_s16(sum, vreinterpretq_s16_u16(vminq_u16(room, size)), sign)
                };
                let (mut near, mut far) = (vdupq_n_s16(0), vdupq_n_s16(0));
                for step in steps {
                    near = add(near, step[0]);
                    near = add(near, -step[0]);
                    far = add(far, step[1]);
                    far = add(far, -step[1]);
                }
                total = vmlaq_n_s16(vmlaq_n_s16(total, near, weights[0]), far, weights[1]);
            };
            if PRI {
                class(primary, &along);
            }
            if SEC {
                class(secondary, &across);
            }
            // x + ((8 + sum - (sum < 0)) >> 4)
            let value = vrsraq_n_s16::<4>(vreinterpretq_s16_u16(x), vsraq_n_s16::<15>(total, total));
            let mut value = vreinterpretq_u16_s16(value);
            if PRI && SEC {
                value = vreinterpretq_u16_s16(vminq_s16(
                    vmaxq_s16(vreinterpretq_s16_u16(value), vreinterpretq_s16_u16(min)),
                    vreinterpretq_s16_u16(max),
                ));
            }
            let to = to.offset(y * to_stride);
            if WIDE {
                vst1q_u16(to, value);
            } else {
                vst1_u16(to, vget_low_u16(value));
                vst1_u16(to.offset(to_stride), vget_high_u16(value));
            }
        }
    }
}

/// Eight numbers from an array.
#[target_feature(enable = "neon")]
#[inline]
fn load8(from: &[i16; 8]) -> int16x8_t {
    // SAFETY: the array is 16 bytes.
    unsafe { vld1q_s16(from.as_ptr()) }
}

/// Eight numbers to an array.
#[target_feature(enable = "neon")]
#[inline]
fn store8(to: &mut [i16; 8], value: int16x8_t) {
    // SAFETY: the array is 16 bytes.
    unsafe { vst1q_s16(to.as_mut_ptr(), value) }
}

/// The first eight pixels in `from` as 16-bit numbers, with the same bits as
/// `to_i32() as i16` gives. `None` if they are too few or of a type without a path of its own.
#[target_feature(enable = "neon")]
#[inline]
fn points8<P: Pixel>(from: &[P]) -> Option<int16x8_t> {
    if let Some(px) = same::<P, u8>(from) {
        let px: &[u8; 8] = px.first_chunk()?;
        // SAFETY: the array is 8 bytes.
        Some(vreinterpretq_s16_u16(vmovl_u8(unsafe { vld1_u8(px.as_ptr()) })))
    } else if let Some(px) = same::<P, u16>(from) {
        let px: &[u16; 8] = px.first_chunk()?;
        // SAFETY: the array is 16 bytes.
        Some(vreinterpretq_s16_u16(unsafe { vld1q_u16(px.as_ptr()) }))
    } else {
        None
    }
}

/// Like `build_inside` in the plain code.
#[target_feature(enable = "neon")]
#[inline]
pub(super) fn build_inside<P: Pixel>(src: &PlaneRef<P>, x0: usize, y0: usize, wide: bool, h: usize, block: &mut Block) {
    // Row r of the layout: row y0 - 2 + r of the picture, from x0 - 2.
    let row = |r: usize| &src.row(y0 - 2 + r)[x0 - 2..];
    if wide {
        for (r, to) in block.as_chunks_mut::<STRIDE>().0.iter_mut().enumerate().take(h + 4) {
            widen12(row(r), to);
        }
    } else {
        for (r, to) in block.as_chunks_mut::<STRIDE>().0.iter_mut().enumerate().take(h + 3) {
            interleave8(row(r), row(r + 1), to);
        }
    }
}

/// The first twelve pixels in `from` to the first twelve places in `to`.
#[target_feature(enable = "neon")]
#[inline]
fn widen12<P: Pixel>(from: &[P], to: &mut [i16; 16]) {
    let from = &from[..12];
    // Pixels 0..8 and 4..12: the four in the middle are written twice.
    if let (Some(first), Some(last)) = (points8(from), points8(&from[4..])) {
        store8((&mut to[..8]).try_into().unwrap(), first);
        store8((&mut to[4..12]).try_into().unwrap(), last);
        return;
    }
    for (to, from) in to.iter_mut().zip(from) {
        *to = from.to_i32() as i16;
    }
}

/// The first eight pixels in `a` and in `b`, interleaved pixel by pixel.
#[target_feature(enable = "neon")]
#[inline]
fn interleave8<P: Pixel>(a: &[P], b: &[P], to: &mut [i16; 16]) {
    if let (Some(a), Some(b)) = (points8(a), points8(b)) {
        store8((&mut to[..8]).try_into().unwrap(), vzip1q_s16(a, b));
        store8((&mut to[8..]).try_into().unwrap(), vzip2q_s16(a, b));
        return;
    }
    for (c, (a, b)) in a[..8].iter().zip(&b[..8]).enumerate() {
        to[2 * c] = a.to_i32() as i16;
        to[2 * c + 1] = b.to_i32() as i16;
    }
}

/// Like `write_whole` in the plain code.
#[target_feature(enable = "neon")]
#[inline]
pub(super) fn write_whole<P: Pixel>(dst: &mut PlaneMut<P>, x0: usize, y0: usize, wide: bool, h: usize, out: &[[i16; 8]; 8]) {
    if wide {
        for (g, out) in out.iter().enumerate().take(h) {
            narrow8(dst.row_mut(x0, y0 + g, 8), load8(out));
        }
    } else {
        for (g, out) in out.iter().enumerate().take(h / 2) {
            // Each group is two rows, interleaved pixel by pixel.
            let rows = load8(out);
            narrow4(dst.row_mut(x0, y0 + 2 * g, 4), vuzp1q_s16(rows, rows));
            narrow4(dst.row_mut(x0, y0 + 2 * g + 1, 4), vuzp2q_s16(rows, rows));
        }
    }
}

/// The eight numbers in `values` as pixels, the low bits like `Pixel::from_i32`.
#[target_feature(enable = "neon")]
#[inline]
fn narrow8<P: Pixel>(to: &mut [P], values: int16x8_t) {
    if let Some(to) = same_mut::<P, u8>(to).and_then(|to| to.first_chunk_mut::<8>()) {
        // SAFETY: the array is 8 bytes.
        return unsafe { vst1_u8(to.as_mut_ptr(), vmovn_u16(vreinterpretq_u16_s16(values))) };
    }
    if let Some(to) = same_mut::<P, u16>(to).and_then(|to| to.first_chunk_mut::<8>()) {
        // SAFETY: the array is 16 bytes.
        return unsafe { vst1q_u16(to.as_mut_ptr(), vreinterpretq_u16_s16(values)) };
    }
    let mut wide = [0i16; 8];
    store8(&mut wide, values);
    for (to, value) in to[..8].iter_mut().zip(wide) {
        *to = P::from_i32(i32::from(value));
    }
}

/// Like `narrow8` for the first four numbers.
#[target_feature(enable = "neon")]
#[inline]
fn narrow4<P: Pixel>(to: &mut [P], values: int16x8_t) {
    if let Some(to) = same_mut::<P, u8>(to).and_then(|to| to.first_chunk_mut::<4>()) {
        let mut bytes = [0u8; 8];
        // SAFETY: the array is 8 bytes.
        unsafe { vst1_u8(bytes.as_mut_ptr(), vmovn_u16(vreinterpretq_u16_s16(values))) };
        to.copy_from_slice(&bytes[..4]);
        return;
    }
    if let Some(to) = same_mut::<P, u16>(to).and_then(|to| to.first_chunk_mut::<4>()) {
        // SAFETY: the array is 8 bytes.
        return unsafe { vst1_u16(to.as_mut_ptr(), vget_low_u16(vreinterpretq_u16_s16(values))) };
    }
    let mut wide = [0i16; 8];
    store8(&mut wide, values);
    for (to, value) in to[..4].iter_mut().zip(wide) {
        *to = P::from_i32(i32::from(value));
    }
}

/// Like `filter_block` in the plain code.
#[target_feature(enable = "neon")]
pub(super) fn filter_block(inside: bool, block: &Block, wide: bool, groups: usize, taps: &Taps, out: &mut [[i16; 8]; 8]) {
    let (first, step, layout) = if wide { (WIDE_FIRST, STRIDE, 0) } else { (NARROW_FIRST, 2 * STRIDE, 1) };
    match (inside, taps.primary.threshold != 0, taps.secondary.threshold != 0) {
        (false, ..) => filter_groups::<true, true, true>(block, first, step, groups, layout, taps, out),
        (true, true, true) => filter_groups::<false, true, true>(block, first, step, groups, layout, taps, out),
        (true, true, false) => filter_groups::<false, true, false>(block, first, step, groups, layout, taps, out),
        (true, false, _) => filter_groups::<false, false, true>(block, first, step, groups, layout, taps, out),
    }
}

/// Like `filter_groups` in the plain code.
#[target_feature(enable = "neon")]
#[inline]
fn filter_groups<const EDGE: bool, const PRI: bool, const SEC: bool>(
    block: &Block,
    first: usize,
    step: usize,
    groups: usize,
    layout: usize,
    taps: &Taps,
    out: &mut [[i16; 8]; 8],
) {
    let (primary, secondary) = taps.places.split_at(4);
    for (g, out) in out.iter_mut().enumerate().take(groups) {
        let centre = first + g * step;
        let Some(x) = lanes(block, centre) else { return };
        let mut all = Lanes { x, sum: vdupq_n_s16(0), max: x, min: x };
        if PRI && all.class::<EDGE>(block, centre, layout, primary, &taps.primary).is_none() {
            return;
        }
        if SEC && all.class::<EDGE>(block, centre, layout, secondary, &taps.secondary).is_none() {
            return;
        }
        store8(out, all.finish());
    }
}

/// Eight consecutive pixels in a block.
#[target_feature(enable = "neon")]
#[inline]
fn lanes(block: &Block, at: usize) -> Option<int16x8_t> {
    Some(load8(block.get(at..)?.first_chunk()?))
}

/// Eight pixels that are filtered together: `Lanes` in the plain code.
struct Lanes {
    x: int16x8_t,
    sum: int16x8_t,
    max: int16x8_t,
    min: int16x8_t,
}

impl Lanes {
    /// The primary or the secondary pixels. Pixels with the same weight are added
    /// first and multiplied after: that gives the same number, since everything is
    /// computed modulo two to the power of 16.
    #[target_feature(enable = "neon")]
    #[inline]
    fn class<const EDGE: bool>(
        &mut self,
        block: &Block,
        centre: usize,
        layout: usize,
        places: &[Place],
        strength: &Strength,
    ) -> Option<()> {
        let threshold = vdupq_n_s16(strength.threshold);
        // A shift to the right is a negative shift to the left.
        let shift = vdupq_n_s16(-(strength.shift as i16));
        let (near, far) = places.split_at(places.len() / 2);
        for (places, weight) in [(near, strength.weights[0]), (far, strength.weights[1])] {
            let mut part = vdupq_n_s16(0);
            for place in places {
                let p = lanes(block, centre.wrapping_add_signed(place[layout]))?;
                part = vaddq_s16(part, self.constrain::<EDGE>(p, threshold, shift));
            }
            self.sum = vmlaq_n_s16(self.sum, part, weight);
        }
        Some(())
    }

    /// constrain(p - x) for the pixels `p`, which also count toward the largest and
    /// smallest value. Step by step like `Lanes::add` in the plain code.
    #[target_feature(enable = "neon")]
    #[inline]
    fn constrain<const EDGE: bool>(&mut self, p: int16x8_t, threshold: int16x8_t, shift: int16x8_t) -> int16x8_t {
        let p = if EDGE { vbslq_s16(vceqq_s16(p, vdupq_n_s16(MISSING)), self.x, p) } else { p };
        let diff = vsubq_s16(p, self.x);
        // 0 or -1: the sign is put back without branches.
        let sign = vshrq_n_s16::<15>(diff);
        let size = vabsq_s16(diff);
        let room = vmaxq_s16(vsubq_s16(threshold, vshlq_s16(size, shift)), vdupq_n_s16(0));
        self.max = vmaxq_s16(self.max, p);
        self.min = vminq_s16(self.min, p);
        vsubq_s16(veorq_s16(vminq_s16(room, size), sign), sign)
    }

    /// Clip3( min, max, x + ((8 + sum - (sum < 0)) >> 4) )
    #[target_feature(enable = "neon")]
    #[inline]
    fn finish(&self) -> int16x8_t {
        let rounded = vaddq_s16(vaddq_s16(self.sum, vdupq_n_s16(8)), vshrq_n_s16::<15>(self.sum));
        let value = vaddq_s16(self.x, vshrq_n_s16::<4>(rounded));
        vminq_s16(vmaxq_s16(value, self.min), self.max)
    }
}

/// Eight pixels as the plain code's direction search sees them: shifted down
/// to eight bits and with 128 subtracted. The upper half is zero.
#[target_feature(enable = "neon")]
#[inline]
fn centred<P: Pixel>(px: &[P; 8], bits: u32) -> int8x16_t {
    let low = if let Some(px) = same::<P, u8>(px).and_then(|px| px.first_chunk::<8>()) {
        // SAFETY: the array is 8 bytes.
        let px = unsafe { vld1_u8(px.as_ptr()) };
        if bits == 0 { px } else { vshl_u8(px, vdup_n_s8(-(bits as i8))) }
    } else if let Some(px) = points8(px) {
        // Saturated: what is above 255 becomes 255.
        vqmovn_u16(vshlq_u16(vreinterpretq_u16_s16(px), vdupq_n_s16(-(bits as i16))))
    } else {
        // The decoder has no other types. Compute them like the plain code.
        vmovn_u16(vreinterpretq_u16_s16(load8(&px.map(|from| (from.to_i32() >> bits).min(255) as i16))))
    };
    vcombine_s8(vreinterpret_s8_u8(veor_u8(low, vdup_n_u8(128))), vdup_n_s8(0))
}

/// Moves the pixels `$n` places up or down and fills with zeros.
macro_rules! up {
    ($v:expr, $n:literal) => {
        vextq_s16::<{ 8 - $n }>(vdupq_n_s16(0), $v)
    };
}
macro_rules! down {
    ($v:expr, $n:literal) => {
        vextq_s16::<$n>($v, vdupq_n_s16(0))
    };
}

/// The rows of eight bytes stacked, row k moved k places up:
/// the sum on the first eight places and on those that follow.
#[target_feature(enable = "neon")]
#[inline]
fn skewed8(r: [int8x16_t; 8]) -> (int16x8_t, int16x8_t) {
    let zero = vdupq_n_s8(0);
    let two = |a: int8x16_t, b: int8x16_t| (vaddl_s8(vget_low_s8(a), vget_low_s8(b)), vaddl_high_s8(a, b));
    let sums = [
        two(r[0], vextq_s8::<15>(zero, r[1])),
        two(vextq_s8::<14>(zero, r[2]), vextq_s8::<13>(zero, r[3])),
        two(vextq_s8::<12>(zero, r[4]), vextq_s8::<11>(zero, r[5])),
        two(vextq_s8::<10>(zero, r[6]), vextq_s8::<9>(zero, r[7])),
    ];
    let add = |a: int16x8_t, b: int16x8_t| vaddq_s16(a, b);
    (add(add(sums[0].0, sums[1].0), add(sums[2].0, sums[3].0)), add(add(sums[0].1, sums[1].1), add(sums[2].1, sums[3].1)))
}

/// The same for four rows in 16 bits.
#[target_feature(enable = "neon")]
#[inline]
fn skewed4(r: [int16x8_t; 4]) -> (int16x8_t, int16x8_t) {
    let add = |a: int16x8_t, b: int16x8_t| vaddq_s16(a, b);
    let low = add(add(r[0], up!(r[1], 1)), add(up!(r[2], 2), up!(r[3], 3)));
    let high = add(down!(r[1], 7), add(down!(r[2], 6), down!(r[3], 5)));
    (low, high)
}

/// The pixels in reverse order.
#[target_feature(enable = "neon")]
#[inline]
fn reversed(v: int16x8_t) -> int16x8_t {
    let halves = vrev64q_s16(v);
    vextq_s16::<4>(halves, halves)
}

/// The sum of `(low[k] * low[k] + partner[k] * partner[k]) * weight[k]`.
#[target_feature(enable = "neon")]
#[inline]
fn weigh(low: int16x8_t, partner: int16x8_t, weights_low: [i32; 4], weights_high: [i32; 4]) -> i32 {
    let first = vmlal_s16(vmull_s16(vget_low_s16(low), vget_low_s16(low)), vget_low_s16(partner), vget_low_s16(partner));
    let second = vmlal_high_s16(vmull_high_s16(low, low), partner, partner);
    // SAFETY: the arrays are 16 bytes each.
    let (weights_low, weights_high) = unsafe { (vld1q_s32(weights_low.as_ptr()), vld1q_s32(weights_high.as_ptr())) };
    vaddvq_s32(vmlaq_s32(vmulq_s32(first, weights_low), second, weights_high))
}

fn div(i: usize) -> i32 {
    i32::from(DIV_TABLE[i])
}

/// 7.15.2 for eight rows of eight pixels, like `direction` in the plain code.
///
/// The sums along a direction are up to fifteen and are in two registers,
/// the first eight and the rest. Mirrored directions get the rows in reverse
/// order.
#[target_feature(enable = "neon")]
pub(super) fn direction<P: Pixel>(px: &[&[P; 8]; 8], bits: u32) -> (usize, i32) {
    let zero = vdupq_n_s16(0);
    let y = [
        centred(px[0], bits),
        centred(px[1], bits),
        centred(px[2], bits),
        centred(px[3], bits),
        centred(px[4], bits),
        centred(px[5], bits),
        centred(px[6], bits),
        centred(px[7], bits),
    ];
    // Row k and row k + 4 in a half each.
    let both = |a: int8x16_t, b: int8x16_t| vcombine_s8(vget_low_s8(a), vget_low_s8(b));
    let q = [both(y[0], y[4]), both(y[1], y[5]), both(y[2], y[6]), both(y[3], y[7])];
    // The rows' pixels in pairs: four sums per row. Row k + 4 must be
    // four places further up than row k, and it already is.
    let w = [vpaddlq_s8(q[0]), vpaddlq_s8(q[1]), vpaddlq_s8(q[2]), vpaddlq_s8(q[3])];
    let swap = |v: int16x8_t| vextq_s16::<4>(v, v);
    let mirrored = [swap(w[3]), swap(w[2]), swap(w[1]), swap(w[0])];
    // The rows in pairs.
    let two = |a: int8x16_t, b: int8x16_t| (vaddl_s8(vget_low_s8(a), vget_low_s8(b)), vaddl_high_s8(a, b));
    let ((z0, z2), (z1, z3)) = (two(q[0], q[1]), two(q[2], q[3]));
    let cols = vaddq_s16(vaddq_s16(z0, z1), vaddq_s16(z2, z3));
    // Each row's sum: the pairs are added until there is one place per row.
    let rows = vpaddq_s16(vpaddq_s16(w[0], w[1]), vpaddq_s16(w[2], w[3]));

    let straight = |sums: int16x8_t| weigh(sums, zero, [div(8); 4], [div(8); 4]);
    // Sum i has the same weight as sum 14 - i, and the eighth is alone.
    let diagonal = |(low, high): (int16x8_t, int16x8_t)| {
        weigh(low, vextq_s16::<1>(reversed(high), zero), [div(1), div(2), div(3), div(4)], [div(5), div(6), div(7), div(8)])
    };
    // Sum j has the same weight as sum 10 - j, for the first three.
    let steep = |(low, high): (int16x8_t, int16x8_t)| {
        weigh(low, vextq_s16::<5>(reversed(high), zero), [div(2), div(4), div(6), div(8)], [div(8); 4])
    };
    let cost = [
        diagonal(skewed8(y)),
        steep(skewed4(w)),
        straight(rows),
        steep(skewed4(mirrored)),
        diagonal(skewed8([y[7], y[6], y[5], y[4], y[3], y[2], y[1], y[0]])),
        steep(skewed4([z3, z2, z1, z0])),
        straight(cols),
        steep(skewed4([z0, z1, z2, z3])),
    ];
    strongest(&cost)
}
