//! The motion: what the neighbors suggest (ITU-T H.264, 8.4.1), and the search
//! for a block that resembles the source.
use super::code::Job;
use super::lanes;
use super::mb::{Mb, Mv, Shape};
use super::planes::Source;

/// The 8x8 squares in the block and around it, for one list. Row and column are counted
/// from -1.
#[derive(Clone, Copy)]
pub struct Around([(i8, Mv); 12]);

/// The square does not exist, or is not encoded yet.
const MISSING: i8 = -2;

impl Around {
    /// The neighbors to the left, above, and above right and above left.
    pub fn new(list: usize, [left, up, right, corner]: [Option<&Mb>; 4]) -> Self {
        let mut all = [(MISSING, [0; 2]); 12];
        let part = |mb: Option<&Mb>, part: usize| mb.map_or((MISSING, [0; 2]), |mb| (mb.refs[list][part], mb.mv[list][part]));
        all[0] = part(corner, 3);
        (all[1], all[2]) = (part(up, 2), part(up, 3));
        all[3] = part(right, 2);
        (all[4], all[8]) = (part(left, 1), part(left, 3));
        Self(all)
    }

    pub fn set(&mut self, part: usize, used: i8, mv: Mv) {
        self.0[5 + part / 2 * 4 + part % 2] = (used, mv);
    }

    fn get(&self, row: usize, column: usize) -> (i8, Mv) {
        self.0[row * 4 + column]
    }

    /// The motion predicted for a part that starts in the square `part`.
    pub fn guess(&self, shape: Shape, part: usize) -> Mv {
        let (row, column) = (1 + part / 2, 1 + part % 2);
        let wide = if matches!(shape, Shape::One | Shape::Rows) { 2 } else { 1 };
        let (a, b) = (self.get(row, column - 1), self.get(row - 1, column));
        let c = match self.get(row - 1, column + wide) {
            (MISSING, _) => self.get(row - 1, column - 1),
            c => c,
        };
        // The halves prefer a certain neighbor (8.4.1.3).
        let first = match (shape, part) {
            (Shape::Rows, 0) => b,
            (Shape::Rows, _) | (Shape::Columns, 0) => a,
            (Shape::Columns, _) => c,
            _ => (MISSING, [0; 2]),
        };
        if first.0 == 0 {
            return first.1;
        }
        median(a, b, c)
    }

    /// The motion in a P_Skip (8.4.1.1).
    pub fn skip(&self) -> Mv {
        let (a, b) = (self.get(1, 0), self.get(0, 1));
        let still = |n: (i8, Mv)| n.0 == MISSING || n == (0, [0; 2]);
        if still(a) || still(b) { [0; 2] } else { self.guess(Shape::One, 0) }
    }

    /// Is the list used by any neighbor? (8.4.1.2.2)
    pub fn used(&self) -> bool {
        let c = if self.get(0, 3).0 == MISSING { self.get(0, 0) } else { self.get(0, 3) };
        [self.get(1, 0), self.get(0, 1), c].iter().any(|n| n.0 == 0)
    }

    /// The neighbors' motions, to start searching from.
    pub fn starts(&self) -> [Mv; 3] {
        [self.get(1, 0).1, self.get(0, 1).1, self.get(0, 3).1]
    }
}

fn median(a: (i8, Mv), b: (i8, Mv), c: (i8, Mv)) -> Mv {
    if b.0 == MISSING && c.0 == MISSING && a.0 != MISSING {
        return a.1;
    }
    let mut same = [a, b, c].into_iter().filter(|n| n.0 == 0);
    if let (Some(only), None) = (same.next(), same.next()) {
        return only.1;
    }
    [0, 1].map(|i| {
        let (a, b, c) = (a.1[i], b.1[i], c.1[i]);
        a.max(b).min(a.min(b).max(c))
    })
}

/// A component of the difference takes roughly this many bits.
#[inline(always)]
pub fn bits(delta: i32) -> u32 {
    let size = delta.unsigned_abs();
    if size == 0 { 1 } else { 2 * (32 - size.leading_zeros()) + 1 }
}

/// A block to find in another picture.
pub struct Search<'a> {
    pub src: &'a [u8],
    pub source: &'a Source<'a>,
    pub at: (usize, usize),
    pub size: (usize, usize),
    pub guess: Mv,
    /// What a bit is worth, in sixteenths.
    pub price: u32,
    /// How far it may go, in whole pixels.
    pub x: (i32, i32),
    pub y: (i32, i32),
}

/// The cost of a motion: sixteen times the error plus the bits.
pub type Found = (u32, Mv);

impl<'a> Search<'a> {
    pub fn new(src: &'a [u8], source: &'a Source<'a>, at: (usize, usize), size: (usize, usize), guess: Mv, price: u32, job: &Job) -> Self {
        let (up, down) = Source::reach(at.1, size.1, 16 * job.height);
        let y = (up.max(-job.vertical), down.min(job.vertical - 1));
        Self { src, source, at, size, guess, price, x: Source::reach(at.0, size.0, 16 * job.width), y }
    }

    /// The same search for a part of the block.
    pub fn part(&self, part: usize, size: (usize, usize), guess: Mv, job: &Job) -> Self {
        let (x, y) = (part % 2 * 8, part / 2 * 8);
        Self::new(&self.src[16 * y + x..], self.source, (self.at.0 + x, self.at.1 + y), size, guess, self.price, job)
    }

    /// The best from any of the positions in `starts`.
    pub fn best(&self, starts: &[Mv], steps: u32, rounds: [u32; 2]) -> Found {
        self.fine(self.coarse(starts, steps), rounds)
    }

    pub fn price(&self, mv: Mv) -> u32 {
        self.price * (bits(i32::from(mv[0]) - i32::from(self.guess[0])) + bits(i32::from(mv[1]) - i32::from(self.guess[1])))
    }

    #[inline(always)]
    fn sad(&self, x: i32, y: i32) -> u32 {
        let mv = [(4 * x) as i16, (4 * y) as i16];
        16 * lanes::sad(self.src, 16, self.size, self.source.luma(self.at, mv)) + self.price(mv)
    }

    fn satd(&self, mv: Mv) -> u32 {
        16 * lanes::satd(self.src, 16, self.size, self.source.luma(self.at, mv)) + self.price(mv)
    }

    /// The nearest allowed motion in whole pixels.
    fn whole(&self, mv: Mv) -> (i32, i32) {
        ((i32::from(mv[0]) + 2 >> 2).clamp(self.x.0, self.x.1), (i32::from(mv[1]) + 2 >> 2).clamp(self.y.0, self.y.1))
    }

    /// Is the motion allowed?
    pub fn allows(&self, mv: Mv) -> bool {
        let inside = |v: i16, (low, high): (i32, i32)| (4 * low..=4 * high).contains(&i32::from(v));
        inside(mv[0], self.x) && inside(mv[1], self.y)
    }

    /// Whole pixels: the best of the suggestions, and downhill from there.
    fn coarse(&self, starts: &[Mv], steps: u32) -> Mv {
        let mut tried = [(i32::MAX, 0); 12];
        let mut best = (u32::MAX, 0, 0);
        for (i, &mv) in starts.iter().enumerate() {
            let (x, y) = self.whole(mv);
            if !tried[..i].contains(&(x, y)) {
                best = best.min((self.sad(x, y), x, y));
            }
            tried[i] = (x, y);
        }
        let inside = |x: i32, y: i32| (self.x.0..=self.x.1).contains(&x) && (self.y.0..=self.y.1).contains(&y);
        // A hexagon as long as it gets better, and last the eight nearest.
        const RING: [(i32, i32); 6] = [(-2, 0), (-1, 2), (1, 2), (2, 0), (1, -2), (-1, -2)];
        let mut from = None;
        for _ in 0..steps {
            let (_, x, y) = best;
            let mut next = None;
            for (n, (dx, dy)) in RING.into_iter().enumerate() {
                // Only the three that were not tried from the previous position.
                if from.is_some_and(|from: usize| (n + 6 - from + 1) % 6 > 2) || !inside(x + dx, y + dy) {
                    continue;
                }
                let cost = self.sad(x + dx, y + dy);
                if cost < best.0 {
                    best = (cost, x + dx, y + dy);
                    next = Some(n);
                }
            }
            if next.is_none() {
                break;
            }
            from = next;
        }
        let (_, x, y) = best;
        for (dx, dy) in [(0, -1), (-1, 0), (1, 0), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)] {
            if inside(x + dx, y + dy) {
                best = best.min((self.sad(x + dx, y + dy), x + dx, y + dy));
            }
        }
        [(4 * best.1) as i16, (4 * best.2) as i16]
    }

    /// Half and then quarter pixels.
    fn fine(&self, start: Mv, rounds: [u32; 2]) -> Found {
        let mut best = (self.satd(start), start);
        for (step, rounds) in [2, 1].into_iter().zip(rounds) {
            let mut from = [0, 0];
            for _ in 0..rounds {
                let centre = best.1;
                let mut next = from;
                for way in [[0, -step], [-step, 0], [step, 0], [0, step]] {
                    let mv = [centre[0] + way[0], centre[1] + way[1]];
                    // Not back to where it came from.
                    if way == [-from[0], -from[1]] || !self.allows(mv) {
                        continue;
                    }
                    let cost = self.satd(mv);
                    if cost < best.0 {
                        best = (cost, mv);
                        next = way;
                    }
                }
                if best.1 == centre {
                    break;
                }
                from = next;
            }
        }
        best
    }
}
