//! Macroblocks that could not be decoded: they are fetched from another picture, where
//! the surrounding motion points.
use super::inter::{self, PATCH, Source};
use super::job::MARGIN;
use super::mb::{Canvas, MbCtx, Place, Work, seen};
use super::picture::Reference;
use super::pixel::Pixel;
use super::surface::{self, Layout, MbInfo, NO_REF, Surface, ref_key};

/// How much better a motion must match than none at all, summed over the
/// 64 samples above.
const SURE: u32 = 48;

/// Where in time a motion starts, and whether its height is counted in the rows of a field.
#[derive(Clone, Copy)]
struct From {
    poc: i32,
    field: bool,
}

impl<P: Pixel> Work<'_, P> {
    /// Fills macroblocks that could not be decoded from another picture, or
    /// with gray if there is none.
    pub fn conceal(&mut self, canvas: &mut Canvas<P>, from: usize, to: usize) {
        let frame = self.frame;
        let g = frame.geometry;
        let reference = frame.stand_in.and_then(|at| frame.references.get(usize::from(at)));
        let grey = P::put(1 << (g.depth - 1));
        for addr in from..to {
            let at = self.place(addr, false);
            self.ctx[at.index] = MbCtx::default();
            self.seen.counts[seen::CONCEALED] += 1;
            let mut info = MbInfo { flags: surface::INTRA | surface::CONCEALED, ..MbInfo::default() };
            if let Some((reference, other)) = reference.and_then(|r| Some((r, r.surface.as_deref()?))) {
                let mv = self.guess(canvas, &at, reference, other);
                self.lend(canvas, &at, reference, other, mv);
                // The next missing one may have the same motion.
                info.mv[0] = [mv.map(|v| v as i16); 16];
                info.ref_key[0] = [ref_key(reference.id, if !at.interlaced { 0 } else { 1 + u8::from(at.parity) }); 4];
            } else {
                for plane in 0..if g.chroma == 0 { 1 } else { 3 } {
                    let (w, h, start, stride) = extent(&g, &at, plane);
                    let out = &mut canvas.planes[plane];
                    for y in 0..h {
                        out.data[start + y * at.step * stride - out.start..][..w].fill(grey);
                    }
                }
            }
            canvas.info.data[at.index - canvas.info.start] = info;
        }
    }

    /// The motion in a macroblock, converted to the picture we borrow from.
    fn toward(&self, info: &MbInfo, block: usize, from: From, to: From) -> Option<[i32; 2]> {
        if info.flags & surface::INTRA != 0 && info.flags & surface::CONCEALED == 0 {
            return None;
        }
        let part = (block / 8) * 2 + (block % 4) / 2;
        let list = usize::from(info.ref_key[0][part] == NO_REF);
        let key = info.ref_key[list][part];
        let found = self.frame.references.iter().find(|r| key != NO_REF && ref_key(r.id, 0) == key & !3)?;
        let poc = match key & 3 {
            0 => found.frame_poc,
            part => found.poc[part as usize - 1],
        };
        let mine = if to.field { usize::from(self.frame.field == Some(true)) } else { 2 };
        let ahead = i64::from(to.poc) - i64::from(self.frame.poc[mine]);
        let length = i64::from(poc) - i64::from(from.poc);
        if length == 0 || ahead.abs() > 8 * length.abs() {
            return None;
        }
        let [x, y] = info.mv[list][block].map(|v| i64::from(v) * ahead);
        let y = match (from.field, to.field) {
            (true, false) => 2 * y,
            (false, true) => y / 2,
            _ => y,
        };
        Some([x, y].map(|v| ((v as f64 / length as f64).round() as i32).clamp(-2048, 2047)))
    }

    /// The motion that best fits the rows above. If those are missing too,
    /// the motion at the same place in the picture we borrow from applies.
    fn guess(&mut self, canvas: &Canvas<P>, at: &Place, reference: &Reference<P>, other: &Surface<P>) -> [i32; 2] {
        let frame = self.frame;
        let mbw = frame.mbw;
        let part = if at.interlaced { usize::from(at.parity) } else { 2 };
        let to = From { poc: if part < 2 { reference.poc[part] } else { reference.frame_poc }, field: at.interlaced };
        let live = |index: Option<usize>| index?.checked_sub(canvas.info.start).and_then(|at| canvas.info.data.get(at));
        let own = |info: &MbInfo, block| self.toward(info, block, From { poc: frame.poc[part], field: at.interlaced || info.flags & surface::FIELD != 0 }, to);
        let above = at.index.checked_sub(mbw * at.step);
        let left = live(at.index.checked_sub(1).filter(|_| at.x > 0)).and_then(|info| own(info, 7));
        let same = || {
            let row = at.index / mbw;
            let progress = other.wait_mb((row | 1) * mbw + at.x);
            let mut index = at.index;
            if progress.layout == Layout::Fields && !at.interlaced {
                index = (row & !1) * mbw + at.x;
            }
            let info = other.info().get(index)?;
            let field = progress.layout == Layout::Fields || info.flags & surface::FIELD != 0;
            let poc = if field { reference.poc[usize::from(at.parity)] } else { reference.frame_poc };
            self.toward(info, 5, From { poc, field }, to)
        };
        let same = same();
        let Some(over) = live(above) else { return same.or(left).unwrap_or_default() };
        if over.flags & surface::CONCEALED != 0 {
            // Jitter of a quarter pixel is noise, and would only blur.
            let mv = same.filter(|_| self.fit[1] <= self.fit[0]).or(left).or_else(|| own(over, 13)).unwrap_or_default();
            return if mv.iter().all(|v| v.abs() <= 1) { [0; 2] } else { mv };
        }
        let beside = |x: usize| live(above.map(|i| i + x)).filter(|_| at.x + x < mbw);
        let tried = [Some([0; 2]), own(over, 13), own(over, 14), left, same, beside(1).and_then(|info| own(info, 12))];
        let mut best = ([0; 2], u32::MAX);
        for mv in tried.into_iter().flatten() {
            // A motion must make a noticeable difference to win over standing still.
            let cost = self.seam(canvas, at, reference, other, mv) + if mv == [0; 2] { 0 } else { SURE << (frame.depth - 8) };
            if cost < best.1 {
                best = (mv, cost);
            }
        }
        if let Some(same) = same {
            let costs = [[0; 2], same].map(|mv| u64::from(self.seam(canvas, at, reference, other, mv)));
            self.fit = [self.fit[0] + costs[0], self.fit[1] + costs[1]];
        }
        best.0
    }

    /// How badly the rows above match those in the other picture.
    fn seam(&self, canvas: &Canvas<P>, at: &Place, reference: &Reference<P>, other: &Surface<P>, mv: [i32; 2]) -> u32 {
        let stride = self.frame.geometry.stride(0);
        let (x, y) = (at.x as i32 * 16 + ((mv[0] + 2) >> 2), at.y + ((mv[1] + 2) >> 2) - MARGIN as i32);
        let mut patch = [P::default(); PATCH];
        let (source, start, step) = plane(other, reference, at, 0, y + MARGIN as i32).area(x, y, 16, MARGIN, &mut patch);
        let out = &canvas.planes[0];
        let mut sum = 0;
        for row in 0..MARGIN {
            let Some(line) = at.luma.checked_sub((MARGIN - row) * at.step * stride).and_then(|line| line.checked_sub(out.start)) else { continue };
            let mine = &out.data[line..][..16];
            sum += mine.iter().zip(&source[start + row * step..]).map(|(a, b)| a.get().abs_diff(b.get())).sum::<u32>();
        }
        sum
    }

    /// Fetches the macroblock from the other picture.
    fn lend(&self, canvas: &mut Canvas<P>, at: &Place, reference: &Reference<P>, other: &Surface<P>, mv: [i32; 2]) {
        let g = &self.frame.geometry;
        let mut patch = [P::default(); PATCH];
        for index in 0..if g.chroma == 0 { 1 } else { 3 } {
            let (w, h, first, stride) = extent(g, at, index);
            let out = &mut canvas.planes[index];
            let out = &mut out.data[first - out.start..];
            let (tall, wide) = (h as i32 / 8, w as i32 / 8);
            // Where the block starts, in the samples of this plane.
            let (x, y) = (at.x as i32 * w as i32, at.y / 16 * h as i32);
            if index == 0 || g.chroma == 3 {
                let (x, y) = (x + (mv[0] >> 2) - 2, y + (mv[1] >> 2) - 2);
                let (src, start, step) = plane(other, reference, at, index, y + 21).area(x, y, 21, 21, &mut patch);
                inter::luma_one(out, stride * at.step, src, start + 2 * step + 2, step, (w, h), ((mv[0] & 3) as usize, (mv[1] & 3) as usize), self.frame.max);
            } else {
                let (dx, dy) = (mv[0] * wide, mv[1] * tall);
                let (x, y) = (x + (dx >> 3), y + (dy >> 3));
                let (src, start, step) = plane(other, reference, at, index, (y + h as i32 + 1) * 2 / tall).area(x, y, w + 1, h + 1, &mut patch);
                inter::chroma_one(out, stride * at.step, src, start, step, (w, h), ((dx & 7) as usize, (dy & 7) as usize));
            }
        }
    }
}

/// The width and height of a macroblock in a plane, where it starts and how far
/// apart the rows of the plane are.
fn extent(g: &surface::Geometry, at: &Place, plane: usize) -> (usize, usize, usize, usize) {
    if plane == 0 { (16, 16, at.luma, g.stride(0)) } else { (g.chroma_width(), g.chroma_height(), at.chroma, g.stride(1)) }
}

/// The plane in the other picture, or the same field of it, when the luma rows
/// before `end` are done.
fn plane<'a, P: Pixel>(other: &'a Surface<P>, reference: &Reference<P>, at: &Place, index: usize, end: i32) -> Source<'a, P> {
    let g = other.geometry;
    let (stride, rows) = (g.stride(index), g.rows(index));
    let fields = if at.interlaced { 2 } else { 1 };
    reference.ready(((end.max(1) as usize) * fields).min(g.rows(0)) - 1);
    let base = if at.interlaced && at.parity { stride } else { 0 };
    Source { plane: other.plane(index), base, stride: stride * fields, width: stride, height: rows / fields }
}
