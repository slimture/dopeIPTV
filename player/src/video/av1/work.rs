//! The threads. The work is divided into tasks (a picture, or the grain for a
//! picture) and every task into short steps. A thread takes the oldest step that
//! can run right now and releases the lock while it runs it. No thread
//! ever waits inside a step, so the threads cannot deadlock each other.
//!
//! With a single thread the same steps are run in the same order by the one that feeds data in.
use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;

use super::grain::GrainScratch;
use super::lr::LrScratch;
use super::recon::ReconScratch;
use crate::video::effort;

pub(super) type Waker = Arc<dyn Fn() + Send + Sync>;

/// A step in a task.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Step {
    /// What must be done before the tiles can be parsed.
    Setup,
    /// Parse a row of superblocks in a tile.
    Parse { tile: usize, row: usize },
    /// Reconstruct a row of superblocks in a tile.
    Recon { tile: usize, row: usize },
    /// The filters, as far as the reconstruction has come.
    Filter { recon_sb: usize },
    /// What is saved for later pictures when all tiles are parsed.
    Wrap,
    /// The film grain for a picture that is to be shown.
    Grain,
}

/// Working memory that follows the thread.
pub(super) struct Scratch {
    pub recon: ReconScratch,
    pub lr: LrScratch,
    pub grain: GrainScratch,
}

impl Scratch {
    pub fn new() -> Self {
        Self { recon: ReconScratch::new(), lr: LrScratch::new(), grain: GrainScratch::new() }
    }
}

pub(super) trait Task: Send + Sync {
    /// The next step that can run, if there is one. The step counts as
    /// started. Called with the engine's lock held.
    fn pick(&self) -> Option<Step>;
    /// Like `pick`, but only steps that other tasks are waiting for in a long
    /// chain. With several threads they are taken first, so that the chain never stands still.
    fn pick_urgent(&self) -> Option<Step> {
        None
    }
    /// Runs the step. Without a lock, and several steps in the same task can run at the same time.
    fn run(&self, step: Step, scratch: &mut Scratch);
    /// The step has run; `ok` is false if it ended in a panic. Gives true when
    /// the whole task is done. Called with the engine's lock held.
    fn complete(&self, step: Step, ok: bool) -> bool;
    /// Nothing in the task is running and nothing can run: finish it as it is.
    fn abandon(&self);
}

struct State {
    /// The oldest first.
    tasks: VecDeque<Arc<dyn Task>>,
    /// Steps running right now.
    running: usize,
    stop: bool,
}

struct Shared {
    state: Mutex<State>,
    /// Something new may be able to run.
    work: Condvar,
    /// A task was finished.
    done: Condvar,
    waker: Mutex<Option<Waker>>,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn wake(&self) {
        let waker = self.waker.lock().unwrap_or_else(|e| e.into_inner()).clone();
        if let Some(waker) = waker {
            waker();
        }
    }

    /// Runs steps until there is nothing to do. With `wait` it then
    /// waits for more and ends only when the engine is closed.
    fn run(&self, scratch: &mut Scratch, wait: bool) {
        let mut state = self.lock();
        loop {
            if state.stop {
                return;
            }
            let urgent = if wait { state.tasks.iter().find_map(|task| task.pick_urgent().map(|step| (task.clone(), step))) } else { None };
            let found = urgent.or_else(|| state.tasks.iter().find_map(|task| task.pick().map(|step| (task.clone(), step))));
            let Some((task, step)) = found else {
                if state.running == 0 && !state.tasks.is_empty() {
                    // Nothing is running and nothing can run: that should not
                    // be possible, but better a broken picture than standing still.
                    if let Some(task) = state.tasks.pop_front() {
                        task.abandon();
                        drop(task);
                        self.work.notify_all();
                        self.done.notify_all();
                        drop(state);
                        self.wake();
                        state = self.lock();
                    }
                    continue;
                }
                if !wait {
                    return;
                }
                state = self.work.wait(state).unwrap_or_else(|e| e.into_inner());
                continue;
            };
            state.running += 1;
            drop(state);
            let ok = catch_unwind(AssertUnwindSafe(|| task.run(step, scratch))).is_ok();
            effort::tick();
            if !ok {
                // The working memory may have been left half-finished.
                *scratch = Scratch::new();
            }
            state = self.lock();
            state.running -= 1;
            let finished = task.complete(step, ok);
            if finished {
                state.tasks.retain(|other| !Arc::ptr_eq(other, &task));
            }
            // The memory of the task must be back when the one waiting wakes up:
            // it counts it (see `Decoder::make_room`).
            drop(task);
            self.work.notify_all();
            if finished {
                self.done.notify_all();
                drop(state);
                self.wake();
                state = self.lock();
            }
        }
    }
}

/// The threads and the queue of tasks.
pub(super) struct Engine {
    shared: Arc<Shared>,
    workers: Vec<JoinHandle<()>>,
    /// The working memory when the one that feeds data in does the work itself.
    scratch: Option<Box<Scratch>>,
}

impl Engine {
    /// `threads` is the number of threads that work. With one the caller does everything
    /// itself, in `drain`.
    pub fn new(threads: usize) -> Self {
        let shared = Arc::new(Shared {
            state: Mutex::new(State { tasks: VecDeque::new(), running: 0, stop: false }),
            work: Condvar::new(),
            done: Condvar::new(),
            waker: Mutex::new(None),
        });
        let mut workers = Vec::new();
        if threads > 1 {
            for index in 0..threads {
                let (shared, effort) = (shared.clone(), effort::here());
                let spawned = std::thread::Builder::new().name(format!("av1-{index}")).spawn(move || {
                    effort::join(effort);
                    let mut scratch = Scratch::new();
                    shared.run(&mut scratch, true);
                });
                if let Ok(handle) = spawned {
                    workers.push(handle);
                }
            }
        }
        let scratch = workers.is_empty().then(|| Box::new(Scratch::new()));
        Self { shared, workers, scratch }
    }

    pub fn threads(&self) -> usize {
        self.workers.len().max(1)
    }

    pub fn set_waker(&self, waker: Waker) {
        *self.shared.waker.lock().unwrap_or_else(|e| e.into_inner()) = Some(waker);
    }

    pub fn submit(&self, task: Arc<dyn Task>) {
        self.shared.lock().tasks.push_back(task);
        self.shared.work.notify_all();
    }

    /// Without threads of its own: do everything that has been fed in.
    pub fn drain(&mut self) {
        if let Some(scratch) = &mut self.scratch {
            self.shared.run(scratch, false);
        }
    }

    /// How many tasks are in progress.
    pub fn tasks(&self) -> usize {
        self.shared.lock().tasks.len()
    }

    /// Waits until at most `limit` tasks are in progress.
    pub fn throttle(&mut self, limit: usize) {
        self.drain();
        let mut state = self.shared.lock();
        while state.tasks.len() > limit {
            state = self.shared.done.wait(state).unwrap_or_else(|e| e.into_inner());
        }
    }

    /// Waits until `ready` is true or no work is left.
    pub fn wait(&mut self, mut ready: impl FnMut() -> bool) {
        self.drain();
        let mut state = self.shared.lock();
        while !ready() && !state.tasks.is_empty() {
            state = self.shared.done.wait(state).unwrap_or_else(|e| e.into_inner());
        }
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        self.shared.lock().stop = true;
        self.shared.work.notify_all();
        for worker in self.workers.drain(..) {
            let _ = worker.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};

    /// A task with a number of steps one after the other, which can wait for another task.
    struct Chain {
        left: AtomicUsize,
        busy: AtomicBool,
        done: AtomicBool,
        after: Option<Arc<Chain>>,
        /// The step with this many left ends in a panic.
        panic_at: usize,
        given_up: AtomicBool,
    }

    impl Chain {
        fn new(steps: usize, after: Option<Arc<Chain>>, panic_at: usize) -> Arc<Self> {
            Arc::new(Self {
                left: AtomicUsize::new(steps),
                busy: AtomicBool::new(false),
                done: AtomicBool::new(false),
                after,
                panic_at,
                given_up: AtomicBool::new(false),
            })
        }
    }

    impl Task for Chain {
        fn pick(&self) -> Option<Step> {
            if self.after.as_ref().is_some_and(|after| !after.done.load(Ordering::SeqCst)) {
                return None;
            }
            if self.done.load(Ordering::SeqCst) || self.busy.swap(true, Ordering::SeqCst) {
                return None;
            }
            Some(Step::Wrap)
        }

        fn run(&self, _step: Step, _scratch: &mut Scratch) {
            assert_ne!(self.left.load(Ordering::SeqCst), self.panic_at, "provets panik");
            std::thread::yield_now();
        }

        fn complete(&self, _step: Step, ok: bool) -> bool {
            self.busy.store(false, Ordering::SeqCst);
            if ok && self.left.fetch_sub(1, Ordering::SeqCst) > 1 {
                return false;
            }
            self.done.store(true, Ordering::SeqCst);
            true
        }

        fn abandon(&self) {
            self.given_up.store(true, Ordering::SeqCst);
            self.done.store(true, Ordering::SeqCst);
        }
    }

    #[test]
    fn stegen_körs_i_ordning_med_en_och_med_flera_trådar() {
        for threads in [1, 4] {
            let mut engine = Engine::new(threads);
            let mut chains: Vec<Arc<Chain>> = Vec::new();
            for index in 0..40 {
                let chain = Chain::new(1 + index % 5, chains.last().cloned(), usize::MAX);
                engine.submit(chain.clone());
                chains.push(chain);
            }
            let last = chains.last().unwrap().clone();
            engine.wait(|| last.done.load(Ordering::SeqCst));
            assert!(chains.iter().all(|chain| chain.left.load(Ordering::SeqCst) == 0 && !chain.given_up.load(Ordering::SeqCst)));
            engine.throttle(0);
        }
    }

    #[test]
    fn panik_och_det_som_aldrig_kan_köras_stoppar_inte_resten() {
        for threads in [1, 3] {
            let mut engine = Engine::new(threads);
            // Waits for something that is never fed in.
            let never = Chain::new(1, None, usize::MAX);
            let stuck = Chain::new(3, Some(never), usize::MAX);
            let broken = Chain::new(4, None, 2);
            let after = Chain::new(2, Some(broken.clone()), usize::MAX);
            engine.submit(broken.clone());
            engine.submit(stuck.clone());
            engine.submit(after.clone());
            engine.throttle(0);
            assert!(broken.done.load(Ordering::SeqCst) && broken.left.load(Ordering::SeqCst) == 2);
            assert!(after.done.load(Ordering::SeqCst) && after.left.load(Ordering::SeqCst) == 0);
            assert!(stuck.given_up.load(Ordering::SeqCst));
        }
    }
}
