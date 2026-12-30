//! The coarse picture on a computer that barely keeps up: the deblocking filter (and SAO in HEVC) is
//! skipped in pictures that no others build on. Everything else must be identical pixel for pixel.
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto, keys::Keys};
use dopeplayer::video::spare::{Spare, Use};
use dopeplayer::video::{Decoder, Picture, Samples};
use std::collections::HashMap;
use std::sync::Arc;
use std::time::Instant;

mod common;
use common::ffmpeg;

struct Film {
    codec: Codec,
    private: Vec<u8>,
    packets: Vec<Packet>,
    /// The times of pictures that no others build on, as the packets say.
    alone: HashMap<u64, bool>,
}

impl Film {
    fn new(data: &[u8]) -> Self {
        let mut demuxer = Auto::new(None, Keys::default());
        demuxer.push(data);
        demuxer.finish();
        let track = demuxer.tracks().iter().find(|t| Decoder::can_play(t.codec)).expect("ingen bild").clone();
        let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == track.id).collect();
        let mut spare = Spare::default();
        let alone = packets.iter().filter_map(|p| Some((p.pts?, spare.look(track.codec, &track.private, &p.data) == Use::Alone))).collect();
        Self { codec: track.codec, private: track.private.to_vec(), packets, alone }
    }

    /// The pictures, and how many became coarse. `coarse` is told which packet is next.
    fn pictures(&self, threads: usize, coarse: impl Fn(usize) -> bool) -> (Vec<Arc<Picture>>, u64) {
        let mut all = Vec::new();
        let mut decoder = Decoder::with_threads(self.codec, &self.private, threads).unwrap();
        for (n, packet) in self.packets.iter().enumerate() {
            decoder.set_coarse(coarse(n));
            decoder.push(packet);
            while let Some(picture) = decoder.next_picture(false) {
                all.push(picture);
            }
        }
        decoder.finish();
        while let Some(picture) = decoder.next_picture(true) {
            all.push(picture);
        }
        (all, decoder.coarsened())
    }
}

/// The sum of squared errors in a plane, the number of pixels and the largest error.
fn error(a: &Picture, b: &Picture, plane: usize) -> (f64, usize, i32) {
    let (w, h) = a.format.plane(plane);
    let (a, b) = (a.plane(plane), b.plane(plane));
    let (mut sum, mut worst) = (0u64, 0);
    for y in 0..h {
        let mut add = |d: i32| {
            sum += (d * d) as u64;
            worst = worst.max(d.abs());
        };
        match (&a.samples, &b.samples) {
            (Samples::U8(p), Samples::U8(q)) => p[y * a.stride..][..w].iter().zip(&q[y * b.stride..][..w]).for_each(|(p, q)| add(i32::from(*p) - i32::from(*q))),
            (Samples::U16(p), Samples::U16(q)) => p[y * a.stride..][..w].iter().zip(&q[y * b.stride..][..w]).for_each(|(p, q)| add(i32::from(*p) - i32::from(*q))),
            _ => panic!("olika sorters punkter"),
        }
    }
    (sum as f64, w * h, worst)
}

fn same(a: &Picture, b: &Picture) -> bool {
    (0..3).all(|plane| error(a, b, plane).0 == 0.0)
}

const X264: [&str; 4] = ["-c:v", "libx264", "-preset", "medium"];

/// A film that moves, with a little noise and a low bitrate so that the filters have work to do.
fn film(size: &str, pixels: &str, codec: &[&str]) -> Film {
    let source = format!("mandelbrot=size={size}:rate=25:maxiter=80:end_scale=0.05,noise=alls=4:allf=t,format={pixels}");
    Film::new(&ffmpeg(&[&["-f", "lavfi", "-i", &source, "-frames:v", "60"], codec, &["-b:v", "500k", "-f", "mpegts"]].concat(), &[]))
}

fn films() -> Vec<(&'static str, Film)> {
    let x265 = |more: &'static str| vec!["-c:v", "libx265", "-preset", "medium", "-x265-params", more];
    vec![
        ("H.264", film("640x360", "yuv420p", &X264)),
        ("H.264, CAVLC och skivor", film("640x360", "yuv420p", &[&X264[..], &["-x264-params", "cabac=0:slices=3"]].concat())),
        ("H.264 4:2:2 tio bitar", film("640x360", "yuv422p10le", &X264)),
        ("H.264 MBAFF", film("640x352", "yuv420p", &[&X264[..], &["-flags", "+ildct+ilme"]].concat())),
        ("HEVC", film("640x360", "yuv420p", &x265("log-level=none"))),
        // The checksum applies to the filtered picture, and must not turn the coarse one into a damaged one.
        ("HEVC tio bitar, med summor", film("640x360", "yuv420p10le", &x265("log-level=none:hash=1:slices=2"))),
        // With temporal layers only the topmost is needed by no one.
        ("HEVC med lager", film("640x360", "yuv420p", &x265("log-level=none:temporal-layers=1"))),
    ]
}

#[test]
fn bara_bilder_som_inga_andra_bygger_pa_blir_grovre() {
    for (name, film) in films() {
        let (exact, count) = film.pictures(1, |_| false);
        assert_eq!((exact.len(), count), (60, 0), "{name}");
        for threads in [1, 4] {
            let (coarse, count) = film.pictures(threads, |_| true);
            assert_eq!(coarse.len(), exact.len(), "{name}");
            let mut changed = 0;
            for (a, b) in exact.iter().zip(&coarse) {
                assert_eq!(a.pts, b.pts, "{name}");
                assert!(!b.damaged, "{name}");
                let same = same(a, b);
                changed += u64::from(!same);
                assert!(same || film.alone[&b.pts.unwrap()], "{name}, {threads} trådar: en bild som andra bygger på ändrades");
            }
            println!("{name}: {count} grövre av {}, {changed} ändrades", exact.len());
            assert!(count > 10 && changed > 10 && changed <= count, "{name}: {changed} av {count}");
        }
    }
}

#[test]
fn det_gar_att_byta_mitt_i() {
    for (name, film) in films() {
        let (exact, _) = film.pictures(1, |_| false);
        let part = |n: usize| (20..40).contains(&n);
        let (mixed, count) = film.pictures(4, part);
        assert!(count > 3, "{name}: {count}");
        for (a, b) in exact.iter().zip(&mixed) {
            // A packet can be parsed only when the next one arrives.
            let near = film.packets.iter().position(|p| p.pts == b.pts).is_some_and(|n| part(n) || part(n + 1));
            assert!(same(a, b) || near && film.alone[&b.pts.unwrap()], "{name}: en bild utanför ändrades");
        }
    }
}

#[test]
fn skadade_strommar_ger_lika_manga_bilder() {
    for (name, mut film) in films() {
        for seed in 1..6usize {
            let whole = film.packets.clone();
            for (n, packet) in film.packets.iter_mut().enumerate().skip(3).step_by(4) {
                let at = (n * 7919 * seed) % packet.data.len();
                if (n + seed) % 3 == 0 { packet.data.truncate(at) } else { packet.data[at] ^= 0x55 }
            }
            let (exact, _) = film.pictures(4, |_| false);
            let (coarse, _) = film.pictures(4, |n| n % 20 > 5);
            assert_eq!(exact.len(), coarse.len(), "{name}, {seed}");
            film.packets = whole;
        }
    }
}

/// What the filter costs, on one thread, and how large the error gets:
///
///     GROV_FILM=film.ts cargo test --release --test grov -- --ignored --nocapture
#[test]
#[ignore = "mätning"]
fn vad_filtret_kostar() {
    let path = std::env::var("GROV_FILM").unwrap();
    let mut film = Film::new(&std::fs::read(&path).unwrap());
    film.packets.truncate(500);
    let alone = film.packets.iter().filter(|p| p.pts.is_some_and(|t| film.alone[&t])).count();
    println!("{path}: {} paket, {alone} som inga andra bygger på", film.packets.len());
    // The shortest time of each packet over many rounds: then what else the computer does is not visible.
    let mut best = [vec![f64::MAX; film.packets.len()], vec![f64::MAX; film.packets.len()]];
    let mut count = [0; 2];
    for _ in 0..12 {
        for coarse in [false, true] {
            let mut decoder = Decoder::with_threads(film.codec, &film.private, 1).unwrap();
            decoder.set_coarse(coarse);
            for (packet, best) in film.packets.iter().zip(&mut best[usize::from(coarse)]) {
                let start = Instant::now();
                decoder.push(packet);
                while decoder.next_picture(false).is_some() {}
                *best = best.min(start.elapsed().as_secs_f64());
            }
            count[usize::from(coarse)] = decoder.coarsened();
        }
    }
    let best = best.map(|all| all.iter().sum::<f64>());
    let ms = best.map(|t| t * 1e3 / film.packets.len() as f64);
    println!("  {:.3} ms per bild, grövre {:.3} ms: {:.1} % mindre, {} bilder eller fält", ms[0], ms[1], (1.0 - ms[1] / ms[0]) * 100.0, count[1]);
    if std::env::var_os("GROV_FEL").is_none() {
        return;
    }
    film.packets.truncate(150);
    let (exact, _) = film.pictures(1, |_| false);
    let (coarse, _) = film.pictures(1, |_| true);
    let (mut noise, mut worst) = ([Vec::new(), Vec::new()], 0);
    for (a, b) in exact.iter().zip(&coarse) {
        if film.alone.get(&b.pts.unwrap_or(0)) != Some(&true) {
            assert!(same(a, b));
            continue;
        }
        let top = f64::from((1u32 << a.format.depth.0) - 1);
        let psnr = |(sum, count, _): (f64, usize, i32)| 10.0 * (top * top * count as f64 / sum.max(1e-9)).log10();
        let luma = error(a, b, 0);
        worst = worst.max(luma.2);
        noise[0].push(psnr(luma));
        noise[1].push(psnr(error(a, b, 1)));
    }
    for (name, list) in ["ljus", "färg"].iter().zip(&mut noise) {
        list.sort_by(f64::total_cmp);
        println!("  PSNR {name} mot den filtrerade: sämst {:.1} dB, mitten {:.1} dB, bäst {:.1} dB", list[0], list[list.len() / 2], list[list.len() - 1]);
    }
    println!("  största felet i en punkt, ljus: {worst}");
}
