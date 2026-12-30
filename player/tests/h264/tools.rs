//! Tools for the tests: FFmpeg as reference and our own path from stream
//! to pictures.
use dopeplayer::demux::{Codec, Demuxer, Packet, ts::TsDemuxer};
use dopeplayer::video::h264::{Event, Frontend, Picture, Shown};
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

/// Decodes a raw H.264 stream with the standard's own decoder, JM, whose
/// program `ldecod` is at the given path. The pictures come as
/// raw samples, 16 bits per sample when the stream has more than 8.
pub fn jm(decoder: &str, stream: &[u8]) -> Vec<u8> {
    static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    let number = NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    // JM writes logs where it runs, so each run gets its own folder.
    let dir = std::env::temp_dir().join(format!("dopeplayer-jm-{}-{number}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(dir.join("in.264"), stream).unwrap();
    let output = Command::new(decoder)
        .args(["-p", "InputFile=in.264", "-p", "OutputFile=out.yuv", "-p", "RefFile=", "-p", "Silent=1"])
        .current_dir(&dir)
        .output()
        .expect("H264_JM ska peka på JM:s ldecod");
    let pictures = std::fs::read(dir.join("out.yuv")).unwrap_or_default();
    std::fs::remove_dir_all(&dir).unwrap();
    let said = String::from_utf8_lossy(&output.stdout).into_owned() + &String::from_utf8_lossy(&output.stderr);
    let complaints: Vec<&str> = said.lines().filter(|line| line.to_lowercase().contains("error") || line.contains("warning")).collect();
    assert!(output.status.success() && complaints.is_empty(), "JM klagar på strömmen: {complaints:?}");
    pictures
}

/// A moving test picture encoded with libx264 to a transport stream.
pub fn encode(source: &str, frames: u32, options: &[&str]) -> Vec<u8> {
    let frames = frames.to_string();
    let mut args = vec!["-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", source, "-frames:v", &frames];
    args.extend(["-c:v", "libx264"]);
    args.extend(options);
    args.extend(["-f", "mpegts", "pipe:1"]);
    run("ffmpeg", &args, &[]).0
}

/// The packets of the video track from a transport stream.
pub fn packets(ts: &[u8]) -> Vec<Packet> {
    let mut demuxer = TsDemuxer::new();
    demuxer.push(ts);
    demuxer.finish();
    let mut packets = Vec::new();
    while let Some(packet) = demuxer.next_packet() {
        let codec = demuxer.tracks().iter().find(|t| t.id == packet.track).map(|t| t.codec);
        if codec == Some(Codec::H264) {
            packets.push(packet);
        }
    }
    packets
}

/// Everything that comes out of our H.264 part, in the order it comes.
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

pub fn decode(packets: &[Packet]) -> Output {
    feed(Frontend::new(), packets)
}

/// Like `decode`, with a decoder that the test has set up.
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
}

/// FFmpeg's parsing of every NAL unit in the stream. `format` is
/// "mpegts" or "h264".
pub fn trace(input: &[u8], format: &str) -> Vec<Unit> {
    // The filter is on the input, in the same thread as the one reading the stream.
    // On the output its lines get interleaved with that thread's complaints (measured).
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
    pub interlaced: bool,
    pub top_field_first: bool,
}

pub fn probe(input: &[u8], format: &str, options: &[&str]) -> Vec<Probed> {
    let mut args = vec!["-v", "error"];
    args.extend(options);
    args.extend(["-f", format, "-i", "pipe:0", "-select_streams", "v:0", "-show_entries"]);
    args.extend(["frame=key_frame,pts,pict_type,interlaced_frame,top_field_first", "-of", "compact=p=0:nk=0"]);
    let (out, _) = run("ffprobe", &args, input);
    let text = String::from_utf8(out).unwrap();
    let mut frames = Vec::new();
    for line in text.lines().filter(|l| l.contains("pict_type=")) {
        let get = |key: &str| line.split('|').find_map(|pair| pair.strip_prefix(key)?.strip_prefix('=')).unwrap_or("");
        frames.push(Probed {
            key: get("key_frame") == "1",
            pts: get("pts").parse().ok(),
            kind: get("pict_type").chars().next().unwrap_or('?'),
            interlaced: get("interlaced_frame") == "1",
            top_field_first: get("top_field_first") == "1",
        });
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

/// A slice as FFmpeg's decoder sees it (-debug pict+mmco).
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Seen {
    pub frame_num: u32,
    /// Picture order for the top and bottom field, as FFmpeg counts.
    pub poc: [i32; 2],
    /// The length of lists 0 and 1.
    pub refs: [u32; 2],
    /// Short-term references in the picture buffer: frame_num and picture order.
    pub short: Vec<(u32, i32)>,
    /// Long-term references: index, frame_num and picture order.
    pub long: Vec<(u32, u32, i32)>,
}

pub fn debug(input: &[u8], format: &str) -> Vec<Seen> {
    let mut args = vec!["-hide_banner", "-nostats", "-loglevel", "repeat+debug", "-threads", "1", "-debug", "pict+mmco"];
    args.extend(["-f", format, "-i", "pipe:0", "-f", "null", "-"]);
    let (_, log) = run("ffmpeg", &args, input);
    let mut slices = Vec::new();
    let mut seen = Seen::default();
    let mut long = false;
    // What is before this line comes from the probing of the stream.
    let log = log.split_once("Stream mapping:").expect("ffmpeg startade aldrig").1;
    for line in log.lines() {
        let Some(line) = line.strip_prefix("[h264 @ ").and_then(|l| l.split_once("] ")).map(|l| l.1) else { continue };
        let number = |key: &str| -> Option<&str> {
            let rest = &line[line.find(key)? + key.len()..];
            Some(rest.split(|c: char| c.is_whitespace()).next().unwrap_or(""))
        };
        if line.starts_with("short term list:") {
            seen = Seen::default();
            long = false;
        } else if line.starts_with("long term list:") {
            long = true;
        } else if line.starts_with("slice:") {
            let pair = |text: &str| -> [i32; 2] {
                let (a, b) = text.split_once('/').unwrap();
                [a.parse().unwrap(), b.parse().unwrap()]
            };
            seen.frame_num = number("frame:").unwrap().parse().unwrap();
            seen.poc = pair(number("poc:").unwrap());
            seen.refs = pair(number("ref:").unwrap()).map(|n| n as u32);
            slices.push(seen.clone());
        } else if let (Some(frame_num), Some(poc)) = (number("fn:"), number("poc:")) {
            let index: u32 = line.split_whitespace().next().unwrap().parse().unwrap();
            let (frame_num, poc) = (frame_num.parse().unwrap(), poc.parse().unwrap());
            if long { seen.long.push((index, frame_num, poc)) } else { seen.short.push((frame_num, poc)) }
        }
    }
    slices
}

/// FFmpeg's decoded pictures in display order as they are, in 4:2:0 with
/// the chroma after the luma. What FFmpeg complains about is included, so that
/// the test can require it to be empty. With `all` FFmpeg also shows
/// pictures it considers broken itself.
pub fn raw(input: &[u8], format: &str, all: bool) -> (Vec<u8>, String) {
    raw_as(input, format, "yuv420p", all)
}

/// Like `raw`, in the given pixel format: it must be the stream's own,
/// so that FFmpeg does not convert anything.
pub fn raw_as(input: &[u8], format: &str, pixels: &str, all: bool) -> (Vec<u8>, String) {
    raw_with(input, format, pixels, all, false)
}

/// Like `raw_as`. With `plain` FFmpeg computes with its ordinary C code and
/// not with the handwritten machine code, and on one thread.
pub fn raw_with(input: &[u8], format: &str, pixels: &str, all: bool, plain: bool) -> (Vec<u8>, String) {
    let mut args = vec!["-hide_banner", "-loglevel", "warning"];
    if plain {
        args.extend(["-cpuflags", "0", "-threads", "1"]);
    }
    if all {
        args.extend(["-flags", "+output_corrupt", "-flags2", "+showall"]);
    }
    args.extend(["-f", format, "-i", "pipe:0"]);
    if pixels == "gray" {
        // FFmpeg decodes eight bits without color to a format with color.
        // The plane is extracted as it is, without conversion.
        args.extend(["-vf", "extractplanes=y"]);
    } else {
        args.extend(["-pix_fmt", pixels]);
    }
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
