//! The display on its own thread in a real window in Windows. Wine needs a screen for it, so there
//! nothing is tested without DISPLAY.
#![cfg(windows)]
use dopeplayer::show::{Numbers, Show, direct3d};
use std::ffi::{CStr, CString, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::atomic::Ordering::Relaxed;
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

mod common;
use common::{Temp, ffmpeg};

type Handle = *mut c_void;

#[link(name = "user32", kind = "raw-dylib")]
unsafe extern "system" {
    fn CreateWindowExW(
        extra: u32, class: *const u16, name: *const u16, style: u32, x: i32, y: i32, w: i32, h: i32, parent: Handle, menu: Handle, app: Handle,
        data: *const c_void,
    ) -> Handle;
    fn DestroyWindow(window: Handle) -> i32;
    fn GetDC(window: Handle) -> Handle;
    fn ReleaseDC(window: Handle, dc: Handle) -> i32;
    fn PeekMessageW(message: *mut [usize; 8], window: Handle, first: u32, last: u32, remove: u32) -> i32;
    fn DispatchMessageW(message: *const [usize; 8]) -> isize;
}

#[link(name = "gdi32", kind = "raw-dylib")]
unsafe extern "system" {
    fn GetPixel(dc: Handle, x: i32, y: i32) -> u32;
}

/// The red film is really on the screen there. The window's own surface is black under it.
fn red(x: i32) {
    // SAFETY: null is the whole screen.
    unsafe {
        let dc = GetDC(null_mut());
        let [red, green, blue, _] = GetPixel(dc, x, 90).to_le_bytes();
        ReleaseDC(null_mut(), dc);
        assert!(red > 200 && green < 40 && blue < 40, "{red} {green} {blue}");
    }
}

#[allow(improper_ctypes)]
unsafe extern "C" {
    fn dope_new(device: *const c_char) -> *mut c_void;
    fn dope_free(player: *mut c_void);
    fn dope_open(player: *mut c_void, address: *const c_char) -> i32;
    fn dope_show_windows(window: Handle, error: *mut c_char, size: usize) -> *mut Show;
    fn dope_show_window(show: *mut Show, window: u64, timeout_ms: i32) -> i32;
    fn dope_show_player(show: *mut Show, player: *mut c_void);
    fn dope_show_size(show: *mut Show, framebuffer: u32, w: i32, h: i32, turned: i32);
    fn dope_show_hdr(show: *mut Show, on: i32);
    fn dope_show_get(show: *mut Show, out: *mut Numbers, size: usize);
    fn dope_show_free(show: *mut Show);
}

/// Which way the program draws applies to all of it, so one test at a time.
static ONE: Mutex<()> = Mutex::new(());

fn drawn_by(direct: bool) -> MutexGuard<'static, ()> {
    let one = ONE.lock().unwrap_or_else(PoisonError::into_inner);
    direct3d::choose(!direct);
    direct3d::BREAK.store(0, Relaxed);
    one
}

fn window(x: i32) -> Handle {
    let class: Vec<u16> = "STATIC\0".encode_utf16().collect();
    // SAFETY: Windows' own window class. WS_POPUP and WS_VISIBLE.
    let made = unsafe { CreateWindowExW(0, class.as_ptr(), null(), 0x9000_0000, x, 0, 320, 180, null_mut(), null_mut(), null_mut(), null()) };
    assert!(!made.is_null());
    made
}

/// The window's own loop, until that many new pictures have been shown.
fn wait(what: &str, show: *mut Show, count: u64) -> Numbers {
    let get = || {
        let mut out = Numbers::default();
        // SAFETY: `out` is as large as stated.
        unsafe { dope_show_get(show, &mut out, size_of::<Numbers>()) };
        out
    };
    let (from, begun) = (get().shown, Instant::now());
    loop {
        let now = get();
        if now.shown >= from + count {
            println!("{what}: {count} bilder på {:?}, {now:?}", begun.elapsed());
            return now;
        }
        assert!(begun.elapsed() < Duration::from_secs(20) && now.running == 1, "{what}: {now:?}");
        let mut message = [0; 8];
        // SAFETY: MSG is 48 bytes.
        while unsafe { PeekMessageW(&mut message, null_mut(), 0, 0, 1) } != 0 {
            // SAFETY: just fetched.
            unsafe { DispatchMessageW(&message) };
        }
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn spelar_i_ett_fonster_som_byts_och_slapps() {
    let _one = drawn_by(false);
    change_and_release();
    assert!(no_screen() || direct3d::opengl());
}

#[test]
fn direct3d_i_ett_fonster_som_byts_och_slapps() {
    let _one = drawn_by(true);
    let before = direct3d::DRAWN.load(Relaxed);
    change_and_release();
    let drawn = direct3d::DRAWN.load(Relaxed) - before;
    println!("{drawn} bilder med Direct3D");
    assert!(no_screen() || drawn >= 75 && !direct3d::opengl());
}

fn no_screen() -> bool {
    std::env::var_os("PROVA_MED").is_some() && std::env::var_os("DISPLAY").is_none_or(|d| d.is_empty())
}

fn change_and_release() {
    if std::env::var_os("PROVA_MED").is_some() && std::env::var_os("DISPLAY").is_none_or(|d| d.is_empty()) {
        println!("ingen skärm, så inget provades");
        return;
    }
    let film = Temp::with("visning-w.ts", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=320x180:r=25,format=yuv420p", "-t", "20", "-c:v", "mpeg2video", "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    let (one, two, mut text) = (window(0), window(330), [0 as c_char; 200]);
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let show = dope_show_windows(one, text.as_mut_ptr(), text.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        let player = dope_new(c"finnsinte".as_ptr());
        dope_show_size(show, 0, 320, 180, 1);
        dope_show_player(show, player);
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        wait("första", show, 25);
        red(160);
        assert_eq!(dope_show_window(show, two as u64, 5000), 1);
        DestroyWindow(one);
        wait("andra", show, 25);
        red(490);
        assert_eq!(dope_show_window(show, 0, 5000), 1);
        DestroyWindow(two);
        let three = window(100);
        assert_eq!(dope_show_window(show, three as u64, 5000), 1);
        wait("tredje", show, 25);
        red(260);
        assert_eq!(dope_show_window(show, 0, 5000), 1);
        dope_show_free(show);
        dope_free(player);
        DestroyWindow(three);
        assert!(dope_show_windows(null_mut(), text.as_mut_ptr(), text.len()).is_null());
    }
}

/// The screen under Wine is not in HDR mode, and the extension in OpenGL does not exist. Then the film
/// must run exactly as before, however often the program says so and the window is changed.
#[test]
fn en_film_i_hdr_gar_vidare_nar_skarmen_inte_kan() {
    let _one = drawn_by(false);
    hdr_film();
}

#[test]
fn direct3d_med_en_film_i_hdr_nar_skarmen_inte_kan() {
    let _one = drawn_by(true);
    hdr_film();
    assert!(no_screen() || !direct3d::opengl());
}

/// A few failures are made good, and when it never works OpenGL goes on with the same film in the same
/// window, without the program having to do anything.
#[test]
fn opengl_tar_over_nar_direct3d_inte_gar() {
    if no_screen() {
        println!("ingen skärm, så inget provades");
        return;
    }
    let _one = drawn_by(true);
    let film = Temp::with("visning-w-byte.ts", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=320x180:r=25,format=yuv420p", "-t", "20", "-c:v", "mpeg2video", "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    let (one, two, mut text) = (window(0), window(330), [0 as c_char; 200]);
    // SAFETY: as above.
    unsafe {
        let show = dope_show_windows(one, text.as_mut_ptr(), text.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        let player = dope_new(c"finnsinte".as_ptr());
        dope_show_size(show, 0, 320, 180, 1);
        dope_show_player(show, player);
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        wait("med Direct3D", show, 15);
        red(160);
        direct3d::BREAK.store(2, Relaxed);
        wait("efter två fel", show, 15);
        assert!(!direct3d::opengl());
        direct3d::BREAK.store(u32::MAX, Relaxed);
        wait("med OpenGL", show, 15);
        red(160);
        assert!(direct3d::opengl());
        assert_eq!(dope_show_window(show, two as u64, 5000), 1);
        DestroyWindow(one);
        wait("med OpenGL i nästa fönster", show, 15);
        red(490);
        dope_show_free(show);
        dope_free(player);
        DestroyWindow(two);
    }
}

fn hdr_film() {
    if std::env::var_os("PROVA_MED").is_some() && std::env::var_os("DISPLAY").is_none_or(|d| d.is_empty()) {
        println!("ingen skärm, så inget provades");
        return;
    }
    let tags = "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:log-level=error";
    let film = Temp::with("visning-w-hdr.ts", &ffmpeg(&["-f", "lavfi", "-i", "testsrc2=s=320x180:r=25,format=yuv420p10le", "-t", "20", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", tags, "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    let (one, two, mut text) = (window(0), window(330), [0 as c_char; 200]);
    // SAFETY: as above.
    unsafe {
        let show = dope_show_windows(one, text.as_mut_ptr(), text.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        let player = dope_new(c"finnsinte".as_ptr());
        dope_show_hdr(show, 1);
        dope_show_size(show, 0, 320, 180, 1);
        dope_show_player(show, player);
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        assert_eq!(wait("påslagen", show, 25).hdr, 0, "omräknad");
        dope_show_hdr(show, 0);
        wait("avslagen", show, 25);
        dope_show_hdr(show, 1);
        assert_eq!(dope_show_window(show, two as u64, 5000), 1);
        DestroyWindow(one);
        dope_show_size(show, 0, 200, 120, 1);
        assert_eq!(wait("nytt fönster", show, 25).hdr, 0, "omräknad");
        dope_show_free(show);
        dope_free(player);
        DestroyWindow(two);
    }
}
