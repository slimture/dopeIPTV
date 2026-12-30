//! The pictures on their way into the encoder: size, fields, colors and text.
use crate::tools::{check, encode, pictures, psnr, run, source};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::draw::canvas::{Canvas, Rect};
use dopeplayer::draw::fonts::Fonts;
use dopeplayer::video::h264::encode::{Encoder, Settings};
use dopeplayer::video::light::Plan;
use dopeplayer::video::prepare::{Overlay, Preparer, Wish};
use dopeplayer::video::{Colour, Decoder, Matrix, Picture, Plane, Transfer, VideoFormat};
use std::sync::Arc;

fn prepare(all: &[Picture], wish: Wish) -> (VideoFormat, Vec<Picture>) {
    let mut preparer = Preparer::new(&all[0].format, wish);
    let mut out = Vec::new();
    for picture in all {
        preparer.push(&Arc::new(picture.clone()));
        out.extend(std::iter::from_fn(|| preparer.next_picture(None)));
    }
    preparer.finish();
    out.extend(std::iter::from_fn(|| preparer.next_picture(None)));
    (*preparer.format(), out)
}

/// The same curve in FFmpeg must give the same picture, except for the rounding.
#[test]
fn mindre_som_ffmpeg() {
    let all = source("mandelbrot", (1920, 1080), 25, 1);
    let mut raw = Vec::new();
    all[0].write(&mut raw).unwrap();
    for (w, h) in [(1280, 720), (854, 480), (640, 360)] {
        let (format, ours) = prepare(&all, Wish { width: w, height: h, ..Wish::default() });
        assert_eq!((format.width, format.height), (w, h));
        let filter = format!("scale={w}:{h}:flags=bicubic+accurate_rnd+full_chroma_int:param0=0:param1=0.5");
        let theirs = run("ffmpeg", &["-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "1920x1080", "-i", "-", "-vf", &filter, "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"], &raw);
        let (y, rest) = theirs.split_at(w * h);
        let (u, v) = rest.split_at(rest.len() / 2);
        let theirs = [[y.to_vec(), u.to_vec(), v.to_vec()]];
        let close = [0, 1, 2].map(|n| psnr(&ours, &theirs, n));
        assert!(close[0] > 45.0 && close[1].min(close[2]) > 42.0, "{w}x{h}: {close:?}");
    }
}

/// An even surface is exactly as even afterwards, also with ten bits, and a source
/// of another shape gets black borders.
#[test]
fn jamna_ytor_och_kanter() {
    let mut preparer = Preparer::new(&VideoFormat { width: 1280, height: 720, ..VideoFormat::default() }, Wish { width: 640, height: 640, ..Wish::default() });
    let plane = |v: u16, size: usize, stride: usize| Plane { data: vec![v; size], stride };
    let format = VideoFormat { width: 768, height: 576, depth: (10, 10), colour: Colour { matrix: Matrix::Bt709, ..Colour::default() }, ..VideoFormat::default() };
    let pixels = [plane(400, 768 * 576, 768), plane(600, 384 * 288, 384), plane(300, 384 * 288, 384)].into();
    let old = source("color", (16, 16), 25, 1).remove(0);
    preparer.push(&Arc::new(Picture { format, pixels, ..old }));
    let new = preparer.next_picture(None).unwrap();
    assert_eq!((new.format.width, new.format.height, new.format.depth), (640, 360, (8, 8)));
    let line = |n: usize, y: usize| {
        let (data, stride) = new.bytes(n);
        data[y * stride..][..stride].to_vec()
    };
    // 4:3 in 640x360 is 480 wide.
    assert_eq!(line(0, 200), [vec![16; 80], vec![100; 480], vec![16; 80]].concat());
    assert_eq!(line(1, 0), [vec![128; 40], vec![150; 240], vec![128; 40]].concat());
    assert_eq!(line(2, 179), [vec![128; 40], vec![75; 240], vec![128; 40]].concat());
}

/// Interlaced becomes twice as many whole pictures, or as many if
/// the receiver cannot handle more.
#[test]
fn halvbilder_blir_hela() {
    let mut all = source("testsrc", (720, 576), 25, 5);
    for picture in &mut all {
        (picture.progressive, picture.format.progressive) = (false, false);
    }
    for (rate, wanted, step) in [(60, 10, 1800), (30, 5, 3600)] {
        let (format, out) = prepare(&all, Wish { rate, ..Wish::default() });
        assert_eq!(format.rate.0 / format.rate.1, 90_000 / step as u32);
        let times: Vec<_> = out.iter().map(|p| p.pts.unwrap()).collect();
        assert_eq!(times, (0..wanted).map(|n| 90_000 + n * step).collect::<Vec<_>>());
        assert!(out.iter().all(|p| p.progressive));
        let (coded, seen) = encode(&Settings::new(&format), &out);
        check(&coded, &seen, "avflätat");
    }
}

/// HDR becomes what the light curves say, for all kinds of colors.
#[test]
fn hdr_pa_en_vanlig_skarm() {
    for transfer in [Transfer::Pq, Transfer::Hlg] {
        // Squares of 8x8 with one color each.
        let (w, h) = (256usize, 256usize);
        let colour = Colour { transfer, ..Colour::default() };
        let format = VideoFormat { width: w, height: h, depth: (10, 10), colour, ..VideoFormat::default() };
        let plan = Plan::new(&format.colours(), false).unwrap();
        let signal = |n: usize| [n % 10, n / 10 % 10, n / 100 % 10].map(|v| v as f64 / 12.0);
        let code = |[r, g, b]: [f64; 3]| {
            let y = 0.2627 * r + 0.6780 * g + 0.0593 * b;
            [64.0 + 876.0 * y, 512.0 + 448.0 * (b - y) / 0.9407, 512.0 + 448.0 * (r - y) / 0.7373].map(|v| v.round() as u16)
        };
        let plane = |i: usize, w: usize, h: usize, box_: usize| Plane { data: (0..w * h).map(|at| code(signal(at / w / box_ * 32 + at % w / box_))[i]).collect(), stride: w };
        let pixels = [plane(0, w, h, 8), plane(1, w / 2, h / 2, 4), plane(2, w / 2, h / 2, 4)].into();
        let old = source("color", (16, 16), 25, 1).remove(0);
        let (made, out) = prepare(&[Picture { format, pixels, ..old }], Wish::default());
        assert_eq!((made.colours().transfer, made.colours().matrix, made.depth), (Transfer::Sdr, Matrix::Bt709, (8, 8)));
        let mut worst = [0f64; 3];
        for n in 0..1000 {
            let [r, g, b] = plan.show(signal(n));
            let y = 0.2126 * r + 0.7152 * g + 0.0722 * b;
            let right = [16.0 + 219.0 * y, 128.0 + 224.0 * (b - y) / 1.8556, 128.0 + 224.0 * (r - y) / 1.5748];
            for i in 0..3 {
                let (data, stride) = out[0].bytes(i);
                let side = if i == 0 { 8 } else { 4 };
                let got = data[(n / 32 * side + side / 2) * stride + n % 32 * side + side / 2];
                worst[i] = worst[i].max((f64::from(got) - right[i]).abs());
            }
        }
        assert!(worst[0] < 5.0 && worst[1].max(worst[2]) < 4.0, "{transfer:?}: {worst:?}");
    }
}

/// All the way from HEVC with ten bits and HDR to H.264.
#[test]
fn fran_hevc_med_tio_bitar() {
    let args = "-v error -f lavfi -i testsrc2=size=960x540:rate=25 -frames:v 8 -pix_fmt yuv420p10le -c:v libx265 -preset ultrafast -x265-params log-level=none:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:bframes=2 -f hevc -";
    let stream = run("ffmpeg", &args.split(' ').collect::<Vec<_>>(), &[]);
    let mut decoder = Decoder::new(Codec::Hevc, &[]).unwrap();
    decoder.push(&Packet { data: stream, pts: Some(0), ..Packet::default() });
    decoder.finish();
    let mut all: Vec<Picture> = std::iter::from_fn(|| decoder.next_picture(true)).map(|p| Picture::clone(&p)).collect();
    assert!(!all.is_empty() && all[0].format.depth == (10, 10) && all[0].format.colour.transfer == Transfer::Pq);
    (0..).zip(&mut all).for_each(|(n, p)| p.pts = Some(n * 3600));
    let (format, out) = prepare(&all, Wish { width: 640, height: 360, ..Wish::default() });
    let (coded, seen) = encode(&Settings::new(&format), &out);
    assert_eq!(coded.len(), all.len());
    check(&coded, &seen, "från HEVC");
}

/// The text is on top as in a renderer, and an untouched picture is not copied.
#[test]
fn text_i_bilden() {
    let grey = [vec![60u8; 320 * 180], vec![100; 160 * 90], vec![140; 160 * 90]].concat();
    let picture = Arc::new(pictures(VideoFormat { width: 320, height: 180, ..VideoFormat::default() }, &grey).remove(0));
    let mut preparer = Preparer::new(&picture.format, Wish::default());
    let mut canvas = Canvas::new(Fonts::system().unwrap());
    canvas.clear(320, 180);
    assert!(Overlay::new(&canvas, preparer.format()).is_none());
    // White at half strength, and a completely red box.
    canvas.fill(Rect::new(20.0, 40.0, 40.0, 20.0), 0.0, [255, 255, 255, 128]);
    canvas.fill(Rect::new(100.0, 41.0, 40.0, 20.0), 0.0, [255, 0, 0, 255]);
    let overlay = Overlay::new(&canvas, preparer.format()).unwrap();
    preparer.push(&picture);
    preparer.push(&Arc::new(Picture { pts: Some(93_600), ..Picture::clone(&picture) }));
    let with = preparer.next_picture(Some(&overlay)).unwrap();
    let without = preparer.next_picture(None).unwrap();
    assert!(std::ptr::eq(without.bytes(0).0, picture.bytes(0).0));
    let at = |n: usize, x: usize, y: usize| i32::from(with.bytes(n).0[y * with.bytes(n).1 + x]);
    assert_eq!([at(0, 10, 50), at(1, 5, 25), at(2, 5, 25)], [60, 100, 140]);
    for (got, right) in [(at(0, 40, 50), 148), (at(1, 20, 25), 114), (at(2, 20, 25), 134), (at(0, 120, 50), 81), (at(1, 60, 25), 90), (at(2, 60, 25), 240)] {
        assert!((got - right).abs() <= 1, "{got} i stället för {right}");
    }
    let mut encoder = Encoder::new(Settings::new(preparer.format()));
    encoder.push(&with, false);
    assert!(encoder.next_coded().is_some());
}
