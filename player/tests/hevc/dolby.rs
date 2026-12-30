//! Dolby Vision: the metadata as FFmpeg reads it, the colors as they were
//! from the start, and the same picture from all containers.
#[path = "../common/mod.rs"]
#[allow(dead_code)]
mod files;
#[path = "../common/dolby.rs"]
mod rpu;
use files::{Temp, ffmpeg};
use dopeplayer::demux::{Codec, Demuxer, auto::Auto, keys::Keys};
use dopeplayer::video::dolby::{self, Dolby, Follower, Piece, Profile};
use dopeplayer::video::light::{Plan, from_pq, to_pq};
use dopeplayer::video::{Colour, Decoder, Matrix, Picture, Primaries, Samples, Transfer};
use rpu::{FULL, MINIMAL, ONE, Part, Told};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

const SIZE: (usize, usize) = (320, 192);
/// Squares of this size have one color each, so that the lower resolution of the chroma does not
/// interfere.
const TILE: usize = 16;

fn random(mut seed: u64) -> impl FnMut(usize) -> usize {
    move |limit| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed % limit.max(1) as u64) as usize
    }
}

/// A lossless stream with squares in `colour(picture, square)`, and `told` after each picture.
fn stream(count: usize, colour: impl Fn(usize, usize) -> [u16; 3], told: impl Fn(usize) -> Vec<u8>) -> Vec<u8> {
    marked("range=full", count, colour, told)
}

/// This is how an HDR10 picture is marked.
const HDR10: &str = "range=limited:colorprim=9:transfer=16:colormatrix=9";

fn marked(marks: &str, count: usize, colour: impl Fn(usize, usize) -> [u16; 3], told: impl Fn(usize) -> Vec<u8>) -> Vec<u8> {
    let (w, h) = SIZE;
    let mut raw = Vec::new();
    for picture in 0..count {
        for (plane, by) in [(0, 1), (1, 2), (2, 2)] {
            for (y, x) in (0..h / by).flat_map(|y| (0..w / by).map(move |x| (y, x))) {
                raw.extend(colour(picture, y * by / TILE * (w / TILE) + x * by / TILE)[plane].to_le_bytes());
            }
        }
    }
    let size = format!("{w}x{h}");
    let plain = ffmpeg(
        &["-f", "rawvideo", "-pix_fmt", "yuv420p10le", "-color_range", if marks == "range=full" { "pc" } else { "tv" }, "-s", &size, "-r", "25", "-i", "-", "-c:v", "libx265",
          "-x265-params", &format!("lossless=1:bframes=0:log-level=none:{marks}:aud=1:slices=1"), "-f", "hevc"],
        &raw,
    );
    // The metadata is last in each picture, before the next delimiter.
    let mut out = Vec::new();
    let starts: Vec<usize> = (0..plain.len() - 5).filter(|&n| plain[n..].starts_with(&[0, 0, 0, 1]) && plain[n + 4] >> 1 == 35).chain([plain.len()]).collect();
    assert_eq!(starts.len(), count + 1);
    for (n, part) in starts.windows(2).enumerate() {
        out.extend(&plain[part[0]..part[1]]);
        out.extend([0, 0, 0, 1]);
        out.extend(told(n));
        // Without any metadata nothing is left of the NAL unit.
        if out.ends_with(&[0, 0, 0, 1]) {
            out.truncate(out.len() - 4);
        }
    }
    out
}

fn pack(stream: &[u8], options: &[&str]) -> Vec<u8> {
    static COUNT: AtomicUsize = AtomicUsize::new(0);
    let number = COUNT.fetch_add(1, Ordering::Relaxed);
    let (from, to) = (Temp::with(&format!("dolby-{number}.hevc"), stream), Temp::new(&format!("dolby-{number}.ut")));
    ffmpeg(&[&["-r", "25", "-i", &from.0, "-c", "copy"][..], options, &["-y", &to.0, "-t", "0", "-f", "null"]].concat(), &[]);
    to.read()
}

const MKV: [&str; 2] = ["-f", "matroska"];

fn play(data: &[u8]) -> Vec<Arc<Picture>> {
    let mut demuxer = Auto::new(None, Keys::default());
    let mut packets = Vec::new();
    for part in data.chunks(5000) {
        demuxer.push(part);
        packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    let track = demuxer.tracks().iter().find(|t| t.codec == Codec::Hevc).expect("ingen HEVC").clone();
    let mut decoder = Decoder::new(track.codec, &track.private).unwrap();
    let mut out = Vec::new();
    for packet in packets.iter().filter(|p| p.track == track.id) {
        decoder.push(packet);
        out.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    }
    decoder.finish();
    out.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    out
}

/// The values of the squares in the middle, in parts of 1024.
fn tiles(picture: &Picture) -> Vec<[f64; 3]> {
    let (w, h) = SIZE;
    let at = |plane: usize, x: usize, y: usize| {
        let view = picture.plane(plane);
        let Samples::U16(samples) = view.samples else { panic!("tio bitar") };
        f64::from(samples[y * view.stride + x]) / 1024.0
    };
    let place = |n: usize| (n % (w / TILE) * TILE + TILE / 2, n / (w / TILE) * TILE + TILE / 2);
    (0..w * h / TILE / TILE).map(place).map(|(x, y)| [at(0, x, y), at(1, x / 2, y / 2), at(2, x / 2, y / 2)]).collect()
}

fn colours(seed: u64) -> impl Fn(usize, usize) -> [u16; 3] {
    move |picture, tile| {
        let mut next = random(seed * 100_000 + picture as u64 * 1000 + tile as u64 + 1);
        (0..20).for_each(|_| _ = next(2));
        [next(1024) as u16, 312 + next(400) as u16, 312 + next(400) as u16]
    }
}

/// From color to the values of the picture, in the opposite direction to the player. Written separately
/// with the numbers for IPT (Ebner and Fairchild) and two percent mixing.
fn made(rgb: [f64; 3]) -> [f64; 3] {
    let mul = |m: [[f64; 3]; 3], v: [f64; 3]| m.map(|r| r[0] * v[0] + r[1] * v[1] + r[2] * v[2]);
    let light = rgb.map(from_pq);
    let xyz = mul([[0.636_958, 0.144_617, 0.168_881], [0.262_700, 0.677_998, 0.059_302], [0.0, 0.028_073, 1.060_985]], light);
    let eye = mul([[0.400_24, 0.707_60, -0.080_81], [-0.226_30, 1.165_32, 0.045_70], [0.0, 0.0, 0.918_22]], xyz);
    let eye = mul([[0.96, 0.02, 0.02], [0.02, 0.96, 0.02], [0.02, 0.02, 0.96]], eye).map(to_pq);
    let [i, p, t] = mul([[0.4, 0.4, 0.2], [4.455, -4.851, 0.396], [0.8056, 0.3572, -1.1628]], eye);
    [i, p + 0.5, t + 0.5]
}

#[test]
fn fargerna_blir_som_de_var() {
    let mut next = random(5);
    let wanted: Vec<[f64; 3]> = (0..240).map(|n| {
        let grey = 0.05 + 0.7 * (n % 24) as f64 / 24.0;
        if n < 24 { [grey; 3] } else { [0; 3].map(|_| (grey + next(100) as f64 / 500.0 - 0.1).clamp(0.02, 0.9)) }
    }).collect();
    let codes = wanted.iter().map(|&c| made(c).map(|v| (v * 1024.0).round())).collect::<Vec<_>>();
    assert!(codes.iter().flatten().all(|v| (0.0..1024.0).contains(v)));
    let data = stream(2, |_, tile| codes[tile].map(|v| v as u16), |_| Told::usual().nal());
    let pictures = play(&pack(&data, &MKV));
    assert_eq!(pictures.len(), 2);
    let own = pictures[0].dolby.as_ref().expect("profil 5 känns inte igen");
    let colour = pictures[0].format.colour;
    assert_eq!((colour.matrix, colour.primaries, colour.transfer), (Matrix::Ipt, Primaries::Bt2020, Transfer::Pq));
    assert_eq!(colour.mastering.unwrap().brightest / 10_000, 1000, "3079 av 4095 i PQ är 1000 cd/m²");
    // First without rounding. Then the stream must have exactly the rounded values.
    let worst = wanted.iter().flat_map(|w| {
        let shown = own.show(made(*w));
        (0..3).map(move |n| (shown[n] - w[n]).abs())
    }).fold(0.0, f64::max);
    println!("240 färger fram och tillbaka: störst fel {:.2} av 1023 i PQ", worst * 1023.0);
    assert!(worst * 1023.0 < 0.5);
    assert!(tiles(&pictures[0]).iter().zip(&codes).all(|(s, c)| s.map(|v| v * 1024.0) == *c));
    // Those who do not convert by themselves get an ordinary HDR10 picture, not a purple one.
    let plain = pictures[0].plain();
    assert!(plain.dolby.is_none() && plain.format.colour.matrix == Matrix::Bt2020);
    let at = |n: usize, x: usize, y: usize| f64::from(plain.bytes(n).0[y * plain.bytes(n).1 + x]);
    let mut far = 0f64;
    for (n, [r, g, b]) in wanted.iter().enumerate() {
        let (x, y) = (n % 20 * TILE + 8, n / 20 * TILE + 8);
        let light = 0.2627 * r + 0.6780 * g + 0.0593 * b;
        far = far.max((at(0, x, y) - 16.0 - 219.0 * light).abs()).max((at(1, x / 2, y / 2) - 128.0 - 224.0 * (b - light) / 1.8814).abs()).max((at(2, x / 2, y / 2) - 128.0 - 224.0 * (r - light) / 1.4746).abs());
    }
    println!("samma som åtta bitar: störst fel {far:.2} av 255");
    assert!(far < 4.0);
}

/// All numbers in the metadata, as ffprobe writes them.
#[test]
fn uppgifterna_som_ffprobe_laser_dem() {
    let mut next = random(77);
    let all: Vec<Told> = (0..30).map(|n| if n == 0 { Told::usual() } else { Told::random(&mut next) }).collect();
    let data = stream(all.len(), colours(1), |n| all[n].nal());
    let file = Temp::with("dolby-uppgifter.hevc", &data);
    let shown = String::from_utf8(std::process::Command::new("ffprobe").args(["-v", "error", "-show_frames", &file.0]).output().unwrap().stdout).unwrap();
    let ints = |text: &str| text.split_whitespace().map(|v| v.split('/').next().unwrap().parse::<f64>().unwrap()).collect::<Vec<_>>();
    let frames: Vec<&str> = shown.split("[FRAME]").skip(1).collect();
    assert_eq!(frames.len(), all.len());
    let mut mixed = 0;
    for (told, frame) in all.iter().zip(&frames) {
        let ours = dolby::parse(&told.nal(), None).unwrap().dolby.unwrap();
        let values = |key: &str| frame.lines().filter_map(|l| l.strip_prefix(key)?.strip_prefix('=')).map(ints).collect::<Vec<_>>();
        let limits: Vec<Vec<f64>> = ours.curves.iter().map(|c| c.from.iter().chain([&c.last]).map(|v| v * 1024.0).collect()).collect();
        assert_eq!(limits, values("pivots"));
        let one = ONE as f64;
        let (mut plain, mut constants, mut parts) = (Vec::new(), Vec::new(), Vec::new());
        for piece in ours.curves.iter().flat_map(|c| &c.pieces) {
            match piece {
                Piece::Curve(v) => plain.push(v.map(|v| v * one).to_vec()),
                Piece::Mixed(c, v) => {
                    constants.push(vec![c * one]);
                    parts.push(v.iter().flatten().map(|v| v * one).collect::<Vec<_>>());
                }
            }
        }
        // FFmpeg writes only the numbers that exist, and ours that are missing are zero.
        let same = |ours: &[Vec<f64>], theirs: &[Vec<f64>]| {
            ours.len() == theirs.len() && ours.iter().zip(theirs).all(|(a, b)| a[..b.len()] == b[..] && a[b.len()..].iter().all(|&v| v == 0.0))
        };
        assert!(same(&plain, &values("poly_coef")), "{plain:?} {:?}", values("poly_coef"));
        assert!(same(&constants, &values("mmr_constant")) && same(&parts, &values("mmr_coef")));
        mixed += parts.len();
        assert_eq!(ours.matrix.concat().iter().map(|v| v * 8192.0).collect::<Vec<_>>(), values("ycc_to_rgb_matrix")[0]);
        assert_eq!(ours.offset.map(|v| v * 2f64.powi(28)).to_vec(), values("ycc_to_rgb_offset")[0]);
        assert_eq!(values("rgb_to_lms_matrix")[0], told.eye.map(f64::from));
    }
    assert!(mixed > 20);
    println!("{} uppgifter, {mixed} blandade delar: alla tal lika", all.len());
}

#[test]
fn samma_ur_alla_behallare() {
    let mut next = random(3);
    let all: Vec<Told> = (0..6).map(|_| Told::random(&mut next)).collect();
    let data = stream(6, colours(2), |n| all[n].nal());
    let right: Vec<Dolby> = all.iter().map(|t| dolby::parse(&t.nal(), None).unwrap().dolby.unwrap()).collect();
    for (name, options) in [("ts", &["-f", "mpegts"][..]), ("mkv", &["-f", "matroska"]), ("mp4", &["-tag:v", "hvc1", "-movflags", "faststart", "-f", "mp4"]),
        ("mp4 i delar", &["-movflags", "frag_keyframe+empty_moov", "-f", "mp4"])] {
        let mut data = pack(&data, options);
        let names: &[Option<&[u8; 4]>] = if name.starts_with("mp4") { &[None, Some(b"dvh1"), Some(b"dvhe")] } else { &[None] };
        for tag in names {
            // This is how those that can only be shown as Dolby Vision are marked.
            if let Some(tag) = tag {
                let at = data.windows(4).position(|w| matches!(w, b"hvc1" | b"hev1" | b"dvh1") && w != b"mp41").unwrap();
                let at = at + data[at + 4..].windows(4).position(|w| matches!(w, b"hvc1" | b"hev1" | b"dvh1")).map_or(0, |n| n + 4);
                data[at..at + 4].copy_from_slice(*tag);
            }
            let pictures = play(&data);
            assert_eq!(pictures.len(), 6, "{name} {tag:?}");
            for (n, picture) in pictures.iter().enumerate() {
                assert_eq!(picture.dolby.as_deref(), Some(&right[n]), "{name} {tag:?}: bild {n}");
            }
        }
    }
}

/// The pictures in an HDR10 stream with this metadata, and the same stream without.
fn over(all: &[Vec<u8>]) -> (Vec<Arc<Picture>>, Vec<Arc<Picture>>) {
    // Within what is allowed, from 64 to 940.
    let safe = |n: usize, t: usize| colours(4)(n, t).map(|v| (64 + u32::from(v) * 876 / 1023) as u16);
    let with = play(&pack(&marked(HDR10, all.len(), safe, |n| all[n].clone()), &MKV));
    let without = play(&pack(&marked(HDR10, all.len(), safe, |_| Vec::new()), &MKV));
    assert!(with.len() == all.len() && without.len() == all.len());
    for (a, b) in with.iter().zip(&without) {
        assert!(tiles(a) == tiles(b), "själva bilden ska aldrig ändras");
        // The only thing new in the format is what applies to the scene.
        let mut format = a.format;
        format.colour.vision = None;
        assert_eq!(format, b.format);
        assert!(!a.is_odd() && b.dolby.is_none() && b.format.colour.vision.is_none());
    }
    (with, without)
}

/// Profiles 7 and 8 have an HDR10 picture as the base. The curves are applied only when they say
/// something reasonable.
#[test]
fn kurvor_ovanpa_hdr10() {
    let bent = Told::eight(true);
    let minimal = Told { second: Some(MINIMAL), ..Told::eight(true) };
    let full = Told { second: Some(FULL), ..Told::eight(true) };
    // Green instead of gray, much brighter, and profile 5's own numbers on an ordinary picture.
    let mut green = Told::eight(true);
    green.offset[1] += 1 << 25;
    let mut bright = Told::eight(true);
    bright.curves[0] = (vec![0, 1023], vec![Part::Curve(vec![0, 3 * ONE / 2])]);
    let odd = Told { five: false, ..Told::usual() };
    let cases = [
        ("kurvor", &bent, 8, true), ("inga kurvor", &Told::eight(false), 8, false), ("MEL", &minimal, 7, true), ("FEL", &full, 7, false),
        ("grönt", &green, 8, false), ("ljust", &bright, 8, false), ("fel färgrymd", &odd, 8, false),
    ];
    let (with, _) = over(&cases.iter().map(|c| c.1.nal()).collect::<Vec<_>>());
    for (picture, (name, told, profile, used)) in with.iter().zip(cases) {
        let own = dolby::parse(&told.nal(), None).unwrap().dolby.unwrap();
        println!("{name}: längst från basen {:.4}, längst från grått {:.4} i PQ", own.distance().0, own.distance().1);
        assert_eq!(picture.format.colour.vision.unwrap().profile, profile, "{name}");
        assert_eq!(picture.dolby.is_some(), used, "{name}");
    }
    // Computed separately: the middle gets brighter, gray is gray, and black and white stay in place.
    let own = with[0].dolby.as_ref().unwrap();
    for n in 0..=20 {
        let y = 64.0 + 876.0 * f64::from(n) / 20.0;
        let s = y / 1024.0;
        let wanted = ((s * (1.06 - 0.06 * s)) * 1024.0 - 64.0) / 876.0;
        let shown = own.show([s, 0.5, 0.5]);
        // The numbers in the matrix are rounded to 8192ths.
        assert!(shown.iter().all(|v| (v - wanted.clamp(0.0, 1.0)).abs() < 0.002), "{n}: {shown:?} mot {wanted}");
    }
    // In eight bits it is the base picture that applies, and it is already right.
    assert_eq!(with[0].plain().format.colour.transfer, Transfer::Pq);
}

/// If the picture is not the HDR10 that the curves are made for it is shown as it is.
#[test]
fn bara_pa_hdr10() {
    for marks in ["range=limited:colorprim=9:transfer=18:colormatrix=9", "range=limited:colorprim=1:transfer=1:colormatrix=1", "range=limited"] {
        let told = Told { light: Some([0, 2000, 900]), ..Told::eight(true) };
        let pictures = play(&pack(&marked(marks, 2, colours(4), |_| told.nal()), &MKV));
        assert!(pictures.len() == 2 && pictures.iter().all(|p| p.dolby.is_none() && p.format.colour.vision.is_some()), "{marks}");
    }
}

/// Damaged metadata in the middle: then the base picture is shown, and the light of the scene stays.
#[test]
fn skadade_uppgifter_ger_basbilden() {
    let good = Told { light: Some([10, 2500, 1200]), ..Told::eight(true) }.nal();
    let mut next = random(5);
    let all: Vec<Vec<u8>> = (0..12).map(|n| match n {
        0 | 4 | 8 | 11 => good.clone(),
        // None at all, truncated, a wrong byte, and a wrong byte with the right checksum.
        1 => Vec::new(),
        2 | 5 => good[..10 + next(40)].to_vec(),
        _ => {
            let mut bad = good.clone();
            bad[4 + next(20)] ^= 0x15;
            if n % 2 == 0 { bad } else { resummed(&bad) }
        }
    }).collect();
    let (with, _) = over(&all);
    for (n, picture) in with.iter().enumerate() {
        match n {
            0 | 4 | 8 | 11 => assert!(picture.dolby.is_some(), "bild {n}"),
            // Right checksum: the curves may be used, but only close to the base.
            3 | 7 | 9 => assert!(picture.dolby.as_ref().is_none_or(|own| own.distance().0 < 0.2), "bild {n}"),
            _ => assert!(picture.dolby.is_none(), "bild {n}"),
        }
        assert!(n > 2 || picture.format.colour.vision.unwrap().brightest > 200, "bild {n}");
    }
    // Anything at all: never something that is far from the base.
    let (mut used, mut refused) = (0, 0);
    for _ in 0..20_000 {
        let mut nal = good.clone();
        for _ in 0..1 + next(4) {
            let at = 2 + next(nal.len() - 2);
            nal[at] = next(256) as u8;
        }
        let told = Follower::default().next(&resummed(&nal), true).and_then(|t| t.dolby);
        match told {
            Some(own) if own.over => {
                used += 1;
                let (far, tinted) = own.distance();
                assert!(far < 0.2 && tinted < 0.05);
                assert!(own.table().iter().flatten().all(|v| v.is_finite()));
            }
            // The numbers that tell profile 5 from the others are two. If both flip it is profile 5.
            Some(_) => {}
            None => refused += 1,
        }
    }
    println!("20000 skadade med rätt summa: {refused} gav basbilden, {used} var nära den");
    assert!(refused > 5000 && used > 1000);
}

/// Curves that point to an earlier picture, and the layers.
#[test]
fn uppgifter_som_bygger_pa_de_forra() {
    let first = dolby::parse(&Told::eight(true).nal(), None).unwrap();
    let again = Told { reuse: Some(0), ..Told::eight(true) }.nal();
    assert!(dolby::parse(&again, None).is_err());
    assert_eq!(dolby::parse(&again, Some(&first.bend)).unwrap(), first);
    assert!(dolby::parse(&Told { reuse: Some(3), ..Told::eight(true) }.nal(), Some(&first.bend)).is_err());
    let profile = |second| dolby::parse(&Told { second, ..Told::eight(true) }.nal(), None).unwrap().profile;
    assert_eq!([None, Some(MINIMAL), Some(FULL)].map(profile), [Profile::Eight, Profile::Minimal, Profile::Full]);
    // A layer with only one color in it is not empty.
    assert_eq!(profile(Some((0, [ONE, 5, 0]))), Profile::Full);
}

/// The light of the scene controls the tone curve on an ordinary screen, but never a screen for HDR.
#[test]
fn ljuset_i_scenen() {
    let light = |most: u64| Told { light: Some([0, most, most / 2]), ..Told::eight(false) }.nal();
    // 0 is not measured. 1500 is 14 cd/m², 2500 is 243, 3079 is 1000 and 4095 is 10,000.
    let (with, without) = over(&[light(0), light(1500), light(2500), light(3079), light(4095)]);
    let grey = to_pq(150.0);
    let old = Plan::new(&without[0].format.colours(), false).unwrap().show([grey; 3])[0];
    let mut shown = Vec::new();
    for picture in &with {
        let colour = picture.format.colours();
        shown.push(Plan::new(&colour, false).unwrap().show([grey; 3])[0]);
        println!("{:?}: 150 cd/m² visas som {:.3} (utan uppgifter {old:.3})", colour.vision, shown[shown.len() - 1]);
        assert!(Plan::new(&colour, true).is_none());
    }
    assert_eq!(shown[0], old);
    // If the scene fits on the screen no light changes: 150 of 203.
    let right = (150.0f64 / 203.0).powf(1.0 / 2.4);
    assert!((shown[1] - right).abs() < 1e-3);
    assert!(shown[1] >= shown[2] && shown[2] > shown[3] && shown[3] > shown[4], "{shown:?}");
    // If the file itself says what is brightest the metadata never goes above it.
    let mut colour = with[4].format.colours();
    colour.light = Some((1000, 200));
    let most = Plan::new(&colour, false).unwrap().show([grey; 3])[0];
    colour.vision = None;
    assert_eq!(most, Plan::new(&colour, false).unwrap().show([grey; 3])[0]);
}

/// The layer on top in NAL units of its own (type 63) and in a track of its own: the picture is the
/// base in both.
#[test]
fn lagret_ovanpa_stor_inte_bilden() {
    let told = Told { second: Some(FULL), light: Some([0, 3000, 1000]), ..Told::eight(true) }.nal();
    let safe = |n: usize, t: usize| colours(4)(n, t).map(|v| (64 + u32::from(v) * 876 / 1023) as u16);
    let plain = play(&pack(&marked(HDR10, 3, safe, |_| told.clone()), &MKV));
    // Another whole picture, in the wrapping, before the metadata.
    let layer = marked(HDR10, 3, |_, _| [512; 3], |_| Vec::new());
    let units: Vec<&[u8]> = split(&layer);
    let wrapped: Vec<u8> = units.iter().flat_map(|u| [&[0x7e, 1], *u, &[0, 0, 0, 1]].concat()).collect();
    let both = marked(HDR10, 3, safe, |_| [&wrapped[..], &told].concat());
    for (name, options) in [("mkv", &MKV[..]), ("ts", &["-f", "mpegts"]), ("mp4", &["-tag:v", "hvc1", "-movflags", "faststart", "-f", "mp4"])] {
        let pictures = play(&pack(&both, options));
        assert_eq!(pictures.len(), 3, "{name}");
        for (a, b) in pictures.iter().zip(&plain) {
            assert!(tiles(a) == tiles(b) && a.format.colour == b.format.colour && !a.damaged, "{name}");
        }
    }
}

/// The NAL units in a byte stream.
fn split(data: &[u8]) -> Vec<&[u8]> {
    let starts: Vec<usize> = (0..data.len() - 3).filter(|&n| data[n..].starts_with(&[0, 0, 1])).collect();
    let ends = starts.iter().skip(1).map(|&n| if data[n - 1] == 0 { n - 1 } else { n }).chain([data.len()]);
    starts.iter().zip(ends).map(|(&a, b)| &data[a + 3..b]).collect()
}

#[test]
fn trasiga_uppgifter() {
    let mut next = random(99);
    let (mut refused, mut fine) = (0, 0);
    for round in 0..20_000 {
        let mut nal = Told::random(&mut next).nal();
        for _ in 0..1 + next(4) {
            let at = next(nal.len());
            nal[at] = next(256) as u8;
        }
        if next(3) == 0 {
            nal.truncate(next(nal.len()));
        }
        // Every other one with the right checksum, so that the errors reach the parsing.
        if round % 2 == 0 && nal.len() > 10 {
            nal = resummed(&nal);
        }
        match dolby::parse(&nal, None).map(|r| r.dolby) {
            Ok(Some(own)) => {
                fine += 1;
                assert!(own.table().iter().flatten().all(|v| v.is_finite()));
                assert!(own.show([0.3, 0.6, 1.0]).iter().all(|v| (0.0..=1.0).contains(v)), "{own:?}");
            }
            _ => refused += 1,
        }
    }
    println!("20000 skadade uppgifter: {refused} avvisade, {fine} gick att räkna med");
    assert!(refused > 10_000 && fine > 100);
    // Without complete metadata the previous applies.
    let good = Told::usual().nal();
    let mut bad = good.clone();
    bad[20] ^= 0x10;
    let pictures = play(&pack(&stream(3, colours(6), |n| if n == 1 { bad.clone() } else { good.clone() }), &MKV));
    assert!(pictures.iter().all(|p| p.dolby.is_some()));
}

fn resummed(nal: &[u8]) -> Vec<u8> {
    let mut plain = Vec::new();
    for (n, &byte) in nal.iter().enumerate().skip(2) {
        // A three after two zeros is only there for the wrapping. If another one comes it is real.
        if !nal[2..=n].ends_with(&[0, 0, 3]) {
            plain.push(byte);
        }
    }
    plain[0] = 0x19;
    plain.truncate(plain.len().saturating_sub(5).max(1));
    let sum = plain[1..].iter().fold(u32::MAX, |sum, &byte| {
        (0..8).fold(sum ^ u32::from(byte) << 24, |c, _| if c >> 31 != 0 { c << 1 ^ 0x04c1_1db7 } else { c << 1 })
    });
    plain.extend(sum.to_be_bytes());
    plain.push(0x80);
    let mut out = vec![62 << 1, 1];
    for byte in plain {
        if byte <= 3 && out.ends_with(&[0, 0]) {
            out.push(3);
        }
        out.push(byte);
    }
    out
}

/// libplacebo converts profile 5 on a GPU. Requires a Vulkan that FFmpeg
/// can use: set LIBPLACEBO=1, and VK_DRIVER_FILES if it is to be in software.
#[test]
fn samma_farger_som_libplacebo() {
    if std::env::var("LIBPLACEBO").is_err() {
        return println!("LIBPLACEBO är inte satt: inget provat");
    }
    let mut next = random(12);
    let all: Vec<Told> = (0..12).map(|n| match n { 0 | 1 => Told::usual(), _ => Told::random(&mut next) }).collect();
    let data = stream(all.len(), colours(9), |n| all[n].nal());
    let file = Temp::with("dolby-placebo.hevc", &data);
    let filter = "libplacebo=format=gbrp16le:colorspace=gbr:color_primaries=bt2020:color_trc=smpte2084:range=pc:tonemapping=clip:gamut_mode=clip:peak_detect=0:dithering=none,format=rgb48le";
    let raw = ffmpeg(&["-init_hw_device", "vulkan", "-i", &file.0, "-vf", filter, "-f", "rawvideo"], &[]);
    let (w, h) = SIZE;
    assert_eq!(raw.len(), all.len() * w * h * 6);
    let pictures = play(&pack(&data, &MKV));
    for (n, (picture, facit)) in pictures.iter().zip(raw.chunks_exact(w * h * 6)).enumerate() {
        let own = picture.dolby.as_ref().unwrap();
        let mut far: Vec<f64> = tiles(picture).iter().enumerate().flat_map(|(tile, s)| {
            let at = ((tile / (w / TILE) * TILE + TILE / 2) * w + tile % (w / TILE) * TILE + TILE / 2) * 6;
            let shown = own.show(*s).map(from_pq);
            let right = [0, 2, 4].map(|c| from_pq(f64::from(u16::from_le_bytes([facit[at + c], facit[at + c + 1]])) / 65535.0));
            // In light: close to black a step in PQ is almost nothing.
            let top = right.into_iter().fold(0.1, f64::max);
            (0..3).map(move |c| (shown[c] - right[c]).abs() / top * 100.0)
        }).collect();
        far.sort_by(f64::total_cmp);
        println!("bild {n}: {} delar, felet i ljus är i mitten {:.3} %, 99 av 100 under {:.2} %, störst {:.2} %", all[n].curves.iter().map(|c| c.1.len()).sum::<usize>(), far[far.len() / 2], far[far.len() * 99 / 100], far[far.len() - 1]);
        // Exactly on the boundary between two parts they may choose differently.
        assert!(far[far.len() / 2] < 0.2 && far[far.len() * 95 / 100] < 1.0);
    }
}

/// All files in the folder PROVA_FILER: is the right profile recognized, and is the picture whole?
#[test]
fn riktiga_filer() {
    let Ok(folder) = std::env::var("PROVA_FILER") else { return println!("PROVA_FILER är inte satt: inget provat") };
    for path in std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().path()) {
        let name = path.file_name().unwrap().to_string_lossy().into_owned();
        let pictures = play(&pack_file(&path.to_string_lossy()));
        let own = pictures.iter().filter(|p| p.dolby.is_some()).count();
        let light: Vec<u16> = pictures.iter().filter_map(|p| p.format.colour.vision).map(|v| v.brightest).collect();
        println!("{name}: {} bilder, {own} med kurvor, ljus från {:?} till {:?}, {} skadade, {:?}", pictures.len(), light.iter().min(), light.iter().max(), pictures.iter().filter(|p| p.damaged).count(), pictures.first().map(|p| p.format.colour));
    }
}

/// With the header first in MP4, so that the file can be read straight through.
fn pack_file(path: &str) -> Vec<u8> {
    if path.ends_with(".ts") {
        return std::fs::read(path).unwrap();
    }
    let to = Temp::new("dolby-riktig.mp4");
    ffmpeg(&["-i", path, "-c", "copy", "-map", "0:v", "-movflags", "faststart", "-y", &to.0, "-t", "0", "-f", "null"], &[]);
    to.read()
}

/// All RPU files in the folder PROVA_RPU, as dovi_tool saves them: a start code before each.
#[test]
fn riktiga_uppgifter() {
    let Ok(folder) = std::env::var("PROVA_RPU") else { return println!("PROVA_RPU är inte satt: inget provat") };
    let mut all: Vec<_> = std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().path()).collect();
    all.sort();
    for path in all {
        let data = std::fs::read(&path).unwrap();
        let name = path.file_stem().unwrap().to_string_lossy().into_owned();
        let units = split(&data);
        for unit in units.iter().take(3) {
            match dolby::parse(&[&[0x7c, 1], *unit].concat(), None) {
                Ok(r) => {
                    let own = r.dolby.as_ref();
                    println!("{name} ({}): {:?}, scenen {:.0} cd/m², skärmen {:.0}, från basen och från grått {:.4?}", units.len(), r.profile, r.brightest.map_or(0.0, from_pq), own.and_then(|d| d.brightest).unwrap_or(0.0), own.map(|d| d.distance()));
                }
                Err(e) => println!("{name}: {e:?}"),
            }
            // Profile 8.4 has HLG as the base. This is how far from the curves our own conversion of it ends up.
            if name.contains("84") && let Some(own) = dolby::parse(&[&[0x7c, 1], *unit].concat(), None).ok().and_then(|r| r.dolby) {
                let hlg = Colour { matrix: Matrix::Bt2020, primaries: Primaries::Bt2020, transfer: Transfer::Hlg, ..Colour::default() };
                let plan = Plan::new(&hlg, true).unwrap();
                for grey in [0.1, 0.25, 0.5, 0.75, 0.9, 1.0] {
                    let theirs = own.show([(64.0 + 876.0 * grey) / 1024.0, 0.5, 0.5]);
                    println!("  grått {grey} i HLG: vi {:.1} cd/m², kurvorna {:.1?}", from_pq(plan.show([grey; 3])[0]), theirs.map(from_pq));
                }
            }
        }
    }
}
