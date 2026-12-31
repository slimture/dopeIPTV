//! Showing on a thread of its own, through the interface.
use super::{Handle, guard, write_message};
use crate::show::{self, Numbers, Show};
use std::ffi::c_char;
#[allow(unused_imports)]
use std::ffi::c_void;
use std::time::Duration;

fn time(ms: i32) -> Duration {
    Duration::from_millis(ms.max(0) as u64)
}

/// # Safety
/// `context` is an NSOpenGLContext, and `out` holds `size` bytes or is null.
#[cfg(target_os = "macos")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_mac(context: *const c_void, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: according to the header.
    let made = guard(Err("internal error".into()), || unsafe { show::mac::Mac::new(context) }.and_then(|screen| Show::new(Box::new(screen))));
    // SAFETY: as above.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `layer` is a live CAMetalLayer or null, and the call is made in the window's thread. `out` as above.
#[cfg(target_os = "macos")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_metal(layer: *const c_void, out: *mut c_char, size: usize) -> *mut Show {
    let made = guard(Err("internal error".into()), || {
        // SAFETY: according to the header.
        let screen = unsafe { show::metal::Metal::new(layer) }?;
        let card = screen.card();
        let mut show = Show::on(Box::new(screen), layer as usize)?;
        show.card = card;
        Ok(show)
    });
    // SAFETY: as above.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `window` is a live window on the X server that `display` names, which is a text or
/// null. `out` holds `size` bytes or is null.
#[cfg(target_os = "linux")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_x11(display: *const c_char, window: u64, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: according to the header.
    let made = guard(Err("internal error".into()), || unsafe { show::egl::Egl::x11(display) }.and_then(|screen| Show::on(Box::new(screen), window as usize)));
    // SAFETY: as above.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `display` is a live wl_display or null, and `surface` a live wl_surface. `out` as above.
#[cfg(target_os = "linux")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_wayland(display: *mut c_void, surface: *mut c_void, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: according to the header.
    let made = guard(Err("internal error".into()), || unsafe { show::egl::Egl::wayland(display, surface) }.and_then(|screen| Show::on(Box::new(screen), surface as usize)));
    // SAFETY: as above.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `window` is a live ANativeWindow. `out` as above.
#[cfg(target_os = "android")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_android(window: *mut c_void, out: *mut c_char, size: usize) -> *mut Show {
    let made = guard(Err("internal error".into()), || {
        if window.is_null() {
            return Err("the window is missing".into());
        }
        Show::on(Box::new(show::egl::Egl::android()?), window as usize)
    });
    // SAFETY: as above.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `window` is a live HWND that belongs to the calling thread. `out` as above.
#[cfg(windows)]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_windows(window: *mut c_void, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: according to the header.
    let made = guard(Err("internal error".into()), || unsafe { show::direct3d::Windows::new(window) }.and_then(|screen| Show::on(Box::new(screen), window as usize)));
    // SAFETY: as above.
    unsafe { give(made, out, size) }
}

/// # Safety
/// As `dope_show_player`, and `window` is null or lives until it has been replaced.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_window(show: *mut Show, window: u64, timeout_ms: i32) -> i32 {
    guard(0, || {
        // SAFETY: according to the header.
        let Some(show) = (unsafe { show::of(show) }) else { return 0 };
        // OpenGL in Windows wants the window's own thread to set it up.
        #[cfg(windows)]
        if show::direct3d::opengl() {
            // SAFETY: as above.
            unsafe { show::wgl::prepare(window as usize as *mut c_void) };
        }
        // A new layer is set up here, because it belongs to the window's thread.
        #[cfg(target_os = "macos")]
        if let Some(card) = show.card.as_ref().filter(|_| window != 0)
            // SAFETY: as above.
            && !unsafe { show::metal::prepare(card, window as usize as *const c_void) }
        {
            return 0;
        }
        show.set_window(window as usize, time(timeout_ms)).into()
    })
}

/// # Safety
/// `out` holds `size` bytes or is null.
#[cfg_attr(all(target_vendor = "apple", not(target_os = "macos")), allow(dead_code))]
unsafe fn give(made: Result<Show, String>, out: *mut c_char, size: usize) -> *mut Show {
    match made {
        Ok(show) => Box::into_raw(Box::new(show)),
        Err(error) => {
            // SAFETY: as above.
            unsafe { write_message(&error, out, size) };
            std::ptr::null_mut()
        }
    }
}

/// # Safety
/// `show` is null or from one of the functions above and not released, and `player` is null or from `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_player(show: *mut Show, player: *mut Handle) {
    // SAFETY: according to the header.
    guard((), || unsafe { show::of(show).into_iter().for_each(|s| s.set_player(player)) });
}

/// # Safety
/// As `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_size(show: *mut Show, framebuffer: u32, width: i32, height: i32, turned: i32) {
    // SAFETY: according to the header.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(|s| s.set_target(framebuffer, width, height, turned != 0)));
}

/// # Safety
/// As `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_black(show: *mut Show, on: i32) {
    // SAFETY: according to the header.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(|s| s.set_black(on != 0)));
}

/// # Safety
/// As `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_hdr(show: *mut Show, on: i32) {
    // SAFETY: according to the header.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(|s| s.set_hdr(on != 0)));
}

/// # Safety
/// As `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_redraw(show: *mut Show) {
    // SAFETY: according to the header.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(Show::redraw));
}

/// # Safety
/// As `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_pause(show: *mut Show, timeout_ms: i32) -> i32 {
    // SAFETY: according to the header.
    guard(0, || unsafe { show::of(show) }.is_some_and(|s| s.pause(time(timeout_ms))).into())
}

/// # Safety
/// As `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_resume(show: *mut Show) {
    // SAFETY: according to the header.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(Show::resume));
}

/// # Safety
/// As `dope_show_player`, and `out` holds `size` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_get(show: *mut Show, out: *mut Numbers, size: usize) {
    // SAFETY: according to the header.
    unsafe {
        let Some(show) = show::of(show).filter(|_| !out.is_null()) else { return };
        let numbers = guard(Numbers::default(), || show.numbers());
        // An older header has fewer fields.
        out.cast::<u8>().copy_from_nonoverlapping((&raw const numbers).cast(), size.min(size_of::<Numbers>()));
    }
}

/// # Safety
/// As `dope_show_player`, and `show` is not used again.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_free(show: *mut Show) {
    if !show.is_null() {
        // SAFETY: released once.
        guard((), || drop(unsafe { Box::from_raw(show) }));
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn dope_show_lock(timeout_ms: i32) -> i32 {
    guard(0, || show::lock((timeout_ms >= 0).then(|| time(timeout_ms))).into())
}

#[unsafe(no_mangle)]
pub extern "C" fn dope_show_unlock() {
    guard((), show::unlock);
}
