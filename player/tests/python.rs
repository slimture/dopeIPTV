//! python/dopeplayer.py in a real QOpenGLWidget, as in dopeIPTV, on a pretend screen (Xvnc) without a
//! network port. Skipped if Xvnc or PyQt6 is missing.
#![cfg(feature = "prov")]
use std::fs::File;
use std::process::{Child, Command, Stdio};
use std::time::Duration;

mod common;
use common::{Temp, ffmpeg, library};

struct Screen(Child);

impl Drop for Screen {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// Mesa draws in the CPU, whatever GPU the computer has.
fn software(program: &str) -> Command {
    let mut command = Command::new(program);
    command
        .env("__EGL_VENDOR_LIBRARY_FILENAMES", "/usr/share/glvnd/egl_vendor.d/50_mesa.json")
        .env("__GLX_VENDOR_LIBRARY_NAME", "mesa")
        .env("LIBGL_ALWAYS_SOFTWARE", "1");
    command
}

fn film(color: &str, size: &str, matrix: &str) -> Temp {
    let source = format!("color={color}:s={size}:r=25,format=rgb24,scale=out_color_matrix={matrix},format=yuv420p");
    let args = ["-f", "lavfi", "-i", &source, "-f", "lavfi", "-i", "sine", "-t", "4"];
    let codec = ["-c:v", "mpeg2video", "-b:v", "3M", "-c:a", "mp2", "-f", "mpegts"];
    Temp::with(&format!("{color}.ts"), &ffmpeg(&[&args[..], &codec].concat(), &[]))
}

#[test]
fn spelar_i_qt() {
    let has = |program: &str, args: &[&str]| Command::new(program).args(args).output().is_ok_and(|o| o.status.success());
    if !has("Xvnc", &["-version"]) || !has("python3", &["-c", "import PyQt6.QtOpenGLWidgets"]) {
        println!("Xvnc eller PyQt6 saknas, hoppar över");
        return;
    }
    let blue = film("blue", "720x576", "bt601");
    let words = Temp::with("qt.srt", b"1\n00:00:00,000 --> 00:00:09,000\nMMMMMMMMMM\n");
    let chapters = Temp::with("qt.txt", ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1500\ntitle=Början\n\
        [CHAPTER]\nTIMEBASE=1/1000\nSTART=1500\nEND=4000\ntitle=Mitten å\n".as_bytes());
    let add = ["-i", &film("red", "1280x720", "bt709").0, "-i", &words.0, "-i", &chapters.0, "-map", "0", "-map", "1", "-map_chapters", "2", "-c", "copy",
        "-metadata:s:s:0", "language=swe", "-disposition:s:0", "0", "-f", "matroska"];
    let red = Temp::with("qt.mkv", &ffmpeg(&add, &[]));

    // Only sound, for the visualizations of the music.
    let tone = ["-f", "lavfi", "-i", "sine=1000:duration=8", "-af", "volume=6", "-ac", "2", "-c:a", "mp2", "-f", "mpegts"];
    let music = Temp::with("musik.ts", &ffmpeg(&tone, &[]));

    // The path to a unix socket may be at most 107 characters.
    let socket = format!("/tmp/dope-{}-vnc", std::process::id());
    let number = Temp::new("skarm");
    let server = software("sh")
        .args(["-c", "exec Xvnc -displayfd 1 -geometry 1280x800 -depth 24 -rfbport -1 -rfbunixpath \"$0\" -SecurityTypes None -nolisten tcp"])
        .arg(&socket)
        .stdout(File::create(&number.0).unwrap())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let screen = Screen(server);
    let display = (0..100).find_map(|_| {
        std::thread::sleep(Duration::from_millis(100));
        std::fs::read_to_string(&number.0).ok().filter(|s| s.ends_with('\n'))
    });
    let display = display.expect("Xvnc startade inte");

    let root = env!("CARGO_MANIFEST_DIR");
    let output = software("timeout")
        .args(["60", "python3", "-B", &format!("{root}/python/test_qt.py")])
        .args([&red.0, &blue.0, &music.0])
        .env("DISPLAY", format!(":{}", display.trim()))
        .env("QT_QPA_PLATFORM", "xcb")
        .env("DOPEPLAYER_LIB", library())
        .output()
        .unwrap();
    drop(screen);
    let _ = std::fs::remove_file(&socket);
    let text = String::from_utf8_lossy(&output.stdout) + String::from_utf8_lossy(&output.stderr);
    println!("{text}");
    assert!(output.status.success(), "{text}");
}
