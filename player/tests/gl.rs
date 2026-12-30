//! The drawing with OpenGL, in Mesa's software without a screen: the same colors as a
//! computation on the processor, in all kinds of contexts that Qt can give us.
#![cfg(feature = "prov")]
use dopeplayer::draw::view::{View, Zoom};
use dopeplayer::draw::{font::Fonts, subtitles::Subtitles};
use dopeplayer::gl::{Overlay, Overlays, Renderer};
use dopeplayer::video::dolby;
use dopeplayer::video::light::{self, Plan};
use dopeplayer::video::tone::{Curve, Mapping};
use dopeplayer::video::{Colour, Matrix, Picture, Samples, Sampling, Transfer, VideoFormat};
use std::ffi::{CStr, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::Arc;

mod common;
#[path = "common/bild.rs"]
mod bild;
use bild::*;
#[path = "common/dolby.rs"]
mod rpu;
use common::ffmpeg;

#[link(name = "EGL")]
unsafe extern "C" {
    fn eglGetPlatformDisplay(platform: u32, native: *const c_void, attributes: *const isize) -> *mut c_void;
    fn eglInitialize(display: *mut c_void, major: *mut i32, minor: *mut i32) -> u32;
    fn eglBindAPI(api: u32) -> u32;
    fn eglCreateContext(d: *mut c_void, config: *const c_void, share: *const c_void, a: *const i32) -> *mut c_void;
    fn eglMakeCurrent(d: *mut c_void, draw: *const c_void, read: *const c_void, context: *mut c_void) -> u32;
    fn eglDestroyContext(d: *mut c_void, context: *mut c_void) -> u32;
    fn eglGetProcAddress(name: *const c_char) -> *const c_void;
}

const GL: u32 = 0x30a2;
const ES: u32 = 0x30a0;

fn address(name: &CStr) -> *const c_void {
    // SAFETY: a name with a terminating zero.
    unsafe { eglGetProcAddress(name.as_ptr()) }
}

/// Calls a function in OpenGL with integers and pointers.
macro_rules! gl {
    ($name:literal, $($arg:expr => $kind:ty),*) => {
        // SAFETY: the types follow the OpenGL description, and the context is current.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> u32>(address($name))($($arg),*) }
    };
}

/// As on a GPU, although this is the processor. The fast path is tested separately.
///
/// # Safety
/// A context is current.
unsafe fn careful() -> Renderer {
    // SAFETY: as above.
    let mut renderer = unsafe { Renderer::new(&address) }.unwrap();
    assert!(renderer.software(), "det här är Mesas programvara");
    renderer.set_software(false);
    renderer
}

struct Context(*mut c_void, *mut c_void);

impl Context {
    fn new(api: u32, version: (i32, i32), core: bool) -> Self {
        let attributes = [0x3098, version.0, 0x30fb, version.1, if core { 0x30fd } else { 0x3038 }, 1, 0x3038];
        // SAFETY: Mesa's mode without a screen, and the list ends with EGL_NONE.
        unsafe {
            let display = eglGetPlatformDisplay(0x31dd, null(), null());
            assert!(eglInitialize(display, null_mut(), null_mut()) != 0 && eglBindAPI(api) != 0);
            let context = eglCreateContext(display, null(), null(), attributes.as_ptr());
            assert!(eglMakeCurrent(display, null(), null(), context) != 0, "OpenGL {version:?}");
            Self(display, context)
        }
    }
}

impl Drop for Context {
    fn drop(&mut self) {
        // SAFETY: released once.
        unsafe {
            eglMakeCurrent(self.0, null(), null(), null_mut());
            eglDestroyContext(self.0, self.1);
        }
    }
}

/// A surface to draw on, with rows from the bottom up as in OpenGL.
struct Target {
    framebuffer: u32,
    size: (i32, i32),
}

impl Target {
    fn new(w: i32, h: i32) -> Self {
        Self::with(w, h, 0x8058)
    }

    fn with(w: i32, h: i32, kind: u32) -> Self {
        let (mut framebuffer, mut buffer) = (0, 0);
        gl!(c"glGenFramebuffers", 1 => i32, &mut framebuffer => *mut u32);
        gl!(c"glGenRenderbuffers", 1 => i32, &mut buffer => *mut u32);
        gl!(c"glBindRenderbuffer", 0x8d41 => u32, buffer => u32);
        gl!(c"glRenderbufferStorage", 0x8d41 => u32, kind => u32, w => i32, h => i32);
        gl!(c"glBindFramebuffer", 0x8d40 => u32, framebuffer => u32);
        gl!(c"glFramebufferRenderbuffer", 0x8d40 => u32, 0x8ce0 => u32, 0x8d41 => u32, buffer => u32);
        assert_eq!(gl!(c"glCheckFramebufferStatus", 0x8d40 => u32), 0x8cd5);
        Self { framebuffer, size: (w, h) }
    }

    /// The rows from the top, when the picture was drawn flipped.
    fn read(&self) -> Vec<[u8; 3]> {
        let (w, h) = self.size;
        let mut data = vec![0u8; (w * h * 4) as usize];
        gl!(c"glBindFramebuffer", 0x8d40 => u32, self.framebuffer => u32);
        gl!(c"glReadPixels", 0 => i32, 0 => i32, w => i32, h => i32, 0x1908 => u32, 0x1401 => u32, data.as_mut_ptr() => *mut u8);
        assert_eq!(gl!(c"glGetError",), 0);
        data.chunks_exact(w as usize * 4).rev().flat_map(|r| r.chunks_exact(4).map(|p| [p[0], p[1], p[2]])).collect()
    }
}

impl Target {
    /// The rows from the top, with ten bits per color.
    fn read_deep(&self) -> Vec<[u16; 3]> {
        let (w, h) = self.size;
        let mut data = vec![0u32; (w * h) as usize];
        gl!(c"glBindFramebuffer", 0x8d40 => u32, self.framebuffer => u32);
        gl!(c"glReadPixels", 0 => i32, 0 => i32, w => i32, h => i32, 0x1908 => u32, 0x8368 => u32, data.as_mut_ptr() => *mut u32);
        assert_eq!(gl!(c"glGetError",), 0);
        data.chunks_exact(w as usize).rev().flatten().map(|p| [0, 10, 20].map(|s| (p >> s & 1023) as u16)).collect()
    }
}

#[test]
fn samma_farger_som_standarden_i_alla_sammanhang() {
    for (api, version, core) in
        [(GL, (3, 0), false), (GL, (3, 3), true), (GL, (4, 1), true), (ES, (3, 0), false)]
    {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut renderer = unsafe { careful() };
        for (w, h) in [(720, 576), (1280, 720), (720, 576)] {
            let picture = picture(w, h, (0, 0));
            let target = Target::new(w as i32, h as i32);
            // What the host may have left behind.
            for state in [0x0be2, 0x0c11, 0x0b71] {
                gl!(c"glEnable", state => u32);
            }
            gl!(c"glScissor", 0 => i32, 0 => i32, 3 => i32, 3 => i32);
            gl!(c"glPixelStorei", 0x0cf4 => u32, 5 => i32);
            for _ in 0..2 {
                renderer.draw(Some(&picture), None, target.framebuffer, w as i32, h as i32, true);
            }
            let shown = target.read();
            let right = signals(&picture);
            let mut worst = 0f64;
            for (n, pixel) in shown.iter().enumerate() {
                let right = right[n].map(|v| (v * 255.0).clamp(0.0, 255.0));
                pixel.iter().zip(right).for_each(|(&a, b)| worst = worst.max((f64::from(a) - b).abs()));
            }
            println!("{version:?} {w}x{h}: störst skillnad {worst:.2} av 255");
            // Only the last rounding to a byte, and a little for the floats.
            assert!(worst < 0.52, "{worst}");
        }
    }
}

#[test]
fn form_storlek_och_tom_yta() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let black = |p: &[u8; 3]| p.iter().all(|&v| v == 0);
    // An all white picture in 4:3, to see the edges.
    let white = made(format(720, 576, (4, 3)), |plane, _, _| [235, 128, 128][plane]);
    for (w, h, across, down) in [(640, 360, 480, 360), (300, 900, 300, 225), (1920, 1080, 1440, 1080), (40, 30, 40, 30)] {
        let target = Target::new(w, h);
        renderer.draw(Some(&white), None, target.framebuffer, w, h, true);
        let shown = target.read();
        let lit = |p: &&[u8; 3]| p.iter().all(|&v| v >= 254);
        let row = &shown[(h / 2 * w) as usize..][..w as usize];
        assert_eq!(row.iter().filter(lit).count(), across, "{w}x{h}");
        assert_eq!(shown.chunks(w as usize).filter(|r| lit(&&r[w as usize / 2])).count(), down, "{w}x{h}");
        assert_eq!(shown.iter().filter(|p| black(p)).count(), (w * h) as usize - across * down);
        renderer.draw(None, None, target.framebuffer, w, h, true);
        assert!(target.read().iter().all(|p| black(p)));
    }
    // The right way up: the top of the picture is dark, the bottom bright.
    let slope = made(format(720, 576, (4, 3)), |plane, _, y| if plane == 0 { 16 + y * 219 / 576 } else { 128 });
    let target = Target::new(1440, 1080);
    renderer.draw(Some(&slope), None, target.framebuffer, 1440, 1080, true);
    let shown = target.read();
    let column: Vec<u8> = shown.iter().skip(700).step_by(1440).map(|p| p[1]).collect();
    let back = column.windows(2).map(|p| i32::from(p[0]) - i32::from(p[1])).max().unwrap();
    println!("största hack bakåt: {back}");
    // The curve overshoots a little at each step, and here the steps are one level high.
    assert!(column[0] < 5 && column[1079] > 250 && back <= 1, "förstoringen ska vara jämn");
    renderer.draw(Some(&slope), None, target.framebuffer, 1440, 1080, false);
    assert!(target.read()[700][1] > 250);
}

/// The same picture with ten bits.
fn deeper(picture: &Arc<Picture>) -> Arc<Picture> {
    let views = [0, 1, 2].map(|n| picture.plane(n));
    // With full range white is 1023. The zero of the chroma is always in the middle.
    let full = picture.format.colours().full_range;
    made(VideoFormat { depth: (10, 10), ..picture.format }, |n, x, y| match views[n].samples {
        Samples::U8(samples) => {
            let (value, zero) = (f64::from(samples[y * views[n].stride + x]), if n > 0 { 128.0 } else { 0.0 });
            (zero * 4.0 + (value - zero) * if full { 1023.0 / 255.0 } else { 4.0 }).round() as usize
        }
        Samples::U16(_) => unreachable!(),
    })
}

/// Without a GPU: the same colors as otherwise, and only the upscaling is simpler.
#[test]
fn processorns_snabba_vag_ger_samma_bild() {
    let tone = View { brightness: 0.1, contrast: 1.2, ..View::default() };
    let sharp = View { sharpness: 1.0, ..View::default() };
    let told = Arc::new(dolby::parse(&rpu::Told::usual().nal(), None).unwrap().dolby.unwrap());
    let mut deep = hdr(320, 180, Transfer::Pq);
    deep.colour = told.colour(Colour::default());
    let own = Arc::new(Picture { dolby: Some(told), ..(*colourful(deep)).clone() });
    let pictures: Vec<_> = cases().into_iter().map(|(name, format)| (name, colourful(format))).chain([("Dolby Vision", own)]).collect();
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let (mut slow, mut quick) = unsafe { (careful(), Renderer::new(&address).unwrap()) };
        assert!(quick.software() && !slow.software());
        // More choices than are saved, so the oldest are released and redone.
        for (name, picture) in pictures.iter().chain(pictures.iter().rev()) {
            for (what, view) in [("som den är", View::default()), ("ändrade färger", tone), ("skärpa", sharp)] {
                for (w, h) in [(320, 180), (200, 112), (640, 360)] {
                    let target = Target::new(w, h);
                    // The GPU downscales eight bits with ready-made intermediate sizes. With ten
                    // it computes the average, as the processor always does.
                    let finished = picture.dolby.is_none() && view.sharpness == 0.0;
                    let wider = (finished && w < 320 && picture.format.depth == (8, 8)).then(|| deeper(picture));
                    let drawn = |renderer: &mut Renderer, picture: &Arc<Picture>| {
                        renderer.set_view(view, 0);
                        renderer.draw(Some(picture), None, target.framebuffer, w, h, true);
                        target.read()
                    };
                    let (right, shown) = (drawn(&mut slow, wider.as_ref().unwrap_or(picture)), drawn(&mut quick, picture));
                    let far: Vec<i32> = right.iter().flatten().zip(shown.iter().flatten()).map(|(a, b)| (i32::from(*a) - i32::from(*b)).abs()).collect();
                    let (worst, mean) = (*far.iter().max().unwrap(), f64::from(far.iter().sum::<i32>()) / far.len() as f64);
                    println!("{version:?} {name}, {what}, {w}x{h}: störst skillnad {worst}, i medel {mean:.3}");
                    // The sharpness is always drawn in the careful way.
                    if w < 640 || view.sharpness > 0.0 {
                        // Mesa blends eight-bit color to whole steps, and half a step of blue becomes a whole one on the
                        // screen.
                        let most = if w == 320 && view.sharpness == 0.0 { 2 } else { 1 };
                        if picture.format.colours().transfer == Transfer::Sdr || picture.dolby.is_some() || view.sharpness > 0.0 {
                            assert!(worst <= most, "{name}, {what}, {w}x{h}: {worst}");
                        } else {
                            // In a strong pure color the darkest channel is so sensitive that half a
                            // rounding of fourteen bits gives up to seven steps, in 82 colors of a million.
                            let off = far.iter().filter(|&&v| v > most).count();
                            assert!(worst <= 8 && off * 5_000 <= far.len() && mean < 0.1, "{name}, {what}, {w}x{h}: {worst}, {off} av {}, {mean}", far.len());
                        }
                    }
                }
            }
        }
    }
}

/// Without a GPU the first picture on a surface decides whether it can be copied. Nobody may see it: every
/// picture is exactly the same, also when the picture does not fill the surface.
#[test]
fn bilden_ar_densamma_fran_den_forsta() {
    let two = [(0, 0), (64, 32)].map(|bars| colourful(format(320, 180, bars)));
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        for (w, h, turned) in [(320, 180, true), (320, 180, false), (400, 180, true), (320, 260, false)] {
            // SAFETY: the context is current.
            let mut renderer = unsafe { Renderer::new(&address) }.unwrap();
            let mut first: [Option<Vec<[u8; 3]>>; 2] = [None, None];
            // Eight bits, without opacity, ten bits and floating point: only some of them can be copied.
            let kinds: &[u32] = if api == ES { &[0x8058] } else { &[0x8058, 0x8051, 0x8059, 0x881a] };
            for &kind in kinds {
                let target = Target::with(w, h, kind);
                for n in 0..6 {
                    renderer.draw(Some(&two[n % 2]), None, target.framebuffer, w, h, turned);
                    let seen = target.read();
                    assert!(seen.iter().any(|p| *p != [0; 3]), "bild {n} är svart");
                    let right = first[n % 2].get_or_insert_with(|| seen.clone());
                    // More bits are rounded back to eight when they are read.
                    let far = right.iter().flatten().zip(seen.iter().flatten()).map(|(a, b)| a.abs_diff(*b)).max().unwrap();
                    assert!(far <= u8::from(kind == 0x8059 || kind == 0x881a), "{version:?} {kind:x} {w}x{h} {turned}: bild {n} skiljer {far}");
                }
            }
        }
    }
}

/// The first picture goes out whole, and then a few rows at a time. The pixels are the same all along,
/// also when the size and the picture change.
#[test]
fn nagra_rader_at_gangen_ger_samma_bild() {
    let pictures: Vec<_> = cases().into_iter().map(|(_, format)| colourful(format)).collect();
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut long = unsafe { Renderer::new(&address).unwrap() };
        for (w, h) in [(320, 180), (201, 113), (640, 360), (320, 20)] {
            let target = Target::new(w, h);
            for upwards in [true, false] {
                for turn in 0..16 {
                    let picture = Arc::new((*pictures[turn % pictures.len()]).clone());
                    // SAFETY: as above. This one only ever draws its first picture.
                    let mut fresh = unsafe { Renderer::new(&address).unwrap() };
                    let drawn = |renderer: &mut Renderer| {
                        renderer.draw(Some(&picture), None, target.framebuffer, w, h, upwards);
                        target.read()
                    };
                    assert!(drawn(&mut long) == drawn(&mut fresh), "{version:?}, bild {turn}, {w}x{h}, {upwards}");
                }
            }
        }
        assert_eq!(gl!(c"glGetError",), 0);
    }
}

/// Through the buffer the GPU must get exactly the same pixels as straight from memory, also when the
/// format changes between the pictures and when the texture already exists.
#[test]
fn bufferten_ger_samma_bild_som_minnet() {
    use dopeplayer::gl::BUFFERED;
    use std::sync::atomic::Ordering::Relaxed;
    let mut pictures: Vec<_> = cases().into_iter().map(|(name, format)| (name, colourful(format))).collect();
    pictures.extend(cases().into_iter().filter(|(_, format)| format.depth == (8, 8)).map(|(name, format)| (name, deeper(&colourful(format)))));
    let usual = BUFFERED.load(Relaxed);
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let (mut memory, mut buffer) = unsafe { (careful(), careful()) };
        let target = Target::new(320, 180);
        for (name, picture) in pictures.iter().flat_map(|p| [p, p]).chain(pictures.iter().rev()) {
            // A new picture every time, otherwise it is already on the GPU.
            let drawn = |renderer: &mut Renderer, on| {
                BUFFERED.store(on, Relaxed);
                renderer.draw(Some(&Arc::new((**picture).clone())), None, target.framebuffer, 320, 180, true);
                target.read()
            };
            assert!(drawn(&mut memory, false) == drawn(&mut buffer, true), "{version:?} {name}");
        }
        assert_eq!(gl!(c"glGetError",), 0);
    }
    BUFFERED.store(usual, Relaxed);
}

/// Mesa plays a weak GPU. Only when pictures are missed is it drawn more simply, and
/// then as on the processor.
#[test]
fn ett_svagt_grafikkort_far_det_enklare() {
    for (api, version, core) in [(GL, (3, 3), true), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let (mut weak, mut quick) = unsafe { (careful(), Renderer::new(&address).unwrap()) };
        let picture = colourful(format(1280, 720, (0, 0)));
        let target = Target::new(3840, 2160);
        let drawn = |renderer: &mut Renderer, times: usize, missed: u64| {
            for _ in 0..times {
                if missed > 0 {
                    renderer.missed(missed, 0.005);
                }
                renderer.draw(Some(&picture), None, target.framebuffer, 3840, 2160, true);
                gl!(c"glFinish",);
            }
            target.read()
        };
        let careful = drawn(&mut weak, 10, 0);
        assert!(!weak.eased(), "allt hinner ritas, om än långsamt");
        let simple = drawn(&mut weak, 10, 2);
        assert!(weak.eased(), "{version:?}");
        let far = |other: Vec<[u8; 3]>| simple.iter().flatten().zip(other.iter().flatten()).map(|(a, b)| a.abs_diff(*b)).max().unwrap();
        assert!(far(drawn(&mut quick, 1, 0)) <= 2 && simple != careful);
        assert!(!quick.eased(), "processorn har redan den snabba vägen");
        // Another size gets a new attempt with the careful one.
        let small = Target::new(1920, 1080);
        weak.draw(Some(&picture), None, small.framebuffer, 1920, 1080, true);
        assert!(!weak.eased());
    }
}

/// The fast upscaling is smooth, also with more bits than eight.
#[test]
fn processorns_forstoring_ar_jamn() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut quick = unsafe { Renderer::new(&address) }.unwrap();
    for depth in [8u8, 10] {
        let most = 1 << (depth - 8);
        let shape = VideoFormat { depth: (depth, depth), ..format(320, 180, (0, 0)) };
        let slope = made(shape, |plane, x, _| if plane == 0 { (16 + x * 219 / 319) * most } else { 128 * most });
        let target = Target::new(1920, 1080);
        quick.draw(Some(&slope), None, target.framebuffer, 1920, 1080, true);
        let shown = target.read();
        let row: Vec<i32> = shown[540 * 1920..][..1920].iter().map(|p| i32::from(p[1])).collect();
        assert!(row[0] <= 1 && row[1919] >= 254 && row.windows(2).all(|p| (-1..=2).contains(&(p[1] - p[0]))), "{depth} bitar");
        let far = row.iter().enumerate().map(|(x, &v)| (f64::from(v) - (((x as f64 + 0.5) / 6.0 - 0.5) / 319.0 * 255.0).clamp(0.0, 255.0)).abs()).fold(0.0, f64::max);
        println!("{depth} bitar: störst skillnad från en rak linje {far:.2}");
        assert!(far < 2.5);
    }
}

/// The viewer's choices: pixel by pixel where the picture does not change size.
#[test]
fn vridning_utsnitt_zoom_och_farger() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let (w, h) = (720usize, 576usize);
    let deep = VideoFormat { depth: (10, 10), ..format(w, h, (0, 0)) };
    let deep = made(deep, |plane, x, y| if plane == 0 { 64 + (x * 7919 + y * 104_729) % 880 } else { 300 + (x + y) / 3 });
    let own = View::default();
    let cut = [100, 60, 400, 300];
    let louder = View { brightness: 10.0, contrast: -20.0, saturation: 40.0, gamma: 15.0, ..own };
    for picture in [picture(w, h, (0, 0)), deep] {
        let right = signals(&picture);
        for (view, file) in [(own, 0), (own, 1), (own, 2), (View { turn: 1, ..own }, 2), (View { crop: Some(cut), ..own }, 0), (View { crop: Some(cut), ..louder }, 1), (louder, 0)] {
            let [cx, cy, cw, ch] = view.crop.unwrap_or([0, 0, w as u32, h as u32]).map(|v| v as usize);
            let turns = (view.turn + file) % 4;
            let (sw, sh) = if turns % 2 == 1 { (ch, cw) } else { (cw, ch) };
            let target = Target::new(sw as i32, sh as i32);
            renderer.set_view(view, file);
            renderer.draw(Some(&picture), None, target.framebuffer, sw as i32, sh as i32, true);
            let tone = view.tone(0.299, 0.114);
            let mut worst = 0f64;
            for (n, pixel) in target.read().iter().enumerate() {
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
            let most = if tone.is_some() || picture.format.depth.0 > 8 { 1.1 } else { 0.52 };
            assert!(worst < most, "{view:?} {file}: {worst:.2} av 255");
        }
    }
    // Double size is the middle of the picture on a surface twice as large.
    let picture = picture(w, h, (0, 0));
    let (large, small) = (Target::new(1440, 1152), Target::new(720, 576));
    renderer.set_view(own, 0);
    renderer.draw(Some(&picture), None, large.framebuffer, 1440, 1152, true);
    renderer.set_view(View { zoom: Zoom::Times(2.0), ..own }, 0);
    renderer.draw(Some(&picture), None, small.framebuffer, 720, 576, true);
    let large = large.read();
    let differ = |(n, p): (usize, &[u8; 3])| {
        let q = large[(288 + n / 720) * 1440 + 360 + n % 720];
        p.iter().zip(q).any(|(a, b)| a.abs_diff(b) > 1)
    };
    assert_eq!(small.read().iter().enumerate().filter(|p| differ(*p)).count(), 0);
}

#[test]
fn undertexten_ligger_ratt_over_bilden() {
    let cue = |text: &str, start: i64| {
        let mut cues = dopeplayer::text::file(format!("1\n00:00:00,000 --> 00:00:09,000\n{text}\n").as_bytes());
        cues[0].start = start;
        Arc::new(cues)
    };
    for (api, version, core) in
        [(GL, (3, 0), false), (GL, (3, 3), true), (GL, (4, 1), true), (ES, (3, 0), false)]
    {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut renderer = unsafe { careful() };
        // The picture is 1200 wide in the middle of the surface.
        let picture = picture(720, 576, (4, 3));
        let (w, h) = (1400usize, 900usize);
        let target = Target::new(w as i32, h as i32);
        let mut painter = Subtitles::new(Fonts::system().unwrap());
        for (text, turned) in [("Hej på dig", true), ("<i>En</i> annan\nmed två rader", true), ("En annan\nmed två rader", false)] {
            let cues = cue(text, 0);
            renderer.draw(Some(&picture), None, target.framebuffer, w as i32, h as i32, turned);
            let plain = target.read();
            renderer.draw(Some(&picture), Some(&cues), target.framebuffer, w as i32, h as i32, turned);
            renderer.draw(Some(&picture), Some(&cues), target.framebuffer, w as i32, h as i32, turned);
            let shown = target.read();
            assert_eq!(renderer.text_error(), None);
            painter.draw(&cues.iter().collect::<Vec<_>>(), 1200, h);
            let (mut worst, mut covered) = (0, 0);
            for (n, (new, old)) in shown.iter().zip(&plain).enumerate() {
                let (x, y) = (n % w, n / w);
                let y = if turned { y } else { h - 1 - y };
                let over = match x.checked_sub(100).filter(|&x| x < 1200) {
                    Some(x) => &painter.canvas.pixels[(y * 1200 + x) * 4..][..4],
                    None => &[0; 4],
                };
                covered += usize::from(over[3] > 0);
                for c in 0..3 {
                    let right = i32::from(over[c]) + (i32::from(old[c]) * (255 - i32::from(over[3])) + 127) / 255;
                    worst = worst.max((i32::from(new[c]) - right).abs());
                }
            }
            assert!(covered > 3000 && worst <= 1, "{version:?} {text}: {covered} punkter, skillnad {worst}");
            // And gone again when it has ended.
            renderer.draw(Some(&picture), None, target.framebuffer, w as i32, h as i32, turned);
            assert!(target.read() == plain);
        }
    }
}

#[test]
fn fler_bitar_och_hdr_som_standarderna() {
    let cases = cases();
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut renderer = unsafe { careful() };
        let target = Target::new(320, 180);
        // In both directions, so that nothing is left from the format before.
        for (name, format) in cases.iter().chain(cases.iter().rev()) {
            let picture = colourful(*format);
            renderer.draw(Some(&picture), None, target.framebuffer, 320, 180, true);
            let plan = Plan::new(&format.colour.resolved(180), false);
            let right: Vec<_> = signals(&picture).into_iter().map(|s| plan.as_ref().map_or(s, |p| p.show(s))).collect();
            let (worst, mean) = apart(&target.read(), &right, 255.0);
            println!("{version:?} {name}: störst skillnad {worst:.2} av 255, i medel {mean:.3}");
            let dithered = plan.is_some() || format.depth.1 > 8;
            assert!(worst < if dithered { 1.1 } else { 0.52 } && mean.abs() < 0.05, "{name}");
        }
        // The viewer's tone map, and back to the usual one.
        for (curve, target_light) in [(Curve::Clip, 203.0), (Curve::Mobius, 100.0), (Curve::Reinhard, 400.0), (Curve::Hable, 203.0), (Curve::Bt2390, 600.0), (Curve::Bt2390, 203.0)] {
            for format in [cases[11].1, cases[12].1] {
                let (picture, mapping) = (colourful(format), Mapping { curve, target: target_light });
                renderer.set_view(View { mapping, ..View::default() }, 0);
                renderer.draw(Some(&picture), None, target.framebuffer, 320, 180, true);
                let plan = Plan::with(&format.colour.resolved(180), false, mapping).unwrap();
                let right: Vec<_> = signals(&picture).into_iter().map(|s| plan.show(s)).collect();
                let (worst, mean) = apart(&target.read(), &right, 255.0);
                println!("{version:?} {curve:?} till {target_light}: störst skillnad {worst:.2} av 255, i medel {mean:.3}");
                assert!(worst < 1.2 && mean.abs() < 0.05, "{curve:?}");
            }
        }
    }
}

#[test]
fn utjamningen_visar_det_som_ligger_mellan_stegen() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let (w, h) = (1024, 64);
    // A very weak gradient: 64 of the 1024 steps of ten bits.
    let slope = made(VideoFormat { depth: (10, 10), ..format(w, h, (0, 0)) }, |plane, x, _| if plane == 0 { 400 + x / 16 } else { 512 });
    let target = Target::new(w as i32, h as i32);
    renderer.draw(Some(&slope), None, target.framebuffer, w as i32, h as i32, true);
    let (shown, right) = (target.read(), signals(&slope));
    for x in (0..w).step_by(16) {
        let mean = (0..256).map(|n| f64::from(shown[n / 16 * w + x + n % 16][1])).sum::<f64>() / 256.0;
        assert!((mean - right[x][1] * 255.0).abs() < 0.03, "{x}: {mean} och {}", right[x][1] * 255.0);
    }
}

#[test]
fn forminskad_ar_medelvardet() {
    let _context = Context::new(ES, (3, 0), false);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let picture = colourful(VideoFormat { depth: (10, 10), sampling: Sampling::C444, ..format(960, 540, (0, 0)) });
    let whole = numbers(&picture, 0).0;
    // The color is just large enough that nothing is clipped.
    let grey = made(VideoFormat { sampling: Sampling::Mono, ..picture.format }, |_, x, y| whole[y * 960 + x] as usize);
    let right = signals(&grey);
    for (w, h) in [(480, 270), (384, 216), (160, 90)] {
        let target = Target::new(w, h);
        renderer.draw(Some(&grey), None, target.framebuffer, w, h, true);
        let step = 960.0 / f64::from(w);
        let mean = |x: i32, y: i32| {
            let share = |n: i32, p: usize| (f64::from(n + 1) * step).min(p as f64 + 1.0) - (f64::from(n) * step).max(p as f64);
            let range = |n: i32| (f64::from(n) * step) as usize..(f64::from(n + 1) * step).ceil() as usize;
            range(y).flat_map(|b| range(x).map(move |a| (a, b))).map(|(a, b)| right[b * 960 + a][1] * share(x, a) * share(y, b)).sum::<f64>() / step / step
        };
        let right: Vec<_> = (0..h).flat_map(|y| (0..w).map(move |x| (x, y))).map(|(x, y)| [mean(x, y); 3]).collect();
        let (worst, middle) = apart(&target.read(), &right, 255.0);
        println!("till {w}x{h}: störst skillnad {worst:.2}, i medel {middle:.3}");
        assert!(worst < 1.02 && middle.abs() < 0.05);
    }
}

/// The same film and size as `visning_metall` compares with Metal. OpenGL downscales eight bits with
/// ready-made intermediate sizes, and ten bits with the average, which Metal always computes.
#[test]
fn atta_bitar_forminskas_mindre_noga_an_tio() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let (w, h, high) = (700, 500, 393);
    let film = ffmpeg(&["-f", "lavfi", "-i", "testsrc2=s=1280x718:r=1:d=1,format=yuv420p", "-c:v", "libx264", "-qp", "12", "-preset", "ultrafast", "-f", "h264"], &[]);
    let raw = ffmpeg(&["-i", "pipe:0", "-f", "rawvideo", "-pix_fmt", "yuv420p"], &film);
    let start = [0, 1280 * 718, 1280 * 718 * 5 / 4];
    let colour = Colour { matrix: Matrix::Bt709, ..Colour::default() };
    let shape = VideoFormat { colour, ..format(1280, 718, (0, 0)) };
    let picture = made(shape, |n, x, y| raw[start[n] + y * if n == 0 { 1280 } else { 640 } + x].into());
    // What one step in each plane gives on the screen, according to the standard.
    let four = made(VideoFormat { sampling: Sampling::C444, width: 4, height: 2, ..shape }, |n, x, _| if x == n + 1 { 129 } else { 128 });
    let four = signals(&four);
    let planes = [0, 1, 2].map(|n| numbers(&picture, n).0);
    // The average of what fits, computed in the plane's own samples. The chroma is half a sample to the
    // left.
    let mean = |n: usize, x: i32, y: i32| {
        let (part, aside) = if n == 0 { (1.0, 0.0) } else { (2.0, 0.25) };
        let (wide, tall) = (1280.0 / part, 718.0 / part);
        // At least one whole sample, as the renderer does.
        let range = |n: i32, step: f64, aside: f64| {
            let (middle, half) = ((f64::from(n) + 0.5) * step + aside, step.max(1.0) / 2.0);
            (middle - half, middle + half)
        };
        let (across, down) = (range(x, wide / f64::from(w), aside), range(y, tall / f64::from(high), 0.0));
        let (mut sum, mut whole) = (0.0, 0.0);
        for b in down.0.max(0.0) as usize..down.1.ceil() as usize {
            for a in across.0.max(0.0) as usize..across.1.ceil() as usize {
                let share = |(from, to): (f64, f64), p: usize| (to.min(p as f64 + 1.0) - from.max(p as f64)).max(0.0);
                let much = share(across, a) * share(down, b);
                sum += much * planes[n][b.min(tall as usize - 1) * wide as usize + a.min(wide as usize - 1)];
                whole += much;
            }
        }
        sum / whole - 128.0
    };
    let right: Vec<[f64; 3]> = (0..high).flat_map(|y| (0..w).map(move |x| (x, y))).map(|(x, y)| {
        let means = [0, 1, 2].map(|n| mean(n, x, y));
        [0, 1, 2].map(|c| four[0][c] + (0..3).map(|n| means[n] * (four[n + 1][c] - four[0][c])).sum::<f64>())
    }).collect();
    let mut drawn = |picture: &Arc<Picture>| {
        let target = Target::new(w, h);
        renderer.draw(Some(picture), None, target.framebuffer, w, h, true);
        let all = target.read();
        let top = all.chunks_exact(w as usize).position(|row| row.iter().any(|p| *p != [0; 3])).unwrap();
        all[top * w as usize..][..(w * high) as usize].to_vec()
    };
    let (eight, ten) = (drawn(&picture), drawn(&deeper(&picture)));
    let far = |shown: &[[u8; 3]]| {
        let all: Vec<f64> = shown.iter().flatten().zip(right.iter().flatten()).map(|(a, b)| (f64::from(*a) - b.clamp(0.0, 1.0) * 255.0).abs()).collect();
        (all.iter().copied().fold(0.0, f64::max), all.iter().sum::<f64>() / all.len() as f64, all.iter().filter(|v| **v > 3.0).count())
    };
    let (a, b) = (far(&eight), far(&ten));
    println!("mot medelvärdet, störst/i medel/över tre steg: åtta bitar {a:.2?}, tio bitar {b:.2?}");
    let between = eight.iter().flatten().zip(ten.iter().flatten()).map(|(a, b)| a.abs_diff(*b));
    println!("åtta mot tio bitar: störst {}, {} byte skiljer", between.clone().max().unwrap(), between.filter(|v| *v > 0).count());
    assert!(b.0 < 1.5 && a.0 > 30.0);
}

#[test]
fn skarm_som_tar_emot_hdr() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let target = Target::with(320, 180, 0x8059);
    for (name, format) in [("PQ", hdr(320, 180, Transfer::Pq)), ("HLG", hdr(320, 180, Transfer::Hlg)), ("vanlig", format(320, 180, (0, 0)))] {
        let picture = colourful(format);
        renderer.set_hdr(true);
        renderer.draw(Some(&picture), None, target.framebuffer, 320, 180, true);
        let plan = Plan::new(&format.colour.resolved(180), true);
        let right: Vec<_> = signals(&picture).into_iter().map(|s| plan.as_ref().map_or(s, |p| p.show(s))).collect();
        let (worst, mean) = apart(&target.read_deep(), &right, 1023.0);
        println!("{name} till HDR: störst skillnad {worst:.2} av 1023, i medel {mean:.3}");
        // Mesa's powers are not exact, and PQ is sensitive to that.
        assert!(worst < 2.0 && mean.abs() < 0.2, "{name}");
    }
    // Ordinary white ends up at 203 cd/m², and back on an ordinary screen everything is as before.
    let white = made(format(320, 180, (0, 0)), |plane, _, _| [235, 128, 128][plane]);
    renderer.draw(Some(&white), None, target.framebuffer, 320, 180, true);
    assert!(target.read_deep().iter().flatten().all(|&v| (f64::from(v) - light::to_pq(203.0) * 1023.0).abs() < 1.1));
    renderer.set_hdr(false);
    renderer.draw(Some(&white), None, target.framebuffer, 320, 180, true);
    assert!(target.read_deep().iter().flatten().all(|&v| v >= 1022));
}

/// Dolby Vision is converted to HDR, and then to the screen, like everything else.
#[test]
fn dolby_vision_pa_bada_sorters_skarm() {
    let mut seed = 21u64;
    let mut next = move |limit: usize| {
        seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        (seed >> 33) as usize % limit
    };
    let all: Vec<_> = (0..7).map(|n| match n { 0 => rpu::Told::usual(), 6 => rpu::Told::eight(true), _ => rpu::Told::random(&mut next) }).collect();
    let all: Vec<_> = all.iter().map(|t| Arc::new(dolby::parse(&t.nal(), None).unwrap().dolby.unwrap())).collect();
    let usual = colourful(hdr(320, 180, Transfer::Pq));
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut renderer = unsafe { careful() };
        let (flat, deep) = (Target::new(320, 180), Target::with(320, 180, 0x8059));
        for (n, own) in all.iter().enumerate() {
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
                renderer.set_hdr(wide);
                let (target, most) = if wide { (&deep, 1023.0) } else { (&flat, 255.0) };
                renderer.draw(Some(&picture), None, target.framebuffer, 320, 180, true);
                let plan = Plan::new(&format.colour.resolved(180), wide);
                let right: Vec<_> = signals(&raw).into_iter().map(|s| own.show(s)).map(|s| plan.as_ref().map_or(s, |p| p.show(s))).collect();
                let shown: Vec<[f64; 3]> = if wide { target.read_deep().iter().map(|p| p.map(f64::from)).collect() } else { target.read().iter().map(|p| p.map(f64::from)).collect() };
                let mut far: Vec<f64> = shown.iter().flatten().zip(right.iter().flatten()).map(|(a, b)| (a - b.clamp(0.0, 1.0) * most).abs()).collect();
                far.sort_by(f64::total_cmp);
                let part = |share: f64| far[(far.len() as f64 * share) as usize];
                println!("{version:?} kurvor {n}, HDR ut {wide}: 98 % under {:.2}, 99,9 % under {:.2}, störst {:.2} av {most}", part(0.98), part(0.999), far[far.len() - 1]);
                // The curves in the test have jumps between the parts, and there the floats are not enough. The usual
                // ones have none.
                assert!(part(if matches!(n, 0 | 6) { 0.999 } else { 0.98 }) < if wide { 2.0 } else { 1.1 });
                // An ordinary picture in between must not notice anything.
                renderer.draw(Some(&usual), None, target.framebuffer, 320, 180, true);
            }
        }
        renderer.set_hdr(false);
        renderer.draw(Some(&usual), None, flat.framebuffer, 320, 180, true);
        let plan = Plan::new(&usual.format.colour.resolved(180), false).unwrap();
        let right: Vec<_> = signals(&usual).into_iter().map(|s| plan.show(s)).collect();
        assert!(apart(&flat.read(), &right, 255.0).0 < 1.1);
    }
}

/// The curves, the HLG OOTF and the color spaces against zimg, which ffmpeg has in zscale.
#[test]
fn ljuset_ar_som_zimg() {
    let steps: Vec<f64> = (0..12).map(|n| f64::from(n) / 11.0).collect();
    let signals: Vec<[f64; 3]> = (0..1728).map(|n| [steps[n / 144], steps[n / 12 % 12], steps[n % 12]]).collect();
    let input: Vec<u8> = [1, 2, 0].iter().flat_map(|&c| signals.iter().map(move |s| s[c] as f32)).flat_map(f32::to_le_bytes).collect();
    for (transfer, name) in [(Transfer::Pq, "smpte2084"), (Transfer::Hlg, "arib-std-b67")] {
        let filter = format!("zscale=min=gbr:m=gbr:rin=full:r=full:pin=bt2020:p=bt709:tin={name}:t=linear:npl=203:agamma=false");
        let out = ffmpeg(&["-f", "rawvideo", "-pix_fmt", "gbrpf32le", "-s", "48x36", "-i", "pipe:0", "-vf", &filter, "-f", "rawvideo", "-pix_fmt", "gbrpf32le"], &input);
        let theirs: Vec<f64> = out.chunks_exact(4).map(|b| f64::from(f32::from_le_bytes(b.try_into().unwrap()))).collect();
        let plan = Plan::new(&hdr(48, 36, transfer).colour, false).unwrap();
        let mut worst = 0f64;
        for (n, signal) in signals.iter().enumerate() {
            let mut light = signal.map(|v| plan.decode(v));
            if plan.scene {
                let whole = 0.2627 * light[0] + 0.6780 * light[1] + 0.0593 * light[2];
                light = light.map(|v| v * light::SCENE_PEAK * whole.powf(light::SCENE));
            }
            for (plane, row) in [1, 2, 0].into_iter().enumerate() {
                let ours: f64 = (0..3).map(|i| plan.gamut[row][i] * light[i]).sum();
                let top = light.into_iter().fold(0.01, f64::max);
                worst = worst.max((ours - theirs[plane * 1728 + n]).abs() / top);
            }
        }
        println!("{name}: störst skillnad {:.3} % av ljuset", worst * 100.0);
        assert!(worst < 0.002, "{name}");
    }
}

/// The sharpness pixel by pixel, against `sharpened`.
#[test]
fn skarpan_som_beskriven() {
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut renderer = unsafe { careful() };
        for depth in [8u8, 10] {
            let picture = waves(depth);
            for (times, sharpness) in SHARPNESSES {
                let (right, (w, h), changed) = sharpened(&picture, times, sharpness);
                let target = Target::new(w as i32, h as i32);
                renderer.set_view(View { sharpness, ..View::default() }, 0);
                renderer.draw(Some(&picture), None, target.framebuffer, w as i32, h as i32, true);
                let (worst, mean) = apart(&target.read(), &right, 255.0);
                println!("{version:?} {depth} bitar, {times} gånger större, skärpa {sharpness}: störst skillnad {worst:.2}, ändrade {changed}");
                assert!(worst < if depth > 8 { 1.1 } else { 0.55 } && mean.abs() < 0.05);
                assert_eq!(changed > w * h / 10, sharpness > 0.0);
            }
        }
    }
}

/// Downscaled: even areas are untouched, the edges clearer, and nothing changes in the color.
#[test]
fn skarpan_i_en_forminskad_bild() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    for (depth, matrix) in [(8u8, Matrix::Bt709), (10, Matrix::Bt709), (10, Matrix::Rgb)] {
        let picture = edge(depth, matrix);
        let target = Target::new(320, 180);
        let [plain, sharp] = [0.0, 2.0].map(|sharpness| {
            renderer.set_view(View { sharpness, ..View::default() }, 0);
            renderer.draw(Some(&picture), None, target.framebuffer, 320, 180, true);
            target.read()[90 * 320..][..320].iter().map(|p| p.map(u16::from)).collect()
        });
        clearer(&plain, &sharp);
    }
}

/// With PROVA_FART: how long a 4K picture takes, from memory to finished surface.
#[test]
fn farten_i_4k() {
    if std::env::var_os("PROVA_FART").is_none() {
        return;
    }
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    renderer.set_software(std::env::var_os("PROVA_SNABB").is_some());
    let eight = VideoFormat { depth: (8, 8), colour: Colour::default(), ..hdr(3840, 2160, Transfer::Sdr) };
    let ten = VideoFormat { depth: (10, 10), ..eight };
    let kinds = [("8 bitar", eight), ("10 bitar", ten), ("PQ", hdr(3840, 2160, Transfer::Pq)), ("HLG", hdr(3840, 2160, Transfer::Hlg))];
    for (w, h) in [(3840, 2160), (1920, 1080)] {
        let target = Target::new(w, h);
        for (name, format, sharpness) in kinds.into_iter().flat_map(|(n, f)| [(n, f, 0.0), (n, f, 1.0)]) {
            renderer.set_view(View { sharpness, ..View::default() }, 0);
            let pictures = [colourful(format), colourful(format)];
            let [mut whole, mut upload] = [f64::MAX; 2];
            for n in 0..6 {
                let start = std::time::Instant::now();
                renderer.draw(Some(&pictures[n % 2]), None, target.framebuffer, w, h, true);
                gl!(c"glFinish",);
                whole = whole.min(start.elapsed().as_secs_f64());
                let start = std::time::Instant::now();
                renderer.draw(Some(&pictures[n % 2]), None, target.framebuffer, w, h, true);
                gl!(c"glFinish",);
                upload = upload.min(start.elapsed().as_secs_f64());
            }
            let start = std::time::Instant::now();
            (0..5).for_each(|_| drop(std::hint::black_box(pictures[0].plain())));
            let plain = start.elapsed().as_secs_f64() / 5.0;
            println!("4K {name}, skärpa {sharpness}, till {w}x{h}: {:.1} ms, varav uppladdning {:.1}; till åtta bitar {:.1}", whole * 1e3, (whole - upload) * 1e3, plain * 1e3);
        }
    }
}

#[test]
fn programmets_bilder_ligger_overst_punkt_for_punkt() {
    for (api, version, core) in [(GL, (3, 0), false), (GL, (3, 3), true), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut renderer = unsafe { careful() };
        let (w, h) = (641usize, 363usize);
        let target = Target::new(w as i32, h as i32);
        let picture = picture(720, 576, (4, 3));
        // Number 2 is below number 9, and two stick out of the surface.
        let signs = [(2, [30, 20], (200, 99)), (9, [100, 50], (301, 77)), (10, [-20, -9], (50, 40)), (11, [600, 340], (90, 60))];
        for (picture, turned) in [(Some(&picture), true), (Some(&picture), false), (None, true), (None, false)] {
            // The viewer's choices apply to the picture but not to the signs.
            let view = View { zoom: Zoom::Times(0.8), saturation: -50.0, ..View::default() };
            renderer.set_view(view, 1);
            renderer.set_overlays(Arc::default());
            renderer.draw(picture, None, target.framebuffer, w as i32, h as i32, turned);
            let plain = target.read();
            let mut right: Vec<[f64; 3]> = plain.iter().map(|p| p.map(f64::from)).collect();
            let mut all = Overlays::new();
            for (id, at, size) in signs {
                let (overlay, pixels) = sign(at, size, id as usize);
                overlay.put(id, &mut all);
                for (n, p) in pixels.chunks_exact(4).enumerate() {
                    let (x, y) = (at[0] + (n % size.0) as i32, at[1] + (n / size.0) as i32);
                    if (0..w as i32).contains(&x) && (0..h as i32).contains(&y) {
                        let y = if turned { y as usize } else { h - 1 - y as usize };
                        let under = &mut right[y * w + x as usize];
                        *under = [0, 1, 2].map(|c| f64::from(p[2 - c]) + under[c] * (1.0 - f64::from(p[3]) / 255.0));
                    }
                }
            }
            let before = renderer.overlay_uploads();
            renderer.set_overlays(Arc::new(all.clone()));
            for _ in 0..3 {
                renderer.draw(picture, None, target.framebuffer, w as i32, h as i32, turned);
            }
            let shown = target.read();
            let worst = shown.iter().zip(&right).flat_map(|(a, b)| [0, 1, 2].map(|c| (f64::from(a[c]) - b[c]).abs())).fold(0.0, f64::max);
            assert!(worst <= 1.6, "{version:?} {turned}: skillnad {worst}"); // Rounded after each layer.
            assert_eq!(renderer.overlay_uploads() - before, 4);
            // The same content in a new place is not sent again, and new content only by itself.
            sign([5, 5], (200, 99), 2).0.put(2, &mut all);
            sign([100, 50], (301, 77), 77).0.put(9, &mut all);
            renderer.set_overlays(Arc::new(all));
            renderer.draw(picture, None, target.framebuffer, w as i32, h as i32, turned);
            assert_eq!(renderer.overlay_uploads() - before, 5);
            renderer.set_overlays(Arc::default());
            renderer.draw(picture, None, target.framebuffer, w as i32, h as i32, turned);
            assert!(target.read() == plain);
        }
    }
}

#[test]
fn vit_skylt_ar_lagom_ljus_i_hdr() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let target = Target::with(64, 64, 0x8059);
    let mut all = Overlays::new();
    Overlay::new([0, 0], [64, 64], 256, &[255; 64 * 256]).unwrap().put(1, &mut all);
    renderer.set_overlays(Arc::new(all));
    renderer.set_hdr(true);
    for picture in [None, Some(colourful(hdr(64, 64, Transfer::Pq)))] {
        renderer.draw(picture.as_ref(), None, target.framebuffer, 64, 64, true);
        assert!(target.read_deep().iter().flatten().all(|&v| (f64::from(v) - light::to_pq(203.0) * 1023.0).abs() < 1.1));
    }
}

#[test]
fn orimliga_skyltar_nekas() {
    let data = [0; 64];
    for (size, stride) in [([0, 4], 16), ([4, -1], 16), ([4, 4], 15), ([4, 5], 16), ([4, 4], -16), ([i32::MAX, 1], i32::MAX), ([1, 16385], 4)] {
        assert!(Overlay::new([0, 0], size, stride, &data).is_none(), "{size:?} {stride}");
    }
    // The last row needs nothing after it.
    assert!(Overlay::new([i32::MAX, i32::MIN], [2, 3], 28, &data).is_some());
}

/// Through C, while another thread changes the sign all the time.
#[test]
fn en_annan_trad_andrar_medan_det_ritas() {
    unsafe extern "C" {
        fn dope_new(device: *const c_char) -> *mut c_void;
        fn dope_free(player: *mut c_void);
        fn dope_overlay(player: *mut c_void, id: i32, x: i32, y: i32, w: i32, h: i32, stride: i32, pixels: *const u8) -> i32;
        fn dope_gl_new(get: extern "C" fn(*mut c_void, *const c_char) -> *const c_void, user: *mut c_void, error: *mut c_char, size: usize) -> *mut c_void;
        fn dope_gl_draw(gl: *mut c_void, player: *mut c_void, framebuffer: u32, w: i32, h: i32, turned: i32);
        fn dope_gl_free(gl: *mut c_void);
    }
    extern "C" fn get(_: *mut c_void, name: *const c_char) -> *const c_void {
        // SAFETY: a name with a terminating zero.
        unsafe { eglGetProcAddress(name) }
    }
    use std::sync::atomic::{AtomicBool, Ordering};
    struct Shared(*mut c_void);
    // SAFETY: the header file promises that other threads may call.
    unsafe impl Sync for Shared {}
    let _context = Context::new(GL, (3, 3), true);
    let target = Target::new(200, 100);
    // SAFETY: according to the header file, and everything is released last.
    unsafe {
        let shared = Shared(dope_new(c"finnsinte".as_ptr()));
        let gl = dope_gl_new(get, null_mut(), null_mut(), 0);
        assert!(!gl.is_null());
        let done = AtomicBool::new(false);
        let (shared, done) = (&shared, &done);
        std::thread::scope(|scope| {
            scope.spawn(move || {
                for n in 0u32.. {
                    if done.load(Ordering::Relaxed) {
                        break;
                    }
                    // A single color at a time, in two sizes, and sometimes none at all.
                    let (value, w) = ((n % 200 + 50) as u8, if n % 3 == 0 { 200 } else { 160 });
                    let pixels: Vec<u8> = [value, value, value, 255].repeat(w * 100);
                    let pointer = if n % 7 == 0 { null() } else { pixels.as_ptr() };
                    assert_eq!(dope_overlay(shared.0, 1, 0, 0, w as i32, 100, w as i32 * 4, pointer), 0);
                }
            });
            let mut colours = std::collections::HashSet::new();
            for _ in 0..400 {
                dope_gl_draw(gl, shared.0, target.framebuffer, 200, 100, 1);
                let shown = target.read();
                let first = shown[0];
                assert!(shown.chunks(200).all(|r| r[..160].iter().all(|p| *p == first)), "två skyltar i samma bild");
                colours.insert(first);
            }
            done.store(true, Ordering::Relaxed);
            assert!(colours.len() > 5, "{colours:?}");
        });
        dope_gl_free(gl);
        dope_free(shared.0);
    }
}

/// The music as a figure: in the right place, in the right color and with the right height, in all
/// contexts.
#[test]
fn figurer_av_musiken() {
    use dopeplayer::draw::figure::{Figure, Kind};
    for (api, version, core) in [(GL, (3, 0), false), (GL, (4, 1), true), (ES, (3, 0), false)] {
        let _context = Context::new(api, version, core);
        // SAFETY: the context is current.
        let mut renderer = unsafe { careful() };
        let target = Target::new(400, 200);
        figures(|figure| {
            renderer.set_figure(Some(Arc::new(figure)));
            renderer.draw(None, None, target.framebuffer, 400, 200, true);
            target.read().into_iter().map(|p| p.map(u16::from)).collect()
        });
        // A picture always takes precedence.
        let picture = colourful(format(64, 32, (0, 0)));
        renderer.set_figure(Some(Arc::new(Figure { kind: Kind::Spectrum, width: 1, height: 1, data: vec![255], color: [255; 4] })));
        renderer.draw(Some(&picture), None, target.framebuffer, 400, 200, true);
        let shown = target.read();
        renderer.set_figure(None);
        renderer.draw(Some(&picture), None, target.framebuffer, 400, 200, true);
        assert!(target.read() == shown);
        renderer.draw(None, None, target.framebuffer, 400, 200, true);
        assert!(target.read().iter().all(|p| *p == [0; 3]));
    }
}

/// With PROVA_FART: the processor for each figure, at 30 pictures per second. With BILDER also what
/// they look like.
#[test]
fn farten_i_figurerna() {
    use dopeplayer::draw::figure::{Figures, Kind, PER_SECOND, WINDOW};
    if std::env::var_os("PROVA_FART").is_none() {
        return;
    }
    // Music: a few changing tones with overtones, a pulse and a little noise.
    let mut noise = 1u32;
    let sound: Vec<[f32; 2]> = (0..48_000 * 6).map(|n| {
        let t = n as f32 / 48_000.0;
        let base = [110.0, 146.8, 164.8, 98.0][(t * 2.0) as usize % 4];
        let chord: f32 = (1..12).map(|k| (std::f32::consts::TAU * base * k as f32 * t).sin() / k as f32).sum();
        noise = noise.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        let hiss = (noise >> 16) as f32 / 32768.0 - 1.0;
        let beat = (-(t * 2.0).fract() * 12.0).exp();
        let both = 0.25 * chord + 0.4 * beat * (std::f32::consts::TAU * 55.0 * t).sin();
        [both + 0.15 * beat * hiss, both * 0.8 - 0.1 * beat * hiss]
    }).collect();
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { careful() };
    let target = Target::new(1920, 1080);
    let cpu = || {
        let text = std::fs::read_to_string("/proc/self/stat").unwrap();
        let parts: Vec<f64> = text.rsplit(')').next().unwrap().split_whitespace().map(|p| p.parse().unwrap_or(0.0)).collect();
        (parts[11] + parts[12]) / 100.0
    };
    for name in ["bars", "freqs", "wave", "spectrum", "scope"] {
        let mut figures = Figures::new(Kind::named(name).unwrap(), [0x4d, 0xa3, 0xff, 255]);
        let start = std::time::Instant::now();
        const TIMES: usize = 1500;
        for n in 0..TIMES {
            let at = WINDOW + n * 1600 % (sound.len() - WINDOW);
            std::hint::black_box(figures.next(&sound[at - WINDOW..at], 48_000, n as f64 / PER_SECOND));
        }
        let count = start.elapsed().as_secs_f64() * 1000.0 / TIMES as f64;
        let (before, mut last) = (cpu(), None);
        for n in 0..150 {
            let at = WINDOW + n * 1600 % (sound.len() - WINDOW);
            last = Some(Arc::new(figures.next(&sound[at - WINDOW..at], 48_000, 100.0 + n as f64 / PER_SECOND)));
            renderer.set_figure(last.clone());
            renderer.draw(None, None, target.framebuffer, 1920, 1080, true);
            gl!(c"glFinish",);
        }
        println!("{name}: {count:.3} ms att räkna ut, {:.2} % av en kärna; ritat i 1080p av processorn {:.1} ms", count * PER_SECOND / 10.0, (cpu() - before) * 1000.0 / 150.0);
        if let (Ok(folder), Some(_)) = (std::env::var("BILDER"), last) {
            let mut out = b"P6 1920 1080 255\n".to_vec();
            out.extend(target.read().into_iter().flatten());
            std::fs::write(format!("{folder}/{name}.ppm"), out).unwrap();
        }
    }
}

/// The processor time in seconds for the whole program, with Mesa's threads.
fn used() -> f64 {
    unsafe extern "C" {
        fn clock_gettime(clock: i32, time: *mut [i64; 2]) -> i32;
    }
    let mut time = [0; 2];
    // SAFETY: two numbers, as in `struct timespec` on 64 bits. Clock two is that of the process.
    unsafe { clock_gettime(2, &mut time) };
    time[0] as f64 + time[1] as f64 / 1e9
}

/// This many cores are needed to draw 50 pictures per second without a GPU, where a new
/// picture comes every time. Without decoding and without a screen.
///
///     cargo test --test gl kraften -- --ignored --nocapture
#[test]
#[ignore = "mätning"]
fn kraften_utan_grafikkort() {
    let _context = Context::new(GL, (3, 3), true);
    // SAFETY: the context is current.
    let mut renderer = unsafe { Renderer::new(&address) }.unwrap();
    let eight = format(1920, 1080, (0, 0));
    let kinds = [("8 bitar", eight), ("10 bitar", VideoFormat { depth: (10, 10), ..eight }), ("HDR10", hdr(1920, 1080, Transfer::Pq))];
    for (name, shape) in kinds {
        let two = [colourful(shape), colourful(shape)];
        for (w, h) in [(480, 270), (960, 540), (1280, 720), (1920, 1080), (2560, 1440)] {
            let target = Target::new(w, h);
            let mut draw = |count: usize| {
                for n in 0..count {
                    renderer.draw(Some(&two[n % 2]), None, target.framebuffer, w, h, true);
                    gl!(c"glFinish",);
                }
            };
            draw(6);
            let (before, begun) = (used(), std::time::Instant::now());
            draw(60);
            println!("{name:<9} {w}x{h}: {:.2} kärnor vid 50 bilder i sekunden, {:.1} ms per bild", (used() - before) / 60.0 * 50.0, begun.elapsed().as_secs_f64() / 60.0 * 1e3);
        }
    }
}
