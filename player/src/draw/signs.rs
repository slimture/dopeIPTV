//! The program's own pictures on top of the video for Metal and Direct3D 11, as src/gl/overlays.rs has
//! them for OpenGL.
use super::values::Values;
use crate::gl::Overlays;
use std::collections::BTreeMap;
use std::sync::Arc;

/// A picture that is in a texture. The texture never changes, because the GPU may
/// still be reading it: new contents get a new one.
struct Loaded<T> {
    texture: T,
    size: [i32; 2],
    pixels: Arc<[u8]>,
}

pub(crate) struct Signs<T> {
    pub all: Arc<Overlays>,
    on_card: BTreeMap<i32, Loaded<T>>,
    pub uploads: usize,
}

impl<T> Default for Signs<T> {
    fn default() -> Self {
        Self { all: Arc::default(), on_card: BTreeMap::new(), uploads: 0 }
    }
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

impl<T> Signs<T> {
    /// What is to be drawn on top over the whole surface, the bottom one first: where, with what, and
    /// what the shader is to know. No side may be larger than `most`, and `make` makes a texture of
    /// tightly packed rows with blue first.
    pub(crate) fn ready<'a>(&'a mut self, most: i32, target: [usize; 2], wide: bool, mut make: impl FnMut(&[u8], [usize; 2]) -> Result<T, String>) -> Result<Vec<([i32; 4], &'a T, Values)>, String> {
        let all = self.all.clone();
        self.on_card.retain(|id, _| all.contains_key(id));
        for (id, overlay) in all.iter() {
            let ([w, h], pixels) = (overlay.size(), overlay.pixels());
            let same = |old: &Loaded<T>| old.size == [w, h] && Arc::ptr_eq(&old.pixels, pixels);
            if self.on_card.get(id).is_some_and(same) {
                continue;
            }
            self.on_card.remove(id);
            if w.max(h) > most {
                continue;
            }
            let texture = make(pixels, [w as usize, h as usize])?;
            self.uploads += 1;
            self.on_card.insert(*id, Loaded { texture, size: [w, h], pixels: pixels.clone() });
        }
        let one = |(id, loaded): (&i32, &'a Loaded<T>)| {
            let (area, [left, top]) = inside(all[id].at, loaded.size, target)?;
            Some((area, &loaded.texture, Values::part(loaded.size, [left, top, area[2], area[3]], wide)))
        };
        Ok(self.on_card.iter().filter_map(one).collect())
    }
}
