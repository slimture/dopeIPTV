//! Outlines in PostScript form (CFF and CFF2), which Chinese and Japanese
//! fonts usually have. Follows Adobe's public specifications 5176 and 5177.
use super::font::{Pen, Source};
use super::layout::{u16_at, u32_at};
use std::rc::Rc;

const MAX_STEPS: u32 = 100_000;
const MAX_DEPTH: u32 = 10;
/// The most that may be on the stack in CFF2. In CFF it is 48.
const MAX_STACK: usize = 513;

fn number(d: &[u8], at: usize, size: usize) -> Option<usize> {
    let bytes = d.get(at..at.checked_add(size)?)?;
    Some(bytes.iter().fold(0, |sum, &b| sum << 8 | usize::from(b)))
}

/// A list of parts of different lengths. Only the positions, not the contents.
#[derive(Clone, Copy)]
struct Index {
    count: usize,
    size: usize,
    offsets: usize,
}

impl Index {
    /// Also returns where the list ends.
    fn new(source: &Source, at: usize, new: bool) -> Option<(Self, usize)> {
        let head = source.read(at, if new { 4 } else { 2 })?;
        let count = number(&head, 0, head.len())?;
        let at = at + head.len();
        if count == 0 {
            return Some((Self { count, size: 1, offsets: at }, at));
        }
        let size = usize::from(source.read(at, 1)?[0]);
        let index = Self { count, size, offsets: at + 1 };
        if !(1..=4).contains(&size) || count > 0x10_0000 {
            return None;
        }
        let end = index.place(source, count - 1)?.1;
        Some((index, end))
    }

    /// Start and end in the file.
    fn place(&self, source: &Source, n: usize) -> Option<(usize, usize)> {
        (n < self.count).then_some(())?;
        let pair = source.read(self.offsets + n * self.size, 2 * self.size)?;
        let base = self.offsets + (self.count + 1) * self.size - 1;
        Some((base + number(&pair, 0, self.size)?, base + number(&pair, self.size, self.size)?))
    }

    fn get(&self, source: &Source, n: usize) -> Option<Vec<u8>> {
        let (from, to) = self.place(source, n)?;
        source.read(from, to.checked_sub(from)?)
    }
}

/// Pieces of outlines that many glyphs share. Kept in memory.
#[derive(Default)]
struct Pieces {
    data: Vec<u8>,
    count: usize,
    size: usize,
}

impl Pieces {
    fn new(source: &Source, at: usize, new: bool) -> Option<Self> {
        let (index, end) = Index::new(source, at, new)?;
        let data = source.read(index.offsets, end.checked_sub(index.offsets)?)?;
        Some(Self { data, count: index.count, size: index.size })
    }

    /// The numbers are offset, so that the most common ones are short.
    fn get(&self, n: f32) -> Option<&[u8]> {
        let shift = if self.count < 1240 { 107 } else if self.count < 33900 { 1131 } else { 32768 };
        let n = usize::try_from(n as i32 + shift).ok().filter(|&n| n < self.count)?;
        let base = (self.count + 1) * self.size - 1;
        let at = |n: usize| number(&self.data, n * self.size, self.size).map(|o| base + o);
        self.data.get(at(n)?..at(n + 1)?)
    }
}

/// Which group of settings each glyph belongs to.
enum Select {
    One,
    Each(Vec<u8>),
    /// Rows with the first glyph and the group, in two sizes.
    Ranges(Vec<u8>, bool),
}

impl Select {
    fn new(source: &Source, at: usize, glyphs: usize) -> Option<Self> {
        Some(match source.read(at, 1)?[0] {
            0 => Self::Each(source.read(at + 1, glyphs)?),
            3 => Self::Ranges(source.read(at + 3, 3 * number(&source.read(at + 1, 2)?, 0, 2)?)?, false),
            4 => Self::Ranges(source.read(at + 5, 6 * number(&source.read(at + 1, 4)?, 0, 4)?)?, true),
            _ => return None,
        })
    }

    fn group(&self, glyph: usize) -> usize {
        match self {
            Self::One => 0,
            Self::Each(groups) => groups.get(glyph).copied().unwrap_or(0).into(),
            Self::Ranges(rows, long) => {
                let (wide, row) = if *long { (4, 6) } else { (2, 3) };
                let (mut low, mut high) = (0, rows.len() / row);
                while low < high {
                    let middle = low + (high - low) / 2;
                    let first = number(rows, middle * row, wide).unwrap_or(0);
                    if first <= glyph { low = middle + 1 } else { high = middle }
                }
                low.checked_sub(1).and_then(|n| number(rows, n * row + wide, row - wide)).unwrap_or(0)
            }
        }
    }
}

type Operator = (u16, Vec<i64>);

/// Settings: numbers followed by what they mean.
fn settings(d: &[u8]) -> Vec<Operator> {
    let (mut done, mut stack, mut at) = (Vec::new(), Vec::new(), 0);
    while let Some(&b) = d.get(at) {
        at += 1;
        let next = |n: usize| i64::from(d.get(at + n).copied().unwrap_or(0));
        let (value, used) = match b {
            0..=27 => {
                let op = if b == 12 { 0xc00 | next(0) as u16 } else { b.into() };
                at += usize::from(b == 12);
                done.push((op, std::mem::take(&mut stack)));
                continue;
            }
            28 => (i64::from((next(0) << 8 | next(1)) as i16), 2),
            29 => (i64::from((next(0) << 24 | next(1) << 16 | next(2) << 8 | next(3)) as i32), 4),
            // Decimal numbers are not needed for anything here.
            30 => (0, d[at..].iter().position(|b| b & 15 == 15 || b >> 4 == 15).map_or(d.len(), |n| n + 1)),
            32..=246 => (i64::from(b) - 139, 0),
            247..=250 => ((i64::from(b) - 247) * 256 + next(0) + 108, 1),
            251..=254 => (-(i64::from(b) - 251) * 256 - next(0) - 108, 1),
            _ => continue,
        };
        at += used;
        if stack.len() < MAX_STACK {
            stack.push(value);
        }
    }
    done
}

fn setting(all: &[Operator], op: u16, n: usize) -> Option<usize> {
    usize::try_from(*all.iter().find(|o| o.0 == op)?.1.get(n)?).ok()
}

pub struct Cff {
    new: bool,
    glyphs: Index,
    global: Pieces,
    /// One list per group. Many groups share the same one.
    local: Vec<Rc<Pieces>>,
    select: Select,
    /// How many variations each number has in a variable font.
    regions: Vec<usize>,
}

impl Cff {
    pub fn new(source: &Source, at: usize) -> Option<Self> {
        let head = source.read(at, 5)?;
        let new = head[0] == 2;
        let start = at + usize::from(head[2]);
        let (top, global_at) = if new {
            let size = usize::from(u16_at(&head, 3)?);
            (source.read(start, size)?, start + size)
        } else {
            let (_, tops) = Index::new(source, start, false)?;
            let (top, strings) = Index::new(source, tops, false)?;
            (top.get(source, 0)?, Index::new(source, strings, false)?.1)
        };
        let top = settings(&top);
        let (glyphs, _) = Index::new(source, at + setting(&top, 17, 0)?, new)?;
        let private = |all: &[Operator]| {
            let (size, from) = (setting(all, 18, 0)?, at + setting(all, 18, 1)?);
            let subrs = setting(&settings(&source.read(from, size)?), 19, 0)?;
            Some(from + subrs)
        };
        let groups = match setting(&top, 0xc24, 0) {
            Some(from) => {
                let (list, _) = Index::new(source, at + from, new)?;
                (0..list.count.min(256)).map(|n| private(&settings(&list.get(source, n)?))).collect()
            }
            None => vec![private(&top)],
        };
        let mut local: Vec<Rc<Pieces>> = Vec::new();
        // The parts lie one after another, so together they are smaller than the file.
        let mut left = source.len();
        for (n, from) in groups.iter().enumerate() {
            let same = groups[..n].iter().position(|g| g == from).map(|k| local[k].clone());
            let read = || Rc::new(from.filter(|_| left > 0).and_then(|at| Pieces::new(source, at, new)).unwrap_or_default());
            let pieces = same.unwrap_or_else(read);
            left = left.saturating_sub(pieces.data.len());
            local.push(pieces);
        }
        let select = match setting(&top, 0xc25, 0) {
            Some(from) => Select::new(source, at + from, glyphs.count)?,
            None => Select::One,
        };
        let regions = setting(&top, 24, 0).filter(|_| new).and_then(|from| regions(source, at + from + 2)).unwrap_or_default();
        Some(Self { new, glyphs, global: Pieces::new(source, global_at, new)?, local, select, regions })
    }

    /// Draws the outline of the glyph with the pen. Nothing if it is broken.
    pub fn draw(&self, source: &Source, glyph: u16, pen: &mut Pen) -> Option<()> {
        let code = self.glyphs.get(source, glyph.into())?;
        let local = self.local.get(self.select.group(glyph.into()));
        let mut run = Run { cff: self, local: local.map(|l| &**l), pen, stack: Vec::new(), stems: 0, width: self.new, steps: 0, variant: 0 };
        run.code(&code, 0)?;
        pen.close();
        Some(())
    }
}

/// How many variations there are in each part of the table for variable fonts.
fn regions(source: &Source, at: usize) -> Option<Vec<usize>> {
    let count = usize::from(u16_at(&source.read(at + 6, 2)?, 0)?);
    let offsets = source.read(at + 8, 4 * count)?;
    (0..count).map(|n| Some(usize::from(u16_at(&source.read(at + u32_at(&offsets, 4 * n)? + 4, 2)?, 0)?))).collect()
}

struct Run<'a> {
    cff: &'a Cff,
    local: Option<&'a Pieces>,
    pen: &'a mut Pen,
    stack: Vec<f32>,
    stems: usize,
    /// The width of the glyph can come first, and in that case has already been removed.
    width: bool,
    steps: u32,
    variant: usize,
}

impl Run<'_> {
    /// Removes the width if there is one number too many.
    fn trim(&mut self, extra: bool) {
        if !self.width && extra && !self.stack.is_empty() {
            self.stack.remove(0);
        }
        self.width = true;
    }

    /// Returns whether the glyph has ended.
    fn code(&mut self, d: &[u8], depth: u32) -> Option<bool> {
        let mut at = 0;
        while let Some(&b) = d.get(at) {
            at += 1;
            self.steps += 1;
            if self.steps > MAX_STEPS || self.stack.len() > MAX_STACK {
                return None;
            }
            let next = |n: usize| d.get(at + n).map(|&b| i32::from(b));
            let (value, used) = match b {
                28 => ((next(0)? << 8 | next(1)?) as i16 as f32, 2),
                32..=246 => (f32::from(b) - 139.0, 0),
                247..=250 => (((i32::from(b) - 247) * 256 + next(0)? + 108) as f32, 1),
                251..=254 => ((-(i32::from(b) - 251) * 256 - next(0)? - 108) as f32, 1),
                255 => ((next(0)? << 24 | next(1)? << 16 | next(2)? << 8 | next(3)?) as f32 / 65536.0, 4),
                10 | 29 => {
                    let n = self.stack.pop()?;
                    let pieces = if b == 29 { &self.cff.global } else { self.local? };
                    if depth >= MAX_DEPTH {
                        return None;
                    }
                    if self.code(pieces.get(n)?, depth + 1)? {
                        return Some(true);
                    }
                    continue;
                }
                11 => return Some(false),
                14 => return Some(true),
                15 => {
                    self.variant = self.stack.pop()? as usize;
                    continue;
                }
                16 => {
                    // Only the default look: the differences for the variations are removed.
                    let count = self.stack.pop()? as usize;
                    let more = count.checked_mul(*self.cff.regions.get(self.variant)?)?;
                    self.stack.truncate(self.stack.len().checked_sub(more)?);
                    continue;
                }
                1 | 3 | 18 | 23 | 19 | 20 => {
                    self.trim(self.stack.len() % 2 == 1);
                    self.stems += self.stack.len() / 2;
                    self.stack.clear();
                    if matches!(b, 19 | 20) {
                        at += self.stems.div_ceil(8);
                    }
                    continue;
                }
                12 => {
                    let op = *d.get(at)?;
                    at += 1;
                    self.flex(op)?;
                    self.stack.clear();
                    continue;
                }
                _ => {
                    self.path(b)?;
                    self.stack.clear();
                    continue;
                }
            };
            at += used;
            self.stack.push(value);
        }
        // CFF2 has no explicit end.
        Some(false)
    }

    fn path(&mut self, op: u8) -> Option<()> {
        match op {
            21 => self.trim(self.stack.len() > 2),
            4 | 22 => self.trim(self.stack.len() > 1),
            _ => {}
        }
        let s = std::mem::take(&mut self.stack);
        let pen = &mut *self.pen;
        match op {
            21 => pen.step(*s.first()?, *s.get(1)?),
            22 => pen.step(*s.first()?, 0.0),
            4 => pen.step(0.0, *s.first()?),
            5 => s.chunks_exact(2).for_each(|p| pen.line(p[0], p[1])),
            6 | 7 => {
                for (n, &v) in s.iter().enumerate() {
                    if (n % 2 == 0) == (op == 6) { pen.line(v, 0.0) } else { pen.line(0.0, v) }
                }
            }
            8 | 24 => {
                let curves = s.chunks_exact(6);
                let rest = curves.remainder();
                curves.for_each(|c| pen.curve([c[0], c[1], c[2], c[3], c[4], c[5]]));
                if op == 24 && rest.len() >= 2 {
                    pen.line(rest[0], rest[1]);
                }
            }
            25 => {
                let lines = s.len().checked_sub(6)?;
                s[..lines].chunks_exact(2).for_each(|p| pen.line(p[0], p[1]));
                let c = &s[lines..];
                pen.curve([c[0], c[1], c[2], c[3], c[4], c[5]]);
            }
            26 | 27 => {
                let extra = s.len() % 4 == 1;
                let mut side = if extra { s[0] } else { 0.0 };
                for c in s[usize::from(extra)..].chunks_exact(4) {
                    if op == 26 { pen.curve([side, c[0], c[1], c[2], 0.0, c[3]]) } else { pen.curve([c[0], side, c[1], c[2], c[3], 0.0]) }
                    side = 0.0;
                }
            }
            30 | 31 => {
                let mut flat = op == 31;
                let count = s.len() / 4;
                for (n, c) in s.chunks_exact(4).enumerate() {
                    let last = if n + 1 == count && s.len() % 4 == 1 { s[s.len() - 1] } else { 0.0 };
                    if flat { pen.curve([c[0], 0.0, c[1], c[2], last, c[3]]) } else { pen.curve([0.0, c[0], c[1], c[2], c[3], last]) }
                    flat = !flat;
                }
            }
            // Unknown operators mean nothing.
            _ => {}
        }
        Some(())
    }

    /// Two curves that are almost a straight line.
    fn flex(&mut self, op: u8) -> Option<()> {
        let s = &self.stack;
        let need = match op {
            34 => 7,
            35 => 12,
            36 => 9,
            37 => 11,
            _ => return Some(()),
        };
        (s.len() >= need).then_some(())?;
        let [a, b] = match op {
            34 => [[s[0], 0.0, s[1], s[2], s[3], 0.0], [s[4], 0.0, s[5], -s[2], s[6], 0.0]],
            35 => [[s[0], s[1], s[2], s[3], s[4], s[5]], [s[6], s[7], s[8], s[9], s[10], s[11]]],
            36 => [[s[0], s[1], s[2], s[3], s[4], 0.0], [s[5], 0.0, s[6], s[7], s[8], -(s[1] + s[3] + s[7])]],
            _ => {
                let (dx, dy) = (s[0] + s[2] + s[4] + s[6] + s[8], s[1] + s[3] + s[5] + s[7] + s[9]);
                let (x, y) = if dx.abs() > dy.abs() { (s[10], -dy) } else { (-dx, s[10]) };
                [[s[0], s[1], s[2], s[3], s[4], s[5]], [s[6], s[7], s[8], s[9], x, y]]
            }
        };
        self.pen.curve(a);
        self.pen.curve(b);
        Some(())
    }
}
