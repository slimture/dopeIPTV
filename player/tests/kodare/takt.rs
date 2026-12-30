//! The bitrate: the buffer in the receiver never runs empty, the average bitrate is kept, and
//! the parts start when they should.
use crate::tools::{check, encode, least, pictures, source};
use dopeplayer::video::h264::encode::{Coded, Rate, Settings};
use dopeplayer::video::{Picture, VideoFormat};

const SIZE: (usize, usize) = (640, 360);

/// Several sources one after the other, with times that continue.
fn joined(parts: Vec<Vec<Picture>>) -> Vec<Picture> {
    let step = |f: &VideoFormat| 90_000 * u64::from(f.rate.1) / u64::from(f.rate.0);
    parts.into_iter().flatten().enumerate().map(|(n, p)| Picture { pts: Some(90_000 + n as u64 * step(&p.format)), ..p }).collect()
}

fn average(coded: &[Coded]) -> f64 {
    let time: u64 = coded.iter().map(|c| c.duration).sum();
    coded.iter().map(|c| 8 * c.annexb().len()).sum::<usize>() as f64 * 90_000.0 / time as f64
}

/// The worst case: from still picture to noise and back, with hard cuts.
#[test]
fn bufferten_blir_aldrig_tom() {
    let still = vec![source("testsrc2", SIZE, 25, 1).remove(0); 30];
    let all = joined(vec![still.clone(), source("mandelbrot", SIZE, 25, 40), source("nullsrc", SIZE, 25, 2), noise(40), still, source("testsrc2", SIZE, 25, 40)]);
    for (bits, share, b_pictures) in [(300_000, 1.0, 0), (1_500_000, 0.5, 0), (6_000_000, 2.0, 0), (300_000, 1.0, 2), (1_500_000, 0.5, 1)] {
        let buffer = (f64::from(bits) * share) as u32;
        let rate = Rate::Target { average: bits, most: bits / 4 * 5, buffer };
        let (coded, seen) = encode(&Settings { rate_control: rate, b_pictures, ..Settings::new(&all[0].format) }, &all);
        let low = least(&coded, bits / 4 * 5, buffer);
        assert!(low >= 0.0, "{bits}, {b_pictures} B-bilder: bufferten saknar {:.0} bitar", -low);
        if bits == 1_500_000 {
            check(&coded, &seen, "klipp och brus");
        }
    }
}

/// Noise in every pixel: more than any bitrate is enough for.
fn noise(count: usize) -> Vec<Picture> {
    let format = VideoFormat { width: SIZE.0, height: SIZE.1, ..VideoFormat::default() };
    let mut seed = 1u32;
    let raw: Vec<u8> = (0..count * SIZE.0 * SIZE.1 * 3 / 2)
        .map(|_| {
            seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
            (seed >> 24) as u8
        })
        .collect();
    pictures(format, &raw)
}

#[test]
// It does not reach higher than this: at QP 14 1.8 Mbit/s is enough for these pictures.
fn medeltakten_halls() {
    let all = joined(vec![source("mandelbrot", SIZE, 25, 125), source("testsrc2", SIZE, 25, 125)]);
    for (bits, b_pictures) in [(400_000, 0), (1_000_000, 0), (1_500_000, 0), (400_000, 2), (1_500_000, 2)] {
        let rate = Rate::Target { average: bits, most: bits / 4 * 5, buffer: bits };
        let (coded, _) = encode(&Settings { rate_control: rate, b_pictures, ..Settings::new(&all[0].format) }, &all);
        let part = average(&coded) / f64::from(bits);
        assert!((0.9..1.1).contains(&part), "{bits}, {b_pictures} B-bilder: {part:.2} av målet");
    }
}

/// The first picture in each part stands on its own, and the parts are equally long.
#[test]
fn delarna_borjar_i_tid() {
    for (rate, wanted) in [((25, 1), 50), ((50, 1), 100), ((24_000, 1001), 48), ((60_000, 1001), 120)] {
        let format = VideoFormat { width: 64, height: 48, rate, ..VideoFormat::default() };
        let all = pictures(format, &vec![90; 64 * 48 * 3 / 2 * (3 * wanted + 5)]);
        let b_pictures = usize::from(rate.1 != 1);
        let (coded, seen) = encode(&Settings { b_pictures, ..Settings::new(&format) }, &all);
        let keys: Vec<usize> = coded.iter().enumerate().filter(|(_, c)| c.keyframe).map(|(n, _)| n).collect();
        assert!(coded.windows(2).all(|c| c[0].dts < c[1].dts));
        // With 23.976 pictures two seconds is 47.95 pictures: the parts are the
        // pictures that are closest after even two seconds.
        assert_eq!(keys, [0, wanted, 2 * wanted, 3 * wanted], "{rate:?}");
        assert!(coded.iter().filter(|c| c.keyframe).all(|c| c.nals.len() == 4));
        check(&coded, &seen, &format!("{rate:?}"));
    }
}
