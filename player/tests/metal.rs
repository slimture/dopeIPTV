//! Drawing with Metal, without a screen: the same reference as for OpenGL, and surfaces from
//! VideoToolbox against the same picture from memory.
#![cfg(target_vendor = "apple")]
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};
use dopeplayer::metal::{Canvas, Renderer};
use dopeplayer::text::Cue;
use dopeplayer::video::card::Choice;
use dopeplayer::video::{Decoder, Picture, Pixels, Transfer, VideoFormat};
use std::sync::Arc;
use std::time::Instant;

mod common;
#[path = "common/bild.rs"]
mod bild;
use bild::*;
#[path = "common/dolby.rs"]
mod rpu;
#[path = "common/ritaren.rs"]
mod ritaren;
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
