//! Dolby Vision profil 5: uppgifterna som FFmpeg läser dem, färgerna som de var
//! från början, och samma bild ur alla behållare.
#[path = "../common/mod.rs"]
#[allow(dead_code)]
mod files;
#[path = "../common/dolby.rs"]
mod rpu;
use files::{Temp, ffmpeg};
use dopeplayer::demux::{Codec, Demuxer, auto::Auto, keys::Keys};
use dopeplayer::video::dolby::{self, Dolby, Piece};
use dopeplayer::video::light::{from_pq, to_pq};
use dopeplayer::video::{Decoder, Matrix, Picture, Primaries, Samples, Transfer};
use rpu::{ONE, Told};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

const SIZE: (usize, usize) = (320, 192);
/// Så stora rutor har en färg var, så att färgens lägre upplösning inte stör.
const TILE: usize = 16;

fn random(mut seed: u64) -> impl FnMut(usize) -> usize {
    move |limit| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed % limit.max(1) as u64) as usize
    }
}

/// En förlustfri ström med rutor i `colour(bild, ruta)`, och `told` efter varje bild.
fn stream(count: usize, colour: impl Fn(usize, usize) -> [u16; 3], told: impl Fn(usize) -> Vec<u8>) -> Vec<u8> {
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
        &["-f", "rawvideo", "-pix_fmt", "yuv420p10le", "-color_range", "pc", "-s", &size, "-r", "25", "-i", "-", "-c:v", "libx265",
          "-x265-params", "lossless=1:bframes=0:log-level=none:range=full:aud=1:slices=1", "-f", "hevc"],
        &raw,
    );
    // Uppgifterna ligger sist i varje bild, före nästa avgränsare.
    let mut out = Vec::new();
    let starts: Vec<usize> = (0..plain.len() - 5).filter(|&n| plain[n..].starts_with(&[0, 0, 0, 1]) && plain[n + 4] >> 1 == 35).chain([plain.len()]).collect();
    assert_eq!(starts.len(), count + 1);
    for (n, part) in starts.windows(2).enumerate() {
        out.extend(&plain[part[0]..part[1]]);
        out.extend([0, 0, 0, 1]);
        out.extend(told(n));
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

/// Rutornas värden i mitten, i delar av 1024.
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

/// Från färg till bildens värden, åt andra hållet mot spelaren. Skriven för sig
/// med talen för IPT (Ebner och Fairchild) och två procents blandning.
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
    // Först utan avrundning. Sedan ska strömmen ha precis de avrundade värdena.
    let worst = wanted.iter().flat_map(|w| {
        let shown = own.show(made(*w));
        (0..3).map(move |n| (shown[n] - w[n]).abs())
    }).fold(0.0, f64::max);
    println!("240 färger fram och tillbaka: störst fel {:.2} av 1023 i PQ", worst * 1023.0);
    assert!(worst * 1023.0 < 0.5);
    assert!(tiles(&pictures[0]).iter().zip(&codes).all(|(s, c)| s.map(|v| v * 1024.0) == *c));
    // Den som inte räknar om själv får en vanlig HDR10-bild, inte en lila.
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

/// Alla tal i uppgifterna, som ffprobe skriver dem.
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
        let ours = dolby::parse(&told.nal()).unwrap().unwrap();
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
        // FFmpeg skriver bara de tal som finns, och våra som saknas är noll.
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
    let right: Vec<Dolby> = all.iter().map(|t| dolby::parse(&t.nal()).unwrap().unwrap()).collect();
    for (name, options) in [("ts", &["-f", "mpegts"][..]), ("mkv", &["-f", "matroska"]), ("mp4", &["-tag:v", "hvc1", "-movflags", "faststart", "-f", "mp4"]),
        ("mp4 i delar", &["-movflags", "frag_keyframe+empty_moov", "-f", "mp4"])] {
        let mut data = pack(&data, options);
        let names: &[Option<&[u8; 4]>] = if name.starts_with("mp4") { &[None, Some(b"dvh1"), Some(b"dvhe")] } else { &[None] };
        for tag in names {
            // Så märks de som bara går att visa som Dolby Vision.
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

/// De andra profilerna har en vanlig bild i botten, som visas som den är.
#[test]
fn andra_profiler_ror_inte_bilden() {
    let mut other = Told::usual();
    other.five = false;
    assert_eq!(dolby::parse(&other.nal()), Ok(None));
    let pictures = play(&pack(&stream(2, colours(4), |_| other.nal()), &MKV));
    assert_eq!(pictures.len(), 2);
    assert!(pictures.iter().all(|p| p.dolby.is_none() && p.format.colour.matrix != Matrix::Ipt));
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
        // Varannan med rätt summa, så att felen når tolkningen.
        if round % 2 == 0 && nal.len() > 10 {
            nal = resummed(&nal);
        }
        match dolby::parse(&nal) {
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
    // Utan hela uppgifter gäller de förra.
    let good = Told::usual().nal();
    let mut bad = good.clone();
    bad[20] ^= 0x10;
    let pictures = play(&pack(&stream(3, colours(6), |n| if n == 1 { bad.clone() } else { good.clone() }), &MKV));
    assert!(pictures.iter().all(|p| p.dolby.is_some()));
}

fn resummed(nal: &[u8]) -> Vec<u8> {
    let mut plain = Vec::new();
    for &byte in &nal[2..] {
        if !(byte == 3 && plain.ends_with(&[0, 0])) {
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

/// libplacebo räknar om profil 5 på ett grafikkort. Kräver en Vulkan som FFmpeg
/// kan använda: sätt LIBPLACEBO=1, och VK_DRIVER_FILES om den ska vara i programvara.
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
            // I ljus: nära svart är ett steg i PQ nästan ingenting.
            let top = right.into_iter().fold(0.1, f64::max);
            (0..3).map(move |c| (shown[c] - right[c]).abs() / top * 100.0)
        }).collect();
        far.sort_by(f64::total_cmp);
        println!("bild {n}: {} delar, felet i ljus är i mitten {:.3} %, 99 av 100 under {:.2} %, störst {:.2} %", all[n].curves.iter().map(|c| c.1.len()).sum::<usize>(), far[far.len() / 2], far[far.len() * 99 / 100], far[far.len() - 1]);
        // Precis på gränsen mellan två delar kan de välja olika.
        assert!(far[far.len() / 2] < 0.2 && far[far.len() * 95 / 100] < 1.0);
    }
}

/// Alla filer i mappen PROVA_FILER: känns rätt profil igen, och är bilden hel?
#[test]
fn riktiga_filer() {
    let Ok(folder) = std::env::var("PROVA_FILER") else { return println!("PROVA_FILER är inte satt: inget provat") };
    for path in std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().path()) {
        let name = path.file_name().unwrap().to_string_lossy().into_owned();
        let pictures = play(&pack_file(&path.to_string_lossy()));
        let own = pictures.iter().filter(|p| p.dolby.is_some()).count();
        println!("{name}: {} bilder, {own} i profil 5, {} skadade, {:?}", pictures.len(), pictures.iter().filter(|p| p.damaged).count(), pictures.first().map(|p| p.format.colour));
    }
}

/// Med huvudet först i MP4, så att filen går att läsa rakt fram.
fn pack_file(path: &str) -> Vec<u8> {
    if path.ends_with(".ts") {
        return std::fs::read(path).unwrap();
    }
    let to = Temp::new("dolby-riktig.mp4");
    ffmpeg(&["-i", path, "-c", "copy", "-map", "0", "-movflags", "faststart", "-y", &to.0, "-t", "0", "-f", "null"], &[]);
    to.read()
}
