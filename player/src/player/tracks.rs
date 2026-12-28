//! Vilket ljud och vilken undertext som spelas, och byte mellan dem.
use crate::audio::atmos;
use super::{Format, SECOND, State, Timed, decoder};
use crate::demux::{auto::lane_of, bare};
use crate::demux::{Codec, Packet, PageKind, Track};
use crate::text::{self, Cue, Look, Timeline};
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::Instant;

/// Så gammal text sparas, så att en undertext som väljs syns genast.
const HISTORY: i64 = 30 * SECOND;
/// En hel fil med texter är ett enda paket, och får ligga kvar så här länge.
const LONGEST: u64 = 24 * 3600 * SECOND as u64;

/// Så länge efter sin början behövs ett paket med text.
fn kept(packet: &Packet) -> i64 {
    packet.duration.filter(|d| *d > HISTORY as u64).unwrap_or(0).min(LONGEST) as i64
}
/// Och så mycket som mest, för ljud och text var för sig.
const MOST_BYTES: usize = 16 << 20;
const MOST_PACKETS: usize = 50_000;

/// Ett spår, och vilken av undertexterna i det. Ljud har alltid noll.
pub type Id = (u32, usize);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Audio,
    Text,
}

/// Något man kan välja.
#[derive(Debug, Clone, PartialEq)]
pub struct Choice {
    pub kind: Kind,
    pub id: Id,
    pub codec: Codec,
    /// 1, 2 eller 3 i ljud från MPEG när det är känt, annars 0.
    pub layer: u8,
    /// Ljud med objekt (Atmos). Vi spelar kanalerna under dem.
    pub atmos: bool,
    pub language: Option<String>,
    pub name: Option<String>,
    pub default: bool,
    /// Bara det som inte är på filmens språk, till exempel skyltar.
    pub forced: bool,
    pub hearing_impaired: bool,
    /// Syntolkat ljud.
    pub described: bool,
    pub selected: bool,
    /// Vald som den andra av två undertexter.
    pub second: bool,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Pick {
    /// Efter språken i `Wishes`, annars det som filen föreslår.
    #[default]
    Auto,
    Off,
    This(Id),
}

/// Språk i den ordning de önskas. Gäller även efter kanalbyte.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Wishes {
    pub audio: Vec<String>,
    /// Utan språk visas bara text som är märkt som nödvändig.
    pub text: Vec<String>,
}

/// Två bokstäver och de tre som sändningar använder, i båda varianterna.
const LANGUAGES: &[(&str, &str, &str)] = &[
    ("sq", "sqi", "alb"), ("ar", "ara", ""), ("hy", "hye", "arm"), ("eu", "eus", "baq"), ("bs", "bos", ""),
    ("bg", "bul", ""), ("ca", "cat", ""), ("zh", "zho", "chi"), ("hr", "hrv", "scr"), ("cs", "ces", "cze"),
    ("da", "dan", ""), ("nl", "nld", "dut"), ("en", "eng", ""), ("et", "est", ""), ("fi", "fin", ""),
    ("fr", "fra", "fre"), ("ka", "kat", "geo"), ("de", "deu", "ger"), ("el", "ell", "gre"), ("he", "heb", "iw"),
    ("hi", "hin", ""), ("hu", "hun", ""), ("is", "isl", "ice"), ("id", "ind", ""), ("ga", "gle", ""),
    ("it", "ita", ""), ("ja", "jpn", ""), ("ko", "kor", ""), ("ku", "kur", ""), ("lv", "lav", ""),
    ("lt", "lit", ""), ("mk", "mkd", "mac"), ("ms", "msa", "may"), ("no", "nor", "nob"), ("nb", "nor", "nno"),
    ("nn", "nor", ""), ("fa", "fas", "per"), ("pl", "pol", ""), ("pt", "por", ""), ("ro", "ron", "rum"),
    ("ru", "rus", ""), ("sr", "srp", "scc"), ("sk", "slk", "slo"), ("sl", "slv", ""), ("so", "som", ""),
    ("es", "spa", ""), ("sv", "swe", ""), ("th", "tha", ""), ("tr", "tur", ""), ("uk", "ukr", ""),
    ("ur", "urd", ""), ("vi", "vie", ""), ("cy", "cym", "wel"),
];

/// Samma språk, även om det ena är "sv-SE" och det andra "swe".
pub fn same_language(a: &str, b: &str) -> bool {
    let common = |l: &str| {
        let l = l.split(['-', '_']).next().unwrap_or("").trim().to_ascii_lowercase();
        let known = LANGUAGES.iter().find(|k| !l.is_empty() && (l == k.0 || l == k.1 || l == k.2));
        known.map_or(l, |k| k.1.into())
    };
    let a = common(a);
    !a.is_empty() && a == common(b)
}

/// Som sändningar skriver språket.
pub(crate) fn three_letters(language: &str) -> Option<String> {
    let l = language.split(['-', '_']).next()?.trim().to_ascii_lowercase();
    let known = LANGUAGES.iter().find(|k| l == k.0).map(|k| k.1.to_owned());
    known.or(Some(l)).filter(|l| l.len() == 3)
}

fn choices(tracks: &[Track]) -> Vec<Choice> {
    let mut found = Vec::new();
    for t in tracks {
        let choice = |kind, page: usize| Choice {
            kind,
            id: (t.id, page),
            codec: match t.pages.get(page).map(|p| p.kind) {
                Some(PageKind::Caption { digital: true, .. }) => Codec::Cea708,
                _ => t.codec,
            },
            layer: 0,
            atmos: t.atmos,
            language: t.pages.get(page).and_then(|p| p.language.clone()).or(t.language.clone()),
            name: t.name.clone().or(match t.pages.get(page).map(|p| p.kind) {
                Some(PageKind::Teletext { magazine, page, .. }) => Some(format!("{magazine}{page:02x}")),
                _ => None,
            }),
            default: t.default,
            forced: t.forced,
            hearing_impaired: t.pages.get(page).is_some_and(|p| p.hearing_impaired),
            described: t.described,
            selected: false,
            second: false,
        };
        if decoder::can_play(t.codec) {
            found.push(choice(Kind::Audio, 0));
        } else if text::can_decode(t.codec) {
            // Text-tv:s startsida och tablå är inga undertexter.
            let shown = |n: &usize| !matches!(t.pages[*n].kind, PageKind::Teletext { subtitle: false, .. });
            let pages = (0..t.pages.len()).filter(shown);
            found.extend(pages.map(|n| choice(Kind::Text, n)));
            if t.pages.is_empty() && t.codec != Codec::Teletext {
                found.push(choice(Kind::Text, 0));
            }
        }
    }
    found
}

fn best<'a>(all: &'a [Choice], kind: Kind, pick: Pick, languages: &[String]) -> Option<&'a Choice> {
    let of = || all.iter().filter(move |c| c.kind == kind);
    if let Pick::This(id) = pick && let Some(found) = of().find(|c| c.id == id) {
        return Some(found);
    }
    languages.iter().find_map(|l| {
        let speaks = |c: &&Choice| c.language.as_deref().is_some_and(|c| same_language(c, l));
        // Den första av de som passar bäst.
        of().filter(speaks).min_by_key(|c| (kind == Kind::Text && c.forced, c.described, c.hearing_impaired, !c.default))
    })
}

/// Undertexter som användaren har lagt till får nummer härifrån, som ingen
/// ström når upp till.
const OWN: u32 = 0xffff_0000;
/// Den dolda textningen i bilden, och under det tar strömmarnas egna slut.
pub(super) const CAPTIONS: u32 = OWN - 1;

/// Går det att hämta spåret för sig, från vilken ström?
fn lane(id: Id) -> Option<usize> {
    lane_of(id.0).filter(|_| id.0 < CAPTIONS)
}

/// En undertext från en egen fil.
struct Own {
    id: Id,
    language: Option<String>,
    name: Option<String>,
    /// Tom tills den är läst.
    cues: Vec<Cue>,
}

/// En undertext som visas.
#[derive(Default)]
struct Shown {
    id: Option<Id>,
    /// Saknas för egna filer, som läses i ett stycke.
    decoder: Option<text::Decoder>,
    language: Option<Arc<str>>,
    timeline: Timeline,
    /// Bara de bilder i spåret som är märkta som tvingade.
    only_forced: bool,
}

#[derive(Default)]
pub struct Texts {
    /// Den vanliga, och den som visas samtidigt upptill.
    shown: [Shown; 2],
    own: Vec<Own>,
    /// Så många har lagts till. Ett nummer används aldrig om.
    added: u32,
    look: Look,
    /// Allt nyligen läst, även för spår som inte är valda.
    packets: VecDeque<(u32, i64, Packet)>,
    bytes: usize,
    cues: Option<Arc<Vec<Cue>>>,
    /// Det som syns gäller från och till.
    valid: Option<(i64, i64)>,
    /// Så långt har filmen spelats, när det senast frågades vad som syns.
    played: Option<i64>,
}

impl Texts {
    pub fn id(&self, second: bool) -> Option<Id> {
        self.shown[usize::from(second)].id
    }

    pub fn set_look(&mut self, look: Look) {
        (self.look, self.valid) = (look, None);
    }

    pub fn look(&self) -> Look {
        self.look
    }

    /// Plats för en egen fil, som fylls när den är läst.
    pub fn add(&mut self, language: Option<String>, name: Option<String>) -> Id {
        let id = (OWN | self.added & 0xffff, 0);
        self.added += 1;
        self.own.push(Own { id, language, name, cues: Vec::new() });
        id
    }

    /// Utan texter tas platsen bort.
    pub fn loaded(&mut self, id: Id, cues: Vec<Cue>) {
        if cues.is_empty() {
            return self.own.retain(|o| o.id != id);
        }
        let Some(own) = self.own.iter_mut().find(|o| o.id == id) else { return };
        own.cues = cues;
        for shown in self.shown.iter_mut().filter(|s| s.id == Some(id)) {
            shown.timeline = Timeline::of(own.cues.clone());
        }
        self.valid = None;
    }

    fn select(&mut self, second: bool, choice: Option<&Choice>, only_forced: bool, tracks: &[Track]) {
        let shown = &mut self.shown[usize::from(second)];
        if shown.id == choice.map(|c| c.id) && shown.only_forced == only_forced {
            return;
        }
        self.valid = None;
        *shown = Shown { only_forced, ..Shown::default() };
        let Some(Choice { id, language, .. }) = choice else { return };
        if let Some(own) = self.own.iter().find(|o| o.id == *id) {
            shown.timeline = Timeline::of(own.cues.clone());
        } else if let Some(track) = tracks.iter().find(|t| t.id == id.0)
            && let Some(mut decoder) = text::Decoder::new(track, id.1)
        {
            if only_forced {
                decoder.only_forced();
            }
            for (_, time, packet) in self.packets.iter().filter(|p| p.0 == id.0) {
                shown.timeline.extend(decoder.decode(packet, Some(*time)));
            }
            shown.decoder = Some(decoder);
        } else {
            return;
        }
        (shown.id, shown.language) = (Some(*id), language.as_deref().map(Arc::from));
    }

    pub fn push(&mut self, track: u32, time: i64, packet: Packet) {
        for shown in self.shown.iter_mut().filter(|s| s.id.is_some_and(|id| id.0 == track)) {
            let events = shown.decoder.as_mut().map(|d| d.decode(&packet, Some(time))).unwrap_or_default();
            if !events.is_empty() {
                shown.timeline.extend(events);
                self.valid = None;
            }
        }
        self.bytes += packet.data.len();
        self.packets.push_back((track, time, packet));
        // Åldern räknas från det som visas: i en film med låg bithastighet är minuter lästa i förväg.
        let last = self.played.map(|played| played.min(time) - HISTORY);
        while self.packets.front().is_some_and(|p| last.is_some_and(|last| p.1.saturating_add(kept(&p.2)) < last)) || self.bytes > MOST_BYTES || self.packets.len() > MOST_PACKETS {
            let Some(old) = self.packets.pop_front() else { break };
            self.bytes -= old.2.data.len();
        }
    }

    /// Allt som är läst och sparat, med sin tid. Textningen i bilden följer redan med den.
    pub fn read(&self) -> impl Iterator<Item = (i64, bool, &Packet)> {
        self.packets.iter().filter(|p| p.0 != CAPTIONS).map(|(_, time, packet)| (*time, false, packet))
    }

    pub fn finish(&mut self) {
        for shown in &mut self.shown {
            shown.timeline.extend(shown.decoder.as_mut().map(text::Decoder::finish).unwrap_or_default());
        }
        self.valid = None;
    }

    /// Någon har spolat.
    pub fn seek(&mut self) {
        self.packets.clear();
        (self.bytes, self.valid, self.played) = (0, None, None);
        for shown in &mut self.shown {
            shown.timeline.seek();
            shown.decoder.iter_mut().for_each(text::Decoder::reset);
        }
    }

    /// Det som syns vid `time`, så som det ska ritas. Samma `Arc` så länge inget ändras.
    pub fn visible(&mut self, time: i64) -> Option<Arc<Vec<Cue>>> {
        self.played = Some(time);
        if self.valid.is_none_or(|(from, to)| time < from || time >= to) {
            let (mut now, mut until) = (Vec::new(), i64::MAX);
            for (n, shown) in self.shown.iter_mut().enumerate() {
                let language = shown.language.as_ref();
                now.extend(shown.timeline.visible(time).into_iter().map(|c| self.look.apply(c, language, n == 1)));
                until = until.min(shown.timeline.next_change(time).unwrap_or(i64::MAX));
            }
            if self.cues.as_deref().map_or(&[][..], |s| s) != now {
                self.cues = (!now.is_empty()).then(|| Arc::new(now));
            }
            self.valid = Some((time, until));
        }
        self.cues.clone()
    }
}

impl State {
    /// Allt i strömmen, sedan textningen i bilden, och sist de egna undertexterna.
    fn available(&self, tracks: &[Track]) -> Vec<Choice> {
        let mut all = choices(tracks);
        let captions = self.captions.track(CAPTIONS);
        let named = choices(captions.as_slice()).into_iter().map(|c| Choice { name: self.captions.name(c.id.1), ..c });
        all.extend(named);
        all.extend(self.texts.own.iter().map(|o| Choice {
            kind: Kind::Text, id: o.id, codec: Codec::Text, layer: 0, atmos: false, language: o.language.clone(), name: o.name.clone(), default: false,
            forced: false, hearing_impaired: false, described: false, selected: false, second: false,
        }));
        all
    }

    pub fn choices(&self) -> Vec<Choice> {
        let (tracks, audio) = self.heard_tracks();
        let mut all = self.available(tracks);
        for c in &mut all {
            c.layer = self.layers.iter().find(|l| c.kind == Kind::Audio && l.0 == c.id.0).map_or(0, |l| l.1);
            c.atmos |= c.kind == Kind::Audio && self.objects.contains(&(c.id.0, true));
            c.second = c.kind == Kind::Text && self.texts.id(true) == Some(c.id);
            c.selected = match c.kind {
                Kind::Audio => audio == Some(c.id.0),
                Kind::Text => self.texts.id(false) == Some(c.id),
            };
        }
        all
    }

    /// Väljer på nytt när spåren eller önskemålen har ändrats.
    pub fn select(&mut self, wishes: &Wishes) {
        let all = self.available(&self.tracks);
        let captions = self.captions.track(CAPTIONS);
        let tracks: Vec<Track> = if captions.is_some() { self.tracks.iter().cloned().chain(captions).collect() } else { Vec::new() };
        let audio = best(&all, Kind::Audio, self.audio_pick, &wishes.audio).map(|c| c.id.0).or_else(|| {
            let of = || all.iter().filter(|c| c.kind == Kind::Audio);
            of().min_by_key(|c| (c.described, !c.default)).map(|c| c.id.0)
        });
        // Försvinner spåret en stund väntar vi på det.
        self.coming = None;
        if audio.is_some() && audio != self.audio_track {
            // Det som ligger för sig måste hämtas först, och det förra hörs så länge.
            let next = self.audio.iter().find_map(|p| p.time);
            let here = self.spare.iter().any(|p| Some(p.0) == audio && p.1.time >= next);
            if audio.and_then(lane_of).is_some() && !here && self.sound_begun {
                self.coming = audio;
            } else if self.is_onward(audio) {
                self.take_over(audio);
            } else {
                self.switch(audio);
            }
        }
        self.has_audio |= audio.is_some();
        let text = if self.text_pick == Pick::Off {
            None
        } else {
            let spoken = all.iter().find(|c| c.kind == Kind::Audio && Some(c.id.0) == self.audio_track);
            let needed = |c: &&Choice| {
                let same = |a: &Option<String>, b: &Option<String>| a.as_deref().zip(b.as_deref()).is_some_and(|(a, b)| same_language(a, b));
                c.kind == Kind::Text && spoken.is_some_and(|s| same(&s.language, &c.language))
            };
            let named = |c: &&Choice| c.forced && needed(c);
            if self.set.only_forced && !matches!(self.text_pick, Pick::This(id) if all.iter().any(|c| c.kind == Kind::Text && c.id == id)) {
                // Hela spår med märket först, sedan bildtexter som märker varje bild.
                let part = |keep: fn(&Choice) -> bool| all.iter().filter(|c| keep(c)).cloned().collect::<Vec<_>>();
                let within = [part(|c| c.forced), part(|c| !c.forced && matches!(c.codec, Codec::Pgs | Codec::VobSub))];
                let found = within.iter().find_map(|w| best(w, Kind::Text, Pick::Auto, &wishes.text).or_else(|| w.iter().find(needed)).map(|c| c.id));
                all.iter().find(|c| c.kind == Kind::Text && Some(c.id) == found)
            } else {
                best(&all, Kind::Text, self.text_pick, &wishes.text).or_else(|| all.iter().find(named))
            }
        };
        let by_hand = text.is_some_and(|c| self.text_pick == Pick::This(c.id));
        let only_forced = self.set.only_forced && !by_hand && text.is_some_and(|c| !c.forced);
        let tracks = if tracks.is_empty() { &self.tracks } else { &tracks };
        self.texts.select(false, text, only_forced, tracks);
        // Av de texter som hämtas för sig kommer bara en åt gången.
        let taken = text.and_then(|c| lane(c.id));
        let second = all.iter().find(|c| {
            c.kind == Kind::Text && Some(c.id) == self.second_pick && text.is_none_or(|t| t.id != c.id)
                && (taken.is_none() || lane(c.id).is_none())
        });
        self.texts.select(true, second, false, tracks);
    }

    /// Vilka egna strömmar ljudet och texten ska komma från.
    pub fn apart(&self) -> (Option<usize>, Option<usize>) {
        (self.coming.or(self.audio_track).and_then(lane_of), [false, true].into_iter().find_map(|n| self.texts.id(n).and_then(lane)))
    }

    /// Är det sändningen som har bytt spår, och inte någon som valde? Tabellen läses långt
    /// före det som hörs, och gäller först där den står. Inget förra spår är nästa låt, som
    /// inte ska tonas in.
    fn is_onward(&self, to: Option<u32>) -> bool {
        let Some(from) = self.audio_track else { return false };
        let there = self.tracks.iter().any(|t| t.id == from);
        to.and_then(lane_of).is_none() && !self.audio.is_empty() && (!there || self.arrived.iter().any(|id| Some(*id) == to))
    }

    /// Det som är läst av det förra spåret hörs till slut, och sedan fortsätter det nya.
    fn take_over(&mut self, to: Option<u32>) {
        self.audio_track = to;
        let last = self.audio.iter().rev().find_map(|p| p.time);
        let mut first = true;
        for (track, mut packet) in std::mem::take(&mut self.spare) {
            if Some(track) != to || packet.time <= last {
                self.spare.push_back((track, packet));
                continue;
            }
            packet.item.discontinuity |= std::mem::take(&mut first);
            self.audio_bytes += packet.item.data.len();
            self.audio.push_back(packet);
        }
        self.audio_begins = first;
    }

    /// Byter ljud på samma ställe. Det som är läst i förväg finns kvar.
    fn switch(&mut self, to: Option<u32>) {
        let from = std::mem::replace(&mut self.audio_track, to);
        let Some(from) = from else { return };
        let queued = std::mem::take(&mut self.audio);
        let now = self.clock.now(Instant::now()).map(|t| t as i64);
        // Är det tyst en lång stund i det förra kan det nya höras tidigare.
        let soon = now.map_or(i64::MAX, |now| now + SECOND);
        let cut = queued.iter().find_map(|p| p.time).map(|t| t.min(soon)).or(now).unwrap_or(i64::MIN);
        self.audio_bytes = 0;
        let mut first = true;
        for (track, mut packet) in std::mem::take(&mut self.spare) {
            if Some(track) != to {
                self.spare.push_back((track, packet));
            } else if packet.time.is_some_and(|t| t >= cut) {
                packet.item.discontinuity |= std::mem::take(&mut first);
                self.audio_bytes += packet.item.data.len();
                self.audio.push_back(packet);
            }
        }
        // Finns inget läst gäller det nästa paket i stället.
        self.audio_begins = first;
        self.spare.extend(queued.into_iter().map(|p| (from, p)));
        self.spare.make_contiguous().sort_by_key(|p| p.1.time);
    }

    pub fn push_audio(&mut self, track: u32, time: Option<i64>, fresh: bool, mut packet: Packet) {
        if lane_of(track).is_some() && let Some(have) = self.have {
            // Långt före är en ny klocka, inte något vi redan har.
            if time.is_some_and(|t| t <= have && have - t < 60 * SECOND) {
                return;
            }
            self.have = None;
        }
        let format = self.sounds.iter().find(|s| s.0 == track).map(|s| s.1.clone());
        if self.audio_track == Some(track) {
            packet.discontinuity |= std::mem::take(&mut self.audio_begins);
            self.audio_bytes += packet.data.len();
            let begins = std::mem::take(&mut self.queue.begins);
            self.audio.push_back(Timed { time, fresh, begins, item: packet, format });
        } else if time.is_some() {
            self.spare.push_back((track, Timed { time, fresh, begins: false, item: packet, format }));
            let next = self.audio.iter().find_map(|p| p.time);
            if self.coming == Some(track) && next.is_none_or(|next| time >= Some(next)) {
                self.coming = None;
                self.switch(Some(track));
            }
        }
    }

    /// Ser efter vilket lager ett ljud från MPEG är i. Behållaren säger det sällan säkert.
    pub fn note_layer(&mut self, packet: &Packet) {
        if !self.sounds.iter().any(|s| s.0 == packet.track && s.1.0 == Codec::MpegAudio) {
            return;
        }
        let Some(layer) = bare::layer(&packet.data) else { return };
        match self.layers.iter_mut().find(|l| l.0 == packet.track) {
            Some(known) => known.1 = layer,
            None => self.layers.push((packet.track, layer)),
        }
    }

    /// Ser efter om ljudet har objekt. I en sändning kan det ändras mellan programmen.
    pub fn note_objects(&mut self, packet: &Packet) {
        let Some(codec) = self.sounds.iter().find(|s| s.0 == packet.track).map(|s| s.1.0) else { return };
        let Some(seen) = atmos::seen(codec, &packet.data) else { return };
        match self.objects.iter_mut().find(|o| o.0 == packet.track) {
            Some(known) => known.1 = seen,
            None => self.objects.push((packet.track, seen)),
        }
    }

    /// Kastar ljud vid sidan av som redan har passerat.
    pub fn trim_spare(&mut self) {
        let now = self.clock.now(Instant::now()).map(|t| t as i64);
        let cut = self.audio.iter().find_map(|p| p.time).into_iter().chain(now).min();
        let mut bytes: usize = self.spare.iter().map(|p| p.1.item.data.len() + size_of::<Timed<Packet>>()).sum();
        while let Some((_, first)) = self.spare.front()
            && (bytes > MOST_BYTES || cut.is_some_and(|cut| first.time < Some(cut)))
        {
            bytes -= first.item.data.len() + size_of::<Timed<Packet>>();
            self.spare.pop_front();
        }
    }

    /// Beskrivningen av varje ljud, delad mellan alla dess paket.
    pub fn describe(&mut self) {
        for t in self.tracks.iter().filter(|t| decoder::can_play(t.codec)) {
            let new = || -> Format { (t.codec, t.private.as_slice().into(), None) };
            match self.sounds.iter_mut().find(|s| s.0 == t.id) {
                Some(s) if s.1.0 != t.codec || s.1.1[..] != t.private[..] => s.1 = new(),
                Some(_) => {}
                None => self.sounds.push((t.id, new())),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tomma_paket_fyller_ocksa_kon() {
        let of = |count: usize| {
            let one = || Timed { time: Some(0), fresh: false, begins: false, item: Packet::default(), format: None };
            State { audio: (0..count).map(|_| one()).collect(), has_audio: true, ..State::default() }
        };
        assert!(!of(100).full() && of(100_000).full());
    }

    /// Låg bithastighet: två minuter är lästa när texten väljs, men bara några sekunder spelade.
    #[test]
    fn texten_syns_genast_ocksa_nar_mycket_ar_last() {
        let mut texts = Texts::default();
        let line = |n: i64| Packet { track: 3, data: format!("rad {n}").into_bytes(), pts: Some((n * SECOND) as u64), duration: Some(SECOND as u64), ..Packet::default() };
        let read = |texts: &mut Texts, from: i64, to: i64| (from..to).for_each(|n| texts.push(3, n * SECOND, line(n)));
        read(&mut texts, 0, 60);
        texts.visible(6 * SECOND);
        read(&mut texts, 60, 120);
        let tracks = [track(3, Codec::Text, "swe", false, false)];
        let choice = Choice {
            kind: Kind::Text, id: (3, 0), codec: Codec::Text, layer: 0, atmos: false, language: None, name: None, default: false, forced: false,
            hearing_impaired: false, described: false, selected: false, second: false,
        };
        texts.select(false, Some(&choice), false, &tracks);
        assert!(texts.visible(6 * SECOND + SECOND / 2).is_some_and(|cues| cues.len() == 1), "ingen text");
        // Det som har passerat för länge sedan sparas inte.
        texts.visible(100 * SECOND);
        read(&mut texts, 120, 121);
        assert_eq!(texts.packets.front().map(|p| p.1), Some(70 * SECOND));
    }

    #[test]
    fn sprak_skrivs_pa_flera_satt() {
        for (a, b) in [("swe", "sv-SE"), ("SV", "swe"), ("ger", "deu"), ("de", "ger"), ("nb-NO", "nor"), ("xyz", "xyz")] {
            assert!(same_language(a, b) && same_language(b, a), "{a} {b}");
        }
        assert!(!same_language("swe", "eng") && !same_language("", "") && !same_language("und", "swe"));
    }

    fn track(id: u32, codec: Codec, language: &str, default: bool, forced: bool) -> Track {
        Track { language: Some(language.into()), default, forced, ..Track::new(id, codec) }
    }

    #[test]
    fn tva_texter_far_inte_bada_komma_for_sig() {
        let apart = |lane| track(crate::demux::auto::id_of(lane), Codec::WebVtt, "swe", false, false);
        let mut s = State { tracks: vec![track(1, Codec::Text, "swe", false, false), apart(1), apart(2)], ..State::default() };
        let own = s.texts.add(None, None);
        let ids = [s.tracks[0].id, s.tracks[1].id, s.tracks[2].id, own.0];
        for (first, second, right, fetched) in [(1, 2, false, Some(1)), (0, 2, true, Some(2)), (3, 1, true, Some(1)), (0, 3, true, None), (1, 1, false, Some(1))] {
            (s.text_pick, s.second_pick) = (Pick::This((ids[first], 0)), Some((ids[second], 0)));
            s.select(&Wishes::default());
            assert_eq!(s.texts.id(false), Some((ids[first], 0)));
            assert_eq!((s.texts.id(true).is_some(), s.apart().1), (right, fetched), "{first} {second}");
        }
    }

    #[test]
    fn valet_foljer_onskemalen() {
        let tracks = vec![
            track(1, Codec::MpegAudio, "eng", false, false),
            track(2, Codec::MpegAudio, "swe", true, false),
            track(3, Codec::Text, "eng", false, true),
            track(4, Codec::Text, "swe", false, true),
            track(5, Codec::Text, "swe", false, false),
        ];
        let mut s = State { tracks, ..State::default() };
        let mut got = |wishes: Wishes, audio: Pick, text: Pick| {
            (s.audio_pick, s.text_pick) = (audio, text);
            s.select(&wishes);
            (s.audio_track.unwrap(), s.texts.id(false).map(|i| i.0))
        };
        let wish = |audio: &str, text: &str| {
            let list = |l: &str| l.split(',').filter(|l| !l.is_empty()).map(String::from).collect();
            Wishes { audio: list(audio), text: list(text) }
        };
        let auto = Pick::Auto;
        assert_eq!(got(wish("", ""), auto, auto), (2, Some(4)), "filens förslag, och skyltar på samma språk");
        assert_eq!(got(wish("fi,en", ""), auto, auto), (1, Some(3)));
        assert_eq!(got(wish("en", "sv"), auto, auto), (1, Some(5)), "hela texten före skyltarna");
        assert_eq!(got(wish("en", "sv"), Pick::This((2, 0)), Pick::Off), (2, None));
        assert_eq!(got(wish("sv", ""), auto, auto).0, 2);
        assert_eq!(got(wish("", ""), Pick::This((9, 0)), Pick::This((3, 0))), (2, Some(3)), "ett spår som inte finns");
    }

    #[test]
    fn bara_tvingade() {
        let sound = track(1, Codec::MpegAudio, "eng", true, false);
        let all = vec![
            sound.clone(), track(2, Codec::Text, "swe", true, false), track(3, Codec::Ass, "swe", false, true),
            track(4, Codec::Pgs, "eng", false, false), track(5, Codec::Text, "eng", false, true), track(6, Codec::DvbSubtitle, "fin", false, false),
        ];
        let without = |ids: &[u32]| all.iter().filter(|t| !ids.contains(&t.id)).cloned().collect::<Vec<_>>();
        let got = |tracks: Vec<Track>, text: &str, pick: Pick| {
            let mut s = State { tracks, text_pick: pick, ..State::default() };
            s.set.only_forced = true;
            s.select(&Wishes { audio: vec![], text: text.split(',').filter(|l| !l.is_empty()).map(String::from).collect() });
            (s.texts.id(false).map(|i| i.0), s.texts.shown[0].only_forced)
        };
        let auto = Pick::Auto;
        assert_eq!(got(without(&[]), "sv", auto), (Some(3), false), "inte hela texten");
        assert_eq!(got(without(&[]), "", auto), (Some(5), false), "samma språk som ljudet");
        assert_eq!(got(without(&[3]), "sv", auto), (Some(5), false));
        assert_eq!(got(without(&[3, 5]), "sv", auto), (Some(4), true), "bildtexten kan ha tvingade bilder");
        assert_eq!(got(without(&[3, 4, 5]), "sv,fi", auto), (None, false), "DVB säger inget om det");
        assert_eq!(got(without(&[]), "sv", Pick::This((4, 0))), (Some(4), false), "för hand är allt");
        assert_eq!(got(without(&[]), "sv", Pick::This((9, 0))), (Some(3), false), "ett spår som inte finns");
        assert_eq!(got(without(&[]), "sv", Pick::Off), (None, false));
    }
}
