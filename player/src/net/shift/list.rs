//! Pause and seeking in a live stream that comes in segments from a list, further back than the list
//! reaches. The segments are saved separately with everything that belongs to them, so that the
//! reader can start at any of them and choose sound and text.
use super::super::error::{Error, Kind};
use super::super::hls::{Hls, Listed, Place, Role};
use super::super::http::{Client, Note, Options};
use super::super::{Chunk, Feed, cancel::Cancel};
use super::store::{Body, Store};
use super::{LEAST, NAP, SECOND, limits};
use crate::demux::keys::Secret;
use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, Weak};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// The window ends this many target durations from live, as in a list that is not saved.
const FROM_END: f64 = 3.0;
/// This much is fetched ahead as long as the server still has it anyway.
const AHEAD: f64 = 60.0;
/// The segment is fetched this many target durations before it disappears from the server.
const HURRY: f64 = 4.0;
/// Two segments may overlap by this much without it being the same time.
const OVERLAP: f64 = 0.1;
/// A sound track that is chosen during playback starts this little before the position.
const BEFORE: f64 = 0.5;

/// How long we wait for a chosen sound track before another one may play instead.
const PATIENCE: Duration = Duration::from_secs(2);

fn ticks(seconds: f64) -> i64 {
    (seconds * SECOND as f64).round() as i64
}

fn seconds(ticks: i64) -> f64 {
    ticks as f64 / SECOND as f64
}

fn lock<T>(value: &Mutex<T>) -> MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|e| e.into_inner())
}

/// How far a segment has come.
#[derive(Default, Clone, Copy, PartialEq, Eq, Debug)]
enum State {
    /// More is arriving, or that is all there is.
    #[default]
    Coming,
    Whole,
    /// It was too slow and has been given up. Soon it is known whether it comes in a lighter quality.
    Torn,
    /// It comes once more from the beginning, so this one is no longer saved.
    Gone,
}

/// A segment of the picture, the sound or the text.
struct Piece {
    number: u64,
    role: Role,
    lane: usize,
    start: f64,
    end: f64,
    /// How many times something new has started, and something has been skipped, before it.
    parts: u64,
    holes: u64,
    ts: bool,
    head: Option<Arc<Vec<u8>>>,
    shift: Option<i64>,
    key: Option<Secret>,
    /// What has arrived, and whether that is all.
    data: Mutex<(Vec<Arc<Body>>, State)>,
}

impl Piece {
    /// Half the segment, to compare times that are not exact.
    fn half(&self) -> f64 {
        (self.end - self.start) / 2.0
    }

    fn overlap(&self) -> f64 {
        self.half().min(OVERLAP)
    }
}

/// What applies to a separate stream while it is being fetched.
#[derive(Default, Clone)]
struct Lane {
    head: Arc<Vec<u8>>,
    /// The header is not complete yet.
    fresh: bool,
    shift: Option<i64>,
    key: Option<Secret>,
}

/// What the thread with the connection should do.
#[derive(Default)]
struct Orders {
    choose: [Option<(Option<usize>, Option<i64>)>; 2],
    heavy: Option<usize>,
    seek: Option<f64>,
}

struct Ring {
    pieces: VecDeque<Arc<Piece>>,
    store: Store,
    bytes: usize,
    /// The number of the next segment, and the one being fetched now with its number in the list.
    number: u64,
    open: Option<(Arc<Piece>, u64)>,
    /// The one that was given up, until it is known what comes instead.
    torn: Option<(Arc<Piece>, u64)>,
    /// The player can handle a segment beginning once more.
    may_redo: bool,
    parts: u64,
    holes: u64,
    orders: Orders,
    /// From and to what time the server itself still has, and when we learned it.
    server: Option<(f64, f64, Instant)>,
    target: f64,
    speed: Option<u64>,
    listed: Vec<Listed>,
    /// A sound track that has been ordered, and when some of it arrived.
    coming: Option<(usize, Instant)>,
    end: Option<Result<Chunk, Error>>,
    quit: bool,
    /// How far the player has come, and those that record.
    reader: Option<f64>,
    followers: Vec<Weak<AtomicU64>>,
    /// The player's time minus ours. In DASH they are the same.
    apart: f64,
}

pub struct Shared {
    ring: Mutex<Ring>,
    changed: Condvar,
}

impl Shared {
    fn wait<'a>(&self, ring: MutexGuard<'a, Ring>) -> MutexGuard<'a, Ring> {
        self.changed.wait_timeout(ring, NAP).unwrap_or_else(|e| e.into_inner()).0
    }
}

impl Ring {
    fn picture(&self) -> impl DoubleEndedIterator<Item = &Arc<Piece>> {
        self.pieces.iter().filter(|p| p.role == Role::Picture)
    }

    /// From and to what time there is picture.
    fn range(&self) -> Option<(f64, f64)> {
        Some((self.picture().next()?.start, self.picture().next_back()?.end))
    }

    /// Is the picture that is shown then available?
    fn has(&self, time: f64) -> bool {
        self.picture().any(|p| (p.start..p.end + OVERLAP).contains(&time))
    }

    /// What is here and what the server still has, as one.
    fn window(&self) -> Option<(f64, f64)> {
        let (from, to) = self.range()?;
        let to = to - FROM_END * self.target;
        let (from, to) = self.server.map_or((from, to), |(first, last, at)| {
            // The list is never newer than this, and meanwhile the live stream has moved on.
            let gone = (at.elapsed().as_secs_f64() - 2.0 * self.target).max(0.0);
            (if first + gone < to { from.min(first + gone) } else { from }, to.max(last + gone))
        });
        (to - from >= seconds(LEAST)).then_some((from, to))
    }

    /// How many seconds the player has not read yet.
    fn unread(&self) -> f64 {
        self.range().zip(self.reader).map_or(0.0, |((_, end), here)| (end - here).max(0.0))
    }

    /// Does anyone want more now, or is it enough that the server still has it?
    fn is_hungry(&mut self) -> bool {
        self.followers.retain(|f| f.strong_count() > 0);
        let Some((_, end)) = self.range() else { return true };
        let first = self.followers.iter().filter_map(Weak::upgrade).map(|f| f64::from_bits(f.load(Ordering::Relaxed)));
        first.fold(self.reader.unwrap_or(f64::MIN), f64::max) > end - AHEAD
    }

    /// Is there anything for the thread with the connection to do?
    fn is_ordered(&self) -> bool {
        self.orders.choose.iter().any(Option::is_some) || self.orders.seek.is_some()
    }

    fn close(&mut self) {
        if let Some((piece, _)) = self.open.take() {
            self.finish(&piece, State::Whole);
        }
    }

    fn finish(&self, piece: &Piece, state: State) {
        let mut data = lock(&piece.data);
        data.0.last().iter().for_each(|b| self.store.close(b));
        data.1 = state;
    }

    /// May the segment being fetched begin again in another quality? Not if someone who records has begun
    /// to read it.
    fn may_redo(&self) -> bool {
        let read = |piece: &Piece| {
            let mut all = self.followers.iter().filter_map(Weak::upgrade);
            all.any(|f| f64::from_bits(f.load(Ordering::Relaxed)) > piece.start + piece.half())
        };
        self.may_redo && !self.open.as_ref().or(self.torn.as_ref()).is_some_and(|(piece, _)| read(piece))
    }

    /// The segment was given up. The server may lack the lighter one, and then this one continues.
    fn tear(&mut self) {
        if let Some((piece, number)) = self.open.take_if(|(p, _)| p.role == Role::Picture) {
            lock(&piece.data).1 = State::Torn;
            self.torn = Some((piece, number));
        }
    }

    /// Something else came than the one that was given up, so there is no more of it.
    fn settle(&mut self) {
        if let Some((piece, _)) = self.torn.take() {
            self.finish(&piece, State::Whole);
        }
    }

    /// What comes now is the same segment in a lighter quality. The one that was given up is thrown away, so
    /// that only those who are reading it notice anything.
    fn replace(&mut self) {
        self.tear();
        self.close();
        let Some((piece, _)) = self.torn.take() else { return };
        self.pieces.retain(|p| !Arc::ptr_eq(p, &piece));
        let mut data = lock(&piece.data);
        self.bytes = self.bytes.saturating_sub(data.0.iter().map(|b| b.len()).sum());
        data.1 = State::Gone;
    }

    /// What arrived belongs to `place`.
    fn add(&mut self, data: &[u8], place: &Place, lane: &mut Lane) {
        if place.head {
            if !std::mem::replace(&mut lane.fresh, true) {
                lane.head = Arc::default();
            }
            return Arc::make_mut(&mut lane.head).extend_from_slice(data);
        }
        lane.fresh = false;
        if let Some((piece, number)) = self.torn.take_if(|(p, n)| (p.lane, p.role, *n) == (place.lane, place.role, place.number)) {
            self.close();
            lock(&piece.data).1 = State::Coming;
            self.open = Some((piece, number));
        }
        if self.open.as_ref().is_none_or(|(p, n)| (p.lane, p.role, *n) != (place.lane, place.role, place.number)) {
            self.close();
            if place.role == Role::Picture {
                self.settle();
            }
            let piece = Arc::new(Piece {
                number: self.number, role: place.role, lane: place.lane, start: place.start, end: place.start + place.length, parts: self.parts.saturating_sub(place.behind as u64), holes: self.holes,
                ts: data.first() == Some(&0x47), head: Some(lane.head.clone()).filter(|_| place.headed), shift: lane.shift, key: lane.key, data: Mutex::default(),
            });
            self.number += 1;
            self.coming = self.coming.map(|c| if c.0 == place.lane { (c.0, Instant::now()) } else { c });
            self.pieces.push_back(piece.clone());
            self.open = Some((piece, place.number));
        }
        if let Some((piece, _)) = &self.open {
            let mut parts = lock(&piece.data);
            let new = self.store.add(parts.0.last(), data);
            parts.0.extend(new);
        }
        self.bytes += data.len();
        // The time is counted without the oldest: better to keep a little too much than too little.
        let length = |ring: &Self| ring.picture().nth(1).map(|p| p.start).zip(ring.range()).map_or(0.0, |(start, (_, end))| end - start);
        while let long = length(self) && self.pieces.len() > 1 && self.store.is_full(self.bytes, long) {
            if let Some(old) = self.pieces.pop_front() {
                self.torn.take_if(|(piece, _)| Arc::ptr_eq(piece, &old));
                self.bytes -= lock(&old.data).0.iter().map(|b| b.len()).sum::<usize>();
            }
        }
    }
}

/// Where a reader is for one of the three kinds.
#[derive(Default)]
struct Track {
    /// What is chosen. If nothing has been said, what comes applies.
    wanted: Option<Option<usize>>,
    /// The chosen one has not arrived yet, and should start here.
    pending: Option<f64>,
    /// The number of the latest segment, and where it ends.
    seen: Option<u64>,
    time: f64,
    /// The stream that was read last, and what it is called.
    lane: Option<(usize, usize)>,
    head: Option<Arc<Vec<u8>>>,
    shift: Option<i64>,
    key: Option<Secret>,
    /// The piece that has been announced, when it is one that the picture has left.
    part: Option<u64>,
}

/// A position in what is saved, with what the reader has been told.
struct Reader {
    tracks: [Track; 3],
    parts: Option<(u64, u64)>,
    lane: Option<usize>,
    /// Segments with lower numbers are from before a seek.
    floor: u64,
    /// The segment being read, the part of it and the position in the part.
    piece: Option<(Arc<Piece>, usize, usize)>,
    head: Option<(Arc<Vec<u8>>, usize)>,
    say: VecDeque<Chunk>,
    /// A segment that was given up, and the position in it, while it is not known whether there will be more.
    torn: Option<(Arc<Piece>, usize, usize)>,
    /// A segment that was read in part comes again, if the next one of the picture starts here or before.
    redo: Option<f64>,
    /// The number of the latest one that came again.
    again: Option<u64>,
    /// The next segment starts at its time plus this much.
    at: Option<f64>,
}

const ROLES: [Role; 3] = [Role::Sound, Role::Picture, Role::Text];

impl Reader {
    fn new() -> Self {
        let mut this = Self { tracks: Default::default(), floor: 0, parts: None, lane: None, piece: None, head: None, say: VecDeque::new(), torn: None, redo: None, again: None, at: None };
        this.go(f64::MIN, 0);
        this
    }

    /// Reading is now from here, among segments from number `floor`.
    fn go(&mut self, time: f64, floor: u64) {
        (self.floor, self.piece, self.head, self.parts) = (floor, None, None, None);
        self.say.clear();
        (self.torn, self.redo, self.again) = (None, None, None);
        for track in &mut self.tracks {
            (track.time, track.seen, track.pending, track.part) = (time, None, None, None);
        }
    }

    /// To the segment that is shown at `time`, or the first one. The time where it starts.
    fn seek(&mut self, ring: &Ring, time: f64) -> Option<f64> {
        let start = ring.picture().take_while(|p| p.start <= time + 0.001).last().or(ring.picture().next())?.start;
        self.go(start, 0);
        Some(start)
    }

    fn choose(&mut self, text: bool, lane: Option<usize>, now: Option<f64>) {
        let track = &mut self.tracks[if text { Role::Text } else { Role::Sound } as usize];
        track.wanted = Some(lane);
        // Better a little too much of the new sound than a gap.
        let from = now.unwrap_or(track.time) - BEFORE;
        track.pending = lane.filter(|l| track.lane.is_none_or(|t| t.0 != *l)).map(|_| from);
    }

    /// The next segment of one kind.
    fn candidate<'a>(&self, ring: &'a Ring, role: Role) -> Option<&'a Arc<Piece>> {
        let track = &self.tracks[role as usize];
        let wanted = track.wanted.unwrap_or(Some(0).filter(|_| role == Role::Picture));
        if track.wanted == Some(None) {
            return None;
        }
        let coming = |p: &&Arc<Piece>, from: f64| p.end > from + p.overlap() || p.start >= from;
        let all = || ring.pieces.iter().filter(move |p| p.role == role && p.number >= self.floor);
        let new = |p: &&Arc<Piece>| track.seen.is_none_or(|seen| p.number > seen);
        let next = all().filter(new).find(|p| coming(p, track.time));
        // The same time can exist twice, when someone has switched. Then the chosen one is taken.
        let from = track.pending.unwrap_or(track.time);
        let mine = all().filter(|p| Some(p.lane) == wanted && (track.pending.is_some() || new(p))).find(|p| coming(p, from));
        match (mine, next) {
            (Some(mine), Some(next)) if mine.start > next.start + next.half() => Some(next),
            (Some(mine), _) => Some(mine),
            (None, next) => next,
        }
    }

    /// Has it been decided what happens to the segment that was given up?
    fn mend(&mut self) {
        let Some((piece, part, at)) = self.torn.take() else { return };
        let state = lock(&piece.data).1;
        match state {
            State::Torn => self.torn = Some((piece, part, at)),
            State::Coming | State::Whole => self.piece = Some((piece, part, at)),
            State::Gone => {
                self.redo = Some(piece.start + piece.half());
                self.tracks[Role::Picture as usize].time = piece.start;
            }
        }
    }

    /// Opens the next segment, the earliest one. False when there is none.
    fn open(&mut self, ring: &Ring, dash: bool) -> bool {
        self.mend();
        if self.piece.is_some() {
            return true;
        }
        let order = |p: &Piece| (p.parts + p.holes, p.start);
        // Until the picture that was given up has come again, the sound may continue but not go past it.
        let (torn, waits) = (self.torn.is_some(), self.torn.is_some() || self.redo.is_some());
        let early = |p: &Piece| self.parts.is_none_or(|(parts, _)| p.parts <= parts);
        let may = |p: &&Arc<Piece>| if p.role == Role::Picture { !torn } else { !waits || early(p) };
        let all = ROLES.iter().filter_map(|role| self.candidate(ring, *role)).filter(may);
        let Some(piece) = all.reduce(|a, b| if order(b) < order(a) { b } else { a }).cloned() else { return false };
        let track = &mut self.tracks[piece.role as usize];
        let coming = ring.coming.filter(|c| Some(Some(c.0)) == track.wanted && c.0 != piece.lane && c.1.elapsed() < PATIENCE);
        let on_its_way = |lane: usize| ring.pieces.iter().rev().find(|p| p.lane == lane).is_none_or(|p| p.end < piece.start + piece.half());
        if coming.is_some_and(|c| on_its_way(c.0)) && track.pending.is_none() && piece.role == Role::Sound {
            return false; // After a seek there is no old sound to play in the meantime.
        }
        // If the chosen one is not here, the other may play in its place.
        let label = track.wanted.flatten().filter(|_| track.pending.is_none()).unwrap_or(piece.lane);
        if track.lane != Some((piece.lane, label)) {
            if track.lane.is_none_or(|l| l.1 != label) {
                (track.head, track.key) = (None, None);
            }
            track.shift = None;
            track.lane = Some((piece.lane, label));
            // What applied to the previous sound says nothing about this one.
            track.part = Some(u64::MAX).filter(|_| self.parts.is_some_and(|p| p.0 > 0) && piece.role == Role::Sound);
        }
        if track.wanted == Some(Some(piece.lane)) {
            track.pending = None;
        }
        if self.lane != Some(label) {
            self.lane = Some(label);
            self.say.push_back(Chunk::Lane(label));
        }
        if let Some(apart) = self.at.take().filter(|_| !dash) {
            self.say.push_back(Chunk::At(ticks(piece.start + apart)));
        }
        let now = (piece.parts, piece.holes);
        let redo = if piece.role == Role::Picture { self.redo.take() } else { None };
        let again = redo.is_some_and(|last| piece.start <= last);
        // A gap without anything having been said is what was discarded before it was read.
        let gap = track.seen.is_some() && piece.role != Role::Text && piece.start > track.time + piece.half().max(1.0);
        match self.parts {
            Some((parts, _)) if now.0 > parts && again => {
                self.again = Some(piece.number);
                self.say.push_back(Chunk::Again);
            }
            Some((parts, _)) if now.0 > parts => self.say.push_back(Chunk::New),
            Some((_, holes)) if now.1 > holes || gap => self.say.push_back(Chunk::Skipped),
            _ => {}
        }
        let most = self.parts.map_or(now, |p| (p.0.max(now.0), p.1.max(now.1)));
        self.parts = Some(most);
        // A sound track chosen afterwards can be in a piece that the picture has left.
        let part = Some(piece.parts).filter(|p| *p < most.0 && piece.role == Role::Sound);
        if track.part != part {
            track.part = part;
            self.say.push_back(Chunk::Behind((most.0 - piece.parts) as usize));
        }
        if piece.shift.is_some() && track.shift != piece.shift {
            track.shift = piece.shift;
            self.say.extend(piece.shift.map(Chunk::Shift));
        }
        if track.key != piece.key {
            track.key = piece.key;
            self.say.push_back(Chunk::Key(piece.key));
        }
        let same = track.head.as_ref().zip(piece.head.as_ref()).is_some_and(|(a, b)| Arc::ptr_eq(a, b));
        if !same {
            self.head = piece.head.clone().map(|head| (head, 0));
            track.head = piece.head.clone();
        }
        (track.seen, track.time) = (Some(piece.number), piece.end);
        self.piece = Some((piece, 0, 0));
        true
    }

    /// `None` when nothing has arrived.
    fn read(&mut self, ring: MutexGuard<'_, Ring>, dash: bool, out: &mut [u8]) -> Option<Chunk> {
        loop {
            if let Some(chunk) = self.say.pop_front() {
                return Some(chunk);
            }
            if let Some((head, at)) = &mut self.head {
                let count = (head.len() - *at).min(out.len());
                out[..count].copy_from_slice(&head[*at..*at + count]);
                *at += count;
                if *at == head.len() {
                    self.head = None;
                }
                if count > 0 {
                    return Some(Chunk::Data(count));
                }
                continue;
            }
            let Some((piece, part, at)) = &mut self.piece else {
                if !self.open(&ring, dash) {
                    return None;
                }
                continue;
            };
            let data = lock(&piece.data);
            let (last, state) = (*part + 1 >= data.0.len(), data.1);
            let body = data.0.get(*part).cloned();
            drop(data);
            let count = body.as_ref().map_or(0, |body| body.len().saturating_sub(*at).min(out.len()));
            let Some(body) = body.filter(|_| count > 0) else {
                match state {
                    _ if !last => (*part, *at) = (*part + 1, 0),
                    State::Coming => return None,
                    State::Whole => {
                        self.piece = None;
                        return Some(Chunk::Segment);
                    }
                    // The position stays, because more can arrive in the same part.
                    State::Torn | State::Gone => self.torn = self.piece.take(),
                }
                continue;
            };
            let from = *at;
            *at += count;
            drop(ring); // The disk can be slow.
            return Some(body.read(from, &mut out[..count]).map_or(Chunk::Skipped, Chunk::Data));
        }
    }
}

pub struct Shift {
    shared: Arc<Shared>,
    thread: Option<JoinHandle<()>>,
    cancel: Cancel,
    reader: Reader,
    /// The latest segment of the picture, and how many pictures from it have been given their time.
    placed: Option<(u64, usize)>,
    /// This much was added at the latest seek, and this much later than what comes first the picture then
    /// was. Counted when it has been seen.
    said: f64,
    late: f64,
    landed: bool,
    chosen: bool,
    dash: bool,
    pub name: &'static str,
}

impl Shift {
    /// `feed` is a list that has started.
    pub fn new(mut feed: Feed, options: &Options) -> Self {
        let name = feed.list().unwrap_or("HLS");
        let ring = Ring {
            pieces: VecDeque::new(), store: Store::new(&limits(options)), bytes: 0, number: 0, open: None, torn: None, may_redo: false, parts: 0, holes: 0, orders: Orders::default(),
            server: None, target: 1.0, speed: None, listed: feed.listed(), coming: None, end: None, quit: false, reader: None, followers: Vec::new(), apart: 0.0,
        };
        let shared = Arc::new(Shared { ring: Mutex::new(ring), changed: Condvar::new() });
        let (s, cancel) = (shared.clone(), feed.cancel());
        let thread = std::thread::spawn(move || {
            loop {
                let result = fetch(&mut feed, &s);
                let mut ring = lock(&s.ring);
                ring.close();
                ring.settle();
                // Even after the end someone may want another sound track, or what the server still has.
                let ended = result == Ok(Chunk::End);
                if !ended || !ring.is_ordered() {
                    ring.end = Some(result);
                }
                s.changed.notify_all();
                while ended && !ring.quit && !ring.is_ordered() {
                    ring = s.changed.wait(ring).unwrap_or_else(|e| e.into_inner());
                }
                if !ended || ring.quit {
                    return;
                }
                ring.end = None;
            }
        });
        let reader = Reader { at: Some(0.0), ..Reader::new() };
        Self { shared, thread: Some(thread), cancel, reader, placed: None, said: 0.0, late: 0.0, landed: false, chosen: false, dash: name == "DASH", name }
    }

    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        for turn in 0..2 {
            let ring = lock(&self.shared.ring);
            let (end, busy) = (ring.end.clone(), ring.orders.seek.is_some());
            let chunk = if busy { drop(ring); None } else { self.reader.read(ring, self.dash, out) };
            if let Some(chunk) = chunk {
                let time = self.reader.tracks[Role::Picture as usize].time;
                let mut ring = lock(&self.shared.ring);
                if ring.reader != Some(time) && time > f64::MIN {
                    ring.reader = Some(time);
                    self.shared.changed.notify_all();
                }
                return Ok(chunk);
            }
            if let Some(end) = end {
                return end;
            }
            if self.cancel.is_cancelled() {
                return Err(Kind::Cancelled.into());
            }
            if turn == 0 {
                drop(self.shared.wait(lock(&self.shared.ring)));
            }
        }
        Ok(Chunk::Nothing)
    }

    /// The picture that was just read is shown at `time`. The times in the list are approximate, so they
    /// are corrected by the player's at each new segment.
    pub fn placed(&mut self, time: i64) {
        let Some((piece, ..)) = self.reader.piece.as_ref().filter(|p| p.0.role == Role::Picture && !self.dash) else { return };
        if self.reader.again == Some(piece.number) {
            return; // The first pictures in it had been shown already, so this is not where it starts.
        }
        // In TS the last of a segment comes only when the next one starts.
        let late = usize::from(piece.ts && self.landed);
        let (number, count) = self.placed.filter(|p| p.0 == piece.number).unwrap_or((piece.number, 0));
        self.placed = Some((number, count + 1));
        if count == late {
            let apart = seconds(time) - piece.start;
            lock(&self.shared.ring).apart = apart;
            if !std::mem::replace(&mut self.landed, true) {
                self.late = apart - self.said;
                self.placed = Some((number, usize::MAX / 2)); // The second picture says nothing new.
            }
        }
    }

    pub fn window(&self) -> Option<(i64, i64)> {
        let ring = lock(&self.shared.ring);
        ring.window().map(|w| (ticks(w.0 + ring.apart), ticks(w.1 + ring.apart)))
    }

    pub fn range(&self) -> Option<(i64, i64)> {
        let ring = lock(&self.shared.ring);
        ring.range().map(|r| (ticks(r.0 + ring.apart), ticks(r.1 + ring.apart)))
    }

    pub fn is_behind(&self) -> bool {
        let ring = lock(&self.shared.ring);
        self.chosen || ring.unread() > 2.0 * ring.target + 3.0
    }

    pub fn speed(&self) -> Option<u64> {
        lock(&self.shared.ring).speed
    }

    pub fn listed(&self) -> Vec<Listed> {
        lock(&self.shared.ring).listed.clone()
    }

    /// May a segment that the player has begun to read begin again, as `Chunk::Again`?
    pub fn redo(&mut self, may: bool) {
        lock(&self.shared.ring).may_redo = may;
    }

    pub fn lighten(&mut self, height: usize) {
        lock(&self.shared.ring).orders.heavy = Some(height);
    }

    pub fn choose(&mut self, text: bool, lane: Option<usize>, now: Option<i64>) {
        let mut ring = lock(&self.shared.ring);
        let now = now.map(|t| seconds(t) - ring.apart);
        self.reader.choose(text, lane, now);
        if !text {
            ring.coming = lane.map(|lane| (lane, Instant::now()));
        }
        ring.orders.choose[usize::from(text)] = Some((lane, now.map(ticks)));
        if ring.end == Some(Ok(Chunk::End)) {
            ring.end = None;
        }
        self.shared.changed.notify_all();
    }

    pub fn seek(&mut self, time: i64) {
        let mut ring = lock(&self.shared.ring);
        let time = seconds(time) - ring.apart;
        let Some((_, last)) = ring.window().or(ring.range()) else { return };
        self.chosen = last - time > ring.target + 3.0;
        ring.may_redo = false; // The player says when it is there.
        // The sound that comes first can start a little before the picture in the same segment.
        (self.said, self.placed, self.landed) = (ring.apart - self.late, None, false);
        self.reader.at = Some(self.said);
        // What the server still has but we do not is fetched from there. It starts with the next segment.
        let there = ring.server.is_some_and(|(from, _, at)| time >= from + at.elapsed().as_secs_f64()) && ring.end.is_none();
        ring.orders.seek = Some(time).filter(|_| there && !ring.has(time));
        if ring.orders.seek.is_some() {
            self.reader.go(f64::MIN, ring.number);
            ring.reader = Some(time);
        } else {
            ring.reader = self.reader.seek(&ring, time).or(ring.reader);
        }
        self.shared.changed.notify_all();
    }

    pub fn tail(&self) -> Arc<Shared> {
        self.shared.clone()
    }
}

impl Drop for Shift {
    fn drop(&mut self) {
        // The account must be free when we are done here.
        lock(&self.shared.ring).quit = true;
        self.cancel.cancel();
        self.shared.changed.notify_all();
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

/// Does what the player has asked for.
fn obey(shared: &Shared, hls: &mut Hls, client: &mut Client) {
    let mut ring = lock(&shared.ring);
    let orders = Orders { seek: ring.orders.seek, ..std::mem::take(&mut ring.orders) };
    ring.orders.seek = orders.seek;
    drop(ring);
    for (text, order) in [false, true].into_iter().zip(orders.choose) {
        if let Some((lane, now)) = order {
            hls.choose(text, lane, now);
        }
    }
    if let Some(height) = orders.heavy {
        hls.lighten(height);
    }
    let Some(time) = orders.seek else { return };
    hls.seek(client, ticks(time));
    let mut ring = lock(&shared.ring);
    if ring.orders.seek != Some(time) {
        return; // Someone changed their mind in time. What is being fetched now counts as a seek anyway.
    }
    ring.orders.seek = None;
    ring.close();
    ring.settle();
    ring.holes += 1;
    if ring.range().is_some_and(|(_, end)| time < end) {
        // Backwards: what is saved comes again, and everything must be in order.
        ring.pieces.clear();
        ring.bytes = 0;
    }
    shared.changed.notify_all();
}

/// Reads the list until it ends, or until nobody wants it.
fn fetch(feed: &mut Feed, shared: &Shared) -> Result<Chunk, Error> {
    let mut part = vec![0; 64 << 10];
    let mut lanes: HashMap<usize, Lane> = HashMap::new();
    let supply = feed.supply();
    let mut heard = Instant::now();
    loop {
        if let Some((hls, client)) = feed.parts() {
            obey(shared, hls, client);
            let mut ring = lock(&shared.ring);
            supply.keep(ring.unread());
            hls.may_redo = ring.may_redo();
            // If the server still has it, it is fetched when someone will soon need it.
            let waits = client.vault.has_work();
            if !waits && hls.spare() > HURRY * hls.target() && ring.open.is_none() && !ring.is_hungry() && !ring.quit {
                if heard.elapsed() > Duration::from_secs(5) {
                    client.close(); // The connection does no good, and the server closes it anyway.
                }
                drop(shared.wait(ring));
                continue;
            }
        }
        heard = Instant::now();
        let chunk = feed.read(&mut part)?;
        let Some((hls, _)) = feed.parts() else { return Ok(Chunk::End) };
        let (place, torn) = (hls.place(), hls.is_torn());
        let mut ring = lock(&shared.ring);
        if torn {
            ring.tear();
        }
        if ring.quit || chunk == Chunk::End {
            return Ok(Chunk::End);
        }
        let lane = lanes.entry(place.lane).or_default();
        match chunk {
            Chunk::Data(count) => ring.add(&part[..count], &place, lane),
            Chunk::Segment | Chunk::Behind(_) => ring.close(),
            Chunk::New => {
                ring.close();
                ring.settle();
                ring.parts += 1;
            }
            Chunk::Again => {
                ring.replace();
                ring.parts += 1;
            }
            Chunk::Skipped | Chunk::Lost => {
                ring.close();
                ring.settle();
                ring.holes += 1;
            }
            Chunk::Shift(by) => lane.shift = Some(by),
            Chunk::Key(key) => lane.key = key,
            Chunk::At(_) | Chunk::Lane(_) | Chunk::Title(_) | Chunk::Nothing | Chunk::Done | Chunk::End => {}
        }
        if chunk != Chunk::Nothing {
            let age = Duration::from_secs_f64(hls.age());
            ring.server = hls.window().map(|(a, b)| (seconds(a), seconds(b), Instant::now().checked_sub(age).unwrap_or_else(Instant::now)));
            (ring.target, ring.speed) = (hls.target(), hls.speed());
            if !matches!(chunk, Chunk::Data(_)) {
                ring.listed = hls.listed();
            }
            shared.changed.notify_all();
        }
        if feed.is_sealed() && ring.store.seal() {
            feed.note(Note::Disk(super::ONLY_MEMORY.into()));
        }
        if let Some(error) = ring.store.trouble() {
            drop(ring);
            feed.note(Note::Disk(crate::record::explain(&error)));
        }
    }
}

/// Reads once more, from its own position and without touching the player's.
pub struct Follow {
    shared: Arc<Shared>,
    cancel: Cancel,
    reader: Reader,
    time: Arc<AtomicU64>,
}

impl Follow {
    /// From the segment that is shown at `time`, in the player's time, or from the start.
    pub fn new(shared: &Arc<Shared>, time: Option<i64>, cancel: Cancel) -> Option<Self> {
        let mut ring = lock(&shared.ring);
        let mut reader = Reader::new();
        let start = reader.seek(&ring, time.map_or(f64::MIN, |t| seconds(t) - ring.apart))?;
        let time = Arc::new(AtomicU64::new(start.to_bits()));
        ring.followers.push(Arc::downgrade(&time));
        drop(ring);
        Some(Self { shared: shared.clone(), cancel, reader, time })
    }

    pub fn listed(&self) -> Vec<Listed> {
        lock(&self.shared.ring).listed.clone()
    }

    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        loop {
            if self.cancel.is_cancelled() {
                return Err(Kind::Cancelled.into());
            }
            let ring = lock(&self.shared.ring);
            let end = ring.end.clone();
            if let Some(chunk) = self.reader.read(ring, true, out) {
                self.time.store(self.reader.tracks[Role::Picture as usize].time.to_bits(), Ordering::Relaxed);
                return Ok(chunk);
            }
            match end {
                // The channel was changed. Everything that arrived completely is included, and it is not an error.
                Some(Err(error)) if error.is_cancelled() => self.cancel.cancel(),
                Some(end) => return end,
                None => drop(self.shared.wait(lock(&self.shared.ring))),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::store::Limits;

    struct Bench {
        ring: Mutex<Ring>,
        lanes: [Lane; 2],
    }

    impl Bench {
        fn new() -> Self {
            let ring = Ring {
                pieces: VecDeque::new(), store: Store::new(&Limits { most: 1 << 20, ..Limits::default() }), bytes: 0, number: 0, open: None, torn: None, may_redo: true, parts: 0, holes: 0,
                orders: Orders::default(), server: None, target: 4.0, speed: None, listed: Vec::new(), coming: None, end: None, quit: false, reader: None, followers: Vec::new(), apart: 0.0,
            };
            Self { ring: Mutex::new(ring), lanes: Default::default() }
        }

        /// Data in segment `number`, which is four seconds long.
        fn add(&mut self, role: Role, number: u64, behind: usize, data: &[u8]) {
            let lane = usize::from(role == Role::Sound);
            let place = Place { role, lane, number, start: number as f64 * 4.0, length: 4.0, behind, head: false, headed: false };
            lock(&self.ring).add(data, &place, &mut self.lanes[lane]);
        }

        fn ring(&self) -> MutexGuard<'_, Ring> {
            lock(&self.ring)
        }

        fn again(&self) {
            let mut ring = self.ring();
            ring.replace();
            ring.parts += 1;
        }

        /// All that the reader gets now: the data, and letters for the rest.
        fn read(&self, reader: &mut Reader) -> String {
            let (mut text, mut out) = (String::new(), [0; 64]);
            while let Some(chunk) = reader.read(self.ring(), true, &mut out) {
                match chunk {
                    Chunk::Data(count) => text += std::str::from_utf8(&out[..count]).unwrap(),
                    Chunk::Lane(_) => {}
                    Chunk::Segment => text.push('|'),
                    Chunk::New => text.push('N'),
                    Chunk::Again => text.push('A'),
                    Chunk::Behind(n) => text += &format!("B{n}"),
                    Chunk::Skipped => text.push('S'),
                    other => panic!("{other:?}"),
                }
            }
            text
        }
    }

    #[test]
    fn den_som_laser_far_biten_igen_och_andra_bara_den_nya() {
        let mut bench = Bench::new();
        let (mut near, mut far) = (Reader::new(), Reader::new());
        bench.add(Role::Picture, 0, 0, b"ett");
        bench.ring().close();
        bench.add(Role::Picture, 1, 0, b"tu");
        assert_eq!(bench.read(&mut near), "ett|tu");
        bench.ring().tear();
        assert_eq!(bench.read(&mut near), "", "inget är bestämt");
        bench.again();
        assert_eq!((bench.read(&mut near), bench.ring().bytes), (String::new(), 3), "den tunga är borta");
        bench.add(Role::Picture, 1, 0, b"ny");
        bench.ring().close();
        assert_eq!(bench.read(&mut near), "Any|");
        assert_eq!(bench.read(&mut far), "ett|Nny|");
        // Back: only the new one is there.
        let ring = bench.ring();
        assert_eq!(near.seek(&ring, 5.0), Some(4.0));
        drop(ring);
        assert_eq!(bench.read(&mut near), "ny|");
    }

    #[test]
    fn ges_upp_tva_ganger_i_rad() {
        let mut bench = Bench::new();
        let (mut reader, mut slow) = (Reader::new(), Reader::new());
        bench.add(Role::Picture, 0, 0, b"a");
        assert_eq!(bench.read(&mut reader) + &bench.read(&mut slow), "aa");
        bench.again();
        bench.add(Role::Picture, 0, 0, b"b");
        assert_eq!(bench.read(&mut reader), "Ab");
        bench.again();
        // Once more before anything had arrived.
        bench.again();
        bench.add(Role::Picture, 0, 0, b"c");
        bench.ring().close();
        assert_eq!(bench.read(&mut reader), "Ac|");
        assert_eq!(bench.read(&mut slow), "Ac|");
        let ring = bench.ring();
        assert_eq!((ring.pieces.len(), ring.bytes), (1, 1));
    }

    #[test]
    fn biten_fortsatter_nar_det_inte_finns_nagon_lattare() {
        let mut bench = Bench::new();
        let mut reader = Reader::new();
        bench.add(Role::Picture, 0, 0, b"bo");
        assert_eq!(bench.read(&mut reader), "bo");
        bench.ring().tear();
        bench.add(Role::Sound, 0, 0, b"ljud");
        assert_eq!(bench.read(&mut reader), "ljud", "ljudet fortsätter under tiden");
        bench.add(Role::Picture, 0, 0, b"rta");
        bench.ring().close();
        assert_eq!(bench.read(&mut reader), "|rta|");
        // The server no longer has it, and something later comes.
        bench.add(Role::Picture, 1, 0, b"halv");
        bench.ring().tear();
        assert_eq!(bench.read(&mut reader), "halv");
        bench.ring().settle();
        bench.ring().parts += 1;
        bench.add(Role::Picture, 2, 0, b"ny");
        assert_eq!(bench.read(&mut reader), "|Nny");
    }

    #[test]
    fn ljudet_gar_inte_forbi_bilden_som_kommer_igen() {
        let mut bench = Bench::new();
        let mut reader = Reader::new();
        bench.add(Role::Picture, 0, 0, b"bild");
        assert_eq!(bench.read(&mut reader), "bild");
        bench.again();
        bench.add(Role::Sound, 0, 1, b"ljud0");
        bench.add(Role::Sound, 1, 0, b"ljud1");
        bench.ring().close();
        assert_eq!(bench.read(&mut reader), "ljud0|");
        bench.add(Role::Picture, 0, 0, b"igen");
        bench.ring().close();
        assert_eq!(bench.read(&mut reader), "Aigen|ljud1|");
    }

    #[test]
    fn den_som_spelar_in_far_aldrig_samma_bit_tva_ganger() {
        let mut bench = Bench::new();
        bench.add(Role::Picture, 0, 0, b"a");
        let here = Arc::new(AtomicU64::new(0f64.to_bits()));
        bench.ring().followers.push(Arc::downgrade(&here));
        assert!(bench.ring().may_redo(), "har inte börjat på den");
        here.store(4f64.to_bits(), Ordering::Relaxed);
        assert!(!bench.ring().may_redo());
        drop(here);
        assert!(bench.ring().may_redo());
    }
}
