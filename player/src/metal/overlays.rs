//! Programmets egna bilder ovanpå videon, som i src/gl/overlays.rs.
use super::*;
use crate::gl::Overlays;
use std::collections::BTreeMap;

/// MTLGPUFamilyApple3 och MTLGPUFamilyMac2. Äldre har mindre texturer.
const LARGE: [isize; 2] = [1003, 2002];

/// En bild som ligger i en textur. Texturen ändras aldrig, för grafikkortet kan
/// läsa den än: nytt innehåll får en ny.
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

/// Det som syns av en bild, som plats och storlek på en yta och var i bilden det börjar.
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
    /// Det som ska ritas överst på hela ytan, underst först: var, med vad, och
    /// det ritprogrammet ska få veta.
    pub(super) fn ready<'a>(&'a mut self, device: &Own, target: &Target, wide: bool) -> Result<Vec<([i32; 4], &'a Own, Values)>, String> {
        let all = self.all.clone();
        self.on_card.retain(|id, _| all.contains_key(id));
        if all.is_empty() {
            return Ok(Vec::new());
        }
        // SAFETY: som i `Renderer::new`.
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
            // SAFETY: raderna ligger tätt, och `Overlay::new` har räknat dem.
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
    /// Bilderna som läggs överst från nästa gång det ritas, i ytans punkter.
    /// Bildens färger, zoom och vridning rör dem inte.
    pub fn set_overlays(&mut self, overlays: Arc<Overlays>) {
        self.signs.all = overlays;
    }

    /// Så många gånger har en bild skickats till kortet. För den som mäter.
    pub fn overlay_uploads(&self) -> usize {
        self.signs.uploads
    }
}
