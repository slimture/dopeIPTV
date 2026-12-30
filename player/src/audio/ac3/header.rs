//! The header of the frame: how long it is, which channels it has and how they are mixed down.
use super::bits::Bits;
use super::{Error, Mix, Speaker};

pub const RATES: [u32; 3] = [48_000, 44_100, 32_000];
pub const KBPS: [u32; 19] = [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Ac3,
    Independent,
    /// More channels for the independent substream before.
    Dependent,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Header {
    pub kind: Kind,
    pub size: usize,
    pub rate: u32,
    pub rate_code: usize,
    pub blocks: usize,
    pub id: u8,
    pub version: u8,
    pub unsupported: Option<&'static str>,
}

impl Header {
    pub const BYTES: usize = 6;

    pub fn parse(d: &[u8]) -> Option<Self> {
        if d.len() < Self::BYTES || d[0] != 0x0b || d[1] != 0x77 {
            return None;
        }
        let version = d[5] >> 3;
        let rate_code = usize::from(d[4] >> 6);
        if version <= 10 {
            let code = usize::from(d[4] & 63);
            let rate = *RATES.get(rate_code)?;
            let kbps = *KBPS.get(code / 2)?;
            // Only 44.1 kHz does not divide evenly.
            let words = kbps * 96_000 / rate + if rate_code == 1 { code as u32 & 1 } else { 0 };
            return Some(Self {
                kind: Kind::Ac3,
                size: words as usize * 2,
                rate,
                rate_code,
                blocks: 6,
                id: 0,
                version,
                unsupported: (version > 8).then_some("AC-3 at half or quarter rate"),
            });
        }
        let size = (usize::from(d[2] & 7) << 8 | usize::from(d[3])) * 2 + 2;
        if size < 16 {
            return None;
        }
        let kind = d[2] >> 6;
        Some(Self {
            kind: if kind == 1 { Kind::Dependent } else { Kind::Independent },
            size,
            rate: RATES.get(rate_code).copied().unwrap_or(0),
            rate_code,
            blocks: [1, 2, 3, 6][usize::from(d[4] >> 4 & 3)],
            id: d[2] >> 3 & 7,
            version,
            unsupported: if version > 16 {
                Some("a newer version of E-AC-3")
            } else if kind == 3 {
                Some("E-AC-3 with a reserved stream type")
            } else if rate_code == 3 {
                Some("E-AC-3 at half rate")
            } else {
                None
            },
        })
    }
}

/// Everything in the frame after the sync word must give zero (6.10.1).
pub fn crc(data: &[u8]) -> u16 {
    const TABLE: [u16; 256] = {
        let mut table = [0; 256];
        let mut i = 0;
        while i < 256 {
            let mut value = (i as u16) << 8;
            let mut bit = 0;
            while bit < 8 {
                value = value << 1 ^ if value & 0x8000 != 0 { 0x8005 } else { 0 };
                bit += 1;
            }
            table[i] = value;
            i += 1;
        }
        table
    };
    data.iter().fold(0, |crc, &b| crc << 8 ^ TABLE[usize::from((crc >> 8) as u8 ^ b)])
}

pub struct Info {
    /// Ordinary channels, without bass.
    pub full: usize,
    pub lfe: bool,
    pub mode: u8,
    /// In the order they are in the stream, the bass last.
    pub speakers: Vec<Speaker>,
    pub mix: Mix,
    /// Speech is this many decibels below full scale (dialnorm).
    pub dialogue: u8,
    /// The substream is made from AC-3 and has no fields for being converted back to it.
    pub from_ac3: bool,
    /// Atmos objects come along (JOC, ETSI TS 103 420). Then this is how many they count as.
    pub objects: Option<u8>,
}

// The standard writes them with three decimals, but they are steps of a quarter of a halving.
const MINUS_1_5: f32 = 0.840_896_4;
const MINUS_3: f32 = std::f32::consts::FRAC_1_SQRT_2;
pub const MINUS_4_5: f32 = 0.594_603_6;
const CENTER: [f32; 8] = [std::f32::consts::SQRT_2, 1.189_207_1, 1.0, MINUS_1_5, MINUS_3, MINUS_4_5, 0.5, 0.0];
const SURROUND: [f32; 8] = [MINUS_1_5, MINUS_1_5, MINUS_1_5, MINUS_1_5, MINUS_3, MINUS_4_5, 0.5, 0.0];

fn layout(mode: u8, lfe: bool) -> Vec<Speaker> {
    use Speaker::*;
    let mut speakers = match mode {
        1 => vec![FrontCenter],
        0 | 2 => vec![FrontLeft, FrontRight],
        3 => vec![FrontLeft, FrontCenter, FrontRight],
        4 => vec![FrontLeft, FrontRight, BackCenter],
        5 => vec![FrontLeft, FrontCenter, FrontRight, BackCenter],
        6 => vec![FrontLeft, FrontRight, SideLeft, SideRight],
        _ => vec![FrontLeft, FrontCenter, FrontRight, SideLeft, SideRight],
    };
    if lfe {
        speakers.push(LowFrequency);
    }
    speakers
}

/// The standard's E.1.4, the highest bit first.
fn mapped(map: u32) -> Vec<Speaker> {
    use Speaker::*;
    const PLACES: [&[Speaker]; 16] = [
        &[FrontLeft],
        &[FrontCenter],
        &[FrontRight],
        &[SideLeft],
        &[SideRight],
        &[FrontLeftOfCenter, FrontRightOfCenter],
        &[BackLeft, BackRight],
        &[BackCenter],
        &[TopCenter],
        &[SurroundDirectLeft, SurroundDirectRight],
        &[WideLeft, WideRight],
        &[TopFrontLeft, TopFrontRight],
        &[TopFrontCenter],
        &[TopSideLeft, TopSideRight],
        &[LowFrequency2],
        &[LowFrequency],
    ];
    (0..16).filter(|i| map >> (15 - i) & 1 == 1).flat_map(|i| PLACES[i].iter().copied()).collect()
}

impl Info {
    pub fn read(bits: &mut Bits, h: &Header) -> Result<Self, Error> {
        if h.kind == Kind::Ac3 { Ok(Self::ac3(bits, h)) } else { Self::enhanced(bits, h) }
    }

    fn new(mode: u8, lfe: bool) -> Self {
        Self {
            full: [2, 1, 2, 3, 3, 4, 4, 5][usize::from(mode)],
            lfe,
            mode,
            speakers: layout(mode, lfe),
            mix: Mix::default(),
            dialogue: 0,
            from_ac3: false,
            objects: None,
        }
    }

    fn ac3(bits: &mut Bits, h: &Header) -> Self {
        bits.skip(5 + 3);
        let mode = bits.take(3) as u8;
        let mut mix = Mix::default();
        if mode & 1 == 1 && mode != 1 {
            mix.center = [MINUS_3, MINUS_4_5, 0.5, MINUS_4_5][bits.take(2) as usize];
        }
        if mode & 4 != 0 {
            mix.surround = [MINUS_3, 0.5, 0.0, 0.5][bits.take(2) as usize];
        }
        if mode == 2 {
            bits.skip(2);
        }
        let mut info = Self::new(mode, bits.flag());
        for program in 0..if mode == 0 { 2 } else { 1 } {
            let dialogue = bits.take(5) as u8;
            if program == 0 {
                info.dialogue = dialogue;
            }
            for size in [8, 8, 7] {
                if bits.flag() {
                    bits.skip(size);
                }
            }
        }
        bits.skip(2);
        if h.version == 6 {
            // Annex D has mix levels where the time code otherwise is.
            if bits.flag() {
                bits.skip(2 + 3 + 3);
                mix.center = CENTER[bits.take(3) as usize];
                mix.surround = SURROUND[bits.take(3) as usize];
            }
            if bits.flag() {
                bits.skip(14);
            }
        } else {
            for _ in 0..2 {
                if bits.flag() {
                    bits.skip(14);
                }
            }
        }
        extra(bits);
        info.mix = mix;
        info
    }

    fn enhanced(bits: &mut Bits, h: &Header) -> Result<Self, Error> {
        let independent = h.kind == Kind::Independent;
        let from_ac3 = bits.take(2) == 2;
        bits.skip(3 + 11 + 2 + 2);
        let mode = bits.take(3) as u8;
        let mut info = Self::new(mode, bits.flag());
        info.from_ac3 = from_ac3;
        bits.skip(5);
        let programs = if mode == 0 { 2 } else { 1 };
        for program in 0..programs {
            let dialogue = bits.take(5) as u8;
            if program == 0 {
                info.dialogue = dialogue;
            }
            if bits.flag() {
                bits.skip(8);
            }
        }
        if !independent && bits.flag() {
            info.speakers = mapped(bits.take(16));
            if info.speakers.len() != info.full + usize::from(info.lfe) {
                return Err(Error::Damaged("the channel map does not fit the channels"));
            }
        }
        if bits.flag() {
            info.mixing(bits, independent && !from_ac3, h.blocks, programs);
        }
        if bits.flag() {
            bits.skip(3 + 2);
            if mode == 2 {
                bits.skip(4);
            }
            if mode >= 6 {
                bits.skip(2);
            }
            for _ in 0..programs {
                if bits.flag() {
                    bits.skip(8);
                }
            }
            bits.skip(1);
        }
        if independent && !from_ac3 && h.blocks != 6 {
            bits.skip(1);
        }
        if from_ac3 && (h.blocks == 6 || bits.flag()) {
            bits.skip(6);
        }
        info.objects = extra(bits);
        Ok(info)
    }

    fn mixing(&mut self, bits: &mut Bits, independent: bool, blocks: usize, programs: usize) {
        let mode = self.mode;
        if mode > 2 {
            bits.skip(2);
        }
        if mode & 1 == 1 && mode > 2 {
            bits.skip(3);
            self.mix.center = CENTER[bits.take(3) as usize];
        }
        if mode & 4 != 0 {
            bits.skip(3);
            self.mix.surround = SURROUND[bits.take(3) as usize];
        }
        if self.lfe && bits.flag() {
            // 10 dB minus the code, and another 4.5 dB (E.2.9).
            self.mix.lfe = 10f32.powf((5.5 - bits.take(5) as f32) / 20.0);
        }
        if !independent {
            return;
        }
        for _ in 0..programs + 1 {
            if bits.flag() {
                bits.skip(6);
            }
        }
        match bits.take(2) {
            1 => bits.skip(5),
            2 => bits.skip(12),
            3 => {
                let bytes = bits.take(5) as usize + 2;
                bits.skip(8 * bytes);
            }
            _ => {}
        }
        if mode < 2 {
            for _ in 0..programs {
                if bits.flag() {
                    bits.skip(14);
                }
            }
        }
        if bits.flag() {
            for _ in 0..blocks {
                if blocks == 1 || bits.flag() {
                    bits.skip(5);
                }
            }
        }
    }
}

/// Extra data at the end of the header. In E-AC-3 it says whether there are objects: seven spare
/// bits, a mark and how many there are.
fn extra(bits: &mut Bits) -> Option<u8> {
    if !bits.flag() {
        return None;
    }
    let bytes = bits.take(6) as usize + 1;
    if bytes < 2 {
        bits.skip(8 * bytes);
        return None;
    }
    let marked = bits.take(8) & 1 == 1;
    let count = bits.take(8) as u8;
    bits.skip(8 * (bytes - 2));
    marked.then_some(count)
}
