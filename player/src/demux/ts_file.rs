//! MPEG-TS, programström, FLV och ASF i en fil, där det går att läsa var som helst. De har varken
//! längd eller register att lita på, så båda letas fram genom tiderna i strömmen.
use super::ts::TsDemuxer;
use super::{Codec, Demuxer, Packet, Track};
use std::collections::VecDeque;

/// Tiden räknas i 90 kHz och slår runt här.
const WRAP: u64 = 1 << 33;
const SECOND: u64 = 90_000;
/// Så långt före den första tiden får något ligga, och räknas då som noll.
const SLACK: u64 = 30 * SECOND;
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

/// Ett paket nära slutet. Ordnas efter tiden.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
struct Seen {
    time: u64,
    track: u32,
    size: usize,
}

enum Mode {
    /// Väntar på den första tiden.
    Start,
    Play,
    /// Letar efter den sista tiden, från så långt före slutet.
    Tail { from: u64, last: Vec<Seen> },
    /// Var är vi, när vi har hoppat hit?
    Look { goal: u64 },
    /// Samlar från den senaste nyckelbilden tills målet är passerat.
    Collect { goal: u64, back: u64, key: Option<u64> },
}

/// En ström som kan läsas från vilken plats som helst.
pub trait Unindexed: Demuxer {
    /// En till som redan känner till spåren, för att läsa på en annan plats.
    fn fork(&self) -> Self;
    /// Nästa byte ligger här i filen.
    fn at(&mut self, _offset: u64) {}
}

impl Unindexed for TsDemuxer {
    fn fork(&self) -> Self {
        self.fork()
    }
}

pub struct TsFile<D = TsDemuxer> {
    inner: D,
    /// Det som spelas, medan slutet undersöks.
    paused: Option<(D, u64)>,
    length: u64,
    mode: Mode,
    /// Var nästa byte ligger, och var vi hoppade in.
    offset: u64,
    landed: u64,
    jump: Option<u64>,
    zero: Option<u64>,
    duration: Option<u64>,
    /// Den senaste tiden för bild och ljud som har lämnats ut.
    latest: u64,
    /// Slutet är undersökt, även om inget hittades.
    ended: bool,
    /// Platser i filen med känd tid, i ordning.
    known: Vec<(u64, u64)>,
    jumps: u32,
    held: VecDeque<Packet>,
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
            zero: None,
            duration: None,
            latest: 0,
            ended: false,
            known: Vec::new(),
            jumps: 0,
            held: VecDeque::new(),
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

    /// Tiden från filens början.
    fn time(&self, pts: u64) -> u64 {
        let time = pts.wrapping_sub(self.zero.unwrap_or(0)) % WRAP;
        if time >= WRAP - SLACK { 0 } else { time }
    }

    fn give(&mut self, mut packet: Packet) {
        packet.pts = packet.pts.map(|pts| self.time(pts));
        if let Some(time) = packet.pts.filter(|_| self.lasts(&packet)) {
            self.latest = self.latest.max(time);
        }
        self.out.push_back(packet);
    }

    fn note(&mut self, offset: u64, time: u64) {
        let at = self.known.partition_point(|k| k.0 < offset);
        // Tiderna ska växa med platsen, annars hjälper de inte.
        let fits = at.checked_sub(1).is_none_or(|b| self.known[b].1 < time) && self.known.get(at).is_none_or(|k| k.0 > offset && k.1 > time);
        if fits && self.known.len() < MOST_KNOWN {
            self.known.insert(at, (offset, time));
        }
    }

    fn go(&mut self, offset: u64) {
        (self.offset, self.landed, self.jump) = (offset, offset, Some(offset));
        self.inner.discontinuity();
        self.inner.at(offset);
        while self.inner.next_packet().is_some() {}
        self.held.clear();
        self.held_bytes = 0;
    }

    /// Tar hand om det som läsaren har fått ut. `end` är filens slut.
    fn sort(&mut self, end: bool) {
        // Efter ett hopp hör det som ligger kvar till en annan plats.
        while self.jump.is_none() && let Some(packet) = self.inner.next_packet() {
            self.one(packet);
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
            _ => {}
        }
    }

    fn one(&mut self, packet: Packet) {
        let (counts, lasts) = (self.counts(&packet), self.lasts(&packet));
        match &mut self.mode {
            Mode::Start => {
                self.held.push_back(packet);
                let seen = |t: &Track| self.held.iter().any(|p| p.track == t.id && p.pts.is_some());
                if self.inner.tracks().iter().filter(|t| t.codec.is_video() || is_sound(t.codec)).all(seen) {
                    self.settle();
                }
            }
            Mode::Play => {
                let time = packet.pts.filter(|_| counts).map(|pts| self.time(pts));
                self.give(packet);
                if !self.ended && time.is_some_and(|t| t >= AHEAD) {
                    self.look_at_the_end(TAIL);
                }
            }
            Mode::Tail { last, .. } => {
                if let Some(pts) = packet.pts.filter(|_| lasts) {
                    last.push(Seen { time: pts, track: packet.track, size: packet.data.len() });
                }
            }
            Mode::Look { goal } => {
                let goal = *goal;
                let Some(pts) = packet.pts.filter(|_| counts) else { return self.held.push_back(packet) };
                let time = self.time(pts);
                self.note(self.landed, time);
                if time <= goal && goal - time <= NEAR || self.jumps >= MOST_JUMPS || self.landed == 0 {
                    self.mode = Mode::Collect { goal, back: BEFORE, key: None };
                    for packet in std::mem::take(&mut self.held) {
                        self.collect(packet, false);
                    }
                    return self.collect(packet, true);
                }
                self.aim(goal, None);
            }
            Mode::Collect { .. } => self.collect(packet, counts),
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
            self.zero = Some((first as i64 + least).rem_euclid(WRAP as i64) as u64);
            self.known = vec![(0, 0)];
        }
        self.mode = Mode::Play;
        self.held_bytes = 0;
        for packet in std::mem::take(&mut self.held) {
            self.give(packet);
        }
    }

    fn look_at_the_end(&mut self, from: u64) {
        let read = self.paused.as_ref().map_or(self.offset, |p| p.1);
        if self.zero.is_none() || self.length <= read {
            return;
        }
        self.ended = true;
        let start = self.length.saturating_sub(from).max(read);
        if self.paused.is_none() {
            let fork = self.inner.fork();
            self.paused = Some((std::mem::replace(&mut self.inner, fork), self.offset));
        }
        self.mode = Mode::Tail { from, last: Vec::new() };
        self.go(start);
    }

    fn tail_done(&mut self) {
        self.inner.finish();
        let Mode::Tail { from, .. } = self.mode else { return };
        while let Some(packet) = self.inner.next_packet() {
            self.one(packet);
        }
        let Mode::Tail { last, .. } = std::mem::replace(&mut self.mode, Mode::Play) else { return };
        let resume = self.paused.as_ref().map_or(self.offset, |p| p.1);
        if last.is_empty() && from < MOST_TAIL && self.length.saturating_sub(from) > resume {
            return self.look_at_the_end(from * 4);
        }
        if let Some(time) = self.end_of(last) {
            self.set_duration(time);
        }
        if let Some((inner, offset)) = self.paused.take() {
            self.inner = inner;
            (self.offset, self.jump) = (offset, Some(offset));
            // Det som redan var läst hämtas nu, för nästa bit kan börja med nya spår.
            while let Some(packet) = self.inner.next_packet() {
                self.give(packet);
            }
        }
    }

    /// Hit räcker filen, när det här är det sista i den.
    fn end_of(&self, last: Vec<Seen>) -> Option<u64> {
        let mut times: Vec<Seen> = last.into_iter().map(|s| Seen { time: self.time(s.time), ..s }).collect();
        times.sort_unstable();
        // En enstaka tokig tid får inte bestämma.
        let middle = times.get(times.len() / 2).map_or(0, |t| t.time);
        times.retain(|t| t.time <= middle + SLACK);
        let last = times.last()?;
        // Det sista paketet räcker så långt som det var till det från det förra i spåret.
        let before = times.iter().rev().skip(1).find(|t| t.track == last.track);
        let step = before.map_or(0, |b| (last.time - b.time).min(SECOND));
        // Men ljudets sista paket är ofta inte fullt.
        let sound = self.inner.tracks().iter().any(|t| t.id == last.track && is_sound(t.codec));
        let part = before.filter(|b| sound && b.size > last.size).map_or(step, |b| step * last.size as u64 / b.size as u64);
        Some(last.time + part)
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
        let at = self.known.partition_point(|k| k.1 <= aim);
        let low = at.checked_sub(1).map_or((0, 0), |at| self.known[at]);
        let mut high = self.known.get(at).copied().unwrap_or((self.length, self.duration.unwrap_or(goal).max(low.1 + 1)));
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

    fn collect(&mut self, packet: Packet, counts: bool) {
        let time = packet.pts.map(|pts| self.time(pts));
        let is_key = counts && is_key(self.codec(&packet), &packet);
        let Mode::Collect { goal, key, .. } = &mut self.mode else { return };
        if counts && let Some(time) = time {
            if time > *goal && (is_key || time - *goal > SECOND) {
                self.keep(packet);
                return self.collected();
            }
            if is_key {
                *key = Some(time);
                // Ljudet kan ligga före bilden det hör till.
                let video: Vec<u32> = self.inner.tracks().iter().filter(|t| t.codec.is_video()).map(|t| t.id).collect();
                let zero = self.zero.unwrap_or(0);
                let mut old = std::mem::take(&mut self.held);
                old.retain(|p| !video.contains(&p.track) && p.pts.is_some_and(|pts| (time..WRAP - SLACK).contains(&(pts.wrapping_sub(zero) % WRAP))));
                self.held_bytes = old.iter().map(|p| p.data.len()).sum();
                self.held = old;
            }
        }
        self.keep(packet);
        if self.held_bytes > MOST_HELD {
            self.collected();
        }
    }

    fn keep(&mut self, packet: Packet) {
        self.held_bytes += packet.data.len();
        self.held.push_back(packet);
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
        for packet in std::mem::take(&mut self.held) {
            self.give(packet);
        }
    }
}

impl<D: Unindexed> Demuxer for TsFile<D> {
    fn push(&mut self, data: &[u8]) {
        self.jump = None;
        self.offset += data.len() as u64;
        self.inner.push(data);
        self.sort(false);
    }

    fn finish(&mut self) {
        self.inner.finish();
        self.sort(true);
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
        self.out.pop_front()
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
        if let Some((inner, _)) = self.paused.take() {
            self.inner = inner;
        }
        self.out.clear();
        self.jumps = 0;
        self.aim(time, None);
    }

    fn rests(&mut self) -> bool {
        if self.jump.is_some() || !matches!(self.mode, Mode::Play) || self.zero.is_none() {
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
            end.discontinuity();
            end.at(length - tail.len() as u64);
            end.push(tail);
            end.finish();
            while let Some(packet) = end.next_packet() {
                if let Some(time) = packet.pts.filter(|_| self.lasts(&packet)) {
                    last.push(Seen { time, track: packet.track, size: packet.data.len() });
                }
            }
        }
        if let Some(time) = self.end_of(last) {
            self.length = length;
            self.ended = true;
            self.set_duration(time);
            return true;
        }
        if tail.is_empty() {
            // Slutet är inte läst, så det blir en gissning efter storleken.
            let part = length as f64 / self.length as f64;
            self.length = length;
            if let Some(duration) = self.duration {
                self.set_duration((duration as f64 * part) as u64);
            }
        }
        false
    }

    fn jump(&mut self) -> Option<u64> {
        self.jump.take()
    }
}
