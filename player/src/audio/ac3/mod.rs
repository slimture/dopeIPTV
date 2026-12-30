//! AC-3 and E-AC-3 (Dolby Digital and Dolby Digital Plus), the usual
//! surround sound in TV. Written from ATSC A/52, in the form of ETSI TS 102 366.
//!
//! The channels come in the same order as from FFmpeg: front left and right,
//! center, bass, back pair, back center, sides. So for example
//! - 1+1 and 2/0: left, right
//! - 3/2 with bass (5.1): left, right, center, bass, side left, side right
//! - 7.1: left, right, center, bass, back left, back right, side left, side right
//!
//! `Format::speakers` gives the order for all of them.
mod alloc;
pub(super) mod bits;
mod encode;
mod frame;
pub(crate) mod header;
mod spectrum;
mod tables;
#[cfg(test)]
mod tests;
mod transform;
mod vectors;

pub use encode::Encoder;
use frame::Audio;
use header::{Header, Kind, crc};
use transform::Transform;

const BLOCK: usize = 256;
/// One independent substream and at most eight belonging to it.
const MAX_PARTS: usize = 9;

/// In the order they are output.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Speaker {
    FrontLeft,
    FrontRight,
    FrontCenter,
    LowFrequency,
    BackLeft,
    BackRight,
    FrontLeftOfCenter,
    FrontRightOfCenter,
    BackCenter,
    SideLeft,
    SideRight,
    TopCenter,
    TopFrontLeft,
    TopFrontCenter,
    TopFrontRight,
    WideLeft,
    WideRight,
    SurroundDirectLeft,
    SurroundDirectRight,
    LowFrequency2,
    TopSideLeft,
    TopSideRight,
}

const SPEAKERS: [Speaker; 22] = {
    use Speaker::*;
    [
        FrontLeft, FrontRight, FrontCenter, LowFrequency, BackLeft, BackRight, FrontLeftOfCenter,
        FrontRightOfCenter, BackCenter, SideLeft, SideRight, TopCenter, TopFrontLeft, TopFrontCenter,
        TopFrontRight, WideLeft, WideRight, SurroundDirectLeft, SurroundDirectRight, LowFrequency2,
        TopSideLeft, TopSideRight,
    ]
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Format {
    pub rate: u32,
    pub channels: usize,
    /// Two separate programs, one in each channel (1+1).
    pub dual_mono: bool,
    mask: u32,
}

impl Format {
    fn new(rate: u32, speakers: impl Iterator<Item = Speaker>, dual_mono: bool) -> Self {
        let mask = speakers.fold(0, |m, s| m | 1u32 << s as u32);
        Self { rate, channels: mask.count_ones() as usize, dual_mono, mask }
    }

    /// The speakers in the order the samples are in.
    pub fn speakers(&self) -> impl Iterator<Item = Speaker> + use<> {
        let mask = self.mask;
        SPEAKERS.into_iter().filter(move |&s| mask >> s as u32 & 1 == 1)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    /// The stream is intact but uses something we cannot handle.
    Unsupported(&'static str),
    Damaged(&'static str),
    /// A value that no encoder may write, and where in the frame it was.
    Code(usize),
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::Unsupported(what) => write!(f, "not supported: {what}"),
            Self::Damaged(what) => write!(f, "broken frame: {what}"),
            Self::Code(at) => write!(f, "broken frame: impossible value at bit {at}"),
        }
    }
}

impl std::error::Error for Error {}

/// How strong the broadcaster wants the other channels in stereo (Lo/Ro).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Mix {
    pub center: f32,
    pub surround: f32,
    /// Zero if the broadcaster has not asked for bass in stereo.
    pub lfe: f32,
}

impl Default for Mix {
    /// The middle level, which the standard wants when the level cannot be read.
    fn default() -> Self {
        Self { center: header::MINUS_4_5, surround: 0.5, lfe: 0.0 }
    }
}

struct Noise {
    state: u32,
    on: bool,
}

impl Noise {
    /// Evenly distributed between -1 and 1.
    fn next(&mut self) -> f32 {
        if !self.on {
            return 0.0;
        }
        self.state = self.state.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        self.state as i32 as f32 / 2_147_483_648.0
    }

    fn dither(&mut self) -> f32 {
        self.next() * std::f32::consts::FRAC_1_SQRT_2
    }

    /// With a power of one.
    fn unit(&mut self) -> f32 {
        self.next() * 1.732_050_8
    }
}

pub struct Decoder {
    buffer: Vec<u8>,
    start: usize,
    transform: Transform,
    /// What is to be added to the next block, for each speaker.
    delays: Vec<[f32; BLOCK]>,
    noise: Noise,
    format: Option<Format>,
    /// The rate in the latest frame, when we know where the next one starts.
    locked: Option<u32>,
    /// The parts of the program, waiting for possible further channels.
    parts: Vec<(Header, Vec<u8>, bool)>,
    /// Whether more channels can come after the independent part.
    expects: bool,
    /// Which program is to be heard when the stream has several.
    pub program: u8,
    /// Include channels beyond 5.1. Without them you get the broadcaster's own 5.1 mix.
    pub extensions: bool,
    /// How much of the broadcaster's leveling is used, from 0 to 1.
    pub compression: f32,
    /// Noise where the broadcaster has saved bits. Off only for comparisons.
    pub dither: bool,
    /// The levels for the latest frame, for `downmix`.
    pub mix: Mix,
    /// Speech is this many decibels below full scale (dialnorm), in the latest frame.
    pub dialogue: Option<u8>,
    pub frames: u64,
    /// Where in everything fed in the latest frame started.
    pub position: u64,
    /// Bytes that have left the buffer.
    drained: u64,
    /// Frames that became silence because they were broken.
    pub damaged: u64,
    /// Bytes that were not a whole frame.
    pub skipped: u64,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self {
            buffer: Vec::new(),
            start: 0,
            transform: Transform::new(),
            delays: vec![[0.0; BLOCK]; SPEAKERS.len()],
            noise: Noise { state: 1, on: true },
            format: None,
            locked: None,
            parts: Vec::new(),
            expects: true,
            program: 0,
            extensions: true,
            compression: 1.0,
            dither: true,
            mix: Mix::default(),
            dialogue: None,
            frames: 0,
            position: 0,
            drained: 0,
            damaged: 0,
            skipped: 0,
        }
    }

    /// Something was lost: start over at the next whole frame.
    pub fn reset(&mut self) {
        let waiting: usize = self.parts.iter().map(|p| p.1.len()).sum();
        self.skipped += (waiting + self.buffer.len() - self.start) as u64;
        self.drained += self.buffer.len() as u64;
        self.buffer.clear();
        self.start = 0;
        self.parts.clear();
        self.expects = true;
        self.format = None;
        self.locked = None;
        self.delays.fill([0.0; BLOCK]);
    }

    /// What is fed in but has not been output yet, from the frame at `next_parts`.
    pub(crate) fn rest(&self) -> Vec<u8> {
        let waiting = self.parts.iter().flat_map(|p| &p.1);
        waiting.chain(&self.buffer[self.start..]).copied().collect()
    }

    pub fn push(&mut self, data: &[u8]) {
        if self.start > self.buffer.len() / 2 {
            self.drained += self.start as u64;
            self.buffer.drain(..self.start);
            self.start = 0;
        }
        self.buffer.extend_from_slice(data);
    }

    /// The next frame, with the channels interleaved. `end` when nothing more is coming.
    /// Broken frames become silence; an error means that the frame cannot be played.
    pub fn next_frame(&mut self, end: bool) -> Option<Result<(Format, Vec<f32>), Error>> {
        self.next_parts(end).map(|parts| self.play(parts))
    }

    /// The next frame without decoding it: the parts of the program, and whether each one is intact.
    pub(crate) fn next_parts(&mut self, end: bool) -> Option<Vec<(Header, Vec<u8>, bool)>> {
        loop {
            if !self.parts.is_empty() && self.complete(end)? {
                let parts = std::mem::take(&mut self.parts);
                self.expects = parts.len() > 1;
                return Some(parts);
            }
            let (header, data, whole) = self.next_part(end)?;
            let wanted = match header.kind {
                Kind::Dependent => !self.parts.is_empty() && self.extensions && self.parts.len() < MAX_PARTS,
                _ => header.id == self.program,
            };
            // Channels that appeared in the middle of the stream are included from the next frame.
            self.expects |= header.kind == Kind::Dependent;
            if wanted {
                if self.parts.is_empty() {
                    self.position = self.drained + (self.start - data.len()) as u64;
                }
                self.parts.push((header, data, whole));
            }
        }
    }

    /// Does the program have all its parts? No answer if it is not possible to know yet.
    fn complete(&self, end: bool) -> Option<bool> {
        if !self.expects || !self.extensions {
            return Some(true);
        }
        let rest = &self.buffer[self.start..];
        if rest.len() < Header::BYTES && !end {
            return None;
        }
        Some(Header::parse(rest).is_none_or(|h| h.kind != Kind::Dependent || end && h.size > rest.len()))
    }

    /// The next whole frame from the buffer, and whether its checksum is right.
    fn next_part(&mut self, end: bool) -> Option<(Header, Vec<u8>, bool)> {
        let data = &self.buffer[self.start..];
        let mut at = 0;
        let mut found = None;
        while at + Header::BYTES <= data.len() {
            let Some(header) = Header::parse(&data[at..]) else {
                at += 1;
                continue;
            };
            let Some(frame) = data.get(at..at + header.size) else {
                if end {
                    at += 1;
                    continue;
                }
                break;
            };
            if crc(&frame[2..]) == 0 {
                found = Some((header, true));
                break;
            }
            // Broken, but in the right place if the next frame follows directly.
            if self.locked == Some(header.rate) {
                let next = &data[at + header.size..];
                if Header::parse(next).is_some_and(|h| h.rate == header.rate) || end && next.is_empty() {
                    found = Some((header, false));
                    break;
                }
                if next.len() < Header::BYTES && !end {
                    break;
                }
            }
            at += 1;
        }
        if found.is_none() && end {
            at = data.len();
        }
        self.skipped += at as u64;
        self.start += at;
        let (header, whole) = found?;
        let data = self.buffer[self.start..self.start + header.size].to_vec();
        self.start += header.size;
        self.locked = Some(header.rate);
        Some((header, data, whole))
    }

    fn play(&mut self, parts: Vec<(Header, Vec<u8>, bool)>) -> Result<(Format, Vec<f32>), Error> {
        self.frames += 1;
        self.noise.on = self.dither;
        let decoded = if parts.iter().all(|p| p.2) {
            parts.iter().map(|(h, data, _)| frame::decode(h, data, &mut self.noise)).collect()
        } else {
            Err(Error::Damaged("the checksum does not match"))
        };
        let (first, blocks) = (parts[0].0, parts[0].0.blocks);
        let decoded: Result<Vec<Audio>, Error> = decoded.and_then(|list: Vec<Audio>| {
            let same = parts.iter().all(|(h, ..)| (h.blocks, h.rate) == (blocks, first.rate));
            if same { Ok(list) } else { Err(Error::Damaged("the parts differ in length")) }
        });
        match decoded {
            Ok(list) => Ok(self.synthesize(first.rate, blocks, &list)),
            Err(Error::Unsupported(what)) => {
                self.delays.fill([0.0; BLOCK]);
                Err(Error::Unsupported(what))
            }
            Err(error) => {
                self.damaged += 1;
                match self.format {
                    Some(format) if format.rate == first.rate => Ok((format, self.silence(format, blocks))),
                    _ => Err(error),
                }
            }
        }
    }

    fn synthesize(&mut self, rate: u32, blocks: usize, list: &[Audio]) -> (Format, Vec<f32>) {
        // Later parts replace channels that already exist (E.2.8.2).
        let mut sources = [None; SPEAKERS.len()];
        for (part, audio) in list.iter().enumerate() {
            for (channel, &speaker) in audio.info.speakers.iter().enumerate() {
                sources[speaker as usize] = Some((part, channel));
            }
        }
        let used = SPEAKERS.into_iter().filter(|&s| sources[s as usize].is_some());
        let format = Format::new(rate, used, list.len() == 1 && list[0].info.mode == 0);
        self.mix = list[0].info.mix;
        self.dialogue = Some(list[0].info.dialogue);
        // The last part carries the leveling for all of them (E.2.8.5).
        let gains = &list[list.len() - 1].gains;
        let mut pcm = vec![0.0; blocks * BLOCK * format.channels];
        let mut index = 0;
        for (source, delay) in sources.iter().zip(&mut self.delays) {
            let Some((part, channel)) = *source else {
                *delay = [0.0; BLOCK];
                continue;
            };
            for block in 0..blocks {
                let (values, short) = list[part].block(block, channel);
                let gain = gains[block][usize::from(format.dual_mono && channel == 1)];
                let gain = if self.compression == 0.0 { 1.0 } else { gain.powf(self.compression) };
                let out = &mut pcm[block * BLOCK * format.channels + index..];
                self.transform.run(values, short, gain, delay, out, format.channels);
            }
            index += 1;
        }
        self.format = Some(format);
        (format, pcm)
    }

    /// Fades out what was in progress, so that there is no click.
    fn silence(&mut self, format: Format, blocks: usize) -> Vec<f32> {
        let mut pcm = vec![0.0; blocks * BLOCK * format.channels];
        for (index, speaker) in format.speakers().enumerate() {
            let delay = &mut self.delays[speaker as usize];
            for (n, value) in std::mem::replace(delay, [0.0; BLOCK]).into_iter().enumerate() {
                pcm[n * format.channels + index] = 2.0 * value;
            }
        }
        pcm
    }
}

/// To ordinary stereo (Lo/Ro, 6.8.2) with the broadcaster's levels. Everything is lowered equally
/// so that the sum never exceeds one, except for the bass.
pub fn downmix(format: &Format, mix: &Mix, pcm: &[f32]) -> Vec<f32> {
    let places: Vec<_> = format.speakers().map(super::mix::Place::Dolby).collect();
    super::layout::apply(&super::layout::stereo(&places, Some(*mix), false), pcm)
}
