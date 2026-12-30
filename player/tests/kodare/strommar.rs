//! Streams of all kinds, decoded by our decoder and by FFmpeg.
use crate::tools::{check, encode, run, source, stream};
use dopeplayer::video::h264::Kind;
use dopeplayer::video::h264::encode::{Encoder, Profile, Rate, Settings};
use dopeplayer::video::{Colour, Matrix, Picture, Plane, VideoFormat};

#[test]
fn varje_kvalitet_och_profil() {
    let pictures = source("testsrc2", (320, 240), 25, 12);
    for quality in [12.0, 20.0, 28.0, 36.0, 51.0] {
        for profile in [Profile::Main, Profile::High] {
            for b_pictures in 0..3 {
                let settings = Settings { profile, rate_control: Rate::Quality(quality), threads: 3, b_pictures, ..Settings::new(&pictures[0].format) };
                let (coded, seen) = encode(&settings, &pictures);
                assert_eq!(coded.iter().any(|c| c.kind == Kind::B), b_pictures > 0);
                check(&coded, &seen, &format!("{profile:?}, kvalitet {quality}, {b_pictures} B-bilder"));
            }
        }
    }
}

/// Sides that are not whole macroblocks are cropped, and small pictures work too.
#[test]
fn alla_storlekar() {
    for size in [(16, 16), (18, 34), (2, 2), (130, 66), (334, 190), (48, 512)] {
        let pictures = source("testsrc", size, 25, 6);
        for b_pictures in [0, 2] {
            let (coded, seen) = encode(&Settings { threads: 5, b_pictures, ..Settings::new(&pictures[0].format) }, &pictures);
            assert_eq!(seen[0][0].len(), size.0 * size.1);
            check(&coded, &seen, &format!("{size:?}, {b_pictures} B-bilder"));
        }
    }
}

/// However many the threads are, the bytes are the same.
#[test]
fn tradarna_syns_inte() {
    let pictures = source("mandelbrot", (640, 368), 25, 10);
    let streams = [1, 2, 7, 32].map(|threads| {
        let rate_control = Rate::Target { average: 800_000, most: 1_000_000, buffer: 1_000_000 };
        stream(&encode(&Settings { threads, rate_control, b_pictures: 1, ..Settings::new(&pictures[0].format) }, &pictures).0)
    });
    assert!(streams.iter().all(|s| *s == streams[0]));
}

/// Fast in all directions, further than the search reaches, and far outside the edges.
#[test]
fn stora_rorelser() {
    let still = source("mandelbrot", (320, 240), 25, 1).remove(0);
    let (data, _) = still.bytes(0);
    let pictures: Vec<_> = (0..16usize)
        .map(|n| {
            let (dx, dy) = ([0, 90, 7, 200][n % 4], [0, 3, 130, 60][n / 4]);
            let moved = |w: usize, h: usize, by: usize| Plane {
                data: (0..w * h).map(|at| data[((at / w * by + dy) % 240) * 320 + (at % w * by + dx) % 320]).collect(),
                stride: w,
            };
            Picture { pixels: [moved(320, 240, 1), moved(160, 120, 2), moved(160, 120, 2)].into(), pts: Some(n as u64 * 3600), ..still.clone() }
        })
        .collect();
    for (quality, b_pictures) in [(14.0, 0), (30.0, 0), (14.0, 1), (30.0, 3)] {
        let (coded, seen) = encode(&Settings { rate_control: Rate::Quality(quality), b_pictures, ..Settings::new(&still.format) }, &pictures);
        check(&coded, &seen, &format!("rörelser, kvalitet {quality}, {b_pictures} B-bilder"));
    }
}

/// What is before the pictures says what is true, in FFmpeg's words. In a raw
/// H.264 stream it counts fields per second, also from x264.
#[test]
fn format_och_farger() {
    let mut pictures = source("testsrc", (720, 576), 25, 3);
    for (aspect, colour, rate, wanted) in [
        ((16, 9), Colour::default(), (25, 1), ["64:45", "16:9", "bt470bg", "50/1", "tv"]),
        ((0, 0), Colour { matrix: Matrix::Bt709, full_range: true, ..Colour::default() }, (30_000, 1001), ["1:1", "5:4", "bt709", "60000/1001", "pc"]),
        ((4, 3), Colour { matrix: Matrix::Bt2020, ..Colour::default() }, (60, 1), ["16:15", "4:3", "bt2020nc", "120/1", "tv"]),
    ] {
        pictures.iter_mut().for_each(|p| p.format = VideoFormat { aspect, colour, rate, ..p.format });
        let settings = Settings::new(&pictures[0].format);
        let (coded, _) = encode(&settings, &pictures);
        let fields = "stream=sample_aspect_ratio,display_aspect_ratio,color_space,r_frame_rate,color_range,profile,has_b_frames";
        let said = run("ffprobe", &["-v", "error", "-f", "h264", "-show_entries", fields, "-of", "default=nk=1:nw=1", "-"], &stream(&coded));
        let said = String::from_utf8(said).unwrap();
        for word in wanted.into_iter().chain(["High", "0"]) {
            assert!(said.lines().any(|line| line == word), "{word} saknas i {said:?}");
        }
        let encoder = Encoder::new(settings);
        assert_eq!(encoder.codec(), format!("avc1.6400{:02X}", encoder.sps()[3]));
        let avcc = encoder.avcc();
        assert_eq!((avcc[..6].to_vec(), &avcc[8..8 + encoder.sps().len()]), (vec![1, 100, 0, encoder.sps()[3], 0xff, 0xe1], encoder.sps()));
    }
}

/// The time starts over, or jumps far: the stream can take it, and a new part
/// starts.
#[test]
fn hopp_i_tiden() {
    let mut pictures = source("testsrc", (64, 64), 25, 9);
    for (n, time) in [500_000u64, 503_600, 507_200, 1_000, 4_600, 8_200, 9_000_000, 9_003_600, 9_007_200].into_iter().enumerate() {
        pictures[n].pts = Some(time);
    }
    let times: Vec<_> = pictures.iter().map(|p| p.pts.unwrap() as i64).collect();
    for b_pictures in [0, 1] {
        let (coded, _) = encode(&Settings { b_pictures, ..Settings::new(&pictures[0].format) }, &pictures);
        let keys: Vec<i64> = coded.iter().filter(|c| c.keyframe).map(|c| c.pts).collect();
        assert_eq!(keys, [500_000, 1_000, 9_000_000]);
        assert!(coded.iter().all(|c| c.dts <= c.pts));
        // Everything before the jump comes before it.
        assert!(coded.chunks(3).zip(times.chunks(3)).all(|(c, t)| c.iter().all(|c| t.contains(&c.pts))));
    }
}
