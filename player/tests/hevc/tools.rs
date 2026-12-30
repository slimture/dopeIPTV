//! Tools for the tests: FFmpeg as reference and our own path from stream
//! to pictures.
#![allow(dead_code)]
use dopeplayer::demux::{Codec, Demuxer, Packet, ts::TsDemuxer};
use dopeplayer::video::hevc::hash::Md5;
use dopeplayer::video::hevc::{Decoder, Event, Frame, Frontend, Picture, Shown};
use std::collections::HashMap;
use std::io::Write;
use std::process::{Command, Stdio};

/// Runs a program with `input` on stdin and returns stdout and stderr.
pub fn run(program: &str, args: &[&str], input: &[u8]) -> (Vec<u8>, String) {
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("testerna behöver ffmpeg");
    let mut stdin = child.stdin.take().unwrap();
    let input = input.to_vec();
    let writer = std::thread::spawn(move || {
        let _ = stdin.write_all(&input);
    });
    let output = child.wait_with_output().unwrap();
    writer.join().unwrap();
    let errors = String::from_utf8_lossy(&output.stderr).into_owned();
    assert!(output.status.success(), "{program} misslyckades: {args:?}\n{errors}");
    (output.stdout, errors)
}

/// A moving test picture encoded with libx265. `params` is x265's own
/// settings, `options` is FFmpeg's, and `format` is "mpegts",
/// "hevc" or "matroska".
pub fn encode_as(source: &str, frames: u32, options: &[&str], params: &str, format: &str) -> Vec<u8> {
    let frames = frames.to_string();
    let params = if params.is_empty() { "log-level=error".to_string() } else { format!("log-level=error:{params}") };
    let mut args = vec!["-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", source, "-frames:v", &frames];
    args.extend(["-c:v", "libx265", "-preset", "fast"]);
    args.extend(options);
    args.extend(["-x265-params", &params, "-f", format, "pipe:1"]);
    run("ffmpeg", &args, &[]).0
}

/// Encoded to a transport stream.
pub fn encode(source: &str, frames: u32, options: &[&str], params: &str) -> Vec<u8> {
    encode_as(source, frames, options, params, "mpegts")
}

/// The packets of the video track from a transport stream.
pub fn packets(ts: &[u8]) -> Vec<Packet> {
    let mut demuxer = TsDemuxer::new();
    demuxer.push(ts);
    demuxer.finish();
    let mut packets = Vec::new();
    while let Some(packet) = demuxer.next_packet() {
        let codec = demuxer.tracks().iter().find(|t| t.id == packet.track).map(|t| t.codec);
        if codec == Some(Codec::Hevc) {
            packets.push(packet);
        }
    }
    packets
}

/// A byte stream (Annex B) as a single packet.
pub fn packet(stream: &[u8]) -> Packet {
    Packet { data: stream.to_vec(), ..Packet::default() }
}

/// Everything that comes out of our HEVC part, in the order it comes.
pub struct Output {
    pub events: Vec<Event>,
    pub frontend: Frontend,
}

impl Output {
    pub fn pictures(&self) -> Vec<&Picture> {
        self.events.iter().filter_map(|e| if let Event::Decode(p) = e { Some(&**p) } else { None }).collect()
    }

    pub fn shown(&self) -> Vec<&Shown> {
        self.events.iter().filter_map(|e| if let Event::Show(s) = e { Some(s) } else { None }).collect()
    }
}

pub fn parse(packets: &[Packet]) -> Output {
    feed(Frontend::new(), packets)
}

/// Like `parse`, with a parser that the test has set up.
pub fn feed(mut frontend: Frontend, packets: &[Packet]) -> Output {
    let mut events = Vec::new();
    for packet in packets {
        frontend.push(packet);
        events.extend(std::iter::from_fn(|| frontend.next()));
    }
    frontend.finish();
    events.extend(std::iter::from_fn(|| frontend.next()));
    Output { events, frontend }
}

/// A field in a NAL unit, as FFmpeg's trace_headers prints it.
#[derive(Debug, Clone, PartialEq)]
pub struct Field {
    pub pos: usize,
    pub name: String,
    pub bits: usize,
    pub value: i64,
}

/// A NAL unit or an SEI message from trace_headers.
#[derive(Debug, Clone)]
pub struct Unit {
    pub kind: String,
    pub fields: Vec<Field>,
}

impl Unit {
    pub fn get(&self, name: &str) -> Option<i64> {
        self.fields.iter().find(|f| f.name == name).map(|f| f.value)
    }

    /// All fields with the name, for example a whole list.
    pub fn all(&self, name: &str) -> Vec<i64> {
        self.fields.iter().filter(|f| f.name == name || f.name.strip_prefix(name).is_some_and(|rest| rest.starts_with('['))).map(|f| f.value).collect()
    }
}

/// FFmpeg's parsing of every NAL unit in the stream. `format` is
/// "mpegts" or "hevc".
pub fn trace(input: &[u8], format: &str) -> Vec<Unit> {
    // The filter is on the input, in the same thread as the one reading the stream.
    // On the output its lines get interleaved with that thread's complaints.
    let args =
        ["-hide_banner", "-nostats", "-bsf:v", "trace_headers", "-f", format, "-i", "pipe:0", "-c", "copy", "-f", "null", "-"];
    let (_, log) = run("ffmpeg", &args, input);
    let mut units: Vec<Unit> = Vec::new();
    // Before the first packet FFmpeg prints the parameters one extra time.
    let mut started = false;
    for line in log.lines() {
        let words: Vec<&str> = line.split_whitespace().collect();
        let Some(line) = line.strip_prefix("[trace_headers @ ").and_then(|l| l.split_once("] ")).map(|l| l.1) else {
            let binary = |bits: &str| bits.bytes().all(|b| b == b'0' || b == b'1');
            let field = matches!(words[..], [.., bits, "=", value] if binary(bits) && value.parse::<i64>().is_ok());
            assert!(!field, "en rad ur spårningen står mitt i en annan: {line}");
            continue;
        };
        if line.starts_with("Packet:") {
            started = true;
            continue;
        }
        if !started {
            continue;
        }
        let words: Vec<&str> = line.split_whitespace().collect();
        match words[..] {
            [pos, name, bits, "=", value] if pos.parse::<usize>().is_ok() => {
                let (pos, value) = (pos.parse().unwrap(), value.parse().unwrap());
                let field = Field { pos, name: name.into(), bits: bits.len(), value };
                units.last_mut().expect("fält utan enhet").fields.push(field);
            }
            _ => units.push(Unit { kind: line.trim().into(), fields: Vec::new() }),
        }
    }
    units
}

/// A picture as ffprobe sees it, in display order.
#[derive(Debug, Clone, PartialEq)]
pub struct Probed {
    pub key: bool,
    pub pts: Option<u64>,
    pub kind: char,
}

pub fn probe(input: &[u8], format: &str, options: &[&str]) -> Vec<Probed> {
    let mut args = vec!["-v", "error"];
    args.extend(options);
    args.extend(["-f", format, "-i", "pipe:0", "-select_streams", "v:0", "-show_entries"]);
    args.extend(["frame=key_frame,pts,pict_type", "-of", "compact=p=0:nk=0"]);
    let (out, _) = run("ffprobe", &args, input);
    let text = String::from_utf8(out).unwrap();
    let mut frames = Vec::new();
    for line in text.lines().filter(|l| l.contains("pict_type=")) {
        let get = |key: &str| line.split('|').find_map(|pair| pair.strip_prefix(key)?.strip_prefix('=')).unwrap_or("");
        frames.push(Probed { key: get("key_frame") == "1", pts: get("pts").parse().ok(), kind: get("pict_type").chars().next().unwrap_or('?') });
    }
    frames
}

/// Information about the video track from ffprobe, as key and value.
pub fn stream_info(input: &[u8], format: &str) -> Vec<(String, String)> {
    let args = ["-v", "error", "-f", format, "-i", "pipe:0", "-select_streams", "v:0", "-show_streams", "-of", "default=nw=1"];
    let (out, _) = run("ffprobe", &args, input);
    let text = String::from_utf8(out).unwrap();
    text.lines().filter_map(|l| l.split_once('=')).map(|(k, v)| (k.to_string(), v.to_string())).collect()
}

/// Everything ffprobe says about each decoded picture, in display order, as
/// key and value. What is in the picture's side data is included.
pub fn frames_info(input: &[u8], format: &str) -> Vec<HashMap<String, String>> {
    let args = ["-v", "error", "-f", format, "-i", "pipe:0", "-select_streams", "v:0", "-show_frames", "-of", "default"];
    let (out, _) = run("ffprobe", &args, input);
    let text = String::from_utf8(out).unwrap();
    let frames = text.split("[FRAME]").skip(1);
    frames.map(|frame| frame.lines().filter_map(|l| l.split_once('=')).map(|(k, v)| (k.to_string(), v.to_string())).collect()).collect()
}

/// FFmpeg's decoded pictures in display order as they are, in their own
/// format (8 bits as bytes, more as 16 bits with the low byte first). What
/// FFmpeg complains about is included, so that the test can require it to be empty.
pub fn raw(input: &[u8], format: &str, all: bool) -> (Vec<u8>, String) {
    let mut args = vec!["-hide_banner", "-loglevel", "warning"];
    if all {
        args.extend(["-flags", "+output_corrupt", "-flags2", "+showall"]);
    }
    args.extend(["-f", format, "-i", "pipe:0"]);
    args.extend(["-f", "rawvideo", "-fps_mode", "passthrough", "pipe:1"]);
    run("ffmpeg", &args, input)
}

/// One checksum per decoded picture, in display order. With `all`
/// FFmpeg also shows pictures it considers broken itself.
pub fn hashes(input: &[u8], format: &str, all: bool) -> Vec<String> {
    let mut args = vec!["-hide_banner", "-loglevel", "fatal"];
    if all {
        args.extend(["-flags", "+output_corrupt", "-flags2", "+showall"]);
    }
    args.extend(["-f", format, "-i", "pipe:0", "-fps_mode", "passthrough", "-f", "framemd5", "pipe:1"]);
    let (out, _) = run("ffmpeg", &args, input);
    let text = String::from_utf8(out).unwrap();
    let lines = text.lines().filter(|l| !l.starts_with('#'));
    lines.filter_map(|l| l.rsplit(',').next()).map(|hash| hash.trim().to_string()).collect()
}

/// The NAL units in a byte stream, without start codes.
pub fn units(stream: &[u8]) -> Vec<&[u8]> {
    let codes: Vec<usize> = (0..stream.len().saturating_sub(2)).filter(|&i| stream[i..i + 3] == [0, 0, 1]).collect();
    let ends = codes.iter().skip(1).copied().chain([stream.len()]);
    let trimmed = |unit: &'_ [u8]| -> usize { unit.iter().rposition(|&b| b != 0).map_or(0, |last| last + 1) };
    let units = codes.iter().zip(ends).map(|(&code, end)| &stream[code + 3..end]);
    units.map(|unit| &unit[..trimmed(unit)]).filter(|unit| !unit.is_empty()).collect()
}

/// The type of the NAL unit.
pub fn kind(unit: &[u8]) -> u8 {
    unit[0] >> 1 & 63
}

/// Joins NAL units into a byte stream.
pub fn stream<'a>(units: impl IntoIterator<Item = &'a [u8]>) -> Vec<u8> {
    let mut out = Vec::new();
    for unit in units {
        out.extend([0, 0, 0, 1]);
        out.extend(unit);
    }
    out
}

/// The same random numbers every time (xorshift).
pub struct Random(pub u64);

impl Random {
    /// A flow of its own for round `n`, so that a round can be rerun
    /// alone (splitmix64).
    pub fn round(seed: u64, n: u64) -> Random {
        let mut z = seed.wrapping_add(n.wrapping_mul(0x9e37_79b9_7f4a_7c15));
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        Random((z ^ (z >> 31)) | 1)
    }

    pub fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }

    /// A number from 0 up to, but not including, `limit`.
    pub fn below(&mut self, limit: usize) -> usize {
        ((self.next() >> 11) % limit as u64) as usize
    }

    pub fn flag(&mut self) -> bool {
        self.below(2) == 1
    }

    /// A number from `low` up to and including `high`.
    pub fn range(&mut self, low: i64, high: i64) -> i64 {
        low + ((self.next() >> 11) % (high - low + 1) as u64) as i64
    }
}

/// Our decoded pictures in display order, and the decoder afterwards.
pub fn decode(packets: &[Packet]) -> (Vec<Frame>, Decoder) {
    decode_with(packets, threads())
}

/// Number of threads in the decoder during the tests: one, unless HEVC_AVKODARE
/// says otherwise.
pub fn threads() -> usize {
    std::env::var("HEVC_AVKODARE").ok().map_or(1, |count| count.parse().expect("a number"))
}

pub fn decode_with(packets: &[Packet], threads: usize) -> (Vec<Frame>, Decoder) {
    let mut decoder = Decoder::new();
    decoder.set_threads(threads);
    let mut frames = Vec::new();
    for packet in packets {
        decoder.push(packet);
        frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    }
    decoder.finish();
    frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    (frames, decoder)
}

/// The picture as FFmpeg writes it with rawvideo: only what is to be shown.
pub fn bytes(frame: &Frame) -> Vec<u8> {
    let mut out = Vec::new();
    frame.write(&mut out, true).unwrap();
    out
}

/// MD5 as text, as FFmpeg writes it.
pub fn md5(data: &[u8]) -> String {
    let mut sum = Md5::new();
    sum.update(data);
    sum.finish().iter().map(|byte| format!("{byte:02x}")).collect()
}

/// Compares our pictures with FFmpeg's, byte for byte. Returns a description of
/// the first difference.
pub fn differ(ours: &[Frame], theirs: &[u8]) -> Option<String> {
    let mut at = 0;
    for (number, frame) in ours.iter().enumerate() {
        let mine = bytes(frame);
        let Some(facit) = theirs.get(at..at + mine.len()) else {
            return Some(format!("FFmpeg har bara {} byte, bild {number} börjar på {at}", theirs.len()));
        };
        if let Some(place) = mine.iter().zip(facit).position(|(a, b)| a != b) {
            let format = frame.format();
            let (_, _, w, h) = frame.crop;
            let size = if format.depth_luma > 8 || format.depth_chroma > 8 { 2 } else { 1 };
            let luma = w * h * size;
            let (sx, sy) = format.shift();
            let (plane, x, y) = if place < luma || format.chroma == 0 {
                (0, place / size % w, place / size / w)
            } else {
                let (cw, ch) = (w.div_ceil(1 << sx), h.div_ceil(1 << sy));
                let rest = (place - luma) / size;
                (1 + rest / (cw * ch), rest % (cw * ch) % cw, rest % (cw * ch) / cw)
            };
            let wrong = mine.iter().zip(facit).filter(|(a, b)| a != b).count();
            return Some(format!(
                "bild {number} (poc {}): plan {plan} x {x} y {y}: vi {} facit {}, {wrong} byte skiljer",
                frame.poc, mine[place], facit[place], plan = plane
            ));
        }
        at += mine.len();
    }
    (at != theirs.len()).then(|| format!("vi har {} bilder om {at} byte, FFmpeg {} byte", ours.len(), theirs.len()))
}
