//! Prediction from other pictures (ITU-T H.264, 8.4.2): samples between
//! the pixels and weighting of two predictions. Everything exists in a
//! plain version, which is the reference, and a fast one written with `lanes`.
use super::pixel::Pixel;
use crate::video::lanes::{Bytes, Lanes, Path, Way, Work};

/// A plane in a reference picture, or one of its fields.
#[derive(Clone, Copy)]
pub struct Source<'a, P> {
    pub plane: &'a [P],
    /// Where row 0 starts.
    pub base: usize,
    /// The distance between two rows: double for a field.
    pub stride: usize,
    pub width: usize,
    pub height: usize,
}

/// The largest is a luma block of 16 by 16 with two samples before and three
/// after in both directions.
pub const PATCH: usize = 21 * 21;

impl<'a, P: Pixel> Source<'a, P> {
    /// An area of `w` by `h` with the top left corner at (`x`, `y`).
    /// What is outside the picture is taken from the nearest edge (8-239 and
    /// 8-240), and then through `patch`. The answer is the place of the samples: the slice, where
    /// the area starts and the distance between the rows.
    #[inline]
    pub fn area<'b>(&self, x: i32, y: i32, w: usize, h: usize, patch: &'b mut [P; PATCH]) -> (&'b [P], usize, usize)
    where
        'a: 'b,
    {
        let inside = x >= 0 && y >= 0 && x as usize + w <= self.width && y as usize + h <= self.height;
        if inside {
            return (self.plane, self.base + y as usize * self.stride + x as usize, self.stride);
        }
        self.beyond(x, y, w, h, patch);
        (patch, 0, w)
    }

    /// The area when a part of it is outside: each row is the samples of the edge
    /// to the left, what is in the picture and the samples of the edge to the right.
    #[cold]
    fn beyond(&self, x: i32, y: i32, w: usize, h: usize, patch: &mut [P; PATCH]) {
        let left = (-x).clamp(0, w as i32) as usize;
        let right = (x + w as i32 - self.width as i32).clamp(0, w as i32) as usize;
        let from = x.clamp(0, self.width as i32 - 1) as usize;
        for (row, out) in patch.chunks_exact_mut(w).take(h).enumerate() {
            let line = self.base + (y + row as i32).clamp(0, self.height as i32 - 1) as usize * self.stride;
            let line = &self.plane[line..][..self.width];
            out[..left].fill(line[0]);
            if left + right < w {
                out[left..w - right].copy_from_slice(&line[from..][..w - right - left]);
            }
            out[w - right..].fill(line[self.width - 1]);
        }
    }
}

/// The distance between the rows in what `around` fills.
pub const EDGE: usize = 32;

/// `w` by `h` samples from (`x`, `y`) in `source`, where what is outside
/// is taken from the nearest edge. The rows are `EDGE` apart.
#[cold]
#[inline(never)]
pub fn around<P: Pixel>(source: Source<P>, (x, y): (i32, i32), (w, h): (usize, usize), out: &mut [P]) {
    const WIDE: usize = 24;
    debug_assert!(w <= WIDE);
    let last = source.width - 1;
    // The row is read as close as possible inside the picture, with the samples of the edge on
    // both sides, and then the shifted piece is fetched from that.
    let from = x.clamp(0, (source.width as i32 - WIDE as i32).max(0));
    let shift = (WIDE as i32 + x - from).clamp(0, 2 * WIDE as i32) as usize;
    let mut wide = [P::default(); 3 * WIDE];
    for (row, out) in out.chunks_exact_mut(EDGE).take(h).enumerate() {
        let line = source.base + (y + row as i32).clamp(0, source.height as i32 - 1) as usize * source.stride;
        let line = &source.plane[line..][..source.width];
        wide[..WIDE].fill(line[0]);
        wide[2 * WIDE..].fill(line[last]);
        match line.get(from as usize..from as usize + WIDE) {
            Some(whole) => wide[WIDE..2 * WIDE].copy_from_slice(whole),
            None => {
                wide[WIDE..2 * WIDE].fill(line[last]);
                wide[WIDE..][..source.width].copy_from_slice(line);
            }
        }
        out[..WIDE].copy_from_slice(&wide[shift..][..WIDE]);
    }
}

/// The filter with six taps: 1, -5, 20, 20, -5, 1.
#[inline(always)]
fn six(a: i32, b: i32, c: i32, d: i32, e: i32, f: i32) -> i32 {
    a + f - 5 * (b + e) + 20 * (c + d)
}

/// A row filtered horizontally, without rounding: b1 in 8-241.
#[inline(always)]
fn across<P: Pixel>(src: &[P], at: usize, out: &mut [i32]) {
    let row = &src[at - 2..at + out.len() + 3];
    for (x, value) in out.iter_mut().enumerate() {
        *value = six(row[x].get(), row[x + 1].get(), row[x + 2].get(), row[x + 3].get(), row[x + 4].get(), row[x + 5].get());
    }
}

/// A row filtered vertically, without rounding: h1 in 8-242.
#[inline(always)]
fn down<P: Pixel>(src: &[P], at: usize, stride: usize, out: &mut [i32]) {
    let w = out.len();
    let rows: [&[P]; 6] = std::array::from_fn(|i| &src[at + i * stride - 2 * stride..][..w]);
    for (x, value) in out.iter_mut().enumerate() {
        *value = six(rows[0][x].get(), rows[1][x].get(), rows[2][x].get(), rows[3][x].get(), rows[4][x].get(), rows[5][x].get());
    }
}

/// Copies a block, or takes the average with what is there. The width
/// is known when the code is built.
///
/// # Safety
/// The processor must support `V` and `H`, and `W` samples in `h` rows be readable and writable.
#[inline(always)]
unsafe fn copy<P: Pixel, V: Lanes, H: Lanes, const W: usize, const MEAN: bool>(dst: *mut P, dstride: usize, src: *const P, sstride: usize, h: usize) {
    for y in 0..h {
        // SAFETY: promised by the caller.
        unsafe {
            let (to, from) = (dst.add(y * dstride), src.add(y * sstride));
            if !MEAN {
                to.cast::<[P; W]>().write(from.cast::<[P; W]>().read());
            } else if W <= 4 {
                for x in 0..W {
                    *to.add(x) = P::mean(*to.add(x), *from.add(x));
                }
            } else if P::NARROW {
                if W == 16 {
                    H::Bytes::read::<false>(to.cast()).mean(H::Bytes::read::<false>(from.cast())).write::<false>(to.cast());
                } else {
                    H::Bytes::read::<true>(to.cast()).mean(H::Bytes::read::<true>(from.cast())).write::<true>(to.cast());
                }
            } else if W == V::N {
                V::read_dots(to).mean(V::read_dots(from)).write_dots(to);
            } else {
                for x in (0..W).step_by(8) {
                    H::read_dots(to.add(x)).mean(H::read_dots(from.add(x))).write_dots(to.add(x));
                }
            }
        }
    }
}

/// # Safety
/// Like `copy`, with `w` samples: 2, 4, 8 or 16.
#[inline(always)]
unsafe fn copy_any<P: Pixel, V: Lanes, H: Lanes, const MEAN: bool>(dst: *mut P, dstride: usize, src: *const P, sstride: usize, (w, h): (usize, usize)) {
    // SAFETY: promised by the caller.
    unsafe {
        match w {
            16 => copy::<P, V, H, 16, MEAN>(dst, dstride, src, sstride, h),
            8 => copy::<P, V, H, 8, MEAN>(dst, dstride, src, sstride, h),
            4 => copy::<P, V, H, 4, MEAN>(dst, dstride, src, sstride, h),
            _ => copy::<P, V, H, 2, MEAN>(dst, dstride, src, sstride, h),
        }
    }
}

/// `luma` for a block where everything around it is in the picture, with pointers instead
/// of bounds to check. `W` is the width, and `MEAN` is like `mean`.
pub struct LumaNear<P, const W: usize, const MEAN: bool> {
    pub dst: *mut P,
    pub dstride: usize,
    pub src: *const P,
    pub sstride: usize,
    pub h: usize,
    pub frac: (usize, usize),
    pub max: i32,
}

/// # Safety
/// The processor must support `Y`. The block must be writable, and the source readable from
/// two samples before to three after in the directions that have a fraction, and at least
/// eight samples wide beyond that.
#[inline(always)]
pub unsafe fn luma_near<Y: Way, P: Pixel, const W: usize, const MEAN: bool>(block: LumaNear<P, W, MEAN>) {
    // SAFETY: promised by the caller.
    unsafe { Y::call(block) }
}

impl<P: Pixel, const W: usize, const MEAN: bool> Work for LumaNear<P, W, MEAN> {
    type Out = ();

    fn plain(self) {
        let Self { dstride, sstride, h, .. } = self;
        // SAFETY: the one that made the block has promised that this much can be read and
        // written.
        let (across, down) = (usize::from(self.frac.0 != 0), usize::from(self.frac.1 != 0));
        let at = 2 * down * sstride + 2 * across;
        let (dst, src) = unsafe {
            let src = std::slice::from_raw_parts(self.src.sub(at), (h - 1 + 5 * down) * sstride + W + 5 * across);
            (std::slice::from_raw_parts_mut(self.dst, (h - 1) * dstride + W), src)
        };
        Luma { dst, dstride, src, at, sstride, size: (W, h), frac: self.frac, max: self.max, mean: MEAN }.plain()
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { dst, dstride, src, sstride, h, frac, max } = self;
        // SAFETY: promised by the caller.
        unsafe {
            if frac == (0, 0) {
                copy::<P, V, H, W, MEAN>(dst, dstride, src, sstride, h);
            } else if W == V::N {
                luma_lanes::<P, V, false, MEAN>(dst, dstride, src, sstride, h, frac, max);
            } else if W == 4 {
                luma_lanes::<P, H, true, MEAN>(dst, dstride, src, sstride, h, frac, max);
            } else {
                for x in (0..W).step_by(8) {
                    luma_lanes::<P, H, false, MEAN>(dst.add(x), dstride, src.add(x), sstride, h, frac, max);
                }
            }
        }
    }
}

/// Luma for a block: the sample at (`fx`, `fy`) quarters from `src[at]`
/// (table 8-12). Around the block there must be two samples before and three after in
/// the directions that have a fraction. With `mean` the answer is the average with
/// what is already in `dst` (8-273).
///
/// # Safety
/// The processor must support `Y`.
#[allow(clippy::too_many_arguments)]
#[inline(always)]
pub unsafe fn luma<Y: Way, P: Pixel>(dst: &mut [P], dstride: usize, src: &[P], at: usize, sstride: usize, size: (usize, usize), frac: (usize, usize), max: i32, mean: bool) {
    // SAFETY: promised by the caller.
    unsafe { Y::go(Luma { dst, dstride, src, at, sstride, size, frac, max, mean }) }
}

struct Luma<'a, P> {
    dst: &'a mut [P],
    dstride: usize,
    src: &'a [P],
    at: usize,
    sstride: usize,
    size: (usize, usize),
    frac: (usize, usize),
    max: i32,
    mean: bool,
}

impl<P: Pixel> Work for Luma<'_, P> {
    type Out = ();

    fn plain(self) {
        if self.mean {
            let mut other = [P::default(); 256];
            luma_plain(&mut other, 16, self.src, self.at, self.sstride, self.size, self.frac, self.max);
            return average_plain(self.dst, self.dstride, &other, 16, self.size);
        }
        luma_plain(self.dst, self.dstride, self.src, self.at, self.sstride, self.size, self.frac, self.max);
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let ((w, h), (fx, fy)) = (self.size, self.frac);
        let (dstride, sstride) = (self.dstride, self.sstride);
        assert!(matches!(w, 4 | 8 | 16) && (1..=16).contains(&h) && fx < 4 && fy < 4);
        assert!((h - 1) * dstride + w <= self.dst.len());
        if (fx, fy) == (0, 0) {
            assert!(self.at + (h - 1) * sstride + w <= self.src.len());
            // SAFETY: the bounds are checked.
            return unsafe {
                let (dst, src) = (self.dst.as_mut_ptr(), self.src.as_ptr().add(self.at));
                if self.mean { copy_any::<P, V, H, true>(dst, dstride, src, sstride, (w, h)) } else { copy_any::<P, V, H, false>(dst, dstride, src, sstride, (w, h)) }
            };
        }
        // What is read, with a width of eight samples also for a block of four.
        let (across, down) = (usize::from(fx != 0), usize::from(fy != 0));
        let first = self.at.checked_sub(2 * across + 2 * down * sstride);
        let end = self.at + (h - 1 + 3 * down) * sstride + w.max(8) + 3 * across;
        if first.is_none() || end > self.src.len() {
            return self.plain();
        }
        // SAFETY: the processor is promised by the caller, and the bounds are
        // checked above.
        unsafe {
            let (dst, src) = (self.dst.as_mut_ptr(), self.src.as_ptr().add(self.at));
            macro_rules! go {
                ($mean:literal) => {
                    if w == V::N {
                        luma_lanes::<P, V, false, $mean>(dst, dstride, src, sstride, h, (fx, fy), self.max);
                    } else if w == 4 {
                        luma_lanes::<P, H, true, $mean>(dst, dstride, src, sstride, h, (fx, fy), self.max);
                    } else {
                        for x in (0..w).step_by(8) {
                            luma_lanes::<P, H, false, $mean>(dst.add(x), dstride, src.add(x), sstride, h, (fx, fy), self.max);
                        }
                    }
                };
            }
            if self.mean { go!(true) } else { go!(false) }
        }
    }
}

/// The filter with six taps over registers. With more than eight bits it wraps around.
#[inline(always)]
fn six_lanes<L: Lanes>(r: [L; 6]) -> L {
    r[0].plus(r[5]).plus(r[2].plus(r[3]).times(L::all(20))).minus(r[1].plus(r[4]).times(L::all(5)))
}

/// b1: the filter along the row, where the third of the six samples is `at`.
///
/// # Safety
/// `L::N` + 5 samples must be readable, from two before `at`.
#[inline(always)]
unsafe fn six_at<P: Pixel, L: Lanes>(at: *const P) -> L {
    // SAFETY: promised by the caller.
    unsafe {
        let from = at.sub(2);
        if P::NARROW {
            return L::six_beside(from.cast());
        }
        six_lanes([
            L::read_dots(from),
            L::read_dots(from.add(1)),
            L::read_dots(from.add(2)),
            L::read_dots(from.add(3)),
            L::read_dots(from.add(4)),
            L::read_dots(from.add(5)),
        ])
    }
}

/// Clip1.
#[inline(always)]
fn clip_lanes<L: Lanes>(v: L, max: i32) -> L {
    v.within(L::all(0), L::all(max as i16))
}

/// How much is subtracted from the sums in the filter when the samples have more than eight
/// bits: without it they reach 43,000.
const fn lift<P: Pixel>() -> i16 {
    if P::NARROW { 0 } else { 1 << 14 }
}

/// Clip1((v + 16) >> 5). Bytes are clipped only when they are written.
#[inline(always)]
fn round_lanes<P: Pixel, L: Lanes>(v: L, max: i32) -> L {
    if P::NARROW {
        return v.round5();
    }
    let v = v.plus(L::all(16i16.wrapping_sub(lift::<P>()))).down::<5>();
    clip_lanes(v.plus(L::all(lift::<P>() >> 5)), max)
}

/// Average of two predictions that are not yet clipped to bytes.
#[inline(always)]
fn both_lanes<P: Pixel, L: Lanes>(a: L, b: L, max: i32) -> L {
    if P::NARROW { clip_lanes(a, max).mean(clip_lanes(b, max)) } else { a.mean(b) }
}

/// j from six rows of b1 with `lift` subtracted (8-245 and 8-247).
#[inline(always)]
fn centre_lanes<P: Pixel, L: Lanes>(r: &[L; 6], max: i32) -> L {
    if P::NARROW {
        // With a, b and c for the outer, middle and inner pairs the sum is
        // a - 5b + 20c = ((a - b) / 4 - b + c) * 4 + 16c, so the number divided by
        // sixteen and rounded down can be computed without leaving sixteen bits.
        // Only the step where c is added can become too large, 33,150, and then
        // the answer ends up above 255 also when it has saturated.
        let (a, b, c) = (r[0].plus(r[5]), r[1].plus(r[4]), r[2].plus(r[3]));
        let sum = a.minus(b).down::<2>().minus(b).plus_full(c).down::<2>().plus(c);
        return sum.plus(L::all(32)).down::<6>();
    }
    let (start, ends, centre) = (L::long(512 + 32 * i32::from(lift::<P>())), L::factors(1, -5), L::factors(20, 20));
    let sum = L::gather(L::gather(start, L::couple(r[0], r[1]), ends), L::couple(r[5], r[4]), ends);
    clip_lanes(L::close(L::gather(sum, L::couple(r[2], r[3]), centre), 10), max)
}

/// `L::N` columns of a block, or four with `FOUR`. With `MEAN` the
/// average with what is there is taken.
/// No closures here: the compiler does not inline them, and
/// then they do not get the processor's instructions.
///
/// # Safety
/// The processor must support `L`. Around the block two samples before and three after must be
/// readable in the directions that have a fraction, and the block writable.
#[inline(always)]
unsafe fn luma_lanes<P: Pixel, L: Lanes, const FOUR: bool, const MEAN: bool>(
    dst: *mut P,
    dstride: usize,
    src: *const P,
    sstride: usize,
    h: usize,
    (fx, fy): (usize, usize),
    max: i32,
) {
    // SAFETY: promised by the caller.
    unsafe {
        macro_rules! put {
            ($y:expr, $v:expr) => {{
                let (to, v) = (dst.add($y * dstride), $v);
                match (FOUR, MEAN) {
                    (true, true) => clip_lanes(v, max).mean(L::read_four(to)).write_four(to),
                    (true, false) => v.write_four(to),
                    (false, true) => v.write_mean(to, to),
                    (false, false) => v.write_dots(to),
                }
            }};
        }
        macro_rules! put_mean {
            ($y:expr, $v:expr, $with:expr) => {{
                let (to, v, with) = (dst.add($y * dstride), $v, $with);
                match (FOUR, MEAN) {
                    (true, true) => clip_lanes(v, max).mean(L::read_dots(with)).mean(L::read_four(to)).write_four(to),
                    (true, false) => clip_lanes(v, max).mean(L::read_dots(with)).write_four(to),
                    (false, true) => v.write_means(with, to),
                    (false, false) => v.write_mean(with, to),
                }
            }};
        }
        // The rows for the vertical filter from column `at`: five are read
        // and the sixth is coming.
        macro_rules! above {
            ($at:expr) => {{
                let from = $at.sub(2 * sstride);
                [
                    L::all(0),
                    L::read_dots(from),
                    L::read_dots(from.add(sstride)),
                    L::read_dots(from.add(2 * sstride)),
                    L::read_dots(from.add(3 * sstride)),
                    L::read_dots(from.add(4 * sstride)),
                ]
            }};
        }
        macro_rules! next {
            ($rows:ident, $at:expr, $y:expr) => {{
                $rows = [$rows[1], $rows[2], $rows[3], $rows[4], $rows[5], L::read_dots($at.add(($y + 3) * sstride))];
                round_lanes::<P, L>(six_lanes($rows), max)
            }};
        }
        match (fx, fy) {
            (2, 0) => {
                for y in 0..h {
                    put!(y, round_lanes::<P, L>(six_at(src.add(y * sstride)), max));
                }
            }
            (_, 0) => {
                // a and c: average with G or H.
                for y in 0..h {
                    let row = src.add(y * sstride);
                    put_mean!(y, round_lanes::<P, L>(six_at(row), max), row.add(fx / 2));
                }
            }
            (0, 2) => {
                let mut rows: [L; 6] = above!(src);
                for y in 0..h {
                    put!(y, next!(rows, src, y));
                }
            }
            (0, _) => {
                // d and n: average with G or M.
                let mut rows: [L; 6] = above!(src);
                for y in 0..h {
                    put_mean!(y, next!(rows, src, y), src.add((y + fy / 2) * sstride));
                }
            }
            (1 | 3, 1 | 3) => {
                // e, g, p and r: average of b or s and h or m.
                let column = src.add(fx / 2);
                let mut rows: [L; 6] = above!(column);
                for y in 0..h {
                    let b = round_lanes::<P, L>(six_at(src.add((y + fy / 2) * sstride)), max);
                    put!(y, both_lanes::<P, L>(b, next!(rows, column, y), max));
                }
            }
            _ => {
                // The center j, alone or as an average with b, s, h or m.
                let lifted = L::all(lift::<P>());
                let mut middle = [L::all(0); 21];
                for (i, out) in middle.iter_mut().enumerate().take(h + 5) {
                    *out = six_at::<P, L>(src.add(i * sstride).sub(2 * sstride)).minus(lifted);
                }
                let rows_at = middle.as_ptr();
                // SAFETY: `y` is below `h`, so the six rows are computed above.
                macro_rules! centre {
                    ($y:expr) => {
                        centre_lanes::<P, L>(&*rows_at.add($y).cast::<[L; 6]>(), max)
                    };
                }
                match (fx, fy) {
                    (2, 2) => {
                        for y in 0..h {
                            put!(y, centre!(y));
                        }
                    }
                    (2, _) => {
                        // f and q: with b on this row or s on the next.
                        for y in 0..h {
                            let b = round_lanes::<P, L>(middle[y + 2 + fy / 2].plus(lifted), max);
                            put!(y, both_lanes::<P, L>(centre!(y), b, max));
                        }
                    }
                    _ => {
                        // i and k: with h in this column or m in the next.
                        let column = src.add(fx / 2);
                        let mut rows: [L; 6] = above!(column);
                        for y in 0..h {
                            put!(y, both_lanes::<P, L>(centre!(y), next!(rows, column, y), max));
                        }
                    }
                }
            }
        }
    }
}

/// The same, one sample at a time.
#[allow(clippy::too_many_arguments)]
pub fn luma_plain<P: Pixel>(
    dst: &mut [P],
    dstride: usize,
    src: &[P],
    at: usize,
    sstride: usize,
    (w, h): (usize, usize),
    (fx, fy): (usize, usize),
    max: i32,
) {
    let round = |value: i32| ((value + 16) >> 5).clamp(0, max);
    let mut line = [0i32; 16];
    let mut other = [0i32; 16];
    let (line, other) = (&mut line[..w], &mut other[..w]);
    match (fx, fy) {
        (0, 0) => {
            for y in 0..h {
                dst[y * dstride..][..w].copy_from_slice(&src[at + y * sstride..][..w]);
            }
        }
        (_, 0) => {
            // b, and a or c as an average with G or H.
            for y in 0..h {
                let row = at + y * sstride;
                across(src, row, line);
                let out = &mut dst[y * dstride..][..w];
                match fx {
                    2 => out.iter_mut().zip(&*line).for_each(|(o, &b)| *o = P::put(round(b))),
                    _ => {
                        let whole = &src[row + fx / 2..][..w];
                        for ((o, &b), g) in out.iter_mut().zip(&*line).zip(whole) {
                            *o = P::put((round(b) + g.get() + 1) >> 1);
                        }
                    }
                }
            }
        }
        (0, _) => {
            // h, and d or n as an average with G or M.
            for y in 0..h {
                let row = at + y * sstride;
                down(src, row, sstride, line);
                let out = &mut dst[y * dstride..][..w];
                match fy {
                    2 => out.iter_mut().zip(&*line).for_each(|(o, &v)| *o = P::put(round(v))),
                    _ => {
                        let whole = &src[row + (fy / 2) * sstride..][..w];
                        for ((o, &v), g) in out.iter_mut().zip(&*line).zip(whole) {
                            *o = P::put((round(v) + g.get() + 1) >> 1);
                        }
                    }
                }
            }
        }
        (1 | 3, 1 | 3) => {
            // e, g, p and r: average of b or s and h or m.
            for y in 0..h {
                let row = at + y * sstride;
                across(src, row + (fy / 2) * sstride, line);
                down(src, row + fx / 2, sstride, other);
                let out = &mut dst[y * dstride..][..w];
                for ((o, &b), &v) in out.iter_mut().zip(&*line).zip(&*other) {
                    *o = P::put((round(b) + round(v) + 1) >> 1);
                }
            }
        }
        _ => {
            // The center j, alone or as an average with b, s, h or m.
            let mut mid = [0i32; 21 * 16];
            for (i, out) in mid.chunks_exact_mut(w).take(h + 5).enumerate() {
                across(src, at + i * sstride - 2 * sstride, out);
            }
            for y in 0..h {
                let rows: [&[i32]; 6] = std::array::from_fn(|i| &mid[(y + i) * w..][..w]);
                for (x, value) in line.iter_mut().enumerate() {
                    let j = six(rows[0][x], rows[1][x], rows[2][x], rows[3][x], rows[4][x], rows[5][x]);
                    *value = ((j + 512) >> 10).clamp(0, max);
                }
                let out = &mut dst[y * dstride..][..w];
                match (fx, fy) {
                    (2, 2) => out.iter_mut().zip(&*line).for_each(|(o, &j)| *o = P::put(j)),
                    (2, _) => {
                        // f and q: with b on this row or s on the next.
                        let beside = rows[2 + fy / 2];
                        for ((o, &j), &b) in out.iter_mut().zip(&*line).zip(beside) {
                            *o = P::put((j + round(b) + 1) >> 1);
                        }
                    }
                    _ => {
                        // i and k: with h in this column or m in the next.
                        down(src, at + y * sstride + fx / 2, sstride, other);
                        for ((o, &j), &v) in out.iter_mut().zip(&*line).zip(&*other) {
                            *o = P::put((j + round(v) + 1) >> 1);
                        }
                    }
                }
            }
        }
    }
}

/// Chroma for a block (8-270) in Cb and Cr at once, with `fx` and `fy` in
/// eighths: they have the same vector, and fit next to each other in wide
/// registers. To the right of and below the block there must be one sample when the fraction
/// is not 0. `mean` is as for `luma`.
///
/// # Safety
/// The processor must support `Y`.
#[allow(clippy::too_many_arguments)]
#[inline(always)]
pub unsafe fn chroma<Y: Way, P: Pixel>(
    dst: [&mut [P]; 2],
    dstride: usize,
    src: [&[P]; 2],
    at: [usize; 2],
    sstride: [usize; 2],
    size: (usize, usize),
    frac: (usize, usize),
    mean: bool,
) {
    // SAFETY: promised by the caller.
    unsafe { Y::go(Chroma { dst, dstride, src, at, sstride, size, frac, mean }) }
}

/// `luma` for a caller that has not already chosen a path.
pub fn luma_one<P: Pixel>(dst: &mut [P], dstride: usize, src: &[P], at: usize, sstride: usize, size: (usize, usize), frac: (usize, usize), max: i32) {
    Path::chosen().run(Luma { dst, dstride, src, at, sstride, size, frac, max, mean: false });
}

/// The same for one plane, for a caller that has not already chosen a path.
pub fn chroma_one<P: Pixel>(dst: &mut [P], dstride: usize, src: &[P], at: usize, sstride: usize, size: (usize, usize), frac: (usize, usize)) {
    Path::chosen().run(Chroma { dst: [dst], dstride, src: [src], at: [at], sstride: [sstride], size, frac, mean: false });
}

struct Chroma<'a, P, const M: usize> {
    dst: [&'a mut [P]; M],
    dstride: usize,
    src: [&'a [P]; M],
    at: [usize; M],
    sstride: [usize; M],
    size: (usize, usize),
    frac: (usize, usize),
    mean: bool,
}

impl<P: Pixel, const M: usize> Work for Chroma<'_, P, M> {
    type Out = ();

    fn plain(self) {
        for (i, dst) in self.dst.into_iter().enumerate() {
            if self.mean {
                let mut other = [P::default(); 128];
                chroma_plain(&mut other, 8, self.src[i], self.at[i], self.sstride[i], self.size, self.frac);
                average_plain(dst, self.dstride, &other, 8, self.size);
                continue;
            }
            chroma_plain(dst, self.dstride, self.src[i], self.at[i], self.sstride[i], self.size, self.frac);
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(mut self) {
        let ((w, h), (fx, fy)) = (self.size, self.frac);
        assert!(matches!(w, 2 | 4 | 8) && h >= 1 && fx < 8 && fy < 8);
        if (fx, fy) == (0, 0) {
            for i in 0..M {
                assert!((h - 1) * self.dstride + w <= self.dst[i].len() && self.at[i] + (h - 1) * self.sstride[i] + w <= self.src[i].len());
                // SAFETY: the bounds are checked.
                unsafe {
                    let (dst, src) = (self.dst[i].as_mut_ptr(), self.src[i].as_ptr().add(self.at[i]));
                    if self.mean {
                        copy_any::<P, V, H, true>(dst, self.dstride, src, self.sstride[i], (w, h));
                    } else {
                        copy_any::<P, V, H, false>(dst, self.dstride, src, self.sstride[i], (w, h));
                    }
                }
            }
            return;
        }
        if w == 2 {
            return self.plain();
        }
        // What is read is eight wide also for a block of four.
        let (right, below) = (usize::from(fx != 0), usize::from(fy != 0));
        for i in 0..M {
            assert!((h - 1) * self.dstride + w <= self.dst[i].len());
            if self.at[i] + (h - 1 + below) * self.sstride[i] + 8 + right > self.src[i].len() {
                return self.plain();
            }
        }
        // SAFETY: the processor is promised by the caller, and the bounds are
        // checked above.
        unsafe {
            let part = |i: usize, dst: &mut [&mut [P]; M]| (dst[i].as_mut_ptr(), self.src[i].as_ptr().add(self.at[i]), self.sstride[i]);
            if M == 2 && V::N == 16 && w == 8 {
                let (a, b) = (part(0, &mut self.dst), part(1, &mut self.dst));
                chroma_lanes::<P, V, false, false>([a.0, b.0], self.dstride, [a.1, b.1], [a.2, b.2], h, (fx, fy), self.mean);
            } else {
                for i in 0..M {
                    let (dst, src, sstride) = part(i, &mut self.dst);
                    if w == 8 {
                        chroma_lanes::<P, H, false, false>([dst; 2], self.dstride, [src; 2], [sstride; 2], h, (fx, fy), self.mean);
                    } else {
                        chroma_lanes::<P, H, true, false>([dst; 2], self.dstride, [src; 2], [sstride; 2], h, (fx, fy), self.mean);
                    }
                }
            }
        }
    }
}

/// `chroma` for a block where everything around it is in the picture, with pointers.
pub struct ChromaNear<P, const MEAN: bool> {
    pub dst: [*mut P; 2],
    pub dstride: usize,
    pub src: [*const P; 2],
    pub sstride: usize,
    pub size: (usize, usize),
    pub frac: (usize, usize),
}

/// # Safety
/// The processor must support `Y`. The blocks must be writable, and the source readable: with
/// one more row when there is a vertical fraction, and sixteen samples wide when
/// there is a horizontal one, otherwise eight.
#[inline(always)]
pub unsafe fn chroma_near<Y: Way, P: Pixel, const MEAN: bool>(block: ChromaNear<P, MEAN>) {
    // SAFETY: promised by the caller.
    unsafe { Y::call(block) }
}

impl<P: Pixel, const MEAN: bool> Work for ChromaNear<P, MEAN> {
    type Out = ();

    fn plain(self) {
        let Self { dstride, sstride, size: (w, h), frac, .. } = self;
        let length = (h - 1 + usize::from(frac.1 != 0)) * sstride + w + usize::from(frac.0 != 0);
        for plane in 0..2 {
            // SAFETY: the one that made the block has promised that this much can be read
            // and written.
            let (dst, src) = unsafe {
                (std::slice::from_raw_parts_mut(self.dst[plane], (h - 1) * dstride + w), std::slice::from_raw_parts(self.src[plane], length))
            };
            Chroma { dst: [dst], dstride, src: [src], at: [0], sstride: [sstride], size: (w, h), frac, mean: MEAN }.plain();
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { dst, dstride, src, sstride, size: (w, h), frac } = self;
        // SAFETY: promised by the caller.
        unsafe {
            if frac == (0, 0) {
                for plane in 0..2 {
                    copy_any::<P, V, H, MEAN>(dst[plane], dstride, src[plane], sstride, (w, h));
                }
            } else if w == 2 {
                self.plain();
            } else if V::N == 16 && w == 8 {
                chroma_lanes::<P, V, false, true>(dst, dstride, src, [sstride; 2], h, frac, MEAN);
            } else {
                for plane in 0..2 {
                    let (dst, src) = ([dst[plane]; 2], [src[plane]; 2]);
                    if w == 8 {
                        chroma_lanes::<P, H, false, true>(dst, dstride, src, [sstride; 2], h, frac, MEAN);
                    } else {
                        chroma_lanes::<P, H, true, true>(dst, dstride, src, [sstride; 2], h, frac, MEAN);
                    }
                }
            }
        }
    }
}

/// Eight columns from one plane, or from two when the register has sixteen numbers.
/// With `FOUR` only the first four are written, and with `NEAR` sixteen samples may be read.
///
/// # Safety
/// The processor must support `L`. Eight samples, and one to the right and one row below
/// when the fraction is not zero, must be readable and the block writable.
#[inline(always)]
unsafe fn chroma_lanes<P: Pixel, L: Lanes, const FOUR: bool, const NEAR: bool>(
    dst: [*mut P; 2],
    dstride: usize,
    src: [*const P; 2],
    sstride: [usize; 2],
    h: usize,
    (fx, fy): (usize, usize),
    mean: bool,
) {
    let (near_x, far_x) = (L::all(8 - fx as i16), L::all(fx as i16));
    let both_x = L::byte_factors(8 - fx as i8, fx as i8);
    let (near_y, far_y) = (L::all(8 - fy as i16), L::all(fy as i16));
    // SAFETY: promised by the caller.
    unsafe {
        macro_rules! read {
            ($y:expr, $x:expr) => {
                L::read_two([src[0].add($y * sstride[0] + $x), src[1].add($y * sstride[1] + $x)])
            };
        }
        macro_rules! put {
            ($y:expr, $v:expr) => {{
                let (y, mut v) = ($y, $v);
                if mean {
                    let to = [dst[0].add(y * dstride).cast_const(), dst[1].add(y * dstride).cast_const()];
                    v = v.mean(if FOUR { L::read_four(to[0]) } else { L::read_two(to) });
                }
                if FOUR { v.write_four(dst[0].add(y * dstride)) } else { v.write_two([dst[0].add(y * dstride), dst[1].add(y * dstride)]) }
            }};
        }
        macro_rules! across {
            ($y:expr) => {
                if NEAR && P::NARROW {
                    L::beside_two([src[0].add($y * sstride[0]).cast(), src[1].add($y * sstride[1]).cast()], both_x)
                } else {
                    read!($y, 0).times(near_x).plus(read!($y, 1).times(far_x))
                }
            };
        }
        if fy == 0 {
            // The vertical weight is 8: (8 * v + 32) >> 6.
            for y in 0..h {
                put!(y, across!(y).plus(L::all(4)).down::<3>());
            }
        } else if fx == 0 {
            let mut upper = read!(0, 0);
            for y in 0..h {
                let lower = read!(y + 1, 0);
                put!(y, upper.times(near_y).plus(lower.times(far_y)).plus(L::all(4)).down::<3>());
                upper = lower;
            }
        } else {
            let mut upper = across!(0);
            for y in 0..h {
                let lower = across!(y + 1);
                // Reaches 65,504 with ten bits, and is therefore shifted unsigned.
                put!(y, upper.times(near_y).plus(lower.times(far_y)).plus(L::all(32)).fall(6));
                upper = lower;
            }
        }
    }
}

/// The same, one sample at a time.
pub fn chroma_plain<P: Pixel>(
    dst: &mut [P],
    dstride: usize,
    src: &[P],
    at: usize,
    sstride: usize,
    (w, h): (usize, usize),
    (fx, fy): (usize, usize),
) {
    let (fx, fy) = (fx as i32, fy as i32);
    let (a, b, c, d) = ((8 - fx) * (8 - fy), fx * (8 - fy), (8 - fx) * fy, fx * fy);
    for y in 0..h {
        let row = at + y * sstride;
        let out = &mut dst[y * dstride..][..w];
        if d != 0 {
            let (upper, lower) = (&src[row..][..w + 1], &src[row + sstride..][..w + 1]);
            for (x, o) in out.iter_mut().enumerate() {
                let sum = a * upper[x].get() + b * upper[x + 1].get() + c * lower[x].get() + d * lower[x + 1].get();
                *o = P::put((sum + 32) >> 6);
            }
        } else if b != 0 {
            let upper = &src[row..][..w + 1];
            for (x, o) in out.iter_mut().enumerate() {
                *o = P::put((a * upper[x].get() + b * upper[x + 1].get() + 32) >> 6);
            }
        } else if c != 0 {
            let (upper, lower) = (&src[row..][..w], &src[row + sstride..][..w]);
            for (x, o) in out.iter_mut().enumerate() {
                *o = P::put((a * upper[x].get() + c * lower[x].get() + 32) >> 6);
            }
        } else {
            out.copy_from_slice(&src[row..][..w]);
        }
    }
}

/// Average of two predictions (8-273). The second one is in `other`.
fn average_plain<P: Pixel>(dst: &mut [P], dstride: usize, other: &[P], ostride: usize, (w, h): (usize, usize)) {
    for y in 0..h {
        let out = &mut dst[y * dstride..][..w];
        for (o, &v) in out.iter_mut().zip(&other[y * ostride..][..w]) {
            *o = P::mean(*o, v);
        }
    }
}

/// Weight and offset for one prediction (8-274).
///
/// # Safety
/// The processor must support `Y`.
#[inline(always)]
pub unsafe fn weigh<Y: Way, P: Pixel>(dst: &mut [P], dstride: usize, size: (usize, usize), log_wd: u32, weight: i32, offset: i32, max: i32) {
    let round = if log_wd >= 1 { 1 << (log_wd - 1) } else { 0 };
    // SAFETY: promised by the caller.
    unsafe { Y::go(Weigh { dst, dstride, other: None, size, round, shift: log_wd, weights: (weight, 0), offset, max }) }
}

/// Two predictions with a weight each (8-276). `offset` is already
/// (o0 + o1 + 1) >> 1.
///
/// # Safety
/// The processor must support `Y`.
#[allow(clippy::too_many_arguments)]
#[inline(always)]
pub unsafe fn weigh_two<Y: Way, P: Pixel>(
    dst: &mut [P],
    dstride: usize,
    other: &[P],
    ostride: usize,
    size: (usize, usize),
    log_wd: u32,
    weights: (i32, i32),
    offset: i32,
    max: i32,
) {
    // SAFETY: promised by the caller.
    unsafe { Y::go(Weigh { dst, dstride, other: Some((other, ostride)), size, round: 1 << log_wd, shift: log_wd + 1, weights, offset, max }) }
}

/// ((a * weight + b * weight + round) >> shift) + offset, clipped.
struct Weigh<'a, P> {
    dst: &'a mut [P],
    dstride: usize,
    other: Option<(&'a [P], usize)>,
    size: (usize, usize),
    round: i32,
    shift: u32,
    weights: (i32, i32),
    offset: i32,
    max: i32,
}

impl<P: Pixel> Work for Weigh<'_, P> {
    type Out = ();

    fn plain(self) {
        for y in 0..self.size.1 {
            let out = &mut self.dst[y * self.dstride..][..self.size.0];
            for (x, o) in out.iter_mut().enumerate() {
                let second = self.other.map_or(0, |(other, stride)| other[y * stride + x].get());
                let sum = o.get() * self.weights.0 + second * self.weights.1 + self.round;
                *o = P::clip((sum >> self.shift) + self.offset, self.max);
            }
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let (w, h) = self.size;
        // The weights always fit in a byte, or are 128.
        assert!(h >= 1 && (h - 1) * self.dstride + w <= self.dst.len() && [self.weights.0, self.weights.1].iter().all(|w| w.abs() <= 1024));
        // Blocks of two and four are read eight wide, if possible.
        let reach = w.max(8);
        let (other, ostride) = self.other.unwrap_or((&[], 0));
        let room = |len: usize, stride: usize| (h - 1) * stride + reach <= len;
        if w < 4 || !w.is_multiple_of(4) || !room(self.dst.len(), self.dstride) || (self.other.is_some() && !room(other.len(), ostride)) {
            return self.plain();
        }
        // Implicit weights sum to 64 and have nothing to add. Then
        // sixteen bits are enough, if both also fit in a byte.
        let bytes = P::NARROW && w >= 8 && self.other.is_some() && (self.shift, self.round, self.offset) == (6, 32, 0) && self.weights.0 + self.weights.1 == 64;
        if bytes && self.weights.0.max(self.weights.1) < 128 {
            // SAFETY: as below. (v * 512 + 2^14) >> 15 is (v + 32) >> 6.
            unsafe {
                let (by, scale) = (H::byte_factors(self.weights.0 as i8, self.weights.1 as i8), H::all(512));
                for y in 0..h {
                    let dst = self.dst.as_mut_ptr().add(y * self.dstride);
                    let other = other.as_ptr().add(y * ostride);
                    if w == 16 {
                        let [a, b] = H::mix_bytes(dst.cast(), other.cast(), by);
                        H::write_bytes([a.scale(scale), b.scale(scale)], dst.cast());
                    } else {
                        H::mix_half(dst.cast(), other.cast(), by).scale(scale).write_dots(dst);
                    }
                }
            }
            return;
        }
        // SAFETY: the processor is promised by the caller, and the bounds are
        // checked above.
        unsafe {
            for y in 0..h {
                let dst = self.dst.as_mut_ptr().add(y * self.dstride);
                let other = if self.other.is_some() { other.as_ptr().add(y * ostride) } else { std::ptr::null() };
                if w == V::N {
                    self.lanes::<V>(dst, other).write_dots(dst);
                } else if w == 4 {
                    self.lanes::<H>(dst, other).write_four(dst);
                } else {
                    for x in (0..w).step_by(8) {
                        self.lanes::<H>(dst.add(x), if other.is_null() { other } else { other.add(x) }).write_dots(dst.add(x));
                    }
                }
            }
        }
    }
}

impl<P: Pixel> Weigh<'_, P> {
    /// # Safety
    /// The processor must support `L`, and `L::N` samples be readable. `b` may be
    /// null when there is only one prediction.
    #[inline(always)]
    unsafe fn lanes<L: Lanes>(&self, a: *const P, b: *const P) -> L {
        // SAFETY: promised by the caller.
        let (a, b) = unsafe { (L::read_dots(a), if b.is_null() { L::all(0) } else { L::read_dots(b) }) };
        let by = L::factors(self.weights.0 as i16, self.weights.1 as i16);
        let v = L::close(L::gather(L::long(self.round), L::couple(a, b), by), self.shift);
        v.plus_full(L::all(self.offset as i16)).within(L::all(0), L::all(self.max as i16))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::lanes::Simple;

    /// Every sample by itself, straight from 8-241 to 8-261.
    fn reference(src: &[u8], at: usize, stride: usize, fx: usize, fy: usize) -> u8 {
        let s = |dx: i32, dy: i32| i32::from(src[(at as i32 + dy * stride as i32 + dx) as usize]);
        let clip = |v: i32| v.clamp(0, 255);
        let b1 = |dx: i32, dy: i32| six(s(dx - 2, dy), s(dx - 1, dy), s(dx, dy), s(dx + 1, dy), s(dx + 2, dy), s(dx + 3, dy));
        let h1 = |dx: i32, dy: i32| six(s(dx, dy - 2), s(dx, dy - 1), s(dx, dy), s(dx, dy + 1), s(dx, dy + 2), s(dx, dy + 3));
        let (g, hh, m) = (s(0, 0), s(1, 0), s(0, 1));
        let b = clip((b1(0, 0) + 16) >> 5);
        let h = clip((h1(0, 0) + 16) >> 5);
        let s_ = clip((b1(0, 1) + 16) >> 5);
        let m_ = clip((h1(1, 0) + 16) >> 5);
        // j from the vertical intermediate values, the second way in 8-245.
        let j = clip((six(h1(-2, 0), h1(-1, 0), h1(0, 0), h1(1, 0), h1(2, 0), h1(3, 0)) + 512) >> 10);
        let avg = |a: i32, b: i32| (a + b + 1) >> 1;
        (match (fx, fy) {
            (0, 0) => g,
            (0, 1) => avg(g, h),
            (0, 2) => h,
            (0, 3) => avg(m, h),
            (1, 0) => avg(g, b),
            (1, 1) => avg(b, h),
            (1, 2) => avg(h, j),
            (1, 3) => avg(h, s_),
            (2, 0) => b,
            (2, 1) => avg(b, j),
            (2, 2) => j,
            (2, 3) => avg(j, s_),
            (3, 0) => avg(hh, b),
            (3, 1) => avg(b, m_),
            (3, 2) => avg(j, m_),
            _ => avg(m_, s_),
        }) as u8
    }

    fn noise(seed: &mut u32) -> u8 {
        *seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        (*seed >> 24) as u8
    }

    #[test]
    fn alla_sexton_lagen_mot_formlerna() {
        let mut seed = 7;
        let stride = 40;
        let src: Vec<u8> = (0..stride * 40).map(|_| noise(&mut seed)).collect();
        let wide: Vec<u16> = src.iter().map(|&p| u16::from(p)).collect();
        let at = 10 * stride + 10;
        for (w, h) in [(16, 16), (8, 16), (4, 4), (4, 8), (16, 8)] {
            for fy in 0..4 {
                for fx in 0..4 {
                    let mut dst = vec![0u8; 16 * 16];
                    // SAFETY: the plain version works everywhere, here and below.
                    unsafe { luma::<Simple, _>(&mut dst, 16, &src, at, stride, (w, h), (fx, fy), 255, false) };
                    let mut wide_dst = vec![0u16; 16 * 16];
                    unsafe { luma::<Simple, _>(&mut wide_dst, 16, &wide, at, stride, (w, h), (fx, fy), 255, false) };
                    for y in 0..h {
                        for x in 0..w {
                            let want = reference(&src, at + y * stride + x, stride, fx, fy);
                            assert_eq!(dst[y * 16 + x], want, "{w}x{h} ({fx},{fy}) vid {x},{y}");
                            assert_eq!(wide_dst[y * 16 + x], u16::from(want));
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn kroma_mellan_fyra_prov() {
        let mut seed = 99;
        let stride = 20;
        let src: Vec<u8> = (0..stride * 20).map(|_| noise(&mut seed)).collect();
        let at = 3 * stride + 3;
        for fy in 0..8 {
            for fx in 0..8 {
                let mut dst = [0u8; 64];
                chroma_one(&mut dst, 8, &src, at, stride, (8, 8), (fx, fy));
                for y in 0..8 {
                    for x in 0..8 {
                        let p = |dx: usize, dy: usize| src[at + (y + dy) * stride + x + dx] as usize;
                        let want = ((8 - fx) * (8 - fy) * p(0, 0) + fx * (8 - fy) * p(1, 0) + (8 - fx) * fy * p(0, 1) + fx * fy * p(1, 1) + 32) >> 6;
                        assert_eq!(usize::from(dst[y * 8 + x]), want);
                    }
                }
            }
        }
    }

    #[test]
    fn utanfor_bilden_galler_kanten() {
        let plane: Vec<u8> = (0..64).collect();
        let source = Source { plane: &plane, base: 0, stride: 8, width: 8, height: 8 };
        let mut patch = [0u8; PATCH];
        let (data, at, stride) = source.area(-2, -1, 5, 4, &mut patch);
        assert_eq!((at, stride), (0, 5));
        assert_eq!(data[..10], [0, 0, 0, 1, 2, 0, 0, 0, 1, 2]);
        assert_eq!(data[10..15], [8, 8, 8, 9, 10]);
        let (data, at, stride) = source.area(5, 6, 3, 2, &mut patch);
        assert_eq!((data.len(), at, stride), (64, 6 * 8 + 5, 8));
        // A field: every other row, and the edge is the field's own.
        let field = Source { plane: &plane, base: 8, stride: 16, width: 8, height: 4 };
        let (data, _, _) = field.area(6, 3, 3, 2, &mut patch);
        assert_eq!(data[..6], [62, 63, 63, 62, 63, 63]);
    }

    #[test]
    fn kanten_fylls_som_facit() {
        let mut seed = 3;
        let plane: Vec<u8> = (0..40 * 48).map(|_| noise(&mut seed)).collect();
        for (base, stride, width, height) in [(0, 48, 48, 40), (48, 96, 48, 20), (0, 48, 16, 16), (0, 48, 8, 8)] {
            let source = Source { plane: &plane, base, stride, width, height };
            for y in [-70, -21, -20, -3, 0, 7, 17, 25, 39, 90] {
                for x in [-90, -21, -20, -1, 0, 9, 24, 25, 28, 47, 48, 99] {
                    for (w, h) in [(21, 21), (13, 9), (9, 5)] {
                        let (mut got, mut want) = ([0u8; EDGE * 21], [0u8; PATCH]);
                        around(source, (x, y), (w, h), &mut got);
                        source.beyond(x, y, w, h, &mut want);
                        for row in 0..h {
                            assert_eq!(got[row * EDGE..][..w], want[row * w..][..w], "{x},{y} {w}x{h} rad {row}");
                        }
                    }
                }
            }
        }
    }

    /// `LumaNear` and `ChromaNear` against the plain code.
    fn near_paths<P: Pixel>(max: i32) {
        const S: usize = 40;
        let mut seed = 11 + max as u32;
        fn one<P: Pixel, const W: usize, const MEAN: bool>(path: Path, src: &[P], old: &[P], at: usize, h: usize, frac: (usize, usize), max: i32) {
            let (mut fast, mut plain) = (old.to_vec(), old.to_vec());
            for (path, out) in [(path, &mut fast), (Path::PLAIN, &mut plain)] {
                // SAFETY: around the block there are two rows and samples before and
                // three rows and eleven samples after in `src`.
                path.run(LumaNear::<P, W, MEAN> { dst: out.as_mut_ptr(), dstride: 20, src: src[at..].as_ptr(), sstride: S, h, frac, max });
            }
            assert_eq!(fast, plain, "{path:?} {W}x{h} {frac:?} medel {MEAN}");
            let mut want = old.to_vec();
            luma_plain(&mut want, 20, src, at, S, (W, h), frac, max);
            if MEAN {
                want = want.iter().zip(old).enumerate().map(|(i, (&a, &b))| if i % 20 < W && i / 20 < h { P::mean(a, b) } else { b }).collect();
            }
            assert_eq!(plain, want);
        }
        for _ in 0..40 {
            let (src, more, old) = (plane::<P>(&mut seed, S * 26, max), plane::<P>(&mut seed, S * 26, max), plane::<P>(&mut seed, 20 * 16, max));
            let at = 2 * S + 2 + usize::from(noise(&mut seed) % 8);
            for path in Path::all() {
                for frac in (0..16).map(|k| (k % 4, k / 4)) {
                    for h in [4, 8, 16] {
                        one::<P, 16, false>(path, &src, &old, at, h, frac, max);
                        one::<P, 16, true>(path, &src, &old, at, h, frac, max);
                        one::<P, 8, false>(path, &src, &old, at, h, frac, max);
                        one::<P, 8, true>(path, &src, &old, at, h, frac, max);
                        one::<P, 4, false>(path, &src, &old, at, h, frac, max);
                        one::<P, 4, true>(path, &src, &old, at, h, frac, max);
                    }
                }
                for frac in (0..64).map(|k| (k % 8, k / 8)) {
                    for size in [(8, 8), (8, 4), (4, 8), (4, 4), (4, 2), (2, 4), (2, 2)] {
                        let mut all = [(path, false), (Path::PLAIN, false), (path, true), (Path::PLAIN, true)].map(|(path, mean)| {
                            let mut out = [old.clone(), old.clone()];
                            let [a, b] = &mut out;
                            let (dst, src) = ([a.as_mut_ptr(), b.as_mut_ptr()], [src[at..].as_ptr(), more[at..].as_ptr()]);
                            // SAFETY: as above, with one row and at least eight
                            // samples after the block.
                            if mean {
                                path.run(ChromaNear::<P, true> { dst, dstride: 20, src, sstride: S, size, frac });
                            } else {
                                path.run(ChromaNear::<P, false> { dst, dstride: 20, src, sstride: S, size, frac });
                            }
                            out
                        });
                        let mut want = old.clone();
                        chroma_plain(&mut want, 20, &src, at, S, size, frac);
                        assert_eq!(all[1][0], want);
                        assert_eq!(all[0], all[1], "{path:?} kroma {size:?} {frac:?}");
                        assert_eq!(all[2], all[3], "{path:?} kroma {size:?} {frac:?} medel");
                        all[0][0].clear();
                    }
                }
            }
        }
    }

    #[test]
    fn alla_vägar_förutsäger_lika_med_pekare() {
        near_paths::<u8>(255);
        near_paths::<u16>(1023);
    }

    /// The implicit weights, which are computed in sixteen bits.
    #[test]
    fn vikter_med_summan_64() {
        let mut seed = 1;
        for w1 in -64..=128 {
            for style in 0..3 {
                let mut make = || (0..16 * 20).map(|_| if style == 0 { noise(&mut seed) } else { 255 * (noise(&mut seed) & 1) }).collect::<Vec<u8>>();
                let (old, other) = (make(), make());
                for path in Path::all() {
                    for size in [(16, 16), (8, 8), (4, 4)] {
                        let make = |dst| Weigh { dst, dstride: 20, other: Some((&other[..], 16)), size, round: 32, shift: 6, weights: (64 - w1, w1), offset: 0, max: 255 };
                        let (mut fast, mut plain) = (old.clone(), old.clone());
                        path.run(make(&mut fast));
                        make(&mut plain).plain();
                        assert_eq!(fast, plain, "{path:?} {w1} {size:?}");
                    }
                }
            }
        }
    }

    #[test]
    fn vagning() {
        let mut a = [100u8, 200, 0, 255];
        average_plain(&mut a, 4, &[101, 201, 1, 255], 4, (4, 1));
        assert_eq!(a, [101, 201, 1, 255]);
        let mut a = [100u8, 200, 0, 255];
        unsafe { weigh::<Simple, _>(&mut a, 4, (4, 1), 5, 48, -10, 255) };
        assert_eq!(a, [140, 255, 0, 255]);
        let mut a = [100u8, 200, 0, 255];
        unsafe { weigh::<Simple, _>(&mut a, 4, (4, 1), 0, -1, 120, 255) };
        assert_eq!(a, [20, 0, 120, 0]);
        let mut a = [100u8, 200, 0, 255];
        unsafe { weigh_two::<Simple, _>(&mut a, 4, &[50, 50, 50, 50], 4, (4, 1), 5, (40, 24), 3, 255) };
        assert_eq!(a, [84, 147, 22, 181]);
        // The weights 2^logWD give the same as the average.
        let mut a = [100u8, 200, 0, 255];
        unsafe { weigh_two::<Simple, _>(&mut a, 4, &[51, 50, 51, 50], 4, (4, 1), 3, (8, 8), 0, 255) };
        assert_eq!(a, [76, 125, 26, 153]);
    }

    /// Noise, edges and flat areas mixed.
    fn plane<P: Pixel>(seed: &mut u32, len: usize, max: i32) -> Vec<P> {
        let style = noise(seed) % 3;
        (0..len)
            .map(|_| {
                let v = i32::from(noise(seed)) << 8 | i32::from(noise(seed));
                P::put(match style {
                    0 => v & max,
                    1 => [0, max][(v >> 5 & 1) as usize],
                    _ => (max / 2 + v % 9).min(max),
                })
            })
            .collect()
    }

    fn all_paths<P: Pixel>(max: i32) {
        let mut seed = 5 + max as u32;
        const S: usize = 40;
        for round in 0..60 {
            let (src, more) = (plane::<P>(&mut seed, S * 26, max), plane::<P>(&mut seed, S * 26, max));
            // The blocks are placed so that everything read sometimes just fits.
            let at = [2 * S + 2, 7 * S + 21, 4 * S + 9][round % 3];
            for path in Path::all() {
                for (w, h) in [(16, 16), (16, 8), (8, 16), (8, 8), (8, 4), (4, 8), (4, 4)] {
                    let old = plane::<P>(&mut seed, 20 * 16, max);
                    for frac in (0..16).map(|k| (k % 4, k / 4)) {
                        // The end of the surface is where the plain code stops reading.
                        let end = at + (h - 1 + if frac.1 > 0 { 3 } else { 0 }) * S + w + if frac.0 > 0 { 3 } else { 0 };
                        for src in [&src[..], &src[..end]] {
                            let (mut fast, mut plain) = (old.clone(), old.clone());
                            path.run(Luma { dst: &mut fast, dstride: 20, src, at, sstride: S, size: (w, h), frac, max, mean: false });
                            luma_plain(&mut plain, 20, src, at, S, (w, h), frac, max);
                            assert_eq!(fast, plain, "{path:?} luma {w}x{h} {frac:?}");
                            // And the average with what was there.
                            let mut fast = old.clone();
                            path.run(Luma { dst: &mut fast, dstride: 20, src, at, sstride: S, size: (w, h), frac, max, mean: true });
                            for (i, (&got, &was)) in fast.iter().zip(&old).enumerate() {
                                let inside = i % 20 < w && i / 20 < h;
                                assert_eq!(got, if inside { P::mean(was, plain[i]) } else { was }, "{path:?} medel {w}x{h} {frac:?}");
                            }
                        }
                    }
                    let bits = [noise(&mut seed), noise(&mut seed), noise(&mut seed), noise(&mut seed)].map(i32::from);
                    let (log_wd, weights) = ((bits[0] % 8) as u32, (bits[1] - 127, bits[2] - 127));
                    let offset = (bits[3] - 128) * (max + 1) / 256;
                    for other in [None, Some((&more[..], 24)), Some((&more[..(h - 1) * 24 + w], 24))] {
                        let make = |dst| Weigh { dst, dstride: 20, other, size: (w, h), round: 1 << log_wd, shift: log_wd + 1, weights, offset, max };
                        let (mut fast, mut plain) = (old.clone(), old.clone());
                        path.run(make(&mut fast));
                        make(&mut plain).plain();
                        assert_eq!(fast, plain, "{path:?} vikter {w}x{h} {weights:?} {log_wd} {offset}");
                    }
                    if w == 16 {
                        continue;
                    }
                    for frac in (0..64).map(|k| (k % 8, k / 8)) {
                        let end = at + (h - usize::from(frac.1 == 0)) * S + w + usize::from(frac.0 > 0);
                        for size in [S * 26, end] {
                            let (mut fast, mut plain) = ([old.clone(), old.clone()], [old.clone(), old.clone()]);
                            let [a, b] = &mut fast;
                            let src = [&src[..size], &more[..size]];
                            path.run(Chroma { dst: [a, b], dstride: 20, src, at: [at; 2], sstride: [S; 2], size: (w, h), frac, mean: false });
                            for (plain, src) in plain.iter_mut().zip(src) {
                                chroma_plain(plain, 20, src, at, S, (w, h), frac);
                            }
                            assert_eq!(fast, plain, "{path:?} kroma {w}x{h} {frac:?}");
                            let mut one = old.clone();
                            path.run(Chroma { dst: [&mut one], dstride: 20, src: [src[0]], at: [at], sstride: [S], size: (w, h), frac, mean: false });
                            assert_eq!(one, plain[0]);
                            let mut fast = [old.clone(), old.clone()];
                            let [a, b] = &mut fast;
                            path.run(Chroma { dst: [a, b], dstride: 20, src, at: [at; 2], sstride: [S; 2], size: (w, h), frac, mean: true });
                            for (fast, plain) in fast.iter().zip(&plain) {
                                for (i, (&got, &was)) in fast.iter().zip(&old).enumerate() {
                                    let inside = i % 20 < w && i / 20 < h;
                                    assert_eq!(got, if inside { P::mean(was, plain[i]) } else { was }, "{path:?} medel {w}x{h} {frac:?}");
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn alla_vägar_förutsäger_lika() {
        all_paths::<u8>(255);
        all_paths::<u16>(1023);
    }

    /// The largest and smallest numbers on the way to the center j: the rows with the
    /// largest b1 innermost and outermost, and the smallest in between, and vice versa.
    #[test]
    fn mitten_vid_ytterligheterna() {
        let (high, low) = ([1u8, 0, 1, 1, 0, 1], [0u8, 1, 0, 0, 1, 0]);
        for flip in 0..64 {
            let mut src = [0u8; 40 * 21];
            for y in 0..21 {
                let row = if (flip >> (y % 6)) & 1 != 0 { high } else { low };
                for x in 0..40 {
                    src[y * 40 + x] = 255 * row[x % 6];
                }
            }
            for path in Path::all() {
                for frac in [(2, 2), (1, 2), (2, 3)] {
                    let (mut fast, mut plain) = ([0u8; 256], [0u8; 256]);
                    path.run(Luma { dst: &mut fast, dstride: 16, src: &src, at: 2 * 40 + 2, sstride: 40, size: (16, 16), frac, max: 255, mean: false });
                    luma_plain(&mut plain, 16, &src, 2 * 40 + 2, 40, (16, 16), frac, 255);
                    assert_eq!(fast, plain, "{path:?} {flip} {frac:?}");
                }
            }
        }
    }
}
