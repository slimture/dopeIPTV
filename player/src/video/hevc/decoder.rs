//! The decoder: from packets to finished pictures in display order.
//!
//! With several threads several pictures are decoded at the same time. A picture that builds on
//! another waits for the rows it needs, see `frame.rs`.
use std::any::Any;
use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;

use super::cabac::Cabac;
use super::ctu::Info;
use super::frame::{Format, Frame, FrameBuf, FrameInfo, Recycler};
use super::frontend::Frontend;
use super::picture::{Event, Picture, Shown};
use super::rows;
use super::sps::Sps;
use crate::demux::Packet;
use crate::video::budget::{Budget, Charge, TOO_MUCH};
use crate::video::effort;

/// A picture to decode, with the pictures it builds on in the same order as
/// `Picture::refs`.
struct Job {
    number: u64,
    picture: Box<Picture>,
    frame: Arc<FrameBuf>,
    refs: Vec<Arc<FrameBuf>>,
    verify: bool,
    coarse: bool,
}

/// How it went. `hash` is whether the picture's checksum matched, when there was
/// one and it was to be compared.
struct Outcome {
    number: u64,
    hash: Option<bool>,
    /// Decoding crashed, see `Decoder::survive`.
    panic: Option<Box<dyn Any + Send>>,
}

/// Working memory that carries over from picture to picture.
#[derive(Default)]
struct Bench {
    info: Info,
    cabac: Cabac,
}

/// Makes sure the picture is finished whatever happens, so that nobody is left
/// waiting for it.
struct Finish<'a>(&'a FrameBuf);

impl Drop for Finish<'_> {
    fn drop(&mut self) {
        if std::thread::panicking() {
            self.0.set_damaged();
        }
        self.0.finish();
    }
}

fn run(job: &Job, bench: &mut Bench) -> Outcome {
    let (picture, frame) = (&*job.picture, &*job.frame);
    let finish = Finish(frame);
    let refs: Vec<&FrameBuf> = job.refs.iter().map(|frame| &**frame).collect();
    if frame.format.bytes() == 1 {
        rows::decode::<u8>(picture, job.coarse, frame, &refs, &mut bench.info, &mut bench.cabac);
    } else {
        rows::decode::<u16>(picture, job.coarse, frame, &refs, &mut bench.info, &mut bench.cabac);
    }
    // A picture is no more whole than those it builds on.
    for reference in &refs[..picture.curr_refs().min(refs.len())] {
        reference.wait(usize::MAX);
        if reference.damaged() {
            frame.inherit();
        }
    }
    let hash = picture.hash.as_ref().filter(|_| job.verify).map(|hash| frame.matches(hash));
    if hash == Some(false) {
        frame.set_damaged();
    }
    drop(finish);
    Outcome { number: job.number, hash, panic: None }
}

/// Like `run`, but an error in the decoder itself stops here and comes along
/// in the answer. The picture is then damaged.
fn guarded(job: &Job, bench: &mut Bench) -> Outcome {
    catch_unwind(AssertUnwindSafe(|| run(job, bench))).unwrap_or_else(|panic| {
        // The working memory cannot be trusted after that.
        *bench = Bench::default();
        Outcome { number: job.number, hash: None, panic: Some(panic) }
    })
}

/// Called from another thread when a picture has been finished.
type Waker = Arc<dyn Fn() + Send + Sync>;

/// The threads that decode. They take the pictures in the order they come.
struct Pool {
    jobs: Option<Sender<Job>>,
    outcomes: Receiver<Outcome>,
    workers: Vec<JoinHandle<()>>,
}

impl Pool {
    fn new(threads: usize, waker: &Arc<Mutex<Option<Waker>>>) -> Self {
        let (jobs, queue) = channel::<Job>();
        let (report, outcomes) = channel();
        let queue = Arc::new(Mutex::new(queue));
        let workers = (0..threads)
            .map(|_| {
                let (queue, report, waker) = (queue.clone(), report.clone(), waker.clone());
                let effort = effort::here();
                std::thread::spawn(move || {
                    effort::join(effort);
                    let mut bench = Bench::default();
                    loop {
                        let job = queue.lock().unwrap_or_else(|e| e.into_inner()).recv();
                        let Ok(job) = job else { break };
                        let outcome = guarded(&job, &mut bench);
                        drop(job);
                        effort::tick();
                        if report.send(outcome).is_err() {
                            break;
                        }
                        let waker = waker.lock().unwrap_or_else(|e| e.into_inner()).clone();
                        if let Some(waker) = waker {
                            waker();
                        }
                    }
                })
            })
            .collect();
        Self { jobs: Some(jobs), outcomes, workers }
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        // The queue is closed, and the threads finish what is in it.
        self.jobs = None;
        for worker in self.workers.drain(..) {
            let _ = worker.join();
        }
    }
}

/// A picture to be shown when it is finished.
struct Pending {
    frame: Arc<FrameBuf>,
    info: FrameInfo,
}

/// Decodes HEVC in software. Feed it with `push` (byte stream, Annex B)
/// or `configure` and `push_sample` (Matroska and MP4), and fetch
/// the pictures with `next_frame`.
pub struct Decoder {
    frontend: Frontend,
    /// Events to take before those in the front end, see `resume`.
    early: VecDeque<Event>,
    /// Stop at the next starting point, and whether that has happened.
    pause: bool,
    paused: bool,
    /// The surfaces that the decoded picture buffer holds, by number.
    surfaces: Vec<(u32, Arc<FrameBuf>)>,
    recycler: Arc<Recycler>,
    pub(in crate::video) budget: Budget,
    /// The threads' working memory for pictures of that shape.
    benches: Option<(Format, Charge)>,
    /// Gray picture to build on when the right one is missing.
    grey: Option<Arc<FrameBuf>>,
    bench: Bench,
    threads: usize,
    pool: Option<Pool>,
    waker: Arc<Mutex<Option<Waker>>>,
    /// The pictures being decoded right now.
    running: Vec<u64>,
    jobs: u64,
    /// Pictures in display order that are waiting to be finished.
    pending: VecDeque<Pending>,
    /// The stream is over: wait for everything.
    flushing: bool,
    /// Compare each picture with the checksum in the stream, when there is one.
    /// A picture that does not match counts as damaged.
    pub verify_hash: bool,
    /// Pictures whose checksum matched, and that did not match.
    pub hash_matches: u64,
    pub hash_mismatches: u64,
    /// Pictures that could not be decoded because the stream uses something
    /// we do not support, and what it was most recently.
    pub refused: u64,
    /// Pictures that were not filtered, see `set_coarse`.
    pub coarsened: u64,
    coarse: bool,
    pub unsupported: Option<&'static str>,
    /// An error in the decoder itself (a panic) while a picture is being decoded is passed
    /// on to the caller, in whichever thread it happened. With
    /// `survive` the picture becomes damaged instead and the error is counted in
    /// `crashes`, so that the rest of the stream can be watched.
    pub survive: bool,
    pub crashes: u64,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

/// The shape of the picture according to the parameters of the sequence.
pub(in crate::video) fn format(sps: &Sps) -> Format {
    Format {
        width: sps.width as usize,
        height: sps.height as usize,
        chroma: sps.chroma_array_type(),
        depth_luma: sps.bit_depth_luma,
        depth_chroma: sps.bit_depth_chroma,
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self {
            frontend: Frontend::new(),
            early: VecDeque::new(),
            pause: false,
            paused: false,
            surfaces: Vec::new(),
            recycler: Arc::default(),
            budget: Budget::default(),
            benches: None,
            grey: None,
            bench: Bench::default(),
            threads: 1,
            pool: None,
            waker: Arc::default(),
            running: Vec::new(),
            jobs: 0,
            pending: VecDeque::new(),
            flushing: false,
            verify_hash: true,
            hash_matches: 0,
            hash_mismatches: 0,
            refused: 0,
            coarsened: 0,
            coarse: false,
            unsupported: None,
            survive: false,
            crashes: 0,
        }
    }

    /// How many threads decode. With more than one, several pictures are decoded
    /// at the same time, and the pictures then come out later: at most one picture fewer
    /// than there are threads. After `finish` everything comes out.
    pub fn set_threads(&mut self, threads: usize) {
        let threads = threads.clamp(1, 64);
        if threads != self.threads {
            while !self.running.is_empty() {
                self.collect(true);
            }
            self.pool = None;
            self.benches = None;
            self.threads = threads;
        }
    }

    /// From the next decoded picture on, the deblocking filter and SAO are skipped in
    /// pictures that no others build on. It is faster, and the error only shows in
    /// those pictures.
    pub fn set_coarse(&mut self, coarse: bool) {
        self.coarse = coarse;
    }

    /// The parser that the decoder feeds: it tells what has been skipped
    /// and lost, and there the patience is set.
    pub fn frontend(&mut self) -> &mut Frontend {
        &mut self.frontend
    }

    /// Continues where another one stopped, with its front end and what it
    /// did not get to.
    #[doc(hidden)]
    pub fn resume(&mut self, front: Frontend, events: VecDeque<Event>) {
        (self.frontend, self.pause, self.paused) = (front, false, false);
        self.early.extend(events);
    }

    /// Stops at the next picture that it is possible to start on.
    pub(in crate::video) fn pause(&mut self) {
        self.pause = true;
    }

    /// Hands over the stream, when the decoder has stopped and everything before has been
    /// fetched.
    pub(in crate::video) fn release(&mut self) -> Option<(Frontend, VecDeque<Event>)> {
        if !self.paused || !self.pending.is_empty() {
            return None;
        }
        (self.pause, self.paused) = (false, false);
        self.surfaces.clear();
        Some((std::mem::take(&mut self.frontend), std::mem::take(&mut self.early)))
    }

    /// The front end has received more.
    pub(in crate::video) fn advance(&mut self) {
        self.flushing = false;
    }

    /// A packet from a byte stream, for example from a transport stream.
    /// Fetch the pictures with `next_frame` after each packet: that is when
    /// the packet is decoded.
    pub fn push(&mut self, packet: &Packet) {
        self.flushing = false;
        self.frontend.push(packet);
    }

    /// The track's settings from Matroska or MP4 (hvcC).
    pub fn configure(&mut self, private: &[u8]) -> bool {
        self.frontend.configure(private)
    }

    /// A whole access unit where each NAL unit is preceded by its length.
    pub fn push_sample(&mut self, data: &[u8], pts: Option<u64>) {
        self.flushing = false;
        self.frontend.push_sample(data, pts);
    }

    /// A NAL unit without start code.
    pub fn push_nal(&mut self, nal: &[u8], pts: Option<u64>) {
        self.flushing = false;
        self.frontend.push_nal(nal, pts);
    }

    pub fn end_of_access_unit(&mut self) {
        self.frontend.end_of_access_unit();
    }

    /// Something is missing before the next input.
    pub fn discontinuity(&mut self) {
        self.frontend.discontinuity();
    }

    /// The stream is over: fetch the last of it with `next_frame`.
    pub fn finish(&mut self) {
        self.frontend.finish();
        self.flushing = true;
    }

    /// Called from another thread each time a picture is finished, so that
    /// whoever waits knows when it is worth asking `ready` again.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        *self.waker.lock().unwrap_or_else(|e| e.into_inner()) = Some(waker);
    }

    /// Is the next picture ready to be fetched with `next_frame`?
    pub fn ready(&self) -> bool {
        self.pending.front().is_some_and(|head| head.frame.finished())
    }

    /// The next picture in display order. `None` when there is no
    /// finished picture: feed in more, or call `finish`.
    pub fn next_frame(&mut self) -> Option<Frame> {
        self.next(false)
    }

    /// Like `next_frame`, but waits for pictures that are being decoded.
    pub fn wait_frame(&mut self) -> Option<Frame> {
        self.next(true)
    }

    fn next(&mut self, wait: bool) -> Option<Frame> {
        loop {
            self.collect(false);
            if self.pending.front().is_some_and(|head| head.frame.finished()) {
                let head = self.pending.pop_front()?;
                return Some(Frame::new(head.frame, head.info));
            }
            // Full: a picture must be done before the next is taken in. This also applies
            // when this many pictures are waiting for the one to be shown first.
            if self.running.len() >= self.threads || self.pending.len() >= self.threads {
                self.collect(true);
                continue;
            }
            let event = if self.paused { None } else { self.early.pop_front().or_else(|| self.frontend.next()) };
            match event {
                Some(Event::Decode(picture)) if self.pause && picture.irap => {
                    self.early.push_front(Event::Decode(picture));
                    self.paused = true;
                }
                Some(Event::Decode(picture)) => {
                    if let Some(picture) = self.decode(picture) {
                        // The pictures before it use the memory. They must go out first, and are finished.
                        self.early.push_front(Event::Decode(picture));
                    }
                }
                Some(Event::Show(shown)) => self.show(shown),
                Some(Event::Free(id)) => self.surfaces.retain(|(other, _)| *other != id),
                None if (self.flushing || wait) && !self.running.is_empty() => self.collect(true),
                None => return None,
            }
        }
    }

    /// Receives word of pictures that are done. With `wait` it waits for
    /// at least one.
    fn collect(&mut self, mut wait: bool) {
        loop {
            let Some(pool) = &self.pool else { return };
            let outcome = if wait { pool.outcomes.recv().ok() } else { pool.outcomes.try_recv().ok() };
            let Some(outcome) = outcome else {
                if wait {
                    // The threads are gone: nothing more will be done.
                    self.running.clear();
                }
                return;
            };
            wait = false;
            self.record(outcome);
        }
    }

    fn record(&mut self, outcome: Outcome) {
        self.running.retain(|&number| number != outcome.number);
        if let Some(panic) = outcome.panic {
            if !self.survive {
                resume_unwind(panic);
            }
            self.crashes += 1;
        }
        match outcome.hash {
            Some(true) => self.hash_matches += 1,
            Some(false) => self.hash_mismatches += 1,
            None => {}
        }
    }

    fn surface(&self, id: u32) -> Option<&Arc<FrameBuf>> {
        self.surfaces.iter().find(|(other, _)| *other == id).map(|(_, frame)| frame)
    }

    /// Is there memory for one more picture, and for a gray one in place of those that are missing?
    fn make_room(&mut self, format: Format) -> bool {
        if self.benches.as_ref().is_none_or(|(other, _)| *other != format) {
            self.benches = Some((format, self.budget.lent.charge(self.threads * Info::memory(&format))));
        }
        let budget = self.budget.clone();
        let recycler = self.recycler.clone();
        let fewer = |least: usize| {
            let more = self.running.len() > least;
            if more {
                self.collect(true);
            }
            more
        };
        budget.make_room(2 * format.memory(), fewer, |most| recycler.shrink(most)).is_ok()
    }

    /// Returns the picture when it fits only after those waiting have been fetched.
    #[must_use]
    fn decode(&mut self, picture: Box<Picture>) -> Option<Box<Picture>> {
        let sps = &picture.sps;
        let refusal = sps.unsupported().or(sps.range.cabac_bypass_alignment_enabled.then_some("cabac_bypass_alignment"));
        if let Some(what) = refusal {
            self.refused += 1;
            self.unsupported = Some(what);
            return None;
        }
        let format = format(sps);
        if !self.make_room(format) {
            if self.pending.front().is_some_and(|head| head.frame.finished()) {
                return Some(picture);
            }
            self.refused += 1;
            self.budget.refused += 1;
            self.unsupported = Some(TOO_MUCH);
            return None;
        }
        let frame = Arc::new(self.recycler.frame(format, &self.budget.lent));
        // Pictures that are missing or have a different shape are replaced with a gray one.
        let mut refs = Vec::with_capacity(picture.refs.len());
        for reference in &picture.refs {
            let found = reference.id.and_then(|id| self.surface(id));
            match found.filter(|found| found.format == format) {
                Some(found) => refs.push(found.clone()),
                None => {
                    let grey = self.grey.take().filter(|grey| grey.format == format);
                    let grey = grey.unwrap_or_else(|| Arc::new(FrameBuf::grey(format, &self.budget.lent)));
                    refs.push(grey.clone());
                    self.grey = Some(grey);
                }
            }
        }
        self.jobs += 1;
        let id = picture.id;
        self.surfaces.retain(|(other, _)| *other != id);
        self.surfaces.push((id, frame.clone()));
        let coarse = self.coarse && picture.is_alone();
        self.coarsened += u64::from(coarse);
        // The checksum applies to the filtered picture.
        let job = Job { number: self.jobs, picture, frame, refs, verify: self.verify_hash && !coarse, coarse };
        if self.threads == 1 {
            let outcome = guarded(&job, &mut self.bench);
            self.record(outcome);
            return None;
        }
        let pool = self.pool.get_or_insert_with(|| Pool::new(self.threads, &self.waker));
        self.running.push(job.number);
        if let Some(jobs) = &pool.jobs
            && let Err(refused) = jobs.send(job)
        {
            // No thread accepts it: do it here instead.
            let outcome = guarded(&refused.0, &mut self.bench);
            self.record(outcome);
        }
        None
    }

    fn show(&mut self, shown: Shown) {
        let Some(frame) = self.surface(shown.id).cloned() else { return };
        let info = FrameInfo::new(&shown);
        self.pending.push_back(Pending { frame, info });
    }
}
