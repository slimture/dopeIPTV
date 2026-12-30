//! The extensions in OpenGL that open memory from a GPU, for the mock GPU. The rest is
//! Mesa's real OpenGL: a picture becomes an ordinary texture that is filled when OpenGL
//! has waited for the copy, and what is read too early or too late is noticed.
use super::drivrutin::World;
use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet};
use std::ffi::{CStr, c_char, c_void};
use std::sync::{Arc, Mutex};

pub const DEVICE: [u8; 16] = *b"kortet i proven.";
pub const DRIVER: [u8; 16] = *b"drivrutin i prov";

/// What a file from the mock GPU opens.
pub enum File {
    Memory(usize, usize),
    Semaphore(Arc<World>, u64),
}

static FILES: Mutex<Option<HashMap<i32, File>>> = Mutex::new(None);
/// Memories that OpenGL is reading from right now, and all that have been handed out.
static READING: Mutex<Option<HashSet<usize>>> = Mutex::new(None);
static HANDED: Mutex<Option<HashSet<usize>>> = Mutex::new(None);

pub fn file(what: File) -> i32 {
    // The Windows GPU does not export anything yet.
    #[cfg(not(unix))]
    let new = 0;
    #[cfg(unix)]
    let new = std::os::fd::IntoRawFd::into_raw_fd(std::fs::File::open("/dev/null").unwrap());
    if let File::Memory(data, _) = what {
        HANDED.lock().unwrap().get_or_insert_default().insert(data);
    }
    FILES.lock().unwrap().get_or_insert_default().insert(new, what);
    new
}

pub fn reading(data: *mut u8) -> bool {
    READING.lock().unwrap().get_or_insert_default().contains(&(data as usize))
}

pub fn handed(data: *mut u8) -> bool {
    HANDED.lock().unwrap().get_or_insert_default().contains(&(data as usize))
}

type Get = Box<dyn Fn(&CStr) -> *const c_void>;

#[derive(Default)]
struct Here {
    get: Option<Get>,
    last: u32,
    memory: HashMap<u32, (usize, usize)>,
    semaphores: HashMap<u32, (Arc<World>, u64)>,
    /// Texture, memory, size and format.
    textures: HashMap<u32, (usize, i32, i32, u32)>,
    /// What each fence is waiting for, and how many times it has been asked.
    fences: HashMap<usize, (Vec<usize>, usize)>,
    current: Vec<usize>,
    waits: usize,
}

thread_local! {
    static HERE: RefCell<Here> = RefCell::default();
    /// Some of this goes wrong.
    pub static REFUSE: Cell<bool> = const { Cell::new(false) };
    /// The error that the next glGetError gives.
    static ERROR: Cell<u32> = const { Cell::new(0) };
}

/// How many pictures OpenGL has waited for.
pub fn waits() -> usize {
    HERE.with_borrow(|h| h.waits)
}

macro_rules! real {
    ($name:literal, $($arg:expr => $kind:ty),*) => {{
        let at = HERE.with_borrow(|h| h.get.as_ref().unwrap()($name));
        // SAFETY: Mesa's own function, with the right types.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> usize>(at)($($arg),*) }
    }};
}

extern "C" fn get_integer(what: u32, out: *mut i32) {
    if what == 0x9596 {
        // SAFETY: the one that asks owns the place.
        return unsafe { *out = 1 };
    }
    real!(c"glGetIntegerv", what => u32, out => *mut i32);
    if what == 0x821d {
        // SAFETY: as above.
        unsafe { *out += EXTRA.len() as i32 };
    }
}

const EXTRA: [&CStr; 4] = [c"GL_EXT_memory_object", c"GL_EXT_memory_object_fd", c"GL_EXT_semaphore", c"GL_EXT_semaphore_fd"];

extern "C" fn get_string(what: u32, n: u32) -> *const c_char {
    let mut count = 0;
    real!(c"glGetIntegerv", 0x821d => u32, &mut count => *mut i32);
    match (n as usize).checked_sub(count as usize) {
        Some(own) => EXTRA[own].as_ptr(),
        None => real!(c"glGetStringi", what => u32, n => u32) as *const c_char,
    }
}

extern "C" fn get_error() -> u32 {
    let own = ERROR.take();
    if own != 0 { own } else { real!(c"glGetError",) as u32 }
}

extern "C" fn get_bytes(what: u32, out: *mut u8) {
    assert_eq!(what, 0x9598);
    // SAFETY: OpenGL writes 16 bytes.
    unsafe { out.copy_from_nonoverlapping(DRIVER.as_ptr(), 16) };
}

extern "C" fn get_bytes_of(what: u32, n: u32, out: *mut u8) {
    assert_eq!((what, n), (0x9597, 0));
    // SAFETY: as above.
    unsafe { out.copy_from_nonoverlapping(DEVICE.as_ptr(), 16) };
}

extern "C" fn create(count: i32, out: *mut u32) {
    HERE.with_borrow_mut(|h| {
        for n in 0..count as usize {
            h.last += 1;
            // SAFETY: the caller has room for that many.
            unsafe { *out.add(n) = h.last };
        }
    });
}

extern "C" fn delete_memory(count: i32, names: *const u32) {
    HERE.with_borrow_mut(|h| {
        for n in 0..count as usize {
            // SAFETY: as above.
            h.memory.remove(unsafe { &*names.add(n) });
        }
    });
}

extern "C" fn delete_semaphores(count: i32, names: *const u32) {
    HERE.with_borrow_mut(|h| {
        for n in 0..count as usize {
            // SAFETY: as above.
            h.semaphores.remove(unsafe { &*names.add(n) });
        }
    });
}

extern "C" fn memory_parameter(_: u32, what: u32, value: *const i32) {
    // SAFETY: a pointer to a number.
    assert_eq!((what, unsafe { *value }), (0x9581, 1));
}

/// The file now belongs to OpenGL, which closes it.
fn take(file: i32) -> File {
    let what = FILES.lock().unwrap().get_or_insert_default().remove(&file).expect("en fil från kortet");
    // SAFETY: made in `file`, and nobody else has it.
    #[cfg(unix)]
    drop(unsafe { <std::os::fd::OwnedFd as std::os::fd::FromRawFd>::from_raw_fd(file) });
    what
}

extern "C" fn import_memory(name: u32, size: u64, kind: u32, file: i32) {
    if REFUSE.get() {
        return ERROR.set(0x502);
    }
    let File::Memory(data, there) = take(file) else { panic!("inte minne") };
    assert_eq!((kind, size as usize), (0x9586, there));
    HERE.with_borrow_mut(|h| h.memory.insert(name, (data, there)));
}

extern "C" fn import_semaphore(name: u32, kind: u32, file: i32) {
    let File::Semaphore(world, id) = take(file) else { panic!("inte en semafor") };
    assert_eq!(kind, 0x9586);
    HERE.with_borrow_mut(|h| h.semaphores.insert(name, (world, id)));
}

extern "C" fn storage(target: u32, levels: i32, format: u32, w: i32, h: i32, memory: u32, offset: u64) {
    let mut texture = 0;
    real!(c"glGetIntegerv", 0x8069 => u32, &mut texture => *mut i32);
    let (data, size) = HERE.with_borrow(|h| h.memory[&memory]);
    let pixel = match format { 0x8229 => 1, 0x822a | 0x822b => 2, 0x822c => 4, _ => panic!("format {format:#x}") };
    assert!((target, levels, offset) == (0x0de1, 1, 0) && size >= (w * h * pixel) as usize && size < (w * h * pixel) as usize + 64);
    HERE.with_borrow_mut(|here| here.textures.insert(texture as u32, (data, w, h, format)));
}

/// Fills the textures with what the copy wrote.
extern "C" fn wait_semaphore(name: u32, _: u32, _: *const u32, count: u32, textures: *const u32, layouts: *const u32) {
    let (world, id) = HERE.with_borrow(|h| h.semaphores[&name].clone());
    world.waited(id);
    for n in 0..count as usize {
        // SAFETY: the caller has that many.
        let (texture, layout) = unsafe { (*textures.add(n), *layouts.add(n)) };
        assert_eq!(layout, 0x958d);
        let (data, w, h, format) = HERE.with_borrow(|h| h.textures[&texture]);
        READING.lock().unwrap().get_or_insert_default().insert(data);
        HERE.with_borrow_mut(|h| h.current.push(data));
        let (channels, kind) = match format { 0x8229 => (0x1903, 0x1401), 0x822b => (0x8227, 0x1401), 0x822a => (0x1903, 0x1403), _ => (0x8227, 0x1403) };
        let mut before = 0;
        real!(c"glGetIntegerv", 0x8069 => u32, &mut before => *mut i32);
        real!(c"glBindTexture", 0x0de1 => u32, texture => u32);
        for (what, value) in [(0x0cf5, 1), (0x0cf2, 0), (0x0cf3, 0), (0x0cf4, 0)] {
            real!(c"glPixelStorei", what => u32, value => i32);
        }
        real!(c"glTexImage2D", 0x0de1 => u32, 0 => i32, format as i32 => i32, w => i32, h => i32, 0 => i32, channels => u32, kind => u32, data as *const c_void => *const c_void);
        real!(c"glBindTexture", 0x0de1 => u32, before as u32 => u32);
    }
    HERE.with_borrow_mut(|h| h.waits += 1);
}

extern "C" fn fence(_: u32, _: u32) -> *mut c_void {
    HERE.with_borrow_mut(|h| {
        h.last += 1;
        let (name, current) = (h.last as usize, std::mem::take(&mut h.current));
        h.fences.insert(name, (current, 0));
        name as *mut c_void
    })
}

/// This many times someone gets to ask before the GPU is done.
const READY: usize = 3;

extern "C" fn finish() {
    real!(c"glFinish",);
    HERE.with_borrow_mut(|h| h.fences.values_mut().for_each(|f| f.1 = READY));
}

/// The GPU does not finish until someone has asked a few times.
extern "C" fn client_wait(fence: *mut c_void, _: u32, _: u64) -> u32 {
    HERE.with_borrow_mut(|h| {
        let (_, asked) = h.fences.get_mut(&(fence as usize)).expect("ett stängsel");
        *asked += 1;
        if *asked < READY { 0x911b } else { 0x911c }
    })
}

extern "C" fn delete_fence(fence: *mut c_void) {
    let (data, asked) = HERE.with_borrow_mut(|h| h.fences.remove(&(fence as usize)).expect("ett stängsel"));
    if asked < READY {
        return; // The GPU is still reading, and it is noticed if someone writes.
    }
    let mut reading = READING.lock().unwrap();
    data.iter().for_each(|data| {
        reading.get_or_insert_default().remove(data);
    });
}

/// OpenGL with the extensions, on top of `get`.
pub fn over(get: Get) -> impl Fn(&CStr) -> *const c_void {
    HERE.set(Here { get: Some(get), ..Here::default() });
    |name| match name.to_bytes() {
        b"glGetIntegerv" => get_integer as *const c_void,
        b"glGetStringi" => get_string as *const c_void,
        b"glGetError" => get_error as *const c_void,
        b"glGetUnsignedBytevEXT" => get_bytes as *const c_void,
        b"glGetUnsignedBytei_vEXT" => get_bytes_of as *const c_void,
        b"glCreateMemoryObjectsEXT" | b"glGenSemaphoresEXT" => create as *const c_void,
        b"glDeleteMemoryObjectsEXT" => delete_memory as *const c_void,
        b"glDeleteSemaphoresEXT" => delete_semaphores as *const c_void,
        b"glMemoryObjectParameterivEXT" => memory_parameter as *const c_void,
        b"glImportMemoryFdEXT" => import_memory as *const c_void,
        b"glImportSemaphoreFdEXT" => import_semaphore as *const c_void,
        b"glTexStorageMem2DEXT" => storage as *const c_void,
        b"glWaitSemaphoreEXT" => wait_semaphore as *const c_void,
        b"glFinish" => finish as *const c_void,
        b"glFenceSync" => fence as *const c_void,
        b"glClientWaitSync" => client_wait as *const c_void,
        b"glDeleteSync" => delete_fence as *const c_void,
        _ => HERE.with_borrow(|h| h.get.as_ref().unwrap()(name)),
    }
}
