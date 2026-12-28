//! Skarvar ihop det som kommer efter ett avbrott med det som kom före, så
//! att tiden bara går framåt och inget spelas två gånger.
use super::SECOND;
use super::clock::Unwrapper;
use crate::demux::{Packet, auto::lane_of};
use std::collections::VecDeque;
use std::hash::{DefaultHasher, Hash, Hasher};

/// Så många paket per spår kommer vi ihåg: över en minut.
const REMEMBER: usize = 4096;
/// Mindre hål än så får stå kvar: tiderna är troligen desamma som förut.
const HOLE: i64 = SECOND;
/// Byter sändningen är det bara avrundning som får stå kvar.
const ROUNDING: i64 = SECOND / 10;

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Which {
    Video,
    Audio,
}

/// Så långt framåt i en sändning är en annan tid, inte ett hål.
const LEAP: i64 = 10 * SECOND;
/// Så nära sin plats hamnar ett spår som har följt med till de nya tiderna.
const SAME: i64 = 3 * SECOND;

/// Känner igen det som kommer en gång till efter ett avbrott.
#[derive(Default)]
pub(crate) struct Memory {
    /// Tid och innehåll för de senaste paketen.
    seen: VecDeque<u64>,
    /// Efter ett avbrott: kan det här vara något vi redan har?
    checking: bool,
    /// Det senaste som kändes igen.
    matched: Option<usize>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Seen {
    New,
    /// Fortsätter precis där det tog slut: inget har hänt.
    Onward,
    /// Har redan kommit.
    Again,
    /// Utan tid går det inte att veta.
    Unsure,
}

impl Memory {
    /// Strömmen är hämtad på nytt.
    pub fn lost(&mut self) {
        self.checking = !self.seen.is_empty();
        self.matched = None;
    }

    pub fn look(&mut self, packet: &Packet) -> Seen {
        let mark = mark(packet);
        let mut result = Seen::New;
        if self.checking {
            let Some(mark) = mark else { return Seen::Unsure };
            let next = self.matched.map_or(0, |m| m + 1);
            let found = match self.seen.get(next) {
                Some(seen) if *seen == mark && self.matched.is_some() => Some(next),
                _ => self.seen.iter().rposition(|s| *s == mark).filter(|at| *at >= next),
            };
            if found.is_some() {
                self.matched = found;
                return Seen::Again;
            }
            self.checking = false;
            if self.matched.is_some_and(|m| m + 1 == self.seen.len()) {
                result = Seen::Onward;
            }
        }
        if let Some(mark) = mark {
            self.seen.push_back(mark);
            if self.seen.len() > REMEMBER {
                self.seen.pop_front();
            }
        }
        result
    }
}

/// Fattas inte mer än så här går det att fortsätta där det slutade: avkodaren lagar det som
/// saknas (`video/hold.rs`). Bilder kommer inte i den ordning de visas, så lite bakåt går bra.
const NEAR: std::ops::RangeInclusive<i64> = -SECOND / 5..=SECOND / 2;

#[derive(Default)]
struct Line {
    /// Läggs till spårets tider. Spåren byter tid var för sig.
    offset: i64,
    settled: bool,
    /// Den senaste tiden, och hur långt det var dit från den förra.
    last: Option<i64>,
    step: i64,
    memory: Memory,
    /// Den egna strömmen som spåret kommer ur, om det ligger för sig.
    lane: Option<usize>,
    /// Nästa paket hänger inte ihop med det förra.
    broken: bool,
    /// Det är samma ström, så det kan fortsätta där det slutade om klockan gör det.
    same: bool,
}

/// Så många stycken bakåt går det att räkna tiden i.
const PARTS: usize = 1000;

/// En egen ström som ligger i ett stycke som bilden har lämnat.
struct Late {
    lane: usize,
    times: Unwrapper,
    offset: i64,
    broken: bool,
}

#[derive(Default)]
pub struct Join {
    times: Unwrapper,
    offset: i64,
    /// Hur tiderna räknades i styckena före det här.
    parts: VecDeque<(Unwrapper, i64)>,
    late: Option<Late>,
    /// Större skillnad än så rättas vid nästa paket.
    tolerance: Option<i64>,
    /// Nästa paket ska få den här tiden.
    anchor: Option<i64>,
    lines: [Line; 2],
    remember: bool,
    /// En sändning. Hoppar tiderna där är det källan som har bytts eller börjat om,
    /// och då ska tiden ändå bara gå framåt.
    pub smooth: bool,
    /// Listan säger själv var varje bit hör hemma, så ett hopp framåt är ett hål.
    pub placed: bool,
    /// Paket som kom en gång till och kastades.
    pub repeated: u64,
}

pub struct Joined {
    pub time: Option<i64>,
    pub packet: Packet,
    /// Avkodaren ska börja om här.
    pub fresh: bool,
    /// Det fattas en liten bit, men avkodaren fortsätter där den var.
    pub onward: bool,
}

fn mark(packet: &Packet) -> Option<u64> {
    let mut hasher = DefaultHasher::new();
    (packet.pts?, &packet.data).hash(&mut hasher);
    Some(hasher.finish())
}

impl Join {
    pub fn new(remember: bool) -> Self {
        Self { remember, ..Self::default() }
    }

    /// Någon har spolat: inget från före gäller.
    pub fn restart(&mut self) {
        *self = Self { remember: self.remember, smooth: self.smooth, placed: self.placed, repeated: self.repeated, ..Self::default() };
    }

    /// Strömmen är hämtad på nytt. Den kan börja lite före där den slutade.
    pub fn lost(&mut self) {
        self.hole();
        self.lines.iter_mut().for_each(|l| l.memory.lost());
    }

    pub fn hole(&mut self) {
        self.tolerance = Some(HOLE);
        self.lines.iter_mut().for_each(|l| (l.broken, l.same) = (true, true));
    }

    /// Något annat börjar, med sina egna tider.
    pub fn new_part(&mut self) {
        self.parts.push_back((self.times.clone(), self.offset));
        if self.parts.len() > PARTS {
            self.parts.pop_front();
        }
        self.hole();
        self.tolerance = Some(ROUNDING);
        self.lines.iter_mut().for_each(|l| l.same = false);
    }

    /// Den egna strömmen `lane` är så många stycken efter bilden. Noll är ikapp.
    pub fn behind(&mut self, lane: usize, parts: usize) {
        let part = self.parts.len().checked_sub(parts).and_then(|at| self.parts.get(at));
        self.late = part.map(|(times, offset)| Late { lane, times: times.clone(), offset: *offset, broken: true });
        let line = &mut self.lines[Which::Audio as usize];
        (line.broken, line.same) = (true, false);
    }

    /// Ger paketet dess tid, om det hör till en ström som ligger efter.
    pub fn place_late(&mut self, packet: &mut Packet) -> bool {
        let Some(late) = self.late.as_mut().filter(|l| lane_of(packet.track) == Some(l.lane)) else { return false };
        if let Some(pts) = packet.pts {
            // En tid före noll går inte att höra, och kommer bara i början.
            packet.pts = Some((late.times.unwrap(pts) + late.offset).max(0) as u64);
            packet.placed = true;
        }
        packet.discontinuity |= std::mem::take(&mut late.broken);
        true
    }

    /// Börjar om, där tiden `raw` i strömmen är `time`.
    pub fn place(&mut self, raw: u64, time: i64) {
        self.restart();
        self.offset = time - self.times.unwrap(raw);
    }

    pub fn at(&mut self, time: i64) {
        self.anchor = Some(time);
    }

    /// `None` när paketet redan har kommit en gång.
    pub fn take(&mut self, which: Which, mut packet: Packet) -> Option<Joined> {
        let line = &mut self.lines[which as usize];
        if self.remember {
            match line.memory.look(&packet) {
                Seen::New => {}
                Seen::Onward => (line.broken, packet.discontinuity) = (false, false),
                Seen::Again => {
                    self.repeated += 1;
                    return None;
                }
                Seen::Unsure => return None, // En bild som mest.
            }
        }
        // Ett ljud som väljs börjar lite före där vi är. Det är samma klocka ändå.
        let lane = lane_of(packet.track);
        line.settled &= std::mem::replace(&mut line.lane, lane) == lane;
        let broken = std::mem::take(&mut line.broken);
        let before = (line.last, line.offset, line.same && self.anchor.is_none());
        packet.discontinuity |= broken;
        let time = packet.pts.map(|pts| self.time(which, pts));
        let near = which == Which::Video
            && before.2
            && self.lines[which as usize].offset == before.1
            && time.zip(before.0).is_some_and(|(time, last)| NEAR.contains(&(time - last)));
        Some(Joined { time, packet, fresh: broken && !near, onward: broken && near })
    }

    /// Tiden för något som följer med bilden och ljudet, utan att styra dem.
    /// `None` tills de har visat hur tiderna ska räknas.
    pub fn follow(&self, pts: u64) -> Option<i64> {
        let settled = self.anchor.is_none() && self.tolerance.is_none();
        settled.then(|| self.times.clone().unwrap(pts) + self.offset)
    }

    fn time(&mut self, which: Which, pts: u64) -> i64 {
        let raw = self.times.unwrap(pts);
        let settling = self.anchor.is_some() || self.tolerance.is_some();
        if settling {
            self.lines.iter_mut().for_each(|l| l.settled = false);
        }
        if let Some(anchor) = self.anchor.take() {
            self.offset = anchor - raw;
            self.tolerance = None;
        }
        if let Some(tolerance) = self.tolerance.take() {
            let end = |line: &Line| line.last.map(|last| last + line.step);
            let expected = end(&self.lines[which as usize]).or(self.lines.iter().filter_map(end).max());
            if let Some(expected) = expected && (raw + self.offset - expected).abs() > tolerance {
                self.offset = expected - raw;
            }
        }
        // Har det andra spåret redan kommit dit fattas det bara en bit av det här.
        let there = self.lines[1 - which as usize].last;
        let line = &mut self.lines[which as usize];
        if let (true, false, Some(last)) = (self.smooth, !line.settled, line.last) {
            let expected = last + line.step;
            let off = |offset: i64| raw + offset - expected;
            let jumps = |offset| off(offset) < -HOLE || off(offset) > LEAP && !self.placed;
            let missing = off(line.offset) > LEAP && there.is_some_and(|there| (raw + line.offset - there).abs() <= SAME);
            if jumps(line.offset) && !missing {
                // Har det andra spåret redan hoppat dit gäller samma tider.
                if jumps(self.offset) || off(self.offset).abs() > SAME {
                    self.offset = expected - raw;
                }
                line.offset = self.offset;
            }
        } else {
            (line.offset, line.settled) = (self.offset, true);
        }
        let time = raw + line.offset;
        // Bilder kommer inte i den ordning de visas.
        if line.last.is_none_or(|last| time > last || last - time > HOLE) {
            line.step = line.last.map_or(0, |last| (time - last).clamp(0, SECOND / 5));
            line.last = Some(time);
        }
        time
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn packet(pts: u64, data: u8) -> Packet {
        Packet { pts: Some(pts), data: vec![data; 10], ..Packet::default() }
    }

    fn feed(join: &mut Join, range: std::ops::Range<u64>, offset: u64) -> Vec<(i64, bool)> {
        range
            .filter_map(|i| join.take(Which::Audio, packet(i * 2000 + offset, i as u8)))
            .map(|j| (j.time.unwrap(), j.fresh))
            .collect()
    }

    #[test]
    fn det_som_kommer_igen_kastas() {
        let mut join = Join::new(true);
        assert_eq!(feed(&mut join, 0..100, 0).len(), 100);
        join.lost();
        // Börjar om vid 60 och fortsätter precis där det tog slut.
        let after = feed(&mut join, 60..110, 0);
        assert_eq!((after.len(), after[0], join.repeated), (10, (200_000, false), 40));
        join.lost();
        // Ett litet hål på fem paket syns som det är.
        let after = feed(&mut join, 115..120, 0);
        assert_eq!((after[0], after[1]), ((230_000, true), (232_000, false)));
        // Samma data igen utan avbrott är inte vår sak.
        assert_eq!(feed(&mut join, 115..120, 0).len(), 5);
    }

    #[test]
    fn tiden_gar_framat_nar_kallan_byts() {
        for (from, to) in [(450_000_000u64, 0u64), (0, 900_000_000), (900_000, 450_000)] {
            let mut join = Join::new(true);
            join.smooth = true;
            let mut out = [Vec::new(), Vec::new()];
            let mut send = |which: Which, pts: u64| {
                let data = vec![pts as u8, which as u8];
                out[which as usize].push(join.take(which, Packet { pts: Some(pts), data, ..Packet::default() }).unwrap().time.unwrap());
            };
            for n in 0..100 {
                // Ljudet ligger 0,2 s efter bilden, och byter alltså senare.
                let at = |n: u64| if n < 50 { from + n * 3600 } else { to + (n - 50) * 3600 };
                send(Which::Video, at(n));
                if n >= 5 {
                    send(Which::Audio, at(n - 5));
                }
            }
            for times in &out {
                assert!(times.windows(2).all(|w| w[1] - w[0] == 3600), "{from} {to}: {times:?}");
            }
            assert_eq!(out[0][60], out[1][60], "bild och ljud hör fortfarande ihop");
        }
    }

    #[test]
    fn ett_langt_hal_i_det_ena_ar_inte_en_ny_klocka() {
        for holed in [Which::Audio, Which::Video] {
            let other = if holed == Which::Audio { Which::Video } else { Which::Audio };
            let mut join = Join::new(true);
            join.smooth = true;
            let mut send = |which: Which, n: u64| {
                let data = vec![n as u8, (n >> 8) as u8, which as u8];
                join.take(which, Packet { pts: Some(n * 3600), data, ..Packet::default() }).unwrap().time.unwrap()
            };
            for n in 0..1000 {
                assert_eq!(send(other, n), n as i64 * 3600);
                if !(100..600).contains(&n) {
                    assert_eq!(send(holed, n), n as i64 * 3600);
                }
            }
        }
    }

    #[test]
    fn ett_valt_ljud_som_borjar_tidigare_ar_ingen_ny_klocka() {
        use crate::demux::auto::id_of;
        let mut join = Join::new(true);
        join.smooth = true;
        let mut send = |lane: usize, n: u64| {
            let packet = Packet { track: id_of(lane), ..packet(n * 3600, (n + lane as u64 * 100) as u8) };
            join.take(Which::Audio, packet).unwrap().time.unwrap()
        };
        (0..100).for_each(|n| assert_eq!(send(1, n), n as i64 * 3600));
        (40..100).for_each(|n| assert_eq!(send(2, n), n as i64 * 3600));
        assert_eq!(send(2, 10), 100 * 3600, "men i samma ström har tiden börjat om");
    }

    #[test]
    fn ett_ljud_som_ligger_efter_raknas_som_forr() {
        use crate::demux::auto::id_of;
        let mut join = Join::new(true);
        let late = |join: &mut Join, pts: u64| {
            let mut packet = Packet { track: id_of(2), ..packet(pts, 9) };
            join.place_late(&mut packet).then_some((packet.pts.unwrap() as i64, packet.discontinuity))
        };
        feed(&mut join, 0..100, 900_000);
        join.new_part();
        assert_eq!(feed(&mut join, 0..3, 5_000_000_000)[0], (1_100_000, true));
        assert_eq!(late(&mut join, 910_000), None);
        join.behind(2, 1);
        assert_eq!((late(&mut join, 910_000), late(&mut join, 912_000)), (Some((910_000, true)), Some((912_000, false))));
        // Bilden kommer till ännu ett stycke under tiden, och märker inget.
        assert_eq!(feed(&mut join, 3..4, 5_000_000_000)[0], (1_106_000, true));
        join.new_part();
        assert_eq!(feed(&mut join, 0..1, 0)[0], (1_108_000, true));
        assert_eq!(late(&mut join, 914_000), Some((914_000, false)));
        join.behind(2, 1);
        assert_eq!(late(&mut join, 5_000_000_000), Some((1_100_000, true)));
        join.behind(2, 0);
        assert_eq!(late(&mut join, 0), None);
    }

    #[test]
    fn stora_hal_och_nya_tider_fogas_ihop() {
        let mut join = Join::new(true);
        feed(&mut join, 0..100, 0);
        join.lost();
        assert_eq!(feed(&mut join, 400..402, 0), [(200_000, true), (202_000, false)]);
        join.new_part();
        assert_eq!(feed(&mut join, 0..2, 5_000_000_000), [(204_000, true), (206_000, false)]);
        // Bilden får samma förskjutning som ljudet.
        let picture = join.take(Which::Video, packet(5_000_004_500, 1)).unwrap();
        assert_eq!((picture.time, picture.fresh), (Some(208_500), true));
        join.at(90_000);
        assert_eq!(feed(&mut join, 7..8, 0)[0].0, 90_000);
    }
}
