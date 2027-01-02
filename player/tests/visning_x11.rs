//! The display on its own thread in a real window in X11, on a screen of our own from Xvnc. If Xvnc is
//! not on the computer nothing is tested here. Wayland and Qt are tested with `tests/visning_qt.py`.
#![cfg(all(feature = "prov", target_os = "linux"))]
use dopeplayer::show::{Numbers, Show};
use std::ffi::{CStr, CString, c_char, c_int, c_ulong, c_void};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

mod common;
use common::{Temp, ffmpeg};

#[link(name = "dl")]
unsafe extern "C" {
    fn dlopen(name: *const c_char, flags: c_int) -> *mut c_void;
    fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

#[repr(C)]
#[derive(Default)]
struct State {
    times: [f64; 2],
    flags: [i32; 5],
    /// Shown, dropped, damaged, stalls and reconnects.
    counts: [u64; 5],
}

#[allow(improper_ctypes)]
unsafe extern "C" {
    fn dope_new(device: *const c_char) -> *mut c_void;
    fn dope_get_state(player: *mut c_void, out: *mut State);
    fn dope_free(player: *mut c_void);
    fn dope_open(player: *mut c_void, address: *const c_char) -> i32;
    fn dope_show_x11(display: *const c_char, window: u64, error: *mut c_char, size: usize) -> *mut Show;
    fn dope_show_window(show: *mut Show, window: u64, timeout_ms: i32) -> i32;
    fn dope_show_player(show: *mut Show, player: *mut c_void);
    fn dope_show_size(show: *mut Show, framebuffer: u32, w: i32, h: i32, turned: i32);
    fn dope_show_get(show: *mut Show, out: *mut Numbers, size: usize);
    fn dope_show_free(show: *mut Show);
}

/// Calls a function in Xlib. The answer is always an integer or an address.
macro_rules! x {
    ($name:literal, $($arg:expr => $kind:ty),*) => {{
        // SAFETY: the types follow Xlib's description.
        unsafe {
            let library = dlopen(c"libX11.so.6".as_ptr(), 2);
            let found = dlsym(library, $name.as_ptr());
            assert!(!found.is_null());
            std::mem::transmute::<*mut c_void, unsafe extern "C" fn($($kind),*) -> usize>(found)($($arg),*)
        }
    }};
}

struct Server(Child, CString);

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// A screen of our own, if there is something that can give one.
fn server() -> Option<Server> {
    // The tests run at the same time in the same program, so each needs its own number.
    static NEXT: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
    let number = 200 + std::process::id() % 300 + 300 * NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let name = format!(":{number}");
    let port = (22000 + number).to_string();
    // GLX in Xvnc does not work with all drivers, and the player uses EGL.
    let child = Command::new("Xvnc")
        .args([&name, "-SecurityTypes", "None", "-localhost", "-rfbport", &port, "-geometry", "640x480", "-depth", "24", "-extension", "GLX"])
        .stdout(Stdio::null()).stderr(Stdio::null()).spawn().ok()?;
    Some(Server(child, CString::new(name).unwrap()))
}

struct Screen(*mut c_void);

impl Screen {
    fn open(name: &CStr) -> Self {
        let end = Instant::now() + Duration::from_secs(20);
        loop {
            let display = x!(c"XOpenDisplay", name.as_ptr() => *const c_char) as *mut c_void;
            if !display.is_null() {
                return Self(display);
            }
            assert!(Instant::now() < end, "Xvnc kom aldrig i gång");
            std::thread::sleep(Duration::from_millis(50));
        }
    }

    fn window(&self, place: i32, w: u32, h: u32) -> u64 {
        let root = x!(c"XDefaultRootWindow", self.0 => *mut c_void) as c_ulong;
        let window = x!(c"XCreateSimpleWindow", self.0 => *mut c_void, root => c_ulong, place => c_int, 0 => c_int, w => u32, h => u32, 0 => u32, 0 => c_ulong, 0 => c_ulong);
        x!(c"XMapWindow", self.0 => *mut c_void, window as c_ulong => c_ulong);
        x!(c"XSync", self.0 => *mut c_void, 0 => c_int);
        window as u64
    }

    fn destroy(&self, window: u64) {
        x!(c"XDestroyWindow", self.0 => *mut c_void, window as c_ulong => c_ulong);
        x!(c"XSync", self.0 => *mut c_void, 0 => c_int);
    }

    /// The color in a pixel, as 0xrrggbb.
    fn color(&self, window: u64, px: i32, py: i32) -> usize {
        let image = x!(c"XGetImage", self.0 => *mut c_void, window as c_ulong => c_ulong, px => c_int, py => c_int, 1 => u32, 1 => u32, u64::MAX as c_ulong => c_ulong, 2 => c_int) as *mut c_void;
        assert!(!image.is_null());
        let color = x!(c"XGetPixel", image => *mut c_void, 0 => c_int, 0 => c_int);
        x!(c"XDestroyImage", image => *mut c_void);
        color & 0xff_ffff
    }

    fn wait(&self, what: &str, window: u64, px: i32, py: i32, wanted: impl Fn([i32; 3]) -> bool) {
        let end = Instant::now() + Duration::from_secs(20);
        loop {
            let color = self.color(window, px, py) as i32;
            if wanted([color >> 16, color >> 8 & 255, color & 255]) {
                return;
            }
            assert!(Instant::now() < end, "{what}: {color:06x}");
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

/// The screen and the player, released in that order even when a test fails: otherwise their threads
/// go on while the program ends, and it crashes instead of saying what was wrong.
struct Both(*mut Show, *mut c_void);

impl Drop for Both {
    fn drop(&mut self) {
        // SAFETY: both come from the library, and nothing uses them after this.
        unsafe {
            dope_show_free(self.0);
            dope_free(self.1);
        }
    }
}

fn red([r, g, b]: [i32; 3]) -> bool {
    r > 200 && g < 40 && b < 40
}

fn numbers(show: *mut Show) -> Numbers {
    let mut out = Numbers::default();
    // SAFETY: `out` is as large as stated.
    unsafe { dope_show_get(show, &mut out, size_of::<Numbers>()) };
    out
}

#[test]
fn spelar_i_ett_fonster_som_byts_och_forsvinner() {
    let Some(server) = server() else {
        println!("Xvnc finns inte här, så inget provades");
        return;
    };
    let film = Temp::with("visning-x11.ts", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=320x180:r=25,format=yuv420p", "-t", "20", "-c:v", "mpeg2video", "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    let screen = Screen::open(&server.1);
    let [one, two] = [(0, 320, 180), (330, 160, 160)].map(|(place, w, h)| screen.window(place, w, h));
    let mut text = [0 as c_char; 200];
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let show = dope_show_x11(server.1.as_ptr(), one, text.as_mut_ptr(), text.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        let player = dope_new(c"finnsinte".as_ptr());
        let both = Both(show, player);
        dope_show_size(show, 0, 320, 180, 1);
        dope_show_player(show, player);
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        screen.wait("bilden", one, 160, 90, red);

        // Another window, with black above and below the picture.
        assert_eq!(dope_show_window(show, two, 5000), 1);
        dope_show_size(show, 0, 160, 160, 1);
        screen.wait("det andra fönstret", two, 80, 80, red);
        screen.wait("det svarta", two, 80, 5, |c| c == [0; 3]);

        // Released: nothing is drawn, but the film goes on.
        assert_eq!(dope_show_window(show, 0, 5000), 1);
        let before = numbers(show).drawn;
        std::thread::sleep(Duration::from_millis(200));
        assert_eq!(numbers(show).drawn, before);
        screen.destroy(one);
        assert_eq!(dope_show_window(show, two, 5000), 1);
        dope_show_size(show, 0, 160, 160, 1);
        let end = Instant::now() + Duration::from_secs(20);
        while numbers(show).drawn < before + 5 {
            assert!(Instant::now() < end);
            std::thread::sleep(Duration::from_millis(10));
        }

        // A window that disappears without anyone saying so must not take the program with it.
        screen.destroy(two);
        std::thread::sleep(Duration::from_millis(300));
        assert_eq!(numbers(show).running, 1);
        let three = screen.window(0, 200, 100);
        assert_eq!(dope_show_window(show, three, 5000), 1);
        dope_show_size(show, 0, 200, 100, 1);
        screen.wait("ett nytt fönster", three, 100, 50, red);

        // Released without a window, as when a program is closed.
        assert_eq!(dope_show_window(show, 0, 5000), 1);
        drop(both);

        // A window that does not exist, and a screen that does not exist, give an answer and no crash.
        for (display, window) in [(server.1.as_ptr(), 0x7fff_ffff), (c":9999".as_ptr(), 1)] {
            assert!(dope_show_x11(display, window, text.as_mut_ptr(), text.len()).is_null());
            println!("{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        }
    }
}

/// The swap does not wait for the screen, so a window under another is drawn as usual. What was
/// measured on a Mac, that pictures count as dropped in a hidden window, can therefore not happen here.
#[test]
fn ett_gomt_fonster_tappar_inget() {
    let Some(server) = server() else {
        println!("Xvnc finns inte här, så inget provades");
        return;
    };
    let film = Temp::with("gomt-x11.ts", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=320x180:r=50,format=yuv420p", "-t", "45", "-c:v", "mpeg2video", "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    let screen = Screen::open(&server.1);
    let window = screen.window(0, 320, 180);
    let mut text = [0 as c_char; 200];
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let show = dope_show_x11(server.1.as_ptr(), window, text.as_mut_ptr(), text.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        let player = dope_new(c"finnsinte".as_ptr());
        let both = Both(show, player);
        dope_show_size(show, 0, 320, 180, 1);
        dope_show_player(show, player);
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        screen.wait("bilden", window, 160, 90, red);
        let measure = |what: &str| {
            std::thread::sleep(Duration::from_millis(300));
            let get = || {
                let mut state = State::default();
                dope_get_state(player, &mut state);
                (state.counts[1], numbers(show))
            };
            let before = get();
            std::thread::sleep(Duration::from_secs(3));
            let after = get();
            let (dropped, drawn) = (after.0 - before.0, after.1.drawn - before.1.drawn);
            println!("{what}: {drawn} ritade på 3 s, {dropped} tappade, längsta glapp {:.0} ms", after.1.longest_ms);
            (dropped, drawn)
        };
        // A busy computer can drop some at any time, but not every time the window is hidden.
        let fine = (0..3).any(|_| {
            let seen = measure("syns");
            let over = screen.window(0, 640, 480);
            let gone = measure("helt gömt");
            screen.destroy(over);
            let again = measure("syns igen");
            gone.1 > 100 && gone.0 <= seen.0.max(again.0) + 3
        });
        assert!(fine, "det gömda fönstret ritar mindre eller tappar fler än det som syns, tre gånger av tre");
        drop(both);
    }
}
