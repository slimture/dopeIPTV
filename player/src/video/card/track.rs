//! A stream on the GPU: from what the front end says to pictures in display order.
use std::collections::{HashMap, VecDeque};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, OnceLock};
use std::time::Duration;

use super::backlog::{Backlog, Mark};
use super::streams::{Step, Stream};
use super::{Engine, Fault, SILENT};
use crate::video::Pixels;

pub type Waker = Arc<dyn Fn() + Send + Sync>;

/// How it went for a picture. Without `pixels` the GPU never got it.
struct Answer {
    pixels: Option<Pixels>,
    /// It, or something it builds on, is not intact.
    broken: bool,
    /// The error is the picture's own.
    torn: bool,
}

type State = Arc<OnceLock<Answer>>;

/// What the replies share with the one waiting for them.
#[derive(Default)]
struct Hub {
    fault: Mutex<Option<Fault>>,
    changed: Condvar,
    /// Pictures that the GPU has been given and not replied to.
    busy: AtomicUsize,
    waker: Mutex<Option<Waker>>,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

impl Hub {
    fn fail(&self, fault: Fault) {
        lock(&self.fault).get_or_insert(fault);
    }

    /// Waits until `ready` holds. False when the GPU is finished.
    fn wait(&self, ready: impl Fn() -> bool) -> bool {
        let mut fault = lock(&self.fault);
        while fault.is_none() && !ready() {
            let (next, time) = self.changed.wait_timeout(fault, PATIENCE).unwrap_or_else(|e| e.into_inner());
            fault = next;
            if time.timed_out() && !ready() {
                fault.get_or_insert(Fault::Gone(SILENT.into()));
            }
        }
        fault.is_none()
    }
}

/// How long we wait for a picture.
const PATIENCE: Duration = Duration::from_secs(2);
/// How many pictures the GPU may have in progress.
pub(super) const BUSY: usize = 8;

/// The reply for a picture. If it is dropped without a reply the GPU counts as lost.
pub struct Reply {
    hub: Arc<Hub>,
    state: State,
    refs: Vec<State>,
    answered: bool,
}

impl Reply {
    /// The picture is decoded. `pixels` is the whole coded picture, from (0, 0), and
    /// `sound` is false when the GPU says that something in it was wrong.
    pub fn done(mut self, pixels: Pixels, sound: bool) {
        let inherited = self.refs.iter().any(|state| state.get().is_none_or(|answer| answer.broken));
        let _ = self.state.set(Answer { pixels: Some(pixels), broken: !sound || inherited, torn: !sound });
        self.answered = true;
    }

    pub fn fail(mut self, fault: Fault) {
        self.hub.fail(fault);
        self.answered = true;
    }
}

impl Drop for Reply {
    fn drop(&mut self) {
        if !self.answered {
            self.hub.fail(Fault::Gone("the GPU dropped a picture".into()));
        }
        self.hub.busy.fetch_sub(1, Ordering::Relaxed);
        // With the lock, so that the one just about to wait does not miss it.
        drop(lock(&self.hub.fault));
        self.hub.changed.notify_all();
        let waker = lock(&self.hub.waker).clone();
        if let Some(waker) = waker {
            waker();
        }
    }
}

pub struct Track<C: Stream> {
    pub front: C::Front,
    // Before `hub`, so that the GPU stops replying first.
    engine: Box<dyn Engine>,
    hub: Arc<Hub>,
    /// The pictures that the front end can still show or build on.
    states: HashMap<u32, State>,
    /// A first field waiting for its pair, and what it builds on. That may
    /// have been released when the second field comes.
    half: Option<(C::Picture, Option<Vec<State>>)>,
    outputs: VecDeque<(C::Shown, State)>,
    backlog: Backlog<C::Event>,
    /// The front end gets nothing more right now, and whether the GPU knows it.
    pub ended: bool,
    closed: bool,
    /// How the pictures reach the screen: what is to be said, and what has been said.
    pub paths: VecDeque<String>,
    said: Vec<String>,
}

impl<C: Stream> Track<C> {
    pub fn new(front: C::Front, events: VecDeque<C::Event>, engine: Box<dyn Engine>, waker: Option<Waker>) -> Self {
        let hub = Arc::new(Hub { waker: Mutex::new(waker), ..Hub::default() });
        let mut track = Self { front, engine, hub, states: HashMap::new(), half: None, outputs: VecDeque::new(), backlog: Backlog::default(), ended: false, closed: false, paths: VecDeque::new(), said: Vec::new() };
        for event in events {
            track.take(event);
        }
        track
    }

    pub fn set_waker(&mut self, waker: Waker) {
        *lock(&self.hub.waker) = Some(waker);
    }

    pub fn fault(&self) -> Option<Fault> {
        lock(&self.hub.fault).clone()
    }

    pub fn ready(&self) -> bool {
        // An error is also something to take care of.
        self.outputs.front().is_some_and(|(_, state)| state.get().is_some()) || self.fault().is_some()
    }

    /// The next picture in display order: what the front end says about it, the pixels, and
    /// whether it is broken, and by itself. `None` also when the GPU is finished, see `fault`.
    pub fn next(&mut self, wait: bool) -> Option<(C::Shown, Option<Pixels>, bool, bool)> {
        self.advance();
        // In the middle of the stream the chip may need more before it hands over the picture.
        let wait = wait && (!self.engine.streams() || self.ended || self.outputs.len() >= self.engine.waiting());
        let (_, state) = self.outputs.front()?;
        self.engine.hurry(state.get().is_none());
        if wait && !self.hub.wait(|| state.get().is_some()) || self.fault().is_some() {
            return None;
        }
        let answer = state.get()?;
        let (pixels, broken, torn) = (answer.pixels.clone(), answer.broken, answer.torn);
        self.engine.hurry(false);
        let (shown, _) = self.outputs.pop_front()?;
        self.backlog.delivered(C::id(&shown));
        self.advance();
        // The GPU may have been given all pictures long before the first one is drawn.
        if self.engine.streams() {
            self.note();
        }
        Some((shown, pixels, broken, torn))
    }

    pub fn advance(&mut self) {
        while self.outputs.len() < self.engine.waiting() && self.fault().is_none() {
            let Some(event) = C::next(&mut self.front) else {
                if self.ended && !std::mem::replace(&mut self.closed, true) {
                    self.engine.finish();
                }
                break;
            };
            self.closed = false;
            self.take(event);
        }
    }

    fn take(&mut self, event: C::Event) {
        let mark = match C::step(&event) {
            Step::Decode(picture) => {
                self.decode(picture);
                Mark::Decode(C::number(picture), C::size(picture), C::start(picture))
            }
            Step::Show(shown) => {
                let id = C::id(shown);
                if let Some(state) = self.states.get(&id) {
                    // A field that has not got its pair does not get it now.
                    if self.half.as_ref().is_some_and(|(half, _)| C::number(half) == id) {
                        self.half = None;
                        hole(state);
                    }
                    let state = match C::again(shown).filter(|_| self.engine.streams()) {
                        Some(data) => self.again(state.clone(), data),
                        None => state.clone(),
                    };
                    self.outputs.push_back((shown.clone(), state));
                }
                Mark::Show(id)
            }
            Step::Free(id) => {
                self.states.remove(&id);
                Mark::Free
            }
            Step::Nothing => Mark::Free,
        };
        self.backlog.push(event, mark);
    }

    /// What the picture builds on, except itself. `None` when some of it is not
    /// on the GPU: then it cannot be decoded there.
    fn refs(&self, picture: &C::Picture) -> Option<Vec<State>> {
        let others = C::refs(picture)?.into_iter().filter(|&other| other != C::number(picture));
        others.map(|other| self.states.get(&other).filter(|state| state.get().is_none_or(|answer| answer.pixels.is_some())).cloned()).collect()
    }

    fn decode(&mut self, picture: &C::Picture) {
        let id = C::number(picture);
        let refs = self.refs(picture);
        let half = self.half.take().filter(|(half, _)| {
            let pair = C::number(half) == id && C::second(picture);
            if !pair && let Some(state) = self.states.get(&C::number(half)) {
                hole(state);
            }
            pair
        });
        let state = self.states.entry(id).or_default().clone();
        if half.is_none() && C::first(picture) {
            self.half = Some((picture.clone(), refs));
            return;
        }
        // A lone second field cannot be decoded on the GPU.
        let refs = match &half {
            Some((_, first)) => first.clone().zip(refs).map(|(mut all, more)| {
                all.extend(more);
                all
            }),
            None => refs.filter(|_| !C::second(picture)),
        };
        let Some(refs) = refs else {
            hole(&state);
            return;
        };
        let fields: Vec<&C::Picture> = half.iter().map(|(first, _)| first).chain([picture]).collect();
        let damaged = fields.iter().any(|field| C::damaged(field));
        self.submit(state, refs, damaged, |engine, reply| C::submit(engine, &fields, reply));
    }

    /// A copy of a picture that the chip already has, which it hands over once more.
    fn again(&mut self, old: State, data: &[u8]) -> State {
        if old.get().is_some_and(|answer| answer.pixels.is_none()) {
            return old;
        }
        let state = State::default();
        self.submit(state.clone(), vec![old], false, |engine, reply| engine.again(data, reply));
        state
    }

    fn submit(&mut self, state: State, refs: Vec<State>, damaged: bool, f: impl FnOnce(&mut dyn Engine, Reply) -> Result<(), Fault>) {
        let (busy, most) = (&self.hub.busy, self.engine.busy());
        if !self.hub.wait(|| busy.load(Ordering::Relaxed) < most) {
            return;
        }
        busy.fetch_add(1, Ordering::Relaxed);
        let reply = Reply { hub: self.hub.clone(), state, refs, answered: false };
        let engine = &mut self.engine;
        let result = catch_unwind(AssertUnwindSafe(|| f(&mut **engine, reply)));
        if let Err(fault) = result.unwrap_or_else(|_| Err(Fault::Gone("an error in our code for the GPU".into()))) {
            // What the GPU says about a damaged picture does not apply to the intact ones.
            let fault = match fault {
                Fault::Never(why) if damaged => Fault::Gone(why),
                fault => fault,
            };
            // The error from the engine says more than the dropped reply.
            *lock(&self.hub.fault) = Some(fault);
        } else {
            self.note();
        }
    }

    /// Says how the pictures reach the screen, when that is new.
    fn note(&mut self) {
        if let Some(path) = self.engine.path().filter(|path| !self.said.contains(path)) {
            self.said.push(path.clone());
            self.paths.push_back(path);
        }
    }

    /// The front end, and what software has to decode again.
    pub fn end(mut self) -> (C::Front, VecDeque<C::Event>) {
        let events = self.backlog.take();
        (self.front, events)
    }
}

/// The GPU never gets the picture.
fn hole(state: &State) {
    let _ = state.set(Answer { pixels: None, broken: true, torn: false });
}
