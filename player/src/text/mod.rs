//! Subtitles of all kinds in, the same kind of cues out. Nothing is drawn here:
//! the text comes with style and position, the pictures with colors and position.
//!
//! The times are in 90 kHz, on the same count as the player's picture and audio. The player
//! handles the wraps of the TS clock itself, and passes that time on to `decode`.
use crate::demux::{Codec, Packet, PageKind, Track};
use std::sync::Arc;

pub mod ass;
mod bits;
pub mod captions;
pub mod cea608;
pub mod cea708;
mod color;
pub mod dvb;
mod encoding;
mod look;
pub mod microdvd;
pub mod pgs;
pub mod srt;
pub mod teletext;
mod timeline;
pub mod ttml;
pub mod tx3g;
pub mod vobsub;
mod xsub;
pub mod vtt;
mod xml;

pub use encoding::{is_known, to_text, to_text_as};
pub use look::Look;
pub use timeline::Timeline;

pub const SECOND: i64 = 90_000;
/// How long a text is shown that does not say how long it applies.
const DEFAULT_LENGTH: i64 = 5 * SECOND;

/// Red, green, blue and opacity. 255 covers completely.
pub type Rgba = [u8; 4];

#[derive(Debug, Clone, PartialEq)]
pub struct Cue {
    pub start: i64,
    /// Missing when it applies until something else comes.
    pub end: Option<i64>,
    pub content: Content,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Content {
    Text(Text),
    Bitmap(Bitmap),
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Text {
    pub lines: Vec<Line>,
    pub place: Place,
    /// Higher is in front of lower.
    pub layer: i32,
    /// Controls how characters shared by several languages look.
    pub language: Option<Arc<str>>,
    /// Times the usual size.
    pub scale: Option<f32>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Line {
    pub spans: Vec<Span>,
    /// Row and column in the teletext grid of 25 rows and 40 columns. If present
    /// it applies instead of `Text::place`.
    pub cell: Option<(u8, u8)>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Span {
    pub text: String,
    pub style: Style,
}

/// What is missing is up to the player.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Style {
    pub color: Option<Rgba>,
    pub background: Option<Rgba>,
    pub outline: Option<Rgba>,
    pub bold: bool,
    pub italic: bool,
    pub underline: bool,
    pub strike: bool,
    pub flash: bool,
    pub double_height: bool,
    pub double_width: bool,
    pub font: Option<String>,
    /// Fraction of the picture height.
    pub size: Option<f32>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Align {
    /// Left or top.
    Start,
    #[default]
    Center,
    End,
}

/// Where the text is placed. All measurements are fractions of the picture, from 0 to 1.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Place {
    /// Which part of the text is at `x` and `y`, or against which edge.
    pub horizontal: Align,
    pub vertical: Align,
    /// How the lines are aligned with each other.
    pub justify: Align,
    pub x: Option<f32>,
    pub y: Option<Height>,
    /// How wide the text may be.
    pub width: Option<f32>,
    /// Distance to the left, right and to the edge at the top or bottom.
    pub margins: (f32, f32, f32),
    pub writing: Writing,
}

impl Default for Place {
    fn default() -> Self {
        Self {
            horizontal: Align::Center,
            vertical: Align::End,
            justify: Align::Center,
            x: None,
            y: None,
            width: None,
            margins: (0.0, 0.0, 0.0),
            writing: Writing::Horizontal,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Height {
    Part(f32),
    /// Counted in text lines from the top, or from the bottom when it is below zero.
    Row(i32),
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Writing {
    #[default]
    Horizontal,
    /// The lines are upright, and the next line is to the left.
    VerticalLeft,
    /// The lines are upright, and the next line is to the right.
    VerticalRight,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Bitmap {
    /// The size of the area that the positions are counted in.
    pub canvas: (u32, u32),
    pub parts: Vec<Part>,
    /// Shown even when subtitles are off.
    pub forced: bool,
}

/// A picture with one byte per pixel, which points into `palette`.
#[derive(Debug, Clone, PartialEq)]
pub struct Part {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    pub pixels: Vec<u8>,
    pub palette: Vec<Rgba>,
}

impl Part {
    /// Four bytes per pixel, not premultiplied by the opacity.
    pub fn rgba(&self) -> Vec<u8> {
        self.pixels.iter().flat_map(|&p| self.palette.get(usize::from(p)).copied().unwrap_or([0; 4])).collect()
    }
}

impl Text {
    /// Only the words, with line breaks.
    pub fn plain(&self) -> String {
        let lines: Vec<String> = self.lines.iter().map(Line::plain).collect();
        lines.join("\n")
    }

    fn is_empty(&self) -> bool {
        self.lines.iter().all(|l| l.spans.iter().all(|s| s.text.trim().is_empty()))
    }
}

impl Line {
    pub fn plain(&self) -> String {
        self.spans.iter().map(|s| s.text.as_str()).collect()
    }
}

/// Builds lines of styled text. The same style becomes the same piece.
#[derive(Default)]
struct Lines(Vec<Line>);

impl Lines {
    fn push(&mut self, c: char, style: &Style) {
        if self.0.is_empty() {
            self.0.push(Line::default());
        }
        let line = self.0.last_mut().unwrap();
        match line.spans.last_mut() {
            Some(span) if span.style == *style => span.text.push(c),
            _ => line.spans.push(Span { text: c.into(), style: style.clone() }),
        }
    }

    fn new_line(&mut self) {
        if self.0.is_empty() {
            self.0.push(Line::default());
        }
        self.0.push(Line::default());
    }

    /// Without empty lines first and last.
    fn finish(self) -> Vec<Line> {
        let blank = |l: &Line| l.plain().trim().is_empty();
        let Some(first) = self.0.iter().position(|l| !blank(l)) else { return Vec::new() };
        let last = self.0.iter().rposition(|l| !blank(l)).unwrap_or(first);
        self.0.into_iter().skip(first).take(last + 1 - first).collect()
    }
}

/// What a decoder tells the timeline.
#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    /// A text with its own start and end. Several may be shown at the same time.
    Cue(Cue),
    /// Like `Cue`, but the same text once more, right after or at the same time, is the same one: the file is
    /// divided into segments, and the text is in every segment it is shown in.
    Again(Cue),
    /// Everything shown from now on: what was there before disappears.
    Page(Cue),
    /// Nothing is shown from now on.
    Clear(i64),
}

/// Is there a decoder for the track?
pub fn can_decode(codec: Codec) -> bool {
    use Codec::*;
    matches!(codec, Cea608 | Cea708 | Teletext | DvbSubtitle | Pgs | VobSub | Xsub | Text | WebVtt | Ttml | Ass | Tx3g)
}

/// The decoder for a track.
pub enum Decoder {
    Captions(Box<captions::Captions>),
    Teletext(Box<teletext::Teletext>),
    Dvb(Box<dvb::Dvb>),
    Pgs(Box<pgs::Pgs>),
    VobSub(vobsub::VobSub),
    Xsub(xsub::Xsub),
    Srt,
    Vtt,
    Ttml,
    Ass(ass::Header),
    Tx3g(tx3g::Header),
}

impl Decoder {
    /// `page` is the number in `Track::pages`. Gives nothing when the track is not text.
    pub fn new(track: &Track, page: usize) -> Option<Self> {
        let page = track.pages.get(page);
        let language = page.and_then(|p| p.language.as_deref()).or(track.language.as_deref());
        Some(match track.codec {
            Codec::Cea608 | Codec::Cea708 => Self::Captions(Box::new(captions::Captions::new(&track.pages, page?)?)),
            Codec::Teletext => {
                let page = page.and_then(|p| match p.kind {
                    PageKind::Teletext { magazine, page, .. } => Some((magazine, page)),
                    _ => None,
                });
                Self::Teletext(Box::new(teletext::Teletext::new(page, language)))
            }
            Codec::DvbSubtitle => {
                let pages = match page.map(|p| p.kind) {
                    Some(PageKind::Dvb { composition, ancillary }) => Some((composition, ancillary)),
                    // In Matroska the same numbers come first in the track's private data.
                    _ => match track.private[..] {
                        [a, b, c, d, ..] => Some((u16::from_be_bytes([a, b]), u16::from_be_bytes([c, d]))),
                        _ => None,
                    },
                };
                Self::Dvb(Box::new(dvb::Dvb::new(pages)))
            }
            Codec::Pgs => Self::Pgs(Box::default()),
            Codec::VobSub => Self::VobSub(vobsub::VobSub::new(&track.private)),
            Codec::Xsub => Self::Xsub(xsub::Xsub::new(&track.private)),
            Codec::Text => Self::Srt,
            Codec::WebVtt => Self::Vtt,
            Codec::Ttml => Self::Ttml,
            Codec::Ass => Self::Ass(ass::Header::parse(&to_text(&track.private))),
            Codec::Tx3g => Self::Tx3g(tx3g::Header::new(&track.private)),
            _ => return None,
        })
    }

    /// `time` is the time of the packet. Teletext is sometimes sent without a time: then give where
    /// the stream is right now, otherwise the latest known one is used.
    pub fn decode(&mut self, packet: &Packet, time: Option<i64>) -> Vec<Event> {
        if let Self::Teletext(d) = self {
            return d.decode(&packet.data, time, packet.discontinuity);
        }
        if let Self::Dvb(d) = self {
            return d.decode(&packet.data, time);
        }
        let Some(start) = time else { return Vec::new() };
        if let Self::Captions(d) = self {
            return d.decode(&packet.data, start, packet.discontinuity);
        }
        let length = packet.duration.filter(|&d| d > 0).map(|d| i64::try_from(d).unwrap_or(i64::MAX));
        let end = length.map(|l| start.saturating_add(l));
        let text = match self {
            Self::Pgs(d) => return d.decode(&packet.data, start, end),
            Self::VobSub(d) => return d.decode(&packet.data, start, end).into_iter().collect(),
            Self::Xsub(d) => return d.decode(&packet.data, start, end).into_iter().collect(),
            Self::Ttml => {
                // Where the sample is in the track, since the times in it are counted from there.
                let at = std::str::from_utf8(&packet.settings).ok().and_then(|t| t.parse().ok()).unwrap_or(start);
                return ttml::sample(&to_text(&packet.data), at, start, end).into_iter().map(Event::Again).collect();
            }
            Self::Srt => srt::body(&to_text(&packet.data)),
            Self::Vtt => vtt::body(&to_text(&packet.data), &to_text(&packet.settings)),
            Self::Ass(header) => header.packet(&to_text(&packet.data)),
            Self::Tx3g(header) => header.packet(&packet.data),
            Self::Teletext(_) | Self::Dvb(_) | Self::Captions(_) => None,
        };
        let end = end.or(Some(start.saturating_add(DEFAULT_LENGTH)));
        text.map(|t| Event::Cue(Cue { start, end, content: Content::Text(t) })).into_iter().collect()
    }

    /// Shows only what is marked as forced, in the picture subtitles that mark each picture.
    pub fn only_forced(&mut self) {
        match self {
            Self::Pgs(d) => d.only_forced = true,
            Self::VobSub(d) => d.only_forced = true,
            _ => {}
        }
    }

    /// After a seek: forget what was sent before. Call `Timeline::seek` too.
    pub fn reset(&mut self) {
        match self {
            Self::Teletext(d) => d.reset(),
            Self::Captions(d) => d.reset(),
            Self::Dvb(d) => d.reset(),
            Self::Pgs(d) => d.reset(),
            _ => {}
        }
    }

    /// The stream has ended: hand out what is waiting for more.
    pub fn finish(&mut self) -> Vec<Event> {
        match self {
            Self::Teletext(d) => d.finish(),
            _ => Vec::new(),
        }
    }
}

/// A whole file: `.srt`, `.vtt`, `.ass`, `.ssa` or `.sub` with text. The content decides which.
pub fn file(data: &[u8]) -> Vec<Cue> {
    file_as(data, None, None)
}

/// A file with a known character encoding or a known language, which is needed for what is
/// not Unicode.
pub fn file_as(data: &[u8], charset: Option<&str>, language: Option<&str>) -> Vec<Cue> {
    file_at(data, charset, language, || None)
}

/// `rate` is the film's frame rate, and is asked for only if the file counts in frames.
pub fn file_at(data: &[u8], charset: Option<&str>, language: Option<&str>, rate: impl FnOnce() -> Option<f64>) -> Vec<Cue> {
    let text = to_text_as(data, charset, language);
    let start = text.trim_start();
    if ttml::looks_like(start) {
        return ttml::file(start);
    }
    if start.starts_with("WEBVTT") {
        return vtt::file(&text);
    }
    if microdvd::is(&text) {
        let given = if microdvd::rate(&text).is_none() { rate() } else { None };
        return microdvd::file(&text, given);
    }
    if text.lines().any(|l| l.trim().eq_ignore_ascii_case("[Events]")) {
        return ass::file(&text);
    }
    srt::file(&text)
}

/// A whole file embedded in a film, divided the way texts are stored in
/// Matroska: the format, what applies to all, and start, end and content.
#[allow(clippy::type_complexity)]
pub(crate) fn packets(data: &[u8]) -> Option<(Codec, Vec<u8>, Vec<(i64, i64, String)>)> {
    let text = to_text(data);
    let (codec, private, mut parts) = if text.lines().any(|l| l.trim().eq_ignore_ascii_case("[Events]")) {
        let (header, parts) = ass::parts(&text);
        (Codec::Ass, header.into_bytes(), parts)
    } else {
        (Codec::Text, Vec::new(), srt::parts(&text))
    };
    parts.sort_by_key(|p| p.0);
    (!parts.is_empty()).then_some((codec, private, parts))
}
