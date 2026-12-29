//! Känner kanalen på pulsen: hur jämnt data kommer, hur stor reserv som
//! behövs för att den inte ska hacka, och vad som har hänt.
use super::unplayable::Role;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use crate::audio::passthrough::Kind;
use crate::video::card::{Route, trial::{Outcome, Verdict}};

/// Så ojämnt kommer allt, för att ljud och bild ligger i klumpar.
const USUAL: f64 = 0.15;
/// Kommer tiden inte ikapp så här länge är den förlorad, inte försenad.
const LOST: Duration = Duration::from_secs(10);
/// Ett längre steg i strömmen än så är ett hål, om det inte gick lika lång tid.
const STEP: f64 = 1.5;
const REMEMBER: Duration = Duration::from_secs(300);
const RECENT: Duration = Duration::from_secs(180);
const LEAST: f64 = 0.2;
/// Så tätt är gång på gång, och så mycket väntar vi då in som mest.
const CLOSE: Duration = Duration::from_secs(60);
const MOST_REFILL: f64 = 6.0;
const MOST: f64 = 4.0;
/// Så mycket hinner farten bygga på reserven, i sekunder per sekund.
const EARN: f64 = 0.03;
/// Så många sekunders lugn före en försening gör den till en engångshändelse.
const ONCE: f64 = 5.0;
/// Så långa delar jämförs för att se om data kommer för långsamt.
const WINDOW: Duration = Duration::from_secs(3);
const EVENTS: usize = 200;

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    Opened,
    /// Det här vet vi om kanalen sedan förra gången.
    Recalled(super::memory::Memory),
    FirstPicture(Duration),
    /// Någon hoppade hit, i sekunder, och så lång tid tog det till första bilden. Av den
    /// väntade vi så länge på servern, och så många hopp före det här hann inte visa något.
    Jumped { to: f64, took: Duration, server: Duration, unseen: usize },
    /// Data tog slut.
    Stalled,
    /// Det gick vidare efter så lång tid, med så många sekunder i reserv.
    Resumed { after: Duration, reserve: f64 },
    Reconnected,
    /// Data kommer så här många sekunder ojämnt.
    Uneven(f64),
    /// Så många sekunder efter sändningen lägger vi oss, för att slippa stopp.
    Distance(f64),
    /// Data kommer långsammare än den spelas, och det tar snart slut.
    TooSlow,
    /// Förrådet sjönk: från och till så många sekunder, på hur lång tid, och
    /// hur länge det var helt tyst som längst.
    Shrunk { from: f64, to: f64, over: Duration, silent: f64 },
    /// Det gick inte, men nätet försöker igen. Bara protokoll, dator och varför.
    Again(String),
    /// En bit av en film finns inte på servern, och hoppas över.
    Missing(String),
    /// Tyst för länge, så vi kopplar om, med så många sekunder kvar att spela.
    Quiet { silent: f64, left: Option<f64> },
    /// Annan kvalitet: bitar per sekund, höjd (0 när den är okänd), och om det är bättre.
    Quality { rate: u64, height: u32, better: bool },
    /// Ljudet från en egen adress gick inte att hämta, så bilden går själv.
    Apart(String),
    /// Det går inte att spara på disken för spolning, så det sparas mindre.
    Disk(String),
    /// Grafikkortet hinner inte med den noga ritningen, eller ska prova den igen.
    Drawn { simply: bool },
    /// Vem som avkodar bilden, och varför.
    Decoder(Route),
    /// Grafikkortet provas på det som spelas, eller hur det gick.
    Trial(Option<Outcome>),
    Failed(String),
    /// En inspelning tog slut, med så många bytes, och varför om det var ett fel.
    Recorded { bytes: u64, seconds: f64, error: Option<String> },
    /// Ljudkortet blev utan ljud så många gånger sedan sist, så länge tillsammans.
    /// Då fanns så många sekunder färdigt ljud, och så många i strömmen.
    Silent { times: usize, length: Duration, ready: f64, stored: f64, margin: f64 },
    /// Ett spår i ett format vi inte kan, med formatets eget namn eller nummer.
    Unplayable { role: Role, format: String },
    /// Nästa låt, film eller kanal började av sig själv.
    Next,
    /// Ljudet skickas orört till förstärkaren, eller varför det inte gör det längre.
    Passthrough { kind: Kind, why: Option<String> },
    /// Strömmen har ingen bild, inte ens en vi inte kan visa.
    OnlySound,
}

impl std::fmt::Display for Event {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Self::Opened => write!(f, "öppnar"),
            Self::Recalled(memory) => {
                write!(f, "minns kanalen: behöver {:.1} s i reserv", memory.reserve)?;
                memory.speed.map_or(Ok(()), |speed| write!(f, ", nätet klarade {:.1} Mbit/s", speed as f64 / 1e6))?;
                if memory.quiet > 0.0 {
                    write!(f, ", servern kan vara tyst i {:.1} s", memory.quiet)?;
                }
                if memory.behind > 0.0 { write!(f, ", ligger {:.1} s efter", memory.behind) } else { Ok(()) }
            }
            Self::FirstPicture(time) => write!(f, "första bilden efter {} ms", time.as_millis()),
            Self::Jumped { to, took, server, unseen } => {
                let (at, took, server) = (*to as u64, took.as_secs_f64(), server.as_secs_f64());
                write!(f, "hopp till {}:{:02}:{:02}: första bilden efter {took:.2} s", at / 3600, at / 60 % 60, at % 60)?;
                write!(f, ", varav {server:.2} s väntan på servern och {:.2} s läsning", (took - server).max(0.0))?;
                match unseen {
                    0 => Ok(()),
                    1 => write!(f, ". Ett hopp före det hann inte visa något"),
                    more => write!(f, ". {more} hopp före det hann inte visa något"),
                }
            }
            Self::Stalled => write!(f, "data tog slut, väntar"),
            Self::Resumed { after, reserve } => {
                write!(f, "går vidare efter {:.1} s, reserv {reserve:.1} s", after.as_secs_f64())
            }
            Self::Reconnected => write!(f, "förbindelsen bröts och är tillbaka"),
            Self::Drawn { simply: true } => write!(f, "grafikkortet hinner inte rita alla bilder, så bilden förstoras enklare"),
            Self::Drawn { simply: false } => write!(f, "bilden ritas på det noga sättet igen"),
            Self::Uneven(time) => write!(f, "data kommer ojämnt, upp till {time:.1} s sent"),
            Self::Distance(time) => write!(f, "lägger sig sakta {time:.1} s efter sändningen, för att slippa stopp"),
            Self::TooSlow => write!(f, "data kommer långsammare än den spelas"),
            Self::Shrunk { from, to, over, silent } => {
                write!(f, "förrådet sjönk från {from:.1} till {to:.1} s på {:.1} s: ", over.as_secs_f64())?;
                if *silent > (from - to) * 0.6 { write!(f, "inget kom på {silent:.1} s") } else { write!(f, "data kom för långsamt") }
            }
            Self::Quiet { silent, left } => {
                write!(f, "tyst i {silent:.1} s, så vi kopplar om")?;
                left.map_or(Ok(()), |left| write!(f, " med {left:.1} s kvar"))
            }
            Self::Again(why) => write!(f, "försöker igen: {why}"),
            Self::Quality { rate, height, better } => {
                let (way, why) = if *better { ("bättre", "nätet räcker till mer") } else { ("lägre", "nätet hinner inte med") };
                write!(f, "{way} kvalitet, {:.1} Mbit/s", *rate as f64 / 1e6)?;
                if *height > 0 {
                    write!(f, " och {height} rader")?;
                }
                write!(f, ": {why}")
            }
            Self::Recorded { bytes, seconds, error } => {
                write!(f, "inspelningen är klar: {:.1} MB, {seconds:.0} s", *bytes as f64 / 1e6)?;
                error.as_ref().map_or(Ok(()), |error| write!(f, ", men den tog slut i förtid: {error}"))
            }
            Self::Missing(why) => write!(f, "en del saknas på servern och hoppas över: {why}"),
            Self::Apart(why) => write!(f, "ljudet från en egen adress går inte att hämta: {why}"),
            Self::Disk(why) => write!(f, "det går inte att spara på disken för spolning: {why}"),
            Self::Decoder(route) => route.fmt(f),
            Self::Trial(None) => write!(f, "provar grafikkortet i bakgrunden"),
            Self::Trial(Some(o)) => {
                let how = match o.verdict {
                    Verdict::Good => "klarar det",
                    Verdict::Slow => "för långsamt",
                    Verdict::Wrong => "fel bild",
                    Verdict::Unsupported => "stöds inte",
                    Verdict::NoCard => "inget kort",
                    Verdict::NotNow => "blev inte av",
                    Verdict::Silent => "svarar inte",
                };
                write!(f, "provet av grafikkortet: {how}")?;
                if !o.why.is_empty() {
                    write!(f, ", {}", o.why)?;
                }
                if o.compared > 0 {
                    write!(f, ". {} bilder jämförda, {:.1} ms för en bild", o.compared, o.time)?;
                }
                if o.name.is_empty() { Ok(()) } else { write!(f, " ({}, {})", o.name, o.driver) }
            }
            Self::Failed(why) => write!(f, "ger upp: {why}"),
            Self::Silent { times, length, ready, stored, margin } => {
                write!(f, "ljudkortet blev utan ljud")?;
                if *times > 1 {
                    write!(f, " {times} gånger")?;
                }
                write!(f, " i {} ms, med {ready:.2} s färdigt ljud och {stored:.1} s i förråd", length.as_millis())?;
                write!(f, ". Marginalen är nu {:.0} ms", margin * 1000.0)
            }
            Self::Unplayable { role, format } => {
                let what = match role {
                    Role::Picture => "kan inte spela bilden",
                    Role::Sound => "kan inte spela ett ljud",
                    Role::Text => "kan inte visa en undertext",
                    Role::Data => "hoppar över data",
                    Role::Unknown => "kan inte spela ett okänt spår",
                };
                write!(f, "{what}: format {format}")
            }
            Self::Next => write!(f, "nästa börjar"),
            Self::Passthrough { kind, why: None } => write!(f, "skickar {kind} orört till ljudutgången"),
            Self::Passthrough { kind, why: Some(why) } => write!(f, "skickar inte {kind} orört: {why}"),
            Self::OnlySound => write!(f, "strömmen har bara ljud"),
        }
    }
}

/// Gemensamt, så att den som läser kan fortsätta även efter stopp.
static NUMBER: AtomicU64 = AtomicU64::new(1);

pub(crate) fn number() -> u64 {
    NUMBER.fetch_add(1, Ordering::Relaxed)
}

/// Händelserna, med nummer som bara växer. Finns kvar vid kanalbyte.
#[derive(Debug, Default)]
pub struct Journal {
    events: VecDeque<(u64, Duration, Event)>,
    opened: Option<Instant>,
}

impl Journal {
    pub fn open(&mut self, now: Instant) {
        self.opened = Some(now);
        self.add(Event::Opened, now);
    }

    pub fn add(&mut self, event: Event, now: Instant) {
        let number = number();
        let since = self.opened.map_or(Duration::ZERO, |opened| now.saturating_duration_since(opened));
        self.events.push_back((number, since, event));
        if self.events.len() > EVENTS {
            self.events.pop_front();
        }
    }

    /// Den första händelsen efter nummer `after`, och när efter öppningen.
    pub fn next(&self, after: u64) -> Option<&(u64, Duration, Event)> {
        self.events.iter().find(|e| e.0 > after)
    }
}

/// Data ligger efter: sedan när, som mest, och som minst på slutet.
#[derive(Debug)]
struct Late {
    since: Instant,
    most: f64,
    least: f64,
    /// Så lite fanns som minst under tiden.
    low: f64,
    /// Så sent var det när det började komma igen.
    first: f64,
    /// Det kommer fortare än det spelas, så det tas igen.
    catching: bool,
}

/// Finns det mer än så märks inget, hur ojämnt data än kommer.
const NEAR: f64 = 1.0;

/// Finns mer än så, och en bra bit mer än kanalen behöver, är det inget att
/// berätta att förrådet sjunker. Det gör det hela tiden i en vanlig kanal.
const PLENTY: f64 = 3.0;

/// Så länge väntar vi för att se om det som är försenat kommer på en gång.
pub const SETTLE: Duration = Duration::from_millis(50);

/// En försening som togs igen, och hur länge det hade varit lugnt före den.
#[derive(Debug, Clone, Copy)]
struct Delay {
    at: Instant,
    time: f64,
    calm: f64,
}

#[derive(Debug, Default)]
pub struct Pulse {
    begun: Option<Instant>,
    /// Det längsta som har kommit, i sekunder.
    media: Option<f64>,
    /// Klockan minus strömmens tid, när data kommer som tidigast.
    early: f64,
    late: Option<Late>,
    delays: VecDeque<Delay>,
    stalls: VecDeque<Instant>,
    /// Så sent som minst i de senaste fönstren, det nyaste sist.
    lows: VecDeque<f64>,
    window: Option<(Instant, f64)>,
    /// Så många sekunder per sekund kommer data för långsamt.
    losing: f64,
    /// När tid har gått förlorad.
    losses: VecDeque<Instant>,
    /// Hur långt före det som spelades servern var, tills något gick sönder.
    given: Option<f64>,
    broken: bool,
    /// Förrådet som mest, när det var, och hur länge det sedan har varit tyst.
    top: Option<(Instant, f64)>,
    silent: f64,
    came: Option<Instant>,
    /// När vi senast sade att det sjönk, och till vad.
    sank: Option<(Instant, f64)>,
    told: f64,
    told_slow: bool,
    /// Så mycket har funnits som mest.
    most_here: f64,
}

impl Pulse {
    /// Så många sekunder av sändningen kommer aldrig. Det är inte försenat, så det säger inget om nätet.
    pub fn missing(&mut self, seconds: f64) {
        self.media = self.media.map(|media| media + seconds);
        // Kom ljudet efter stycket före bilden har det redan sett försenat ut.
        if let Some(late) = &mut self.late {
            late.most -= seconds;
            late.first -= seconds;
            late.least -= seconds;
        }
    }

    /// Strömmen räcker nu till `media`, och alldeles innan fanns `here` sekunder
    /// i förråd. Ger det som är värt att berätta.
    pub fn arrived(&mut self, media: f64, here: Option<f64>, now: Instant) -> Option<Event> {
        let wall = now.saturating_duration_since(*self.begun.get_or_insert(now)).as_secs_f64();
        let Some(last) = self.media else {
            (self.media, self.early, self.late) = (Some(media), wall - media, None);
            return None;
        };
        if media <= last && last - media <= STEP {
            return None; // Bilderna kommer inte i ordning.
        }
        self.media = Some(media);
        let after = wall - media - self.early;
        if media < last || media - last > STEP && after < -USUAL {
            (self.early, self.late, self.window, self.losing) = (wall - media, None, None, 0.0);
            self.lows.clear();
            return None;
        }
        // Så sent var det alldeles innan, även om allt sedan kom på en gång.
        let before = wall - last - self.early;
        let behind = after.max(0.0);
        self.early += after.min(0.0);
        let window = self.window.get_or_insert((now, behind));
        window.1 = window.1.min(behind);
        if now.saturating_duration_since(window.0) >= WINDOW {
            self.lows.push_back(window.1);
            self.lows.drain(..self.lows.len().saturating_sub(3));
            self.losing = self.trend();
            self.window = None;
        }
        if before <= USUAL && self.late.is_none() {
            return None;
        }
        let late = self.late.get_or_insert(Late { since: now, most: before, least: f64::MAX, low: f64::MAX, first: behind, catching: false });
        let age = now.saturating_duration_since(late.since);
        late.catching = late.first - behind > age.max(SETTLE).as_secs_f64();
        late.most = late.most.max(before);
        late.low = late.low.min(here.unwrap_or(f64::MAX));
        if behind <= USUAL.max(late.most * 0.2) {
            let (most, low) = (late.most, late.low);
            self.late = None;
            return self.delay(most, now).filter(|_| low < NEAR).inspect(|_| self.told = most);
        }
        if age > LOST / 2 {
            late.least = late.least.min(behind);
        }
        if age > LOST {
            self.early += late.least;
            self.lows.iter_mut().for_each(|low| *low -= late.least);
            self.late = None;
            self.losses.push_back(now);
            self.losses.retain(|t| now.saturating_duration_since(*t) < Duration::from_secs(60));
        }
        None
    }

    /// Så länge var det lugnt före en försening som slutade `now`. Mycket
    /// mindre förseningar räknas inte.
    fn calm(&self, time: f64, now: Instant) -> f64 {
        let last = self.delays.iter().rev().find(|d| d.time > time / 2.0).map(|d| d.at).or(self.begun);
        last.map_or(0.0, |last| (now.saturating_duration_since(last).as_secs_f64() - time).max(0.0))
    }

    /// Kommer data för långsamt, när så många sekunder finns kvar? Att en server
    /// ger ett försprång och sedan låter det krympa är inget fel, så det ska
    /// både krympa länge och vara nästan slut.
    pub fn too_slow(&mut self, here: f64, now: Instant) -> Option<Event> {
        let most = &mut self.most_here;
        *most = most.max(here);
        let shrinks = here < *most - 0.3 && here < self.reserve().max(0.5);
        let lately = self.losses.back().is_some_and(|t| now.saturating_duration_since(*t) < LOST * 2);
        if self.told_slow || self.losses.len() < 3 || !lately || !shrinks && self.stalls.is_empty() {
            return None;
        }
        self.told_slow = true;
        Some(Event::TooSlow)
    }

    fn delay(&mut self, time: f64, now: Instant) -> Option<Event> {
        let calm = self.calm(time, now);
        self.delays.push_back(Delay { at: now, time, calm });
        self.delays.retain(|d| now.saturating_duration_since(d.at) < REMEMBER);
        let most = self.delays.iter().map(|d| d.time).fold(0.0, f64::max);
        // Inte varje gång, bara när det blir märkbart sämre.
        (most > 0.5 && most > self.told * 1.5).then_some(Event::Uneven(most))
    }

    /// Så långt efter det som kan ha kommit är `position`, i sekunder. Till
    /// skillnad från det som finns just nu hoppar det inte när data gör det.
    pub fn lead(&mut self, position: f64, now: Instant) -> Option<f64> {
        self.media?;
        let lead = now.saturating_duration_since(self.begun?).as_secs_f64() - self.early - position;
        if !self.broken {
            self.given = Some(self.given.map_or(lead, |given| given.max(lead)));
        }
        Some(lead)
    }

    /// Det som finns nu är `here` sekunder. Säger till när förrådet har
    /// sjunkit mycket, och varför. Bara för det som kommer i ett stycke.
    pub fn stock(&mut self, here: f64, now: Instant) -> Option<Event> {
        self.silent = self.silent.max(self.came.map_or(0.0, |came| now.saturating_duration_since(came).as_secs_f64()));
        let (since, top) = *self.top.get_or_insert((now, here));
        if here >= top {
            (self.top, self.silent) = (Some((now, here)), 0.0);
        } else if top - here >= (top / 3.0).max(2.0) && here < PLENTY.max(self.reserve() * 1.5) {
            let event = Event::Shrunk { from: top, to: here, over: now.saturating_duration_since(since), silent: self.silent };
            (self.top, self.silent) = (Some((now, here)), 0.0);
            // Samma sak om och om igen sägs en gång i minuten.
            let known = self.sank.is_some_and(|(at, to)| here > to - 0.5 && now.saturating_duration_since(at) < Duration::from_secs(60));
            if !known {
                self.sank = Some((now, here));
                return Some(event);
            }
        }
        None
    }

    /// Data kom nu.
    pub fn came(&mut self, now: Instant) {
        self.came = Some(now);
    }

    /// Vi stannade, gick långsammare eller tappade förbindelsen. Det vi ligger
    /// efter sedan dess är inget som servern gav, så det ska tas igen.
    pub fn broken(&mut self) {
        self.broken = true;
    }

    /// Så många sekunder per sekund kommer data för långsamt, när det gör det
    /// hela tiden. Det går att se långt innan det tar slut.
    pub fn losing(&self) -> f64 {
        self.losing
    }

    fn trend(&self) -> f64 {
        let [a, b, c] = self.lows.iter().copied().collect::<Vec<_>>()[..] else { return self.losing };
        let (one, two) = (b - a, c - b);
        if one.min(two) > 0.015 && one.max(two) < 2.0 * one.min(two) {
            return (c - a) / (2.0 * WINDOW.as_secs_f64());
        }
        // Ett enda konstigt fönster säger inget om resten.
        if self.losing > 0.0 && (c - a) / (2.0 * WINDOW.as_secs_f64()) > self.losing / 2.0 { self.losing } else { 0.0 }
    }

    /// Så mycket gav servern från början.
    pub fn given(&self) -> f64 {
        self.given.unwrap_or(0.0)
    }

    /// Det som en tidigare gång har visat att kanalen behöver.
    pub fn remember(&mut self, reserve: f64, now: Instant) {
        let delay = reserve.clamp(0.0, MOST) / 1.2;
        if delay > USUAL {
            self.delays.push_back(Delay { at: now, time: delay, calm: 0.0 });
            self.told = delay;
        }
    }

    /// Något annat än nätet styrde takten, eller så börjar en ny förbindelse.
    pub fn restart(&mut self) {
        (self.media, self.late, self.window, self.losing) = (None, None, None, 0.0);
        self.lows.clear();
        (self.top, self.silent, self.came) = (None, 0.0, None);
    }

    pub fn stalled(&mut self, now: Instant) {
        self.broken();
        self.stalls.push_back(now);
        self.stalls.retain(|t| now.saturating_duration_since(*t) < RECENT);
    }

    /// Så många sekunder behöver kanalen i reserv.
    pub fn reserve(&self) -> f64 {
        let delay = self.delays.iter().map(|d| d.time).fold(self.coming().unwrap_or(0.0), f64::max);
        (delay * 1.2).max(self.again()).min(MOST)
    }

    /// Så många sekunder ska finnas innan det går vidare efter ett stopp. Var
    /// det lugnt länge före hinner farten bygga resten medan det spelas.
    pub fn refill(&self, now: Instant) -> f64 {
        let most = self.delays.iter().map(|d| d.time).fold(self.coming().unwrap_or(0.0), f64::max);
        let calm = self.delays.iter().filter(|d| d.time > most / 2.0).map(|d| d.calm);
        let coming = self.coming().filter(|time| *time > most / 2.0).map(|time| self.calm(time, now));
        let calm: Vec<f64> = calm.chain(coming).collect();
        // En enda gång efter lugn är inget mönster. Hellre i gång genast.
        if matches!(calm[..], [calm] if calm >= ONCE) {
            return self.again().max(self.often());
        }
        let calm = calm.into_iter().fold(f64::MAX, f64::min);
        (most * 1.2 - EARN * calm).min(MOST).max(self.again()).max(self.often())
    }

    /// Det som fattas just nu, om det är på väg.
    fn coming(&self) -> Option<f64> {
        self.late.as_ref().filter(|l| l.catching).map(|l| l.most)
    }

    /// Stannar det gång på gång kommer data långsammare än den spelas. Tiden
    /// det står still blir lika lång hur vi än gör, så då hellre få stopp än många.
    fn often(&self) -> f64 {
        let last = self.stalls.back();
        match self.stalls.iter().filter(|t| last.is_some_and(|last| last.saturating_duration_since(**t) < CLOSE)).count() {
            0..=3 => 0.0,
            4 => 3.0,
            _ => MOST_REFILL,
        }
    }

    fn again(&self) -> f64 {
        match self.stalls.len() {
            0 | 1 => LEAST,
            2 => 0.5,
            3 => 1.0,
            _ => 2.0,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// En sändning i 25 bilder per sekund, där `arrives` säger när varje bild kommer.
    fn play(pulse: &mut Pulse, seconds: f64, arrives: impl Fn(f64) -> f64) -> Vec<Event> {
        let start = Instant::now();
        let frames = (seconds * 25.0) as usize;
        let times = (0..frames).map(|n| n as f64 / 25.0);
        times.filter_map(|t| pulse.arrived(t, Some(0.0), start + Duration::from_secs_f64(arrives(t)))).collect()
    }

    #[test]
    fn jamn_kanal_behover_ingen_extra_reserv() {
        let mut pulse = Pulse::default();
        // Två sekunder på en gång i början, sedan i jämn takt.
        assert_eq!(play(&mut pulse, 60.0, |t| (t - 2.0).max(0.0)), []);
        assert_eq!(pulse.reserve(), LEAST);
    }

    #[test]
    fn ojamn_kanal_far_storre_reserv() {
        let mut pulse = Pulse::default();
        // Var tionde sekund kommer inget på 1,5 s, och sedan allt på en gång.
        let events = play(&mut pulse, 60.0, |t| if t % 10.0 > 8.0 && t % 10.0 < 9.5 { t - t % 10.0 + 9.5 } else { t });
        assert_eq!(events.len(), 1, "sägs en gång: {events:?}");
        assert!((1.6..2.0).contains(&pulse.reserve()), "{}", pulse.reserve());
    }

    #[test]
    fn det_som_kommer_ikapp_raknas_genast() {
        let start = Instant::now();
        // Tyst i två sekunder. Sedan kommer allt tio gånger så fort, eller i vanlig takt.
        for (speed, wanted) in [(10.0, 2.4), (1.0, LEAST)] {
            let mut pulse = Pulse::default();
            play(&mut pulse, 5.0, |t| t);
            for n in 1..=6 {
                let t = f64::from(n) * 0.04;
                pulse.arrived(4.96 + t * speed, None, start + Duration::from_secs_f64(6.96 + t));
            }
            assert!((pulse.reserve() - wanted).abs() < 0.1, "{speed}: {}", pulse.reserve());
            let now = start + Duration::from_secs_f64(7.2);
            assert!(pulse.refill(now) <= pulse.reserve(), "{} {}", pulse.refill(now), pulse.reserve());
        }
    }

    #[test]
    fn efter_lang_ro_racker_det_som_finns() {
        let start = Instant::now();
        let hiccup = |t: f64| if t % 40.0 > 38.0 { t - t % 40.0 + 40.0 } else { t };
        let mut pulse = Pulse::default();
        play(&mut pulse, 41.0, hiccup);
        let now = start + Duration::from_secs(41);
        assert!(pulse.reserve() > 2.3 && pulse.refill(now) == LEAST, "{} {}", pulse.reserve(), pulse.refill(now));
        // Andra gången vet vi mer.
        let mut pulse = Pulse::default();
        play(&mut pulse, 81.0, hiccup);
        assert!((1.0..1.5).contains(&pulse.refill(start + Duration::from_secs(81))), "{}", pulse.refill(now));
        // Tätare än så hinner det inte byggas.
        let mut pulse = Pulse::default();
        play(&mut pulse, 41.0, |t| if t % 4.0 > 2.0 { t - t % 4.0 + 4.0 } else { t });
        assert!(pulse.refill(now) > 2.3, "{}", pulse.refill(now));
    }

    #[test]
    fn ett_stycke_som_forsvann_ar_inte_forsenat() {
        for told in [false, true] {
            let (mut pulse, start) = (Pulse::default(), Instant::now());
            play(&mut pulse, 5.0, |t| t);
            if told {
                pulse.missing(1.0);
            }
            (0..25).for_each(|n| _ = pulse.arrived(6.0 + f64::from(n) * 0.04, Some(0.0), start + Duration::from_secs_f64(6.0 + f64::from(n) * 0.04)));
            assert_eq!(pulse.reserve() == LEAST, told, "{}", pulse.reserve());
        }
    }

    #[test]
    fn ett_stycke_som_forst_sag_forsenat_ut() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let at = |s: f64| start + Duration::from_secs_f64(s);
        play(&mut pulse, 5.0, |t| t);
        // Ljudet är framme men inte bilden, så strömmen räcker bara lite längre.
        pulse.arrived(5.1, Some(0.0), at(6.0));
        pulse.missing(0.9);
        (0..50).for_each(|n| _ = pulse.arrived(6.0 + f64::from(n) * 0.04, Some(0.0), at(6.02 + f64::from(n) * 0.04)));
        assert!(pulse.reserve() < 0.3, "{}", pulse.reserve());
    }

    #[test]
    fn forlorad_tid_ar_inte_ojamnhet() {
        let mut pulse = Pulse::default();
        // Servern står still i fem sekunder och fortsätter sedan där den var.
        assert_eq!(play(&mut pulse, 60.0, |t| if t > 20.0 { t + 5.0 } else { t }), []);
        assert_eq!(pulse.reserve(), LEAST);
    }

    #[test]
    fn lite_for_langsamt_syns_tidigt() {
        for (speed, wanted) in [(1.0, 0.0), (0.97, 0.03), (0.99, 0.01)] {
            let mut pulse = Pulse::default();
            play(&mut pulse, 14.0, |t| t / speed + (t * 7.0).sin().abs() * 0.05);
            assert!((pulse.losing() - wanted).abs() < 0.004, "{speed}: {}", pulse.losing());
        }
        let mut pulse = Pulse::default();
        play(&mut pulse, 40.0, |t| if t % 10.0 > 8.0 && t % 10.0 < 9.5 { t - t % 10.0 + 9.5 } else { t });
        assert_eq!(pulse.losing(), 0.0);
    }

    #[test]
    fn for_langsamt_nat_sags_en_gang_och_bara_nar_det_tar_slut() {
        // Så mycket i förväg gav servern, och så fort går det sedan.
        for (lead, speed, wanted) in [(5.0, 0.9, 1), (30.0, 0.9, 0), (2.0, 1.0, 0)] {
            let (mut pulse, start, mut told) = (Pulse::default(), Instant::now(), 0);
            for n in 0..1300 {
                let wall = f64::from(n) * 0.04;
                let now = start + Duration::from_secs_f64(wall);
                let media = lead + wall * speed;
                pulse.arrived(media, None, now);
                told += u32::from(pulse.too_slow((media - wall).max(0.0), now).is_some());
            }
            assert_eq!(told, wanted, "{lead} {speed}");
        }
    }

    /// En riktig kanal: tiden, och förrådet då (25 december 2026). Före 5 s är det antaget.
    const REAL: [(f64, f64); 12] = [(0.0, 1.5), (2.2, -0.3), (2.3, 5.0), (5.0, 13.3), (10.0, 12.8), (15.0, 8.2),
        (20.0, 9.0), (25.0, 8.4), (30.0, 9.0), (36.0, 9.5), (41.0, 9.8), (51.0, 10.3)];

    #[test]
    fn en_riktig_kanal_med_stort_forrad_ger_inget_larm() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let (mut events, mut front) = (Vec::new(), 0.0);
        for n in 0..2550 {
            let wall = f64::from(n) * 0.02;
            let next = REAL.iter().position(|p| p.0 > wall).unwrap_or(REAL.len() - 1);
            let (a, b) = (REAL[next - 1], REAL[next]);
            let media = wall + a.1 + (b.1 - a.1) * (wall - a.0) / (b.0 - a.0);
            let now = start + Duration::from_secs_f64(wall);
            events.extend(pulse.stock(front - wall, now));
            if media >= front + 0.04 {
                events.extend(pulse.arrived(media, Some(front - wall + 1.5), now));
                front = media;
                pulse.came(now);
                events.extend(pulse.stock(front - wall, now));
                events.extend(pulse.too_slow(front - wall, now));
            }
        }
        // Det sjönk från 13 till 8 s, men 8 s räcker gott.
        assert!(events.is_empty(), "{events:?}");
        let at = |s| start + Duration::from_secs(60u64 + s);
        assert_eq!(pulse.stock(6.0, at(0)), None);
        let event = pulse.stock(2.5, at(4)).unwrap();
        assert!(matches!(event, Event::Shrunk { from, .. } if from > 12.0), "{event:?}");
    }

    #[test]
    fn det_syns_varfor_forradet_sjonk() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let after = |s: f64| start + Duration::from_secs_f64(s);
        pulse.came(start);
        assert_eq!(pulse.stock(4.5, start), None);
        assert_eq!(pulse.stock(3.5, after(2.0)), None);
        let event = pulse.stock(2.4, after(3.0)).unwrap();
        assert_eq!(event.to_string(), "förrådet sjönk från 4.5 till 2.4 s på 3.0 s: inget kom på 3.0 s");
        assert_eq!(pulse.stock(2.3, after(3.1)), None);
    }

    #[test]
    fn varje_nytt_stopp_ger_mer_reserv() {
        let (mut pulse, start) = (Pulse::default(), Instant::now());
        let mut last = 0.0;
        for n in 1..=4 {
            pulse.stalled(start + Duration::from_secs(n * 10));
            assert!(pulse.reserve() > last);
            last = pulse.reserve();
        }
        pulse.stalled(start + Duration::from_secs(1000));
        assert_eq!(pulse.reserve(), LEAST, "gamla stopp glöms");
        // Tätt efter varandra: hellre ett längre stopp än många korta.
        for (n, wanted) in [(1, 0.5), (2, 1.0), (3, 3.0), (4, 6.0), (5, 6.0)] {
            let now = start + Duration::from_secs(1000 + n * 6);
            pulse.stalled(now);
            assert_eq!(pulse.refill(now), wanted, "{n}");
        }
    }

    #[test]
    fn loggen_har_nummer_och_en_grans() {
        let (mut journal, now) = (Journal::default(), Instant::now());
        journal.open(now);
        let first = journal.next(0).unwrap().clone();
        assert_eq!((first.2, journal.next(first.0)), (Event::Opened, None));
        (0..500).for_each(|_| journal.add(Event::Stalled, now));
        assert!(journal.events.len() == EVENTS && journal.next(0).unwrap().0 >= first.0 + 301);
    }
}
