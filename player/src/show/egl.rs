//! Visningen i Linux och på Android, med ett eget sammanhang från EGL på programmets fönster.
//!
//! I X11 har spelaren en egen förbindelse till servern, så att den aldrig delar lås med
//! programmets. I Wayland hör ytan till programmets förbindelse, och EGL läser den i en egen kö.
//!
//! Filmer i HDR får en egen yta med minst tio bitar per färg, om fönstret och skärmen klarar det (`wide.rs`,
//! `colors.rs` och `android.rs`). Ett fönster har aldrig två ytor samtidigt: det tål varken Android
//! eller Wayland.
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
/// Det bästa som finns, sedan det som systemet själv väljer, och sist det för telefoner.
const CONTEXTS: [((u32, i32), &[i32]); 3] =
    [(OPENGL, &[0x3098, 3, 0x30fb, 2, 0x30fd, 1, NONE]), (OPENGL, &[NONE]), (OPENGL_ES, &[0x3098, 3, NONE])];

/// Så ofta frågas det om ett svar har kommit, när ingen ny bild frågar ändå.
const ASK: Duration = Duration::from_millis(5);
/// Så länge är det värt att rita om en bild som står still för svarets skull.
const PATIENCE: Duration = Duration::from_secs(1);

/// Skärmar som inte är den vanliga.
#[cfg(target_os = "linux")]
mod platform {
    use std::ffi::c_void;

    pub const X11: u32 = 0x31d5;
    pub const WAYLAND: u32 = 0x31d8;

    crate::library::library! { "EGL" in &[super::LIBRARY];
        fn eglGetPlatformDisplay(platform: u32, native: *mut c_void, wanted: *const isize) -> *mut c_void;
    }

    /// # Safety
    /// `native` är en öppen skärm av den sorten.
    pub unsafe fn display(platform: u32, native: *mut c_void) -> Result<*mut c_void, String> {
        load()?;
        // SAFETY: enligt ovan.
        Ok(unsafe { eglGetPlatformDisplay(platform, native, std::ptr::null()) })
    }
}

/// Det lilla som behövs ur Xlib.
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

    /// Våra förbindelser, och den som tog hand om fel före oss.
    static OURS: Mutex<(Vec<usize>, Option<Handler>)> = Mutex::new((Vec::new(), None));

    /// Ett fönster kan försvinna när som helst. Xlib avslutar annars hela programmet då.
    unsafe extern "C" fn failed(display: *mut c_void, error: *mut c_void) -> c_int {
        let before = {
            let Ok(ours) = OURS.lock() else { return 0 };
            if ours.0.contains(&(display as usize)) {
                return 0;
            }
            ours.1.flatten()
        };
        // SAFETY: felet är inte vårt, och går till den som annars hade fått det.
        before.map_or(0, |before| unsafe { before(display, error) })
    }

    /// # Safety
    /// `name` är en text eller noll.
    pub unsafe fn open(name: *const c_char) -> Result<*mut c_void, String> {
        load()?;
        // SAFETY: enligt ovan.
        unsafe {
            XInitThreads();
            let display = XOpenDisplay(name);
            if display.is_null() {
                return Err("skärmen gick inte att nå".into());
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
    /// Från `open`, och används inte mer.
    pub unsafe fn close(display: *mut c_void) {
        // SAFETY: enligt ovan. Den är vår tills den är stängd.
        unsafe { XCloseDisplay(display) };
        OURS.lock().unwrap().0.retain(|&d| d != display as usize);
    }

    /// Fönstrets sätt att visa färger och dess bitar per punkt, om fönstret finns.
    ///
    /// # Safety
    /// `display` är från `open`.
    pub unsafe fn visual(display: *mut c_void, window: usize) -> Option<(i32, i32)> {
        // XWindowAttributes är 136 byte. Efter sex heltal kommer adressen till Visual.
        let mut out = [0usize; 32];
        // SAFETY: enligt ovan.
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

/// Skärmen som en yta i Wayland hör till. Från 1.23 (2024) svarar biblioteket på det.
#[cfg(target_os = "linux")]
mod client {
    use std::ffi::c_void;

    /// Så börjar allt i libwayland-client från 1.18 till 1.22: ett `wl_object` och sedan skärmen.
    #[repr(C)]
    struct Proxy {
        interface: *const c_void,
        implementation: *const c_void,
        id: u32,
        display: *mut c_void,
    }

    /// # Safety
    /// `surface` är en levande wl_surface.
    pub unsafe fn display(surface: *mut c_void) -> Result<*mut c_void, String> {
        let library = crate::library::open(&[c"libwayland-client.so.0"]).ok_or("Wayland finns inte på datorn")?;
        // SAFETY: biblioteket är öppet, och funktionen ser ut så enligt dess huvudfil.
        unsafe {
            if let Ok(get) = crate::library::find(library, c"wl_proxy_get_display") {
                return Ok(std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*mut c_void) -> *mut c_void>(get)(surface));
            }
            before(surface, crate::library::find(library, c"wl_display_interface").map_err(|e| format!("Wayland: {e}"))?)
        }
    }

    /// Funktionen kom i 1.23. Ubuntu 24.04 och Debian 12 har äldre, och där läses skärmen
    /// ur ytan. Den tas bara om den själv säger att den är en skärm.
    ///
    /// # Safety
    /// `surface` är en levande wl_surface från 1.18 till 1.22.
    unsafe fn before(surface: *mut c_void, interface: *const c_void) -> Result<*mut c_void, String> {
        // SAFETY: enligt ovan. Skärmen börjar likadant som ytan.
        unsafe {
            let display = (*surface.cast::<Proxy>()).display;
            if display.is_null() || !display.cast::<Proxy>().is_aligned() || (*display.cast::<Proxy>()).interface != interface {
                return Err("Wayland: skärmen hittas inte från fönstret".into());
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
                // SAFETY: ytan och skärmen lever.
                unsafe { before(from_mut(&mut surface).cast(), kind) }
            };
            assert_eq!(ask(screen), Ok(screen));
            assert!(ask(null_mut()).is_err());
            assert!(ask(screen.wrapping_byte_add(1)).is_err(), "sned adress");
            let mut wrong = Proxy { interface: from_ref(&other).cast(), implementation: null(), id: 1, display: null_mut() };
            assert!(ask(from_mut(&mut wrong).cast()).is_err(), "inte en skärm");
        }
    }
}

/// Fönstret som EGL ritar i, i Wayland.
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
    /// `surface` är en levande wl_surface.
    pub unsafe fn create(surface: usize, [w, h]: [i32; 2]) -> *mut c_void {
        // SAFETY: enligt ovan.
        unsafe { wl_egl_window_create(surface as *mut c_void, w, h) }
    }

    /// # Safety
    /// Från `create`, liksom för `destroy`.
    pub unsafe fn resize(window: *mut c_void, [w, h]: [i32; 2]) {
        // SAFETY: enligt ovan.
        unsafe { wl_egl_window_resize(window, w, h, 0, 0) };
    }

    /// # Safety
    /// Från `create`, och används inte mer.
    pub unsafe fn destroy(window: *mut c_void) {
        // SAFETY: enligt ovan.
        unsafe { wl_egl_window_destroy(window) };
    }
}

pub struct Egl {
    display: *mut c_void,
    /// Vår egen förbindelse till X-servern, annars noll.
    #[cfg_attr(target_os = "android", allow(dead_code))]
    own: *mut c_void,
    /// Skärmen är också programmets, och får vara i gång efter oss.
    shared: bool,
    configs: Vec<*mut c_void>,
    /// De för HDR, som letas upp först när de behövs.
    deep: Option<Vec<*mut c_void>>,
    api: u32,
    kind: i32,
    context: *mut c_void,
    /// Programmets fönster, och det som EGL har gjort av det.
    window: usize,
    middle: *mut c_void,
    surface: *mut c_void,
    size: [i32; 2],
    current: bool,
    /// Hur systemet får veta att ytan är i HDR. Saknas i X11, som inte har det.
    dresser: Option<Box<dyn Dresser>>,
    rules: Rules,
    /// Hur nästa bild ska visas, och om ytan är gjord för HDR.
    look: Option<Light>,
    wide: bool,
    /// När vi började vänta på systemets svar.
    since: Option<Instant>,
    woken: Option<Arc<Shared>>,
}

// SAFETY: allt används i en tråd i taget, och sammanhanget är inte aktivt när det flyttas.
unsafe impl Send for Egl {}

impl Egl {
    /// # Safety
    /// `name` är en text eller noll, för den vanliga skärmen.
    #[cfg(target_os = "linux")]
    pub unsafe fn x11(name: *const c_char) -> Result<Self, String> {
        load()?;
        // SAFETY: enligt ovan. `Egl` stänger förbindelsen, också när något går fel.
        unsafe {
            let own = x11::open(name)?;
            let mut this = Self::empty(null_mut(), own);
            this.display = platform::display(platform::X11, own)?;
            this.ready()
        }
    }

    /// # Safety
    /// `surface` är en levande wl_surface, och `display` dess wl_display eller noll.
    #[cfg(target_os = "linux")]
    pub unsafe fn wayland(display: *mut c_void, surface: *mut c_void) -> Result<Self, String> {
        load()?;
        wayland::ready()?;
        // Äldre Qt ger ett löpnummer i stället för en adress.
        if (surface as usize) < 0x10000 || !(surface as usize).is_multiple_of(align_of::<usize>()) {
            return Err("fönstret är ingen yta i Wayland".into());
        }
        // SAFETY: enligt ovan.
        let display = if display.is_null() { unsafe { client::display(surface)? } } else { display };
        if display.is_null() {
            return Err("skärmen saknas".into());
        }
        // SAFETY: enligt ovan.
        unsafe {
            let mut this = Self::empty(platform::display(platform::WAYLAND, display)?, null_mut()).ready()?;
            this.dresser = super::colors::Colors::new(display).map(|colors| Box::new(colors) as Box<dyn Dresser>);
            Ok(this)
        }
    }

    /// Fönstret är ett ANativeWindow, som ges med `window`.
    #[cfg(target_os = "android")]
    pub fn android() -> Result<Self, String> {
        load()?;
        let phone = super::android::Phone::new()?;
        // SAFETY: den vanliga skärmen, som alltid finns.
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
        // SAFETY: skärmen är öppen, och alla listor slutar med NONE.
        unsafe {
            if self.display.is_null() || eglInitialize(self.display, null_mut(), null_mut()) == 0 {
                return Err("EGL kan inte använda skärmen".into());
            }
            for ((api, kind), wanted) in CONTEXTS {
                self.configs = self.choose(kind, 8);
                let Some(&first) = self.configs.first() else { continue };
                if eglBindAPI(api) == 0 {
                    continue;
                }
                // Ett sammanhang utan eget format går till alla fönster. Annars får det bli det första.
                for config in [null_mut(), first] {
                    self.context = eglCreateContext(self.display, config, null_mut(), wanted.as_ptr());
                    if !self.context.is_null() {
                        (self.api, self.kind) = (api, kind);
                        return Ok(self);
                    }
                }
            }
        }
        Err("EGL gav inget sammanhang för OpenGL".into())
    }

    /// Alla format för fönster med så många bitar per färg. Sexton är flyttal. Utan genomskinlighet först.
    unsafe fn choose(&self, kind: i32, bits: i32) -> Vec<*mut c_void> {
        // SAFETY: skärmen är i gång, och `found` rymmer så många som det sägs.
        unsafe {
            // Flyttal måste frågas efter, och en äldre EGL säger då nej till alltihop.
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
        // SAFETY: skärmen är i gång, och formatet är dess eget.
        unsafe { eglGetConfigAttrib(self.display, config, name, &mut out) };
        out
    }

    fn waits(&self) -> bool {
        self.since.is_some_and(|since| since.elapsed() < PATIENCE)
    }

    /// Gör ytan, i HDR när `look` säger det.
    unsafe fn make_surface(&mut self) -> bool {
        // SAFETY: fönstret lever tills programmet har fått svar på att det är släppt.
        unsafe {
            self.wide = self.look.is_some();
            if self.wide && self.deep.is_none() {
                // NVIDIA:s drivrutin har inget med tio bitar i Wayland, men sexton i flyttal. PQ går lika bra där.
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
                // EGL räknar bara upp ett av flera likadana sätt, och fönstret kan ha ett av de andra.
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

    /// Lämnar fönstret. Sammanhanget är inte aktivt efter det.
    fn drop_surface(&mut self) {
        // SAFETY: allt är vårt eget och släpps en gång.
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
            // SAFETY: vårt eget, och ingen ritar just nu.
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
        // En bild som står still ritas om när svaret har kommit. En ny väntar aldrig på det.
        let wait = !asked && !fresh && self.waits() && self.dresser.as_mut().is_some_and(|d| d.waiting());
        if wait { Err(ASK) } else { Ok(()) }
    }

    fn address(&self, name: &CStr) -> *const c_void {
        // SAFETY: namnet slutar med en nolla.
        unsafe { eglGetProcAddress(name.as_ptr()) }
    }

    fn begin(&mut self) -> bool {
        if !self.surface.is_null() && self.wide != self.look.is_some() {
            // Fönstret visar den förra bilden tills nästa byte.
            self.drop_surface();
        }
        if self.current {
            return true;
        }
        // SAFETY: allt är vårt eget, och tråden är den enda som använder det.
        unsafe {
            if self.window == 0 || eglBindAPI(self.api) == 0 {
                return false;
            }
            loop {
                self.current = (!self.surface.is_null() || self.make_surface())
                    && eglMakeCurrent(self.display, self.surface, self.surface, self.context) != 0;
                if self.current {
                    // Bytet väntar inte på skärmen: ett dolt fönster hade kunnat få vänta för alltid.
                    eglSwapInterval(self.display, 0);
                    return true;
                }
                self.drop_surface();
                // Gick det inte med tio bitar blir det genast som förut.
                if self.look.take().is_none() {
                    return false;
                }
                self.rules.broke();
            }
        }
    }

    fn begin_last(&mut self) -> bool {
        // SAFETY: som ovan. De flesta kort klarar att vara i gång utan fönster.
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
        // SAFETY: som ovan.
        if unsafe { eglSwapBuffers(self.display, self.surface) } == 0 {
            // Fönstret eller ytan försvann. Nästa bild provar igen.
            self.drop_surface();
            return false;
        }
        true
    }

    fn end(&mut self) {}

    fn leave(&mut self) {
        self.drop_surface();
        self.dresser = None;
        // SAFETY: inget är aktivt i tråden längre.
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
        // SAFETY: allt släpps en gång.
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
