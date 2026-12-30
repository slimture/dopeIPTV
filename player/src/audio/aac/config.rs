//! What the stream says about itself: rate, channels and type.
use super::Unsupported;
use super::channel::Broken;
use super::huffman::Bits;
use super::tables;

/// Speakers in the order they are output. The same order as WAV and FFmpeg.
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

/// An audio element in the stream and the speakers it belongs to.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Place {
    pub kind: Kind,
    /// The number in the stream. Without a number, the order applies.
    pub tag: Option<u8>,
    pub speakers: Vec<Speaker>,
}

pub type Layout = Vec<Place>;

/// The predefined layouts.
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
        // According to the standard, 7 is five speakers in front. In reality the
        // encoders mean ordinary 7.1, and FFmpeg reads it that way too.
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

/// A layout that the stream describes itself. `None` in the answer means that
/// it could be read but that we do not know which speakers are meant.
pub fn read_layout(bits: &mut Bits, start: usize) -> Result<Option<Layout>, Broken> {
    bits.skip(4 + 2 + 4);
    let counts = [bits.take(4), bits.take(4), bits.take(4)];
    let (lfe, data, coupled) = (bits.take(2), bits.take(3), bits.take(4));
    for size in [4, 4, 3] {
        if bits.flag() {
            bits.skip(size); // Predefined advice for downmixing.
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
    // Two pairs at the back and nothing at the side: the first is the side.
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

/// What is said about SBR, which doubles the rate.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Sbr {
    /// Nothing said: it shows in the stream.
    Unknown,
    Absent,
    /// With this output rate.
    Rate(u32),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Config {
    pub rate: u32,
    pub sbr: Sbr,
    /// PS is promised, so a single channel becomes stereo from the start.
    pub ps: bool,
    /// Missing when the layout comes in the audio itself.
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
    /// AudioSpecificConfig. `whole` when nothing else follows, so that the
    /// extension about SBR at the end can be read.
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
        // The output rate is double, or the same if the audio is only repaired.
        if let Sbr::Rate(out) = sbr
            && out != rate
            && out != 2 * rate
        {
            return Err(ConfigError::Broken);
        }
        Ok(Self { rate, sbr, ps, layout: Some(layout) })
    }
}
