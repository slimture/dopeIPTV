//! Receives pictures from the GPU's memory, from the decoder in src/video/gpu.
//! Requires that OpenGL draws on the same GPU that decodes, and the extensions
//! EXT_memory_object_fd and preferably EXT_semaphore_fd. If that fails, whoever
//! draws reads the pixels from the computer's memory instead.
use crate::video::gpu::{Image, Key, Surface, Viewer, refuse};
use crate::video::{Picture, Pixels};
use std::ffi::{CStr, c_char, c_void};
use std::sync::{Arc, Weak};

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;

macro_rules! functions {
    ($($group:ident { $($name:ident = $gl:literal ($($arg:ty),*) $(-> $out:ty)?;)* })*) => {$(
        struct $group { $($name: unsafe extern "system" fn($($arg),*) $(-> $out)?,)* }

        impl $group {
            fn load(get: Get) -> Option<Self> {
                Some(Self { $($name: {
                    let pointer = get($gl);
                    if pointer.is_null() {
                        return None;
                    }
                    // SAFETY: OpenGL promises that the function with that name has this signature.
                    unsafe { std::mem::transmute::<*const c_void, unsafe extern "system" fn($($arg),*) $(-> $out)?>(pointer) }
                },)* })
            }
        }
    )*};
}
pub(super) use functions;

functions! {
    Basic {
        get_integer = c"glGetIntegerv"(u32, *mut i32);
        get_string = c"glGetStringi"(u32, u32) -> *const c_char;
    }
    Functions {
        get_error = c"glGetError"() -> u32;
        finish = c"glFinish"();
        gen_textures = c"glGenTextures"(i32, *mut u32);
        delete_textures = c"glDeleteTextures"(i32, *const u32);
        bind_texture = c"glBindTexture"(u32, u32);
        tex_parameter = c"glTexParameteri"(u32, u32, i32);
        fence = c"glFenceSync"(u32, u32) -> *mut c_void;
        wait = c"glClientWaitSync"(*mut c_void, u32, u64) -> u32;
        delete_fence = c"glDeleteSync"(*mut c_void);
        get_bytes = c"glGetUnsignedBytevEXT"(u32, *mut u8);
        get_bytes_of = c"glGetUnsignedBytei_vEXT"(u32, u32, *mut u8);
        create_memory = c"glCreateMemoryObjectsEXT"(i32, *mut u32);
        delete_memory = c"glDeleteMemoryObjectsEXT"(i32, *const u32);
        memory_parameter = c"glMemoryObjectParameterivEXT"(u32, u32, *const i32);
        import_memory = c"glImportMemoryFdEXT"(u32, u64, u32, i32);
        storage = c"glTexStorageMem2DEXT"(u32, i32, u32, i32, i32, u32, u64);
    }
    Semaphores {
        create = c"glGenSemaphoresEXT"(i32, *mut u32);
        delete = c"glDeleteSemaphoresEXT"(i32, *const u32);
        import = c"glImportSemaphoreFdEXT"(u32, u32, i32);
        wait_for = c"glWaitSemaphoreEXT"(u32, u32, *const u32, u32, *const u32, *const u32);
    }
}

const TEXTURE: u32 = 0x0de1;
const OPAQUE_FD: u32 = 0x9586;
const DEDICATED: u32 = 0x9581;
const LAYOUT_GENERAL: u32 = 0x958d;

/// A picture from the GPU that is opened here.
struct Opened {
    id: u64,
    /// So that it can be closed when the session on the GPU is gone.
    image: Weak<Image>,
    memory: [u32; 2],
    textures: [u32; 2],
    semaphore: u32,
}

/// Does the extension exist?
///
/// # Safety
/// The context is current.
pub unsafe fn has(get: Get, name: &CStr) -> bool {
    let Some(basic) = Basic::load(get) else { return false };
    let mut count = 0;
    // SAFETY: as stated above.
    unsafe {
        (basic.get_integer)(0x821d, &mut count);
        (0..count as u32).any(|n| {
            let text = (basic.get_string)(0x1f03, n);
            !text.is_null() && CStr::from_ptr(text) == name
        })
    }
}

pub struct Share {
    f: Functions,
    semaphores: Option<Semaphores>,
    /// As long as it exists, the decoder leaves its pictures on the GPU.
    viewer: Option<Viewer>,
    key: Key,
    opened: Vec<Opened>,
    /// Pictures that are no longer drawn, until the GPU has finished with what was drawn.
    leaving: Vec<(Arc<Picture>, *mut c_void)>,
}

/// Only the thread that draws touches them.
// SAFETY: the pointers are names that OpenGL handed out, and `Renderer` promises that everything
// happens where the context is current.
unsafe impl Send for Share {}

fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    let sheet = &surface.image.sheets[0];
    let same = (surface.at.0 as usize, surface.at.1 as usize) == *at && (sheet.width as usize, sheet.height as usize) == (picture.format.width, picture.format.height);
    same.then_some(surface)
}

pub fn whole(depth: u8) -> f32 {
    // Ten bits are at the top of sixteen.
    if depth > 8 { 65535.0 / f32::from(1u16 << (16 - depth)) } else { 255.0 }
}

impl Share {
    /// The textures are the GPU's own, without mipmaps.
    pub fn plain(&self) -> bool {
        false
    }

    /// The value of a pixel that is full in the texture.
    pub fn whole(&self, depth: u8) -> f32 {
        whole(depth)
    }

    /// `None` when OpenGL cannot receive anything.
    ///
    /// # Safety
    /// The context is current, as for `Renderer`.
    pub unsafe fn new(get: Get) -> Option<Self> {
        // SAFETY: as stated above.
        unsafe {
            // The functions may be found even though the extension does not exist.
            let basic = Basic::load(get)?;
            let has = |name: &CStr| has(get, name);
            let there = has(c"GL_EXT_memory_object") && has(c"GL_EXT_memory_object_fd");
            let Some(f) = Functions::load(get).filter(|_| there) else {
                refuse("OpenGL lacks EXT_memory_object_fd");
                return None;
            };
            let semaphores = if has(c"GL_EXT_semaphore") && has(c"GL_EXT_semaphore_fd") { Semaphores::load(get) } else { None };
            // Several GPUs at once cannot be shared with.
            let mut cards = 0;
            (basic.get_integer)(0x9596, &mut cards);
            if cards != 1 {
                refuse("OpenGL draws on several GPUs");
                return None;
            }
            let mut key = [0; 32];
            (f.get_bytes_of)(0x9597, 0, key.as_mut_ptr());
            (f.get_bytes)(0x9598, key[16..].as_mut_ptr());
            Some(Self { f, semaphores, viewer: Some(Viewer::new(key)), key, opened: Vec::new(), leaving: Vec::new() })
        }
    }

    /// Receives pictures from the GPU, or lets them go through memory.
    pub fn enable(&mut self, on: bool) {
        self.viewer = on.then(|| Viewer::new(self.key));
    }

    /// The textures with the picture's luma and chroma, if it can be drawn from
    /// the GPU. Called once when the picture is new.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn textures(&mut self, picture: &Picture) -> Option<[u32; 2]> {
        self.viewer.as_ref()?;
        let surface = surface(picture)?;
        let image = &surface.image;
        // SAFETY: as stated above.
        unsafe {
            let at = match self.opened.iter().position(|o| o.id == image.id) {
                Some(at) => at,
                None => {
                    self.close(false);
                    let Some(opened) = self.open(image, picture.format.depth.0 > 8) else {
                        // The next picture comes through memory, and so do the rest.
                        self.viewer = None;
                        refuse("OpenGL did not accept the GPU's memory");
                        return None;
                    };
                    self.opened.push(opened);
                    self.opened.len() - 1
                }
            };
            let opened = &self.opened[at];
            if let Some(semaphores) = &self.semaphores
                && opened.semaphore != 0
                && image.arrived()
            {
                let layouts = [LAYOUT_GENERAL; 2];
                (semaphores.wait_for)(opened.semaphore, 0, std::ptr::null(), 2, opened.textures.as_ptr(), layouts.as_ptr());
            }
            Some(opened.textures)
        }
    }

    unsafe fn open(&self, image: &Arc<Image>, deep: bool) -> Option<Opened> {
        let f = &self.f;
        let mut new = Opened { id: image.id, image: Arc::downgrade(image), memory: [0; 2], textures: [0; 2], semaphore: 0 };
        // SAFETY: the context is current.
        let made = unsafe {
            // Old errors are someone else's.
            for _ in 0..16 {
                if (f.get_error)() == 0 {
                    break;
                }
            }
            (f.create_memory)(2, new.memory.as_mut_ptr());
            (f.gen_textures)(2, new.textures.as_mut_ptr());
            let formats = if deep { [0x822a, 0x822c] } else { [0x8229, 0x822b] };
            let sheets = (0..2).all(|n| {
                let Ok(file) = image.memory(n) else { return false };
                let sheet = &image.sheets[n];
                (f.memory_parameter)(new.memory[n], DEDICATED, &1);
                // OpenGL closes the file, if it worked.
                (f.import_memory)(new.memory[n], sheet.size, OPAQUE_FD, file);
                if (f.get_error)() != 0 {
                    close(file);
                    return false;
                }
                (f.bind_texture)(TEXTURE, new.textures[n]);
                (f.storage)(TEXTURE, 1, formats[n], sheet.width as i32, sheet.height as i32, new.memory[n], 0);
                for (what, value) in [(0x2800, 0x2601), (0x2801, 0x2601), (0x2802, 0x812f), (0x2803, 0x812f)] {
                    (f.tex_parameter)(TEXTURE, what, value);
                }
                (f.get_error)() == 0
            });
            sheets
                && match (&self.semaphores, image.semaphore()) {
                    (_, Err(_)) => false,
                    (None, Ok(file)) => {
                        file.into_iter().for_each(|file| close(file));
                        true
                    }
                    (Some(_), Ok(None)) => true,
                    (Some(semaphores), Ok(Some(file))) => {
                        (semaphores.create)(1, &mut new.semaphore);
                        (semaphores.import)(new.semaphore, OPAQUE_FD, file);
                        let good = (f.get_error)() == 0;
                        if !good {
                            close(file);
                        }
                        good
                    }
                }
        };
        if !made {
            // SAFETY: as above.
            unsafe { self.delete(&new) };
        }
        made.then_some(new)
    }

    unsafe fn delete(&self, opened: &Opened) {
        // SAFETY: the context is current. OpenGL itself waits for what is being drawn.
        unsafe {
            (self.f.delete_textures)(2, opened.textures.as_ptr());
            (self.f.delete_memory)(2, opened.memory.as_ptr());
            if let Some(semaphores) = self.semaphores.as_ref().filter(|_| opened.semaphore != 0) {
                (semaphores.delete)(1, &opened.semaphore);
            }
        }
    }

    /// Closes pictures whose session is gone, or all of them.
    unsafe fn close(&mut self, all: bool) {
        let (gone, keep) = std::mem::take(&mut self.opened).into_iter().partition(|o| all || o.image.strong_count() == 0);
        self.opened = keep;
        let gone: Vec<Opened> = gone;
        // SAFETY: as for `delete`.
        gone.iter().for_each(|opened| unsafe { self.delete(opened) });
    }

    /// The picture is no longer drawn. The decoder gets it when the GPU has finished with it.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn leave(&mut self, picture: Arc<Picture>) {
        if surface(&picture).is_some_and(|s| self.opened.iter().any(|o| o.id == s.image.id)) {
            // SAFETY: as stated above.
            let fence = unsafe { (self.f.fence)(0x9117, 0) };
            self.leaving.push((picture, fence));
        }
    }

    /// Releases what the GPU has finished with.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn sweep(&mut self) {
        // Finished already, finished now, or an error that never gets better.
        // SAFETY: as stated above.
        let ready = |fence| unsafe { matches!((self.f.wait)(fence, 0, 0), 0x911a | 0x911c | 0x911d) };
        while let Some(&(_, fence)) = self.leaving.first() {
            if !fence.is_null() && !ready(fence) {
                break;
            }
            let (picture, fence) = self.leaving.remove(0);
            if !fence.is_null() {
                // SAFETY: as above.
                unsafe { (self.f.delete_fence)(fence) };
            }
            drop(picture);
        }
        if self.opened.iter().any(|o| o.image.strong_count() == 0) {
            // SAFETY: as above.
            unsafe { self.close(false) };
        }
    }

    /// Hands over all pictures when nothing more is drawn, so that the GPU gets its
    /// memory back even though no one calls again.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn settle(&mut self) {
        if self.leaving.is_empty() {
            return;
        }
        // SAFETY: as stated above.
        unsafe {
            (self.f.finish)();
            for (picture, fence) in std::mem::take(&mut self.leaving) {
                if !fence.is_null() {
                    (self.f.delete_fence)(fence);
                }
                drop(picture);
            }
            self.close(false);
        }
    }

    /// When whoever draws is dropped.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn end(&mut self) {
        // SAFETY: as stated above.
        unsafe {
            self.settle();
            self.close(true);
        }
    }
}

/// Closes a file that no one accepted.
fn close(file: i32) {
    #[cfg(unix)]
    // SAFETY: the file is ours, and no one else has been given it.
    drop(unsafe { <std::os::fd::OwnedFd as std::os::fd::FromRawFd>::from_raw_fd(file) });
    #[cfg(not(unix))]
    let _ = file;
}
