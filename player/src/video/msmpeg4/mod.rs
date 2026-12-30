//! Microsoft's MPEG-4 before the standard: version 3 (DivX 3, "DIV3" and "MP43"), version 2
//! ("MP42") and 1 ("MPG4"), and Windows Media Video 7 and 8 ("WMV1" and "WMV2"). Builds on the
//! same tables for coefficients and DC as VC-1, and on MPEG-4 for the rest.
mod edges;
mod eight;
mod picture;
mod tables;
mod x8;

use super::mpeg2::bits::Bits;
use super::mpeg2::tables::zigzag;
use super::mpeg4::motion::Vector;
use super::mpeg4::tables as mpeg4;
use super::vc1::tables::DC;
use super::vc1::vlc::{TABLES as SHARED, Vlc};
use super::vpx::Pace;
use super::{budget, Colour, Kind, Picture, Pixels, Plain, Plane, VideoFormat};
use crate::demux::windows::sized;
use crate::demux::{Codec, ColourInfo, Packet};
use eight::{Film, Moving};
use picture::Work;
use std::collections::VecDeque;
use std::sync::{Arc, LazyLock};

static TABLES: LazyLock<Tables> = LazyLock::new(Tables::new);

struct Tables {
    macroblocks: Vlc,
    vectors: [Vlc; 2],
    scan: [u8; 64],
    ways: Vlc,
    /// In version 2: the size of the DC and the macroblock types.
    sizes: [Vlc; 2],
    still: Vlc,
    sorts: Vlc,
    /// The same in version 1.
    first: [Vlc; 2],
}

/// The code words when only the lengths are known and they are in order.
fn ordered(lengths: impl Iterator<Item = u8>) -> Vlc {
    let mut at = 0u32;
    let codes: Vec<_> = lengths
        .map(|length| {
            let code = at >> (24 - length);
            at += 1 << (24 - length);
            (code, length)
        })
        .collect();
    Vlc::new(&codes)
}

impl Tables {
    fn new() -> Self {
        Self {
            macroblocks: ordered(tables::MACROBLOCKS.iter().map(|m| m.0)),
            vectors: tables::VECTORS.each_ref().map(|t| ordered(t.iter().map(|v| v.0))),
            scan: zigzag(),
            ways: Vlc::text("0 10 110 111"),
            // As in MPEG-4, with every bit inverted.
            sizes: [&mpeg4::DC_LUMA, &mpeg4::DC_CHROMA].map(|codes| {
                let turned = |code: &str| code.bytes().map(|b| if b == b'0' { '1' } else { '0' }).chain([' ']).collect::<String>();
                Vlc::text(&codes.iter().map(|code| turned(code)).collect::<String>())
            }),
            still: Vlc::text(tables::STILL),
            sorts: Vlc::text(tables::SORTS),
            first: [tables::FIRST_STILL, tables::FIRST_SORTS].map(Vlc::text),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Version {
    One,
    Two,
    Three,
    /// WMV7.
    Seven,
    /// WMV8.
    Eight,
}

/// Whether the macroblock moves, and which blocks have something.
fn pattern(sort: u8) -> (bool, usize) {
    (sort & 64 != 0, usize::from(sort & 63))
}

/// Zero, one or two.
fn three(bits: &mut Bits) -> usize {
    if bits.flag() { 1 + usize::from(bits.flag()) } else { 0 }
}

pub struct Header {
    /// The visible picture.
    size: [usize; 2],
    still: bool,
    quant: i32,
    /// The number of macroblock rows in each slice.
    slice: usize,
    /// Macroblocks without change say so first.
    skips: bool,
    sets: [usize; 2],
    /// The set is said for each macroblock instead.
    each: bool,
    dc: usize,
    vectors: usize,
    rounding: i32,
    /// Intra macroblocks say in which direction they are predicted.
    own_way: bool,
    /// Without motion, and coded in the other way in WMV8.
    other: bool,
    /// What only WMV8 has in pictures with motion.
    moving: Option<Moving>,
    /// The vector can point out the neighbor it is predicted from.
    choice: bool,
}

impl Header {
    fn scaled(&self, v: i32) -> i32 {
        ((2 * v.abs() + 1) * self.quant - (self.quant & 1 ^ 1)) * v.signum()
    }
}

impl Version {
    /// Windows Media, where more differs from MPEG-4.
    fn windows(self) -> bool {
        matches!(self, Self::Seven | Self::Eight)
    }

    /// Versions 1 and 2 have most things from H.263 and MPEG-4.
    fn early(self) -> bool {
        matches!(self, Self::One | Self::Two)
    }

    /// What one step in the DC is worth.
    fn scale(self, quant: i32, light: bool) -> i32 {
        match (self, light, quant) {
            (Self::One | Self::Two, ..) | (_, _, ..=4) => 8,
            (Self::Three, true, 5..=8) => 2 * quant,
            (Self::Three, true, _) => quant + 8,
            (_, true, _) => (quant + 12) / 2,
            (_, false, _) => (quant + 13) / 2,
        }
    }

    fn from_above(self, across: i32, down: i32) -> bool {
        if self.windows() { across < down } else { across <= down }
    }

    /// How much further the second way reaches than the longest run of zeros.
    fn more(self, still: bool) -> u8 {
        u8::from(self.windows() || !still && self == Self::Three)
    }

    fn dc(self, bits: &mut Bits, table: usize, light: bool) -> Option<i32> {
        if self.early() {
            let size = TABLES.sizes[usize::from(!light)].read(bits)? as u32;
            if size == 0 {
                return Some(0);
            }
            let value = bits.take(size) as i32;
            bits.skip(u32::from(size > 8));
            return Some(if value >> (size - 1) != 0 { value } else { value + 1 - (1 << size) });
        }
        let n = 2 * table + usize::from(!light);
        let mut level = SHARED.dc[n].read(bits)?;
        if level == DC[n].len() - 1 {
            level = bits.take(8) as usize;
        } else if level == 0 {
            return Some(0);
        }
        Some(if bits.flag() { -(level as i32) } else { level as i32 })
    }

    /// Whether the macroblock moves, and which blocks have something. In version 2 only the chroma
    /// ones, because the luma ones come later.
    fn sort(self, bits: &mut Bits) -> Option<(bool, usize)> {
        if self.early() {
            let sort = if self == Self::One { &TABLES.first[1] } else { &TABLES.sorts }.read(bits)?;
            return Some((sort < 4, sort & 3));
        }
        Some(pattern(tables::MACROBLOCKS[TABLES.macroblocks.read(bits)?].1))
    }

    /// Which of the luma blocks have something, in versions 1 and 2.
    fn light(self, bits: &mut Bits, inter: bool, colour: usize) -> Option<usize> {
        let light = usize::from(mpeg4::TABLES.light.read(bits)?);
        let turned = inter && (self == Self::One || colour != 3);
        Some(colour | if turned { 15 - light } else { light } << 2)
    }

    fn motion(self, bits: &mut Bits, table: usize) -> Option<Vector> {
        if self.early() {
            let mut one = || {
                let size = i32::from(mpeg4::TABLES.motion.read(bits)?);
                Some(if size > 0 && bits.flag() { -size } else { size })
            };
            return Some([one()?, one()?]);
        }
        let (_, x, y) = tables::VECTORS[table][TABLES.vectors[table].read(bits)?];
        let (x, y) = if x == 64 { (bits.take(6), bits.take(6)) } else { (x.into(), y.into()) };
        Some([x as i32 - 32, y as i32 - 32])
    }
}

pub struct Decoder {
    version: Version,
    width: usize,
    height: usize,
    described: Option<ColourInfo>,
    /// What is only in the pictures without motion.
    slice: usize,
    rate: u32,
    flips: bool,
    rounding: i32,
    last: Option<Arc<[Plane; 3]>>,
    film: Film,
    damaged: bool,
    pace: Pace,
    out: VecDeque<Arc<Picture>>,
}

impl Decoder {
    pub fn new(codec: Codec, private: &[u8]) -> Option<Self> {
        let (width, height, rest) = sized(private).filter(|s| s.0 <= 8192 && s.1 <= 8192 && budget::is_size(s.0, s.1))?;
        let version = match codec {
            Codec::MsMpeg4(1) => Version::One,
            Codec::MsMpeg4(2) => Version::Two,
            Codec::MsMpeg4(_) => Version::Three,
            Codec::Wmv(2) => Version::Eight,
            _ => Version::Seven,
        };
        let film = if version == Version::Eight { Film::new(rest)? } else { Film::default() };
        Some(Self {
            version, width, height, described: None, slice: height.div_ceil(16), rate: 0, flips: false, rounding: 0, last: None, film, damaged: false,
            pace: Pace::default(), out: VecDeque::new(),
        })
    }

    /// The frame rate, how many bits per second, and whether the rounding alternates.
    fn about(&mut self, bits: &mut Bits) {
        bits.skip(5);
        self.rate = bits.take(11);
        self.flips = !self.version.early() && bits.flag();
    }

    fn header(&mut self, bits: &mut Bits) -> Option<Header> {
        if self.version == Version::Eight {
            return self.eight(bits);
        }
        if self.version == Version::One {
            // A start code, and the picture number.
            if bits.take(32) != 0x100 {
                return None;
            }
            bits.skip(5);
        }
        let kind = bits.take(2);
        let quant = bits.take(5) as i32;
        if kind > 1 || quant == 0 {
            return None;
        }
        let still = kind == 0;
        let size = [self.width, self.height];
        let mut head = Header { size, still, quant, slice: self.slice, skips: true, sets: [2; 2], each: false, dc: 0, vectors: 0, rounding: 0, own_way: false, other: false, moving: None, choice: false };
        let seven = self.version == Version::Seven;
        if still {
            let told = bits.take(5) as usize;
            // Version 1 says how high a slice is, and the others how many there are.
            self.slice = match self.version {
                Version::One => Some(told),
                _ => told.checked_sub(0x16).and_then(|n| (self.height.div_ceil(16)).checked_div(n)).map(|n| n.max(1)),
            }.filter(|&n| n > 0)?;
            head.slice = self.slice;
            if seven {
                self.about(bits);
            }
            self.rounding = 1;
        } else {
            head.skips = self.version == Version::One || bits.flag();
            self.rounding = if self.flips { 1 - self.rounding } else { 0 };
        }
        head.rounding = self.rounding;
        if self.version.early() {
            return Some(head);
        }
        head.each = seven && self.rate > 50 && bits.flag();
        self.sets(bits, &mut head);
        Some(head)
    }

    /// The picture header in WMV8.
    fn eight(&mut self, bits: &mut Bits) -> Option<Header> {
        let still = !bits.flag();
        if still {
            bits.skip(7);
        }
        let quant = bits.take(5) as i32;
        if quant == 0 {
            return None;
        }
        self.rate = self.film.rate;
        let mbs = (self.width.div_ceil(16), self.height.div_ceil(16));
        let slice = (mbs.1 / self.film.slices).max(1);
        let mut head = Header {
            size: [self.width, self.height], still, quant, slice, skips: false, sets: [2; 2], each: false, dc: 0, vectors: 0, rounding: 1, own_way: false, other: false, moving: None, choice: self.film.choice,
        };
        if still {
            head.other = self.film.other && bits.flag();
        } else {
            head.moving = Some(Moving::read(bits, &self.film, quant, mbs));
            head.rounding = 1 - self.rounding;
        }
        self.rounding = head.rounding;
        if head.other {
            return Some(head);
        }
        head.each = self.film.each && bits.flag();
        self.sets(bits, &mut head);
        Some(head)
    }

    /// The code tables that the picture uses.
    fn sets(&self, bits: &mut Bits, head: &mut Header) {
        let still = head.still;
        if !head.each {
            let first = three(bits);
            head.sets = if still { [three(bits), first] } else { [first; 2] };
        }
        head.dc = bits.take(1) as usize;
        if !still {
            head.vectors = bits.take(1) as usize;
            head.own_way = self.version == Version::Seven && self.rate <= 128 && self.width * self.height < 320 * 240;
        }
    }

    fn picture(&mut self, data: &[u8], pts: Option<u64>) {
        let bits = &mut Bits::new(data);
        let Some(head) = self.header(bits) else {
            self.damaged = true;
            return;
        };
        if !head.still && self.last.is_none() {
            // It builds on something from before the start.
            return;
        }
        let mbs = (self.width.div_ceil(16), self.height.div_ceil(16));
        let mut planes = match &self.last {
            Some(last) => (**last).clone(),
            None => [(16, 16), (8, 128), (8, 128)].map(|(size, value)| Plane { data: vec![value; mbs.0 * mbs.1 * size * size], stride: mbs.0 * size }),
        };
        let from = self.last.clone().filter(|_| !head.still);
        let whole = if head.other {
            x8::decode(bits, head.quant, self.film.smooth, mbs, &mut planes)
        } else {
            Work::new(self.version, &head, mbs, &mut planes, from.as_deref()).decode(bits)
        };
        if self.film.smooth && !head.other {
            let none = vec![false; mbs.0 * mbs.1];
            edges::smooth(&mut planes, mbs, head.quant, head.moving.as_ref().map_or(&none, |m| &m.skipped));
        }
        if head.still {
            self.damaged = false;
            // The rest is last in versions 1 to 3, and is sometimes missing.
            let left = (data.len() * 8).saturating_sub(bits.position());
            let size = if self.version == Version::Three { 17 } else { 16 };
            if whole && !self.version.windows() {
                if (size..size + 8).contains(&left) { self.about(bits) } else { self.flips = false }
            }
        }
        self.damaged |= !whole;
        let planes = Arc::new(planes);
        self.last = Some(planes.clone());
        self.show(planes, if head.still { Kind::I } else { Kind::P }, pts);
    }

    fn show(&mut self, planes: Arc<[Plane; 3]>, kind: Kind, pts: Option<u64>) {
        let format = VideoFormat {
            width: self.width,
            height: self.height,
            rate: self.pace.of(pts),
            progressive: true,
            colour: self.described.map_or(Colour::default(), |c| Colour::new(c, 0)),
            ..VideoFormat::default()
        };
        self.out.push_back(Arc::new(Picture {
            format,
            kind,
            pixels: Pixels::Memory { owner: planes, at: (0, 0) },
            pts,
            progressive: true,
            top_first: false,
            repeat_first: false,
            damaged: self.damaged,
            dolby: None,
        }));
    }
}

impl Plain for Decoder {
    fn describe(&mut self, colour: Option<ColourInfo>) {
        self.described = colour;
    }

    fn push(&mut self, packet: &Packet) {
        if packet.discontinuity {
            self.damaged = true;
        }
        match (&packet.data[..], &self.last) {
            // An empty packet: the same picture once more.
            ([], Some(last)) => self.show(last.clone(), Kind::P, packet.pts),
            ([], None) => {}
            (data, _) => self.picture(data, packet.pts),
        }
    }

    fn finish(&mut self) {}

    fn next_picture(&mut self) -> Option<Arc<Picture>> {
        self.out.pop_front()
    }
}
