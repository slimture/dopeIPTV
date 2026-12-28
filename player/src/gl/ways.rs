//! Vägarna från avkodaren till OpenGL utan datorns minne: MediaCodecs buffertar
//! (hardware.rs), minne från Vulkan (share.rs) och i Linux ytor från VA-API (dmabuf.rs). Bilden
//! själv säger vilken.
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
    /// Den senaste bilden kom från MediaCodec.
    copied: bool,
}

impl Share {
    /// `None` när OpenGL inte kan ta emot något.
    ///
    /// # Safety
    /// Sammanhanget är aktivt, som för `Renderer`.
    pub unsafe fn new(get: &dyn Fn(&CStr) -> *const c_void) -> Option<Self> {
        // SAFETY: enligt ovan.
        let (hardware, memory) = unsafe { (hardware::Share::new(get), share::Share::new(get)) };
        let any = hardware.is_some() || memory.is_some();
        #[cfg(target_os = "linux")]
        // SAFETY: enligt ovan.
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

    /// Texturerna är vanliga, och får läsas som alla andra. Annars är de kortets egna, utan
    /// mellanstorlekar.
    pub fn plain(&self) -> bool {
        self.copied || self.memory.as_ref().is_some_and(share::Share::plain)
    }

    /// Så stort värde har en punkt som är full i texturen.
    pub fn whole(&self, depth: u8) -> f32 {
        match &self.memory {
            Some(memory) if !self.copied => memory.whole(depth),
            None if !self.copied => share::whole(depth),
            _ if depth > 8 => 1023.0,
            _ => 255.0,
        }
    }

    /// # Safety
    /// Som `new`.
    pub unsafe fn textures(&mut self, picture: &Arc<Picture>) -> Option<[u32; 2]> {
        // SAFETY: enligt ovan.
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
    /// Som `new`.
    pub unsafe fn leave(&mut self, picture: Arc<Picture>) {
        // SAFETY: enligt ovan. MediaCodecs bilder har en egen kopia.
        self.memory.iter_mut().for_each(|share| unsafe { share.leave(picture.clone()) });
        #[cfg(target_os = "linux")]
        // SAFETY: som ovan.
        self.surfaces.iter_mut().for_each(|share| unsafe { share.leave(picture.clone()) });
    }

    /// # Safety
    /// Som `new`.
    pub unsafe fn sweep(&mut self) {
        // SAFETY: enligt ovan.
        unsafe {
            self.hardware.iter_mut().for_each(|share| share.sweep());
            self.memory.iter_mut().for_each(|share| share.sweep());
            #[cfg(target_os = "linux")]
            self.surfaces.iter_mut().for_each(|share| share.sweep());
        }
    }

    /// # Safety
    /// Som `new`.
    pub unsafe fn settle(&mut self) {
        // SAFETY: enligt ovan.
        unsafe {
            self.hardware.iter_mut().for_each(|share| share.settle());
            self.memory.iter_mut().for_each(|share| share.settle());
            #[cfg(target_os = "linux")]
            self.surfaces.iter_mut().for_each(|share| share.settle());
        }
    }

    /// # Safety
    /// Som `new`.
    pub unsafe fn end(&mut self) {
        // SAFETY: enligt ovan.
        unsafe {
            self.hardware.iter_mut().for_each(|share| share.end());
            self.memory.iter_mut().for_each(|share| share.end());
            #[cfg(target_os = "linux")]
            self.surfaces.iter_mut().for_each(|share| share.settle());
        }
    }
}
