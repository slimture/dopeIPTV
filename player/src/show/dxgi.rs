//! HDR i Windows. Bilden ritas av OpenGL i en textur från Direct3D 11 och visas genom en svängkedja
//! i PQ och BT.2020 med tio bitar, för OpenGL självt har inget sätt att säga att en bild är i HDR.
//!
//! Svängkedjan läggs på fönstret med DirectComposition och inte direkt på dess handtag: ett fönster
//! som en gång har fått en sådan kedja går inte att rita i med OpenGL igen. Här ligger den ovanpå
//! fönstrets egen yta, bakom programmets knappar i det, och går att ta bort när filmen är slut.
//!
//! Allt som tar tid görs i en egen tråd: att fråga vad skärmen kan, och att öppna kortet och bygga
//! kedjan. Reglerna för när det byts står i `chain.rs`. Skrivet efter Microsofts beskrivningar av
//! DXGI, DirectComposition och Direct3D 11, och Khronos av WGL_NV_DX_interop2.
use super::Shared;
use super::chain::{Light, Rules, Step, Told};
use crate::gl::Renderer;
use crate::gl::onto::{self, Onto};
use crate::library::system32;
use crate::video::d3d11::direct::Luid;
use crate::video::d3d11::system::{AdapterDesc, Com, CreateDevice, DXGI_DEVICE, Guid, Hresult, MULTITHREAD, TextureDesc, made};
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
const TEXTURE2D: Guid = Guid(0x6f15aaf2, 0xd208, 0x4e89, [0x9a, 0xb4, 0x48, 0x95, 0x35, 0xd3, 0x4f, 0x9c]);
const COMPOSITION: Guid = Guid(0xc37ea93a, 0xe7aa, 0x450d, [0xb1, 0x6f, 0x97, 0x46, 0xcb, 0x04, 0x07, 0xf3]);

/// DXGI_FORMAT_R10G10B10A2_UNORM.
const TEN: u32 = 24;
/// DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020: PQ i BT.2020 med hela skalan. Så heter också en
/// skärm som är i HDR-läge.
const PQ: u32 = 12;
/// Så ofta ser vi efter om fönstret har bytt skärm eller skärmen har bytt läge.
const LOOK: Duration = Duration::from_millis(500);
/// Efter så många bilder ligger kedjan säkert ovanpå, och fönstret under kan bli svart.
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
    /// Skärmens färger, vitt, och dess mörkaste och ljusaste punkt.
    light: [f32; 11],
}

/// DXGI_SWAP_CHAIN_DESC1.
#[repr(C)]
struct ChainDesc {
    size: [u32; 2],
    format: u32,
    stereo: i32,
    samples: [u32; 2],
    usage: u32,
    count: u32,
    scaling: u32,
    effect: u32,
    alpha: u32,
    flags: u32,
}

const _: () = assert!(size_of::<ChainDesc>() == 48);
#[cfg(target_pointer_width = "64")]
const _: () = assert!(size_of::<OutputDesc>() == 152);

/// Kör funktionen på en plats i ett gränssnitts tabell. Svaret är ett Hresult.
macro_rules! call {
    ($com:expr, $slot:literal $(, $arg:expr => $kind:ty)*) => {{
        let com: &Com = $com;
        com.method::<unsafe extern "system" fn(Handle $(, $kind)*) -> Hresult>($slot)(com.0 $(, $arg)*)
    }};
}

/// Kör en funktion som skapar något och lägger det i sitt sista argument.
macro_rules! make {
    ($com:expr, $slot:literal $(, $arg:expr => $kind:ty)*) => {{
        let mut out = null_mut();
        let code = call!($com, $slot $(, $arg => $kind)*, &mut out => *mut Handle);
        made(code, out)
    }};
}

fn factory() -> Option<Com> {
    let found = system32("dxgi.dll", c"CreateDXGIFactory1")?;
    let mut out = null_mut();
    // SAFETY: funktionen har den typen.
    let code = unsafe { std::mem::transmute::<Handle, unsafe extern "system" fn(*const Guid, *mut Handle) -> Hresult>(found)(&FACTORY2, &mut out) };
    made(code, out).ok()
}

/// Kortets skärmar, eller datorns kort. EnumAdapters och EnumOutputs ligger på samma plats.
fn each(of: &Com) -> impl Iterator<Item = Com> {
    // SAFETY: `of` är en IDXGIFactory eller en IDXGIAdapter.
    (0..64).map_while(|n| unsafe { make!(of, 7, n => u32) }.ok())
}

/// Är skärmen i HDR-läge?
fn wide(factory: &Com, monitor: Handle) -> bool {
    each(factory).flat_map(|adapter| each(&adapter).collect::<Vec<_>>()).filter_map(|output| output.query(&OUTPUT6)).any(|output| {
        let mut desc = OutputDesc { name: [0; 32], area: [0; 4], attached: 0, rotation: 0, monitor: null_mut(), bits: 0, space: 0, light: [0.0; 11] };
        // SAFETY: IDXGIOutput6::GetDesc1.
        let code = unsafe { call!(&output, 27, &mut desc => *mut OutputDesc) };
        code >= 0 && desc.monitor == monitor && desc.space == PQ
    })
}

/// Det som tar tid att göra, och som inte hör till något fönster än.
struct Built {
    device: Com,
    context: Com,
    chain: Com,
    composition: Com,
    size: [u32; 2],
}

/// Det vi behöver finns inte i det här Windows.
const MISSING: Hresult = 0x8000_4002_u32 as i32;

/// Tre bilder som byts utan att vänta, sträckta om storleken inte stämmer, och utan genomskinlighet.
fn chain_of(size: [u32; 2]) -> ChainDesc {
    ChainDesc { size, format: TEN, stereo: 0, samples: [1, 0], usage: 0x20, count: 3, scaling: 0, effect: 4, alpha: 3, flags: 0 }
}

/// Kortet, dess kontext, samma sak för DXGI, och fabriken det kom från.
fn card(luid: Option<Luid>) -> Result<[Com; 4], Hresult> {
    let factory = factory().ok_or(MISSING)?;
    let same = |adapter: &Com| {
        let mut desc = AdapterDesc { description: [0; 128], ids: [0; 4], memory: [0; 3], luid: [0; 2] };
        // SAFETY: IDXGIAdapter::GetDesc.
        let code = unsafe { call!(adapter, 8, &mut desc => *mut AdapterDesc) };
        code >= 0 && luid.is_some_and(|luid| desc.luid.iter().flat_map(|part| part.to_ne_bytes()).eq(luid))
    };
    // Vet OpenGL inte sitt kort provar vi datorns första.
    let adapter = each(&factory).find(same);
    let create = system32("d3d11.dll", c"D3D11CreateDevice").ok_or(MISSING)?;
    const HARDWARE: u32 = 1;
    const BGRA: u32 = 0x20;
    let kind = if adapter.is_some() { 0 } else { HARDWARE };
    let (mut device, mut context) = (null_mut(), null_mut());
    // SAFETY: funktionen har den typen, utpekarna lever, och resten får vara tomt. 7 är D3D11_SDK_VERSION.
    unsafe {
        let create = std::mem::transmute::<Handle, CreateDevice>(create);
        let code = create(adapter.as_ref().map_or(null_mut(), |a| a.0), kind, null_mut(), BGRA, null(), 0, 7, &mut device, null_mut(), &mut context);
        let (device, context) = (made(code, device), made(code, context));
        let (device, context) = (device?, context?);
        // Tillägget i OpenGL vill ha kortet öppnat för flera trådar. SetMultithreadProtected, som svarar hur det var.
        call!(&device.query(&MULTITHREAD).ok_or(MISSING)?, 5, 1 => i32);
        let dxgi = device.query(&DXGI_DEVICE).ok_or(MISSING)?;
        // Kedjan ska komma från samma fabrik som kortet.
        let adapter = make!(&dxgi, 7)?;
        let factory = make!(&adapter, 6, &FACTORY2 => *const Guid)?;
        Ok([device, context, dxgi, factory])
    }
}

impl Built {
    fn new(luid: Option<Luid>, size: [u32; 2]) -> Result<Self, Hresult> {
        let compose = system32("dcomp.dll", c"DCompositionCreateDevice").ok_or(MISSING)?;
        let [device, context, dxgi, factory] = card(luid)?;
        let mut out = null_mut();
        // SAFETY: CreateSwapChainForComposition, CheckColorSpaceSupport, och `compose` har den typen.
        unsafe {
            let chain = make!(&factory, 24, device.0 => Handle, &chain_of(size) => *const ChainDesc, null_mut() => Handle)?;
            let chain = chain.query(&CHAIN4).ok_or(MISSING)?;
            let mut can = 0u32;
            let code = call!(&chain, 37, PQ => u32, &mut can => *mut u32);
            if code < 0 || can & 1 == 0 {
                return Err(if code < 0 { code } else { MISSING });
            }
            let compose = std::mem::transmute::<Handle, unsafe extern "system" fn(Handle, *const Guid, *mut Handle) -> Hresult>(compose);
            let composition = made(compose(dxgi.0, &COMPOSITION, &mut out), out)?;
            let built = Self { device, context, chain, composition, size };
            built.colour()?;
            Ok(built)
        }
    }

    fn colour(&self) -> Result<(), Hresult> {
        // SAFETY: IDXGISwapChain3::SetColorSpace1.
        let code = unsafe { call!(&self.chain, 38, PQ => u32) };
        if code < 0 { Err(code) } else { Ok(()) }
    }

    /// Texturen att rita i. Kedjans egna byter plats efter varje bild, och då är det osäkert om OpenGL
    /// har rätt en av dem. Priset är en kopia på kortet.
    fn texture(&self) -> Result<Com, Hresult> {
        const SHOWN_AND_DRAWN: u32 = 0x28;
        let [width, height] = self.size;
        let desc = TextureDesc { width, height, mips: 1, array: 1, format: TEN, samples: [1, 0], usage: 0, bind: SHOWN_AND_DRAWN, cpu: 0, misc: 0 };
        // SAFETY: CreateTexture2D, utan innehåll från början.
        unsafe { make!(&self.device, 5, &desc => *const TextureDesc, null() => *const c_void) }
    }

    fn resize(&mut self, size: [u32; 2]) -> Result<(), Hresult> {
        // SAFETY: ResizeBuffers. Ingen håller i någon av bilderna.
        let code = unsafe { call!(&self.chain, 13, 0 => u32, size[0] => u32, size[1] => u32, 0 => u32, 0 => u32) };
        if code < 0 {
            return Err(code);
        }
        self.size = size;
        self.colour()
    }
}

/// Kedjan i fönstret.
struct Stage {
    onto: Onto,
    texture: Com,
    built: Built,
    /// Platsen i fönstret, när första bilden är lämnad.
    place: Option<[Com; 2]>,
    window: Handle,
    told: Told,
    light: Option<Light>,
    /// Bilder sedan storleken ändrades.
    frames: u32,
}

// SAFETY: allt används i en tråd i taget.
unsafe impl Send for Stage {}

impl Stage {
    /// Ger tillbaka det byggda när det inte gick.
    ///
    /// # Safety
    /// Sammanhanget är aktivt.
    unsafe fn new(built: Built, get: Get, window: Handle) -> Result<Self, Built> {
        let Ok(texture) = built.texture() else { return Err(built) };
        // SAFETY: kortet och texturen lever tills `close`.
        unsafe {
            let Some(mut onto) = Onto::new(get, built.device.0) else { return Err(built) };
            if !onto.attach(texture.0) {
                onto.close();
                return Err(built);
            }
            Ok(Self { onto, texture, built, place: None, window, told: Told::default(), light: None, frames: 0 })
        }
    }

    /// Ytan att rita nästa bild i.
    fn begin(&mut self, size: [u32; 2]) -> Option<u32> {
        if self.built.size != size {
            self.onto.detach();
            self.built.resize(size).ok()?;
            self.texture = self.built.texture().ok()?;
            // SAFETY: texturen lever tills nästa `detach`.
            if !unsafe { self.onto.attach(self.texture.0) } {
                return None;
            }
            self.frames = 0;
        }
        self.onto.lock()
    }

    /// Visar det som ritades.
    fn show(&mut self, now: Instant) -> Result<(), Hresult> {
        const FAILED: Hresult = 0x8000_4005_u32 as i32;
        if !self.onto.unlock() {
            return Err(FAILED);
        }
        // SAFETY: GetBuffer, CopyResource (som inte svarar), SetHDRMetaData och Present. Kontexten
        // används bara i den här tråden sedan kedjan byggdes.
        unsafe {
            let Built { context, chain, .. } = &self.built;
            let back = make!(chain, 9, 0 => u32, &TEXTURE2D => *const Guid)?;
            context.method::<unsafe extern "system" fn(Handle, Handle, Handle)>(47)(context.0, back.0, self.texture.0);
            drop(back);
            if let Some(light) = self.light.filter(|light| self.told.news(*light, now)) {
                // Bara ett råd till skärmen, så ett nej gör inget.
                call!(chain, 40, 1 => u32, size_of::<Light>() as u32 => u32, &raw const light => *const Light);
            }
            // Väntar inte på skärmen, som i fönstret.
            let code = call!(chain, 8, 0 => u32, 0 => u32);
            if code < 0 {
                return Err(code);
            }
        }
        self.frames = self.frames.saturating_add(1);
        if self.place.is_none() { self.put() } else { Ok(()) }
    }

    /// Lägger kedjan ovanpå fönstrets yta. Tills bilden i den är klar syns det som ligger under.
    fn put(&mut self) -> Result<(), Hresult> {
        let all = &self.built.composition;
        // SAFETY: CreateTargetForHwnd bakom fönstrets barn, CreateVisual, SetContent, SetRoot och Commit.
        unsafe {
            let target = make!(all, 6, self.window => Handle, 0 => i32)?;
            let visual = make!(all, 7)?;
            let codes = [call!(&visual, 15, self.built.chain.0 => Handle), call!(&target, 3, visual.0 => Handle), call!(all, 3)];
            if let Some(&code) = codes.iter().find(|&&code| code < 0) {
                return Err(code);
            }
            self.place = Some([target, visual]);
        }
        Ok(())
    }

    /// Tar bort kedjan ur fönstret, som inte rörs mer. Resten får någon annan släppa.
    fn close(mut self, current: bool) -> (Built, Com) {
        if let Some([target, visual]) = self.place.take() {
            // SAFETY: SetRoot utan något, och Commit.
            unsafe {
                call!(&target, 3, null_mut() => Handle);
                drop((visual, target));
                call!(&self.built.composition, 3);
            }
        }
        if current {
            self.onto.close();
        } // Annars går det inte att släppa det som OpenGL har.
        (self.built, self.texture)
    }
}

#[derive(Default)]
struct Slot {
    /// Fönstret vars skärm vi ser efter, eller noll för inget.
    window: usize,
    /// Dess skärm är i HDR-läge.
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

    /// `told` anropas när det finns något nytt att rita efter.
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
            // SAFETY: ett fönster som är borta ger bara den vanliga skärmen. 2 är den närmaste.
            let monitor = unsafe { MonitorFromWindow(window as Handle, 2) };
            // SAFETY: IDXGIFactory1::IsCurrent, som säger nej när något om skärmarna har ändrats.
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

/// HDR för ett fönster åt `wgl.rs`. Allt anropas i visningstråden.
#[derive(Default)]
pub(super) struct Wide {
    /// Programmet säger att skärmen får visa HDR.
    on: bool,
    window: usize,
    shared: Option<Arc<Shared>>,
    worker: Option<Worker>,
    rules: Rules,
    stage: Option<Stage>,
    /// Den som ska bort när nästa bild ligger i fönstret.
    old: Option<Stage>,
    /// Bilden ritas i `stage`.
    drawing: bool,
    /// OpenGL:s kort, när det är frågat. Inget om det inte går att rita åt Direct3D.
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

    /// Ser efter vad fönstrets skärm kan, när någon vill veta det.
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

    /// Fönstret rörs inte mer efter det här. `current`: sammanhanget är aktivt.
    pub(super) fn close(&mut self, current: bool) {
        (self.rules, self.drawing) = (Rules::default(), false);
        for stage in [self.stage.take(), self.old.take()].into_iter().flatten() {
            let (built, texture) = stage.close(current);
            self.discard(built, Some(texture));
        }
    }

    /// Var bilden ska ritas. Som `Screen::aim`, med sammanhanget aktivt.
    pub(super) fn aim(&mut self, get: Get, renderer: &mut Renderer, picture: Option<&Picture>, at: (u32, bool), size: [i32; 2]) -> (u32, bool) {
        let colour = picture.map(|p| p.format.colours());
        let framebuffer = self.choose(get, renderer.software(), colour, at.0, size);
        renderer.set_hdr(framebuffer.is_some());
        let Some(framebuffer) = framebuffer else { return at };
        // Direct3D har första raden överst, och OpenGL underst.
        (framebuffer, !at.1)
    }

    /// Ytan i kedjan, eller inget när bilden ska till fönstret.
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
                // SAFETY: sammanhanget är aktivt.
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
            // SAFETY: som ovan.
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

    /// Visar det som ritades. `plain` byter fönstrets egen buffert.
    pub(super) fn swap(&mut self, plain: impl Fn() -> bool) -> bool {
        let now = Instant::now();
        if !std::mem::take(&mut self.drawing) {
            let fine = plain();
            if let Some(old) = self.old.take_if(|_| fine) {
                // Bilden ska ligga i fönstret innan det som täcker den försvinner.
                old.onto.finish();
                let (built, texture) = old.close(true);
                self.discard(built, Some(texture));
            }
            return fine;
        }
        let Some(stage) = &mut self.stage else { return false };
        if stage.show(now).is_err() {
            // Samma bild ritas i fönstret i stället, och tills dess syns den förra.
            self.rules.failed(now);
            self.old = self.stage.take();
            return false;
        }
        self.rules.worked();
        if stage.frames == SETTLED {
            // Annars skymtar en gammal bild när fönstret växer eller kedjan tas bort.
            stage.onto.blacken();
            plain();
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Under Wine finns det mesta inte. Då ska svaret vara ett nej, och inget får hänga eller krascha.
    #[test]
    fn skarmen_och_kedjan_svarar() {
        let Some(factory) = factory() else {
            // Wine utan skärm har ingen DXGI alls. Då ska kedjan nekas, inte krascha.
            println!("ingen DXGI");
            assert!(Built::new(None, [320, 180]).is_err());
            return;
        };
        // SAFETY: utan fönster blir det den vanliga skärmen. 1 är MONITOR_DEFAULTTOPRIMARY.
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
        assert_eq!(Arc::strong_count(&desk), 1, "tråden är slut");
    }

    /// OpenGL och drivrutinens tillägg som bara räknar, för Wine har inte tillägget.
    mod fake {
        use super::Handle;
        use std::cell::Cell;
        use std::ffi::{CStr, c_char, c_void};

        thread_local! {
            /// Öppnade kort, registrerade texturer och låsta, just nu.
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
            // SAFETY: OpenGL får så många platser.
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

    /// Hela vägen med ett låtsat OpenGL och Windows egna Direct3D: filmen går alltid vidare i fönstret
    /// när kedjan inte går att bygga eller visa, och allt som öppnas stängs.
    #[test]
    fn filmen_visas_vad_som_an_hander() {
        let film = Some(Colour { transfer: Transfer::Pq, ..Colour::default() });
        let (plain, seen) = (std::cell::Cell::new(0), std::cell::Cell::new(0));
        let mut wide = Wide::default();
        wide.hdr(true);
        wide.window(1);
        let desk = wide.worker.as_ref().unwrap().desk.clone();
        // Som om skärmen var i HDR-läge, och utan att tråden ser efter hur det är.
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

    /// Wine har ingen svängkedja för DirectComposition. Med en på ett vanligt fönster går ändå resten
    /// att köra: kopian, visningen, uppgifterna om filmen, ny storlek och ordningen när allt släpps.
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
        // SAFETY: Windows egen fönsterklass, och allt lever till slutet.
        unsafe {
            let window = CreateWindowExW(0, class.as_ptr(), null(), 0x9000_0000, 0, 0, 320, 180, null_mut(), null_mut(), null_mut(), null());
            let [device, context, dxgi, factory] = card(None).unwrap();
            let desc = ChainDesc { alpha: 0, ..chain_of([320, 180]) };
            let chain = make!(&factory, 15, device.0 => Handle, window => Handle, &desc => *const ChainDesc, null_mut() => Handle, null_mut() => Handle).unwrap();
            let chain = chain.query(&CHAIN4).unwrap();
            let mut can = 0u32;
            println!("PQ: {:#010x}, {can}", call!(&chain, 37, PQ => u32, &mut can => *mut u32));
            let built = Built { device, context, chain, composition: dxgi.query(&DXGI_DEVICE).unwrap(), size: [320, 180] };
            println!("färgrymden: {:?}", built.colour());
            let Ok(mut stage) = Stage::new(built, &fake::get, window) else { panic!("ingen textur") };
            // Som om den redan låg i fönstret, för det kan Wine inte.
            stage.place = Some([dxgi.query(&DXGI_DEVICE).unwrap(), dxgi.query(&DXGI_DEVICE).unwrap()]);
            stage.light = Light::of(&Colour { transfer: Transfer::Pq, ..Colour::default() });
            for size in [[320, 180], [200, 120], [1, 1], [320, 180]] {
                if size != stage.built.size {
                    // Som i `begin`, men Wine säger nej till färgrymden sist i `resize`.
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
