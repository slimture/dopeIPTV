//! Tar emot bilder ur grafikkortets minne, från avkodaren i src/video/gpu.
//! Kräver att OpenGL ritar på samma kort som avkodar, och tilläggen
//! EXT_memory_object_fd och helst EXT_semaphore_fd. Går det inte läser den som
//! ritar punkterna ur datorns minne i stället.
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
                    // SAFETY: OpenGL lovar att funktionen med det namnet ser ut så.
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

/// En bild från kortet som är öppnad här.
struct Opened {
    id: u64,
    /// Så att den kan stängas när sessionen på kortet är borta.
    image: Weak<Image>,
    memory: [u32; 2],
    textures: [u32; 2],
    semaphore: u32,
}

/// Finns tillägget?
///
/// # Safety
/// Sammanhanget är aktivt.
pub unsafe fn has(get: Get, name: &CStr) -> bool {
    let Some(basic) = Basic::load(get) else { return false };
    let mut count = 0;
    // SAFETY: enligt ovan.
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
    /// Så länge den finns lämnar avkodaren sina bilder på kortet.
    viewer: Option<Viewer>,
    key: Key,
    opened: Vec<Opened>,
    /// Bilder som inte ritas mer, tills kortet är klart med det som ritades.
    leaving: Vec<(Arc<Picture>, *mut c_void)>,
}

/// Bara den tråd som ritar rör dem.
// SAFETY: pekarna är namn som OpenGL delade ut, och `Renderer` lovar att allt
// sker där sammanhanget är aktivt.
unsafe impl Send for Share {}

fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    let sheet = &surface.image.sheets[0];
    let same = (surface.at.0 as usize, surface.at.1 as usize) == *at && (sheet.width as usize, sheet.height as usize) == (picture.format.width, picture.format.height);
    same.then_some(surface)
}

pub fn whole(depth: u8) -> f32 {
    // Tio bitar ligger överst i sexton.
    if depth > 8 { 65535.0 / f32::from(1u16 << (16 - depth)) } else { 255.0 }
}

impl Share {
    /// Texturerna är kortets egna, utan mellanstorlekar.
    pub fn plain(&self) -> bool {
        false
    }

    /// Så stort värde har en punkt som är full i texturen.
    pub fn whole(&self, depth: u8) -> f32 {
        whole(depth)
    }

    /// `None` när OpenGL inte kan ta emot något.
    ///
    /// # Safety
    /// Sammanhanget är aktivt, som för `Renderer`.
    pub unsafe fn new(get: Get) -> Option<Self> {
        // SAFETY: enligt ovan.
        unsafe {
            // Funktionerna kan gå att hitta fast tillägget inte finns.
            let basic = Basic::load(get)?;
            let has = |name: &CStr| has(get, name);
            let there = has(c"GL_EXT_memory_object") && has(c"GL_EXT_memory_object_fd");
            let Some(f) = Functions::load(get).filter(|_| there) else {
                refuse("OpenGL saknar EXT_memory_object_fd");
                return None;
            };
            let semaphores = if has(c"GL_EXT_semaphore") && has(c"GL_EXT_semaphore_fd") { Semaphores::load(get) } else { None };
            // Flera kort på en gång går inte att dela med.
            let mut cards = 0;
            (basic.get_integer)(0x9596, &mut cards);
            if cards != 1 {
                refuse("OpenGL ritar på flera kort");
                return None;
            }
            let mut key = [0; 32];
            (f.get_bytes_of)(0x9597, 0, key.as_mut_ptr());
            (f.get_bytes)(0x9598, key[16..].as_mut_ptr());
            Some(Self { f, semaphores, viewer: Some(Viewer::new(key)), key, opened: Vec::new(), leaving: Vec::new() })
        }
    }

    /// Tar emot bilder från kortet, eller låter dem gå genom minnet.
    pub fn enable(&mut self, on: bool) {
        self.viewer = on.then(|| Viewer::new(self.key));
    }

    /// Texturerna med bildens ljusstyrka och färger, om den går att rita från
    /// kortet. Anropas en gång när bilden är ny.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn textures(&mut self, picture: &Picture) -> Option<[u32; 2]> {
        self.viewer.as_ref()?;
        let surface = surface(picture)?;
        let image = &surface.image;
        // SAFETY: enligt ovan.
        unsafe {
            let at = match self.opened.iter().position(|o| o.id == image.id) {
                Some(at) => at,
                None => {
                    self.close(false);
                    let Some(opened) = self.open(image, picture.format.depth.0 > 8) else {
                        // Nästa bild kommer genom minnet, och så resten.
                        self.viewer = None;
                        refuse("OpenGL tog inte emot kortets minne");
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
        // SAFETY: sammanhanget är aktivt.
        let made = unsafe {
            // Gamla fel är någon annans.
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
                // OpenGL stänger filen, om det gick.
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
            // SAFETY: som ovan.
            unsafe { self.delete(&new) };
        }
        made.then_some(new)
    }

    unsafe fn delete(&self, opened: &Opened) {
        // SAFETY: sammanhanget är aktivt. OpenGL väntar själv in det som ritas.
        unsafe {
            (self.f.delete_textures)(2, opened.textures.as_ptr());
            (self.f.delete_memory)(2, opened.memory.as_ptr());
            if let Some(semaphores) = self.semaphores.as_ref().filter(|_| opened.semaphore != 0) {
                (semaphores.delete)(1, &opened.semaphore);
            }
        }
    }

    /// Stänger bilder vars session är borta, eller alla.
    unsafe fn close(&mut self, all: bool) {
        let (gone, keep) = std::mem::take(&mut self.opened).into_iter().partition(|o| all || o.image.strong_count() == 0);
        self.opened = keep;
        let gone: Vec<Opened> = gone;
        // SAFETY: som `delete`.
        gone.iter().for_each(|opened| unsafe { self.delete(opened) });
    }

    /// Bilden ritas inte mer. Avkodaren får den när kortet är klart med den.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn leave(&mut self, picture: Arc<Picture>) {
        if surface(&picture).is_some_and(|s| self.opened.iter().any(|o| o.id == s.image.id)) {
            // SAFETY: enligt ovan.
            let fence = unsafe { (self.f.fence)(0x9117, 0) };
            self.leaving.push((picture, fence));
        }
    }

    /// Släpper det som kortet är klart med.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn sweep(&mut self) {
        // Klar redan, klar nu, eller ett fel som aldrig blir bättre.
        // SAFETY: enligt ovan.
        let ready = |fence| unsafe { matches!((self.f.wait)(fence, 0, 0), 0x911a | 0x911c | 0x911d) };
        while let Some(&(_, fence)) = self.leaving.first() {
            if !fence.is_null() && !ready(fence) {
                break;
            }
            let (picture, fence) = self.leaving.remove(0);
            if !fence.is_null() {
                // SAFETY: som ovan.
                unsafe { (self.f.delete_fence)(fence) };
            }
            drop(picture);
        }
        if self.opened.iter().any(|o| o.image.strong_count() == 0) {
            // SAFETY: som ovan.
            unsafe { self.close(false) };
        }
    }

    /// Lämnar alla bilder när inget mer ritas, så att kortet får tillbaka sitt
    /// minne fast ingen anropar igen.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn settle(&mut self) {
        if self.leaving.is_empty() {
            return;
        }
        // SAFETY: enligt ovan.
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

    /// När den som ritar släpps.
    ///
    /// # Safety
    /// Som `new`.
    pub unsafe fn end(&mut self) {
        // SAFETY: enligt ovan.
        unsafe {
            self.settle();
            self.close(true);
        }
    }
}

/// Stänger en fil som ingen tog emot.
fn close(file: i32) {
    #[cfg(unix)]
    // SAFETY: filen är vår, och ingen annan har fått den.
    drop(unsafe { <std::os::fd::OwnedFd as std::os::fd::FromRawFd>::from_raw_fd(file) });
    #[cfg(not(unix))]
    let _ = file;
}
