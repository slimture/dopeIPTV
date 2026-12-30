//! VC-1 (SMPTE ST 421:2013), that is Windows Media Video 9 and the video some
//! Blu-rays have. Written from the standard, which SMPTE publishes freely.
mod block;
mod fields;
mod filter;
mod frame;
mod header;
pub(super) mod motion;
pub(super) mod tables;
#[cfg(test)]
mod tests;
pub(super) mod vlc;
mod woven;

use super::mpeg2::bits::Bits;
use super::vpx::Pace;
use super::{Colour, Picture, Pixels, Plain, Plane, VideoFormat};
use crate::demux::windows::sized;
use crate::demux::{ColourInfo, Packet};
use frame::{Moved, Work};
use header::{Head, Kind, Mode, Sequence};
use std::borrow::Cow;
use std::collections::VecDeque;
use std::sync::Arc;

/// The units in Advanced, after the start code (annex E).
const SLICE: u8 = 0x0b;
const FIELD: u8 = 0x0c;
const FRAME: u8 = 0x0d;
const ENTRY: u8 = 0x0e;
const SEQUENCE: u8 = 0x0f;

/// A picture that others refer to, as the decoder has it.
#[derive(Clone)]
struct Reference {
    planes: Arc<[Plane; 3]>,
    moved: Arc<Vec<Moved>>,
    /// The values are compressed to half the scale.
    reduced: bool,
    woven: bool,
    /// This many pictures before it was the one it referred to.
    distance: u32,
    picture: Picture,
}

pub struct Decoder {
    described: Option<ColourInfo>,
    sequence: Option<Arc<Sequence>>,
    /// The older and the newer.
    references: [Option<Reference>; 2],
    held: Option<Picture>,
    rounding: i32,
    damaged: bool,
    pace: Pace,
    out: VecDeque<Arc<Picture>>,
}

/// The units in a packet, with what protects the start codes removed. If there are no
/// start codes, everything is one picture.
fn units(data: &[u8]) -> Vec<(u8, Cow<'_, [u8]>)> {
    let mut starts = Vec::new();
    let mut at = 0;
    while at + 3 < data.len() {
        match data[at + 2] {
            0 => at += 1,
            1 if data[at] == 0 && data[at + 1] == 0 => {
                starts.push(at + 3);
                at += 4;
            }
            _ => at += 3,
        }
    }
    if starts.is_empty() {
        return if data.is_empty() { Vec::new() } else { vec![(FRAME, Cow::Borrowed(data))] };
    }
    let ends = starts.iter().skip(1).map(|s| s - 3).chain([data.len()]);
    // Windows Media does not give the picture's own start code, only those of the slices.
    let untold = Some(&data[..starts[0] - 3]).filter(|head| head.iter().any(|&b| b != 0)).map(|head| (FRAME, plain(head)));
    let told = starts.iter().zip(ends).map(|(&from, to)| (data[from], plain(&data[from + 1..to.max(from + 1)])));
    untold.into_iter().chain(told).collect()
}

/// Annex E: a three after two zeros is not included.
fn plain(data: &[u8]) -> Cow<'_, [u8]> {
    let guard = |at: usize| data[at] == 3 && data[at - 2..at] == [0, 0] && data.get(at + 1).is_none_or(|&b| b < 4);
    if !(2..data.len()).any(guard) {
        return Cow::Borrowed(data);
    }
    let mut out = Vec::with_capacity(data.len());
    let mut zeros = 0;
    for (at, &b) in data.iter().enumerate() {
        if b == 3 && zeros >= 2 && data.get(at + 1).is_none_or(|&b| b < 4) {
            zeros = 0;
            continue;
        }
        zeros = if b == 0 { zeros + 1 } else { 0 };
        out.push(b);
    }
    Cow::Owned(out)
}

fn described(private: &[u8]) -> Option<Sequence> {
    let (width, height, rest) = sized(private)?;
    // With start codes it is Advanced, whatever it begins with.
    if rest.windows(4).any(|w| w == [0, 0, 1, SEQUENCE]) {
        return None;
    }
    Sequence::windows(width, height, rest)
}

/// The picture's type: zero is self-contained, one refers to an earlier picture and two also to a later one.
pub(crate) fn kind(private: &[u8], data: &[u8]) -> Option<u8> {
    let sort = |kind| Some(match kind {
        Kind::I => 0,
        Kind::P | Kind::Skipped => 1,
        Kind::B | Kind::BI => 2,
    });
    if let Some(sequence) = described(private) {
        return if data.len() < 2 { Some(1) } else { sort(Head::kind(&sequence, &mut Bits::new(data))?) };
    }
    let mut sequence = None;
    let told = sized(private).map_or(&[][..], |(_, _, rest)| rest);
    for (code, body) in units(told).into_iter().filter(|u| u.0 == SEQUENCE).chain(units(data)) {
        match code {
            SEQUENCE => sequence = Sequence::parse(&mut Bits::new(&body)).or(sequence),
            FRAME => return sort(Head::kind(sequence.as_ref()?, &mut Bits::new(&body))?),
            _ => {}
        }
    }
    None
}

impl Decoder {
    pub fn new(private: &[u8]) -> Self {
        let mut this = Self {
            described: None, sequence: None, references: [None, None], held: None, rounding: 1, damaged: false, pace: Pace::default(), out: VecDeque::new(),
        };
        match described(private) {
            Some(sequence) => this.sequence = Some(Arc::new(sequence)),
            None => {
                let told = sized(private).map_or(&[][..], |(_, _, rest)| rest);
                for (code, body) in units(told).iter().filter(|u| u.0 == SEQUENCE || u.0 == ENTRY) {
                    this.about(*code, body);
                }
            }
        }
        this
    }

    /// The sequence or an entry point.
    fn about(&mut self, code: u8, body: &[u8]) {
        let bits = &mut Bits::new(body);
        let mut new = if code == SEQUENCE {
            let Some(new) = Sequence::parse(bits) else { return };
            new
        } else {
            let Some(old) = &self.sequence else { return };
            let mut new = (**old).clone();
            if !new.enter(bits) {
                return;
            }
            new
        };
        if let Some(old) = &self.sequence {
            if **old == new {
                return;
            }
            if code == SEQUENCE && old.like(&new) {
                // The same sequence once more: the entry point that follows says the rest.
                new = (**old).clone();
            }
            if old.mbs() != new.mbs() && new.entered {
                self.release();
                self.references = [None, None];
            }
        }
        self.sequence = Some(Arc::new(new));
    }

    /// A whole picture, with the slices it is divided into.
    fn picture(&mut self, sequence: &Arc<Sequence>, parts: &[(u8, Cow<[u8]>)], pts: Option<u64>) {
        let body = &parts[0].1;
        if !sequence.advanced && body.len() < 2 {
            return self.repeat(pts);
        }
        let bits = &mut Bits::new(body);
        let head = if sequence.advanced { Head::advanced(sequence, bits) } else { Head::windows(sequence, bits) };
        let Some(mut head) = head else {
            self.damaged = true;
            return;
        };
        if head.kind == Kind::Skipped {
            return self.repeat(pts);
        }
        if !sequence.advanced {
            self.rounding = match head.kind {
                Kind::I | Kind::BI => 1,
                Kind::P => 1 - self.rounding,
                _ => self.rounding,
            };
            head.rounding = self.rounding;
        }
        let ((width, height), mbs) = Head::size(sequence, head.small);
        // Two fields always have equally many macroblock rows each.
        let high = if sequence.interlaced { 2 * sequence.field_mbs().1 } else { mbs.1 };
        let is_b = matches!(head.kind, Kind::B | Kind::BI);
        let parted = head.mode == Mode::Fields;
        let needs = match if parted { head.pair[0] } else { head.kind } {
            Kind::B => 2,
            Kind::P => 1,
            _ => 0,
        };
        let fits = |r: &&Reference| r.planes[1].stride == mbs.0 * 8 && r.planes[1].data.len() == mbs.0 * high * 64;
        if self.references.iter().rev().take(needs).any(|r| r.as_ref().filter(fits).is_none()) {
            // It refers to something from before the beginning.
            return;
        }
        // The picture it refers to may need to be converted first.
        if let Some(back) = self.references[2 - needs.max(1)].as_mut().filter(|_| needs > 0) {
            if back.reduced != head.reduced {
                let table = std::array::from_fn(|v| if head.reduced { ((v as i32 - 128) >> 1) + 128 } else { doubled(v) } as u8);
                back.planes = Arc::new([0, 1, 2].map(|n| mapped(&back.planes[n], &table)));
                back.reduced = head.reduced;
            }
            fade(&mut back.planes, head.fade);
        }
        let mut planes = match self.references[1].as_ref().filter(fits) {
            Some(r) => (*r.planes).clone(),
            None => [(16, 16), (8, 128), (8, 128)].map(|(size, value)| Plane { data: vec![value; mbs.0 * high * size * size], stride: mbs.0 * size }),
        };
        let size = if sequence.advanced { (width, height) } else { (16 * mbs.0, 16 * mbs.1) };
        // What is shown, and what other pictures refer to when that is something else.
        let mut kept = None;
        let (moved, missing) = if parted {
            let (moved, missing, new) = self.fields(sequence, &head, parts, &mut planes, size);
            kept = new;
            (moved, missing)
        } else {
            let sources: [Option<Reference>; 2] = match head.kind {
                Kind::B => self.references.clone(),
                Kind::P => [self.references[1].clone(), None],
                _ => [None, None],
            };
            let from = [&sources[0], &sources[1]].map(|r| r.as_ref().map(|r| frame::Reference { planes: &r.planes, size, woven: r.woven }));
            let still = Vec::new();
            let colocated = sources[1].as_ref().map_or(&still, |r| &r.moved);
            let work = Work::new(sequence, &head, mbs, &mut planes, from, colocated);
            slices(work, bits.clone(), &parts[1..], 0, |bits| Head::advanced(sequence, bits).is_some())
        };
        if head.kind == Kind::I {
            self.damaged = false;
        }
        let damaged = self.damaged || missing;
        let planes = Arc::new(planes);
        let picture = Picture {
            format: self.format(sequence, &head, (width, height), pts),
            kind: match head.kind {
                Kind::I => super::Kind::I,
                Kind::P => super::Kind::P,
                _ => super::Kind::B,
            },
            pixels: Pixels::Memory { owner: shown(sequence, &head, &planes), at: (0, 0) },
            pts,
            progressive: head.mode == Mode::Progressive,
            top_first: head.top_first,
            repeat_first: head.repeat_first,
            damaged,
            dolby: None,
        };
        if is_b {
            self.out.push_back(Arc::new(picture));
            return;
        }
        self.damaged = damaged; // The error carries over until the next I picture.
        let woven = head.mode != Mode::Progressive;
        let planes = kept.map_or(planes, Arc::new);
        self.refer(Reference { planes, moved: Arc::new(moved), reduced: head.reduced, woven, distance: head.distance, picture });
        if !sequence.b_frames {
            self.release();
        }
    }

    /// The two fields of a picture. Returns the motion, whether something is missing, and the picture
    /// others are to refer to when it is not the one shown.
    fn fields(
        &mut self, sequence: &Arc<Sequence>, head: &Head, parts: &[(u8, Cow<[u8]>)], planes: &mut [Plane; 3], size: (usize, usize),
    ) -> (Vec<Moved>, bool, Option<[Plane; 3]>) {
        let mbs = sequence.field_mbs();
        let mut moved = vec![Moved::default(); mbs.0 * mbs.1];
        let mut kept: Option<[Plane; 3]> = None;
        let half = parts.iter().position(|p| p.0 == FIELD).unwrap_or(parts.len());
        for (second, parts) in [(false, &parts[..half]), (true, &parts[half..])] {
            let Some((_, body)) = parts.first() else { return (moved, true, kept) };
            let bits = &mut Bits::new(body);
            if !second && Head::advanced(sequence, bits).is_none() {
                return (moved, true, kept);
            }
            let Some(field) = head.field(sequence, bits, second) else { return (moved, true, kept) };
            let odd = usize::from(field.odd);
            // The lines of this parity are fetched from the previous picture, and the others from
            // the first field.
            let mut fades = field.fade;
            if second && let Some(told) = fades[1 - odd].take() {
                let changed = kept.get_or_insert_with(|| planes.clone());
                dim(changed, 1 - odd, told);
            }
            if let Some(back) = self.references[1].as_mut().filter(|_| field.kind == Kind::P) {
                fade(&mut back.planes, fades);
            }
            let sources: [Option<&Reference>; 2] = match field.kind {
                Kind::B => [self.references[0].as_ref(), self.references[1].as_ref()],
                Kind::P => [self.references[1].as_ref(), None],
                _ => [None, None],
            };
            let from = sources.map(|r| r.map(|r| frame::Reference { planes: &r.planes, size, woven: r.woven }));
            let none = Vec::new();
            let colocated = sources[1].map_or(&none, |r| &r.moved);
            let mut lines: [Plane; 3] = std::array::from_fn(|n| {
                let plane = &planes[n];
                Plane { data: plane.data.chunks_exact(plane.stride).skip(odd).step_by(2).flatten().copied().collect(), stride: plane.stride }
            });
            let mut work = Work::new(sequence, &field, mbs, &mut lines, from, colocated);
            work.own = second.then(|| frame::Reference { planes: kept.as_ref().unwrap_or(planes), size, woven: true });
            work.apart = if field.kind == Kind::B {
                let distance = sources[1].map_or(0, |r| r.distance as i32);
                let before = (frame::part(field.fraction) * distance) >> 8;
                [before, (distance - before - 1).max(0)].map(|d| d as usize)
            } else {
                [field.distance as usize; 2]
            };
            let from = if second { mbs.1 } else { 0 };
            let again = |bits: &mut Bits| Head::advanced(sequence, bits).is_some_and(|h| h.field(sequence, bits, second).is_some());
            let (told, missing) = slices(work, bits.clone(), &parts[1..], from, again);
            for (to, from) in moved.iter_mut().zip(told) {
                (to.vectors[odd], to.crossed[odd]) = (from.vectors[odd], from.crossed[odd]);
            }
            for planes in std::iter::once(&mut *planes).chain(kept.as_mut()) {
                for (plane, lines) in planes.iter_mut().zip(&lines) {
                    let stride = plane.stride;
                    let to = plane.data.chunks_exact_mut(stride).skip(odd).step_by(2);
                    to.zip(lines.data.chunks_exact(stride)).for_each(|(to, from)| to.copy_from_slice(from));
                }
            }
            if missing {
                return (moved, true, kept);
            }
        }
        (moved, false, kept)
    }

    /// The next picture that others refer to. Now the previous one can be shown.
    fn refer(&mut self, new: Reference) {
        self.release();
        self.held = Some(new.picture.clone());
        self.references.swap(0, 1);
        self.references[1] = Some(new);
    }

    /// The previous picture once more.
    fn repeat(&mut self, pts: Option<u64>) {
        let Some(last) = self.references[1].clone() else { return };
        self.refer(Reference { moved: Arc::default(), picture: Picture { pts, ..last.picture }, ..last });
        if self.sequence.as_ref().is_some_and(|s| !s.b_frames) {
            self.release();
        }
    }

    fn release(&mut self) {
        self.out.extend(self.held.take().map(Arc::new));
    }

    fn format(&mut self, sequence: &Sequence, head: &Head, (width, height): (usize, usize), pts: Option<u64>) -> VideoFormat {
        let colour = sequence.colour.map(|c| c.or(self.described)).or(self.described);
        let paced = self.pace.of(pts);
        let (w, h) = (sequence.width as u32, sequence.height as u32);
        let aspect = match sequence.aspect {
            Some((x, y)) if x != y => (w * x, h * y),
            _ if head.small != (false, false) => (w, h),
            _ => (0, 0),
        };
        VideoFormat {
            width,
            height,
            aspect,
            rate: sequence.rate.unwrap_or(paced),
            progressive: !sequence.interlaced,
            colour: colour.map_or(Colour::default(), |c| Colour::new(c, 0)),
            ..VideoFormat::default()
        }
    }
}

/// All slices of a picture or a field. `from` is the number of the first row,
/// and `again` reads past a repeated header.
fn slices(mut work: Work, first: Bits, parts: &[(u8, Cow<[u8]>)], from: usize, again: impl Fn(&mut Bits) -> bool) -> (Vec<Moved>, bool) {
    let high = work.mbs.1;
    let mut slices = vec![(0, first)];
    for (_, body) in parts.iter().filter(|p| p.0 == SLICE) {
        let mut bits = Bits::new(body);
        let row = (bits.take(9) as usize).wrapping_sub(from);
        if bits.flag() && !again(&mut bits) {
            continue;
        }
        if row < high && slices.last().is_some_and(|s| s.0 < row) {
            slices.push((row, bits));
        }
    }
    let ends: Vec<_> = slices.iter().skip(1).map(|s| s.0).chain([high]).collect();
    for ((from, bits), to) in slices.iter_mut().zip(ends) {
        work.slice(bits, *from, to);
    }
    let missing = !work.complete();
    (work.finish(), missing)
}

/// Converts the luma in the even and the odd lines.
fn fade(planes: &mut Arc<[Plane; 3]>, told: [Option<(u32, u32)>; 2]) {
    if told == [None, None] {
        return;
    }
    let mut new = (**planes).clone();
    for (odd, told) in told.into_iter().enumerate().filter_map(|(odd, told)| Some((odd, told?))) {
        dim(&mut new, odd, told);
    }
    *planes = Arc::new(new);
}

fn dim(planes: &mut [Plane; 3], odd: usize, told: (u32, u32)) {
    let (light, colour) = faded(told);
    for (n, plane) in planes.iter_mut().enumerate() {
        let table = if n == 0 { &light } else { &colour };
        plane.data.chunks_exact_mut(plane.stride).skip(odd).step_by(2).flatten().for_each(|v| *v = table[usize::from(*v)]);
    }
}

fn doubled(v: usize) -> i32 {
    ((v as i32 - 128) * 2 + 128).clamp(0, 255)
}

fn mapped(plane: &Plane, table: &[u8; 256]) -> Plane {
    Plane { data: plane.data.iter().map(|&v| table[usize::from(v)]).collect(), stride: plane.stride }
}

/// The picture as it is to be shown, when it is compressed.
fn shown(sequence: &Sequence, head: &Head, planes: &Arc<[Plane; 3]>) -> Arc<[Plane; 3]> {
    if !head.reduced && sequence.range == [None, None] {
        return planes.clone();
    }
    Arc::new(std::array::from_fn(|n| {
        let range = sequence.range[usize::from(n > 0)];
        let table = std::array::from_fn(|v| match range {
            _ if head.reduced => doubled(v),
            Some(range) => ((((v as i32 - 128) * (range as i32 + 9) + 4) >> 3) + 128).clamp(0, 255),
            None => v as i32,
        } as u8);
        mapped(&planes[n], &table)
    }))
}

/// 8.3.8: the light has changed between the pictures. One table for the luma and one for the chroma.
fn faded((scale, shift): (u32, u32)) -> ([u8; 256], [u8; 256]) {
    let (scale, shift) = (scale as i32, shift as i32);
    let (by, more) = if scale == 0 {
        (-64, (255 - 2 * shift) * 64 + if shift > 31 { 128 * 64 } else { 0 })
    } else {
        (scale + 32, if shift > 31 { shift - 64 } else { shift } * 64)
    };
    let table = |from: i32, more: i32| std::array::from_fn(|v| ((by * (v as i32 - from) + more + 32) >> 6).clamp(0, 255) as u8);
    (table(0, more), table(128, 128 * 64))
}

impl Plain for Decoder {
    fn describe(&mut self, colour: Option<ColourInfo>) {
        self.described = colour;
    }

    fn push(&mut self, packet: &Packet) {
        if packet.discontinuity {
            self.damaged = true;
        }
        if let Some(sequence) = self.sequence.clone().filter(|s| !s.advanced) {
            return self.picture(&sequence, &[(FRAME, Cow::Borrowed(&packet.data))], packet.pts);
        }
        let units = units(&packet.data);
        let mut pts = packet.pts;
        let mut at = 0;
        while at < units.len() {
            let count = 1 + units[at + 1..].iter().take_while(|u| matches!(u.0, SLICE | FIELD)).count();
            match units[at].0 {
                SEQUENCE | ENTRY => self.about(units[at].0, &units[at].1),
                FRAME => {
                    if let Some(sequence) = self.sequence.clone().filter(|s| s.entered) {
                        self.picture(&sequence, &units[at..at + count], pts.take());
                    }
                }
                _ => {}
            }
            at += count;
        }
    }

    fn finish(&mut self) {
        self.release();
    }

    fn next_picture(&mut self) -> Option<Arc<Picture>> {
        self.out.pop_front()
    }
}
