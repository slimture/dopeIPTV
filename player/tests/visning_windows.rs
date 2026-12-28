//! Visningen på egen tråd i ett riktigt fönster i Windows. Wine behöver en skärm för det, så där
//! provas inget utan DISPLAY.
#![cfg(windows)]
use dopeplayer::show::{Numbers, Show};
use std::ffi::{CStr, CString, c_char, c_void};
use std::ptr::{null, null_mut};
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
    fn PeekMessageW(message: *mut [usize; 8], window: Handle, first: u32, last: u32, remove: u32) -> i32;
    fn DispatchMessageW(message: *const [usize; 8]) -> isize;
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

fn window(x: i32) -> Handle {
    let class: Vec<u16> = "STATIC\0".encode_utf16().collect();
    // SAFETY: Windows egen fönsterklass. WS_POPUP och WS_VISIBLE.
    let made = unsafe { CreateWindowExW(0, class.as_ptr(), null(), 0x9000_0000, x, 0, 320, 180, null_mut(), null_mut(), null_mut(), null()) };
    assert!(!made.is_null());
    made
}

/// Fönstrets egen slinga, tills så många nya bilder har visats.
fn wait(what: &str, show: *mut Show, count: u64) -> Numbers {
    let get = || {
        let mut out = Numbers::default();
        // SAFETY: `out` är så stor som det sägs.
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
        // SAFETY: MSG är 48 byte.
        while unsafe { PeekMessageW(&mut message, null_mut(), 0, 0, 1) } != 0 {
            // SAFETY: nyss hämtat.
            unsafe { DispatchMessageW(&message) };
        }
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn spelar_i_ett_fonster_som_byts_och_slapps() {
    if std::env::var_os("PROVA_MED").is_some() && std::env::var_os("DISPLAY").is_none_or(|d| d.is_empty()) {
        println!("ingen skärm, så inget provades");
        return;
    }
    let film = Temp::with("visning-w.ts", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=320x180:r=25,format=yuv420p", "-t", "20", "-c:v", "mpeg2video", "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    let (one, two, mut text) = (window(0), window(330), [0 as c_char; 200]);
    // SAFETY: enligt huvudfilen, och allt släpps sist.
    unsafe {
        let show = dope_show_windows(one, text.as_mut_ptr(), text.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        let player = dope_new(c"finnsinte".as_ptr());
        dope_show_size(show, 0, 320, 180, 1);
        dope_show_player(show, player);
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        wait("första", show, 25);
        assert_eq!(dope_show_window(show, two as u64, 5000), 1);
        DestroyWindow(one);
        wait("andra", show, 25);
        assert_eq!(dope_show_window(show, 0, 5000), 1);
        DestroyWindow(two);
        let three = window(100);
        assert_eq!(dope_show_window(show, three as u64, 5000), 1);
        wait("tredje", show, 25);
        assert_eq!(dope_show_window(show, 0, 5000), 1);
        dope_show_free(show);
        dope_free(player);
        DestroyWindow(three);
        assert!(dope_show_windows(null_mut(), text.as_mut_ptr(), text.len()).is_null());
    }
}

/// Skärmen under Wine är inte i HDR-läge, och tillägget i OpenGL finns inte. Då ska filmen gå precis
/// som förut, hur ofta programmet än säger till och fönstret än byts.
#[test]
fn en_film_i_hdr_gar_vidare_nar_skarmen_inte_kan() {
    if std::env::var_os("PROVA_MED").is_some() && std::env::var_os("DISPLAY").is_none_or(|d| d.is_empty()) {
        println!("ingen skärm, så inget provades");
        return;
    }
    let tags = "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:log-level=error";
    let film = Temp::with("visning-w-hdr.ts", &ffmpeg(&["-f", "lavfi", "-i", "testsrc2=s=320x180:r=25,format=yuv420p10le", "-t", "20", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", tags, "-f", "mpegts"], &[]));
    let address = CString::new(film.0.clone()).unwrap();
    let (one, two, mut text) = (window(0), window(330), [0 as c_char; 200]);
    // SAFETY: som ovan.
    unsafe {
        let show = dope_show_windows(one, text.as_mut_ptr(), text.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(text.as_ptr()).to_string_lossy());
        let player = dope_new(c"finnsinte".as_ptr());
        dope_show_hdr(show, 1);
        dope_show_size(show, 0, 320, 180, 1);
        dope_show_player(show, player);
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        wait("påslagen", show, 25);
        dope_show_hdr(show, 0);
        wait("avslagen", show, 25);
        dope_show_hdr(show, 1);
        assert_eq!(dope_show_window(show, two as u64, 5000), 1);
        DestroyWindow(one);
        dope_show_size(show, 0, 200, 120, 1);
        wait("nytt fönster", show, 25);
        dope_show_free(show);
        dope_free(player);
        DestroyWindow(two);
    }
}
