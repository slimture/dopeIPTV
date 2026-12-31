//! The display on its own thread with Metal (`dope_show_metal`), without a window. The layer is our own
//! kind of CAMetalLayer, which lets the test read the surfaces and pretend that the window is hidden.
#![cfg(target_os = "macos")]
// Only the C interface is used, and without this the library is not linked in.
use dopeplayer as _;
use std::collections::HashMap;
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Arc, Mutex, MutexGuard, Once, PoisonError};
use std::time::{Duration, Instant};

mod common;
use common::{Temp, ffmpeg};

type Raw = *mut c_void;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Debug)]
struct Size(f64, f64);
#[repr(C)]
#[derive(Clone, Copy)]
struct Three([usize; 3]);

#[link(name = "objc", kind = "dylib")]
unsafe extern "C" {
    fn objc_msgSend();
    fn objc_getClass(name: *const c_char) -> Raw;
    fn sel_registerName(name: *const c_char) -> Raw;
    fn objc_allocateClassPair(parent: Raw, name: *const c_char, extra: usize) -> Raw;
    fn objc_registerClassPair(class: Raw);
    fn class_addMethod(class: Raw, name: Raw, run: Next, types: *const c_char) -> i8;
    fn class_getMethodImplementation(class: Raw, name: Raw) -> Option<Next>;
    fn objc_autoreleasePoolPush() -> Raw;
    fn objc_autoreleasePoolPop(pool: Raw);
}
type Next = unsafe extern "C" fn(Raw, Raw) -> Raw;
#[link(name = "AppKit", kind = "framework")]
unsafe extern "C" {}
#[link(name = "QuartzCore", kind = "framework")]
unsafe extern "C" {}
#[link(name = "Metal", kind = "framework")]
unsafe extern "C" {}
#[link(name = "OpenGL", kind = "framework")]
unsafe extern "C" {
    fn CGLLockContext(context: Raw) -> c_int;
    fn CGLUnlockContext(context: Raw) -> c_int;
    fn glGenFramebuffers(n: i32, out: *mut u32);
    fn glGenRenderbuffers(n: i32, out: *mut u32);
    fn glBindFramebuffer(target: u32, name: u32);
    fn glBindRenderbuffer(target: u32, name: u32);
    fn glRenderbufferStorage(target: u32, format: u32, w: i32, h: i32);
    fn glFramebufferRenderbuffer(target: u32, at: u32, kind: u32, name: u32);
    fn glReadPixels(x: i32, y: i32, w: i32, h: i32, format: u32, kind: u32, out: *mut c_void);
}
unsafe extern "C" {
    fn proc_pid_rusage(pid: i32, flavor: i32, out: *mut u64) -> i32;
}

#[repr(C)]
#[derive(Default, Debug)]
struct Numbers {
    shown: u64,
    drawn: u64,
    times: [f64; 7],
    running: i32,
    hdr: i32,
}
#[repr(C)]
#[derive(Default, Debug)]
struct State {
    times: [f64; 2],
    flags: [i32; 5],
    counts: [u64; 5],
}
unsafe extern "C" {
    fn dope_new(device: *const c_char) -> Raw;
    fn dope_free(player: Raw);
    fn dope_set(player: Raw, name: *const c_char, value: *const c_char) -> i32;
    fn dope_open(player: Raw, address: *const c_char) -> i32;
    fn dope_get_state(player: Raw, out: *mut State);
    fn dope_add_text(player: Raw, address: *const c_char, language: *const c_char, name: *const c_char) -> i64;
    fn dope_choose(player: Raw, kind: i32, id: i64) -> i32;
    fn dope_overlay(player: Raw, id: i32, x: i32, y: i32, w: i32, h: i32, stride: i32, pixels: *const u8) -> i32;
    fn dope_show_mac(context: Raw, error: *mut c_char, size: usize) -> Raw;
    fn dope_show_metal(layer: Raw, error: *mut c_char, size: usize) -> Raw;
    fn dope_show_player(show: Raw, player: Raw);
    fn dope_show_hdr(show: Raw, on: i32);
    fn dope_show_window(show: Raw, window: u64, timeout_ms: i32) -> i32;
    fn dope_show_size(show: Raw, framebuffer: u32, w: i32, h: i32, turned: i32);
    fn dope_show_redraw(show: Raw);
    fn dope_show_black(show: Raw, on: i32);
    fn dope_show_pause(show: Raw, timeout_ms: i32) -> i32;
    fn dope_show_resume(show: Raw);
    fn dope_show_get(show: Raw, out: *mut Numbers, size: usize);
    fn dope_show_free(show: Raw);
    fn dope_metal_new(device: Raw, error: *mut c_char, size: usize) -> Raw;
    fn dope_metal_draw(metal: Raw, player: Raw, layer: Raw, w: i32, h: i32) -> i32;
    fn dope_metal_free(metal: Raw);
}

macro_rules! send {
    ($object:expr, $name:literal $(, $value:expr => $type:ty)*) => { send!(Raw; $object, $name $(, $value => $type)*) };
    ($out:ty; $object:expr, $name:literal $(, $value:expr => $type:ty)*) => {
        std::mem::transmute::<unsafe extern "C" fn(), unsafe extern "C" fn(Raw, Raw $(, $type)*) -> $out>(objc_msgSend)($object, sel_registerName($name.as_ptr()) $(, $value)*)
    };
}

fn class(name: &CStr) -> Raw {
    // SAFETY: the name ends with a zero.
    unsafe { objc_getClass(name.as_ptr()) }
}

/// Sends off what the thread has changed in layers. In a program the run loop does it.
fn flush() {
    // SAFETY: may always be called.
    unsafe { send!(class(c"CATransaction"), c"flush") };
}

struct Pool(Raw);

impl Pool {
    fn new() -> Self {
        // SAFETY: may always be called.
        Self(unsafe { objc_autoreleasePoolPush() })
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        // SAFETY: the same thread, and the one opened last.
        unsafe { objc_autoreleasePoolPop(self.0) };
    }
}

/// What `nextDrawable` does.
#[derive(Clone, Copy, PartialEq, Debug)]
enum Way {
    /// A surface from a new layer every time, so that it does not matter whether the system accepts them
    /// although there is no window.
    Fresh,
    /// The system's own.
    Own,
    /// Like a hidden window at its worst: always waits the whole second and gives nothing.
    Hidden,
    /// Like `Hidden`, but answers when it is visible again. That is what the system should do when a
    /// surface becomes free.
    Until,
}

struct Look {
    way: Way,
    /// How many times the player has asked, and how long it took at most.
    asked: usize,
    longest: Duration,
    /// The latest surfaces and their layers, with the newest last.
    kept: Vec<[usize; 2]>,
}

static LAYERS: Mutex<Option<HashMap<usize, Look>>> = Mutex::new(None);

/// The layers that are in memory, and whether they have disappeared from there.
static ALIVE: Mutex<Vec<(usize, Arc<AtomicBool>)>> = Mutex::new(Vec::new());

fn alive() -> MutexGuard<'static, Vec<(usize, Arc<AtomicBool>)>> {
    ALIVE.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The layer disappears from memory, because no one still holds a reference.
unsafe extern "C" fn dealloc(this: Raw, name: Raw) -> Raw {
    let mut all = alive();
    if let Some(at) = all.iter().position(|a| a.0 == this as usize) {
        all.swap_remove(at).1.store(true, Relaxed);
    }
    drop(all);
    // SAFETY: the system's own, which is to run last.
    unsafe { class_getMethodImplementation(class(c"CAMetalLayer"), name).map_or(null_mut(), |own| own(this, name)) }
}

fn layers() -> MutexGuard<'static, Option<HashMap<usize, Look>>> {
    LAYERS.lock().unwrap_or_else(PoisonError::into_inner)
}

fn look<T>(layer: usize, run: impl FnOnce(&mut Look) -> T) -> Option<T> {
    layers().get_or_insert_default().get_mut(&layer).map(run)
}

unsafe extern "C" fn next(this: Raw, name: Raw) -> Raw {
    let begun = Instant::now();
    let ask = || look(this as usize, |l| l.way).unwrap_or(Way::Hidden);
    let mut way = ask();
    while way == Way::Until && begun.elapsed() < Duration::from_secs(1) {
        std::thread::sleep(Duration::from_millis(1));
        way = ask();
    }
    // SAFETY: the types are those of the methods.
    unsafe {
        let (mut from, mut given) = (null_mut(), null_mut());
        match way {
            Way::Until => {}
            Way::Hidden => std::thread::sleep(Duration::from_secs(1)),
            Way::Own => given = class_getMethodImplementation(class(c"CAMetalLayer"), name).map_or(null_mut(), |own| own(this, name)),
            Way::Fresh => {
                from = send!(send!(class(c"CAMetalLayer"), c"alloc"), c"init");
                send!(from, c"setDevice:", send!(this, c"device") => Raw);
                send!(from, c"setPixelFormat:", send!(usize; this, c"pixelFormat") => usize);
                send!(from, c"setFramebufferOnly:", 0 => i8);
                send!(from, c"setDrawableSize:", send!(Size; this, c"drawableSize") => Size);
                given = send!(from, c"nextDrawable");
            }
        }
        if !given.is_null() {
            send!(given, c"retain");
        }
        let old = look(this as usize, |l| {
            (l.asked, l.longest) = (l.asked + 1, l.longest.max(begun.elapsed()));
            if !given.is_null() || !from.is_null() {
                l.kept.push([given as usize, from as usize]);
            }
            // A layer of its own has only three surfaces, and they must go back.
            let most = if way == Way::Own { 0 } else { 6 };
            let cut = l.kept.len().saturating_sub(most);
            l.kept.drain(..cut).collect::<Vec<_>>()
        });
        release(old.unwrap_or_default());
        given
    }
}

fn release(old: Vec<[usize; 2]>) {
    for raw in old.into_iter().flatten().filter(|&raw| raw != 0) {
        // SAFETY: our reference, which is released once.
        unsafe { send!(raw as Raw, c"release") };
    }
}

/// The layer, and whether it has disappeared from memory.
struct Layer(Raw, Arc<AtomicBool>);

impl Layer {
    fn new(way: Way) -> Self {
        static MADE: Once = Once::new();
        // SAFETY: the class is made once, and the method has the type stated.
        unsafe {
            MADE.call_once(|| {
                let own = objc_allocateClassPair(class(c"CAMetalLayer"), c"DopeProvLager".as_ptr(), 0);
                assert!(!own.is_null() && class_addMethod(own, sel_registerName(c"nextDrawable".as_ptr()), next, c"@@:".as_ptr()) != 0);
                assert!(class_addMethod(own, sel_registerName(c"dealloc".as_ptr()), dealloc, c"v@:".as_ptr()) != 0);
                objc_registerClassPair(own);
            });
            let raw = send!(send!(class(c"DopeProvLager"), c"alloc"), c"init");
            layers().get_or_insert_default().insert(raw as usize, Look { way, asked: 0, longest: Duration::ZERO, kept: Vec::new() });
            let gone = Arc::new(AtomicBool::new(false));
            alive().push((raw as usize, gone.clone()));
            Self(raw, gone)
        }
    }

    fn set(&self, way: Way) {
        look(self.0 as usize, |l| l.way = way);
    }

    fn asked(&self) -> usize {
        look(self.0 as usize, |l| l.asked).unwrap()
    }

    fn owners(&self) -> usize {
        // SAFETY: the layer is alive.
        unsafe { send!(usize; self.0, c"retainCount") }
    }

    /// Releases our reference, and says whether the layer then disappears. It does so only if no one else
    /// has it.
    fn vanishes(self) -> bool {
        let gone = self.1.clone();
        let before = self.owners();
        flush();
        println!("ägare {before}, och {} när trådens ändringar är ivägskickade", self.owners());
        drop(self);
        let begun = Instant::now();
        while !gone.load(Relaxed) && begun.elapsed() < Duration::from_secs(2) {
            std::thread::sleep(Duration::from_millis(5));
        }
        gone.load(Relaxed)
    }

    /// The latest surface, from the top and with four bytes per pixel: blue, green, red and coverage.
    fn read(&self) -> (usize, usize, Vec<u8>) {
        let _pool = Pool::new();
        let drawable = look(self.0 as usize, |l| l.kept.last().map(|k| k[0] as Raw)).flatten().filter(|d| !d.is_null()).expect("ingen yta");
        std::thread::sleep(Duration::from_millis(20)); // The GPU may still be drawing in it.
        // SAFETY: the types are those of the methods. The surface is held by `kept`, because nothing is drawn
        // now.
        unsafe {
            let texture = send!(drawable, c"texture");
            let [w, h] = [send!(usize; texture, c"width"), send!(usize; texture, c"height")];
            let device = send!(self.0, c"device");
            let queue = send!(device, c"newCommandQueue");
            let buffer = send!(device, c"newBufferWithLength:options:", w * h * 4 => usize, 0 => usize);
            let work = send!(queue, c"commandBuffer");
            let copy = send!(work, c"blitCommandEncoder");
            send!(
                copy, c"copyFromTexture:sourceSlice:sourceLevel:sourceOrigin:sourceSize:toBuffer:destinationOffset:destinationBytesPerRow:destinationBytesPerImage:",
                texture => Raw, 0 => usize, 0 => usize, Three([0; 3]) => Three, Three([w, h, 1]) => Three, buffer => Raw, 0 => usize, w * 4 => usize, w * h * 4 => usize
            );
            send!(copy, c"endEncoding");
            send!(work, c"commit");
            send!(work, c"waitUntilCompleted");
            assert!(send!(work, c"error").is_null(), "ytan gick inte att läsa");
            let out = std::slice::from_raw_parts(send!(buffer, c"contents").cast::<u8>(), w * h * 4).to_vec();
            send!(buffer, c"release");
            send!(queue, c"release");
            (w, h, out)
        }
    }

    /// The color in the middle: red, green and blue.
    fn middle(&self) -> [u8; 3] {
        let (w, h, all) = self.read();
        let at = (h / 2 * w + w / 2) * 4;
        [all[at + 2], all[at + 1], all[at]]
    }
}

impl Drop for Layer {
    fn drop(&mut self) {
        let _pool = Pool::new();
        let gone = layers().get_or_insert_default().remove(&(self.0 as usize));
        release(gone.map(|l| l.kept).unwrap_or_default());
        release(vec![[self.0 as usize, 0]]);
    }
}

fn start(layer: &Layer, w: i32, h: i32) -> Raw {
    let mut error = [0; 300];
    // SAFETY: the layer is alive, and the text fits.
    unsafe {
        let show = dope_show_metal(layer.0, error.as_mut_ptr(), error.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
        dope_show_size(show, 0, w, h, 0);
        show
    }
}

fn numbers(show: Raw) -> Numbers {
    let mut out = Numbers::default();
    // SAFETY: `out` is as large as stated.
    unsafe { dope_show_get(show, &mut out, size_of::<Numbers>()) };
    out
}

/// Waits, and asks for new pictures meanwhile: without a window it is not certain that the system says
/// that the surfaces have been shown.
fn wait(what: &str, show: Raw, done: impl Fn() -> bool) {
    let end = Instant::now() + Duration::from_secs(20);
    while !done() {
        assert!(Instant::now() < end, "{what}: {:?}", numbers(show));
        // SAFETY: the display is alive.
        unsafe { dope_show_redraw(show) };
        std::thread::sleep(Duration::from_millis(15));
    }
}

/// The picture that is shown when nothing changes any more.
fn still(show: Raw, layer: &Layer) -> (usize, usize, Vec<u8>) {
    let from = numbers(show).drawn;
    wait("en bild till", show, || numbers(show).drawn > from + 2);
    // SAFETY: the display is alive.
    unsafe {
        assert_eq!(dope_show_pause(show, 5000), 1);
        let read = layer.read();
        dope_show_resume(show);
        read
    }
}

fn colour(show: Raw, layer: &Layer) -> [u8; 3] {
    // SAFETY: as above.
    unsafe {
        if layer.asked() == 0 || numbers(show).drawn == 0 {
            return [1; 3];
        }
        assert_eq!(dope_show_pause(show, 5000), 1);
        let seen = layer.middle();
        dope_show_resume(show);
        seen
    }
}

fn red([r, g, b]: [u8; 3]) -> bool {
    r > 200 && g < 40 && b < 40
}

fn blue([r, g, b]: [u8; 3]) -> bool {
    b > 200 && r < 40 && g < 40
}

fn film(color: &str, seconds: u32) -> (Temp, CString) {
    let source = format!("color={color}:s=320x180:r=25,format=yuv420p");
    let film = Temp::unique(".ts");
    std::fs::write(&film.0, ffmpeg(&["-f", "lavfi", "-i", &source, "-t", &seconds.to_string(), "-c:v", "mpeg2video", "-f", "mpegts"], &[])).unwrap();
    let address = CString::new(film.0.clone()).unwrap();
    (film, address)
}

/// A film where all pictures are exactly alike, with all sorts of things in it.
fn even(name: &str, codec: &str, format: &str, more: &[&str]) -> (Temp, CString) {
    let still = format!("testsrc2=s=1280x718:r=1:d=1,format={format},loop=400:1,fps=50");
    let own = if codec == "libx264" { ["-qp", "12"] } else { ["-pix_fmt", format] };
    let args = [&["-f", "lavfi", "-i", &still, "-t", "8", "-c:v", codec, "-preset", "ultrafast", "-g", "1"], &own[..], more, &["-f", "mpegts"]].concat();
    let film = Temp::with(&format!("metall-{name}.ts"), &ffmpeg(&args, &[]));
    let address = CString::new(film.0.clone()).unwrap();
    (film, address)
}

fn shown(player: Raw) -> u64 {
    let mut state = State::default();
    // SAFETY: as in the header file.
    unsafe { dope_get_state(player, &mut state) };
    state.counts[0]
}

/// A sign with its own colors in each pixel, half transparent.
fn sign(player: Raw, id: i32, [x, y]: [i32; 2], [w, h]: [i32; 2]) {
    let pixels: Vec<u8> = (0..w * h).flat_map(|n| [(n % w * 5 % 180) as u8, (n / w * 7 % 180) as u8, (id * 40) as u8, 180 + (n % 70) as u8]).collect();
    // SAFETY: the rows lie close together.
    assert_eq!(unsafe { dope_overlay(player, id, x, y, w, h, w * 4, pixels.as_ptr()) }, 0);
}

/// Text during the whole film, and signs that also stick out.
fn decorate(player: Raw, words: &CStr) {
    sign(player, 1, [30, 20], [200, 60]);
    sign(player, 2, [-20, 300], [120, 90]);
    sign(player, 3, [560, 380], [400, 300]);
    // SAFETY: as in the header file.
    unsafe {
        let id = dope_add_text(player, words.as_ptr(), null(), null());
        assert!(id > 0 && dope_choose(player, 2, id) == 0);
    }
}

fn words(name: &str) -> (Temp, CString) {
    let file = Temp::with(name, "1\n00:00:00,000 --> 00:01:00,000\nRäksmörgås på väg\n".as_bytes());
    let address = CString::new(file.0.clone()).unwrap();
    (file, address)
}

fn far(a: &[u8], b: &[u8]) -> (u8, usize) {
    assert_eq!(a.len(), b.len());
    let apart = |(a, b): (&u8, &u8)| a.abs_diff(*b);
    (a.iter().zip(b).map(apart).max().unwrap_or(0), a.iter().zip(b).filter(|p| p.0 != p.1).count())
}

#[test]
fn det_som_inte_gar_sager_varfor() {
    let _pool = Pool::new();
    let mut error = [0; 300];
    // SAFETY: the objects are alive, and the text fits.
    unsafe {
        let other = send!(send!(class(c"CALayer"), c"alloc"), c"init");
        for layer in [null_mut(), other] {
            error[0] = 0;
            assert!(dope_show_metal(layer, error.as_mut_ptr(), error.len()).is_null());
            assert!(error[0] != 0);
            println!("{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
        }
        assert!(dope_show_metal(other, null_mut(), 0).is_null());
        // The wrong kind of layer changes nothing.
        let layer = Layer::new(Way::Fresh);
        let show = start(&layer, 64, 36);
        assert_eq!(dope_show_window(show, other as u64, 1000), 0);
        wait("svart", show, || numbers(show).drawn > 0);
        assert_eq!(numbers(show).running, 1);
        dope_show_free(show);
        send!(other, c"release");
    }
}

/// Each path for the picture, against what `dope_metal_draw` draws of the same picture.
#[test]
fn bilden_ar_den_som_metalritaren_ger() {
    let _pool = Pool::new();
    let (_file, words) = words("metall-lika.srt");
    let pq = ["-x265-params", "keyint=1:qp=12:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc", "-colorspace", "bt2020nc", "-color_trc", "smpte2084", "-color_primaries", "bt2020"];
    let films = [
        ("h264", even("h264", "libx264", "yuv420p", &[])),
        ("hevc10", even("hevc10", "libx265", "yuv420p10le", &["-x265-params", "keyint=1:qp=12"])),
        ("pq", even("pq", "libx265", "yuv420p10le", &pq)),
    ];
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let mut error = [0; 300];
        let metal = dope_metal_new(null_mut(), error.as_mut_ptr(), error.len());
        assert!(!metal.is_null());
        for (name, (_film, address)) in &films {
            let mut before: Option<Vec<u8>> = None;
            for card in [c"no", c"auto", c"direct"] {
                let (layer, other) = (Layer::new(Way::Fresh), Layer::new(Way::Fresh));
                let show = start(&layer, 700, 500);
                // The main thread runs no queue here, so the layer is never reconfigured. Then the picture must be as
                // without HDR.
                dope_show_hdr(show, 1);
                let player = dope_new(c"finnsinte".as_ptr());
                assert_eq!(dope_set(player, c"hwdec".as_ptr(), card.as_ptr()), 0);
                assert_eq!(dope_open(player, address.as_ptr()), 0);
                decorate(player, &words);
                dope_show_player(show, player);
                wait(name, show, || shown(player) > 20);
                let (w, h, seen) = still(show, &layer);
                assert_eq!((w, h), (700, 500));
                assert_eq!(numbers(show).hdr, 0, "{name}: lagret ställdes aldrig om");
                dope_show_player(show, null_mut());
                assert_eq!(dope_metal_draw(metal, player, other.0, 700, 500), 1);
                let (.., right) = other.read();
                let (most, count) = far(&seen, &right);
                let bright = seen.iter().map(|&v| u64::from(v)).sum::<u64>() / seen.len() as u64;
                println!("{name} {card:?}: störst skillnad {most}, {count} av {}, medel {bright}", seen.len());
                assert!(most == 0 && bright > 60, "{name} {card:?}");
                // The chip's picture against the software's.
                if let Some(before) = &before {
                    let (most, count) = far(&seen, before);
                    println!("{name} {card:?} mot programvaran: {most}, {count}");
                    assert!(most <= 1, "{name} {card:?}: {most}");
                }
                before.get_or_insert(seen);
                dope_show_free(show);
                dope_free(player);
            }
        }
        dope_metal_free(metal);
    }
}

/// Picture, text, signs and black end up on the same pixels as with OpenGL, each separately.
///
/// Eight bits scaled down differ, because OpenGL uses ready-made intermediate sizes. There Metal is
/// compared with the same film in ten bits, which OpenGL draws at most one step from the calculated
/// average. That is measured in `atta_bitar_forminskas_mindre_noga_an_tio` in `tests/gl.rs`.
#[test]
fn allt_ligger_som_i_opengl() {
    let _pool = Pool::new();
    let (_file, words) = words("metall-opengl.srt");
    let (eight, first) = even("opengl", "libx264", "yuv420p", &[]);
    let args = ["-i", &eight.0, "-t", "8", "-vf", "format=yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "keyint=1:lossless=1", "-f", "mpegts"];
    let ten = Temp::with("metall-opengl-tio.ts", &ffmpeg(&args, &[]));
    let second = CString::new(ten.0.clone()).unwrap();
    const FULL: [i32; 2] = [1280, 718];
    const SMALL: [i32; 2] = [700, 500];
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let wanted = [5u32, 8, 24, 99, 0x4100, 0];
        let format = send!(send!(class(c"NSOpenGLPixelFormat"), c"alloc"), c"initWithAttributes:", wanted.as_ptr() => *const u32);
        if format.is_null() {
            println!("ingen OpenGL på den här datorn, hoppar över");
            return;
        }
        let context = send!(send!(class(c"NSOpenGLContext"), c"alloc"), c"initWithFormat:shareContext:", format => Raw, null_mut() => Raw);
        let cgl = send!(context, c"CGLContextObj");
        send!(context, c"makeCurrentContext");
        let (mut framebuffer, mut buffer) = (0, 0);
        glGenFramebuffers(1, &mut framebuffer);
        glGenRenderbuffers(1, &mut buffer);
        glBindRenderbuffer(0x8d41, buffer);
        glRenderbufferStorage(0x8d41, 0x8058, FULL[0], FULL[1]);
        glBindFramebuffer(0x8d40, framebuffer);
        glFramebufferRenderbuffer(0x8d40, 0x8ce0, 0x8d41, buffer);
        send!(class(c"NSOpenGLContext"), c"clearCurrentContext");
        let mut error = [0; 300];
        let old = dope_show_mac(context, error.as_mut_ptr(), error.len());
        assert!(!old.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
        let layer = Layer::new(Way::Fresh);
        let new = start(&layer, SMALL[0], SMALL[1]);

        let opengl = |player: Raw, [w, h]: [i32; 2]| {
            // Without `turned` the first row is first in memory.
            dope_show_size(old, framebuffer, w, h, 0);
            dope_show_player(old, player);
            let from = numbers(old).drawn;
            wait("OpenGL", old, || numbers(old).drawn > from + 3);
            assert_eq!(dope_show_pause(old, 5000), 1);
            CGLLockContext(cgl);
            send!(context, c"makeCurrentContext");
            let mut out = vec![0u8; (w * h * 4) as usize];
            glBindFramebuffer(0x8d40, framebuffer);
            glReadPixels(0, 0, w, h, 0x1908, 0x1401, out.as_mut_ptr().cast());
            send!(class(c"NSOpenGLContext"), c"clearCurrentContext");
            CGLUnlockContext(cgl);
            dope_show_resume(old);
            dope_show_player(old, null_mut());
            // Red and blue are the other way around.
            out.as_chunks_mut::<4>().0.iter_mut().for_each(|p| p.swap(0, 2));
            out
        };
        let metal = |player: Raw, [w, h]: [i32; 2]| {
            dope_show_size(new, 0, w, h, 0);
            dope_show_player(new, player);
            let (wide, high, out) = still(new, &layer);
            assert_eq!([wide as i32, high as i32], [w, h]);
            dope_show_player(new, null_mut());
            out
        };
        let open = |address: &CString| {
            let player = dope_new(c"finnsinte".as_ptr());
            assert_eq!(dope_open(player, address.as_ptr()), 0);
            dope_show_player(old, player);
            wait("filmen", old, || shown(player) > 5);
            player
        };
        let lit = |all: &[u8]| all.as_chunks::<4>().0.iter().filter(|p| p[..3] != [0; 3]).count();
        // All parts are measured before anything fails the test.
        let mut wrong = Vec::new();
        let mut same = |what: &str, seen: &[u8], right: &[u8], least: usize| {
            let ((most, count), lit) = (far(seen, right), lit(seen));
            println!("{what}: störst skillnad {most}, {count} av {}, {lit} punkter lyser", seen.len());
            if most > 3 || lit < least {
                wrong.push(format!("{what}: {most}, {lit} punkter lyser"));
            }
        };

        let empty = dope_new(c"finnsinte".as_ptr());
        for id in [1, 2] {
            sign(empty, id, [40 * id, 100 * id], [150, 60]);
        }
        same("bara skyltar", &metal(empty, SMALL), &opengl(empty, SMALL), 2 * 150 * 60);
        dope_free(empty);

        let film = (SMALL[0] * (SMALL[0] * 718 / 1280) / 2) as usize;
        let player = open(&first);
        same("filmen i sin egen storlek, åtta bitar", &metal(player, FULL), &opengl(player, FULL), film);
        let (seen, own) = (metal(player, SMALL), opengl(player, SMALL));
        dope_free(player);

        let player = open(&second);
        let right = opengl(player, SMALL);
        same("filmen förminskad, tio bitar", &metal(player, SMALL), &right, film);
        same("åtta bitar förminskad med Metal, mot tio bitar med OpenGL", &seen, &right, film);
        let [(a, b), (c, d)] = [far(&seen, &own), far(&own, &right)];
        println!("åtta bitar förminskad: Metal mot OpenGL {a}, {b} byte, och OpenGL mot sina egna tio bitar {c}, {d} byte");
        dope_free(player);

        // With ten bits the film is the same, and what differs is then the text or the signs.
        let player = open(&second);
        let id = dope_add_text(player, words.as_ptr(), null(), null());
        assert!(id > 0 && dope_choose(player, 2, id) == 0);
        std::thread::sleep(Duration::from_millis(300));
        let with = metal(player, SMALL);
        assert!(far(&with, &right).0 > 50, "texten syns inte");
        same("film och text", &with, &opengl(player, SMALL), film);
        dope_free(player);

        let player = open(&second);
        decorate(player, &words);
        std::thread::sleep(Duration::from_millis(300));
        same("film, text och skyltar", &metal(player, SMALL), &opengl(player, SMALL), film);
        for show in [old, new] {
            dope_show_black(show, 1);
        }
        let black = metal(player, SMALL);
        same("svart", &black, &opengl(player, SMALL), 0);
        let left = lit(&black);
        dope_show_free(old);
        dope_show_free(new);
        dope_free(player);
        send!(context, c"release");
        send!(format, c"release");
        assert!(wrong.is_empty() && left == 0, "{wrong:?}, {left} punkter lyser i det svarta");
    }
}

#[test]
fn byter_pausar_och_andrar_storlek() {
    let _pool = Pool::new();
    let ((_one, first), (_two, second)) = (film("red", 20), film("blue", 20));
    let (layer, other) = (Layer::new(Way::Fresh), Layer::new(Way::Fresh));
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let begun = Instant::now();
        let show = start(&layer, 64, 36);
        println!("MÄTT start: {:.1} ms", begun.elapsed().as_secs_f64() * 1e3);
        wait("svart", show, || colour(show, &layer) == [0; 3]);
        let [one, two] = [(); 2].map(|_| dope_new(c"finnsinte".as_ptr()));
        assert_eq!(dope_open(one, first.as_ptr()), 0);
        dope_show_player(show, one);
        wait("den röda filmen", show, || red(colour(show, &layer)));

        // During a pause nothing is drawn.
        assert_eq!((dope_show_pause(show, 5000), dope_show_pause(show, 5000)), (1, 1));
        // A surface may already be on its way in its own thread when the pause starts. It is not drawn.
        std::thread::sleep(Duration::from_millis(100));
        let (asked, drawn) = (layer.asked(), numbers(show).drawn);
        dope_show_size(show, 0, 128, 72, 0);
        dope_show_redraw(show);
        std::thread::sleep(Duration::from_millis(300));
        assert_eq!((layer.asked(), numbers(show).drawn), (asked, drawn), "ritade under en paus");
        assert!(numbers(show).times[0] > 150.0, "en bild väntar");
        dope_show_resume(show);
        dope_show_resume(show);
        wait("efter pausen", show, || layer.asked() > asked + 2);
        assert_eq!((still(show, &layer).0, still(show, &layer).1), (128, 72));

        assert_eq!(dope_open(two, second.as_ptr()), 0);
        dope_show_player(show, two);
        dope_free(one);
        wait("den blå filmen", show, || blue(colour(show, &layer)));
        dope_show_black(show, 1);
        wait("det svarta läget", show, || colour(show, &layer) == [0; 3]);
        dope_show_black(show, 0);
        wait("bilden igen", show, || blue(colour(show, &layer)));

        // Another layer, and the size goes along to it.
        assert_eq!(dope_show_window(show, other.0 as u64, 5000), 1);
        // A question to the old one may still be on its way in its own thread, as before the pause.
        std::thread::sleep(Duration::from_millis(100));
        let asked = layer.asked();
        wait("det nya lagret", show, || blue(colour(show, &other)));
        assert_eq!((layer.asked(), still(show, &other).0), (asked, 128));
        assert!(layer.vanishes(), "visningen har kvar det gamla lagret");
        assert_eq!(dope_show_window(show, 0, 5000), 1);
        std::thread::sleep(Duration::from_millis(100));
        let asked = other.asked();
        dope_show_redraw(show);
        std::thread::sleep(Duration::from_millis(200));
        assert_eq!((other.asked(), numbers(show).running), (asked, 1));
        let layer = Layer::new(Way::Fresh);
        assert_eq!(dope_show_window(show, layer.0 as u64, 5000), 1);
        wait("ett tredje", show, || blue(colour(show, &layer)));

        // A large surface and a small one, many times while the film runs.
        for n in 0..200 {
            dope_show_size(show, 0, 200 + n * 5 % 700, 100 + n * 3 % 400, 0);
            std::thread::sleep(Duration::from_millis(3));
        }
        wait("efter alla storlekar", show, || still(show, &layer).0 == 200 + 199 * 5 % 700);
        println!("{:?}", numbers(show));
        dope_show_player(show, null_mut());
        dope_free(two);
        wait("svart igen", show, || colour(show, &layer) == [0; 3]);
        dope_show_free(show);
    }
}

/// If the layer gives no surfaces no call may wait for it, and the display lives on.
#[test]
fn ett_dolt_lager_laser_inget() {
    let _pool = Pool::new();
    let (_film, address) = film("red", 30);
    let layer = Layer::new(Way::Hidden);
    let quick = |what: &str, run: &dyn Fn()| {
        let begun = Instant::now();
        run();
        println!("MÄTT dolt, {what}: {:.0} ms", begun.elapsed().as_secs_f64() * 1e3);
        assert!(begun.elapsed() < Duration::from_millis(250), "{what}: {:?}", begun.elapsed());
    };
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let show = start(&layer, 64, 36);
        let [one, two] = [(); 2].map(|_| dope_new(c"finnsinte".as_ptr()));
        for player in [one, two] {
            assert_eq!(dope_open(player, address.as_ptr()), 0);
        }
        dope_show_player(show, one);
        std::thread::sleep(Duration::from_secs(7));
        let now = numbers(show);
        println!("dolt i 7 s: {} frågor, {now:?}", layer.asked());
        // A hidden window is no error, and the player goes on.
        assert!(now.running == 1 && now.drawn == 0 && layer.asked() <= 8 && shown(one) > 100);
        quick("svart", &|| dope_show_black(show, 0));
        quick("storlek", &|| dope_show_size(show, 0, 80, 40, 0));
        quick("byte av spelare", &|| dope_show_player(show, two));
        quick("paus", &|| if dope_show_pause(show, 1000) == 1 { dope_show_resume(show) });
        // The window is visible again, with and without the program asking for a picture. A request that hangs
        // its whole second may cost that, but nothing more.
        for (way, most) in [(Way::Hidden, 1500), (Way::Until, 250)] {
            for asks in [true, false] {
                layer.set(way);
                dope_show_redraw(show);
                std::thread::sleep(Duration::from_millis(2300));
                let from = numbers(show).drawn;
                layer.set(Way::Fresh);
                if asks {
                    dope_show_redraw(show);
                }
                let begun = Instant::now();
                while numbers(show).drawn == from {
                    assert!(begun.elapsed() < Duration::from_secs(10), "{:?}", numbers(show));
                    std::thread::sleep(Duration::from_millis(1));
                }
                let time = begun.elapsed();
                println!("MÄTT syns igen, {way:?}, bad om det {asks}: {:.0} ms", time.as_secs_f64() * 1e3);
                // Without anyone asking for it the pause between the requests must fit too.
                assert!(time < Duration::from_millis(most + if asks { 0 } else { 250 }), "{way:?} {asks}: {time:?}");
            }
        }
        wait("bilden", show, || red(colour(show, &layer)));
        layer.set(Way::Hidden);
        dope_show_redraw(show);
        std::thread::sleep(Duration::from_millis(100));
        // A new layer must not wait for the hidden one either.
        let other = Layer::new(Way::Fresh);
        quick("byte av lager", &|| assert_eq!(dope_show_window(show, other.0 as u64, 2000), 1));
        let begun = Instant::now();
        while other.asked() == 0 {
            assert!(begun.elapsed() < Duration::from_millis(400), "{:?}", numbers(show));
            std::thread::sleep(Duration::from_millis(1));
        }
        println!("MÄTT första bilden i det nya lagret: {:.0} ms", begun.elapsed().as_secs_f64() * 1e3);
        assert_eq!(dope_show_window(show, layer.0 as u64, 2000), 1);
        dope_show_redraw(show);
        std::thread::sleep(Duration::from_millis(100));
        quick("stängning", &|| dope_show_free(show));
        dope_free(one);
        dope_free(two);
    }
}

/// What the system does with a layer that is not attached anywhere: measured, and must not lock up.
#[test]
fn ett_lager_utan_fonster() {
    let _pool = Pool::new();
    let (_film, address) = film("red", 30);
    let layer = Layer::new(Way::Own);
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let show = start(&layer, 640, 360);
        let player = dope_new(c"finnsinte".as_ptr());
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        dope_show_player(show, player);
        std::thread::sleep(Duration::from_secs(6));
        let (asked, longest) = look(layer.0 as usize, |l| (l.asked, l.longest)).unwrap();
        let now = numbers(show);
        println!("MÄTT utan fönster i 6 s: {asked} frågor, längsta svaret {longest:?}, {now:?}");
        assert_eq!(now.running, 1);
        let begun = Instant::now();
        dope_show_free(show);
        println!("MÄTT utan fönster, stängning: {:?}", begun.elapsed());
        assert!(begun.elapsed() < Duration::from_millis(2500));
        dope_free(player);
    }
}

/// Nine displays at once, which change layer, size and pause while they run.
#[test]
fn nio_samtidigt() {
    let _pool = Pool::new();
    let films = [film("red", 30), film("blue", 30)];
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let begun = Instant::now();
        let all: Vec<_> = (0..9).map(|n| {
            let layers = [Layer::new(Way::Fresh), Layer::new(Way::Fresh)];
            let show = start(&layers[0], 320, 180);
            let player = dope_new(c"finnsinte".as_ptr());
            assert_eq!(dope_open(player, films[n % 2].1.as_ptr()), 0);
            dope_show_player(show, player);
            (layers, show, player)
        }).collect();
        println!("MÄTT nio startade: {:.0} ms", begun.elapsed().as_secs_f64() * 1e3);
        let begun = Instant::now();
        let mut longest = Duration::ZERO;
        let mut round = 0;
        while begun.elapsed() < Duration::from_secs(6) {
            for (n, (layers, show, _)) in all.iter().enumerate() {
                let at = Instant::now();
                match (round + n) % 40 {
                    0 => assert_eq!(dope_show_window(*show, layers[(round / 40 + 1) % 2].0 as u64, 5000), 1),
                    10 => dope_show_size(*show, 0, 100 + (round % 300) as i32, 90, 0),
                    20 => {
                        assert_eq!(dope_show_pause(*show, 5000), 1);
                        dope_show_resume(*show);
                    }
                    _ => dope_show_redraw(*show),
                }
                longest = longest.max(at.elapsed());
            }
            round += 1;
            std::thread::sleep(Duration::from_millis(15));
        }
        println!("MÄTT nio samtidigt: längsta anropet {:.1} ms", longest.as_secs_f64() * 1e3);
        for (n, (layers, show, player)) in all.iter().enumerate() {
            assert_eq!(dope_show_window(*show, layers[0].0 as u64, 5000), 1);
            let from = layers[0].asked();
            wait("rätt film", *show, || layers[0].asked() > from + 2 && if n % 2 == 0 { red } else { blue }(colour(*show, &layers[0])));
            let now = numbers(*show);
            println!("nummer {n}: {} visade av spelaren, {now:?}", shown(*player));
            assert!(now.running == 1 && now.drawn > 100 && shown(*player) > 100);
        }
        let begun = Instant::now();
        for (_, show, player) in &all {
            dope_show_free(*show);
            dope_free(*player);
        }
        println!("MÄTT nio stängda: {:.0} ms", begun.elapsed().as_secs_f64() * 1e3);
        assert!(begun.elapsed() < Duration::from_secs(5));
    }
}

/// The program's memory in MB, as Activity Monitor counts it.
fn footprint() -> f64 {
    let mut out = [0u64; 12];
    // SAFETY: rusage_info_v0 is 96 bytes, and place nine is ri_phys_footprint.
    assert_eq!(unsafe { proc_pid_rusage(std::process::id() as i32, 0, out.as_mut_ptr()) }, 0);
    out[9] as f64 / 1e6
}

/// `vanishes` must see a reference that someone has forgotten, otherwise the other tests prove nothing.
#[test]
fn en_glomd_andel_marks() {
    let _pool = Pool::new();
    let layer = Layer::new(Way::Fresh);
    let raw = layer.0;
    let gone = layer.1.clone();
    // SAFETY: our own extra reference, which is released once.
    unsafe {
        send!(raw, c"retain");
        assert!(!layer.vanishes(), "den glömda andelen syntes inte");
        send!(raw, c"release");
    }
    assert!(gone.load(Relaxed), "lagret försvann inte med den sista andelen");
}

#[test]
#[ignore = "mäter hela programmets minne, så det ska köras ensamt"]
fn manga_varv_lamnar_inget_kvar() {
    let (_film, address) = film("red", 5);
    let layer = Layer::new(Way::Fresh);
    let mut at = Vec::new();
    for round in 0..60 {
        let _pool = Pool::new();
        let other = Layer::new(Way::Fresh);
        // SAFETY: according to the header file, and everything is released every round.
        unsafe {
            let show = start(&layer, 1280, 720);
            let player = dope_new(c"finnsinte".as_ptr());
            assert_eq!(dope_open(player, address.as_ptr()), 0);
            dope_show_player(show, player);
            wait("bilder", show, || numbers(show).drawn > 5);
            assert_eq!(dope_show_window(show, other.0 as u64, 5000), 1);
            wait("det andra lagret", show, || other.asked() > 1);
            dope_show_free(show);
            dope_free(player);
        }
        assert!(other.vanishes(), "varv {round} lämnade kvar ett lager");
        if round % 10 == 9 {
            at.push(footprint());
        }
    }
    std::thread::sleep(Duration::from_millis(200));
    println!("MÄTT minnet vart tionde varv: {at:.0?} MB");
    let _pool = Pool::new();
    assert!(layer.vanishes(), "något varv lämnade kvar en andel i lagret");
    assert!(at[5] - at[1] < 60.0, "{at:?}");
}
