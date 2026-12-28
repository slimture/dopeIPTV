//! Undertexter av alla slag, som samma sorts rutor ut. Här ritas ingenting:
//! texten kommer med stil och plats, bilderna med färger och plats.
//!
//! Tiderna är i 90 kHz, i samma räkning som spelarens bild och ljud. Spelaren
//! räknar själv om TS-klockans varv, och ger den tiden vidare till `decode`.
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
/// Så länge visas en text som inte säger hur länge den gäller.
const DEFAULT_LENGTH: i64 = 5 * SECOND;

/// Röd, grön, blå och täckning. 255 täcker helt.
pub type Rgba = [u8; 4];

#[derive(Debug, Clone, PartialEq)]
pub struct Cue {
    pub start: i64,
    /// Saknas när den gäller tills något annat kommer.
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
    /// Högre ligger framför lägre.
    pub layer: i32,
    /// Styr hur tecken som delas av flera språk ser ut.
    pub language: Option<Arc<str>>,
    /// Gånger den vanliga storleken.
    pub scale: Option<f32>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Line {
    pub spans: Vec<Span>,
    /// Rad och kolumn i text-tv:s rutnät på 25 rader och 40 kolumner. Finns
    /// den gäller den i stället för `Text::place`.
    pub cell: Option<(u8, u8)>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Span {
    pub text: String,
    pub style: Style,
}

/// Det som saknas får spelaren bestämma.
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
    /// Del av bildens höjd.
    pub size: Option<f32>,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Align {
    /// Vänster eller överst.
    Start,
    #[default]
    Center,
    End,
}

/// Var texten ska ligga. Alla mått är delar av bilden, från 0 till 1.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Place {
    /// Vilken del av texten som ligger i `x` och `y`, eller mot vilken kant.
    pub horizontal: Align,
    pub vertical: Align,
    /// Hur raderna ligger mot varandra.
    pub justify: Align,
    pub x: Option<f32>,
    pub y: Option<Height>,
    /// Hur bred texten får bli.
    pub width: Option<f32>,
    /// Avstånd till vänster, höger och till kanten uppe eller nere.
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
    /// Räknat i textrader uppifrån, eller nerifrån när det är under noll.
    Row(i32),
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Writing {
    #[default]
    Horizontal,
    /// Raderna står upp, och nästa rad ligger till vänster.
    VerticalLeft,
    /// Raderna står upp, och nästa rad ligger till höger.
    VerticalRight,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Bitmap {
    /// Storleken på den yta som platserna räknas i.
    pub canvas: (u32, u32),
    pub parts: Vec<Part>,
    /// Ska visas även när undertexter är av.
    pub forced: bool,
}

/// En bild med en byte per punkt, som pekar i `palette`.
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
    /// Fyra bytes per punkt, inte förmultiplicerade med täckningen.
    pub fn rgba(&self) -> Vec<u8> {
        self.pixels.iter().flat_map(|&p| self.palette.get(usize::from(p)).copied().unwrap_or([0; 4])).collect()
    }
}

impl Text {
    /// Bara orden, med radbyten.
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

/// Bygger rader av text med stil. Samma stil blir samma bit.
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

    /// Utan tomma rader först och sist.
    fn finish(self) -> Vec<Line> {
        let blank = |l: &Line| l.plain().trim().is_empty();
        let Some(first) = self.0.iter().position(|l| !blank(l)) else { return Vec::new() };
        let last = self.0.iter().rposition(|l| !blank(l)).unwrap_or(first);
        self.0.into_iter().skip(first).take(last + 1 - first).collect()
    }
}

/// Det som en avkodare säger till tidslinjen.
#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    /// En text med egen början och eget slut. Flera får synas samtidigt.
    Cue(Cue),
    /// Som `Cue`, men samma text en gång till, strax efter eller samtidigt, är samma: filen är
    /// delad i bitar, och texten står i varje bit som den syns i.
    Again(Cue),
    /// Allt som syns från och med nu: det som var före försvinner.
    Page(Cue),
    /// Inget syns från och med nu.
    Clear(i64),
}

/// Finns det en avkodare för spåret?
pub fn can_decode(codec: Codec) -> bool {
    use Codec::*;
    matches!(codec, Cea608 | Cea708 | Teletext | DvbSubtitle | Pgs | VobSub | Xsub | Text | WebVtt | Ttml | Ass | Tx3g)
}

/// Avkodaren för ett spår.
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
    /// `page` är numret i `Track::pages`. Ger inget när spåret inte är text.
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
                    // I Matroska ligger samma nummer först i spårets egna data.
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

    /// `time` är paketets tid. Text-tv sänds ibland utan tid: ge då var
    /// strömmen är just nu, annars används den senaste kända.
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
                // Var provet ligger i spåret, för tiderna i det räknas därifrån.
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

    /// Visar bara det som är märkt som tvingat, i de bildtexter som märker varje bild.
    pub fn only_forced(&mut self) {
        match self {
            Self::Pgs(d) => d.only_forced = true,
            Self::VobSub(d) => d.only_forced = true,
            _ => {}
        }
    }

    /// Efter ett hopp: glöm det som sändes förut. Gör `Timeline::seek` också.
    pub fn reset(&mut self) {
        match self {
            Self::Teletext(d) => d.reset(),
            Self::Captions(d) => d.reset(),
            Self::Dvb(d) => d.reset(),
            Self::Pgs(d) => d.reset(),
            _ => {}
        }
    }

    /// Strömmen är slut: lämna ut det som väntar på mer.
    pub fn finish(&mut self) -> Vec<Event> {
        match self {
            Self::Teletext(d) => d.finish(),
            _ => Vec::new(),
        }
    }
}

/// En hel fil: `.srt`, `.vtt`, `.ass`, `.ssa` eller `.sub` med text. Innehållet avgör vilken.
pub fn file(data: &[u8]) -> Vec<Cue> {
    file_as(data, None, None)
}

/// En fil med känd teckenkodning eller känt språk, som behövs för det som inte
/// är Unicode.
pub fn file_as(data: &[u8], charset: Option<&str>, language: Option<&str>) -> Vec<Cue> {
    file_at(data, charset, language, || None)
}

/// `rate` är filmens bildfrekvens, och frågas bara om filen räknar i bilder.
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

/// En hel fil som ligger inbäddad i en film, uppdelad så som texter ligger i
/// Matroska: formatet, det som gäller för alla, och start, slut och innehåll.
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
