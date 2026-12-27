//! Trådarna. Arbetet är uppdelat i uppgifter (en bild, eller kornet till en
//! bild) och varje uppgift i korta steg. En tråd tar det äldsta steget som
//! går att köra just nu och släpper låset medan den kör det. Ingen tråd
//! väntar någonsin inne i ett steg, så trådarna kan inte låsa varandra.
//!
//! Med en enda tråd körs samma steg i samma ordning av den som matar in.
use std::collections::VecDeque;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::thread::JoinHandle;

use super::grain::GrainScratch;
use super::lr::LrScratch;
use super::recon::ReconScratch;
use crate::video::effort;

pub(super) type Waker = Arc<dyn Fn() + Send + Sync>;

/// Ett steg i en uppgift.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Step {
    /// Det som ska vara klart innan rutorna kan tolkas.
    Setup,
    /// Tolka en rad av superblock i en ruta.
    Parse { tile: usize, row: usize },
    /// Återskapa en rad av superblock i en ruta.
    Recon { tile: usize, row: usize },
    /// Filtren, så långt som återskapandet har hunnit.
    Filter { recon_sb: usize },
    /// Det som sparas till senare bilder när alla rutor är tolkade.
    Wrap,
    /// Filmkornet till en bild som ska visas.
    Grain,
}

/// Arbetsminne som följer tråden.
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
    /// Nästa steg som går att köra, om det finns något. Steget räknas som
    /// påbörjat. Anropas med motorns lås taget.
    fn pick(&self) -> Option<Step>;
    /// Som `pick`, men bara steg som andra uppgifter väntar på i en lång
    /// kedja. Med flera trådar tas de först, så att kedjan aldrig står still.
    fn pick_urgent(&self) -> Option<Step> {
        None
    }
    /// Kör steget. Utan lås, och flera steg i samma uppgift kan köras samtidigt.
    fn run(&self, step: Step, scratch: &mut Scratch);
    /// Steget är kört; `ok` är falskt om det slutade i panik. Ger sant när
    /// hela uppgiften är klar. Anropas med motorns lås taget.
    fn complete(&self, step: Step, ok: bool) -> bool;
    /// Inget i uppgiften körs och inget går att köra: gör den klar som den är.
    fn abandon(&self);
}

struct State {
    /// De äldsta först.
    tasks: VecDeque<Arc<dyn Task>>,
    /// Steg som körs just nu.
    running: usize,
    stop: bool,
}

struct Shared {
    state: Mutex<State>,
    /// Något nytt går kanske att köra.
    work: Condvar,
    /// En uppgift blev klar.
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

    /// Kör steg tills det inte finns något att göra. Med `wait` väntar den
    /// då på mer och slutar först när motorn stängs.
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
                    // Ingenting körs och ingenting går att köra: det ska inte
                    // kunna hända, men hellre en trasig bild än att stå still.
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
                // Arbetsminnet kan vara lämnat halvfärdigt.
                *scratch = Scratch::new();
            }
            state = self.lock();
            state.running -= 1;
            let finished = task.complete(step, ok);
            if finished {
                state.tasks.retain(|other| !Arc::ptr_eq(other, &task));
            }
            // Uppgiftens minne ska vara tillbaka när den som väntar vaknar:
            // den räknar det (se `Decoder::make_room`).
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

/// Trådarna och kön av uppgifter.
pub(super) struct Engine {
    shared: Arc<Shared>,
    workers: Vec<JoinHandle<()>>,
    /// Arbetsminnet när den som matar in gör arbetet själv.
    scratch: Option<Box<Scratch>>,
}

impl Engine {
    /// `threads` är antalet trådar som arbetar. Med en gör anroparen allt
    /// själv, i `drain`.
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

    /// Utan egna trådar: gör allt som är inmatat.
    pub fn drain(&mut self) {
        if let Some(scratch) = &mut self.scratch {
            self.shared.run(scratch, false);
        }
    }

    /// Så många uppgifter är på gång.
    pub fn tasks(&self) -> usize {
        self.shared.lock().tasks.len()
    }

    /// Väntar tills högst `limit` uppgifter är på gång.
    pub fn throttle(&mut self, limit: usize) {
        self.drain();
        let mut state = self.shared.lock();
        while state.tasks.len() > limit {
            state = self.shared.done.wait(state).unwrap_or_else(|e| e.into_inner());
        }
    }

    /// Väntar tills `ready` är sant eller inget arbete är kvar.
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

    /// En uppgift med ett antal steg efter varandra, som kan vänta på en annan.
    struct Chain {
        left: AtomicUsize,
        busy: AtomicBool,
        done: AtomicBool,
        after: Option<Arc<Chain>>,
        /// Steget med så här många kvar slutar i panik.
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
            // Väntar på något som aldrig matas in.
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
