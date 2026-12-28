//! Visar bilden på en egen tråd, så att programmet runt omkring aldrig står i vägen: ett
//! program i Python har ett lås för allt det gör, och en bild som väntar på det kommer sent.
//!
//! Tråden är densamma på alla system. Det enda som skiljer är `Screen`: hur sammanhanget
//! låses och hur bufferten byts. Beskrivet i `include/dopeplayer.h`, vid `dope_show`.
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
mod dxgi;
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
use crate::video::Picture;
use std::ffi::{CStr, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr::{NonNull, null_mut};
use std::sync::atomic::AtomicU64;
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
    /// Skärmen kan visa HDR, eller inte, från och med nästa bild. Anropas före `size`.
    fn hdr(&mut self, _on: bool) {}
    /// Bilden som ska ritas härnäst, eller inget. Anropas efter `size`.
    fn picture(&mut self, _picture: Option<&Picture>) {}
    /// Sant när ytan tar emot PQ i BT.2020, som i `dope_gl_hdr`. Frågas efter `begin`.
    fn wide(&self) -> bool {
        false
    }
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
    /// Var bilden ska ritas, och om första raden ska ligga överst, när skärmen vill ha den någon
    /// annanstans än i `at`, som för HDR. Får ställa om ritaren. Anropas efter `begin`.
    fn aim(&mut self, _renderer: &mut Renderer, _picture: Option<&Picture>, at: (u32, bool)) -> (u32, bool) {
        at
    }
    /// Visar det som ritades. `false` när det inte gick.
    fn swap(&mut self) -> bool;
    /// Släpper låset. Anropas efter varje `begin` som gick.
    fn end(&mut self);
    /// Tråden slutar, och sammanhanget är inte aktivt någonstans efter det.
    fn leave(&mut self);
    /// Sant när skärmen ritar själv, utan OpenGL: då anropas `paint` i stället för `begin`,
    /// `swap` och `end`.
    fn paints(&self) -> bool {
        false
    }
    /// Den som ska väckas och räkna när en bild har synts. Anropas en gång, först av allt.
    fn meet(&mut self, _shared: &Arc<Shared>) {}
    /// Går det att rita nu? Annars väcker skärmen tråden när det gör det, och den frågar igen senast
    /// efter tiden som ges. `asked`: programmet har bett om en ny bild. `fresh`: det är en ny bild
    /// ur filmen. Får inte vänta.
    fn ready(&mut self, _asked: bool, _fresh: bool) -> Result<(), Duration> {
        Ok(())
    }
    /// Går fönstret att låna ut till systemets avkodare, för det som är kopieringsskyddat?
    fn lends(&self) -> bool {
        false
    }
    /// Ritar och lämnar bilden. Är den ny räknar den som ser den synas `mark`.
    fn paint(&mut self, _picture: Showing, _mark: Mark, _fresh: bool) -> Painted {
        Painted::Failed
    }
}

/// Hur `Screen::paint` gick.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Painted {
    Done,
    /// Ytan är inte här än. Det är inget fel.
    Later,
    /// Det finns ingen yta, som när fönstret är dolt eller täckt. Inte heller det är ett fel.
    Gone,
    Failed,
}

/// En ny bilds väg till skärmen.
#[derive(Clone, Copy, Debug)]
pub struct Mark {
    /// När den skulle visas, enligt spelaren.
    pub wanted: Instant,
    /// Tråden väcktes så mycket för sent.
    pub late: Duration,
    pub begun: Instant,
    pub lock: Duration,
    pub draw: Duration,
    /// Med väntan på en ledig yta, när skärmen ritar själv.
    pub swap: Duration,
    pub upload: Duration,
    /// När vi var klara med den.
    pub handed: Instant,
    /// När den syntes, där systemet säger det.
    pub seen: Option<Instant>,
    era: u64,
}

/// Alla nya bilder, för den som mäter (`tests/fonster_mac.rs`). Annars tom.
pub static MARKS: Mutex<Option<Vec<Mark>>> = Mutex::new(None);

/// Så många bilder aldrig hann ritas medan fönstret var gömt, och räknas därför inte som tappade.
/// För den som mäter.
pub static SKIPPED: AtomicU64 = AtomicU64::new(0);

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
    /// Skärmen kan visa HDR.
    hdr: bool,
    pauses: u32,
    /// Något ska ritas, och något har ändrats sedan tråden tittade.
    redraw: bool,
    changed: bool,
    quit: bool,
    /// Spelaren som tråden använder, och om den ritar just nu.
    held: Shown,
    drawing: bool,
    /// Systemets avkodare har fönstret, och ritar i det.
    lent: bool,
    /// När den bild som väntar på att ritas kom, och när den förra visades.
    since: Option<Instant>,
    last: Option<Instant>,
    /// Ökar varje gång `last` glöms, så att en bild som syns sent inte räknas till det nya.
    era: u64,
    /// Programmet har bett om en ny bild.
    asked: bool,
    numbers: Numbers,
}

impl State {
    fn forget(&mut self) {
        self.last = None;
        self.era += 1;
    }

    /// Räknar en ny bild som har visats.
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

/// Det som programmet och visningstråden delar. Låset hålls aldrig medan något väntar.
pub struct Shared {
    state: Mutex<State>,
    /// Väcker tråden.
    woken: Condvar,
    /// Tråden släppte spelaren, eller slutade rita.
    settled: Condvar,
    /// Det som skärmen säger om varje yta. Tas aldrig samtidigt som `state`.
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

    /// Spelaren har något nytt som inte är en bild, som en skylt.
    pub fn wake(&self) {
        self.change(|_| {});
    }

    /// Bilden som visas ska ritas om. Får komma från vilken tråd som helst.
    #[cfg_attr(all(target_vendor = "apple", not(target_os = "macos")), allow(dead_code))]
    fn again(&self) {
        self.change(|s| s.redraw = true);
    }

    /// En ny bild har synts. Får komma från vilken tråd som helst, också sedan visningen har stängts.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    fn seen(&self, mark: &Mark) {
        self.state().tally(mark);
    }

    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    fn sight(&self) -> MutexGuard<'_, Sight> {
        self.sight.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Systemet säger när en yta syntes, eller att den aldrig gjorde det. `fresh`: den hade en ny bild.
    #[cfg_attr(not(target_os = "macos"), allow(dead_code))]
    fn told(&self, surface: u64, mark: &Mark, fresh: bool) {
        let gone = self.sight().back(surface, mark.seen, Instant::now());
        if gone {
            self.state().last = None; // Fönstret var gömt, och den tiden är inget glapp.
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
    /// Kortet som ritar, när programmet visar i ett CAMetalLayer.
    #[cfg(target_os = "macos")]
    pub(crate) card: Option<crate::apple::objc::Own>,
}

impl Show {
    /// Startar tråden. Felet säger varför det inte gick.
    pub fn new(screen: Box<dyn Screen>) -> Result<Self, String> {
        Self::on(screen, 1)
    }

    /// Som `new`, för system där spelaren själv gör sammanhanget på programmets fönster.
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
            // Går något sönder ska programmet få veta det, och inte vänta för alltid.
            let whole = catch_unwind(AssertUnwindSafe(|| serve(&own, &mut *screen, &tell)));
            let mut state = own.state();
            (state.numbers.running, state.since, state.attached, state.lent) = (0, None, (0, u64::MAX), false);
            own.settle(&mut state);
            drop(state);
            if whole.is_err() {
                let _ = tell.send(Err("internt fel".into()));
            }
            screen
        };
        let thread = std::thread::Builder::new().name("dope-visa".into()).spawn(run).map_err(|e| format!("tråden gick inte att starta: {e}"))?;
        let show = Self {
            shared,
            thread: Some(thread),
            #[cfg(target_os = "macos")]
            card: None,
        };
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
        self.shared.change(|s| {
            (s.redraw, s.since) = (true, None);
            s.forget();
        });
        let state = self.shared.state();
        drop(self.shared.settled.wait_while(state, |s| !old.0.is_null() && old.0 != player && s.held == old));
    }

    /// Byter fönster, eller släpper det med noll. Sant när det förra inte används mer.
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

    /// Inget ritas efter det här, om svaret är sant. Annars hann bilden inte bli klar i tid.
    pub fn pause(&self, most: Duration) -> bool {
        let mut state = self.shared.state();
        state.pauses += 1; // Först, så att ingen ny bild börjar.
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
            // Pausen var programmets egen, och räknas inte som en sen bild.
            (s.redraw, s.asked) = (true, true);
            s.forget();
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

/// Fönstret är utlånat till den som ritar det kopieringsskyddade i den här spelaren.
struct Loan {
    stage: Stage,
    player: Shown,
}

impl Loan {
    /// Vi finns för den här spelaren, så det är värt att vänta på fönstret.
    fn offer(shared: &Arc<Shared>, player: Shown) -> Option<Stage> {
        // SAFETY: spelaren är `held`.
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

/// Tar tillbaka fönstret, och ritar i det själv igen.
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
        screen.leave();
        return;
    }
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
    let whole = catch_unwind(AssertUnwindSafe(|| draw_all(shared, screen, Some(&mut renderer))));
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

fn draw_all(shared: &Arc<Shared>, screen: &mut dyn Screen, mut renderer: Option<&mut Renderer>) {
    // När tråden borde ha vaknat för nästa bild.
    let mut wanted: Option<Instant> = None;
    // Inget har gått att visa sedan dess.
    let mut failing: Option<Instant> = None;
    // När den bild som väntar på att ritas skulle visas.
    let mut aim: Option<Instant> = None;
    // Spelaren som vi har erbjudit fönstret, och om den har det.
    let mut offered: Option<(Shown, Stage)> = None;
    let mut loan: Option<Loan> = None;
    // Sedan dess har en ny bild väntat på att skärmen ska ta emot den.
    let mut stuck: Option<Instant> = None;
    loop {
        let mut state = shared.state();
        let over = |l: &mut Loan| state.quit || state.black || state.pauses > 0 || state.window != state.attached || state.player != l.player || !l.stage.wants();
        if let Some(loan) = loan.take_if(over) {
            // Den som byter spelare eller fönster väntar på oss medan avkodaren släpper det.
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

        // SAFETY: `held` gör att den som byter spelare väntar.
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
            // Systemet har redan visat bilden. Vi räknar den bara.
            state.redraw = false;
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
        // Skärmen frågas bara när något ska ritas, så att det programmet bad om inte går förlorat.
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
        // Sant när det är dags att ge upp.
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
            // Räknas bara när det är en bild ur filmen som har väntat.
            let waited = stuck.filter(|_| since.is_some()).map_or(zero, |stuck| begun.saturating_duration_since(stuck));
            let mark = Mark { wanted: wanted_at, late, begun, lock: zero, draw: zero, swap: waited, upload: zero, handed: begun, seen: None, era };
            let painted = screen.paint(picture, mark, since.is_some() && !hidden);
            if painted == Painted::Failed {
                if failed() {
                    return;
                }
                continue;
            }
            failing = None;
            if painted == Painted::Done {
                // SAFETY: spelaren lever, för den är `held`.
                unsafe { c::handed(player.0) };
            }
            if painted != Painted::Done {
                // SAFETY: som ovan.
                unsafe { c::refused(player.0, painted == Painted::Gone) };
            }
            let mut state = shared.state();
            if painted != Painted::Done {
                state.redraw = true;
                if state.since.is_some() {
                    aim = Some(wanted_at); // Den ska fortfarande synas då.
                    stuck = stuck.filter(|_| since.is_some()).or(Some(begun));
                }
                continue;
            }
            stuck = None;
            state.numbers.drawn += 1;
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
        // SAFETY: sammanhanget är aktivt, och spelaren lever.
        unsafe { c::paint(renderer, if hidden { null_mut() } else { player.0 }, picture, framebuffer, target.size, turned) };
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

/// Tiden att begära för en bild. Den förra kan ha en tid som inte har varit än, och skulle annars
/// kunna komma fram efter det svarta, den nya filmen eller skylten som ritades efter den.
#[cfg(any(test, target_os = "macos"))]
fn in_turn(last: &mut Option<Instant>, at: Option<Instant>) -> Option<Instant> {
    *last = at.max(*last);
    *last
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};

    /// En skärm som ritar själv, som Metal på en Mac.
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

        // Alla ytor är upptagna: inget ritas, och den som väcker får det gjort.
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

        // Ett dolt fönster är inget fel, hur länge det än är dolt.
        told.hidden.store(true, SeqCst);
        show.redraw();
        until("dolt", 2, || told.full.load(SeqCst));
        std::thread::sleep(HOPELESS + Duration::from_millis(300));
        assert_eq!(show.numbers().running, 1);
        (told.hidden.store(false, SeqCst), told.full.store(false, SeqCst));
        show.redraw();
        until("syns igen", 2, || painted() == 3);
        assert_eq!((show.numbers().drawn, show.numbers().shown), (3, 0));

        // Men ett kort som inte kan rita är det.
        told.broken.store(true, SeqCst);
        show.redraw();
        until("tråden slutar", 8, || show.numbers().running == 0);
    }

    /// En skärm som lånar ut sitt fönster, som på Android.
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
        // SAFETY: spelaren släpps sist, efter visningen.
        unsafe {
            let player = c::dope_new(c"null".as_ptr());
            let stage = c::stage(player).unwrap();
            let show = Show::on(Box::new(Lender(windows.clone(), painted.clone())), 5).unwrap();
            show.set_target(0, 64, 36, false);
            show.set_player(player);
            until("det vanliga", 2, || painted.load(SeqCst) > 0);
            // En avkodare som släpper fönstret så fort någon vill ha det tillbaka, och tar det igen.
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
            // Den som pausar får vänta tills fönstret är tillbaka, och det svarta ritar vi själva.
            assert!(show.pause(Duration::from_secs(3)));
            assert_eq!(windows.lock().unwrap().last(), Some(&5));
            show.resume();
            times(2);
            let before = painted.load(SeqCst);
            show.set_black(true);
            until("det svarta", 3, || painted.load(SeqCst) > before);
            show.set_black(false);
            times(3);
            // Ytan försvinner och en ny kommer.
            assert!(show.set_window(0, Duration::from_secs(3)));
            assert!(show.set_window(6, Duration::from_secs(3)));
            times(4);
            assert_eq!(*had.lock().unwrap(), [5, 5, 5, 6]);
            // Slutar det skyddade ritar vi igen, utan att någon ber om det.
            let before = painted.load(SeqCst);
            quit.store(true, SeqCst);
            decoder.join().unwrap();
            until("det vanliga igen", 3, || painted.load(SeqCst) > before);
            assert_eq!(windows.lock().unwrap().last(), Some(&6));
            drop(show);
            c::dope_free(player);
        }
    }

    /// En skärm med ytor som ibland inte finns, och där frågan då hänger en sekund, som i Metal.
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

    /// Frågan som redan hänger får ta sin sekund, men inget mer än den.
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

    /// En skärm med tre ytor, som en Mac: en egen tråd visar dem, säger när de syntes och ger dem
    /// tillbaka. Är fönstret gömt gör den det bara ibland.
    #[cfg(target_os = "linux")]
    struct Covered {
        flight: Arc<Mutex<flight::Flight>>,
        fetch: Option<flight::Fetch<()>>,
        glass: Arc<Glass>,
        shared: Option<Arc<Shared>>,
        thread: Option<JoinHandle<()>>,
    }

    /// En lämnad yta: dess nummer, varv, när den får synas, bilden och om den är ny.
    #[cfg(target_os = "linux")]
    type Handed = (u64, u64, Instant, Mark, bool);

    #[cfg(target_os = "linux")]
    #[derive(Default)]
    struct Glass {
        /// Så många ytor är ute, och de som är lämnade.
        out: Mutex<(usize, std::collections::VecDeque<Handed>)>,
        free: Condvar,
        hidden: AtomicBool,
        quit: AtomicBool,
        /// Så många ms tar det för datorn att rita.
        work: AtomicUsize,
    }

    #[cfg(target_os = "linux")]
    impl Glass {
        fn run(&self, shared: &Shared, flight: &Mutex<flight::Flight>) {
            // Uppehållen i ett gömt fönster, i ms, ur en riktig spellogg.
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

    /// Hela vägen med en riktig spelare: gömt, synligt och gömt igen. Det som en långsam dator tappar
    /// medan fönstret syns räknas, och ljudet och filmen går vidare hela tiden.
    #[cfg(target_os = "linux")]
    #[test]
    fn ett_gomt_fonster_tappar_inget_och_ger_inget_glapp() {
        let film = common::Temp::with("gomt.ts", &common::ffmpeg(&["-f", "lavfi", "-i", "testsrc2=s=64x36:r=50,format=yuv420p", "-t", "40", "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts"], &[]));
        let address = std::ffi::CString::new(film.0.clone()).unwrap();
        let glass = Arc::new(Glass::default());
        let screen = Covered { flight: Arc::new(Mutex::new(flight::Flight::new(3))), fetch: None, glass: glass.clone(), shared: None, thread: None };
        let show = Show::on(Box::new(screen), 1).unwrap();
        show.set_target(0, 64, 36, false);
        // SAFETY: spelaren släpps sist, när visningen har bytt bort den.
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
                // Det som skärmen gör nu hör till nästa del, och det som väntar på svar till den här.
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
            // 8,7 s av filmen, i 50 bilder i sekunden, fast nästan inget gick att visa.
            assert!(gone[2] > 400 && gone[3] == 0, "filmen stod still: {gone:?}");
        }
    }

    /// En bild som syns efter ett byte räknas, men inte tiden sedan den förra.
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
        show.resume(); // Allt före en paus är glömt.
        show.shared.seen(&mark(900, 0));
        show.shared.seen(&mark(1000, 1));
        show.shared.seen(&mark(1020, 1));
        let now = show.numbers();
        assert_eq!((now.shown, now.longest_ms), (5, 20.0));
    }
}
