//! Drawing with Metal, without a screen: the same reference as for OpenGL, and surfaces from
//! VideoToolbox against the same picture from memory.
#![cfg(target_vendor = "apple")]
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};
use dopeplayer::draw::view::{View, Zoom};
use dopeplayer::draw::{font::Fonts, subtitles::Subtitles};
use dopeplayer::gl::{Overlay, Overlays};
use dopeplayer::metal::{Canvas, Renderer};
use dopeplayer::text::Cue;
use dopeplayer::video::card::Choice;
use dopeplayer::video::dolby;
use dopeplayer::video::light::{self, Plan};
use dopeplayer::video::tone::{Curve, Mapping};
use dopeplayer::video::{Decoder, Matrix, Picture, Pixels, Sampling, Transfer, VideoFormat};
use std::sync::Arc;
use std::time::Instant;

mod common;
#[path = "common/bild.rs"]
mod bild;
use bild::*;
#[path = "common/dolby.rs"]
mod rpu;
use common::ffmpeg;

fn renderer() -> Renderer {
    // SAFETY: null is the system's own GPU.
    unsafe { Renderer::new(std::ptr::null()) }.unwrap()
}

/// Draws on a new surface and reads it back, as red, green and blue.
fn shown(renderer: &mut Renderer, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, (w, h): (usize, usize), wide: bool) -> Vec<[u16; 3]> {
    let canvas = Canvas::new(renderer, w, h, wide).unwrap();
    // SAFETY: the surface is alive, and comes from the same GPU.
    unsafe { renderer.draw(canvas.raw(), wide, picture, text) }.unwrap();
    let (places, most) = if wide { ([20, 10, 0], 1023) } else { ([16, 8, 0], 255) };
    canvas.read().into_iter().map(|p| places.map(|s| (p >> s & most) as u16)).collect()
}

#[test]
fn alla_format_som_standarderna() {
    let mut renderer = renderer();
    let mut all = cases().to_vec();
    all.extend([(720, 576), (1280, 720)].map(|(w, h)| ("8 bitar", format(w, h, (0, 0)))));
    for (name, format) in all.iter().chain(all.iter().rev()) {
        let picture = colourful(*format);
        let size = (format.width, format.height);
        for wide in [false, true] {
            if wide && format.colour.transfer == Transfer::Sdr && *name != "8 bitar" {
                continue;
            }
            let plan = Plan::new(&format.colours(), wide);
            let right: Vec<_> = signals(&picture).into_iter().map(|s| plan.as_ref().map_or(s, |p| p.show(s))).collect();
            let (worst, mean) = apart(&shown(&mut renderer, Some(&picture), None, size, wide), &right, if wide { 1023.0 } else { 255.0 });
            println!("{name}, HDR ut: {wide}: störst skillnad {worst:.2}, i medel {mean:.3}");
            let dithered = wide || plan.is_some() || format.depth.1 > 8;
            // Rounding and noise are 1.0. The rest is the GPU's own arithmetic: 0.08 in OpenGL on Linux and 0.107
            // on an M1 Pro, for P3.
            let most = if wide { 2.0 } else if dithered { 1.15 } else { 0.52 };
            assert!(worst < most && mean.abs() < if wide { 0.2 } else { 0.05 }, "{name} {wide}: {worst} {mean}");
        }
    }
    let white = made(format(320, 180, (0, 0)), |plane, _, _| [235, 128, 128][plane]);
    let lit = shown(&mut renderer, Some(&white), None, (320, 180), true);
    assert!(lit.iter().flatten().all(|&v| (f64::from(v) - light::to_pq(203.0) * 1023.0).abs() < 1.1));
}

#[test]
fn form_vridning_utsnitt_och_farger() {
    let mut renderer = renderer();
    let black = |p: &&[u16; 3]| **p == [0; 3];
    let white = made(format(720, 576, (4, 3)), |plane, _, _| [235, 128, 128][plane]);
    for (w, h, across, down) in [(640, 360, 480, 360), (300, 900, 300, 225), (1920, 1080, 1440, 1080), (40, 30, 40, 30)] {
        let seen = shown(&mut renderer, Some(&white), None, (w, h), false);
        assert_eq!(seen.iter().filter(black).count(), w * h - across * down, "{w}x{h}");
        assert!(shown(&mut renderer, None, None, (w, h), false).iter().all(|p| black(&p)));
    }
    let (w, h) = (720usize, 576usize);
    let own = View::default();
    let cut = [100, 60, 400, 300];
    let louder = View { brightness: 10.0, contrast: -20.0, saturation: 40.0, gamma: 15.0, ..own };
    let picture = picture(w, h, (0, 0));
    let right = signals(&picture);
    for (view, file) in [(own, 0), (own, 1), (own, 2), (View { turn: 1, ..own }, 2), (View { crop: Some(cut), ..own }, 0), (View { crop: Some(cut), ..louder }, 1), (louder, 0)] {
        let [cx, cy, cw, ch] = view.crop.unwrap_or([0, 0, w as u32, h as u32]).map(|v| v as usize);
        let turns = (view.turn + file) % 4;
        let (sw, sh) = if turns % 2 == 1 { (ch, cw) } else { (cw, ch) };
        renderer.set_view(view, file);
        let tone = view.tone(0.299, 0.114);
        let mut worst = 0f64;
        for (n, pixel) in shown(&mut renderer, Some(&picture), None, (sw, sh), false).iter().enumerate() {
            let (x, y) = (n % sw, n / sw);
            let (x, y) = match turns {
                0 => (x, y),
                1 => (y, ch - 1 - x),
                2 => (cw - 1 - x, ch - 1 - y),
                _ => (cw - 1 - y, x),
            };
            let right = right[(cy + y) * w + cx + x].map(|v| v.clamp(0.0, 1.0) as f32);
            let right = tone.map_or(right, |t| t.apply(right));
            pixel.iter().zip(right).for_each(|(&a, b)| worst = worst.max((f64::from(a) - f64::from(b) * 255.0).abs()));
        }
        assert!(worst < if tone.is_some() { 1.1 } else { 0.52 }, "{view:?} {file}: {worst:.2} av 255");
    }
    // Double size is the middle of the picture on a surface twice as large.
    renderer.set_view(own, 0);
    let large = shown(&mut renderer, Some(&picture), None, (1440, 1152), false);
    renderer.set_view(View { zoom: Zoom::Times(2.0), ..own }, 0);
    let small = shown(&mut renderer, Some(&picture), None, (720, 576), false);
    let differ = |(n, p): (usize, &[u16; 3])| p.iter().zip(large[(288 + n / 720) * 1440 + 360 + n % 720]).any(|(a, b)| a.abs_diff(b) > 1);
    assert_eq!(small.iter().enumerate().filter(|p| differ(*p)).count(), 0);
}

#[test]
fn forminskad_ar_medelvardet() {
    let mut renderer = renderer();
    let full = VideoFormat { sampling: Sampling::Mono, depth: (10, 10), ..format(960, 540, (0, 0)) };
    let grey = made(full, |_, x, y| (x * 7919 + y * 104_729) % 1024);
    let right = signals(&grey);
    for (w, h) in [(480usize, 270usize), (160, 90)] {
        let step = 960 / w;
        let mean = |x: usize, y: usize| (0..step * step).map(|n| right[(y * step + n / step) * 960 + x * step + n % step][1]).sum::<f64>() / (step * step) as f64;
        let right: Vec<_> = (0..w * h).map(|n| [mean(n % w, n / w); 3]).collect();
        let (worst, middle) = apart(&shown(&mut renderer, Some(&grey), None, (w, h), false), &right, 255.0);
        println!("till {w}x{h}: störst skillnad {worst:.2}, i medel {middle:.3}");
        assert!(worst < 1.1 && middle.abs() < 0.05);
    }
}

#[test]
fn undertexten_laggs_over_bilden() {
    let mut renderer = renderer();
    let grey = made(format(1280, 720, (0, 0)), |plane, _, _| [60, 128, 128][plane]);
    let cues = Arc::new(dopeplayer::text::file("1\n00:00:00,000 --> 00:00:09,000\n<i>Räksmörgås</i>\npå väg\n".as_bytes()));
    let plain = shown(&mut renderer, Some(&grey), None, (1280, 720), false);
    let text = shown(&mut renderer, Some(&grey), Some(&cues), (1280, 720), false);
    assert_eq!(renderer.text_error(), None);
    let mut painter = Subtitles::new(Fonts::system().unwrap());
    painter.draw(&cues.iter().collect::<Vec<_>>(), 1280, 720);
    let (mut worst, mut covered) = (0, 0);
    for ((new, old), over) in text.iter().zip(&plain).zip(painter.canvas.pixels.chunks_exact(4)) {
        covered += usize::from(over[3] > 0);
        for c in 0..3 {
            let right = i32::from(over[c]) + (i32::from(old[c]) * (255 - i32::from(over[3])) + 127) / 255;
            worst = worst.max((i32::from(new[c]) - right).abs());
        }
    }
    assert!(covered > 3000 && worst <= 1, "{covered} punkter, skillnad {worst}");
    assert!(shown(&mut renderer, Some(&grey), None, (1280, 720), false) == plain);
}

/// Like the test with the same name in gl.rs.
#[test]
fn programmets_bilder_ligger_overst_punkt_for_punkt() {
    let mut renderer = renderer();
    let (w, h) = (641usize, 363usize);
    let picture = picture(720, 576, (4, 3));
    // The viewer's choices apply to the picture but not to the signs.
    renderer.set_view(View { zoom: Zoom::Times(0.8), saturation: -50.0, ..View::default() }, 1);
    // Number 2 lies under number 9, two stick out and three lie entirely outside.
    let signs = [
        (2, [30, 20], (200, 99)), (9, [100, 50], (301, 77)), (10, [-20, -9], (50, 40)), (11, [600, 340], (90, 60)),
        (12, [641, 0], (5, 5)), (13, [i32::MAX, i32::MIN], (5, 5)), (14, [0, -5], (5, 5)),
    ];
    for picture in [Some(&picture), None] {
        renderer.set_overlays(Arc::default());
        let plain = shown(&mut renderer, picture, None, (w, h), false);
        let mut right: Vec<[f64; 3]> = plain.iter().map(|p| p.map(f64::from)).collect();
        let mut all = Overlays::new();
        for (id, at, size) in signs {
            let (overlay, pixels) = sign(at, size, id as usize);
            overlay.put(id, &mut all);
            for (n, p) in pixels.chunks_exact(4).enumerate() {
                let (x, y) = (i64::from(at[0]) + (n % size.0) as i64, i64::from(at[1]) + (n / size.0) as i64);
                if (0..w as i64).contains(&x) && (0..h as i64).contains(&y) {
                    let under = &mut right[y as usize * w + x as usize];
                    *under = [0, 1, 2].map(|c| f64::from(p[2 - c]) + under[c] * (1.0 - f64::from(p[3]) / 255.0));
                }
            }
        }
        let before = renderer.overlay_uploads();
        renderer.set_overlays(Arc::new(all.clone()));
        shown(&mut renderer, picture, None, (w, h), false);
        let seen = shown(&mut renderer, picture, None, (w, h), false);
        let worst = seen.iter().zip(&right).flat_map(|(a, b)| [0, 1, 2].map(|c| (f64::from(a[c]) - b[c]).abs())).fold(0.0, f64::max);
        println!("skyltar, bild: {}, störst skillnad {worst:.2}", picture.is_some());
        assert!(worst <= 1.6, "skillnad {worst}"); // Rounded after each layer.
        assert_eq!(renderer.overlay_uploads() - before, signs.len());
        // The same content in a new place is not sent again, and new content only by itself.
        sign([5, 5], (200, 99), 2).0.put(2, &mut all);
        sign([100, 50], (301, 77), 77).0.put(9, &mut all);
        renderer.set_overlays(Arc::new(all));
        shown(&mut renderer, picture, None, (w, h), false);
        assert_eq!(renderer.overlay_uploads() - before, signs.len() + 1);
        renderer.set_overlays(Arc::default());
        assert!(shown(&mut renderer, picture, None, (w, h), false) == plain);
    }
}

#[test]
fn vit_skylt_ar_lagom_ljus_i_hdr() {
    let mut renderer = renderer();
    let mut all = Overlays::new();
    Overlay::new([0, 0], [64, 64], 256, &[255; 64 * 256]).unwrap().put(1, &mut all);
    renderer.set_overlays(Arc::new(all));
    for picture in [None, Some(colourful(hdr(64, 64, Transfer::Pq)))] {
        let seen = shown(&mut renderer, picture.as_ref(), None, (64, 64), true);
        assert!(seen.iter().flatten().all(|&v| (f64::from(v) - light::to_pq(203.0) * 1023.0).abs() < 1.1));
    }
}

#[test]
fn skarpan_som_beskriven() {
    let mut renderer = renderer();
    for depth in [8u8, 10] {
        let picture = waves(depth);
        for (times, sharpness) in SHARPNESSES {
            let (right, size, changed) = sharpened(&picture, times, sharpness);
            renderer.set_view(View { sharpness, ..View::default() }, 0);
            let (worst, mean) = apart(&shown(&mut renderer, Some(&picture), None, size, false), &right, 255.0);
            println!("{depth} bitar, {times} gånger större, skärpa {sharpness}: störst skillnad {worst:.2}, ändrade {changed}");
            assert!(worst < if depth > 8 { 1.1 } else { 0.55 } && mean.abs() < 0.05);
        }
    }
    for (depth, matrix) in [(8u8, Matrix::Bt709), (10, Matrix::Bt709), (10, Matrix::Rgb)] {
        let picture = edge(depth, matrix);
        let [plain, sharp] = [0.0, 2.0].map(|sharpness| {
            renderer.set_view(View { sharpness, ..View::default() }, 0);
            shown(&mut renderer, Some(&picture), None, (320, 180), false)[90 * 320..][..320].to_vec()
        });
        clearer(&plain, &sharp);
    }
}

#[test]
fn tittarens_tonkarta() {
    let mut renderer = renderer();
    for (curve, target) in [(Curve::Clip, 203.0), (Curve::Mobius, 100.0), (Curve::Reinhard, 400.0), (Curve::Hable, 203.0), (Curve::Bt2390, 600.0), (Curve::Bt2390, 203.0)] {
        for format in [Transfer::Pq, Transfer::Hlg].map(|t| hdr(320, 180, t)) {
            let (picture, mapping) = (colourful(format), Mapping { curve, target });
            renderer.set_view(View { mapping, ..View::default() }, 0);
            let plan = Plan::with(&format.colours(), false, mapping).unwrap();
            let right: Vec<_> = signals(&picture).into_iter().map(|s| plan.show(s)).collect();
            let (worst, mean) = apart(&shown(&mut renderer, Some(&picture), None, (320, 180), false), &right, 255.0);
            println!("{curve:?} till {target}: störst skillnad {worst:.2} av 255, i medel {mean:.3}");
            assert!(worst < 1.2 && mean.abs() < 0.05, "{curve:?}");
        }
    }
}

/// Dolby Vision is converted to HDR, and then to the screen, as in tests/gl.rs.
#[test]
fn dolby_vision_pa_bada_sorters_skarm() {
    let mut renderer = renderer();
    let mut seed = 21u64;
    let mut next = move |limit: usize| {
        seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        (seed >> 33) as usize % limit
    };
    let usual = colourful(hdr(320, 180, Transfer::Pq));
    let before = [false, true].map(|wide| shown(&mut renderer, Some(&usual), None, (320, 180), wide));
    for n in 0..7 {
        let told = match n { 0 => rpu::Told::usual(), 6 => rpu::Told::eight(true), _ => rpu::Told::random(&mut next) };
        let own = Arc::new(dolby::parse(&told.nal(), None).unwrap().dolby.unwrap());
        let mut format = hdr(320, 180, Transfer::Pq);
        format.colour = own.colour(hdr(320, 180, Transfer::Pq).colour);
        let picture = made(format, |plane, x, y| match plane {
            0 => (x * 7919 + y * 104_729) % 1024,
            1 => 362 + x * 300 / 160,
            _ => 362 + y * 300 / 90,
        });
        let picture = Arc::new(Picture { dolby: Some(own.clone()), ..(*picture).clone() });
        // The curves work with the picture's own numbers, also when it is ordinary HDR10.
        let mut raw = Picture::clone(&picture);
        raw.format.colour.matrix = Matrix::Ipt;
        for wide in [false, true] {
            let most = if wide { 1023.0 } else { 255.0 };
            let plan = Plan::new(&format.colour.resolved(180), wide);
            let right: Vec<_> = signals(&raw).into_iter().map(|s| own.show(s)).map(|s| plan.as_ref().map_or(s, |p| p.show(s))).collect();
            let shown = shown(&mut renderer, Some(&picture), None, (320, 180), wide);
            let mut far: Vec<f64> = shown.iter().flatten().zip(right.iter().flatten()).map(|(a, b)| (f64::from(*a) - b.clamp(0.0, 1.0) * most).abs()).collect();
            far.sort_by(f64::total_cmp);
            let part = |share: f64| far[(far.len() as f64 * share) as usize];
            println!("kurvor {n}, HDR ut {wide}: 98 % under {:.2}, 99,9 % under {:.2}, störst {:.2} av {most}", part(0.98), part(0.999), far[far.len() - 1]);
            // The curves in the test have jumps between the parts, and there the floats are not enough. The
            // ordinary ones have none.
            assert!(part(if matches!(n, 0 | 6) { 0.999 } else { 0.98 }) < if wide { 2.0 } else { 1.15 });
        }
        // An ordinary picture in between notices nothing.
        assert!([false, true].map(|wide| self::shown(&mut renderer, Some(&usual), None, (320, 180), wide)) == before);
    }
}

#[test]
fn figurer_av_musiken() {
    let mut renderer = renderer();
    figures(|figure| {
        renderer.set_figure(Some(Arc::new(figure)));
        shown(&mut renderer, None, None, (400, 200), false)
    });
    // A picture always goes first.
    let picture = colourful(format(64, 32, (0, 0)));
    let with = shown(&mut renderer, Some(&picture), None, (400, 200), false);
    renderer.set_figure(None);
    assert!(shown(&mut renderer, Some(&picture), None, (400, 200), false) == with);
    assert!(shown(&mut renderer, None, None, (400, 200), false).iter().all(|p| *p == [0; 3]));
}

/// The same stream decoded by the chip and by software, drawn by the same renderer.
#[test]
fn kretsens_ytor_ritas_som_minnet() {
    let mut renderer = renderer();
    let any = std::env::var_os("DOPE_NO_CARD").is_some();
    for (codec, encoder, pixels) in [(Codec::H264, "libx264", "yuv420p"), (Codec::Hevc, "libx265", "yuv420p"), (Codec::Hevc, "libx265", "yuv420p10le")] {
        let film = ffmpeg(&["-f", "lavfi", "-i", "testsrc2=size=1280x718:rate=25:duration=1", "-c:v", encoder, "-pix_fmt", pixels, "-f", "mpegts"], &[]);
        let decode = |choice: &Choice| {
            let mut demuxer = TsDemuxer::new();
            demuxer.push(&film);
            demuxer.finish();
            let mut decoder = Decoder::new(codec, &[]).unwrap();
            decoder.use_card(choice);
            let mut all = Vec::new();
            while let Some(packet) = demuxer.next_packet() {
                decoder.push(&packet);
                all.extend(std::iter::from_fn(|| decoder.next_picture(false)).map(Arc::new));
            }
            decoder.finish();
            all.extend(std::iter::from_fn(|| decoder.next_picture(true)).map(Arc::new));
            (all, decoder.news())
        };
        let (card, route) = decode(if any { &Choice::Yes } else { &Choice::Auto });
        let (memory, _) = decode(&Choice::No);
        assert_eq!((card.len(), memory.len()), (25, 25), "{route:?}");
        for (a, b) in card.iter().zip(&memory) {
            assert!(matches!(a.pixels, Pixels::Card { .. }), "{codec:?} {pixels}: {route:?}");
            for size in [(1280, 718), (1920, 1077), (640, 359)] {
                let (a, b) = (shown(&mut renderer, Some(a), None, size, false), shown(&mut renderer, Some(b), None, size, false));
                let far = a.iter().flatten().zip(b.iter().flatten()).map(|(a, b)| a.abs_diff(*b)).max().unwrap();
                assert!(far <= 1, "{codec:?} {pixels} {size:?}: {far}");
            }
        }
        println!("{codec:?} {pixels}: kretsens 25 bilder ritas som programvarans");
    }
}

/// Only a measurement, which is always printed.
#[test]
fn farten_i_4k() {
    let mut renderer = renderer();
    let ten = VideoFormat { depth: (10, 10), ..format(3840, 2160, (0, 0)) };
    for (name, format) in [("8 bitar", format(3840, 2160, (0, 0))), ("10 bitar", ten), ("PQ", hdr(3840, 2160, Transfer::Pq))] {
        let pictures = [colourful(format), colourful(format)];
        for (w, h) in [(3840, 2160), (1920, 1080), (1170, 658)] {
            let canvas = Canvas::new(&renderer, w, h, false).unwrap();
            let mut best = [f64::MAX; 2];
            for n in 0..12 {
                // The same picture twice: the second time it is already on the GPU.
                for best in &mut best {
                    let start = Instant::now();
                    // SAFETY: the surface is alive.
                    unsafe { renderer.draw(canvas.raw(), false, Some(&pictures[n % 2]), None) }.unwrap();
                    *best = best.min(start.elapsed().as_secs_f64() * 1000.0);
                }
            }
            println!("4K {name} till {w}x{h}: {:.1} ms med kopieringen, {:.1} ms utan", best[0], best[1]);
        }
    }
}
