//! Visningen på en Mac i ett CAMetalLayer som programmet har i sin vy. Bilden lämnas lite i
//! förväg med den tid då den ska synas, och systemet säger när den gjorde det.
//!
//! `nextDrawable` kan vänta en sekund när alla ytor är på väg till en skärm som inte tar emot dem,
//! som när fönstret är dolt. Därför frågar en egen tråd, och den som ritar går att väcka hela
//! tiden. Så slipper programmet vänta på någon av dem.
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

/// Så många ms efter sin egen tid begärs varje bild, så att den alltid är klar i samma skärmbyte.
/// Med 0 och 10 avgjorde kortets takt, och bilder hamnade i fel byte. Mätt på 120 Hz, se `docs/ide.md`.
/// Noll lämnar den utan tid. Ändras bara av den som mäter.
pub static AHEAD: AtomicU32 = AtomicU32::new(25);

/// När varje bild lämnades, och när kortet började och slutade rita den. Bara medan `MARKS` samlar.
pub static WORKS: Mutex<Vec<[Instant; 3]>> = Mutex::new(Vec::new());

/// Alla lämnade ytor, också omritningar: när de lämnades och syntes. Bara medan `MARKS` samlar.
pub static SEEN: Mutex<Vec<(Instant, Option<Instant>)>> = Mutex::new(Vec::new());

/// Vad systemet svarade om en lämnad yta. Det som saknas har det inte sagt något om.
#[derive(Clone, Copy, Debug)]
pub struct Answer {
    pub handed: Instant,
    /// Den begärda tiden.
    pub due: Option<Instant>,
    /// När kortet blev klart.
    pub drawn: Option<Instant>,
    /// När beskedet om att den syntes kom, och när den gjorde det. Inget om den aldrig syntes.
    pub told: Option<(Instant, Option<Instant>)>,
}

/// Alla lämnade ytor i en visning, efter nummer. Bara medan `MARKS` samlar.
pub static ANSWERS: Mutex<BTreeMap<u64, Answer>> = Mutex::new(BTreeMap::new());

fn note(surface: u64, change: impl FnOnce(&mut Answer)) {
    if let Some(answer) = ANSWERS.lock().unwrap_or_else(PoisonError::into_inner).get_mut(&surface) {
        change(answer);
    }
}

/// Så långt får ritningen vänta på en yta. När ytorna räcker till tar det tiondels ms.
const PATIENCE: Duration = Duration::from_millis(30);
/// Men inte alls när kortet är klart och skärmen har låtit bli att visa något på så länge. Då är
/// fönstret nog gömt, och medan ritningen väntar släpps inga bilder fram i tid.
const STILL: Duration = Duration::from_millis(50);

fn open(flight: &Mutex<Flight>) -> MutexGuard<'_, Flight> {
    flight.lock().unwrap_or_else(PoisonError::into_inner)
}

pub struct Metal {
    renderer: Renderer,
    /// Har lagret som visas, och ger ytor ur det.
    fetch: Option<Fetch<Own>>,
    size: [i32; 2],
    hdr: bool,
    /// Lagret som visas, och hur det är inställt.
    order: Option<Arc<Order>>,
    /// Kortet kunde inte rita det förra, och har inte lyckats sedan dess.
    bad: bool,
    /// När den förra bilden lämnades.
    handed: Option<Instant>,
    /// Den senaste tiden som har begärts.
    asked: Option<Instant>,
    /// Delas med blocken som systemet har, och de kan leva längre än visningen.
    flight: Arc<Mutex<Flight>>,
    shared: Option<Arc<Shared>>,
}

unsafe extern "C" {
    static _dispatch_main_q: c_void;
    fn dispatch_async_f(queue: *const c_void, context: *mut c_void, work: unsafe extern "C" fn(*mut c_void));
}

/// Det som huvudtråden behöver för att ställa om lagret. Kan leva längre än visningen.
struct Order {
    dress: Dress,
    card: Own,
    layer: Own,
    shared: Option<Arc<Shared>>,
}

// SAFETY: kortet och lagret används bara i huvudtråden, och andelarna får släppas i vilken som helst.
unsafe impl Sync for Order {}

impl Order {
    /// Kör `visit` i huvudtråden, när den har tid.
    fn post(self: &Arc<Self>) {
        // SAFETY: kön finns alltid, och `visit` tar över andelen.
        unsafe { dispatch_async_f(&raw const _dispatch_main_q, Arc::into_raw(self.clone()).cast_mut().cast(), visit) };
    }
}

/// # Safety
/// `order` är från `Order::post`, och används en gång.
unsafe extern "C" fn visit(order: *mut c_void) {
    // SAFETY: enligt ovan.
    let order = unsafe { Arc::from_raw(order.cast::<Order>()) };
    let _ = catch_unwind(AssertUnwindSafe(|| {
        // SAFETY: lagret och kortet lever, och det här är huvudtråden.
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
    /// Ställer in lagret, och ska därför anropas i fönstrets tråd.
    ///
    /// # Safety
    /// `layer` är noll eller ett levande objekt.
    pub unsafe fn new(layer: Raw) -> Result<Self, String> {
        // SAFETY: enligt ovan.
        unsafe {
            let layer = timed::layer(layer).ok_or("lagret saknas, eller är inget CAMetalLayer")?;
            let renderer = Renderer::new(send!(layer.raw(), c"device"; Raw))?;
            timed::set_up(renderer.device().raw(), layer.raw());
            let flight = Flight::new(timed::SURFACES);
            Ok(Self { renderer, fetch: None, size: [0; 2], hdr: false, order: None, bad: false, handed: None, asked: None, flight: Arc::new(Mutex::new(flight)), shared: None })
        }
    }

    /// Kortet som ritar, för nästa lager.
    pub(crate) fn card(&self) -> Option<Own> {
        // SAFETY: kortet lever så länge ritaren gör det.
        unsafe { Own::shared(self.renderer.device().raw()) }
    }
}

/// Ställer in ett nytt lager innan det ges till visningen. I fönstrets tråd. Falskt om det inte är ett.
///
/// # Safety
/// `layer` är ett levande objekt.
pub(crate) unsafe fn prepare(card: &Own, layer: Raw) -> bool {
    // SAFETY: enligt ovan.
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
        // SAFETY: programmet lovar att lagret lever tills det har bytts bort.
        let layer = unsafe { Own::shared(window as Raw) };
        self.order.take().iter().for_each(|o| o.dress.cancel());
        // Lagret är nyss inställt för vanlig bild.
        self.order = layer.as_ref().and_then(|layer| {
            // SAFETY: som ovan.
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
                // SAFETY: lagret lever, och storleken ändras bara här.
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
        // Tråden gick inte att starta.
        let Some(fetch) = fetch else { return Painted::Failed };
        *bad = renderer.finished().map_or(*bad, |fine| !fine);
        // Den förra bilden är klar nu, om kortet hinner med.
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
            // Det som bilden redan har väntat på skärmen är med från början.
            (mark.swap, mark.draw, mark.upload, mark.handed) = (mark.swap + parts.wait, parts.draw, parts.upload, Instant::now());
            *handed = Some(mark.handed);
            // SAFETY: ytan lever, och blocket är av den sort som metoden vill ha.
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
                // Körs i en av systemets trådar, och får aldrig gå sönder.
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
            // SAFETY: ytorna kommer från lagret, och bara den här tråden ritar i dem.
            unsafe {
                let (picture, text) = picture.set_up(renderer);
                // Utan bild är lagret som det var, så att inget byts två gånger mellan två filmer.
                if let Some((order, picture)) = order.as_ref().zip(picture.as_ref())
                    && order.dress.wish(if *hdr { brightest(picture) } else { None }, Instant::now())
                {
                    order.post();
                }
                renderer.hand_over(next, picture.as_ref(), text.as_ref(), at, leave)
            }
        }));
        match drawn {
            // Tills kortet har lyckats igen räknas det som ett fel.
            Ok(Ok(true)) if *bad => Painted::Failed,
            Ok(Ok(true)) => {
                // Ett äldre system säger inte när bilden syns, och då räknas den när den är lämnad.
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

    // Det som hör till OpenGL används aldrig.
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
