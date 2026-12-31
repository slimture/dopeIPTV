//! The display on its own thread (`dope_show`), with a real player and Mesa's software instead of a
//! screen. What is specific to a Mac is tested in `visning_mac.rs`.
#![cfg(all(feature = "prov", target_os = "linux"))]
use dopeplayer::show::{Numbers, Screen, Show, lock, unlock};
use std::ffi::{CStr, CString, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering::SeqCst};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

mod common;
use common::{Temp, ffmpeg};

#[link(name = "EGL")]
unsafe extern "C" {
    fn eglGetPlatformDisplay(platform: u32, native: *const c_void, attributes: *const isize) -> *mut c_void;
    fn eglInitialize(display: *mut c_void, major: *mut i32, minor: *mut i32) -> u32;
    fn eglBindAPI(api: u32) -> u32;
    fn eglCreateContext(d: *mut c_void, config: *const c_void, share: *const c_void, a: *const i32) -> *mut c_void;
    fn eglMakeCurrent(d: *mut c_void, draw: *const c_void, read: *const c_void, context: *mut c_void) -> u32;
    fn eglDestroyContext(d: *mut c_void, context: *mut c_void) -> u32;
    fn eglGetProcAddress(name: *const c_char) -> *const c_void;
}

type Player = c_void;
// `Show` is only an address to the caller.
#[allow(improper_ctypes)]
unsafe extern "C" {
    fn dope_new(device: *const c_char) -> *mut Player;
    fn dope_free(player: *mut Player);
    fn dope_open(player: *mut Player, address: *const c_char) -> i32;
    fn dope_stop(player: *mut Player);
    fn dope_pause(player: *mut Player, paused: i32);
    fn dope_seek(player: *mut Player, seconds: f64) -> i32;
    fn dope_step(player: *mut Player, forward: i32) -> i32;
    fn dope_set(player: *mut Player, name: *const c_char, value: *const c_char) -> i32;
    fn dope_add_text(player: *mut Player, address: *const c_char, language: *const c_char, name: *const c_char) -> i64;
    fn dope_choose(player: *mut Player, kind: i32, id: i64) -> i32;
    fn dope_wait_frame(player: *mut Player, timeout_ms: i32) -> i32;
    fn dope_overlay(player: *mut Player, id: i32, x: i32, y: i32, w: i32, h: i32, stride: i32, pixels: *const u8) -> i32;
    fn dope_show_player(show: *mut Show, player: *mut Player);
    fn dope_show_size(show: *mut Show, framebuffer: u32, w: i32, h: i32, turned: i32);
    fn dope_show_black(show: *mut Show, on: i32);
    fn dope_show_redraw(show: *mut Show);
    fn dope_show_pause(show: *mut Show, timeout_ms: i32) -> i32;
    fn dope_show_resume(show: *mut Show);
    fn dope_show_get(show: *mut Show, out: *mut Numbers, size: usize);
    fn dope_show_free(show: *mut Show);
}

/// Calls a function in OpenGL with integers and pointers.
macro_rules! gl {
    ($name:literal, $($arg:expr => $kind:ty),*) => {
        // SAFETY: the types follow OpenGL's description, and the context is current.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> u32>(eglGetProcAddress($name.as_ptr()))($($arg),*) }
    };
}

const W: i32 = 64;
const H: i32 = 36;

/// What the test sees of the screen.
#[derive(Default)]
struct Seen {
    /// When the picture was shown, and the color in the middle.
    swaps: Mutex<Vec<(Instant, [u8; 4])>>,
    /// How long a swap takes, in ms.
    slow: AtomicU64,
    /// The context is taken by someone else.
    busy: AtomicBool,
    /// The swap does not work.
    dead: AtomicBool,
    /// The surface accepts HDR.
    wide: AtomicBool,
    inside: AtomicBool,
    left: AtomicBool,
    dropped: AtomicBool,
    /// The thread that draws, in /proc.
    thread: Mutex<String>,
}

impl Seen {
    fn count(&self) -> usize {
        self.swaps.lock().unwrap().len()
    }

    fn last(&self) -> [u8; 4] {
        self.swaps.lock().unwrap().last().map_or([1; 4], |s| s.1)
    }

    fn wait(&self, what: &str, done: impl Fn(&Self) -> bool) {
        let end = Instant::now() + Duration::from_secs(20);
        while !done(self) {
            assert!(Instant::now() < end, "{what}: {} byten, sist {:?}", self.count(), self.last());
            std::thread::sleep(Duration::from_millis(2));
        }
    }
}

/// This thread, in /proc.
fn own_thread() -> String {
    std::fs::read_link("/proc/thread-self").unwrap().to_str().unwrap().into()
}

/// How many times the thread has woken after waiting.
fn woken(thread: &str) -> u64 {
    let status = std::fs::read_to_string(format!("/proc/{thread}/status")).unwrap();
    status.lines().find_map(|l| l.strip_prefix("voluntary_ctxt_switches:")).unwrap().trim().parse().unwrap()
}

/// How often the thread wakes when nothing happens, times per second.
fn rate(what: &str, thread: &str) -> f64 {
    std::thread::sleep(Duration::from_millis(500));
    let (before, at) = (woken(thread), Instant::now());
    std::thread::sleep(Duration::from_secs(2));
    let rate = (woken(thread) - before) as f64 / at.elapsed().as_secs_f64();
    println!("{what}: vaknar {rate:.1} gånger i sekunden");
    rate
}

struct Offscreen {
    display: *mut c_void,
    context: *mut c_void,
    framebuffer: u32,
    seen: Arc<Seen>,
    /// So that the renderer cannot be created.
    broken: bool,
}

// SAFETY: the context is current in one thread at a time.
unsafe impl Send for Offscreen {}

impl Offscreen {
    fn new(seen: &Arc<Seen>, broken: bool) -> Box<Self> {
        // SAFETY: Mesa's mode without a screen, and the list ends with EGL_NONE.
        unsafe {
            let display = eglGetPlatformDisplay(0x31dd, null(), null());
            assert!(eglInitialize(display, null_mut(), null_mut()) != 0 && eglBindAPI(0x30a2) != 0);
            let context = eglCreateContext(display, null(), null(), [0x3098, 4, 0x30fb, 1, 0x30fd, 1, 0x3038].as_ptr());
            assert!(!context.is_null());
            Box::new(Self { display, context, framebuffer: 0, seen: seen.clone(), broken })
        }
    }
}

impl Screen for Offscreen {
    fn address(&self, name: &CStr) -> *const c_void {
        // SAFETY: the name ends with a zero.
        if self.broken { null() } else { unsafe { eglGetProcAddress(name.as_ptr()) } }
    }

    fn wide(&self) -> bool {
        self.seen.wide.load(SeqCst)
    }

    fn begin(&mut self) -> bool {
        if self.seen.busy.load(SeqCst) {
            return false;
        }
        assert!(!self.seen.inside.swap(true, SeqCst));
        *self.seen.thread.lock().unwrap() = own_thread();
        // SAFETY: as above.
        assert!(unsafe { eglBindAPI(0x30a2) != 0 && eglMakeCurrent(self.display, null(), null(), self.context) != 0 });
        if self.framebuffer == 0 {
            let mut buffer = 0;
            gl!(c"glGenFramebuffers", 1 => i32, &mut self.framebuffer => *mut u32);
            gl!(c"glGenRenderbuffers", 1 => i32, &mut buffer => *mut u32);
            gl!(c"glBindRenderbuffer", 0x8d41 => u32, buffer => u32);
            gl!(c"glRenderbufferStorage", 0x8d41 => u32, 0x8058 => u32, 2 * W => i32, 2 * H => i32);
            gl!(c"glBindFramebuffer", 0x8d40 => u32, self.framebuffer => u32);
            gl!(c"glFramebufferRenderbuffer", 0x8d40 => u32, 0x8ce0 => u32, 0x8d41 => u32, buffer => u32);
            assert_eq!(self.framebuffer, 1);
        }
        true
    }

    fn swap(&mut self) -> bool {
        if self.seen.dead.load(SeqCst) {
            return false;
        }
        let mut pixel = [0u8; 4];
        gl!(c"glBindFramebuffer", 0x8d40 => u32, self.framebuffer => u32);
        gl!(c"glReadPixels", W / 2 => i32, H / 2 => i32, 1 => i32, 1 => i32, 0x1908 => u32, 0x1401 => u32, pixel.as_mut_ptr() => *mut u8);
        std::thread::sleep(Duration::from_millis(self.seen.slow.load(SeqCst)));
        self.seen.swaps.lock().unwrap().push((Instant::now(), pixel));
        true
    }

    fn end(&mut self) {
        assert!(self.seen.inside.swap(false, SeqCst));
    }

    fn leave(&mut self) {
        // SAFETY: as above.
        unsafe { eglMakeCurrent(self.display, null(), null(), null_mut()) };
        self.seen.left.store(true, SeqCst);
    }
}

impl Drop for Offscreen {
    fn drop(&mut self) {
        // SAFETY: the context is not current after `leave`.
        unsafe { eglDestroyContext(self.display, self.context) };
        self.seen.dropped.store(self.seen.left.load(SeqCst), SeqCst);
    }
}

fn start(seen: &Arc<Seen>) -> *mut Show {
    let show = Box::into_raw(Box::new(Show::new(Offscreen::new(seen, false)).unwrap()));
    // SAFETY: just created.
    unsafe { dope_show_size(show, 1, W, H, 1) };
    show
}

fn numbers(show: *mut Show) -> Numbers {
    let mut out = Numbers::default();
    // SAFETY: `out` is as large as stated.
    unsafe { dope_show_get(show, &mut out, size_of::<Numbers>()) };
    out
}

fn film(color: &str, seconds: u32) -> (Temp, CString) {
    let source = format!("color={color}:s=320x180:r=25,format=yuv420p");
    let film = Temp::with(&format!("visning-{color}.ts"), &ffmpeg(&["-f", "lavfi", "-i", &source, "-t", &seconds.to_string(), "-c:v", "mpeg2video", "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    (film, address)
}

fn red([r, g, b, _]: [u8; 4]) -> bool {
    r > 200 && g < 40 && b < 40
}

fn blue([r, g, b, _]: [u8; 4]) -> bool {
    b > 200 && r < 40 && g < 40
}

#[test]
fn spelar_pausar_och_byter() {
    let (seen, (_one, first), (_two, second)) = (Arc::new(Seen::default()), film("red", 8), film("blue", 8));
    let show = start(&seen);
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let [one, two] = [(); 2].map(|_| dope_new(c"finnsinte".as_ptr()));
        // Black from the start, without a player. Then nothing happens.
        seen.wait("svart", |s| s.count() > 0 && s.last()[..3] == [0; 3]);
        std::thread::sleep(Duration::from_millis(100));
        assert!(seen.count() <= 2, "{} byten utan att något ändras", seen.count());

        assert_eq!(dope_open(one, first.as_ptr()), 0);
        dope_show_player(show, one);
        seen.wait("den röda filmen", |s| red(s.last()));
        numbers(show);
        let (from, at) = (numbers(show).shown, Instant::now());
        std::thread::sleep(Duration::from_secs(1));
        let (now, passed) = (numbers(show), at.elapsed().as_secs_f64());
        println!("{:.1} bilder i sekunden, {now:?}", (now.shown - from) as f64 / passed);
        // A busy computer may drop some, but never show more.
        let shown = (now.shown - from) as f64 / passed;
        assert!((15.0..28.0).contains(&shown) && now.running == 1 && now.longest_ms > 30.0);
        assert!(now.late_ms + now.lock_ms + now.draw_ms + now.swap_ms <= now.longest_ms + 1.0);

        // After a pause nothing is drawn, but the film goes on.
        assert_eq!((dope_show_pause(show, 5000), dope_show_pause(show, 5000)), (1, 1));
        let count = seen.count();
        dope_show_redraw(show);
        dope_show_size(show, 1, W, H - 2, 1);
        std::thread::sleep(Duration::from_millis(300));
        assert_eq!(seen.count(), count, "ritade under en paus");
        assert!(numbers(show).waiting_ms > 150.0, "en bild väntar");
        dope_show_resume(show);
        std::thread::sleep(Duration::from_millis(100));
        assert_eq!(seen.count(), count, "bara den ena pausen är slut");
        dope_show_resume(show);
        seen.wait("efter pausen", |s| s.count() > count + 3 && red(s.last()));

        // The previous one can be released as soon as another has been set.
        assert_eq!(dope_open(two, second.as_ptr()), 0);
        dope_show_player(show, two);
        dope_free(one);
        seen.wait("den blå filmen", |s| blue(s.last()));

        // Black while the player goes on.
        dope_show_black(show, 1);
        seen.wait("det svarta läget", |s| s.last()[..3] == [0; 3]);
        std::thread::sleep(Duration::from_millis(200));
        assert_eq!(seen.last()[..3], [0; 3]);
        dope_show_black(show, 0);
        seen.wait("bilden igen", |s| blue(s.last()));

        dope_show_player(show, null_mut());
        dope_free(two);
        seen.wait("svart igen", |s| s.last()[..3] == [0; 3]);
        dope_show_free(show);
    }
    assert!(seen.dropped.load(SeqCst), "sammanhanget släpps, efter att tråden har lämnat det");
}

/// Only a film in HDR on a surface in HDR is shown as HDR, and that is what the program is told.
#[test]
fn sager_om_bilden_visas_i_hdr() {
    let tags = "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:log-level=error";
    let source = "color=red:s=320x180:r=25,format=yuv420p10le";
    let film_hdr = Temp::with("visning-hdr.ts", &ffmpeg(&["-f", "lavfi", "-i", source, "-t", "20", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", tags, "-f", "mpegts"], &[]));
    let (bright, (_plain, plain)) = (CString::new(film_hdr.0.clone()).unwrap(), film("green", 20));
    let seen = Arc::new(Seen::default());
    let show = start(&seen);
    let told = |what: &str, right: i32| {
        // The first pictures may be of what was before.
        seen.wait(what, |_| numbers(show).hdr == right);
        let count = seen.count();
        seen.wait(what, |s| s.count() > count + 3);
        assert_eq!(numbers(show).hdr, right, "{what}");
        assert_eq!(numbers(show).hdr, right, "{what}: att fråga ändrar inget");
    };
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let player = dope_new(c"finnsinte".as_ptr());
        assert_eq!(dope_open(player, bright.as_ptr()), 0);
        dope_show_player(show, player);
        told("HDR på en vanlig yta", 0);
        seen.wide.store(true, SeqCst);
        told("HDR på en yta i HDR", 1);
        dope_show_black(show, 1);
        seen.wait("svart", |_| numbers(show).hdr == 0);
        dope_show_black(show, 0);
        told("bilden igen", 1);
        // A picture that stands still is still in HDR.
        dope_pause(player, 1);
        std::thread::sleep(Duration::from_millis(300));
        assert_eq!(numbers(show).hdr, 1);
        dope_pause(player, 0);
        assert_eq!(dope_open(player, plain.as_ptr()), 0);
        told("en vanlig film på samma yta", 0);
        assert_eq!(dope_open(player, bright.as_ptr()), 0);
        told("tillbaka", 1);
        dope_show_player(show, null_mut());
        seen.wait("ingen spelare", |_| numbers(show).hdr == 0);
        dope_show_free(show);
        dope_free(player);
    }
}

/// If nothing can be shown the thread ends and says so, instead of staying with a still picture.
#[test]
fn sager_till_nar_inget_gar_att_visa() {
    let seen = Arc::new(Seen::default());
    let show = start(&seen);
    seen.wait("svart", |s| s.count() > 0);
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        // A short while is nothing to care about.
        for fault in [&seen.dead, &seen.busy] {
            fault.store(true, SeqCst);
            dope_show_redraw(show);
            std::thread::sleep(Duration::from_millis(500));
            let count = seen.count();
            fault.store(false, SeqCst);
            seen.wait("igen", |s| s.count() > count);
        }
        assert_eq!(numbers(show).running, 1);
        seen.dead.store(true, SeqCst);
        dope_show_redraw(show);
        let begun = Instant::now();
        seen.wait("slutet", |_| numbers(show).running == 0);
        assert!(begun.elapsed() > Duration::from_secs(4), "{:?}", begun.elapsed());
        dope_show_free(show);
    }
    assert!(seen.dropped.load(SeqCst));
}

/// A sign from another thread shows at once, also when nothing is playing.
#[test]
fn skyltar_och_storlek_utan_bild() {
    let seen = Arc::new(Seen::default());
    let show = start(&seen);
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let player = dope_new(c"finnsinte".as_ptr());
        dope_show_player(show, player);
        seen.wait("svart", |s| s.count() > 0);
        let white = vec![255u8; (W * H * 4) as usize];
        for n in 0..20 {
            let (pixels, wanted) = if n % 2 == 0 { (white.as_ptr(), 255) } else { (null(), 0) };
            assert_eq!(dope_overlay(player, 1, 0, 0, W, H, W * 4, pixels), 0);
            seen.wait("skylten", |s| s.last()[0] == wanted);
        }
        // Whoever changes the size never waits for the drawing.
        seen.slow.store(300, SeqCst);
        dope_show_redraw(show);
        seen.wait("ritningen börjar", |s| s.inside.load(SeqCst));
        let begun = Instant::now();
        for n in 0..100 {
            dope_show_size(show, 1, W + n % 7, H, 1);
            dope_show_redraw(show);
        }
        let took = begun.elapsed();
        assert!(took < Duration::from_millis(150), "storleken väntade i {took:?}");
        // There is one more drawing, not a hundred.
        let count = seen.count();
        std::thread::sleep(Duration::from_millis(1000));
        assert!(seen.count() <= count + 3, "{} ritningar", seen.count() - count);

        // A pause that does not make it in time says so, and then nothing is paused.
        dope_show_redraw(show);
        seen.wait("ritningen börjar", |s| s.inside.load(SeqCst));
        assert_eq!(dope_show_pause(show, 20), 0);
        assert_eq!(dope_show_pause(show, 5000), 1);
        assert!(!seen.inside.load(SeqCst));
        seen.slow.store(0, SeqCst);
        dope_show_resume(show);

        // A context that someone else has at the moment is tried again.
        seen.busy.store(true, SeqCst);
        dope_show_redraw(show);
        std::thread::sleep(Duration::from_millis(60));
        let count = seen.count();
        seen.busy.store(false, SeqCst);
        seen.wait("igen", |s| s.count() > count);
        dope_stop(player);
        // The player can still be attached when the display is released.
        dope_show_free(show);
        dope_overlay(player, 1, 0, 0, W, H, W * 4, white.as_ptr());
        dope_free(player);
    }
}

/// At rest and while paused the thread sleeps, but everything that changes the picture still shows at
/// once.
#[test]
fn sover_tills_nagot_andras() {
    let seen = Arc::new(Seen::default());
    let graph = "color=red:s=320x180:r=25:d=3[a];color=blue:s=320x180:r=25:d=3[b];[a][b]concat,format=yuv420p";
    let film = Temp::with("visning-tva.ts", &ffmpeg(&["-filter_complex", graph, "-c:v", "mpeg2video", "-g", "5", "-f", "mpegts"], &[]));
    let words = Temp::with("visning.srt", b"1\n00:00:00,000 --> 00:00:06,000\nHej\n");
    let [film, words] = [&film, &words].map(|f| CString::new(f.0.clone()).unwrap());
    let show = start(&seen);
    // Without a wake-up it shows only after five seconds.
    let soon = |what: &str, done: &dyn Fn(&Seen) -> bool| {
        let begun = Instant::now();
        seen.wait(what, done);
        println!("{what}: efter {:?}", begun.elapsed());
        assert!(begun.elapsed() < Duration::from_secs(2), "{what}: {:?}", begun.elapsed());
    };
    let mut rates = Vec::new();
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let player = dope_new(c"finnsinte".as_ptr());
        dope_show_player(show, player);
        seen.wait("svart", |s| s.count() > 0);
        let thread = seen.thread.lock().unwrap().clone();
        rates.push(rate("vila", &thread));

        assert_eq!(dope_open(player, film.as_ptr()), 0);
        soon("filmen", &|s| red(s.last()));
        dope_pause(player, 1);
        rates.push(rate("paus", &thread));
        let mut count = seen.count();
        assert_eq!(dope_step(player, 1), 0);
        soon("steget", &|s| s.count() > count);
        assert_eq!(dope_seek(player, 4.0), 0);
        soon("spolningen", &|s| blue(s.last()));
        assert_eq!(dope_step(player, 0), 0);
        std::thread::sleep(Duration::from_millis(500));
        count = seen.count();
        let id = dope_add_text(player, words.as_ptr(), null(), null());
        assert!(id > 0 && dope_choose(player, 2, id) == 0);
        soon("texten", &|s| s.count() > count);
        std::thread::sleep(Duration::from_millis(500));
        count = seen.count();
        assert_eq!(dope_set(player, c"text-size".as_ptr(), c"2".as_ptr()), 0);
        soon("större text", &|s| s.count() > count);
        count = seen.count();
        assert_eq!(dope_choose(player, 2, -2), 0);
        soon("ingen text", &|s| s.count() > count);
        rates.push(rate("paus efteråt", &thread));
        count = seen.count();
        dope_pause(player, 0);
        soon("vidare", &|s| s.count() > count + 5);
        std::thread::sleep(Duration::from_secs(3));
        rates.push(rate("slutet", &thread));
        assert_eq!(dope_seek(player, 0.0), 0);
        soon("från början", &|s| red(s.last()));
        dope_stop(player);
        rates.push(rate("stoppad", &thread));
        assert_eq!(dope_open(player, film.as_ptr()), 0);
        count = seen.count();
        soon("öppnad igen", &|s| s.count() > count + 5);
        dope_show_player(show, null_mut());

        // The same thing for whoever waits themselves.
        dope_pause(player, 1);
        while dope_wait_frame(player, 200) == 1 {}
        let own = own_thread();
        let before = woken(&own);
        assert_eq!(dope_wait_frame(player, 2000), 0);
        println!("dope_wait_frame: vaknar {} gånger på två sekunder", woken(&own) - before);
        rates.push((woken(&own) - before) as f64 / 2.0);
        let address = player as usize;
        let other = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(200));
            dope_pause(address as *mut Player, 0);
        });
        let begun = Instant::now();
        assert_eq!(dope_wait_frame(player, 10_000), 1);
        assert!(begun.elapsed() < Duration::from_secs(2), "{:?}", begun.elapsed());
        other.join().unwrap();
        dope_show_free(show);
        dope_free(player);
    }
    assert!(rates.iter().all(|r| *r < 3.0), "{rates:?}");
}

/// Switches, pauses and signs from many threads at once never get stuck.
#[test]
fn allt_pa_en_gang() {
    struct Shared<T>(*mut T);
    // SAFETY: the header file promises that other threads may call.
    unsafe impl<T> Sync for Shared<T> {}
    let (seen, (_film, address)) = (Arc::new(Seen::default()), film("green", 8));
    let show = Shared(start(&seen));
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let players = [(); 2].map(|_| Shared(dope_new(c"finnsinte".as_ptr())));
        assert!(players.iter().all(|p| dope_open(p.0, address.as_ptr()) == 0));
        let (show, players, end) = (&show, &players, Instant::now() + Duration::from_secs(2));
        std::thread::scope(|scope| {
            scope.spawn(move || {
                for n in 0.. {
                    if Instant::now() > end { break }
                    dope_show_player(show.0, players[n % 2].0);
                }
            });
            scope.spawn(move || {
                while Instant::now() < end {
                    if dope_show_pause(show.0, 1000) == 1 {
                        dope_show_resume(show.0);
                    }
                }
            });
            scope.spawn(move || {
                for n in 0.. {
                    if Instant::now() > end { break }
                    dope_show_size(show.0, 1, W + n % 9, H, 1);
                    dope_overlay(players[0].0, 1, 0, 0, 1, 1, 4, [n as u8; 4].as_ptr());
                }
            });
        });
        let count = seen.count();
        dope_show_redraw(show.0);
        seen.wait("ritar ännu", |s| s.count() > count);
        dope_show_free(show.0);
        players.iter().for_each(|p| dope_free(p.0));
    }
    println!("{} byten", seen.count());
}

#[test]
fn det_som_inte_gar_sager_varfor() {
    let seen = Arc::new(Seen::default());
    let why = Show::new(Offscreen::new(&seen, true)).err().unwrap();
    println!("{why}");
    assert!(!why.is_empty() && seen.dropped.load(SeqCst));
    seen.busy.store(true, SeqCst);
    assert!(Show::new(Offscreen::new(&seen, false)).is_err());
    // SAFETY: zero is fine everywhere.
    unsafe {
        dope_show_player(null_mut(), null_mut());
        dope_show_size(null_mut(), 0, 1, 1, 1);
        dope_show_redraw(null_mut());
        assert_eq!(dope_show_pause(null_mut(), 1), 0);
        dope_show_resume(null_mut());
        dope_show_get(null_mut(), null_mut(), 0);
        dope_show_free(null_mut());
    }
}

#[test]
fn laset_ar_ett_for_alla() {
    assert!(lock(None) && !lock(Some(Duration::from_millis(20))));
    // May be released in another thread.
    std::thread::spawn(unlock).join().unwrap();
    assert!(lock(Some(Duration::ZERO)));
    let other = std::thread::spawn(|| lock(None));
    std::thread::sleep(Duration::from_millis(20));
    unlock();
    assert!(other.join().unwrap());
    unlock();
}
