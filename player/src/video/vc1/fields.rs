//! The macroblocks in a field (sections 10.3 and 10.4). One field has the
//! even lines and the other the odd ones, and each field fetches from two others.
use super::frame::{Moved, RANGE_BITS, Reference, Work};
use super::header::{Kind, Vectors};
use super::motion::{Vector, chroma, median3, together, wrap};
use crate::video::mpeg2::bits::Bits;

/// How a motion to one parity of lines is converted to the other: tables
/// 113 to 115. The straight scale, the two in the one that has a bend, the limit of
/// the bend and what is added, horizontally and vertically.
struct Scale {
    plain: i32,
    near: i32,
    far: i32,
    zone: [i32; 2],
    more: [i32; 2],
}

const fn scale(plain: i32, near: i32, far: i32, zone: [i32; 2], more: [i32; 2]) -> Scale {
    Scale { plain, near, far, zone, more }
}

/// The first field of a picture, by how many pictures away it fetches.
const FIRST: [Scale; 4] = [
    scale(128, 512, 219, [32, 8], [37, 10]),
    scale(192, 341, 236, [48, 12], [20, 5]),
    scale(213, 307, 242, [53, 13], [14, 4]),
    scale(224, 293, 245, [56, 14], [11, 3]),
];
const SECOND: [Scale; 4] = [
    scale(128, 512, 219, [32, 8], [37, 10]),
    scale(64, 1024, 204, [16, 4], [52, 13]),
    scale(43, 1536, 200, [11, 3], [56, 14]),
    scale(32, 2048, 198, [8, 2], [58, 15]),
];
/// The first field backward in time. Here the other parity has the bend.
const BACKWARD: [Scale; 4] = [
    scale(171, 384, 230, [43, 11], [26, 7]),
    scale(205, 320, 239, [51, 13], [17, 4]),
    scale(219, 299, 244, [55, 14], [12, 3]),
    scale(228, 288, 246, [57, 14], [10, 3]),
];

/// A neighbor: the motion, and whether it goes to the lines of the other parity.
type Near = Option<(Vector, bool)>;

/// Predicted motion to the lines of the same parity and of the other, separately also
/// from the block above and to the left, and which of them most have.
struct Guess {
    middle: [Vector; 2],
    sides: Option<[[Vector; 2]; 2]>,
    crossed: bool,
}

/// A motion difference of `size` bits, and one more when it can be larger.
fn step(bits: &mut Bits, size: usize, longer: bool) -> i32 {
    if size == 0 {
        return 0;
    }
    let from = if longer { (1 << size) - 1 } else { 1 << (size - 1) };
    let value = bits.take(size as u32 + u32::from(longer)) as i32;
    if value & 1 != 0 { -((value >> 1) + from) } else { (value >> 1) + from }
}

impl<'a> Work<'a> {
    /// 10.3.5.4.2: a motion difference, and whether it concerns the lines that are not
    /// the most common.
    pub(super) fn difference_woven(&self, bits: &mut Bits) -> Option<(Vector, bool)> {
        let head = self.head;
        let tables = &self.tables.woven;
        let index = if head.two { &tables.vectors_two[head.vector_table] } else { &tables.vectors_one[head.vector_table] }.read(bits)?;
        if index == if head.two { 125 } else { 71 } {
            let (x, y) = RANGE_BITS[head.range];
            let (x, y) = (bits.take(x) as i32, bits.take(y) as i32);
            return Some(if head.two { ([x, (y + (y & 1)) >> 1], y & 1 != 0) } else { ([x, y], false) });
        }
        let (x, y) = ((index + 1) % 9, (index + 1) / 9);
        let x = step(bits, x, head.longer[0]);
        let (y, other) = if head.two { (y >> 1, y & 1 != 0) } else { (y, false) };
        Some(([x, step(bits, y, head.longer[1])], other))
    }

    /// Converts a motion so that it goes to the lines of the other parity.
    fn cross(&self, v: Vector, way: usize, crossed: bool) -> Vector {
        let (second, apart) = (self.head.second, self.apart[way].min(3));
        let (scale, bent) = match (way, second) {
            (1, false) => (&BACKWARD[apart], crossed),
            (0, true) => (&SECOND[apart], !crossed),
            _ => (&FIRST[apart], !crossed),
        };
        if !bent {
            return v.map(|v| (v * scale.plain) >> 8);
        }
        let (x, y) = RANGE_BITS[self.head.range];
        // The odd lines are half a step further down.
        let low = i32::from(crossed && self.head.odd);
        let limits = [(-(1 << (x - 1)), (1 << (x - 1)) - 1), (low - (1 << (y - 2)), low + (1 << (y - 2)) - 1)];
        std::array::from_fn(|k| {
            let n = v[k];
            let new = if n.abs() > [255, 63][k] {
                n
            } else if n.abs() < scale.zone[k] {
                (n * scale.near) >> 8
            } else {
                ((n * scale.far) >> 8) + n.signum() * scale.more[k]
            };
            new.clamp(limits[k].0, limits[k].1)
        })
    }

    /// 10.3.5.4.3.4. `n` is the block, or none for the whole macroblock.
    fn guess_field(&self, (x, y): (usize, usize), n: Option<usize>, way: usize) -> Guess {
        let (w, wide) = (self.mbs.0, 2 * self.mbs.0);
        let (at, inner) = (self.places(x, y)[n.unwrap_or(0)], n.unwrap_or(0));
        let (above, left, last) = (y > self.first || inner > 1, x > 0 || inner % 2 == 1, x + 1 == w);
        let third = match n {
            None if last => (x > 0).then_some(-2),
            None => Some(2),
            Some(0) => Some(if x == 0 { 1 } else { -1 }),
            Some(1) => Some(if last { -1 } else { 1 }),
            Some(2) => Some(1),
            _ => Some(-1),
        };
        let look = |at: usize| (!self.intra[at]).then(|| (self.vectors[way][at], self.crossed[way][at]));
        let a: Near = above.then(|| look(at - wide)).flatten();
        let b: Near = third.filter(|_| above && w > 1).and_then(|d| look((at - wide).wrapping_add_signed(d)));
        let c: Near = left.then(|| look(at - 1)).flatten();
        let near = [a, b, c];
        let count = near.iter().flatten().count();
        let crossed = near.iter().flatten().filter(|n| n.1).count();
        // To the same parity and to the other.
        let both = near.map(|n| n.map_or([[0; 2]; 2], |(v, crossed)| {
            if !self.head.two {
                [v; 2]
            } else if crossed {
                [self.cross(v, way, false), v]
            } else {
                [v, self.cross(v, way, true)]
            }
        }));
        let middle = std::array::from_fn(|to| match count {
            0 => [0; 2],
            1 => both[near.iter().position(Option::is_some).unwrap()][to],
            _ => std::array::from_fn(|k| median3(both[0][to][k], both[1][to][k], both[2][to][k])),
        });
        Guess { middle, sides: a.and(c).map(|_| [both[0], both[2]]), crossed: if self.head.two { 2 * crossed >= count } else { !self.head.far } }
    }

    /// The motion for a block or the whole macroblock, and where it goes.
    fn field_vector(&self, bits: &mut Bits, mb: (usize, usize), n: Option<usize>, way: usize, told: bool) -> Option<(Vector, bool)> {
        let head = self.head;
        let (difference, other) = if told { self.difference_woven(bits)? } else { ([0; 2], false) };
        let guess = self.guess_field(mb, n, way);
        let crossed = guess.crossed ^ other;
        let to = usize::from(crossed);
        let mut from = guess.middle[to];
        if head.kind == Kind::P && let Some([a, c]) = guess.sides {
            let apart = |v: Vector| (from[0] - v[0]).abs() + (from[1] - v[1]).abs();
            let most = if head.vectors.half() { 16 } else { 32 };
            if apart(a[to]) > most || apart(c[to]) > most {
                from = if bits.flag() { a[to] } else { c[to] };
            }
        }
        let (x, y) = RANGE_BITS[head.range];
        let low = i32::from(crossed && head.odd);
        let v = [wrap(difference[0] + from[0], 1 << (x - 1)), wrap(difference[1] + from[1] - low, 1 << (y - 1 - u32::from(head.two))) + low];
        Some((v, crossed))
    }

    /// A macroblock.
    pub(super) fn field(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        let (head, mb, tables) = (self.head, y * self.mbs.0 + x, &self.tables.woven);
        let mode = tables.modes[usize::from(head.fours)][head.mode_table].read(bits)?;
        let places = self.places(x, y);
        self.smooths[mb] = true;
        let pattern = &tables.pattern[head.pattern_table];
        if mode < 2 {
            places.iter().for_each(|&at| self.intra[at] = true);
            self.colour_intra[mb] = true;
            self.quants[mb] = self.quant(bits, x, y)? as u8;
            let predict = bits.flag();
            let coded = if mode == 1 { pattern.read(bits)? + 1 } else { 0 };
            return self.differences(bits, (x, y), 0, coded, 63, predict, None);
        }
        let (four, coded, moved) = (mode >= 6, matches!(mode, 4 | 5 | 7), matches!(mode, 3 | 5));
        self.single[mb] = !four;
        // Forward, backward or both.
        let mut ways = [true, false];
        let (mut direct, mut second) = (false, false);
        if head.kind == Kind::B && !head.forward.at(bits, mb) {
            ways = [false, true];
            // Table 110.
            if !four && bits.flag() {
                ways = [true, true];
                direct = !bits.flag();
                second = !direct && bits.flag();
            }
        }
        if four {
            let way = usize::from(ways[1]);
            let told = tables.four[head.four_table].read(bits)?;
            for (n, &at) in places.iter().enumerate() {
                (self.vectors[way][at], self.crossed[way][at]) = self.field_vector(bits, (x, y), Some(n), way, told >> (3 - n) & 1 != 0)?;
            }
            self.fetch_four(x, y, way);
        } else if direct {
            let moved = self.colocated.get(mb).copied().unwrap_or_default();
            let odd = usize::from(head.odd);
            for (way, scale) in [self.scale, self.scale - 256].into_iter().enumerate() {
                let half = u32::from(head.vectors.half());
                let v = moved.vectors[odd].map(|v| (v * scale + if half == 1 { 255 } else { 128 }) >> (8 + half));
                self.set_field(&places, way, (v, moved.crossed[odd]));
            }
        } else {
            for way in (0..2).filter(|&w| ways[w]) {
                let told = if way == 1 && ways[0] { second } else { moved };
                let v = self.field_vector(bits, (x, y), None, way, told)?;
                self.set_field(&places, way, v);
            }
        }
        if head.kind == Kind::B && ways != [true; 2] {
            // The other direction gets what it would have been predicted to be.
            let way = usize::from(ways[0]);
            let guess = self.guess_field((x, y), None, way);
            self.set_field(&places, way, (guess.middle[usize::from(guess.crossed)], guess.crossed));
        }
        if !four {
            for way in (0..2).filter(|&w| ways[w]) {
                self.fetch(x, y, way, way == 1 && ways[0]);
            }
        }
        if !coded {
            return Some(());
        }
        let coded = pattern.read(bits)? + 1;
        self.changed(bits, (x, y), coded)
    }

    fn set_field(&mut self, places: &[usize; 4], way: usize, (v, crossed): (Vector, bool)) {
        for &at in places {
            (self.vectors[way][at], self.crossed[way][at]) = (v, crossed);
        }
    }

    /// The picture to fetch from.
    fn from(&self, way: usize, crossed: bool) -> Option<Reference<'a>> {
        if way == 0 && crossed && self.head.second { self.own } else { self.references[way] }
    }

    /// Fetches a piece from a plane. `v` is in quarters.
    fn piece<const W: usize>(&mut self, n: usize, at: [usize; 2], v: Vector, way: usize, crossed: bool, mean: bool) {
        let Some(from) = self.from(way, crossed) else { return };
        let mut source = from.plane(n);
        source.field = Some(usize::from(self.head.odd != crossed));
        // The other lines are half a step down or up.
        let v = [v[0], v[1] + if !crossed { 0 } else if self.head.odd { 2 } else { -2 }];
        let stride = self.planes[n].stride;
        let to = at[1] * stride + at[0];
        let mut spare = [0; 256];
        let place = at.map(|p| p as i32);
        let (simple, rounding) = (n > 0 || self.head.vectors == Vectors::HalfBilinear, self.head.rounding);
        // The borrow of the source does not cover the planes being written to.
        let (out, step): (&mut [u8], usize) = if mean { (&mut spare, W) } else { (&mut self.planes[n].data[to..], stride) };
        if simple { source.bilinear::<W>(place, v, W, rounding, out, step) } else { source.bicubic::<W>(place, v, W, rounding, out, step) }
        if mean {
            average(&mut self.planes[n].data[to..], stride, &spare, W, W);
        }
    }

    /// Fetches a whole macroblock.
    fn fetch(&mut self, x: usize, y: usize, way: usize, mean: bool) {
        let at = self.places(x, y)[0];
        let (v, crossed) = (self.vectors[way][at].map(|v| v << u32::from(self.head.vectors.half())), self.crossed[way][at]);
        self.piece::<16>(0, [16 * x, 16 * y], v, way, crossed, mean);
        self.colour(x, y, v, way, crossed, mean);
    }

    fn colour(&mut self, x: usize, y: usize, v: Vector, way: usize, crossed: bool, mean: bool) {
        let v = chroma(v, self.seq.fast_chroma);
        let mb = y * self.mbs.0 + x;
        (self.colour_vectors[mb], self.colour_crossed[mb]) = (v, crossed);
        (1..3).for_each(|n| self.piece::<8>(n, [8 * x, 8 * y], v, way, crossed, mean));
    }

    fn fetch_four(&mut self, x: usize, y: usize, way: usize) {
        let all = self.places(x, y).map(|at| (self.vectors[way][at], self.crossed[way][at]));
        for (n, &(v, crossed)) in all.iter().enumerate() {
            self.piece::<8>(0, [16 * x + 8 * (n % 2), 16 * y + 8 * (n / 2)], v, way, crossed, false);
        }
        let (v, crossed) = most(&all);
        self.colour(x, y, v, way, crossed, false);
    }

    /// The motion that preceding B pictures are to build on (figure 125).
    pub(super) fn field_moved(&self) -> Vec<Moved> {
        let half = u32::from(self.head.vectors.half());
        (0..self.mbs.0 * self.mbs.1).map(|mb| {
            if self.colour_intra[mb] {
                return Moved::default();
            }
            let (v, crossed) = most(&self.places(mb % self.mbs.0, mb / self.mbs.0).map(|at| (self.vectors[0][at], self.crossed[0][at])));
            Moved { vectors: [v.map(|v| v << half); 2], crossed: [crossed; 2] }
        }).collect()
    }
}

/// Four motions as one: of those going to the most common lines, and to
/// the same parity when there are equally many.
fn most(all: &[(Vector, bool); 4]) -> (Vector, bool) {
    let crossed = all.iter().filter(|v| v.1).count() > 2;
    let mut found = [[0; 2]; 4];
    let mut count = 0;
    for (v, _) in all.iter().filter(|v| v.1 == crossed) {
        found[count] = *v;
        count += 1;
    }
    (together(&found[..count]).unwrap_or_default(), crossed)
}

/// The average of what is there and the new.
pub(super) fn average(out: &mut [u8], stride: usize, more: &[u8], w: usize, h: usize) {
    for (line, more) in out.chunks_mut(stride).zip(more.chunks_exact(w)).take(h) {
        line.iter_mut().zip(more).for_each(|(a, &b)| *a = (u16::from(*a) + u16::from(b)).div_ceil(2) as u8);
    }
}
