//! Display in Windows with Direct3D 11 all the way: the picture from the hardware decoder is drawn where it
//! is and shown in a swap chain, without passing through OpenGL.
//!
//! The chain lies on the window with DirectComposition, as in `dxgi.rs`, so that it can be removed and
//! OpenGL can take over if something breaks. It has eight bits for an ordinary picture, and ten in PQ and
//! BT.2020 when the film is in HDR and the screen is in that mode.
use super::chain::{Light, Told};
use super::dxgi::{self, PQ, TEN, Watcher};
use super::wgl::{Punctual, Wgl};
use super::{Mark, Painted, Screen, Shared, Showing};
use crate::direct3d::Renderer;
use crate::gl::Renderer as OpenGl;
use crate::text::Cue;
use crate::video::d3d11::system::{Com, Guid, Hresult, TEXTURE2D, call, make};
use crate::video::{Picture, Transfer};
use std::ffi::{CStr, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr::{null, null_mut};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::time::{Duration, Instant};

type Handle = *mut c_void;

/// DXGI_FORMAT_B8G8R8A8_UNORM, and the ordinary color space, DXGI_COLOR_SPACE_RGB_FULL_G22_NONE_P709.
const EIGHT: u32 = 87;
const PLAIN: u32 = 0;
/// It may fail this many times in a row before OpenGL takes over, or for this long when the driver has
/// restarted, which takes a while.
const TRIES: u32 = 3;
const RESTART: Duration = Duration::from_secs(2);
/// And this many times in all: something that breaks over and over is not to be tried forever.
const MOST: u32 = 20;

/// Direct3D did not work in this program, so everything is drawn with OpenGL.
static GONE: AtomicBool = AtomicBool::new(false);

/// How many pictures have been drawn here, and how many times it is to pretend to fail. For the tests.
#[doc(hidden)]
pub static DRAWN: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
#[doc(hidden)]
pub static BREAK: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);

/// Must a new window be set up for OpenGL?
pub fn opengl() -> bool {
    GONE.load(Relaxed)
}

/// Starts over with one or the other. For the tests.
#[doc(hidden)]
pub fn choose(opengl: bool) {
    GONE.store(opengl, Relaxed);
}

#[link(name = "user32", kind = "raw-dylib")]
unsafe extern "system" {
    fn GetDC(window: Handle) -> Handle;
    fn ReleaseDC(window: Handle, dc: Handle) -> i32;
}

#[link(name = "gdi32", kind = "raw-dylib")]
unsafe extern "system" {
    fn PatBlt(dc: Handle, x: i32, y: i32, w: i32, h: i32, how: u32) -> i32;
}

/// The window's own surface turns black, so that nothing else is glimpsed beside the picture when the window
/// grows.
fn blacken(window: Handle, [w, h]: [u32; 2]) {
    const BLACKNESS: u32 = 0x42;
    // SAFETY: a window that is gone gives no DC.
    unsafe {
        let dc = GetDC(window);
        if !dc.is_null() {
            PatBlt(dc, 0, 0, w as i32, h as i32, BLACKNESS);
            ReleaseDC(window, dc);
        }
    }
}

fn failed(code: Hresult) -> String {
    format!("the picture can't be shown ({code:#010x})")
}

/// The chain in a window.
struct Stage {
    /// What is drawn in now. Released before the size changes.
    target: Option<Com>,
    chain: Com,
    /// DirectComposition's place in the window, once the first picture has been handed over.
    place: Option<[Com; 2]>,
    size: [u32; 2],
    wide: bool,
    told: Told,
}

impl Stage {
    fn new(gpu: &Gpu, size: [u32; 2]) -> Result<Self, Hresult> {
        let desc = dxgi::chain_of(size, EIGHT);
        let device = gpu.renderer.card().device.0;
        // SAFETY: CreateSwapChainForComposition.
        let chain = unsafe { make!(&gpu.factory, 24, device => Handle, &desc => *const dxgi::ChainDesc, null_mut() => Handle)? };
        Ok(Self { target: None, chain, place: None, size, wide: false, told: Told::default() })
    }

    /// A new size, or to HDR and back. The previous picture is seen until the next one is handed over.
    fn change(&mut self, size: [u32; 2], wide: bool) -> Result<(), Hresult> {
        self.target = None;
        let format = if wide { TEN } else { EIGHT };
        // SAFETY: ResizeBuffers. Nobody holds any of the pictures.
        let code = unsafe { call!(&self.chain, 13, 0 => u32, size[0] => u32, size[1] => u32, format => u32, 0 => u32) };
        if code < 0 {
            return Err(code);
        }
        if wide != self.wide {
            self.wide = wide;
            self.told = Told::default();
            dxgi::colour(&self.chain, if wide { PQ } else { PLAIN })?;
        }
        self.size = size;
        Ok(())
    }
}

/// The GPU and what is made with it. If the driver restarts, all of it is made again.
struct Gpu {
    stage: Option<Stage>,
    renderer: Renderer,
    /// DirectComposition, and what makes the chains.
    composer: Com,
    factory: Com,
}

impl Gpu {
    fn new() -> Result<Self, String> {
        let failed = |code: Hresult| format!("Direct3D 11 does not start ({code:#010x})");
        let [device, context, dxgi, factory] = dxgi::card(None).map_err(failed)?;
        let composer = dxgi::composer(&dxgi).map_err(failed)?;
        // SAFETY: just made, and nobody else has them.
        let renderer = unsafe { Renderer::new(device, context) }?;
        Ok(Self { stage: None, renderer, composer, factory })
    }

    /// The window is not touched after this.
    fn close(&mut self) {
        let Some(stage) = self.stage.take() else { return };
        if let Some(place) = stage.place {
            dxgi::remove(&self.composer, place);
        }
        drop((stage.target, stage.chain));
        // Otherwise the chain lives until something else is drawn.
        self.renderer.settle();
    }

    /// Draws and hands over. `light` when the picture goes out as HDR. When each part was done.
    fn show(&mut self, window: Handle, size: [u32; 2], wide: bool, light: Option<Light>, picture: Option<&Arc<Picture>>, text: Option<&Arc<Vec<Cue>>>) -> Result<Instant, String> {
        if self.stage.is_none() {
            self.stage = Some(Stage::new(self, size).map_err(failed)?);
            blacken(window, size);
        }
        let Self { stage: Some(stage), renderer, composer, .. } = self else { return Err(failed(0)) };
        if stage.size != size || stage.wide != wide {
            stage.change(size, wide).map_err(failed)?;
            blacken(window, size);
        }
        if stage.target.is_none() {
            // SAFETY: GetBuffer. The first one is always the one to draw in.
            let back = unsafe { make!(&stage.chain, 9, 0 => u32, &TEXTURE2D => *const Guid) }.map_err(failed)?;
            stage.target = Some(renderer.card().target(&back).map_err(failed)?);
        }
        let Some(target) = &stage.target else { return Err(failed(0)) };
        renderer.draw(target, size.map(|v| v as usize), wide, picture, text)?;
        let drawn = Instant::now();
        if let Some(light) = light.filter(|light| stage.told.news(*light, drawn)) {
            dxgi::describe(&stage.chain, &light);
        }
        // SAFETY: Present. It does not wait for the screen, because the picture comes when it is due.
        let code = unsafe { call!(&stage.chain, 8, 0 => u32, 0 => u32) };
        if code < 0 {
            return Err(failed(code));
        }
        if stage.place.is_none() {
            stage.place = Some(dxgi::put(composer, window, &stage.chain).map_err(failed)?);
        }
        Ok(drawn)
    }
}

struct Direct {
    gpu: Option<Gpu>,
    window: Handle,
    size: [i32; 2],
    /// The program says that the screen may show HDR, and what we know about it ourselves.
    hdr: bool,
    watcher: Option<Watcher>,
    /// It did not accept HDR in this window.
    narrow: bool,
    /// How many times it has failed in a row and in all, and since when.
    fails: (u32, u32),
    since: Option<Instant>,
    /// What went wrong last.
    why: String,
    shared: Option<Arc<Shared>>,
    _punctual: Punctual,
}

// SAFETY: everything is used in one thread at a time.
unsafe impl Send for Direct {}

impl Direct {
    fn new() -> Result<Self, String> {
        let mut gpu = Gpu::new()?;
        // So that we know now if there can be no chain, and not when the first picture comes.
        gpu.stage = Some(Stage::new(&gpu, [64, 64]).map_err(|code| format!("Direct3D 11 does not start ({code:#010x})"))?);
        gpu.close();
        Ok(Self { gpu: Some(gpu), window: null_mut(), size: [0; 2], hdr: false, watcher: None, narrow: false, fails: (0, 0), since: None, why: String::new(), shared: None, _punctual: Punctual::new() })
    }

    fn close(&mut self) {
        self.gpu.iter_mut().for_each(Gpu::close);
    }

    fn window(&mut self, window: Handle) {
        self.close();
        (self.window, self.narrow) = (window, false);
        self.watch();
    }

    /// Checks what the window's screen can do, when someone wants to know.
    fn watch(&mut self) {
        let window = if self.hdr { self.window as usize } else { 0 };
        if window != 0 && self.watcher.is_none() {
            self.watcher = Watcher::new(self.shared.clone());
        }
        if let Some(watcher) = &self.watcher {
            watcher.window(window);
        }
    }

    fn wide(&self) -> bool {
        self.gpu.as_ref().and_then(|gpu| gpu.stage.as_ref()).is_some_and(|stage| stage.wide)
    }

    fn eased(&self) -> bool {
        self.gpu.as_ref().is_some_and(|gpu| gpu.renderer.eased())
    }

    /// When the drawing was done, if it was shown.
    fn draw(&mut self, now: Showing) -> Result<(Instant, Duration), String> {
        if BREAK.fetch_update(Relaxed, Relaxed, |left| left.checked_sub(1)).is_ok() {
            return Err(failed(0));
        }
        let can = self.hdr && !self.narrow && self.watcher.as_ref().is_some_and(Watcher::screen);
        let kept = self.wide();
        let gpu = match &mut self.gpu {
            Some(gpu) => gpu,
            None => self.gpu.insert(Gpu::new()?),
        };
        let (picture, text) = now.set_up(&mut gpu.renderer);
        let colour = picture.as_ref().map(|picture| picture.format.colours());
        // Without a picture it stays as it was, so that nothing is switched twice between two films.
        let mut wide = can && colour.as_ref().map_or(kept, |colour| colour.transfer != Transfer::Sdr);
        if wide && !kept {
            wide = gpu.stage.as_ref().is_none_or(|stage| dxgi::takes_hdr(&stage.chain));
            self.narrow = !wide;
        }
        let size = self.size.map(|v| v.max(1) as u32);
        let light = colour.as_ref().filter(|_| wide).and_then(Light::of);
        let mut shown = gpu.show(self.window, size, wide, light, picture.as_ref(), text.as_ref());
        if shown.is_err() && wide && !kept && !gpu.renderer.card().lost() {
            // Then it is converted, as on any other screen.
            self.narrow = true;
            gpu.close();
            shown = gpu.show(self.window, size, false, None, picture.as_ref(), text.as_ref());
        }
        shown.map(|drawn| (drawn, gpu.renderer.take_upload_time()))
    }

    fn paint(&mut self, picture: Showing, mut mark: Mark, fresh: bool) -> Painted {
        let drawn = catch_unwind(AssertUnwindSafe(|| self.draw(picture))).unwrap_or_else(|_| Err("internal error".into()));
        let (drawn, upload) = match drawn {
            Ok(drawn) => drawn,
            Err(why) => {
                self.why = why;
                self.failed();
                return Painted::Failed;
            }
        };
        (self.fails.0, self.since) = (0, None);
        DRAWN.fetch_add(1, Relaxed);
        mark.handed = Instant::now();
        (mark.draw, mark.upload, mark.swap) = (drawn - mark.begun, upload, mark.swap + (mark.handed - drawn));
        if let Some(shared) = self.shared.as_ref().filter(|_| fresh) {
            shared.seen(&mark);
        }
        Painted::Done
    }

    /// Everything is made again for the next attempt.
    fn failed(&mut self) {
        self.close();
        self.fails = (self.fails.0 + 1, self.fails.1 + 1);
        self.since.get_or_insert_with(Instant::now);
        if self.gpu.as_ref().is_none_or(|gpu| gpu.renderer.card().lost()) {
            self.gpu = None;
        }
    }

    /// Is it no use any more?
    fn hopeless(&self) -> bool {
        let restarting = self.gpu.is_none() && self.since.is_some_and(|since| since.elapsed() < RESTART);
        self.fails.1 >= MOST || self.fails.0 >= TRIES && !restarting
    }
}

/// The display on Windows: Direct3D 11 as long as it works, and otherwise OpenGL.
pub struct Windows {
    direct: Option<Direct>,
    plain: Option<Wgl>,
    /// Why it is not Direct3D.
    why: String,
    window: usize,
    size: [i32; 2],
    hdr: bool,
    shared: Option<Arc<Shared>>,
}

impl Windows {
    /// # Safety
    /// `window` is null or a live window in this thread.
    pub unsafe fn new(window: Handle) -> Result<Self, String> {
        if window.is_null() {
            return Err("the window is missing".into());
        }
        let mut new = Self { direct: None, plain: None, why: String::new(), window: 0, size: [0; 2], hdr: false, shared: None };
        // For whoever wants to compare.
        if std::env::var_os("DOPE_OPENGL").is_some() {
            new.why = "DOPE_OPENGL is set".into();
        } else if opengl() {
            new.why = "it has failed before".into();
        } else {
            match Direct::new() {
                Ok(direct) => new.direct = Some(direct),
                Err(why) => new.why = why,
            }
        }
        if new.direct.is_none() {
            GONE.store(true, Relaxed);
            // SAFETY: as stated above.
            new.plain = Some(unsafe { Wgl::new(window) }?);
        }
        Ok(new)
    }

    /// OpenGL draws from now on, if it can.
    fn give_up(&mut self) {
        // Set up here and not in the window's own thread, because the program does not know about it.
        // SAFETY: the window lives until the program has been told that it is released.
        let Ok(mut plain) = (unsafe { Wgl::new(self.window as Handle) }) else { return };
        self.why = self.direct.take().map_or_else(String::new, |direct| direct.why);
        GONE.store(true, Relaxed);
        if let Some(shared) = &self.shared {
            plain.meet(shared);
        }
        plain.hdr(self.hdr);
        plain.window(self.window);
        plain.size(self.size);
        self.plain = Some(plain);
    }
}

impl Screen for Windows {
    fn paints(&self) -> bool {
        self.direct.is_some()
    }

    fn raise(&self) {
        super::wgl::raise();
    }

    fn meet(&mut self, shared: &Arc<Shared>) {
        self.shared = Some(shared.clone());
        if let Some(direct) = &mut self.direct {
            direct.shared = Some(shared.clone());
        }
        self.plain.iter_mut().for_each(|plain| plain.meet(shared));
    }

    fn window(&mut self, window: usize) {
        self.window = window;
        self.direct.iter_mut().for_each(|direct| direct.window(window as Handle));
        self.plain.iter_mut().for_each(|plain| plain.window(window));
    }

    fn hdr(&mut self, on: bool) {
        self.hdr = on;
        if let Some(direct) = self.direct.as_mut().filter(|direct| direct.hdr != on) {
            (direct.hdr, direct.narrow) = (on, false);
            direct.watch();
        }
        self.plain.iter_mut().for_each(|plain| plain.hdr(on));
    }

    fn size(&mut self, size: [i32; 2]) {
        self.size = size;
        self.direct.iter_mut().for_each(|direct| direct.size = size);
        self.plain.iter_mut().for_each(|plain| plain.size(size));
    }

    // With OpenGL it is `aim` that says it.
    fn wide(&self) -> bool {
        self.direct.as_ref().is_some_and(Direct::wide)
    }

    fn eased(&self) -> bool {
        self.direct.as_ref().is_some_and(Direct::eased)
    }

    fn way(&self) -> Option<String> {
        Some(match self.direct {
            Some(_) => "the picture is drawn with Direct3D 11".into(),
            None => format!("the picture is drawn with OpenGL, not with Direct3D 11: {}", self.why),
        })
    }

    fn paint(&mut self, picture: Showing, mark: Mark, fresh: bool) -> Painted {
        let Some(direct) = &mut self.direct else { return Painted::Failed };
        let painted = direct.paint(picture, mark, fresh);
        if painted == Painted::Failed && direct.hopeless() {
            self.give_up();
        }
        painted
    }

    fn aim(&mut self, renderer: &mut OpenGl, picture: Option<&Picture>, at: (u32, bool)) -> (u32, bool) {
        match &mut self.plain {
            Some(plain) => plain.aim(renderer, picture, at),
            None => at,
        }
    }

    fn address(&self, name: &CStr) -> *const c_void {
        self.plain.as_ref().map_or(null(), |plain| plain.address(name))
    }

    fn begin(&mut self) -> bool {
        self.plain.as_mut().is_some_and(Screen::begin)
    }

    fn begin_last(&mut self) -> bool {
        self.plain.as_mut().is_some_and(Screen::begin_last)
    }

    fn swap(&mut self) -> bool {
        self.plain.as_mut().is_some_and(Screen::swap)
    }

    fn end(&mut self) {
        self.plain.iter_mut().for_each(Screen::end);
    }

    fn leave(&mut self) {
        self.direct.iter_mut().for_each(Direct::close);
        self.plain.iter_mut().for_each(Screen::leave);
    }
}
