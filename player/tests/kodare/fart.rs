//! How fast and how good it is. Not measured day to day.
//!
//!     KODARE_FILE=klipp.y4m KODARE_THREADS=4 cargo test --release --test kodare matning -- --ignored --nocapture
//!
//! KODARE_BITS is the target bitrate in kbit/s, otherwise KODARE_QUALITY applies.
//! KODARE_OUT is a file to write the stream to.
use crate::tools;
use dopeplayer::video::h264::Kind;
use dopeplayer::video::h264::encode::{Coded, Encoder, Rate, Settings};
use dopeplayer::video::prepare::{Preparer, Wish};
use dopeplayer::video::{Colour, Picture, Plane, Transfer, VideoFormat};
use std::sync::Arc;
use std::time::Instant;

fn number(name: &str) -> Option<f64> {
    std::env::var(name).ok().and_then(|v| v.parse().ok())
}

/// The time that the program's threads have computed, in seconds. It is disturbed less than
/// the clock by what else the computer is doing.
fn worked() -> f64 {
    let stat = std::fs::read_to_string("/proc/self/stat").unwrap_or_default();
    let fields: Vec<f64> = stat.rsplit(')').next().unwrap_or("").split_whitespace().map(|v| v.parse().unwrap_or(0.0)).collect();
    fields.get(11..13).map_or(0.0, |v| (v[0] + v[1]) / 100.0)
}

/// Reads a y4m file in 4:2:0 with eight bits.
fn read(path: &str) -> (VideoFormat, Vec<u8>) {
    let data = std::fs::read(path).unwrap();
    let end = data.iter().position(|&b| b == b'\n').unwrap();
    let mut format = VideoFormat::default();
    for word in std::str::from_utf8(&data[..end]).unwrap().split(' ') {
        match word.as_bytes()[0] {
            b'W' => format.width = word[1..].parse().unwrap(),
            b'H' => format.height = word[1..].parse().unwrap(),
            b'F' => {
                let (a, b) = word[1..].split_once(':').unwrap();
                format.rate = (a.parse().unwrap(), b.parse().unwrap());
            }
            _ => {}
        }
    }
    let size = format.width * format.height * 3 / 2;
    let raw = data[end + 1..].chunks_exact(size + 6).flat_map(|c| &c[6..]).copied().collect();
    (format, raw)
}

#[test]
#[ignore = "mätning: läser KODARE_FILE"]
fn matning() {
    let (format, raw) = read(&std::env::var("KODARE_FILE").expect("KODARE_FILE ska peka på en y4m-fil"));
    let pictures = tools::pictures(format, &raw);
    let mut settings = Settings::new(&format);
    settings.threads = number("KODARE_THREADS").unwrap_or(4.0) as usize;
    settings.adapt = number("KODARE_ADAPT").unwrap_or(1.0) as f32;
    settings.segment = (number("KODARE_SEGMENT").unwrap_or(2.0) * 90_000.0) as u64;
    settings.b_pictures = number("KODARE_B").unwrap_or(0.0) as usize;
    settings.rate_control = match number("KODARE_BITS") {
        Some(bits) => Rate::Target { average: (bits * 1000.0) as u32, most: (bits * 1250.0) as u32, buffer: (bits * 1250.0) as u32 },
        None => Rate::Quality(number("KODARE_QUALITY").unwrap_or(23.0) as f32),
    };
    let (mut best, mut work) = (f64::MAX, f64::MAX);
    for _ in 0..number("KODARE_ROUNDS").unwrap_or(1.0) as usize {
        let mut encoder = Encoder::new(settings.clone());
        let (started, before) = (Instant::now(), worked());
        for picture in &pictures {
            encoder.push(picture, false);
            while encoder.next_coded().is_some() {}
        }
        encoder.finish();
        best = best.min(started.elapsed().as_secs_f64());
        work = work.min(worked() - before);
    }
    let (coded, seen) = tools::encode(&settings, &pictures);
    if std::env::var("KODARE_CHECK").is_ok() {
        tools::check(&coded, &seen, "mätningen");
    }
    let stream = tools::stream(&coded);
    if let Ok(path) = std::env::var("KODARE_OUT") {
        std::fs::write(path, &stream).unwrap();
    }
    if let Rate::Target { most, buffer, .. } = settings.rate_control {
        println!("bufferten som minst: {:.0} %", 100.0 * tools::least(&coded, most, buffer) / f64::from(buffer));
        for (n, part) in coded.chunks(format.rate.0.div_ceil(2 * format.rate.1) as usize).enumerate() {
            let bits = part.iter().map(|c| 8 * c.annexb().len()).sum::<usize>();
            let qps: Vec<_> = part.iter().step_by(4).map(|c| format!("{:?}{:.0}", c.kind, c.qp)).collect();
            println!("  {:4.1} s: {:6} kbit, {}", n as f64 / 2.0, bits / 1000, qps.join(" "));
        }
    }
    for kind in [Kind::I, Kind::P, Kind::B] {
        let own: Vec<_> = coded.iter().filter(|c| c.kind == kind).collect();
        if !own.is_empty() {
            let mean = |f: &dyn Fn(&Coded) -> f64| own.iter().map(|c| f(c)).sum::<f64>() / own.len() as f64;
            println!("{kind:?}: {} bilder, {:.1} kbit, QP {:.1}", own.len(), mean(&|c| c.annexb().len() as f64 / 125.0), mean(&|c| c.qp.into()));
        }
    }
    let seconds = pictures.len() as f64 * f64::from(format.rate.1) / f64::from(format.rate.0);
    let mean = coded.iter().map(|c| f64::from(c.qp)).sum::<f64>() / coded.len() as f64;
    let [y, u, v] = [0, 1, 2].map(|n| tools::psnr(&pictures, &seen, n));
    println!(
        "{:.0} kbit/s, PSNR {y:.2} {u:.2} {v:.2} dB, QP {mean:.1}, {:.1} bilder/s på {} trådar, {:.1} ms räknetid per bild",
        stream.len() as f64 * 8.0 / seconds / 1000.0,
        pictures.len() as f64 / best,
        settings.threads,
        1000.0 * work / pictures.len() as f64
    );
}

/// How long it takes to prepare pictures, on KODARE_THREADS threads.
#[test]
#[ignore = "mätning"]
fn forberedelse() {
    let threads = number("KODARE_THREADS").unwrap_or(4.0) as usize;
    let small = |width, height| Wish { width, height, threads, ..Wish::default() };
    let hdr = Colour { transfer: Transfer::Pq, ..Colour::default() };
    for (what, (w, h), depth, colour, progressive, wish) in [
        ("1080p till 720p", (1920, 1080), 8, Colour::default(), true, small(1280, 720)),
        ("1080p till 480p", (1920, 1080), 8, Colour::default(), true, small(854, 480)),
        ("1080i till 1080p50", (1920, 1080), 8, Colour::default(), false, small(1920, 1080)),
        ("1080p HDR till SDR", (1920, 1080), 10, hdr, true, small(1920, 1080)),
        ("2160p HDR till 1080p SDR", (3840, 2160), 10, hdr, true, small(1920, 1080)),
    ] {
        let format = VideoFormat { width: w, height: h, depth: (depth, depth), colour, progressive, ..VideoFormat::default() };
        let plane = |w: usize, h: usize| Plane { data: (0..w * h).map(|n| ((n * 7 + n / w * 3) % 200 + 20) as u16 * if depth == 10 { 4 } else { 1 }).collect::<Vec<u16>>(), stride: w };
        let planes = [plane(w, h), plane(w / 2, h / 2), plane(w / 2, h / 2)];
        let pixels = if depth == 8 { planes.map(|p| Plane { data: p.data.iter().map(|&v| v as u8).collect(), stride: p.stride }).into() } else { planes.into() };
        let one = Picture { format, pixels, progressive, pts: None, ..tools::pictures(VideoFormat { width: 2, height: 2, ..format }, &[0; 6]).remove(0) };
        let mut preparer = Preparer::new(&format, wish);
        let (started, before, mut count) = (Instant::now(), worked(), 0);
        for _ in 0..20 {
            preparer.push(&Arc::new(one.clone()));
            count += std::iter::from_fn(|| preparer.next_picture(None)).count();
        }
        let each = |time: f64| 1000.0 * time / count as f64;
        println!("{what}: {:.1} ms per ny bild, {:.1} ms räknetid", each(started.elapsed().as_secs_f64()), each(worked() - before));
    }
}
