//! AAC (ISO 14496-3 och 13818-7), det vanliga ljudet i digital-tv.
//! Skriven efter standarden; tabellerna är standardens egna.
//!
//! Kanalerna lämnas ut varvade i ordningen: vänster fram, höger fram, mitten,
//! LFE, vänster bak, höger bak, vänster om mitten, höger om mitten, mitten bak,
//! vänster sida, höger sida. De som saknas hoppas över. Det är WAV-filens och
//! FFmpegs ordning. `Decoder::speakers` säger vilka som är med.
//!
//! HE-AAC märks i strömmen och ger dubbla takten. Med PS blir en ensam kanal
//! stereo. `Format` följer med varje ram och kan alltså ändras.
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

/// Sådant vi känner igen men inte avkodar. Då blir det inget ljud alls.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Unsupported {
    /// Beskrivningen som följer med filen är trasig.
    Config,
    /// Något annat än LC, HE-AAC och HE-AACv2, med standardens nummer.
    ObjectType(u8),
    /// 960 värden per ram, som i digitalradio.
    FrameLength,
    /// En uppställning av högtalare som vi inte vet ordningen på.
    Channels,
    /// Flera program eller lager i samma LATM-ström.
    Multiplex,
}

impl std::fmt::Display for Unsupported {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::Config => write!(f, "beskrivningen av AAC-ljudet går inte att läsa"),
            Self::ObjectType(kind) => write!(f, "AAC av typ {kind} stöds inte"),
            Self::FrameLength => write!(f, "AAC med 960 värden per ram stöds inte"),
            Self::Channels => write!(f, "AAC med okänd uppställning av högtalare stöds inte"),
            Self::Multiplex => write!(f, "LATM med flera program eller lager stöds inte"),
        }
    }
}

impl std::error::Error for Unsupported {}

/// Hur ramarna är inslagna.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Framing {
    /// Strömtyp 0x0f i TS, och .aac-filer.
    Adts,
    /// Strömtyp 0x11 i TS: LATM i LOAS.
    Latm,
}

enum Input {
    Adts,
    Latm { synced: bool, mux: Option<Mux> },
    /// Hela ramar, som i MKV och MP4.
    Raw(VecDeque<Vec<u8>>),
}

pub struct Decoder {
    input: Input,
    buffer: Vec<u8>,
    /// Det senaste huvudet i ADTS.
    header: Option<Header>,
    core: Option<Core>,
    ready: VecDeque<(Format, Vec<f32>)>,
    unsupported: Option<Unsupported>,
    pub frames: u64,
    /// Var i allt som matats in den senaste ramen började.
    pub position: u64,
    /// Bytes som har lämnat bufferten.
    taken: u64,
    /// Bytes som inte var en hel ram.
    pub skipped: u64,
    /// Ramar som var trasiga och blev tystnad, eller miste sina höga frekvenser.
    pub damaged: u64,
    /// Använd sändarens utjämning av starkt och svagt.
    pub compression: bool,
}

#[derive(Debug, Clone, Copy)]
struct Header {
    /// Typ, takt och kanaler. Ändras de är det en ny ström.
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

/// Det i LATM som gäller tills något nytt sägs.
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

    /// För MKV och MP4. `config` är AudioSpecificConfig, och varje `push` ska
    /// vara en hel ram.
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

    /// Något gick förlorat: börja om vid nästa hela ram.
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

    /// Varför det inte blir något ljud, om strömmen är av ett slag vi inte kan.
    pub fn unsupported(&self) -> Option<Unsupported> {
        self.unsupported
    }

    /// Högtalarna i den ordning de varvas, för den senaste ramen.
    pub fn speakers(&self) -> Vec<Speaker> {
        self.core.as_ref().map(Core::speakers).unwrap_or_default()
    }

    /// Sändarens nivåer för stereo, om de är sagda.
    pub fn levels(&self) -> Option<Levels> {
        self.core.as_ref()?.notes.levels
    }

    /// Så många decibel under fullt ligger talet, om det är sagt.
    pub fn program_level(&self) -> Option<f32> {
        self.core.as_ref()?.notes.program
    }

    /// Den del av utjämningen som återstår att göra på hela ljudet, i decibel.
    pub fn dynamics(&self) -> f32 {
        self.core.as_ref().map_or(0.0, Core::dynamics)
    }

    /// Nästa ram, med kanalerna varvade. `end` när inget mer kommer.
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
        // Uppställningen kan ha kommit i ljudet, då är den inte ny.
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

    /// Tar ut nästa hela ram. `size` ger ramens längd om ett huvud börjar här,
    /// och `follows` om det som kommer efter ramen också stämmer.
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
            // Utan takt räcker inte ett huvud: nästa ram ska följa direkt.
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
        // Kontrollsummorna hoppas över: de täcker bara delar av ramen.
        let mut start = Header::SIZE;
        if header.crc {
            start += 2 * header.blocks;
        }
        for _ in 0..header.blocks {
            let mut bits = Bits::new(frame.get(start..).unwrap_or(&[]));
            let damaged = self.damaged;
            self.decode(&mut bits)?;
            if self.damaged > damaged {
                // Var nästa del börjar vet vi inte, men tiden ska stämma.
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
            // Efter ett fel i takten ska nästa ram kontrolleras igen.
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
        // Mitt i en ström: vänta på att den berättar vad den är.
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
            // Ramen börjar inte på en hel byte.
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
            // Annan data i slutet av ramen, som vi inte rör.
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
