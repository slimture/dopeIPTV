//! Draws the decoder's own pictures, from src/video/d3d11/direct.rs, without them being copied. The decoder
//! has a GPU context of its own, so that neither has to wait for the other: the textures are opened here
//! too, and the lock in them says whose turn it is.
use super::Card;
use crate::video::d3d11::direct::{Image, Sheets, Surface, Viewer, Way, refuse, unfit};
use crate::video::d3d11::system::{Com, Guid, S_OK, TEXTURE2D, call, make, run};
use crate::video::{Picture, Pixels};
use std::ffi::c_void;
use std::sync::{Arc, MutexGuard, Weak};

const KEYED_MUTEX: Guid = Guid(0x9d8e1289, 0xd7b3, 0x465f, [0x81, 0x26, 0x25, 0x0e, 0x34, 0x9a, 0xf8, 0x5d]);
/// How many milliseconds we wait for the lock. It is free when the picture gets here.
const PATIENCE: u32 = 100;

/// A picture that is opened here.
struct Opened {
    id: u64,
    /// So that it can be closed when the stream has ended.
    image: Weak<Image>,
    /// The textures live in the decoder until they are closed here.
    _sheets: Arc<dyn Sheets>,
    views: [Com; 2],
    /// Empty if it is our own GPU context, and then there is nobody to take turns with.
    locks: Vec<Com>,
}

pub(super) struct Direct {
    /// As long as it exists, the decoder leaves its pictures on the GPU.
    viewer: Option<Viewer>,
    opened: Vec<Opened>,
}

/// The textures belong to us as long as this exists. The GPU has its own turn: what we have asked for by
/// then is drawn before the decoder writes in them again.
pub(super) struct Held<'a> {
    pub views: [*mut c_void; 2],
    locks: &'a [Com],
    _busy: MutexGuard<'a, ()>,
}

impl Drop for Held<'_> {
    fn drop(&mut self) {
        release(self.locks);
    }
}

fn release(locks: &[Com]) {
    for lock in locks {
        // SAFETY: IDXGIKeyedMutex::ReleaseSync on a lock that we hold.
        unsafe { call!(lock, 9, 0 => u64) };
    }
}

/// The surface from the decoder, if all of it is to be shown.
pub(super) fn surface(picture: &Picture) -> Option<&Surface> {
    let Pixels::Card { owner, at } = &picture.pixels else { return None };
    let surface = owner.any().downcast_ref::<Surface>()?;
    let (width, height) = surface.image.size;
    let same = (surface.at.0 as usize, surface.at.1 as usize) == *at && (width as usize, height as usize) == (picture.format.width, picture.format.height);
    (same && surface.image.way == Way::Mutex).then_some(surface)
}

impl Direct {
    pub(super) fn new(card: &Card) -> Self {
        Self { viewer: Some(Viewer::new(card.luid(), Way::Mutex, None)), opened: Vec::new() }
    }

    /// In its place while the real one is used.
    pub(super) fn none() -> Self {
        Self { viewer: None, opened: Vec::new() }
    }

    /// From now on everything goes through the computer's memory.
    fn stop(&mut self) {
        refuse("Direct3D did not accept the GPU's memory");
        self.viewer = None;
        self.opened.clear();
    }

    /// Closes what the streams have finished with.
    pub(super) fn sweep(&mut self) {
        self.opened.retain(|opened| opened.image.strong_count() > 0);
        if self.viewer.is_some() && unfit() {
            self.stop();
        }
    }

    /// Luma and chroma to draw from, or nothing when the picture has to go through memory.
    pub(super) fn hold<'a>(&'a mut self, card: &Card, surface: &'a Surface) -> Option<Held<'a>> {
        self.viewer.as_ref()?;
        let image = &surface.image;
        let at = match self.opened.iter().position(|opened| opened.id == image.id) {
            Some(at) => at,
            None => {
                let Some(opened) = open(card, image) else {
                    self.stop();
                    return None;
                };
                self.opened.push(opened);
                self.opened.len() - 1
            }
        };
        let busy = image.hold();
        let locks = &self.opened[at].locks;
        for (n, lock) in locks.iter().enumerate() {
            // SAFETY: IDXGIKeyedMutex::AcquireSync. Only S_OK means that we got it.
            if unsafe { call!(lock, 8, 0 => u64, PATIENCE => u32) } != S_OK {
                release(&locks[..n]);
                drop(busy);
                self.stop();
                return None;
            }
        }
        let opened = &self.opened[at];
        Some(Held { views: [opened.views[0].0, opened.views[1].0], locks: &opened.locks, _busy: busy })
    }
}

fn open(card: &Card, image: &Arc<Image>) -> Option<Opened> {
    let sheets = &image.sheets;
    let (mut views, mut locks) = (Vec::new(), Vec::new());
    for n in 0..2 {
        let handle = sheets.handle(n);
        if handle.is_null() {
            // A texture can only be used where it was made.
            if sheets.device() != card.device.0 {
                return None;
            }
            // SAFETY: the texture lives as long as `sheets`.
            views.push(unsafe { card.view(sheets.texture(n)) }.ok()?);
            continue;
        }
        // SAFETY: ID3D11Device::OpenSharedResource, with a handle that is alive.
        unsafe {
            let texture = make!(&card.device, 28, handle => *mut c_void, &TEXTURE2D => *const Guid).ok()?;
            locks.push(texture.query(&KEYED_MUTEX)?);
            // The view keeps the texture.
            views.push(card.view(texture.0).ok()?);
        }
    }
    let [light, tint] = [views.remove(0), views.remove(0)];
    Some(Opened { id: image.id, image: Arc::downgrade(image), _sheets: sheets.clone(), views: [light, tint], locks })
}

/// Lets go of the textures in the drawing program, before somebody else gets them.
pub(super) fn unbind(card: &Card) {
    // SAFETY: PSSetShaderResources with nothing.
    unsafe { run!(&card.context, 8, 0 => u32, 3 => u32, [std::ptr::null_mut::<c_void>(); 3].as_ptr() => *const *mut c_void) };
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::direct3d::{Canvas, Contents, Renderer};
    use crate::draw::view::View;
    use crate::video::card::Codec;
    use crate::video::card::surfaces::{Needs, Res};
    use crate::video::d3d11::direct::{Pool, way_is_known};
    use crate::video::d3d11::system::TextureDesc;
    use crate::video::{Kind, Plane, VideoFormat};
    use std::any::Any;

    const KEYED: u32 = 0x100;
    const SHARED: Guid = Guid(0x035f3ab4, 0x482e, 0x4e50, [0xb4, 0x1f, 0x8a, 0x7f, 0x8b, 0xd8, 0x96, 0x0b]);

    /// The decoder's two textures, with known contents.
    struct Fake {
        card: Card,
        textures: [Com; 2],
        handles: [usize; 2],
        planes: [Vec<u8>; 2],
        rows: [usize; 2],
    }

    impl Sheets for Fake {
        fn device(&self) -> *mut c_void {
            self.card.device.0
        }
        fn keep(&self) -> Arc<dyn Any + Send + Sync> {
            Arc::new(())
        }
        fn texture(&self, sheet: usize) -> *mut c_void {
            self.textures[sheet].0
        }
        fn handle(&self, sheet: usize) -> *mut c_void {
            self.handles[sheet] as *mut c_void
        }
        fn ready(&self) -> Res<bool> {
            Ok(true)
        }
        fn read(&self, sheet: usize, take: &mut dyn FnMut(&[u8], usize)) -> Res<()> {
            take(&self.planes[sheet], self.rows[sheet]);
            Ok(())
        }
    }

    const SIZE: (usize, usize) = (160, 90);

    fn value(plane: usize, x: usize, y: usize, deep: bool) -> u16 {
        let value = match plane {
            0 => 16 + (x * 7919 + y * 104_729) % 220,
            1 => 40 + x * 2,
            _ => 60 + y * 3,
        };
        if deep { value as u16 * 4 + 1 } else { value as u16 }
    }

    /// Luma, and chroma in pairs, as the GPU has them: ten bits are at the top of sixteen.
    fn planes(deep: bool) -> [Vec<u8>; 2] {
        let mut out = [Vec::new(), Vec::new()];
        let mut put = |n: usize, v: u16| if deep { out[n].extend((v << 6).to_le_bytes()) } else { out[n].push(v as u8) };
        for y in 0..SIZE.1 {
            (0..SIZE.0).for_each(|x| put(0, value(0, x, y, deep)));
        }
        for y in 0..SIZE.1 / 2 {
            for x in 0..SIZE.0 / 2 {
                (1..3).for_each(|n| put(1, value(n, x, y, deep)));
            }
        }
        out
    }

    fn format(deep: bool) -> VideoFormat {
        let depth = if deep { (10, 10) } else { (8, 8) };
        VideoFormat { width: SIZE.0, height: SIZE.1, depth, ..VideoFormat::default() }
    }

    fn picture(pixels: Pixels, deep: bool) -> Arc<Picture> {
        Arc::new(Picture { format: format(deep), kind: Kind::I, pixels, pts: None, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None })
    }

    fn memory(deep: bool) -> Arc<Picture> {
        let plane = |n: usize| {
            let (w, h) = format(deep).plane(n);
            (w, (0..w * h).map(|at| value(n, at % w, at / w, deep)).collect::<Vec<u16>>())
        };
        let all = [0, 1, 2].map(plane);
        let pixels: Pixels = if deep {
            all.map(|(stride, data)| Plane { data, stride }).into()
        } else {
            all.map(|(stride, data)| Plane { data: data.into_iter().map(|v| v as u8).collect(), stride }).into()
        };
        picture(pixels, deep)
    }

    /// The textures on that GPU context, shared with others or not.
    fn fake(card: &Card, deep: bool, shared: bool) -> Result<Fake, i32> {
        // SAFETY: AddRef, for shares of our own.
        let again = |com: &Com| unsafe {
            com.method::<unsafe extern "system" fn(*mut c_void) -> u32>(1)(com.0);
            Com(com.0)
        };
        let (planes, rows) = (planes(deep), [SIZE.0 * if deep { 2 } else { 1 }; 2]);
        let make = |n: usize| {
            let format = if deep { [56, 35] } else { [61, 49] }[n];
            let misc = if shared { KEYED } else { 0 };
            let desc = TextureDesc { width: SIZE.0 as u32 >> n, height: SIZE.1 as u32 >> n, mips: 1, array: 1, format, samples: [1, 0], usage: 0, bind: 0x28, cpu: 0, misc };
            let texture = card.texture(&desc, Some(&Contents { data: planes[n].as_ptr().cast(), row: rows[n] as u32, slice: 0 }))?;
            let mut handle = std::ptr::null_mut();
            if shared {
                let resource = texture.query(&SHARED).ok_or(-1)?;
                // SAFETY: GetSharedHandle.
                let code = unsafe { call!(&resource, 8, &mut handle => *mut *mut c_void) };
                if code < 0 {
                    return Err(code);
                }
            }
            Ok((texture, handle as usize))
        };
        let [(light, a), (tint, b)] = [make(0)?, make(1)?];
        Ok(Fake { card: Card { device: again(&card.device), context: again(&card.context) }, textures: [light, tint], handles: [a, b], planes, rows })
    }

    /// The same picture from the GPU and from memory, in several sizes, and drawn more than once.
    #[test]
    fn kortets_bilder_ritas_som_minnets() {
        let mut renderer = match Renderer::open() {
            Ok(renderer) => renderer,
            Err(why) => return println!("provas inte: {why}"),
        };
        // The decoder's, which draws nothing itself.
        let mut other = Renderer::open().unwrap();
        other.direct = Direct::none();
        let luid = renderer.card.luid().unwrap();
        assert!(way_is_known(luid));
        for (deep, kind) in [false, true].into_iter().flat_map(|deep| ["egna", "delade", "trasiga"].map(|kind| (deep, kind))) {
            let made = match kind {
                "delade" => fake(&other.card, deep, true),
                "trasiga" => fake(&other.card, deep, false).map(|fake| Fake { handles: [4, 4], ..fake }),
                _ => fake(&renderer.card, deep, false),
            };
            let made = match made {
                Ok(made) => made,
                Err(code) => {
                    println!("{kind}, tio bitar: {deep}, provas inte: {code:#010x}");
                    continue;
                }
            };
            let needs = Needs { codec: Codec::Hevc, depth: if deep { 10 } else { 8 }, width: SIZE.0 as u32, height: SIZE.1 as u32 + 6, surfaces: 4 };
            let pool = Pool::default();
            let surface = pool.take(luid, &needs, (0, 0, SIZE.0 as u32, SIZE.1 as u32), move |way| {
                assert_eq!(way, Way::Mutex);
                Ok(Arc::new(made))
            });
            let card = picture(Pixels::Card { owner: surface.unwrap(), at: (0, 0) }, deep);
            let memory = memory(deep);
            for (size, sharpness) in [((160, 90), 0.0), ((400, 225), 0.0), ((400, 225), 1.5), ((71, 40), 0.0)] {
                renderer.set_view(View { sharpness, ..View::default() }, 0);
                let canvas = Canvas::new(&renderer, size.0, size.1, false).unwrap();
                let right = canvas.draw(&mut renderer, false, Some(&memory), None).unwrap();
                assert!(!renderer.direct());
                for _ in 0..2 {
                    let seen = canvas.draw(&mut renderer, false, Some(&card), None).unwrap();
                    assert_eq!(renderer.direct(), kind != "trasiga", "{kind}");
                    let far = seen.iter().zip(&right).flat_map(|(a, b)| a.to_le_bytes().into_iter().zip(b.to_le_bytes())).map(|(a, b)| a.abs_diff(b)).max().unwrap();
                    assert!(far <= 1, "{kind}, tio bitar: {deep}, {size:?}: {far}");
                }
            }
            println!("{kind}, tio bitar: {deep}: rätt");
            if kind == "trasiga" {
                assert!(!way_is_known(luid), "avkodaren ska veta det");
                renderer.direct = Direct::new(&renderer.card);
            }
        }
        // Without a picture the GPU gets everything back.
        let canvas = Canvas::new(&renderer, 32, 32, false).unwrap();
        assert!(canvas.draw(&mut renderer, false, None, None).unwrap().iter().all(|p| p & 0xff_ffff == 0));
        assert!(renderer.direct.opened.is_empty());
    }
}
