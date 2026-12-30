//! The deblocking filter, the standard's 7.14 (loop filter process). It smooths
//! the seams between transform blocks: first all vertical edges (pass 0), then
//! all horizontal ones (pass 1).
//!
//! Within a pass the order does not matter. A filter reads at most half
//! the transform block on each side of its edge (7 of 16 pixels, 4 of 8, 2 of
//! 4), so two edges never touch the same pixels. The picture can therefore be filtered
//! a few rows at a time, also in several threads, as long as pass 0 is finished where
//! pass 1 reads.
//!
//! Which edges are filtered, with which filter and which level, is decided for
//! a piece of a row at a time and becomes one code per cell of 4x4 pixels. The
//! plain version then filters one line across the edge at a time
//! (`filter_edge`), the fast one sixteen lines at a time (lf_simd.rs).
use super::consts::*;
use super::cpu::{self, Level};
use super::plane::{Pixel, PlaneMut};
use super::tables::{NUM_4X4_BLOCKS_HIGH, NUM_4X4_BLOCKS_WIDE, SUBSAMPLED_SIZE, TX_HEIGHT, TX_WIDTH};
use super::types::{GridRef, Mi};

#[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
#[path = "lf_simd.rs"]
mod simd;
/// `simd` for x86-64 without AVX2, see build.rs.
#[cfg(target_arch = "x86_64")]
mod sse {
    include!(concat!(env!("OUT_DIR"), "/lf_simd_sse.rs"));
}

/// What the deblocking filter needs to know about a cell of 4x4 pixels in a plane, already
/// computed by the parsing: two bytes for the vertical edges and two for the
/// horizontal ones. The first has, in the five lowest bits, the distance between
/// the edges in cells, minus one, and in the top two the kind of filter. The second
/// is the level, 0 to 63. This way the filter reads one word per cell and nothing else.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
#[repr(transparent)]
pub struct Cell(u32);

impl Cell {
    /// Bits that no real cell has: this is how tests of the parsing see that every
    /// cell gets written.
    pub const UNWRITTEN: Self = Self(u32::MAX);
}

#[cfg(test)]
impl Cell {
    /// A cell from any bits.
    pub fn any(bits: u32) -> Self {
        Self(bits & 0x3fdf_3fdf)
    }
}

/// What decides the filter levels (7.14.5) from the frame header.
pub struct LevelParams {
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    /// NumPlanes: 1 or 3.
    pub num_planes: usize,
    pub loop_filter_level: [u8; FRAME_LF_COUNT],
    pub loop_filter_delta_enabled: bool,
    pub loop_filter_ref_deltas: [i8; TOTAL_REFS_PER_FRAME],
    pub loop_filter_mode_deltas: [i8; 2],
    /// If it is false, DeltaLFs is never read: they are then zero (decode_tile).
    pub delta_lf_present: bool,
    pub delta_lf_multi: bool,
    pub segmentation_enabled: bool,
    pub feature_enabled: [[bool; SEG_LVL_MAX]; MAX_SEGMENTS],
    pub feature_data: [[i16; SEG_LVL_MAX]; MAX_SEGMENTS],
}

/// Makes `Cell` from what the parsing knows about a block. The same for the whole picture.
pub struct Rules {
    filters: [bool; 3],
    /// The first byte for a transform size, in luma and in the chroma planes, for
    /// both passes: the dimension in cells minus one, and the widest kind of
    /// filter that the size allows (7.14.3). The smaller kind of the two
    /// at an edge applies.
    tx: [[[u8; 2]; TX_SIZES_ALL]; 2],
    /// Block_Width and Block_Height for get_plane_residual_size in cells,
    /// minus one. BLOCK_INVALID does not occur in a real stream; then every
    /// cell is an edge.
    block: [[[u8; 2]; BLOCK_SIZES]; 2],
    /// loop_filter_level.
    base: [i32; FRAME_LF_COUNT],
    /// Which of DeltaLFs applies to each level, if they exist.
    delta: Option<[usize; FRAME_LF_COUNT]>,
    /// FeatureData where seg_feature_active_idx holds, otherwise zero.
    segment: [[i32; FRAME_LF_COUNT]; MAX_SEGMENTS],
    /// loop_filter_ref_deltas plus loop_filter_mode_deltas for every
    /// reference and kind of mode, before the shift by nShift. INTRA_FRAME has
    /// no addition for the mode. Zeros when loop_filter_delta_enabled is 0.
    ref_mode: [[i32; 2]; TOTAL_REFS_PER_FRAME],
    /// The levels without DeltaLFs, for segment, reference and kind of mode.
    ready: [[[[u8; FRAME_LF_COUNT]; 2]; TOTAL_REFS_PER_FRAME]; MAX_SEGMENTS],
}

impl Rules {
    pub fn new(f: &LevelParams) -> Self {
        let sub = [(0, 0), (usize::from(f.subsampling_x.min(1)), usize::from(f.subsampling_y.min(1)))];
        let mut ref_mode = [[0; 2]; TOTAL_REFS_PER_FRAME];
        if f.loop_filter_delta_enabled {
            for (reference, slot) in ref_mode.iter_mut().enumerate() {
                let delta = i32::from(f.loop_filter_ref_deltas[reference]);
                let inter = reference != INTRA_FRAME as usize;
                *slot = f.loop_filter_mode_deltas.map(|mode| delta + if inter { i32::from(mode) } else { 0 });
            }
        }
        let mut rules = Self {
            filters: std::array::from_fn(|plane| filters_plane(&f.loop_filter_level, f.num_planes, plane)),
            tx: [false, true].map(|colour| {
                std::array::from_fn(|size| {
                    [TX_WIDTH[size], TX_HEIGHT[size]].map(|size| {
                        let kind = match (size, colour) {
                            (4, _) => Kind::Four,
                            (_, true) => Kind::Six,
                            (8, _) => Kind::Eight,
                            _ => Kind::Sixteen,
                        };
                        ((kind as u8) << 6) | ((size >> MI_SIZE_LOG2) - 1)
                    })
                })
            }),
            block: sub.map(|(sub_x, sub_y)| {
                std::array::from_fn(|size| {
                    let size = usize::from(SUBSAMPLED_SIZE[size][sub_x][sub_y]);
                    if size < BLOCK_SIZES { [NUM_4X4_BLOCKS_WIDE[size] - 1, NUM_4X4_BLOCKS_HIGH[size] - 1] } else { [0; 2] }
                })
            }),
            base: f.loop_filter_level.map(i32::from),
            delta: f.delta_lf_present.then_some(if f.delta_lf_multi { [0, 1, 2, 3] } else { [0; 4] }),
            segment: std::array::from_fn(|id| {
                std::array::from_fn(|i| {
                    let feature = SEG_LVL_ALT_LF_Y_V + i;
                    if f.segmentation_enabled && f.feature_enabled[id][feature] { i32::from(f.feature_data[id][feature]) } else { 0 }
                })
            }),
            ref_mode,
            ready: Default::default(),
        };
        if rules.delta.is_none() && rules.filters[0] {
            rules.ready = std::array::from_fn(|segment| {
                std::array::from_fn(|reference| std::array::from_fn(|mode| rules.count(segment, reference, mode, [0; 4])))
            });
        }
        rules
    }

    /// Whether the plane is filtered at all. Otherwise no `Cell` is needed there.
    #[inline(always)]
    pub fn filters(&self, plane: usize) -> bool {
        self.filters[plane]
    }

    /// 7.14.5: the levels for a block, in the order luma vertical and horizontal,
    /// U and V. `delta_lf` is DeltaLFs for the block.
    #[inline]
    pub fn levels(&self, mi: &Mi, delta_lf: [i8; FRAME_LF_COUNT]) -> [u8; FRAME_LF_COUNT] {
        let segment = usize::from(mi.segment_id()) % MAX_SEGMENTS;
        // References below INTRA_FRAME count as it, and too large ones as the last.
        let reference = (mi.ref_frame[0].max(INTRA_FRAME) as usize).min(TOTAL_REFS_PER_FRAME - 1);
        let mode = usize::from(mi.y_mode >= NEARESTMV && mi.y_mode != GLOBALMV && mi.y_mode != GLOBAL_GLOBALMV);
        match self.delta {
            None => self.ready[segment][reference][mode],
            Some(which) => self.count(segment, reference, mode, which.map(|i| i32::from(delta_lf[i]))),
        }
    }

    /// The levels from their parts. Without branches: what does not apply adds
    /// zero, and a number that is already clipped is not changed by being clipped again.
    fn count(&self, segment: usize, reference: usize, mode: usize, delta: [i32; FRAME_LF_COUNT]) -> [u8; FRAME_LF_COUNT] {
        std::array::from_fn(|i| {
            let lvl = (delta[i] + self.base[i]).clamp(0, MAX_LOOP_FILTER);
            let lvl = (lvl + self.segment[segment][i]).clamp(0, MAX_LOOP_FILTER);
            // (a << n) + (b << n) is (a + b) << n.
            (lvl + (self.ref_mode[reference][mode] << (lvl >> 5))).clamp(0, MAX_LOOP_FILTER) as u8
        })
    }

    /// The cells in a transform block in `plane`. `whole` is the size of the block
    /// when it is an inter block without coefficients: then only the block's
    /// own edges are edges. `levels` is from `levels`.
    #[inline]
    pub fn cell(&self, plane: usize, tx_size: u8, whole: Option<u8>, levels: [u8; FRAME_LF_COUNT]) -> Cell {
        let colour = usize::from(plane != 0);
        let mut edge = self.tx[colour][usize::from(tx_size).min(TX_SIZES_ALL - 1)];
        if let Some(size) = whole {
            // The dimensions are powers of two: an edge for both is an edge for the largest.
            let block = self.block[colour][usize::from(size).min(BLOCK_SIZES - 1)];
            edge = [edge[0] | block[0], edge[1] | block[1]];
        }
        let level = if plane == 0 { [levels[0], levels[1]] } else { [levels[(plane + 1) & 3]; 2] };
        Cell(u32::from_le_bytes([edge[0], level[0], edge[1], level[1]]))
    }
}

/// 7.4 step 1 and 7.14.1: whether the plane is filtered at all.
fn filters_plane(level: &[u8; FRAME_LF_COUNT], num_planes: usize, plane: usize) -> bool {
    plane < num_planes.min(3) && (level[0] != 0 || level[1] != 0) && (plane == 0 || level[1 + plane] != 0)
}

/// What 7.14 needs to know about the picture.
pub struct LfFrame<'a> {
    /// The cells in every plane, in cells of 4x4 pixels in the plane:
    /// `at(row >> sub_y, col >> sub_x)`. With one plane only the first is read.
    pub cells: [GridRef<'a, Cell>; 3],
    pub mi_rows: usize,
    pub mi_cols: usize,
    /// FrameWidth and FrameHeight in luma pixels, before upscaling.
    pub frame_width: usize,
    pub frame_height: usize,
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    /// NumPlanes: 1 or 3.
    pub num_planes: usize,
    pub bit_depth: u8,
    pub loop_filter_level: [u8; FRAME_LF_COUNT],
    pub loop_filter_sharpness: u8,
}

impl LfFrame<'_> {
    pub fn filters_plane(&self, plane: usize) -> bool {
        filters_plane(&self.loop_filter_level, self.num_planes, plane)
    }
}

/// The width of the filter: filterLen in 7.14.6.2.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Kind {
    Four,
    /// The filter of the chroma planes where luma has eight.
    Six,
    Eight,
    Sixteen,
}

impl Kind {
    /// This many pixels on each side of the edge the filter reads.
    const fn with_reach(reach: usize) -> Self {
        match reach {
            2 => Kind::Four,
            3 => Kind::Six,
            4 => Kind::Eight,
            _ => Kind::Sixteen,
        }
    }

    const fn reach(self) -> usize {
        match self {
            Kind::Four => 2,
            Kind::Six => 3,
            Kind::Eight => 4,
            Kind::Sixteen => 7,
        }
    }

    /// This many pixels on each side the filter changes at most.
    const fn writes(self) -> usize {
        match self {
            Kind::Four | Kind::Six => 2,
            Kind::Eight => 3,
            Kind::Sixteen => 6,
        }
    }
}

/// limit, blimit and thresh from 7.14.4, already shifted to the bit depth.
#[derive(Clone, Copy, Default)]
struct Strength {
    limit: i32,
    blimit: i32,
    thresh: i32,
}

/// What depends only on the bit depth.
struct Depth {
    /// 1 << (BitDepth - 8): the limit for flatMask.
    flat: i32,
    /// 0x80 << (BitDepth - 8) and the limits in filter4_clamp.
    mid: i32,
    lo: i32,
    hi: i32,
}

impl Depth {
    fn new(bit_depth: u8) -> Self {
        let bits = u32::from(bit_depth.clamp(8, 16));
        let mid = 1 << (bits - 1);
        Self { flat: 1 << (bits - 8), mid, lo: -mid, hi: mid - 1 }
    }
}

/// 7.14.4 for every level.
fn strengths(sharpness: u8, bit_depth: u8) -> [Strength; MAX_LOOP_FILTER as usize + 1] {
    let sharpness = i32::from(sharpness.min(7));
    let shift = if sharpness > 4 {
        2
    } else if sharpness > 0 {
        1
    } else {
        0
    };
    let bits = u32::from(bit_depth.clamp(8, 16)) - 8;
    std::array::from_fn(|lvl| {
        let lvl = lvl as i32;
        let limit = if sharpness > 0 { (lvl >> shift).clamp(1, 9 - sharpness) } else { (lvl >> shift).max(1) };
        Strength { limit: limit << bits, blimit: (2 * (lvl + 2) + limit) << bits, thresh: (lvl >> 4) << bits }
    })
}

/// Decides the edges in a plane and a pass: 7.14.2, 7.14.3 and the choice of level.
struct Edges<'a> {
    grid: GridRef<'a, Cell>,
    /// May the codes be computed with AVX2?
    #[cfg_attr(not(target_arch = "x86_64"), allow(dead_code))]
    avx2: bool,
    /// The dimensions of the plane in pixels.
    width: usize,
    height: usize,
}

impl Edges<'_> {
    /// Decides the edges before cells `u0..u0 + codes.len()` on row v: the
    /// left edge in pass 0 and the top one in pass 1 (where v is not 0). Every
    /// cell whose edge is to be filtered gets its code in `codes`, shifted `shift`
    /// bits: the kind of filter in the top two bits and the level (1 to 63) in
    /// the lowest six.
    #[inline]
    fn row<const PASS: usize>(&self, v: usize, u0: usize, shift: u32, codes: &mut [u32]) {
        // The left edge of the picture is not filtered.
        let first = usize::from(PASS == 0 && u0 == 0);
        let codes = &mut codes[first..];
        let (u0, count) = (u0 + first, codes.len());
        let cur = self.grid.row(v, u0, count);
        let before = if PASS == 0 { self.grid.row(v, u0 - 1, count) } else { self.grid.row(v - 1, u0, count) };
        let at = if PASS == 0 { u0 } else { v } as u32;
        #[cfg(target_arch = "x86_64")]
        if self.avx2 {
            // SAFETY: `avx2` is true only when the processor has AVX2.
            unsafe { decide_avx2::<PASS>(cur, before, at, shift, codes) };
            self.trim::<PASS>(v, u0, shift, codes);
            return;
        }
        decide::<PASS>(cur, before, at, shift, codes);
        self.trim::<PASS>(v, u0, shift, codes);
    }

    /// Removes the codes for filters that do not fit in the plane: they are not run (see
    /// `filter_edge`). Only the cells closest to the edges of the plane can have such codes, since
    /// the widest filter reads seven pixels on each side.
    #[inline]
    fn trim<const PASS: usize>(&self, v: usize, u0: usize, shift: u32, codes: &mut [u32]) {
        const REACH: [usize; 4] = [Kind::Four.reach(), Kind::Six.reach(), Kind::Eight.reach(), Kind::Sixteen.reach()];
        // The cells from `low` to `high` are not at risk.
        let (low, high): (usize, usize) = if PASS == 0 {
            if MI_SIZE * (v + 1) <= self.height { (2, self.width.saturating_sub(7) / MI_SIZE + 1) } else { (0, 0) }
        } else if MI_SIZE * v >= 7 && MI_SIZE * v + 7 <= self.height {
            (0, self.width / MI_SIZE)
        } else {
            (0, 0)
        };
        let end = codes.len();
        let low = low.saturating_sub(u0).min(end);
        let high = high.saturating_sub(u0).clamp(low, end);
        for i in (0..low).chain(high..end) {
            let code = (codes[i] >> shift) as u8;
            let (x, y, reach) = (MI_SIZE * (u0 + i), MI_SIZE * v, REACH[usize::from(code >> 6)]);
            let fits = if PASS == 0 {
                x >= reach && x + reach <= self.width && y + MI_SIZE <= self.height
            } else {
                y >= reach && y + reach <= self.height && x + MI_SIZE <= self.width
            };
            if !fits {
                codes[i] &= !(0xff << shift);
            }
        }
    }
}

/// The codes for the cells `cur`, with the cells `before` on the other side of the edge. The
/// first cell is at position `at` in the direction the pass goes; in pass 1 the
/// position is the same for all. Without branches, so that the compiler computes several cells
/// at a time.
#[inline(always)]
fn decide<const PASS: usize>(cur: &[Cell], before: &[Cell], at: u32, shift: u32, codes: &mut [u32]) {
    for (i, ((cur, before), code)) in cur.iter().zip(before).zip(codes).enumerate() {
        let (cur, before) = (cur.0 >> (16 * PASS), before.0 >> (16 * PASS));
        let at = if PASS == 0 { at + i as u32 } else { at };
        // If the level is zero, the one on the other side of the edge applies.
        let (own, other) = ((cur >> 8) & 63, (before >> 8) & 63);
        let level = if own == 0 { other } else { own };
        let kind = (cur & 0xc0).min(before & 0xc0);
        let edge = (at & cur & 31 == 0) & (level != 0);
        *code |= if edge { kind | level } else { 0 } << shift;
    }
}

/// `decide`, built for AVX2.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
fn decide_avx2<const PASS: usize>(cur: &[Cell], before: &[Cell], at: u32, shift: u32, codes: &mut [u32]) {
    decide::<PASS>(cur, before, at, shift, codes);
}

/// How many steps of `1 << sub` cells that start before `end`, are on
/// the screen (x < FrameWidth or y < FrameHeight) and exist in the grid.
fn steps(mi_count: usize, end: usize, frame: usize, sub: usize, grid_have: usize) -> usize {
    let on_screen = (frame.saturating_add(3) >> 2).min(mi_count).min(end);
    (on_screen.saturating_add(sub) >> sub).min(mi_count >> sub).min(grid_have)
}

/// This many cells along a row are decided before they are filtered.
const CHUNK: usize = 64;

/// 7.14.1 and 7.14.2: filters the edges in a plane for MI rows
/// `mi_row_start..mi_row_end`. Pass 0 takes the vertical edges, pass 1 the
/// horizontal ones. The whole picture becomes as in the standard if every row gets pass 0 and
/// then pass 1, and pass 0 is finished for all rows that pass 1 reads.
///
/// The plane should cover all cells: `(MiCols * 4) >> sub_x` by
/// `(MiRows * 4) >> sub_y` pixels. If it is smaller, only what fits is
/// filtered.
///
/// With even limits pass 0 reads and writes only the plane's rows
/// `(4 * start) >> sub_y` to `(4 * end) >> sub_y`. Pass 1 also reads
/// up to 7 rows above the first (3 in the chroma planes) and writes to up to
/// 6 of them (2 in the chroma planes). If `mi_row_end` is a multiple of 4, nothing
/// below the last row is touched.
///
/// In a subsampled plane two MI rows belong together, and the pair is filtered by the
/// call that has the upper, even row.
pub fn loop_filter_rows<P: Pixel>(
    f: &LfFrame,
    plane: usize,
    planes: &mut [PlaneMut<P>; 3],
    pass: usize,
    mi_row_start: usize,
    mi_row_end: usize,
) {
    // SAFETY: cpu::level gives only paths that the processor supports.
    unsafe { rows_at(cpu::level(), f, plane, planes, pass, mi_row_start, mi_row_end) }
}

/// `loop_filter_rows` with the path given. A function of its own, so that it shows up
/// separately when the time is measured.
///
/// # Safety
/// `level` must be a path that the processor supports.
#[inline(never)]
unsafe fn rows_at<P: Pixel>(
    level: Level,
    f: &LfFrame,
    plane: usize,
    planes: &mut [PlaneMut<P>; 3],
    pass: usize,
    mi_row_start: usize,
    mi_row_end: usize,
) {
    if !f.filters_plane(plane) || pass > 1 {
        return;
    }
    let buf = &mut planes[plane];
    let edges = Edges { grid: f.cells[plane], avx2: level == Level::Avx2, width: buf.width(), height: buf.height() };
    let (sub_x, sub_y) =
        if plane == 0 { (0, 0) } else { (usize::from(f.subsampling_x.min(1)), usize::from(f.subsampling_y.min(1))) };
    let strength = &strengths(f.loop_filter_sharpness, f.bit_depth);
    let depth = Depth::new(f.bit_depth);

    // From here on everything is counted in cells of 4x4 pixels in the plane: (v, u) is
    // (row >> sub_y, col >> sub_x).
    let v_end = steps(f.mi_rows, mi_row_end, f.frame_height, sub_y, edges.grid.rows());
    let v_start = mi_row_start.min(f.mi_rows).saturating_add(sub_y) >> sub_y;
    let u_end = steps(f.mi_cols, usize::MAX, f.frame_width, sub_x, edges.grid.cols());

    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    let fast = level == simd::LEVEL && simd::fits::<P>(f.bit_depth);
    #[cfg(target_arch = "x86_64")]
    let half = level == sse::LEVEL && sse::fits::<P>(f.bit_depth);
    #[cfg(not(any(target_arch = "x86_64", target_arch = "aarch64")))]
    let fast = {
        let _ = level;
        false
    };

    if pass == 0 {
        // Four rows of cells at a time, so that the fast version gets sixteen
        // lines for every edge. The rows never touch each other's pixels, and
        // every row gets its edges from left to right.
        for v in (v_start..v_end).step_by(4) {
            // Only rows that exist in the plane: outside it nothing is filtered anyway.
            let rows = (v_end - v).min(4).min(buf.height().saturating_sub(MI_SIZE * v) / MI_SIZE);
            for u in (0..u_end).step_by(CHUNK) {
                let count = (u_end - u).min(CHUNK);
                let mut codes = [0u32; CHUNK];
                for lane in 0..rows {
                    edges.row::<0>(v + lane, u, 8 * lane as u32, &mut codes[..count]);
                }
                let codes = codes.map(u32::to_le_bytes);
                let (x, y, codes) = (MI_SIZE * u, MI_SIZE * v, &codes[..count]);
                if fast {
                    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
                    // SAFETY: `fast` is true only when `level` is the path that `simd` is built for.
                    unsafe {
                        simd::vertical(buf, x, y, rows, codes, strength, &depth)
                    };
                    continue;
                }
                #[cfg(target_arch = "x86_64")]
                if half {
                    // SAFETY: `half` is true only when `level` is the path that `sse` is built for.
                    unsafe { sse::vertical(buf, x, y, rows, codes, strength, &depth) };
                    continue;
                }
                for (i, column) in codes.iter().enumerate() {
                    if u32::from_ne_bytes(*column) != 0 {
                        for (lane, &code) in column.iter().enumerate() {
                            filter_coded(buf, 0, x + MI_SIZE * i, y + MI_SIZE * lane, code, strength, &depth);
                        }
                    }
                }
            }
        }
    } else {
        // The top edge of the picture is not filtered.
        for v in v_start.max(1)..v_end {
            for u in (0..u_end).step_by(CHUNK) {
                let count = (u_end - u).min(CHUNK);
                let mut codes = [0u32; CHUNK];
                edges.row::<1>(v, u, 0, &mut codes[..count]);
                let codes = codes.map(|code| code as u8);
                let (x, y, codes) = (MI_SIZE * u, MI_SIZE * v, &codes[..count]);
                if fast {
                    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
                    // SAFETY: `fast` is true only when `level` is the path that `simd` is built for.
                    unsafe {
                        simd::horizontal(buf, x, y, codes, strength, &depth)
                    };
                    continue;
                }
                #[cfg(target_arch = "x86_64")]
                if half {
                    // SAFETY: as for `vertical`.
                    unsafe { sse::horizontal(buf, x, y, codes, strength, &depth) };
                    continue;
                }
                for (i, &code) in codes.iter().enumerate() {
                    filter_coded(buf, 1, x + MI_SIZE * i, y, code, strength, &depth);
                }
            }
        }
    }
}

/// Filters the edge at (x, y) by the code from `rows_at`, one line at a time.
#[inline(always)]
fn filter_coded<P: Pixel>(
    buf: &mut PlaneMut<P>,
    pass: usize,
    x: usize,
    y: usize,
    code: u8,
    strength: &[Strength; MAX_LOOP_FILTER as usize + 1],
    depth: &Depth,
) {
    // Level zero is no edge, whatever the upper bits say.
    if code & 63 == 0 {
        return;
    }
    let strength = &strength[usize::from(code & 63)];
    match code >> 6 {
        0 => filter_edge::<P, 2>(buf, pass, x, y, strength, depth),
        1 => filter_edge::<P, 3>(buf, pass, x, y, strength, depth),
        2 => filter_edge::<P, 4>(buf, pass, x, y, strength, depth),
        _ => filter_edge::<P, 7>(buf, pass, x, y, strength, depth),
    }
}

/// A row of pixels across an edge: q0 is at position `Q0`, q1 at the next,
/// and p0 at the position before.
type Line = [i32; 14];
const Q0: usize = 7;

/// 7.14.6 for the four rows or columns along an edge at (x, y), with
/// a filter that reads `REACH` pixels on each side. Writes only what
/// the filter for that edge may change, and only if something changed.
#[inline(always)]
fn filter_edge<P: Pixel, const REACH: usize>(
    buf: &mut PlaneMut<P>,
    pass: usize,
    x: usize,
    y: usize,
    strength: &Strength,
    depth: &Depth,
) {
    let kind = Kind::with_reach(REACH);
    let keep = REACH - kind.writes();
    if pass == 0 {
        if x < REACH || x + REACH > buf.width() || y + MI_SIZE > buf.height() {
            return;
        }
        for y in y..y + MI_SIZE {
            let row = buf.row_mut(x - REACH, y, 2 * REACH);
            let mut line: Line = [0; 14];
            for tap in 0..2 * REACH {
                line[Q0 - REACH + tap] = row[tap].to_i32();
            }
            if filter_line(&mut line, kind, strength, depth) {
                for tap in keep..2 * REACH - keep {
                    row[tap] = P::from_i32(line[Q0 - REACH + tap]);
                }
            }
        }
    } else {
        if y < REACH || y + REACH > buf.height() || x + MI_SIZE > buf.width() {
            return;
        }
        let mut lines: [Line; MI_SIZE] = [[0; 14]; MI_SIZE];
        for tap in 0..2 * REACH {
            let row = buf.row(x, y - REACH + tap, MI_SIZE);
            for (line, from) in lines.iter_mut().zip(row) {
                line[Q0 - REACH + tap] = from.to_i32();
            }
        }
        let mut changed = false;
        for line in &mut lines {
            changed |= filter_line(line, kind, strength, depth);
        }
        if changed {
            for tap in keep..2 * REACH - keep {
                let row = buf.row_mut(x, y - REACH + tap, MI_SIZE);
                for (to, line) in row.iter_mut().zip(&lines) {
                    *to = P::from_i32(line[Q0 - REACH + tap]);
                }
            }
        }
    }
}

/// 7.14.6.1 and 7.14.6.2: chooses the filter for a row across the edge and
/// runs it. False if no filter was run.
#[inline(always)]
fn filter_line(line: &mut Line, kind: Kind, strength: &Strength, depth: &Depth) -> bool {
    let (p1, p0, q0, q1) = (line[Q0 - 2], line[Q0 - 1], line[Q0], line[Q0 + 1]);
    let (step_p, step_q) = ((p1 - p0).abs(), (q1 - q0).abs());
    let limit = strength.limit;
    // filterMask
    if step_p > limit || step_q > limit || (p0 - q0).abs() * 2 + (p1 - q1).abs() / 2 > strength.blimit {
        return false;
    }
    if kind != Kind::Four {
        let (p2, q2) = (line[Q0 - 3], line[Q0 + 2]);
        if (p2 - p1).abs() > limit || (q2 - q1).abs() > limit {
            return false;
        }
        // flatMask
        let mut flat = step_p <= depth.flat
            && step_q <= depth.flat
            && (p2 - p0).abs() <= depth.flat
            && (q2 - q0).abs() <= depth.flat;
        if kind != Kind::Six {
            let (p3, q3) = (line[Q0 - 4], line[Q0 + 3]);
            if (p3 - p2).abs() > limit || (q3 - q2).abs() > limit {
                return false;
            }
            flat = flat && (p3 - p0).abs() <= depth.flat && (q3 - q0).abs() <= depth.flat;
        }
        if flat {
            if kind == Kind::Six {
                wide_filter::<2, 1, 3>(line);
                return true;
            }
            // flatMask2
            if kind == Kind::Sixteen {
                let far_p = (line[Q0 - 5] - p0).abs().max((line[Q0 - 6] - p0).abs()).max((line[Q0 - 7] - p0).abs());
                let far_q = (line[Q0 + 4] - q0).abs().max((line[Q0 + 5] - q0).abs()).max((line[Q0 + 6] - q0).abs());
                if far_p.max(far_q) <= depth.flat {
                    wide_filter::<6, 1, 4>(line);
                    return true;
                }
            }
            wide_filter::<3, 0, 3>(line);
            return true;
        }
    }
    let hev = step_p > strength.thresh || step_q > strength.thresh;
    narrow_filter(line, hev, depth);
    true
}

/// 7.14.6.3
#[inline]
fn narrow_filter(line: &mut Line, hev: bool, depth: &Depth) {
    let clamp = |value: i32| value.clamp(depth.lo, depth.hi);
    let ps1 = line[Q0 - 2] - depth.mid;
    let ps0 = line[Q0 - 1] - depth.mid;
    let qs0 = line[Q0] - depth.mid;
    let qs1 = line[Q0 + 1] - depth.mid;
    let filter = if hev { clamp(ps1 - qs1) } else { 0 };
    let filter = clamp(filter + 3 * (qs0 - ps0));
    let filter1 = clamp(filter + 4) >> 3;
    let filter2 = clamp(filter + 3) >> 3;
    line[Q0] = clamp(qs0 - filter1) + depth.mid;
    line[Q0 - 1] = clamp(ps0 + filter2) + depth.mid;
    if !hev {
        let filter = (filter1 + 1) >> 1;
        line[Q0 + 1] = clamp(qs1 - filter) + depth.mid;
        line[Q0 - 2] = clamp(ps1 + filter) + depth.mid;
    }
}

/// 7.14.6.4 with n = `N`, n2 = `N2` and log2Size = `LOG2`. The sum over
/// the window is moved one pixel at a time instead of being recomputed.
#[inline]
fn wide_filter<const N: usize, const N2: usize, const LOG2: u32>(line: &mut Line) {
    let source = *line;
    // Pixel i + j, kept within -(n + 1)..=n, where `at` is i + j + n + 1.
    let sample = |at: usize| source[Q0 - (N + 1) + at.min(2 * N + 1)];
    let mut sum: i32 = (0..=2 * N).map(|j| sample(j.saturating_sub(N - 1))).sum();
    // `i` goes from -n to n - 1; here it is offset by n.
    for i in 0..2 * N {
        let centre = i + 1;
        let extra = if N2 == 0 { sample(centre) } else { sample(centre - 1) + sample(centre) + sample(centre + 1) };
        line[Q0 - N + i] = (sum + extra + (1 << (LOG2 - 1))) >> LOG2;
        sum += sample(centre + N + 1) - sample(centre.saturating_sub(N));
    }
}

#[cfg(test)]
mod tests {
    use super::super::tables::MAX_TX_DEPTH as MAX_TX_DEPTH_OF;
    use super::super::tables::{MAX_TX_SIZE_RECT, PARTITION_SUBSIZE, SPLIT_TX_SIZE};
    use super::super::types::{MI_INTER, MI_SEGMENT, MI_SKIP, MiView};
    use super::*;

    thread_local! {
        /// The path that the test's thread takes, see `loop_filter_rows` below.
        static LEVEL: std::cell::Cell<Level> = const { std::cell::Cell::new(Level::Plain) };
    }

    /// Shadows the module's function, so that the tests below take the path that
    /// `on_each_level` has chosen for the thread.
    fn loop_filter_rows<P: Pixel>(
        f: &Described,
        plane: usize,
        planes: &mut [PlaneMut<P>; 3],
        pass: usize,
        mi_row_start: usize,
        mi_row_end: usize,
    ) {
        // SAFETY: `LEVEL` only gets paths from `levels`, which the processor supports.
        unsafe { rows_at(LEVEL.get(), &f.frame(&f.cells()), plane, planes, pass, mi_row_start, mi_row_end) }
    }

    /// The paths that can be tested on this processor.
    fn levels() -> Vec<Level> {
        cpu::all().collect()
    }

    /// Runs the test once for every path.
    fn on_each_level(test: impl Fn()) {
        for level in levels() {
            LEVEL.set(level);
            test();
        }
    }

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }

        fn below(&mut self, n: usize) -> usize {
            (self.next() % n as u64) as usize
        }

        fn range(&mut self, lo: i32, hi: i32) -> i32 {
            lo + self.below((hi - lo + 1) as usize) as i32
        }

        fn chance(&mut self, one_in: usize) -> bool {
            self.below(one_in) == 0
        }

        fn pick<T: Copy>(&mut self, from: &[T]) -> T {
            from[self.below(from.len())]
        }
    }

    /// The picture as the standard describes it, what `Cell` is computed from.
    struct Described<'a> {
        /// MiSizes, Skips, RefFrames, YModes and SegmentIds per cell.
        mi: MiView<'a>,
        delta_lf: GridRef<'a, [i8; 4]>,
        /// LoopfilterTxSizes for every plane, in cells of 4x4 pixels in the plane:
        /// `at(row >> sub_y, col >> sub_x)`. With one plane only the first is read.
        tx_sizes: [GridRef<'a, u8>; 3],
        mi_rows: usize,
        mi_cols: usize,
        /// FrameWidth and FrameHeight in luma pixels, before upscaling.
        frame_width: usize,
        frame_height: usize,
        subsampling_x: u8,
        subsampling_y: u8,
        /// NumPlanes: 1 or 3.
        num_planes: usize,
        bit_depth: u8,
        loop_filter_level: [u8; FRAME_LF_COUNT],
        loop_filter_sharpness: u8,
        loop_filter_delta_enabled: bool,
        loop_filter_ref_deltas: [i8; TOTAL_REFS_PER_FRAME],
        loop_filter_mode_deltas: [i8; 2],
        /// If it is false, DeltaLFs is never read: they are then zero (decode_tile).
        delta_lf_present: bool,
        delta_lf_multi: bool,
        segmentation_enabled: bool,
        feature_enabled: [[bool; SEG_LVL_MAX]; MAX_SEGMENTS],
        feature_data: [[i16; SEG_LVL_MAX]; MAX_SEGMENTS],
    }

    type Cells = [(usize, usize, Vec<Cell>); 3];

    impl Described<'_> {
        /// What the parsing would have written. Cells that do not exist become empty.
        fn cells(&self) -> Cells {
            let rules = Rules::new(&LevelParams {
                subsampling_x: self.subsampling_x,
                subsampling_y: self.subsampling_y,
                num_planes: self.num_planes,
                loop_filter_level: self.loop_filter_level,
                loop_filter_delta_enabled: self.loop_filter_delta_enabled,
                loop_filter_ref_deltas: self.loop_filter_ref_deltas,
                loop_filter_mode_deltas: self.loop_filter_mode_deltas,
                delta_lf_present: self.delta_lf_present,
                delta_lf_multi: self.delta_lf_multi,
                segmentation_enabled: self.segmentation_enabled,
                feature_enabled: self.feature_enabled,
                feature_data: self.feature_data,
            });
            std::array::from_fn(|plane| {
                let grid = self.tx_sizes[plane];
                let sub = |sub: u8| if plane == 0 { 0 } else { usize::from(sub.min(1)) };
                let (sub_x, sub_y) = (sub(self.subsampling_x), sub(self.subsampling_y));
                let cell = |i: usize| {
                    let (v, u) = (i / grid.cols(), i % grid.cols());
                    let (row, col) = ((v << sub_y) | sub_y, (u << sub_x) | sub_x);
                    if row >= self.mi.rows() || col >= self.mi.cols() {
                        return Cell::default();
                    }
                    let mi = self.mi.at(row, col);
                    let whole = (mi.skip() && mi.ref_frame[0] > INTRA_FRAME).then_some(mi.mi_size);
                    rules.cell(plane, *grid.at(v, u), whole, rules.levels(mi, *self.delta_lf.at(row, col)))
                };
                (grid.rows(), grid.cols(), (0..grid.rows() * grid.cols()).map(cell).collect())
            })
        }

        fn frame<'a>(&self, cells: &'a Cells) -> LfFrame<'a> {
            LfFrame {
                cells: std::array::from_fn(|i| GridRef::from_slice(&cells[i].2, cells[i].1, cells[i].0, cells[i].1)),
                mi_rows: self.mi_rows,
                mi_cols: self.mi_cols,
                frame_width: self.frame_width,
                frame_height: self.frame_height,
                subsampling_x: self.subsampling_x,
                subsampling_y: self.subsampling_y,
                num_planes: self.num_planes,
                bit_depth: self.bit_depth,
                loop_filter_level: self.loop_filter_level,
                loop_filter_sharpness: self.loop_filter_sharpness,
            }
        }
    }

    /// A made-up picture: the cells, the transform sizes and what the filter reads
    /// from the frame header.
    struct Stream {
        mi: Vec<Mi>,
        /// DeltaLFs for every cell.
        delta_lf: Vec<[i8; 4]>,
        tx: [Vec<u8>; 3],
        mi_rows: usize,
        mi_cols: usize,
        width: usize,
        height: usize,
        sub_x: usize,
        sub_y: usize,
        planes: usize,
        bit_depth: u8,
        level: [u8; 4],
        sharpness: u8,
        delta_enabled: bool,
        ref_deltas: [i8; 8],
        mode_deltas: [i8; 2],
        delta_lf_present: bool,
        delta_lf_multi: bool,
        segmentation_enabled: bool,
        feature_enabled: [[bool; 8]; 8],
        feature_data: [[i16; 8]; 8],
    }

    impl Stream {
        fn sub(&self, plane: usize) -> (usize, usize) {
            if plane == 0 { (0, 0) } else { (self.sub_x, self.sub_y) }
        }

        /// The size of the plane: all cells.
        fn size(&self, plane: usize) -> (usize, usize) {
            if plane >= self.planes {
                return (0, 0);
            }
            let (sub_x, sub_y) = self.sub(plane);
            ((self.mi_cols * 4) >> sub_x, (self.mi_rows * 4) >> sub_y)
        }

        fn grid(&self, plane: usize) -> GridRef<'_, u8> {
            if plane >= self.planes {
                return GridRef::from_slice(&[], 0, 0, 0);
            }
            let (sub_x, sub_y) = self.sub(plane);
            let (rows, cols) = (self.mi_rows >> sub_y, self.mi_cols >> sub_x);
            GridRef::from_slice(&self.tx[plane], cols, rows, cols)
        }

        fn frame(&self) -> Described<'_> {
            Described {
                mi: MiView::from_slice(&self.mi, self.mi_cols, self.mi_rows, self.mi_cols),
                delta_lf: GridRef::from_slice(&self.delta_lf, self.mi_cols, self.mi_rows, self.mi_cols),
                tx_sizes: [self.grid(0), self.grid(1), self.grid(2)],
                mi_rows: self.mi_rows,
                mi_cols: self.mi_cols,
                frame_width: self.width,
                frame_height: self.height,
                subsampling_x: self.sub_x as u8,
                subsampling_y: self.sub_y as u8,
                num_planes: self.planes,
                bit_depth: self.bit_depth,
                loop_filter_level: self.level,
                loop_filter_sharpness: self.sharpness,
                loop_filter_delta_enabled: self.delta_enabled,
                loop_filter_ref_deltas: self.ref_deltas,
                loop_filter_mode_deltas: self.mode_deltas,
                delta_lf_present: self.delta_lf_present,
                delta_lf_multi: self.delta_lf_multi,
                segmentation_enabled: self.segmentation_enabled,
                feature_enabled: self.feature_enabled,
                feature_data: self.feature_data,
            }
        }
    }

    /// Divides the picture into blocks and transform blocks the way the syntax does
    /// (decode_partition, decode_block, read_block_tx_size, residual and
    /// transform_block), with random numbers instead of a stream.
    struct Builder<'a> {
        rng: &'a mut Rng,
        s: Stream,
        inter_tx: Vec<u8>,
        intra_only: bool,
        delta_lf: [i8; 4],
    }

    impl Builder<'_> {
        fn allowed(&self, size: u8) -> bool {
            size != BLOCK_INVALID && SUBSAMPLED_SIZE[size as usize][self.s.sub_x][self.s.sub_y] != BLOCK_INVALID
        }

        fn partition(&mut self, r: usize, c: usize, b_size: u8) {
            let s = &self.s;
            if r >= s.mi_rows || c >= s.mi_cols {
                return;
            }
            let half = usize::from(NUM_4X4_BLOCKS_WIDE[b_size as usize]) >> 1;
            let quarter = half >> 1;
            let has_rows = r + half < s.mi_rows;
            let has_cols = c + half < s.mi_cols;
            let sub_size = |partition: u8| PARTITION_SUBSIZE[partition as usize][b_size as usize];
            let split_size = sub_size(PARTITION_SPLIT);
            let fits = |me: &Self, partition: u8| {
                let both = (PARTITION_HORZ_A..=PARTITION_VERT_B).contains(&partition);
                me.allowed(sub_size(partition)) && (!both || me.allowed(split_size))
            };
            let mut partition = if b_size < BLOCK_8X8 {
                PARTITION_NONE
            } else if has_rows && has_cols {
                match self.rng.below(10) {
                    0..=2 => PARTITION_NONE,
                    3..=5 => PARTITION_SPLIT,
                    _ => self.rng.below(10) as u8,
                }
            } else if has_cols {
                self.rng.pick(&[PARTITION_SPLIT, PARTITION_HORZ])
            } else if has_rows {
                self.rng.pick(&[PARTITION_SPLIT, PARTITION_VERT])
            } else {
                PARTITION_SPLIT
            };
            if !fits(self, partition) {
                partition = PARTITION_SPLIT;
            }
            let sub_size = sub_size(partition);
            match partition {
                PARTITION_NONE => self.block(r, c, sub_size),
                PARTITION_HORZ => {
                    self.block(r, c, sub_size);
                    if has_rows {
                        self.block(r + half, c, sub_size);
                    }
                }
                PARTITION_VERT => {
                    self.block(r, c, sub_size);
                    if has_cols {
                        self.block(r, c + half, sub_size);
                    }
                }
                PARTITION_SPLIT => {
                    self.partition(r, c, sub_size);
                    self.partition(r, c + half, sub_size);
                    self.partition(r + half, c, sub_size);
                    self.partition(r + half, c + half, sub_size);
                }
                PARTITION_HORZ_A => {
                    self.block(r, c, split_size);
                    self.block(r, c + half, split_size);
                    self.block(r + half, c, sub_size);
                }
                PARTITION_HORZ_B => {
                    self.block(r, c, sub_size);
                    self.block(r + half, c, split_size);
                    self.block(r + half, c + half, split_size);
                }
                PARTITION_VERT_A => {
                    self.block(r, c, split_size);
                    self.block(r + half, c, split_size);
                    self.block(r, c + half, sub_size);
                }
                PARTITION_VERT_B => {
                    self.block(r, c, sub_size);
                    self.block(r, c + half, split_size);
                    self.block(r + half, c + half, split_size);
                }
                PARTITION_HORZ_4 => {
                    for i in 0..4 {
                        if i < 3 || r + quarter * 3 < self.s.mi_rows {
                            self.block(r + quarter * i, c, sub_size);
                        }
                    }
                }
                _ => {
                    for i in 0..4 {
                        if i < 3 || c + quarter * 3 < self.s.mi_cols {
                            self.block(r, c + quarter * i, sub_size);
                        }
                    }
                }
            }
        }

        fn block(&mut self, r: usize, c: usize, mi_size: u8) {
            if r >= self.s.mi_rows || c >= self.s.mi_cols {
                return;
            }
            let (sub_x, sub_y) = (self.s.sub_x, self.s.sub_y);
            let bw4 = usize::from(NUM_4X4_BLOCKS_WIDE[mi_size as usize]);
            let bh4 = usize::from(NUM_4X4_BLOCKS_HIGH[mi_size as usize]);
            let has_chroma = if (bh4 == 1 && sub_y == 1 && r & 1 == 0) || (bw4 == 1 && sub_x == 1 && c & 1 == 0) {
                false
            } else {
                self.s.planes > 1
            };
            let is_inter = !self.intra_only && !self.rng.chance(3);
            let skip = self.rng.chance(3);

            // read_block_tx_size
            let max_tx = MAX_TX_SIZE_RECT[mi_size as usize];
            let mut tx_size = max_tx;
            if mi_size > BLOCK_4X4 && is_inter && !skip {
                let (w4, h4) = (usize::from(TX_WIDTH[max_tx as usize]) / 4, usize::from(TX_HEIGHT[max_tx as usize]) / 4);
                for row in (r..r + bh4).step_by(h4) {
                    for col in (c..c + bw4).step_by(w4) {
                        self.var_tx_size(row, col, max_tx, 0);
                    }
                }
            } else {
                if mi_size > BLOCK_4X4 && (!skip || !is_inter) {
                    let depth = self.rng.below(usize::from(MAX_TX_DEPTH_OF[mi_size as usize]).min(MAX_TX_DEPTH) + 1);
                    for _ in 0..depth {
                        tx_size = SPLIT_TX_SIZE[tx_size as usize];
                    }
                }
                self.fill_inter_tx(r, c, bh4, bw4, tx_size);
            }

            let mut mi = Mi {
                mi_size,
                flags: if skip { MI_SKIP } else { 0 } | if is_inter { MI_INTER } else { 0 },
                ref_frame: [if is_inter { self.rng.range(1, 7) as i8 } else { INTRA_FRAME }, NONE],
                y_mode: if is_inter { NEARESTMV + self.rng.below(12) as u8 } else { self.rng.below(13) as u8 },
                ..Mi::default()
            };
            mi.flags |= (self.rng.below(8) as u8) << MI_SEGMENT;
            for row in r..(r + bh4).min(self.s.mi_rows) {
                for col in c..(c + bw4).min(self.s.mi_cols) {
                    self.s.mi[row * self.s.mi_cols + col] = mi;
                    self.s.delta_lf[row * self.s.mi_cols + col] = self.delta_lf;
                }
            }

            // residual
            let width_chunks = ((bw4 * 4) >> 6).max(1);
            let height_chunks = ((bh4 * 4) >> 6).max(1);
            let mi_size_chunk = if width_chunks > 1 || height_chunks > 1 { BLOCK_64X64 } else { mi_size };
            for chunk_y in 0..height_chunks {
                for chunk_x in 0..width_chunks {
                    let mi_row_chunk = r + (chunk_y << 4);
                    let mi_col_chunk = c + (chunk_x << 4);
                    for plane in 0..1 + usize::from(has_chroma) * 2 {
                        let (sub_x, sub_y) = self.s.sub(plane);
                        let tx_sz = self.get_tx_size(plane, tx_size, mi_size);
                        let step_x = usize::from(TX_WIDTH[tx_sz as usize]) >> 2;
                        let step_y = usize::from(TX_HEIGHT[tx_sz as usize]) >> 2;
                        let plane_sz = SUBSAMPLED_SIZE[mi_size_chunk as usize][sub_x][sub_y] as usize;
                        let num4x4_w = usize::from(NUM_4X4_BLOCKS_WIDE[plane_sz]);
                        let num4x4_h = usize::from(NUM_4X4_BLOCKS_HIGH[plane_sz]);
                        let base_x = (mi_col_chunk >> sub_x) * MI_SIZE;
                        let base_y = (mi_row_chunk >> sub_y) * MI_SIZE;
                        if is_inter && plane == 0 {
                            self.transform_tree(base_x, base_y, num4x4_w * 4, num4x4_h * 4);
                        } else {
                            let base_x_block = (c >> sub_x) * MI_SIZE;
                            let base_y_block = (r >> sub_y) * MI_SIZE;
                            for y in (0..num4x4_h).step_by(step_y) {
                                for x in (0..num4x4_w).step_by(step_x) {
                                    let (x, y) = (x + ((chunk_x << 4) >> sub_x), y + ((chunk_y << 4) >> sub_y));
                                    self.transform_block(plane, base_x_block, base_y_block, tx_sz, x, y);
                                }
                            }
                        }
                    }
                }
            }
        }

        fn fill_inter_tx(&mut self, row: usize, col: usize, h4: usize, w4: usize, tx_sz: u8) {
            for i in row..(row + h4).min(self.s.mi_rows) {
                for j in col..(col + w4).min(self.s.mi_cols) {
                    self.inter_tx[i * self.s.mi_cols + j] = tx_sz;
                }
            }
        }

        fn var_tx_size(&mut self, row: usize, col: usize, tx_sz: u8, depth: usize) {
            if row >= self.s.mi_rows || col >= self.s.mi_cols {
                return;
            }
            let split = tx_sz != TX_4X4 && depth != MAX_VARTX_DEPTH && self.rng.chance(2);
            let (w4, h4) = (usize::from(TX_WIDTH[tx_sz as usize]) / 4, usize::from(TX_HEIGHT[tx_sz as usize]) / 4);
            if split {
                let sub_tx_sz = SPLIT_TX_SIZE[tx_sz as usize];
                let step_w = usize::from(TX_WIDTH[sub_tx_sz as usize]) / 4;
                let step_h = usize::from(TX_HEIGHT[sub_tx_sz as usize]) / 4;
                for i in (0..h4).step_by(step_h) {
                    for j in (0..w4).step_by(step_w) {
                        self.var_tx_size(row + i, col + j, sub_tx_sz, depth + 1);
                    }
                }
            } else {
                self.fill_inter_tx(row, col, h4, w4, tx_sz);
            }
        }

        fn get_tx_size(&self, plane: usize, tx_sz: u8, mi_size: u8) -> u8 {
            if plane == 0 {
                return tx_sz;
            }
            let uv_tx = MAX_TX_SIZE_RECT[SUBSAMPLED_SIZE[mi_size as usize][self.s.sub_x][self.s.sub_y] as usize];
            let (w, h) = (TX_WIDTH[uv_tx as usize], TX_HEIGHT[uv_tx as usize]);
            if w == 64 || h == 64 {
                if w == 16 {
                    return TX_16X32;
                }
                if h == 16 {
                    return TX_32X16;
                }
                return TX_32X32;
            }
            uv_tx
        }

        fn transform_tree(&mut self, start_x: usize, start_y: usize, w: usize, h: usize) {
            if start_x >= self.s.mi_cols * 4 || start_y >= self.s.mi_rows * 4 {
                return;
            }
            let luma_tx_sz = self.inter_tx[(start_y >> 2) * self.s.mi_cols + (start_x >> 2)] as usize;
            if w <= usize::from(TX_WIDTH[luma_tx_sz]) && h <= usize::from(TX_HEIGHT[luma_tx_sz]) {
                let tx_sz = (0..TX_SIZES_ALL).find(|&t| usize::from(TX_WIDTH[t]) == w && usize::from(TX_HEIGHT[t]) == h);
                self.transform_block(0, start_x, start_y, tx_sz.unwrap() as u8, 0, 0);
            } else if w > h {
                self.transform_tree(start_x, start_y, w / 2, h);
                self.transform_tree(start_x + w / 2, start_y, w / 2, h);
            } else if w < h {
                self.transform_tree(start_x, start_y, w, h / 2);
                self.transform_tree(start_x, start_y + h / 2, w, h / 2);
            } else {
                self.transform_tree(start_x, start_y, w / 2, h / 2);
                self.transform_tree(start_x + w / 2, start_y, w / 2, h / 2);
                self.transform_tree(start_x, start_y + h / 2, w / 2, h / 2);
                self.transform_tree(start_x + w / 2, start_y + h / 2, w / 2, h / 2);
            }
        }

        fn transform_block(&mut self, plane: usize, base_x: usize, base_y: usize, tx_sz: u8, x: usize, y: usize) {
            let (sub_x, sub_y) = self.s.sub(plane);
            let (start_x, start_y) = (base_x + 4 * x, base_y + 4 * y);
            let row = (start_y << sub_y) >> MI_SIZE_LOG2;
            let col = (start_x << sub_x) >> MI_SIZE_LOG2;
            let (rows, cols) = (self.s.mi_rows >> sub_y, self.s.mi_cols >> sub_x);
            if start_x >= cols * 4 || start_y >= rows * 4 {
                return;
            }
            let step_x = usize::from(TX_WIDTH[tx_sz as usize]) >> MI_SIZE_LOG2;
            let step_y = usize::from(TX_HEIGHT[tx_sz as usize]) >> MI_SIZE_LOG2;
            for i in (row >> sub_y)..((row >> sub_y) + step_y).min(rows) {
                for j in (col >> sub_x)..((col >> sub_x) + step_x).min(cols) {
                    self.s.tx[plane][i * cols + j] = tx_sz;
                }
            }
        }
    }

    /// Size and format for a made-up picture.
    #[derive(Clone, Copy, Debug)]
    struct Shape {
        width: usize,
        height: usize,
        sub_x: usize,
        sub_y: usize,
        planes: usize,
        bit_depth: u8,
    }

    const SHAPES: [(usize, usize, usize); 4] = [(1, 1, 3), (1, 0, 3), (0, 0, 3), (1, 1, 1)];

    fn random_shape(rng: &mut Rng, max_width: usize, max_height: usize) -> Shape {
        let (sub_x, sub_y, planes) = rng.pick(&SHAPES);
        Shape {
            width: 1 + rng.below(max_width),
            height: 1 + rng.below(max_height),
            sub_x,
            sub_y,
            planes,
            bit_depth: rng.pick(&[8, 10, 12]),
        }
    }

    fn random_stream(rng: &mut Rng, shape: Shape) -> Stream {
        let mi_cols = 2 * ((shape.width + 7) >> 3);
        let mi_rows = 2 * ((shape.height + 7) >> 3);
        let small = |rng: &mut Rng| if rng.chance(4) { rng.range(-64, 63) } else { rng.range(-6, 6) };
        let delta_lf_present = rng.chance(2);
        let segmentation_enabled = rng.chance(2);
        let mut feature_enabled = [[false; 8]; 8];
        let mut feature_data = [[0i16; 8]; 8];
        for segment in 0..8 {
            for feature in 0..8 {
                // Also without segmentation, to see that they are not read then.
                feature_enabled[segment][feature] = rng.chance(2);
                feature_data[segment][feature] = if rng.chance(3) { rng.range(-63, 63) } else { rng.range(-10, 10) } as i16;
            }
        }
        let level = |rng: &mut Rng| match rng.below(8) {
            0 => 0,
            1 => 63,
            2 => rng.range(1, 4) as u8,
            _ => rng.range(1, 63) as u8,
        };
        let mut s = Stream {
            mi: vec![Mi::default(); mi_rows * mi_cols],
            delta_lf: vec![[0; 4]; mi_rows * mi_cols],
            tx: std::array::from_fn(|plane| {
                let (sub_x, sub_y) = if plane == 0 { (0, 0) } else { (shape.sub_x, shape.sub_y) };
                vec![0; if plane < shape.planes { (mi_rows >> sub_y) * (mi_cols >> sub_x) } else { 0 }]
            }),
            mi_rows,
            mi_cols,
            width: shape.width,
            height: shape.height,
            sub_x: shape.sub_x,
            sub_y: shape.sub_y,
            planes: shape.planes,
            bit_depth: shape.bit_depth,
            level: [level(rng), level(rng), level(rng), level(rng)],
            sharpness: if rng.chance(2) { 0 } else { rng.below(8) as u8 },
            delta_enabled: rng.chance(2),
            ref_deltas: std::array::from_fn(|_| small(rng) as i8),
            mode_deltas: std::array::from_fn(|_| small(rng) as i8),
            delta_lf_present,
            delta_lf_multi: rng.chance(2),
            segmentation_enabled,
            feature_enabled,
            feature_data,
        };
        // Level 0 in luma for both directions turns everything off; let that be rare.
        if s.level[0] == 0 && s.level[1] == 0 && !rng.chance(8) {
            s.level[rng.below(2)] = rng.range(1, 63) as u8;
        }
        let sb_size = rng.pick(&[BLOCK_64X64, BLOCK_128X128]);
        let sb4 = usize::from(NUM_4X4_BLOCKS_WIDE[sb_size as usize]);
        let intra_only = rng.chance(4);
        let mut builder = Builder { rng, s, inter_tx: vec![0; mi_rows * mi_cols], intra_only, delta_lf: [0; 4] };
        for r in (0..mi_rows).step_by(sb4) {
            for c in (0..mi_cols).step_by(sb4) {
                if delta_lf_present {
                    builder.delta_lf = std::array::from_fn(|_| {
                        if builder.rng.chance(4) { builder.rng.range(-63, 63) as i8 } else { builder.rng.range(-8, 8) as i8 }
                    });
                }
                builder.partition(r, c, sb_size);
            }
        }
        builder.s
    }

    /// Three planes, each with its own buffer. `margin` pixels around every plane are
    /// not part of the picture and must never be touched.
    #[derive(Clone, PartialEq, Debug)]
    struct Image<P> {
        data: [Vec<P>; 3],
        size: [(usize, usize); 3],
        margin: usize,
    }

    impl<P: Pixel> Image<P> {
        fn new(size: [(usize, usize); 3], margin: usize, fill: P) -> Self {
            let data = size.map(|(w, h)| vec![fill; (w + 2 * margin) * (h + 2 * margin)]);
            Self { data, size, margin }
        }

        fn stride(&self, plane: usize) -> usize {
            self.size[plane].0 + 2 * self.margin
        }

        fn at(&self, plane: usize, x: usize, y: usize) -> P {
            self.data[plane][(y + self.margin) * self.stride(plane) + x + self.margin]
        }

        fn put(&mut self, plane: usize, x: usize, y: usize, value: P) {
            let at = (y + self.margin) * self.stride(plane) + x + self.margin;
            self.data[plane][at] = value;
        }

        fn planes(&mut self) -> [PlaneMut<'_, P>; 3] {
            let (size, margin) = (self.size, self.margin);
            let mut index = 0;
            self.data.each_mut().map(|data| {
                let (w, h) = size[index];
                index += 1;
                let stride = w + 2 * margin;
                if w == 0 || h == 0 {
                    return PlaneMut::from_slice(&mut data[..0], stride, 0, 0);
                }
                PlaneMut::from_slice(&mut data[margin * stride + margin..], stride, w, h)
            })
        }
    }

    /// A picture with calm areas, small steps between blocks and noise of varying
    /// strength, so that all the filters are used.
    fn random_image<P: Pixel>(rng: &mut Rng, s: &Stream, margin: usize) -> Image<P> {
        random_image_of(rng, std::array::from_fn(|plane| s.size(plane)), s.planes, s.bit_depth, margin)
    }

    /// `random_image` for planes of any size.
    fn random_image_of<P: Pixel>(
        rng: &mut Rng,
        size: [(usize, usize); 3],
        planes: usize,
        bit_depth: u8,
        margin: usize,
    ) -> Image<P> {
        let mut image = Image::new(size, margin, P::default());
        let scale = 1 << (bit_depth - 8);
        let max = (1 << bit_depth) - 1;
        for plane in 0..planes {
            let (w, h) = size[plane];
            let middle = match rng.below(8) {
                0 => rng.range(0, 6),
                1 => rng.range(249, 255),
                _ => rng.range(30, 225),
            };
            let regions_across = w.div_ceil(16);
            let regions: Vec<[i32; 3]> = (0..regions_across * h.div_ceil(16))
                .map(|_| [rng.range(-10, 10), rng.pick(&[0, 0, 0, 1, 2, 5]), rng.pick(&[0, 0, 1, 2, 6, 30, 100])])
                .collect();
            let fine = rng.chance(2);
            for cell_y in 0..h.div_ceil(4) {
                for cell_x in 0..w.div_ceil(4) {
                    let [base, cell_amp, noise_amp] = regions[(cell_y / 4) * regions_across + cell_x / 4];
                    let cell = rng.range(-cell_amp, cell_amp);
                    for y in cell_y * 4..(cell_y * 4 + 4).min(h) {
                        for x in cell_x * 4..(cell_x * 4 + 4).min(w) {
                            let value = (middle + base + cell + rng.range(-noise_amp, noise_amp)) * scale
                                + if fine { rng.range(0, scale - 1) } else { 0 };
                            image.put(plane, x, y, P::from_i32(value.clamp(0, max)));
                        }
                    }
                }
            }
        }
        image
    }

    /// The standard's text as literally as possible, one pixel at a time.
    struct Reference<'a> {
        f: &'a Described<'a>,
        cur: [Vec<i32>; 3],
        size: [(usize, usize); 3],
        /// How often each filter was run: none, narrow with and without hev, and
        /// the wide ones with 6, 8 and 16 pixels.
        used: [usize; 6],
    }

    impl<'a> Reference<'a> {
        fn new<P: Pixel>(f: &'a Described<'a>, image: &Image<P>) -> Self {
            let cur = std::array::from_fn(|plane| {
                let (w, h) = image.size[plane];
                (0..w * h).map(|i| image.at(plane, i % w, i / w).to_i32()).collect()
            });
            Self { f, cur, size: image.size, used: [0; 6] }
        }

        fn at(&self, plane: usize, y: i32, x: i32) -> usize {
            let (w, h) = self.size[plane];
            assert!(x >= 0 && (x as usize) < w && y >= 0 && (y as usize) < h, "texten läser utanför rutorna");
            y as usize * w + x as usize
        }

        fn get(&self, plane: usize, y: i32, x: i32) -> i32 {
            self.cur[plane][self.at(plane, y, x)]
        }

        fn set(&mut self, plane: usize, y: i32, x: i32, value: i32) {
            let at = self.at(plane, y, x);
            self.cur[plane][at] = value;
        }

        /// 7.4 step 1 and 7.14.1
        fn loop_filter(&mut self) {
            let f = self.f;
            if f.loop_filter_level[0] == 0 && f.loop_filter_level[1] == 0 {
                return;
            }
            for plane in 0..f.num_planes {
                if plane == 0 || f.loop_filter_level[1 + plane] != 0 {
                    for pass in 0..2 {
                        let row_step = if plane == 0 { 1 } else { 1 << f.subsampling_y };
                        let col_step = if plane == 0 { 1 } else { 1 << f.subsampling_x };
                        for row in (0..f.mi_rows).step_by(row_step) {
                            for col in (0..f.mi_cols).step_by(col_step) {
                                self.edge(plane, pass, row, col);
                            }
                        }
                    }
                }
            }
        }

        /// 7.14.2
        fn edge(&mut self, plane: usize, pass: usize, row: usize, col: usize) {
            let f = self.f;
            let (sub_x, sub_y) = if plane == 0 { (0, 0) } else { (usize::from(f.subsampling_x), usize::from(f.subsampling_y)) };
            let (dx, dy) = if pass == 0 { (1, 0) } else { (0, 1) };
            let x = col * MI_SIZE;
            let y = row * MI_SIZE;
            let row = row | sub_y;
            let col = col | sub_x;
            let on_screen = if x >= f.frame_width {
                false
            } else if y >= f.frame_height {
                false
            } else if pass == 0 && x == 0 {
                false
            } else {
                !(pass == 1 && y == 0)
            };
            if !on_screen {
                return;
            }
            let x_p = x >> sub_x;
            let y_p = y >> sub_y;
            let prev_row = row - (dy << sub_y);
            let prev_col = col - (dx << sub_x);
            let mi_size = usize::from(f.mi.at(row, col).mi_size);
            let tx_sz = usize::from(*f.tx_sizes[plane].at(row >> sub_y, col >> sub_x));
            let plane_size = usize::from(SUBSAMPLED_SIZE[mi_size][sub_x][sub_y]);
            let skip = f.mi.at(row, col).skip();
            let is_intra = f.mi.at(row, col).ref_frame[0] <= INTRA_FRAME;
            let prev_tx_sz = usize::from(*f.tx_sizes[plane].at(prev_row >> sub_y, prev_col >> sub_x));
            let block_width = 4 * usize::from(NUM_4X4_BLOCKS_WIDE[plane_size]);
            let block_height = 4 * usize::from(NUM_4X4_BLOCKS_HIGH[plane_size]);
            let is_block_edge = if pass == 0 && x_p % block_width == 0 { true } else { pass == 1 && y_p % block_height == 0 };
            let is_tx_edge = if pass == 0 && x_p % usize::from(TX_WIDTH[tx_sz]) == 0 {
                true
            } else {
                pass == 1 && y_p % usize::from(TX_HEIGHT[tx_sz]) == 0
            };
            let apply_filter = if !is_tx_edge { false } else { is_block_edge || !skip || is_intra };
            let filter_size = Self::filter_size(tx_sz, prev_tx_sz, pass, plane);
            let (mut lvl, mut limit, mut blimit, mut thresh) = self.strength(row, col, plane, pass);
            if lvl == 0 {
                (lvl, limit, blimit, thresh) = self.strength(prev_row, prev_col, plane, pass);
            }
            for i in 0..MI_SIZE {
                if apply_filter && lvl > 0 {
                    let (x, y) = ((x_p + dy * i) as i32, (y_p + dx * i) as i32);
                    self.sample_filter(x, y, plane, limit, blimit, thresh, dx as i32, dy as i32, filter_size);
                }
            }
        }

        /// 7.14.3
        fn filter_size(tx_sz: usize, prev_tx_sz: usize, pass: usize, plane: usize) -> i32 {
            let base_size = if pass == 0 {
                TX_WIDTH[prev_tx_sz].min(TX_WIDTH[tx_sz])
            } else {
                TX_HEIGHT[prev_tx_sz].min(TX_HEIGHT[tx_sz])
            };
            if plane == 0 { 16.min(i32::from(base_size)) } else { 8.min(i32::from(base_size)) }
        }

        /// 7.14.4
        fn strength(&self, row: usize, col: usize, plane: usize, pass: usize) -> (i32, i32, i32, i32) {
            let f = self.f;
            let mi = f.mi.at(row, col);
            let segment = usize::from(mi.segment_id());
            let reference = mi.ref_frame[0];
            let mode = mi.y_mode;
            let mode_type = usize::from(mode >= NEARESTMV && mode != GLOBALMV && mode != GLOBAL_GLOBALMV);
            let delta_lf = f.delta_lf.at(row, col);
            let delta_lf = if !f.delta_lf_multi {
                delta_lf[0]
            } else {
                delta_lf[if plane == 0 { pass } else { plane + 1 }]
            };
            let lvl = self.strength_selection(segment, reference, mode_type, i32::from(delta_lf), plane, pass);
            let sharpness = i32::from(f.loop_filter_sharpness);
            let shift = if sharpness > 4 {
                2
            } else if sharpness > 0 {
                1
            } else {
                0
            };
            let limit = if sharpness > 0 { (lvl >> shift).clamp(1, 9 - sharpness) } else { 1.max(lvl >> shift) };
            let blimit = 2 * (lvl + 2) + limit;
            let thresh = lvl >> 4;
            (lvl, limit, blimit, thresh)
        }

        /// 7.14.5
        fn strength_selection(
            &self,
            segment: usize,
            reference: i8,
            mode_type: usize,
            delta_lf: i32,
            plane: usize,
            pass: usize,
        ) -> i32 {
            let f = self.f;
            let i = if plane == 0 { pass } else { plane + 1 };
            let base_filter_level = (delta_lf + i32::from(f.loop_filter_level[i])).clamp(0, MAX_LOOP_FILTER);
            let mut lvl_seg = base_filter_level;
            let feature = SEG_LVL_ALT_LF_Y_V + i;
            if f.segmentation_enabled && f.feature_enabled[segment][feature] {
                lvl_seg += i32::from(f.feature_data[segment][feature]);
                lvl_seg = lvl_seg.clamp(0, MAX_LOOP_FILTER);
            }
            if f.loop_filter_delta_enabled {
                let n_shift = lvl_seg >> 5;
                if reference == INTRA_FRAME {
                    lvl_seg += i32::from(f.loop_filter_ref_deltas[INTRA_FRAME as usize]) << n_shift;
                } else {
                    lvl_seg += (i32::from(f.loop_filter_ref_deltas[reference as usize]) << n_shift)
                        + (i32::from(f.loop_filter_mode_deltas[mode_type]) << n_shift);
                }
                lvl_seg = lvl_seg.clamp(0, MAX_LOOP_FILTER);
            }
            lvl_seg
        }

        /// 7.14.6.1
        #[allow(clippy::too_many_arguments)]
        fn sample_filter(
            &mut self,
            x: i32,
            y: i32,
            plane: usize,
            limit: i32,
            blimit: i32,
            thresh: i32,
            dx: i32,
            dy: i32,
            filter_size: i32,
        ) {
            let (hev_mask, filter_mask, flat_mask, flat_mask2) =
                self.filter_mask(x, y, plane, limit, blimit, thresh, dx, dy, filter_size);
            if !filter_mask {
                self.used[0] += 1;
            } else if filter_size == 4 || !flat_mask {
                self.used[if hev_mask { 1 } else { 2 }] += 1;
                self.narrow_filter(hev_mask, x, y, plane, dx, dy);
            } else if filter_size == 8 || !flat_mask2 {
                self.used[if plane == 0 { 4 } else { 3 }] += 1;
                self.wide_filter(x, y, plane, dx, dy, 3);
            } else {
                self.used[5] += 1;
                self.wide_filter(x, y, plane, dx, dy, 4);
            }
        }

        /// 7.14.6.2
        #[allow(clippy::too_many_arguments)]
        fn filter_mask(
            &self,
            x: i32,
            y: i32,
            plane: usize,
            limit: i32,
            blimit: i32,
            thresh: i32,
            dx: i32,
            dy: i32,
            filter_size: i32,
        ) -> (bool, bool, bool, bool) {
            let bit_depth = u32::from(self.f.bit_depth);
            let q = |i: i32| self.get(plane, y + dy * i, x + dx * i);
            let p = |i: i32| self.get(plane, y - dy * (i + 1), x - dx * (i + 1));
            let (q0, q1, p0, p1) = (q(0), q(1), p(0), p(1));
            let mut hev_mask = false;
            let thresh_bd = thresh << (bit_depth - 8);
            hev_mask |= (p1 - p0).abs() > thresh_bd;
            hev_mask |= (q1 - q0).abs() > thresh_bd;
            let filter_len = if filter_size == 4 {
                4
            } else if plane != 0 {
                6
            } else if filter_size == 8 {
                8
            } else {
                16
            };
            let limit_bd = limit << (bit_depth - 8);
            let blimit_bd = blimit << (bit_depth - 8);
            let mut mask = false;
            mask |= (p1 - p0).abs() > limit_bd;
            mask |= (q1 - q0).abs() > limit_bd;
            mask |= (p0 - q0).abs() * 2 + (p1 - q1).abs() / 2 > blimit_bd;
            if filter_len >= 6 {
                mask |= (p(2) - p1).abs() > limit_bd;
                mask |= (q(2) - q1).abs() > limit_bd;
            }
            if filter_len >= 8 {
                mask |= (p(3) - p(2)).abs() > limit_bd;
                mask |= (q(3) - q(2)).abs() > limit_bd;
            }
            let filter_mask = !mask;
            let threshold_bd = 1 << (bit_depth - 8);
            let mut flat_mask = false;
            if filter_size >= 8 {
                let mut mask = false;
                mask |= (p1 - p0).abs() > threshold_bd;
                mask |= (q1 - q0).abs() > threshold_bd;
                mask |= (p(2) - p0).abs() > threshold_bd;
                mask |= (q(2) - q0).abs() > threshold_bd;
                if filter_len >= 8 {
                    mask |= (p(3) - p0).abs() > threshold_bd;
                    mask |= (q(3) - q0).abs() > threshold_bd;
                }
                flat_mask = !mask;
            }
            let mut flat_mask2 = false;
            if filter_size >= 16 {
                let mut mask = false;
                mask |= (p(6) - p0).abs() > threshold_bd;
                mask |= (q(6) - q0).abs() > threshold_bd;
                mask |= (p(5) - p0).abs() > threshold_bd;
                mask |= (q(5) - q0).abs() > threshold_bd;
                mask |= (p(4) - p0).abs() > threshold_bd;
                mask |= (q(4) - q0).abs() > threshold_bd;
                flat_mask2 = !mask;
            }
            (hev_mask, filter_mask, flat_mask, flat_mask2)
        }

        /// 7.14.6.3
        fn narrow_filter(&mut self, hev_mask: bool, x: i32, y: i32, plane: usize, dx: i32, dy: i32) {
            let bit_depth = u32::from(self.f.bit_depth);
            let filter4_clamp = |value: i32| value.clamp(-(1 << (bit_depth - 1)), (1 << (bit_depth - 1)) - 1);
            let q0 = self.get(plane, y, x);
            let q1 = self.get(plane, y + dy, x + dx);
            let p0 = self.get(plane, y - dy, x - dx);
            let p1 = self.get(plane, y - dy * 2, x - dx * 2);
            let ps1 = p1 - (0x80 << (bit_depth - 8));
            let ps0 = p0 - (0x80 << (bit_depth - 8));
            let qs0 = q0 - (0x80 << (bit_depth - 8));
            let qs1 = q1 - (0x80 << (bit_depth - 8));
            let mut filter = if hev_mask { filter4_clamp(ps1 - qs1) } else { 0 };
            filter = filter4_clamp(filter + 3 * (qs0 - ps0));
            let filter1 = filter4_clamp(filter + 4) >> 3;
            let filter2 = filter4_clamp(filter + 3) >> 3;
            let oq0 = filter4_clamp(qs0 - filter1) + (0x80 << (bit_depth - 8));
            let op0 = filter4_clamp(ps0 + filter2) + (0x80 << (bit_depth - 8));
            self.set(plane, y, x, oq0);
            self.set(plane, y - dy, x - dx, op0);
            if !hev_mask {
                filter = (filter1 + 1) >> 1;
                let oq1 = filter4_clamp(qs1 - filter) + (0x80 << (bit_depth - 8));
                let op1 = filter4_clamp(ps1 + filter) + (0x80 << (bit_depth - 8));
                self.set(plane, y + dy, x + dx, oq1);
                self.set(plane, y - dy * 2, x - dx * 2, op1);
            }
        }

        /// 7.14.6.4
        fn wide_filter(&mut self, x: i32, y: i32, plane: usize, dx: i32, dy: i32, log2_size: u32) {
            let n: i32 = if log2_size == 4 {
                6
            } else if plane == 0 {
                3
            } else {
                2
            };
            let n2: i32 = if log2_size == 3 && plane == 0 { 0 } else { 1 };
            let mut filtered = [0i32; 12];
            for i in -n..n {
                let mut t = 0;
                for j in -n..=n {
                    let p = (i + j).clamp(-(n + 1), n);
                    let tap = if j.abs() <= n2 { 2 } else { 1 };
                    t += self.get(plane, y + p * dy, x + p * dx) * tap;
                }
                filtered[(i + n) as usize] = (t + (1 << (log2_size - 1))) >> log2_size;
            }
            for i in -n..n {
                self.set(plane, y + i * dy, x + i * dx, filtered[(i + n) as usize]);
            }
        }
    }

    /// The whole picture plane by plane and pass by pass, as in 7.14.1.
    fn filter_whole<P: Pixel>(f: &Described, image: &mut Image<P>) {
        filter_cells(&f.frame(&f.cells()), image);
    }

    fn filter_cells<P: Pixel>(f: &LfFrame, image: &mut Image<P>) {
        let mut planes = image.planes();
        for plane in 0..3 {
            for pass in 0..2 {
                // SAFETY: as in `loop_filter_rows` above.
                unsafe { rows_at(LEVEL.get(), f, plane, &mut planes, pass, 0, f.mi_rows) };
            }
        }
    }

    fn assert_same<P: Pixel>(reference: &Reference, image: &Image<P>, what: &str) {
        for plane in 0..3 {
            let (w, h) = image.size[plane];
            for y in 0..h {
                for x in 0..w {
                    let (want, got) = (reference.cur[plane][y * w + x], image.at(plane, x, y).to_i32());
                    assert_eq!(want, got, "{what}: plan {plane}, punkt ({x}, {y})");
                }
            }
        }
    }

    fn compare_with_text<P: Pixel>(rng: &mut Rng, shape: Shape, used: &mut [usize; 6]) {
        let s = random_stream(rng, shape);
        let f = s.frame();
        let mut image: Image<P> = random_image(rng, &s, 0);
        let mut reference = Reference::new(&f, &image);
        reference.loop_filter();
        filter_whole(&f, &mut image);
        assert_same(&reference, &image, &format!("{shape:?}"));
        for (total, count) in used.iter_mut().zip(reference.used) {
            *total += count;
        }
    }

    #[test]
    fn samma_som_textens_ordning() {
        on_each_level(|| {
            let mut rng = Rng(1);
            let mut used = [0; 6];
            for round in 0..160 {
                let mut shape = random_shape(&mut rng, if round % 8 == 0 { 300 } else { 150 }, 150);
                // The first two rounds: even dimensions, then anything.
                if round < 2 {
                    (shape.width, shape.height) = (128, 64);
                }
                if shape.bit_depth == 8 {
                    compare_with_text::<u8>(&mut rng, shape, &mut used);
                } else {
                    compare_with_text::<u16>(&mut rng, shape, &mut used);
                }
            }
            // Every filter must have been tested properly.
            assert!(used.iter().all(|&count| count > 2000), "{used:?}");
        });
    }

    /// Superblock row by superblock row in different orders, and in two threads.
    fn rows_in_many_orders<P: Pixel>(rng: &mut Rng, shape: Shape) {
        let s = random_stream(rng, shape);
        let f = s.frame();
        let original: Image<P> = random_image(rng, &s, 0);
        let mut reference = Reference::new(&f, &original);
        reference.loop_filter();
        let step = rng.pick(&[16, 16, 32]);
        let starts: Vec<usize> = (0..s.mi_rows).step_by(step).collect();

        // All of pass 0 followed by all of pass 1, row by row.
        let mut image = original.clone();
        let mut planes = image.planes();
        for pass in 0..2 {
            for &start in &starts {
                for plane in 0..3 {
                    loop_filter_rows(&f, plane, &mut planes, pass, start, start + step);
                }
            }
        }
        assert_same(&reference, &image, "pass för pass");

        // Like the decoder: pass 0 for the row, then pass 1 for the same row.
        let mut image = original.clone();
        let mut planes = image.planes();
        for &start in &starts {
            for pass in 0..2 {
                for plane in 0..3 {
                    loop_filter_rows(&f, plane, &mut planes, pass, start, start + step);
                }
            }
        }
        assert_same(&reference, &image, "rad för rad");

        // Pass 1 one row behind pass 0, and the planes in reverse order.
        let mut image = original.clone();
        let mut planes = image.planes();
        for i in 0..=starts.len() {
            for plane in (0..3).rev() {
                if i < starts.len() {
                    loop_filter_rows(&f, plane, &mut planes, 0, starts[i], starts[i] + step);
                }
                if i > 0 {
                    loop_filter_rows(&f, plane, &mut planes, 1, starts[i - 1], starts[i - 1] + step);
                }
            }
        }
        assert_same(&reference, &image, "pass 1 en rad efter");

        // The rows in random order within each pass.
        let mut image = original.clone();
        let mut planes = image.planes();
        for pass in 0..2 {
            let mut order = starts.clone();
            for i in (1..order.len()).rev() {
                order.swap(i, rng.below(i + 1));
            }
            for &start in &order {
                for plane in 0..3 {
                    loop_filter_rows(&f, plane, &mut planes, pass, start, start + step);
                }
            }
        }
        assert_same(&reference, &image, "slumpad ordning");

        // Two threads that take every other row.
        let mut image = original.clone();
        let planes = image.planes();
        let level = LEVEL.get();
        for pass in 0..2 {
            std::thread::scope(|scope| {
                for thread in 0..2 {
                    let (f, starts) = (&f, &starts);
                    let mut planes = planes;
                    scope.spawn(move || {
                        LEVEL.set(level);
                        for &start in starts.iter().skip(thread).step_by(2) {
                            for plane in 0..3 {
                                loop_filter_rows(f, plane, &mut planes, pass, start, start + step);
                            }
                        }
                    });
                }
            });
        }
        assert_same(&reference, &image, "två trådar");

        // Rows that do not follow the superblocks also work, in order from the top.
        let mut image = original.clone();
        let mut planes = image.planes();
        for pass in 0..2 {
            let mut start = 0;
            while start < s.mi_rows {
                let end = start + 1 + rng.below(9);
                for plane in 0..3 {
                    loop_filter_rows(&f, plane, &mut planes, pass, start, end);
                }
                start = end;
            }
        }
        assert_same(&reference, &image, "ojämna rader");

        // Any order at all, as long as pass 1 for a row waits for
        // pass 0 for that row and the row above. Nothing else is required.
        let mut image = original.clone();
        let mut planes = image.planes();
        for plane in 0..3 {
            let mut left: Vec<(usize, usize)> = (0..starts.len()).flat_map(|i| [(i, 0), (i, 1)]).collect();
            while !left.is_empty() {
                let waits = |i: usize| left.iter().any(|&(other, pass)| pass == 0 && (other == i || other + 1 == i));
                let ready: Vec<usize> = (0..left.len()).filter(|&at| left[at].1 == 0 || !waits(left[at].0)).collect();
                let (i, pass) = left.swap_remove(rng.pick(&ready));
                loop_filter_rows(&f, plane, &mut planes, pass, starts[i], starts[i] + step);
            }
        }
        assert_same(&reference, &image, "fri ordning");
    }

    #[test]
    fn rad_for_rad_ger_samma_som_hela_bilden() {
        on_each_level(|| {
            let mut rng = Rng(2);
            for _ in 0..40 {
                let shape = random_shape(&mut rng, 200, 330);
                if shape.bit_depth == 8 {
                    rows_in_many_orders::<u8>(&mut rng, shape);
                } else {
                    rows_in_many_orders::<u16>(&mut rng, shape);
                }
            }
        });
    }

    /// A call reads and writes only the rows stated at
    /// `loop_filter_rows`: pass 0 its own, pass 1 also at most 7 above
    /// (reads) and 6 above (writes) in luma, 3 and 2 in the chroma planes.
    #[test]
    fn ett_anrop_haller_sig_till_sina_rader() {
        on_each_level(|| {
            let mut rng = Rng(8);
            // Whether the topmost row was ever read and written, for luma and chroma.
            let mut read_top = [false; 2];
            let mut wrote_top = [false; 2];
            for _ in 0..60 {
                let shape = Shape { bit_depth: 8, ..random_shape(&mut rng, 150, 330) };
                let s = random_stream(&mut rng, shape);
                let f = s.frame();
                // An even start, and an end that is a multiple of 4.
                let start = 2 * rng.below(s.mi_rows / 2);
                let end = (start / 4 + 1 + rng.below(8)) * 4;
                let image: Image<u8> = random_image(&mut rng, &s, 0);
                let run = |from: &Image<u8>, plane: usize, pass: usize| {
                    let mut to = from.clone();
                    loop_filter_rows(&f, plane, &mut to.planes(), pass, start, end);
                    to
                };
                for plane in 0..s.planes {
                    let ((w, h), sub_y) = (s.size(plane), s.sub(plane).1);
                    let noise = |rng: &mut Rng, image: &mut Image<u8>, y: usize| {
                        (0..w).for_each(|x| image.put(plane, x, y, rng.below(256) as u8));
                    };
                    for pass in 0..2 {
                        let (above_read, above_write) = match (pass, plane) {
                            (0, _) => (0, 0),
                            (_, 0) => (7, 6),
                            _ => (3, 2),
                        };
                        let (first, last) = ((4 * start) >> sub_y, ((4 * end) >> sub_y).min(h));
                        let reads = first.saturating_sub(above_read)..last;
                        let writes = first.saturating_sub(above_write)..last;
                        let filtered = run(&image, plane, pass);
                        // The same picture with something else in all rows that must not be read.
                        let mut other = image.clone();
                        for y in (0..h).filter(|y| !reads.contains(y)) {
                            noise(&mut rng, &mut other, y);
                        }
                        let other_filtered = run(&other, plane, pass);
                        for y in 0..h {
                            for x in 0..w {
                                if writes.contains(&y) {
                                    let (one, other) = (filtered.at(plane, x, y), other_filtered.at(plane, x, y));
                                    assert_eq!(one, other, "{shape:?}: läste utanför");
                                } else {
                                    assert_eq!(filtered.at(plane, x, y), image.at(plane, x, y), "{shape:?}: skrev utanför");
                                    let (after, before) = (other_filtered.at(plane, x, y), other.at(plane, x, y));
                                    assert_eq!(after, before, "{shape:?}: skrev utanför");
                                }
                            }
                        }
                        // The limits are not too wide: the topmost row is used.
                        if pass == 1 && first >= above_read {
                            let kind = usize::from(plane > 0);
                            let top = writes.start;
                            wrote_top[kind] |= (0..w).any(|x| filtered.at(plane, x, top) != image.at(plane, x, top));
                            let mut other = image.clone();
                            noise(&mut rng, &mut other, reads.start);
                            let other_filtered = run(&other, plane, pass);
                            let differs = |y: usize| (0..w).any(|x| filtered.at(plane, x, y) != other_filtered.at(plane, x, y));
                            read_top[kind] |= writes.clone().any(differs);
                        }
                    }
                }
            }
            assert!(read_top == [true; 2] && wrote_top == [true; 2], "{read_top:?} {wrote_top:?}");
        });
    }

    #[test]
    fn platt_bild_ar_oforandrad() {
        on_each_level(|| {
            let mut rng = Rng(3);
            for round in 0..40 {
                let shape = random_shape(&mut rng, 150, 150);
                let s = random_stream(&mut rng, shape);
                let max = (1 << shape.bit_depth) - 1;
                let value = [0, max, max / 2, rng.range(0, max)][round % 4];
                let size = std::array::from_fn(|plane| s.size(plane));
                if shape.bit_depth == 8 {
                    let flat = Image::new(size, 0, value as u8);
                    let mut image = flat.clone();
                    filter_whole(&s.frame(), &mut image);
                    assert!(image == flat, "{shape:?}");
                } else {
                    let flat = Image::new(size, 0, value as u16);
                    let mut image = flat.clone();
                    filter_whole(&s.frame(), &mut image);
                    assert!(image == flat, "{shape:?}");
                }
            }
        });
    }

    #[test]
    fn niva_noll_ror_inget() {
        on_each_level(|| {
            let mut rng = Rng(4);
            for _ in 0..30 {
                let shape = Shape { bit_depth: 8, ..random_shape(&mut rng, 150, 150) };
                let mut s = random_stream(&mut rng, shape);
                let original: Image<u8> = random_image(&mut rng, &s, 0);

                // Zero for luma in both directions: the filter is not run at all (7.4).
                s.level = [0, 0, 63, 63];
                let mut image = original.clone();
                filter_whole(&s.frame(), &mut image);
                assert!(image == original, "{shape:?}");

                // Zero for a chroma plane: that plane is not touched.
                s.level = [40, 40, 0, 40];
                let mut image = original.clone();
                filter_whole(&s.frame(), &mut image);
                assert!(image.data[1] == original.data[1], "{shape:?}");
                s.level = [40, 40, 40, 0];
                let mut image = original.clone();
                filter_whole(&s.frame(), &mut image);
                assert!(image.data[2] == original.data[2], "{shape:?}");

                // Level zero in every cell, but not in the frame header.
                s.level = [1, 1, 1, 1];
                s.delta_enabled = false;
                s.segmentation_enabled = false;
                s.delta_lf_present = true;
                s.delta_lf.fill([-1; 4]);
                let mut image = original.clone();
                filter_whole(&s.frame(), &mut image);
                assert!(image == original, "{shape:?}");
            }
        });
    }

    #[test]
    fn delta_lf_lases_inte_nar_de_inte_finns() {
        on_each_level(|| {
            let mut rng = Rng(5);
            for _ in 0..10 {
                let shape = Shape { bit_depth: 8, ..random_shape(&mut rng, 100, 100) };
                let mut s = random_stream(&mut rng, shape);
                s.delta_lf_present = false;
                s.delta_lf.fill([0; 4]);
                let original: Image<u8> = random_image(&mut rng, &s, 0);
                let mut expected = original.clone();
                filter_whole(&s.frame(), &mut expected);
                for delta_lf in &mut s.delta_lf {
                    *delta_lf = std::array::from_fn(|_| rng.range(-63, 63) as i8);
                }
                let mut image = original.clone();
                filter_whole(&s.frame(), &mut image);
                assert!(image == expected, "{shape:?}");
            }
        });
    }

    /// The planes lie in the middle of larger buffers, and the views are sometimes larger than
    /// the cells. Nothing outside the cells may be read or written.
    #[test]
    fn inget_utanfor_rutorna_lases_eller_skrivs() {
        on_each_level(|| {
            let mut rng = Rng(6);
            for round in 0..60 {
                let shape = Shape { bit_depth: 10, ..random_shape(&mut rng, 150, 150) };
                let s = random_stream(&mut rng, shape);
                let f = s.frame();
                let plain: Image<u16> = random_image(&mut rng, &s, 0);
                let mut expected = plain.clone();
                filter_whole(&f, &mut expected);

                // The same picture with a frame of garbage around it.
                let margin = 9;
                let mut framed = Image::new(plain.size, margin, 0u16);
                for value in framed.data.iter_mut().flatten() {
                    *value = rng.below(1024) as u16;
                }
                for plane in 0..3 {
                    let (w, h) = plain.size[plane];
                    for y in 0..h {
                        for x in 0..w {
                            framed.put(plane, x, y, plain.at(plane, x, y));
                        }
                    }
                }
                let before = framed.clone();
                if round % 2 == 0 {
                    filter_whole(&f, &mut framed);
                } else {
                    // Views that also include the frame to the right and below.
                    let size = framed.size;
                    let mut index = 0;
                    let mut planes = framed.data.each_mut().map(|data| {
                        let (w, h) = size[index];
                        index += 1;
                        let stride = w + 2 * margin;
                        if w == 0 {
                            return PlaneMut::from_slice(&mut data[..0], stride, 0, 0);
                        }
                        PlaneMut::from_slice(&mut data[margin * stride + margin..], stride, w + margin, h + margin)
                    });
                    for plane in 0..3 {
                        for pass in 0..2 {
                            loop_filter_rows(&f, plane, &mut planes, pass, 0, usize::MAX);
                        }
                    }
                }
                for plane in 0..3 {
                    let (w, h) = plain.size[plane];
                    let stride = framed.stride(plane);
                    for (i, (&now, &was)) in framed.data[plane].iter().zip(&before.data[plane]).enumerate() {
                        let (x, y) = (i % stride, i / stride);
                        if (margin..margin + w).contains(&x) && (margin..margin + h).contains(&y) {
                            assert_eq!(now, expected.at(plane, x - margin, y - margin), "{shape:?} plan {plane}");
                        } else {
                            assert_eq!(now, was, "{shape:?}: skrev utanför i plan {plane} vid ({x}, {y})");
                        }
                    }
                }
            }
        });
    }

    /// One round of garbage: cells, sizes and headers with any values at all,
    /// and twelve calls at random. Without `bit_depth` that is anything too.
    /// The pixels are kept below `1 << pixel_bits`. Returns the picture afterwards.
    fn garbage<P: Pixel>(seed: u64, round: usize, bit_depth: Option<u8>, pixel_bits: u32) -> Image<P> {
        let mut rng = Rng(seed);
        let mi_rows = rng.below(40);
        let mi_cols = rng.below(40);
        let mut delta_lf = Vec::new();
        let mi: Vec<Mi> = (0..mi_rows * mi_cols)
            .map(|_| {
                let mut bytes = [0u8; 12];
                bytes.fill_with(|| rng.next() as u8);
                delta_lf.push([bytes[6] as i8, bytes[7] as i8, bytes[8] as i8, bytes[9] as i8]);
                Mi {
                    ref_frame: [bytes[0] as i8, bytes[1] as i8],
                    mi_size: if round % 2 == 0 { bytes[2] } else { bytes[2] % 22 },
                    y_mode: bytes[3],
                    flags: bytes[4],
                    ..Mi::default()
                }
            })
            .collect();
        let grids: [(usize, usize, Vec<u8>); 3] = std::array::from_fn(|_| {
            let (rows, cols) = (rng.below(45), rng.below(45));
            let size = |rng: &mut Rng| if round % 4 < 2 { rng.next() as u8 } else { rng.below(19) as u8 };
            (rows, cols, (0..rows * cols).map(|_| size(&mut rng)).collect())
        });
        let mut any = || rng.next();
        let f = Described {
            mi: MiView::from_slice(&mi, mi_cols, mi_rows, mi_cols),
            delta_lf: GridRef::from_slice(&delta_lf, mi_cols, mi_rows, mi_cols),
            tx_sizes: std::array::from_fn(|i| GridRef::from_slice(&grids[i].2, grids[i].1, grids[i].0, grids[i].1)),
            mi_rows: [mi_rows, any() as usize % 60, usize::MAX][any() as usize % 3],
            mi_cols: [mi_cols, any() as usize % 60, usize::MAX][any() as usize % 3],
            frame_width: [any() as usize % 200, usize::MAX][any() as usize % 2],
            frame_height: [any() as usize % 200, usize::MAX][any() as usize % 2],
            subsampling_x: any() as u8 % 3,
            subsampling_y: any() as u8 % 3,
            num_planes: any() as usize % 5,
            bit_depth: bit_depth.unwrap_or(any() as u8),
            loop_filter_level: std::array::from_fn(|_| any() as u8),
            loop_filter_sharpness: any() as u8,
            loop_filter_delta_enabled: any() % 2 == 0,
            loop_filter_ref_deltas: std::array::from_fn(|_| any() as i8),
            loop_filter_mode_deltas: std::array::from_fn(|_| any() as i8),
            delta_lf_present: any() % 2 == 0,
            delta_lf_multi: any() % 2 == 0,
            segmentation_enabled: any() % 2 == 0,
            feature_enabled: std::array::from_fn(|_| std::array::from_fn(|_| any() % 2 == 0)),
            feature_data: std::array::from_fn(|_| std::array::from_fn(|_| any() as i16)),
        };
        let size = std::array::from_fn(|_| (rng.below(170), rng.below(170)));
        let margin = 3;
        let mut image = Image::new(size, margin, P::default());
        for value in image.data.iter_mut().flatten() {
            *value = P::from_i32((rng.next() & ((1 << pixel_bits) - 1)) as i32);
        }
        let before = image.clone();
        let mut planes = image.planes();
        for _ in 0..12 {
            let (plane, pass) = (rng.below(4), rng.below(3));
            let (start, end) = (rng.below(50), [rng.below(50), usize::MAX][rng.below(2)]);
            loop_filter_rows(&f, plane, &mut planes, pass, start, end);
        }
        for plane in 0..3 {
            let (w, h) = size[plane];
            let stride = image.stride(plane);
            for (i, (&now, &was)) in image.data[plane].iter().zip(&before.data[plane]).enumerate() {
                let (x, y) = (i % stride, i / stride);
                let inside = (margin..margin + w).contains(&x) && (margin..margin + h).contains(&y);
                assert!(inside || now == was, "skrev utanför i plan {plane} vid ({x}, {y})");
            }
        }
        image
    }

    /// Any values at all, also impossible ones: nothing may crash or end up
    /// outside the planes, on any path. Where the pixels fit in the bit depth
    /// the paths must also give the same picture, whatever the cells look like.
    #[test]
    fn skrap_kraschar_inte() {
        let mut rng = Rng(7);
        for round in 0..400 {
            let seed = rng.next();
            let depth = rng.pick(&[8, 10, 12]);
            let (mut bytes, mut words) = (Vec::new(), Vec::new());
            for level in levels() {
                LEVEL.set(level);
                garbage::<u16>(seed, round, None, 16);
                // Too large numbers in the fast version: the picture differs from that of
                // the plain one, but nothing breaks.
                garbage::<u16>(seed, round, Some(depth), 16);
                bytes.push(garbage::<u8>(seed, round, Some(8), 8));
                words.push(garbage::<u16>(seed, round, Some(depth), u32::from(depth)));
            }
            assert!(bytes.iter().all(|image| *image == bytes[0]), "varv {round}: olika bilder med 8 bitar");
            assert!(words.iter().all(|image| *image == words[0]), "varv {round}: olika bilder med {depth} bitar");
        }
    }

    fn strength(lvl: i32, bit_depth: u8) -> (Strength, Depth) {
        // Sharpness 0: limit is the level itself.
        let bits = u32::from(bit_depth) - 8;
        let strength = Strength { limit: lvl << bits, blimit: (2 * (lvl + 2) + lvl) << bits, thresh: (lvl >> 4) << bits };
        (strength, Depth::new(bit_depth))
    }

    fn line(p: &[i32], q: &[i32]) -> Line {
        let mut line = [0; 14];
        for (i, &value) in p.iter().enumerate() {
            line[Q0 - 1 - i] = value;
        }
        line[Q0..Q0 + q.len()].copy_from_slice(q);
        line
    }

    /// Computed by hand from 7.14.6.3.
    #[test]
    fn smalt_filter_for_hand() {
        // Without hev two pixels on each side are changed.
        let (s, d) = strength(20, 8);
        let mut l = line(&[100, 100], &[110, 110]);
        assert!(filter_line(&mut l, Kind::Four, &s, &d));
        assert_eq!(l, line(&[104, 102], &[106, 108]));

        // With hev (thresh is 2) only p0 and q0 are changed.
        let (s, d) = strength(32, 8);
        let mut l = line(&[110, 100], &[120, 116]);
        assert!(filter_line(&mut l, Kind::Four, &s, &d));
        assert_eq!(l, line(&[112, 100], &[118, 116]));

        // Ten bits: filter is 120, filter1 and filter2 are 15, and half is 8.
        let (s, d) = strength(20, 10);
        let mut l = line(&[400, 400], &[440, 440]);
        assert!(filter_line(&mut l, Kind::Four, &s, &d));
        assert_eq!(l, line(&[415, 408], &[425, 432]));

        // Too large a step for blimit (2 * 13 * 2 + 0 > 64): no filter.
        let (s, d) = strength(20, 8);
        let mut l = line(&[100, 100], &[126, 126]);
        assert!(!filter_line(&mut l, Kind::Four, &s, &d));
        assert_eq!(l, line(&[100, 100], &[126, 126]));
    }

    /// Computed by hand from 7.14.6.4: a step from 100 to 116.
    #[test]
    fn breda_filter_for_hand() {
        let (s, d) = strength(20, 8);
        let mut l = line(&[100; 3], &[116; 3]);
        assert!(filter_line(&mut l, Kind::Six, &s, &d));
        assert_eq!(l, line(&[106, 102, 100], &[110, 114, 116]));

        let mut l = line(&[100; 4], &[116; 4]);
        assert!(filter_line(&mut l, Kind::Eight, &s, &d));
        assert_eq!(l, line(&[106, 104, 102, 100], &[110, 112, 114, 116]));

        let mut l = line(&[100; 7], &[116; 7]);
        assert!(filter_line(&mut l, Kind::Sixteen, &s, &d));
        assert_eq!(l, line(&[107, 105, 104, 103, 102, 101, 100], &[109, 111, 112, 113, 114, 115, 116]));

        // Not flat further out than four pixels: the filter with eight pixels.
        let mut l = line(&[100, 100, 100, 100, 100, 100, 98], &[116; 7]);
        assert!(filter_line(&mut l, Kind::Sixteen, &s, &d));
        assert_eq!(l, line(&[106, 104, 102, 100, 100, 100, 98], &[110, 112, 114, 116, 116, 116, 116]));

        // Not flat at all (p2 differs by 2 from p0): the narrow filter.
        let mut l = line(&[100, 100, 102, 102], &[110, 110, 110, 110]);
        assert!(filter_line(&mut l, Kind::Eight, &s, &d));
        assert_eq!(l, line(&[104, 102, 102, 102], &[106, 108, 110, 110]));
    }

    /// Two 8x8 blocks side by side, 100 and 116: the vertical edge
    /// between them gets the wide filter, and nothing else changes.
    #[test]
    fn en_kant_i_en_liten_bild() {
        on_each_level(|| {
            let mi = vec![Mi { mi_size: BLOCK_8X8, ..Mi::default() }; 8];
            let tx = vec![TX_8X8; 8];
            let grid = GridRef::from_slice(&tx, 4, 2, 4);
            let f = Described {
                mi: MiView::from_slice(&mi, 4, 2, 4),
                delta_lf: GridRef::from_slice(&[[0; 4]; 8], 4, 2, 4),
                tx_sizes: [grid; 3],
                mi_rows: 2,
                mi_cols: 4,
                frame_width: 16,
                frame_height: 8,
                subsampling_x: 1,
                subsampling_y: 1,
                num_planes: 1,
                bit_depth: 8,
                loop_filter_level: [20, 20, 0, 0],
                loop_filter_sharpness: 0,
                loop_filter_delta_enabled: false,
                loop_filter_ref_deltas: [0; 8],
                loop_filter_mode_deltas: [0; 2],
                delta_lf_present: false,
                delta_lf_multi: false,
                segmentation_enabled: false,
                feature_enabled: [[false; 8]; 8],
                feature_data: [[0; 8]; 8],
            };
            let mut image = Image::new([(16, 8), (0, 0), (0, 0)], 0, 100u8);
            for y in 0..8 {
                for x in 8..16 {
                    image.put(0, x, y, 116);
                }
            }
            filter_whole(&f, &mut image);
            let row = [100, 100, 100, 100, 100, 102, 104, 106, 110, 112, 114, 116, 116, 116, 116, 116];
            for y in 0..8 {
                assert_eq!(image.data[0][y * 16..y * 16 + 16], row);
            }
        });
    }

    /// How long a 1920x1080 picture takes on every path. Run with
    /// `cargo test --release lf::tests::fart -- --ignored --nocapture`.
    #[test]
    #[ignore]
    fn fart() {
        let mut rng = Rng(8);
        for (sub_x, sub_y, planes) in SHAPES {
            let shape = Shape { width: 1920, height: 1080, sub_x, sub_y, planes, bit_depth: 8 };
            let s = random_stream(&mut rng, shape);
            let f = s.frame();
            let cells = f.cells();
            let original: Image<u8> = random_image(&mut rng, &s, 0);
            let mut reference = Reference::new(&f, &original);
            reference.loop_filter();
            println!("{sub_x}{sub_y} {planes} plan, nivåer {:?}, rader per filter {:?}", s.level, reference.used);
            for level in levels() {
                LEVEL.set(level);
                let mut best = std::time::Duration::MAX;
                for _ in 0..10 {
                    let mut image = original.clone();
                    let start = std::time::Instant::now();
                    filter_cells(&f.frame(&cells), &mut image);
                    best = best.min(start.elapsed());
                }
                println!("  {level:?}: {best:?}");
            }
        }
    }

    /// The kernels in lf_simd.rs, called directly.
    #[cfg(any(target_arch = "x86_64", target_arch = "aarch64"))]
    mod kernels {
        use super::*;

        type Strengths = [Strength; MAX_LOOP_FILTER as usize + 1];

        /// A picture for the kernels: the extremes, pure noise or an ordinary picture.
        fn image<P: Pixel>(rng: &mut Rng, width: usize, height: usize, bit_depth: u8) -> Image<P> {
            let max = (1 << bit_depth) - 1;
            let size = [(width, height), (0, 0), (0, 0)];
            let style = rng.below(10);
            if style >= 5 {
                return random_image_of(rng, size, 1, bit_depth, 2);
            }
            let mut image = Image::new(size, 2, P::from_i32(rng.range(0, max)));
            for y in 0..height {
                for x in 0..width {
                    let value = match style {
                        0 => 0,
                        1 => max,
                        // The largest steps: 0 and the highest value alternating,
                        // pixel by pixel and cell by cell.
                        2 => ((x + y) % 2) as i32 * max,
                        3 => ((x / 4 + y / 4) % 2) as i32 * max,
                        _ => rng.range(0, max),
                    };
                    image.put(0, x, y, P::from_i32(value));
                }
            }
            image
        }

        /// Codes for `count` cells in a row: long runs of the same edge, gaps,
        /// varying levels and purely random ones, also some that no real
        /// picture gives. Sometimes a kind without a level, which must count as no edge.
        fn random_codes(rng: &mut Rng, count: usize) -> Vec<u8> {
            let (new_kind, new_level) = (rng.pick(&[1, 3, 10, 50]), rng.pick(&[1, 3, 10, 50]));
            let (mut kind, mut level) = (rng.below(5) as u8, rng.range(1, 63) as u8);
            let mut one = || {
                if rng.chance(new_kind) {
                    kind = rng.below(5) as u8;
                }
                if rng.chance(new_level) {
                    level = match rng.below(12) {
                        0 => 0,
                        1 => 1,
                        2 => 63,
                        _ => rng.range(1, 63) as u8,
                    };
                }
                if kind == 4 { 0 } else { kind << 6 | level }
            };
            (0..count).map(|_| one()).collect()
        }

        /// Like `Edges::decide`: if the filter does not fit in the plane there is no edge.
        fn fitting(code: u8, pass: usize, x: usize, y: usize, (width, height): (usize, usize)) -> u8 {
            let reach = [2, 3, 4, 7][usize::from(code >> 6)];
            let fits = if pass == 0 {
                x >= reach && x + reach <= width && y + MI_SIZE <= height
            } else {
                y >= reach && y + reach <= height && x + MI_SIZE <= width
            };
            if fits { code } else { 0 }
        }

        /// The plain version for one edge. The answer is how far from the edge anything
        /// changed: 1 is the closest pixels, 0 that nothing changed.
        fn plain_edge<P: Pixel>(
            buf: &mut PlaneMut<P>,
            pass: usize,
            x: usize,
            y: usize,
            code: u8,
            strength: &Strengths,
            depth: &Depth,
        ) -> usize {
            if code & 63 == 0 {
                return 0;
            }
            let reach = [2, 3, 4, 7][usize::from(code >> 6)];
            let window = |buf: &PlaneMut<P>| -> Vec<P> {
                let at = |line: usize, tap: usize| {
                    if pass == 0 { buf.get(x - reach + tap, y + line) } else { buf.get(x + line, y - reach + tap) }
                };
                (0..MI_SIZE * 2 * reach).map(|i| at(i / (2 * reach), i % (2 * reach))).collect()
            };
            let before = window(buf);
            filter_coded(buf, pass, x, y, code, strength, depth);
            let after = window(buf);
            let distance = |i: usize| {
                let tap = i % (2 * reach);
                if tap < reach { reach - tap } else { tap - reach + 1 }
            };
            (0..before.len()).filter(|&i| before[i] != after[i]).map(distance).max().unwrap_or(0)
        }

        /// `simd::vertical` and `simd::horizontal` over a whole plane, against the
        /// plain version edge by edge on a copy. `used[pass][kind][d]` counts
        /// the edges where the plain version changed something at most `d` pixels
        /// from the edge.
        fn against_plain<P: Pixel>(way: Level, rng: &mut Rng, bit_depth: u8, used: &mut [[[usize; 7]; 4]; 2]) {
            let size = (1 + rng.below(100), 1 + rng.below(70));
            let (width, height) = size;
            // The sharpness and the bit depth give the strengths; the rest of the picture is not used.
            let s = random_stream(rng, Shape { width: 8, height: 8, sub_x: 0, sub_y: 0, planes: 1, bit_depth });
            let depth = Depth::new(bit_depth);
            let original: Image<P> = image(rng, width, height, bit_depth);
            let across = width.div_ceil(MI_SIZE);
            for pass in 0..2 {
                let strength = strengths(s.sharpness, s.bit_depth);
                let (mut plain, mut fast) = (original.clone(), original.clone());
                let (mut plain_planes, mut fast_planes) = (plain.planes(), fast.planes());
                let (plain_buf, fast_buf) = (&mut plain_planes[0], &mut fast_planes[0]);
                let mut v = 0;
                while MI_SIZE * v < height {
                    // Pass 0 takes up to four rows of whole cells at once.
                    let units = if pass == 0 { rng.below(5).min(height / MI_SIZE - v) } else { 1 };
                    let y = MI_SIZE * v;
                    let mut u = 0;
                    while u < across {
                        let count = (1 + rng.below(70)).min(across - u);
                        let x = MI_SIZE * u;
                        if pass == 0 {
                            // The same edges in all rows, the usual case, or each row on its own.
                            let shared = random_codes(rng, count);
                            let mut codes = vec![[0u8; 4]; count];
                            for lane in 0..4 {
                                let row = if rng.chance(3) { random_codes(rng, count) } else { shared.clone() };
                                for (i, code) in row.into_iter().enumerate() {
                                    // Rows that are not included get anything at all: they must not be read.
                                    let fits = fitting(code, 0, x + MI_SIZE * i, y + MI_SIZE * lane, size);
                                    codes[i][lane] = if lane < units { fits } else { code };
                                }
                            }
                            for (i, column) in codes.iter().enumerate() {
                                for (lane, &code) in column.iter().enumerate().take(units) {
                                    let (x, y) = (x + MI_SIZE * i, y + MI_SIZE * lane);
                                    let far = plain_edge(plain_buf, 0, x, y, code, &strength, &depth);
                                    used[0][usize::from(code >> 6)][far] += usize::from(code & 63 != 0);
                                }
                            }
                            // SAFETY: the test runs only where the processor supports the path.
                            match way {
                                #[cfg(target_arch = "x86_64")]
                                sse::LEVEL => unsafe { sse::vertical(fast_buf, x, y, units, &codes, &strength, &depth) },
                                _ => unsafe { simd::vertical(fast_buf, x, y, units, &codes, &strength, &depth) },
                            }
                        } else {
                            let mut codes = random_codes(rng, count);
                            for (i, code) in codes.iter_mut().enumerate() {
                                *code = fitting(*code, 1, x + MI_SIZE * i, y, size);
                                let far = plain_edge(plain_buf, 1, x + MI_SIZE * i, y, *code, &strength, &depth);
                                used[1][usize::from(*code >> 6)][far] += usize::from(*code & 63 != 0);
                            }
                            // SAFETY: the test runs only where the processor supports the path.
                            match way {
                                #[cfg(target_arch = "x86_64")]
                                sse::LEVEL => unsafe { sse::horizontal(fast_buf, x, y, &codes, &strength, &depth) },
                                _ => unsafe { simd::horizontal(fast_buf, x, y, &codes, &strength, &depth) },
                            }
                        }
                        u += count;
                    }
                    v += units.max(1);
                }
                assert!(plain == fast, "pass {pass}, {width}x{height}, {bit_depth} bitar");
            }
        }

        /// Random codes, all filters and levels, planes that do not divide
        /// evenly into cells, 8, 10 and 12 bits, and pictures from flat to the
        /// worst steps.
        #[test]
        fn karnorna_mot_den_enkla_vagen() {
            for way in cpu::all().filter(|&way| way != Level::Plain) {
                mot_den_enkla(way);
            }
        }

        fn mot_den_enkla(way: Level) {
            let mut rng = Rng(9);
            let mut used = [[[0; 7]; 4]; 2];
            for round in 0..2000 {
                match round % 4 {
                    0 => against_plain::<u8>(way, &mut rng, 8, &mut used),
                    1 => against_plain::<u16>(way, &mut rng, 8, &mut used),
                    2 => against_plain::<u16>(way, &mut rng, 10, &mut used),
                    _ => against_plain::<u16>(way, &mut rng, 12, &mut used),
                }
            }
            // Every filter must have done work in both directions: the narrow one with and
            // without hev (one or two pixels change on each side) and the wide ones
            // (three and six pixels), and there must also be edges that are left alone.
            for (pass, kinds) in used.iter().enumerate() {
                let narrow = kinds[0][1].min(kinds[0][2]).min(kinds[1][2]).min(kinds[2][2]).min(kinds[3][2]);
                let wide = kinds[2][3].min(kinds[3][3]).min(kinds[3][6]);
                let untouched = kinds.iter().map(|kind| kind[0]).min();
                assert!(narrow > 1000 && wide > 300 && untouched > Some(1000), "pass {pass}: {kinds:?}");
            }
        }
    }
}
