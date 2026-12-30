//! Prediction between pictures, 7.11.3 of the standard: the block is fetched from one
//! or two reference pictures (or from the current picture with intrabc), filtered
//! to the right position and blended. Everything the standard reads from global
//! variables comes in through `InterFrame` and `InterBlock`.
use super::consts::*;
use super::cpu::{self, Level};
use super::mask::{difference_weight_mask, intra_variant_mask_row, wedge_mask};
use super::plane::{Pixel, PlaneMut, PlaneRef, copy_short, same_mut};
use super::tables::*;
use super::types::{Mi, MiView, Mv};
use super::warp::{Shear, WARP_ROWS_BELOW, setup_shear, warp_block, warp_estimation, warp_target};

#[cfg(target_arch = "x86_64")]
#[path = "inter_x86.rs"]
mod x86;
/// `x86` for processors without AVX2, see build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/inter_sse.rs"));
}

#[cfg(target_arch = "aarch64")]
#[path = "inter_neon.rs"]
mod neon;

#[path = "motion.rs"]
mod motion;

pub(super) use way::Way;

mod way {
    use super::{Level, cpu};

    /// The path through the kernels for a call. It can only be obtained from `cpu`, so
    /// whoever holds one with `Level::Avx2` knows that the processor has AVX2, and
    /// the same with the others.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct Way(Level);

    impl Way {
        /// The plain code. For tests.
        #[cfg(test)]
        pub const PLAIN: Way = Way(Level::Plain);

        /// The path that applies now, see `cpu::level`.
        #[inline]
        pub fn now() -> Way {
            Way(cpu::level())
        }

        /// All paths that the processor supports, whatever is chosen. For tests.
        #[cfg(test)]
        pub fn all() -> impl Iterator<Item = Way> {
            cpu::all().map(Way)
        }

        #[inline(always)]
        pub fn level(self) -> Level {
            self.0
        }
    }
}

/// The largest block: a whole superblock.
const MAX_SIZE: usize = MAX_SB_SIZE;
/// Rows in the intermediate result. intermediateHeight in 7.11.3.4 is at most 262,
/// when the reference is twice as high as the picture.
const INTER_ROWS: usize = 2 * MAX_SIZE + 8;
/// xScale and yScale when the reference is the same size as the picture.
const NO_SCALE: i32 = 1 << REF_SCALE_SHIFT;
/// The step between two pixels when the reference is the same size as the picture.
const UNIT_STEP: i32 = 1 << SCALE_SUBPEL_BITS;
/// The largest step that the requirements in 7.11.3.3 allow.
const MAX_STEP: i32 = 2 * UNIT_STEP;
/// How many bits of the position are below the filter's sixteen steps.
const PHASE_SHIFT: i32 = SCALE_SUBPEL_BITS - SUBPEL_BITS;
/// What is subtracted from preds[] when two references are to be blended. Then the numbers fit
/// in 16 bits for all bit depths (the test `forutsagelsen_ryms_i_16_bitar`), and
/// what blends them puts it back in its rounding. The number is the middle
/// of what is possible: in 7.11.3.4 a pixel is multiplied by 128 twice and shifted
/// 10 steps (8 or 10 bits) or 12 (12 bits), so in 10 and 12 bits
/// preds[] goes, without overshoot, from 0 to just under 1024 * 16 = 16384.
const PRED_BIAS: i32 = 8192;
/// The side of the source block when the filters read the most: three pixels before the block and
/// four after, or eight more than the block when the kernels read whole registers.
const EDGE_SIDE: usize = MAX_SIZE + 8;

/// A reference picture: FrameStore[ ref_frame_idx[ i ] ] with its dimensions.
#[derive(Clone, Copy)]
pub struct InterRef<'a, P: Pixel> {
    /// The planes as they were saved, after all filters. They must hold
    /// `upscaled_width` times `frame_height` luma pixels (the chroma planes
    /// subsampled and rounded up). Planes that the picture lacks may be empty.
    /// The pixels must be within the picture's bit depth, as they are in a decoded picture,
    /// and the memory must not be the same as that of the picture being decoded.
    pub planes: [PlaneRef<'a, P>; 3],
    /// RefUpscaledWidth.
    pub upscaled_width: usize,
    /// RefFrameHeight.
    pub frame_height: usize,
}

/// What applies to the whole picture. Built once per picture or per thread.
#[derive(Clone)]
pub struct InterFrame<'a, P: Pixel> {
    /// The references, ready to read from: `Sources::new`.
    pub sources: Sources<'a, P>,
    /// The picture's 4x4 cells: RefFrames, Mvs, InterpFilters and MiSizes are read
    /// here, for the block itself and for the neighbors.
    pub mi: MiView<'a>,
    /// FrameWidth: the width before superres.
    pub frame_width: usize,
    /// FrameHeight.
    pub frame_height: usize,
    /// MiRows.
    pub mi_rows: usize,
    /// MiCols.
    pub mi_cols: usize,
    /// BitDepth: 8, 10 or 12. With `P` = `u8` it is always computed with 8 bits;
    /// `u16` works for all three.
    pub bit_depth: u8,
    /// subsampling_x: 0 or 1.
    pub subsampling_x: u8,
    /// subsampling_y: 0 or 1.
    pub subsampling_y: u8,
    /// force_integer_mv.
    pub force_integer_mv: bool,
    /// GmType[ ref ] with ref from LAST_FRAME (1) to ALTREF_FRAME (7); place
    /// 0 is not used.
    pub gm_type: [u8; TOTAL_REFS_PER_FRAME],
    /// gm_params[ ref ], with the same places as `gm_type`.
    pub gm_params: [[i32; 6]; TOTAL_REFS_PER_FRAME],
    /// enable_order_hint.
    pub enable_order_hint: bool,
    /// OrderHintBits.
    pub order_hint_bits: u8,
    /// OrderHint for the picture being decoded.
    pub order_hint: i32,
    /// OrderHints[ ref ], with the same places as `gm_type`.
    pub order_hints: [i32; TOTAL_REFS_PER_FRAME],
}

/// The planes to fetch from for each reference, checked and with their scale: the same
/// answer for every block in the picture, so it is computed once.
#[derive(Clone)]
pub struct Sources<'a, P: Pixel>([[Option<Source<'a, P>>; 3]; REFS_PER_FRAME]);

impl<'a, P: Pixel> Sources<'a, P> {
    /// `refs` is LAST_FRAME to ALTREF_FRAME: place `i` is the picture that
    /// ref_frame_idx[ i ] points to. `None` when the picture is missing or cannot
    /// be used (another bit depth or another subsampling of the chroma planes);
    /// blocks that point there become gray. `size` is FrameWidth and FrameHeight,
    /// `sub` is subsampling_x and subsampling_y.
    pub fn new(refs: &[Option<InterRef<'a, P>>; REFS_PER_FRAME], size: (usize, usize), sub: (u8, u8)) -> Self {
        Self(std::array::from_fn(|i| {
            std::array::from_fn(|plane| {
                let sub = if plane == 0 { (0, 0) } else { (u32::from(sub.0.min(1)), u32::from(sub.1.min(1))) };
                source_of_reference(refs[i].as_ref()?, size, plane, sub.0, sub.1)
            })
        }))
    }
}

/// What applies to the block being predicted: the standard's variables with the same
/// names. The block's RefFrame, Mv and interp_filter are read from `InterFrame::mi`,
/// where they must be before the prediction is done, just as in decode_block.
///
/// `default()` is an ordinary block: everything zero, except `compound_type` which is
/// COMPOUND_AVERAGE (what the syntax sets when nothing else has been read).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct InterBlock {
    /// MiRow.
    pub mi_row: usize,
    /// MiCol.
    pub mi_col: usize,
    /// MiSize. (MiSizes for the block itself is not written yet.)
    pub mi_size: u8,
    /// YMode.
    pub y_mode: u8,
    /// use_intrabc: the block fetches from the current picture. Then only
    /// the vector is read; everything else is set by the syntax (5.11.7), and that is redone here.
    pub use_intrabc: bool,
    /// IsInterIntra: is_inter and RefFrame[ 1 ] == INTRA_FRAME (5.11.33).
    pub is_inter_intra: bool,
    /// interintra_mode.
    pub interintra_mode: u8,
    /// wedge_interintra.
    pub wedge_interintra: bool,
    /// wedge_index.
    pub wedge_index: u8,
    /// wedge_sign. Not read for inter-intra, where the syntax sets it to 0.
    pub wedge_sign: u8,
    /// mask_type.
    pub mask_type: u8,
    /// compound_type: COMPOUND_WEDGE to COMPOUND_DISTANCE. Not read for
    /// inter-intra, where the syntax sets it from wedge_interintra.
    pub compound_type: u8,
    /// motion_mode: SIMPLE, OBMC or LOCALWARP.
    pub motion_mode: u8,
    /// NumSamples from "find warp samples" (7.10.4).
    pub num_samples: usize,
    /// CandList from the same process; only the first `num_samples` rows are read.
    pub cand_list: [[i32; 4]; LEAST_SQUARES_SAMPLES_MAX],
    /// AvailU.
    pub avail_u: bool,
    /// AvailL.
    pub avail_l: bool,
}

impl Default for InterBlock {
    fn default() -> Self {
        Self {
            mi_row: 0,
            mi_col: 0,
            mi_size: BLOCK_4X4,
            y_mode: 0,
            use_intrabc: false,
            is_inter_intra: false,
            interintra_mode: II_DC_PRED,
            wedge_interintra: false,
            wedge_index: 0,
            wedge_sign: 0,
            mask_type: 0,
            compound_type: COMPOUND_AVERAGE,
            motion_mode: SIMPLE,
            num_samples: 0,
            cand_list: [[0; 4]; LEAST_SQUARES_SAMPLES_MAX],
            avail_u: false,
            avail_l: false,
        }
    }
}

/// A mapping that is valid to warp with, and its shear.
#[derive(Clone, Copy)]
struct Warp {
    params: [i32; 6],
    shear: Shear,
}

/// Working memory that the caller owns and reuses, one per thread. Here is
/// also what is computed for luma and then applies to the block's chroma planes: the mask
/// for COMPOUND_DIFFWTD, and LocalValid and LocalWarpParams. So the block's
/// plane 0 must be predicted before its planes 1 and 2, with the same working memory.
pub struct InterScratch {
    /// preds[ refList ] minus `Call::bias`, row by row with the width of the block.
    preds: [Vec<i16>; 2],
    /// The result of the horizontal filter, row by row with the width of the block.
    inter: Vec<i16>,
    /// The source block with the edge extended, when it sticks out of the reference: a
    /// row to fetch in and then the block. One memory for each type of pixel.
    edge8: Vec<u8>,
    edge16: Vec<u16>,
    /// Mask for the luma block when compound_type is COMPOUND_DIFFWTD.
    mask: Vec<u8>,
    mask_w: usize,
    mask_h: usize,
    /// LocalWarpParams when LocalValid is 1.
    local_warp: Option<Warp>,
}

impl InterScratch {
    pub fn new() -> Self {
        Self {
            preds: [vec![0; MAX_SIZE * MAX_SIZE], vec![0; MAX_SIZE * MAX_SIZE]],
            inter: vec![0; INTER_ROWS * MAX_SIZE],
            edge8: vec![0; EDGE_SIDE * (EDGE_SIDE + 1)],
            edge16: vec![0; EDGE_SIDE * (EDGE_SIDE + 1)],
            mask: vec![0; MAX_SIZE * MAX_SIZE],
            mask_w: 0,
            mask_h: 0,
            local_warp: None,
        }
    }
}

impl Default for InterScratch {
    fn default() -> Self {
        Self::new()
    }
}

/// Round2 for numbers that fit in 32 bits.
#[inline(always)]
fn round2(x: i32, n: u32) -> i32 {
    (x + ((1 << n) >> 1)) >> n
}

/// Round2Signed.
#[inline(always)]
fn round2_signed(x: i64, n: u32) -> i64 {
    let half = (1i64 << n) >> 1;
    if x >= 0 { (x + half) >> n } else { -((-x + half) >> n) }
}

/// InterRound0, InterRound1 and InterPostRound.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Rounding {
    round0: u32,
    round1: u32,
    post: u32,
}

/// 7.11.3.2.
fn rounding_variables(bit_depth: u32, is_compound: bool) -> Rounding {
    let mut round0 = 3;
    let mut round1 = if is_compound { 7 } else { 11 };
    if bit_depth == 12 {
        round0 += 2;
    }
    if bit_depth == 12 && !is_compound {
        round1 -= 2;
    }
    Rounding { round0, round1, post: 2 * FILTER_BITS as u32 - (round0 + round1) }
}

/// What is common to a call: the block, the plane and the candidate whose
/// vectors are used.
struct Call {
    plane: usize,
    x: usize,
    y: usize,
    w: usize,
    h: usize,
    sub_x: u32,
    sub_y: u32,
    /// What is at (candRow, candCol).
    mi: Mi,
    is_compound: bool,
    is_inter_intra: bool,
    compound_type: u8,
    wedge_sign: u8,
    obmc: bool,
    interp_filter: [u8; 2],
    rnd: Rounding,
    /// What is subtracted from preds[] in the working memory: `PRED_BIAS` with two
    /// references, otherwise zero.
    bias: i32,
    bit_depth: u32,
}

impl Call {
    #[allow(clippy::too_many_arguments)]
    fn new<P: Pixel>(
        f: &InterFrame<'_, P>,
        b: &InterBlock,
        plane: usize,
        x: usize,
        y: usize,
        w: usize,
        h: usize,
        cand_row: usize,
        cand_col: usize,
    ) -> Option<Self> {
        if plane > 2 || w == 0 || h == 0 || w > MAX_SIZE || h > MAX_SIZE {
            return None;
        }
        // Positions are computed in 32 bits with ten fraction bits; no picture is larger than this.
        if x > 1 << 17 || y > 1 << 17 {
            return None;
        }
        if cand_row >= f.mi.rows() || cand_col >= f.mi.cols() {
            return None;
        }
        let (sub_x, sub_y) =
            if plane > 0 { (u32::from(f.subsampling_x.min(1)), u32::from(f.subsampling_y.min(1))) } else { (0, 0) };
        let mi = *f.mi.at(cand_row, cand_col);
        // What the syntax decides is redone here, so that the fields cannot be wrong.
        // With intrabc (5.11.7): a single reference, BILINEAR, neither OBMC nor
        // inter-intra. With inter-intra (5.11.28 and 5.11.29): wedge_sign is 0
        // and compound_type follows wedge_interintra.
        let intrabc = b.use_intrabc;
        let is_compound = !intrabc && mi.ref_frame[1] > INTRA_FRAME;
        let is_inter_intra = !intrabc && b.is_inter_intra;
        let (compound_type, wedge_sign) = if is_inter_intra {
            (if b.wedge_interintra { COMPOUND_WEDGE } else { COMPOUND_INTRA }, 0)
        } else {
            (b.compound_type, b.wedge_sign)
        };
        let obmc = !intrabc && b.motion_mode == OBMC;
        let interp_filter = if intrabc { [BILINEAR; 2] } else { mi.interp_filter() };
        // One byte per pixel holds only eight bits, whatever the picture claims.
        let bit_depth = if P::BYTES == 1 { 8 } else { u32::from(f.bit_depth).clamp(8, 12) };
        let rnd = rounding_variables(bit_depth, is_compound);
        Some(Self {
            plane,
            x,
            y,
            w,
            h,
            sub_x,
            sub_y,
            mi,
            is_compound,
            is_inter_intra,
            compound_type,
            wedge_sign,
            obmc,
            interp_filter,
            rnd,
            bias: if is_compound { PRED_BIAS } else { 0 },
            bit_depth,
        })
    }

    /// Clip1 clips to this.
    fn max(&self) -> i32 {
        (1 << self.bit_depth) - 1
    }

    /// The middle of the scale, in units of preds and as it is in the working memory:
    /// what a missing reference gives.
    fn missing(&self) -> i16 {
        (((1 << (self.bit_depth - 1)) << self.rnd.post) - self.bias) as i16
    }
}

/// The plane to fetch from, with the scale (7.11.3.3) and what the positions are clipped to
/// (7.11.3.4): from zero to lastX and lastY for a reference picture, and
/// the source block for intrabc. The limits are always in the plane, the first ones at most
/// equal to the last ones.
#[derive(Clone, Copy)]
struct Source<'r, P: Pixel> {
    plane: PlaneRef<'r, P>,
    first_x: i32,
    first_y: i32,
    last_x: i32,
    last_y: i32,
    x_scale: i32,
    y_scale: i32,
}

/// xScale or yScale in 7.11.3.3.
fn scale_factor(reference: usize, frame: usize) -> i32 {
    if reference == frame {
        return NO_SCALE;
    }
    ((((reference as u64) << REF_SCALE_SHIFT) + frame as u64 / 2) / frame as u64) as i32
}

/// FrameStore[ ref_frame_idx[ refFrame - LAST_FRAME ] ] for the plane, if it
/// can be read from (see `source_of_reference`).
#[inline(always)]
fn reference<'f, 'r, P: Pixel>(f: &'f InterFrame<'r, P>, ref_frame: i8, plane: usize) -> Option<&'f Source<'r, P>> {
    f.sources.0.get(usize::try_from(ref_frame).ok()?.checked_sub(LAST_FRAME as usize)?)?[plane].as_ref()
}

/// The plane in a reference. `None` when the picture violates the size requirements in
/// 7.11.3.3: without them the working memory is not enough.
fn source_of_reference<'r, P: Pixel>(reference: &InterRef<'r, P>, size: (usize, usize), plane: usize, sub_x: u32, sub_y: u32) -> Option<Source<'r, P>> {
    let (fw, fh) = size;
    let (rw, rh) = (reference.upscaled_width, reference.frame_height);
    let sane = |v: usize| (1..=1 << 16).contains(&v);
    if !(sane(fw) && sane(fh) && sane(rw) && sane(rh)) {
        return None;
    }
    if 2 * fw < rw || 2 * fh < rh || fw > 16 * rw || fh > 16 * rh {
        return None;
    }
    let source = reference.planes[plane];
    if source.width() == 0 || source.height() == 0 {
        return None;
    }
    let (sx, sy) = (sub_x as usize, sub_y as usize);
    Some(Source {
        plane: source,
        first_x: 0,
        first_y: 0,
        last_x: ((rw + sx) >> sx).min(source.width()) as i32 - 1,
        last_y: ((rh + sy) >> sy).min(source.height()) as i32 - 1,
        x_scale: scale_factor(rw, fw),
        y_scale: scale_factor(rh, fh),
    })
}

/// The current picture as a reference for intrabc: step 11 in 7.11.3.1 sets the dimensions
/// to MiCols and MiRows times MI_SIZE, so that nothing is clipped at the picture's edge.
fn intrabc_source<'r, P: Pixel>(f: &InterFrame<'_, P>, plane: PlaneRef<'r, P>, sub_x: u32, sub_y: u32) -> Option<Source<'r, P>> {
    let width = ((f.mi_cols.min(1 << 16) * MI_SIZE + sub_x as usize) >> sub_x).min(plane.width());
    let height = ((f.mi_rows.min(1 << 16) * MI_SIZE + sub_y as usize) >> sub_y).min(plane.height());
    if width == 0 || height == 0 {
        return None;
    }
    Some(Source {
        plane,
        first_x: 0,
        first_y: 0,
        last_x: width as i32 - 1,
        last_y: height as i32 - 1,
        x_scale: NO_SCALE,
        y_scale: NO_SCALE,
    })
}

/// How one of the block's references is to be read: steps 5 to 11 in 7.11.3.1.
struct RefPlan<'r, P: Pixel> {
    src: Source<'r, P>,
    start_x: i32,
    start_y: i32,
    step_x: i32,
    step_y: i32,
    /// useWarp is 1 or 2: the mapping to warp with.
    warp: Option<Warp>,
}

/// startX and startY in 7.11.3.3 when the reference is the same size as the picture: then
/// all shifts cancel each other out.
#[inline(always)]
fn unscaled_start(x: usize, y: usize, mv: Mv, sub_x: u32, sub_y: u32) -> (i32, i32) {
    let start = |at: usize, mv: i16, sub: u32| {
        let whole = ((at as i32) << SUBPEL_BITS) + ((2 * i32::from(mv)) >> sub);
        (whole << PHASE_SHIFT) + (1 << PHASE_SHIFT) / 2
    };
    (start(x, mv[1], sub_x), start(y, mv[0], sub_y))
}

impl<'r, P: Pixel> RefPlan<'r, P> {
    /// 7.11.3.3. `x` and `y` are the upper left corner of the block in the plane.
    fn new(src: Source<'r, P>, x: usize, y: usize, mv: Mv, sub_x: u32, sub_y: u32) -> Self {
        if src.x_scale == NO_SCALE && src.y_scale == NO_SCALE {
            let (start_x, start_y) = unscaled_start(x, y, mv, sub_x, sub_y);
            return Self { start_x, start_y, step_x: UNIT_STEP, step_y: UNIT_STEP, src, warp: None };
        }
        let half_sample = 1i64 << (SUBPEL_BITS - 1);
        let orig_x = ((x as i64) << SUBPEL_BITS) + i64::from((2 * i32::from(mv[1])) >> sub_x) + half_sample;
        let orig_y = ((y as i64) << SUBPEL_BITS) + i64::from((2 * i32::from(mv[0])) >> sub_y) + half_sample;
        let base_x = orig_x * i64::from(src.x_scale) - (half_sample << REF_SCALE_SHIFT);
        let base_y = orig_y * i64::from(src.y_scale) - (half_sample << REF_SCALE_SHIFT);
        let off = i64::from((1 << PHASE_SHIFT) / 2);
        let shift = (REF_SCALE_SHIFT + SUBPEL_BITS - SCALE_SUBPEL_BITS) as u32;
        let step_shift = (REF_SCALE_SHIFT - SCALE_SUBPEL_BITS) as u32;
        Self {
            start_x: (round2_signed(base_x, shift) + off) as i32,
            start_y: (round2_signed(base_y, shift) + off) as i32,
            step_x: round2_signed(i64::from(src.x_scale), step_shift) as i32,
            step_y: round2_signed(i64::from(src.y_scale), step_shift) as i32,
            src,
            warp: None,
        }
    }

    /// Intrabc reads only the block that the vector points to, plus a row or
    /// column when the position is between two pixels. The filter is BILINEAR, so
    /// everything else 7.11.3.4 reads is weighted by zero. So the positions can be clipped
    /// to the source block without anything changing, and then nothing is read that another
    /// thread may be writing.
    fn narrow_to_block(&mut self, w: usize, h: usize) {
        let span = |start: i32, size: usize, last: i32| {
            let first = start >> SCALE_SUBPEL_BITS;
            let between = i32::from((start >> PHASE_SHIFT) & SUBPEL_MASK != 0);
            (first.clamp(0, last), (first + size as i32 - 1 + between).clamp(0, last))
        };
        (self.src.first_x, self.src.last_x) = span(self.start_x, w, self.src.last_x);
        (self.src.first_y, self.src.last_y) = span(self.start_y, h, self.src.last_y);
    }

    /// The step is exactly one pixel in both directions: the same filter for the whole block.
    fn unit_step(&self) -> bool {
        self.step_x == UNIT_STEP && self.step_y == UNIT_STEP
    }

    /// The block is on whole pixels and entirely inside the reference: a pure copy.
    fn whole_samples(&self, w: usize, h: usize) -> bool {
        let x0 = self.start_x >> SCALE_SUBPEL_BITS;
        let y0 = self.start_y >> SCALE_SUBPEL_BITS;
        self.warp.is_none()
            && self.unit_step()
            && (self.start_x >> PHASE_SHIFT) & SUBPEL_MASK == 0
            && (self.start_y >> PHASE_SHIFT) & SUBPEL_MASK == 0
            && x0 >= self.src.first_x
            && y0 >= self.src.first_y
            && x0 + w as i32 - 1 <= self.src.last_x
            && y0 + h as i32 - 1 <= self.src.last_y
    }

    /// The lowest row in the reference's plane that the block reads.
    fn last_row(&self, x: usize, y: usize, w: usize, h: usize, sub_x: u32, sub_y: u32) -> usize {
        let last = if let Some(warp) = &self.warp {
            let mut last = i64::MIN;
            for i8 in 0..=((h - 1) >> 3) {
                for j8 in 0..=((w - 1) >> 3) {
                    let target = warp_target(&warp.params, sub_x, sub_y, x as i32, y as i32, i8, j8);
                    last = last.max(target.iy4.saturating_add(WARP_ROWS_BELOW));
                }
            }
            last
        } else {
            let top = i64::from(self.start_y >> SCALE_SUBPEL_BITS);
            let rows = h as i64 - 1;
            if !self.unit_step() {
                top + ((rows * i64::from(self.step_y) + i64::from(UNIT_STEP) - 1) >> SCALE_SUBPEL_BITS) + 4
            } else if (self.start_y >> PHASE_SHIFT) & SUBPEL_MASK == 0 {
                top + rows
            } else {
                top + rows + 4
            }
        };
        last.clamp(i64::from(self.src.first_y), i64::from(self.src.last_y)) as usize
    }
}

/// Steps 2 and 3 in 7.11.3.1: LocalWarpParams, if they can be used.
fn local_warp<P: Pixel>(f: &InterFrame<'_, P>, b: &InterBlock) -> Option<Warp> {
    if b.mi_row >= f.mi.rows() || b.mi_col >= f.mi.cols() {
        return None;
    }
    let mv = f.mi.at(b.mi_row, b.mi_col).mv[0];
    let count = b.num_samples.min(LEAST_SQUARES_SAMPLES_MAX);
    let params = warp_estimation(b.mi_row, b.mi_col, b.mi_size, mv, &b.cand_list[..count])?;
    let shear = setup_shear(&params);
    shear.valid.then_some(Warp { params, shear })
}

/// Steps 5 to 11 in 7.11.3.1 for the reference `ref_list`. `cur` is the current
/// picture's plane, which intrabc reads from. `None` when there is nothing to
/// read.
fn plan_reference<'r, P: Pixel>(
    f: &InterFrame<'r, P>,
    b: &InterBlock,
    local: Option<Warp>,
    cur: Option<PlaneRef<'r, P>>,
    call: &Call,
    ref_list: usize,
) -> Option<RefPlan<'r, P>> {
    let ref_frame = call.mi.ref_frame[ref_list];
    let src = if b.use_intrabc {
        intrabc_source(f, cur?, call.sub_x, call.sub_y)?
    } else {
        *reference(f, ref_frame, call.plane)?
    };
    let mut warp = None;
    if call.w >= 8 && call.h >= 8 && !f.force_integer_mv && !b.use_intrabc {
        let global = (b.y_mode == GLOBALMV || b.y_mode == GLOBAL_GLOBALMV)
            && (LAST_FRAME..=ALTREF_FRAME).contains(&ref_frame)
            && f.gm_type[ref_frame as usize] > TRANSLATION;
        if b.motion_mode == LOCALWARP && local.is_some() {
            warp = local;
        } else if global && src.x_scale == NO_SCALE && src.y_scale == NO_SCALE {
            let params = f.gm_params[ref_frame as usize];
            let shear = setup_shear(&params);
            if shear.valid {
                warp = Some(Warp { params, shear });
            }
        }
    }
    let mut plan = RefPlan::new(src, call.x, call.y, call.mi.mv[ref_list], call.sub_x, call.sub_y);
    plan.warp = warp;
    if b.use_intrabc {
        plan.narrow_to_block(call.w, call.h);
    }
    Some(plan)
}

/// Row `row` in the plane from column `start` and `len` pixels onward, with
/// the positions clipped to the limits of the source as in 7.11.3.4. `edge` is used only
/// when something ends up outside.
#[inline]
fn fetch<'t, P: Pixel>(src: &Source<'t, P>, row: i32, start: i32, len: usize, edge: &'t mut [P]) -> &'t [P] {
    let line = src.plane.row(row.clamp(src.first_y, src.last_y) as usize);
    if start >= src.first_x && start + len as i32 - 1 <= src.last_x {
        return &line[start as usize..start as usize + len];
    }
    // The edge pixel repeated before, what exists, and the edge pixel after.
    let edge = &mut edge[..len];
    let before = (src.first_x - start).clamp(0, len as i32) as usize;
    let inside = (src.last_x + 1 - start).clamp(before as i32, len as i32) as usize;
    edge[..before].fill(line[src.first_x as usize]);
    if inside > before {
        let from = (start + before as i32) as usize;
        edge[before..inside].copy_from_slice(&line[from..from + inside - before]);
    }
    edge[inside..].fill(line[src.last_x as usize]);
    edge
}

/// The working memory that a reference is predicted with.
struct Work<'a> {
    inter: &'a mut [i16],
    edge8: &'a mut [u8],
    edge16: &'a mut [u16],
}

/// The memory for edges, of the plane's type.
fn edge_buffer<'a, P: Pixel>(edge8: &'a mut [u8], edge16: &'a mut [u16]) -> &'a mut [P] {
    match same_mut::<u8, P>(edge8) {
        Some(edge) => edge,
        None => same_mut::<u16, P>(edge16).unwrap_or_default(),
    }
}

/// The block with what the filters read around it, as a plane where everything is
/// inside: the reference's own plane when everything fits within the limits of the source, otherwise a
/// copy in `edge` with the edge extended, the way 7.11.3.4 clips the positions.
/// `pad_x` is the pixels before and after the block, `pad_y` the rows above and below.
/// Gives the plane and the upper left corner of the block in it.
#[allow(clippy::too_many_arguments)]
fn window<'t, P: Pixel>(
    src: &Source<'t, P>,
    x0: i32,
    y0: i32,
    w: usize,
    h: usize,
    pad_x: (usize, usize),
    pad_y: (usize, usize),
    edge: &'t mut [P],
) -> (PlaneRef<'t, P>, usize, usize) {
    let (left, top) = (x0 - pad_x.0 as i32, y0 - pad_y.0 as i32);
    let (cols, rows) = (w + pad_x.0 + pad_x.1, h + pad_y.0 + pad_y.1);
    let inside_x = left >= src.first_x && left + cols as i32 - 1 <= src.last_x;
    let inside_y = top >= src.first_y && top + rows as i32 - 1 <= src.last_y;
    if inside_x && inside_y {
        return (src.plane, x0 as usize, y0 as usize);
    }
    let (line, block) = edge.split_at_mut(EDGE_SIDE);
    let block = &mut block[..cols * rows];
    for (r, out) in block.chunks_exact_mut(cols).enumerate() {
        copy_short(out, fetch(src, top + r as i32, left, cols, line));
    }
    (PlaneRef::from_slice(block, cols, cols, rows), pad_x.0, pad_y.0)
}

/// The pairs of taps around the middle that the filter uses. The outer ones are zero in
/// most filters, and then they need neither be read nor computed.
const fn tap_pairs(filter: &[i16; 8]) -> usize {
    if filter[0] != 0 || filter[7] != 0 {
        4
    } else if filter[1] != 0 || filter[6] != 0 {
        3
    } else {
        2
    }
}

/// Kernel: horizontal filter over `rows` rows of `w` pixels from (x0, y0) in
/// `src`. `out[r * w + c]` becomes Round2( sum, round0 ) - bias, where the sum goes
/// over the `2 * n` middle taps of the filter and the pixels from column
/// x0 + c + 1 - n. Everything read must be in the plane.
#[allow(clippy::too_many_arguments)]
fn filter_h<P: Pixel>(
    way: Way,
    src: &PlaneRef<'_, P>,
    x0: usize,
    y0: usize,
    w: usize,
    rows: usize,
    filter: &[i16; 8],
    n: usize,
    round0: u32,
    bias: i32,
    out: &mut [i16],
) {
    let from = match way.level() {
        #[cfg(target_arch = "aarch64")]
        // SAFETY: NEON always exists on aarch64.
        Level::Neon => unsafe { neon::filter_h(src, x0, y0, w, rows, filter, n, round0, bias, out) },
        _ => 0,
    };
    if from < w {
        match n {
            2 => filter_h_plain::<P, 2>(src, x0, y0, w, from, rows, filter, round0, bias, out),
            3 => filter_h_plain::<P, 3>(src, x0, y0, w, from, rows, filter, round0, bias, out),
            _ => filter_h_plain::<P, 4>(src, x0, y0, w, from, rows, filter, round0, bias, out),
        }
    }
}

/// The plain path for `filter_h`, with `N` pairs of taps, for the columns
/// from `from`.
#[allow(clippy::too_many_arguments)]
#[inline(always)]
fn filter_h_plain<P: Pixel, const N: usize>(
    src: &PlaneRef<'_, P>,
    x0: usize,
    y0: usize,
    w: usize,
    from: usize,
    rows: usize,
    filter: &[i16; 8],
    round0: u32,
    bias: i32,
    out: &mut [i16],
) {
    let taps = &filter[4 - N..4 + N];
    let half = (1 << round0) >> 1;
    for (r, out) in out.chunks_exact_mut(w).take(rows).enumerate() {
        let line = &src.row(y0 + r)[x0 + from + 1 - N..x0 + w + N];
        for (o, window) in out[from..].iter_mut().zip(line.windows(2 * N)) {
            let mut sum = 0;
            for (tap, sample) in taps.iter().zip(window) {
                sum += i32::from(*tap) * sample.to_i32();
            }
            *o = (((sum + half) >> round0) - bias) as i16;
        }
    }
}

/// Kernel: vertical filter from the intermediate result. `inter` is `h + 2 * n - 1`
/// rows of `w` numbers, and `out[r * w + c]` becomes Round2( sum, round1 ) - bias,
/// where the sum goes over the `2 * n` middle taps of the filter and the rows from `r`.
#[allow(clippy::too_many_arguments)]
fn filter_v_inter(way: Way, inter: &[i16], w: usize, h: usize, filter: &[i16; 8], n: usize, round1: u32, bias: i32, out: &mut [i16]) {
    let add = ((1 << round1) >> 1) - (bias << round1);
    let from = match way.level() {
        #[cfg(target_arch = "aarch64")]
        // SAFETY: NEON always exists on aarch64.
        Level::Neon => unsafe { neon::filter_v_inter(inter, w, h, filter, n, add, round1, out) },
        _ => 0,
    };
    if from < w {
        filter_v_plain(|i| &inter[i * w..(i + 1) * w], i32::from, w, from, h, filter, n, add, round1, out);
    }
}

/// Kernel: vertical filter straight from the plane, when nothing is filtered horizontally.
/// `out[r * w + c]` becomes Round2( sum, shift ) - bias, where the sum goes over
/// the `2 * n` middle taps of the filter and the pixels from row y0 + r + 1 - n.
#[allow(clippy::too_many_arguments)]
fn filter_v_pixels<P: Pixel>(
    way: Way,
    src: &PlaneRef<'_, P>,
    x0: usize,
    y0: usize,
    w: usize,
    h: usize,
    filter: &[i16; 8],
    n: usize,
    shift: u32,
    bias: i32,
    out: &mut [i16],
) {
    let from = match way.level() {
        #[cfg(target_arch = "aarch64")]
        // SAFETY: NEON always exists on aarch64.
        Level::Neon => unsafe { neon::filter_v_pixels(src, x0, y0, w, h, filter, n, shift, bias, out) },
        _ => 0,
    };
    if from < w {
        let add = ((1 << shift) >> 1) - (bias << shift);
        filter_v_plain(|i| &src.row(y0 + 1 - n + i)[x0..x0 + w], P::to_i32, w, from, h, filter, n, add, shift, out);
    }
}

/// The plain path for the vertical filters, for the columns from `from`:
/// `row(i)` is row `i` of what is read, `w` numbers long, and `out` becomes
/// ( sum + add ) >> shift.
#[allow(clippy::too_many_arguments)]
#[inline(always)]
fn filter_v_plain<'a, T: Copy + 'a>(
    row: impl Fn(usize) -> &'a [T],
    value: impl Fn(T) -> i32,
    w: usize,
    from: usize,
    h: usize,
    filter: &[i16; 8],
    n: usize,
    add: i32,
    shift: u32,
    out: &mut [i16],
) {
    match n {
        2 => filter_v_taps::<T, 2>(row, value, w, from, h, filter, add, shift, out),
        3 => filter_v_taps::<T, 3>(row, value, w, from, h, filter, add, shift, out),
        _ => filter_v_taps::<T, 4>(row, value, w, from, h, filter, add, shift, out),
    }
}

/// `filter_v_plain` with `N` pairs of taps.
#[allow(clippy::too_many_arguments)]
#[inline(always)]
fn filter_v_taps<'a, T: Copy + 'a, const N: usize>(
    row: impl Fn(usize) -> &'a [T],
    value: impl Fn(T) -> i32,
    w: usize,
    from: usize,
    h: usize,
    filter: &[i16; 8],
    add: i32,
    shift: u32,
    out: &mut [i16],
) {
    let taps = &filter[4 - N..4 + N];
    for (r, out) in out.chunks_exact_mut(w).take(h).enumerate() {
        let mut lines = [row(r); 8];
        for (j, line) in lines.iter_mut().enumerate().take(2 * N).skip(1) {
            *line = row(r + j);
        }
        for (c, o) in out.iter_mut().enumerate().skip(from) {
            let mut sum = add;
            for (tap, line) in taps.iter().zip(&lines) {
                sum += i32::from(*tap) * value(line[c]);
            }
            *o = (sum >> shift) as i16;
        }
    }
}

/// Kernel: the block on whole pixels, as preds[]: the pixel times 1 << post, minus
/// bias.
#[allow(clippy::too_many_arguments)]
fn copy_scaled<P: Pixel>(way: Way, src: &PlaneRef<'_, P>, x0: usize, y0: usize, w: usize, h: usize, post: u32, bias: i32, out: &mut [i16]) {
    let from = match way.level() {
        #[cfg(target_arch = "aarch64")]
        // SAFETY: NEON always exists on aarch64.
        Level::Neon => unsafe { neon::copy_scaled(src, x0, y0, w, h, post, bias, out) },
        _ => 0,
    };
    if from < w {
        for (r, out) in out.chunks_exact_mut(w).take(h).enumerate() {
            let line = &src.row(y0 + r)[x0 + from..x0 + w];
            for (o, sample) in out[from..].iter_mut().zip(line) {
                *o = ((sample.to_i32() << post) - bias) as i16;
            }
        }
    }
}

/// The rounding that remains after a lone horizontal filter:
/// Round2( pred, shift ) - bias, in place.
fn round_rows(pred: &mut [i16], shift: u32, bias: i32) {
    let half = (1 << shift) >> 1;
    for value in pred {
        *value = (((i32::from(*value) + half) >> shift) - bias) as i16;
    }
}

/// Kernel: the last step for a single reference. Round2( pred, shift ) and
/// Clip1, to the block with its corner at (x, y) in `dst`.
#[allow(clippy::too_many_arguments)]
fn put_clip<P: Pixel>(way: Way, pred: &[i16], w: usize, h: usize, shift: u32, dst: &mut PlaneMut<'_, P>, x: usize, y: usize, max: i32) {
    let from = match way.level() {
        #[cfg(target_arch = "x86_64")]
        // SAFETY: a `Way` with AVX2 exists only when the processor has it.
        Level::Avx2 => unsafe { x86::put_clip(pred, w, h, shift, dst, x, y, max) },
        #[cfg(target_arch = "x86_64")]
        // SAFETY: and one with SSE4.1 only when it has that.
        Level::Sse41 => unsafe { sse::put_clip(pred, w, h, shift, dst, x, y, max) },
        #[cfg(target_arch = "aarch64")]
        // SAFETY: NEON always exists on aarch64.
        Level::Neon => unsafe { neon::put_clip(pred, w, h, shift, dst, x, y, max) },
        _ => 0,
    };
    if from < w {
        let half = (1 << shift) >> 1;
        for (r, line) in pred.chunks_exact(w).take(h).enumerate() {
            for (out, &value) in dst.row_mut(x + from, y + r, w - from).iter_mut().zip(&line[from..]) {
                *out = P::from_i32(((i32::from(value) + half) >> shift).clamp(0, max));
            }
        }
    }
}

/// Kernel: two references with the weights `weights` (7.11.3.14 and 7.11.3.15):
/// Round2( w0 * preds0 + w1 * preds1, shift ) and Clip1, where preds is the numbers in
/// the working memory plus `bias`. The average has the weights (1, 1).
#[allow(clippy::too_many_arguments)]
fn put_weighted<P: Pixel>(
    way: Way,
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
) {
    let from = match way.level() {
        #[cfg(target_arch = "x86_64")]
        // SAFETY: a `Way` with AVX2 exists only when the processor has it.
        Level::Avx2 => unsafe { x86::put_weighted(pred0, pred1, w, h, weights, shift, bias, dst, x, y, max) },
        #[cfg(target_arch = "x86_64")]
        // SAFETY: and one with SSE4.1 only when it has that.
        Level::Sse41 => unsafe { sse::put_weighted(pred0, pred1, w, h, weights, shift, bias, dst, x, y, max) },
        #[cfg(target_arch = "aarch64")]
        // SAFETY: NEON always exists on aarch64.
        Level::Neon => unsafe { neon::put_weighted(pred0, pred1, w, h, weights, shift, bias, dst, x, y, max) },
        _ => 0,
    };
    if from < w {
        let add = (weights.0 + weights.1) * bias + ((1 << shift) >> 1);
        for (r, (line0, line1)) in pred0.chunks_exact(w).zip(pred1.chunks_exact(w)).take(h).enumerate() {
            let row = dst.row_mut(x + from, y + r, w - from);
            for ((out, &p0), &p1) in row.iter_mut().zip(&line0[from..]).zip(&line1[from..]) {
                let sum = weights.0 * i32::from(p0) + weights.1 * i32::from(p1) + add;
                *out = P::from_i32((sum >> shift).clamp(0, max));
            }
        }
    }
}

/// Runs the kernel named `$name` on paths that have it, or gives 0.
macro_rules! kernel {
    ($way:expr, $name:ident($($arg:expr),*)) => {
        match $way.level() {
            #[cfg(target_arch = "x86_64")]
            // SAFETY: a `Way` with AVX2 exists only when the processor has it.
            Level::Avx2 => unsafe { x86::$name($($arg),*) },
            #[cfg(target_arch = "x86_64")]
            // SAFETY: and one with SSE4.1 only when it has that.
            Level::Sse41 => unsafe { sse::$name($($arg),*) },
            #[cfg(target_arch = "aarch64")]
            // SAFETY: all aarch64 processors have NEON.
            Level::Neon => unsafe { neon::$name($($arg),*) },
            _ => 0,
        }
    };
}

/// Kernel: a row of two predictions by a mask (7.11.3.14):
/// Round2( m * preds0 + (64 - m) * preds1, shift ) and Clip1, where preds is
/// the numbers in the working memory plus `bias`.
#[allow(clippy::too_many_arguments)]
fn blend_two<P: Pixel>(way: Way, line0: &[i16], line1: &[i16], mask: &[u8], shift: u32, bias: i32, max: i32, row: &mut [P]) {
    let from = kernel!(way, blend_two(line0, line1, mask, shift, bias, max, row));
    for (((out, &p0), &p1), &m) in row[from..].iter_mut().zip(&line0[from..]).zip(&line1[from..]).zip(&mask[from..]) {
        let m = i32::from(m);
        let sum = m * (i32::from(p0) + bias) + (64 - m) * (i32::from(p1) + bias);
        *out = P::from_i32(round2(sum, shift).clamp(0, max));
    }
}

/// Kernel: a row of a prediction over what is already in the picture, as in
/// inter-intra (7.11.3.14) and OBMC (7.11.3.10):
/// Round2( m * picture + (64 - m) * Clip1( Round2( pred, post ) ), 6 ).
fn blend_over<P: Pixel>(way: Way, line: &[i16], mask: &[u8], post: u32, bias: i32, max: i32, row: &mut [P]) {
    let from = kernel!(way, blend_over(line, mask, post, bias, max, row));
    for ((out, &pred), &m) in row[from..].iter_mut().zip(&line[from..]).zip(&mask[from..]) {
        let m = i32::from(m);
        let value = round2(i32::from(pred) + bias, post).clamp(0, max);
        *out = P::from_i32(round2(m * out.to_i32() + (64 - m) * value, 6));
    }
}

/// Kernel: 7.11.3.12, see `difference_weight_mask`.
fn difference_mask(way: Way, pred0: &[i16], pred1: &[i16], mask: &mut [u8], round: u32, mask_type: bool) {
    let from = kernel!(way, difference_mask(pred0, pred1, mask, round, mask_type));
    difference_weight_mask(&pred0[from..], &pred1[from..], &mut mask[from..], round, mask_type);
}

/// Kernel: the average of four mask values, two from each row.
fn halve_mask(way: Way, upper: &[u8], lower: &[u8], out: &mut [u8]) {
    let from = kernel!(way, halve_mask(upper, lower, out));
    let (upper, lower) = (upper[2 * from..].chunks_exact(2), lower[2 * from..].chunks_exact(2));
    for ((m, a), b) in out[from..].iter_mut().zip(upper).zip(lower) {
        *m = ((u32::from(a[0]) + u32::from(a[1]) + u32::from(b[0]) + u32::from(b[1]) + 2) >> 2) as u8;
    }
}

/// Kernel: the average of two blocks that are both on whole pixels, from
/// `at0` in `src0` and `at1` in `src1`. That is what COMPOUND_AVERAGE gives then:
/// Round2( ( a << post ) + ( b << post ), 1 + post ) is ( a + b + 1 ) >> 1.
#[allow(clippy::too_many_arguments)]
fn put_average_pixels<P: Pixel>(
    way: Way,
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
) {
    let from = match way.level() {
        #[cfg(target_arch = "x86_64")]
        // SAFETY: a `Way` with AVX2 exists only when the processor has it.
        Level::Avx2 => unsafe { x86::put_average_pixels(src0, at0, src1, at1, w, h, dst, x, y, max) },
        #[cfg(target_arch = "x86_64")]
        // SAFETY: and one with SSE4.1 only when it has that.
        Level::Sse41 => unsafe { sse::put_average_pixels(src0, at0, src1, at1, w, h, dst, x, y, max) },
        #[cfg(target_arch = "aarch64")]
        // SAFETY: NEON always exists on aarch64.
        Level::Neon => unsafe { neon::put_average_pixels(src0, at0, src1, at1, w, h, dst, x, y, max) },
        _ => 0,
    };
    if from < w {
        for r in 0..h {
            let line0 = &src0.row(at0.1 + r)[at0.0 + from..at0.0 + w];
            let line1 = &src1.row(at1.1 + r)[at1.0 + from..at1.0 + w];
            for ((out, a), b) in dst.row_mut(x + from, y + r, w - from).iter_mut().zip(line0).zip(line1) {
                *out = P::from_i32(((a.to_i32() + b.to_i32() + 1) >> 1).min(max));
            }
        }
    }
}

/// The filter in Subpel_Filters for a block that is `size` pixels in the filter's
/// direction (7.11.3.4): narrow blocks get the filters with four taps.
fn filter_index(interp_filter: u8, size: usize) -> usize {
    let interp_filter = interp_filter.min(BILINEAR);
    if size <= 4 {
        if interp_filter == EIGHTTAP || interp_filter == EIGHTTAP_SHARP {
            return 4;
        } else if interp_filter == EIGHTTAP_SMOOTH {
            return 5;
        }
    }
    usize::from(interp_filter)
}

/// 7.11.3.4 pixel by pixel as in the text, for any steps.
/// `filters` are the filters horizontally and vertically, already chosen with `filter_index`,
/// and `pred` becomes preds[] minus `bias`. False when the steps are unreasonable or
/// the working memory is not enough; then `pred` is untouched.
#[allow(clippy::too_many_arguments)]
fn block_inter_general<P: Pixel>(
    src: &Source<'_, P>,
    x: i32,
    y: i32,
    x_step: i32,
    y_step: i32,
    w: usize,
    h: usize,
    filters: (usize, usize),
    rnd: Rounding,
    bias: i32,
    inter: &mut [i16],
    pred: &mut [i16],
) -> bool {
    if !(0..=MAX_STEP).contains(&x_step) || !(0..=MAX_STEP).contains(&y_step) {
        return false;
    }
    let intermediate_height = ((((h as i32 - 1) * y_step + UNIT_STEP - 1) >> SCALE_SUBPEL_BITS) + 8) as usize;
    if intermediate_height * w > inter.len() {
        return false;
    }
    for r in 0..intermediate_height {
        let line = src.plane.row(((y >> SCALE_SUBPEL_BITS) + r as i32 - 3).clamp(src.first_y, src.last_y) as usize);
        for c in 0..w {
            let p = x + x_step * c as i32;
            let filter = &SUBPEL_FILTERS[filters.0][((p >> PHASE_SHIFT) & SUBPEL_MASK) as usize];
            let mut sum = 0;
            for (t, tap) in filter.iter().enumerate() {
                let at = ((p >> SCALE_SUBPEL_BITS) + t as i32 - 3).clamp(src.first_x, src.last_x);
                sum += i32::from(*tap) * line[at as usize].to_i32();
            }
            inter[r * w + c] = round2(sum, rnd.round0) as i16;
        }
    }
    for r in 0..h {
        let p = (y & (UNIT_STEP - 1)) + y_step * r as i32;
        let filter = &SUBPEL_FILTERS[filters.1][((p >> PHASE_SHIFT) & SUBPEL_MASK) as usize];
        let top = (p >> SCALE_SUBPEL_BITS) as usize;
        for c in 0..w {
            let mut sum = 0;
            for (t, tap) in filter.iter().enumerate() {
                sum += i32::from(*tap) * i32::from(inter[(top + t) * w + c]);
            }
            pred[r * w + c] = (round2(sum, rnd.round1) - bias) as i16;
        }
    }
    true
}

/// 7.11.3.4 when the step is exactly one pixel in both directions. Then the filter is
/// the same for the whole block, and what does not need filtering is skipped:
/// position zero in Subpel_Filters is always a pure copy times 128, so
/// the roundings are the same as in the text. `pred` becomes preds[] minus `bias`.
///
/// Gives the rounding that remains, Round2( pred, n ): zero except when `defer` is
/// set, `bias` is zero and the block is filtered only horizontally. Then whoever
/// clips the result does it in the same sweep.
#[allow(clippy::too_many_arguments)]
fn block_inter_fast<P: Pixel>(
    way: Way,
    src: &Source<'_, P>,
    x: i32,
    y: i32,
    w: usize,
    h: usize,
    filters: (usize, usize),
    rnd: Rounding,
    bias: i32,
    defer: bool,
    work: &mut Work<'_>,
    pred: &mut [i16],
) -> u32 {
    let x0 = x >> SCALE_SUBPEL_BITS;
    let y0 = y >> SCALE_SUBPEL_BITS;
    let phase_x = ((x >> PHASE_SHIFT) & SUBPEL_MASK) as usize;
    let phase_y = ((y >> PHASE_SHIFT) & SUBPEL_MASK) as usize;
    let filter_x = &SUBPEL_FILTERS[filters.0][phase_x];
    let filter_y = &SUBPEL_FILTERS[filters.1][phase_y];
    // Zero pairs: the position is on a whole pixel, and nothing is filtered in that dimension.
    let nx = if phase_x == 0 { 0 } else { tap_pairs(filter_x) };
    let ny = if phase_y == 0 { 0 } else { tap_pairs(filter_y) };
    let pad = |n: usize| if n == 0 { (0, 0) } else { (n - 1, n) };
    let edge = edge_buffer::<P>(work.edge8, work.edge16);
    let (plane, px, py) = window(src, x0, y0, w, h, pad(nx), pad(ny), edge);
    let pred = &mut pred[..w * h];
    match (nx, ny) {
        (0, 0) => copy_scaled(way, &plane, px, py, w, h, rnd.post, bias, pred),
        (_, 0) => {
            // The vertical step multiplies by 128 and rounds once more.
            let shift = rnd.round1 - FILTER_BITS as u32;
            let now = if shift == 0 { bias } else { 0 };
            filter_h(way, &plane, px, py, w, h, filter_x, nx, rnd.round0, now, pred);
            if shift > 0 {
                if defer && bias == 0 {
                    return shift;
                }
                round_rows(pred, shift, bias);
            }
        }
        (0, _) => {
            // The horizontal step multiplies by 128 and rounds without a remainder, so
            // the two roundings become one.
            let shift = rnd.round0 + rnd.round1 - FILTER_BITS as u32;
            filter_v_pixels(way, &plane, px, py, w, h, filter_y, ny, shift, bias, pred);
        }
        _ => {
            let rows = h + 2 * ny - 1;
            let inter = &mut work.inter[..rows * w];
            filter_h(way, &plane, px, py + 1 - ny, w, rows, filter_x, nx, rnd.round0, 0, inter);
            filter_v_inter(way, inter, w, h, filter_y, ny, rnd.round1, bias, pred);
        }
    }
    0
}

/// 7.11.3.4: the prediction from a reference without warping, to `pred`
/// (`w` times `h`, preds[] minus `bias`). `interp_filter` is
/// InterpFilters[ candRow ][ candCol ]. Gives the rounding that remains (see
/// `block_inter_fast`), or `None` when the reference could not be read.
#[allow(clippy::too_many_arguments)]
fn block_inter<P: Pixel>(
    way: Way,
    plan: &RefPlan<'_, P>,
    w: usize,
    h: usize,
    interp_filter: [u8; 2],
    rnd: Rounding,
    bias: i32,
    defer: bool,
    work: &mut Work<'_>,
    pred: &mut [i16],
) -> Option<u32> {
    let filters = (filter_index(interp_filter[1], w), filter_index(interp_filter[0], h));
    if plan.unit_step() {
        if motion::sweeps(way, w, h) {
            motion::sweep(way, &plan.src, (plan.start_x, plan.start_y), (w, h), filters, rnd, bias, work, motion::To::Words(pred));
            return Some(0);
        }
        Some(block_inter_fast(way, &plan.src, plan.start_x, plan.start_y, w, h, filters, rnd, bias, defer, work, pred))
    } else {
        let (x, y) = (plan.start_x, plan.start_y);
        block_inter_general(&plan.src, x, y, plan.step_x, plan.step_y, w, h, filters, rnd, bias, work.inter, pred).then_some(0)
    }
}

/// get_relative_dist.
fn get_relative_dist<P: Pixel>(f: &InterFrame<'_, P>, a: i32, b: i32) -> i32 {
    if !f.enable_order_hint || f.order_hint_bits == 0 {
        return 0;
    }
    let diff = a - b;
    let m = 1 << (u32::from(f.order_hint_bits).min(8) - 1);
    (diff & (m - 1)) - (diff & m)
}

/// 7.11.3.15. Gives (FwdWeight, BckWeight).
fn distance_weights<P: Pixel>(f: &InterFrame<'_, P>, ref_frames: [i8; 2]) -> (i32, i32) {
    let mut dist = [0i32; 2];
    for (d, ref_frame) in dist.iter_mut().zip(ref_frames) {
        let hint = if (LAST_FRAME..=ALTREF_FRAME).contains(&ref_frame) { f.order_hints[ref_frame as usize] } else { 0 };
        *d = get_relative_dist(f, hint & 255, f.order_hint & 255).abs().clamp(0, MAX_FRAME_DISTANCE);
    }
    let d0 = dist[1];
    let d1 = dist[0];
    let order = usize::from(d0 <= d1);
    let mut i = 3;
    if d0 != 0 && d1 != 0 {
        i = 0;
        while i < 3 {
            let c0 = i32::from(QUANT_DIST_WEIGHT[i][order]);
            let c1 = i32::from(QUANT_DIST_WEIGHT[i][1 - order]);
            if order == 1 {
                if d0 * c0 > d1 * c1 {
                    break;
                }
            } else if d0 * c0 < d1 * c1 {
                break;
            }
            i += 1;
        }
    }
    (i32::from(QUANT_DIST_LOOKUP[i][order]), i32::from(QUANT_DIST_LOOKUP[i][1 - order]))
}

/// Where the mask in 7.11.3.14 comes from.
enum MaskSource<'m> {
    /// Mask for the luma block, `w` wide and `h` high: a wedge or the difference mask.
    Luma { data: &'m [u8], w: usize, h: usize },
    /// 7.11.3.13 with this interintra_mode: computed for the plane's own block.
    Intra(u8),
    /// There is no mask to read: equal weight.
    Even,
}

/// Row `y` of the mask as 7.11.3.14 reads it for a plane: directly when
/// `direct` applies, otherwise the average over the luma pixels that the chroma pixel
/// covers.
#[allow(clippy::too_many_arguments)]
fn mask_row(way: Way, source: &MaskSource<'_>, direct: bool, sub_x: u32, sub_y: u32, y: usize, h: usize, out: &mut [u8]) {
    let w = out.len();
    match *source {
        MaskSource::Intra(mode) => intra_variant_mask_row(mode, y, w, h, out),
        MaskSource::Even => out.fill(32),
        MaskSource::Luma { data, w: mask_w, h: mask_h } => {
            if direct {
                if y < mask_h && w <= mask_w {
                    out.copy_from_slice(&data[y * mask_w..y * mask_w + w]);
                    return;
                }
            } else if sub_x == 1 && sub_y == 0 {
                if y < mask_h && 2 * w <= mask_w {
                    let line = &data[y * mask_w..y * mask_w + 2 * w];
                    for (m, pair) in out.iter_mut().zip(line.chunks_exact(2)) {
                        *m = ((u32::from(pair[0]) + u32::from(pair[1]) + 1) >> 1) as u8;
                    }
                    return;
                }
            } else if 2 * y + 1 < mask_h && 2 * w <= mask_w {
                let upper = &data[2 * y * mask_w..2 * y * mask_w + 2 * w];
                let lower = &data[(2 * y + 1) * mask_w..(2 * y + 1) * mask_w + 2 * w];
                halve_mask(way, upper, lower, out);
                return;
            }
            // The mask does not cover the block: that can happen only if the planes do not
            // come in order or the dimensions do not belong together.
            out.fill(32);
        }
    }
}

/// get_obmc_mask in 7.11.3.9.
fn get_obmc_mask(length: usize) -> &'static [u8] {
    match length {
        2 => &OBMC_MASK_2,
        4 => &OBMC_MASK_4,
        8 => &OBMC_MASK_8,
        16 => &OBMC_MASK_16,
        _ => &OBMC_MASK_32,
    }
}

/// A neighbor's contribution in 7.11.3.9: where it ends up and whose vector is used.
struct Overlap {
    /// 0 for a neighbor above, 1 for one to the left.
    pass: usize,
    /// What is at (candRow, candCol).
    cand: Mi,
    pred_x: usize,
    pred_y: usize,
    pred_w: usize,
    pred_h: usize,
}

/// The loops in 7.11.3.9: calls `visit` for each neighbor that is to be blended in,
/// in the order of the standard.
fn for_each_overlap<P: Pixel>(f: &InterFrame<'_, P>, b: &InterBlock, call: &Call, mut visit: impl FnMut(&Overlap)) {
    let bsize = usize::from(b.mi_size);
    if bsize >= BLOCK_SIZES || b.mi_row >= f.mi.rows() || b.mi_col >= f.mi.cols() {
        return;
    }
    let (sub_x, sub_y) = (call.sub_x as usize, call.sub_y as usize);
    let mi_rows = f.mi_rows.min(f.mi.rows());
    let mi_cols = f.mi_cols.min(f.mi.cols());
    let size_of = |mi: &Mi| usize::from(mi.mi_size).min(BLOCK_SIZES - 1);
    let (w, h) = (call.w, call.h);
    if b.avail_u && b.mi_row > 0 && SUBSAMPLED_SIZE[bsize][sub_x][sub_y] >= BLOCK_8X8 {
        let w4 = usize::from(NUM_4X4_BLOCKS_WIDE[bsize]);
        let mut x4 = b.mi_col;
        let mut n_count = 0;
        let n_limit = MI_WIDTH_LOG2[bsize].min(4);
        while n_count < n_limit && x4 < mi_cols.min(b.mi_col + w4) {
            let cand_row = b.mi_row - 1;
            let cand_col = x4 | 1;
            if cand_col >= f.mi.cols() {
                break;
            }
            let cand = f.mi.at(cand_row, cand_col);
            let step4 = usize::from(NUM_4X4_BLOCKS_WIDE[size_of(cand)]).clamp(2, 16);
            if cand.ref_frame[0] > INTRA_FRAME {
                n_count += 1;
                visit(&Overlap {
                    pass: 0,
                    cand: *cand,
                    pred_x: (x4 * MI_SIZE) >> sub_x,
                    pred_y: (b.mi_row * MI_SIZE) >> sub_y,
                    pred_w: w.min((step4 * MI_SIZE) >> sub_x),
                    pred_h: (h >> 1).min(32 >> sub_y),
                });
            }
            x4 += step4;
        }
    }
    if b.avail_l && b.mi_col > 0 {
        let h4 = usize::from(NUM_4X4_BLOCKS_HIGH[bsize]);
        let mut y4 = b.mi_row;
        let mut n_count = 0;
        let n_limit = MI_HEIGHT_LOG2[bsize].min(4);
        while n_count < n_limit && y4 < mi_rows.min(b.mi_row + h4) {
            let cand_col = b.mi_col - 1;
            let cand_row = y4 | 1;
            if cand_row >= f.mi.rows() {
                break;
            }
            let cand = f.mi.at(cand_row, cand_col);
            let step4 = usize::from(NUM_4X4_BLOCKS_HIGH[size_of(cand)]).clamp(2, 16);
            if cand.ref_frame[0] > INTRA_FRAME {
                n_count += 1;
                visit(&Overlap {
                    pass: 1,
                    cand: *cand,
                    pred_x: (b.mi_col * MI_SIZE) >> sub_x,
                    pred_y: (y4 * MI_SIZE) >> sub_y,
                    pred_w: (w >> 1).min(32 >> sub_x),
                    pred_h: h.min((step4 * MI_SIZE) >> sub_y),
                });
            }
            y4 += step4;
        }
    }
}

/// The neighbor's contribution is in the block being predicted. That is always so when
/// the grid comes from a stream; otherwise the contribution is skipped, so that nothing
/// is written outside the block itself.
fn overlap_fits(call: &Call, overlap: &Overlap) -> bool {
    overlap.pred_w > 0
        && overlap.pred_h > 0
        && overlap.pred_x >= call.x
        && overlap.pred_y >= call.y
        && overlap.pred_x + overlap.pred_w <= call.x + call.w
        && overlap.pred_y + overlap.pred_h <= call.y + call.h
}

/// predict_overlap in 7.11.3.9, steps 1 to 5: where the neighbor's vector points.
fn plan_overlap<'r, P: Pixel>(f: &InterFrame<'r, P>, call: &Call, overlap: &Overlap) -> Option<RefPlan<'r, P>> {
    let src = *reference(f, overlap.cand.ref_frame[0], call.plane)?;
    Some(RefPlan::new(src, overlap.pred_x, overlap.pred_y, overlap.cand.mv[0], call.sub_x, call.sub_y))
}

/// 7.11.3.9 and 7.11.3.10: the neighbors' predictions are blended in along the block's
/// upper and left edges.
fn overlapped_motion_compensation<P: Pixel>(
    way: Way,
    f: &InterFrame<'_, P>,
    b: &InterBlock,
    s: &mut InterScratch,
    dst: &mut PlaneMut<'_, P>,
    call: &Call,
) {
    let max = call.max();
    let InterScratch { preds, inter, edge8, edge16, .. } = s;
    for_each_overlap(f, b, call, |overlap| {
        if !overlap_fits(call, overlap) {
            return;
        }
        let (pred_w, pred_h) = (overlap.pred_w, overlap.pred_h);
        let Some(plan) = plan_overlap(f, call, overlap) else { return };
        let obmc_pred = &mut preds[0][..pred_w * pred_h];
        let mut work = Work { inter: &mut inter[..], edge8: &mut edge8[..], edge16: &mut edge16[..] };
        let filter = overlap.cand.interp_filter();
        if block_inter(way, &plan, pred_w, pred_h, filter, call.rnd, call.bias, false, &mut work, obmc_pred).is_none() {
            return;
        }
        let mask = get_obmc_mask(if overlap.pass == 0 { pred_h } else { pred_w });
        for (i, line) in obmc_pred.chunks_exact(pred_w).enumerate() {
            let row = dst.row_mut(overlap.pred_x, overlap.pred_y + i, pred_w);
            if overlap.pass == 0 {
                blend_over(way, line, &[mask[i]; MAX_SIZE][..pred_w], 0, call.bias, max, row);
            } else {
                blend_over(way, line, mask, 0, call.bias, max, row);
            }
        }
    });
}

/// 7.11.3.1. Writes the prediction for the block of `w` times `h` pixels with
/// its upper left corner at (`base_x`, `base_y`) in the plane `plane`, with the vectors
/// at (`cand_row`, `cand_col`): one call for each predict_inter in
/// compute_prediction.
///
/// `cur` is the picture being decoded. The intra prediction must already be there when
/// the block is inter-intra, and intrabc reads from there: only the block that the vector
/// points to, plus a row or column when the position is half a pixel. The block
/// written must fit in the plane and be at most 128 pixels in each dimension;
/// otherwise nothing is written. The block's plane 0 must come before its planes 1 and 2
/// (see `InterScratch`).
#[allow(clippy::too_many_arguments)]
pub fn predict_inter<P: Pixel>(
    f: &InterFrame<'_, P>,
    b: &InterBlock,
    s: &mut InterScratch,
    cur: &mut [PlaneMut<'_, P>; 3],
    plane: usize,
    base_x: usize,
    base_y: usize,
    w: usize,
    h: usize,
    cand_row: usize,
    cand_col: usize,
) {
    predict_inter_at(Way::now(), f, b, s, cur, plane, base_x, base_y, w, h, cand_row, cand_col);
}

/// The vast majority of blocks: one or two unscaled references, two of them with
/// equal weight, and neither warping, OBMC nor inter-intra. Does the same thing
/// as `predict_inter_at` with less to ask about, or says no without
/// having done anything.
#[allow(clippy::too_many_arguments)]
#[inline]
fn predict_simple<P: Pixel>(
    way: Way,
    f: &InterFrame<'_, P>,
    b: &InterBlock,
    s: &mut InterScratch,
    cur: &mut [PlaneMut<'_, P>; 3],
    plane: usize,
    (x, y): (usize, usize),
    (w, h): (usize, usize),
    (cand_row, cand_col): (usize, usize),
) -> bool {
    if plane > 2 || !motion::sweeps(way, w, h) || w > MAX_SIZE || h > MAX_SIZE || x > 1 << 17 || y > 1 << 17 {
        return false;
    }
    if b.use_intrabc || b.is_inter_intra || b.motion_mode != SIMPLE || cand_row >= f.mi.rows() || cand_col >= f.mi.cols() {
        return false;
    }
    let dst = &mut cur[plane];
    let mi = f.mi.at(cand_row, cand_col);
    let compound = mi.ref_frame[1] > INTRA_FRAME;
    if x + w > dst.width() || y + h > dst.height() || (compound && b.compound_type != COMPOUND_AVERAGE) {
        return false;
    }
    let (sub_x, sub_y) = if plane > 0 { (u32::from(f.subsampling_x.min(1)), u32::from(f.subsampling_y.min(1))) } else { (0, 0) };
    // The source and position for one of the references.
    let find = |list: usize| {
        let ref_frame = mi.ref_frame[list];
        let src = reference(f, ref_frame, plane)?;
        let global = (b.y_mode == GLOBALMV || b.y_mode == GLOBAL_GLOBALMV) && f.gm_type[ref_frame as usize] > TRANSLATION;
        let plain = src.x_scale == NO_SCALE && src.y_scale == NO_SCALE && !global;
        plain.then(|| (src, unscaled_start(x, y, mi.mv[list], sub_x, sub_y)))
    };
    let whole = |src: &Source<'_, P>, at: (i32, i32)| {
        let (x0, y0) = (at.0 >> SCALE_SUBPEL_BITS, at.1 >> SCALE_SUBPEL_BITS);
        let phases = ((at.0 | at.1) >> PHASE_SHIFT) & SUBPEL_MASK;
        let inside = phases == 0 && x0 >= 0 && y0 >= 0 && x0 + w as i32 - 1 <= src.last_x && y0 + h as i32 - 1 <= src.last_y;
        inside.then_some((x0 as usize, y0 as usize))
    };
    let filters = (filter_index(mi.interp_filter()[1], w), filter_index(mi.interp_filter()[0], h));
    let bit_depth = if P::BYTES == 1 { 8 } else { u32::from(f.bit_depth).clamp(8, 12) };
    let max = (1 << bit_depth) - 1;
    let rnd = rounding_variables(bit_depth, compound);
    let Some((src, at)) = find(0) else { return false };
    if !compound {
        if let Some((x0, y0)) = whole(src, at) {
            motion::copy(&src.plane, x0, y0, dst, x, y, w, h);
            return true;
        }
        let mut work = Work { inter: &mut s.inter[..], edge8: &mut s.edge8[..], edge16: &mut s.edge16[..] };
        motion::sweep(way, src, at, (w, h), filters, rnd, 0, &mut work, motion::To::Pixels(dst, x, y, max));
        return true;
    }
    let Some((src1, at1)) = find(1) else { return false };
    if let (Some(from0), Some(from1)) = (whole(src, at), whole(src1, at1)) {
        put_average_pixels(way, &src.plane, from0, &src1.plane, from1, w, h, dst, x, y, max);
        return true;
    }
    let pred = &mut s.preds[0][..w * h];
    let mut work = Work { inter: &mut s.inter[..], edge8: &mut s.edge8[..], edge16: &mut s.edge16[..] };
    motion::sweep(way, src, at, (w, h), filters, rnd, PRED_BIAS, &mut work, motion::To::Words(pred));
    motion::sweep(way, src1, at1, (w, h), filters, rnd, PRED_BIAS, &mut work, motion::To::Mean(pred, dst, x, y, max));
    true
}

/// `predict_inter` with the path given, so that the tests can take both.
#[allow(clippy::too_many_arguments)]
fn predict_inter_at<P: Pixel>(
    way: Way,
    f: &InterFrame<'_, P>,
    b: &InterBlock,
    s: &mut InterScratch,
    cur: &mut [PlaneMut<'_, P>; 3],
    plane: usize,
    base_x: usize,
    base_y: usize,
    w: usize,
    h: usize,
    cand_row: usize,
    cand_col: usize,
) {
    if predict_simple(way, f, b, s, cur, plane, (base_x, base_y), (w, h), (cand_row, cand_col)) {
        return;
    }
    let Some(call) = Call::new(f, b, plane, base_x, base_y, w, h, cand_row, cand_col) else { return };
    let dst = &mut cur[plane];
    if base_x + w > dst.width() || base_y + h > dst.height() {
        return;
    }
    let (sub_x, sub_y, rnd, bias) = (call.sub_x, call.sub_y, call.rnd, call.bias);
    let max = call.max();
    let area = w * h;

    if plane == 0 && b.motion_mode == LOCALWARP {
        s.local_warp = local_warp(f, b);
    }

    // Steps 4 to 11: where and how each reference is to be read.
    let simple = !call.is_compound && !call.is_inter_intra;
    let own = if b.use_intrabc { Some(dst.as_ref()) } else { None };
    let lists = 1 + usize::from(call.is_compound);
    let first = plan_reference(f, b, s.local_warp, own, &call, 0);
    let second = if call.is_compound { plan_reference(f, b, s.local_warp, own, &call, 1) } else { None };
    let corner = |plan: &RefPlan<'_, P>| ((plan.start_x >> SCALE_SUBPEL_BITS) as usize, (plan.start_y >> SCALE_SUBPEL_BITS) as usize);

    if simple
        && !b.use_intrabc
        && let Some(plan) = &first
        && plan.whole_samples(w, h)
    {
        // The most common case: whole pixels from a single picture. The copy
        // is not clipped with Clip1; the reference is already within the bit depth.
        let (x0, y0) = corner(plan);
        motion::copy(&plan.src.plane, x0, y0, dst, base_x, base_y, w, h);
        if call.obmc {
            overlapped_motion_compensation(way, f, b, s, dst, &call);
        }
        return;
    }
    if call.is_compound
        && call.compound_type == COMPOUND_AVERAGE
        && let (Some(plan0), Some(plan1)) = (&first, &second)
        && plan0.whole_samples(w, h)
        && plan1.whole_samples(w, h)
    {
        // Almost as common: two pictures, both on whole pixels.
        put_average_pixels(way, &plan0.src.plane, corner(plan0), &plan1.src.plane, corner(plan1), w, h, dst, base_x, base_y, max);
        if call.obmc {
            overlapped_motion_compensation(way, f, b, s, dst, &call);
        }
        return;
    }

    // Straight to the picture when nothing more is to be done with the prediction: a single
    // reference, or the second of two when they are to be weighted equally.
    // (With intrabc the source can overlap the block being written in a broken stream.)
    let direct = motion::sweeps(way, w, h) && !b.use_intrabc && !call.is_inter_intra && (!call.is_compound || call.compound_type == COMPOUND_AVERAGE);
    let last = if call.is_compound { &second } else { &first };
    let direct = direct && last.as_ref().is_some_and(|plan| plan.warp.is_none() && plan.unit_step());

    // Steps 12 to 14: a prediction for each reference.
    let mut pending = 0;
    for (ref_list, plan) in [&first, &second].into_iter().take(lists).enumerate() {
        if direct && ref_list + 1 == lists && let Some(plan) = plan {
            let mut work = Work { inter: &mut s.inter[..], edge8: &mut s.edge8[..], edge16: &mut s.edge16[..] };
            let filters = (filter_index(call.interp_filter[1], w), filter_index(call.interp_filter[0], h));
            let to = if call.is_compound {
                motion::To::Mean(&s.preds[0][..area], dst, base_x, base_y, max)
            } else {
                motion::To::Pixels(dst, base_x, base_y, max)
            };
            motion::sweep(way, &plan.src, (plan.start_x, plan.start_y), (w, h), filters, rnd, bias, &mut work, to);
            if call.obmc {
                overlapped_motion_compensation(way, f, b, s, dst, &call);
            }
            return;
        }
        let pred = &mut s.preds[ref_list][..area];
        let Some(plan) = plan else {
            pred.fill(call.missing());
            continue;
        };
        if let Some(warp) = &plan.warp {
            let (last_x, last_y) = (plan.src.last_x, plan.src.last_y);
            let (x, y) = (base_x as i32, base_y as i32);
            let (round0, round1) = (rnd.round0, rnd.round1);
            warp_block(way, &plan.src.plane, last_x, last_y, &warp.params, &warp.shear, sub_x, sub_y, x, y, w, h, round0, round1, bias, pred);
        } else {
            let mut work = Work { inter: &mut s.inter[..], edge8: &mut s.edge8[..], edge16: &mut s.edge16[..] };
            match block_inter(way, plan, w, h, call.interp_filter, rnd, bias, simple, &mut work, pred) {
                Some(shift) => pending = shift,
                None => pred.fill(call.missing()),
            }
        }
    }

    let (compound_type, wedge_sign) = (call.compound_type, call.wedge_sign);
    let pred0 = &s.preds[0][..area];
    let pred1 = &s.preds[1][..area];
    if simple {
        put_clip(way, pred0, w, h, pending, dst, base_x, base_y, max);
    } else if compound_type == COMPOUND_AVERAGE {
        put_weighted(way, pred0, pred1, w, h, (1, 1), 1 + rnd.post, bias, dst, base_x, base_y, max);
    } else if compound_type == COMPOUND_DISTANCE {
        let weights = distance_weights(f, call.mi.ref_frame);
        put_weighted(way, pred0, pred1, w, h, weights, 4 + rnd.post, bias, dst, base_x, base_y, max);
    } else {
        // The mask (7.11.3.11 to 7.11.3.13) and the blending (7.11.3.14).
        let source = match compound_type {
            COMPOUND_WEDGE => match wedge_mask(b.mi_size, wedge_sign, b.wedge_index) {
                Some(data) => {
                    let bsize = usize::from(b.mi_size);
                    let mask_w = MI_SIZE * usize::from(NUM_4X4_BLOCKS_WIDE[bsize]);
                    MaskSource::Luma { data, w: mask_w, h: MI_SIZE * usize::from(NUM_4X4_BLOCKS_HIGH[bsize]) }
                }
                None => MaskSource::Even,
            },
            COMPOUND_INTRA => MaskSource::Intra(b.interintra_mode),
            COMPOUND_DIFFWTD => {
                if plane == 0 {
                    let round = (call.bit_depth - 8) + rnd.post;
                    difference_mask(way, pred0, pred1, &mut s.mask[..area], round, b.mask_type != 0);
                    s.mask_w = w;
                    s.mask_h = h;
                }
                MaskSource::Luma { data: &s.mask, w: s.mask_w, h: s.mask_h }
            }
            _ => MaskSource::Even,
        };
        let direct = (sub_x == 0 && sub_y == 0) || (call.is_inter_intra && !b.wedge_interintra);
        let mut mask = [0u8; MAX_SIZE];
        let mask = &mut mask[..w];
        let shift = 6 + rnd.post;
        for (r, (line0, line1)) in pred0.chunks_exact(w).zip(pred1.chunks_exact(w)).enumerate() {
            mask_row(way, &source, direct, sub_x, sub_y, r, h, mask);
            let row = dst.row_mut(base_x, base_y + r, w);
            if call.is_inter_intra {
                blend_over(way, line0, mask, rnd.post, bias, max, row);
            } else {
                blend_two(way, line0, line1, mask, shift, bias, max, row);
            }
        }
    }

    if call.obmc {
        overlapped_motion_compensation(way, f, b, s, dst, &call);
    }
}

/// Which rows in the references a call of `predict_inter` with the same
/// arguments reads: for each of the seven references (the same places as in
/// `Sources::new`) the lowest row in the reference's plane `plane`, or
/// `None` when nothing is read from it. The rows above can be read too.
///
/// Computes LocalWarpParams when `plane` is 0, just like `predict_inter`, so
/// the order between the planes is the same: plane 0 first.
#[allow(clippy::too_many_arguments)]
pub fn inter_rows_needed<P: Pixel>(
    f: &InterFrame<'_, P>,
    b: &InterBlock,
    s: &mut InterScratch,
    plane: usize,
    base_x: usize,
    base_y: usize,
    w: usize,
    h: usize,
    cand_row: usize,
    cand_col: usize,
) -> [Option<usize>; REFS_PER_FRAME] {
    let mut rows = [None; REFS_PER_FRAME];
    let Some(call) = Call::new(f, b, plane, base_x, base_y, w, h, cand_row, cand_col) else { return rows };
    if plane == 0 && b.motion_mode == LOCALWARP {
        s.local_warp = local_warp(f, b);
    }
    let mut need = |ref_frame: i8, row: usize| {
        let slot = &mut rows[(ref_frame - LAST_FRAME) as usize];
        *slot = Some(slot.map_or(row, |old: usize| old.max(row)));
    };
    if !b.use_intrabc {
        for ref_list in 0..1 + usize::from(call.is_compound) {
            if let Some(plan) = plan_reference(f, b, s.local_warp, None, &call, ref_list) {
                need(call.mi.ref_frame[ref_list], plan.last_row(base_x, base_y, w, h, call.sub_x, call.sub_y));
            }
        }
    }
    if call.obmc {
        for_each_overlap(f, b, &call, |overlap| {
            if !overlap_fits(&call, overlap) {
                return;
            }
            if let Some(plan) = plan_overlap(f, &call, overlap) {
                let row = plan.last_row(overlap.pred_x, overlap.pred_y, overlap.pred_w, overlap.pred_h, call.sub_x, call.sub_y);
                need(overlap.cand.ref_frame[0], row);
            }
        });
    }
    rows
}

#[cfg(test)]
mod tests {
    use super::super::types::{MI_INTER, pair};
    use super::super::warp::block_warp;
    use super::*;

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u32 {
            self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (self.0 >> 33) as u32
        }

        fn range(&mut self, lo: i32, hi: i32) -> i32 {
            lo + (self.next() % (hi - lo + 1) as u32) as i32
        }

        fn pick<T: Copy>(&mut self, items: &[T]) -> T {
            items[self.next() as usize % items.len()]
        }

        /// Any number in 32 bits.
        fn any(&mut self) -> i32 {
            ((self.next() << 16) ^ self.next()) as i32
        }
    }

    /// A picture with three planes, the chroma planes subsampled as (sub_x, sub_y) says.
    #[derive(Clone)]
    struct Picture<P: Pixel> {
        data: [Vec<P>; 3],
        width: [usize; 3],
        height: [usize; 3],
    }

    impl<P: Pixel> Picture<P> {
        fn new(width: usize, height: usize, sub: (u8, u8)) -> Self {
            let (sx, sy) = (usize::from(sub.0), usize::from(sub.1));
            let width = [width, (width + sx) >> sx, (width + sx) >> sx];
            let height = [height, (height + sy) >> sy, (height + sy) >> sy];
            let data = std::array::from_fn(|p| vec![P::default(); width[p] * height[p]]);
            Self { data, width, height }
        }

        fn random(width: usize, height: usize, sub: (u8, u8), bits: u8, rng: &mut Rng) -> Self {
            let mut picture = Self::new(width, height, sub);
            for plane in &mut picture.data {
                for value in plane.iter_mut() {
                    *value = P::from_i32((rng.next() & ((1 << bits) - 1)) as i32);
                }
            }
            picture
        }

        fn flat(width: usize, height: usize, sub: (u8, u8), values: [i32; 3]) -> Self {
            let mut picture = Self::new(width, height, sub);
            for (plane, value) in picture.data.iter_mut().zip(values) {
                plane.fill(P::from_i32(value));
            }
            picture
        }

        fn refs(&self) -> [PlaneRef<'_, P>; 3] {
            std::array::from_fn(|p| PlaneRef::from_slice(&self.data[p], self.width[p], self.width[p], self.height[p]))
        }

        fn muts(&mut self) -> [PlaneMut<'_, P>; 3] {
            let (width, height) = (self.width, self.height);
            let [a, b, c] = &mut self.data;
            [
                PlaneMut::from_slice(a, width[0], width[0], height[0]),
                PlaneMut::from_slice(b, width[1], width[1], height[1]),
                PlaneMut::from_slice(c, width[2], width[2], height[2]),
            ]
        }

        fn get(&self, plane: usize, x: usize, y: usize) -> i32 {
            self.data[plane][y * self.width[plane] + x].to_i32()
        }

        fn set(&mut self, plane: usize, x: usize, y: usize, value: i32) {
            self.data[plane][y * self.width[plane] + x] = P::from_i32(value);
        }

        /// The whole plane as numbers.
        fn plane(&self, plane: usize) -> Vec<i32> {
            self.data[plane].iter().map(|v| v.to_i32()).collect()
        }

        /// Fills the planes with random values.
        fn noise(&mut self, bits: u8, rng: &mut Rng) {
            for plane in &mut self.data {
                for value in plane.iter_mut() {
                    *value = P::from_i32((rng.next() & ((1 << bits) - 1)) as i32);
                }
            }
        }

        /// The pixel closest to (x, y) among those up to and including `last`.
        fn clamped_to(&self, plane: usize, x: i64, y: i64, last: (i64, i64)) -> i32 {
            self.get(plane, x.clamp(0, last.0) as usize, y.clamp(0, last.1) as usize)
        }

        /// The block with its corner at `at`, where everything outside `last` is the edge extended.
        fn block_clamped(&self, plane: usize, at: (i64, i64), size: Pair, last: (i64, i64)) -> Vec<i32> {
            let mut out = Vec::with_capacity(size.0 * size.1);
            for y in 0..size.1 {
                for x in 0..size.0 {
                    out.push(self.clamped_to(plane, at.0 + x as i64, at.1 + y as i64, last));
                }
            }
            out
        }

        /// The last pixel of the plane.
        fn last(&self, plane: usize) -> (i64, i64) {
            (self.width[plane] as i64 - 1, self.height[plane] as i64 - 1)
        }

        /// The pixel closest to (x, y) in the plane.
        fn clamped(&self, plane: usize, x: i64, y: i64) -> i32 {
            let x = x.clamp(0, self.width[plane] as i64 - 1) as usize;
            let y = y.clamp(0, self.height[plane] as i64 - 1) as usize;
            self.get(plane, x, y)
        }

        fn as_ref(&self) -> InterRef<'_, P> {
            InterRef { planes: self.refs(), upscaled_width: self.width[0], frame_height: self.height[0] }
        }
    }

    /// Two numbers that belong together: (x, y), (width, height) or (row, column).
    type Pair = (usize, usize);
    /// What `inter_rows_needed` gives.
    type Rows = [Option<usize>; REFS_PER_FRAME];
    /// A call of predict_inter: position, dimensions and candidate.
    type Piece = (Pair, Pair, Pair);

    /// What applies to the whole picture, except the planes and the grid.
    #[derive(Clone, Copy)]
    struct Settings {
        mi_rows: usize,
        mi_cols: usize,
        width: usize,
        height: usize,
        bit_depth: u8,
        sub: (u8, u8),
        force_integer_mv: bool,
        gm_type: [u8; 8],
        gm_params: [[i32; 6]; 8],
        order_hint: i32,
        order_hints: [i32; 8],
    }

    /// A picture to predict in, with its references and its grid.
    struct Scene<P: Pixel> {
        /// Place `i` is the reference LAST_FRAME + i.
        refs: Vec<Option<Picture<P>>>,
        cur: Picture<P>,
        mi: Vec<Mi>,
        set: Settings,
    }

    /// The settings are reached directly, as `scene.gm_type`.
    impl<P: Pixel> std::ops::Deref for Scene<P> {
        type Target = Settings;

        fn deref(&self) -> &Settings {
            &self.set
        }
    }

    impl<P: Pixel> std::ops::DerefMut for Scene<P> {
        fn deref_mut(&mut self) -> &mut Settings {
            &mut self.set
        }
    }

    impl<P: Pixel> Scene<P> {
        /// A picture of `width` times `height` luma pixels. The planes in `cur` are
        /// rounded up to whole superblocks of 128.
        fn new(width: usize, height: usize, bit_depth: u8, sub: (u8, u8)) -> Self {
            let mi_cols = 2 * ((width + 7) >> 3);
            let mi_rows = 2 * ((height + 7) >> 3);
            let mut identity = [[0; 6]; 8];
            for params in &mut identity {
                params[2] = 1 << WARPEDMODEL_PREC_BITS;
                params[5] = 1 << WARPEDMODEL_PREC_BITS;
            }
            let set = Settings {
                mi_rows,
                mi_cols,
                width,
                height,
                bit_depth,
                sub,
                force_integer_mv: false,
                gm_type: [IDENTITY; 8],
                gm_params: identity,
                order_hint: 0,
                order_hints: [0; 8],
            };
            let cur = Picture::new(width.next_multiple_of(128), height.next_multiple_of(128), sub);
            Self { refs: Vec::new(), cur, mi: vec![Mi::default(); mi_rows * mi_cols], set }
        }

        fn mi_at(&mut self, row: usize, col: usize) -> &mut Mi {
            let at = row * self.mi_cols + col;
            &mut self.mi[at]
        }

        /// Writes the block's data in the grid, as decode_block does.
        fn set_block(&mut self, row: usize, col: usize, bsize: u8, value: Mi) {
            let w4 = usize::from(NUM_4X4_BLOCKS_WIDE[usize::from(bsize)]);
            let h4 = usize::from(NUM_4X4_BLOCKS_HIGH[usize::from(bsize)]);
            for r in row..(row + h4).min(self.mi_rows) {
                for c in col..(col + w4).min(self.mi_cols) {
                    *self.mi_at(r, c) = Mi { mi_size: bsize, ..value };
                }
            }
        }

        /// Predicts with the plain path in a copy of the picture and then
        /// with the best one in the picture itself: they must give the same picture.
        fn predict(&mut self, b: &InterBlock, s: &mut InterScratch, plane: usize, at: Pair, size: Pair, cand: Pair) {
            let Self { refs, cur, mi, set } = self;
            let f = frame_of(refs, mi, set);
            let mut plain = cur.clone();
            predict_inter_at(Way::PLAIN, &f, b, s, &mut plain.muts(), plane, at.0, at.1, size.0, size.1, cand.0, cand.1);
            predict_inter(&f, b, s, &mut cur.muts(), plane, at.0, at.1, size.0, size.1, cand.0, cand.1);
            assert!(plain.data == cur.data, "den enkla vägen och den bästa ger olika bilder: plan {plane} {at:?} {size:?}");
        }

        fn frame(&self) -> InterFrame<'_, P> {
            frame_of(&self.refs, &self.mi, &self.set)
        }

        fn rows_needed(&self, b: &InterBlock, s: &mut InterScratch, plane: usize, at: Pair, size: Pair, cand: Pair) -> Rows {
            inter_rows_needed(&self.frame(), b, s, plane, at.0, at.1, size.0, size.1, cand.0, cand.1)
        }

        /// The plane's subsampling.
        fn subs(&self, plane: usize) -> (u32, u32) {
            if plane > 0 { (u32::from(self.sub.0), u32::from(self.sub.1)) } else { (0, 0) }
        }

        fn mi_get(&self, row: usize, col: usize) -> Mi {
            self.mi[row * self.mi_cols + col]
        }

        /// The block from the decoded picture, row by row.
        fn block(&self, plane: usize, at: Pair, size: Pair) -> Vec<i32> {
            let mut out = Vec::with_capacity(size.0 * size.1);
            for y in at.1..at.1 + size.1 {
                for x in at.0..at.0 + size.0 {
                    out.push(self.cur.get(plane, x, y));
                }
            }
            out
        }

        /// The plane's dimensions for a block: (x, y) and (w, h) in the plane.
        fn plane_block(&self, plane: usize, mi_row: usize, mi_col: usize, bsize: u8) -> (Pair, Pair) {
            let (sx, sy) = self.subs(plane);
            let (bw, bh) = luma_size(bsize);
            (((mi_col >> sx) * 4, (mi_row >> sy) * 4), (bw >> sx, bh >> sy))
        }
    }

    /// The block's width and height in luma pixels.
    fn luma_size(bsize: u8) -> Pair {
        let bsize = usize::from(bsize);
        (4 * usize::from(NUM_4X4_BLOCKS_WIDE[bsize]), 4 * usize::from(NUM_4X4_BLOCKS_HIGH[bsize]))
    }

    fn only_reference<P: Pixel>(first: InterRef<'_, P>, width: usize, height: usize) -> Sources<'_, P> {
        let mut refs = [None; REFS_PER_FRAME];
        refs[0] = Some(first);
        Sources::new(&refs, (width, height), (1, 1))
    }

    fn frame_of<'a, P: Pixel>(refs: &'a [Option<Picture<P>>], mi: &'a [Mi], set: &Settings) -> InterFrame<'a, P> {
        InterFrame {
            sources: Sources::new(&std::array::from_fn(|i| refs.get(i).and_then(|r| r.as_ref()).map(Picture::as_ref)), (set.width, set.height), set.sub),
            mi: MiView::from_slice(mi, set.mi_cols, set.mi_rows, set.mi_cols),
            frame_width: set.width,
            frame_height: set.height,
            mi_rows: set.mi_rows,
            mi_cols: set.mi_cols,
            bit_depth: set.bit_depth,
            subsampling_x: set.sub.0,
            subsampling_y: set.sub.1,
            force_integer_mv: set.force_integer_mv,
            gm_type: set.gm_type,
            gm_params: set.gm_params,
            enable_order_hint: true,
            order_hint_bits: 7,
            order_hint: set.order_hint,
            order_hints: set.order_hints,
        }
    }

    fn inter_mi(ref_frame: [i8; 2], mv: [Mv; 2], interp_filter: [u8; 2]) -> Mi {
        Mi { ref_frame, mv, either: pair(interp_filter), y_mode: NEWMV, flags: MI_INTER, ..Mi::default() }
    }

    /// What intrabc saves for the block: no reference, and BILINEAR.
    fn intrabc_mi(mv: Mv) -> Mi {
        let bilinear = [BILINEAR, BILINEAR];
        Mi { ref_frame: [INTRA_FRAME, NONE], mv: [mv, [0, 0]], either: pair(bilinear), flags: MI_INTER, ..Mi::default() }
    }

    const THREE_REFS: [i8; 3] = [LAST_FRAME, LAST2_FRAME, LAST3_FRAME];

    /// A vector with any numbers at all.
    fn wild_mv(rng: &mut Rng) -> Mv {
        [rng.next() as i16, rng.next() as i16]
    }

    fn random_filters(rng: &mut Rng) -> [u8; 2] {
        [rng.range(0, 3) as u8, rng.range(0, 3) as u8]
    }

    fn random_mvs(rng: &mut Rng) -> [Mv; 2] {
        [random_mv(rng), random_mv(rng)]
    }

    /// A block with one reference among `refs`, with a random vector and filter.
    fn random_single(rng: &mut Rng, refs: &[i8]) -> Mi {
        inter_mi([rng.pick(refs), NONE], [random_mv(rng), [0, 0]], random_filters(rng))
    }

    /// A mapping close to the identity: translation up to `shift` pixels
    /// and the other numbers up to `spread` from the identity's.
    fn random_model(rng: &mut Rng, shift: i32, spread: i32) -> [i32; 6] {
        let mut part = |limit: i32| rng.range(-limit, limit);
        [part(shift << 16), part(shift << 16), ONE + part(spread), part(spread), part(spread), ONE + part(spread)]
    }

    /// Clip1 for the whole block.
    fn clipped(values: Vec<i32>, max: i32) -> Vec<i32> {
        values.into_iter().map(|v| v.clamp(0, max)).collect()
    }

    fn block(mi_row: usize, mi_col: usize, mi_size: u8) -> InterBlock {
        InterBlock { mi_row, mi_col, mi_size, y_mode: NEWMV, ..InterBlock::default() }
    }

    /// 7.11.3.4 straight from the text, pixel by pixel, to compare with.
    /// `interp` is InterpFilters, vertical and horizontal.
    #[allow(clippy::too_many_arguments)]
    fn block_efter_texten<P: Pixel>(
        picture: &Picture<P>,
        plane: usize,
        last: (i64, i64),
        x: i64,
        y: i64,
        step: (i64, i64),
        w: usize,
        h: usize,
        interp: [u8; 2],
        rnd: Rounding,
    ) -> Vec<i32> {
        let round2 = |v: i64, n: u32| if n == 0 { v } else { (v + (1 << (n - 1))) >> n };
        let small = |filter: u8, size: usize| -> usize {
            if size <= 4 {
                if filter == EIGHTTAP || filter == EIGHTTAP_SHARP {
                    return 4;
                } else if filter == EIGHTTAP_SMOOTH {
                    return 5;
                }
            }
            usize::from(filter)
        };
        let intermediate_height = ((((h as i64 - 1) * step.1 + (1 << SCALE_SUBPEL_BITS) - 1) >> SCALE_SUBPEL_BITS) + 8) as usize;
        let mut intermediate = vec![vec![0i64; w]; intermediate_height];
        let interp_filter = small(interp[1], w);
        for (r, line) in intermediate.iter_mut().enumerate() {
            for (c, out) in line.iter_mut().enumerate() {
                let mut s = 0;
                let p = x + step.0 * c as i64;
                for t in 0..8 {
                    let yy = ((y >> 10) + r as i64 - 3).clamp(0, last.1);
                    let xx = ((p >> 10) + t - 3).clamp(0, last.0);
                    s += i64::from(SUBPEL_FILTERS[interp_filter][((p >> 6) & 15) as usize][t as usize])
                        * i64::from(picture.get(plane, xx as usize, yy as usize));
                }
                *out = round2(s, rnd.round0);
            }
        }
        let interp_filter = small(interp[0], h);
        let mut pred = vec![0i32; w * h];
        for r in 0..h {
            for c in 0..w {
                let mut s = 0;
                let p = (y & 1023) + step.1 * r as i64;
                for t in 0..8 {
                    let tap = i64::from(SUBPEL_FILTERS[interp_filter][((p >> 6) & 15) as usize][t]);
                    s += tap * intermediate[(p >> 10) as usize + t][c];
                }
                pred[r * w + c] = round2(s, rnd.round1) as i32;
            }
        }
        pred
    }

    /// 7.11.3.3 straight from the text.
    fn skalning_efter_texten(
        x: i64,
        y: i64,
        mv: Mv,
        sub: (u32, u32),
        ref_size: (i64, i64),
        frame_size: (i64, i64),
    ) -> (i64, i64, i64, i64) {
        let round2_signed = |v: i64, n: u32| if v >= 0 { (v + (1 << (n - 1))) >> n } else { -((-v + (1 << (n - 1))) >> n) };
        let x_scale = ((ref_size.0 << 14) + frame_size.0 / 2) / frame_size.0;
        let y_scale = ((ref_size.1 << 14) + frame_size.1 / 2) / frame_size.1;
        let half_sample = 1 << 3;
        let orig_x = (x << 4) + ((2 * i64::from(mv[1])) >> sub.0) + half_sample;
        let orig_y = (y << 4) + ((2 * i64::from(mv[0])) >> sub.1) + half_sample;
        let base_x = orig_x * x_scale - (half_sample << 14);
        let base_y = orig_y * y_scale - (half_sample << 14);
        let off = (1 << 6) / 2;
        (round2_signed(base_x, 8) + off, round2_signed(base_y, 8) + off, round2_signed(x_scale, 4), round2_signed(y_scale, 4))
    }

    const ALL_SUBSAMPLING: [(u8, u8); 3] = [(1, 1), (1, 0), (0, 0)];

    #[test]
    fn avrundningen_for_alla_bitdjup() {
        assert_eq!(rounding_variables(8, false), Rounding { round0: 3, round1: 11, post: 0 });
        assert_eq!(rounding_variables(8, true), Rounding { round0: 3, round1: 7, post: 4 });
        assert_eq!(rounding_variables(10, false), Rounding { round0: 3, round1: 11, post: 0 });
        assert_eq!(rounding_variables(10, true), Rounding { round0: 3, round1: 7, post: 4 });
        assert_eq!(rounding_variables(12, false), Rounding { round0: 5, round1: 9, post: 0 });
        assert_eq!(rounding_variables(12, true), Rounding { round0: 5, round1: 7, post: 2 });
    }

    /// The result of the horizontal filter fits in 16 bits for all bit depths, and
    /// what the fast path assumes about the table is right.
    #[test]
    fn mellanresultatet_ryms_i_16_bitar() {
        let mut most = 0;
        let mut least = 0;
        for kind in &SUBPEL_FILTERS {
            assert_eq!(kind[0], [0, 0, 0, 128, 0, 0, 0, 0]);
            for filter in kind {
                assert_eq!(filter.iter().map(|&v| i32::from(v)).sum::<i32>(), 128);
                most = most.max(filter.iter().filter(|&&v| v > 0).map(|&v| i32::from(v)).sum::<i32>());
                least = least.min(filter.iter().filter(|&&v| v < 0).map(|&v| i32::from(v)).sum::<i32>());
            }
        }
        for bit_depth in [8, 10, 12] {
            let max = (1 << bit_depth) - 1;
            for compound in [false, true] {
                let rnd = rounding_variables(bit_depth, compound);
                let high = round2(most * max, rnd.round0);
                let low = round2(least * max, rnd.round0);
                assert!(high <= i32::from(i16::MAX) && low >= i32::from(i16::MIN), "{bit_depth} bitar: {low} till {high}");
                // Without a filter: the pixel times 128, rounded.
                assert!(max << (7 - rnd.round0) <= i32::from(i16::MAX));
                // The vertical filter fits in 32 bits with a good margin.
                assert!(i64::from(most - least) * i64::from(high.max(-low)) < 1 << 30);
            }
        }
    }

    /// What is in the working memory fits in 16 bits for all bit depths: preds[]
    /// minus `PRED_BIAS` with two references, and preds[] as it is with one. This
    /// applies to the filters here and to those that warp, and the sums in the vertical
    /// step fit in 32 bits.
    #[test]
    fn forutsagelsen_ryms_i_16_bitar() {
        // The largest sum of positive taps and the smallest of negative ones.
        let span = |filters: &mut dyn Iterator<Item = [i32; 8]>| {
            filters.fold((0, 0), |(most, least), f| {
                let positive: i32 = f.iter().filter(|&&v| v > 0).sum();
                let negative: i32 = f.iter().filter(|&&v| v < 0).sum();
                (most.max(positive), least.min(negative))
            })
        };
        let subpel = span(&mut SUBPEL_FILTERS.iter().flatten().map(|f| f.map(i32::from)));
        let warped = span(&mut WARPED_FILTERS.iter().map(|f| f.map(i32::from)));
        assert_eq!((subpel, warped), ((184, -56), (175, -47)));
        let fits = |low: i32, high: i32| low >= i32::from(i16::MIN) && high <= i32::from(i16::MAX);
        for (most, least) in [subpel, warped] {
            for bit_depth in [8, 10, 12] {
                let max = (1 << bit_depth) - 1;
                for compound in [false, true] {
                    let rnd = rounding_variables(bit_depth, compound);
                    let bias = if compound { PRED_BIAS } else { 0 };
                    // Horizontally, and then vertically over it: the rows can
                    // alternate between the highest and the lowest.
                    let (high0, low0) = (round2(most * max, rnd.round0), round2(least * max, rnd.round0));
                    assert!(fits(low0, high0));
                    let (top, bottom) = (most * high0 + least * low0, most * low0 + least * high0);
                    assert!(top < 1 << 30 && bottom > -(1 << 30));
                    let (high, low) = (round2(top, rnd.round1), round2(bottom, rnd.round1));
                    assert!(fits(low - bias, high - bias), "{bit_depth} bitar, två: {compound}: {low} till {high}");
                    // A lone horizontal filter before its last rounding,
                    // and a pure copy.
                    assert!(fits(low0 - bias, high0 - bias) && fits(-bias, (max << rnd.post) - bias));
                    // Eight bits: the sum of two predictions fits too, with
                    // and without what the average adds.
                    if bit_depth == 8 && compound {
                        let add = 2 * bias + (1 << rnd.post);
                        assert!(fits(2 * (low - bias), 2 * (high - bias)) && fits(2 * (low - bias) + add, 2 * (high - bias) + add));
                    }
                }
            }
        }
        // All taps are even: the handwritten kernels for eight bits compute
        // with half taps, and then the sum fits in 16 bits.
        assert!(SUBPEL_FILTERS.iter().flatten().flatten().all(|&v| v % 2 == 0));
        assert!(fits(subpel.1 / 2 * 255, subpel.0 / 2 * 255));
        // Narrow blocks and BILINEAR have only the four middle taps.
        for kind in &SUBPEL_FILTERS[3..] {
            assert!(kind.iter().all(|f| tap_pairs(f) == 2));
        }
    }

    /// preds[] as the text has them, from the numbers in the working memory.
    fn wide(pred: &[i16], bias: i32) -> Vec<i32> {
        pred.iter().map(|&v| i32::from(v) + bias).collect()
    }

    /// The luma plane as a source, read from zero to `last`, with the scale `scale`.
    fn source_of<P: Pixel>(picture: &Picture<P>, last: (i32, i32), scale: (i32, i32)) -> Source<'_, P> {
        let plane = picture.refs()[0];
        Source { plane, first_x: 0, first_y: 0, last_x: last.0, last_y: last.1, x_scale: scale.0, y_scale: scale.1 }
    }

    #[test]
    fn skalningen_for_hand() {
        let picture = Picture::<u8>::new(64, 64, (0, 0));
        let source = |x_scale, y_scale| source_of(&picture, (63, 63), (x_scale, y_scale));
        // Pictures of the same size: the position is the pixel plus the vector, in 1/1024, plus 32.
        let plan = RefPlan::new(source(NO_SCALE, NO_SCALE), 10, 20, [-5, 5], 0, 0);
        assert_eq!((plan.start_x, plan.start_y, plan.step_x, plan.step_y), (10912, 20 * 1024 - 640 + 32, 1024, 1024));
        // Chroma plane: the vector is halved, downward for negative numbers.
        let plan = RefPlan::new(source(NO_SCALE, NO_SCALE), 10, 20, [-5, 5], 1, 1);
        assert_eq!((plan.start_x, plan.start_y), (10 * 1024 + 5 * 64 + 32, 20 * 1024 - 5 * 64 + 32));
        // Reference twice as large: the middle of pixel 11.125 ends up at 22.25,
        // and the corner half a pixel before.
        let plan = RefPlan::new(source(2 * NO_SCALE, 2 * NO_SCALE), 10, 20, [0, 5], 0, 0);
        assert_eq!((plan.start_x, plan.step_x, plan.step_y), (22304, 2048, 2048));
        // Vertically without a vector: the middle of pixel 20.5 ends up at 41, the corner at 40.5.
        assert_eq!(plan.start_y, 40 * 1024 + 512 + 32);
    }

    #[test]
    fn skalningen_ar_som_texten() {
        let mut rng = Rng(11);
        let picture = Picture::<u8>::new(8, 8, (0, 0));
        for _ in 0..20000 {
            let frame = (rng.range(16, 4000) as i64, rng.range(16, 4000) as i64);
            let reference = if rng.next() % 3 == 0 {
                frame
            } else {
                // From a sixteenth to double, as the requirements in 7.11.3.3 say.
                let mut side = |frame: i64| rng.range((frame as i32 + 15) / 16, 2 * frame as i32) as i64;
                (side(frame.0), side(frame.1))
            };
            let sub = rng.pick(&[(0u32, 0u32), (1, 1), (1, 0)]);
            let (x, y) = (rng.range(0, 4200) as usize, rng.range(0, 4200) as usize);
            let mv: Mv = [rng.range(-(1 << 14), 1 << 14) as i16, rng.range(-(1 << 14), 1 << 14) as i16];
            let x_scale = scale_factor(reference.0 as usize, frame.0 as usize);
            let y_scale = scale_factor(reference.1 as usize, frame.1 as usize);
            let src = source_of(&picture, (7, 7), (x_scale, y_scale));
            let plan = RefPlan::new(src, x, y, mv, sub.0, sub.1);
            let want = skalning_efter_texten(x as i64, y as i64, mv, sub, reference, frame);
            assert_eq!((i64::from(plan.start_x), i64::from(plan.start_y), i64::from(plan.step_x), i64::from(plan.step_y)), want);
            assert!((64..=2048).contains(&plan.step_x) && (64..=2048).contains(&plan.step_y));
        }
        // The largest picture with the longest vector fits in 32 bits.
        let src = source_of(&picture, (7, 7), (2 * NO_SCALE, 2 * NO_SCALE));
        let plan = RefPlan::new(src, 1 << 17, 1 << 17, [i16::MAX, i16::MAX], 0, 0);
        let want = skalning_efter_texten(1 << 17, 1 << 17, [i16::MAX, i16::MAX], (0, 0), (2, 2), (1, 1));
        assert_eq!(i64::from(plan.start_x), want.0);
    }

    /// The fast path, the general path and the text give the same numbers, for
    /// random positions (also outside the picture), filters, dimensions and bit depths. The
    /// fast one is tested both plain and with the handwritten kernels.
    fn snabb_mot_allman<P: Pixel>(seed: u64, depths: &[u8]) {
        let mut rng = Rng(seed);
        let sizes = [2usize, 4, 8, 16, 32, 64, 128];
        let odd = [1usize, 3, 5, 6, 7, 9, 12, 15, 17, 24, 31, 33, 100, 127];
        let mut s = InterScratch::new();
        let mut other = vec![0i16; 128 * 128];
        for round in 0..1500 {
            let bits = depths[round % depths.len()];
            let (pw, ph) = (rng.range(1, 150) as usize, rng.range(1, 150) as usize);
            let picture = Picture::<P>::random(pw, ph, (0, 0), bits, &mut rng);
            // Every fifth time also the largest blocks, every seventh odd dimensions.
            let choice = if round % 7 == 0 {
                &odd[..]
            } else if round % 5 == 0 {
                &sizes[..]
            } else {
                &sizes[..5]
            };
            let (w, h) = (rng.pick(choice), rng.pick(choice));
            let last = (rng.range(0, pw as i32 - 1), rng.range(0, ph as i32 - 1));
            let src = source_of(&picture, last, (NO_SCALE, NO_SCALE));
            // Positions from far outside to far outside, often on whole pixels.
            let mut position = |size: usize| {
                let whole = rng.range(-(size as i32) - 20, 170);
                let part = if rng.next() % 4 == 0 { 0 } else { rng.range(0, 1023) };
                whole * 1024 + part
            };
            let (x, y) = (position(w), position(h));
            let interp = [rng.range(0, 3) as u8, rng.range(0, 3) as u8];
            let compound = rng.next() & 1 == 1;
            let rnd = rounding_variables(u32::from(bits), compound);
            let bias = if compound { PRED_BIAS } else { 0 };
            let filters = (filter_index(interp[1], w), filter_index(interp[0], h));
            let area = w * h;
            let what = format!("varv {round}: {bits} bitar {w}x{h} vid ({x}, {y}) filter {interp:?} två: {compound}");
            let InterScratch { preds, inter, edge8, edge16, .. } = &mut s;
            assert!(block_inter_general(&src, x, y, 1024, 1024, w, h, filters, rnd, bias, inter, &mut other[..area]));
            for way in Way::all() {
                for defer in [false, true] {
                    let pred = &mut preds[0][..area];
                    let mut work = Work { inter: &mut inter[..], edge8: &mut edge8[..], edge16: &mut edge16[..] };
                    let left = block_inter_fast(way, &src, x, y, w, h, filters, rnd, bias, defer, &mut work, pred);
                    assert!(left == 0 || (defer && bias == 0));
                    round_rows(pred, left, 0);
                    assert!(pred == &other[..area], "{what} {way:?}");
                }
            }
            if area <= 1024 {
                let last = (i64::from(last.0), i64::from(last.1));
                let want = block_efter_texten(&picture, 0, last, i64::from(x), i64::from(y), (1024, 1024), w, h, interp, rnd);
                assert_eq!(wide(&other[..area], bias), want, "{what}");
            }
        }
    }

    #[test]
    fn snabba_vagen_ar_lika_med_den_allmanna() {
        snabb_mot_allman::<u16>(3, &[8, 10, 12]);
        snabb_mot_allman::<u8>(4, &[8]);
    }

    /// With a scaled reference: the general path gives the same numbers as the text.
    #[test]
    fn skalad_referens_ar_som_texten() {
        let mut rng = Rng(5);
        let sizes = [2usize, 4, 8, 16, 32];
        let mut s = InterScratch::new();
        for round in 0..600 {
            let bits = [8u8, 10, 12][round % 3];
            let (pw, ph) = (rng.range(1, 120) as usize, rng.range(1, 120) as usize);
            let picture = Picture::<u16>::random(pw, ph, (0, 0), bits, &mut rng);
            let (w, h) = (rng.pick(&sizes), rng.pick(&sizes));
            let last = (pw as i32 - 1, ph as i32 - 1);
            let src = source_of(&picture, last, (NO_SCALE, NO_SCALE));
            let (x, y) = (rng.range(-40 * 1024, 150 * 1024), rng.range(-40 * 1024, 150 * 1024));
            let step = (rng.range(64, 2048), rng.range(64, 2048));
            let interp = [rng.range(0, 3) as u8, rng.range(0, 3) as u8];
            let compound = rng.next() & 1 == 1;
            let rnd = rounding_variables(u32::from(bits), compound);
            let bias = if compound { PRED_BIAS } else { 0 };
            let filters = (filter_index(interp[1], w), filter_index(interp[0], h));
            let area = w * h;
            let pred = &mut s.preds[0][..area];
            assert!(block_inter_general(&src, x, y, step.0, step.1, w, h, filters, rnd, bias, &mut s.inter, pred));
            let last = (i64::from(last.0), i64::from(last.1));
            let wide_step = (i64::from(step.0), i64::from(step.1));
            let want = block_efter_texten(&picture, 0, last, i64::from(x), i64::from(y), wide_step, w, h, interp, rnd);
            assert_eq!(wide(pred, bias), want, "varv {round}: {w}x{h} vid ({x}, {y}) steg {step:?}");
        }
        // The highest intermediate result fits, and unreasonable steps are rejected.
        let picture = Picture::<u16>::random(64, 64, (0, 0), 10, &mut rng);
        let src = source_of(&picture, (63, 63), (NO_SCALE, NO_SCALE));
        let rnd = rounding_variables(10, false);
        let mut pred = vec![0i16; 128 * 128];
        assert!(block_inter_general(&src, 1023, 1023, 2048, 2048, 128, 128, (0, 0), rnd, 0, &mut s.inter, &mut pred));
        assert!(!block_inter_general(&src, 0, 0, 2049, 1024, 8, 8, (0, 0), rnd, 0, &mut s.inter, &mut pred));
        assert!(!block_inter_general(&src, 0, 0, 1024, -1, 8, 8, (0, 0), rnd, 0, &mut s.inter, &mut pred));
        assert!(!block_inter_general(&src, 0, 0, i32::MAX, i32::MAX, 8, 8, (0, 0), rnd, 0, &mut s.inter, &mut pred));
    }

    /// All block sizes with their dimensions in the planes.
    fn all_blocks(sub: (u8, u8)) -> Vec<(u8, usize)> {
        let mut out = Vec::new();
        for bsize in 0..BLOCK_SIZES as u8 {
            out.push((bsize, 0));
            // The chroma planes for blocks that are at least 8 in each dimension; the smaller
            // ones share a chroma block with the neighbors and are tested separately.
            let (w4, h4) = (NUM_4X4_BLOCKS_WIDE[usize::from(bsize)], NUM_4X4_BLOCKS_HIGH[usize::from(bsize)]);
            if (w4 >= 2 || sub.0 == 0) && (h4 >= 2 || sub.1 == 0) {
                out.push((bsize, 1));
                out.push((bsize, 2));
            }
        }
        out
    }

    /// A vector on whole pixels gives a pure copy, in all block sizes,
    /// planes, bit depths and subsamplings.
    fn heltalsvektor<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(u64::from(bit_depth));
        let mut s = InterScratch::new();
        for sub in ALL_SUBSAMPLING {
            let mut scene = Scene::<P>::new(256, 192, bit_depth, sub);
            scene.refs.push(Some(Picture::random(256, 192, sub, bit_depth, &mut rng)));
            for (bsize, plane) in all_blocks(sub) {
                let (mi_row, mi_col) = (16, 32);
                // Whole pixels in the chroma planes too: even numbers in luma.
                let mv: Mv = [16 * rng.range(-3, 3) as i16, 16 * rng.range(-3, 3) as i16];
                scene.set_block(mi_row, mi_col, bsize, inter_mi([LAST_FRAME, NONE], [mv, [0, 0]], random_filters(&mut rng)));
                let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                let b = block(mi_row, mi_col, bsize);
                scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                let (sx, sy) = scene.subs(plane);
                let from = (at.0 as i64 + i64::from(mv[1] >> (3 + sx)), at.1 as i64 + i64::from(mv[0] >> (3 + sy)));
                // The block can stick out of the picture: then the edge applies.
                let reference = scene.refs[0].as_ref().unwrap();
                let want = reference.block_clamped(plane, from, size, reference.last(plane));
                assert_eq!(scene.block(plane, at, size), want, "storlek {bsize} plan {plane} {sub:?} vektor {mv:?}");
            }
        }
    }

    #[test]
    fn heltalsvektor_ger_ren_kopia() {
        heltalsvektor::<u8>(8);
        heltalsvektor::<u16>(10);
        heltalsvektor::<u16>(12);
    }

    /// All block sizes, planes and bit depths with random vectors and filters,
    /// with one or two references: the same as the text computed pixel by pixel.
    fn alla_storlekar<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(100 + u64::from(bit_depth));
        let mut s = InterScratch::new();
        let max = (1 << bit_depth) - 1;
        for sub in ALL_SUBSAMPLING {
            let (width, height) = (200, 136);
            let mut scene = Scene::<P>::new(width, height, bit_depth, sub);
            scene.refs.push(Some(Picture::random(width, height, sub, bit_depth, &mut rng)));
            scene.refs.push(Some(Picture::random(width, height, sub, bit_depth, &mut rng)));
            for (bsize, plane) in all_blocks(sub) {
                for compound in [false, true] {
                    let (mi_row, mi_col) = aligned(&scene, bsize, &mut rng);
                    // Vectors that sometimes point outside the picture.
                    let mut vector = || -> Mv { [rng.range(-700, 700) as i16, rng.range(-900, 900) as i16] };
                    let mvs = [vector(), vector()];
                    let refs = if compound { [LAST_FRAME, LAST2_FRAME] } else { [LAST2_FRAME, NONE] };
                    let mi = inter_mi(refs, mvs, random_filters(&mut rng));
                    scene.set_block(mi_row, mi_col, bsize, mi);
                    let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                    let b = block(mi_row, mi_col, bsize);
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));

                    let rnd = rounding_variables(u32::from(bit_depth), compound);
                    let p0 = preds_efter_texten(&scene, plane, at, size, &mi, 0, rnd);
                    let want: Vec<i32> = if compound {
                        let p1 = preds_efter_texten(&scene, plane, at, size, &mi, 1, rnd);
                        p0.iter().zip(&p1).map(|(a, c)| r2(a + c, 1 + rnd.post).clamp(0, max)).collect()
                    } else {
                        clipped(p0, max)
                    };
                    let what = format!("storlek {bsize} plan {plane} {sub:?} {mi:?} två: {compound}");
                    assert_eq!(scene.block(plane, at, size), want, "{what}");
                }
            }
        }
    }

    #[test]
    fn alla_blockstorlekar_och_bitdjup() {
        alla_storlekar::<u8>(8);
        alla_storlekar::<u16>(10);
        alla_storlekar::<u16>(12);
    }

    /// A single bright pixel in the reference shows which way the filter lies:
    /// a quarter pixel to the right or down takes 110/128 of the pixel at the same
    /// place and 38/128 of the next.
    #[test]
    fn filtrets_riktning() {
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (0, 0));
        let mut reference = Picture::<u8>::new(64, 64, (0, 0));
        reference.data[0][20 * 64 + 30] = 128;
        scene.refs.push(Some(reference));
        let b = block(4, 4, BLOCK_16X16);
        // EIGHTTAP, position 4: { 0, 2, -14, 110, 38, -10, 2, 0 }.
        let taps = [0, 2, -14, 110, 38, -10, 2, 0];
        // Horizontal: mv[ 1 ] = 2 eighths.
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[0, 2], [0, 0]], [EIGHTTAP, EIGHTTAP]));
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        for x in 16..32 {
            // Pixel x reads the reference around x: tap t is at x - 3 + t.
            let t = 30 - x as i32 + 3;
            let want = if (0..8).contains(&t) { (taps[t as usize] * 128 + 64) >> 7 } else { 0 };
            assert_eq!(scene.cur.get(0, x, 20), want.clamp(0, 255), "x = {x}");
            assert_eq!(scene.cur.get(0, x, 19), 0);
        }
        assert_eq!(scene.cur.get(0, 30, 20), 110);
        assert_eq!(scene.cur.get(0, 29, 20), 38);
        // Vertical: mv[ 0 ] = 2 eighths.
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[2, 0], [0, 0]], [EIGHTTAP, EIGHTTAP]));
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        assert_eq!(scene.cur.get(0, 30, 20), 110);
        assert_eq!(scene.cur.get(0, 30, 19), 38);
        assert_eq!(scene.cur.get(0, 30, 18), 0);
        assert_eq!(scene.cur.get(0, 30, 17), 2);
        assert_eq!(scene.cur.get(0, 30, 22), 2);
        assert_eq!(scene.cur.get(0, 29, 20), 0);
        // InterpFilters[ 1 ] is the horizontal filter and [ 0 ] the vertical:
        // BILINEAR horizontally gives 3/4 and 1/4 of the pixel.
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[0, 2], [0, 0]], [EIGHTTAP, BILINEAR]));
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        assert_eq!((scene.cur.get(0, 30, 20), scene.cur.get(0, 29, 20), scene.cur.get(0, 28, 20)), (96, 32, 0));
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[2, 0], [0, 0]], [BILINEAR, EIGHTTAP]));
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        assert_eq!((scene.cur.get(0, 30, 20), scene.cur.get(0, 30, 19), scene.cur.get(0, 30, 18)), (96, 32, 0));
    }

    /// Narrow blocks get the filters with four taps: EIGHTTAP and EIGHTTAP_SHARP
    /// become filter 4, EIGHTTAP_SMOOTH filter 5, BILINEAR as it is.
    #[test]
    fn smala_rutor_far_fyra_tappar() {
        assert_eq!([0, 1, 2, 3].map(|f| filter_index(f, 4)), [4, 5, 4, 3]);
        assert_eq!([0, 1, 2, 3].map(|f| filter_index(f, 2)), [4, 5, 4, 3]);
        assert_eq!([0, 1, 2, 3].map(|f| filter_index(f, 8)), [0, 1, 2, 3]);
        // Unknown values give nothing outside the table.
        assert!(filter_index(SWITCHABLE, 8) < 6 && filter_index(255, 4) < 6);
        // A 4x16 block with EIGHTTAP_SHARP: four taps horizontally, eight vertically.
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (0, 0));
        let mut reference = Picture::<u8>::new(64, 64, (0, 0));
        reference.data[0][20 * 64 + 22] = 128;
        scene.refs.push(Some(reference));
        let b = block(4, 4, BLOCK_4X16);
        scene.set_block(4, 4, BLOCK_4X16, inter_mi([LAST_FRAME, NONE], [[0, 4], [0, 0]], [EIGHTTAP_SHARP, EIGHTTAP_SHARP]));
        scene.predict(&b, &mut s, 0, (16, 16), (4, 16), (4, 4));
        // Filter 4, position 8: { 0, 0, -12, 76, 76, -12, 0, 0 }.
        assert_eq!([16, 17, 18, 19].map(|x| scene.cur.get(0, x, 20)), [0, 0, 0, 0]);
        reference_point(&mut scene, 18, 20);
        scene.predict(&b, &mut s, 0, (16, 16), (4, 16), (4, 4));
        assert_eq!([16, 17, 18, 19].map(|x| scene.cur.get(0, x, 20)), [0, 76, 76, 0]);
        scene.set_block(4, 4, BLOCK_4X16, inter_mi([LAST_FRAME, NONE], [[4, 0], [0, 0]], [EIGHTTAP_SHARP, EIGHTTAP_SHARP]));
        scene.predict(&b, &mut s, 0, (16, 16), (4, 16), (4, 4));
        // Filter 2 vertically, position 8: { -4, 12, -24, 80, 80, -24, 12, -4 }.
        assert_eq!([16, 17, 18, 19, 20, 21, 22, 23].map(|y| scene.cur.get(0, 18, y)), [0, 12, 0, 80, 80, 0, 12, 0]);
    }

    /// Moves the reference's only bright pixel.
    fn reference_point(scene: &mut Scene<u8>, x: usize, y: usize) {
        let reference = scene.refs[0].as_mut().unwrap();
        reference.data[0].fill(0);
        reference.data[0][y * 64 + x] = 128;
    }

    /// Half a pixel with BILINEAR is the average of two neighbors, rounded
    /// up.
    #[test]
    fn halv_punkt_bilinjart_ar_medelvardet() {
        let mut rng = Rng(9);
        let mut s = InterScratch::new();
        for (bit_depth, wide) in [(8u8, false), (10, true), (12, true)] {
            if wide {
                let mut scene = Scene::<u16>::new(64, 64, bit_depth, (0, 0));
                scene.refs.push(Some(Picture::random(64, 64, (0, 0), bit_depth, &mut rng)));
                halv_punkt(&mut scene, &mut s);
            } else {
                let mut scene = Scene::<u8>::new(64, 64, bit_depth, (0, 0));
                scene.refs.push(Some(Picture::random(64, 64, (0, 0), bit_depth, &mut rng)));
                halv_punkt(&mut scene, &mut s);
            }
        }
    }

    fn halv_punkt<P: Pixel>(scene: &mut Scene<P>, s: &mut InterScratch) {
        let b = block(4, 4, BLOCK_8X8);
        scene.set_block(4, 4, BLOCK_8X8, inter_mi([LAST_FRAME, NONE], [[0, 4], [0, 0]], [BILINEAR, BILINEAR]));
        scene.predict(&b, s, 0, (16, 16), (8, 8), (4, 4));
        let reference = scene.refs[0].clone().unwrap();
        for y in 16..24 {
            for x in 16..24 {
                assert_eq!(scene.cur.get(0, x, y), (reference.get(0, x, y) + reference.get(0, x + 1, y) + 1) >> 1);
            }
        }
        scene.set_block(4, 4, BLOCK_8X8, inter_mi([LAST_FRAME, NONE], [[-4, 0], [0, 0]], [BILINEAR, BILINEAR]));
        scene.predict(&b, s, 0, (16, 16), (8, 8), (4, 4));
        for y in 16..24 {
            for x in 16..24 {
                assert_eq!(scene.cur.get(0, x, y), (reference.get(0, x, y - 1) + reference.get(0, x, y) + 1) >> 1);
            }
        }
    }

    /// Vectors far outside the picture give the edge's value, without a panic.
    #[test]
    fn vektorer_langt_utanfor_ger_kanten() {
        let mut rng = Rng(21);
        let mut s = InterScratch::new();
        for sub in ALL_SUBSAMPLING {
            let mut scene = Scene::<u8>::new(72, 40, 8, sub);
            scene.refs.push(Some(Picture::random(72, 40, sub, 8, &mut rng)));
            let b = block(2, 4, BLOCK_16X16);
            for plane in 0..3 {
                let (at, size) = scene.plane_block(plane, 2, 4, BLOCK_16X16);
                let reference = scene.refs[0].clone().unwrap();
                let (pw, ph) = (reference.width[plane], reference.height[plane]);
                let corners = [
                    ([i16::MIN, i16::MIN], (0, 0)),
                    ([i16::MIN, i16::MAX], (pw - 1, 0)),
                    ([i16::MAX, i16::MIN], (0, ph - 1)),
                    ([i16::MAX, i16::MAX], (pw - 1, ph - 1)),
                    ([-(1 << 14) + 1, (1 << 14) - 1], (pw - 1, 0)),
                    ([4000, -4000], (0, ph - 1)),
                ];
                for (mv, corner) in corners {
                    for interp in [[EIGHTTAP, EIGHTTAP], [EIGHTTAP_SHARP, BILINEAR], [EIGHTTAP_SMOOTH, EIGHTTAP_SHARP]] {
                        scene.set_block(2, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [mv, [0, 0]], interp));
                        scene.predict(&b, &mut s, plane, at, size, (2, 4));
                        let want = reference.get(plane, corner.0, corner.1);
                        assert!(scene.block(plane, at, size).iter().all(|&v| v == want), "plan {plane} {sub:?} {mv:?}");
                    }
                }
                // Straight out in one direction: the edge's row or column, extended.
                scene.set_block(2, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[0, i16::MIN], [0, 0]], [EIGHTTAP, EIGHTTAP]));
                scene.predict(&b, &mut s, plane, at, size, (2, 4));
                for y in 0..size.1 {
                    for x in 0..size.0 {
                        assert_eq!(scene.cur.get(plane, at.0 + x, at.1 + y), reference.get(plane, 0, at.1 + y));
                    }
                }
                scene.set_block(2, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[i16::MAX, 0], [0, 0]], [EIGHTTAP, EIGHTTAP]));
                scene.predict(&b, &mut s, plane, at, size, (2, 4));
                for y in 0..size.1 {
                    for x in 0..size.0 {
                        assert_eq!(scene.cur.get(plane, at.0 + x, at.1 + y), reference.get(plane, at.0 + x, ph - 1));
                    }
                }
            }
        }
    }

    /// The block sticks out of the picture (the planes are rounded up): what is
    /// outside the reference is the edge extended.
    #[test]
    fn block_over_bildens_kant() {
        let mut rng = Rng(22);
        let mut s = InterScratch::new();
        // The picture is 40 times 24, so the 32x32 block at (8, 16) sticks out
        // to the right and down.
        let mut scene = Scene::<u16>::new(40, 24, 10, (1, 1));
        scene.refs.push(Some(Picture::random(40, 24, (1, 1), 10, &mut rng)));
        let b = block(2, 4, BLOCK_32X32);
        scene.set_block(2, 4, BLOCK_32X32, inter_mi([LAST_FRAME, NONE], [[0, 0], [0, 0]], [EIGHTTAP, EIGHTTAP]));
        let reference = scene.refs[0].clone().unwrap();
        for plane in 0..3 {
            let (at, size) = scene.plane_block(plane, 2, 4, BLOCK_32X32);
            scene.predict(&b, &mut s, plane, at, size, (2, 4));
            for y in 0..size.1 {
                for x in 0..size.0 {
                    let want = reference.clamped(plane, (at.0 + x) as i64, (at.1 + y) as i64);
                    assert_eq!(scene.cur.get(plane, at.0 + x, at.1 + y), want, "plan {plane} ({x}, {y})");
                }
            }
        }
    }

    /// Round2 as in the standard.
    fn r2(x: i32, n: u32) -> i32 {
        if n == 0 { x } else { (x + (1 << (n - 1))) >> n }
    }

    /// preds[ list ] from the text (7.11.3.3 and 7.11.3.4) for a block that
    /// is read with what is in `mi`.
    fn preds_efter_texten<P: Pixel>(
        scene: &Scene<P>,
        plane: usize,
        at: Pair,
        size: Pair,
        mi: &Mi,
        list: usize,
        rnd: Rounding,
    ) -> Vec<i32> {
        let picture = scene.refs[(mi.ref_frame[list] - LAST_FRAME) as usize].as_ref().unwrap();
        let last = (picture.width[plane] as i64 - 1, picture.height[plane] as i64 - 1);
        let ref_size = (picture.width[0] as i64, picture.height[0] as i64);
        let frame_size = (scene.width as i64, scene.height as i64);
        let (x, y) = (at.0 as i64, at.1 as i64);
        let (x, y, step_x, step_y) = skalning_efter_texten(x, y, mi.mv[list], scene.subs(plane), ref_size, frame_size);
        block_efter_texten(picture, plane, last, x, y, (step_x, step_y), size.0, size.1, mi.interp_filter(), rnd)
    }

    /// The mask's value for pixel (x, y) in a plane, as 7.11.3.14 reads it
    /// from the mask for luma.
    fn mask_efter_texten(mask: &[u8], mask_w: usize, sub: (u32, u32), x: usize, y: usize) -> i32 {
        let at = |yy: usize, xx: usize| i32::from(mask[yy * mask_w + xx]);
        if sub == (0, 0) {
            at(y, x)
        } else if sub == (1, 0) {
            r2(at(y, 2 * x) + at(y, 2 * x + 1), 1)
        } else {
            r2(at(2 * y, 2 * x) + at(2 * y, 2 * x + 1) + at(2 * y + 1, 2 * x) + at(2 * y + 1, 2 * x + 1), 2)
        }
    }

    /// A position for the block as in a stream: divisible by the block's size and
    /// with its start inside the picture.
    fn aligned<P: Pixel>(scene: &Scene<P>, bsize: u8, rng: &mut Rng) -> (usize, usize) {
        let w4 = usize::from(NUM_4X4_BLOCKS_WIDE[usize::from(bsize)]);
        let h4 = usize::from(NUM_4X4_BLOCKS_HIGH[usize::from(bsize)]);
        let row = rng.range(0, ((scene.height / 4 - 1) / h4) as i32) as usize * h4;
        let col = rng.range(0, ((scene.width / 4 - 1) / w4) as i32) as usize * w4;
        (row, col)
    }

    fn random_mv(rng: &mut Rng) -> Mv {
        // Every fourth on whole pixels, otherwise anything, sometimes outside the picture.
        if rng.next() % 4 == 0 {
            [16 * rng.range(-20, 20) as i16, 16 * rng.range(-20, 20) as i16]
        } else {
            [rng.range(-600, 600) as i16, rng.range(-600, 600) as i16]
        }
    }

    /// 7.11.3.15 by hand, with OrderHint 10: the distances to the two
    /// references and the weights they give.
    const DISTANCES: [([i32; 2], i32, i32); 7] = [
        // Distances 1 and 2: the closest weighs the most.
        ([9, 8], 11, 5),
        ([8, 9], 5, 11),
        // Equally far: almost equal.
        ([9, 11], 7, 9),
        // Distance zero.
        ([10, 13], 13, 3),
        ([7, 9], 4, 12),
        ([6, 9], 3, 13),
        // Far away in one direction.
        ([9, 41], 13, 3),
    ];

    #[test]
    fn avstandsvikterna_for_hand() {
        let mut scene = Scene::<u8>::new(16, 16, 8, (1, 1));
        scene.order_hint = 10;
        for (hints, fwd, bck) in DISTANCES {
            scene.order_hints[LAST_FRAME as usize] = hints[0];
            scene.order_hints[ALTREF_FRAME as usize] = hints[1];
            assert_eq!(distance_weights(&scene.frame(), [LAST_FRAME, ALTREF_FRAME]), (fwd, bck), "{hints:?}");
            assert_eq!(fwd + bck, 16);
        }
        // The count wraps at 1 << OrderHintBits (here 7 bits): 127 is
        // two before 1.
        scene.order_hint = 1;
        scene.order_hints[LAST_FRAME as usize] = 127;
        scene.order_hints[ALTREF_FRAME as usize] = 2;
        assert_eq!(distance_weights(&scene.frame(), [LAST_FRAME, ALTREF_FRAME]), (5, 11));
        // Distances above 31 count as 31.
        scene.order_hint = 64;
        scene.order_hints[LAST_FRAME as usize] = 63;
        scene.order_hints[ALTREF_FRAME as usize] = 1;
        assert_eq!(distance_weights(&scene.frame(), [LAST_FRAME, ALTREF_FRAME]), (13, 3));
        // Without order hint all distances are zero.
        let mut f = scene.frame();
        f.enable_order_hint = false;
        assert_eq!(distance_weights(&f, [LAST_FRAME, ALTREF_FRAME]), (3, 13));
        // References that do not exist do not crash.
        let _ = distance_weights(&scene.frame(), [INTRA_FRAME, NONE]);
        let _ = distance_weights(&scene.frame(), [i8::MAX, i8::MIN]);
    }

    /// Two references are blended as the text says, in all four ways, in all
    /// planes. The mask is computed for luma and then applies to the chroma planes.
    fn sammansatt<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(200 + u64::from(bit_depth));
        let mut s = InterScratch::new();
        let max = (1 << bit_depth) - 1;
        let sizes = [
            BLOCK_8X8,
            BLOCK_8X16,
            BLOCK_16X8,
            BLOCK_16X16,
            BLOCK_16X32,
            BLOCK_32X16,
            BLOCK_32X32,
            BLOCK_8X32,
            BLOCK_32X8,
            BLOCK_64X64,
            BLOCK_16X64,
        ];
        for sub in ALL_SUBSAMPLING {
            let (width, height) = (136, 104);
            let mut scene = Scene::<P>::new(width, height, bit_depth, sub);
            scene.refs.push(Some(Picture::random(width, height, sub, bit_depth, &mut rng)));
            scene.refs.push(Some(Picture::random(width, height, sub, bit_depth, &mut rng)));
            scene.order_hint = 10;
            for bsize in sizes {
                for compound_type in [COMPOUND_AVERAGE, COMPOUND_DISTANCE, COMPOUND_WEDGE, COMPOUND_DIFFWTD] {
                    if compound_type == COMPOUND_WEDGE && WEDGE_BITS[usize::from(bsize)] == 0 {
                        continue;
                    }
                    let (mi_row, mi_col) = aligned(&scene, bsize, &mut rng);
                    let mi = inter_mi([LAST_FRAME, LAST2_FRAME], random_mvs(&mut rng), random_filters(&mut rng));
                    scene.set_block(mi_row, mi_col, bsize, mi);
                    let (hints, fwd, bck) = rng.pick(&DISTANCES);
                    scene.order_hints[LAST_FRAME as usize] = hints[0];
                    scene.order_hints[LAST2_FRAME as usize] = hints[1];
                    let mut b = block(mi_row, mi_col, bsize);
                    b.compound_type = compound_type;
                    b.wedge_index = rng.range(0, 15) as u8;
                    b.wedge_sign = rng.range(0, 1) as u8;
                    b.mask_type = rng.range(0, 1) as u8;
                    let rnd = rounding_variables(u32::from(bit_depth), true);
                    let luma_w = 4 * usize::from(NUM_4X4_BLOCKS_WIDE[usize::from(bsize)]);
                    let mut luma_mask = Vec::new();
                    for plane in 0..3 {
                        let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                        scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                        let p0 = preds_efter_texten(&scene, plane, at, size, &mi, 0, rnd);
                        let p1 = preds_efter_texten(&scene, plane, at, size, &mi, 1, rnd);
                        if plane == 0 {
                            luma_mask = match compound_type {
                                COMPOUND_WEDGE => wedge_mask(bsize, b.wedge_sign, b.wedge_index).unwrap().to_vec(),
                                // 7.11.3.12 from the text.
                                COMPOUND_DIFFWTD => p0
                                    .iter()
                                    .zip(&p1)
                                    .map(|(a, c)| {
                                        let diff = r2((a - c).abs(), u32::from(bit_depth) - 8 + rnd.post);
                                        let m = (38 + diff / 16).clamp(0, 64);
                                        (if b.mask_type != 0 { 64 - m } else { m }) as u8
                                    })
                                    .collect(),
                                _ => Vec::new(),
                            };
                        }
                        let subs = scene.subs(plane);
                        let want: Vec<i32> = (0..size.0 * size.1)
                            .map(|i| {
                                let (a, c) = (p0[i], p1[i]);
                                let value = match compound_type {
                                    COMPOUND_AVERAGE => r2(a + c, 1 + rnd.post),
                                    COMPOUND_DISTANCE => r2(fwd * a + bck * c, 4 + rnd.post),
                                    _ => {
                                        let m = mask_efter_texten(&luma_mask, luma_w, subs, i % size.0, i / size.0);
                                        r2(m * a + (64 - m) * c, 6 + rnd.post)
                                    }
                                };
                                value.clamp(0, max)
                            })
                            .collect();
                        let what = format!("storlek {bsize} plan {plane} {sub:?} sätt {compound_type}");
                        assert_eq!(scene.block(plane, at, size), want, "{what}");
                    }
                }
            }
        }
    }

    #[test]
    fn tva_referenser_vags_ihop_som_texten() {
        sammansatt::<u8>(8);
        sammansatt::<u16>(10);
        sammansatt::<u16>(12);
    }

    /// Flat references, computed by hand: average, distance weights, wedge and
    /// difference mask.
    #[test]
    fn tva_platta_referenser_for_hand() {
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [200, 0, 90])));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [40, 255, 91])));
        let mi = inter_mi([LAST_FRAME, LAST2_FRAME], [[-13, 22], [7, -3]], [EIGHTTAP_SHARP, EIGHTTAP_SMOOTH]);
        scene.set_block(4, 4, BLOCK_16X16, mi);
        let mut b = block(4, 4, BLOCK_16X16);
        let mut predict = |scene: &mut Scene<u8>, b: &InterBlock| -> [Vec<i32>; 3] {
            std::array::from_fn(|plane| {
                let (at, size) = scene.plane_block(plane, 4, 4, BLOCK_16X16);
                scene.predict(b, &mut s, plane, at, size, (4, 4));
                scene.block(plane, at, size)
            })
        };
        let all = |values: &[i32], want: i32| values.iter().all(|&v| v == want);

        // The average is rounded up.
        let out = predict(&mut scene, &b);
        assert!(all(&out[0], 120) && all(&out[1], 128) && all(&out[2], 91), "{:?}", out[2]);

        // Distance weights 11 and 5: (11 * 200 + 5 * 40 + 8) >> 4.
        b.compound_type = COMPOUND_DISTANCE;
        scene.order_hint = 10;
        scene.order_hints[LAST_FRAME as usize] = 9;
        scene.order_hints[LAST2_FRAME as usize] = 8;
        let out = predict(&mut scene, &b);
        assert!(all(&out[0], 150) && all(&out[1], 80) && all(&out[2], 90));

        // The difference 160 gives m = 38 + 10 = 48 in luma, and the chroma planes get
        // the same mask although their own difference is another.
        b.compound_type = COMPOUND_DIFFWTD;
        let out = predict(&mut scene, &b);
        assert!(all(&out[0], (48 * 200 + 16 * 40 + 32) >> 6));
        assert!(all(&out[1], (16 * 255 + 32) >> 6));
        assert!(all(&out[2], (48 * 90 + 16 * 91 + 32) >> 6));
        // mask_type 1 inverts the mask.
        b.mask_type = 1;
        let out = predict(&mut scene, &b);
        assert!(all(&out[0], (16 * 200 + 48 * 40 + 32) >> 6));
        assert!(all(&out[1], (48 * 255 + 32) >> 6));

        // Vertical wedge a quarter into the block (wedge 6 for squares is
        // { WEDGE_VERTICAL, 2, 4 }): one side from the one reference and
        // the other side from the other. With sign 0 the first
        // reference is at the top left.
        b.compound_type = COMPOUND_WEDGE;
        b.wedge_index = 6;
        for sign in 0..2 {
            b.wedge_sign = sign;
            let out = predict(&mut scene, &b);
            let mask = wedge_mask(BLOCK_16X16, sign, 6).unwrap();
            for y in 0..16 {
                for x in 0..16 {
                    let m = i32::from(mask[y * 16 + x]);
                    assert_eq!(out[0][y * 16 + x], (m * 200 + (64 - m) * 40 + 32) >> 6);
                }
            }
            // At the far ends one reference applies completely.
            assert_eq!((out[0][0], out[0][15]), if sign == 0 { (200, 40) } else { (40, 200) });
            // The chroma plane reads the average of four mask values.
            for y in 0..8 {
                for x in 0..8 {
                    let at = |yy: usize, xx: usize| i32::from(mask[yy * 16 + xx]);
                    let m = (at(2 * y, 2 * x) + at(2 * y, 2 * x + 1) + at(2 * y + 1, 2 * x) + at(2 * y + 1, 2 * x + 1) + 2) >> 2;
                    assert_eq!(out[1][y * 8 + x], ((64 - m) * 255 + 32) >> 6);
                }
            }
        }
    }

    /// Inter-intra: the intra prediction that is already in the picture is blended
    /// with the prediction from the reference, with a mask from interintra_mode or
    /// with a wedge.
    fn inter_intra<P: Pixel>(bit_depth: u8) {
        let mut rng = Rng(300 + u64::from(bit_depth));
        let mut s = InterScratch::new();
        let max = (1 << bit_depth) - 1;
        for sub in ALL_SUBSAMPLING {
            let (width, height) = (104, 72);
            let mut scene = Scene::<P>::new(width, height, bit_depth, sub);
            scene.refs.push(Some(Picture::random(width, height, sub, bit_depth, &mut rng)));
            for bsize in [BLOCK_8X8, BLOCK_8X16, BLOCK_16X8, BLOCK_16X16, BLOCK_16X32, BLOCK_32X16, BLOCK_32X32] {
                for interintra_mode in [II_DC_PRED, II_V_PRED, II_H_PRED, II_SMOOTH_PRED] {
                    for wedge in [false, true] {
                        let (mi_row, mi_col) = aligned(&scene, bsize, &mut rng);
                        let mi = inter_mi([LAST_FRAME, INTRA_FRAME], [random_mv(&mut rng), [0, 0]], random_filters(&mut rng));
                        scene.set_block(mi_row, mi_col, bsize, mi);
                        let mut b = block(mi_row, mi_col, bsize);
                        b.is_inter_intra = true;
                        b.interintra_mode = interintra_mode;
                        b.wedge_interintra = wedge;
                        // What the syntax sets for inter-intra is recomputed in
                        // predict_inter: what is here does not matter.
                        b.compound_type = rng.range(0, 4) as u8;
                        b.wedge_sign = rng.range(0, 1) as u8;
                        b.wedge_index = rng.range(0, 15) as u8;
                        let rnd = rounding_variables(u32::from(bit_depth), false);
                        let luma_w = 4 * usize::from(NUM_4X4_BLOCKS_WIDE[usize::from(bsize)]);
                        for plane in 0..3 {
                            let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                            // The intra prediction is already in the picture.
                            for y in 0..size.1 {
                                for x in 0..size.0 {
                                    scene.cur.set(plane, at.0 + x, at.1 + y, rng.range(0, max));
                                }
                            }
                            let intra = scene.block(plane, at, size);
                            scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                            let p0 = preds_efter_texten(&scene, plane, at, size, &mi, 0, rnd);
                            let subs = scene.subs(plane);
                            let size_scale = MAX_SB_SIZE / size.0.max(size.1);
                            let want: Vec<i32> = (0..size.0 * size.1)
                                .map(|i| {
                                    let (x, y) = (i % size.0, i / size.0);
                                    let m = if wedge {
                                        mask_efter_texten(wedge_mask(bsize, 0, b.wedge_index).unwrap(), luma_w, subs, x, y)
                                    } else if interintra_mode == II_V_PRED {
                                        i32::from(II_WEIGHTS_1D[y * size_scale])
                                    } else if interintra_mode == II_H_PRED {
                                        i32::from(II_WEIGHTS_1D[x * size_scale])
                                    } else if interintra_mode == II_SMOOTH_PRED {
                                        i32::from(II_WEIGHTS_1D[x.min(y) * size_scale])
                                    } else {
                                        32
                                    };
                                    let pred0 = r2(p0[i], rnd.post).clamp(0, max);
                                    r2(m * intra[i] + (64 - m) * pred0, 6)
                                })
                                .collect();
                            let what = format!("storlek {bsize} plan {plane} {sub:?} läge {interintra_mode} kil {wedge}");
                            assert_eq!(scene.block(plane, at, size), want, "{what}");
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn inter_intra_som_texten() {
        inter_intra::<u8>(8);
        inter_intra::<u16>(10);
        inter_intra::<u16>(12);
    }

    /// Inter-intra by hand: II_DC_PRED is a plain average, and
    /// II_V_PRED relies mostly on intra at the top of the block.
    #[test]
    fn inter_intra_for_hand() {
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [200, 200, 200])));
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, INTRA_FRAME], [[5, -9], [0, 0]], [EIGHTTAP, EIGHTTAP]));
        let mut b = block(4, 4, BLOCK_16X16);
        b.is_inter_intra = true;
        b.compound_type = COMPOUND_INTRA;
        b.interintra_mode = II_DC_PRED;
        let fill = |scene: &mut Scene<u8>| {
            for y in 16..32 {
                for x in 16..32 {
                    scene.cur.set(0, x, y, 101);
                }
            }
        };
        fill(&mut scene);
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        assert!(scene.block(0, (16, 16), (16, 16)).iter().all(|&v| v == 151));
        b.interintra_mode = II_V_PRED;
        fill(&mut scene);
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        // Ii_Weights_1d[ 0 ] is 60 and Ii_Weights_1d[ 15 * 8 ] is 1.
        assert_eq!(scene.cur.get(0, 20, 16), (60 * 101 + 4 * 200 + 32) >> 6);
        assert_eq!(scene.cur.get(0, 20, 31), (101 + 63 * 200 + 32) >> 6);
        b.interintra_mode = II_H_PRED;
        fill(&mut scene);
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        assert_eq!(scene.cur.get(0, 16, 20), (60 * 101 + 4 * 200 + 32) >> 6);
        assert_eq!(scene.cur.get(0, 31, 20), (101 + 63 * 200 + 32) >> 6);
    }

    /// The loop in compute_prediction (5.11.33) for a plane: calls
    /// predict_inter as the text does and returns the calls as (position,
    /// dimensions, candidate).
    fn compute_prediction<P: Pixel>(scene: &mut Scene<P>, b: &InterBlock, s: &mut InterScratch, plane: usize) -> Vec<Piece> {
        let (sub_x, sub_y) = scene.subs(plane);
        let bsize = usize::from(b.mi_size);
        let plane_sz = usize::from(SUBSAMPLED_SIZE[bsize][sub_x as usize][sub_y as usize]);
        let num4x4_w = usize::from(NUM_4X4_BLOCKS_WIDE[plane_sz]);
        let num4x4_h = usize::from(NUM_4X4_BLOCKS_HIGH[plane_sz]);
        let base_x = (b.mi_col >> sub_x) * MI_SIZE;
        let base_y = (b.mi_row >> sub_y) * MI_SIZE;
        let mut cand_row = (b.mi_row >> sub_y) << sub_y;
        let mut cand_col = (b.mi_col >> sub_x) << sub_x;
        let mut pred_w = (4 * usize::from(NUM_4X4_BLOCKS_WIDE[bsize])) >> sub_x;
        let mut pred_h = (4 * usize::from(NUM_4X4_BLOCKS_HIGH[bsize])) >> sub_y;
        let mut some_use_intra = false;
        for r in 0..(num4x4_h << sub_y) {
            for c in 0..(num4x4_w << sub_x) {
                if scene.mi_get(cand_row + r, cand_col + c).ref_frame[0] == INTRA_FRAME {
                    some_use_intra = true;
                }
            }
        }
        if some_use_intra {
            pred_w = num4x4_w * 4;
            pred_h = num4x4_h * 4;
            cand_row = b.mi_row;
            cand_col = b.mi_col;
        }
        let mut calls = Vec::new();
        let mut r = 0;
        let mut y = 0;
        while y < num4x4_h * 4 {
            let mut c = 0;
            let mut x = 0;
            while x < num4x4_w * 4 {
                let call = ((base_x + x, base_y + y), (pred_w, pred_h), (cand_row + r, cand_col + c));
                scene.predict(b, s, plane, call.0, call.1, call.2);
                calls.push(call);
                x += pred_w;
                c += 1;
            }
            y += pred_h;
            r += 1;
        }
        calls
    }

    /// Blocks narrower than eight pixels share a chroma block with the neighbors:
    /// the chroma block is predicted in pieces, each with its neighbor's vector,
    /// reference and filter. If any of the neighbors is intra the whole block is taken with
    /// the block's own vector.
    #[test]
    fn farg_for_sma_block_tar_grannarnas_vektorer() {
        let mut rng = Rng(77);
        let mut s = InterScratch::new();
        // (subsampling, size of the blocks, the positions in an 8x8 block, calls in the chroma plane)
        let cases: [((u8, u8), u8, &[(usize, usize)], usize, (usize, usize)); 6] = [
            ((1, 1), BLOCK_4X4, &[(0, 0), (0, 1), (1, 0), (1, 1)], 4, (2, 2)),
            ((1, 1), BLOCK_8X4, &[(0, 0), (1, 0)], 2, (4, 2)),
            ((1, 1), BLOCK_4X8, &[(0, 0), (0, 1)], 2, (2, 4)),
            ((1, 1), BLOCK_16X4, &[(0, 0), (1, 0)], 2, (8, 2)),
            ((1, 1), BLOCK_4X16, &[(0, 0), (0, 1)], 2, (2, 8)),
            ((1, 0), BLOCK_4X4, &[(0, 0), (0, 1)], 2, (2, 4)),
        ];
        for round in 0..40 {
            for (sub, bsize, places, count, piece) in cases {
                let bit_depth = [8u8, 10, 12][round % 3];
                let mut scene = Scene::<u16>::new(64, 64, bit_depth, sub);
                scene.refs.push(Some(Picture::random(64, 64, sub, bit_depth, &mut rng)));
                scene.refs.push(Some(Picture::random(64, 64, sub, bit_depth, &mut rng)));
                scene.cur.noise(bit_depth, &mut rng);
                let (row0, col0) = (4 * rng.range(0, 2) as usize + 4, 4 * rng.range(0, 2) as usize + 4);
                // Every fourth time one of the neighbors is intra.
                let intra = if round % 4 == 3 { Some(rng.range(0, places.len() as i32 - 2) as usize) } else { None };
                for (i, place) in places.iter().enumerate() {
                    let mut mi = random_single(&mut rng, &[LAST_FRAME, LAST2_FRAME]);
                    if intra == Some(i) {
                        mi = Mi::default();
                    }
                    scene.set_block(row0 + place.0, col0 + place.1, bsize, mi);
                }
                // The last block is the one that has the chroma planes.
                let last = places[places.len() - 1];
                let b = block(row0 + last.0, col0 + last.1, bsize);
                let max = (1 << bit_depth) - 1;
                for plane in 1..3 {
                    let before = scene.cur.plane(plane);
                    let calls = compute_prediction(&mut scene, &b, &mut s, plane);
                    let (sub_x, sub_y) = scene.subs(plane);
                    let luma = luma_size(bsize);
                    let area = (luma.0 >> sub_x, luma.1 >> sub_y);
                    if intra.is_some() {
                        // The whole chroma block in one call, with the block's own vector.
                        let whole = (area.0.max(4), area.1.max(4));
                        let base = ((b.mi_col >> sub_x) * 4, (b.mi_row >> sub_y) * 4);
                        assert_eq!(calls, vec![(base, whole, (b.mi_row, b.mi_col))]);
                    } else {
                        assert_eq!(calls.len(), count);
                        assert!(calls.iter().all(|call| call.1 == piece));
                        let cands: Vec<(usize, usize)> = calls.iter().map(|call| call.2).collect();
                        let want: Vec<(usize, usize)> = places.iter().map(|place| (row0 + place.0, col0 + place.1)).collect();
                        assert_eq!(cands, want);
                    }
                    let mut after = before.clone();
                    let stride = scene.cur.width[plane];
                    for (at, size, cand) in calls {
                        let mi = scene.mi_get(cand.0, cand.1);
                        let rnd = rounding_variables(u32::from(bit_depth), false);
                        let pred = preds_efter_texten(&scene, plane, at, size, &mi, 0, rnd);
                        for y in 0..size.1 {
                            for x in 0..size.0 {
                                after[(at.1 + y) * stride + at.0 + x] = pred[y * size.0 + x].clamp(0, max);
                            }
                        }
                    }
                    // The whole plane: nothing outside the block has been touched.
                    assert_eq!(scene.cur.plane(plane), after, "varv {round} storlek {bsize} plan {plane} {sub:?}");
                    assert_ne!(before, after);
                }
            }
        }
    }

    /// The tables in get_obmc_mask, chosen as in the text.
    fn obmc_mask_efter_texten(length: usize) -> &'static [u8] {
        if length == 2 {
            &OBMC_MASK_2
        } else if length == 4 {
            &OBMC_MASK_4
        } else if length == 8 {
            &OBMC_MASK_8
        } else if length == 16 {
            &OBMC_MASK_16
        } else {
            &OBMC_MASK_32
        }
    }

    /// 7.11.3.9 and 7.11.3.10 straight from the text, on the plane `cur` (with
    /// `stride` pixels per row) where the block's ordinary prediction already
    /// is.
    fn obmc_efter_texten<P: Pixel>(
        scene: &Scene<P>,
        b: &InterBlock,
        plane: usize,
        w: usize,
        h: usize,
        cur: &mut [i32],
        stride: usize,
    ) {
        let (sub_x, sub_y) = scene.subs(plane);
        let mi_size = usize::from(b.mi_size);
        let (mi_row, mi_col) = (b.mi_row, b.mi_col);
        let rnd = rounding_variables(u32::from(scene.bit_depth), false);
        let max = (1 << scene.bit_depth) - 1;
        let predict_overlap = |cur: &mut [i32], cand: Pair, at4: Pair, pred: Pair, pass: usize, mask: &[u8]| {
            let ((cand_row, cand_col), (x4, y4), (pred_w, pred_h)) = (cand, at4, pred);
            let cand = scene.mi_get(cand_row, cand_col);
            let pred_x = (x4 * 4) >> sub_x;
            let pred_y = (y4 * 4) >> sub_y;
            let obmc_pred = preds_efter_texten(scene, plane, (pred_x, pred_y), (pred_w, pred_h), &cand, 0, rnd);
            for i in 0..pred_h {
                for j in 0..pred_w {
                    let m = i32::from(if pass == 0 { mask[i] } else { mask[j] });
                    let at = (pred_y + i) * stride + pred_x + j;
                    cur[at] = r2(m * cur[at] + (64 - m) * obmc_pred[i * pred_w + j].clamp(0, max), 6);
                }
            }
        };
        if b.avail_u && SUBSAMPLED_SIZE[mi_size][sub_x as usize][sub_y as usize] >= BLOCK_8X8 {
            let w4 = usize::from(NUM_4X4_BLOCKS_WIDE[mi_size]);
            let mut x4 = mi_col;
            let y4 = mi_row;
            let mut n_count = 0;
            let n_limit = 4.min(MI_WIDTH_LOG2[mi_size]);
            while n_count < n_limit && x4 < scene.mi_cols.min(mi_col + w4) {
                let cand_row = mi_row - 1;
                let cand_col = x4 | 1;
                let cand_sz = usize::from(scene.mi_get(cand_row, cand_col).mi_size);
                let step4 = usize::from(NUM_4X4_BLOCKS_WIDE[cand_sz]).clamp(2, 16);
                if scene.mi_get(cand_row, cand_col).ref_frame[0] > INTRA_FRAME {
                    n_count += 1;
                    let pred_w = w.min((step4 * MI_SIZE) >> sub_x);
                    let pred_h = (h >> 1).min(32 >> sub_y);
                    let mask = obmc_mask_efter_texten(pred_h);
                    predict_overlap(cur, (cand_row, cand_col), (x4, y4), (pred_w, pred_h), 0, mask);
                }
                x4 += step4;
            }
        }
        if b.avail_l {
            let h4 = usize::from(NUM_4X4_BLOCKS_HIGH[mi_size]);
            let x4 = mi_col;
            let mut y4 = mi_row;
            let mut n_count = 0;
            let n_limit = 4.min(MI_HEIGHT_LOG2[mi_size]);
            while n_count < n_limit && y4 < scene.mi_rows.min(mi_row + h4) {
                let cand_col = mi_col - 1;
                let cand_row = y4 | 1;
                let cand_sz = usize::from(scene.mi_get(cand_row, cand_col).mi_size);
                let step4 = usize::from(NUM_4X4_BLOCKS_HIGH[cand_sz]).clamp(2, 16);
                if scene.mi_get(cand_row, cand_col).ref_frame[0] > INTRA_FRAME {
                    n_count += 1;
                    let pred_w = (w >> 1).min(32 >> sub_x);
                    let pred_h = h.min((step4 * MI_SIZE) >> sub_y);
                    let mask = obmc_mask_efter_texten(pred_w);
                    predict_overlap(cur, (cand_row, cand_col), (x4, y4), (pred_w, pred_h), 1, mask);
                }
                y4 += step4;
            }
        }
    }

    /// The block size with these dimensions in 4x4 cells.
    fn size_of(w4: usize, h4: usize) -> u8 {
        (0..BLOCK_SIZES as u8).find(|&bsize| luma_size(bsize) == (4 * w4, 4 * h4)).unwrap()
    }

    /// Divides a square of `n4` cells into blocks the way a stream can, and
    /// puts the blocks as (row, column, size) in `out`.
    fn partition(rng: &mut Rng, row: usize, col: usize, n4: usize, out: &mut Vec<(usize, usize, u8)>) {
        let choice = if n4 == 1 {
            0
        } else if n4 == 16 && rng.next() % 2 == 0 {
            3
        } else {
            rng.range(0, if n4 >= 4 { 5 } else { 3 })
        };
        let half = n4 / 2;
        let quarter = n4 / 4;
        match choice {
            0 => out.push((row, col, size_of(n4, n4))),
            1 => {
                out.push((row, col, size_of(n4, half)));
                out.push((row + half, col, size_of(n4, half)));
            }
            2 => {
                out.push((row, col, size_of(half, n4)));
                out.push((row, col + half, size_of(half, n4)));
            }
            3 => {
                for (r, c) in [(0, 0), (0, half), (half, 0), (half, half)] {
                    partition(rng, row + r, col + c, half, out);
                }
            }
            4 => {
                for i in 0..4 {
                    out.push((row + i * quarter, col, size_of(n4, quarter)));
                }
            }
            _ => {
                for i in 0..4 {
                    out.push((row, col + i * quarter, size_of(quarter, n4)));
                }
            }
        }
    }

    /// A 128x128 picture divided into random blocks with random vectors; every
    /// fifth block is intra and some have two references.
    fn random_layout<P: Pixel>(scene: &mut Scene<P>, rng: &mut Rng) -> Vec<(usize, usize, u8)> {
        let mut blocks = Vec::new();
        for (row, col) in [(0, 0), (0, 16), (16, 0), (16, 16)] {
            partition(rng, row, col, 16, &mut blocks);
        }
        for &(row, col, bsize) in &blocks {
            let mi = match rng.next() % 5 {
                0 => Mi::default(),
                1 => inter_mi([rng.pick(&THREE_REFS), LAST_FRAME], random_mvs(rng), random_filters(rng)),
                _ => random_single(rng, &THREE_REFS),
            };
            scene.set_block(row, col, bsize, mi);
        }
        blocks
    }

    /// OBMC against the text, for random divisions of the picture: neighbors of all
    /// sizes, some intra, one reference with another size than the picture.
    fn obmc<P: Pixel>(bit_depth: u8, flat: bool) {
        let mut rng = Rng(400 + u64::from(bit_depth));
        let mut s = InterScratch::new();
        for sub in ALL_SUBSAMPLING {
            for round in 0..6 {
                let mut scene = Scene::<P>::new(128, 128, bit_depth, sub);
                if flat {
                    for _ in 0..3 {
                        scene.refs.push(Some(Picture::flat(128, 128, sub, [77, 3, 201])));
                    }
                } else {
                    scene.refs.push(Some(Picture::random(128, 128, sub, bit_depth, &mut rng)));
                    scene.refs.push(Some(Picture::random(128, 128, sub, bit_depth, &mut rng)));
                    // LAST3_FRAME is larger than the picture and is read with scaling.
                    scene.refs.push(Some(Picture::random(176, 144, sub, bit_depth, &mut rng)));
                }
                scene.cur.noise(bit_depth, &mut rng);
                let blocks = random_layout(&mut scene, &mut rng);
                let mut tried = 0;
                let mut changed = 0;
                for &(mi_row, mi_col, bsize) in &blocks {
                    let w4 = usize::from(NUM_4X4_BLOCKS_WIDE[usize::from(bsize)]);
                    let h4 = usize::from(NUM_4X4_BLOCKS_HIGH[usize::from(bsize)]);
                    // OBMC exists only for blocks that are at least 8 in each dimension.
                    if w4 < 2 || h4 < 2 {
                        continue;
                    }
                    tried += 1;
                    let saved = scene.mi_get(mi_row, mi_col);
                    let mi = random_single(&mut rng, &THREE_REFS);
                    scene.set_block(mi_row, mi_col, bsize, mi);
                    let mut b = block(mi_row, mi_col, bsize);
                    b.avail_u = mi_row > 0;
                    b.avail_l = mi_col > 0;
                    for plane in 0..3 {
                        let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                        b.motion_mode = SIMPLE;
                        scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                        let base = scene.cur.plane(plane);
                        let mut want = base.clone();
                        obmc_efter_texten(&scene, &b, plane, size.0, size.1, &mut want, scene.cur.width[plane]);
                        changed += usize::from(want != base);
                        b.motion_mode = OBMC;
                        scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                        let what = format!("varv {round} block ({mi_row}, {mi_col}) storlek {bsize} plan {plane} {sub:?}");
                        assert_eq!(scene.cur.plane(plane), want, "{what}");
                        if flat {
                            let value = [77, 3, 201][plane];
                            assert!(scene.block(plane, at, size).iter().all(|&v| v == value));
                        }
                    }
                    scene.set_block(mi_row, mi_col, bsize, saved);
                }
                // The test does test something: neighbors have been blended in.
                assert!(tried > 0 && (flat || changed > tried));
            }
        }
    }

    #[test]
    fn obmc_som_texten() {
        obmc::<u8>(8, false);
        obmc::<u16>(10, false);
        obmc::<u16>(12, false);
    }

    #[test]
    fn obmc_lamnar_platta_ytor_platta() {
        obmc::<u8>(8, true);
        obmc::<u16>(12, true);
    }

    /// OBMC by hand: the neighbor above is blended into the block's upper half and
    /// the neighbor to the left into its left half, most closest to the edge.
    #[test]
    fn obmc_for_hand() {
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [100, 60, 20])));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [200, 160, 220])));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [40, 240, 120])));
        let mv = [[3, -5], [0, 0]];
        scene.set_block(0, 4, BLOCK_16X16, inter_mi([LAST2_FRAME, NONE], mv, [EIGHTTAP, EIGHTTAP]));
        scene.set_block(4, 0, BLOCK_16X16, inter_mi([LAST3_FRAME, NONE], mv, [EIGHTTAP, EIGHTTAP]));
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], mv, [EIGHTTAP, EIGHTTAP]));
        let mut b = block(4, 4, BLOCK_16X16);
        b.motion_mode = OBMC;
        b.avail_u = true;
        b.avail_l = true;
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        let mask8 = [36, 42, 48, 53, 57, 61, 64, 64];
        for y in 0..16 {
            for x in 0..16 {
                // First the neighbor above, row by row, then the one to the left.
                let above = if y < 8 { (mask8[y] * 100 + (64 - mask8[y]) * 200 + 32) >> 6 } else { 100 };
                let want = if x < 8 { (mask8[x] * above + (64 - mask8[x]) * 40 + 32) >> 6 } else { above };
                assert_eq!(scene.cur.get(0, 16 + x, 16 + y), want, "({x}, {y})");
            }
        }
        assert_eq!(scene.cur.get(0, 31, 16), 144);
        assert_eq!(scene.cur.get(0, 16, 31), 74);
        assert_eq!(scene.cur.get(0, 16, 16), 99);
        assert_eq!(scene.cur.get(0, 31, 31), 100);
        // The chroma plane is 8x8: four rows and four columns are blended.
        scene.predict(&b, &mut s, 1, (8, 8), (8, 8), (4, 4));
        let mask4 = [39, 50, 59, 64];
        for y in 0..8 {
            for x in 0..8 {
                let above = if y < 4 { (mask4[y] * 60 + (64 - mask4[y]) * 160 + 32) >> 6 } else { 60 };
                let want = if x < 4 { (mask4[x] * above + (64 - mask4[x]) * 240 + 32) >> 6 } else { above };
                assert_eq!(scene.cur.get(1, 8 + x, 8 + y), want, "({x}, {y})");
            }
        }
        // Without AvailU and AvailL nothing happens.
        b.avail_u = false;
        b.avail_l = false;
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        assert!(scene.block(0, (16, 16), (16, 16)).iter().all(|&v| v == 100));

        // An 8x8 block has a 4x4 chroma block: there only the neighbor
        // to the left is blended in, in the first of the block's columns.
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [100, 60, 20])));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [200, 160, 220])));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [40, 240, 120])));
        scene.set_block(2, 4, BLOCK_8X8, inter_mi([LAST2_FRAME, NONE], mv, [EIGHTTAP, EIGHTTAP]));
        scene.set_block(4, 2, BLOCK_8X8, inter_mi([LAST3_FRAME, NONE], mv, [EIGHTTAP, EIGHTTAP]));
        scene.set_block(4, 4, BLOCK_8X8, inter_mi([LAST_FRAME, NONE], mv, [EIGHTTAP, EIGHTTAP]));
        let mut b = block(4, 4, BLOCK_8X8);
        b.motion_mode = OBMC;
        b.avail_u = true;
        b.avail_l = true;
        scene.predict(&b, &mut s, 1, (8, 8), (4, 4), (4, 4));
        for y in 0..4 {
            assert_eq!(scene.cur.get(1, 8, 8 + y), (45 * 60 + 19 * 240 + 32) >> 6);
            assert_eq!([9, 10, 11].map(|x| scene.cur.get(1, x, 8 + y)), [60, 60, 60]);
        }
        assert_eq!((45 * 60 + 19 * 240 + 32) >> 6, 113);
        // In luma both are blended in: Obmc_Mask_4 over four rows and columns.
        scene.predict(&b, &mut s, 0, (16, 16), (8, 8), (4, 4));
        assert_eq!(scene.cur.get(0, 23, 16), (39 * 100 + 25 * 200 + 32) >> 6);
        assert_eq!(scene.cur.get(0, 16, 23), (39 * 100 + 25 * 40 + 32) >> 6);
        assert_eq!(scene.cur.get(0, 23, 23), 100);
    }

    const ONE: i32 = 1 << WARPEDMODEL_PREC_BITS;

    /// 7.11.3.5 for the mapping that moves nothing: the filter for position
    /// zero in Warped_Filters is { 0, 0, 0, 127, 1, 0, 0, 0 }, so the pixel
    /// is blended with 1/128 of the neighbor to the right and then of the one below.
    fn identisk_forvrangning<P: Pixel>(picture: &Picture<P>, plane: usize, at: Pair, size: Pair, rnd: Rounding) -> Vec<i32> {
        let filtered = |x: i64, y: i64| r2(127 * picture.clamped(plane, x, y) + picture.clamped(plane, x + 1, y), rnd.round0);
        let mut out = Vec::new();
        for y in 0..size.1 {
            for x in 0..size.0 {
                let (px, py) = ((at.0 + x) as i64, (at.1 + y) as i64);
                out.push(r2(127 * filtered(px, py) + filtered(px, py + 1), rnd.round1));
            }
        }
        out
    }

    /// What block_warp gives for the whole block, piece by piece.
    fn forvrangd<P: Pixel>(
        scene: &Scene<P>,
        picture: &Picture<P>,
        plane: usize,
        at: Pair,
        size: Pair,
        params: &[i32; 6],
        rnd: Rounding,
    ) -> Vec<i32> {
        let shear = setup_shear(params);
        assert!(shear.valid);
        let (sub_x, sub_y) = scene.subs(plane);
        let planes = picture.refs();
        let mut pred = vec![0; size.0 * size.1];
        for i8 in 0..=((size.1 - 1) >> 3) {
            for j8 in 0..=((size.0 - 1) >> 3) {
                let last = (picture.width[plane] as i32 - 1, picture.height[plane] as i32 - 1);
                block_warp(
                    &planes[plane],
                    last.0,
                    last.1,
                    params,
                    &shear,
                    sub_x,
                    sub_y,
                    at.0 as i32,
                    at.1 as i32,
                    i8,
                    j8,
                    size.0,
                    size.1,
                    rnd.round0,
                    rnd.round1,
                    &mut pred,
                );
            }
        }
        pred
    }

    /// Global motion warps only when the text says so: YMode is
    /// GLOBALMV or GLOBAL_GLOBALMV, GmType is above TRANSLATION, the block is
    /// at least 8 in each dimension, force_integer_mv is off, the reference is the same size
    /// as the picture and the shear is valid. Otherwise it is an ordinary
    /// translation with the block's vector.
    #[test]
    fn global_rorelse_forvranger_nar_texten_sager_det() {
        let mut rng = Rng(55);
        let mut s = InterScratch::new();
        for sub in ALL_SUBSAMPLING {
            let mut scene = Scene::<u8>::new(96, 80, 8, sub);
            scene.refs.push(Some(Picture::random(96, 80, sub, 8, &mut rng)));
            // LAST2_FRAME is larger than the picture.
            scene.refs.push(Some(Picture::random(144, 120, sub, 8, &mut rng)));
            scene.refs.push(Some(Picture::random(96, 80, sub, 8, &mut rng)));
            scene.gm_type = [ROTZOOM; 8];
            scene.gm_type[LAST3_FRAME as usize] = TRANSLATION;
            let single = rounding_variables(8, false);
            let clip = |values: Vec<i32>| -> Vec<i32> { values.into_iter().map(|v| v.clamp(0, 255)).collect() };

            for bsize in [BLOCK_16X16, BLOCK_8X8, BLOCK_32X16, BLOCK_4X16, BLOCK_16X4, BLOCK_8X32] {
                let (mi_row, mi_col) = aligned(&scene, bsize, &mut rng);
                let mv = random_mv(&mut rng);
                let mi = Mi { y_mode: GLOBALMV, ..inter_mi([LAST_FRAME, NONE], [mv, [0, 0]], [EIGHTTAP, EIGHTTAP_SHARP]) };
                scene.set_block(mi_row, mi_col, bsize, mi);
                let mut b = block(mi_row, mi_col, bsize);
                b.y_mode = GLOBALMV;
                for plane in 0..3 {
                    let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                    if size.0 < 2 || size.1 < 2 {
                        continue;
                    }
                    let big = size.0 >= 8 && size.1 >= 8;
                    let moved = clip(preds_efter_texten(&scene, plane, at, size, &mi, 0, single));
                    let warped = clip(identisk_forvrangning(scene.refs[0].as_ref().unwrap(), plane, at, size, single));
                    assert_ne!(moved, warped);

                    // All conditions met: warped if the block is large enough.
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    let want = if big { &warped } else { &moved };
                    assert_eq!(&scene.block(plane, at, size), want, "storlek {bsize} plan {plane} {sub:?}");
                    // The block has another mode.
                    b.y_mode = NEWMV;
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    assert_eq!(scene.block(plane, at, size), moved);
                    b.y_mode = GLOBALMV;
                    // GmType is TRANSLATION or IDENTITY.
                    for gm_type in [TRANSLATION, IDENTITY] {
                        scene.gm_type[LAST_FRAME as usize] = gm_type;
                        scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                        assert_eq!(scene.block(plane, at, size), moved);
                    }
                    scene.gm_type[LAST_FRAME as usize] = AFFINE;
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    assert_eq!(scene.block(plane, at, size), if big { warped.clone() } else { moved.clone() });
                    scene.gm_type[LAST_FRAME as usize] = ROTZOOM;
                    // force_integer_mv.
                    scene.force_integer_mv = true;
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    assert_eq!(scene.block(plane, at, size), moved);
                    scene.force_integer_mv = false;
                    // Invalid shear: 4 * alpha reaches 1 << 16.
                    scene.gm_params[LAST_FRAME as usize] = [0, 0, ONE + 16384, 0, 0, ONE];
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    assert_eq!(scene.block(plane, at, size), moved);
                    // A valid mapping that is not the identity.
                    let params = random_model(&mut rng, 40, 3000);
                    scene.gm_params[LAST_FRAME as usize] = params;
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    let want = if big {
                        clip(forvrangd(&scene, scene.refs[0].as_ref().unwrap(), plane, at, size, &params, single))
                    } else {
                        moved.clone()
                    };
                    assert_eq!(scene.block(plane, at, size), want);
                    scene.gm_params[LAST_FRAME as usize] = [0, 0, ONE, 0, 0, ONE];

                    // A reference with another size is never warped.
                    let scaled = Mi { ref_frame: [LAST2_FRAME, NONE], ..mi };
                    scene.set_block(mi_row, mi_col, bsize, scaled);
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    let want = clip(preds_efter_texten(&scene, plane, at, size, &scaled, 0, single));
                    assert_eq!(scene.block(plane, at, size), want);

                    // Two references: the first is warped, the second has
                    // GmType TRANSLATION and is only moved.
                    let second = random_mv(&mut rng);
                    let both = Mi { y_mode: GLOBAL_GLOBALMV, ref_frame: [LAST_FRAME, LAST3_FRAME], mv: [mv, second], ..mi };
                    scene.set_block(mi_row, mi_col, bsize, both);
                    b.y_mode = GLOBAL_GLOBALMV;
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    let compound = rounding_variables(8, true);
                    let p0 = if big {
                        identisk_forvrangning(scene.refs[0].as_ref().unwrap(), plane, at, size, compound)
                    } else {
                        preds_efter_texten(&scene, plane, at, size, &both, 0, compound)
                    };
                    let p1 = preds_efter_texten(&scene, plane, at, size, &both, 1, compound);
                    let want: Vec<i32> = p0.iter().zip(&p1).map(|(a, c)| r2(a + c, 1 + compound.post).clamp(0, 255)).collect();
                    assert_eq!(scene.block(plane, at, size), want);
                    b.y_mode = GLOBALMV;
                    scene.set_block(mi_row, mi_col, bsize, mi);
                }
            }
        }
    }

    /// Candidates around the block that all move roughly like the block: what
    /// find_warp_samples would give.
    fn warp_samples(rng: &mut Rng, b: &mut InterBlock, mv: Mv, spread: i32) {
        let bsize = usize::from(b.mi_size);
        let mid_y = (b.mi_row * 4 + usize::from(NUM_4X4_BLOCKS_HIGH[bsize]) * 2) as i32 - 1;
        let mid_x = (b.mi_col * 4 + usize::from(NUM_4X4_BLOCKS_WIDE[bsize]) * 2) as i32 - 1;
        let count = rng.range(1, 8) as usize;
        b.num_samples = count;
        for cand in b.cand_list.iter_mut().take(count) {
            let sy = (mid_y + rng.range(-40, 12)) * 8;
            let sx = (mid_x + rng.range(-40, 12)) * 8;
            let dy = sy + i32::from(mv[0]) + rng.range(-spread, spread);
            let dx = sx + i32::from(mv[1]) + rng.range(-spread, spread);
            *cand = [sy, sx, dy, dx];
        }
    }

    /// LOCALWARP: the mapping is estimated when luma is predicted and then applies to
    /// the block's chroma planes. If it is invalid it becomes an ordinary translation.
    #[test]
    fn lokal_forvrangning_genom_hela_kedjan() {
        let mut rng = Rng(88);
        let mut s = InterScratch::new();
        let (mut valid, mut invalid) = (0, 0);
        for round in 0..300 {
            let sub = rng.pick(&ALL_SUBSAMPLING);
            let bit_depth = [8u8, 10, 12][round % 3];
            let mut scene = Scene::<u16>::new(128, 96, bit_depth, sub);
            scene.refs.push(Some(Picture::random(128, 96, sub, bit_depth, &mut rng)));
            let bsize = rng.pick(&[BLOCK_8X8, BLOCK_16X16, BLOCK_16X8, BLOCK_8X16, BLOCK_32X32, BLOCK_64X64, BLOCK_32X8]);
            let (mi_row, mi_col) = aligned(&scene, bsize, &mut rng);
            let mv = random_mv(&mut rng);
            let mi = inter_mi([LAST_FRAME, NONE], [mv, [0, 0]], [rng.range(0, 3) as u8, rng.range(0, 3) as u8]);
            scene.set_block(mi_row, mi_col, bsize, mi);
            let mut b = block(mi_row, mi_col, bsize);
            b.motion_mode = LOCALWARP;
            // Sometimes the candidates are spread so much that the mapping becomes invalid.
            warp_samples(&mut rng, &mut b, mv, if round % 4 == 0 { 200 } else { 12 });
            let samples = &b.cand_list[..b.num_samples];
            let local = warp_estimation(mi_row, mi_col, bsize, mv, samples).filter(|params| setup_shear(params).valid);
            if local.is_some() {
                valid += 1;
            } else {
                invalid += 1;
            }
            let rnd = rounding_variables(u32::from(bit_depth), false);
            let max = (1 << bit_depth) - 1;
            for plane in 0..3 {
                let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                let want = match local {
                    Some(params) if size.0 >= 8 && size.1 >= 8 => {
                        forvrangd(&scene, scene.refs[0].as_ref().unwrap(), plane, at, size, &params, rnd)
                    }
                    _ => preds_efter_texten(&scene, plane, at, size, &mi, 0, rnd),
                };
                let want: Vec<i32> = want.into_iter().map(|v| v.clamp(0, max)).collect();
                assert_eq!(scene.block(plane, at, size), want, "varv {round} storlek {bsize} plan {plane} {sub:?}");
            }
            // The next block without LOCALWARP is not affected by what was saved.
            b.motion_mode = SIMPLE;
            let (at, size) = scene.plane_block(1, mi_row, mi_col, bsize);
            scene.predict(&b, &mut s, 1, at, size, (mi_row, mi_col));
            let want = clipped(preds_efter_texten(&scene, 1, at, size, &mi, 0, rnd), max);
            assert_eq!(scene.block(1, at, size), want);
        }
        assert!(valid > 100 && invalid > 20, "{valid} giltiga och {invalid} ogiltiga");
    }

    /// Warping leaves flat areas flat: all filters sum to 128.
    #[test]
    fn forvrangning_lamnar_platta_ytor_platta() {
        let mut rng = Rng(89);
        let mut s = InterScratch::new();
        for bit_depth in [10u8, 12] {
            let mut scene = Scene::<u16>::new(64, 64, bit_depth, (1, 1));
            let values = [(1 << bit_depth) - 1, 1, 517];
            scene.refs.push(Some(Picture::flat(64, 64, (1, 1), values)));
            scene.gm_type = [AFFINE; 8];
            scene.gm_params[LAST_FRAME as usize] = [123456, -98765, ONE + 2000, -1500, 900, ONE - 2500];
            let mi = Mi { y_mode: GLOBALMV, ..inter_mi([LAST_FRAME, NONE], [[0, 0], [0, 0]], [EIGHTTAP, EIGHTTAP]) };
            scene.set_block(4, 4, BLOCK_32X32, mi);
            let mut b = block(4, 4, BLOCK_32X32);
            b.y_mode = GLOBALMV;
            for (plane, value) in values.into_iter().enumerate() {
                let (at, size) = scene.plane_block(plane, 4, 4, BLOCK_32X32);
                scene.cur.noise(bit_depth, &mut rng);
                scene.predict(&b, &mut s, plane, at, size, (4, 4));
                assert!(scene.block(plane, at, size).iter().all(|&v| v == value), "plan {plane}");
            }
        }
    }

    /// Intrabc fetches from the current picture, as it looks before the filters, and
    /// may read all the way to MiCols * 4 and MiRows * 4.
    #[test]
    fn intrabc_hamtar_ur_den_egna_bilden() {
        let mut rng = Rng(66);
        let mut s = InterScratch::new();
        for sub in ALL_SUBSAMPLING {
            for bit_depth in [8u8, 10, 12] {
                // The width 36 gives MiCols 10: what may be read is 40 wide.
                let mut scene = Scene::<u16>::new(36, 44, bit_depth, sub);
                assert_eq!((scene.mi_cols, scene.mi_rows), (10, 12));
                let max = (1 << bit_depth) - 1;
                // Whole pixels in luma; odd numbers give half pixels in the chroma planes.
                for (bsize, at4, mv) in [
                    (BLOCK_8X8, (6, 6), [-8 * 16, -8 * 20]),
                    (BLOCK_8X8, (6, 6), [-8 * 17, -8 * 21]),
                    (BLOCK_16X16, (4, 4), [-8 * 16, 8 * 3]),
                    // The source sticks out to the right of the picture's width but is within MiCols * 4.
                    (BLOCK_8X8, (8, 4), [-8 * 24, 8 * 16]),
                    // And here all the way outside: then the edge at MiCols * 4 applies.
                    (BLOCK_8X8, (8, 4), [-8 * 24, 8 * 21]),
                    (BLOCK_4X4, (9, 3), [-8 * 9, -8 * 5]),
                ] {
                    let (mi_row, mi_col) = at4;
                    scene.cur.noise(bit_depth, &mut rng);
                    let mi = intrabc_mi(mv);
                    scene.set_block(mi_row, mi_col, bsize, mi);
                    let mut b = block(mi_row, mi_col, bsize);
                    b.use_intrabc = true;
                    b.y_mode = 0;
                    let rnd = rounding_variables(u32::from(bit_depth), false);
                    for plane in 0..3 {
                        let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                        if size.0 < 4 || size.1 < 4 {
                            // The chroma planes for 4x4 blocks are not tested here.
                            continue;
                        }
                        let before = scene.cur.clone();
                        scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                        let (sub_x, sub_y) = scene.subs(plane);
                        // lastX and lastY for intrabc: MiCols * 4 and MiRows * 4 instead of the picture's dimensions.
                        let last_x = (((scene.mi_cols * 4) as i64 + i64::from(sub_x)) >> sub_x) - 1;
                        let last_y = (((scene.mi_rows * 4) as i64 + i64::from(sub_y)) >> sub_y) - 1;
                        let last = (last_x, last_y);
                        let (x, y, frame) = (at.0 as i64, at.1 as i64, (36, 44));
                        let (x, y, step_x, step_y) = skalning_efter_texten(x, y, mv, (sub_x, sub_y), frame, frame);
                        assert_eq!((step_x, step_y), (1024, 1024));
                        let (step, bilinear) = ((step_x, step_y), [BILINEAR, BILINEAR]);
                        let want = block_efter_texten(&before, plane, last, x, y, step, size.0, size.1, bilinear, rnd);
                        let want = clipped(want, max);
                        assert_eq!(scene.block(plane, at, size), want, "storlek {bsize} plan {plane} {sub:?} {mv:?}");
                        // Whole pixels are a pure copy.
                        if (i32::from(mv[1]) % (8 << sub_x), i32::from(mv[0]) % (8 << sub_y)) == (0, 0) {
                            let (dx, dy) = (i64::from(mv[1] >> (3 + sub_x)), i64::from(mv[0] >> (3 + sub_y)));
                            let from = (at.0 as i64 + dx, at.1 as i64 + dy);
                            assert_eq!(want, before.block_clamped(plane, from, size, last));
                        }
                    }
                }
            }
        }
        // By hand: 17 pixels up and 21 to the left in luma are 8.5 and 10.5
        // in the chroma plane, and BILINEAR gives the average of four pixels.
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.cur.noise(8, &mut rng);
        let before = scene.cur.clone();
        let mi = intrabc_mi([-8 * 17, -8 * 21]);
        scene.set_block(8, 8, BLOCK_8X8, mi);
        let mut b = block(8, 8, BLOCK_8X8);
        b.use_intrabc = true;
        scene.predict(&b, &mut s, 1, (16, 16), (4, 4), (8, 8));
        for y in 16..20 {
            for x in 16..20 {
                let get = |dx: usize, dy: usize| before.get(1, x - dx, y - dy);
                let sum = get(11, 9) + get(10, 9) + get(11, 8) + get(10, 8);
                assert_eq!(scene.cur.get(1, x, y), (sum + 2) >> 2);
            }
        }
    }

    /// References of another size than the picture, through the whole chain: all planes,
    /// one or two references, against the text.
    #[test]
    fn skalade_referenser_genom_hela_kedjan() {
        let mut rng = Rng(31);
        let mut s = InterScratch::new();
        // The picture is 96x80. The references: twice as large, one and a half
        // times, three quarters, and a sixteenth in width.
        let sizes = [(192, 160), (144, 100), (72, 60), (6, 80)];
        for sub in ALL_SUBSAMPLING {
            for bit_depth in [8u8, 10, 12] {
                let mut scene = Scene::<u16>::new(96, 80, bit_depth, sub);
                for (w, h) in sizes {
                    scene.refs.push(Some(Picture::random(w, h, sub, bit_depth, &mut rng)));
                }
                let max = (1 << bit_depth) - 1;
                let sizes = [BLOCK_4X4, BLOCK_8X8, BLOCK_16X8, BLOCK_32X32, BLOCK_64X64, BLOCK_4X16, BLOCK_64X16, BLOCK_128X128];
                for bsize in sizes {
                    for compound in [false, true] {
                        let (mi_row, mi_col) = aligned(&scene, bsize, &mut rng);
                        let refs = [rng.range(1, 4) as i8, if compound { rng.range(1, 4) as i8 } else { NONE }];
                        let mi = inter_mi(refs, random_mvs(&mut rng), random_filters(&mut rng));
                        scene.set_block(mi_row, mi_col, bsize, mi);
                        let b = block(mi_row, mi_col, bsize);
                        let rnd = rounding_variables(u32::from(bit_depth), compound);
                        for plane in 0..3 {
                            let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                            if size.0 < 2 || size.1 < 2 {
                                continue;
                            }
                            scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                            let p0 = preds_efter_texten(&scene, plane, at, size, &mi, 0, rnd);
                            let want: Vec<i32> = if compound {
                                let p1 = preds_efter_texten(&scene, plane, at, size, &mi, 1, rnd);
                                p0.iter().zip(&p1).map(|(a, c)| r2(a + c, 1 + rnd.post).clamp(0, max)).collect()
                            } else {
                                p0.into_iter().map(|v| v.clamp(0, max)).collect()
                            };
                            let what = format!("storlek {bsize} plan {plane} {sub:?} referenser {refs:?}");
                            assert_eq!(scene.block(plane, at, size), want, "{what}");
                        }
                    }
                }
            }
        }
    }

    /// By hand: a reference twice as large, read with BILINEAR without a
    /// vector, gives the average of the four pixels that each pixel covers.
    #[test]
    fn dubbelt_sa_stor_referens_for_hand() {
        let mut rng = Rng(32);
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.refs.push(Some(Picture::random(128, 128, (1, 1), 8, &mut rng)));
        scene.set_block(4, 8, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[0, 0], [0, 0]], [BILINEAR, BILINEAR]));
        let b = block(4, 8, BLOCK_16X16);
        let reference = scene.refs[0].clone().unwrap();
        for plane in 0..3 {
            let (at, size) = scene.plane_block(plane, 4, 8, BLOCK_16X16);
            scene.predict(&b, &mut s, plane, at, size, (4, 8));
            for y in at.1..at.1 + size.1 {
                for x in at.0..at.0 + size.0 {
                    let get = |dx: usize, dy: usize| reference.get(plane, 2 * x + dx, 2 * y + dy);
                    let sum = get(0, 0) + get(1, 0) + get(0, 1) + get(1, 1);
                    assert_eq!(scene.cur.get(plane, x, y), (sum + 2) >> 2, "plan {plane} ({x}, {y})");
                }
            }
        }
        // A flat reference stays flat, whatever the scale.
        for (w, h) in [(128, 128), (100, 37), (33, 127), (4, 4)] {
            scene.refs[0] = Some(Picture::flat(w, h, (1, 1), [201, 7, 99]));
            let mi = inter_mi([LAST_FRAME, NONE], [[-77, 131], [0, 0]], [EIGHTTAP_SHARP, EIGHTTAP_SMOOTH]);
            scene.set_block(4, 8, BLOCK_16X16, mi);
            for (plane, value) in [201, 7, 99].into_iter().enumerate() {
                let (at, size) = scene.plane_block(plane, 4, 8, BLOCK_16X16);
                scene.predict(&b, &mut s, plane, at, size, (4, 8));
                assert!(scene.block(plane, at, size).iter().all(|&v| v == value), "{w}x{h} plan {plane}");
            }
        }
    }

    /// A reference that is missing or cannot be used gives gray, without a
    /// panic.
    #[test]
    fn saknad_referens_ger_gratt() {
        let mut rng = Rng(41);
        let mut s = InterScratch::new();
        for (bit_depth, gray) in [(8u8, 128), (10, 512), (12, 2048)] {
            let mut scene = Scene::<u16>::new(64, 64, bit_depth, (1, 1));
            scene.cur.noise(bit_depth, &mut rng);
            let b = block(4, 4, BLOCK_16X16);
            let mut check = |scene: &mut Scene<u16>, mi: Mi, want: i32, what: &str| {
                scene.set_block(4, 4, BLOCK_16X16, mi);
                for plane in 0..3 {
                    let (at, size) = scene.plane_block(plane, 4, 4, BLOCK_16X16);
                    scene.predict(&b, &mut s, plane, at, size, (4, 4));
                    assert!(scene.block(plane, at, size).iter().all(|&v| v == want), "{what}, plan {plane}");
                }
            };
            // No reference at all.
            check(&mut scene, inter_mi([LAST_FRAME, NONE], [[5, 5], [0, 0]], [0, 0]), gray, "ingen referens");
            check(&mut scene, inter_mi([ALTREF_FRAME, LAST_FRAME], [[5, 5], [0, 0]], [0, 0]), gray, "två som saknas");
            // RefFrame outside what exists, and INTRA_FRAME without intrabc.
            for ref_frame in [INTRA_FRAME, NONE, 8, i8::MAX, i8::MIN] {
                check(&mut scene, inter_mi([ref_frame, NONE], [[5, 5], [0, 0]], [0, 0]), gray, "omöjlig referens");
            }
            // One of two is missing: the average of the one that exists and gray.
            scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [100, 100, 100])));
            let half = (100 + gray + 1) >> 1;
            check(&mut scene, inter_mi([LAST_FRAME, LAST2_FRAME], [[5, 5], [0, 0]], [0, 0]), half, "en av två");
            check(&mut scene, inter_mi([LAST2_FRAME, LAST_FRAME], [[5, 5], [0, 0]], [0, 0]), half, "en av två, omvänt");
            // The reference is more than twice as large as the picture, or less than
            // a sixteenth: that violates the requirements in 7.11.3.3.
            for (w, h) in [(129, 64), (64, 129), (3, 64), (64, 3)] {
                scene.refs[0] = Some(Picture::flat(w, h, (1, 1), [100, 100, 100]));
                check(&mut scene, inter_mi([LAST_FRAME, NONE], [[5, 5], [0, 0]], [0, 0]), gray, "för stor eller för liten");
            }
            for (w, h) in [(128, 128), (4, 4)] {
                scene.refs[0] = Some(Picture::flat(w, h, (1, 1), [100, 100, 100]));
                check(&mut scene, inter_mi([LAST_FRAME, NONE], [[5, 5], [0, 0]], [0, 0]), 100, "precis inom kraven");
            }
        }
        // A reference without chroma planes: luma is read, chroma becomes gray.
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        let luma = Picture::<u8>::flat(64, 64, (1, 1), [33, 0, 0]);
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[5, 5], [0, 0]], [0, 0]));
        let b = block(4, 4, BLOCK_16X16);
        let mut f = scene.frame();
        let empty = PlaneRef::from_slice(&[], 0, 0, 0);
        f.sources = only_reference(InterRef { planes: [luma.refs()[0], empty, empty], upscaled_width: 64, frame_height: 64 }, f.frame_width, f.frame_height);
        let mut cur = Picture::<u8>::new(128, 128, (1, 1));
        let mut planes = cur.muts();
        predict_inter(&f, &b, &mut s, &mut planes, 0, 16, 16, 16, 16, 4, 4);
        predict_inter(&f, &b, &mut s, &mut planes, 1, 8, 8, 8, 8, 4, 4);
        assert_eq!((cur.get(0, 20, 20), cur.get(1, 10, 10)), (33, 128));
        // The planes are smaller than the dimensions say: what exists is read, without a panic.
        f.sources = only_reference(InterRef { planes: luma.refs(), upscaled_width: 100, frame_height: 90 }, f.frame_width, f.frame_height);
        let mut planes = cur.muts();
        predict_inter(&f, &b, &mut s, &mut planes, 0, 100, 100, 16, 16, 4, 4);
        assert_eq!(cur.get(0, 110, 110), 33);
    }

    /// OBMC skips a neighbor whose reference is missing.
    #[test]
    fn obmc_utan_grannens_referens() {
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.refs.push(Some(Picture::flat(64, 64, (1, 1), [100, 60, 20])));
        scene.set_block(0, 4, BLOCK_16X16, inter_mi([LAST2_FRAME, NONE], [[3, 3], [0, 0]], [0, 0]));
        scene.set_block(4, 0, BLOCK_16X16, inter_mi([GOLDEN_FRAME, NONE], [[3, 3], [0, 0]], [0, 0]));
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[3, 3], [0, 0]], [0, 0]));
        let mut b = block(4, 4, BLOCK_16X16);
        b.motion_mode = OBMC;
        b.avail_u = true;
        b.avail_l = true;
        for (plane, value) in [100, 60, 20].into_iter().enumerate() {
            let (at, size) = scene.plane_block(plane, 4, 4, BLOCK_16X16);
            scene.predict(&b, &mut s, plane, at, size, (4, 4));
            assert!(scene.block(plane, at, size).iter().all(|&v| v == value));
        }
    }

    /// Calls that do not add up write nothing and do not crash.
    #[test]
    fn omojliga_anrop_skriver_ingenting() {
        let mut rng = Rng(42);
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(64, 64, 8, (1, 1));
        scene.refs.push(Some(Picture::random(64, 64, (1, 1), 8, &mut rng)));
        scene.set_block(4, 4, BLOCK_16X16, inter_mi([LAST_FRAME, NONE], [[3, 3], [0, 0]], [0, 0]));
        scene.cur.noise(8, &mut rng);
        let before = scene.cur.clone();
        let b = block(4, 4, BLOCK_16X16);
        let calls: [(usize, (usize, usize), (usize, usize), (usize, usize)); 12] = [
            // Planes that do not exist.
            (3, (16, 16), (16, 16), (4, 4)),
            (usize::MAX, (16, 16), (16, 16), (4, 4)),
            // Empty blocks and blocks that are too large.
            (0, (16, 16), (0, 16), (4, 4)),
            (0, (16, 16), (16, 0), (4, 4)),
            (0, (0, 0), (129, 16), (4, 4)),
            (0, (0, 0), (16, usize::MAX), (4, 4)),
            // The candidate is outside the grid.
            (0, (16, 16), (16, 16), (16, 4)),
            (0, (16, 16), (16, 16), (4, usize::MAX)),
            // The block is unreasonably far away.
            (0, (usize::MAX, 0), (16, 16), (4, 4)),
            (0, (0, usize::MAX - 3), (16, 16), (4, 4)),
            // The block does not fit in the plane (128x128 in luma, 64x64 in chroma).
            (0, (120, 16), (16, 16), (4, 4)),
            (1, (16, 60), (8, 8), (4, 4)),
        ];
        for (i, (plane, at, size, cand)) in calls.into_iter().enumerate() {
            scene.predict(&b, &mut s, plane, at, size, cand);
            for p in 0..3 {
                assert_eq!(scene.cur.data[p], before.data[p], "plan {plane} {at:?} {size:?} {cand:?}");
            }
            // inter_rows_needed does not know the dimensions of the planes; everything else
            // that is impossible gives no rows.
            let rows = scene.rows_needed(&b, &mut s, plane, at, size, cand);
            assert_eq!(rows.iter().flatten().count(), usize::from(i >= 10), "plan {plane} {at:?} {size:?} {cand:?}");
        }
        // The same call with a block that fits does write.
        scene.predict(&b, &mut s, 0, (16, 16), (16, 16), (4, 4));
        assert_ne!(scene.cur.data[0], before.data[0]);
    }

    /// Any values at all in all fields: no panic, and what is written
    /// is within the bit depth.
    #[test]
    fn vad_som_helst_ger_ingen_panik() {
        slumpade_anrop(999, 6000, false);
    }

    /// The same random calls, but everything read is within the bit depth: then
    /// the plain path and the best one give the same picture, whatever is in the fields.
    #[test]
    fn vagarna_ger_samma_bild_for_vad_som_helst() {
        slumpade_anrop(1001, 6000, true);
    }

    /// With `tame` the pictures are clipped to the bit depth before each call.
    fn slumpade_anrop(seed: u64, rounds: usize, tame: bool) {
        let mut rng = Rng(seed);
        let mut s = InterScratch::new();
        let sizes = [2usize, 4, 8, 16, 32, 64, 128];
        let odd_sizes = [0usize, 1, 3, 5, 7, 100, 127, 129, usize::MAX];
        let (mut calls, mut written, mut same) = (0, 0, 0);
        // Pictures to choose references from, for each of the planes'
        // subsamplings: some of 64x48 and the rest of all dimensions.
        let plane_subs = [(0u8, 0u8), (1, 0), (1, 1), (0, 1)];
        let pool: Vec<Vec<Picture<u16>>> = plane_subs
            .iter()
            .map(|&sub| {
                (0..12)
                    .map(|i| {
                        let (w, h) = if i < 3 { (64, 48) } else { (rng.range(1, 200) as usize, rng.range(1, 200) as usize) };
                        Picture::random(w, h, sub, if i % 2 == 0 { 12 } else { 16 }, &mut rng)
                    })
                    .collect()
            })
            .collect();
        let mut curs: Vec<Picture<u16>> = plane_subs.iter().map(|&sub| Picture::new(256, 256, sub)).collect();
        for round in 0..rounds {
            let sub = rng.pick(&[(0u8, 0u8), (1, 0), (1, 1), (0, 1), (1, 1), (3, 7)]);
            let bit_depth = rng.pick(&[8u8, 10, 12, 12, 0, 9, 200]);
            let mut frame = (64, 48);
            if rng.next() % 2 == 1 {
                frame = (rng.range(1, 90) as usize, rng.range(1, 90) as usize);
            }
            let (width, height) = frame;
            let plane_sub = (sub.0.min(1), sub.1.min(1));
            let which = plane_subs.iter().position(|&v| v == plane_sub).unwrap();
            let mut choose = || if rng.next() % 4 == 0 { None } else { Some(rng.range(0, 11) as usize) };
            let chosen: Vec<Option<usize>> = (0..7).map(|_| choose()).collect();
            let mut refs: Vec<Option<Picture<u16>>> = chosen.iter().map(|slot| slot.map(|i| pool[which][i].clone())).collect();
            let limit = (1u16 << bit_depth.clamp(8, 12)) - 1;
            if tame {
                for value in refs.iter_mut().flatten().flat_map(|picture| picture.data.iter_mut()).flatten() {
                    *value &= limit;
                }
            }
            // All pixels that can be read are within the bit depth: twelve bits,
            // and only the pictures with twelve-bit noise.
            let in_range = tame || (bit_depth == 12 && chosen.iter().flatten().all(|i| i % 2 == 0));
            let mi_cols = rng.range(1, 40) as usize;
            let mi_rows = rng.range(1, 40) as usize;
            let wild = round % 3 == 0;
            let mi: Vec<Mi> = (0..mi_rows * mi_cols)
                .map(|_| Mi {
                    mv: if wild { [wild_mv(&mut rng), wild_mv(&mut rng)] } else { random_mvs(&mut rng) },
                    ref_frame: [rng.range(-2, 9) as i8, rng.range(-2, 9) as i8],
                    mi_size: rng.range(0, 25) as u8,
                    y_mode: rng.pick(&[NEWMV, GLOBALMV, GLOBAL_GLOBALMV, 0]),
                    either: pair([rng.range(0, 6) as u8, rng.range(0, 6) as u8]),
                    ..Mi::default()
                })
                .collect();
            let mut gm_params = [[0i32; 6]; 8];
            for params in &mut gm_params {
                *params = if wild {
                    std::array::from_fn(|_| rng.any())
                } else {
                    random_model(&mut rng, 64, 9000)
                };
            }
            let gm_type: [u8; 8] = std::array::from_fn(|_| rng.range(0, 4) as u8);
            let order_hints: [i32; 8] = std::array::from_fn(|_| rng.any());
            let force_integer_mv = rng.next() % 8 == 0;
            let order_hint = rng.any();
            let settings = Settings {
                mi_rows,
                mi_cols,
                width,
                height,
                bit_depth,
                sub,
                force_integer_mv,
                gm_type,
                gm_params,
                order_hint,
                order_hints,
            };
            let mut f = frame_of(&refs, &mi, &settings);
            if round % 5 == 0 {
                // Dimensions that do not belong with the planes or the grid.
                f.frame_width = rng.pick(&[0usize, 1, 17, 4000, 1 << 16, (1 << 16) + 1, usize::MAX]);
                f.frame_height = rng.pick(&[0usize, 1, 17, 4000, 1 << 16, usize::MAX]);
                f.mi_rows = rng.pick(&[0usize, 3, 1000, usize::MAX]);
                f.mi_cols = rng.pick(&[0usize, 3, 1000, usize::MAX]);
                f.order_hint_bits = rng.pick(&[0u8, 1, 8, 9, 255]);
                f.enable_order_hint = rng.next() % 2 == 0;
                let mut sizes = || rng.pick(&[0usize, 1, 50, 4000, 1 << 16, usize::MAX]);
                let wild = std::array::from_fn(|i| {
                    let picture = refs.get(i)?.as_ref()?;
                    Some(InterRef { planes: picture.refs(), upscaled_width: sizes(), frame_height: sizes() })
                });
                f.sources = Sources::new(&wild, (f.frame_width, f.frame_height), sub);
            }
            let mut b = InterBlock {
                mi_row: rng.range(0, mi_rows as i32 + 1) as usize,
                mi_col: rng.range(0, mi_cols as i32 + 1) as usize,
                mi_size: rng.range(0, 25) as u8,
                y_mode: rng.pick(&[NEWMV, GLOBALMV, GLOBAL_GLOBALMV, 0, 255]),
                use_intrabc: rng.next() % 8 == 0,
                is_inter_intra: rng.next() % 4 == 0,
                interintra_mode: rng.range(0, 5) as u8,
                wedge_interintra: rng.next() % 2 == 0,
                wedge_index: rng.next() as u8,
                wedge_sign: rng.range(0, 3) as u8,
                mask_type: rng.range(0, 2) as u8,
                compound_type: rng.range(0, 6) as u8,
                motion_mode: rng.range(0, 3) as u8,
                num_samples: rng.pick(&[0usize, 1, 2, 3, 5, 8, 9, 10, usize::MAX]),
                cand_list: [[0; 4]; 8],
                avail_u: rng.next() % 2 == 0,
                avail_l: rng.next() % 2 == 0,
            };
            if wild {
                b.cand_list = std::array::from_fn(|_| std::array::from_fn(|_| rng.any()));
                if round % 2 == 0 {
                    b.mi_row = rng.pick(&[0usize, 1, 1 << 30, usize::MAX]);
                }
            } else {
                // Candidates that match the block's own vector, so that
                // the estimate is often valid.
                let mv = if b.mi_row < mi_rows && b.mi_col < mi_cols { mi[b.mi_row * mi_cols + b.mi_col].mv[0] } else { [0, 0] };
                let mut probe = b.clone();
                probe.mi_size = b.mi_size.min(21);
                probe.mi_row = b.mi_row.min(100);
                probe.mi_col = b.mi_col.min(100);
                warp_samples(&mut rng, &mut probe, mv, 30);
                b.cand_list = probe.cand_list;
                b.num_samples = probe.num_samples;
            }
            // The picture being decoded: noise, new now and then.
            let cur = &mut curs[which];
            if round % 64 < 4 {
                cur.noise(12, &mut rng);
            }
            if tame {
                for value in cur.data.iter_mut().flatten() {
                    *value &= limit;
                }
            }
            let max = (1 << bit_depth.clamp(8, 12)) - 1;
            for _ in 0..3 {
                calls += 1;
                // Mostly calls that add up, so that everything behind the checks is tested.
                let plane = if rng.next() % 16 == 0 { 3 } else { rng.range(0, 2) as usize };
                let mut size = || if rng.next() % 8 == 0 { rng.pick(&odd_sizes) } else { rng.pick(&sizes) };
                let (w, h) = (size(), size());
                let far = rng.next() % 8 == 0;
                let mut place = || if far { rng.range(0, 400) as usize } else { 4 * rng.range(0, 16) as usize };
                let (x, y) = (place(), place());
                let cand = (rng.range(0, mi_rows as i32) as usize, rng.range(0, mi_cols as i32) as usize);
                let before = if plane < 3 { cur.data[plane].clone() } else { Vec::new() };
                let _ = inter_rows_needed(&f, &b, &mut s, plane, x, y, w, h, cand.0, cand.1);
                let mut plain = cur.clone();
                predict_inter_at(Way::PLAIN, &f, &b, &mut s, &mut plain.muts(), plane, x, y, w, h, cand.0, cand.1);
                let mut planes = cur.muts();
                predict_inter(&f, &b, &mut s, &mut planes, plane, x, y, w, h, cand.0, cand.1);
                // The paths give the same picture when what was read is within
                // the bit depth. Otherwise the numbers overflow in different ways.
                if in_range {
                    same += 1;
                    assert!(plain.data == cur.data, "varv {round}: vägarna ger olika bilder, plan {plane} {w}x{h} vid ({x}, {y}) {b:?}");
                }
                if plane < 3 {
                    // Only the block has changed. What was written is within
                    // the bit depth when what was read was (a pure copy
                    // is not clipped) and nothing has been blended with the noise in the picture.
                    let after = &cur.data[plane];
                    let stride = cur.width[plane];
                    written += usize::from(before != *after);
                    let mixed = b.is_inter_intra || b.motion_mode == OBMC;
                    for (py, (old, new)) in before.chunks_exact(stride).zip(after.chunks_exact(stride)).enumerate() {
                        if py < y || py >= y.saturating_add(h) {
                            assert!(old == new, "varv {round}: skrev utanför rutan på rad {py}");
                            continue;
                        }
                        for (px, (o, n)) in old.iter().zip(new).enumerate() {
                            let inside = px >= x && px < x.saturating_add(w);
                            assert!(inside || o == n, "varv {round}: skrev utanför rutan vid ({px}, {py})");
                            let fine = !inside || o == n || mixed || !in_range || i32::from(*n) <= max;
                            assert!(fine, "varv {round}: {n} över {max}");
                        }
                    }
                }
            }
        }
        // The test gets past the checks at the start: most calls write something.
        assert!(written * 2 > calls, "{written} av {calls}");
        assert!(same == calls || !tame);
    }

    /// The rows below those that `inter_rows_needed` states are never read:
    /// the prediction is the same when they are replaced, for ordinary blocks, two
    /// references, scaled references, OBMC and warping.
    #[test]
    fn raderna_som_behovs_racker() {
        let mut rng = Rng(123);
        let mut s = InterScratch::new();
        let mut seen = [0usize; 5];
        for round in 0..400 {
            let sub = rng.pick(&ALL_SUBSAMPLING);
            let mut scene = Scene::<u8>::new(128, 128, 8, sub);
            scene.refs.push(Some(Picture::random(128, 128, sub, 8, &mut rng)));
            scene.refs.push(Some(Picture::random(128, 128, sub, 8, &mut rng)));
            scene.refs.push(Some(Picture::random(176, 144, sub, 8, &mut rng)));
            scene.gm_type = [ROTZOOM; 8];
            scene.gm_params[LAST_FRAME as usize] = random_model(&mut rng, 20, 2000);
            let blocks = random_layout(&mut scene, &mut rng);
            let (mi_row, mi_col, bsize) = rng.pick(&blocks);
            let big = NUM_4X4_BLOCKS_WIDE[usize::from(bsize)] >= 2 && NUM_4X4_BLOCKS_HIGH[usize::from(bsize)] >= 2;
            let kind = if big { round % 5 } else { round % 2 };
            seen[kind] += 1;
            let refs = [rng.pick(&THREE_REFS), NONE];
            let mut mi = inter_mi(refs, random_mvs(&mut rng), random_filters(&mut rng));
            let mut b = block(mi_row, mi_col, bsize);
            b.avail_u = mi_row > 0;
            b.avail_l = mi_col > 0;
            match kind {
                1 => mi.ref_frame[1] = rng.pick(&[LAST_FRAME, LAST2_FRAME, LAST3_FRAME]),
                2 => b.motion_mode = OBMC,
                3 => {
                    mi.ref_frame[0] = LAST_FRAME;
                    mi.y_mode = GLOBALMV;
                    b.y_mode = GLOBALMV;
                }
                4 => {
                    mi.ref_frame[0] = LAST_FRAME;
                    b.motion_mode = LOCALWARP;
                    warp_samples(&mut rng, &mut b, mi.mv[0], 12);
                }
                _ => {}
            }
            scene.set_block(mi_row, mi_col, bsize, mi);
            let saved = scene.refs.clone();
            for plane in 0..3 {
                let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                if size.0 < 4 || size.1 < 4 {
                    continue;
                }
                let rows = scene.rows_needed(&b, &mut s, plane, at, size, (mi_row, mi_col));
                scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                let first = scene.block(plane, at, size);
                // Replace everything below the rows needed, and the whole plane in
                // the references that must not be read at all.
                for (slot, picture) in scene.refs.iter_mut().enumerate() {
                    let picture = picture.as_mut().unwrap();
                    let keep = rows[slot].map_or(0, |row| row + 1);
                    assert!(keep <= picture.height[plane]);
                    let width = picture.width[plane];
                    for value in &mut picture.data[plane][keep * width..] {
                        *value = (rng.next() & 255) as u8;
                    }
                }
                assert!(rows[3..].iter().all(|row| row.is_none()));
                if kind == 0 {
                    assert_eq!(rows.iter().flatten().count(), 1);
                }
                // LocalWarpParams is recomputed in plane 0: the same order as before.
                let again = scene.rows_needed(&b, &mut s, plane, at, size, (mi_row, mi_col));
                assert_eq!(rows, again);
                scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                let what = format!("varv {round} sort {kind} storlek {bsize} plan {plane} {sub:?} rader {rows:?}");
                assert_eq!(scene.block(plane, at, size), first, "{what}");
                scene.refs = saved.clone();
            }
        }
        assert!(seen.iter().all(|&count| count > 20), "{seen:?}");
    }

    /// The row dependency by hand.
    #[test]
    fn raderna_som_behovs_for_hand() {
        let mut rng = Rng(124);
        let mut s = InterScratch::new();
        let mut scene = Scene::<u8>::new(128, 128, 8, (1, 1));
        scene.refs.push(Some(Picture::random(128, 128, (1, 1), 8, &mut rng)));
        scene.refs.push(Some(Picture::random(256, 256, (1, 1), 8, &mut rng)));
        let b = block(4, 4, BLOCK_16X16);
        let mut rows = |scene: &mut Scene<u8>, mi: Mi, plane: usize| {
            scene.set_block(4, 4, BLOCK_16X16, mi);
            let (at, size) = scene.plane_block(plane, 4, 4, BLOCK_16X16);
            scene.rows_needed(&b, &mut s, plane, at, size, (4, 4))
        };
        let single = |mv: Mv| inter_mi([LAST_FRAME, NONE], [mv, [0, 0]], [EIGHTTAP, EIGHTTAP]);
        let only = |row: usize| [Some(row), None, None, None, None, None, None];
        // Whole pixels: the block's own rows, moved. The block begins at row 16.
        assert_eq!(rows(&mut scene, single([8 * 5, 0]), 0), only(16 + 5 + 15));
        assert_eq!(rows(&mut scene, single([8 * 5, 3]), 0), only(16 + 5 + 15));
        assert_eq!(rows(&mut scene, single([-8 * 5, 0]), 0), only(16 - 5 + 15));
        // Vertical fraction: four more rows below (and three above).
        assert_eq!(rows(&mut scene, single([8 * 5 + 4, 0]), 0), only(16 + 5 + 15 + 4));
        assert_eq!(rows(&mut scene, single([8 * 5 - 1, 0]), 0), only(16 + 4 + 15 + 4));
        // The chroma plane: row 8, the vector halved to 2.5 pixels, eight rows.
        assert_eq!(rows(&mut scene, single([8 * 5, 0]), 1), only(8 + 2 + 7 + 4));
        assert_eq!(rows(&mut scene, single([8 * 6, 0]), 2), only(8 + 3 + 7));
        // Never outside the plane.
        assert_eq!(rows(&mut scene, single([i16::MAX, 0]), 0), only(127));
        assert_eq!(rows(&mut scene, single([i16::MIN, 0]), 0), only(0));
        assert_eq!(rows(&mut scene, single([i16::MAX, 0]), 1), only(63));
        // Reference twice as large: row 16.5 * 2 - 0.5 = 32.5 and 15 steps of
        // two rows, plus four for the filter.
        let scaled = inter_mi([LAST2_FRAME, NONE], [[0, 0], [0, 0]], [EIGHTTAP, EIGHTTAP]);
        assert_eq!(rows(&mut scene, scaled, 0), [None, Some(32 + 30 + 4), None, None, None, None, None]);
        // Two references.
        let both = inter_mi([LAST2_FRAME, LAST_FRAME], [[0, 0], [8 * 2, 0]], [EIGHTTAP, EIGHTTAP]);
        assert_eq!(rows(&mut scene, both, 0), [Some(16 + 2 + 15), Some(66), None, None, None, None, None]);
        // A missing reference is not read.
        assert_eq!(rows(&mut scene, inter_mi([GOLDEN_FRAME, NONE], [[0, 0], [0, 0]], [0, 0]), 0), [None; 7]);
        // Global warping with the identity: the middle of each 8x8 piece
        // is at row 4 of the piece, and seven rows below it are read.
        scene.gm_type = [ROTZOOM; 8];
        let global = Mi { y_mode: GLOBALMV, ..single([0, 0]) };
        scene.set_block(4, 4, BLOCK_16X16, global);
        let mut b = block(4, 4, BLOCK_16X16);
        b.y_mode = GLOBALMV;
        assert_eq!(scene.rows_needed(&b, &mut s, 0, (16, 16), (16, 16), (4, 4)), only(16 + 8 + 4 + 7));
        // OBMC: the neighbor to the left points further down than the block itself.
        b.y_mode = NEWMV;
        b.motion_mode = OBMC;
        b.avail_l = true;
        scene.set_block(4, 0, BLOCK_16X16, single([8 * 30, 0]));
        scene.set_block(4, 4, BLOCK_16X16, single([0, 0]));
        assert_eq!(scene.rows_needed(&b, &mut s, 0, (16, 16), (16, 16), (4, 4)), only(16 + 30 + 15));
        b.avail_l = false;
        assert_eq!(scene.rows_needed(&b, &mut s, 0, (16, 16), (16, 16), (4, 4)), only(16 + 15));
        // Intrabc reads only the current picture.
        b.motion_mode = SIMPLE;
        b.use_intrabc = true;
        assert_eq!(scene.rows_needed(&b, &mut s, 0, (16, 16), (16, 16), (4, 4)), [None; 7]);
    }

    /// Eight bits give the same picture in one byte per pixel as in two, and one byte
    /// per pixel counts as eight bits whatever the picture claims.
    #[test]
    fn atta_bitar_i_en_eller_tva_byte() {
        let mut rng = Rng(808);
        let mut s = InterScratch::new();
        for round in 0..60 {
            let sub = rng.pick(&ALL_SUBSAMPLING);
            let mut wide = Scene::<u16>::new(128, 128, 8, sub);
            for (w, h) in [(128, 128), (128, 128), (176, 144)] {
                wide.refs.push(Some(Picture::random(w, h, sub, 8, &mut rng)));
            }
            wide.cur.noise(8, &mut rng);
            wide.gm_type = [ROTZOOM; 8];
            wide.gm_params[LAST_FRAME as usize] = random_model(&mut rng, 20, 2000);
            wide.order_hint = 10;
            wide.order_hints = [0, 9, 8, 13, 0, 0, 0, 0];
            let blocks = random_layout(&mut wide, &mut rng);
            let (mi_row, mi_col, bsize) = rng.pick(&blocks);
            let big = luma_size(bsize).0 >= 8 && luma_size(bsize).1 >= 8;
            let mut mi = inter_mi([rng.pick(&THREE_REFS), NONE], random_mvs(&mut rng), random_filters(&mut rng));
            let mut b = block(mi_row, mi_col, bsize);
            b.avail_u = mi_row > 0;
            b.avail_l = mi_col > 0;
            b.wedge_index = rng.range(0, 15) as u8;
            b.interintra_mode = rng.range(0, 3) as u8;
            match if big { round % 8 } else { 0 } {
                1 => {
                    mi.ref_frame[1] = rng.pick(&THREE_REFS);
                    b.compound_type = rng.pick(&[COMPOUND_AVERAGE, COMPOUND_DISTANCE, COMPOUND_DIFFWTD, COMPOUND_WEDGE]);
                }
                2 => b.motion_mode = OBMC,
                3 => {
                    mi.y_mode = GLOBALMV;
                    b.y_mode = GLOBALMV;
                }
                4 => {
                    b.motion_mode = LOCALWARP;
                    warp_samples(&mut rng, &mut b, mi.mv[0], 12);
                }
                5 => {
                    mi.ref_frame[1] = INTRA_FRAME;
                    b.is_inter_intra = true;
                    b.wedge_interintra = rng.next() % 2 == 0;
                    b.compound_type = if b.wedge_interintra { COMPOUND_WEDGE } else { COMPOUND_INTRA };
                }
                6 => {
                    mi = intrabc_mi([-8 * 40, 16 * rng.range(-3, 3) as i16]);
                    b.use_intrabc = true;
                }
                _ => {}
            }
            wide.set_block(mi_row, mi_col, bsize, mi);

            // The same picture with one byte per pixel, which claims to have twelve bits.
            let narrow_picture = |picture: &Picture<u16>| Picture::<u8> {
                data: std::array::from_fn(|p| picture.data[p].iter().map(|&v| v as u8).collect()),
                width: picture.width,
                height: picture.height,
            };
            let mut narrow = Scene::<u8> {
                refs: wide.refs.iter().map(|r| r.as_ref().map(narrow_picture)).collect(),
                cur: narrow_picture(&wide.cur),
                mi: wide.mi.clone(),
                set: Settings { bit_depth: if round % 2 == 0 { 8 } else { 12 }, ..wide.set },
            };
            for plane in 0..3 {
                let (at, size) = wide.plane_block(plane, mi_row, mi_col, bsize);
                if size.0 < 4 || size.1 < 4 {
                    continue;
                }
                wide.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                narrow.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                assert_eq!(wide.cur.plane(plane), narrow.cur.plane(plane), "varv {round} plan {plane} {sub:?} {b:?}");
            }
        }
    }

    #[test]
    fn ett_vanligt_block_ar_grundvardet() {
        let b = InterBlock::default();
        assert_eq!((b.compound_type, b.motion_mode), (COMPOUND_AVERAGE, SIMPLE));
        assert!(!b.use_intrabc && !b.is_inter_intra && !b.avail_u && !b.avail_l);
    }

    /// With intrabc only the vector and the source block count. What the syntax sets
    /// (BILINEAR, one reference, neither OBMC, warping nor inter-intra)
    /// does not matter if it is wrong, and nothing outside the source block
    /// affects the result. Half a pixel takes one more row or column.
    #[test]
    fn intrabc_laser_bara_kallrutan() {
        let mut rng = Rng(67);
        let mut s = InterScratch::new();
        for sub in ALL_SUBSAMPLING {
            let mut scene = Scene::<u16>::new(64, 64, 10, sub);
            for (bsize, at4, mv) in [
                (BLOCK_8X8, (10, 10), [-8 * 16, -8 * 20]),
                (BLOCK_8X8, (10, 10), [-8 * 17, -8 * 21]),
                (BLOCK_16X16, (8, 8), [-8 * 19, 8 * 3]),
                (BLOCK_16X8, (12, 4), [-8 * 24, 8 * 9]),
            ] {
                let (mi_row, mi_col) = at4;
                scene.cur.noise(10, &mut rng);
                let before = scene.cur.clone();
                let mut b = block(mi_row, mi_col, bsize);
                b.use_intrabc = true;
                b.y_mode = 0;
                for plane in 0..3 {
                    let (at, size) = scene.plane_block(plane, mi_row, mi_col, bsize);
                    scene.set_block(mi_row, mi_col, bsize, intrabc_mi(mv));
                    scene.cur = before.clone();
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    let want = scene.block(plane, at, size);
                    let what = format!("storlek {bsize} plan {plane} {sub:?} {mv:?}");

                    // Everything the syntax sets is wrong.
                    let mut wrong = inter_mi([LAST_FRAME, ALTREF_FRAME], [mv, [77, -33]], [EIGHTTAP_SHARP, EIGHTTAP_SMOOTH]);
                    wrong.y_mode = GLOBALMV;
                    scene.set_block(mi_row, mi_col, bsize, wrong);
                    let mut sloppy = b.clone();
                    sloppy.y_mode = GLOBALMV;
                    sloppy.motion_mode = if plane == 1 { OBMC } else { LOCALWARP };
                    warp_samples(&mut rng, &mut sloppy, mv, 12);
                    sloppy.is_inter_intra = true;
                    sloppy.compound_type = COMPOUND_DIFFWTD;
                    sloppy.avail_u = true;
                    sloppy.avail_l = true;
                    scene.cur = before.clone();
                    scene.predict(&sloppy, &mut s, plane, at, size, (mi_row, mi_col));
                    assert_eq!(scene.block(plane, at, size), want, "fel fält: {what}");
                    assert_eq!(scene.rows_needed(&sloppy, &mut s, plane, at, size, (mi_row, mi_col)), [None; 7]);
                    scene.set_block(mi_row, mi_col, bsize, intrabc_mi(mv));

                    // New noise everywhere except in the source block.
                    let (sub_x, sub_y) = scene.subs(plane);
                    let (dx, dy) = ((2 * i32::from(mv[1])) >> sub_x, (2 * i32::from(mv[0])) >> sub_y);
                    let (left, top) = (at.0 as i32 + (dx >> 4), at.1 as i32 + (dy >> 4));
                    let right = left + size.0 as i32 - 1 + i32::from(dx & 15 != 0);
                    let bottom = top + size.1 as i32 - 1 + i32::from(dy & 15 != 0);
                    scene.cur = before.clone();
                    let mut changed = 0;
                    for y in 0..scene.cur.height[plane] {
                        for x in 0..scene.cur.width[plane] {
                            if !(left..=right).contains(&(x as i32)) || !(top..=bottom).contains(&(y as i32)) {
                                scene.cur.set(plane, x, y, rng.range(0, 1023));
                                changed += 1;
                            }
                        }
                    }
                    let kept = scene.cur.width[plane] * scene.cur.height[plane] - changed;
                    assert_eq!(kept as i32, (right - left + 1) * (bottom - top + 1), "{what}");
                    scene.predict(&b, &mut s, plane, at, size, (mi_row, mi_col));
                    assert_eq!(scene.block(plane, at, size), want, "utanför källrutan: {what}");
                }
            }
        }
    }

    /// What is fetched always comes from within the limits of the source. Every pixel has
    /// its own value, so the value shows where it was read.
    #[test]
    fn hamtningen_haller_sig_inom_kallans_granser() {
        let mut picture = Picture::<u16>::new(40, 30, (0, 0));
        for y in 0..30 {
            for x in 0..40 {
                picture.set(0, x, y, (y * 64 + x) as i32);
            }
        }
        let whole = || source_of(&picture, (39, 29), (NO_SCALE, NO_SCALE));
        // The 8x4 block at (20, 10) with the vector 3 up and 7.5 to the left: the source
        // begins at (12, 7) and takes one more column for the half pixel.
        let mut plan = RefPlan::new(whole(), 20, 10, [-24, -60], 0, 0);
        plan.narrow_to_block(8, 4);
        let src = &plan.src;
        assert_eq!((src.first_x, src.last_x, src.first_y, src.last_y), (12, 20, 7, 10));
        let mut edge = [0u16; MAX_SIZE + 7];
        for row in -6..36 {
            for start in -12..44 {
                for len in [1usize, 4, 8, 15] {
                    let line = fetch(src, row, start, len, &mut edge);
                    assert_eq!(line.len(), len);
                    for (i, value) in line.iter().enumerate() {
                        let want = row.clamp(7, 10) * 64 + (start + i as i32).clamp(12, 20);
                        assert_eq!(i32::from(*value), want, "rad {row} från {start}");
                    }
                }
            }
        }
        // Sources that stick out of the picture shrink into it, also when none
        // of the source is in the picture.
        for (x, y, mv, want) in [
            (0usize, 0usize, [-12i16, -28i16], (0, 4, 0, 2)),
            (36, 28, [40, 44], (39, 39, 29, 29)),
            (0, 0, [-800, -800], (0, 0, 0, 0)),
            (16, 8, [0, 0], (16, 23, 8, 11)),
        ] {
            let mut plan = RefPlan::new(whole(), x, y, mv, 0, 0);
            plan.narrow_to_block(8, 4);
            let src = &plan.src;
            assert_eq!((src.first_x, src.last_x, src.first_y, src.last_y), want, "({x}, {y}) {mv:?}");
        }
    }

    /// The widths the kernels are tested with: all narrow ones, and those around the steps of
    /// 4, 8, 16 and 32 pixels that the handwritten paths take.
    fn kernel_widths() -> Vec<usize> {
        (1..=34).chain([40, 47, 48, 49, 63, 64, 65, 96, 127, 128]).collect()
    }

    /// The kinds of input that `extremes` gives.
    const SORTS: usize = 20;

    /// Values to test a kernel with. Kind 0 is random between `low` and
    /// `high`, 1 only `high`, 2 only `low` and 3 the two at random. The kinds
    /// from 4 put `high` where the filter's tap is positive and `low` where it
    /// is negative (from 12 the other way around), offset one step per kind: then
    /// the sums reach their extremes. `along` is the position along the filter.
    fn extremes(len: usize, along: impl Fn(usize) -> usize, taps: &[i16; 8], (low, high): (i32, i32), sort: usize, rng: &mut Rng) -> Vec<i32> {
        (0..len)
            .map(|i| match sort {
                0 => rng.range(low, high),
                1 => high,
                2 => low,
                3 => rng.pick(&[low, high]),
                _ => {
                    let tap = taps[(along(i) + sort) % 8];
                    if (tap > 0) == (sort < 12) { high } else { low }
                }
            })
            .collect()
    }

    fn pixels<P: Pixel>(values: &[i32]) -> Vec<P> {
        values.iter().map(|&v| P::from_i32(v)).collect()
    }

    fn words(values: &[i32]) -> Vec<i16> {
        values.iter().map(|&v| i16::try_from(v).unwrap()).collect()
    }

    /// The kinds to go through for a width: all for a few widths, otherwise one
    /// at random.
    fn sorts_for(w: usize, rng: &mut Rng) -> Vec<usize> {
        if [4, 8, 16, 40].contains(&w) { (0..SORTS).collect() } else { vec![rng.range(0, SORTS as i32 - 1) as usize] }
    }

    /// The smallest and largest that the horizontal filter gives, before `bias`.
    fn range_after_h(bit_depth: u32) -> (i32, i32) {
        let rnd = rounding_variables(bit_depth, false);
        let max = (1 << bit_depth) - 1;
        (round2(-56 * max, rnd.round0), round2(184 * max, rnd.round0))
    }

    /// The smallest and largest in the working memory with two references.
    fn range_of_two(bit_depth: u32) -> (i32, i32) {
        let rnd = rounding_variables(bit_depth, true);
        let (low, high) = range_after_h(bit_depth);
        (round2(184 * low - 56 * high, rnd.round1) - PRED_BIAS, round2(184 * high - 56 * low, rnd.round1) - PRED_BIAS)
    }

    fn kernel_filter_h<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(21);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            let round0 = rounding_variables(bit_depth, false).round0;
            for filter in SUBPEL_FILTERS.iter().flatten() {
                for n in tap_pairs(filter)..=4 {
                    for w in kernel_widths() {
                        for sort in sorts_for(w, &mut rng) {
                            let rows = rng.range(1, 3) as usize;
                            let (x0, y0) = (n - 1 + rng.range(0, 2) as usize, rng.range(0, 1) as usize);
                            // The plane ends where the filter stops reading.
                            let (pw, ph) = (x0 + w + n, y0 + rows);
                            let data: Vec<P> = pixels(&extremes(pw * ph, |i| i % pw, filter, (0, max), sort, &mut rng));
                            let src = PlaneRef::from_slice(&data, pw, pw, ph);
                            let bias = rng.pick(&[0, PRED_BIAS]);
                            let run = |way: Way| {
                                let mut out = vec![0x5555i16; w * rows];
                                filter_h(way, &src, x0, y0, w, rows, filter, n, round0, bias, &mut out);
                                out
                            };
                            assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{bit_depth} bitar, {filter:?}, {n} par, bredd {w}, sort {sort}");
                        }
                    }
                }
            }
        }
    }

    /// The horizontal filter: the best path gives the same numbers as the plain one, for
    /// all filters, widths and bit depths, also when the sums are at their largest.
    #[test]
    fn karnan_for_vagratt_filter() {
        kernel_filter_h::<u8>(&[8]);
        kernel_filter_h::<u16>(&[8, 10, 12]);
    }

    /// The vertical filter over the intermediate result.
    #[test]
    fn karnan_for_lodratt_filter_ur_mellanresultatet() {
        let mut rng = Rng(22);
        for bit_depth in [8, 10, 12] {
            for compound in [false, true] {
                let rnd = rounding_variables(bit_depth, compound);
                let bias = if compound { PRED_BIAS } else { 0 };
                for filter in SUBPEL_FILTERS.iter().flatten() {
                    for n in tap_pairs(filter)..=4 {
                        for w in kernel_widths() {
                            for sort in sorts_for(w, &mut rng) {
                                let h = if sort >= 4 { 8 } else { rng.range(1, 9) as usize };
                                let rows = h + 2 * n - 1;
                                let inter = words(&extremes(w * rows, |i| i / w, filter, range_after_h(bit_depth), sort, &mut rng));
                                let run = |way: Way| {
                                    let mut out = vec![0x5555i16; w * h];
                                    filter_v_inter(way, &inter, w, h, filter, n, rnd.round1, bias, &mut out);
                                    out
                                };
                                let what = format!("{bit_depth} bitar, två: {compound}, {filter:?}, {n} par, {w}x{h}, sort {sort}");
                                assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{what}");
                            }
                        }
                    }
                }
            }
        }
    }

    fn kernel_filter_v_pixels<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(23);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            for compound in [false, true] {
                let rnd = rounding_variables(bit_depth, compound);
                let bias = if compound { PRED_BIAS } else { 0 };
                let shift = rnd.round0 + rnd.round1 - FILTER_BITS as u32;
                for filter in SUBPEL_FILTERS.iter().flatten() {
                    for n in tap_pairs(filter)..=4 {
                        for w in kernel_widths() {
                            for sort in sorts_for(w, &mut rng) {
                                let h = if sort >= 4 { 8 } else { rng.range(1, 9) as usize };
                                let (x0, y0) = (rng.range(0, 2) as usize, n - 1 + rng.range(0, 1) as usize);
                                // The plane ends where the filter stops reading.
                                let (pw, ph) = (x0 + w, y0 + h + n);
                                let data: Vec<P> = pixels(&extremes(pw * ph, |i| i / pw, filter, (0, max), sort, &mut rng));
                                let src = PlaneRef::from_slice(&data, pw, pw, ph);
                                let run = |way: Way| {
                                    let mut out = vec![0x5555i16; w * h];
                                    filter_v_pixels(way, &src, x0, y0, w, h, filter, n, shift, bias, &mut out);
                                    out
                                };
                                let what = format!("{bit_depth} bitar, två: {compound}, {filter:?}, {n} par, {w}x{h}, sort {sort}");
                                assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{what}");
                            }
                        }
                    }
                }
            }
        }
    }

    /// The vertical filter straight from the plane.
    #[test]
    fn karnan_for_lodratt_filter_ur_planet() {
        kernel_filter_v_pixels::<u8>(&[8]);
        kernel_filter_v_pixels::<u16>(&[8, 10, 12]);
    }

    fn kernel_copy_scaled<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(24);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            for compound in [false, true] {
                let post = rounding_variables(bit_depth, compound).post;
                let bias = if compound { PRED_BIAS } else { 0 };
                for w in kernel_widths() {
                    for sort in 0..4 {
                        let h = rng.range(1, 4) as usize;
                        let (x0, y0) = (rng.range(0, 2) as usize, rng.range(0, 1) as usize);
                        let (pw, ph) = (x0 + w, y0 + h);
                        let data: Vec<P> = pixels(&extremes(pw * ph, |i| i, &[0; 8], (0, max), sort, &mut rng));
                        let src = PlaneRef::from_slice(&data, pw, pw, ph);
                        let run = |way: Way| {
                            let mut out = vec![0x5555i16; w * h];
                            copy_scaled(way, &src, x0, y0, w, h, post, bias, &mut out);
                            out
                        };
                        assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{bit_depth} bitar, två: {compound}, {w}x{h}, sort {sort}");
                    }
                }
            }
        }
    }

    /// The copy to the working memory.
    #[test]
    fn karnan_for_kopia_till_arbetsminnet() {
        kernel_copy_scaled::<u8>(&[8]);
        kernel_copy_scaled::<u16>(&[8, 10, 12]);
    }

    /// Runs `put` on a block in the middle of a plane filled with a known value, and
    /// gives the whole plane: then what is written outside the block shows too.
    fn framed<P: Pixel>(w: usize, h: usize, max: i32, put: impl Fn(&mut PlaneMut<'_, P>, usize, usize)) -> Vec<i32> {
        let (x, y) = (3, 1);
        let (pw, ph) = (w + 5, h + 2);
        let mut data = vec![P::from_i32(max ^ 0x55); pw * ph];
        put(&mut PlaneMut::from_slice(&mut data, pw, pw, ph), x, y);
        data.iter().map(|v| v.to_i32()).collect()
    }

    fn kernel_put_clip<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(25);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            for shift in [0u32, 2, 4] {
                // Everything that fits in 16 bits with the rounding added, and
                // denser around what becomes a pixel.
                let whole = (i32::from(i16::MIN), i32::from(i16::MAX) - ((1 << shift) >> 1));
                let near = (-(8 << shift), ((max + 8) << shift).min(whole.1));
                for w in kernel_widths() {
                    for sort in 0..8 {
                        let h = rng.range(1, 4) as usize;
                        let pred = words(&extremes(w * h, |i| i, &[0; 8], if sort < 4 { whole } else { near }, sort % 4, &mut rng));
                        let run = |way: Way| framed::<P>(w, h, max, |dst, x, y| put_clip(way, &pred, w, h, shift, dst, x, y, max));
                        assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{bit_depth} bitar, skift {shift}, {w}x{h}, sort {sort}");
                    }
                }
            }
        }
    }

    /// Rounding and clipping for a single reference.
    #[test]
    fn karnan_for_en_referens() {
        kernel_put_clip::<u8>(&[8]);
        kernel_put_clip::<u16>(&[8, 10, 12]);
    }

    fn kernel_put_weighted<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(26);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            let post = rounding_variables(bit_depth, true).post;
            let mut cases = vec![((1, 1), 1 + post)];
            for pair in QUANT_DIST_LOOKUP {
                let (a, b) = (i32::from(pair[0]), i32::from(pair[1]));
                cases.extend([((a, b), 4 + post), ((b, a), 4 + post)]);
            }
            for (weights, shift) in cases {
                for w in kernel_widths() {
                    for sort in 0..4 {
                        let h = rng.range(1, 4) as usize;
                        let range = range_of_two(bit_depth);
                        let pred0 = words(&extremes(w * h, |i| i, &[0; 8], range, sort, &mut rng));
                        let pred1 = words(&extremes(w * h, |i| i, &[0; 8], range, if sort == 0 { 0 } else { rng.range(1, 3) as usize }, &mut rng));
                        let run = |way: Way| {
                            framed::<P>(w, h, max, |dst, x, y| put_weighted(way, &pred0, &pred1, w, h, weights, shift, PRED_BIAS, dst, x, y, max))
                        };
                        assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{bit_depth} bitar, vikter {weights:?}, {w}x{h}, sort {sort}");
                    }
                }
            }
        }
    }

    /// Two references: the average and the distance weights, over everything that can
    /// be in the working memory.
    #[test]
    fn karnan_for_tva_referenser() {
        kernel_put_weighted::<u8>(&[8]);
        kernel_put_weighted::<u16>(&[8, 10, 12]);
    }

    fn kernel_blend<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(28);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            let post = rounding_variables(bit_depth, true).post;
            for w in kernel_widths() {
                for sort in 0..8 {
                    let range = if sort < 4 { range_of_two(bit_depth) } else { (i32::from(i16::MIN), i32::from(i16::MAX)) };
                    let pred0 = words(&extremes(w, |i| i, &[0; 8], range, sort % 4, &mut rng));
                    let pred1 = words(&extremes(w, |i| i, &[0; 8], range, rng.range(0, 3) as usize, &mut rng));
                    let old: Vec<P> = pixels(&extremes(w, |i| i, &[0; 8], (0, max), rng.range(0, 3) as usize, &mut rng));
                    let mask: Vec<u8> = (0..2 * w).map(|_| if sort == 0 { 64 } else { rng.range(0, 64) as u8 }).collect();
                    let lower: Vec<u8> = (0..2 * w).map(|_| rng.range(0, 64) as u8).collect();
                    // Each array begins at a place of its own, so that the addresses
                    // are also misaligned for registers, words and bytes.
                    let at: [usize; 5] = std::array::from_fn(|_| rng.range(0, 7) as usize);
                    let moved = |from: &[i16], at: usize| [&vec![0; at], from].concat();
                    let moved_bytes = |from: &[u8], at: usize| [&vec![0; at], from].concat();
                    let (pred0, pred1) = (moved(&pred0, at[0]), moved(&pred1, at[1]));
                    let (mask, lower) = (moved_bytes(&mask, at[2]), moved_bytes(&lower, at[3]));
                    let (pred0, pred1, mask, lower) = (&pred0[at[0]..], &pred1[at[1]..], &mask[at[2]..], &lower[at[3]..]);
                    let to = at[4];
                    let old = [&vec![P::default(); to][..], &old].concat();
                    let run = |way: Way| {
                        let mut rows = [old.clone(), old.clone(), old.clone()];
                        blend_two(way, pred0, pred1, mask, 6 + post, PRED_BIAS, max, &mut rows[0][to..]);
                        blend_over(way, pred0, mask, post, PRED_BIAS, max, &mut rows[1][to..]);
                        blend_over(way, pred0, mask, 0, 0, max, &mut rows[2][to..]);
                        let mut masks = [vec![0u8; to + w], vec![0u8; to + w], vec![0u8; to + w]];
                        difference_mask(way, pred0, pred1, &mut masks[0][to..], bit_depth - 8 + post, false);
                        difference_mask(way, pred0, pred1, &mut masks[1][to..], bit_depth - 8 + post, true);
                        halve_mask(way, mask, lower, &mut masks[2][to..]);
                        (rows, masks)
                    };
                    assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{bit_depth} bitar, bredd {w}, sort {sort}, från {at:?}");
                }
            }
        }
    }

    #[test]
    fn karnorna_for_masker() {
        kernel_blend::<u8>(&[8]);
        kernel_blend::<u16>(&[8, 10, 12]);
    }

    fn kernel_put_average_pixels<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(27);
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            for w in kernel_widths() {
                for sort in 0..4 {
                    let h = rng.range(1, 4) as usize;
                    let at0 = (rng.range(0, 2) as usize, rng.range(0, 1) as usize);
                    let at1 = (rng.range(0, 2) as usize, rng.range(0, 1) as usize);
                    // The planes end where the blocks end.
                    let size = |at: (usize, usize)| (at.0 + w, at.1 + h);
                    let data0: Vec<P> = pixels(&extremes(size(at0).0 * size(at0).1, |i| i, &[0; 8], (0, max), sort, &mut rng));
                    let data1: Vec<P> = pixels(&extremes(size(at1).0 * size(at1).1, |i| i, &[0; 8], (0, max), (sort + 3) % 4, &mut rng));
                    let src0 = PlaneRef::from_slice(&data0, size(at0).0, size(at0).0, size(at0).1);
                    let src1 = PlaneRef::from_slice(&data1, size(at1).0, size(at1).0, size(at1).1);
                    let run = |way: Way| framed::<P>(w, h, max, |dst, x, y| put_average_pixels(way, &src0, at0, &src1, at1, w, h, dst, x, y, max));
                    assert!(Way::all().all(|way| run(Way::PLAIN) == run(way)), "{bit_depth} bitar, {w}x{h}, sort {sort}");
                }
            }
        }
    }

    /// The average of two blocks on whole pixels.
    #[test]
    fn karnan_for_medelvardet_av_hela_punkter() {
        kernel_put_average_pixels::<u8>(&[8]);
        kernel_put_average_pixels::<u16>(&[8, 10, 12]);
    }

    /// The whole prediction in one sweep against the steps one at a time with the plain
    /// code: all sizes that blocks have, all kinds of positions, to the picture,
    /// to the working memory and as an average.
    fn kernel_sweep<P: Pixel>(depths: &[u32]) {
        let mut rng = Rng(28);
        let sides = [2usize, 4, 8, 16, 32, 64, 128];
        for &bit_depth in depths {
            let max = (1 << bit_depth) - 1;
            for (w, h) in sides.iter().flat_map(|&w| sides.map(|h| (w, h))) {
                for round in 0..if w * h > 1024 { 24 } else { 96 } {
                    let filter = |size: usize, rng: &mut Rng| filter_index(rng.range(0, 3) as u8, size);
                    let filters = (filter(w, &mut rng), filter(h, &mut rng));
                    let mut phase = || if rng.next() % 4 == 0 { 0 } else { rng.range(1, 15) };
                    let (fx, fy) = (phase(), phase());
                    // The block is in the middle of the plane, or so that it ends
                    // exactly where the filter stops reading, or over the edge.
                    let (before, after) = (rng.range(-2, 5), rng.range(-3, 9));
                    let (pw, ph) = ((before + w as i32 + after).max(1), (before + h as i32 + after).max(1));
                    let taps = &SUBPEL_FILTERS[filters.0][fx as usize];
                    let taps_v = &SUBPEL_FILTERS[filters.1][fy as usize];
                    let sort = rng.range(0, SORTS as i32 - 1) as usize;
                    let mut data: Vec<P> = pixels(&extremes((pw * ph) as usize, |i| i % pw as usize, taps, (0, max), sort, &mut rng));
                    if sort >= 4 && round % 2 == 0 {
                        // Extremes vertically: the rows change sign with the taps.
                        for (r, line) in data.chunks_exact_mut(pw as usize).enumerate() {
                            if taps_v[(r + sort) % 8] < 0 {
                                line.iter_mut().for_each(|v| *v = P::from_i32(max - v.to_i32()));
                            }
                        }
                    }
                    let plane = PlaneRef::from_slice(&data, pw as usize, pw as usize, ph as usize);
                    let src = Source { plane, first_x: 0, first_y: 0, last_x: pw - 1, last_y: ph - 1, x_scale: NO_SCALE, y_scale: NO_SCALE };
                    let at = ((before << SCALE_SUBPEL_BITS) + (fx << PHASE_SHIFT) + 32, (before << SCALE_SUBPEL_BITS) + (fy << PHASE_SHIFT) + 32);
                    let what = format!("{bit_depth} bitar, {w}x{h}, filter {filters:?}, läge ({fx}, {fy}), {before} före, {after} efter, sort {sort}");
                    let first = words(&extremes(w * h, |i| i, &[0; 8], range_of_two(bit_depth), sort.min(3), &mut rng));
                    let run = |way: Way, to: usize| {
                        let mut s = InterScratch::new();
                        let mut work = Work { inter: &mut s.inter[..], edge8: &mut s.edge8[..], edge16: &mut s.edge16[..] };
                        let mut pred = vec![0x5555i16; w * h];
                        let rnd = rounding_variables(bit_depth, to > 0);
                        let bias = if to > 0 { PRED_BIAS } else { 0 };
                        if way == Way::PLAIN {
                            block_inter_fast(way, &src, at.0, at.1, w, h, filters, rnd, bias, false, &mut work, &mut pred);
                        } else if to == 1 {
                            motion::sweep(way, &src, at, (w, h), filters, rnd, bias, &mut work, motion::To::Words(&mut pred));
                        }
                        if to == 1 {
                            return pred.iter().map(|&v| i32::from(v)).collect();
                        }
                        // `framed` takes an `Fn`; so the working memory is borrowed again.
                        let s = std::cell::RefCell::new(s);
                        framed::<P>(w, h, max, |dst, x, y| {
                            let s = &mut *s.borrow_mut();
                            let mut work = Work { inter: &mut s.inter[..], edge8: &mut s.edge8[..], edge16: &mut s.edge16[..] };
                            match (way == Way::PLAIN, to) {
                                (true, 0) => put_clip(way, &pred, w, h, 0, dst, x, y, max),
                                (true, _) => put_weighted(way, &first, &pred, w, h, (1, 1), 1 + rnd.post, bias, dst, x, y, max),
                                (false, 0) => motion::sweep(way, &src, at, (w, h), filters, rnd, bias, &mut work, motion::To::Pixels(dst, x, y, max)),
                                (false, _) => motion::sweep(way, &src, at, (w, h), filters, rnd, bias, &mut work, motion::To::Mean(&first, dst, x, y, max)),
                            }
                        })
                    };
                    for way in Way::all().filter(|&way| motion::sweeps(way, w, h)) {
                        for to in 0..3 {
                            assert!(run(Way::PLAIN, to) == run(way, to), "{way:?}, till {to}, {what}");
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn hela_forutsagelsen_i_ett_svep() {
        kernel_sweep::<u8>(&[8]);
        kernel_sweep::<u16>(&[8, 10, 12]);
    }
}
