//! Tar emot bilder från Direct3D 11 i Windows utan att de går genom datorns minne, från
//! src/video/d3d11/direct.rs. Två vägar: helst WGL_NV_DX_interop2, som drivrutinerna från
//! AMD, Intel och NVIDIA har, och annars GL_EXT_memory_object_win32 med låset i texturen
//! (GL_EXT_win32_keyed_mutex).
//!
//! OpenGL har texturerna bara medan den kopierar dem till sina egna. Så kan avkodaren få
//! dem direkt, den som vill läsa punkterna behöver aldrig vänta på nästa bild, och
//! resten ritas precis som när bilden kom genom minnet.
use super::share::{functions, has};
use crate::video::d3d11::direct::{Image, Luid, Sheets, Surface, Viewer, Way, refuse};
use crate::video::{self, Picture, Pixels};
use std::any::Any;
use std::ffi::{CStr, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Weak};

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;
type Handle = *mut c_void;

/// Söker bara i Windows. Proven slår på det på andra system.
pub static HERE: AtomicBool = AtomicBool::new(cfg!(windows));

functions! {
    Calls {
        get_error = c"glGetError"() -> u32;
        get_integer = c"glGetIntegerv"(u32, *mut i32);
        gen_textures = c"glGenTextures"(i32, *mut u32);
        delete_textures = c"glDeleteTextures"(i32, *const u32);
        bind_texture = c"glBindTexture"(u32, u32);
        tex_parameter = c"glTexParameteri"(u32, u32, i32);
        tex_image = c"glTexImage2D"(u32, i32, i32, i32, i32, i32, u32, u32, *const c_void);
        gen_framebuffers = c"glGenFramebuffers"(i32, *mut u32);
        delete_framebuffers = c"glDeleteFramebuffers"(i32, *const u32);
        bind_framebuffer = c"glBindFramebuffer"(u32, u32);
        framebuffer_texture = c"glFramebufferTexture2D"(u32, u32, u32, u32, i32);
        check = c"glCheckFramebufferStatus"(u32) -> u32;
        blit = c"glBlitFramebuffer"(i32, i32, i32, i32, i32, i32, i32, i32, u32, u32);
    }
    Interop {
        open = c"wglDXOpenDeviceNV"(Handle) -> Handle;
        close = c"wglDXCloseDeviceNV"(Handle) -> i32;
        register = c"wglDXRegisterObjectNV"(Handle, Handle, u32, u32, u32) -> Handle;
        unregister = c"wglDXUnregisterObjectNV"(Handle, Handle) -> i32;
        lock = c"wglDXLockObjectsNV"(Handle, i32, *const Handle) -> i32;
        unlock = c"wglDXUnlockObjectsNV"(Handle, i32, *const Handle) -> i32;
    }
    Objects {
        create = c"glCreateMemoryObjectsEXT"(i32, *mut u32);
        delete = c"glDeleteMemoryObjectsEXT"(i32, *const u32);
        parameter = c"glMemoryObjectParameterivEXT"(u32, u32, *const i32);
        import = c"glImportMemoryWin32HandleEXT"(u32, u64, u32, Handle);
        storage = c"glTexStorageMem2DEXT"(u32, i32, u32, i32, i32, u32, u64);
        acquire = c"glAcquireKeyedMutexWin32EXT"(u32, u64, u32) -> u8;
        release = c"glReleaseKeyedMutexWin32EXT"(u32, u64) -> u8;
    }
    Names {
        all = c"wglGetExtensionsStringEXT"() -> *const c_char;
    }
    NamesOf {
        context = c"wglGetCurrentDC"() -> Handle;
        all = c"wglGetExtensionsStringARB"(Handle) -> *const c_char;
    }
    Card {
        get_bytes = c"glGetUnsignedBytevEXT"(u32, *mut u8);
    }
}

const TEXTURE: u32 = 0x0de1;
const READ: u32 = 0x8ca8;
const DRAW: u32 = 0x8ca9;
const COMPLETE: u32 = 0x8cd5;
const LUID: u32 = 0x9599;
const DEDICATED: u32 = 0x9581;
const D3D11_IMAGE_KMT: u32 = 0x958c;
/// Låset i texturen har bara ett nummer: antingen har Direct3D den eller OpenGL.
const KEY: u64 = 0;
/// Så många millisekunder väntar vi på låset. Det är ledigt när bilden kommer hit.
const PATIENCE: u32 = 100;

/// En bild från kortet som är öppnad här.
struct Opened {
    id: u64,
    /// Så att den kan stängas när strömmen är slut.
    image: Weak<Image>,
    /// Texturerna i Direct3D lever tills de är stängda här.
    _sheets: Arc<dyn Sheets>,
    textures: [u32; 2],
    /// Drivrutinens namn på dem, för `Way::Interop`.
    objects: [Handle; 2],
    /// Minnet bakom dem, för `Way::Mutex`.
    memory: [u32; 2],
}

/// Kortet, öppnat för `Way::Interop`.
struct Device {
    card: Handle,
    handle: Handle,
    _keep: Arc<dyn Any + Send + Sync>,
}

pub struct Share {
    f: Calls,
    interop: Option<Interop>,
    objects: Option<Objects>,
    /// Vägen som används, tills ingen är kvar.
    way: Option<Way>,
    luid: Option<Luid>,
    /// Så länge den finns lämnar avkodaren sina bilder på kortet.
    viewer: Option<Viewer>,
    device: Option<Device>,
    opened: Vec<Opened>,
    framebuffers: [u32; 2],
    /// Våra egna texturer, och vad de är gjorda för.
    textures: [u32; 2],
    made_for: Option<((u32, u32), bool)>,
}

// SAFETY: som för `Renderer`: allt sker där sammanhanget är aktivt.
unsafe impl Send for Share {}

fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    let (width, height) = surface.image.size;
    let same = (surface.at.0 as usize, surface.at.1 as usize) == *at && (width as usize, height as usize) == (picture.format.width, picture.format.height);
    same.then_some(surface)
}

/// Är det en yta från Direct3D 11?
pub fn takes(owner: &dyn video::Card) -> bool {
    owner.any().is::<Surface>()
}

/// Finns tillägget bland dem som hör till fönstersystemet?
///
/// # Safety
/// Sammanhanget är aktivt.
pub(super) unsafe fn window_has(get: Get, name: &[u8]) -> bool {
    // SAFETY: enligt ovan.
    let all = unsafe {
        match (Names::load(get), NamesOf::load(get)) {
            (Some(names), _) => (names.all)(),
            (None, Some(names)) => (names.all)((names.context)()),
            _ => null(),
        }
    };
    // SAFETY: en text från drivrutinen, med avslutande nolla.
    !all.is_null() && unsafe { CStr::from_ptr(all) }.to_bytes().split(|&b| b == b' ').any(|word| word == name)
}

impl Share {
    /// `None` när OpenGL inte kan ta emot något.
    ///
    /// # Safety
    /// Sammanhanget är aktivt, som för `Renderer`.
    pub unsafe fn new(get: Get) -> Option<Self> {
        if !HERE.load(Ordering::Relaxed) {
            return None;
        }
        // SAFETY: enligt ovan. Funktionerna kan gå att hitta fast tilläggen inte finns.
        unsafe {
            let interop = Interop::load(get).filter(|_| window_has(get, b"WGL_NV_DX_interop2"));
            let outside = has(get, c"GL_EXT_memory_object") && has(get, c"GL_EXT_memory_object_win32");
            let objects = Objects::load(get).filter(|_| outside && has(get, c"GL_EXT_win32_keyed_mutex"));
            let f = Calls::load(get).filter(|_| interop.is_some() || objects.is_some());
            let Some(f) = f else {
                refuse("OpenGL saknar WGL_NV_DX_interop2");
                return None;
            };
            let luid = Card::load(get).filter(|_| outside).and_then(|card| {
                Self::clear(&f);
                let mut luid = [0; 8];
                (card.get_bytes)(LUID, luid.as_mut_ptr());
                ((f.get_error)() == 0 && luid != [0; 8]).then_some(luid)
            });
            let mut new = Self { f, interop, objects, way: None, luid, viewer: None, device: None, opened: Vec::new(), framebuffers: [0; 2], textures: [0; 2], made_for: None };
            new.way = if new.interop.is_some() { Some(Way::Interop) } else { Some(Way::Mutex) };
            (new.f.gen_framebuffers)(2, new.framebuffers.as_mut_ptr());
            (new.f.gen_textures)(2, new.textures.as_mut_ptr());
            new.enable(true);
            Some(new)
        }
    }

    /// Gamla fel är någon annans.
    unsafe fn clear(f: &Calls) {
        // SAFETY: sammanhanget är aktivt.
        (0..16).take_while(|_| unsafe { (f.get_error)() } != 0).for_each(drop);
    }

    /// Tar emot bilder från kortet, eller låter dem gå genom minnet.
    pub fn enable(&mut self, on: bool) {
        self.viewer = self.way.filter(|_| on).map(|way| Viewer::new(self.luid, way));
    }

    /// Texturerna med bildens ljusstyrka och färger, om den går att rita från kortet.
    /// Anropas en gång när bilden är ny.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn textures(&mut self, picture: &Picture) -> Option<[u32; 2]> {
        // SAFETY: enligt ovan.
        unsafe { self.sweep() };
        self.viewer.as_ref()?;
        let image = &surface(picture)?.image;
        // En bild som gjordes för den andra vägen, eller för ett annat kort, går genom minnet.
        if Some(image.way) != self.way {
            return None;
        }
        // SAFETY: enligt ovan.
        if unsafe { self.copy(image) } {
            return Some(self.textures);
        }
        // Den andra vägen, om den finns, och annars minnet för resten.
        // SAFETY: enligt ovan.
        unsafe { self.close(true) };
        self.way = self.way.filter(|way| *way == Way::Interop && self.objects.is_some()).map(|_| Way::Mutex);
        if self.way.is_none() {
            refuse("OpenGL tog inte emot kortets minne");
        }
        self.enable(true);
        None
    }

    /// Kopierar bilden till våra egna texturer. Det som var valt väljs igen, för den som
    /// ritar har redan ställt in sin yta.
    unsafe fn copy(&mut self, image: &Arc<Image>) -> bool {
        let _held = image.hold();
        // SAFETY: sammanhanget är aktivt.
        unsafe {
            Self::clear(&self.f);
            let at = match self.opened.iter().position(|o| o.id == image.id) {
                Some(at) => at,
                None => {
                    let Some(opened) = self.open(image) else { return false };
                    self.opened.push(opened);
                    self.opened.len() - 1
                }
            };
            if !self.lock(&self.opened[at], image.way) {
                return false;
            }
            let (mut read, mut draw) = (0, 0);
            (self.f.get_integer)(0x8caa, &mut read);
            (self.f.get_integer)(0x8ca6, &mut draw);
            let fresh = self.made_for != Some((image.size, image.deep));
            let copied = (0..2).all(|n| self.copy_sheet(self.opened[at].textures[n], n, image, fresh));
            (self.f.framebuffer_texture)(READ, 0x8ce0, TEXTURE, 0, 0);
            (self.f.bind_framebuffer)(READ, read as u32);
            (self.f.bind_framebuffer)(DRAW, draw as u32);
            let good = self.unlock(&self.opened[at], image.way) && copied && (self.f.get_error)() == 0;
            self.made_for = good.then_some((image.size, image.deep));
            good
        }
    }

    unsafe fn copy_sheet(&self, from: u32, n: usize, image: &Image, fresh: bool) -> bool {
        let f = &self.f;
        let (w, h) = ((image.size.0 >> n) as i32, (image.size.1 >> n) as i32);
        // SAFETY: sammanhanget är aktivt, och texturerna är låsta för OpenGL.
        unsafe {
            if fresh {
                let channels = [0x1903, 0x8227][n];
                let kind = if image.deep { 0x1403 } else { 0x1401 };
                (f.bind_texture)(TEXTURE, self.textures[n]);
                (f.tex_image)(TEXTURE, 0, format(n, image.deep) as i32, w, h, 0, channels, kind, null());
                for (what, value) in [(0x2800, 0x2601), (0x2801, 0x2601), (0x2802, 0x812f), (0x2803, 0x812f)] {
                    (f.tex_parameter)(TEXTURE, what, value);
                }
            }
            (f.bind_framebuffer)(READ, self.framebuffers[0]);
            (f.framebuffer_texture)(READ, 0x8ce0, TEXTURE, from, 0);
            (f.bind_framebuffer)(DRAW, self.framebuffers[1]);
            (f.framebuffer_texture)(DRAW, 0x8ce0, TEXTURE, self.textures[n], 0);
            if fresh && [READ, DRAW].iter().any(|&which| (f.check)(which) != COMPLETE) {
                return false;
            }
            (f.blit)(0, 0, w, h, 0, 0, w, h, 0x4000, 0x2600);
        }
        true
    }

    /// Texturerna är OpenGL:s, och allt som Direct3D gjorde med dem är klart.
    unsafe fn lock(&self, opened: &Opened, way: Way) -> bool {
        // SAFETY: sammanhanget är aktivt, och bilden är öppnad på den vägen.
        unsafe {
            match (way, &self.interop, &self.device, &self.objects) {
                (Way::Interop, Some(interop), Some(device), _) => (interop.lock)(device.handle, 2, opened.objects.as_ptr()) != 0,
                (Way::Mutex, _, _, Some(objects)) => {
                    let first = (objects.acquire)(opened.memory[0], KEY, PATIENCE) != 0;
                    let both = first && (objects.acquire)(opened.memory[1], KEY, PATIENCE) != 0;
                    if first && !both {
                        (objects.release)(opened.memory[0], KEY);
                    }
                    both
                }
                _ => false,
            }
        }
    }

    /// Direct3D får tillbaka dem när kortet är klart med det som OpenGL gjorde.
    unsafe fn unlock(&self, opened: &Opened, way: Way) -> bool {
        // SAFETY: som `lock`.
        unsafe {
            match (way, &self.interop, &self.device, &self.objects) {
                (Way::Interop, Some(interop), Some(device), _) => (interop.unlock)(device.handle, 2, opened.objects.as_ptr()) != 0,
                (Way::Mutex, _, _, Some(objects)) => opened.memory.map(|memory| (objects.release)(memory, KEY) != 0) == [true; 2],
                _ => false,
            }
        }
    }

    unsafe fn open(&mut self, image: &Arc<Image>) -> Option<Opened> {
        let sheets = &image.sheets;
        let mut new = Opened { id: image.id, image: Arc::downgrade(image), _sheets: sheets.clone(), textures: [0; 2], objects: [null_mut(); 2], memory: [0; 2] };
        // SAFETY: sammanhanget är aktivt, och texturerna lever så länge `sheets` gör det.
        let made = unsafe {
            if image.way == Way::Interop && self.device.as_ref().is_none_or(|device| device.card != sheets.device()) {
                // Ett kort i taget. Det förra är borta.
                self.close(true);
                let handle = (self.interop.as_ref()?.open)(sheets.device());
                if handle.is_null() {
                    return None;
                }
                self.device = Some(Device { card: sheets.device(), handle, _keep: sheets.keep() });
            }
            (self.f.gen_textures)(2, new.textures.as_mut_ptr());
            match (image.way, &self.interop, &self.device, &self.objects) {
                (Way::Interop, Some(interop), Some(device), _) => (0..2).all(|n| {
                    // Bara för att läsas.
                    new.objects[n] = (interop.register)(device.handle, sheets.texture(n), new.textures[n], TEXTURE, 0);
                    !new.objects[n].is_null()
                }),
                (Way::Mutex, _, _, Some(objects)) => {
                    (objects.create)(2, new.memory.as_mut_ptr());
                    (0..2).all(|n| {
                        (objects.parameter)(new.memory[n], DEDICATED, &1);
                        // Storleken ska vara noll för sådana handtag.
                        (objects.import)(new.memory[n], 0, D3D11_IMAGE_KMT, sheets.handle(n));
                        if (self.f.get_error)() != 0 {
                            return false;
                        }
                        (self.f.bind_texture)(TEXTURE, new.textures[n]);
                        (objects.storage)(TEXTURE, 1, format(n, image.deep), (image.size.0 >> n) as i32, (image.size.1 >> n) as i32, new.memory[n], 0);
                        (self.f.get_error)() == 0
                    })
                }
                _ => false,
            }
        };
        if !made {
            // SAFETY: som ovan.
            unsafe { self.delete(&new) };
        }
        made.then_some(new)
    }

    unsafe fn delete(&self, opened: &Opened) {
        // SAFETY: sammanhanget är aktivt, och inget av det är låst. Noll får släppas.
        unsafe {
            if let (Some(interop), Some(device)) = (&self.interop, &self.device) {
                opened.objects.iter().filter(|object| !object.is_null()).for_each(|&object| {
                    (interop.unregister)(device.handle, object);
                });
            }
            (self.f.delete_textures)(2, opened.textures.as_ptr());
            if let Some(objects) = self.objects.as_ref().filter(|_| opened.memory != [0; 2]) {
                (objects.delete)(2, opened.memory.as_ptr());
            }
        }
    }

    /// Stänger bilder vars ström är slut, eller alla och kortet med dem.
    unsafe fn close(&mut self, all: bool) {
        let (gone, keep): (Vec<Opened>, _) = std::mem::take(&mut self.opened).into_iter().partition(|o| all || o.image.strong_count() == 0);
        self.opened = keep;
        // SAFETY: som `delete`. Kortet stängs när inget längre är öppnat genom det.
        unsafe {
            gone.iter().for_each(|opened| self.delete(opened));
            if all && let Some((device, interop)) = self.device.take().zip(self.interop.as_ref()) {
                (interop.close)(device.handle);
            }
        }
    }

    /// Släpper det som ingen använder mer.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn sweep(&mut self) {
        if self.opened.iter().any(|o| o.image.strong_count() == 0) {
            // SAFETY: enligt ovan.
            unsafe { self.close(false) };
        }
    }

    /// När den som ritar släpps.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn end(&mut self) {
        self.viewer = None;
        // SAFETY: enligt ovan.
        unsafe {
            self.close(true);
            (self.f.delete_textures)(2, self.textures.as_ptr());
            (self.f.delete_framebuffers)(2, self.framebuffers.as_ptr());
        }
    }
}

/// R8 och RG8, eller R16 och RG16.
fn format(sheet: usize, deep: bool) -> u32 {
    [[0x8229, 0x822b], [0x822a, 0x822c]][usize::from(deep)][sheet]
}
