//! Reads fonts (Apple's and Microsoft's public specifications of TrueType and
//! OpenType) and draws glyphs. The system's own fonts are used, so none ship with us.
use super::cff::Cff;
pub use super::fonts::Fonts;
use super::layout::{Groups, i16_at, u16_at, u32_at};
use super::script::Plan;
use super::shape::Shape;
use std::cell::{Cell, OnceCell, RefCell};
use std::collections::HashMap;
use std::io::{Read, Seek, SeekFrom};
use std::rc::Rc;

const MAX_POINTS: usize = 20_000;
const MAX_DEPTH: u32 = 6;
/// The most parts a glyph may be composed of, over all levels.
const MAX_PARTS: u32 = 500;

/// Where the font is. Only what is needed is read from a file, since the
/// Chinese and Japanese ones are 20 MB.
pub enum Source {
    Whole(Vec<u8>),
    File(std::fs::File, usize),
}

impl Source {
    pub fn len(&self) -> usize {
        match self {
            Self::Whole(data) => data.len(),
            Self::File(_, size) => *size,
        }
    }

    pub fn read(&self, at: usize, size: usize) -> Option<Vec<u8>> {
        let end = at.checked_add(size).filter(|&end| end <= self.len())?;
        match self {
            Self::Whole(data) => data.get(at..end).map(<[u8]>::to_vec),
            Self::File(file, _) => {
                let mut data = vec![0; size];
                let mut file: &std::fs::File = file;
                file.seek(SeekFrom::Start(at as u64)).ok()?;
                file.read_exact(&mut data).ok()?;
                Some(data)
            }
        }
    }
}

enum Outlines {
    /// TrueType: where the glyphs begin, and the list of offsets to them.
    Glyf { glyf: usize, loca: Vec<u8>, long: bool },
    Cff(Cff),
}

pub struct Font {
    source: Source,
    /// Name, position and length of all tables.
    tables: Vec<Table>,
    outlines: Outlines,
    hmtx: Vec<u8>,
    /// The table from character to glyph, and its kind.
    cmap: (Vec<u8>, u16),
    pub units: f32,
    pub ascent: f32,
    metrics: u16,
    /// The rules for scripts are not read until they are needed.
    gsub: OnceCell<Vec<u8>>,
    gpos: OnceCell<Vec<u8>>,
    kern: OnceCell<Vec<u8>>,
    groups: OnceCell<Groups>,
    #[allow(clippy::type_complexity)]
    plans: RefCell<HashMap<(usize, Option<[u8; 4]>), Rc<Plan>>>,
    parts: Cell<u32>,
}

/// What the letters look like, apart from the size.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Hash)]
pub struct Face {
    pub bold: bool,
    pub italic: bool,
}

/// A finished glyph: coverage per pixel.
pub struct Glyph {
    pub left: i32,
    pub top: i32,
    pub width: usize,
    pub cover: Vec<u8>,
    pub advance: f32,
}

struct Point {
    x: f32,
    y: f32,
    on: bool,
}

/// Draws outlines in the units of the font, with distances from the previous point.
#[derive(Default)]
pub struct Pen {
    shape: Shape,
    scale: f32,
    lean: f32,
    right: f32,
    at: (f32, f32),
    start: (f32, f32),
}

impl Pen {
    fn place(&self, (x, y): (f32, f32)) -> (f32, f32) {
        ((x + y * self.lean) * self.scale + self.right, -y * self.scale)
    }

    /// Starts a new contour.
    pub fn step(&mut self, dx: f32, dy: f32) {
        self.close();
        self.at = (self.at.0 + dx, self.at.1 + dy);
        self.start = self.at;
    }

    pub fn line(&mut self, dx: f32, dy: f32) {
        let to = (self.at.0 + dx, self.at.1 + dy);
        self.add(|pen| pen.shape.line(pen.place(pen.at), pen.place(to)));
        self.at = to;
    }

    pub fn curve(&mut self, [ax, ay, bx, by, cx, cy]: [f32; 6]) {
        let a = (self.at.0 + ax, self.at.1 + ay);
        let b = (a.0 + bx, a.1 + by);
        let to = (b.0 + cx, b.1 + cy);
        self.add(|pen| pen.shape.cubic(pen.place(pen.at), pen.place(a), pen.place(b), pen.place(to)));
        self.at = to;
    }

    fn add(&mut self, draw: impl Fn(&mut Self)) {
        if self.shape.count() < 10 * MAX_POINTS {
            draw(self);
        }
    }

    /// The next contour is counted from the last point, not from where this one began.
    pub fn close(&mut self) {
        if self.at != self.start {
            self.shape.line(self.place(self.at), self.place(self.start));
        }
        self.start = self.at;
    }
}

impl Font {
    pub fn new(data: Vec<u8>) -> Option<Self> {
        Self::read(Source::Whole(data), 0)
    }

    /// Font number `face` in a file with one or more.
    pub fn open(path: &str, face: usize) -> Option<Self> {
        let file = std::fs::File::open(path).ok()?;
        let info = file.metadata().ok().filter(|m| m.is_file())?;
        Self::read(Source::File(file, info.len() as usize), face)
    }

    pub fn read(source: Source, face: usize) -> Option<Self> {
        let tables = tables(&source, face)?;
        let place = |name: &[u8; 4]| tables.iter().find(|t| t.0 == *name).map(|t| (t.1, t.2));
        let table = |name: &[u8; 4]| table(&source, &tables, name);
        let (head, hhea) = (table(b"head")?, table(b"hhea")?);
        let long = u16_at(&head, 50)? != 0;
        let metrics = u16_at(&hhea, 34)?.max(1);
        let outlines = match (place(b"CFF2").or_else(|| place(b"CFF ")), place(b"glyf")) {
            (Some((at, _)), _) => Outlines::Cff(Cff::new(&source, at)?),
            (_, Some((glyf, _))) => Outlines::Glyf { glyf, loca: table(b"loca")?, long },
            _ => return None,
        };
        Some(Self {
            outlines,
            hmtx: table(b"hmtx")?,
            cmap: characters(&source, &tables)?,
            units: f32::from(u16_at(&head, 18)?.max(1)),
            ascent: f32::from(i16_at(&hhea, 4)?),
            metrics,
            gsub: OnceCell::new(),
            gpos: OnceCell::new(),
            kern: OnceCell::new(),
            groups: OnceCell::new(),
            plans: RefCell::default(),
            parts: Cell::new(0),
            source,
            tables,
        })
    }

    fn lazy<'a>(&'a self, cell: &'a OnceCell<Vec<u8>>, name: &[u8; 4]) -> &'a [u8] {
        cell.get_or_init(|| table(&self.source, &self.tables, name).unwrap_or_default())
    }

    /// The rules for how glyphs are substituted.
    pub fn gsub(&self) -> &[u8] {
        self.lazy(&self.gsub, b"GSUB")
    }

    /// The rules for how glyphs are moved.
    pub fn gpos(&self) -> &[u8] {
        self.lazy(&self.gpos, b"GPOS")
    }

    pub fn groups(&self) -> &Groups {
        self.groups.get_or_init(|| Groups::new(table(&self.source, &self.tables, b"GDEF").unwrap_or_default()))
    }

    pub fn plan(&self, script: usize, language: Option<[u8; 4]>) -> Rc<Plan> {
        if let Some(plan) = self.plans.borrow().get(&(script, language)) {
            return plan.clone();
        }
        let plan = Rc::new(Plan::new(self, script, language));
        self.plans.borrow_mut().insert((script, language), plan.clone());
        plan
    }

    /// How much closer two glyphs should be, in the older table for that.
    pub fn kern(&self, left: u16, right: u16) -> i32 {
        let d = self.lazy(&self.kern, b"kern");
        let find = || {
            // Only the common kind: a sorted list of pairs.
            (u16_at(d, 0)? == 0 && u16_at(d, 8)? & 0xff07 == 1).then_some(())?;
            let key = usize::from(left) << 16 | usize::from(right);
            let (mut low, mut high) = (0, usize::from(u16_at(d, 10)?));
            while low < high {
                let middle = low + (high - low) / 2;
                match u32_at(d, 18 + 6 * middle)? {
                    k if k == key => return i16_at(d, 22 + 6 * middle).map(i32::from),
                    k if k < key => low = middle + 1,
                    _ => high = middle,
                }
            }
            None
        };
        find().unwrap_or(0)
    }

    /// Which characters a file has, as start and end. Reads nothing else from it.
    pub fn ranges(path: &str) -> Option<Vec<(u32, u32)>> {
        let file = std::fs::File::open(path).ok()?;
        let size = file.metadata().ok()?.len() as usize;
        let source = Source::File(file, size);
        let (d, kind) = characters(&source, &tables(&source, 0)?)?;
        let d = &d;
        let all: Vec<(usize, usize)> = if kind == 12 {
            let count = u32_at(d, 12)?.min(d.len() / 12);
            (0..count).filter_map(|n| Some((u32_at(d, 16 + 12 * n)?, u32_at(d, 20 + 12 * n)?))).collect()
        } else {
            let double = usize::from(u16_at(d, 6)?);
            let segment = |s: usize| Some((usize::from(u16_at(d, 16 + double + s)?), usize::from(u16_at(d, 14 + s)?)));
            (0..double).step_by(2).filter_map(segment).filter(|s| s.0 < 0xffff).collect()
        };
        let mut ranges: Vec<(u32, u32)> = Vec::new();
        for (from, to) in all.into_iter().map(|(a, b)| (a as u32, b as u32)) {
            match ranges.last_mut() {
                Some(last) if last.1.checked_add(1) == Some(from) => last.1 = to,
                _ => ranges.push((from, to)),
            }
        }
        ranges.shrink_to_fit();
        Some(ranges)
    }

    pub fn glyph(&self, c: char) -> Option<u16> {
        let (d, c, at) = (&self.cmap.0, c as usize, 0);
        let found = if self.cmap.1 == 12 {
            let (mut low, mut high) = (0, u32_at(d, at + 12)?);
            loop {
                if low >= high {
                    return None;
                }
                let middle = low + (high - low) / 2;
                let group = at + 16 + 12 * middle;
                let (first, last) = (u32_at(d, group)?, u32_at(d, group + 4)?);
                if c < first {
                    high = middle;
                } else if c > last {
                    low = middle + 1;
                } else {
                    break (u32_at(d, group + 8)? + c).checked_sub(first)?;
                }
            }
        } else {
            let double = usize::from(u16_at(d, at + 6)?);
            let segment = (0..double).step_by(2).find(|s| u16_at(d, at + 14 + s).is_some_and(|e| usize::from(e) >= c))?;
            let first = usize::from(u16_at(d, at + 16 + double + segment)?);
            if c < first {
                return None;
            }
            let delta = usize::from(u16_at(d, at + 16 + 2 * double + segment)?);
            let place = at + 16 + 3 * double + segment;
            match usize::from(u16_at(d, place)?) {
                0 => (c + delta) & 0xffff,
                offset => match usize::from(u16_at(d, place + offset + 2 * (c - first))?) {
                    0 => 0,
                    glyph => (glyph + delta) & 0xffff,
                },
            }
        };
        u16::try_from(found).ok().filter(|&g| g != 0)
    }

    pub fn advance(&self, glyph: u16) -> f32 {
        let at = 4 * usize::from(glyph.min(self.metrics - 1));
        f32::from(u16_at(&self.hmtx, at).unwrap_or(0))
    }

    /// The contours of the glyph. A glyph can be composed of others.
    fn outline(&self, glyph: u16, out: &mut Vec<Vec<Point>>, depth: u32) -> Option<()> {
        let Outlines::Glyf { glyf, loca, long } = &self.outlines else { return None };
        let place = |n: usize| if *long { u32_at(loca, 4 * n) } else { Some(2 * usize::from(u16_at(loca, 2 * n)?)) };
        let (start, end) = (place(glyph.into())?, place(usize::from(glyph) + 1)?);
        if start >= end || depth > MAX_DEPTH {
            return Some(());
        }
        self.parts.set(self.parts.get() + 1);
        if self.parts.get() > MAX_PARTS {
            return None;
        }
        let (d, at) = (&self.source.read(glyf + start, end - start)?, 0);
        let contours = i16_at(d, at)?;
        if contours < 0 {
            return self.compound(d, at + 10, out, depth);
        }
        let ends: Vec<usize> =
            (0..contours as usize).map(|n| u16_at(d, at + 10 + 2 * n).map(usize::from)).collect::<Option<_>>()?;
        let count = ends.last().map_or(0, |e| e + 1);
        if count > MAX_POINTS || !ends.is_sorted() {
            return None;
        }
        let mut at = at + 10 + 2 * ends.len();
        at += 2 + usize::from(u16_at(d, at)?);
        let mut flags = Vec::with_capacity(count);
        while flags.len() < count {
            let flag = *d.get(at)?;
            at += 1;
            let mut times = 1;
            if flag & 8 != 0 {
                times += usize::from(*d.get(at)?);
                at += 1;
            }
            flags.extend(std::iter::repeat_n(flag, times.min(count - flags.len())));
        }
        // First all x, then all y, as differences from the previous point.
        let mut axis = |short: u8, same: u8| {
            let mut value = 0i32;
            flags
                .iter()
                .map(|flag| {
                    if flag & short != 0 {
                        let step = i32::from(*d.get(at)?);
                        at += 1;
                        value += if flag & same != 0 { step } else { -step };
                    } else if flag & same == 0 {
                        value += i32::from(i16_at(d, at)?);
                        at += 2;
                    }
                    Some(value as f32)
                })
                .collect::<Option<Vec<f32>>>()
        };
        let (xs, ys) = (axis(2, 16)?, axis(4, 32)?);
        let mut from = 0;
        for end in ends {
            let points = (from..=end).map(|n| Point { x: xs[n], y: ys[n], on: flags[n] & 1 != 0 }).collect();
            out.push(points);
            from = end + 1;
        }
        Some(())
    }

    fn compound(&self, d: &[u8], mut at: usize, out: &mut Vec<Vec<Point>>, depth: u32) -> Option<()> {
        for _ in 0..64 {
            let (flags, glyph) = (u16_at(d, at)?, u16_at(d, at + 2)?);
            at += 4;
            let (x, y) = if flags & 1 != 0 {
                at += 4;
                (i16_at(d, at - 4)?, i16_at(d, at - 2)?)
            } else {
                at += 2;
                (i16::from(*d.get(at - 2)? as i8), i16::from(*d.get(at - 1)? as i8))
            };
            // Otherwise the numbers are points that should meet. That is unusual.
            let (x, y) = if flags & 2 != 0 { (f32::from(x), f32::from(y)) } else { (0.0, 0.0) };
            let mut next = || {
                at += 2;
                Some(f32::from(i16_at(d, at - 2)?) / 16384.0)
            };
            let [a, b, c, e] = if flags & 0x08 != 0 {
                let scale = next()?;
                [scale, 0.0, 0.0, scale]
            } else if flags & 0x40 != 0 {
                [next()?, 0.0, 0.0, next()?]
            } else if flags & 0x80 != 0 {
                [next()?, next()?, next()?, next()?]
            } else {
                [1.0, 0.0, 0.0, 1.0]
            };
            let old = out.len();
            self.outline(glyph, out, depth + 1)?;
            if out.iter().map(Vec::len).sum::<usize>() > MAX_POINTS {
                return None;
            }
            for p in out[old..].iter_mut().flatten() {
                (p.x, p.y) = (p.x * a + p.y * c + x, p.x * b + p.y * e + y);
            }
            if flags & 0x20 == 0 {
                break;
            }
        }
        Some(())
    }

    /// Draws a glyph. `right` moves it a fraction of a pixel to the right.
    pub fn draw(&self, glyph: u16, size: f32, lean: f32, right: f32) -> Glyph {
        let scale = size / self.units;
        let mut pen = Pen { scale, lean, right, ..Pen::default() };
        if let Outlines::Cff(cff) = &self.outlines {
            if cff.draw(&self.source, glyph, &mut pen).is_none() {
                pen.shape = Shape::default();
            }
        } else {
            let mut contours = Vec::new();
            self.parts.set(0);
            if self.outline(glyph, &mut contours, 0).is_some() {
                contours.iter().for_each(|points| contour(points, &mut pen));
            }
        }
        let (left, top, width, cover) = pen.shape.fill_within((size * 30.0).min(4096.0));
        Glyph { left, top, width, cover, advance: self.advance(glyph) * scale }
    }
}

type Table = ([u8; 4], usize, usize);

/// All tables in font number `face`.
fn tables(source: &Source, face: usize) -> Option<Vec<Table>> {
    let base = if source.read(0, 4)? == b"ttcf" {
        let count = u32_at(&source.read(8, 4)?, 0)?;
        u32_at(&source.read(12 + 4 * if face < count { face } else { 0 }, 4)?, 0)?
    } else {
        0
    };
    let count = usize::from(u16_at(&source.read(base.checked_add(4)?, 2)?, 0)?);
    let rows = source.read(base + 12, 16 * count)?;
    let row = |r: &[u8]| Some((r[..4].try_into().ok()?, u32_at(r, 8)?, u32_at(r, 12)?));
    Some(rows.chunks_exact(16).filter_map(row).collect())
}

/// The table from character to glyph, and its kind.
fn characters(source: &Source, tables: &[Table]) -> Option<(Vec<u8>, u16)> {
    let &(_, cmap, size) = tables.iter().find(|t| t.0 == *b"cmap")?;
    let rows = source.read(cmap, 4)?;
    let rows = source.read(cmap + 4, 8 * usize::from(u16_at(&rows, 2)?))?;
    let maps = rows.chunks_exact(8).filter_map(|row| {
        let from = u32_at(row, 4)?;
        let kind = u16_at(&source.read(cmap + from, 2)?, 0)?;
        // Only Unicode: platform 0, or 3 with 1 or 10.
        let unicode = matches!((u16_at(row, 0)?, u16_at(row, 2)?), (0, _) | (3, 1 | 10));
        (unicode && matches!(kind, 4 | 12)).then_some((from, kind))
    });
    let (from, kind) = maps.max_by_key(|m| m.1)?;
    let head = source.read(cmap + from, 8)?;
    // The length in format 4 can be wrong in large fonts.
    let length = if kind == 12 { u32_at(&head, 4)? } else { usize::from(u16_at(&head, 2)?).max(0x1_0000) };
    let rest = size.checked_sub(from)?.min(source.len().checked_sub(cmap + from)?);
    Some((source.read(cmap + from, length.min(rest))?, kind))
}

/// A whole table.
fn table(source: &Source, tables: &[Table], name: &[u8; 4]) -> Option<Vec<u8>> {
    let &(_, at, size) = tables.iter().find(|t| t.0 == *name)?;
    source.read(at, size.min(source.len().checked_sub(at)?))
}

impl Glyph {
    /// Thicker in all directions: the darkest within a circle around each pixel.
    pub fn grown(&self, by: f32) -> Self {
        if self.width == 0 {
            return Self { cover: Vec::new(), ..*self };
        }
        let edge = by.ceil() as usize;
        let height = self.cover.len() / self.width;
        let (width, rows) = (self.width + 2 * edge, height + 2 * edge);
        let mut cover = vec![0u8; width * rows];
        let mut add = |dy: usize, half: usize, weight: f32| {
            let weight = (weight * 256.0) as u32;
            if weight == 0 {
                return;
            }
            for (y, row) in self.cover.chunks_exact(self.width).enumerate() {
                for dx in edge - half..=edge + half {
                    let out = &mut cover[(y + dy) * width + dx..][..self.width];
                    for (o, &c) in out.iter_mut().zip(row) {
                        *o = (*o).max((u32::from(c) * weight >> 8) as u8);
                    }
                }
            }
        };
        for dy in 0..=2 * edge {
            let off = dy.abs_diff(edge) as f32;
            let half = (by * by - off * off).max(0.0).sqrt();
            // The edge is soft because the outermost pixel only counts in part.
            let whole = if off <= by { 1.0 } else { 1.0 - (off - by) };
            add(dy, half as usize, whole);
            if half as usize + 1 <= edge {
                add(dy, half as usize + 1, whole * half.fract());
            }
        }
        Self { left: self.left - edge as i32, top: self.top - edge as i32, width, cover, advance: self.advance }
    }
}

/// Straight and curved pieces. Between two control points there is an implied point on the line.
fn contour(points: &[Point], pen: &mut Pen) {
    let place = |p: &Point| ((p.x + p.y * pen.lean) * pen.scale + pen.right, -p.y * pen.scale);
    let shape = &mut pen.shape;
    let middle = |a: (f32, f32), b: (f32, f32)| ((a.0 + b.0) / 2.0, (a.1 + b.1) / 2.0);
    let (Some(first), Some(last)) = (points.first(), points.last()) else { return };
    let start = match (first.on, last.on) {
        (true, _) => place(first),
        (_, true) => place(last),
        _ => middle(place(first), place(last)),
    };
    let (mut at, mut bend) = (start, None);
    for p in points {
        let to = place(p);
        match (p.on, bend) {
            (true, None) => shape.line(at, to),
            (true, Some(b)) => shape.curve(at, b, to),
            (false, None) => {
                bend = Some(to);
                continue;
            }
            (false, Some(b)) => {
                let half = middle(b, to);
                shape.curve(at, b, half);
                (at, bend) = (half, Some(to));
                continue;
            }
        }
        (at, bend) = (to, None);
    }
    match bend {
        Some(b) => shape.curve(at, b, start),
        None => shape.line(at, start),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn svenska_tecken_har_ratt_form() {
        let mut fonts = Fonts::system().unwrap();
        let sum = |g: &Glyph| g.cover.iter().map(|&c| u32::from(c)).sum::<u32>();
        let (a, ring) = (fonts.glyph('A', 40.0), fonts.glyph('Å', 40.0));
        assert!(ring.top < a.top && sum(&ring) > sum(&a));
        // A bar is filled, an O has a hole.
        let bar = fonts.glyph('|', 40.0);
        assert!(bar.cover.contains(&255));
        let o = fonts.glyph('O', 40.0);
        let rows = o.cover.len() / o.width;
        assert_eq!(o.cover[rows / 2 * o.width + o.width / 2], 0);
        assert!(fonts.width("mmm", 20.0) > fonts.width("iii", 20.0) * 2.0);
        assert!(fonts.glyph(' ', 20.0).cover.iter().all(|&c| c == 0));
        let short = fonts.fit("En mycket lång kanal", 20.0, 80.0);
        assert!(short.ends_with('…') && fonts.width(&short, 20.0) <= 80.0, "{short}");
        assert_eq!(fonts.fit("Kort", 20.0, 80.0), "Kort");
    }
}
