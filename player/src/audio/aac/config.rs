//! Vad strömmen säger om sig själv: takt, kanaler och typ.
use super::Unsupported;
use super::channel::Broken;
use super::huffman::Bits;
use super::tables;

/// Högtalare i den ordning de lämnas ut. Samma ordning som WAV och FFmpeg.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Speaker {
    FrontLeft,
    FrontRight,
    FrontCenter,
    Lfe,
    BackLeft,
    BackRight,
    FrontLeftOfCenter,
    FrontRightOfCenter,
    BackCenter,
    SideLeft,
    SideRight,
}
use Speaker::*;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Single,
    Pair,
    Lfe,
}

/// Ett ljudelement i strömmen och högtalarna det hör till.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Place {
    pub kind: Kind,
    /// Numret i strömmen. Utan nummer gäller ordningen.
    pub tag: Option<u8>,
    pub speakers: Vec<Speaker>,
}

pub type Layout = Vec<Place>;

/// De färdiga uppställningarna.
pub fn standard(number: u8) -> Option<Layout> {
    let center: &[Speaker] = &[FrontCenter];
    let front: &[Speaker] = &[FrontLeft, FrontRight];
    let back: &[Speaker] = &[BackLeft, BackRight];
    let side: &[Speaker] = &[SideLeft, SideRight];
    let list: &[&[Speaker]] = match number {
        1 => &[center],
        2 => &[front],
        3 => &[center, front],
        4 => &[center, front, &[BackCenter]],
        5 => &[center, front, back],
        6 => &[center, front, back, &[Lfe]],
        11 => &[center, front, back, &[BackCenter], &[Lfe]],
        // Enligt standarden är 7 fem högtalare fram. I verkligheten menar
        // kodarna vanlig 7.1, och FFmpeg läser det också så.
        7 | 12 => &[center, front, side, back, &[Lfe]],
        _ => return None,
    };
    let place = |speakers: &&[Speaker]| Place {
        kind: match speakers {
            [Lfe] => Kind::Lfe,
            [_] => Kind::Single,
            _ => Kind::Pair,
        },
        tag: None,
        speakers: speakers.to_vec(),
    };
    Some(list.iter().map(place).collect())
}

/// En uppställning som strömmen beskriver själv. `None` i svaret betyder att
/// den gick att läsa men att vi inte vet vilka högtalare som menas.
pub fn read_layout(bits: &mut Bits, start: usize) -> Result<Option<Layout>, Broken> {
    bits.skip(4 + 2 + 4);
    let counts = [bits.take(4), bits.take(4), bits.take(4)];
    let (lfe, data, coupled) = (bits.take(2), bits.take(3), bits.take(4));
    for size in [4, 4, 3] {
        if bits.flag() {
            bits.skip(size); // Färdiga råd för nedmixning.
        }
    }
    let mut parts = counts.map(|count| (0..count).map(|_| (bits.flag(), bits.take(4) as u8)).collect::<Vec<_>>());
    let lfe: Vec<u8> = (0..lfe).map(|_| bits.take(4) as u8).collect();
    bits.skip(4 * data as usize + 5 * coupled as usize);
    bits.align(start);
    let comment = bits.take(8) as usize;
    bits.skip(8 * comment);
    if bits.overrun() {
        return Err(Broken);
    }
    let pairs = parts.each_ref().map(|p| p.iter().filter(|p| p.0).count());
    // Två par bak och inget på sidan: det första är sidan.
    if pairs[1] == 0 && pairs[2] == 2 {
        let at = parts[2].iter().position(|p| p.0).unwrap();
        let side = parts[2].remove(at);
        parts[1].push(side);
    }
    let mut layout = Vec::new();
    for (part, list) in parts.iter().enumerate() {
        let mut left = list.iter().filter(|p| p.0).count();
        for &(pair, tag) in list {
            let speakers: &[Speaker] = match (part, pair, left) {
                (0, true, 2) => &[FrontLeftOfCenter, FrontRightOfCenter],
                (0, true, 1) => &[FrontLeft, FrontRight],
                (1, true, 1) => &[SideLeft, SideRight],
                (2, true, 1) => &[BackLeft, BackRight],
                (0, false, _) => &[FrontCenter],
                (2, false, _) => &[BackCenter],
                _ => return Ok(None),
            };
            left -= usize::from(pair);
            let kind = if pair { Kind::Pair } else { Kind::Single };
            layout.push(Place { kind, tag: Some(tag), speakers: speakers.to_vec() });
        }
    }
    layout.extend(lfe.iter().map(|&tag| Place { kind: Kind::Lfe, tag: Some(tag), speakers: vec![Lfe] }));
    let mut all: Vec<Speaker> = layout.iter().flat_map(|p| p.speakers.clone()).collect();
    let count = all.len();
    all.sort_unstable();
    all.dedup();
    Ok((count > 0 && all.len() == count).then_some(layout))
}

/// Vad som är sagt om SBR, som ger dubbla takten.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Sbr {
    /// Inget sagt: det märks i strömmen.
    Unknown,
    Absent,
    /// Med den här takten ut.
    Rate(u32),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Config {
    pub rate: u32,
    pub sbr: Sbr,
    /// PS är utlovat, så en ensam kanal blir stereo från början.
    pub ps: bool,
    /// Saknas när uppställningen kommer i själva ljudet.
    pub layout: Option<Layout>,
}

pub enum ConfigError {
    Broken,
    Unsupported(Unsupported),
}

impl From<Broken> for ConfigError {
    fn from(_: Broken) -> Self {
        Self::Broken
    }
}

fn read_type(bits: &mut Bits) -> u8 {
    match bits.take(5) as u8 {
        31 => 32 + bits.take(6) as u8,
        kind => kind,
    }
}

fn read_rate(bits: &mut Bits) -> Result<u32, Broken> {
    match bits.take(4) as usize {
        15 => Some(bits.take(24)).filter(|r| (4_000..=192_000).contains(r)).ok_or(Broken),
        index => tables::RATES.get(index).copied().ok_or(Broken),
    }
}

impl Config {
    /// AudioSpecificConfig. `whole` när inget annat följer efteråt, så att
    /// tillägget om SBR i slutet kan läsas.
    pub fn read(bits: &mut Bits, whole: bool) -> Result<Self, ConfigError> {
        let start = bits.position();
        let mut kind = read_type(bits);
        let rate = read_rate(bits)?;
        let channels = bits.take(4) as u8;
        let mut sbr = Sbr::Unknown;
        let mut ps = false;
        if kind == 5 || kind == 29 {
            ps = kind == 29;
            sbr = Sbr::Rate(read_rate(bits)?);
            kind = read_type(bits);
        }
        if bits.overrun() {
            return Err(ConfigError::Broken);
        }
        if kind != 2 {
            return Err(ConfigError::Unsupported(Unsupported::ObjectType(kind)));
        }
        if bits.flag() {
            return Err(ConfigError::Unsupported(Unsupported::FrameLength));
        }
        if bits.flag() {
            bits.skip(14);
        }
        let extension = bits.flag();
        let layout = if channels == 0 { read_layout(bits, start)? } else { standard(channels) };
        if extension {
            bits.skip(1);
        }
        if bits.overrun() {
            return Err(ConfigError::Broken);
        }
        let layout = layout.ok_or(ConfigError::Unsupported(Unsupported::Channels))?;
        if whole && sbr == Sbr::Unknown && bits.left() >= 16 && bits.take(11) == 0x2b7 && read_type(bits) == 5 {
            sbr = if bits.flag() { Sbr::Rate(read_rate(bits)?) } else { Sbr::Absent };
            ps = sbr != Sbr::Absent && bits.left() >= 12 && bits.take(11) == 0x548 && bits.flag();
        }
        // Takten ut är den dubbla, eller densamma om bara ljudet lagas.
        if let Sbr::Rate(out) = sbr
            && out != rate
            && out != 2 * rate
        {
            return Err(ConfigError::Broken);
        }
        Ok(Self { rate, sbr, ps, layout: Some(layout) })
    }
}
