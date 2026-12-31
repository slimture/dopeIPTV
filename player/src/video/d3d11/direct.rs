//! Pictures from Direct3D 11 that OpenGL draws directly from the GPU's memory.
//!
//! The decoder's surfaces are NV12 or P010 and cannot be handed out. The GPU therefore splits
//! the visible part into two ordinary textures, one for luma and one for chroma
//! (`system.rs`), and OpenGL copies them to its own (src/gl/dx.rs). The textures are used
//! over and over again. There are no calls to Windows here, so everything can be tested on all systems.
use std::any::Any;
use std::collections::VecDeque;
use std::ffi::c_void;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};

use crate::video::card::pixels::{Shelves, black};
use crate::video::card::surfaces::{Needs, Res, Shown, Visible, lock};
use crate::video::gpu::{OWN, most};
use crate::video::{Card, Memory, Pixels, View};

/// The number of the GPU in Windows, as both Direct3D and OpenGL know it.
pub type Luid = [u8; 8];

/// How OpenGL reaches the textures. They are made differently.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Way {
    /// WGL_NV_DX_interop2: the driver gets the texture itself and handles the turn-taking.
    Interop,
    /// GL_EXT_memory_object_win32: a handle to the memory, and a lock in the texture itself.
    Mutex,
}

/// Someone drawing: on which GPU, if they know it, how they reach the textures, and what the log should
/// say about it when it is out of the ordinary.
type Drawing = (Option<Luid>, Way, Option<&'static str>);

static VIEWERS: Mutex<Vec<Drawing>> = Mutex::new(Vec::new());

/// Someone who can draw directly, as long as this exists.
pub struct Viewer(Drawing);

impl Viewer {
    pub fn new(luid: Option<Luid>, way: Way, note: Option<&'static str>) -> Self {
        lock(&VIEWERS).push((luid, way, note));
        Self((luid, way, note))
    }
}

impl Drop for Viewer {
    fn drop(&mut self) {
        let mut viewers = lock(&VIEWERS);
        if let Some(at) = viewers.iter().position(|viewer| *viewer == self.0) {
            viewers.swap_remove(at);
        }
    }
}

/// Why the one drawing could not accept, the last time it happened.
static REFUSED: Mutex<Option<&str>> = Mutex::new(None);

pub fn refuse(why: &'static str) {
    *lock(&REFUSED) = Some(why);
}

/// No texture could be made for `Way::Mutex`.
static UNFIT: AtomicBool = AtomicBool::new(false);

/// Has that happened since the last time someone asked?
pub fn unfit() -> bool {
    UNFIT.swap(false, Ordering::Relaxed)
}

fn viewer(viewers: &[Drawing], luid: Luid) -> Option<&Drawing> {
    // The one that does not know its GPU gets to try: if it does not work it says so at the first picture.
    viewers.iter().find(|(own, ..)| own.is_none_or(|own| own == luid))
}

/// What the log should say about how the pictures are drawn, when it is out of the ordinary.
pub fn note(luid: Luid) -> Option<&'static str> {
    viewer(&lock(&VIEWERS), luid)?.2
}

/// How the pictures from the GPU are to be handed out right now, or why they cannot be drawn from there.
fn way(luid: Luid) -> Result<Way, &'static str> {
    let viewers = lock(&VIEWERS);
    match viewer(&viewers, luid) {
        Some(&(_, way, _)) => Ok(way),
        None if viewers.is_empty() => Err(lock(&REFUSED).unwrap_or("OpenGL has not started drawing")),
        None => Err("OpenGL draws on another GPU"),
    }
}

/// Is somebody drawing straight from that GPU?
#[cfg(all(test, windows))]
pub(crate) fn way_is_known(luid: Luid) -> bool {
    way(luid).is_ok()
}

/// The two textures of a picture, the way the system has them.
pub trait Sheets: Any + Send + Sync {
    /// The GPU, as ID3D11Device.
    fn device(&self) -> *mut c_void;
    /// Keeps the GPU open.
    fn keep(&self) -> Arc<dyn Any + Send + Sync>;
    /// Luma or chroma, as ID3D11Texture2D.
    fn texture(&self, sheet: usize) -> *mut c_void;
    /// The handle to the memory, for `Way::Mutex`. It must not be closed.
    fn handle(&self, sheet: usize) -> *mut c_void;
    /// Is the GPU done with what was written last?
    fn ready(&self) -> Res<bool>;
    /// Fetches both to system memory: bytes, and the distance between the rows.
    fn read(&self, sheet: usize, take: &mut dyn FnMut(&[u8], usize)) -> Res<()>;
}

/// A picture that can be handed out. Only the one that has it in a `Surface` touches the contents.
pub struct Image {
    /// Tells it apart from all others, also those that are gone.
    pub id: u64,
    pub way: Way,
    /// The dimensions of the visible picture.
    pub size: (u32, u32),
    pub deep: bool,
    pub sheets: Arc<dyn Sheets>,
    /// OpenGL and the one reading the pixels must not have the textures at the same time.
    busy: Mutex<()>,
}

impl Image {
    /// The textures are the caller's own as long as the returned value exists.
    pub fn hold(&self) -> MutexGuard<'_, ()> {
        lock(&self.busy)
    }
}

#[derive(Default)]
struct Shelf {
    made_for: Option<((u32, u32), Way)>,
    free: VecDeque<Arc<Image>>,
    made: usize,
    /// The GPU did not have room for more.
    full: bool,
}

/// The pictures in a stream, and those that nobody has right now.
#[derive(Default)]
pub struct Pool(Arc<Mutex<Shelf>>);

impl Pool {
    /// A free picture for the visible part, or why it has to go through memory. `make`
    /// makes the textures for a new one.
    pub fn take(&self, luid: Luid, needs: &Needs, visible: Visible, make: impl FnOnce(Way) -> Res<Arc<dyn Sheets>>) -> Result<Arc<Surface>, &'static str> {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        const FULL: &str = "the memory on the GPU was not enough for a picture";
        let way = way(luid)?;
        let (x, y, width, height) = visible;
        if [x, y, width, height].iter().any(|v| v % 2 != 0) || width == 0 || height == 0 || x + width > needs.width || y + height > needs.height {
            return Err("it has odd dimensions");
        }
        let (size, deep) = ((width, height), needs.depth > 8);
        let mut shelf = lock(&self.0);
        if shelf.made_for != Some((size, way)) {
            // The others disappear when they come back.
            *shelf = Shelf { made_for: Some((size, way)), ..Shelf::default() };
        }
        let image = match shelf.free.pop_front() {
            Some(image) => image,
            None if shelf.full || shelf.made >= most(width, height, deep) => return Err(FULL),
            None => {
                let Ok(sheets) = make(way) else {
                    if way == Way::Mutex && shelf.made == 0 {
                        UNFIT.store(true, Ordering::Relaxed);
                    }
                    shelf.full = true;
                    return Err(FULL);
                };
                shelf.made += 1;
                Arc::new(Image { id: NEXT.fetch_add(1, Ordering::Relaxed), way, size, deep, sheets, busy: Mutex::new(()) })
            }
        };
        Ok(Arc::new(Surface { shelf: self.0.clone(), image, at: (x, y), coded: (needs.width as usize, needs.height as usize), memory: OnceLock::new() }))
    }
}

/// A picture that is on the GPU. It can be drawn from there, and is fetched to system memory
/// if somebody wants to read it.
pub struct Surface {
    shelf: Arc<Mutex<Shelf>>,
    pub image: Arc<Image>,
    /// Where in the coded picture it starts.
    pub at: (u32, u32),
    /// The dimensions of the coded picture.
    coded: (usize, usize),
    memory: OnceLock<Pixels>,
}

impl Drop for Surface {
    fn drop(&mut self) {
        let mut shelf = lock(&self.shelf);
        if shelf.made_for == Some((self.image.size, self.image.way)) {
            shelf.free.push_back(self.image.clone());
        }
    }
}

impl Surface {
    /// The whole coded picture, with the visible part in its place. The rest is black.
    fn load(&self) -> Res<Pixels> {
        let (width, height) = self.coded;
        let size = if self.image.deep { 2 } else { 1 };
        let row = width * size;
        // Black is 16 and 128, and ten bits are at the top of sixteen.
        let fill = |value: u8, rows: usize| if size == 1 { vec![value; row * rows] } else { [0, value].repeat(width * rows) };
        let mut data = [fill(16, height), fill(128, height / 2)];
        let _held = self.image.hold();
        for (n, data) in data.iter_mut().enumerate() {
            let (x, y) = (self.at.0 as usize * size, self.at.1 as usize >> n);
            let (wide, rows) = (self.image.size.0 as usize * size, self.image.size.1 as usize >> n);
            self.image.sheets.read(n, &mut |bytes, pitch| {
                for (to, from) in data[y * row..].chunks_mut(row).zip(bytes.chunks(pitch.max(1))).take(rows) {
                    to[x..x + wide].copy_from_slice(&from[..wide]);
                }
            })?;
        }
        Ok(Shelves::default().planes(&data[0], &data[1], row, width, height, self.image.deep))
    }
}

impl Memory for Surface {
    fn plane(&self, index: usize) -> View<'_> {
        // If the GPU is gone, so is the picture.
        let pixels = self.memory.get_or_init(|| self.load().unwrap_or_else(|_| black(self.coded.0, self.coded.1, self.image.deep)));
        match pixels {
            Pixels::Memory { owner, .. } => owner.plane(index),
            Pixels::Card { owner, .. } => owner.plane(index),
        }
    }
}

impl Card for Surface {
    fn any(&self) -> &dyn Any {
        self
    }

    fn spare(&self) -> usize {
        most(self.image.size.0, self.image.size.1, self.image.deep).saturating_sub(OWN)
    }
}

impl Shown for Surface {
    fn ready(&self) -> Res<bool> {
        self.image.sheets.ready()
    }
}
