//! The filters after reconstruction (7.4): the deblocking filter, CDEF, the upscaling and
//! loop restoration. They follow row by row behind the reconstruction, each as
//! far as the previous one has come, so that the picture is finished from the top down
//! and other pictures can start reading it.
use std::sync::Arc;

use super::cdef::{CdefFrame, CdefLines, cdef_row};
use super::frame::{Layout, Picture};
use super::lf::{LfFrame, loop_filter_rows};
use super::lr::{Deblocked, EDGE_ROWS, EDGES, LrFrame, LrScratch, edge_slot, restore_rows};
use super::plane::{Pixel, PlaneMut, PlaneRef};
use super::superres::{UpscaleParams, upscale_rows};

/// The planes of the picture through the filters. Everything happens in place, so it is the
/// same picture, except when it is upscaled: it is then put in another one on the way.
pub(super) struct Buffers<P: Pixel> {
    /// CurrFrame and CdefFrame.
    pub cur: Arc<Picture<P>>,
    /// UpscaledCdefFrame and LrFrame: the finished picture.
    pub done: Arc<Picture<P>>,
}

/// What the filters are to do with a picture. `None` means that the step is not run.
pub(super) struct PostFrame<'a> {
    pub layout: Layout,
    pub lf: Option<LfFrame<'a>>,
    pub cdef: Option<CdefFrame<'a>>,
    pub superres: Option<[UpscaleParams; 3]>,
    pub lr: Option<LrFrame<'a>>,
}

/// How far each step has come, and the parts of the picture that the filters overwrite
/// but need further on.
pub(super) struct PostState<P: Pixel> {
    /// Rows of superblocks that have gone through the deblocking filter.
    deblocked_sb: usize,
    /// Rows of 64 luma pixels that have gone through the other steps.
    rows64: usize,
    /// Luma rows that are completely finished.
    done: usize,
    cdef: Option<CdefLines<P>>,
    /// The rows around the boundaries between the stripes, upscaled but before CDEF.
    edges: [Vec<P>; 3],
}

/// The deblocking filter changes up to this many rows above a horizontal edge
/// (six in luma), and CDEF and loop restoration read a few rows below their
/// own. Eight rows of margin are enough for all planes.
const LAG: usize = 8;

impl<P: Pixel> PostState<P> {
    pub fn new() -> Self {
        Self { deblocked_sb: 0, rows64: 0, done: 0, cdef: None, edges: Default::default() }
    }

    /// Runs the filters as far as possible when `recon_sb` rows of superblocks are
    /// reconstructed across the full width of the picture. Returns the number of finished luma
    /// rows; when all rows are reconstructed the whole picture is finished.
    ///
    /// # Safety
    /// Nobody else may touch the rows in `bufs` that the filters read and write:
    /// in `cur` the rows in the first `recon_sb` rows of superblocks, in the
    /// other picture everything.
    pub unsafe fn advance(&mut self, f: &PostFrame<'_>, bufs: &Buffers<P>, recon_sb: usize, scratch: &mut LrScratch) -> usize {
        let layout = &f.layout;
        let sb_rows = layout.sb_rows();
        let recon_sb = recon_sb.min(sb_rows);
        let sbh = layout.sb4 * 4;
        // The number of luma rows decoded: whole 4x4 blocks.
        let height = layout.mi_rows * 4;
        let Some(lf) = &f.lf else {
            // SAFETY: the caller's promise.
            return unsafe { self.after_deblocking(f, bufs, (recon_sb * sbh).min(height), scratch) };
        };
        // The row below is predicted from the unfiltered pixels, but they are saved
        // (see `keep_last_row`). The other steps follow after each row, while
        // it is still close by.
        while self.deblocked_sb < recon_sb {
            let start = self.deblocked_sb * layout.sb4;
            let end = (start + layout.sb4).min(layout.mi_rows);
            // SAFETY: the caller's promise.
            let mut cur = unsafe { bufs.cur.views_mut() };
            for pass in 0..2 {
                for plane in 0..layout.planes() {
                    loop_filter_rows(lf, plane, &mut cur, pass, start, end);
                }
            }
            self.deblocked_sb += 1;
            let deblocked = if self.deblocked_sb == sb_rows { height } else { (self.deblocked_sb * sbh).saturating_sub(LAG) };
            // SAFETY: the caller's promise.
            unsafe { self.after_deblocking(f, bufs, deblocked, scratch) };
        }
        self.done
    }

    /// CDEF, the upscaling and loop restoration, as far as possible when
    /// `deblocked` luma rows are finished by the deblocking filter.
    ///
    /// # Safety
    /// As for `advance`.
    unsafe fn after_deblocking(&mut self, f: &PostFrame<'_>, bufs: &Buffers<P>, deblocked: usize, scratch: &mut LrScratch) -> usize {
        let layout = &f.layout;
        let height = layout.mi_rows * 4;
        if f.cdef.is_none() && f.superres.is_none() && f.lr.is_none() {
            self.done = deblocked;
            return self.done;
        }
        // SAFETY: the caller's promise holds for all views below.
        let (mut cur, src, mut done) = unsafe { (bufs.cur.views_mut(), bufs.cur.views(), bufs.done.views_mut()) };
        // CDEF reads two rows below its own, in each plane.
        while self.rows64 * 64 < height && (deblocked >= height || (self.rows64 + 1) * 64 + LAG <= deblocked) {
            let (start, end) = (self.rows64 * 64, ((self.rows64 + 1) * 64).min(height));
            if f.lr.is_some() {
                self.keep_edge(f, &src, &done);
            }
            if let Some(cdef) = &f.cdef {
                cdef_row(cdef, &src, &mut cur, self.cdef.get_or_insert_with(CdefLines::new), self.rows64);
            }
            // The upscaling goes row by row and reads only its own row.
            if let Some(params) = &f.superres {
                for plane in 0..layout.planes() {
                    // The bounds are even numbers, so the rows of the chroma planes divide evenly.
                    let sy = layout.sub_of(plane).1;
                    upscale_rows(src[plane], &mut done[plane], &params[plane], start >> sy, end >> sy);
                }
            }
            self.rows64 += 1;
            // Loop restoration goes in stripes of 64 rows that start eight
            // rows higher up.
            if let Some(lr) = &f.lr {
                let limit = if end == height { height } else { end - 8 };
                for plane in 0..layout.planes() {
                    let sy = layout.sub_of(plane).1;
                    let width = done[plane].width();
                    let edges = Deblocked::edges(PlaneRef::from_slice(&self.edges[plane], width, width, EDGES * EDGE_ROWS), sy);
                    restore_rows(lr, plane, done[plane].as_ref(), edges, &mut done[plane], self.done >> sy, limit >> sy, scratch);
                }
                self.done = limit;
            } else {
                self.done = end;
            }
        }
        self.done
    }

    /// Saves the rows around the boundary between the stripes that lies in row
    /// `rows64`, before CDEF changes them.
    fn keep_edge(&mut self, f: &PostFrame<'_>, src: &[PlaneRef<'_, P>; 3], done: &[PlaneMut<'_, P>; 3]) {
        let layout = &f.layout;
        let number = self.rows64 + 1;
        for plane in 0..layout.planes() {
            let sy = layout.sub_of(plane).1;
            let width = done[plane].width();
            self.edges[plane].resize(width * EDGES * EDGE_ROWS, P::default());
            let first = ((number * 64 - 8) >> sy) - EDGE_ROWS / 2;
            let rows = EDGE_ROWS.min(src[plane].height().saturating_sub(first));
            if rows == 0 {
                continue;
            }
            let from = src[plane].part(0, first, src[plane].width(), rows);
            let to = &mut self.edges[plane][edge_slot(number) * width..][..rows * width];
            match &f.superres {
                Some(params) => upscale_rows(from, &mut PlaneMut::from_slice(to, width, width, rows), &params[plane], 0, rows),
                None => {
                    for (i, to) in to.chunks_exact_mut(width).enumerate() {
                        to.copy_from_slice(&from.row(i)[..width]);
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::consts::*;
    use super::super::frame::{Grids, Pool, Pools};
    use super::super::lf::Cell;
    use super::super::lr::{LrPlane, LrUnit, count_units_in_frame};
    use super::super::types::{MI_SEGMENT, Mi};
    use super::*;

    struct Rng(u64);

    impl Rng {
        fn next(&mut self) -> u32 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            (self.0 >> 24) as u32
        }

        fn below(&mut self, n: u32) -> u32 {
            self.next() % n
        }
    }

    struct Scene {
        layout: Layout,
        grids: Grids,
        stages: [bool; 4],
        /// The reconstruction, before all filters.
        source: Picture<u16>,
        lr_size: [usize; 3],
    }

    fn scene(rng: &mut Rng, width: usize, height: usize, upscaled: usize, sub: (u8, u8), sb4: usize, bit_depth: u8, stages: [bool; 4]) -> Scene {
        let layout = Layout {
            frame_width: width,
            frame_height: height,
            upscaled_width: upscaled,
            mi_rows: 2 * ((height + 7) >> 3),
            mi_cols: 2 * ((width + 7) >> 3),
            sub,
            mono: false,
            bit_depth,
            sb4,
        };
        let lr_size = [64, 64 >> sub.0.min(sub.1), 64 >> sub.0.min(sub.1)];
        let lr_units = std::array::from_fn(|plane| {
            let (sx, sy) = layout.sub_of(plane);
            (count_units_in_frame(lr_size[plane], (height + sy) >> sy), count_units_in_frame(lr_size[plane], (upscaled + sx) >> sx))
        });
        let grids = Grids::new(&Pools::new(Default::default()), &layout, lr_units);
        // SAFETY: only this thread touches the grids.
        unsafe {
            let mut mi = grids.mi_mut();
            mi.area(0..layout.mi_rows, 0..layout.mi_cols);
            for row in 0..layout.mi_rows {
                for col in 0..layout.mi_cols {
                    let inter = rng.below(2) == 0;
                    let value = Mi {
                        mi_size: rng.below(BLOCK_SIZES as u32) as u8,
                        y_mode: if inter { NEARESTMV + rng.below(4) as u8 } else { rng.below(13) as u8 },
                        ref_frame: [if inter { 1 + rng.below(7) as i8 } else { 0 }, -1],
                        flags: (rng.below(4) == 0) as u8 | (inter as u8) << 1 | (rng.below(8) as u8) << MI_SEGMENT,
                        ..Mi::default()
                    };
                    mi.put(row, col, 1, 1, value);
                }
            }
            for plane in 0..3 {
                let mut tx = grids.lf_cells[plane].view_mut();
                for row in 0..tx.rows() {
                    for col in 0..tx.cols() {
                        *tx.at_mut(row, col) = Cell::any(rng.below(u32::MAX));
                    }
                }
                let mut units = grids.lr_units[plane].view_mut();
                for row in 0..units.rows() {
                    for col in 0..units.cols() {
                        *units.at_mut(row, col) = LrUnit {
                            kind: rng.below(3) as u8,
                            wiener: [[rng.below(16) as i8 - 5, rng.below(32) as i8 - 23, rng.below(64) as i8 - 17]; 2],
                            sgr_set: rng.below(16) as u8,
                            sgr_xqd: [rng.below(128) as i8 - 96, rng.below(128) as i8 - 32],
                        };
                    }
                }
            }
            let mut idx = grids.cdef_idx.view_mut();
            for row in 0..idx.rows() {
                for col in 0..idx.cols() {
                    *idx.at_mut(row, col) = rng.below(9) as i8 - 1;
                }
            }
        }
        let pool = Pool::new(Default::default());
        let (w, h) = layout.work_size();
        let source = Picture::<u16>::new(&pool, w, h, sub, false);
        // SAFETY: as above.
        for mut plane in unsafe { source.views_mut() } {
            for y in 0..plane.height() {
                let mut value = rng.below(1 << bit_depth) as i32;
                for x in 0..plane.width() {
                    // Mostly calm areas with a few jumps, so that all filters have something to do.
                    value = if rng.below(12) == 0 { rng.below(1 << bit_depth) as i32 } else { value + rng.below(7) as i32 - 3 };
                    value = value.clamp(0, (1 << bit_depth) - 1);
                    plane.set(x, y, value as u16);
                }
            }
        }
        Scene { layout, grids, stages, source, lr_size }
    }

    /// Runs the filters with the rows of superblocks reconstructed in the steps that
    /// `steps` says. Rows that are not reconstructed yet contain garbage.
    /// Returns the visible part of the finished picture.
    fn run(scene: &Scene, steps: &[usize]) -> Vec<Vec<u16>> {
        let layout = scene.layout;
        let [lf_on, cdef_on, superres_on, lr_on] = scene.stages;
        let pool = Pool::new(Default::default());
        let picture = |(w, h): (usize, usize)| Arc::new(Picture::<u16>::new(&pool, w, h, layout.sub, false));
        let cur = picture(layout.work_size());
        let done = if superres_on { picture(layout.final_size()) } else { cur.clone() };
        let bufs = Buffers { cur, done };
        // SAFETY: only this thread touches the pictures and the grids.
        unsafe {
            for mut plane in bufs.cur.views_mut() {
                for y in 0..plane.height() {
                    plane.row_mut(0, y, plane.width()).fill(0x155);
                }
            }
            let mi = scene.grids.mi();
            let frame = PostFrame {
                layout,
                lf: lf_on.then(|| LfFrame {
                    cells: [scene.grids.lf_cells[0].view(), scene.grids.lf_cells[1].view(), scene.grids.lf_cells[2].view()],
                    mi_rows: layout.mi_rows,
                    mi_cols: layout.mi_cols,
                    frame_width: layout.frame_width,
                    frame_height: layout.frame_height,
                    subsampling_x: layout.sub.0,
                    subsampling_y: layout.sub.1,
                    num_planes: 3,
                    bit_depth: layout.bit_depth,
                    loop_filter_level: [30, 22, 17, 25],
                    loop_filter_sharpness: 2,
                }),
                cdef: cdef_on.then(|| CdefFrame {
                    mi,
                    cdef_idx: scene.grids.cdef_idx.view(),
                    mi_rows: layout.mi_rows,
                    mi_cols: layout.mi_cols,
                    subsampling_x: layout.sub.0,
                    subsampling_y: layout.sub.1,
                    num_planes: 3,
                    bit_depth: layout.bit_depth,
                    cdef_damping: 5,
                    cdef_y_pri_strength: [3, 9, 0, 15, 4, 1, 7, 12],
                    cdef_y_sec_strength: [1, 0, 4, 2, 1, 4, 0, 2],
                    cdef_uv_pri_strength: [2, 0, 8, 1, 15, 3, 6, 0],
                    cdef_uv_sec_strength: [0, 2, 1, 4, 0, 1, 2, 4],
                }),
                superres: superres_on.then(|| {
                    std::array::from_fn(|plane| UpscaleParams {
                        sub_x: if plane == 0 { 0 } else { layout.sub.0 },
                        frame_width: layout.frame_width,
                        upscaled_width: layout.upscaled_width,
                        superres_denom: ((layout.upscaled_width * 8 + layout.frame_width / 2) / layout.frame_width).clamp(9, 16) as u8,
                        mi_cols: layout.mi_cols,
                        bit_depth: layout.bit_depth,
                    })
                }),
                lr: lr_on.then(|| LrFrame {
                    frame_height: layout.frame_height,
                    upscaled_width: layout.upscaled_width,
                    subsampling_x: layout.sub.0,
                    subsampling_y: layout.sub.1,
                    bit_depth: layout.bit_depth,
                    planes: std::array::from_fn(|plane| LrPlane {
                        frame_restoration_type: RESTORE_SWITCHABLE,
                        loop_restoration_size: scene.lr_size[plane],
                        units: scene.grids.lr_units[plane].view(),
                    }),
                }),
            };
            let mut state = PostState::new();
            let mut scratch = LrScratch::new();
            let mut have = 0;
            let mut promised: Vec<(usize, usize, Vec<u16>)> = Vec::new();
            for &recon_sb in steps {
                // "Reconstruct" the rows up to recon_sb.
                let src = scene.source.views();
                let mut dst = bufs.cur.views_mut();
                for plane in 0..3 {
                    let sy = layout.sub_of(plane).1;
                    let (from, to) = ((have * layout.sb4 * 4) >> sy, ((recon_sb * layout.sb4 * 4) >> sy).min(src[plane].height()));
                    for y in from..to {
                        dst[plane].row_mut(0, y, src[plane].width()).copy_from_slice(src[plane].row(y));
                    }
                }
                have = recon_sb;
                let rows = state.advance(&frame, &bufs, recon_sb, &mut scratch);
                // What is said to be finished must not change afterwards.
                let out = bufs.done.views();
                for plane in 0..3 {
                    let (sx, sy) = layout.sub_of(plane);
                    let width = (layout.upscaled_width + sx) >> sx;
                    let limit = (rows >> sy).min((layout.frame_height + sy) >> sy);
                    let start = promised.iter().filter(|p| p.0 == plane).map(|p| p.1 + 1).max().unwrap_or(0);
                    for y in start..limit {
                        promised.push((plane, y, out[plane].row(y)[..width].to_vec()));
                    }
                }
            }
            let out = bufs.done.views();
            for (plane, y, row) in &promised {
                assert_eq!(&out[*plane].row(*y)[..row.len()], &row[..], "plan {plane} rad {y} ändrades efter att den lämnats ut");
            }
            (0..3)
                .map(|plane| {
                    let (sx, sy) = layout.sub_of(plane);
                    let (width, height) = ((layout.upscaled_width + sx) >> sx, (layout.frame_height + sy) >> sy);
                    (0..height).flat_map(|y| out[plane].row(y)[..width].to_vec()).collect()
                })
                .collect()
        }
    }

    #[test]
    fn rad_för_rad_ger_samma_bild_som_allt_på_en_gång() {
        let mut rng = Rng(0x1234_5678_9abc_def1);
        let cases: [(usize, usize, usize, (u8, u8), usize, u8); 5] = [
            (200, 150, 200, (1, 1), 16, 8),
            (328, 264, 328, (1, 1), 32, 10),
            (136, 200, 136, (0, 0), 16, 12),
            (150, 190, 280, (1, 1), 16, 8),
            (90, 330, 170, (1, 0), 32, 10),
        ];
        for (width, height, upscaled, sub, sb4, bit_depth) in cases {
            for stages in [[true, true, true, true], [true, false, false, false], [false, true, false, true], [true, true, false, false], [false, false, true, true], [true, false, false, true]] {
                let superres = upscaled != width;
                let stages = [stages[0], stages[1], superres, stages[3]];
                let scene = scene(&mut rng, width, height, upscaled, sub, sb4, bit_depth, stages);
                let total = scene.layout.sb_rows();
                let whole = run(&scene, &[total]);
                let each: Vec<usize> = (1..=total).collect();
                assert!(run(&scene, &each) == whole, "{width}x{height} {stages:?}: en rad i taget skiljer sig");
                let pairs: Vec<usize> = (1..=total).filter(|n| n % 2 == 0 || *n == total).collect();
                assert!(run(&scene, &pairs) == whole, "{width}x{height} {stages:?}: två rader i taget skiljer sig");
            }
        }
    }
}
