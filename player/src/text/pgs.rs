//! PGS, the picture subtitles on Blu-ray. The standard is not open. The layout is the
//! publicly known fields of the format, as they are stored in Matroska (`S_HDMV/PGS`):
//! segments with type and length, and a picture packed in runs of the same color.
use super::color::rgb;
use super::{Bitmap, Content, Cue, Event, Part, Rgba};
use std::collections::BTreeMap;

const MAX_PIXELS: usize = 16 << 20;
/// All packed pictures together.
const MAX_DATA: usize = 16 << 20;

struct Object {
    width: usize,
    height: usize,
    data: Vec<u8>,
    /// How much it will be.
    length: usize,
}

struct Placed {
    object: u16,
    x: i32,
    y: i32,
    forced: bool,
    /// Only this part: x, y, width and height.
    crop: Option<[usize; 4]>,
}

#[derive(Default)]
pub struct Pgs {
    size: (u32, u32),
    palette: u8,
    placed: Vec<Placed>,
    palettes: BTreeMap<u8, Vec<Rgba>>,
    objects: BTreeMap<u16, Object>,
    /// The object being filled right now.
    open: Option<u16>,
    /// A page has begun and is to be shown when it is complete.
    pending: Option<(i64, Option<i64>)>,
    /// Only what is marked as forced is shown.
    pub only_forced: bool,
}

impl Pgs {
    pub fn reset(&mut self) {
        *self = Self { only_forced: self.only_forced, ..Self::default() };
    }

    pub fn decode(&mut self, mut data: &[u8], start: i64, end: Option<i64>) -> Vec<Event> {
        let mut events = Vec::new();
        while let [kind, a, b, rest @ ..] = data {
            let size = usize::from(u16::from_be_bytes([*a, *b]));
            let Some((body, rest)) = rest.split_at_checked(size) else { break };
            data = rest;
            match kind {
                0x14 => self.palette_segment(body),
                0x15 => _ = self.object(body),
                0x16 => {
                    if self.composition(body).is_some() {
                        self.pending = Some((start, end));
                    }
                }
                0x80 => events.extend(self.show()),
                _ => {}
            }
        }
        // The end mark can be missing, but then it must be a whole picture.
        if self.pending.is_some() && data.is_empty() && self.whole() {
            events.extend(self.show());
        }
        events
    }

    fn palette_segment(&mut self, d: &[u8]) {
        let [id, _, entries @ ..] = d else { return };
        let hd = self.size.1 > 576;
        let palette = self.palettes.entry(*id).or_insert_with(|| vec![[0; 4]; 256]);
        for e in entries.chunks_exact(5) {
            palette[usize::from(e[0])] = rgb(e[1], e[3], e[2], e[4], hd);
        }
    }

    fn object(&mut self, d: &[u8]) -> Option<()> {
        let [a, b, _, flags, rest @ ..] = d else { return None };
        let mut rest = rest;
        let id = u16::from_be_bytes([*a, *b]);
        if flags & 0x80 != 0 {
            let head = rest.get(..7)?;
            let length = usize::from(head[0]) << 16 | usize::from(head[1]) << 8 | usize::from(head[2]);
            let side = |at| usize::from(u16::from_be_bytes([head[at], head[at + 1]]));
            let object =
                Object { width: side(3), height: side(5), data: Vec::new(), length: length.checked_sub(4)? };
            rest = &rest[7..];
            self.objects.insert(id, object);
            self.open = Some(id);
        }
        // A continuation without the beginning cannot be used.
        if self.open != Some(id) {
            return None;
        }
        let used: usize = self.objects.values().map(|o| o.data.len()).sum();
        if used + rest.len() > MAX_DATA {
            self.objects.remove(&id);
            return None;
        }
        self.objects.get_mut(&id)?.data.extend_from_slice(rest);
        if flags & 0x40 != 0 {
            self.open = None;
        }
        Some(())
    }

    fn composition(&mut self, d: &[u8]) -> Option<()> {
        let head = d.get(..11)?;
        let word = |at: usize| u16::from_be_bytes([d[at], d[at + 1]]);
        self.size = (word(0).into(), word(2).into());
        // Here everything starts over from the beginning.
        if head[7] & 0x80 != 0 {
            self.objects.clear();
            self.palettes.clear();
            self.open = None;
        }
        self.palette = head[9];
        self.placed.clear();
        let mut rest = &d[11..];
        for _ in 0..head[10] {
            let item = rest.get(..8)?;
            let word = |at: usize| u16::from_be_bytes([rest[at], rest[at + 1]]);
            let cropped = item[3] & 0x80 != 0;
            let crop = if cropped && rest.len() >= 16 {
                Some([word(8).into(), word(10).into(), word(12).into(), word(14).into()])
            } else {
                None
            };
            self.placed.push(Placed {
                object: word(0),
                x: word(4).into(),
                y: word(6).into(),
                forced: item[3] & 0x40 != 0,
                crop,
            });
            rest = rest.get(if cropped { 16 } else { 8 }..)?;
        }
        Some(())
    }

    fn whole(&self) -> bool {
        self.placed.iter().all(|p| self.objects.get(&p.object).is_some_and(|o| o.data.len() >= o.length))
    }

    fn show(&mut self) -> Option<Event> {
        let (start, end) = self.pending.take()?;
        let palette = self.palettes.get(&self.palette);
        let mut parts = Vec::new();
        let mut room = MAX_PIXELS;
        for placed in self.placed.iter().filter(|p| p.forced || !self.only_forced) {
            // Better nothing than half a picture or one with the wrong colors.
            let (Some(object), Some(palette)) = (self.objects.get(&placed.object), palette) else { continue };
            let size = object.width * object.height;
            if size == 0 || size > room || object.data.len() < object.length {
                continue;
            }
            room -= size;
            let mut pixels = unpack(object);
            let (mut width, mut height) = (object.width, object.height);
            if let Some([x, y, w, h]) = placed.crop {
                let (w, h) = (w.min(width.saturating_sub(x)), h.min(height.saturating_sub(y)));
                if w == 0 || h == 0 {
                    continue;
                }
                pixels = pixels.chunks_exact(width).skip(y).take(h).flat_map(|l| &l[x..x + w]).copied().collect();
                (width, height) = (w, h);
            }
            parts.push(Part {
                x: placed.x,
                y: placed.y,
                width: width as u32,
                height: height as u32,
                pixels,
                palette: palette.clone(),
            });
        }
        if parts.is_empty() {
            return Some(Event::Clear(start));
        }
        let forced = self.placed.iter().any(|p| p.forced);
        let content = Content::Bitmap(Bitmap { canvas: self.size, parts, forced });
        Some(Event::Page(Cue { start, end, content }))
    }
}

/// One byte is one pixel. After a zero comes a length, and sometimes a color.
fn unpack(object: &Object) -> Vec<u8> {
    let mut pixels = vec![0; object.width * object.height];
    let mut data = object.data.iter().copied();
    let (mut x, mut y) = (0, 0);
    while let Some(byte) = data.next() {
        let (count, color) = if byte != 0 {
            (1, byte)
        } else {
            let Some(length) = data.next() else { break };
            if length == 0 {
                (x, y) = (0, y + 1);
                if y >= object.height {
                    break;
                }
                continue;
            }
            let mut count = usize::from(length & 0x3f);
            if length & 0x40 != 0 {
                count = count << 8 | usize::from(data.next().unwrap_or(0));
            }
            (count, if length & 0x80 != 0 { data.next().unwrap_or(0) } else { 0 })
        };
        let end = (x + count).min(object.width);
        pixels[y * object.width..][x..end].fill(color);
        x = end;
    }
    pixels
}
