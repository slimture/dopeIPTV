//! Visar bilden på en egen tråd, så att programmet runt omkring aldrig står i vägen: ett
//! program i Python har ett lås för allt det gör, och en bild som väntar på det kommer sent.
//!
//! Tråden är densamma på alla system. Det enda som skiljer är `Screen`: hur sammanhanget
//! låses och hur bufferten byts. Beskrivet i `include/dopeplayer.h`, vid `dope_show`.
#[cfg(target_os = "linux")]
pub mod egl;
#[cfg(target_os = "macos")]
pub mod mac;
#[cfg(windows)]
pub mod wgl;

use crate::audio::urgent;
use crate::c::{self, Handle};
use crate::gl::Renderer;
use std::ffi::{CStr, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr::{NonNull, null_mut};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, mpsc};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// Utan spelare finns inget att vänta på, och allt som ändras väcker.
const LONG: Duration = Duration::from_secs(5);
/// När sammanhanget inte gick att använda provas det igen efter så lång tid.
const AGAIN: Duration = Duration::from_millis(20);
/// Har inget gått att visa på så länge slutar tråden, så att programmet får veta det.
const HOPELESS: Duration = Duration::from_secs(5);

/// Det som är eget för varje system. Allt anropas i visningstråden.
pub trait Screen: Send {
    /// Fönstret att rita i från och med nu, eller noll för inget. Det förra rörs inte mer
    /// efter anropet. Anropas aldrig mellan `begin` och `end`.
    fn window(&mut self, _window: usize) {}
    /// Så stort ska nästa bild ritas. Anropas före `begin`.
    fn size(&mut self, _size: [i32; 2]) {}
    /// Tråden får gå före annat.
    fn raise(&self) {
        urgent::raise();
    }
    /// Som `begin`, för att släppa det som ritaren har hos kortet. Behöver inget fönster.
    fn begin_last(&mut self) -> bool {
        self.begin()
    }
    /// Adressen till en funktion i OpenGL. Sammanhanget är aktivt.
    fn address(&self, name: &CStr) -> *const c_void;
    /// Tar det lås som sammanhanget har och gör det aktivt. `false` när det inte går just nu.
    fn begin(&mut self) -> bool;
    /// Visar det som ritades. `false` när det inte gick.
    fn swap(&mut self) -> bool;
    /// Släpper låset. Anropas efter varje `begin` som gick.
    fn end(&mut self);
    /// Tråden slutar, och sammanhanget är inte aktivt någonstans efter det.
    fn leave(&mut self);
}

/// Det som programmet får veta, `dope_show_numbers` i huvudfilen.
#[repr(C)]
#[derive(Clone, Copy, Default, Debug)]
pub struct Numbers {
    pub shown: u64,
    pub drawn: u64,
    pub waiting_ms: f64,
    pub longest_ms: f64,
    pub late_ms: f64,
    pub lock_ms: f64,
    pub draw_ms: f64,
    pub swap_ms: f64,
    pub upload_ms: f64,
    pub running: i32,
    pub reserved: i32,
}

#[derive(Clone, Copy, PartialEq, Default)]
struct Target {
    framebuffer: u32,
    size: [i32; 2],
    turned: bool,
}

/// Spelaren som visas. Tråden rör den bara medan den står i `State::held`.
#[derive(Clone, Copy, PartialEq)]
struct Shown(*mut Handle);

// SAFETY: huvudfilen lovar att spelaren går att använda från alla trådar, och att den
// lever tills `dope_show_player` har bytt bort den.
unsafe impl Send for Shown {}

/// Fönstret, och hur många gånger det har bytts: ett nytt kan få samma nummer som det förra.
type Window = (usize, u64);

struct State {
    player: Shown,
    window: Window,
    /// Det som tråden ritar i.
    attached: Window,
    target: Target,
    /// Svart, fast spelaren går vidare.
    black: bool,
    pauses: u32,
    /// Något ska ritas, och något har ändrats sedan tråden tittade.
    redraw: bool,
    changed: bool,
    quit: bool,
    /// Spelaren som tråden använder, och om den ritar just nu.
    held: Shown,
    drawing: bool,
    /// När den bild som väntar på att ritas kom, och när den förra visades.
    since: Option<Instant>,
    last: Option<Instant>,
    numbers: Numbers,
}

/// Det som programmet och visningstråden delar. Låset hålls aldrig medan något väntar.
pub struct Shared {
    state: Mutex<State>,
    /// Väcker tråden.
    woken: Condvar,
    /// Tråden släppte spelaren, eller slutade rita.
    settled: Condvar,
}

impl Shared {
    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn change(&self, change: impl FnOnce(&mut State)) {
        let mut state = self.state();
        change(&mut state);
        state.changed = true;
        drop(state);
        self.woken.notify_one();
    }

    /// Spelaren har något nytt som inte är en bild, som en skylt.
    pub fn wake(&self) {
        self.change(|_| {});
    }

    fn settle(&self, state: &mut State) {
        (state.held, state.drawing) = (Shown(null_mut()), false);
        self.settled.notify_all();
    }
}

pub struct Show {
    shared: Arc<Shared>,
    thread: Option<JoinHandle<Box<dyn Screen>>>,
}

impl Show {
    /// Startar tråden. Felet säger varför det inte gick.
    pub fn new(screen: Box<dyn Screen>) -> Result<Self, String> {
        Self::on(screen, 1)
    }

    /// Som `new`, för system där spelaren själv gör sammanhanget på programmets fönster.
    pub fn on(screen: Box<dyn Screen>, window: usize) -> Result<Self, String> {
        let state = State {
            player: Shown(null_mut()), window: (window, 1), attached: (0, 0), target: Target::default(), black: false, pauses: 0, redraw: true, changed: false, quit: false, held: Shown(null_mut()),
            drawing: false, since: None, last: None, numbers: Numbers { running: 1, ..Numbers::default() },
        };
        let shared = Arc::new(Shared { state: Mutex::new(state), woken: Condvar::new(), settled: Condvar::new() });
        let (tell, told) = mpsc::channel();
        let own = shared.clone();
        let run = move || {
            let mut screen = screen;
            screen.raise();
            // Går något sönder ska programmet få veta det, och inte vänta för alltid.
            let whole = catch_unwind(AssertUnwindSafe(|| serve(&own, &mut *screen, &tell)));
            let mut state = own.state();
            (state.numbers.running, state.since, state.attached) = (0, None, (0, u64::MAX));
            own.settle(&mut state);
            drop(state);
            if whole.is_err() {
                let _ = tell.send(Err("internt fel".into()));
            }
            screen
        };
        let thread = std::thread::Builder::new().name("dope-visa".into()).spawn(run).map_err(|e| format!("tråden gick inte att starta: {e}"))?;
        let show = Self { shared, thread: Some(thread) };
        told.recv().unwrap_or_else(|_| Err("internt fel".into()))?;
        Ok(show)
    }

    /// Byter spelare, och väntar tills den förra inte används mer.
    ///
    /// # Safety
    /// `player` är noll eller från `dope_new`, och släpps inte innan den har bytts bort.
    pub unsafe fn set_player(&self, player: *mut Handle) {
        let old = std::mem::replace(&mut self.shared.state().player, Shown(player));
        if old.0 != player {
            // SAFETY: båda lever ännu, enligt löftet.
            unsafe {
                c::set_waker(old.0, None);
                c::set_waker(player, Some(self.shared.clone()));
            }
        }
        self.shared.change(|s| (s.redraw, s.since, s.last) = (true, None, None));
        let state = self.shared.state();
        drop(self.shared.settled.wait_while(state, |s| !old.0.is_null() && old.0 != player && s.held == old));
    }

    /// Byter fönster, eller släpper det med noll. Sant när det förra inte används mer.
    pub fn set_window(&self, window: usize, most: Duration) -> bool {
        self.shared.change(|s| {
            s.window = (window, s.window.1 + 1);
            (s.redraw, s.last) = (true, None);
        });
        let state = self.shared.state();
        let wanted = state.window.1;
        let (_state, late) = self.shared.settled.wait_timeout_while(state, most, |s| s.attached.1 < wanted).unwrap_or_else(PoisonError::into_inner);
        !late.timed_out()
    }

    pub fn set_target(&self, framebuffer: u32, width: i32, height: i32, turned: bool) {
        let new = Target { framebuffer, size: [width, height], turned };
        self.shared.change(|s| {
            s.redraw |= s.target != new;
            s.target = new;
        });
    }

    pub fn set_black(&self, on: bool) {
        self.shared.change(|s| {
            s.redraw |= s.black != on;
            s.black = on;
        });
    }

    pub fn redraw(&self) {
        self.shared.change(|s| s.redraw = true);
    }

    /// Inget ritas efter det här, om svaret är sant. Annars hann bilden inte bli klar i tid.
    pub fn pause(&self, most: Duration) -> bool {
        let mut state = self.shared.state();
        state.pauses += 1; // Först, så att ingen ny bild börjar.
        let (mut state, late) = self.shared.settled.wait_timeout_while(state, most, |s| s.drawing).unwrap_or_else(PoisonError::into_inner);
        if late.timed_out() {
            state.pauses -= 1;
        }
        !late.timed_out()
    }

    pub fn resume(&self) {
        self.shared.change(|s| {
            s.pauses = s.pauses.saturating_sub(1);
            // Pausen var programmets egen, och räknas inte som en sen bild.
            (s.redraw, s.last) = (true, None);
        });
    }

    /// Det sämsta sedan förra gången någon frågade.
    pub fn numbers(&self) -> Numbers {
        let mut state = self.shared.state();
        let waiting_ms = state.since.map_or(0.0, |since| ms(since.elapsed()));
        let n = &mut state.numbers;
        let now = Numbers { waiting_ms, ..*n };
        *n = Numbers { shown: n.shown, drawn: n.drawn, running: n.running, ..Numbers::default() };
        now
    }
}

impl Drop for Show {
    fn drop(&mut self) {
        // SAFETY: noll är ingen spelare, och den förra lever ännu.
        unsafe { self.set_player(null_mut()) };
        self.shared.change(|s| s.quit = true);
        // Sammanhanget släpps här och inte i tråden: på en Mac hör det till fönstrets tråd.
        drop(self.thread.take().map(JoinHandle::join));
    }
}

fn ms(time: Duration) -> f64 {
    time.as_secs_f64() * 1e3
}

/// Går över till det fönster som programmet vill ha, om det har bytts.
fn attach(shared: &Shared, screen: &mut dyn Screen) {
    let state = shared.state();
    let (window, attached) = (state.window, state.attached);
    drop(state);
    if window != attached {
        screen.window(window.0);
        shared.state().attached = window;
        shared.settled.notify_all();
    }
}

fn serve(shared: &Shared, screen: &mut dyn Screen, tell: &mpsc::Sender<Result<(), String>>) {
    attach(shared, screen);
    let made = if screen.begin() {
        // SAFETY: sammanhanget är aktivt.
        let made = catch_unwind(AssertUnwindSafe(|| unsafe { Renderer::new(&|name| screen.address(name)) }));
        screen.end();
        made.unwrap_or_else(|_| Err("internt fel".into()))
    } else {
        Err("sammanhanget gick inte att använda".into())
    };
    let mut renderer = match made {
        Ok(renderer) => renderer,
        Err(why) => {
            screen.leave();
            let _ = tell.send(Err(why));
            return;
        }
    };
    let _ = tell.send(Ok(()));
    let whole = catch_unwind(AssertUnwindSafe(|| draw_all(shared, screen, &mut renderer)));
    // Det som ritaren har hos kortet går bara att släppa med sammanhanget aktivt.
    if screen.begin_last() {
        drop(renderer);
        screen.end();
    } else {
        std::mem::forget(renderer);
    }
    screen.leave();
    if let Err(panic) = whole {
        std::panic::resume_unwind(panic);
    }
}

fn draw_all(shared: &Shared, screen: &mut dyn Screen, renderer: &mut Renderer) {
    // När tråden borde ha vaknat för nästa bild.
    let mut wanted: Option<Instant> = None;
    // Inget har gått att visa sedan dess.
    let mut failing: Option<Instant> = None;
    loop {
        let mut state = shared.state();
        shared.settle(&mut state);
        if state.quit {
            return;
        }
        if state.window != state.attached {
            drop(state);
            attach(shared, screen);
            failing = None;
            continue;
        }
        state.changed = false;
        let player = state.player;
        state.held = player;
        drop(state);

        // SAFETY: `held` gör att den som byter spelare väntar.
        let due = unsafe { c::due(player.0) };
        let now = Instant::now();
        let late = wanted.take().map_or(Duration::ZERO, |wanted| now.saturating_duration_since(wanted));
        let mut state = shared.state();
        match due {
            Some(Ok(picture)) => {
                state.redraw = true;
                if picture {
                    state.since.get_or_insert(now);
                }
            }
            Some(Err(_)) | None => {}
        }
        let wait = match due {
            Some(Ok(_)) => Duration::ZERO,
            Some(Err(wait)) => wait.min(LONG),
            None => LONG,
        };
        let open = |s: &State| s.pauses == 0 && !s.quit && s.window.0 != 0 && s.window == s.attached && s.target.size.iter().all(|&v| v > 0);
        if !(state.redraw && open(&state)) {
            shared.settle(&mut state);
            if !wait.is_zero() {
                wanted = Some(now + wait);
                drop(shared.woken.wait_timeout_while(state, wait, |s| !s.changed));
                if wanted.is_some_and(|w| w > Instant::now()) {
                    wanted = None; // Väckt av något annat.
                }
            }
            continue;
        }
        // Det som ändras från och med nu ritas en gång till.
        state.redraw = false;
        let hidden = state.black;
        drop(state);
        // Spelarens lås kan vara upptaget en stund. En paus ska inte behöva vänta på det.
        // SAFETY: som ovan.
        let picture = unsafe { c::showing(if hidden { null_mut() } else { player.0 }) };
        let mut state = shared.state();
        if !open(&state) {
            state.redraw = true;
            continue;
        }
        state.drawing = true;
        let (target, since) = (state.target, state.since);
        drop(state);

        let begun = Instant::now();
        screen.size(target.size);
        // Sant när det är dags att ge upp.
        let mut failed = || {
            let mut state = shared.state();
            state.redraw = true;
            shared.settle(&mut state);
            drop(shared.woken.wait_timeout_while(state, AGAIN, |s| !s.changed));
            failing.get_or_insert(begun).elapsed() > HOPELESS
        };
        if !screen.begin() {
            if failed() {
                return;
            }
            continue;
        }
        let locked = Instant::now();
        // SAFETY: sammanhanget är aktivt, och spelaren lever.
        unsafe { c::paint(renderer, if hidden { null_mut() } else { player.0 }, picture, target.framebuffer, target.size, target.turned) };
        let drawn = Instant::now();
        let upload = renderer.take_upload_time();
        let fine = screen.swap();
        // SAFETY: som ovan.
        unsafe { c::swapped(player.0) };
        let shown = Instant::now();
        screen.end();
        if !fine {
            if failed() {
                return;
            }
            continue;
        }
        failing = None;

        let mut state = shared.state();
        state.numbers.drawn += 1;
        if since.is_some() && hidden {
            (state.since, state.last) = (None, None);
        } else if since.is_some() {
            state.since = None;
            state.numbers.shown += 1;
            let last = state.last.replace(shown);
            let gap = ms(last.map_or(Duration::ZERO, |last| shown - last));
            let n = &mut state.numbers;
            if gap > n.longest_ms {
                (n.longest_ms, n.late_ms, n.lock_ms) = (gap, ms(late), ms(locked - begun));
                (n.draw_ms, n.swap_ms, n.upload_ms) = (ms(drawn - locked), ms(shown - drawn), ms(upload));
            }
        }
    }
}

/// Ett lås för alla sammanhang i programmet, som får tas och släppas i olika anrop. Apples
/// sammanhang tål inte att två byter buffert eller storlek samtidigt.
static ONE: (Mutex<bool>, Condvar) = (Mutex::new(false), Condvar::new());

pub fn lock(most: Option<Duration>) -> bool {
    let taken = ONE.0.lock().unwrap_or_else(PoisonError::into_inner);
    let mut taken = match most {
        None => ONE.1.wait_while(taken, |t| *t).unwrap_or_else(PoisonError::into_inner),
        Some(most) => ONE.1.wait_timeout_while(taken, most, |t| *t).unwrap_or_else(PoisonError::into_inner).0,
    };
    !std::mem::replace(&mut *taken, true)
}

pub fn unlock() {
    *ONE.0.lock().unwrap_or_else(PoisonError::into_inner) = false;
    ONE.1.notify_one();
}

/// Från C, eller inget.
///
/// # Safety
/// `show` är noll eller från `Show::new` i en `Box`, och inte släppt.
pub(crate) unsafe fn of<'a>(show: *const Show) -> Option<&'a Show> {
    // SAFETY: enligt ovan.
    NonNull::new(show.cast_mut()).map(|show| unsafe { show.as_ref() })
}
