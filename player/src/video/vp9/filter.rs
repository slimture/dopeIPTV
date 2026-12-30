//! The deblocking filter, which smooths the edges between blocks (8.8).
use super::frame::{Pixel, Raw};
use super::header::Header;
use super::seam::Seams;
use super::simd::{Eight, Engine};
use super::probs::{TX_16X16, TX_4X4, TX_8X8};
use super::tile::{Block, HIGH_8, WIDE_8};

/// The width of the filter at an edge, one byte per unit of eight pixels: 0 is
/// no edge, then 4, 8 and 16 pixels.
const FOUR: u8 = 1;
pub(super) const TWO: u8 = 2;
pub(super) const WHOLE: u8 = 3;

/// The edges in a 64x64 square, in one plane. Each number is a row of units of
/// 8x8 pixels in the plane, with the first unit in the lowest byte.
#[derive(Clone, Copy, Default)]
struct Square {
    /// Vertical: two for each unit, the one at the border and the one in the middle.
    upright: [u128; 8],
    /// Horizontal: two rows for each row of units.
    flat: [u64; 16],
    level: [u64; 8],
    limit: [u64; 8],
}

/// The limits for a strength (8.8.4).
#[derive(Clone, Copy, Default)]
pub struct Limits {
    pub limit: i32,
    pub edge: i32,
    pub thresh: i32,
}

/// A row of 64x64 squares to filter.
#[derive(Default)]
pub struct Rows {
    /// For each square: the luma and the chroma.
    squares: Vec<[Square; 2]>,
    /// The limit for each strength.
    limits: Vec<u8>,
    mi_cols: usize,
    mi_rows: usize,
    row: usize,
    shift: (usize, usize),
    depth: u8,
}

/// The same byte in the `count` first places.
#[inline(always)]
fn fill(value: u8, count: usize) -> u64 {
    (u64::from(value) * 0x0101_0101_0101_0101) & (u64::MAX >> (64 - 8 * count))
}

impl Rows {
    /// `row` is the first row in 8x8 units.
    pub fn begin(&mut self, h: &Header, row: usize) {
        (self.mi_cols, self.mi_rows) = h.mi();
        self.row = row;
        self.shift = (h.format.sx.into(), h.format.sy.into());
        self.depth = h.format.depth;
        self.squares.clear();
        self.squares.resize(self.mi_cols.div_ceil(8), Default::default());
        let sharpness = h.loop_filter.sharpness;
        self.limits.clear();
        self.limits.extend((0..64u8).map(|level| {
            let shift = if sharpness > 4 { 2 } else { u8::from(sharpness > 0) };
            let mut limit = level >> shift;
            if sharpness > 0 {
                limit = limit.min(9u8.saturating_sub(sharpness));
            }
            limit.max(1)
        }));
    }

    /// Adds the edges in a block. The block is within a single square.
    #[inline]
    pub fn add(&mut self, b: &Block) {
        if b.level == 0 {
            return;
        }
        self.plane::<false>(b, (0, 0));
        self.plane::<true>(b, self.shift);
    }

    #[inline(always)]
    fn plane<const COLOUR: bool>(&mut self, b: &Block, (sx, sy): (usize, usize)) {
        let size = usize::from(b.size);
        let (row, col) = (usize::from(b.row), usize::from(b.col));
        let (wide, high) = (WIDE_8[size], HIGH_8[size]);
        let (w, h) = (usize::from(wide).min(self.mi_cols - col), usize::from(high).min(self.mi_rows - row));
        // In the plane's own units: those whose first 8x8 unit is part of the block.
        let units = |from: usize, count: usize, shift: usize| {
            let first = (from & 7).div_ceil(1 << shift);
            (first, ((from & 7) + count).div_ceil(1 << shift) - first)
        };
        let ((x, across), (y, down)) = (units(col, w, sx), units(row, h, sy));
        if across == 0 || down == 0 {
            return;
        }
        let tx = if COLOUR { b.uv_tx } else { b.tx };
        let inside = !b.skip || !b.inter();
        let square = &mut self.squares[col / 8][usize::from(COLOUR)];

        // Vertical edges, the same on all rows of the block.
        let left = col & !7;
        let mut upright = 0u128;
        for i in x..x + across {
            let at = left + (i << sx);
            let mut two = 0;
            if at > 0 {
                two = u16::from(kind(tx, inside, sx, wide, at, self.mi_cols));
            }
            // The middle of the unit: in the chroma plane the next column begins there.
            if tx == TX_4X4 && inside && (sx == 0 || at + 1 < self.mi_cols) {
                two |= u16::from(FOUR) << 8;
            }
            upright |= u128::from(two) << (16 * i);
        }
        let shift = 8 * x;
        let (level, limit) = (fill(b.level, across) << shift, fill(self.limits[usize::from(b.level & 63)], across) << shift);
        let top = self.row;
        // The last half unit in the chroma plane is not filtered inside.
        let half = sx == 1 && left + ((x + across - 1) << 1) + 1 >= self.mi_cols;
        let inner = if across > usize::from(half) { fill(FOUR, across - usize::from(half)) << shift } else { 0 };
        for i in y..(y + down).min(8) {
            square.upright[i] |= upright;
            square.level[i] |= level;
            square.limit[i] |= limit;
            let at = top + (i << sy);
            if at > 0 {
                square.flat[2 * i] |= fill(kind(tx, inside, sy, high, at, self.mi_rows), across) << shift;
            }
            if tx == TX_4X4 && inside && (sy == 0 || at + 1 < self.mi_rows) {
                square.flat[2 * i + 1] |= inner;
            }
        }
    }

    /// Filters a 64x64 square beginning at column `col`. Always sixteen
    /// pixels or more at a time: what reaches outside the picture is not visible and
    /// is never read.
    ///
    /// # Safety
    /// No one else may touch the square and eight pixels above and to
    /// the left of it meanwhile. The processor supports `E`.
    #[inline(always)]
    pub unsafe fn block<P: Pixel, E: Engine<P>>(&self, planes: &[Raw<P>; 3], col: usize) {
        for (index, plane) in planes.iter().enumerate() {
            let (sx, sy) = if index == 0 { (0, 0) } else { self.shift };
            let square = &self.squares[col / 8][usize::from(index > 0)];
            // SAFETY: the squares are within the plane, which has room for whole
            // 64x64 squares, and an edge always has something before it.
            unsafe {
                let at = plane.data.add((self.row * 8 >> sy) * plane.stride + (col * 8 >> sx));
                for y in (0..8 >> sy).step_by(4) {
                    let rows: [u128; 4] = std::array::from_fn(|i| square.upright[y + i]);
                    // The same unit in the four rows.
                    let down = |rows: &[u64; 8], x: usize| (0..4).fold(0, |all, i| all | ((rows[y + i] >> (8 * x)) as u32 & 0xff) << (8 * i));
                    let mut left = rows[0] | rows[1] | rows[2] | rows[3];
                    while left != 0 {
                        let i = left.trailing_zeros() as usize / 8;
                        left &= !(0xff << (8 * i));
                        let kinds = (0..4).fold(0, |all, n| all | ((rows[n] >> (8 * i)) as u32 & 0xff) << (8 * n));
                        let s = Seams { kinds, levels: down(&square.level, i / 2), limits: down(&square.limit, i / 2) };
                        E::seam(at.add(8 * y * plane.stride + 4 * i), plane.stride, true, s, self.depth);
                    }
                }
                for y in 0..16 >> sy {
                    let mut left = square.flat[y];
                    let (mut level, mut limit) = (square.level[y / 2], square.limit[y / 2]);
                    let mut at = at.add(4 * y * plane.stride);
                    while left != 0 {
                        if left as u32 != 0 {
                            E::seam(at, plane.stride, false, Seams { kinds: left as u32, levels: level as u32, limits: limit as u32 }, self.depth);
                        }
                        (left, level, limit) = (left >> 32, level >> 32, limit >> 32);
                        at = at.add(32);
                    }
                }
            }
        }
    }
}

/// How the edge at the start of a unit is to be filtered. `sub` is how much the plane is
/// reduced across the edge, `wide` the block's width in that direction, and `at`
/// the unit's position in the picture, both in 8x8 units.
#[inline(always)]
fn kind(tx: u8, inside: bool, sub: usize, wide: u8, at: usize, total: usize) -> u8 {
    // The position in the plane's own 8x8 units.
    let step = (at & 7) >> sub;
    let size = usize::from(wide).max(1 << sub);
    // The sizes are exact powers of two.
    let block_edge = at & (size - 1) == 0;
    let tx_edge = step & ((1 << tx >> 1).max(1) - 1) == 0;
    if !(block_edge || tx_edge && inside) {
        return 0;
    }
    if tx >= TX_16X16 {
        return if sub == 1 && at == total - 1 { TWO } else { WHOLE };
    }
    if tx == TX_8X8 || step & 3 == 0 { TWO } else { FOUR }
}

/// Up to four units along an edge, with sixteen bits per pixel: two at
/// a time with AVX2 (`double`), otherwise one.
///
/// # Safety
/// As `edge`, for the units that have an edge or are beside one that
/// does, and AVX2 exists if `double`.
#[inline(always)]
pub unsafe fn seam_words<P: Pixel, V: Eight>(at: *mut P, stride: usize, upright: bool, s: Seams, depth: u8, double: bool) {
    let next = if upright { 8 * stride } else { 8 };
    let byte = |values: u32, i: usize| (values >> (8 * i)) as u8;
    let limits = |i: usize| {
        let (level, limit) = (i32::from(byte(s.levels, i)), i32::from(byte(s.limits, i)));
        Limits { limit, edge: 2 * (level + 2) + limit, thresh: level >> 4 }
    };
    for i in [0, 2] {
        let (first, second) = (byte(s.kinds, i), byte(s.kinds, i + 1));
        if first | second == 0 {
            continue;
        }
        let (a, b) = (limits(i), limits(i + 1));
        // SAFETY: promised by the caller.
        unsafe {
            let at = at.add(i * next);
            #[cfg(not(target_arch = "x86_64"))]
            let _ = double;
            #[cfg(target_arch = "x86_64")]
            if double {
                edge_avx2::<P>([at, at.add(next)], stride, upright, [first, second], [&a, &b], depth);
                continue;
            }
            if first != 0 {
                edge::<P, V>([at; 2], stride, upright, [first; 2], [&a; 2], depth);
            }
            if second != 0 {
                edge::<P, V>([at.add(next); 2], stride, upright, [second; 2], [&b; 2], depth);
            }
        }
    }
}

/// The computation in `edge`, with numbers of type `$V`. A macro, because AVX2 can only
/// be inlined in a function that is built for it.
macro_rules! edge_steps {
    ($P:ident, $V:ty, $at:ident, $stride:ident, $upright:ident, $kinds:ident, $l:ident, $depth:ident) => {{
        let up = $depth - 8;
        let all = |v: i32| <$V>::all((v << up) as i16);
        let two = |of: fn(&Limits) -> i32| <$V>::two($l.map(|l| (of(l) << up) as i16));
        // Set for the unit where it applies.
        let which = |of: fn(u8) -> bool| <$V>::two($kinds.map(|kind| -i16::from(of(kind))));
        let far = $kinds.contains(&WHOLE);
        let row = |i: usize| {
            // SAFETY: promised by the caller.
            unsafe { <$V>::load_two($at.map(|at| at.offset((i as isize - 8) * $stride as isize).cast_const())) }
        };
        let columns = |x: isize| {
            // SAFETY: promised by the caller.
            <$V>::turn(std::array::from_fn(|y| unsafe { <$V>::load_two($at.map(|at| at.add(y * $stride).offset(x).cast_const())) }))
        };
        let near: [$V; 8] = if $upright { columns(-4) } else { std::array::from_fn(|i| row(i + 4)) };
        let [p3, p2, p1, p0, q0, q1, q2, q3] = near;
        let (inner_p, inner_q) = (p1.apart(p0), q1.apart(q0));
        let steps = p3.apart(p2).most(p2.apart(p1)).most(inner_p).most(inner_q).most(q2.apart(q1)).most(q3.apart(q2));
        let across = p0.apart(q0);
        let across = across.plus(across).plus(p1.apart(q1).down::<1>());
        // Set where nothing is to be done.
        let still = steps.above(two(|l| l.limit)).or(across.above(two(|l| l.edge))).or(which(|kind| kind == 0));
        let one = all(1);
        let moving = <$V>::all(-1).without(still);
        if !moving.any() {
            return;
        }
        let flat = |values: [$V; 4], middle: $V| {
            values.iter().fold(<$V>::all(0), |most, v| most.most(v.apart(middle)))
        };
        let mut flat3 = <$V>::all(0);
        if $kinds[0].max($kinds[1]) > FOUR {
            let most = flat([p1, p2, p3, p3], p0).most(flat([q1, q2, q3, q3], q0));
            flat3 = moving.without(most.above(one)).and(which(|kind| kind > FOUR));
        }
        // 8.8.5.2
        let high = inner_p.most(inner_q).above(two(|l| l.thresh));
        let half = all(0x80);
        let (low, top) = (<$V>::all(0).minus(half), half.minus(<$V>::all(1)));
        let clamp = |v: $V| v.most(low).least(top);
        let [ps1, ps0, qs0, qs1] = [p1, p0, q0, q1].map(|v| v.minus(half));
        let apart = qs0.minus(ps0);
        let filter = clamp(ps1.minus(qs1)).and(high);
        let filter = clamp(filter.plus(apart).plus(apart).plus(apart)).without(still);
        let (a, b) = (clamp(filter.plus(<$V>::all(4))).down::<3>(), clamp(filter.plus(<$V>::all(3))).down::<3>());
        let c = a.plus(<$V>::all(1)).down::<1>().without(high);
        let [n1, n0, m0, m1] = [ps1.plus(c), ps0.plus(b), qs0.minus(a), qs1.minus(c)].map(|v| clamp(v).plus(half));
        let mut out = [p3, p2, n1, n0, m0, m1, q2, q3];
        let store = |i: isize, v: $V| {
            // SAFETY: promised by the caller.
            unsafe { v.store_two($at.map(|at| at.offset(i * $stride as isize))) }
        };
        let save = |x: isize, block: [$V; 8]| {
            for (y, v) in <$V>::turn(block).into_iter().enumerate() {
                // SAFETY: promised by the caller.
                unsafe { v.store_two($at.map(|at| at.add(y * $stride).offset(x))) };
            }
        };
        if !flat3.any() {
            if $upright {
                // SAFETY: promised by the caller.
                unsafe { <$V>::put_four(out, $at.map(|at| at.sub(4)), $stride) };
            } else {
                store(-2, n1);
                store(-1, n0);
                store(0, m0);
                store(1, m1);
            }
            return;
        }
        wide::<$V, 8, 3>(&near, &mut out, flat3);
        if far {
            // The outermost pixels are seldom needed, and are fetched only now.
            let (far_p, far_q): ([$V; 4], [$V; 4]) = if $upright {
                let ([a, b, c, d, ..], [.., e, f, g, h]) = (columns(-8), columns(0));
                ([a, b, c, d], [e, f, g, h])
            } else {
                (std::array::from_fn(row), std::array::from_fn(|i| row(i + 12)))
            };
            let most = flat(far_p, p0).most(flat(far_q, q0));
            let flat7 = flat3.without(most.above(one)).and(which(|kind| kind == WHOLE));
            if flat7.any() {
                let ([a, b, c, d], [e, f, g, h]) = (far_p, far_q);
                let old = [a, b, c, d, p3, p2, p1, p0, q0, q1, q2, q3, e, f, g, h];
                let [r3, r2, r1, r0, s0, s1, s2, s3] = out;
                let mut new = [a, b, c, d, r3, r2, r1, r0, s0, s1, s2, s3, e, f, g, h];
                wide::<$V, 16, 7>(&old, &mut new, flat7);
                if $upright {
                    save(-8, std::array::from_fn(|i| new[i]));
                    save(0, std::array::from_fn(|i| new[8 + i]));
                } else {
                    for i in 1..15 {
                        store(i as isize - 8, new[i]);
                    }
                }
                return;
            }
        }
        if $upright {
            save(-4, out);
        } else {
            for i in 1..7 {
                store(i as isize - 4, out[i]);
            }
        }
    }};
}

/// Filters eight pixels along an edge (8.8.5): vertical if `upright`. When
/// `V` is two times eight numbers, eight from each place in `at` are filtered,
/// otherwise only from the first.
///
/// # Safety
/// Eight pixels on each side must exist, four when none of `kinds` is `WHOLE`.
#[inline(always)]
unsafe fn edge<P: Pixel, V: Eight>(at: [*mut P; 2], stride: usize, upright: bool, kinds: [u8; 2], l: [&Limits; 2], depth: u8) {
    edge_steps!(P, V, at, stride, upright, kinds, l, depth)
}

/// `edge` with two times eight numbers.
///
/// # Safety
/// As `edge`, and AVX2 exists.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn edge_avx2<P: Pixel>(at: [*mut P; 2], stride: usize, upright: bool, kinds: [u8; 2], l: [&Limits; 2], depth: u8) {
    edge_steps!(P, super::x86::Sixteen, at, stride, upright, kinds, l, depth)
}

/// 8.8.5.3: the average of the `2 * REACH + 1` pixels around each pixel and
/// the pixel itself, where the mask is set. The edge is in the middle of `from`, and `TWICE` is
/// `2 * REACH + 2`. With `while`, so that the compiler unrolls everything.
#[inline(always)]
fn wide<V: Eight, const TWICE: usize, const REACH: usize>(from: &[V; TWICE], to: &mut [V; TWICE], mask: V) {
    // The window moves one pixel at a time, and outside it is the last pixel. With
    // twelve bits all sixteen bits are needed in the sum, unsigned.
    let mut sum = V::all(REACH as i16 + 1);
    let mut j = 0;
    while j < REACH {
        sum = sum.plus(from[0]);
        j += 1;
    }
    j = 1;
    while j <= REACH + 1 {
        sum = sum.plus(from[j]);
        j += 1;
    }
    let mut i = 1;
    while i < TWICE - 1 {
        let total = sum.plus(from[i]);
        let mean = if REACH == 3 { total.down_plain::<3>() } else { total.down_plain::<4>() };
        to[i] = to[i].choose(mean, mask);
        let (new, old) = (i + REACH + 1, i.saturating_sub(REACH));
        sum = sum.plus(from[if new < TWICE { new } else { TWICE - 1 }]).minus(from[old]);
        i += 1;
    }
}
