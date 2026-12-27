//! Hjälpare som avkodar bildens rader tillsammans med tråden som matar in.
//! Den väntar tills alla är klara, så bilden blir varken senare eller
//! annorlunda, och en hjälpare som vaknar för sent gör ingenting.
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;

use crate::video::effort;

/// Det som ska göras, av alla på en gång. Pekaren gäller så länge `run` väntar.
#[derive(Clone, Copy)]
struct Job(*const (dyn Fn() + Sync));

// SAFETY: det som pekas ut är `Sync`, och `run` väntar tills ingen använder det.
unsafe impl Send for Job {}

#[derive(Default)]
struct State {
    job: Option<Job>,
    /// Så många hjälpare till får ta jobbet.
    wanted: usize,
    /// Så många håller på.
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
            // SAFETY: `run` lämnar inte ifrån sig jobbet så länge `running` räknar oss.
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

/// Hjälparna. De startas först när de behövs.
#[derive(Default)]
pub struct Crew {
    shared: Arc<Shared>,
    helpers: Vec<JoinHandle<()>>,
}

/// Väntar in hjälparna, också om det egna arbetet går sönder.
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
    /// Gör `job` här och hos högst `helpers` hjälpare samtidigt. `job` delar
    /// själv upp arbetet, och är klar när inget finns kvar.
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
        // SAFETY: bara livslängden ändras. `Finish` väntar tills ingen har
        // jobbet kvar innan `run` är slut.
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
        assert!(!self.shared.lock().panicked, "en hjälpare gick sönder");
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
