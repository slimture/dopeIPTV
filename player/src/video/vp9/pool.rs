//! Hands out the work in the pictures to threads. Used by both VP9 and VP8.
use std::collections::VecDeque;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;

use super::frame::{Format, Frame, Recycler};
use crate::video::budget::Budget;
use crate::video::effort;

pub type Waker = Arc<dyn Fn() + Send + Sync>;

/// A picture to decode. First `prepare`, then all columns in any
/// order, while the rows follow from the top down.
pub trait Work: Send + Sync + 'static {
    /// Working memory for a thread.
    type Bench: Default + Send;
    /// Memory that all share.
    type Spare: Default + Send + Sync + 'static;

    /// Has the previous picture handed over what the parsing needs?
    fn may_start(&self) -> bool;
    fn columns(&self) -> usize;
    fn rows(&self) -> usize;
    /// Is the row parsed in all columns?
    fn row_ready(&self, row: usize) -> bool;
    fn prepare(&self);
    /// `row_done` is called when a row may be ready.
    fn parse(&self, column: usize, spare: &Self::Spare, row_done: &dyn Fn());
    /// Tells whether the picture was finished.
    fn row(&self, row: usize, bench: &mut Self::Bench, spare: &Self::Spare) -> bool;
}

/// A picture in progress, and how much of the work has been handed out.
struct Entry<W> {
    picture: Arc<W>,
    prepare: Stage,
    column: usize,
    row: usize,
}

#[derive(PartialEq, Eq)]
enum Stage {
    Waiting,
    Running,
    Done,
}

struct Queue<W> {
    entries: VecDeque<Entry<W>>,
    /// Pictures that are not finished yet.
    running: usize,
    /// Threads that are working. They hold pictures, also for a moment after those are finished.
    working: usize,
    closing: bool,
    waker: Option<Waker>,
}

enum Job<W> {
    Prepare(Arc<W>),
    Parse(Arc<W>, usize),
    Row(Arc<W>, usize),
}

impl<W: Work> Queue<W> {
    fn pick(&mut self) -> Option<Job<W>> {
        // The parsing first, because it keeps the others in work.
        for entry in &mut self.entries {
            match entry.prepare {
                Stage::Waiting if entry.picture.may_start() => {
                    entry.prepare = Stage::Running;
                    return Some(Job::Prepare(entry.picture.clone()));
                }
                Stage::Done if entry.column < entry.picture.columns() => {
                    entry.column += 1;
                    return Some(Job::Parse(entry.picture.clone(), entry.column - 1));
                }
                _ => {}
            }
        }
        let first = self.entries.front_mut()?;
        if !first.picture.row_ready(first.row) {
            return None;
        }
        let job = Job::Row(first.picture.clone(), first.row);
        first.row += 1;
        if first.row == first.picture.rows() {
            self.entries.pop_front();
        }
        Some(job)
    }
}

struct Shared<W: Work> {
    queue: Mutex<Queue<W>>,
    work: Condvar,
    /// A picture is finished.
    done: Condvar,
    spare: W::Spare,
}

impl<W: Work> Shared<W> {
    fn lock(&self) -> MutexGuard<'_, Queue<W>> {
        self.queue.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn run(&self, job: Job<W>, bench: &mut W::Bench) {
        // The lock is taken so that no one misses it between looking and waiting.
        let wake = || {
            drop(self.lock());
            self.work.notify_all();
        };
        match job {
            Job::Prepare(picture) => {
                picture.prepare();
                let mut queue = self.lock();
                if let Some(entry) = queue.entries.iter_mut().find(|entry| Arc::ptr_eq(&entry.picture, &picture)) {
                    entry.prepare = Stage::Done;
                }
                drop(queue);
                self.work.notify_all();
            }
            Job::Parse(picture, column) => picture.parse(column, &self.spare, &wake),
            Job::Row(picture, row) => {
                if picture.row(row, bench, &self.spare) {
                    let mut queue = self.lock();
                    queue.running -= 1;
                    let waker = queue.waker.clone();
                    drop(queue);
                    self.done.notify_all();
                    if let Some(waker) = waker {
                        waker();
                    }
                }
            }
        }
    }

    fn worker(&self) {
        let mut worked = false;
        let mut bench = W::Bench::default();
        loop {
            let mut queue = self.lock();
            if std::mem::take(&mut worked) {
                queue.working -= 1;
                if queue.working == 0 {
                    self.done.notify_all();
                }
            }
            let job = loop {
                if queue.closing {
                    return;
                }
                match queue.pick() {
                    Some(job) => break job,
                    None => queue = self.work.wait(queue).unwrap_or_else(|e| e.into_inner()),
                }
            };
            queue.working += 1;
            drop(queue);
            self.run(job, &mut bench);
            effort::tick();
            worked = true;
        }
    }
}

pub struct Pool<W: Work> {
    shared: Arc<Shared<W>>,
    bench: W::Bench,
    workers: Vec<JoinHandle<()>>,
    threads: usize,
    /// Pictures to show, in order. The last ones may be in progress.
    pub output: VecDeque<Frame>,
}

impl<W: Work> Default for Pool<W> {
    fn default() -> Self {
        let queue = Queue { entries: VecDeque::new(), running: 0, working: 0, closing: false, waker: None };
        let shared = Shared { queue: Mutex::new(queue), work: Condvar::new(), done: Condvar::new(), spare: Default::default() };
        Self { shared: Arc::new(shared), bench: Default::default(), workers: Vec::new(), threads: 1, output: VecDeque::new() }
    }
}

impl<W: Work> Pool<W> {
    pub fn set_threads(&mut self, threads: usize) {
        let threads = threads.clamp(1, 64);
        if threads == self.threads {
            return;
        }
        self.finish();
        self.stop();
        self.threads = threads;
        if threads > 1 {
            self.shared.lock().closing = false;
            for _ in 0..threads {
                let (shared, effort) = (self.shared.clone(), effort::here());
                self.workers.push(std::thread::spawn(move || {
                    effort::join(effort);
                    shared.worker()
                }));
            }
        }
    }

    pub fn set_waker(&mut self, waker: Waker) {
        self.shared.lock().waker = Some(waker);
    }

    /// Gives memory to a picture and to what is parsed from `parsed` bytes, or why it cannot be done.
    pub fn make_room(&mut self, budget: &mut Budget, recycler: &Recycler, format: Format, parsed: usize) -> Result<(), &'static str> {
        let fewer = |least: usize| {
            let running = self.shared.lock().running;
            if running > least {
                self.wait_until(running - 1);
            }
            if running <= 1 && least == 0 {
                let mut queue = self.shared.lock();
                while queue.working > 0 {
                    queue = self.shared.done.wait(queue).unwrap_or_else(|e| e.into_inner());
                }
            }
            running > least
        };
        let need = format.memory() + parsed;
        let done = budget.make_room(need, fewer, |most| recycler.shrink(most));
        budget.refused += u64::from(done.is_err());
        done
    }

    /// Accepts a picture. With one thread it is finished when this returns,
    /// and with several this waits until there is room.
    pub fn push(&mut self, picture: W) {
        self.wait_until(self.threads.div_ceil(2));
        let mut queue = self.shared.lock();
        queue.entries.push_back(Entry { picture: Arc::new(picture), prepare: Stage::Waiting, column: 0, row: 0 });
        queue.running += 1;
        drop(queue);
        self.shared.work.notify_all();
        if self.workers.is_empty() {
            self.finish();
        }
    }

    pub fn finish(&mut self) {
        self.wait_until(0);
    }

    pub fn ready(&self) -> bool {
        self.output.front().is_some_and(|frame| frame.buf.finished())
    }

    /// The next picture. Waits if it is on its way.
    pub fn next(&mut self) -> Option<Frame> {
        let mut frame = self.output.pop_front()?;
        frame.buf.wait(usize::MAX);
        frame.damaged |= frame.buf.damaged();
        Some(frame)
    }

    /// Waits until at most `count` pictures are in progress.
    fn wait_until(&mut self, count: usize) {
        if self.workers.is_empty() {
            loop {
                let job = self.shared.lock().pick();
                let Some(job) = job else { return };
                self.shared.run(job, &mut self.bench);
            }
        }
        let mut queue = self.shared.lock();
        while queue.running > count {
            queue = self.shared.done.wait(queue).unwrap_or_else(|e| e.into_inner());
        }
    }

    fn stop(&mut self) {
        self.shared.lock().closing = true;
        self.shared.work.notify_all();
        for worker in self.workers.drain(..) {
            let _ = worker.join();
        }
    }
}

impl<W: Work> Drop for Pool<W> {
    fn drop(&mut self) {
        self.stop();
    }
}
