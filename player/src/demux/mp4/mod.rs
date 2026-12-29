//! MP4 och QuickTime (ISO 14496-12 och Apples QuickTime File Format).
//!
//! En vanlig fil har ett huvud, `moov`, med var varje prov ligger. Det kan
//! ligga sist, och proven kan ligga i vilken ordning som helst. En fil i bitar
//! har ett litet huvud före varje bit, `moof`, och läses rakt fram.
//!
//! Tiderna räknas om till 90 kHz en gång per prov: högst 5,6 mikrosekunder
//! fel, som aldrig växer.
use super::keys::{self, Keys};
use super::{Chapter, Codec, Demuxer, Lock, Packet, Tags, Track};
use boxes::{Bad, Boxes, Head, find};
use codec::Medium;
use crypt::{Guard, Secret};
use fragment::{Defaults, Run};
use header::Edit;
use seek::Seeking;
use std::collections::VecDeque;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::Arc;
use table::{Place, Sample, Table};

pub(super) mod boxes;
mod chapters;
mod codec;
pub(crate) mod crypt;
mod fragment;
mod header;
mod length;
mod seek;
mod table;

pub(crate) use codec::shorten;

const TICKS: i64 = 90_000;
/// Går så många prov i rad inte att låsa upp har nyckeln bytts mot en vi inte har.
const CLOSED: u32 = 50;
/// Större än så är det inte ett prov, utan en trasig längd.
const MAX_SAMPLE: u32 = 64 << 20;
const MAX_MOVIE: usize = 128 << 20;
const MAX_FRAGMENT: u64 = 16 << 20;
/// Närmare än så läser vi hellre rakt fram än hoppar.
const NEAR: u64 = 1 << 20;
/// Ligger bild och ljud längre isär än så i filen hämtas de var för sig.
const SPREAD: i64 = 2 * TICKS;
/// Så mycket ska ett hopp mellan bild och ljud ge, för att fler ska få göras.
const HOP: u64 = 256 << 10;
const FREE_HOPS: u64 = 64;

/// Börjar det här som en MP4? Sexton bytes räcker.
pub fn looks_like(data: &[u8]) -> bool {
    let Ok(Some(head)) = boxes::head(data) else { return false };
    let known = [
        b"ftyp", b"styp", b"moov", b"moof", b"sidx", b"mdat", b"free", b"skip", b"wide", b"pnot", b"prft", b"emsg", b"uuid",
    ];
    head.is_plausible() && known.contains(&&head.kind)
}

/// Ett prov med sin tid, redo att hämtas.
struct Ready {
    sample: Sample,
    /// När det avkodas, för att hålla spåren jämna.
    order: i64,
    pts: i64,
    duration: u64,
    trim_start: u64,
    trim_end: u64,
    /// Hänger inte ihop med det förra.
    fresh: bool,
    secret: Option<Secret>,
}

struct Stream {
    id: u32,
    medium: Medium,
    readable: bool,
    /// Vi vet vad det är.
    known: bool,
    webvtt: bool,
    /// Tiderna i provet räknas från spårets början, så avkodaren måste veta var det ligger.
    ttml: bool,
    /// Åtta bitar med tecken. Avkodaren vill ha dem utan.
    signed: bool,
    /// Spåret enligt varje beskrivning, och vilken som gäller. Tomt när det bara går att
    /// följa den första.
    setups: Vec<Option<Track>>,
    setup: u32,
    /// Alla ramar är lika långa: är den sista kortare är resten utfyllnad.
    whole: bool,
    timescale: u32,
    movie_scale: u32,
    table: Table,
    guard: Option<Guard>,
    /// Så många prov i rad har nyckeln saknats till.
    closed: u32,
    /// Nyckeln till det senaste provet som gick att låsa upp.
    opened: Option<[u8; 16]>,
    /// Var filen med tabellen börjar.
    base: u64,
    edits: Vec<Edit>,
    /// Var i klipplistan och i tabellen vi är.
    edit: usize,
    place: Place,
    runs: VecDeque<Run>,
    defaults: Defaults,
    group: u32,
    /// När nästa bit börjar, om den inte säger det själv.
    clock: i64,
    next: Option<Ready>,
    fresh: bool,
    lost: bool,
    /// Efter ett hopp: vänta på en nyckelbild från den här tiden.
    gate: Option<i64>,
    /// Provens innehåll är namn på kapitel. Sant när de ska hämtas först.
    titles: Option<bool>,
}

#[derive(Clone, Copy, PartialEq, Eq, Default)]
enum Mode {
    /// Låda för låda.
    #[default]
    Walk,
    /// Proven i `moov` hämtas där de ligger.
    Free,
    Done,
}

/// Läser en ström eller en fil. Hopp fungerar som i `MkvDemuxer`, men de kan
/// också behövas utan att någon har spolat: fråga `jump` före varje läsning.
#[derive(Default)]
pub struct Mp4Demuxer {
    buffer: Vec<u8>,
    /// Det här är redan läst i `buffer`.
    start: usize,
    /// Var i filen `buffer[start]` ligger.
    position: u64,
    /// Var filen det här hör till börjar. HLS skarvar många små.
    origin: u64,
    skip: u64,
    /// Går bara att läsa framåt.
    forward: bool,
    searching: bool,
    mode: Mode,
    /// Inuti `mdat`, som slutar här.
    data_end: Option<u64>,
    /// Hit ska vi när proven i `moov` är slut.
    resume: Option<u64>,
    /// Filen slutar här, märkte vi.
    limit: Option<u64>,
    /// Tiden för det första i bild eller ljud som låg bortom slutet.
    cut_at: Option<i64>,
    /// Så lång är en fil i bitar enligt huvudet eller registret först i den. `duration` kan vara
    /// uppskattad, när filen växer eller slutet är läst.
    stated: Option<u64>,
    /// Så långt fram har något prov legat.
    furthest: u64,
    hops: u64,
    delivered: u64,
    /// Summan av `moov`: i en sändning kommer det ofta igen.
    movie: Option<u64>,
    movie_end: u64,
    fragmented: bool,
    tracks: Vec<Track>,
    streams: Vec<Stream>,
    keys: Keys,
    out: VecDeque<Packet>,
    seeking: Seeking,
    length: length::Length,
    duration: Option<u64>,
    chapters: Vec<Chapter>,
    tags: Option<Arc<Tags>>,
    error: Option<String>,
    /// Något spår är krypterat med en nyckel vi inte har.
    shut: bool,
    /// Nästa huvud väntar på en nyckel från licensservern.
    held: bool,
    /// Mer kommer inte, så ett byte av beskrivning kan inte vänta.
    last: bool,
    /// Ställen där något var trasigt.
    pub losses: u64,
}

impl Stream {
    fn new(
        track: &Track, medium: Medium, (timescale, movie_scale): (u32, u32), table: Table, edits: Vec<Edit>,
        readable: bool, group: Option<u32>,
    ) -> Self {
        let place = table.find(edits.first().map_or(0, |e| e.first));
        Self {
            id: track.id,
            medium,
            readable,
            known: !matches!(track.codec, Codec::Unknown(_)),
            webvtt: track.codec == Codec::WebVtt,
            ttml: track.codec == Codec::Ttml,
            signed: false,
            setups: Vec::new(),
            setup: 0,
            whole: track.codec == Codec::Aac,
            timescale,
            movie_scale,
            table,
            guard: None,
            closed: 0,
            opened: None,
            base: 0,
            edits,
            edit: 0,
            place,
            runs: VecDeque::new(),
            defaults: Defaults::default(),
            group: group.unwrap_or(1),
            clock: 0,
            next: None,
            fresh: false,
            lost: false,
            gate: None,
            titles: None,
        }
    }

    /// En tid i spåret, räknad från ett klipps början, i 90 kHz.
    fn ticks(&self, time: i64, edit: &Edit) -> i64 {
        let (own, movie) = (i128::from(self.timescale), i128::from(self.movie_scale));
        let sum = i128::from(time - edit.media) * movie + i128::from(edit.out) * own;
        let (whole, half) = (own * movie, own * movie / 2);
        (sum * i128::from(TICKS) + half).div_euclid(whole).clamp(-(1 << 62), 1 << 62) as i64
    }

    /// Var provet ligger i spåret självt, i 90 kHz.
    fn place_of(&self, sample: &Sample) -> i64 {
        (i128::from(sample.show) * i128::from(TICKS)).div_euclid(i128::from(self.timescale.max(1))).clamp(0, 1 << 62) as i64
    }

    /// Tvärtom: var i spåret en tid ligger.
    fn media(&self, ticks: i64, edit: &Edit) -> i64 {
        let out = i128::from(edit.out) * i128::from(self.timescale) / i128::from(self.movie_scale);
        let time = i128::from(ticks) * i128::from(self.timescale) / i128::from(TICKS) - out + i128::from(edit.media);
        time.clamp(-(1 << 60), 1 << 60) as i64
    }

    fn nanos(&self, steps: i64) -> u64 {
        (i128::from(steps.max(0)) * 1_000_000_000 / i128::from(self.timescale)) as u64
    }

    /// Provets plats i filmen, och vad av det som bara ska avkodas.
    fn ready(&self, sample: Sample, edit: &Edit) -> Option<Ready> {
        let padding = if self.whole { self.table.padding(&sample) } else { 0 };
        let (first, last) = (sample.show - edit.media, sample.show - edit.media + sample.duration);
        let (mut start, mut end) = (0, 0);
        if first < 0 {
            if self.medium == Medium::Audio || last <= 0 {
                start = (-first).min(sample.duration).max(1);
            }
        }
        if let Some(length) = edit.length.filter(|&l| last > l) {
            if first >= length {
                end = sample.duration.max(1);
            } else if self.medium == Medium::Audio {
                end = last - length;
            }
        }
        end = end.max(0) + padding;
        // En text som aldrig syns behövs inte.
        if self.medium == Medium::Text && (start > 0 || end > 0) {
            return None;
        }
        // Det som syns eller hörs, när bara en del gör det.
        let shown = match self.medium {
            Medium::Audio => sample.duration + padding,
            _ => last.min(edit.length.unwrap_or(i64::MAX)).max(first) - if start > 0 { first } else { first.max(0) },
        };
        let duration = i128::from(shown) * i128::from(TICKS) + i128::from(self.timescale / 2);
        Some(Ready {
            sample,
            order: self.ticks(sample.decode, edit),
            pts: self.ticks(edit.media + first.max(0), edit).max(0),
            duration: (duration / i128::from(self.timescale)) as u64,
            trim_start: self.nanos(start),
            trim_end: self.nanos(end),
            fresh: false,
            secret: None,
        })
    }

    /// Tar fram nästa prov, först ur `moov` och sedan ur bitarna.
    fn prepare(&mut self) {
        while self.next.is_none() {
            let (sample, edit, secret) = if let Some(&edit) = self.edits.get(self.edit) {
                let found = if self.place.sample < edit.last { self.table.read(&self.place) } else { None };
                let Some((mut sample, after)) = found else {
                    self.edit += 1;
                    if let Some(next) = self.edits.get(self.edit) {
                        self.place = self.table.find(next.first);
                        self.fresh = true;
                    }
                    continue;
                };
                let secret = self.guard.as_ref().and_then(|g| g.table.get(self.place.sample)).cloned();
                self.place = after;
                sample.offset = sample.offset.saturating_add(self.base);
                (sample, edit, secret)
            } else {
                let Some(run) = self.runs.front_mut() else { return };
                let Some(mut sample) = run.next() else {
                    self.runs.pop_front();
                    continue;
                };
                let secret = run.secret().cloned();
                run.pass(&sample);
                // Märkningen slarvas det med för ljud och text.
                sample.key |= self.medium != Medium::Video;
                (sample, self.edits[0], secret)
            };
            if !self.readable || sample.size == 0 {
                continue;
            }
            if sample.size > MAX_SAMPLE {
                self.lost = true;
                continue;
            }
            self.next = self.ready(sample, &edit);
            if let Some(next) = &mut self.next {
                next.fresh = std::mem::take(&mut self.fresh);
                next.secret = secret;
            }
        }
    }

    /// Nästa prov går inte att läsa, och kanske inte många efter det heller:
    /// det som finns ligger mellan `from` och `to`.
    fn drop_next(&mut self, from: u64, to: u64) {
        (self.next, self.lost) = (None, true);
        if self.edit < self.edits.len() {
            self.place = self.table.pass(self.place, from.saturating_sub(self.base), to.saturating_sub(self.base));
        }
    }

    /// Kastar det som ligger bortom filens slut.
    fn cut(&mut self, limit: u64) -> bool {
        let mut any = false;
        loop {
            self.prepare();
            match &self.next {
                Some(n) if n.sample.offset.saturating_add(n.sample.size.into()) > limit => {
                    self.drop_next(0, limit);
                    any = true;
                }
                _ => return any,
            }
        }
    }

    /// Får provet lämnas ut, eller väntar spåret på en nyckelbild?
    fn open(&mut self, time: i64, key: bool) -> bool {
        const GIVE_UP: i64 = 10 * TICKS;
        if let Some(gate) = self.gate {
            if !(key && time >= gate) && time < gate.saturating_add(GIVE_UP) {
                return false;
            }
            self.gate = None;
        }
        true
    }

    fn deliver(&mut self, next: Ready, data: &[u8], keys: &Keys, out: &mut VecDeque<Packet>) {
        let key = next.sample.key;
        if !self.open(next.pts, key) {
            return;
        }
        let mut data = data.to_vec();
        let mut lock = Lock::Same;
        let mut seal = None;
        if let Some(guard) = &self.guard {
            let id = next.secret.as_ref().and_then(Secret::key);
            if matches!(self.medium, Medium::Video | Medium::Audio) && (id.is_some() || guard.is_sealed(keys)) {
                seal = next.secret.as_ref().and_then(|s| s.seal(keys, data.len(), guard.key())).map(Arc::new);
            }
            if seal.is_some() || next.secret.is_some_and(|s| s.open(keys, &mut data)) {
                self.closed = 0;
                if id.is_some() && self.opened.replace(id.unwrap_or_default()).is_some_and(|old| Some(old) != id) {
                    lock = Lock::New;
                }
            } else {
                // Tiden går vidare, så att de andra spåren kan spelas som vanligt.
                (self.lost, lock) = (true, Lock::Shut);
                self.closed = self.closed.saturating_add(1);
                if !matches!(self.medium, Medium::Video | Medium::Audio) {
                    return;
                }
                data.clear();
            }
        }
        if self.signed && seal.is_none() {
            data.iter_mut().for_each(|b| *b ^= 0x80);
        }
        let packet = Packet {
            track: self.id,
            pts: Some(next.pts as u64),
            ahead: None,
            placed: false,
            duration: Some(next.duration),
            keyframe: key,
            trim_start: next.trim_start,
            trim_end: next.trim_end,
            discontinuity: lock != Lock::Shut && std::mem::take(&mut self.lost) || next.fresh,
            torn: false,
            lock,
            data: Vec::new(),
            settings: if self.ttml { self.place_of(&next.sample).to_string().into_bytes() } else { Vec::new() },
            seal,
        };
        if !self.webvtt {
            return out.push_back(Packet { data, ..packet });
        }
        // ISO 14496-30: varje text i en egen låda, eller en tom när inget syns.
        for (_, cue) in Boxes(&data).filter(|b| &b.0 == b"vttc") {
            let get = |kind| find(cue, kind).unwrap_or(&[]).to_vec();
            out.push_back(Packet { data: get(b"payl"), settings: get(b"sttg"), ..packet.clone() });
        }
    }
}

impl Mp4Demuxer {
    pub fn new() -> Self {
        Self::default()
    }

    /// För det som inte går att hoppa i: rör, sändningar och HLS.
    pub fn forward_only() -> Self {
        Self { forward: true, ..Self::default() }
    }

    /// Ligger filmen i bitar, med ett huvud före varje?
    pub fn fragments(&self) -> bool {
        self.fragmented
    }

    fn data(&self) -> &[u8] {
        &self.buffer[self.start..]
    }

    fn consume(&mut self, count: usize) {
        self.start += count;
        self.position += count as u64;
    }

    /// Fortsätter någon annanstans i filen.
    fn go(&mut self, offset: u64) {
        self.buffer.clear();
        self.start = 0;
        self.position = offset;
        (self.skip, self.data_end, self.searching) = (0, None, false);
        self.seeking.jump = Some(offset);
    }

    /// Till ett ställe längre fram. Falskt när det behövs mer data.
    fn pass_to(&mut self, offset: u64) -> bool {
        let gap = offset.saturating_sub(self.position);
        if !self.forward && gap > NEAR.max(self.data().len() as u64) {
            self.go(offset);
        } else {
            self.skip = gap;
        }
        true
    }

    fn process(&mut self) {
        while self.seeking.jump.is_none() && self.step() {}
        if self.start * 2 >= self.buffer.len() {
            self.buffer.drain(..self.start);
            self.start = 0;
        }
    }

    /// Falskt när det behövs mer data.
    fn step(&mut self) -> bool {
        if self.skip > 0 {
            let count = self.skip.min(self.data().len() as u64);
            self.consume(count as usize);
            self.skip -= count;
            return self.skip == 0;
        }
        match self.mode {
            Mode::Done => {
                self.consume(self.data().len());
                false
            }
            Mode::Free => self.free(),
            Mode::Walk if self.searching => self.search(),
            Mode::Walk => match self.data_end {
                Some(end) => self.inside(end),
                None => self.next_box(),
            },
        }
    }

    fn next_box(&mut self) -> bool {
        let head = match boxes::head(self.data()) {
            Ok(None) => return false,
            Ok(Some(head)) if head.is_plausible() => head,
            // Dit vi hoppade på måfå får det ligga vad som helst.
            Ok(_) | Err(Bad) if self.wrong_landing(b"") => return true,
            Ok(_) | Err(Bad) => return self.lose(),
        };
        let Head { kind, header, size } = head;
        if self.wrong_landing(&kind) || self.turn_to_end(&head) {
            return true;
        }
        let end = size.map_or(u64::MAX, |s| self.position.saturating_add(s));
        let wanted = match &kind {
            b"moov" if !self.looks_at_end() => MAX_MOVIE as u64,
            b"moof" | b"sidx" | b"mfra" | b"mfro" => MAX_FRAGMENT,
            b"mdat" if !self.tracks.is_empty() && !self.seeking.active() => {
                self.consume(header);
                self.data_end = Some(end);
                return true;
            }
            _ => return self.pass_to(end),
        };
        let Some(size) = size.filter(|&s| s <= wanted) else { return self.lose() };
        let size = size as usize;
        if self.data().len() < size {
            return false;
        }
        if matches!(&kind, b"moov" | b"moof") && self.must_wait(&kind, header, size) {
            self.held = true;
            return false;
        }
        // Lånas ut medan innehållet läses, utan att kopieras.
        let buffer = std::mem::take(&mut self.buffer);
        let data = &buffer[self.start + header..self.start + size];
        let at = self.position;
        self.consume(size);
        match &kind {
            b"moov" => self.movie(data),
            b"moof" => self.fragment(data, at),
            b"sidx" => self.segments(data),
            b"mfra" => self.random_access(data),
            _ => self.tail(data),
        }
        // Ett hopp har redan tömt bufferten.
        if self.seeking.jump.is_none() {
            self.buffer = buffer;
        }
        true
    }

    /// Finns nycklarna till det som följer hos en licensserver?
    fn must_wait(&self, kind: &boxes::Kind, header: usize, size: usize) -> bool {
        let data = &self.data()[header..size];
        let ids = if kind == b"moov" {
            crypt::needs(data)
        } else if self.streams.iter().any(|s| s.guard.is_some()) {
            crypt::needs_here(data, self.streams.iter().filter_map(|s| s.guard.as_ref()))
        } else {
            return false;
        };
        let ids: Vec<_> = ids.into_iter().filter(|id| self.keys.get(id).is_none() && self.keys.session(id).is_none()).collect();
        if ids.is_empty() {
            return false;
        }
        self.keys.vault().note(crypt::protections(data));
        self.keys.vault().want(&ids)
    }

    /// Går vidare när svaret har kommit, vad det än blev.
    fn resume_held(&mut self) {
        if self.held && !self.keys.vault().is_waiting() {
            self.held = false;
            if self.seeking.jump.is_none() {
                self.process();
            }
        }
    }

    fn lose(&mut self) -> bool {
        self.consume(1);
        (self.searching, self.data_end) = (true, None);
        if self.looks_at_end() {
            return true; // Det som spelas är helt.
        }
        self.losses += 1;
        self.streams.iter_mut().for_each(|s| s.lost = true);
        true
    }

    /// Letar efter nästa huvud, efter ett fel eller ett hopp.
    fn search(&mut self) -> bool {
        const LOOK: usize = 16;
        let only_fragments = self.seeking.active();
        let found = self.data().windows(LOOK).position(|w| match &w[4..8] {
            b"moof" => &w[12..] == b"mfhd" && w[..2] == [0, 0],
            b"moov" => &w[12..] == b"mvhd" && !only_fragments,
            b"mfra" => &w[12..] == b"tfra" && self.looks_at_end(),
            _ => false,
        });
        match found {
            Some(at) => {
                self.consume(at);
                self.searching = false;
                true
            }
            None => {
                self.consume(self.data().len().saturating_sub(LOOK - 1));
                self.far_from_probe()
            }
        }
    }

    fn movie(&mut self, data: &[u8]) {
        let mut hasher = DefaultHasher::new();
        data.hash(&mut hasher);
        let sum = Some(hasher.finish());
        if self.movie == sum {
            return;
        }
        // Mitt i en sändning kan nyckeln saknas en stund, och sedan passa igen.
        let going = self.movie.is_some() && !self.shut;
        let Some(movie) = header::movie(data, &self.keys, going) else {
            self.losses += 1;
            self.error.get_or_insert("MP4: filens huvud är trasigt".into());
            return;
        };
        self.keys.vault().note(crypt::protections(data));
        let again = self.movie.is_some();
        self.movie = sum;
        let why = |what, locked| Some(self.keys.vault().why(what, locked, !self.keys.is_empty()));
        self.error = match movie.encrypted[..] {
            [] => None,
            [Medium::Video, ..] => why("bilden", "krypterad"),
            [Medium::Audio, ..] => why("ljudet", "krypterat"),
            _ => why("ett spår", "krypterat"),
        };
        self.shut = self.error.is_some();
        let opened: Vec<_> = self.streams.iter().map(|s| (s.id, s.opened)).collect();
        (self.tracks, self.streams) = (movie.tracks, movie.streams);
        self.streams.iter_mut().for_each(|s| s.opened = opened.iter().find(|o| o.0 == s.id).and_then(|o| o.1));
        (self.duration, self.fragmented, self.stated) = (movie.duration, movie.fragmented, movie.duration);
        self.length.open = movie.fragmented && movie.duration.is_none();
        self.chapters = movie.chapters;
        self.tags = Some(Arc::new(movie.tags)).filter(|t| !t.is_empty());
        self.streams.iter_mut().for_each(|s| (s.lost, s.base) = (again, self.origin));
        self.forget_index();
        self.mode = Mode::Walk;
        (self.movie_end, self.resume) = (self.position, None);
        self.streams.iter_mut().for_each(Stream::prepare);
        for at in 0..self.streams.len() {
            // Filen kan börja med en annan än den första beskrivningen.
            if let Some(setup) = self.streams[at].next.as_ref().map(|n| n.sample.setup) && setup != self.streams[at].setup {
                self.turn(at, setup);
            }
        }
        let first = self.streams.iter().filter_map(|s| s.next.as_ref()).map(|n| n.sample.offset).min();
        let Some(first) = first else {
            if !self.fragmented && !self.forward {
                self.mode = Mode::Done;
            }
            return;
        };
        if self.forward && !self.fragmented && first < self.position {
            self.error.get_or_insert("MP4: filens huvud ligger sist, så den går bara att spela där det går att hoppa".into());
        }
        if !self.fragmented || first < self.position && !self.forward {
            self.mode = Mode::Free;
            self.resume = self.fragmented.then_some(self.position);
            if first < self.position && !self.forward {
                self.go(first);
            }
        }
        self.movie_found();
    }

    /// Lämnar ut provet från ett spår, när hela är här.
    fn fetch(&mut self, at: usize) -> bool {
        let Some(next) = &self.streams[at].next else { return true };
        let (offset, size) = (next.sample.offset, next.sample.size as usize);
        if offset > self.position {
            return self.pass_to(offset);
        }
        if self.data().len() < size {
            return false;
        }
        let setup = next.sample.setup;
        if setup != self.streams[at].setup && !self.turn(at, setup) {
            // Det som redan är läst hämtas medan den gamla beskrivningen gäller.
            if !self.forward {
                self.go(offset);
            }
            return false;
        }
        let stream = &mut self.streams[at];
        if stream.titles.is_some() {
            let start = stream.next.take().map(|n| n.pts as u64);
            if let Some(chapter) = self.chapters.iter_mut().find(|c| Some(c.start) == start) {
                chapter.title = chapters::sample(&self.buffer[self.start..self.start + size]);
            }
        } else if let Some(next) = stream.next.take() {
            stream.deliver(next, &self.buffer[self.start..self.start + size], &self.keys, &mut self.out);
        }
        self.consume(size);
        self.delivered += size as u64;
        self.furthest = self.furthest.max(self.position);
        true
    }

    /// Provet har en annan beskrivning än det förra i spåret. Falskt när det måste vänta.
    fn turn(&mut self, at: usize, setup: u32) -> bool {
        let stream = &mut self.streams[at];
        let new = stream.setups.get(setup as usize).cloned().flatten();
        if let Some(new) = new && let Some(track) = self.tracks.iter_mut().find(|t| t.id == stream.id) {
            if !self.out.is_empty() && !self.last {
                return false;
            }
            stream.whole = new.codec == Codec::Aac;
            *track = new;
        }
        stream.setup = setup;
        true
    }

    /// Proven i `mdat`, i den ordning de ligger.
    fn inside(&mut self, end: u64) -> bool {
        let mut first: Option<(u64, usize)> = None;
        for (at, stream) in self.streams.iter_mut().enumerate() {
            loop {
                stream.prepare();
                let Some(next) = &stream.next else { break };
                let (from, to) = (next.sample.offset, next.sample.offset.saturating_add(next.sample.size.into()));
                if from >= self.position && (from >= end || to <= end) {
                    if from < end && first.is_none_or(|f| from < f.0) {
                        first = Some((from, at));
                    }
                    break;
                }
                // Ligger bakom oss, eller sticker ut ur lådan.
                stream.drop_next(self.position, u64::MAX);
                self.losses += 1;
            }
        }
        match first {
            Some((_, at)) => self.fetch(at),
            None => {
                self.data_end = None;
                self.pass_to(end)
            }
        }
    }

    /// Proven i `moov`, var de än ligger. Helst i filens ordning, men så att
    /// bild och ljud följs åt.
    fn free(&mut self) -> bool {
        let (mut ahead, mut behind, mut late) = (None::<(u64, usize)>, None::<(u64, usize)>, None::<(i64, u64, usize)>);
        for (at, stream) in self.streams.iter_mut().enumerate() {
            if let Some(limit) = self.limit {
                stream.prepare();
                let next = stream.next.as_ref().filter(|n| stream.known && n.sample.offset.saturating_add(n.sample.size.into()) > limit);
                if let Some(next) = next.filter(|_| matches!(stream.medium, Medium::Video | Medium::Audio)) {
                    self.cut_at = Some(self.cut_at.map_or(next.pts, |c| c.min(next.pts)));
                }
                self.losses += u64::from(stream.cut(limit));
            }
            stream.prepare();
            let Some(next) = &stream.next else { continue };
            let offset = next.sample.offset;
            let side = if offset >= self.position { &mut ahead } else { &mut behind };
            if side.is_none_or(|s| offset < s.0) {
                *side = Some((offset, at));
            }
            let order = if stream.titles == Some(true) { i64::MIN / 2 } else { next.order };
            if (stream.known || stream.titles == Some(true)) && late.is_none_or(|l| (order, offset) < (l.0, l.1)) {
                late = Some((order, offset, at));
            }
        }
        let order = |at: usize| self.streams[at].next.as_ref().map_or(0, |n| n.order);
        let may_hop = !self.forward && self.hops * HOP <= self.delivered + FREE_HOPS * HOP;
        let hop = late.filter(|l| may_hop && ahead.is_none_or(|a| order(a.1) > l.0.saturating_add(SPREAD)));
        if let Some((_, offset, at)) = hop {
            self.hops += u64::from(offset != self.position);
            return self.reach(offset, at);
        }
        if let Some((_, at)) = ahead {
            return self.fetch(at);
        }
        match behind {
            Some((offset, at)) if may_hop => {
                self.hops += 1;
                self.reach(offset, at)
            }
            Some((_, at)) => {
                // Går inte att nå: hoppa över allt som ligger bakom oss.
                self.streams[at].drop_next(self.position, u64::MAX);
                self.losses += 1;
                true
            }
            None => self.all_read(),
        }
    }

    fn reach(&mut self, offset: u64, at: usize) -> bool {
        if offset >= self.position {
            return self.fetch(at);
        }
        self.go(offset);
        true
    }

    fn all_read(&mut self) -> bool {
        self.mode = Mode::Done;
        if let Some(resume) = self.resume.take() {
            self.mode = Mode::Walk;
            if resume >= self.position {
                return self.pass_to(resume);
            }
            self.go(resume);
        } else if !self.forward && self.furthest > self.position + NEAR {
            self.go(self.furthest); // Resten är redan läst.
        }
        true
    }

    /// En bit av filmen: spara var proven ligger.
    fn fragment(&mut self, data: &[u8], at: u64) {
        if self.streams.iter().any(|s| s.guard.is_some() || !s.readable) {
            self.keys.vault().note(crypt::protections(data)); // En ny nyckel kan stå just före biten som behöver den.
        }
        let parts = fragment::read(data, at, self.origin, |id| {
            let stream = self.streams.iter().find(|s| s.id == id)?;
            Some((stream.defaults, stream.clock, stream.group, stream.guard.as_ref()))
        });
        if self.fragment_seen(at, &parts) {
            return;
        }
        self.count_ends(&parts);
        // I HLS räknas platser från en fil vi inte ser början av. Då börjar
        // proven direkt efter huvudet.
        let first = parts.iter().flat_map(|p| &p.runs).map(|r| r.offset).min();
        let moved = match first {
            Some(first) if self.forward && first < self.position => self.position + 8 - first,
            _ => 0,
        };
        for part in parts {
            let Some(stream) = self.streams.iter_mut().find(|s| s.id == part.track) else { continue };
            stream.clock = part.end;
            stream.runs.extend(part.runs.into_iter().map(|mut run| {
                run.offset += moved;
                run
            }));
        }
    }

    /// Slut på data.
    fn ended(&mut self) {
        match self.mode {
            Mode::Free => {
                let end = self.position + self.data().len() as u64;
                self.limit = Some(self.limit.map_or(end, |l| l.min(end)));
                (self.skip, self.start) = (0, self.buffer.len());
                self.position = end;
                self.process();
            }
            Mode::Walk if self.tracks.is_empty() => {
                self.error.get_or_insert("MP4: filens huvud saknas, filen är troligen inte hel".into());
            }
            Mode::Walk => {
                let missing = |s: &Stream| s.next.is_some() || s.runs.iter().any(|r| r.next().is_some());
                self.losses += self.streams.iter().filter(|s| missing(s)).count() as u64;
                self.end_came();
                self.forget_data();
            }
            Mode::Done => {}
        }
    }

    /// Det som var på väg kommer aldrig.
    fn forget_data(&mut self) {
        self.buffer.clear();
        self.start = 0;
        (self.skip, self.data_end, self.searching) = (0, None, false);
        if self.forward {
            self.origin = self.position;
        }
        for stream in &mut self.streams {
            if stream.next.take().is_some() || !stream.runs.is_empty() {
                stream.lost = true;
            }
            stream.runs.clear();
        }
    }
}

impl Demuxer for Mp4Demuxer {
    fn push(&mut self, data: &[u8]) {
        if self.seeking.jump.is_some() {
            return; // Det här är från fel ställe.
        }
        self.buffer.extend_from_slice(data);
        self.process();
    }

    fn finish(&mut self) {
        self.last = self.forward;
        self.resume_held();
        if self.seeking.jump.is_none() {
            self.process();
        }
        if self.seeking.jump.is_none() && !self.end_reached() {
            self.ended();
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.resume_held();
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    fn discontinuity(&mut self) {
        self.resume_held();
        self.forget_data();
        self.mode = Mode::Walk;
        self.streams.iter_mut().for_each(|s| s.lost = true);
    }

    fn boundary(&mut self) {
        self.resume_held();
        if self.mode == Mode::Walk {
            if !self.data().is_empty() || self.streams.iter().any(|s| s.next.is_some()) {
                self.losses += 1;
            }
            self.forget_data();
        }
    }

    fn chapters(&self) -> &[Chapter] {
        &self.chapters
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.tags.as_ref()
    }

    fn duration(&self) -> Option<u64> {
        self.duration
    }

    /// I bitar står det inte var allt ska ligga, men ofta hur lång hela är.
    fn breaks_off(&self, last: u64) -> Option<(u64, Option<u64>)> {
        if self.fragmented {
            return self.stated.map(|whole| (last, Some(whole)));
        }
        self.cut_at.map(|at| (at.max(0) as u64, self.duration))
    }

    fn keys(&mut self, given: &Keys, listed: Option<keys::Secret>) {
        self.keys = listed.map_or_else(|| given.clone(), |s| given.listed(s.key));
    }

    fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    fn shut_out(&self) -> Option<&str> {
        self.streams.iter().find(|s| s.closed >= CLOSED).map(|s| match s.medium {
            Medium::Video => "bilden är krypterad och den nya nyckeln saknas",
            _ => "ljudet är krypterat och den nya nyckeln saknas",
        })
    }

    fn lacks_key(&self) -> bool {
        if self.error.is_some() { self.shut } else { self.streams.iter().any(|s| s.closed >= CLOSED) }
    }

    fn key(&self, video: bool) -> Option<[u8; 16]> {
        self.streams.iter().filter(|s| s.medium == if video { Medium::Video } else { Medium::Audio }).find_map(|s| s.guard.as_ref()).map(Guard::key)
    }

    fn can_seek(&self) -> bool {
        !self.forward
    }

    fn seek(&mut self, time: u64, length: Option<u64>) {
        self.resume_held();
        self.start_seek(time, length, false);
    }

    fn seek_whole(&mut self, time: u64, length: Option<u64>) {
        self.resume_held();
        self.start_seek(time, length, true);
    }

    fn jump(&mut self) -> Option<u64> {
        self.seeking.jump.take()
    }

    fn may_grow(&self) -> bool {
        self.length.open && self.fragmented && self.mode == Mode::Walk
    }

    fn rests(&mut self) -> bool {
        let rests = self.may_grow() && !self.tracks.is_empty() && self.seeking.jump.is_none() && !self.seeking.active();
        if rests {
            self.end_waits();
        }
        rests
    }

    fn grown(&mut self, length: u64, _tail: &[u8]) -> bool {
        self.lengthen(length);
        true
    }
}
