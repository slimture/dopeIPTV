//! The recording compared packet by packet with what was broadcast. ffprobe is the reference.
#[allow(dead_code)]
#[path = "../common/cc.rs"]
mod cc;
#[path = "../common/cenc.rs"]
mod cenc;
#[path = "../common/mod.rs"]
mod common;
#[path = "../common/rtsp.rs"]
mod rtsp_server;
#[path = "../common/server.rs"]
mod server;
#[path = "../text/writer.rs"]
#[allow(dead_code)]
mod writer;

mod avbrott;
mod avhuggen;
mod bilden;
mod c;
mod disken;
mod felen;
mod hela;
mod hls;
mod listor;
mod format;
mod minnet;
mod spelas;
mod utgang;
mod vaxer;

use common::{Temp, ffmpeg, ffprobe};
use dopeplayer::demux::keys::Keys;
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use dopeplayer::record::{self, Phase, Recording, Status};
use std::io::Cursor;
use std::time::{Duration, Instant};

/// Video and two sounds, with B pictures and one key frame per second.
const FILM: &[&str] = &["-map", "0", "-map", "1", "-map", "1", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2",
    "-c:a:0", "aac", "-c:a:1", "ac3", "-metadata:s:a:0", "language=swe", "-metadata:s:a:1", "language=eng"];

fn film(seconds: usize, extra: &[&str]) -> Vec<u8> {
    let picture = format!("testsrc2=size=320x240:rate=25:duration={seconds}");
    let sound = format!("anoisesrc=duration={seconds}:r=48000:seed=1:a=0.3"); // Noise: nothing is like anything else.
    let mut args = vec!["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound];
    args.extend(extra);
    if extra.contains(&"mp4") {
        let file = Temp::unique(".mp4");
        args.extend(["-y", &file.0, "-map", "0", "-t", "0.1", "-f", "null"]);
        ffmpeg(&args, &[]);
        return file.read();
    }
    if !extra.contains(&"-f") {
        args.extend(["-f", "mpegts"]);
    }
    ffmpeg(&args, &[])
}

#[derive(Debug, Clone, PartialEq)]
struct Piece {
    pts: Option<i64>,
    dts: Option<i64>,
    key: bool,
    hash: String,
}

#[derive(Debug)]
struct Line {
    codec: String,
    language: Option<String>,
    pieces: Vec<Piece>,
}

/// The file as ffmpeg reads it, in the order of the tracks.
fn lines(path: &str) -> Vec<Line> {
    let streams = ffprobe(&["-show_entries", "stream=index,codec_name,codec_type:stream_tags=language"], path);
    let mut lines: Vec<Line> = Vec::new();
    for s in streams.iter().filter(|s| s.contains_key("codec_type")) {
        let index: usize = s["index"].parse().unwrap();
        // The tracks come once more under their programs.
        if index == lines.len() {
            lines.push(Line { codec: s.get("codec_name").cloned().unwrap_or_default(), language: s.get("tag:language").cloned(), pieces: Vec::new() });
        }
    }
    for p in ffprobe(&["-show_packets", "-show_entries", "packet=stream_index,pts_time,dts_time,flags,data_hash"], path) {
        let Some(line) = p.get("stream_index").and_then(|i| lines.get_mut(i.parse::<usize>().unwrap())) else { continue };
        // Always in 90 kHz, whatever the file counts in.
        let number = |name: &str| p.get(name).and_then(|t| t.parse::<f64>().ok()).map(|t| (t * 90_000.0).round() as i64);
        line.pieces.push(Piece { pts: number("pts_time"), dts: number("dts_time"), key: p["flags"].starts_with('K'), hash: p["data_hash"].clone() });
    }
    lines
}

/// The checksums of the pictures after decoding, as ffmpeg sees them.
fn pictures(path: &str) -> Vec<String> {
    let text = ffmpeg(&["-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-f", "framecrc"], &[]);
    String::from_utf8(text).unwrap().lines().filter(|l| !l.starts_with('#')).map(|l| l.rsplit(',').next().unwrap().trim().to_owned()).collect()
}

fn is_picture(line: &Line) -> bool {
    ["h264", "hevc", "mpeg2video"].contains(&&line.codec[..])
}

/// The part of the original that must be included. The sound starts with the frame at the picture.
fn wanted(right: &Line, start: i64) -> Vec<&Piece> {
    right.pieces.iter().filter(|p| p.pts.is_some_and(|t| t >= start - 90)).collect()
}

fn about(lines: &[Line]) -> Vec<(&str, Option<&str>)> {
    lines.iter().map(|l| (&l.codec[..], l.language.as_deref().filter(|l| *l != "und"))).collect()
}

/// Everything from the first key frame onwards must be included, untouched and with the same
/// distance in time.
fn same(name: &str, right: &[Line], ours: &[Line]) {
    assert_eq!(about(ours), about(right), "{name}");
    let start = right[0].pieces.iter().find(|p| p.key).and_then(|p| p.pts).unwrap();
    let mut moved = None;
    for (right, ours) in right.iter().zip(ours) {
        // An Opus packet is not split, so there the start of the sound may be missing.
        let late = if right.codec == "opus" { ours.pieces[0].pts.unwrap() - moved.unwrap_or(0) - start } else { 0 };
        assert!(late < 9000, "{name}: {late}");
        let start = start + late;
        let want = wanted(right, start);
        for (n, (a, b)) in want.iter().zip(&ours.pieces).enumerate() {
            assert_eq!((&a.hash, a.key), (&b.hash, b.key), "{name}, {} paket {n}", right.codec);
            let by = b.pts.unwrap() - a.pts.unwrap();
            assert_eq!(by, *moved.get_or_insert(by), "{name}, {} pts {n}", right.codec);
            assert_eq!(b.dts.unwrap() - a.dts.unwrap(), by, "{name}, {} dts {n}", right.codec);
        }
        assert_eq!(ours.pieces.len(), want.len(), "{name}, {}", right.codec);
    }
}

/// Like the reference from ffmpeg. The times may differ by one millisecond, since MP4 and MKV count
/// more coarsely than TS. The parameters are put in different places in a picture, so the pictures are
/// compared decoded. The tracks may be in another order when they are fetched separately.
fn alike(name: &str, facit: &str, path: &str) {
    let (right, mut ours) = (lines(facit), lines(path));
    ours.sort_by_key(|l| !is_picture(l));
    let (right, ours) = (&right[..], &ours[..]);
    assert_eq!(pictures(facit), pictures(path), "{name}");
    assert_eq!(about(ours), about(right), "{name}");
    let start = right[0].pieces[0].pts.unwrap();
    let moved = ours[0].pieces[0].pts.unwrap() - start;
    for (right, ours) in right.iter().zip(ours) {
        let want = wanted(right, start);
        for (n, (a, b)) in want.iter().zip(&ours.pieces).enumerate() {
            assert_eq!(a.key, b.key, "{name}, {} paket {n}", right.codec);
            assert!(is_picture(right) || a.hash == b.hash, "{name}, {} paket {n}: {:?} {:?}", right.codec, &want[..3], &ours.pieces[..3]);
            let by = b.pts.unwrap() - a.pts.unwrap();
            assert!((by - moved).abs() <= 90 && b.dts <= b.pts, "{name}, {} tid {n}: {by} {moved}", right.codec);
        }
        assert_eq!(want.len(), ours.pieces.len(), "{name}, {}", right.codec);
    }
}

/// Everything in the file goes forward, in whole TS packets and without gaps in the counters.
fn sound(name: &str, path: &str) {
    let data = std::fs::read(path).unwrap();
    assert!(!data.is_empty() && data.len() % 188 == 0 && data.chunks(188).all(|p| p[0] == 0x47), "{name}");
    let mut counters = std::collections::HashMap::new();
    let mut clock = -1i64;
    for p in data.chunks(188) {
        let (pid, count) = (u16::from(p[1] & 31) << 8 | u16::from(p[2]), p[3] & 15);
        if p[3] & 0x10 != 0 && let Some(before) = counters.insert(pid, count) {
            assert_eq!(count, (before + 1) & 15, "{name}: räknaren för {pid}");
        }
        if p[3] & 0x20 != 0 && p[4] > 0 && p[5] & 0x10 != 0 {
            let now = i64::from(u32::from_be_bytes(p[6..10].try_into().unwrap())) << 1 | i64::from(p[10] >> 7);
            assert!(now >= clock, "{name}: klockan går bakåt");
            clock = now;
        }
    }
    assert!(clock >= 0, "{name}: ingen klocka");
    for line in lines(path) {
        let dts: Vec<i64> = line.pieces.iter().filter_map(|p| p.dts).collect();
        assert!(dts.windows(2).all(|w| w[0] < w[1]), "{name}: {} går bakåt", line.codec);
    }
}

fn net(address: &str) -> Source {
    Source::Net(Box::new(Feed::new(address, Options::default()).unwrap()))
}

fn whole(data: &[u8]) -> Source {
    Source::File(Box::new(Cursor::new(data.to_vec())))
}

fn wait(name: &str, recording: &Recording, enough: impl Fn(&Status) -> bool) {
    let begun = Instant::now();
    while !recording.is_over() && !enough(&recording.status()) {
        assert!(begun.elapsed() < Duration::from_secs(60), "{name}: {:?}", recording.status());
        std::thread::sleep(Duration::from_millis(5));
    }
}

/// Records everything to an MPEG-TS, until it ends.
fn all(name: &str, input: Source, keys: Keys, path: &str) -> Status {
    let status = save(name, input, keys, path);
    sound(name, path);
    status
}

/// The same thing in any format.
fn save(name: &str, input: Source, keys: Keys, path: &str) -> Status {
    let recording = record::start(input, path, keys, &[]).unwrap();
    wait(name, &recording, |_| false);
    let status = recording.finish();
    assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{name}: {status:?}");
    assert_eq!(status.bytes, std::fs::metadata(path).unwrap().len(), "{name}");
    status
}
