//! Väljer läsare efter vad som kommer, och slår ihop flera strömmar till en
//! när ljud eller text kommer för sig, som i HLS.
use super::keys::{Keys, Secret};
use super::music::{flac, flac::FlacDemuxer, ogg, ogg::OggDemuxer, pcm, pcm::PcmDemuxer};
use super::{Chapter, Codec, Demuxer, Packet, Tags, Track};
use super::{asf, asf::AsfDemuxer, avi, avi::AviDemuxer, bare, bare::BareDemuxer, flv, flv::FlvDemuxer, mkv::MkvDemuxer, mp4, mp4::Mp4Demuxer, ps, ps::PsDemuxer, ts::TsDemuxer, ts_file::TsFile, ttml, ttml::TtmlDemuxer, vtt, vtt::VttDemuxer};
use std::collections::BTreeMap;
use std::sync::Arc;

/// Så många bytes räcker för att se vad det är.
const ENOUGH: usize = 16;
/// Spåren från en egen ström får nummer som inte krockar med bildens: den
/// översta biten, strömmens nummer och sedan spårets plats i den.
const OTHER: u32 = 1 << 31;
const SHIFT: u32 = 16;
/// Ljud från en egen adress. Det är en hel fil eller ström, och har inget med
/// spellistans ljud att göra.
pub const PAIR: usize = 0x7000;

/// Saknas mindre än så i slutet är filen hel nog, i 90 kHz. Många filer är lite kortare än de säger.
const SHORT: u64 = 2 * 90_000;

/// Numret på det första spåret i en egen ström.
pub fn id_of(lane: usize) -> u32 {
    OTHER | (lane as u32 & 0x7fff) << SHIFT
}

/// Vilken egen ström ett spår kommer från.
pub fn lane_of(id: u32) -> Option<usize> {
    (id & OTHER != 0).then_some((id >> SHIFT & 0x7fff) as usize)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Format {
    Ts,
    Mkv,
    Mp4,
    Avi,
    Asf,
    Ps,
    Flv,
    Bare,
    Vtt,
    Ttml,
    Flac,
    Ogg,
    Wav,
    Aiff,
}

/// Går det att se på början att någon läsare kan det?
pub fn knows(data: &[u8]) -> bool {
    data.len() >= ENOUGH && format(data).is_some_and(|f| !matches!(f, Format::Ts | Format::Bare | Format::Vtt | Format::Ttml))
}

/// Har det TS-paketens takt, fast det börjar mitt i ett? Ljudet i dem ser annars ut som
/// en ren ljudfil.
fn is_inside_ts(data: &[u8]) -> bool {
    const PACKET: usize = 188;
    let beats = |at: usize| (at..data.len()).step_by(PACKET).take(5).all(|n| data[n] == 0x47);
    data.len() >= 3 * PACKET && (0..PACKET).any(beats)
}

fn format(data: &[u8]) -> Option<Format> {
    if data.starts_with(&[0x1a, 0x45, 0xdf, 0xa3]) {
        Some(Format::Mkv)
    } else if mp4::looks_like(data) {
        Some(Format::Mp4)
    } else if avi::looks_like(data) {
        Some(Format::Avi)
    } else if asf::looks_like(data) {
        Some(Format::Asf)
    } else if ps::looks_like(data) {
        Some(Format::Ps)
    } else if flv::looks_like(data) {
        Some(Format::Flv)
    } else if data.first() == Some(&0x47) {
        Some(Format::Ts)
    } else if vtt::looks_like(data) {
        Some(Format::Vtt)
    } else if ttml::looks_like(data) {
        Some(Format::Ttml)
    } else if flac::looks_like(data) {
        Some(Format::Flac)
    } else if ogg::looks_like(data) {
        Some(Format::Ogg)
    } else if pcm::is_aiff(data) {
        Some(Format::Aiff)
    } else if pcm::looks_like(data) {
        Some(Format::Wav)
    } else if bare::looks_like(data) && !is_inside_ts(data) {
        Some(Format::Bare)
    } else {
        None
    }
}

#[derive(Default)]
struct Lane {
    demuxer: Option<(Format, Box<dyn Demuxer>)>,
    /// Början, tills det syns vad det är.
    head: Vec<u8>,
    /// Här kan något av ett annat slag börja.
    look: bool,
    /// Det hör ihop med det förra, som inte är hämtat än när det syns.
    joined: bool,
    /// Tar över när allt från det förra är hämtat.
    next: Option<(Format, Box<dyn Demuxer>)>,
    /// Läggs till alla tider.
    shift: i64,
    given: Keys,
    listed: Option<Secret>,
    /// Filens längd i bytes, när det går att läsa var som helst i den.
    length: Option<u64>,
    /// Slutet får läsas i förväg, för att veta hur lång filen är.
    ends: bool,
    /// Så långt har det kommit, i 90 kHz.
    last: Option<i64>,
}

impl Lane {
    fn demuxer(&mut self) -> Option<&mut Box<dyn Demuxer>> {
        self.demuxer.as_mut().map(|d| &mut d.1)
    }

    fn push(&mut self, data: &[u8]) {
        self.change();
        if self.demuxer.is_some() && !self.look {
            return self.demuxer().unwrap().push(data);
        }
        self.head.extend_from_slice(data);
        // Efter ett omslag kan det komma annat än MP3.
        let tag = bare::tag(&self.head).filter(|size| self.length.is_some() && *size <= bare::MOST_TAG);
        if self.head.len() >= ENOUGH + tag.unwrap_or(0) && !ttml::is_unsure(&self.head) {
            self.begin();
        }
    }

    /// Det förra är hämtat, och det nya börjar.
    fn change(&mut self) {
        if let Some(next) = self.next.take() {
            self.demuxer = Some(next);
            self.unlock();
            let head = std::mem::take(&mut self.head);
            self.demuxer().unwrap().push(&head);
        }
    }

    /// Nu vet vi vad det är, eller får gissa på TS.
    fn begin(&mut self) {
        self.look = false;
        let joined = std::mem::take(&mut self.joined);
        // Mitt i en lista är det bara de här två som byts mot varandra. Allt annat kan
        // vara något låst som råkar se ut så.
        let found = format(&self.head).filter(|f| !joined || matches!(f, Format::Ts | Format::Mp4));
        if self.demuxer.is_none() || found.is_some_and(|f| self.demuxer.as_ref().is_some_and(|d| d.0 != f)) {
            let format = found.unwrap_or(Format::Ts);
            let demuxer: Box<dyn Demuxer> = match format {
                Format::Ts => match self.length {
                    Some(length) => Box::new(TsFile::new(length)),
                    None => Box::new(TsDemuxer::new()),
                },
                Format::Mkv => Box::new(MkvDemuxer::new()),
                Format::Mp4 => match self.length {
                    Some(length) if self.ends => Box::new(Mp4Demuxer::with_length(length)),
                    Some(_) => Box::new(Mp4Demuxer::new()),
                    None => Box::new(Mp4Demuxer::forward_only()),
                },
                Format::Avi if self.length.is_some() => Box::new(AviDemuxer::new()),
                Format::Avi => Box::new(AviDemuxer::forward_only()),
                Format::Asf => match self.length {
                    Some(length) => Box::new(TsFile::with(AsfDemuxer::new(), length)),
                    None => Box::new(AsfDemuxer::new()),
                },
                Format::Ps => match self.length {
                    Some(length) => Box::new(TsFile::with(PsDemuxer::new(), length)),
                    None => Box::new(PsDemuxer::new()),
                },
                Format::Flv => match self.length {
                    Some(length) => Box::new(TsFile::with(FlvDemuxer::new(), length)),
                    None => Box::new(FlvDemuxer::new()),
                },
                Format::Bare => Box::new(BareDemuxer::new(self.length)),
                Format::Vtt => Box::new(VttDemuxer::new()),
                Format::Ttml => Box::new(TtmlDemuxer::new()),
                Format::Flac => Box::new(FlacDemuxer::new(self.length)),
                Format::Ogg => Box::new(OggDemuxer::new(self.length)),
                Format::Wav | Format::Aiff => Box::new(PcmDemuxer::new(self.length)),
            };
            if joined && let Some((_, old)) = &mut self.demuxer {
                // Det sista i den förra hämtas medan dess spår ännu gäller.
                old.finish();
                self.next = Some((format, demuxer));
                return;
            }
            self.demuxer = Some((format, demuxer));
            self.unlock();
        }
        let head = std::mem::take(&mut self.head);
        self.demuxer().unwrap().push(&head);
    }

    fn unlock(&mut self) {
        if let Some((_, demuxer)) = &mut self.demuxer {
            demuxer.keys(&self.given, self.listed);
        }
    }

    fn flush(&mut self) {
        self.change();
        if !self.head.is_empty() {
            self.begin();
            self.change();
        }
    }

    fn restart(&mut self) {
        self.change();
        self.head.clear();
        (self.look, self.joined) = (self.length.is_none(), false);
        self.last = None;
        if let Some(demuxer) = self.demuxer() {
            demuxer.discontinuity();
        }
    }

    fn tracks(&self) -> &[Track] {
        self.demuxer.as_ref().map_or(&[], |d| d.1.tracks())
    }

    /// Räknaren i TS slår runt, och då gäller det varv som ligger närmast noll.
    fn time(&self, pts: u64) -> u64 {
        const HALF: i64 = 1 << 32;
        let time = (pts as i64).saturating_add(self.shift);
        let ts = self.shift != 0 && self.demuxer.as_ref().is_some_and(|d| d.0 == Format::Ts);
        if ts { (time.saturating_add(HALF).rem_euclid(2 * HALF) - HALF) as u64 } else { time as u64 }
    }

    /// Spårets plats när det första vi känner igen räknas som noll.
    fn rank(&self, id: u32) -> u32 {
        let known = |t: &Track| !matches!(t.codec, Codec::Unknown(_));
        let first = self.tracks().iter().position(known).unwrap_or(0);
        let at = self.tracks().iter().position(|t| t.id == id).unwrap_or(0);
        if at == first { 0 } else { (at + usize::from(at < first)) as u32 & 0xffff }
    }
}

pub struct Auto {
    /// Bilden har nummer noll. De andra finns så länge de hämtas.
    lanes: BTreeMap<usize, Lane>,
    at: usize,
    /// Det som går att välja, med strömmens nummer. Noll hör till bildens.
    listed: Vec<(usize, Track)>,
    /// Allt som går att välja, när det finns mer än bildens ström.
    tracks: Vec<Track>,
    keys: Keys,
    /// Ljudet från en egen adress ska börja här, eller där bilden visar sig börja.
    behind: Option<Behind>,
}

/// Ljudet efter ett hopp, när allt från nyckelbilden ska med.
struct Behind {
    time: i64,
    /// Bilden har kommit, så tiden är den rätta.
    settled: bool,
}

impl Auto {
    /// `length` är filens längd i bytes, när det går att läsa var som helst i den.
    pub fn new(length: Option<u64>, keys: Keys) -> Self {
        let lane = Lane { given: keys.clone(), length, ends: true, ..Lane::default() };
        Self { lanes: BTreeMap::from([(0, lane)]), at: 0, listed: Vec::new(), tracks: Vec::new(), keys, behind: None }
    }

    /// Läser inte slutet i förväg, för den som inte behöver veta längden.
    pub fn straight(mut self) -> Self {
        self.lanes.values_mut().for_each(|l| l.ends = false);
        self
    }

    fn main(&self) -> &Lane {
        &self.lanes[&0]
    }

    /// Vad som finns att välja utan att det hämtas än. `Track::id` bestäms här.
    pub fn list(&mut self, listed: Vec<(usize, Track)>) {
        self.listed = listed;
        self.merge();
    }

    /// Det som kommer nu hör till bilden (0), eller till ljud eller text för sig.
    pub fn lane(&mut self, lane: usize) {
        self.at = lane;
        if !self.lanes.contains_key(&lane) {
            // Byter någon ljud är det förra borta, och börjar om när det väljs igen.
            let text = |n: usize| self.listed.iter().any(|l| l.0 == n && matches!(l.1.codec, Codec::WebVtt | Codec::Ttml));
            let new = text(lane);
            let gone: Vec<usize> = self.lanes.keys().copied().filter(|&n| n > 0 && n != PAIR && lane != PAIR && text(n) == new).collect();
            gone.iter().for_each(|n| drop(self.lanes.remove(n)));
            self.lanes.insert(lane, Lane { given: self.keys.clone(), ..Lane::default() });
        }
    }

    /// Nyckeln till det som kommer nu, när den står i spellistan.
    pub fn unlock(&mut self, secret: Option<Secret>) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.listed = secret;
            lane.unlock();
        }
    }

    /// Tiderna i strömmen som läses nu ska ändras så här mycket, i 90 kHz.
    pub fn shift(&mut self, by: i64) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.shift = by;
        }
    }

    /// Vad det är inpackat i, när det syns.
    pub fn container(&self) -> Option<&'static str> {
        let (format, demuxer) = self.main().demuxer.as_ref()?;
        Some(match format {
            Format::Ts => "MPEG-TS",
            Format::Mkv => "Matroska",
            Format::Mp4 => "MP4",
            Format::Avi => "AVI",
            Format::Asf => "ASF",
            Format::Ps => "MPEG-PS",
            Format::Flv => "FLV",
            Format::Vtt => "WebVTT",
            Format::Ttml => "TTML",
            Format::Flac => "FLAC",
            Format::Ogg => "Ogg",
            Format::Wav => "WAV",
            Format::Aiff => "AIFF",
            // Ljudet utan något runt om.
            Format::Bare => match demuxer.tracks().first()?.codec {
                Codec::MpegAudio => "MPEG",
                Codec::Aac | Codec::AacLatm => "ADTS",
                Codec::Ac3 => "AC-3",
                Codec::Eac3 => "E-AC-3",
                Codec::Flac => "FLAC",
                _ => return None,
            },
        })
    }

    /// Har ljudet kommit, men inte bilden det hör till?
    pub fn awaits_picture(&self) -> bool {
        let apart = self.at > 0 || self.lanes.iter().any(|(n, l)| *n > 0 && l.demuxer.is_some());
        apart && self.main().tracks().is_empty()
    }

    /// Längden på filen med ljudet, när det är den som läses nu.
    pub fn sized(&mut self, length: Option<u64>) {
        if self.at == PAIR && let Some(lane) = self.lanes.get_mut(&PAIR) {
            lane.length = length;
        }
    }

    /// Nästa läsning ska börja på en annan plats, i bildens fil eller i ljudets.
    pub fn next_jump(&mut self) -> Option<(usize, u64)> {
        [0, PAIR].into_iter().find_map(|n| Some((n, self.lanes.get_mut(&n)?.demuxer()?.jump()?)))
    }

    /// Räknas tiderna från filens början, också i det som inte har någon egen sådan?
    pub fn is_measured(&self) -> bool {
        self.main().length.is_some()
    }

    /// Är det ett format där filen kan spelas medan den skrivs?
    pub fn may_grow(&self) -> bool {
        self.main().length.is_some() && self.main().demuxer.as_ref().is_some_and(|d| d.0 == Format::Ts || d.1.may_grow())
    }

    /// Som `rests`, för den som inte har bett om längden.
    pub fn goes_on(&mut self) -> bool {
        let Some(lane) = self.lanes.get_mut(&0) else { return false };
        let plain = lane.length.is_none();
        self.at == 0 && lane.demuxer.as_mut().is_some_and(|d| d.0 == Format::Ts && plain || d.1.rests())
    }

    /// Bildens fil går att spola i. Ljudets får följa med så gott det går.
    pub fn can_seek_whole(&self) -> bool {
        self.main().demuxer.as_ref().is_some_and(|d| d.1.can_seek())
    }

    /// Ett paket ur ljudets fil efter `seek_whole`. Det som ligger före bilden kastas.
    fn catch_up(&mut self) -> Option<Packet> {
        let behind = self.behind.as_ref()?;
        let lane = self.lanes.get_mut(&PAIR)?;
        if behind.settled && lane.demuxer.as_ref().is_some_and(|d| d.1.can_seek()) {
            let (time, length) = (behind.time.max(0) as u64, lane.length);
            lane.last = None;
            lane.demuxer()?.seek(time, length);
            self.behind = None;
            return None;
        }
        loop {
            let packet = lane.demuxer()?.next_packet()?;
            let time = packet.pts.map(|pts| lane.time(pts) as i64);
            lane.last = time.max(lane.last);
            if behind.settled && time.is_some_and(|t| t >= behind.time) {
                self.behind = None;
                return Some(packet);
            }
        }
    }

    /// Den av bilden och ljudet från en egen adress som ligger efter. Bilden först,
    /// för det är den som säger vad klockan är.
    pub fn turn(&self) -> usize {
        let sound = self.lanes.get(&PAIR).and_then(|l| l.last);
        if self.main().last.is_some_and(|picture| sound.is_none_or(|sound| sound <= picture)) { PAIR } else { 0 }
    }

    /// Strömmen som läses nu är slut, men inte de andra.
    pub fn finish_lane(&mut self) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.flush();
            if let Some(demuxer) = lane.demuxer() {
                demuxer.finish();
            }
        }
        self.merge();
    }

    /// Något annat börjar i alla strömmar, kanske i ett annat format.
    pub fn restart(&mut self) {
        self.lanes.values_mut().for_each(Lane::restart);
    }

    /// Något annat börjar i strömmen som läses nu, men inte i de andra.
    pub fn restart_lane(&mut self) {
        self.lanes.get_mut(&self.at).into_iter().for_each(Lane::restart);
    }

    /// Allt är läst. Tog filen slut långt före det som den själv säger? Gäller bara en hel fil,
    /// för i en spellista säger bitarna inget om helheten.
    pub fn is_cut_short(&self) -> bool {
        let lane = self.main();
        let Some((_, demuxer)) = &lane.demuxer else { return false };
        let last = lane.last.map_or(0, |last| last.saturating_sub(lane.shift).max(0) as u64);
        let found = demuxer.breaks_off(last).filter(|_| !demuxer.tracks().is_empty() && demuxer.error().is_none());
        found.is_some_and(|(at, whole)| whole.is_none_or(|whole| whole > at.saturating_add(SHORT)))
    }

    /// Strömmen som läses nu.
    pub fn at_lane(&self) -> usize {
        self.at
    }

    fn merge(&mut self) {
        self.tracks.clear();
        let apart = |(n, l): &(&usize, &Lane)| **n > 0 && l.demuxer.is_some();
        // Vad det finns för ljud vet vi först när något har kommit.
        if self.listed.is_empty() && !self.lanes.iter().any(|l| apart(&l)) || self.lanes.values().all(|l| l.tracks().is_empty()) {
            return;
        }
        let mut sound_apart = false;
        for (&number, lane) in self.lanes.iter().filter(|(n, _)| **n > 0) {
            let known = self.listed.iter_mut().find(|l| l.0 == number);
            for own in lane.tracks() {
                let id = id_of(number) + lane.rank(own.id);
                let mut track = Track { id, default: true, ..own.clone() };
                sound_apart |= own.audio.is_some();
                if id == id_of(number) && let Some((_, known)) = &known {
                    track.language = known.language.clone().or(track.language);
                    track.name = known.name.clone().or(track.name);
                    (track.default, track.forced) = (known.default, known.forced);
                    track.atmos |= known.atmos;
                    (track.described, track.pages) = (known.described || track.described, known.pages.clone());
                }
                self.tracks.push(track);
            }
            // Nästa gång någon frågar vet vi vad det är för sort.
            if let (Some(known), Some(own)) = (known, self.tracks.iter().find(|t| t.id == id_of(number))) {
                (known.1.codec, known.1.private, known.1.audio) = (own.codec, own.private.clone(), own.audio);
            }
        }
        for (number, track) in self.listed.iter().filter(|l| l.0 > 0) {
            if !self.tracks.iter().any(|t| lane_of(t.id) == Some(*number)) {
                self.tracks.push(Track { id: id_of(*number), ..track.clone() });
            }
        }
        // I den ordning listan har dem, så att inget byter plats när det väljs.
        self.tracks.sort_by_key(|t| t.id);
        let inside = self.listed.iter().find(|l| l.0 == 0).map(|l| &l.1);
        let own = self.lanes[&0].tracks().iter().cloned().map(|t| {
            // Kommer ljudet för sig är det det som gäller.
            let default = t.default && !(sound_apart && t.audio.is_some());
            let named = inside.filter(|_| crate::audio::decoder::can_play(t.codec));
            let language = t.language.clone().or(named.and_then(|n| n.language.clone()));
            let name = t.name.clone().or(named.and_then(|n| n.name.clone()));
            Track { default, language, name, ..t }
        });
        self.tracks.splice(0..0, own.collect::<Vec<_>>());
    }
}

impl Demuxer for Auto {
    fn push(&mut self, data: &[u8]) {
        if let Some(lane) = self.lanes.get_mut(&self.at) {
            lane.push(data);
        }
        self.merge();
    }

    fn finish(&mut self) {
        for lane in self.lanes.values_mut() {
            lane.flush();
            if let Some(demuxer) = lane.demuxer() {
                demuxer.finish();
            }
        }
        self.merge();
    }

    fn next_packet(&mut self) -> Option<Packet> {
        let caught = self.catch_up();
        let waits = self.behind.is_some() || caught.is_some();
        if let Some(packet) = caught {
            let lane = &self.lanes[&PAIR];
            return Some(Packet { track: id_of(PAIR) + lane.rank(packet.track), pts: packet.pts.map(|pts| lane.time(pts)), ..packet });
        }
        for (&number, lane) in self.lanes.iter_mut().filter(|l| *l.0 != PAIR || !waits) {
            let Some(packet) = lane.demuxer().and_then(|d| d.next_packet()) else { continue };
            if let (0, Some(behind), Some(pts)) = (number, &mut self.behind, packet.pts) && !behind.settled {
                let video = |t: &Track| t.codec.is_video();
                if lane.tracks().iter().find(|t| t.id == packet.track).is_some_and(video) || !lane.tracks().iter().any(video) {
                    (behind.time, behind.settled) = (behind.time.min(lane.time(pts) as i64), true);
                }
            }
            let track = if number == 0 { packet.track } else { id_of(number) + lane.rank(packet.track) };
            let pts = packet.pts.map(|pts| lane.time(pts));
            lane.last = pts.map(|t| t as i64).max(lane.last);
            return Some(Packet { track, pts, ..packet });
        }
        None
    }

    fn tracks(&self) -> &[Track] {
        if self.tracks.is_empty() { self.main().tracks() } else { &self.tracks }
    }

    fn discontinuity(&mut self) {
        let Some(lane) = self.lanes.get_mut(&self.at) else { return };
        lane.flush();
        if let Some(demuxer) = lane.demuxer() {
            demuxer.discontinuity();
        }
    }

    fn boundary(&mut self) {
        let Some(lane) = self.lanes.get_mut(&self.at) else { return };
        lane.flush();
        if let Some(demuxer) = lane.demuxer() {
            demuxer.boundary();
            // En lista kan gå från TS till MP4 utan att säga till.
            (lane.look, lane.joined) = (lane.length.is_none(), true);
        }
    }

    fn duration(&self) -> Option<u64> {
        self.main().demuxer.as_ref()?.1.duration()
    }

    fn chapters(&self) -> &[Chapter] {
        self.main().demuxer.as_ref().map_or(&[], |d| d.1.chapters())
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.main().demuxer.as_ref()?.1.tags()
    }

    fn error(&self) -> Option<&str> {
        self.lanes.values().find_map(|l| l.demuxer.as_ref()?.1.error())
    }

    fn shut_out(&self) -> Option<&str> {
        self.lanes.values().find_map(|l| l.demuxer.as_ref()?.1.shut_out())
    }

    fn lacks_key(&self) -> bool {
        let mut open = self.lanes.values().filter_map(|l| l.demuxer.as_ref());
        open.clone().find(|d| d.1.error().is_some()).or_else(|| open.find(|d| d.1.shut_out().is_some())).is_some_and(|d| d.1.lacks_key())
    }

    fn is_scrambled(&self) -> bool {
        let mut open = self.lanes.values().filter_map(|l| l.demuxer.as_ref()).peekable();
        open.peek().is_some() && open.all(|d| d.1.is_scrambled())
    }

    fn key(&self, video: bool) -> Option<[u8; 16]> {
        self.lanes.values().find_map(|l| l.demuxer.as_ref()?.1.key(video))
    }

    fn can_seek(&self) -> bool {
        let can = |lane: &Lane| lane.demuxer.as_ref().is_some_and(|d| d.1.can_seek());
        can(self.main()) && self.lanes.get(&PAIR).is_none_or(can)
    }

    fn seek_whole(&mut self, time: u64, length: Option<u64>) {
        let lane = self.lanes.get_mut(&0);
        if let Some(demuxer) = lane.and_then(|l| {
            l.last = None;
            l.demuxer()
        }) {
            demuxer.seek_whole(time, length);
        }
        self.behind = Some(Behind { time: i64::try_from(time).unwrap_or(i64::MAX), settled: false });
    }

    fn seek(&mut self, time: u64, length: Option<u64>) {
        self.behind = None;
        for lane in [0, PAIR] {
            let Some(lane) = self.lanes.get_mut(&lane) else { continue };
            lane.last = None;
            let length = lane.length.or(length);
            if let Some(demuxer) = lane.demuxer() {
                demuxer.seek(time, length);
            }
        }
    }

    fn rests(&mut self) -> bool {
        self.may_grow() && self.lanes.get_mut(&0).and_then(Lane::demuxer).is_some_and(|d| d.rests())
    }

    fn look_around(&mut self) -> bool {
        self.lanes.get_mut(&0).and_then(Lane::demuxer).is_some_and(|d| d.look_around())
    }

    fn grown(&mut self, length: u64, tail: &[u8]) -> bool {
        if !self.may_grow() || self.main().length >= Some(length) {
            return false;
        }
        let Some(lane) = self.lanes.get_mut(&0) else { return false };
        let known = lane.demuxer().is_some_and(|d| d.grown(length, tail));
        if known || tail.is_empty() {
            lane.length = Some(length);
        }
        known
    }

    fn jump(&mut self) -> Option<u64> {
        self.lanes.get_mut(&0)?.demuxer()?.jump()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ts_som_borjar_mitt_i_ett_ljudpaket_ar_ts() {
        // Ramens början i MP2, var som helst i paketen.
        let frame = [0xff, 0xfd, 0x84, 0x04];
        let packet: Vec<u8> = [0x47, 0x01, 0x01, 0x10].into_iter().chain(frame.into_iter().cycle().take(184)).collect();
        let data = packet.repeat(6);
        assert_eq!(format(&frame.repeat(200)), Some(Format::Bare));
        assert_eq!(format(&data), Some(Format::Ts));
        for from in (4..188).step_by(4) {
            assert_eq!(format(&data[from..]), None, "{from}"); // Då gissas TS.
        }
    }
}
