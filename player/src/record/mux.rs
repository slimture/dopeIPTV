//! Lägger paketen från läsaren på en enda tidslinje: börjar på en
//! nyckelbild, väver ihop spåren efter tid och fogar ihop det som var avbrutet.
use super::Unit;
use super::container::{Container, Format};
use super::disk::Patch;
use super::fail::Fail;
use super::frames::{cut, length};
use super::options::Options;
use super::order::Order;
use super::recode::Recoder;
use super::remake::{self, Remake, Want};
use super::shape::Shape;
use super::timeline::{HOLE, Kind, ROUNDING, SECOND, Timeline, WRAP};
use crate::audio::decoder;
use crate::demux::auto::lane_of;
use crate::demux::mkv::NAMELESS;
use crate::demux::{Codec, Packet, Track};
use crate::net::Cause;
use crate::player::join::{Memory, Seen};
use crate::player::tracks::same_language;
use crate::player::unplayable::lost_picture;
use std::collections::VecDeque;
use std::sync::Arc;
use std::time::Instant;

/// Så länge väntar ett spår på ett annat innan det skrivs ändå, i samma ström
/// och när ljudet hämtas för sig i långa bitar.
const TOGETHER: i64 = 3 * SECOND;
const APART: i64 = 15 * SECOND;
/// Och så mycket får vänta som mest, i bytes.
const MOST: usize = 48 << 20;
/// Så många texter väntar på att tidslinjen börjar.
const MOST_UNPLACED: usize = 1000;
/// Så länge väntar ljudet på en bild som aldrig kommer, och på en nyckelbild.
const NO_PICTURE: i64 = 5 * SECOND;
const NO_KEY: i64 = 20 * SECOND;

struct Slot {
    /// Numret hos läsaren. Inget när spåret är borta.
    track: Option<u32>,
    shape: Shape,
    private: Vec<u8>,
    /// Numret i filen, och om det står i tabellen.
    stream: usize,
    listed: bool,
    video: bool,
    text: bool,
    memory: Memory,
    broken: bool,
    /// Strömmen säger själv när bilderna ska avkodas.
    timed: bool,
    order: Order,
    /// Bilderna går inte att avkoda förrän nästa nyckelbild.
    needs_key: bool,
    /// Bilder före den här tiden bygger på det som saknas.
    from: Option<i64>,
    begun: bool,
    last: i64,
    queue: VecDeque<Unit>,
    /// De andra väntar på det här spåret.
    awaited: bool,
    /// Ljudet görs om på vägen till filen.
    recoder: Option<Recoder>,
    /// Bilden görs om, eller kan behöva det.
    want: Want,
    /// Texten bränns in i bilden, och ligger inte i filen.
    burnt: bool,
    /// Spåret så som avkodaren ska veta det, för bild som görs om och inbränd text.
    source: Option<Arc<Track>>,
}

pub struct Mux {
    tracks: Vec<Track>,
    slots: Vec<Slot>,
    format: Format,
    options: Options,
    pub file: Box<dyn Container>,
    timeline: Timeline,
    remember: bool,
    /// Tiden för den första bilden. Inget skrivs innan den har kommit.
    start: Option<i64>,
    first: Option<i64>,
    /// Ljud och text som kom före den.
    early: VecDeque<(usize, Unit)>,
    /// Text som kom innan något visade var i tiden vi är.
    unplaced: Vec<Packet>,
    seen_picture: bool,
    front: i64,
    end: i64,
    waiting: usize,
    /// Färdigt att skriva.
    pub out: Vec<u8>,
    /// Spår som inte kan ligga i filen, och varför.
    pub omitted: Vec<String>,
    /// Varför bilden inte är med, när vi inte ens kan läsa vad den är.
    unread: Option<String>,
    /// Ljud som någon bad om men som inte finns.
    pub lacks: Vec<String>,
    /// Numren på ljuden i källan, och de som har kommit.
    sounds: Vec<u32>,
    heard: Vec<usize>,
    /// Bilder som inte gick att avkoda och därför inte är med.
    pub skipped: u64,
    pub remake: Remake,
    /// Undertexten som ska brännas in, som spår och sida.
    burn: Option<(u32, usize)>,
    arrived: Option<Instant>,
    /// Nästa pakets tid i källan, och vilken tid i paketen som var vilken där.
    landed: Option<i64>,
    away: Option<(i64, i64)>,
    /// Paketets tid i källan, och den där inspelningen började.
    shown: Option<i64>,
    started: Option<i64>,
}

impl Mux {
    /// `remember`: känn igen det som kommer igen efter ett avbrott.
    pub fn new(format: Format, options: Options, name: String, remember: bool) -> Self {
        Self {
            tracks: Vec::new(), slots: Vec::new(), format, file: format.container(&options, &name), remake: Remake::new(format, &options), burn: None, arrived: None, options, timeline: Timeline::default(), remember,
            start: None, first: None, early: VecDeque::new(), unplaced: Vec::new(), seen_picture: false, front: i64::MIN, end: 0, waiting: 0,
            out: Vec::new(), omitted: Vec::new(), lacks: Vec::new(), unread: None, sounds: Vec::new(), heard: Vec::new(), skipped: 0, landed: None, away: None, shown: None, started: None,
        }
    }

    pub fn has_begun(&self) -> bool {
        self.start.is_some()
    }

    /// Så många sekunder är skrivna.
    pub fn seconds(&self) -> f64 {
        self.start.map_or(0.0, |start| (self.end - start).max(0) as f64 / SECOND as f64)
    }

    /// Så många sekunder in i källan började det.
    pub fn started(&self) -> Option<f64> {
        self.started.map(|t| t.max(0) as f64 / SECOND as f64)
    }

    pub fn landed(&mut self, time: Option<i64>) {
        (self.landed, self.away) = (time, if time.is_none() { Some((0, 0)) } else { None });
    }

    /// Varför en bild vi inte känner igen inte följer med, när innehållet har fått visa vad det är.
    pub fn unread(&self, end: bool) -> Option<&str> {
        self.unread.as_deref().filter(|_| end || self.seconds() > 1.0)
    }

    pub fn joined(&self) -> u64 {
        self.timeline.joined
    }

    /// Allt som finns i strömmen nu. Går bilden inte att spara är det ett fel.
    pub fn tracks(&mut self, mut tracks: Vec<Track>) -> Result<(), Fail> {
        self.sounds = sounds(&tracks);
        self.unread = if matches!(self.format, Format::Wav | Format::Vtt) {
            None
        } else if let Some(format) = lost_picture(&tracks, Codec::is_video) {
            Some(format!("bilden är inte med: {format} stöds inte"))
        } else {
            let nameless = tracks.iter().any(|t| t.codec_id == NAMELESS) && !tracks.iter().any(|t| t.codec.is_video());
            nameless.then(|| "ett spår är inte med: filen är skadad, och det går inte att se vad det är".into())
        };
        chosen(&mut tracks, &self.options);
        let mut pictures = tracks.iter().filter(|t| t.codec.is_video() && shape(t, self.format, &self.options).is_ok());
        let first = pictures.clone().next();
        let picture = pictures.find(|t| t.default).or(first).map(|t| t.id);
        if self.format != Format::Wav && picture.is_none() && let Some(track) = tracks.iter().find(|t| t.codec.is_video()) {
            return shape(track, self.format, &self.options).map(|_| ()).map_err(|why| Fail::new(Cause::Container, why));
        }
        // Numret kan betyda något annat när spåren blir fler, så den som är vald får vara det.
        if self.burn.is_none_or(|b| tracks.iter().all(|t| t.id != b.0)) {
            self.burn = remake::burnt(&tracks, self.format, &self.options);
        }
        self.tracks = tracks;
        self.tracks.retain(|t| !t.codec.is_video() || Some(t.id) == picture);
        if self.format == Format::Wav {
            self.one_sound();
        }
        if self.format == Format::Vtt {
            self.tracks.retain(|t| !decoder::can_play(t.codec));
        }
        self.tracks.retain(|t| {
            let known = !matches!(t.codec, Codec::Unknown(_));
            if known && self.burn.is_none_or(|b| b.0 != t.id) && let Err(why) = shape(t, self.format, &self.options) && !self.omitted.contains(&why) {
                self.omitted.push(why);
            }
            known
        });
        // Det som är borta tar någon likadan över, annars slutar det.
        for slot in &mut self.slots {
            let burn = self.burn.map(|b| b.0);
            match self.tracks.iter().find(|t| Some(t.id) == slot.track && slot.burnt == (Some(t.id) == burn) && slot.fits(t, self.format, &self.options)) {
                Some(track) => slot.describe(track, self.format, &self.options, &mut *self.file),
                None => slot.track = None,
            }
        }
        for track in self.tracks.clone() {
            // Det som ligger för sig hämtas kanske aldrig, så det får vänta tills det kommer.
            // Men ett ljud som någon har valt är på väg.
            let coming = self.sounds.contains(&track.id) && first_apart(&self.sounds, &self.options) == Some(track.id);
            if lane_of(track.id).is_none() || coming {
                self.slot(track.id);
            }
        }
        self.retire();
        Ok(())
    }

    /// Bara ett ljud får plats: det första på det språk som önskas helst.
    fn one_sound(&mut self) {
        let sounds = || self.tracks.iter().filter(|t| decoder::can_play(t.codec));
        let speaks = |t: &&Track, wanted: &str| t.language.as_deref().is_some_and(|l| same_language(l, wanted));
        let mut wished = self.options.languages.iter().filter_map(|l| sounds().filter(|t| speaks(t, l)).min_by_key(|t| (t.described, !t.default)));
        let one = wished.next().or(sounds().min_by_key(|t| (t.described, !t.default))).map(|t| t.id);
        self.tracks.retain(|t| Some(t.id) == one);
    }

    pub fn is_worth(&self, tracks: &[Track]) -> bool {
        worth(tracks, self.format, &self.options)
    }

    /// Spår utan läsare tas bort ur tabellen när det sista är skrivet.
    fn retire(&mut self) {
        for slot in self.slots.iter_mut().filter(|s| s.track.is_none() && s.listed) {
            (slot.awaited, slot.listed) = (false, false);
            let queue = &mut slot.queue;
            slot.order.flush(&mut |unit| queue.push_back(unit));
            self.file.remove(slot.stream);
        }
    }

    /// Platsen för ett spår, som görs när den behövs.
    fn slot(&mut self, id: u32) -> Option<usize> {
        if let Some(at) = self.slots.iter().position(|s| s.track == Some(id)) {
            return Some(at);
        }
        let track = self.tracks.iter().find(|t| t.id == id)?;
        let burnt = self.burn.is_some_and(|b| b.0 == id);
        let shape = if burnt { Shape::untouched(track) } else { shape(track, self.format, &self.options).ok()? };
        if let Some(at) = self.slots.iter().position(|s| s.track.is_none() && s.listed && !burnt && s.fits(track, self.format, &self.options)) {
            self.slots[at].track = Some(id);
            self.slots[at].describe(track, self.format, &self.options, &mut *self.file);
            return Some(at);
        }
        let video = track.codec.is_video();
        let text = !video && !decoder::can_play(track.codec);
        let target = self.format.target(track, &self.options);
        let recoder = target.map(|t| Recoder::new(track, t));
        let want = remake::want(track, self.format, &self.options);
        let source = (burnt || want != Want::Copy).then(|| Arc::new(track.clone()));
        let stream = match () {
            () if burnt => 0,
            () if target.is_some() => self.file.add(&target.map_or_else(|| track.clone(), |t| t.track(track))),
            () if want == Want::Make => self.file.add(&remake::made(track)),
            () => self.file.add(track),
        };
        self.slots.push(Slot {
            want, burnt, source, recoder, track: Some(id), private: track.private.clone(), listed: !burnt, stream, shape, video, text,
            memory: Memory::default(), broken: false, timed: false, order: Order::default(), needs_key: video && self.start.is_some(),
            from: None, begun: false, last: i64::MIN, queue: VecDeque::new(), awaited: true,
        });
        Some(self.slots.len() - 1)
    }

    /// Strömmen är hämtad på nytt, och kan börja lite före där den slutade.
    pub fn lost(&mut self) {
        self.hole();
        self.slots.iter_mut().for_each(|s| s.memory.lost());
    }

    /// Något fattas här.
    pub fn hole(&mut self) {
        self.timeline.broken(HOLE);
        self.slots.iter_mut().for_each(|s| s.broken = true);
    }

    /// Något annat börjar, med egna tider.
    pub fn new_part(&mut self) {
        self.hole();
        self.timeline.broken(ROUNDING);
    }

    pub fn packet(&mut self, mut packet: Packet, arrived: Instant) {
        self.arrived = Some(arrived);
        // Också ett spår som inte ska med visar var i källan vi är.
        if self.start.is_none() && let Some(raw) = packet.pts && let Some(time) = self.landed.take() {
            self.away = Some((raw.wrapping_sub(packet.trim_start / 100_000 * 9) as i64, time));
        }
        let Some(at) = self.slot(packet.track) else { return };
        if !self.options.sounds.is_empty() && let Some(n) = self.sounds.iter().position(|id| *id == packet.track) && !self.heard.contains(&n) {
            self.heard.push(n);
        }
        let slot = &mut self.slots[at];
        if slot.text && !self.timeline.has_begun() {
            if self.unplaced.len() < MOST_UNPLACED {
                self.unplaced.push(packet);
            }
            return;
        }
        if self.remember {
            match slot.memory.look(&packet) {
                Seen::New => {}
                Seen::Onward => {
                    slot.broken = false;
                    self.timeline.intact(at as u32);
                }
                Seen::Again | Seen::Unsure => return,
            }
        }
        let broken = std::mem::take(&mut slot.broken);
        slot.needs_key |= broken && slot.video;
        let fresh = broken || packet.discontinuity;
        let key = slot.shape.convert(&mut packet);
        slot.timed |= packet.ahead.is_some();
        // Det som ska kastas i början ligger före paketets tid.
        let trim = if slot.video { 0 } else { packet.trim_start / 100_000 * 9 };
        packet.pts = packet.pts.map(|pts| pts.wrapping_sub(trim));
        if self.start.is_none() && let Some(raw) = packet.pts.map(|pts| pts as i64) {
            // Räknaren i TS slår runt.
            let since = |from: i64| if raw - from < -WRAP / 2 { raw - from + WRAP } else { raw - from };
            self.shown = self.away.map(|(from, time)| time + since(from));
        }
        let ahead = packet.ahead.unwrap_or(0) as i64;
        let kind = match () {
            () if slot.text => Kind::Sparse,
            () if slot.video && !slot.timed => Kind::Shuffled,
            () => Kind::Steady,
        };
        let long = if slot.video || slot.text { 0 } else { length(&packet.data) };
        let time = match packet.pts.map(|pts| self.timeline.place(at as u32, pts.wrapping_sub(ahead as u64), long, kind)) {
            Some(Some((time, over))) => match cut(&mut packet.data, over) {
                Some(gone) => Some(time + gone),
                None => return,
            },
            Some(None) => return,
            None => None,
        };
        let unit = Unit { fresh, pts: time.map(|t| t + ahead), order: time.unwrap_or(slot.last), key: key && slot.video, data: packet.data, duration: packet.duration.map(|d| d as i64), settings: packet.settings, track: slot.source.clone(), arrived: self.arrived, torn: packet.torn };
        slot.last = unit.order;
        self.seen_picture |= slot.video;
        self.gate(at, unit);
        for text in std::mem::take(&mut self.unplaced) {
            self.packet(text, arrived);
        }
    }

    /// Släpper fram det som går att spela.
    fn gate(&mut self, at: usize, mut unit: Unit) {
        let Some(start) = self.start else { return self.begin(at, unit) };
        let slot = &mut self.slots[at];
        if slot.needs_key {
            if !unit.key {
                self.skipped += 1;
                return;
            }
            (slot.needs_key, slot.from) = (false, unit.pts);
        }
        if let Some(pts) = unit.pts.filter(|&pts| pts < start && !slot.video && !slot.text) {
            let Some(gone) = cut(&mut unit.data, start - pts) else { return };
            (unit.pts, unit.order) = (Some(pts + gone), unit.order + gone);
        }
        // En text som syns redan när det börjar visas därifrån, så länge den hade kvar.
        if let (Some(pts), Some(long)) = (unit.pts.filter(|&pts| pts < start && slot.text && !slot.burnt), unit.duration)
            && pts + long > start
        {
            (unit.pts, unit.order, unit.duration) = (Some(start), start, Some(pts + long - start));
        }
        match (unit.pts, slot.from) {
            // En text som syns redan när det börjar ska med i bilden.
            (Some(pts), _) if pts < start - SECOND / 1000 && !slot.burnt => return,
            (Some(pts), Some(from)) if pts < from => {
                self.skipped += 1;
                return;
            }
            (Some(pts), Some(from)) if pts > from => slot.from = None,
            (None, _) if !slot.begun => return, // Fortsättningen på något som inte är med.
            _ => {}
        }
        slot.begun = true;
        self.waiting += unit.data.len();
        let mut add = |unit: Unit| {
            self.front = self.front.max(unit.order);
            slot.queue.push_back(unit);
        };
        if slot.video && !slot.timed {
            slot.order.push(unit, &mut add);
        } else {
            slot.order.flush(&mut add);
            add(unit);
        }
        slot.awaited |= slot.track.is_some();
    }

    fn begin(&mut self, at: usize, unit: Unit) {
        let Some(pts) = unit.pts else { return };
        let slot = &self.slots[at];
        let first = *self.first.get_or_insert(pts);
        // Ligger ljudet för sig kan bilden vara på väg.
        let picture = slot.track.and_then(lane_of).is_some() || self.tracks.iter().any(|t| t.codec.is_video());
        let patience = if self.seen_picture { NO_KEY } else { NO_PICTURE };
        let ready = if slot.video { unit.key } else { !picture && !slot.text } || pts - first > patience;
        if !ready {
            if !slot.video {
                self.early.push_back((at, unit));
                while self.early.front().is_some_and(|e| e.1.order < pts - APART) {
                    self.early.pop_front();
                }
            }
            return;
        }
        (self.start, self.started) = (Some(pts), self.shown);
        self.end = pts;
        let early = std::mem::take(&mut self.early);
        self.gate(at, unit);
        early.into_iter().for_each(|(at, unit)| self.gate(at, unit));
    }

    /// Lägger det som är klart i `out`. Med `all` kommer inget mer.
    pub fn drain(&mut self, all: bool) {
        if self.start.is_none() {
            return;
        }
        if all {
            for slot in &mut self.slots {
                let queue = &mut slot.queue;
                slot.order.flush(&mut |unit| queue.push_back(unit));
            }
        }
        let patience = if self.slots.iter().any(|s| s.track.and_then(lane_of).is_some()) { APART } else { TOGETHER };
        loop {
            let next = self.slots.iter().enumerate().filter_map(|(at, s)| Some((s.queue.front()?.order, at))).min();
            let Some((order, at)) = next else { break };
            let empty = |s: &Slot| s.awaited && s.queue.is_empty() && !s.text;
            if !all && self.slots.iter().any(empty) {
                if self.front - order < patience && self.waiting < MOST {
                    break;
                }
                // De får komma med igen när de har något.
                self.slots.iter_mut().filter(|s| empty(s)).for_each(|s| s.awaited = false);
            }
            if let Some(unit) = self.slots[at].queue.pop_front() {
                self.waiting -= unit.data.len();
                self.write(at, unit);
            }
            self.pour(false);
        }
        self.pour(false);
    }

    /// Lägger det i filen, eller låter det vänta på bilden som görs om.
    fn put(&mut self, stream: usize, unit: Unit) {
        if self.remake.is_on() { self.remake.other(stream, unit) } else { self.file.write(stream, unit, &mut self.out) }
    }

    /// Det som har blivit klart sedan den gjordes om.
    fn pour(&mut self, all: bool) {
        while let Some((stream, unit, picture)) = if all { self.remake.rest() } else { self.remake.next() } {
            if picture {
                self.end = self.end.max(self.start.unwrap_or(0) + unit.pts.unwrap_or(unit.order));
            }
            self.file.write(stream, unit, &mut self.out);
        }
    }

    fn write(&mut self, at: usize, unit: Unit) {
        let (slot, start) = (&mut self.slots[at], self.start.unwrap_or(0));
        if slot.want == Want::Look && unit.key && remake::is_over(&unit.data, &self.options.pictures) {
            slot.want = Want::Make;
        }
        let again = slot.want == Want::Make;
        if !slot.text && !again {
            let long = if slot.video { 0 } else { length(&unit.data) };
            self.end = self.end.max(unit.pts.unwrap_or(unit.order) + long);
        }
        let unit = Unit { pts: unit.pts.map(|pts| pts - start), order: unit.order - start, ..unit };
        let stream = slot.stream;
        if slot.burnt {
            return self.remake.text(unit, self.burn.map_or(0, |b| b.1));
        }
        if again {
            return self.remake.picture(stream, unit);
        }
        let Some(recoder) = &mut slot.recoder else { return self.put(stream, unit) };
        let mut made = Vec::new();
        if unit.fresh {
            recoder.broken(&mut made);
        }
        recoder.push(unit, &mut made);
        made.into_iter().for_each(|unit| self.put(stream, unit));
    }

    pub fn expect(&mut self, seconds: f64) {
        self.file.expect(seconds);
    }

    /// Slutet på filen. Rättelserna görs i tur och ordning efteråt.
    pub fn finish(&mut self) -> Vec<Patch> {
        self.drain(true);
        for n in self.options.sounds.iter().filter(|n| !self.heard.contains(n)) {
            self.lacks.push(match self.sounds.get(*n).map(|id| lane_of(*id)) {
                None => format!("ljudspår {n} finns inte"),
                Some(Some(_)) => format!("ljudspår {n} kom inte: bara ett av dem som ligger för sig i en lista hämtas"),
                Some(None) => format!("ljudspår {n} har inget ljud"),
            });
        }
        if !self.has_begun() {
            return Vec::new();
        }
        for at in 0..self.slots.len() {
            let (slot, mut made) = (&mut self.slots[at], Vec::new());
            if !slot.begun {
                continue;
            }
            slot.recoder.iter_mut().for_each(|r| r.finish(&mut made));
            let stream = slot.stream;
            made.into_iter().for_each(|unit| self.put(stream, unit));
        }
        self.remake.end();
        self.pour(true);
        let patches = self.file.finish(&mut self.out);
        if self.burn.is_none() && self.options.pictures.burn.is_some() && self.remake.is_wanted() {
            self.lacks.push("undertexten som skulle brännas in finns inte".into());
        }
        self.omitted.extend(self.file.omitted());
        patches
    }
}

impl Slot {
    /// Samma format, men avkodaren kan behöva veta något nytt.
    fn describe(&mut self, track: &Track, format: Format, options: &Options, file: &mut dyn Container) {
        if (self.shape.codec, &self.private) != (track.codec, &track.private) && let Ok(shape) = shape(track, format, options) {
            // En annan sorts bild går inte att avkoda mitt i.
            self.needs_key |= self.video && self.shape.codec != track.codec;
            (self.shape, self.private) = (shape, track.private.clone());
            self.source = self.source.as_ref().map(|_| Arc::new(track.clone()));
            match &mut self.recoder {
                Some(recoder) => recoder.follow(track),
                None if self.want == Want::Make => {}
                None => file.describe(self.stream, track),
            }
        }
    }

    /// Kan spåret fortsätta i samma ström i filen?
    fn fits(&self, track: &Track, format: Format, options: &Options) -> bool {
        if self.burnt {
            return self.shape.codec == track.codec && self.private == track.private;
        }
        if self.want == Want::Make {
            return track.codec.is_video() && shape(track, format, options).is_ok();
        }
        // Det som görs om blir detsamma, vad det än var.
        let same = self.recoder.is_some() || self.shape.codec == track.codec;
        self.recoder.is_some() == format.target(track, options).is_some()
            && same && (self.video || shape(track, format, options).is_ok_and(|s| s.stream == self.shape.stream))
    }
}

fn shape(track: &Track, format: Format, options: &Options) -> Result<Shape, String> {
    if remake::want(track, format, options) == Want::Make {
        return remake::shape(track);
    }
    match format.target(track, options) {
        // Det som ska göras om tar avkodaren emot som det är.
        Some(target) => Ok(Shape::recoded(track, target)),
        None => Shape::new(track, format),
    }
}

/// Ljuden i källan, i den ordning de räknas.
pub fn sounds(tracks: &[Track]) -> Vec<u32> {
    tracks.iter().filter(|t| decoder::can_play(t.codec)).map(|t| t.id).collect()
}

/// Bara de ljud som någon har valt.
fn chosen(tracks: &mut Vec<Track>, options: &Options) {
    let all = sounds(tracks);
    let wanted = |id: u32| options.sounds.is_empty() || options.sounds.iter().any(|n| all.get(*n) == Some(&id));
    tracks.retain(|t| !all.contains(&t.id) || wanted(t.id));
}

/// Det första av de valda som ligger för sig i en lista. Bara ett sådant hämtas.
pub fn first_apart(sounds: &[u32], options: &Options) -> Option<u32> {
    options.sounds.iter().filter_map(|n| sounds.get(*n).copied()).find(|id| lane_of(*id).is_some())
}

/// Finns det något här som går att spara?
pub fn worth(tracks: &[Track], format: Format, options: &Options) -> bool {
    let wanted = |t: &Track| match format {
        Format::Vtt => !t.codec.is_video(),
        Format::Wav => decoder::can_play(t.codec),
        _ => t.codec.is_video() || decoder::can_play(t.codec),
    };
    let mut tracks = tracks.to_vec();
    chosen(&mut tracks, options);
    tracks.iter().any(|t| wanted(t) && shape(t, format, options).is_ok())
}
