//! Tests the GPU on what is playing, while software keeps decoding.
//!
//! The packets for the test are copied when the decoder gets them, so there is no new connection, and
//! the pictures to compare with are those shown anyway. Everything else is done in a thread of its own
//! that only holds a weak link to the player, and the heavy work in threads that let the rest go first.
use super::{Format, HIDDEN, Player, SECOND, Shared, State, pulse::Event};
use crate::demux::{Codec, Lock, Packet};
use crate::video::card::trial::{self, LEAST, Outcome, Running, Sample, Verdict, Watch};
use crate::video::card::{self, Maker};
use crate::video::spare::{Spare, Use};
use crate::video::{Picture, effort};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, Weak};
use std::time::{Duration, Instant};

/// This much film is tested, but never more packets or bytes than this.
const FILM: i64 = 2 * SECOND;
const FEW: usize = 24;
const MANY: usize = 120;
const BYTES: usize = 16 << 20;
/// The test waits this long for a picture to start from, and for the last pictures to compare with.
const PATIENCE: Duration = Duration::from_secs(20);
const TAIL: Duration = Duration::from_millis(1500);
const BEAT: Duration = Duration::from_millis(100);
/// Whoever closes the player waits this long for the test to release the GPU.
const GOODBYE: Duration = Duration::from_millis(250);
/// A picture shown this late is a sign that the test disturbs.
const LATE: f64 = 0.1 * SECOND as f64;
/// If software needs this large a share of the CPU, a slow GPU says nothing about the GPU.
const BUSY: f64 = 0.9;

/// The answer to `try_card`, as far as it has come.
#[derive(Debug, Clone, Default, PartialEq)]
pub enum Trial {
    /// No test of what is playing now.
    #[default]
    None,
    Working,
    Done {
        outcome: Outcome,
        /// CPU time for one picture in software, in all threads together, and the time between
        /// two pictures at normal speed. Milliseconds, 0 when they are not known.
        software: f64,
        interval: f64,
    },
}

#[derive(Default)]
struct Inbox {
    format: Option<Format>,
    packets: Vec<Packet>,
    bytes: usize,
    /// The earliest and latest time among the packets.
    span: Option<(i64, i64)>,
    /// The pictures from software. At most one waits to be summed, so that they do not take memory.
    picture: Option<Arc<Picture>>,
    times: Vec<i64>,
    /// The packets are enough, since when, and all the pictures in them have come.
    full: Option<Instant>,
    settled: bool,
    /// The test has fetched its share, and takes no more.
    closed: bool,
}

impl Inbox {
    fn closed() -> Self {
        Self { closed: true, ..Self::default() }
    }
}

pub(super) struct Attempt {
    watch: Arc<Watch>,
    inbox: Mutex<Inbox>,
    changed: Condvar,
    result: Mutex<Trial>,
    begun: Instant,
    /// Dropped pictures in the ten seconds before the test, and since it started.
    before: u64,
    lost: AtomicU64,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

impl Attempt {
    fn new(watch: Arc<Watch>, before: u64) -> Self {
        Self {
            watch, inbox: Mutex::default(), changed: Condvar::new(), result: Mutex::new(Trial::Working),
            begun: Instant::now(), before, lost: AtomicU64::new(0),
        }
    }

    /// The first answer counts. True if it was this one.
    fn answer(&self, trial: Trial) -> bool {
        let mut result = lock(&self.result);
        let first = *result == Trial::Working;
        if first {
            *result = trial;
        }
        first
    }

    fn end(&self, outcome: Outcome) -> bool {
        self.answer(Trial::Done { outcome, software: 0.0, interval: 0.0 })
    }

    /// Aborts the test. The thread stops at the next picture.
    pub fn give_up(&self, why: &str) {
        self.watch.stop();
        self.end(Outcome::new(Verdict::NotNow, why));
        *lock(&self.inbox) = Inbox::closed();
        self.changed.notify_all();
    }
}

impl State {
    /// This many pictures were not shown, and the one shown now is this late. If it was calm before
    /// the test it is aborted at once, otherwise when it gets worse.
    pub(super) fn disturbed(&mut self, lost: u64, late: f64, now: Instant) {
        let Some(attempt) = &self.trial else { return };
        let lost = attempt.lost.fetch_add(lost, Ordering::Relaxed) + lost;
        let worse = if attempt.before == 0 {
            lost > 0 || late > LATE
        } else {
            lost as f64 > 3.0 + 1.5 * attempt.before as f64 * now.saturating_duration_since(attempt.begun).as_secs_f64() / 10.0
        };
        if worse && *lock(&attempt.result) == Trial::Working {
            attempt.give_up("pictures started to arrive too late");
            self.journal.add(Event::Trial(Some(Outcome::new(Verdict::NotNow, "pictures started to arrive too late"))), now);
        }
    }

    /// What is being tested is no longer playing.
    pub(super) fn forget_trial(&mut self) -> Option<Arc<Watch>> {
        let attempt = self.trial.take()?;
        attempt.give_up("something else is playing");
        Some(attempt.watch.clone())
    }
}

impl Player {
    /// Tests in the background whether the GPU can handle what is playing. Playback does not change.
    /// False when there is no test; `trial` says why. Never waits.
    pub fn try_card(&self) -> bool {
        self.start_trial(card::fresh(), true)
    }

    /// Like `try_card`, on a certain GPU.
    #[doc(hidden)]
    pub fn try_card_on(&self, maker: Maker) -> bool {
        self.start_trial(maker, false)
    }

    fn start_trial(&self, maker: Maker, system: bool) -> bool {
        let now = Instant::now();
        let mut state = self.shared.lock();
        if state.trial.as_ref().is_some_and(|a| *lock(&a.result) == Trial::Working && !a.watch.is_silent()) {
            return true;
        }
        let no = |verdict, why: &str| Err(Outcome::new(verdict, why));
        let codec = state.picture.as_ref().map(|p| p.0);
        let running = match codec {
            _ if state.quit || state.error.is_some() || state.video_done => no(Verdict::NotNow, "no picture is playing"),
            None => no(Verdict::NotNow, "no picture is playing yet"),
            Some(codec) if trial::codec(codec).is_none() => no(Verdict::Unsupported, "no GPU decodes the format"),
            _ if state.load.on_card => no(Verdict::NotNow, "the GPU is already decoding"),
            _ if state.locks.0.is_some() => no(Verdict::NotNow, "encrypted films are not tested"),
            _ => Running::new(),
        };
        let before = state.load.missed(0, 0, now);
        let (attempt, running) = match running {
            Ok(running) => (Attempt::new(running.0.clone(), before), Some(running)),
            Err(outcome) => {
                // No thread touches this one, so the sign of life does not matter.
                let attempt = Attempt::new(Arc::new(Watch::default()), before);
                attempt.end(outcome);
                (attempt, None)
            }
        };
        let attempt = Arc::new(attempt);
        state.trial = Some(attempt.clone());
        let Some(running) = running else { return false };
        state.journal.add(Event::Trial(None), now);
        drop(state);
        let (shared, theirs) = (Arc::downgrade(&self.shared), attempt.clone());
        let work = move || work(&theirs, &shared, &maker, system, running);
        let begun = std::thread::Builder::new().name("gpu-test".into()).spawn(work).is_ok();
        if !begun {
            attempt.end(Outcome::new(Verdict::NotNow, "a thread could not be started"));
        }
        begun
    }

    /// How the test is going. Cheap to ask often, and never waits for the GPU.
    pub fn trial(&self) -> Trial {
        let mut state = self.shared.lock();
        let Some(attempt) = state.trial.clone() else { return Trial::None };
        if *lock(&attempt.result) == Trial::Working && attempt.watch.is_silent() {
            let outcome = Outcome::new(Verdict::Silent, "the driver does not answer");
            attempt.watch.stop();
            if attempt.end(outcome.clone()) {
                state.journal.add(Event::Trial(Some(outcome)), Instant::now());
            }
        }
        lock(&attempt.result).clone()
    }

    pub(super) fn end_trial(&self) {
        let watch = self.shared.lock().forget_trial();
        if let Some(watch) = watch {
            watch.wait(GOODBYE);
        }
    }
}

/// What the decoder gets and gives, as seen by the test. Lives in the decoder's thread.
#[derive(Default)]
pub(super) struct Tap {
    attempt: Option<Arc<Attempt>>,
    spare: Spare,
}

impl Tap {
    pub fn follow(&mut self, trial: Option<&Arc<Attempt>>) {
        if self.attempt.as_ref().map(Arc::as_ptr) != trial.map(Arc::as_ptr) {
            self.attempt = trial.cloned();
        }
        if self.attempt.as_ref().is_some_and(|a| a.watch.is_stopped()) {
            self.attempt = None;
        }
    }

    /// Is a test in progress that gets its pictures from here?
    pub fn is_on(&self) -> bool {
        self.attempt.is_some()
    }

    pub fn packet(&mut self, packet: &Packet, format: &Format) {
        let Some(attempt) = &self.attempt else { return };
        let mut inbox = lock(&attempt.inbox);
        if inbox.closed || inbox.full.is_some() {
            return;
        }
        if packet.discontinuity || packet.torn || packet.lock != Lock::Same || inbox.format.as_ref().is_some_and(|f| f != format) {
            *inbox = Inbox::default();
        }
        if inbox.packets.is_empty() {
            let start = match format.0 {
                Codec::H264 | Codec::Hevc => self.spare.look(format.0, &format.1, &packet.data) == Use::Start,
                _ => packet.keyframe,
            };
            if !start || packet.torn {
                return;
            }
            inbox.format = Some(format.clone());
        }
        if let Some(time) = packet.pts.filter(|&t| t != HIDDEN).map(|t| t as i64) {
            let (first, last) = inbox.span.unwrap_or((time, time));
            inbox.span = Some((first.min(time), last.max(time)));
        }
        inbox.bytes += packet.data.len();
        inbox.packets.push(packet.clone());
        let film = inbox.span.map_or(0, |(first, last)| last - first);
        if film >= FILM && inbox.packets.len() >= FEW || inbox.packets.len() >= MANY || inbox.bytes >= BYTES {
            inbox.full = Some(Instant::now());
        }
    }

    pub fn picture(&mut self, picture: &Arc<Picture>) {
        let Some(attempt) = &self.attempt else { return };
        let mut inbox = lock(&attempt.inbox);
        if inbox.closed {
            return;
        }
        let Some((time, (first, last))) = picture.pts.map(|t| t as i64).zip(inbox.span) else { return };
        if (first..=last).contains(&time) {
            inbox.times.push(time);
            if inbox.picture.is_none() && !picture.damaged {
                inbox.picture = Some(picture.clone());
            }
        }
        if time >= last && inbox.full.is_some() {
            inbox.settled = true;
        }
        drop(inbox);
        attempt.changed.notify_all();
    }

    /// Nothing more comes after this, or it is something else.
    pub fn cut(&mut self, over: bool) {
        let Some(attempt) = &self.attempt else { return };
        let mut inbox = lock(&attempt.inbox);
        if inbox.closed {
            return;
        }
        if inbox.full.is_none() && inbox.packets.len() >= LEAST {
            inbox.full = Some(Instant::now());
        } else if inbox.full.is_none() {
            *inbox = Inbox::default();
            if over {
                drop(inbox);
                attempt.give_up("too little is left to test on");
                return;
            }
        }
        inbox.settled |= inbox.full.is_some();
        drop(inbox);
        attempt.changed.notify_all();
    }
}

/// The time between two pictures. Skipped pictures leave gaps, and those are not counted.
fn interval(mut times: Vec<i64>) -> f64 {
    times.sort_unstable();
    let mut steps: Vec<i64> = times.windows(2).map(|w| w[1] - w[0]).filter(|&s| s > 0).collect();
    steps.sort_unstable();
    let Some(&middle) = steps.get(steps.len() / 2) else { return 0.0 };
    steps.retain(|&s| 2 * s < 3 * middle);
    steps.iter().sum::<i64>() as f64 / steps.len() as f64 * 1000.0 / SECOND as f64
}

/// Waits for the packets, and sums the pictures from software as they come.
fn collect(attempt: &Attempt) -> Result<Sample, Outcome> {
    let mut right = HashMap::new();
    let mut inbox = lock(&attempt.inbox);
    loop {
        attempt.watch.beat();
        if attempt.watch.is_stopped() {
            return Err(Outcome::new(Verdict::NotNow, "the test was cancelled"));
        }
        if let Some(picture) = inbox.picture.take() {
            drop(inbox);
            // The picture is released there too: that takes time when it is large.
            right.extend(effort::behind(move || picture.pts.map(|time| (time, trial::sum(&picture)))));
            inbox = lock(&attempt.inbox);
            continue;
        }
        if inbox.settled || inbox.full.is_some_and(|at| at.elapsed() > TAIL) {
            break;
        }
        if inbox.full.is_none() && attempt.begun.elapsed() > PATIENCE {
            return Err(Outcome::new(Verdict::NotNow, "nothing arrived to test on"));
        }
        inbox = attempt.changed.wait_timeout(inbox, BEAT).unwrap_or_else(|e| e.into_inner()).0;
    }
    let Inbox { format: Some((codec, private, _)), packets, times, .. } = std::mem::replace(&mut *inbox, Inbox::closed()) else {
        return Err(Outcome::new(Verdict::NotNow, "nothing arrived to test on"));
    };
    let interval = interval(times);
    if interval <= 0.0 {
        return Err(Outcome::new(Verdict::NotNow, "the frame rate is not known"));
    }
    Ok(Sample { codec, private, packets, right, interval })
}

fn work(attempt: &Attempt, shared: &Weak<Shared>, maker: &Maker, system: bool, running: Running) {
    let mut interval = 0.0;
    let tried = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let sample = match collect(attempt) {
            Ok(sample) => sample,
            Err(outcome) => {
                *lock(&attempt.inbox) = Inbox::closed();
                return outcome;
            }
        };
        interval = sample.interval;
        let mut outcome = trial::run(&sample, maker, &attempt.watch);
        if system && outcome.name.is_empty() && outcome.verdict == Verdict::Unsupported {
            attempt.watch.beat();
            (outcome.name, outcome.driver) = card::identity().unwrap_or_default();
        }
        outcome
    }));
    let mut outcome = tried.unwrap_or_else(|_| Outcome::new(Verdict::NotNow, "an error in our code for the test"));
    // Released before the answer, so that whoever gets it can test again at once.
    drop(running);
    let Some(shared) = shared.upgrade() else { return };
    let mut state = shared.lock();
    // Something else may have started playing. Then the test has already got its answer.
    let ours = state.trial.as_ref().is_some_and(|a| std::ptr::eq(Arc::as_ptr(a), attempt));
    if !ours {
        return;
    }
    let now = Instant::now();
    let load = state.load.now(1.0, now);
    if outcome.verdict == Verdict::Slow && (load.lately > 0 || load.share.is_some_and(|s| s >= BUSY)) {
        outcome = Outcome { verdict: Verdict::NotNow, why: "the computer had too much else to do".into(), ..outcome };
    }
    if attempt.answer(Trial::Done { outcome: outcome.clone(), software: load.picture, interval }) {
        state.journal.add(Event::Trial(Some(outcome)), now);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::{Kind, Plane, VideoFormat};

    /// Once the packets are fetched nothing more is collected, and the film ending does not abort the test.
    #[test]
    fn det_hamtade_ar_nog() {
        let attempt = Arc::new(Attempt::new(Arc::new(Watch::default()), 0));
        let mut tap = Tap { attempt: Some(attempt.clone()), ..Tap::default() };
        let format: Format = (Codec::Vp9, Arc::from([]), Default::default());
        let give = |tap: &mut Tap, from: u64| {
            for n in from..from + 60 {
                tap.packet(&Packet { pts: Some(n * 3600), keyframe: n == from, data: vec![0; 100].into(), ..Packet::default() }, &format);
                let plane = || Plane { data: vec![0u8; 4], stride: 2 };
                let picture = Picture {
                    format: VideoFormat { width: 2, height: 2, ..VideoFormat::default() }, kind: Kind::I,
                    pixels: std::array::from_fn(|_| plane()).into(), pts: Some(n * 3600), progressive: true, top_first: true,
                    repeat_first: false, damaged: false, dolby: None,
                };
                tap.picture(&Arc::new(picture));
            }
        };
        give(&mut tap, 0);
        assert!(collect(&attempt).is_ok_and(|sample| sample.packets.len() > FEW && sample.interval == 40.0));
        give(&mut tap, 100);
        tap.cut(true);
        let inbox = lock(&attempt.inbox);
        assert!(inbox.packets.is_empty() && inbox.picture.is_none() && inbox.times.is_empty());
        assert_eq!(*lock(&attempt.result), Trial::Working);
    }

    #[test]
    fn luckor_andrar_inte_takten() {
        let all: Vec<i64> = (0..50).map(|n| n * 3600).collect();
        assert_eq!(interval(all.clone()), 40.0);
        assert_eq!(interval(all.iter().copied().filter(|t| t / 3600 % 5 != 0).rev().collect()), 40.0);
        // 59.94 pictures per second in whole milliseconds.
        let film = interval((0..60).map(|n| (n * 1001 / 60) * 90).collect());
        assert!((film - 1001.0 / 60.0).abs() < 0.1, "{film}");
        assert_eq!((interval(vec![]), interval(vec![7])), (0.0, 0.0));
    }
}
