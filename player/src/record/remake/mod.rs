//! Transcodes the picture to H.264 on its way to the file, and puts the other tracks right
//! beside it: the picture comes out of the encoder later than it went in.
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

/// What is to happen to the picture.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Way {
    /// Untouched.
    Same,
    /// Transcoded when the format does not take it, when it is not ordinary H.264, when it is
    /// larger or has a higher frame rate than wanted, or when a text is to be burned in.
    Fit,
    /// Always H.264.
    H264,
}

/// How the picture is to be.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Pictures {
    /// Otherwise untouched, or `Fit` when any of the others is chosen.
    pub way: Option<Way>,
    /// Bits per second. Otherwise by size and frame rate.
    pub bitrate: Option<u32>,
    /// At most this high, and so wide that it fits in 16:9.
    pub height: Option<usize>,
    /// At most this many pictures per second.
    pub rate: Option<u32>,
    /// The subtitle to be burned in, counted from zero among all.
    pub burn: Option<usize>,
    pub threads: Option<usize>,
    /// May the GPU decode? The pictures always go through the computer's memory.
    pub card: Choice,
    /// Is keeping up the most important? Otherwise what is being read decides.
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
    /// Only the picture itself shows whether it needs to be transcoded.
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

/// The subtitle to be burned in, as track and page.
pub fn burnt(tracks: &[Track], format: Format, options: &Options) -> Option<(u32, usize)> {
    let made = tracks.iter().any(|t| want(t, format, options) != Want::Copy);
    options.pictures.burn.filter(|_| made).and_then(|n| texts(tracks).get(n).copied())
}

/// The way the decoder wants the packets: H.264 and HEVC with start codes and parameters.
pub fn shape(track: &Track) -> Result<Shape, String> {
    match track.codec {
        Codec::H264 | Codec::Hevc | Codec::Mpeg2Video => Shape::new(track, Format::Mkv),
        codec if Decoder::can_play(codec) => Ok(Shape::untouched(track)),
        codec => Err(format!("{codec:?} can't be decoded, so the picture can't be converted")),
    }
}

/// The way the track is in the file when the picture has been transcoded.
pub fn made(track: &Track) -> Track {
    Track { codec: Codec::H264, private: Vec::new(), video: None, colour: None, frame_duration: None, ..track.clone() }
}

/// Is the picture in H.264 too large, too high in frame rate, or of a kind that only few handle?
pub fn is_over(data: &[u8], wanted: &Pictures) -> bool {
    let Some(sps) = units(data).into_iter().find(|u| u[0] & 31 == 7).and_then(|u| Sps::parse(u).ok()) else { return false };
    let (.., width, height) = sps.visible();
    let size = wanted.height.is_some_and(|h| height as usize > h || width as usize > (h * 16).div_ceil(9));
    let rate = wanted.rate.zip(sps.frame_rate()).is_some_and(|(most, (num, den))| f64::from(num) / f64::from(den.max(1)) > f64::from(most) * 1.02);
    size || rate || !matches!(sps.profile_idc, 66 | 77 | 88 | 100) || (sps.bit_depth_luma, sps.bit_depth_chroma, sps.chroma_format_idc) != (8, 8, 1)
}

/// A suitable number of bits per second: 6 Mbit/s in 1080p25 and 8.5 in 1080p50.
fn bitrate(format: &VideoFormat) -> u32 {
    let size = (format.width * format.height) as f64 / (1920.0 * 1080.0);
    let rate = f64::from(format.rate.0) / f64::from(format.rate.1.max(1)) / 25.0;
    (6e6 * size.powf(0.75) * rate.sqrt()).clamp(300e3, 40e6) as u32
}

/// Most of the computer, but not all: something is to be left for what is playing.
fn usual_threads() -> usize {
    std::thread::available_parallelism().map_or(2, |n| n.get() * 3 / 4).clamp(1, 8)
}

/// How the encoder is to work.
#[derive(Clone)]
struct Wishes {
    bitrate: Option<u32>,
    height: Option<usize>,
    rate: Option<u32>,
    threads: usize,
    card: Choice,
    /// Rather skip pictures than fall behind.
    live: bool,
    /// The key frames are this far apart, in 90 kHz.
    segment: u64,
}

/// The link to the writer: whether everything is aborted, and that something is finished.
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

/// The other tracks wait this long for the picture: when nothing is on its way, and otherwise.
const EMPTY: i64 = 3 * SECOND;
const BUSY: i64 = 15 * SECOND;
/// And at most this much, in bytes.
const MOST: usize = 48 << 20;

#[derive(Default)]
pub struct Remake {
    wanted: Pictures,
    /// The length of the segments in HLS, in 90 kHz.
    piece: Option<f64>,
    pub link: Link,
    /// Does the source come at its own pace?
    pub live: bool,
    pipe: Option<Pipe>,
    /// The track in the file that the picture goes to.
    stream: usize,
    reader: text::Reader,
    made: VecDeque<Unit>,
    /// The rest, in the order it is to be.
    waiting: VecDeque<(usize, Unit)>,
    bytes: usize,
    front: i64,
    last: Option<i64>,
}

impl Remake {
    pub fn new(format: Format, options: &Options) -> Self {
        // A little before the limit, because the key frame is the first picture after that time.
        let piece = options.most.map_or(options.segment, |most| options.segment.min(most - most.min(1.0) / 10.0));
        Self { wanted: options.pictures.clone(), piece: (format == Format::Hls).then_some(piece), front: i64::MIN, ..Self::default() }
    }

    /// May the picture need to be transcoded?
    pub fn is_wanted(&self) -> bool {
        self.wanted.way() != Way::Same
    }

    /// Is the picture being transcoded now?
    pub fn is_on(&self) -> bool {
        self.pipe.is_some()
    }

    fn wishes(&self) -> Wishes {
        // The key frames are to be placed so that the segments in HLS can end exactly where they should.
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

    /// A picture that is to be transcoded and then be in the track `stream`.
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

    /// A text that is to be shown in the picture.
    pub fn text(&mut self, unit: Unit, page: usize) {
        let events = self.reader.read(unit, page);
        if self.pipe.is_none() {
            // It may start before the picture.
            self.pipe = Some(Pipe::new(self.wishes(), self.link.clone()));
        }
        if let Some(pipe) = &self.pipe {
            pipe.text(events);
        }
    }

    /// Something else, which has to wait for the picture.
    pub fn other(&mut self, stream: usize, unit: Unit) {
        self.front = self.front.max(unit.order);
        self.bytes += unit.data.len();
        self.waiting.push_back((stream, unit));
    }

    /// Hands out what is in its right place in time. The last in the answer is whether it is the picture.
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

    /// Nothing more comes. After this `rest` gives everything that is left.
    pub fn end(&mut self) {
        self.pipe.iter().for_each(Pipe::end);
    }

    pub fn rest(&mut self) -> Option<(usize, Unit, bool)> {
        while self.made.is_empty() && self.pipe.as_ref().is_some_and(|p| p.more(&mut self.made)) {}
        let stopped = self.link.stopped.load(std::sync::atomic::Ordering::Relaxed);
        // If it was aborted everything ends where the picture ends.
        if stopped && self.made.is_empty() && self.waiting.front().is_some_and(|w| self.last.is_none_or(|last| w.1.order > last)) {
            return None;
        }
        let other = self.waiting.front().map(|w| w.1.order);
        if self.made.front().is_some_and(|u| other.is_none_or(|o| u.order <= o)) { self.shown() } else { self.beside() }
    }

    pub fn failed(&self) -> bool {
        self.pipe.as_ref().is_some_and(Pipe::failed)
    }

    /// This many pictures have been skipped since last time, and what is worth telling.
    pub fn news(&self) -> (u64, Vec<String>) {
        self.pipe.as_ref().map(Pipe::news).unwrap_or_default()
    }
}
