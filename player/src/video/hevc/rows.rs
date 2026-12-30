//! The picture row by row: when a CTU row is decoded it is filtered and handed out to those
//! that build on the picture.
use super::cabac::Cabac;
use super::ctu::{CU_INTRA, Dec, Info, MvField, Reference};
use super::frame::{ColMv, FrameBuf, Pixel};
use super::picture::Picture;
use super::step::{self, Step};

impl<P: Pixel> Dec<'_, P> {
    /// The CTU is decoded.
    pub(super) fn ctb_done(&mut self) {
        let _step = step::enter(Step::Rows);
        let size = 1usize << self.log2_ctb;
        let (x0, y0) = (self.ctb_x << self.log2_ctb, self.ctb_y << self.log2_ctb);
        // The bottom row is saved unfiltered for the intra prediction in the row below.
        if self.ctb_y + 1 < self.info.hctb {
            for c in 0..if self.chroma != 0 { 3 } else { 1 } {
                let (sx, sy) = if c == 0 { (0, 0) } else { (self.sx, self.sy) };
                let plane = &self.planes[c];
                let x = x0 >> sx;
                let w = (size >> sx).min(plane.width - x);
                let row = plane.row(((y0 + size) >> sy) - 1);
                for (to, from) in self.info.top[c][self.ctb_y & 1][x..x + w].iter_mut().zip(&row[x..x + w]) {
                    *to = from.to_i32() as u16;
                }
            }
        }
        self.store_motion(x0, y0);
        self.info.row_count[self.ctb_y] += 1;
        self.filter_rows(false);
    }

    /// Saves the motion in the CTU for later pictures, one 16x16 square at a time (8.5.3.2.8 reads
    /// only the top left corner of the square).
    fn store_motion(&mut self, x0: usize, y0: usize) {
        let size = 1usize << self.log2_ctb;
        for y in (y0..(y0 + size).min(self.height)).step_by(16) {
            for x in (x0..(x0 + size).min(self.width)).step_by(16) {
                let mut col = ColMv::default();
                if self.cu_at(x, y) & CU_INTRA == 0 {
                    let mvf = self.info.mvf[self.info.motion_row(y >> 2) + (x >> 2)];
                    col.mv = mvf.mv;
                    for list in 0..2 {
                        if mvf.ref_idx[list] < 0 {
                            continue;
                        }
                        let Some(reference) = self.pic.refs.get(usize::from(mvf.pic[list])) else { continue };
                        col.poc[list] = reference.poc;
                        col.flags |= 1 << list | u8::from(reference.long_term) << (2 + list);
                    }
                }
                self.frame.set_col((y >> 4) * self.frame.col_width + (x >> 4), col);
            }
        }
    }

    /// Filters the CTU rows that are finished, from the top. With `all`, all rows count as
    /// finished.
    fn filter_rows(&mut self, all: bool) {
        let (wctb, hctb) = (self.info.wctb, self.info.hctb);
        let sao = self.sps.sample_adaptive_offset_enabled && !self.coarse;
        while self.info.rows_filtered < hctb && (all || self.info.row_count[self.info.rows_filtered] as usize >= wctb) {
            let row = self.info.rows_filtered;
            if !self.coarse {
                self.deblock_row(row);
            }
            if sao && row > 0 {
                self.sao_row(row - 1);
            }
            if sao && row + 1 == hctb {
                self.sao_row(row);
            }
            self.info.rows_filtered += 1;
            // The row above does not change any more.
            self.frame.publish(row << self.log2_ctb);
        }
    }

    /// Fills in CTUs that never came, from the nearest picture or with gray.
    fn conceal(&mut self) {
        self.info.widen();
        let size = 1usize << self.log2_ctb;
        let nearest = self.pic.refs.iter().zip(&self.refs).filter(|(r, _)| r.id.is_some()).min_by_key(|(r, _)| r.poc.abs_diff(self.pic.poc));
        let source = nearest.map(|(_, reference)| (reference.frame, reference.planes));
        for rs in 0..self.info.ctb_slice.len() {
            if self.info.ctb_slice[rs] != u32::MAX {
                continue;
            }
            self.damaged = true;
            let (x0, y0) = ((rs % self.info.wctb) << self.log2_ctb, (rs / self.info.wctb) << self.log2_ctb);
            // No motion to inherit from here, and none left from another picture for the deblocking
            // of the neighbors.
            for y in (y0..(y0 + size).min(self.height)).step_by(4) {
                let at = self.info.motion_row(y >> 2);
                self.info.mvf[at + (x0 >> 2)..at + (x0 + size).min(self.width).div_ceil(4)].fill(MvField::default());
            }
            for y in (y0..(y0 + size).min(self.height)).step_by(16) {
                for x in (x0..(x0 + size).min(self.width)).step_by(16) {
                    self.frame.set_col((y >> 4) * self.frame.col_width + (x >> 4), ColMv::default());
                }
            }
            for c in 0..if self.chroma != 0 { 3 } else { 1 } {
                let (sx, sy) = if c == 0 { (0, 0) } else { (self.sx, self.sy) };
                let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
                let plane = &mut self.planes[c];
                let (x, y) = (x0 >> sx, y0 >> sy);
                let (w, h) = ((size >> sx).min(plane.width - x), (size >> sy).min(plane.height - y));
                let stride = plane.stride;
                let rows = plane.rows_mut(y, h);
                for (j, row) in rows.chunks_mut(stride).enumerate() {
                    match &source {
                        Some((frame, planes)) => {
                            frame.wait(((y + j + 1) << sy).min(self.height));
                            row[x..x + w].copy_from_slice(&planes[c].row(y + j)[x..x + w]);
                        }
                        None => row[x..x + w].fill(P::from_i32(1 << (depth - 1))),
                    }
                }
            }
        }
    }

    /// The picture is over: what is missing is filled in, and the rest is filtered. All rows are
    /// handed out, but the picture is not finished until the caller says so.
    pub(super) fn finish(&mut self) {
        if self.info.rows_filtered < self.info.hctb {
            self.conceal();
            self.filter_rows(true);
        }
        if self.damaged {
            self.frame.set_damaged();
        }
        self.frame.publish(self.height);
    }
}

/// Decodes a picture into `frame`. `refs` are the pictures in `Picture::refs`, in the same
/// order. With `coarse` it goes through neither the deblocking filter nor SAO.
pub(super) fn decode<P: Pixel>(pic: &Picture, coarse: bool, frame: &FrameBuf, refs: &[&FrameBuf], info: &mut Info, cabac: &mut Cabac) {
    let _step = step::enter(Step::Syntax);
    {
        let _step = step::enter(Step::Reset);
        info.reset(&pic.sps);
        info.build_scaling(&pic.sps, &pic.pps);
    }
    let refs = refs.iter().map(|&frame| Reference { frame, planes: [0, 1, 2].map(|i| frame.plane::<P>(i)) }).collect();
    let mut dec = Dec::<P>::new(pic, frame, refs, info, cabac);
    dec.coarse = coarse;
    for segment in 0..pic.slices.len() {
        if dec.slice_segment(segment).is_err() {
            dec.damaged = true;
        }
    }
    dec.finish();
}
