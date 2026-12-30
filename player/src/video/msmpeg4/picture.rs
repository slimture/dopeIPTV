//! A picture: the macroblocks, their motion and coefficients.
use super::eight::{self, Split};
use super::{Header, TABLES, Version, tables};
use crate::video::Plane;
use crate::video::mpeg2::bits::Bits;
use crate::video::mpeg2::idct;
use crate::video::mpeg4::motion::{Vector, View, chroma};
use crate::video::vc1::motion::median3;
use crate::video::vc1::tables::{SCAN_4X8, SCAN_8X4, SCAN_8X8, SCAN_INTRA};
use crate::video::vc1::vlc::{Coefficient, Coefficients, Sizes, TABLES as SHARED};

/// What the neighbors need to know about an intra block.
#[derive(Clone, Copy)]
struct Edges {
    dc: i32,
    row: [i16; 7],
    column: [i16; 7],
}

/// A block that is not intra, or that is outside.
const NONE: Edges = Edges { dc: 1024, row: [0; 7], column: [0; 7] };

/// The DC in version 1 where there is nothing to predict from.
const GREY: i32 = 128;

pub struct Work<'a> {
    version: Version,
    head: &'a Header,
    mbs: (usize, usize),
    pub planes: &'a mut [Plane; 3],
    from: Option<&'a [Plane; 3]>,
    /// The blocks in luma and in the two chroma planes, row by row.
    edges: [Vec<Edges>; 3],
    /// The luma blocks that had something, in a picture without motion.
    coded: Vec<bool>,
    moved: Vec<Vector>,
    /// The row where the slice starts.
    first: usize,
    /// How long the largest values are in this picture.
    sizes: Sizes,
    /// The DC in the previous block of the same kind, which version 1 predicts from.
    before: [i32; 3],
    /// The coefficient set for luma and chroma.
    sets: [usize; 2],
}

impl<'a> Work<'a> {
    pub fn new(version: Version, head: &'a Header, mbs: (usize, usize), planes: &'a mut [Plane; 3], from: Option<&'a [Plane; 3]>) -> Self {
        let count = mbs.0 * mbs.1;
        Self {
            version, head, mbs, planes, from,
            edges: [vec![NONE; 4 * count], vec![NONE; count], vec![NONE; count]],
            coded: vec![false; if from.is_none() { 4 * count } else { 0 }],
            moved: vec![[0; 2]; count],
            first: 0,
            sizes: Sizes::old(head.quant < 8),
            before: [GREY; 3],
            sets: head.sets,
        }
    }

    /// Gives false when something is missing.
    pub fn decode(&mut self, bits: &mut Bits) -> bool {
        (0..self.mbs.1).all(|y| {
            if y.is_multiple_of(self.head.slice) {
                self.first = y;
            }
            self.before = [GREY; 3];
            (0..self.mbs.0).all(|x| self.macroblock(bits, x, y).is_some() && !bits.overrun())
        })
    }

    fn macroblock(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        if self.from.is_none() {
            let told = self.still(bits, x, y)?;
            return self.intra(bits, x, y, told);
        }
        let head = self.head;
        let skipped = match &head.moving {
            Some(moving) => moving.skipped[y * self.mbs.0 + x],
            None => head.skips && bits.flag(),
        };
        if skipped {
            self.fetch(x, y, [0, 0], false);
            return Some(());
        }
        let (inter, pattern) = match &head.moving {
            Some(moving) => super::pattern(tables::EIGHT[moving.table][eight::MACROBLOCKS[moving.table].read(bits)?].1),
            None => self.version.sort(bits)?,
        };
        if !inter {
            return self.intra(bits, x, y, pattern);
        }
        let pattern = if self.version.early() { self.version.light(bits, true, pattern)? } else { pattern };
        let guess = self.guess(bits, x, y);
        self.choose(bits, pattern);
        let split = match &head.moving {
            Some(moving) if moving.split != Split::Each => moving.split,
            Some(_) if pattern != 0 && !bits.flag() => Split::read(bits),
            Some(_) => Split::Each,
            None => Split::Whole,
        };
        let (v, right) = self.vector(bits, guess)?;
        self.moved[y * self.mbs.0 + x] = v;
        self.fetch(x, y, v, right);
        if self.version == Version::Eight {
            return (0..6).filter(|b| pattern >> (5 - b) & 1 != 0).try_for_each(|block| self.eight(bits, x, y, block, split));
        }
        for block in (0..6).filter(|b| pattern >> (5 - b) & 1 != 0) {
            let values = self.inter(bits, self.version.scan_moved())?;
            self.add(x, y, block, false, &idct(&values));
        }
        Some(())
    }

    /// Which blocks have something, in a picture without motion.
    fn still(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<usize> {
        if self.version.early() {
            return if self.version == Version::One { &TABLES.first[0] } else { &TABLES.still }.read(bits);
        }
        let told = SHARED.pattern_i.read(bits)?;
        let wide = 2 * self.mbs.0;
        let mut pattern = told & 3;
        // The pattern is predicted from the neighbors, as in VC-1.
        for n in 0..4 {
            let (bx, by) = (2 * x + n % 2, 2 * y + n / 2);
            let at = by * wide + bx;
            let (left, up) = (bx > 0, by > 0);
            let l = left && self.coded[at - 1];
            let t = up && self.coded[at - wide];
            let lt = left && up && self.coded[at - wide - 1];
            let guess = if lt == t { l } else { t };
            self.coded[at] = guess ^ (told >> (5 - n) & 1 != 0);
            pattern |= usize::from(self.coded[at]) << (5 - n);
        }
        Some(pattern)
    }

    /// Those that change set for each macroblock say it here.
    fn choose(&mut self, bits: &mut Bits, pattern: usize) {
        if self.head.each && pattern != 0 {
            self.sets = [super::three(bits); 2];
        }
    }

    fn quarters(&self) -> bool {
        self.head.moving.as_ref().is_some_and(|m| m.quarters)
    }

    fn guess(&self, bits: &mut Bits, x: usize, y: usize) -> Vector {
        let at = y * self.mbs.0 + x;
        let left = if x > 0 { self.moved[at - 1] } else { [0; 2] };
        if y == self.first {
            return left;
        }
        let above = self.moved[at - self.mbs.0];
        let quarters = self.quarters();
        let apart = (left[0] - above[0]).abs().max((left[1] - above[1]).abs());
        if self.head.choice && !quarters && x > 0 && apart >= 8 {
            return if bits.flag() { above } else { left };
        }
        let right = if x + 1 < self.mbs.0 { self.moved[at + 1 - self.mbs.0] } else { [0; 2] };
        std::array::from_fn(|n| median3(left[n], above[n], right[n]))
    }

    /// The motion in half pixels, and whether it goes another quarter to the right.
    fn vector(&self, bits: &mut Bits, guess: Vector) -> Option<(Vector, bool)> {
        let more = self.version.motion(bits, self.head.vectors)?;
        // If it goes outside the range it comes in from the other side.
        let v: Vector = std::array::from_fn(|n| match guess[n] + more[n] {
            v @ ..=-64 => v + 64,
            v @ 64.. => v - 64,
            v => v,
        });
        let quarters = self.quarters();
        Some((v, quarters && (v[0] | v[1]) & 1 != 0 && bits.flag()))
    }

    fn fetch(&mut self, x: usize, y: usize, v: Vector, right: bool) {
        let Some(from) = self.from else { return };
        let quarters = self.quarters();
        for (n, plane) in self.planes.iter_mut().enumerate() {
            let size = if n == 0 { 16 } else { 8 };
            let (at, step) = ([(x * size) as i32, (y * size) as i32], plane.stride);
            let out = &mut plane.data[y * size * step + x * size..];
            let view = View::new(&from[n], None);
            let v = if n == 0 { v } else { chroma(v) };
            // With quarters the motion never goes further out than one block from the picture.
            let (v, inside) = if quarters { eight::near(at, v, size as i32, self.head.size.map(|s| (s * size / 16) as i32)) } else { (v, true) };
            if n > 0 {
                view.half::<8>(at, v, 8, self.head.rounding, out, step);
            } else if quarters {
                eight::quarter(&view, at, v, right && inside, out, step);
            } else {
                view.half::<16>(at, v, 16, self.head.rounding, out, step);
            }
        }
    }

    fn intra(&mut self, bits: &mut Bits, x: usize, y: usize, pattern: usize) -> Option<()> {
        let predict = self.version != Version::One && bits.flag();
        let pattern = if self.version.early() { self.version.light(bits, self.version == Version::One && self.from.is_some(), pattern)? } else { pattern };
        let way = if self.head.own_way { Some(TABLES.ways.read(bits)?) } else { None };
        self.choose(bits, pattern);
        for block in 0..6 {
            let from = way.and_then(|way| self.pixels(x, y, block, way));
            let values = self.still_block(bits, x, y, block, pattern >> (5 - block) & 1 != 0, predict, from)?;
            let samples = if self.version == Version::Eight { eight::whole(&values) } else { idct(&values) };
            self.add(x, y, block, true, &samples);
        }
        Some(())
    }

    /// In small pictures in WMV7 and WMV8 an intra macroblock among those that move can say in
    /// which direction it is predicted, and the DC is then the average of the pixels beside it.
    /// Only for the blocks that have their neighbors in other macroblocks.
    fn pixels(&self, x: usize, y: usize, block: usize, way: usize) -> Option<(bool, i32)> {
        let up = match block {
            1 => return Some((false, self.edges[0][(2 * y) * 2 * self.mbs.0 + 2 * x].dc * 8)),
            2 => return Some((true, self.edges[0][(2 * y) * 2 * self.mbs.0 + 2 * x].dc * 8)),
            3 => return None,
            0 => way == 1 || way == 3,
            _ => way >= 2,
        };
        let size = if block == 0 { 16 } else { 8 };
        if if up { y == 0 } else { x == 0 } {
            return Some((up, 1024 * 8));
        }
        let plane = &self.planes[block.saturating_sub(3)];
        let at = if up { (y * size - 8) * plane.stride + x * size } else { y * size * plane.stride + x * size - 8 };
        let sum: i32 = plane.data[at..].chunks(plane.stride).take(8).flat_map(|l| &l[..8]).map(|&v| i32::from(v)).sum();
        Some((up, sum))
    }

    #[allow(clippy::too_many_arguments)]
    fn still_block(&mut self, bits: &mut Bits, x: usize, y: usize, block: usize, coded: bool, predict: bool, told: Option<(bool, i32)>) -> Option<[i32; 64]> {
        let light = block < 4;
        let plane = block.saturating_sub(3);
        let (bx, by, wide) = if light { (2 * x + block % 2, 2 * y + block / 2, 2 * self.mbs.0) } else { (x, y, self.mbs.0) };
        let at = by * wide + bx;
        // In Windows Media the slices are not separated.
        let anew = !self.version.windows() && y == self.first && !matches!(block, 2 | 3);
        let (is_left, is_up) = (bx > 0, by > 0 && !anew);
        let near = |there: bool, back: usize| if there { self.edges[plane][at - back] } else { NONE };
        let (left, above, corner) = (near(is_left, 1), near(is_up, wide), near(is_left && is_up, wide + 1));

        let more = self.version.dc(bits, self.head.dc, light)?;
        let scale = self.version.scale(self.head.quant, light);
        let [l, t, lt] = [left, above, corner].map(|e| (e.dc + scale / 2).div_euclid(scale));
        // The neighbor that changes the least in its direction.
        let (from_above, guess) = match told {
            Some((up, sum)) => (up, (sum + 4 * scale) / (8 * scale)),
            None if self.version == Version::One => (false, self.before[plane]),
            None if self.version.from_above((l - lt).abs(), (lt - t).abs()) => (true, t),
            None => (false, l),
        };
        let mut out = [0i32; 64];
        if coded {
            let tables = &SHARED.coefficients[self.sets[usize::from(!light)]][usize::from(!light)];
            let scan = &self.version.scans()[match (predict, from_above) {
                (false, _) => 0,
                (true, true) => 1,
                (true, false) => 2,
            }];
            let mut place = 1;
            loop {
                let c = one(tables, self.version, self.version.more(true), &mut self.sizes, bits)?;
                place += usize::from(c.run);
                out[usize::from(*scan.get(place)?)] = c.level.into();
                place += 1;
                if c.last {
                    break;
                }
            }
        }
        if predict {
            let (line, step) = if from_above { (&above.row, 1) } else { (&left.column, 8) };
            line.iter().enumerate().for_each(|(n, &v)| out[(n + 1) * step] += i32::from(v));
        }
        let level = (more + guess).clamp(-2048, 2047);
        self.before[plane] = level;
        let short = |v: i32| v.clamp(-2048, 2047) as i16;
        self.edges[plane][at] = Edges {
            dc: level * scale,
            row: std::array::from_fn(|n| short(out[n + 1])),
            column: std::array::from_fn(|n| short(out[(n + 1) * 8])),
        };
        out[1..].iter_mut().for_each(|v| *v = self.head.scaled(*v));
        out[0] = level * scale;
        Some(out)
    }

    fn inter<const N: usize>(&mut self, bits: &mut Bits, scan: &[u8; N]) -> Option<[i32; N]> {
        let tables = &SHARED.coefficients[self.sets[1]][1];
        let mut out = [0i32; N];
        let mut place = 0;
        loop {
            let c = one(tables, self.version, self.version.more(false), &mut self.sizes, bits)?;
            place += usize::from(c.run);
            out[usize::from(*scan.get(place)?)] = self.head.scaled(c.level.into());
            place += 1;
            if c.last {
                return Some(out);
            }
        }
    }

    /// A block with motion in WMV8, whole or in two parts.
    fn eight(&mut self, bits: &mut Bits, x: usize, y: usize, block: usize, split: Split) -> Option<()> {
        let split = if split == Split::Each { Split::read(bits) } else { split };
        if split == Split::Whole {
            let values = self.inter(bits, self.version.scan_moved())?;
            self.add(x, y, block, false, &eight::whole(&values));
            return Some(());
        }
        // Both parts, or only one of them.
        let parts: &[usize] = [&[1][..], &[0, 1], &[0]][super::three(bits)];
        for part in parts {
            let start = self.start(x, y, block);
            let plane = block.saturating_sub(3);
            if split == Split::Rows {
                let lines = eight::low(&self.inter(bits, &SCAN_8X4[0])?);
                let at = start + 4 * part * self.planes[plane].stride;
                eight::add(&mut self.planes[plane], at, &lines);
            } else {
                let lines = eight::narrow(&self.inter(bits, &SCAN_4X8[0])?);
                eight::add(&mut self.planes[plane], start + 4 * part, &lines);
            }
        }
        Some(())
    }

    /// Where the block starts in its plane.
    fn start(&self, x: usize, y: usize, block: usize) -> usize {
        let stride = self.planes[block.saturating_sub(3)].stride;
        match block {
            0..4 => (y * 16 + block / 2 * 8) * stride + x * 16 + block % 2 * 8,
            _ => y * 8 * stride + x * 8,
        }
    }

    fn add(&mut self, x: usize, y: usize, block: usize, intra: bool, samples: &[i32; 64]) {
        let start = self.start(x, y, block);
        let plane = &mut self.planes[block.saturating_sub(3)];
        for (line, row) in plane.data[start..].chunks_mut(plane.stride).zip(samples.chunks_exact(8)) {
            for (pixel, &value) in line.iter_mut().zip(row) {
                *pixel = (if intra { 0 } else { i32::from(*pixel) } + value).clamp(0, 255) as u8;
            }
        }
    }
}

fn one(tables: &Coefficients, version: Version, more: u8, sizes: &mut Sizes, bits: &mut Bits) -> Option<Coefficient> {
    if version == Version::One { tables.bare(bits, |bits| whole(version, sizes, bits)) } else { tables.with(bits, more, |bits| whole(version, sizes, bits)) }
}

/// What does not fit in the table in any way.
fn whole(version: Version, sizes: &mut Sizes, bits: &mut Bits) -> Option<Coefficient> {
    let last = bits.flag();
    if version.windows() {
        let (level, run) = sizes.read(bits)?;
        let run = bits.take(run) as u8;
        let negative = bits.flag();
        let level = bits.take(level) as i16;
        return Some(Coefficient { run, level: if negative { -level } else { level }, last });
    }
    let run = bits.take(6) as u8;
    Some(Coefficient { run, level: (bits.take(8) as u8).cast_signed().into(), last })
}

/// WMV7 and WMV8 have the same orders as WMV9, and the older ones the same as MPEG-4.
impl Version {
    fn scans(self) -> &'static [[u8; 64]; 3] {
        if self.windows() { &SCAN_INTRA } else { &crate::video::mpeg4::tables::TABLES.scans }
    }

    fn scan_moved(self) -> &'static [u8; 64] {
        if self.windows() { &SCAN_8X8[0] } else { &TABLES.scan }
    }
}
