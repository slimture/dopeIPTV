//! The program's own pictures on top of the video, as in src/gl/overlays.rs.
use super::*;
use crate::gl::Overlays;
use std::collections::BTreeMap;

/// MTLGPUFamilyApple3 and MTLGPUFamilyMac2. Older ones have smaller textures.
const LARGE: [isize; 2] = [1003, 2002];

/// A picture that is in a texture. The texture never changes, because the GPU may
/// still be reading it: new contents get a new one.
struct Loaded {
    texture: Own,
    size: [i32; 2],
    pixels: Arc<[u8]>,
}

#[derive(Default)]
pub(super) struct Signs {
    all: Arc<Overlays>,
    on_card: BTreeMap<i32, Loaded>,
    uploads: usize,
}

/// What is visible of a picture, as position and size on a surface and where in the picture it starts.
fn inside([x, y]: [i32; 2], [w, h]: [i32; 2], target: [usize; 2]) -> Option<([i32; 4], [i32; 2])> {
    let cut = |at: i32, size: i32, whole: usize| {
        let (at, whole) = (i64::from(at), whole as i64);
        let (from, to) = (at.max(0), (at + i64::from(size)).min(whole));
        (from < to).then_some((from as i32, (to - from) as i32, (from - at) as i32))
    };
    let ((x, w, left), (y, h, top)) = (cut(x, w, target[0])?, cut(y, h, target[1])?);
    Some(([x, y, w, h], [left, top]))
}

impl Signs {
    /// What is to be drawn on top over the whole surface, the bottom one first: where, with what, and
    /// what the shader is to know.
    pub(super) fn ready<'a>(&'a mut self, device: &Own, target: &Target, wide: bool) -> Result<Vec<([i32; 4], &'a Own, Values)>, String> {
        let all = self.all.clone();
        self.on_card.retain(|id, _| all.contains_key(id));
        if all.is_empty() {
            return Ok(Vec::new());
        }
        // SAFETY: as in `Renderer::new`.
        let large = LARGE.iter().any(|&family| unsafe { send!(device.raw(), c"supportsFamily:", family => isize; i8) } != 0);
        let most = if large { 16384 } else { 8192 };
        for (id, overlay) in all.iter() {
            let ([w, h], pixels) = (overlay.size(), overlay.pixels());
            let same = |old: &Loaded| old.size == [w, h] && Arc::ptr_eq(&old.pixels, pixels);
            if self.on_card.get(id).is_some_and(same) {
                continue;
            }
            self.on_card.remove(id);
            if w.max(h) > most {
                continue;
            }
            // SAFETY: the rows are tightly packed, and `Overlay::new` has counted them.
            let texture = unsafe {
                let made = new_texture(device, BGRA8, w as usize, h as usize)?;
                fill(&made, w as usize, h as usize, pixels.as_ptr().cast(), w as usize * 4);
                made
            };
            self.uploads += 1;
            self.on_card.insert(*id, Loaded { texture, size: [w, h], pixels: pixels.clone() });
        }
        let gamut = rows(light::between(Primaries::Bt709, Primaries::Bt2020));
        let one = |(id, loaded): (&i32, &'a Loaded)| {
            let [w, h] = loaded.size.map(|v| v as f32);
            let (area, from) = inside(all[id].at, loaded.size, [target.width, target.height])?;
            let values = Values {
                across: [area[2] as f32 / w, 0.0, from[0] as f32 / w, 0.0],
                down: [0.0, area[3] as f32 / h, from[1] as f32 / h, 0.0],
                size: [w, h, 0.0, 0.0],
                gamut,
                what: [f32::from(u8::from(wide)), 0.0, 0.0, 0.0],
                ..Values::default()
            };
            Some((area, &loaded.texture, values))
        };
        Ok(self.on_card.iter().filter_map(one).collect())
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
