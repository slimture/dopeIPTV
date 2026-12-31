//! Drawing with Direct3D 11, without a screen: the same reference as for OpenGL, and textures from another
//! GPU context against the same picture from memory.
#![cfg(windows)]
use dopeplayer::direct3d::{Canvas, Renderer};
use dopeplayer::text::Cue;
use dopeplayer::video::{Picture, Transfer, VideoFormat};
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

fn renderer() -> Renderer {
    Renderer::open().unwrap()
}

/// Draws on a new surface and reads it back, as red, green and blue.
fn shown(renderer: &mut Renderer, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>, (w, h): (usize, usize), wide: bool) -> Vec<[u16; 3]> {
    let canvas = Canvas::new(renderer, w, h, wide).unwrap();
    // Ten bits have red at the bottom, and eight have blue there.
    let (places, most) = if wide { ([0, 10, 20], 1023) } else { ([16, 8, 0], 255) };
    canvas.draw(renderer, wide, picture, text).unwrap().into_iter().map(|p| places.map(|s| (p >> s & most) as u16)).collect()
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
            for n in 0..4 {
                // The same picture twice: the second time it is already on the GPU.
                for best in &mut best {
                    let start = Instant::now();
                    canvas.draw(&mut renderer, false, Some(&pictures[n % 2]), None).unwrap();
                    *best = best.min(start.elapsed().as_secs_f64() * 1000.0);
                }
            }
            println!("4K {name} till {w}x{h}: {:.1} ms med kopieringen, {:.1} ms utan", best[0], best[1]);
        }
    }
}
