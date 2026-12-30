//! The inter prediction kernels for aarch64 with NEON, which every such
//! processor has. They give the same numbers as the plain code in `inter`,
//! which is the model. Every read and write goes through a slice of the right
//! length, so nothing lands outside.
//!
//! Bytes are multiplied by halved taps and added up in 16 bits: all taps in
//! Subpel_Filters are even, so nothing is lost, and the sums fit. 16-bit
//! numbers are multiplied to 32 bits. Sixteen, eight or four outputs are computed
//! at a time, with as many pixels read: nothing is read beyond what the filter
//! needs. Every kernel returns how many columns it did; the plain code does
//! the rest.
//!
//! The functions are marked with NEON so that they may use it without `unsafe`;
//! `unsafe` covers only the pointers.
use super::super::plane::{Pixel, PlaneMut, PlaneRef, same, same_mut};
use std::arch::aarch64::*;

/// 16-bit numbers that may be read and written directly.
trait Word: Copy {}
impl Word for u16 {}
impl Word for i16 {}

/// Four bytes in the lower half; the rest is zero.
#[target_feature(enable = "neon")]
#[inline]
fn load_b4(from: &[u8]) -> uint8x8_t {
    let from: [u8; 4] = from[..4].try_into().unwrap();
    vcreate_u8(u64::from(u32::from_le_bytes(from)))
}

#[target_feature(enable = "neon")]
#[inline]
fn load_b8(from: &[u8]) -> uint8x8_t {
    let from = &from[..8];
    // SAFETY: the slice is 8 bytes.
    unsafe { vld1_u8(from.as_ptr()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn load_b16(from: &[u8]) -> uint8x16_t {
    let from = &from[..16];
    // SAFETY: the slice is 16 bytes.
    unsafe { vld1q_u8(from.as_ptr()) }
}

/// Four numbers in the lower half; the rest is zero.
#[target_feature(enable = "neon")]
#[inline]
fn load_w4<T: Word>(from: &[T]) -> int16x8_t {
    let from = &from[..4];
    // SAFETY: the slice is 8 bytes.
    vcombine_s16(unsafe { vld1_s16(from.as_ptr().cast()) }, vdup_n_s16(0))
}

#[target_feature(enable = "neon")]
#[inline]
fn load_w8<T: Word>(from: &[T]) -> int16x8_t {
    let from = &from[..8];
    // SAFETY: the slice is 16 bytes.
    unsafe { vld1q_s16(from.as_ptr().cast()) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_b4(to: &mut [u8], value: uint8x8_t) {
    to[..4].copy_from_slice(&vget_lane_u32::<0>(vreinterpret_u32_u8(value)).to_le_bytes());
}

#[target_feature(enable = "neon")]
#[inline]
fn store_b8(to: &mut [u8], value: uint8x8_t) {
    let to = &mut to[..8];
    // SAFETY: the slice is 8 bytes.
    unsafe { vst1_u8(to.as_mut_ptr(), value) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_b16(to: &mut [u8], value: uint8x16_t) {
    let to = &mut to[..16];
    // SAFETY: the slice is 16 bytes.
    unsafe { vst1q_u8(to.as_mut_ptr(), value) }
}

/// The first four numbers.
#[target_feature(enable = "neon")]
#[inline]
fn store_w4<T: Word>(to: &mut [T], value: int16x8_t) {
    let to = &mut to[..4];
    // SAFETY: the slice is 8 bytes.
    unsafe { vst1_s16(to.as_mut_ptr().cast(), vget_low_s16(value)) }
}

#[target_feature(enable = "neon")]
#[inline]
fn store_w8<T: Word>(to: &mut [T], value: int16x8_t) {
    let to = &mut to[..8];
    // SAFETY: the slice is 16 bytes.
    unsafe { vst1q_s16(to.as_mut_ptr().cast(), value) }
}

/// The `2 * N` middle taps halved, one per register, and what the sum
/// starts at: bytes are multiplied as signed, as the pixel minus 128, and
/// 128 times the sum of the taps adds back what is then missing.
#[target_feature(enable = "neon")]
#[inline]
fn byte_taps<const N: usize>(taps: &[i16; 8]) -> ([int8x16_t; 8], int16x8_t) {
    let mut halves = [vdupq_n_s8(0); 8];
    let mut total = 0i16;
    for (half, tap) in halves.iter_mut().zip(&taps[4 - N..4 + N]) {
        let tap = (tap >> 1) as i8;
        *half = vdupq_n_s8(tap);
        total = total.wrapping_add(i16::from(tap));
    }
    (halves, vdupq_n_s16(total.wrapping_mul(128)))
}

/// The `2 * N` middle taps, one per register.
#[target_feature(enable = "neon")]
#[inline]
fn word_taps<const N: usize>(taps: &[i16; 8]) -> [int16x8_t; 8] {
    let mut words = [vdupq_n_s16(0); 8];
    for (word, tap) in words.iter_mut().zip(&taps[4 - N..4 + N]) {
        *word = vdupq_n_s16(*tap);
    }
    words
}

/// The sum of halved taps times sixteen bytes for each tap, in 16 bits: the
/// first eight outputs and the last eight. `at(t)` is the pixels that tap `t`
/// is multiplied by.
#[target_feature(enable = "neon")]
#[inline]
fn bytes_sum16<const N: usize>(at: impl Fn(usize) -> uint8x16_t, taps: &[int8x16_t; 8], start: int16x8_t) -> (int16x8_t, int16x8_t) {
    let flip = vdupq_n_u8(128);
    let (mut low, mut high) = (start, start);
    for (t, tap) in taps.iter().enumerate().take(2 * N) {
        let x = vreinterpretq_s8_u8(veorq_u8(at(t), flip));
        low = vmlal_s8(low, vget_low_s8(x), vget_low_s8(*tap));
        high = vmlal_high_s8(high, x, *tap);
    }
    (low, high)
}

/// Like `bytes_sum16` for eight bytes, or four in the lower half.
#[target_feature(enable = "neon")]
#[inline]
fn bytes_sum8<const N: usize>(at: impl Fn(usize) -> uint8x8_t, taps: &[int8x16_t; 8], start: int16x8_t) -> int16x8_t {
    let flip = vdup_n_u8(128);
    let mut sum = start;
    for (t, tap) in taps.iter().enumerate().take(2 * N) {
        sum = vmlal_s8(sum, vreinterpret_s8_u8(veor_u8(at(t), flip)), vget_low_s8(*tap));
    }
    sum
}

/// The sum of taps times eight 16-bit numbers for each tap, plus `add`,
/// shifted right by `shift`, keeping the low 16 bits.
#[target_feature(enable = "neon")]
#[inline]
fn words_sum<const N: usize>(at: impl Fn(usize) -> int16x8_t, taps: &[int16x8_t; 8], add: int32x4_t, shift: int32x4_t) -> int16x8_t {
    let (mut low, mut high) = (add, add);
    for (t, tap) in taps.iter().enumerate().take(2 * N) {
        let x = at(t);
        low = vmlal_s16(low, vget_low_s16(x), vget_low_s16(*tap));
        high = vmlal_high_s16(high, x, *tap);
    }
    vcombine_s16(vmovn_s32(vshlq_s32(low, shift)), vmovn_s32(vshlq_s32(high, shift)))
}

/// `filter_h` in `inter`.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn filter_h<P: Pixel>(
    src: &PlaneRef<'_, P>,
    x0: usize,
    y0: usize,
    w: usize,
    rows: usize,
    taps: &[i16; 8],
    n: usize,
    round0: u32,
    bias: i32,
    out: &mut [i16],
) -> usize {
    if P::BYTES == 1 {
        // Halved taps: ( 2 * s + 4 ) >> 3 is ( s + 2 ) >> 2.
        if round0 != 3 {
            return 0;
        }
        let line = |r: usize| same::<P, u8>(src.row(y0 + r)).unwrap_or_default();
        match n {
            2 => h_bytes::<2>(line, x0, w, rows, taps, bias, out),
            3 => h_bytes::<3>(line, x0, w, rows, taps, bias, out),
            _ => h_bytes::<4>(line, x0, w, rows, taps, bias, out),
        }
    } else {
        let line = |r: usize| same::<P, u16>(src.row(y0 + r)).unwrap_or_default();
        match n {
            2 => h_words::<2>(line, x0, w, rows, taps, round0, bias, out),
            3 => h_words::<3>(line, x0, w, rows, taps, round0, bias, out),
            _ => h_words::<4>(line, x0, w, rows, taps, round0, bias, out),
        }
    }
}

/// Horizontally over bytes, with the rounding for eight bits.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
fn h_bytes<'a, const N: usize>(
    line: impl Fn(usize) -> &'a [u8],
    x0: usize,
    w: usize,
    rows: usize,
    taps: &[i16; 8],
    bias: i32,
    out: &mut [i16],
) -> usize {
    let (taps, start) = byte_taps::<N>(taps);
    let bias = vdupq_n_s16(bias as i16);
    let finish = |sum: int16x8_t| vsubq_s16(vrshrq_n_s16::<2>(sum), bias);
    let mut done = 0;
    for (r, out) in out.chunks_exact_mut(w).take(rows).enumerate() {
        let line = &line(r)[x0 + 1 - N..x0 + w + N];
        let mut c = 0;
        while c + 16 <= w {
            // Everything the block reads, so that the length is checked once.
            let part = &line[c..c + 15 + 2 * N];
            let (low, high) = bytes_sum16::<N>(|t| load_b16(&part[t..t + 16]), &taps, start);
            store_w8(&mut out[c..c + 8], finish(low));
            store_w8(&mut out[c + 8..c + 16], finish(high));
            c += 16;
        }
        if c + 8 <= w {
            let part = &line[c..c + 7 + 2 * N];
            let sum = bytes_sum8::<N>(|t| load_b8(&part[t..t + 8]), &taps, start);
            store_w8(&mut out[c..c + 8], finish(sum));
            c += 8;
        }
        if c + 4 <= w {
            let part = &line[c..c + 3 + 2 * N];
            let sum = bytes_sum8::<N>(|t| load_b4(&part[t..t + 4]), &taps, start);
            store_w4(&mut out[c..c + 4], finish(sum));
            c += 4;
        }
        done = c;
    }
    done
}

/// Horizontally over 16-bit pixels.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
fn h_words<'a, const N: usize>(
    line: impl Fn(usize) -> &'a [u16],
    x0: usize,
    w: usize,
    rows: usize,
    taps: &[i16; 8],
    round0: u32,
    bias: i32,
    out: &mut [i16],
) -> usize {
    let taps = &word_taps::<N>(taps);
    let add = vdupq_n_s32((1 << round0) >> 1);
    let shift = vdupq_n_s32(-(round0 as i32));
    let bias = vdupq_n_s16(bias as i16);
    let mut done = 0;
    for (r, out) in out.chunks_exact_mut(w).take(rows).enumerate() {
        let line = &line(r)[x0 + 1 - N..x0 + w + N];
        let mut c = 0;
        while c + 8 <= w {
            // Everything the block reads, so that the length is checked once.
            let part = &line[c..c + 7 + 2 * N];
            let value = words_sum::<N>(|t| load_w8(&part[t..t + 8]), taps, add, shift);
            store_w8(&mut out[c..c + 8], vsubq_s16(value, bias));
            c += 8;
        }
        if c + 4 <= w {
            let part = &line[c..c + 3 + 2 * N];
            let value = words_sum::<N>(|t| load_w4(&part[t..t + 4]), taps, add, shift);
            store_w4(&mut out[c..c + 4], vsubq_s16(value, bias));
            c += 4;
        }
        done = c;
    }
    done
}

/// `filter_v_inter` in `inter`: `out` becomes ( sum + add ) >> shift.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn filter_v_inter(inter: &[i16], w: usize, h: usize, taps: &[i16; 8], n: usize, add: i32, shift: u32, out: &mut [i16]) -> usize {
    let row = |i: usize| &inter[i * w..(i + 1) * w];
    match n {
        2 => v_words::<i16, 2>(row, w, h, taps, add, shift, out),
        3 => v_words::<i16, 3>(row, w, h, taps, add, shift, out),
        _ => v_words::<i16, 4>(row, w, h, taps, add, shift, out),
    }
}

/// `filter_v_pixels` in `inter`: `out` becomes Round2( sum, shift ) - bias.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn filter_v_pixels<P: Pixel>(
    src: &PlaneRef<'_, P>,
    x0: usize,
    y0: usize,
    w: usize,
    h: usize,
    taps: &[i16; 8],
    n: usize,
    shift: u32,
    bias: i32,
    out: &mut [i16],
) -> usize {
    if P::BYTES == 1 {
        // Halved taps require a shift to take the other half from.
        if !(2..=15).contains(&shift) {
            return 0;
        }
        let row = |i: usize| &same::<P, u8>(src.row(y0 + 1 - n + i)).unwrap_or_default()[x0..x0 + w];
        match n {
            2 => v_bytes::<2>(row, w, h, taps, shift, bias, out),
            3 => v_bytes::<3>(row, w, h, taps, shift, bias, out),
            _ => v_bytes::<4>(row, w, h, taps, shift, bias, out),
        }
    } else {
        let add = ((1 << shift) >> 1) - (bias << shift);
        let row = |i: usize| &same::<P, u16>(src.row(y0 + 1 - n + i)).unwrap_or_default()[x0..x0 + w];
        match n {
            2 => v_words::<u16, 2>(row, w, h, taps, add, shift, out),
            3 => v_words::<u16, 3>(row, w, h, taps, add, shift, out),
            _ => v_words::<u16, 4>(row, w, h, taps, add, shift, out),
        }
    }
}

/// Vertically over bytes: `row(i)` is row `i` of what is read, `w` bytes.
/// `out` becomes ( ( half the sum + rounding ) >> ( shift - 1 ) ) - bias.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
fn v_bytes<'a, const N: usize>(
    row: impl Fn(usize) -> &'a [u8],
    w: usize,
    h: usize,
    taps: &[i16; 8],
    shift: u32,
    bias: i32,
    out: &mut [i16],
) -> usize {
    let (taps, start) = byte_taps::<N>(taps);
    let shift = vdupq_n_s16(1 - shift as i16);
    let bias = vdupq_n_s16(bias as i16);
    let finish = |sum: int16x8_t| vsubq_s16(vrshlq_s16(sum, shift), bias);
    let mut done = 0;
    for (r, out) in out.chunks_exact_mut(w).take(h).enumerate() {
        let mut lines = [row(r); 8];
        for (t, line) in lines.iter_mut().enumerate().take(2 * N).skip(1) {
            *line = row(r + t);
        }
        let mut c = 0;
        while c + 16 <= w {
            let (low, high) = bytes_sum16::<N>(|t| load_b16(&lines[t][c..c + 16]), &taps, start);
            store_w8(&mut out[c..c + 8], finish(low));
            store_w8(&mut out[c + 8..c + 16], finish(high));
            c += 16;
        }
        if c + 8 <= w {
            let sum = bytes_sum8::<N>(|t| load_b8(&lines[t][c..c + 8]), &taps, start);
            store_w8(&mut out[c..c + 8], finish(sum));
            c += 8;
        }
        if c + 4 <= w {
            let sum = bytes_sum8::<N>(|t| load_b4(&lines[t][c..c + 4]), &taps, start);
            store_w4(&mut out[c..c + 4], finish(sum));
            c += 4;
        }
        done = c;
    }
    done
}

/// Vertically over 16-bit numbers. `out` becomes ( sum + add ) >> shift.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
fn v_words<'a, T: Word + 'a, const N: usize>(
    row: impl Fn(usize) -> &'a [T],
    w: usize,
    h: usize,
    taps: &[i16; 8],
    add: i32,
    shift: u32,
    out: &mut [i16],
) -> usize {
    let taps = &word_taps::<N>(taps);
    let add = vdupq_n_s32(add);
    let shift = vdupq_n_s32(-(shift as i32));
    let mut done = 0;
    for (r, out) in out.chunks_exact_mut(w).take(h).enumerate() {
        let mut lines = [row(r); 8];
        for (t, line) in lines.iter_mut().enumerate().take(2 * N).skip(1) {
            *line = row(r + t);
        }
        let mut c = 0;
        while c + 8 <= w {
            let value = words_sum::<N>(|t| load_w8(&lines[t][c..c + 8]), taps, add, shift);
            store_w8(&mut out[c..c + 8], value);
            c += 8;
        }
        if c + 4 <= w {
            let value = words_sum::<N>(|t| load_w4(&lines[t][c..c + 4]), taps, add, shift);
            store_w4(&mut out[c..c + 4], value);
            c += 4;
        }
        done = c;
    }
    done
}

/// `copy_scaled` in `inter`.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn copy_scaled<P: Pixel>(src: &PlaneRef<'_, P>, x0: usize, y0: usize, w: usize, h: usize, post: u32, bias: i32, out: &mut [i16]) -> usize {
    if post > 15 {
        return 0;
    }
    let shift = vdupq_n_s16(post as i16);
    let bias = vdupq_n_s16(bias as i16);
    let finish = |value: int16x8_t| vsubq_s16(vshlq_s16(value, shift), bias);
    let mut done = 0;
    for (r, out) in out.chunks_exact_mut(w).take(h).enumerate() {
        let mut c = 0;
        if P::BYTES == 1 {
            let line = &same::<P, u8>(src.row(y0 + r)).unwrap_or_default()[x0..x0 + w];
            let widen = |value: uint8x8_t| vreinterpretq_s16_u16(vmovl_u8(value));
            while c + 8 <= w {
                store_w8(&mut out[c..c + 8], finish(widen(load_b8(&line[c..c + 8]))));
                c += 8;
            }
            if c + 4 <= w {
                store_w4(&mut out[c..c + 4], finish(widen(load_b4(&line[c..c + 4]))));
                c += 4;
            }
        } else {
            let line = &same::<P, u16>(src.row(y0 + r)).unwrap_or_default()[x0..x0 + w];
            while c + 8 <= w {
                store_w8(&mut out[c..c + 8], finish(load_w8(&line[c..c + 8])));
                c += 8;
            }
            if c + 4 <= w {
                store_w4(&mut out[c..c + 4], finish(load_w4(&line[c..c + 4])));
                c += 4;
            }
        }
        done = c;
    }
    done
}

/// Writes 16-bit numbers as pixels, clipped to 0..=max, to the block
/// with its corner at (x, y) in `dst`: `eight(r, c)` gives the numbers for the eight
/// columns from `c` on row `r`, and `four` for four, in the lower half. Returns
/// the columns that were done.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
#[inline]
fn put_rows<P: Pixel>(
    w: usize,
    h: usize,
    dst: &mut PlaneMut<'_, P>,
    x: usize,
    y: usize,
    max: i32,
    eight: impl Fn(usize, usize) -> int16x8_t,
    four: impl Fn(usize, usize) -> int16x8_t,
) -> usize {
    let mut done = 0;
    for r in 0..h {
        let mut c = 0;
        if P::BYTES == 1 {
            let Some(row) = same_mut::<P, u8>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = vdup_n_u8(max as u8);
            while c + 8 <= w {
                store_b8(&mut row[c..c + 8], vmin_u8(vqmovun_s16(eight(r, c)), max));
                c += 8;
            }
            if c + 4 <= w {
                store_b4(&mut row[c..c + 4], vmin_u8(vqmovun_s16(four(r, c)), max));
                c += 4;
            }
        } else {
            let Some(row) = same_mut::<P, u16>(dst.row_mut(x, y + r, w)) else { return 0 };
            let (zero, max) = (vdupq_n_s16(0), vdupq_n_s16(max as i16));
            while c + 8 <= w {
                store_w8(&mut row[c..c + 8], vminq_s16(vmaxq_s16(eight(r, c), zero), max));
                c += 8;
            }
            if c + 4 <= w {
                store_w4(&mut row[c..c + 4], vminq_s16(vmaxq_s16(four(r, c), zero), max));
                c += 4;
            }
        }
        done = c;
    }
    done
}

/// `put_clip` in `inter`.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn put_clip<P: Pixel>(pred: &[i16], w: usize, h: usize, shift: u32, dst: &mut PlaneMut<'_, P>, x: usize, y: usize, max: i32) -> usize {
    let top = if P::BYTES == 1 { 255 } else { i32::from(i16::MAX) };
    if !(0..=top).contains(&max) || shift > 14 {
        return 0;
    }
    let h = h.min(pred.len() / w);
    let shift = vdupq_n_s16(-(shift as i16));
    let round = |value: int16x8_t| vrshlq_s16(value, shift);
    let at = |r: usize, c: usize| r * w + c;
    put_rows(
        w,
        h,
        dst,
        x,
        y,
        max,
        |r, c| round(load_w8(&pred[at(r, c)..at(r, c) + 8])),
        |r, c| round(load_w4(&pred[at(r, c)..at(r, c) + 4])),
    )
}

/// `put_weighted` in `inter`. The average for eight bits is computed in 16 bits:
/// the sum of two predictions fits there (the test
/// `forutsagelsen_ryms_i_16_bitar`). Everything else is multiplied to 32 bits.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn put_weighted<P: Pixel>(
    pred0: &[i16],
    pred1: &[i16],
    w: usize,
    h: usize,
    weights: (i32, i32),
    shift: u32,
    bias: i32,
    dst: &mut PlaneMut<'_, P>,
    x: usize,
    y: usize,
    max: i32,
) -> usize {
    let top = if P::BYTES == 1 { 255 } else { i32::from(i16::MAX) };
    let small = |v: i32| (-(1 << 15)..1 << 15).contains(&v);
    if !(0..=top).contains(&max) || !small(weights.0) || !small(weights.1) || !small(bias) || shift > 30 {
        return 0;
    }
    let h = h.min(pred0.len() / w).min(pred1.len() / w);
    let add = (weights.0 + weights.1) * bias + ((1 << shift) >> 1);
    let at = |r: usize, c: usize| r * w + c;
    if P::BYTES == 1 && weights == (1, 1) && small(add) {
        let (add, shift) = (vdupq_n_s16(add as i16), vdupq_n_s16(-(shift as i16)));
        let mean = |a: int16x8_t, b: int16x8_t| vshlq_s16(vaddq_s16(vaddq_s16(a, b), add), shift);
        return put_rows(
            w,
            h,
            dst,
            x,
            y,
            max,
            |r, c| mean(load_w8(&pred0[at(r, c)..at(r, c) + 8]), load_w8(&pred1[at(r, c)..at(r, c) + 8])),
            |r, c| mean(load_w4(&pred0[at(r, c)..at(r, c) + 4]), load_w4(&pred1[at(r, c)..at(r, c) + 4])),
        );
    }
    let (add, shift) = (vdupq_n_s32(add), vdupq_n_s32(-(shift as i32)));
    let (w0, w1) = (weights.0 as i16, weights.1 as i16);
    // Saturated to 16 bits: it is clipped to 0..=max anyway, which is smaller.
    let weigh = |a: int16x8_t, b: int16x8_t| {
        let low = vmlal_n_s16(vmlal_n_s16(add, vget_low_s16(a), w0), vget_low_s16(b), w1);
        let high = vmlal_high_n_s16(vmlal_high_n_s16(add, a, w0), b, w1);
        vcombine_s16(vqmovn_s32(vshlq_s32(low, shift)), vqmovn_s32(vshlq_s32(high, shift)))
    };
    put_rows(
        w,
        h,
        dst,
        x,
        y,
        max,
        |r, c| weigh(load_w8(&pred0[at(r, c)..at(r, c) + 8]), load_w8(&pred1[at(r, c)..at(r, c) + 8])),
        |r, c| weigh(load_w4(&pred0[at(r, c)..at(r, c) + 4]), load_w4(&pred1[at(r, c)..at(r, c) + 4])),
    )
}

/// `put_average_pixels` in `inter`: the rounding average is exactly
/// ( a + b + 1 ) >> 1.
#[target_feature(enable = "neon")]
#[allow(clippy::too_many_arguments)]
pub(super) fn put_average_pixels<P: Pixel>(
    src0: &PlaneRef<'_, P>,
    at0: (usize, usize),
    src1: &PlaneRef<'_, P>,
    at1: (usize, usize),
    w: usize,
    h: usize,
    dst: &mut PlaneMut<'_, P>,
    x: usize,
    y: usize,
    max: i32,
) -> usize {
    let top = if P::BYTES == 1 { 255 } else { 65535 };
    if !(0..=top).contains(&max) {
        return 0;
    }
    let mut done = 0;
    for r in 0..h {
        let mut c = 0;
        if P::BYTES == 1 {
            let line0 = &same::<P, u8>(src0.row(at0.1 + r)).unwrap_or_default()[at0.0..at0.0 + w];
            let line1 = &same::<P, u8>(src1.row(at1.1 + r)).unwrap_or_default()[at1.0..at1.0 + w];
            let Some(row) = same_mut::<P, u8>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = vdupq_n_u8(max as u8);
            while c + 16 <= w {
                let value = vrhaddq_u8(load_b16(&line0[c..c + 16]), load_b16(&line1[c..c + 16]));
                store_b16(&mut row[c..c + 16], vminq_u8(value, max));
                c += 16;
            }
            if c + 8 <= w {
                let value = vrhadd_u8(load_b8(&line0[c..c + 8]), load_b8(&line1[c..c + 8]));
                store_b8(&mut row[c..c + 8], vmin_u8(value, vget_low_u8(max)));
                c += 8;
            }
            if c + 4 <= w {
                let value = vrhadd_u8(load_b4(&line0[c..c + 4]), load_b4(&line1[c..c + 4]));
                store_b4(&mut row[c..c + 4], vmin_u8(value, vget_low_u8(max)));
                c += 4;
            }
        } else {
            let line0 = &same::<P, u16>(src0.row(at0.1 + r)).unwrap_or_default()[at0.0..at0.0 + w];
            let line1 = &same::<P, u16>(src1.row(at1.1 + r)).unwrap_or_default()[at1.0..at1.0 + w];
            let Some(row) = same_mut::<P, u16>(dst.row_mut(x, y + r, w)) else { return 0 };
            let max = vdupq_n_u16(max as u16);
            let mean = |a: int16x8_t, b: int16x8_t| {
                let value = vrhaddq_u16(vreinterpretq_u16_s16(a), vreinterpretq_u16_s16(b));
                vreinterpretq_s16_u16(vminq_u16(value, max))
            };
            while c + 8 <= w {
                store_w8(&mut row[c..c + 8], mean(load_w8(&line0[c..c + 8]), load_w8(&line1[c..c + 8])));
                c += 8;
            }
            if c + 4 <= w {
                store_w4(&mut row[c..c + 4], mean(load_w4(&line0[c..c + 4]), load_w4(&line1[c..c + 4])));
                c += 4;
            }
        }
        done = c;
    }
    done
}

/// `N` 16-bit numbers, sixteen in two registers and fewer in the first: the rest
/// is zero.
#[target_feature(enable = "neon")]
#[inline]
fn words<const N: usize, T: Word>(from: &[T]) -> [int16x8_t; 2] {
    match N {
        16 => {
            let from = &from[..16];
            [load_w8(&from[..8]), load_w8(&from[8..])]
        }
        8 => [load_w8(from), vdupq_n_s16(0)],
        _ => [load_w4(from), vdupq_n_s16(0)],
    }
}

/// `N` bytes, as 16-bit numbers.
#[target_feature(enable = "neon")]
#[inline]
fn wide<const N: usize>(from: &[u8]) -> [int16x8_t; 2] {
    let widen = |value: uint8x8_t| vreinterpretq_s16_u16(vmovl_u8(value));
    match N {
        16 => {
            let value = load_b16(from);
            [widen(vget_low_u8(value)), vreinterpretq_s16_u16(vmovl_high_u8(value))]
        }
        8 => [widen(load_b8(from)), vdupq_n_s16(0)],
        _ => [widen(load_b4(from)), vdupq_n_s16(0)],
    }
}

/// `N` pixels, as 16-bit numbers.
#[target_feature(enable = "neon")]
#[inline]
fn points<const N: usize, P: Pixel>(row: &[P]) -> [int16x8_t; 2] {
    if P::BYTES == 1 { wide::<N>(same::<P, u8>(row).unwrap_or_default()) } else { words::<N, u16>(same::<P, u16>(row).unwrap_or_default()) }
}

/// Writes `N` numbers as pixels. They must already be within the bit depth.
#[target_feature(enable = "neon")]
#[inline]
fn put<const N: usize, P: Pixel>(row: &mut [P], value: [int16x8_t; 2]) {
    if P::BYTES == 1 {
        let row = same_mut::<P, u8>(row).unwrap_or_default();
        match N {
            16 => store_b16(row, vqmovun_high_s16(vqmovun_s16(value[0]), value[1])),
            8 => store_b8(row, vqmovun_s16(value[0])),
            _ => store_b4(row, vqmovun_s16(value[0])),
        }
    } else {
        let row = same_mut::<P, u16>(row).unwrap_or_default();
        match N {
            16 => {
                let row = &mut row[..16];
                store_w8(&mut row[..8], value[0]);
                store_w8(&mut row[8..], value[1]);
            }
            8 => store_w8(row, value[0]),
            _ => store_w4(row, value[0]),
        }
    }
}

/// Runs `$step::<N>(c)` over `$w` columns, sixteen, eight and four at a time.
/// Gives how many columns that was.
macro_rules! across {
    ($w:expr, $step:ident) => {{
        let mut c = 0;
        while c + 16 <= $w {
            $step!(16, c);
            c += 16;
        }
        if c + 8 <= $w {
            $step!(8, c);
            c += 8;
        }
        if c + 4 <= $w {
            $step!(4, c);
            c += 4;
        }
        c
    }};
}

/// `$body` for each of the registers that `$n` numbers lie in; the other
/// becomes zero when they fit in one.
macro_rules! halves {
    ($n:literal, $i:ident => $body:expr) => {
        [
            {
                let $i = 0;
                $body
            },
            if $n == 16 {
                let $i = 1;
                $body
            } else {
                vdupq_n_s16(0)
            },
        ]
    };
}

/// `blend_two` in `inter`.
#[target_feature(enable = "neon")]
pub(super) fn blend_two<P: Pixel>(line0: &[i16], line1: &[i16], mask: &[u8], shift: u32, bias: i32, max: i32, row: &mut [P]) -> usize {
    if P::BYTES > 2 || !(0..=if P::BYTES == 1 { 255 } else { 32767 }).contains(&max) || !(1..=16).contains(&shift) {
        return 0;
    }
    let (add, count) = (vdupq_n_s32(64 * bias + ((1 << shift) >> 1)), vdupq_n_s32(-(shift as i32)));
    let (all, top) = (vdupq_n_s16(64), vdupq_n_s16(max as i16));
    let weigh = |a: int16x8_t, b: int16x8_t, m: int16x8_t| {
        let rest = vsubq_s16(all, m);
        let low = vmlal_s16(vmlal_s16(add, vget_low_s16(a), vget_low_s16(m)), vget_low_s16(b), vget_low_s16(rest));
        let high = vmlal_high_s16(vmlal_high_s16(add, a, m), b, rest);
        // Saturated both ways: at least zero, and what is too large is clipped.
        let value = vqmovun_high_s32(vqmovun_s32(vshlq_s32(low, count)), vshlq_s32(high, count));
        vreinterpretq_s16_u16(vminq_u16(value, vreinterpretq_u16_s16(top)))
    };
    macro_rules! step {
        ($n:literal, $c:ident) => {
            let (a, b, m) = (words::<$n, i16>(&line0[$c..]), words::<$n, i16>(&line1[$c..]), wide::<$n>(&mask[$c..]));
            put::<$n, P>(&mut row[$c..], halves!($n, i => weigh(a[i], b[i], m[i])));
        };
    }
    across!(row.len(), step)
}

/// `blend_over` in `inter`.
#[target_feature(enable = "neon")]
pub(super) fn blend_over<P: Pixel>(line: &[i16], mask: &[u8], post: u32, bias: i32, max: i32, row: &mut [P]) -> usize {
    let half = bias + ((1 << post.min(15)) >> 1);
    if P::BYTES > 2 || !(0..=if P::BYTES == 1 { 255 } else { 32767 }).contains(&max) || post > 14 || max > 32767 >> post || !(0..1 << 15).contains(&half) {
        return 0;
    }
    let (add, count) = (vdupq_n_s16(half as i16), vdupq_n_s16(-(post as i16)));
    let (all, top) = (vdupq_n_s16(64), vdupq_n_s16(max as i16));
    let weigh = |line: int16x8_t, m: int16x8_t, old: int16x8_t| {
        // The sum saturates only where the number is clipped to `max` anyway, checked above.
        let new = vminq_s16(vmaxq_s16(vshlq_s16(vqaddq_s16(line, add), count), vdupq_n_s16(0)), top);
        let rest = vsubq_s16(all, m);
        if P::BYTES == 1 {
            // With eight bits the sum fits in 16.
            return vrshrq_n_s16::<6>(vmlaq_s16(vmulq_s16(old, m), new, rest));
        }
        let low = vmlal_s16(vmull_s16(vget_low_s16(old), vget_low_s16(m)), vget_low_s16(new), vget_low_s16(rest));
        let high = vmlal_high_s16(vmull_high_s16(old, m), new, rest);
        vrshrn_high_n_s32::<6>(vrshrn_n_s32::<6>(low), high)
    };
    macro_rules! step {
        ($n:literal, $c:ident) => {
            let (line, m, old) = (words::<$n, i16>(&line[$c..]), wide::<$n>(&mask[$c..]), points::<$n, P>(&row[$c..]));
            put::<$n, P>(&mut row[$c..], halves!($n, i => weigh(line[i], m[i], old[i])));
        };
    }
    across!(row.len(), step)
}

/// `difference_mask` in `inter`: 7.11.3.12 for as many pixels as divide
/// evenly.
#[target_feature(enable = "neon")]
pub(super) fn difference_mask(pred0: &[i16], pred1: &[i16], mask: &mut [u8], round: u32, mask_type: bool) -> usize {
    if !(1..=15).contains(&round) {
        return 0;
    }
    let count = vdupq_n_s16(-(round as i16));
    let (base, all) = (vdupq_n_s16(38), vdupq_n_s16(64));
    let weigh = |a: int16x8_t, b: int16x8_t| {
        // The difference can be larger than 32767, but fits unsigned.
        let diff = vrshlq_u16(vreinterpretq_u16_s16(vabdq_s16(a, b)), count);
        let value = vminq_s16(vsraq_n_s16::<4>(base, vreinterpretq_s16_u16(diff)), all);
        if mask_type { vsubq_s16(all, value) } else { value }
    };
    macro_rules! step {
        ($n:literal, $c:ident) => {
            let (a, b) = (words::<$n, i16>(&pred0[$c..]), words::<$n, i16>(&pred1[$c..]));
            put::<$n, u8>(&mut mask[$c..], halves!($n, i => weigh(a[i], b[i])));
        };
    }
    across!(mask.len(), step)
}

/// The average of four mask values, two from each row: `halve_mask` in
/// `inter`.
#[target_feature(enable = "neon")]
pub(super) fn halve_mask(upper: &[u8], lower: &[u8], out: &mut [u8]) -> usize {
    let sum = |a: uint8x16_t, b: uint8x16_t| vpadalq_u8(vpaddlq_u8(a), b);
    let mut c = 0;
    while c + 16 <= out.len() {
        let (a, b) = (&upper[2 * c..2 * c + 32], &lower[2 * c..2 * c + 32]);
        let (low, high) = (sum(load_b16(&a[..16]), load_b16(&b[..16])), sum(load_b16(&a[16..]), load_b16(&b[16..])));
        store_b16(&mut out[c..], vrshrn_high_n_u16::<2>(vrshrn_n_u16::<2>(low), high));
        c += 16;
    }
    if c + 8 <= out.len() {
        store_b8(&mut out[c..], vrshrn_n_u16::<2>(sum(load_b16(&upper[2 * c..]), load_b16(&lower[2 * c..]))));
        c += 8;
    }
    if c + 4 <= out.len() {
        let value = vpadal_u8(vpaddl_u8(load_b8(&upper[2 * c..])), load_b8(&lower[2 * c..]));
        store_b4(&mut out[c..], vrshrn_n_u16::<2>(vcombine_u16(value, value)));
        c += 4;
    }
    c
}
