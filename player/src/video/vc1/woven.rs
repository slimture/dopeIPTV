//! The macroblocks in a frame with lines from two points in time (sections 10.7 and 10.8), and
//! the filter afterwards (10.10.4). Each macroblock moves as a frame or as two
//! fields, and the residuals are laid out in one way or the other.
use super::fields::average;
use super::filter::smooth;
use super::frame::{RANGE_BITS, Way, Work};
use super::header::Kind;
use super::motion::{Vector, chroma, median3, wrap};
use crate::video::mpeg2::bits::Bits;

/// The macroblock's types in the order of tables 160 and 164: whether the motion is
/// that of the fields, how many motions there are, whether it differs from the prediction, and whether
/// the residuals have the lines of the fields separately. None for the last when there
/// are no residuals. After them comes intra.
const MODES: [(bool, u8, bool, Option<bool>); 14] = [
    (false, 1, true, Some(false)), (false, 1, true, Some(true)), (false, 1, true, None), (false, 1, false, Some(false)), (false, 1, false, Some(true)),
    (true, 2, true, Some(false)), (true, 2, true, Some(true)), (true, 2, true, None),
    (false, 4, true, Some(false)), (false, 4, true, Some(true)), (false, 4, true, None),
    (true, 4, true, Some(false)), (true, 4, true, Some(true)), (true, 4, true, None),
];

fn mean(a: Vector, b: Vector) -> Vector {
    std::array::from_fn(|k| (a[k] + b[k] + 1) >> 1)
}

impl Work<'_> {
    /// The neighbors' motions (figures 134 to 144): to the left, above and diagonally
    /// above. `parted` is whether it is a field's motion that is to be predicted.
    fn neighbours(&self, (x, y): (usize, usize), n: usize, parted: bool, way: usize) -> ([Vector; 3], usize) {
        let vectors = &self.vectors[way];
        let (w, mb) = (self.mbs.0, y * self.mbs.0 + x);
        let own = self.places(x, y);
        let (mut found, mut count) = ([[0; 2]; 3], 0);
        let mut put = |v: Vector| {
            found[count] = v;
            count += 1;
        };
        let (row, column) = (n / 2, n % 2);
        // A block in the column `side` of a neighbor. The lower or upper one when
        // the neighbor moves as a frame.
        let look = |other: usize, side: usize, low: usize| -> Option<Vector> {
            if self.colour_intra[other] {
                return None;
            }
            let at = self.places(other % w, other / w);
            Some(if !self.parted[other] {
                vectors[at[2 * low + side]]
            } else if parted {
                vectors[at[2 * row + side]]
            } else {
                mean(vectors[at[side]], vectors[at[2 + side]])
            })
        };
        if !parted && row == 1 {
            // The two lower blocks: the one beside, and the two above.
            let first = if column == 1 { Some(vectors[own[2]]) } else { (x > 0).then(|| look(mb - 1, 1, 1)).flatten() };
            first.into_iter().chain([vectors[own[0]], vectors[own[1]]]).for_each(&mut put);
            return (found, count);
        }
        let left = if column == 1 { Some(vectors[own[2 * row]]) } else { (x > 0).then(|| look(mb - 1, 1, row)).flatten() };
        left.into_iter().for_each(&mut put);
        if y > self.first {
            look(mb - w, column, 1).into_iter().for_each(&mut put);
            let corner = if x + 1 < w { look(mb - w + 1, 0, 1) } else if x > 0 { look(mb - w - 1, 1, 1) } else { None };
            corner.into_iter().for_each(&mut put);
        }
        (found, count)
    }

    /// 10.7.3.5.6 and 10.7.3.5.7.
    fn guess_woven(&self, mb: (usize, usize), n: usize, parted: bool, way: usize) -> Vector {
        let (v, count) = self.neighbours(mb, n, parted, way);
        let middle = || std::array::from_fn(|k| median3(v[0][k], v[1][k], v[2][k]));
        if count < 2 {
            return v[0];
        }
        if !parted {
            return middle();
        }
        let crossed = |v: &&Vector| v[1] & 4 != 0;
        let other = v[..count].iter().filter(crossed).count();
        if count == 3 && matches!(other, 0 | 3) {
            return middle();
        }
        let wanted = 2 * other > count;
        *v[..count].iter().find(|v| crossed(v) == wanted).unwrap()
    }

    fn woven_vector(&self, bits: &mut Bits, mb: (usize, usize), n: usize, parted: bool, way: usize, told: bool) -> Option<Vector> {
        let difference = if told { self.difference_woven(bits)?.0 } else { [0; 2] };
        let guess = self.guess_woven(mb, n, parted, way);
        let (x, y) = RANGE_BITS[self.head.range];
        Some([wrap(guess[0] + difference[0], 1 << (x - 1)), wrap(guess[1] + difference[1], 1 << (y - 1))])
    }

    /// A macroblock.
    pub(super) fn woven(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        let (head, mb, tables) = (self.head, y * self.mbs.0 + x, &self.tables.woven);
        let between = head.kind == Kind::B;
        let skipped = head.skip.at(bits, mb);
        self.smooths[mb] = true;
        let mode = if skipped { 2 } else { tables.frame_modes[usize::from(head.fours)][head.mode_table].read(bits)? };
        let pattern = &tables.pattern[head.pattern_table];
        let places = self.places(x, y);
        let Some(&(parted, count, told, lines)) = MODES[..if head.fours { 14 } else { 8 }].get(mode) else {
            places.iter().for_each(|&at| self.intra[at] = true);
            self.colour_intra[mb] = true;
            self.fields[mb] = bits.flag();
            let coded = if bits.flag() { pattern.read(bits)? + 1 } else { 0 };
            let predict = bits.flag();
            self.quants[mb] = self.quant(bits, x, y)? as u8;
            return self.differences(bits, (x, y), 0, coded, 63, predict, None);
        };
        self.parted[mb] = parted;
        self.fields[mb] = lines.unwrap_or(parted);
        self.single[mb] = count == 1;
        let told = told && !skipped;
        let direct = between && head.direct.at(bits, mb);
        // Where the upper and the lower lines go.
        let mut ways = [Way::Forward; 2];
        if between && !direct {
            ways = [self.way(bits); 2];
            if parted && ways[0] != Way::Both && bits.flag() {
                ways[1] = if ways[0] == Way::Forward { Way::Backward } else { Way::Forward };
            }
        } else if direct {
            ways = [Way::Both; 2];
        }
        let coded = if lines.is_some() && !skipped { pattern.read(bits)? + 1 } else { 0 };
        if direct {
            let moved = self.colocated.get(mb).copied().unwrap_or_default();
            for (way, scale) in [self.scale, self.scale - 256].into_iter().enumerate() {
                for (n, &at) in places.iter().enumerate() {
                    self.vectors[way][at] = moved.vectors[if parted { n / 2 } else { 0 }].map(|v| (v * scale + 128) >> 8);
                }
            }
        } else {
            let both = ways[0] == Way::Both;
            // Which motions differ from the prediction, the first in the highest bit.
            let differs = match (count, both) {
                (1, false) => usize::from(told),
                (1, true) if skipped => 0,
                (1, true) | (2, false) => tables.two[head.two_table].read(bits)?,
                _ => tables.four[head.four_table].read(bits)?,
            };
            let each = if both { 2 } else { 1 };
            let all = usize::from(count) * each;
            for k in 0..all {
                let on = differs >> (all - 1 - k) & 1 != 0;
                // The block it concerns, and all that it covers.
                let n = match count {
                    1 => 0,
                    2 => 2 * (k / each),
                    _ => k,
                };
                let way = if both { k % 2 } else { usize::from(ways[n / 2] == Way::Backward) };
                let v = self.woven_vector(bits, (x, y), n, parted, way, on)?;
                for (m, &at) in places.iter().enumerate() {
                    if count == 1 || count == 2 && m / 2 == n / 2 || m == n {
                        self.vectors[way][at] = v;
                    }
                }
            }
            if between && !both {
                self.fill(x, y, parted, ways);
            }
        }
        for n in 0..usize::from(count) {
            let n = if count == 2 { 2 * n } else { n };
            for way in 0..2 {
                let wanted = [Way::Forward, Way::Backward][way];
                if ways[n / 2] == wanted || ways[n / 2] == Way::Both {
                    self.bring(x, y, n, count, way, ways[n / 2] == Way::Both && way == 1);
                }
            }
        }
        if coded == 0 {
            return Some(());
        }
        self.changed(bits, (x, y), coded)
    }

    /// 10.8.6.7.1: the direction that is not used gets what it would have been predicted to be.
    fn fill(&mut self, x: usize, y: usize, parted: bool, ways: [Way; 2]) {
        let places = self.places(x, y);
        if ways[0] != ways[1] {
            // One in each direction: both lines get it.
            for (half, way) in ways.into_iter().enumerate() {
                let way = usize::from(way == Way::Backward);
                let v = self.vectors[way][places[2 * half]];
                places.iter().for_each(|&at| self.vectors[way][at] = v);
            }
            return;
        }
        let way = usize::from(ways[0] == Way::Forward);
        let guesses = [0, 2].map(|n| self.guess_woven((x, y), n, true, way));
        for (n, &at) in places.iter().enumerate() {
            self.vectors[way][at] = guesses[if parted { n / 2 } else { 0 }];
        }
    }

    /// Fetches what a motion covers, in the luma and the chroma.
    fn bring(&mut self, x: usize, y: usize, n: usize, count: u8, way: usize, mean: bool) {
        let v = self.vectors[way][self.places(x, y)[n]];
        let parted = self.parted[y * self.mbs.0 + x];
        // Figure 148.
        const ROUND: [i32; 16] = [0, 0, 1, 2, 4, 4, 5, 6, 2, 2, 3, 8, 6, 6, 7, 12];
        let colour = [chroma(v, false)[0], if parted { (v[1] >> 4) * 8 + ROUND[(v[1] & 15) as usize] } else { chroma(v, false)[1] }];
        let across = if count == 4 { n % 2 } else { 0 };
        for plane in 0..3 {
            let size = if plane == 0 { 16 } else { 8 };
            let v = if plane == 0 { v } else { colour };
            // The lines of the fields are interleaved, otherwise the blocks are below each other.
            let down = if count == 1 { 0 } else if parted { n / 2 } else { n / 2 * size / 2 };
            let at = [size * x + across * size / 2, size * y + down];
            let high = if count == 1 { size } else { size / 2 };
            match (size, count) {
                (16, 4) => self.strip::<8>(plane, at, high, v, parted, way, mean),
                (16, _) => self.strip::<16>(plane, at, high, v, parted, way, mean),
                (_, 4) => self.strip::<4>(plane, at, high, v, parted, way, mean),
                _ => self.strip::<8>(plane, at, high, v, parted, way, mean),
            }
        }
    }

    /// 10.7.4.1: the lines of a field are fetched from those the motion points to.
    #[allow(clippy::too_many_arguments)]
    fn strip<const W: usize>(&mut self, n: usize, at: [usize; 2], high: usize, v: Vector, parted: bool, way: usize, mean: bool) {
        let Some(from) = self.references[way] else { return };
        let mut source = from.plane(n);
        let mut place = at.map(|p| p as i32);
        let (mut v, plane) = (v, &mut self.planes[n]);
        let mut step = plane.stride;
        if parted {
            let line = place[1] + (v[1] >> 2);
            source.field = Some((line & 1) as usize);
            (place[1], v[1], step) = (line >> 1, v[1] & 3, 2 * step);
        }
        let mut spare = [0; 256];
        let to = &mut plane.data[at[1] * plane.stride + at[0]..];
        let (out, apart): (&mut [u8], usize) = if mean { (&mut spare, W) } else { (&mut *to, step) };
        let rounding = self.head.rounding;
        if n > 0 { source.bilinear::<W>(place, v, high, rounding, out, apart) } else { source.bicubic::<W>(place, v, high, rounding, out, apart) }
        if mean {
            average(to, step, &spare, W, high);
        }
    }

    /// Figures 153 to 156: the lines are filtered only against others from the same field.
    pub(super) fn smooth_woven(&mut self) {
        let quant = self.head.quant as i32;
        let (w, h) = self.mbs;
        let split = |kind: u8, down: bool| if down { matches!(kind, 1 | 3) } else { kind >= 2 };
        for mb in 0..w * h {
            let (x, y) = (mb % w, mb / w);
            let (top, bottom) = (self.starts[y], y + 1 == h || self.starts[y + 1]);
            let kinds = self.places(x, y).map(|at| split(self.shapes[0][at].kind, true));
            let plane = &mut self.planes[0];
            let stride = plane.stride;
            let base = 16 * y * stride + 16 * x;
            // Two rows of two segments, across the edge below row `row`.
            let mut edge = |row: usize, column: usize| {
                (0..2).for_each(|k| smooth(&mut plane.data, base + row * stride + 8 * column + 4 * k, 2 * stride, 1, quant));
            };
            for n in 0..4 {
                let (row, column) = (n / 2, n % 2);
                if self.fields[mb] {
                    if kinds[n] {
                        edge(8 + row, column);
                    }
                    if !bottom {
                        edge(16 + row, column);
                    }
                } else {
                    if kinds[n] && !(if row == 0 { top } else { bottom }) {
                        (4..6).for_each(|r| edge(8 * row + r, column));
                    }
                    if row == 0 || !bottom {
                        (8..10).for_each(|r| edge(8 * row + r, column));
                    }
                }
            }
            for n in 1..3 {
                let kind = split(self.shapes[n][mb].kind, true);
                let plane = &mut self.planes[n];
                let stride = plane.stride;
                let base = 8 * y * stride + 8 * x;
                let rows = [4, 5, 8, 9].into_iter().filter(|&r| !bottom && (r >= 8 || kind && !top));
                for row in rows {
                    (0..2).for_each(|k| smooth(&mut plane.data, base + row * stride + 4 * k, 2 * stride, 1, quant));
                }
            }
        }
        for mb in 0..w * h {
            let (x, y) = (mb % w, mb / w);
            let last = x + 1 == w;
            let kinds = self.places(x, y).map(|at| split(self.shapes[0][at].kind, false));
            let plane = &mut self.planes[0];
            let stride = plane.stride;
            let base = 16 * y * stride + 16 * x;
            for (n, &kind) in kinds.iter().enumerate() {
                let (row, column) = (n / 2, n % 2);
                let from = if self.fields[mb] { [row, row + 8] } else { [8 * row, 8 * row + 1] };
                for edge in [4, 8].into_iter().filter(|&e| if e == 4 { kind } else { column == 0 || !last }) {
                    from.iter().for_each(|r| smooth(&mut plane.data, base + r * stride + 8 * column + edge, 1, 2 * stride, quant));
                }
            }
            for n in 1..3 {
                let kind = split(self.shapes[n][mb].kind, false);
                let plane = &mut self.planes[n];
                let stride = plane.stride;
                let base = 8 * y * stride + 8 * x;
                for edge in [4, 8].into_iter().filter(|&e| if e == 4 { kind } else { !last }) {
                    (0..2).for_each(|r| smooth(&mut plane.data, base + r * stride + edge, 1, 2 * stride, quant));
                }
            }
        }
    }
}
