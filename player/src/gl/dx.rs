//! Receives pictures from Direct3D 11 in Windows without them going through the computer's memory, from
//! src/video/d3d11/direct.rs. Two ways: preferably WGL_NV_DX_interop2, which the drivers from
//! AMD, Intel and NVIDIA have, and otherwise GL_EXT_memory_object_win32 with the lock in the texture
//! (GL_EXT_win32_keyed_mutex).
//!
//! OpenGL only has the textures while it copies them to its own. This way the decoder can get
//! them right away, whoever wants to read the pixels never has to wait for the next picture, and
//! the rest is drawn exactly as when the picture came through memory.
//!
//! In the first way some drivers let the lock wait for everything that the decoder has given the GPU.
//! If that takes a large part of the time, the pictures that come after are handed over in the second way.
use super::share::{functions, has};
use crate::video::d3d11::direct::{Image, Luid, Sheets, Surface, Viewer, Way, refuse, unfit};
use crate::video::{self, Picture, Pixels};
use std::any::Any;
use std::ffi::{CStr, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Weak};
use std::time::{Duration, Instant};

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;
type Handle = *mut c_void;

/// Only searches in Windows. The tests turn it on on other systems.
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
/// The lock in the texture has only one number: either Direct3D has it or OpenGL.
const KEY: u64 = 0;
/// How many milliseconds we wait for the lock. It is free when the picture gets here.
const PATIENCE: u32 = 100;
/// The fetching is judged after this long and this many pictures, and is slow when it takes more than
/// one part in `SHARE` of the time.
const JUDGE: Duration = Duration::from_secs(1);
const FEWEST: u32 = 20;
const SHARE: u32 = 3;

pub const OTHER_WAY: &str = "the picture is shown straight from the GPU, in the other way because OpenGL waited too long for each one";
pub const NO_OTHER: &str = "the picture is shown straight from the GPU, but OpenGL waits long for each one and has no other way";
pub const BACK: &str = "the picture is shown straight from the GPU, in the first way again because the other one was no better";

/// How long the fetching takes.
struct Pace {
    since: Instant,
    spent: Duration,
    count: u32,
}

impl Pace {
    fn new() -> Self {
        Self { since: Instant::now(), spent: Duration::ZERO, count: 0 }
    }

    /// The time for a picture, when it has been measured long enough and is too much.
    fn add(&mut self, took: Duration) -> Option<Duration> {
        self.spent += took;
        self.count += 1;
        let whole = self.since.elapsed();
        if whole < JUDGE || self.count < FEWEST {
            return None;
        }
        let done = std::mem::replace(self, Self::new());
        (done.spent * SHARE > whole).then(|| done.spent / done.count)
    }
}

/// A picture from the GPU that is opened here.
struct Opened {
    id: u64,
    /// So that it can be closed when the stream has ended.
    image: Weak<Image>,
    /// The textures in Direct3D live until they are closed here.
    _sheets: Arc<dyn Sheets>,
    textures: [u32; 2],
    /// The driver's names for them, for `Way::Interop`.
    objects: [Handle; 2],
    /// The memory behind them, for `Way::Mutex`.
    memory: [u32; 2],
}

/// The GPU, opened for `Way::Interop`.
struct Device {
    card: Handle,
    handle: Handle,
    _keep: Arc<dyn Any + Send + Sync>,
}

pub struct Share {
    f: Calls,
    interop: Option<Interop>,
    objects: Option<Objects>,
    /// The way that is used, until none is left.
    way: Option<Way>,
    luid: Option<Luid>,
    /// As long as it exists, the decoder leaves its pictures on the GPU.
    viewer: Option<Viewer>,
    device: Option<Device>,
    opened: Vec<Opened>,
    framebuffers: [u32; 2],
    /// The one being drawn.
    now: Own,
    /// A picture that is fetched before it is to be shown.
    next: Own,
    ahead: Option<Arc<Picture>>,
    pace: Pace,
    /// The way was changed because it was slow. Pictures made for either are then accepted, except
    /// for a way that has failed.
    turned: bool,
    failed: Option<Way>,
    /// What a picture took in the first way, until the other one has been compared with it.
    before: Option<Duration>,
    /// What the log should say about it.
    note: Option<&'static str>,
}

/// Our own textures, and what they are made for.
#[derive(Default)]
struct Own {
    textures: [u32; 2],
    made_for: Option<((u32, u32), bool)>,
}

// SAFETY: as for `Renderer`: everything happens where the context is current.
unsafe impl Send for Share {}

fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    let (width, height) = surface.image.size;
    let same = (surface.at.0 as usize, surface.at.1 as usize) == *at && (width as usize, height as usize) == (picture.format.width, picture.format.height);
    same.then_some(surface)
}

/// Is it a surface from Direct3D 11?
pub fn takes(owner: &dyn video::Card) -> bool {
    owner.any().is::<Surface>()
}

/// Is the extension among those that belong to the window system?
///
/// # Safety
/// The context is current.
pub(super) unsafe fn window_has(get: Get, name: &[u8]) -> bool {
    // SAFETY: as stated above.
    let all = unsafe {
        match (Names::load(get), NamesOf::load(get)) {
            (Some(names), _) => (names.all)(),
            (None, Some(names)) => (names.all)((names.context)()),
            _ => null(),
        }
    };
    // SAFETY: a text from the driver, with a terminating zero.
    !all.is_null() && unsafe { CStr::from_ptr(all) }.to_bytes().split(|&b| b == b' ').any(|word| word == name)
}

impl Share {
    /// `None` when OpenGL cannot receive anything.
    ///
    /// # Safety
    /// The context is current, as for `Renderer`.
    pub unsafe fn new(get: Get) -> Option<Self> {
        if !HERE.load(Ordering::Relaxed) {
            return None;
        }
        // SAFETY: as stated above. The functions can be found even though the extensions do not exist.
        unsafe {
            let interop = Interop::load(get).filter(|_| window_has(get, b"WGL_NV_DX_interop2"));
            let outside = has(get, c"GL_EXT_memory_object") && has(get, c"GL_EXT_memory_object_win32");
            let objects = Objects::load(get).filter(|_| outside && has(get, c"GL_EXT_win32_keyed_mutex"));
            let f = Calls::load(get).filter(|_| interop.is_some() || objects.is_some());
            let Some(f) = f else {
                refuse("OpenGL lacks WGL_NV_DX_interop2");
                return None;
            };
            let luid = Card::load(get).filter(|_| outside).and_then(|card| {
                Self::clear(&f);
                let mut luid = [0; 8];
                (card.get_bytes)(LUID, luid.as_mut_ptr());
                ((f.get_error)() == 0 && luid != [0; 8]).then_some(luid)
            });
            let mut new = Self { f, interop, objects, way: None, luid, viewer: None, device: None, opened: Vec::new(), framebuffers: [0; 2], now: Own::default(), next: Own::default(), ahead: None, pace: Pace::new(), turned: false, failed: None, before: None, note: None };
            new.way = if new.interop.is_some() { Some(Way::Interop) } else { Some(Way::Mutex) };
            (new.f.gen_framebuffers)(2, new.framebuffers.as_mut_ptr());
            for own in [&mut new.now, &mut new.next] {
                (new.f.gen_textures)(2, own.textures.as_mut_ptr());
            }
            new.enable(true);
            Some(new)
        }
    }

    /// Old errors are someone else's.
    unsafe fn clear(f: &Calls) {
        // SAFETY: the context is current.
        (0..16).take_while(|_| unsafe { (f.get_error)() } != 0).for_each(drop);
    }

    /// Receives pictures from the GPU, or lets them go through memory.
    pub fn enable(&mut self, on: bool) {
        self.viewer = self.way.filter(|_| on).map(|way| Viewer::new(self.luid, way, self.note));
    }

    fn accepts(&self, way: Way) -> bool {
        self.viewer.is_some() && (self.way == Some(way) || self.turned && self.failed != Some(way))
    }

    /// Chooses another way for the pictures to come, when the one that is used takes too much time.
    fn judge(&mut self, took: Duration) {
        let Some(each) = self.pace.add(took) else { return };
        match (self.way, self.before) {
            (Some(Way::Interop), _) if self.note.is_none() => {
                (self.turned, self.note) = if self.objects.is_some() { (true, Some(OTHER_WAY)) } else { (false, Some(NO_OTHER)) };
                if self.turned {
                    (self.way, self.before) = (Some(Way::Mutex), Some(each));
                }
            }
            (Some(Way::Mutex), Some(before)) if each >= before => {
                (self.way, self.before, self.note) = (Some(Way::Interop), None, Some(BACK));
            }
            _ => return,
        }
        self.enable(true);
    }

    /// The other way does not work here after all.
    fn turn_back(&mut self) {
        (self.failed, self.way, self.before, self.note) = (Some(Way::Mutex), Some(Way::Interop), None, Some(BACK));
        self.enable(true);
    }

    /// Fetches the picture that comes next, while nothing is to be drawn. Some drivers let the lock
    /// wait for what the GPU decodes at the same time, for longer than there is time for when the picture is due.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn prepare(&mut self, picture: &Arc<Picture>) {
        if self.ahead.as_ref().is_some_and(|ahead| Arc::ptr_eq(ahead, picture)) {
            return;
        }
        self.ahead = None;
        let Some(surface) = surface(picture).filter(|s| self.accepts(s.image.way)) else { return };
        // If it does not work, `textures` finds that out when it is time, and chooses another way.
        // SAFETY: as stated above.
        if unsafe { self.copy(&surface.image, true) } {
            self.ahead = Some(picture.clone());
        }
    }

    /// The textures with the picture's luma and chroma, if it can be drawn from the GPU.
    /// Called once when the picture is new.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn textures(&mut self, picture: &Arc<Picture>) -> Option<[u32; 2]> {
        // One that was fetched but not shown was skipped, or belonged to another stream.
        if self.ahead.take().is_some_and(|ahead| Arc::ptr_eq(&ahead, picture)) {
            std::mem::swap(&mut self.now, &mut self.next);
            return Some(self.now.textures);
        }
        // SAFETY: as stated above.
        unsafe { self.sweep() };
        self.viewer.as_ref()?;
        if self.turned && self.way == Some(Way::Mutex) && unfit() {
            self.turn_back();
        }
        let image = &surface(picture)?.image;
        // A picture that was made for the other way, or for another GPU, goes through memory.
        if !self.accepts(image.way) {
            return None;
        }
        // SAFETY: as stated above.
        if unsafe { self.copy(image, false) } {
            return Some(self.now.textures);
        }
        // One left over from before the way was changed.
        if Some(image.way) != self.way {
            return None;
        }
        // The other way, if it exists, and otherwise memory for the rest.
        // SAFETY: as stated above.
        unsafe { self.close(true) };
        if self.turned && self.way == Some(Way::Mutex) {
            self.turn_back();
            return None;
        }
        self.way = self.way.filter(|way| *way == Way::Interop && self.objects.is_some() && !self.turned).map(|_| Way::Mutex);
        if self.way.is_none() {
            refuse("OpenGL did not accept the GPU's memory");
        }
        self.enable(true);
        None
    }

    /// Copies the picture to our own textures. What was bound is bound again, because whoever
    /// draws has already set up its surface.
    unsafe fn copy(&mut self, image: &Arc<Image>, ahead: bool) -> bool {
        // Opening one takes time, but only once.
        let known = self.opened.iter().any(|o| o.id == image.id);
        let begun = Instant::now();
        // SAFETY: as stated above.
        let good = unsafe { self.fetch(image, ahead) };
        if good && known {
            self.judge(begun.elapsed());
        }
        good
    }

    unsafe fn fetch(&mut self, image: &Arc<Image>, ahead: bool) -> bool {
        let _held = image.hold();
        // SAFETY: the context is current.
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
            let own = if ahead { &self.next } else { &self.now };
            let fresh = own.made_for != Some((image.size, image.deep));
            let copied = (0..2).all(|n| self.copy_sheet(self.opened[at].textures[n], own.textures[n], n, image, fresh));
            (self.f.framebuffer_texture)(READ, 0x8ce0, TEXTURE, 0, 0);
            (self.f.bind_framebuffer)(READ, read as u32);
            (self.f.bind_framebuffer)(DRAW, draw as u32);
            let good = self.unlock(&self.opened[at], image.way) && copied && (self.f.get_error)() == 0;
            let own = if ahead { &mut self.next } else { &mut self.now };
            own.made_for = good.then_some((image.size, image.deep));
            good
        }
    }

    unsafe fn copy_sheet(&self, from: u32, to: u32, n: usize, image: &Image, fresh: bool) -> bool {
        let f = &self.f;
        let (w, h) = ((image.size.0 >> n) as i32, (image.size.1 >> n) as i32);
        // SAFETY: the context is current, and the textures are locked for OpenGL.
        unsafe {
            if fresh {
                let channels = [0x1903, 0x8227][n];
                let kind = if image.deep { 0x1403 } else { 0x1401 };
                (f.bind_texture)(TEXTURE, to);
                (f.tex_image)(TEXTURE, 0, format(n, image.deep) as i32, w, h, 0, channels, kind, null());
                for (what, value) in [(0x2800, 0x2601), (0x2801, 0x2601), (0x2802, 0x812f), (0x2803, 0x812f)] {
                    (f.tex_parameter)(TEXTURE, what, value);
                }
            }
            (f.bind_framebuffer)(READ, self.framebuffers[0]);
            (f.framebuffer_texture)(READ, 0x8ce0, TEXTURE, from, 0);
            (f.bind_framebuffer)(DRAW, self.framebuffers[1]);
            (f.framebuffer_texture)(DRAW, 0x8ce0, TEXTURE, to, 0);
            if fresh && [READ, DRAW].iter().any(|&which| (f.check)(which) != COMPLETE) {
                return false;
            }
            (f.blit)(0, 0, w, h, 0, 0, w, h, 0x4000, 0x2600);
        }
        true
    }

    /// The textures belong to OpenGL, and everything that Direct3D did with them has finished.
    unsafe fn lock(&self, opened: &Opened, way: Way) -> bool {
        // SAFETY: the context is current, and the picture is opened that way.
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

    /// Direct3D gets them back when the GPU has finished with what OpenGL did.
    unsafe fn unlock(&self, opened: &Opened, way: Way) -> bool {
        // SAFETY: as for `lock`.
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
        // SAFETY: the context is current, and the textures live as long as `sheets` does.
        let made = unsafe {
            if image.way == Way::Interop && self.device.as_ref().is_none_or(|device| device.card != sheets.device()) {
                // One GPU at a time. The previous one is gone.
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
                    // Only for reading.
                    new.objects[n] = (interop.register)(device.handle, sheets.texture(n), new.textures[n], TEXTURE, 0);
                    !new.objects[n].is_null()
                }),
                (Way::Mutex, _, _, Some(objects)) => {
                    (objects.create)(2, new.memory.as_mut_ptr());
                    (0..2).all(|n| {
                        (objects.parameter)(new.memory[n], DEDICATED, &1);
                        // The size must be zero for such handles.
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
            // SAFETY: as above.
            unsafe { self.delete(&new) };
        }
        made.then_some(new)
    }

    unsafe fn delete(&self, opened: &Opened) {
        // SAFETY: the context is current, and none of it is locked. Zero may be deleted.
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

    /// Closes pictures whose stream has ended, or all of them and the GPU with them.
    unsafe fn close(&mut self, all: bool) {
        let (gone, keep): (Vec<Opened>, _) = std::mem::take(&mut self.opened).into_iter().partition(|o| all || o.image.strong_count() == 0);
        self.opened = keep;
        // SAFETY: as for `delete`. The GPU is closed when nothing is open through it any more.
        unsafe {
            gone.iter().for_each(|opened| self.delete(opened));
            if all && let Some((device, interop)) = self.device.take().zip(self.interop.as_ref()) {
                (interop.close)(device.handle);
            }
        }
    }

    /// The picture that was fetched ahead will not be shown.
    pub fn forget(&mut self) {
        self.ahead = None;
    }

    /// Releases what no one uses any more.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn sweep(&mut self) {
        if self.opened.iter().any(|o| o.image.strong_count() == 0) {
            // SAFETY: as stated above.
            unsafe { self.close(false) };
        }
    }

    /// When whoever draws is dropped.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn end(&mut self) {
        self.viewer = None;
        self.ahead = None;
        // SAFETY: as stated above.
        unsafe {
            self.close(true);
            for own in [&self.now, &self.next] {
                (self.f.delete_textures)(2, own.textures.as_ptr());
            }
            (self.f.delete_framebuffers)(2, self.framebuffers.as_ptr());
        }
    }
}

/// R8 and RG8, or R16 and RG16.
fn format(sheet: usize, deep: bool) -> u32 {
    [[0x8229, 0x822b], [0x822a, 0x822c]][usize::from(deep)][sheet]
}
