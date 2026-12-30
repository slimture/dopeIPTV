//! AAC (ISO 14496-3 and 13818-7), the usual audio in digital TV.
//! Written from the standard; the tables are the standard's own.
//!
//! The channels are output interleaved in the order: front left, front right, center,
//! LFE, back left, back right, left of center, right of center, back center,
//! side left, side right. Those that are missing are skipped. It is the order of the WAV file and
//! FFmpeg. `Decoder::speakers` says which ones are included.
//!
//! HE-AAC shows in the stream and doubles the rate. With PS a single channel becomes
//! stereo. `Format` comes with every frame and can therefore change.
mod channel;
mod config;
mod dct;
mod decode;
mod encode;
mod filterbank;
mod notes;
mod ps;
#[doc(hidden)]
pub mod ps_tables;
mod qmf;
mod sbr;
#[doc(hidden)]
pub mod sbr_bands;
#[doc(hidden)]
pub mod sbr_tables;
#[doc(hidden)]
pub mod huffman;
#[doc(hidden)]
pub mod tables;

pub use super::mp2::Format;
#[doc(hidden)]
pub use channel::Broken;
pub use config::Speaker;
pub use encode::Encoder;
use config::{Config, ConfigError, Sbr};
use decode::Core;
use huffman::Bits;
use super::layout::Levels;
use std::collections::VecDeque;

pub const FRAME_SAMPLES: usize = 1024;

/// Things we recognize but do not decode. Then there is no audio at all.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Unsupported {
    /// The description that comes with the file is broken.
    Config,
    /// Something other than LC, HE-AAC and HE-AACv2, with the standard's number.
    ObjectType(u8),
    /// 960 values per frame, as in digital radio.
    FrameLength,
    /// A speaker layout whose order we do not know.
    Channels,
    /// Several programs or layers in the same LATM stream.
    Multiplex,
}

impl std::fmt::Display for Unsupported {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::Config => write!(f, "the description of the AAC sound can't be read"),
            Self::ObjectType(kind) => write!(f, "AAC of type {kind} is not supported"),
            Self::FrameLength => write!(f, "AAC with 960 values per frame is not supported"),
            Self::Channels => write!(f, "AAC with an unknown speaker layout is not supported"),
            Self::Multiplex => write!(f, "LATM with several programs or layers is not supported"),
        }
    }
}

impl std::error::Error for Unsupported {}

/// How the frames are wrapped.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Framing {
    /// Stream type 0x0f in TS, and .aac files.
    Adts,
    /// Stream type 0x11 in TS: LATM in LOAS.
    Latm,
}

enum Input {
    Adts,
    Latm { synced: bool, mux: Option<Mux> },
    /// Whole frames, as in MKV and MP4.
    Raw(VecDeque<Vec<u8>>),
}

pub struct Decoder {
    input: Input,
    buffer: Vec<u8>,
    /// The latest header in ADTS.
    header: Option<Header>,
    core: Option<Core>,
    ready: VecDeque<(Format, Vec<f32>)>,
    unsupported: Option<Unsupported>,
    pub frames: u64,
    /// Where in everything fed in the latest frame started.
    pub position: u64,
    /// Bytes that have left the buffer.
    taken: u64,
    /// Bytes that were not a whole frame.
    pub skipped: u64,
    /// Frames that were broken and became silence, or lost their high frequencies.
    pub damaged: u64,
    /// Use the broadcaster's leveling of loud and quiet.
    pub compression: bool,
}

#[derive(Debug, Clone, Copy)]
struct Header {
    /// Type, rate and channels. If they change it is a new stream.
    kind: (u8, u8, u8),
    crc: bool,
    size: usize,
    blocks: usize,
}

impl Header {
    const SIZE: usize = 7;

    fn parse(d: &[u8]) -> Option<Self> {
        if d.len() < Self::SIZE || d[0] != 0xff || d[1] & 0xf6 != 0xf0 {
            return None;
        }
        let crc = d[1] & 1 == 0;
        let header = Self {
            kind: (d[2] >> 6, d[2] >> 2 & 15, (d[2] & 1) << 2 | d[3] >> 6),
            crc,
            size: usize::from(d[3] & 3) << 11 | usize::from(d[4]) << 3 | usize::from(d[5] >> 5),
            blocks: usize::from(d[6] & 3) + 1,
        };
        let smallest = Self::SIZE + if crc { 2 } else { 0 };
        (usize::from(header.kind.1) < tables::RATES.len() && header.size > smallest).then_some(header)
    }

    fn config(&self) -> Result<Config, Unsupported> {
        let (kind, rate, channels) = self.kind;
        if kind != 1 {
            return Err(Unsupported::ObjectType(kind + 1));
        }
        Ok(Config { rate: tables::RATES[usize::from(rate)], sbr: Sbr::Unknown, ps: false, layout: config::standard(channels) })
    }
}

/// The part of LATM that applies until something new is said.
#[derive(Clone)]
struct Mux {
    config: Config,
    frames: u32,
}

impl Decoder {
    pub fn new(framing: Framing) -> Self {
        Self::with(match framing {
            Framing::Adts => Input::Adts,
            Framing::Latm => Input::Latm { synced: false, mux: None },
        })
    }

    /// For MKV and MP4. `config` is AudioSpecificConfig, and every `push` must
    /// be a whole frame.
    pub fn raw(config: &[u8]) -> Result<Self, Unsupported> {
        let config = Config::read(&mut Bits::new(config), true).map_err(|e| match e {
            ConfigError::Unsupported(what) => what,
            ConfigError::Broken => Unsupported::Config,
        })?;
        let mut decoder = Self::with(Input::Raw(VecDeque::new()));
        decoder.core = Some(Core::new(config));
        Ok(decoder)
    }

    fn with(input: Input) -> Self {
        Self {
            input,
            buffer: Vec::new(),
            header: None,
            core: None,
            ready: VecDeque::new(),
            unsupported: None,
            frames: 0,
            position: 0,
            taken: 0,
            skipped: 0,
            damaged: 0,
            compression: false,
        }
    }

    /// Something was lost: start over at the next whole frame.
    pub fn reset(&mut self) {
        self.skipped += self.buffer.len() as u64;
        self.taken += self.buffer.len() as u64;
        self.buffer.clear();
        self.ready.clear();
        self.header = None;
        match &mut self.input {
            Input::Adts => {}
            Input::Latm { synced, .. } => *synced = false,
            Input::Raw(frames) => self.taken += frames.drain(..).map(|f| f.len() as u64).sum::<u64>(),
        }
        if let Some(core) = &mut self.core {
            core.reset();
        }
    }

    pub fn push(&mut self, data: &[u8]) {
        match &mut self.input {
            Input::Raw(frames) => frames.push_back(data.to_vec()),
            _ => self.buffer.extend_from_slice(data),
        }
    }

    /// Why there is no audio, if the stream is of a kind we cannot handle.
    pub fn unsupported(&self) -> Option<Unsupported> {
        self.unsupported
    }

    /// The speakers in the order they are interleaved, for the latest frame.
    pub fn speakers(&self) -> Vec<Speaker> {
        self.core.as_ref().map(Core::speakers).unwrap_or_default()
    }

    /// The broadcaster's levels for stereo, if they are stated.
    pub fn levels(&self) -> Option<Levels> {
        self.core.as_ref()?.notes.levels
    }

    /// Speech is this many decibels below full scale, if it is stated.
    pub fn program_level(&self) -> Option<f32> {
        self.core.as_ref()?.notes.program
    }

    /// The part of the leveling that remains to be done on the whole audio, in decibels.
    pub fn dynamics(&self) -> f32 {
        self.core.as_ref().map_or(0.0, Core::dynamics)
    }

    /// The next frame, with the channels interleaved. `end` when nothing more is coming.
    pub fn next_frame(&mut self, end: bool) -> Option<(Format, Vec<f32>)> {
        loop {
            if let Some(frame) = self.ready.pop_front() {
                self.frames += 1;
                return Some(frame);
            }
            let result = match &mut self.input {
                Input::Adts => {
                    let (header, frame) = self.next_adts(end)?;
                    self.decode_adts(header, &frame)
                }
                Input::Latm { .. } => {
                    let frame = self.next_latm(end)?;
                    self.decode_latm(&frame)
                }
                Input::Raw(frames) => {
                    let frame = frames.pop_front()?;
                    self.position = self.taken;
                    self.taken += frame.len() as u64;
                    self.decode(&mut Bits::new(&frame))
                }
            };
            self.unsupported = result.err();
        }
    }

    fn decode(&mut self, bits: &mut Bits) -> Result<(), Unsupported> {
        let Some(core) = &mut self.core else { return Ok(()) };
        core.compression = self.compression;
        self.ready.extend(core.frame(bits, &mut self.damaged)?);
        Ok(())
    }

    fn configure(&mut self, config: &Config) {
        // The layout can have come in the audio, then it is not new.
        let same = |core: &Core| {
            let old = core.config();
            (old.rate, old.sbr, old.ps) == (config.rate, config.sbr, config.ps)
                && (config.layout.is_none() && old.layout.iter().flatten().any(|p| p.tag.is_some())
                    || old.layout == config.layout)
        };
        if !self.core.as_ref().is_some_and(same) {
            self.core = Some(Core::new(config.clone()));
        }
    }

    /// Takes out the next whole frame. `size` gives the length of the frame if a header starts here,
    /// and `follows` whether what comes after the frame is also right.
    fn next_whole<T>(
        &mut self,
        end: bool,
        least: usize,
        parse: impl Fn(&[u8]) -> Option<(T, usize)>,
        known: impl Fn(&T) -> bool,
        follows: impl Fn(&T, &T) -> bool,
    ) -> Option<(T, Vec<u8>)> {
        let mut at = 0;
        let mut found = None;
        while at + least <= self.buffer.len() {
            let Some((header, size)) = parse(&self.buffer[at..]) else {
                at += 1;
                continue;
            };
            let next = at + size;
            if next > self.buffer.len() {
                if end {
                    at += 1;
                    continue;
                }
                break;
            }
            // Without sync one header is not enough: the next frame must follow directly.
            if !known(&header) {
                match self.buffer.get(next..next + least) {
                    Some(_) if parse(&self.buffer[next..]).is_some_and(|(h, _)| follows(&header, &h)) => {}
                    None if end && next == self.buffer.len() => {}
                    None if !end => break,
                    _ => {
                        at += 1;
                        continue;
                    }
                }
            }
            found = Some((header, next));
            break;
        }
        self.skipped += at as u64;
        let Some((header, next)) = found else {
            self.buffer.drain(..at);
            self.taken += at as u64;
            return None;
        };
        self.position = self.taken + at as u64;
        self.taken += next as u64;
        Some((header, self.buffer.drain(..next).skip(at).collect()))
    }

    fn next_adts(&mut self, end: bool) -> Option<(Header, Vec<u8>)> {
        let old = self.header.map(|h| h.kind);
        let found = self.next_whole(
            end,
            Header::SIZE,
            |d| Header::parse(d).map(|h| (h, h.size)),
            |h| old == Some(h.kind),
            |a, b| a.kind == b.kind,
        )?;
        self.header = Some(found.0);
        Some(found)
    }

    fn decode_adts(&mut self, header: Header, frame: &[u8]) -> Result<(), Unsupported> {
        self.configure(&header.config()?);
        // The checksums are skipped: they only cover parts of the frame.
        let mut start = Header::SIZE;
        if header.crc {
            start += 2 * header.blocks;
        }
        for _ in 0..header.blocks {
            let mut bits = Bits::new(frame.get(start..).unwrap_or(&[]));
            let damaged = self.damaged;
            self.decode(&mut bits)?;
            if self.damaged > damaged {
                // We do not know where the next part starts, but the timing must be right.
                start = frame.len();
            } else {
                start += bits.position() / 8 + if header.crc && header.blocks > 1 { 2 } else { 0 };
            }
        }
        Ok(())
    }

    fn next_latm(&mut self, end: bool) -> Option<Vec<u8>> {
        let Input::Latm { synced, .. } = self.input else { return None };
        let found = self.next_whole(
            end,
            3,
            |d| {
                let sync = d.len() >= 3 && d[0] == 0x56 && d[1] & 0xe0 == 0xe0;
                sync.then(|| ((), 3 + (usize::from(d[1] & 0x1f) << 8 | usize::from(d[2]))))
            },
            |()| synced,
            |(), ()| true,
        );
        let Input::Latm { synced, .. } = &mut self.input else { return None };
        if let Some((_, frame)) = found {
            // After a sync error the next frame must be checked again.
            *synced = self.buffer.len() < 2 || self.buffer[0] == 0x56 && self.buffer[1] & 0xe0 == 0xe0;
            return Some(frame);
        }
        None
    }

    fn decode_latm(&mut self, frame: &[u8]) -> Result<(), Unsupported> {
        let Input::Latm { mux, .. } = &mut self.input else { return Ok(()) };
        let mut bits = Bits::new(&frame[3..]);
        if !bits.flag() {
            match Mux::read(&mut bits) {
                Ok(new) => *mux = Some(new),
                Err(ConfigError::Unsupported(what)) => {
                    *mux = None;
                    return Err(what);
                }
                Err(ConfigError::Broken) => {
                    self.damaged += 1;
                    if let Some(core) = &mut self.core {
                        self.ready.extend(core.silence());
                    }
                    return Ok(());
                }
            }
        }
        // In the middle of a stream: wait for it to say what it is.
        let Some(mux) = mux.clone() else { return Ok(()) };
        self.configure(&mux.config);
        for _ in 0..mux.frames {
            let mut size = 0;
            loop {
                let part = bits.take(8) as usize;
                size += part;
                if part != 255 {
                    break;
                }
            }
            // The frame does not start on a whole byte.
            let part = bits.copy(8 * size);
            self.decode(&mut Bits::new(&part))?;
        }
        Ok(())
    }
}

impl Mux {
    fn read(bits: &mut Bits) -> Result<Self, ConfigError> {
        let value = |bits: &mut Bits| {
            let count = bits.take(2);
            (0..=count).fold(0u32, |v, _| v << 8 | bits.take(8)) as usize
        };
        let new = bits.flag();
        if new && bits.flag() {
            return Err(ConfigError::Unsupported(Unsupported::Multiplex));
        }
        if new {
            value(bits);
        }
        let together = bits.flag();
        let frames = bits.take(6) + 1;
        let (programs, layers) = (bits.take(4), bits.take(3));
        if !together || programs > 0 || layers > 0 {
            return Err(ConfigError::Unsupported(Unsupported::Multiplex));
        }
        let config = if new {
            let size = value(bits);
            let part = bits.copy(size);
            Config::read(&mut Bits::new(&part), true)?
        } else {
            Config::read(bits, false)?
        };
        if bits.take(3) != 0 {
            return Err(ConfigError::Unsupported(Unsupported::Multiplex));
        }
        bits.skip(8);
        if bits.flag() {
            // Other data at the end of the frame, which we do not touch.
            if new {
                value(bits);
            } else {
                while bits.flag() {
                    bits.skip(8);
                }
                bits.skip(8);
            }
        }
        if bits.flag() {
            bits.skip(8);
        }
        if bits.overrun() { Err(ConfigError::Broken) } else { Ok(Self { config, frames }) }
    }
}
