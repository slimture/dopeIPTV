//! The deblocking filter for a macroblock (ITU-T H.264, 8.7): which edges are
//! filtered, against which neighbor and how strongly.
use super::deblock::{self, Edge, HARD, Limits, Shape, Side, Whole};
use super::mb::{Canvas, Place, Work};
use super::picture::SliceCtx;
use super::pixel::Pixel;
use super::surface::{CONCEALED, FIELD, INTRA, Live, MbInfo, T8X8, WHOLE};
use crate::video::lanes::{self, Lanes, Path, Simple, Way, Wide};

/// The motion of some blocks: the vector and the picture from each list.
struct Moves<const K: usize> {
    mv: [[[i16; 2]; K]; 2],
    key: [[u32; K]; 2],
}

/// A bit for every block where the motion differs so much between `p`
/// and `q` that the edge is to be smoothed (8.7.2.1): other pictures, or four
/// quarter samples, vertically `limit`. What counts is which pictures are used, not
/// which list they are in.
struct Differ<'a, const K: usize> {
    p: &'a Moves<K>,
    q: &'a Moves<K>,
    limit: i32,
    /// Only list 0 is used.
    single: bool,
}

impl<const K: usize> lanes::Work for Differ<'_, K> {
    type Out = u32;

    fn plain(self) -> u32 {
        let (p, q) = (self.p, self.q);
        let far = |a: [i16; 2], b: [i16; 2]| {
            (i32::from(a[0]) - i32::from(b[0])).abs() >= 4 || (i32::from(a[1]) - i32::from(b[1])).abs() >= self.limit
        };
        let alike = |i: usize, turned: usize| {
            (0..2).all(|list| p.key[list][i] == q.key[list ^ turned][i] && !far(p.mv[list][i], q.mv[list ^ turned][i]))
        };
        // With `single` list 1 is not even filled in.
        let first = |i: usize| p.key[0][i] == q.key[0][i] && !far(p.mv[0][i], q.mv[0][i]);
        (0..K).fold(0, |bits, i| bits | u32::from(if self.single { !first(i) } else { !alike(i, 0) && !alike(i, 1) }) << i)
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> u32 {
        const { assert!(K == 4 || K == 16) }
        // SAFETY: the processor is promised by the caller, and `lanes` reads
        // `L::N` / 2 of `K` blocks.
        unsafe {
            if K == 4 {
                return self.lanes::<H>(0);
            }
            let (mut bits, mut at) = (0, 0);
            while at < K {
                bits |= self.lanes::<V>(at) << at;
                at += V::N / 2;
            }
            bits
        }
    }
}

/// All bits set where the picture is the same and the vector close.
///
/// # Safety
/// `L::N` / 2 blocks must be readable from position `at` in both.
#[inline(always)]
unsafe fn alike<L: Lanes, const K: usize>(p: &Moves<K>, q: &Moves<K>, lists: (usize, usize), at: usize, most: L) -> L {
    // SAFETY: promised by the caller. A block is two numbers in both arrays.
    unsafe {
        let far = L::read(p.mv[lists.0].as_ptr().add(at).cast()).minus_full(L::read(q.mv[lists.1].as_ptr().add(at).cast()));
        let same = L::read(p.key[lists.0].as_ptr().add(at).cast()).same(L::read(q.key[lists.1].as_ptr().add(at).cast()));
        same.without(far.above(most).or(L::all(0).minus(most).above(far)))
    }
}

impl<const K: usize> Differ<'_, K> {
    /// # Safety
    /// The processor must support `L`, and `at` + `L::N` / 2 be at most `K`.
    #[inline(always)]
    unsafe fn lanes<L: Lanes>(&self, at: usize) -> u32 {
        let (p, q) = (self.p, self.q);
        let most = L::all(3).choose(L::all(self.limit as i16 - 1), L::uneven());
        // SAFETY: promised by the caller.
        unsafe {
            let mut near = alike(p, q, (0, 0), at, most);
            if !self.single {
                near = near.and(alike(p, q, (1, 1), at, most));
                let turned = alike(p, q, (0, 1), at, most).and(alike(p, q, (1, 0), at, most));
                near = near.and(near.swap2()).or(turned.and(turned.swap2()));
            } else {
                near = near.and(near.swap2());
            }
            !near.pairs() & ((1 << (L::N / 2)) - 1)
        }
    }
}

/// The motion in a macroblock with the neighbors around it: eight positions per row, where
/// row 0 is the blocks above and column 0 those to the left.
struct Around {
    mv: [[[i16; 2]; 40]; 2],
    key: [[u32; 40]; 2],
}

/// Like `Differ`, for every block in a macroblock against the one to the left and
/// the one above: one bit per block, row by row.
struct Compare<'a> {
    around: &'a Around,
    limit: i32,
    single: bool,
}

impl lanes::Work for Compare<'_> {
    type Out = (u32, u32);

    fn plain(self) -> (u32, u32) {
        let a = self.around;
        let moves = |start: usize| Moves::<4> {
            mv: std::array::from_fn(|list| std::array::from_fn(|i| a.mv[list][start + i])),
            key: std::array::from_fn(|list| std::array::from_fn(|i| a.key[list][start + i])),
        };
        let mut out = (0, 0);
        for row in 0..4 {
            let at = 8 * (row + 1) + 1;
            let bits = |from: usize| Differ { p: &moves(from), q: &moves(at), limit: self.limit, single: self.single }.plain() << (4 * row);
            out = (out.0 | bits(at - 1), out.1 | bits(at - 8));
        }
        out
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> (u32, u32) {
        let (a, limit, single) = (self.around, self.limit, self.single);
        let mut out = (0, 0);
        let mut row = 0;
        while row < 4 {
            // SAFETY: the processor is promised by the caller. Four blocks from
            // every position are within the forty.
            unsafe {
                let at = 8 * (row + 1) + 1;
                let most = H::all(3).choose(H::all(limit as i16 - 1), H::uneven());
                out.0 |= four_differ::<H>(a, at - 1, at, most, single) << (4 * row);
                out.1 |= four_differ::<H>(a, at - 8, at, most, single) << (4 * row);
            }
            row += 1;
        }
        out
    }
}

/// A bit for each of four blocks from `p` that differ from those at `q`.
///
/// # Safety
/// The processor must support `H`, and both positions have four blocks after them.
#[inline(always)]
unsafe fn four_differ<H: Lanes>(a: &Around, p: usize, q: usize, most: H, single: bool) -> u32 {
    // SAFETY: promised by the caller. A block is two numbers in both arrays.
    unsafe {
        macro_rules! near {
            ($p:literal, $q:literal) => {{
                let far = H::read(a.mv[$p].as_ptr().add(p).cast()).minus_full(H::read(a.mv[$q].as_ptr().add(q).cast()));
                let same = H::read(a.key[$p].as_ptr().add(p).cast()).same(H::read(a.key[$q].as_ptr().add(q).cast()));
                same.without(far.above(most).or(H::all(0).minus(most).above(far)))
            }};
        }
        let near = if single {
            let near = near!(0, 0);
            near.and(near.swap2())
        } else {
            let near = near!(0, 0).and(near!(1, 1));
            let turned = near!(0, 1).and(near!(1, 0));
            near.and(near.swap2()).or(turned.and(turned.swap2()))
        };
        !near.pairs() & 15
    }
}

/// Bits 0, 4, 8 and 12 to a byte each.
#[inline(always)]
fn column_bytes(bits: u32) -> u32 {
    let v = bits & 0x1111;
    let v = (v | v << 8) & 0x0011_0011;
    (v | v << 4) & 0x0101_0101
}

/// Bits 0 to 3 to a byte each.
#[inline(always)]
fn row_bytes(bits: u32) -> u32 {
    let v = bits & 15;
    let v = (v | v << 14) & 0x0003_0003;
    (v | v << 7) & 0x0101_0101
}

/// Which 8x8 block each 4x4 block belongs to.
const PART: [usize; 16] = [0, 0, 1, 1, 0, 0, 1, 1, 2, 2, 3, 3, 2, 2, 3, 3];

/// The motion in a macroblock and in those to the left and above. Where there is
/// none there are zeros. With `single` only list 0 is filled.
#[inline(always)]
fn surroundings(cur: &MbInfo, left: Option<&MbInfo>, top: Option<&MbInfo>, single: bool) -> Around {
    let mut out = Around { mv: [[[0; 2]; 40]; 2], key: [[0; 40]; 2] };
    for list in 0..if single { 1 } else { 2 } {
        let (mv, key) = (&mut out.mv[list], &mut out.key[list]);
        for y in 0..4 {
            let at = 8 * (y + 1) + 1;
            mv[at..at + 4].copy_from_slice(&cur.mv[list][4 * y..4 * y + 4]);
            let [a, b] = [cur.ref_key[list][y & 2], cur.ref_key[list][(y & 2) + 1]];
            key[at..at + 4].copy_from_slice(&[a, a, b, b]);
            if let Some(left) = left {
                (mv[at - 1], key[at - 1]) = (left.mv[list][4 * y + 3], left.ref_key[list][(y & 2) + 1]);
            }
        }
        if let Some(top) = top {
            mv[1..5].copy_from_slice(&top.mv[list][12..]);
            let [_, _, a, b] = top.ref_key[list];
            key[1..5].copy_from_slice(&[a, a, b, b]);
        }
    }
    out
}

/// The motion of the blocks `pick` in a macroblock.
#[inline(always)]
fn moves<const K: usize>(info: &MbInfo, pick: &[usize; K]) -> Moves<K> {
    let mut out = Moves { mv: [[[0; 2]; K]; 2], key: [[0; K]; 2] };
    for list in 0..2 {
        for i in 0..K {
            out.mv[list][i] = info.mv[list][pick[i] & 15];
            out.key[list][i] = info.ref_key[list][PART[pick[i] & 15]];
        }
    }
    out
}

/// bS for the edge between `p` and `q`, where nothing is intra predicted:
/// 2 where either of the two blocks has coefficients, 1 where the motion
/// differs and otherwise 0.
///
/// # Safety
/// The processor must support `Y`.
#[inline(always)]
unsafe fn strengths<Y: Way>(p: &MbInfo, pick_p: [usize; 4], q: &MbInfo, pick_q: [usize; 4], limit: i32, single: bool) -> [u8; 4] {
    let mut bs = [0; 4];
    if p.nz | q.nz != 0 {
        for i in 0..4 {
            bs[i] = 2 * ((p.nz >> pick_p[i] | q.nz >> pick_q[i]) & 1) as u8;
        }
        if bs == [2; 4] {
            return bs;
        }
    }
    if p.flags & q.flags & WHOLE != 0 {
        // A single motion on each side.
        // SAFETY: promised by the caller.
        let moved = u8::from(unsafe { Y::go(DifferWhole { p, q, limit }) });
        for bs in &mut bs {
            *bs = (*bs).max(moved);
        }
        return bs;
    }
    // SAFETY: promised by the caller.
    let differ = unsafe { Y::go(Differ { p: &moves(p, &pick_p), q: &moves(q, &pick_q), limit, single }) };
    for (i, bs) in bs.iter_mut().enumerate() {
        *bs = (*bs).max((differ >> i & 1) as u8);
    }
    bs
}

/// Like `Differ` for two macroblocks with a single motion each.
struct DifferWhole<'a> {
    p: &'a MbInfo,
    q: &'a MbInfo,
    limit: i32,
}

impl lanes::Work for DifferWhole<'_> {
    type Out = bool;

    #[inline(always)]
    fn plain(self) -> bool {
        // Computed without branches: the lists cannot be guessed.
        let Self { p, q, limit } = self;
        let pair = |a: usize, b: usize| {
            let (v, w) = (p.mv[a][0], q.mv[b][0]);
            let near = |a: i16, b: i16, limit: i32| ((i32::from(a) - i32::from(b) + limit - 1) as u32) < 2 * limit as u32 - 1;
            (p.ref_key[a][0] == q.ref_key[b][0]) & near(v[0], w[0], 4) & near(v[1], w[1], limit)
        };
        !((pair(0, 0) & pair(1, 1)) | (pair(0, 1) & pair(1, 0)))
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> bool {
        let Self { p, q, limit } = self;
        // The four comparisons at once: straight, and then crosswise.
        let mv = [[p.mv[0][0], p.mv[1][0], p.mv[0][0], p.mv[1][0]], [q.mv[0][0], q.mv[1][0], q.mv[1][0], q.mv[0][0]]];
        let key = [[p.ref_key[0][0], p.ref_key[1][0], p.ref_key[0][0], p.ref_key[1][0]], [q.ref_key[0][0], q.ref_key[1][0], q.ref_key[1][0], q.ref_key[0][0]]];
        // SAFETY: the processor is promised by the caller, and `H` is eight numbers.
        let near = unsafe {
            let most = H::all(3).choose(H::all(limit as i16 - 1), H::uneven());
            let far = H::read(mv[0].as_ptr().cast()).minus_full(H::read(mv[1].as_ptr().cast()));
            let same = H::read(key[0].as_ptr().cast()).same(H::read(key[1].as_ptr().cast()));
            let near = same.without(far.above(most).or(H::all(0).minus(most).above(far)));
            near.and(near.swap2()).pairs()
        };
        near & 3 != 3 && near & 12 != 12
    }
}

/// One bit per block where bS is 2, and where it is at least 1, for the
/// left and top edge of the block inside the macroblock.
///
/// # Safety
/// The processor must support `Y`.
#[inline(always)]
unsafe fn inner_strengths<Y: Way>(cur: &MbInfo, limit: i32, single: bool) -> [(u16, u16); 2] {
    let coded = [cur.nz | (cur.nz & 0x7777) << 1, cur.nz | cur.nz << 4];
    let moved = if cur.flags & WHOLE != 0 {
        [0; 2]
    } else {
        let all = moves(cur, &[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]);
        let left = moves(cur, &[0, 0, 1, 2, 4, 4, 5, 6, 8, 8, 9, 10, 12, 12, 13, 14]);
        let above = moves(cur, &[0, 1, 2, 3, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
        // SAFETY: promised by the caller.
        unsafe { [Y::go(Differ { p: &left, q: &all, limit, single }) as u16, Y::go(Differ { p: &above, q: &all, limit, single }) as u16] }
    };
    [(coded[0], coded[0] | moved[0]), (coded[1], coded[1] | moved[1])]
}

/// The same when the neighbor is of another kind, field against frame: never zero.
#[inline]
fn mixed(p: &MbInfo, pb: usize, q: &MbInfo, qb: usize) -> u8 {
    if (p.nz >> pb | q.nz >> qb) & 1 != 0 { 2 } else { 1 }
}

/// An edge that is to be filtered.
#[derive(Clone, Copy)]
struct Todo {
    /// The edge is horizontal.
    level: bool,
    /// The first sample after the edge, in the whole plane: luma and chroma.
    at: (usize, usize),
    /// Plane rows between two samples across a horizontal edge, or between two
    /// rows along a vertical one.
    rows: usize,
    /// One strength for every `per` luma rows, four or two.
    bs: [u8; 4],
    per: usize,
    /// Which thresholds in the list apply.
    t: usize,
    /// What is to be filtered.
    luma: bool,
    chroma: bool,
}

/// The thresholds for luma, Cb and Cr.
type Three<'b> = [&'b Limits; 3];

/// The edges in a macroblock: at most two to the left, two upward and three inside
/// it in each direction.
struct Plan<'b> {
    todo: [Todo; 10],
    count: usize,
    limits: [Three<'b>; 5],
    kinds: usize,
}

impl<'b> Plan<'b> {
    #[inline(always)]
    fn push(&mut self, todo: Todo) {
        self.todo[self.count % 10] = todo;
        self.count += 1;
    }

    /// Adds thresholds and answers where they are.
    #[inline(always)]
    fn limits(&mut self, t: Three<'b>) -> usize {
        let at = self.kinds % 5;
        self.limits[at] = t;
        self.kinds += 1;
        at
    }
}

/// A macroblock for `Work::filter_one`, with the neighbors it is filtered against.
struct One<'b, P> {
    s: &'b SliceCtx,
    cur: &'b MbInfo,
    left: Option<&'b MbInfo>,
    top: Option<&'b MbInfo>,
    /// How many quarter samples vertically make another motion.
    limit: i32,
    /// The top edge gets full strength: not in fields.
    strong: bool,
    luma: *mut P,
    chroma: [*mut P; 2],
    stride: usize,
    cstride: usize,
    colour: bool,
    single: bool,
    max: i32,
}

/// `Work::filter_row` with the path chosen once for the whole row.
struct Filter<'b, 'a, 'c, P: Pixel> {
    work: &'b Work<'a, P>,
    canvas: &'b mut Canvas<'c, P>,
    from: usize,
    to: usize,
}

impl<P: Pixel> lanes::Work for Filter<'_, '_, '_, P> {
    type Out = ();

    fn plain(self) {
        // SAFETY: the plain version works on all processors.
        unsafe { self.work.filter_row::<Simple>(self.canvas, self.from, self.to) }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        // SAFETY: promised by the caller.
        unsafe { self.work.filter_row::<Wide<V, H>>(self.canvas, self.from, self.to) }
    }
}

impl<P: Pixel> Work<'_, P> {
    /// The thresholds over an edge between two macroblocks.
    #[inline(always)]
    fn limits<'b>(&self, s: &'b SliceCtx, qp_p: i32, qp_q: i32) -> Three<'b> {
        if qp_p == qp_q {
            // The average of two equal values is the value itself.
            return [qp_p, self.frame.qpc(0, qp_p), self.frame.qpc(1, qp_p)].map(|qp| &s.limits[qp.clamp(0, 51) as usize]);
        }
        let of = |p: i32, q: i32| &s.limits[((p + q + 1) >> 1).clamp(0, 51) as usize];
        [of(qp_p, qp_q), of(self.frame.qpc(0, qp_p), self.frame.qpc(0, qp_q)), of(self.frame.qpc(1, qp_p), self.frame.qpc(1, qp_q))]
    }

    /// A vertical edge, `x` luma samples into the macroblock. `first` is the first
    /// plane row counted from the start of the macroblock, for luma and for
    /// chroma, `rows` plane rows between two rows and `per` luma rows
    /// per strength.
    #[inline(always)]
    fn upright(&self, at: &Place, x: usize, first: (usize, usize), rows: usize, bs: [u8; 4], per: usize, t: usize) -> Todo {
        let g = &self.frame.geometry;
        let chroma = at.chroma + first.1 * g.stride(1) + if g.chroma == 3 { x } else { x / 2 };
        Todo { level: false, at: (at.luma + first.0 * g.stride(0) + x, chroma), rows, bs, per, t, luma: true, chroma: x.is_multiple_of(8) }
    }

    /// A horizontal edge, `y` luma rows down in the macroblock counted in its
    /// own rows, with `rows` plane rows between the samples across it and
    /// `shift` extra plane rows from the start of the macroblock.
    #[inline(always)]
    fn level(&self, at: &Place, y: usize, rows: usize, shift: usize, bs: [u8; 4], t: usize, luma: bool) -> Todo {
        let g = &self.frame.geometry;
        // The chroma edges: every other luma edge in 4:2:0, all in 4:2:2.
        let (row, chroma) = if g.chroma == 1 { (y / 2, y.is_multiple_of(8)) } else { (y, true) };
        let at = (at.luma + (y * at.step + shift) * g.stride(0), at.chroma + (row * at.step + shift) * g.stride(1));
        Todo { level: true, at, rows, bs, per: 4, t, luma, chroma }
    }

    /// Filters the edges in order.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn filter_all<Y: Way>(&self, planes: &mut [Live<P>; 3], plan: &Plan) {
        let g = &self.frame.geometry;
        let max = self.frame.max;
        for todo in &plan.todo[..plan.count.min(10)] {
            let t = &plan.limits[todo.t % 5];
            let shape = |stride: usize, per: usize, chroma: bool| {
                let (step, along) = if todo.level { (todo.rows * stride, 1) } else { (1, todo.rows * stride) };
                Shape { step, along, bs: &todo.bs, per, chroma, max }
            };
            if todo.luma {
                // In 4:4:4 Cb and Cr are filtered like luma, with their own
                // thresholds (chromaStyleFilteringFlag 0).
                for plane in 0..if g.chroma == 3 { 3 } else { 1 } {
                    let at = if plane == 0 { todo.at.0 } else { todo.at.1 };
                    let live = &mut planes[plane];
                    let side = Side { at: at - live.start, plane: live.data, t: t[plane] };
                    // SAFETY: promised by the caller.
                    unsafe { Y::go(Edge { sides: [side], shape: shape(g.stride(plane), todo.per, false) }) }
                }
            }
            if todo.chroma && g.sparse() {
                // Chroma is half as wide, and in 4:2:0 half as high.
                let per = if todo.level || g.chroma == 1 { todo.per / 2 } else { todo.per };
                let [_, cb, cr] = &mut *planes;
                let sides = [Side { at: todo.at.1 - cb.start, plane: cb.data, t: t[1] }, Side { at: todo.at.1 - cr.start, plane: cr.data, t: t[2] }];
                // SAFETY: promised by the caller.
                unsafe { Y::go(Edge { sides, shape: shape(g.stride(1), per, true) }) }
            }
        }
    }

    /// Filters the edges in macroblocks `from` to `to`, which must be a whole
    /// row. The row above must already be filtered.
    pub fn deblock(&self, canvas: &mut Canvas<P>, from: usize, to: usize) {
        Path::chosen().run(Filter { work: self, canvas, from, to });
    }

    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn filter_row<Y: Way>(&self, canvas: &mut Canvas<P>, from: usize, to: usize) {
        // SAFETY: promised by the caller.
        unsafe {
            if self.frame.geometry.chroma < 2 {
                if self.frame.mbaff {
                    return self.filter_pairs::<Y>(canvas, from, to);
                }
                return self.filter_alike::<Y>(canvas, from, to);
            }
            for addr in from..to {
                self.filter_as::<Y>(canvas, addr);
            }
        }
    }

    /// `filter_as` for a row where all macroblocks are of the same kind, in 4:2:0
    /// or without color.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn filter_alike<Y: Way>(&self, canvas: &mut Canvas<P>, from: usize, to: usize) {
        let frame = self.frame;
        let g = &frame.geometry;
        let (mbw, max, single) = (frame.mbw, frame.max, self.single);
        assert!(to - from == mbw);
        let at = self.place(from, false);
        let field = frame.field.is_some();
        let limit = if field { 2 } else { 4 };
        let (stride, cstride) = (g.stride(0) * at.step, g.stride(1) * at.step);
        let colour = g.chroma == 1;
        let Canvas { planes: [luma, cb, cr], info } = canvas;
        // The row itself and the one above.
        let row = &info.data[at.index - info.start..][..mbw];
        let above: &[MbInfo] = match at.index.checked_sub(mbw * at.step) {
            Some(up) => &info.data[up - info.start..][..mbw],
            None => &[],
        };
        // Everything the filter reaches: the whole row, and four samples above it if there
        // is a row there.
        let (start, cstart) = (at.luma - luma.start, if colour { at.chroma - cb.start } else { 0 });
        let up = usize::from(!above.is_empty());
        assert!(start >= up * 4 * stride && start + 15 * stride + 16 * mbw <= luma.data.len());
        if colour {
            assert!(cb.start == cr.start && cstart >= up * 2 * cstride && cstart + 7 * cstride + 8 * mbw <= cb.data.len().min(cr.data.len()));
        }
        let (luma, cb, cr) = (luma.data.as_mut_ptr(), cb.data.as_mut_ptr(), cr.data.as_mut_ptr());
        let mut slice: Option<&SliceCtx> = None;
        for (x, cur) in row.iter().enumerate() {
            if cur.slice == 0 || cur.flags & CONCEALED != 0 {
                continue;
            }
            let s = match slice.filter(|s| s.id == cur.slice) {
                Some(s) => s,
                None => match self.slices.get(usize::from(cur.slice) - 1) {
                    Some(s) => s,
                    None => continue,
                },
            };
            slice = Some(s);
            let idc = s.filter.0;
            if idc == 1 {
                continue;
            }
            let usable = |n: &&MbInfo| n.flags & CONCEALED == 0 && n.slice != 0 && (idc != 2 || n.slice == cur.slice);
            let left = if x > 0 { Some(&row[x - 1]).filter(usable) } else { None };
            let top = above.get(x).filter(usable);
            // SAFETY: the processor is promised by the caller, and what is reached
            // is in the row and was checked above.
            unsafe {
                let (luma, at) = (luma.add(start + 16 * x), cstart + 8 * x);
                let chroma = if colour { [cb.add(at), cr.add(at)] } else { [cb, cr] };
                self.filter_one::<Y>(One { s, cur, left, top, limit, strong: !field, luma, chroma, stride, cstride, colour, single, max });
            }
        }
    }

    /// `filter_alike` for a row of pairs, where each pair is field or frame.
    /// A pair among neighbors of the same kind is filtered as in an ordinary picture,
    /// and the others by `filter_as`.
    ///
    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn filter_pairs<Y: Way>(&self, canvas: &mut Canvas<P>, from: usize, to: usize) {
        let frame = self.frame;
        let g = &frame.geometry;
        let (mbw, max, single) = (frame.mbw, frame.max, self.single);
        let colour = g.chroma == 1;
        assert!(to - from == 2 * mbw);
        let py = from / (2 * mbw);
        // The row of pairs, and the one above if there is one: everything read below.
        let row = 2 * py * mbw;
        let above = if py > 0 { 2 * mbw } else { 0 };
        let (stride, cstride) = (g.stride(0), g.stride(1));
        let mut slice: Option<&SliceCtx> = None;
        for x in 0..mbw {
            for bottom in [false, true] {
                let Canvas { planes: [luma, cb, cr], info } = &mut *canvas;
                let (mbs, first) = (info.data.as_ptr(), info.start);
                assert!(row - above >= first && row + 2 * mbw - first <= info.data.len());
                // SAFETY: checked on the line above, and the positions below are in the two
                // rows of pairs.
                let mb = |n: usize| unsafe { &*mbs.add(n - first) };
                let pair = row + x;
                let half = if bottom { mbw } else { 0 };
                let cur = mb(pair + half);
                if cur.slice == 0 || cur.flags & CONCEALED != 0 {
                    continue;
                }
                let s = match slice.filter(|s| s.id == cur.slice) {
                    Some(s) => s,
                    None => match self.slices.get(usize::from(cur.slice) - 1) {
                        Some(s) => s,
                        None => continue,
                    },
                };
                slice = Some(s);
                let idc = s.filter.0;
                if idc == 1 {
                    continue;
                }
                let field = cur.flags & FIELD != 0;
                let alike = |n: usize| (mb(n).flags & FIELD != 0) == field;
                // The lower frame macroblock in a pair is against the upper one.
                let inner = bottom && !field;
                if (x > 0 && !alike(pair - 1)) || (!inner && above > 0 && !alike(pair - above)) {
                    // SAFETY: promised by the caller.
                    unsafe { self.filter_as::<Y>(canvas, from + 2 * x + usize::from(bottom)) };
                    continue;
                }
                // A pair is in the same slice, so it is enough to check one of the two.
                let usable = |n: usize| Some(mb(n)).filter(|n| n.flags & CONCEALED == 0 && n.slice != 0 && (idc != 2 || n.slice == cur.slice));
                let left = if x > 0 { usable(pair - 1).map(|_| mb(pair - 1 + half)) } else { None };
                let top = if inner {
                    usable(pair)
                } else if above > 0 {
                    usable(pair - above + if field { half } else { mbw })
                } else {
                    None
                };
                // Everything the filter reaches: the row of pairs, and four samples above it in
                // each field if there is a row there.
                let up = usize::from(above > 0);
                let start = 32 * py * stride - luma.start;
                assert!(start >= up * 8 * stride && start + 32 * stride <= luma.data.len());
                let cstart = if colour { 16 * py * cstride - cb.start } else { 0 };
                if colour {
                    assert!(cb.start == cr.start && cstart >= up * 4 * cstride && cstart + 16 * cstride <= cb.data.len().min(cr.data.len()));
                }
                // Like `place`, without recomputing what is the same for the whole row.
                let step = 1 + usize::from(field);
                let (down, cdown) = if !bottom { (0, 0) } else if field { (stride, cstride) } else { (16 * stride, 8 * cstride) };
                // SAFETY: the processor is promised by the caller, and the bounds are
                // checked above.
                unsafe {
                    let luma = luma.data.as_mut_ptr().add(start + down + 16 * x);
                    let at = if colour { cstart + cdown + 8 * x } else { 0 };
                    let chroma = [cb.data.as_mut_ptr().add(at), cr.data.as_mut_ptr().add(at)];
                    let limit = if field { 2 } else { 4 };
                    let (stride, cstride) = (stride * step, cstride * step);
                    self.filter_one::<Y>(One { s, cur, left, top, limit, strong: !field, luma, chroma, stride, cstride, colour, single, max });
                }
            }
        }
    }

    /// All edges in a macroblock whose neighbors are of the same kind.
    ///
    /// # Safety
    /// The processor must support `Y`, and the macroblock be readable and writable with
    /// four samples in the directions that have a neighbor.
    #[inline(always)]
    unsafe fn filter_one<Y: Way>(&self, one: One<P>) {
        let One { s, cur, left, top, limit, strong, luma, chroma, stride, cstride, colour, single, max } = one;
        // The strengths for the four vertical edges and the four horizontal ones, with
        // one byte for each block along the edge.
        let mut upright = [0u32; 4];
        let mut level = [0u32; 4];
        const THREE: u32 = 0x0303_0303;
        if cur.flags & INTRA != 0 {
            upright = [if left.is_some() { HARD } else { 0 }, THREE, THREE, THREE];
            // Only frames filter their top edge with full strength.
            level = [if top.is_none() { 0 } else if strong { HARD } else { THREE }, THREE, THREE, THREE];
        } else {
            let intra = |n: Option<&MbInfo>| n.is_some_and(|n| n.flags & INTRA != 0);
            let (left_intra, top_intra) = (intra(left), intra(top));
            let (beside, over) = (left.filter(|_| !left_intra), top.filter(|_| !top_intra));
            let nz = u32::from(cur.nz);
            let mut coded = [nz | (nz & 0x7777) << 1, nz | nz << 4];
            let mut whole = cur.flags & WHOLE != 0;
            if let Some(p) = beside {
                coded[0] |= u32::from(p.nz) >> 3 & 0x1111;
                whole &= p.flags & WHOLE != 0;
            }
            if let Some(p) = over {
                coded[1] |= u32::from(p.nz) >> 12;
                whole &= p.flags & WHOLE != 0;
            }
            let mut moved = if whole {
                // A single motion in each macroblock.
                // SAFETY: promised by the caller.
                let differ = |p: Option<&MbInfo>| p.is_some_and(|p| unsafe { Y::go(DifferWhole { p, q: cur, limit }) });
                (0x1111 * u32::from(differ(beside)), 15 * u32::from(differ(over)))
            } else {
                let around = surroundings(cur, beside, over, single);
                // SAFETY: promised by the caller.
                unsafe { Y::call(Compare { around: &around, limit, single }) }
            };
            if beside.is_none() {
                (coded[0], moved.0) = (coded[0] & !0x1111, moved.0 & !0x1111);
            }
            if over.is_none() {
                (coded[1], moved.1) = (coded[1] & !15, moved.1 & !15);
            }
            if cur.flags & T8X8 != 0 {
                // Only the edges around 8x8 blocks.
                (coded, moved) = ([coded[0] & 0x5555, coded[1] & 0x0f0f], (moved.0 & 0x5555, moved.1 & 0x0f0f));
            }
            let any = [coded[0] | moved.0, coded[1] | moved.1];
            if any[0] & 0xffff != 0 {
                for (e, bs) in upright.iter_mut().enumerate() {
                    *bs = column_bytes(coded[0] >> e) + column_bytes(any[0] >> e);
                }
            }
            if any[1] & 0xffff != 0 {
                for (e, bs) in level.iter_mut().enumerate() {
                    *bs = row_bytes(coded[1] >> (4 * e)) + row_bytes(any[1] >> (4 * e));
                }
            }
            if left_intra {
                upright[0] = HARD;
            }
            if top_intra {
                level[0] = if strong { HARD } else { THREE };
            }
        }
        if cur.flags & (T8X8 | INTRA) == T8X8 | INTRA {
            (upright[1], upright[3], level[1], level[3]) = (0, 0, 0, 0);
        }
        if (upright, level) == ([0; 4], [0; 4]) {
            return;
        }
        let qp = i32::from(cur.qp);
        let inner = self.limits(s, qp, qp);
        macro_rules! filter {
            ($bs:ident, $beside:ident, $level:literal, $step:expr, $cstep:expr) => {
                if $bs != [0; 4] {
                    let mut t = match $beside {
                        Some(p) if p.qp != cur.qp => self.limits(s, p.qp.into(), qp),
                        _ => inner,
                    };
                    for (e, bs) in $bs.into_iter().enumerate() {
                        if e == 1 {
                            t = inner;
                        }
                        if bs == 0 {
                            continue;
                        }
                        // SAFETY: the processor is promised by the caller.
                        // An edge with the neighbor exists only when the neighbor does.
                        unsafe {
                            if !t[0].idle() {
                                let at = luma.add(4 * e * $step);
                                deblock::whole::<Y, P, $level, false>(Whole { at: [at; 2], stride, bs, t: [t[0]; 2], max });
                            }
                            if colour && e % 2 == 0 && !(t[1].idle() && t[2].idle()) {
                                let at = 2 * e * $cstep;
                                deblock::whole::<Y, P, $level, true>(Whole { at: chroma.map(|plane| plane.add(at)), stride: cstride, bs, t: [t[1], t[2]], max });
                            }
                        }
                    }
                }
            };
        }
        filter!(upright, left, false, 1, 1);
        filter!(level, top, true, stride, cstride);
    }

    /// # Safety
    /// The processor must support `Y`.
    #[inline(always)]
    unsafe fn filter_as<Y: Way>(&self, canvas: &mut Canvas<P>, addr: usize) {
        let frame = self.frame;
        let mbw = frame.mbw;
        let mut at = self.place(addr, false);
        let index = at.index;
        let Canvas { planes, info } = canvas;
        let mb = |n: usize| &info.data[n - info.start];
        let cur = mb(index);
        if cur.slice == 0 || cur.flags & CONCEALED != 0 {
            return;
        }
        let Some(slice) = self.slices.get(usize::from(cur.slice) - 1) else { return };
        let slice: &SliceCtx = slice;
        let idc = slice.filter.0;
        if idc == 1 {
            return;
        }
        let field = cur.flags & FIELD != 0;
        if frame.mbaff {
            at = self.place(addr, field);
        }
        let limit = if at.interlaced { 2 } else { 4 };
        let intra = cur.flags & INTRA != 0;
        let large = cur.flags & T8X8 != 0;
        let qp = i32::from(cur.qp);
        let inner = self.limits(slice, qp, qp);
        let nothing = Todo { level: false, at: (0, 0), rows: 0, bs: [0; 4], per: 0, t: 0, luma: false, chroma: false };
        let mut plan = Plan { todo: [nothing; 10], count: 0, limits: [inner; 5], kinds: 1 };
        let usable = |n: &MbInfo| n.flags & CONCEALED == 0 && n.slice != 0 && (idc != 2 || n.slice == cur.slice);
        let pair = at.index - if at.bottom { mbw } else { 0 };
        let single = self.single;
        // Places inside the macroblock that nothing can do anything to are left.
        let quiet = inner.iter().all(|t| t.idle());
        // SAFETY: promised by the caller, here and for the other strengths.
        let within = if intra || quiet { [(0, 0); 2] } else { unsafe { inner_strengths::<Y>(cur, limit, single) } };
        let inside = |way: usize, block: usize| (within[way].0 >> block & 1) as u8 + (within[way].1 >> block & 1) as u8;
        // The edge against the macroblock or pair to the left.
        if at.x > 0 {
            let first = if frame.mbaff { pair - 1 } else { at.index - 1 };
            let left = mb(first);
            if !usable(left) {
                // Nothing to filter against.
            } else if frame.mbaff && (left.flags & FIELD != 0) != field {
                // The pair is of another kind: each half of the edge has its
                // own neighbor (table 6-4).
                let other = mb(first + mbw);
                for half in 0..2 {
                    let p = if half == 0 { left } else { other };
                    let mut bs = [0u8; 4];
                    for (group, out) in bs.iter_mut().enumerate() {
                        // Field against frames: each half of the field is
                        // against a whole macroblock. Otherwise every other row.
                        let (pb, qb) = if field { (group, 2 * half + group / 2) } else { (group / 2 + 2 * usize::from(at.bottom), group) };
                        *out = if intra || p.flags & INTRA != 0 { 4 } else { mixed(p, pb * 4 + 3, cur, qb * 4) };
                    }
                    let t = plan.limits(self.limits(slice, p.qp.into(), qp));
                    if field {
                        let half_rows = frame.geometry.chroma_height() / 2;
                        plan.push(self.upright(&at, 0, (8 * half * at.step, half_rows * half * at.step), at.step, bs, 2, t));
                    } else {
                        plan.push(self.upright(&at, 0, (half, half), 2, bs, 2, t));
                    }
                }
            } else {
                let p = if frame.mbaff && at.bottom { mb(first + mbw) } else { left };
                let mut bs = [4u8; 4];
                if !intra && p.flags & INTRA == 0 {
                    bs = unsafe { strengths::<Y>(p, [3, 7, 11, 15], cur, [0, 4, 8, 12], limit, single) };
                }
                if bs != [0; 4] {
                    let t = plan.limits(self.limits(slice, p.qp.into(), qp));
                    plan.push(self.upright(&at, 0, (0, 0), at.step, bs, 4, t));
                }
            }
        }
        // Vertical edges inside the macroblock.
        for e in 1..4 {
            if large && e % 2 == 1 {
                continue;
            }
            let bs = if intra { [3; 4] } else { [inside(0, e), inside(0, 4 + e), inside(0, 8 + e), inside(0, 12 + e)] };
            if bs != [0; 4] {
                plan.push(self.upright(&at, 4 * e, (0, 0), at.step, bs, 4, 0));
            }
        }
        // The edge upward. A frame below a pair of fields is filtered
        // once against each field.
        let above = |n: usize| Some(mb(n)).filter(|info| usable(info));
        let step = if frame.field.is_some() { 2 * mbw } else { mbw };
        if !frame.mbaff {
            if at.index >= step
                && let Some(p) = above(at.index - step)
            {
                // Only frames filter their top edge with full strength.
                let strong = if frame.field.is_some() { 3 } else { 4 };
                let mut bs = [strong; 4];
                if !intra && p.flags & INTRA == 0 {
                    bs = unsafe { strengths::<Y>(p, [12, 13, 14, 15], cur, [0, 1, 2, 3], limit, single) };
                }
                if bs != [0; 4] {
                    let t = plan.limits(self.limits(slice, p.qp.into(), qp));
                    plan.push(self.level(&at, 0, at.step, 0, bs, t, true));
                }
            }
        } else if !field && at.bottom {
            // The upper one in the same pair.
            if let Some(p) = above(pair) {
                let mut bs = [4u8; 4];
                if !intra && p.flags & INTRA == 0 {
                    bs = unsafe { strengths::<Y>(p, [12, 13, 14, 15], cur, [0, 1, 2, 3], limit, single) };
                }
                if bs != [0; 4] {
                    let t = plan.limits(self.limits(slice, p.qp.into(), qp));
                    plan.push(self.level(&at, 0, 1, 0, bs, t, true));
                }
            }
        } else if pair >= 2 * mbw {
            let up = pair - 2 * mbw;
            let up_field = mb(up).flags & FIELD != 0;
            if !field && up_field {
                for parity in 0..2 {
                    let Some(p) = above(up + parity * mbw) else { continue };
                    let mut bs = [3u8; 4];
                    if !intra && p.flags & INTRA == 0 {
                        for (bx, out) in bs.iter_mut().enumerate() {
                            *out = mixed(p, 12 + bx, cur, bx);
                        }
                    }
                    let t = plan.limits(self.limits(slice, p.qp.into(), qp));
                    plan.push(self.level(&at, 0, 2, parity, bs, t, true));
                }
            } else if let Some(p) = above(if field && up_field && !at.bottom { up } else { up + mbw }) {
                let same = field == up_field;
                let mut bs = [if field { 3u8 } else { 4 }; 4];
                if !intra && p.flags & INTRA == 0 {
                    bs = if same {
                        unsafe { strengths::<Y>(p, [12, 13, 14, 15], cur, [0, 1, 2, 3], limit, single) }
                    } else {
                        std::array::from_fn(|bx| mixed(p, 12 + bx, cur, bx))
                    };
                }
                if bs != [0; 4] {
                    let t = plan.limits(self.limits(slice, p.qp.into(), qp));
                    plan.push(self.level(&at, 0, at.step, 0, bs, t, true));
                }
            }
        }
        // Horizontal edges inside the macroblock. In 4:2:2 chroma is filtered
        // also where luma has a whole 8x8 block.
        for e in 1..4 {
            let luma = !(large && e % 2 == 1);
            if !luma && frame.geometry.chroma != 2 {
                continue;
            }
            let bs = if intra { [3; 4] } else { [inside(1, 4 * e), inside(1, 4 * e + 1), inside(1, 4 * e + 2), inside(1, 4 * e + 3)] };
            if bs != [0; 4] {
                plan.push(self.level(&at, 4 * e, at.step, 0, bs, 0, luma));
            }
        }
        // SAFETY: promised by the caller.
        unsafe { self.filter_all::<Y>(planes, &plan) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::lanes::Work as _;

    #[test]
    fn styrkorna_blir_var_sin_byte() {
        for bits in 0..1u32 << 16 {
            let want = |place: fn(usize) -> usize| u32::from_le_bytes(std::array::from_fn(|i| (bits >> place(i) & 1) as u8));
            assert_eq!(column_bytes(bits), want(|i| 4 * i));
            assert_eq!(row_bytes(bits), want(|i| i));
        }
    }

    #[test]
    fn alla_vägar_jämför_grannarna_lika() {
        let mut seed = 5u32;
        let mut next = move || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            seed >> 16
        };
        let mut seen = 0u32;
        for round in 0..20_000 {
            let mut one = || {
                let base = [-3i16, 8000, i16::MIN, i16::MAX][next() as usize % 4];
                MbInfo {
                    mv: [(); 2].map(|()| [(); 16].map(|()| [(); 2].map(|()| base.wrapping_add((next() % 6) as i16)))),
                    ref_key: [(); 2].map(|()| [(); 4].map(|()| [0, 0, 0x1_0004, super::super::surface::NO_REF][next() as usize % if round % 2 == 0 { 2 } else { 4 }])),
                    ..MbInfo::default()
                }
            };
            let (mut cur, mut left, mut top) = (one(), one(), one());
            // The neighbor is often alike.
            if round % 3 == 0 {
                (left, top) = (MbInfo { ..cur }, MbInfo { ..cur });
            }
            for (limit, single) in [(4, false), (2, false), (4, true)] {
                if single {
                    for m in [&mut cur, &mut left, &mut top] {
                        (m.mv[1], m.ref_key[1]) = ([[0; 2]; 16], [super::super::surface::NO_REF; 4]);
                        m.ref_key[0] = m.ref_key[0].map(|key| key.min(0x1_0004));
                    }
                }
                let around = surroundings(&cur, Some(&left), Some(&top), single);
                // The reference with the old selections.
                let pair = |p: &MbInfo, pick_p: usize, q: usize| u32::from(Differ { p: &moves(p, &[pick_p; 4]), q: &moves(&cur, &[q; 4]), limit, single: false }.plain() != 0) << q;
                let want = (0..16).fold((0, 0), |(a, b), q| {
                    let beside = if q % 4 == 0 { pair(&left, q + 3, q) } else { pair(&cur, q - 1, q) };
                    let over = if q < 4 { pair(&top, q + 12, q) } else { pair(&cur, q - 4, q) };
                    (a | beside, b | over)
                });
                for path in Path::all() {
                    assert_eq!(path.run(Compare { around: &around, limit, single }), want, "{path:?} omgång {round}");
                }
                seen += want.0.count_ones() + want.1.count_ones();
            }
        }
        assert!((200_000..1_800_000).contains(&seen), "{seen}");
    }

    #[test]
    fn alla_vägar_ger_samma_styrka() {
        let mut seed = 9u32;
        let mut next = move || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            seed >> 16
        };
        let mut seen = 0u32;
        for round in 0..20_000 {
            let base = [-3i16, 8000, i16::MIN, i16::MAX][next() as usize % 4];
            let both = [(); 2].map(|()| Moves::<16> {
                mv: [(); 2].map(|()| [(); 16].map(|()| [(); 2].map(|()| base.wrapping_add((next() % 6) as i16)))),
                key: [(); 2].map(|()| [(); 16].map(|()| [0, 0, 0x1_0004, super::super::surface::NO_REF][next() as usize % if round % 2 == 0 { 2 } else { 4 }])),
            });
            for (limit, single) in [(4, false), (2, false), (4, true)] {
                let mut both = [Moves { ..both[0] }, Moves { ..both[1] }];
                if single {
                    // Without B slices list 1 is always empty.
                    for m in &mut both {
                        (m.mv[1], m.key[1]) = ([[0; 2]; 16], [super::super::surface::NO_REF; 16]);
                        m.key[0] = m.key[0].map(|key| key.min(0x1_0004));
                    }
                }
                let [p, q] = &both;
                let four = |m: &Moves<16>| Moves::<4> { mv: m.mv.map(|v| v[..4].try_into().unwrap()), key: m.key.map(|v| v[..4].try_into().unwrap()) };
                let want = lanes::Work::plain(Differ { p, q, limit, single });
                for path in Path::all() {
                    assert_eq!(path.run(Differ { p, q, limit, single }), want, "{path:?} omgång {round}");
                    assert_eq!(path.run(Differ { p: &four(p), q: &four(q), limit, single }), want & 15, "{path:?} omgång {round}");
                }
                seen += want.count_ones();
            }
        }
        assert!((100_000..800_000).contains(&seen), "{seen}");
    }
}
