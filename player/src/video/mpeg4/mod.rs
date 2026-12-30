//! MPEG-4 part 2 (ISO 14496-2), Simple and Advanced Simple Profile: what Xvid and DivX make,
//! with B pictures, quarter pixels, motion for the whole picture and interlacing. Written from
//! the standard.
mod block;
mod header;
pub(super) mod motion;
mod picture;
mod sprite;
pub(super) mod tables;

use super::mpeg2::bits::Bits;
use super::vpx::Pace;
use super::{Colour, Picture, Pixels, Plane, VideoFormat};
use crate::demux::ColourInfo;
use header::{Layer, Vop};
use picture::{Distance, Moved, Work};
use std::collections::VecDeque;
use std::sync::Arc;

/// A picture that others build on.
#[derive(Clone)]
struct Reference {
    planes: Arc<[Plane; 3]>,
    moved: Arc<Vec<Moved>>,
    picture: Picture,
}

/// The pictures' own clock, in the stream's steps.
#[derive(Clone, Copy, Default)]
struct Clock {
    /// Whole seconds, at the latest picture that others build on and the one before.
    seconds: [i64; 2],
    /// The time of the latest such picture, and how far it was from the one before.
    last: i64,
    apart: i64,
    /// The length of a picture, when the stream does not say it.
    frame: i64,
}

pub struct Decoder {
    /// What the stream does not say about the colors, but the file does.
    pub described: Option<ColourInfo>,
    colour: Option<ColourInfo>,
    version: u32,
    layer: Option<Arc<Layer>>,
    clock: Clock,
    /// The second latest and the latest picture that others build on.
    references: [Option<Reference>; 2],
    /// The latest reference has not been shown yet. With its time in the stream's steps.
    held: Option<(Picture, i64)>,
    /// A picture that ended too early: the rest can be in the next packet.
    rest: Option<(Vec<u8>, Option<u64>)>,
    /// Two pictures have come in the same packet. Then an empty one holds the place afterwards.
    packed: bool,
    reorders: bool,
    damaged: bool,
    /// The time of the latest picture shown, in the file and in the stream.
    shown: Option<(u64, i64)>,
    pace: Pace,
    out: VecDeque<Arc<Picture>>,
}

/// Where the parts of a packet start and end, from the type onwards.
fn units(data: &[u8]) -> Vec<&[u8]> {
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
    let ends = starts.iter().skip(1).map(|s| s - 3).chain([data.len()]);
    starts.iter().zip(ends).map(|(&from, to)| &data[from..to.max(from + 1)]).collect()
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new(&[])
    }
}

impl Decoder {
    /// `private` is the track's description, when the file has one.
    pub fn new(private: &[u8]) -> Self {
        let mut this = Self {
            described: None, colour: None, version: 1, layer: None, clock: Clock::default(), references: [None, None], held: None, rest: None,
            packed: false, reorders: false, damaged: false, shown: None, pace: Pace::default(), out: VecDeque::new(),
        };
        this.push(private, None);
        this
    }

    /// Something was lost. Pictures are marked as damaged until the next I picture.
    pub fn discontinuity(&mut self) {
        self.rest = None;
        self.damaged = true;
    }

    /// A packet: usually a whole picture with what belongs to it.
    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        let (joined, mut pts) = match self.rest.take() {
            Some((rest, own)) if !data.starts_with(&[0, 0, 1]) && !data.is_empty() => ([&rest[..], data].concat(), own.or(pts)),
            Some((rest, own)) => {
                self.vop(&rest[4..], own, true);
                (data.to_vec(), pts)
            }
            None => (data.to_vec(), pts),
        };
        let units = units(&joined);
        let mut pictures = 0;
        for (n, unit) in units.iter().enumerate() {
            let body = &unit[1..];
            match unit[0] {
                0x20..=0x2f => self.start(Layer::parse(&mut Bits::new(body), self.version)),
                0xb5 => {
                    let (version, colour) = header::object(&mut Bits::new(body));
                    (self.version, self.colour) = (version, colour.or(self.colour));
                }
                0xb3 => {
                    let mut bits = Bits::new(body);
                    let (hours, minutes) = (bits.take(5), bits.take(6));
                    bits.skip(1);
                    self.clock.seconds[1] = i64::from(hours * 3600 + minutes * 60 + bits.take(6));
                }
                0xb6 => {
                    pictures += 1;
                    if pictures == 2 && body.first().is_some_and(|b| b >> 6 == 2) {
                        // The time applies to the one shown first, and that is this one.
                        self.packed = true;
                        pts = pts.or(self.held.as_mut().and_then(|h| h.0.pts.take()));
                    }
                    if !self.vop(body, pts, n + 1 < units.len()) {
                        self.rest = Some(([&[0, 0, 1, 0xb6], body].concat(), pts));
                    }
                    pts = None;
                }
                _ => {}
            }
        }
    }

    /// Nothing more is coming: hand out what is left.
    pub fn finish(&mut self) {
        if let Some((rest, pts)) = self.rest.take() {
            self.vop(&rest[4..], pts, true);
        }
        self.release();
    }

    pub fn next_picture(&mut self) -> Option<Arc<Picture>> {
        self.out.pop_front()
    }

    fn start(&mut self, layer: Option<Layer>) {
        // A broken description in the middle of the stream must not destroy the one in use.
        let Some(layer) = layer else { return };
        if let Some(old) = &self.layer {
            if **old == layer {
                return;
            }
            if old.mbs() != layer.mbs() {
                self.release();
                self.references = [None, None];
            }
        }
        self.layer = Some(Arc::new(layer));
    }

    /// False when the picture ended too early and more of it may come.
    fn vop(&mut self, body: &[u8], pts: Option<u64>, whole: bool) -> bool {
        let Some(layer) = self.layer.clone() else { return true };
        let mut bits = Bits::new(body);
        let Some(vop) = layer.vop(&mut bits) else {
            self.damaged = true;
            return true;
        };
        let is_b = vop.kind == header::Kind::B;
        if !vop.coded {
        self.repeat(&layer, &vop, pts);
            return true;
        }
        let (clock, time, distance) = self.clock.at(&layer, &vop);
        let [older, newer] = &self.references;
        if vop.kind != header::Kind::I && newer.is_none() || is_b && older.is_none() {
            // It builds on something from before the start. The clock runs anyway.
            self.clock = clock;
            return true;
        }
        let (columns, rows) = layer.mbs();
        let mut planes = match newer {
            Some(p) => (*p.planes).clone(),
            None => [(16, 16), (8, 128), (8, 128)]
                .map(|(size, value)| Plane { data: vec![value; columns * rows * size * size], stride: columns * size }),
        };
        let planes_of = |r: &'_ Option<Reference>| r.as_ref().map(|r| r.planes.clone());
        let sources = if is_b { [planes_of(older), planes_of(newer)] } else { [planes_of(newer), None] };
        let colocated = newer.as_ref().filter(|_| is_b).map(|r| r.moved.clone()).unwrap_or_default();
        let references = [sources[0].as_deref(), sources[1].as_deref()];
        let mut work = Work::new(&layer, &vop, &mut planes, references, &colocated, distance.unwrap_or(Distance::MIDDLE));
        work.decode(&mut bits);
        let missing = work.incomplete();
        let moved = std::mem::take(&mut work.moved);
        // A code that is cut off cannot be read, even if some bits are left.
        if missing && !whole && bits.position() + 64 > body.len() * 8 {
            return false;
        }
        self.clock = clock;
        if vop.kind == header::Kind::I {
            self.damaged = false;
        }
        let damaged = self.damaged || missing || is_b && distance.is_none();
        let planes = Arc::new(planes);
        let picture = Picture {
            format: self.format(&layer, pts),
            kind: match vop.kind {
                header::Kind::I => super::Kind::I,
                header::Kind::B => super::Kind::B,
                _ => super::Kind::P,
            },
            pixels: Pixels::Memory { owner: planes.clone(), at: (0, 0) },
            pts,
            progressive: !layer.interlaced,
            top_first: vop.top_first,
            repeat_first: false,
            damaged,
            dolby: None,
        };
        if is_b {
            self.reorders = true;
            self.show(picture, time);
            return true;
        }
        self.damaged = damaged; // The error carries over until the next I picture.
        self.refer(Reference { planes, moved: Arc::new(moved), picture }, time);
        true
    }

    /// The next picture that others build on. Now the previous one can be shown.
    fn refer(&mut self, new: Reference, time: i64) {
        self.release();
        self.held = Some((new.picture.clone(), time));
        self.references.swap(0, 1);
        self.references[1] = Some(new);
        if !self.reorders && self.layer.as_ref().is_some_and(|l| l.low_delay) {
            self.release();
        }
    }

    /// A picture without content: the previous one once more, or just a place in the file.
    fn repeat(&mut self, layer: &Layer, vop: &Vop, pts: Option<u64>) {
        if self.packed {
            if let Some(held) = &mut self.held {
                held.0.pts = held.0.pts.or(pts);
            }
            return;
        }
        let (clock, time, _) = self.clock.at(layer, vop);
        let Some(last) = self.references[1].clone() else { return };
        let picture = Picture { pts, ..last.picture };
        if vop.kind == header::Kind::B {
            return self.show(picture, time);
        }
        self.clock = clock;
        let still = vec![Moved::STILL; last.moved.len()];
        self.refer(Reference { picture, moved: Arc::new(still), ..last }, time);
    }

    fn format(&mut self, layer: &Layer, pts: Option<u64>) -> VideoFormat {
        let own = self.colour.map(|c| c.or(self.described)).or(self.described);
        let paced = self.pace.of(pts);
        // The clock may run at any pace: only reasonable numbers count.
        let told = layer.step.map(|step| (layer.resolution, step)).filter(|r| (5 * r.1..=120 * r.1).contains(&r.0));
        VideoFormat {
            width: layer.width,
            height: layer.height,
            aspect: layer.shape(),
            rate: told.unwrap_or(paced),
            progressive: !layer.interlaced,
            colour: own.map_or(Colour::default(), |c| Colour::new(c, 0)),
            ..VideoFormat::default()
        }
    }

    /// Shows the latest reference, if it is not already shown.
    fn release(&mut self) {
        if let Some((picture, time)) = self.held.take() {
            self.show(picture, time);
        }
    }

    fn show(&mut self, mut picture: Picture, time: i64) {
        if picture.pts.is_none() && let (Some((pts, from)), Some(layer)) = (self.shown, &self.layer) {
            let after = (time - from).clamp(0, 10 * i64::from(layer.resolution));
            picture.pts = Some(pts + after as u64 * 90_000 / u64::from(layer.resolution));
        }
        if let Some(pts) = picture.pts {
            self.shown = Some((pts, time));
        }
        self.out.push_back(Arc::new(picture));
    }
}

impl Distance {
    /// When the times are broken: halfway between.
    const MIDDLE: Self = Self { whole: (2, 1), fields: (4, 2) };
}

impl Clock {
    /// The clock after the picture, the picture's time, and for a B picture how far it is from the
    /// others. None when it is not between them.
    fn at(mut self, layer: &Layer, vop: &Vop) -> (Self, i64, Option<Distance>) {
        let place = |seconds: i64| seconds * i64::from(layer.resolution) + i64::from(vop.steps);
        if vop.kind != header::Kind::B {
            self.seconds = [self.seconds[1], self.seconds[1] + i64::from(vop.seconds)];
            let time = place(self.seconds[1]);
            (self.apart, self.last) = (time - self.last, time);
            return (self, time, None);
        }
        let time = place(self.seconds[0] + i64::from(vop.seconds));
        let before = self.last - self.apart;
        let whole = (self.apart, time - before);
        if whole.1 <= 0 || whole.1 >= whole.0 {
            return (self, time, None);
        }
        if self.frame == 0 {
            self.frame = layer.step.map_or(whole.1, i64::from);
        }
        // Counted in frames, and two fields in each.
        let frames = |time: i64| (time + self.frame / 2).div_euclid(self.frame);
        let fields = (2 * (frames(self.last) - frames(before)), 2 * (frames(time) - frames(before)));
        let fields = if fields.1 > 1 && fields.0 > fields.1 { fields } else { Distance::MIDDLE.fields };
        (self, time, Some(Distance { whole, fields }))
    }
}
/// Can the header among the parts be decoded? None when there is none there.
pub(super) fn is_known<'a>(units: impl Iterator<Item = &'a [u8]>) -> Option<bool> {
    let mut version = 1;
    for unit in units.filter(|u| !u.is_empty()) {
        match unit[0] {
            0xb5 => version = header::object(&mut Bits::new(&unit[1..])).0,
            0x20..=0x2f => return Some(Layer::parse(&mut Bits::new(&unit[1..]), version).is_some()),
            0xb6 => break,
            _ => {}
        }
    }
    None
}

