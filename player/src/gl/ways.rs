//! The ways from the decoder to OpenGL without the computer's memory: MediaCodec's buffers
//! (hardware.rs), memory from Vulkan (share.rs) and in Linux surfaces from VA-API (dmabuf.rs). The
//! picture itself says which one.
#[cfg(target_os = "linux")]
use super::dmabuf;
use super::{hardware, share};
use crate::video::Picture;
use std::ffi::{CStr, c_void};
use std::sync::Arc;

pub struct Share {
    hardware: Option<hardware::Share>,
    memory: Option<share::Share>,
    #[cfg(target_os = "linux")]
    surfaces: Option<dmabuf::Share>,
    /// The latest picture came from MediaCodec.
    copied: bool,
}

impl Share {
    /// `None` when OpenGL cannot receive anything.
    ///
    /// # Safety
    /// The context is current, as for `Renderer`.
    pub unsafe fn new(get: &dyn Fn(&CStr) -> *const c_void) -> Option<Self> {
        // SAFETY: as stated above.
        let (hardware, memory) = unsafe { (hardware::Share::new(get), share::Share::new(get)) };
        let any = hardware.is_some() || memory.is_some();
        #[cfg(target_os = "linux")]
        // SAFETY: as stated above.
        let surfaces = unsafe { dmabuf::Share::new(get) }.map_err(crate::video::vaapi::share::refuse).ok();
        #[cfg(target_os = "linux")]
        let any = any || surfaces.is_some();
        any.then_some(Self { hardware, memory, #[cfg(target_os = "linux")] surfaces, copied: false })
    }

    pub fn enable(&mut self, on: bool) {
        self.hardware.iter_mut().for_each(|share| share.enable(on));
        self.memory.iter_mut().for_each(|share| share.enable(on));
        #[cfg(target_os = "linux")]
        self.surfaces.iter_mut().for_each(|share| share.enable(on));
    }

    /// The textures are ordinary, and may be read like all others. Otherwise they are the GPU's own,
    /// without mipmaps.
    pub fn plain(&self) -> bool {
        self.copied || self.memory.as_ref().is_some_and(share::Share::plain)
    }

    /// The value of a pixel that is full in the texture.
    pub fn whole(&self, depth: u8) -> f32 {
        match &self.memory {
            Some(memory) if !self.copied => memory.whole(depth),
            None if !self.copied => share::whole(depth),
            _ if depth > 8 => 1023.0,
            _ => 255.0,
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn textures(&mut self, picture: &Arc<Picture>) -> Option<[u32; 2]> {
        // SAFETY: as stated above.
        unsafe {
            let own = self.hardware.as_mut().and_then(|share| share.textures(picture));
            self.copied = own.is_some();
            let own = own.or_else(|| self.memory.as_mut()?.textures(picture));
            #[cfg(target_os = "linux")]
            let own = own.or_else(|| self.surfaces.as_mut()?.textures(picture));
            own
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn leave(&mut self, picture: Arc<Picture>) {
        // SAFETY: as stated above. MediaCodec's pictures have a copy of their own.
        self.memory.iter_mut().for_each(|share| unsafe { share.leave(picture.clone()) });
        #[cfg(target_os = "linux")]
        // SAFETY: as above.
        self.surfaces.iter_mut().for_each(|share| unsafe { share.leave(picture.clone()) });
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn sweep(&mut self) {
        // SAFETY: as stated above.
        unsafe {
            self.hardware.iter_mut().for_each(|share| share.sweep());
            self.memory.iter_mut().for_each(|share| share.sweep());
            #[cfg(target_os = "linux")]
            self.surfaces.iter_mut().for_each(|share| share.sweep());
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn settle(&mut self) {
        // SAFETY: as stated above.
        unsafe {
            self.hardware.iter_mut().for_each(|share| share.settle());
            self.memory.iter_mut().for_each(|share| share.settle());
            #[cfg(target_os = "linux")]
            self.surfaces.iter_mut().for_each(|share| share.settle());
        }
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn end(&mut self) {
        // SAFETY: as stated above.
        unsafe {
            self.hardware.iter_mut().for_each(|share| share.end());
            self.memory.iter_mut().for_each(|share| share.end());
            #[cfg(target_os = "linux")]
            self.surfaces.iter_mut().for_each(|share| share.settle());
        }
    }
}
