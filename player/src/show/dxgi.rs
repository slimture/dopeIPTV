//! HDR in Windows. The picture is drawn by OpenGL in a texture from Direct3D 11 and shown through a swap
//! chain in PQ and BT.2020 with ten bits, because OpenGL itself has no way to say that a picture is in HDR.
//!
//! The swap chain is put on the window with DirectComposition and not directly on its handle: a window
//! that has once been given such a chain cannot be drawn in with OpenGL again. Here it lies on top of the
//! window's own surface, behind the program's buttons in it, and can be removed when the film is over.
//!
//! Everything that takes time is done in a thread of its own: asking what the screen can do, and opening
//! the GPU and building the chain. The rules for when to switch are in `chain.rs`. Written after
//! Microsoft's descriptions of DXGI, DirectComposition and Direct3D 11, and Khronos' of WGL_NV_DX_interop2.
use super::Shared;
use super::chain::{Light, Rules, Step, Told};
use crate::gl::Renderer;
use crate::gl::onto::{self, Onto};
use crate::library::system32;
use crate::video::d3d11::direct::Luid;
use crate::video::d3d11::system::{AdapterDesc, Com, CreateDevice, DXGI_DEVICE, Guid, Hresult, MULTITHREAD, TEXTURE2D, TextureDesc, call, made, make};
use crate::video::{Colour, Picture, Transfer};
use std::ffi::{CStr, c_void};
use std::ptr::{null, null_mut};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

type Handle = *mut c_void;
type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;

const FACTORY2: Guid = Guid(0x50c83a1c, 0xe072, 0x4c48, [0x87, 0xb0, 0x36, 0x30, 0xfa, 0x36, 0xa6, 0xd0]);
const OUTPUT6: Guid = Guid(0x068346e8, 0xaaec, 0x4b84, [0xad, 0xd7, 0x13, 0x7f, 0x51, 0x3f, 0x77, 0xa1]);
const CHAIN4: Guid = Guid(0x3d585d5a, 0xbd4a, 0x489e, [0xb1, 0xf4, 0x3d, 0xbc, 0xb6, 0x45, 0x2f, 0xfb]);
const COMPOSITION: Guid = Guid(0xc37ea93a, 0xe7aa, 0x450d, [0xb1, 0x6f, 0x97, 0x46, 0xcb, 0x04, 0x07, 0xf3]);

/// DXGI_FORMAT_R10G10B10A2_UNORM.
pub(super) const TEN: u32 = 24;
/// DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020: PQ in BT.2020 with the full range. That is also the name of
/// a screen that is in HDR mode.
pub(super) const PQ: u32 = 12;
/// We check this often whether the window has changed screen or the screen has changed mode.
const LOOK: Duration = Duration::from_millis(500);
/// After this many pictures the chain is certainly on top, and the window underneath can turn black.
const SETTLED: u32 = 10;

#[link(name = "user32", kind = "raw-dylib")]
unsafe extern "system" {
    fn MonitorFromWindow(window: Handle, otherwise: u32) -> Handle;
}

/// DXGI_OUTPUT_DESC1.
#[repr(C)]
struct OutputDesc {
    name: [u16; 32],
    area: [i32; 4],
    attached: i32,
    rotation: u32,
    monitor: Handle,
    bits: u32,
    space: u32,
    /// The colors of the screen, white, and its darkest and brightest pixel.
    light: [f32; 11],
}

/// DXGI_SWAP_CHAIN_DESC1.
#[repr(C)]
pub(super) struct ChainDesc {
    pub size: [u32; 2],
    pub format: u32,
    pub stereo: i32,
    pub samples: [u32; 2],
    pub usage: u32,
    pub count: u32,
    pub scaling: u32,
    pub effect: u32,
    pub alpha: u32,
    pub flags: u32,
}

const _: () = assert!(size_of::<ChainDesc>() == 48);
#[cfg(target_pointer_width = "64")]
const _: () = assert!(size_of::<OutputDesc>() == 152);

fn factory() -> Option<Com> {
    let found = system32("dxgi.dll", c"CreateDXGIFactory1")?;
    let mut out = null_mut();
    // SAFETY: the function has that type.
    let code = unsafe { std::mem::transmute::<Handle, unsafe extern "system" fn(*const Guid, *mut Handle) -> Hresult>(found)(&FACTORY2, &mut out) };
    made(code, out).ok()
}

/// The GPU's screens, or the computer's GPUs. EnumAdapters and EnumOutputs are at the same slot.
fn each(of: &Com) -> impl Iterator<Item = Com> {
    // SAFETY: `of` is an IDXGIFactory or an IDXGIAdapter.
    (0..64).map_while(|n| unsafe { make!(of, 7, n => u32) }.ok())
}

/// Is the screen in HDR mode?
fn wide(factory: &Com, monitor: Handle) -> bool {
    each(factory).flat_map(|adapter| each(&adapter).collect::<Vec<_>>()).filter_map(|output| output.query(&OUTPUT6)).any(|output| {
        let mut desc = OutputDesc { name: [0; 32], area: [0; 4], attached: 0, rotation: 0, monitor: null_mut(), bits: 0, space: 0, light: [0.0; 11] };
        // SAFETY: IDXGIOutput6::GetDesc1.
        let code = unsafe { call!(&output, 27, &mut desc => *mut OutputDesc) };
        code >= 0 && desc.monitor == monitor && desc.space == PQ
    })
}

/// What takes time to make, and does not belong to any window yet.
struct Built {
    device: Com,
    context: Com,
    chain: Com,
    composition: Com,
    size: [u32; 2],
}

/// What we need does not exist in this Windows.
const MISSING: Hresult = 0x8000_4002_u32 as i32;

/// Three pictures that are swapped without waiting, stretched if the size does not match, and without
/// transparency.
pub(super) fn chain_of(size: [u32; 2], format: u32) -> ChainDesc {
    ChainDesc { size, format, stereo: 0, samples: [1, 0], usage: 0x20, count: 3, scaling: 0, effect: 4, alpha: 3, flags: 0 }
}

/// The GPU, its context, the same thing for DXGI, and the factory it came from.
pub(crate) fn card(luid: Option<Luid>) -> Result<[Com; 4], Hresult> {
    let factory = factory().ok_or(MISSING)?;
    let same = |adapter: &Com| {
        let mut desc = AdapterDesc { description: [0; 128], ids: [0; 4], memory: [0; 3], luid: [0; 2] };
        // SAFETY: IDXGIAdapter::GetDesc.
        let code = unsafe { call!(adapter, 8, &mut desc => *mut AdapterDesc) };
        code >= 0 && luid.is_some_and(|luid| desc.luid.iter().flat_map(|part| part.to_ne_bytes()).eq(luid))
    };
    // If OpenGL does not know its GPU we try the computer's first.
    let adapter = each(&factory).find(same);
    let create = system32("d3d11.dll", c"D3D11CreateDevice").ok_or(MISSING)?;
    const HARDWARE: u32 = 1;
    const BGRA: u32 = 0x20;
    let kind = if adapter.is_some() { 0 } else { HARDWARE };
    let (mut device, mut context) = (null_mut(), null_mut());
    // SAFETY: the function has that type, the pointees are alive, and the rest may be empty. 7 is
    // D3D11_SDK_VERSION.
    unsafe {
        let create = std::mem::transmute::<Handle, CreateDevice>(create);
        let code = create(adapter.as_ref().map_or(null_mut(), |a| a.0), kind, null_mut(), BGRA, null(), 0, 7, &mut device, null_mut(), &mut context);
        let (device, context) = (made(code, device), made(code, context));
        let (device, context) = (device?, context?);
        // The OpenGL extension wants the GPU opened for several threads.
        // SetMultithreadProtected, which returns how it was.
        call!(&device.query(&MULTITHREAD).ok_or(MISSING)?, 5, 1 => i32);
        let dxgi = device.query(&DXGI_DEVICE).ok_or(MISSING)?;
        // The chain must come from the same factory as the GPU.
        let adapter = make!(&dxgi, 7)?;
        let factory = make!(&adapter, 6, &FACTORY2 => *const Guid)?;
        Ok([device, context, dxgi, factory])
    }
}

/// DirectComposition, for the GPU that DXGI knows.
pub(super) fn composer(dxgi: &Com) -> Result<Com, Hresult> {
    let compose = system32("dcomp.dll", c"DCompositionCreateDevice").ok_or(MISSING)?;
    let mut out = null_mut();
    // SAFETY: the function has that type.
    unsafe {
        let compose = std::mem::transmute::<Handle, unsafe extern "system" fn(Handle, *const Guid, *mut Handle) -> Hresult>(compose);
        made(compose(dxgi.0, &COMPOSITION, &mut out), out)
    }
}

/// Puts a chain on top of the window's own surface, behind its children.
pub(super) fn put(composer: &Com, window: Handle, chain: &Com) -> Result<[Com; 2], Hresult> {
    // SAFETY: CreateTargetForHwnd, CreateVisual, SetContent, SetRoot and Commit.
    unsafe {
        let target = make!(composer, 6, window => Handle, 0 => i32)?;
        let visual = make!(composer, 7)?;
        let codes = [call!(&visual, 15, chain.0 => Handle), call!(&target, 3, visual.0 => Handle), call!(composer, 3)];
        codes.into_iter().find(|&code| code < 0).map_or(Ok([target, visual]), Err)
    }
}

/// Takes it away again, and does not touch the window any more.
pub(super) fn remove(composer: &Com, [target, visual]: [Com; 2]) {
    // SAFETY: SetRoot with nothing, and Commit.
    unsafe {
        call!(&target, 3, null_mut() => Handle);
        drop((visual, target));
        call!(composer, 3);
    }
}

/// Can the chain be in HDR? Not in an old Windows.
pub(super) fn takes_hdr(chain: &Com) -> bool {
    let mut can = 0u32;
    // SAFETY: IDXGISwapChain3::CheckColorSpaceSupport.
    chain.query(&CHAIN4).is_some_and(|chain| unsafe { call!(&chain, 37, PQ => u32, &mut can => *mut u32) } >= 0 && can & 1 != 0)
}

/// How the colors in the chain are to be understood.
pub(super) fn colour(chain: &Com, space: u32) -> Result<(), Hresult> {
    let chain = chain.query(&CHAIN4).ok_or(MISSING)?;
    // SAFETY: IDXGISwapChain3::SetColorSpace1.
    let code = unsafe { call!(&chain, 38, space => u32) };
    if code < 0 { Err(code) } else { Ok(()) }
}

/// Tells the screen about the film. Only advice, so a no does no harm.
pub(super) fn describe(chain: &Com, light: &Light) {
    if let Some(chain) = chain.query(&CHAIN4) {
        // SAFETY: IDXGISwapChain4::SetHDRMetaData.
        unsafe { call!(&chain, 40, 1 => u32, size_of::<Light>() as u32 => u32, light => *const Light) };
    }
}

impl Built {
    fn new(luid: Option<Luid>, size: [u32; 2]) -> Result<Self, Hresult> {
        let [device, context, dxgi, factory] = card(luid)?;
        // SAFETY: CreateSwapChainForComposition and CheckColorSpaceSupport.
        unsafe {
            let chain = make!(&factory, 24, device.0 => Handle, &chain_of(size, TEN) => *const ChainDesc, null_mut() => Handle)?;
            let chain = chain.query(&CHAIN4).ok_or(MISSING)?;
            let mut can = 0u32;
            let code = call!(&chain, 37, PQ => u32, &mut can => *mut u32);
            if code < 0 || can & 1 == 0 {
                return Err(if code < 0 { code } else { MISSING });
            }
            let composition = composer(&dxgi)?;
            let built = Self { device, context, chain, composition, size };
            built.colour()?;
            Ok(built)
        }
    }

    fn colour(&self) -> Result<(), Hresult> {
        colour(&self.chain, PQ)
    }

    /// The texture to draw in. The chain's own change places after each picture, and then it is uncertain
    /// whether OpenGL has the right one of them. The price is a copy on the GPU.
    fn texture(&self) -> Result<Com, Hresult> {
        const SHOWN_AND_DRAWN: u32 = 0x28;
        let [width, height] = self.size;
        let desc = TextureDesc { width, height, mips: 1, array: 1, format: TEN, samples: [1, 0], usage: 0, bind: SHOWN_AND_DRAWN, cpu: 0, misc: 0 };
        // SAFETY: CreateTexture2D, without content from the start.
        unsafe { make!(&self.device, 5, &desc => *const TextureDesc, null() => *const c_void) }
    }

    fn resize(&mut self, size: [u32; 2]) -> Result<(), Hresult> {
        // SAFETY: ResizeBuffers. Nobody holds any of the pictures.
        let code = unsafe { call!(&self.chain, 13, 0 => u32, size[0] => u32, size[1] => u32, 0 => u32, 0 => u32) };
        if code < 0 {
            return Err(code);
        }
        self.size = size;
        self.colour()
    }
}

/// The chain in the window.
struct Stage {
    onto: Onto,
    texture: Com,
    built: Built,
    /// The place in the window, when the first picture is handed over.
    place: Option<[Com; 2]>,
    window: Handle,
    told: Told,
    light: Option<Light>,
    /// Pictures since the size changed.
    frames: u32,
}

// SAFETY: everything is used in one thread at a time.
unsafe impl Send for Stage {}

impl Stage {
    /// Gives back what was built when it failed.
    ///
    /// # Safety
    /// The context is current.
    unsafe fn new(built: Built, get: Get, window: Handle) -> Result<Self, Built> {
        let Ok(texture) = built.texture() else { return Err(built) };
        // SAFETY: the GPU and the texture live until `close`.
        unsafe {
            let Some(mut onto) = Onto::new(get, built.device.0) else { return Err(built) };
            if !onto.attach(texture.0) {
                onto.close();
                return Err(built);
            }
            Ok(Self { onto, texture, built, place: None, window, told: Told::default(), light: None, frames: 0 })
        }
    }

    /// The surface to draw the next picture in.
    fn begin(&mut self, size: [u32; 2]) -> Option<u32> {
        if self.built.size != size {
            self.onto.detach();
            self.built.resize(size).ok()?;
            self.texture = self.built.texture().ok()?;
            // SAFETY: the texture lives until the next `detach`.
            if !unsafe { self.onto.attach(self.texture.0) } {
                return None;
            }
            self.frames = 0;
        }
        self.onto.lock()
    }

    /// Shows what was drawn.
    fn show(&mut self, now: Instant) -> Result<(), Hresult> {
        const FAILED: Hresult = 0x8000_4005_u32 as i32;
        if !self.onto.unlock() {
            return Err(FAILED);
        }
        // SAFETY: GetBuffer, CopyResource (which returns nothing), SetHDRMetaData and Present. The context
        // is used only in this thread once the chain has been built.
        unsafe {
            let Built { context, chain, .. } = &self.built;
            let back = make!(chain, 9, 0 => u32, &TEXTURE2D => *const Guid)?;
            context.method::<unsafe extern "system" fn(Handle, Handle, Handle)>(47)(context.0, back.0, self.texture.0);
            drop(back);
            if let Some(light) = self.light.filter(|light| self.told.news(*light, now)) {
                // Only advice to the screen, so a no does no harm.
                call!(chain, 40, 1 => u32, size_of::<Light>() as u32 => u32, &raw const light => *const Light);
            }
            // Does not wait for the screen, as in the window.
            let code = call!(chain, 8, 0 => u32, 0 => u32);
            if code < 0 {
                return Err(code);
            }
        }
        self.frames = self.frames.saturating_add(1);
        if self.place.is_none() { self.put() } else { Ok(()) }
    }

    /// Puts the chain on top of the window's surface. Until the picture in it is ready, what lies underneath
    /// is seen.
    fn put(&mut self) -> Result<(), Hresult> {
        self.place = Some(put(&self.built.composition, self.window, &self.built.chain)?);
        Ok(())
    }

    /// Removes the chain from the window, which is not touched any more. Someone else has to release the rest.
    fn close(mut self, current: bool) -> (Built, Com) {
        if let Some(place) = self.place.take() {
            remove(&self.built.composition, place);
        }
        if current {
            self.onto.close();
        } // Otherwise what OpenGL has cannot be released.
        (self.built, self.texture)
    }
}

#[derive(Default)]
struct Slot {
    /// The window whose screen we watch, or zero for none.
    window: usize,
    /// Its screen is in HDR mode.
    screen: bool,
    ask: Option<(Option<Luid>, [u32; 2])>,
    built: Option<Result<Built, Hresult>>,
    trash: Vec<(Built, Option<Com>)>,
    woken: bool,
    quit: bool,
}

#[derive(Default)]
struct Desk {
    slot: Mutex<Slot>,
    bell: Condvar,
}

impl Desk {
    fn open(&self) -> MutexGuard<'_, Slot> {
        self.slot.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn change(&self, change: impl FnOnce(&mut Slot)) {
        let mut slot = self.open();
        change(&mut slot);
        slot.woken = true;
        drop(slot);
        self.bell.notify_one();
    }

    /// `told` is called when there is something new to draw by.
    fn work(&self, told: impl Fn()) {
        let mut watched: Option<(Handle, Com, bool)> = None;
        loop {
            let slot = self.open();
            let most = if slot.window == 0 { Duration::from_secs(60) } else { LOOK };
            let (mut slot, _) = self.bell.wait_timeout_while(slot, most, |s| !s.woken).unwrap_or_else(PoisonError::into_inner);
            slot.woken = false;
            if slot.quit {
                return;
            }
            let (window, ask, trash) = (slot.window, slot.ask.take(), std::mem::take(&mut slot.trash));
            drop(slot);
            drop(trash);
            if let Some((luid, size)) = ask {
                let built = Built::new(luid, size);
                self.open().built = Some(built);
                told();
            }
            if window == 0 {
                watched = None;
                continue;
            }
            // SAFETY: a window that is gone only gives the usual screen. 2 is the nearest.
            let monitor = unsafe { MonitorFromWindow(window as Handle, 2) };
            // SAFETY: IDXGIFactory1::IsCurrent, which says no when something about the screens has changed.
            let same = watched.as_ref().is_some_and(|(at, factory, _)| *at == monitor && unsafe { call!(factory, 13) } != 0);
            if !same {
                watched = factory().map(|factory| {
                    let wide = wide(&factory, monitor);
                    (monitor, factory, wide)
                });
            }
            let screen = watched.as_ref().is_some_and(|w| w.2);
            let mut slot = self.open();
            if slot.window == window && slot.screen != screen {
                slot.screen = screen;
                drop(slot);
                told();
            }
        }
    }
}

struct Worker {
    desk: Arc<Desk>,
    thread: Option<JoinHandle<()>>,
}

impl Worker {
    fn new(shared: Option<Arc<Shared>>) -> Option<Self> {
        let desk = Arc::new(Desk::default());
        let own = desk.clone();
        let thread = std::thread::Builder::new().name("dope-hdr".into()).spawn(move || own.work(|| shared.iter().for_each(|s| s.again()))).ok()?;
        Some(Self { desk, thread: Some(thread) })
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        self.desk.change(|s| s.quit = true);
        drop(self.thread.take().map(JoinHandle::join));
    }
}

/// Whether the window's screen is in HDR mode, for `direct3d.rs`.
pub(super) struct Watcher(Worker);

impl Watcher {
    /// Whoever draws is woken when it changes.
    pub(super) fn new(shared: Option<Arc<Shared>>) -> Option<Self> {
        Worker::new(shared).map(Self)
    }

    /// The window to follow from now on, or zero for none.
    pub(super) fn window(&self, window: usize) {
        self.0.desk.change(|s| (s.window, s.screen) = (window, false));
    }

    pub(super) fn screen(&self) -> bool {
        self.0.desk.open().screen
    }
}

/// HDR for a window on behalf of `wgl.rs`. Everything is called in the display thread.
#[derive(Default)]
pub(super) struct Wide {
    /// The program says that the screen may show HDR.
    on: bool,
    window: usize,
    shared: Option<Arc<Shared>>,
    worker: Option<Worker>,
    rules: Rules,
    stage: Option<Stage>,
    /// The one to be removed when the next picture is in the window.
    old: Option<Stage>,
    /// The picture is drawn in `stage`.
    drawing: bool,
    /// OpenGL's GPU, once it has been asked for. Nothing if it is not possible to draw for Direct3D.
    card: Option<Option<Option<Luid>>>,
}

impl Wide {
    pub(super) fn meet(&mut self, shared: &Arc<Shared>) {
        self.shared = Some(shared.clone());
    }

    pub(super) fn hdr(&mut self, on: bool) {
        if on != self.on {
            self.on = on;
            self.rules = Rules::default();
            self.watch();
        }
    }

    pub(super) fn window(&mut self, window: usize) {
        self.window = window;
        self.watch();
    }

    /// Checks what the window's screen can do, when someone wants to know.
    fn watch(&mut self) {
        let window = if self.on { self.window } else { 0 };
        if window != 0 && self.worker.is_none() {
            self.worker = Worker::new(self.shared.clone());
        }
        if let Some(worker) = &self.worker {
            worker.desk.change(|s| (s.window, s.screen) = (window, false));
        }
    }

    fn discard(&self, built: Built, texture: Option<Com>) {
        if let Some(worker) = &self.worker {
            worker.desk.change(|s| s.trash.push((built, texture)));
        }
    }

    /// The window is not touched after this. `current`: the context is current.
    pub(super) fn close(&mut self, current: bool) {
        (self.rules, self.drawing) = (Rules::default(), false);
        for stage in [self.stage.take(), self.old.take()].into_iter().flatten() {
            let (built, texture) = stage.close(current);
            self.discard(built, Some(texture));
        }
    }

    /// Where the picture is to be drawn. Like `Screen::aim`, with the context current.
    pub(super) fn aim(&mut self, get: Get, renderer: &mut Renderer, picture: Option<&Picture>, at: (u32, bool), size: [i32; 2]) -> (u32, bool) {
        let colour = picture.map(|p| p.format.colours());
        let framebuffer = self.choose(get, renderer.software(), colour, at.0, size);
        renderer.set_hdr(framebuffer.is_some());
        let Some(framebuffer) = framebuffer else { return at };
        // Direct3D has the first row at the top, and OpenGL at the bottom.
        (framebuffer, !at.1)
    }

    /// The surface in the chain, or nothing when the picture is to go to the window.
    fn choose(&mut self, get: Get, software: bool, colour: Option<Colour>, framebuffer: u32, size: [i32; 2]) -> Option<u32> {
        let chosen = self.wide(get, software, colour, framebuffer, size);
        self.drawing = chosen.is_some();
        if chosen.is_none() && !self.rules.keeps() {
            self.old = self.old.take().or(self.stage.take());
        }
        chosen
    }

    fn wide(&mut self, get: Get, software: bool, colour: Option<Colour>, framebuffer: u32, size: [i32; 2]) -> Option<u32> {
        let desk = &self.worker.as_ref()?.desk;
        let mut slot = desk.open();
        let (screen, built) = (slot.screen, slot.built.take());
        drop(slot);
        let now = Instant::now();
        if let Some(built) = built {
            let wanted = self.rules.built();
            match built {
                // SAFETY: the context is current.
                Ok(built) if wanted => match unsafe { Stage::new(built, get, self.window as Handle) } {
                    Ok(stage) => self.stage = Some(stage),
                    Err(built) => {
                        self.discard(built, None);
                        self.rules.failed(now);
                    }
                },
                Ok(built) => self.discard(built, None),
                Err(_) if wanted => self.rules.failed(now),
                Err(_) => {}
            }
        }
        let kind = colour.map(|c| c.transfer != Transfer::Sdr);
        let mut can = self.on && screen && framebuffer == 0 && !software;
        if can && kind == Some(true) && self.card.is_none() {
            // SAFETY: as above.
            self.card = Some(unsafe { onto::card(get) });
        }
        can &= !matches!(self.card, Some(None));
        let size = size.map(|v| v.max(1) as u32);
        match self.rules.next(can, kind, now) {
            Step::Plain => None,
            Step::Build => {
                let luid = self.card.flatten().flatten();
                self.worker.as_ref()?.desk.change(|s| s.ask = Some((luid, size)));
                None
            }
            Step::Wide => {
                let ready = self.stage.as_mut().and_then(|stage| {
                    stage.light = colour.as_ref().and_then(Light::of).or(stage.light);
                    stage.begin(size)
                });
                if ready.is_none() {
                    self.rules.failed(now);
                } else if let Some(old) = self.old.take() {
                    let (built, texture) = old.close(true);
                    self.discard(built, Some(texture));
                }
                ready
            }
        }
    }

    /// Shows what was drawn. `plain` swaps the window's own buffer.
    pub(super) fn swap(&mut self, plain: impl Fn() -> bool) -> bool {
        let now = Instant::now();
        if !std::mem::take(&mut self.drawing) {
            let fine = plain();
            if let Some(old) = self.old.take_if(|_| fine) {
                // The picture is to be in the window before what covers it disappears.
                old.onto.finish();
                let (built, texture) = old.close(true);
                self.discard(built, Some(texture));
            }
            return fine;
        }
        let Some(stage) = &mut self.stage else { return false };
        if stage.show(now).is_err() {
            // The same picture is drawn in the window instead, and until then the previous one is seen.
            self.rules.failed(now);
            self.old = self.stage.take();
            return false;
        }
        self.rules.worked();
        if stage.frames == SETTLED {
            // Otherwise an old picture is glimpsed when the window grows or the chain is removed.
            stage.onto.blacken();
            plain();
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Under Wine most of it does not exist. Then the answer is to be a no, and nothing may hang or crash.
    #[test]
    fn skarmen_och_kedjan_svarar() {
        let Some(factory) = factory() else {
            // Wine without a screen has no DXGI at all. Then the chain is to be refused, not crash.
            println!("ingen DXGI");
            assert!(Built::new(None, [320, 180]).is_err());
            return;
        };
        // SAFETY: without a window it is the usual screen. 1 is MONITOR_DEFAULTTOPRIMARY.
        let monitor = unsafe { MonitorFromWindow(null_mut(), 1) };
        println!("kort: {}, HDR: {}", each(&factory).count(), wide(&factory, monitor));
        assert!(!wide(&factory, null_mut()), "en skärm som inte finns");
        for luid in [None, Some([0xff; 8])] {
            match Built::new(luid, [320, 180]) {
                Ok(mut built) => {
                    println!("kedjan byggdes");
                    built.texture().map_err(|code| format!("{code:#010x}")).unwrap();
                    built.resize([640, 360]).map_err(|code| format!("{code:#010x}")).unwrap();
                }
                Err(code) => println!("ingen kedja: {code:#010x}"),
            }
        }
    }

    #[test]
    fn traden_vaktar_och_slutar() {
        let mut wide = Wide::default();
        wide.window(1);
        assert!(wide.worker.is_none(), "programmet har inget sagt");
        wide.hdr(true);
        let desk = wide.worker.as_ref().unwrap().desk.clone();
        desk.change(|s| s.ask = Some((None, [64, 64])));
        let end = Instant::now() + Duration::from_secs(20);
        while desk.open().built.is_none() {
            assert!(Instant::now() < end, "tråden svarar inte");
            std::thread::sleep(Duration::from_millis(5));
        }
        wide.hdr(false);
        assert_eq!(desk.open().window, 0);
        wide.close(false);
        drop(wide);
        assert_eq!(Arc::strong_count(&desk), 1, "the thread has ended");
    }

    /// OpenGL and the driver's extension that only count, because Wine does not have the extension.
    mod fake {
        use super::Handle;
        use std::cell::Cell;
        use std::ffi::{CStr, c_char, c_void};

        thread_local! {
            /// Opened GPUs, registered textures and locked ones, right now.
            pub static OPEN: Cell<[i32; 3]> = const { Cell::new([0; 3]) };
        }

        fn count(at: usize, by: i32) {
            let mut all = OPEN.get();
            all[at] += by;
            assert!(all[at] >= 0 && all[at] <= 1, "{all:?}");
            OPEN.set(all);
        }

        extern "system" fn error() -> u32 {
            0
        }
        extern "system" fn make(count: i32, out: *mut u32) {
            // SAFETY: OpenGL is given that many slots.
            (0..count as usize).for_each(|n| unsafe { out.add(n).write(7) });
        }
        extern "system" fn two(_: u32, _: u32) {}
        extern "system" fn delete(_: i32, _: *const u32) {}
        extern "system" fn texture(_: u32, _: u32, _: u32, _: u32, _: i32) {
            assert_eq!(OPEN.get()[2], 1, "bara medan den är låst");
        }
        extern "system" fn check(_: u32) -> u32 {
            0x8cd5
        }
        extern "system" fn colour(_: f32, _: f32, _: f32, _: f32) {}
        extern "system" fn clear(_: u32) {}
        extern "system" fn finish() {}
        extern "system" fn open(device: Handle) -> Handle {
            count(0, 1);
            device
        }
        extern "system" fn close(_: Handle) -> i32 {
            assert_eq!(OPEN.get()[1], 0, "texturen släpps först");
            count(0, -1);
            1
        }
        extern "system" fn register(_: Handle, texture: Handle, _: u32, _: u32, access: u32) -> Handle {
            assert_eq!(access, 2);
            count(1, 1);
            texture
        }
        extern "system" fn unregister(_: Handle, _: Handle) -> i32 {
            assert_eq!(OPEN.get()[2], 0, "inte medan den är låst");
            count(1, -1);
            1
        }
        extern "system" fn lock(_: Handle, _: i32, _: *const Handle) -> i32 {
            count(2, 1);
            1
        }
        extern "system" fn unlock(_: Handle, _: i32, _: *const Handle) -> i32 {
            count(2, -1);
            1
        }
        extern "system" fn names() -> *const c_char {
            c"WGL_ARB_pixel_format WGL_NV_DX_interop2".as_ptr()
        }

        pub fn get(name: &CStr) -> *const c_void {
            match name.to_str().unwrap() {
                "glGetError" => error as *const c_void,
                "glGenTextures" | "glGenFramebuffers" => make as *const c_void,
                "glDeleteTextures" | "glDeleteFramebuffers" => delete as *const c_void,
                "glBindFramebuffer" => two as *const c_void,
                "glFramebufferTexture2D" => texture as *const c_void,
                "glCheckFramebufferStatus" => check as *const c_void,
                "glClearColor" => colour as *const c_void,
                "glClear" => clear as *const c_void,
                "glFinish" => finish as *const c_void,
                "wglDXOpenDeviceNV" => open as *const c_void,
                "wglDXCloseDeviceNV" => close as *const c_void,
                "wglDXRegisterObjectNV" => register as *const c_void,
                "wglDXUnregisterObjectNV" => unregister as *const c_void,
                "wglDXLockObjectsNV" => lock as *const c_void,
                "wglDXUnlockObjectsNV" => unlock as *const c_void,
                "wglGetExtensionsStringEXT" => names as *const c_void,
                _ => std::ptr::null(),
            }
        }
    }

    /// The whole way with a pretend OpenGL and Windows' own Direct3D: the film always goes on in the window
    /// when the chain cannot be built or shown, and everything that is opened is closed.
    #[test]
    fn filmen_visas_vad_som_an_hander() {
        let film = Some(Colour { transfer: Transfer::Pq, ..Colour::default() });
        let (plain, seen) = (std::cell::Cell::new(0), std::cell::Cell::new(0));
        let mut wide = Wide::default();
        wide.hdr(true);
        wide.window(1);
        let desk = wide.worker.as_ref().unwrap().desk.clone();
        // As if the screen were in HDR mode, and without the thread checking how it is.
        desk.change(|s| s.window = 0);
        std::thread::sleep(Duration::from_millis(100));
        desk.change(|s| s.screen = true);
        wide.window = 0;
        let frame = |wide: &mut Wide, colour, size| {
            let chain = wide.choose(&fake::get, false, colour, 0, size).is_some();
            let before = plain.get();
            let fine = wide.swap(|| {
                plain.set(plain.get() + 1);
                true
            });
            assert!(fine || chain, "fönstret går alltid");
            assert!(chain || plain.get() == before + 1);
            seen.set(seen.get() + i32::from(chain && fine));
            chain
        };
        assert!(!frame(&mut wide, film, [320, 180]), "den första väntar inte på bygget");
        let end = Instant::now() + Duration::from_secs(20);
        while desk.open().built.is_none() {
            assert!(Instant::now() < end, "tråden svarar inte");
            std::thread::sleep(Duration::from_millis(5));
        }
        for n in 0..30 {
            frame(&mut wide, film, if n < 20 { [320, 180] } else { [400, 226] });
        }
        println!("{} av 30 i kedjan, {:?} öppna", seen.get(), fake::OPEN.get());
        for _ in 0..3 {
            assert!(!frame(&mut wide, Some(Colour::default()), [400, 226]));
        }
        assert_eq!(fake::OPEN.get(), [0; 3], "allt är stängt när filmen är slut");
        wide.close(true);
    }

    /// Wine has no swap chain for DirectComposition. With one on an ordinary window the rest can still
    /// be run: the copy, the display, the film's values, a new size and the order when everything is released.
    #[test]
    fn bilderna_gar_genom_kedjan() {
        #[link(name = "user32", kind = "raw-dylib")]
        unsafe extern "system" {
            fn CreateWindowExW(extra: u32, class: *const u16, name: *const u16, style: u32, x: i32, y: i32, w: i32, h: i32, parent: Handle, menu: Handle, app: Handle, data: *const c_void) -> Handle;
            fn DestroyWindow(window: Handle) -> i32;
        }
        if std::env::var_os("DISPLAY").is_none_or(|d| d.is_empty()) && std::env::var_os("PROVA_MED").is_some() {
            println!("ingen skärm, så inget provades");
            return;
        }
        let class: Vec<u16> = "STATIC\0".encode_utf16().collect();
        // SAFETY: Windows' own window class, and everything lives to the end.
        unsafe {
            let window = CreateWindowExW(0, class.as_ptr(), null(), 0x9000_0000, 0, 0, 320, 180, null_mut(), null_mut(), null_mut(), null());
            let [device, context, dxgi, factory] = card(None).unwrap();
            let desc = ChainDesc { alpha: 0, ..chain_of([320, 180], TEN) };
            let chain = make!(&factory, 15, device.0 => Handle, window => Handle, &desc => *const ChainDesc, null_mut() => Handle, null_mut() => Handle).unwrap();
            let chain = chain.query(&CHAIN4).unwrap();
            let mut can = 0u32;
            println!("PQ: {:#010x}, {can}", call!(&chain, 37, PQ => u32, &mut can => *mut u32));
            let built = Built { device, context, chain, composition: dxgi.query(&DXGI_DEVICE).unwrap(), size: [320, 180] };
            println!("färgrymden: {:?}", built.colour());
            let Ok(mut stage) = Stage::new(built, &fake::get, window) else { panic!("no texture") };
            // As if it were already in the window, because Wine cannot do that.
            stage.place = Some([dxgi.query(&DXGI_DEVICE).unwrap(), dxgi.query(&DXGI_DEVICE).unwrap()]);
            stage.light = Light::of(&Colour { transfer: Transfer::Pq, ..Colour::default() });
            for size in [[320, 180], [200, 120], [1, 1], [320, 180]] {
                if size != stage.built.size {
                    // As in `begin`, but Wine says no to the color space last in `resize`.
                    stage.onto.detach();
                    println!("ny storlek: {:?}", stage.built.resize(size));
                    assert_eq!(stage.built.size, size, "ResizeBuffers");
                    stage.texture = stage.built.texture().unwrap();
                    assert!(stage.onto.attach(stage.texture.0));
                    stage.frames = 0;
                }
                for _ in 0..5 {
                    match stage.begin(size) {
                        Some(framebuffer) => assert_eq!(framebuffer, 7),
                        None => panic!("{size:?}, {:?}", stage.built.colour()),
                    }
                    stage.show(Instant::now()).map_err(|code| format!("{size:?}: {code:#010x}")).unwrap();
                }
                assert_eq!(stage.frames, 5);
            }
            assert!(stage.show(Instant::now()).is_err(), "inget är ritat");
            stage.place = None;
            drop(stage.close(true));
            assert_eq!(fake::OPEN.get(), [0; 3]);
            DestroyWindow(window);
        }
    }
}
