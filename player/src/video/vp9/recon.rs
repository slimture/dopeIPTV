//! From decoded blocks to pixels, one row of 64x64 squares at a time.
use std::ops::Range;

use super::frame::{FrameBuf, Pixel, Raw};
use super::header::Header;
use super::intra::{self, Edges};
use super::motion::{self, Fetch, Scaled};
use super::mvref::Mv;
use super::simd::Engine;
use super::tile::{BLOCK_8X8, Block, Chunk, HIGH_4, HIGH_8, TX_TYPE, WIDE_4, WIDE_8};
use super::transform;

/// A picture to refer to.
#[derive(Clone, Copy)]
pub struct Reference<'a, P> {
    pub buf: &'a FrameBuf,
    pub planes: [Raw<P>; 3],
    /// The size compared to this picture, 1 << 14 is equally large.
    pub scale: (i64, i64),
}

const SAME: (i64, i64) = (1 << 14, 1 << 14);

impl<'a, P: Pixel> Reference<'a, P> {
    /// None if the picture has a shape that cannot be referred to.
    pub fn new(buf: &'a FrameBuf, h: &Header) -> Option<Self> {
        let (from, to) = (&buf.format, &h.format);
        let same = (from.depth, from.sx, from.sy) == (to.depth, to.sx, to.sy);
        (same && to.can_use(from)).then(|| Self {
            buf,
            planes: [0, 1, 2].map(|i| buf.raw(i)),
            scale: (((from.width << 14) / to.width) as i64, ((from.height << 14) / to.height) as i64),
        })
    }
}

/// Working memory.
pub struct Bench<P> {
    /// The coefficients in a block, column by column.
    coefs: Box<[i32; 1024]>,
    /// A copy of an area that reaches outside the picture.
    around: Box<[P; AROUND * AROUND]>,
}

const AROUND: usize = 80;

impl<P: Pixel> Default for Bench<P> {
    fn default() -> Self {
        Self { coefs: Box::new([0; 1024]), around: vec![P::default(); AROUND * AROUND].try_into().ok().unwrap() }
    }
}

/// Where in a `Chunk` the next block begins.
#[derive(Clone, Copy, Default)]
pub struct Cursor {
    block: usize,
    coef: usize,
}

impl Cursor {
    pub fn block(&self) -> usize {
        self.block
    }
}

/// A transform block to predict from the picture itself.
pub struct Spot {
    plane: usize,
    x: usize,
    y: usize,
    mode: u8,
    /// Is there anything to the left and above?
    near: (bool, bool),
    /// The row above can be read past the block. Only for 4x4.
    more: bool,
}

pub struct Recon<'a, P> {
    pub header: &'a Header,
    pub planes: [Raw<P>; 3],
    pub refs: [Option<Reference<'a, P>>; 3],
    /// The first column in the tile column, in 8x8 units.
    pub start: usize,
}

impl<P: Pixel> Recon<'_, P> {
    /// The blocks in the 64x64 square at column `col`, in 8x8 units. Tells
    /// whether all could be done.
    ///
    /// # Safety
    /// Only one thread writes to the square. The square above and the one to the left
    /// are done.
    #[inline(always)]
    pub unsafe fn square<E: Engine<P>>(&self, chunk: &Chunk, cursor: &mut Cursor, col: usize, bench: &mut Bench<P>) -> bool {
        let mut whole = true;
        while let Some(b) = chunk.blocks.get(cursor.block) {
            if usize::from(b.col) >= col + 8 {
                break;
            }
            cursor.block += 1;
            // SAFETY: promised by the caller.
            unsafe {
                if b.inter() {
                    whole &= self.inter::<E>(b, bench);
                    if b.skip {
                        continue;
                    }
                }
                self.residual::<E>(b, chunk, &mut cursor.coef, bench);
            }
        }
        whole
    }

    /// Saves the square's bottom line before it is filtered, for the row below.
    ///
    /// # Safety
    /// As `square`.
    #[inline(always)]
    pub unsafe fn save(&self, row: usize, col: usize) {
        for (i, plane) in self.planes.iter().enumerate() {
            let (sx, sy) = self.shift(i);
            let (x, y) = ((col * 8) >> sx, ((row * 8 + 64) >> sy) - 1);
            // SAFETY: the lines are within the plane, the saved one after the picture.
            unsafe {
                let to = plane.data.add((plane.rows + row / 8) * plane.stride + x);
                std::ptr::copy_nonoverlapping(plane.data.add(y * plane.stride + x), to, 64 >> sx);
            }
        }
    }

    #[inline(always)]
    fn shift(&self, plane: usize) -> (usize, usize) {
        if plane == 0 { (0, 0) } else { (self.header.format.sx.into(), self.header.format.sy.into()) }
    }

    /// 6.4.21 without the reading: the prediction and the residual.
    #[inline(always)]
    unsafe fn residual<E: Engine<P>>(&self, b: &Block, chunk: &Chunk, cursor: &mut usize, bench: &mut Bench<P>) {
        let size = usize::from(b.size);
        let (mi_cols, mi_rows) = self.header.mi();
        let inter = b.inter();
        for plane in 0..3 {
            let (sx, sy) = self.shift(plane);
            let raw = &self.planes[plane];
            let tx = if plane == 0 { b.tx } else { b.uv_tx };
            let step = 1usize << tx;
            let (w, h) = (usize::from(WIDE_8[size] * 2) >> sx, usize::from(HIGH_8[size] * 2) >> sy);
            let (x0, y0) = ((usize::from(b.col) * 8) >> sx, (usize::from(b.row) * 8) >> sy);
            let right = ((mi_cols * 8) >> sx).saturating_sub(x0).div_ceil(4).min(w);
            let below = ((mi_rows * 8) >> sy).saturating_sub(y0).div_ceil(4).min(h);
            // SAFETY: the block is in the square, which is within the plane.
            let first = unsafe { raw.data.add(y0 * raw.stride + x0) };
            let mut y = 0;
            while y < below {
                let mut x = 0;
                while x < right {
                    let part = if b.size < BLOCK_8X8 { (2 * y + x) & 3 } else { 0 };
                    // SAFETY: as above.
                    unsafe {
                        let to = first.add(4 * (y * raw.stride + x));
                        if !inter {
                            let spot = Spot {
                                plane,
                                x: x0 + 4 * x,
                                y: y0 + 4 * y,
                                mode: if plane == 0 { b.modes[part] } else { b.uv_mode },
                                near: (x > 0 || usize::from(b.col) > self.start, y > 0 || b.row > 0),
                                more: tx == 0 && x + 1 < w,
                            };
                            match tx {
                                0 => E::intra::<4>(self, &spot, to),
                                1 => E::intra::<8>(self, &spot, to),
                                2 => E::intra::<16>(self, &spot, to),
                                _ => E::intra::<32>(self, &spot, to),
                            }
                        }
                        if !b.skip {
                            let count = chunk.coefs.get(*cursor).map_or(0, |&count| count as usize);
                            let coefs = chunk.coefs.get(*cursor + 1..*cursor + 1 + count).unwrap_or(&[]);
                            *cursor += 1 + count;
                            if !coefs.is_empty() {
                                let kind = if plane > 0 || tx == 3 { 0 } else { TX_TYPE[usize::from(b.modes[part])] };
                                self.add::<E>(coefs, tx, kind, to, raw.stride, bench);
                            }
                        }
                    }
                    x += step;
                }
                y += step;
            }
        }
    }

    /// Adds the residual to the prediction.
    #[inline(always)]
    unsafe fn add<E: Engine<P>>(&self, coefs: &[u32], tx: u8, kind: u8, to: *mut P, stride: usize, bench: &mut Bench<P>) {
        let size = 4usize << tx;
        let max = (1 << self.header.format.depth) - 1;
        let block = &mut *bench.coefs;
        // SAFETY: promised by the caller.
        unsafe {
            if let (&[only], 0, false) = (coefs, kind, self.header.lossless)
                && only & 1023 == 0
            {
                let dc = only as i32 >> 10;
                match tx {
                    0 => transform::constant::<P, 4>(dc, to, stride, max),
                    1 => transform::constant::<P, 8>(dc, to, stride, max),
                    2 => transform::constant::<P, 16>(dc, to, stride, max),
                    _ => transform::constant::<P, 32>(dc, to, stride, max),
                }
                return;
            }
            let mut all = 0;
            for &coef in coefs {
                all |= coef;
                block[(coef & 1023) as usize] = coef as i32 >> 10;
            }
            if self.header.lossless {
                transform::lossless(block[..16].try_into().unwrap(), to, stride, max);
            } else {
                // This many columns and rows may have something: rounded up to 1, 2, 4, 8, 16 or
                // 32, and the transform does not divide more finely than that.
                let reach = |bits: usize| 1 << (usize::BITS - bits.leading_zeros());
                let all = (all & 1023) as usize;
                E::inverse(block, tx, (reach((all >> (tx + 2)) & (size - 1)), reach(all & (size - 1))), kind, to, stride, max);
            }
            // Small blocks are zeroed in one sweep. That is faster than looking them up.
            match tx {
                0 => block[..16].fill(0),
                1 => block[..64].fill(0),
                _ => coefs.iter().for_each(|&coef| block[(coef & 1023) as usize] = 0),
            }
        }
    }

    /// The prediction from the picture itself, in a transform block of `N` times `N`.
    ///
    /// # Safety
    /// As `square`, and `to` is the place that `spot` says.
    #[inline(always)]
    pub unsafe fn intra<const N: usize>(&self, spot: &Spot, to: *mut P) {
        let &Spot { plane, x, y, mode, near, more } = spot;
        let raw = &self.planes[plane];
        let (sx, sy) = self.shift(plane);
        let (mi_cols, mi_rows) = self.header.mi();
        let base = 1 << (self.header.format.depth - 1);
        let (have_left, have_above) = near;
        let mut edges = Edges { corner: P::from_i32(base - 1), above: [P::from_i32(base - 1); 64], left: [P::from_i32(base + 1); 32] };
        // SAFETY: the neighbors exist, and are within the plane.
        unsafe {
            if have_above {
                // The line above the 64x64 square may already be filtered.
                let line = if y & ((64 >> sy) - 1) == 0 { raw.rows + (y << sy) / 64 - 1 } else { y - 1 };
                let above = raw.data.add(line * raw.stride + x);
                let left = ((mi_cols * 8) >> sx) - x;
                let to = edges.above.as_mut_ptr();
                let more = more && N == 4;
                // Fixed lengths where possible, so that there are no calls.
                if left >= if more { 8 } else { N } {
                    if more {
                        std::ptr::copy_nonoverlapping(above, to, 8);
                    } else {
                        std::ptr::copy_nonoverlapping(above, to, N);
                        edges.above[N..2 * N].fill(*above.add(N - 1));
                    }
                } else {
                    std::ptr::copy_nonoverlapping(above, to, left);
                    edges.above[left..2 * N].fill(*above.add(left - 1));
                }
                edges.corner = if have_left { *above.sub(1) } else { P::from_i32(base + 1) };
            }
            if have_left {
                let count = ((mi_rows * 8) >> sy) - y;
                if count >= N {
                    P::column(to.sub(1), raw.stride, &mut edges.left[..N]);
                } else {
                    P::column(to.sub(1), raw.stride, &mut edges.left[..count]);
                    let last = edges.left[count - 1];
                    edges.left[count..N].fill(last);
                }
            }
            intra::predict::<P, N>(mode, &edges, near, self.header.format.depth, to, raw.stride);
        }
    }

    /// 8.5.2
    #[inline(always)]
    unsafe fn inter<E: Engine<P>>(&self, b: &Block, bench: &mut Bench<P>) -> bool {
        let size = usize::from(b.size);
        let mut whole = true;
        for list in 0..1 + usize::from(b.refs[1] > 0) {
            let Some(reference) = &self.refs[usize::from(b.refs[list] - 1) % 3] else {
                // SAFETY: promised by the caller.
                unsafe { self.grey(b) };
                whole = false;
                continue;
            };
            // The chroma planes are equally large and move alike: the position is computed once.
            for planes in [0..1, 1..3] {
                let (sx, sy) = self.shift(planes.start);
                let (x, y) = ((usize::from(b.col) * 8) >> sx, (usize::from(b.row) * 8) >> sy);
                // SAFETY: promised by the caller.
                unsafe {
                    if b.size >= BLOCK_8X8 {
                        let area = (x, y, (usize::from(WIDE_4[size]) * 4) >> sx, (usize::from(HIGH_4[size]) * 4) >> sy);
                        self.fetch::<E>(b, planes, reference, area, b.mv[0][list], list > 0, bench);
                        continue;
                    }
                    let (wide, high) = (2 >> sx, 2 >> sy);
                    for i in 0..wide * high {
                        let mv = sub_mv(b, list, i, sx, sy);
                        self.fetch::<E>(b, planes.clone(), reference, (x + i % wide * 4, y + i / wide * 4, 4, 4), mv, list > 0, bench);
                    }
                }
            }
        }
        whole
    }

    /// In place of a picture that cannot be used.
    unsafe fn grey(&self, b: &Block) {
        let size = usize::from(b.size);
        for (plane, raw) in self.planes.iter().enumerate() {
            let (sx, sy) = self.shift(plane);
            let (x, y) = ((usize::from(b.col) * 8) >> sx, (usize::from(b.row) * 8) >> sy);
            for line in y..y + (usize::from(HIGH_8[size] * 8) >> sy) {
                // SAFETY: the block is in the square, which is within the plane.
                let line = unsafe { std::slice::from_raw_parts_mut(raw.data.add(line * raw.stride + x), usize::from(WIDE_8[size] * 8) >> sx) };
                line.fill(P::from_i32(1 << (self.header.format.depth - 1)));
            }
        }
    }

    /// A block from another picture (8.5.2.2 to 8.5.2.4), in planes that are equally
    /// large.
    #[inline(always)]
    #[allow(clippy::too_many_arguments)]
    unsafe fn fetch<E: Engine<P>>(
        &self,
        b: &Block,
        planes: Range<usize>,
        reference: &Reference<P>,
        (x, y, wide, high): (usize, usize, usize, usize),
        mv: Mv,
        average: bool,
        bench: &mut Bench<P>,
    ) {
        let (sx, sy) = self.shift(planes.start);
        let (mi_cols, mi_rows) = self.header.mi();
        let clamp = |v: i16, at: u16, n: u8, total: usize, shift: usize| {
            let (at, n) = (i32::from(at), i32::from(n));
            let extra = (4 + ((n * 8) >> shift)) << 4;
            let low = (-(at * 128) >> shift) - extra;
            let high = (((total as i32 - n - at) * 128) >> shift) + extra - 16;
            ((2 * i32::from(v)) >> shift).max(low).min(high)
        };
        let dy = clamp(mv[0], b.row, HIGH_8[usize::from(b.size)], mi_rows, sy);
        let dx = clamp(mv[1], b.col, WIDE_8[usize::from(b.size)], mi_cols, sx);
        let from = &reference.planes[planes.start];
        let max = (1 << self.header.format.depth) - 1;
        let mut f = Fetch { wide, high, filter: b.filter, fx: 0, fy: 0, average, max };
        // SAFETY: the block is in the square, which is within the plane.
        let out = |to: &Raw<P>| unsafe { to.data.add(y * to.stride + x) };
        if reference.scale != SAME {
            let along = |at: usize, shift: usize, d: i32, scale: i64| {
                let part = ((16 * ((at as i64) << shift) * scale) >> 14) & 15;
                (((at as i64 * scale) >> 14) << 4) + ((i64::from(d) * scale) >> 14) + part
            };
            let (scale_x, scale_y) = reference.scale;
            let s = Scaled {
                x: along(x, sx, dx, scale_x),
                y: along(y, sy, dy, scale_y),
                step: ((16 * scale_x) >> 14, (16 * scale_y) >> 14),
            };
            let last = ((s.y + s.step.1 * (high as i64 - 1)) >> 4) + 6;
            reference.buf.wait((last.clamp(1, from.height as i64) as usize) << sy);
            for (from, to) in reference.planes[planes.clone()].iter().zip(&self.planes[planes]) {
                // SAFETY: promised by the caller.
                unsafe { motion::fetch_scaled(f, s, from, out(to), to.stride) };
            }
            return;
        }
        let (px, py) = (x as i32 + (dx >> 4), y as i32 + (dy >> 4));
        (f.fx, f.fy) = ((dx & 15) as usize, (dy & 15) as usize);
        // The surrounding pixels that the filter reads.
        let around = |fraction: usize| if fraction != 0 { (3, 4) } else { (0, 0) };
        let ((left, right), (above, below)) = (around(f.fx), around(f.fy));
        let last = (py + high as i32 + below).clamp(1, from.height as i32);
        reference.buf.wait((last as usize) << sy);
        let inside = px >= left
            && py >= above
            && px + wide as i32 + right <= from.width as i32
            && py + high as i32 + below <= from.height as i32;
        for (from, to) in reference.planes[planes.clone()].iter().zip(&self.planes[planes]) {
            // SAFETY: the area is within the picture, or in the copy.
            unsafe {
                if inside {
                    E::fetch(f, from.data.add(py as usize * from.stride + px as usize), from.stride, out(to), to.stride);
                } else {
                    let copy = &mut bench.around[..];
                    motion::surround_block::<P, AROUND>(from, px as isize - 3, py as isize - 3, wide + 7, high + 7, copy);
                    E::fetch(f, copy.as_ptr().add(3 * AROUND + 3), AROUND, out(to), to.stride);
                }
            }
        }
    }
}

/// 8.5.2.1 for blocks below 8x8.
#[inline(always)]
fn sub_mv(b: &Block, list: usize, i: usize, sx: usize, sy: usize) -> Mv {
    let sum = |parts: &[usize]| {
        [0, 1].map(|c| {
            let sum: i32 = parts.iter().map(|&p| i32::from(b.mv[p & 3][list][c])).sum();
            let n = parts.len() as i32;
            ((sum + if sum < 0 { -n / 2 } else { n / 2 }) / n) as i16
        })
    };
    match (sx, sy) {
        (0, 0) => b.mv[i & 3][list],
        (0, _) => sum(&[i, i + 2]),
        (_, 0) => sum(&[i, i + 1]),
        _ => sum(&[0, 1, 2, 3]),
    }
}
