//! The decoder as the player uses it: from file to picture through
//! `video::Decoder`. The reference is dav1d, by itself or through FFmpeg.
use dopeplayer::demux::auto::Auto;
use dopeplayer::demux::{Codec, ColourInfo, Demuxer, Mastering, Packet, Track};
use dopeplayer::video::{Decoder, Picture, Primaries, Sampling, Samples, Transfer};
use std::io::Write;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, OnceLock};

/// Runs a program with `input` on stdin and returns stdout.
pub fn run(program: &str, args: &[&str], input: &[u8]) -> Vec<u8> {
    let mut child = Command::new(program)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap_or_else(|_| panic!("testerna behöver {program}"));
    let mut stdin = child.stdin.take().unwrap();
    let input = input.to_vec();
    let writer = std::thread::spawn(move || drop(stdin.write_all(&input)));
    let output = child.wait_with_output().unwrap();
    writer.join().unwrap();
    assert!(output.status.success(), "{program} misslyckades: {args:?}\n{}", String::from_utf8_lossy(&output.stderr));
    output.stdout
}

/// A file that is removed when it is no longer needed.
struct Temp(std::path::PathBuf);

impl Temp {
    fn with(data: &[u8]) -> Self {
        static NUMBER: AtomicUsize = AtomicUsize::new(0);
        let name = format!("av1-{}-{}", std::process::id(), NUMBER.fetch_add(1, Ordering::Relaxed));
        let path = std::path::Path::new(env!("CARGO_TARGET_TMPDIR")).join(name);
        std::fs::write(&path, data).unwrap();
        Self(path)
    }

    fn path(&self) -> &str {
        self.0.to_str().unwrap()
    }
}

impl Drop for Temp {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

/// Encodes a test picture with aomenc to IVF.
pub fn aomenc(source: &str, format: &str, frames: usize, options: &[&str]) -> Vec<u8> {
    let frames = frames.to_string();
    let y4m = run("ffmpeg", &["-v", "error", "-f", "lavfi", "-i", source, "-frames:v", &frames, "-pix_fmt", format, "-strict", "-1", "-f", "yuv4mpegpipe", "-"], &[]);
    let mut args = vec!["--ivf", "--threads=2", "--cpu-used=6", "--end-usage=q", "--cq-level=30", "--quiet"];
    args.extend(options);
    // The file is read twice.
    let input = Temp::with(&y4m);
    args.extend(["-o", "-", input.path()]);
    run("aomenc", &args, &[])
}

/// The same stream in another file.
pub fn remux(file: &[u8], container: &str) -> Vec<u8> {
    let from = Temp::with(file);
    if container == "mp4" {
        let to = Temp::with(&[]);
        run("ffmpeg", &["-v", "error", "-y", "-i", from.path(), "-c", "copy", "-movflags", "faststart", "-f", "mp4", to.path()], &[]);
        return std::fs::read(&to.0).unwrap();
    }
    let (kind, extra) = if container == "fmp4" { ("mp4", &["-movflags", "frag_keyframe+empty_moov"][..]) } else { (container, &[][..]) };
    run("ffmpeg", &[&["-v", "error", "-i", from.path(), "-c", "copy"][..], extra, &["-f", kind, "-"]].concat(), &[])
}

fn dav1d(ivf: &[u8]) -> Vec<u8> {
    let file = Temp::with(ivf);
    run("dav1d", &["-q", "--threads", "2", "--demuxer", "ivf", "-i", file.path(), "--muxer", "yuv", "-o", "-"], &[])
}

pub fn read(file: &[u8]) -> (Track, Vec<Packet>) {
    let mut demuxer = Auto::new(None, Default::default());
    file.chunks(20_000).for_each(|piece| demuxer.push(piece));
    demuxer.finish();
    let packets = std::iter::from_fn(|| demuxer.next_packet()).collect();
    (demuxer.tracks()[0].clone(), packets)
}

/// The packets in an IVF file.
pub fn ivf_packets(file: &[u8]) -> Vec<Packet> {
    let mut packets = Vec::new();
    let mut rest = &file[32..];
    while let Some((head, data)) = rest.split_at_checked(12) {
        let size = u32::from_le_bytes(head[..4].try_into().unwrap()) as usize;
        packets.push(Packet { data: data[..size].to_vec(), pts: Some(packets.len() as u64 * 3600), ..Packet::default() });
        rest = &data[size..];
    }
    packets
}

fn feed(decoder: &mut Decoder, packets: &[Packet]) -> Vec<Arc<Picture>> {
    let mut pictures = Vec::new();
    for packet in packets {
        decoder.push(packet);
        pictures.extend(std::iter::from_fn(|| decoder.next_picture(false)));
    }
    decoder.finish();
    pictures.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    pictures
}

fn play(track: &Track, packets: &[Packet]) -> Vec<Arc<Picture>> {
    assert_eq!(track.codec, Codec::Av1);
    let mut decoder = Decoder::new(track.codec, &track.private).unwrap();
    decoder.describe(track.colour);
    feed(&mut decoder, packets)
}

pub fn bare(packets: &[Packet]) -> Vec<Arc<Picture>> {
    feed(&mut Decoder::new(Codec::Av1, &[]).unwrap(), packets)
}

/// All bits, plane by plane, as the reference writes them.
pub fn raw(picture: &Picture) -> Vec<u8> {
    let mut out = Vec::new();
    for view in (0..3).map(|i| picture.plane(i)) {
        for y in 0..view.height {
            let row = y * view.stride..y * view.stride + view.width;
            match view.samples {
                Samples::U8(samples) => out.extend(&samples[row]),
                Samples::U16(samples) => out.extend(samples[row].iter().flat_map(|v| v.to_le_bytes())),
            }
        }
    }
    out
}

fn same(name: &str, pictures: &[Arc<Picture>], facit: &[u8]) {
    let mut at = 0;
    for (n, picture) in pictures.iter().enumerate() {
        assert!(!picture.damaged, "{name}: bild {n} är märkt som skadad");
        let ours = raw(picture);
        assert!(facit.get(at..at + ours.len()) == Some(&ours[..]), "{name}: bild {n} skiljer, {:?}", picture.format);
        at += ours.len();
    }
    assert_eq!(at, facit.len(), "{name}: {} bilder", pictures.len());
}

pub const MOVING: &str = "testsrc2=size=352x288:rate=25";

#[test]
fn samma_bilder_ur_alla_filer() {
    let stream = aomenc(MOVING, "yuv420p", 20, &["--kf-max-dist=10", "--lag-in-frames=8"]);
    for container in ["mp4", "fmp4", "matroska", "webm", "mpegts"] {
        let file = remux(&stream, container);
        let source = Temp::with(&file);
        // FFmpeg does not recognize its own AV1 in TS, so there the IVF file is the reference.
        let facit = if container == "mpegts" {
            dav1d(&stream)
        } else {
            run("ffmpeg", &["-v", "error", "-c:v", "libdav1d", "-i", source.path(), "-fps_mode", "passthrough", "-f", "rawvideo", "-"], &[])
        };
        let (track, packets) = read(&file);
        let pictures = play(&track, &packets);
        assert_eq!(pictures.len(), 20, "{container}");
        same(container, &pictures, &facit);
        let times: Vec<u64> = pictures.iter().map(|p| p.pts.unwrap()).collect();
        assert!(times.windows(2).all(|t| t[1] == t[0] + 3600), "{container}: {times:?}");
    }
}

#[test]
fn alla_farger_och_djup() {
    for (format, sampling, depth, profile) in [
        ("yuv420p", Sampling::C420, 8, "--profile=0"),
        ("yuv420p10le", Sampling::C420, 10, "--profile=0"),
        ("yuv422p", Sampling::C422, 8, "--profile=2"),
        ("yuv422p10le", Sampling::C422, 10, "--profile=2"),
        ("yuv444p", Sampling::C444, 8, "--profile=1"),
        ("yuv444p10le", Sampling::C444, 10, "--profile=1"),
        ("yuv420p12le", Sampling::C420, 12, "--profile=2"),
    ] {
        let bits = format!("--bit-depth={depth}");
        let stream = aomenc(MOVING, format, 8, &[profile, &bits]);
        for file in [stream.clone(), remux(&stream, "matroska"), remux(&stream, "mp4")] {
            let pictures = if file.starts_with(b"DKIF") {
                bare(&ivf_packets(&file))
            } else {
                let (track, packets) = read(&file);
                play(&track, &packets)
            };
            assert_eq!((pictures[0].format.sampling, pictures[0].format.depth), (sampling, (depth, depth)));
            same(format, &pictures, &dav1d(&stream));
        }
    }
    for (format, depth) in [("yuv420p", 8), ("yuv420p10le", 10)] {
        let stream = aomenc(MOVING, format, 8, &["--monochrome", &format!("--bit-depth={depth}")]);
        let pictures = bare(&ivf_packets(&stream));
        assert_eq!((pictures[0].format.sampling, pictures[0].plane(1).width), (Sampling::Mono, 0));
        same("svartvitt", &pictures, &dav1d(&stream));
        // In 8-bit 4:2:0 it gets gray chroma.
        assert!(pictures[0].plain().bytes(2).0.iter().all(|&v| v == 128));
    }
}

#[test]
fn filmkorn_superres_skalning_och_rutor() {
    let large = "testsrc2=size=1280x720:rate=25";
    let cases: [(&str, &str, &str, usize, &[&str]); 11] = [
        ("filmkorn", MOVING, "yuv420p", 8, &["--film-grain-test=2"]),
        ("filmkorn i 10 bitar", MOVING, "yuv420p10le", 8, &["--film-grain-test=5", "--bit-depth=10"]),
        ("superres", MOVING, "yuv420p", 8, &["--superres-mode=1", "--superres-denominator=13", "--superres-kf-denominator=11"]),
        ("superres i 10 bitar", MOVING, "yuv420p10le", 8, &["--superres-mode=1", "--superres-denominator=16", "--superres-kf-denominator=16", "--bit-depth=10"]),
        ("superres på måfå", MOVING, "yuv420p", 12, &["--superres-mode=2"]),
        ("skalade referenser", MOVING, "yuv420p", 12, &["--resize-mode=1", "--resize-denominator=14", "--resize-kf-denominator=9"]),
        ("skalat på måfå", MOVING, "yuv420p", 16, &["--resize-mode=2"]),
        ("rutor", large, "yuv420p", 6, &["--tile-columns=2", "--tile-rows=1"]),
        ("rutor i 10 bitar", large, "yuv420p10le", 6, &["--tile-columns=1", "--tile-rows=2", "--bit-depth=10", "--num-tile-groups=3"]),
        ("skärm", MOVING, "yuv444p", 6, &["--tune-content=screen", "--profile=1"]),
        ("utan förlust", MOVING, "yuv420p", 4, &["--lossless=1"]),
    ];
    for (name, source, format, frames, options) in cases {
        let stream = aomenc(source, format, frames, options);
        let pictures = bare(&ivf_packets(&stream));
        assert_eq!(pictures.len(), frames, "{name}");
        same(name, &pictures, &dav1d(&stream));
        if name.starts_with("skala") {
            let sizes: std::collections::HashSet<usize> = pictures.iter().map(|p| p.format.width).collect();
            assert!(sizes.len() > 1, "{name}: alla bilder har samma storlek");
            // The shape on the screen is the same however few pixels the picture has.
            assert!(pictures.iter().all(|p| p.format.width == 352 || p.format.aspect == (352, 288)), "{name}");
        }
    }
}

#[test]
fn udda_storlekar() {
    for (w, h) in [(16, 16), (17, 19), (66, 65), (130, 2 * 67), (351, 287)] {
        let stream = aomenc(&format!("testsrc2=size={w}x{h}:rate=25,format=yuv444p"), "yuv420p", 5, &[]);
        let pictures = bare(&ivf_packets(&stream));
        assert_eq!((pictures[0].format.width, pictures[0].format.height), (w, h));
        same("udda", &pictures, &dav1d(&stream));
    }
}

/// Two key frames into the stream, the pictures before and after of different sizes.
fn joined() -> &'static [Vec<Packet>; 2] {
    static BOTH: OnceLock<[Vec<Packet>; 2]> = OnceLock::new();
    BOTH.get_or_init(|| {
        [(MOVING, "yuv420p"), ("testsrc2=size=200x120:rate=25", "yuv420p10le")]
            .map(|(source, format)| ivf_packets(&aomenc(source, format, 24, &["--kf-max-dist=8", "--kf-min-dist=8", "--lag-in-frames=0", if format == "yuv420p" { "--bit-depth=8" } else { "--bit-depth=10" }])))
    })
}

#[test]
fn storleken_och_djupet_byts_mitt_i() {
    let [first, second] = joined();
    let right: Vec<Vec<u8>> = [first, second, first].iter().flat_map(|part| bare(part)).map(|p| raw(&p)).collect();
    let found = bare(&[&first[..], second, first].concat());
    assert_eq!(found.len(), 72);
    assert!(found.iter().map(|p| raw(p)).eq(right), "bilderna ändras av bytet");
    assert_eq!((found[23].format.depth.0, found[24].format.depth.0, found[24].format.width), (8, 10, 200));
}

#[test]
fn borjar_mitt_i_och_spolar() {
    let whole = &joined()[0];
    let right: Vec<Vec<u8>> = bare(whole).iter().map(|p| raw(p)).collect();
    // Without a key frame nothing is shown until the next one comes.
    let found = bare(&whole[3..]);
    assert_eq!(found[0].pts, whole[8].pts);
    assert!(found.iter().map(|p| raw(p)).eq(right[8..].iter().cloned()));
    assert!(found.iter().all(|p| !p.damaged));
    // A seek backwards and forwards, in the middle of a group of pictures.
    let mut back = whole.clone();
    back[8].discontinuity = true;
    let found = bare(&[&whole[..13], &back[8..]].concat());
    let wanted = right[..13].iter().chain(&right[8..]);
    assert!(found.iter().map(|p| raw(p)).eq(wanted.cloned()), "{} bilder", found.len());
    let mut lost = whole.clone();
    lost[10].discontinuity = true;
    let found = bare(&[&lost[..6], &lost[10..]].concat());
    let wanted = right[..6].iter().chain(&right[16..]);
    assert!(found.iter().map(|p| raw(p)).eq(wanted.cloned()), "{} bilder", found.len());
}

/// In MP4 the sequence header may be only in the track description.
#[test]
fn sekvenshuvudet_bara_i_beskrivningen() {
    let stream = aomenc(MOVING, "yuv420p", 12, &["--kf-max-dist=6"]);
    let (track, mut packets) = read(&remux(&stream, "mp4"));
    assert!(track.private.len() > 4, "ingen beskrivning");
    let mut removed = 0;
    for packet in &mut packets {
        let mut kept = Vec::new();
        for unit in dopeplayer::video::av1::obu::split(&packet.data) {
            if unit[0] >> 3 & 15 == 1 { removed += 1 } else { kept.extend_from_slice(unit) }
        }
        packet.data = kept;
    }
    assert!(removed > 0);
    packets[0].discontinuity = true;
    same("bara i beskrivningen", &play(&track, &packets), &dav1d(&stream));
}

struct Random(u64);

impl Random {
    fn below(&mut self, n: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 >> 20) as usize % n.max(1)
    }
}

/// Whatever is broken: no crash, nothing that gets stuck, and everything after
/// the next whole key frame is right.
#[test]
fn trasiga_strommar() {
    static PANICS: AtomicUsize = AtomicUsize::new(0);
    let before = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        if info.location().is_some_and(|l| l.file().contains("video/av1")) {
            PANICS.fetch_add(1, Ordering::Relaxed);
        }
        before(info);
    }));
    let rounds = std::env::var("AV1_VARV").ok().and_then(|v| v.parse().ok()).unwrap_or(150);
    let mut random = Random(0x5eed_1234_9876_4321);
    let sources = [
        joined()[0].clone(),
        joined()[1].clone(),
        ivf_packets(&aomenc("testsrc2=size=256x192:rate=25", "yuv420p", 24, &["--kf-max-dist=8", "--kf-min-dist=8", "--lag-in-frames=0", "--tile-columns=1", "--superres-mode=2", "--film-grain-test=1"])),
        ivf_packets(&aomenc("testsrc2=size=160x128:rate=25", "yuv444p", 24, &["--kf-max-dist=8", "--kf-min-dist=8", "--lag-in-frames=0", "--profile=1", "--tune-content=screen"])),
    ];
    let right: Vec<Vec<Vec<u8>>> = sources.iter().map(|s| bare(s).iter().map(|p| raw(p)).collect()).collect();
    for round in 0..rounds {
        let which = round % sources.len();
        let mut packets = sources[which].clone();
        for _ in 0..1 + random.below(3) {
            // Only the first two groups: the third must be whole.
            let at = random.below(16);
            let length = packets[at].data.len();
            match random.below(6) {
                0 => packets[at].data.truncate(random.below(length)),
                1 => packets[at].data.clear(),
                2 => packets.swap(at, 15),
                3 => {
                    let from = random.below(length);
                    let to = (from + 40).min(length);
                    (from..to).for_each(|i| packets[at].data[i] = random.below(256) as u8);
                }
                _ => {
                    let reach = if random.below(3) == 0 { length } else { length.min(40) };
                    let bit = random.below(8 * reach);
                    if length > 0 {
                        packets[at].data[bit / 8] ^= 128 >> (bit % 8);
                    }
                }
            }
        }
        let pictures = bare(&packets);
        let good: Vec<&Arc<Picture>> = pictures.iter().filter(|p| p.pts >= sources[which][16].pts).collect();
        assert!(good.len() >= 8, "varv {round}: {} bilder på slutet", good.len());
        let last = &good[good.len() - 8..];
        assert!(last.iter().map(|p| raw(p)).eq(right[which][16..].iter().cloned()), "varv {round}: fel bild efter skadan");
    }
    assert_eq!(PANICS.load(Ordering::Relaxed), 0, "avkodaren snubblade");
}

#[test]
fn hdr_foljer_med() {
    let source = Temp::with(&aomenc(MOVING, "yuv420p10le", 2, &["--bit-depth=10", "--color-primaries=bt2020", "--transfer-characteristics=smpte2084", "--matrix-coefficients=bt2020ncl", "--chroma-sample-position=colocated"]));
    // From the stream itself: only the colors.
    let pictures = bare(&ivf_packets(&std::fs::read(&source.0).unwrap()));
    let colour = pictures[0].format.colour;
    assert_eq!((colour.primaries, colour.transfer, colour.place, colour.light), (Primaries::Bt2020, Transfer::Pq, 2, None));
    // SVT-AV1 writes the light levels in the stream.
    let encoded = run("ffmpeg", &["-v", "error", "-i", source.path(), "-c:v", "libsvtav1", "-svtav1-params",
        "mastering-display=G(0.265,0.690)B(0.150,0.060)R(0.680,0.320)WP(0.3127,0.3290)L(1000,0.005):content-light=1000,400", "-f", "ivf", "-"], &[]);
    let pictures = bare(&ivf_packets(&encoded));
    let colour = pictures[0].format.colour;
    assert_eq!((colour.transfer, colour.light), (Transfer::Pq, Some((1000, 400))));
    let master = colour.mastering.expect("the display is missing");
    let near = |a: (u16, u16), b: (u16, u16)| a.0.abs_diff(b.0) <= 1 && a.1.abs_diff(b.1) <= 1;
    assert!([(34000, 16000), (13250, 34500), (7500, 3000)].into_iter().zip(master.primaries).all(|(a, b)| near(a, b)), "{master:?}");
    assert!(near(master.white, (15635, 16450)) && master.brightest == 10_000_000 && master.darkest.abs_diff(50) <= 1, "{master:?}");
    // What the file says applies when the stream says nothing.
    let plain = ivf_packets(&aomenc(MOVING, "yuv420p", 1, &[]));
    let mut decoder = Decoder::new(Codec::Av1, &[]).unwrap();
    let light = Some((600, 100));
    let mastering = Some(Mastering { primaries: [(1, 2); 3], white: (3, 4), brightest: 5, darkest: 6 });
    decoder.describe(Some(ColourInfo { primaries: 9, transfer: 18, light, mastering, ..ColourInfo::default() }));
    let colour = feed(&mut decoder, &plain)[0].format.colour;
    assert_eq!((colour.primaries, colour.transfer, colour.light, colour.mastering), (Primaries::Bt2020, Transfer::Hlg, light, mastering));
}

/// The plain code and the one for the processor give the same pictures as dav1d, with one
/// and with four threads. AV1_MAPP is a folder with streams, `namn.ivf`, and
/// dav1d's pictures, `namn.yuv`. Can be run where there is no encoder.
#[test]
#[ignore = "behöver AV1_MAPP"]
fn alla_vagar_over_en_mapp() {
    use dopeplayer::video::av1::{Settings, cpu};
    let folder = std::env::var("AV1_MAPP").expect("AV1_MAPP");
    let mut files: Vec<_> = std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().path()).filter(|p| p.extension().is_some_and(|e| e == "ivf")).collect();
    files.sort();
    let mut wrong = Vec::new();
    for file in &files {
        let packets = ivf_packets(&std::fs::read(file).unwrap());
        let facit = std::fs::read(file.with_extension("yuv")).unwrap();
        for (level, threads) in [(None, 1), (None, 4), (Some(cpu::Level::Plain), 1)] {
            cpu::set(level);
            let mut decoder = dopeplayer::video::av1::Decoder::new(Settings { threads, ..Settings::default() });
            let mut ours = Vec::new();
            for packet in &packets {
                decoder.push(&packet.data, None);
                while let Some(frame) = decoder.poll() {
                    frame.write(&mut ours).unwrap();
                }
            }
            decoder.finish();
            while let Some(frame) = decoder.next() {
                frame.write(&mut ours).unwrap();
            }
            if ours != facit {
                wrong.push(format!("{} {level:?} {threads}", file.display()));
            }
        }
    }
    cpu::set(None);
    println!("{} strömmar", files.len());
    assert!(!files.is_empty() && wrong.is_empty(), "skiljer: {wrong:#?}");
}
