//! Intra prediction for x86-64 with AVX2. The model in `intra` is built
//! here once more with AVX2 turned on, so that the compiler computes more
//! pixels at a time in its loops.
use super::super::plane::{Pixel, PlaneMut, PlaneRef};
use super::{CflParams, IntraParams};

#[target_feature(enable = "avx2")]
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
    super::predict_intra_plain(frame, x, y, have_left, have_above, have_above_rt, have_below_lft, mode, log2_w, log2_h, top, p);
}

#[target_feature(enable = "avx2")]
pub fn predict_chroma_from_luma<P: Pixel>(
    luma: PlaneRef<P>,
    chroma: &mut PlaneMut<P>,
    start_x: usize,
    start_y: usize,
    log2_w: usize,
    log2_h: usize,
    p: &CflParams,
) {
    super::predict_chroma_from_luma_plain(luma, chroma, start_x, start_y, log2_w, log2_h, p);
}
