//! Display on a Mac in a CAMetalLayer that the program has in its view. The picture is handed over a little
//! in advance with the time it is to be shown, and the system says when that happened.
//!
//! `nextDrawable` can wait a second when all surfaces are on their way to a display that does not take them,
//! as when the window is hidden. So a thread of its own asks, and the one that draws can be woken all the
//! time. That way the program does not have to wait for either of them.
use super::dress::{Dress, Step};
use super::flight::{Fetch, Flight, Got, Kind};
use super::{Mark, Painted, Screen, Shared, Showing};
use crate::block::Block;
use crate::apple::objc::{Own, Raw, send};
use crate::metal::{Renderer, brightest, timed};
use std::collections::BTreeMap;
use std::ffi::{CStr, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr::null;
use std::sync::atomic::{AtomicU32, Ordering::Relaxed};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// How many ms after its own time each picture is requested, so that it is always ready in the same
/// refresh. With 0 and 10 the GPU's pace decided, and pictures ended up in the wrong refresh. Measured
/// at 120 Hz, see `docs/ide.md`. Zero hands it over without a time. Changed only by the one measuring.
pub static AHEAD: AtomicU32 = AtomicU32::new(25);

/// When each picture was handed over, and when the GPU started and finished drawing it. Only while
/// `MARKS` collects.
pub static WORKS: Mutex<Vec<[Instant; 3]>> = Mutex::new(Vec::new());

/// All surfaces handed over, redraws included: when they were handed over and shown. Only while `MARKS`
/// collects.
pub static SEEN: Mutex<Vec<(Instant, Option<Instant>)>> = Mutex::new(Vec::new());

/// What the system answered about a surface handed over. What is missing it has said nothing about.
#[derive(Clone, Copy, Debug)]
pub struct Answer {
    pub handed: Instant,
    /// The requested time.
    pub due: Option<Instant>,
    /// When the GPU finished.
    pub drawn: Option<Instant>,
    /// When the report that it was shown came, and when it was. Nothing if it was never shown.
    pub told: Option<(Instant, Option<Instant>)>,
}

/// All surfaces handed over in a display, by number. Only while `MARKS` collects.
pub static ANSWERS: Mutex<BTreeMap<u64, Answer>> = Mutex::new(BTreeMap::new());

fn note(surface: u64, change: impl FnOnce(&mut Answer)) {
    if let Some(answer) = ANSWERS.lock().unwrap_or_else(PoisonError::into_inner).get_mut(&surface) {
        change(answer);
    }
}

/// How long drawing may wait for a surface. When there are enough surfaces it takes tenths of a ms.
const PATIENCE: Duration = Duration::from_millis(30);
/// But not at all when the GPU is done and the display has not shown anything for this long. Then the
/// window is probably hidden, and while drawing waits no pictures are let through in time.
const STILL: Duration = Duration::from_millis(50);

fn open(flight: &Mutex<Flight>) -> MutexGuard<'_, Flight> {
    flight.lock().unwrap_or_else(PoisonError::into_inner)
}

pub struct Metal {
    renderer: Renderer,
    /// Holds the layer being shown, and gives surfaces from it.
    fetch: Option<Fetch<Own>>,
    size: [i32; 2],
    hdr: bool,
    /// The layer being shown, and how it is configured.
    order: Option<Arc<Order>>,
    /// The GPU could not draw the previous one, and has not succeeded since.
    bad: bool,
    /// When the previous picture was handed over.
    handed: Option<Instant>,
    /// The latest time that has been requested.
    asked: Option<Instant>,
    /// Shared with the blocks the system holds, and they can outlive the display.
    flight: Arc<Mutex<Flight>>,
    shared: Option<Arc<Shared>>,
}

unsafe extern "C" {
    static _dispatch_main_q: c_void;
    fn dispatch_async_f(queue: *const c_void, context: *mut c_void, work: unsafe extern "C" fn(*mut c_void));
}

/// What the main thread needs to reconfigure the layer. Can outlive the display.
struct Order {
    dress: Dress,
    card: Own,
    layer: Own,
    shared: Option<Arc<Shared>>,
}

// SAFETY: the GPU and the layer are used only in the main thread, and the shares may be released in any.
unsafe impl Sync for Order {}

impl Order {
    /// Runs `visit` in the main thread, when it has time.
    fn post(self: &Arc<Self>) {
        // SAFETY: the queue always exists, and `visit` takes over the share.
        unsafe { dispatch_async_f(&raw const _dispatch_main_q, Arc::into_raw(self.clone()).cast_mut().cast(), visit) };
    }
}

/// # Safety
/// `order` is from `Order::post`, and is used once.
unsafe extern "C" fn visit(order: *mut c_void) {
    // SAFETY: as stated above.
    let order = unsafe { Arc::from_raw(order.cast::<Order>()) };
    let _ = catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: the layer and the GPU are alive, and this is the main thread.
        let wake = order.dress.visit(|look| unsafe { timed::change(order.card.raw(), order.layer.raw(), look) });
        if wake {
            order.shared.iter().for_each(|s| s.again());
        }
    }));
}

impl Drop for Metal {
    fn drop(&mut self) {
        self.order.iter().for_each(|o| o.dress.cancel());
    }
}

impl Metal {
    /// Configures the layer, and must therefore be called in the window's thread.
    ///
    /// # Safety
    /// `layer` is null or a live object.
    pub unsafe fn new(layer: Raw) -> Result<Self, String> {
        // SAFETY: as stated above.
        unsafe {
            let layer = timed::layer(layer).ok_or("the layer is missing, or is not a CAMetalLayer")?;
            let renderer = Renderer::new(send!(layer.raw(), c"device"; Raw))?;
            timed::set_up(renderer.device().raw(), layer.raw());
            let flight = Flight::new(timed::SURFACES);
            Ok(Self { renderer, fetch: None, size: [0; 2], hdr: false, order: None, bad: false, handed: None, asked: None, flight: Arc::new(Mutex::new(flight)), shared: None })
        }
    }

    /// The GPU that draws, for the next layer.
    pub(crate) fn card(&self) -> Option<Own> {
        // SAFETY: the GPU lives as long as the renderer does.
        unsafe { Own::shared(self.renderer.device().raw()) }
    }
}

/// Configures a new layer before it is given to the display. In the window's thread. False if it is not one.
///
/// # Safety
/// `layer` is a live object.
pub(crate) unsafe fn prepare(card: &Own, layer: Raw) -> bool {
    // SAFETY: as stated above.
    unsafe { timed::layer(layer).inspect(|layer| timed::set_up(card.raw(), layer.raw())).is_some() }
}

impl Screen for Metal {
    fn raise(&self) {
        crate::audio::urgent::raise();
        super::mac::punctual();
    }

    fn meet(&mut self, shared: &Arc<Shared>) {
        self.shared = Some(shared.clone());
    }

    fn window(&mut self, window: usize) {
        // SAFETY: the program promises that the layer lives until it has been replaced.
        let layer = unsafe { Own::shared(window as Raw) };
        self.order.take().iter().for_each(|o| o.dress.cancel());
        // The layer has just been configured for a normal picture.
        self.order = layer.as_ref().and_then(|layer| {
            // SAFETY: as above.
            let layer = unsafe { Own::shared(layer.raw()) }?;
            Some(Arc::new(Order { dress: Dress::new(), card: self.card()?, layer, shared: self.shared.clone() }))
        });
        self.fetch = layer.and_then(|layer| {
            let (mut given, mut begun, shared) = ([0; 2], false, self.shared.clone());
            let get = move |(size, _): Kind| {
                if !std::mem::replace(&mut begun, true) {
                    crate::audio::urgent::raise();
                    super::mac::punctual();
                }
                // SAFETY: the layer is alive, and the size is changed only here.
                unsafe { timed::next(layer.raw(), (std::mem::replace(&mut given, size) != size).then_some(size)) }
            };
            Fetch::new(get, move || shared.iter().for_each(|s| s.wake())).ok()
        });
        open(&self.flight).forget();
        self.shared.iter().for_each(|shared| shared.sight().forget());
    }

    fn hdr(&mut self, on: bool) {
        self.hdr = on;
    }

    // The layer is changed only when nothing is being drawn, so this is also how the latest picture was drawn.
    fn wide(&self) -> bool {
        self.order.as_ref().is_some_and(|order| order.dress.wide())
    }

    fn size(&mut self, size: [i32; 2]) {
        self.size = size;
    }

    fn paints(&self) -> bool {
        true
    }

    fn ready(&mut self, asked: bool, fresh: bool) -> Result<(), Duration> {
        let mut flight = open(&self.flight);
        if let Some(order) = &self.order {
            let now = Instant::now();
            match order.dress.step(|| flight.flying(now), now) {
                Step::Draw => {}
                step => {
                    flight.hold(asked);
                    let (Step::Wait(most) | Step::Post(most)) = step else { return Ok(()) };
                    if matches!(step, Step::Post(_)) {
                        order.post();
                    }
                    return Err(most);
                }
            }
        }
        flight.ready(self.fetch.as_ref(), asked, fresh)
    }

    fn paint(&mut self, picture: Showing, mut mark: Mark, fresh: bool) -> Painted {
        let Self { renderer, fetch, size, hdr, order, bad, handed, asked, flight, shared } = self;
        // The thread could not be started.
        let Some(fetch) = fetch else { return Painted::Failed };
        *bad = renderer.finished().map_or(*bad, |fine| !fine);
        // The previous picture is done by now, if the GPU keeps up.
        if let Some(handed) = handed.take()
            && super::MARKS.lock().unwrap_or_else(PoisonError::into_inner).is_some()
            && let Some([from, to]) = renderer.worked()
        {
            WORKS.lock().unwrap_or_else(PoisonError::into_inner).push([handed, from, to]);
        }
        let ahead = AHEAD.load(Relaxed);
        let timed = fresh && ahead > 0;
        let at = super::in_turn(asked, timed.then(|| mark.wanted + Duration::from_millis(ahead.into())));
        let mut told = true;
        let leave = |drawable: Raw, work: Raw, parts: timed::Parts| {
            // What the picture has already waited for the display is included from the start.
            (mark.swap, mark.draw, mark.upload, mark.handed) = (mark.swap + parts.wait, parts.draw, parts.upload, Instant::now());
            *handed = Some(mark.handed);
            // SAFETY: the surface is alive, and the block is of the kind the method wants.
            unsafe {
                told = timed::tells(drawable);
                if !told {
                    return;
                }
                let round = open(flight).left(timed);
                let (flight, shared) = (flight.clone(), shared.clone());
                let surface = shared.as_ref().map_or(0, |shared| shared.sight().left(at, mark.handed));
                if super::MARKS.lock().unwrap_or_else(PoisonError::into_inner).is_some() {
                    let answer = Answer { handed: mark.handed, due: at, drawn: None, told: None };
                    ANSWERS.lock().unwrap_or_else(PoisonError::into_inner).insert(surface, answer);
                }
                if let Some(shared) = shared.clone() {
                    let block = Block::new1(move |work: Raw| {
                        let at = timed::worked(work).map(|[_, to]| to);
                        shared.sight().drawn(surface, at);
                        note(surface, |answer| answer.drawn = at);
                    });
                    send!(work, c"addCompletedHandler:", block.raw() => *const c_void);
                }
                // Runs in one of the system's threads, and must never panic.
                let block = Block::new1(move |drawable: Raw| {
                    let seen = timed::seen(drawable);
                    if super::MARKS.lock().unwrap_or_else(PoisonError::into_inner).is_some() {
                        SEEN.lock().unwrap_or_else(PoisonError::into_inner).push((mark.handed, seen));
                    }
                    note(surface, |answer| answer.told = Some((Instant::now(), seen)));
                    let wake = open(&flight).back(round, timed);
                    let Some(shared) = &shared else { return };
                    shared.told(surface, &Mark { seen, ..mark }, fresh);
                    if wake {
                        shared.wake();
                    }
                });
                send!(drawable, c"addPresentedHandler:", block.raw() => *const c_void);
            }
        };
        let round = order.as_ref().map_or(0, |o| o.dress.round());
        let mut late = false;
        let still = shared.as_ref().is_some_and(|shared| shared.sight().quiet(Instant::now()) >= STILL);
        let next = || match fetch.take((*size, round), if still { Duration::ZERO } else { PATIENCE }) {
            Got::One(drawable) => Some(drawable),
            Got::Late => {
                late = true;
                None
            }
            Got::Nothing => None,
        };
        let drawn = catch_unwind(AssertUnwindSafe(|| {
            // SAFETY: the surfaces come from the layer, and only this thread draws in them.
            unsafe {
                let (picture, text) = picture.set_up(renderer);
                // Without a picture the layer stays as it was, so that nothing is switched twice between two films.
                if let Some((order, picture)) = order.as_ref().zip(picture.as_ref())
                    && order.dress.wish(if *hdr { brightest(picture) } else { None }, Instant::now())
                {
                    order.post();
                }
                renderer.hand_over(next, picture.as_ref(), text.as_ref(), at, leave)
            }
        }));
        match drawn {
            // Until the GPU has succeeded again it counts as an error.
            Ok(Ok(true)) if *bad => Painted::Failed,
            Ok(Ok(true)) => {
                // An older system does not say when the picture is shown, and then it counts when it is handed over.
                if let Some(shared) = shared.as_ref().filter(|_| fresh && !told) {
                    shared.seen(&mark);
                }
                Painted::Done
            }
            Ok(Ok(false)) => {
                if late {
                    return Painted::Later;
                }
                open(flight).none();
                Painted::Gone
            }
            _ => Painted::Failed,
        }
    }

    // What belongs to OpenGL is never used.
    fn address(&self, _: &CStr) -> *const c_void {
        null()
    }

    fn begin(&mut self) -> bool {
        false
    }

    fn swap(&mut self) -> bool {
        false
    }

    fn end(&mut self) {}

    fn leave(&mut self) {}
}
