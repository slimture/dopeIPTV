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
#[repr(C)]
#[derive(Default, Debug)]
struct Numbers {
    counts: [u64; 2],
    times: [f64; 7],
    running: i32,
    reserved: i32,
}
unsafe extern "C" {
    fn dope_new(device: *const c_char) -> Raw;
    fn dope_free(player: Raw);
    fn dope_set(player: Raw, name: *const c_char, value: *const c_char) -> i32;
    fn dope_event(player: Raw, after: u64, text: *mut c_char, size: usize) -> u64;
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

#[link(name = "dl", kind = "dylib")]
unsafe extern "C" {
    fn dlsym(library: Raw, name: *const c_char) -> Raw;
}

/// Ett sammanhang med dubbla buffertar, åtta bitar och OpenGL 4.1, om datorn har det.
unsafe fn context() -> Option<Raw> {
    // SAFETY: typerna är metodernas.
    unsafe {
        let wanted = [5u32, 8, 24, 99, 0x4100, 0];
        let format = send!(send!(class(c"NSOpenGLPixelFormat"), c"alloc"), c"initWithAttributes:", wanted.as_ptr() => *const u32);
        if format.is_null() {
            println!("ingen OpenGL på den här datorn, hoppar över");
            return None;
        }
        Some(send!(send!(class(c"NSOpenGLContext"), c"alloc"), c"initWithFormat:shareContext:", format => Raw, null_mut() => Raw))
    }
}

unsafe extern "C" {
    fn pthread_set_qos_class_self_np(class: u32, relative: i32) -> i32;
}

/// Vad varje del av en bild kostar i 50 bilder i sekunden, med programvarans bilder. Mäts bara.
#[test]
#[ignore = "mätning"]
fn delarna() {
    use dopeplayer::demux::{Demuxer, auto::Auto, keys::Keys};
    use std::sync::atomic::Ordering::Relaxed;
    let [small, pictures] = ["320x180", "1920x1080"].map(|size| {
        let film = Temp::with("visning-delar.ts", &ffmpeg(&["-f", "lavfi", "-i", &format!("testsrc2=s={size}:r=50,format=yuv420p"), "-frames:v", "20", "-c:v", "libx264", "-preset", "veryfast", "-f", "mpegts"], &[]));
        let mut demuxer = Auto::new(None, Keys::default());
        demuxer.push(&film.read());
        demuxer.finish();
        let track = demuxer.tracks()[0].clone();
        let mut decoder = dopeplayer::video::Decoder::with_threads(track.codec, &track.private, 4).unwrap();
        while let Some(packet) = demuxer.next_packet() {
            decoder.push(&packet);
        }
        decoder.finish();
        std::iter::from_fn(|| decoder.next_picture(true)).map(std::sync::Arc::new).collect::<Vec<_>>()
    });
    // SAFETY: sammanhanget är aktivt i den här tråden hela tiden.
    unsafe {
        pthread_set_qos_class_self_np(0x21, 0);
        let Some(context) = context() else { return };
        send!(context, c"makeCurrentContext");
        let (mut framebuffer, mut buffer) = (0, 0);
        glGenFramebuffers(1, &mut framebuffer);
        glGenRenderbuffers(1, &mut buffer);
        glBindRenderbuffer(0x8d41, buffer);
        glRenderbufferStorage(0x8d41, 0x8058, 1920, 1080);
        glBindFramebuffer(0x8d40, framebuffer);
        glFramebufferRenderbuffer(0x8d40, 0x8ce0, 0x8d41, buffer);
        for round in 0..8 {
            // Vad som ritades före, om bilden går genom bufferten, och ytans storlek under mätningen.
            let (what, buffered, w, h) = [
                ("nya texturer", true, 1920, 1080), ("nya texturer", false, 1920, 1080),
                ("efter förminskad liten film", true, 1920, 1080), ("förminskad", true, 1280, 720),
            ][round % 4];
            dopeplayer::gl::BUFFERED.store(buffered, Relaxed);
            let mut renderer = dopeplayer::gl::Renderer::new(&|name| dlsym(-2isize as Raw, name.as_ptr())).unwrap();
            for picture in small.iter().filter(|_| what.contains("liten film")).take(10) {
                renderer.draw(Some(picture), None, framebuffer, 64, 36, true);
                send!(context, c"flushBuffer");
                std::thread::sleep(Duration::from_millis(10));
            }
            let mut times = [(); 3].map(|_| Vec::new());
            let start = Instant::now();
            for n in 0..150 {
                std::thread::sleep((start + Duration::from_millis(20 * n as u64)).saturating_duration_since(Instant::now()));
                let begun = Instant::now();
                renderer.draw(Some(&pictures[n % pictures.len()]), None, framebuffer, w, h, true);
                let (upload, drawn) = (renderer.take_upload_time(), Instant::now());
                send!(context, c"flushBuffer");
                times[0].push(upload);
                times[1].push(drawn - begun - upload);
                times[2].push(drawn.elapsed());
            }
            let of = |times: &mut Vec<Duration>| {
                times.drain(..20); // Ritprogrammen byggs i början.
                times.sort();
                [times.len() / 2, times.len() * 95 / 100, times.len() - 1].map(|n| (times[n].as_secs_f64() * 1e4).round() / 10.0)
            };
            let [upload, draw, swap] = times.each_mut().map(of);
            println!("MÄTT {what}, {w}x{h}, buffert {buffered}: upp {upload:?}, rita {draw:?}, byte {swap:?}");
        }
        dopeplayer::gl::BUFFERED.store(true, Relaxed);
    }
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

        // Vad en stor bild kostar, i 50 bilder i sekunden: mäts bara.
        glBindRenderbuffer(0x8d41, 0);
        let film = Temp::with("visning-stor.ts", &ffmpeg(&["-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=50,format=yuv420p", "-t", "6", "-c:v", "libx264", "-preset", "veryfast", "-b:v", "12M", "-f", "mpegts"], &[]));
        let address = CString::new(film.0.clone()).unwrap();
        CGLLockContext(cgl);
        send!(context, c"makeCurrentContext");
        glBindRenderbuffer(0x8d41, buffer);
        glRenderbufferStorage(0x8d41, 0x8058, 1920, 1080);
        send!(class(c"NSOpenGLContext"), c"clearCurrentContext");
        CGLUnlockContext(cgl);
        dope_show_size(show, framebuffer, 1920, 1080, 1);
        // Programvaran genom en buffert och rakt ur minnet, och VideoToolbox genom minnet och
        // direkt. Om vartannat, så att inget annat på datorn avgör.
        for round in 0..8 {
            let (buffered, card) = [(true, c"no"), (false, c"no"), (true, c"auto"), (true, c"direct")][round % 4];
            dopeplayer::gl::BUFFERED.store(buffered, std::sync::atomic::Ordering::Relaxed);
            assert_eq!(dope_set(player, c"hwdec".as_ptr(), card.as_ptr()), 0);
            assert_eq!(dope_open(player, address.as_ptr()), 0);
            std::thread::sleep(Duration::from_secs(1));
            numbers();
            let (from, mut worst) = (numbers().counts[0], [0f64; 7]);
            for _ in 0..30 {
                std::thread::sleep(Duration::from_millis(100));
                worst.iter_mut().zip(numbers().times).for_each(|(worst, now)| *worst = worst.max(now));
            }
            let [_, longest, late, lock, draw, swap, upload] = worst;
            println!("MÄTT {card:?} buffert {buffered}, {} bilder på 3 s, sämst: glapp {longest:.1} ms, sen {late:.1}, lås {lock:.1}, rita {draw:.1}, upp {upload:.1}, byte {swap:.1}", numbers().counts[0] - from);
        }
        dopeplayer::gl::BUFFERED.store(true, std::sync::atomic::Ordering::Relaxed);

        // Direkt från VideoToolbox ska bilden bli densamma som genom minnet, med åtta och tio bitar
        // och när strömmen klipper bort en kant (1080 rader ligger i 1088).
        for (name, codec, format, same) in [("h264", "libx264", "yuv420p", ["-qp", "12"]), ("hevc10", "libx265", "yuv420p10le", ["-x265-params", "keyint=1:qp=12"])] {
            // Bara nyckelbilder med samma kvalitet, så att alla bilder är exakt lika.
            let still = format!("testsrc2=s=1920x1080:r=1:d=1,format={format},loop=250:1,fps=50");
            let film = Temp::with(&format!("visning-{name}.ts"), &ffmpeg(&["-f", "lavfi", "-i", &still, "-t", "5", "-c:v", codec, "-preset", "ultrafast", "-g", "1", same[0], same[1], "-f", "mpegts"], &[]));
            let address = CString::new(film.0.clone()).unwrap();
            let look = |card: &CStr| {
                assert_eq!(dope_set(player, c"hwdec".as_ptr(), card.as_ptr()), 0);
                let mut after = 0;
                let mut text = [0 as c_char; 500];
                loop {
                    let next = dope_event(player, after, text.as_mut_ptr(), text.len());
                    if next == 0 || next == after { break }
                    after = next;
                }
                let from = numbers().counts[0];
                assert_eq!(dope_open(player, address.as_ptr()), 0);
                let end = Instant::now() + Duration::from_secs(20);
                while numbers().counts[0] < from + 100 {
                    assert!(Instant::now() < end, "{name} {card:?}: {:?}", numbers());
                    std::thread::sleep(Duration::from_millis(10));
                }
                let mut said = Vec::new();
                loop {
                    let next = dope_event(player, after, text.as_mut_ptr(), text.len());
                    if next == 0 || next == after { break }
                    after = next;
                    said.push(CStr::from_ptr(text.as_ptr()).to_string_lossy().into_owned());
                }
                assert_eq!(dope_show_pause(show, 5000), 1);
                CGLLockContext(cgl);
                send!(context, c"makeCurrentContext");
                let mut pixels = vec![0u8; 1920 * 1080 * 4];
                glBindFramebuffer(0x8d40, framebuffer);
                glReadPixels(0, 0, 1920, 1080, 0x1908, 0x1401, pixels.as_mut_ptr().cast());
                send!(class(c"NSOpenGLContext"), c"clearCurrentContext");
                CGLUnlockContext(cgl);
                dope_show_resume(show);
                (pixels, said)
            };
            let (memory, _) = look(c"auto");
            let (direct, said) = look(c"direct");
            println!("MÄTT {name}: {said:?}");
            assert!(said.iter().any(|s| s.contains("bilden visas direkt från kortet")), "{said:?}");
            let far = memory.iter().zip(&direct).map(|(a, b)| a.abs_diff(*b)).max().unwrap();
            let bright = memory.iter().map(|&v| u64::from(v)).sum::<u64>() / memory.len() as u64;
            println!("MÄTT {name}: som mest {far} av 255 från vägen genom minnet, medel {bright}");
            assert!(far <= 1 && bright > 60, "{name}: {far}, {bright}");
        }
        dope_show_free(show);
        dope_free(player);
        send!(context, c"release");
        send!(format, c"release");
    }
}
