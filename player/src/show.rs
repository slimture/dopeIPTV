//! Shows the picture on a thread of its own, so that the surrounding program is never in the way: a
//! program in Python has one lock for everything it does, and a picture that waits for it comes late.
//!
//! The thread is the same on all systems. The only thing that differs is `Screen`: how the context
//! is locked and how the buffer is swapped. Described in `include/dopeplayer.h`, at `dope_show`.
#[cfg(any(target_os = "android", all(test, target_os = "linux")))]
mod android;
#[cfg(target_os = "linux")]
mod colors;
#[cfg(any(target_os = "linux", target_os = "android"))]
pub mod egl;
#[cfg(any(target_os = "linux", target_os = "android"))]
mod wide;
#[cfg(any(test, target_os = "macos"))]
pub(crate) mod dress;
#[cfg(any(test, target_os = "macos"))]
mod flight;
pub(crate) mod sight;
#[cfg(target_os = "macos")]
pub mod mac;
#[cfg(target_os = "macos")]
pub mod metal;
#[cfg(windows)]
pub(crate) mod dxgi;
#[cfg(windows)]
pub mod direct3d;
#[cfg(windows)]
pub mod wgl;
#[cfg(any(test, windows))]
mod chain;
#[cfg(all(test, target_os = "linux"))]
#[path = "../tests/common/mod.rs"]
mod common;

use crate::audio::urgent;
use crate::c::{self, Handle, Showing};
use sight::Sight;
use crate::gl::Renderer;
use crate::protect::widevine::Stage;
use crate::video::{Picture, Transfer};
use std::ffi::{CStr, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr::{NonNull, null_mut};
use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError, mpsc};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

/// Without a player there is nothing to wait for, and everything that changes wakes.
const LONG: Duration = Duration::from_secs(5);
/// When the context could not be used it is tried again after this long.
const AGAIN: Duration = Duration::from_millis(20);
/// If nothing could be shown for this long the thread ends, so that the program is told.
const HOPELESS: Duration = Duration::from_secs(5);

/// What is specific to each system. Everything is called in the display thread.
pub trait Screen: Send {
    /// The window to draw in from now on, or zero for none. The previous one is not touched
    /// after the call. Never called between `begin` and `end`.
    fn window(&mut self, _window: usize) {}
    /// The next picture is to be drawn this large. Called before `begin`.
    fn size(&mut self, _size: [i32; 2]) {}
    /// The screen can show HDR, or not, from the next picture on. Called before `size`.
    fn hdr(&mut self, _on: bool) {}
    /// The picture to be drawn next, or nothing. Called after `size`.
    fn picture(&mut self, _picture: Option<&Picture>) {}
    /// True when the surface accepts PQ in BT.2020, as in `dope_gl_hdr`. Asked after `begin`, and after
    /// `paint` about what was drawn there.
    fn wide(&self) -> bool {
        false
    }
    /// The thread may go before others.
    fn raise(&self) {
        urgent::raise();
    }
    /// Like `begin`, for releasing what the renderer has on the GPU. Needs no window.
    fn begin_last(&mut self) -> bool {
        self.begin()
    }
    /// The address of a function in OpenGL. The context is current.
    fn address(&self, name: &CStr) -> *const c_void;
    /// Takes the lock that the context has and makes it current. `false` when that does not work right now.
    fn begin(&mut self) -> bool;
    /// Where the picture is to be drawn, and whether the first row is to be at the top, when the screen
    /// wants it somewhere other than in `at`, as for HDR. May reconfigure the renderer. Called after `begin`.
    fn aim(&mut self, _renderer: &mut Renderer, _picture: Option<&Picture>, at: (u32, bool)) -> (u32, bool) {
        at
    }
    /// Shows what was drawn. `false` when it failed.
    fn swap(&mut self) -> bool;
    /// Releases the lock. Called after each `begin` that worked.
    fn end(&mut self);
    /// The thread ends, and the context is not current anywhere after that.
    fn leave(&mut self);
    /// True when the screen draws by itself, without OpenGL: then `paint` is called instead of `begin`,
    /// `swap` and `end`.
    fn paints(&self) -> bool {
        false
    }
    /// The one to wake and to count when a picture has been seen. Called once, first of all.
    fn meet(&mut self, _shared: &Arc<Shared>) {}
    /// Is it possible to draw now? Otherwise the screen wakes the thread when it is, and the thread asks
    /// again at the latest after the time returned. `asked`: the program has asked for a new picture.
    /// `fresh`: it is a new picture from the film. Must not wait.
    fn ready(&mut self, _asked: bool, _fresh: bool) -> Result<(), Duration> {
        Ok(())
    }
    /// A screen that draws by itself: does it draw more simply, because the GPU does not keep up?
    fn eased(&self) -> bool {
        false
    }
    /// What the log should say about how it draws.
    fn way(&self) -> Option<String> {
        None
    }
    /// Can the window be lent to the system's decoder, for what is copy-protected?
    fn lends(&self) -> bool {
        false
    }
    /// Draws and hands over the picture. If it is new, whoever sees it appear counts `mark`.
    fn paint(&mut self, _picture: Showing, _mark: Mark, _fresh: bool) -> Painted {
        Painted::Failed
    }
}

/// How `Screen::paint` went.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Painted {
    Done,
    /// The surface is not here yet. That is not an error.
    Later,
    /// There is no surface, as when the window is hidden or covered. That is not an error either.
    Gone,
    Failed,
}

/// The way of a new picture to the screen.
#[derive(Clone, Copy, Debug)]
pub struct Mark {
    /// When it was to be shown, according to the player.
    pub wanted: Instant,
    /// The thread was woken this much too late.
    pub late: Duration,
    pub begun: Instant,
    pub lock: Duration,
    pub draw: Duration,
    /// Including the wait for a free surface, when the screen draws by itself.
    pub swap: Duration,
    pub upload: Duration,
    /// When we were done with it.
    pub handed: Instant,
    /// When it was seen, where the system says so.
    pub seen: Option<Instant>,
    era: u64,
}

/// All new pictures, for whoever measures (`tests/fonster_mac.rs`). Otherwise empty.
pub static MARKS: Mutex<Option<Vec<Mark>>> = Mutex::new(None);

/// This many pictures were never drawn while the window was hidden, and are therefore not counted as
/// dropped. For whoever measures.
pub static SKIPPED: AtomicU64 = AtomicU64::new(0);

/// What the program is told, `dope_show_numbers` in the header file.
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
    /// The latest picture went to the screen as HDR.
    pub hdr: i32,
}

#[derive(Clone, Copy, PartialEq, Default)]
struct Target {
    framebuffer: u32,
    size: [i32; 2],
    turned: bool,
}

/// The player being shown. The thread touches it only while it is in `State::held`.
#[derive(Clone, Copy, PartialEq)]
struct Shown(*mut Handle);

// SAFETY: the header file promises that the player can be used from all threads, and that it
// lives until `dope_show_player` has replaced it.
unsafe impl Send for Shown {}

/// The window, and how many times it has been changed: a new one can get the same number as the previous.
type Window = (usize, u64);

struct State {
    player: Shown,
    window: Window,
    /// What the thread draws in.
    attached: Window,
    target: Target,
    /// Black, although the player goes on.
    black: bool,
    /// The screen can show HDR.
    hdr: bool,
    pauses: u32,
    /// Something is to be drawn, and something has changed since the thread looked.
    redraw: bool,
    changed: bool,
    quit: bool,
    /// The player that the thread uses, and whether it is drawing right now.
    held: Shown,
    drawing: bool,
    /// The system's decoder has the window, and draws in it.
    lent: bool,
    /// When the picture waiting to be drawn came, and when the previous one was shown.
    since: Option<Instant>,
    last: Option<Instant>,
    /// Increases every time `last` is forgotten, so that a picture seen late is not counted to the new.
    era: u64,
    /// The program has asked for a new picture.
    asked: bool,
    numbers: Numbers,
}

impl State {
    fn forget(&mut self) {
        self.last = None;
        self.era += 1;
    }

    /// Counts a new picture that has been shown.
    fn tally(&mut self, mark: &Mark) {
        let shown = mark.seen.unwrap_or(mark.handed);
        self.numbers.shown += 1;
        let last = if mark.era == self.era { self.last.replace(shown) } else { None };
        let gap = ms(last.map_or(Duration::ZERO, |last| shown.saturating_duration_since(last)));
        let n = &mut self.numbers;
        if gap > n.longest_ms {
            (n.longest_ms, n.late_ms, n.lock_ms) = (gap, ms(mark.late), ms(mark.lock));
            (n.draw_ms, n.swap_ms, n.upload_ms) = (ms(mark.draw), ms(mark.swap), ms(mark.upload));
        }
        if let Some(all) = &mut *MARKS.lock().unwrap_or_else(PoisonError::into_inner) {
            all.push(*mark);
        }
    }
}

/// What the program and the display thread share. The lock is never held while something waits.
pub struct Shared {
    state: Mutex<State>,
    /// Wakes the thread.
    woken: Condvar,
    /// The thread let go of the player, or stopped drawing.
    settled: Condvar,
    /// What the screen says about each surface. Never taken at the same time as `state`.
    sight: Mutex<Sight>,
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

    /// The player has something new that is not a picture, such as an overlay.
    pub fn wake(&self) {
        self.change(|_| {});
    }

    /// The picture being shown is to be redrawn. May come from any thread.
    #[cfg_attr(all(target_vendor = "apple", not(target_os = "macos")), allow(dead_code))]
    fn again(&self) {
        self.change(|s| s.redraw = true);
    }

    /// A new picture has been seen. May come from any thread, also after the display has been closed.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    fn seen(&self, mark: &Mark) {
        self.state().tally(mark);
    }

    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    fn sight(&self) -> MutexGuard<'_, Sight> {
        self.sight.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The system says when a surface was seen, or that it never was. `fresh`: it had a new picture.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    fn told(&self, surface: u64, mark: &Mark, fresh: bool) {
        let gone = self.sight().back(surface, mark.seen, Instant::now());
        if gone {
            self.state().last = None; // The window was hidden, and that time is not a gap.
        }
        if fresh && mark.seen.is_some() {
            self.seen(mark);
        }
    }

    fn settle(&self, state: &mut State) {
        (state.held, state.drawing) = (Shown(null_mut()), false);
        self.settled.notify_all();
    }
}

pub struct Show {
    shared: Arc<Shared>,
    thread: Option<JoinHandle<Box<dyn Screen>>>,
    /// The GPU that draws, when the program displays in a CAMetalLayer.
    #[cfg(target_os = "macos")]
    pub(crate) card: Option<crate::apple::objc::Own>,
}

impl Show {
    /// Starts the thread. The error says why it failed.
    pub fn new(screen: Box<dyn Screen>) -> Result<Self, String> {
        Self::on(screen, 1)
    }

    /// Like `new`, for systems where the player itself creates the context on the program's window.
    pub fn on(screen: Box<dyn Screen>, window: usize) -> Result<Self, String> {
        let state = State {
            player: Shown(null_mut()), window: (window, 1), attached: (0, 0), target: Target::default(), black: false, hdr: false, pauses: 0, redraw: true, changed: false, quit: false, held: Shown(null_mut()),
            drawing: false, lent: false, since: None, last: None, era: 0, asked: false, numbers: Numbers { running: 1, ..Numbers::default() },
        };
        let shared = Arc::new(Shared { state: Mutex::new(state), woken: Condvar::new(), settled: Condvar::new(), sight: Mutex::default() });
        let (tell, told) = mpsc::channel();
        let own = shared.clone();
        let run = move || {
            let mut screen = screen;
            screen.raise();
            screen.meet(&own);
            // If something breaks the program is to be told, and not wait forever.
            let whole = catch_unwind(AssertUnwindSafe(|| serve(&own, &mut *screen, &tell)));
            let mut state = own.state();
            state.numbers.hdr = 0;
            (state.numbers.running, state.since, state.attached, state.lent) = (0, None, (0, u64::MAX), false);
            own.settle(&mut state);
            drop(state);
            if whole.is_err() {
                let _ = tell.send(Err("internal error".into()));
            }
            screen
        };
        let thread = std::thread::Builder::new().name("dope-visa".into()).spawn(run).map_err(|e| format!("the thread could not be started: {e}"))?;
        let show = Self {
            shared,
            thread: Some(thread),
            #[cfg(target_os = "macos")]
            card: None,
        };
        told.recv().unwrap_or_else(|_| Err("internal error".into()))?;
        Ok(show)
    }

    /// Changes player, and waits until the previous one is no longer used.
    ///
    /// # Safety
    /// `player` is null or from `dope_new`, and is not freed before it has been replaced.
    pub unsafe fn set_player(&self, player: *mut Handle) {
        let old = std::mem::replace(&mut self.shared.state().player, Shown(player));
        if old.0 != player {
            // SAFETY: both are still alive, according to the promise.
            unsafe {
                c::set_waker(old.0, None);
                c::set_waker(player, Some(self.shared.clone()));
            }
        }
        self.shared.change(|s| {
            (s.redraw, s.since) = (true, None);
            s.forget();
        });
        let state = self.shared.state();
        drop(self.shared.settled.wait_while(state, |s| !old.0.is_null() && old.0 != player && s.held == old));
    }

    /// Changes window, or lets go of it with zero. True when the previous one is no longer used.
    pub fn set_window(&self, window: usize, most: Duration) -> bool {
        self.shared.change(|s| {
            s.window = (window, s.window.1 + 1);
            s.redraw = true;
            s.forget();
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
            s.asked |= s.target != new;
            s.target = new;
        });
    }

    pub fn set_black(&self, on: bool) {
        self.shared.change(|s| {
            s.redraw |= s.black != on;
            s.black = on;
        });
    }

    pub fn set_hdr(&self, on: bool) {
        self.shared.change(|s| {
            s.redraw |= s.hdr != on;
            s.hdr = on;
        });
    }

    pub fn redraw(&self) {
        self.shared.change(|s| (s.redraw, s.asked) = (true, true));
    }

    /// Nothing is drawn after this, if the answer is true. Otherwise the picture was not finished in time.
    pub fn pause(&self, most: Duration) -> bool {
        let mut state = self.shared.state();
        state.pauses += 1; // First, so that no new picture starts.
        if state.lent {
            state.changed = true;
            self.shared.woken.notify_one();
        }
        let (mut state, late) = self.shared.settled.wait_timeout_while(state, most, |s| s.drawing || s.lent).unwrap_or_else(PoisonError::into_inner);
        if late.timed_out() {
            state.pauses -= 1;
        }
        !late.timed_out()
    }

    pub fn resume(&self) {
        self.shared.change(|s| {
            s.pauses = s.pauses.saturating_sub(1);
            // The pause was the program's own, and is not counted as a late picture.
            (s.redraw, s.asked) = (true, true);
            s.forget();
        });
    }

    /// The worst since someone last asked.
    pub fn numbers(&self) -> Numbers {
        let mut state = self.shared.state();
        let waiting_ms = state.since.map_or(0.0, |since| ms(since.elapsed()));
        let n = &mut state.numbers;
        let now = Numbers { waiting_ms, ..*n };
        *n = Numbers { shown: n.shown, drawn: n.drawn, running: n.running, hdr: n.hdr, ..Numbers::default() };
        now
    }
}

impl Drop for Show {
    fn drop(&mut self) {
        // SAFETY: null is no player, and the previous one is still alive.
        unsafe { self.set_player(null_mut()) };
        self.shared.change(|s| s.quit = true);
        // The context is released here and not in the thread: on a Mac it belongs to the window's thread.
        drop(self.thread.take().map(JoinHandle::join));
    }
}

fn ms(time: Duration) -> f64 {
    time.as_secs_f64() * 1e3
}

/// Moves over to the window the program wants, if it has been changed.
fn attach(shared: &Shared, screen: &mut dyn Screen) {
    let state = shared.state();
    let (window, attached) = (state.window, state.attached);
    drop(state);
    if window != attached {
        screen.window(window.0);
        let mut state = shared.state();
        // Nothing has been drawn in the new one yet.
        (state.attached, state.numbers.hdr) = (window, 0);
        drop(state);
        shared.settled.notify_all();
    }
}

/// The window is lent to whoever draws the copy-protected picture in this player.
struct Loan {
    stage: Stage,
    player: Shown,
}

impl Loan {
    /// We exist for this player, so it is worth waiting for the window.
    fn offer(shared: &Arc<Shared>, player: Shown) -> Option<Stage> {
        // SAFETY: the player is `held`.
        let stage = unsafe { c::stage(player.0) }?;
        let shared = Arc::downgrade(shared);
        stage.offer(Some(Arc::new(move || {
            if let Some(shared) = shared.upgrade() {
                shared.wake();
            }
        })));
        Some(stage)
    }
}

/// Takes back the window, and draws in it ourselves again.
fn reclaim(shared: &Shared, screen: &mut dyn Screen, loan: Loan) {
    loan.stage.take_back();
    screen.window(shared.state().attached.0);
    let mut state = shared.state();
    (state.lent, state.redraw) = (false, true);
    shared.settled.notify_all();
}

fn serve(shared: &Arc<Shared>, screen: &mut dyn Screen, tell: &mpsc::Sender<Result<(), String>>) {
    attach(shared, screen);
    if screen.paints() {
        let _ = tell.send(Ok(()));
        draw_all(shared, screen, None);
        // It may have handed over to OpenGL.
        if screen.paints() || shared.state().quit {
            screen.leave();
            return;
        }
    }
    let made = if screen.begin() {
        // SAFETY: the context is current.
        let made = catch_unwind(AssertUnwindSafe(|| unsafe { Renderer::new(&|name| screen.address(name)) }));
        screen.end();
        made.unwrap_or_else(|_| Err("internal error".into()))
    } else {
        Err("the context could not be used".into())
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
    let whole = catch_unwind(AssertUnwindSafe(|| draw_all(shared, screen, Some(&mut renderer))));
    // What the renderer has on the GPU can only be released with the context current.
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

fn draw_all(shared: &Arc<Shared>, screen: &mut dyn Screen, mut renderer: Option<&mut Renderer>) {
    // When the thread should have woken for the next picture.
    let mut wanted: Option<Instant> = None;
    // Nothing could be shown since then.
    let mut failing: Option<Instant> = None;
    // When the picture waiting to be drawn was to be shown.
    let mut aim: Option<Instant> = None;
    // The player we have offered the window, and whether it has it.
    let mut offered: Option<(Shown, Stage)> = None;
    let mut loan: Option<Loan> = None;
    // Since then a new picture has been waiting for the screen to accept it.
    let mut stuck: Option<Instant> = None;
    // As `Screen::eased` said last, and the player that has been told how it is drawn.
    let (mut eased, mut told) = (false, None);
    loop {
        let mut state = shared.state();
        let over = |l: &mut Loan| state.quit || state.black || state.pauses > 0 || state.window != state.attached || state.player != l.player || !l.stage.wants();
        if let Some(loan) = loan.take_if(over) {
            // Whoever changes player or window waits for us while the decoder lets go of it.
            drop(state);
            reclaim(shared, screen, loan);
            continue;
        }
        shared.settle(&mut state);
        if let Some((_, stage)) = offered.take_if(|o| state.quit || o.0 != state.player) {
            stage.offer(None);
        }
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
        let whole = state.window.0 != 0 && state.pauses == 0 && !state.black;
        drop(state);
        if screen.lends() && !player.0.is_null() {
            if offered.is_none() {
                offered = Loan::offer(shared, player).map(|stage| (player, stage));
            }
            if let Some((_, stage)) = offered.as_ref().filter(|o| whole && loan.is_none() && o.1.wants()) {
                screen.window(0);
                let mut state = shared.state();
                state.lent = true;
                stage.lend(state.attached.0);
                loan = Some(Loan { stage: stage.clone(), player });
            }
        }

        if told != Some(player)
            && let Some(way) = screen.way()
            // SAFETY: as below.
            && unsafe { c::drawn_with(player.0, way) }
        {
            told = Some(player);
        }
        // SAFETY: `held` makes whoever changes player wait.
        let due = unsafe { c::due(player.0, Some(&shared.sight)) };
        let now = Instant::now();
        let woke = wanted.take();
        let late = woke.map_or(Duration::ZERO, |wanted| now.saturating_duration_since(wanted));
        let mut state = shared.state();
        match due {
            Some(Ok(picture)) => {
                state.redraw = true;
                if picture {
                    state.since.get_or_insert(now);
                    aim = Some(woke.unwrap_or(now).min(now));
                }
            }
            Some(Err(_)) | None => {}
        }
        if loan.is_some() {
            // The system has already shown the picture. We only count it, and do not know how it looks.
            (state.redraw, state.numbers.hdr) = (false, 0);
            if let Some(since) = state.since.take() {
                let zero = Duration::ZERO;
                let mark = Mark { wanted: aim.take().unwrap_or(since), late, begun: now, lock: zero, draw: zero, swap: zero, upload: zero, handed: now, seen: None, era: state.era };
                state.tally(&mark);
            }
        }
        let mut wait = match due {
            Some(Ok(_)) => Duration::ZERO,
            Some(Err(wait)) => wait.min(LONG),
            None => LONG,
        };
        let open = |s: &State| s.pauses == 0 && !s.quit && s.window.0 != 0 && s.window == s.attached && s.target.size.iter().all(|&v| v > 0);
        // The screen is asked only when something is to be drawn, so that what the program asked for is not lost.
        let mut can = state.redraw && open(&state);
        if can {
            let fresh = state.since.is_some() && !state.black;
            if let Err(most) = screen.ready(std::mem::take(&mut state.asked), fresh) {
                (can, wait) = (false, wait.min(most));
                stuck = stuck.or(Some(now)).filter(|_| fresh);
            }
        }
        if !can {
            shared.settle(&mut state);
            if !wait.is_zero() {
                wanted = Some(now + wait);
                drop(shared.woken.wait_timeout_while(state, wait, |s| !s.changed));
                if wanted.is_some_and(|w| w > Instant::now()) {
                    wanted = None; // Woken by something else.
                }
            }
            continue;
        }
        // What changes from now on is drawn once more.
        state.redraw = false;
        let hidden = state.black;
        drop(state);
        // The player's lock can be taken for a while. A pause must not have to wait for it.
        // SAFETY: as above.
        let picture = unsafe { c::showing(if hidden { null_mut() } else { player.0 }, Some(&shared.sight)) };
        let mut state = shared.state();
        if !open(&state) {
            state.redraw = true;
            continue;
        }
        state.drawing = true;
        let (target, since, era, hdr) = (state.target, state.since, state.era, state.hdr);
        drop(state);

        let begun = Instant::now();
        screen.hdr(hdr);
        screen.size(target.size);
        screen.picture(picture.picture());
        let bright = picture.picture().is_some_and(|p| p.format.colours().transfer != Transfer::Sdr);
        // True when it is time to give up.
        let mut failed = || {
            let mut state = shared.state();
            state.redraw = true;
            shared.settle(&mut state);
            drop(shared.woken.wait_timeout_while(state, AGAIN, |s| !s.changed));
            failing.get_or_insert(begun).elapsed() > HOPELESS
        };
        let wanted_at = aim.take().unwrap_or(begun);
        let Some(renderer) = renderer.as_deref_mut() else {
            let zero = Duration::ZERO;
            // Counted only when it is a picture from the film that has waited.
            let waited = stuck.filter(|_| since.is_some()).map_or(zero, |stuck| begun.saturating_duration_since(stuck));
            let mark = Mark { wanted: wanted_at, late, begun, lock: zero, draw: zero, swap: waited, upload: zero, handed: begun, seen: None, era };
            let painted = screen.paint(picture, mark, since.is_some() && !hidden);
            if painted == Painted::Failed {
                if failed() || !screen.paints() {
                    return;
                }
                continue;
            }
            failing = None;
            if screen.eased() != eased {
                eased = !eased;
                // SAFETY: the player is alive, because it is `held`.
                unsafe { c::drawn_simply(player.0, eased) };
            }
            if painted == Painted::Done {
                // SAFETY: the player is alive, because it is `held`.
                unsafe { c::handed(player.0) };
            }
            if painted != Painted::Done {
                // SAFETY: as above.
                unsafe { c::refused(player.0, painted == Painted::Gone) };
            }
            let mut state = shared.state();
            if painted != Painted::Done {
                state.redraw = true;
                if state.since.is_some() {
                    aim = Some(wanted_at); // It is still to be seen then.
                    stuck = stuck.filter(|_| since.is_some()).or(Some(begun));
                }
                continue;
            }
            stuck = None;
            state.numbers.drawn += 1;
            state.numbers.hdr = (bright && screen.wide()).into();
            if since.is_some() {
                state.since = None;
                if hidden {
                    state.forget();
                }
            }
            continue;
        };
        if !screen.begin() {
            if failed() {
                return;
            }
            continue;
        }
        renderer.set_hdr(screen.wide());
        let locked = Instant::now();
        let (framebuffer, turned) = screen.aim(renderer, picture.picture(), (target.framebuffer, target.turned));
        // SAFETY: the context is current, and the player is alive.
        unsafe { c::paint(renderer, if hidden { null_mut() } else { player.0 }, picture, framebuffer, target.size, turned) };
        let drawn = Instant::now();
        let wide = bright && renderer.hdr();
        let upload = renderer.take_upload_time();
        let fine = screen.swap();
        // SAFETY: as above.
        unsafe { c::swapped(player.0) };
        let shown = Instant::now();
        // SAFETY: as above.
        if fine && !hidden && let Some(next) = unsafe { c::upcoming(player.0) } {
            renderer.prepare(&next);
        }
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
        state.numbers.hdr = wide.into();
        if since.is_some() && hidden {
            state.since = None;
            state.forget();
        } else if since.is_some() {
            state.since = None;
            let mark = Mark {
                wanted: wanted_at, late, begun, lock: locked - begun, draw: drawn - locked, swap: shown - drawn, upload, handed: shown, seen: None, era: state.era,
            };
            state.tally(&mark);
        }
    }
}

/// The time to request for a picture. The previous one may have a time that has not come yet, and could
/// otherwise appear after the black, the new film or the overlay that was drawn after it.
#[cfg(any(test, target_os = "macos"))]
fn in_turn(last: &mut Option<Instant>, at: Option<Instant>) -> Option<Instant> {
    *last = at.max(*last);
    *last
}

/// One lock for all contexts in the program, which may be taken and released in different calls. Apple's
/// contexts cannot stand two of them swapping buffer or changing size at the same time.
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

/// From C, or nothing.
///
/// # Safety
/// `show` is null or from `Show::new` in a `Box`, and not freed.
pub(crate) unsafe fn of<'a>(show: *const Show) -> Option<&'a Show> {
    // SAFETY: according to the above.
    NonNull::new(show.cast_mut()).map(|show| unsafe { show.as_ref() })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};

    /// A screen that draws by itself, like Metal on a Mac.
    #[derive(Default)]
    struct Told {
        full: AtomicBool,
        hidden: AtomicBool,
        broken: AtomicBool,
        asked: AtomicUsize,
        painted: AtomicUsize,
        shared: Mutex<Option<Arc<Shared>>>,
    }

    struct Fake(Arc<Told>);

    impl Screen for Fake {
        fn address(&self, _: &CStr) -> *const c_void {
            unreachable!()
        }
        fn begin(&mut self) -> bool {
            unreachable!()
        }
        fn swap(&mut self) -> bool {
            unreachable!()
        }
        fn end(&mut self) {}
        fn leave(&mut self) {}
        fn paints(&self) -> bool {
            true
        }
        fn meet(&mut self, shared: &Arc<Shared>) {
            *self.0.shared.lock().unwrap() = Some(shared.clone());
        }
        fn ready(&mut self, asked: bool, _: bool) -> Result<(), Duration> {
            self.0.asked.fetch_add(asked.into(), SeqCst);
            if self.0.full.load(SeqCst) { Err(LONG) } else { Ok(()) }
        }
        fn paint(&mut self, _: Showing, _: Mark, fresh: bool) -> Painted {
            assert!(!fresh, "utan spelare finns ingen ny bild");
            if self.0.broken.load(SeqCst) {
                return Painted::Failed;
            }
            if self.0.hidden.load(SeqCst) {
                self.0.full.store(true, SeqCst);
                return Painted::Later;
            }
            self.0.painted.fetch_add(1, SeqCst);
            Painted::Done
        }
    }

    fn until(what: &str, most: u64, done: impl Fn() -> bool) {
        let end = Instant::now() + Duration::from_secs(most);
        while !done() {
            assert!(Instant::now() < end, "{what}");
            std::thread::sleep(Duration::from_millis(1));
        }
    }

    #[test]
    fn ingen_bild_begars_fore_den_forra() {
        let now = Instant::now();
        let at = |ms| Some(now + Duration::from_millis(ms));
        let mut last = None;
        assert_eq!(in_turn(&mut last, None), None, "så fort det går");
        assert_eq!(in_turn(&mut last, at(25)), at(25));
        assert_eq!(in_turn(&mut last, None), at(25), "det svarta får vänta på bilden före");
        assert_eq!(in_turn(&mut last, at(20)), at(25), "en ny film eller ett hopp");
        assert_eq!(in_turn(&mut last, at(45)), at(45));
    }

    #[test]
    fn en_skarm_som_ritar_sjalv_far_vanta_pa_en_yta() {
        let told = Arc::new(Told::default());
        let show = Show::on(Box::new(Fake(told.clone())), 1).unwrap();
        let painted = || told.painted.load(SeqCst);
        std::thread::sleep(Duration::from_millis(30));
        assert_eq!(painted(), 0, "ingen storlek än");
        show.set_target(0, 64, 36, false);
        until("den första", 2, || painted() == 1);
        assert_eq!(told.asked.load(SeqCst), 1);

        // All surfaces are taken: nothing is drawn, and whoever wakes gets it done.
        told.full.store(true, SeqCst);
        show.redraw();
        until("frågan", 2, || told.asked.load(SeqCst) == 2);
        assert!(show.pause(Duration::from_secs(1)));
        show.resume();
        std::thread::sleep(Duration::from_millis(50));
        assert_eq!(painted(), 1);
        told.full.store(false, SeqCst);
        told.shared.lock().unwrap().as_ref().unwrap().wake();
        until("den andra", 2, || painted() == 2);

        // A hidden window is not an error, however long it is hidden.
        told.hidden.store(true, SeqCst);
        show.redraw();
        until("dolt", 2, || told.full.load(SeqCst));
        std::thread::sleep(HOPELESS + Duration::from_millis(300));
        assert_eq!(show.numbers().running, 1);
        (told.hidden.store(false, SeqCst), told.full.store(false, SeqCst));
        show.redraw();
        until("syns igen", 2, || painted() == 3);
        assert_eq!((show.numbers().drawn, show.numbers().shown), (3, 0));

        // But a GPU that cannot draw is.
        told.broken.store(true, SeqCst);
        show.redraw();
        until("tråden slutar", 8, || show.numbers().running == 0);
    }

    /// A screen that lends out its window, as on Android.
    struct Lender(Arc<Mutex<Vec<usize>>>, Arc<AtomicUsize>);

    impl Screen for Lender {
        fn address(&self, _: &CStr) -> *const c_void {
            unreachable!()
        }
        fn begin(&mut self) -> bool {
            unreachable!()
        }
        fn swap(&mut self) -> bool {
            unreachable!()
        }
        fn end(&mut self) {}
        fn leave(&mut self) {}
        fn paints(&self) -> bool {
            true
        }
        fn lends(&self) -> bool {
            true
        }
        fn window(&mut self, window: usize) {
            self.0.lock().unwrap().push(window);
        }
        fn paint(&mut self, _: Showing, _: Mark, _: bool) -> Painted {
            assert_ne!(self.0.lock().unwrap().last(), Some(&0), "ritar i ett utlånat fönster");
            self.1.fetch_add(1, SeqCst);
            Painted::Done
        }
    }

    #[test]
    fn fonstret_lanas_ut_till_det_kopieringsskyddade() {
        let (windows, painted) = (Arc::new(Mutex::new(Vec::new())), Arc::new(AtomicUsize::new(0)));
        // SAFETY: the player is freed last, after the display.
        unsafe {
            let player = c::dope_new(c"null".as_ptr());
            let stage = c::stage(player).unwrap();
            let show = Show::on(Box::new(Lender(windows.clone(), painted.clone())), 5).unwrap();
            show.set_target(0, 64, 36, false);
            show.set_player(player);
            until("det vanliga", 2, || painted.load(SeqCst) > 0);
            // A decoder that lets go of the window as soon as someone wants it back, and takes it again.
            let (quit, had) = (Arc::new(AtomicBool::new(false)), Arc::new(Mutex::new(Vec::new())));
            let decoder = std::thread::spawn({
                let (stage, quit, had) = (stage.clone(), quit.clone(), had.clone());
                move || {
                    let _want = stage.want();
                    while let Some(grip) = stage.take(&|| quit.load(SeqCst)).unwrap() {
                        had.lock().unwrap().push(grip.window);
                        while !grip.is_revoked() && !quit.load(SeqCst) {
                            std::thread::sleep(Duration::from_millis(1));
                        }
                    }
                }
            });
            let times = |n: usize| until("lånet", 5, || had.lock().unwrap().len() == n);
            times(1);
            assert_eq!(windows.lock().unwrap().last(), Some(&0));
            // Whoever pauses has to wait until the window is back, and the black we draw ourselves.
            assert!(show.pause(Duration::from_secs(3)));
            assert_eq!(windows.lock().unwrap().last(), Some(&5));
            show.resume();
            times(2);
            let before = painted.load(SeqCst);
            show.set_black(true);
            until("det svarta", 3, || painted.load(SeqCst) > before);
            show.set_black(false);
            times(3);
            // The surface disappears and a new one comes.
            assert!(show.set_window(0, Duration::from_secs(3)));
            assert!(show.set_window(6, Duration::from_secs(3)));
            times(4);
            assert_eq!(*had.lock().unwrap(), [5, 5, 5, 6]);
            // If the protected part ends we draw again, without anyone asking for it.
            let before = painted.load(SeqCst);
            quit.store(true, SeqCst);
            decoder.join().unwrap();
            until("det vanliga igen", 3, || painted.load(SeqCst) > before);
            assert_eq!(windows.lock().unwrap().last(), Some(&6));
            drop(show);
            c::dope_free(player);
        }
    }

    /// A screen with surfaces that sometimes do not exist, and where the request then hangs for a second, as
    /// in Metal.
    struct Slow {
        flight: flight::Flight,
        fetch: Option<flight::Fetch<()>>,
        hidden: Arc<AtomicBool>,
        painted: Arc<AtomicUsize>,
    }

    impl Screen for Slow {
        fn address(&self, _: &CStr) -> *const c_void {
            unreachable!()
        }
        fn begin(&mut self) -> bool {
            unreachable!()
        }
        fn swap(&mut self) -> bool {
            unreachable!()
        }
        fn end(&mut self) {}
        fn leave(&mut self) {}
        fn paints(&self) -> bool {
            true
        }
        fn meet(&mut self, shared: &Arc<Shared>) {
            let (hidden, shared) = (self.hidden.clone(), shared.clone());
            let get = move |_| {
                let gone = hidden.load(SeqCst);
                std::thread::sleep(Duration::from_millis(if gone { 1000 } else { 0 }));
                (!gone).then_some(())
            };
            self.fetch = flight::Fetch::new(get, move || shared.wake()).ok();
        }
        fn ready(&mut self, asked: bool, fresh: bool) -> Result<(), Duration> {
            self.flight.ready(self.fetch.as_ref(), asked, fresh)
        }
        fn paint(&mut self, _: Showing, _: Mark, _: bool) -> Painted {
            match self.fetch.as_ref().unwrap().take(([1, 1], 0), Duration::from_millis(30)) {
                flight::Got::One(()) => {
                    let round = self.flight.left(false);
                    self.flight.back(round, false);
                    self.painted.fetch_add(1, SeqCst);
                    return Painted::Done;
                }
                flight::Got::Late => return Painted::Later,
                flight::Got::Nothing => self.flight.none(),
            }
            Painted::Gone
        }
    }

    /// The request that already hangs may take its second, but nothing more than that.
    #[test]
    fn ett_fonster_som_syns_igen_far_sin_bild() {
        for asks in [true, false] {
            let (hidden, painted) = (Arc::new(AtomicBool::new(true)), Arc::new(AtomicUsize::new(0)));
            let show = Show::on(Box::new(Slow { flight: flight::Flight::new(3), fetch: None, hidden: hidden.clone(), painted: painted.clone() }), 1).unwrap();
            show.set_target(0, 64, 36, false);
            std::thread::sleep(Duration::from_millis(2500));
            show.redraw();
            std::thread::sleep(Duration::from_millis(200));
            assert_eq!(painted.load(SeqCst), 0);
            hidden.store(false, SeqCst);
            if asks {
                show.redraw();
            }
            let begun = Instant::now();
            until("syns igen", 10, || painted.load(SeqCst) > 0);
            println!("bad om det: {asks}, {:?}", begun.elapsed());
            assert!(begun.elapsed() < Duration::from_millis(1500), "{asks}: {:?}", begun.elapsed());
        }
    }

    /// A screen with three surfaces, like a Mac: a thread of its own shows them, says when they were seen
    /// and gives them back. If the window is hidden it does so only sometimes.
    #[cfg(target_os = "linux")]
    struct Covered {
        flight: Arc<Mutex<flight::Flight>>,
        fetch: Option<flight::Fetch<()>>,
        glass: Arc<Glass>,
        shared: Option<Arc<Shared>>,
        thread: Option<JoinHandle<()>>,
    }

    /// A surface handed over: its number, round, when it may be seen, the picture and whether it is new.
    #[cfg(target_os = "linux")]
    type Handed = (u64, u64, Instant, Mark, bool);

    #[cfg(target_os = "linux")]
    #[derive(Default)]
    struct Glass {
        /// This many surfaces are out, and those that are handed over.
        out: Mutex<(usize, std::collections::VecDeque<Handed>)>,
        free: Condvar,
        hidden: AtomicBool,
        quit: AtomicBool,
        /// It takes the computer this many ms to draw.
        work: AtomicUsize,
    }

    #[cfg(target_os = "linux")]
    impl Glass {
        fn run(&self, shared: &Shared, flight: &Mutex<flight::Flight>) {
            // The gaps in a hidden window, in ms, from a real playback log.
            let mut gaps = [325, 1467, 60, 996, 90, 1004].into_iter().cycle();
            let mut next = Instant::now();
            while !self.quit.load(SeqCst) {
                std::thread::sleep(Duration::from_millis(8));
                let hidden = self.hidden.load(SeqCst);
                let now = Instant::now();
                if hidden && now < next {
                    continue;
                }
                next = now + Duration::from_millis(if hidden { gaps.next().unwrap() } else { 0 });
                let mut out = self.out.lock().unwrap();
                let ready = out.1.iter().take_while(|s| s.2 <= now).count();
                let taken: Vec<Handed> = out.1.drain(..if hidden { ready } else { ready.min(1) }).collect();
                out.0 -= taken.len();
                drop(out);
                self.free.notify_all();
                let last = taken.last().map(|s| s.0);
                for (surface, round, _, mark, fresh) in taken {
                    let wake = flight.lock().unwrap().back(round, true);
                    shared.told(surface, &Mark { seen: (Some(surface) == last).then_some(now), ..mark }, fresh);
                    if wake {
                        shared.wake();
                    }
                }
            }
        }
    }

    #[cfg(target_os = "linux")]
    impl Screen for Covered {
        fn address(&self, _: &CStr) -> *const c_void {
            unreachable!()
        }
        fn begin(&mut self) -> bool {
            unreachable!()
        }
        fn swap(&mut self) -> bool {
            unreachable!()
        }
        fn end(&mut self) {}
        fn leave(&mut self) {
            self.glass.quit.store(true, SeqCst);
            self.thread.take().unwrap().join().unwrap();
        }
        fn paints(&self) -> bool {
            true
        }
        fn meet(&mut self, shared: &Arc<Shared>) {
            self.shared = Some(shared.clone());
            let (glass, own) = (self.glass.clone(), shared.clone());
            let get = move |_| {
                let (mut out, late) = glass.free.wait_timeout_while(glass.out.lock().unwrap(), Duration::from_secs(1), |out| out.0 >= 3).unwrap();
                out.0 += usize::from(!late.timed_out());
                (!late.timed_out()).then_some(())
            };
            self.fetch = flight::Fetch::new(get, move || own.wake()).ok();
            let (glass, shared, flight) = (self.glass.clone(), shared.clone(), self.flight.clone());
            self.thread = Some(std::thread::spawn(move || glass.run(&shared, &flight)));
        }
        fn ready(&mut self, asked: bool, fresh: bool) -> Result<(), Duration> {
            self.flight.lock().unwrap().ready(self.fetch.as_ref(), asked, fresh)
        }
        fn paint(&mut self, _: Showing, mut mark: Mark, fresh: bool) -> Painted {
            match self.fetch.as_ref().unwrap().take(([1, 1], 0), Duration::from_millis(30)) {
                flight::Got::One(()) => {
                    std::thread::sleep(Duration::from_millis(self.glass.work.load(SeqCst) as u64));
                    mark.handed = Instant::now();
                    let due = mark.wanted + Duration::from_millis(25);
                    let shared = self.shared.as_ref().unwrap();
                    let surface = shared.sight().left(Some(due), mark.handed);
                    shared.sight().drawn(surface, Some(mark.handed));
                    let round = self.flight.lock().unwrap().left(true);
                    self.glass.out.lock().unwrap().1.push_back((surface, round, due.max(mark.handed), mark, fresh));
                    return Painted::Done;
                }
                flight::Got::Late => return Painted::Later,
                flight::Got::Nothing => self.flight.lock().unwrap().none(),
            }
            Painted::Gone
        }
    }

    /// The whole way with a real player: hidden, visible and hidden again. What a slow computer drops
    /// while the window is visible is counted, and the sound and the film go on all the time.
    #[cfg(target_os = "linux")]
    #[test]
    fn ett_gomt_fonster_tappar_inget_och_ger_inget_glapp() {
        let film = common::Temp::with("gomt.ts", &common::ffmpeg(&["-f", "lavfi", "-i", "testsrc2=s=64x36:r=50,format=yuv420p", "-t", "40", "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts"], &[]));
        let address = std::ffi::CString::new(film.0.clone()).unwrap();
        let glass = Arc::new(Glass::default());
        let screen = Covered { flight: Arc::new(Mutex::new(flight::Flight::new(3))), fetch: None, glass: glass.clone(), shared: None, thread: None };
        let show = Show::on(Box::new(screen), 1).unwrap();
        show.set_target(0, 64, 36, false);
        // SAFETY: the player is freed last, when the display has replaced it.
        unsafe {
            let player = c::dope_new(c"finnsinte".as_ptr());
            show.set_player(player);
            assert_eq!(c::dope_open(player, address.as_ptr()), 0);
            std::thread::sleep(Duration::from_secs(1));
            let state = || {
                let mut out = std::mem::zeroed();
                c::dope_get_state(player, &mut out);
                out
            };
            let part = |what: &str, hidden: bool, work: usize, seconds: u64| {
                (glass.hidden.store(hidden, SeqCst), glass.work.store(work, SeqCst));
                std::thread::sleep(Duration::from_millis(100));
                (show.numbers(), std::thread::sleep(Duration::from_secs(seconds)));
                // What the screen does now belongs to the next part, and what is waiting for an answer to this one.
                (glass.hidden.store(false, SeqCst), glass.work.store(0, SeqCst));
                let longest = show.numbers().longest_ms;
                std::thread::sleep(Duration::from_millis(1600));
                let now: c::State = state();
                let counts = [now.dropped, show.shared.sight().spared, now.shown, now.stalls];
                println!("{what}: tappade, gömda, framsläppta och stopp hittills {counts:?}, längsta glapp {longest:.0} ms");
                (counts, longest)
            };
            let (seen, _) = part("syns", false, 0, 2);
            let (gone, worst) = part("gömt", true, 0, 7);
            let (slow, _) = part("syns, långsam dator", false, 45, 3);
            let (again, _) = part("gömt igen", true, 0, 7);
            show.set_player(null_mut());
            c::dope_free(player);
            let more = |a: [u64; 4], b: [u64; 4]| [0, 1, 2, 3].map(|n| b[n] - a[n]);
            let (gone, slow, again) = (more(seen, gone), more(gone, slow), more(slow, again));
            assert!(gone[1] >= 5 && gone[0] <= 3 + gone[1] / 4 && worst < 300.0, "gömt: {gone:?}, {worst}");
            assert!(slow[0] > 40 && slow[1] == 0, "syns: {slow:?}");
            assert!(again[1] >= 5 && again[0] <= 3 + again[1] / 4, "gömt igen: {again:?}");
            // 8.7 s of the film, at 50 pictures per second, although almost nothing could be shown.
            assert!(gone[2] > 400 && gone[3] == 0, "filmen stod still: {gone:?}");
        }
    }

    /// A picture seen after a change is counted, but not the time since the previous one.
    #[test]
    fn en_sen_bild_raknas_inte_till_det_nya() {
        let show = Show::on(Box::new(Fake(Arc::default())), 1).unwrap();
        let start = Instant::now();
        let zero = Duration::ZERO;
        let mark = |ms: u64, era: u64| {
            let seen = Some(start + Duration::from_millis(ms));
            Mark { wanted: start, late: zero, begun: start, lock: zero, draw: zero, swap: Duration::from_millis(3), upload: zero, handed: start, seen, era }
        };
        show.shared.seen(&mark(0, 0));
        show.shared.seen(&mark(25, 0));
        let now = show.numbers();
        assert_eq!((now.shown, now.longest_ms, now.swap_ms), (2, 25.0, 3.0));
        show.resume(); // Everything before a pause is forgotten.
        show.shared.seen(&mark(900, 0));
        show.shared.seen(&mark(1000, 1));
        show.shared.seen(&mark(1020, 1));
        let now = show.numbers();
        assert_eq!((now.shown, now.longest_ms), (5, 20.0));
    }
}
