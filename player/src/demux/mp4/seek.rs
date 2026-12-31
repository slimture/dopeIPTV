//! Seeking in a file. We work out where to read, the caller reads.
//!
//! An ordinary file has everything needed in `moov`. In a fragmented file an index is used (`sidx`
//! first or `mfra` last), otherwise the file is halved until the right fragment is found. From there
//! only the headers are read until the right key frame is found.
use super::boxes::Fields;
use super::codec::Medium;
use super::fragment::{self, Part};
use super::header::{Edit, key_shown_by};
use super::{Mode, Mp4Demuxer, NEAR, Stream, TICKS};

const FIRST_STEP_BACK: u64 = 4 << 20;
const MOST_PROBED: u64 = 4 << 20;
/// We remember the positions of this many fragments.
const MAX_MARKS: usize = 1 << 16;
const MAX_SOUNDS: usize = 64;
/// The audio starts this long before the picture.
const SOUND_BEFORE: i64 = TICKS / 10;

/// A fragment whose position we know.
struct Mark {
    offset: u64,
    time: i64,
    /// From an index: no fragment lies between this one and the next.
    exact: bool,
}

/// A fragment to land on, and the clocks of the tracks there.
#[derive(Clone)]
pub(super) struct Spot {
    offset: u64,
    clocks: Vec<i64>,
}

#[derive(Default)]
pub struct Seeking {
    /// The caller should go here.
    pub jump: Option<u64>,
    pub(super) step: Step,
    /// In 90 kHz.
    target: i64,
    /// The length of the file, when the caller knows it.
    length: Option<u64>,
    marks: Vec<Mark>,
    first: Option<u64>,
    index_done: bool,
    /// The fragments do not say when they start, so all of them must be gone through.
    untimed: bool,
    /// Picture and audio are in separate fragments.
    pub(super) split: bool,
    /// The audio must start where the picture starts, not only at the target.
    whole: bool,
}

#[derive(Default)]
pub(super) enum Step {
    #[default]
    Idle,
    /// The header of the file has not been read yet.
    Header,
    /// The last box, which says where the index starts.
    Tail { length: u64 },
    Index,
    Probe { low: u64, high: u64, at: u64 },
    /// Searching for the key frame and the audio, from a fragment and onward.
    Scan { from: u64, key: Option<(Spot, i64)>, sounds: Vec<(Spot, i64)>, back: u64 },
    /// Not found from `before`: go further back.
    Back { before: u64, back: u64 },
    Land { gate: Option<i64>, clocks: Vec<i64> },
    /// Not a seek, but a look at the end to find the length.
    Length(super::length::Look),
}

impl Seeking {
    /// Is a seek in progress? Then no packets are handed out.
    pub fn active(&self) -> bool {
        !matches!(self.step, Step::Idle | Step::Header)
    }
}

impl Mp4Demuxer {
    pub(super) fn start_seek(&mut self, time: u64, length: Option<u64>, whole: bool) {
        if self.forward {
            return;
        }
        self.leave_end();
        self.out.clear();
        self.seeking.target = i64::try_from(time).unwrap_or(i64::MAX).min(1 << 60);
        (self.seeking.length, self.seeking.whole) = (length, whole);
        self.seeking.step = Step::Header;
        if self.tracks.is_empty() || self.fragmented && self.seeking.first.is_none() && !self.in_tables() {
            return;
        }
        self.plan();
    }

    /// Is the time in `moov`, and not in a fragment?
    fn in_tables(&self) -> bool {
        let Some(main) = self.main() else { return !self.fragmented };
        let stream = &self.streams[main];
        let end = stream.table.time(stream.table.count);
        !self.fragmented || stream.table.count > 0 && self.seeking.target < stream.ticks(end, &stream.edits[0])
    }

    /// `moov` has been read. Has someone already asked for a seek?
    pub(super) fn movie_found(&mut self) {
        if matches!(self.seeking.step, Step::Header) && self.in_tables() {
            self.plan();
        }
    }

    pub(super) fn forget_index(&mut self) {
        let step = if matches!(self.seeking.step, Step::Header) { Step::Header } else { Step::Idle };
        let Seeking { target, length, whole, .. } = self.seeking;
        self.seeking = Seeking { step, target, length, whole, ..Seeking::default() };
    }

    /// The track that seeking goes by: preferably the picture.
    pub(super) fn main(&self) -> Option<usize> {
        self.pick(Medium::Video).or_else(|| self.pick(Medium::Audio))
    }

    pub(super) fn pick(&self, medium: Medium) -> Option<usize> {
        let all = || (0..self.streams.len()).filter(|&at| {
            let stream = &self.streams[at];
            stream.medium == medium && stream.readable && stream.known
        });
        all().find(|&at| self.tracks[at].default).or_else(|| all().next())
    }

    fn plan(&mut self) {
        for stream in &mut self.streams {
            (stream.next, stream.gate, stream.fresh, stream.lost) = (None, None, false, true);
            stream.runs.clear();
        }
        (self.limit, self.cut_at) = (None, None);
        self.seeking.jump = None;
        if self.in_tables() {
            self.seeking.step = Step::Idle;
            return self.plan_tables();
        }
        // The samples in `moov` are all before.
        self.streams.iter_mut().for_each(|s| s.edit = s.edits.len());
        (self.mode, self.resume) = (Mode::Walk, None);
        let first = self.seeking.first.unwrap_or(0);
        if self.main().is_none() || self.seeking.untimed {
            return self.scan(first, FIRST_STEP_BACK);
        }
        let indexed = self.seeking.marks.iter().any(|m| m.exact);
        if !std::mem::replace(&mut self.seeking.index_done, true)
            && !indexed
            && let Some(length) = self.seeking.length.filter(|&l| l > first + 16)
        {
            return self.leave(length - 16, Step::Tail { length });
        }
        let marks = &self.seeking.marks;
        let after = marks.partition_point(|m| m.time <= self.seeking.target);
        let low = after.checked_sub(1).map(|at| &marks[at]);
        let high = marks.get(after).map(|m| m.offset).or(self.seeking.length);
        match (low, high) {
            (Some(low), _) if low.exact => self.scan(low.offset, FIRST_STEP_BACK),
            (low, Some(high)) => self.narrow(low.map_or(first, |l| l.offset), high),
            (low, None) => self.scan(low.map_or(first, |l| l.offset), FIRST_STEP_BACK),
        }
    }

    fn plan_tables(&mut self) {
        let mut target = self.seeking.target;
        let main = self.main();
        let named = self.chapters.last().is_none_or(|c| c.title.is_some());
        if let Some(main) = main.filter(|&m| self.streams[m].medium == Medium::Video) {
            let (key, shown) = self.streams[main].go_to(target).unwrap_or((target, None));
            // If the pictures are far apart there must still be audio from the first one.
            target = target.min(if self.seeking.whole { key } else { shown.unwrap_or(target).max(target - 10 * TICKS) });
        }
        for (at, (stream, track)) in self.streams.iter_mut().zip(&self.tracks).enumerate() {
            if stream.titles.is_some() {
                // If there was no time to read the names it is done now, if they are stored together.
                stream.edit = if stream.titles == Some(true) && !named { 0 } else { stream.edits.len() };
                stream.place = stream.table.find(stream.edits.first().map_or(0, |e| e.first));
                continue;
            }
            if Some(at) == main && stream.medium == Medium::Video {
                continue;
            }
            let roll = (track.seek_pre_roll / 1_000_000 * 90) as i64;
            let before = if stream.medium == Medium::Audio { SOUND_BEFORE.max(roll) } else { 0 };
            stream.go_to(target - before);
        }
        self.streams.iter_mut().for_each(Stream::prepare);
        let first = self.streams.iter().filter_map(|s| s.next.as_ref()).map(|n| n.sample.offset).min();
        (self.mode, self.resume) = (Mode::Free, self.fragmented.then_some(self.movie_end));
        if let Some(first) = first {
            self.go(first);
        }
    }

    /// Jumps as part of the search.
    fn leave(&mut self, offset: u64, step: Step) {
        self.go(offset);
        self.searching = matches!(step, Step::Probe { .. } | Step::Back { .. });
        self.seeking.step = step;
    }

    fn narrow(&mut self, low: u64, high: u64) {
        if high <= low.saturating_add(NEAR) {
            return self.scan(low, FIRST_STEP_BACK);
        }
        let at = low + (high - low) / 2;
        self.leave(at, Step::Probe { low, high, at });
    }

    fn scan(&mut self, from: u64, back: u64) {
        if Some(from) == self.seeking.first {
            self.streams.iter_mut().for_each(|s| s.clock = s.table.time(s.table.count));
        }
        self.leave(from, Step::Scan { from, key: None, sounds: Vec::new(), back });
    }

    fn step_back(&mut self, before: u64, back: u64) {
        let first = self.seeking.first.unwrap_or(0);
        let at = before.saturating_sub(back);
        let back = back.saturating_mul(2);
        if at <= first { self.scan(first, back) } else { self.leave(at, Step::Back { before, back }) }
    }

    /// Is everything after this fragment later than what we are looking for, according to the index? Only
    /// when the next entry in it follows right after this one, so that nothing unknown lies between.
    fn next_is_later(&self, offset: u64, parts: &[Part]) -> bool {
        /// Room for the small boxes there can be between two fragments.
        const BETWEEN: u64 = 1 << 10;
        if self.seeking.split {
            return false;
        }
        let Some(end) = parts.iter().flat_map(|p| &p.runs).map(|r| r.end().0).max() else { return false };
        let marks = &self.seeking.marks;
        let next = marks.get(marks.partition_point(|m| m.offset <= offset));
        next.is_some_and(|m| m.exact && m.time > self.seeking.target && m.offset >= end && m.offset - end < BETWEEN)
    }

    /// The fragment to start from is here.
    fn land(&mut self, gate: Option<i64>) {
        self.seeking.step = Step::Idle;
        let main = self.main();
        for (at, stream) in self.streams.iter_mut().enumerate() {
            stream.lost = true;
            stream.gate = gate.filter(|_| stream.medium == Medium::Video || Some(at) == main);
        }
    }

    /// We have seen enough: land, or search earlier in the file. `here` is the fragment whose header was
    /// just read, if it can be used right away. True when it is the one to start from.
    fn scanned(&mut self, here: Option<u64>) -> bool {
        let Step::Scan { from, key, sounds, back } = std::mem::take(&mut self.seeking.step) else { return false };
        let begins = key.as_ref().map(|k| k.1).filter(|_| self.seeking.whole).unwrap_or(self.seeking.target);
        let sound = sounds.into_iter().rev().find(|s| s.1 <= begins - SOUND_BEFORE).map(|s| s.0);
        let silent = sound.is_none() && self.seeking.split && self.pick(Medium::Audio).is_some();
        if (key.is_none() || silent) && self.seeking.first.is_some_and(|f| from > f) {
            self.step_back(from, back);
            return false;
        }
        // The picture before the first fragment can be in `moov`.
        if key.is_none() && self.main().is_some_and(|m| self.streams[m].table.count > 0) {
            self.plan_tables();
            return false;
        }
        let gate = key.as_ref().map(|k| k.1);
        let spots = key.map(|k| k.0).into_iter().chain(sound);
        match spots.min_by_key(|s| s.offset) {
            Some(spot) if here == Some(spot.offset) => {
                self.streams.iter_mut().zip(spot.clocks).for_each(|(s, clock)| s.clock = clock);
                self.land(gate);
                return true;
            }
            Some(spot) => self.leave(spot.offset, Step::Land { gate, clocks: spot.clocks }),
            None => {
                let clocks = self.streams.iter().map(|s| s.table.time(s.table.count)).collect();
                self.leave(from, Step::Land { gate, clocks });
            }
        }
        false
    }

    /// A header for a fragment. True when it was only read for the search.
    pub(super) fn fragment_seen(&mut self, offset: u64, parts: &[Part]) -> bool {
        self.seeking.first.get_or_insert(offset);
        if matches!(self.seeking.step, Step::Header) {
            self.plan();
            return true;
        }
        if self.looks_at_end() {
            self.end_part(offset, parts);
            return true;
        }
        let part = |at: Option<usize>| {
            let stream = &self.streams[at?];
            let part = parts.iter().find(|p| p.track == stream.id)?;
            let first = part.runs.first()?.next()?;
            Some((part.timed, stream.ticks(first.decode, &stream.edits[0])))
        };
        let main = self.main();
        let time = part(main);
        let sound = self.pick(Medium::Audio);
        let heard = part(sound);
        self.seeking.split |= sound.is_some() && (time.is_none() || heard.is_none());
        let target = self.seeking.target;
        match &mut self.seeking.step {
            Step::Idle | Step::Header | Step::Tail { .. } | Step::Index | Step::Length(_) => {
                if let Some((true, time)) = time {
                    self.mark(offset, time, false);
                }
                false
            }
            &mut Step::Probe { low, high, at } => {
                match time {
                    _ if offset >= high => self.narrow(low, at),
                    // The fragment only has other things: look at the next one.
                    None => {}
                    Some((false, _)) => {
                        self.seeking.untimed = true;
                        self.plan();
                    }
                    Some((true, time)) => {
                        self.mark(offset, time, false);
                        if time <= target { self.narrow(offset, high) } else { self.narrow(low, at) }
                    }
                }
                true
            }
            &mut Step::Back { before, back } => {
                if offset < before { self.scan(offset, back) } else { self.step_back(before, back) }
                true
            }
            Step::Scan { key, sounds, .. } => {
                let spot = || Spot { offset, clocks: self.streams.iter().map(|s| s.clock).collect() };
                if let Some((_, time)) = heard.filter(|h| h.1 <= target - SOUND_BEFORE) {
                    // Only the last one before each key frame can be needed.
                    if sounds.len() > 1 && (sounds.len() > MAX_SOUNDS || key.as_ref().is_some_and(|k| sounds[1].1 <= k.1 - SOUND_BEFORE)) {
                        sounds.remove(0);
                    }
                    sounds.push((spot(), time));
                }
                let stream = main.map(|m| &self.streams[m]);
                for (run, stream) in parts.iter().filter_map(|p| Some((p, stream.filter(|s| s.id == p.track)?))) {
                    if let Some(time) = run.runs.iter().filter_map(|r| stream.key_in(r, target)).max() {
                        *key = Some((spot(), time));
                    }
                }
                for part in parts {
                    if let Some(stream) = self.streams.iter_mut().find(|s| s.id == part.track) {
                        stream.clock = part.end;
                    }
                }
                if time.is_some_and(|(_, time)| time > target) || main.is_none() {
                    self.scanned(None);
                    return true;
                }
                // With an index there is no need to fetch the next one to see that it is later.
                if self.next_is_later(offset, parts) {
                    return !self.scanned(Some(offset));
                }
                true
            }
            Step::Land { gate, clocks } => {
                let (gate, clocks) = (*gate, std::mem::take(clocks));
                self.land(gate);
                // Without times of their own they are counted from the clocks, and then the header must be read
                // again.
                if parts.iter().any(|p| !p.timed) && self.streams.iter().zip(&clocks).any(|(s, c)| s.clock != *c) {
                    self.streams.iter_mut().zip(&clocks).for_each(|(s, c)| s.clock = *c);
                    self.leave(offset, Step::Land { gate, clocks });
                    return true;
                }
                false
            }
        }
    }

    fn mark(&mut self, offset: u64, time: i64, exact: bool) {
        let marks = &mut self.seeking.marks;
        let at = marks.partition_point(|m| m.offset < offset);
        if let Some(known) = marks.get_mut(at).filter(|m| m.offset == offset) {
            known.exact |= exact;
            return;
        }
        // Times that go backward would make the list useless.
        let fits = (at == 0 || marks[at - 1].time <= time) && marks.get(at).is_none_or(|m| m.time >= time);
        if fits {
            marks.insert(at, Mark { offset, time, exact });
        }
        if marks.len() > MAX_MARKS {
            let mut keep = false;
            marks.retain(|_| {
                keep = !keep;
                keep
            });
            marks.iter_mut().for_each(|m| m.exact = false);
        }
    }

    pub(super) fn segments(&mut self, data: &[u8]) {
        let Some(found) = fragment::segments(data, self.position) else { return };
        let Some(main) = self.main() else { return };
        let stream = &self.streams[main];
        if found.track != stream.id {
            return;
        }
        let ticks = |time: u64| {
            let own = u128::from(time) * u128::from(stream.timescale) / u128::from(found.timescale);
            stream.ticks(own.min(1 << 60) as i64, &stream.edits[0])
        };
        let end = ticks(found.end);
        let marks: Vec<_> = found.entries.iter().map(|&(time, offset)| (ticks(time), offset)).collect();
        // An index with a single fragment comes before each fragment, and says nothing about the rest.
        let whole = marks.len() > 1;
        if whole && self.fragmented && end > 0 {
            self.stated = self.stated.max(Some(end as u64));
        }
        if self.forward {
            return;
        }
        for (time, offset) in marks {
            self.mark(offset, time, whole);
        }
        if whole && self.fragmented && end > 0 {
            self.duration = Some(self.duration.unwrap_or(0).max(end as u64));
        }
    }

    pub(super) fn random_access(&mut self, data: &[u8]) {
        self.length.open = false; // The index is written last, so the file is finished.
        if self.looks_at_end() {
            return self.end_index(data);
        }
        if !matches!(self.seeking.step, Step::Index) {
            return;
        }
        if let Some(main) = self.main() {
            let stream = &self.streams[main];
            let entries: Vec<_> = fragment::random_access(data, stream.id)
                .into_iter()
                .map(|(time, offset)| (stream.ticks(time.min(1 << 60) as i64, &stream.edits[0]), offset))
                .collect();
            for (time, offset) in entries {
                self.mark(offset, time, true);
            }
        }
        self.plan();
    }

    /// `mfro`: how long the index is.
    pub(super) fn tail(&mut self, data: &[u8]) {
        let Step::Tail { length } = self.seeking.step else { return };
        let size = Fields::full(data).and_then(|(_, _, mut f)| f.u32()).map(u64::from);
        match size.filter(|&s| s >= 16 && s < length) {
            Some(size) => self.leave(length - size, Step::Index),
            None => self.plan(),
        }
    }

    /// Was there something other than expected where we jumped?
    pub(super) fn wrong_landing(&mut self, kind: &[u8]) -> bool {
        let wrong = match self.seeking.step {
            Step::Tail { .. } => kind != b"mfro",
            Step::Index => kind != b"mfra",
            _ => false,
        };
        if wrong {
            self.plan();
        }
        wrong
    }

    /// The fragments can be large. Better to try earlier than to read for long: from that fragment the
    /// search goes forward anyway.
    pub(super) fn far_from_probe(&mut self) -> bool {
        let far = match &self.seeking.step {
            Step::Probe { at, .. } => self.position > at.saturating_add(MOST_PROBED),
            Step::Length(look) => look.is_past(self.position),
            _ => false,
        };
        far && self.end_reached()
    }

    /// End of data. During a seek that is also an answer.
    pub(super) fn end_reached(&mut self) -> bool {
        match self.seeking.step {
            Step::Idle | Step::Header => return false,
            Step::Length(_) => return self.end_seen(),
            Step::Tail { .. } | Step::Index => self.plan(),
            Step::Probe { low, at, .. } => self.narrow(low, at),
            Step::Scan { .. } => drop(self.scanned(None)),
            Step::Back { before, back } => self.step_back(before, back),
            Step::Land { .. } => {
                self.seeking.step = Step::Idle;
                return false;
            }
        }
        true
    }
}

impl Stream {
    /// Sets the table to a time in the film: at the key frame before for picture. Gives the time of that
    /// one and of the picture shown at `target`.
    fn go_to(&mut self, target: i64) -> Option<(i64, Option<i64>)> {
        self.gate = None;
        let after = self.edits.partition_point(|e| self.ticks(e.media, e) <= target);
        self.edit = after.saturating_sub(1);
        let edit: Edit = *self.edits.get(self.edit)?;
        let mut time = self.media(target, &edit);
        if let Some(length) = edit.length {
            time = time.min(edit.media + length - 1);
        }
        let last = edit.last.saturating_sub(1).max(edit.first);
        let (sample, shown) = if self.medium == Medium::Video {
            let key = key_shown_by(&self.table, time, edit.first).min(last);
            let near = self.table.at(time.saturating_sub(self.table.least_shift.into())).min(last);
            // It is enough to look at the latest ones: pictures do not change places further than that.
            let shown = (near.saturating_sub(64).max(key)..=near).map(|s| self.table.show(s)).filter(|&s| s <= time).max();
            (key, shown.map(|s| self.ticks(s, &edit)))
        } else {
            // TrueHD also has key frames.
            let near = self.table.at(time);
            (self.table.aligned(self.table.key_before(near).unwrap_or(0)).clamp(edit.first, last), None)
        };
        self.place = self.table.find(sample);
        Some((self.ticks(self.table.show(sample), &edit), shown))
    }

    /// The last key frame in a fragment shown at or before `target`.
    fn key_in(&self, run: &fragment::Run, target: i64) -> Option<i64> {
        let mut run = run.clone();
        let mut best = None;
        while let Some(sample) = run.next() {
            run.pass(&sample);
            let pts = self.ready(sample, &self.edits[0]).map(|r| r.pts);
            if sample.key || self.medium != Medium::Video {
                best = best.max(pts.filter(|&p| p <= target));
            }
        }
        best
    }
}
