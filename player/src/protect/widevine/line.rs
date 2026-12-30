//! One of the system's decoders with a license in it, on a thread of its own: encrypted samples in, and
//! out come pictures that stay in the chip until they are shown in the window, or finished sound.
//!
//! The thread ends when something goes wrong, and `fault` says what. Then its owner has to make a new one.
use super::form::Form;
use super::ndk::{self, Codec, END, Lock, Output, Settings};
use super::stage::{Grip, Stage};
use super::{Ndk, Session, drm::SYSTEM};
use crate::protect::Id;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// At most this many samples wait for the decoder.
const INPUTS: usize = 8;
/// This many finished pictures may stay in the chip. If we take more the decoder runs out.
pub const SHOTS: usize = 5;
const SOUNDS: usize = 16;
/// It may stand still this long although there is something to do, and the start may take this long.
const SILENT: Duration = Duration::from_secs(5);
const START: Duration = Duration::from_secs(15);
const TRIES: u32 = 3;
const WAIT: Duration = Duration::from_millis(400);

/// A sample, the way `form::sample` returns it.
pub struct Sample {
    pub data: Vec<u8>,
    pub parts: Vec<(usize, usize)>,
    pub id: Id,
    pub iv: Id,
    pub chained: bool,
    pub pattern: (u32, u32),
    /// When it belongs, in 90 kHz.
    pub time: Option<u64>,
    /// Comes along to what comes out.
    pub tag: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Fault {
    /// The window was taken back.
    Window,
    /// The decoder stopped. A new one with the same license is enough.
    Again,
    /// The license can no longer be used.
    Lost,
    /// It does not work, and this is why.
    Final(String),
}

pub struct Sound {
    pub tag: Option<u64>,
    pub rate: u32,
    pub channels: usize,
    pub pcm: Vec<f32>,
}

struct State {
    inputs: VecDeque<Sample>,
    shots: VecDeque<Shot>,
    sounds: VecDeque<Sound>,
    /// Pictures to be released, and whether they are to be shown.
    releases: VecDeque<(usize, u64, bool)>,
    /// This many pictures from the chip have not been released yet.
    out: usize,
    /// After a flush the old pictures are not valid.
    turn: u64,
    flush: bool,
    /// Nothing more comes, and everything has come out.
    ending: bool,
    ended: bool,
    fault: Option<Fault>,
    closed: bool,
    started: bool,
    /// The thread was alive then.
    beat: Instant,
}

struct Shared {
    state: Mutex<State>,
    changed: Condvar,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

/// A finished picture in the chip. One that is not shown is released when it is dropped.
pub struct Shot {
    shared: Arc<Shared>,
    at: usize,
    turn: u64,
    done: AtomicBool,
    pub tag: Option<u64>,
}

impl Shot {
    fn release(&self, show: bool) {
        if !self.done.swap(true, Ordering::SeqCst) {
            self.shared.lock().releases.push_back((self.at, self.turn, show));
            self.shared.changed.notify_all();
        }
    }

    /// Shows the picture in the window now.
    pub fn show(&self) {
        self.release(true);
    }
}

impl Drop for Shot {
    fn drop(&mut self) {
        self.release(false);
    }
}

pub type Wake = Arc<dyn Fn() + Send + Sync>;

pub struct Line {
    shared: Arc<Shared>,
    pub session: Arc<Session>,
}

impl Drop for Line {
    fn drop(&mut self) {
        let mut state = self.shared.lock();
        state.closed = true;
        state.inputs.clear();
        let (shots, sounds) = (std::mem::take(&mut state.shots), std::mem::take(&mut state.sounds));
        drop(state);
        drop((shots, sounds));
        self.shared.changed.notify_all();
    }
}

impl Line {
    /// With `stage` it is picture, and otherwise sound. `wake` is called when something has happened.
    pub fn new(ndk: &Arc<Ndk>, form: Form, session: Arc<Session>, stage: Option<Stage>, wake: Wake) -> Self {
        let shared = Arc::new(Shared {
            state: Mutex::new(State {
                inputs: VecDeque::new(), shots: VecDeque::new(), sounds: VecDeque::new(), releases: VecDeque::new(), out: 0, turn: 0, flush: false,
                ending: false, ended: false, fault: None, closed: false, started: false, beat: Instant::now(),
            }),
            changed: Condvar::new(),
        });
        let worker = Worker { ndk: ndk.clone(), form, session: session.clone(), shared: shared.clone(), wake, times: VecDeque::new(), last: 0, pcm: None };
        let run = move || {
            let (shared, wake) = (worker.shared.clone(), worker.wake.clone());
            if let Err(fault) = worker.run(stage) {
                shared.lock().fault = Some(fault);
                wake();
            }
        };
        if std::thread::Builder::new().name("locked".into()).spawn(run).is_err() {
            shared.lock().fault = Some(Fault::Final("a thread can't be started".into()));
        }
        Self { shared, session }
    }

    pub fn is_full(&self) -> bool {
        self.shared.lock().inputs.len() >= INPUTS
    }

    pub fn push(&self, sample: Sample) {
        let mut state = self.shared.lock();
        (state.ending, state.ended) = (false, false);
        state.inputs.push_back(sample);
        drop(state);
        self.shared.changed.notify_all();
    }

    /// Nothing more comes.
    pub fn finish(&self) {
        self.shared.lock().ending = true;
        self.shared.changed.notify_all();
    }

    /// Forgets everything on its way.
    pub fn flush(&self) {
        let mut state = self.shared.lock();
        state.inputs.clear();
        state.releases.clear();
        (state.flush, state.turn, state.out) = (true, state.turn + 1, 0);
        (state.ending, state.ended) = (false, false);
        let old = (std::mem::take(&mut state.shots), std::mem::take(&mut state.sounds));
        drop(state);
        drop(old);
        self.shared.changed.notify_all();
    }

    pub fn shot(&self) -> Option<Shot> {
        self.shared.lock().shots.pop_front()
    }

    pub fn sound(&self) -> Option<Sound> {
        let sound = self.shared.lock().sounds.pop_front();
        if sound.is_some() {
            self.shared.changed.notify_all();
        }
        sound
    }

    pub fn is_ready(&self) -> bool {
        let state = self.shared.lock();
        !state.shots.is_empty() || !state.sounds.is_empty()
    }

    /// Everything is out after `finish`.
    pub fn has_ended(&self) -> bool {
        let state = self.shared.lock();
        state.ended && state.shots.is_empty() && state.sounds.is_empty()
    }

    pub fn fault(&self) -> Option<Fault> {
        let state = self.shared.lock();
        // A call that hangs must not take the rest down with it.
        let hangs = || state.beat.elapsed() > if state.started { SILENT } else { START };
        state.fault.clone().or_else(|| hangs().then(|| Fault::Final(MUTE.into())))
    }
}

const MUTE: &str = "the system's decoder does not answer";

struct Worker {
    ndk: Arc<Ndk>,
    form: Form,
    session: Arc<Session>,
    shared: Arc<Shared>,
    wake: Wake,
    /// The microseconds the decoder has been given, and what they mean.
    times: VecDeque<(u64, Option<u64>)>,
    last: u64,
    /// Sample rate, channels and whether it is floating point.
    pcm: Option<(u32, usize, bool)>,
}

impl Worker {
    fn run(mut self, stage: Option<Stage>) -> Result<(), Fault> {
        let shared = self.shared.clone();
        let closed = || {
            let mut state = shared.lock();
            state.beat = Instant::now(); // Waiting for a window is not hanging.
            state.closed
        };
        let grip = match stage.map(|stage| stage.take(&closed)).transpose().map_err(Fault::Final)? {
            Some(None) => return Ok(()),
            Some(Some(grip)) => Some(grip),
            None => None,
        };
        let mut codec = self.start(&grip)?;
        self.shared.lock().started = true;
        // After a flush before anything has come out, the decoder must be given the description again.
        let mut produced = false;
        let mut moved = Instant::now();
        let mut refused: Option<Instant> = None;
        let mut told_end = false;
        loop {
            let mut state = self.shared.lock();
            state.beat = Instant::now();
            if grip.as_ref().is_some_and(Grip::is_revoked) {
                return if state.closed { Ok(()) } else { Err(Fault::Window) };
            }
            if std::mem::take(&mut state.flush) {
                state.started = false;
                drop(state);
                if !produced || codec.flush().is_err() {
                    drop(codec);
                    codec = self.start(&grip)?;
                }
                (produced, told_end, refused, moved) = (false, false, None, Instant::now());
                self.times.clear();
                self.shared.lock().started = true;
                continue;
            }
            let releases = std::mem::take(&mut state.releases);
            let turn = state.turn;
            state.out -= releases.iter().filter(|r| r.1 == turn).count().min(state.out);
            if state.closed && state.out == 0 && releases.is_empty() {
                return Ok(());
            }
            let room = state.out < SHOTS && state.sounds.len() < SOUNDS && !state.closed;
            let input = state.inputs.pop_front();
            let ending = state.ending && input.is_none() && !told_end;
            told_end &= state.ending; // Something came after the end.
            drop(state);
            let mut busy = !releases.is_empty();
            for (at, _, show) in releases.into_iter().filter(|r| r.1 == turn) {
                codec.release(at, show).map_err(|code| self.explain(code, None))?;
            }
            if let Some(sample) = input {
                match self.give(&mut codec, &sample) {
                    Ok(true) => (busy, refused) = (true, None),
                    Ok(false) => self.give_back(sample, turn),
                    // The key may still be on its way, right after the license came.
                    Err(Fault::Again) if self.is_pending(&sample.id) && refused.get_or_insert_with(Instant::now).elapsed() < SILENT => self.give_back(sample, turn),
                    Err(fault) => return Err(fault),
                }
            } else if ending && codec.give(&[], None, self.last + 1, END).map_err(|code| self.explain(code, None))? {
                (told_end, busy) = (true, true);
            }
            if room {
                match codec.output().map_err(|code| self.explain(code, None))? {
                    Output::Ready(at, info) => {
                        (busy, produced) = (true, true);
                        self.take(&mut codec, at, &info, turn, grip.is_some())?;
                    }
                    Output::News => (busy, self.pcm) = (true, None),
                    Output::Nothing => {}
                }
            }
            if busy {
                moved = Instant::now();
                continue;
            }
            let state = self.shared.lock();
            let works = !state.inputs.is_empty() || state.ending && !state.ended;
            if !room || !works {
                moved = moved.max(Instant::now().checked_sub(SILENT / 2).unwrap_or(moved));
            }
            if works && room && state.out == 0 && moved.elapsed() > SILENT {
                return Err(Fault::Final(MUTE.into()));
            }
            // The decoder does not tell us by itself, so we ask often while something is in progress.
            if state.releases.is_empty() && !state.flush {
                let nap = if moved.elapsed() < Duration::from_millis(200) || works && room { 4 } else { 20 };
                drop(self.shared.changed.wait_timeout(state, Duration::from_millis(nap)).unwrap_or_else(PoisonError::into_inner));
            }
        }
    }

    /// The sample did not fit. If the queue has been flushed meanwhile it is no longer wanted.
    fn give_back(&self, sample: Sample, turn: u64) {
        let mut state = self.shared.lock();
        if state.turn == turn && !state.closed {
            state.inputs.push_front(sample);
        }
    }

    fn start(&self, grip: &Option<Grip>) -> Result<Codec, Fault> {
        let mut tries = 0;
        loop {
            tries += 1;
            let code = match self.open(grip) {
                Ok(codec) => return Ok(codec),
                Err(code) => code,
            };
            if tries >= TRIES || !matches!(code, Some(ndk::TAKEN | ndk::RECLAIMED)) {
                return Err(Fault::Final(match code {
                    None => format!("the device can't decode {}", self.form.mime.to_string_lossy()),
                    Some(ndk::TAKEN | ndk::RECLAIMED) => "the device's decoders are busy".into(),
                    Some(code) => format!("the system's decoder could not be started ({code})"),
                }));
            }
            // A player that was just closed may keep the decoder for a while.
            std::thread::sleep(WAIT * tries);
        }
    }

    /// `None` when there is no decoder for the format.
    fn open(&self, grip: &Option<Grip>) -> Result<Codec, Option<i32>> {
        let window = grip.as_ref().map_or(0, |g| g.window);
        let settings = Settings { mime: self.form.mime, numbers: self.form.numbers.clone(), private: &self.form.private };
        let mut code = None;
        // On L1 the picture never leaves the protected memory, and then a special decoder is required.
        // It is named like the usual one, with a suffix.
        if grip.is_some() && self.session.module().level() == "L1" {
            let name = Codec::usual(&self.ndk, self.form.mime).and_then(|c| c.name());
            if let Some(mut codec) = name.and_then(|name| Codec::named(&self.ndk, &(name + ".secure"))) {
                match codec.start(&settings, window, &SYSTEM, self.session.id()) {
                    Ok(()) => return Ok(codec),
                    Err(error) => code = Some(error),
                }
            }
        }
        let mut codec = Codec::usual(&self.ndk, self.form.mime).ok_or(code)?;
        codec.start(&settings, window, &SYSTEM, self.session.id()).map_err(Some)?;
        Ok(codec)
    }

    fn give(&mut self, codec: &mut Codec, sample: &Sample) -> Result<bool, Fault> {
        if sample.pattern != (0, 0) && !codec.has_patterns() {
            return Err(Fault::Final("the film is locked in a way that requires Android 7".into()));
        }
        let mut time = sample.time.map_or(self.last + 1, |t| (u128::from(t) * 100 / 9).min(i64::MAX as u128 / 2) as u64);
        while self.times.iter().any(|t| t.0 == time) {
            time += 1;
        }
        let is_locked = sample.parts.iter().any(|p| p.1 > 0);
        let lock = Lock { key: &sample.id, iv: &sample.iv, chained: sample.chained, pattern: sample.pattern, parts: &sample.parts };
        match codec.give(&sample.data, Some(&lock).filter(|_| is_locked), time, 0) {
            Ok(true) => {}
            Ok(false) => return Ok(false),
            // Larger than the buffer. It is not a real sample, and the next may work.
            Err(0) => return Ok(true),
            Err(code) => return Err(self.explain(code, Some(&sample.id))),
        }
        self.last = time;
        if self.times.len() >= 256 {
            self.times.pop_front();
        }
        self.times.push_back((time, sample.tag));
        Ok(true)
    }

    fn is_pending(&self, id: &Id) -> bool {
        matches!(self.session.status(id), Some(Some(status)) if status > ndk::NOT_ALLOWED)
    }

    /// The NDK only says that it failed, but the status of the keys may say why.
    fn explain(&self, code: i32, id: Option<&Id>) -> Fault {
        if matches!(code, ndk::TAKEN | ndk::RECLAIMED) {
            return Fault::Again;
        }
        if self.session.is_lost() {
            return Fault::Lost;
        }
        match id.map(|id| self.session.status(id)) {
            Some(Some(None)) => Fault::Final("the license lacks the key".into()),
            Some(Some(Some(ndk::NOT_ALLOWED))) => Fault::Final("the license does not allow the screen (HDCP)".into()),
            Some(Some(Some(ndk::EXPIRED))) | Some(None) => Fault::Lost,
            _ => Fault::Again,
        }
    }

    fn take(&mut self, codec: &mut Codec, at: usize, info: &ndk::Info, turn: u64, picture: bool) -> Result<(), Fault> {
        let over = info.flags & END != 0;
        let time = info.time.max(0) as u64;
        // A decoder can split the sound at times of its own. Then the nearest one before applies.
        let tag = self.times.iter().filter(|t| t.0 <= time).max_by_key(|t| t.0).and_then(|t| t.1);
        let empty = over && info.size == 0;
        if picture && !empty {
            let mut state = self.shared.lock();
            if state.turn == turn && !state.closed {
                let shot = Shot { shared: self.shared.clone(), at, turn, done: AtomicBool::new(false), tag };
                state.shots.push_back(shot);
                state.out += 1;
            } else if state.turn == turn {
                state.releases.push_back((at, turn, false));
            }
            state.ended |= over;
        } else {
            let sound = if picture || empty { None } else { self.sound(codec, at, info, tag)? };
            codec.release(at, false).map_err(|code| self.explain(code, None))?;
            let mut state = self.shared.lock();
            if state.turn == turn {
                state.sounds.extend(sound);
                state.ended |= over;
            }
        }
        (self.wake)();
        Ok(())
    }

    fn sound(&mut self, codec: &Codec, at: usize, info: &ndk::Info, tag: Option<u64>) -> Result<Option<Sound>, Fault> {
        let (rate, channels, float) = match self.pcm {
            Some(pcm) => pcm,
            None => {
                let [rate, channels, kind] = codec.numbers([c"sample-rate", c"channel-count", c"pcm-encoding"]);
                // ENCODING_PCM_16BIT and ENCODING_PCM_FLOAT. If it is missing it is 16 bits.
                let float = match kind {
                    None | Some(2) => false,
                    Some(4) => true,
                    Some(other) => return Err(Fault::Final(format!("the system gave sound in an unknown format ({other})"))),
                };
                let (Some(rate @ 1..), Some(channels @ 1..=24)) = (rate, channels) else {
                    return Err(Fault::Final("the system did not say what the sound looks like".into()));
                };
                *self.pcm.insert((rate as u32, channels as usize, float))
            }
        };
        let data = codec.sound(at, info);
        let mut pcm: Vec<f32> = if float {
            data.as_chunks().0.iter().map(|&b| Some(f32::from_ne_bytes(b)).filter(|v| v.is_finite()).unwrap_or(0.0)).collect()
        } else {
            data.as_chunks().0.iter().map(|&b| f32::from(i16::from_ne_bytes(b)) / 32768.0).collect()
        };
        pcm.truncate(pcm.len() / channels * channels);
        Ok((!pcm.is_empty()).then_some(Sound { tag, rate, channels, pcm }))
    }
}
