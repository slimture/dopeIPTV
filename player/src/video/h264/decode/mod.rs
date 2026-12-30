//! Decoding of H.264 in software (ITU-T H.264, chapters 7 to 9): from
//! what `Frontend` hands out to finished pictures in display order.
//!
//! Every picture is decoded by a thread of its own, and a picture that fetches from
//! another one waits for the rows it needs. Several pictures can then run at the same time
//! also when every picture is a single slice.
mod bits;
pub(super) mod cabac;
mod cavlc;
mod conceal;
pub(super) mod deblock;
mod filter;
pub(super) mod inter;
pub(super) mod intra;
mod job;
mod mb;
mod motion;
#[cfg(target_arch = "aarch64")]
pub(super) mod neon;
mod picture;
pub(super) mod pixel;
mod recon;
mod scribe;
#[cfg(target_arch = "x86_64")]
pub(super) mod sse2;
mod surface;
mod syntax;
pub(super) mod tables;
pub(super) mod transform;

use std::collections::{HashMap, VecDeque};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;

use self::job::{Rewrite, Share};
use self::picture::Frame;
use self::pixel::Pixel;
use self::surface::{Pool, Progress, Surface, Writer};
use super::{Event, Frontend, Picture, Shown, Structure, Trust};
use crate::demux::{ColourInfo, Packet};
use crate::video as shared;
use crate::video::effort;
use crate::video::lanes::Path;
use crate::video::budget::{Budget, Ledger, TOO_MUCH};

pub use self::mb::Coverage;
pub(in crate::video) use self::tables::{SCAN_4X4, SCAN_8X8};
pub use self::mb::seen::NAMES as COVERAGE_NAMES;

/// For the tests: with `on` everything is computed one sample at a time, also where there
/// is a faster path with SIMD. Applies to all decoders in the process.
#[doc(hidden)]
pub fn plain(on: bool) {
    let best = Path::all().pop().unwrap_or(Path::PLAIN);
    if on { Path::PLAIN } else { best }.choose();
}

type Task = Box<dyn FnOnce() + Send>;
type Waker = Arc<dyn Fn() + Send + Sync>;

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

struct Queue {
    tasks: VecDeque<Task>,
    /// Pictures waiting or being decoded.
    busy: usize,
    quit: bool,
}

/// What the threads share.
struct Crew {
    queue: Mutex<Queue>,
    more: Condvar,
    less: Condvar,
    waker: Mutex<Option<Waker>>,
    panics: AtomicU64,
}

impl Crew {
    fn run(&self, task: Task) {
        // A picture that could not be decoded must not take the rest with it:
        // its surface is marked as damaged when the writer disappears.
        if catch_unwind(AssertUnwindSafe(task)).is_err() {
            self.panics.fetch_add(1, Ordering::Relaxed);
        }
    }

    fn done(&self) {
        lock(&self.queue).busy -= 1;
        self.less.notify_all();
        let waker = lock(&self.waker).clone();
        if let Some(waker) = waker {
            waker();
        }
    }
}

/// The threads that decode. Without threads the picture is decoded where it is submitted.
struct Threads {
    crew: Arc<Crew>,
    handles: Vec<JoinHandle<()>>,
}

impl Threads {
    fn new(count: usize) -> Self {
        let crew = Arc::new(Crew {
            queue: Mutex::new(Queue { tasks: VecDeque::new(), busy: 0, quit: false }),
            more: Condvar::new(),
            less: Condvar::new(),
            waker: Mutex::new(None),
            panics: AtomicU64::new(0),
        });
        let handles = (0..if count > 1 { count } else { 0 })
            .map(|_| {
                let (crew, effort) = (crew.clone(), effort::here());
                std::thread::spawn(move || {
                    effort::join(effort);
                    loop {
                        let task = {
                            let mut queue = lock(&crew.queue);
                            loop {
                                if queue.quit {
                                    return;
                                }
                                if let Some(task) = queue.tasks.pop_front() {
                                    break task;
                                }
                                queue = crew.more.wait(queue).unwrap_or_else(|e| e.into_inner());
                            }
                        };
                        crew.run(task);
                        effort::tick();
                        crew.done();
                    }
                })
            })
            .collect();
        Self { crew, handles }
    }

    fn submit(&self, task: Task) {
        if self.handles.is_empty() {
            self.crew.run(task);
            return;
        }
        let mut queue = lock(&self.crew.queue);
        queue.tasks.push_back(task);
        queue.busy += 1;
        drop(queue);
        self.crew.more.notify_one();
    }

    fn busy(&self) -> usize {
        lock(&self.crew.queue).busy
    }

    /// Waits until fewer than `limit` pictures are in progress.
    fn wait_below(&self, limit: usize) {
        let mut queue = lock(&self.crew.queue);
        while queue.busy >= limit {
            queue = self.crew.less.wait(queue).unwrap_or_else(|e| e.into_inner());
        }
    }
}

impl Drop for Threads {
    fn drop(&mut self) {
        let tasks = {
            let mut queue = lock(&self.crew.queue);
            queue.quit = true;
            std::mem::take(&mut queue.tasks)
        };
        // What never started releases its surfaces, so that nobody is left
        // standing and waiting for them.
        drop(tasks);
        self.crew.more.notify_all();
        for handle in self.handles.drain(..) {
            let _ = handle.join();
        }
    }
}

/// What has happened so far.
#[derive(Debug, Clone, Default)]
pub struct Stats {
    /// What the streams have contained.
    pub coverage: Coverage,
    /// Decoded pictures: frames and fields.
    pub decoded: u64,
    /// Pictures where something was missing or could not be decoded.
    pub damaged: u64,
    /// Pictures that were not decoded at all.
    pub skipped: u64,
    /// Something in the stream that we do not support, if anything.
    pub unsupported: Option<&'static str>,
    /// The first error that marked a picture as damaged: the number of the picture in
    /// decoding order, the address of the macroblock and what was wrong.
    pub first_fault: Option<(u64, usize, &'static str)>,
}

/// What a picture needs to know about its place in the stream.
struct Ticket {
    /// The number of the picture in decoding order.
    counter: u64,
    /// Damage older than this is healed when the picture is shown.
    heal_before: u64,
    stats: Arc<Mutex<Stats>>,
    rewrite: Option<Arc<Rewrite>>,
}

/// The first field hands over the surface to the second.
enum Handoff<P: Pixel> {
    /// The first field is being decoded, and nothing is known about the second.
    Running,
    /// The first field is done and waiting. It was the bottom one if true.
    Waiting(Writer<P>, bool),
    /// The second field has come and is waiting for the first.
    Next(Box<(Frame<P>, Ticket)>),
    /// The second field never comes.
    Closed,
}

/// Decodes a picture and finishes the surface, or passes it on.
fn run<P: Pixel>(frame: Frame<P>, mut writer: Writer<P>, share: Share, ticket: Ticket, handoff: Option<Arc<Mutex<Handoff<P>>>>) {
    let outcome = job::decode(&frame, &mut writer, share, ticket.rewrite.as_deref().map(|rewrite| (rewrite, ticket.counter)));
    let own = outcome.damaged.then_some(ticket.counter);
    let inherited = outcome.inherited.filter(|&origin| origin >= ticket.heal_before);
    writer.taint(outcome.damaged, own.max(inherited));
    match frame.field {
        Some(bottom) => writer.set_field(bottom),
        None => {
            writer.set_field(false);
            writer.set_field(true);
        }
    }
    {
        let mut stats = lock(&ticket.stats);
        stats.coverage.add(&outcome.seen);
        stats.decoded += 1;
        stats.damaged += u64::from(outcome.damaged);
        if outcome.note.is_some() {
            stats.unsupported = outcome.note;
        }
        if let Some((addr, what)) = outcome.fault
            && stats.first_fault.is_none_or(|(counter, _, _)| counter > ticket.counter)
        {
            stats.first_fault = Some((ticket.counter, addr, what));
        }
    }
    let bottom = frame.field == Some(true);
    drop(frame);
    let Some(handoff) = handoff.filter(|_| share == Share::First) else {
        writer.finish();
        return;
    };
    let mut state = lock(&handoff);
    match std::mem::replace(&mut *state, Handoff::Running) {
        Handoff::Next(next) => {
            drop(state);
            let (frame, ticket) = *next;
            run(frame, writer, Share::Second, ticket, None);
        }
        Handoff::Closed => {
            drop(state);
            job::fill_missing_field(&mut writer, bottom);
            writer.finish();
        }
        _ => *state = Handoff::Waiting(writer, bottom),
    }
}

/// A finished surface with eight or more bits per sample.
#[derive(Clone)]
enum Done {
    Eight(Arc<Surface<u8>>),
    Deep(Arc<Surface<u16>>),
}

impl Done {
    fn progress(&self) -> Progress {
        match self {
            Done::Eight(surface) => surface.progress(),
            Done::Deep(surface) => surface.progress(),
        }
    }

    fn wait(&self) -> Progress {
        match self {
            Done::Eight(surface) => surface.wait_done(),
            Done::Deep(surface) => surface.wait_done(),
        }
    }
}

/// The surfaces for one kind of sample: eight bits, or more.
struct Core<P: Pixel> {
    pool: Arc<Pool<P>>,
    surfaces: HashMap<u32, Arc<Surface<P>>>,
    /// A first field waiting for its pair.
    open: Option<(u32, Arc<Mutex<Handoff<P>>>)>,
    /// The latest picture, to fall back on when there is nothing else.
    previous: Option<Arc<Surface<P>>>,
    /// The picture before that: a second field must not take its own surface.
    older: Option<Arc<Surface<P>>>,
}

impl<P: Pixel> Core<P> {
    fn new(lent: &Ledger) -> Self {
        Self { pool: Pool::new(lent.clone()), surfaces: HashMap::new(), open: None, previous: None, older: None }
    }

    /// Is the picture the second field in a surface that already exists?
    fn completes(&self, picture: &Picture) -> bool {
        picture.second_field && self.open.as_ref().is_some_and(|(open, _)| *open == picture.id)
    }

    /// The open field gets no pair: it fills the picture alone.
    fn close(&mut self) {
        let Some((_, handoff)) = self.open.take() else { return };
        let mut state = lock(&handoff);
        if let Handoff::Waiting(mut writer, bottom) = std::mem::replace(&mut *state, Handoff::Closed) {
            drop(state);
            job::fill_missing_field(&mut writer, bottom);
            writer.finish();
        }
    }

    fn decode(&mut self, picture: Box<Picture>, coarse: bool, ticket: Ticket, threads: &Threads) {
        let id = picture.id;
        let second = self.completes(&picture);
        if !second {
            self.close();
            if self.surfaces.contains_key(&id) {
                // The surface is already closed: the field came too late.
                lock(&ticket.stats).skipped += 1;
                return;
            }
        }
        let surfaces = picture.refs.iter().map(|r| self.surfaces.get(&r.id).cloned()).collect();
        let first = picture.structure != Structure::Frame && !second;
        let mut frame = Frame::new(picture, surfaces, if second { self.older.clone() } else { self.previous.clone() });
        frame.coarse = coarse;
        if second {
            let Some((_, handoff)) = self.open.take() else { return };
            let mut state = lock(&handoff);
            match std::mem::replace(&mut *state, Handoff::Running) {
                Handoff::Waiting(writer, _) => {
                    drop(state);
                    threads.submit(Box::new(move || run(frame, writer, Share::Second, ticket, None)));
                }
                Handoff::Running => *state = Handoff::Next(Box::new((frame, ticket))),
                other => *state = other,
            }
            return;
        }
        let writer = Surface::new(frame.geometry, &self.pool);
        self.surfaces.insert(id, writer.surface().clone());
        // Only a second field asks for it.
        self.older = self.previous.replace(writer.surface().clone()).filter(|_| first);
        if first {
            let handoff = Arc::new(Mutex::new(Handoff::Running));
            self.open = Some((id, handoff.clone()));
            threads.submit(Box::new(move || run(frame, writer, Share::First, ticket, Some(handoff))));
        } else {
            threads.submit(Box::new(move || run(frame, writer, Share::Whole, ticket, None)));
        }
    }
}

/// The samples in a decoded picture as they are, only the visible part.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Planes {
    pub width: usize,
    pub height: usize,
    /// chroma_format_idc: 0 without color, 1 for 4:2:0, 2 for 4:2:2 and 3 for 4:4:4.
    pub chroma: u8,
    pub depth: u8,
    /// Luma, Cb and Cr, row by row without gaps.
    pub data: [Vec<u16>; 3],
}

/// A picture to show.
pub struct Output {
    pub shown: Shown,
    /// How far the picture can be trusted, according to what the decoding
    /// itself has seen: a picture where something was missing, or that builds on
    /// such a picture, is `Broken`.
    pub trust: Trust,
    /// Something was missing or could not be decoded, here or in a picture
    /// that this one builds on.
    pub damaged: bool,
    /// The error is the picture's own, and not just inherited.
    pub torn: bool,
    done: Done,
}

fn crop<P: Pixel>(surface: &Surface<P>, plane: usize, (x, y, w, h): (usize, usize, usize, usize), mut put: impl FnMut(&[P])) {
    let stride = surface.geometry.stride(plane);
    let data = surface.plane(plane);
    for row in y..y + h {
        if let Some(line) = data.get(row * stride + x..row * stride + x + w) {
            put(line);
        }
    }
}

impl Output {
    /// The samples as they were decoded, without conversion.
    pub fn planes(&self) -> Planes {
        let sps = &self.shown.sps;
        let (_, _, width, height) = self.shown.window(0);
        let data = [0, 1, 2].map(|plane| {
            let window = self.shown.window(plane);
            let mut out = Vec::with_capacity(window.2 * window.3);
            match &self.done {
                Done::Eight(surface) => crop(surface, plane, window, |line| out.extend(line.iter().map(|&v| u16::from(v)))),
                Done::Deep(surface) => crop(surface, plane, window, |line| out.extend_from_slice(line)),
            }
            out
        });
        Planes { width, height, chroma: sps.chroma_array_type(), depth: sps.bit_depth_luma, data }
    }

    /// What the stream says about the colors.
    pub fn colour_info(&self) -> ColourInfo {
        self.shown.colour_info()
    }

    /// The picture the way the player uses it: only the visible part, in the same
    /// memory.
    pub fn picture(&self) -> shared::Picture {
        self.described(None)
    }

    /// The same, with what the file says about the colors when the stream says nothing.
    pub fn described(&self, file: Option<ColourInfo>) -> shared::Picture {
        let owner: Arc<dyn shared::Memory> = match &self.done {
            Done::Eight(surface) => surface.clone(),
            Done::Deep(surface) => surface.clone(),
        };
        self.shown.picture(|at| shared::Pixels::Memory { owner, at }, self.damaged, file)
    }
}

impl Shown {
    /// The visible part in a plane: x, y, width and height.
    pub(in crate::video) fn window(&self, plane: usize) -> (usize, usize, usize, usize) {
        let sps = &self.sps;
        let (x, y, w, h) = sps.visible();
        let (cw, ch) = sps.coded_size();
        let (x, y) = (x.min(cw) as usize, y.min(ch) as usize);
        let (w, h) = (w.min(cw - x as u32) as usize, h.min(ch - y as u32) as usize);
        match (plane, sps.chroma_array_type()) {
            (0, _) | (_, 3) => (x, y, w, h),
            (_, 1) => (x / 2, y / 2, w.div_ceil(2), h.div_ceil(2)),
            (_, 2) => (x / 2, y, w.div_ceil(2), h),
            _ => (0, 0, 0, 0),
        }
    }

    /// What the stream says about the colors.
    pub fn colour_info(&self) -> ColourInfo {
        self.sps.vui.as_ref().map_or(ColourInfo::default(), |v| ColourInfo {
            primaries: v.colour_primaries,
            transfer: v.transfer_characteristics,
            matrix: v.matrix_coefficients,
            full_range: v.video_signal_type_present.then_some(v.full_range),
            ..ColourInfo::default()
        })
    }

    /// The picture the way the player uses it. `pixels` is told where in the coded
    /// picture the visible part starts.
    pub(in crate::video) fn picture(&self, pixels: impl FnOnce((usize, usize)) -> shared::Pixels, damaged: bool, file: Option<ColourInfo>) -> shared::Picture {
        let sps = &self.sps;
        let (x, y, width, height) = self.window(0);
        let frame = !self.field_coded && matches!(self.pic_struct, None | Some(0 | 7 | 8)) && sps.frame_mbs_only;
        let vui = sps.vui.as_ref();
        let aspect = vui.filter(|v| v.sar.0 > 0 && v.sar.1 > 0).map_or((0, 0), |v| {
            let (a, b) = (width as u64 * u64::from(v.sar.0), height as u64 * u64::from(v.sar.1));
            let common = gcd(a, b).max(1);
            ((a / common) as u32, (b / common) as u32)
        });
        let format = shared::VideoFormat {
            width,
            height,
            aspect,
            rate: sps.frame_rate().unwrap_or((25, 1)),
            progressive: sps.frame_mbs_only,
            sampling: match sps.chroma_array_type() {
                0 => shared::Sampling::Mono,
                1 => shared::Sampling::C420,
                2 => shared::Sampling::C422,
                _ => shared::Sampling::C444,
            },
            depth: (sps.bit_depth_luma, sps.bit_depth_luma),
            colour: shared::Colour::new(self.colour_info().or(file), vui.and_then(|v| v.chroma_loc).map_or(0, |loc| loc.0)),
        };
        shared::Picture {
            format,
            kind: match self.kind {
                super::Kind::I => shared::Kind::I,
                super::Kind::P => shared::Kind::P,
                super::Kind::B => shared::Kind::B,
            },
            pixels: pixels((x, y)),
            pts: self.pts,
            progressive: frame,
            top_first: !self.bottom_field_first(),
            repeat_first: matches!(self.pic_struct, Some(5 | 6)),
            damaged,
            dolby: None,
        }
    }
}

fn gcd(a: u64, b: u64) -> u64 {
    if b == 0 { a } else { gcd(b, a % b) }
}

/// How many finished pictures may wait to be fetched with `poll` or
/// `next` before the decoder leaves the rest of the input alone.
const WAITING: usize = 32;

/// Decoder for H.264: packets in, pictures out in display order. Fetch
/// the pictures after every input: the decoder does not go on when too
/// many are waiting.
pub struct Decoder {
    front: Frontend,
    /// Events to take before those in the front end, see `resume`.
    early: VecDeque<Event>,
    /// Stop at the next starting point, and whether that has happened.
    pause: bool,
    paused: bool,
    eight: Core<u8>,
    deep: Core<u16>,
    outputs: VecDeque<(Shown, Done)>,
    stats: Arc<Mutex<Stats>>,
    counter: u64,
    /// Damage older than this is healed for all pictures to come.
    healed: u64,
    /// A recovery that is reached: pictures from this picture order
    /// onward carry no damage older than the limit.
    heal: Option<(i32, u64)>,
    /// A promised recovery: the picture with this frame_num reaches it,
    /// and the limit is the picture where the promise was.
    promised: Option<(u32, u64)>,
    /// How many pictures may be in progress at the same time: one per thread. One more in the queue
    /// only took memory.
    limit: usize,
    pub(in crate::video) budget: Budget,
    /// The next picture fits only when the waiting ones have been fetched.
    cramped: bool,
    /// The stream has ended, and the last open field is to be closed when
    /// all input is parsed.
    finishing: bool,
    coarse: bool,
    /// Pictures and fields that were not filtered, see `set_coarse`.
    pub coarsened: u64,
    /// For the tests: the macroblocks are made up.
    rewrite: Option<Arc<Rewrite>>,
    // Last, so that the threads stop only when nothing more is submitted.
    threads: Threads,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    /// With as many threads as the computer has cores, but at most 16.
    pub fn new() -> Self {
        Self::with_threads(std::thread::available_parallelism().map_or(1, |n| n.get()).min(16))
    }

    /// So that about `threads` threads are working. With one or none every picture
    /// is completely decoded where it is submitted. Otherwise one or two more are started:
    /// on average a couple stand waiting for rows from another picture.
    pub fn with_threads(threads: usize) -> Self {
        let threads = if threads > 1 { threads + (threads / 4).clamp(1, 2) } else { threads };
        let budget = Budget::default();
        Self {
            front: Frontend::new(),
            early: VecDeque::new(),
            pause: false,
            paused: false,
            eight: Core::new(&budget.lent),
            deep: Core::new(&budget.lent),
            budget,
            cramped: false,
            outputs: VecDeque::new(),
            stats: Arc::new(Mutex::new(Stats::default())),
            counter: 0,
            healed: 0,
            heal: None,
            promised: None,
            limit: threads.max(1),
            finishing: false,
            coarse: false,
            coarsened: 0,
            rewrite: None,
            threads: Threads::new(threads),
        }
    }

    /// For the tests: a decoder that itself makes up what is in the
    /// slices, instead of reading it. The headers must be real;
    /// the rest of each slice can be anything.
    /// The pictures that come out are those that the rewritten stream gives.
    /// With `wary` nothing is written that FFmpeg decodes in another way
    /// than the standard, so that FFmpeg can be the reference.
    #[doc(hidden)]
    pub fn rewriting(seed: u64, wary: bool) -> Self {
        Self { rewrite: Some(Arc::new(Rewrite { seed, wary, written: Mutex::new(Vec::new()) })), ..Self::with_threads(0) }
    }

    /// The slices that have been rewritten since the last call, in decoding order:
    /// the NAL unit that came and the one to put in its place.
    #[doc(hidden)]
    pub fn rewritten(&mut self) -> Vec<(Vec<u8>, Vec<u8>)> {
        self.rewrite.as_ref().map_or(Vec::new(), |rewrite| std::mem::take(&mut *lock(&rewrite.written)))
    }

    /// Called from another thread every time a picture is finished, so that
    /// the one waiting for `poll` knows when it is worth asking again.
    pub fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
        *lock(&self.threads.crew.waker) = Some(waker);
    }

    /// A packet from a byte stream, for example from a transport stream.
    pub fn push(&mut self, packet: &Packet) {
        self.front.push(packet);
        self.drain();
    }

    /// A NAL unit without start code.
    pub fn push_nal(&mut self, nal: &[u8], pts: Option<u64>) {
        self.front.push_nal(nal, pts);
        self.drain();
    }

    /// The access unit has ended: the picture does not need to wait for the next one.
    pub fn end_of_access_unit(&mut self) {
        self.front.end_of_access_unit();
        self.drain();
    }

    /// Something is missing before the next packet.
    pub fn discontinuity(&mut self) {
        self.front.discontinuity();
        self.drain();
    }

    /// The stream has ended: everything waiting is to come out.
    pub fn finish(&mut self) {
        self.front.finish();
        self.finishing = true;
        self.drain();
    }

    /// Continues where somebody else stopped, with their front end and what they
    /// did not get to.
    #[doc(hidden)]
    pub fn resume(&mut self, front: Frontend, events: VecDeque<Event>) {
        (self.front, self.pause, self.paused) = (front, false, false);
        self.early.extend(events);
        self.drain();
    }

    /// Stops at the next picture that it is possible to start at.
    pub(in crate::video) fn pause(&mut self) {
        self.pause = true;
    }

    /// Hands over the stream, when the decoder has stopped and everything before is
    /// fetched.
    pub(in crate::video) fn release(&mut self) -> Option<(Frontend, VecDeque<Event>)> {
        if !self.paused || !self.outputs.is_empty() {
            return None;
        }
        (self.pause, self.paused) = (false, false);
        self.eight.surfaces.clear();
        self.deep.surfaces.clear();
        Some((std::mem::take(&mut self.front), std::mem::take(&mut self.early)))
    }

    /// Takes care of what the front end has been given.
    pub(in crate::video) fn advance(&mut self) {
        self.drain();
    }

    /// From the next decoded picture on, the deblocking filter is skipped in pictures that
    /// no others build on. It is faster, and the error only shows in those pictures.
    pub fn set_coarse(&mut self, coarse: bool) {
        self.coarse = coarse;
    }

    /// The stream parsing, for those that want to see its counters.
    pub fn frontend(&self) -> &Frontend {
        &self.front
    }

    pub fn frontend_mut(&mut self) -> &mut Frontend {
        &mut self.front
    }

    pub fn stats(&self) -> Stats {
        lock(&self.stats).clone()
    }

    /// Pictures whose decoding was interrupted by an error in the decoder itself.
    pub fn panics(&self) -> u64 {
        self.threads.crew.panics.load(Ordering::Relaxed)
    }

    /// Pictures waiting to be fetched, finished or not.
    pub fn pending(&self) -> usize {
        self.outputs.len()
    }

    /// Is the next picture ready to be fetched with `poll`?
    pub fn ready(&self) -> bool {
        self.outputs.front().is_some_and(|(_, done)| done.progress().done)
    }

    /// The next picture in display order if it is finished.
    pub fn poll(&mut self) -> Option<Output> {
        if self.outputs.is_empty() {
            self.drain();
        }
        let (_, done) = self.outputs.front()?;
        let progress = done.progress();
        if !progress.done {
            return None;
        }
        let (shown, done) = self.outputs.pop_front()?;
        let damaged = progress.taint.is_some();
        let trust = if damaged { Trust::Broken } else { shown.trust };
        // Now there is room for more of the input, unless it is the memory that has run out.
        if !self.cramped {
            self.drain();
        }
        Some(Output { shown, trust, damaged, torn: progress.damaged, done })
    }

    /// The next picture in display order. Waits until it is finished; `None`
    /// when no picture is on its way.
    pub fn next(&mut self) -> Option<Output> {
        if self.outputs.is_empty() {
            self.drain();
        }
        self.outputs.front()?.1.wait();
        self.poll()
    }

    /// Takes care of the input as far as there is room. A caller that feeds
    /// without fetching must not fill the memory with pictures: a stream can have
    /// thousands of small pictures in a single packet.
    fn drain(&mut self) {
        self.cramped = false;
        while self.outputs.len() < WAITING && !self.paused {
            let Some(event) = self.early.pop_front().or_else(|| self.front.next()) else {
                if std::mem::take(&mut self.finishing) {
                    self.eight.close();
                    self.deep.close();
                }
                break;
            };
            match event {
                Event::Decode(picture) if self.pause && picture.is_start() => {
                    self.early.push_front(Event::Decode(picture));
                    self.eight.close();
                    self.deep.close();
                    self.paused = true;
                }
                Event::Decode(picture) => {
                    if let Some(picture) = self.decode(picture) {
                        self.early.push_front(Event::Decode(picture));
                        self.cramped = true;
                        break;
                    }
                }
                Event::Show(shown) => {
                    // The picture is as complete as it gets.
                    if self.eight.open.as_ref().is_some_and(|(id, _)| *id == shown.id) {
                        self.eight.close();
                    }
                    if self.deep.open.as_ref().is_some_and(|(id, _)| *id == shown.id) {
                        self.deep.close();
                    }
                    let eight = self.eight.surfaces.get(&shown.id).map(|s| Done::Eight(s.clone()));
                    let done = eight.or_else(|| self.deep.surfaces.get(&shown.id).map(|s| Done::Deep(s.clone())));
                    // Without a surface the picture was skipped, and is already counted.
                    if let Some(done) = done {
                        self.outputs.push_back((shown, done));
                    }
                }
                Event::Free(id) => {
                    for open in [self.eight.open.as_ref().map(|o| o.0), self.deep.open.as_ref().map(|o| o.0)] {
                        if open == Some(id) {
                            self.eight.close();
                            self.deep.close();
                        }
                    }
                    self.eight.surfaces.remove(&id);
                    self.deep.surfaces.remove(&id);
                }
            }
        }
    }

    /// Is there memory for the picture?
    fn make_room(&mut self, picture: &Picture) -> bool {
        let deep = picture.sps.bit_depth_luma > 8;
        if self.eight.completes(picture) || self.deep.completes(picture) {
            return true;
        }
        let geometry = picture::geometry(picture);
        let need = if deep { geometry.memory::<u16>() } else { geometry.memory::<u8>() };
        let (threads, eight, deep) = (&self.threads, &self.eight.pool, &self.deep.pool);
        let fewer = |least: usize| {
            let busy = threads.busy();
            busy > least && {
                threads.wait_below(busy);
                true
            }
        };
        self.budget.make_room(need, fewer, |most| _ = deep.shrink(most - eight.shrink(most))).is_ok()
    }

    /// Gives the picture back when it fits only after the waiting ones have been fetched.
    #[must_use]
    fn decode(&mut self, picture: Box<Picture>) -> Option<Box<Picture>> {
        let mut reason = picture::unsupported(&picture);
        if reason.is_none() && !self.make_room(&picture) {
            if !self.outputs.is_empty() {
                return Some(picture);
            }
            self.budget.refused += 1;
            reason = Some(TOO_MUCH);
        }
        if let Some(reason) = reason {
            let mut stats = lock(&self.stats);
            stats.unsupported = Some(reason);
            stats.skipped += 1;
            drop(stats);
            self.eight.close();
            self.deep.close();
            return None;
        }
        self.counter += 1;
        let poc = match picture.structure {
            Structure::Frame => picture.poc[0].min(picture.poc[1]),
            Structure::Top => picture.poc[0],
            Structure::Bottom => picture.poc[1],
        };
        if picture.idr {
            // Nothing older can be reached from here.
            (self.healed, self.heal, self.promised) = (self.counter, None, None);
        }
        if let Some(point) = &picture.recovery_point {
            let target = (picture.frame_num + point.recovery_frame_cnt) % picture.sps.max_frame_num().max(1);
            self.promised = Some((target, self.counter));
        }
        if let Some((target, bound)) = self.promised
            && target == picture.frame_num
        {
            // From here onward in display order the pictures are intact
            // (D.2.8), whatever happened before the promise.
            if let Some((_, old)) = self.heal.replace((poc, bound)) {
                self.healed = self.healed.max(old);
            }
            self.promised = None;
        }
        let heal_before = match self.heal {
            Some((from, bound)) if poc >= from => self.healed.max(bound),
            _ => self.healed,
        };
        let coarse = self.coarse && picture.is_alone();
        self.coarsened += u64::from(coarse);
        let ticket = Ticket { counter: self.counter, heal_before, stats: self.stats.clone(), rewrite: self.rewrite.clone() };
        self.threads.wait_below(self.limit);
        if picture.sps.bit_depth_luma > 8 {
            self.eight.close();
            self.deep.decode(picture, coarse, ticket, &self.threads);
        } else {
            self.deep.close();
            self.eight.decode(picture, coarse, ticket, &self.threads);
        }
        None
    }
}
