//! Visningen på egen tråd (`dope_show`), med en riktig spelare och Mesas programvara i
//! stället för en skärm. Det som är eget för en Mac provas i `visning_mac.rs`.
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
// `Show` är bara en adress för den som anropar.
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

/// Anropar en funktion i OpenGL med heltal och pekare.
macro_rules! gl {
    ($name:literal, $($arg:expr => $kind:ty),*) => {
        // SAFETY: typerna följer OpenGL:s beskrivning, och sammanhanget är aktivt.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> u32>(eglGetProcAddress($name.as_ptr()))($($arg),*) }
    };
}

const W: i32 = 64;
const H: i32 = 36;

/// Det som provet ser av skärmen.
#[derive(Default)]
struct Seen {
    /// När bilden visades, och färgen i mitten.
    swaps: Mutex<Vec<(Instant, [u8; 4])>>,
    /// Så länge tar ett byte, i ms.
    slow: AtomicU64,
    /// Sammanhanget är upptaget av någon annan.
    busy: AtomicBool,
    /// Bytet går inte.
    dead: AtomicBool,
    inside: AtomicBool,
    left: AtomicBool,
    dropped: AtomicBool,
    /// Tråden som ritar, i /proc.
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

/// Den här tråden, i /proc.
fn own_thread() -> String {
    std::fs::read_link("/proc/thread-self").unwrap().to_str().unwrap().into()
}

/// Så många gånger har tråden vaknat efter att ha väntat.
fn woken(thread: &str) -> u64 {
    let status = std::fs::read_to_string(format!("/proc/{thread}/status")).unwrap();
    status.lines().find_map(|l| l.strip_prefix("voluntary_ctxt_switches:")).unwrap().trim().parse().unwrap()
}

/// Hur ofta tråden vaknar när inget händer, gånger i sekunden.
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
    /// Så att ritaren inte går att skapa.
    broken: bool,
}

// SAFETY: sammanhanget är aktivt i en tråd i taget.
unsafe impl Send for Offscreen {}

impl Offscreen {
    fn new(seen: &Arc<Seen>, broken: bool) -> Box<Self> {
        // SAFETY: Mesas läge utan skärm, och listan slutar med EGL_NONE.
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
        // SAFETY: namnet slutar med en nolla.
        if self.broken { null() } else { unsafe { eglGetProcAddress(name.as_ptr()) } }
    }

    fn begin(&mut self) -> bool {
        if self.seen.busy.load(SeqCst) {
            return false;
        }
        assert!(!self.seen.inside.swap(true, SeqCst));
        *self.seen.thread.lock().unwrap() = own_thread();
        // SAFETY: som ovan.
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
        // SAFETY: som ovan.
        unsafe { eglMakeCurrent(self.display, null(), null(), null_mut()) };
        self.seen.left.store(true, SeqCst);
    }
}

impl Drop for Offscreen {
    fn drop(&mut self) {
        // SAFETY: sammanhanget är inte aktivt efter `leave`.
        unsafe { eglDestroyContext(self.display, self.context) };
        self.seen.dropped.store(self.seen.left.load(SeqCst), SeqCst);
    }
}

fn start(seen: &Arc<Seen>) -> *mut Show {
    let show = Box::into_raw(Box::new(Show::new(Offscreen::new(seen, false)).unwrap()));
    // SAFETY: nyss skapad.
    unsafe { dope_show_size(show, 1, W, H, 1) };
    show
}

fn numbers(show: *mut Show) -> Numbers {
    let mut out = Numbers::default();
    // SAFETY: `out` är så stor som det sägs.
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
    // SAFETY: enligt huvudfilen, och allt släpps sist.
    unsafe {
        let [one, two] = [(); 2].map(|_| dope_new(c"finnsinte".as_ptr()));
        // Svart från början, utan spelare. Sedan händer inget.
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
        // En upptagen dator får tappa några, men aldrig visa fler.
        let shown = (now.shown - from) as f64 / passed;
        assert!((15.0..28.0).contains(&shown) && now.running == 1 && now.longest_ms > 30.0);
        assert!(now.late_ms + now.lock_ms + now.draw_ms + now.swap_ms <= now.longest_ms + 1.0);

        // Efter en paus ritas inget, men filmen går vidare.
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

        // Den förra går att släppa så fort en annan har satts.
        assert_eq!(dope_open(two, second.as_ptr()), 0);
        dope_show_player(show, two);
        dope_free(one);
        seen.wait("den blå filmen", |s| blue(s.last()));

        // Svart medan spelaren går vidare.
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

/// Går inget att visa slutar tråden och säger det, i stället för att stå kvar med en stilla bild.
#[test]
fn sager_till_nar_inget_gar_att_visa() {
    let seen = Arc::new(Seen::default());
    let show = start(&seen);
    seen.wait("svart", |s| s.count() > 0);
    // SAFETY: enligt huvudfilen, och allt släpps sist.
    unsafe {
        // En kort stund är inget att bry sig om.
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

/// En skylt från en annan tråd syns genast, också när inget spelas.
#[test]
fn skyltar_och_storlek_utan_bild() {
    let seen = Arc::new(Seen::default());
    let show = start(&seen);
    // SAFETY: enligt huvudfilen, och allt släpps sist.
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
        // Den som ändrar storlek väntar aldrig på ritningen.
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
        // Det blir en ritning till, inte hundra.
        let count = seen.count();
        std::thread::sleep(Duration::from_millis(1000));
        assert!(seen.count() <= count + 3, "{} ritningar", seen.count() - count);

        // En paus som inte hinner säger det, och då är inget pausat.
        dope_show_redraw(show);
        seen.wait("ritningen börjar", |s| s.inside.load(SeqCst));
        assert_eq!(dope_show_pause(show, 20), 0);
        assert_eq!(dope_show_pause(show, 5000), 1);
        assert!(!seen.inside.load(SeqCst));
        seen.slow.store(0, SeqCst);
        dope_show_resume(show);

        // Ett sammanhang som någon annan har just då provas igen.
        seen.busy.store(true, SeqCst);
        dope_show_redraw(show);
        std::thread::sleep(Duration::from_millis(60));
        let count = seen.count();
        seen.busy.store(false, SeqCst);
        seen.wait("igen", |s| s.count() > count);
        dope_stop(player);
        // Spelaren kan sitta kvar när visningen släpps.
        dope_show_free(show);
        dope_overlay(player, 1, 0, 0, W, H, W * 4, white.as_ptr());
        dope_free(player);
    }
}

/// I vila och paus sover tråden, men allt som ändrar bilden syns ändå genast.
#[test]
fn sover_tills_nagot_andras() {
    let seen = Arc::new(Seen::default());
    let graph = "color=red:s=320x180:r=25:d=3[a];color=blue:s=320x180:r=25:d=3[b];[a][b]concat,format=yuv420p";
    let film = Temp::with("visning-tva.ts", &ffmpeg(&["-filter_complex", graph, "-c:v", "mpeg2video", "-g", "5", "-f", "mpegts"], &[]));
    let words = Temp::with("visning.srt", b"1\n00:00:00,000 --> 00:00:06,000\nHej\n");
    let [film, words] = [&film, &words].map(|f| CString::new(f.0.clone()).unwrap());
    let show = start(&seen);
    // Utan väckning syns det först efter fem sekunder.
    let soon = |what: &str, done: &dyn Fn(&Seen) -> bool| {
        let begun = Instant::now();
        seen.wait(what, done);
        println!("{what}: efter {:?}", begun.elapsed());
        assert!(begun.elapsed() < Duration::from_secs(2), "{what}: {:?}", begun.elapsed());
    };
    let mut rates = Vec::new();
    // SAFETY: enligt huvudfilen, och allt släpps sist.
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

        // Samma sak för den som väntar själv.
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

/// Byten, pauser och skyltar från många trådar på en gång fastnar aldrig.
#[test]
fn allt_pa_en_gang() {
    struct Shared<T>(*mut T);
    // SAFETY: huvudfilen lovar att andra trådar får anropa.
    unsafe impl<T> Sync for Shared<T> {}
    let (seen, (_film, address)) = (Arc::new(Seen::default()), film("green", 8));
    let show = Shared(start(&seen));
    // SAFETY: enligt huvudfilen, och allt släpps sist.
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
    // SAFETY: noll går bra överallt.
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
    // Får släppas i en annan tråd.
    std::thread::spawn(unlock).join().unwrap();
    assert!(lock(Some(Duration::ZERO)));
    let other = std::thread::spawn(|| lock(None));
    std::thread::sleep(Duration::from_millis(20));
    unlock();
    assert!(other.join().unwrap());
    unlock();
}
