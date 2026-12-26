//! Undertexten som ska brännas in: från paket till det som ska ligga på bilden.
use crate::demux::{Codec, Packet, PageKind, Track};
use crate::draw::fonts::Fonts;
use crate::draw::subtitles::Subtitles;
use crate::record::Unit;
use crate::text::{self, Content, Cue, Decoder, Event, Timeline};
use crate::video::VideoFormat;
use crate::video::prepare::Overlay;
use std::sync::Arc;

/// Alla undertexter i strömmen, som spår och sida, i den ordning de räknas överallt.
pub fn texts(tracks: &[Track]) -> Vec<(u32, usize)> {
    let mut all = Vec::new();
    for track in tracks.iter().filter(|t| text::can_decode(t.codec) || t.codec == Codec::Ttml) {
        let shown = |n: &usize| !matches!(track.pages[*n].kind, PageKind::Teletext { subtitle: false, .. });
        all.extend((0..track.pages.len()).filter(shown).map(|n| (track.id, n)));
        if track.pages.is_empty() && track.codec != Codec::Teletext {
            all.push((track.id, 0));
        }
    }
    all
}

/// Avkodar det valda spåret.
#[derive(Default)]
pub struct Reader {
    of: Option<(Arc<Track>, usize, Decoder)>,
}

impl Reader {
    pub fn read(&mut self, unit: Unit, page: usize) -> Vec<Event> {
        let Some(track) = &unit.track else { return Vec::new() };
        if self.of.as_ref().is_none_or(|(old, at, _)| !Arc::ptr_eq(old, track) || *at != page) {
            self.of = Decoder::new(track, page).map(|decoder| (track.clone(), page, decoder));
        }
        let Some((.., decoder)) = &mut self.of else { return Vec::new() };
        let packet = Packet {
            data: unit.data, duration: unit.duration.map(|d| d.max(0) as u64), settings: unit.settings, discontinuity: unit.fresh, ..Packet::default()
        };
        decoder.decode(&packet, Some(unit.pts.unwrap_or(unit.order)))
    }
}

/// Ritar det som syns, och bara när det ändras.
#[derive(Default)]
pub struct Painter {
    line: Timeline,
    brush: Option<Subtitles>,
    /// Det som är ritat, så som det ligger på bilden, och hur stor den är.
    drawn: Vec<Cue>,
    size: Option<(usize, usize)>,
    overlay: Option<Overlay>,
}

impl Painter {
    pub fn add(&mut self, events: Vec<Event>) {
        self.line.extend(events);
    }

    pub fn at(&mut self, time: i64, format: &VideoFormat) -> Option<&Overlay> {
        let now = self.line.visible(time);
        let size = Some((format.width, format.height));
        if self.size == size && now.len() == self.drawn.len() && now.iter().zip(&self.drawn).all(|(a, b)| a.content == b.content) {
            return self.overlay.as_ref();
        }
        (self.size, self.overlay) = (size, None);
        if !now.is_empty() {
            let only_pictures = now.iter().all(|c| matches!(c.content, Content::Bitmap(_)));
            // Utan typsnitt går bilderna ändå att lägga på.
            if self.brush.is_none() {
                self.brush = Fonts::system().ok().map(Subtitles::new);
            }
            let mut bare = None;
            let brush = self.brush.as_mut().or_else(|| only_pictures.then(|| bare.insert(Subtitles::new(Fonts::none()))));
            if let Some(brush) = brush {
                brush.draw(&now, across(format), format.height);
                self.overlay = Overlay::squeezed(&brush.canvas, format);
            }
        }
        self.drawn = now.into_iter().cloned().collect();
        self.overlay.as_ref()
    }
}

/// Så bred är bilden med kvadratiska punkter.
fn across(format: &VideoFormat) -> usize {
    let (w, h) = format.aspect;
    let wide = (format.height as u64 * u64::from(w)).checked_div(h.into()).unwrap_or(0) as usize;
    // En form som inte är rimlig är ett fel i strömmen.
    if wide.abs_diff(format.width) * 100 < format.width || !(format.width / 2..=format.width * 2).contains(&wide) { format.width } else { wide }
}
