//! The parsing of a tile column (6.4 and 9.3): blocks, motion and
//! coefficients. No pixels are computed here. What is needed for them
//! is handed out in a `Chunk` per row of 64x64 squares.
use std::sync::LazyLock;

use super::bits::BoolDecoder;
use super::header::{Compound, Header, SWITCHABLE};
use super::mvref::{self, Mv, Search};
use super::probs::{Counts, Modes, Probs, ReferenceMode, TX_32X32, TX_4X4, TX_8X8, TX_SELECT};
use super::tables as t;

/// The block sizes in the standard's order, from 4x4 to 64x64: width
/// and height in 4x4 and 8x8 units.
pub const WIDE_4: [u8; 13] = [1, 1, 2, 2, 2, 4, 4, 4, 8, 8, 8, 16, 16];
pub const HIGH_4: [u8; 13] = [1, 2, 1, 2, 4, 2, 4, 8, 4, 8, 16, 8, 16];
pub const WIDE_8: [u8; 13] = [1, 1, 1, 1, 1, 2, 2, 2, 4, 4, 4, 8, 8];
pub const HIGH_8: [u8; 13] = [1, 1, 1, 1, 2, 1, 2, 4, 2, 4, 8, 4, 8];
pub const BLOCK_8X8: u8 = 3;
const BLOCK_64X64: u8 = 12;
const MAX_TX: [u8; 13] = [0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 3];
const SIZE_GROUP: [u8; 13] = [0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3, 3];

pub const DC_PRED: u8 = 0;
pub const NEAREST: u8 = 10;
pub const NEAR: u8 = 11;
pub const ZERO: u8 = 12;
pub const NEW: u8 = 13;

/// Which transform a prediction mode gives (mode2txfm_map). Bit 0 is
/// vertical ADST and bit 1 is horizontal ADST.
pub const TX_TYPE: [u8; 14] = [0, 1, 2, 0, 3, 1, 2, 2, 1, 3, 0, 0, 0, 0];

/// A decoded block.
#[derive(Clone, Copy, Default)]
pub struct Block {
    /// In 8x8 units.
    pub row: u16,
    pub col: u16,
    pub size: u8,
    pub tx: u8,
    pub uv_tx: u8,
    /// No coefficients.
    pub skip: bool,
    /// The deblocking filter's strength.
    pub level: u8,
    pub filter: u8,
    /// 0 is none: then the block is predicted from its own picture.
    pub refs: [u8; 2],
    /// For each 4x4 part.
    pub modes: [u8; 4],
    pub uv_mode: u8,
    pub mv: [[Mv; 2]; 4],
}

impl Block {
    pub fn inter(&self) -> bool {
        self.refs[0] > 0
    }
}

/// Everything about a row of 64x64 squares in a tile column.
#[derive(Default)]
pub struct Chunk {
    pub blocks: Vec<Block>,
    /// For each transform block in order: first the number of coefficients,
    /// then the place in the ten lowest bits, column by column, and the value
    /// above them.
    pub coefs: Vec<u32>,
}

/// The motion in an 8x8 unit. Aligned to four bytes, so that it is copied in few
/// steps.
#[derive(Clone, Copy, Default)]
#[repr(align(4))]
pub struct Mi {
    pub mv: [Mv; 2],
    pub refs: [u8; 2],
    pub mode: u8,
}

/// What the probabilities depend on in the blocks above and to the left.
#[derive(Clone, Copy, Default)]
struct Edge {
    skip: bool,
    tx: u8,
    filter: u8,
    refs: [u8; 2],
    modes: [u8; 2],
    predicted: bool,
    partition: u8,
}

/// Computed from the header, the same for the whole picture.
pub struct Derived {
    /// [segment][chroma][ac]
    pub quant: [[[i32; 2]; 2]; 8],
    /// [segment][reference][motion]
    pub level: [[[u8; 2]; 4]; 8],
}

impl Derived {
    pub fn new(h: &Header) -> Self {
        let depth = usize::from(h.format.depth - 8) / 2;
        let at = |table: &[[i32; 256]; 3], q: i32| table[depth][q.clamp(0, 255) as usize];
        let quant = std::array::from_fn(|segment| {
            let q = h.quant_index(segment);
            [[at(&t::DC_Q, q + i32::from(h.y_dc)), at(&t::AC_Q, q)], [at(&t::DC_Q, q + i32::from(h.uv_dc)), at(&t::AC_Q, q + i32::from(h.uv_ac))]]
        });
        // 8.8.1
        let f = &h.loop_filter;
        let shift = f.level >> 5;
        let level = std::array::from_fn(|segment| {
            let mut base = i32::from(f.level);
            if let Some(value) = h.segmentation.segments[segment].filter.filter(|_| h.segmentation.enabled) {
                base = (i32::from(value) + if h.segmentation.absolute { 0 } else { base }).clamp(0, 63);
            }
            std::array::from_fn(|reference| {
                std::array::from_fn(|mode| {
                    if !f.deltas {
                        return base as u8;
                    }
                    let mut delta = i32::from(f.reference[reference]);
                    if reference > 0 {
                        delta += i32::from(f.mode[mode]);
                    }
                    (base + (delta << shift)).clamp(0, 63) as u8
                })
            })
        });
        Self { quant, level }
    }
}

/// The order the coefficients come in: place (column by column), the two neighbors that give
/// the context, and band times eight.
type Scan = Vec<[u16; 4]>;

struct Lookup {
    /// [size][transform]
    scans: [[Scan; 4]; 4],
    /// The probabilities for node 2 and up, by the third one.
    pareto: [[u8; 8]; 256],
    /// The processor has BMI2 and LZCNT.
    #[cfg(target_arch = "x86_64")]
    bits: bool,
}

/// The coefficients' probabilities, like `CoefProbs` but with the band and
/// the context in one number: band * 8 + context. Then one mask is enough to
/// stay within the table, and the place is one shift away.
type FlatProbs = [[[[[u8; 4]; 64]; 2]; 2]; 4];

fn flat(probs: &Probs) -> Box<FlatProbs> {
    let mut all = Box::new([[[[[0; 4]; 64]; 2]; 2]; 4]);
    for (to, from) in all.iter_mut().flatten().flatten().zip(probs.coef.iter().flatten().flatten()) {
        for (to, from) in to.chunks_mut(8).zip(from) {
            for (to, from) in to.iter_mut().zip(from) {
                to[..3].copy_from_slice(from);
            }
        }
    }
    all
}

static LOOKUP: LazyLock<Lookup> = LazyLock::new(|| {
    let scan = |size: usize, kind: usize| -> Scan {
        let order: &[u16] = match (size, kind) {
            (0, 1) => &t::ROW_SCAN_4X4,
            (0, 2) => &t::COL_SCAN_4X4,
            (0, _) => &t::DEFAULT_SCAN_4X4,
            (1, 1) => &t::ROW_SCAN_8X8,
            (1, 2) => &t::COL_SCAN_8X8,
            (1, _) => &t::DEFAULT_SCAN_8X8,
            (2, 1) => &t::ROW_SCAN_16X16,
            (2, 2) => &t::COL_SCAN_16X16,
            (2, _) => &t::DEFAULT_SCAN_16X16,
            _ => &t::DEFAULT_SCAN_32X32,
        };
        let n = 4u16 << size;
        let kind = if size == 3 { 0 } else { kind };
        let one = |(at, &pos): (usize, &u16)| {
            // The neighbors, section 9.3.2 under more_coefs.
            let (above, left) = (pos.wrapping_sub(n), pos.wrapping_sub(1));
            let near = match (pos / n > 0, pos % n > 0) {
                (false, false) => [0, 0],
                (true, false) => [above, above],
                (false, true) => [left, left],
                (true, true) if kind == 2 => [above, above],
                (true, true) if kind == 1 => [left, left],
                (true, true) => [above, left],
            };
            // coefband_4x4 and coefband_8x8plus
            let limits: [usize; 5] = if size == 0 { [1, 3, 6, 10, 13] } else { [1, 3, 6, 10, 21] };
            let band = limits.iter().filter(|&&limit| at >= limit).count();
            // Column by column, the way the transform wants them.
            let turned = |pos: u16| pos % n * n + pos / n;
            [turned(pos), turned(near[0]), turned(near[1]), 8 * band as u16]
        };
        order.iter().enumerate().map(one).collect()
    };
    let mut pareto = [[0; 8]; 256];
    for (prob, row) in pareto.iter_mut().enumerate().skip(1) {
        let x = (prob - 1) / 2;
        for (node, value) in row.iter_mut().enumerate() {
            let a = u16::from(t::PARETO[x][node]);
            *value = if prob & 1 != 0 { a } else { (a + u16::from(t::PARETO[x + 1][node])) >> 1 } as u8;
        }
    }
    Lookup {
        scans: std::array::from_fn(|size| std::array::from_fn(|kind| scan(size, kind))),
        pareto,
        #[cfg(target_arch = "x86_64")]
        bits: is_x86_feature_detected!("bmi1") && is_x86_feature_detected!("bmi2") && is_x86_feature_detected!("lzcnt"),
    }
});

/// Extra bits for the large values (cat_probs).
const CAT: [(&[u8], u32); 5] =
    [(&[159], 5), (&[165, 145], 7), (&[173, 148, 140], 11), (&[176, 155, 140, 135], 19), (&[180, 157, 141, 134, 130], 35)];
const CAT6: [u8; 18] = [255, 255, 255, 255, 254, 254, 254, 252, 249, 243, 230, 196, 177, 153, 140, 133, 130, 129];

/// What a column needs to know about its picture.
#[derive(Clone, Copy)]
pub struct Context<'a> {
    pub header: &'a Header,
    pub derived: &'a Derived,
    pub modes: Modes,
    pub probs: &'a Probs,
    /// The previous picture's motion, when it may be used.
    pub motion: Option<&'a [Mi]>,
    /// Which segment each 8x8 unit belonged to most recently.
    pub segments: &'a [u8],
}

/// A tile column.
pub struct Tile<'a> {
    c: Context<'a>,
    coef_probs: Box<FlatProbs>,
    r: BoolDecoder<'a>,
    /// The columns in 8x8 units, and the picture's size.
    start: usize,
    end: usize,
    mi_cols: usize,
    mi_rows: usize,
    above: Vec<Edge>,
    left: [Edge; 8],
    /// The motion in the parts nearest below and to the right.
    above_sub: Vec<[[Mv; 2]; 2]>,
    left_sub: [[[Mv; 2]; 2]; 8],
    above_nonzero: [Vec<u8>; 3],
    left_nonzero: [[u8; 16]; 3],
    cache: Box<[u8; 1024]>,
    /// Counted only when needed.
    count: bool,
    pub counts: Box<Counts>,
    /// The units in the column, row by row.
    pub grid: Vec<Mi>,
    /// New segments, when the picture changes them.
    pub map: Vec<u8>,
    pub damaged: bool,
    /// The references that are used, one bit each.
    pub used: u8,
    out: Chunk,
}

/// The start of the column or the row (6.4.1).
pub fn tile_offset(index: usize, mi: usize, log2: u8) -> usize {
    (((index * mi.div_ceil(8)) >> log2) << 3).min(mi)
}

impl<'a> Tile<'a> {
    pub fn new(c: Context<'a>, column: usize) -> Self {
        let (mi_cols, mi_rows) = c.header.mi();
        let start = tile_offset(column, mi_cols, c.header.tiles.0);
        let end = tile_offset(column + 1, mi_cols, c.header.tiles.0);
        let width = end - start;
        let padded = width.next_multiple_of(8);
        let update_map = c.header.segmentation.enabled && c.header.segmentation.update_map;
        Self {
            c,
            coef_probs: flat(c.probs),
            r: BoolDecoder::plain(&[0]).expect("one byte"),
            start,
            end,
            mi_cols,
            mi_rows,
            above: vec![Edge::default(); padded],
            left: Default::default(),
            above_sub: vec![Default::default(); padded],
            left_sub: Default::default(),
            above_nonzero: std::array::from_fn(|_| vec![0; 2 * padded + 16]),
            left_nonzero: Default::default(),
            cache: Box::new([0; 1024]),
            count: !c.header.error_resilient && !c.header.parallel,
            counts: Box::default(),
            grid: vec![Mi::default(); width * mi_rows],
            map: vec![0; if update_map { width * mi_rows } else { 0 }],
            damaged: false,
            used: 0,
            out: Chunk::default(),
        }
    }

    /// The next tile in the column begins. Broken data is read as zeros.
    pub fn begin(&mut self, data: &'a [u8]) {
        self.r = BoolDecoder::new(data).unwrap_or_else(|| {
            self.damaged = true;
            BoolDecoder::plain(&[0]).expect("one byte")
        });
    }

    /// Checks that what was read also existed.
    fn check(&mut self) {
        self.damaged |= self.r.overrun();
    }

    /// A row of 64x64 squares, beginning at `row`.
    pub fn row(&mut self, row: usize, recycled: Chunk) -> Chunk {
        self.out = recycled;
        self.out.blocks.clear();
        self.out.coefs.clear();
        self.left = Default::default();
        self.left_sub = Default::default();
        self.left_nonzero = Default::default();
        for col in (self.start..self.end).step_by(8) {
            #[cfg(target_arch = "x86_64")]
            if LOOKUP.bits {
                self.partition::<true>(row, col, BLOCK_64X64);
                continue;
            }
            self.partition::<false>(row, col, BLOCK_64X64);
        }
        self.check();
        std::mem::take(&mut self.out)
    }

    /// 6.4.3. `size` is 8x8, 16x16, 32x32 or 64x64. `FAST` is for processors with BMI2 and LZCNT:
    /// every answer shifts a number of steps that must first be computed.
    #[inline(always)]
    fn partition<const FAST: bool>(&mut self, row: usize, col: usize, size: u8) {
        #[cfg(target_arch = "x86_64")]
        if FAST {
            // SAFETY: `row` chooses `FAST` only when the processor has it.
            unsafe { self.partition_fast(row, col, size) };
            return;
        }
        self.partition_plain(row, col, size);
    }

    #[inline(never)]
    fn partition_plain(&mut self, row: usize, col: usize, size: u8) {
        self.partition_steps::<false>(row, col, size);
    }

    #[cfg(target_arch = "x86_64")]
    #[inline(never)]
    #[target_feature(enable = "bmi1,bmi2,lzcnt")]
    fn partition_fast(&mut self, row: usize, col: usize, size: u8) {
        self.partition_steps::<true>(row, col, size);
    }

    #[inline(always)]
    fn partition_steps<const FAST: bool>(&mut self, row: usize, col: usize, size: u8) {
        if row >= self.mi_rows || col >= self.mi_cols {
            return;
        }
        let level = usize::from(size / 3 - 1);
        let wide = 1usize << level;
        let half = wide >> 1;
        let (has_rows, has_cols) = (row + half < self.mi_rows, col + half < self.mi_cols);
        let at = col - self.start;
        let bit = 3 - level;
        let context =
            level * 4 + 2 * usize::from(self.left[row & 7].partition >> bit & 1) + usize::from(self.above[at].partition >> bit & 1);
        let probs = if self.c.header.intra { &t::KF_PARTITION_PROBS[context] } else { &self.c.probs.partition[context] };
        let r = &mut self.r;
        let split = match (has_rows, has_cols) {
            (true, true) if !r.read(probs[0]) => 0,
            (true, true) if !r.read(probs[1]) => 1,
            (true, true) => 2 + usize::from(r.read(probs[2])),
            (false, true) => 1 + 2 * usize::from(r.read(probs[1])),
            (true, false) => 2 + usize::from(r.read(probs[2])),
            (false, false) => 3,
        };
        if self.count {
            self.counts.partition[context][split] += 1;
        }
        // Whole, two above each other, two beside each other, four.
        let part = [size, size - 1, size - 2, size - 3][split];
        if size == BLOCK_8X8 {
            self.block::<FAST>(row, col, part);
        } else {
            match split {
                0 => self.block::<FAST>(row, col, part),
                1 => {
                    self.block::<FAST>(row, col, part);
                    if has_rows {
                        self.block::<FAST>(row + half, col, part);
                    }
                }
                2 => {
                    self.block::<FAST>(row, col, part);
                    if has_cols {
                        self.block::<FAST>(row, col + half, part);
                    }
                }
                _ => {
                    for (y, x) in [(0, 0), (0, half), (half, 0), (half, half)] {
                        self.partition::<FAST>(row + y, col + x, part);
                    }
                    return;
                }
            }
        }
        // 15 >> log2 of the width in 4x4 units.
        let mask = |n: u8| 15u8 >> n.trailing_zeros();
        let (above, left) = (mask(WIDE_4[usize::from(part)]), mask(HIGH_4[usize::from(part)]));
        for i in 0..wide {
            if let Some(edge) = self.above.get_mut(at + i) {
                edge.partition = above;
            }
            self.left[(row + i) & 7].partition = left;
        }
    }

    /// 6.4.4. `FAST` is for processors with BMI2 and LZCNT:
    /// every answer shifts a number of steps that must first be computed.
    #[inline(always)]
    fn block<const FAST: bool>(&mut self, row: usize, col: usize, size: u8) {
        #[cfg(target_arch = "x86_64")]
        if FAST {
            // SAFETY: `row` chooses `FAST` only when the processor has it.
            unsafe { self.block_fast(row, col, size) };
            return;
        }
        self.block_plain(row, col, size);
    }

    #[inline(never)]
    fn block_plain(&mut self, row: usize, col: usize, size: u8) {
        self.block_steps::<false>(row, col, size);
    }

    #[cfg(target_arch = "x86_64")]
    #[inline(never)]
    #[target_feature(enable = "bmi1,bmi2,lzcnt")]
    fn block_fast(&mut self, row: usize, col: usize, size: u8) {
        self.block_steps::<true>(row, col, size);
    }

    #[inline(always)]
    fn block_steps<const FAST: bool>(&mut self, row: usize, col: usize, size: u8) {
        let s = usize::from(size);
        let h = self.c.header;
        let (wide, high) = (usize::from(WIDE_8[s]), usize::from(HIGH_8[s]));
        // The part that is in the picture, and in the column.
        let (w, hh) = (wide.min(self.end - col), high.min(self.mi_rows - row));
        let at = col - self.start;
        let up = (row > 0).then(|| self.above[at]);
        let left = (col > self.start).then(|| self.left[row & 7]);
        // A copy of its own, so that it may stay in registers.
        let mut own = self.r.clone();
        let r = &mut own;
        let mut b = Block { row: row as u16, col: col as u16, size, ..Block::default() };
        let mut predicted = false;

        let seg = &h.segmentation;
        let mut segment = 0;
        if seg.enabled {
            if h.intra {
                if seg.update_map {
                    segment = self.segment(r);
                }
            } else if !seg.update_map {
                segment = self.old_segment(row, col, w, hh);
            } else if seg.temporal {
                let context = usize::from(up.is_some_and(|e| e.predicted)) + usize::from(left.is_some_and(|e| e.predicted));
                predicted = r.read(seg.predicted[context]);
                segment = if predicted { self.old_segment(row, col, w, hh) } else { self.segment(r) };
            } else {
                segment = self.segment(r);
            }
            if seg.update_map {
                let width = self.end - self.start;
                for line in self.map[row * width + at..].chunks_mut(width).take(hh) {
                    line[..w].fill(segment as u8);
                }
            }
        }
        let features = if seg.enabled { seg.segments[segment] } else { Default::default() };

        if features.skip {
            b.skip = true;
        } else {
            let context = usize::from(up.is_some_and(|e| e.skip)) + usize::from(left.is_some_and(|e| e.skip));
            b.skip = r.read(self.c.probs.skip[context]);
            if self.count {
                self.counts.skip[context][usize::from(b.skip)] += 1;
            }
        }
        let mut inter = false;
        if !h.intra {
            inter = match features.reference {
                Some(reference) => reference != 0,
                None => self.is_inter(r, up, left),
            };
        }
        b.tx = self.tx_size(r, size, !b.skip || !inter, up, left);
        if inter {
            self.inter_modes(r, &mut b, features, up, left);
        } else if h.intra {
            self.key_modes(r, &mut b, up, left);
        } else {
            self.intra_modes(r, &mut b);
        }
        self.r = own;
        b.uv_tx = if size < BLOCK_8X8 {
            TX_4X4
        } else {
            let (x, y) = (WIDE_4[s] >> h.format.sx, HIGH_4[s] >> h.format.sy);
            b.tx.min(x.min(y).trailing_zeros() as u8).min(TX_32X32)
        };
        b.level = self.c.derived.level[segment][usize::from(b.refs[0])][usize::from(inter && b.modes[3] != ZERO)];

        if b.skip {
            self.clear_nonzero(row, at, s);
        } else {
            let from = self.out.coefs.len();
            let any = self.residual(&b, segment);
            if inter && size >= BLOCK_8X8 && !any {
                b.skip = true;
                self.out.coefs.truncate(from);
            }
        }

        let edge = Edge { skip: b.skip, tx: b.tx, filter: b.filter, refs: b.refs, modes: [b.modes[2], b.modes[3]], predicted, partition: 0 };
        for (i, e) in self.above[at..].iter_mut().take(wide).enumerate() {
            *e = Edge { partition: e.partition, ..edge };
            self.above_sub[at + i] = [b.mv[2], b.mv[3]];
        }
        for i in 0..high {
            let e = &mut self.left[(row + i) & 7];
            *e = Edge { partition: e.partition, modes: [b.modes[1], b.modes[3]], ..edge };
            self.left_sub[(row + i) & 7] = [b.mv[1], b.mv[3]];
        }
        let mi = Mi { mv: b.mv[3], refs: b.refs, mode: b.modes[3] };
        let width = self.end - self.start;
        for line in self.grid[row * width + at..].chunks_mut(width).take(hh) {
            line[..w].fill(mi);
        }
        self.out.blocks.push(b);
    }

    #[inline(always)]
    fn segment(&mut self, r: &mut BoolDecoder) -> usize {
        let tree = &self.c.header.segmentation.tree;
        let a = usize::from(r.read(tree[0]));
        let b = usize::from(r.read(tree[1 + a]));
        let c = usize::from(r.read(tree[3 + 2 * a + b]));
        4 * a + 2 * b + c
    }

    /// 6.4.14
    fn old_segment(&self, row: usize, col: usize, w: usize, h: usize) -> usize {
        let lines = self.c.segments[row * self.mi_cols + col..].chunks(self.mi_cols).take(h);
        lines.flat_map(|line| &line[..w]).copied().min().unwrap_or(0).min(7).into()
    }

    /// 6.4.10
    #[inline(always)]
    fn tx_size(&mut self, r: &mut BoolDecoder, size: u8, choose: bool, up: Option<Edge>, left: Option<Edge>) -> u8 {
        let max = MAX_TX[usize::from(size)];
        if !(choose && self.c.modes.tx_mode == TX_SELECT && size >= BLOCK_8X8) {
            return max.min(self.c.modes.tx_mode).min(TX_32X32);
        }
        let near = |edge: Option<Edge>| edge.map(|e| if e.skip { max } else { e.tx });
        let (a, l) = (near(up), near(left));
        let above = a.or(l).unwrap_or(max);
        let left = l.or(a).unwrap_or(max);
        let context = usize::from(above + left > max);
        let probs = &self.c.probs.tx[usize::from(max)][context];
        let mut tx = 0;
        while tx < max && r.read(probs[usize::from(tx)]) {
            tx += 1;
        }
        if self.count {
            self.counts.tx[usize::from(max)][context][usize::from(tx)] += 1;
        }
        tx
    }

    #[inline(always)]
    fn intra_mode(r: &mut BoolDecoder, p: &[u8; 9]) -> u8 {
        if !r.read(p[0]) {
            return DC_PRED;
        }
        if !r.read(p[1]) {
            return 9;
        }
        if !r.read(p[2]) {
            return 1;
        }
        if !r.read(p[3]) {
            if !r.read(p[4]) {
                return 2;
            }
            return 4 + u8::from(r.read(p[5]));
        }
        if !r.read(p[6]) {
            return 3;
        }
        if !r.read(p[7]) {
            return 8;
        }
        6 + u8::from(r.read(p[8]))
    }

    /// The parts in a block below 8x8: which ones are read, and how large they are.
    fn parts(size: u8) -> (&'static [usize], usize, usize) {
        match size {
            0 => (&[0, 1, 2, 3], 1, 1),
            1 => (&[0, 1], 1, 2),
            2 => (&[0, 2], 2, 1),
            _ => (&[0], 2, 2),
        }
    }

    fn spread<T: Copy>(to: &mut [T; 4], at: usize, wide: usize, high: usize, value: T) {
        for y in 0..high {
            for x in 0..wide {
                to[(at + 2 * y + x) & 3] = value;
            }
        }
    }

    /// 6.4.6, in pictures without motion.
    #[inline(always)]
    fn key_modes(&mut self, r: &mut BoolDecoder, b: &mut Block, up: Option<Edge>, left: Option<Edge>) {
        let above = up.map_or([DC_PRED; 2], |e| e.modes);
        let left = left.map_or([DC_PRED; 2], |e| e.modes);
        let (parts, wide, high) = Self::parts(b.size);
        for &part in parts {
            let a = if part >= 2 { b.modes[part - 2] } else { above[part] };
            let l = if part & 1 != 0 { b.modes[part - 1] } else { left[part >> 1] };
            let mode = Self::intra_mode(r, &t::KF_Y_MODE_PROBS[usize::from(a)][usize::from(l)]);
            Self::spread(&mut b.modes, part, wide, high, mode);
        }
        b.uv_mode = Self::intra_mode(r, &t::KF_UV_MODE_PROBS[usize::from(b.modes[3])]);
    }

    /// 6.4.15, in pictures with motion.
    #[inline(always)]
    fn intra_modes(&mut self, r: &mut BoolDecoder, b: &mut Block) {
        let (parts, wide, high) = Self::parts(b.size);
        let context = usize::from(SIZE_GROUP[usize::from(b.size)]);
        for &part in parts {
            let mode = Self::intra_mode(r, &self.c.probs.y_mode[context]);
            if self.count {
                self.counts.y_mode[context][usize::from(mode)] += 1;
            }
            Self::spread(&mut b.modes, part, wide, high, mode);
        }
        let context = usize::from(b.modes[3]);
        b.uv_mode = Self::intra_mode(r, &self.c.probs.uv_mode[context]);
        if self.count {
            self.counts.uv_mode[context][usize::from(b.uv_mode)] += 1;
        }
    }

    #[inline(always)]
    fn is_inter(&mut self, r: &mut BoolDecoder, up: Option<Edge>, left: Option<Edge>) -> bool {
        let intra = |e: Edge| e.refs[0] == 0;
        let context = match (up, left) {
            (Some(a), Some(l)) if intra(a) && intra(l) => 3,
            (Some(a), Some(l)) => usize::from(intra(a) || intra(l)),
            (Some(e), None) | (None, Some(e)) => 2 * usize::from(intra(e)),
            (None, None) => 0,
        };
        let inter = r.read(self.c.probs.is_inter[context]);
        if self.count {
            self.counts.is_inter[context][usize::from(inter)] += 1;
        }
        inter
    }

    /// 6.4.16
    #[inline(always)]
    fn inter_modes(&mut self, r: &mut BoolDecoder, b: &mut Block, features: super::header::Segment, up: Option<Edge>, left: Option<Edge>) {
        let h = self.c.header;
        b.refs = match features.reference {
            Some(reference) => [reference, 0],
            None => self.references(r, up, left),
        };
        self.used |= (1 << b.refs[0] | 1 << b.refs[1]) >> 1;
        let compound = usize::from(b.refs[1] > 0);
        let (row, col) = (usize::from(b.row), usize::from(b.col));
        let at = col - self.start;
        let search = Search {
            grid: &self.grid,
            motion: self.c.motion,
            bias: &h.sign_bias,
            row,
            col,
            start: self.start,
            end: self.end,
            mi_cols: self.mi_cols,
            mi_rows: self.mi_rows,
            size: usize::from(b.size),
            above: self.above_sub[at],
            left: self.left_sub[row & 7],
            open: row >= 3 && row + 6 < self.mi_rows && at >= 3 && col + 6 < self.end,
        };
        let context = search.context();
        let mut near = [[Mv::default(); 2]; 2];
        for list in 0..=compound {
            near[list] = search.find(b.refs[list], None).map(|mv| search.best(mv, h.high_precision));
        }
        let mut mode = ZERO;
        if features.skip {
            // Smaller blocks may not have that property.
            self.damaged |= b.size < BLOCK_8X8;
        } else if b.size >= BLOCK_8X8 {
            mode = Self::inter_mode(r, &self.c, &mut self.counts, self.count, context);
        }
        b.filter = h.filter;
        if h.filter == SWITCHABLE {
            let of = |e: Option<Edge>| e.filter(|e| e.refs[0] > 0).map_or(3, |e| e.filter);
            let context = match (of(left), of(up)) {
                (l, a) if l == a => l,
                (3, a) => a,
                (l, 3) => l,
                _ => 3,
            };
            let probs = &self.c.probs.interp_filter[usize::from(context)];
            b.filter = if r.read(probs[0]) { 1 + u8::from(r.read(probs[1])) } else { 0 };
            if self.count {
                self.counts.interp_filter[usize::from(context)][usize::from(b.filter)] += 1;
            }
        }
        let mut lists = [[Mv::default(); 4]; 2];
        let (parts, wide, high) = Self::parts(b.size);
        for &part in parts {
            let mut candidates = near;
            if b.size < BLOCK_8X8 && !features.skip {
                mode = Self::inter_mode(r, &self.c, &mut self.counts, self.count, context);
                if mode == NEAREST || mode == NEAR {
                    for list in 0..=compound {
                        candidates[list] = mvref::sub_block(&search, b.refs[list], part, &lists[list]);
                    }
                }
            }
            for list in 0..=compound {
                let mv = match mode {
                    NEAREST => candidates[list][0],
                    NEAR => candidates[list][1],
                    NEW => {
                        let (mv, valid) = Self::read_mv(r, &self.c, &mut self.counts, self.count, near[list][0]);
                        self.damaged |= !valid;
                        mv
                    }
                    _ => Mv::default(),
                };
                Self::spread(&mut lists[list], part, wide, high, mv);
            }
            Self::spread(&mut b.modes, part, wide, high, mode);
        }
        for part in 0..4 {
            b.mv[part] = [lists[0][part], lists[1][part]];
        }
    }

    #[inline(always)]
    fn inter_mode(r: &mut BoolDecoder, c: &Context, counts: &mut Counts, count: bool, context: usize) -> u8 {
        let probs = &c.probs.inter_mode[context];
        let mode = if !r.read(probs[0]) {
            2
        } else if !r.read(probs[1]) {
            0
        } else {
            1 + 2 * usize::from(r.read(probs[2]))
        };
        if count {
            counts.inter_mode[context][mode] += 1;
        }
        NEAREST + mode as u8
    }

    /// 6.4.19. Also tells whether the vector is within what is allowed.
    #[inline(always)]
    fn read_mv(r: &mut BoolDecoder, c: &Context, counts: &mut Counts, count: bool, best: Mv) -> (Mv, bool) {
        let precise = c.header.high_precision && mvref::small(best);
        let p = &c.probs.mv_joint;
        let joint = if !r.read(p[0]) {
            0
        } else if !r.read(p[1]) {
            1
        } else {
            2 + usize::from(r.read(p[2]))
        };
        if count {
            counts.mv_joint[joint] += 1;
        }
        let mut mv = best;
        let mut valid = true;
        for (i, used) in [joint >= 2, joint & 1 != 0].into_iter().enumerate() {
            if !used {
                continue;
            }
            let (p, n) = (&c.probs.mv[i], &mut counts.mv[i]);
            let sign = r.read(p.sign);
            // mv_class_tree
            let tree = &p.classes;
            let class = if !r.read(tree[0]) {
                0
            } else if !r.read(tree[1]) {
                1
            } else if !r.read(tree[2]) {
                2 + usize::from(r.read(tree[3]))
            } else if !r.read(tree[4]) {
                4 + usize::from(r.read(tree[5]))
            } else if !r.read(tree[6]) {
                6
            } else if !r.read(tree[7]) {
                7 + usize::from(r.read(tree[8]))
            } else {
                9 + usize::from(r.read(tree[9]))
            };
            let mut whole = 0;
            if class == 0 {
                whole = usize::from(r.read(p.class0));
            } else {
                for bit in 0..class {
                    whole |= usize::from(r.read(p.bits[bit])) << bit;
                }
            }
            let fr = if class == 0 { &p.class0_fr[whole] } else { &p.fr };
            let part = if !r.read(fr[0]) {
                0
            } else if !r.read(fr[1]) {
                1
            } else {
                2 + usize::from(r.read(fr[2]))
            };
            let hp = usize::from(!precise || r.read(if class == 0 { p.class0_hp } else { p.hp }));
            if count {
                n.sign[usize::from(sign)] += 1;
                n.classes[class] += 1;
                // The last bit is also counted when it was not read.
                if class == 0 {
                    n.class0[whole] += 1;
                    n.class0_fr[whole][part] += 1;
                    n.class0_hp[hp] += 1;
                } else {
                    for bit in 0..class {
                        n.bits[bit][whole >> bit & 1] += 1;
                    }
                    n.fr[part] += 1;
                    n.hp[hp] += 1;
                }
            }
            let base = if class == 0 { 0 } else { 2 << (class + 2) };
            let size = (base + (whole << 3 | part << 1 | hp) + 1) as i32;
            let value = i32::from(mv[i]) + if sign { -size } else { size };
            valid &= value.abs() < 1 << 14;
            mv[i] = value.clamp(-(1 << 14) + 1, (1 << 14) - 1) as i16;
        }
        (mv, valid)
    }

    /// 6.4.17
    #[inline(always)]
    fn references(&mut self, r: &mut BoolDecoder, up: Option<Edge>, left: Option<Edge>) -> [u8; 2] {
        let p = self.c.probs;
        let compound = self.c.header.compound;
        let near = |e: Edge| Near { refs: e.refs };
        let (up, left) = (up.map(near), left.map(near));
        let mut double = self.c.modes.reference == ReferenceMode::Compound;
        if let (ReferenceMode::Select, Some(c)) = (self.c.modes.reference, compound) {
            let context = mode_context(up, left, c.fixed);
            double = r.read(p.comp_mode[context]);
            if self.count {
                self.counts.comp_mode[context][usize::from(double)] += 1;
            }
        }
        if let (true, Some(c)) = (double, compound) {
            let fixed = usize::from(self.c.header.sign_bias[usize::from(c.fixed)]);
            let context = compound_context(up, left, c, 1 - fixed);
            let pick = usize::from(r.read(p.comp_ref[context]));
            if self.count {
                self.counts.comp_ref[context][pick] += 1;
            }
            let mut refs = [c.fixed; 2];
            refs[1 - fixed] = c.variable[pick];
            return refs;
        }
        let context = single_context_1(up, left);
        let first = usize::from(r.read(p.single_ref[context][0]));
        if self.count {
            self.counts.single_ref[context][0][first] += 1;
        }
        if first == 0 {
            return [1, 0];
        }
        let context = single_context_2(up, left);
        let second = usize::from(r.read(p.single_ref[context][1]));
        if self.count {
            self.counts.single_ref[context][1][second] += 1;
        }
        [2 + second as u8, 0]
    }

    fn clear_nonzero(&mut self, row: usize, at: usize, size: usize) {
        for plane in 0..3 {
            let (sx, sy) = if plane == 0 { (0, 0) } else { (self.c.header.format.sx, self.c.header.format.sy) };
            let (x, y) = ((at * 2) >> sx, ((row & 7) * 2) >> sy);
            let (w, h) = (usize::from(WIDE_8[size] * 2) >> sx, usize::from(HIGH_8[size] * 2) >> sy);
            clear(&mut self.above_nonzero[plane], x, w);
            clear(&mut self.left_nonzero[plane], y, h);
        }
    }

    /// 6.4.21, only the coefficients. Tells whether there were any.
    #[inline(always)]
    fn residual(&mut self, b: &Block, segment: usize) -> bool {
        let format = self.c.header.format;
        let size = usize::from(b.size);
        let (row, at) = (usize::from(b.row), usize::from(b.col) - self.start);
        let mut any = false;
        for plane in 0..3 {
            let (sx, sy) = if plane == 0 { (0, 0) } else { (format.sx, format.sy) };
            let tx = if plane == 0 { b.tx } else { b.uv_tx };
            let step = 1usize << tx;
            let (w, h) = (usize::from(WIDE_8[size] * 2) >> sx, usize::from(HIGH_8[size] * 2) >> sy);
            let (x0, y0) = ((at * 2) >> sx, ((row & 7) * 2) >> sy);
            // What remains of the picture, in 4x4 units.
            let right = ((self.mi_cols * 2) >> sx) - ((usize::from(b.col) * 2) >> sx);
            let below = ((self.mi_rows * 2) >> sy) - ((row * 2) >> sy);
            for y in (0..h).step_by(step) {
                for x in (0..w).step_by(step) {
                    let mut nonzero = false;
                    if x < right && y < below {
                        let kind = if plane > 0 || tx == TX_32X32 || (tx == TX_4X4 && self.c.header.lossless) {
                            0
                        } else {
                            TX_TYPE[usize::from(b.modes[if b.size < BLOCK_8X8 { 2 * y + x } else { 0 }])]
                        };
                        nonzero = self.tokens(plane, x0 + x, y0 + y, tx, kind, b.inter(), segment);
                        any |= nonzero;
                    }
                    if x + step <= right && y + step <= below {
                        mark(&mut self.above_nonzero[plane], x0 + x, tx, nonzero);
                        mark(&mut self.left_nonzero[plane], y0 + y, tx, nonzero);
                        continue;
                    }
                    // Outside the picture there is nothing.
                    let (r, d) = (step.min(right.saturating_sub(x)), step.min(below.saturating_sub(y)));
                    let above = &mut self.above_nonzero[plane][x0 + x..x0 + x + step];
                    above[..r].fill(nonzero.into());
                    above[r..].fill(0);
                    for i in 0..step {
                        if let Some(left) = self.left_nonzero[plane].get_mut(y0 + y + i) {
                            *left = u8::from(nonzero && i < d);
                        }
                    }
                }
            }
        }
        any
    }

    /// 6.4.24
    #[allow(clippy::too_many_arguments)]
    #[inline(always)]
    fn tokens(&mut self, plane: usize, x: usize, y: usize, tx: u8, kind: u8, inter: bool, segment: usize) -> bool {
        let size = usize::from(tx);
        let inter = usize::from(inter);
        let colour = usize::from(plane > 0);
        let context = usize::from(marked(&self.above_nonzero[plane], x, tx)) + usize::from(marked(&self.left_nonzero[plane], y, tx));
        let probs = &self.coef_probs[size][colour][inter];
        // Most blocks are empty, and cost only this question.
        if !self.r.read(probs[context][0]) {
            self.counts.token[size][colour][inter].0[context][3] += u32::from(self.count);
            self.out.coefs.push(0);
            return false;
        }
        let lookup = &*LOOKUP;
        let scan = &lookup.scans[size][usize::from(kind)][..];
        let [dc, ac] = self.c.derived.quant[segment][colour];
        let t = Tokens {
            scan,
            probs,
            pareto: &lookup.pareto,
            context,
            quant: [dc, ac],
            half: u32::from(tx == TX_32X32),
            depth: self.c.header.format.depth,
            count: self.count.into(),
        };
        let counts = (
            &mut self.counts.token[size][colour][inter].0,
            &mut self.counts.more[size][colour][inter].0,
        );
        #[cfg(target_arch = "x86_64")]
        if lookup.bits {
            // SAFETY: the processor has what the build requires.
            unsafe { t.read_fast(&mut self.r, counts, &mut self.cache, &mut self.out.coefs) };
            return true;
        }
        t.read_plain(&mut self.r, counts, &mut self.cache, &mut self.out.coefs);
        true
    }
}

/// Is any of the `1 << tx` flags set?
#[inline(always)]
fn marked(line: &[u8], at: usize, tx: u8) -> bool {
    let line = line.get(at..).unwrap_or(&[]);
    match tx {
        0 => line.first().is_some_and(|&v| v != 0),
        1 => line.first_chunk().is_some_and(|v| u16::from_ne_bytes(*v) != 0),
        2 => line.first_chunk().is_some_and(|v| u32::from_ne_bytes(*v) != 0),
        _ => line.first_chunk().is_some_and(|v| u64::from_ne_bytes(*v) != 0),
    }
}

/// Clears `count` flags: 1, 2, 4, 8 or 16.
#[inline(always)]
fn clear(line: &mut [u8], at: usize, count: usize) {
    let line = &mut line[at..];
    match count {
        1 => line[0] = 0,
        2 => line[..2].copy_from_slice(&[0; 2]),
        4 => line[..4].copy_from_slice(&[0; 4]),
        8 => line[..8].copy_from_slice(&[0; 8]),
        16 => line[..16].copy_from_slice(&[0; 16]),
        _ => line[..count].fill(0),
    }
}

/// Sets the `1 << tx` flags.
#[inline(always)]
fn mark(line: &mut [u8], at: usize, tx: u8, value: bool) {
    let value = u8::from(value);
    let line = line.get_mut(at..).unwrap_or(&mut []);
    match tx {
        0 => line[..1].copy_from_slice(&[value]),
        1 => line[..2].copy_from_slice(&[value; 2]),
        2 => line[..4].copy_from_slice(&[value; 4]),
        _ => line[..8].copy_from_slice(&[value; 8]),
    }
}

/// What is known about a transform block before the coefficients are read.
struct Tokens<'a> {
    scan: &'a [[u16; 4]],
    probs: &'a [[u8; 4]; 64],
    pareto: &'a [[u8; 8]; 256],
    /// The context for the first one.
    context: usize,
    /// For the first one, and for the others.
    quant: [i32; 2],
    /// 1 when the values are to be halved.
    half: u32,
    depth: u8,
    /// 1 when what is read is to be counted.
    count: u32,
}

impl Tokens<'_> {
    /// A transform block that has something in it: the first question has been read.
    ///
    /// A function of its own, so that what changes for each symbol gets registers.
    #[inline(never)]
    fn read_plain(&self, r: &mut BoolDecoder, counts: (&mut [[u32; 4]; 64], &mut [u32; 64]), cache: &mut [u8; 1024], out: &mut Vec<u32>) {
        self.read(r, counts, cache, out)
    }

    /// Built for processors with BMI2 and LZCNT: every symbol shifts a
    /// number of steps that must first be computed.
    #[cfg(target_arch = "x86_64")]
    #[inline(never)]
    #[target_feature(enable = "bmi1,bmi2,lzcnt")]
    fn read_fast(&self, r: &mut BoolDecoder, counts: (&mut [[u32; 4]; 64], &mut [u32; 64]), cache: &mut [u8; 1024], out: &mut Vec<u32>) {
        self.read(r, counts, cache, out)
    }

    #[inline(always)]
    fn read(&self, decoder: &mut BoolDecoder, counts: (&mut [[u32; 4]; 64], &mut [u32; 64]), cache: &mut [u8; 1024], out: &mut Vec<u32>) {
        // A copy of its own, so that it may stay in registers.
        let mut own = decoder.clone();
        let r = &mut own;
        let (scan, probs, count) = (self.scan, self.probs, self.count);
        let (token_counts, more_counts) = counts;
        let head = out.len();
        out.reserve(scan.len() + 1);
        // First the count, then the coefficients.
        let (space, _) = out.spare_capacity_mut().split_at_mut(scan.len() + 1);
        let mut found = 0;

        // The neighbors are at most 5 each, so the context is also at most 5.
        let near = |cache: &[u8; 1024], entry: &[u16; 4]| {
            let sum = usize::from(cache[usize::from(entry[1]) & 1023]) + usize::from(cache[usize::from(entry[2]) & 1023]);
            ((sum + 1) >> 1) + usize::from(entry[3])
        };
        let mut quant = self.quant[0];
        let mut at = 0;
        // The band times eight plus the context. The first band is 0.
        let mut place = self.context;
        let mut first = true;
        'block: while let Some(mut entry) = scan.get(at) {
            if !first && !r.read(probs[place & 63][0]) {
                token_counts[place & 63][3] += count;
                break;
            }
            first = false;
            more_counts[place & 63] += count;
            while !r.read(probs[place & 63][1]) {
                token_counts[place & 63][0] += count;
                cache[usize::from(entry[0]) & 1023] = 0;
                quant = self.quant[1];
                at += 1;
                let Some(next) = scan.get(at) else { break 'block };
                entry = next;
                place = near(cache, entry);
            }
            let p = probs[place & 63][2];
            let (value, energy) = if !r.read(p) {
                token_counts[place & 63][1] += count;
                (1, 1)
            } else {
                token_counts[place & 63][2] += count;
                Self::large(r, &self.pareto[usize::from(p)], self.depth)
            };
            let pos = usize::from(entry[0]) & 1023;
            cache[pos] = energy;
            let value = (value as i32).wrapping_mul(quant) >> self.half;
            let sign = -i32::from(r.bit());
            let value = (value ^ sign).wrapping_sub(sign);
            found += 1;
            space[found].write((value.clamp(-(1 << 21), (1 << 21) - 1) << 10) as u32 | pos as u32);
            quant = self.quant[1];
            at += 1;
            if let Some(next) = scan.get(at) {
                place = near(cache, next);
            }
        }
        space[0].write(found as u32);
        // SAFETY: places 0 to `found` are written, in memory that `out` has.
        unsafe { out.set_len(head + 1 + found) };
        *decoder = own;
    }

    /// Values from two and up (token_tree and 6.4.26), with energy_class.
    #[inline(always)]
    fn large(r: &mut BoolDecoder, p: &[u8; 8], depth: u8) -> (u32, u8) {
        if !r.read(p[0]) {
            if !r.read(p[1]) {
                return (2, 2);
            }
            return (3 + u32::from(r.read_even(p[2])), 3);
        }
        let category = if !r.read(p[3]) {
            usize::from(r.read(p[4]))
        } else if !r.read(p[5]) {
            2 + usize::from(r.read(p[6]))
        } else {
            4 + usize::from(r.read(p[7]))
        };
        let extra = |r: &mut BoolDecoder, probs: &[u8]| probs.iter().fold(0, |v, &p| v << 1 | u32::from(r.read_even(p)));
        match CAT.get(category) {
            Some((probs, base)) => (base + extra(r, probs), if category < 2 { 4 } else { 5 }),
            None => (67 + extra(r, &CAT6[usize::from(12 - depth)..]), 5),
        }
    }
}

/// The references in a neighboring block.
#[derive(Clone, Copy)]
struct Near {
    refs: [u8; 2],
}

impl Near {
    fn intra(self) -> bool {
        self.refs[0] == 0
    }
    fn single(self) -> bool {
        self.refs[1] == 0
    }
    fn has(self, reference: u8) -> bool {
        self.refs[0] == reference || self.refs[1] == reference
    }
}

/// comp_mode in section 9.3.2.
fn mode_context(up: Option<Near>, left: Option<Near>, fixed: u8) -> usize {
    match (up, left) {
        (Some(a), Some(l)) => match (a.single(), l.single()) {
            (true, true) => usize::from((a.refs[0] == fixed) ^ (l.refs[0] == fixed)),
            (true, false) => 2 + usize::from(a.refs[0] == fixed || a.intra()),
            (false, true) => 2 + usize::from(l.refs[0] == fixed || l.intra()),
            (false, false) => 4,
        },
        (Some(e), None) | (None, Some(e)) => if e.single() { usize::from(e.refs[0] == fixed) } else { 3 },
        (None, None) => 1,
    }
}

/// comp_ref in section 9.3.2. `var` is the place of the variable reference.
fn compound_context(up: Option<Near>, left: Option<Near>, c: Compound, var: usize) -> usize {
    let [first, second] = c.variable;
    let pick = |e: Near| if e.single() { e.refs[0] } else { e.refs[var] };
    match (up, left) {
        (Some(a), Some(l)) => match (a.intra(), l.intra()) {
            (true, true) => 2,
            (false, true) => 1 + 2 * usize::from(pick(a) != second),
            (true, false) => 1 + 2 * usize::from(pick(l) != second),
            (false, false) => {
                let (va, vl) = (pick(a), pick(l));
                if va == vl && second == va {
                    0
                } else if a.single() && l.single() {
                    if (va == c.fixed && vl == first) || (vl == c.fixed && va == first) {
                        4
                    } else if va == vl {
                        3
                    } else {
                        1
                    }
                } else if a.single() || l.single() {
                    let (double, single) = if l.single() { (va, vl) } else { (vl, va) };
                    if double == second && single != second {
                        1
                    } else if single == second && double != second {
                        2
                    } else {
                        4
                    }
                } else if va == vl {
                    4
                } else {
                    2
                }
            }
        },
        (Some(e), None) | (None, Some(e)) => {
            if e.intra() {
                2
            } else {
                (if e.single() { 3 } else { 4 }) * usize::from(pick(e) != second)
            }
        }
        (None, None) => 2,
    }
}

const LAST: u8 = 1;
const GOLDEN: u8 = 2;

/// single_ref_p1 in section 9.3.2.
fn single_context_1(up: Option<Near>, left: Option<Near>) -> usize {
    let one = |e: Near| if e.single() { 4 * usize::from(e.refs[0] == LAST) } else { 1 + usize::from(e.has(LAST)) };
    match (up, left) {
        (Some(a), Some(l)) => match (a.intra(), l.intra()) {
            (true, true) => 2,
            (false, true) => one(a),
            (true, false) => one(l),
            (false, false) => match (a.single(), l.single()) {
                (true, true) => 2 * usize::from(a.refs[0] == LAST) + 2 * usize::from(l.refs[0] == LAST),
                (false, false) => 1 + usize::from(a.has(LAST) || l.has(LAST)),
                (up_single, _) => {
                    let (single, double) = if up_single { (a, l) } else { (l, a) };
                    if single.refs[0] == LAST { 3 + usize::from(double.has(LAST)) } else { usize::from(double.has(LAST)) }
                }
            },
        },
        (Some(e), None) | (None, Some(e)) => if e.intra() { 2 } else { one(e) },
        (None, None) => 2,
    }
}

/// single_ref_p2 in section 9.3.2.
fn single_context_2(up: Option<Near>, left: Option<Near>) -> usize {
    let golden = |e: Near| usize::from(e.has(GOLDEN));
    let one = |e: Near| {
        if !e.single() {
            1 + 2 * golden(e)
        } else if e.refs[0] == LAST {
            3
        } else {
            4 * golden(e)
        }
    };
    match (up, left) {
        (Some(a), Some(l)) => match (a.intra(), l.intra()) {
            (true, true) => 2,
            (false, true) => one(a),
            (true, false) => one(l),
            (false, false) => match (a.single(), l.single()) {
                (true, true) => match (a.refs[0] == LAST, l.refs[0] == LAST) {
                    (true, true) => 3,
                    (true, false) => 4 * golden(l),
                    (false, true) => 4 * golden(a),
                    (false, false) => 2 * golden(a) + 2 * golden(l),
                },
                (false, false) => if a.refs == l.refs { 3 * golden(a) } else { 2 },
                (up_single, _) => {
                    let (single, double) = if up_single { (a, l) } else { (l, a) };
                    match single.refs[0] {
                        GOLDEN => 3 + golden(double),
                        LAST => 1 + 2 * golden(double),
                        _ => golden(double),
                    }
                }
            },
        },
        (Some(e), None) | (None, Some(e)) => {
            if e.intra() || (e.refs[0] == LAST && e.single()) {
                2
            } else if e.single() {
                4 * golden(e)
            } else {
                3 * golden(e)
            }
        }
        (None, None) => 2,
    }
}

const _: () = assert!(TX_8X8 == 1);
