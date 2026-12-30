//! From what is stated about a macroblock to pixels: the prediction
//! within the picture or from other pictures, and the residual on top of it.
use super::inter::{self, ChromaNear, EDGE, LumaNear, PATCH, Source};
use super::intra;
use super::mb::{Canvas, I16, INTRA, RASTER, T8, Work, cell, seen};
use super::motion::PIECES;
use super::picture::{Entry, Frame, LIST, Reference, SliceCtx};
use super::pixel::{Coef, Pixel};
use super::surface::Surface;
use super::transform::{self, Kind, Rest, Run};
use crate::video::lanes::{self, Lanes, Path, Simple, Way, Wide};

/// Where a prediction is fetched.
enum Target<'b, P: Pixel> {
    /// Another surface, and 0 for the whole picture, 1 or 2 for a field.
    Other(&'b Surface<P>, u8),
    /// Our own first field, and whether it is the bottom one.
    Own(bool),
    Missing,
}

/// A picture or field from one of the slice's lists, computed once for all
/// macroblocks: where the most common case is fetched, see `Work::close`.
#[derive(Clone, Copy)]
pub struct Origin<'a, P: Pixel> {
    /// Nothing when the picture is missing, is our own or has explicit weights.
    reference: Option<&'a Reference<P>>,
    /// The first sample of each plane.
    start: [*const P; 3],
    stride: usize,
    /// Luma rows.
    height: i32,
    /// A field is every other row: 1, and whether it is the bottom one.
    fields: u32,
    lower: usize,
    /// Fields of different parity are offset in chroma (table 8-10).
    shift: i32,
}

impl<P: Pixel> Origin<'_, P> {
    const NONE: Self = Self { reference: None, start: [std::ptr::null(); 3], stride: 0, height: 0, fields: 0, lower: 0, shift: 0 };

    /// The position in `Work::origins`. `way` is 0, or for a field macroblock in a
    /// frame 1 in the top field and 2 in the bottom.
    #[inline(always)]
    fn place(way: usize, list: usize, index: usize) -> usize {
        (2 * way + list) * LIST + index
    }
}

/// This many macroblocks are covered by one cache line in luma: four, or two when
/// the samples take two bytes. In chroma it is twice as many.
pub const fn per_line<P>() -> usize {
    4 / size_of::<P>()
}

/// Fetches what the macroblocks further along the row will probably read: the motion
/// is often the same. Each one takes its share of the `rows` rows, so that
/// all are fetched when `share` macroblocks have passed.
#[inline(always)]
fn ahead<P>(src: *const P, stride: usize, rows: usize, x: usize, share: usize) {
    for row in 0..rows / share {
        lanes::fetch(src.wrapping_add(64 + (x % share * (rows / share) + row) * stride));
    }
}

/// The picture that a position in a list points to.
fn target<P: Pixel>(frame: &Frame<P>, entry: Entry) -> Target<'_, P> {
    match frame.references.get(usize::from(entry.frame)) {
        Some(reference) if reference.own && entry.part != 0 => Target::Own(entry.part == 2),
        Some(reference) => match &reference.surface {
            Some(surface) => Target::Other(surface, entry.part),
            None => Target::Missing,
        },
        None => Target::Missing,
    }
}

/// Copies an area from our own first field, where one part is frozen
/// and one part is in our hands.
#[allow(clippy::too_many_arguments)]
fn copy_own<P: Pixel>(own: &Surface<P>, canvas: &Canvas<P>, plane: usize, bottom: bool, x: i32, y: i32, w: usize, h: usize, patch: &mut [P; PATCH]) {
    let g = own.geometry;
    let stride = g.stride(plane);
    let (last_x, last_y) = (stride as i32 - 1, (g.rows(plane) / 2) as i32 - 1);
    let frozen = own.plane(plane);
    let live = &canvas.planes[plane];
    for (row, out) in patch.chunks_exact_mut(w).take(h).enumerate() {
        let line = (2 * (y + row as i32).clamp(0, last_y) as usize + usize::from(bottom)) * stride;
        let source = if line >= live.start { &live.data[line - live.start..][..stride] } else { &frozen[line..][..stride] };
        for (col, sample) in out.iter_mut().enumerate() {
            *sample = source[(x + col as i32).clamp(0, last_x) as usize];
        }
    }
}

impl<P: Pixel> Work<'_, P> {
    /// Where a plane of luma size starts in the macroblock, and its row.
    #[inline(always)]
    fn whole(&self, canvas: &Canvas<P>, plane: usize) -> (usize, usize) {
        let at = &self.cur.at;
        let start = if plane == 0 { at.luma } else { at.chroma };
        (start - canvas.planes[plane].start, self.frame.geometry.stride(plane) * at.step)
    }

    /// Adds the coefficients of a 4x4 block to luma, or to Cb
    /// or Cr in 4:4:4. `run` only applies without transform.
    #[inline(always)]
    fn add_luma4(&mut self, canvas: &mut Canvas<P>, plane: usize, block: usize, run: Run) {
        if self.cur.coded[plane] >> block & 1 == 0 {
            return;
        }
        let (base, stride) = self.whole(canvas, plane);
        let raster = usize::from(RASTER[block]);
        let dst = &mut canvas.planes[plane].data[base + (raster / 4) * 4 * stride + (raster % 4) * 4..];
        let coef = &mut self.coef[plane * 256 + block * 16..][..16];
        if self.cur.plain {
            transform::add_turned(dst, stride, coef, 4, run, self.frame.max);
        } else {
            let full = self.cur.full[plane] >> block & 1 != 0;
            Path::chosen().run(transform::One { dst, stride, coef, full, max: self.frame.max });
        }
    }

    #[inline(always)]
    fn add_luma8(&mut self, canvas: &mut Canvas<P>, plane: usize, block: usize, run: Run) {
        if self.cur.coded[plane] >> (block * 4) & 1 == 0 {
            return;
        }
        let (base, stride) = self.whole(canvas, plane);
        if self.cur.plain {
            let dst = &mut canvas.planes[plane].data[base + (block / 2) * 8 * stride + (block % 2) * 8..];
            transform::add_turned(dst, stride, &mut self.coef[plane * 256 + block * 64..][..64], 8, run, self.frame.max);
        } else {
            let full = u32::from(self.cur.full[plane] >> (block * 4) & 1) << block;
            let dst = &mut canvas.planes[plane].data[base..];
            let coef = &mut self.coef[plane * 256..][..256];
            Path::chosen().run(Rest { dst, stride, coef, coded: 1 << block, full, kind: Kind::Large, max: self.frame.max });
        }
    }

    /// The residual for the whole macroblock in a plane of luma size.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn add_luma<Y: Way>(&mut self, canvas: &mut Canvas<P>, plane: usize) {
        let (coded, full) = (u32::from(self.cur.coded[plane]), u32::from(self.cur.full[plane]));
        if coded == 0 {
            return;
        }
        let large = self.cur.flags & T8 != 0;
        if self.cur.plain {
            for block in 0..if large { 4 } else { 16 } {
                if large {
                    self.add_luma8(canvas, plane, block, Run::None);
                } else {
                    self.add_luma4(canvas, plane, block, Run::None);
                }
            }
            return;
        }
        let (base, stride) = self.whole(canvas, plane);
        let dst = &mut canvas.planes[plane].data[base..];
        let coef = &mut self.coef[plane * 256..][..256];
        // Large blocks have only the first bit of four set.
        let each = |bits: u32| if large { bits & 1 | bits >> 3 & 2 | bits >> 6 & 4 | bits >> 9 & 8 } else { bits };
        let kind = if large { Kind::Large } else { Kind::Small };
        // SAFETY: guaranteed by the caller.
        unsafe { Y::go(Rest { dst, stride, coef, coded: each(coded), full: each(full), kind, max: self.frame.max }) }
    }

    /// Without transform, when the differences are summed through the whole macroblock
    /// (8.5.15): `w` by `h` samples from 4x4 blocks starting at `first` in `coef`.
    #[allow(clippy::too_many_arguments)]
    fn add_summed(&mut self, canvas: &mut Canvas<P>, plane: usize, first: usize, w: usize, h: usize, run: Run) {
        let (base, stride) = self.whole(canvas, plane);
        let mut rest = [0; 256];
        for block in 0..w * h / 16 {
            let place = if w == 16 { usize::from(RASTER[block]) } else { block };
            let (bx, by) = (place % (w / 4), place / (w / 4));
            for (at, value) in self.coef[first + block * 16..][..16].iter_mut().enumerate() {
                rest[(4 * by + at % 4) * w + 4 * bx + at / 4] = std::mem::take(value).get();
            }
        }
        transform::add_plain(&mut canvas.planes[plane].data[base..], stride, &mut rest[..w * h], w, run, self.frame.max);
    }

    /// The residual for chroma.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn add_chroma<Y: Way>(&mut self, canvas: &mut Canvas<P>) {
        if self.cur.plain {
            let run = match (self.cur.flags & INTRA != 0, self.cur.chroma_mode) {
                (true, 1) => Run::Right,
                (true, 2) => Run::Down,
                _ => Run::None,
            };
            let h = self.frame.geometry.chroma_height();
            for plane in 0..2 {
                if self.cur.chroma_coded[plane] != 0 {
                    self.add_summed(canvas, 1 + plane, 256 + plane * 128, 8, h, run);
                }
            }
            return;
        }
        let at = &self.cur.at;
        let stride = self.frame.geometry.stride(1) * at.step;
        for plane in 0..2 {
            let coded = self.cur.chroma_coded[plane];
            if coded == 0 {
                continue;
            }
            let out = &mut canvas.planes[1 + plane];
            let base = at.chroma - out.start;
            let coef = &mut self.coef[256 + plane * 128..][..128];
            let full = self.cur.chroma_full[plane].into();
            let rest = Rest { dst: &mut out.data[base..], stride, coef, coded: coded.into(), full, kind: Kind::Colour, max: self.frame.max };
            // SAFETY: guaranteed by the caller.
            unsafe { Y::go(rest) }
        }
    }

    /// A macroblock predicted within the picture (8.3).
    pub(super) fn reconstruct_intra(&mut self, canvas: &mut Canvas<P>) {
        let frame = self.frame;
        let g = frame.geometry;
        let at = self.cur.at;
        let e = self.cur.edge;
        // In 4:4:4 Cb and Cr are predicted like luma, with the same modes (8.3.4.5).
        for plane in 0..if g.chroma == 3 { 3 } else { 1 } {
            let (base, stride) = self.whole(canvas, plane);
            // Mode 0 is vertical and 1 horizontal, in all three sizes.
            let run = |mode: u8| match mode {
                0 => Run::Down,
                1 => Run::Right,
                _ => Run::None,
            };
            if self.cur.flags & I16 != 0 {
                let left = e.left.iter().all(|&l| l);
                let mode = self.cur.i16_mode;
                intra::luma16(canvas.planes[plane].data, base, stride, mode, left, e.top, g.depth);
                if self.cur.plain && run(mode) != Run::None {
                    self.add_summed(canvas, plane, plane * 256, 16, 16, run(mode));
                } else {
                    Path::chosen().run(AddLuma { work: self, canvas, plane });
                }
            } else if self.cur.flags & T8 != 0 {
                for block in 0..4 {
                    let (bx, by) = (block % 2, block / 2);
                    let mode = self.cur.intra[by * 8 + bx * 2];
                    intra::luma8(canvas.planes[plane].data, base + by * 8 * stride + bx * 8, stride, mode, self.avail8(bx, by), g.depth);
                    self.add_luma8(canvas, plane, block, run(mode));
                }
            } else {
                for block in 0..16 {
                    let raster = usize::from(RASTER[block]);
                    let (bx, by) = (raster % 4, raster / 4);
                    let mode = self.cur.intra[raster];
                    intra::luma4(canvas.planes[plane].data, base + by * 4 * stride + bx * 4, stride, mode, self.avail4(bx, by), g.depth);
                    self.add_luma4(canvas, plane, block, run(mode));
                }
            }
        }
        if g.sparse() {
            let stride = g.stride(1) * at.step;
            let left = [e.left[0] && e.left[1], e.left[2] && e.left[3]];
            for plane in 1..3 {
                let out = &mut canvas.planes[plane];
                intra::chroma(out.data, at.chroma - out.start, stride, g.chroma_height(), self.cur.chroma_mode, left, e.top, g.depth);
            }
            Path::chosen().run(AddChroma { work: self, canvas });
        }
    }

    /// A macroblock predicted from other pictures (8.4.2).
    pub(super) fn reconstruct_inter(&mut self, s: &SliceCtx, canvas: &mut Canvas<P>) {
        if self.cur.shape == 0 {
            return Path::chosen().run(Inter { work: self, s, canvas, parts: &[] });
        }
        // The parts: where they start and how large they are, in 4x4 blocks.
        let mut parts = [(0u8, 0u8, 4u8, 4u8); 16];
        let mut count;
        match self.cur.shape {
            1 => (parts[0].3, parts[1], count) = (2, (0, 2, 4, 2), 2),
            2 => (parts[0].2, parts[1], count) = (2, (2, 0, 2, 4), 2),
            _ => {
                count = 0;
                for block in 0..4u8 {
                    let (bx, by) = (2 * (block % 2), 2 * (block / 2));
                    for &(ox, oy, w, h) in PIECES[usize::from(self.cur.sub[usize::from(block)])] {
                        parts[count] = (bx + ox as u8, by + oy as u8, w as u8, h as u8);
                        count += 1;
                    }
                }
            }
        }
        Path::chosen().run(Inter { work: self, s, canvas, parts: &parts[..count] });
    }

    /// With `parts` empty the whole macroblock is a single part.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn rebuild<Y: Way>(&mut self, s: &SliceCtx, canvas: &mut Canvas<P>, parts: &[(u8, u8, u8, u8)]) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            if parts.is_empty() {
                let part = (0, 0, 4, 4);
                if !self.straight::<Y, false>(s, canvas, part) {
                    Y::call(Crooked { work: self, s, canvas, part });
                }
            } else {
                Y::call(Parts { work: self, s, canvas, parts });
            }
            for plane in 0..if self.frame.geometry.chroma == 3 { 3 } else { 1 } {
                if self.cur.coded[plane] != 0 {
                    Y::call(AddLuma { work: self, canvas, plane });
                }
            }
            if self.cur.chroma_coded != [0; 2] {
                Y::call(AddChroma { work: self, canvas });
            }
        }
    }

    /// Computes where the slice's references are.
    pub(super) fn find_origins(&mut self, s: &SliceCtx) {
        let frame = self.frame;
        self.origins.clear();
        if frame.geometry.chroma != 1 {
            return;
        }
        let ways = if frame.mbaff { 3 } else { 1 };
        self.origins.resize(2 * ways * LIST, Origin::NONE);
        for way in 0..ways {
            for list in 0..2 {
                let double = usize::from(way > 0);
                for index in 0..(s.lists[list].len() << double).min(LIST) {
                    let entry = s.target(list, index, way > 0, way == 2);
                    let Some(reference) = frame.references.get(usize::from(entry.frame)) else { continue };
                    let Some(surface) = reference.surface.as_ref().filter(|s| s.geometry == frame.geometry) else { continue };
                    if entry.missing || reference.own {
                        continue;
                    }
                    let (fields, lower) = (u32::from(entry.part != 0), usize::from(entry.part == 2));
                    // The field we belong to ourselves, if any.
                    let parity = if way > 0 { Some(way == 2) } else { frame.field };
                    let shift = if fields != 0 { parity.map_or(0, |parity| 2 * (i32::from(parity) - lower as i32)) } else { 0 };
                    let start = std::array::from_fn(|plane| surface.start(plane).wrapping_add(lower * frame.geometry.stride(plane)));
                    let height = (frame.geometry.rows(0) >> fields) as i32;
                    self.origins[Origin::<P>::place(way, list, index)] =
                        Origin { reference: Some(reference), start, stride: frame.geometry.stride(0) << fields, height, fields, lower, shift };
                }
            }
        }
    }

    /// Where a part is fetched in a list, when everything the filters read around it lies
    /// inside another picture. Waits until it is finished. Otherwise the answer is
    /// nothing, and `near` gets to try.
    #[inline(always)]
    fn close(&self, list: usize, index: usize, (bx, by): (usize, usize), (w, h): (usize, usize)) -> Option<Near<P>> {
        let at = &self.cur.at;
        let way = if at.field { 1 + usize::from(at.bottom) } else { 0 };
        let origin = self.origins.get(Origin::<P>::place(way, list, index)).filter(|_| index < LIST)?;
        let reference = origin.reference?;
        let v = self.motion.mv[list][cell(bx, by)].map(i32::from);
        let vy = v[1] + origin.shift;
        let (x, y) = ((16 * at.x + 4 * bx) as i32 + (v[0] >> 2), at.y + 4 * by as i32 + (v[1] >> 2));
        let (cx, cy) = ((8 * at.x + 2 * bx) as i32 + (v[0] >> 3), at.y / 2 + 2 * by as i32 + (vy >> 3));
        let (frac, small) = (((v[0] & 3) as usize, (v[1] & 3) as usize), ((v[0] & 7) as usize, (vy & 7) as usize));
        // Luma reads two samples before and three after in the directions that have a
        // fraction, and chroma one row after. Whole registers are read: eight samples in
        // luma and sixteen in chroma, and they must not reach into the next row.
        let (across, down, below) = (i32::from(frac.0 != 0), i32::from(frac.1 != 0), i32::from(small.1 != 0));
        let (width, w, h) = (16 * self.frame.mbw as i32, w as i32, h as i32);
        let sides = (x - 2 * across) | (width - x - w.max(8) - 3 * across) | (width / 2 - cx - 16);
        let rows = (y - 2 * down) | (origin.height - y - h - 3 * down) | cy | (origin.height / 2 - cy - h / 2 - below);
        if sides | rows < 0 {
            return None;
        }
        // With two more rows the last chroma row is finished too: it lies at most
        // half a row below that of luma.
        let last = (y + h + 2).min(origin.height - 1) as usize;
        reference.ready((last << origin.fields) + origin.lower);
        let (stride, cstride) = (origin.stride, origin.stride / 2);
        // SAFETY: the bounds are checked above, and the surface is the same size as ours.
        let (from, both) = unsafe {
            let within = cy as usize * cstride + cx as usize;
            (origin.start[0].add(y as usize * stride + x as usize), [origin.start[1].add(within), origin.start[2].add(within)])
        };
        if bx + by == 0 {
            // What the macroblocks further along the row will probably read.
            ahead(from, stride, 16, at.x, per_line::<P>());
            ahead(both[0], cstride, 8, at.x, 4);
            ahead(both[1], cstride, 8, at.x, 4);
        }
        Some(Near { luma: from, chroma: both, stride, cstride, frac, small })
    }

    /// Like `close`, also when a part lies outside the picture: it is then placed in
    /// `edges`. The answer is nothing when the picture is missing. From our own first field
    /// what is possible is fetched: `live` is where what we write to starts in each plane,
    /// and how long it is.
    #[inline(always)]
    fn near(&mut self, s: &SliceCtx, live: &[(usize, *const P, usize); 3], list: usize, index: usize, (bx, by): (usize, usize), (w, h): (usize, usize)) -> Option<Near<P>> {
        let frame = self.frame;
        let at = &self.cur.at;
        if (if at.field { index >> 1 } else { index }) >= s.lists[list].len() {
            return None;
        }
        let entry = s.target(list, index, at.field, at.bottom);
        let reference = frame.references.get(usize::from(entry.frame))?;
        if entry.missing || (reference.own && entry.part == 0) {
            return None;
        }
        let surface = if reference.own { self.own } else { reference.surface.as_ref()? };
        let v = self.motion.mv[list][cell(bx, by)].map(i32::from);
        let (width, cwidth) = (16 * frame.mbw, 8 * frame.mbw);
        // A field is every other row.
        let (fields, lower) = (usize::from(entry.part != 0), usize::from(entry.part == 2));
        let height = (16 * frame.geometry.mbh) >> fields;
        let (x, y) = ((16 * at.x + 4 * bx) as i32 + (v[0] >> 2), at.y + 4 * by as i32 + (v[1] >> 2));
        // Fields of different parity are offset in chroma (table 8-10).
        let vy = v[1] + if at.interlaced && fields != 0 { 2 * (i32::from(at.parity) - lower as i32) } else { 0 };
        let (cx, cy) = ((8 * at.x + 2 * bx) as i32 + (v[0] >> 3), at.y / 2 + 2 * by as i32 + (vy >> 3));
        let part = |v: i32, most: i32| (v & most) as usize;
        let (frac, small) = ((part(v[0], 3), part(v[1], 3)), (part(v[0], 7), part(vy, 7)));
        // Luma reads two samples before and three after in the directions that have a
        // fraction, and chroma one after. In width the luma limit is enough for both.
        let (across, down, below) = (usize::from(frac.0 != 0), usize::from(frac.1 != 0), usize::from(small.1 != 0));
        let sides = x >= 2 * across as i32 && x + (w + 3 * across) as i32 <= width as i32;
        let rows = y >= 2 * down as i32 && y + (h + 3 * down) as i32 <= height as i32 && cy >= 0 && cy as usize + h / 2 + below <= height / 2;
        let last = (y + h as i32 + 2).clamp(0, height as i32 - 1) as usize;
        if !reference.own {
            reference.ready((last << fields) + lower);
        }
        let (stride, cstride) = (width << fields, cwidth << fields);
        let planes = [surface.plane(0), surface.plane(1), surface.plane(2)];
        let (luma, chroma) = (lower * width + y.max(0) as usize * stride + x.max(0) as usize, lower * cwidth + cy.max(0) as usize * cstride + cx.max(0) as usize);
        // The end of what `LumaNear` and `ChromaNear` may read: whole
        // registers, so at the very end of the plane there is not enough room for them.
        let end = luma + (h - 1 + 3 * down) * stride + w.max(8) + 3 * across;
        let cend = chroma + (h / 2 - 1 + below) * cstride + if small.0 != 0 { 16 } else { 8 };
        if reference.own {
            // Our own first field: one part is frozen, and the rest is in our
            // hands. A block that lies in both is handled by the caller.
            if !(sides && rows) {
                return None;
            }
            let pick = |plane: usize, first: usize, at: usize, end: usize| {
                let (start, data, length) = live[plane];
                if first >= start && end - start <= length {
                    // SAFETY: checked on the line above.
                    Some(unsafe { data.add(at - start) })
                } else if end <= planes[plane].len() {
                    // SAFETY: checked on the line above.
                    Some(unsafe { planes[plane].as_ptr().add(at) })
                } else {
                    None
                }
            };
            let from = pick(0, luma - 2 * down * stride - 2 * across, luma, end)?;
            let both = [pick(1, chroma, chroma, cend)?, pick(2, chroma, chroma, cend)?];
            return Some(Near { luma: from, chroma: both, stride, cstride, frac, small });
        }
        if !(sides && rows) || end > planes[0].len() || cend > planes[1].len().min(planes[2].len()) {
            self.seen.counts[seen::OUTSIDE] += 1;
            let edges = &mut self.edges[list];
            edges.fill(planes, (lower * width, lower * cwidth), (width, height), fields, [(x, y), (cx, cy)], (w, h));
            let (luma, chroma) = edges.places();
            return Some(Near { luma, chroma, stride: EDGE, cstride: EDGE, frac, small });
        }
        // SAFETY: the bounds are checked above.
        let (from, both) = unsafe { (planes[0].as_ptr().add(luma), [planes[1].as_ptr().add(chroma), planes[2].as_ptr().add(chroma)]) };
        Some(Near { luma: from, chroma: both, stride, cstride, frac, small })
    }

    /// `compensate` for the common case: 4:2:0 from another picture. The answer is false
    /// when it does not apply, and then the part is not done. Without `BEYOND`, what is read must also lie
    /// inside the picture: that is separate to keep the most common case short.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn straight<Y: Way, const BEYOND: bool>(&mut self, s: &SliceCtx, canvas: &mut Canvas<P>, (bx, by, w, h): (usize, usize, usize, usize)) -> bool {
        let g = &self.frame.geometry;
        let at = self.cur.at;
        let place = cell(bx, by);
        let rf = [self.motion.rf[0][place], if s.kind == 1 { self.motion.rf[1][place] } else { -1 }];
        if BEYOND && g.chroma != 1 {
            return false;
        }
        // Explicit weights (8.4.2.3), if any of the part's pictures has them.
        let mut weights = None;
        if let Some(explicit) = &s.explicit {
            let pick = |list: usize| {
                let index = if at.field { rf[list] >> 1 } else { rf[list] };
                explicit.lists[list].get(index.max(0) as usize).filter(|_| rf[list] >= 0)
            };
            let (w0, w1) = (pick(0), pick(1));
            if w0.is_some_and(|w| w.set != [false; 2]) || w1.is_some_and(|w| w.set != [false; 2]) {
                weights = Some((explicit.log_wd, w0.copied().unwrap_or_default(), w1.copied().unwrap_or_default()));
            }
        }
        let size = (4 * w, 4 * h);
        // The pointers cover both what is read and what is written below.
        let planes = canvas.planes.each_mut().map(|live| (live.start, live.data.as_mut_ptr(), live.data.len()));
        let live = if BEYOND { planes.map(|(start, data, length)| (start, data.cast_const(), length)) } else { [(0, std::ptr::null(), 0); 3] };
        let one = usize::from(rf[0] < 0);
        if rf[one] < 0 {
            return false;
        }
        macro_rules! find {
            ($list:expr) => {
                if BEYOND { self.near(s, &live, $list, rf[$list] as usize, (bx, by), size) } else { self.close($list, rf[$list] as usize, (bx, by), size) }
            };
        }
        let Some(first) = find!(one) else { return false };
        // The macroblock lies in what we may write to, including its last row.
        let (dstride, cdstride) = (g.stride(0) * at.step, g.stride(1) * at.step);
        let [luma, cb, cr] = planes;
        let (start, cstart) = (at.luma - luma.0, at.chroma - cb.0);
        assert!(cb.0 == cr.0 && start + 15 * dstride + 16 <= luma.2 && cstart + 7 * cdstride + 8 <= cb.2.min(cr.2));
        assert!(bx + w <= 4 && by + h <= 4);
        // SAFETY: the bounds are checked above.
        let (out, small) = unsafe {
            let within = cstart + 2 * by * cdstride + 2 * bx;
            (luma.1.add(start + 4 * by * dstride + 4 * bx), [cb.1.add(within), cr.1.add(within)])
        };
        let max = self.frame.max;
        // SAFETY: the processor is guaranteed by the caller, `near` answers for
        // what is read and the lines above for what is written. `second` has 256
        // samples per plane.
        unsafe {
            first.lay::<Y, false>((out, dstride), (small, cdstride), size, max);
            let (long, short) = ((size.1 - 1) * dstride + size.0, (size.1 / 2 - 1) * cdstride + size.0 / 2);
            let half = (size.0 / 2, size.1 / 2);
            if one == 1 || rf[1] < 0 {
                if let Some((log_wd, w0, w1)) = weights {
                    let w = if one == 0 { w0 } else { w1 };
                    if w.set[0] {
                        inter::weigh::<Y, P>(std::slice::from_raw_parts_mut(out, long), dstride, size, log_wd[0], w.weight[0], w.offset[0], max);
                    }
                    if w.set[1] {
                        for (plane, out) in (1..).zip(small) {
                            inter::weigh::<Y, P>(std::slice::from_raw_parts_mut(out, short), cdstride, half, log_wd[1], w.weight[plane], w.offset[plane], max);
                        }
                    }
                    self.seen.counts[seen::EXPLICIT] += 1;
                }
                return true;
            }
            // If the second cannot be fetched, everything is redone by the
            // caller, and the first is then overwritten.
            let Some(second) = find!(1) else { return false };
            let mut implicit = 32;
            if s.implicit {
                let way = if at.field { 1 + usize::from(at.bottom) } else { 0 };
                let length = (s.count[1] << u32::from(at.field)).min(super::picture::LIST as u32) as usize;
                implicit = i32::from(s.implicit_weights[way].get(rf[0] as usize * length + rf[1] as usize).copied().unwrap_or(32));
                self.seen.counts[seen::IMPLICIT] += 1;
            }
            if implicit == 32 && weights.is_none() {
                second.lay::<Y, true>((out, dstride), (small, cdstride), size, max);
                return true;
            }
            let [a, b, c] = self.second.as_chunks_mut::<256>().0 else { unreachable!() };
            second.lay::<Y, false>((a.as_mut_ptr(), 16), ([b.as_mut_ptr(), c.as_mut_ptr()], 16), size, max);
            self.seen.counts[seen::EXPLICIT] += u64::from(weights.is_some());
            let by = |plane: usize| match weights {
                Some((log_wd, w0, w1)) => {
                    (log_wd[usize::from(plane != 0)], (w0.weight[plane], w1.weight[plane]), (w0.offset[plane] + w1.offset[plane] + 1) >> 1)
                }
                None => (5, (64 - implicit, implicit), 0),
            };
            let (log_wd, pair, offset) = by(0);
            inter::weigh_two::<Y, P>(std::slice::from_raw_parts_mut(out, long), dstride, a, 16, size, log_wd, pair, offset, max);
            for (plane, (out, other)) in (1..).zip(small.into_iter().zip([b, c])) {
                let (log_wd, pair, offset) = by(plane);
                inter::weigh_two::<Y, P>(std::slice::from_raw_parts_mut(out, short), cdstride, other, 16, half, log_wd, pair, offset, max);
            }
        }
        true
    }

    /// A part of the macroblock, `w` by `h` 4x4 blocks from
    /// (`bx`, `by`), predicted from one or two pictures.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn compensate<Y: Way>(&mut self, s: &SliceCtx, canvas: &mut Canvas<P>, (bx, by, w, h): (usize, usize, usize, usize)) {
        // SAFETY: guaranteed by the caller.
        if unsafe { self.straight::<Y, true>(s, canvas, (bx, by, w, h)) } {
            return;
        }
        let frame = self.frame;
        let g = frame.geometry;
        let at = self.cur.at;
        let place = cell(bx, by);
        // In a P slice there is only list 0.
        let rf = [self.motion.rf[0][place], if s.kind == 1 { self.motion.rf[1][place] } else { -1 }];
        let both = rf[0] >= 0 && rf[1] >= 0;
        // The weights (8.4.2.3): explicit in the slice header, or implied
        // by the distances when two pictures are weighted together.
        let mut weights = None;
        let mut implicit = 32;
        if let Some(explicit) = &s.explicit {
            let pick = |list: usize| {
                let index = if at.field { rf[list] >> 1 } else { rf[list] };
                explicit.lists[list].get(index.max(0) as usize).filter(|_| rf[list] >= 0)
            };
            let (w0, w1) = (pick(0), pick(1));
            if w0.is_some_and(|w| w.set != [false; 2]) || w1.is_some_and(|w| w.set != [false; 2]) {
                weights = Some((explicit.log_wd, w0.copied().unwrap_or_default(), w1.copied().unwrap_or_default()));
                self.seen.counts[seen::EXPLICIT] += 1;
            }
        } else if s.implicit && both {
            let way = if at.field { 1 + usize::from(at.bottom) } else { 0 };
            let length = (s.count[1] << u32::from(at.field)).min(super::picture::LIST as u32) as usize;
            let index = rf[0] as usize * length + rf[1] as usize;
            implicit = i32::from(s.implicit_weights[way].get(index).copied().unwrap_or(32));
            self.seen.counts[seen::IMPLICIT] += 1;
        }
        // The mean of two without weights is taken directly when the second is computed.
        let mean = both && weights.is_none() && implicit == 32;
        // The size and position of the part in luma and in chroma.
        let luma = Part { w: 4 * w, h: 4 * h, dstride: g.stride(0) * at.step, start: 0 };
        let luma = Part { start: at.luma + 4 * by * luma.dstride + 4 * bx, ..luma };
        let tall = if g.chroma == 1 { 2 } else { 4 };
        let small = Part { w: 2 * w, h: tall * h, dstride: g.stride(1) * at.step, start: 0 };
        let small = Part { start: at.chroma + tall * by * small.dstride + 2 * bx, ..small };
        // The position of luma in the picture or field the macroblock belongs to.
        let (px, py) = ((16 * at.x + 4 * bx) as i32, at.y + 4 * by as i32);
        let mut first = true;
        for list in 0..2 {
            if rf[list] < 0 {
                continue;
            }
            let index = rf[list] as usize;
            if (if at.field { index >> 1 } else { index }) >= s.lists[list].len() {
                continue;
            }
            let entry = s.target(list, index, at.field, at.bottom);
            self.missing |= entry.missing;
            let v = self.motion.mv[list][place];
            let pull = Pull { frame, own: self.own, target: target(frame, entry), entry, outside: std::cell::Cell::new(0) };
            // Where in the reference the part starts, and the fraction from there. Cb and
            // Cr in 4:4:4 are fetched with the luma filter (8.4.2.2).
            let (fx, fy) = (usize::from(v[0] as u16 & 3), usize::from(v[1] as u16 & 3));
            for plane in 0..if g.chroma == 3 { 3 } else { 1 } {
                let part = if plane == 0 { luma } else { Part { start: luma.start - at.luma + at.chroma, ..luma } };
                let (left, above) = (if fx != 0 { 2 } else { 0 }, if fy != 0 { 2 } else { 0 });
                let size = (part.w + if fx != 0 { 5 } else { 0 }, part.h + if fy != 0 { 5 } else { 0 });
                let corner = (px + i32::from(v[0] >> 2) - left as i32, py + i32::from(v[1] >> 2) - above as i32);
                let (src, begin, sstride) = pull.area(canvas, plane, corner, size, &mut self.patch[0]);
                let (out, ostride) = part.out(canvas, plane, first || mean, &mut self.second);
                // SAFETY: guaranteed by the caller.
                unsafe { inter::luma::<Y, P>(out, ostride, src, begin + above * sstride + left, sstride, (part.w, part.h), (fx, fy), frame.max, mean && !first) };
                if plane == 0 && bx + by == 0 {
                    ahead(src.as_ptr().wrapping_add(begin), sstride, 16, at.x, per_line::<P>());
                }
            }
            if g.sparse() {
                let (y, fy) = if g.chroma == 1 {
                    // Fields of different parity are offset in chroma
                    // (table 8-10).
                    let mut vy = i32::from(v[1]);
                    if at.interlaced && entry.part != 0 {
                        vy += match (entry.part == 2, at.parity) {
                            (false, true) => 2,
                            (true, false) => -2,
                            _ => 0,
                        };
                    }
                    (py / 2 + (vy >> 3), (vy & 7) as usize)
                } else {
                    (py + i32::from(v[1] >> 2), fy << 1)
                };
                let fx = usize::from(v[0] as u16 & 7);
                let corner = (px / 2 + i32::from(v[0] >> 3), y);
                let size = (small.w + usize::from(fx != 0), small.h + usize::from(fy != 0));
                let [_, patch_cb, patch_cr] = &mut self.patch;
                let (cb, at_cb, stride_cb) = pull.area(canvas, 1, corner, size, patch_cb);
                let (cr, at_cr, stride_cr) = pull.area(canvas, 2, corner, size, patch_cr);
                if bx + by == 0 {
                    ahead(cb.as_ptr().wrapping_add(at_cb), stride_cb, 8, at.x, 4);
                    ahead(cr.as_ptr().wrapping_add(at_cr), stride_cr, 8, at.x, 4);
                }
                let (out, ostride) = small.out_both(canvas, first || mean, &mut self.second);
                // SAFETY: guaranteed by the caller.
                unsafe { inter::chroma::<Y, P>(out, ostride, [cb, cr], [at_cb, at_cr], [stride_cb, stride_cr], (small.w, small.h), (fx, fy), mean && !first) };
            }
            self.seen.counts[seen::OUTSIDE] += pull.outside.get();
            self.seen.counts[seen::OWN_FIELD] += u64::from(matches!(pull.target, Target::Own(_)));
            first = false;
        }
        if weights.is_none() && (!both || mean) {
            return;
        }
        for plane in 0..if g.chroma == 0 { 1 } else { 3 } {
            let part = match (plane, g.chroma) {
                (0, _) => luma,
                (_, 3) => Part { start: luma.start - at.luma + at.chroma, ..luma },
                _ => small,
            };
            let (out, dstride) = part.out(canvas, plane, true, &mut []);
            let second = &self.second[256 * plane..];
            let size = (part.w, part.h);
            let kind = usize::from(plane != 0);
            // One prediction, or two with a weight each.
            let mut pair = None;
            // SAFETY: guaranteed by the caller.
            unsafe {
                match (weights, both) {
                    (Some((log_wd, w0, w1)), true) => {
                        let offset = (w0.offset[plane] + w1.offset[plane] + 1) >> 1;
                        pair = Some((log_wd[kind], (w0.weight[plane], w1.weight[plane]), offset));
                    }
                    (Some((log_wd, w0, w1)), false) => {
                        let w = if rf[0] >= 0 { w0 } else { w1 };
                        if w.set[kind] {
                            inter::weigh::<Y, P>(out, dstride, size, log_wd[kind], w.weight[plane], w.offset[plane], frame.max);
                        }
                        continue;
                    }
                    (None, _) if implicit != 32 => pair = Some((5, (64 - implicit, implicit), 0)),
                    _ => {}
                }
                if let Some((log_wd, by, offset)) = pair {
                    inter::weigh_two::<Y, P>(out, dstride, second, 16, size, log_wd, by, offset, frame.max);
                }
            }
        }
    }
}

/// A macroblock from other pictures, with the path chosen once for everything.
struct Inter<'b, 'a, 'c, P: Pixel> {
    work: &'b mut Work<'a, P>,
    s: &'b SliceCtx,
    canvas: &'b mut Canvas<'c, P>,
    parts: &'b [(u8, u8, u8, u8)],
}

impl<P: Pixel> lanes::Work for Inter<'_, '_, '_, P> {
    type Out = ();

    fn plain(self) {
        // SAFETY: the plain version runs on all processors.
        unsafe { self.work.rebuild::<Simple>(self.s, self.canvas, self.parts) }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.work.rebuild::<Wide<V, H>>(self.s, self.canvas, self.parts) }
    }
}

/// The parts of a macroblock that has several.
struct Parts<'b, 'a, 'c, P: Pixel> {
    work: &'b mut Work<'a, P>,
    s: &'b SliceCtx,
    canvas: &'b mut Canvas<'c, P>,
    parts: &'b [(u8, u8, u8, u8)],
}

impl<P: Pixel> Parts<'_, '_, '_, P> {
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn all<Y: Way>(self) {
        for &(bx, by, w, h) in self.parts {
            let part = (bx.into(), by.into(), w.into(), h.into());
            // SAFETY: guaranteed by the caller.
            unsafe {
                if !self.work.straight::<Y, false>(self.s, self.canvas, part) {
                    Y::call(Crooked { work: self.work, s: self.s, canvas: self.canvas, part });
                }
            }
        }
    }
}

impl<P: Pixel> lanes::Work for Parts<'_, '_, '_, P> {
    type Out = ();

    fn plain(self) {
        // SAFETY: the plain version runs on all processors.
        unsafe { self.all::<Simple>() }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.all::<Wide<V, H>>() }
    }
}

/// `Work::compensate` on its own: a part that does not take the straight path.
struct Crooked<'b, 'a, 'c, P: Pixel> {
    work: &'b mut Work<'a, P>,
    s: &'b SliceCtx,
    canvas: &'b mut Canvas<'c, P>,
    part: (usize, usize, usize, usize),
}

impl<P: Pixel> lanes::Work for Crooked<'_, '_, '_, P> {
    type Out = ();

    fn plain(self) {
        // SAFETY: the plain version runs on all processors.
        unsafe { self.work.compensate::<Simple>(self.s, self.canvas, self.part) }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.work.compensate::<Wide<V, H>>(self.s, self.canvas, self.part) }
    }
}

/// `Work::add_luma` on its own.
struct AddLuma<'b, 'a, 'c, P: Pixel> {
    work: &'b mut Work<'a, P>,
    canvas: &'b mut Canvas<'c, P>,
    plane: usize,
}

impl<P: Pixel> lanes::Work for AddLuma<'_, '_, '_, P> {
    type Out = ();

    fn plain(self) {
        // SAFETY: the plain version runs on all processors.
        unsafe { self.work.add_luma::<Simple>(self.canvas, self.plane) }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.work.add_luma::<Wide<V, H>>(self.canvas, self.plane) }
    }
}

/// `Work::add_chroma` on its own.
struct AddChroma<'b, 'a, 'c, P: Pixel> {
    work: &'b mut Work<'a, P>,
    canvas: &'b mut Canvas<'c, P>,
}

impl<P: Pixel> lanes::Work for AddChroma<'_, '_, '_, P> {
    type Out = ();

    fn plain(self) {
        // SAFETY: the plain version runs on all processors.
        unsafe { self.work.add_chroma::<Simple>(self.canvas) }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: guaranteed by the caller.
        unsafe { self.work.add_chroma::<Wide<V, H>>(self.canvas) }
    }
}

/// The part of the macroblock being predicted, in one plane.
#[derive(Clone, Copy)]
struct Part {
    w: usize,
    h: usize,
    /// Between two rows in the macroblock.
    dstride: usize,
    /// The position of the first sample in the whole plane.
    start: usize,
}

impl Part {
    /// Where a prediction goes: the first straight into the picture, and the second into
    /// `second`, which has 256 samples per plane.
    #[inline(always)]
    fn out<'b, P: Pixel>(&self, canvas: &'b mut Canvas<P>, plane: usize, first: bool, second: &'b mut [P]) -> (&'b mut [P], usize) {
        if !first {
            return (&mut second[256 * plane..][..256], 16);
        }
        let live = &mut canvas.planes[plane];
        (&mut live.data[self.start - live.start..], self.dstride)
    }

    /// The same for Cb and Cr at once.
    #[inline(always)]
    fn out_both<'b, P: Pixel>(&self, canvas: &'b mut Canvas<P>, first: bool, second: &'b mut [P; 768]) -> ([&'b mut [P]; 2], usize) {
        if !first {
            let (cb, cr) = second[256..].split_at_mut(256);
            return ([cb, cr], 16);
        }
        let [_, cb, cr] = &mut canvas.planes;
        ([&mut cb.data[self.start - cb.start..], &mut cr.data[self.start - cr.start..]], self.dstride)
    }
}

/// Room for a part and what the filters read around it, when some of it
/// lies outside the picture: luma, Cb and Cr below one another.
pub struct Edges<P>([P; EDGE * 39]);

impl<P: Pixel> Edges<P> {
    pub fn new() -> Self {
        Self([P::default(); EDGE * 39])
    }

    /// Fetches the part, of `size` samples, from the positions in luma and in chroma.
    /// `bases` is where the picture or field starts in the planes.
    #[cold]
    #[inline(never)]
    fn fill(&mut self, planes: [&[P]; 3], bases: (usize, usize), (width, height): (usize, usize), fields: usize, [(x, y), corner]: [(i32, i32); 2], (w, h): (usize, usize)) {
        let (one, rest) = self.0.split_at_mut(21 * EDGE);
        let (two, three) = rest.split_at_mut(9 * EDGE);
        // Narrow blocks are read eight samples wide.
        let luma = Source { plane: planes[0], base: bases.0, stride: width << fields, width, height };
        inter::around(luma, (x - 2, y - 2), (w.max(8) + 5, h + 5), one);
        for (plane, out) in [(planes[1], &mut *two), (planes[2], &mut *three)] {
            let source = Source { plane, base: bases.1, stride: (width / 2) << fields, width: width / 2, height: height / 2 };
            inter::around(source, corner, (9, h / 2 + 1), out);
        }
    }

    /// Where the part lies, in luma and in chroma.
    #[inline(always)]
    fn places(&self) -> (*const P, [*const P; 2]) {
        (self.0[2 * EDGE + 2..].as_ptr(), [self.0[21 * EDGE..].as_ptr(), self.0[30 * EDGE..].as_ptr()])
    }
}

/// A part in a picture where everything around it exists, see `Work::near`.
#[derive(Clone, Copy)]
struct Near<P> {
    luma: *const P,
    chroma: [*const P; 2],
    stride: usize,
    cstride: usize,
    /// The fractions, in quarters and for chroma in eighths.
    frac: (usize, usize),
    small: (usize, usize),
}

impl<P: Pixel> Near<P> {
    /// Writes the prediction for all three planes, or with `MEAN` the mean
    /// with what is already there.
    ///
    /// # Safety
    /// The processor must support `Y`, and the blocks must be writable.
    #[inline(always)]
    unsafe fn lay<Y: Way, const MEAN: bool>(&self, (dst, dstride): (*mut P, usize), (small, cdstride): ([*mut P; 2], usize), (w, h): (usize, usize), max: i32) {
        macro_rules! luma {
            ($w:literal) => {
                inter::luma_near::<Y, P, $w, MEAN>(LumaNear { dst, dstride, src: self.luma, sstride: self.stride, h, frac: self.frac, max })
            };
        }
        // SAFETY: guaranteed by the caller and by `near`.
        unsafe {
            match w {
                16 => luma!(16),
                8 => luma!(8),
                _ => luma!(4),
            }
            let size = (w / 2, h / 2);
            inter::chroma_near::<Y, P, MEAN>(ChromaNear { dst: small, dstride: cdstride, src: self.chroma, sstride: self.cstride, size, frac: self.small });
        }
    }
}

/// The picture a prediction is fetched from.
struct Pull<'b, P: Pixel> {
    frame: &'b Frame<P>,
    own: &'b Surface<P>,
    target: Target<'b, P>,
    entry: Entry,
    /// How many fetches lay partly outside the picture.
    outside: std::cell::Cell<u64>,
}

impl<P: Pixel> Pull<'_, P> {
    /// `w` by `h` samples from (`x`, `y`) in a plane, like `Source::area`.
    #[inline(always)]
    fn area<'c>(
        &'c self,
        canvas: &Canvas<P>,
        plane: usize,
        (x, y): (i32, i32),
        (w, h): (usize, usize),
        patch: &'c mut [P; PATCH],
    ) -> (&'c [P], usize, usize) {
        let g = self.frame.geometry;
        match self.target {
            Target::Other(surface, part) => {
                let stride = g.stride(plane);
                let height = g.rows(plane) / if part == 0 { 1 } else { 2 };
                let last = (y + h as i32 - 1).clamp(0, height as i32 - 1) as usize;
                let row = if part == 0 { last } else { 2 * last + usize::from(part == 2) };
                // Chroma rows are finished in step with those of luma.
                self.wait(if plane != 0 && g.chroma == 1 { 2 * row + 1 } else { row });
                if x < 0 || y < 0 || x as usize + w > stride || y as usize + h > height {
                    self.outside.set(self.outside.get() + 1);
                }
                let source = Source {
                    plane: surface.plane(plane),
                    base: if part == 2 { stride } else { 0 },
                    stride: if part == 0 { stride } else { 2 * stride },
                    width: stride,
                    height,
                };
                source.area(x, y, w, h, patch)
            }
            Target::Own(bottom) => {
                copy_own(self.own, canvas, plane, bottom, x, y, w, h, patch);
                (&patch[..], 0, w)
            }
            Target::Missing => {
                patch[..w * h].fill(P::put(1 << (g.depth - 1)));
                (&patch[..], 0, w)
            }
        }
    }

    /// Waits until luma row `row` in the reference is finished.
    #[inline(always)]
    fn wait(&self, row: usize) {
        self.frame.references[usize::from(self.entry.frame)].ready(row);
    }
}
