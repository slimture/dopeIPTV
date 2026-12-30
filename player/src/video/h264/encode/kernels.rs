// The computation done for every pixel. The file is included twice by
// lanes.rs: with the processor's instructions and in plain Rust.

/// A prediction: a block in another picture, or the mean of two.
#[derive(Clone, Copy)]
pub struct Look<'a> {
    pub a: &'a [u8],
    pub b: Option<&'a [u8]>,
    pub stride: usize,
}

/// The rows of a prediction. If `TWO`, they are the mean of `a` and `b`. This is
/// known when the code is built, so that the choice is not made for every row.
#[derive(Clone, Copy)]
struct Rows<'a, const TWO: bool> {
    a: &'a [u8],
    b: &'a [u8],
    stride: usize,
}

impl<'a, const TWO: bool> Rows<'a, TWO> {
    /// Everything that `h` rows of width `w` read.
    #[inline(always)]
    fn new(look: Look<'a>, (w, h): (usize, usize)) -> Self {
        let size = (h - 1) * look.stride + w;
        Self { a: &look.a[..size], b: &look.b.unwrap_or(look.a)[..size], stride: look.stride }
    }

    #[inline(always)]
    fn row(&self, y: usize) -> Row {
        let a = Row::load(&self.a[y * self.stride..]);
        if TWO { a.avg(Row::load(&self.b[y * self.stride..])) } else { a }
    }

    #[inline(always)]
    fn half(&self, y: usize) -> Bytes {
        let a = Bytes::load(&self.a[y * self.stride..]);
        if TWO { a.avg(Bytes::load(&self.b[y * self.stride..])) } else { a }
    }
}

/// The sum of the differences from the source, for blocks that are 8 or 16 wide.
pub fn sad(src: &[u8], stride: usize, size: (usize, usize), look: Look) -> u32 {
    if look.b.is_some() { sad_of(src, stride, size, Rows::<true>::new(look, size)) } else { sad_of(src, stride, size, Rows::<false>::new(look, size)) }
}

#[inline(always)]
fn sad_of<const TWO: bool>(src: &[u8], stride: usize, (w, h): (usize, usize), look: Rows<TWO>) -> u32 {
    let src = &src[..(h - 1) * stride + w];
    let mut sum = Sum::zero();
    if w == 16 {
        for y in 0..h {
            sum = sum.sad(Row::load(&src[y * stride..]), look.row(y));
        }
    } else {
        for y in (0..h).step_by(2) {
            let (a, b) = (Bytes::load(&src[y * stride..]), Bytes::load(&src[(y + 1) * stride..]));
            sum = sum.sad(Row::join(a, b), Row::join(look.half(y), look.half(y + 1)));
        }
    }
    sum.all()
}

/// Writes out the prediction.
pub fn blend(dst: &mut [u8], stride: usize, (w, h): (usize, usize), look: Look) {
    let two = look.b.is_some();
    let look = Rows::<true>::new(look, (w, h));
    for y in 0..h {
        let (out, at) = (&mut dst[y * stride..], y * look.stride);
        match (w, two) {
            (16, false) => out[..16].copy_from_slice(&look.a[at..][..16]),
            (_, false) => out[..8].copy_from_slice(&look.a[at..][..8]),
            (16, true) => look.row(y).store(out),
            (_, true) => look.half(y).store(out),
        }
    }
}

/// One step of the Hadamard transform.
#[inline(always)]
fn hadamard([a, b, c, d]: [Wide; 4]) -> [Wide; 4] {
    let (s, t, u, v) = (a + b, a - b, c + d, c - d);
    [s + u, t + v, s - u, t - v]
}

/// Two 4x4 blocks: how much remains after the Hadamard transform. This
/// resembles what the residual costs better than the differences themselves.
#[inline(always)]
fn effort(rows: [Wide; 4]) -> i32 {
    let [a, b, c, d] = hadamard(turn4(hadamard(rows)));
    ((a.abs() + b.abs()) + (c.abs() + d.abs())).dot(Wide::splat(1))
}

/// SATD for blocks that are 8 or 16 wide: the sum above, halved.
pub fn satd(src: &[u8], stride: usize, size: (usize, usize), look: Look) -> u32 {
    if look.b.is_some() { satd_of(src, stride, size, Rows::<true>::new(look, size)) } else { satd_of(src, stride, size, Rows::<false>::new(look, size)) }
}

#[inline(always)]
fn satd_of<const TWO: bool>(src: &[u8], stride: usize, (w, h): (usize, usize), look: Rows<TWO>) -> u32 {
    let src = &src[..(h - 1) * stride + w];
    let mut sum = 0;
    for y in (0..h).step_by(4) {
        if w == 16 {
            let row = |y: usize| {
                let ([a, b], [p, q]) = (Row::load(&src[y * stride..]).halves(), look.row(y).halves());
                (a - p, b - q)
            };
            let ((a0, b0), (a1, b1), (a2, b2), (a3, b3)) = (row(y), row(y + 1), row(y + 2), row(y + 3));
            sum += effort([a0, a1, a2, a3]) + effort([b0, b1, b2, b3]);
        } else {
            let row = |y: usize| Bytes::load(&src[y * stride..]).wide() - look.half(y).wide();
            sum += effort([row(y), row(y + 1), row(y + 2), row(y + 3)]);
        }
    }
    sum as u32 >> 1
}

/// SATD for a single 4x4 block.
#[inline(always)]
pub fn satd4(src: &[u8], stride: usize, pred: &[u8], pstride: usize) -> u32 {
    let row = |i: usize| Bytes::load4(&src[i * stride..]).wide() - Bytes::load4(&pred[i * pstride..]).wide();
    effort([row(0), row(1), row(2), row(3)]) as u32 >> 1
}

/// The sum of the values and of their squares, for 8 by `h` samples.
pub fn moments(src: &[u8], stride: usize, h: usize) -> (u32, u32) {
    let (mut sum, mut squares) = (Wide::zero(), 0);
    for y in 0..h {
        let v = Bytes::load(&src[y * stride..]).wide();
        sum = sum + v;
        squares += v.dot(v) as u32;
    }
    (sum.dot(Wide::splat(1)) as u32, squares)
}

/// Four or eight samples from a row.
#[inline(always)]
fn take<const W: usize>(s: &[u8]) -> Wide {
    if W == 4 { Bytes::load4(s) } else { Bytes::load(s) }.wide()
}

/// The transform in 8.5.12 in the other direction, once.
#[inline(always)]
fn ahead4([a, b, c, d]: [Wide; 4]) -> [Wide; 4] {
    let (s, t, u, v) = (a + d, b + c, b - c, a - d);
    [s + t, v + v + u, s - t, v - u - u]
}

/// A 4x4 block, or two next to each other with `W` 8, becomes
/// coefficients. They are stored column by column: `out[8 * u + v]` is position
/// `v` down and `u` across in the first block, and four steps ahead in the second.
#[inline(always)]
pub fn forward4<const W: usize>(src: &[u8], stride: usize, pred: &[u8], pstride: usize, out: &mut [i16]) {
    let row = |i: usize| take::<W>(&src[i * stride..]) - take::<W>(&pred[i * pstride..]);
    for (i, c) in ahead4(turn4(ahead4([row(0), row(1), row(2), row(3)]))).into_iter().enumerate() {
        c.store(&mut out[8 * i..]);
    }
}

/// What `forward4` does, back again: scaled coefficients on top of the prediction.
#[inline(always)]
pub fn back4<const W: usize>(coef: &[i16], pred: &[u8], pstride: usize, dst: &mut [u8], stride: usize) {
    let pass = |[a, b, c, d]: [Wide; 4]| {
        let (e, f, g, h) = (a + c, a - c, b.shr::<1>() - d, b + d.shr::<1>());
        [e + h, f + g, f - g, e - h]
    };
    let c = |i: usize| Wide::load(&coef[8 * i..]);
    let rows = pass(turn4(pass([c(0), c(1), c(2), c(3)])));
    for (i, row) in rows.into_iter().enumerate() {
        let sum = (take::<W>(&pred[i * pstride..]) + (row + Wide::splat(32)).shr::<6>()).bytes();
        if W == 4 { sum.store4(&mut dst[i * stride..]) } else { sum.store(&mut dst[i * stride..]) }
    }
}

/// The 8x8 transform (8.5.13) in the other direction, once.
#[inline(always)]
fn ahead8(x: [Wide; 8]) -> [Wide; 8] {
    let s = [x[0] + x[7], x[1] + x[6], x[2] + x[5], x[3] + x[4]];
    let d = [x[0] - x[7], x[1] - x[6], x[2] - x[5], x[3] - x[4]];
    let (a, b, c, e) = (s[0] + s[3], s[1] + s[2], s[0] - s[3], s[1] - s[2]);
    // One and a half times, which the weights 12, 10, 6 and 3 are built from.
    let more = |v: Wide| v + v.shr::<1>();
    let f = d[1] + d[2] + more(d[0]);
    let g = d[0] - d[3] - more(d[2]);
    let h = d[0] + d[3] - more(d[1]);
    let i = d[1] - d[2] + more(d[3]);
    [a + b, f + i.shr::<2>(), c + e.shr::<1>(), g + h.shr::<2>(), a - b, h - g.shr::<2>(), c.shr::<1>() - e, f.shr::<2>() - i]
}

/// An 8x8 block, column by column.
pub fn forward8(src: &[u8], stride: usize, pred: &[u8], pstride: usize, out: &mut [i16]) {
    let row = |i: usize| take::<8>(&src[i * stride..]) - take::<8>(&pred[i * pstride..]);
    let rows = [row(0), row(1), row(2), row(3), row(4), row(5), row(6), row(7)];
    for (i, c) in ahead8(turn8(ahead8(rows))).into_iter().enumerate() {
        c.store(&mut out[8 * i..]);
    }
}

/// And back (8-358 to 8-381).
pub fn back8(coef: &[i16], pred: &[u8], pstride: usize, dst: &mut [u8], stride: usize) {
    let pass = |d: [Wide; 8]| {
        let (e0, e2, e4, e6) = (d[0] + d[4], d[0] - d[4], d[2].shr::<1>() - d[6], d[2] + d[6].shr::<1>());
        let e1 = d[5] - d[3] - d[7] - d[7].shr::<1>();
        let e3 = d[1] + d[7] - d[3] - d[3].shr::<1>();
        let e5 = d[7] - d[1] + d[5] + d[5].shr::<1>();
        let e7 = d[3] + d[5] + d[1] + d[1].shr::<1>();
        let (f0, f2, f4, f6) = (e0 + e6, e2 + e4, e2 - e4, e0 - e6);
        let (f1, f3, f5, f7) = (e1 + e7.shr::<2>(), e3 + e5.shr::<2>(), e3.shr::<2>() - e5, e7 - e1.shr::<2>());
        [f0 + f7, f2 + f5, f4 + f3, f6 + f1, f6 - f1, f4 - f3, f2 - f5, f0 - f7]
    };
    let c = |i: usize| Wide::load(&coef[8 * i..]);
    let rows = pass(turn8(pass([c(0), c(1), c(2), c(3), c(4), c(5), c(6), c(7)])));
    for (i, row) in rows.into_iter().enumerate() {
        (take::<8>(&pred[i * pstride..]) + (row + Wide::splat(32)).shr::<6>()).bytes().store(&mut dst[i * stride..]);
    }
}

/// Divides the coefficients by the step and rounds. `weights` are rows of eight
/// that are repeated. The answer is whether something remained in the first four and last
/// four numbers of the rows, that is, in blocks one and two.
#[inline(always)]
pub fn quantize(coef: &[i16], levels: &mut [i16], weights: &[Weight], down: u32) -> [bool; 2] {
    let mut all = Wide::zero();
    for (i, (from, to)) in coef.chunks_exact(8).zip(levels.chunks_exact_mut(8)).enumerate() {
        let w = &weights[i % weights.len()];
        let c = Wide::load(from);
        let level = (c.abs() + Wide::load(&w.bias)).high(Wide::load(&w.share)).down(down);
        all = all.or(level);
        level.signed(c).store(to);
    }
    all.filled()
}

/// The levels times the step.
#[inline(always)]
pub fn scale(levels: &[i16], coef: &mut [i16], weights: &[Weight]) {
    for (i, (from, to)) in levels.chunks_exact(8).zip(coef.chunks_exact_mut(8)).enumerate() {
        Wide::load(from).mul(Wide::load(&weights[i % weights.len()].scale)).store(to);
    }
}

/// A row of the samples halfway between the pixels (8.4.2.2.1): b horizontal, h
/// vertical and j in the middle. `src[at]` is the first pixel of the row.
#[allow(clippy::too_many_arguments)]
pub fn between(src: &[u8], at: usize, stride: usize, b: &mut [u8], h: &mut [u8], j: &mut [u8], line: &mut [i16]) {
    let six = |a: Wide, b: Wide, c: Wide, d: Wide, e: Wide, f: Wide| {
        let t = (c + d).shl::<2>() - (b + e);
        t.shl::<2>() + t + (a + f)
    };
    let round = |v: Wide| (v + Wide::splat(16)).shr::<5>().bytes();
    let w = b.len();
    let rows: [&[u8]; 6] = std::array::from_fn(|i| &src[at + i * stride - 2 * stride - 2..][..w + 14]);
    for x in (0..w + 5).step_by(8) {
        let r = |i: usize| Bytes::load(&rows[i][x..]).wide();
        six(r(0), r(1), r(2), r(3), r(4), r(5)).store(&mut line[x..]);
    }
    let own = rows[2];
    for x in (0..w).step_by(8) {
        let p = |i: usize| Bytes::load(&own[x + i..]).wide();
        round(six(p(0), p(1), p(2), p(3), p(4), p(5))).store(&mut b[x..]);
        let v = |i: usize| Wide::load(&line[x + i..]);
        round(v(2)).store(&mut h[x..]);
        centre([v(0), v(1), v(2), v(3), v(4), v(5)]).store(&mut j[x..]);
    }
}
