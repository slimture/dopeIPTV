//! Intra prediction (7.11.2) and chroma from luma (7.11.5). A block is
//! predicted from the pixels just above it and to its left, which are already
//! decoded. What the standard reads from global variables comes in here as
//! parameters.
use super::consts::{
    ANGLE_STEP, D67_PRED, DC_PRED, INTRA_FILTER_SCALE_BITS, INTRA_FRAME, MAX_ANGLE_DELTA, MI_SIZE, PAETH_PRED,
    SMOOTH_H_PRED, SMOOTH_PRED, SMOOTH_V_PRED, V_PRED,
};
use super::cpu::{self, Level};
use super::plane::{Pixel, PlaneMut, PlaneRef};
use super::tables::{
    DR_INTRA_DERIVATIVE, INTRA_EDGE_KERNEL, INTRA_FILTER_TAPS, MODE_TO_ANGLE, SM_WEIGHTS_TX_4X4, SM_WEIGHTS_TX_8X8,
    SM_WEIGHTS_TX_16X16, SM_WEIGHTS_TX_32X32, SM_WEIGHTS_TX_64X64,
};
use super::types::{Mi, MiView};

#[cfg(target_arch = "x86_64")]
#[path = "intra_x86.rs"]
mod x86;
/// `x86` for processors without AVX2, see build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/intra_sse.rs"));
}

/// What 7.11.2 reads besides its inputs. Applies to one plane in one block.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct IntraParams {
    /// 0 is luma, 1 and 2 the chroma planes.
    pub plane: u8,
    /// subsampling_x and subsampling_y, 0 or 1. Read only for the chroma planes.
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    /// BitDepth: 8 with `u8`, otherwise 10 or 12.
    pub bit_depth: u8,
    /// MiCols and MiRows for the whole picture.
    pub mi_cols: usize,
    pub mi_rows: usize,
    pub enable_intra_edge_filter: bool,
    /// AngleDeltaY for luma and AngleDeltaUV for the chroma planes, -3 to 3.
    pub angle_delta: i8,
    /// use_filter_intra. Applies only to luma.
    pub use_filter_intra: bool,
    /// filter_intra_mode, 0 to 4.
    pub filter_intra_mode: u8,
    /// The answer from `filter_type` (7.11.2.8). Read only for slanted angles when
    /// the edge filter is on.
    pub filter_type: bool,
}

/// What 7.11.5 reads besides its inputs.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct CflParams {
    /// CflAlphaU for plane 1 and CflAlphaV for plane 2, -16 to 16.
    pub alpha: i8,
    /// MaxLumaW and MaxLumaH: luma is predicted this far in the block.
    pub max_luma_w: usize,
    pub max_luma_h: usize,
    /// subsampling_x and subsampling_y, 0 or 1.
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    /// BitDepth: 8 with `u8`, otherwise 10 or 12.
    pub bit_depth: u8,
}

/// The edges lie in arrays where position `EDGE_PAD + i` is the standard's
/// AboveRow[ i ] or LeftCol[ i ]. Before 0 the corner (-1) is needed, and after
/// upsampling also -2. From 0 on, at most the width plus the height is needed.
const EDGE_PAD: usize = 2;
const EDGE_LEN: usize = EDGE_PAD + 2 * 64;
type Edge<P> = [P; EDGE_LEN];

/// The block being predicted, and what is computed once for it.
struct Block<'a, P> {
    /// The row above the block, over the full width of the plane from `over_x`.
    over: &'a [P],
    over_x: usize,
    x: usize,
    y: usize,
    w: usize,
    h: usize,
    log2_w: usize,
    log2_h: usize,
    have_left: bool,
    have_above: bool,
    have_above_rt: bool,
    have_below_lft: bool,
    /// maxX and maxY: the last pixels in the picture.
    max_x: usize,
    max_y: usize,
    /// 1 << ( BitDepth - 1 ).
    mid: i32,
    /// The largest a pixel can be (Clip1).
    max: i32,
}

impl<P: Pixel> Block<'_, P> {
    /// The pixel in column x on the row above.
    #[inline(always)]
    fn over(&self, x: usize) -> P {
        self.over[x - self.over_x]
    }
}

/// The bit depth the computation uses. A byte holds only eight bits.
fn bit_depth_for<P: Pixel>(bit_depth: u8) -> u32 {
    if P::BYTES == 1 { 8 } else { u32::from(bit_depth).clamp(8, 12) }
}

#[inline(always)]
fn round2_signed(value: i32, bits: i32) -> i32 {
    let half = 1 << (bits - 1);
    if value >= 0 { (value + half) >> bits } else { -((half - value) >> bits) }
}

/// 7.11.2. Predicts the block with its corner at (x, y) and the sides `1 << log2_w` and
/// `1 << log2_h` from the pixels above it and to its left in the same plane.
///
/// `mode` is DC_PRED to PAETH_PRED. For chroma from luma, DC_PRED is given, and then
/// `predict_chroma_from_luma` is called. The flags are the ones the syntax computes
/// in transform_block and compute_prediction (5.11.33 to 5.11.35).
///
/// `top` is the row just above the block and the column it starts at, when the one
/// in `frame` may already have been changed by the filters.
///
/// Preconditions: the sides are 4 to 64 pixels, the block fits in the plane and
/// starts inside the picture (x <= maxX and y <= maxY), and the pixels the flags
/// promise are decoded. With other values nothing at all or a wrong picture is written, but
/// nothing is read or written outside the plane.
#[allow(clippy::too_many_arguments)]
pub fn predict_intra<P: Pixel>(
    frame: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    have_left: bool,
    have_above: bool,
    have_above_rt: bool,
    have_below_lft: bool,
    mode: u8,
    log2_w: usize,
    log2_h: usize,
    top: Option<(&[P], usize)>,
    p: &IntraParams,
) {
    predict_intra_at(cpu::level(), frame, x, y, have_left, have_above, have_above_rt, have_below_lft, mode, log2_w, log2_h, top, p);
}

/// `predict_intra` on a given path.
#[allow(clippy::too_many_arguments)]
fn predict_intra_at<P: Pixel>(
    level: Level,
    frame: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    have_left: bool,
    have_above: bool,
    have_above_rt: bool,
    have_below_lft: bool,
    mode: u8,
    log2_w: usize,
    log2_h: usize,
    top: Option<(&[P], usize)>,
    p: &IntraParams,
) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: the path comes from `cpu`, so the processor supports it.
    cpu::on_x86!(level, k => return unsafe { k::predict_intra(frame, x, y, have_left, have_above, have_above_rt, have_below_lft, mode, log2_w, log2_h, top, p) });
    let _ = level;
    predict_intra_plain(frame, x, y, have_left, have_above, have_above_rt, have_below_lft, mode, log2_w, log2_h, top, p);
}

/// `predict_intra` for all processors.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn predict_intra_plain<P: Pixel>(
    frame: &mut PlaneMut<P>,
    x: usize,
    y: usize,
    have_left: bool,
    have_above: bool,
    have_above_rt: bool,
    have_below_lft: bool,
    mode: u8,
    log2_w: usize,
    log2_h: usize,
    top: Option<(&[P], usize)>,
    p: &IntraParams,
) {
    if !(2..=6).contains(&log2_w) || !(2..=6).contains(&log2_h) || mode > PAETH_PRED {
        return;
    }
    let (w, h) = (1usize << log2_w, 1usize << log2_h);
    let (fw, fh) = (frame.width(), frame.height());
    if x >= fw || w > fw - x || y >= fh || h > fh - y {
        return;
    }
    let bit_depth = bit_depth_for::<P>(p.bit_depth);
    let (sub_x, sub_y) = if p.plane > 0 { (p.subsampling_x.min(1), p.subsampling_y.min(1)) } else { (0, 0) };
    let have_above = have_above && y > 0;
    let (over, over_x) = match top {
        _ if !have_above => (&[][..], 0),
        Some(top) => top,
        None => (frame.as_ref().row(y - 1), 0),
    };
    let b = Block {
        over,
        over_x,
        x,
        y,
        w,
        h,
        log2_w,
        log2_h,
        // An edge that cannot exist is not read, whatever the caller says.
        have_left: have_left && x > 0,
        have_above,
        have_above_rt,
        have_below_lft,
        max_x: (p.mi_cols.saturating_mul(MI_SIZE) >> sub_x).saturating_sub(1).min(fw - 1),
        max_y: (p.mi_rows.saturating_mul(MI_SIZE) >> sub_y).saturating_sub(1).min(fh - 1),
        mid: 1 << (bit_depth - 1),
        max: (1 << bit_depth) - 1,
    };
    let mut above = [P::default(); EDGE_LEN];
    let mut left = [P::default(); EDGE_LEN];

    if p.plane == 0 && p.use_filter_intra {
        let Some(taps) = INTRA_FILTER_TAPS.get(usize::from(p.filter_intra_mode)) else {
            return;
        };
        above[EDGE_PAD - 1] = corner(frame, &b);
        load_above(frame, &b, w, &mut above);
        load_left(frame, &b, h, &mut left);
        recursive(frame, &b, taps, &above, &left);
    } else if (V_PRED..=D67_PRED).contains(&mode) {
        let delta = i32::from(p.angle_delta).clamp(-MAX_ANGLE_DELTA, MAX_ANGLE_DELTA);
        let p_angle = i32::from(MODE_TO_ANGLE[usize::from(mode)]) + delta * ANGLE_STEP;
        directional(frame, &b, p_angle, p.enable_intra_edge_filter, p.filter_type, &mut above, &mut left);
    } else if mode == DC_PRED {
        dc(frame, &b, &mut above, &mut left);
    } else {
        load_above(frame, &b, w, &mut above);
        load_left(frame, &b, h, &mut left);
        let (above, left) = (&above[EDGE_PAD..EDGE_PAD + w], &left[EDGE_PAD..EDGE_PAD + h]);
        if mode == PAETH_PRED {
            let top_left = corner(frame, &b);
            for (i, &left) in left.iter().enumerate() {
                paeth_row(frame.row_mut(x, y + i, w), above, left, top_left);
            }
        } else {
            smooth(frame, &b, mode, above, left);
        }
    }
}

/// AboveRow[ -1 ] in 7.11.2, which is also LeftCol[ -1 ].
#[inline(always)]
fn corner<P: Pixel>(frame: &PlaneMut<P>, b: &Block<P>) -> P {
    match (b.have_above, b.have_left) {
        (true, true) => b.over(b.x - 1),
        (true, false) => b.over(b.x),
        (false, true) => frame.get(b.x - 1, b.y),
        (false, false) => P::from_i32(b.mid),
    }
}

/// AboveRow[ 0..n-1 ] in 7.11.2.
#[inline(always)]
fn load_above<P: Pixel>(frame: &PlaneMut<P>, b: &Block<P>, n: usize, edge: &mut Edge<P>) {
    let dst = &mut edge[EDGE_PAD..EDGE_PAD + n];
    if !b.have_above {
        dst.fill(if b.have_left { frame.get(b.x - 1, b.y) } else { P::from_i32(b.mid - 1) });
        return;
    }
    let limit = b.max_x.min(b.x + if b.have_above_rt { 2 * b.w } else { b.w } - 1);
    // The limit lies before the block only if the caller has given a block outside the picture.
    let real = if limit >= b.x { (limit - b.x + 1).min(n) } else { 0 };
    dst[..real].copy_from_slice(&b.over[b.x - b.over_x..][..real]);
    if real < n {
        dst[real..].fill(b.over(limit));
    }
}

/// LeftCol[ 0..n-1 ] in 7.11.2.
#[inline(always)]
fn load_left<P: Pixel>(frame: &PlaneMut<P>, b: &Block<P>, n: usize, edge: &mut Edge<P>) {
    let dst = &mut edge[EDGE_PAD..EDGE_PAD + n];
    if !b.have_left {
        dst.fill(if b.have_above { b.over(b.x) } else { P::from_i32(b.mid + 1) });
        return;
    }
    let limit = b.max_y.min(b.y + if b.have_below_lft { 2 * b.h } else { b.h } - 1);
    let real = if limit >= b.y { (limit - b.y + 1).min(n) } else { 0 };
    for (i, value) in dst[..real].iter_mut().enumerate() {
        *value = frame.get(b.x - 1, b.y + i);
    }
    if real < n {
        dst[real..].fill(frame.get(b.x - 1, limit));
    }
}

/// 7.11.2.5: the average of the edges that exist.
#[inline(always)]
fn dc<P: Pixel>(frame: &mut PlaneMut<P>, b: &Block<P>, above: &mut Edge<P>, left: &mut Edge<P>) {
    let (w, h) = (b.w, b.h);
    let mut sum = 0;
    if b.have_above {
        load_above(frame, b, w, above);
        sum += above[EDGE_PAD..EDGE_PAD + w].iter().map(|value| value.to_i32()).sum::<i32>();
    }
    if b.have_left {
        load_left(frame, b, h, left);
        sum += left[EDGE_PAD..EDGE_PAD + h].iter().map(|value| value.to_i32()).sum::<i32>();
    }
    let value = match (b.have_left, b.have_above) {
        (true, true) => (sum + ((w + h) >> 1) as i32) / (w + h) as i32,
        (true, false) => ((sum + (h >> 1) as i32) >> b.log2_h).clamp(0, b.max),
        (false, true) => ((sum + (w >> 1) as i32) >> b.log2_w).clamp(0, b.max),
        (false, false) => b.mid,
    };
    frame.fill(b.x, b.y, w, h, P::from_i32(value));
}

/// smWeights in 7.11.2.6 for a side of `1 << log2` pixels.
fn sm_weights(log2: usize) -> &'static [u8] {
    match log2 {
        2 => &SM_WEIGHTS_TX_4X4,
        3 => &SM_WEIGHTS_TX_8X8,
        4 => &SM_WEIGHTS_TX_16X16,
        5 => &SM_WEIGHTS_TX_32X32,
        _ => &SM_WEIGHTS_TX_64X64,
    }
}

/// 7.11.2.6. `above` and `left` are the edges from position 0, as long as the block.
#[inline(always)]
fn smooth<P: Pixel>(frame: &mut PlaneMut<P>, b: &Block<P>, mode: u8, above: &[P], left: &[P]) {
    let (weights_x, weights_y) = (sm_weights(b.log2_w), sm_weights(b.log2_h));
    let top_right = above[b.w - 1].to_i32();
    let bottom_left = left[b.h - 1].to_i32();
    for (i, (left, &weight_y)) in left.iter().zip(weights_y).enumerate() {
        let (left, weight_y) = (left.to_i32(), i32::from(weight_y));
        let dst = frame.row_mut(b.x, b.y + i, b.w);
        match mode {
            SMOOTH_PRED => smooth_row(dst, above, weights_x, left, top_right, weight_y, bottom_left),
            SMOOTH_V_PRED => smooth_v_row(dst, above, weight_y, bottom_left),
            _ => smooth_h_row(dst, weights_x, left, top_right),
        }
    }
}

/// One row of SMOOTH_PRED.
#[inline(always)]
fn smooth_row<P: Pixel>(
    dst: &mut [P],
    above: &[P],
    weights_x: &[u8],
    left: i32,
    top_right: i32,
    weight_y: i32,
    bottom_left: i32,
) {
    let fixed = (256 - weight_y) * bottom_left + 256;
    for ((dst, above), &weight_x) in dst.iter_mut().zip(above).zip(weights_x) {
        let weight_x = i32::from(weight_x);
        let sum = weight_y * above.to_i32() + weight_x * left + (256 - weight_x) * top_right + fixed;
        *dst = P::from_i32(sum >> 9);
    }
}

/// One row of SMOOTH_V_PRED.
#[inline(always)]
fn smooth_v_row<P: Pixel>(dst: &mut [P], above: &[P], weight_y: i32, bottom_left: i32) {
    let fixed = (256 - weight_y) * bottom_left + 128;
    for (dst, above) in dst.iter_mut().zip(above) {
        *dst = P::from_i32((weight_y * above.to_i32() + fixed) >> 8);
    }
}

/// One row of SMOOTH_H_PRED.
#[inline(always)]
fn smooth_h_row<P: Pixel>(dst: &mut [P], weights_x: &[u8], left: i32, top_right: i32) {
    for (dst, &weight_x) in dst.iter_mut().zip(weights_x) {
        let weight_x = i32::from(weight_x);
        *dst = P::from_i32((weight_x * left + (256 - weight_x) * top_right + 128) >> 8);
    }
}

/// One row of 7.11.2.2 (PAETH_PRED): the one of the three neighbors that is
/// closest to left plus above minus the corner.
#[inline(always)]
fn paeth_row<P: Pixel>(dst: &mut [P], above: &[P], left: P, top_left: P) {
    let (l, tl) = (left.to_i32(), top_left.to_i32());
    for (dst, &above) in dst.iter_mut().zip(above) {
        let a = above.to_i32();
        let base = a + l - tl;
        let (p_left, p_top, p_top_left) = ((base - l).abs(), (base - a).abs(), (base - tl).abs());
        *dst = if p_left <= p_top && p_left <= p_top_left {
            left
        } else if p_top <= p_top_left {
            above
        } else {
            top_left
        };
    }
}

/// 7.11.2.3: blocks of 4 by 2 pixels, each filtered from seven neighbors
/// that are partly the blocks before it. `above` must have the corner in place.
#[inline(always)]
fn recursive<P: Pixel>(frame: &mut PlaneMut<P>, b: &Block<P>, taps: &[[i8; 7]; 8], above: &Edge<P>, left: &Edge<P>) {
    let (w, h) = (b.w, b.h);
    // The row above the band, with the pixel diagonally up to the left first.
    let mut prev = [0i32; 65];
    for (prev, above) in prev[..=w].iter_mut().zip(&above[EDGE_PAD - 1..]) {
        *prev = above.to_i32();
    }
    let mut rows = [[0i32; 64]; 2];
    for (i2, left) in left[EDGE_PAD..EDGE_PAD + h].chunks_exact(2).enumerate() {
        let mut beside = [left[0].to_i32(), left[1].to_i32()];
        for j in (0..w).step_by(4) {
            let p = [prev[j], prev[j + 1], prev[j + 2], prev[j + 3], prev[j + 4], beside[0], beside[1]];
            for (k, taps) in taps.iter().enumerate() {
                let pr: i32 = taps.iter().zip(&p).map(|(&tap, &value)| i32::from(tap) * value).sum();
                rows[k >> 2][j + (k & 3)] = round2_signed(pr, INTRA_FILTER_SCALE_BITS).clamp(0, b.max);
            }
            beside = [rows[0][j + 3], rows[1][j + 3]];
        }
        for (i1, row) in rows.iter().enumerate() {
            for (dst, &value) in frame.row_mut(b.x, b.y + 2 * i2 + i1, w).iter_mut().zip(row) {
                *dst = P::from_i32(value);
            }
        }
        prev[0] = left[1].to_i32();
        prev[1..=w].copy_from_slice(&rows[1][..w]);
    }
}

/// 7.11.2.9: how strongly the edge is filtered, 0 to 3.
fn edge_filter_strength(w: usize, h: usize, filter_type: bool, delta: i32) -> usize {
    let d = delta.abs();
    let blk_wh = w + h;
    let mut strength = 0;
    if !filter_type {
        if blk_wh <= 8 {
            if d >= 56 {
                strength = 1;
            }
        } else if blk_wh <= 16 {
            if d >= 40 {
                strength = 1;
            }
        } else if blk_wh <= 24 {
            if d >= 8 {
                strength = 1;
            }
            if d >= 16 {
                strength = 2;
            }
            if d >= 32 {
                strength = 3;
            }
        } else if blk_wh <= 32 {
            strength = 1;
            if d >= 4 {
                strength = 2;
            }
            if d >= 32 {
                strength = 3;
            }
        } else {
            strength = 3;
        }
    } else if blk_wh <= 8 {
        if d >= 40 {
            strength = 1;
        }
        if d >= 64 {
            strength = 2;
        }
    } else if blk_wh <= 16 {
        if d >= 20 {
            strength = 1;
        }
        if d >= 48 {
            strength = 2;
        }
    } else if blk_wh <= 24 {
        if d >= 4 {
            strength = 3;
        }
    } else {
        strength = 3;
    }
    strength
}

/// 7.11.2.10: whether the edge is to be made twice as dense.
fn use_upsample(w: usize, h: usize, filter_type: bool, delta: i32) -> bool {
    let d = delta.abs();
    if d <= 0 || d >= 40 {
        false
    } else if !filter_type {
        w + h <= 16
    } else {
        w + h <= 8
    }
}

/// 7.11.2.12. `edge` is the standard's edge[ 0..sz-1 ]: the corner and the edge after
/// it. The corner is read but not changed.
#[inline(always)]
fn edge_filter<P: Pixel>(edge: &mut [P], strength: usize) {
    let (Some(kernel), Some(last)) = (INTRA_EDGE_KERNEL.get(strength.wrapping_sub(1)), edge.len().checked_sub(1))
    else {
        return;
    };
    let kernel = kernel.map(i32::from);
    // The two pixels before the one being filtered, as they were before the filter.
    let mut before = [edge[0].to_i32(); 2];
    for i in 1..=last {
        let here = edge[i].to_i32();
        let after = [edge[(i + 1).min(last)].to_i32(), edge[(i + 2).min(last)].to_i32()];
        let sum = kernel[0] * before[0] + kernel[1] * before[1] + kernel[2] * here + kernel[3] * after[0]
            + kernel[4] * after[1];
        edge[i] = P::from_i32((sum + 8) >> 4);
        before = [before[1], here];
    }
}

/// 7.11.2.11. The input is positions -1 to num_px - 1 in `edge`, the output -2 to
/// 2 * num_px - 2. The standard only chooses upsampling when the width plus the height
/// is at most 16, so `num_px` is never more than that.
#[inline(always)]
fn edge_upsample<P: Pixel>(edge: &mut Edge<P>, num_px: usize, max: i32) {
    let num_px = num_px.min(16);
    let mut dup = [0i32; 16 + 3];
    dup[0] = edge[EDGE_PAD - 1].to_i32();
    for (dup, edge) in dup[1..num_px + 2].iter_mut().zip(&edge[EDGE_PAD - 1..]) {
        *dup = edge.to_i32();
    }
    dup[num_px + 2] = dup[num_px + 1];
    edge[EDGE_PAD - 2] = P::from_i32(dup[0]);
    for (i, dup) in dup.windows(4).take(num_px).enumerate() {
        let sum = 9 * (dup[1] + dup[2]) - dup[0] - dup[3];
        edge[EDGE_PAD + 2 * i - 1] = P::from_i32(((sum + 8) >> 4).clamp(0, max));
        edge[EDGE_PAD + 2 * i] = P::from_i32(dup[2]);
    }
}

/// One row along an edge: every pixel lies between two neighbors in the edge, with
/// the weight `shift` out of 32 on the later one. With `up` the edge is upsampled and
/// every other pixel in it is skipped.
#[inline(always)]
fn dir_row<P: Pixel>(dst: &mut [P], edge: &[P], shift: i32, up: usize) {
    let blend = |a: P, b: P| P::from_i32((a.to_i32() * (32 - shift) + b.to_i32() * shift + 16) >> 5);
    if up == 0 {
        for (dst, pair) in dst.iter_mut().zip(edge.windows(2)) {
            *dst = blend(pair[0], pair[1]);
        }
    } else {
        for (dst, pair) in dst.iter_mut().zip(edge.chunks_exact(2)) {
            *dst = blend(pair[0], pair[1]);
        }
    }
}

/// One row across an edge: every column has its own position `base` in
/// the edge, counted from `offset`, and its own weight.
#[inline(always)]
fn dir_gather<P: Pixel>(dst: &mut [P], edge: &[P], base: &[i16], shift: &[u8], offset: i32) {
    for ((dst, &base), &shift) in dst.iter_mut().zip(base).zip(shift) {
        // The position always exists according to the standard's geometry (see the tests).
        let at = usize::try_from(i32::from(base) + offset).ok();
        let Some(pair) = at.and_then(|at| edge.get(at..at + 2)) else {
            continue;
        };
        let shift = i32::from(shift);
        *dst = P::from_i32((pair[0].to_i32() * (32 - shift) + pair[1].to_i32() * shift + 16) >> 5);
    }
}

/// 7.11.2.4: prediction along an angle. `p_angle` is pAngle, 36 to 212
/// degrees: below 90 it points up to the right, above 180 down to the left.
#[inline(always)]
fn directional<P: Pixel>(
    frame: &mut PlaneMut<P>,
    b: &Block<P>,
    p_angle: i32,
    enable_intra_edge_filter: bool,
    filter_type: bool,
    above: &mut Edge<P>,
    left: &mut Edge<P>,
) {
    let (w, h) = (b.w, b.h);
    if p_angle == 90 {
        load_above(frame, b, w, above);
        for i in 0..h {
            frame.row_mut(b.x, b.y + i, w).copy_from_slice(&above[EDGE_PAD..EDGE_PAD + w]);
        }
        return;
    }
    if p_angle == 180 {
        load_left(frame, b, h, left);
        for (i, &left) in left[EDGE_PAD..EDGE_PAD + h].iter().enumerate() {
            frame.row_mut(b.x, b.y + i, w).fill(left);
        }
        return;
    }

    // Below 90 degrees only the edge above is read, and above 180 only the one to
    // the left. The other edge changes nothing in the block and is not prepared.
    let (use_above, use_left) = (p_angle < 180, p_angle > 90);
    let num_above = if p_angle < 90 { w + h } else { w };
    let num_left = if p_angle > 180 { w + h } else { h };
    let top_left = corner(frame, b);
    if use_above {
        load_above(frame, b, num_above, above);
        above[EDGE_PAD - 1] = top_left;
    }
    if use_left {
        load_left(frame, b, num_left, left);
        left[EDGE_PAD - 1] = top_left;
    }

    let (mut upsample_above, mut upsample_left) = (0, 0);
    if enable_intra_edge_filter {
        if use_above && use_left && w + h >= 24 {
            // 7.11.2.7: the corner is smoothed toward its two neighbors.
            let sum = left[EDGE_PAD].to_i32() * 5 + top_left.to_i32() * 6 + above[EDGE_PAD].to_i32() * 5;
            let smoothed = P::from_i32((sum + 8) >> 4);
            above[EDGE_PAD - 1] = smoothed;
            left[EDGE_PAD - 1] = smoothed;
        }
        if use_above {
            if b.have_above {
                let strength = edge_filter_strength(w, h, filter_type, p_angle - 90);
                let num_px = w.min((b.max_x + 1).saturating_sub(b.x)) + num_above - w + 1;
                edge_filter(&mut above[EDGE_PAD - 1..EDGE_PAD - 1 + num_px], strength);
            }
            if use_upsample(w, h, filter_type, p_angle - 90) {
                edge_upsample(above, num_above, b.max);
                upsample_above = 1;
            }
        }
        if use_left {
            if b.have_left {
                let strength = edge_filter_strength(w, h, filter_type, p_angle - 180);
                let num_px = h.min((b.max_y + 1).saturating_sub(b.y)) + num_left - h + 1;
                edge_filter(&mut left[EDGE_PAD - 1..EDGE_PAD - 1 + num_px], strength);
            }
            if use_upsample(w, h, filter_type, p_angle - 180) {
                edge_upsample(left, num_left, b.max);
                upsample_left = 1;
            }
        }
    }

    // The angle is one of those the standard allows, so the position exists in the table.
    let derivative = |angle: i32| i32::from(DR_INTRA_DERIVATIVE[angle as usize]);
    // Position and weight in the left edge for every column, on the first row of the block.
    // Every row further down lies one step further along the edge.
    let mut left_base = [0i16; 64];
    let mut left_shift = [0u8; 64];

    if p_angle < 90 {
        let dx = derivative(p_angle) as usize;
        let up = upsample_above;
        let max_base_x = (w + h - 1) << up;
        let edge = &above[EDGE_PAD..];
        for i in 0..h {
            let idx = (i + 1) * dx;
            let base = idx >> (6 - up);
            let shift = (((idx << up) >> 1) & 0x1F) as i32;
            // This many pixels lie before the end of the edge. The rest get the last pixel of the edge.
            let inside = if base < max_base_x { ((max_base_x - base + up) >> up).min(w) } else { 0 };
            let dst = frame.row_mut(b.x, b.y + i, w);
            if inside > 0 {
                dir_row(&mut dst[..inside], &edge[base..], shift, up);
            }
            dst[inside..].fill(edge[max_base_x]);
        }
    } else if p_angle > 180 {
        let dy = derivative(270 - p_angle);
        let up = upsample_left;
        for (j, (base, shift)) in left_base[..w].iter_mut().zip(&mut left_shift).enumerate() {
            let idx = (j as i32 + 1) * dy;
            *base = (idx >> (6 - up)) as i16;
            *shift = (((idx << up) >> 1) & 0x1F) as u8;
        }
        for i in 0..h {
            let dst = frame.row_mut(b.x, b.y + i, w);
            dir_gather(dst, &left[EDGE_PAD..], &left_base[..w], &left_shift[..w], (i << up) as i32);
        }
    } else {
        let dx = derivative(180 - p_angle);
        let dy = derivative(p_angle - 90);
        let (up_above, up_left) = (upsample_above, upsample_left);
        for (j, (base, shift)) in left_base[..w].iter_mut().zip(&mut left_shift).enumerate() {
            let idx = -(j as i32 + 1) * dy;
            *base = (idx >> (6 - up_left)) as i16;
            *shift = (((idx << up_left) >> 1) & 0x1F) as u8;
        }
        for i in 0..h {
            // idx for column 0. Every column further to the right lies one step
            // further along the edge above, with the same weight.
            let idx = -(i as i32 + 1) * dx;
            let base = idx >> (6 - up_above);
            let shift = ((idx << up_above) >> 1) & 0x1F;
            // The columns before `split` point to the left of the edge above
            // (base < -(1 << upsampleAbove)) and are taken from the left edge.
            let split = ((-1 - base) >> up_above).clamp(0, w as i32) as usize;
            let dst = frame.row_mut(b.x, b.y + i, w);
            let offset = (EDGE_PAD + (i << up_left)) as i32;
            dir_gather(&mut dst[..split], &left[..], &left_base[..split], &left_shift[..split], offset);
            if split < w {
                let from = (EDGE_PAD as i32 + base + ((split << up_above) as i32)) as usize;
                dir_row(&mut dst[split..], &above[from..], shift, up_above);
            }
        }
    }
}

/// is_smooth in 7.11.2.8: the block predicts the plane with one of the smooth modes.
pub fn is_smooth(mi: &Mi, plane: u8) -> bool {
    let mode = if plane == 0 {
        mi.y_mode
    } else if mi.ref_frame[0] > INTRA_FRAME {
        return false;
    } else {
        mi.uv_mode
    };
    matches!(mode, SMOOTH_PRED | SMOOTH_V_PRED | SMOOTH_H_PRED)
}

/// 7.11.2.8 (get_filter_type): whether the block above or the one to the left is
/// smooth. The answer applies to one plane in one block and is given to `IntraParams`.
///
/// `mi_row` and `mi_col` are the block's MiRow and MiCol. `avail_u` and `avail_l`
/// are AvailU and AvailL for luma, AvailUChroma and AvailLChroma for the chroma planes.
///
/// The neighbors are the blocks (MiRow - 1, MiCol) and (MiRow, MiCol - 1). In a
/// subsampled chroma plane two blocks share the same pixels, and then the one of
/// them that carries the chroma is read, the odd one: above, the row becomes MiRow - 2 when
/// MiRow is odd and the column MiCol + 1 when MiCol is even; to the left, the column becomes
/// MiCol - 2 when MiCol is odd and the row MiRow + 1 when MiRow is even.
#[allow(clippy::too_many_arguments)]
pub fn filter_type(
    mi: MiView,
    mi_row: usize,
    mi_col: usize,
    plane: u8,
    subsampling_x: u8,
    subsampling_y: u8,
    avail_u: bool,
    avail_l: bool,
) -> bool {
    let (sub_x, sub_y) = (plane > 0 && subsampling_x != 0, plane > 0 && subsampling_y != 0);
    let smooth = |row: Option<usize>, col: Option<usize>| match (row, col) {
        (Some(row), Some(col)) if row < mi.rows() && col < mi.cols() => is_smooth(mi.at(row, col), plane),
        _ => false,
    };
    let above = avail_u
        && smooth(
            mi_row.checked_sub(if sub_y && mi_row & 1 == 1 { 2 } else { 1 }),
            mi_col.checked_add(usize::from(sub_x && mi_col & 1 == 0)),
        );
    let left = avail_l
        && smooth(
            mi_row.checked_add(usize::from(sub_y && mi_row & 1 == 0)),
            mi_col.checked_sub(if sub_x && mi_col & 1 == 1 { 2 } else { 1 }),
        );
    above || left
}

/// 7.11.5. Adds luma's deviation from its average, times alpha, to the
/// chroma block with its corner at (start_x, start_y) and the sides `1 << log2_w` and
/// `1 << log2_h`. The block must already hold the DC prediction (`predict_intra`
/// with DC_PRED), and `luma` is the same picture's luma, predicted and reconstructed
/// up to MaxLumaW and MaxLumaH.
///
/// Preconditions: the sides are 4 to 64 pixels (the standard allows at most
/// 32 here) and the block fits in the chroma plane. Otherwise nothing is written.
pub fn predict_chroma_from_luma<P: Pixel>(
    luma: PlaneRef<P>,
    chroma: &mut PlaneMut<P>,
    start_x: usize,
    start_y: usize,
    log2_w: usize,
    log2_h: usize,
    p: &CflParams,
) {
    predict_chroma_from_luma_at(cpu::level(), luma, chroma, start_x, start_y, log2_w, log2_h, p);
}

/// `predict_chroma_from_luma` on a given path.
#[allow(clippy::too_many_arguments)]
fn predict_chroma_from_luma_at<P: Pixel>(
    level: Level,
    luma: PlaneRef<P>,
    chroma: &mut PlaneMut<P>,
    start_x: usize,
    start_y: usize,
    log2_w: usize,
    log2_h: usize,
    p: &CflParams,
) {
    #[cfg(target_arch = "x86_64")]
    // SAFETY: the path comes from `cpu`, so the processor supports it.
    cpu::on_x86!(level, k => return unsafe { k::predict_chroma_from_luma(luma, chroma, start_x, start_y, log2_w, log2_h, p) });
    let _ = level;
    predict_chroma_from_luma_plain(luma, chroma, start_x, start_y, log2_w, log2_h, p);
}

/// `predict_chroma_from_luma` for all processors.
#[inline(always)]
fn predict_chroma_from_luma_plain<P: Pixel>(
    luma: PlaneRef<P>,
    chroma: &mut PlaneMut<P>,
    start_x: usize,
    start_y: usize,
    log2_w: usize,
    log2_h: usize,
    p: &CflParams,
) {
    if !(2..=6).contains(&log2_w) || !(2..=6).contains(&log2_h) {
        return;
    }
    // The working memory for L is on the stack and is as large as the block requires.
    match log2_w + log2_h {
        4 => cfl::<P, 16>(luma, chroma, start_x, start_y, log2_w, log2_h, p),
        5 | 6 => cfl::<P, 64>(luma, chroma, start_x, start_y, log2_w, log2_h, p),
        7 | 8 => cfl::<P, 256>(luma, chroma, start_x, start_y, log2_w, log2_h, p),
        9 | 10 => cfl::<P, 1024>(luma, chroma, start_x, start_y, log2_w, log2_h, p),
        _ => cfl::<P, 4096>(luma, chroma, start_x, start_y, log2_w, log2_h, p),
    }
}

/// Min( c << sub, limit ) without c << sub having to fit.
fn luma_position(c: usize, sub: usize, limit: usize) -> usize {
    if c > limit >> sub { limit } else { c << sub }
}

#[inline(always)]
fn cfl<P: Pixel, const N: usize>(
    luma: PlaneRef<P>,
    chroma: &mut PlaneMut<P>,
    start_x: usize,
    start_y: usize,
    log2_w: usize,
    log2_h: usize,
    p: &CflParams,
) {
    let (w, h) = (1usize << log2_w, 1usize << log2_h);
    let (sub_x, sub_y) = (usize::from(p.subsampling_x.min(1)), usize::from(p.subsampling_y.min(1)));
    let (cw, ch) = (chroma.width(), chroma.height());
    if N < w * h || start_x >= cw || w > cw - start_x || start_y >= ch || h > ch - start_y {
        return;
    }
    if luma.width() <= sub_x || luma.height() <= sub_y {
        return;
    }
    // The last luma pixel that counts, in each direction. The standard's limit is
    // MaxLuma; the plane's own edge matters only if the caller has given too much.
    let limit_x = p.max_luma_w.saturating_sub(1 << sub_x).min(luma.width() - 1 - sub_x);
    let limit_y = p.max_luma_h.saturating_sub(1 << sub_y).min(luma.height() - 1 - sub_y);
    // This many columns lie before the limit. The rest get the value at the limit.
    let inside = ((limit_x >> sub_x) + 1).saturating_sub(start_x).min(w);

    // L: luma at the resolution of the chroma plane with three fractional bits. The values are
    // at most 8 * 4095.
    let mut l = [0u16; N];
    let mut sum = 0i32;
    for (i, row) in l.chunks_exact_mut(w).take(h).enumerate() {
        let luma_y = luma_position(start_y + i, sub_y, limit_y);
        let (row0, row1) = (luma.row(luma_y), luma.row(luma_y + sub_y));
        if inside > 0 {
            let (from, to) = (start_x << sub_x, (start_x + inside) << sub_x);
            cfl_luma_row(&mut row[..inside], &row0[from..to], &row1[from..to], sub_x, sub_y);
        }
        if inside < w {
            let mut value = [0u16; 1];
            let at = limit_x..=limit_x + sub_x;
            cfl_luma_row(&mut value, &row0[at.clone()], &row1[at], sub_x, sub_y);
            row[inside..].fill(value[0]);
        }
        sum += row.iter().map(|&value| i32::from(value)).sum::<i32>();
    }
    let bits = log2_w + log2_h;
    let luma_avg = (sum + (1 << (bits - 1))) >> bits;

    let alpha = i32::from(p.alpha);
    let max = (1 << bit_depth_for::<P>(p.bit_depth)) - 1;
    for (i, row) in l.chunks_exact(w).take(h).enumerate() {
        cfl_apply_row(chroma.row_mut(start_x, start_y + i, w), row, alpha, luma_avg, max);
    }
}

/// One row of L in 7.11.5 from one or two luma rows: the sum of the luma pixels
/// that belong to each chroma pixel, scaled so that a single pixel becomes times 8.
#[inline(always)]
fn cfl_luma_row<P: Pixel>(dst: &mut [u16], row0: &[P], row1: &[P], sub_x: usize, sub_y: usize) {
    match (sub_x, sub_y) {
        (0, 0) => {
            for (dst, a) in dst.iter_mut().zip(row0) {
                *dst = (a.to_i32() << 3) as u16;
            }
        }
        (_, 0) => {
            for (dst, a) in dst.iter_mut().zip(row0.chunks_exact(2)) {
                *dst = ((a[0].to_i32() + a[1].to_i32()) << 2) as u16;
            }
        }
        (0, _) => {
            for ((dst, a), b) in dst.iter_mut().zip(row0).zip(row1) {
                *dst = ((a.to_i32() + b.to_i32()) << 2) as u16;
            }
        }
        _ => {
            for ((dst, a), b) in dst.iter_mut().zip(row0.chunks_exact(2)).zip(row1.chunks_exact(2)) {
                *dst = ((a[0].to_i32() + a[1].to_i32() + b[0].to_i32() + b[1].to_i32()) << 1) as u16;
            }
        }
    }
}

/// One row of 7.11.5: the DC prediction in `dst` plus luma's deviation times alpha.
#[inline(always)]
fn cfl_apply_row<P: Pixel>(dst: &mut [P], l: &[u16], alpha: i32, luma_avg: i32, max: i32) {
    for (dst, &l) in dst.iter_mut().zip(l) {
        let scaled_luma = round2_signed(alpha * (i32::from(l) - luma_avg), 6);
        *dst = P::from_i32((dst.to_i32() + scaled_luma).clamp(0, max));
    }
}

#[cfg(test)]
mod tests {
    use super::super::consts::{D113_PRED, D135_PRED, D157_PRED, D203_PRED, D45_PRED, H_PRED, LAST_FRAME};
    use super::*;

    /// Random numbers that are the same every time.
    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 >> 12;
            self.0 ^= self.0 << 25;
            self.0 ^= self.0 >> 27;
            self.0.wrapping_mul(0x2545_F491_4F6C_DD1D)
        }

        fn below(&mut self, n: usize) -> usize {
            (self.next() >> 32) as usize % n
        }

        fn flag(&mut self) -> bool {
            self.below(2) == 1
        }
    }

    /// A plane with ordinary numbers, the way the standard writes it: `at(y, x)` is
    /// CurrFrame[ plane ][ y ][ x ]. Reading outside is an error.
    #[derive(Clone, PartialEq, Debug)]
    struct Image {
        width: usize,
        height: usize,
        data: Vec<i32>,
    }

    impl Image {
        fn random(width: usize, height: usize, bit_depth: u8, rng: &mut Rng) -> Self {
            Self { width, height, data: (0..width * height).map(|_| rng.below(1 << bit_depth) as i32).collect() }
        }

        fn flat(width: usize, height: usize, value: i32) -> Self {
            Self { width, height, data: vec![value; width * height] }
        }

        fn at(&self, y: i32, x: i32) -> i32 {
            let inside = x >= 0 && y >= 0 && (x as usize) < self.width && (y as usize) < self.height;
            assert!(inside, "läser utanför planet: ({x}, {y})");
            self.data[y as usize * self.width + x as usize]
        }

        fn set(&mut self, y: i32, x: i32, value: i32) {
            let inside = x >= 0 && y >= 0 && (x as usize) < self.width && (y as usize) < self.height;
            assert!(inside, "skriver utanför planet: ({x}, {y})");
            self.data[y as usize * self.width + x as usize] = value;
        }
    }

    const GUARD: i32 = 0xA5;

    /// A picture as a plane with pixels of the type `P`. The rows are longer than
    /// the picture is wide, and what lies in between must be untouched afterwards.
    struct Pixels<P: Pixel> {
        data: Vec<P>,
        stride: usize,
        width: usize,
        height: usize,
    }

    impl<P: Pixel> Pixels<P> {
        fn new(image: &Image) -> Self {
            let stride = image.width + 3;
            let mut data = vec![P::from_i32(GUARD); stride * image.height];
            for (row, values) in data.chunks_exact_mut(stride).zip(image.data.chunks_exact(image.width)) {
                for (dst, &value) in row.iter_mut().zip(values) {
                    *dst = P::from_i32(value);
                }
            }
            Self { data, stride, width: image.width, height: image.height }
        }

        fn plane(&mut self) -> PlaneMut<'_, P> {
            PlaneMut::from_slice(&mut self.data, self.stride, self.width, self.height)
        }

        fn view(&self) -> PlaneRef<'_, P> {
            PlaneRef::from_slice(&self.data, self.stride, self.width, self.height)
        }

        fn image(&self) -> Image {
            let mut data = Vec::with_capacity(self.width * self.height);
            for row in self.data.chunks_exact(self.stride) {
                data.extend(row[..self.width].iter().map(|value| value.to_i32()));
                assert!(row[self.width..].iter().all(|&value| value == P::from_i32(GUARD)), "skrev mellan raderna");
            }
            Image { width: self.width, height: self.height, data }
        }
    }

    /// One call of `predict_intra`.
    #[derive(Clone, Copy, Debug)]
    struct Case {
        x: usize,
        y: usize,
        have_left: bool,
        have_above: bool,
        have_above_rt: bool,
        have_below_lft: bool,
        mode: u8,
        log2_w: usize,
        log2_h: usize,
        params: IntraParams,
    }

    fn params(bit_depth: u8) -> IntraParams {
        IntraParams {
            plane: 0,
            subsampling_x: 1,
            subsampling_y: 1,
            bit_depth,
            mi_cols: 1 << 12,
            mi_rows: 1 << 12,
            enable_intra_edge_filter: false,
            angle_delta: 0,
            use_filter_intra: false,
            filter_intra_mode: 0,
            filter_type: false,
        }
    }

    fn run<P: Pixel>(image: &Image, c: &Case) -> Image {
        let mut pixels = Pixels::<P>::new(image);
        predict_intra(
            &mut pixels.plane(),
            c.x,
            c.y,
            c.have_left,
            c.have_above,
            c.have_above_rt,
            c.have_below_lft,
            c.mode,
            c.log2_w,
            c.log2_h,
            None,
            &c.params,
        );
        pixels.image()
    }

    /// The standard's text for 7.11.2 and 7.11.5 taken literally: one pixel at a time, with
    /// the text's own names and intermediate steps and without shortcuts. Values that the text
    /// has not given cannot be read, so that a read the text does not
    /// cover is noticed.
    mod texten {
        use super::super::super::tables::{
            DR_INTRA_DERIVATIVE, INTRA_FILTER_TAPS, MODE_TO_ANGLE, SM_WEIGHTS_TX_4X4, SM_WEIGHTS_TX_8X8,
            SM_WEIGHTS_TX_16X16, SM_WEIGHTS_TX_32X32, SM_WEIGHTS_TX_64X64,
        };
        use super::{Case, CflParams, Image};

        const MI_SIZE: i32 = 4;
        const ANGLE_STEP: i32 = 3;
        const INTRA_FILTER_SCALE_BITS: i32 = 4;
        const INTRA_EDGE_TAPS: i32 = 5;
        const DC_PRED: i32 = 0;
        const V_PRED: i32 = 1;
        const D67_PRED: i32 = 8;
        const SMOOTH_PRED: i32 = 9;
        const SMOOTH_V_PRED: i32 = 10;
        const SMOOTH_H_PRED: i32 = 11;
        const INTRA_EDGE_KERNEL: [[i32; 5]; 3] = [[0, 4, 8, 4, 0], [0, 5, 6, 5, 0], [2, 4, 4, 4, 2]];

        fn round2(x: i32, n: i32) -> i32 {
            if n == 0 { x } else { (x + (1 << (n - 1))) >> n }
        }

        fn round2_signed(x: i32, n: i32) -> i32 {
            if x >= 0 { round2(x, n) } else { -round2(-x, n) }
        }

        fn clip3(x: i32, y: i32, z: i32) -> i32 {
            if z < x {
                x
            } else if z > y {
                y
            } else {
                z
            }
        }

        fn clip1(x: i32, bit_depth: i32) -> i32 {
            clip3(0, (1 << bit_depth) - 1, x)
        }

        const LINE_PAD: i32 = 8;

        /// AboveRow or LeftCol.
        struct Line([Option<i32>; 300]);

        impl Line {
            fn get(&self, i: i32) -> i32 {
                self.0[(i + LINE_PAD) as usize].expect("kanten läses där texten inte har gett den något värde")
            }

            fn set(&mut self, i: i32, value: i32) {
                self.0[(i + LINE_PAD) as usize] = Some(value);
            }

            /// Only positions `from` through `to` have values afterwards.
            fn keep(&mut self, from: i32, to: i32) {
                for (at, value) in self.0.iter_mut().enumerate() {
                    if at as i32 - LINE_PAD < from || at as i32 - LINE_PAD > to {
                        *value = None;
                    }
                }
            }
        }

        /// pred[ i ][ j ].
        struct Pred {
            w: i32,
            values: Vec<Option<i32>>,
        }

        impl Pred {
            fn new(w: i32, h: i32) -> Self {
                Self { w, values: vec![None; (w * h) as usize] }
            }

            fn get(&self, i: i32, j: i32) -> i32 {
                assert!(i >= 0 && j >= 0 && j < self.w);
                self.values[(i * self.w + j) as usize].expect("pred läses innan den är skriven")
            }

            fn set(&mut self, i: i32, j: i32, value: i32) {
                assert!(i >= 0 && j >= 0 && j < self.w);
                self.values[(i * self.w + j) as usize] = Some(value);
            }
        }

        /// What the processes get to know besides the edges.
        struct Globals {
            bit_depth: i32,
            angle_delta_y: i32,
            angle_delta_uv: i32,
            enable_intra_edge_filter: bool,
            filter_intra_mode: usize,
            /// What get_filter_type( plane ) would answer.
            filter_type: i32,
        }

        /// 7.11.2.1
        pub fn predict_intra(curr_frame: &mut Image, c: &Case) {
            let plane = i32::from(c.params.plane);
            let (x, y) = (c.x as i32, c.y as i32);
            let (have_left, have_above) = (c.have_left, c.have_above);
            let (have_above_right, have_below_left) = (c.have_above_rt, c.have_below_lft);
            let mode = i32::from(c.mode);
            let (log2_w, log2_h) = (c.log2_w as i32, c.log2_h as i32);
            let g = Globals {
                bit_depth: i32::from(c.params.bit_depth),
                angle_delta_y: i32::from(c.params.angle_delta),
                angle_delta_uv: i32::from(c.params.angle_delta),
                enable_intra_edge_filter: c.params.enable_intra_edge_filter,
                filter_intra_mode: usize::from(c.params.filter_intra_mode),
                filter_type: i32::from(c.params.filter_type),
            };
            let (mi_cols, mi_rows) = (c.params.mi_cols as i32, c.params.mi_rows as i32);
            let (subsampling_x, subsampling_y) = (c.params.subsampling_x, c.params.subsampling_y);

            let w = 1 << log2_w;
            let h = 1 << log2_h;
            let mut max_x = (mi_cols * MI_SIZE) - 1;
            let mut max_y = (mi_rows * MI_SIZE) - 1;
            if plane > 0 {
                max_x = ((mi_cols * MI_SIZE) >> subsampling_x) - 1;
                max_y = ((mi_rows * MI_SIZE) >> subsampling_y) - 1;
            }

            let mut above_row = Line([None; 300]);
            for i in 0..=w + h - 1 {
                if !have_above && have_left {
                    above_row.set(i, curr_frame.at(y, x - 1));
                } else if !have_above && !have_left {
                    above_row.set(i, (1 << (g.bit_depth - 1)) - 1);
                } else {
                    let above_limit = max_x.min(x + (if have_above_right { 2 * w } else { w }) - 1);
                    above_row.set(i, curr_frame.at(y - 1, above_limit.min(x + i)));
                }
            }

            let mut left_col = Line([None; 300]);
            for i in 0..=w + h - 1 {
                if !have_left && have_above {
                    left_col.set(i, curr_frame.at(y - 1, x));
                } else if !have_left && !have_above {
                    left_col.set(i, (1 << (g.bit_depth - 1)) + 1);
                } else {
                    let left_limit = max_y.min(y + (if have_below_left { 2 * h } else { h }) - 1);
                    left_col.set(i, curr_frame.at(left_limit.min(y + i), x - 1));
                }
            }

            if have_above && have_left {
                above_row.set(-1, curr_frame.at(y - 1, x - 1));
            } else if have_above {
                above_row.set(-1, curr_frame.at(y - 1, x));
            } else if have_left {
                above_row.set(-1, curr_frame.at(y, x - 1));
            } else {
                above_row.set(-1, 1 << (g.bit_depth - 1));
            }
            left_col.set(-1, above_row.get(-1));

            let is_directional_mode = mode >= V_PRED && mode <= D67_PRED;
            let pred = if plane == 0 && c.params.use_filter_intra {
                recursive(&g, w, h, &above_row, &left_col)
            } else if is_directional_mode {
                let position = (plane, x, y, max_x, max_y);
                directional(&g, position, have_left, have_above, mode, w, h, &mut above_row, &mut left_col)
            } else if mode == SMOOTH_PRED || mode == SMOOTH_V_PRED || mode == SMOOTH_H_PRED {
                smooth(mode, log2_w, log2_h, w, h, &above_row, &left_col)
            } else if mode == DC_PRED {
                dc(&g, have_left, have_above, log2_w, log2_h, w, h, &above_row, &left_col)
            } else {
                basic(w, h, &above_row, &left_col)
            };

            for i in 0..h {
                for j in 0..w {
                    curr_frame.set(y + i, x + j, pred.get(i, j));
                }
            }
        }

        /// 7.11.2.2
        fn basic(w: i32, h: i32, above_row: &Line, left_col: &Line) -> Pred {
            let mut pred = Pred::new(w, h);
            for i in 0..h {
                for j in 0..w {
                    let base = above_row.get(j) + left_col.get(i) - above_row.get(-1);
                    let p_left = (base - left_col.get(i)).abs();
                    let p_top = (base - above_row.get(j)).abs();
                    let p_top_left = (base - above_row.get(-1)).abs();
                    if p_left <= p_top && p_left <= p_top_left {
                        pred.set(i, j, left_col.get(i));
                    } else if p_top <= p_top_left {
                        pred.set(i, j, above_row.get(j));
                    } else {
                        pred.set(i, j, above_row.get(-1));
                    }
                }
            }
            pred
        }

        /// 7.11.2.3
        fn recursive(g: &Globals, w: i32, h: i32, above_row: &Line, left_col: &Line) -> Pred {
            let mut pred = Pred::new(w, h);
            let w4 = w >> 2;
            let h2 = h >> 1;
            for i2 in 0..h2 {
                for j4 in 0..w4 {
                    let mut p = [0; 7];
                    for i in 0..7 {
                        if i < 5 {
                            if i2 == 0 {
                                p[i as usize] = above_row.get((j4 << 2) + i - 1);
                            } else if j4 == 0 && i == 0 {
                                p[i as usize] = left_col.get((i2 << 1) - 1);
                            } else {
                                p[i as usize] = pred.get((i2 << 1) - 1, (j4 << 2) + i - 1);
                            }
                        } else if j4 == 0 {
                            p[i as usize] = left_col.get((i2 << 1) + i - 5);
                        } else {
                            p[i as usize] = pred.get((i2 << 1) + i - 5, (j4 << 2) - 1);
                        }
                    }
                    for i1 in 0..2 {
                        for j1 in 0..4 {
                            let mut pr = 0;
                            for i in 0..7 {
                                let tap = INTRA_FILTER_TAPS[g.filter_intra_mode][((i1 << 2) + j1) as usize][i];
                                pr += i32::from(tap) * p[i];
                            }
                            let value = clip1(round2_signed(pr, INTRA_FILTER_SCALE_BITS), g.bit_depth);
                            pred.set((i2 << 1) + i1, (j4 << 2) + j1, value);
                        }
                    }
                }
            }
            pred
        }

        /// 7.11.2.4. `position` is plane, x, y, maxX and maxY.
        #[allow(clippy::too_many_arguments)]
        fn directional(
            g: &Globals,
            position: (i32, i32, i32, i32, i32),
            have_left: bool,
            have_above: bool,
            mode: i32,
            w: i32,
            h: i32,
            above_row: &mut Line,
            left_col: &mut Line,
        ) -> Pred {
            let (plane, x, y, max_x, max_y) = position;
            let angle_delta = if plane == 0 { g.angle_delta_y } else { g.angle_delta_uv };
            let p_angle = i32::from(MODE_TO_ANGLE[mode as usize]) + angle_delta * ANGLE_STEP;
            let mut upsample_above = 0;
            let mut upsample_left = 0;
            if g.enable_intra_edge_filter {
                // No value if the angle is 90 or 180: then nobody asks for it.
                let mut filter_type = None;
                if p_angle != 90 && p_angle != 180 {
                    if p_angle > 90 && p_angle < 180 && (w + h) >= 24 {
                        let corner = filter_corner(above_row, left_col);
                        left_col.set(-1, corner);
                        above_row.set(-1, corner);
                    }
                    filter_type = Some(g.filter_type);
                    if have_above {
                        let strength = filter_strength(w, h, g.filter_type, p_angle - 90);
                        let num_px = w.min(max_x - x + 1) + (if p_angle < 90 { h } else { 0 }) + 1;
                        edge_filter(above_row, num_px, strength);
                    }
                    if have_left {
                        let strength = filter_strength(w, h, g.filter_type, p_angle - 180);
                        let num_px = h.min(max_y - y + 1) + (if p_angle > 180 { w } else { 0 }) + 1;
                        edge_filter(left_col, num_px, strength);
                    }
                }
                upsample_above = use_upsample(w, h, filter_type, p_angle - 90);
                let num_px = w + (if p_angle < 90 { h } else { 0 });
                if upsample_above == 1 {
                    edge_upsample(above_row, num_px, g.bit_depth);
                }
                upsample_left = use_upsample(w, h, filter_type, p_angle - 180);
                let num_px = h + (if p_angle > 180 { w } else { 0 });
                if upsample_left == 1 {
                    edge_upsample(left_col, num_px, g.bit_depth);
                }
            }

            let dx = if p_angle < 90 {
                Some(i32::from(DR_INTRA_DERIVATIVE[p_angle as usize]))
            } else if p_angle > 90 && p_angle < 180 {
                Some(i32::from(DR_INTRA_DERIVATIVE[(180 - p_angle) as usize]))
            } else {
                None
            };
            let dy = if p_angle > 90 && p_angle < 180 {
                Some(i32::from(DR_INTRA_DERIVATIVE[(p_angle - 90) as usize]))
            } else if p_angle > 180 {
                Some(i32::from(DR_INTRA_DERIVATIVE[(270 - p_angle) as usize]))
            } else {
                None
            };

            let mut pred = Pred::new(w, h);
            let blend = |line: &Line, base: i32, shift: i32| {
                round2(line.get(base) * (32 - shift) + line.get(base + 1) * shift, 5)
            };
            for i in 0..h {
                for j in 0..w {
                    if p_angle < 90 {
                        let idx = (i + 1) * dx.unwrap();
                        let base = (idx >> (6 - upsample_above)) + (j << upsample_above);
                        let shift = ((idx << upsample_above) >> 1) & 0x1F;
                        let max_base_x = (w + h - 1) << upsample_above;
                        if base < max_base_x {
                            pred.set(i, j, blend(above_row, base, shift));
                        } else {
                            pred.set(i, j, above_row.get(max_base_x));
                        }
                    } else if p_angle > 90 && p_angle < 180 {
                        let idx = (j << 6) - (i + 1) * dx.unwrap();
                        let base = idx >> (6 - upsample_above);
                        if base >= -(1 << upsample_above) {
                            let shift = ((idx << upsample_above) >> 1) & 0x1F;
                            pred.set(i, j, blend(above_row, base, shift));
                        } else {
                            let idx = (i << 6) - (j + 1) * dy.unwrap();
                            let base = idx >> (6 - upsample_left);
                            let shift = ((idx << upsample_left) >> 1) & 0x1F;
                            pred.set(i, j, blend(left_col, base, shift));
                        }
                    } else if p_angle > 180 {
                        let idx = (j + 1) * dy.unwrap();
                        let base = (idx >> (6 - upsample_left)) + (i << upsample_left);
                        let shift = ((idx << upsample_left) >> 1) & 0x1F;
                        pred.set(i, j, blend(left_col, base, shift));
                    } else if p_angle == 90 {
                        pred.set(i, j, above_row.get(j));
                    } else if p_angle == 180 {
                        pred.set(i, j, left_col.get(i));
                    }
                }
            }
            pred
        }

        /// 7.11.2.5
        #[allow(clippy::too_many_arguments)]
        fn dc(
            g: &Globals,
            have_left: bool,
            have_above: bool,
            log2_w: i32,
            log2_h: i32,
            w: i32,
            h: i32,
            above_row: &Line,
            left_col: &Line,
        ) -> Pred {
            let value = if have_left && have_above {
                let mut sum = 0;
                for k in 0..h {
                    sum += left_col.get(k);
                }
                for k in 0..w {
                    sum += above_row.get(k);
                }
                sum += (w + h) >> 1;
                sum / (w + h)
            } else if have_left && !have_above {
                let mut sum = 0;
                for k in 0..h {
                    sum += left_col.get(k);
                }
                clip1((sum + (h >> 1)) >> log2_h, g.bit_depth)
            } else if !have_left && have_above {
                let mut sum = 0;
                for k in 0..w {
                    sum += above_row.get(k);
                }
                clip1((sum + (w >> 1)) >> log2_w, g.bit_depth)
            } else {
                1 << (g.bit_depth - 1)
            };
            let mut pred = Pred::new(w, h);
            for i in 0..h {
                for j in 0..w {
                    pred.set(i, j, value);
                }
            }
            pred
        }

        fn sm_weights(log2: i32) -> &'static [u8] {
            match log2 {
                2 => &SM_WEIGHTS_TX_4X4,
                3 => &SM_WEIGHTS_TX_8X8,
                4 => &SM_WEIGHTS_TX_16X16,
                5 => &SM_WEIGHTS_TX_32X32,
                6 => &SM_WEIGHTS_TX_64X64,
                _ => panic!("ingen sådan storlek"),
            }
        }

        /// 7.11.2.6
        fn smooth(mode: i32, log2_w: i32, log2_h: i32, w: i32, h: i32, above_row: &Line, left_col: &Line) -> Pred {
            let mut pred = Pred::new(w, h);
            for i in 0..h {
                for j in 0..w {
                    if mode == SMOOTH_PRED {
                        let sm_weights_x = i32::from(sm_weights(log2_w)[j as usize]);
                        let sm_weights_y = i32::from(sm_weights(log2_h)[i as usize]);
                        let smooth_pred = sm_weights_y * above_row.get(j)
                            + (256 - sm_weights_y) * left_col.get(h - 1)
                            + sm_weights_x * left_col.get(i)
                            + (256 - sm_weights_x) * above_row.get(w - 1);
                        pred.set(i, j, round2(smooth_pred, 9));
                    } else if mode == SMOOTH_V_PRED {
                        let sm_weights = i32::from(sm_weights(log2_h)[i as usize]);
                        let smooth_pred = sm_weights * above_row.get(j) + (256 - sm_weights) * left_col.get(h - 1);
                        pred.set(i, j, round2(smooth_pred, 8));
                    } else {
                        let sm_weights = i32::from(sm_weights(log2_w)[j as usize]);
                        let smooth_pred = sm_weights * left_col.get(i) + (256 - sm_weights) * above_row.get(w - 1);
                        pred.set(i, j, round2(smooth_pred, 8));
                    }
                }
            }
            pred
        }

        /// 7.11.2.7
        fn filter_corner(above_row: &Line, left_col: &Line) -> i32 {
            let s = left_col.get(0) * 5 + above_row.get(-1) * 6 + above_row.get(0) * 5;
            round2(s, 4)
        }

        /// 7.11.2.9
        fn filter_strength(w: i32, h: i32, filter_type: i32, delta: i32) -> i32 {
            let d = delta.abs();
            let blk_wh = w + h;
            let mut strength = 0;
            if filter_type == 0 {
                if blk_wh <= 8 {
                    if d >= 56 {
                        strength = 1
                    }
                } else if blk_wh <= 12 {
                    if d >= 40 {
                        strength = 1
                    }
                } else if blk_wh <= 16 {
                    if d >= 40 {
                        strength = 1
                    }
                } else if blk_wh <= 24 {
                    if d >= 8 {
                        strength = 1
                    }
                    if d >= 16 {
                        strength = 2
                    }
                    if d >= 32 {
                        strength = 3
                    }
                } else if blk_wh <= 32 {
                    strength = 1;
                    if d >= 4 {
                        strength = 2
                    }
                    if d >= 32 {
                        strength = 3
                    }
                } else {
                    strength = 3
                }
            } else {
                if blk_wh <= 8 {
                    if d >= 40 {
                        strength = 1
                    }
                    if d >= 64 {
                        strength = 2
                    }
                } else if blk_wh <= 16 {
                    if d >= 20 {
                        strength = 1
                    }
                    if d >= 48 {
                        strength = 2
                    }
                } else if blk_wh <= 24 {
                    if d >= 4 {
                        strength = 3
                    }
                } else {
                    strength = 3
                }
            }
            strength
        }

        /// 7.11.2.10
        fn use_upsample(w: i32, h: i32, filter_type: Option<i32>, delta: i32) -> i32 {
            let d = delta.abs();
            let blk_wh = w + h;
            if d <= 0 || d >= 40 {
                0
            } else if filter_type.expect("filterType har inget värde") == 0 {
                i32::from(blk_wh <= 16)
            } else {
                i32::from(blk_wh <= 8)
            }
        }

        /// 7.11.2.11
        fn edge_upsample(buf: &mut Line, num_px: i32, bit_depth: i32) {
            let mut dup = vec![0; (num_px + 3) as usize];
            dup[0] = buf.get(-1);
            for i in -1..num_px {
                dup[(i + 2) as usize] = buf.get(i);
            }
            dup[(num_px + 2) as usize] = buf.get(num_px - 1);

            buf.set(-2, dup[0]);
            for i in 0..num_px {
                let at = i as usize;
                let mut s = -dup[at] + (9 * dup[at + 1]) + (9 * dup[at + 2]) - dup[at + 3];
                s = clip1(round2(s, 4), bit_depth);
                buf.set(2 * i - 1, s);
                buf.set(2 * i, dup[at + 2]);
            }
            // "When the process completes, entries -2 to 2*numPx-2 are valid".
            buf.keep(-2, 2 * num_px - 2);
        }

        /// 7.11.2.12. `line` is LeftCol if left is 1, otherwise AboveRow.
        fn edge_filter(line: &mut Line, sz: i32, strength: i32) {
            assert!(sz <= 129);
            if strength == 0 {
                return;
            }
            let mut edge = vec![0; sz as usize];
            for i in 0..sz {
                edge[i as usize] = line.get(i - 1);
            }
            for i in 1..sz {
                let mut s = 0;
                for j in 0..INTRA_EDGE_TAPS {
                    let k = clip3(0, sz - 1, i - 2 + j);
                    s += INTRA_EDGE_KERNEL[(strength - 1) as usize][j as usize] * edge[k as usize];
                }
                line.set(i - 1, (s + 8) >> 4);
            }
        }

        /// 7.11.5. `luma` is CurrFrame[ 0 ] and `chroma` CurrFrame[ plane ].
        pub fn predict_chroma_from_luma(
            luma: &Image,
            chroma: &mut Image,
            start_x: i32,
            start_y: i32,
            log2_w: i32,
            log2_h: i32,
            p: &CflParams,
        ) {
            let w = 1 << log2_w;
            let h = 1 << log2_h;
            let sub_x = i32::from(p.subsampling_x);
            let sub_y = i32::from(p.subsampling_y);
            let alpha = i32::from(p.alpha);
            let (max_luma_w, max_luma_h) = (p.max_luma_w as i32, p.max_luma_h as i32);

            let mut l = vec![vec![0; w as usize]; h as usize];
            let mut luma_avg = 0;
            for i in 0..h {
                let mut luma_y = (start_y + i) << sub_y;
                luma_y = luma_y.min(max_luma_h - (1 << sub_y));
                for j in 0..w {
                    let mut luma_x = (start_x + j) << sub_x;
                    luma_x = luma_x.min(max_luma_w - (1 << sub_x));
                    let mut t = 0;
                    for dy in 0..=sub_y {
                        for dx in 0..=sub_x {
                            t += luma.at(luma_y + dy, luma_x + dx);
                        }
                    }
                    let v = t << (3 - sub_x - sub_y);
                    l[i as usize][j as usize] = v;
                    luma_avg += v;
                }
            }
            luma_avg = round2(luma_avg, log2_w + log2_h);

            for i in 0..h {
                for j in 0..w {
                    let dc = chroma.at(start_y + i, start_x + j);
                    let scaled_luma = round2_signed(alpha * (l[i as usize][j as usize] - luma_avg), 6);
                    chroma.set(start_y + i, start_x + j, clip1(dc + scaled_luma, i32::from(p.bit_depth)));
                }
            }
        }
    }

    /// The first pixel where the pictures differ, if any.
    fn difference(a: &Image, b: &Image) -> Option<String> {
        assert_eq!((a.width, a.height), (b.width, b.height));
        let at = a.data.iter().zip(&b.data).position(|(a, b)| a != b)?;
        Some(format!("({}, {}): {} mot {}", at % a.width, at / a.width, a.data[at], b.data[at]))
    }

    const DIRECTIONAL: [u8; 8] = [V_PRED, H_PRED, D45_PRED, D135_PRED, D113_PRED, D157_PRED, D203_PRED, D67_PRED];

    /// Every way to predict a block: the mode with angle and edge filter, or
    /// one of the filters in 7.11.2.3. What the mode does not read is set at random.
    fn every_mode(rng: &mut Rng) -> Vec<(u8, IntraParams)> {
        let mut modes = Vec::new();
        let any = |rng: &mut Rng| IntraParams {
            enable_intra_edge_filter: rng.flag(),
            angle_delta: rng.below(7) as i8 - 3,
            filter_intra_mode: rng.below(5) as u8,
            filter_type: rng.flag(),
            ..params(8)
        };
        for mode in [DC_PRED, SMOOTH_PRED, SMOOTH_V_PRED, SMOOTH_H_PRED, PAETH_PRED] {
            modes.push((mode, any(rng)));
        }
        for filter_intra_mode in 0..5 {
            modes.push((rng.below(13) as u8, IntraParams { use_filter_intra: true, filter_intra_mode, ..any(rng) }));
        }
        for mode in DIRECTIONAL {
            for angle_delta in -3..=3 {
                for (enable_intra_edge_filter, filter_type) in [(false, false), (true, false), (true, true)] {
                    modes.push((mode, IntraParams { enable_intra_edge_filter, angle_delta, filter_type, ..any(rng) }));
                }
            }
        }
        modes
    }

    /// All of 7.11.2 against the text: all sizes, modes, angles and flags,
    /// with the block in different places relative to the picture edges.
    fn compare_with_text<P: Pixel>(bit_depth: u8, seed: u64) {
        let mut rng = Rng(seed);
        let mut cases = 0;
        for log2_w in 2..=6 {
            for log2_h in 2..=6 {
                let (w, h) = (1usize << log2_w, 1usize << log2_h);
                for (mode, mode_params) in every_mode(&mut rng) {
                    for flags in 0..16 {
                        // The largest blocks take time in the text. Every fourth is enough.
                        if w * h >= 1024 && rng.below(4) != 0 {
                            continue;
                        }
                        let (have_left, have_above) = (flags & 1 != 0, flags & 2 != 0);
                        // Without an edge the block may lie at the start of the plane.
                        let x = 4 * (rng.below(if have_left { 2 } else { 3 }) + usize::from(have_left));
                        let y = 4 * (rng.below(if have_above { 2 } else { 3 }) + usize::from(have_above));
                        let (width, height) = (x + w + rng.below(w + 4), y + h + rng.below(h + 4));
                        // The picture ends somewhere between the start of the block and the edge of the plane.
                        let plane = rng.below(3) as u8;
                        let (subsampling_x, subsampling_y) = (rng.below(2) as u8, rng.below(2) as u8);
                        let (shift_x, shift_y) = if plane > 0 { (subsampling_x, subsampling_y) } else { (0, 0) };
                        let step = |shift: u8| 4usize >> shift;
                        let mi_cols = x / step(shift_x) + 1 + rng.below((width - x) / step(shift_x));
                        let mi_rows = y / step(shift_y) + 1 + rng.below((height - y) / step(shift_y));
                        let c = Case {
                            x,
                            y,
                            have_left,
                            have_above,
                            have_above_rt: flags & 4 != 0,
                            have_below_lft: flags & 8 != 0,
                            mode,
                            log2_w,
                            log2_h,
                            params: IntraParams {
                                plane,
                                subsampling_x,
                                subsampling_y,
                                bit_depth,
                                mi_cols,
                                mi_rows,
                                ..mode_params
                            },
                        };
                        let image = Image::random(width, height, bit_depth, &mut rng);
                        let mut expected = image.clone();
                        texten::predict_intra(&mut expected, &c);
                        if let Some(found) = difference(&run::<P>(&image, &c), &expected) {
                            panic!("{found} i ett plan om {width}x{height}: {c:?}");
                        }
                        cases += 1;
                    }
                }
            }
        }
        assert!(cases > 40_000);
    }

    #[test]
    fn som_texten_med_8_bitar() {
        compare_with_text::<u8>(8, 1);
    }

    #[test]
    fn som_texten_med_10_bitar() {
        compare_with_text::<u16>(10, 2);
    }

    #[test]
    fn som_texten_med_12_bitar() {
        compare_with_text::<u16>(12, 3);
    }

    /// All sizes that `predict_intra` accepts, also those the standard
    /// never gives (for example 4x64).
    fn every_size() -> impl Iterator<Item = (usize, usize)> {
        (2..=6).flat_map(|log2_w| (2..=6).map(move |log2_h| (log2_w, log2_h)))
    }

    /// The three kinds of pixels: `f::<u8>(8)`, `f::<u16>(10)` and `f::<u16>(12)`.
    macro_rules! every_depth {
        ($test:ident) => {
            $test::<u8>(8);
            $test::<u16>(10);
            $test::<u16>(12);
        };
    }

    fn flat_edges_give_flat_block<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 10);
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            for (mode, mode_params) in every_mode(&mut rng) {
                for flags in 0..4 {
                    let value = rng.below(1 << bit_depth) as i32;
                    let (x, y) = (4 + 4 * rng.below(2), 4 + 4 * rng.below(2));
                    let flat = Image::flat(x + 2 * w, y + 2 * h, value);
                    // What is in the block before must not show afterwards.
                    let mut image = flat.clone();
                    for i in 0..h {
                        for j in 0..w {
                            image.set((y + i) as i32, (x + j) as i32, rng.below(1 << bit_depth) as i32);
                        }
                    }
                    let c = Case {
                        x,
                        y,
                        have_left: true,
                        have_above: true,
                        have_above_rt: flags & 1 != 0,
                        have_below_lft: flags & 2 != 0,
                        mode,
                        log2_w,
                        log2_h,
                        params: IntraParams { bit_depth, plane: rng.below(3) as u8, ..mode_params },
                    };
                    if let Some(found) = difference(&run::<P>(&image, &c), &flat) {
                        panic!("{found}, ska vara {value} överallt: {c:?}");
                    }
                }
            }
        }
    }

    #[test]
    fn platt_kant_ger_platt_ruta() {
        every_depth!(flat_edges_give_flat_block);
    }

    fn missing_edges_give_fixed_values<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 20);
        let mid = 1 << (bit_depth - 1);
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            // The block lies in the corner of the plane, and there is nothing to read.
            for (mode, expected) in [(DC_PRED, mid), (V_PRED, mid - 1), (H_PRED, mid + 1), (PAETH_PRED, mid)] {
                let image = Image::random(w, h, bit_depth, &mut rng);
                let c = Case {
                    x: 0,
                    y: 0,
                    have_left: false,
                    have_above: false,
                    have_above_rt: rng.flag(),
                    have_below_lft: rng.flag(),
                    mode,
                    log2_w,
                    log2_h,
                    params: IntraParams { enable_intra_edge_filter: rng.flag(), ..params(bit_depth) },
                };
                assert_eq!(run::<P>(&image, &c), Image::flat(w, h, expected), "{c:?}");
            }
        }
    }

    #[test]
    fn utan_kanter_blir_det_fasta_varden() {
        every_depth!(missing_edges_give_fixed_values);
    }

    fn v_and_h_copy_the_edge<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 30);
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            for round in 0..8 {
                let (x, y) = (4 + 4 * rng.below(2), 4 + 4 * rng.below(2));
                // Every other time the picture ends in the middle of the block, and then the last pixel is repeated.
                let (width, height) = (x + w + rng.below(8), y + h + rng.below(8));
                let (mi_cols, mi_rows) = if round % 2 == 0 {
                    (width / 4, height / 4)
                } else {
                    (x / 4 + 1 + rng.below(w / 4), y / 4 + 1 + rng.below(h / 4))
                };
                let (max_x, max_y) = (mi_cols * 4 - 1, mi_rows * 4 - 1);
                let image = Image::random(width, height, bit_depth, &mut rng);
                let mut c = Case {
                    x,
                    y,
                    have_left: true,
                    have_above: true,
                    have_above_rt: rng.flag(),
                    have_below_lft: rng.flag(),
                    mode: V_PRED,
                    log2_w,
                    log2_h,
                    params: IntraParams {
                        mi_cols,
                        mi_rows,
                        enable_intra_edge_filter: rng.flag(),
                        filter_type: rng.flag(),
                        ..params(bit_depth)
                    },
                };
                let vertical = run::<P>(&image, &c);
                c.mode = H_PRED;
                let horizontal = run::<P>(&image, &c);
                for i in 0..h {
                    for j in 0..w {
                        let (row, col) = ((y + i) as i32, (x + j) as i32);
                        let above = image.at(y as i32 - 1, (x + j).min(max_x) as i32);
                        let left = image.at((y + i).min(max_y) as i32, x as i32 - 1);
                        assert_eq!(vertical.at(row, col), above, "V_PRED i ({j}, {i}): {c:?}");
                        assert_eq!(horizontal.at(row, col), left, "H_PRED i ({j}, {i}): {c:?}");
                    }
                }
            }
        }
    }

    #[test]
    fn v_och_h_kopierar_kanten() {
        every_depth!(v_and_h_copy_the_edge);
    }

    fn dc_is_the_mean<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 40);
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            for flags in 0..4 {
                for round in 0..6 {
                    let (have_left, have_above) = (flags & 1 != 0, flags & 2 != 0);
                    let (x, y) = (4 * usize::from(have_left), 4 * usize::from(have_above));
                    // Sometimes all pixels are as bright as they can be: that shows if the sum does not fit.
                    let image = if round == 0 {
                        Image::flat(x + w, y + h, (1 << bit_depth) - 1)
                    } else {
                        Image::random(x + w, y + h, bit_depth, &mut rng)
                    };
                    let above: i32 =
                        if have_above { (0..w).map(|j| image.at(y as i32 - 1, (x + j) as i32)).sum() } else { 0 };
                    let left: i32 =
                        if have_left { (0..h).map(|i| image.at((y + i) as i32, x as i32 - 1)).sum() } else { 0 };
                    let (w_i, h_i) = (w as i32, h as i32);
                    let expected = match (have_left, have_above) {
                        (true, true) => (above + left + (w_i + h_i) / 2) / (w_i + h_i),
                        (true, false) => (left + h_i / 2) / h_i,
                        (false, true) => (above + w_i / 2) / w_i,
                        (false, false) => 1 << (bit_depth - 1),
                    };
                    let c = Case {
                        x,
                        y,
                        have_left,
                        have_above,
                        have_above_rt: rng.flag(),
                        have_below_lft: rng.flag(),
                        mode: DC_PRED,
                        log2_w,
                        log2_h,
                        params: IntraParams { plane: rng.below(3) as u8, ..params(bit_depth) },
                    };
                    let found = run::<P>(&image, &c);
                    for i in 0..h {
                        for j in 0..w {
                            assert_eq!(found.at((y + i) as i32, (x + j) as i32), expected, "({j}, {i}): {c:?}");
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn dc_ar_medelvardet_av_kanterna_som_finns() {
        every_depth!(dc_is_the_mean);
    }

    #[test]
    fn paeth_valjer_den_narmaste_grannen() {
        // (above, left, corner) and the answer. The distances are |above - corner| for
        // left, |left - corner| for above and |above + left - 2 corner| for the corner.
        let cases = [
            (20, 12, 10, 20), // above closest
            (12, 20, 10, 20), // left closest
            (10, 20, 15, 15), // the corner closest
            (12, 6, 10, 6),   // left and corner equally close: left goes first
            (6, 12, 10, 6),   // above and corner equally close: above goes first
            (13, 10, 10, 13), // above at distance 0
            (255, 0, 0, 255),
            (0, 255, 255, 0),
        ];
        for (above, left, top_left, expected) in cases {
            let mut dst = [0u8; 1];
            paeth_row(&mut dst, &[above], left, top_left);
            assert_eq!(dst[0], expected, "ovan {above}, vänster {left}, hörn {top_left}");
            let mut dst = [0u16; 1];
            paeth_row(&mut dst, &[u16::from(above) * 16], u16::from(left) * 16, u16::from(top_left) * 16);
            assert_eq!(dst[0], u16::from(expected) * 16);
        }

        // A whole block: every pixel chooses for itself.
        let mut image = Image::flat(5, 5, 0);
        let (above, left, top_left) = ([20, 12, 10, 12], [12, 20, 15, 6], 10);
        image.set(0, 0, top_left);
        for k in 0..4 {
            image.set(0, k + 1, above[k as usize]);
            image.set(k + 1, 0, left[k as usize]);
        }
        let c = Case {
            x: 1,
            y: 1,
            have_left: true,
            have_above: true,
            have_above_rt: false,
            have_below_lft: false,
            mode: PAETH_PRED,
            log2_w: 2,
            log2_h: 2,
            params: params(8),
        };
        let found = run::<u8>(&image, &c);
        let expected = [[20, 12, 12, 12], [20, 20, 20, 20], [20, 15, 15, 15], [20, 6, 6, 6]];
        for (i, row) in expected.iter().enumerate() {
            for (j, &value) in row.iter().enumerate() {
                assert_eq!(found.at(i as i32 + 1, j as i32 + 1), value, "({j}, {i})");
            }
        }
    }

    #[test]
    fn kanda_svar_langs_vinklar() {
        // 45 degrees without the edge filter: every row is the row above moved one
        // more step, and after the last pixel of the edge that pixel is repeated.
        let mut image = Image::flat(9, 5, 0);
        for j in 0..9 {
            image.set(0, j, 10 * j);
        }
        let mut c = Case {
            x: 1,
            y: 1,
            have_left: true,
            have_above: true,
            have_above_rt: true,
            have_below_lft: false,
            mode: D45_PRED,
            log2_w: 2,
            log2_h: 2,
            params: params(8),
        };
        let found = run::<u8>(&image, &c);
        for i in 0..4 {
            for j in 0..4 {
                assert_eq!(found.at(i + 1, j + 1), 10 * (i + j + 2).min(8), "45 grader ({j}, {i})");
            }
        }
        // Without the pixels at the top right, the block's last pixel above is repeated.
        c.have_above_rt = false;
        let found = run::<u8>(&image, &c);
        for i in 0..4 {
            for j in 0..4 {
                assert_eq!(found.at(i + 1, j + 1), 10 * (i + j + 2).min(4), "45 grader utan höger ({j}, {i})");
            }
        }

        // 135 degrees: the diagonal comes from the corner, what is above it from
        // the edge above and what is below it from the left edge.
        let mut image = Image::flat(5, 5, 0);
        image.set(0, 0, 100);
        for k in 1..5 {
            image.set(0, k, 100 + k);
            image.set(k, 0, 100 - k);
        }
        c.mode = D135_PRED;
        let found = run::<u8>(&image, &c);
        for i in 0..4 {
            for j in 0..4 {
                assert_eq!(found.at(i + 1, j + 1), 100 + j - i, "135 grader ({j}, {i})");
            }
        }

        // 203 degrees: dy is 27, so the first column lies 27/64 of the way between two
        // pixels in the left edge: (19 * a + 13 * b + 16) >> 5.
        let mut image = Image::flat(5, 9, 0);
        let left = [0, 32, 64, 96, 128, 160, 192, 224];
        for (k, &value) in left.iter().enumerate() {
            image.set(k as i32 + 1, 0, value);
        }
        c.mode = D203_PRED;
        c.have_below_lft = true;
        let found = run::<u8>(&image, &c);
        for i in 0..4 {
            assert_eq!(found.at(i as i32 + 1, 1), (19 * left[i] + 13 * left[i + 1] + 16) >> 5, "203 grader rad {i}");
        }
        // The third column: idx is 81, that is, one whole step and 17/64 more.
        // The weight is (81 >> 1) & 31 = 8.
        for i in 0..4 {
            assert_eq!(found.at(i as i32 + 1, 3), (24 * left[i + 1] + 8 * left[i + 2] + 16) >> 5, "203 grader rad {i}");
        }
    }

    #[test]
    fn kanda_svar_for_kantfilter_och_uppsampling() {
        // 7.11.2.12 with the kernel 0, 4, 8, 4, 0. The corner stays.
        let mut edge = [10u8, 20, 40, 80];
        edge_filter(&mut edge, 1);
        assert_eq!(edge, [10, 23, 45, 70]);
        // The kernel 2, 4, 4, 4, 2.
        let mut edge = [10u16, 20, 40, 80];
        edge_filter(&mut edge, 3);
        assert_eq!(edge, [10, 29, 46, 63]);
        // Strength 0 changes nothing, and a flat edge stays flat.
        let mut edge = [10u8, 20, 40, 80];
        edge_filter(&mut edge, 0);
        assert_eq!(edge, [10, 20, 40, 80]);
        for strength in 1..=3 {
            let mut edge = [77u8; 129];
            edge_filter(&mut edge, strength);
            assert_eq!(edge, [77; 129]);
        }

        // 7.11.2.11 with numPx 3: buf[ -1..2 ] is 10, 20, 40, 80.
        let mut edge = [0u8; EDGE_LEN];
        edge[EDGE_PAD - 1..EDGE_PAD + 3].copy_from_slice(&[10, 20, 40, 80]);
        edge_upsample(&mut edge, 3, 255);
        assert_eq!(edge[..EDGE_PAD + 5], [10, 14, 20, 28, 40, 61, 80]);
        // The filter overshoots at a sharp edge, and then the value is clipped.
        let mut edge = [0u16; EDGE_LEN];
        edge[EDGE_PAD - 1..EDGE_PAD + 4].copy_from_slice(&[0, 0, 1023, 1023, 0]);
        edge_upsample(&mut edge, 4, 1023);
        // -0 + 9 * 0 + 9 * 1023 - 1023 = 8184, and 9 * 2046 = 18414 which becomes 1151 and is clipped.
        assert_eq!(edge[..EDGE_PAD + 7], [0, 0, 0, 512, 1023, 1023, 1023, 512, 0]);
    }

    #[test]
    fn kanda_svar_for_filtret_i_rutor() {
        // FILTER_DC_PRED on the first 4x2 pixels, computed by hand from
        // the table: the neighbors are 10 to 50 above and 60, 70 to the left.
        let mut image = Image::flat(5, 5, 0);
        for j in 0..5 {
            image.set(0, j, 10 + 10 * j);
        }
        image.set(1, 0, 60);
        image.set(2, 0, 70);
        let c = Case {
            x: 1,
            y: 1,
            have_left: true,
            have_above: true,
            have_above_rt: false,
            have_below_lft: false,
            mode: DC_PRED,
            log2_w: 2,
            log2_h: 2,
            params: IntraParams { use_filter_intra: true, filter_intra_mode: 0, ..params(8) },
        };
        let found = run::<u8>(&image, &c);
        let rows: Vec<i32> = (1..3).flat_map(|i| (1..5).map(move |j| (i, j))).map(|(i, j)| found.at(i, j)).collect();
        assert_eq!(rows, [54, 52, 53, 56, 65, 59, 58, 60]);
    }

    fn never_outside_the_plane<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 50);
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            for (mode, mode_params) in every_mode(&mut rng) {
                // All flags, also those that cannot be right in the corner of the plane.
                for flags in 0..16 {
                    // The plane ends where the block ends and starts at most one pixel
                    // before it. If anything reads further away, the view complains.
                    let (x, y) = (rng.below(2), rng.below(2));
                    let image = Image::random(x + w, y + h, bit_depth, &mut rng);
                    // The picture can end anywhere, also before the block or far beyond the plane.
                    let limits = [0, 1, w / 4, h / 4, (x + w) / 4 + 1, usize::MAX];
                    let c = Case {
                        x,
                        y,
                        have_left: flags & 1 != 0,
                        have_above: flags & 2 != 0,
                        have_above_rt: flags & 4 != 0,
                        have_below_lft: flags & 8 != 0,
                        mode,
                        log2_w,
                        log2_h,
                        params: IntraParams {
                            plane: rng.below(3) as u8,
                            subsampling_x: rng.below(2) as u8,
                            subsampling_y: rng.below(2) as u8,
                            bit_depth,
                            mi_cols: limits[rng.below(limits.len())],
                            mi_rows: limits[rng.below(limits.len())],
                            ..mode_params
                        },
                    };
                    let found = run::<P>(&image, &c);
                    // What lies before the block is untouched, and the block is written
                    // with values that fit in the bit depth.
                    for row in 0..y + h {
                        for col in 0..x + w {
                            let value = found.at(row as i32, col as i32);
                            if row < y || col < x {
                                assert_eq!(value, image.at(row as i32, col as i32), "({col}, {row}): {c:?}");
                            } else {
                                assert!(value >> bit_depth == 0, "({col}, {row}) är {value}: {c:?}");
                            }
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn laser_aldrig_utanfor_planet() {
        every_depth!(never_outside_the_plane);
    }

    #[test]
    fn orimliga_varden_kraschar_inte() {
        let mut rng = Rng(60);
        let sizes = [0, 1, 2, 3, 6, 7, 31, 32, 63, 64, usize::MAX];
        let places = [0, 1, 3, 4, 15, 16, 17, 100, usize::MAX / 2, usize::MAX - 1, usize::MAX];
        let bytes = [0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 12, 13, 16, 127, 128, 255];
        for round in 0..40_000 {
            let mut pick = |values: &[usize]| values[rng.below(values.len())];
            // Every other time the block fits in the plane, so that the rest of the values get read too.
            let (x, y, log2_w, log2_h) = if round % 2 == 0 {
                (pick(&[0, 1, 4]), pick(&[0, 1, 4]), pick(&[2, 3, 4]), pick(&[2, 3, 4]))
            } else {
                (pick(&places), pick(&places), pick(&sizes), pick(&sizes))
            };
            let (width, height) = if round % 2 == 0 {
                (x + (1 << log2_w) + pick(&[0, 1, 9]), y + (1 << log2_h) + pick(&[0, 1, 9]))
            } else {
                (1 + pick(&[0, 3, 4, 7, 8, 16, 20]), 1 + pick(&[0, 3, 4, 7, 8, 16, 20]))
            };
            let c = Case {
                x,
                y,
                have_left: pick(&[0, 1]) == 1,
                have_above: pick(&[0, 1]) == 1,
                have_above_rt: pick(&[0, 1]) == 1,
                have_below_lft: pick(&[0, 1]) == 1,
                mode: pick(&[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 25, 255]) as u8,
                log2_w,
                log2_h,
                params: IntraParams {
                    plane: pick(&bytes) as u8,
                    subsampling_x: pick(&bytes) as u8,
                    subsampling_y: pick(&bytes) as u8,
                    bit_depth: pick(&bytes) as u8,
                    mi_cols: pick(&places),
                    mi_rows: pick(&places),
                    enable_intra_edge_filter: pick(&[0, 1]) == 1,
                    angle_delta: pick(&bytes) as u8 as i8,
                    use_filter_intra: pick(&[0, 0, 0, 1]) == 1,
                    filter_intra_mode: pick(&bytes) as u8,
                    filter_type: pick(&[0, 1]) == 1,
                },
            };
            let image = Image::flat(width, height, 3);
            let fits = |at: usize, log2: usize, size: usize| {
                (2..=6).contains(&log2) && at < size && (1 << log2) <= size - at
            };
            let valid = fits(x, log2_w, width) && fits(y, log2_h, height) && c.mode <= PAETH_PRED;
            for found in [run::<u8>(&image, &c), run::<u16>(&image, &c)] {
                // Outside the block the plane is untouched, and a block that does not exist
                // or does not fit changes nothing.
                for row in 0..height {
                    for col in 0..width {
                        let inside =
                            valid && (x..x + (1 << log2_w)).contains(&col) && (y..y + (1 << log2_h)).contains(&row);
                        assert!(inside || found.at(row as i32, col as i32) == 3, "({col}, {row}): {c:?}");
                    }
                }
            }
        }
    }

    fn only_what_may_be_read<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 70);
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            for (mode, mode_params) in every_mode(&mut rng) {
                for flags in 0..16 {
                    if w * h >= 1024 && rng.below(4) != 0 {
                        continue;
                    }
                    let (have_left, have_above) = (flags & 1 != 0, flags & 2 != 0);
                    let (have_above_rt, have_below_lft) = (flags & 4 != 0, flags & 8 != 0);
                    let (x, y) = (4 * usize::from(have_left), 4 * usize::from(have_above));
                    let (width, height) = (x + 2 * w + 2, y + 2 * h + 2);
                    let (mi_cols, mi_rows) = (x / 4 + 1 + rng.below(w / 2), y / 4 + 1 + rng.below(h / 2));
                    let (max_x, max_y) = (mi_cols * 4 - 1, mi_rows * 4 - 1);
                    let c = Case {
                        x,
                        y,
                        have_left,
                        have_above,
                        have_above_rt,
                        have_below_lft,
                        mode,
                        log2_w,
                        log2_h,
                        params: IntraParams { bit_depth, mi_cols, mi_rows, ..mode_params },
                    };
                    // What the standard lets the process read: the row above up
                    // to aboveLimit, the column to the left down to leftLimit
                    // and the corner when both edges exist.
                    let last_above = max_x.min(x + if have_above_rt { 2 * w } else { w } - 1);
                    let last_left = max_y.min(y + if have_below_lft { 2 * h } else { h } - 1);
                    let readable = |col: usize, row: usize| {
                        (have_above && row + 1 == y && col >= x && col <= last_above)
                            || (have_above && have_left && row + 1 == y && col + 1 == x)
                            || (have_left && col + 1 == x && row >= y && row <= last_left)
                    };
                    let first = Image::random(width, height, bit_depth, &mut rng);
                    let mut second = Image::random(width, height, bit_depth, &mut rng);
                    for row in 0..height {
                        for col in 0..width {
                            if readable(col, row) {
                                second.set(row as i32, col as i32, first.at(row as i32, col as i32));
                            }
                        }
                    }
                    let (first, second) = (run::<P>(&first, &c), run::<P>(&second, &c));
                    for row in y..y + h {
                        for col in x..x + w {
                            let (a, b) = (first.at(row as i32, col as i32), second.at(row as i32, col as i32));
                            assert_eq!(a, b, "({col}, {row}) beror på något som inte får läsas: {c:?}");
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn beror_bara_pa_det_som_far_lasas() {
        every_depth!(only_what_may_be_read);
    }

    /// get_filter_type and is_smooth as they are written in 7.11.2.8. `None` if
    /// any of the blocks read lies outside the grid.
    #[allow(clippy::too_many_arguments)]
    fn get_filter_type(
        grid: &[Mi],
        cols: i32,
        mi_row: i32,
        mi_col: i32,
        plane: i32,
        subsampling_x: bool,
        subsampling_y: bool,
        avail_u: bool,
        avail_l: bool,
        avail_u_chroma: bool,
        avail_l_chroma: bool,
    ) -> Option<bool> {
        let rows = grid.len() as i32 / cols;
        let is_smooth = |row: i32, col: i32| {
            if row < 0 || col < 0 || row >= rows || col >= cols {
                return None;
            }
            let at = &grid[(row * cols + col) as usize];
            let mode;
            if plane == 0 {
                mode = at.y_mode;
            } else {
                if at.ref_frame[0] > INTRA_FRAME {
                    return Some(false);
                }
                mode = at.uv_mode;
            }
            Some(mode == SMOOTH_PRED || mode == SMOOTH_V_PRED || mode == SMOOTH_H_PRED)
        };
        let mut above_smooth = false;
        let mut left_smooth = false;
        if if plane == 0 { avail_u } else { avail_u_chroma } {
            let mut r = mi_row - 1;
            let mut c = mi_col;
            if plane > 0 {
                if subsampling_x && (mi_col & 1) == 0 {
                    c += 1;
                }
                if subsampling_y && (mi_row & 1) != 0 {
                    r -= 1;
                }
            }
            above_smooth = is_smooth(r, c)?;
        }
        if if plane == 0 { avail_l } else { avail_l_chroma } {
            let mut r = mi_row;
            let mut c = mi_col - 1;
            if plane > 0 {
                if subsampling_x && (mi_col & 1) != 0 {
                    c -= 1;
                }
                if subsampling_y && (mi_row & 1) == 0 {
                    r += 1;
                }
            }
            left_smooth = is_smooth(r, c)?;
        }
        Some(above_smooth || left_smooth)
    }

    #[test]
    fn filtertypen_laser_ratt_grannar() {
        let mut rng = Rng(80);
        let (rows, cols) = (7, 6);
        let mut compared = 0;
        for _ in 0..200 {
            // Half of the blocks are smooth in some plane, and some predict from other pictures.
            let grid: Vec<Mi> = (0..rows * cols)
                .map(|_| Mi {
                    y_mode: [DC_PRED, SMOOTH_PRED, SMOOTH_V_PRED, SMOOTH_H_PRED, PAETH_PRED, 14, 25][rng.below(7)],
                    uv_mode: [DC_PRED, SMOOTH_PRED, SMOOTH_V_PRED, SMOOTH_H_PRED, D45_PRED, 13][rng.below(6)],
                    ref_frame: [[INTRA_FRAME, -1], [INTRA_FRAME, -1], [LAST_FRAME, -1]][rng.below(3)],
                    ..Mi::default()
                })
                .collect();
            let view = MiView::from_slice(&grid, cols, rows, cols);
            for mi_row in 0..rows {
                for mi_col in 0..cols {
                    for bits in 0..64 {
                        let plane = (bits & 3) as u8 % 3;
                        let (subsampling_x, subsampling_y) = (bits & 4 != 0, bits & 8 != 0);
                        let (avail_u, avail_l) = (bits & 16 != 0, bits & 32 != 0);
                        // The flags for the other kind of plane must not matter.
                        let (other_u, other_l) = (rng.flag(), rng.flag());
                        let (luma, chroma) = if plane == 0 {
                            ((avail_u, avail_l), (other_u, other_l))
                        } else {
                            ((other_u, other_l), (avail_u, avail_l))
                        };
                        let expected = get_filter_type(
                            &grid,
                            cols as i32,
                            mi_row as i32,
                            mi_col as i32,
                            i32::from(plane),
                            subsampling_x,
                            subsampling_y,
                            luma.0,
                            luma.1,
                            chroma.0,
                            chroma.1,
                        );
                        let found = filter_type(
                            view,
                            mi_row,
                            mi_col,
                            plane,
                            u8::from(subsampling_x),
                            u8::from(subsampling_y),
                            avail_u,
                            avail_l,
                        );
                        // Outside the grid there is no reference, but nothing may crash.
                        if let Some(expected) = expected {
                            assert_eq!(found, expected, "rad {mi_row}, kolumn {mi_col}, plan {plane}");
                            compared += 1;
                        }
                    }
                }
            }
        }
        assert!(compared > 100_000);

        // The neighbors one at a time, in 4:2:0: only the block the standard points out counts.
        let smooth = Mi { y_mode: SMOOTH_PRED, uv_mode: SMOOTH_H_PRED, ..Mi::default() };
        let check = |at: (usize, usize), block: (usize, usize), plane: u8, above: bool| {
            let mut grid = vec![Mi::default(); 64];
            grid[at.0 * 8 + at.1] = smooth;
            let view = MiView::from_slice(&grid, 8, 8, 8);
            filter_type(view, block.0, block.1, plane, 1, 1, above, !above)
        };
        // Luma: the block straight above and the block straight to the left.
        assert!(check((3, 4), (4, 4), 0, true));
        assert!(check((4, 3), (4, 4), 0, false));
        assert!(!check((3, 5), (4, 4), 0, true));
        assert!(!check((3, 4), (4, 4), 0, false));
        // Chroma, the block on an even row and even column: (row - 1, column + 1) and (row + 1, column - 1).
        assert!(check((3, 5), (4, 4), 1, true));
        assert!(!check((3, 4), (4, 4), 1, true));
        assert!(check((5, 3), (4, 4), 2, false));
        assert!(!check((4, 3), (4, 4), 2, false));
        // Chroma, the block on an odd row and odd column: (row - 2, column) and (row, column - 2).
        assert!(check((3, 5), (5, 5), 1, true));
        assert!(!check((4, 5), (5, 5), 1, true));
        assert!(check((5, 3), (5, 5), 2, false));
        assert!(!check((5, 4), (5, 5), 2, false));
        // A smooth neighbor that predicts from another picture does not count for chroma.
        let mut grid = vec![Mi::default(); 64];
        grid[3 * 8 + 5] = Mi { ref_frame: [LAST_FRAME, -1], ..smooth };
        assert!(!filter_type(MiView::from_slice(&grid, 8, 8, 8), 4, 4, 1, 1, 1, true, true));
        assert!(filter_type(MiView::from_slice(&grid, 8, 8, 8), 4, 5, 0, 1, 1, true, true));
    }

    fn run_cfl<P: Pixel>(
        luma: &Image,
        chroma: &Image,
        at: (usize, usize),
        log2: (usize, usize),
        p: &CflParams,
    ) -> Image {
        let luma = Pixels::<P>::new(luma);
        let mut chroma = Pixels::<P>::new(chroma);
        predict_chroma_from_luma(luma.view(), &mut chroma.plane(), at.0, at.1, log2.0, log2.1, p);
        chroma.image()
    }

    fn cfl_like_the_text<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 90);
        let mut cases = 0;
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            for (subsampling_x, subsampling_y) in [(0, 0), (1, 0), (1, 1), (0, 1)] {
                for round in 0..if w * h >= 1024 { 6 } else { 24 } {
                    let (start_x, start_y) = (4 * rng.below(3), 4 * rng.below(3));
                    // Luma is predicted to the end of the block, or ends somewhere before or after.
                    let (end_x, end_y) = ((start_x + w) << subsampling_x, (start_y + h) << subsampling_y);
                    let (max_luma_w, max_luma_h) = match round % 3 {
                        0 => (end_x, end_y),
                        1 => (4 + 4 * rng.below(end_x / 4 + 2), 4 + 4 * rng.below(end_y / 4 + 2)),
                        // The standard always gives whole fours, but the limit must hold for any numbers.
                        _ => (2 + rng.below(end_x + 6), 2 + rng.below(end_y + 6)),
                    };
                    let p = CflParams {
                        alpha: rng.below(33) as i8 - 16,
                        max_luma_w,
                        max_luma_h,
                        subsampling_x,
                        subsampling_y,
                        bit_depth,
                    };
                    let luma = Image::random(max_luma_w + rng.below(3), max_luma_h + rng.below(3), bit_depth, &mut rng);
                    // The value in the chroma block beforehand can be anything.
                    let chroma = if round % 2 == 0 {
                        Image::random(start_x + w + rng.below(3), start_y + h + rng.below(3), bit_depth, &mut rng)
                    } else {
                        Image::flat(start_x + w, start_y + h, rng.below(1 << bit_depth) as i32)
                    };
                    let mut expected = chroma.clone();
                    let at = (start_x as i32, start_y as i32);
                    let log2 = (log2_w as i32, log2_h as i32);
                    texten::predict_chroma_from_luma(&luma, &mut expected, at.0, at.1, log2.0, log2.1, &p);
                    let found = run_cfl::<P>(&luma, &chroma, (start_x, start_y), (log2_w, log2_h), &p);
                    if let Some(found) = difference(&found, &expected) {
                        panic!("{found} med rutan {w}x{h} i ({start_x}, {start_y}): {p:?}");
                    }
                    cases += 1;
                }
            }
        }
        assert!(cases > 1500);
    }

    #[test]
    fn farg_ur_luma_som_texten() {
        every_depth!(cfl_like_the_text);
    }

    #[test]
    fn farg_ur_luma_med_kanda_svar() {
        // 4:4:4 and 4x4: fifteen luma pixels are 100 and one is 116. With three
        // fractional bits the average is (15 * 800 + 928 + 8) >> 4 = 808,
        // and with alpha 4 the chroma moves -1 and +8 respectively from 50.
        let mut luma = Image::flat(4, 4, 100);
        luma.set(2, 1, 116);
        let chroma = Image::flat(4, 4, 50);
        let mut p =
            CflParams { alpha: 4, max_luma_w: 4, max_luma_h: 4, subsampling_x: 0, subsampling_y: 0, bit_depth: 8 };
        let mut expected = Image::flat(4, 4, 49);
        expected.set(2, 1, 58);
        assert_eq!(run_cfl::<u8>(&luma, &chroma, (0, 0), (2, 2), &p), expected);
        assert_eq!(run_cfl::<u16>(&luma, &chroma, (0, 0), (2, 2), &p), expected);
        // The other way: +1 and -8, and the rounding is mirrored around zero.
        p.alpha = -4;
        let mut expected = Image::flat(4, 4, 51);
        expected.set(2, 1, 42);
        assert_eq!(run_cfl::<u8>(&luma, &chroma, (0, 0), (2, 2), &p), expected);

        // 4:2:0: four luma pixels per chroma pixel. A square with the sum 464
        // among squares with the sum 400 gives the same numbers as above.
        let mut luma = Image::flat(8, 8, 100);
        for (row, col, value) in [(4, 2, 110), (4, 3, 120), (5, 2, 130), (5, 3, 104)] {
            luma.set(row, col, value);
        }
        p = CflParams { alpha: 4, max_luma_w: 8, max_luma_h: 8, subsampling_x: 1, subsampling_y: 1, bit_depth: 8 };
        let mut expected = Image::flat(4, 4, 49);
        expected.set(2, 1, 58);
        assert_eq!(run_cfl::<u8>(&luma, &chroma, (0, 0), (2, 2), &p), expected);

        // The result is clipped to the bit depth.
        let mut luma = Image::flat(4, 4, 0);
        luma.set(0, 0, 1023);
        p = CflParams { alpha: 16, max_luma_w: 4, max_luma_h: 4, subsampling_x: 0, subsampling_y: 0, bit_depth: 10 };
        let found = run_cfl::<u16>(&luma, &Image::flat(4, 4, 1000), (0, 0), (2, 2), &p);
        assert_eq!(found.at(0, 0), 1023);
        assert_eq!(found.at(3, 3), 1000 - ((16 * 512 + 32) >> 6));
        let found = run_cfl::<u16>(&luma, &Image::flat(4, 4, 5), (0, 0), (2, 2), &p);
        assert_eq!(found.at(3, 3), 0);
    }

    fn cfl_leaves_dc_alone<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth) + 100);
        for (log2_w, log2_h) in every_size() {
            let (w, h) = (1usize << log2_w, 1usize << log2_h);
            for (subsampling_x, subsampling_y) in [(0, 0), (1, 0), (1, 1)] {
                let (luma_w, luma_h) = (w << subsampling_x, h << subsampling_y);
                let mut p = CflParams {
                    alpha: 0,
                    max_luma_w: luma_w,
                    max_luma_h: luma_h,
                    subsampling_x,
                    subsampling_y,
                    bit_depth,
                };
                let chroma = Image::random(w, h, bit_depth, &mut rng);
                // Without alpha nothing happens, whatever luma is.
                let luma = Image::random(luma_w, luma_h, bit_depth, &mut rng);
                assert_eq!(run_cfl::<P>(&luma, &chroma, (0, 0), (log2_w, log2_h), &p), chroma);
                // Flat luma does not deviate from its average.
                p.alpha = rng.below(33) as i8 - 16;
                let luma = Image::flat(luma_w, luma_h, rng.below(1 << bit_depth) as i32);
                assert_eq!(run_cfl::<P>(&luma, &chroma, (0, 0), (log2_w, log2_h), &p), chroma, "{p:?}");
            }
        }
    }

    #[test]
    fn farg_ur_luma_utan_avvikelse_andrar_inget() {
        every_depth!(cfl_leaves_dc_alone);
    }

    #[test]
    fn farg_ur_luma_med_orimliga_varden_kraschar_inte() {
        let mut rng = Rng(110);
        let sizes = [0, 1, 2, 3, 5, 6, 7, 64, usize::MAX];
        let places = [0, 1, 2, 3, 4, 5, 8, 16, 60, 64, 65, usize::MAX / 2, usize::MAX];
        let bytes = [0, 1, 2, 8, 10, 12, 16, 127, 128, 255];
        for round in 0..40_000 {
            let mut pick = |values: &[usize]| values[rng.below(values.len())];
            // Every other time the block fits in the chroma plane, however far luma reaches.
            let (at, log2) = if round % 2 == 0 {
                ((pick(&[0, 1, 4]), pick(&[0, 1, 4])), (pick(&[2, 3, 4]), pick(&[2, 3, 4])))
            } else {
                ((pick(&places), pick(&places)), (pick(&sizes), pick(&sizes)))
            };
            let chroma = if round % 2 == 0 {
                Image::flat(at.0 + (1 << log2.0) + pick(&[0, 1]), at.1 + (1 << log2.1) + pick(&[0, 1]), 7)
            } else {
                Image::flat(1 + pick(&[0, 3, 4, 7, 8, 15, 63]), 1 + pick(&[0, 3, 4, 7, 8, 15, 63]), 7)
            };
            let luma = Image::flat(1 + pick(&[0, 1, 3, 7, 8, 15, 31]), 1 + pick(&[0, 1, 3, 7, 8, 15, 31]), 9);
            let p = CflParams {
                alpha: pick(&bytes) as u8 as i8,
                max_luma_w: pick(&places),
                max_luma_h: pick(&places),
                subsampling_x: pick(&bytes) as u8,
                subsampling_y: pick(&bytes) as u8,
                bit_depth: pick(&bytes) as u8,
            };
            // Luma is flat, so the chroma must stay whatever the rest looks like.
            assert_eq!(run_cfl::<u8>(&luma, &chroma, at, log2, &p), chroma, "{at:?} {log2:?} {p:?}");
            assert_eq!(run_cfl::<u16>(&luma, &chroma, at, log2, &p), chroma, "{at:?} {log2:?} {p:?}");
        }
    }

    /// FNV-1a over the pixels, two bytes per pixel.
    fn checksum(values: impl Iterator<Item = i32>) -> u64 {
        let mut hash = 0xCBF2_9CE4_8422_2325_u64;
        for value in values {
            for byte in [value & 0xFF, value >> 8] {
                hash = (hash ^ byte as u64).wrapping_mul(0x0100_0000_01B3);
            }
        }
        hash
    }

    /// Converts a row from `FACIT` and compares the block with the one the decoders got.
    fn facit_case<P: Pixel>(line: &str) {
        let parts: Vec<&str> = line.split('|').collect();
        let head: Vec<&str> = parts[0].split(' ').collect();
        let number = |i: usize| head[i].parse::<i32>().unwrap();
        let flag = |i: usize| head[10].as_bytes()[i] == b'1';
        let bit_depth = number(0) as u8;
        let digits = if bit_depth == 8 { 2 } else { 3 };
        let samples = |text: &str| -> Vec<i32> {
            let one = |digits: &[u8]| i32::from_str_radix(std::str::from_utf8(digits).unwrap(), 16).unwrap();
            text.as_bytes().chunks(digits).map(one).collect()
        };
        let (sub_x, sub_y) = (number(2) as u8, number(3) as u8);
        let (log2_w, log2_h) = (number(4) as usize, number(5) as usize);
        let (w, h) = (1usize << log2_w, 1usize << log2_h);
        let (above, left, luma) = (samples(parts[1]), samples(parts[2]), samples(parts[3]));
        assert_eq!((above.len(), left.len()), (w + h + 1, w + h), "{line}");

        // The block lies at (1, 1), with the edges along the first row and column of the plane.
        let mut image = Image::flat(1 + w + h, 1 + w + h, 0);
        for (i, &value) in above.iter().enumerate() {
            image.set(0, i as i32, value);
        }
        for (i, &value) in left.iter().enumerate() {
            image.set(1 + i as i32, 0, value);
        }
        let (filter, alpha) = (number(8), number(9));
        let case = Case {
            x: 1,
            y: 1,
            have_left: flag(0),
            have_above: flag(1),
            have_above_rt: flag(2),
            have_below_lft: flag(3),
            mode: number(6) as u8,
            log2_w,
            log2_h,
            params: IntraParams {
                plane: number(1) as u8,
                subsampling_x: sub_x,
                subsampling_y: sub_y,
                enable_intra_edge_filter: number(12) == 1,
                angle_delta: number(7) as i8,
                use_filter_intra: filter > 0,
                filter_intra_mode: (filter - 1).max(0) as u8,
                filter_type: number(11) == 1,
                ..params(bit_depth)
            },
        };
        let mut found = run::<P>(&image, &case);
        if case.params.plane > 0 {
            // The block's use_filter_intra remains set when chroma is predicted, but applies only to luma.
            let mut with_flag = case;
            with_flag.params.use_filter_intra = true;
            assert_eq!(run::<P>(&image, &with_flag), found, "{line}");
        }
        if alpha != 0 {
            // Luma is at the same position as the chroma block, in its own resolution.
            let luma_w = w << sub_x;
            assert_eq!(luma.len(), luma_w * (h << sub_y), "{line}");
            let mut luma_image = Image::flat((1 + w) << sub_x, (1 + h) << sub_y, 0);
            for (i, &value) in luma.iter().enumerate() {
                luma_image.set(((1 << sub_y) + i / luma_w) as i32, ((1 << sub_x) + i % luma_w) as i32, value);
            }
            let p = CflParams {
                alpha: alpha as i8,
                max_luma_w: luma_image.width,
                max_luma_h: luma_image.height,
                subsampling_x: sub_x,
                subsampling_y: sub_y,
                bit_depth,
            };
            found = run_cfl::<P>(&luma_image, &found, (1, 1), (log2_w, log2_h), &p);
        }
        let block = (0..h).flat_map(|i| (0..w).map(move |j| (i, j))).map(|(i, j)| found.at(1 + i as i32, 1 + j as i32));
        assert_eq!(checksum(block), u64::from_str_radix(parts[4], 16).unwrap(), "{line}");
    }

    #[test]
    fn samma_svar_som_libaom_och_dav1d() {
        assert!(FACIT.len() >= 100);
        for line in FACIT {
            if line.starts_with("8 ") {
                facit_case::<u8>(line);
            }
            facit_case::<u16>(line);
        }
    }

    /// How long each kind of prediction takes per pixel, for square
    /// blocks. Run with `cargo test --release intra::tests::fart -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart() {
        use std::time::{Duration, Instant};
        fn time<P: Pixel>(bit_depth: u8, level: Level) {
            // A smooth picture with a little noise.
            let (width, height) = (256usize, 256usize);
            let mut state = 1u32;
            let mut data: Vec<P> = (0..width * height)
                .map(|i| {
                    state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                    let level = (i % width * 3 + i / width * 2) % 160 + 40 + (state >> 29) as usize;
                    P::from_i32((level << (bit_depth - 8)) as i32)
                })
                .collect();
            let luma = data.clone();
            let best_of = |f: &mut dyn FnMut()| {
                let mut best = Duration::MAX;
                for _ in 0..7 {
                    let start = Instant::now();
                    f();
                    best = best.min(start.elapsed());
                }
                best
            };
            let kinds: [(&str, u8, i8); 13] = [
                ("DC", DC_PRED, 0),
                ("V", V_PRED, 0),
                ("H", H_PRED, 0),
                ("PAETH", PAETH_PRED, 0),
                ("SMOOTH", SMOOTH_PRED, 0),
                ("SMOOTH_V", SMOOTH_V_PRED, 0),
                ("SMOOTH_H", SMOOTH_H_PRED, 0),
                ("z1 45", D45_PRED, 0),
                ("z1 73", D67_PRED, 2),
                ("z2 113", D113_PRED, 0),
                ("z2 135", D135_PRED, 0),
                ("z2 163", D157_PRED, 2),
                ("z3 203", D203_PRED, 0),
            ];
            println!("{bit_depth} bitar, {level:?}, ns per punkt för sidan 4, 8, 16, 32 och 64:");
            for (name, mode, angle_delta) in kinds {
                let mut line = format!("  {name:<9}");
                for log2 in 2..=6usize {
                    let side = 1usize << log2;
                    let p = IntraParams { enable_intra_edge_filter: true, angle_delta, ..params(bit_depth) };
                    let calls = (1usize << 21) >> (2 * log2);
                    let mut frame = PlaneMut::from_slice(&mut data, width, width, height);
                    let took = best_of(&mut || {
                        for call in 0..calls {
                            // A few different places, all with the edges in place.
                            let (x, y) = (64 + 4 * (call & 7), 64 + 4 * ((call >> 3) & 7));
                            predict_intra_at(level, &mut frame, x, y, true, true, true, true, mode, log2, log2, None, &p);
                        }
                    });
                    line += &format!(" {:6.3}", took.as_secs_f64() * 1e9 / (calls * side * side) as f64);
                }
                println!("{line}");
            }
            let mut line = "  färg ur luma".to_string();
            for log2 in 2..=5usize {
                let side = 1usize << log2;
                let p = CflParams { alpha: -7, max_luma_w: 256, max_luma_h: 256, subsampling_x: 1, subsampling_y: 1, bit_depth };
                let calls = (1usize << 21) >> (2 * log2);
                let luma = PlaneRef::from_slice(&luma, width, width, height);
                let mut chroma = PlaneMut::from_slice(&mut data, width, width, height);
                let took = best_of(&mut || {
                    for call in 0..calls {
                        let (x, y) = (4 * (call & 7), 4 * ((call >> 3) & 7));
                        predict_chroma_from_luma_at(level, luma, &mut chroma, x, y, log2, log2, &p);
                    }
                });
                line += &format!(" {:6.3}", took.as_secs_f64() * 1e9 / (calls * side * side) as f64);
            }
            println!("{line}");
        }
        for level in cpu::all() {
            time::<u8>(8, level);
            time::<u16>(10, level);
        }
    }

    /// Known answers from two other decoders. Every row is a block from a picture that
    /// both libaom (aomdec) and dav1d have decoded, identical bit for bit, from a
    /// stream from aomenc. The blocks are chosen so that they are only a prediction,
    /// without a residual, and so that no other kind of prediction gives the same pixels.
    /// The edges are taken from the decoded picture, and the block the decoders got
    /// is saved as a checksum.
    ///
    /// A row is: BitDepth, plane, subsampling_x, subsampling_y, log2 of
    /// the width, log2 of the height, the mode, AngleDelta, filter_intra_mode + 1 (0 is
    /// without), alpha (anything but 0 is chroma from luma), haveLeft haveAbove
    /// haveAboveRt haveBelowLft, filterType, enable_intra_edge_filter | the row
    /// above from the corner | the column to the left | luma under the block (only
    /// for chroma from luma) | the checksum. A pixel is two hex digits with 8
    /// bits and three otherwise.
    const FACIT: &[&str] = &[
        "8 1 1 0 2 2 0 0 0 -5 1111 1 1|c3b49b8c8769696969|c2724132322e2526|7e7772706e6d6c6c87807b7773716f6e8c86817d797673718e8a87837f7b7875|8c35f5ba0dcd7471",
        "8 1 1 1 2 2 0 0 0 15 1110 1 1|b58e83736d49494949|b6b6b6b6b9b9b9b9|202c3438474f54571e293338434e53561c2631373e4c51561b232f363a4b50551a212d3538484f541b1f2a3338444e531c1d2631373f4d521d1b2430363b4c51|7aa1617ab767fc12",
        "8 2 0 0 2 2 0 0 0 6 1100 0 1|77efefefefaeaeaeae|acaaa8a854364141|cbbeb5b1dbcec6bde2d9d1c8e5dfd9d2|5eb0af4d1eb1bfcd",
        "8 1 1 1 2 3 0 0 0 4 1110 0 1|8926262626262626263d3d3d3d|7e7e7e7e7e7e7e7e7e929ea2|9ba2a9aeb2b5b7b8949ba2a7abaeb0b08d949ba0a4a7a9aa888f969b9fa2a4a4848b92979b9ea0a081888f94989b9d9d7f868d9296999b9c7e868c9296999a9b7c848a90949798997c82888d919394957b81868b8e9091927b8085898c8e8f8f7b8084878a8c8d8d7a7f8386898a8b8c7a7f8285888a8a8b7a7f828588898a8b|701585210c07e931",
        "8 1 1 0 2 3 0 0 0 -6 1110 1 1|62626262b5b5b5b5b5c9c9c7c0|6274838f989fa3a5c4c4c4c4|8c94999ca3a7a9aa82898f949ba0a3a57d82888d93999da07a7e82868c91969a797b7e82878b90948682818284878b8fb29e948b89888a8cbdafa69d95908e8f|e048b654ea77c89b",
        "8 2 0 0 2 3 0 0 0 12 1111 0 1|1a1a1a1a1a1a1a1a1a1a1a1a1a|7e7e7e7e7e7e7e7ebbbbbbbb|d7cec1b5d8d3c7b9d4d6ccbfcfd8d1c5ced7d6cbced0d7cfceced9d5ceced2d7|32ca5546277bf287",
        "8 1 0 0 3 2 0 0 0 4 1100 1 1|e1e2e5d8c2a995867c7f7f7f7f|e1d1c7c4c1a9828491a7b5b9|958f8a8988868584958f8a8988868584958f8a8988868584958f8a8988868584|c0bc80efadabcb45",
        "8 1 1 0 3 2 0 0 0 4 1101 0 1|3e94754a362216141414141414|3e3e3e3e3e3e3e3e3e3e3e3e|8c837c76716e6c6b56514c49464443439c938c85817d7b7b6c66605b57555353a59d958f8a8785847a726b66615e5d5ca8a098928d8a88877e766f696562605f|a91f7a728f6db8d0",
        "8 1 1 1 3 2 0 0 0 -8 1100 0 1|95babababababababa99999999|959595959d5f444458585858|9c9c9c9c9c9c9c9c9c9c9c9c9c9c9c9c96979797979898989898999999999a9a8f90909191929293939494949495959583838484858586868787888889898a8a777778797a7a7b7b7c7c7d7d7e7e7f7f6869696a6b6c6c6d6e6e6f70717172735c5c5d5d5e5e5f5f60606162636364654f4f5050515152525353545455555656|a2b0da5c71f55413",
        "8 1 0 0 2 4 0 0 0 -7 1110 1 1|222222222222222222172b363a585858587b7b7b7b|2226292c2f323537393a3c3d3e3f3f3f3f320f11|7d50352c8a5d423996694e45a1745950ab7f645bb5886d64be91766dc5987d75cc9f847bd2a58a81d6aa8f86dbae938adeb1968de0b39890e1b59a91e2b59a91|af16f2ca1c2ecc69",
        "8 1 1 1 2 4 0 0 0 -11 1110 0 1|16393838373c4e585c818181818181818181818181|151413131211100f0e0e0c0c0b0a090975757575|68656361605f5f5c67646261605f5f59656361605f5f5c54646261605f5e584f6361605f5f5b544a6261605f5e574e4661605f5f5b53494461605f5d574d4642605f5f5a52484341605f5d564c4542405f5f5a514743413f5f5c554b4542403e5f59504743413f3e5c544a4442403e3d584f4643413f3e3d534a4442403e3d3d464843413f3d3d3d4a4542403e3d3d3d4743413f3d3d3d3d4442403e3d3d3d3d43413f3d3d3d3d3d413f3e3d3d3d3d3d403e3d3d3d3d3d3d3f3e3d3d3d3d3d3d3e3d3d3d3d3d3d3d3e3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d|ceffdba327c7b738",
        "8 1 1 1 3 3 0 0 0 6 1110 1 0|828a8a8a8a8a8a8a8a8a8a8a8a8a898888|828b919394999fa17f7f7f7f7f7f7f7f|5656565656565452504f4e4d4c4b48485656565656565656565656565451504f5656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656565656585857575656565656565656565656565b5a5a5a5959585857575656565656565d5d5c5c5b5b5b5a5a5a595958585757656362615f5e5d5d5c5c5b5b5b5a5a5a6d6c6a696766646362605f5e5d5d5c5c717170706f6f6d6c6a69676664636160|08b0b714b35ca9eb",
        "8 1 0 0 3 3 0 0 0 15 1110 0 1|945d5d5d5d5f5c58564949494949494949|babababababababababababababababa|202c3438474f54571e293338434e53561c2631373e4c51561b232f363a4b50551a212d3538484f541b1f2a3338444e531c1d2631373f4d521d1b2430363b4c51|1aa214673c3b7018",
        "8 2 1 0 3 3 0 0 0 13 0111 0 1|5ab9b9b9b9d8d8d8d8dededededededede|5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a5a|9696969696969696979797979797979796969696969696969797979797979797969696969696969697979797979797979696969696969696979797979797979796969696969696969797979797979797969696969696969697979797979797979696969696969696979797979797979796969696969696969797979797979797|b01fc1499d188c25",
        "8 1 0 0 4 2 0 0 0 6 1101 0 1|9fada4a2a1a1a1a1a1a1a1a1a1a1a1a1a19fa0a1a2|9f9f9f9f9f9f9f9f9fa0a2a06d636c7676767676|d0d6dce2e6eaedf0f2f3f4f4f4f4f4f4d0d6dce2e6eaedf0f2f3f4f4f4f4f4f4d0d6dce2e6eaedf0f2f3f4f4f4f4f4f4d0d6dce2e6eaedf0f2f3f4f4f4f4f4f4|fa51c6f5d4a00025",
        "8 2 0 0 4 4 0 0 0 -3 1110 0 1|bbaaa5a09c98948f8a8176695b4c3f3329211d1a1a1a1a1a1a1a1a1a1a1a1b1b1c|a9a8a6a5a4a4a4a4a4a4a4a4a4a4a4a480808080808080808080808080808080|a1a1a1a09c948b7f7369625e5d5d5d5d9ea1a1a1a09c948b7f7369625e5d5d5d9b9ea1a1a1a09c948b7f7369625e5d5d979b9ea1a1a1a09c948b7f7369625e5d92979b9ea1a1a1a09c948b7f7369625e8f92979b9ea1a1a1a09c948b7f7369628d8f92979b9ea1a1a1a09c948b7f73698b8d8f92979b9ea1a1a1a09c948b7f738a8b8d8f92979b9ea1a1a1a09c948b7f898a8b8d8f92979b9ea1a1a1a09c948b88898a8b8d8f92979b9ea1a1a1a09c948788898a8b8d8f92979b9ea1a1a1a09c868788898a8b8d8f92979b9ea1a1a1a085868788898a8b8d8f92979b9ea1a1a18585868788898a8b8d8f92979b9ea1a1848585868788898a8b8d8f92979b9ea1|ec1032219f346d29",
        "8 0 0 0 2 2 0 0 0 0 1111 1 1|55688799a0a0a0a0a0|5453525130303030||c483b11893580da5",
        "8 2 0 0 2 3 0 0 0 0 1100 0 1|e1dfd8d4d38683828181818181|dbd5cecaeafafdfdf1e5dfdf||8905a03f92600825",
        "8 2 1 1 3 2 0 0 0 0 1101 1 1|ab9f9b989593929191babababa|ababababababababacc3d1d6||e0607816b121fba5",
        "8 1 0 0 2 4 0 0 0 0 1110 1 1|4e4e4e4e4e4e4e4e4e4e4e4e4e7f7f7f7f7f7f7f7f|4e58626b737b82888d9296999b9d9e9fd2d2ddde||ebd6ee138556c325",
        "8 1 1 1 3 3 0 0 0 0 1111 1 1|3f3e3c3b3938373534333231302f2f2e2d|4b4a4947454442413f3e3d3c3b3a3a3b||ac4094fa8e149e25",
        "8 1 1 1 4 2 0 0 0 0 1101 0 1|ae786d63584e46423b393839393939393a3d3d3d3d|3939393939393939979797979797979797979797||d71ff4167f9a5425",
        "8 1 1 0 3 4 0 0 0 0 1010 0 1|62626262626262626262626262626262626262626262626262|97979797dedededea3a3a3a32d2d2d2d4444444433333333||656b5dc56b0aad25",
        "8 0 0 0 4 3 0 0 0 0 1100 1 1|a7a79382756a635e5d5d5a5857555454537172727272727272|1852d6cfcfbbb0acf5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5||60d03727566b9f25",
        "8 0 0 0 3 5 0 0 0 0 1110 0 1|75757577797a7a7a7a7d7d7d7d7d97a5aaababababacacacacacadadadadaeaeae1f1f1f1f1f1f1f1f|a4a4a4a5a5a5a5a57f7f7f7f7f7f7f7f7f7f7e75737373736d6d6d6d6d6d6d6de8e8e8e8e8e8e8e8||aae7cff823854b25",
        "8 0 0 0 4 4 0 0 0 0 1100 0 1|0b5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5fe3e3e3e3d7d7d7d785858585a6a6a6a6|0b0e12161b20252b3035393d4043454747474747474747474747474747474747||6da6c552134ee725",
        "8 1 0 0 5 3 0 0 0 0 1101 0 1|ae786d63584e46413b3939393939393939393939393939393939393939393939393d3d3d3d3d3d3d3d|39393939393939393939393939393939979797979797979797979797979797979797979797979797||4dbbb8119eb00f25",
        "8 0 0 0 4 5 0 0 0 0 1110 1 1|1c1c1e1f212222232324272a2d2f3031313f3f3f3f3f3f3f3f3f3f3f3f3f3f3f3f6f737576767878787878787878787878|797979797979797979797979797979797979797979797979797979797979797947474747474747474747474747474747||5a51208d68cdab25",
        "8 2 1 1 5 4 0 0 0 0 1100 0 1|84c3c3c3c3c3c3c3c3262626262626262619191919191919196767676767676767645f5a56514e4a474543414141414141|8e939a9ea4a8abb0b5b8bfc7cfd8e4e7e7e8e9eaebececedeeefeff0f1f1f2f2f3f3f4f4f5f5f5f5f6f6f6f6f6f6f7f7||a934a7b3cefe4b25",
        "8 0 0 0 5 5 0 0 0 0 0110 1 0|3cd8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d8b6b4b3b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b1af5b25211e1e1e1e1e1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d|3d3e3f3f3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e4141414143474d531a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a14141414141414141414141414141414||017ddb93f7953325",
        "8 0 0 0 5 6 0 0 0 0 1110 0 1|c4c4c4c4c4c4c4c4c4c4c4c4c4c4c5c5c5c4b4a5978a7e73696059534e4a47454524242424242424242424242424242424242424242424242424242424242424242424242424242424242424242424242424242424242424242424242424242424|616161616161616161616161616161616161616161616161616161616161616187878787878787878787878787878787878787878787878787878787878787874646464646464646464646464646464646464646464646464646464646464646||c2ce24206ccac325",
        "8 0 0 0 2 4 0 0 1 0 1110 1 1|0b0b0b0b0b5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f5f|0b131b22282e34393d414446484a4a4b4b4b4b4b||f0ab8c43099fdbad",
        "8 0 0 0 3 4 0 0 1 0 1111 1 0|7276767676767676766c6c6c6c6c6c6c6c8383838383838383|72726c3d1b1b1b1b2da7a7a7a7a7a7a7a7a7a7a7a7a7a7a7||ffd75149a07b7c40",
        "8 0 0 0 5 3 0 0 1 0 1101 0 1|41a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6848484848484848484848484848484845959595959595959|4141414141474e58636e78818a939ca4acb4bbc1c8cdd3d8dde2e6e9eceff2f46d6d6d6d6d6d6d6d||8ab867b25443698b",
        "8 0 0 0 5 5 0 0 1 0 1111 0 1|9be3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e3e31b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b|9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b||1622238f33d6328d",
        "8 0 0 0 2 2 0 0 2 0 0011 0 1|0fa1a1a1a1a1a1a1a1|5757575757575757||107a0316389f8ce5",
        "8 0 0 0 3 5 0 0 2 0 1110 0 1|81818181818181818181818181818181818285898c8f9295979a9c9fa1a3a5a7a9abacaeafb0b2b3b3|79716b686563605e5b5a58575554525251504f4e4d4c4c4b4b4a4a4a4a4a4a4a4848484646464646||36350bc19b0383dc",
        "8 0 0 0 4 5 0 0 2 0 1110 1 1|4649525a61666a6c6d717a8a94979a9d9ff6f6f6f6f6f6f6f6f6f6f6f6f6f6f6f614141414141414141414141414141414|71717171717171717171717171717171717171717171717171717171717171712e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e||6234de0f8ef2bf25",
        "8 0 0 0 4 2 0 0 3 0 1100 0 1|721919243a527faed4d5d4d4d3d3d3d3d365656565|86959ea7d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3||cbcdbf1ec4d7f14d",
        "8 0 0 0 3 2 0 0 4 0 1101 0 0|49787b7c7d838d979f9f9f9f9f|494949494952595f64686a6a||589615212a53bf84",
        "8 0 0 0 3 3 0 0 4 0 1110 0 1|7074787b7d7f8182838485858686878787|6960584f483f39332e2a272422201f1d||cf3850f619170f29",
        "8 0 0 0 4 3 0 0 4 0 1111 0 0|1ed2d2d2d2d2d2d2d2d2d2d2d2bb9680797979797979797979|1e1e1e1e1e1e1e1e1f2123262f3335354646464652525252||dbbbbc16a266ab8c",
        "8 0 0 0 4 4 0 0 4 0 0110 0 1|8b96969696969696969797979797979797d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9|8b8b8b8b8b8b8b8b8b8b8b8b8b8b8b8b7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f||25ccca14f0056d55",
        "8 0 0 0 2 3 0 0 5 0 1100 0 1|c4c7cbcfd4c5b4a8a0d7e7cbbc|8b6a58473c312b2534343434||fb03a93a62570c81",
        "8 0 0 0 5 4 0 0 5 0 1111 1 1|62625e5a5753504d4a4744413e3c3a37353332302e2d2b2a29282726262525252525252525252525252525252525252525|626262626262626262626262626262626262626262626262626262626262626263636363636363636363636363636363||cac0d260bd846f79",
        "8 1 1 1 2 2 2 0 0 0 1111 1 1|98876b5a548b8b8b8b|95828e8d8d8d8d8d||9abcd78d0ed04825",
        "8 0 0 0 2 2 12 0 0 0 1100 1 1|f0f1f2f3f4f4f4f4f4|eeebe8e7e7e7e7e7||4cf0bca8adbf1e77",
        "8 1 1 0 2 2 9 0 0 0 0011 0 1|0334343434464d5251|8e8e8e8e8e8e8e8e||308742f22ebd75ed",
        "8 1 0 0 2 3 9 0 0 0 1100 0 1|f9f9f9f9f9b8b8b8b8b8b8b8b8|75756e605e5d5c5c5c5c5c5c||6b6a51ed46470498",
        "8 1 1 1 3 2 9 0 0 0 1100 0 1|ec2424242424242424bdbdbdbd|c7c7c7c799999999f6f6f6f6||a13e5e90765f97c6",
        "8 0 0 0 2 4 9 0 0 0 1110 0 1|1111111111111111111111111111405c6581818181|e9e9e9e9e9e9e9e9e9e9e9e9e9e9e9e92a2a2a2a||69c7c3641c5a99fe",
        "8 0 0 0 3 3 9 0 0 0 1100 0 1|1d0a0a0a0a97979797f9f9f9f9f9f9f9f9|393939393a3b3c3d4042444650545759||ad21143a9cd51f1c",
        "8 0 0 0 4 2 9 0 0 0 1100 0 1|e5d4c1c3aea29494867d74746a645d5d5646434b50|e5e5e5e5e6e6e6e7e8eaebebebdfd2c5c5ad9f9a||e6fef05870414b74",
        "8 1 1 0 3 4 9 0 0 0 1000 0 1|edededededededededa3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3|8787878787878787e1e94e041d1d1d1d1d1d1d1d12101010||9b0628ee6c595ae4",
        "8 2 1 1 4 3 9 0 0 0 1100 0 1|dacdcdcdcdcdcdcdcd5050505050505050fbfbfbfb6b6b6b6b|dadadadadadadadadcdcdcdcdcdcdcdce4e4e4e4e4e4e4e4||8524ca82c5167de8",
        "8 1 0 0 4 4 9 0 0 0 1100 0 1|3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3e3f3f3f404041414141424242424242|f8f8f8f8f8f8f8f8f8f8f8f8f8f8f8f86161616161616161616e75787c7c7c7c||83a92a952b64d227",
        "8 2 1 1 4 5 9 0 0 0 1110 1 1|0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a343b3f424446494c50555a5f666e7b8ca0b2bfc6c8c8c8c8c8c8c8c8c8|d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d56a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a||cc494548d44ea83b",
        "8 2 0 0 5 4 9 0 0 0 1100 0 1|dacdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd50505050505050505050505050505050fbfbfbfbfbfbfbfb6b6b6b6b6b6b6b6b|dadadadadadadadadadadadadadadadadcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdce4e4e4e4e4e4e4e4e4e4e4e4e4e4e4e4||83feae0a47a0c2d2",
        "8 0 0 0 5 5 9 0 0 0 1111 0 1|fcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcfc|39393939393939393939393939393939393939393939393939393939393939393939393939393939393939393939393939393939393939393939393939393939||74e6f84b036e2580",
        "8 0 0 0 5 6 9 0 0 0 1111 0 1|24efefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefefeff0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0|24242424242424242424242424242424242424242424242424242424242424242424242424242b476e7b818181818181818181818181818181818181818181818181818181818181818181818181818181818181818181818181818181818181||fb63e487bc49ec56",
        "8 0 0 0 2 4 11 0 0 0 1110 1 1|252525252525252525808080808080808080808080|2535414547494b4c4e4f50515253545462626262||96a22988668b6c79",
        "8 0 0 0 3 3 11 0 0 0 0011 0 1|93706d6b686664615f5c5a585653514f4d|2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e||ae50c41bc0f8dce5",
        "8 0 0 0 4 2 11 0 0 0 1111 0 1|747d8080807f7b78759da99ca8a1a3a7aaa6a6a6a6|706b6662605d5b5b5b5b5b5b5a555a5b6a6a6a6a||d03c493ce2710ae4",
        "8 2 1 0 4 3 11 0 0 0 1101 0 1|d8494949494949494949494949494949491313131313131313|fffffff0d5bcaea9b1b1b0aeaaa6a29f7879797979797979||e083ae6c4b25ad5e",
        "8 2 1 0 4 5 11 0 0 0 1100 0 1|2120202020202020202020202020202020c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3c3|606060605d7cf9f6f6f6f6f6fbfbfbfba9a9a9a9a9a9a9a98f80777484848484404040404180a6b3bdbdbdbdbec5bdbe||8c927c6d968a8f9a",
        "8 0 0 0 5 6 11 0 0 0 1000 0 1|a4a4a4a4a4a4a4a4a498989898978f8d8c8c8c8c8c8c8c8c8c8c8c8c8c8c8c8c8c80808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080|2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2929292929292929292929292929292929292929292929292929292929292929a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a49b8687878787879a99999999999999||7d099c8457e53025",
        "8 1 1 0 2 3 10 0 0 0 1111 0 1|2e6a40362d2825242424242424|6e7475898a8a8a8a8a8a8a8a||d316d640ce802246",
        "8 0 0 0 3 2 10 0 0 0 1101 0 1|ab8c88837e776e65606060605e|acadafb0b1b2b4b4b6b6b7b8||9d09d932a5922da8",
        "8 1 1 0 3 4 10 0 0 0 1111 0 1|797e7f80828d919292acacacacacacacac0e0e0e0e0e0e0e0e|434343434343434343434343434343434242424242424242||475c081a06b8c08f",
        "8 1 1 1 3 5 10 0 0 0 1110 1 1|ef0d0d0d0d0d0d0d0d0d0d0d0d0d0d0d0d808080808080808080808080808080808080808080808080|e8e4e0ddd9d6d3d0cdcac8c5c2c0bebcbab8b7b5b3b2b1b0afaeadadacacacacb1b1b1b1b1b1b1b1||c0340067fc5657e5",
        "8 0 0 0 4 4 10 0 0 0 1010 0 1|5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d5d|91919191cdcdcdcd3a3a3a3a5d5d5d5d5e5f60616262626230303030c0c0c0c0||6c0090ec67fdda65",
        "8 0 0 0 4 4 10 0 0 0 0011 0 1|2d4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a|2626262626262626262626262626262626272728282929292a2a2a2a2a2b2b2b||eeb939128c850425",
        "8 2 0 0 5 3 10 0 0 0 1101 0 1|3e3d3025507e9098989897938c857f7d7da3a3a3a3a3a3a3a3efefefefefefefefa8a8a8a8a8a8a8a8|8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d898989898989898989898989898989891919191919191919||fcee3cbe4c9079ed",
        "8 0 0 0 5 4 10 0 0 0 1111 1 1|6b6b686563605e5b585653514f4c4a48464442403e3c3a38363533312f2e2c2b29282625242322201f1e1d1c1b1a1a1918|73737373737373737373737373737373737373737373737373737373737373739b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b||4c083b2a755d32ad",
        "8 0 0 0 4 6 10 0 0 0 1111 0 1|0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e7575757575757575757575757575757575757575757575757575757575757575|0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e1b354e68757575757575757575757575757575757575757575757575757575757575||968f1c9f499a17e5",
        "8 0 0 0 2 2 1 0 0 0 1100 0 1|4e48443d3737373737|5156595d6b6b6c6c||9a3284ab61e63345",
        "8 0 0 0 2 2 3 -2 0 0 1111 1 1|9a9797979793929292|9a9a9a9aaabdc8cc||5df84e0d6937dd0a",
        "8 0 0 0 2 2 8 1 0 0 1111 1 1|b6bbc1c6cbd0d4d6d7|b6b4b2b1b0afaeae||adc9782ae0361c94",
        "8 0 0 0 2 2 8 3 0 0 1110 1 1|838b92979b9e9e9e9e|8587898b8d8f9092||ee1aeadd115f4978",
        "8 0 0 0 2 2 8 -2 0 0 1111 1 0|222c3c464a4f575c5e|3136414750555d61||a1e2775bfd3c4972",
        "8 1 1 1 2 2 3 2 0 0 1111 1 1|635d5d5d5d4b4b4b4b|6867646363636267||c829b06605d5858c",
        "8 2 0 0 2 2 8 0 0 0 1100 0 1|7a7a7b7c7efbfbfbfb|79786a4140404040||3d7faafa81b8a638",
        "8 2 1 1 2 2 8 -3 0 0 1110 0 1|191d2e3b4444444444|1919191919191919||a936af0e623800a0",
        "8 1 1 1 2 3 8 0 0 0 1110 0 0|dc84849898989a61bfd9d9d9d9|272727277373737340404040||a57d71c53e626fc0",
        "8 0 0 0 3 2 3 -1 0 0 1111 1 1|1a2f51656c6c6c6c6c7387a9be|415c5c5c5d5e5f606d6d6d6d||32d9a6a0164a2cd6",
        "8 1 0 0 2 4 1 -2 0 0 1110 0 1|7b57626a71777b7d7e7e81848688898a8a8a8a8a8a|7b7b7b7b7b7b6e4d423c3e3f404040402e2e2e2e||85d25854329d0c5b",
        "8 2 0 0 2 4 8 -2 0 0 1110 0 1|753535353535353535353535353535353520212223|7575757575747274a5a49b909090909095959595||91fa63eb49ab102e",
        "8 0 0 0 3 3 1 -3 0 0 0111 1 1|2e81818080807f7f7f7f7f7f7f7f7f7f7f|2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e||1cced308cbe7dd93",
        "8 0 0 0 3 3 8 2 0 0 1100 1 1|7e7e7d7d7d7d7d818a878888898a8b8c8d|7e7e7e7e7e7d7d7d868a92969da1a7ab||5df6f4c26af1f541",
        "8 0 0 0 3 3 3 3 0 0 1111 0 1|edececebebeaeaeae9e9e8e8e8e7e7e7e6|eeeff0f1f2f3f4f5f6f8f9fafbfbfcfd||e1dd45e10e1b6738",
        "8 0 0 0 3 3 8 2 0 0 1100 0 0|acaba7a2958b85878271716e6a64646464|acacacacacacacac5a5a5a5a5a5a5a5a||95bcd9ec34d73f99",
        "8 2 1 0 3 3 3 1 0 0 1111 0 1|424e5d67707a858e9797999b9d9e9fa0a0|5b5b5b5b5b5b5b5b6365676c72727272||2581cda0e03e8740",
        "8 0 0 0 4 2 1 -3 0 0 1101 0 1|97979788807d7c7b7b7b7b7b7b7b7a7978efefefef|9797979797979797979796969492909090909090||0bc395d515464061",
        "8 0 0 0 4 2 1 -3 0 0 1101 0 0|96969696928f8c8a898989898989898987efefefef|9696969696969696969696969491908f8f8f8f8f||3daa3a65986f831f",
        "8 0 0 0 3 4 8 -2 0 0 1111 0 1|6c6c67636262605f5f5f4f4542423f3d3d8080808080808080|83807b71665b50463e37332f2c292623201e1c1a18171513||30412d6ed2abb9b9",
        "8 2 1 0 3 4 1 -3 0 0 1100 0 1|a1a09f9e9c9c9c9c9cadadadadafaea69c9b9c9c9c9c9c9c9c|9a9b9b9ca099959494969797dddddddd0c0c0c0c0c0c0c0c||49da3c49ee037a99",
        "8 2 1 1 3 4 1 -1 0 0 1110 1 0|cfcfd9f7997272727272727272727272727e7e7e7e7e7e7e7e|dbdbdbdbdbdbdbdbdbd7d1d1d0d0d0d07f7f7f7f7f7f7f7f||d94b873d13246a9c",
        "8 2 0 0 4 3 8 2 0 0 1111 0 1|521d21272a2f3336393c3e3f41424444444547464443434343|535b5d687b7b7b7b7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f7f||0b9bc29b6e9b4dad",
        "8 0 0 0 3 5 8 -1 0 0 1100 0 1|5f5f4f4542423f3d3d8080808080808080808080808080808080808080808080808080808080808080|5c59544f4a46444241403f3e3e3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d3d6d6d6d6d6c676158||a79b821e73e4ecc8",
        "8 0 0 0 4 4 3 2 0 0 1110 0 0|53535353531c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1c1d1e20222222222222222222|5353535353535353535353535353535353535353535353535353535353535353||c6f636401f2b1416",
        "8 0 0 0 4 4 1 -1 0 0 1110 0 1|97b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1d1d1d1d1d1d1d1d1|a2a2a2a2a2a2a2a28f8f8f8f8f8f8f8fbebebebebebebebebebebebebebebebe||a46eeb747221d43f",
        "8 0 0 0 4 5 3 3 0 0 1110 1 0|4c4c4c4c4c4c4c4c4c4c4c4c4c4c4c4c4c5d5d5d5d5d5d5d5d6b6b6b6b6b6b6b6be0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0|4c5054575a5d6062646667696a6a6b6b6b757e878f969da3a8acb0b3b6b8b8b980808080808080808080808080808080||0515273b76c45c12",
        "8 1 0 0 5 4 3 -3 0 0 1101 0 1|40686f767a7a7a7a7a7a7e7e868686868687868686898a8a8b8d8d8d8d8d8d8d8d72727272727272727272727272727272|2e2e2e2e2e2e2e2e2e2e2e2e2e2e2e2c2e2d2c2c2c2c2d2d2d2d2d2d2f2f2f2ff1f1f1f1c9c9c9c9bcbcbcbcbcbcbcbc||cb9c6068cd223756",
        "8 2 1 1 5 5 3 -1 0 0 1100 1 1|d8d7c2ad9a8878695c51473f38332e2c2c72706e6c6a68676665646363626161615f5d5b595856545351504e4d4c4b494847464645444343424241414140404040|d8d8d8d8d8d8d8b6b6b6b6b670675f574f49423c36312d2925221f1d1b1a1919bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb||d535ea652ef2ee25",
        "8 0 0 0 6 6 3 0 0 0 1110 1 1|0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e75757575757575757575757575757575|0f1a25303b454f58616a727a82888f969ca1a6abb0b4b7babdc0c3c4c6c6c7c7c7c7c8c8c8c9c9c9cacacacacbcbcbcbcbcccccccccccccccdcdcdcdcdcdcdcd1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d1d9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b9b||df2f705c5158be83",
        "8 0 0 0 2 2 4 -1 0 0 1100 1 1|abbed3e0e1e1e0dfdf|a7a5a5a5a5a6a7a7||3080fcedabcbd3cb",
        "8 0 0 0 2 2 4 -3 0 0 1111 0 1|b2afad898987868686|4747474747474747||66fb49c59f9a53c7",
        "8 0 0 0 2 2 5 3 0 0 1110 0 1|303b50595e60636567|2e2c2b2b2a292929||bb042df902eb35a7",
        "8 0 0 0 2 2 4 3 0 0 1110 0 1|54595d616567686868|4e47423c322b2928||07e8078a7bf4b8ee",
        "8 0 0 0 2 2 5 1 0 0 1111 1 1|c0a48f858383838383|c0b2aaa79f9f9f53||9b391580e944a214",
        "8 0 0 0 2 2 1 3 0 0 1110 0 1|2225292c3035393e41|2221212121202020||27647fd2ccbe85e1",
        "8 0 0 0 2 2 5 0 0 0 1110 1 0|636f828d919ea9b4bc|7592a4aa65656565||cfe18bf318895f72",
        "8 1 1 1 2 2 6 -3 0 0 1111 0 1|747372706e6b686563|8d8d8d8e8f909191||f43d8bfdfd89b6ac",
        "8 1 1 1 2 2 6 -1 0 0 1100 1 1|616161616121212121|666e72748d8d8d8e||0ff8b3ed13dd7eb5",
        "8 1 1 1 2 2 5 2 0 0 1100 1 1|fc525252529a9a9a9a|c4c4c4c4d1d1d1d1||e64ceb41cb6f4852",
        "8 1 1 0 2 2 6 0 0 0 1101 1 1|0a0a0d0e0f0f0f0f0f|ffffffffbcbcbcbc||598279bdf9a845a3",
        "8 2 1 1 2 2 6 -2 0 0 1110 1 1|2b0d324b485c5c5c5c|484848488b8b8b8b||f92fb426014f511b",
        "8 2 1 1 2 2 5 0 0 0 1111 1 1|6f0505050565656565|768c999d9dacacca||ebf7c462a293f48f",
        "8 0 0 0 2 3 6 2 0 0 1111 1 1|11111111111111111111405c65|2c3945505b646d757b81868a||648f2ae0c889a406",
        "8 0 0 0 2 3 5 0 0 0 1100 1 0|8895abb8bc1919191919191919|88d5d5d5d5d5d5d5d4cdc8c7||0dc7d77e25f5b6e8",
        "8 1 1 1 2 3 5 -2 0 0 1110 1 1|979ba1a4a6a6a6a6a672727272|8b8b8f939798999a96989ea2||625e26a12b35dcab",
        "8 1 1 0 2 3 4 -1 0 0 1100 0 1|b1b7bcc0c10e0e0e0e0e0e0e0e|8aacacacacacacacacac9292||cda4a5ad3c5a9192",
        "8 2 1 1 2 3 5 -1 0 0 1100 1 1|0d0d0d0d0de5e5e5e5e5e5e5e5|0d1115181f2121222427292a||352d75ce50f8175b",
        "8 1 1 1 3 2 4 -2 0 0 1111 0 1|44443b332d2825232222222221|444444444e47444473737373||feb63e20945917f5",
        "8 1 1 1 3 2 4 -1 0 0 1111 1 1|acac988c888888888889898989|636363636363636363636363||20d38a0cb70eebc7",
        "8 1 0 0 3 2 4 0 0 0 1100 1 1|b3b5b7b9bbbcbdbebeb58f8f8f|b8bcbebfabababababababab||74043ddb20240299",
        "8 2 1 1 3 2 4 1 0 0 1101 0 1|999ea7b1b58b8b8b8b5b5b5b5b|99999999999999999da2a8ac||5586f32d29b91ea2",
        "8 0 0 0 2 4 5 -2 0 0 1110 0 1|414145414141414141494e4c515160686b6b737779|4c5d666a6b686562605f5f5f6061626362616262||9cdff66dcc519544",
        "8 1 0 0 2 4 2 -3 0 0 1100 0 1|75e4e4e4e46a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a|c1dde4e4e4e4e4e4e4e4e4e4e4e4e4e49a9a9a9a||de1af3d5cae8998f",
        "8 1 1 1 2 4 1 2 0 0 1110 1 1|7e7a7774716e6b686663615f5d5b59575654535251|8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d8d||34d2f17d582f5a00",
        "8 1 1 1 2 4 6 2 0 0 1110 1 0|84776e69675b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b|bcb2a89f978f88848484848484848484e3e3e3e3||7c40373e8165ddd5",
        "8 0 0 0 3 3 4 0 0 0 1111 1 1|5e646464635c5c5c5c5c5c5c5c5b5b5b5b|574d463d362e29232122262d35414c5a||226ff284d52879b7",
        "8 0 0 0 3 3 4 1 0 0 1110 0 1|b0cfcfcfcfcfcfcfcfcfcfcfcfcfcfcfcf|13131313131313139797979797979797||a2d0861e6b5183ff",
        "8 0 0 0 3 3 6 1 0 0 1110 1 1|616a72787d81858687878786847e787574|5950463b3024180d0d0d0d0d0d0d0d0d||9c9268b7604fb918",
        "8 0 0 0 3 3 4 2 0 0 1100 0 1|dcc0c29d74767676757472717171717171|54544a43c7c2c6c9bbbbbbbb84848484||595174d536c2b626",
        "8 0 0 0 3 3 4 -2 0 0 1110 0 1|8f8d88817a777676767676767676767676|8f8f92979fa6a9a9dddddddddddddddd||cd978d432bc5a8b0",
        "8 0 0 0 3 3 6 1 0 0 1110 1 0|616a72787d81858687878786857e757575|5950463b3025180b0d0f111313131313||1f18a7eb0cc47a89",
        "8 1 1 1 3 3 4 -1 0 0 1100 1 1|6660606060c0c0c0c0a9a9a9a9a9a9a9a9|87878989a1a1a1a1d7d7d7d7d7d7d7d7||5e08c8e62b034a4b",
        "8 0 0 0 4 2 5 -3 0 0 1100 0 1|5b878d92969a9ea0a2a4a5a6a6a6a6a6a6a6a6a6a6|5a555a5b6a6a6a6a7f7e7e7e868888888889898a||48417c0ad8f2b7cc",
        "8 0 0 0 4 2 6 -2 0 0 1100 0 1|9ca2a29f9d9d9d9d9d9d9d9a989898989883807d7b|98938e8a8a8a8a8a8a8a89898989898989898989||c86331b822a3eb47",
        "8 0 0 0 3 4 6 3 0 0 1100 0 1|63b8b8b8b8727272724141414141414141efefefefefefefef|637ec8e2e3e3e0d5c4b2a49d9b9b9a9aa6a6a7a7a7a7a7a7||a44e662c9d7d236d",
        "8 0 0 0 3 4 1 2 0 0 1110 1 1|53535353535353535352525252525252525252525252525252|171717171717171717171717171717174141414141414141||64e131d0851716f3",
        "8 0 0 0 3 4 6 -3 0 0 1111 0 1|87878786847e7875746c6c6c6c6c6c6c6c6c67636262605f5f|827460584f453a2f2f2f2f2f1f1f1f1f1c1a181715131110||71472229636682fc",
        "8 0 0 0 3 4 6 0 0 0 1100 0 0|8bf7f7f7f7f7f7f7f71f1f1f1f1f1f1f1f1f1f1f1f1f1f1f1f|95a3adbac4d2dceaf4f7f7f7f7f7f7f7b1b1b1b1f7f7f7f7||53dedaebb743db6b",
        "8 0 0 0 4 3 5 3 0 0 1101 0 1|2c5d5d5d5d656767676767676767676767e6e6e6e6e6e6e6e6|2c2c2c2c2c29292929292929292929292929292929292929||0459d43f576b45e8",
        "8 0 0 0 4 3 2 -2 0 0 1111 0 1|10d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4d4|121e2a3d4d5d676c7071706e69635c5553514f5050505050||0a9620b9916a75c8",
        "8 0 0 0 4 3 2 -2 0 0 1100 1 1|acaba9a6a29d969089898989898989898985817e7d7c7c7d7f|aeaeaeaecacacaca0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c||dcf1eeba72787db2",
        "8 1 0 0 4 3 2 -1 0 0 1101 1 1|9496989b9d9e9fa0a0a0a0a0a0a0a0a0a08080808080808080|949494949494949494949494c2c2c2c2c2c2c2c2c2c1c1c1||50ddacc6bb99566d",
        "8 2 0 0 4 3 1 1 0 0 1101 1 1|9797969595673e2e2e38383838383838384040404040404040|969693908981787060636c7a8a9396979898989898989898||5ba38a60fc7f57ac",
        "8 0 0 0 3 5 6 -3 0 0 1110 0 0|414141414141414141a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a684848484848484848484848484848484|4141414141414141414141414141414141414141415b99d2e2f0fcfdfeffffff6d6d6d6d6d6d6d6d||f97eb1806463de8a",
        "8 0 0 0 3 5 6 -3 0 0 1110 1 1|414141414141414141a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a684848484848484848484848484848484|424d58636e78828a939ca4adb4bbc1c8ced3d8dee2e6e9eceff2f5f6f8f8f9f96d6d6d6d6d6d6d6d||07461e44f0da9bfb",
        "8 0 0 0 4 4 2 -1 0 0 1100 0 1|696969696969696a6a6a6a6a6a6a6a6a6a5d5c5b5a595959585757565656565656|6969696969686868686868686868686868686868686868686868686868686868||8630a11d2f25f3bd",
        "8 0 0 0 4 4 4 3 0 0 1100 1 1|b7c6cfd9e3ecf4fafdfeffffffffffffffffffffffffffffffffffffffffffffff|ada69f9a948d867f79767472716f6e6d6c6b6a69696968686867676766666666||ff3de8a0f8987fc6",
        "8 1 1 1 4 4 6 -2 0 0 1100 0 1|998c7f73685e554d46413c39373635343434343434343434343434343434343434|3c3c3c3c3c3c3c3c151515151515151538383838383838383838383838383838||16c18e5d6ed9df02",
        "8 1 1 1 4 4 5 1 0 0 1100 1 0|a2a2a2a2a25858585875757575a8a8a8a803030303030303030303030303030303|a0a0a0a0a09f9d9b968d88875359595881818181818181818181818181818181||d23d9da9f815e28d",
        "8 2 1 1 4 4 1 2 0 0 1100 0 1|686868686868686868686868676564626161616161616161616161616161616161|6766666666666666666666666666666666666666666666666666666666666666||fb49b3177e289171",
        "8 0 0 0 4 5 2 -1 0 0 1100 0 0|5f606163676767676767676768686868681a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1c1d1e1e1e1e1e1e1f1f1f1f1f1f1f|5f5d595b5d6ba3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a3a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6||5c43e26a288be537",
        "8 0 0 0 4 5 4 -3 0 0 1111 0 1|0e75757575757575757575757575757575757575757575757575757575757575757575757575757573706e6c6a69686767|0e0e0e0e19252c2f313436393c3e40424447484a4d4f51535557585a5b5d5e6061626465666768696a6b6c6d6e6f6f70||5ae6824c6b4a6260",
        "8 0 0 0 5 5 4 2 0 0 0011 0 0|6d48484848484848484848484848484848484848484848484848484848484848484848484848484848484848484848484848484848484848484848484848484848|b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2||a34ee76a2b293132",
        "8 1 0 0 5 5 1 2 0 0 1100 1 1|fc9c9c9c9c9c9c9c9c9c9c9c9c9c9c9c9c19191919191919191919191919191919adadadadadadadadadadadadadadadadadadadadadadadadadadadadadadadad|f6f1ebe6e1dcd7d3cfcbc7c3bfbcb9b6b3b0aeaba9a7a6a4a3a1a0a09f9f9e9eadadadadadadadadadadadadadadadadadadadadadadadadadadadadadadadad||8ce31b7bfd3b72fc",
        "8 0 0 0 5 6 1 3 0 0 1000 0 0|a4a3a2a09e9e9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9c80808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080808080|2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2929292929292929292929292929292929292929292929292929292929292929a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4a4998282828282827675757575757575||11116e12cd4aed2e",
        "8 0 0 0 6 6 4 -3 0 0 1110 1 1|39393c3f4245484a4d4f51535658595b5d5f60616364656667676869696a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a6a|393b3c3d3e3f3f3f3f3f3f3f3f3f3f3f52525252525252525252525252525252525252525252525252525252525252525252525252525252525252525252525240404040404040404040404040404040c2c2c2c2c2c2c2c2c2c2c2c2c2c2c2c20606060606060606060606060606060687878787878787878787878787878787||f18fa7875de615ca",
        "8 0 0 0 2 2 2 3 0 0 1111 0 1|7932323232a8a8a8a8|73435f746753483e||0bac8fe2feb336de",
        "8 0 0 0 2 2 7 0 0 0 1111 0 0|56585a5c5eacacacac|53504b4266778085||708facdee6c75086",
        "8 1 1 0 2 2 7 0 0 0 1111 0 1|808484848487878787|e1e1e1e10b0b0b0b||34d06045f89ed8dc",
        "8 2 1 0 2 3 7 2 0 0 1111 0 1|21212121212121212120202020|6060606060606060f6f6f6f6||46ab9c9a59d5723b",
        "8 0 0 0 3 2 7 -1 0 0 1111 1 1|b4b4b2aeacabacadaebcbcbcbc|b4babfc3c7c9cacbcbcbcbcb||24fe700b45e07940",
        "8 0 0 0 3 2 7 0 0 0 1111 0 0|63605d5b5946433c3737373736|65666768696a6b6b6d707070||dd419748f5e957f9",
        "8 0 0 0 2 4 7 -3 0 0 1110 0 1|bbba9e5f50414141414145414141414141494e4c51|ae94837469615c58585c5e606263646566666c6f||be770952d0894da8",
        "8 0 0 0 2 4 7 -3 0 0 1110 0 0|8ea69d4c4c404040404043404040404040403f3f3e|86776e655f5b5856575b5e606263646566666c6f||3d7637b90a3ef8b9",
        "8 1 0 0 2 4 7 3 0 0 1110 0 1|9b9d9d9d9d75757575e4e4e4e46a6a6a6a6a6a6a6a|9b9c9c9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d||4c5d323c73fad9b4",
        "8 1 1 1 2 4 2 1 0 0 1100 1 1|08080808080808090808080808090909090a09090a|08080808080c0f11121416181a1b1c1c1c1c1c1c||d8e1f1bbb7c801d4",
        "8 0 0 0 3 3 2 3 0 0 1100 1 0|a6a6a6a6a67a7a7a7a4b4b4b4b4b4b4b4b|a48e807a6b68666556473d332d282522||ad6fa2e486ccfff7",
        "8 2 1 1 3 3 7 -2 0 0 1111 1 1|7a837f7c7b7a7a7a7a7979797979797979|75706c6864615e5b5856555352515151||5406037d985a0d08",
        "8 0 0 0 4 2 2 2 0 0 1101 1 1|2626262727272727282828282828282828323c4346|313b434b4d4d4d4d4d4d4d4d51514846494c4c4c||8754ca68397cc298",
        "8 1 0 0 4 2 2 1 0 0 1101 0 1|acacacaca9a3a09e9c9b9b9a9a9a9a9a9a8d87827f|7a7a7a7a48484848282e313233343636696b6c6c||d7895cdc723b7331",
        "8 1 1 0 3 4 7 -2 0 0 1100 0 1|3f39392c2c424646469090909090909090b3b3b3b3b3b3b3b3|333333331b1b1b1b2e3039424d4c4c525858585858585858||9ec85ad2987fc269",
        "8 0 0 0 4 3 7 3 0 0 1101 1 0|4444444444444446575757575757575757ffffffffffffffff|44444444444444443c3c3c3c3c3c3c3c1919191919191919||bd0a4b199deec9c5",
        "8 1 0 0 3 5 7 1 0 0 1110 1 1|d5cec7c1bbb5b0aca8a7a4a29f9e9c9c9c5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b5b|76767676767676767676767676767676767676767676767676767676767676760707070707070707||0b8f399c85dac009",
        "8 0 0 0 4 4 7 1 0 0 1100 0 0|6e6e6e6e6e6e6f6f6f6f6f6f6f6f6f6f6fb1b1b1b1b1b1b1b1b1b1b1b1b1b1b1b1|6e6e6e6e6f70717272787c7d7d7d7d7dd9d9d9d9d9d9d9d9d9d9d9d9d9d9d9d9||270f57bf3df89839",
        "8 0 0 0 4 4 7 -3 0 0 1111 1 1|a8a4a3a19f9d9b999694908d8a8783807d8382817f7f7e7e7d7d7d7d7d7d7d7d7d|a79786786a5d51473e36302b27232221211f1c1a18171514121110100f0f0e0e||0232e88ad702e5e5",
        "8 1 1 0 4 5 2 1 0 0 1100 0 1|83839797979fa5a8a7acafaeafc4c4c4c48080808080808080808080808080808080808080808080808080808080808080|6969696969696969696969696969696950505050505050504c28252525252323f1f1f1f1f1f1f1f18c8c8c8cf1f1f1f1||5ea2f78009514231",
        "8 0 0 0 5 5 2 1 0 0 1111 1 1|18181d23282d32373b3f43474b4f5255585e616366686a6c6d6e70717272737373747371706e6d6b6a67666563626161605f5e5e5d5c5c5b5b5a59595959595959|1a1d202325282a2c2e3032343638393b3c3e3f40414243444545464647474747484a4c4e4f515254555758595a5b5c5d5e5f6061616263636364646465656565||de2eaee293e7134d",
        "10 1 1 0 2 2 0 0 0 10 1101 1 1|02601301505a0c824d24d24d24d|0270730b50ea113131142149|14014014014013d1561cb1c51131131131131111201641610f80f80f80f80f70ff1261240ef0ef0ef0ef0ee0f5112111|902d78eda3069168",
        "10 2 1 0 2 2 0 0 0 -16 1100 1 1|29e2a92b62c52d51ac1ac1ac1ac|29528f28c28b1c61c61c61c6|3553253082fe2da2cf2c92c435533d32e32a3042f22f12df35534934234031c30a3072f635534f34b34a32a316317302|2aeee17a60d4b46d",
        "10 2 1 1 2 2 0 0 0 14 1111 1 1|2f41b61bc1bf1bd24223b217205|2f220016e13e17e1e722623b|36636536536536535835134f36536436a36a36a35b35335036d36632f2dd2dd30932432d3112bd2912822832d430631628928027125b25c2a92d82e726a25123221221327f2c02d52252071f91f91fa2702b72cf1f81fa1fc1fc1fd2722b82d0|c5bd75d1b9dae7ee",
        "10 2 1 1 2 3 0 0 0 5 1100 0 1|2ed2ed2ed2ed2ed23d23d23d23d23d23d23d23d|2e71b81a719e19819419018d17a180183183|27127127127127127127127124724724724724724724724722022022022022022022022020a20a20a20a20a20a20a20a1f41f41f41f41f41f41f41f41e71e71e71e71e71e71e71e71d81d81d81d81d81d81d81d81ce1ce1ce1ce1ce1ce1ce1ce1c31c31c31c31c31c31c31c31bb1bb1bb1bb1bb1bb1bb1bb1b21b21b21b21b21b21b21b21ac1ac1ac1ac1ac1ac1ac1ac1a51a51a51a51a51a51a51a51a01a01a01a01a01a01a01a019b19b19b19b19b19b19b19b197197197197197197197197|4c2dc876120018f5",
        "10 2 1 0 2 3 0 0 0 -8 1100 1 1|123103103103103296296296296296296296296|212212212212301307313312316315312312|2ab2aa2aa2aa37137937c38027929727529334135a34d36625a27125226b30832331a33324827023b2632ec30f2fb31f22424721823b2b82dc2cd2ef1ff22f1f62252942be2a82d41e420e1dc20526a2932822aa1c91fa1c21f224c278262292|f0acf2f7908d445a",
        "10 1 1 1 3 2 0 0 0 -8 1100 0 1|3950ba0ba0ba0ba0ba0ba0ba0ba299299299299|3963943963953322d02bc2c113a13a13a13a|39739739839839839939939a39a39b39b39b39b39c39c39c36d37037237437637837a37c37e37f38138338438638738933d33f34234534834a34d34f35135435635935b35e3603622e12e52e92ed2f12f52f92fc30030330730b30e31231531929029429929d2a12a62aa2af2b32b72bc2c02c42c82cc2d122322822d23323823d24224724c25125625b26026526a26f1cc1d01d41d81dc1e01e51e91ed1f21f61fb20020420920d16e17217617a17e18218618918d19119519919d1a11a51a9|b440ba8588c88b22",
        "10 1 1 0 3 2 0 0 0 4 1101 0 1|13e2ed27d1e419915912f129128128128128128|13e13e13e13e13e13e13e13e13e13e13e13e|37836a35f35534e34934634533633232f32d32b32932832839038237736d36636135e35d35134b34534133d33b33933939e39138537c37537036d36b36135935234d3493453443433a339638a38137a37437137036735e35735134c349347346|794419a85f1e2810",
        "10 1 1 0 3 3 0 0 0 -2 1101 0 1|0bc0590590590590b70b70b70b71b41b41b41b41b41b41b41b4|09d09d09d09d09d09d09d09d09d09d09d09d09d09d09d09d|1230f90d40b70a008f0860821ab1ee22925927e2982a72ad17814911f0fe0e40d20c70c31a51e021523f26027828528a1c319016213d12110c1010fc19f1d420322924625b26726c2001c819717015113b12f12a19a1ca1f521723124424f25322e1f41c119717716015314e1971c31e920922123223c2402502141df1b419317b16d1681941bd1e11ff21522622f2322632261f01c41a218a17c1761921ba1dd1f920f21e22722a26b22d1f61ca1a818f18117c1921b91db1f720c21b224228|dc28057a9fc448c6",
        "10 0 0 0 2 2 0 0 0 0 1111 1 1|2632742902a12a72a72a72a72a7|25e25925424f1bd1bd1bd1bd||e48d8933d8078605",
        "10 0 0 0 2 2 0 0 1 0 1111 0 1|31c31a3123052f12ef2501ef1d0|31c2c32ab2ae2ae2bc2c12c2||4ba889c61faed898",
        "10 0 0 0 2 2 0 0 2 0 1110 0 1|1bd21a23e25126326f27827b282|1aa18e17b16a1a41a41a41a4||c20859da554db767",
        "10 0 0 0 2 2 0 0 3 0 1100 1 1|1981b21f0216225215207203207|1bb1ea2102211fc1d31b819e||3a1a2a8275bf0bee",
        "10 0 0 0 2 2 0 0 4 0 1100 0 1|1fe23f27d2aa2d21c81c81c81c8|1c71a218a17a1f51f51f51f5||cff93804c66de380",
        "10 0 0 0 2 2 0 0 5 0 1110 0 1|17c1ad1e01e521d23e26226528a|16c16416015e15e15e15e15e||d8aeeb728307e567",
        "10 0 0 0 2 2 2 0 0 0 1111 0 1|14414815e1821bd1df1f122824f|14514714d15614f14a145142||1758918bb79ccd4d",
        "10 0 0 0 2 2 12 0 0 0 1100 1 1|19919d1a11a51a9352352352352|19919118d18c18c18b18b18b||093dc0bb2a5a1ae4",
        "10 0 0 0 2 2 9 0 0 0 1111 0 1|22c24926328029728e28e28e28e|23724425025b21b15a15a15a||b3c5aa69e39db53e",
        "10 0 0 0 2 2 11 0 0 0 1100 1 1|37036e2bf25523315e14d13f132|36936235b3553232a127c27c||923c285ce93d88a2",
        "10 0 0 0 2 2 10 0 0 0 1111 1 1|0ca0cc0d10d60db0de0df0df0df|0cd16b1f62662bd2fc31f32d||38d2d8b8fdca76fd",
        "10 0 0 0 2 2 1 0 0 0 1100 0 1|23b20c1e319e171171171171171|25527f29f2c133833d342347||c45a93e4524767b5",
        "10 1 1 0 2 3 8 0 0 0 1100 1 1|2e72e62a02752673e43e43e43e43e43e43e43e4|31435333c33d33d33d33d33d14b14b14b14b||c373e2688c74a6f4",
        "10 2 1 1 2 2 6 0 0 0 1100 1 1|00c3183183183181e31e31e31e3|00f1381eb226235235235235||e9684b0f8644b47e",
        "10 0 0 0 4 3 2 -2 0 0 1111 0 1|3103d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d43d4|31231a32232b32c3122f32b929427624f2251f71cd1a718a18918b18b186187186186186||3ad448f047811c00",
        "10 0 0 0 4 4 5 -2 0 0 1100 1 1|2d92d129226c26024d2141f21e71d71c71bd1b71b61ba1c41d238d38d38d38d38d38d38d38d38d38d38d38d30d30d30d30d|2d92d82d82d832332d33333533533533533533533533e34d34d34d34d34d34d34d34d34d34d34d34d34d34d350351352||14e20221b95f2b89",
        "10 0 0 0 5 3 6 1 0 0 1100 0 1|2b92c02c62cd2d22da2df2e62ec2f32f62fa2fd30130330730a30e31031431631a31c32032332632632732832832932932a11f11f11f11f11f11f11f11f|29427624f2251f71cd1a718a18918b18b18618718618618618417416a1601ae18f18f17b244244244244244244244244244244244244244244244244||a207ebc797b92e5c",
        "10 0 0 0 2 2 2 2 0 0 1111 1 1|3493472892161f11f01a4175166|31829c22a1fa1f11f11f11f1||f0ee527f2807d393",
        "10 2 1 0 2 3 7 2 0 0 1111 0 1|1f11f11f11f11f11f11f11f11f1220220220220|3013013013013013013013013f63f63f63f6||11636fceaba13659",
        "12 2 0 0 2 2 0 0 0 -13 1100 1 1|e49e42e47e49e4ae24e24e24e24|e48dbcd68d4cb6eb63b5fb5f|a35a1a9f19c5a78a5fa41a24aa7a96a81a68ac9abbaaca9d|f8d76d987ca44515",
        "12 2 0 0 2 2 0 0 0 16 1100 1 1|34bfd8fd8fd8fd821f21f21f21f|42258165569b791791791791|3dc3fc3cd40548945645743b5184d94b548f5555134f34d0|6982568d23ac7920",
        "12 2 0 0 2 3 0 0 0 6 1110 0 1|d07a0ea9dae3b2ab2bb2bb2bb2bb2bb2bb2bb2b|e90e90e90e90e90e90e90e9015d15d15d15d|eb7e8be75e5fde8dd2dc7dbcd81d76d70d6bd4dd47d45d42d33d30d2fd2ed26d25d24d23d20d1fd1fd1ed1cd1cd1cd1c|7d17571403091a68",
        "12 2 0 0 3 2 0 0 0 -7 1101 0 1|b3b7c481984b85c8768a18bc8c58c78cc8d28dc|bd2ea2d79db3dbbdc5dcddd4b41b41b41b41|4f853855f56b56b5935aa5b25095425645705705965ac5b452155056c5765765995ae5b552755456e57757759a5ae5b5|da1cad7723e8aa89",
        "12 2 0 0 2 4 0 0 0 -4 1110 1 1|751751751751751616616616616616616616616d9dd9dd9dd9dd9dd9dd9dd9d|75577777e77d77d77f77d77f7957cd80884586986d86d86d231231231231|7277277277277277277277277277277277277277277277277277277277277277277277277277277277277277277277276dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc6dc|ecf55f73666150e5",
        "12 1 0 0 3 3 0 0 0 -6 1100 1 1|a049fc6d04e644543d43442941dabeabeabeabeabeabeabeabe|5a86116086086066056086066065ff5fb5f95ef5ef5ef5ef|9759258b17ac6be5d249a362a46a069bb96291587677668dabea9fa73a3a9f69a794e904aabac7acbabba96a65a2c9e6993a19a82ab7ac9ac7ab5a8c7d187591b9b4a33a8dabfaca6b16f97587f289a93c9d3a4c5ce6286816be70a7798138be|a95c669d2ca615a8",
        "12 1 0 0 4 2 0 0 0 1 1101 0 1|3eba9ca9ca9ca9da9da9da9da9da9da9ea9ea9ea9ea9ea9ea9e64c64c64c64c|539539539539539539539539ab5ab5ab5ab5ab5ab5ab5ab5ab5ab5ab5ab5|56d57758058859059759d5a35a85ac5b05b35b55b75b85b856d57758058859059759d5a35a85ac5b05b35b55b75b85b856d57758058859059759d5a35a85ac5b05b35b55b75b85b856d57758058859059759d5a35a85ac5b05b35b55b75b85b8|0dbe2802608d0e05",
        "12 0 0 0 2 2 0 0 0 0 1111 1 1|cb7bfaac7a0d9d19d19d19d19d1|cbacbccbfcc1cc1cc1cc1cc1||3c8bd67ddfafc305",
        "12 0 0 0 2 2 0 0 1 0 1100 1 1|bd4bd7d20de6e28e29e40e56e6b|bc7bd1c28cb1cadb08a0a9b7||869ad9bdc2232e1c",
        "12 0 0 0 2 2 0 0 2 0 1110 1 1|50550550a50c50d4974223b334f|50659b5f5613613613613613||90231eb022fa8acc",
        "12 0 0 0 2 2 0 0 3 0 1100 0 1|3f83da3c13b03a3ffaffbffbffc|3db3c23b13a44b550354e592||9c18be3d66312a06",
        "12 0 0 0 2 2 0 0 4 0 1110 1 1|a06a038a57d278c77373a7086e0|a18a3ca7aad1b86bc4bdebdd||09e5d13e799d6d2f",
        "12 0 0 0 2 2 0 0 5 0 1100 0 1|8b58b68b78b88b996397d97e9b7|8418077a977771569d63b5e2||8bdf0eafb46dc92c",
        "12 0 0 0 2 2 2 0 0 0 1100 0 1|a92a4aa009d29b7e90ea5eb4ec0|9c17e57a973863764063c63c||2a0ba9ac8fcc08ed",
        "12 0 0 0 2 2 12 0 0 0 1111 0 1|7fd7c878b75d73c72070e70f71e|7fc869885882882882882882||dcab4915135f9445",
        "12 0 0 0 2 2 9 0 0 0 1110 0 1|77779a7be7c37e99d2a00a4aa92|71569d63b5e25a45745a963c||e2e0c37f64a5745c",
        "12 0 0 0 2 2 11 0 0 0 1100 1 1|91f992a4dabeae3acbaafa97a7b|8828077b777d7616fa6b2678||73c7dc4105b9209b",
        "12 1 1 1 2 2 10 0 0 0 1110 0 1|aa7aa7b04be1bd5bdcbe0be1be1|b04adeacaab892b92b92b92b||bf27298fdcdddf22",
        "12 0 0 0 2 2 1 0 0 0 1100 0 1|23b20c1e319e171171171171171|25527f29f2c133833d342347||c45a93e4524767b5",
        "12 0 0 0 2 2 8 3 0 0 1100 0 1|2622e63c557b7a778c7ec83b89a|2792912b52dc30633036a3a5||44ead98eff450cb5",
        "12 2 1 1 2 2 8 -2 0 0 1110 1 1|7b1047047047047899899899899|7f18598978acfbefbefbefbe||16ed9d7ea68976cb",
        "12 1 0 0 2 3 8 0 0 0 1111 0 1|b0a95c93e9bda189f89ce997961962961961961|b0ab0ab0ab0a84d84d84d84d84c846846846||206e615414cca6bc",
        "12 1 0 0 2 2 5 0 0 0 1111 0 1|484f7bf98f93faba49973991996|4c44c44c44c451a51a51a51a||b142413073e71986",
        "12 2 0 0 4 3 1 1 0 0 1101 1 1|97197197e986989b32ca0d2dd2dcd5cd5cd5cd5cd5cd5cd5cd5540540540540540540540540|97096c95f93d9138db8a186c7fd7f48468b391295496f97295292d91c920933947959969||ae9b6c39964fd140",
        "12 1 0 0 3 5 1 1 0 0 1110 0 1|a6ea6ea6ea6ea6ea6ea6ea6eb67d03cf5cedceaceace7ce4ce3cd4c3abb3b46ad2a95a72a65801801801801801801801801801801801801801801801801|95b9909de9ffa21a46a6ea97a89a89a89a89a87a85a81a7b9ab9ab9ab9ab9ab9ab9ab9ab9d39d09cb9c79c39c09bd9bb15b15b15b15b63762d626624||6e89806549c3659e",
        "12 2 0 0 4 4 5 -3 0 0 1110 0 1|5c35fc66d72f840b99d45d8dd83d34d34d34d34beebeebeebee96b96b96b96b8f38f38f38f38f394e99f9dfa1ea58a79a85|5894a638e32d32d32d32d32d32d32d32d32d58d58d58d58d9b89b89b89b89b89b89b89b89b89b89b89b89b89b89b89b8||ffc6713f423f64ab",
        "12 0 0 0 2 2 7 -2 0 0 1110 0 1|78977d7797887cf7d27d37d07cf|78d9079eba36a36a4ea5ca61||103b9063d3d47de9",
        "12 1 1 1 2 3 2 3 0 0 1110 1 1|1872713ee4d451f5365685c26406d177780386d|44f44f44f44f4b95675d05f25f8890a21aa5||86f901818d0090b6",
    ];
}
