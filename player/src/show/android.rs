//! HDR in a window on Android (ANativeWindow), which is a SurfaceView or TextureView in the app.
//!
//! Written after Khronos' descriptions of EGL_EXT_gl_colorspace_bt2020_linear (which includes PQ),
//! EGL_EXT_surface_SMPTE2086_metadata and EGL_EXT_surface_CTA861_3_metadata, and Android's description
//! of ANativeWindow_setBuffersDataSpace. Everything is loaded at run time, so that older phones work as
//! before: if any of what is necessary is missing, HDR is converted to ordinary picture.
//!
//! The window remembers its color space when the surface disappears. Therefore the one that applied from
//! the start is read, and restored when the picture is ordinary again. The functions for that came in
//! Android 9 (API 28).
use super::wide::{Answer, Dresser, Light};
use std::ffi::{CStr, c_char, c_void};
#[cfg(target_os = "android")]
use std::ptr::null_mut;

const NONE: i32 = 0x3038;
const EXTENSIONS: i32 = 0x3055;
const COLORSPACE: i32 = 0x309d;
const PQ: i32 = 0x3340;
/// ADATASPACE_BT2020_PQ: BT.2020, PQ and full range.
const SPACE_PQ: i32 = 6 << 16 | 7 << 22 | 1 << 27;
/// EGL counts the values for light and color in steps this small.
const SCALE: u32 = 50_000;
/// Red, green and blue as x and y, white, and then most and least light, in EGL's order.
const SCREEN: [i32; 10] = [0x3341, 0x3342, 0x3343, 0x3344, 0x3345, 0x3346, 0x3347, 0x3348, 0x3349, 0x334a];
const LIGHT: [i32; 2] = [0x3360, 0x3361];

/// The system's functions.
#[derive(Clone, Copy)]
pub(crate) struct Calls {
    pub query: unsafe extern "C" fn(*mut c_void, i32) -> *const c_char,
    pub attribute: unsafe extern "C" fn(*mut c_void, *mut c_void, i32, i32) -> u32,
    /// `ANativeWindow_getBuffersDataSpace` and `ANativeWindow_setBuffersDataSpace`.
    pub space: Option<(unsafe extern "C" fn(*mut c_void) -> i32, unsafe extern "C" fn(*mut c_void, i32) -> i32)>,
}

/// What the phone can do.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Can {
    /// The surface is told the color space when it is created. Otherwise we tell the window.
    colorspace: bool,
    screen: bool,
    light: bool,
}

pub(crate) struct Phone {
    display: *mut c_void,
    calls: Calls,
    can: Option<Can>,
    window: usize,
    /// The window's color space from the start, once we have changed it.
    before: Option<i32>,
    /// The surface that is in HDR, and what it has been told.
    told: Option<Light>,
}

// SAFETY: everything is used in one thread at a time.
unsafe impl Send for Phone {}

impl Phone {
    #[cfg(target_os = "android")]
    pub fn new() -> Result<Self, String> {
        type Get = unsafe extern "C" fn(*mut c_void) -> *mut c_void;
        let egl = crate::library::open(&[c"libEGL.so"]).ok_or("EGL is not on this phone")?;
        // SAFETY: the functions look like this according to the system's header files, and the libraries are
        // never closed.
        unsafe {
            let get = std::mem::transmute::<*mut c_void, Get>(crate::library::find(egl, c"eglGetDisplay")?);
            let calls = Calls {
                query: std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*mut c_void, i32) -> *const c_char>(crate::library::find(egl, c"eglQueryString")?),
                attribute: std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*mut c_void, *mut c_void, i32, i32) -> u32>(crate::library::find(egl, c"eglSurfaceAttrib")?),
                space: crate::library::open(&[c"libnativewindow.so", c"libandroid.so"]).and_then(|library| {
                    let find = |name| crate::library::find(library, name).ok();
                    Some((
                        std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*mut c_void) -> i32>(find(c"ANativeWindow_getBuffersDataSpace")?),
                        std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*mut c_void, i32) -> i32>(find(c"ANativeWindow_setBuffersDataSpace")?),
                    ))
                }),
            };
            Ok(Self::with(get(null_mut()), calls))
        }
    }

    /// The display must be initialized when someone asks about HDR.
    pub fn with(display: *mut c_void, calls: Calls) -> Self {
        Self { display, calls, can: None, window: 0, before: None, told: None }
    }

    #[cfg(target_os = "android")]
    pub fn display(&self) -> *mut c_void {
        self.display
    }

    fn can(&mut self) -> Can {
        *self.can.get_or_insert_with(|| {
            // SAFETY: the display is initialized, and the text lives as long as it does.
            let all = unsafe {
                let text = (self.calls.query)(self.display, EXTENSIONS);
                if text.is_null() { Default::default() } else { CStr::from_ptr(text).to_string_lossy() }
            };
            let has = |name| all.split(' ').any(|one| one == name);
            Can {
                colorspace: has("EGL_KHR_gl_colorspace") && has("EGL_EXT_gl_colorspace_bt2020_pq"),
                screen: has("EGL_EXT_surface_SMPTE2086_metadata"),
                light: has("EGL_EXT_surface_CTA861_3_metadata"),
            }
        })
    }

    /// Restores the window's own color space, if we have changed it.
    fn restore(&mut self) {
        if let (Some(before), Some((_, set))) = (self.before.take(), self.calls.space) {
            // SAFETY: the window lives until the program has been told that it is released.
            unsafe { set(self.window as *mut c_void, before) };
        }
    }
}

impl Dresser for Phone {
    fn window(&mut self, window: usize) {
        self.restore();
        (self.window, self.told) = (window, None);
    }

    fn ask(&mut self, _: &Light) -> Answer {
        // If the color space cannot be restored the next film would get the wrong colors.
        if self.calls.space.is_some() { Answer::Yes } else { Answer::No }
    }

    fn attributes(&mut self) -> &[i32] {
        if let (None, Some((get, _))) = (self.before, self.calls.space) {
            // SAFETY: as in `restore`. An error is a negative number.
            self.before = Some(unsafe { get(self.window as *mut c_void) }.max(0));
        }
        if self.can().colorspace { &[COLORSPACE, PQ, NONE] } else { &[NONE] }
    }

    fn made(&mut self, _: *mut c_void, wide: bool) -> bool {
        self.told = None;
        if !wide {
            self.restore();
            return true;
        }
        let Some((_, set)) = self.calls.space else { return false };
        // SAFETY: as in `restore`.
        self.can().colorspace || unsafe { set(self.window as *mut c_void, SPACE_PQ) } == 0
    }

    fn show(&mut self, surface: *mut c_void, light: Option<&Light>) {
        let Some(light) = light.filter(|light| self.told != Some(**light)) else { return };
        self.told = Some(*light);
        let can = self.can();
        // SAFETY: the surface is alive. The phone has said that it accepts the values, and a no changes nothing.
        let tell = |(name, value): (i32, u32)| {
            unsafe { (self.calls.attribute)(self.display, surface, name, value as i32) };
        };
        if can.screen
            && let Some(screen) = light.screen
        {
            let [r, g, b] = screen.primaries;
            let places = [r.0, r.1, g.0, g.1, b.0, b.1, screen.white.0, screen.white.1].map(u32::from);
            // The colors are already in steps of 1/50000, and the light in 1/10000. Everything fits, because
            // `Light` has a limit.
            let all = places.into_iter().chain([screen.brightest / 10_000 * SCALE, screen.darkest * 5]);
            SCREEN.into_iter().zip(all).for_each(tell);
        }
        if can.light {
            LIGHT.into_iter().zip([light.most * SCALE, light.average * SCALE]).for_each(tell);
        }
    }
}

#[cfg(test)]
mod tests {
    //! A pretend Android. The window remembers its color space, as on a real phone.
    use super::*;
    use crate::demux::Mastering;
    use std::cell::{Cell, RefCell};
    use std::ptr::null_mut;

    thread_local! {
        static SPACE: Cell<i32> = const { Cell::new(0) };
        static SETS: Cell<usize> = const { Cell::new(0) };
        static BROKEN: Cell<bool> = const { Cell::new(false) };
        static EXTRAS: Cell<&'static CStr> = const { Cell::new(c"") };
        static TOLD: RefCell<Vec<(i32, i32)>> = const { RefCell::new(Vec::new()) };
    }

    const NEW: &CStr = c"EGL_KHR_gl_colorspace EGL_EXT_gl_colorspace_bt2020_pq EGL_EXT_surface_SMPTE2086_metadata EGL_EXT_surface_CTA861_3_metadata";

    unsafe extern "C" fn query(_: *mut c_void, name: i32) -> *const c_char {
        assert_eq!(name, EXTENSIONS);
        EXTRAS.get().as_ptr()
    }

    unsafe extern "C" fn attribute(_: *mut c_void, _: *mut c_void, name: i32, value: i32) -> u32 {
        TOLD.with_borrow_mut(|told| told.push((name, value)));
        1
    }

    unsafe extern "C" fn get(_: *mut c_void) -> i32 {
        SPACE.get()
    }

    unsafe extern "C" fn set(_: *mut c_void, space: i32) -> i32 {
        if BROKEN.get() {
            return -22;
        }
        SETS.set(SETS.get() + 1);
        SPACE.set(space);
        0
    }

    fn phone(extras: &'static CStr, new: bool) -> Phone {
        EXTRAS.set(extras);
        let mut phone = Phone::with(null_mut(), Calls { query, attribute, space: new.then_some((get, set)) });
        phone.window(1);
        phone
    }

    /// The way EGL creates a surface, which changes the window's color space only when it is given one.
    fn surface(phone: &mut Phone, wide: bool) -> bool {
        if wide && phone.attributes() == [COLORSPACE, PQ, NONE] {
            SPACE.set(SPACE_PQ);
        }
        phone.made(null_mut(), wide)
    }

    const FILM: Light = Light { most: 1000, average: 400, screen: None };

    #[test]
    fn fonstret_far_tillbaka_sin_fargrymd() {
        assert_eq!(SPACE_PQ, 163_971_072);
        for extras in [NEW, c"EGL_KHR_gl_colorspace EGL_EXT_gl_colorspace_bt2020_pq_other", c""] {
            for before in [0, 142_671_872] {
                SPACE.set(before);
                let mut phone = phone(extras, true);
                assert_eq!(phone.ask(&FILM), Answer::Yes);
                assert!(surface(&mut phone, false));
                assert_eq!(SPACE.get(), before);
                for _ in 0..2 {
                    assert!(surface(&mut phone, true));
                    assert_eq!(SPACE.get(), SPACE_PQ);
                    assert!(surface(&mut phone, false));
                    assert_eq!(SPACE.get(), before);
                }
                assert!(surface(&mut phone, true));
                phone.window(0);
                assert_eq!(SPACE.get(), before, "också när appen tar tillbaka fönstret");
            }
        }
    }

    #[test]
    fn aldre_telefoner_ror_inte_fonstret() {
        let mut phone = phone(NEW, false);
        assert_eq!(phone.ask(&FILM), Answer::No);
        assert!(surface(&mut phone, false));
        phone.show(null_mut(), None);
        phone.window(0);
        assert_eq!((SETS.get(), TOLD.with_borrow(Vec::len)), (0, 0));
    }

    #[test]
    fn ett_nej_fran_fonstret_blir_vanlig_bild() {
        let mut phone = phone(c"", true);
        BROKEN.set(true);
        assert!(!surface(&mut phone, true));
        BROKEN.set(false);
        assert!(surface(&mut phone, false));
        assert_eq!(SPACE.get(), 0);
    }

    #[test]
    fn ljuset_sags_en_gang_till_varje_yta() {
        let screen = Mastering { primaries: [(34_000, 16_000), (13_250, 34_500), (7500, 3000)], white: (15_635, 16_450), brightest: 100_000_000, darkest: 50 };
        let film = Light { most: 10_000, average: 400, screen: Some(screen) };
        let told = || TOLD.take();
        let mut phone = phone(NEW, true);
        surface(&mut phone, true);
        phone.show(null_mut(), Some(&film));
        let all = told();
        assert_eq!(all.len(), 12);
        assert_eq!([all[0], all[7], all[8], all[9]], [(0x3341, 34_000), (0x3348, 16_450), (0x3349, 500_000_000), (0x334a, 250)]);
        assert_eq!(all[10..], [(0x3360, 500_000_000), (0x3361, 20_000_000)]);
        phone.show(null_mut(), Some(&film));
        assert_eq!(told(), [], "samma igen");
        phone.show(null_mut(), Some(&FILM));
        assert_eq!(told(), [(0x3360, 50_000_000), (0x3361, 20_000_000)], "utan uppgift om skärmen");
        surface(&mut phone, true);
        phone.show(null_mut(), Some(&film));
        assert_eq!(told().len(), 12, "en ny yta");
        // A phone without the extensions gets no unknown names.
        let mut phone = super::tests::phone(c"", true);
        surface(&mut phone, true);
        phone.show(null_mut(), Some(&film));
        assert_eq!(told(), []);
    }
}
