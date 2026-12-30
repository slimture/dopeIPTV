//! Audio sent untouched to an amplifier, packed according to IEC 61937 so that it looks like ordinary
//! 16-bit audio on its way over HDMI or S/PDIF.
use super::ac3::{self, header::Kind as Part};
use super::dts::{split, substream};
use super::mlp::split as mlp;
use super::mp2::Format;
use crate::demux::Codec;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Ac3,
    Eac3,
    /// Only the core, which every amplifier can handle.
    Dts,
    DtsHd,
    TrueHd,
}
use Kind::*;

impl Kind {
    const ALL: [(Self, &str); 5] = [(Ac3, "ac3"), (Eac3, "eac3"), (Dts, "dts"), (DtsHd, "dts-hd"), (TrueHd, "truehd")];
}

impl std::fmt::Display for Kind {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str(match self {
            Ac3 => "Dolby Digital",
            Eac3 => "Dolby Digital Plus",
            Dts => "DTS",
            DtsHd => "DTS-HD",
            TrueHd => "Dolby TrueHD",
        })
    }
}

/// Some of the formats.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Kinds(u8);

impl Kinds {
    /// Same names as in mpv, separated by commas. None if one of them is unknown.
    pub fn parse(text: &str) -> Option<Self> {
        let mut names = text.split(',').map(str::trim).filter(|n| !n.is_empty());
        names.try_fold(Self::default(), |all, name| Some(all.with(Kind::ALL.iter().find(|k| k.1 == name)?.0)))
    }

    pub fn has(self, kind: Kind) -> bool {
        self.0 >> kind as u8 & 1 != 0
    }

    #[must_use]
    pub fn with(self, kind: Kind) -> Self {
        Self(self.0 | 1 << kind as u8)
    }

    #[must_use]
    pub fn without(self, others: Self) -> Self {
        Self(self.0 & !others.0)
    }

    /// Is there anything here for a track in that format?
    pub fn suits(self, codec: Codec) -> bool {
        match codec {
            Codec::Ac3 => self.has(Ac3),
            Codec::Eac3 => self.has(Eac3),
            Codec::Dts => self.has(Dts) || self.has(DtsHd),
            Codec::TrueHd => self.has(TrueHd),
            _ => false,
        }
    }
}

/// What goes on the wire, and how: rate and channels of 16 bits.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Line {
    pub kind: Kind,
    pub format: Format,
}

impl Line {
    /// `times` is the rate of the wire relative to that of the audio. More than four times only fits on
    /// four pairs of channels.
    fn new(kind: Kind, rate: u32, times: u32) -> Self {
        let pairs = times.div_ceil(4);
        Self { kind, format: Format { rate: rate * times / pairs, channels: 2 * pairs as usize } }
    }

    pub fn seconds(&self, bytes: usize) -> f64 {
        (bytes / self.frame()) as f64 / f64::from(self.format.rate)
    }

    /// Bytes for one sample in all channels.
    pub fn frame(&self) -> usize {
        2 * self.format.channels
    }
}

/// One whole period on the wire: the audio, and zeros until the next one is due.
pub struct Burst {
    pub line: Line,
    /// Where in everything fed in the audio began.
    pub position: u64,
    /// Least significant byte first, the way audio devices take it.
    pub data: Vec<u8>,
    /// The audio as it came, so that it can be decoded if nobody wants it untouched.
    pub raw: Vec<u8>,
}

/// Four bytes per period for one pair of channels.
const PAIR: usize = 4;
const PREAMBLE: usize = 8;

/// The sync mark, what it is and how long. The length is in bits or bytes, depending on the format.
fn preamble(kind: u16, length: usize) -> [u8; PREAMBLE] {
    let [a, b] = kind.to_be_bytes();
    let [c, d] = (length as u16).to_be_bytes();
    [0xf8, 0x72, 0x4e, 0x1f, a, b, c, d]
}

/// Swaps the bytes in each pair.
fn swap(data: &mut [u8]) {
    data.chunks_exact_mut(2).for_each(|w| w.swap(0, 1));
}

/// One period of `size` bytes, or None if the audio does not fit.
fn wrap(kind: u16, length: usize, parts: &[&[u8]], size: usize) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(size);
    out.extend(preamble(kind, length));
    parts.iter().for_each(|p| out.extend_from_slice(p));
    if out.len() > size {
        return None;
    }
    out.resize(size, 0);
    swap(&mut out);
    Some(out)
}

enum Input {
    Dolby(Box<ac3::Decoder>),
    Dts(split::Splitter),
    TrueHd(mlp::Splitter, Mat),
}

/// Packs a stream, frame by frame.
pub struct Packer {
    input: Input,
    /// What is waiting for more frames for the same period, where it began and how many blocks it is.
    held: Vec<u8>,
    from: u64,
    blocks: usize,
    /// Once DTS-HD in the stream, always DTS-HD, so that the wire is not reopened.
    high: Option<Line>,
    /// What may be sent.
    pub allowed: Kinds,
}

/// The stream has something that cannot be sent untouched.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Unsuited;

impl Packer {
    pub fn new(codec: Codec, allowed: Kinds) -> Option<Self> {
        let input = match codec {
            Codec::Ac3 | Codec::Eac3 => Input::Dolby(Box::default()),
            Codec::Dts => Input::Dts(split::Splitter::default()),
            Codec::TrueHd => Input::TrueHd(mlp::Splitter::default(), Mat::new()),
            _ => return None,
        };
        Some(Self { input, held: Vec::new(), from: 0, blocks: 0, high: None, allowed })
    }

    pub fn push(&mut self, data: &[u8]) {
        match &mut self.input {
            Input::Dolby(d) => d.push(data),
            Input::Dts(d) => d.push(data),
            Input::TrueHd(d, _) => d.push(data),
        }
    }

    /// Something was lost: start over at the next whole frame.
    pub fn reset(&mut self) {
        self.held.clear();
        self.blocks = 0;
        match &mut self.input {
            Input::Dolby(d) => d.reset(),
            Input::Dts(d) => d.reset(),
            Input::TrueHd(d, mat) => {
                d.reset();
                *mat = Mat::new();
            }
        }
    }

    /// Everything that has been fed in but not handed out.
    pub fn rest(&self) -> Vec<u8> {
        let mut rest = self.held.clone();
        match &self.input {
            Input::Dolby(d) => rest.extend(d.rest()),
            Input::Dts(d) => rest.extend(d.rest()),
            Input::TrueHd(d, mat) => {
                rest.extend(&mat.raw);
                rest.extend(d.rest());
            }
        }
        rest
    }

    /// Where what is in `rest` began, after `Unsuited`.
    pub fn from(&self) -> u64 {
        self.from
    }

    /// The next period. After `Unsuited`, `rest` still has what did not work.
    pub fn next_burst(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        match &self.input {
            Input::Dolby(_) => self.dolby(end),
            Input::Dts(_) => self.dts(end),
            Input::TrueHd(..) => self.truehd(end),
        }
    }

    fn unsuited<T>(&mut self, position: u64, raw: Vec<u8>) -> Option<Result<T, Unsuited>> {
        if self.held.is_empty() {
            self.from = position;
        }
        self.held.extend(raw);
        Some(Err(Unsuited))
    }

    fn dolby(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        const BLOCKS: usize = 6;
        const SAMPLES: usize = 256;
        loop {
            let Input::Dolby(input) = &mut self.input else { return None };
            let parts = input.next_parts(end)?;
            let (position, header) = (input.position, parts[0].0);
            // On Blu-ray, channels beyond 5.1, and Atmos, are stored as E-AC-3 after a frame of AC-3. They only
            // get through as E-AC-3. If the receiver does not take that, it gets the AC-3 frame by itself.
            let mixed = header.kind == Part::Ac3 && parts.len() > 1;
            let first = parts[0].1.len();
            let raw: Vec<u8> = parts.into_iter().flat_map(|p| p.1).collect();
            let kind = if header.kind != Part::Ac3 || mixed && self.allowed.has(Eac3) { Eac3 } else { Ac3 };
            if header.unsupported.is_some() || !self.allowed.has(kind) {
                return self.unsuited(position, raw);
            }
            if kind == Ac3 {
                let line = Line::new(Ac3, header.rate, 1);
                let code = 1 | u16::from(raw[5] & 7) << 8;
                let data = wrap(code, 8 * first, &[&raw[..first]], BLOCKS * SAMPLES * PAIR);
                self.held.clear();
                return Some(data.map(|data| Burst { line, position, data, raw }).ok_or(Unsuited));
            }
            // A period is always six blocks, in one or more frames.
            if self.held.is_empty() {
                (self.from, self.blocks) = (position, 0);
            }
            self.held.extend(raw);
            self.blocks += header.blocks;
            if self.blocks < BLOCKS {
                continue;
            }
            let line = Line::new(Eac3, header.rate, 4);
            let raw = std::mem::take(&mut self.held);
            let Some(data) = wrap(0x15, raw.len(), &[&raw], 4 * BLOCKS * SAMPLES * PAIR) else {
                return self.unsuited(position, raw);
            };
            return Some(Ok(Burst { line, position: self.from, data, raw }));
        }
    }

    fn dts(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        let Input::Dts(input) = &mut self.input else { return None };
        let split::Unit { core, more, position } = input.next(end)?;
        let Some((header, mut core)) = core else { return self.unsuited(position, more) };
        // The core is aligned to four bytes when something follows it.
        let raw = || [&core[..], &vec![0; if more.is_empty() { 0 } else { core.len().wrapping_neg() % 4 }], &more].concat();
        let samples = 32 * header.slots;
        let code = match samples {
            512 => 0x0b,
            1024 => 0x0c,
            2048 => 0x0d,
            _ => 0,
        };
        let known = matches!(header.rate, 32_000 | 44_100 | 48_000) && code != 0;
        if !more.is_empty() && self.allowed.has(DtsHd) && known {
            let lossless = substream::parts(&more).is_some_and(|p| p.lossless.is_some());
            // The lossless part can take more than a pair of channels holds.
            let line = Line::new(DtsHd, header.rate, if lossless { 16 } else { 4 });
            if self.high.is_none_or(|h| h.format.channels < line.format.channels) {
                self.high = Some(line);
            }
        }
        if let Some(line) = self.high.filter(|l| known && self.allowed.has(DtsHd) && l.format.rate.is_multiple_of(header.rate)) {
            let raw = raw();
            let times = line.format.rate as usize * line.format.channels / 2 / header.rate as usize;
            let period = samples * times;
            // If it is too much, only the core goes along that one time.
            let data = [&raw, &core].into_iter().find_map(|sound| high(sound, period));
            return Some(data.map(|data| Burst { line, position, data, raw: raw.clone() }).ok_or(Unsuited));
        }
        if !known || !(self.allowed.has(Dts) || self.allowed.has(DtsHd)) {
            let raw = raw();
            return self.unsuited(position, raw);
        }
        let raw = raw();
        if core.len() % 2 != 0 {
            core.push(0);
        }
        let line = Line::new(Dts, header.rate, 1);
        let size = samples * PAIR;
        // The audio from a DTS CD fills the whole period, and is its own sync mark.
        let data = if core.len() == size {
            swap(&mut core);
            Some(core)
        } else {
            wrap(code, 8 * core.len(), &[&core], size)
        };
        match data {
            Some(data) => Some(Ok(Burst { line, position, data, raw })),
            None => self.unsuited(position, raw),
        }
    }

    fn truehd(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        let Input::TrueHd(input, mat) = &mut self.input else { return None };
        loop {
            if let Some(burst) = mat.ready.pop() {
                return Some(Ok(burst));
            }
            match input.next(end) {
                Some(unit) if unit.header.truehd && self.allowed.has(TrueHd) => mat.add(&unit),
                Some(unit) => {
                    let raw = [std::mem::take(&mut mat.raw), unit.data].concat();
                    return self.unsuited(unit.position, raw);
                }
                None if end && !mat.raw.is_empty() => mat.finish(),
                None => return None,
            }
        }
    }
}

/// DTS-HD has a small header of its own in the period, and states the length so that the next period
/// starts on an even 16 bytes.
fn high(sound: &[u8], period: usize) -> Option<Vec<u8>> {
    const START: [u8; 10] = [1, 0, 0, 0, 0, 0, 0, 0, 0xfe, 0xfe];
    let code = (period / 512).ilog2() as u16;
    if !(512..=16_384).contains(&period) || !period.is_power_of_two() {
        return None;
    }
    let length = START.len() + 2 + sound.len();
    let size = u16::try_from(sound.len()).ok()?.to_be_bytes();
    wrap(0x11 | code << 8, (length + 8).next_multiple_of(16) - 8, &[&START, &size, sound], period * PAIR)
}

/// TrueHD goes in frames of 20 ms with fixed marks at the start, middle and end. Each frame of audio
/// is placed where its own time says, so that the receiver's buffer is enough.
struct Mat {
    /// The period being filled, and how far.
    out: Vec<u8>,
    at: usize,
    /// Where in the period the next frame would be if it came at an even pace, and the time of the
    /// previous frame.
    due: i64,
    timing: Option<u16>,
    /// The audio that is waiting, and where it began.
    raw: Vec<u8>,
    from: u64,
    line: Option<Line>,
    /// Latest first. One frame cannot fill more than two periods.
    ready: Vec<Burst>,
}

const MAT: usize = 61_440;
/// The marks, and where they are in the period.
const MARKS: [(usize, &[u8]); 3] = [
    (PREAMBLE, &[0x07, 0x9e, 0x00, 0x03, 0x84, 0x01, 0x01, 0x01, 0x80, 0x00, 0x56, 0xa5, 0x3b, 0xf4, 0x81, 0x83, 0x49, 0x80, 0x77, 0xe0]),
    (PREAMBLE + 30_708, &[0xc3, 0xc1, 0x42, 0x49, 0x3b, 0xfa, 0x82, 0x83, 0x49, 0x80, 0x77, 0xe0]),
    (PREAMBLE + 61_408, &[0xc3, 0xc2, 0xc0, 0xc4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x97, 0x11]),
];
/// This is how far one frame of audio lasts at an even pace.
const SHARE: i64 = 2560;

impl Mat {
    fn new() -> Self {
        Self { out: Self::empty(), at: 0, due: PREAMBLE as i64, timing: None, raw: Vec::new(), from: 0, line: None, ready: Vec::new() }
    }

    fn empty() -> Vec<u8> {
        let mut out = vec![0; MAT];
        out[..PREAMBLE].copy_from_slice(&preamble(0x16, MAT - 16));
        MARKS.iter().for_each(|(at, mark)| out[*at..at + mark.len()].copy_from_slice(mark));
        out
    }

    fn add(&mut self, unit: &mlp::Unit) {
        if let Some(last) = self.timing.replace(unit.timing) {
            let passed = i64::from(unit.timing.wrapping_sub(last)) * SHARE / unit.header.samples as i64;
            self.due += passed;
            // The time has jumped: count from here instead.
            if !(0..MAT as i64 / 2).contains(&(self.due - self.at as i64)) {
                self.due = self.at as i64;
            }
        }
        // If space is tight, the frame goes directly after the previous one.
        while self.due >= MAT as i64 {
            self.turn();
        }
        self.at = self.at.max(self.due as usize);
        if self.raw.is_empty() {
            self.from = unit.position;
        }
        self.line = Some(Line::new(TrueHd, unit.header.rate / (unit.header.samples as u32 / 40), 16));
        self.raw.extend(&unit.data);
        let mut data = &unit.data[..];
        while !data.is_empty() {
            // Up to the next mark, which must not be overwritten.
            let mark = MARKS.iter().find(|(at, mark)| self.at < at + mark.len());
            match mark {
                None => self.turn(),
                Some((at, mark)) if self.at >= *at || self.at < PREAMBLE => self.at = at + mark.len(),
                Some((at, _)) => {
                    let (now, rest) = data.split_at(data.len().min(at - self.at));
                    self.out[self.at..self.at + now.len()].copy_from_slice(now);
                    self.at += now.len();
                    data = rest;
                }
            }
        }
    }

    /// The period is full.
    fn turn(&mut self) {
        let mut data = std::mem::replace(&mut self.out, Self::empty());
        swap(&mut data);
        (self.at, self.due) = (self.at.saturating_sub(MAT), self.due - MAT as i64);
        if let Some(line) = self.line {
            self.ready.insert(0, Burst { line, position: self.from, data, raw: std::mem::take(&mut self.raw) });
        }
    }

    /// The last period does not get full.
    fn finish(&mut self) {
        self.turn();
        *self = Self { ready: std::mem::take(&mut self.ready), ..Self::new() };
    }
}
