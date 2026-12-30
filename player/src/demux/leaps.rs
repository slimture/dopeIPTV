//! When the clock in a TS file starts over or jumps: each part gets its own start, so that the time
//! still runs evenly. A jump only counts when several packets in a row follow the new clock, because
//! a single crazy time is just broken.
use super::Packet;
use super::ts_file::{SECOND, SLACK, WRAP};
use std::collections::VecDeque;

const S: i64 = SECOND as i64;
/// This far back is a new clock, and not just the order of the pictures.
pub(super) const BACK: i64 = S;
/// This far ahead is a new clock, if no other track has filled the time.
pub(super) const LEAP: i64 = 10 * S;
/// This many packets must follow the new clock, with at most this far between them.
const SURE: u32 = 4;
const CLOSE: i64 = 5 * S / 2;
/// A track may go on this far in the old one. After that, the other one has jumped alone.
const ALONE: i64 = 3 * S;
/// Further apart than this they are two jumps, even if they go to the same time.
const SPAN: u64 = 2 << 20;
/// This many times are enough to see how far it is between two pictures.
const RECENT: usize = 8;
/// The audio can be this far after the picture in the file.
const LAG: u64 = 256 << 10;
/// This much may wait for a decision.
const MOST_HELD: usize = 8 << 20;
const MOST_WAITING: usize = 2000;

/// A part with its own clock.
#[derive(Clone, Copy, Debug)]
pub(super) struct Part {
    /// Here the new clock has certainly started, and before `early` it certainly has not.
    pub at: u64,
    pub early: u64,
    /// The time where the old clock would have continued, and what the new one says there.
    pub from: u64,
    pub to: u64,
    /// The same place counted from the start of the file.
    pub start: i64,
    /// The position is computed from the size, because the jump has not been found.
    pub guess: bool,
}

/// The clocks of the file. The first is counted from `zero`.
#[derive(Default)]
pub(super) struct Parts {
    pub zero: Option<u64>,
    /// All parts except the first. Usually none.
    pub list: Vec<Part>,
}

/// The difference between two times, which is negative only when it is small.
fn since(pts: u64, from: u64) -> i64 {
    let time = pts.wrapping_sub(from) % WRAP;
    if time >= WRAP - SLACK { time as i64 - WRAP as i64 } else { time as i64 }
}

impl Parts {
    /// The time from the start of the file, according to the clock in that part.
    pub fn time(&self, part: usize, pts: u64) -> i64 {
        match part.checked_sub(1).and_then(|n| self.list.get(n)) {
            Some(part) => part.start + since(pts, part.to),
            None => since(pts, self.zero.unwrap_or(0)),
        }
    }

    pub fn last(&self) -> usize {
        self.list.len()
    }

    /// The part that starts at `offset` at the latest.
    pub fn at(&self, offset: u64) -> usize {
        self.list.partition_point(|p| p.at <= offset)
    }

    /// The part for a time that was read just after `offset`. Right at a jump the time decides.
    pub fn find(&self, offset: u64, pts: u64) -> usize {
        let part = self.at(offset);
        match self.list.get(part) {
            Some(next) if next.early <= offset && (self.time(part + 1, pts) - next.start).abs() < (self.time(part, pts) - next.start).abs() => part + 1,
            _ => part,
        }
    }

    /// Does the time belong to the previous part, although it is just after the jump? The audio is often
    /// a little after the picture in the file.
    pub fn lags(&self, part: usize, offset: u64, pts: u64) -> bool {
        let Some(new) = part.checked_sub(1).map(|n| self.list[n]).filter(|p| offset < p.at + 2 * (p.at - p.early) + LAG) else { return false };
        let old = self.time(part - 1, pts) - new.start;
        (-S..2 * S).contains(&old) && old.abs() < (self.time(part, pts) - new.start).abs()
    }

    /// A jump after `part`. False when it was already known.
    fn add(&mut self, part: usize, new: Part) -> bool {
        if let Some(next) = self.list.get(part) {
            let here = next.early.saturating_sub(SPAN)..next.at + SPAN;
            if !next.guess && here.contains(&new.at) && since(new.to.wrapping_add(SLACK / 2), next.to).abs_diff(SLACK as i64 / 2) <= SECOND {
                return false;
            }
            if next.guess && !new.guess {
                self.list.remove(part);
            }
        }
        self.list.insert(part, new);
        for n in part..self.list.len() {
            self.list[n].start = self.time(n, self.list[n].from);
        }
        true
    }

    /// A jump that cannot be found, somewhere between two positions.
    pub fn suppose(&mut self, from: (u64, i64), to: (u64, u64), start: i64) {
        let part = self.at(from.0);
        // The old clock at `start`.
        let base = part.checked_sub(1).map_or((self.zero.unwrap_or(0), 0), |n| (self.list[n].to, self.list[n].start));
        let old = (base.0 as i64 + start - base.1).rem_euclid(WRAP as i64) as u64;
        self.add(part, Part { at: to.0, early: from.0, from: old, to: to.1, start, guess: true });
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum Kind {
    /// The track that leads: the picture, or the audio when there is none.
    Lead,
    Other,
    /// Text and other things, which may never decide.
    Sparse,
}

#[derive(Clone)]
struct Line {
    track: u32,
    part: usize,
    raw: u64,
    last: i64,
    /// The latest times, in the order they came.
    recent: VecDeque<i64>,
    /// This is how far it was between the two latest. A slide show always goes in large steps.
    gap: i64,
    /// From here the time has run without interruption.
    since: i64,
}

impl Line {
    fn new(track: u32, part: usize, raw: u64, time: i64) -> Self {
        Self { track, part, raw, last: time, recent: VecDeque::from([time]), gap: 0, since: time }
    }

    /// How long a packet lasts. Pictures come out of order, so the smallest distance between two is what
    /// counts.
    fn step(&self) -> i64 {
        let mut recent: Vec<i64> = self.recent.iter().copied().collect();
        recent.sort_unstable();
        recent.windows(2).map(|w| w[1] - w[0]).filter(|gap| *gap > 0).min().unwrap_or(0).min(S / 5)
    }

    fn fits(&self, time: i64) -> bool {
        (-BACK..=LEAP.max(2 * self.gap)).contains(&(time - self.last))
    }

    fn follow(&mut self, raw: u64, time: i64) {
        self.recent.push_back(time);
        if self.recent.len() > RECENT {
            self.recent.pop_front();
        }
        // Pictures do not come in the order they are shown.
        if time > self.last || self.last - time > BACK {
            if !self.fits(time) {
                self.since = time;
                self.recent = VecDeque::from([time]);
            }
            self.gap = time - self.last;
            (self.raw, self.last) = (raw, time);
        }
    }
}

/// Packets in a row that follow another clock.
struct Run {
    track: u32,
    lead: bool,
    count: u32,
    first: u64,
    newest: u64,
    /// Where in the file it started.
    early: u64,
    at: u64,
    /// This many have continued in the old one since then.
    old: u32,
}

/// The packets wait until it is clear whether the clock has jumped.
struct Doubt {
    held: Vec<(Packet, Kind)>,
    bytes: usize,
    lines: Vec<Line>,
    runs: Vec<Run>,
    /// Tracks that go in large steps from the start, and whether it turned out to be a broken time.
    slides: Vec<u32>,
    broken: bool,
}

/// A packet with its position counted from the start of the file.
pub(super) struct Placed {
    pub packet: Packet,
    pub time: Option<i64>,
    pub part: usize,
}

/// Follows the tracks through the file, in the order the packets are stored.
#[derive(Default)]
pub(super) struct Flow {
    /// The part that the leading track is in.
    part: usize,
    /// Where we are, until some track has shown it.
    near: Option<i64>,
    lines: Vec<Line>,
    doubt: Option<Doubt>,
    out: VecDeque<Placed>,
    /// The jumps are not counted at all.
    still: bool,
}

impl Flow {
    /// `leaps` is false for files where the clock is always one and the same.
    pub fn new(leaps: bool) -> Self {
        Self { still: !leaps, ..Self::default() }
    }

    /// Starts over at another position, in that part.
    pub fn start(&mut self, part: usize, near: Option<i64>) {
        *self = Self { part, near, still: self.still, ..Self::default() };
    }

    pub fn doubts(&self) -> bool {
        self.doubt.is_some()
    }

    /// It has come this far without doubt.
    pub fn front(&self) -> Option<i64> {
        self.lines.iter().filter(|l| l.part == self.part).map(|l| l.last).max()
    }

    pub fn next(&mut self) -> Option<Placed> {
        self.out.pop_front()
    }

    /// `place` is where in the file the packet may have started, and where it was completed.
    pub fn take(&mut self, packet: Packet, kind: Kind, place: (u64, u64), parts: &mut Parts) {
        if self.still {
            let time = packet.pts.map(|pts| parts.time(0, pts));
            return self.out.push_back(Placed { packet, time, part: 0 });
        }
        if self.doubt.is_some() {
            return self.wait(packet, kind, place, parts);
        }
        if let Some(pts) = packet.pts.filter(|_| kind != Kind::Sparse) && self.leaps(packet.track, pts, place.1, parts) {
            self.doubt = Some(Doubt { held: Vec::new(), bytes: 0, lines: self.lines.clone(), runs: Vec::new(), slides: Vec::new(), broken: false });
            return self.wait(packet, kind, place, parts);
        }
        self.give(packet, kind, place.1, parts);
    }

    /// Does the time not fit any clock that applies now?
    fn leaps(&self, track: u32, pts: u64, offset: u64, parts: &Parts) -> bool {
        let Some(line) = self.lines.iter().find(|l| l.track == track) else {
            // A new track is compared with the others.
            let time = parts.time(self.pick(pts, offset, parts), pts);
            return self.front().is_some_and(|front| (time - front).abs() > LEAP);
        };
        if (line.part..=self.part).any(|part| line.fits(parts.time(part, pts))) {
            return false;
        }
        // If another track has gone all the way there it is only a gap in this one.
        let time = parts.time(line.part, pts);
        let ahead = time - line.last;
        ahead < 0 || !self.lines.iter().any(|l| l.track != track && l.part == line.part && l.since <= line.last + S && l.last > time - ahead / 2)
    }

    /// The part for a track that has not been seen before, or for text.
    fn pick(&self, pts: u64, offset: u64, parts: &Parts) -> usize {
        let Some(front) = self.front().or(self.near) else { return if parts.lags(self.part, offset, pts) { self.part - 1 } else { self.part } };
        let near = self.part.saturating_sub(1)..=(self.part + 1).min(parts.at(offset).max(self.part));
        // Equally close: the one that applies now.
        near.min_by_key(|part| ((parts.time(*part, pts) - front).abs(), part.abs_diff(self.part))).unwrap_or(self.part)
    }

    /// Hands out the packet in the part where it fits best.
    fn give(&mut self, packet: Packet, kind: Kind, offset: u64, parts: &Parts) {
        let Some(pts) = packet.pts else {
            return self.out.push_back(Placed { packet, time: None, part: self.part });
        };
        let picked = self.pick(pts, offset, parts);
        let now = self.part;
        let line = self.lines.iter_mut().find(|l| l.track == packet.track);
        let part = line.as_ref().map_or(picked, |line| (line.part..=now).find(|part| line.fits(parts.time(*part, pts))).unwrap_or(line.part));
        let time = parts.time(part, pts);
        match line {
            Some(line) => {
                line.part = part;
                line.follow(pts, time);
            }
            None if kind != Kind::Sparse => self.lines.push(Line::new(packet.track, part, pts, time)),
            None => {}
        }
        self.out.push_back(Placed { packet, time: Some(time), part });
    }

    fn wait(&mut self, packet: Packet, kind: Kind, place: (u64, u64), parts: &mut Parts) {
        let now = self.part;
        let Some(doubt) = &mut self.doubt else { return };
        if let Some(pts) = packet.pts.filter(|_| kind != Kind::Sparse) {
            let line = doubt.lines.iter_mut().find(|l| l.track == packet.track);
            let run = doubt.runs.iter_mut().find(|r| r.track == packet.track);
            let known = line.and_then(|line| {
                let part = (line.part..=now).find(|part| line.fits(parts.time(*part, pts)))?;
                line.part = part;
                line.follow(pts, parts.time(part, pts));
                Some(())
            });
            match run {
                Some(run) if known.is_some() => run.old += 1,
                Some(run) if (-BACK..=CLOSE).contains(&since(pts, run.newest)) => {
                    run.count += 1;
                    if since(pts, run.newest) > 0 {
                        run.newest = pts;
                    }
                    if since(pts, run.first) < 0 {
                        run.first = pts;
                    }
                }
                _ if known.is_some() => {}
                Some(run) => {
                    // Yet another time, so the previous one was not a clock.
                    doubt.broken = true;
                    let new = doubt.lines.iter().any(|l| l.track == packet.track && l.recent.len() < SURE as usize);
                    if new && since(pts, run.newest) < WRAP as i64 / 2 {
                        doubt.slides.push(packet.track);
                    }
                }
                None => {
                    doubt.runs.push(Run { track: packet.track, lead: kind == Kind::Lead, count: 1, first: pts, newest: pts, early: place.0, at: place.1, old: 0 });
                }
            }
        }
        doubt.bytes += packet.data.len();
        doubt.held.push((packet, kind));
        doubt.runs.retain(|r| r.old < 2);
        let led = doubt.held.iter().any(|h| h.1 == Kind::Lead);
        let gone = doubt.lines.iter().zip(&self.lines).any(|(now, begun)| now.last - begun.last > ALONE);
        let full = doubt.bytes > MOST_HELD || doubt.held.len() > MOST_WAITING;
        if doubt.runs.iter().any(|r| r.lead && r.count >= SURE) || full && !led {
            self.settle(parts);
        } else if doubt.runs.is_empty() || doubt.broken || full || gone {
            self.release(parts);
        }
    }

    /// The clock has jumped, if there is something that shows it.
    pub fn settle(&mut self, parts: &mut Parts) {
        let Some(doubt) = &self.doubt else { return };
        if let Some(run) = doubt.runs.iter().filter(|r| r.count >= SURE).max_by_key(|r| (r.lead, r.count)) {
            // If the track changes number at the same time it continues where the others ended.
            let line = doubt.lines.iter().find(|l| l.track == run.track).or(doubt.lines.iter().max_by_key(|l| l.last));
            if let Some(line) = line {
                let from = (line.raw + line.step() as u64) % WRAP;
                parts.add(line.part, Part { at: run.at, early: run.early, from, to: run.first, start: 0, guess: false });
                self.part = line.part + 1;
            }
        }
        self.release(parts);
    }

    /// What was waiting is handed out as it is.
    pub fn release(&mut self, parts: &Parts) {
        let Some(doubt) = self.doubt.take() else { return };
        let odd: Vec<u32> = doubt.runs.iter().filter(|r| r.count >= SURE).map(|r| r.track).chain(doubt.slides).collect();
        for (packet, kind) in doubt.held {
            let track = packet.track;
            let before = self.lines.iter().find(|l| l.track == track).cloned();
            self.give(packet, kind, u64::MAX, parts);
            // A single crazy time does not change where the track is.
            if let Some(before) = before.filter(|_| !odd.contains(&track))
                && let Some(line) = self.lines.iter_mut().find(|l| l.track == track)
                && line.part == before.part && !before.fits(line.last)
            {
                *line = before;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const VIDEO: u32 = 1;
    const AUDIO: u32 = 2;
    const TEXT: u32 = 3;

    /// Sends the packets through the clocks and gives track, time and clock for each.
    fn run(packets: &[(u32, u64)]) -> (Vec<(u32, i64, u64)>, Parts) {
        let mut parts = Parts { zero: Some(packets[0].1), ..Parts::default() };
        let mut flow = Flow::new(true);
        for (n, &(track, pts)) in packets.iter().enumerate() {
            let kind = [Kind::Lead, Kind::Other, Kind::Sparse][track as usize - 1];
            let place = (n as u64 * 1000, n as u64 * 1000 + 1000);
            flow.take(Packet { track, pts: Some(pts % WRAP), ..Packet::default() }, kind, place, &mut parts);
        }
        flow.settle(&mut parts);
        let out = std::iter::from_fn(|| flow.next()).map(|p| (p.packet.track, p.time.unwrap(), p.packet.pts.unwrap())).collect();
        (out, parts)
    }

    /// Picture at 25 per second, audio half a second later in the file, and one text per second.
    fn film(seconds: std::ops::Range<u64>, clock: impl Fn(u32, u64) -> Option<u64>) -> Vec<(u32, u64)> {
        let mut out = Vec::new();
        for n in seconds.start * 25..seconds.end * 25 {
            let time = n * 3600;
            out.extend(clock(VIDEO, time).map(|t| (VIDEO, t)));
            out.extend(time.checked_sub(45_000).and_then(|t| Some((AUDIO, clock(AUDIO, t)?))));
            if n % 25 == 10 {
                out.extend(clock(TEXT, time).map(|t| (TEXT, t)));
            }
        }
        out
    }

    #[test]
    fn alla_spar_foljer_med_over_ett_hopp() {
        for to in [0, 7 * SECOND, 500 * SECOND, WRAP - 3 * SECOND] {
            let half = 20 * SECOND;
            let real = film(0..40, |_, t| Some(t));
            let hopped = film(0..40, |_, t| Some(if t < half { 1000 * SECOND + t } else { to + t - half }));
            let (out, parts) = run(&hopped);
            assert_eq!((parts.last(), out.len()), (1, real.len()), "{to}");
            assert!(out.iter().zip(&real).all(|(a, b)| a.0 == b.0 && a.1 == b.1 as i64), "{to}");
            // A position some way before the jump, right at it, and after.
            let part = parts.list[0];
            assert!(part.early < part.at && parts.find(0, 1000 * SECOND) == 0 && parts.find(part.at, to) == 1);
            assert!(parts.lags(1, part.at, 1020 * SECOND + 9000) && !parts.lags(1, part.at, to + 9000), "{to}");
            assert_eq!((parts.find(part.early, 1020 * SECOND - 3600), parts.find(part.early, to)), (0, 1), "{to}");
        }
    }

    #[test]
    fn trasiga_tider_och_hal_ar_inga_hopp() {
        let check = |name: &str, clock: &dyn Fn(u32, u64) -> Option<u64>| {
            let packets = film(0..60, clock);
            let (out, parts) = run(&packets);
            assert_eq!((parts.last(), out.len()), (0, packets.len()), "{name}");
            assert!(out.iter().zip(&packets).all(|(a, b)| (a.0, a.2) == (b.0, b.1 % WRAP) && a.1 == since(b.1, 0)), "{name}");
        };
        check("som det ska", &|_, t| Some(t));
        // A few single ones, separately and in a row, in each track.
        for track in [VIDEO, AUDIO] {
            check("tokiga tider", &|t, time| Some(if t == track && time % (7 * SECOND) < 7200 { time * 977 % WRAP } else { time }));
            check("hål", &|t, time| (t != track || !(15 * SECOND..40 * SECOND).contains(&time)).then_some(time));
            check("börjar sent", &|t, time| (t != track || time == 0 || time > 30 * SECOND).then_some(time));
        }
        check("bilder sällan", &|t, time| (t != VIDEO || time % (15 * SECOND) == 0).then_some(time));
        let alone = |time: u64| time.is_multiple_of(15 * SECOND);
        check("bara bilder, och sällan", &|t, time| (t == VIDEO && alone(time)).then_some(time));
        check("ljudet har egen klocka", &|t, time| Some(if t == AUDIO && time > 30 * SECOND { time + 4000 * SECOND } else { time }));
    }

    #[test]
    fn hopp_hittas_i_vilken_ordning_som_helst() {
        // Three parts of 100 s that all start at zero. The last jump is found first.
        let mut parts = Parts { zero: Some(0), ..Parts::default() };
        let part = |at: u64| Part { at, early: at - 1000, from: 100 * SECOND, to: 0, start: 0, guess: false };
        assert!(parts.add(0, part(20_000_000)));
        assert_eq!(parts.time(1, 50 * SECOND), 150 * S);
        assert!(parts.add(0, part(10_000_000)), "samma tid, men på en annan plats");
        assert!(!parts.add(0, part(10_500_000)), "det är redan känt");
        assert_eq!([0, 1, 2].map(|n| parts.time(n, 50 * SECOND)), [50 * S, 150 * S, 250 * S]);
        // A guess gives way when the real jump is found.
        let mut parts = Parts { zero: Some(0), ..Parts::default() };
        parts.suppose((5_000_000, 50 * S), (15_000_000, 50 * SECOND), 150 * S);
        assert_eq!((parts.at(12_000_000), parts.time(1, 60 * SECOND)), (0, 160 * S));
        assert!(parts.add(0, part(10_000_000)) && parts.last() == 1);
        assert_eq!(parts.time(1, 50 * SECOND), 150 * S);
    }
}
