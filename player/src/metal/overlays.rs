//! The program's own pictures on top of the video, from src/draw/signs.rs.
use super::*;
use crate::gl::Overlays;

/// MTLGPUFamilyApple3 and MTLGPUFamilyMac2. Older ones have smaller textures.
const LARGE: [isize; 2] = [1003, 2002];

/// The largest side of a texture.
pub(super) fn most(device: &Own) -> i32 {
    // SAFETY: as in `Renderer::new`.
    let large = LARGE.iter().any(|&family| unsafe { send!(device.raw(), c"supportsFamily:", family => isize; i8) } != 0);
    if large { 16384 } else { 8192 }
}

pub(super) fn texture(device: &Own, pixels: &[u8], [w, h]: [usize; 2]) -> Result<Own, String> {
    // SAFETY: the rows are tightly packed, and `Overlay::new` has counted them.
    unsafe {
        let made = new_texture(device, BGRA8, w, h)?;
        fill(&made, w, h, pixels.as_ptr().cast(), w * 4);
        Ok(made)
    }
}

impl Renderer {
    /// The pictures laid on top from the next time something is drawn, in the surface's pixels.
    /// The video's colors, zoom and rotation do not affect them.
    pub fn set_overlays(&mut self, overlays: Arc<Overlays>) {
        self.signs.all = overlays;
    }

    /// How many times a picture has been sent to the GPU. For those who measure.
    pub fn overlay_uploads(&self) -> usize {
        self.signs.uploads
    }
}
