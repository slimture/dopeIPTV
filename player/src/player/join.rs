//! Joins what comes after an interruption with what came before, so that time only goes forward and
//! nothing is played twice.
use super::SECOND;
use super::clock::Unwrapper;
use crate::demux::{Packet, auto::lane_of};
use std::collections::VecDeque;
use std::hash::{DefaultHasher, Hash, Hasher};

/// How many packets per track we remember: more than a minute.
const REMEMBER: usize = 4096;
/// Gaps smaller than this may remain: the times are probably the same as before.
const HOLE: i64 = SECOND;
/// If the broadcast changes, only rounding may remain.
const ROUNDING: i64 = SECOND / 10;

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Which {
    Video,
    Audio,
}

/// This far ahead in a live stream is a different time, not a gap.
const LEAP: i64 = 10 * SECOND;
/// How close to its place a track ends up that has followed along to the new times.
const SAME: i64 = 3 * SECOND;
/// How much earlier a segment can begin in another quality.
const EARLIER: i64 = 60 * SECOND;
/// The same picture can have times this different in two qualities.
const CLOSE: i64 = SECOND / 100;

/// Recognizes what comes once more after an interruption.
#[derive(Default)]
pub(crate) struct Memory {
    /// Time and content of the latest packets.
    seen: VecDeque<u64>,
    /// After an interruption: can this be something we already have?
    checking: bool,
    /// The latest one that was recognized.
    matched: Option<usize>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Seen {
    New,
    /// Continues exactly where it ended: nothing has happened.
    Onward,
    /// Has already arrived.
    Again,
    /// Without a time it is not possible to know.
    Unsure,
}

impl Memory {
    /// The stream has been fetched again.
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

/// If no more than this is missing it is possible to continue where it ended: the decoder repairs
/// what is missing (`video/hold.rs`). Pictures do not come in the order they are shown, so a little
/// backwards is fine.
const NEAR: std::ops::RangeInclusive<i64> = -SECOND / 5..=SECOND / 2;

#[derive(Default)]
struct Line {
    /// Added to the times of the track. The tracks change time separately.
    offset: i64,
    settled: bool,
    /// The latest time, and how far it was there from the previous one.
    last: Option<i64>,
    step: i64,
    memory: Memory,
    /// The separate stream that the track comes from, if it is on its own.
    lane: Option<usize>,
    /// The next packet is not contiguous with the previous one.
    broken: bool,
    /// It is the same stream, so it can continue where it ended if the clock does.
    same: bool,
    /// Where the segment began, and whether the next packet says it.
    start: Option<i64>,
    starts: bool,
    /// The segment begins again, and everything up to this time is already here.
    until: Option<i64>,
    again: bool,
}

/// How many pieces back it is possible to count the time in.
const PARTS: usize = 1000;

/// A separate stream that is in a piece that the picture has left.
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
    /// How the times were counted in the pieces before this one.
    parts: VecDeque<(Unwrapper, i64)>,
    late: Option<Late>,
    /// A difference larger than this is corrected at the next packet.
    tolerance: Option<i64>,
    /// The next packet should get this time.
    anchor: Option<i64>,
    lines: [Line; 2],
    remember: bool,
    /// A live stream. If the times jump there, it is the source that has changed or started over, and
    /// then time should still only go forward.
    pub smooth: bool,
    /// The list itself says where each segment belongs, so a jump forward is a gap.
    pub placed: bool,
    /// Packets that came once more and were discarded.
    pub repeated: u64,
}

pub struct Joined {
    pub time: Option<i64>,
    pub packet: Packet,
    /// The decoder should start over here.
    pub fresh: bool,
    /// A small piece is missing, but the decoder continues where it was.
    pub onward: bool,
    /// Already here in another quality: the decoder needs it, but it should not be shown.
    pub again: bool,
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

    /// Someone has seeked: nothing from before applies.
    pub fn restart(&mut self) {
        *self = Self { remember: self.remember, smooth: self.smooth, placed: self.placed, repeated: self.repeated, ..Self::default() };
    }

    /// The stream has been fetched again. It can start a little before where it ended.
    pub fn lost(&mut self) {
        self.hole();
        self.lines.iter_mut().for_each(|l| l.memory.lost());
    }

    pub fn hole(&mut self) {
        self.tolerance = Some(HOLE);
        self.lines.iter_mut().for_each(|l| (l.broken, l.same) = (true, true));
    }

    /// Something else starts, with its own times.
    pub fn new_part(&mut self) {
        self.parts.push_back((self.times.clone(), self.offset));
        if self.parts.len() > PARTS {
            self.parts.pop_front();
        }
        self.hole();
        self.tolerance = Some(ROUNDING);
        self.lines.iter_mut().for_each(|l| l.same = false);
    }

    /// A new segment of the picture begins.
    pub fn segment(&mut self) {
        let lane = self.lines[Which::Video as usize].lane;
        for line in self.lines.iter_mut().filter(|l| l.lane == lane) {
            (line.start, line.starts, line.until, line.again) = (None, true, None, false);
        }
    }

    /// Should the next picture say whether the decoding can start at it?
    pub fn awaits_start(&self) -> bool {
        self.lines[Which::Video as usize].starts
    }

    /// The segment begins again in another quality. The times are the same as before, if they say so.
    pub fn again(&mut self) {
        self.new_part();
        self.tolerance = None;
        let lane = self.lines[Which::Video as usize].lane;
        for line in self.lines.iter_mut().filter(|l| l.lane == lane && l.last.is_some()) {
            (line.until, line.again, line.starts) = (line.last, true, false);
        }
    }

    /// Something else in the picture's own stream, which has already come in the other quality.
    pub fn is_again(&self, track: u32, time: i64) -> bool {
        let line = &self.lines[Which::Video as usize];
        lane_of(track) == line.lane && line.until.is_some_and(|until| time <= until)
    }

    /// The separate stream `lane` is this many pieces behind the picture. Zero is caught up.
    pub fn behind(&mut self, lane: usize, parts: usize) {
        let part = self.parts.len().checked_sub(parts).and_then(|at| self.parts.get(at));
        self.late = part.map(|(times, offset)| Late { lane, times: times.clone(), offset: *offset, broken: true });
        let line = &mut self.lines[Which::Audio as usize];
        (line.broken, line.same) = (true, false);
    }

    /// Gives the packet its time, if it belongs to a stream that is behind.
    pub fn place_late(&mut self, packet: &mut Packet) -> bool {
        let Some(late) = self.late.as_mut().filter(|l| lane_of(packet.track) == Some(l.lane)) else { return false };
        if let Some(pts) = packet.pts {
            // A time before zero cannot be heard, and only comes at the start.
            packet.pts = Some((late.times.unwrap(pts) + late.offset).max(0) as u64);
            packet.placed = true;
        }
        packet.discontinuity |= std::mem::take(&mut late.broken);
        true
    }

    /// Starts over, where the time `raw` in the stream is `time`.
    pub fn place(&mut self, raw: u64, time: i64) {
        self.restart();
        self.offset = time - self.times.unwrap(raw);
    }

    pub fn at(&mut self, time: i64) {
        self.anchor = Some(time);
    }

    /// `None` when the packet has already come once.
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
                Seen::Unsure => return None, // One picture at most.
            }
        }
        // A sound track that is chosen starts a little before where we are. It is the same clock anyway.
        let lane = lane_of(packet.track);
        line.settled &= std::mem::replace(&mut line.lane, lane) == lane;
        let broken = std::mem::take(&mut line.broken);
        if let Some(pts) = packet.pts.filter(|_| std::mem::take(&mut line.again)) {
            let raw = self.times.unwrap(pts);
            let from = line.start.or(line.until).unwrap_or(0);
            // In DASH the segments can be longer in the other quality, and then it begins earlier.
            if !(from - EARLIER..=from + HOLE).contains(&(raw + self.offset)) {
                self.offset = from - raw;
            }
            (line.offset, line.settled) = (self.offset, true);
        }
        let before = (line.last, line.offset, line.same && self.anchor.is_none());
        packet.discontinuity |= broken;
        let time = packet.pts.map(|pts| self.time(which, pts));
        let line = &mut self.lines[which as usize];
        if let Some(time) = time.filter(|_| line.starts) {
            // In TS the last picture of the previous segment comes first, when the next one begins.
            let begins = packet.keyframe;
            line.start = line.start.filter(|_| !begins).or(Some(time));
            line.starts = !begins;
        }
        let again = line.until.is_some_and(|until| time.is_none_or(|time| time <= until + CLOSE));
        if again && which == Which::Audio {
            line.broken = broken;
            return None;
        }
        let near = which == Which::Video
            && before.2
            && self.lines[which as usize].offset == before.1
            && time.zip(before.0).is_some_and(|(time, last)| NEAR.contains(&(time - last)));
        Some(Joined { time, packet, fresh: broken && !near, onward: broken && near, again })
    }

    /// The time of something that accompanies the picture and the sound, without controlling them. `None`
    /// until they have shown how the times should be counted.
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
        // If the other track has already got there, only a piece of this one is missing.
        let there = self.lines[1 - which as usize].last;
        let line = &mut self.lines[which as usize];
        if let (true, false, Some(last)) = (self.smooth, !line.settled, line.last) {
            let expected = last + line.step;
            let off = |offset: i64| raw + offset - expected;
            let jumps = |offset| off(offset) < -HOLE || off(offset) > LEAP && !self.placed;
            let missing = off(line.offset) > LEAP && there.is_some_and(|there| (raw + line.offset - there).abs() <= SAME);
            if jumps(line.offset) && !missing {
                // If the other track has already jumped there the same times apply.
                if jumps(self.offset) || off(self.offset).abs() > SAME {
                    self.offset = expected - raw;
                }
                line.offset = self.offset;
            }
        } else {
            (line.offset, line.settled) = (self.offset, true);
        }
        let time = raw + line.offset;
        // Pictures do not come in the order they are shown.
        if line.last.is_none_or(|last| time > last || last - time > HOLE && line.until.is_none()) {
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
        // Starts over at 60 and continues exactly where it ended.
        let after = feed(&mut join, 60..110, 0);
        assert_eq!((after.len(), after[0], join.repeated), (10, (200_000, false), 40));
        join.lost();
        // A small gap of five packets shows as it is.
        let after = feed(&mut join, 115..120, 0);
        assert_eq!((after[0], after[1]), ((230_000, true), (232_000, false)));
        // The same data again without an interruption is not our concern.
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
                // The sound is 0.2 s behind the picture, and so changes later.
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
        // The picture gets to yet another piece in the meantime, and notices nothing.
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
        // The picture gets the same offset as the sound.
        let picture = join.take(Which::Video, packet(5_000_004_500, 1)).unwrap();
        assert_eq!((picture.time, picture.fresh), (Some(208_500), true));
        join.at(90_000);
        assert_eq!(feed(&mut join, 7..8, 0)[0].0, 90_000);
    }
}
