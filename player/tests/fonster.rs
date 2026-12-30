//! The right colors in the right place, in a window without a screen.
#![cfg(feature = "prov")]
#[allow(dead_code)]
#[path = "../src/prov/ui/mod.rs"]
mod ui;
#[allow(dead_code)]
#[path = "../src/prov/window.rs"]
mod window;

use dopeplayer::video::{Kind, Picture, Plane, VideoFormat};
use std::sync::Arc;
use window::Window;

fn picture(width: usize, height: usize, aspect: (u32, u32), yuv: [u8; 3]) -> Arc<Picture> {
    let plane = |stride: usize, rows: usize, value| Plane { data: vec![value; stride * rows], stride };
    Arc::new(Picture {
        format: VideoFormat { width, height, aspect, ..VideoFormat::default() },
        kind: Kind::I,
        pixels: [
            plane(width + 16, height, yuv[0]),
            plane(width / 2 + 8, height / 2, yuv[1]),
            plane(width / 2 + 8, height / 2, yuv[2]),
        ]
        .into(),
        pts: None,
        progressive: true,
        top_first: true,
        repeat_first: false,
        damaged: false,
        dolby: None,
    })
}

#[test]
fn farger_och_form() {
    // SAFETY: the test is alone in its process.
    unsafe {
        std::env::set_var("SDL_VIDEO_DRIVER", "dummy");
        std::env::set_var("SDL_RENDER_DRIVER", "software");
    }
    let mut window = Window::open("prov", 640, 360).unwrap();
    let near = |a: &[u8], b: [u8; 3]| a.iter().zip(b).all(|(a, b)| a.abs_diff(b) <= 4);
    // Pure red according to BT.601 and BT.709, and black borders around 4:3.
    for (picture, edge) in [
        (picture(720, 576, (4, 3), [81, 90, 240]), [0, 0, 0]),
        (picture(1280, 720, (16, 9), [63, 102, 240]), [255, 0, 0]),
    ] {
        window.show(&picture).unwrap();
        let (w, h, rgb) = window.pixels().unwrap();
        assert_eq!((w, h), (640, 360));
        let at = |x: usize, y: usize| &rgb[(y * w + x) * 3..][..3];
        assert!(near(at(320, 180), [255, 0, 0]), "mitten: {:?}", at(320, 180));
        assert!(near(at(70, 180), edge) && near(at(570, 180), edge), "kanten: {:?}", at(70, 180));
        assert!(near(at(90, 5), [255, 0, 0]) && near(at(550, 350), [255, 0, 0]));
    }
}

#[test]
#[ignore]
fn farten() {
    let picture = picture(1280, 720, (16, 9), [63, 102, 240]);
    let mut window = Window::open("prov", 1280, 720).unwrap();
    let start = std::time::Instant::now();
    for _ in 0..20 {
        window.show(&picture).unwrap();
    }
    println!("{:.1} ms per bild på skärmen", start.elapsed().as_secs_f64() * 50.0);
}
