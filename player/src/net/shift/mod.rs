//! Pause and seeking back in a live stream. A thread of its own owns the only connection and fills a
//! ring in memory or on disk, which the player reads from. A recording reads from the same ring on
//! its own, so pause and seeking do not disturb it. If the live stream comes in segments from a list,
//! `list` applies.
pub mod list;
mod store;

use super::error::{Error, Kind};
use super::http::{Note, Options, Trouble};
use super::{Chunk, Feed, cancel::Cancel};
use crate::protect::Vault;
use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::Duration;
use store::{Body, Limits, Store};

const SECOND: i64 = 90_000;
/// Reading starts this far before the target, to include a key frame.
const BEFORE: i64 = 5 * SECOND / 2;
/// This close to live it is possible to seek: there is a small reserve there.
const EDGE: i64 = SECOND;
/// Less than this is nothing to seek in.
const LEAST: i64 = 5 * SECOND;
/// If the time jumps this far, the source has been changed. Then it is counted onwards anyway.
const BACK: i64 = SECOND;
const LEAP: i64 = 10 * SECOND;
/// This much can come once more after an interruption.
const AGAIN: i64 = 60 * SECOND;
/// Nobody needs to know where the pictures are more densely than this.
const APART: i64 = SECOND / 5;
/// How long the reader may wait before it is told that nothing has arrived. Meanwhile someone may
/// want to seek.
const NAP: Duration = Duration::from_millis(100);
/// What is copy protected never ends up in a file.
const ONLY_MEMORY: &str = "the broadcast is copy-protected and is only kept in memory";

/// What is saved for a live stream.
fn limits(options: &Options) -> Limits {
    Limits { most: options.timeshift, folder: options.timeshift_folder.clone(), time: options.timeshift_time }
}

/// The number of a part, and the position in it.
type Place = (u64, usize);

enum Item {
    Data(Arc<Body>),
    /// And the title, if it is one.
    Event(Chunk, Vec<u8>),
}

/// A picture starts here: the position, the time as it is written, and counted without wrapping.
#[derive(Debug, Clone, Copy)]
struct Mark {
    at: Place,
    raw: u64,
    time: i64,
}

/// Finds the times of the pictures in MPEG-TS, or of the sound when there is no picture.
#[derive(Default)]
struct Scanner {
    part: Vec<u8>,
    /// The counter wraps around after 2^33: the latest one without that.
    whole: Option<i64>,
    offset: i64,
    last: Option<i64>,
    video: bool,
    /// After an interruption the same thing can come once more.
    again: bool,
}

impl Scanner {
    /// `found` is also told how many bytes before the end of `data` the packet starts.
    fn push(&mut self, data: &[u8], mut found: impl FnMut(u64, i64, bool, usize)) {
        self.part.extend_from_slice(data);
        let mut at = 0;
        while self.part.len() - at >= 189 {
            if self.part[at] != 0x47 || self.part[at + 188] != 0x47 {
                at += 1;
                continue;
            }
            if let Some((raw, video)) = pes_time(&self.part[at..at + 188]) {
                let first_video = video && !self.video;
                self.video |= video;
                if video == self.video {
                    if first_video {
                        self.last = None;
                    }
                    if let Some(time) = self.count(raw) {
                        found(raw, time, first_video, self.part.len() - at);
                    }
                }
            }
            at += 188;
        }
        self.part.drain(..at);
    }

    /// The time counted without wrapping, unless it is something that has already arrived.
    fn count(&mut self, raw: u64) -> Option<i64> {
        const ROUND: i64 = 1 << 33;
        let raw = raw as i64;
        let whole = self.whole.map_or(raw, |last| raw + (last - raw + ROUND / 2).div_euclid(ROUND) * ROUND);
        self.whole = Some(whole);
        let mut time = whole + self.offset;
        if std::mem::take(&mut self.again) && self.last.is_some_and(|last| (last - AGAIN..=last).contains(&time)) {
            self.again = true;
            return None;
        }
        if let Some(last) = self.last && (time < last - BACK || time > last + LEAP) {
            self.offset = last + SECOND / 25 - whole;
            time = whole + self.offset;
        }
        self.last = Some(self.last.map_or(time, |last| last.max(time)));
        Some(time)
    }
}

/// The time at the start of a picture or a sound, and whether it is a picture.
fn pes_time(packet: &[u8]) -> Option<(u64, bool)> {
    let begins = packet[1] & 0x40 != 0 && packet[1] & 0x80 == 0 && packet[3] & 0x10 != 0 && packet[3] & 0xc0 == 0;
    let skip = if packet[3] & 0x20 != 0 { 5 + usize::from(packet[4]) } else { 4 };
    let pes = packet.get(skip..).filter(|_| begins)?;
    let [0, 0, 1, id, _, _, _, flags, _, a, b, c, d, e, ..] = *pes else { return None };
    let video = matches!(id, 0xe0..=0xef | 0xfd);
    if !video && !matches!(id, 0xc0..=0xdf | 0xbd) || flags & 0x80 == 0 {
        return None;
    }
    let bits = |byte: u8, from: u8| u64::from(byte >> from);
    Some((((bits(a, 1) & 7) << 30) | bits(b, 0) << 22 | bits(c, 1) << 15 | bits(d, 0) << 7 | bits(e, 1), video))
}

struct Ring {
    items: VecDeque<Item>,
    store: Store,
    /// The number of the first part, and the position being read.
    first: u64,
    next: Place,
    bytes: usize,
    marks: VecDeque<Mark>,
    /// What did not fit was discarded before it was read.
    lost: bool,
    end: Option<Result<Chunk, Error>>,
    quit: bool,
    /// The player's time minus ours.
    apart: i64,
}

pub struct Shared {
    ring: Mutex<Ring>,
    changed: Condvar,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Ring> {
        self.ring.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn wait<'a>(&self, ring: MutexGuard<'a, Ring>) -> MutexGuard<'a, Ring> {
        self.changed.wait_timeout(ring, NAP).unwrap_or_else(|e| e.into_inner()).0
    }
}

pub struct Shift {
    shared: Arc<Shared>,
    thread: Option<JoinHandle<()>>,
    cancel: Cancel,
    landing: Option<(u64, i64)>,
    /// The viewer has seeked back, and not returned to live.
    chosen: bool,
    /// The protocol that the live stream comes through.
    pub list: Option<&'static str>,
}

/// What there is at a position.
enum Found {
    Event(Chunk, Vec<u8>),
    Data(Arc<Body>, usize, usize),
}

impl Found {
    /// The disk can be slow, so this is done without the lock.
    fn read(self, out: &mut [u8]) -> Chunk {
        match self {
            Self::Event(chunk, title) => {
                // A title always fits: it is at most four kilobytes.
                let count = title.len().min(out.len());
                out[..count].copy_from_slice(&title[..count]);
                chunk
            }
            // What cannot be read from the disk is gone.
            Self::Data(body, at, count) => body.read(at, &mut out[..count]).map_or(Chunk::Skipped, Chunk::Data),
        }
    }
}

impl Shift {
    /// `feed` has already started, and as much as `options` says is saved.
    pub fn new(mut feed: Feed, options: &Options) -> Self {
        let shared = Arc::new(Shared { ring: Mutex::new(Ring::new(Store::new(&limits(options)))), changed: Condvar::new() });
        let (s, cancel, list) = (shared.clone(), feed.cancel(), feed.list());
        let thread = std::thread::spawn(move || {
            let mut scanner = Scanner::default();
            let mut part = vec![0; 64 << 10];
            let supply = feed.supply();
            loop {
                supply.keep(s.lock().waiting());
                let result = feed.read(&mut part);
                let mut ring = s.lock();
                let done = !matches!(result, Ok(chunk) if chunk != Chunk::End);
                if done || ring.quit {
                    ring.end = Some(result);
                    s.changed.notify_all();
                    return; // The connection is closed with `feed`.
                }
                if let Ok(chunk) = result && chunk != Chunk::Nothing {
                    ring.add(chunk, &part, &mut scanner);
                    s.changed.notify_all();
                }
                if feed.is_sealed() && ring.store.seal() {
                    feed.note(Note::Disk(ONLY_MEMORY.into()));
                }
                if let Some(error) = ring.store.trouble() {
                    feed.note(Note::Disk(crate::record::explain(&error)));
                }
            }
        });
        Self { shared, thread: Some(thread), cancel, landing: None, chosen: false, list }
    }

    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        let mut ring = self.shared.lock();
        for turn in 0..2 {
            if std::mem::take(&mut ring.lost) {
                return Ok(Chunk::Skipped);
            }
            let mut next = ring.next;
            if let Some(found) = ring.take(&mut next, out.len()) {
                ring.next = next;
                drop(ring);
                return Ok(found.read(out));
            }
            if let Some(end) = &ring.end {
                return end.clone();
            }
            if self.cancel.is_cancelled() {
                return Err(Kind::Cancelled.into());
            }
            if turn == 0 {
                ring = self.shared.wait(ring);
            }
        }
        Ok(Chunk::Nothing)
    }

    /// The packet with the time `raw` is shown at `time`. That is how our times relate to the player's,
    /// even when it has skipped something.
    pub fn placed(&mut self, raw: u64, time: i64) {
        let mut ring = self.shared.lock();
        let until = ring.marks.partition_point(|m| m.at <= ring.next);
        if let Some(mark) = ring.marks.iter().take(until).rev().take(100).find(|m| m.raw == raw) {
            ring.apart = time - mark.time;
        }
    }

    /// From and to what time it is possible to seek.
    pub fn window(&self) -> Option<(i64, i64)> {
        let (first, last) = self.range()?;
        (last - EDGE - first >= LEAST).then_some((first, last - EDGE))
    }

    /// From and to what time there is something.
    pub fn range(&self) -> Option<(i64, i64)> {
        let ring = self.shared.lock();
        Some((ring.marks.front()?.time + ring.apart, ring.marks.back()?.time + ring.apart))
    }

    /// Is the player behind live on purpose?
    pub fn is_behind(&self) -> bool {
        self.chosen || self.shared.lock().waiting() > 3.0
    }

    pub fn seek(&mut self, time: i64) {
        let mut ring = self.shared.lock();
        let Some(mark) = ring.before(time) else { return };
        (ring.next, ring.lost) = (mark.at, false);
        self.chosen = ring.marks.back().is_some_and(|last| last.time - (time - ring.apart) > 3 * SECOND);
        self.landing = Some((mark.raw, mark.time + ring.apart));
    }

    /// After a seek: the time of the picture that comes first, as it is written and as it should be
    /// counted.
    pub fn landing(&mut self) -> Option<(u64, i64)> {
        self.landing.take()
    }

    pub fn tail(&self) -> Arc<Shared> {
        self.shared.clone()
    }
}

/// Reads the ring once more, from its own position and without touching the player's.
pub struct Follow {
    shared: Arc<Shared>,
    cancel: Cancel,
    next: Place,
    /// The first time, as it is written and as it should be counted.
    pub landing: Option<(u64, i64)>,
}

impl Follow {
    pub fn read(&mut self, out: &mut [u8]) -> Result<Chunk, Error> {
        let mut ring = self.shared.lock();
        loop {
            if self.next.0 < ring.first {
                self.next = (ring.first, 0); // We did not keep up.
                return Ok(Chunk::Skipped);
            }
            if self.cancel.is_cancelled() {
                return Err(Kind::Cancelled.into());
            }
            if let Some(found) = ring.take(&mut self.next, out.len()) {
                drop(ring);
                return Ok(found.read(out));
            }
            match &ring.end {
                // The channel was changed. Everything that arrived completely is included, and it is not an error.
                Some(Err(error)) if error.is_cancelled() => self.cancel.cancel(),
                Some(end) => return end.clone(),
                None => ring = self.shared.wait(ring),
            }
        }
    }
}

/// From here it is possible to read what is saved, and what comes after it.
#[derive(Clone)]
pub struct Tail {
    pub(super) from: Kept,
    pub(super) options: Options,
    pub(super) trouble: Trouble,
    pub(super) vault: Vault,
}

#[derive(Clone)]
pub(super) enum Kept {
    Whole(Arc<Shared>),
    List(Arc<list::Shared>),
}

impl Tail {
    /// From a key frame just before `time`, or everything. Opens no connection. `None` when it is not
    /// possible to see where the pictures are.
    pub fn follow(&self, time: Option<i64>) -> Option<(Feed, Trouble)> {
        let cancel = Cancel::new().ok()?;
        let source = match &self.from {
            Kept::Whole(shared) => {
                let ring = shared.lock();
                let (next, mark) = match time {
                    Some(time) => ring.before(time).map(|m| (m.at, m))?,
                    None => ring.marks.front().map(|m| ((ring.first, 0), *m))?,
                };
                let landing = Some((mark.raw, mark.time + ring.apart));
                Follower::Whole(Follow { shared: shared.clone(), cancel: cancel.clone(), next, landing })
            }
            Kept::List(shared) => Follower::List(list::Follow::new(shared, time, cancel.clone())?),
        };
        Some((Feed::follow(source, self.options.clone(), cancel, self.vault.clone()), self.trouble.clone()))
    }
}

pub(super) enum Follower {
    Whole(Follow),
    List(list::Follow),
}

/// The position this many bytes before the end. A packet may have started in an earlier part, and the
/// reader must get it from the first byte: in the middle it looks like something else.
fn back(items: &VecDeque<Item>, first: u64, mut left: usize) -> Place {
    for (n, item) in items.iter().enumerate().rev() {
        if let Item::Data(body) = item {
            if left <= body.len() {
                return (first + n as u64, body.len() - left);
            }
            left -= body.len();
        }
    }
    (first, 0)
}

impl Ring {
    fn new(store: Store) -> Self {
        Self { items: VecDeque::new(), store, first: 0, next: (0, 0), bytes: 0, marks: VecDeque::new(), lost: false, end: None, quit: false, apart: 0 }
    }

    /// How many seconds the player has not read yet.
    fn waiting(&self) -> f64 {
        let here = self.marks.partition_point(|m| m.at < self.next);
        self.marks.get(here).zip(self.marks.back()).map_or(0.0, |(a, b)| (b.time - a.time) as f64 / SECOND as f64)
    }

    /// Where reading can start in order to include what is shown at `time`.
    fn before(&self, time: i64) -> Option<Mark> {
        let wanted = time - self.apart - BEFORE;
        self.marks.get(self.marks.partition_point(|m| m.time <= wanted).saturating_sub(1)).copied()
    }

    /// What there is at a position, which is moved forward. The last part can grow.
    fn take(&self, next: &mut Place, most: usize) -> Option<Found> {
        loop {
            match self.items.get((next.0 - self.first) as usize)? {
                Item::Event(chunk, title) => {
                    *next = (next.0 + 1, 0);
                    return Some(Found::Event(*chunk, title.clone()));
                }
                Item::Data(body) => {
                    let count = body.len().saturating_sub(next.1).min(most);
                    if count > 0 {
                        next.1 += count;
                        return Some(Found::Data(body.clone(), next.1 - count, count));
                    }
                    if next.0 + 1 == self.first + self.items.len() as u64 {
                        return None;
                    }
                    *next = (next.0 + 1, 0);
                }
            }
        }
    }

    fn add(&mut self, chunk: Chunk, part: &[u8], scanner: &mut Scanner) {
        let lost = chunk == Chunk::Lost;
        let last = if let Some(Item::Data(body)) = self.items.back() { Some(body.clone()) } else { None };
        let mut data = &part[..0];
        if let Chunk::Data(count) = chunk {
            data = &part[..count];
            self.items.extend(self.store.add(last.as_ref(), data).map(Item::Data));
        } else {
            last.iter().for_each(|b| self.store.close(b));
            let title = if let Chunk::Title(count) = chunk { part[..count].to_vec() } else { Vec::new() };
            self.items.push_back(Item::Event(chunk, title));
        }
        let (items, first) = (&self.items, self.first);
        // The last complete packet before an interruption waits for the start of the next.
        scanner.push(if lost { &[0x47] } else { data }, |raw, time, afresh, left| {
            let at = back(items, first, left - usize::from(lost));
            if afresh {
                self.marks.clear(); // The times of the sound, until the picture was seen.
            }
            if self.marks.back().is_none_or(|m| time - m.time >= APART) {
                self.marks.push_back(Mark { at, raw, time });
            }
        });
        if lost {
            scanner.part.clear();
            scanner.again = true;
        }
        self.bytes += data.len();
        let length = |marks: &VecDeque<Mark>, from: usize| marks.get(from).zip(marks.back()).map_or(0.0, |(a, b)| (b.time - a.time) as f64 / SECOND as f64);
        while self.items.len() > 1 && self.store.is_full(self.bytes, length(&self.marks, self.marks.partition_point(|m| m.at.0 <= self.first))) {
            if let Some(Item::Data(old)) = self.items.pop_front() {
                self.bytes -= old.len();
            }
            self.first += 1;
            if self.next.0 < self.first {
                (self.next, self.lost) = ((self.first, 0), true);
            }
            let gone = self.marks.partition_point(|m| m.at.0 < self.first);
            self.marks.drain(..gone);
        }
    }
}

impl Drop for Shift {
    fn drop(&mut self) {
        // The account must be free when we are done here.
        self.shared.lock().quit = true;
        self.cancel.cancel();
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A packet that starts a picture with that time.
    fn packet(id: u8, pts: u64) -> Vec<u8> {
        let mut p = vec![0x47, 0x41, 0, 0x10, 0, 0, 1, id, 0, 0, 0x80, 0x80, 5];
        p.extend([0x21 | (pts >> 29) as u8 & 14, (pts >> 22) as u8, (pts >> 14) as u8 | 1, (pts >> 7) as u8, (pts << 1) as u8 | 1]);
        p.resize(188, 0xff);
        p
    }

    #[test]
    fn hittar_tider_aven_i_fel_storlek_pa_bitar() {
        let times = [0u64, 3600, 7200, 1 << 32, (1 << 33) - 1];
        let data: Vec<u8> = [vec![1, 2, 3], times.iter().flat_map(|t| packet(0xe0, *t)).collect(), vec![0x47]].concat();
        for size in [1, 100, 188, 1000] {
            let (mut scanner, mut found) = (Scanner::default(), Vec::new());
            data.chunks(size).for_each(|part| scanner.push(part, |raw, _, _, _| found.push(raw)));
            assert_eq!(found, times, "{size}");
        }
    }

    #[test]
    fn ringen_haller_sig_under_gransen_och_minns_tiderna() {
        const MOST: usize = 188 * 2000;
        let mut ring = Ring::new(Store::new(&Limits { most: MOST, ..Limits::default() }));
        let mut scanner = Scanner::default();
        const STEP: u64 = 18_000;
        let add = |ring: &mut Ring, scanner: &mut Scanner, n: u64, raw: u64| {
            // The picture is one packet, and then filler in pieces of varying size.
            ring.add(Chunk::Data(188), &packet(0xe0, raw), scanner);
            ring.add(Chunk::Data(188 * (1 + n as usize % 3)), &[0x47, 0x1f, 0xff, 0x10].iter().copied().chain([0xff; 184]).collect::<Vec<_>>().repeat(3), scanner);
        };
        for n in 0..1000u64 {
            // The source starts over at 500, but the time goes on.
            add(&mut ring, &mut scanner, n, if n < 500 { 900_000 + n * STEP } else { (n - 500) * STEP });
        }
        assert!((MOST - 10_000..=MOST).contains(&ring.bytes) && ring.first > 0 && ring.lost && ring.next == (ring.first, 0), "{}", ring.bytes);
        // After the change a picture is counted as 40 ms, because nobody knows.
        let steps: Vec<i64> = ring.marks.iter().zip(ring.marks.iter().skip(1)).map(|(a, b)| b.time - a.time).collect();
        assert!(steps.iter().filter(|s| **s != STEP as i64).eq([&21_600]) && steps.len() > 300, "{steps:?}");
        assert!(ring.marks.front().unwrap().at.0 >= ring.first);
        // Read from a mark, the picture comes within a couple of packets.
        for mark in ring.marks.iter().step_by(17) {
            let (mut at, mut data) = (mark.at, Vec::new());
            while data.len() < 188 * 3 {
                let mut out = [0; 100];
                let Some(found) = ring.take(&mut at, 100) else { break };
                let Chunk::Data(count) = found.read(&mut out) else { panic!() };
                data.extend(&out[..count]);
            }
            let mut found = Vec::new();
            data.push(0x47);
            Scanner::default().push(&data, |raw, _, _, _| found.push(raw));
            assert!(found.contains(&mark.raw));
        }
        // An interruption where the last ten come again: they are counted once.
        let (count, last) = (ring.marks.len(), ring.marks.back().unwrap().time);
        ring.add(Chunk::Lost, &[], &mut scanner);
        for n in 490..510u64 {
            add(&mut ring, &mut scanner, n, n * STEP);
        }
        assert_eq!(ring.marks.back().unwrap().time, last + 10 * STEP as i64);
        assert!(ring.marks.len() <= count + 10);
    }

    /// If reading started in the middle of a packet it could look like a pure audio file, and then no
    /// picture ever came after a seek.
    #[test]
    fn marken_pekar_pa_paketets_forsta_byte() {
        let data: Vec<u8> = (0..200).flat_map(|n| [packet(0xe0, n * 9000), vec![0x47; 188]].concat()).collect();
        for size in [1, 50, 188, 189, 700, 1316, 5000] {
            // With short parts, so that the packets often are in two.
            let mut ring = Ring::new(Store::new(&Limits { most: 64 * 5000, ..Limits::default() }));
            let mut scanner = Scanner::default();
            for (n, part) in data.chunks(size).enumerate() {
                ring.add(Chunk::Data(part.len()), part, &mut scanner);
                if n % 40 == 7 {
                    ring.add(Chunk::Title(3), b"hej", &mut scanner);
                }
            }
            assert!(ring.marks.len() > 60, "{size}: {}", ring.marks.len());
            for mark in &ring.marks {
                let (mut at, mut got) = (mark.at, Vec::<u8>::new());
                while got.len() < 188 {
                    let mut out = [0; 188];
                    if let Chunk::Data(count) = ring.take(&mut at, 188 - got.len()).unwrap().read(&mut out) {
                        got.extend(&out[..count]);
                    }
                }
                assert_eq!(got, packet(0xe0, mark.raw), "{size}: {mark:?}");
            }
        }
    }

    #[test]
    fn tiden_har_ett_tak() {
        let mut ring = Ring::new(Store::new(&Limits { most: 1 << 30, folder: None, time: Some(20.0) }));
        ring.store = Store::new(&Limits { most: 64 * 5000, folder: None, time: Some(20.0) });
        let mut scanner = Scanner::default();
        for n in 0..900u64 {
            ring.add(Chunk::Data(188), &packet(0xe0, n * 9000), &mut scanner);
        }
        let length = (ring.marks.back().unwrap().time - ring.marks.front().unwrap().time) / SECOND;
        assert!((20..25).contains(&length), "{length}");
    }
}
