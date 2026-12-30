//! The macroblocks in an ordinary picture (sections 8.1 to 8.4), and the blocks in all of them.
use super::block::{Block, Residue, flat, split, whole};
use super::filter::{self, Wide, smooth};
use super::header::{Head, Kind, Mode, Overlaps, Quants, Sequence, Vectors};
use super::motion::{Source, Vector, chroma, median3, together, wrap};
use super::tables::{SCAN_4X4, SCAN_4X8, SCAN_8X4, SCAN_8X8, SCAN_INTRA};
use super::vlc::{Coefficients, Sizes, TABLES, Tables, rate};
use crate::video::Plane;
use crate::video::mpeg2::bits::Bits;

/// What is kept of an intra block for those below and to the right.
#[derive(Clone, Copy, Default)]
pub(super) struct Edge {
    dc: i32,
    top: [i16; 8],
    left: [i16; 8],
}

/// Where a macroblock moved, for B pictures that come before. Two parts when
/// interlaced: the fields, or the upper and lower half.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Moved {
    pub vectors: [Vector; 2],
    /// The field fetched from the lines of the other parity.
    pub crossed: [bool; 2],
}

/// A picture to fetch pixels from.
#[derive(Clone, Copy)]
pub struct Reference<'a> {
    pub planes: &'a [Plane; 3],
    /// This is its size, in luma pixels, before the edge is repeated.
    pub size: (usize, usize),
    pub woven: bool,
}

impl<'a> Reference<'a> {
    pub(super) fn plane(&self, n: usize) -> Source<'a> {
        let small = u32::from(n > 0);
        let plane = &self.planes[n];
        Source {
            data: &plane.data, stride: plane.stride, width: (self.size.0 >> small) as i32, height: (self.size.1 >> small) as i32,
            woven: self.woven, field: None,
        }
    }
}

/// How a block is split, and which quarters have something.
#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub(super) struct Shape {
    pub kind: u8,
    pub coded: u8,
}

/// The quarters a part covers, by how the block is split.
fn quarters(kind: u32, parts: u8) -> u8 {
    match kind {
        0 => 15 * (parts & 1),
        1 => 3 * (parts & 1) | 12 * (parts >> 1 & 1),
        2 => 5 * (parts & 1) | 10 * (parts >> 1 & 1),
        _ => parts,
    }
}

/// Where a B picture can fetch from.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Way {
    Forward,
    Backward,
    Both,
}

pub struct Work<'a> {
    pub(super) seq: &'a Sequence,
    pub(super) head: &'a Head,
    pub(super) planes: &'a mut [Plane; 3],
    pub(super) references: [Option<Reference<'a>>; 2],
    pub(super) colocated: &'a [Moved],
    pub(super) mbs: (usize, usize),
    pub(super) tables: &'static Tables,
    /// Per 8x8 block in the luma, twice as many in each direction.
    pub(super) vectors: [Vec<Vector>; 2],
    pub(super) intra: Vec<bool>,
    pub(super) coded: Vec<bool>,
    pub(super) edges: [Vec<Edge>; 3],
    pub(super) shapes: [Vec<Shape>; 3],
    /// Per macroblock.
    pub(super) colour_intra: Vec<bool>,
    pub(super) colour_vectors: Vec<Vector>,
    pub(super) quants: Vec<u8>,
    pub(super) single: Vec<bool>,
    pub(super) smooths: Vec<bool>,
    pub(super) wide: Option<[Wide; 3]>,
    /// The row where the slice of the picture begins, and all such rows.
    pub(super) first: usize,
    pub(super) starts: Vec<bool>,
    pub(super) done: Vec<bool>,
    pub(super) sizes: Sizes,
    pub(super) scale: i32,
    // Only when interlaced.
    /// The first field of the same picture.
    pub(super) own: Option<Reference<'a>>,
    /// The number of pictures to the one before and the one after.
    pub(super) apart: [usize; 2],
    /// The motion goes to the lines of the other parity.
    pub(super) crossed: [Vec<bool>; 2],
    pub(super) colour_crossed: Vec<bool>,
    /// The macroblocks have the lines of the fields in separate blocks, each with its own motion.
    pub(super) fields: Vec<bool>,
    pub(super) parted: Vec<bool>,
}

/// Where between its two pictures a B picture is, in 256ths.
pub(super) fn part(fraction: (u32, u32)) -> i32 {
    const PARTS: [i32; 8] = [256, 128, 85, 64, 51, 43, 37, 32];
    fraction.0 as i32 * PARTS[fraction.1.clamp(1, 8) as usize - 1]
}

impl<'a> Work<'a> {
    pub fn new(
        seq: &'a Sequence, head: &'a Head, mbs: (usize, usize), planes: &'a mut [Plane; 3], references: [Option<Reference<'a>>; 2],
        colocated: &'a [Moved],
    ) -> Self {
        let count = mbs.0 * mbs.1;
        let wide = (head.overlaps != Overlaps::None && head.kind != Kind::B)
            .then(|| std::array::from_fn(|n| Wide { data: vec![0; planes[n].data.len()], stride: planes[n].stride }));
        let scale = if head.kind == Kind::B { part(head.fraction) } else { 0 };
        Self {
            seq, head, planes, references, colocated, mbs, tables: &TABLES,
            vectors: [vec![[0; 2]; 4 * count], vec![[0; 2]; if head.kind == Kind::B { 4 * count } else { 0 }]],
            intra: vec![false; 4 * count], coded: vec![false; 4 * count],
            edges: [vec![Edge::default(); 4 * count], vec![Edge::default(); count], vec![Edge::default(); count]],
            shapes: [vec![Shape::default(); 4 * count], vec![Shape::default(); count], vec![Shape::default(); count]],
            colour_intra: vec![false; count], colour_vectors: vec![[0; 2]; count], quants: vec![head.quant as u8; count], single: vec![true; count],
            smooths: vec![false; count], wide, first: 0, starts: vec![false; mbs.1 + 1], done: vec![false; count],
            sizes: Sizes::default(), scale,
            own: None, apart: [0; 2], crossed: std::array::from_fn(|n| vec![false; if n == 0 || head.kind == Kind::B { 4 * count } else { 0 }]),
            colour_crossed: vec![false; count], fields: vec![false; count], parted: vec![false; count],
        }
    }

    /// The macroblocks from a row on. False when it ended too early.
    pub fn slice(&mut self, bits: &mut Bits, from: usize, to: usize) -> bool {
        self.first = from;
        self.starts[from] = true;
        self.sizes = Sizes::new(self.head.quant < 8 || self.head.varies());
        for y in from..to.min(self.mbs.1) {
            for x in 0..self.mbs.0 {
                let whole = match self.head.kind {
                    Kind::I | Kind::BI => self.still(bits, x, y),
                    _ if self.head.mode == Mode::Fields => self.field(bits, x, y),
                    _ if self.head.mode == Mode::Frame => self.woven(bits, x, y),
                    Kind::B => self.between(bits, x, y),
                    _ => self.moving(bits, x, y),
                };
                if whole.is_none() || bits.overrun() {
                    return false;
                }
                self.done[y * self.mbs.0 + x] = true;
            }
            if self.seq.sync && !self.seq.advanced && y + 1 < self.mbs.1 && self.head.kind != Kind::B && self.head.kind != Kind::BI && !bits.flag() {
                // 8.8: a marker, and content that is not needed.
                bits.skip((bits.position().wrapping_neg() % 8) as u32);
                let long = bits.take(24) != 0xaa;
                bits.skip(if long { 88 } else { 40 });
            }
        }
        true
    }

    /// All macroblocks arrived.
    pub fn complete(&self) -> bool {
        self.done.iter().all(|&d| d)
    }


    /// When all macroblocks are done: smooths between them. Returns the motion.
    pub fn finish(mut self) -> Vec<Moved> {
        self.overlap();
        if self.seq.loop_filter && self.head.mode == Mode::Frame {
            self.smooth_woven();
        } else if self.seq.loop_filter {
            if self.head.kind == Kind::P || self.head.kind == Kind::B && self.head.mode == Mode::Fields { self.smooth_moving() } else { self.smooth_all() }
        }
        match (self.head.kind, self.head.mode) {
            (Kind::P, Mode::Fields) => self.field_moved(),
            (Kind::P, _) => self.moved(),
            _ => Vec::new(),
        }
    }

    fn moved(&self) -> Vec<Moved> {
        let (w, h) = self.mbs;
        (0..w * h).map(|mb| {
            let (x, y) = (mb % w, mb / w);
            let places = self.places(x, y);
            if self.head.mode == Mode::Frame {
                return Moved { vectors: [places[0], places[2]].map(|at| self.vectors[0][at]), ..Moved::default() };
            }
            let mut found = [[0; 2]; 4];
            let mut count = 0;
            for &at in places.iter().filter(|&&at| !self.intra[at]) {
                found[count] = self.vectors[0][at];
                count += 1;
            }
            let mut vector = if self.single[mb] { found[0] } else { together(&found[..count]).unwrap_or_default() };
            if !self.seq.advanced {
                // Figure 68.
                for (n, (at, most)) in [(x, w), (y, h)].into_iter().enumerate() {
                    let place = 8 * at as i32 + (vector[n] >> 2);
                    vector[n] -= 4 * (place - place.clamp(-8, 8 * most as i32));
                }
            }
            Moved { vectors: [vector; 2], ..Moved::default() }
        }).collect()
    }

    /// Where the macroblock's four luma blocks are.
    pub(super) fn places(&self, x: usize, y: usize) -> [usize; 4] {
        let wide = 2 * self.mbs.0;
        let at = 2 * y * wide + 2 * x;
        [at, at + 1, at + wide, at + wide + 1]
    }

    /// 8.1: a picture that does not refer to any other.
    fn still(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        let (head, mb, wide) = (self.head, y * self.mbs.0 + x, 2 * self.mbs.0);
        self.fields[mb] = head.fields.at(bits, mb);
        let told = self.tables.pattern_i.read(bits)?;
        // 8.1.2.1: the pattern is predicted from the neighbors.
        let mut pattern = told & 3;
        for (n, &at) in self.places(x, y).iter().enumerate() {
            let (left, up) = (x > 0 || n % 2 == 1, y > self.first || n > 1);
            let l = left && self.coded[at - 1];
            let t = up && self.coded[at - wide];
            let lt = left && up && self.coded[at - wide - 1];
            let guess = if lt == t { l } else { t };
            self.coded[at] = guess ^ (told >> (5 - n) & 1 != 0);
            pattern |= usize::from(self.coded[at]) << (5 - n);
        }
        let predict = head.predict.at(bits, mb);
        self.smooths[mb] = match &head.overlaps {
            Overlaps::None => false,
            Overlaps::All => true,
            Overlaps::Some(plane) => plane.at(bits, mb),
        };
        let quant = self.quant(bits, x, y)?;
        self.quants[mb] = quant as u8;
        self.places(x, y).iter().for_each(|&at| self.intra[at] = true);
        self.colour_intra[mb] = true;
        for n in 0..6 {
            let set = if n < 4 { &self.tables.coefficients[self.set(1)][0] } else { &self.tables.coefficients[self.set(0)][1] };
            self.intra(bits, (x, y), n, set, pattern >> (5 - n) & 1 != 0, predict)?;
        }
        Some(())
    }

    /// Which of the four groups of tables applies.
    fn set(&self, n: usize) -> usize {
        match self.head.sets[n] {
            0 if self.head.index <= 8 => 3,
            n => n,
        }
    }

    /// The macroblock's quantization (7.1.3.4).
    pub(super) fn quant(&self, bits: &mut Bits, x: usize, y: usize) -> Option<i32> {
        let head = self.head;
        let quant = match head.quants {
            Quants::Same => head.quant,
            Quants::Edges(edges) => {
                let at = [x == 0, y == 0, x + 1 == self.mbs.0, y + 1 == self.mbs.1];
                if at.iter().zip(edges).any(|(&at, on)| at && on) { head.other_quant } else { head.quant }
            }
            Quants::Either => if bits.flag() { head.other_quant } else { head.quant },
            Quants::Any => match bits.take(3) {
                7 => bits.take(5),
                n => head.quant + n,
            },
        };
        (1..32).contains(&quant).then_some(quant as i32)
    }

    /// How much one step is worth.
    fn step(&self, quant: i32) -> i32 {
        2 * quant + i32::from(self.head.half_step && quant == self.head.quant as i32)
    }

    /// Where a block is among the others in the same plane, and how many there are in a row.
    pub(super) fn block(&self, (x, y): (usize, usize), n: usize) -> (usize, usize, usize) {
        if n < 4 { (0, self.places(x, y)[n], 2 * self.mbs.0) } else { (n - 3, y * self.mbs.0 + x, self.mbs.0) }
    }

    /// The edges of the blocks above and to the left, if they are intra: above,
    /// diagonally above and to the left.
    pub(super) fn around(&self, (x, y): (usize, usize), n: usize) -> [Option<(Edge, i32)>; 3] {
        let (plane, at, wide) = self.block((x, y), n);
        let up = y > self.first || matches!(n, 2 | 3);
        let left = x > 0 || matches!(n, 1 | 3);
        let look = |there: bool, back: usize| {
            let at = there.then(|| at - back)?;
            let mb = if plane == 0 { at / wide / 2 * self.mbs.0 + at % wide / 2 } else { at };
            let intra = if plane == 0 { self.intra[at] } else { self.colour_intra[at] };
            intra.then(|| (self.edges[plane][at], i32::from(self.quants[mb])))
        };
        [look(up, wide), look(up && left, wide + 1), look(left, 1)]
    }

    /// 8.1.3: a block that does not refer to any other picture.
    fn intra(&mut self, bits: &mut Bits, mb: (usize, usize), n: usize, set: &Coefficients, coded: bool, predict: bool) -> Option<()> {
        let (seq, head) = (self.seq, self.head);
        let still = matches!(head.kind, Kind::I | Kind::BI);
        let (plane, at, wide) = self.block(mb, n);
        let quant = i32::from(self.quants[mb.1 * self.mbs.0 + mb.0]);
        let table = &self.tables.dc[2 * head.dc + usize::from(plane > 0)];
        let mut dc = table.read(bits)? as i32;
        if dc != 0 {
            dc = match (dc, quant) {
                (119, 1) => bits.take(10) as i32,
                (119, 2) => bits.take(9) as i32,
                (119, _) => bits.take(8) as i32,
                (_, 1) => 4 * dc + bits.take(2) as i32 - 3,
                (_, 2) => 2 * dc + bits.take(1) as i32 - 1,
                _ => dc,
            };
            if bits.flag() {
                dc = -dc;
            }
        }
        let steps = (dc_step(quant), self.step(quant));
        let usual = if !seq.advanced && still && head.overlaps == Overlaps::None { (1024 + (steps.0 >> 1)) / steps.0 } else { 0 };
        let around = self.around(mb, n).map(|e| e.map(|(edge, other)| if other == quant { (edge, None) } else { (edge, Some(other)) }));
        let scaled = |e: &Option<(Edge, Option<i32>)>| e.as_ref().map(|(edge, other)| match other {
            None => edge.dc,
            Some(other) => rescale(edge.dc, dc_step(*other), steps.0),
        });
        let [above, corner, left] = [&around[0], &around[1], &around[2]].map(scaled);
        // True when it is predicted from the block above.
        let up = if !seq.advanced && still {
            let [a, b, c] = [above, corner, left].map(|v| v.unwrap_or(usual));
            (b - a).abs() > (b - c).abs()
        } else {
            match (above, left) {
                (Some(a), Some(c)) => {
                    let b = corner.unwrap_or(0);
                    (b - a).abs() > (b - c).abs()
                }
                (above, _) => above.is_some(),
            }
        };
        dc += if up { above } else { left }.unwrap_or(usual);
        let mut values: Block = [[0; 8]; 8];
        if coded {
            let alone = above.is_none() && left.is_none();
            let scan = if head.mode != Mode::Frame && !still || head.mode == Mode::Frame && (!predict || alone) {
                &SCAN_8X8[usize::from(head.mode != Mode::Progressive)]
            } else if !predict {
                &SCAN_INTRA[0]
            } else {
                &SCAN_INTRA[if up { 1 } else { 2 }]
            };
            let mut place = 1;
            loop {
                let c = set.read(bits, &mut self.sizes)?;
                place += usize::from(c.run);
                let to = usize::from(*scan.get(place)?);
                values[to % 8][to / 8] = c.level.into();
                place += 1;
                if c.last {
                    break;
                }
            }
        }
        if predict && let Some((edge, other)) = &around[if up { 0 } else { 2 }] {
            for k in 1..8 {
                let near = i32::from(if up { edge.top[k] } else { edge.left[k] });
                let near = other.map_or(near, |other| rescale(near, self.step(other) - 1, steps.1 - 1));
                *(if up { &mut values[k][0] } else { &mut values[0][k] }) += near;
            }
        }
        let edge = Edge { dc, top: std::array::from_fn(|k| values[k][0] as i16), left: std::array::from_fn(|k| values[0][k] as i16) };
        self.edges[plane][at] = edge;
        let residue = if coded || predict {
            let more = if head.uniform { 0 } else { quant };
            values.iter_mut().flatten().for_each(|v| *v = *v * steps.1 + more * v.signum());
            values[0][0] = dc * steps.0;
            whole(values)
        } else {
            [[flat(dc * steps.0); 8]; 8]
        };
        let stride = self.planes[plane].stride;
        if let Some(buffer) = &mut self.wide {
            let to = at / wide * 8 * stride + at % wide * 8;
            for (y, line) in residue.iter().enumerate() {
                buffer[plane].data[to + y * stride..][..8].iter_mut().zip(line).for_each(|(o, &r)| *o = r as i16);
            }
            return Some(());
        }
        // Where it is predicted from the middle it is already included.
        let base = if usual != 0 { 0 } else { 128 };
        let (to, stride) = self.spot(plane, at);
        for (y, line) in residue.iter().enumerate() {
            let out = &mut self.planes[plane].data[to + y * stride..][..8];
            out.iter_mut().zip(line).for_each(|(o, &r)| *o = (r + base).clamp(0, 255) as u8);
        }
        Some(())
    }

    /// Where a block begins in the plane, and the distance between its rows.
    fn spot(&self, plane: usize, at: usize) -> (usize, usize) {
        let (stride, wide) = (self.planes[plane].stride, if plane == 0 { 2 * self.mbs.0 } else { self.mbs.0 });
        let (x, y) = (at % wide, at / wide);
        if plane == 0 && self.fields[y / 2 * self.mbs.0 + x / 2] {
            return ((y / 2 * 16 + y % 2) * stride + x * 8, 2 * stride);
        }
        (y * 8 * stride + x * 8, stride)
    }

    /// The difference from another picture (8.3.6.2). `split` is how the block is split
    /// and which parts have something.
    fn inter(&mut self, bits: &mut Bits, mb: (usize, usize), n: usize, quant: i32, (kind, parts): (u32, u8)) -> Option<()> {
        let (plane, at, _) = self.block(mb, n);
        self.shapes[plane][at] = Shape { kind: kind as u8, coded: quarters(kind, parts) };
        let set = &self.tables.coefficients[self.set(0)][1];
        let woven = usize::from(self.head.mode != Mode::Progressive);
        let kind_of = usize::from(self.seq.advanced) + woven;
        let (scan, across, corners): (&[u8], usize, &[(usize, usize)]) = match kind {
            0 => (&SCAN_8X8[woven], 8, &[(0, 0)]),
            1 => (&SCAN_8X4[kind_of], 8, &[(0, 0), (0, 4)]),
            2 => (&SCAN_4X8[kind_of], 4, &[(0, 0), (4, 0)]),
            _ => (&SCAN_4X4[woven], 4, &[(0, 0), (4, 0), (0, 4), (4, 4)]),
        };
        let (step, more) = (self.step(quant), if self.head.uniform { 0 } else { quant });
        let mut values: Block = [[0; 8]; 8];
        for (_, corner) in corners.iter().enumerate().filter(|(n, _)| parts >> n & 1 != 0) {
            let mut place = 0;
            loop {
                let c = set.read(bits, &mut self.sizes)?;
                place += usize::from(c.run);
                let to = usize::from(*scan.get(place)?);
                let level = i32::from(c.level);
                values[corner.0 + to % across][corner.1 + to / across] = level * step + more * level.signum();
                place += 1;
                if c.last {
                    break;
                }
            }
        }
        let residue = if kind == 0 { whole(values) } else { split(values, kind) };
        let (to, stride) = self.spot(plane, at);
        add(&mut self.planes[plane].data[to..], stride, &residue);
        Some(())
    }

    /// All blocks with residuals in a macroblock with motion.
    pub(super) fn differences(&mut self, bits: &mut Bits, mb: (usize, usize), quant: i32, coded: usize, intra: usize, predict: bool, told: Option<usize>) -> Option<()> {
        let (tables, rate) = (self.tables, rate(self.head.quant));
        let mut first = true;
        for n in 0..6 {
            let on = coded >> (5 - n) & 1 != 0;
            if intra >> (5 - n) & 1 != 0 {
                let set = &tables.coefficients[self.set(0)][usize::from(n > 3)];
                self.intra(bits, mb, n, set, on, predict)?;
            } else if on {
                let split = match (self.head.transform, told) {
                    (Some(kind), _) => (kind, tables.parts(bits, kind, rate)?),
                    (None, Some(code)) => {
                        let split = if first || code >= 8 { super::vlc::SPLITS[code % 8] } else { super::vlc::SPLITS[tables.block_split[rate].read(bits)?] };
                        // The first encoders, before the standard, always give the parts separately after
                        // the first.
                        let known = split.0 == 0 || split.0 != 3 && (first || code < 8 && !self.seq.early);
                        if known { split } else { (split.0, tables.parts(bits, split.0, rate)?) }
                    }
                    (None, None) => (0, 1),
                };
                first = false;
                self.inter(bits, mb, n, quant, split)?;
            }
        }
        Some(())
    }

    /// A motion difference: the value, whether the block is intra, and whether more follows.
    fn difference(&self, bits: &mut Bits) -> Option<(Vector, bool, bool)> {
        const SIZE: [u32; 6] = [0, 2, 3, 4, 5, 8];
        const FROM: [i32; 6] = [0, 1, 3, 7, 15, 31];
        let half = u32::from(self.head.vectors.half());
        let index = self.tables.vectors[self.head.vector_table].read(bits)? + 1;
        let (more, index) = (index >= 37, index % 37);
        let vector = match index {
            0 => [0, 0],
            35 => {
                let (x, y) = RANGE_BITS[self.head.range];
                [bits.take(x - half) as i32, bits.take(y - half) as i32]
            }
            36 => return Some(([0, 0], true, more)),
            _ => [index % 6, index / 6].map(|n| {
                let value = bits.take(SIZE[n] - if n == 5 { half } else { 0 }) as i32;
                let size = (value >> 1) + FROM[n];
                if value & 1 != 0 { -size } else { size }
            }),
        };
        Some((vector.map(|v| v << half), false, more))
    }

    /// Predicted motion from the neighbors (8.3.5.3). `n` is the block, or none for
    /// the whole macroblock.
    pub(super) fn guess(&self, bits: &mut Bits, (x, y): (usize, usize), n: Option<usize>, way: usize) -> Vector {
        let vectors = &self.vectors[way];
        let (w, h) = self.mbs;
        let wide = 2 * w;
        let at = self.places(x, y)[n.unwrap_or(0)];
        let (last, inner) = (x + 1 == w, n.unwrap_or(0));
        let above = y > self.first || inner > 1;
        let left = x > 0 || inner % 2 == 1;
        // The horizontal distance to the third neighbor, in the row above.
        let third = match n {
            None if last => if x > 0 { Some(-1) } else { None },
            None => Some(2),
            // The encoders before the standard read past the edge, to the end of
            // the row above.
            Some(0) => Some(if x == 0 && !self.seq.early { 1 } else { -1 }),
            Some(1) => Some(if last { -1 } else { 1 }),
            Some(2) => Some(1),
            _ => Some(-1),
        };
        let a = above.then(|| vectors[at - wide]);
        let b = third.filter(|_| above).map(|d| vectors[(at - wide).wrapping_add_signed(d)]);
        let c = left.then(|| vectors[at - 1]);
        let [va, vb, vc] = [a, b, c].map(Option::unwrap_or_default);
        let mut guess = match (a, c) {
            (Some(a), None) if b.is_none() || w == 1 => a,
            (Some(_), _) => std::array::from_fn(|k| median3(va[k], vb[k], vc[k])),
            (None, Some(c)) => c,
            _ => [0, 0],
        };
        // 8.3.5.3.4: not entirely outside the picture.
        let small = self.head.kind == Kind::B && !self.seq.advanced;
        for (k, (mb, count)) in [(x, w), (y, h)].into_iter().enumerate() {
            let (place, least, most) = if small {
                (32 * mb, -28, 32 * count - 4)
            } else {
                match n {
                    None => (64 * mb, -60, 64 * count - 4),
                    Some(n) => (64 * mb + 32 * if k == 0 { n % 2 } else { n / 2 }, -28, 64 * count - 4),
                }
            };
            guess[k] = (place as i32 + guess[k]).clamp(least, most as i32) - place as i32;
        }
        // 8.3.5.3.5: when a neighbor differs a lot, the stream says which one applies.
        if self.head.kind == Kind::P && let (Some(a), Some(c)) = (a, c) {
            let apart = |v: Vector| (guess[0] - v[0]).abs() + (guess[1] - v[1]).abs();
            if apart(a) > 32 || apart(c) > 32 {
                return if bits.flag() { a } else { c };
            }
        }
        guess
    }

    pub(super) fn add(&self, guess: Vector, difference: Vector) -> Vector {
        let (x, y) = RANGE_BITS[self.head.range];
        [wrap(guess[0] + difference[0], 1 << (x - 1)), wrap(guess[1] + difference[1], 1 << (y - 1))]
    }

    /// 8.3.5: a macroblock in a P picture.
    fn moving(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        let (head, mb) = (self.head, y * self.mbs.0 + x);
        let four = head.four.at(bits, mb);
        let skipped = head.skip.at(bits, mb);
        self.single[mb] = !four;
        self.smooths[mb] = true;
        let places = self.places(x, y);
        if !four {
            let (difference, intra, more) = if skipped { ([0, 0], false, false) } else { self.difference(bits)? };
            if intra {
                places.iter().for_each(|&at| self.intra[at] = true);
                self.colour_intra[mb] = true;
                let mut coded = 0;
                let predict;
                if more {
                    predict = bits.flag();
                    coded = self.tables.pattern_p[head.pattern_table].read(bits)?;
                    self.quants[mb] = self.quant(bits, x, y)? as u8;
                } else {
                    self.quants[mb] = self.quant(bits, x, y)? as u8;
                    predict = bits.flag();
                }
                return self.differences(bits, (x, y), 0, coded, 63, predict, None);
            }
            let vector = self.add(self.guess(bits, (x, y), None, 0), difference);
            places.iter().for_each(|&at| self.vectors[0][at] = vector);
            self.predict(x, y, 0, vector, false);
            if !more {
                return Some(());
            }
            let coded = self.tables.pattern_p[head.pattern_table].read(bits)?;
            return self.changed(bits, (x, y), coded);
        }
        let told = if skipped { 0 } else { self.tables.pattern_p[head.pattern_table].read(bits)? };
        let (mut coded, mut intra) = (told & 3, 0);
        for (n, &at) in places.iter().enumerate() {
            let bit = 32 >> n;
            let (difference, still, more) = if told & bit != 0 { self.difference(bits)? } else { ([0, 0], false, false) };
            if more {
                coded |= bit;
            }
            if still {
                intra |= bit;
                self.intra[at] = true;
                self.vectors[0][at] = [0, 0];
            } else {
                self.vectors[0][at] = self.add(self.guess(bits, (x, y), Some(n), 0), difference);
            }
        }
        if intra.count_ones() >= 3 {
            intra |= 3;
            self.colour_intra[mb] = true;
        }
        self.predict_four(x, y);
        if intra == 0 && coded == 0 {
            return Some(());
        }
        let quant = self.quant(bits, x, y)?;
        self.quants[mb] = quant as u8;
        let near = (0..6).filter(|n| intra >> (5 - n) & 1 != 0).any(|n| {
            let [above, _, left] = self.around((x, y), n);
            above.is_some() || left.is_some()
        });
        let predict = near && bits.flag();
        let split = if head.transform.is_none() && coded & !intra != 0 { Some(self.tables.macroblock_split[rate(head.quant)].read(bits)?) } else { None };
        self.differences(bits, (x, y), quant, coded, intra, predict, split)
    }

    /// The residuals in a macroblock entirely without intra, following the pattern.
    pub(super) fn changed(&mut self, bits: &mut Bits, (x, y): (usize, usize), coded: usize) -> Option<()> {
        let quant = self.quant(bits, x, y)?;
        self.quants[y * self.mbs.0 + x] = quant as u8;
        let split = if self.head.transform.is_none() && coded != 0 { Some(self.tables.macroblock_split[rate(self.head.quant)].read(bits)?) } else { None };
        self.differences(bits, (x, y), quant, coded, 0, false, split)
    }

    /// 8.4.5: a macroblock in a B picture.
    fn between(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        let (head, mb) = (self.head, y * self.mbs.0 + x);
        let direct = head.direct.at(bits, mb);
        let skipped = head.skip.at(bits, mb);
        let places = self.places(x, y);
        let scaled = self.scaled(x, y);
        if direct {
            self.set_both(&places, scaled);
            self.predict(x, y, 0, scaled[0], false);
            self.predict(x, y, 1, scaled[1], true);
            if skipped {
                return Some(());
            }
            let coded = self.tables.pattern_p[head.pattern_table].read(bits)?;
            return self.changed(bits, (x, y), coded);
        }
        let (difference, intra, mut more) = if skipped { ([0, 0], false, false) } else { self.difference(bits)? };
        if intra {
            places.iter().for_each(|&at| self.intra[at] = true);
            self.colour_intra[mb] = true;
            let mut coded = 0;
            let predict;
            if more {
                predict = bits.flag();
                coded = self.tables.pattern_p[head.pattern_table].read(bits)?;
                self.quants[mb] = self.quant(bits, x, y)? as u8;
            } else {
                self.quants[mb] = self.quant(bits, x, y)? as u8;
                predict = bits.flag();
            }
            return self.differences(bits, (x, y), 0, coded, 63, predict, None);
        }
        let way = self.way(bits);
        let mut second = [0, 0];
        if way == Way::Both && more {
            (second, _, more) = self.difference(bits)?;
        }
        let mut now = scaled;
        match way {
            Way::Forward => now[0] = self.add(self.guess(bits, (x, y), None, 0), difference),
            Way::Backward => now[1] = self.add(self.guess(bits, (x, y), None, 1), difference),
            _ => {
                now[1] = self.add(self.guess(bits, (x, y), None, 1), difference);
                now[0] = self.add(self.guess(bits, (x, y), None, 0), second);
            }
        }
        self.set_both(&places, now);
        if way != Way::Backward {
            self.predict(x, y, 0, now[0], false);
        }
        if way != Way::Forward {
            self.predict(x, y, 1, now[1], way == Way::Both);
        }
        if !more {
            return Some(());
        }
        let coded = self.tables.pattern_p[head.pattern_table].read(bits)?;
        self.changed(bits, (x, y), coded)
    }

    /// Table 57: the picture that is closest has the short codeword.
    pub(super) fn way(&self, bits: &mut Bits) -> Way {
        let late = 2 * self.head.fraction.0 >= self.head.fraction.1;
        match bits.flag() {
            false => if late { Way::Backward } else { Way::Forward },
            true if bits.flag() => Way::Both,
            true => if late { Way::Forward } else { Way::Backward },
        }
    }

    pub(super) fn set_both(&mut self, places: &[usize; 4], both: [Vector; 2]) {
        for (vectors, v) in self.vectors.iter_mut().zip(both) {
            places.iter().for_each(|&at| vectors[at] = v);
        }
    }

    /// The motion forward and backward from the one the following picture had (figure 69).
    pub(super) fn scaled(&self, x: usize, y: usize) -> [Vector; 2] {
        let moved = self.colocated.get(y * self.mbs.0 + x).copied().unwrap_or_default().vectors[0];
        [self.scale, self.scale - 256].map(|scale| {
            let mut v = moved.map(|v| if self.head.vectors.half() { 2 * ((v * scale + 255) >> 9) } else { (v * scale + 128) >> 8 });
            for (k, (mb, count)) in [(x, self.mbs.0), (y, self.mbs.1)].into_iter().enumerate() {
                let place = 64 * mb as i32;
                v[k] = (place + v[k]).clamp(-60, 64 * count as i32 - 4) - place;
            }
            v
        })
    }

    /// 8.3.6.5: the motion may only reach a little outside the picture, in Simple and Main.
    fn held(&self, v: Vector, at: [usize; 2], size: i32, shift: u32) -> Vector {
        if self.seq.advanced {
            return v;
        }
        let most = [self.mbs.0, self.mbs.1].map(|m| (m << shift) as i32);
        std::array::from_fn(|k| {
            let place = at[k] as i32 + (v[k] >> 2);
            v[k] + 4 * (place.clamp(-size, most[k]) - place)
        })
    }

    /// Fetches a whole macroblock. `mean` averages with what is already there.
    fn predict(&mut self, x: usize, y: usize, way: usize, vector: Vector, mean: bool) {
        let between = self.head.kind == Kind::B;
        let light = self.held(vector, [16 * x, 16 * y], 16, 4);
        let mut colour = chroma(if between { light } else { vector }, self.seq.fast_chroma);
        if !between {
            colour = self.held(colour, [8 * x, 8 * y], 8, 3);
            self.colour_vectors[y * self.mbs.0 + x] = colour;
        }
        let Some(from) = self.references[way] else { return };
        let (simple, rounding) = (self.head.vectors == Vectors::HalfBilinear, self.head.rounding);
        let mut spare = [0; 256];
        for (n, plane) in self.planes.iter_mut().enumerate() {
            let source = from.plane(n);
            let size = if n == 0 { 16 } else { 8 };
            let at = [(size * x) as i32, (size * y) as i32];
            let to = &mut plane.data[y * size * plane.stride + x * size..];
            let (out, step) = if mean { (&mut spare[..], size) } else { (&mut to[..], plane.stride) };
            match (n, simple) {
                (0, true) => source.bilinear::<16>(at, light, 16, rounding, out, step),
                (0, false) => source.bicubic::<16>(at, light, 16, rounding, out, step),
                _ => source.bilinear::<8>(at, colour, 8, rounding, out, step),
            }
            if mean {
                for (line, more) in to.chunks_mut(plane.stride).zip(spare.chunks_exact(size)).take(size) {
                    line.iter_mut().zip(more).for_each(|(a, &b)| *a = (u16::from(*a) + u16::from(b)).div_ceil(2) as u8);
                }
            }
        }
    }

    /// Fetches four blocks, and the chroma from them together.
    fn predict_four(&mut self, x: usize, y: usize) {
        let Some(from) = self.references[0] else { return };
        let (rounding, mut found, mut count) = (self.head.rounding, [[0; 2]; 4], 0);
        for (n, at) in self.places(x, y).into_iter().enumerate() {
            if self.intra[at] {
                continue;
            }
            let v = self.vectors[0][at];
            (found[count], count) = (v, count + 1);
            let place = [16 * x + 8 * (n % 2), 16 * y + 8 * (n / 2)];
            let v = self.held(v, place, 16, 4);
            let plane = &mut self.planes[0];
            from.plane(0).bicubic::<8>(place.map(|p| p as i32), v, 8, rounding, &mut plane.data[place[1] * plane.stride + place[0]..], plane.stride);
        }
        let Some(vector) = together(&found[..count]) else { return };
        let vector = self.held(chroma(vector, self.seq.fast_chroma), [8 * x, 8 * y], 8, 3);
        self.colour_vectors[y * self.mbs.0 + x] = vector;
        for n in 1..3 {
            let plane = &mut self.planes[n];
            let to = &mut plane.data[y * 8 * plane.stride + x * 8..];
            from.plane(n).bilinear::<8>([8 * x as i32, 8 * y as i32], vector, 8, rounding, to, plane.stride);
        }
    }

    /// 8.5: smooths between intra blocks before they become pixels.
    fn overlap(&mut self) {
        let Some(mut wide) = self.wide.take() else { return };
        let across = self.mbs.0;
        for (n, wide) in wide.iter_mut().enumerate() {
            let (intra, per) = if n == 0 { (&self.intra, 2) } else { (&self.colour_intra, 1) };
            let columns = across * per;
            let mb = |at: usize| at / columns / per * across + at % columns / per;
            let on = |a: usize, b: usize| intra[a] && intra[b] && self.smooths[mb(a)] && self.smooths[mb(b)] && self.done[mb(a)] && self.done[mb(b)];
            let place = |at: usize| at / columns * 8 * wide.stride + at % columns * 8;
            let places: Vec<_> = (0..intra.len()).map(place).collect();
            for at in (0..intra.len()).filter(|at| at % columns > 0 && on(at - 1, *at)) {
                wide.left(places[at]);
            }
            // With lines from two points in time, only horizontally (10.9.2).
            let down = self.head.mode != Mode::Frame;
            for at in (columns..intra.len()).filter(|&at| down && on(at - columns, at)) {
                if !(self.starts[at / columns / per] && (at / columns).is_multiple_of(per)) {
                    let stride = wide.stride;
                    wide.top(places[at], stride);
                }
            }
            for (at, &from) in places.iter().enumerate().filter(|(at, _)| intra[*at] && self.done[mb(*at)]) {
                let (to, step) = self.spot(n, at);
                for y in 0..8 {
                    let from = from + y * wide.stride;
                    self.planes[n].data[to + y * step..][..8].iter_mut().zip(&wide.data[from..from + 8]).for_each(|(o, &r)| *o = (r + 128).clamp(0, 255) as u8);
                }
            }
        }
    }

    fn smooth_all(&mut self) {
        for (n, plane) in self.planes.iter_mut().enumerate() {
            let per = if n == 0 { 2 } else { 1 };
            filter::grid(plane, self.head.quant as i32, |y| y.is_multiple_of(per) && self.starts[y / per]);
        }
    }

    /// 8.6.2: in P pictures only places where something differs are filtered.
    fn smooth_moving(&mut self) {
        let quant = self.head.quant as i32;
        let across = self.mbs.0;
        // 8.6.4.1: the quirks in Main.
        let main = !self.seq.advanced;
        let always = main && self.intra[0];
        // In B pictures all edges between blocks are filtered (10.10.3).
        let every = self.head.kind == Kind::B;
        for n in 0..3 {
            let per = if n == 0 { 2 } else { 1 };
            let columns = across * per;
            let (intra, vectors, crossed) = if n == 0 {
                (&self.intra, &self.vectors[0], &self.crossed[0])
            } else {
                (&self.colour_intra, &self.colour_vectors, &self.colour_crossed)
            };
            let shapes = &self.shapes[n];
            let plane = &mut self.planes[n];
            let stride = plane.stride;
            let place = |at: usize| at / columns * 8 * stride + at % columns * 8;
            let mb = |at: usize| at / columns / per * across + at % columns / per;
            // Which of two halves are filtered between `other` and `at`.
            let edge = |at: usize, other: usize, coded: Shape, own: [u8; 2], near: [u8; 2]| -> [bool; 2] {
                let all = every || intra[at] || intra[other] || vectors[at] != vectors[other] || crossed[at] != crossed[other] || always && self.single[mb(at)]
                    || main && (shapes[at].kind == 3 || coded.kind == 3);
                std::array::from_fn(|k| all || shapes[at].coded & own[k] != 0 || coded.coded & near[k] != 0)
            };
            for at in columns..shapes.len() {
                if (at / columns).is_multiple_of(per) && self.starts[at / columns / per] {
                    continue;
                }
                let on = edge(at, at - columns, shapes[at - columns], [1, 2], [4, 8]);
                (0..2).filter(|&k| on[k]).for_each(|k| smooth(&mut plane.data, place(at) + 4 * k, stride, 1, quant));
            }
            for (at, shape) in shapes.iter().enumerate().filter(|(_, s)| matches!(s.kind, 1 | 3)) {
                (0..2).filter(|k| shape.coded & (5 << k) != 0).for_each(|k| smooth(&mut plane.data, place(at) + 4 * stride + 4 * k, stride, 1, quant));
            }
            for at in (0..shapes.len()).filter(|at| at % columns > 0) {
                // The lower right block looks at the upper right one instead of the one to the left.
                let odd = main && n == 0 && at % 2 == 1 && at / columns % 2 == 1;
                let near = if odd { at - columns } else { at - 1 };
                let on = edge(at, at - 1, shapes[near], [1, 4], [2, 8]);
                (0..2).filter(|&k| on[k]).for_each(|k| smooth(&mut plane.data, place(at) + 4 * k * stride, 1, stride, quant));
            }
            for (at, shape) in shapes.iter().enumerate().filter(|(_, s)| s.kind >= 2) {
                (0..2).filter(|k| shape.coded & (3 << (2 * k)) != 0).for_each(|k| smooth(&mut plane.data, place(at) + 4 * k * stride + 4, 1, stride, quant));
            }
        }
    }
}

/// How many bits a full motion has, horizontally and vertically (table 75).
pub(super) const RANGE_BITS: [(u32, u32); 4] = [(9, 8), (10, 9), (12, 10), (13, 11)];

/// How much one step of the DC is worth (8.1.3.3).
fn dc_step(quant: i32) -> i32 {
    match quant {
        1 | 2 => 2 * quant,
        3 | 4 => 8,
        _ => quant / 2 + 6,
    }
}

/// 8.1.3.9: a value from a block with a different quantization.
fn rescale(value: i32, from: i32, to: i32) -> i32 {
    // Table 74 is 2^18 divided by the number, rounded.
    let part = ((1 << 18) + to / 2) / to;
    (value * from * part + 0x20000) >> 18
}

fn add(out: &mut [u8], stride: usize, residue: &Residue) {
    for (line, r) in out.chunks_mut(stride).zip(residue) {
        line[..8].iter_mut().zip(r).for_each(|(o, &r)| *o = (i32::from(*o) + r).clamp(0, 255) as u8);
    }
}
