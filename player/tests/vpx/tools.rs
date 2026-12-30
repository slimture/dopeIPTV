//! Tools for the tests: encoders, references and readers.
use dopeplayer::demux::{Codec, Demuxer, mkv::MkvDemuxer, mp4::Mp4Demuxer};
use dopeplayer::video::{vp8, vp9};
use std::io::Write;
use std::process::{Command, Stdio};
use std::sync::{Arc, OnceLock};

/// Runs a program with `input` on stdin and returns stdout.
pub fn run(program: &str, args: &[&str], input: &[u8]) -> Vec<u8> {
    let (out, error) = attempt(program, args, input);
    assert!(error.is_none(), "{program} misslyckades: {args:?}\n{}", error.unwrap());
    out
}

/// Like `run`, but also returns the error if there was one.
pub fn attempt(program: &str, args: &[&str], input: &[u8]) -> (Vec<u8>, Option<String>) {
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap_or_else(|_| panic!("testerna behöver {program}"));
    let mut stdin = child.stdin.take().unwrap();
    let input = input.to_vec();
    let writer = std::thread::spawn(move || {
        let _ = stdin.write_all(&input);
    });
    let output = child.wait_with_output().unwrap();
    writer.join().unwrap();
    let error = (!output.status.success()).then(|| String::from_utf8_lossy(&output.stderr).into_owned());
    (output.stdout, error)
}

/// The pictures according to libvpx, from an IVF file. Homebrew has the library but not the program
/// vpxdec, and then `vpxdec.c` is built. On Linux the two gave the same bytes and exit code for 1766
/// random streams.
pub fn vpxdec(file: &[u8]) -> (Vec<u8>, Option<String>) {
    static OWN: OnceLock<Option<String>> = OnceLock::new();
    let own = OWN.get_or_init(|| {
        let missing = Command::new("vpxdec").arg("--help").stdout(Stdio::null()).stderr(Stdio::null()).status().is_err();
        (missing && !cfg!(windows)).then(|| {
            let program = format!("{}/vpxdec-egen", env!("CARGO_TARGET_TMPDIR"));
            let source = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/vpx/vpxdec.c");
            let done = Command::new("cc").args(["-o", &program, source, "-lvpx"]).output().expect("testerna behöver en C-kompilator");
            assert!(done.status.success(), "testerna behöver libvpx: {}", String::from_utf8_lossy(&done.stderr));
            program
        })
    });
    match own {
        Some(program) => attempt(program, &[], file),
        None => attempt("vpxdec", &["--rawvideo", "-o", "-", "-"], file),
    }
}

/// Reads a whole file, WebM or MP4.
pub fn demuxer(file: &[u8]) -> Box<dyn Demuxer> {
    let mut demuxer: Box<dyn Demuxer> =
        if file.get(4..8) == Some(b"ftyp") { Box::new(Mp4Demuxer::new()) } else { Box::new(MkvDemuxer::new()) };
    demuxer.push(file);
    demuxer.finish();
    demuxer
}

/// The packets in an IVF file, in Matroska and WebM, or in MP4.
pub fn packets(file: &[u8]) -> Vec<Vec<u8>> {
    if file.starts_with(b"DKIF") {
        let mut packets = Vec::new();
        let mut rest = &file[32..];
        while let Some((head, data)) = rest.split_at_checked(12) {
            let size = u32::from_le_bytes(head[..4].try_into().unwrap()) as usize;
            let Some((packet, next)) = data.split_at_checked(size) else { break };
            packets.push(packet.to_vec());
            rest = next;
        }
        return packets;
    }
    let mut demuxer = demuxer(file);
    let packets = std::iter::from_fn(|| demuxer.next_packet()).map(|p| p.data).collect();
    assert!(demuxer.tracks().iter().any(|t| matches!(t.codec, Codec::Vp8 | Codec::Vp9)));
    packets
}

/// Packs in IVF, for the programs that are the reference.
pub fn ivf(fourcc: &[u8; 4], packets: &[Vec<u8>]) -> Vec<u8> {
    let mut file = b"DKIF\0\0\x20\0".to_vec();
    file.extend(fourcc);
    file.extend([64, 0, 64, 0, 25, 0, 0, 0, 1, 0, 0, 0]);
    file.extend((packets.len() as u32).to_le_bytes());
    file.extend([0; 4]);
    for (i, packet) in packets.iter().enumerate() {
        file.extend((packet.len() as u32).to_le_bytes());
        file.extend((i as u64).to_le_bytes());
        file.extend(packet);
    }
    file
}

/// What the decoders for VP8 and VP9 have in common.
pub trait Decoder: Default {
    fn set_threads(&mut self, threads: usize);
    fn set_simd(&mut self, simd: vp9::Simd);
    fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>);
    fn push(&mut self, data: &[u8], pts: Option<u64>);
    fn discontinuity(&mut self);
    fn finish(&mut self);
    fn ready(&self) -> bool;
    fn poll(&mut self) -> Option<vp9::Frame>;
    fn next(&mut self) -> Option<vp9::Frame>;
}

macro_rules! decoder {
    ($type:ty) => {
        impl Decoder for $type {
            fn set_threads(&mut self, threads: usize) {
                self.set_threads(threads);
            }
            fn set_simd(&mut self, simd: vp9::Simd) {
                self.set_simd(simd);
            }
            fn set_waker(&mut self, waker: Arc<dyn Fn() + Send + Sync>) {
                self.set_waker(waker);
            }
            fn push(&mut self, data: &[u8], pts: Option<u64>) {
                self.push(data, pts);
            }
            fn discontinuity(&mut self) {
                self.discontinuity();
            }
            fn finish(&mut self) {
                self.finish();
            }
            fn ready(&self) -> bool {
                self.ready()
            }
            fn poll(&mut self) -> Option<vp9::Frame> {
                self.poll()
            }
            fn next(&mut self) -> Option<vp9::Frame> {
                self.next()
            }
        }
    };
}
decoder!(vp8::Decoder);
decoder!(vp9::Decoder);

/// Everything our decoder shows, with a certain number of threads.
pub fn decode<D: Decoder>(packets: &[Vec<u8>], threads: usize, simd: vp9::Simd) -> Vec<vp9::Frame> {
    let mut decoder = D::default();
    decoder.set_threads(threads);
    decoder.set_simd(simd);
    let mut frames = Vec::new();
    for (i, packet) in packets.iter().enumerate() {
        decoder.push(packet, Some(i as u64));
        frames.extend(std::iter::from_fn(|| decoder.poll()));
    }
    decoder.finish();
    frames.extend(std::iter::from_fn(|| decoder.next()));
    frames
}

/// Decodes the file with the format it has.
pub fn decode_any(file: &[u8], packets: &[Vec<u8>], threads: usize, simd: vp9::Simd) -> Vec<vp9::Frame> {
    let old = if file.starts_with(b"DKIF") { &file[8..12] == b"VP80" } else { demuxer(file).tracks()[0].codec == Codec::Vp8 };
    if old { decode::<vp8::Decoder>(packets, threads, simd) } else { decode::<vp9::Decoder>(packets, threads, simd) }
}

/// Compares the pictures with the reference, which is the same pixels in sequence. The error says where
/// the first difference is.
pub fn compare(frames: &[vp9::Frame], truth: &[u8]) -> Result<(), String> {
    let mut at = 0;
    for (n, frame) in frames.iter().enumerate() {
        let mut ours = Vec::new();
        frame.write(&mut ours).unwrap();
        let format = frame.format();
        let Some(theirs) = truth.get(at..at + ours.len()) else {
            return Err(format!("bild {n} av {} finns inte i facit ({} byte)", frames.len(), truth.len()));
        };
        at += ours.len();
        if ours != theirs {
            let wrong = ours.iter().zip(theirs).filter(|(a, b)| a != b).count();
            let mut first = ours.iter().zip(theirs).position(|(a, b)| a != b).unwrap() / format.bytes();
            for plane in 0..3 {
                let (w, h) = format.plane(plane);
                if first < w * h {
                    let i = ours.iter().zip(theirs).position(|(a, b)| a != b).unwrap();
                    let place = format!("plan {plane} x {} y {}", first % w, first / w);
                    return Err(format!("bild {n} {format:?}: {wrong} fel, först {place}: {} mot {}", ours[i], theirs[i]));
                }
                first -= w * h;
            }
        }
    }
    if at != truth.len() { Err(format!("{} byte över i facit efter {} bilder", truth.len() - at, frames.len())) } else { Ok(()) }
}
