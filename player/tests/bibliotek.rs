//! The finished library, loaded the way another program does it. Works on all
//! systems, unlike the test in C.
use std::ffi::{CString, c_char, c_void};
use std::time::Duration;

mod common;
#[path = "common/server.rs"]
mod server;
use common::{Temp, ffmpeg, library};
use server::{Server, respond};

#[cfg(unix)]
fn find(name: &str) -> *const c_void {
    unsafe extern "C" {
        fn dlopen(name: *const c_char, flags: i32) -> *mut c_void;
        fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
    }
    let (file, name) = (CString::new(library().to_str().unwrap()).unwrap(), CString::new(name).unwrap());
    // SAFETY: both texts end with a zero.
    unsafe { dlsym(dlopen(file.as_ptr(), 2), name.as_ptr()) }
}

#[cfg(windows)]
fn find(name: &str) -> *const c_void {
    #[link(name = "kernel32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn LoadLibraryW(name: *const u16) -> *mut c_void;
        fn GetProcAddress(library: *mut c_void, name: *const c_char) -> *mut c_void;
    }
    let file: Vec<u16> = library().to_str().unwrap().encode_utf16().chain([0]).collect();
    let name = CString::new(name).unwrap();
    // SAFETY: both texts end with a zero.
    unsafe { GetProcAddress(LoadLibraryW(file.as_ptr()), name.as_ptr()) }
}

macro_rules! call {
    ($name:ident($($arg:expr => $kind:ty),*) $(-> $out:ty)?) => {{
        let function = find(stringify!($name));
        assert!(!function.is_null(), "{} is missing", stringify!($name));
        // SAFETY: the functions look like that in include/dopeplayer.h.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) $(-> $out)?>(function)($($arg),*) }
    }};
}

/// Like dope_frame.
#[repr(C)]
struct Frame {
    planes: [*const u8; 3],
    strides: [i32; 3],
    size: [i32; 2],
    aspect: [i32; 2],
    matrix: i32,
    damaged: i32,
}

struct Player(*mut c_void);

impl Player {
    fn open(&self, address: &str) -> i32 {
        let address = CString::new(address).unwrap();
        call!(dope_open(self.0 => *mut c_void, address.as_ptr() => *const c_char) -> i32)
    }

    fn set(&self, name: &str, value: &str) -> i32 {
        let (name, value) = (CString::new(name).unwrap(), CString::new(value).unwrap());
        call!(dope_set(self.0 => *mut c_void, name.as_ptr() => *const c_char, value.as_ptr() => *const c_char) -> i32)
    }

    fn error(&self) -> String {
        let mut text = vec![0u8; 300];
        let length = call!(dope_error(self.0 => *mut c_void, text.as_mut_ptr() => *mut u8, 300 => usize) -> usize);
        text.truncate(length);
        String::from_utf8(text).unwrap()
    }

    /// The width of the last of `count` pictures.
    fn play(&self, count: usize) -> i32 {
        let mut shown = 0;
        for _ in 0..5000 {
            // SAFETY: only numbers and pointers, which may be zero.
            let (mut frame, mut wait) = (unsafe { std::mem::zeroed::<Frame>() }, 0);
            if call!(dope_next_frame(self.0 => *mut c_void, &mut frame => *mut Frame, &mut wait => *mut i32) -> i32) == 1 {
                let last = (frame.size[1] - 1) * frame.strides[0] + frame.size[0] - 1;
                // SAFETY: the whole plane can be read until the next call.
                assert!(unsafe { *frame.planes[0].offset(last as isize) } > 0 && frame.damaged == 0);
                shown += 1;
                if shown == count {
                    return frame.size[0];
                }
            }
            std::thread::sleep(Duration::from_millis(wait as u64));
        }
        panic!("{shown} av {count} bilder: {}", self.error());
    }
}

fn film(size: &str, format: &str) -> Vec<u8> {
    let picture = format!("testsrc2=s={size}:r=25");
    let args = ["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", "sine", "-t", "3", "-c:v", "mpeg2video", "-c:a", "mp2"];
    ffmpeg(&[&args[..], &["-f", format]].concat(), &[])
}

/// The layer is in the audio and not in the container: in TS it is the same type for all.
#[test]
fn mp3_heter_mp3() {
    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Track {
        id: i64,
        kind: i32,
        flags: [i32; 6],
        codec: [u8; 20],
        language: [u8; 20],
        name: [u8; 128],
    }
    let device = CString::new("finnsinte").unwrap();
    let player = Player(call!(dope_new(device.as_ptr() => *const c_char) -> *mut c_void));
    for format in ["mpegts", "matroska", "avi", "flv"] {
        // In FLV there is only MP3.
        for (kinds, right) in [(["mp2", "libmp3lame"], ["MPEG", "MP3"]), (["libmp3lame"; 2], ["MP3"; 2])].into_iter().skip(usize::from(format == "flv")) {
            let video = if format == "flv" { "libx264" } else { "mpeg2video" };
            let mut args = vec!["-f", "lavfi", "-i", "testsrc2=s=176x144:r=25", "-f", "lavfi", "-i", "sine=r=44100", "-t", "2", "-map", "0", "-map", "1"];
            let count = if format == "flv" { 1 } else { args.extend(["-map", "1"]); 2 };
            args.extend(["-c:v", video, "-c:a:0", kinds[0], "-f", format]);
            if count == 2 {
                args.extend(["-c:a:1", kinds[1]]);
            }
            let movie = Temp::with(&format!("lager.{format}"), &ffmpeg(&args, &[]));
            assert_eq!(player.open(&movie.0), 0);
            player.play(5);
            let mut tracks = [Track { id: 0, kind: 0, flags: [0; 6], codec: [0; 20], language: [0; 20], name: [0; 128] }; 4];
            let found = call!(dope_tracks(player.0 => *mut c_void, tracks.as_mut_ptr() => *mut Track, 4 => i32) -> i32);
            let names: Vec<_> = tracks[..found as usize].iter().map(|t| String::from_utf8_lossy(&t.codec).trim_end_matches('\0').to_owned()).collect();
            assert_eq!(names, right[..count], "{format}");
        }
    }
}

/// A picture that cannot be decoded exists anyway, and what it is in is stated there.
#[test]
fn bild_som_inte_gar_syns_i_laget() {
    #[repr(C)]
    struct Media {
        has_video: i32,
        has_audio: i32,
        waiting: i32,
        failed: i32,
        size: [i32; 2],
        rest: [i32; 8],
        buffered: f64,
        codec: [u8; 20],
    }
    let device = CString::new("finnsinte").unwrap();
    let player = Player(call!(dope_new(device.as_ptr() => *const c_char) -> *mut c_void));
    for (format, video, audio, name) in [
        ("asf", "flv1", "wmav2", "FLV1"), ("ogg", "libtheora", "libvorbis", "Theora"), ("ogg", "libtheora", "", "Theora"),
        ("mov", "prores_ks", "pcm_s16le", "apch (ProRes)"), ("matroska", "prores_ks", "pcm_s16le", "V_PRORES"),
    ] {
        let mut args = vec!["-f", "lavfi", "-i", "testsrc2=s=176x144:r=25", "-f", "lavfi", "-i", "sine=r=44100", "-t", "3", "-c:v", video, "-map", "0"];
        if !audio.is_empty() {
            args.extend(["-map", "1", "-c:a", audio]);
        }
        args.extend(["-movflags", "frag_keyframe+empty_moov"].iter().filter(|_| format == "mov"));
        args.extend(["-f", format]);
        let movie = Temp::with(&format!("okand-bild.{format}"), &ffmpeg(&args, &[]));
        assert_eq!(player.open(&movie.0), 0);
        // SAFETY: only numbers.
        let mut media = unsafe { std::mem::zeroed::<Media>() };
        let reason = (0..300).map(|_| {
            std::thread::sleep(Duration::from_millis(10));
            call!(dope_reason(player.0 => *mut c_void) -> i32)
        }).find(|r| *r != 0);
        call!(dope_get_media(player.0 => *mut c_void, &mut media => *mut Media));
        let codec = String::from_utf8_lossy(&media.codec).trim_end_matches('\0').to_owned();
        println!("{format} {video}: {reason:?} {} {codec} {}", media.has_video, player.error());
        assert_eq!((reason, media.has_video, media.has_audio, media.size), (Some(6), 1, i32::from(!audio.is_empty()), [176, 144]), "{format} {video}");
        assert_eq!((&*codec, media.failed), (name, i32::from(audio.is_empty())), "{format} {video}");
        assert!(audio.is_empty() || player.error().contains(name), "{}", player.error());
    }
    call!(dope_free(player.0 => *mut c_void));
}

#[test]
fn spelar_byter_kanal_och_stangs() {
    let channels = [film("320x240", "mpegts"), film("640x480", "mpegts")];
    let movie = Temp::with("bibliotek.mkv", &film("176x144", "matroska"));
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/hemlis/0" => respond(s, "200 OK", "", &channels[0]),
        "/hemlis/1" => respond(s, "200 OK", "", &channels[1]),
        _ => respond(s, "404 Not Found", "", b""),
    });
    assert_eq!(call!(dope_api() -> i32), 1);
    let device = CString::new("finnsinte").unwrap();
    let player = Player(call!(dope_new(device.as_ptr() => *const c_char) -> *mut c_void));
    call!(dope_volume(player.0 => *mut c_void, 0.0 => f64)); // If an ordinary audio device is found it must not be heard.
    assert!(!player.0.is_null());
    for (name, value, result) in [("tls-ca-file", "/finns/inte", -1), ("tls-verify", "no", 0), ("tls-verify", "yes", 0), ("okänd", "1", -1)] {
        assert_eq!(player.set(name, value), result, "{name}");
    }
    for n in 0..4 {
        assert_eq!(player.open(&server.url(&format!("/hemlis/{}", n % 2))), 0);
        assert_eq!(player.play(5), [320, 640][n % 2]);
        // The audio device does not exist: video without audio, and an error.
        // It can come after the picture: Core Audio answers late on a loaded Mac.
        let told = n > 0 || (0..500).any(|_| {
            // If the computer has another device it plays there instead.
            let told = ["Audio device", "The chosen audio output"].iter().any(|t| player.error().contains(t));
            std::thread::sleep(Duration::from_millis(if told { 0 } else { 10 }));
            told
        });
        assert!(told, "{}", player.error());
    }
    assert_eq!(player.open(&server.url("/hemlis/2")), 0);
    let gone = (0..500).any(|_| {
        std::thread::sleep(Duration::from_millis(10));
        player.error().contains("404")
    });
    assert!(gone && !player.error().contains("hemlis"), "{}", player.error());
    assert_eq!(player.open(&movie.0), 0);
    assert_eq!(player.play(3), 176);
    assert_eq!(call!(dope_seek(player.0 => *mut c_void, 2.0 => f64) -> i32), 0);
    assert_eq!(player.play(3), 176);
    // Closed in the middle of a channel.
    assert_eq!(player.open(&server.url("/hemlis/1")), 0);
    assert_eq!(player.play(2), 640);
    call!(dope_free(player.0 => *mut c_void));
    assert_eq!((server.most_open(), server.refused()), (1, 0), "aldrig två förbindelser");
}

#[test]
fn musik_genom_granssnittet() {
    let cover = Temp::with("bibliotek.jpg", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", "-f", "mjpeg"], &[]));
    let args = ["-f", "lavfi", "-i", "sine=d=6", "-i", &cover.0, "-map", "0", "-map", "1", "-c:v", "copy", "-disposition:v", "attached_pic"];
    let song = Temp::with("bibliotek.mp3", &ffmpeg(&[&args[..], &["-c:a", "libmp3lame", "-metadata", "title=Åska", "-f", "mp3"]].concat(), &[]));
    let last = Temp::with("bibliotek-2.mp3", &ffmpeg(&["-f", "lavfi", "-i", "sine=d=1", "-c:a", "libmp3lame", "-metadata", "title=Två", "-f", "mp3"], &[]));
    let device = CString::new("finnsinte").unwrap();
    let player = Player(call!(dope_new(device.as_ptr() => *const c_char) -> *mut c_void));
    call!(dope_volume(player.0 => *mut c_void, 0.0 => f64)); // If an ordinary audio device is found it must not be heard.
    let tag = |name: &str| {
        let (name, mut text) = (CString::new(name).unwrap(), vec![0u8; 100]);
        let length = call!(dope_tag(player.0 => *mut c_void, name.as_ptr() => *const c_char, text.as_mut_ptr() => *mut u8, 100 => usize) -> usize);
        text.truncate(length);
        String::from_utf8(text).unwrap()
    };
    let picture = || {
        let mut size = 0usize;
        let data = call!(dope_cover(player.0 => *mut c_void, &mut size => *mut usize) -> *mut u8);
        // SAFETY: that is how many bytes there are, until they are handed back.
        let copy = (!data.is_null()).then(|| unsafe { std::slice::from_raw_parts(data, size) }.to_vec());
        call!(dope_still_free(data => *mut u8, size => usize));
        copy
    };
    assert_eq!((tag("title"), picture()), (String::new(), None));
    for (name, value, right) in [
        ("equalizer", "0,1.5,-12,12,0,0,0,0,0,3", 0), ("equalizer", "1,2", -1), ("equalizer", "13,0,0,0,0,0,0,0,0,0", -1), ("equalizer", "", 0),
        ("night-mode", "yes", 0), ("night-mode", "kanske", -1), ("night-mode", "", 0),
        ("video", "no", 0), ("video", "x", -1), ("video", "", 0),
        ("replaygain", "track", 0), ("replaygain", "album", 0), ("replaygain", "alla", -1), ("replaygain", "no", 0),
    ] {
        assert_eq!(player.set(name, value), right, "{name} {value}");
    }
    assert_eq!(player.open(&song.0), 0);
    let known = (0..500).any(|_| {
        std::thread::sleep(Duration::from_millis(10));
        !tag("title").is_empty()
    });
    assert!(known, "{}", player.error());
    assert_eq!((tag("title"), tag("cover"), tag("finnsinte")), ("Åska".into(), "image/jpeg".into(), String::new()));
    assert_eq!(picture(), Some(cover.read()));
    let mut drawn = [0f32; 40];
    let scope = |out: &mut [f32]| call!(dope_scope(player.0 => *mut c_void, out.as_mut_ptr() => *mut f32, 20 => i32, std::ptr::null_mut() => *mut f32, 9 => i32) -> i32);
    let seen = (0..1000).any(|_| {
        std::thread::sleep(Duration::from_millis(10));
        scope(&mut drawn) == 44_100 && drawn[..20].iter().any(|b| *b > -40.0)
    });
    assert!(seen && drawn[20..].iter().all(|b| *b == 0.0), "{drawn:?}");
    // The next song, without anything being drawn: asking about the state is enough.
    let next = |address: &str| {
        let address = CString::new(address).unwrap();
        call!(dope_next(player.0 => *mut c_void, address.as_ptr() => *const c_char) -> i32)
    };
    let passed = || call!(dope_passed(player.0 => *mut c_void) -> i64);
    assert_eq!((next("http://"), next(&last.0), passed()), (-1, 0, 0));
    let switched = (0..3000).any(|_| {
        std::thread::sleep(Duration::from_millis(10));
        passed() == 1
    });
    assert!(switched && tag("title") == "Två", "{} {}", tag("title"), player.error());
    call!(dope_free(player.0 => *mut c_void));
}

/// The radio's song title changes when the song is heard, even though everything is fetched at once.
#[test]
fn radions_titel_genom_granssnittet() {
    const EVERY: usize = 16_000; // One second.
    let song = ffmpeg(&["-f", "lavfi", "-i", "sine=d=4", "-c:a", "libmp3lame", "-b:a", "128k", "-write_xing", "0", "-id3v2_version", "0", "-f", "mp3"], &[]);
    let mut stream = Vec::new();
    for (n, part) in song.chunks(EVERY).enumerate() {
        stream.extend_from_slice(part);
        if part.len() == EVERY {
            let text: &[u8] = [b"StreamTitle='Ett';".as_slice(), b"", b"StreamTitle='Tv\xe5';"].get(n).copied().unwrap_or(b"");
            stream.push(text.len().div_ceil(16) as u8);
            stream.extend_from_slice(text);
            stream.resize(stream.len() + text.len().next_multiple_of(16) - text.len(), 0);
        }
    }
    let server = Server::new(move |r, s| r.number == 0 && respond(s, "200 OK", &format!("Content-Type: audio/mpeg\r\nicy-name: P9\r\nicy-metaint: {EVERY}\r\n"), &stream));
    let device = CString::new("finnsinte").unwrap();
    let player = Player(call!(dope_new(device.as_ptr() => *const c_char) -> *mut c_void));
    call!(dope_volume(player.0 => *mut c_void, 0.0 => f64)); // If an ordinary audio device is found it must not be heard.
    let tag = |name: &str| {
        let (name, mut text) = (CString::new(name).unwrap(), vec![0u8; 100]);
        let length = call!(dope_tag(player.0 => *mut c_void, name.as_ptr() => *const c_char, text.as_mut_ptr() => *mut u8, 100 => usize) -> usize);
        text.truncate(length);
        String::from_utf8(text).unwrap()
    };
    assert_eq!(player.open(&server.url("/radio")), 0);
    let mut seen: Vec<(String, std::time::Instant)> = Vec::new();
    for _ in 0..400 {
        let title = tag("title");
        if !title.is_empty() && seen.last().is_none_or(|l| l.0 != title) {
            seen.push((title, std::time::Instant::now()));
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    assert_eq!(seen.iter().map(|s| &*s.0).collect::<Vec<_>>(), ["Ett", "Två"], "{}", player.error());
    let apart = (seen[1].1 - seen[0].1).as_secs_f64();
    assert!((1.8..2.2).contains(&apart) && tag("station") == "P9", "{apart}");
    call!(dope_free(player.0 => *mut c_void));
}

/// The same thing from Python, as the app does.
#[test]
#[cfg_attr(windows, ignore = "programmen körs av Linux under wine, och laddar ingen dll")]
fn musik_fran_python() {
    let wave = |name: &str, hz: &str| {
        let graph = format!("sine=f={hz}:d=1");
        Temp::with(name, &ffmpeg(&["-f", "lavfi", "-i", &graph, "-c:a", "flac", "-metadata", &format!("title={hz}"), "-metadata", "artist=Åsa", "-f", "flac"], &[]))
    };
    let (first, last) = (wave("python-1.flac", "500"), wave("python-2.flac", "900"));
    let script = r#"
import sys, time
sys.path.insert(0, sys.argv[1])
from dopeplayer import Player
p = Player("finnsinte")
p.equalizer([3, 0, 0, 0, 0, 0, 0, 0, 0, -3]); p.set("night-mode", "yes"); p.set("replaygain", "album"); p.set("video", "no"); p.volume(0 if sys.platform == "darwin" else 1.3)
try:
    p.equalizer([1, 2]); sys.exit("fel antal band togs emot")
except ValueError:
    pass
p.open(sys.argv[2]); p.next(sys.argv[3])
seen, end = [], time.time() + 10
while time.time() < end and p.passed == 0:
    if p.tags and p.tags not in seen: seen.append(p.tags)
    heard = p.scope(16, 64) or ([], [])
    time.sleep(0.02)
assert seen == [{"title": "500", "artist": "Åsa"}], seen
assert p.tag("title") == "900" and p.cover is None and len(heard[0]) == 16 and len(heard[1]) == 128 and max(heard[0]) > -40, (p.tags, heard[0])
p.next(None); p.equalizer(); p.close()
"#;
    let output = std::process::Command::new("python3").args(["-B", "-c", script, concat!(env!("CARGO_MANIFEST_DIR"), "/python"), &first.0, &last.0]).env("DOPEPLAYER_LIB", common::library()).output();
    let Ok(output) = output else { return println!("python3 saknas, hoppar över") };
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
}
