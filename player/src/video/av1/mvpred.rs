//! The motion field and the prediction of motion vectors: 7.9 of the standard
//! (the motion field from the reference pictures), 7.10 (the stack of candidates, neighbors
//! for OBMC and samples for local warp) and 7.19 (what is saved about a finished
//! picture). Nothing here depends on the main types of the decoder: everything the
//! processes read comes in as fields.
//!
//! The order for a picture: `motion_field_estimation` when the frame header has been read
//! (if use_ref_frame_mvs is 1), `find_mv_stack` for each block with a
//! motion vector before the block is written to the grid, then
//! `has_overlappable_candidates` and `find_warp_samples` where read_motion_mode
//! asks for them, and `save_motion_field` when the blocks of the picture are parsed.
//!
//! Everything can also be done band by band, where a band is 64 luma rows: a
//! block reads the motion field only in the band where it starts, that band depends
//! only on the same band in the saved fields of the reference pictures, and that in turn
//! only on the cells of the reference picture that lie in the band.
use std::mem::take;
use std::ops::Range;

use super::consts::*;
use super::tables::{DIV_MULT, NUM_4X4_BLOCKS_HIGH, NUM_4X4_BLOCKS_WIDE};
use super::types::{BLANK, GridRef, Mi, MiView, Mv};

/// Vectors while being worked on. The standard computes without a limit, and a global vector
/// can exceed 16 bits before it is clamped.
type Mv32 = [i32; 2];

/// Two vectors in one word, list 0 lowest, the way they are stored in `Mi`: a
/// candidate is then compared and moved as one number. Without compound prediction
/// the upper half is zero.
type Pair = u64;

#[inline(always)]
fn pack(mv: Mv) -> u64 {
    u64::from(mv[0] as u16) | u64::from(mv[1] as u16) << 16
}

#[inline(always)]
fn unpack(pair: Pair) -> [Mv; 2] {
    let mv = |v: u64| [v as i16, (v >> 16) as i16];
    [mv(pair), mv(pair >> 32)]
}

/// A vector in the opposite direction.
#[inline(always)]
fn negated(mv: Mv) -> Mv {
    mv.map(i16::saturating_neg)
}

/// The vector in one list.
#[inline(always)]
fn one(pair: Pair, list: usize) -> u64 {
    pair >> (32 * list) & 0xffff_ffff
}

/// Global vectors saturate here. A valid stream does not go above 2^18, so
/// the saturation is never noticed there, and the arithmetic stays within i32.
const MV_SAT: i64 = 1 << 24;

/// There are no larger dimensions than this (MiRows and MiCols are at most 16384). Keeps
/// the arithmetic within i32 whatever the caller passes in.
const MI_LIMIT: usize = 1 << 20;

#[inline(always)]
fn n4w(size: u8) -> i32 {
    i32::from(NUM_4X4_BLOCKS_WIDE[usize::from(size).min(BLOCK_SIZES - 1)])
}

#[inline(always)]
fn n4h(size: u8) -> i32 {
    i32::from(NUM_4X4_BLOCKS_HIGH[usize::from(size).min(BLOCK_SIZES - 1)])
}

/// The position in the arrays for a reference picture LAST_FRAME..=ALTREF_FRAME.
#[inline(always)]
fn ref_index(ref_frame: i8) -> Option<usize> {
    if (LAST_FRAME..=ALTREF_FRAME).contains(&ref_frame) { Some(ref_frame as usize) } else { None }
}

#[inline(always)]
fn widen(mv: Mv) -> Mv32 {
    [i32::from(mv[0]), i32::from(mv[1])]
}

#[inline(always)]
fn narrow(mv: Mv32) -> Mv {
    [mv[0].clamp(-32768, 32767) as i16, mv[1].clamp(-32768, 32767) as i16]
}

/// Round2Signed, 4.7. `n` is at least 1.
#[inline(always)]
fn round2signed(x: i64, n: i32) -> i64 {
    // For negative numbers -((-x + half) >> n) is the same as (x + half - 1) >> n.
    (x + (1i64 << (n - 1)) + (x >> 63)) >> n
}

/// Clip3, 4.7. Unlike `clamp` it can be called with `lo > hi`.
#[inline(always)]
fn clip3(lo: i32, hi: i32, v: i32) -> i32 {
    if v < lo {
        lo
    } else if v > hi {
        hi
    } else {
        v
    }
}

/// The order hints of the picture being decoded (5.5.1 and 5.9.2).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct OrderInfo {
    pub enable_order_hint: bool,
    /// OrderHintBits: 1 to 8 when enable_order_hint is set.
    pub order_hint_bits: u32,
    /// OrderHint.
    pub order_hint: i32,
    /// OrderHints for LAST_FRAME..=ALTREF_FRAME, that is
    /// RefOrderHint[ ref_frame_idx[ i ] ]. Position 0 is not used.
    pub order_hints: [i32; 8],
}

impl OrderInfo {
    /// get_relative_dist, 5.9.3.
    #[inline]
    pub fn relative_dist(&self, a: i32, b: i32) -> i32 {
        if !self.enable_order_hint || self.order_hint_bits == 0 {
            return 0;
        }
        let diff = a.wrapping_sub(b);
        let m = 1i32 << (self.order_hint_bits.min(31) - 1);
        (diff & (m - 1)) - (diff & m)
    }

    /// RefFrameSignBias, 5.9.2: the reference picture is shown after this picture.
    #[inline]
    pub fn ref_frame_sign_bias(&self, ref_frame: i8) -> bool {
        ref_index(ref_frame).is_some_and(|r| self.relative_dist(self.order_hints[r], self.order_hint) > 0)
    }
}

// ---------------------------------------------------------------------------
// 7.19 and 7.9: the saved field and the motion field
// ---------------------------------------------------------------------------

/// A position of 8x8 luma pixels in what is saved about a finished picture (7.19):
/// MfRefFrames and MfMvs at the cell (2 * y8 + 1, 2 * x8 + 1). Only those cells
/// are read by 7.9.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SavedMv {
    pub mv: Mv,
    /// LAST_FRAME..=ALTREF_FRAME, or NONE.
    pub ref_frame: i8,
}

impl Default for SavedMv {
    fn default() -> Self {
        Self { mv: [0; 2], ref_frame: NONE }
    }
}

/// A position of 8x8 luma pixels in the motion field (7.9). The standard saves seven
/// finished vectors per position (MotionFieldMvs, one per reference picture), but all
/// seven are computed from the same source, so here the source is saved and the vector is
/// computed when it is read (`project`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct MfMv {
    /// The vector from the saved field of the reference picture.
    pub mv: Mv,
    /// The number of pictures the vector spans (refOffset), 1 to 31. Zero
    /// means that the position is empty.
    pub ref_offset: u8,
}

impl MfMv {
    /// MotionFieldMvs for a reference picture at the distance `ref_to_dst`, that
    /// is get_relative_dist( OrderHint, OrderHints[ ref ] ). `None` where
    /// the standard has -32768.
    #[inline]
    pub fn project(&self, ref_to_dst: i32) -> Option<[i32; 2]> {
        if self.ref_offset == 0 {
            return None;
        }
        Some(get_mv_projection(self.mv, ref_to_dst, i32::from(self.ref_offset)))
    }
}

/// 7.19 for the rows `rows8` (in units of 8 luma rows) of a picture that is
/// fully parsed there: `out` gets `mi_cols >> 1` positions per row, the first row
/// first. `order` is the picture's own order hints. Each position depends only on its
/// own cell, so the rows can be saved in any order.
///
/// Rows outside the picture are skipped, and if `out` is too short only the
/// rows that fit are filled.
///
/// Pictures without motion vectors (KEY_FRAME, INTRA_ONLY_FRAME) need no
/// saved field: 7.9 never reads it.
pub fn save_motion_field(
    mi: MiView<'_>,
    mi_rows: usize,
    mi_cols: usize,
    order: &OrderInfo,
    rows8: Range<usize>,
    out: &mut [SavedMv],
) {
    let w8 = mi_cols.min(MI_LIMIT) >> 1;
    let h8 = mi_rows.min(MI_LIMIT) >> 1;
    let start = rows8.start.min(h8);
    let end = rows8.end.clamp(start, h8);
    if w8 == 0 {
        return;
    }
    let past = past_refs(order);
    // Cells that the view does not have (should not happen) are saved as empty.
    let w8_mi = w8.min(mi.cols() >> 1);
    let h8_mi = h8.min(mi.rows() >> 1);
    for (row_out, y8) in out.chunks_exact_mut(w8).zip(start..end) {
        row_out.fill(SavedMv::default());
        if y8 >= h8_mi {
            continue;
        }
        save_motion_row(mi, 2 * y8 + 1, 0, &past, &mut row_out[..w8_mi]);
    }
}

/// The references that point back in time: only their vectors are saved (7.19).
pub fn past_refs(order: &OrderInfo) -> [bool; 8] {
    std::array::from_fn(|r| ref_index(r as i8).is_some_and(|r| order.relative_dist(order.order_hints[r], order.order_hint) < 0))
}

/// 7.19 for the odd row `row` of cells, two cells for each position in `out`,
/// from the column `col`. The cells in a block give the same answer, so it is computed
/// once.
pub fn save_motion_row(mi: MiView<'_>, row: usize, col: usize, past: &[bool; 8], out: &mut [SavedMv]) {
    let ids = mi.ids(row, col, 2 * out.len()).as_chunks::<2>().0;
    let mut at = 0;
    while let Some(&[_, id]) = ids.get(at) {
        let m = mi.block(id);
        let mut kept = SavedMv::default();
        // With an index: an iterator over the arrays copies them via the stack first.
        for list in 0..2 {
            let (mv, r) = (m.mv[list], m.ref_frame[list]);
            let Some(index) = ref_index(r) else { continue };
            if past[index] && i32::from(mv[0]).abs() <= REFMVS_LIMIT && i32::from(mv[1]).abs() <= REFMVS_LIMIT {
                kept = SavedMv { mv, ref_frame: r };
            }
        }
        let from = at;
        at += 1;
        // A block is contiguous on the row, so if it is the same block further
        // away it is the same in between. Only BLANK can be in several places.
        while id != BLANK && ids.get(at + 3).is_some_and(|two| two[1] == id) {
            at += 4;
        }
        while ids.get(at).is_some_and(|two| two[1] == id) {
            at += 1;
        }
        out[from..at].fill(kept);
    }
}

/// What 7.9 needs to know about a reference picture: what 7.20 saved about the picture
/// in slot ref_frame_idx[ i ].
#[derive(Clone, Copy)]
pub struct MfRef<'a> {
    /// SavedRefFrames and SavedMvs the way `save_motion_field` wrote them, with
    /// `RefMiCols >> 1` columns. The whole picture (`RefMiRows >> 1` rows) or
    /// only some of the rows, see `first_row8`. Not read if `intra` is set
    /// or the dimensions differ from those of the picture.
    pub saved: GridRef<'a, SavedMv>,
    /// The row (in units of 8 luma rows) that `saved` starts at: 0 when the whole
    /// picture is included. The view only needs the rows in the bands of eight rows that
    /// `rows8` touches, so a reference picture that is still being decoded can be
    /// read band by band. Positions the view lacks count as empty.
    pub first_row8: usize,
    /// RefMiRows and RefMiCols.
    pub mi_rows: usize,
    pub mi_cols: usize,
    /// RefFrameType is KEY_FRAME or INTRA_ONLY_FRAME.
    pub intra: bool,
    /// SavedOrderHints for LAST_FRAME..=ALTREF_FRAME: the reference picture's own
    /// OrderHints. Position 0 is not used.
    pub order_hints: [i32; 8],
}

/// What 7.9 reads about the picture being decoded and its reference pictures.
#[derive(Clone, Copy)]
pub struct MfFrame<'a> {
    pub order: OrderInfo,
    /// MiRows and MiCols.
    pub mi_rows: usize,
    pub mi_cols: usize,
    /// The reference pictures LAST_FRAME..=ALTREF_FRAME (position 0 is not used).
    /// `None` where the picture is missing: nothing is then projected from there.
    pub refs: [Option<MfRef<'a>>; 8],
}

/// 7.9 for the rows `rows8` (in units of 8 luma rows): `out` gets
/// `mi_cols >> 1` positions per row, the first row first. Rows outside the picture
/// are skipped, and if `out` is too short only the rows that fit are filled.
///
/// The projection never moves a vector out of its band of eight such rows
/// (64 luma rows, MAX_OFFSET_HEIGHT is 0), but within the band it can end up in
/// another row than it was read from. The rows in `rows8` thus depend on the
/// rows of the saved fields in the bands that `rows8` touches, and on nothing else
/// in the fields. Band by band, in any order and in different threads,
/// gives the same field as the whole picture at once, as long as everything else in `f`
/// (the order hints, the dimensions and which reference pictures exist) is the same in
/// every call.
pub fn motion_field_estimation(f: &MfFrame<'_>, rows8: Range<usize>, out: &mut [MfMv]) {
    let w8 = f.mi_cols.min(MI_LIMIT) >> 1;
    let h8 = f.mi_rows.min(MI_LIMIT) >> 1;
    let start = rows8.start.min(h8);
    if w8 == 0 {
        return;
    }
    let end = rows8.end.clamp(start, h8).min(start + out.len() / w8);
    let out = &mut out[..(end - start) * w8];
    out.fill(MfMv::default());
    if start == end {
        return;
    }
    let rows = start..end;
    let order = &f.order;
    let to_cur = |r: i8| order.relative_dist(order.order_hints[r as usize], order.order_hint);

    // 7.9.1
    let use_last = f.refs[LAST_FRAME as usize]
        .is_some_and(|last| last.order_hints[ALTREF_FRAME as usize] != order.order_hints[GOLDEN_FRAME as usize]);
    if use_last {
        project_ref(f, LAST_FRAME, -1, &rows, out);
    }
    let mut ref_stamp = MFMV_STACK_SIZE as i32 - 2;
    if to_cur(BWDREF_FRAME) > 0 && project_ref(f, BWDREF_FRAME, 1, &rows, out) {
        ref_stamp -= 1;
    }
    if to_cur(ALTREF2_FRAME) > 0 && project_ref(f, ALTREF2_FRAME, 1, &rows, out) {
        ref_stamp -= 1;
    }
    if to_cur(ALTREF_FRAME) > 0 && ref_stamp >= 0 && project_ref(f, ALTREF_FRAME, 1, &rows, out) {
        ref_stamp -= 1;
    }
    if ref_stamp >= 0 {
        project_ref(f, LAST2_FRAME, -1, &rows, out);
    }
}

/// 7.9.2. The answer depends only on the dimensions and type of the pictures, never on the rows.
fn project_ref(f: &MfFrame<'_>, src: i8, dst_sign: i32, rows: &Range<usize>, out: &mut [MfMv]) -> bool {
    let Some(r) = &f.refs[src as usize] else { return false };
    if r.mi_rows != f.mi_rows || r.mi_cols != f.mi_cols || r.intra {
        return false;
    }
    let w8 = f.mi_cols.min(MI_LIMIT) >> 1;
    let h8 = f.mi_rows.min(MI_LIMIT) >> 1;
    let order = &f.order;
    let src_hint = order.order_hints[src as usize];
    let ref_to_cur = order.relative_dist(src_hint, order.order_hint);
    if ref_to_cur.abs() > MAX_FRAME_DISTANCE {
        return true;
    }
    // refOffset for each srcRef, zero where the position must not be used.
    let mut offsets = [0u8; 8];
    let mut factors = [0i64; 8];
    let numerator = ref_to_cur * dst_sign;
    let mut any = false;
    for src_ref in LAST_FRAME..=ALTREF_FRAME {
        let ref_offset = order.relative_dist(src_hint, r.order_hints[src_ref as usize]);
        if ref_offset > 0 && ref_offset <= MAX_FRAME_DISTANCE {
            offsets[src_ref as usize] = ref_offset as u8;
            factors[src_ref as usize] = projection_factor(numerator, ref_offset);
            any = true;
        }
    }
    if !any {
        return true;
    }
    // A position is written only from its own band of eight rows. Of the rows in
    // the bands, those that the view has are read.
    let first = (rows.start & !7).max(r.first_row8);
    let last = ((rows.end + 7) & !7).min(h8).min(r.first_row8.saturating_add(r.saved.rows()));
    let w8_saved = w8.min(r.saved.cols());
    for y8 in first..last {
        let line = &r.saved.row(y8 - r.first_row8, 0, w8_saved);
        let mut x8 = 0;
        while x8 < w8_saved {
            // Consecutive cells with the same vector end up consecutively.
            let saved = line[x8];
            let run = x8;
            x8 += 1;
            while x8 < w8_saved && line[x8] == saved {
                x8 += 1;
            }
            // Zero also where nothing is saved (NONE) and for INTRA_FRAME.
            let src_ref = usize::from(saved.ref_frame as u8);
            let Some(&ref_offset) = offsets.get(src_ref).filter(|&&offset| offset != 0) else { continue };
            let proj_mv = scale_mv(saved.mv, factors[src_ref & 7]);
            // 7.9.4
            let Some(pos_y8) = project(y8 as i32, proj_mv[0], dst_sign, h8 as i32, MAX_OFFSET_HEIGHT) else { continue };
            if !rows.contains(&pos_y8) {
                continue;
            }
            let row_out = &mut out[(pos_y8 - rows.start) * w8..][..w8];
            let entry = MfMv { mv: saved.mv, ref_offset };
            let offset8 = dst_sign * offset8(proj_mv[1]);
            // How far sideways a position may be moved depends on which group of
            // eight it lies in.
            let mut from = run;
            while from < x8 {
                let base8 = from & !7;
                let to = (base8 + 8).min(x8);
                let least = (base8 as i32 - MAX_OFFSET_WIDTH).max(0);
                let most = (base8 as i32 + 8 + MAX_OFFSET_WIDTH).min(w8 as i32);
                let start = (from as i32 + offset8).max(least);
                let end = (to as i32 + offset8).min(most);
                if start < end {
                    row_out[start as usize..end as usize].fill(entry);
                }
                from = to;
            }
        }
    }
    true
}

/// 7.9.3
#[inline(always)]
fn get_mv_projection(mv: Mv, numerator: i32, denominator: i32) -> Mv32 {
    scale_mv(mv, projection_factor(numerator, denominator))
}

/// clippedNumerator * Div_Mult[ clippedDenominator ] in 7.9.3.
#[inline(always)]
fn projection_factor(numerator: i32, denominator: i32) -> i64 {
    let clipped_denominator = denominator.clamp(0, MAX_FRAME_DISTANCE) as usize;
    let clipped_numerator = numerator.clamp(-MAX_FRAME_DISTANCE, MAX_FRAME_DISTANCE);
    i64::from(clipped_numerator) * i64::from(DIV_MULT[clipped_denominator])
}

#[inline(always)]
fn scale_mv(mv: Mv, factor: i64) -> Mv32 {
    let scale = |v: i16| round2signed(i64::from(v) * factor, 14).clamp(-(1 << 14) + 1, (1 << 14) - 1) as i32;
    [scale(mv[0]), scale(mv[1])]
}

/// 7.9.4: the number of positions that one component of the vector moves.
#[inline(always)]
fn offset8(delta: i32) -> i32 {
    let shift = 3 + 1 + MI_SIZE_LOG2;
    if delta >= 0 { delta >> shift } else { -((-delta) >> shift) }
}

/// 7.9.4, the function project: the position the vector points to, or `None` if it
/// ends up too far away.
#[inline(always)]
fn project(v8: i32, delta: i32, dst_sign: i32, max8: i32, max_off8: i32) -> Option<usize> {
    let base8 = (v8 >> 3) << 3;
    let v8 = v8 + dst_sign * offset8(delta);
    if v8 < 0 || v8 >= max8 || v8 < base8 - max_off8 || v8 >= base8 + 8 + max_off8 { None } else { Some(v8 as usize) }
}

// ---------------------------------------------------------------------------
// 7.10: input and result
// ---------------------------------------------------------------------------

/// What applies to the whole picture and the tile when a block is decoded.
#[derive(Clone, Copy)]
pub struct MvFrame<'a> {
    /// The cells of the picture: MiSizes, YModes, RefFrames, Mvs and IsInters. Only
    /// already decoded blocks in the same tile are read.
    pub mi: MiView<'a>,
    /// MiRows and MiCols, always even.
    pub mi_rows: usize,
    pub mi_cols: usize,
    /// The bounds of the tile: MiRowStart, MiRowEnd, MiColStart and MiColEnd.
    pub mi_row_start: usize,
    pub mi_row_end: usize,
    pub mi_col_start: usize,
    pub mi_col_end: usize,
    /// GmType and gm_params for LAST_FRAME..=ALTREF_FRAME. Position 0 is not
    /// used.
    pub gm_type: [u8; 8],
    pub gm_params: [[i32; 6]; 8],
    pub allow_high_precision_mv: bool,
    pub force_integer_mv: bool,
    /// The order hints of the picture. RefFrameSignBias is computed from them.
    pub order: OrderInfo,
    /// The motion field from `motion_field_estimation` with `MiRows >> 1` rows
    /// and `MiCols >> 1` columns when use_ref_frame_mvs is 1, otherwise `None`.
    pub motion_field: Option<GridRef<'a, MfMv>>,
}

/// The block being decoded. It is not written to `MvFrame::mi` yet.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MvBlock {
    /// MiRow, MiCol and MiSize.
    pub mi_row: usize,
    pub mi_col: usize,
    pub mi_size: u8,
    /// RefFrame. With intrabc: INTRA_FRAME and NONE.
    pub ref_frame: [i8; 2],
    /// The cell diagonally up to the right, (MiRow - 1, MiCol + the width), is already
    /// decoded in this picture: the standard's "RefFrames[ mvRow ][ mvCol ][ 0 ]
    /// has been written for this frame". Read only if the cell lies in the tile.
    /// It is the same thing as BlockDecoded for luma at that position (5.11.3).
    pub top_right_written: bool,
}

/// The result of 7.10.2 for a block.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct MvStack {
    /// NumMvFound.
    pub num_mv_found: usize,
    /// NewMvCount when the process is finished.
    pub new_mv_count: usize,
    /// RefStackMv[ idx ][ list ], clamped and saturated to 16 bits. Without
    /// compound prediction list 1 is zero. Positions 0 and 1 are always
    /// written, also when NumMvFound is less than 2; the rest are zero from
    /// NumMvFound and up.
    pub ref_stack_mv: [[Mv; 2]; MAX_REF_MV_STACK_SIZE],
    /// WeightStack.
    pub weight_stack: [i32; MAX_REF_MV_STACK_SIZE],
    /// GlobalMvs, saturated to 16 bits.
    pub global_mvs: [Mv; 2],
    /// NewMvContext, RefMvContext and ZeroMvContext.
    pub new_mv_context: usize,
    pub ref_mv_context: usize,
    pub zero_mv_context: usize,
}

impl MvStack {
    /// DrlCtxStack[ idx ], 7.10.2.14. Computed when it is read: few blocks do that.
    #[inline]
    pub fn drl_ctx(&self, idx: usize) -> usize {
        match self.weight_stack.get(idx..idx + 2) {
            Some(&[this, next]) if idx + 1 < self.num_mv_found => {
                if this < REF_CAT_LEVEL {
                    2
                } else {
                    usize::from(next < REF_CAT_LEVEL)
                }
            }
            _ => 0,
        }
    }
}

/// The result of 7.10.4 for a block.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct WarpSamples {
    /// NumSamples.
    pub num_samples: usize,
    /// NumSamplesScanned.
    pub num_samples_scanned: usize,
    /// CandList: the first `num_samples` are valid.
    pub cand_list: [[i32; 4]; LEAST_SQUARES_SAMPLES_MAX],
}

/// The picture, the tile and the block, with bounds that never reach outside the view.
struct Ctx<'a> {
    f: &'a MvFrame<'a>,
    mi_rows: i32,
    mi_cols: i32,
    row_start: i32,
    row_end: i32,
    col_start: i32,
    col_end: i32,
    mi_row: i32,
    mi_col: i32,
    bw4: i32,
    bh4: i32,
    ref_frame: [i8; 2],
    precision: Precision,
}

/// What lower_mv_precision does in the picture.
#[derive(Clone, Copy)]
enum Precision {
    Eighth,
    Quarter,
    Whole,
}

impl<'a> Ctx<'a> {
    fn new(f: &'a MvFrame<'a>, b: &MvBlock) -> Self {
        let limit = |v: usize| v.min(MI_LIMIT) as i32;
        let mi_rows = limit(f.mi_rows.min(f.mi.rows()));
        let mi_cols = limit(f.mi_cols.min(f.mi.cols()));
        Self {
            f,
            mi_rows,
            mi_cols,
            row_start: limit(f.mi_row_start),
            row_end: limit(f.mi_row_end).min(mi_rows),
            col_start: limit(f.mi_col_start),
            col_end: limit(f.mi_col_end).min(mi_cols),
            mi_row: limit(b.mi_row),
            mi_col: limit(b.mi_col),
            bw4: n4w(b.mi_size),
            bh4: n4h(b.mi_size),
            ref_frame: b.ref_frame,
            precision: if f.allow_high_precision_mv {
                Precision::Eighth
            } else if f.force_integer_mv {
                Precision::Whole
            } else {
                Precision::Quarter
            },
        }
    }

    /// lower_mv_precision, 7.10.2.10, for both vectors.
    #[inline(always)]
    fn lower(&self, pair: Pair) -> Pair {
        const ONES: u64 = 0x0001_0001_0001_0001;
        const SIGNS: u64 = ONES << 15;
        match self.precision {
            Precision::Eighth => pair,
            Precision::Quarter => {
                // Odd numbers go one step toward zero: one is added to the negative ones,
                // without anything overflowing into the next number, and the last bit is removed.
                let up = pair >> 15 & ONES;
                (((pair & !SIGNS) + up) ^ (pair & SIGNS)) & !ONES
            }
            Precision::Whole => {
                let [a, b] = unpack(pair).map(|mv| {
                    let mut mv = widen(mv);
                    lower_mv_precision(self.f, &mut mv);
                    pack(narrow(mv))
                });
                a | b << 32
            }
        }
    }

    /// is_inside, 5.11.51.
    #[inline(always)]
    fn is_inside(&self, row: i32, col: i32) -> bool {
        col >= self.col_start && col < self.col_end && row >= self.row_start && row < self.row_end
    }

    /// The cell at a position within the picture.
    #[inline(always)]
    fn mi(&self, row: i32, col: i32) -> &'a Mi {
        self.f.mi.at(row as usize, col as usize)
    }

    /// GmType for the block's reference picture in one list.
    #[inline(always)]
    fn gm_type(&self, list: usize) -> u8 {
        ref_index(self.ref_frame[list]).map_or(IDENTITY, |r| self.f.gm_type[r])
    }
}

/// RefStackMv and what belongs to it while 7.10.2 is in progress.
#[derive(Default)]
struct Stack {
    /// RefStackMv. Without compound prediction list 1 is always zero.
    mv: [Pair; MAX_REF_MV_STACK_SIZE],
    /// WeightStack.
    weight: [i32; MAX_REF_MV_STACK_SIZE],
    /// NumMvFound.
    num: usize,
    new_mv_count: usize,
    found_match: bool,
    zero_mv_context: usize,
    /// GlobalMvs, saturated to 16 bits. A valid stream never reaches that far
    /// away in the picture, and after the clamping the answer is the same.
    global: Pair,
    /// The global vector applies instead for a cell that uses it:
    /// GmType is greater than TRANSLATION, for each list.
    warps: [bool; 2],
}

impl Stack {
    /// Adds the weight to the candidate if it is already in the stack. Otherwise
    /// it is appended, if there is room. Returns its position, which is
    /// outside the stack if it was not included.
    #[inline]
    fn add(&mut self, cand: Pair, weight: i32) -> usize {
        let n = self.num;
        if let Some(idx) = self.mv[..n].iter().position(|entry| *entry == cand) {
            self.weight[idx] += weight;
            return idx;
        }
        if n < MAX_REF_MV_STACK_SIZE {
            self.mv[n] = cand;
            self.weight[n] = weight;
            self.num = n + 1;
        }
        n
    }
}

// ---------------------------------------------------------------------------
// 7.10.2: the stack of candidates
// ---------------------------------------------------------------------------

/// 7.10.2: the candidates for the motion vectors of the block and the contexts for
/// new_mv, zero_mv, ref_mv and drl_mode. `is_compound` is as in the standard
/// (RefFrame[ 1 ] > INTRA_FRAME, and 0 with intrabc). Everything in `out` is rewritten.
pub fn find_mv_stack(f: &MvFrame<'_>, b: &MvBlock, is_compound: bool, out: &mut MvStack) {
    let c = Ctx::new(f, b);
    let mut s = Stack::default();
    s.global = pack(narrow(setup_global_mv(&c, 0)));
    s.warps[0] = c.gm_type(0) > TRANSLATION;
    if is_compound {
        s.global |= pack(narrow(setup_global_mv(&c, 1))) << 32;
        s.warps[1] = c.gm_type(1) > TRANSLATION;
    }

    scan_row(&c, &mut s, -1, is_compound);
    let mut found_above_match = take(&mut s.found_match);
    scan_col(&c, &mut s, -1, is_compound);
    let mut found_left_match = take(&mut s.found_match);
    if c.bw4.max(c.bh4) <= 16 {
        scan_point(&c, &mut s, -1, c.bw4, is_compound, b.top_right_written);
    }
    found_above_match |= s.found_match;
    let close_matches = usize::from(found_above_match) + usize::from(found_left_match);
    let num_nearest = s.num;
    let num_new = s.new_mv_count;
    for weight in &mut s.weight[..num_nearest] {
        *weight += REF_CAT_LEVEL;
    }
    s.zero_mv_context = 0;
    if let Some(field) = f.motion_field {
        temporal_scan(&c, &mut s, &Tpl::new(&c, field, is_compound), is_compound);
    }
    // The cell diagonally up to the left is always decoded if it lies in the tile.
    scan_point(&c, &mut s, -1, -1, is_compound, true);
    found_above_match |= take(&mut s.found_match);
    scan_row(&c, &mut s, -3, is_compound);
    found_above_match |= take(&mut s.found_match);
    scan_col(&c, &mut s, -3, is_compound);
    found_left_match |= take(&mut s.found_match);
    if c.bh4 > 1 {
        scan_row(&c, &mut s, -5, is_compound);
    }
    found_above_match |= take(&mut s.found_match);
    if c.bw4 > 1 {
        scan_col(&c, &mut s, -5, is_compound);
    }
    found_left_match |= take(&mut s.found_match);
    let total_matches = usize::from(found_above_match) + usize::from(found_left_match);

    sort(&mut s, 0, num_nearest);
    let num = s.num;
    sort(&mut s, num_nearest, num);
    if s.num < 2 {
        extra_search(&c, &mut s, is_compound);
    }
    context_and_clamping(&c, &mut s, is_compound, num_new, close_matches, total_matches, out);
}

/// 7.10.2.1
fn setup_global_mv(c: &Ctx<'_>, ref_list: usize) -> Mv32 {
    let f = c.f;
    let mut mv = [0i32; 2];
    if let Some(r) = ref_index(c.ref_frame[ref_list]) {
        let typ = f.gm_type[r];
        let p = &f.gm_params[r];
        if typ == TRANSLATION {
            mv[0] = p[0] >> (WARPEDMODEL_PREC_BITS - 3);
            mv[1] = p[1] >> (WARPEDMODEL_PREC_BITS - 3);
        } else if typ != IDENTITY {
            let p = p.map(i64::from);
            let x = i64::from(c.mi_col * 4 + c.bw4 * 2 - 1);
            let y = i64::from(c.mi_row * 4 + c.bh4 * 2 - 1);
            let xc = (p[2] - (1 << WARPEDMODEL_PREC_BITS)) * x + p[3] * y + p[0];
            let yc = p[4] * x + (p[5] - (1 << WARPEDMODEL_PREC_BITS)) * y + p[1];
            let (yv, xv) = if f.allow_high_precision_mv {
                (round2signed(yc, WARPEDMODEL_PREC_BITS - 3), round2signed(xc, WARPEDMODEL_PREC_BITS - 3))
            } else {
                (round2signed(yc, WARPEDMODEL_PREC_BITS - 2) * 2, round2signed(xc, WARPEDMODEL_PREC_BITS - 2) * 2)
            };
            mv[0] = yv.clamp(-MV_SAT, MV_SAT) as i32;
            mv[1] = xv.clamp(-MV_SAT, MV_SAT) as i32;
        }
    }
    lower_mv_precision(f, &mut mv);
    mv
}

/// 7.10.2.2
fn scan_row(c: &Ctx<'_>, s: &mut Stack, mut delta_row: i32, is_compound: bool) {
    let end4 = c.bw4.min(c.mi_cols - c.mi_col).min(16);
    let mut delta_col = 0;
    let far = delta_row.abs() > 1;
    if far {
        delta_row += c.mi_row & 1;
        delta_col = 1 - (c.mi_col & 1);
    }
    let least = if c.bw4 >= 16 { 4 } else { 1 + i32::from(far) };
    let (mv_row, first) = (c.mi_row + delta_row, c.mi_col + delta_col);
    if !c.is_inside(mv_row, first) {
        return;
    }
    let end4 = end4.min(c.col_end - first);
    if end4 <= 0 {
        return;
    }
    let row = c.f.mi.ids(mv_row as usize, first as usize, end4 as usize);
    let mut i = 0;
    while let Some(&id) = row.get(i) {
        let cand = c.f.mi.block(id);
        let len = c.bw4.min(n4w(cand.mi_size)).max(least);
        add_ref_mv_candidate(c, s, cand, is_compound, len * 2);
        i += len as usize;
    }
}

/// 7.10.2.3
fn scan_col(c: &Ctx<'_>, s: &mut Stack, mut delta_col: i32, is_compound: bool) {
    let end4 = c.bh4.min(c.mi_rows - c.mi_row).min(16);
    let mut delta_row = 0;
    let far = delta_col.abs() > 1;
    if far {
        delta_row = 1 - (c.mi_row & 1);
        delta_col += c.mi_col & 1;
    }
    let least = if c.bh4 >= 16 { 4 } else { 1 + i32::from(far) };
    let (first, mv_col) = (c.mi_row + delta_row, c.mi_col + delta_col);
    if !c.is_inside(first, mv_col) {
        return;
    }
    let end = (first + end4).min(c.row_end);
    let mut mv_row = first;
    while mv_row < end {
        let cand = c.mi(mv_row, mv_col);
        let len = c.bh4.min(n4h(cand.mi_size)).max(least);
        add_ref_mv_candidate(c, s, cand, is_compound, len * 2);
        mv_row += len;
    }
}

/// 7.10.2.4. `written` says whether the cell is already decoded in this picture.
fn scan_point(c: &Ctx<'_>, s: &mut Stack, delta_row: i32, delta_col: i32, is_compound: bool, written: bool) {
    let mv_row = c.mi_row + delta_row;
    let mv_col = c.mi_col + delta_col;
    if written && c.is_inside(mv_row, mv_col) {
        add_ref_mv_candidate(c, s, c.mi(mv_row, mv_col), is_compound, 4);
    }
}

/// The motion field and the distances to the reference pictures of the block.
struct Tpl<'a> {
    field: GridRef<'a, MfMv>,
    /// get_relative_dist( OrderHint, OrderHints[ RefFrame[ list ] ] ), or
    /// `None` where there is no field to read.
    ref_to_dst: [Option<i32>; 2],
}

impl<'a> Tpl<'a> {
    fn new(c: &Ctx<'_>, field: GridRef<'a, MfMv>, is_compound: bool) -> Self {
        let order = &c.f.order;
        let dist = |list: usize| {
            ref_index(c.ref_frame[list]).map(|r| order.relative_dist(order.order_hint, order.order_hints[r]))
        };
        Self { field, ref_to_dst: [dist(0), if is_compound { dist(1) } else { None }] }
    }
}

/// 7.10.2.5
fn temporal_scan(c: &Ctx<'_>, s: &mut Stack, t: &Tpl<'_>, is_compound: bool) {
    let step_w4 = if c.bw4 >= 16 { 4 } else { 2 };
    let step_h4 = if c.bh4 >= 16 { 4 } else { 2 };
    let mut last = LastTpl::default();
    // The first position decides zero_mv_context and is done separately. Most of
    // the others have the same source as the previous one.
    add_tpl_ref_mv(c, s, t, 0, 0, is_compound, &mut last);
    let mut from = step_w4;
    let end_col = (c.mi_col + c.bw4.min(16)).min(c.col_end);
    for delta_row in (0..c.bh4.min(16)).step_by(step_h4 as usize) {
        let y8 = ((c.mi_row + delta_row) >> 1) as usize;
        if (c.mi_row + delta_row) | 1 >= c.row_end || y8 >= t.field.rows() {
            break;
        }
        let line = t.field.row(y8, 0, t.field.cols());
        for delta_col in (from..end_col - c.mi_col).step_by(step_w4 as usize) {
            if line.get(((c.mi_col + delta_col) >> 1) as usize) == Some(&last.entry) {
                if let Some(weight) = s.weight[..s.num].get_mut(last.idx) {
                    *weight += 2;
                }
            } else {
                add_tpl_ref_mv(c, s, t, delta_row, delta_col, is_compound, &mut last);
            }
        }
        from = 0;
    }
    let allow_extension = c.bh4 >= n4h(BLOCK_8X8)
        && c.bh4 < n4h(BLOCK_64X64)
        && c.bw4 >= n4w(BLOCK_8X8)
        && c.bw4 < n4w(BLOCK_64X64);
    if allow_extension {
        let tpl_sample_pos = [[c.bh4, -2], [c.bh4, c.bw4], [c.bh4 - 2, c.bw4]];
        for [delta_row, delta_col] in tpl_sample_pos {
            // check_sb_border: the position lies in the same 64x64.
            let row = (c.mi_row & 15) + delta_row;
            let col = (c.mi_col & 15) + delta_col;
            if row >= 0 && row < 16 && col >= 0 && col < 16 {
                add_tpl_ref_mv(c, s, t, delta_row, delta_col, is_compound, &mut last);
            }
        }
    }
}

/// The latest position in the motion field that gave a candidate, and where in the stack
/// that is (outside if the stack was full). During the scan candidates are only
/// appended, so the position is valid until it is finished.
struct LastTpl {
    entry: MfMv,
    idx: usize,
}

impl Default for LastTpl {
    fn default() -> Self {
        // An empty position never gives a candidate.
        Self { entry: MfMv::default(), idx: usize::MAX }
    }
}

/// 7.10.2.6
#[inline]
fn add_tpl_ref_mv(c: &Ctx<'_>, s: &mut Stack, t: &Tpl<'_>, delta_row: i32, delta_col: i32, is_compound: bool, last: &mut LastTpl) {
    let mv_row = (c.mi_row + delta_row) | 1;
    let mv_col = (c.mi_col + delta_col) | 1;
    if !c.is_inside(mv_row, mv_col) {
        return;
    }
    let x8 = (mv_col >> 1) as usize;
    let y8 = (mv_row >> 1) as usize;
    let at_block = delta_row == 0 && delta_col == 0;
    if at_block {
        s.zero_mv_context = 1;
    }
    if y8 >= t.field.rows() || x8 >= t.field.cols() {
        return;
    }
    let entry = *t.field.at(y8, x8);
    // The same source gives the same candidate again. The first position, which also
    // decides zero_mv_context, has none before it.
    if entry == last.entry {
        if let Some(weight) = s.weight[..s.num].get_mut(last.idx) {
            *weight += 2;
        }
        return;
    }
    let lists = if is_compound { 2 } else { 1 };
    let mut cand = 0;
    for list in 0..lists {
        let Some(mv) = t.ref_to_dst[list].and_then(|dist| entry.project(dist)) else { return };
        cand |= pack(narrow(mv)) << (32 * list);
    }
    let cand = c.lower(cand);
    if at_block {
        let (mv, global) = (unpack(cand), unpack(s.global));
        let far = (0..lists).any(|list| {
            let apart = |i: usize| (i32::from(mv[list][i]) - i32::from(global[list][i])).abs() >= 16;
            apart(0) || apart(1)
        });
        s.zero_mv_context = usize::from(far);
    }
    *last = LastTpl { entry, idx: s.add(cand, 2) };
}

/// 7.10.2.7
#[inline]
fn add_ref_mv_candidate(c: &Ctx<'_>, s: &mut Stack, cand: &Mi, is_compound: bool, weight: i32) {
    if !cand.is_inter() {
        return;
    }
    if !is_compound {
        for cand_list in 0..2 {
            if cand.ref_frame[cand_list] == c.ref_frame[0] {
                search_stack(c, s, cand, cand_list, weight);
            }
        }
    } else if cand.ref_frame[0] == c.ref_frame[0] && cand.ref_frame[1] == c.ref_frame[1] {
        compound_search_stack(c, s, cand, weight);
    }
}

/// 7.10.2.8
#[inline]
fn search_stack(c: &Ctx<'_>, s: &mut Stack, cand: &Mi, cand_list: usize, weight: i32) {
    let cand_mode = cand.y_mode;
    // Min( Block_Width, Block_Height ) >= 8 is required for the global one to apply.
    let global = s.warps[0]
        && (cand_mode == GLOBALMV || cand_mode == GLOBAL_GLOBALMV)
        && n4w(cand.mi_size).min(n4h(cand.mi_size)) >= 2;
    let cand_mv = if global { s.global } else { c.lower(one(cand.mvs(), cand_list)) };
    s.new_mv_count += usize::from(has_newmv(cand_mode));
    s.found_match = true;
    s.add(cand_mv, weight);
}

/// 7.10.2.9
#[inline]
fn compound_search_stack(c: &Ctx<'_>, s: &mut Stack, cand: &Mi, weight: i32) {
    let mut cand_mvs = c.lower(cand.mvs());
    if cand.y_mode == GLOBAL_GLOBALMV {
        for (warps, mask) in s.warps.into_iter().zip([0xffff_ffff, 0xffff_ffff << 32]) {
            if warps {
                cand_mvs = cand_mvs & !mask | s.global & mask;
            }
        }
    }
    s.found_match = true;
    s.add(cand_mvs, weight);
    s.new_mv_count += usize::from(has_newmv(cand.y_mode));
}

/// has_newmv, 7.10.2.9
#[inline(always)]
fn has_newmv(mode: u8) -> bool {
    const NEW: u32 = 1 << NEWMV | 1 << NEW_NEWMV | 1 << NEAR_NEWMV | 1 << NEW_NEARMV | 1 << NEAREST_NEWMV | 1 << NEW_NEARESTMV;
    mode < 32 && NEW >> mode & 1 != 0
}

/// 7.10.2.10
#[inline]
fn lower_mv_precision(f: &MvFrame<'_>, cand_mv: &mut Mv32) {
    if f.allow_high_precision_mv {
        return;
    }
    for v in cand_mv {
        if f.force_integer_mv {
            let a_int = (v.abs() + 3) >> 3;
            *v = if *v > 0 { a_int << 3 } else { -(a_int << 3) };
        } else if *v & 1 != 0 {
            *v += if *v > 0 { -1 } else { 1 };
        }
    }
}

/// 7.10.2.11: bubble sort by weight, largest first. Equal weights never
/// swap places.
fn sort(s: &mut Stack, start: usize, mut end: usize) {
    while end > start {
        let mut new_end = start;
        for idx in start + 1..end {
            if s.weight[idx - 1] < s.weight[idx] {
                s.weight.swap(idx - 1, idx);
                s.mv.swap(idx - 1, idx);
                new_end = idx;
            }
        }
        end = new_end;
    }
}

/// RefIdMvs, RefDiffMvs and their counts, for 7.10.2.12 and 7.10.2.13.
#[derive(Default)]
struct ExtraMvs {
    ref_id_count: [usize; 2],
    ref_diff_count: [usize; 2],
    ref_id_mvs: [[Mv; 2]; 2],
    ref_diff_mvs: [[Mv; 2]; 2],
}

/// 7.10.2.12. Called only when NumMvFound is less than 2.
fn extra_search(c: &Ctx<'_>, s: &mut Stack, is_compound: bool) {
    let mut extra = ExtraMvs::default();
    let w4 = c.bw4.min(16).min(c.mi_cols - c.mi_col);
    let h4 = c.bh4.min(16).min(c.mi_rows - c.mi_row);
    let num4x4 = w4.min(h4);
    for pass in 0..2 {
        let mut idx = 0;
        while idx < num4x4 && s.num < 2 {
            let (mv_row, mv_col) =
                if pass == 0 { (c.mi_row - 1, c.mi_col + idx) } else { (c.mi_row + idx, c.mi_col - 1) };
            if !c.is_inside(mv_row, mv_col) {
                break;
            }
            let cand = c.mi(mv_row, mv_col);
            add_extra_mv_candidate(c, s, &mut extra, cand, is_compound);
            idx += if pass == 0 { n4w(cand.mi_size) } else { n4h(cand.mi_size) };
        }
    }
    if is_compound {
        let global = unpack(s.global);
        let mut combined_mvs = [[[0i16; 2]; 2]; 2];
        for list in 0..2 {
            let mut comp_count = 0;
            for idx in 0..extra.ref_id_count[list] {
                combined_mvs[comp_count][list] = extra.ref_id_mvs[list][idx];
                comp_count += 1;
            }
            let mut idx = 0;
            while idx < extra.ref_diff_count[list] && comp_count < 2 {
                combined_mvs[comp_count][list] = extra.ref_diff_mvs[list][idx];
                comp_count += 1;
                idx += 1;
            }
            while comp_count < 2 {
                combined_mvs[comp_count][list] = global[list];
                comp_count += 1;
            }
        }
        let combined_mvs = combined_mvs.map(|[a, b]| pack(a) | pack(b) << 32);
        if s.num == 1 {
            s.mv[1] = if combined_mvs[0] == s.mv[0] { combined_mvs[1] } else { combined_mvs[0] };
            s.weight[1] = 2;
            s.num = 2;
        } else {
            for combined in combined_mvs {
                s.mv[s.num] = combined;
                s.weight[s.num] = 2;
                s.num += 1;
            }
        }
    } else {
        // NumMvFound is not incremented for these.
        for idx in s.num..2 {
            s.mv[idx] = s.global;
        }
    }
}

/// 7.10.2.13
fn add_extra_mv_candidate(c: &Ctx<'_>, s: &mut Stack, extra: &mut ExtraMvs, cand: &Mi, is_compound: bool) {
    let order = &c.f.order;
    for cand_list in 0..2 {
        let cand_ref = cand.ref_frame[cand_list];
        if cand_ref <= INTRA_FRAME {
            continue;
        }
        let cand_bias = order.ref_frame_sign_bias(cand_ref);
        if is_compound {
            for list in 0..2 {
                let mut cand_mv = cand.mv[cand_list];
                if cand_ref == c.ref_frame[list] && extra.ref_id_count[list] < 2 {
                    extra.ref_id_mvs[list][extra.ref_id_count[list]] = cand_mv;
                    extra.ref_id_count[list] += 1;
                } else if extra.ref_diff_count[list] < 2 {
                    if cand_bias != order.ref_frame_sign_bias(c.ref_frame[list]) {
                        cand_mv = negated(cand_mv);
                    }
                    extra.ref_diff_mvs[list][extra.ref_diff_count[list]] = cand_mv;
                    extra.ref_diff_count[list] += 1;
                }
            }
        } else {
            let mut cand_mv = cand.mv[cand_list];
            if cand_bias != order.ref_frame_sign_bias(c.ref_frame[0]) {
                cand_mv = negated(cand_mv);
            }
            let cand_mv = pack(cand_mv);
            let n = s.num;
            // At most two are in the stack at this point, so the position exists.
            if n < MAX_REF_MV_STACK_SIZE && !s.mv[..n].contains(&cand_mv) {
                s.mv[n] = cand_mv;
                s.weight[n] = 2;
                s.num = n + 1;
            }
        }
    }
}

/// 7.10.2.14, and the result out to the caller.
fn context_and_clamping(
    c: &Ctx<'_>,
    s: &mut Stack,
    is_compound: bool,
    num_new: usize,
    close_matches: usize,
    total_matches: usize,
    out: &mut MvStack,
) {
    let num = s.num;

    // clamp_mv_row and clamp_mv_col, 5.11.53 and 5.11.54, with MV_BORDER and
    // the block dimensions in eighths as the margin.
    let unit = MI_SIZE as i32 * 8;
    let row_border = MV_BORDER + c.bh4 * 4 * 8;
    let col_border = MV_BORDER + c.bw4 * 4 * 8;
    let top = -(c.mi_row * unit) - row_border;
    let bottom = (c.mi_rows - c.bh4 - c.mi_row) * unit + row_border;
    let left = -(c.mi_col * unit) - col_border;
    let right = (c.mi_cols - c.bw4 - c.mi_col) * unit + col_border;
    let clamp = |mv: Mv| {
        let mv = widen(mv);
        narrow([clip3(top, bottom, mv[0]), clip3(left, right, mv[1])])
    };
    out.ref_stack_mv = s.mv.map(unpack);
    for entry in &mut out.ref_stack_mv[..num] {
        entry[0] = clamp(entry[0]);
        if is_compound {
            entry[1] = clamp(entry[1]);
        }
    }

    let (new_mv_context, ref_mv_context) = match close_matches {
        0 => (total_matches.min(1), total_matches),
        1 => (3 - num_new.min(1), 2 + total_matches),
        _ => (5 - num_new.min(1), 5),
    };

    out.num_mv_found = num;
    out.new_mv_count = s.new_mv_count;
    out.weight_stack = s.weight;
    out.global_mvs = unpack(s.global);
    out.new_mv_context = new_mv_context;
    out.ref_mv_context = ref_mv_context;
    out.zero_mv_context = s.zero_mv_context;
}

// ---------------------------------------------------------------------------
// 7.10.3 and 7.10.4
// ---------------------------------------------------------------------------

/// 7.10.3: the block has neighbors above or to the left that predict from
/// another picture. AvailU and AvailL are computed here, as in decode_block (5.11.5).
///
/// Precondition: the block is at least 8x8, as when read_motion_mode (5.11.27)
/// asks. For smaller blocks `x4 | 1` and `y4 | 1` point to cells that may
/// not be decoded yet.
pub fn has_overlappable_candidates(f: &MvFrame<'_>, b: &MvBlock) -> bool {
    let c = Ctx::new(f, b);
    if c.is_inside(c.mi_row - 1, c.mi_col) {
        let mut x4 = c.mi_col;
        while x4 < c.mi_cols.min(c.mi_col + c.bw4) {
            // MiCols is even, so x4 | 1 lies in the picture; `min` protects otherwise.
            if c.mi(c.mi_row - 1, (x4 | 1).min(c.mi_cols - 1)).ref_frame[0] > INTRA_FRAME {
                return true;
            }
            x4 += 2;
        }
    }
    if c.is_inside(c.mi_row, c.mi_col - 1) {
        let mut y4 = c.mi_row;
        while y4 < c.mi_rows.min(c.mi_row + c.bh4) {
            if c.mi((y4 | 1).min(c.mi_rows - 1), c.mi_col - 1).ref_frame[0] > INTRA_FRAME {
                return true;
            }
            y4 += 2;
        }
    }
    false
}

/// 7.10.4: the motion vectors of the neighbors as samples for local warp. `mv` is
/// the block's own vector Mv[ 0 ], which assign_mv has just given.
///
/// Precondition, as in read_motion_mode (5.11.27): the block is at least 8x8 and
/// has a single reference picture.
#[inline(always)]
pub fn find_warp_samples(f: &MvFrame<'_>, b: &MvBlock, mv: Mv) -> WarpSamples {
    let c = Ctx::new(f, b);
    let mut samples = WarpSamples::default();
    let w4 = c.bw4;
    let h4 = c.bh4;
    let mut do_top_left = true;
    let mut do_top_right = true;
    if c.is_inside(c.mi_row - 1, c.mi_col) {
        let src_w = n4w(c.mi(c.mi_row - 1, c.mi_col).mi_size);
        if w4 <= src_w {
            let col_offset = -(c.mi_col & (src_w - 1));
            if col_offset < 0 {
                do_top_left = false;
            }
            if col_offset + src_w > w4 {
                do_top_right = false;
            }
            add_sample(&c, &mut samples, mv, -1, 0, true);
        } else {
            let mut i = 0;
            while i < w4.min(c.mi_cols - c.mi_col) {
                let src_w = n4w(c.mi(c.mi_row - 1, c.mi_col + i).mi_size);
                add_sample(&c, &mut samples, mv, -1, i, true);
                i += w4.min(src_w);
            }
        }
    }
    if c.is_inside(c.mi_row, c.mi_col - 1) {
        let src_h = n4h(c.mi(c.mi_row, c.mi_col - 1).mi_size);
        if h4 <= src_h {
            let row_offset = -(c.mi_row & (src_h - 1));
            if row_offset < 0 {
                do_top_left = false;
            }
            add_sample(&c, &mut samples, mv, 0, -1, true);
        } else {
            let mut i = 0;
            while i < h4.min(c.mi_rows - c.mi_row) {
                let src_h = n4h(c.mi(c.mi_row + i, c.mi_col - 1).mi_size);
                add_sample(&c, &mut samples, mv, i, -1, true);
                i += h4.min(src_h);
            }
        }
    }
    if do_top_left {
        add_sample(&c, &mut samples, mv, -1, -1, true);
    }
    if do_top_right && w4.max(h4) <= 16 {
        add_sample(&c, &mut samples, mv, -1, w4, b.top_right_written);
    }
    if samples.num_samples == 0 && samples.num_samples_scanned > 0 {
        samples.num_samples = 1;
    }
    samples
}

/// 7.10.4.2. `written` says whether the cell is already decoded in this picture.
fn add_sample(c: &Ctx<'_>, samples: &mut WarpSamples, mv: Mv, delta_row: i32, delta_col: i32, written: bool) {
    if samples.num_samples_scanned >= LEAST_SQUARES_SAMPLES_MAX {
        return;
    }
    let mv_row = c.mi_row + delta_row;
    let mv_col = c.mi_col + delta_col;
    if !c.is_inside(mv_row, mv_col) || !written {
        return;
    }
    let cand = c.mi(mv_row, mv_col);
    if cand.ref_frame[0] != c.ref_frame[0] || cand.ref_frame[1] != NONE {
        return;
    }
    let cand_w4 = n4w(cand.mi_size);
    let cand_h4 = n4h(cand.mi_size);
    let cand_row = mv_row & !(cand_h4 - 1);
    let cand_col = mv_col & !(cand_w4 - 1);
    let mid_y = cand_row * 4 + cand_h4 * 2 - 1;
    let mid_x = cand_col * 4 + cand_w4 * 2 - 1;
    let threshold = (c.bw4.max(c.bh4) * 4).clamp(16, 112);
    let cand_mv = widen(c.mi(cand_row, cand_col).mv[0]);
    let mv_diff_row = (cand_mv[0] - i32::from(mv[0])).abs();
    let mv_diff_col = (cand_mv[1] - i32::from(mv[1])).abs();
    let valid = mv_diff_row + mv_diff_col <= threshold;
    samples.num_samples_scanned += 1;
    if !valid && samples.num_samples_scanned > 1 {
        return;
    }
    samples.cand_list[samples.num_samples] = [mid_y * 8, mid_x * 8, mid_y * 8 + cand_mv[0], mid_x * 8 + cand_mv[1]];
    if valid {
        samples.num_samples += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::super::types::MI_INTER;
    use super::*;

    /// Random numbers without outside help (xorshift).
    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            self.0
        }

        /// A number in lo..=hi.
        fn range(&mut self, lo: i32, hi: i32) -> i32 {
            (i64::from(lo) + ((self.next() >> 31) % (i64::from(hi) - i64::from(lo) + 1) as u64) as i64) as i32
        }

        fn chance(&mut self, percent: i32) -> bool {
            self.range(0, 99) < percent
        }
    }

    struct Grid {
        rows: usize,
        cols: usize,
        mi: Vec<Mi>,
    }

    impl Grid {
        fn new(rows: usize, cols: usize) -> Self {
            Self { rows, cols, mi: vec![Mi::default(); rows * cols] }
        }

        fn view(&self) -> MiView<'_> {
            MiView::from_slice(&self.mi, self.cols, self.rows, self.cols)
        }

        /// Writes a block to all its cells within the picture, like decode_block.
        fn put(&mut self, row: usize, col: usize, m: Mi) {
            for r in row..(row + n4h(m.mi_size) as usize).min(self.rows) {
                for c in col..(col + n4w(m.mi_size) as usize).min(self.cols) {
                    self.mi[r * self.cols + c] = m;
                }
            }
        }
    }

    fn inter(mi_size: u8, y_mode: u8, ref_frame: [i8; 2], mv: [Mv; 2]) -> Mi {
        Mi { mv, ref_frame, mi_size, y_mode, flags: MI_INTER, ..Mi::default() }
    }

    /// One tile across the whole picture, no global motion, eighth-pixel precision.
    fn frame(grid: &Grid) -> MvFrame<'_> {
        MvFrame {
            mi: grid.view(),
            mi_rows: grid.rows,
            mi_cols: grid.cols,
            mi_row_start: 0,
            mi_row_end: grid.rows,
            mi_col_start: 0,
            mi_col_end: grid.cols,
            gm_type: [IDENTITY; 8],
            gm_params: [[0, 0, 1 << 16, 0, 0, 1 << 16]; 8],
            allow_high_precision_mv: true,
            force_integer_mv: false,
            order: OrderInfo::default(),
            motion_field: None,
        }
    }

    fn block(mi_row: usize, mi_col: usize, mi_size: u8, ref_frame: [i8; 2]) -> MvBlock {
        MvBlock { mi_row, mi_col, mi_size, ref_frame, top_right_written: true }
    }

    fn stack(f: &MvFrame<'_>, b: &MvBlock) -> MvStack {
        let mut out = MvStack::default();
        find_mv_stack(f, b, b.ref_frame[1] > INTRA_FRAME, &mut out);
        out
    }

    const SINGLE: [i8; 2] = [LAST_FRAME, NONE];
    const COMPOUND: [i8; 2] = [LAST_FRAME, ALTREF_FRAME];

    #[test]
    fn avstand_mellan_ordningstal() {
        let order = OrderInfo { enable_order_hint: true, order_hint_bits: 4, ..OrderInfo::default() };
        assert_eq!(order.relative_dist(1, 15), 2);
        assert_eq!(order.relative_dist(15, 1), -2);
        assert_eq!(order.relative_dist(7, 0), 7);
        assert_eq!(order.relative_dist(8, 0), -8);
        assert_eq!(order.relative_dist(5, 5), 0);
        let off = OrderInfo { enable_order_hint: false, order_hint_bits: 0, ..OrderInfo::default() };
        assert_eq!(off.relative_dist(1, 15), 0);
        // The sign says whether the reference picture comes after the picture.
        let mut order = OrderInfo { enable_order_hint: true, order_hint_bits: 5, order_hint: 10, order_hints: [0; 8] };
        order.order_hints[LAST_FRAME as usize] = 9;
        order.order_hints[ALTREF_FRAME as usize] = 12;
        assert!(!order.ref_frame_sign_bias(LAST_FRAME));
        assert!(order.ref_frame_sign_bias(ALTREF_FRAME));
        assert!(!order.ref_frame_sign_bias(INTRA_FRAME));
        assert!(!order.ref_frame_sign_bias(NONE));
    }

    #[test]
    fn lagre_precision_rundar_som_texten() {
        let grid = Grid::new(2, 2);
        let mut f = frame(&grid);
        let lower = |f: &MvFrame<'_>, v: i32| {
            let mut mv = [v, -v];
            lower_mv_precision(f, &mut mv);
            mv
        };
        assert_eq!(lower(&f, 5), [5, -5]);
        f.allow_high_precision_mv = false;
        assert_eq!(lower(&f, 5), [4, -4]);
        assert_eq!(lower(&f, 4), [4, -4]);
        assert_eq!(lower(&f, 1), [0, 0]);
        f.force_integer_mv = true;
        assert_eq!(lower(&f, 4), [0, 0]);
        assert_eq!(lower(&f, 5), [8, -8]);
        assert_eq!(lower(&f, 12), [8, -8]);
        assert_eq!(lower(&f, 13), [16, -16]);
        assert_eq!(lower(&f, 0), [0, 0]);
        // Both vectors at once give the same numbers, for every value.
        for (high, whole) in [(true, false), (false, false), (false, true)] {
            (f.allow_high_precision_mv, f.force_integer_mv) = (high, whole);
            let b = MvBlock { mi_row: 0, mi_col: 0, mi_size: BLOCK_8X8, ref_frame: [LAST_FRAME, NONE], top_right_written: false };
            let c = Ctx::new(&f, &b);
            for v in i16::MIN..=i16::MAX {
                let mvs = [[v, !v], [v ^ 0x5555, v.wrapping_mul(7)]];
                let want = mvs.map(|mv| {
                    let mut mv = widen(mv);
                    lower_mv_precision(&f, &mut mv);
                    narrow(mv)
                });
                assert_eq!(unpack(c.lower(pack(mvs[0]) | pack(mvs[1]) << 32)), want, "{mvs:?}");
            }
        }
    }

    #[test]
    fn tom_omgivning_ger_globala_vektorer() {
        // First a block alone in the corner of the tile, then one among blocks
        // that have no motion vectors.
        let grid = Grid::new(16, 16);
        let mut f = frame(&grid);
        f.gm_type[LAST_FRAME as usize] = TRANSLATION;
        f.gm_params[LAST_FRAME as usize][0] = 5 << 13;
        f.gm_params[LAST_FRAME as usize][1] = -(3 << 13);
        f.gm_type[ALTREF_FRAME as usize] = TRANSLATION;
        f.gm_params[ALTREF_FRAME as usize][0] = -(7 << 13);
        f.gm_params[ALTREF_FRAME as usize][1] = 9 << 13;
        for (row, col) in [(0, 0), (8, 8)] {
            let s = stack(&f, &block(row, col, BLOCK_16X16, SINGLE));
            assert_eq!(s.num_mv_found, 0);
            assert_eq!(s.global_mvs[0], [5, -3]);
            assert_eq!(s.ref_stack_mv[0][0], [5, -3]);
            assert_eq!(s.ref_stack_mv[1][0], [5, -3]);
            assert_eq!(s.weight_stack, [0; 8]);
            assert_eq!((s.new_mv_context, s.ref_mv_context, s.zero_mv_context), (0, 0, 0));

            let s = stack(&f, &block(row, col, BLOCK_16X16, COMPOUND));
            assert_eq!(s.num_mv_found, 2);
            assert_eq!(s.global_mvs, [[5, -3], [-7, 9]]);
            assert_eq!(s.ref_stack_mv[0], [[5, -3], [-7, 9]]);
            assert_eq!(s.ref_stack_mv[1], [[5, -3], [-7, 9]]);
            assert_eq!(s.weight_stack[..3], [2, 2, 0]);
            assert_eq!([s.drl_ctx(0), s.drl_ctx(1)], [2, 0]);
            assert_eq!((s.new_mv_context, s.ref_mv_context, s.zero_mv_context), (0, 0, 0));
        }
    }

    #[test]
    fn global_vektor_ur_zoom_och_vridning() {
        let grid = Grid::new(32, 32);
        let mut f = frame(&grid);
        let r = LAST_FRAME as usize;
        f.gm_type[r] = ROTZOOM;
        f.gm_params[r] = [1 << 13, -(1 << 14), (1 << 16) + 4096, -2048, 2048, (1 << 16) + 4096];
        // The center of the block: x = 8 * 4 + 8 - 1 = 39, y = 4 * 4 + 8 - 1 = 23.
        let xc = 4096 * 39 - 2048 * 23 + (1 << 13);
        let yc = 2048 * 39 + 4096 * 23 - (1 << 14);
        let b = block(4, 8, BLOCK_16X16, SINGLE);
        let s = stack(&f, &b);
        assert_eq!(s.global_mvs[0], [((yc + 4096) >> 13) as i16, ((xc + 4096) >> 13) as i16]);
        f.allow_high_precision_mv = false;
        let s = stack(&f, &b);
        assert_eq!(s.global_mvs[0], [(((yc + 8192) >> 14) * 2) as i16, (((xc + 8192) >> 14) * 2) as i16]);
        // Negative numbers are rounded away from zero, not down.
        f.allow_high_precision_mv = true;
        f.gm_params[r] = [-(3 << 12), -(3 << 12), 1 << 16, 0, 0, 1 << 16];
        assert_eq!(stack(&f, &b).global_mvs[0], [-2, -2]);
        // Translation only: the first number is vertical, as the text says.
        f.gm_type[r] = TRANSLATION;
        f.gm_params[r] = [-(3 << 12), 5 << 13, 1 << 16, 0, 0, 1 << 16];
        assert_eq!(stack(&f, &b).global_mvs[0], [-2, 5]);
    }

    #[test]
    fn ensam_granne_hamnar_forst_med_ratt_vikt() {
        let mut grid = Grid::new(16, 16);
        grid.put(0, 4, inter(BLOCK_16X16, NEARESTMV, SINGLE, [[40, -24], [0, 0]]));
        let f = frame(&grid);
        let s = stack(&f, &block(4, 4, BLOCK_16X16, SINGLE));
        assert_eq!(s.num_mv_found, 1);
        assert_eq!(s.ref_stack_mv[0][0], [40, -24]);
        // The nearest row gives 2 * 4 and REF_CAT_LEVEL, the row three up another 2 * 4.
        assert_eq!(s.weight_stack[0], 8 + REF_CAT_LEVEL + 8);
        assert_eq!(s.ref_stack_mv[1][0], [0, 0]);
        assert_eq!((s.new_mv_context, s.ref_mv_context, s.zero_mv_context), (3, 3, 0));
        assert_eq!(s.new_mv_count, 0);
        assert_eq!(s.drl_ctx(0), 0);

        // The same neighbor with NEWMV counts as new, and another reference does not count at all.
        grid.put(0, 4, inter(BLOCK_16X16, NEWMV, SINGLE, [[40, -24], [0, 0]]));
        let f = frame(&grid);
        let s = stack(&f, &block(4, 4, BLOCK_16X16, SINGLE));
        assert_eq!((s.new_mv_context, s.ref_mv_context), (2, 3));
        assert_eq!(s.new_mv_count, 2);
        let s = stack(&f, &block(4, 4, BLOCK_16X16, [GOLDEN_FRAME, NONE]));
        assert_eq!(s.num_mv_found, 1);
        assert_eq!(s.weight_stack[0], 2);
        assert_eq!((s.new_mv_context, s.ref_mv_context), (0, 0));

        // To the left: the nearest column and the column three away.
        let mut grid = Grid::new(16, 16);
        grid.put(4, 0, inter(BLOCK_16X16, NEARMV, SINGLE, [[-7, 9], [0, 0]]));
        let f = frame(&grid);
        let s = stack(&f, &block(4, 4, BLOCK_16X16, SINGLE));
        assert_eq!(s.num_mv_found, 1);
        assert_eq!(s.ref_stack_mv[0][0], [-7, 9]);
        assert_eq!(s.weight_stack[0], 8 + REF_CAT_LEVEL + 8);
        assert_eq!((s.new_mv_context, s.ref_mv_context), (3, 3));
    }

    #[test]
    fn sammansatt_granne_maste_ha_bada_referenserna() {
        let mut grid = Grid::new(16, 16);
        grid.put(0, 4, inter(BLOCK_16X16, NEAREST_NEARESTMV, COMPOUND, [[40, -24], [-8, 16]]));
        grid.put(4, 0, inter(BLOCK_16X16, NEARESTMV, SINGLE, [[2, 2], [0, 0]]));
        let f = frame(&grid);
        let s = stack(&f, &block(4, 4, BLOCK_16X16, COMPOUND));
        assert_eq!(s.num_mv_found, 2);
        assert_eq!(s.ref_stack_mv[0], [[40, -24], [-8, 16]]);
        assert_eq!(s.weight_stack[0], 8 + REF_CAT_LEVEL + 8);
        // The extra search: list 0 gets the vectors with the same reference,
        // [40, -24] and [2, 2]. List 1 gets [-8, 16] and then the first one with
        // another reference, [40, -24]. The first pair is already in the stack.
        assert_eq!(s.ref_stack_mv[1], [[2, 2], [40, -24]]);
        assert_eq!(s.weight_stack[1], 2);
        assert_eq!([s.drl_ctx(0), s.drl_ctx(1)], [1, 0]);
        // With a single reference both lists of the neighbor count.
        let s = stack(&f, &block(4, 4, BLOCK_16X16, [ALTREF_FRAME, NONE]));
        assert_eq!(s.ref_stack_mv[0][0], [-8, 16]);
        assert_eq!(s.weight_stack[0], 8 + REF_CAT_LEVEL + 8);
    }

    #[test]
    fn sorteringen_ar_stabil() {
        let mut s = Stack::default();
        let weights = [5, 9, 9, 3, 9, 7, 7, 1];
        for (idx, weight) in weights.into_iter().enumerate() {
            s.mv[idx] = pack([idx as i16, 0]) | pack([0, idx as i16]) << 32;
            s.weight[idx] = weight;
        }
        s.num = 8;
        // Only positions 1..7 are sorted.
        sort(&mut s, 1, 7);
        assert_eq!(s.weight, [5, 9, 9, 9, 7, 7, 3, 1]);
        let order: Vec<i16> = s.mv.iter().map(|entry| unpack(*entry)[0][0]).collect();
        assert_eq!(order, [0, 1, 2, 4, 5, 6, 3, 7]);
        assert!(s.mv.iter().all(|entry| unpack(*entry)[0][0] == unpack(*entry)[1][1]));
        sort(&mut s, 0, 8);
        assert_eq!(s.weight, [9, 9, 9, 7, 7, 5, 3, 1]);
        let order: Vec<i16> = s.mv.iter().map(|entry| unpack(*entry)[0][0]).collect();
        assert_eq!(order, [1, 2, 4, 5, 6, 0, 3, 7]);
        sort(&mut s, 3, 3);
        sort(&mut s, 8, 8);
    }

    #[test]
    fn grannar_med_samma_vikt_behaller_ordningen() {
        // Four equally wide neighbors above, each with its own vector.
        let mut grid = Grid::new(16, 32);
        for i in 0..4 {
            grid.put(4, 8 + 4 * i, inter(BLOCK_16X16, NEARESTMV, SINGLE, [[10 * (i as i16 + 1), 0], [0, 0]]));
        }
        let f = frame(&grid);
        let s = stack(&f, &block(8, 8, BLOCK_64X64, SINGLE));
        assert_eq!(s.num_mv_found, 4);
        for i in 0..4 {
            assert_eq!(s.ref_stack_mv[i][0], [10 * (i as i16 + 1), 0]);
            assert_eq!(s.weight_stack[i], s.weight_stack[0]);
        }
        // A wider neighbor goes first, but the others stay in their order.
        grid.put(4, 16, inter(BLOCK_32X16, NEARESTMV, SINGLE, [[77, 0], [0, 0]]));
        let f = frame(&grid);
        let s = stack(&f, &block(8, 8, BLOCK_64X64, SINGLE));
        assert_eq!(s.num_mv_found, 3);
        assert_eq!(s.ref_stack_mv[0][0], [77, 0]);
        assert_eq!(s.ref_stack_mv[1][0], [10, 0]);
        assert_eq!(s.ref_stack_mv[2][0], [20, 0]);
        assert!(s.weight_stack[0] > s.weight_stack[1] && s.weight_stack[1] == s.weight_stack[2]);
    }

    #[test]
    fn klamningen_haller_vektorerna_inom_granserna() {
        let mut grid = Grid::new(8, 8);
        grid.put(2, 0, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[3000, -3000], [0, 0]]));
        grid.put(0, 2, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[-3000, 3000], [0, 0]]));
        let f = frame(&grid);
        let s = stack(&f, &block(2, 2, BLOCK_8X8, SINGLE));
        assert_eq!(s.num_mv_found, 2);
        // Up and to the left: -(2 * 4 * 8) - (128 + 8 * 8). Down and to the
        // right: (8 - 2 - 2) * 4 * 8 + (128 + 8 * 8).
        assert_eq!(s.ref_stack_mv[0][0], [-256, 320]);
        assert_eq!(s.ref_stack_mv[1][0], [320, -256]);
    }

    #[test]
    fn rutan_snett_upp_till_hoger_raknas_bara_om_den_ar_avkodad() {
        let mut grid = Grid::new(16, 16);
        grid.put(0, 8, inter(BLOCK_16X16, NEARESTMV, SINGLE, [[12, 4], [0, 0]]));
        let f = frame(&grid);
        let mut b = block(4, 4, BLOCK_16X16, SINGLE);
        let s = stack(&f, &b);
        assert_eq!((s.num_mv_found, s.ref_stack_mv[0][0], s.weight_stack[0]), (1, [12, 4], 4 + REF_CAT_LEVEL));
        assert_eq!((s.new_mv_context, s.ref_mv_context), (3, 3));
        b.top_right_written = false;
        let s = stack(&f, &b);
        assert_eq!(s.num_mv_found, 0);
        assert_eq!((s.new_mv_context, s.ref_mv_context), (0, 0));
        // The extra search only goes straight up and straight to the left.
        assert_eq!(s.ref_stack_mv[0][0], [0, 0]);
    }

    #[test]
    fn extra_sokningen_vander_vektorer_fran_andra_hallet() {
        let mut grid = Grid::new(16, 16);
        grid.put(0, 4, inter(BLOCK_16X16, NEARESTMV, [BWDREF_FRAME, NONE], [[40, -24], [0, 0]]));
        grid.put(4, 0, inter(BLOCK_16X16, NEARESTMV, [GOLDEN_FRAME, NONE], [[6, 2], [0, 0]]));
        let mut f = frame(&grid);
        f.order = OrderInfo { enable_order_hint: true, order_hint_bits: 5, order_hint: 10, order_hints: [0; 8] };
        f.order.order_hints[LAST_FRAME as usize] = 9;
        f.order.order_hints[GOLDEN_FRAME as usize] = 6;
        f.order.order_hints[BWDREF_FRAME as usize] = 12;
        let s = stack(&f, &block(4, 4, BLOCK_16X16, SINGLE));
        assert_eq!(s.num_mv_found, 2);
        assert_eq!(s.ref_stack_mv[0][0], [-40, 24]);
        assert_eq!(s.ref_stack_mv[1][0], [6, 2]);
        assert_eq!(s.weight_stack[..2], [2, 2]);
        assert_eq!([s.drl_ctx(0), s.drl_ctx(1)], [2, 0]);
        assert_eq!((s.new_mv_context, s.ref_mv_context), (0, 0));
    }

    #[test]
    fn intrabc_laser_grannar_i_samma_bild() {
        let mut grid = Grid::new(16, 16);
        grid.put(0, 4, inter(BLOCK_16X16, DC_PRED, [INTRA_FRAME, NONE], [[0, -128], [0, 0]]));
        let mut f = frame(&grid);
        f.allow_high_precision_mv = false;
        f.force_integer_mv = true;
        let mut out = MvStack::default();
        find_mv_stack(&f, &block(4, 4, BLOCK_16X16, [INTRA_FRAME, NONE]), false, &mut out);
        assert_eq!(out.num_mv_found, 1);
        assert_eq!(out.ref_stack_mv[0][0], [0, -128]);
        assert_eq!(out.ref_stack_mv[1][0], [0, 0]);
        assert_eq!(out.global_mvs[0], [0, 0]);
        // An ordinary intra block is not a candidate.
        let grid = Grid::new(16, 16);
        let f = frame(&grid);
        find_mv_stack(&f, &block(4, 4, BLOCK_16X16, [INTRA_FRAME, NONE]), false, &mut out);
        assert_eq!(out.num_mv_found, 0);
    }

    #[test]
    fn vektorer_utanfor_sexton_bitar_mattas() {
        let grid = Grid::new(16, 16);
        let mut f = frame(&grid);
        let r = LAST_FRAME as usize;
        f.gm_type[r] = AFFINE;
        f.gm_params[r] = [i32::MAX, i32::MIN, i32::MAX, i32::MIN, i32::MAX, i32::MIN];
        let s = stack(&f, &block(8, 8, BLOCK_16X16, SINGLE));
        assert_eq!(s.global_mvs[0], [-32768, 32767]);
    }

    /// The motion field for a picture with a single backward reference (LAST_FRAME), at the
    /// distance 1 and whose own vectors span `ref_offset` pictures.
    fn last_only<'a>(saved: &'a [SavedMv], mi_rows: usize, mi_cols: usize, ref_offset: i32) -> MfFrame<'a> {
        let mut order = OrderInfo { enable_order_hint: true, order_hint_bits: 7, order_hint: 40, order_hints: [0; 8] };
        for r in LAST_FRAME..=ALTREF_FRAME {
            order.order_hints[r as usize] = 39;
        }
        let mut order_hints = [0; 8];
        for r in LAST_FRAME..=ALTREF_FRAME {
            order_hints[r as usize] = 39 - ref_offset - (r as i32 - 1);
        }
        let last = MfRef {
            saved: GridRef::from_slice(saved, mi_cols >> 1, mi_rows >> 1, mi_cols >> 1),
            first_row8: 0,
            mi_rows,
            mi_cols,
            intra: false,
            order_hints,
        };
        let mut refs = [None; 8];
        refs[LAST_FRAME as usize] = Some(last);
        MfFrame { order, mi_rows, mi_cols, refs }
    }

    #[test]
    fn projektion_av_nollvektorer_ar_identiteten() {
        let (mi_rows, mi_cols) = (36, 44);
        let (h8, w8) = (mi_rows >> 1, mi_cols >> 1);
        // Each position gets its own reference, so that it shows where it ended up.
        let saved: Vec<SavedMv> =
            (0..h8 * w8).map(|i| SavedMv { mv: [0, 0], ref_frame: (i % 8) as i8 - 1 }).collect();
        let f = last_only(&saved, mi_rows, mi_cols, 1);
        let mut field = vec![MfMv { mv: [1, 1], ref_offset: 9 }; h8 * w8];
        motion_field_estimation(&f, 0..h8, &mut field);
        for (i, entry) in field.iter().enumerate() {
            let r = (i % 8) as i32 - 1;
            if r >= 1 {
                assert_eq!(*entry, MfMv { mv: [0, 0], ref_offset: r as u8 });
                assert_eq!(entry.project(-3), Some([0, 0]));
            } else {
                assert_eq!(*entry, MfMv::default());
                assert_eq!(entry.project(-3), None);
            }
        }
    }

    #[test]
    fn projektionen_flyttar_langs_vektorn_men_inte_ur_bandet() {
        let (mi_rows, mi_cols) = (48, 64);
        let (h8, w8) = (mi_rows >> 1, mi_cols >> 1);
        let project_one = |y8: usize, x8: usize, mv: Mv| {
            let mut saved = vec![SavedMv::default(); h8 * w8];
            saved[y8 * w8 + x8] = SavedMv { mv, ref_frame: LAST_FRAME };
            let f = last_only(&saved, mi_rows, mi_cols, 1);
            let mut field = vec![MfMv::default(); h8 * w8];
            motion_field_estimation(&f, 0..h8, &mut field);
            let hits: Vec<(usize, usize)> =
                (0..h8 * w8).filter(|&i| field[i].ref_offset != 0).map(|i| (i / w8, i % w8)).collect();
            hits
        };
        // 64 eighths is one position. The picture is one picture after the reference,
        // so what moved along the vector has gone equally far in the other direction.
        assert_eq!(project_one(3, 12, [0, 512]), [(3, 4)]);
        assert_eq!(project_one(3, 12, [0, -512]), [(3, 20)]);
        assert_eq!(project_one(3, 12, [128, 0]), [(1, 12)]);
        assert_eq!(project_one(3, 12, [-128, 63]), [(5, 12)]);
        // Vertically everything stays in the band of eight rows.
        assert_eq!(project_one(9, 12, [128, 0]), []);
        assert_eq!(project_one(7, 12, [-64, 0]), []);
        assert_eq!(project_one(9, 12, [64, 0]), [(8, 12)]);
        // Horizontally it may go eight positions past its band, no further.
        assert_eq!(project_one(3, 8, [0, 512]), [(3, 0)]);
        assert_eq!(project_one(3, 8, [0, 576]), []);
        assert_eq!(project_one(3, 15, [0, -1024]), []);
        assert_eq!(project_one(3, 15, [0, -512]), [(3, 23)]);
        assert_eq!(project_one(3, 28, [0, -512]), []);
    }

    #[test]
    fn projicerad_vektor_skalas_med_avstanden() {
        assert_eq!(get_mv_projection([64, -64], 1, 2), [32, -32]);
        assert_eq!(get_mv_projection([3, -3], 1, 3), [1, -1]);
        assert_eq!(get_mv_projection([100, -100], -2, 1), [-200, 200]);
        assert_eq!(get_mv_projection([4095, -4095], 31, 1), [16383, -16383]);
        assert_eq!(get_mv_projection([4095, -4095], 99, 1), [16383, -16383]);
        assert_eq!(get_mv_projection([32767, -32768], -31, 1), [-16383, 16383]);
        assert_eq!(get_mv_projection([7, 9], 3, 0), [0, 0]);
        let entry = MfMv { mv: [64, -64], ref_offset: 2 };
        assert_eq!(entry.project(-1), Some([-32, 32]));
        assert_eq!(MfMv::default().project(1), None);
    }

    /// Random saved fields for all reference pictures that 7.9 can read.
    fn random_mf<'a>(rng: &mut Rng, mi_rows: usize, mi_cols: usize, saved: &'a [Vec<SavedMv>; 8]) -> MfFrame<'a> {
        let mut order = OrderInfo { enable_order_hint: true, order_hint_bits: 7, order_hint: 64, order_hints: [0; 8] };
        for r in LAST_FRAME..=ALTREF_FRAME {
            let future = r >= BWDREF_FRAME && rng.chance(80);
            order.order_hints[r as usize] = if future { 64 + rng.range(1, 6) } else { 64 - rng.range(1, 6) };
        }
        let mut refs = [None; 8];
        for r in LAST_FRAME..=ALTREF_FRAME {
            let mut order_hints = [0; 8];
            for hint in &mut order_hints[1..] {
                *hint = order.order_hints[r as usize] - rng.range(-2, 12);
            }
            refs[r as usize] = Some(MfRef {
                saved: GridRef::from_slice(&saved[r as usize], mi_cols >> 1, mi_rows >> 1, mi_cols >> 1),
                first_row8: 0,
                mi_rows,
                mi_cols,
                intra: rng.chance(10),
                order_hints,
            });
        }
        if rng.chance(10) {
            refs[rng.range(1, 7) as usize] = None;
        }
        MfFrame { order, mi_rows, mi_cols, refs }
    }

    fn random_saved(rng: &mut Rng, len: usize) -> Vec<SavedMv> {
        (0..len)
            .map(|_| SavedMv {
                mv: [rng.range(-700, 700) as i16, rng.range(-1500, 1500) as i16],
                ref_frame: rng.range(-1, 7) as i8,
            })
            .collect()
    }

    #[test]
    fn rorelsefaltet_band_for_band_ar_som_hela_bilden() {
        let mut rng = Rng(0x9E37_79B9_7F4A_7C15);
        for _ in 0..60 {
            let mi_rows = 2 * rng.range(1, 40) as usize;
            let mi_cols = 2 * rng.range(1, 40) as usize;
            let (h8, w8) = (mi_rows >> 1, mi_cols >> 1);
            let saved: [Vec<SavedMv>; 8] = std::array::from_fn(|_| random_saved(&mut rng, h8 * w8));
            let f = random_mf(&mut rng, mi_rows, mi_cols, &saved);
            let mut whole = vec![MfMv::default(); h8 * w8];
            motion_field_estimation(&f, 0..h8, &mut whole);

            // Band by band, from the bottom up.
            let mut bands = vec![MfMv { mv: [3, 3], ref_offset: 3 }; h8 * w8];
            for (band, out) in bands.chunks_mut(8 * w8).enumerate().rev() {
                motion_field_estimation(&f, band * 8..(band * 8 + 8).min(h8), out);
            }
            assert_eq!(whole, bands);

            // Arbitrary ranges also give the same rows.
            let start = rng.range(0, h8 as i32 - 1) as usize;
            let end = rng.range(start as i32, h8 as i32 + 3) as usize;
            let mut part = vec![MfMv::default(); (end.min(h8) - start) * w8];
            motion_field_estimation(&f, start..end, &mut part);
            assert_eq!(part, whole[start * w8..end.min(h8) * w8]);

            // The same when each reference only shows the band's own rows, as
            // when the reference picture is still being decoded.
            let mut own = vec![MfMv { mv: [5, 5], ref_offset: 5 }; h8 * w8];
            for (band, out) in own.chunks_mut(8 * w8).enumerate() {
                let rows = band * 8..(band * 8 + 8).min(h8);
                let mut shown = f;
                for (r, slot) in shown.refs.iter_mut().enumerate() {
                    if let Some(reference) = slot {
                        let part = &saved[r][rows.start * w8..rows.end * w8];
                        reference.saved = GridRef::from_slice(part, w8, rows.len(), w8);
                        reference.first_row8 = rows.start;
                    }
                }
                motion_field_estimation(&shown, rows, out);
            }
            assert_eq!(whole, own);

            // Rows that the view lacks count as empty.
            let a = rng.range(0, h8 as i32) as usize;
            let b = rng.range(a as i32, h8 as i32) as usize;
            let cut: [Vec<SavedMv>; 8] = std::array::from_fn(|r| {
                let mut rows = saved[r].clone();
                rows[..a * w8].fill(SavedMv::default());
                rows[b * w8..].fill(SavedMv::default());
                rows
            });
            let (mut emptied, mut shown) = (f, f);
            for r in 0..8 {
                if let Some(reference) = &mut emptied.refs[r] {
                    reference.saved = GridRef::from_slice(&cut[r], w8, h8, w8);
                }
                if let Some(reference) = &mut shown.refs[r] {
                    reference.saved = GridRef::from_slice(&saved[r][a * w8..b * w8], w8, b - a, w8);
                    reference.first_row8 = a;
                }
            }
            let mut expected = vec![MfMv::default(); h8 * w8];
            motion_field_estimation(&emptied, 0..h8, &mut expected);
            let mut got = vec![MfMv::default(); h8 * w8];
            motion_field_estimation(&shown, 0..h8, &mut got);
            assert_eq!(expected, got);
        }
    }

    #[test]
    fn rorelsefaltet_foljer_ordningen_mellan_referenserna() {
        let (mi_rows, mi_cols) = (16, 16);
        let (h8, w8) = (8, 8);
        let saved: [Vec<SavedMv>; 8] =
            std::array::from_fn(|r| vec![SavedMv { mv: [r as i16, 0], ref_frame: LAST_FRAME }; h8 * w8]);
        let reference = |r: usize, mi_rows: usize, intra: bool| MfRef {
            saved: GridRef::from_slice(&saved[r], w8, h8, w8),
            first_row8: 0,
            mi_rows,
            mi_cols,
            intra,
            // The vectors span two pictures, in the direction 7.9 requires.
            order_hints: [0, if r >= BWDREF_FRAME as usize { 20 } else { 6 }, 0, 0, 0, 0, 0, 99],
        };
        let mut order = OrderInfo { enable_order_hint: true, order_hint_bits: 7, order_hint: 10, order_hints: [0; 8] };
        order.order_hints = [0, 8, 8, 8, 8, 22, 22, 22];
        let run = |refs: [Option<MfRef<'_>>; 8], order: OrderInfo| {
            let mut field = vec![MfMv::default(); h8 * w8];
            motion_field_estimation(&MfFrame { order, mi_rows, mi_cols, refs }, 0..h8, &mut field);
            assert!(field.iter().all(|entry| *entry == field[0]));
            field[0].mv[0]
        };
        let all = |intra: [bool; 8]| -> [Option<MfRef<'_>>; 8] {
            std::array::from_fn(|r| if r == 0 { None } else { Some(reference(r, mi_rows, intra[r])) })
        };
        // LAST, BWDREF and ALTREF2 are enough: the last one to write is ALTREF2.
        assert_eq!(run(all([false; 8]), order), ALTREF2_FRAME as i16);
        // Without ALTREF2, ALTREF is included, and then it is full.
        let mut intra = [false; 8];
        intra[ALTREF2_FRAME as usize] = true;
        assert_eq!(run(all(intra), order), ALTREF_FRAME as i16);
        // With only one forward there is room for LAST2 at the end.
        intra[ALTREF_FRAME as usize] = true;
        assert_eq!(run(all(intra), order), LAST2_FRAME as i16);
        // A reference with other dimensions does not count, and takes no place.
        let mut refs = all([false; 8]);
        refs[BWDREF_FRAME as usize] = Some(reference(BWDREF_FRAME as usize, mi_rows + 2, false));
        assert_eq!(run(refs, order), ALTREF_FRAME as i16);
        // LAST is skipped when its ALTREF is the GOLDEN of the picture.
        let mut only_last = order;
        only_last.order_hints = [0, 8, 8, 8, 99, 8, 8, 8];
        let mut refs = all([true; 8]);
        refs[LAST_FRAME as usize] = Some(reference(LAST_FRAME as usize, mi_rows, false));
        assert_eq!(run(refs, only_last), 0);
        only_last.order_hints[GOLDEN_FRAME as usize] = 98;
        assert_eq!(run(refs, only_last), LAST_FRAME as i16);
    }

    #[test]
    fn sparar_bara_vektorer_bakat_och_inom_gransen() {
        let mut grid = Grid::new(8, 12);
        let past = LAST_FRAME;
        let past2 = GOLDEN_FRAME;
        let future = ALTREF_FRAME;
        grid.put(0, 0, inter(BLOCK_8X8, NEARESTMV, [past, NONE], [[100, -200], [9, 9]]));
        grid.put(0, 2, inter(BLOCK_8X8, NEARESTMV, [future, NONE], [[100, -200], [9, 9]]));
        grid.put(0, 4, inter(BLOCK_8X8, NEAREST_NEARESTMV, [past, future], [[1, 2], [3, 4]]));
        grid.put(0, 6, inter(BLOCK_8X8, NEAREST_NEARESTMV, [past, past2], [[1, 2], [3, 4]]));
        grid.put(0, 8, inter(BLOCK_8X8, NEARESTMV, [past, NONE], [[4096, 0], [0, 0]]));
        grid.put(0, 10, inter(BLOCK_8X8, NEAREST_NEARESTMV, [past, past2], [[4095, -4095], [0, -4096]]));
        // Mixed block: only the cell at the bottom right is saved.
        grid.put(2, 0, inter(BLOCK_4X4, NEARESTMV, [past, NONE], [[1, 1], [0, 0]]));
        grid.put(3, 1, inter(BLOCK_4X4, NEARESTMV, [past2, NONE], [[5, 6], [0, 0]]));
        // Intra prediction on top: list 1 is INTRA_FRAME.
        grid.put(2, 2, inter(BLOCK_8X8, NEARESTMV, [past, INTRA_FRAME], [[7, 8], [1, 1]]));
        let mut order = OrderInfo { enable_order_hint: true, order_hint_bits: 6, order_hint: 20, order_hints: [0; 8] };
        order.order_hints[past as usize] = 19;
        order.order_hints[past2 as usize] = 12;
        order.order_hints[future as usize] = 24;
        let mut out = vec![SavedMv { mv: [1, 1], ref_frame: 3 }; 4 * 6];
        save_motion_field(grid.view(), 8, 12, &order, 0..4, &mut out);
        let none = SavedMv::default();
        assert_eq!(out[0], SavedMv { mv: [100, -200], ref_frame: past });
        assert_eq!(out[1], none);
        assert_eq!(out[2], SavedMv { mv: [1, 2], ref_frame: past });
        assert_eq!(out[3], SavedMv { mv: [3, 4], ref_frame: past2 });
        assert_eq!(out[4], none);
        assert_eq!(out[5], SavedMv { mv: [4095, -4095], ref_frame: past });
        assert_eq!(out[6], SavedMv { mv: [5, 6], ref_frame: past2 });
        assert_eq!(out[7], SavedMv { mv: [7, 8], ref_frame: past });
        assert!(out[8..].iter().all(|saved| *saved == none));
        // One row at a time gives the same thing.
        let mut row = vec![SavedMv::default(); 6];
        save_motion_field(grid.view(), 8, 12, &order, 1..2, &mut row);
        assert_eq!(row, out[6..12]);
        // Without order hints nothing is saved.
        order.enable_order_hint = false;
        save_motion_field(grid.view(), 8, 12, &order, 0..4, &mut out);
        assert!(out.iter().all(|saved| *saved == none));
    }

    #[test]
    fn rorelsefaltet_ger_en_kandidat_med_vikt_tva() {
        let grid = Grid::new(16, 16);
        let mut field = vec![MfMv::default(); 8 * 8];
        field[2 * 8 + 2] = MfMv { mv: [64, -64], ref_offset: 2 };
        let field = field;
        let mut f = frame(&grid);
        f.order = OrderInfo { enable_order_hint: true, order_hint_bits: 5, order_hint: 10, order_hints: [0; 8] };
        f.order.order_hints[LAST_FRAME as usize] = 9;
        f.order.order_hints[ALTREF_FRAME as usize] = 12;
        f.motion_field = Some(GridRef::from_slice(&field, 8, 8, 8));
        // The block lies at the position: the distance 1 of 2 gives half the vector.
        let s = stack(&f, &block(4, 4, BLOCK_8X8, SINGLE));
        assert_eq!((s.num_mv_found, s.ref_stack_mv[0][0], s.weight_stack[0]), (1, [32, -32], 2));
        assert_eq!(s.zero_mv_context, 1);
        assert_eq!(s.drl_ctx(0), 0);
        // Forward it is reversed, and a pair requires both.
        let s = stack(&f, &block(4, 4, BLOCK_8X8, COMPOUND));
        assert_eq!(s.ref_stack_mv[0], [[32, -32], [-64, 64]]);
        assert_eq!(s.weight_stack[0], 2);
        // Close to the global vector: the context is 0.
        let mut near = vec![MfMv::default(); 8 * 8];
        near[2 * 8 + 2] = MfMv { mv: [30, -30], ref_offset: 2 };
        f.motion_field = Some(GridRef::from_slice(&near, 8, 8, 8));
        let s = stack(&f, &block(4, 4, BLOCK_8X8, SINGLE));
        assert_eq!((s.ref_stack_mv[0][0], s.zero_mv_context), ([15, -15], 0));
        // Empty position under the block: the context is 1 and nothing is added. But
        // the position below to the right in the same 64x64 is found from the neighboring block.
        let s = stack(&f, &block(2, 2, BLOCK_8X8, SINGLE));
        assert_eq!((s.num_mv_found, s.zero_mv_context), (1, 1));
        assert_eq!(s.ref_stack_mv[0][0], [15, -15]);
        // Without a motion field: nothing at all.
        f.motion_field = None;
        let s = stack(&f, &block(4, 4, BLOCK_8X8, SINGLE));
        assert_eq!((s.num_mv_found, s.zero_mv_context), (0, 0));
    }

    #[test]
    fn grannar_for_obmc() {
        let mut grid = Grid::new(16, 16);
        let f = frame(&grid);
        assert!(!has_overlappable_candidates(&f, &block(4, 4, BLOCK_16X16, SINGLE)));
        // Only odd columns above and odd rows to the left are read.
        grid.put(3, 4, inter(BLOCK_4X4, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        let f = frame(&grid);
        assert!(!has_overlappable_candidates(&f, &block(4, 4, BLOCK_16X16, SINGLE)));
        grid.put(3, 7, inter(BLOCK_4X4, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        let f = frame(&grid);
        assert!(has_overlappable_candidates(&f, &block(4, 4, BLOCK_16X16, SINGLE)));
        let mut grid = Grid::new(16, 16);
        grid.put(7, 3, inter(BLOCK_4X4, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        let mut f = frame(&grid);
        assert!(has_overlappable_candidates(&f, &block(4, 4, BLOCK_16X16, SINGLE)));
        // The same neighbor does not count if it lies in another tile.
        f.mi_col_start = 4;
        assert!(!has_overlappable_candidates(&f, &block(4, 4, BLOCK_16X16, SINGLE)));
    }

    #[test]
    fn prov_for_lokal_warp() {
        let mut grid = Grid::new(16, 16);
        grid.put(2, 0, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[8, 8], [0, 0]]));
        let f = frame(&grid);
        let b = block(2, 2, BLOCK_8X8, SINGLE);
        // The center of the neighbor is (11, 3) in luma pixels.
        let left = [88, 24, 96, 32];
        let w = find_warp_samples(&f, &b, [8, 8]);
        assert_eq!((w.num_samples, w.num_samples_scanned, w.cand_list[0]), (1, 1, left));
        // A vector that differs too much (more than 16 eighths for 8x8) still counts, if
        // no other qualifies.
        let w = find_warp_samples(&f, &b, [8, 25]);
        assert_eq!((w.num_samples, w.num_samples_scanned, w.cand_list[0]), (1, 1, left));

        // The order: above, to the left, diagonally left, diagonally right.
        grid.put(0, 2, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        grid.put(0, 0, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[-8, -8], [0, 0]]));
        grid.put(0, 4, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[4, 4], [0, 0]]));
        let f = frame(&grid);
        let above = [24, 88, 24, 88];
        let top_left = [24, 24, 16, 16];
        let top_right = [24, 152, 28, 156];
        let w = find_warp_samples(&f, &b, [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (4, 4));
        assert_eq!(w.cand_list[..4], [above, left, top_left, top_right]);
        let w = find_warp_samples(&f, &MvBlock { top_right_written: false, ..b }, [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (3, 3));
        // A vector that differs too much and is not first is skipped but counted.
        let w = find_warp_samples(&f, &b, [8, 8]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (3, 4));
        assert_eq!(w.cand_list[..3], [above, left, top_right]);
        // If the first one differs too much, the next that qualifies overwrites it.
        let w = find_warp_samples(&f, &b, [8, 20]);
        assert_eq!((w.num_samples, w.num_samples_scanned, w.cand_list[0]), (1, 4, left));
        // If none qualifies it is the first one searched.
        let w = find_warp_samples(&f, &b, [30, 30]);
        assert_eq!((w.num_samples, w.num_samples_scanned, w.cand_list[0]), (1, 4, above));
        // Other references and pairs do not count.
        let w = find_warp_samples(&f, &block(2, 2, BLOCK_8X8, [GOLDEN_FRAME, NONE]), [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (0, 0));
        grid.put(2, 0, inter(BLOCK_8X8, NEAREST_NEARESTMV, COMPOUND, [[8, 8], [0, 0]]));
        let f = frame(&grid);
        let w = find_warp_samples(&f, &b, [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (3, 3));
        // A wider block above that starts further to the left also covers
        // the corner: neither diagonally left nor right is then searched.
        let mut grid = Grid::new(16, 16);
        grid.put(0, 0, inter(BLOCK_32X8, NEARESTMV, SINGLE, [[2, 2], [0, 0]]));
        grid.put(0, 8, inter(BLOCK_32X8, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        let f = frame(&grid);
        let w = find_warp_samples(&f, &b, [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (1, 1));
        // The center is counted from the top left corner of the block: (3, 15).
        assert_eq!(w.cand_list[0], [3 * 8, 15 * 8, 3 * 8 + 2, 15 * 8 + 2]);
        // If it starts in the same column, the corner to the left is searched but not the one
        // to the right.
        let mut grid = Grid::new(16, 16);
        grid.put(0, 2, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        grid.put(0, 4, inter(BLOCK_16X8, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        let f = frame(&grid);
        let w = find_warp_samples(&f, &block(2, 4, BLOCK_8X8, SINGLE), [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (2, 2));
        assert_eq!(w.cand_list[..2], [[24, 184, 24, 184], [24, 88, 24, 88]]);
        // A block wider than its neighbors goes through them all, once each.
        let mut grid = Grid::new(16, 16);
        for i in 0..4 {
            grid.put(3, 4 + i, inter(BLOCK_4X4, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
            grid.put(4 + 2 * i, 2, inter(BLOCK_8X8, NEARESTMV, SINGLE, [[0, 0], [0, 0]]));
        }
        let f = frame(&grid);
        let w = find_warp_samples(&f, &block(4, 4, BLOCK_16X16, SINGLE), [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (6, 6));
        // At most eight are searched.
        let w = find_warp_samples(&f, &block(4, 4, BLOCK_16X32, SINGLE), [0, 0]);
        assert_eq!((w.num_samples, w.num_samples_scanned), (8, 8));
    }

    /// The size with these dimensions in 4x4 units.
    fn size_of(w4: usize, h4: usize) -> u8 {
        (0..BLOCK_SIZES as u8).find(|&size| n4w(size) as usize == w4 && n4h(size) as usize == h4).unwrap()
    }

    /// A block with random content, the same in all its cells.
    fn put_random(rng: &mut Rng, grid: &mut Grid, row: usize, col: usize, w4: usize, h4: usize) {
        let mut cell = Grid::new(1, 1);
        fill_random(rng, &mut cell, 0..1, 0..1, false);
        let mut m = cell.mi[0];
        m.mi_size = size_of(w4, h4);
        if m.is_inter() && m.ref_frame[1] > INTRA_FRAME && w4.min(h4) < 2 {
            m.ref_frame[1] = NONE;
        }
        grid.put(row, col, m);
    }

    /// Divides a square with a side of `size4` cells into blocks the way a stream can,
    /// and fills them.
    fn fill_blocks(rng: &mut Rng, grid: &mut Grid, row: usize, col: usize, size4: usize) {
        if row >= grid.rows || col >= grid.cols {
            return;
        }
        let half = size4 / 2;
        let quarter = size4 / 4;
        let choice = match size4 {
            1 => 0,
            2 | 32 => rng.range(0, 3),
            _ => rng.range(0, 5),
        };
        match choice {
            0 => put_random(rng, grid, row, col, size4, size4),
            1 => {
                put_random(rng, grid, row, col, size4, half);
                put_random(rng, grid, row + half, col, size4, half);
            }
            2 => {
                put_random(rng, grid, row, col, half, size4);
                put_random(rng, grid, row, col + half, half, size4);
            }
            3 => {
                for (r, c) in [(0, 0), (0, half), (half, 0), (half, half)] {
                    fill_blocks(rng, grid, row + r, col + c, half);
                }
            }
            4 => {
                for i in 0..4 {
                    put_random(rng, grid, row + i * quarter, col, size4, quarter);
                }
            }
            _ => {
                for i in 0..4 {
                    put_random(rng, grid, row, col + i * quarter, quarter, size4);
                }
            }
        }
    }

    /// Fills the cells of an area with random blocks of all kinds.
    fn fill_random(rng: &mut Rng, grid: &mut Grid, rows: Range<usize>, cols: Range<usize>, garbage: bool) {
        for row in rows {
            for col in cols.clone() {
                let mut m = Mi::default();
                m.mi_size = rng.range(0, BLOCK_SIZES as i32 - 1) as u8;
                if rng.chance(75) {
                    m.flags = MI_INTER;
                    let lowest = if rng.chance(5) { 0 } else { 1 };
                    m.ref_frame[0] = rng.range(lowest, 7) as i8;
                    m.ref_frame[1] = if rng.chance(40) { rng.range(0, 7) as i8 } else { NONE };
                    m.y_mode = rng.range(NEARESTMV as i32, NEW_NEWMV as i32) as u8;
                    for mv in &mut m.mv {
                        *mv = if rng.chance(50) {
                            [rng.range(-3, 3) as i16 * 8, rng.range(-3, 3) as i16 * 8]
                        } else {
                            [rng.range(-5000, 5000) as i16, rng.range(-5000, 5000) as i16]
                        };
                    }
                } else {
                    m.y_mode = rng.range(0, 12) as u8;
                }
                if garbage && rng.chance(10) {
                    m.mi_size = rng.range(0, 255) as u8;
                    m.y_mode = rng.range(0, 255) as u8;
                    m.flags = rng.range(0, 255) as u8;
                    m.ref_frame = [rng.range(-128, 127) as i8, rng.range(-128, 127) as i8];
                    m.mv = [[i16::MIN, i16::MAX], [rng.range(-32768, 32767) as i16, i16::MIN]];
                }
                grid.mi[row * grid.cols + col] = m;
            }
        }
    }

    fn random_frame<'a>(rng: &mut Rng, grid: &'a Grid, field: &'a [MfMv]) -> MvFrame<'a> {
        let mut f = frame(grid);
        for r in 1..8 {
            f.gm_type[r] = rng.range(0, 3) as u8;
            f.gm_params[r] = [
                rng.range(-(1 << 16), 1 << 16),
                rng.range(-(1 << 16), 1 << 16),
                (1 << 16) + rng.range(-300, 300),
                rng.range(-300, 300),
                rng.range(-300, 300),
                (1 << 16) + rng.range(-300, 300),
            ];
            f.order.order_hints[r] = rng.range(0, 31);
        }
        f.order.enable_order_hint = rng.chance(90);
        f.order.order_hint_bits = 5;
        f.order.order_hint = rng.range(0, 31);
        f.force_integer_mv = rng.chance(20);
        f.allow_high_precision_mv = !f.force_integer_mv && rng.chance(50);
        if rng.chance(70) {
            f.motion_field = Some(GridRef::from_slice(field, grid.cols >> 1, grid.rows >> 1, grid.cols >> 1));
        }
        f
    }

    fn random_field(rng: &mut Rng, len: usize) -> Vec<MfMv> {
        (0..len)
            .map(|_| MfMv {
                mv: [rng.range(-4095, 4095) as i16, rng.range(-4095, 4095) as i16],
                ref_offset: if rng.chance(60) { rng.range(1, 31) as u8 } else { 0 },
            })
            .collect()
    }

    /// What must always hold for the result of 7.10.2.
    fn check_stack(f: &MvFrame<'_>, b: &MvBlock, is_compound: bool, s: &MvStack) {
        assert!(s.num_mv_found <= MAX_REF_MV_STACK_SIZE);
        assert!(!is_compound || s.num_mv_found >= 2);
        assert!(s.new_mv_context < NEW_MV_CONTEXTS);
        assert!(s.ref_mv_context < REF_MV_CONTEXTS);
        assert!(s.zero_mv_context < ZERO_MV_CONTEXTS);
        assert!((0..MAX_REF_MV_STACK_SIZE).all(|idx| s.drl_ctx(idx) < DRL_MODE_CONTEXTS));
        let (bw4, bh4) = (n4w(b.mi_size), n4h(b.mi_size));
        let top = -(b.mi_row as i32 * 32) - (MV_BORDER + bh4 * 32);
        let bottom = (f.mi_rows as i32 - bh4 - b.mi_row as i32) * 32 + (MV_BORDER + bh4 * 32);
        let left = -(b.mi_col as i32 * 32) - (MV_BORDER + bw4 * 32);
        let right = (f.mi_cols as i32 - bw4 - b.mi_col as i32) * 32 + (MV_BORDER + bw4 * 32);
        for idx in 0..s.num_mv_found {
            assert!(s.weight_stack[idx] > 0);
            for list in 0..if is_compound { 2 } else { 1 } {
                let mv = s.ref_stack_mv[idx][list];
                assert!((top..=bottom).contains(&i32::from(mv[0])), "{mv:?} lodrätt utanför {top}..={bottom}");
                assert!((left..=right).contains(&i32::from(mv[1])), "{mv:?} vågrätt utanför {left}..={right}");
            }
            // The nearest neighbors (with REF_CAT_LEVEL in the weight) come first,
            // both parts are sorted, and what the extra search
            // appends has the smallest weight there is.
            assert!(idx == 0 || s.weight_stack[idx - 1] >= s.weight_stack[idx]);
        }
        for idx in s.num_mv_found.max(2)..MAX_REF_MV_STACK_SIZE {
            assert_eq!(s.ref_stack_mv[idx], [[0, 0], [0, 0]]);
        }
        if !is_compound {
            assert!(s.ref_stack_mv.iter().all(|entry| entry[1] == [0, 0]));
        }
    }

    #[test]
    fn slumpade_rutnat_ger_aldrig_panik() {
        let mut rng = Rng(0x1234_5678_9ABC_DEF1);
        for round in 0..400 {
            let rows = 2 * rng.range(1, 24) as usize;
            let cols = 2 * rng.range(1, 24) as usize;
            let mut grid = Grid::new(rows, cols);
            fill_random(&mut rng, &mut grid, 0..rows, 0..cols, round % 2 == 1);
            let field = random_field(&mut rng, (rows >> 1) * (cols >> 1));
            let mut f = random_frame(&mut rng, &grid, &field);
            // A tile somewhere in the picture.
            f.mi_row_start = rng.range(0, rows as i32 - 1) as usize;
            f.mi_row_end = rng.range(f.mi_row_start as i32 + 1, rows as i32) as usize;
            f.mi_col_start = rng.range(0, cols as i32 - 1) as usize;
            f.mi_col_end = rng.range(f.mi_col_start as i32 + 1, cols as i32) as usize;
            let mut out = MvStack::default();
            for mi_size in 0..BLOCK_SIZES as u8 {
                for _ in 0..12 {
                    let b = MvBlock {
                        mi_row: rng.range(f.mi_row_start as i32, f.mi_row_end as i32 - 1) as usize,
                        mi_col: rng.range(f.mi_col_start as i32, f.mi_col_end as i32 - 1) as usize,
                        mi_size,
                        ref_frame: [rng.range(1, 7) as i8, if rng.chance(50) { rng.range(1, 7) as i8 } else { NONE }],
                        top_right_written: rng.chance(50),
                    };
                    let is_compound = b.ref_frame[1] > INTRA_FRAME;
                    find_mv_stack(&f, &b, is_compound, &mut out);
                    check_stack(&f, &b, is_compound, &out);
                    has_overlappable_candidates(&f, &b);
                    let w = find_warp_samples(&f, &b, [rng.range(-64, 64) as i16, rng.range(-64, 64) as i16]);
                    assert!(w.num_samples <= w.num_samples_scanned.max(1));
                    assert!(w.num_samples_scanned <= LEAST_SQUARES_SAMPLES_MAX);
                    assert_eq!(w.num_samples == 0, w.num_samples_scanned == 0);
                }
            }
        }
    }

    #[test]
    fn block_i_horn_och_langs_kanter_laser_aldrig_utanfor() {
        // The tile is the whole picture and the view is exactly that large: if anything reads
        // outside the tile the view panics. All sizes at all positions, including
        // blocks that stick out to the right and downward.
        let mut rng = Rng(0x5EED_CAFE_F00D_0001);
        let mut count = 0;
        for (rows, cols) in [(2, 2), (2, 34), (18, 2), (16, 16), (34, 50), (64, 32)] {
            let mut grid = Grid::new(rows, cols);
            fill_random(&mut rng, &mut grid, 0..rows, 0..cols, false);
            let field = random_field(&mut rng, (rows >> 1) * (cols >> 1));
            let mut f = random_frame(&mut rng, &grid, &field);
            f.motion_field = Some(GridRef::from_slice(&field, cols >> 1, rows >> 1, cols >> 1));
            let mut out = MvStack::default();
            for mi_size in 0..BLOCK_SIZES as u8 {
                for mi_row in (0..rows).step_by(n4h(mi_size) as usize) {
                    for mi_col in (0..cols).step_by(n4w(mi_size) as usize) {
                        for ref_frame in [SINGLE, COMPOUND, [INTRA_FRAME, NONE]] {
                            for top_right_written in [false, true] {
                                let b = MvBlock { mi_row, mi_col, mi_size, ref_frame, top_right_written };
                                let is_compound = ref_frame[1] > INTRA_FRAME;
                                find_mv_stack(&f, &b, is_compound, &mut out);
                                check_stack(&f, &b, is_compound, &out);
                                has_overlappable_candidates(&f, &b);
                                find_warp_samples(&f, &b, [8, -8]);
                                count += 1;
                            }
                        }
                    }
                }
            }
        }
        assert!(count > 20_000);
    }

    #[test]
    fn orimliga_indata_ger_aldrig_panik() {
        let mut rng = Rng(0x0BAD_5EED_0BAD_5EED);
        for _ in 0..300 {
            let rows = rng.range(0, 20) as usize;
            let cols = rng.range(0, 20) as usize;
            let mut grid = Grid::new(rows, cols);
            fill_random(&mut rng, &mut grid, 0..rows, 0..cols, true);
            let field = random_field(&mut rng, (rows >> 1) * (cols >> 1));
            let mut f = random_frame(&mut rng, &grid, &field);
            // Dimensions and bounds that do not match the view or each other.
            let wild = |rng: &mut Rng| {
                if rng.chance(20) { usize::MAX - rng.range(0, 3) as usize } else { rng.range(0, 40) as usize }
            };
            f.mi_rows = wild(&mut rng);
            f.mi_cols = wild(&mut rng);
            f.mi_row_start = wild(&mut rng);
            f.mi_row_end = wild(&mut rng);
            f.mi_col_start = wild(&mut rng);
            f.mi_col_end = wild(&mut rng);
            f.order.order_hint_bits = rng.range(0, 40) as u32;
            f.order.order_hint = rng.range(i32::MIN, i32::MAX);
            for r in 0..8 {
                f.gm_type[r] = rng.range(0, 255) as u8;
                for p in &mut f.gm_params[r] {
                    *p = if rng.chance(50) { rng.range(i32::MIN, i32::MAX) } else { rng.range(-70000, 70000) };
                }
                f.order.order_hints[r] = rng.range(i32::MIN, i32::MAX);
            }
            if rng.chance(50) && !field.is_empty() {
                // A motion field with the wrong dimensions.
                let h = rng.range(0, (rows >> 1) as i32) as usize;
                let w = rng.range(0, (cols >> 1) as i32) as usize;
                f.motion_field = Some(GridRef::from_slice(&field, cols >> 1, h, w));
            }
            let mut out = MvStack::default();
            for _ in 0..200 {
                let b = MvBlock {
                    mi_row: wild(&mut rng),
                    mi_col: wild(&mut rng),
                    mi_size: rng.range(0, 255) as u8,
                    ref_frame: [rng.range(-128, 127) as i8, rng.range(-128, 127) as i8],
                    top_right_written: rng.chance(50),
                };
                find_mv_stack(&f, &b, rng.chance(50), &mut out);
                assert!(out.num_mv_found <= MAX_REF_MV_STACK_SIZE);
                has_overlappable_candidates(&f, &b);
                let w = find_warp_samples(&f, &b, [rng.range(-32768, 32767) as i16, rng.range(-32768, 32767) as i16]);
                assert!(w.num_samples <= LEAST_SQUARES_SAMPLES_MAX);
            }
            // The same for 7.19 and 7.9, with output that is too short.
            let rows8 = rng.range(0, 30) as usize..if rng.chance(10) { usize::MAX } else { rng.range(0, 30) as usize };
            let mut saved = vec![SavedMv::default(); rng.range(0, 400) as usize];
            save_motion_field(grid.view(), f.mi_rows, f.mi_cols, &f.order, rows8.clone(), &mut saved);
            let wrong: Vec<SavedMv> = random_saved(&mut rng, 400)
                .into_iter()
                .map(|saved| SavedMv { ref_frame: rng.range(-128, 127) as i8, mv: [saved.mv[0], i16::MIN] })
                .collect();
            let mut refs = [None; 8];
            for r in &mut refs {
                if rng.chance(90) {
                    let h = rng.range(0, 20) as usize;
                    let w = rng.range(0, 20) as usize;
                    *r = Some(MfRef {
                        saved: GridRef::from_slice(&wrong, w, h, w),
                        first_row8: if rng.chance(70) { 0 } else { wild(&mut rng) },
                        mi_rows: if rng.chance(70) { f.mi_rows } else { wild(&mut rng) },
                        mi_cols: if rng.chance(70) { f.mi_cols } else { wild(&mut rng) },
                        intra: rng.chance(10),
                        order_hints: std::array::from_fn(|_| rng.range(i32::MIN, i32::MAX)),
                    });
                }
            }
            let mf = MfFrame { order: f.order, mi_rows: f.mi_rows, mi_cols: f.mi_cols, refs };
            let mut out = vec![MfMv::default(); rng.range(0, 400) as usize];
            motion_field_estimation(&mf, rows8, &mut out);
        }
    }

    #[test]
    fn blocket_laser_bara_sitt_eget_band_av_rorelsefaltet() {
        // The field may be computed band by band (64 luma rows) while the picture
        // is decoded: a block reads only the band where it starts.
        let mut rng = Rng(0x0BAD_5EED_1234_4321);
        let mut depends = 0;
        for _ in 0..100 {
            let rows = 2 * rng.range(1, 40) as usize;
            let cols = 2 * rng.range(1, 40) as usize;
            let (h8, w8) = (rows >> 1, cols >> 1);
            let mut grid = Grid::new(rows, cols);
            fill_random(&mut rng, &mut grid, 0..rows, 0..cols, false);
            let field = random_field(&mut rng, h8 * w8);
            let other = random_field(&mut rng, h8 * w8);
            let mut f = random_frame(&mut rng, &grid, &field);
            f.motion_field = Some(GridRef::from_slice(&field, w8, h8, w8));
            let mut outs = [MvStack::default(), MvStack::default(), MvStack::default()];
            for mi_size in 0..BLOCK_SIZES as u8 {
                let (bw4, bh4) = (n4w(mi_size) as usize, n4h(mi_size) as usize);
                for _ in 0..6 {
                    // Blocks are always aligned to their own size.
                    let b = MvBlock {
                        mi_row: rng.range(0, rows as i32 - 1) as usize / bh4 * bh4,
                        mi_col: rng.range(0, cols as i32 - 1) as usize / bw4 * bw4,
                        mi_size,
                        ref_frame: [rng.range(1, 7) as i8, if rng.chance(50) { rng.range(1, 7) as i8 } else { NONE }],
                        top_right_written: rng.chance(50),
                    };
                    let is_compound = b.ref_frame[1] > INTRA_FRAME;
                    find_mv_stack(&f, &b, is_compound, &mut outs[0]);
                    // The same field in the block's band, another one outside.
                    let band = b.mi_row >> 4;
                    let mixed: Vec<MfMv> =
                        (0..h8 * w8).map(|i| if (i / w8) >> 3 == band { field[i] } else { other[i] }).collect();
                    let mut g = f;
                    g.motion_field = Some(GridRef::from_slice(&mixed, w8, h8, w8));
                    find_mv_stack(&g, &b, is_compound, &mut outs[1]);
                    assert_eq!(outs[0], outs[1], "{b:?}");
                    g.motion_field = Some(GridRef::from_slice(&other, w8, h8, w8));
                    find_mv_stack(&g, &b, is_compound, &mut outs[2]);
                    depends += usize::from(outs[0] != outs[2]);
                }
            }
        }
        // The field matters for most blocks, so the test says something.
        assert!(depends > 1000, "{depends}");
    }

    #[test]
    fn inget_utanfor_tilen_paverkar_resultatet() {
        // The tile is cells 16..48 in both directions in a picture of 64 by 64. What
        // lies outside is filled in two different ways; the answers must be equal.
        let (rows, cols) = (64usize, 64usize);
        let tile = 16usize..48;
        let mut rng = Rng(0xFEED_FACE_CAFE_BEEF);
        let mut grids = [Grid::new(rows, cols), Grid::new(rows, cols)];
        let mut fields = [random_field(&mut rng, 32 * 32), random_field(&mut rng, 32 * 32)];
        fill_random(&mut rng, &mut grids[0], 0..rows, 0..cols, false);
        fill_random(&mut rng, &mut grids[1], 0..rows, 0..cols, false);
        // Within the tile there are real blocks, so that the corner of a block never
        // ends up outside it.
        for (row, col) in [(16, 16), (16, 32), (32, 16), (32, 32)] {
            fill_blocks(&mut rng, &mut grids[0], row, col, 16);
        }
        for row in tile.clone() {
            for col in tile.clone() {
                grids[1].mi[row * cols + col] = grids[0].mi[row * cols + col];
                if row & 1 == 1 && col & 1 == 1 {
                    fields[1][(row >> 1) * 32 + (col >> 1)] = fields[0][(row >> 1) * 32 + (col >> 1)];
                }
            }
        }
        let template = {
            let mut f = random_frame(&mut rng, &grids[0], &fields[0]);
            f.motion_field = None;
            f
        };
        let frames: Vec<MvFrame<'_>> = (0..2)
            .map(|i| MvFrame {
                mi: grids[i].view(),
                mi_row_start: tile.start,
                mi_row_end: tile.end,
                mi_col_start: tile.start,
                mi_col_end: tile.end,
                motion_field: Some(GridRef::from_slice(&fields[i], 32, 32, 32)),
                ..template
            })
            .collect();
        let mut outs = [MvStack::default(), MvStack::default()];
        let mut count = 0;
        for mi_size in 0..BLOCK_SIZES as u8 {
            let (bw4, bh4) = (n4w(mi_size) as usize, n4h(mi_size) as usize);
            for mi_row in tile.clone().step_by(bh4) {
                for mi_col in tile.clone().step_by(bw4) {
                    let b = MvBlock {
                        mi_row,
                        mi_col,
                        mi_size,
                        ref_frame: [rng.range(1, 7) as i8, if rng.chance(50) { rng.range(1, 7) as i8 } else { NONE }],
                        top_right_written: rng.chance(70),
                    };
                    let is_compound = b.ref_frame[1] > INTRA_FRAME;
                    for i in 0..2 {
                        find_mv_stack(&frames[i], &b, is_compound, &mut outs[i]);
                    }
                    assert_eq!(outs[0], outs[1], "{b:?}");
                    assert_eq!(
                        has_overlappable_candidates(&frames[0], &b),
                        has_overlappable_candidates(&frames[1], &b)
                    );
                    let mv = [rng.range(-64, 64) as i16, rng.range(-64, 64) as i16];
                    assert_eq!(find_warp_samples(&frames[0], &b, mv), find_warp_samples(&frames[1], &b, mv));
                    count += 1;
                }
            }
        }
        assert!(count > 3000);
    }
}
