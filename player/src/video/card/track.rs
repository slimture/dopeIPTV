//! En ström på kortet: från det förledet säger till bilder i visningsordning.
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

/// Hur det gick för en bild. Utan `pixels` fick kortet den aldrig.
struct Answer {
    pixels: Option<Pixels>,
    /// Den, eller något den bygger på, är inte hel.
    broken: bool,
    /// Felet är bildens eget.
    torn: bool,
}

type State = Arc<OnceLock<Answer>>;

/// Det svaren delar med den som väntar på dem.
#[derive(Default)]
struct Hub {
    fault: Mutex<Option<Fault>>,
    changed: Condvar,
    /// Bilder som kortet har fått och inte svarat på.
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

    /// Väntar tills `ready` gäller. Falskt när kortet är slut.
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

/// Så länge väntar vi på en bild.
const PATIENCE: Duration = Duration::from_secs(2);
/// Så många bilder får kortet ha på gång.
pub(super) const BUSY: usize = 8;

/// Svaret på en bild. Släpps det utan svar räknas kortet som förlorat.
pub struct Reply {
    hub: Arc<Hub>,
    state: State,
    refs: Vec<State>,
    answered: bool,
}

impl Reply {
    /// Bilden är avkodad. `pixels` är hela den kodade bilden, från (0, 0), och
    /// `sound` är falskt när kortet säger att något i den var fel.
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
            self.hub.fail(Fault::Gone("kortet släppte en bild".into()));
        }
        self.hub.busy.fetch_sub(1, Ordering::Relaxed);
        // Med låset, så att den som just ska vänta inte missar det.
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
    // Före `hub`, så att kortet slutar svara först.
    engine: Box<dyn Engine>,
    hub: Arc<Hub>,
    /// Bilderna som förledet ännu kan visa eller bygga på.
    states: HashMap<u32, State>,
    /// Ett första fält som väntar på sitt par, och det som det bygger på. Det
    /// kan vara släppt när det andra fältet kommer.
    half: Option<(C::Picture, Option<Vec<State>>)>,
    outputs: VecDeque<(C::Shown, State)>,
    backlog: Backlog<C::Event>,
    /// Förledet får inget mer just nu, och om kortet vet det.
    pub ended: bool,
    closed: bool,
    /// Hur bilderna når skärmen: det som ska sägas, och det som är sagt.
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
        // Ett fel är också något att ta hand om.
        self.outputs.front().is_some_and(|(_, state)| state.get().is_some()) || self.fault().is_some()
    }

    /// Nästa bild i visningsordning: vad förledet säger om den, punkterna, och
    /// om den är trasig, och i sig själv. `None` också när kortet är slut, se `fault`.
    pub fn next(&mut self, wait: bool) -> Option<(C::Shown, Option<Pixels>, bool, bool)> {
        self.advance();
        // Mitt i strömmen kan kretsen behöva mer innan den lämnar bilden.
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
        // Kortet kan ha fått alla bilder långt innan den första ritas.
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
                    // Ett fält som inte har fått sitt par får det inte nu.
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

    /// Det som bilden bygger på, utom den själv. `None` när något av det inte
    /// finns på kortet: då går den inte att avkoda där.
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
        // Ett ensamt andra fält går inte att avkoda på kortet.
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

    /// En kopia av en bild som kretsen redan har, som den lämnar en gång till.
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
        if let Err(fault) = result.unwrap_or_else(|_| Err(Fault::Gone("fel i vår kod för kortet".into()))) {
            // Vad kortet säger om en skadad bild gäller inte de hela.
            let fault = match fault {
                Fault::Never(why) if damaged => Fault::Gone(why),
                fault => fault,
            };
            // Felet från motorn säger mer än det tappade svaret.
            *lock(&self.hub.fault) = Some(fault);
        } else {
            self.note();
        }
    }

    /// Säger hur bilderna når skärmen, när det är nytt.
    fn note(&mut self) {
        if let Some(path) = self.engine.path().filter(|path| !self.said.contains(path)) {
            self.said.push(path.clone());
            self.paths.push_back(path);
        }
    }

    /// Förledet, och det som programvaran får avkoda igen.
    pub fn end(mut self) -> (C::Front, VecDeque<C::Event>) {
        let events = self.backlog.take();
        (self.front, events)
    }
}

/// Kortet får aldrig bilden.
fn hole(state: &State) {
    let _ = state.set(Answer { pixels: None, broken: true, torn: false });
}
