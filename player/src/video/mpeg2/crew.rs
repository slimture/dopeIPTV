//! Helpers that decode the picture's rows together with the thread that feeds in. That thread
//! waits until all are done, so the picture is neither later nor different, and a helper that
//! wakes up too late does nothing.
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;

use crate::video::effort;

/// What is to be done, by all at once. The pointer is valid as long as `run` waits.
#[derive(Clone, Copy)]
struct Job(*const (dyn Fn() + Sync));

// SAFETY: what is pointed to is `Sync`, and `run` waits until nobody uses it.
unsafe impl Send for Job {}

#[derive(Default)]
struct State {
    job: Option<Job>,
    /// This many more helpers may take the job.
    wanted: usize,
    /// This many are working.
    running: usize,
    panicked: bool,
    closing: bool,
}

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    work: Condvar,
    done: Condvar,
}

impl Shared {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn help(&self) {
        let mut state = self.lock();
        while !state.closing {
            let Some(job) = state.job.filter(|_| state.wanted > 0) else {
                state = self.work.wait(state).unwrap_or_else(|e| e.into_inner());
                continue;
            };
            state.wanted -= 1;
            state.running += 1;
            drop(state);
            // SAFETY: `run` does not let go of the job as long as `running` counts us.
            let went = catch_unwind(AssertUnwindSafe(|| unsafe { (*job.0)() }));
            effort::tick();
            state = self.lock();
            state.running -= 1;
            state.panicked |= went.is_err();
            if state.running == 0 {
                self.done.notify_one();
            }
        }
    }
}

/// The helpers. They are not started until they are needed.
#[derive(Default)]
pub struct Crew {
    shared: Arc<Shared>,
    helpers: Vec<JoinHandle<()>>,
}

/// Waits for the helpers, even if our own work breaks.
struct Finish<'a>(&'a Shared);

impl Drop for Finish<'_> {
    fn drop(&mut self) {
        let mut state = self.0.lock();
        state.job = None;
        while state.running > 0 {
            state = self.0.done.wait(state).unwrap_or_else(|e| e.into_inner());
        }
    }
}

impl Crew {
    /// Does `job` here and in at most `helpers` helpers at the same time. `job` divides the work
    /// itself, and is done when nothing is left.
    pub fn run(&mut self, helpers: usize, job: &(dyn Fn() + Sync)) {
        while self.helpers.len() < helpers {
            let (shared, effort) = (self.shared.clone(), effort::here());
            let help = move || {
                effort::join(effort);
                shared.help()
            };
            match std::thread::Builder::new().name("mpeg2".into()).spawn(help) {
                Ok(helper) => self.helpers.push(helper),
                Err(_) => break,
            }
        }
        // SAFETY: only the lifetime changes. `Finish` waits until nobody still has the job before
        // `run` ends.
        let kept = unsafe { std::mem::transmute::<*const (dyn Fn() + Sync), *const (dyn Fn() + Sync + 'static)>(job) };
        let mut state = self.shared.lock();
        (state.job, state.wanted, state.panicked) = (Some(Job(kept)), helpers, false);
        drop(state);
        for _ in 0..helpers.min(self.helpers.len()) {
            self.shared.work.notify_one();
        }
        let finish = Finish(&self.shared);
        job();
        drop(finish);
        assert!(!self.shared.lock().panicked, "a helper broke");
    }
}

impl Drop for Crew {
    fn drop(&mut self) {
        self.shared.lock().closing = true;
        self.shared.work.notify_all();
        for helper in self.helpers.drain(..) {
            let _ = helper.join();
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn allt_blir_gjort_en_gang() {
        let mut crew = Crew::default();
        for round in 0..2000 {
            let (next, parts) = (AtomicUsize::new(0), 1 + round % 40);
            let done: Vec<AtomicUsize> = (0..parts).map(|_| AtomicUsize::new(0)).collect();
            crew.run(round % 5, &|| {
                while let Some(part) = done.get(next.fetch_add(1, Ordering::Relaxed)) {
                    part.fetch_add(1, Ordering::Relaxed);
                }
            });
            assert!(done.iter().all(|d| d.load(Ordering::Relaxed) == 1));
        }
    }

    #[test]
    fn ett_fel_hos_en_hjalpare_syns() {
        let mut crew = Crew::default();
        let here = std::thread::current().id();
        let went = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let helped = AtomicUsize::new(0);
            crew.run(1, &|| {
                if std::thread::current().id() == here {
                    while helped.load(Ordering::Relaxed) == 0 {
                        std::thread::yield_now();
                    }
                } else {
                    helped.store(1, Ordering::Relaxed);
                    panic!("med flit");
                }
            });
        }));
        assert!(went.is_err());
        crew.run(1, &|| {});
    }
}
