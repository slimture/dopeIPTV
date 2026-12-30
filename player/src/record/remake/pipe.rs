//! Two threads transcode the picture: one decodes and turns fields into frames, and one gets them
//! ready and encodes. Between all steps only a few pictures may wait, so the slowest
//! one sets the pace and memory does not grow.
use super::pace::{LAST, Pace};
use super::text::Painter;
use super::{Link, Wishes, bitrate};
use crate::demux::{Codec, Packet, Track};
use crate::player::fields::{Deinterlace, Fields, Shot};
use crate::record::Unit;
use crate::record::timeline::SECOND;
use crate::text::Event;
use crate::video::h264::encode::{Coded, Encoder, Rate, Settings};
use crate::video::card::Choice;
use crate::video::prepare::{Preparer, Wish};
use crate::video::spare::{Spare, Use};
use crate::video::{Decoder, Picture, VideoFormat};
use std::collections::{BTreeMap, VecDeque};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// This much may wait for each step: packets, pictures before the encoder and finished ones after.
const COMING: usize = 8;
const SHOTS: usize = 3;
const MADE: usize = 8;
/// This many texts may wait for a picture.
const TEXTS: usize = 10_000;
/// This many pictures are enough to know how closely they come.
const LOOK: usize = 9;
/// Whoever waits checks this often whether everything is aborted.
const TICK: Duration = Duration::from_millis(20);
/// If a packet in a broadcast has waited this long everything is skipped, up to a key frame
/// that has waited less than this.
const STALE: Duration = Duration::from_secs(4);
const FRESH: Duration = Duration::from_secs(1);
/// If the gap is larger than this, in 90 kHz, it is not filled.
const HOLE: i64 = 60 * SECOND;
/// The threads get this long to stop before we move on without them.
const LEAVE: Duration = Duration::from_millis(100);

struct Ready {
    shot: Shot,
    arrived: Option<Instant>,
}

#[derive(Default)]
struct State {
    coming: VecDeque<Unit>,
    /// No more packets, pictures or finished ones come.
    ends: [bool; 3],
    shots: VecDeque<Ready>,
    texts: Vec<Event>,
    made: VecDeque<Unit>,
    level: usize,
    /// Everything up to a key frame was skipped.
    leapt: bool,
    skipped: u64,
    notes: Vec<String>,
    alive: usize,
    failed: bool,
}

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
    gone: AtomicBool,
}

/// Everything is aborted.
struct Stopped;

impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Waits until `ready` returns something.
    fn wait<T>(&self, link: &Link, mut ready: impl FnMut(&mut State) -> Option<T>) -> Result<T, Stopped> {
        let mut state = self.lock();
        loop {
            if self.is_over(link) || state.failed {
                return Err(Stopped);
            }
            if let Some(found) = ready(&mut state) {
                drop(state);
                self.changed.notify_all();
                return Ok(found);
            }
            state = self.changed.wait_timeout(state, TICK).unwrap_or_else(|e| e.into_inner()).0;
        }
    }

    fn is_over(&self, link: &Link) -> bool {
        self.gone.load(Ordering::Relaxed) || link.stopped.load(Ordering::Relaxed)
    }
}

/// Tells when a thread is gone, even if it broke.
struct Alive(Arc<Shared>, Link);

impl Drop for Alive {
    fn drop(&mut self) {
        let mut state = self.0.lock();
        state.alive -= 1;
        state.failed |= std::thread::panicking();
        drop(state);
        self.0.changed.notify_all();
        (self.1.wake)();
    }
}

pub struct Pipe {
    shared: Arc<Shared>,
    link: Link,
}

impl Pipe {
    pub fn new(wishes: Wishes, link: Link) -> Self {
        let shared = Arc::new(Shared::default());
        shared.lock().alive = 2;
        let alive = [0, 1].map(|_| Alive(shared.clone(), link.clone()));
        let (threads, card, live) = (wishes.threads, wishes.card.clone(), wishes.live);
        let [first, second] = alive;
        std::thread::spawn(move || {
            yield_to_others();
            let _ = decode(&first.0, &first.1, threads, &card, live);
        });
        std::thread::spawn(move || {
            yield_to_others();
            let _ = encode(&second.0, &second.1, &wishes);
        });
        Self { shared, link }
    }

    /// Hands over a packet. If it is full it waits, and meanwhile takes care of what
    /// gets finished: otherwise everyone waits for each other.
    pub fn push(&self, unit: Unit, made: &mut VecDeque<Unit>) {
        let mut unit = Some(unit);
        let _ = self.shared.wait(&self.link, |state| {
            made.extend(state.made.drain(..));
            if state.coming.len() < COMING {
                state.coming.extend(unit.take());
            }
            unit.is_none().then_some(())
        });
    }

    pub fn text(&self, events: Vec<Event>) {
        let mut state = self.shared.lock();
        if state.texts.len() < TEXTS {
            state.texts.extend(events);
        }
    }

    pub fn take(&self, made: &mut VecDeque<Unit>) {
        let mut state = self.shared.lock();
        if !state.made.is_empty() {
            made.extend(state.made.drain(..));
            drop(state);
            self.shared.changed.notify_all();
        }
    }

    /// Nothing more comes.
    pub fn end(&self) {
        self.shared.lock().ends[0] = true;
        self.shared.changed.notify_all();
    }

    /// Waits for more after `end`. False when everything has arrived, or is aborted.
    pub fn more(&self, made: &mut VecDeque<Unit>) -> bool {
        let more = self.shared.wait(&self.link, |state| {
            made.extend(state.made.drain(..));
            (!made.is_empty() || state.ends[2]).then_some(!state.ends[2])
        });
        more.unwrap_or(false)
    }

    /// Is no packet waiting to be decoded?
    pub fn is_idle(&self) -> bool {
        self.shared.lock().coming.is_empty()
    }

    pub fn failed(&self) -> bool {
        self.shared.lock().failed
    }

    /// Pictures that have been skipped since last time, and what is worth telling.
    pub fn news(&self) -> (u64, Vec<String>) {
        let mut state = self.shared.lock();
        (std::mem::take(&mut state.skipped), std::mem::take(&mut state.notes))
    }
}

impl Drop for Pipe {
    fn drop(&mut self) {
        self.shared.gone.store(true, Ordering::Relaxed);
        self.shared.changed.notify_all();
        let begun = Instant::now();
        let mut state = self.shared.lock();
        while state.alive > 0 && begun.elapsed() < LEAVE {
            state = self.shared.changed.wait_timeout(state, TICK).unwrap_or_else(|e| e.into_inner()).0;
        }
    }
}

/// Lets what is playing go first. The threads started from here inherit it in Linux.
fn yield_to_others() {
    if !cfg!(windows) {
        crate::video::effort::give_way();
    }
}

/// The decoder, and what is inside it.
struct Decoding {
    track: Arc<Track>,
    decoder: Decoder,
    spare: Spare,
    /// When the packets came, by their times, and the latest picture out.
    arrived: BTreeMap<i64, Option<Instant>>,
    last: i64,
    fields: Fields,
    /// If something was skipped the decoder has to start over at a key frame.
    lost: bool,
    /// We are too late, and wait for a key frame that is new.
    stale: bool,
}

fn decode(shared: &Shared, link: &Link, threads: usize, card: &Choice, live: bool) -> Result<(), Stopped> {
    let mut now: Option<Decoding> = None;
    while let (Some(unit), level) = shared.wait(link, |s| match s.coming.pop_front() {
        None => s.ends[0].then_some((None, 0)),
        unit => Some((unit, s.level)),
    })? {
        let Some(track) = unit.track.clone() else { continue };
        if now.as_ref().is_none_or(|d| !Arc::ptr_eq(&d.track, &track) && (d.track.codec, &d.track.private) != (track.codec, &track.private)) {
            if let Some(old) = &mut now {
                old.finish(shared, link)?;
            }
            // The parameters are in the pictures in these formats.
            let private = if matches!(track.codec, Codec::H264 | Codec::Hevc | Codec::Mpeg2Video) { &[][..] } else { &track.private };
            now = Decoder::with_threads(track.codec, private, threads).map(|mut decoder| {
                decoder.describe(track.colour);
                // Without the choice it is software, and that does not need to be said.
                if *card != Choice::No && let Some(route) = decoder.use_card(card) {
                    shared.lock().notes.push(route.to_string());
                }
                Decoding { decoder, track, spare: Spare::default(), arrived: BTreeMap::new(), last: i64::MIN, fields: Fields::default(), lost: false, stale: false }
            });
        }
        if let Some(now) = &mut now {
            now.hurry(&unit, live, shared);
            now.push(unit, level, shared, link, threads)?;
            now.tell(card, shared);
        }
    }
    if let Some(now) = &mut now {
        now.finish(shared, link)?;
        now.tell(card, shared);
    }
    shared.lock().ends[1] = true;
    shared.changed.notify_all();
    Ok(())
}

impl Decoding {
    /// Tells who decodes, every time it changes.
    fn tell(&mut self, card: &Choice, shared: &Shared) {
        if *card != Choice::No && let Some(route) = self.decoder.news() {
            shared.lock().notes.push(route.to_string());
        }
    }

    /// Is it too late? Then it is better to jump ahead than to show everything.
    fn hurry(&mut self, unit: &Unit, live: bool, shared: &Shared) {
        let Some(waited) = unit.arrived.filter(|_| live).map(|a| a.elapsed()) else { return };
        if !self.stale && waited > STALE {
            self.stale = true;
            let mut state = shared.lock();
            state.leapt = true;
            state.notes.push(format!("the picture was {:.0} seconds late, and skips ahead", waited.as_secs_f64()));
        } else if self.stale && waited < FRESH && unit.key {
            self.stale = false;
        }
    }

    fn push(&mut self, unit: Unit, level: usize, shared: &Shared, link: &Link, threads: usize) -> Result<(), Stopped> {
        let used = self.spare.look(self.track.codec, &[], &unit.data);
        let start = !self.stale && (unit.key || used == Use::Start);
        self.lost &= !start;
        self.lost |= self.stale;
        let skip = level >= LAST && !start || level >= 2 && used == Use::Alone;
        if skip || self.lost {
            self.lost |= used != Use::Alone;
            shared.lock().skipped += u64::from(unit.pts.is_some());
            return Ok(());
        }
        if let Some(pts) = unit.pts {
            self.arrived.insert(pts, unit.arrived);
        }
        let packet = Packet { pts: unit.pts.map(|t| t.max(0) as u64), keyframe: unit.key, discontinuity: unit.fresh, torn: unit.torn, data: unit.data, ..Packet::default() };
        self.decoder.push(&packet);
        self.look(false, shared, link)?;
        // If it has much left it has to work that off, otherwise it grows.
        while self.arrived.range(self.last.saturating_add(1)..).count() > threads + 2 && self.look(true, shared, link)? {}
        Ok(())
    }

    /// Takes care of what is decoded. With `wait` also the next picture, if one is on its way.
    fn look(&mut self, wait: bool, shared: &Shared, link: &Link) -> Result<bool, Stopped> {
        let mut any = false;
        while let Some(picture) = self.decoder.next_picture(wait && !any) {
            any = true;
            let (count, per) = picture.format.rate;
            let length = SECOND * i64::from(per.max(1)) / i64::from(count.max(1));
            let time = picture.pts.map_or(self.last.max(-length) + length, |t| t as i64);
            let arrived = self.arrived.range(..=time).next_back().and_then(|a| *a.1);
            self.arrived = self.arrived.split_off(&(time - SECOND / 2));
            self.last = time;
            let mut out = Vec::new();
            self.fields.push(Shot { time, length, picture }, Deinterlace::Auto, &mut out);
            give(out, arrived, shared, link)?;
        }
        // A stream that never gives a picture must not fill the list.
        while self.arrived.len() > 256 {
            self.arrived.pop_first();
        }
        Ok(any)
    }

    fn finish(&mut self, shared: &Shared, link: &Link) -> Result<(), Stopped> {
        self.decoder.finish();
        while self.look(true, shared, link)? {}
        let mut out = Vec::new();
        self.fields.finish(&mut out);
        give(out, None, shared, link)
    }
}

fn give(shots: Vec<Shot>, arrived: Option<Instant>, shared: &Shared, link: &Link) -> Result<(), Stopped> {
    for shot in shots {
        let mut ready = Some(Ready { shot, arrived });
        shared.wait(link, |state| {
            if state.shots.len() < SHOTS {
                state.shots.extend(ready.take());
            }
            ready.is_none().then_some(())
        })?;
    }
    Ok(())
}

/// What makes a finished picture of a decoded one.
struct Maker {
    preparer: Preparer,
    encoder: Encoder,
    painter: Painter,
    /// The times of the latest pictures into the encoder.
    times: VecDeque<i64>,
    /// Finished by an encoder that has been replaced.
    done: VecDeque<Coded>,
    last: Option<Picture>,
}

fn encode(shared: &Shared, link: &Link, wishes: &Wishes) -> Result<(), Stopped> {
    let mut first: Vec<Ready> = Vec::new();
    let mut maker: Option<Maker> = None;
    let mut pace = Pace::default();
    loop {
        let next = shared.wait(link, |s| match s.shots.pop_front() {
            None => s.ends[1].then_some(None),
            ready => Some(ready),
        })?;
        let end = next.is_none();
        first.extend(next.map(|mut ready| {
            // Dolby Vision profile 5 has colors of its own, and becomes HDR10 first.
            if ready.shot.picture.is_odd() {
                ready.shot.picture = ready.shot.picture.plain();
            }
            ready
        }));
        if maker.is_none() && (first.len() >= LOOK || end && !first.is_empty()) {
            let new = Maker::new(&first, wishes);
            shared.lock().notes.push(new.says(&first[0].shot.picture.format, wishes));
            maker = Some(new);
        }
        let Some(maker) = &mut maker else {
            if end { break } else { continue }
        };
        for ready in first.drain(..) {
            if wishes.live && let Some(arrived) = ready.arrived {
                let (blocked, leapt) = {
                    let mut state = shared.lock();
                    (state.made.len() >= MADE, std::mem::take(&mut state.leapt))
                };
                let changed = if leapt { pace.behind(blocked) } else { pace.seen(Instant::now(), arrived, ready.shot.time, blocked) };
                if changed {
                    let mut state = shared.lock();
                    state.level = pace.level;
                    state.notes.push(pace.says().into());
                    drop(state);
                    maker.preparer.thin(pace.every());
                }
            }
            maker.painter.add(std::mem::take(&mut shared.lock().texts));
            let any = maker.take(&ready.shot, wishes);
            if pace.level > 0 && !any {
                shared.lock().skipped += 1;
            }
            maker.give(shared, link)?;
        }
        if end {
            maker.encoder.finish();
            maker.give(shared, link)?;
            break;
        }
    }
    shared.lock().ends[2] = true;
    shared.changed.notify_all();
    (link.wake)();
    Ok(())
}

/// Pictures per second, by the most common distance between the times. Nothing when it
/// cannot be said.
pub fn rate(times: impl Iterator<Item = i64>) -> Option<(u32, u32)> {
    const RATES: [(u32, u32); 11] =
        [(24_000, 1001), (24, 1), (25, 1), (30_000, 1001), (30, 1), (48, 1), (50, 1), (60_000, 1001), (60, 1), (100, 1), (120, 1)];
    let times: Vec<i64> = times.collect();
    let mut steps: Vec<i64> = times.windows(2).map(|w| w[1] - w[0]).filter(|&s| s > 0).collect();
    steps.sort_unstable();
    let usual = *steps.get(steps.len() / 2)?;
    // The times may be rounded to milliseconds. The mean of those that are alike is safer.
    let near: Vec<i64> = steps.into_iter().filter(|s| s.abs_diff(usual) <= 180).collect();
    let rate = near.len() as f64 * SECOND as f64 / near.iter().sum::<i64>() as f64;
    let of = |r: &(u32, u32)| f64::from(r.0) / f64::from(r.1);
    let known = RATES.into_iter().min_by(|a, b| (of(a) - rate).abs().total_cmp(&(of(b) - rate).abs())).filter(|r| (of(r) / rate - 1.0).abs() < 0.01);
    Some(known.unwrap_or(((rate * 1000.0).round().clamp(100.0, 300_000.0) as u32, 1000)))
}

impl Maker {
    fn new(first: &[Ready], wishes: &Wishes) -> Self {
        let source = first[0].shot.picture.format;
        // The decoder does not always know the frame rate, but the times are there.
        let rate = rate(first.iter().map(|r| r.shot.time)).unwrap_or(source.rate);
        let of = |r: (u32, u32)| f64::from(r.0) / f64::from(r.1.max(1));
        // A few times are not enough to tell 23.976 from 24.
        let rate = if (of(rate) / of(source.rate) - 1.0).abs() < 0.01 { source.rate } else { rate };
        let (width, height) = wishes.height.map_or((4096, 2304), |h| (h * 16 / 9, h));
        let wish = Wish { width, height, rate: wishes.rate.unwrap_or(240), deinterlace: false, threads: wishes.threads };
        let preparer = Preparer::new(&VideoFormat { rate, progressive: true, ..source }, wish);
        let encoder = Self::encoder(preparer.format(), wishes);
        Self { preparer, encoder, painter: Painter::default(), times: VecDeque::new(), done: VecDeque::new(), last: None }
    }

    fn encoder(format: &VideoFormat, wishes: &Wishes) -> Encoder {
        let average = wishes.bitrate.unwrap_or_else(|| bitrate(format));
        let most = average + average / 4;
        Encoder::new(Settings {
            rate_control: Rate::Target { average, most, buffer: most },
            segment: wishes.segment,
            threads: wishes.threads,
            b_pictures: if wishes.live { 0 } else { 2 },
            ..Settings::new(format)
        })
    }

    fn says(&self, source: &VideoFormat, wishes: &Wishes) -> String {
        let to = self.encoder.settings();
        let Rate::Target { average, .. } = to.rate_control else { return String::new() };
        let rate = f64::from(to.rate.0) / f64::from(to.rate.1.max(1));
        format!(
            "the picture is converted from {}x{} to H.264 at {}x{}, {} pictures per second and {:.1} Mbit/s, with {} threads",
            source.width, source.height, to.width, to.height, (rate * 100.0).round() / 100.0, f64::from(average) / 1e6, wishes.threads,
        )
    }

    /// False when the picture was skipped.
    fn take(&mut self, shot: &Shot, wishes: &Wishes) -> bool {
        self.preparer.push(&Arc::new(Picture { pts: Some(shot.time.max(0) as u64), ..Picture::clone(&shot.picture) }));
        let mut any = false;
        while let Some(time) = self.preparer.time() {
            let format = *self.preparer.format();
            let Some(picture) = self.preparer.next_picture(self.painter.at(time, &format)) else { break };
            self.times.push_back(time);
            if self.times.len() > 25 {
                self.times.pop_front();
                self.follow(wishes);
            }
            self.fill(time);
            self.encoder.push(&picture, false);
            self.last = Some(picture);
            any = true;
        }
        any
    }

    /// If picture is missing where a segment in HLS is to start, the previous one stays, otherwise
    /// the segment becomes longer than the playlist has promised.
    fn fill(&mut self, time: i64) {
        let Some(last) = &mut self.last else { return };
        let long = SECOND * i64::from(last.format.rate.1.max(1)) / i64::from(last.format.rate.0.max(1));
        let gap = time - last.pts.unwrap_or(0) as i64;
        // In 23.976 the limit often ends up between two pictures without any being missing.
        if gap > HOLE || gap < long * 3 / 2 {
            return;
        }
        while let Some(due) = self.encoder.due().filter(|&due| due > last.pts.unwrap_or(0) as i64 && due < time - long / 2) {
            last.pts = Some(due as u64);
            self.encoder.push(last, false);
        }
    }

    /// If the pictures come much more closely than the encoder has been told, the level stated in the
    /// stream is not enough, and they get too few bits. Then a new one starts.
    fn follow(&mut self, wishes: &Wishes) {
        let settings = self.encoder.settings();
        let Some(now) = rate(self.times.iter().copied()) else { return };
        let of = |r: (u32, u32)| f64::from(r.0) / f64::from(r.1.max(1));
        if of(now) > 1.4 * of(settings.rate) {
            self.encoder.finish();
            let format = VideoFormat { rate: now, ..*self.preparer.format() };
            self.done.extend(std::iter::from_fn(|| self.encoder.next_coded()));
            self.encoder = Self::encoder(&format, wishes);
        }
    }

    fn give(&mut self, shared: &Shared, link: &Link) -> Result<(), Stopped> {
        while let Some(coded) = self.done.pop_front().or_else(|| self.encoder.next_coded()) {
            let mut unit = Some(Unit { pts: Some(coded.pts), order: coded.dts, key: coded.keyframe, data: coded.annexb(), ..Unit::default() });
            shared.wait(link, |state| {
                if state.made.len() < MADE {
                    state.made.extend(unit.take());
                }
                unit.is_none().then_some(())
            })?;
            (link.wake)();
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn takten_ur_tiderna() {
        assert_eq!(rate((0..9).map(|n| n * 1800)), Some((50, 1)));
        // Rounded to milliseconds, as in Matroska.
        assert_eq!(rate((0..9).map(|n| (n * 1000 / 30) * 90)), Some((30, 1)));
        assert_eq!(rate([0, 3600, 7200, 14_400, 18_000].into_iter()), Some((25, 1)));
        assert_eq!((rate([5].into_iter()), rate([5, 5].into_iter())), (None, None));
        assert_eq!(rate([0, 9_000, 18_000].into_iter()), Some((10_000, 1000)));
    }
}
