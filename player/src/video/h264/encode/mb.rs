//! A macroblock as it turned out, and how it is written with CABAC (7.3.5 and
//! 9.3).
use super::bits::Cabac;
use crate::video::h264::decode::cabac::{LAST_FRAME, LEVEL, SIG_FRAME};
use crate::video::h264::decode::tables::{LAST_8X8, SCAN_4X4, SCAN_8X8, SIG_8X8_FRAME};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// Nothing more than that it resembles the neighbors: P_Skip or B_Skip.
    Skip,
    Inter,
    /// Intra in blocks of 4x4, 8x8 or the whole.
    Small,
    Large,
    Whole,
}

impl Kind {
    pub fn intra(self) -> bool {
        !matches!(self, Kind::Skip | Kind::Inter)
    }
}

/// How the motion is split.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Shape {
    One,
    /// Two halves on top of each other.
    Rows,
    /// Two halves next to each other.
    Columns,
    Four,
}

pub type Mv = [i16; 2];

/// What the neighbors and the deblocking filter need to know. The 8x8 squares are
/// numbered 0 to 3 row by row, and the 4x4 blocks 0 to 15.
#[derive(Debug, Clone, Copy)]
pub struct Mb {
    pub kind: Kind,
    pub shape: Shape,
    /// B: squares where the motion is not written, one bit each.
    pub direct: u8,
    /// The transform is 8x8.
    pub large: bool,
    /// coded_block_pattern: four bits for luma and two for chroma.
    pub cbp: u8,
    pub qp: u8,
    /// intra_chroma_pred_mode and the mode for the whole block.
    pub chroma_mode: u8,
    pub mode: u8,
    /// The mode for each 4x4 block, 2 when it has none.
    pub modes: [u8; 16],
    /// Blocks with coefficients: luma, four bits Cb from 16 and Cr from 20,
    /// and DC for the three from 24.
    pub coded: u32,
    /// Whether the lists are used, for each square: 0 or -1.
    pub refs: [[i8; 4]; 2],
    pub mv: [[Mv; 4]; 2],
}

pub const LUMA_DC: u32 = 24;
pub const CHROMA_DC: u32 = 25;

impl Mb {
    pub fn new(kind: Kind, qp: u8) -> Self {
        Self {
            kind,
            shape: Shape::One,
            direct: 0,
            large: false,
            cbp: 0,
            qp,
            chroma_mode: 0,
            mode: 0,
            modes: [2; 16],
            coded: 0,
            refs: [[-1; 4]; 2],
            mv: [[[0; 2]; 4]; 2],
        }
    }
}

/// What is only written once: the levels, column by column as in
/// `kernels.rs`, and the difference of the motion from the predicted one.
#[derive(Clone)]
pub struct Rest {
    /// Four squares of 64: one 8x8 block, or two pairs of 4x4.
    pub luma: [i16; 256],
    pub luma_dc: [i16; 16],
    pub chroma: [[i16; 64]; 2],
    pub chroma_dc: [[i16; 4]; 2],
    pub delta: [[Mv; 4]; 2],
}

impl Rest {
    pub fn new() -> Self {
        Self { luma: [0; 256], luma_dc: [0; 16], chroma: [[0; 64]; 2], chroma_dc: [[0; 4]; 2], delta: [[[0; 2]; 4]; 2] }
    }
}

/// Zigzag for levels stored column by column: left and right block
/// in a pair, and 8x8.
pub static SCAN: [[u8; 16]; 2] = {
    let mut out = [[0; 16]; 2];
    let mut i = 0;
    while i < 32 {
        let at = SCAN_4X4[0][i % 16];
        out[i / 16][i % 16] = at % 4 * 8 + at / 4 + 4 * (i / 16) as u8;
        i += 1;
    }
    out
};
pub static SCAN_LARGE: [u8; 64] = {
    let mut out = [0; 64];
    let mut i = 0;
    while i < 64 {
        out[i] = SCAN_8X8[0][i] % 8 * 8 + SCAN_8X8[0][i] / 8;
        i += 1;
    }
    out
};

/// Which 4x4 block, row by row, is number n in the order they are written.
pub const RASTER: [u8; 16] = [0, 1, 4, 5, 2, 3, 6, 7, 8, 9, 12, 13, 10, 11, 14, 15];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Slice {
    P,
    B,
    I,
}

/// Writes the macroblocks of a slice in order.
pub struct Scribe {
    pub cabac: Cabac,
    slice: Slice,
    /// Is it written whether the transform is 8x8?
    high: bool,
    /// The QP that the previous block left behind, and whether it changed it.
    qp: u8,
    changed: bool,
    /// The difference of the motion, for the row above and the block to the left.
    above: Vec<[[[u8; 2]; 4]; 2]>,
    before: [[[u8; 2]; 4]; 2],
}

impl Scribe {
    pub fn new(cabac: Cabac, slice: Slice, width: usize, qp: u8, high: bool) -> Self {
        Self { cabac, slice, high, qp, changed: false, above: vec![[[[0; 2]; 4]; 2]; width], before: Default::default() }
    }

    /// Writes the block in column `x`. The answer is the QP that the deblocking filter must
    /// use: without a residual, that of the previous block applies.
    pub fn write(&mut self, x: usize, mb: &Mb, rest: &Rest, left: Option<&Mb>, up: Option<&Mb>) -> u8 {
        if x == 0 {
            self.before = Default::default();
        }
        let count = |f: &dyn Fn(&Mb) -> bool| usize::from(left.is_some_and(f)) + usize::from(up.is_some_and(f));
        if self.slice != Slice::I {
            let base = if self.slice == Slice::P { 11 } else { 24 };
            self.cabac.decide(base + count(&|n| n.kind != Kind::Skip), mb.kind == Kind::Skip);
        }
        let mut deltas = [[[0u8; 2]; 4]; 2];
        if mb.kind != Kind::Skip {
            self.kind(mb, count(&|n| !matches!(n.kind, Kind::Small | Kind::Large)), count(&|n| n.kind != Kind::Skip && !(n.kind == Kind::Inter && n.direct == 15 && n.shape == Shape::One)));
            match mb.kind {
                Kind::Small | Kind::Large => self.modes(mb, left, up, count(&|n| n.large)),
                Kind::Inter => deltas = self.motion(x, mb, rest),
                _ => {}
            }
            if mb.kind.intra() {
                self.cabac.unary([64 + count(&|n| n.kind.intra() && n.chroma_mode != 0), 67, 67], mb.chroma_mode.into(), 3);
            }
            if mb.kind != Kind::Whole {
                self.pattern(mb.cbp, left, up);
            }
            if self.high && mb.kind == Kind::Inter && mb.cbp & 15 != 0 {
                self.cabac.decide(399 + count(&|n| n.large), mb.large);
            }
        }
        self.before = deltas;
        self.above[x] = deltas;
        if mb.cbp != 0 || mb.kind == Kind::Whole {
            let delta = i32::from(mb.qp) - i32::from(self.qp);
            // The shortest way around the 52 steps (7-37).
            let delta = (delta + 26).rem_euclid(52) - 26;
            let code = if delta > 0 { 2 * delta - 1 } else { -2 * delta } as u32;
            self.cabac.unary([60 + usize::from(self.changed), 62, 63], code, u32::MAX);
            (self.qp, self.changed) = (mb.qp, delta != 0);
            self.residual(mb, rest, left, up);
        } else {
            self.changed = false;
        }
        self.qp
    }

    /// After each macroblock: was it the last in the slice?
    pub fn end(&mut self, last: bool) {
        self.cabac.terminate(last);
    }

    /// mb_type (9.3.2.5), and transform_size_8x8_flag for intra.
    fn kind(&mut self, mb: &Mb, plain: usize, other: usize) {
        if mb.kind == Kind::Inter {
            return if self.slice == Slice::P { self.kind_p(mb.shape) } else { self.kind_b(mb, other) };
        }
        let (first, ctx) = match self.slice {
            Slice::I => (3 + plain, [6, 7, 8, 9, 10]),
            Slice::P => {
                self.cabac.decide(14, true);
                (17, [18, 19, 19, 20, 20])
            }
            Slice::B => {
                self.cabac.decide(27 + other, true);
                [(30, true), (31, true), (32, true), (32, false), (32, true)].into_iter().for_each(|(ctx, bit)| self.cabac.decide(ctx, bit));
                (32, [33, 34, 34, 35, 35])
            }
        };
        let whole = mb.kind == Kind::Whole;
        self.cabac.decide(first, whole);
        if whole {
            self.cabac.terminate(false);
            let chroma = mb.cbp >> 4;
            self.cabac.decide(ctx[0], mb.cbp & 15 != 0);
            self.cabac.decide(ctx[1], chroma != 0);
            if chroma != 0 {
                self.cabac.decide(ctx[2], chroma == 2);
            }
            self.cabac.decide(ctx[3], mb.mode & 2 != 0);
            self.cabac.decide(ctx[4], mb.mode & 1 != 0);
        }
    }

    fn kind_p(&mut self, shape: Shape) {
        self.cabac.decide(14, false);
        let halves = matches!(shape, Shape::Rows | Shape::Columns);
        self.cabac.decide(15, halves);
        self.cabac.decide(if halves { 17 } else { 16 }, matches!(shape, Shape::Rows | Shape::Four));
        if shape == Shape::Four {
            // Each square is whole.
            (0..4).for_each(|_| self.cabac.decide(21, true));
        }
    }

    fn kind_b(&mut self, mb: &Mb, other: usize) {
        // Which lists a square uses: 0 the first, 1 the second, 2 both.
        let lists = |part: usize| match [mb.refs[0][part], mb.refs[1][part]] {
            [0, -1] => 0,
            [-1, 0] => 1,
            _ => 2,
        };
        let value = match mb.shape {
            Shape::One if mb.direct == 15 => 0,
            Shape::One => 1 + lists(0),
            Shape::Four => 22,
            _ => {
                // Table 7-14, sorted by what the two halves use.
                let second = lists(if mb.shape == Shape::Rows { 2 } else { 1 });
                [[4, 8, 12], [10, 6, 14], [16, 18, 20]][lists(0)][second] + usize::from(mb.shape == Shape::Columns)
            }
        };
        let c = &mut self.cabac;
        c.decide(27 + other, value != 0);
        let mut four = |bits: usize| {
            c.decide(30, true);
            [31, 32, 32, 32].into_iter().enumerate().for_each(|(i, ctx)| c.decide(ctx, bits >> (3 - i) & 1 != 0));
        };
        match value {
            0 => {}
            1 | 2 => [(30, false), (32, value == 2)].into_iter().for_each(|(ctx, bit)| c.decide(ctx, bit)),
            3..=10 => four(value - 3),
            11 => four(14),
            22 => four(15),
            _ => {
                four(8 + (value - 12) / 2);
                c.decide(32, value % 2 != 0);
            }
        }
        if mb.shape == Shape::Four {
            for part in 0..4 {
                let direct = mb.direct >> part & 1 != 0;
                c.decide(36, !direct);
                if !direct {
                    let lists = lists(part);
                    c.decide(37, lists == 2);
                    let bits: &[(usize, bool)] = if lists == 2 { &[(38, false), (39, false), (39, false)] } else { &[(39, lists == 1)] };
                    bits.iter().for_each(|&(ctx, bit)| c.decide(ctx, bit));
                }
            }
        }
    }

    fn modes(&mut self, mb: &Mb, left: Option<&Mb>, up: Option<&Mb>, large: usize) {
        if self.high {
            self.cabac.decide(399 + large, mb.large);
        }
        for &block in RASTER.iter().step_by(if mb.large { 4 } else { 1 }) {
            let block = usize::from(block);
            let guess = guess(mb, left, up, block);
            let mode = mb.modes[block];
            self.cabac.decide(68, mode == guess);
            if mode != guess {
                let rest = mode - u8::from(mode > guess);
                (0..3).for_each(|bit| self.cabac.decide(69, rest >> bit & 1 != 0));
            }
        }
    }

    /// mvd_l0 and mvd_l1. Each picture has a single reference in each list, so
    /// its number is never written.
    fn motion(&mut self, x: usize, mb: &Mb, rest: &Rest) -> [[[u8; 2]; 4]; 2] {
        let mut own = [[[0u8; 2]; 4]; 2];
        // The first square of each part, and how many squares it is wide and high.
        let parts: &[usize] = match mb.shape {
            Shape::One => &[0],
            Shape::Rows => &[0, 2],
            Shape::Columns => &[0, 1],
            Shape::Four => &[0, 1, 2, 3],
        };
        let (wide, high) = (matches!(mb.shape, Shape::One | Shape::Rows), matches!(mb.shape, Shape::One | Shape::Columns));
        for list in 0..2 {
            for &part in parts {
                if mb.refs[list][part] < 0 || mb.direct >> part & 1 != 0 {
                    continue;
                }
                let beside = if part & 1 == 0 { self.before[list][part + 1] } else { own[list][part - 1] };
                let above = if part < 2 { self.above[x][list][part + 2] } else { own[list][part - 2] };
                let delta = rest.delta[list][part];
                for n in 0..2 {
                    self.delta([40, 47][n], u32::from(beside[n]) + u32::from(above[n]), delta[n].into());
                }
                let size = delta.map(|d| d.unsigned_abs().min(127) as u8);
                for p in [Some(part), wide.then_some(part + 1), high.then_some(part + 2), (wide && high).then_some(3)].into_iter().flatten() {
                    own[list][p] = size;
                }
            }
        }
        own
    }

    fn delta(&mut self, base: usize, around: u32, delta: i32) {
        let (first, size) = (base + usize::from(around > 2) + usize::from(around > 32), delta.unsigned_abs());
        self.cabac.decide(first, size > 0);
        if size == 0 {
            return;
        }
        for n in 1..size.min(9) {
            self.cabac.decide((base + 2 + n as usize).min(base + 6), true);
        }
        if size < 9 {
            self.cabac.decide((base + 2 + size as usize).min(base + 6), false);
        } else {
            self.cabac.golomb(3, size - 9);
        }
        self.cabac.raw((delta < 0).into(), 1);
    }

    /// coded_block_pattern (9.3.3.1.1.4).
    fn pattern(&mut self, cbp: u8, left: Option<&Mb>, up: Option<&Mb>) {
        let empty = |n: Option<&Mb>, part: usize| n.is_some_and(|n| n.cbp >> part & 1 == 0);
        for part in 0..4 {
            let own = |part: usize| cbp >> part & 1 == 0;
            let a = if part & 1 == 0 { empty(left, part + 1) } else { own(part - 1) };
            let b = if part < 2 { empty(up, part + 2) } else { own(part - 2) };
            self.cabac.decide(73 + usize::from(a) + 2 * usize::from(b), cbp >> part & 1 != 0);
        }
        let chroma = cbp >> 4;
        let around = |least: u8| usize::from(left.is_some_and(|n| n.cbp >> 4 >= least)) + 2 * usize::from(up.is_some_and(|n| n.cbp >> 4 >= least));
        self.cabac.decide(77 + around(1), chroma != 0);
        if chroma != 0 {
            self.cabac.decide(81 + around(2), chroma == 2);
        }
    }

    fn residual(&mut self, mb: &Mb, rest: &Rest, left: Option<&Mb>, up: Option<&Mb>) {
        // A missing neighbor counts as full in intra and empty in inter.
        let missing = mb.kind.intra();
        let bit = |n: Option<&Mb>, bit: u32| n.map_or(missing, |n| n.coded >> bit & 1 != 0);
        let own = |bit: u32| mb.coded >> bit & 1 != 0;
        let whole = mb.kind == Kind::Whole;
        if whole {
            let ctx = usize::from(bit(left, LUMA_DC)) + 2 * usize::from(bit(up, LUMA_DC));
            self.block(0, ctx, own(LUMA_DC), 16, |i| rest.luma_dc[usize::from(SCAN_4X4[0][i])]);
        }
        for part in (0..4).filter(|part| mb.cbp >> part & 1 != 0) {
            if mb.large {
                let levels = &rest.luma[64 * part..][..64];
                self.levels(5, 64, |i| levels[usize::from(SCAN_LARGE[i])]);
                continue;
            }
            for n in 4 * part..4 * part + 4 {
                let at = u32::from(RASTER[n]);
                let a = if at & 3 == 0 { bit(left, at + 3) } else { own(at - 1) };
                let b = if at < 4 { bit(up, at + 12) } else { own(at - 4) };
                let levels = &rest.luma[32 * (n / 2)..][..32];
                let (cat, skip) = if whole { (1, 1) } else { (2, 0) };
                self.block(cat, usize::from(a) + 2 * usize::from(b), own(at), 16 - skip, |i| levels[usize::from(SCAN[n % 2][i + skip])]);
            }
        }
        if mb.cbp >> 4 == 0 {
            return;
        }
        for plane in 0..2 {
            let at = CHROMA_DC + plane as u32;
            let ctx = usize::from(bit(left, at)) + 2 * usize::from(bit(up, at));
            self.block(3, ctx, own(at), 4, |i| rest.chroma_dc[plane][i]);
        }
        if mb.cbp >> 4 == 1 {
            return;
        }
        for plane in 0..2 {
            for n in 0..4 {
                let at = 16 + 4 * plane as u32 + n as u32;
                let a = if n & 1 == 0 { bit(left, at + 1) } else { own(at - 1) };
                let b = if n < 2 { bit(up, at + 2) } else { own(at - 2) };
                let levels = &rest.chroma[plane][32 * (n / 2)..][..32];
                self.block(4, usize::from(a) + 2 * usize::from(b), own(at), 15, |i| levels[usize::from(SCAN[n % 2][i + 1])]);
            }
        }
    }

    /// coded_block_flag and the levels.
    fn block(&mut self, cat: usize, ctx: usize, coded: bool, count: usize, level: impl Fn(usize) -> i16) {
        self.cabac.decide(85 + 4 * cat + ctx, coded);
        if coded {
            self.levels(cat, count, level);
        }
    }

    /// The levels in a block that has any (7.3.5.3.3).
    #[inline(always)]
    fn levels(&mut self, cat: usize, count: usize, level: impl Fn(usize) -> i16) {
        let mut found = [0i16; 64];
        let mut total = 0;
        let last = (0..count).rev().find(|&i| level(i) != 0).unwrap_or(0);
        for i in 0..(last + 1).min(count - 1) {
            let (sig, end) = match cat {
                3 => (i, i),
                5 => (usize::from(SIG_8X8_FRAME[i]), usize::from(LAST_8X8[i])),
                _ => (i, i),
            };
            let value = level(i);
            self.cabac.decide(SIG_FRAME[cat] + sig, value != 0);
            if value != 0 {
                found[total] = value;
                total += 1;
                self.cabac.decide(LAST_FRAME[cat] + end, i == last);
            }
        }
        if last == count - 1 {
            found[total] = level(last);
            total += 1;
        }
        let (mut ones, mut larger) = (0, 0);
        for &value in found[..total].iter().rev() {
            let size = u32::from(value.unsigned_abs());
            self.cabac.decide(LEVEL[cat] + if larger != 0 { 0 } else { (1 + ones).min(4) }, size > 1);
            if size > 1 {
                let ctx = LEVEL[cat] + 5 + larger.min(if cat == 3 { 3 } else { 4 });
                (2..size.min(15)).for_each(|_| self.cabac.decide(ctx, true));
                if size < 15 {
                    self.cabac.decide(ctx, false);
                } else {
                    self.cabac.golomb(0, size - 15);
                }
                larger += 1;
            } else {
                ones += 1;
            }
            self.cabac.raw((value < 0).into(), 1);
        }
    }
}

/// The mode that the neighbors suggest for a block (8.3.1.1).
pub fn guess(mb: &Mb, left: Option<&Mb>, up: Option<&Mb>, block: usize) -> u8 {
    let a = if block & 3 == 0 { left.map(|n| n.modes[block + 3]) } else { Some(mb.modes[block - 1]) };
    let b = if block < 4 { up.map(|n| n.modes[block + 12]) } else { Some(mb.modes[block - 4]) };
    a.zip(b).map_or(2, |(a, b)| a.min(b))
}
