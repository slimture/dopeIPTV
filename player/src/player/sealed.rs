//! Picture and sound that only the system can decrypt (Widevine on Android). The system's decoder gets
//! the samples as they are. The picture stays in the chip until it is to be shown, and is then drawn
//! straight into a window, so nobody else can read it. The sound comes back and goes the usual way.
use super::fields::Shot;
use super::{Arrival, Event, Format, HIDDEN, SECOND, Shared, State, show};
use crate::demux::{Lock, Packet};
use crate::net::Cause;
use crate::protect::Vault;
use crate::protect::widevine::form::{self, Form};
use crate::protect::widevine::line::{self, Fault, Line, Sample, Wake};
use crate::protect::widevine::stage::Want;
use crate::protect::widevine::{Seal, Session, Stage};
use crate::video::card::Route;
use crate::video::{self, Card, Colour, Memory, Picture, Pixels, VideoFormat, View};
use std::any::Any;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Why it cannot be recorded, captured as a still or altered.
pub const SEALED: &str = "the picture is copy-protected: it can only be shown";
const NAP: Duration = Duration::from_millis(50);
/// The decoder may be recreated this many times, and the license may be lost this many times.
const AGAIN: usize = 3;
const WITHIN: Duration = Duration::from_secs(60);
/// We skip this many packets without a key frame. If none comes, the marking is wrong.
const KEYLESS: usize = 250;
/// This many packets in a row may be encrypted in a way that cannot be read.
const BROKEN: usize = 10;

/// It does not work, and this is why.
pub(super) struct Halt {
    pub text: String,
    pub cause: Cause,
}

/// A picture that lies in the chip. It has no pixels to read.
struct Window(line::Shot);

impl Memory for Window {
    fn plane(&self, _: usize) -> View<'_> {
        View { samples: video::Samples::U8(&[]), stride: 0, width: 0, height: 0 }
    }
}

impl Card for Window {
    fn any(&self) -> &dyn Any {
        self
    }

    fn spare(&self) -> usize {
        line::SHOTS - 1
    }

    fn present(&self) {
        self.0.show();
    }

    fn is_sealed(&self) -> bool {
        true
    }
}

/// One of the system's decoders, recreated when it, the window or the license disappears.
struct Source {
    form: Form,
    stage: Option<Stage>,
    /// The window is needed also while the decoder is being replaced.
    _want: Option<Want>,
    wake: Wake,
    line: Option<Line>,
    again: Vec<Instant>,
    lost: Option<Instant>,
}

impl Source {
    fn new(form: Form, stage: Option<Stage>, wake: Wake) -> Self {
        Self { form, _want: stage.as_ref().map(Stage::want), stage, wake, line: None, again: Vec::new(), lost: None }
    }

    /// The session that has the key, or nothing while it is on its way.
    fn session(seal: &Seal, what: (&str, &str)) -> Result<Option<Arc<Session>>, Halt> {
        // The system may have taken it without any decoder noticing.
        if let Some(lost) = seal.vault.session(&seal.id).filter(|s| s.is_lost()) {
            seal.vault.lose(&lost);
        }
        // In this order: the answer can come between the questions.
        let coming = seal.vault.is_wanted(&seal.id);
        match seal.vault.session(&seal.id).filter(|s| !s.is_lost()) {
            None if coming => Ok(None),
            None => Err(Halt { text: seal.vault.why(what.0, what.1, false), cause: seal.vault.cause() }),
            session => Ok(session),
        }
    }

    /// Checks whether something has broken. True when the decoder is gone and a new one is needed.
    fn check(&mut self, vault: &Vault) -> Result<bool, Halt> {
        let Some(line) = &self.line else { return Ok(true) };
        let halt = |text: String| Halt { text, cause: Cause::Key };
        match line.fault() {
            None => return Ok(false),
            Some(Fault::Window) => {}
            Some(Fault::Again) => {
                self.again.retain(|at| at.elapsed() < WITHIN);
                self.again.push(Instant::now());
                if self.again.len() > AGAIN {
                    return Err(halt("the system's decoder ends again and again".into()));
                }
            }
            Some(Fault::Lost) => {
                if self.lost.replace(Instant::now()).is_some_and(|at| at.elapsed() < WITHIN) {
                    return Err(halt("the system says that the license is not valid".into()));
                }
                vault.lose(&line.session);
            }
            Some(Fault::Final(text)) => return Err(halt(text)),
        }
        self.line = None;
        Ok(true)
    }

    fn begin(&mut self, session: Arc<Session>) {
        let ndk = session.module().ndk().clone();
        self.line = Some(Line::new(&ndk, self.form.clone(), session, self.stage.clone(), self.wake.clone()));
    }

    /// The sample the way the decoder wants it. Nothing when it is broken.
    fn sample(&self, packet: &mut Packet, seal: &Seal, time: Option<u64>, tag: Option<u64>) -> Option<Sample> {
        let (data, parts) = form::sample(std::mem::take(&mut packet.data), &seal.parts, self.form.nal)?;
        Some(Sample { data, parts, id: seal.id, iv: seal.iv, chained: seal.chained, pattern: seal.pattern, time, tag })
    }
}

/// Why `play` ended.
#[derive(PartialEq, Eq)]
pub(super) enum Over {
    /// Everything has been shown.
    Finished,
    /// The next packet is not encrypted this way, or someone seeked.
    Other,
}

/// The picture.
#[derive(Default)]
pub(super) struct Film {
    source: Option<(Format, Source)>,
    epoch: u64,
    /// This many packets have been skipped while waiting for a key frame. Nothing when that is not needed.
    keyless: Option<usize>,
    /// The decoder is newly created or flushed after what has already been shown.
    behind: bool,
    broken: usize,
    next: Option<i64>,
    /// The next picture is the first after an interruption.
    begins: bool,
    /// How long each picture is shown, in 90 kHz.
    length: u32,
}

enum Step {
    Collect,
    Give(Box<super::Timed<Packet>>),
    /// The decoder is to be drained, because what comes does not connect to what came before. True when the
    /// same one can continue afterwards.
    Drain(bool),
    End,
    Leave,
}

impl Film {
    /// The picture is no longer encrypted. Pictures waiting for their turn are shown anyway.
    pub fn close(&mut self) {
        if self.source.is_some() {
            *self = Self::default();
        }
    }

    /// Plays the encrypted part until it ends or turns into something else.
    pub fn play(&mut self, shared: &Arc<Shared>, epoch: u64, arrival: &mut Arrival) -> Over {
        if self.epoch != epoch {
            (self.epoch, self.next, self.broken, self.begins, self.behind) = (epoch, None, 0, false, false);
            self.keyless = Some(0);
            if let Some(line) = self.source.as_ref().and_then(|s| s.1.line.as_ref()) {
                line.flush();
            }
        }
        if let Some(line) = self.source.as_ref().and_then(|s| s.1.line.as_ref()).filter(|l| l.has_ended()) {
            line.flush();
            self.keyless = Some(0);
        }
        let (mut draining, mut ending) = (None, false);
        loop {
            match self.run(shared, epoch, arrival, &mut draining, &mut ending) {
                Ok(Some(over)) => return over,
                Ok(None) => {}
                Err(halt) => {
                    self.source = None;
                    let mut state = shared.lock();
                    if state.epoch == epoch {
                        let text = if halt.text.starts_with("the picture") { halt.text } else { format!("the picture can't be shown: {}", halt.text) };
                        state.without_picture(text, halt.cause);
                        state.give_up(); // The sound alone is not what someone chose to watch.
                    }
                    drop(state);
                    shared.wake();
                    shared.changed.notify_all();
                    return Over::Other;
                }
            }
        }
    }

    fn run(&mut self, shared: &Arc<Shared>, epoch: u64, arrival: &mut Arrival, draining: &mut Option<bool>, ending: &mut bool) -> Result<Option<Over>, Halt> {
        if !self.collect(shared, epoch, arrival) {
            return Ok(Some(Over::Other));
        }
        let ended = self.source.as_ref().and_then(|s| s.1.line.as_ref()).is_none_or(Line::has_ended);
        if *ending && ended {
            return Ok(Some(Over::Finished));
        }
        if ended && let Some(same) = draining.take() {
            (self.keyless, self.next, self.begins) = (Some(0), None, true);
            if let Some((_, source)) = &mut self.source {
                // The pictures left in the old one are still shown in turn.
                source.line = source.line.take().filter(|_| same);
                source.line.iter().for_each(Line::flush);
            }
        }
        match self.step(shared, epoch, draining.is_some(), *ending)? {
            Step::Collect => {}
            Step::Leave => return Ok(Some(Over::Other)),
            Step::Give(packet) => self.give(*packet)?,
            step @ (Step::Drain(_) | Step::End) => {
                (*draining, *ending) = if let Step::Drain(same) = step { (Some(same), false) } else { (None, true) };
                if let Some(line) = self.source.as_ref().and_then(|s| s.1.line.as_ref()) {
                    line.finish();
                }
            }
        }
        Ok(None)
    }

    /// Waits for something to do.
    fn step(&mut self, shared: &Arc<Shared>, epoch: u64, draining: bool, ending: bool) -> Result<Step, Halt> {
        let mut state = shared.lock();
        loop {
            if state.quit || state.epoch != epoch {
                return Ok(Step::Leave);
            }
            let line = self.source.as_ref().and_then(|s| s.1.line.as_ref());
            if line.is_some_and(|l| l.is_ready() || l.has_ended() && (draining || ending)) {
                return Ok(Step::Collect);
            }
            if let Some((_, source)) = &mut self.source && source.line.is_some() {
                let vault = state.vault.clone();
                if source.check(&vault)? {
                    shared.changed.notify_all(); // The reader may need to fetch a new license.
                    (self.keyless, self.behind) = (Some(0), true);
                    return Ok(Step::Collect);
                }
            }
            if draining || ending {
                state = shared.wait_for(state, NAP);
                continue;
            }
            let Some(front) = state.video.front_mut() else {
                if state.read {
                    return Ok(Step::End);
                }
                state = shared.wait_for(state, NAP);
                continue;
            };
            let running = self.source.as_ref().is_some_and(|s| s.1.line.is_some());
            let Some(seal) = front.item.seal.clone().filter(|_| front.item.lock != Lock::Shut) else {
                return Ok(if running { Step::Drain(false) } else { Step::Leave });
            };
            if std::mem::take(&mut front.fresh) && running {
                return Ok(Step::Drain(true));
            }
            let format = front.format.clone();
            let id = front.item.track;
            let same = self.source.as_ref().is_some_and(|s| Some(&s.0) == format.as_ref());
            if !same {
                if running {
                    return Ok(Step::Drain(false));
                }
                let Some(format) = format else { return Ok(Step::Leave) };
                let info = state.tracks.iter().find(|t| t.id == id).and_then(|t| t.video);
                let form = form::video(format.0, &format.1, info).map_err(|text| Halt { text: format!("the picture can't be shown: {text}"), cause: Cause::Format })?;
                let stage = shared.stage.lock().unwrap_or_else(|e| e.into_inner()).clone();
                self.source = Some((format, Source::new(form, Some(stage), waker(shared))));
                self.keyless.get_or_insert(0);
            }
            let Some((_, source)) = &mut self.source else { return Ok(Step::Leave) };
            let Some(session) = Source::session(&seal, ("the picture", "encrypted"))? else {
                state = shared.wait_for(state, NAP);
                continue;
            };
            match &source.line {
                // Another license takes over. What is in progress is to be shown first.
                Some(line) if !Arc::ptr_eq(&line.session, &session) => return Ok(Step::Drain(false)),
                Some(line) if line.is_full() => {
                    state = shared.wait_for(state, NAP);
                    continue;
                }
                Some(_) => {}
                None => {
                    let level = session.module().level().to_owned();
                    source.begin(session);
                    let why = format!("the picture is copy-protected (Widevine {level}) and decoded by the system, straight to the window, so the picture settings do not apply");
                    state.load.on_card = true;
                    state.journal.add(Event::Decoder(Route { card: Some("the system".into()), why }), Instant::now());
                }
            }
            if std::mem::take(&mut self.behind) {
                state.leave_behind();
            }
            let Some(packet) = state.video.pop_front() else { continue };
            state.video_bytes -= packet.item.data.len();
            state.taken = packet.time.filter(|t| *t != HIDDEN as i64).max(state.taken);
            if let Some(skipped) = &mut self.keyless {
                if !packet.item.keyframe && *skipped < KEYLESS {
                    *skipped += 1;
                    shared.changed.notify_all();
                    continue;
                }
                self.keyless = None;
            }
            drop(state);
            shared.changed.notify_all();
            return Ok(Step::Give(Box::new(packet)));
        }
    }

    fn give(&mut self, mut packet: super::Timed<Packet>) -> Result<(), Halt> {
        let Some((_, source)) = &self.source else { return Ok(()) };
        let (Some(seal), Some(line)) = (packet.item.seal.take(), &source.line) else { return Ok(()) };
        let tag = packet.time.map(|t| t as u64);
        let time = tag.filter(|t| *t != HIDDEN);
        match source.sample(&mut packet.item, &seal, time, tag) {
            Some(sample) => {
                self.broken = 0;
                line.push(sample);
            }
            None => {
                self.broken += 1;
                if self.broken >= BROKEN {
                    return Err(Halt { text: "the picture is locked in a way that can't be split up".into(), cause: Cause::Format });
                }
            }
        }
        // The frame rate may be stated only in the file.
        if let Some(length) = packet.item.duration.filter(|d| (1..=SECOND as u64).contains(d)) {
            self.length = length as u32;
        }
        Ok(())
    }

    /// Queues the finished pictures. False when they are not wanted.
    fn collect(&mut self, shared: &Arc<Shared>, epoch: u64, arrival: &mut Arrival) -> bool {
        loop {
            let Some((format, source)) = &self.source else { return true };
            let Some(shot) = source.line.as_ref().and_then(Line::shot) else { return true };
            if shot.tag == Some(HIDDEN) {
                continue;
            }
            let Some(time) = shot.tag.map(|t| t as i64).or(self.next) else { continue };
            let length = if self.length == 0 { SECOND / 25 } else { i64::from(self.length) };
            self.next = Some(time + length);
            if std::mem::take(&mut self.begins) {
                shared.lock().begins = Some(time);
            }
            let picture = Picture {
                format: VideoFormat {
                    width: source.form.size.0,
                    height: source.form.size.1,
                    aspect: source.form.aspect,
                    rate: (SECOND as u32, length as u32),
                    colour: format.2.map_or_else(Colour::default, |c| Colour::new(c, 0)),
                    ..VideoFormat::default()
                },
                kind: video::Kind::P,
                pixels: Pixels::Card { owner: Arc::new(Window(shot)), at: (0, 0) },
                pts: Some(time as u64),
                progressive: true,
                top_first: true,
                repeat_first: false,
                damaged: false,
                dolby: None,
            };
            if !show(shared, epoch, arrival, &mut vec![Shot { time, length, picture: Arc::new(picture) }]) {
                return false;
            }
        }
    }
}

/// Wakes the threads. The lock keeps the wakeup from being lost.
fn waker(shared: &Arc<Shared>) -> Wake {
    let waiting = Arc::downgrade(shared);
    Arc::new(move || {
        if let Some(shared) = waiting.upgrade() {
            drop(shared.lock());
            shared.changed.notify_all();
        }
    })
}

impl State {
    /// A new decoder starts at the last key frame that should already have been shown, not at what
    /// is older.
    fn leave_behind(&mut self) {
        let Some(now) = self.clock.now(Instant::now()).map(|t| t as i64) else { return };
        let last = self.video.iter().rposition(|p| p.item.keyframe && p.time.is_some_and(|t| t != HIDDEN as i64 && t <= now));
        for _ in 0..last.unwrap_or(0) {
            let Some(old) = self.video.pop_front() else { break };
            self.video_bytes -= old.item.data.len();
        }
    }
}

/// The sound.
pub(super) struct Voice {
    source: Source,
    vault: Vault,
}

impl Voice {
    pub fn new(format: &Format, info: Option<crate::demux::AudioInfo>, vault: &Vault) -> Result<Self, String> {
        let form = form::audio(format.0, &format.1, info)?;
        // The sound thread asks often enough by itself.
        Ok(Self { source: Source::new(form, None, Arc::new(|| {})), vault: vault.clone() })
    }

    /// Can the next packet be handed over? Not while the license is on its way or being replaced.
    pub fn ready(&mut self, seal: &Seal) -> Result<bool, Halt> {
        if self.source.check(&self.vault)? {
            let Some(session) = Source::session(seal, ("the sound", "encrypted"))? else { return Ok(false) };
            self.source.begin(session);
        }
        let Some(line) = &self.source.line else { return Ok(false) };
        if Source::session(seal, ("the sound", "encrypted"))?.is_some_and(|s| !Arc::ptr_eq(&s, &line.session)) {
            line.finish();
            if line.has_ended() {
                self.source.line = None;
            }
            return Ok(false);
        }
        Ok(!line.is_full())
    }

    /// `at` is where in the stream the packet starts, and comes back with the sound.
    pub fn push(&mut self, packet: &Packet, seal: &Seal, time: Option<i64>, at: u64) {
        let time = time.and_then(|t| u64::try_from(t).ok());
        let sample = self.source.sample(&mut packet.clone(), seal, time, Some(at));
        if let (Some(line), Some(sample)) = (&self.source.line, sample) {
            line.push(sample);
        }
    }

    pub fn sound(&self) -> Option<line::Sound> {
        self.source.line.as_ref().and_then(Line::sound)
    }

    /// Nothing more comes. True when everything is out.
    pub fn finish(&mut self) -> bool {
        let Some(line) = &self.source.line else { return true };
        line.finish();
        line.has_ended() || line.fault().is_some()
    }

    /// Forgets what is on its way.
    pub fn flush(&self) {
        if let Some(line) = &self.source.line {
            line.flush();
        }
    }
}
