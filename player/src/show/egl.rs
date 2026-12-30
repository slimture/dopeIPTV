//! Display on Linux and Android, with a context of our own from EGL on the program's window.
//!
//! In X11 the player has its own connection to the server, so that it never shares locks with the
//! program's. In Wayland the surface belongs to the program's connection, and EGL reads it in a queue
//! of its own.
//!
//! Films in HDR get a surface of their own with at least ten bits per color, if the window and the display
//! support it (`wide.rs`, `colors.rs` and `android.rs`). A window never has two surfaces at once: neither
//! Android nor Wayland tolerates that.
use super::wide::{Answer, Dresser, Light, Rules};
use super::{Screen, Shared};
use crate::video::Picture;
use std::ffi::{CStr, c_char, c_void};
use std::ptr::null_mut;
use std::sync::Arc;
use std::time::{Duration, Instant};

const LIBRARY: &CStr = if cfg!(target_os = "android") { c"libEGL.so" } else { c"libEGL.so.1" };

crate::library::library! { "EGL" in &[LIBRARY];
    fn eglInitialize(display: *mut c_void, major: *mut i32, minor: *mut i32) -> u32;
    fn eglTerminate(display: *mut c_void) -> u32;
    fn eglBindAPI(api: u32) -> u32;
    fn eglChooseConfig(display: *mut c_void, wanted: *const i32, out: *mut *mut c_void, room: i32, count: *mut i32) -> u32;
    fn eglGetConfigAttrib(display: *mut c_void, config: *mut c_void, name: i32, out: *mut i32) -> u32;
    fn eglCreateContext(display: *mut c_void, config: *mut c_void, share: *mut c_void, wanted: *const i32) -> *mut c_void;
    fn eglDestroyContext(display: *mut c_void, context: *mut c_void) -> u32;
    fn eglCreateWindowSurface(display: *mut c_void, config: *mut c_void, window: *mut c_void, wanted: *const i32) -> *mut c_void;
    fn eglDestroySurface(display: *mut c_void, surface: *mut c_void) -> u32;
    fn eglMakeCurrent(display: *mut c_void, draw: *mut c_void, read: *mut c_void, context: *mut c_void) -> u32;
    fn eglSwapInterval(display: *mut c_void, interval: i32) -> u32;
    fn eglSwapBuffers(display: *mut c_void, surface: *mut c_void) -> u32;
    fn eglGetProcAddress(name: *const c_char) -> *const c_void;
    fn eglReleaseThread() -> u32;
}

const NONE: i32 = 0x3038;
const OPENGL: (u32, i32) = (0x30a2, 0x8);
const OPENGL_ES: (u32, i32) = (0x30a0, 0x40);
const ALPHA: i32 = 0x3021;
const BLUE: i32 = 0x3022;
const GREEN: i32 = 0x3023;
const RED: i32 = 0x3024;
#[cfg(target_os = "linux")]
const NATIVE_VISUAL: i32 = 0x302e;
/// The best there is, then what the system itself picks, and last the one for phones.
const CONTEXTS: [((u32, i32), &[i32]); 3] =
    [(OPENGL, &[0x3098, 3, 0x30fb, 2, 0x30fd, 1, NONE]), (OPENGL, &[NONE]), (OPENGL_ES, &[0x3098, 3, NONE])];

/// How often we ask whether an answer has come, when no new picture asks anyway.
const ASK: Duration = Duration::from_millis(5);
/// How long it is worth redrawing a still picture for the sake of the answer.
const PATIENCE: Duration = Duration::from_secs(1);

/// Displays other than the default one.
#[cfg(target_os = "linux")]
mod platform {
    use std::ffi::c_void;

    pub const X11: u32 = 0x31d5;
    pub const WAYLAND: u32 = 0x31d8;

    crate::library::library! { "EGL" in &[super::LIBRARY];
        fn eglGetPlatformDisplay(platform: u32, native: *mut c_void, wanted: *const isize) -> *mut c_void;
    }

    /// # Safety
    /// `native` is an open display of that kind.
    pub unsafe fn display(platform: u32, native: *mut c_void) -> Result<*mut c_void, String> {
        load()?;
        // SAFETY: as stated above.
        Ok(unsafe { eglGetPlatformDisplay(platform, native, std::ptr::null()) })
    }
}

/// The little that is needed from Xlib.
#[cfg(target_os = "linux")]
mod x11 {
    use std::ffi::{c_char, c_int, c_ulong, c_void};
    use std::sync::Mutex;

    type Handler = Option<unsafe extern "C" fn(*mut c_void, *mut c_void) -> c_int>;

    crate::library::library! { "X11" in &[c"libX11.so.6"];
        fn XInitThreads() -> c_int;
        fn XOpenDisplay(name: *const c_char) -> *mut c_void;
        fn XCloseDisplay(display: *mut c_void) -> c_int;
        fn XGetWindowAttributes(display: *mut c_void, window: c_ulong, out: *mut c_void) -> c_int;
        fn XVisualIDFromVisual(visual: *mut c_void) -> c_ulong;
        fn XSetErrorHandler(handler: Handler) -> Handler;
    }

    /// Our connections, and the one that handled errors before us.
    static OURS: Mutex<(Vec<usize>, Option<Handler>)> = Mutex::new((Vec::new(), None));

    /// A window can disappear at any time. Xlib otherwise ends the whole program then.
    unsafe extern "C" fn failed(display: *mut c_void, error: *mut c_void) -> c_int {
        let before = {
            let Ok(ours) = OURS.lock() else { return 0 };
            if ours.0.contains(&(display as usize)) {
                return 0;
            }
            ours.1.flatten()
        };
        // SAFETY: the error is not ours, and goes to the one that would otherwise have received it.
        before.map_or(0, |before| unsafe { before(display, error) })
    }

    /// # Safety
    /// `name` is a string or null.
    pub unsafe fn open(name: *const c_char) -> Result<*mut c_void, String> {
        load()?;
        // SAFETY: as stated above.
        unsafe {
            XInitThreads();
            let display = XOpenDisplay(name);
            if display.is_null() {
                return Err("the display could not be reached".into());
            }
            let mut ours = OURS.lock().unwrap();
            ours.0.push(display as usize);
            if ours.1.is_none() {
                ours.1 = Some(XSetErrorHandler(Some(failed)));
            }
            Ok(display)
        }
    }

    /// # Safety
    /// From `open`, and not used again.
    pub unsafe fn close(display: *mut c_void) {
        // SAFETY: as stated above. It is ours until it is closed.
        unsafe { XCloseDisplay(display) };
        OURS.lock().unwrap().0.retain(|&d| d != display as usize);
    }

    /// The window's way of showing colors and its bits per pixel, if the window exists.
    ///
    /// # Safety
    /// `display` is from `open`.
    pub unsafe fn visual(display: *mut c_void, window: usize) -> Option<(i32, i32)> {
        // XWindowAttributes is 136 bytes. After six integers comes the address of the Visual.
        let mut out = [0usize; 32];
        // SAFETY: as stated above.
        unsafe {
            if XGetWindowAttributes(display, window as c_ulong, out.as_mut_ptr().cast()) == 0 {
                return None;
            }
            let bytes = out.as_ptr().cast::<u8>();
            let (depth, visual) = (bytes.add(20).cast::<i32>().read(), bytes.add(24).cast::<*mut c_void>().read());
            (!visual.is_null()).then(|| (XVisualIDFromVisual(visual) as i32, depth))
        }
    }
}

/// The display that a surface in Wayland belongs to. From 1.23 (2024) the library answers that.
#[cfg(target_os = "linux")]
mod client {
    use std::ffi::c_void;

    /// Everything in libwayland-client from 1.18 to 1.22 starts like this: a `wl_object` and then the display.
    #[repr(C)]
    struct Proxy {
        interface: *const c_void,
        implementation: *const c_void,
        id: u32,
        display: *mut c_void,
    }

    /// # Safety
    /// `surface` is a live wl_surface.
    pub unsafe fn display(surface: *mut c_void) -> Result<*mut c_void, String> {
        let library = crate::library::open(&[c"libwayland-client.so.0"]).ok_or("Wayland is not on this computer")?;
        // SAFETY: the library is open, and the function looks like this according to its header.
        unsafe {
            if let Ok(get) = crate::library::find(library, c"wl_proxy_get_display") {
                return Ok(std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*mut c_void) -> *mut c_void>(get)(surface));
            }
            before(surface, crate::library::find(library, c"wl_display_interface").map_err(|e| format!("Wayland: {e}"))?)
        }
    }

    /// The function came in 1.23. Ubuntu 24.04 and Debian 12 have older ones, and there the display is read
    /// from the surface. It is taken only if it says itself that it is a display.
    ///
    /// # Safety
    /// `surface` is a live wl_surface from 1.18 to 1.22.
    unsafe fn before(surface: *mut c_void, interface: *const c_void) -> Result<*mut c_void, String> {
        // SAFETY: as stated above. The display starts the same way as the surface.
        unsafe {
            let display = (*surface.cast::<Proxy>()).display;
            if display.is_null() || !display.cast::<Proxy>().is_aligned() || (*display.cast::<Proxy>()).interface != interface {
                return Err("Wayland: the display can't be found from the window".into());
            }
            Ok(display)
        }
    }

    #[cfg(test)]
    mod tests {
        use super::{Proxy, before};
        use std::{ffi::c_void, ptr::{from_mut, from_ref, null, null_mut}};

        #[test]
        fn skarmen_lases_ur_ytan_i_aldre_wayland() {
            let (kind, other) = (1u64, 2u64);
            let kind: *const c_void = from_ref(&kind).cast();
            let mut screen = Proxy { interface: kind, implementation: null(), id: 1, display: null_mut() };
            let screen: *mut c_void = from_mut(&mut screen).cast();
            let ask = |display| {
                let mut surface = Proxy { interface: null(), implementation: null(), id: 7, display };
                // SAFETY: the surface and the display are alive.
                unsafe { before(from_mut(&mut surface).cast(), kind) }
            };
            assert_eq!(ask(screen), Ok(screen));
            assert!(ask(null_mut()).is_err());
            assert!(ask(screen.wrapping_byte_add(1)).is_err(), "misaligned address");
            let mut wrong = Proxy { interface: from_ref(&other).cast(), implementation: null(), id: 1, display: null_mut() };
            assert!(ask(from_mut(&mut wrong).cast()).is_err(), "not a display");
        }
    }
}

/// The window that EGL draws in, in Wayland.
#[cfg(target_os = "linux")]
mod wayland {
    use std::ffi::c_void;

    crate::library::library! { "Wayland" in &[c"libwayland-egl.so.1"];
        fn wl_egl_window_create(surface: *mut c_void, width: i32, height: i32) -> *mut c_void;
        fn wl_egl_window_destroy(window: *mut c_void);
        fn wl_egl_window_resize(window: *mut c_void, width: i32, height: i32, x: i32, y: i32);
    }

    pub fn ready() -> Result<(), String> {
        load()
    }

    /// # Safety
    /// `surface` is a live wl_surface.
    pub unsafe fn create(surface: usize, [w, h]: [i32; 2]) -> *mut c_void {
        // SAFETY: as stated above.
        unsafe { wl_egl_window_create(surface as *mut c_void, w, h) }
    }

    /// # Safety
    /// From `create`, as for `destroy`.
    pub unsafe fn resize(window: *mut c_void, [w, h]: [i32; 2]) {
        // SAFETY: as stated above.
        unsafe { wl_egl_window_resize(window, w, h, 0, 0) };
    }

    /// # Safety
    /// From `create`, and not used again.
    pub unsafe fn destroy(window: *mut c_void) {
        // SAFETY: as stated above.
        unsafe { wl_egl_window_destroy(window) };
    }
}

pub struct Egl {
    display: *mut c_void,
    /// Our own connection to the X server, otherwise null.
    #[cfg_attr(target_os = "android", allow(dead_code))]
    own: *mut c_void,
    /// The display is also the program's, and may stay running after us.
    shared: bool,
    configs: Vec<*mut c_void>,
    /// The ones for HDR, looked up only when they are needed.
    deep: Option<Vec<*mut c_void>>,
    api: u32,
    kind: i32,
    context: *mut c_void,
    /// The program's window, and what EGL has made of it.
    window: usize,
    middle: *mut c_void,
    surface: *mut c_void,
    size: [i32; 2],
    current: bool,
    /// How the system is told that the surface is in HDR. Missing in X11, which does not have it.
    dresser: Option<Box<dyn Dresser>>,
    rules: Rules,
    /// How the next picture is to be shown, and whether the surface is made for HDR.
    look: Option<Light>,
    wide: bool,
    /// When we started waiting for the system's answer.
    since: Option<Instant>,
    woken: Option<Arc<Shared>>,
}

// SAFETY: everything is used in one thread at a time, and the context is not current when it moves.
unsafe impl Send for Egl {}

impl Egl {
    /// # Safety
    /// `name` is a string, or null for the default display.
    #[cfg(target_os = "linux")]
    pub unsafe fn x11(name: *const c_char) -> Result<Self, String> {
        load()?;
        // SAFETY: as stated above. `Egl` closes the connection, also when something goes wrong.
        unsafe {
            let own = x11::open(name)?;
            let mut this = Self::empty(null_mut(), own);
            this.display = platform::display(platform::X11, own)?;
            this.ready()
        }
    }

    /// # Safety
    /// `surface` is a live wl_surface, and `display` its wl_display or null.
    #[cfg(target_os = "linux")]
    pub unsafe fn wayland(display: *mut c_void, surface: *mut c_void) -> Result<Self, String> {
        load()?;
        wayland::ready()?;
        // Older Qt gives a serial number instead of an address.
        if (surface as usize) < 0x10000 || !(surface as usize).is_multiple_of(align_of::<usize>()) {
            return Err("the window is not a surface in Wayland".into());
        }
        // SAFETY: as stated above.
        let display = if display.is_null() { unsafe { client::display(surface)? } } else { display };
        if display.is_null() {
            return Err("the display is missing".into());
        }
        // SAFETY: as stated above.
        unsafe {
            let mut this = Self::empty(platform::display(platform::WAYLAND, display)?, null_mut()).ready()?;
            this.dresser = super::colors::Colors::new(display).map(|colors| Box::new(colors) as Box<dyn Dresser>);
            Ok(this)
        }
    }

    /// The window is an ANativeWindow, given with `window`.
    #[cfg(target_os = "android")]
    pub fn android() -> Result<Self, String> {
        load()?;
        let phone = super::android::Phone::new()?;
        // SAFETY: the default display, which always exists.
        let mut this = unsafe { Self::empty(phone.display(), null_mut()).ready()? };
        this.dresser = Some(Box::new(phone));
        Ok(this)
    }

    fn empty(display: *mut c_void, own: *mut c_void) -> Self {
        Self {
            display, own, shared: own.is_null(), configs: Vec::new(), deep: None, api: 0, kind: 0, context: null_mut(), window: 0, middle: null_mut(),
            surface: null_mut(), size: [1; 2], current: false, dresser: None, rules: Rules::default(), look: None, wide: false, since: None, woken: None,
        }
    }

    unsafe fn ready(mut self) -> Result<Self, String> {
        // SAFETY: the display is open, and all lists end with NONE.
        unsafe {
            if self.display.is_null() || eglInitialize(self.display, null_mut(), null_mut()) == 0 {
                return Err("EGL can't use the display".into());
            }
            for ((api, kind), wanted) in CONTEXTS {
                self.configs = self.choose(kind, 8);
                let Some(&first) = self.configs.first() else { continue };
                if eglBindAPI(api) == 0 {
                    continue;
                }
                // A context without a format of its own works with all windows. Otherwise it gets the first one.
                for config in [null_mut(), first] {
                    self.context = eglCreateContext(self.display, config, null_mut(), wanted.as_ptr());
                    if !self.context.is_null() {
                        (self.api, self.kind) = (api, kind);
                        return Ok(self);
                    }
                }
            }
        }
        Err("EGL gave no context for OpenGL".into())
    }

    /// All formats for windows with that many bits per color. Sixteen is floating point. Without
    /// transparency first.
    unsafe fn choose(&self, kind: i32, bits: i32) -> Vec<*mut c_void> {
        // SAFETY: the display is running, and `found` holds as many as stated.
        unsafe {
            // Floating point must be asked for, and an older EGL then says no to all of it.
            let float = if bits == 16 { [0x3339, 0x333b, NONE] } else { [NONE; 3] };
            let wanted = [0x3033, 0x4, 0x3040, kind, RED, bits, GREEN, bits, BLUE, bits, float[0], float[1], float[2]];
            let (mut found, mut count) = ([null_mut(); 256], 0);
            if eglChooseConfig(self.display, wanted.as_ptr(), found.as_mut_ptr(), 256, &mut count) == 0 {
                return Vec::new();
            }
            let mut all = found[..count.clamp(0, 256) as usize].to_vec();
            all.retain(|&config| [RED, GREEN, BLUE].iter().all(|&color| self.attribute(config, color) == bits));
            all.sort_by_key(|&config| self.attribute(config, ALPHA));
            all
        }
    }

    unsafe fn attribute(&self, config: *mut c_void, name: i32) -> i32 {
        let mut out = 0;
        // SAFETY: the display is running, and the format is its own.
        unsafe { eglGetConfigAttrib(self.display, config, name, &mut out) };
        out
    }

    fn waits(&self) -> bool {
        self.since.is_some_and(|since| since.elapsed() < PATIENCE)
    }

    /// Makes the surface, in HDR when `look` says so.
    unsafe fn make_surface(&mut self) -> bool {
        // SAFETY: the window lives until the program has been told that it is released.
        unsafe {
            self.wide = self.look.is_some();
            if self.wide && self.deep.is_none() {
                // NVIDIA's driver has nothing with ten bits in Wayland, but sixteen in floating point. PQ works just
                // as well there.
                let ten = self.choose(self.kind, 10);
                self.deep = Some(if ten.is_empty() { self.choose(self.kind, 16) } else { ten });
            }
            #[cfg(target_os = "android")]
            {
                self.middle = self.window as *mut c_void;
            }
            #[cfg(target_os = "linux")]
            if self.own.is_null() {
                self.middle = wayland::create(self.window, self.size);
            } else {
                let Some((visual, depth)) = x11::visual(self.own, self.window) else { return false };
                // EGL lists only one of several identical visuals, and the window may have one of the others.
                let same = |&config: &*mut c_void| self.attribute(config, NATIVE_VISUAL) == visual;
                let alike = |&config: &*mut c_void| !same(&config) && 24 + self.attribute(config, ALPHA) == depth;
                let all = self.configs.iter().copied();
                self.surface = all.clone().filter(same).chain(all.filter(alike)).take(8)
                    .map(|config| eglCreateWindowSurface(self.display, config, self.window as *mut c_void, &NONE))
                    .find(|surface| !surface.is_null()).unwrap_or(null_mut());
            }
            if !self.middle.is_null() {
                let configs = if self.wide { self.deep.as_ref() } else { Some(&self.configs) };
                let wanted = self.dresser.as_mut().filter(|_| self.wide).map_or(&[NONE][..], |d| d.attributes());
                if let Some(&config) = configs.and_then(|all| all.first()) {
                    self.surface = eglCreateWindowSurface(self.display, config, self.middle, wanted.as_ptr());
                }
            }
            if self.surface.is_null() || !self.dresser.as_mut().is_none_or(|d| d.made(self.surface, self.wide)) {
                self.drop_surface();
            }
        }
        !self.surface.is_null()
    }

    /// Leaves the window. The context is not current after that.
    fn drop_surface(&mut self) {
        // SAFETY: everything is our own and is released once.
        unsafe {
            if self.current {
                eglMakeCurrent(self.display, null_mut(), null_mut(), null_mut());
                self.current = false;
            }
            if !self.surface.is_null() {
                eglDestroySurface(self.display, self.surface);
            }
            #[cfg(target_os = "linux")]
            if !self.middle.is_null() {
                wayland::destroy(self.middle);
            }
        }
        (self.surface, self.middle) = (null_mut(), null_mut());
    }
}

impl Screen for Egl {
    fn meet(&mut self, shared: &Arc<Shared>) {
        self.woken = Some(shared.clone());
    }

    fn window(&mut self, window: usize) {
        self.drop_surface();
        self.window = window;
        self.rules.window();
        self.look = None;
        self.dresser.iter_mut().for_each(|d| d.window(window));
    }

    fn lends(&self) -> bool {
        cfg!(target_os = "android")
    }

    fn size(&mut self, size: [i32; 2]) {
        #[cfg(target_os = "linux")]
        if self.size != size && !self.middle.is_null() {
            // SAFETY: our own, and no one is drawing right now.
            unsafe { wayland::resize(self.middle, size) };
        }
        self.size = size;
    }

    fn hdr(&mut self, on: bool) {
        self.rules.on(on);
    }

    fn picture(&mut self, picture: Option<&Picture>) {
        let Some(dresser) = &mut self.dresser else { return };
        let (now, mut waits) = (Instant::now(), false);
        let ask = |light: &Light| {
            let answer = dresser.ask(light);
            waits = answer == Answer::Wait;
            answer
        };
        self.look = self.rules.next(picture.map(|p| Light::of(&p.format)), ask, now);
        self.since = waits.then(|| self.since.unwrap_or(now));
    }

    fn wide(&self) -> bool {
        self.wide
    }

    fn ready(&mut self, asked: bool, fresh: bool) -> Result<(), Duration> {
        // A still picture is redrawn when the answer has come. A new one never waits for it.
        let wait = !asked && !fresh && self.waits() && self.dresser.as_mut().is_some_and(|d| d.waiting());
        if wait { Err(ASK) } else { Ok(()) }
    }

    fn address(&self, name: &CStr) -> *const c_void {
        // SAFETY: the name ends with a zero.
        unsafe { eglGetProcAddress(name.as_ptr()) }
    }

    fn begin(&mut self) -> bool {
        if !self.surface.is_null() && self.wide != self.look.is_some() {
            // The window shows the previous picture until the next swap.
            self.drop_surface();
        }
        if self.current {
            return true;
        }
        // SAFETY: everything is our own, and this thread is the only one that uses it.
        unsafe {
            if self.window == 0 || eglBindAPI(self.api) == 0 {
                return false;
            }
            loop {
                self.current = (!self.surface.is_null() || self.make_surface())
                    && eglMakeCurrent(self.display, self.surface, self.surface, self.context) != 0;
                if self.current {
                    // The swap does not wait for the display: a hidden window could have waited forever.
                    eglSwapInterval(self.display, 0);
                    return true;
                }
                self.drop_surface();
                // If ten bits did not work it goes back to what it was, at once.
                if self.look.take().is_none() {
                    return false;
                }
                self.rules.broke();
            }
        }
    }

    fn begin_last(&mut self) -> bool {
        // SAFETY: as above. Most GPUs can run without a window.
        self.begin() || unsafe {
            self.current = eglBindAPI(self.api) != 0 && eglMakeCurrent(self.display, null_mut(), null_mut(), self.context) != 0;
            self.current
        }
    }

    fn swap(&mut self) -> bool {
        if let Some(dresser) = &mut self.dresser {
            dresser.show(self.surface, self.look.as_ref());
        }
        if self.waits() {
            self.woken.iter().for_each(|shared| shared.again());
        }
        // SAFETY: as above.
        if unsafe { eglSwapBuffers(self.display, self.surface) } == 0 {
            // The window or the surface disappeared. The next picture tries again.
            self.drop_surface();
            return false;
        }
        true
    }

    fn end(&mut self) {}

    fn leave(&mut self) {
        self.drop_surface();
        self.dresser = None;
        // SAFETY: nothing is current in the thread any more.
        unsafe {
            eglMakeCurrent(self.display, null_mut(), null_mut(), null_mut());
            eglReleaseThread();
        }
        self.current = false;
    }
}

impl Drop for Egl {
    fn drop(&mut self) {
        self.drop_surface();
        self.dresser = None;
        // SAFETY: everything is released once.
        unsafe {
            if !self.context.is_null() {
                eglDestroyContext(self.display, self.context);
            }
            if !self.shared && !self.display.is_null() {
                eglTerminate(self.display);
            }
            #[cfg(target_os = "linux")]
            if !self.own.is_null() {
                x11::close(self.own);
            }
        }
    }
}
