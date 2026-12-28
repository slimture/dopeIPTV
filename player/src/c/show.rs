//! Visningen på egen tråd, genom gränssnittet.
use super::{Handle, guard, write_text};
use crate::show::{self, Numbers, Show};
use std::ffi::c_char;
#[allow(unused_imports)]
use std::ffi::c_void;
use std::time::Duration;

fn time(ms: i32) -> Duration {
    Duration::from_millis(ms.max(0) as u64)
}

/// # Safety
/// `context` är ett NSOpenGLContext, och `out` rymmer `size` bytes eller är noll.
#[cfg(target_os = "macos")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_mac(context: *const c_void, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: enligt huvudfilen.
    let made = guard(Err("internt fel".into()), || unsafe { show::mac::Mac::new(context) }.and_then(|screen| Show::new(Box::new(screen))));
    // SAFETY: enligt ovan.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `layer` är ett levande CAMetalLayer eller noll, och anropet görs i fönstrets tråd. `out` som ovan.
#[cfg(target_os = "macos")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_metal(layer: *const c_void, out: *mut c_char, size: usize) -> *mut Show {
    let made = guard(Err("internt fel".into()), || {
        // SAFETY: enligt huvudfilen.
        let screen = unsafe { show::metal::Metal::new(layer) }?;
        let card = screen.card();
        let mut show = Show::on(Box::new(screen), layer as usize)?;
        show.card = card;
        Ok(show)
    });
    // SAFETY: enligt ovan.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `window` är ett levande fönster hos den X-server som `display` säger, som är en text eller
/// noll. `out` rymmer `size` bytes eller är noll.
#[cfg(target_os = "linux")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_x11(display: *const c_char, window: u64, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: enligt huvudfilen.
    let made = guard(Err("internt fel".into()), || unsafe { show::egl::Egl::x11(display) }.and_then(|screen| Show::on(Box::new(screen), window as usize)));
    // SAFETY: enligt ovan.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `display` är en levande wl_display eller noll, och `surface` en levande wl_surface. `out` som ovan.
#[cfg(target_os = "linux")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_wayland(display: *mut c_void, surface: *mut c_void, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: enligt huvudfilen.
    let made = guard(Err("internt fel".into()), || unsafe { show::egl::Egl::wayland(display, surface) }.and_then(|screen| Show::on(Box::new(screen), surface as usize)));
    // SAFETY: enligt ovan.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `window` är ett levande ANativeWindow. `out` som ovan.
#[cfg(target_os = "android")]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_android(window: *mut c_void, out: *mut c_char, size: usize) -> *mut Show {
    let made = guard(Err("internt fel".into()), || {
        if window.is_null() {
            return Err("fönstret saknas".into());
        }
        Show::on(Box::new(show::egl::Egl::android()?), window as usize)
    });
    // SAFETY: enligt ovan.
    unsafe { give(made, out, size) }
}

/// # Safety
/// `window` är ett levande HWND som hör till tråden som anropar. `out` som ovan.
#[cfg(windows)]
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_windows(window: *mut c_void, out: *mut c_char, size: usize) -> *mut Show {
    // SAFETY: enligt huvudfilen.
    let made = guard(Err("internt fel".into()), || unsafe { show::wgl::Wgl::new(window) }.and_then(|screen| Show::on(Box::new(screen), window as usize)));
    // SAFETY: enligt ovan.
    unsafe { give(made, out, size) }
}

/// # Safety
/// Som `dope_show_player`, och `window` är noll eller lever tills det har bytts bort.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_window(show: *mut Show, window: u64, timeout_ms: i32) -> i32 {
    guard(0, || {
        // SAFETY: enligt huvudfilen.
        let Some(show) = (unsafe { show::of(show) }) else { return 0 };
        // Windows vill att fönstrets egen tråd ställer in det.
        #[cfg(windows)]
        // SAFETY: som ovan.
        unsafe { show::wgl::prepare(window as usize as *mut c_void) };
        // Ett nytt lager ställs in här, för det hör till fönstrets tråd.
        #[cfg(target_os = "macos")]
        if let Some(card) = show.card.as_ref().filter(|_| window != 0)
            // SAFETY: som ovan.
            && !unsafe { show::metal::prepare(card, window as usize as *const c_void) }
        {
            return 0;
        }
        show.set_window(window as usize, time(timeout_ms)).into()
    })
}

/// # Safety
/// `out` rymmer `size` bytes eller är noll.
#[cfg_attr(all(target_vendor = "apple", not(target_os = "macos")), allow(dead_code))]
unsafe fn give(made: Result<Show, String>, out: *mut c_char, size: usize) -> *mut Show {
    match made {
        Ok(show) => Box::into_raw(Box::new(show)),
        Err(error) => {
            // SAFETY: enligt ovan.
            unsafe { write_text(&error, out, size) };
            std::ptr::null_mut()
        }
    }
}

/// # Safety
/// `show` är noll eller från en av funktionerna ovan och inte släppt, och `player` är noll eller från `dope_new`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_player(show: *mut Show, player: *mut Handle) {
    // SAFETY: enligt huvudfilen.
    guard((), || unsafe { show::of(show).into_iter().for_each(|s| s.set_player(player)) });
}

/// # Safety
/// Som `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_size(show: *mut Show, framebuffer: u32, width: i32, height: i32, turned: i32) {
    // SAFETY: enligt huvudfilen.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(|s| s.set_target(framebuffer, width, height, turned != 0)));
}

/// # Safety
/// Som `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_black(show: *mut Show, on: i32) {
    // SAFETY: enligt huvudfilen.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(|s| s.set_black(on != 0)));
}

/// # Safety
/// Som `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_hdr(show: *mut Show, on: i32) {
    // SAFETY: enligt huvudfilen.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(|s| s.set_hdr(on != 0)));
}

/// # Safety
/// Som `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_redraw(show: *mut Show) {
    // SAFETY: enligt huvudfilen.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(Show::redraw));
}

/// # Safety
/// Som `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_pause(show: *mut Show, timeout_ms: i32) -> i32 {
    // SAFETY: enligt huvudfilen.
    guard(0, || unsafe { show::of(show) }.is_some_and(|s| s.pause(time(timeout_ms))).into())
}

/// # Safety
/// Som `dope_show_player`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_resume(show: *mut Show) {
    // SAFETY: enligt huvudfilen.
    guard((), || unsafe { show::of(show) }.into_iter().for_each(Show::resume));
}

/// # Safety
/// Som `dope_show_player`, och `out` rymmer `size` bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_get(show: *mut Show, out: *mut Numbers, size: usize) {
    // SAFETY: enligt huvudfilen.
    unsafe {
        let Some(show) = show::of(show).filter(|_| !out.is_null()) else { return };
        let numbers = guard(Numbers::default(), || show.numbers());
        // En äldre huvudfil har färre fält.
        out.cast::<u8>().copy_from_nonoverlapping((&raw const numbers).cast(), size.min(size_of::<Numbers>()));
    }
}

/// # Safety
/// Som `dope_show_player`, och `show` används inte mer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn dope_show_free(show: *mut Show) {
    if !show.is_null() {
        // SAFETY: släpps en gång.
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
