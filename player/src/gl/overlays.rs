//! Programmets egna bilder ovanpå videon: knappar, skyltar och tablåer.
use super::*;
use std::collections::BTreeMap;

/// Större än så är inget fönster.
const MOST: i32 = 16384;

/// Bilderna i ordning, den med lägst nummer underst.
pub type Overlays = BTreeMap<i32, Overlay>;

/// En bild med blått, grönt, rött och täckning i var sin byte, där färgerna
/// redan är multiplicerade med täckningen.
#[derive(Debug, Clone)]
pub struct Overlay {
    /// Från ytans övre vänstra hörn, i skärmens punkter. Får ligga utanför.
    pub at: [i32; 2],
    size: [i32; 2],
    pixels: Arc<[u8]>,
}

impl Overlay {
    /// Så många bytes måste finnas, eller inget om måtten är orimliga.
    pub fn bytes([width, height]: [i32; 2], stride: i32) -> Option<usize> {
        let fits = |n: i32| (1..=MOST).contains(&n);
        (fits(width) && fits(height) && stride >= width * 4)
            .then(|| (height as usize - 1) * stride as usize + width as usize * 4)
    }

    /// Kopierar bilden. `stride` är hur många bytes det är mellan raderna.
    pub fn new(at: [i32; 2], size: [i32; 2], stride: i32, data: &[u8]) -> Option<Self> {
        let data = data.get(..Self::bytes(size, stride)?)?;
        let row = size[0] as usize * 4;
        let pixels = if stride as usize == row { data.into() } else { data.chunks(stride as usize).flat_map(|r| &r[..row]).copied().collect() };
        Some(Self { at, size, pixels })
    }

    #[cfg(target_vendor = "apple")]
    pub(crate) fn size(&self) -> [i32; 2] {
        self.size
    }

    /// Raderna tätt efter varandra. Samma `Arc` är samma innehåll.
    #[cfg(target_vendor = "apple")]
    pub(crate) fn pixels(&self) -> &Arc<[u8]> {
        &self.pixels
    }

    /// Lägger in bilden. Är den som förut behöver den inte skickas till kortet igen.
    pub fn put(mut self, id: i32, all: &mut Overlays) {
        if let Some(old) = all.get(&id).filter(|old| old.size == self.size && old.pixels == self.pixels) {
            self.pixels = old.pixels.clone();
        }
        all.insert(id, self);
    }
}

/// En bild som ligger i en textur.
pub(super) struct Loaded {
    pub(super) texture: u32,
    size: [i32; 2],
    pixels: Arc<[u8]>,
}

impl Renderer {
    /// Bilderna som läggs överst från nästa `draw`, i skärmens punkter. Bildens
    /// färger, zoom och vridning rör dem inte.
    pub fn set_overlays(&mut self, overlays: Arc<Overlays>) {
        self.overlays = overlays;
    }

    /// Så många gånger har en bild skickats till kortet. För den som mäter.
    pub fn overlay_uploads(&self) -> usize {
        self.overlay_uploads
    }

    /// Lägger bilderna överst på hela ytan.
    pub(super) unsafe fn cover(&mut self, height: i32, turned: bool) {
        let all = self.overlays.clone();
        // SAFETY: sammanhanget är aktivt.
        unsafe {
            let gl = &self.gl;
            self.on_card.retain(|id, old| {
                let keep = all.contains_key(id);
                if !keep {
                    (gl.delete_textures)(1, &old.texture);
                }
                keep
            });
            if all.is_empty() {
                return;
            }
            (gl.active_texture)(0x84c0);
            (gl.bind_array)(self.array);
            for (id, overlay) in all.iter() {
                self.load(*id, overlay);
                let ([x, y], [w, h]) = (overlay.at, overlay.size);
                let y = if turned { height.saturating_sub(y).saturating_sub(h) } else { y };
                self.lay(self.on_card[id].texture, [x, y, w, h], turned, true);
            }
        }
    }

    unsafe fn load(&mut self, id: i32, overlay: &Overlay) {
        let old = self.on_card.get(&id);
        if old.is_some_and(|old| old.size == overlay.size && Arc::ptr_eq(&old.pixels, &overlay.pixels)) {
            return;
        }
        let ([w, h], data) = (overlay.size, overlay.pixels.as_ptr().cast());
        let mut texture = old.map_or(0, |old| old.texture);
        let same = old.is_some_and(|old| old.size == overlay.size);
        let gl = &self.gl;
        // SAFETY: raderna ligger tätt, och `Overlay::new` har räknat dem.
        unsafe {
            (gl.bind_buffer)(UNPACK, 0);
            for (what, value) in [(0x0cf5, 4), (0x0cf2, 0), (0x0cf3, 0), (0x0cf4, 0)] {
                (gl.pixel_store)(what, value);
            }
            if texture == 0 {
                (gl.gen_textures)(1, &mut texture);
            }
            (gl.bind_texture)(TEXTURE, texture);
            // OpenGL ES tar inte emot blått först, så ritprogrammet byter plats på färgerna.
            if same {
                (gl.tex_sub_image)(TEXTURE, 0, 0, 0, w, h, 0x1908, BYTE, data);
            } else {
                (gl.tex_image)(TEXTURE, 0, 0x8058, w, h, 0, 0x1908, BYTE, data);
                for (what, value) in [(0x2800, NEAREST), (0x2801, NEAREST), (0x2802, CLAMP), (0x2803, CLAMP)] {
                    (gl.tex_parameter)(TEXTURE, what, value);
                }
            }
        }
        self.overlay_uploads += 1;
        self.on_card.insert(id, Loaded { texture, size: overlay.size, pixels: overlay.pixels.clone() });
    }
}
