//! The still picture against FFmpeg: the PNG file, the colors, the shape and the rotation.
use dopeplayer::demux::{Demuxer, ts::TsDemuxer};
use dopeplayer::draw::font::Fonts;
use dopeplayer::draw::png;
use dopeplayer::draw::still::Still;
use dopeplayer::draw::subtitles::Subtitles;
use dopeplayer::draw::view::{Shape, View};
use dopeplayer::video::{Decoder, Picture, Plane};
use std::sync::Arc;

mod common;
use common::ffmpeg;

fn unpacked(png: &[u8]) -> Vec<u8> {
    ffmpeg(&["-f", "png_pipe", "-i", "pipe:0", "-pix_fmt", "rgb24", "-f", "rawvideo"], png)
}

#[test]
fn ffmpeg_laser_varje_png() {
    let mut seed = 1u32;
    let mut random = || {
        seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        (seed >> 24) as u8
    };
    for (w, h) in [(1, 1), (1, 7), (3, 1), (17, 5), (256, 300), (1920, 1080)] {
        let noise: Vec<u8> = (0..w * h * 3).map(|_| random()).collect();
        let slope: Vec<u8> = (0..w * h * 3).map(|n| (n / 3 % w + n / 3 / w + n % 3 * 50) as u8).collect();
        for (name, data) in [("brus", &noise), ("lutning", &slope), ("svart", &vec![0; w * h * 3])] {
            let png = png::encode(w, h, data).unwrap();
            assert!(unpacked(&png) == *data, "{name} {w}x{h}");
            if w == 1920 {
                println!("{name}: {} av {} bytes", png.len(), data.len());
                assert!(png.len() < if name == "brus" { data.len() * 101 / 100 } else { data.len() / 20 });
            }
        }
    }
    assert_eq!(png::encode(2, 2, &[0; 11]), None);
    assert_eq!(png::encode(0, 0, &[]), None);
}

/// The first picture.
fn picture(source: &str) -> Arc<Picture> {
    coded(source, &["-c:v", "mpeg2video", "-qscale:v", "2"])
}

fn coded(source: &str, codec: &[&str]) -> Arc<Picture> {
    let source = ["-f", "lavfi", "-i", source, "-frames:v", "1", "-pix_fmt", "yuv420p"];
    let data = ffmpeg(&[&source[..], codec, &["-f", "mpegts"]].concat(), &[]);
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&data);
    demuxer.finish();
    let mut decoder = Decoder::new(demuxer.tracks()[0].codec, &[]).unwrap();
    while let Some(packet) = demuxer.next_packet() {
        decoder.push(&packet);
    }
    decoder.finish();
    decoder.next_picture(true).unwrap()
}

fn difference(a: &[u8], b: &[u8]) -> (f64, u8) {
    assert_eq!(a.len(), b.len());
    let each = || a.iter().zip(b).map(|(a, b)| a.abs_diff(*b));
    (each().map(f64::from).sum::<f64>() / a.len() as f64, each().max().unwrap())
}

#[test]
fn farger_och_form_som_ffmpeg() {
    for (size, aspect, matrix, want) in [
        ("1280x720", "16/9", "bt709", (1280, 720)),
        ("720x576", "16/9", "bt601", (1024, 576)),
        ("720x576", "4/3", "bt601", (768, 576)),
        ("720x480", "4/3", "bt601", (720, 540)),
    ] {
        // Soft colors: how a hard edge is enlarged is taste and not right or wrong.
        let source = format!("gradients=s={size}:c0=red:c1=blue:c2=yellow:c3=gray:n=4:seed=3,format=yuv420p,setdar={aspect}");
        let p = picture(&source);
        let still = Still::new(&p, &View::default(), 0, None).unwrap();
        assert_eq!((still.width, still.height), want, "{size} {aspect}");
        let mut raw = Vec::new();
        p.write(&mut raw).unwrap();
        let scale = format!("scale={}:{}:in_color_matrix={matrix}:in_range=tv:flags=bicubic+accurate_rnd+full_chroma_int+full_chroma_inp", want.0, want.1);
        let theirs = ffmpeg(&["-f", "rawvideo", "-s", size, "-pix_fmt", "yuv420p", "-i", "pipe:0", "-vf", &scale, "-pix_fmt", "rgb24", "-f", "rawvideo"], &raw);
        let (mean, most) = difference(&still.rgb, &theirs);
        println!("{size} {aspect}: i snitt {mean:.3}, som mest {most} av 255");
        assert!(mean < 0.6 && most <= 6, "{size}: {mean} {most}");
        assert!(unpacked(&still.png().unwrap()) == still.rgb);
    }
}

#[test]
fn utsnitt_vridning_farg_och_text() {
    let p = picture("testsrc2=s=320x240:r=25,setdar=4/3");
    let still = |view: View, turn| Still::new(&p, &view, turn, None).unwrap();
    let plain = View::default();
    let whole = still(plain, 0);
    let raw = |filter: &str| {
        ffmpeg(&["-f", "rawvideo", "-s", "320x240", "-pix_fmt", "rgb24", "-i", "pipe:0", "-vf", filter, "-f", "rawvideo"], &whole.rgb)
    };
    for (turn, filter) in [(1, "transpose=clock"), (2, "hflip,vflip"), (3, "transpose=cclock")] {
        let ours = still(plain, turn);
        assert!(ours.rgb == raw(filter), "{turn}");
        assert_eq!(ours.width, if turn == 2 { 320 } else { 240 });
        assert!(still(View { turn, ..plain }, 0) == ours);
    }
    let cut = still(View { crop: Some([11, 21, 100, 50]), ..plain }, 0);
    assert!((cut.width, cut.height) == (100, 50) && cut.rgb == raw("crop=100:50:11:21"));
    let gray = still(View { saturation: -100.0, ..plain }, 0);
    assert!(gray.rgb.chunks(3).all(|p| p.iter().max().unwrap() - p.iter().min().unwrap() <= 1));
    let wide = still(View { shape: Shape::Is(2.0), ..plain }, 0);
    assert_eq!((wide.width, wide.height), (480, 240));

    let cues = dopeplayer::text::file(b"1\n00:00:00,000 --> 00:00:09,000\nHej\n");
    let mut painter = Subtitles::new(Fonts::system().unwrap());
    let with = Still::new(&p, &plain, 0, Some((&mut painter, &cues.iter().collect::<Vec<_>>()))).unwrap();
    let changed = |from: usize, to: usize| with.rgb[from * 960..to * 960] != whole.rgb[from * 960..to * 960];
    assert!(!changed(0, 180) && changed(200, 240), "bara nere i bilden");
}

/// A channel in 4:2:0 that claims to be RGB turned purple.
#[test]
fn felmarkt_rgb_visas_som_vanligt() {
    use dopeplayer::video::Matrix;
    let source = "testsrc2=s=1280x720:r=25";
    let plain = ["-c:v", "libx264", "-preset", "ultrafast"];
    let right = coded(source, &plain);
    let wrong = coded(source, &[&plain[..], &["-bsf:v", "h264_metadata=matrix_coefficients=0"]].concat());
    assert_eq!(wrong.format.colour.matrix, Matrix::Rgb, "märkningen kom inte med");
    let still = |p| Still::new(p, &View::default(), 0, None).unwrap().rgb;
    assert!(still(&right) == still(&wrong));
}

#[test]
fn en_trasig_bild_ger_ingen() {
    let mut p = Arc::unwrap_or_clone(picture("color=red:s=64x64:r=25"));
    let plane = |w: usize, size| Plane { data: vec![128u8; size], stride: w };
    p.pixels = [plane(64, 4096), plane(32, 1024), plane(32, 1000)].into();
    assert_eq!(Still::new(&Arc::new(p), &View::default(), 0, None), None);
}

/// FFmpeg rotates the picture upright itself when it reads the file.
#[test]
fn vridning_som_star_i_filen() {
    let plain = common::Temp::new("vriden.mp4");
    let make = ["-f", "lavfi", "-i", "testsrc2=s=320x240:d=1:r=5", "-c:v", "mpeg2video", "-qscale:v", "2", "-pix_fmt", "yuv420p"];
    ffmpeg(&[&make[..], &["-y", &plain.0, "-t", "0.1", "-f", "null"]].concat(), &[]);
    for (degrees, turn) in [("90", 3), ("180", 2), ("270", 1), ("0", 0)] {
        for kind in ["mp4", "mkv"] {
            let file = common::Temp::new(&format!("vriden-{degrees}.{kind}"));
            ffmpeg(&["-display_rotation", degrees, "-i", &plain.0, "-c", "copy", "-y", &file.0, "-t", "0.1", "-f", "null"], &[]);
            let data = file.read();
            let mut demuxer = dopeplayer::demux::auto::Auto::new(Some(data.len() as u64), Default::default());
            let (mut at, mut ended) = (0, false);
            loop {
                match demuxer.jump() {
                    Some(jump) => at = jump as usize,
                    None if ended => break,
                    None => {}
                }
                let end = data.len().min(at + 65_536);
                ended = at >= end;
                if ended { demuxer.finish() } else { demuxer.push(&data[at..end]) }
                at = end;
            }
            let track = demuxer.tracks()[0].clone();
            assert_eq!(track.turn, turn, "{kind} {degrees}");
            if kind == "mkv" {
                continue; // Here FFmpeg does not rotate by itself.
            }
            let mut decoder = Decoder::new(track.codec, &track.private).unwrap();
            while let Some(packet) = demuxer.next_packet() {
                decoder.push(&packet);
            }
            decoder.finish();
            let still = Still::new(&decoder.next_picture(true).unwrap(), &View::default(), track.turn, None).unwrap();
            let theirs = ffmpeg(&["-i", &file.0, "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo"], &[]);
            let size = if turn % 2 == 1 { (240, 320) } else { (320, 240) };
            assert_eq!((still.width, still.height), size);
            let (mean, _) = difference(&still.rgb, &theirs);
            println!("{degrees} grader: skiljer {mean:.2} i snitt");
            assert!(mean < 3.0, "{degrees}: {mean}");
        }
    }
}

/// HDR is converted as in the renderer, whose reference is `Plan::show`.
#[test]
fn hdr_som_i_ritaren() {
    use dopeplayer::video::{Matrix, Primaries, Transfer, light::Recipe, tone::{Curve, Mapping}};
    let mut p = Arc::unwrap_or_clone(picture("color=red:s=64x64:r=25"));
    let usual = Mapping::default();
    for (transfer, mapping) in [(Transfer::Pq, usual), (Transfer::Hlg, usual), (Transfer::Pq, Mapping { curve: Curve::Hable, target: 400.0 })] {
        let mut worst = 0;
        for [y, u, v] in [[16u8, 128, 128], [90, 128, 128], [130, 110, 150], [160, 128, 128], [120, 90, 190], [90, 160, 110], [200, 128, 128], [235, 128, 128]] {
            let plane = |w: usize, value| Plane { data: vec![value; w * w], stride: w };
            p.pixels = [plane(64, y), plane(32, u), plane(32, v)].into();
            (p.format.colour.matrix, p.format.colour.primaries, p.format.colour.transfer) = (Matrix::Bt2020, Primaries::Bt2020, transfer);
            let still = Still::new(&Arc::new(p.clone()), &View { mapping, ..View::default() }, 0, None).unwrap();
            let (l, b, r) = ((f64::from(y) - 16.0) / 219.0, (f64::from(u) - 128.0) / 224.0, (f64::from(v) - 128.0) / 224.0);
            let signal = [l + 1.4746 * r, l - 0.164_553 * b - 0.571_353 * r, l + 1.8814 * b].map(|v| v.clamp(0.0, 1.0));
            let want = Recipe::with(&p.format, false, mapping).plan.unwrap().show(signal).map(|v| (v * 255.0).round() as i32);
            for n in 0..3 {
                worst = worst.max((i32::from(still.rgb[n]) - want[n]).abs());
            }
        }
        println!("{transfer:?}: skiljer som mest {worst} av 255");
        assert!(worst <= 3, "{transfer:?} {worst}");
    }
}
