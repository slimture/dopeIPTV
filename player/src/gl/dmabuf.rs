//! Ytor från VA-API i Linux (src/video/vaapi/share.rs), som OpenGL tar in genom EGL och läser
//! som de är. Kräver att OpenGL går genom EGL på samma kort som avkodar, och
//! EGL_EXT_image_dma_buf_import med _modifiers. Med GLX, eller när något saknas, läser den
//! som ritar punkterna ur datorns minne i stället.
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
/// Filen, början, längden på en rad, och modifierarens två halvor, för var och en av de fyra delarna.
const PARTS: [[i32; 5]; 4] = [
    [0x3272, 0x3273, 0x3274, 0x3443, 0x3444],
    [0x3275, 0x3276, 0x3277, 0x3445, 0x3446],
    [0x3278, 0x3279, 0x327a, 0x3447, 0x3448],
    [0x3440, 0x3441, 0x3442, 0x3449, 0x344a],
];

/// Finns ordet bland dem som `text` räknar upp?
///
/// # Safety
/// `text` är noll eller en text från EGL.
unsafe fn lists(text: *const c_char, word: &str) -> bool {
    // SAFETY: enligt ovan.
    !text.is_null() && unsafe { CStr::from_ptr(text) }.to_str().is_ok_and(|all| all.split(' ').any(|one| one == word))
}

/// Är det EGL som är aktivt i tråden? Det frågas systemets EGL om, aldrig `get`: är `get` GLX
/// kan den svara med en adress för varje namn den får, och den går inte att anropa.
fn through_egl() -> bool {
    let Some(library) = crate::library::open(&[c"libEGL.so.1"]) else { return false };
    // SAFETY: biblioteket är öppet, och eglGetCurrentDisplay ser ut så. Den går alltid att anropa.
    unsafe {
        crate::library::find(library, c"eglGetCurrentDisplay")
            .is_ok_and(|find| !std::mem::transmute::<*mut c_void, unsafe extern "C" fn() -> *mut c_void>(find)().is_null())
    }
}

/// Funktionerna i systemets EGL, som är aktivt. `get` har inte alltid alla.
fn address(get: Get, name: &CStr) -> *const c_void {
    let own = get(name);
    if !own.is_null() {
        return own;
    }
    let Some(library) = crate::library::open(&[c"libEGL.so.1"]) else { return null() };
    // SAFETY: biblioteket är öppet, och eglGetProcAddress ser ut så.
    unsafe {
        let Ok(find) = crate::library::find(library, c"eglGetProcAddress") else { return null() };
        let direct = crate::library::find(library, name).unwrap_or(null_mut());
        if direct.is_null() { std::mem::transmute::<*mut c_void, unsafe extern "C" fn(*const c_char) -> *const c_void>(find)(name.as_ptr()) } else { direct }
    }
}

/// Tar emot bilder som ligger på en yta från VA-API.
pub struct Share {
    egl: Egl,
    display: *mut c_void,
    f: Functions,
    storage: Option<Storage>,
    plain: Option<Plain>,
    key: Key,
    /// Så länge den finns lämnar avkodaren sina ytor på kortet.
    viewer: Option<Viewer>,
    /// Texturerna till bilden som ritas nu.
    now: Option<[u32; 2]>,
    /// Bilder som inte ritas mer, tills kortet är klart med det som ritades.
    leaving: Vec<(Arc<Picture>, [u32; 2], *mut c_void)>,
}

fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at: (0, 0) } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    ((surface.frame.width as usize, surface.frame.height as usize) == (picture.format.width, picture.format.height)).then_some(surface)
}

/// Bara den tråd som ritar rör dem.
// SAFETY: pekarna är namn som OpenGL och EGL delade ut, och `Renderer` lovar att allt
// sker där sammanhanget är aktivt.
unsafe impl Send for Share {}

impl Share {
    /// # Safety
    /// Sammanhanget är aktivt.
    pub unsafe fn new(get: Get) -> Result<Self, &'static str> {
        const MISSING: &str = "EGL saknar det som behövs för att ta emot ytor";
        if !through_egl() {
            return Err("OpenGL går inte genom EGL");
        }
        let egl = Egl::load(&|name| address(get, name)).ok_or(MISSING)?;
        // SAFETY: enligt ovan, och EGL:s funktioner ser ut så enligt Khronos register.
        unsafe {
            let display = (egl.display)();
            if display.is_null() {
                return Err("OpenGL går inte genom EGL");
            }
            let list = (egl.query)(display, EXTENSIONS);
            if !["EGL_KHR_image_base", "EGL_EXT_image_dma_buf_import", "EGL_EXT_image_dma_buf_import_modifiers"].iter().all(|name| lists(list, name)) {
                return Err(MISSING);
            }
            let storage = if has(get, c"GL_EXT_EGL_image_storage") { Storage::load(get) } else { None };
            let plain = if has(get, c"GL_OES_EGL_image") { Plain::load(get) } else { None };
            if storage.is_none() && plain.is_none() {
                return Err("OpenGL kan inte ta emot en bild från EGL");
            }
            let f = Functions::load(get).ok_or("OpenGL saknar det som behövs för att ta emot ytor")?;
            let key = Self::card(&egl, display).ok_or("EGL säger inte vilket kort som ritar")?;
            Ok(Self { egl, display, f, storage, plain, viewer: Some(Viewer::new(key.clone())), key, now: None, leaving: Vec::new() })
        }
    }

    /// Kortet som ritar. Utan det kunde en yta från ett annat kort bli skräp på skärmen.
    ///
    /// # Safety
    /// `display` är i gång.
    unsafe fn card(egl: &Egl, display: *mut c_void) -> Option<Key> {
        // SAFETY: enligt ovan. Texterna är EGL:s egna.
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
    /// Som `new`. Den förra bilden är lämnad med `leave`.
    pub unsafe fn textures(&mut self, picture: &Picture) -> Option<[u32; 2]> {
        let viewer = self.viewer.as_ref()?;
        let frame = &surface(picture)?.frame;
        // SAFETY: enligt ovan.
        let made = unsafe { self.open(frame) };
        if made.is_none() {
            // Den här bilden, de som redan är på väg och resten går genom minnet.
            viewer.unable(frame.deep, "OpenGL tog inte emot ytan");
        }
        self.now = made;
        made
    }

    unsafe fn open(&self, frame: &Frame) -> Option<[u32; 2]> {
        let f = &self.f;
        let mut textures = [0; 2];
        // SAFETY: sammanhanget är aktivt.
        unsafe {
            // Gamla fel är någon annans.
            (0..16).take_while(|_| (f.get_error)() != 0).for_each(drop);
            (f.gen_textures)(2, textures.as_mut_ptr());
            if (0..2).all(|n| self.bind(frame, n, textures[n])) {
                return Some(textures);
            }
            (f.delete_textures)(2, textures.as_ptr());
        }
        None
    }

    /// Gör ett plan till en textur. EGL lånar bara filerna, och texturen håller själv i minnet
    /// när EGL:s bild är borta.
    unsafe fn bind(&self, frame: &Frame, n: usize, texture: u32) -> bool {
        // Bara den synliga delen, så att inget utanför den blandas in i kanten.
        let size = [frame.width >> n, frame.height >> n].map(|v| v as i32);
        // EGL_WIDTH, EGL_HEIGHT och EGL_LINUX_DRM_FOURCC_EXT. EGL_IMAGE_PRESERVED: annars får
        // punkterna bli vad som helst när bilden öppnas.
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
        // SAFETY: sammanhanget är aktivt, och listan slutar med EGL_NONE.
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
    /// Som `new`.
    pub unsafe fn leave(&mut self, picture: Arc<Picture>) {
        if let Some(textures) = self.now.take() {
            // SAFETY: sammanhanget är aktivt.
            let fence = unsafe { (self.f.fence)(0x9117, 0) };
            if fence.is_null() {
                // Utan stängsel vet vi inte när kortet är klart, annat än genom att vänta in det.
                // SAFETY: som ovan.
                unsafe { (self.f.finish)() };
            }
            self.leaving.push((picture, textures, fence));
        }
    }

    /// # Safety
    /// Som `new`.
    pub unsafe fn sweep(&mut self) {
        // Klar redan eller klar nu. Vid ett fel är det bara att vänta in kortet.
        while let Some(&(_, textures, fence)) = self.leaving.first() {
            // SAFETY: sammanhanget är aktivt.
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
            // Avkodaren får ytan här.
            drop(self.leaving.remove(0));
        }
    }

    /// # Safety
    /// Som `new`.
    pub unsafe fn settle(&mut self) {
        if self.leaving.is_empty() {
            return;
        }
        // SAFETY: sammanhanget är aktivt. Efter `finish` är allt klart.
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
