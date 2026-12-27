//! MPEG-TS, programström, FLV och ASF i en fil, där det går att läsa var som helst. De har varken
//! längd eller register att lita på, så båda letas fram genom tiderna i strömmen.
use super::leaps::{Flow, Kind, Parts, Placed};
use super::ts::TsDemuxer;
use super::{Codec, Demuxer, Packet, Track};
use std::collections::VecDeque;

/// Tiden räknas i 90 kHz och slår runt här.
pub(super) const WRAP: u64 = 1 << 33;
pub(super) const SECOND: u64 = 90_000;
/// Så långt före den första tiden får något ligga, och räknas då som noll.
pub(super) const SLACK: u64 = 30 * SECOND;
/// Så mycket läses som mest innan den första tiden bestäms.
const START: u64 = 1 << 20;
/// Så mycket film ska vara läst innan slutet letas upp, för bilden går först.
const AHEAD: u64 = 3 * SECOND;
/// Så mycket av slutet läses, och som mest om inget hittas där.
const TAIL: u64 = 256 << 10;
const MOST_TAIL: u64 = 8 << 20;
/// Så här långt före målet siktar vi, för att få med en nyckelbild.
const BEFORE: u64 = 2 * SECOND;
/// Landar vi högst så här långt före läser vi hellre fram än hoppar igen.
const NEAR: u64 = 10 * SECOND;
/// Mindre än så är det ingen idé att dela.
const SMALL: u64 = 512 << 10;
/// Så många hopp får en sökning ta. Sedan duger det närmaste.
const MOST_JUMPS: u32 = 16;
/// Så mycket läses på jakt efter en enda tid.
const BLIND: u64 = 4 << 20;
const MOST_HELD: usize = 64 << 20;
const MOST_KNOWN: usize = 256;

/// Bytes i sekunden: utanför det här stämmer inte tiderna, och då går det inte att spola.
const RATES: std::ops::Range<f64> = 500.0..100e6;

/// Skiljer sig takten till slutet så här mycket från den som är läst kan klockan ha hoppat.
const UNEVEN: f64 = 1.6;
/// Och räcker klockan över ett halvt varv ska den gå så här mycket för långsamt.
const ABSURD: f64 = 4.0;
/// Mindre fel än så är inget att leta efter.
const WORTH: i64 = 5 * SECOND as i64;
/// Går klockan så här mycket bakåt mellan två platser har den börjat om. Spåren kan ligga
/// upp till en sekund isär ändå.
const LATE: i64 = 2 * SECOND as i64;
/// Är hoppet inringat hit läses allt däremellan, i små bitar så att platsen blir exakt.
const SCAN: u64 = 1 << 20;
const FINE: usize = 8 << 10;
/// Så långt efter det inringade läses det, för att nästa klocka ska synas.
const AFTER: u64 = 512 << 10;
/// Så många platser får letandet efter hopp prova.
const MOST_PROBES: u32 = 40;

/// Ett paket nära slutet. Ordnas efter tiden, eller klockan tills den är räknad.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Seen {
    time: u64,
    track: u32,
    size: usize,
}

/// En plats i filen och tiden där.
type Point = (u64, i64);

/// En plats där tiden har lästs. Den räknas om när ett hopp hittas.
#[derive(Clone, Copy)]
struct Known {
    at: u64,
    pts: u64,
    time: u64,
}

/// Filens sista tid enligt klockan, och hur långt det sista paketet räcker.
#[derive(Clone, Copy)]
struct End {
    /// Så lång var filen då. Den kan ha vuxit förbi ett hopp sedan dess.
    at: u64,
    pts: u64,
    more: u64,
}

enum Mode {
    /// Väntar på den första tiden.
    Start,
    Play,
    /// Letar efter den sista tiden, från så långt före slutet.
    Tail { from: u64, last: Vec<(Seen, usize)> },
    /// Var är vi, när vi har hoppat hit?
    Look { goal: u64 },
    /// Samlar från den senaste nyckelbilden tills målet är passerat.
    Collect { goal: u64, back: u64, key: Option<u64> },
    /// Letar efter ett hopp mellan två platser. Vad är klockan mitt emellan?
    Probe { low: Point, high: Point },
    /// Läser allt mellan dem.
    Scan { low: Point, high: Point, count: usize },
}

/// En ström som kan läsas från vilken plats som helst.
pub trait Unindexed: Demuxer {
    /// Kan klockan börja om eller hoppa mitt i filen?
    const LEAPS: bool = false;
    /// En till som redan känner till spåren, för att läsa på en annan plats.
    fn fork(&self) -> Self;
    /// Nästa byte ligger här i filen.
    fn at(&mut self, _offset: u64) {}
}

impl Unindexed for TsDemuxer {
    const LEAPS: bool = true;

    fn fork(&self) -> Self {
        self.fork()
    }
}

pub struct TsFile<D = TsDemuxer> {
    inner: D,
    /// Det som spelas, medan slutet undersöks.
    paused: Option<(D, u64, Flow)>,
    length: u64,
    mode: Mode,
    /// Var nästa byte ligger, och var vi hoppade in.
    offset: u64,
    landed: u64,
    jump: Option<u64>,
    parts: Parts,
    flow: Flow,
    duration: Option<u64>,
    /// Tills hoppen är hittade är längden räknad ur storleken.
    guessed: bool,
    end: Option<End>,
    /// Allt fram hit är läst i ett svep från början, och så långt räckte det.
    read: Point,
    straight: bool,
    /// Där den första tiden syntes. Därifrån räknas takten.
    first: Option<Point>,
    /// Någon har fått det som är läst.
    taken: bool,
    /// Hoppen är letade efter, och dit ska vi när de är hittade.
    searched: bool,
    /// Den här spolningen har redan letat, för att en tid inte gick ihop.
    doubted: bool,
    probes: u32,
    after: Option<u64>,
    /// Platser som lästes under letandet.
    strays: Vec<(u64, u64)>,
    /// Den senaste tiden för bild och ljud som har lämnats ut.
    latest: u64,
    /// Slutet är undersökt, även om inget hittades.
    ended: bool,
    /// Platser i filen med känd tid, i ordning.
    known: Vec<Known>,
    jumps: u32,
    held: VecDeque<Packet>,
    /// Det som samlas, med sin plats i filmen.
    kept: VecDeque<Placed>,
    held_bytes: usize,
    out: VecDeque<Packet>,
}

/// Går det att börja avkoda här? Standarderna låter också en bild utan att vara
/// en IDR börja, och då står parametrarna framför den.
pub(crate) fn is_key(codec: Codec, packet: &Packet) -> bool {
    let mut units = packet.data.windows(5).filter(|w| w[..3] == [0, 0, 1]);
    match codec {
        // Läsaren har redan sett efter sekvenshuvudet.
        Codec::Av1 | Codec::MsMpeg4(_) | Codec::Wmv(_) | Codec::Wmv3 => packet.keyframe,
        // I TS utan huvudet före varje bild, och då räknas det.
        Codec::Vc1 => packet.keyframe || units.any(|w| w[3] == 0x0f),
        Codec::Mpeg2Video => units.any(|w| w[3] == 0xb3),
        Codec::H264 => units.any(|w| matches!(w[3] & 0x1f, 5 | 7)),
        Codec::Hevc => units.any(|w| matches!(w[3] >> 1 & 0x3f, 16..=21)),
        Codec::Mpeg4 => units.any(|w| w[3] == 0xb6 && w[4] >> 6 == 0),
        _ => true,
    }
}

fn is_sound(codec: Codec) -> bool {
    crate::audio::decoder::can_play(codec)
}

impl TsFile {
    /// `length` är filens längd i bytes.
    pub fn new(length: u64) -> Self {
        Self::with(TsDemuxer::new(), length)
    }
}

impl<D: Unindexed> TsFile<D> {
    pub fn with(inner: D, length: u64) -> Self {
        Self {
            inner,
            paused: None,
            length,
            mode: Mode::Start,
            offset: 0,
            landed: 0,
            jump: None,
            parts: Parts::default(),
            flow: Flow::new(D::LEAPS),
            duration: None,
            guessed: false,
            end: None,
            read: (0, 0),
            straight: true,
            first: None,
            taken: false,
            searched: false,
            doubted: false,
            probes: 0,
            after: None,
            strays: Vec::new(),
            latest: 0,
            ended: false,
            known: Vec::new(),
            jumps: 0,
            held: VecDeque::new(),
            kept: VecDeque::new(),
            held_bytes: 0,
            out: VecDeque::new(),
        }
    }

    fn codec(&self, packet: &Packet) -> Codec {
        self.inner.tracks().iter().find(|t| t.id == packet.track).map_or(Codec::Unknown(0), |t| t.codec)
    }

    /// Spåren vars tider räknas: bilden, eller ljudet när det inte finns någon.
    fn counts(&self, packet: &Packet) -> bool {
        let codec = self.codec(packet);
        codec.is_video() || is_sound(codec) && !self.inner.tracks().iter().any(|t| t.codec.is_video())
    }

    /// Spåren som säger hur lång filen är: bild och ljud, för vilket som helst kan ta slut sist.
    fn lasts(&self, packet: &Packet) -> bool {
        let codec = self.codec(packet);
        codec.is_video() || is_sound(codec)
    }

    fn kind(&self, packet: &Packet) -> Kind {
        if !self.lasts(packet) {
            return Kind::Sparse;
        }
        let tracks = self.inner.tracks();
        let first = tracks.iter().find(|t| t.codec.is_video()).or(tracks.iter().find(|t| is_sound(t.codec)));
        if first.is_some_and(|t| t.id == packet.track) { Kind::Lead } else { Kind::Other }
    }

    /// Tiden från filens början, för något som lästes vid `offset`.
    fn time(&self, offset: u64, pts: u64) -> u64 {
        self.parts.time(self.parts.find(offset, pts), pts).max(0) as u64
    }

    fn give(&mut self, placed: Placed) {
        let mut packet = placed.packet;
        packet.pts = placed.time.map(|time| time.max(0) as u64);
        if let Some(time) = packet.pts.filter(|_| self.lasts(&packet)) {
            self.latest = self.latest.max(time);
        }
        self.out.push_back(packet);
    }

    /// Låter paketet gå genom klockorna. Hittas ett hopp räknas allt om.
    fn place(&mut self, packet: Packet, from: u64) {
        let (kind, size) = (self.kind(&packet), packet.data.len() as u64);
        let count = self.parts.last();
        let early = from.saturating_sub(2 * size + FINE as u64);
        self.flow.take(packet, kind, (early, self.offset), &mut self.parts);
        if self.parts.last() != count {
            self.leapt();
        }
    }

    /// Ett hopp är hittat.
    fn leapt(&mut self) {
        for known in &mut self.known {
            let part = self.parts.find(known.at, known.pts);
            known.time = self.parts.time(part, known.pts).max(0) as u64;
        }
        for part in 0..self.parts.last() {
            let part = self.parts.list[part];
            if self.known.iter().all(|k| k.at != part.at) && part.start > 0 {
                self.known.push(Known { at: part.at, pts: part.to, time: part.start as u64 });
            }
        }
        self.known.sort_unstable_by_key(|k| k.at);
        let mut last = None;
        self.known.retain(|k| last.replace(last.map_or(k.time, |l: u64| l.max(k.time))).is_none_or(|l| l < k.time));
        self.measure();
    }

    /// Sant när tiden motsäger en som redan är känd.
    fn note(&mut self, offset: u64, pts: u64) -> bool {
        let time = self.time(offset, pts);
        let at = self.known.partition_point(|k| k.at < offset);
        // Tiderna ska växa med platsen, annars hjälper de inte.
        let fits = at.checked_sub(1).is_none_or(|b| self.known[b].time < time) && self.known.get(at).is_none_or(|k| k.at > offset && k.time > time);
        if fits && self.known.len() < MOST_KNOWN {
            self.known.insert(at, Known { at: offset, pts, time });
        }
        let early = at.checked_sub(1).is_some_and(|b| self.known[b].time > time + LATE as u64);
        early || self.known.get(at).is_some_and(|k| k.at > offset && time > k.time + LATE as u64)
    }

    fn go(&mut self, offset: u64) {
        (self.offset, self.landed, self.jump) = (offset, offset, Some(offset));
        self.flow.start(self.parts.at(offset), None);
        self.inner.discontinuity();
        self.inner.at(offset);
        while self.inner.next_packet().is_some() {}
        self.held.clear();
        self.kept.clear();
        self.held_bytes = 0;
    }

    /// Tar hand om det som läsaren har fått ut, sedan `from`. `end` är filens slut.
    fn sort(&mut self, from: u64, end: bool) {
        // Efter ett hopp hör det som ligger kvar till en annan plats.
        while self.jump.is_none() && let Some(packet) = self.inner.next_packet() {
            self.one(packet, from);
        }
        if end && self.jump.is_none() {
            self.settle_flow();
        }
        if self.jump.is_some() {
            return;
        }
        match &self.mode {
            Mode::Start if end || self.offset >= START => self.settle(),
            Mode::Tail { .. } if end || self.offset >= self.length => self.tail_done(),
            Mode::Look { goal } if end || self.offset - self.landed > BLIND => {
                // Inga tider här: ta det närmaste före som är känt.
                let goal = *goal;
                self.aim(goal, Some(self.landed));
            }
            Mode::Collect { .. } if end => self.collected(),
            // Ingen tid här heller: då får allt däremellan läsas, om det inte är för mycket.
            Mode::Probe { low, high } if end || self.offset - self.landed > BLIND => {
                let (low, high) = (*low, *high);
                self.probed(low, high, None);
            }
            Mode::Scan { high, .. } if end || self.offset >= high.0 + AFTER && !self.flow.doubts() || self.offset >= high.0 + BLIND => self.scanned(),
            _ => {}
        }
        if end && self.jump.is_none() && matches!(self.mode, Mode::Play) {
            self.settle_flow();
        }
        if self.straight && matches!(self.mode, Mode::Play) && let Some(front) = self.flow.front() {
            self.read = (self.offset, front);
            self.first.get_or_insert(self.read);
        }
    }

    /// Mer kommer inte, så det som väntar på besked får det nu.
    fn settle_flow(&mut self) {
        let count = self.parts.last();
        self.flow.settle(&mut self.parts);
        if self.parts.last() != count {
            self.leapt();
        }
        self.placed();
    }

    /// Tar hand om det som har fått sin plats.
    fn placed(&mut self) {
        while self.jump.is_none() && let Some(placed) = self.flow.next() {
            match &mut self.mode {
                Mode::Play => self.give(placed),
                Mode::Tail { last, .. } => {
                    if let Some(pts) = placed.packet.pts.filter(|_| placed.time.is_some()) {
                        let seen = Seen { time: pts, track: placed.packet.track, size: placed.packet.data.len() };
                        last.push((seen, placed.part));
                    }
                }
                Mode::Collect { .. } => {
                    let counts = self.counts(&placed.packet);
                    self.collect(placed, counts);
                }
                _ => {}
            }
        }
    }

    fn one(&mut self, packet: Packet, from: u64) {
        let (counts, lasts) = (self.counts(&packet), self.lasts(&packet));
        match &mut self.mode {
            Mode::Start => {
                self.held.push_back(packet);
                let seen = |t: &Track| self.held.iter().any(|p| p.track == t.id && p.pts.is_some());
                if self.inner.tracks().iter().filter(|t| t.codec.is_video() || is_sound(t.codec)).all(seen) {
                    self.settle();
                }
            }
            Mode::Play | Mode::Collect { .. } | Mode::Scan { .. } => {
                let count = self.parts.last();
                let time = packet.pts.filter(|_| counts).map(|pts| self.time(from, pts));
                self.place(packet, from);
                // Fanns det ett hopp på vägen kan målet ligga mycket längre fram.
                if let Mode::Collect { goal, .. } = self.mode && self.parts.last() != count
                    && self.jumps < MOST_JUMPS && self.flow.front().is_some_and(|front| goal as i64 - front > NEAR as i64)
                {
                    return self.aim(goal, None);
                }
                self.placed();
                if !self.ended && matches!(self.mode, Mode::Play) && time.is_some_and(|t| t >= AHEAD) {
                    self.look_at_the_end(TAIL);
                }
            }
            Mode::Tail { .. } => {
                if lasts {
                    self.place(packet, from);
                    self.placed();
                }
            }
            Mode::Look { goal } => {
                let goal = *goal;
                let Some(pts) = packet.pts.filter(|_| counts) else { return self.held.push_back(packet) };
                let time = self.time(self.landed, pts);
                if self.note(self.landed, pts) && D::LEAPS && !std::mem::replace(&mut self.doubted, true) {
                    self.strays.push((self.landed, pts));
                    (self.searched, self.after) = (false, Some(goal));
                    if self.search() {
                        return;
                    }
                    self.after = None;
                }
                if time <= goal && goal - time <= NEAR || self.jumps >= MOST_JUMPS || self.landed == 0 {
                    self.mode = Mode::Collect { goal, back: BEFORE, key: None };
                    self.flow.start(self.parts.find(self.landed, pts), Some(time as i64));
                    self.held.push_back(packet);
                    for packet in std::mem::take(&mut self.held) {
                        self.place(packet, from);
                    }
                    return self.placed();
                }
                self.aim(goal, None);
            }
            Mode::Probe { low, high } => {
                let (low, high) = (*low, *high);
                if let Some(pts) = packet.pts.filter(|_| self.kind(&packet) == Kind::Lead) {
                    self.probed(low, high, Some(pts));
                }
            }
        }
    }

    /// Den första tiden i filen blir noll.
    fn settle(&mut self) {
        let first = |sure: bool| self.held.iter().filter(|p| !sure || self.counts(p) || is_sound(self.codec(p))).find_map(|p| p.pts);
        if let Some(first) = first(true).or(first(false)) {
            // Den minsta av spårens första, som kan ligga på var sin sida om noll.
            let mut seen: Vec<u32> = Vec::new();
            let mut least = 0;
            for packet in self.held.iter().filter(|p| p.pts.is_some()) {
                let codec = self.codec(packet);
                if seen.contains(&packet.track) || !codec.is_video() && !is_sound(codec) {
                    continue;
                }
                seen.push(packet.track);
                let away = (packet.pts.unwrap_or(0).wrapping_sub(first) % WRAP) as i64;
                let away = if away > (WRAP / 2) as i64 { away - WRAP as i64 } else { away };
                least = least.min(away).max(-(SLACK as i64));
            }
            let zero = (first as i64 + least).rem_euclid(WRAP as i64) as u64;
            self.parts.zero = Some(zero);
            self.known = vec![Known { at: 0, pts: zero, time: 0 }];
        }
        self.mode = Mode::Play;
        self.held_bytes = 0;
        for packet in std::mem::take(&mut self.held) {
            self.place(packet, 0);
        }
        self.placed();
    }

    /// Lägger undan det som spelas, för att läsa någon annanstans.
    fn pause(&mut self) {
        if self.paused.is_none() {
            let fork = self.inner.fork();
            let flow = Flow::new(D::LEAPS);
            self.paused = Some((std::mem::replace(&mut self.inner, fork), self.offset, std::mem::replace(&mut self.flow, flow)));
        }
    }

    fn resume(&mut self) {
        self.mode = Mode::Play;
        let Some((inner, offset, flow)) = self.paused.take() else { return };
        (self.inner, self.flow) = (inner, flow);
        (self.offset, self.jump) = (offset, None);
        self.placed();
        // Det som redan var läst hämtas nu, för nästa bit kan börja med nya spår.
        while let Some(packet) = self.inner.next_packet() {
            self.one(packet, offset);
        }
        self.jump = Some(offset);
    }

    fn look_at_the_end(&mut self, from: u64) {
        let read = self.paused.as_ref().map_or(self.offset, |p| p.1);
        if self.parts.zero.is_none() || self.length <= read {
            return;
        }
        self.ended = true;
        let start = self.length.saturating_sub(from).max(read);
        if self.paused.is_none() && self.straight && let Some(front) = self.flow.front() {
            self.read = (self.offset, front);
        }
        self.pause();
        self.mode = Mode::Tail { from, last: Vec::new() };
        self.go(start);
    }

    fn tail_done(&mut self) {
        self.inner.finish();
        let Mode::Tail { from, .. } = self.mode else { return };
        while let Some(packet) = self.inner.next_packet() {
            self.one(packet, self.offset);
        }
        self.settle_flow();
        let Mode::Tail { last, .. } = std::mem::replace(&mut self.mode, Mode::Play) else { return };
        let resume = self.paused.as_ref().map_or(self.offset, |p| p.1);
        if last.is_empty() && from < MOST_TAIL && self.length.saturating_sub(from) > resume {
            return self.look_at_the_end(from * 4);
        }
        self.end = self.end_of(last);
        self.measure();
        self.resume();
    }

    /// Hit räcker filen, när det här är det sista i den.
    fn end_of(&self, last: Vec<(Seen, usize)>) -> Option<End> {
        // Bara det som följer den sista klockan säger något om slutet.
        let part = last.iter().map(|l| l.1).max()?;
        let time = |seen: &Seen| self.parts.time(part, seen.time).max(0) as u64;
        let mut times: Vec<Seen> = last.into_iter().filter(|l| l.1 == part).map(|l| l.0).collect();
        times.sort_unstable_by_key(|s| Seen { time: time(s), ..*s });
        // En enstaka tokig tid får inte bestämma.
        let middle = times.get(times.len() / 2).map_or(0, time);
        times.retain(|t| time(t) <= middle + SLACK);
        let last = times.last()?;
        // Det sista paketet räcker så långt som det var till det från det förra i spåret.
        let before = times.iter().rev().skip(1).find(|t| t.track == last.track);
        let step = before.map_or(0, |b| (time(last) - time(b)).min(SECOND));
        // Men ljudets sista paket är ofta inte fullt.
        let sound = self.inner.tracks().iter().any(|t| t.id == last.track && is_sound(t.codec));
        let part = before.filter(|b| sound && b.size > last.size).map_or(step, |b| step * last.size as u64 / b.size as u64);
        Some(End { at: self.length, pts: last.time, more: part })
    }

    /// Filens sista tid från början, enligt klockan som gällde där.
    fn last(&self, end: End) -> i64 {
        let part = self.parts.find(end.at, end.pts);
        let part = if self.parts.lags(part, end.at, end.pts) { part - 1 } else { part };
        self.parts.time(part, end.pts) + end.more as i64
    }

    /// Bytes per 90 000-dels sekund i det som är läst från början.
    fn pace(&self) -> Option<f64> {
        let first = self.first.filter(|f| self.read.1 - f.1 >= SECOND as i64).unwrap_or((0, 0));
        let (size, time) = (self.read.0.saturating_sub(first.0), self.read.1 - first.1);
        (size > 0 && time >= SECOND as i64).then(|| size as f64 / time as f64)
    }

    /// Platser med känd tid, i ordning, och slutet sist.
    fn points(&self, pace: f64) -> Vec<Point> {
        let Some(end) = self.end else { return Vec::new() };
        let mut all = vec![self.read, (self.length, self.last(end))];
        for &(at, pts) in &self.strays {
            all.push((at, self.parts.time(self.parts.find(at, pts), pts)));
        }
        all.extend(self.known.iter().map(|k| (k.at, k.time as i64)));
        all.retain(|p| self.parts.list.iter().all(|part| p.0 <= part.early || p.0 >= part.at));
        for part in &self.parts.list {
            all.push((part.early, part.start - ((part.at - part.early) as f64 / pace) as i64));
            all.push((part.at, part.start));
        }
        // Allt före det som är läst är redan klart.
        all.retain(|p| p.0 >= self.read.0);
        all.sort_by_key(|p| p.0);
        all.dedup_by_key(|p| p.0);
        all
    }

    /// Så långt är det mellan två platser enligt klockan. Minus när den har börjat om.
    fn apart(&self, low: Point, high: Point, pace: f64) -> i64 {
        let time = high.1 - low.1;
        let slow = ((high.0 - low.0) as f64) < time as f64 * pace / ABSURD;
        if time > WRAP as i64 / 2 && slow { time - WRAP as i64 } else { time }
    }

    /// Räknar ut längden ur slutets tid, eller ur storleken där klockan inte går ihop.
    fn measure(&mut self) {
        let Some(end) = self.end else { return };
        self.guessed = false;
        if D::LEAPS && let Some(pace) = self.pace() {
            let points = self.points(pace);
            let spans = points.windows(2).map(|w| {
                let clock = self.apart(w[0], w[1], pace);
                if clock < -LATE { (((w[1].0 - w[0].0) as f64 / pace) as i64, true) } else { (clock, false) }
            });
            let (sum, guessed) = spans.fold((0, false), |all, one| (all.0 + one.0, all.1 | one.1));
            if guessed {
                self.guessed = true;
                return self.set_duration((points[0].1 + sum).max(0) as u64);
            }
        }
        self.set_duration(self.last(end).max(0) as u64);
    }

    /// Den sträcka som stämmer sämst med takten, om det kan vara ett hopp i den.
    fn worst(&self) -> Option<(Point, Point)> {
        let pace = self.pace()?;
        let points = self.points(pace);
        let off = |w: &[Point]| {
            let (clock, real) = (self.apart(w[0], w[1], pace), (w[1].0 - w[0].0) as f64 / pace);
            let uneven = clock < -LATE || !(1.0 / UNEVEN..UNEVEN).contains(&(clock.max(1) as f64 / real)) && (clock - real as i64).abs() > WORTH;
            // En klocka som går bakåt är säkrare än en ojämn takt.
            uneven.then(|| (clock < -LATE, (clock - real as i64).abs()))
        };
        points.windows(2).filter_map(|w| Some((off(w)?, (w[0], w[1])))).max_by_key(|w| w.0).map(|w| w.1)
    }

    /// Letar efter hoppen i det som inte är läst. Falskt när allt redan stämmer.
    fn search(&mut self) -> bool {
        if !D::LEAPS || self.searched || !self.ended || self.end.is_none() {
            return false;
        }
        match self.worst() {
            Some((low, high)) => {
                self.probes = 0;
                self.drill(low, high);
                true
            }
            None => {
                self.searched = true;
                false
            }
        }
    }

    /// Ringar in hoppet mellan två platser.
    fn drill(&mut self, low: Point, high: Point) {
        let size = high.0 - low.0;
        if size <= SCAN || self.probes >= MOST_PROBES {
            if size > 4 * SCAN {
                return self.search_done();
            }
            self.probes += 1;
            self.mode = Mode::Scan { low, high, count: self.parts.last() };
            return self.go(low.0);
        }
        self.probes += 1;
        self.mode = Mode::Probe { low, high };
        self.go(low.0 + size / 2);
    }

    fn probed(&mut self, low: Point, high: Point, pts: Option<u64>) {
        let Some((pts, pace)) = pts.zip(self.pace()) else { return self.search_done() };
        let middle = (self.landed, self.parts.time(self.parts.at(low.0), pts));
        self.strays.push((self.landed, pts));
        let off = |a: Point, b: Point| self.apart(a, b, pace) - ((b.0 - a.0) as f64 / pace) as i64;
        let (first, second) = (off(low, middle), off(middle, high));
        // Går den bakåt i den ena halvan är hoppet där. Annars i den som drar åt samma håll.
        let back = |a, b| self.apart(a, b, pace) < -LATE;
        let earlier = match (back(low, middle), back(middle, high)) {
            (true, _) => true,
            (_, true) => false,
            _ => if off(low, high) < 0 { first < second } else { first > second },
        };
        if earlier { self.drill(low, middle) } else { self.drill(middle, high) }
    }

    /// Allt mellan två platser är läst. Var det ett hopp där?
    fn scanned(&mut self) {
        if matches!(self.mode, Mode::Scan { .. }) && self.offset >= self.length {
            self.settle_flow();
        }
        let Mode::Scan { low, high, count } = self.mode else { return };
        if self.parts.last() == count {
            // En trasig tid lockade hit, eller så är takten bara ojämn.
            let before = self.strays.len();
            self.strays.retain(|s| s.0 != low.0 && s.0 != high.0);
            if self.strays.len() == before || self.pace().is_none_or(|pace| self.apart(low, high, pace) >= -LATE) {
                return self.search_done();
            }
        }
        match self.worst().filter(|_| self.probes < MOST_PROBES) {
            Some((low, high)) => self.drill(low, high),
            None => self.search_done(),
        }
    }

    fn search_done(&mut self) {
        self.searched = true;
        // Där klockan ändå går bakåt räknas platsen ur storleken.
        for _ in 0..MOST_PROBES {
            let Some(pace) = self.pace() else { break };
            let points = self.points(pace);
            let bad = points.windows(2).find(|w| self.apart(w[0], w[1], pace) < -LATE).map(|w| (w[0], w[1]));
            let Some((low, high)) = bad else { break };
            let pts = self.strays.iter().find(|s| s.0 == high.0).map(|s| s.1);
            let end = self.end.as_mut().filter(|_| high.0 >= self.length).map(|end| {
                end.at = high.0;
                (end.pts + end.more) % WRAP
            });
            let Some(pts) = pts.or(end) else { break };
            let size = high.0 - low.0;
            self.parts.suppose(low, (high.0, pts), low.1 + (size as f64 / pace) as i64);
        }
        self.strays.clear();
        self.leapt();
        match self.after.take() {
            Some(goal) => {
                self.jumps = 0;
                self.aim(goal, None);
            }
            None => self.resume(),
        }
    }

    fn set_duration(&mut self, time: u64) {
        if time > 0 && RATES.contains(&(self.length as f64 / (time as f64 / SECOND as f64))) {
            self.duration = Some(time);
        }
    }

    /// Hoppar närmare `goal`. `empty` är en plats där det inte fanns några tider.
    fn aim(&mut self, goal: u64, empty: Option<u64>) {
        self.jumps += 1;
        let aim = goal.saturating_sub(BEFORE);
        let at = self.known.partition_point(|k| k.time <= aim);
        let point = |k: &Known| (k.at, k.time);
        let low = at.checked_sub(1).map_or((0, 0), |at| point(&self.known[at]));
        let mut high = self.known.get(at).map(point).unwrap_or((self.length, self.duration.unwrap_or(goal).max(low.1 + 1)));
        if let Some(empty) = empty.filter(|e| (low.0..high.0).contains(e)) {
            high.0 = empty;
        }
        let size = high.0.saturating_sub(low.0);
        let to = if size <= SMALL || self.jumps >= MOST_JUMPS {
            low.0
        } else if self.jumps.is_multiple_of(4) {
            low.0 + size / 2 // Takten är ojämn. Hälften hjälper alltid.
        } else {
            let part = aim.saturating_sub(low.1) as f64 / (high.1 - low.1).max(1) as f64;
            low.0 + (size as f64 * part.clamp(0.0, 1.0)) as u64
        };
        // Lite för långt ger ett hopp till, lite för kort bara några bytes.
        let to = if to < low.0 + SMALL / 2 { low.0 } else { to.min(high.0.saturating_sub(SMALL / 2)) };
        self.mode = if to == low.0 { Mode::Collect { goal, back: BEFORE, key: None } } else { Mode::Look { goal } };
        self.go(to);
    }

    fn collect(&mut self, placed: Placed, counts: bool) {
        let is_key = counts && is_key(self.codec(&placed.packet), &placed.packet);
        let Mode::Collect { goal, key, .. } = &mut self.mode else { return };
        if counts && let Some(time) = placed.time.map(|time| time.max(0) as u64) {
            if time > *goal && (is_key || time - *goal > SECOND) {
                self.keep(placed);
                return self.collected();
            }
            if is_key {
                *key = Some(time);
                // Ljudet kan ligga före bilden det hör till.
                let video: Vec<u32> = self.inner.tracks().iter().filter(|t| t.codec.is_video()).map(|t| t.id).collect();
                self.kept.retain(|p| !video.contains(&p.packet.track) && p.time.is_some_and(|t| t >= time as i64));
                self.held_bytes = self.kept.iter().map(|p| p.packet.data.len()).sum();
            }
        }
        self.keep(placed);
        if self.held_bytes > MOST_HELD {
            self.collected();
        }
    }

    fn keep(&mut self, placed: Placed) {
        self.held_bytes += placed.packet.data.len();
        self.kept.push_back(placed);
    }

    /// Målet är passerat. Fanns det en nyckelbild före är vi framme.
    fn collected(&mut self) {
        let Mode::Collect { goal, back, key } = self.mode else { return };
        if key.is_none() && self.landed > 0 && self.jumps < MOST_JUMPS + 8 {
            // Längre tillbaka, dubbelt så långt för varje gång.
            self.jumps += 1;
            let rate = self.duration.map_or(500_000.0, |d| self.length as f64 / d as f64);
            let step = ((back * 2) as f64 * rate) as u64;
            let to = if self.jumps == MOST_JUMPS + 8 { 0 } else { self.landed.saturating_sub(step.max(SMALL)) };
            self.mode = Mode::Collect { goal, back: back.saturating_mul(2).min(3600 * SECOND), key: None };
            return self.go(to);
        }
        self.mode = Mode::Play;
        self.held_bytes = 0;
        for placed in std::mem::take(&mut self.kept) {
            self.give(placed);
        }
    }
}

impl<D: Unindexed> Demuxer for TsFile<D> {
    fn push(&mut self, data: &[u8]) {
        self.jump = None;
        let size = if matches!(self.mode, Mode::Scan { .. }) { FINE } else { data.len().max(1) };
        for part in data.chunks(size) {
            let from = self.offset;
            self.offset += part.len() as u64;
            self.inner.push(part);
            self.sort(from, false);
            if self.jump.is_some() {
                break;
            }
        }
    }

    fn finish(&mut self) {
        self.inner.finish();
        self.sort(self.offset, true);
        if self.jump.is_none() && matches!(self.mode, Mode::Play) && !self.ended {
            // Slutet kom av sig självt.
            self.ended = true;
            self.set_duration(self.latest);
        }
    }

    fn is_scrambled(&self) -> bool {
        self.inner.is_scrambled()
    }

    fn next_packet(&mut self) -> Option<Packet> {
        let packet = self.out.pop_front();
        self.taken |= packet.is_some();
        packet
    }

    fn tracks(&self) -> &[Track] {
        // Tills den första tiden är känd vet ingen om något.
        if matches!(self.mode, Mode::Start) {
            return &[];
        }
        // Slutet kan ha en annan tabell. Den gäller först där den står.
        self.paused.as_ref().map_or(&self.inner, |p| &p.0).tracks()
    }

    fn discontinuity(&mut self) {
        self.inner.discontinuity();
    }

    fn chapters(&self) -> &[super::Chapter] {
        self.inner.chapters()
    }

    fn error(&self) -> Option<&str> {
        self.inner.error()
    }

    fn duration(&self) -> Option<u64> {
        self.duration
    }

    fn can_seek(&self) -> bool {
        self.duration.is_some()
    }

    fn seek(&mut self, time: u64, _length: Option<u64>) {
        if self.duration.is_none() {
            return;
        }
        if let Some((inner, ..)) = self.paused.take() {
            self.inner = inner;
        }
        self.out.clear();
        self.jumps = 0;
        (self.straight, self.after, self.doubted) = (false, Some(time), false);
        // Innan något är hämtat, som när en film fortsätter där den slutade, ska det gå fort.
        if !(self.guessed || self.taken) || !self.search() {
            self.after = None;
            self.aim(time, None);
        }
    }

    fn look_around(&mut self) -> bool {
        if matches!(self.mode, Mode::Probe { .. } | Mode::Scan { .. }) {
            return true;
        }
        // Efter en spolning har det som spelas redan fått sina tider.
        if !self.straight || self.searched || !self.ended || self.jump.is_some() || !matches!(self.mode, Mode::Play) || self.worst().is_none() {
            return false;
        }
        self.pause();
        if !self.search() {
            self.resume();
            return false;
        }
        true
    }

    fn rests(&mut self) -> bool {
        if self.jump.is_some() || !matches!(self.mode, Mode::Play) || self.parts.zero.is_none() {
            return false;
        }
        if !std::mem::replace(&mut self.ended, true) {
            self.set_duration(self.latest);
        }
        self.duration.is_some()
    }

    fn grown(&mut self, length: u64, tail: &[u8]) -> bool {
        if length <= self.length {
            return false;
        }
        let mut last = Vec::new();
        if !tail.is_empty() {
            let mut end = self.inner.fork();
            let mut flow = Flow::new(D::LEAPS);
            let mut at = length - tail.len() as u64;
            flow.start(self.parts.at(at), None);
            end.discontinuity();
            end.at(at);
            let count = self.parts.last();
            for part in tail.chunks(FINE).chain([&[][..]]) {
                let from = at;
                at += part.len() as u64;
                if part.is_empty() { end.finish() } else { end.push(part) }
                while let Some(packet) = end.next_packet() {
                    if self.lasts(&packet) {
                        let early = from.saturating_sub(2 * packet.data.len() as u64);
                        let kind = self.kind(&packet);
                        flow.take(packet, kind, (early, at), &mut self.parts);
                    }
                }
            }
            flow.settle(&mut self.parts);
            while let Some(placed) = flow.next() {
                if let Some(time) = placed.packet.pts {
                    last.push((Seen { time, track: placed.packet.track, size: placed.packet.data.len() }, placed.part));
                }
            }
            if self.parts.last() != count {
                self.leapt();
            }
        }
        if let Some(end) = self.end_of(last) {
            (self.length, self.end) = (length, Some(End { at: length, ..end }));
            self.ended = true;
            self.measure();
            self.searched &= !self.guessed;
            return true;
        }
        if tail.is_empty() {
            // Slutet är inte läst, så det blir en gissning efter storleken.
            let part = length as f64 / self.length as f64;
            self.length = length;
            if let Some(duration) = self.duration {
                self.set_duration((duration as f64 * part) as u64);
                if let Some(end) = &mut self.end {
                    end.more += self.duration.unwrap_or(duration).saturating_sub(duration);
                }
            }
        }
        false
    }

    fn jump(&mut self) -> Option<u64> {
        self.jump.take()
    }
}
