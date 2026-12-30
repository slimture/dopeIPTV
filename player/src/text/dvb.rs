//! DVB subtitles (ETSI EN 300 743 V1.6.1): pictures in regions on a page.
//!
//! Objects that are character codes are skipped, because the character table is not in the
//! standard. So are the depth for 3D (0x15) and the colors for HDR (0x16);
//! the same colors then always exist as ordinary ones too.
use super::color::rgb;
use super::{Bitmap, Content, Cue, Event, Part, Rgba, SECOND};
use crate::demux::inflate;
use super::bits::Bits;
use std::collections::BTreeMap;

/// A page without a limit must still disappear if the broadcast is interrupted.
const LONGEST: i64 = 60 * SECOND;
/// All regions together, in pixels.
const MAX_PIXELS: usize = 16 << 20;
/// How many pixels a packet may draw.
const MAX_WORK: usize = 128 << 20;
/// Pictures in a region.
const MAX_OBJECTS: usize = 256;

struct Region {
    width: usize,
    height: usize,
    /// 2, 4 or 8 bits per pixel.
    depth: u32,
    clut: u8,
    pixels: Vec<u8>,
    objects: Vec<Placed>,
}

struct Placed {
    id: u16,
    x: usize,
    y: usize,
    /// Has been drawn since the region was created.
    drawn: bool,
}

struct Clut {
    two: [Rgba; 4],
    four: [Rgba; 16],
    eight: [Rgba; 256],
}

pub struct Dvb {
    /// The page with the text and the page with what is shared. If they are missing, the
    /// first page that comes applies.
    pages: Option<(u16, u16)>,
    first: Option<u16>,
    /// Width, height and where the window begins.
    display: (u32, u32),
    window: (i32, i32),
    /// The time of the current packet, and of the one that last said how big the area is.
    now: Option<i64>,
    sized: Option<i64>,
    timeout: i64,
    /// The regions being shown, with positions.
    shown: Vec<(u8, i32, i32)>,
    regions: BTreeMap<u8, Region>,
    cluts: BTreeMap<u8, Box<Clut>>,
    work: usize,
}

impl Dvb {
    pub fn new(pages: Option<(u16, u16)>) -> Self {
        Self {
            pages,
            first: None,
            display: (720, 576),
            window: (0, 0),
            now: None,
            sized: None,
            timeout: LONGEST,
            shown: Vec::new(),
            regions: BTreeMap::new(),
            cluts: BTreeMap::new(),
            work: 0,
        }
    }

    pub fn reset(&mut self) {
        *self = Self::new(self.pages);
    }

    pub fn decode(&mut self, data: &[u8], time: Option<i64>) -> Vec<Event> {
        // In TS there are two bytes before the segments. In Matroska they are missing.
        let mut rest = match data {
            [0x20, 0x00, rest @ ..] => rest,
            _ => data,
        };
        self.work = MAX_WORK;
        self.now = time;
        let mut changed = false;
        while let [0x0f, kind, page_a, page_b, size_a, size_b, after @ ..] = rest {
            let page = u16::from_be_bytes([*page_a, *page_b]);
            let size = usize::from(u16::from_be_bytes([*size_a, *size_b]));
            let Some((body, after)) = after.split_at_checked(size) else { break };
            rest = after;
            if self.wanted(page, *kind) {
                changed |= self.segment(*kind, body).is_some();
            }
        }
        match time {
            Some(time) if changed => vec![self.page(time)],
            _ => Vec::new(),
        }
    }

    fn wanted(&mut self, page: u16, kind: u8) -> bool {
        match self.pages {
            Some((composition, ancillary)) => page == composition || page == ancillary,
            None => {
                if kind == 0x10 && self.first.is_none() {
                    self.first = Some(page);
                }
                self.first.is_none_or(|p| p == page)
            }
        }
    }

    /// Gives nothing when the segment is too short, or does not change anything visible.
    fn segment(&mut self, kind: u8, d: &[u8]) -> Option<()> {
        match kind {
            0x10 => self.page_composition(d),
            0x11 => self.region_composition(d),
            0x12 => self.clut_definition(d),
            0x13 => self.object(d),
            0x14 => self.display_definition(d),
            _ => None,
        }
    }

    fn display_definition(&mut self, d: &[u8]) -> Option<()> {
        let (window, width, height) = (d.first()? & 8 != 0, word(d, 1)?, word(d, 3)?);
        let size = (u32::from(width.min(4095)) + 1, u32::from(height.min(4095)) + 1);
        let corner = if window { (i32::from(word(d, 5)?), i32::from(word(d, 9)?)) } else { (0, 0) };
        (self.display, self.window) = (size, corner);
        self.sized = self.now;
        Some(())
    }

    fn page_composition(&mut self, d: &[u8]) -> Option<()> {
        let [timeout, state, list @ ..] = d else { return None };
        self.timeout = match timeout {
            0 => LONGEST,
            t => i64::from(*t) * SECOND,
        };
        if state >> 2 & 3 == 2 {
            self.regions.clear();
            self.cluts.clear();
            // The size is sent with every page. If it is missing it is standard TV.
            if self.sized != self.now {
                (self.display, self.window) = ((720, 576), (0, 0));
            }
        }
        self.shown = list
            .chunks_exact(6)
            .map(|r| (r[0], i32::from(u16::from_be_bytes([r[2], r[3]])), i32::from(u16::from_be_bytes([r[4], r[5]]))))
            .collect();
        Some(())
    }

    fn region_composition(&mut self, d: &[u8]) -> Option<()> {
        let head = d.get(..10)?;
        let fill = head[1] & 8 != 0;
        let (width, height) = (usize::from(word(d, 2)?), usize::from(word(d, 4)?));
        let depth = match head[6] >> 2 & 7 {
            1 => 2,
            2 => 4,
            3 => 8,
            _ => return None,
        };
        let background = match depth {
            2 => head[9] >> 2 & 3,
            4 => head[9] >> 4,
            _ => head[8],
        };
        if width == 0 || height == 0 || width > 4096 || height > 4096 {
            return None;
        }
        let mut objects = Vec::new();
        let mut list = &d[10..];
        while let [a, b, c, e, f, g, rest @ ..] = list {
            let kind = c >> 6;
            list = if matches!(kind, 1 | 2) { rest.get(2..).unwrap_or(&[]) } else { rest };
            if kind == 0 && objects.len() < MAX_OBJECTS {
                let position = |high: u8, low: u8| usize::from(u16::from_be_bytes([high & 0x0f, low]));
                objects.push(Placed { id: word(&[*a, *b], 0)?, x: position(*c, *e), y: position(*f, *g), drawn: false });
            }
        }
        let same = self.regions.get(&head[0]).is_some_and(|r| (r.width, r.height, r.depth) == (width, height, depth));
        if !same {
            self.regions.remove(&head[0]);
            let used: usize = self.regions.values().map(|r| r.pixels.len()).sum();
            if used + width * height > MAX_PIXELS {
                return None;
            }
        }
        if !same || fill {
            self.spend(width * height)?;
        }
        let region = self.regions.entry(head[0]).or_insert_with(|| Region {
            width,
            height,
            depth,
            clut: 0,
            pixels: vec![background; width * height],
            objects: Vec::new(),
        });
        if same && fill {
            region.pixels.fill(background);
        }
        region.clut = head[7];
        for object in &mut objects {
            // The picture stays even if the list is sent once more.
            object.drawn = !fill && region.objects.iter().any(|o| o.drawn && o.id == object.id);
        }
        region.objects = objects;
        Some(())
    }

    fn spend(&mut self, pixels: usize) -> Option<()> {
        // When it runs out, it runs out for the whole packet.
        self.work = self.work.saturating_sub(pixels);
        (self.work > 0).then_some(())
    }

    fn clut_definition(&mut self, d: &[u8]) -> Option<()> {
        let [id, _, entries @ ..] = d else { return None };
        let mut entries = entries;
        // HD broadcasts use BT.601 here too, according to the standard.
        let clut = self.cluts.entry(*id).or_insert_with(|| Box::new(Clut::default()));
        while let [entry, flags, rest @ ..] = entries {
            let (y, cr, cb, t, rest) = match (flags & 1 != 0, rest) {
                (true, [y, cr, cb, t, rest @ ..]) => (*y, *cr, *cb, *t, rest),
                (false, [a, b, rest @ ..]) => (a & 0xfc, a << 6 | b >> 2 & 0x30, b << 2 & 0xf0, b << 6, rest),
                _ => break,
            };
            entries = rest;
            let color = if y == 0 { [0; 4] } else { rgb(y, cb, cr, 255 - t, false) };
            let entry = usize::from(*entry);
            if flags & 0x80 != 0 && entry < 4 {
                clut.two[entry] = color;
            }
            if flags & 0x40 != 0 && entry < 16 {
                clut.four[entry] = color;
            }
            if flags & 0x20 != 0 {
                clut.eight[entry] = color;
            }
        }
        Some(())
    }

    fn object(&mut self, d: &[u8]) -> Option<()> {
        let id = word(d, 0)?;
        let (method, keep_one) = (d.get(2)? >> 2 & 3, d[2] & 2 != 0);
        let d = &d[3..];
        let mut regions = std::mem::take(&mut self.regions);
        let mut drawn = None;
        for region in regions.values_mut() {
            let mut objects = std::mem::take(&mut region.objects);
            for object in objects.iter_mut().filter(|o| o.id == id) {
                if self.work == 0 {
                    break;
                }
                let done = match method {
                    0 => self.interlaced(d, keep_one, region, object),
                    2 => self.progressive(d, keep_one, region, object),
                    _ => None,
                };
                object.drawn |= done.is_some();
                drawn = drawn.or(done);
            }
            region.objects = objects;
        }
        self.regions = regions;
        drawn
    }

    fn interlaced(&mut self, d: &[u8], keep_one: bool, region: &mut Region, at: &Placed) -> Option<()> {
        let (top, bottom) = (usize::from(word(d, 0)?), usize::from(word(d, 2)?));
        let first = d.get(4..4 + top)?;
        let second = if bottom == 0 { first } else { d.get(4 + top..4 + top + bottom)? };
        for (n, field) in [first, second].into_iter().enumerate() {
            self.field(field, keep_one, region, at.x, at.y + n)?;
        }
        Some(())
    }

    fn field(&mut self, d: &[u8], keep_one: bool, region: &mut Region, left: usize, top: usize) -> Option<()> {
        let mut maps = Maps::default();
        let (mut x, mut y) = (left, top);
        let mut at = 0;
        while let Some(&kind) = d.get(at) {
            at += 1;
            match kind {
                0x10..=0x12 => {
                    let mut bits = Bits::new(&d[at..]);
                    let from = [2, 4, 8][usize::from(kind - 0x10)];
                    let mut used = 0;
                    while let Some((count, code)) = run(from, &mut bits) {
                        if bits.overrun() {
                            break;
                        }
                        used += 8; // Reading the code costs more than filling a few pixels.
                        let end = (x + count).min(region.width);
                        // A narrower region cannot show wider colors.
                        if y < region.height && x < end && from <= region.depth {
                            let color = maps.apply(from, region.depth, code);
                            used += end - x;
                            if !(keep_one && color == 1) {
                                region.pixels[y * region.width + x..][..end - x].fill(color);
                            }
                        }
                        x = x.saturating_add(count);
                    }
                    self.spend(used)?;
                    at += bits.bytes();
                }
                0x20 => {
                    let map = d.get(at..at + 2)?;
                    maps.two_four = [map[0] >> 4, map[0] & 15, map[1] >> 4, map[1] & 15];
                    at += 2;
                }
                0x21 => {
                    maps.two_eight = d.get(at..at + 4)?.try_into().ok()?;
                    at += 4;
                }
                0x22 => {
                    maps.four_eight = d.get(at..at + 16)?.try_into().ok()?;
                    at += 16;
                }
                0xf0 => {
                    x = left;
                    y += 2;
                }
                _ => {}
            }
        }
        Some(())
    }

    /// Packed as in PNG, with one filter per row.
    fn progressive(&mut self, d: &[u8], keep_one: bool, region: &mut Region, at: &Placed) -> Option<()> {
        let (width, height, length) = (word(d, 0)?, word(d, 2)?, word(d, 4)?);
        let (width, height) = (usize::from(width), usize::from(height));
        if width == 0 || width > 4096 || height > 4096 || region.depth != 8 {
            return None;
        }
        self.spend((width + 1) * height)?;
        let data = inflate::zlib(d.get(6..6 + usize::from(length))?, (width + 1) * height)?;
        let mut above = vec![0u8; width];
        for (n, line) in data.chunks_exact(width + 1).enumerate() {
            let mut row = line[1..].to_vec();
            for x in 0..width {
                let (a, b) = (if x > 0 { row[x - 1] } else { 0 }, above[x]);
                let c = if x > 0 { above[x - 1] } else { 0 };
                let guess = match line[0] {
                    0 => 0,
                    1 => a,
                    2 => b,
                    3 => ((u16::from(a) + u16::from(b)) / 2) as u8,
                    4 => paeth(a, b, c),
                    _ => return None,
                };
                row[x] = row[x].wrapping_add(guess);
            }
            let y = at.y + n;
            if y < region.height {
                let line = &mut region.pixels[y * region.width..][..region.width];
                for (to, &from) in line.iter_mut().skip(at.x).zip(&row) {
                    if !(keep_one && from == 1) {
                        *to = from;
                    }
                }
            }
            above = row;
        }
        Some(())
    }

    fn page(&self, start: i64) -> Event {
        let mut parts = Vec::new();
        for &(id, x, y) in &self.shown {
            let Some(region) = self.regions.get(&id) else { continue };
            // We came in halfway, or lost a part: better nothing than an empty box.
            if region.objects.iter().any(|o| !o.drawn) || parts.len() == usize::from(u8::MAX) {
                continue;
            }
            let clut = self.cluts.get(&region.clut);
            let palette = match (region.depth, clut) {
                (2, Some(c)) => c.two.to_vec(),
                (4, Some(c)) => c.four.to_vec(),
                (_, Some(c)) => c.eight.to_vec(),
                (2, None) => two().to_vec(),
                (4, None) => four().to_vec(),
                (_, None) => eight().to_vec(),
            };
            if region.pixels.iter().all(|&p| palette[usize::from(p)][3] == 0) {
                continue;
            }
            parts.push(Part {
                x: x + self.window.0,
                y: y + self.window.1,
                width: region.width as u32,
                height: region.height as u32,
                pixels: region.pixels.clone(),
                palette,
            });
        }
        if parts.is_empty() {
            return Event::Clear(start);
        }
        let content = Content::Bitmap(Bitmap { canvas: self.display, parts, forced: false });
        Event::Page(Cue { start, end: Some(start.saturating_add(self.timeout)), content })
    }
}

fn word(d: &[u8], at: usize) -> Option<u16> {
    Some(u16::from_be_bytes([*d.get(at)?, *d.get(at + 1)?]))
}

fn paeth(a: u8, b: u8, c: u8) -> u8 {
    let p = i32::from(a) + i32::from(b) - i32::from(c);
    *[a, b, c].iter().min_by_key(|&&v| (p - i32::from(v)).abs()).unwrap()
}

/// Number of pixels and color. Nothing at the end of the row.
fn run(bits: u32, b: &mut Bits) -> Option<(usize, u8)> {
    let code = b.take(bits) as u8;
    if code != 0 {
        return Some((1, code));
    }
    let long = |b: &mut Bits, count: u32, from: u32| {
        let length = b.take(count) + from;
        Some((length as usize, b.take(bits) as u8))
    };
    match bits {
        2 if b.flag() => long(b, 3, 3),
        2 if b.flag() => Some((1, 0)),
        2 => match b.take(2) {
            0 => None,
            1 => Some((2, 0)),
            2 => long(b, 4, 12),
            _ => long(b, 8, 29),
        },
        4 if !b.flag() => match b.take(3) {
            0 => None,
            n => Some((n as usize + 2, 0)),
        },
        4 if !b.flag() => long(b, 2, 4),
        4 => match b.take(2) {
            0 => Some((1, 0)),
            1 => Some((2, 0)),
            2 => long(b, 4, 9),
            _ => long(b, 8, 25),
        },
        _ if b.flag() => long(b, 7, 0),
        _ => match b.take(7) {
            0 => None,
            n => Some((n as usize, 0)),
        },
    }
}

/// Narrow colors in a region with more bits (10.4 to 10.6).
struct Maps {
    two_four: [u8; 4],
    two_eight: [u8; 4],
    four_eight: [u8; 16],
}

impl Default for Maps {
    fn default() -> Self {
        Self {
            two_four: [0, 7, 8, 15],
            two_eight: [0, 0x77, 0x88, 0xff],
            four_eight: std::array::from_fn(|n| n as u8 * 0x11),
        }
    }
}

impl Maps {
    fn apply(&self, from: u32, to: u32, code: u8) -> u8 {
        let n = usize::from(code);
        match (from, to) {
            (2, 4) => self.two_four[n],
            (2, 8) => self.two_eight[n],
            (4, 8) => self.four_eight[n],
            _ => code,
        }
    }
}

impl Default for Clut {
    fn default() -> Self {
        Self { two: two(), four: four(), eight: eight() }
    }
}

// The colors that apply until the broadcast replaces them (10.1 to 10.3).

fn two() -> [Rgba; 4] {
    [[0; 4], [255; 4], [0, 0, 0, 255], [128, 128, 128, 255]]
}

fn four() -> [Rgba; 16] {
    std::array::from_fn(|n| {
        let level = if n < 8 { 255 } else { 128 };
        let on = |bit: usize| if n & bit != 0 { level } else { 0 };
        if n == 0 { [0; 4] } else { [on(1), on(2), on(4), 255] }
    })
}

fn eight() -> [Rgba; 256] {
    std::array::from_fn(|n| {
        let bit = |b: usize| if n & b != 0 { 1.0 } else { 0.0 };
        let mix = |low: usize, high: usize, small: f64, base: f64| {
            ((small * bit(low) + 2.0 * small * bit(high) + base) * 255.0).round() as u8
        };
        let color = |small, base, alpha| {
            [mix(1, 0x10, small, base), mix(2, 0x20, small, base), mix(4, 0x40, small, base), alpha]
        };
        match n & 0x88 {
            0 if n == 0 => [0; 4],
            0 if n < 8 => [bit(1) as u8 * 255, bit(2) as u8 * 255, bit(4) as u8 * 255, 64],
            0 => color(1.0 / 3.0, 0.0, 255),
            0x08 => color(1.0 / 3.0, 0.0, 128),
            0x80 => color(1.0 / 6.0, 0.5, 255),
            _ => color(1.0 / 6.0, 0.0, 255),
        }
    })
}
