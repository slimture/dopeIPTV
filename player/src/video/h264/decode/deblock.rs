//! The filter over block edges (ITU-T H.264, 8.7.2.2 to 8.7.2.4): the
//! calculation itself for a row of samples across an edge. The plain code takes one
//! row at a time and is the reference, and the fast one eight or sixteen.
use super::pixel::Pixel;
use super::tables::{ALPHA, BETA, TC0};
use crate::video::lanes::{Lanes, Path, Way, Work};

/// The thresholds for an edge (8.7.2.2), already scaled by the bit depth.
#[derive(Clone, Copy)]
pub struct Limits {
    pub alpha: i32,
    pub beta: i32,
    /// tC0 for bS 1 to 3.
    pub tc0: [i32; 3],
    /// tC0 plus one for every bS, one for 4 and zero where nothing is to be
    /// done.
    levels: [i16; 8],
}

impl Limits {
    /// `qp` is the average of those of the two macroblocks.
    pub fn new(qp: i32, offset_a: i32, offset_b: i32, depth: u8) -> Self {
        let a = (qp + offset_a).clamp(0, 51) as usize;
        let b = (qp + offset_b).clamp(0, 51) as usize;
        let scale = depth - 8;
        let (alpha, beta) = (i32::from(ALPHA[a]) << scale, i32::from(BETA[b]) << scale);
        let tc0 = [i32::from(TC0[0][a]) << scale, i32::from(TC0[1][a]) << scale, i32::from(TC0[2][a]) << scale];
        let mut levels = [0, tc0[0] as i16 + 1, tc0[1] as i16 + 1, tc0[2] as i16 + 1, 1, 0, 0, 0];
        if alpha == 0 || beta == 0 {
            levels = [0; 8];
        }
        Self { alpha, beta, tc0, levels }
    }

    /// With alpha or beta zero nothing changes.
    #[inline(always)]
    pub fn idle(&self) -> bool {
        self.alpha == 0 || self.beta == 0
    }
}

/// A row of luma samples over an edge. `q0` is the first sample after the edge and
/// `step` the distance between the samples across it.
#[inline(always)]
pub fn luma_line<P: Pixel>(plane: &mut [P], q0: usize, step: usize, bs: u8, t: &Limits, max: i32) {
    let p = |i: usize| plane[q0 - (i + 1) * step].get();
    let q = |i: usize| plane[q0 + i * step].get();
    let (p0, p1, q0v, q1) = (p(0), p(1), q(0), q(1));
    if (p0 - q0v).abs() >= t.alpha || (p1 - p0).abs() >= t.beta || (q1 - q0v).abs() >= t.beta {
        return;
    }
    let (p2, q2) = (p(2), q(2));
    let (ap, aq) = ((p2 - p0).abs() < t.beta, (q2 - q0v).abs() < t.beta);
    if bs < 4 {
        let tc0 = t.tc0[usize::from(bs) - 1];
        let tc = tc0 + i32::from(ap) + i32::from(aq);
        let delta = ((((q0v - p0) << 2) + (p1 - q1) + 4) >> 3).clamp(-tc, tc);
        let middle = (p0 + q0v + 1) >> 1;
        if ap {
            plane[q0 - 2 * step] = P::put(p1 + ((p2 + middle - (p1 << 1)) >> 1).clamp(-tc0, tc0));
        }
        if aq {
            plane[q0 + step] = P::put(q1 + ((q2 + middle - (q1 << 1)) >> 1).clamp(-tc0, tc0));
        }
        plane[q0 - step] = P::clip(p0 + delta, max);
        plane[q0] = P::clip(q0v - delta, max);
    } else {
        let small = (p0 - q0v).abs() < (t.alpha >> 2) + 2;
        let (p3, q3) = (p(3), q(3));
        if ap && small {
            plane[q0 - step] = P::put((p2 + 2 * p1 + 2 * p0 + 2 * q0v + q1 + 4) >> 3);
            plane[q0 - 2 * step] = P::put((p2 + p1 + p0 + q0v + 2) >> 2);
            plane[q0 - 3 * step] = P::put((2 * p3 + 3 * p2 + p1 + p0 + q0v + 4) >> 3);
        } else {
            plane[q0 - step] = P::put((2 * p1 + p0 + q1 + 2) >> 2);
        }
        if aq && small {
            plane[q0] = P::put((p1 + 2 * p0 + 2 * q0v + 2 * q1 + q2 + 4) >> 3);
            plane[q0 + step] = P::put((p0 + q0v + q1 + q2 + 2) >> 2);
            plane[q0 + 2 * step] = P::put((2 * q3 + 3 * q2 + q1 + q0v + p0 + 4) >> 3);
        } else {
            plane[q0] = P::put((2 * q1 + q0v + p1 + 2) >> 2);
        }
    }
}

/// A row of chroma samples over an edge: only p0 and q0 change.
#[inline(always)]
pub fn chroma_line<P: Pixel>(plane: &mut [P], q0: usize, step: usize, bs: u8, t: &Limits, max: i32) {
    let (p1, p0) = (plane[q0 - 2 * step].get(), plane[q0 - step].get());
    let (q0v, q1) = (plane[q0].get(), plane[q0 + step].get());
    if (p0 - q0v).abs() >= t.alpha || (p1 - p0).abs() >= t.beta || (q1 - q0v).abs() >= t.beta {
        return;
    }
    if bs < 4 {
        let tc = t.tc0[usize::from(bs) - 1] + 1;
        let delta = ((((q0v - p0) << 2) + (p1 - q1) + 4) >> 3).clamp(-tc, tc);
        plane[q0 - step] = P::clip(p0 + delta, max);
        plane[q0] = P::clip(q0v - delta, max);
    } else {
        plane[q0 - step] = P::put((2 * p1 + p0 + q1 + 2) >> 2);
        plane[q0] = P::put((2 * q1 + q0v + p1 + 2) >> 2);
    }
}

/// An edge and its thresholds: the first sample after the edge in `plane`.
pub struct Side<'a, P> {
    pub plane: &'a mut [P],
    pub at: usize,
    pub t: &'a Limits,
}

/// How the edge lies, the same for all planes that are filtered at once.
#[derive(Clone, Copy)]
pub struct Shape<'a> {
    /// The distance between the samples across the edge.
    pub step: usize,
    /// And between two rows along it.
    pub along: usize,
    /// One strength for every `per` rows.
    pub bs: &'a [u8],
    pub per: usize,
    /// The chroma filter, which only changes one sample on each side.
    pub chroma: bool,
    pub max: i32,
}

/// A whole edge in a plane.
#[allow(clippy::too_many_arguments)]
#[inline]
pub fn edge<P: Pixel>(plane: &mut [P], at: usize, step: usize, along: usize, bs: &[u8], per: usize, chroma: bool, t: &Limits, max: i32) {
    if !t.idle() {
        Path::chosen().run(Edge { sides: [Side { plane, at, t }], shape: Shape { step, along, bs, per, chroma, max } });
    }
}

/// An edge in a plane, or the same edge in Cb and Cr with their own thresholds.
pub struct Edge<'a, 'b, P, const M: usize> {
    pub sides: [Side<'a, P>; M],
    pub shape: Shape<'b>,
}

/// The most rows in an edge.
const LINES: usize = 16;

impl<P: Pixel, const M: usize> Work for Edge<'_, '_, P, M> {
    type Out = ();

    fn plain(self) {
        let s = self.shape;
        for Side { plane, at, t } in self.sides {
            edge_plain(plane, at, s.step, s.along, s.bs, s.per, s.chroma, t, s.max);
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        if self.sides.iter().all(|side| side.t.idle()) {
            return;
        }
        let Shape { step, along, bs, per, chroma, .. } = self.shape;
        let lines = bs.len() * per;
        let mut spread = [[0u8; 8]; LINES / 8];
        let hard;
        if let (&[a, b, c, d], 2 | 4) = (bs, per) {
            // The usual case: four strengths for four or two rows each.
            let all = u32::from_le_bytes([a, b, c, d]);
            let fours = all & 0x0404_0404;
            hard = fours != 0;
            if hard && fours != 0x0404_0404 {
                return self.plain();
            }
            let twice = twice(all);
            spread = if per == 2 {
                [twice.to_le_bytes(); 2]
            } else {
                [self::twice(twice as u32).to_le_bytes(), self::twice((twice >> 32) as u32).to_le_bytes()]
            };
        } else {
            hard = bs.contains(&4);
            if !matches!(lines, 8 | LINES) || !matches!(per, 1 | 2 | 4 | 8) || (hard && bs.iter().any(|&b| b != 4)) {
                return self.plain();
            }
            for line in 0..lines {
                spread[line / 8][line % 8] = bs[line / per];
            }
        }
        if step != 1 && along != 1 {
            return self.plain();
        }
        // How far from the edge is read: four samples to each side when it
        // is vertical, otherwise only the rows that are needed.
        let level = along == 1;
        let reach = if !level || (hard && !chroma) { 4 } else if chroma { 2 } else { 3 };
        for side in &self.sides {
            assert!(side.at >= reach * step && side.at + (reach - 1) * step + (lines - 1) * along < side.plane.len());
        }
        let kind = (hard, chroma);
        let max = self.shape.max;
        let mut sides = self.sides;
        // SAFETY: the processor is promised by the caller, and the bounds are
        // checked above for all the rows.
        unsafe {
            if V::N == 16 && lines == LINES {
                for side in sides.iter_mut() {
                    let at = side.plane.as_mut_ptr().add(side.at);
                    let eight = Eight { at: [at, at.add(8 * along)], step, along, bs: [&spread[0], &spread[1]], t: [side.t; 2], max };
                    if level { eight.filter::<V, true, true>(kind) } else { eight.filter::<V, false, false>(kind) }
                }
            } else if V::N == 16 && M == 2 {
                let at = [0, 1].map(|i| sides[i].plane.as_mut_ptr().add(sides[i].at));
                let eight = Eight { at, step, along, bs: [&spread[0]; 2], t: [sides[0].t, sides[1].t], max };
                if level { eight.filter::<V, true, false>(kind) } else { eight.filter::<V, false, false>(kind) }
            } else {
                for side in sides.iter_mut() {
                    for (batch, bs) in spread.iter().enumerate().take(lines / 8) {
                        let at = side.plane.as_mut_ptr().add(side.at + 8 * batch * along);
                        let eight = Eight { at: [at; 2], step, along, bs: [bs; 2], t: [side.t; 2], max };
                        if level { eight.filter::<H, true, false>(kind) } else { eight.filter::<H, false, false>(kind) }
                    }
                }
            }
        }
    }
}

/// Strength 4 along the whole edge, see `Whole::bs`.
pub const HARD: u32 = 0x0404_0404;

/// A whole edge in a macroblock, with four strengths in a byte each: 4 on all
/// or none. In luma it is sixteen samples long and only `at[0]` and `t[0]`
/// apply. With `CHROMA` it is eight, in Cb and Cr at once. With `LEVEL` it is
/// horizontal.
pub struct Whole<'a, P, const LEVEL: bool, const CHROMA: bool> {
    /// The first sample after the edge.
    pub at: [*mut P; 2],
    pub stride: usize,
    pub bs: u32,
    pub t: [&'a Limits; 2],
    pub max: i32,
}

/// # Safety
/// The processor must support `Y`. Four samples must be readable and writable on each side
/// of the edge, except for chroma with `LEVEL`, where two are enough.
#[inline(always)]
pub unsafe fn whole<Y: Way, P: Pixel, const LEVEL: bool, const CHROMA: bool>(edge: Whole<P, LEVEL, CHROMA>) {
    // SAFETY: promised by the caller.
    unsafe { Y::call(edge) }
}

impl<P: Pixel, const LEVEL: bool, const CHROMA: bool> Work for Whole<'_, P, LEVEL, CHROMA> {
    type Out = ();

    fn plain(self) {
        let (step, along) = if LEVEL { (self.stride, 1) } else { (1, self.stride) };
        let (reach, per) = if CHROMA { (2, 2) } else { (4, 4) };
        for side in 0..if CHROMA { 2 } else { 1 } {
            // SAFETY: promised by the one that made the edge.
            let plane = unsafe { std::slice::from_raw_parts_mut(self.at[side].sub(reach * step), (2 * reach - 1) * step + (4 * per - 1) * along + 1) };
            edge_plain(plane, reach * step, step, along, &self.bs.to_le_bytes(), per, CHROMA, self.t[side], self.max);
        }
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) {
        let Self { at, stride, bs, t, max } = self;
        let (step, along) = if LEVEL { (stride, 1) } else { (1, stride) };
        let double = twice(bs);
        // SAFETY: promised by the caller.
        unsafe {
            macro_rules! filter {
                ($eight:expr, $lanes:ty, $next:literal) => {
                    if bs == HARD { $eight.filter::<$lanes, LEVEL, $next>((true, CHROMA)) } else { $eight.filter::<$lanes, LEVEL, $next>((false, CHROMA)) }
                };
            }
            if CHROMA {
                let bs = &double.to_le_bytes();
                if V::N == 16 {
                    filter!(Eight { at, step, along, bs: [bs; 2], t, max }, V, false);
                } else {
                    for side in 0..2 {
                        filter!(Eight { at: [at[side]; 2], step, along, bs: [bs; 2], t: [t[side]; 2], max }, H, false);
                    }
                }
                return;
            }
            let bs = [&twice(double as u32).to_le_bytes(), &twice((double >> 32) as u32).to_le_bytes()];
            let (at, t) = ([at[0], at[0].add(8 * along)], [t[0]; 2]);
            if V::N == 16 {
                if LEVEL { filter!(Eight { at, step, along, bs, t, max }, V, true) } else { filter!(Eight { at, step, along, bs, t, max }, V, false) }
            } else {
                for half in 0..2 {
                    filter!(Eight { at: [at[half]; 2], step, along, bs: [bs[half]; 2], t, max }, H, false);
                }
            }
        }
    }
}

/// Eight rows across an edge in two places. A register of eight numbers
/// only takes the first.
struct Eight<'a, P> {
    at: [*mut P; 2],
    step: usize,
    along: usize,
    /// One strength for each row.
    bs: [&'a [u8; 8]; 2],
    t: [&'a Limits; 2],
    max: i32,
}

/// Every byte twice.
#[inline(always)]
fn twice(four: u32) -> u64 {
    let v = u64::from(four);
    let v = (v | v << 16) & 0x0000_ffff_0000_ffff;
    let v = (v | v << 8) & 0x00ff_00ff_00ff_00ff;
    v | v << 8
}

impl<P: Pixel> Eight<'_, P> {
    /// `LEVEL`: the edge is horizontal. `NEXT`: the two places are next to
    /// each other. `kind` is whether the strength is 4, and whether it is the chroma filter.
    ///
    /// # Safety
    /// The processor must support `L`. On each side of the edge four samples must be
    /// readable and writable, or with `LEVEL` two for chroma, three for luma and
    /// four with strength 4.
    #[inline(always)]
    unsafe fn filter<L: Lanes, const LEVEL: bool, const NEXT: bool>(&self, (hard, chroma): (bool, bool)) {
        let (reads, writes) = match (chroma, hard) {
            (true, _) => (2, 1),
            (false, false) => (3, 2),
            (false, true) => (4, 3),
        };
        // SAFETY: promised by the caller.
        unsafe {
            // The rows or columns from p3 to q3.
            let mut l = [L::all(0); 8];
            macro_rules! place {
                ($i:expr, $n:expr) => {
                    self.at[$n].wrapping_add($i * self.step).wrapping_sub(4 * self.step)
                };
            }
            macro_rules! line {
                ($i:expr, $n:expr) => {
                    self.at[$n].add($i * self.along).sub(4)
                };
            }
            if LEVEL {
                // No iterators: `take` and `skip` are sometimes built as separate
                // functions, without the processor's instructions.
                let mut i = 4 - reads;
                while i < 4 + reads {
                    l[i] = if NEXT { L::read_dots(place!(i, 0)) } else { L::read_two([place!(i, 0).cast_const(), place!(i, 1).cast_const()]) };
                    i += 1;
                }
            } else if P::NARROW && chroma {
                let two = [0, 1].map(|n| self.at[n].wrapping_sub(2).cast_const().cast());
                [l[2], l[3], l[4], l[5]] = L::read_columns(two, self.along);
            } else {
                let mut i = 0;
                while i < 8 {
                    l[i] = L::read_two([line!(i, 0).cast_const(), line!(i, 1).cast_const()]);
                    i += 1;
                }
                l = L::turn8(l);
            }
            // tC0 plus one for each row, from the table of the side.
            let t = &self.t;
            let bs = L::read_two([self.bs[0].as_ptr(), self.bs[1].as_ptr()]);
            let mut level = bs.pick(&t[0].levels);
            if L::N == 16 && !std::ptr::eq(t[0], t[1]) {
                level = level.choose(bs.pick(&t[1].levels), L::halves(0, -1));
            }
            let on = level.above(L::all(0));
            let (alpha, beta) = (L::halves(t[0].alpha as i16, t[1].alpha as i16), L::halves(t[0].beta as i16, t[1].beta as i16));
            // filterSamplesFlag (8-468).
            let [_, _, p1, p0, q0, q1, _, _] = l;
            let gap = p0.apart(q0);
            let on = on.and(alpha.above(gap)).and(beta.above(p1.apart(p0))).and(beta.above(q1.apart(q0)));
            if !on.any() {
                return;
            }
            if hard {
                strong(&mut l, on, L::halves((t[0].alpha >> 2) as i16 + 2, (t[1].alpha >> 2) as i16 + 2).above(gap), beta, chroma);
            } else {
                normal(&mut l, level.minus(L::all(1)), on, beta, chroma, if P::NARROW { None } else { Some(L::all(self.max as i16)) });
            }
            if LEVEL {
                let mut i = 4 - writes;
                while i < 4 + writes {
                    if NEXT { l[i].write_dots(place!(i, 0)) } else { l[i].write_two([place!(i, 0), place!(i, 1)]) }
                    i += 1;
                }
            } else if P::NARROW && chroma {
                L::write_columns([l[3], l[4]], [0, 1].map(|n| self.at[n].wrapping_sub(1).cast()), self.along);
            } else {
                let l = L::turn8(l);
                let mut i = 0;
                while i < 8 {
                    l[i].write_two([line!(i, 0), line!(i, 1)]);
                    i += 1;
                }
            }
        }
    }
}

/// Clip1, or nothing at all when the samples are clipped to bytes at the end anyway.
#[inline(always)]
fn clip<L: Lanes>(v: L, max: Option<L>) -> L {
    if let Some(max) = max { v.within(L::all(0), max) } else { v }
}

/// p1 or q1 with bS below 4: (far + middle - 2 * near) >> 1, at most tC0.
#[inline(always)]
fn moved<L: Lanes>(far: L, near: L, middle: L, tc0: L, on: L) -> L {
    near.plus(far.plus(middle).down::<1>().minus(near).within(L::all(0).minus(tc0), tc0).and(on))
}

/// bS below 4 (8.7.2.3). `tc0` applies where `on` is set. Without `max`
/// Clip1 is done when the samples become bytes again.
#[inline(always)]
fn normal<L: Lanes>(l: &mut [L; 8], tc0: L, on: L, beta: L, chroma: bool, max: Option<L>) {
    let [_, p2, p1, p0, q0, q1, q2, _] = *l;
    let (ap, aq) = (beta.above(p2.apart(p0)), beta.above(q2.apart(q0)));
    // tC is tC0 plus one for each side that is smooth; for chroma plus one.
    let tc = if chroma { tc0.plus(L::all(1)) } else { tc0.minus(ap).minus(aq) };
    let a = q0.minus(p0);
    let a = a.plus(a);
    let delta = a.plus(a).plus(p1.minus(q1)).plus(L::all(4)).down::<3>();
    let delta = delta.within(L::all(0).minus(tc), tc).and(on);
    (l[3], l[4]) = (clip(p0.plus(delta), max), clip(q0.minus(delta), max));
    if !chroma {
        let middle = p0.mean(q0);
        l[2] = moved(p2, p1, middle, tc0, on.and(ap));
        l[5] = moved(q2, q1, middle, tc0, on.and(aq));
    }
}

/// (2 * x1 + x0 + y1 + 2) >> 2.
#[inline(always)]
fn weak<L: Lanes>(x1: L, x0: L, y1: L) -> L {
    x1.plus(x1).plus(x0).plus(y1).plus(L::all(2)).down::<2>()
}

/// The three samples of one side with bS 4, with x for that side and y for the other.
#[inline(always)]
fn strong_side<L: Lanes>([x0, x1, x2, x3]: [L; 4], y0: L, y1: L, on: L, small: L, beta: L) -> [L; 3] {
    let (two, four) = (L::all(2), L::all(4));
    let full = small.and(beta.above(x2.apart(x0)));
    let core = x1.plus(x0).plus(y0);
    let n0 = core.plus(core).plus(x2).plus(y1).plus(four).down::<3>();
    let n1 = core.plus(x2).plus(two).down::<2>();
    let far = x3.plus(x2);
    let n2 = far.plus(far).plus(x2).plus(core).plus(four).down::<3>();
    [x0.choose(weak(x1, x0, y1), on).choose(n0, full), x1.choose(n1, full), x2.choose(n2, full)]
}

/// bS 4 (8.7.2.4). `small` is set where the step over the edge is small.
#[inline(always)]
fn strong<L: Lanes>(l: &mut [L; 8], on: L, small: L, beta: L, chroma: bool) {
    let [p3, p2, p1, p0, q0, q1, q2, q3] = *l;
    if chroma {
        (l[3], l[4]) = (p0.choose(weak(p1, p0, q1), on), q0.choose(weak(q1, q0, p1), on));
        return;
    }
    let small = on.and(small);
    [l[3], l[2], l[1]] = strong_side([p0, p1, p2, p3], q0, q1, on, small, beta);
    [l[4], l[5], l[6]] = strong_side([q0, q1, q2, q3], p0, p1, on, small, beta);
}

/// The same, one row at a time.
#[allow(clippy::too_many_arguments)]
pub fn edge_plain<P: Pixel>(
    plane: &mut [P],
    at: usize,
    step: usize,
    along: usize,
    bs: &[u8],
    per: usize,
    chroma: bool,
    t: &Limits,
    max: i32,
) {
    if t.idle() {
        return;
    }
    for (group, &strength) in bs.iter().enumerate() {
        if strength == 0 {
            continue;
        }
        for line in group * per..(group + 1) * per {
            let q0 = at + line * along;
            if chroma {
                chroma_line(plane, q0, step, strength, t, max);
            } else {
                luma_line(plane, q0, step, strength, t, max);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn trosklarna_ur_tabellerna() {
        let t = Limits::new(30, 0, 0, 8);
        assert_eq!((t.alpha, t.beta, t.tc0), (25, 8, [1, 1, 2]));
        let t = Limits::new(30, 6, -4, 10);
        assert_eq!((t.alpha, t.beta), (50 * 4, 6 * 4));
        assert!(Limits::new(10, 0, 0, 8).idle());
        assert_eq!(Limits::new(60, 0, 0, 8).alpha, 255);
    }

    #[test]
    fn svag_kant_slatas_ut_och_skarp_far_vara() {
        let t = Limits::new(36, 0, 0, 8);
        // A small step over the edge is smoothed out.
        let mut line = [60u8, 60, 60, 60, 66, 66, 66, 66];
        luma_line(&mut line, 4, 1, 4, &t, 255);
        assert_eq!(line, [60, 61, 62, 62, 64, 65, 65, 66]);
        // A large step is a real edge in the picture.
        let mut line = [20u8, 20, 20, 20, 200, 200, 200, 200];
        luma_line(&mut line, 4, 1, 4, &t, 255);
        assert_eq!(line, [20, 20, 20, 20, 200, 200, 200, 200]);
        // With strength below 4 p0 and q0 are moved by at most tC.
        let mut line = [60u8, 60, 60, 60, 70, 70, 70, 70];
        luma_line(&mut line, 4, 1, 1, &t, 255);
        // tC0 is 2 at 36, and both sides are smooth: tC = 4.
        assert_eq!(line, [60, 60, 62, 64, 66, 68, 70, 70]);
        let mut line = [60u8, 60, 60, 60, 70, 70, 70, 70];
        chroma_line(&mut line, 4, 1, 1, &t, 255);
        assert_eq!(line, [60, 60, 60, 63, 67, 70, 70, 70]);
        let mut line = [60u8, 60, 60, 60, 70, 70, 70, 70];
        chroma_line(&mut line, 4, 1, 4, &t, 255);
        assert_eq!(line, [60, 60, 60, 63, 68, 70, 70, 70]);
    }

    #[test]
    fn en_kant_at_vardera_hallet() {
        let t = Limits::new(36, 0, 0, 8);
        // The same step vertically and horizontally must give the same answer.
        let mut tall = [0u8; 64];
        let mut wide = [0u8; 64];
        for y in 0..8 {
            for x in 0..8 {
                tall[y * 8 + x] = if x < 4 { 60 } else { 68 };
                wide[y * 8 + x] = if y < 4 { 60 } else { 68 };
            }
        }
        edge(&mut tall, 4, 1, 8, &[3, 0], 4, false, &t, 255);
        edge(&mut wide, 32, 8, 1, &[3, 0], 4, false, &t, 255);
        for y in 0..8 {
            for x in 0..8 {
                assert_eq!(tall[y * 8 + x], wide[x * 8 + y]);
            }
        }
        assert_ne!(tall[3], 60);
        assert_eq!(tall[4 * 8 + 3], 60);
    }

    /// Surfaces with noise, flat areas and small steps, in all positions, against the plain
    /// code. Every other round the edge is as close to the end of the surface as possible.
    fn all_paths<P: Pixel>(depth: u8) {
        const S: usize = 48;
        let max = (1i32 << depth) - 1;
        let mut seed = 77u32;
        let mut next = move || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            (seed >> 14) as i32
        };
        let mut changed = [0u32; 4];
        for round in 0..6000 {
            let (style, spread, base) = (next() % 4, [2, 6, 20][next() as usize % 3] << (depth - 8), next() & max);
            let original: [Vec<P>; 2] = [(); 2].map(|()| {
                (0..S * 40)
                    .map(|i| {
                        P::put(match style {
                            0 => next() & max,
                            1 => [0, max][next() as usize & 1],
                            _ => (base + next() % spread + if style == 3 && i % 16 < 8 { spread } else { 0 }).clamp(0, max),
                        })
                    })
                    .collect()
            });
            let t = [(); 2].map(|()| Limits::new(next() % 52, next() % 13 - 6, next() % 13 - 6, depth));
            let (hard, chroma) = (next() % 4 == 0, next() % 2 == 0);
            let per = [1, 2, 4, 4][next() as usize % 4];
            let lines = [8, 16, 16, 4][next() as usize % 4].max(per);
            let bs: Vec<u8> = (0..lines / per).map(|_| if hard { 4 } else { (next() % 4) as u8 }).collect();
            let wide = 1 + next() as usize % 2;
            let (step, along) = if next() % 2 == 0 { (1, wide * S) } else { (wide * S, 1) };
            let at = if step == 1 { 8 } else { 4 * step + 8 };
            let reach = if step == 1 || !chroma && hard { 4 } else if chroma { 2 } else { 3 };
            let size = if round % 2 == 0 { S * 40 } else { at + (reach - 1) * step + (lines - 1) * along + 1 };
            let shape = Shape { step, along, bs: &bs, per, chroma, max };
            let mut plain = [0, 1].map(|i| original[i][..size].to_vec());
            for (plane, t) in plain.iter_mut().zip(&t) {
                edge_plain(plane, at, step, along, &bs, per, chroma, t, max);
            }
            for path in Path::all() {
                let mut fast = [0, 1].map(|i| original[i][..size].to_vec());
                let [a, b] = &mut fast;
                path.run(Edge { sides: [Side { plane: a, at, t: &t[0] }, Side { plane: b, at, t: &t[1] }], shape });
                assert!(fast == plain, "{path:?} omgång {round}: bS {bs:?}, kroma {chroma}, {per} rader per styrka, steg {step} och {along}");
                let mut one = original[0][..size].to_vec();
                path.run(Edge { sides: [Side { plane: &mut one, at, t: &t[0] }], shape });
                assert!(one == plain[0], "{path:?} omgång {round}");
            }
            changed[usize::from(hard) * 2 + usize::from(chroma)] += u32::from(plain[0] != original[0][..size]);
        }
        assert!(changed.iter().all(|&c| c > 200), "{changed:?}");
    }

    /// `Whole` against the plain code, with the plane exactly as large as it has to be.
    fn whole_paths<P: Pixel, const LEVEL: bool, const CHROMA: bool>(depth: u8) {
        let max = (1i32 << depth) - 1;
        let mut seed = 5u32;
        let mut next = move || {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            (seed >> 14) as i32
        };
        let mut changed = 0;
        for round in 0..3000 {
            let stride = 24;
            let (step, along) = if LEVEL { (stride, 1) } else { (1, stride) };
            let (reach, lines, per) = if CHROMA { (if LEVEL { 2 } else { 4 }, 8, 2) } else { (4, 16, 4) };
            let (at, size) = (reach * step, (2 * reach - 1) * step + (lines - 1) * along + 1);
            let (rough, spread, base) = (next() % 4 == 0, [2, 6, 20][next() as usize % 3] << (depth - 8), next() & max);
            let original = [(); 2].map(|()| (0..size).map(|_| P::put(if rough { next() & max } else { (base + next() % spread).min(max) })).collect::<Vec<P>>());
            let t = [(); 2].map(|()| Limits::new(next() % 52, next() % 13 - 6, next() % 13 - 6, depth));
            let bs = if next() % 4 == 0 { HARD } else { u32::from_le_bytes([(); 4].map(|()| (next() % 4) as u8)) };
            let planes = if CHROMA { 2 } else { 1 };
            let mut want = original.clone();
            for (plane, t) in want.iter_mut().zip(&t).take(planes) {
                edge_plain(plane, at, step, along, &bs.to_le_bytes(), per, CHROMA, t, max);
            }
            for path in Path::all() {
                let mut got = original.clone();
                let [a, b] = &mut got;
                // SAFETY: the planes have exactly what an edge reads and writes.
                let at = unsafe { [a.as_mut_ptr().add(at), if CHROMA { b.as_mut_ptr().add(at) } else { a.as_mut_ptr().add(at) }] };
                path.run(Whole::<P, LEVEL, CHROMA> { at, stride, bs, t: [&t[0], &t[planes - 1]], max });
                assert!(got == want, "{path:?} omgång {round}: bS {bs:x}, vågrät {LEVEL}, kroma {CHROMA}");
            }
            changed += u32::from(want != original);
        }
        assert!(changed > 300, "{changed}");
    }

    #[test]
    fn hela_kanter_filtreras_lika() {
        whole_paths::<u8, false, false>(8);
        whole_paths::<u8, true, false>(8);
        whole_paths::<u8, false, true>(8);
        whole_paths::<u8, true, true>(8);
        whole_paths::<u16, false, false>(10);
        whole_paths::<u16, true, false>(10);
        whole_paths::<u16, false, true>(10);
        whole_paths::<u16, true, true>(10);
    }

    #[test]
    fn alla_vägar_filtrerar_lika() {
        all_paths::<u8>(8);
        all_paths::<u16>(10);
    }
}
