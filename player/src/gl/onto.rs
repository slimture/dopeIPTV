//! OpenGL draws into a texture that belongs to Direct3D 11, through WGL_NV_DX_interop2. Used when the
//! picture is to be shown by Windows instead of by OpenGL, as for HDR (`src/show/dxgi.rs`).
use super::dx::window_has;
use super::share::{functions, has};
use crate::video::d3d11::direct::Luid;
use std::ffi::{CStr, c_void};
use std::ptr::null_mut;

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;
type Handle = *mut c_void;

functions! {
    Calls {
        get_error = c"glGetError"() -> u32;
        gen_textures = c"glGenTextures"(i32, *mut u32);
        delete_textures = c"glDeleteTextures"(i32, *const u32);
        gen_framebuffers = c"glGenFramebuffers"(i32, *mut u32);
        delete_framebuffers = c"glDeleteFramebuffers"(i32, *const u32);
        bind_framebuffer = c"glBindFramebuffer"(u32, u32);
        framebuffer_texture = c"glFramebufferTexture2D"(u32, u32, u32, u32, i32);
        check = c"glCheckFramebufferStatus"(u32) -> u32;
        clear_color = c"glClearColor"(f32, f32, f32, f32);
        clear = c"glClear"(u32);
        finish = c"glFinish"();
    }
    Interop {
        open = c"wglDXOpenDeviceNV"(Handle) -> Handle;
        close = c"wglDXCloseDeviceNV"(Handle) -> i32;
        register = c"wglDXRegisterObjectNV"(Handle, Handle, u32, u32, u32) -> Handle;
        unregister = c"wglDXUnregisterObjectNV"(Handle, Handle) -> i32;
        lock = c"wglDXLockObjectsNV"(Handle, i32, *const Handle) -> i32;
        unlock = c"wglDXUnlockObjectsNV"(Handle, i32, *const Handle) -> i32;
    }
    Card {
        get_bytes = c"glGetUnsignedBytevEXT"(u32, *mut u8);
    }
}

const TEXTURE: u32 = 0x0de1;
const FRAMEBUFFER: u32 = 0x8d40;
const COMPLETE: u32 = 0x8cd5;
const LUID: u32 = 0x9599;
/// What was in the texture is not needed when we start on a new picture.
const WRITE_DISCARD: u32 = 2;

/// Does it work at all in this context, and on which GPU does it draw, if it knows?
///
/// # Safety
/// The context is current, as for `Renderer`.
pub(crate) unsafe fn card(get: Get) -> Option<Option<Luid>> {
    // SAFETY: as stated above.
    unsafe {
        let f = Calls::load(get)?;
        Interop::load(get).filter(|_| window_has(get, b"WGL_NV_DX_interop2"))?;
        Some(Card::load(get).filter(|_| has(get, c"GL_EXT_memory_object_win32")).and_then(|card| {
            clear(&f);
            let mut luid = [0; 8];
            (card.get_bytes)(LUID, luid.as_mut_ptr());
            ((f.get_error)() == 0 && luid != [0; 8]).then_some(luid)
        }))
    }
}

/// Old errors are someone else's.
unsafe fn clear(f: &Calls) {
    // SAFETY: the context is current.
    (0..16).take_while(|_| unsafe { (f.get_error)() } != 0).for_each(drop);
}

/// A GPU in Direct3D, opened in OpenGL, and the texture to draw into. All calls are made where
/// the context is current, and `close` before it is dropped.
pub(crate) struct Onto {
    f: Calls,
    interop: Interop,
    card: Handle,
    framebuffer: u32,
    texture: u32,
    object: Handle,
    /// The texture belongs to OpenGL right now, and it was possible to draw into it.
    locked: bool,
    whole: bool,
}

// SAFETY: as for `Renderer`: everything happens where the context is current.
unsafe impl Send for Onto {}

impl Onto {
    /// # Safety
    /// The context is current, and `device` is an ID3D11Device that lives until `close`.
    pub(crate) unsafe fn new(get: Get, device: Handle) -> Option<Self> {
        // SAFETY: as stated above.
        unsafe {
            let (f, interop) = (Calls::load(get)?, Interop::load(get)?);
            let card = (interop.open)(device);
            if card.is_null() {
                return None;
            }
            let mut framebuffer = 0;
            (f.gen_framebuffers)(1, &mut framebuffer);
            Some(Self { f, interop, card, framebuffer, texture: 0, object: null_mut(), locked: false, whole: false })
        }
    }

    /// The texture to draw into from now on.
    ///
    /// # Safety
    /// `texture` is an ID3D11Texture2D on the same GPU that lives until `detach` or `close`.
    pub(crate) unsafe fn attach(&mut self, texture: Handle) -> bool {
        self.detach();
        // SAFETY: as stated above.
        unsafe {
            (self.f.gen_textures)(1, &mut self.texture);
            self.object = (self.interop.register)(self.card, texture, self.texture, TEXTURE, WRITE_DISCARD);
        }
        !self.object.is_null()
    }

    /// Direct3D may release the texture after this.
    pub(crate) fn detach(&mut self) {
        self.unlock();
        // SAFETY: the context is current, and zero may be deleted.
        unsafe {
            if !self.object.is_null() {
                (self.interop.unregister)(self.card, self.object);
            }
            (self.f.delete_textures)(1, &self.texture);
        }
        (self.object, self.texture, self.whole) = (null_mut(), 0, false);
    }

    /// The surface to draw into, until `unlock`.
    pub(crate) fn lock(&mut self) -> Option<u32> {
        if self.object.is_null() {
            return None;
        }
        // SAFETY: the context is current, and the texture is registered.
        unsafe {
            self.locked = self.locked || (self.interop.lock)(self.card, 1, &self.object) != 0;
            if self.locked && !self.whole {
                // May only be attached while it is locked.
                clear(&self.f);
                (self.f.bind_framebuffer)(FRAMEBUFFER, self.framebuffer);
                (self.f.framebuffer_texture)(FRAMEBUFFER, 0x8ce0, TEXTURE, self.texture, 0);
                self.whole = (self.f.check)(FRAMEBUFFER) == COMPLETE && (self.f.get_error)() == 0;
                (self.f.bind_framebuffer)(FRAMEBUFFER, 0);
            }
        }
        if !self.whole {
            self.unlock();
        }
        self.whole.then_some(self.framebuffer)
    }

    /// Direct3D gets the texture when the GPU has finished drawing into it. False when it was not locked.
    pub(crate) fn unlock(&mut self) -> bool {
        // SAFETY: as for `lock`.
        std::mem::take(&mut self.locked) && unsafe { (self.interop.unlock)(self.card, 1, &self.object) != 0 }
    }

    /// The window's own surface becomes black.
    pub(crate) fn blacken(&self) {
        // SAFETY: the context is current. The renderer has left scissor and color mask turned off.
        unsafe {
            (self.f.bind_framebuffer)(FRAMEBUFFER, 0);
            (self.f.clear_color)(0.0, 0.0, 0.0, 1.0);
            (self.f.clear)(0x4000);
        }
    }

    /// Waits until the GPU has done everything that OpenGL has asked for.
    pub(crate) fn finish(&self) {
        // SAFETY: the context is current.
        unsafe { (self.f.finish)() };
    }

    pub(crate) fn close(mut self) {
        self.detach();
        // SAFETY: nothing is open through the GPU any more.
        unsafe {
            (self.f.delete_framebuffers)(1, &self.framebuffer);
            (self.interop.close)(self.card);
        }
    }
}
