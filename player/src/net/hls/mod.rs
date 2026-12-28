//! HLS (RFC 8216): en lista över små filer, som hämtas i tur och ordning på
//! samma förbindelse. Bitarna är MPEG-TS eller fMP4. Ligger ljudet i en egen
//! lista hämtas bitar ur båda om vartannat, aldrig samtidigt. Undertexter för
//! sig hämtas likadant, men får aldrig hålla upp bild och ljud. DASH hämtas
//! på samma sätt, ur listor som `dash` gör.
mod height;
pub mod playlist;

use super::aes::{Cbc, padding};
use crate::demux::keys::Secret;
use super::dash::{self, Dash};
use super::backoff::{Backoff, denied};
use super::error::{Cause, Error, Kind};
use super::http::{Client, Head, Note};
use super::patience::Supply;
use super::url::Url;
use super::{Chunk, Quiet};
use crate::demux::{Codec, bare, mp4, ttml};
use crate::player::tracks::same_language;
use crate::video::Decoder;
use playlist::{Caption, Lock, Map, Master, Media, Playlist, Rendition, Segment, Variant};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Så många måltider från slutet börjar en sändning (RFC 8216, 6.3.3).
const FROM_END: f64 = 3.0;
/// Så många gånger provas samma bit, sedan går en sändning vidare utan den.
const TRIES: usize = 3;
/// Så många gånger i rad får listan utebli innan vi börjar om från adressen vi fick.
const LIST_TRIES: usize = 3;
/// Saknas en bit i en sändning fast det finns fler efter den får den så här lång tid på sig,
/// räknat i måltider och som mest i sekunder. Nekas den av något annat skäl är det oftast
/// hela servern, och då får den längre tid.
const LATE: f64 = 0.5;
const LATEST: f64 = 3.0;
const REFUSED_FOR: f64 = 5.0;
/// Men när spelaren har mindre kvar än så här, i sekunder, är det dags att ta det som finns.
const NEED: f64 = 1.0;
/// Tätare än så frågar vi inte efter en bit som inte finns.
const SOON: Duration = Duration::from_millis(500);
/// Och så tätt frågar vi, i så här många sekunder, när bilden väntar på den.
const EAGER: f64 = 20.0;
/// Så många bitar framåt provas innan de som saknades räknas som borta.
const FORWARD: u64 = 8;
/// En film, och en sändning som aldrig kom i gång, ger upp efter så många
/// misslyckanden i rad.
const GIVE_UP: usize = 6;
/// Så många bitar i rad får saknas i en färdig lista. Sedan är det mer än ett hål.
const GONE: usize = 100;
/// Svarar servern med ett annat fel än att biten inte finns kan det gå över: då provas
/// den första så många gånger, och varje bit efter den så många.
const TRIES_REFUSED: usize = GIVE_UP - 1;
const TRIES_NEXT: usize = 2;
/// Nekas så många bitar i rad är det servern som är borta, och inte bitarna.
const REFUSED: usize = 3;
/// Och efter så många hämtningar av en lista där inget nytt kommer.
const STALE: usize = 4;
const PART: usize = 32 << 10;
/// Så stort får huvudet före bitarna vara.
const MOST_MAP: usize = 4 << 20;
const MOST_KEYS: usize = 4;
const MOST_ENTRIES: usize = 300;
/// Så många måltider får bild och ljud skilja, när den ena måste vänta.
const APART: f64 = 2.0;
/// En sändning går att spola i när listan räcker så här långt bakåt, i sekunder.
const WINDOW: f64 = 30.0;
/// Så många bitar i rad ska komma så här mycket fortare än nästa kvalitet
/// behöver, innan vi går upp till den.
const QUICK: usize = 4;
const MARGIN: f64 = 2.0;
/// Så länge efter ett byte av kvalitet dröjer det minst tills vi går upp.
/// Dubbelt så länge för varje gång det inte höll, och till slut aldrig.
const CALM: Duration = Duration::from_secs(20);
const FALLS: u32 = 3;
/// Så här lite före stället där vi är börjar ett ljud som väljs under tiden.
const BEFORE: f64 = 0.5;
/// Så länge sover vi som mest innan läsaren får veta att inget har kommit.
const NAP: Duration = Duration::from_millis(30);

enum Next {
    Go,
    /// Inget har kommit än.
    Wait,
    End,
}

/// Biten som läses just nu.
struct Open {
    segment: Segment,
    cbc: Option<Cbc>,
    /// Läst från nätet men inte lämnat vidare: låst, och upplåst från `at`.
    locked: Vec<u8>,
    plain: Vec<u8>,
    at: usize,
    ended: bool,
    checked: bool,
    /// Så mycket ska hoppas över, för att det redan är lämnat.
    skip: u64,
    bytes: u64,
    busy: Duration,
    /// Från frågan tills allt har kommit, och om läsaren tog paus under tiden.
    begun: Instant,
    last: Instant,
    paused: bool,
    /// Så mycket ska vara läst innan höjden på bilden söks i det.
    look: Option<usize>,
    secret: Option<Secret>,
}

/// Något att välja på, med adressen i varje grupp.
struct Entry {
    info: Rendition,
    places: Vec<(String, Option<String>)>,
}

/// Ett ljud eller en undertext som spelaren kan välja.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Listed {
    /// Numret i `Chunk::Lane`. Noll är bildens egna bitar.
    pub lane: usize,
    pub codec: Codec,
    pub info: Rendition,
    /// Dold textning som ligger i bilden, och vilken: CC1 till CC4, eller tjänstens nummer.
    pub caption: Option<u8>,
}

/// Vad det senaste som lästes hör till.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Place {
    pub role: Role,
    /// Numret i `Chunk::Lane`, och bitens nummer i dess lista.
    pub lane: usize,
    pub number: u64,
    /// Var biten börjar och hur lång den är, i sekunder.
    pub start: f64,
    pub length: f64,
    /// Så många stycken efter bilden, som i `Chunk::Behind`.
    pub behind: usize,
    /// Var det huvudet före bitarna, och finns det ett?
    pub head: bool,
    pub headed: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Role {
    Picture,
    Sound,
    Text,
}

/// En lista över bitar, och var i den vi är.
#[derive(Clone)]
struct Lane {
    role: Role,
    /// Det som sägs i `Chunk::Lane`.
    number: usize,
    /// Adressen i huvudlistan.
    uri: Option<String>,
    url: Url,
    list: Media,
    loaded: Instant,
    changed: bool,
    /// Hämta listan genast nästa gång.
    hurry: bool,
    /// Numret på nästa bit.
    next: u64,
    /// Var den börjar, i sekunder. Räknas från samma ställe för bild och ljud.
    position: f64,
    /// Och var listans första bit börjar.
    begins: f64,
    /// Det som har lämnats av biten `next`, om den måste hämtas om.
    given: u64,
    tries: usize,
    /// Avbrottet före biten `next` är redan sagt.
    crossed: bool,
    /// Stycket den är i, när bilden har hunnit längre, och om läsaren vet var den är.
    part: Option<usize>,
    told: bool,
    failures: usize,
    behind: u32,
    /// Huvudet som gäller, och det som inte är lämnat vidare av det.
    map: Option<Arc<Map>>,
    init: Vec<u8>,
    /// Det som ska läggas till tiderna, om det är sagt.
    shift: Option<i64>,
    /// Nyckeln till innehållet, om den är sagd.
    secret: Option<Secret>,
    /// Den här biten finns inte på servern: från och till, i sekunder.
    hole: Option<(f64, f64)>,
    /// Den första av bitarna som inte gick att hämta, medan de efter den provas.
    missed: Option<u64>,
    /// När den började krångla, och när den ska provas igen.
    troubled: Option<Instant>,
    again: Option<Instant>,
    /// Listan ska hämtas innan dess, för att se om servern alls svarar, och om den gjorde det.
    prove: bool,
    proven: bool,
    /// Så många i rad har saknats, och har någon alls kommit?
    gone: usize,
    worked: bool,
}

/// Byten av kvalitet.
struct Quality {
    /// Bitar per sekund på slutet.
    speed: Option<f64>,
    /// Långsamma hämtningar i rad, och takten i de senaste snabba.
    slow: u32,
    rates: Vec<f64>,
    changed: Instant,
    /// Hur många gånger vi har fått gå ner från varje variant.
    falls: Vec<u32>,
    /// Varianten vi kom ifrån, tills den nya har gett en lista.
    before: Option<usize>,
    /// Nästa bit av bilden är av en annan variant.
    renew: bool,
    /// Datorn hinner inte med bilder på så många rader.
    heavy: Option<usize>,
}

pub struct Hls {
    /// Adressen vi fick från början.
    origin: Url,
    dash: Option<Dash>,
    variants: Vec<Variant>,
    entries: Vec<Entry>,
    /// Textningen som ligger i bilden.
    captions: Vec<Caption>,
    master: Url,
    variant: usize,
    /// Bilden, och sedan ljudet och texten om de ligger för sig.
    lanes: Vec<Lane>,
    /// Var varje nytt stycke har börjat sedan vi började här, och om listan sa det.
    parts: Vec<(f64, bool)>,
    /// Ljud och text som ska bytas till, och var spelaren var då.
    wanted: [Option<(Option<usize>, Option<i64>)>; 2],
    /// Den vi håller på med, och den vi har sagt att det som kommer hör till.
    at: usize,
    told: usize,
    open: Option<Open>,
    /// Ska sägas före nästa data.
    say: Vec<Chunk>,
    /// Det senaste var huvudet före bitarna.
    heading: bool,
    begun: bool,
    /// Inget har lämnats sedan vi började här.
    fresh: bool,
    /// Så många bitar har saknats på servern.
    missing: u64,
    lack: Option<Error>,
    /// Det senaste felet, och hur många gånger listan har varit oförändrad, innan något har kommit.
    refused: Option<Error>,
    stale: usize,
    /// De senaste nycklarna: bild och ljud kan ha varsin.
    keys: Vec<(Url, [u8; 16])>,
    quality: Quality,
    /// Varianter där höjden redan är sökt i bitarna.
    seen: Vec<String>,
    backoff: Backoff,
    quiet: Quiet,
    /// Felet är sagt, och ska tas tillbaka när det kommer något.
    failing: bool,
    /// Så mycket spelaren har kvar, när någon spelar.
    pub supply: Supply,
}

fn sound_of(codecs: &str) -> Codec {
    match codecs {
        c if c.contains("ec-3") => Codec::Eac3,
        c if c.contains("ac-4") => Codec::Unknown(0),
        c if c.contains("ac-3") => Codec::Ac3,
        c if c.contains("mp4a.40.34") || c.contains("mp4a.6") => Codec::MpegAudio,
        c if c.contains("opus") => Codec::Opus,
        c if c.contains("flac") => Codec::Flac,
        c if c.contains("alac") => Codec::Alac,
        _ => Codec::Aac,
    }
}

/// Kan vi avkoda bilden? Det vi inte känner igen får prövas.
fn playable(codecs: &str) -> bool {
    codecs.split(',').all(|c| {
        let mut parts = c.trim().split('.');
        let (name, profile) = (parts.next().unwrap_or(""), parts.next().unwrap_or(""));
        match name {
            // Main, Main 10, Main Still och de med fler bitar eller tätare färg.
            // Resten har flera lager eller är för skärminnehåll.
            "hvc1" | "hev1" => {
                let profile = profile.trim_start_matches(['a', 'b', 'c']);
                Decoder::can_play(Codec::Hevc) && matches!(profile, "" | "1" | "2" | "3" | "4" | "5")
            }
            // Ljudet kan vi inte. En variant med annat ljud går före.
            "ac-4" => false,
            "dvh1" | "dvhe" => Decoder::can_play(Codec::Hevc),
            "av01" => Decoder::can_play(Codec::Av1),
            // I AV1 heter det så bara när färgerna är Dolbys egna, och dem kan vi inte där.
            "dav1" => false,
            "vp09" | "vp9" => Decoder::can_play(Codec::Vp9),
            _ => true,
        }
    })
}

/// Hur bra bilden troligen är: bittakten, räknad som om allt vore H.264. Hur
/// mycket bättre de nyare är beror på kodaren, så talen är en försiktig gissning.
fn rank(variant: &Variant) -> u64 {
    let has = |names: &[&str]| names.iter().any(|n| variant.codecs.contains(n));
    let halves = if has(&["av01", "dav1"]) { 4 } else if has(&["hvc1", "hev1", "dvh", "vp09", "vp9"]) { 3 } else { 2 };
    variant.bandwidth.saturating_mul(halves) / 2
}

/// Det som ska hämtas när bilden inte behövs: helst ljudets egen lista, i språket som
/// önskas. Annars, eller om den inte finns, det lättaste som har ljud i sig.
fn without_picture(master: Master, languages: &[String]) -> Vec<Variant> {
    let Master { mut variants, renditions, .. } = master;
    let elsewhere = |v: &Variant| renditions.iter().any(|r| !r.text && r.uri.is_some() && Some(&r.group) == v.audio.as_ref());
    // Den bästa bilden kan sakna egen ljudlista fast de andra har en.
    let best = variants.iter().max_by_key(|v| (worth(v), elsewhere(v), rank(v))).cloned();
    let group = best.as_ref().and_then(|v| v.audio.as_ref());
    let sounds = || renditions.iter().filter(|r| !r.text && Some(&r.group) == group);
    let speaks = |r: &Rendition, l: &str| r.language.as_deref().is_some_and(|own| same_language(own, l));
    let wished = languages.iter().find_map(|l| sounds().filter(|r| speaks(r, l)).min_by_key(|r| (r.described, !r.default)));
    let usual = || sounds().min_by_key(|r| (r.uri.is_some(), !r.default, !r.auto));
    let apart = wished.or_else(usual).zip(best.as_ref()).and_then(|(r, v)| {
        let codecs = if r.codecs.is_empty() { v.codecs.clone() } else { r.codecs.clone() };
        Some(Variant { uri: r.uri.clone()?, bandwidth: 0, codecs, height: 0, audio: None, text: None, captions: None })
    });
    variants.sort_by_key(|v| (elsewhere(v), worth(v) >= 2, v.bandwidth));
    apart.into_iter().chain(variants).collect()
}

/// Går den att spela? Högre är bättre.
fn worth(variant: &Variant) -> u32 {
    let codecs = &variant.codecs;
    // Bara ljud, för den som har mycket dåligt nät.
    let sound = |c: &str| ["mp4a", "ac-3", "ec-3", "ac-4", "opus", "flac", "alac"].iter().any(|s| c.trim().starts_with(s));
    let silent = !codecs.is_empty() && variant.height == 0 && codecs.split(',').all(sound);
    u32::from(!silent) * 2 + u32::from(playable(codecs))
}

impl Lane {
    fn new(role: Role, number: usize, uri: Option<String>, url: Url) -> Self {
        Self {
            role,
            number,
            uri,
            url,
            list: Media::default(),
            loaded: Instant::now(),
            changed: true,
            hurry: false,
            next: 0,
            position: 0.0,
            begins: 0.0,
            given: 0,
            tries: 0,
            crossed: false,
            part: None,
            told: false,
            failures: 0,
            behind: 0,
            map: None,
            init: Vec::new(),
            shift: None,
            secret: None,
            hole: None,
            missed: None,
            troubled: None,
            again: None,
            prove: false,
            proven: false,
            gone: 0,
            worked: false,
        }
    }

    fn end(&self) -> u64 {
        self.list.first + self.list.segments.len() as u64
    }

    fn done(&self) -> bool {
        self.list.ended && self.next >= self.end()
    }

    fn segment(&self) -> Option<&Segment> {
        self.list.segments.get(usize::try_from(self.next.checked_sub(self.list.first)?).ok()?)
    }

    fn target(&self) -> f64 {
        // En felaktig nolla får inte bli en fråga i millisekunden.
        self.list.target.clamp(1.0, 60.0)
    }

    /// Så länge ska vi vänta innan listan kan ha något nytt.
    fn wait(&self) -> f64 {
        let wait = if self.changed { self.target() } else { self.target() / 2.0 };
        if self.hurry { 0.0 } else { (wait - self.loaded.elapsed().as_secs_f64()).max(0.0) }
    }

    /// Var varje bit börjar, i sekunder från listans början.
    fn starts(&self) -> impl Iterator<Item = (u64, f64)> {
        let mut at = 0.0;
        let begins = self.list.segments.first().and_then(|s| s.date).filter(|_| self.list.placed);
        (self.list.first..).zip(&self.list.segments).map(move |(number, segment)| {
            if let (Some(begins), Some(date)) = (begins, segment.date) {
                return (number, date - begins);
            }
            at += segment.duration;
            (number, at - segment.duration)
        })
    }

    fn length(&self) -> f64 {
        if self.list.placed && let (Some(a), Some(b)) = (self.list.segments.first(), self.list.segments.last()) {
            return b.date.unwrap_or(0.0) + b.duration - a.date.unwrap_or(0.0);
        }
        self.list.segments.iter().map(|s| s.duration).sum()
    }

    fn start_of(&self, number: u64) -> f64 {
        self.starts().find(|s| s.0 >= number).map_or(self.length(), |s| s.1)
    }

    /// Tar emot en ny lista, med samma räkning av tiden som den gamla.
    fn take(&mut self, mut list: Media, url: Url, loaded: Instant) {
        if list.placed {
            self.renumber(&mut list);
        }
        self.changed = list != self.list;
        let old = std::mem::replace(&mut self.list, list);
        (self.url, self.loaded) = (url, loaded);
        if self.list.placed {
            if !self.changed {
                self.loaded = Instant::now(); // Annars frågar vi igen genast, om och om igen.
            }
            self.begins = self.list.segments.first().and_then(|s| s.date).unwrap_or(self.begins);
            self.settle();
        } else if old.segments.is_empty() {
            self.begins = self.position;
        } else if (self.list.first..=self.end()).contains(&self.next) {
            self.begins = self.position - self.start_of(self.next);
        } else if self.list.first > old.first {
            // Bitar vi aldrig såg räknas som lika långa som de andra.
            let gone = usize::try_from(self.list.first - old.first).unwrap_or(usize::MAX);
            let unseen = gone.saturating_sub(old.segments.len()).min(100_000) as f64;
            self.begins += old.segments.iter().take(gone).map(|s| s.duration).sum::<f64>() + unseen * self.target();
        }
    }

    /// I DASH har bitarna inga nummer som håller genom perioder och byten. De
    /// räknas därför efter tiden, så att samma bit får samma nummer som i den förra listan.
    fn renumber(&self, list: &mut Media) {
        const FIRST: u64 = 1 << 40;
        let Some(first) = list.segments.first() else { return list.first = self.list.first };
        let date = |s: &Segment| s.date.unwrap_or(0.0);
        let same = |a: &Segment, b: &Segment| (date(a) - date(b)).abs() < 0.5 * a.duration.min(b.duration).max(0.01);
        let old = &self.list.segments;
        let Some(last) = old.last() else { return list.first = FIRST };
        let at = old.partition_point(|s| date(s) + s.duration / 2.0 < date(first));
        list.first = match old.get(at) {
            Some(s) if same(s, first) => self.list.first + at as u64,
            // Den gamla listan börjar senare än den nya.
            Some(s) => (self.list.first + at as u64).saturating_sub(list.segments.partition_point(|n| date(n) + n.duration / 2.0 < date(s)) as u64),
            None => self.end() + ((date(first) - date(last) - last.duration) / self.target()).clamp(0.0, 1e6).round() as u64,
        };
    }

    /// Säger listan exakt var biten på tur ligger gäller det.
    fn settle(&mut self) {
        if self.list.placed && let Some(date) = self.segment().and_then(|s| s.date) {
            self.position = date;
        }
    }

    /// Närmare vi är `time`, men bakåt bara över de avbrott som är kända.
    fn back_to(&mut self, time: f64, known: &[f64]) {
        let stops = |l: &Self| l.segment().is_some_and(|s| s.discontinuity && !l.is_at(known, s));
        while self.position > time && self.next > self.list.first && !stops(self) {
            let Some(before) = self.list.segments.get((self.next - 1 - self.list.first) as usize) else { return };
            self.go(self.next - 1, self.position - before.duration);
        }
    }

    /// Börjar biten på tur vid något av ställena? Listornas tider är ungefärliga.
    fn is_at(&self, places: &[f64], segment: &Segment) -> bool {
        places.iter().any(|p| (p - self.position).abs() <= segment.duration / 2.0)
    }

    /// Går vidare till stycket som biten på tur ligger i. Sant när läsaren ska få veta det.
    fn catch_up(&mut self, parts: &[(f64, bool)]) -> bool {
        let (length, mut breaks) = self.segment().map_or((0.0, false), |s| (s.duration, s.discontinuity && !self.crossed));
        let before = self.part;
        while let Some(part) = self.part {
            let Some(&(begins, listed)) = parts.get(part) else {
                self.part = None;
                break;
            };
            // Utan märke i den egna listan får tiden avgöra, för ett avbrott först när det är säkert.
            let late = if listed { length } else { -length / 2.0 };
            if !(listed && std::mem::take(&mut breaks)) && self.position < begins + late {
                break;
            }
            self.part = Some(part + 1);
            self.crossed = true;
        }
        let first = !std::mem::replace(&mut self.told, true);
        self.part != before || first && !parts.is_empty()
    }

    /// Biten där tiden ligger, eller den närmaste. Hellre lite tidigare än senare.
    fn number_at(&self, time: f64) -> u64 {
        self.starts().take_while(|s| s.1 <= time).last().map_or(self.list.first, |s| s.0)
    }

    /// Hur många avbrott som har varit när nästa bit börjar.
    fn breaks(&self) -> u64 {
        let upto = (self.next + 1).saturating_sub(self.list.first) as usize;
        let seen = self.list.segments.iter().take(upto).filter(|s| s.discontinuity).count();
        self.list.breaks.saturating_add(seen as u64)
    }

    /// Klockslaget för varje bit, om listan säger det.
    fn dates(&self) -> impl Iterator<Item = (u64, f64)> {
        let mut clock = None;
        (self.list.first..).zip(&self.list.segments).filter_map(move |(number, segment)| {
            let start: Option<f64> = segment.date.or(clock);
            clock = start.map(|s| s + segment.duration);
            Some((number, start?))
        })
    }

    /// Till en annan bit, från dess början.
    fn go(&mut self, number: u64, position: f64) {
        (self.next, self.position) = (number, position);
        (self.given, self.tries, self.crossed) = (0, 0, false);
        self.settle();
    }

    /// Inget är fel med biten på tur.
    fn calm(&mut self) {
        (self.missed, self.troubled, self.again, self.prove, self.proven) = (None, None, None, false, false);
    }

    /// Väntar den på att prova samma bit igen?
    fn rests(&self) -> bool {
        self.again.is_some_and(|again| again > Instant::now())
    }

    /// Till biten efter.
    fn step(&mut self) {
        let length = self.segment().map_or(0.0, |s| s.duration);
        self.go(self.next + 1, self.position + length);
    }

    /// Följer en annan lista som har `main.next` på tur.
    fn follow(&mut self, main: &Lane) {
        self.find(main);
        self.begins = self.position - self.start_of(self.next);
    }

    fn find(&mut self, main: &Lane) {
        if self.list.placed {
            let number = self.dates().take_while(|d| d.1 <= main.position + 0.01).last().map_or(self.list.first, |d| d.0);
            return self.go(number, main.position);
        }
        let start = main.start_of(main.next);
        if main.list.ended && self.list.ended {
            let number = self.number_at(start + 0.01);
            return self.go(number, self.start_of(number) + (main.position - start));
        }
        // Klockslagen gäller båda. Annars är samma nummer samma tid i två likadana
        // listor, och i andra fall är det slutet som är ungefär detsamma: hellre
        // ljud som ingen hinner höra än att det börjar för sent.
        let date = main.dates().find(|d| d.0 == main.next).map(|d| d.1);
        if let Some(date) = date && let Some(own) = self.dates().take_while(|d| d.1 <= date + 0.01).last() {
            return self.go(own.0, main.position + own.1 - date);
        }
        let alike = self.list.first.abs_diff(main.list.first) <= 2 && (self.length() - main.length()).abs() < 1.5 * main.target();
        if alike && (self.list.first..self.end()).contains(&main.next) {
            return self.go(main.next, main.position);
        }
        let wanted = self.length() - (main.length() - start) - self.target();
        let number = self.number_at(wanted);
        self.go(number, main.position + self.start_of(number) - wanted - self.target());
    }

    /// Var uppspelningen börjar: i början av en film, nära slutet av en sändning.
    fn beginning(&self) -> u64 {
        let total = self.length();
        let from = match self.list.start {
            Some(start) if start < 0.0 => total + start,
            Some(start) => start,
            None if self.list.ended => return self.list.first,
            None => total - FROM_END * self.target(),
        };
        self.number_at(from)
    }
}

impl Hls {
    /// `text` är listan som låg på `url`.
    pub fn new(client: &mut Client, origin: Url, url: Url, text: &[u8]) -> Result<Self, Error> {
        let mut this = Self {
            origin,
            dash: None,
            variants: Vec::new(),
            entries: Vec::new(),
            captions: Vec::new(),
            master: url.clone(),
            variant: 0,
            lanes: vec![Lane::new(Role::Picture, 0, None, url.clone())],
            parts: Vec::new(),
            wanted: [None, None],
            at: 0,
            told: 0,
            open: None,
            say: Vec::new(),
            heading: false,
            begun: false,
            fresh: true,
            missing: 0,
            lack: None,
            refused: None,
            stale: 0,
            keys: Vec::new(),
            quality: Quality { speed: None, slow: 0, rates: Vec::new(), changed: Instant::now(), falls: Vec::new(), before: None, renew: false, heavy: None },
            seen: Vec::new(),
            backoff: Backoff::new(client.options.waits),
            quiet: Quiet::new(&client.options),
            failing: false,
            supply: Supply::default(),
        };
        this.enter(client, url, text)?;
        let first = this.lanes[0].beginning();
        this.start_from(first);
        Ok(this)
    }

    fn lane(&mut self) -> &mut Lane {
        &mut self.lanes[self.at]
    }

    fn of(&self, role: Role) -> Option<usize> {
        self.lanes.iter().position(|l| l.role == role)
    }

    /// Tar emot listan på adressen vi fick, som kan vara en lista över listor.
    fn enter(&mut self, client: &mut Client, url: Url, text: &[u8]) -> Result<(), Error> {
        let loaded = Instant::now();
        if dash::looks_like(text) {
            match &mut self.dash {
                Some(dash) => dash.again(client, url.clone(), text)?,
                None => self.dash = Some(Dash::new(client, url.clone(), text)?),
            }
            let master = self.dash.as_mut().map(Dash::master).unwrap_or_default();
            self.master = url;
            self.choices(client, master);
            return self.load_all(client);
        }
        client.vault.note(playlist::protections(text));
        match playlist::parse(text).map_err(|e| e.at(&url))? {
            Playlist::Media(list) => {
                self.lanes[0].take(list, url, loaded);
                self.variants.clear();
                self.entries.clear();
                self.lanes.truncate(1);
                Ok(())
            }
            Playlist::Master(master) => {
                self.master = url;
                self.choices(client, master);
                loop {
                    match self.load_all(client) {
                        Ok(()) => return Ok(()),
                        Err(e) if e.is_cancelled() || self.variant + 1 >= self.variants.len() => return Err(e),
                        // Listan kan finnas för en annan variant.
                        Err(error) => {
                            client.note(Note::Again(error));
                            self.variant += 1;
                        }
                    }
                }
            }
        }
    }

    /// Varianterna, bäst först, och vad det finns för ljud och text.
    fn choices(&mut self, client: &Client, master: Master) {
        if client.options.only_sound {
            // Bara ordningen: det finns inget att välja mellan sedan.
            let variants = without_picture(master, &client.options.languages);
            if self.variants != variants {
                (self.quality.falls, self.variant) = (vec![0; variants.len()], 0);
            }
            (self.variants, self.entries) = (variants, Vec::new());
            return;
        }
        self.captions = master.captions;
        let mut variants = master.variants;
        // Det vi själva har sett gäller också när listan hämtas om.
        for v in variants.iter_mut().filter(|v| v.height == 0) {
            v.height = self.variants.iter().find(|old| old.uri == v.uri).map_or(0, |old| old.height);
        }
        // Alla över gränsen hamnar sist, lägst först.
        variants.sort_by_key(|v| {
            let over = is_over(&client.options, v);
            let order = if over { v.bandwidth } else { u64::MAX - rank(v) };
            (std::cmp::Reverse(worth(v)), over, order, std::cmp::Reverse(v.height))
        });
        // Samma lista en gång till, med ljudet i ett annat format, är inget att byta till.
        let mut known = std::collections::HashSet::new();
        variants.retain(|v| known.insert(v.uri.clone()));
        let alike = |a: &[Variant], b: &[Variant]| a.iter().map(|v| v.bandwidth).eq(b.iter().map(|v| v.bandwidth));
        if !alike(&variants, &self.variants) {
            self.quality.falls = vec![0; variants.len()];
            self.variant = client.options.expected.map_or(0, |speed| {
                let fits = |v: &Variant| v.bandwidth as f64 <= 0.8 * speed as f64;
                let alike = variants.iter().take_while(|v| worth(v) == worth(&variants[0]) && !is_over(&client.options, v));
                let last = alike.clone().count().saturating_sub(1);
                alike.enumerate().find(|(_, v)| fits(v)).map_or(last, |v| v.0)
            });
            if let Some(most) = client.options.max_height {
                let allowed: Vec<_> = variants.iter().take_while(|v| worth(v) == worth(&variants[0]) && !is_over(&client.options, v)).collect();
                self.variant = self.variant.max(height::guess(&allowed, most));
            }
        }
        self.variants = variants;
        self.entries.clear();
        for r in master.renditions {
            let same = |e: &&mut Entry| {
                (e.info.text, e.info.described, &e.info.name, &e.info.language) == (r.text, r.described, &r.name, &r.language)
            };
            let room = self.entries.len() < MOST_ENTRIES;
            match self.entries.iter_mut().filter(|e| e.places.iter().all(|p| p.0 != r.group)).find(same) {
                Some(entry) => entry.places.push((r.group, r.uri)),
                None if room => {
                    let places = vec![(r.group.clone(), r.uri.clone())];
                    self.entries.push(Entry { info: r, places });
                }
                None => {}
            }
        }
    }

    /// Ljuden som hör till varianten, med sina adresser.
    fn sounds(&self) -> impl Iterator<Item = (usize, &Entry, Option<&String>)> {
        let group = self.variants.get(self.variant).and_then(|v| v.audio.as_ref());
        self.entries.iter().enumerate().filter(|e| !e.1.info.text).filter_map(move |(at, e)| {
            let place = e.places.iter().find(|p| Some(&p.0) == group)?;
            Some((at, e, place.1.as_ref()))
        })
    }

    /// Ljudet som listan föreslår. Inget betyder det i bildens egna bitar.
    fn proposed(&self) -> Option<usize> {
        if self.sounds().any(|s| s.2.is_none()) {
            return None;
        }
        let own = self.sounds().min_by_key(|(_, e, _)| (!e.info.default, !e.info.auto));
        // Det föreslagna kan ligga i en annan grupp, för att det är i ett annat format.
        let other = || self.entries.iter().position(|e| !e.info.text && e.info.default && e.places.iter().any(|p| p.1.is_some()));
        own.map(|(at, e, _)| if e.info.default { at } else { other().unwrap_or(at) })
    }

    /// Ljudet på det första språket som önskas och finns, annars det föreslagna.
    fn wished(&self, languages: &[String]) -> Option<usize> {
        let speaks = |e: &Entry, l: &str| e.info.language.as_deref().is_some_and(|own| same_language(own, l));
        // Inget inuti: ljudet ligger i bildens egna bitar.
        let own = |l: &str| {
            let all = self.sounds().filter(|s| speaks(s.1, l));
            all.min_by_key(|(_, e, _)| (e.info.described, !e.info.default)).map(|(at, e, uri)| (uri.map(|_| at), e.info.default))
        };
        // Språket, eller det föreslagna på det språket, kan ligga i en annan grupp i ett annat format.
        let other = |l: &str, any: bool| {
            let apart = |e: &Entry| !e.info.text && e.places.iter().any(|p| p.1.is_some());
            self.sounds().next()?;
            self.entries.iter().position(|e| apart(e) && speaks(e, l) && (any || e.info.default)).map(Some)
        };
        languages.iter().find_map(|l| match own(l) {
            Some((at, true)) => Some(at),
            Some((at, false)) => other(l, false).or(Some(at)),
            None => other(l, true),
        }).unwrap_or_else(|| self.proposed())
    }

    /// Allt som går att välja och ligger för sig, och vad ljudet i bildens bitar heter.
    pub fn listed(&self) -> Vec<Listed> {
        let codecs = self.variants.get(self.variant).map_or("", |v| &v.codecs);
        let sound = sound_of(codecs);
        let proposed = self.proposed();
        let entry = |(at, e): (usize, &Entry)| {
            let apart = e.places.iter().any(|p| p.1.is_some());
            Listed {
                lane: if apart { at + 1 } else { 0 },
                codec: match &e.info.codecs[..] {
                    own if e.info.text => {
                        // I HLS står det bara hos varianten. Det rätta syns när texten kommer.
                        let own = if own.is_empty() { codecs } else { own };
                        if own.contains("stpp") && !own.contains("wvtt") { Codec::Ttml } else { Codec::WebVtt }
                    }
                    "" => sound,
                    own => sound_of(own),
                },
                info: Rendition { default: if e.info.text { e.info.default } else { proposed == Some(at) }, ..e.info.clone() },
                caption: None,
            }
        };
        let apart = self.entries.iter().enumerate().filter(|(_, e)| !e.info.text || e.places.iter().any(|p| p.1.is_some())).map(entry);
        apart.chain(self.in_picture()).collect()
    }

    /// Textningen som listan säger ligger i varianten. Säger varianten inget gäller all.
    fn in_picture(&self) -> impl Iterator<Item = Listed> {
        let group = self.variants.get(self.variant).and_then(|v| v.captions.as_ref());
        self.captions.iter().filter(move |c| group.is_none_or(|g| *g == c.group)).map(|c| Listed {
            lane: 0,
            codec: if c.digital { Codec::Cea708 } else { Codec::Cea608 },
            info: Rendition {
                text: true, group: c.group.clone(), uri: None, name: c.name.clone(), language: c.language.clone(), default: false,
                auto: false, forced: false, described: false, hearing_impaired: true, codecs: String::new(), atmos: false,
            },
            caption: Some(c.number),
        })
    }

    fn new_lane(&self, entry: usize) -> Option<Lane> {
        let e = self.entries.get(entry)?;
        let group = self.variants.get(self.variant).and_then(|v| if e.info.text { v.text.as_ref() } else { v.audio.as_ref() });
        let here = e.places.iter().filter(|p| p.1.is_some());
        let uri = here.clone().find(|p| Some(&p.0) == group).or(here.clone().next())?.1.clone();
        let role = if e.info.text { Role::Text } else { Role::Sound };
        Some(Lane::new(role, entry + 1, uri, self.master.clone()))
    }

    /// Ljud eller text ur en egen lista, eller inget. `now` är var spelaren är.
    /// Bytet görs när biten som hämtas är klar, för att inte hämta den två gånger.
    pub fn choose(&mut self, text: bool, lane: Option<usize>, now: Option<i64>) {
        let wanted = &mut self.wanted[usize::from(text)];
        if wanted.as_ref().is_none_or(|w| w.0 != lane) {
            *wanted = Some((lane, now));
        }
    }

    fn switch(&mut self, client: &mut Client, role: Role, number: Option<usize>, now: Option<i64>) -> Result<(), Error> {
        let old = self.of(role);
        if old.map(|at| self.lanes[at].number) == number {
            return Ok(());
        }
        let mut new = None;
        if let Some(number) = number {
            let Some(mut lane) = number.checked_sub(1).and_then(|entry| self.new_lane(entry)) else { return Ok(()) };
            // Gick det inte får det gamla vara kvar.
            let (list, url, loaded) = match self.fetch(client, &lane) {
                Err(error) if !error.is_cancelled() => {
                    client.close();
                    return Ok(());
                }
                result => result?,
            };
            lane.take(list, url, loaded);
            lane.follow(&self.lanes[0]);
            // Bilden kan stå vid ett avbrott som inte är sagt än. Då möts de där sedan.
            let main = &self.lanes[0];
            let ahead = main.segment().is_some_and(|s| s.discontinuity) && !main.crossed;
            let sound = role == Role::Sound;
            let known: Vec<f64> = self.parts.iter().filter(|p| p.1).map(|p| p.0).chain(ahead.then_some(main.position)).filter(|_| sound).collect();
            if let Some(now) = now {
                lane.back_to(now as f64 / 90_000.0 - BEFORE, &known);
            }
            let breaks = lane.segment().filter(|s| s.discontinuity);
            lane.crossed = breaks.is_some_and(|s| !(sound && ahead && lane.is_at(&[main.position], s)));
            if sound {
                let half = lane.segment().map_or(0.0, |s| s.duration / 2.0);
                let part = self.parts.partition_point(|p| p.0 <= lane.position + half);
                lane.part = Some(part).filter(|p| *p < self.parts.len());
            }
            new = Some(lane);
        }
        if let Some(old) = old {
            self.lanes.remove(old);
        }
        self.lanes.extend(new);
        self.lanes.sort_by_key(|l| l.role as u8);
        self.at = 0;
        Ok(())
    }

    fn load_all(&mut self, client: &mut Client) -> Result<(), Error> {
        self.load(client, 0)?;
        // Adresserna kan vara nya.
        let uris: Vec<_> = self.lanes.iter().map(|l| self.new_lane(l.number.wrapping_sub(1)).and_then(|l| l.uri)).collect();
        self.lanes.iter_mut().zip(uris).skip(1).for_each(|(l, uri)| l.uri = uri.or(l.uri.take()));
        if self.of(Role::Sound).is_some() {
            return self.load(client, 1);
        }
        let languages = client.options.languages.clone();
        let Some(lane) = self.wished(&languages).and_then(|entry| self.new_lane(entry)) else { return Ok(()) };
        self.lanes.insert(1, lane);
        if let Err(error) = self.load(client, 1) {
            self.lanes.remove(1);
            return Err(error);
        }
        if let [main, sound, ..] = &mut self.lanes[..] {
            sound.follow(main);
        }
        Ok(())
    }

    /// Hämtar en av listorna över bitar.
    fn load(&mut self, client: &mut Client, at: usize) -> Result<(), Error> {
        let lane = self.lanes[at].clone();
        let (list, url, started) = self.fetch(client, &lane)?;
        if at == 0 && self.quality.before.take().is_some() {
            // Numren behöver inte vara samma i alla varianter.
            let lane = &mut self.lanes[0];
            let old = lane.clone();
            lane.take(list, url, started);
            let (crossed, tries) = (lane.crossed, lane.tries);
            lane.follow(&old);
            (lane.crossed, lane.tries, lane.changed) = (crossed, tries, true);
            if lane.url != old.url {
                lane.map = None; // Huvudet kan heta samma sak i alla varianter.
            }
            return Ok(());
        }
        self.lanes[at].take(list, url, started);
        Ok(())
    }

    /// Listan, var den låg och när den hämtades.
    fn fetch(&mut self, client: &mut Client, lane: &Lane) -> Result<(Media, Url, Instant), Error> {
        let uri = if lane.role == Role::Picture { self.variants.get(self.variant).map(|v| &v.uri) } else { lane.uri.as_ref() };
        if let (Some(dash), Some(uri)) = (&mut self.dash, uri) {
            return dash.list(client, uri, lane.target());
        }
        let started = Instant::now();
        let url = match uri {
            Some(uri) => self.master.join(uri)?,
            None => lane.url.clone(),
        };
        let (text, url) = client.small(&url, playlist::MAX, "spellistan")?;
        client.vault.note(playlist::protections(&text));
        let Playlist::Media(list) = playlist::parse(&text).map_err(|e| e.at(&url))? else {
            return Err(Error::from(Kind::Malformed("en lista över listor i en annan")).at(&url));
        };
        Ok((list, url, started))
    }

    /// Bilden från en viss bit, och ljudet från samma tid.
    fn start_from(&mut self, number: u64) {
        self.say.clear();
        self.parts.clear();
        self.lanes.iter_mut().for_each(|l| l.part = None);
        let Some((main, others)) = self.lanes.split_first_mut() else { return };
        main.go(number, main.begins + main.start_of(number));
        others.iter_mut().for_each(|l| l.follow(main));
        // Här börjar allt om, så ett avbrott precis nu är redan sagt. Ligger det
        // mellan bilden och ljudet får den som är efter komma ikapp först.
        let seen = |l: &&Lane| l.role != Role::Text;
        let together = self.lanes.iter().filter(seen).all(|l| l.breaks() == self.lanes[0].breaks());
        self.lanes.iter_mut().for_each(|l| l.crossed = together);
        self.lanes.iter_mut().for_each(|l| {
            l.calm();
            (l.hole, l.gone) = (None, 0);
        });
        self.fresh = true;
        self.say_place();
    }

    fn say_place(&mut self) {
        if self.dash.is_none() {
            self.say.retain(|c| !matches!(c, Chunk::At(_)));
            self.say.push(Chunk::At((self.first() * 90_000.0).round() as i64));
        } else if !self.begun {
            // Innan något hämtas ska det gå att börja någon annanstans, som `Chunk::At` låter en.
            self.say.push(Chunk::Nothing);
        }
    }

    /// Så många bitar har inte funnits på servern.
    pub fn missing(&self) -> u64 {
        self.missing
    }

    /// Var nästa bit av bild och ljud börjar, i sekunder.
    pub fn first(&self) -> f64 {
        self.lanes.iter().filter(|l| l.role != Role::Text).map(|l| l.position).fold(f64::MAX, f64::min)
    }

    /// Så många bitar per sekund har nätet klarat på slutet.
    pub fn speed(&self) -> Option<u64> {
        self.quality.speed.map(|s| s as u64)
    }

    pub fn is_dash(&self) -> bool {
        self.dash.is_some()
    }

    pub fn can_seek(&self) -> bool {
        self.lanes[0].list.ended || self.window().is_some()
    }

    /// Längden i 90 kHz, för en film.
    pub fn duration(&self) -> Option<i64> {
        let main = &self.lanes[0];
        main.list.ended.then(|| ((main.begins + main.length()) * 90_000.0) as i64)
    }

    /// Från och till vilken tid en sändning går att spola, i 90 kHz.
    pub fn window(&self) -> Option<(i64, i64)> {
        let main = &self.lanes[0];
        // Den första biten kan försvinna medan vi frågar efter den.
        let (from, to) = (main.target(), main.length() - FROM_END * main.target());
        let ticks = |time: f64| ((main.begins + time) * 90_000.0) as i64;
        (!main.list.ended && to - from >= WINDOW).then(|| (ticks(from), ticks(to)))
    }

    /// Vad det senaste som lästes hör till.
    pub fn place(&self) -> Place {
        let lane = &self.lanes[self.at];
        let length = lane.segment().map_or(0.0, |s| s.duration);
        let behind = lane.part.map_or(0, |part| self.parts.len() - part);
        Place { role: lane.role, lane: lane.number, number: lane.next, start: lane.position, length, behind, head: self.heading, headed: lane.map.is_some() }
    }

    /// Bitarnas längd, ungefär.
    pub fn target(&self) -> f64 {
        self.lanes[0].target()
    }

    /// Så många sekunder är nästa bit kvar i serverns lista. Noll när det inte går att veta.
    pub fn spare(&self) -> f64 {
        let seen = self.lanes.iter().filter(|l| l.role != Role::Text);
        let spare = |l: &Lane| l.segment().map_or(0.0, |_| l.position - l.begins - l.loaded.elapsed().as_secs_f64());
        seen.map(spare).fold(f64::MAX, f64::min).max(0.0)
    }

    /// Så länge sedan hämtades listan.
    pub fn age(&self) -> f64 {
        self.lanes[0].loaded.elapsed().as_secs_f64()
    }

    /// Går till biten där `time` ligger, i 90 kHz.
    pub fn seek(&mut self, client: &mut Client, time: i64) {
        if self.open.take().is_some() {
            client.close(); // Resten av den gamla biten vill vi inte ha.
        }
        let mut time = time;
        if let Some((from, to)) = self.window() {
            // Efter en lång paus är listan gammal. Går det inte att hämta en ny
            // får bitarna visa om de finns kvar.
            for at in 0..self.lanes.len() {
                if self.lanes[at].loaded.elapsed().as_secs_f64() > self.lanes[at].target() {
                    let _ = self.load(client, at);
                }
            }
            let (from, to) = self.window().unwrap_or((from, to));
            time = time.clamp(from, to);
        }
        let main = &self.lanes[0];
        let number = main.number_at(time as f64 / 90_000.0 - main.begins);
        self.start_from(number);
    }

    pub fn read(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Chunk, Error> {
        loop {
            let ready = !self.say.is_empty() || self.open.is_some();
            let number = self.lanes[self.at].number;
            if ready && self.told != number {
                self.told = number;
                return Ok(Chunk::Lane(number));
            }
            if !self.say.is_empty() {
                return Ok(self.say.remove(0));
            }
            if self.open.is_none() {
                match self.advance(client)? {
                    Next::End => return Ok(Chunk::End),
                    Next::Wait => return Ok(Chunk::Nothing),
                    Next::Go => continue,
                }
            }
            let init = &mut self.lane().init;
            if !init.is_empty() {
                let count = out.len().min(init.len());
                out[..count].copy_from_slice(&init[..count]);
                init.drain(..count);
                self.heading = true;
                return Ok(Chunk::Data(count));
            }
            match self.data(client, out) {
                Ok(None) => {}
                Ok(Some(0)) => {
                    self.measure(client);
                    self.open = None;
                    self.lane().step();
                    self.say.push(Chunk::Segment);
                }
                Ok(Some(count)) => {
                    self.heading = false;
                    let lane = self.lane();
                    lane.given += count as u64;
                    (lane.worked, lane.gone) = (true, 0);
                    lane.calm();
                    (self.begun, self.fresh) = (true, false);
                    if std::mem::take(&mut self.failing) || self.backoff.failures() > 0 {
                        client.tell(None);
                        // Texten kan ha gett upp för att nätet var borta.
                        self.lanes.iter_mut().filter(|l| l.role == Role::Text).for_each(|l| l.failures = 0);
                    }
                    self.backoff.working(Instant::now());
                    return Ok(Chunk::Data(count));
                }
                Err(error) => self.failed(client, error)?,
            }
        }
    }

    /// Förbindelsen behövs till något annat. Biten hämtas om, från samma byte.
    pub(super) fn let_go(&mut self, client: &mut Client) {
        if self.open.take().is_some() {
            client.close();
        }
    }

    /// Den som ligger längst bak är på tur, och ljudet först när de är lika.
    fn choose_lane(&self) -> Option<usize> {
        // En bit som är påbörjad ska bli klar.
        if let Some(at) = self.lanes.iter().position(|l| l.given > 0) {
            return Some(at);
        }
        let main = &self.lanes[0];
        let sound = self.of(Role::Sound);
        let seen = || [Some(0), sound].into_iter().flatten();
        if let Some(at) = self.of(Role::Text) {
            let text = &self.lanes[at];
            let far = seen().map(|n| &self.lanes[n]).filter(|l| !l.done()).map(|l| l.position).fold(f64::MAX, f64::min);
            // Texten väntar aldrig på sin lista, den hämtas när det är dags.
            let ready = text.segment().is_some() || text.next < text.list.first || text.wait() == 0.0 && far < f64::MAX;
            let passed = main.breaks() - u64::from(main.segment().is_some_and(|s| s.discontinuity) && !main.crossed).min(main.breaks());
            if !text.done() && text.failures < LIST_TRIES && text.position <= far && ready && text.breaks() <= passed {
                return Some(at);
            }
        }
        let Some(at) = sound else { return (!main.done()).then_some(0) };
        let sound = &self.lanes[at];
        let may = |this: usize, other: usize| !self.lanes[this].done() && self.may_cross(this, other);
        match (may(0, at), may(at, 0)) {
            (false, false) => None,
            (true, false) => Some(0),
            (false, true) => Some(at),
            (true, true) => {
                let (late, early) = if sound.position <= main.position { (at, 0) } else { (0, at) };
                let (this, other) = (&self.lanes[late], &self.lanes[early]);
                // Hellre något ur den andra än att vänta på en lista, eller på en bit som saknas.
                let empty = this.next >= this.end() && this.wait() > 0.0 || this.rests() && !other.rests();
                let near = other.position < this.position + APART * this.target();
                Some(if empty && near && other.next < other.end() { early } else { late })
            }
        }
    }

    /// Ett avbrott gäller bild och ljud, men de kommer dit var för sig. Den som
    /// är först väntar på den andra, om den inte verkar sakna avbrottet.
    fn may_cross(&self, at: usize, other: usize) -> bool {
        let this = &self.lanes[at];
        let breaks = |l: &Lane| l.segment().is_some_and(|s| s.discontinuity) && !l.crossed;
        if !breaks(this) || this.part.is_some() {
            return true;
        }
        let other = &self.lanes[other];
        other.done() || breaks(other) && other.part.is_none() || other.position > this.position + APART * this.target()
    }

    /// Öppnar nästa bit.
    fn advance(&mut self, client: &mut Client) -> Result<Next, Error> {
        for role in [Role::Sound, Role::Text] {
            if let Some((number, now)) = self.wanted[usize::from(role == Role::Text)].take() {
                self.switch(client, role, number, now)?;
            }
        }
        let Some(at) = self.choose_lane() else {
            client.close();
            // En lista utan en enda bild som finns är borta, inte bara trasig.
            if let Some(error) = self.lack.take().filter(|_| !self.lanes[0].worked) {
                return Err(error);
            }
            client.tell(None);
            return Ok(Next::End);
        };
        self.at = at;
        let lane = &self.lanes[at];
        if lane.next < lane.list.first {
            // Vi stod still så länge att bitarna försvann.
            self.start_over();
        }
        let segment = self.lane().segment().cloned().filter(|_| at != 0 || self.quality.before.is_none());
        let Some(segment) = segment else {
            // Under tiden kan någon vilja spola eller byta ljud.
            let wait = self.lane().wait();
            if wait > 0.0 {
                client.cancel().sleep(NAP.min(Duration::from_secs_f64(wait)))?;
                return Ok(Next::Wait);
            }
            self.reload(client)?;
            return Ok(Next::Go);
        };
        if segment.gap {
            self.skip();
            return Ok(Next::Go);
        }
        if self.lane().rests() {
            if self.lane().wait() > 0.0 {
                client.cancel().sleep(NAP)?;
                return Ok(Next::Wait);
            }
            self.reload(client)?;
            let lane = self.lane();
            if lane.changed && lane.next + 1 < lane.end() {
                lane.again = None; // Nu finns det något efter den, så nu avgörs det.
            }
            return Ok(Next::Go);
        }
        if std::mem::take(&mut self.lane().prove) {
            self.reload(client)?;
            return Ok(Next::Go);
        }
        if let Err(error) = self.begin(client, segment) {
            self.failed(client, error)?;
        }
        Ok(Next::Go)
    }

    /// Från början av listan, eller nära slutet, med samma plats i tiden.
    fn start_over(&mut self) {
        if self.lane().role == Role::Text {
            let main = self.lanes[0].clone();
            return self.lane().follow(&main);
        }
        let position = self.lanes.iter().map(|l| l.position).fold(f64::MIN, f64::max);
        let lane = self.lane();
        lane.calm();
        let number = lane.beginning();
        lane.go(number, position);
        lane.begins = position - lane.start_of(number);
        self.say_skipped();
    }

    /// Biten hoppas över.
    fn skip(&mut self) {
        let lane = self.lane();
        let from = lane.position;
        lane.step();
        lane.hole = Some((from, lane.position));
        let (role, ended) = (lane.role, lane.list.ended);
        if role == Role::Text {
            return;
        }
        if ended && self.fresh {
            return self.say_place(); // Då börjar det i stället här.
        }
        // Finns det andra av bild och ljud kvar stannar tiden som den är, för annars
        // skiljer de sig åt efteråt.
        let alone = self.lanes.iter().filter(|l| l.role != Role::Text).count() < 2;
        if !ended || alone || self.is_known(from, self.lanes[self.at].position) {
            self.say_skipped();
        } else {
            self.say.push(Chunk::Segment);
        }
    }

    /// Saknas samma del också i den andra av bild och ljud?
    fn is_known(&self, from: f64, to: f64) -> bool {
        let others = self.lanes.iter().enumerate().filter(|(at, l)| *at != self.at && l.role != Role::Text);
        others.filter_map(|(_, l)| l.hole).any(|(a, b)| a < (from + to) / 2.0 && b > from)
    }

    /// Biten finns inte i en film, eller nekas: efter några försök går det vidare utan den.
    fn lack(&mut self, client: &mut Client, error: Error) -> Result<(), Error> {
        let lane = &self.lanes[self.at];
        let known = self.is_known(lane.position, lane.position + lane.segment().map_or(0.0, |s| s.duration));
        let absent = matches!(error.kind, Kind::Status { code: 404 | 410, .. });
        let (tries, most) = match self.lanes[self.at].gone {
            0 if absent => (TRIES, GONE),
            _ if absent => (0, GONE),
            _ if denied(&error) => (TRIES_NEXT, REFUSED),
            0 => (TRIES_REFUSED, REFUSED),
            _ => (TRIES_NEXT, REFUSED),
        };
        let lane = self.lane();
        if lane.tries < tries && !known {
            let wait = self.backoff.refused(&error);
            client.tell(Some(error));
            return client.cancel().sleep(wait);
        }
        lane.gone += 1;
        if lane.gone >= most {
            return Err(error);
        }
        if lane.gone == 1 {
            client.note(Note::Missing(error.clone()));
        }
        self.missing += 1;
        self.lack = Some(error);
        self.skip();
        Ok(())
    }

    /// Det som kommer hänger inte ihop med det förra.
    fn say_skipped(&mut self) {
        if self.begun && !self.say.contains(&Chunk::Skipped) {
            self.say.push(Chunk::Skipped);
        }
    }

    fn unlock(&mut self, client: &mut Client, lock: &Lock) -> Result<Secret, Error> {
        let url = self.lane().url.join(&lock.uri)?;
        let key = match self.keys.iter().find(|k| k.0 == url) {
            Some(known) => known.1,
            None => {
                // Nekar servern just nyckeln är det den som saknas, inte kanalen.
                let key = client.small(&url, 1 << 10, "nyckeln").map(|k| k.0);
                let key = key.map_err(|e| if matches!(e.kind, Kind::Status { code: 400..=410, .. }) { e.because(Some(Cause::Key)) } else { e })?;
                let key = key.try_into().map_err(|_| Error::from(Kind::Malformed("nyckeln")).because(Some(Cause::Key)).at(&url))?;
                self.keys.truncate(MOST_KEYS - 1);
                self.keys.insert(0, (url, key));
                key
            }
        };
        let iv = lock.iv.unwrap_or(u128::from(self.lane().next).to_be_bytes());
        Ok(Secret { key, iv })
    }

    /// Huvudet som bitarna behöver, hela på en gång.
    fn fetch_map(&mut self, client: &mut Client, map: &Map) -> Result<Vec<u8>, Error> {
        let cbc = map.lock.as_ref().filter(|l| !l.samples).map(|lock| self.unlock(client, lock)).transpose()?;
        let url = map.base.as_deref().unwrap_or(&self.lane().url).join(&map.uri)?;
        let (head, _) = ask(client, &url, map.range)?;
        let mut data = client.rest(&head, Vec::new(), MOST_MAP, "filhuvudet").map_err(|e| e.at(&url))?;
        if let Some(mut cbc) = cbc.map(|s| Cbc::new(&s.key, s.iv)) {
            if !data.len().is_multiple_of(16) {
                return Err(Error::from(Kind::Closed).at(&url));
            }
            cbc.decrypt(&mut data);
            data.truncate(data.len() - padding(&data).unwrap_or(0));
        }
        Ok(data)
    }

    fn begin(&mut self, client: &mut Client, segment: Segment) -> Result<(), Error> {
        if self.lane().map != segment.map {
            let init = segment.map.as_ref().map(|map| self.fetch_map(client, map)).transpose()?;
            // I fMP4 står höjden redan i huvudet.
            if let Some(init) = init.as_ref().filter(|_| self.must_look(client)) && self.is_turned_down(client, height::of(init, None)) {
                return Ok(());
            }
            // Nyckeln hämtas innan biten börjar, så att den inte behöver avbrytas.
            if let Some(init) = init.as_ref().filter(|_| segment.lock.is_none()) {
                let (found, needs) = crate::demux::mp4::crypt::of_head(init);
                client.vault.note(found);
                if client.vault.want(&needs) {
                    super::license::fetch(client)?;
                }
            }
            let lane = self.lane();
            (lane.init, lane.map) = (init.unwrap_or_default(), segment.map.clone());
        }
        let secret = segment.lock.as_ref().map(|lock| self.unlock(client, lock)).transpose()?;
        let samples = segment.lock.as_ref().is_some_and(|l| l.samples);
        let cbc = secret.filter(|_| !samples).map(|s| Cbc::new(&s.key, s.iv));
        let url = segment.base.as_deref().unwrap_or(&self.lane().url).join(&segment.uri)?;
        let started = Instant::now();
        ask(client, &url, segment.range)?;
        self.pass_missed(client);
        let look = self.must_look(client).then_some(height::LOOK);
        let lane = &self.lanes[self.at];
        let (first, text) = (self.begun && lane.given == 0, lane.role == Role::Text);
        let renew = self.at == 0 && first && std::mem::take(&mut self.quality.renew);
        // Den som ligger bakom bilden har sina avbrott för sig.
        let behind = self.lanes[self.at].part.is_some();
        if self.lanes[self.at].role == Role::Sound && self.lanes[self.at].given == 0 && self.lanes[self.at].catch_up(&self.parts) {
            self.say.push(Chunk::Behind(self.place().behind));
        }
        let lane = &self.lanes[self.at];
        if first && !text && !behind && (segment.discontinuity && !lane.crossed || renew) {
            self.say.push(Chunk::New);
            self.parts.push((lane.position, segment.discontinuity));
            // Den andra är framme vid samma avbrott, eller har redan passerat det.
            for lane in self.lanes.iter_mut().filter(|l| l.role != Role::Text && l.part.is_none()) {
                lane.crossed = lane.segment().is_some_and(|s| s.discontinuity);
            }
        }
        let lane = &mut self.lanes[self.at];
        if segment.shift.is_some() && lane.shift != segment.shift {
            lane.shift = segment.shift;
            self.say.extend(segment.shift.map(Chunk::Shift));
        }
        let secret = secret.filter(|_| samples);
        if lane.secret != secret {
            lane.secret = secret;
            self.say.push(Chunk::Key(secret));
        }
        self.quiet = Quiet::new(&client.options);
        self.open = Some(Open {
            segment,
            cbc,
            locked: Vec::new(),
            plain: Vec::new(),
            at: 0,
            ended: false,
            checked: false,
            skip: self.lanes[self.at].given,
            bytes: 0,
            busy: started.elapsed(),
            begun: started,
            last: Instant::now(),
            paused: false,
            look,
            secret,
        });
        Ok(())
    }

    /// Nästa bytes ur biten. Noll när den är slut.
    /// Inget när varianten visade sig vara för hög, och en annan ska hämtas.
    fn data(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Option<usize>, Error> {
        loop {
            let Some(open) = &mut self.open else { return Ok(Some(0)) };
            let ready = open.plain.len() - open.at;
            if ready > 0 && open.checked {
                let skip = open.skip.min(ready as u64) as usize;
                open.at += skip;
                open.skip -= skip as u64;
                let count = out.len().min(ready - skip);
                if count > 0 {
                    out[..count].copy_from_slice(&open.plain[open.at..open.at + count]);
                    open.at += count;
                    return Ok(Some(count));
                }
                continue;
            }
            // Några bytes räcker för att se vad det är.
            if !open.checked && (ready >= open.look.unwrap_or(8) || open.ended && (ready > 0 || open.look.is_some())) {
                if ready > 0 {
                    check(&open.plain, open.cbc.is_some(), open.segment.map.is_some(), self.lanes[self.at].role == Role::Text)?;
                }
                if open.look.is_some() {
                    let found = height::of(&open.plain, open.secret);
                    if found.is_none() && !open.ended && ready < height::MOST_LOOK {
                        open.look = Some(2 * ready);
                        continue;
                    }
                    open.look = None;
                    open.checked = true;
                    if self.is_turned_down(client, found) {
                        return Ok(None);
                    }
                    continue;
                }
                open.checked = true;
                continue;
            }
            if open.ended && open.look.is_none() {
                return Ok(Some(0));
            }
            if open.checked {
                open.plain.clear();
                open.at = 0;
            }
            let into = if open.cbc.is_some() { &mut open.locked } else { &mut open.plain };
            let old = into.len();
            into.resize(old + PART, 0);
            let started = Instant::now();
            open.paused |= started - open.last > Duration::from_millis(100);
            let result = self.quiet.read(client, &mut into[old..]);
            open.last = Instant::now();
            open.busy += open.last - started;
            into.truncate(old + *result.as_ref().unwrap_or(&0));
            let count = result?;
            open.bytes += count as u64;
            open.ended = count == 0;
            if let Some(cbc) = &mut open.cbc {
                if open.ended && !open.locked.len().is_multiple_of(16) {
                    return Err(Kind::Closed.into());
                }
                // Det sista blocket väntar, för där ligger utfyllnaden.
                let whole = open.locked.len() / 16 * 16;
                let whole = if open.ended { whole } else { whole.min(open.locked.len().saturating_sub(1) / 16 * 16) };
                cbc.decrypt(&mut open.locked[..whole]);
                open.plain.extend(open.locked.drain(..whole));
                if open.ended {
                    let fill = padding(&open.plain[open.at..]).unwrap_or(0);
                    open.plain.truncate(open.plain.len() - fill);
                }
            }
        }
    }

    /// Gick hämtningen långsammare än uppspelningen, två gånger i rad, tar vi
    /// en lättare variant. Har nätet räckt länge och väl provar vi en tyngre.
    fn measure(&mut self, client: &Client) {
        // Ljudet för sig är så litet att det inte säger något.
        if self.at != 0 || self.open.is_none() {
            return;
        }
        if let Some(height) = self.quality.heavy.take() && self.relieve(client, height) {
            return;
        }
        let Some(open) = &self.open else { return };
        let (busy, length, bytes) = (open.busy.as_secs_f64(), open.segment.duration, open.bytes as f64);
        // Tog läsaren paus kom data ändå. Räkna då med hela tiden, som är för lågt hellre än för högt.
        let took = if open.paused { (open.last - open.begun).as_secs_f64() } else { busy };
        let quality = &mut self.quality;
        // En server som skickar biten medan den blir till ligger nära 1.
        if length <= 0.0 || busy < 1.5 * length {
            quality.slow = 0;
            quality.rates.push(bytes * 8.0 / took.max(0.001));
            if quality.rates.len() > QUICK {
                quality.rates.remove(0);
            }
            // En liten bit hinner inte upp i fart, så den bästa av de senaste säger mest.
            quality.speed = Some(quality.rates.iter().copied().fold(0.0, f64::max));
            return self.climb(client);
        }
        quality.rates.clear();
        quality.speed = Some(bytes * 8.0 / busy);
        quality.slow += 1;
        if quality.slow < 2 {
            return;
        }
        let rate = bytes * 8.0 / busy;
        let now = self.variants.get(self.variant).map_or(0, |v| v.bandwidth);
        let lighter = |(at, v): &(usize, &Variant)| v.bandwidth > 0 && v.bandwidth < now && playable(&v.codecs) && self.heard(*at);
        let all = || self.variants.iter().enumerate().filter(lighter);
        let best = all().filter(|(_, v)| (v.bandwidth as f64) < 0.8 * rate).max_by_key(|(_, v)| rank(v));
        if let Some((at, _)) = best.or(all().min_by_key(|(_, v)| v.bandwidth)) {
            self.quality.falls[self.variant] += 1;
            self.change(client, at);
        }
    }

    pub fn lighten(&mut self, height: usize) {
        self.quality.heavy = Some(height);
    }

    /// Till något som datorn hinner avkoda. Falskt när inget är lättare. Antalet
    /// punkter kostar mest, så i första hand tas en mindre bild.
    fn relieve(&mut self, client: &Client, height: usize) -> bool {
        let Some(now) = self.variants.get(self.variant) else { return false };
        // Det som visas kan vara hämtat före det senaste bytet.
        let same = height.abs_diff(now.height as usize) <= 16;
        if !same && self.quality.changed.elapsed() < CALM.mul_f32(client.options.waits) {
            return false;
        }
        let all = || {
            let lighter = |(at, v): &(usize, &Variant)| {
                v.bandwidth > 0 && v.bandwidth < now.bandwidth && worth(v) >= worth(now) && self.heard(*at)
            };
            self.variants.iter().enumerate().filter(lighter)
        };
        let smaller = all().filter(|(_, v)| v.height > 0 && v.height < now.height).max_by_key(|(_, v)| rank(v));
        let Some((at, _)) = smaller.or(all().max_by_key(|(_, v)| rank(v))) else { return false };
        // En gång till får den prövas, sedan aldrig mer.
        self.quality.falls[self.variant] += FALLS - 1;
        self.change(client, at);
        true
    }

    /// Ljudet hämtas ur samma lista som förut. Det måste finnas någonstans.
    fn heard(&self, variant: usize) -> bool {
        let v = &self.variants[variant];
        let apart = |e: &Entry| !e.info.text && e.places.iter().any(|p| Some(&p.0) == v.audio.as_ref() && p.1.is_some());
        let inside = |e: &Entry| !e.info.text && e.places.iter().any(|p| Some(&p.0) == v.audio.as_ref() && p.1.is_none());
        self.of(Role::Sound).is_some() || !self.entries.iter().any(apart) || self.entries.iter().any(inside)
    }

    /// Ett steg upp i kvalitet, om nätet har räckt med god marginal.
    fn climb(&mut self, client: &Client) {
        let Some(now) = self.variants.get(self.variant).filter(|_| !client.options.only_sound) else { return };
        let better = |(at, v): &(usize, &Variant)| {
            rank(v) > rank(now) && !is_over(&client.options, v) && worth(v) >= worth(now) && self.heard(*at)
        };
        let Some((at, next)) = self.variants.iter().enumerate().filter(better).min_by_key(|(_, v)| rank(v)) else { return };
        let quality = &self.quality;
        let falls = quality.falls[at];
        let calm = CALM.mul_f32(client.options.waits) * (1 << falls.min(FALLS));
        let enough = quality.rates.len() == QUICK && quality.rates.iter().all(|r| *r > MARGIN * next.bandwidth as f64);
        if enough && falls < FALLS && quality.changed.elapsed() >= calm {
            self.change(client, at);
        }
    }

    /// Nästa bit av bilden hämtas ur en annan variant.
    fn change(&mut self, client: &Client, to: usize) {
        let (old, new) = (&self.variants[self.variant], &self.variants[to]);
        client.note(Note::Quality { rate: new.bandwidth, height: new.height, better: rank(new) > rank(old) });
        self.quality.before = Some(self.variant);
        self.variant = to;
        (self.quality.slow, self.quality.renew, self.quality.changed) = (0, true, Instant::now());
        self.quality.rates.clear();
        // Listan hämtas om. Resten av den gamla vill vi inte ha.
        self.lanes[0].hurry = true;
    }

    /// Hämtar listan, som kan ha något nytt nu.
    fn reload(&mut self, client: &mut Client) -> Result<(), Error> {
        let before = self.quality.before.filter(|_| self.at == 0);
        match self.load(client, self.at) {
            Ok(()) => {
                let lane = self.lane();
                (lane.failures, lane.hurry, lane.proven) = (0, false, true);
                self.stale += usize::from(!self.begun && !self.lanes[self.at].changed);
                if self.stale >= STALE && let Some(error) = self.refused.take() {
                    return Err(error); // Bitarna som finns gick inte att hämta, och det kommer inga fler.
                }
                self.after_load();
                Ok(())
            }
            Err(error) if self.lane().role == Role::Text && !error.is_cancelled() => {
                client.close();
                let lane = self.lane();
                (lane.failures, lane.loaded) = (lane.failures + 1, Instant::now());
                Ok(())
            }
            Err(error) if before.is_some() && !error.is_cancelled() => {
                // Den nya varianten finns inte: tillbaka, och prova den aldrig mer.
                client.close();
                self.quality.falls[self.variant] = FALLS;
                self.variant = before.unwrap_or(0);
                (self.quality.before, self.quality.renew, self.lanes[0].hurry) = (None, false, true);
                Ok(())
            }
            Err(error) => self.list_failed(client, error),
        }
    }

    fn after_load(&mut self) {
        // Högre nummer än vi har sett är nytt. Lägre är en server som har
        // börjat om, eller en som bara ligger lite efter.
        let lane = self.lane();
        if lane.end() >= lane.next {
            lane.behind = 0;
            return;
        }
        lane.behind += 1;
        if lane.next - lane.end() > 3 || lane.behind > 3 {
            lane.behind = 0;
            self.start_over();
        }
    }

    fn list_failed(&mut self, client: &mut Client, error: Error) -> Result<(), Error> {
        if client.gives_up(&error) || !self.begun && self.backoff.failures() + 1 >= GIVE_UP {
            return Err(error);
        }
        client.close();
        self.lane().failures += 1;
        let wait = self.backoff.refused(&error);
        if !self.begun && self.backoff.is_enough(&error, GIVE_UP) {
            return Err(error);
        }
        client.tell(Some(error));
        client.cancel().sleep(wait)?;
        if self.lane().failures.is_multiple_of(LIST_TRIES) {
            // Adresserna inuti kan ha gått ut. Börja om från den vi fick.
            let again = client.small(&self.origin.clone(), playlist::MAX, "spellistan");
            match again.and_then(|(text, url)| self.enter(client, url, &text)) {
                Err(e) if e.is_cancelled() => return Err(e),
                Err(_) => {}
                Ok(()) => {
                    for at in 0..self.lanes.len() {
                        self.at = at;
                        self.lane().changed = true;
                        self.after_load();
                    }
                }
            }
            self.at = self.at.min(self.lanes.len() - 1);
        }
        Ok(())
    }

    /// En bit gick inte att hämta. Den provas igen från samma byte.
    fn failed(&mut self, client: &mut Client, error: Error) -> Result<(), Error> {
        client.close();
        self.open = None;
        self.lane().tries += 1;
        if self.lane().role == Role::Text && !error.is_cancelled() {
            // Bild och ljud får inte vänta på en text som inte går att hämta.
            if self.lane().tries >= TRIES || error.is_final() {
                self.lane().failures += 1;
                self.lane().step();
            }
            return Ok(());
        }
        // Ett upptaget konto och en nyckel som nekas gäller alla bitar.
        let gone = matches!(error.kind, Kind::Status { .. }) && !matches!(error.cause(), Cause::Key | Cause::Full);
        if gone && self.lane().list.ended && !client.gives_up(&error) {
            return self.lack(client, error);
        }
        let hopeless = matches!(error.kind, Kind::Cancelled | Kind::Unsupported(_) | Kind::Locked(_) | Kind::Address(_) | Kind::Tls(_));
        let may_give_up = self.lane().list.ended || !self.begun;
        if hopeless || client.gives_up(&error) || may_give_up && self.backoff.failures() + 1 >= GIVE_UP {
            return Err(error);
        }
        self.refused = Some(error.clone()).filter(|_| !self.begun);
        if !self.lane().list.ended {
            self.lack_live(client, error);
            return Ok(());
        }
        let wait = self.backoff.refused(&error);
        client.tell(Some(error));
        client.cancel().sleep(wait)
    }

    /// En bit i en sändning gick inte att hämta. Finns det bitar efter den kan den vara borta,
    /// och då provas de när den har fått sin tid eller när spelaren snart inte har mer. Först när
    /// en av dem kommer hoppas de före över. Finns det inga kostar det inget att vänta: biten är
    /// kanske bara sen, och svarar servern nej på allt är det servern det är fel på.
    fn lack_live(&mut self, client: &mut Client, error: Error) {
        let now = Instant::now();
        let left = if self.fresh { Some(0.0) } else { self.supply.left(now) };
        let answered = matches!(error.kind, Kind::Status { .. });
        let absent = matches!(error.kind, Kind::Status { code: 404 | 410, .. });
        let gone = matches!(error.kind, Kind::Status { code: 410, .. });
        let lane = &self.lanes[self.at];
        let known = self.is_known(lane.position, lane.position + lane.segment().map_or(0.0, |s| s.duration));
        let scale = f64::from(client.options.waits);
        let lane = self.lane();
        let took = now.duration_since(*lane.troubled.get_or_insert(now)).as_secs_f64();
        let most = scale * if absent { (LATE * lane.target()).min(LATEST) } else { REFUSED_FOR };
        let proven = std::mem::take(&mut lane.proven);
        // Dör förbindelsen säger det inget om biten, om inte listan går att hämta.
        let sure = match lane.tries {
            _ if absent => true,
            tries if answered => tries >= 2 || lane.missed.is_some(),
            tries => tries >= TRIES && proven,
        };
        let over = known || gone || lane.missed.is_some() || took >= most || left.is_some_and(|left| left < NEED);
        client.tell(Some(error.clone()));
        if sure && over && lane.next + 1 < lane.end() {
            let first = *lane.missed.get_or_insert(lane.next);
            let started = lane.given > 0;
            lane.step();
            if started || lane.next - first >= FORWARD {
                self.pass_missed(client);
                self.lane().troubled = Some(now);
            }
            self.failing = true;
            return;
        }
        self.failing = true;
        let mut wait = self.backoff.refused(&error);
        if absent {
            wait = wait.max(SOON.mul_f64(scale));
        }
        let told = matches!(error.kind, Kind::Status { retry_after: Some(_), .. }) || error.cause() == Cause::Login;
        match left {
            Some(left) if left > NEED && !told => wait = wait.min(Duration::from_secs_f64(left - NEED)),
            // Nu står bilden still, eller gör det strax. Då ska det märkas fort att biten finns igen.
            Some(_) if !told && !denied(&error) && error.cause() != Cause::Full && took < EAGER * scale => wait = wait.min(SOON.mul_f64(scale)),
            _ => {}
        }
        let lane = self.lane();
        if let Some(first) = lane.missed.take() {
            // Inget av det efter den fanns heller.
            let first = first.max(lane.list.first);
            lane.go(first, lane.begins + lane.start_of(first));
        }
        (lane.again, lane.prove) = (Some(now + wait), !absent);
    }

    /// Bitarna före den på tur var borta, för den här finns.
    fn pass_missed(&mut self, client: &Client) {
        let lane = self.lane();
        let Some(first) = lane.missed.take() else { return };
        lane.hole = Some((lane.begins + lane.start_of(first), lane.position));
        if let Some(error) = client.trouble().lock().ok().and_then(|t| t.clone()) {
            client.note(Note::Missing(error));
        }
        if self.fresh { self.say_place() } else { self.say_skipped() }
    }
}

/// Mer än användaren vill ha.
fn is_over(options: &super::http::Options, v: &Variant) -> bool {
    options.max_bitrate.is_some_and(|most| v.bandwidth > most) || options.max_height.is_some_and(|most| v.height > most)
}

/// Frågar efter en fil, eller precis en del av den.
pub(super) fn ask(client: &mut Client, url: &Url, range: Option<(u64, u64)>) -> Result<(Head, Url), Error> {
    let (head, found) = client.get(url, range.map(|(from, to)| (from, Some(to))))?;
    if let Some((from, to)) = range {
        let right = head.status == 206 && head.range.is_some_and(|r| r.0 == from) && head.length.is_none_or(|l| l == to - from);
        if !right {
            client.close();
            return Err(Error::from(Kind::Unsupported("servern ger inte delar av filer")).at(url));
        }
    }
    Ok((head, found))
}

/// Är det här TS eller MP4? Annat ska sägas, i stället för att bli tyst.
fn check(data: &[u8], locked: bool, headed: bool, text: bool) -> Result<(), Error> {
    let kind = match data {
        [0x47, ..] => return Ok(()),
        [_, _, _, _, b'f', b't', b'y', b'p', ..] | [_, _, _, _, b'm', b'o', b'o', b'v', ..] => return Ok(()),
        _ if mp4::looks_like(data) && headed => return Ok(()),
        _ if mp4::looks_like(data) => Kind::Malformed("fMP4 utan filhuvud"),
        _ if bare::looks_like(data) || data.starts_with(b"WEBVTT") || data.starts_with(b"\xef\xbb\xbfWEBVTT") => return Ok(()),
        _ if text && (ttml::looks_like(data) || ttml::is_unsure(data)) => return Ok(()),
        _ if locked => return Err(Error::from(Kind::Malformed("nyckeln passar inte")).because(Some(Cause::Key))),
        [b'<' | b'{', ..] => Kind::NotMedia,
        // Skräp i början kan läsaren hoppa över.
        _ => return Ok(()),
    };
    Err(kind.into())
}
