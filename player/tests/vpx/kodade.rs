//! Streams encoded by libvpx, in WebM and MP4, against libvpx and against FFmpeg's own decoder.
use crate::tools::{compare, decode_any, packets, run};
use dopeplayer::video::vp9::Simd;

/// Encodes a test picture with ffmpeg.
pub fn encode(source: &str, frames: usize, container: &str, codec: &str, options: &[&str]) -> Vec<u8> {
    let frames = frames.to_string();
    let mut args = vec!["-v", "error", "-f", "lavfi", "-i", source, "-frames:v", &frames, "-c:v", codec, "-threads", "1", "-cpu-used", "5", "-deadline", "realtime"];
    args.extend(options);
    if container == "mp4" {
        // So that the file can be written to a pipe.
        args.extend(["-movflags", "frag_keyframe+empty_moov"]);
    }
    args.extend(["-f", container, "-"]);
    run("ffmpeg", &args, &[])
}

fn check(name: &str, source: &str, frames: usize, container: &str, options: &[&str]) {
    against(name, &encode(source, frames, container, "libvpx-vp9", options), frames, ["vp9", "libvpx-vp9"]);
}

fn check8(name: &str, source: &str, frames: usize, options: &[&str]) {
    against(name, &encode(source, frames, "webm", "libvpx", options), frames, ["vp8", "libvpx"]);
}

fn against(name: &str, file: &[u8], frames: usize, decoders: [&str; 2]) {
    let packets = packets(file);
    for (threads, decoder) in [1, 4].into_iter().zip(decoders) {
        let truth = run("ffmpeg", &["-v", "error", "-c:v", decoder, "-i", "-", "-f", "rawvideo", "-"], file);
        let ours = decode_any(file, &packets, threads, Simd::default());
        assert!(ours.len() >= frames, "{name}: {} bilder", ours.len());
        assert!(ours.iter().all(|f| !f.damaged), "{name}: märkt som skadad");
        if let Err(error) = compare(&ours, &truth) {
            // The encoder goes by the clock, so the same stream may never come again. Keep it, and tell
            // which of the two changed its mind.
            let kept = std::env::temp_dir().join(format!("vpx-{}-{threads}.webm", std::process::id()));
            let _ = std::fs::write(&kept, file);
            let again = decode_any(file, &packets, threads, Simd::default());
            let alone = decode_any(file, &packets, 1, Simd::default());
            let theirs = run("ffmpeg", &["-v", "error", "-c:v", decoder, "-i", "-", "-f", "rawvideo", "-"], file);
            let [again, alone] = [again, alone].map(|f| compare(&f, &truth).err());
            panic!("{name} mot {decoder}: {error}\nen gång till: {again:?}\nmed en tråd: {alone:?}\nfacit lika en gång till: {}\nströmmen: {kept:?}", theirs == truth);
        }
    }
}

const MOVING: &str = "testsrc2=size=352x288:rate=25";

#[test]
fn vanliga_strommar() {
    check("altref", MOVING, 40, "webm", &["-auto-alt-ref", "6", "-lag-in-frames", "25", "-deadline", "good"]);
    check("mp4", MOVING, 30, "mp4", &["-b:v", "300k"]);
    check("fin", MOVING, 10, "webm", &["-crf", "2", "-b:v", "0"]);
    check("grov", MOVING, 30, "webm", &["-crf", "63", "-b:v", "0"]);
    check("brus", "nullsrc=size=320x240:rate=25,geq=random(1)*255:128:128", 8, "webm", &["-crf", "20", "-b:v", "0"]);
}

#[test]
fn udda_strommar() {
    check("utan förlust", MOVING, 8, "webm", &["-lossless", "1"]);
    check("rutor", "testsrc2=size=1280x720:rate=25", 8, "webm", &["-tile-columns", "2", "-tile-rows", "2"]);
    check("oberoende bilder", MOVING, 20, "webm", &["-error-resilient", "default", "-frame-parallel", "1"]);
    check("segment", MOVING, 20, "webm", &["-aq-mode", "3", "-b:v", "400k"]);
    for size in ["2x2", "2x10", "17x3", "65x65", "131x7"] {
        check(size, &format!("testsrc2=size={size}:rate=25"), 6, "webm", &[]);
    }
}

#[test]
fn alla_farger_och_djup() {
    for format in ["yuv422p", "yuv440p", "yuv444p", "yuv420p10le", "yuv420p12le", "yuv422p10le", "yuv440p12le", "yuv444p12le"] {
        let container = if format.ends_with("10le") { "mp4" } else { "webm" };
        check(format, MOVING, 10, container, &["-pix_fmt", format]);
    }
}

#[test]
fn vp8() {
    check8("altref", MOVING, 40, &["-auto-alt-ref", "1", "-lag-in-frames", "16", "-deadline", "good", "-cpu-used", "0"]);
    check8("delar", MOVING, 20, &["-slices", "8", "-error-resilient", "partitions"]);
    check8("fin", MOVING, 10, &["-crf", "4", "-b:v", "20M", "-qmin", "0"]);
    check8("grov", MOVING, 30, &["-qmin", "60", "-qmax", "63", "-b:v", "50k"]);
    check8("brus", "nullsrc=size=320x240:rate=25,geq=random(1)*255:128:128", 8, &["-b:v", "3M"]);
    for version in ["1", "2", "3"] {
        check8(version, MOVING, 20, &["-profile:v", version]);
    }
    for size in ["2x2", "2x10", "17x3", "65x65", "131x7", "1280x720"] {
        check8(size, &format!("testsrc2=size={size}:rate=25"), 6, &[]);
    }
}
