//! The standard's own test streams (ITU-T H.264.1), each with the pictures from
//! the standard's reference decoder as the expected answer. It is the only reference here that
//! is not FFmpeg.
//!
//! The streams are not in the repo. Fetch the zip files under
//! https://www.itu.int/wftp3/av-arch/jvt-site/draft_conformance/ (AVCv1,
//! FRExt and Professional_profiles) and unpack each one into its own
//! folder under a common one. Then:
//!
//!     H264_CONFORMANCE=/var/tmp/h264conf cargo test --release --test h264 standardens -- --ignored --nocapture
//!
//! H264_ONLY=name takes only folders whose name contains the text.
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::{COVERAGE_NAMES, Coverage, Decoder, Planes, Stats};
use std::path::{Path, PathBuf};

/// Everything the decoder gives from a raw H.264 stream, and which pictures it
/// marked as damaged.
pub fn decode(stream: &[u8], threads: usize) -> (Vec<Planes>, Stats, Vec<bool>) {
    let mut decoder = Decoder::with_threads(threads);
    let (mut pictures, mut damaged) = (Vec::new(), Vec::new());
    for chunk in stream.chunks(1 << 16) {
        let packet = Packet { data: chunk.to_vec(), ..Packet::default() };
        decoder.push(&packet);
        while let Some(output) = decoder.poll() {
            damaged.push(output.damaged);
            pictures.push(output.planes());
        }
    }
    decoder.finish();
    while let Some(output) = decoder.next() {
        damaged.push(output.damaged);
        pictures.push(output.planes());
    }
    assert_eq!(decoder.panics(), 0, "avkodaren gick sönder");
    (pictures, decoder.stats(), damaged)
}

fn files(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(entries) = std::fs::read_dir(dir) else { return };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() { files(&path, out) } else { out.push(path) }
    }
}

fn is_stream(path: &Path) -> bool {
    use std::io::Read;
    let mut head = [0u8; 4];
    let read = std::fs::File::open(path).and_then(|mut f| f.read(&mut head)).unwrap_or(0);
    read == 4 && (head == [0, 0, 0, 1] || head[..3] == [0, 0, 1])
}

fn is_yuv(path: &Path) -> bool {
    let name = path.file_name().unwrap().to_string_lossy().to_lowercase();
    name.ends_with(".yuv") || name.ends_with(".qcif") || name.ends_with(".cif")
}

fn stem(path: &Path) -> String {
    let name = path.file_stem().unwrap().to_string_lossy().to_lowercase();
    name.trim_end_matches("_dec").trim_end_matches("_rec").trim_end_matches("_nogray").trim_end_matches("-norpt").to_string()
}

/// The stream and its reference in a folder. If there are several pairs, those with the same
/// name are taken, otherwise the largest.
fn pairs(dir: &Path) -> Vec<(PathBuf, PathBuf)> {
    let mut all = Vec::new();
    files(dir, &mut all);
    all.sort();
    let size = |p: &PathBuf| std::fs::metadata(p).map_or(0, |m| m.len());
    let streams: Vec<PathBuf> = all.iter().filter(|p| !is_yuv(p) && is_stream(p)).cloned().collect();
    let pictures: Vec<PathBuf> = all.iter().filter(|p| is_yuv(p)).cloned().collect();
    let mut found = Vec::new();
    for stream in &streams {
        // If there are several with the same name, the cropped one applies, without gray
        // around it, and the one without pictures shown several times.
        let plain = |y: &&PathBuf| {
            let name = y.to_string_lossy().to_lowercase();
            name.contains("nogray") || name.contains("norpt")
        };
        let named: Vec<&PathBuf> = pictures.iter().filter(|y| stem(y) == stem(stream)).collect();
        if let Some(yuv) = named.iter().find(|y| plain(y)).or(named.first()) {
            found.push((stream.clone(), (*yuv).clone()));
        }
    }
    if found.is_empty()
        && let Some(stream) = streams.iter().max_by_key(|p| size(p))
    {
        // Without a reference in the folder FFmpeg has to be it: an empty path.
        found.push((stream.clone(), pictures.iter().max_by_key(|p| size(p)).cloned().unwrap_or_default()));
    }
    found
}

/// Adler-32 as FFmpeg's framecrc computes it: from zero.
fn adler(planes: &Planes) -> u32 {
    let (mut a, mut b) = (0u32, 0u32);
    let mut add = |byte: u8| {
        a = (a + u32::from(byte)) % 65521;
        b = (b + a) % 65521;
    };
    for plane in &planes.data {
        for &sample in plane {
            add(sample as u8);
            if planes.depth > 8 {
                add((sample >> 8) as u8);
            }
        }
    }
    b << 16 | a
}

/// Compares with FFmpeg's pictures through one checksum per picture.
fn against_ffmpeg(stream: &Path, pictures: &[Planes], stats: &Stats, damaged: &[bool]) -> Verdict {
    let damaged = damaged.iter().filter(|&&d| d).count();
    if let Some(reason) = stats.unsupported {
        return Verdict::Unsupported(reason, 0, pictures.len());
    }
    if pictures.is_empty() {
        return Verdict::Nothing;
    }
    let args = ["-hide_banner", "-loglevel", "error", "-i", stream.to_str().unwrap(), "-fps_mode", "passthrough", "-f", "framecrc", "pipe:1"];
    let (out, complaints) = crate::tools::run("ffmpeg", &args, &[]);
    let text = String::from_utf8(out).unwrap();
    let sums: Vec<u32> = text.lines().filter(|l| !l.starts_with('#')).filter_map(|l| l.rsplit("0x").next()).map(|h| u32::from_str_radix(h.trim(), 16).unwrap()).collect();
    if sums.len() != pictures.len() {
        return Verdict::Differs(format!("FFmpeg ger {} bilder, vi {}", sums.len(), pictures.len()));
    }
    if let Some(first) = (0..sums.len()).find(|&i| adler(&pictures[i]) != sums[i]) {
        return Verdict::Differs(format!("bild {first} har en annan kontrollsumma än FFmpegs"));
    }
    if damaged > 0 || !complaints.is_empty() {
        return Verdict::Differs(format!("{damaged} bilder märkta som skadade, och FFmpeg säger {complaints:?}"));
    }
    Verdict::SameAsFfmpeg(pictures.len())
}

enum Verdict {
    Same(usize),
    SameAsFfmpeg(usize),
    Differs(String),
    /// The reason, and how many pictures were still shown whole and damaged.
    Unsupported(&'static str, usize, usize),
    Nothing,
}

/// A picture as bytes, the way the reference decoder writes it.
fn bytes_of(picture: &Planes) -> Vec<u8> {
    let mut out = Vec::new();
    for plane in &picture.data {
        for &sample in plane {
            out.push(sample as u8);
            if picture.depth > 8 {
                out.push((sample >> 8) as u8);
            }
        }
    }
    out
}

/// When the stream has something the decoder cannot handle: what is still shown as
/// whole must be in the reference, in the same order.
fn partly(pictures: &[Planes], damaged: &[bool], facit: &[u8], reason: &'static str) -> Verdict {
    let mut at = 0;
    let mut sound = 0;
    for (number, picture) in pictures.iter().enumerate().filter(|(number, _)| !damaged[*number]) {
        let ours = bytes_of(picture);
        let Some(found) = (at..).step_by(ours.len()).take_while(|start| start + ours.len() <= facit.len()).find(|&start| facit[start..start + ours.len()] == ours[..]) else {
            return Verdict::Differs(format!("bild {number} visas som hel men finns inte i facit"));
        };
        at = found + ours.len();
        sound += 1;
    }
    Verdict::Unsupported(reason, sound, pictures.len() - sound)
}

fn judge(pictures: &[Planes], stats: &Stats, damaged: &[bool], facit: &[u8]) -> Verdict {
    if let Some(reason) = stats.unsupported {
        return partly(pictures, damaged, facit, reason);
    }
    let damaged = damaged.iter().filter(|&&d| d).count();
    let Some(first) = pictures.first() else {
        return Verdict::Nothing;
    };
    let bytes = if first.depth > 8 { 2 } else { 1 };
    let luma = first.width * first.height * bytes;
    let chroma: usize = first.data[1].len() * 2 * bytes;
    // The reference decoder writes chroma planes for pictures without color too.
    let blank = if first.chroma == 0 { luma / 2 } else { 0 };
    let frame = luma + chroma + blank;
    let mut at = 0;
    for (number, picture) in pictures.iter().enumerate() {
        if at + frame > facit.len() {
            return Verdict::Differs(format!("facit har bara {} bilder, vi {}", facit.len() / frame, pictures.len()));
        }
        for (plane, data) in picture.data.iter().enumerate() {
            let reference = &facit[at..at + data.len() * bytes];
            let value = |i: usize| if bytes == 1 { u16::from(reference[i]) } else { u16::from_le_bytes([reference[2 * i], reference[2 * i + 1]]) };
            let wrong: Vec<usize> = (0..data.len()).filter(|&i| data[i] != value(i)).collect();
            if let Some(&i) = wrong.first() {
                let width = if plane == 0 { picture.width } else { picture.width.div_ceil(2) };
                let (scale, rows) = if plane == 0 { (16, 16) } else { (8, if picture.chroma == 1 { 8 } else { 16 }) };
                let mut blocks: Vec<(usize, usize)> = wrong.iter().map(|&i| ((i / width) / rows, (i % width) / scale)).collect();
                blocks.sort();
                blocks.dedup();
                return Verdict::Differs(format!(
                    "bild {number} plan {plane}: {} prov skiljer, först i ({}, {}) där vi har {} och facit {}; {} makroblock, de första (rad, kolumn): {:?}",
                    wrong.len(),
                    i % width,
                    i / width,
                    data[i],
                    value(i),
                    blocks.len(),
                    &blocks[..blocks.len().min(6)]
                ));
            }
            at += data.len() * bytes;
        }
        at += blank;
    }
    if at != facit.len() {
        return Verdict::Differs(format!("facit har {} bilder, vi {}", facit.len() / frame, pictures.len()));
    }
    if damaged > 0 {
        return Verdict::Differs(format!("{damaged} bilder märkta som skadade fast de är rätt: {:?}", stats.first_fault));
    }
    Verdict::Same(pictures.len())
}

/// Streams that must give a clear no: they use what the decoder
/// does not have (slice groups, SP slices, 4:4:4 and lossless).
const REFUSED: [&str; 5] = ["FM1_BT_B", "FM1_FT_E", "FM2_SVA_C", "SP1_BT_A", "sp2_bt_b"];

#[test]
#[ignore = "behöver standardens provströmmar: se filens början"]
fn standardens_provstrommar() {
    let Ok(root) = std::env::var("H264_CONFORMANCE") else {
        panic!("H264_CONFORMANCE ska peka på mappen med provströmmarna");
    };
    let only = std::env::var("H264_ONLY").unwrap_or_default().to_lowercase();
    let threads = std::env::var("H264_THREADS").ok().and_then(|t| t.parse().ok()).unwrap_or(0);
    dopeplayer::video::h264::plain(std::env::var("H264_PLAIN").is_ok());
    let mut dirs: Vec<PathBuf> = std::fs::read_dir(&root).unwrap().flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect();
    dirs.sort();
    let (mut same, mut second, mut frames, mut wrong, mut refused, mut empty) = (0, 0, 0, Vec::new(), Vec::new(), Vec::new());
    let mut total = Coverage::default();
    for dir in dirs {
        let name = dir.file_name().unwrap().to_string_lossy().to_string();
        if !name.to_lowercase().contains(&only) {
            continue;
        }
        let found = pairs(&dir);
        if found.is_empty() {
            empty.push(name.clone());
        }
        for (stream, yuv) in found {
            let label = format!("{name}/{}", stream.file_name().unwrap().to_string_lossy());
            let (pictures, stats, damaged) = decode(&std::fs::read(&stream).unwrap(), threads);
            for (sum, count) in total.counts.iter_mut().zip(stats.coverage.counts) {
                *sum += count;
            }
            let verdict = if yuv.as_os_str().is_empty() {
                against_ffmpeg(&stream, &pictures, &stats, &damaged)
            } else {
                judge(&pictures, &stats, &damaged, &std::fs::read(&yuv).unwrap())
            };
            match verdict {
                Verdict::Same(count) => {
                    same += 1;
                    frames += count;
                    println!("lika      {label}: {count} bilder");
                }
                Verdict::SameAsFfmpeg(count) => {
                    second += 1;
                    println!("som FFmpeg {label}: {count} bilder, utan facit i mappen");
                }
                Verdict::Differs(how) => {
                    let marked = damaged.iter().filter(|&&d| d).count();
                    println!("OLIKA     {label}: {how}; {marked} märkta som skadade, {:?}, {:?}", stats.unsupported, stats.first_fault);
                    wrong.push(label);
                }
                Verdict::Unsupported(why, sound, marked) => {
                    println!("avböjd    {label}: {why}; {sound} bilder före och efter visas hela och är rätt, {marked} är märkta som skadade");
                    refused.push(label);
                }
                Verdict::Nothing => {
                    println!("INGET     {label}: inga bilder och inget skäl");
                    wrong.push(label);
                }
            }
        }
    }
    let seen = COVERAGE_NAMES.iter().zip(total.counts).filter(|(name, _)| !name.is_empty());
    println!("verktyg: {}", seen.map(|(name, count)| format!("{name}: {count}")).collect::<Vec<_>>().join(", "));
    println!(
        "{same} strömmar lika med facit ({frames} bilder), {second} utan facit lika med FFmpeg, {} avböjda, {} olika, {} mappar utan ström",
        refused.len(),
        wrong.len(),
        empty.len()
    );
    let unexpected: Vec<&String> = refused.iter().filter(|label| !REFUSED.iter().any(|name| label.starts_with(name))).collect();
    if only.is_empty() {
        assert!(wrong.is_empty(), "olika: {wrong:?}");
        assert!(unexpected.is_empty(), "avböjda utan att stå i listan: {unexpected:?}");
    }
}

/// Writes one sum per stream, to see that a change gives the same pictures as
/// before on every path. H264_SUMMOR points to a folder with streams, in it or in
/// folders under it, and H264_VAG selects the path: 0 is the plain code.
#[test]
#[ignore = "behöver strömmar: se H264_SUMMOR"]
fn summor() {
    let root = std::env::var("H264_SUMMOR").expect("H264_SUMMOR ska peka på en mapp");
    let threads = std::env::var("H264_THREADS").ok().and_then(|t| t.parse().ok()).unwrap_or(0);
    let ways = dopeplayer::video::lanes::Path::all();
    let way = std::env::var("H264_VAG").ok().and_then(|v| v.parse().ok()).unwrap_or(ways.len() - 1);
    ways[way].choose();
    let mut all = Vec::new();
    files(Path::new(&root), &mut all);
    all.retain(|p| !is_yuv(p) && is_stream(p));
    all.sort();
    for path in all {
        let (pictures, stats, damaged) = decode(&std::fs::read(&path).unwrap(), threads);
        let sum = pictures.iter().zip(&damaged).fold(1u64, |sum, (picture, &damaged)| {
            sum.wrapping_mul(0x0100_0000_01b3) ^ u64::from(adler(picture)) << 1 ^ u64::from(damaged)
        });
        let name = path.strip_prefix(&root).unwrap().display().to_string();
        println!("{name}: {} bilder {sum:016x} {:?} {:?}", pictures.len(), stats.unsupported, stats.first_fault);
    }
}
