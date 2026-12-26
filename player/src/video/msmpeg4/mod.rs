//! Microsofts MPEG-4 före standarden: version 3 (DivX 3, "DIV3" och "MP43"),
//! version 2 ("MP42") och Windows Media Video 7 ("WMV1"). Bygger på samma
//! tabeller för koefficienter och likström som VC-1, och på MPEG-4 för resten.
mod picture;
mod tables;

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
use picture::Work;
use std::collections::VecDeque;
use std::sync::{Arc, LazyLock};

static TABLES: LazyLock<Tables> = LazyLock::new(Tables::new);

struct Tables {
    macroblocks: Vlc,
    vectors: [Vlc; 2],
    scan: [u8; 64],
    ways: Vlc,
    /// I version 2: likströmmens storlek och makroblockens sorter.
    sizes: [Vlc; 2],
    still: Vlc,
    sorts: Vlc,
}

/// Kodorden när bara längderna är kända och de står i ordning.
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
            // Som i MPEG-4, med varje bit omvänd.
            sizes: [&mpeg4::DC_LUMA, &mpeg4::DC_CHROMA].map(|codes| {
                let turned = |code: &str| code.bytes().map(|b| if b == b'0' { '1' } else { '0' }).chain([' ']).collect::<String>();
                Vlc::text(&codes.iter().map(|code| turned(code)).collect::<String>())
            }),
            still: Vlc::text(tables::STILL),
            sorts: Vlc::text(tables::SORTS),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Version {
    Two,
    Three,
    /// WMV7.
    Seven,
}

/// Noll, ett eller två.
fn three(bits: &mut Bits) -> usize {
    if bits.flag() { 1 + usize::from(bits.flag()) } else { 0 }
}

pub struct Header {
    still: bool,
    quant: i32,
    /// Antalet rader av makroblock i varje del.
    slice: usize,
    /// Makroblock utan ändring säger det först.
    skips: bool,
    sets: [usize; 2],
    /// Uppsättningen sägs för varje makroblock i stället.
    each: bool,
    dc: usize,
    vectors: usize,
    rounding: i32,
    /// Makroblock intra säger åt vilket håll de gissas.
    own_way: bool,
}

impl Header {
    fn scaled(&self, v: i32) -> i32 {
        ((2 * v.abs() + 1) * self.quant - (self.quant & 1 ^ 1)) * v.signum()
    }
}

impl Version {
    /// Vad ett steg i likströmmen är värt.
    fn scale(self, quant: i32, light: bool) -> i32 {
        match (self, light, quant) {
            (Self::Two, ..) | (_, _, ..=4) => 8,
            (Self::Three, true, 5..=8) => 2 * quant,
            (Self::Three, true, _) => quant + 8,
            (Self::Seven, true, _) => (quant + 12) / 2,
            (_, false, _) => (quant + 13) / 2,
        }
    }

    fn from_above(self, across: i32, down: i32) -> bool {
        if self == Self::Seven { across < down } else { across <= down }
    }

    /// Hur mycket längre det andra sättet når än den längsta raden av nollor.
    fn more(self, still: bool) -> u8 {
        u8::from(self == Self::Seven || !still && self == Self::Three)
    }

    fn dc(self, bits: &mut Bits, table: usize, light: bool) -> Option<i32> {
        if self == Self::Two {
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

    /// Om makroblocket rör sig, och vilka block som har något. I version 2 bara
    /// färgens, för ljusets kommer senare.
    fn sort(self, bits: &mut Bits) -> Option<(bool, usize)> {
        if self == Self::Two {
            let sort = TABLES.sorts.read(bits)?;
            return Some((sort < 4, sort & 3));
        }
        let sort = tables::MACROBLOCKS[TABLES.macroblocks.read(bits)?].1;
        Some((sort & 64 != 0, usize::from(sort & 63)))
    }

    /// Vilka av ljusets block som har något, i version 2.
    fn light(self, bits: &mut Bits, inter: bool, colour: usize) -> Option<usize> {
        let light = usize::from(mpeg4::TABLES.light.read(bits)?);
        let turned = inter && colour != 3;
        Some(colour | if turned { 15 - light } else { light } << 2)
    }

    fn motion(self, bits: &mut Bits, table: usize) -> Option<Vector> {
        if self == Self::Two {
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
    /// Det som bara står i bilderna utan rörelse.
    slice: usize,
    rate: u32,
    flips: bool,
    rounding: i32,
    last: Option<Arc<[Plane; 3]>>,
    damaged: bool,
    pace: Pace,
    out: VecDeque<Arc<Picture>>,
}

impl Decoder {
    pub fn new(codec: Codec, private: &[u8]) -> Option<Self> {
        let (width, height, _) = sized(private).filter(|s| s.0 <= 8192 && s.1 <= 8192 && budget::is_size(s.0, s.1))?;
        let version = match codec {
            Codec::MsMpeg4(2) => Version::Two,
            Codec::MsMpeg4(_) => Version::Three,
            _ => Version::Seven,
        };
        Some(Self {
            version, width, height, described: None, slice: height.div_ceil(16), rate: 0, flips: false, rounding: 0, last: None, damaged: false,
            pace: Pace::default(), out: VecDeque::new(),
        })
    }

    /// Takten, hur många bitar i sekunden, och om avrundningen växlar.
    fn about(&mut self, bits: &mut Bits) {
        bits.skip(5);
        self.rate = bits.take(11);
        self.flips = self.version != Version::Two && bits.flag();
    }

    fn header(&mut self, bits: &mut Bits) -> Option<Header> {
        let kind = bits.take(2);
        let quant = bits.take(5) as i32;
        if kind > 1 || quant == 0 {
            return None;
        }
        let still = kind == 0;
        let mut head = Header { still, quant, slice: self.slice, skips: true, sets: [2; 2], each: false, dc: 0, vectors: 0, rounding: 0, own_way: false };
        let seven = self.version == Version::Seven;
        if still {
            let slices = (bits.take(5) as usize).checked_sub(0x16).filter(|&n| n > 0)?;
            self.slice = (self.height.div_ceil(16) / slices).max(1);
            head.slice = self.slice;
            if seven {
                self.about(bits);
            }
            self.rounding = 1;
        } else {
            head.skips = bits.flag();
            self.rounding = if self.flips { 1 - self.rounding } else { 0 };
        }
        head.rounding = self.rounding;
        if self.version == Version::Two {
            return Some(head);
        }
        head.each = seven && self.rate > 50 && bits.flag();
        if !head.each {
            let first = three(bits);
            head.sets = if still { [three(bits), first] } else { [first; 2] };
        }
        head.dc = bits.take(1) as usize;
        if !still {
            head.vectors = bits.take(1) as usize;
            head.own_way = seven && self.rate <= 128 && self.width * self.height < 320 * 240;
        }
        Some(head)
    }

    fn picture(&mut self, data: &[u8], pts: Option<u64>) {
        let bits = &mut Bits::new(data);
        let Some(head) = self.header(bits) else {
            self.damaged = true;
            return;
        };
        if !head.still && self.last.is_none() {
            // Den bygger på något från före början.
            return;
        }
        let mbs = (self.width.div_ceil(16), self.height.div_ceil(16));
        let mut planes = match &self.last {
            Some(last) => (**last).clone(),
            None => [(16, 16), (8, 128), (8, 128)].map(|(size, value)| Plane { data: vec![value; mbs.0 * mbs.1 * size * size], stride: mbs.0 * size }),
        };
        let from = self.last.clone().filter(|_| !head.still);
        let whole = Work::new(self.version, &head, mbs, &mut planes, from.as_deref()).decode(bits);
        if head.still {
            self.damaged = false;
            // Resten står sist i version 2 och 3, och saknas ibland.
            let left = (data.len() * 8).saturating_sub(bits.position());
            let size = if self.version == Version::Three { 17 } else { 16 };
            if whole && self.version != Version::Seven {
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
            // Ett tomt paket: samma bild en gång till.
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
