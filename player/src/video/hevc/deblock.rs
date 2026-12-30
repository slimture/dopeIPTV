//! The deblocking filter (ITU-T H.265, 8.7.2), one CTU row at a time.
use super::ctu::{CODED, CU_NO_FILTER, Dec, INTRA, MvField, PU_LEFT, PU_TOP, TU_LEFT, TU_TOP};
#[cfg(target_arch = "aarch64")]
use super::deblock_neon;
use super::frame::Pixel;
use super::step::{self, Step};
use super::tables::QPC;
use crate::video::lanes::{Lanes, Work};
use std::array::from_fn;

/// Table 8-12: β′ for Q from 0 to 51.
static BETA: [u8; 52] = [
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 20, 22, 24, 26, 28, 30, 32, 34,
    36, 38, 40, 42, 44, 46, 48, 50, 52, 54, 56, 58, 60, 62, 64,
];

/// Table 8-12: tC′ for Q from 0 to 53.
static TC: [u8; 54] = [
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 5, 5, 6, 6, 7, 8,
    9, 10, 11, 13, 14, 16, 18, 20, 22, 24,
];

/// The marks for the first eight squares, one byte each with the first lowest.
/// If there are fewer the rest is zero.
#[inline(always)]
fn marked(flags: &[u8]) -> u64 {
    match flags.first_chunk::<8>() {
        Some(eight) => u64::from_le_bytes(*eight),
        None => flags.iter().rev().fold(0, |all, &flag| all << 8 | u64::from(flag)),
    }
}

/// bS for eight edges in a row (8.7.2.4), as far as the marks reach, one byte each.
/// `p` and `q` are the marks on either side, `open` has a one for each edge that
/// may be filtered, and `edges` are the marks for a transform edge and for a
/// prediction edge. The second answer has a one where the motion gets to decide.
#[inline(always)]
fn strengths(p: u64, q: u64, open: u64, [transform, prediction]: [u8; 2]) -> (u64, u64) {
    const ONES: u64 = 0x0101_0101_0101_0101;
    let has = |all: u64, mark: u8| all >> mark.trailing_zeros() & ONES;
    let transform = has(q, transform) & open;
    let edge = transform | has(q, prediction) & open;
    let intra = has(p | q, INTRA) & edge;
    let coded = has(p | q, CODED) & transform & !intra;
    (intra << 1 | coded, edge & !(intra | coded))
}

/// Does the motion in two blocks differ so much that the edge must be filtered (8.7.2.4)?
#[inline]
fn motion_differs(a: &MvField, b: &MvField) -> bool {
    // A list that is not used always has the same picture, 255, and the zero vector.
    // It is then enough to pair up the lists, straight or crosswise.
    let straight = a.pic == b.pic;
    // The common case: both sides belong to the same block.
    if straight && a.mv == b.mv {
        return false;
    }
    let crossed = a.pic == [b.pic[1], b.pic[0]];
    let far = |x: i16, y: i16| (i32::from(x) - i32::from(y) + 3) as u32 > 6;
    let apart = |x: [i16; 2], y: [i16; 2]| far(x[0], y[0]) | far(x[1], y[1]);
    (!straight | apart(a.mv[0], b.mv[0]) | apart(a.mv[1], b.mv[1])) & (!crossed | apart(a.mv[0], b.mv[1]) | apart(a.mv[1], b.mv[0]))
}

/// 8.7.2.5.3, 8.7.2.5.4, 8.7.2.5.6 and 8.7.2.5.7 for four lines across
/// an edge. `at` is q0 on the first line, `across` the step across
/// the edge and `along` the step along it.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn luma_edge<P: Pixel>(data: &mut [P], at: usize, across: usize, along: usize, beta: i32, tc: i32, no_p: bool, no_q: bool, most: i32) {
    let get = |data: &[P], line: usize, i: usize| data[at + line * along + i * across].to_i32();
    let before = |data: &[P], line: usize, i: usize| data[at + line * along - (i + 1) * across].to_i32();
    let bend = |a: i32, b: i32, c: i32| (a - 2 * b + c).abs();
    let (dp0, dp3) = (bend(before(data, 0, 2), before(data, 0, 1), before(data, 0, 0)), bend(before(data, 3, 2), before(data, 3, 1), before(data, 3, 0)));
    let (dq0, dq3) = (bend(get(data, 0, 2), get(data, 0, 1), get(data, 0, 0)), bend(get(data, 3, 2), get(data, 3, 1), get(data, 3, 0)));
    if dp0 + dq0 + dp3 + dq3 >= beta {
        return;
    }
    let flat = |data: &[P], line: usize, dpq: i32| {
        let (p0, p3, q0, q3) = (before(data, line, 0), before(data, line, 3), get(data, line, 0), get(data, line, 3));
        2 * dpq < beta >> 2 && (p3 - p0).abs() + (q0 - q3).abs() < beta >> 3 && (p0 - q0).abs() < (5 * tc + 1) >> 1
    };
    let strong = flat(data, 0, dp0 + dq0) && flat(data, 3, dp3 + dq3);
    let side = (beta + (beta >> 1)) >> 3;
    let (more_p, more_q) = (dp0 + dp3 < side, dq0 + dq3 < side);
    for line in 0..4 {
        let base = at + line * along;
        let p = [0, 1, 2, 3].map(|i| data[base - (i + 1) * across].to_i32());
        let q = [0, 1, 2, 3].map(|i| data[base + i * across].to_i32());
        if strong {
            let near = |value: i32, old: i32| P::from_i32(value.clamp(old - 2 * tc, old + 2 * tc));
            if !no_p {
                data[base - across] = near((p[2] + 2 * p[1] + 2 * p[0] + 2 * q[0] + q[1] + 4) >> 3, p[0]);
                data[base - 2 * across] = near((p[2] + p[1] + p[0] + q[0] + 2) >> 2, p[1]);
                data[base - 3 * across] = near((2 * p[3] + 3 * p[2] + p[1] + p[0] + q[0] + 4) >> 3, p[2]);
            }
            if !no_q {
                data[base] = near((p[1] + 2 * p[0] + 2 * q[0] + 2 * q[1] + q[2] + 4) >> 3, q[0]);
                data[base + across] = near((p[0] + q[0] + q[1] + q[2] + 2) >> 2, q[1]);
                data[base + 2 * across] = near((p[0] + q[0] + q[1] + 3 * q[2] + 2 * q[3] + 4) >> 3, q[2]);
            }
        } else {
            let delta = (9 * (q[0] - p[0]) - 3 * (q[1] - p[1]) + 8) >> 4;
            if delta.abs() >= tc * 10 {
                continue;
            }
            let delta = delta.clamp(-tc, tc);
            let half = tc >> 1;
            if !no_p {
                data[base - across] = P::from_i32((p[0] + delta).clamp(0, most));
                if more_p {
                    let change = ((((p[2] + p[0] + 1) >> 1) - p[1] + delta) >> 1).clamp(-half, half);
                    data[base - 2 * across] = P::from_i32((p[1] + change).clamp(0, most));
                }
            }
            if !no_q {
                data[base] = P::from_i32((q[0] - delta).clamp(0, most));
                if more_q {
                    let change = ((((q[2] + q[0] + 1) >> 1) - q[1] - delta) >> 1).clamp(-half, half);
                    data[base + across] = P::from_i32((q[1] + change).clamp(0, most));
                }
            }
        }
    }
}

/// 8.7.2.5.5 and 8.7.2.5.8 for four lines.
#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn chroma_edge<P: Pixel>(data: &mut [P], at: usize, across: usize, along: usize, tc: i32, no_p: bool, no_q: bool, most: i32) {
    for line in 0..4 {
        let base = at + line * along;
        let (p1, p0) = (data[base - 2 * across].to_i32(), data[base - across].to_i32());
        let (q0, q1) = (data[base].to_i32(), data[base + across].to_i32());
        let delta = ((((q0 - p0) << 2) + p1 - q1 + 4) >> 3).clamp(-tc, tc);
        if !no_p {
            data[base - across] = P::from_i32((p0 + delta).clamp(0, most));
        }
        if !no_q {
            data[base] = P::from_i32((q0 - delta).clamp(0, most));
        }
    }
}

/// The most lines in an `Edge`.
const LINES: usize = 16;

/// An edge, or several in a row, of 4 to 16 lines in total. Four lines
/// at a time belong together and have the same limits.
struct Edge<'a, P> {
    data: &'a mut [P],
    /// q0 on the first line.
    at: usize,
    stride: usize,
    /// The edge is horizontal, so the lines are next to each other in the row.
    level: bool,
    luma: bool,
    lines: usize,
    /// beta 0 means that the four lines are not filtered. In the color only
    /// tc applies, and there it is 0 that means that.
    beta: [[i16; 4]; LINES / 4],
    tc: [[i16; 4]; LINES / 4],
    /// All bits set where the side must be left alone.
    keep_p: [[i16; 4]; LINES / 4],
    keep_q: [[i16; 4]; LINES / 4],
    depth: u32,
}

impl<P: Pixel> Work for Edge<'_, P> {
    type Out = ();

    fn plain(mut self) {
        for four in 0..self.lines / 4 {
            self.simple(four);
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(mut self) {
        let (stride, lines) = (self.stride, self.lines);
        let reach = if self.luma { 4 } else { 2 };
        assert!(lines <= LINES && lines.is_multiple_of(4));
        // Horizontal edges read `reach` rows on each side, and vertical ones
        // always four pixels.
        if self.level {
            assert!(self.at >= reach * stride && self.at + (reach - 1) * stride + lines <= self.data.len());
        } else {
            assert!(self.at >= 4 && self.at + (lines - 1) * stride + 4 <= self.data.len() && stride >= 8);
        }
        let mut line = 0;
        // SAFETY: the processor is guaranteed by the caller. The bounds are
        // checked above, and `line` and the register fit in `lines`.
        unsafe {
            if self.level && V::N > 8 && lines == V::N {
                self.level::<V>(0);
                return;
            }
            while line + 8 <= lines {
                if self.level { self.level::<H>(line) } else { self.upright::<H>(line) }
                line += 8;
            }
        }
        if line < lines {
            self.simple(line / 4);
        }
    }
}

impl<P: Pixel> Edge<'_, P> {
    /// Four lines with the plain code.
    fn simple(&mut self, four: usize) {
        let (across, along) = if self.level { (self.stride, 1) } else { (1, self.stride) };
        let [beta, tc, keep_p, keep_q] = [&self.beta, &self.tc, &self.keep_p, &self.keep_q].map(|all| i32::from(all[four][0]));
        let (at, most) = (self.at + four * 4 * along, (1 << self.depth) - 1);
        if self.luma {
            luma_edge(self.data, at, across, along, beta, tc, keep_p != 0, keep_q != 0, most);
        } else {
            chroma_edge(self.data, at, across, along, tc, keep_p != 0, keep_q != 0, most);
        }
    }

    /// The numbers in `all` for the lines from `line`.
    ///
    /// # Safety
    /// `line + L::N` may be at most `LINES`.
    #[inline(always)]
    unsafe fn limits<L: Lanes>(all: &[[i16; 4]; LINES / 4], line: usize) -> L {
        // SAFETY: guaranteed by the caller.
        unsafe { L::read(all.as_ptr().cast::<i16>().add(line)) }
    }

    /// # Safety
    /// The bounds are those that `run` checks, for the lines from `line` and
    /// `L::N` onwards.
    #[inline(always)]
    unsafe fn level<L: Lanes>(&mut self, line: usize) {
        let stride = self.stride;
        // SAFETY: guaranteed by the caller.
        unsafe {
            let at = self.data.as_mut_ptr().add(self.at + line);
            if self.luma {
                let top = at.sub(4 * stride);
                let mut rows = [L::all(0); 8];
                for (y, row) in rows.iter_mut().enumerate() {
                    *row = L::read_dots(top.add(y * stride));
                }
                if self.luma_lines(&mut rows, line) {
                    for (y, row) in rows.iter().enumerate().take(7).skip(1) {
                        row.write_dots(top.add(y * stride));
                    }
                }
            } else {
                let top = at.sub(2 * stride);
                let mut rows = [L::all(0); 4];
                for (y, row) in rows.iter_mut().enumerate() {
                    *row = L::read_dots(top.add(y * stride));
                }
                self.chroma_lines(&mut rows, line);
                rows[1].write_dots(top.add(stride));
                rows[2].write_dots(top.add(2 * stride));
            }
        }
    }

    /// Eight rows are transposed, so that the lines lie as in `level`.
    ///
    /// # Safety
    /// Like `level`, with `L::N` 8.
    #[inline(always)]
    unsafe fn upright<L: Lanes>(&mut self, line: usize) {
        let stride = self.stride;
        // SAFETY: guaranteed by the caller.
        unsafe {
            let left = self.data.as_mut_ptr().add(self.at + line * stride).sub(4);
            let mut rows = Self::read_turned::<L>(left, stride);
            if self.luma {
                if !self.luma_lines(&mut rows, line) {
                    return;
                }
            } else {
                let mut middle = [rows[2], rows[3], rows[4], rows[5]];
                self.chroma_lines(&mut middle, line);
                (rows[3], rows[4]) = (middle[1], middle[2]);
            }
            Self::write_turned(rows, left, stride);
        }
    }

    /// Eight pixels on eight rows, transposed.
    ///
    /// # Safety
    /// They must be readable, and `L::N` is 8.
    #[inline(always)]
    unsafe fn read_turned<L: Lanes>(from: *const P, stride: usize) -> [L; 8] {
        // SAFETY: guaranteed by the caller.
        unsafe {
            #[cfg(target_arch = "aarch64")]
            if P::BYTES == 1 {
                let columns = deblock_neon::columns(from.cast(), stride);
                return from_fn(|x| L::read(columns[x].as_ptr()));
            }
            L::turn8(from_fn(|y| L::read_dots(from.add(y * stride))))
        }
    }

    /// Writes back what `read_turned` read.
    ///
    /// # Safety
    /// Like `read_turned`, for writing.
    #[inline(always)]
    unsafe fn write_turned<L: Lanes>(rows: [L; 8], to: *mut P, stride: usize) {
        // SAFETY: guaranteed by the caller.
        unsafe {
            #[cfg(target_arch = "aarch64")]
            if P::BYTES == 1 {
                let mut columns = [[0i16; 8]; 8];
                for (row, column) in rows.into_iter().zip(&mut columns) {
                    row.write(column.as_mut_ptr());
                }
                return deblock_neon::put_columns(&columns, to.cast(), stride);
            }
            for (y, row) in L::turn8(rows).into_iter().enumerate() {
                row.write_dots(to.add(y * stride));
            }
        }
    }

    /// The same thing as `luma_edge`. The rows are p3 to p0 and q0 to q3.
    /// The answer is whether anything changed.
    ///
    /// # Safety
    /// Like `limits`.
    #[inline(always)]
    unsafe fn luma_lines<L: Lanes>(&self, rows: &mut [L; 8], line: usize) -> bool {
        // SAFETY: guaranteed by the caller.
        let (beta, tc) = unsafe { (Self::limits::<L>(&self.beta, line), Self::limits::<L>(&self.tc, line)) };
        let (keep_p, keep_q) = unsafe { (Self::limits::<L>(&self.keep_p, line), Self::limits::<L>(&self.keep_q, line)) };
        let [p3, p2, p1, p0, q0, q1, q2, q3] = *rows;
        // The first and last line of every four decide for all four.
        let dp = p2.minus(p1.plus(p1)).plus(p0).abs();
        let dq = q2.minus(q1.plus(q1)).plus(q0).abs();
        let both = dp.plus(dq);
        let on = beta.above(both.plus(both.swap4()).first4());
        if !on.any() {
            return false;
        }
        let flat = beta.down::<2>().above(both.plus(both));
        let flat = flat.and(beta.down::<3>().above(p3.apart(p0).plus(q0.apart(q3))));
        let five = tc.plus(tc).plus(tc).plus(tc).plus(tc);
        let flat = flat.and(five.plus(L::all(1)).down::<1>().above(p0.apart(q0)));
        let strong = flat.and(flat.swap4()).first4().and(on);
        let weak = on.without(strong);
        let (change_p, change_q) = (on.without(keep_p), on.without(keep_q));
        let mut new = [p2, p1, p0, q0, q1, q2];
        if weak.any() {
            let zero = L::all(0);
            // ( 9 * a - 3 * b + 8 ) >> 4, computed so that it fits in sixteen
            // bits also with twelve-bit pixels.
            let (a, b) = (q0.minus(p0), q1.minus(p1));
            let rest = a.minus(b).minus(b).minus(b).down::<1>();
            let four = a.plus(a).plus(a.plus(a));
            let delta = four.plus(rest).plus(L::all(4)).down::<3>();
            let ten = five.plus(five);
            let small = ten.above(delta.abs()).and(weak);
            let delta = delta.within(zero.minus(tc), tc);
            let half = tc.down::<1>();
            let least = zero.minus(half);
            let most = L::all((1 << self.depth) - 1);
            let side = beta.plus(beta.down::<1>()).down::<3>();
            let more_p = side.above(dp.plus(dp.swap4()).first4()).and(small);
            let more_q = side.above(dq.plus(dq.swap4()).first4()).and(small);
            let one = L::all(1);
            let middle_p = p2.plus(p0).plus(one).down::<1>().minus(p1).plus(delta).down::<1>().within(least, half);
            let middle_q = q2.plus(q0).plus(one).down::<1>().minus(q1).minus(delta).down::<1>().within(least, half);
            new[1] = p1.plus(middle_p.and(more_p)).within(zero, most);
            new[2] = p0.plus(delta.and(small)).within(zero, most);
            new[3] = q0.minus(delta.and(small)).within(zero, most);
            new[4] = q1.plus(middle_q.and(more_q)).within(zero, most);
        }
        if strong.any() {
            let wide = tc.plus(tc);
            let four = L::all(4);
            let middle = p0.plus(q0);
            let (near_p, near_q) = (p2.plus(p1).plus(middle), middle.plus(q1).plus(q2));
            let smooth = [
                p3.plus(p2).plus(p3).plus(p2).plus(near_p).plus(four).down::<3>(),
                near_p.plus(L::all(2)).down::<2>(),
                near_p.plus(p1).plus(middle).plus(q1).plus(four).down::<3>(),
                near_q.plus(q1).plus(middle).plus(p1).plus(four).down::<3>(),
                near_q.plus(L::all(2)).down::<2>(),
                q3.plus(q2).plus(q3).plus(q2).plus(near_q).plus(four).down::<3>(),
            ];
            for ((new, smooth), old) in new.iter_mut().zip(smooth).zip([p2, p1, p0, q0, q1, q2]) {
                *new = new.choose(smooth.within(old.minus(wide), old.plus(wide)), strong);
            }
        }
        *rows = [
            p3,
            p2.choose(new[0], change_p),
            p1.choose(new[1], change_p),
            p0.choose(new[2], change_p),
            q0.choose(new[3], change_q),
            q1.choose(new[4], change_q),
            q2.choose(new[5], change_q),
            q3,
        ];
        true
    }

    /// The same thing as `chroma_edge`. The rows are p1, p0, q0 and q1.
    ///
    /// # Safety
    /// Like `limits`.
    #[inline(always)]
    unsafe fn chroma_lines<L: Lanes>(&self, rows: &mut [L; 4], line: usize) {
        // SAFETY: guaranteed by the caller.
        let (tc, keep_p, keep_q) =
            unsafe { (Self::limits::<L>(&self.tc, line), Self::limits::<L>(&self.keep_p, line), Self::limits::<L>(&self.keep_q, line)) };
        let [p1, p0, q0, q1] = *rows;
        let (zero, most) = (L::all(0), L::all((1 << self.depth) - 1));
        let a = q0.minus(p0);
        let two = a.plus(a);
        let delta = two.plus(two).plus(p1).minus(q1).plus(L::all(4)).down::<3>().within(zero.minus(tc), tc);
        rows[1] = p0.plus(delta.without(keep_p)).within(zero, most);
        rows[2] = q0.minus(delta.without(keep_q)).within(zero, most);
    }
}

impl<P: Pixel> Dec<'_, P> {
    #[inline]
    fn qp_at(&self, x: usize, y: usize) -> i32 {
        i32::from(self.info.qp[(y >> self.log2_min_cb) * self.info.wcb + (x >> self.log2_min_cb)])
    }

    /// tC for a color edge (8-382 to 8-384).
    #[inline]
    fn chroma_tc(&self, c: usize, qp: i32, tc_offset: i32) -> i32 {
        let index = qp + i32::from(if c == 1 { self.pps.cb_qp_offset } else { self.pps.cr_qp_offset });
        let qpc = match index {
            _ if self.chroma != 1 => index.min(51),
            ..30 => index,
            43.. => index - 6,
            _ => i32::from(QPC[index as usize - 30]),
        };
        i32::from(TC[(qpc + 2 + tc_offset).clamp(0, 53) as usize]) << (self.depth_chroma - 8)
    }

    /// Filters all edges in a CTU row: first the vertical ones, then the
    /// horizontal ones, including the top edge of the row. All CTUs in the row and the row above
    /// must be decoded.
    pub(super) fn deblock_row(&mut self, row: usize) {
        let _step = step::enter(Step::Strengths);
        let pic = self.pic;
        let tiles = &self.pps.tiles;
        let ctb = 1usize << self.log2_ctb;
        let (wctb, w4, width) = (self.info.wctb, self.info.w4, self.width);
        let (y0, y1) = (row << self.log2_ctb, ((row + 1) << self.log2_ctb).min(self.height));
        let (w8, rows4, rows8) = (width / 8, (y1 - y0) / 4, (y1 - y0) / 8);
        let exempt = self.sps.pcm.is_some_and(|pcm| pcm.loop_filter_disabled) || self.pps.transquant_bypass_enabled;

        // bS for each piece of edge: vertical edges every eighth pixel in pieces of
        // four rows, horizontal ones every eighth row in pieces of four pixels.
        let mut vertical = std::mem::take(&mut self.info.bs[0]);
        let mut horizontal = std::mem::take(&mut self.info.bs[1]);
        vertical.clear();
        vertical.resize(rows4 * w8, 0);
        horizontal.clear();
        horizontal.resize(rows8 * w4, 0);
        let mut any = false;
        for cx in 0..wctb {
            let rs = row * wctb + cx;
            let slice = self.info.ctb_slice[rs];
            if slice == u32::MAX {
                continue;
            }
            let header = &pic.slices[usize::from(self.info.ctb_segment[rs])].header;
            if header.deblocking_filter_disabled {
                continue;
            }
            let tile_of = |rs: usize| tiles.tile_id[tiles.rs_to_ts[rs] as usize];
            let open = |other: usize| {
                (tiles.loop_filter_across || tile_of(other) == tile_of(rs))
                    && (header.loop_filter_across_slices_enabled || self.info.ctb_slice[other] == slice)
            };
            let left_open = cx > 0 && open(rs - 1);
            let top_open = row > 0 && open(rs - wctb);
            let x0 = cx << self.log2_ctb;
            let x1 = (x0 + ctb).min(width);
            let (first, last) = (x0 >> 2, x1 >> 2);
            let (flags, mvf) = (&self.info.flags[..], &self.info.mvf[..]);
            // The squares where the motion decides, one at a time. The first is at `at` in `mvf`, and
            // the one on the other side of its edge at `other`.
            let moved = |mut bs: u64, mut rest: u64, at: usize, other: usize| {
                while rest != 0 {
                    let bit = rest.trailing_zeros();
                    let unit = bit as usize / 8;
                    bs |= u64::from(motion_differs(&mvf[other.wrapping_add(unit)], &mvf[at + unit])) << bit;
                    rest &= rest - 1;
                }
                bs
            };
            for j in 0..rows4 {
                let line = ((y0 >> 2) + j) * w4;
                let motion = self.info.motion_row((y0 >> 2) + j);
                for part in (first..last).step_by(8) {
                    let q = marked(&flags[line + part..line + last]);
                    // Every other square can have an edge to the left that is to be filtered.
                    let (p, open) = if part > first || left_open {
                        (q << 8 | u64::from(flags[line + part - 1]), 0x0001_0001_0001_0001)
                    } else {
                        (q << 8, 0x0001_0001_0001_0000)
                    };
                    let (bs, rest) = strengths(p, q, open, [TU_LEFT, PU_LEFT]);
                    // The picture's first column has no edge, so `rest` is empty there.
                    let bs = moved(bs, rest, motion + part, (motion + part).wrapping_sub(1));
                    if bs != 0 {
                        any = true;
                        for (i, to) in vertical[j * w8 + part / 2..][..((last - part) / 2).min(4)].iter_mut().enumerate() {
                            *to = (bs >> (16 * i)) as u8;
                        }
                    }
                }
            }
            for j in usize::from(!top_open)..rows8 {
                let line = ((y0 >> 2) + 2 * j) * w4;
                let motion = self.info.motion_row((y0 >> 2) + 2 * j);
                let motion_above = self.info.motion_row((y0 >> 2) + 2 * j - 1);
                for part in (first..last).step_by(8) {
                    let (above, q) = (line - w4, marked(&flags[line + part..line + last]));
                    let (bs, rest) = strengths(marked(&flags[above + part..above + last]), q, 0x0101_0101_0101_0101, [TU_TOP, PU_TOP]);
                    let bs = moved(bs, rest, motion + part, motion_above + part);
                    if bs != 0 {
                        any = true;
                        let count = (last - part).min(8);
                        horizontal[j * w4 + part..][..count].copy_from_slice(&bs.to_le_bytes()[..count]);
                    }
                }
            }
        }
        if any {
            self.deblock_luma(row, &vertical, &horizontal, exempt);
            if self.chroma != 0 {
                self.deblock_chroma(row, &vertical, &horizontal, exempt);
            }
        }
        self.info.bs = [vertical, horizontal];
    }

    /// The slice's beta_offset and tc_offset for the CTU that the pixel lies in.
    #[inline]
    fn offsets(&self, x: usize, y: usize) -> (i32, i32) {
        let rs = (y >> self.log2_ctb) * self.info.wctb + (x >> self.log2_ctb);
        let header = &self.pic.slices[usize::from(self.info.ctb_segment[rs])].header;
        (2 * i32::from(header.beta_offset_div2), 2 * i32::from(header.tc_offset_div2))
    }

    fn deblock_luma(&mut self, row: usize, vertical: &[u8], horizontal: &[u8], exempt: bool) {
        let (w4, width) = (self.info.w4, self.width);
        let (y0, y1) = (row << self.log2_ctb, ((row + 1) << self.log2_ctb).min(self.height));
        let (w8, rows4, rows8) = (width / 8, (y1 - y0) / 4, (y1 - y0) / 8);
        let depth = self.depth_luma;
        // beta and tC, and which sides to leave alone. The slice's numbers apply to
        // the whole CTU, and are looked up when the edge enters the next.
        let (mut tree, mut offsets) = (usize::MAX, (0, 0));
        let mut limits = |dec: &Self, p: (usize, usize), q: (usize, usize), bs: u8| {
            let qp = (dec.qp_at(q.0, q.1) + dec.qp_at(p.0, p.1) + 1) >> 1;
            if tree != q.0 >> dec.log2_ctb {
                (tree, offsets) = (q.0 >> dec.log2_ctb, dec.offsets(q.0, q.1));
            }
            let (beta_offset, tc_offset) = offsets;
            let beta = i16::from(BETA[(qp + beta_offset).clamp(0, 51) as usize]) << (depth - 8);
            let tc = i16::from(TC[(qp + 2 * (i32::from(bs) - 1) + tc_offset).clamp(0, 53) as usize]) << (depth - 8);
            let skip = |x: usize, y: usize| -i16::from(exempt && dec.cu_at(x, y) & CU_NO_FILTER != 0);
            // Without tC nothing changes.
            [if tc == 0 { 0 } else { beta }, tc, skip(p.0, p.1), skip(q.0, q.1)]
        };
        let (path, stride) = (self.path, self.planes[0].stride);
        // Vertical edges eight rows at a time, and horizontal ones sixteen pixels.
        let step = step::enter(Step::EdgeUpright);
        for j in (0..rows4).step_by(2) {
            let y = y0 + 4 * j;
            for x8 in 0..w8 {
                let bs = [vertical[j * w8 + x8], vertical[(j + 1) * w8 + x8]];
                if bs == [0; 2] {
                    continue;
                }
                let x = x8 << 3;
                let mut set = [[[0i16; 4]; 4]; 4];
                for (i, &bs) in bs.iter().enumerate().filter(|(_, bs)| **bs != 0) {
                    let limits = limits(self, (x - 1, y + 4 * i), (x, y + 4 * i), bs);
                    set.iter_mut().zip(limits).for_each(|(set, limit)| set[i] = [limit; 4]);
                }
                let [beta, tc, keep_p, keep_q] = set;
                let data = self.planes[0].rows_mut(y, 8);
                path.run(Edge { data, at: x, stride, level: false, luma: true, lines: 8, beta, tc, keep_p, keep_q, depth });
            }
        }
        drop(step);
        let _step = step::enter(Step::EdgeLevel);
        for j in 0..rows8 {
            let y = y0 + 8 * j;
            for (i, bs) in horizontal[j * w4..(j + 1) * w4].chunks(4).enumerate() {
                if bs.iter().all(|&bs| bs == 0) {
                    continue;
                }
                let x = i << 4;
                let mut set = [[[0i16; 4]; 4]; 4];
                for (i, &bs) in bs.iter().enumerate().filter(|(_, bs)| **bs != 0) {
                    let limits = limits(self, (x + 4 * i, y - 1), (x + 4 * i, y), bs);
                    set.iter_mut().zip(limits).for_each(|(set, limit)| set[i] = [limit; 4]);
                }
                let [beta, tc, keep_p, keep_q] = set;
                let data = self.planes[0].rows_mut(y - 4, 8);
                let (at, lines) = (4 * stride + x, 4 * bs.len());
                path.run(Edge { data, at, stride, level: true, luma: true, lines, beta, tc, keep_p, keep_q, depth });
            }
        }
    }

    /// The color is only filtered where bS is 2, on a grid of eight color pixels.
    fn deblock_chroma(&mut self, row: usize, vertical: &[u8], horizontal: &[u8], exempt: bool) {
        let _step = step::enter(Step::EdgeChroma);
        let (w4, width) = (self.info.w4, self.width);
        let (sx, sy) = (self.sx, self.sy);
        let (y0, y1) = (row << self.log2_ctb, ((row + 1) << self.log2_ctb).min(self.height));
        let w8 = width / 8;
        let depth = self.depth_chroma;
        // tC for the two colors, and which sides to leave alone.
        let limits = |dec: &Self, p: (usize, usize), q: (usize, usize)| {
            let qp = (dec.qp_at(q.0, q.1) + dec.qp_at(p.0, p.1) + 1) >> 1;
            let (_, tc_offset) = dec.offsets(q.0, q.1);
            let skip = |x: usize, y: usize| -i16::from(exempt && dec.cu_at(x, y) & CU_NO_FILTER != 0);
            [dec.chroma_tc(1, qp, tc_offset) as i16, dec.chroma_tc(2, qp, tc_offset) as i16, skip(p.0, p.1), skip(q.0, q.1)]
        };
        let (path, stride) = (self.path, self.planes[1].stride);
        // Vertical edges: every eighth color pixel, in pieces of four color rows,
        // two pieces at a time.
        let (first, last) = (y0 >> sy, y1 >> sy);
        for yc in (first..last).step_by(8) {
            let lines = (last - yc).min(8);
            for xc in (8..width >> sx).step_by(8) {
                let x = xc << sx;
                let mut set = [[[0i16; 4]; 4]; 4];
                let mut any = false;
                for i in 0..lines / 4 {
                    let y = (yc + 4 * i) << sy;
                    if vertical[((y - y0) >> 2) * w8 + (x >> 3)] == 2 {
                        let limits = limits(self, (x - 1, y), (x, y));
                        set.iter_mut().zip(limits).for_each(|(set, limit)| set[i] = [limit; 4]);
                        any = true;
                    }
                }
                if any {
                    let [cb, cr, keep_p, keep_q] = set;
                    for (c, tc) in [(1, cb), (2, cr)] {
                        let data = self.planes[c].rows_mut(yc, lines);
                        path.run(Edge { data, at: xc, stride, level: false, luma: false, lines, beta: tc, tc, keep_p, keep_q, depth });
                    }
                }
            }
        }
        // Horizontal edges: every eighth color row, in pieces of four color pixels,
        // four pieces at a time.
        for yc in (first..last).step_by(8) {
            let y = yc << sy;
            if y == 0 {
                continue;
            }
            for xc in (0..width >> sx).step_by(16) {
                let lines = ((width >> sx) - xc).min(16);
                let mut set = [[[0i16; 4]; 4]; 4];
                let mut any = false;
                for i in 0..lines / 4 {
                    let x = (xc + 4 * i) << sx;
                    if horizontal[((y - y0) >> 3) * w4 + (x >> 2)] == 2 {
                        let limits = limits(self, (x, y - 1), (x, y));
                        set.iter_mut().zip(limits).for_each(|(set, limit)| set[i] = [limit; 4]);
                        any = true;
                    }
                }
                if any {
                    let [cb, cr, keep_p, keep_q] = set;
                    for (c, tc) in [(1, cb), (2, cr)] {
                        let data = self.planes[c].rows_mut(yc - 2, 4);
                        path.run(Edge { data, at: 2 * stride + xc, stride, level: true, luma: false, lines, beta: tc, tc, keep_p, keep_q, depth });
                    }
                }
            }
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::video::lanes::Path;

    /// Edges in both directions with all limits, in smooth and busy pictures.
    fn compare<P: Pixel + std::fmt::Debug>(depth: u32) {
        let mut state = 0x2545_f491_4f6c_dd1du64 + u64::from(depth);
        let mut below = |limit: usize| {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            (state % limit as u64) as usize
        };
        let mut changed = 0;
        for _ in 0..20_000 {
            const STRIDE: usize = 32;
            let (level, luma) = (below(2) == 0, below(2) == 0);
            let lines = 4 * (1 + below(if level { 4 } else { 2 }));
            let reach = if luma { 4 } else { 2 };
            let (height, at) = if level { (2 * reach, reach * STRIDE + 8 * below(3)) } else { (lines, 8 * (1 + below(3))) };
            // How much the pixels differ, and the step across the edge.
            let most = (1i32 << depth) - 1;
            let (noise, step, base) = ([1, 3, 12, 64, 1 << depth][below(5)], below(40) as i32 - 20, below(1 << depth) as i32);
            let picture: Vec<P> = (0..height * STRIDE)
                .map(|i| {
                    let far = if level { i / STRIDE >= reach } else { i % STRIDE >= at };
                    P::from_i32((base + i32::from(far) * step + below(noise) as i32).clamp(0, most))
                })
                .collect();
            let mut sets = [(); 4].map(|()| [[0i16; 4]; 4]);
            for four in 0..4 {
                let (q, t) = (below(52), below(54));
                let limit = [i16::from(BETA[q]) << (depth - 8), i16::from(TC[t]) << (depth - 8), -i16::from(below(8) == 0), -i16::from(below(8) == 0)];
                sets.iter_mut().zip(limit).for_each(|(set, limit)| set[four] = [limit; 4]);
            }
            let [beta, tc, keep_p, keep_q] = sets;
            let mut results = Path::all().into_iter().map(|path| {
                let mut data = picture.clone();
                path.run(Edge { data: &mut data, at, stride: STRIDE, level, luma, lines, beta, tc, keep_p, keep_q, depth });
                (path, data)
            });
            let (_, expected) = results.next().unwrap();
            changed += usize::from(expected != picture);
            for (path, data) in results {
                assert_eq!(data, expected, "{path:?}, vågrät {level}, luma {luma}, {lines} linjer, djup {depth}");
            }
        }
        assert!(changed > 2_000, "bara {changed} kanter ändrades");
    }

    #[test]
    fn alla_vägar_filtrerar_lika() {
        compare::<u8>(8);
        compare::<u16>(9);
        compare::<u16>(10);
        compare::<u16>(12);
    }
}
