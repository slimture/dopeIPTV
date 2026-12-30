//! Surfaces from VA-API in Linux (src/video/vaapi/share.rs), which OpenGL imports through EGL and reads
//! as they are. Requires that OpenGL goes through EGL on the same GPU that decodes, and
//! EGL_EXT_image_dma_buf_import with _modifiers. With GLX, or when something is missing, whoever
//! draws reads the pixels from the computer's memory instead.
use super::share::{functions, has};
use crate::video::vaapi::share::{Frame, INVALID, Key, Surface, Viewer};
use crate::video::{Picture, Pixels};
use std::ffi::{CStr, c_char, c_void};
use std::os::fd::AsRawFd;
use std::ptr::{null, null_mut};
use std::sync::Arc;

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;

functions! {
    Egl {
        display = c"eglGetCurrentDisplay"() -> *mut c_void;
        query = c"eglQueryString"(*mut c_void, i32) -> *const c_char;
        create = c"eglCreateImageKHR"(*mut c_void, *mut c_void, u32, *mut c_void, *const i32) -> *mut c_void;
        destroy = c"eglDestroyImageKHR"(*mut c_void, *mut c_void) -> u32;
        attribute = c"eglQueryDisplayAttribEXT"(*mut c_void, i32, *mut isize) -> u32;
        device_text = c"eglQueryDeviceStringEXT"(*mut c_void, i32) -> *const c_char;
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
    }
    Storage {
        target = c"glEGLImageTargetTexStorageEXT"(u32, *mut c_void, *const i32);
    }
    Plain {
        target = c"glEGLImageTargetTexture2DOES"(u32, *mut c_void);
    }
}

const TEXTURE: u32 = 0x0de1;
const NONE: i32 = 0x3038;
const EXTENSIONS: i32 = 0x3055;
const DEVICE: i32 = 0x322c;
const DEVICE_FILE: i32 = 0x3233;
const RENDER_FILE: i32 = 0x3377;
const DMA_BUF: u32 = 0x3270;
/// The file, the start, the length of a row, and the two halves of the modifier, for each of the four
/// parts.
const PARTS: [[i32; 5]; 4] = [
    [0x3272, 0x3273, 0x3274, 0x3443, 0x3444],
    [0x3275, 0x3276, 0x3277, 0x3445, 0x3446],
    [0x3278, 0x3279, 0x327a, 0x3447, 0x3448],
    [0x3440, 0x3441, 0x3442, 0x3449, 0x344a],
];

/// Is the word among those that `text` lists?
///
/// # Safety
/// `text` is null or a text from EGL.
unsafe fn lists(text: *const c_char, word: &str) -> bool {
    // SAFETY: as stated above.
    !text.is_null() && unsafe { CStr::from_ptr(text) }.to_str().is_ok_and(|all| all.split(' ').any(|one| one == word))
}

/// Is it EGL that is current on the thread? The system's EGL is asked, never `get`: if `get` is GLX
/// it can answer with an address for every name it is given, and that cannot be called.
fn through_egl() -> bool {
    let Some(library) = crate::library::open(&[c"libEGL.so.1"]) else { return false };
    // SAFETY: the library is open, and eglGetCurrentDisplay has this signature. It can always be called.
    unsafe {
        crate::library::find(library, c"eglGetCurrentDisplay")
            .is_ok_and(|find| !std::mem::transmute::<*mut c_void, unsafe extern "C" fn() -> *mut c_void>(find)().is_null())
    }
}

/// The functions in the system's EGL, which is current. `get` does not always have all of them.
fn address(get: Get, name: &CStr) -> *const c_void {
    let own = get(name);
    if !own.is_null() {
        return own;
    }
    let Some(library) = crate::library::open(&[c"libEGL.so.1"]) else { return null() };
    // SAFETY: the library is open, and eglGetProcAddress has this signature.
    unsafe {
        let Ok(find) = crate::library::find(library, c"eglGetProcAddress") else { return null() };
        let direct = crate::library::find(library, name).unwrap_or(null_mut());
        if direct.is_null() { std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*const c_char) -> *const c_void>(find)(name.as_ptr()) } else { direct }
    }
}

/// Receives pictures that are on a surface from VA-API.
pub struct Share {
    egl: Egl,
    display: *mut c_void,
    f: Functions,
    storage: Option<Storage>,
    plain: Option<Plain>,
    key: Key,
    /// As long as it exists, the decoder leaves its surfaces on the GPU.
    viewer: Option<Viewer>,
    /// The textures for the picture being drawn now.
    now: Option<[u32; 2]>,
    /// Pictures that are no longer drawn, until the GPU has finished with what was drawn.
    leaving: Vec<(Arc<Picture>, [u32; 2], *mut c_void)>,
}

fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at: (0, 0) } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    ((surface.frame.width as usize, surface.frame.height as usize) == (picture.format.width, picture.format.height)).then_some(surface)
}

/// Only the thread that draws touches them.
// SAFETY: the pointers are names that OpenGL and EGL handed out, and `Renderer` promises that
// everything happens where the context is current.
unsafe impl Send for Share {}

impl Share {
    /// # Safety
    /// The context is current.
    pub unsafe fn new(get: Get) -> Result<Self, &'static str> {
        const MISSING: &str = "EGL lacks what is needed to receive surfaces";
        if !through_egl() {
            return Err("OpenGL does not go through EGL");
        }
        let egl = Egl::load(&|name| address(get, name)).ok_or(MISSING)?;
        // SAFETY: as stated above, and EGL's functions have these signatures according to the Khronos
        // registry.
        unsafe {
            let display = (egl.display)();
            if display.is_null() {
                return Err("OpenGL does not go through EGL");
            }
            let list = (egl.query)(display, EXTENSIONS);
            if !["EGL_KHR_image_base", "EGL_EXT_image_dma_buf_import", "EGL_EXT_image_dma_buf_import_modifiers"].iter().all(|name| lists(list, name)) {
                return Err(MISSING);
            }
            let storage = if has(get, c"GL_EXT_EGL_image_storage") { Storage::load(get) } else { None };
            let plain = if has(get, c"GL_OES_EGL_image") { Plain::load(get) } else { None };
            if storage.is_none() && plain.is_none() {
                return Err("OpenGL can't receive a picture from EGL");
            }
            let f = Functions::load(get).ok_or("OpenGL lacks what is needed to receive surfaces")?;
            let key = Self::card(&egl, display).ok_or("EGL does not say which GPU is drawing")?;
            Ok(Self { egl, display, f, storage, plain, viewer: Some(Viewer::new(key.clone())), key, now: None, leaving: Vec::new() })
        }
    }

    /// The GPU that draws. Without it a surface from another GPU could become garbage on the screen.
    ///
    /// # Safety
    /// `display` is initialized.
    unsafe fn card(egl: &Egl, display: *mut c_void) -> Option<Key> {
        // SAFETY: as stated above. The texts are EGL's own.
        unsafe {
            let client = (egl.query)(null_mut(), EXTENSIONS);
            let mut device = 0;
            if !(lists(client, "EGL_EXT_device_query") || lists(client, "EGL_EXT_device_base")) || (egl.attribute)(display, DEVICE, &mut device) == 0 {
                return None;
            }
            let device = device as *mut c_void;
            let list = (egl.device_text)(device, EXTENSIONS);
            [("EGL_EXT_device_drm_render_node", RENDER_FILE), ("EGL_EXT_device_drm", DEVICE_FILE)].into_iter()
                .filter(|(name, _)| lists(list, name)).map(|(_, what)| (egl.device_text)(device, what))
                .find(|text| !text.is_null()).map(|text| Key::new(&CStr::from_ptr(text).to_string_lossy()))
        }
    }

    pub fn enable(&mut self, on: bool) {
        self.viewer = on.then(|| Viewer::new(self.key.clone()));
    }

    /// # Safety
    /// As for `new`. The previous picture has been handed over with `leave`.
    pub unsafe fn textures(&mut self, picture: &Picture) -> Option<[u32; 2]> {
        let viewer = self.viewer.as_ref()?;
        let frame = &surface(picture)?.frame;
        // SAFETY: as stated above.
        let made = unsafe { self.open(frame) };
        if made.is_none() {
            // This picture, those already on their way and the rest go through memory.
            viewer.unable(frame.deep, "OpenGL did not accept the surface");
        }
        self.now = made;
        made
    }

    unsafe fn open(&self, frame: &Frame) -> Option<[u32; 2]> {
        let f = &self.f;
        let mut textures = [0; 2];
        // SAFETY: the context is current.
        unsafe {
            // Old errors are someone else's.
            (0..16).take_while(|_| (f.get_error)() != 0).for_each(drop);
            (f.gen_textures)(2, textures.as_mut_ptr());
            if (0..2).all(|n| self.bind(frame, n, textures[n])) {
                return Some(textures);
            }
            (f.delete_textures)(2, textures.as_ptr());
        }
        None
    }

    /// Makes a plane into a texture. EGL only borrows the files, and the texture itself keeps the memory
    /// when EGL's image is gone.
    unsafe fn bind(&self, frame: &Frame, n: usize, texture: u32) -> bool {
        // Only the visible part, so that nothing outside it is blended into the edge.
        let size = [frame.width >> n, frame.height >> n].map(|v| v as i32);
        // EGL_WIDTH, EGL_HEIGHT and EGL_LINUX_DRM_FOURCC_EXT. EGL_IMAGE_PRESERVED: otherwise the
        // pixels may become anything when the image is opened.
        let mut list = vec![0x3057, size[0], 0x3056, size[1], 0x3271, frame.formats[n] as i32, 0x30d2, 1];
        for (part, [file, offset, pitch, low, high]) in frame.sheets[n].iter().zip(PARTS) {
            let (object, modifier) = &frame.objects[part.object];
            list.extend([file, object.as_raw_fd(), offset, part.offset as i32, pitch, part.pitch as i32]);
            if *modifier != INVALID {
                list.extend([low, *modifier as i32, high, (*modifier >> 32) as i32]);
            }
        }
        list.push(NONE);
        let f = &self.f;
        // SAFETY: the context is current, and the list ends with EGL_NONE.
        unsafe {
            let image = (self.egl.create)(self.display, null_mut(), DMA_BUF, null_mut(), list.as_ptr());
            if image.is_null() {
                return false;
            }
            (f.bind_texture)(TEXTURE, texture);
            let mut good = false;
            if let Some(storage) = &self.storage {
                (storage.target)(TEXTURE, image, null());
                good = (f.get_error)() == 0;
            }
            if let Some(plain) = self.plain.as_ref().filter(|_| !good) {
                (plain.target)(TEXTURE, image);
                good = (f.get_error)() == 0;
            }
            (self.egl.destroy)(self.display, image);
            for (what, value) in [(0x2800, 0x2601), (0x2801, 0x2601), (0x2802, 0x812f), (0x2803, 0x812f)] {
                (f.tex_parameter)(TEXTURE, what, value);
            }
            good && (f.get_error)() == 0
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn leave(&mut self, picture: Arc<Picture>) {
        if let Some(textures) = self.now.take() {
            // SAFETY: the context is current.
            let fence = unsafe { (self.f.fence)(0x9117, 0) };
            if fence.is_null() {
                // Without a fence we do not know when the GPU has finished, other than by waiting for it.
                // SAFETY: as above.
                unsafe { (self.f.finish)() };
            }
            self.leaving.push((picture, textures, fence));
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn sweep(&mut self) {
        // Finished already or finished now. After an error the only way is to wait for the GPU.
        while let Some(&(_, textures, fence)) = self.leaving.first() {
            // SAFETY: the context is current.
            unsafe {
                if !fence.is_null() {
                    match (self.f.wait)(fence, 0, 0) {
                        0x911a | 0x911c => {}
                        0x911d => (self.f.finish)(),
                        _ => break,
                    }
                    (self.f.delete_fence)(fence);
                }
                (self.f.delete_textures)(2, textures.as_ptr());
            }
            // The decoder gets the surface here.
            drop(self.leaving.remove(0));
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn settle(&mut self) {
        if self.leaving.is_empty() {
            return;
        }
        // SAFETY: the context is current. After `finish` everything has finished.
        unsafe {
            (self.f.finish)();
            for (_, textures, fence) in std::mem::take(&mut self.leaving) {
                if !fence.is_null() {
                    (self.f.delete_fence)(fence);
                }
                (self.f.delete_textures)(2, textures.as_ptr());
            }
        }
    }
}
