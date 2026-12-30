//! Saves a stream to a file, without re-encoding it. It comes from a
//! connection of its own, or from the one already playing. A thread writes, so that a
//! slow disk does not disturb what is playing.
mod container;
mod disk;
mod fail;
mod frames;
mod media;
mod mkv;
mod mp4;
mod mux;
mod options;
mod order;
mod peek;
mod place;
mod recode;
mod remake;
mod sets;
mod shape;
pub(crate) mod source;
mod timeline;
mod ts;
mod vtt;
mod wav;

pub use container::Format;
pub use fail::Fail;
pub use options::{Goal, Options, Sound, Taker};
pub use remake::{Pictures, Way};
pub use source::{start, start_as};
pub(crate) use peek::Peek;
pub(crate) use source::{Listener, read, start_with};

use crate::demux::{Packet, Track};
use crate::net::{Cause, cancel::Cancel, http::Trouble};
pub(crate) use disk::explain;
use mux::Mux;
use place::Place;
use remake::Link;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// This much may wait for the disk: whoever does its own reading waits then.
const PATIENT: usize = 32 << 20;
/// What is playing must never wait. Then a piece is skipped in the file instead.
const HURRIED: usize = 128 << 20;
/// This many packets are taken at a time when the picture is transcoded.
const FEW: usize = 16;
/// This many events are kept.
const NOTES: usize = 100;

/// A picture, a sound or a text on its way to the file. The times are in 90 kHz.
#[derive(Debug, Clone, Default)]
struct Unit {
    pts: Option<i64>,
    /// When it is to be decoded, and its place among the others.
    order: i64,
    key: bool,
    data: Vec<u8>,
    /// Something is missing before it.
    fresh: bool,
    /// How long a text is shown, and where, when the stream states it.
    duration: Option<i64>,
    settings: Vec<u8>,
    /// For pictures to be transcoded and text to be burned in: the track, when it came,
    /// and whether something inside it is missing.
    track: Option<Arc<Track>>,
    arrived: Option<Instant>,
    torn: bool,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Phase {
    /// Connecting, or waiting for a key frame.
    #[default]
    Waiting,
    Recording,
    Done,
    /// Why is in `error`. What was written in time remains.
    Failed,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Status {
    pub phase: Phase,
    pub bytes: u64,
    /// The recording is this long.
    pub seconds: f64,
    /// Times the connection broke and a new one was opened.
    pub reconnects: u64,
    /// Times the time was joined, because something was missing or the times jumped.
    pub joined: u64,
    /// Pictures that are not included, because what they build on was missing.
    pub skipped: u64,
    /// Packets that are not included, because the disk could not keep up, and pictures that the computer
    /// did not have time to transcode.
    pub dropped: u64,
    /// Tracks that cannot be saved.
    pub omitted: Vec<String>,
    /// Tracks that someone asked for but that do not exist.
    pub lacks: Vec<String>,
    /// It started this many seconds into the source, when that can be known.
    pub started: Option<f64>,
    /// Segments in a playlist that did not exist on the server and were skipped.
    pub missing: u64,
    /// Why it ended, or why it stands still right now.
    pub error: Option<String>,
    /// The latest worth telling, with the same kind of number as in the log and
    /// the seconds since it started.
    pub notes: VecDeque<(u64, f64, String)>,
    /// The cause of `error`.
    pub cause: Option<Cause>,
}

impl Status {
    fn failed(&mut self, fail: Fail) {
        (self.error, self.cause) = (Some(fail.text), Some(fail.cause));
    }

    /// What is worth saying: the error, or what was left out although it worked.
    pub fn told(&self) -> Option<Fail> {
        if let Some(error) = &self.error {
            return Some(Fail::new(self.cause.unwrap_or(Cause::Other), error.clone()));
        }
        let missing = match self.missing {
            0 => None,
            1 => Some("one segment was missing on the server and is not included".into()),
            n => Some(format!("{n} segments were missing on the server and are not included")),
        };
        let cause = if self.omitted.is_empty() { Cause::Missing } else { Cause::Container };
        let all: Vec<String> = self.omitted.iter().chain(&self.lacks).cloned().chain(missing).collect();
        (!all.is_empty()).then(|| Fail::new(cause, all.join(", ")))
    }
}

#[derive(Debug)]
enum Item {
    Tracks(Vec<Track>),
    /// And when it came.
    Packet(Packet, Instant),
    /// The connection broke and is back.
    Lost,
    Hole,
    New,
    /// It becomes roughly this long, in seconds.
    Expect(f64),
    /// The time of the next packet is this one in the source, in 90 kHz, or the one stated in the packet.
    Landed(Option<i64>),
}

#[derive(Default)]
struct Queue {
    items: VecDeque<Item>,
    bytes: usize,
    /// Nothing more comes.
    closed: bool,
    /// Nobody writes any longer.
    dead: bool,
    /// Something did not fit. Said before the next comes.
    hole: bool,
    /// What is read comes at its own pace.
    live: bool,
    /// The one transcoding the picture has something finished.
    ready: bool,
    status: Status,
}

#[derive(Default)]
struct Shared {
    queue: Mutex<Queue>,
    changed: Condvar,
    /// Someone wants to stop now. Pictures to be transcoded then do not make it.
    stopped: Arc<AtomicBool>,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, Queue> {
        self.queue.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn close(&self) {
        self.lock().closed = true;
        self.changed.notify_all();
    }
}

/// What the reader feeds. The recording ends when it is dropped.
pub(crate) struct Tap {
    shared: Arc<Shared>,
    /// Wait when the queue is full, instead of skipping.
    patient: bool,
    /// It comes from the network.
    net: bool,
    format: Format,
    options: Options,
    /// Has any packet come?
    given: AtomicBool,
    lands: AtomicBool,
}

impl Item {
    fn size(&self) -> usize {
        if let Self::Packet(p, _) = self { p.data.len() + size_of::<Packet>() } else { 0 }
    }
}

impl Tap {
    /// False when the recording is over.
    fn push(&self, item: Item) -> bool {
        let size = item.size();
        let mut queue = self.shared.lock();
        while self.patient && queue.bytes > PATIENT && !queue.closed && !queue.dead {
            queue = self.shared.changed.wait(queue).unwrap_or_else(|e| e.into_inner());
        }
        if queue.closed || queue.dead {
            return false;
        }
        if size > 0 && queue.bytes > HURRIED {
            queue.hole = true;
            queue.status.dropped += 1;
            return true;
        }
        if std::mem::take(&mut queue.hole) {
            queue.items.push_back(Item::Hole);
        }
        queue.bytes += size;
        queue.items.push_back(item);
        drop(queue);
        self.shared.changed.notify_all();
        true
    }

    pub fn tracks(&self, tracks: &[Track]) -> bool {
        self.push(Item::Tracks(tracks.to_vec()))
    }

    pub fn packet(&self, packet: Packet) -> bool {
        self.given.store(true, Ordering::Relaxed);
        self.push(Item::Packet(packet, Instant::now()))
    }

    /// The connection broke and is back. Something may be missing, or come again.
    pub fn lost(&self) -> bool {
        self.shared.lock().status.reconnects += 1;
        self.push(Item::Lost)
    }

    pub fn hole(&self) -> bool {
        self.push(Item::Hole)
    }

    /// It becomes roughly this long. Said before the first packet.
    pub fn expect(&self, seconds: f64) -> bool {
        self.push(Item::Expect(seconds))
    }

    /// Is it a broadcast, without an end?
    pub fn endless(&self, endless: bool) {
        self.shared.lock().live = endless && self.net || !self.patient;
    }

    /// This many segments have not existed on the server.
    pub fn missing(&self, count: u64) {
        self.shared.lock().status.missing = count;
    }

    /// The time of the next packet in the source, in 90 kHz. Nothing: the one stated in the packet.
    pub fn landed(&self, time: Option<i64>) -> bool {
        self.lands.store(true, Ordering::Relaxed);
        self.push(Item::Landed(time))
    }

    /// Does the recording know where in the source it is?
    pub fn is_placed(&self) -> bool {
        self.lands.load(Ordering::Relaxed)
    }

    /// Something else starts.
    pub fn new_part(&self) -> bool {
        self.push(Item::New)
    }

    /// Is there anything here that can be saved?
    pub fn is_worth(&self, tracks: &[Track]) -> bool {
        mux::worth(tracks, self.format, &self.options)
    }

    pub fn has_any(&self) -> bool {
        self.given.load(Ordering::Relaxed)
    }

    pub fn is_over(&self) -> bool {
        let queue = self.shared.lock();
        queue.closed || queue.dead
    }

    /// There will be nothing more, and why. What has been read is written out.
    pub fn fail(&self, error: Fail) {
        let mut queue = self.shared.lock();
        if queue.status.error.is_none() {
            queue.status.failed(error);
        }
        queue.closed = true;
        drop(queue);
        self.shared.changed.notify_all();
    }
}

impl Drop for Tap {
    fn drop(&mut self) {
        self.shared.close();
    }
}

/// Is told how it went, right before `is_over` says that it is over.
pub(crate) type Done = Box<dyn FnOnce(&Status) + Send>;

/// A recording in progress, or one that is finished.
pub struct Recording {
    shared: Arc<Shared>,
    threads: Vec<JoinHandle<()>>,
    cancels: Vec<Cancel>,
    trouble: Option<Trouble>,
}

impl Recording {
    /// Opens the file and starts waiting for something to write.
    pub(crate) fn new(goal: Goal, options: Options, patient: bool, remember: bool, done: Option<Done>) -> Result<(Self, Tap), Fail> {
        let format = goal.format(&options);
        let mut mux = Mux::new(format, options.clone(), goal.name(), remember);
        let place = Place::new(goal, format)?;
        let shared = Arc::new(Shared::default());
        let s = shared.clone();
        s.lock().live = !patient;
        let waker = Arc::downgrade(&shared);
        mux.remake.link = Link {
            stopped: shared.stopped.clone(),
            wake: Arc::new(move || {
                if let Some(shared) = waker.upgrade() {
                    shared.lock().ready = true;
                    shared.changed.notify_all();
                }
            }),
        };
        let writer = std::thread::spawn(move || {
            let _dead = Dead(&s);
            let result = write(&s, place, mux);
            let mut status = s.lock().status.clone();
            result.err().into_iter().for_each(|e| status.failed(e));
            status.phase = if status.error.is_some() { Phase::Failed } else { Phase::Done };
            if let Some(done) = done {
                done(&status);
            }
            s.lock().status = status;
        });
        let tap = Tap { shared: shared.clone(), patient, net: remember, format, options, lands: AtomicBool::new(false), given: AtomicBool::new(false) };
        Ok((Self { shared, threads: vec![writer], cancels: Vec::new(), trouble: None }, tap))
    }

    pub fn status(&self) -> Status {
        let mut status = self.shared.lock().status.clone();
        if matches!(status.phase, Phase::Waiting | Phase::Recording) && let Some(trouble) = &self.trouble {
            let trouble = trouble.lock().unwrap_or_else(|e| e.into_inner());
            if let (None, Some(error)) = (&status.error, &*trouble) {
                status.failed(error.into());
            }
        }
        status
    }

    pub fn is_over(&self) -> bool {
        matches!(self.shared.lock().status.phase, Phase::Done | Phase::Failed)
    }

    /// Stops reading at once. What has been read is written out, and `is_over` says when.
    pub fn stop(&self) {
        self.shared.stopped.store(true, Ordering::Relaxed);
        self.shared.close();
        self.cancels.iter().for_each(Cancel::cancel);
    }

    /// Stops and waits until the file is finished and the connection is closed.
    pub fn finish(mut self) -> Status {
        self.join();
        self.status()
    }

    fn join(&mut self) {
        self.stop();
        for thread in self.threads.drain(..) {
            let _ = thread.join();
        }
    }
}

impl Drop for Recording {
    fn drop(&mut self) {
        self.join();
    }
}

/// Tells whoever is waiting that nobody writes any more, even if the thread broke.
struct Dead<'a>(&'a Shared);

impl Drop for Dead<'_> {
    fn drop(&mut self) {
        let mut queue = self.0.lock();
        queue.dead = true;
        (queue.items, queue.bytes) = (VecDeque::new(), 0);
        if !matches!(queue.status.phase, Phase::Done | Phase::Failed) {
            queue.status.phase = Phase::Failed;
            queue.status.failed("internal error".into());
        }
        drop(queue);
        self.0.changed.notify_all();
    }
}

fn write(shared: &Shared, mut place: Place, mut mux: Mux) -> Result<(), Fail> {
    const IDLE: Duration = Duration::from_millis(500);
    let (mut any, mut lost, begun) = (false, false, Instant::now());
    loop {
        let mut queue = shared.lock();
        if queue.items.is_empty() && !queue.closed && !queue.ready {
            queue = shared.changed.wait_timeout(queue, IDLE).unwrap_or_else(|e| e.into_inner()).0;
        }
        // Transcoding the picture takes time. With a little at a time, what is finished arrives in time.
        let slow = mux.remake.is_wanted() && !shared.stopped.load(Ordering::Relaxed);
        let count = if slow { queue.items.len().min(FEW) } else { queue.items.len() };
        let items: Vec<Item> = queue.items.drain(..count).collect();
        queue.bytes -= items.iter().map(Item::size).sum::<usize>();
        queue.ready = false;
        mux.remake.live = queue.live;
        let end = queue.closed && queue.items.is_empty();
        drop(queue);
        shared.changed.notify_all();
        let mut result = Ok(());
        for item in items {
            if mux.remake.is_on() && shared.stopped.load(Ordering::Relaxed) {
                break;
            }
            match item {
                Item::Tracks(tracks) => {
                    any |= mux.is_worth(&tracks);
                    result = mux.tracks(tracks);
                }
                Item::Packet(packet, arrived) => mux.packet(packet, arrived),
                Item::Lost => mux.lost(),
                Item::Hole => mux.hole(),
                Item::New => mux.new_part(),
                Item::Expect(seconds) => mux.expect(seconds),
                Item::Landed(time) => mux.landed(time),
            }
            mux.drain(false);
            result = result.and_then(|()| place.write(&mut mux.out, mux.file.leaves()));
            if result.is_err() {
                break;
            }
        }
        mux.drain(false);
        let result = result.and_then(|()| if mux.remake.failed() { Err("internal error when the picture was converted".into()) } else { Ok(()) });
        let last = if end && result.is_ok() { mux.finish() } else { Vec::new() };
        // The state is to be right also when something goes wrong.
        let result = result.and_then(|()| place.write(&mut mux.out, mux.file.leaves())).and_then(|()| if end { place.finish(last) } else { Ok(()) });
        let mut queue = shared.lock();
        let status = &mut queue.status;
        (status.bytes, status.seconds) = (place.written(), mux.seconds());
        (status.joined, status.skipped, status.started) = (mux.joined(), mux.skipped, mux.started());
        if status.omitted.len() != mux.omitted.len() {
            status.omitted = mux.omitted.clone();
        }
        if status.lacks.len() != mux.lacks.len() {
            status.lacks = mux.lacks.clone();
        }
        let (behind, mut notes) = mux.remake.news();
        notes.append(&mut mux.notes);
        if !lost && let Some(why) = mux.unread(end) {
            lost = true;
            notes.push(why.into());
        }
        status.dropped += behind;
        for note in notes {
            status.notes.push_back((crate::player::pulse::number(), begun.elapsed().as_secs_f64(), note));
            if status.notes.len() > NOTES {
                status.notes.pop_front();
            }
        }
        if mux.has_begun() {
            status.phase = Phase::Recording;
        }
        result?;
        if end {
            // Whoever stops before anything has come has done nothing wrong.
            let status = &mut queue.status;
            return match status.error.take() {
                Some(error) => Err(Fail::new(status.cause.take().unwrap_or(Cause::Other), error)),
                None if !any && mux.omitted.is_empty() && !mux.lacks.is_empty() => Err(Fail::new(Cause::Missing, mux.lacks.join(", "))),
                None if !any && !mux.omitted.is_empty() => Err(Fail::new(Cause::Container, mux.omitted.join(", "))),
                None => Ok(()),
            };
        }
    }
}
