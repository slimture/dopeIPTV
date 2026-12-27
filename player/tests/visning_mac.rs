//! Visningen på egen tråd i ett riktigt NSOpenGLContext, utan fönster. Bilden läses ur en egen yta.
#![cfg(target_os = "macos")]
use std::ffi::{CStr, CString, c_char, c_int, c_void};
use std::ptr::{null, null_mut};
use std::time::{Duration, Instant};

mod common;
use common::{Temp, ffmpeg};

type Raw = *mut c_void;

#[link(name = "objc", kind = "dylib")]
unsafe extern "C" {
    fn objc_msgSend();
    fn objc_getClass(name: *const c_char) -> Raw;
    fn sel_registerName(name: *const c_char) -> Raw;
}
#[link(name = "AppKit", kind = "framework")]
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
// Funktionerna finns i biblioteket som provet redan hör ihop med.
use dopeplayer as _;
#[repr(C)]
#[derive(Default, Debug)]
struct Numbers {
    counts: [u64; 2],
    times: [f64; 6],
    running: i32,
    reserved: i32,
}
unsafe extern "C" {
    fn dope_new(device: *const c_char) -> Raw;
    fn dope_free(player: Raw);
    fn dope_open(player: Raw, address: *const c_char) -> i32;
    fn dope_show_mac(context: Raw, error: *mut c_char, size: usize) -> Raw;
    fn dope_show_player(show: Raw, player: Raw);
    fn dope_show_size(show: Raw, framebuffer: u32, w: i32, h: i32, turned: i32);
    fn dope_show_pause(show: Raw, timeout_ms: i32) -> i32;
    fn dope_show_resume(show: Raw);
    fn dope_show_get(show: Raw, out: *mut Numbers, size: usize);
    fn dope_show_free(show: Raw);
    fn dope_show_lock(timeout_ms: i32) -> i32;
    fn dope_show_unlock();
}

macro_rules! send {
    ($object:expr, $name:literal $(, $value:expr => $type:ty)*) => {
        std::mem::transmute::<unsafe extern "C" fn(), unsafe extern "C" fn(Raw, Raw $(, $type)*) -> Raw>(objc_msgSend)($object, sel_registerName($name.as_ptr()) $(, $value)*)
    };
}

fn class(name: &CStr) -> Raw {
    // SAFETY: namnet slutar med en nolla.
    unsafe { objc_getClass(name.as_ptr()) }
}

#[test]
fn spelar_i_ett_sammanhang_fran_appkit() {
    // SAFETY: typerna är metodernas, och allt släpps sist.
    unsafe {
        let mut error = [0; 200];
        assert!(dope_show_mac(null_mut(), error.as_mut_ptr(), error.len()).is_null());
        println!("utan sammanhang: {}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
        // Dubbla buffertar, åtta bitar och OpenGL 4.1.
        let wanted = [5u32, 8, 24, 99, 0x4100, 0];
        let format = send!(send!(class(c"NSOpenGLPixelFormat"), c"alloc"), c"initWithAttributes:", wanted.as_ptr() => *const u32);
        if format.is_null() {
            println!("ingen OpenGL på den här datorn, hoppar över");
            return;
        }
        let context = send!(send!(class(c"NSOpenGLContext"), c"alloc"), c"initWithFormat:shareContext:", format => Raw, null_mut() => Raw);
        assert!(!context.is_null());
        let cgl = send!(context, c"CGLContextObj");
        send!(context, c"makeCurrentContext");
        let (mut framebuffer, mut buffer) = (0, 0);
        glGenFramebuffers(1, &mut framebuffer);
        glGenRenderbuffers(1, &mut buffer);
        glBindRenderbuffer(0x8d41, buffer);
        glRenderbufferStorage(0x8d41, 0x8058, 64, 36);
        glBindFramebuffer(0x8d40, framebuffer);
        glFramebufferRenderbuffer(0x8d40, 0x8ce0, 0x8d41, buffer);
        send!(class(c"NSOpenGLContext"), c"clearCurrentContext");

        let show = dope_show_mac(context, error.as_mut_ptr(), error.len());
        assert!(!show.is_null(), "{}", CStr::from_ptr(error.as_ptr()).to_string_lossy());
        dope_show_size(show, framebuffer, 64, 36, 1);
        let film = Temp::with("visning.ts", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=320x180:r=25,format=yuv420p", "-t", "6", "-c:v", "mpeg2video", "-f", "mpegts"], &[]));
        let address = CString::new(film.0.clone()).unwrap();
        let player = dope_new(null());
        assert_eq!(dope_open(player, address.as_ptr()), 0);
        dope_show_player(show, player);
        let numbers = || {
            let mut out = Numbers::default();
            dope_show_get(show, &mut out, size_of::<Numbers>());
            out
        };
        let end = Instant::now() + Duration::from_secs(20);
        while numbers().counts[0] < 25 {
            assert!(Instant::now() < end && numbers().running == 1, "{:?}", numbers());
            // Som fönstrets tråd när storleken ändras, medan bilderna går.
            CGLLockContext(cgl);
            assert_eq!(dope_show_lock(5000), 1);
            send!(context, c"update");
            dope_show_unlock();
            CGLUnlockContext(cgl);
            std::thread::sleep(Duration::from_millis(5));
        }
        println!("{:?}", numbers());
        assert_eq!(dope_show_pause(show, 5000), 1);
        CGLLockContext(cgl);
        send!(context, c"makeCurrentContext");
        let mut pixel = [0u8; 4];
        glBindFramebuffer(0x8d40, framebuffer);
        glReadPixels(32, 18, 1, 1, 0x1908, 0x1401, pixel.as_mut_ptr().cast());
        send!(class(c"NSOpenGLContext"), c"clearCurrentContext");
        CGLUnlockContext(cgl);
        dope_show_resume(show);
        assert!(pixel[0] > 200 && pixel[1] < 40 && pixel[2] < 40, "{pixel:?}");
        dope_show_free(show);
        dope_free(player);
        send!(context, c"release");
        send!(format, c"release");
    }
}
