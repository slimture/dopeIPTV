//! The thread that has the chip. It feeds in the pictures, takes them out in the order the chip
//! delivers them, and answers in the order they came.
use super::ndk::{Codec as Decoder, END, Ndk, Output, P010, FLEXIBLE, READ, Reader, SAMPLED, Settings, TAKEN};
use super::surface::{Shape, Surface, grey, hinder, most};
use crate::video::card::{Codec, Fault, Reply, SILENT};
use crate::video::Pixels;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicU8, AtomicUsize, Ordering::Relaxed};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, TryRecvError};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// A new start.
pub struct Begin {
    pub shape: Shape,
    /// csd-0 and csd-1.
    pub private: [Vec<u8>; 2],
    /// It should be possible to draw the pictures as they are.
    pub direct: bool,
    /// The first picture is not a clean key frame.
    pub open: bool,
}

pub enum Job {
    Begin(Begin),
    Picture { data: Vec<u8>, time: i64, direct: bool, reply: Reply },
    /// The chip decodes the picture but never delivers it.
    Silent { data: Vec<u8>, time: i64, reply: Reply },
    /// The picture's data is in the next packet.
    Hidden(Reply),
    End,
}

impl Job {
    fn reply(self) -> Option<Reply> {
        match self {
            Self::Picture { reply, .. } | Self::Silent { reply, .. } | Self::Hidden(reply) => Some(reply),
            Self::Begin(_) | Self::End => None,
        }
    }
}

#[derive(Clone, Copy, Default, PartialEq, Eq)]
enum Life {
    #[default]
    Runs,
    Over,
    /// Nobody is waiting for the thread any longer.
    Left,
}

/// What the thread shares with the one feeding it.
#[derive(Default)]
pub struct Shared {
    closed: AtomicBool,
    life: Mutex<Life>,
    changed: Condvar,
    /// Why the latest picture went through memory, although someone could draw it.
    obstacle: AtomicU8,
    /// Someone is waiting for the next picture.
    hungry: AtomicBool,
}

const OBSTACLES: [Option<&str>; 3] = [None, Some("the chip's pictures can't be shared"), Some("too many pictures are waiting to be drawn")];

impl Shared {
    pub fn close(&self) {
        self.closed.store(true, Relaxed);
    }

    pub fn hurry(&self, late: bool) {
        self.hungry.store(late, Relaxed);
    }

    pub fn obstacle(&self) -> Option<&'static str> {
        OBSTACLES[usize::from(self.obstacle.load(Relaxed))]
    }

    fn life(&self) -> MutexGuard<'_, Life> {
        self.life.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Waits for the thread to end. Otherwise it is stuck in the chip, and is left behind.
    pub fn wait(&self, ndk: &Ndk, time: Duration) {
        let runs = |life: &mut Life| *life == Life::Runs;
        let (mut life, _) = self.changed.wait_timeout_while(self.life(), time, runs).unwrap_or_else(|e| e.into_inner());
        if *life == Life::Runs {
            *life = Life::Left;
            ndk.stuck.fetch_add(1, Relaxed);
        }
    }
}

/// Reports when the thread is over, however it ended.
struct Guard(Arc<Ndk>, Arc<Shared>);

impl Drop for Guard {
    fn drop(&mut self) {
        let mut life = self.1.life();
        if std::mem::replace(&mut *life, Life::Over) == Life::Left {
            self.0.stuck.fetch_sub(1, Relaxed);
        }
        self.1.changed.notify_all();
    }
}

enum State {
    /// The chip has it.
    Waiting { time: i64, direct: bool },
    Hidden,
    Ready { time: i64, pixels: Pixels },
}

struct Entry {
    state: State,
    reply: Reply,
}

/// A running decoder. It is dropped before its reader.
struct Run {
    codec: Decoder,
    reader: Arc<Reader>,
    begin: Begin,
    /// The pictures can be drawn as they are.
    shared: bool,
    /// Pictures in and out since the start.
    given: usize,
    got: usize,
    since: Instant,
    /// The chip knows that nothing more is coming, and has delivered everything.
    ended: bool,
    empty: bool,
}

pub struct Worker {
    ndk: Arc<Ndk>,
    shared: Arc<Shared>,
    codec: Codec,
    run: Option<Run>,
    /// Opened but not running yet.
    fresh: Option<Decoder>,
    jobs: VecDeque<Job>,
    entries: VecDeque<Entry>,
    /// A finished picture waiting for a slot: its number in the chip, time, and since when.
    held: Option<(usize, i64, Instant)>,
    /// The latest picture waited in vain for a slot. Until one becomes free nobody tries again.
    tight: bool,
    /// Pictures that someone still has and has not drawn.
    out: Arc<AtomicUsize>,
    /// An empty picture, for hidden pictures.
    blank: Option<(Shape, Pixels)>,
}

/// A finished picture may take this long to reach the reader.
const ARRIVAL: Duration = Duration::from_secs(1);
/// A picture waits this long for a slot to become free, when someone wants it, before it is
/// copied instead.
const ROOM: Duration = Duration::from_millis(30);

fn gone(why: &str) -> Fault {
    Fault::Gone(why.into())
}

fn broke(code: i32) -> Fault {
    Fault::Gone(format!("MediaCodec stopped working ({code})"))
}

fn mime(codec: Codec) -> &'static std::ffi::CStr {
    match codec {
        Codec::H264 => c"video/avc",
        Codec::Hevc => c"video/hevc",
        Codec::Vp9 => c"video/x-vnd.on2.vp9",
        Codec::Av1 => c"video/av01",
    }
}

fn first(ndk: &Arc<Ndk>, codec: Codec, any: bool) -> Result<(Decoder, String), Fault> {
    let decoder = Decoder::new(ndk, mime(codec)).ok_or_else(|| Fault::Never("the phone has no decoder for the format".into()))?;
    let name = decoder.name();
    // Google's own in software. "c2.google." on the other hand is chips in their phones.
    if !any && name.as_ref().is_some_and(|name| name.starts_with("OMX.google.") || name.starts_with("c2.android.")) {
        return Err(Fault::Never("the phone only has a software decoder for the format".into()));
    }
    Ok((decoder, name.map_or("MediaCodec".into(), |name| format!("{name} (MediaCodec)"))))
}

impl Worker {
    pub fn run(ndk: Arc<Ndk>, shared: Arc<Shared>, codec: Codec, any: bool, queue: Receiver<Job>, opened: Sender<Result<String, Fault>>) {
        let _guard = Guard(ndk.clone(), shared.clone());
        let decoder = match first(&ndk, codec, any) {
            Ok((decoder, name)) => {
                let _ = opened.send(Ok(name));
                decoder
            }
            Err(fault) => {
                let _ = opened.send(Err(fault));
                return;
            }
        };
        let (jobs, entries, out) = (VecDeque::new(), VecDeque::new(), Arc::default());
        let mut worker = Self { ndk, shared, codec, run: None, fresh: Some(decoder), jobs, entries, held: None, tight: false, out, blank: None };
        if let Some(fault) = worker.work(&queue) {
            // The first reply states the error. The others are dropped.
            let replies = worker.entries.drain(..).map(|entry| entry.reply).chain(worker.jobs.drain(..).filter_map(Job::reply)).collect::<Vec<_>>();
            for reply in replies {
                reply.fail(fault.clone());
            }
            drop(worker);
            queue.into_iter().filter_map(Job::reply).for_each(|reply| reply.fail(fault.clone()));
        }
    }

    /// Until nobody wants the pictures any longer, or something goes wrong.
    fn work(&mut self, queue: &Receiver<Job>) -> Option<Fault> {
        let mut quiet = 0u32;
        loop {
            loop {
                match queue.try_recv() {
                    Ok(job) => self.jobs.push_back(job),
                    Err(TryRecvError::Empty) => break,
                    Err(TryRecvError::Disconnected) => return None,
                }
            }
            match self.step() {
                Ok(true) => {
                    quiet = 0;
                    continue;
                }
                Ok(false) => quiet += 1,
                Err(fault) => return Some(fault),
            }
            // The chip does not notify, so it is polled. More and more rarely when nothing happens, as
            // when paused.
            let next = if self.jobs.is_empty() && self.entries.is_empty() {
                queue.recv().map_err(|_| RecvTimeoutError::Disconnected)
            } else {
                let nap = if quiet > 60 { 50 } else { 10.min(1 << quiet.min(4)) };
                queue.recv_timeout(Duration::from_millis(nap))
            };
            match next {
                Ok(job) => self.jobs.push_back(job),
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return None,
            }
        }
    }

    /// One round. False when nothing happened.
    fn step(&mut self) -> Result<bool, Fault> {
        let given = self.input()?;
        let got = self.output()?;
        self.settle();
        if self.run.as_ref().is_some_and(|run| run.begin.open && run.got == 0 && run.given >= 20 && run.since.elapsed() > ARRIVAL) {
            self.ndk.no_open.fetch_or(1 << self.codec as u8, Relaxed);
            return Err(gone("the chip did not start on the picture"));
        }
        Ok(given || got)
    }

    fn input(&mut self) -> Result<bool, Fault> {
        let mut moved = false;
        while let Some(job) = self.jobs.pop_front() {
            let back = self.job(job)?;
            if let Some(job) = back {
                self.jobs.push_front(job);
                break;
            }
            moved = true;
        }
        Ok(moved)
    }

    /// Returns the job when the chip has no room yet.
    fn job(&mut self, job: Job) -> Result<Option<Job>, Fault> {
        match job {
            Job::Hidden(reply) => self.entries.push_back(Entry { state: State::Hidden, reply }),
            Job::Picture { data, time, direct, reply } => {
                if !self.give(&data, time)? {
                    return Ok(Some(Job::Picture { data, time, direct, reply }));
                }
                self.entries.push_back(Entry { state: State::Waiting { time, direct }, reply });
            }
            Job::Silent { data, time, reply } => {
                if !self.give(&data, time)? {
                    return Ok(Some(Job::Silent { data, time, reply }));
                }
                self.entries.push_back(Entry { state: State::Hidden, reply });
            }
            Job::End => {
                if !self.end()? {
                    return Ok(Some(Job::End));
                }
            }
            Job::Begin(begin) => {
                // Everything on its way must come out first.
                if self.held.is_some() || self.entries.iter().any(|entry| matches!(entry.state, State::Waiting { .. })) {
                    self.end()?;
                    return Ok(Some(Job::Begin(begin)));
                }
                self.begin(begin)?;
            }
        }
        Ok(None)
    }

    fn give(&mut self, data: &[u8], time: i64) -> Result<bool, Fault> {
        let run = self.run.as_mut().filter(|run| !run.ended).ok_or_else(|| gone("no decoder"))?;
        let given = run.codec.give(data, time as u64, 0).map_err(|code| if code == 0 { gone("the picture is larger than the chip's room") } else { broke(code) })?;
        if given {
            if run.given == 0 {
                run.since = Instant::now();
            }
            run.given += 1;
        }
        Ok(given)
    }

    /// Says that nothing more is coming, so that the chip delivers everything it has.
    fn end(&mut self) -> Result<bool, Fault> {
        if let Some(run) = self.run.as_mut().filter(|run| !run.ended) {
            run.ended = run.codec.give(&[], 0, END).map_err(broke)?;
            return Ok(run.ended);
        }
        Ok(true)
    }

    fn begin(&mut self, begin: Begin) -> Result<(), Fault> {
        // The same shape: then it is enough that the chip forgets what it has.
        if let Some(run) = self.run.as_mut().filter(|run| run.begin.shape == begin.shape && run.begin.direct == begin.direct)
            && run.codec.flush().is_ok()
        {
            (run.begin, run.given, run.got, run.ended, run.empty) = (begin, 0, 0, false, false);
            return Ok(());
        }
        // The old one gives back the chip before the new one.
        self.run = None;
        let shape = begin.shape;
        let formats = if shape.deep { &[P010, FLEXIBLE][..] } else { &[FLEXIBLE] };
        let usages = if begin.direct { &[READ | SAMPLED, READ][..] } else { &[READ] };
        let images = if begin.direct { most(&shape) + 2 } else { 4 };
        let (_, _, w, h) = shape.visible;
        let settings = Settings { mime: mime(self.codec), size: (w, h), most: (shape.coded.0 * shape.coded.1 * 3 / 4).max(512 << 10), private: [&begin.private[0], &begin.private[1]] };
        let mut code = 0;
        for (&usage, &format) in usages.iter().flat_map(|usage| formats.iter().map(move |format| (usage, format))) {
            let made = Reader::new(&self.ndk, shape.coded, format, usage, images).and_then(|reader| Ok((reader.window()?, reader)));
            let (window, reader) = match made {
                Ok((window, reader)) => (window, Arc::new(reader)),
                Err(error) => {
                    code = error;
                    continue;
                }
            };
            let codec = self.fresh.take().or_else(|| Decoder::new(&self.ndk, mime(self.codec)));
            let mut codec = codec.ok_or_else(|| gone("the chip is busy"))?;
            match codec.start(&settings, window) {
                Ok(()) => {
                    let shared = usage & SAMPLED != 0;
                    self.run = Some(Run { codec, reader, begin, shared, given: 0, got: 0, since: Instant::now(), ended: false, empty: false });
                    return Ok(());
                }
                Err(error) if TAKEN.contains(&error) => return Err(Fault::Gone(format!("the chip is busy ({error})"))),
                Err(error) => code = error,
            }
        }
        Err(Fault::Never(format!("MediaCodec can't handle the stream ({code})")))
    }

    fn output(&mut self) -> Result<bool, Fault> {
        let Some(run) = &mut self.run else { return Ok(false) };
        if self.held.is_none() {
            if run.empty {
                return Ok(false);
            }
            match run.codec.output().map_err(broke)? {
                Output::Nothing => return Ok(false),
                Output::News => return Ok(true),
                Output::Picture(at, info) => {
                    run.empty = info.flags & END != 0;
                    let wanted = |entry: &Entry| matches!(entry.state, State::Waiting { time, .. } if time == info.time);
                    if run.empty && info.size == 0 || !self.entries.iter().any(wanted) {
                        run.codec.release(at, false).map_err(broke)?;
                    } else {
                        self.held = Some((at, info.time, Instant::now()));
                    }
                }
            }
        }
        if !self.fetch()? {
            return Ok(false);
        }
        let empty = self.run.as_ref().is_some_and(|run| run.empty);
        self.missing(empty)?;
        Ok(true)
    }

    /// Fetches the picture that is waiting. False when it has to wait for a slot.
    fn fetch(&mut self) -> Result<bool, Fault> {
        let (Some((at, time, since)), Some(run)) = (self.held, &mut self.run) else { return Ok(true) };
        let found = self.entries.iter_mut().find_map(|entry| match entry.state {
            State::Waiting { time: own, direct } if own == time => Some((entry, direct)),
            _ => None,
        });
        let Some((_, direct)) = found else { return Ok(true) };
        let wanted = direct && hinder().is_none();
        let most = most(&run.begin.shape);
        let full = self.out.load(Relaxed) >= most;
        if wanted && run.shared && full {
            // When paused there is plenty of time. Otherwise the one drawing soon drops one, but if we are
            // the ones who have the pictures, because they are waiting for their turn, no slot will come.
            let own = self.entries.iter().filter(|entry| matches!(entry.state, State::Ready { pixels: Pixels::Card { .. }, .. })).count();
            let patient = own + 3 < most && !self.tight && since.elapsed() < ROOM;
            if patient || !self.shared.hungry.load(Relaxed) {
                return Ok(false);
            }
        }
        self.tight = full;
        self.held = None;
        run.codec.release(at, true).map_err(broke)?;
        let start = Instant::now();
        let image = loop {
            match run.reader.next() {
                Ok(Some(image)) => break image,
                Ok(None) if self.shared.closed.load(Relaxed) => return Err(gone("the stream has ended")),
                Ok(None) if start.elapsed() > ARRIVAL => return Err(gone(SILENT)),
                Ok(None) => std::thread::sleep(Duration::from_micros(300)),
                Err(code) if run.got == 0 => return Err(Fault::Never(format!("the chip's picture can't be fetched ({code})"))),
                Err(code) => return Err(broke(code)),
            }
        };
        let surface = Surface::new(image, run.begin.shape).map_err(Fault::Never)?;
        if run.got == 0 {
            surface.readable().map_err(Fault::Never)?;
        }
        run.got += 1;
        let shared = run.shared && surface.hardware().is_some();
        self.shared.obstacle.store(if !wanted { 0 } else if !shared { 1 } else { 2 * u8::from(full) }, Relaxed);
        let pixels = if wanted && shared && !full {
            Pixels::Card { owner: Arc::new(surface.counted(&self.out)), at: (0, 0) }
        } else {
            surface.copy().map_err(Fault::Gone)?
        };
        for entry in &mut self.entries {
            if matches!(entry.state, State::Waiting { time: own, .. } if own == time) {
                entry.state = State::Ready { time, pixels };
                break;
            }
        }
        Ok(true)
    }

    /// Did the chip skip a picture? It delivers them in display order, so when two later ones have
    /// come, it is not coming.
    fn missing(&self, empty: bool) -> Result<(), Fault> {
        for entry in &self.entries {
            let State::Waiting { time, .. } = entry.state else { continue };
            let later = self.entries.iter().filter(|other| matches!(other.state, State::Ready { time: other, .. } if other > time)).count();
            if later >= 2 || empty {
                return Err(gone("the chip skipped a picture"));
            }
        }
        Ok(())
    }

    /// Answers everything that is ready, in the order the pictures came.
    fn settle(&mut self) {
        while self.entries.front().is_some_and(|entry| !matches!(entry.state, State::Waiting { .. })) {
            let Some(entry) = self.entries.pop_front() else { return };
            let pixels = match entry.state {
                State::Ready { pixels, .. } => pixels,
                _ => self.blank(),
            };
            // The chip does not say whether something in the picture was wrong. That only shows in what
            // the front end knows.
            entry.reply.done(pixels, true);
        }
    }

    fn blank(&mut self) -> Pixels {
        let shape = self.run.as_ref().map_or(Shape { coded: (2, 2), visible: (0, 0, 2, 2), deep: false }, |run| run.begin.shape);
        if self.blank.as_ref().is_none_or(|(old, _)| *old != shape) {
            self.blank = Some((shape, grey(&shape)));
        }
        self.blank.as_ref().map_or_else(|| grey(&shape), |(_, pixels)| pixels.clone())
    }
}
