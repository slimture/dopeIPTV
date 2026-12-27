//! Gör om bilden till H.264 på väg till filen, och lägger resten av spåren rätt
//! bredvid: bilden kommer senare ut ur kodaren än den gick in.
mod pace;
mod pipe;
mod text;

use super::Unit;
use super::container::Format;
use super::options::Options;
use super::shape::Shape;
use super::timeline::SECOND;
use crate::demux::annexb::units;
use crate::demux::{Codec, Track};
use crate::video::h264::sps::Sps;
use crate::video::card::Choice;
use crate::video::{Decoder, VideoFormat};
use pipe::Pipe;
pub use pipe::rate;
use std::collections::VecDeque;
use std::sync::Arc;
use std::sync::atomic::AtomicBool;

pub use text::texts;

/// Vad som ska hända med bilden.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Way {
    /// Orörd.
    Same,
    /// Görs om när formatet inte tar den, när den inte är vanlig H.264, när den är
    /// större eller tätare än önskat, eller när en text ska brännas in.
    Fit,
    /// Alltid H.264.
    H264,
}

/// Hur bilden ska bli.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Pictures {
    /// Annars orörd, eller `Fit` när något av det andra är valt.
    pub way: Option<Way>,
    /// Bitar i sekunden. Annars efter storlek och takt.
    pub bitrate: Option<u32>,
    /// Högst så hög, och så bred att den ryms i 16:9.
    pub height: Option<usize>,
    /// Högst så många bilder i sekunden.
    pub rate: Option<u32>,
    /// Undertexten som ska brännas in, räknad från noll bland alla.
    pub burn: Option<usize>,
    pub threads: Option<usize>,
    /// Får grafikkortet avkoda? Bilderna går alltid genom datorns minne.
    pub card: Choice,
    /// Är det viktigast att hinna med? Annars avgör det som läses.
    pub live: Option<bool>,
}

impl Pictures {
    fn way(&self) -> Way {
        let more = self.height.is_some() || self.rate.is_some() || self.burn.is_some();
        self.way.unwrap_or(if more { Way::Fit } else { Way::Same })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Want {
    Copy,
    /// Det syns först i bilden om den behöver göras om.
    Look,
    Make,
}

pub fn want(track: &Track, format: Format, options: &Options) -> Want {
    if !track.codec.is_video() || matches!(format, Format::Wav | Format::Vtt) {
        return Want::Copy;
    }
    let wanted = &options.pictures;
    match wanted.way() {
        Way::Same => Want::Copy,
        Way::H264 => Want::Make,
        Way::Fit if track.codec != Codec::H264 || !format.takes(track) || wanted.burn.is_some() => Want::Make,
        Way::Fit => Want::Look,
    }
}

/// Undertexten som ska brännas in, som spår och sida.
pub fn burnt(tracks: &[Track], format: Format, options: &Options) -> Option<(u32, usize)> {
    let made = tracks.iter().any(|t| want(t, format, options) != Want::Copy);
    options.pictures.burn.filter(|_| made).and_then(|n| texts(tracks).get(n).copied())
}

/// Så som avkodaren vill ha paketen: H.264 och HEVC med startkoder och parametrar.
pub fn shape(track: &Track) -> Result<Shape, String> {
    match track.codec {
        Codec::H264 | Codec::Hevc | Codec::Mpeg2Video => Shape::new(track, Format::Mkv),
        codec if Decoder::can_play(codec) => Ok(Shape::untouched(track)),
        codec => Err(format!("{codec:?} kan inte avkodas, så bilden går inte att göra om")),
    }
}

/// Så som spåret ligger i filen när bilden har gjorts om.
pub fn made(track: &Track) -> Track {
    Track { codec: Codec::H264, private: Vec::new(), video: None, colour: None, frame_duration: None, ..track.clone() }
}

/// Är bilden i H.264 för stor, för tät, eller av en sort som bara få klarar?
pub fn is_over(data: &[u8], wanted: &Pictures) -> bool {
    let Some(sps) = units(data).into_iter().find(|u| u[0] & 31 == 7).and_then(|u| Sps::parse(u).ok()) else { return false };
    let (.., width, height) = sps.visible();
    let size = wanted.height.is_some_and(|h| height as usize > h || width as usize > (h * 16).div_ceil(9));
    let rate = wanted.rate.zip(sps.frame_rate()).is_some_and(|(most, (num, den))| f64::from(num) / f64::from(den.max(1)) > f64::from(most) * 1.02);
    size || rate || !matches!(sps.profile_idc, 66 | 77 | 88 | 100) || (sps.bit_depth_luma, sps.bit_depth_chroma, sps.chroma_format_idc) != (8, 8, 1)
}

/// Lagom många bitar i sekunden: 6 Mbit/s i 1080p25 och 8,5 i 1080p50.
fn bitrate(format: &VideoFormat) -> u32 {
    let size = (format.width * format.height) as f64 / (1920.0 * 1080.0);
    let rate = f64::from(format.rate.0) / f64::from(format.rate.1.max(1)) / 25.0;
    (6e6 * size.powf(0.75) * rate.sqrt()).clamp(300e3, 40e6) as u32
}

/// Det mesta av datorn, men inte allt: något ska vara kvar till det som spelas.
fn usual_threads() -> usize {
    std::thread::available_parallelism().map_or(2, |n| n.get() * 3 / 4).clamp(1, 8)
}

/// Så som kodaren ska arbeta.
#[derive(Clone)]
struct Wishes {
    bitrate: Option<u32>,
    height: Option<usize>,
    rate: Option<u32>,
    threads: usize,
    card: Choice,
    /// Hellre hoppa över bilder än komma efter.
    live: bool,
    /// Så långt är det mellan nyckelbilderna, i 90 kHz.
    segment: u64,
}

/// Bandet till den som skriver: om allt är avbrutet, och att något är klart.
#[derive(Clone)]
pub struct Link {
    pub stopped: Arc<AtomicBool>,
    pub wake: Arc<dyn Fn() + Send + Sync>,
}

impl Default for Link {
    fn default() -> Self {
        Self { stopped: Arc::default(), wake: Arc::new(|| {}) }
    }
}

/// Så länge väntar de andra spåren på bilden: när inget är på väg, och annars.
const EMPTY: i64 = 3 * SECOND;
const BUSY: i64 = 15 * SECOND;
/// Och så mycket som mest, i bytes.
const MOST: usize = 48 << 20;

#[derive(Default)]
pub struct Remake {
    wanted: Pictures,
    /// Bitarnas längd i HLS, i 90 kHz.
    piece: Option<f64>,
    pub link: Link,
    /// Kommer källan i sin egen takt?
    pub live: bool,
    pipe: Option<Pipe>,
    /// Spåret i filen som bilden går till.
    stream: usize,
    reader: text::Reader,
    made: VecDeque<Unit>,
    /// Det andra, i den ordning det ska ligga.
    waiting: VecDeque<(usize, Unit)>,
    bytes: usize,
    front: i64,
    last: Option<i64>,
}

impl Remake {
    pub fn new(format: Format, options: &Options) -> Self {
        // Lite före gränsen, för nyckelbilden är den första bilden efter den tiden.
        let piece = options.most.map_or(options.segment, |most| options.segment.min(most - most.min(1.0) / 10.0));
        Self { wanted: options.pictures.clone(), piece: (format == Format::Hls).then_some(piece), front: i64::MIN, ..Self::default() }
    }

    /// Kan bilden behöva göras om?
    pub fn is_wanted(&self) -> bool {
        self.wanted.way() != Way::Same
    }

    /// Görs bilden om nu?
    pub fn is_on(&self) -> bool {
        self.pipe.is_some()
    }

    fn wishes(&self) -> Wishes {
        // Nyckelbilderna ska ligga så att bitarna i HLS kan sluta precis där de ska.
        let piece = self.piece.map_or(2.0, |s| s.clamp(0.5, 60.0));
        Wishes {
            bitrate: self.wanted.bitrate,
            height: self.wanted.height,
            rate: self.wanted.rate,
            threads: self.wanted.threads.unwrap_or_else(usual_threads),
            card: self.wanted.card.clone(),
            live: self.wanted.live.unwrap_or(self.live),
            segment: (piece / (piece / 2.0).ceil() * SECOND as f64).round() as u64,
        }
    }

    /// En bild som ska göras om och sedan ligga i spåret `stream`.
    pub fn picture(&mut self, stream: usize, unit: Unit) {
        self.stream = stream;
        self.front = self.front.max(unit.order);
        if self.pipe.is_none() {
            self.pipe = Some(Pipe::new(self.wishes(), self.link.clone()));
        }
        if let Some(pipe) = &self.pipe {
            pipe.push(unit, &mut self.made);
        }
    }

    /// En text som ska synas i bilden.
    pub fn text(&mut self, unit: Unit, page: usize) {
        let events = self.reader.read(unit, page);
        if self.pipe.is_none() {
            // Den kan börja före bilden.
            self.pipe = Some(Pipe::new(self.wishes(), self.link.clone()));
        }
        if let Some(pipe) = &self.pipe {
            pipe.text(events);
        }
    }

    /// Något annat, som får vänta på bilden.
    pub fn other(&mut self, stream: usize, unit: Unit) {
        self.front = self.front.max(unit.order);
        self.bytes += unit.data.len();
        self.waiting.push_back((stream, unit));
    }

    /// Lämnar ut det som ligger rätt i tid. Det sista i svaret är om det är bilden.
    pub fn next(&mut self) -> Option<(usize, Unit, bool)> {
        let pipe = self.pipe.as_ref()?;
        if self.made.is_empty() {
            pipe.take(&mut self.made);
        }
        let other = self.waiting.front().map(|w| w.1.order);
        let picture = self.made.front().map(|u| u.order);
        let first = match (picture, other) {
            (Some(picture), other) => other.is_none_or(|o| picture <= o),
            (None, Some(other)) => {
                let patience = if pipe.is_idle() { EMPTY } else { BUSY };
                if self.last.is_none_or(|last| other > last) && self.front - other < patience && self.bytes < MOST {
                    return None;
                }
                false
            }
            _ => return None,
        };
        if first { self.shown() } else { self.beside() }
    }

    fn shown(&mut self) -> Option<(usize, Unit, bool)> {
        let unit = self.made.pop_front()?;
        self.last = Some(unit.order);
        Some((self.stream, unit, true))
    }

    fn beside(&mut self) -> Option<(usize, Unit, bool)> {
        let (stream, unit) = self.waiting.pop_front()?;
        self.bytes -= unit.data.len();
        Some((stream, unit, false))
    }

    /// Det kommer inget mer. Därefter ger `rest` allt som är kvar.
    pub fn end(&mut self) {
        self.pipe.iter().for_each(Pipe::end);
    }

    pub fn rest(&mut self) -> Option<(usize, Unit, bool)> {
        while self.made.is_empty() && self.pipe.as_ref().is_some_and(|p| p.more(&mut self.made)) {}
        let stopped = self.link.stopped.load(std::sync::atomic::Ordering::Relaxed);
        // Avbröts det slutar allt där bilden slutar.
        if stopped && self.made.is_empty() && self.waiting.front().is_some_and(|w| self.last.is_none_or(|last| w.1.order > last)) {
            return None;
        }
        let other = self.waiting.front().map(|w| w.1.order);
        if self.made.front().is_some_and(|u| other.is_none_or(|o| u.order <= o)) { self.shown() } else { self.beside() }
    }

    pub fn failed(&self) -> bool {
        self.pipe.as_ref().is_some_and(Pipe::failed)
    }

    /// Så många bilder har hoppats över sedan sist, och det som är värt att berätta.
    pub fn news(&self) -> (u64, Vec<String>) {
        self.pipe.as_ref().map(Pipe::news).unwrap_or_default()
    }
}
