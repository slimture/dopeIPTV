//! Made-up pictures, and what they must become on the screen according to the standards. The reference
//! for everyone that draws.
#![allow(dead_code)]
use dopeplayer::draw::figure::{Figure, Kind as FigureKind};
use dopeplayer::gl::Overlay;
use dopeplayer::video::{Colour, Kind, Matrix, Picture, Pixels, Plane, Primaries, Samples, Sampling, Transfer, VideoFormat};
use std::sync::Arc;

/// A picture where each plane has junk in what is outside.
pub fn made(format: VideoFormat, value: impl Fn(usize, usize, usize) -> usize) -> Arc<Picture> {
    let pixels: Pixels = if format.depth.0 > 8 {
        [0, 1, 2].map(|i| filled(format.plane(i), u16::MAX, |x, y| value(i, x, y) as u16)).into()
    } else {
        [0, 1, 2].map(|i| filled(format.plane(i), u8::MAX, |x, y| value(i, x, y) as u8)).into()
    };
    let (kind, pts) = (Kind::I, None);
    Arc::new(Picture { format, kind, pixels, pts, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None })
}

pub fn filled<T: Copy>((w, h): (usize, usize), junk: T, value: impl Fn(usize, usize) -> T) -> Plane<T> {
    let stride = w + 16;
    Plane { data: (0..stride * h).map(|n| if n % stride < w { value(n % stride, n / stride) } else { junk }).collect(), stride }
}

pub fn format(width: usize, height: usize, aspect: (u32, u32)) -> VideoFormat {
    VideoFormat { width, height, aspect, ..VideoFormat::default() }
}

/// Random brightness and soft colors.
pub fn picture(width: usize, height: usize, aspect: (u32, u32)) -> Arc<Picture> {
    let (cw, ch) = (width / 2, height / 2);
    made(format(width, height, aspect), |plane, x, y| match plane {
        0 => 16 + (x * 7919 + y * 104_729) % 220,
        1 => 40 + x * 170 / cw,
        _ => 60 + y * 150 / ch,
    })
}

/// A plane as numbers, and how many samples it has in each direction.
pub fn numbers(p: &Picture, plane: usize) -> (Vec<f64>, usize, usize) {
    let view = p.plane(plane);
    let at = |x: usize, y: usize| match view.samples {
        Samples::U8(s) => f64::from(s[y * view.stride + x]),
        Samples::U16(s) => f64::from(s[y * view.stride + x]),
    };
    ((0..view.height).flat_map(|y| (0..view.width).map(move |x| (x, y))).map(|(x, y)| at(x, y)).collect(), view.width, view.height)
}

/// The red, green and blue of the picture pixel by pixel, as the standards say, in
/// fractions of white and without anything being clipped.
pub fn signals(p: &Picture) -> Vec<[f64; 3]> {
    let f = p.format;
    let (w, h) = (f.width, f.height);
    let planes = [0, 1, 2].map(|i| numbers(p, i));
    let (sx, sy) = f.sampling.shift();
    // Where the first chroma sample is, counted from that of luma (H.273, figure 2).
    let (ox, oy) = [(0.0, 0.5), (0.5, 0.5), (0.0, 0.0), (0.5, 0.0), (0.0, 1.0), (0.5, 1.0)][usize::from(f.colour.place)];
    let chroma = |plane: usize, x: usize, y: usize| {
        let (data, cw, ch) = &planes[plane];
        let at = |place: usize, shift: usize, offset: f64, most: usize| {
            let place = if shift == 1 { (place as f64 - offset) / 2.0 } else { place as f64 }.clamp(0.0, most as f64 - 1.0);
            (place as usize, (place as usize + 1).min(most - 1), place.fract())
        };
        let ((x0, x1, dx), (y0, y1, dy)) = (at(x, sx, ox, *cw), at(y, sy, oy, *ch));
        let row = |y: usize| data[y * cw + x0] * (1.0 - dx) + data[y * cw + x1] * dx;
        row(y0) * (1.0 - dy) + row(y1) * dy
    };
    let unit = |n: usize| f64::from(1 << (f.bits(n) - 8));
    let level = |n: usize, v: f64, chroma: bool| {
        if f.colour.matrix == Matrix::Ipt {
            return v / unit(n) / 256.0;
        }
        let full = f.colour.full_range;
        let span = if full { 256.0 * unit(n) - 1.0 } else { unit(n) * if chroma { 224.0 } else { 219.0 } };
        (v - unit(n) * if chroma { 128.0 } else if full { 0.0 } else { 16.0 }) / span
    };
    let (red, blue) = match f.colour.matrix {
        Matrix::Bt2020 => (0.2627, 0.0593),
        Matrix::Bt709 => (0.2126, 0.0722),
        Matrix::Unspecified if h >= 720 => (0.2126, 0.0722),
        _ => (0.299, 0.114),
    };
    let point = |x: usize, y: usize| {
        let light = planes[0].0[y * w + x];
        if f.colour.matrix == Matrix::Rgb {
            return [level(2, chroma(2, x, y), false), level(0, light, false), level(1, chroma(1, x, y), false)];
        }
        let light = level(0, light, false);
        if f.colour.matrix == Matrix::Ipt {
            return [light, level(1, chroma(1, x, y), true), level(2, chroma(2, x, y), true)];
        }
        let [cb, cr] = if f.sampling == Sampling::Mono { [0.0; 2] } else { [1, 2].map(|n| level(n, chroma(n, x, y), true)) };
        let (r, b) = (light + 2.0 * (1.0 - red) * cr, light + 2.0 * (1.0 - blue) * cb);
        [r, (light - red * r - blue * b) / (1.0 - red - blue), b]
    };
    (0..h).flat_map(|y| (0..w).map(move |x| (x, y))).map(|(x, y)| point(x, y)).collect()
}

/// Random colors with smooth transitions, in a given format.
pub fn colourful(format: VideoFormat) -> Arc<Picture> {
    let most = |plane: usize| (256usize << (format.bits(plane) - 8)) - 1;
    let (cw, ch) = format.plane(1);
    made(format, |plane, x, y| match plane {
        0 => (x * 7919 + y * 104_729) % (most(0) + 1),
        1 => most(1) / 8 + x * most(1) * 3 / 4 / cw,
        _ => most(2) / 8 + y * most(2) * 3 / 4 / ch,
    })
}

pub fn hdr(width: usize, height: usize, transfer: Transfer) -> VideoFormat {
    let colour = Colour { matrix: Matrix::Bt2020, primaries: Primaries::Bt2020, transfer, ..Colour::default() };
    VideoFormat { depth: (10, 10), colour, ..format(width, height, (0, 0)) }
}

/// Largest and average difference, in steps of `most`.
pub fn apart<T: Copy + Into<f64>>(shown: &[[T; 3]], right: &[[f64; 3]], most: f64) -> (f64, f64) {
    assert_eq!(shown.len(), right.len());
    let (mut worst, mut sum) = (0f64, 0.0);
    for (a, b) in shown.iter().flatten().zip(right.iter().flatten()) {
        let far = (*a).into() - b.clamp(0.0, 1.0) * most;
        worst = worst.max(far.abs());
        sum += far;
    }
    (worst, sum / shown.len() as f64 / 3.0)
}

/// All kinds of bits, density and colors.
pub fn cases() -> [(&'static str, VideoFormat); 13] {
    let plain = |depth, sampling, colour| VideoFormat { depth, sampling, colour, ..format(320, 180, (0, 0)) };
    let colour = Colour::default();
    let (pq, hlg) = (hdr(320, 180, Transfer::Pq), hdr(320, 180, Transfer::Hlg));
    let light = Some((4000, 400));
    [
        ("10 bitar", plain((10, 10), Sampling::C420, colour)),
        ("12 bitar i 4:2:2", plain((12, 12), Sampling::C422, Colour { matrix: Matrix::Bt709, ..colour })),
        ("8 bitar i 4:4:4, fullt omfång", plain((8, 8), Sampling::C444, Colour { full_range: true, ..colour })),
        ("8 och 10 bitar", plain((8, 10), Sampling::C420, colour)),
        ("svartvitt", plain((8, 8), Sampling::Mono, colour)),
        ("rött, grönt och blått", plain((10, 10), Sampling::C444, Colour { matrix: Matrix::Rgb, full_range: true, ..colour })),
        ("färgen i hörnet", plain((8, 8), Sampling::C420, Colour { place: 2, ..colour })),
        ("färgen i mitten", plain((10, 10), Sampling::C420, Colour { place: 1, ..colour })),
        ("BT.2020 utan HDR", plain((10, 10), Sampling::C420, Colour { matrix: Matrix::Bt2020, ..colour })),
        ("P3", plain((10, 10), Sampling::C444, Colour { primaries: Primaries::P3, ..colour })),
        ("PQ", pq),
        ("PQ till 4000", VideoFormat { colour: Colour { light, place: 2, ..pq.colour }, ..pq }),
        ("HLG", hlg),
    ]
}

/// A sign with all coverages, and junk between the rows.
pub fn sign(at: [i32; 2], (w, h): (usize, usize), seed: usize) -> (Overlay, Vec<u8>) {
    let pixel = |x: usize, y: usize| {
        let a = (x * 7 + y * 3 + seed) % 256;
        [(x * 5 + seed) * a / 255 % (a + 1), y * 11 * a / 255 % (a + 1), (x + y + seed) % (a + 1), a].map(|v| v as u8)
    };
    let row = |y| (0..w).flat_map(move |x| pixel(x, y));
    let loose: Vec<u8> = (0..h).flat_map(|y| row(y).chain([0xab; 12])).collect();
    (Overlay::new(at, [w as i32, h as i32], w as i32 * 4 + 12, &loose).unwrap(), (0..h).flat_map(row).collect())
}

/// This many times larger, and this much sharpness.
pub const SHARPNESSES: [(usize, f32); 4] = [(1, 0.0), (1, 1.0), (1, 3.0), (3, 1.5)];

/// Smooth waves with an edge and a dot here and there, in gray.
pub fn waves(depth: u8) -> Arc<Picture> {
    let unit = 1usize << (depth - 8);
    let grey = VideoFormat { depth: (depth, depth), sampling: Sampling::Mono, ..format(96, 64, (0, 0)) };
    made(grey, |_, x, y| {
        let wave = 120.0 + 50.0 * (x as f64 * 0.7).sin() * (y as f64 * 0.4).cos();
        (wave as usize + if x / 24 % 2 == 1 { 40 } else { 0 } + if (x * 31 + y * 17) % 97 == 0 { 30 } else { 0 }) * unit
    })
}

/// The sharpening according to the description: the picture plus what differs from a softer one, but at
/// most a part of the spread around it. Also returns the size and how many pixels were changed.
pub fn sharpened(picture: &Picture, times: usize, sharpness: f32) -> (Vec<[f64; 3]>, (usize, usize), usize) {
    let cubic = |x: f64| {
        let far = |x: f64| if x < 1.0 { 1.5 * x.powi(3) - 2.5 * x * x + 1.0 } else { -0.5 * x.powi(3) + 2.5 * x * x - 4.0 * x + 2.0 };
        [far(1.0 + x), far(x), far(1.0 - x), far(2.0 - x)]
    };
    let smooth = |x: f64| {
        let far = |x: f64| if x < 1.0 { 2.0 / 3.0 - x * x + x.powi(3) / 2.0 } else { (2.0 - x).powi(3) / 6.0 };
        [far(1.0 + x), far(x), far(1.0 - x), far(2.0 - x)]
    };
    let (w, h) = (picture.format.width, picture.format.height);
    let (tw, th) = (w * times, h * times);
    let unit = f64::from(1u16 << (picture.format.depth.0 - 8));
    let light = numbers(picture, 0).0;
    let mut changed = 0;
    let right = (0..tw * th)
        .map(|n| {
            let at = |n: usize| ((n as f64 + 0.5) / times as f64 - 0.5, ((n as f64 + 0.5) / times as f64 - 0.5).floor());
            let ((x, x0), (y, y0)) = (at(n % tw), at(n / tw));
            let near = |i: usize, j: usize| {
                let place = |from: f64, i: usize, most: usize| (from as i64 + i as i64 - 1).clamp(0, most as i64 - 1) as usize;
                light[place(y0, j, h) * w + place(x0, i, w)]
            };
            let sum = |kind: &dyn Fn(f64) -> [f64; 4]| {
                let (a, b) = (kind(x - x0), kind(y - y0));
                (0..16).map(|n| near(n % 4, n / 4) * a[n % 4] * b[n / 4]).sum::<f64>()
            };
            let own = sum(&cubic);
            let soft = sum(&smooth);
            let (a, b) = (smooth(x - x0), smooth(y - y0));
            let spread = (0..16).map(|n| (near(n % 4, n / 4) - soft).powi(2) * a[n % 4] * b[n / 4]).sum::<f64>().sqrt();
            let most = dopeplayer::gl::SHARP_ROOM * spread;
            let value = own + (f64::from(sharpness) * (own - soft)).clamp(-most, most);
            changed += usize::from((value - own).abs() > 2.0 * unit);
            [(value / unit - 16.0) / 219.0; 3]
        })
        .collect();
    (right, (tw, th), changed)
}

/// 960 by 540 with an edge in the middle, two screen pixels wide in 320 by 180: 80 to
/// 160. A long straight ramp has nothing to sharpen.
pub fn edge(depth: u8, matrix: Matrix) -> Arc<Picture> {
    let unit = 1usize << (depth - 8);
    let format = VideoFormat { depth: (depth, depth), sampling: Sampling::C444, colour: Colour { matrix, ..Colour::default() }, ..format(960, 540, (0, 0)) };
    let grey = if matrix == Matrix::Rgb { None } else { Some(128) };
    made(format, |plane, x, _| grey.filter(|_| plane > 0).unwrap_or(80 + (x.clamp(478, 484) - 478) * 80 / 6) * unit)
}

/// A row through `edge`, without and with sharpness.
pub fn clearer(plain: &Vec<[u16; 3]>, sharp: &Vec<[u16; 3]>) {
    assert!(plain[..150].iter().zip(sharp).all(|(a, b)| a.iter().zip(b).all(|(a, b)| a.abs_diff(*b) <= 1)), "jämn yta");
    assert!(sharp.iter().all(|p| p[0].abs_diff(p[1]) <= 1 && p[1].abs_diff(p[2]) <= 1), "grått förblir grått");
    let slope = |row: &[[u16; 3]]| row.windows(2).map(|p| p[1][1].saturating_sub(p[0][1])).max().unwrap();
    println!("brantast {} utan och {} med", slope(plain), slope(sharp));
    assert!(slope(sharp) > slope(plain) + 4);
}

/// The music as a figure, on a surface of 400 by 200 pixels: in the right place, in the right color
/// and with the right height. `draw` draws one and reads it back, with the top row first.
pub fn figures(mut draw: impl FnMut(Figure) -> Vec<[u16; 3]>) {
    let two = |v: f32| ((v * 65535.0) as u16).to_le_bytes();
    let columns = |low: &[f32], high: &[f32]| low.iter().chain(high).flat_map(|v| two(*v)).collect::<Vec<u8>>();
    let mut draw = |kind, width, height, data| draw(Figure { kind, width, height, data, color: [255, 128, 0, 255] });
    // Four bars in 360 by 140 pixels: half, full, empty and a quarter.
    let bars = draw(FigureKind::Bars, 4, 2, columns(&[0.0; 4], &[0.5, 1.0, 0.0, 0.25]));
    let tall = |x: usize| (0..200).filter(|y| bars[y * 400 + x][0] > 60).count();
    assert_eq!([65, 155, 245, 335].map(tall), [70, 140, 0, 35]);
    assert_eq!([10, 21, 109, 390].map(tall), [0; 4], "luft runt om och mellan");
    let foot = bars[168 * 400 + 65];
    assert!(foot[0] > foot[1] && foot[1].abs_diff(foot[0] / 2) <= 2 && foot[2] == 0, "{foot:?}");
    // A flat wave is a line in the middle, and a steep one is connected.
    let wave = draw(FigureKind::Wave, 4, 2, columns(&[0.5, 0.5, 0.2, 0.5], &[0.5, 0.5, 0.8, 0.5]));
    let lit = |x: usize| (0..200).filter(|y| wave[y * 400 + x][0] > 60).collect::<Vec<_>>();
    assert!(lit(40).len() <= 3 && lit(40).iter().all(|y| (97..=102).contains(y)) && (83..=88).contains(&lit(245).len()), "{:?} {:?}", lit(40), lit(245).len());
    // Pictures: top left in the figure is top left on the screen.
    let image = draw(FigureKind::Spectrum, 2, 2, vec![255, 0, 0, 0]);
    assert!(image[10 * 400 + 10][0] == 255 && image[10 * 400 + 390] == [0; 3] && image[190 * 400 + 10] == [0; 3]);
    let round = draw(FigureKind::Scope, 1, 1, vec![128]);
    assert_eq!((0..400).filter(|x| round[100 * 400 + x][0] > 60).count(), 180);
}
