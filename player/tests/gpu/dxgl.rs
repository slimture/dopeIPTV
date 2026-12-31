//! A mock Direct3D 11 and OpenGL in Windows, as far as the textures that they share:
//! WGL_NV_DX_interop2 and GL_EXT_memory_object_win32 with locks in the texture. The rest is Mesa's
//! real OpenGL. A texture does not get its content until OpenGL has locked it, and becomes
//! junk when it is released, so that it shows if someone reads too early or too late.
use super::strom::Decoded;
use super::ytor::World;
use dopeplayer::video::card::Fault;
use dopeplayer::video::card::surfaces::Visible;
use dopeplayer::video::d3d11::direct::{Luid, Sheets, Way};
use std::any::Any;
use std::cell::RefCell;
use std::collections::HashMap;
use std::ffi::{CStr, c_char, c_void};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, Weak};

pub const LUID: Luid = *b"kortet 1";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Holder {
    Direct3d,
    OpenGl,
}

/// One of the two textures in a picture.
struct Texture {
    world: Arc<World>,
    card: usize,
    way: Way,
    width: usize,
    height: usize,
    /// Bytes for each pixel, and the format in OpenGL.
    pixel: usize,
    format: u32,
    state: Mutex<State>,
}

#[derive(Default)]
struct State {
    data: Vec<u8>,
    holder: Option<Holder>,
    /// The GPU has said that the picture is finished.
    ready: bool,
    /// This many have it open in OpenGL.
    opened: usize,
}

impl Texture {
    fn wrong(&self, why: &str) {
        self.world.wrong.lock().unwrap().push(why.into());
    }

    fn hold(&self, who: Holder) {
        let mut state = self.state.lock().unwrap();
        if let Some(other) = state.holder.replace(who) {
            drop(state);
            self.wrong(&format!("{who:?} tog en textur som {other:?} har"));
        }
    }

    fn free(&self, who: Holder) {
        if self.state.lock().unwrap().holder.take() != Some(who) {
            self.wrong(&format!("{who:?} släppte en textur som den inte har"));
        }
    }
}

/// All textures that are alive, by address.
static ALL: Mutex<Option<HashMap<usize, Weak<Texture>>>> = Mutex::new(None);

fn find(at: *mut c_void) -> Arc<Texture> {
    ALL.lock().unwrap().get_or_insert_default().get(&(at as usize)).and_then(Weak::upgrade).expect("texturen lever")
}

pub struct FakeSheets {
    textures: [Arc<Texture>; 2],
    late: AtomicUsize,
}

impl Drop for FakeSheets {
    fn drop(&mut self) {
        let mut all = ALL.lock().unwrap();
        for texture in &self.textures {
            all.get_or_insert_default().remove(&(Arc::as_ptr(texture) as usize));
            if texture.state.lock().unwrap().opened > 0 {
                texture.wrong("texturen försvann medan den var öppen i OpenGL");
            }
        }
        self.textures[0].world.sheets.fetch_sub(1, Ordering::Relaxed);
    }
}

impl FakeSheets {
    pub fn new(world: &Arc<World>, way: Way, deep: bool, (width, height): (u32, u32)) -> Self {
        let size = if deep { 2 } else { 1 };
        let textures = [0, 1].map(|n| {
            let texture = Texture { world: world.clone(), card: Arc::as_ptr(world) as usize, way, width: width as usize >> n, height: height as usize >> n, pixel: size << n, format: if deep { [0x822a, 0x822c][n] } else { [0x8229, 0x822b][n] }, state: Mutex::default() };
            Arc::new(texture)
        });
        for texture in &textures {
            ALL.lock().unwrap().get_or_insert_default().insert(Arc::as_ptr(texture) as usize, Arc::downgrade(texture));
        }
        world.sheets.fetch_add(1, Ordering::Relaxed);
        Self { textures, late: AtomicUsize::new(0) }
    }

    /// The visible part of a decoded picture.
    pub fn fill(&self, picture: &Decoded, (x, y, width, height): Visible, late: usize) {
        self.late.store(late, Ordering::Relaxed);
        for (n, (texture, from)) in self.textures.iter().zip([&picture.luma, &picture.chroma]).enumerate() {
            assert_eq!((width as usize >> n, height as usize >> n), (texture.width, texture.height));
            texture.hold(Holder::Direct3d);
            let size = texture.pixel >> n;
            let row = picture.width * size;
            let rows = from.chunks(row).skip(y as usize >> n).take(texture.height);
            let data = rows.flat_map(|line| &line[x as usize * size..][..width as usize * size]).copied().collect();
            let mut state = texture.state.lock().unwrap();
            (state.data, state.ready) = (data, false);
            drop(state);
            texture.free(Holder::Direct3d);
        }
    }
}

impl Sheets for FakeSheets {
    fn device(&self) -> *mut c_void {
        self.textures[0].card as *mut c_void
    }

    fn keep(&self) -> Arc<dyn Any + Send + Sync> {
        Arc::new(())
    }

    fn texture(&self, sheet: usize) -> *mut c_void {
        assert_eq!(self.textures[sheet].way, Way::Interop);
        Arc::as_ptr(&self.textures[sheet]) as *mut c_void
    }

    fn handle(&self, sheet: usize) -> *mut c_void {
        assert_eq!(self.textures[sheet].way, Way::Mutex);
        Arc::as_ptr(&self.textures[sheet]) as *mut c_void
    }

    fn ready(&self) -> Result<bool, Fault> {
        self.textures[0].world.ready()?;
        if self.textures[0].world.hangs() {
            return Ok(false);
        }
        if self.late.load(Ordering::Relaxed) > 0 {
            self.late.fetch_sub(1, Ordering::Relaxed);
            return Ok(false);
        }
        self.textures.iter().for_each(|texture| texture.state.lock().unwrap().ready = true);
        Ok(true)
    }

    fn read(&self, sheet: usize, take: &mut dyn FnMut(&[u8], usize)) -> Result<(), Fault> {
        let texture = &self.textures[sheet];
        texture.world.readable()?;
        texture.hold(Holder::Direct3d);
        std::thread::sleep(std::time::Duration::from_micros(200));
        let (row, gap) = (texture.width * texture.pixel, 24);
        let data: Vec<u8> = texture.state.lock().unwrap().data.chunks(row).flat_map(|line| line.iter().copied().chain([0xa5; 24])).collect();
        take(&data[..data.len() - gap], row + gap);
        texture.free(Holder::Direct3d);
        Ok(())
    }
}

/// What goes wrong in OpenGL, at which time in order, or always.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refuse {
    Open,
    Register(usize),
    Lock(usize),
    Unlock(usize),
    Import(usize),
    Storage(usize),
    Acquire(usize),
    Release(usize),
}

/// What the driver has, and what it is like.
#[derive(Debug, Clone, Default)]
pub struct Driver {
    pub interop: bool,
    pub objects: bool,
    /// Draws on another GPU.
    pub elsewhere: bool,
    pub refuse: Vec<Refuse>,
    /// How many milliseconds the lock waits for the GPU, in each way.
    pub slow: [u64; 2],
}

type Get = Box<dyn Fn(&CStr) -> *const c_void>;

/// A texture that is opened, and its name in OpenGL.
struct Opened {
    texture: Arc<Texture>,
    name: u32,
    device: usize,
}

#[derive(Default)]
struct Here {
    get: Option<Get>,
    driver: Driver,
    last: usize,
    devices: HashMap<usize, usize>,
    objects: HashMap<usize, Opened>,
    memory: HashMap<u32, Option<Opened>>,
    error: u32,
    /// Times that each thing has been done.
    counts: [usize; 7],
    locks: usize,
}

thread_local! {
    static HERE: RefCell<Here> = RefCell::default();
}

/// This many pictures OpenGL has got, and this much is open.
pub fn locks() -> usize {
    HERE.with_borrow(|h| h.locks)
}

pub fn left() -> usize {
    HERE.with_borrow(|h| h.devices.len() + h.objects.len() + h.memory.len())
}

macro_rules! real {
    ($name:literal, $($arg:expr => $kind:ty),*) => {{
        let at = HERE.with_borrow(|h| h.get.as_ref().unwrap()($name));
        // SAFETY: Mesa's own function, with the right types.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> usize>(at)($($arg),*) }
    }};
}

/// Counts, and says whether it should go wrong now.
fn fails(kind: usize, refuse: fn(usize) -> Refuse) -> bool {
    HERE.with_borrow_mut(|h| {
        let at = h.counts[kind];
        h.counts[kind] += 1;
        h.driver.refuse.contains(&refuse(at))
    })
}

/// Replaces the content of a texture, and leaves what was selected selected.
fn upload(name: u32, texture: &Texture, data: &[u8]) {
    let (w, h) = (texture.width as i32, texture.height as i32);
    assert_eq!(data.len(), texture.width * texture.height * texture.pixel);
    let channels = if matches!(texture.format, 0x8229 | 0x822a) { 0x1903 } else { 0x8227 };
    let kind = if matches!(texture.format, 0x8229 | 0x822b) { 0x1401 } else { 0x1403 };
    let mut before = 0;
    real!(c"glGetIntegerv", 0x8069 => u32, &mut before => *mut i32);
    real!(c"glBindTexture", 0x0de1 => u32, name => u32);
    real!(c"glBindBuffer", 0x88ec => u32, 0 => u32);
    for (what, value) in [(0x0cf5, 1), (0x0cf2, 0), (0x0cf3, 0), (0x0cf4, 0)] {
        real!(c"glPixelStorei", what => u32, value => i32);
    }
    real!(c"glTexImage2D", 0x0de1 => u32, 0 => i32, texture.format as i32 => i32, w => i32, h => i32, 0 => i32, channels => u32, kind => u32, data.as_ptr().cast() => *const c_void);
    real!(c"glTexParameteri", 0x0de1 => u32, 0x2801 => u32, 0x2601 => i32);
    real!(c"glBindTexture", 0x0de1 => u32, before as u32 => u32);
}

/// OpenGL has the texture, with what the GPU wrote.
fn arrive(name: u32, texture: &Texture) {
    texture.hold(Holder::OpenGl);
    let (ready, data) = {
        let state = texture.state.lock().unwrap();
        (state.ready, state.data.clone())
    };
    if !ready {
        texture.wrong("OpenGL fick texturen innan kortet var klart");
    }
    upload(name, texture, &data);
}

fn depart(name: u32, texture: &Texture) {
    upload(name, texture, &vec![0x5a; texture.width * texture.height * texture.pixel]);
    texture.free(Holder::OpenGl);
}

fn new_opened(at: *mut c_void, way: Way, name: u32, device: usize) -> Opened {
    let texture = find(at);
    assert_eq!(texture.way, way);
    texture.state.lock().unwrap().opened += 1;
    Opened { texture, name, device }
}

fn close(opened: Opened) {
    let mut state = opened.texture.state.lock().unwrap();
    state.opened -= 1;
    assert!(std::thread::panicking() || state.holder != Some(Holder::OpenGl), "en låst textur stängdes");
}

extern "C" fn window_names() -> *const c_char {
    let both = c"WGL_ARB_extensions_string WGL_NV_DX_interop WGL_NV_DX_interop2 WGL_EXT_swap_control";
    HERE.with_borrow(|h| if h.driver.interop { both } else { c"WGL_NV_DX_interop WGL_EXT_swap_control" }).as_ptr()
}

extern "C" fn open_device(card: *mut c_void) -> *mut c_void {
    HERE.with_borrow_mut(|h| {
        if h.driver.refuse.contains(&Refuse::Open) {
            return std::ptr::null_mut();
        }
        h.last += 1;
        h.devices.insert(h.last, card as usize);
        h.last as *mut c_void
    })
}

extern "C" fn close_device(device: *mut c_void) -> i32 {
    HERE.with_borrow_mut(|h| {
        assert!(h.objects.values().all(|o| o.device != device as usize), "kortet stängdes före sina texturer");
        h.devices.remove(&(device as usize)).expect("ett öppet kort");
    });
    1
}

extern "C" fn register(device: *mut c_void, texture: *mut c_void, name: u32, kind: u32, access: u32) -> *mut c_void {
    assert_eq!((kind, access), (0x0de1, 0));
    if fails(0, Refuse::Register) {
        return std::ptr::null_mut();
    }
    let opened = new_opened(texture, Way::Interop, name, device as usize);
    HERE.with_borrow_mut(|h| {
        assert_eq!(h.devices[&(device as usize)], opened.texture.card, "texturen hör till ett annat kort");
        h.last += 1;
        h.objects.insert(h.last, opened);
        h.last as *mut c_void
    })
}

extern "C" fn unregister(device: *mut c_void, object: *mut c_void) -> i32 {
    let opened = HERE.with_borrow_mut(|h| h.objects.remove(&(object as usize))).expect("en öppnad textur");
    assert_eq!(opened.device, device as usize);
    close(opened);
    1
}

fn objects(count: i32, list: *const *mut c_void) -> Vec<(u32, Arc<Texture>)> {
    // SAFETY: the caller has that many.
    let list = unsafe { std::slice::from_raw_parts(list, count as usize) };
    HERE.with_borrow(|h| list.iter().map(|&o| h.objects.get(&(o as usize)).map(|o| (o.name, o.texture.clone())).expect("en öppnad textur")).collect())
}

fn wait(way: usize) {
    std::thread::sleep(std::time::Duration::from_millis(HERE.with_borrow(|h| h.driver.slow[way])));
}

extern "C" fn lock(_: *mut c_void, count: i32, list: *const *mut c_void) -> i32 {
    if fails(1, Refuse::Lock) {
        return 0;
    }
    wait(0);
    objects(count, list).iter().for_each(|(name, texture)| arrive(*name, texture));
    HERE.with_borrow_mut(|h| h.locks += 1);
    1
}

extern "C" fn unlock(_: *mut c_void, count: i32, list: *const *mut c_void) -> i32 {
    objects(count, list).iter().for_each(|(name, texture)| depart(*name, texture));
    i32::from(!fails(2, Refuse::Unlock))
}

extern "C" fn create(count: i32, out: *mut u32) {
    HERE.with_borrow_mut(|h| {
        for n in 0..count as usize {
            h.last += 1;
            h.memory.insert(h.last as u32, None);
            // SAFETY: the caller has room for that many.
            unsafe { *out.add(n) = h.last as u32 };
        }
    });
}

extern "C" fn delete(count: i32, names: *const u32) {
    for n in 0..count as usize {
        // SAFETY: as above.
        let name = unsafe { *names.add(n) };
        HERE.with_borrow_mut(|h| h.memory.remove(&name)).expect("ett minne").into_iter().for_each(close);
    }
}

extern "C" fn parameter(_: u32, what: u32, value: *const i32) {
    // SAFETY: a pointer to a number.
    assert_eq!((what, unsafe { *value }), (0x9581, 1));
}

extern "C" fn import(memory: u32, size: u64, kind: u32, handle: *mut c_void) {
    assert_eq!((size, kind), (0, 0x958c));
    if fails(3, Refuse::Import) {
        return HERE.with_borrow_mut(|h| h.error = 0x502);
    }
    let opened = new_opened(handle, Way::Mutex, 0, 0);
    HERE.with_borrow_mut(|h| *h.memory.get_mut(&memory).expect("ett minne") = Some(opened));
}

extern "C" fn storage(target: u32, levels: i32, format: u32, w: i32, h: i32, memory: u32, offset: u64) {
    if fails(4, Refuse::Storage) {
        return HERE.with_borrow_mut(|h| h.error = 0x501);
    }
    let mut name = 0;
    real!(c"glGetIntegerv", 0x8069 => u32, &mut name => *mut i32);
    HERE.with_borrow_mut(|here| {
        let opened = here.memory.get_mut(&memory).and_then(Option::as_mut).expect("ett öppnat minne");
        let t = &opened.texture;
        assert_eq!((target, levels, offset, format, w as usize, h as usize), (0x0de1, 1, 0, t.format, t.width, t.height));
        opened.name = name as u32;
    });
}

fn behind(memory: u32) -> (u32, Arc<Texture>) {
    HERE.with_borrow(|h| h.memory[&memory].as_ref().map(|o| (o.name, o.texture.clone()))).expect("ett öppnat minne")
}

extern "C" fn acquire(memory: u32, key: u64, _: u32) -> u8 {
    assert_eq!(key, 0);
    if fails(5, Refuse::Acquire) {
        return 0;
    }
    wait(1);
    let (name, texture) = behind(memory);
    arrive(name, &texture);
    HERE.with_borrow_mut(|h| h.locks += 1);
    1
}

extern "C" fn release(memory: u32, key: u64) -> u8 {
    assert_eq!(key, 0);
    let (name, texture) = behind(memory);
    depart(name, &texture);
    u8::from(!fails(6, Refuse::Release))
}

fn extra() -> &'static [&'static CStr] {
    if HERE.with_borrow(|h| h.driver.objects) { &[c"GL_EXT_memory_object", c"GL_EXT_memory_object_win32", c"GL_EXT_win32_keyed_mutex"] } else { &[] }
}

extern "C" fn get_integer(what: u32, out: *mut i32) {
    real!(c"glGetIntegerv", what => u32, out => *mut i32);
    if what == 0x821d {
        // SAFETY: the one that asks owns the place.
        unsafe { *out += extra().len() as i32 };
    }
}

extern "C" fn get_string(what: u32, n: u32) -> *const c_char {
    let mut count = 0;
    real!(c"glGetIntegerv", 0x821d => u32, &mut count => *mut i32);
    match (n as usize).checked_sub(count as usize) {
        Some(own) => extra()[own].as_ptr(),
        None => real!(c"glGetStringi", what => u32, n => u32) as *const c_char,
    }
}

extern "C" fn get_error() -> u32 {
    let own = HERE.with_borrow_mut(|h| std::mem::take(&mut h.error));
    if own != 0 { own } else { real!(c"glGetError",) as u32 }
}

extern "C" fn get_bytes(what: u32, out: *mut u8) {
    assert_eq!(what, 0x9599);
    let luid = if HERE.with_borrow(|h| h.driver.elsewhere) { *b"kortet 2" } else { LUID };
    // SAFETY: the one that asks has room for eight bytes.
    unsafe { out.copy_from_nonoverlapping(luid.as_ptr(), 8) };
}

/// OpenGL in Windows with the extensions that `driver` says, on top of `get`.
pub fn over(get: Get, driver: Driver) -> impl Fn(&CStr) -> *const c_void {
    HERE.set(Here { get: Some(get), driver, last: 100, ..Here::default() });
    |name| match name.to_bytes() {
        b"glGetIntegerv" => get_integer as *const c_void,
        b"glGetStringi" => get_string as *const c_void,
        b"glGetError" => get_error as *const c_void,
        b"glGetUnsignedBytevEXT" => get_bytes as *const c_void,
        b"wglGetExtensionsStringEXT" => window_names as *const c_void,
        b"wglDXOpenDeviceNV" => open_device as *const c_void,
        b"wglDXCloseDeviceNV" => close_device as *const c_void,
        b"wglDXRegisterObjectNV" => register as *const c_void,
        b"wglDXUnregisterObjectNV" => unregister as *const c_void,
        b"wglDXLockObjectsNV" => lock as *const c_void,
        b"wglDXUnlockObjectsNV" => unlock as *const c_void,
        b"glCreateMemoryObjectsEXT" => create as *const c_void,
        b"glDeleteMemoryObjectsEXT" => delete as *const c_void,
        b"glMemoryObjectParameterivEXT" => parameter as *const c_void,
        b"glImportMemoryWin32HandleEXT" => import as *const c_void,
        b"glTexStorageMem2DEXT" => storage as *const c_void,
        b"glAcquireKeyedMutexWin32EXT" => acquire as *const c_void,
        b"glReleaseKeyedMutexWin32EXT" => release as *const c_void,
        b"glImportMemoryFdEXT" => std::ptr::null(),
        _ => HERE.with_borrow(|h| h.get.as_ref().unwrap()(name)),
    }
}
