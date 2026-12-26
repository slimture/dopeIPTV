//! En bild: makroblocken, deras rörelse och koefficienter.
use super::{Header, TABLES, Version};
use crate::video::Plane;
use crate::video::mpeg2::bits::Bits;
use crate::video::mpeg2::idct;
use crate::video::mpeg4::motion::{Vector, View, chroma};
use crate::video::vc1::motion::median3;
use crate::video::vc1::tables::{SCAN_8X8, SCAN_INTRA};
use crate::video::vc1::vlc::{Coefficient, Sizes, TABLES as SHARED};

/// Det som grannarna behöver veta om ett block i intra.
#[derive(Clone, Copy)]
struct Edges {
    dc: i32,
    row: [i16; 7],
    column: [i16; 7],
}

/// Ett block som inte är intra, eller som ligger utanför.
const NONE: Edges = Edges { dc: 1024, row: [0; 7], column: [0; 7] };

pub struct Work<'a> {
    version: Version,
    head: &'a Header,
    mbs: (usize, usize),
    pub planes: &'a mut [Plane; 3],
    from: Option<&'a [Plane; 3]>,
    /// Blocken i ljuset och i de två färgerna, rad för rad.
    edges: [Vec<Edges>; 3],
    /// De block i ljuset som hade något, i en bild utan rörelse.
    coded: Vec<bool>,
    moved: Vec<Vector>,
    /// Raden där delen börjar.
    first: usize,
    /// Hur långa de största värdena är i den här bilden.
    sizes: Sizes,
    /// Koefficienternas uppsättning för ljuset och färgen.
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
            sets: head.sets,
        }
    }

    /// Ger falskt när något saknas.
    pub fn decode(&mut self, bits: &mut Bits) -> bool {
        (0..self.mbs.1).all(|y| {
            if y.is_multiple_of(self.head.slice) {
                self.first = y;
            }
            (0..self.mbs.0).all(|x| self.macroblock(bits, x, y).is_some() && !bits.overrun())
        })
    }

    fn macroblock(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<()> {
        if self.from.is_none() {
            let told = self.still(bits, x, y)?;
            return self.intra(bits, x, y, told);
        }
        if self.head.skips && bits.flag() {
            self.fetch(x, y, [0, 0]);
            return Some(());
        }
        let (inter, pattern) = self.version.sort(bits)?;
        if !inter {
            return self.intra(bits, x, y, pattern);
        }
        let pattern = if self.version == Version::Two { self.version.light(bits, true, pattern)? } else { pattern };
        self.choose(bits, pattern);
        let v = self.vector(bits, x, y)?;
        self.moved[y * self.mbs.0 + x] = v;
        self.fetch(x, y, v);
        for block in (0..6).filter(|b| pattern >> (5 - b) & 1 != 0) {
            let values = self.inter(bits)?;
            self.add(x, y, block, false, &idct(&values));
        }
        Some(())
    }

    /// Vilka block som har något, i en bild utan rörelse.
    fn still(&mut self, bits: &mut Bits, x: usize, y: usize) -> Option<usize> {
        if self.version == Version::Two {
            return TABLES.still.read(bits);
        }
        let told = SHARED.pattern_i.read(bits)?;
        let wide = 2 * self.mbs.0;
        let mut pattern = told & 3;
        // Mönstret gissas ur grannarna, som i VC-1.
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

    /// Den som byter uppsättning för varje makroblock säger den här.
    fn choose(&mut self, bits: &mut Bits, pattern: usize) {
        if self.head.each && pattern != 0 {
            self.sets = [super::three(bits); 2];
        }
    }

    fn vector(&self, bits: &mut Bits, x: usize, y: usize) -> Option<Vector> {
        let at = y * self.mbs.0 + x;
        let left = if x > 0 { self.moved[at - 1] } else { [0; 2] };
        let guess = if y == self.first {
            left
        } else {
            let above = self.moved[at - self.mbs.0];
            let right = if x + 1 < self.mbs.0 { self.moved[at + 1 - self.mbs.0] } else { [0; 2] };
            std::array::from_fn(|n| median3(left[n], above[n], right[n]))
        };
        let more = self.version.motion(bits, self.head.vectors)?;
        // Går den utanför området kommer den in från andra hållet.
        Some(std::array::from_fn(|n| match guess[n] + more[n] {
            v @ ..=-64 => v + 64,
            v @ 64.. => v - 64,
            v => v,
        }))
    }

    fn fetch(&mut self, x: usize, y: usize, v: Vector) {
        let Some(from) = self.from else { return };
        for (n, plane) in self.planes.iter_mut().enumerate() {
            let size = if n == 0 { 16 } else { 8 };
            let (at, step) = ([(x * size) as i32, (y * size) as i32], plane.stride);
            let out = &mut plane.data[y * size * step + x * size..];
            let view = View::new(&from[n], None);
            if n == 0 {
                view.half::<16>(at, v, 16, self.head.rounding, out, step);
            } else {
                view.half::<8>(at, chroma(v), 8, self.head.rounding, out, step);
            }
        }
    }

    fn intra(&mut self, bits: &mut Bits, x: usize, y: usize, pattern: usize) -> Option<()> {
        let predict = bits.flag();
        let pattern = if self.version == Version::Two { self.version.light(bits, false, pattern)? } else { pattern };
        let way = if self.head.own_way { Some(TABLES.ways.read(bits)?) } else { None };
        self.choose(bits, pattern);
        for block in 0..6 {
            let from = way.and_then(|way| self.pixels(x, y, block, way));
            let values = self.still_block(bits, x, y, block, pattern >> (5 - block) & 1 != 0, predict, from)?;
            self.add(x, y, block, true, &idct(&values));
        }
        Some(())
    }

    /// I små bilder i WMV7 kan ett makroblock intra bland de som rör sig säga
    /// åt vilket håll det gissas, och likströmmen är då medel av punkterna
    /// bredvid. Bara för de block som har sina grannar i andra makroblock.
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
        // I WMV7 är delarna inte skilda åt.
        let anew = self.version != Version::Seven && y == self.first && !matches!(block, 2 | 3);
        let (is_left, is_up) = (bx > 0, by > 0 && !anew);
        let near = |there: bool, back: usize| if there { self.edges[plane][at - back] } else { NONE };
        let (left, above, corner) = (near(is_left, 1), near(is_up, wide), near(is_left && is_up, wide + 1));

        let more = self.version.dc(bits, self.head.dc, light)?;
        let scale = self.version.scale(self.head.quant, light);
        let [l, t, lt] = [left, above, corner].map(|e| (e.dc + scale / 2) / scale);
        // Den granne som ändrar sig minst åt sitt håll.
        let (from_above, guess) = match told {
            Some((up, sum)) => (up, (sum + 4 * scale) / (8 * scale)),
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
                let c = tables.with(bits, self.version.more(true), |bits| whole(self.version, &mut self.sizes, bits))?;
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

    fn inter(&mut self, bits: &mut Bits) -> Option<[i32; 64]> {
        let tables = &SHARED.coefficients[self.sets[1]][1];
        let scan = self.version.scan_moved();
        let mut out = [0i32; 64];
        let mut place = 0;
        loop {
            let c = tables.with(bits, self.version.more(false), |bits| whole(self.version, &mut self.sizes, bits))?;
            place += usize::from(c.run);
            out[usize::from(*scan.get(place)?)] = self.head.scaled(c.level.into());
            place += 1;
            if c.last {
                return Some(out);
            }
        }
    }

    fn add(&mut self, x: usize, y: usize, block: usize, intra: bool, samples: &[i32; 64]) {
        let plane = &mut self.planes[block.saturating_sub(3)];
        let start = match block {
            0..4 => (y * 16 + block / 2 * 8) * plane.stride + x * 16 + block % 2 * 8,
            _ => y * 8 * plane.stride + x * 8,
        };
        for (line, row) in plane.data[start..].chunks_mut(plane.stride).zip(samples.chunks_exact(8)) {
            for (pixel, &value) in line.iter_mut().zip(row) {
                *pixel = (if intra { 0 } else { i32::from(*pixel) } + value).clamp(0, 255) as u8;
            }
        }
    }
}

/// Det som inte ryms i tabellen på något sätt.
fn whole(version: Version, sizes: &mut Sizes, bits: &mut Bits) -> Option<Coefficient> {
    let last = bits.flag();
    if version == Version::Seven {
        let (level, run) = sizes.read(bits)?;
        let run = bits.take(run) as u8;
        let negative = bits.flag();
        let level = bits.take(level) as i16;
        return Some(Coefficient { run, level: if negative { -level } else { level }, last });
    }
    let run = bits.take(6) as u8;
    Some(Coefficient { run, level: (bits.take(8) as u8).cast_signed().into(), last })
}

/// WMV7 har samma ordningar som WMV9, och de äldre samma som MPEG-4.
impl Version {
    fn scans(self) -> &'static [[u8; 64]; 3] {
        if self == Self::Seven { &SCAN_INTRA } else { &crate::video::mpeg4::tables::TABLES.scans }
    }

    fn scan_moved(self) -> &'static [u8; 64] {
        if self == Self::Seven { &SCAN_8X8[0] } else { &TABLES.scan }
    }
}
