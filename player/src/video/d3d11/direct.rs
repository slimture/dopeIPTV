//! Bilder från Direct3D 11 som OpenGL ritar direkt ur kortets minne.
//!
//! Avkodarens ytor är NV12 eller P010 och går inte att lämna ut. Kortet delar därför upp
//! den synliga delen i två vanliga texturer, en för ljusstyrkan och en för färgerna
//! (`system.rs`), och OpenGL kopierar dem till sina egna (src/gl/dx.rs). Texturerna används
//! om och om igen. Här finns inga anrop till Windows, så allt går att prova på alla system.
use std::any::Any;
use std::collections::VecDeque;
use std::ffi::c_void;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};

use crate::video::card::pixels::{black, planes};
use crate::video::card::surfaces::{Needs, Res, Shown, Visible, lock};
use crate::video::gpu::{OWN, most};
use crate::video::{Card, Memory, Pixels, View};

/// Kortets nummer i Windows, som både Direct3D och OpenGL känner det.
pub type Luid = [u8; 8];

/// Hur OpenGL når texturerna. De görs olika.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Way {
    /// WGL_NV_DX_interop2: drivrutinen får texturen själv och sköter turordningen.
    Interop,
    /// GL_EXT_memory_object_win32: ett handtag till minnet, och ett lås i själva texturen.
    Mutex,
}

/// De som ritar just nu: på vilket kort, om de vet det, och hur de når texturerna.
static VIEWERS: Mutex<Vec<(Option<Luid>, Way)>> = Mutex::new(Vec::new());

/// Någon som kan rita direkt, så länge den här finns.
pub struct Viewer((Option<Luid>, Way));

impl Viewer {
    pub fn new(luid: Option<Luid>, way: Way) -> Self {
        lock(&VIEWERS).push((luid, way));
        Self((luid, way))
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

/// Varför den som ritar inte kunde ta emot, senast det hände.
static REFUSED: Mutex<Option<&str>> = Mutex::new(None);

pub fn refuse(why: &'static str) {
    *lock(&REFUSED) = Some(why);
}

/// Hur bilderna från kortet ska lämnas ut just nu, eller varför de inte kan ritas därifrån.
fn way(luid: Luid) -> Result<Way, &'static str> {
    let viewers = lock(&VIEWERS);
    // Den som inte vet sitt kort får prova: går det inte säger den ifrån vid första bilden.
    match viewers.iter().find(|(own, _)| own.is_none_or(|own| own == luid)) {
        Some(&(_, way)) => Ok(way),
        None if viewers.is_empty() => Err(lock(&REFUSED).unwrap_or("OpenGL har inte börjat rita")),
        None => Err("OpenGL ritar på ett annat kort"),
    }
}

/// De två texturerna i en bild, så som systemet har dem.
pub trait Sheets: Any + Send + Sync {
    /// Kortet, som ID3D11Device.
    fn device(&self) -> *mut c_void;
    /// Håller kortet öppet.
    fn keep(&self) -> Arc<dyn Any + Send + Sync>;
    /// Ljusstyrkan eller färgerna, som ID3D11Texture2D.
    fn texture(&self, sheet: usize) -> *mut c_void;
    /// Handtaget till minnet, för `Way::Mutex`. Det ska inte stängas.
    fn handle(&self, sheet: usize) -> *mut c_void;
    /// Är kortet klart med det som skrevs sist?
    fn ready(&self) -> Res<bool>;
    /// Hämtar båda till datorns minne: byte, och avståndet mellan raderna.
    fn read(&self, sheet: usize, take: &mut dyn FnMut(&[u8], usize)) -> Res<()>;
}

/// En bild som går att lämna ut. Bara den som har den i en `Surface` rör innehållet.
pub struct Image {
    /// Skiljer den från alla andra, också de som är borta.
    pub id: u64,
    pub way: Way,
    /// Den synliga bildens mått.
    pub size: (u32, u32),
    pub deep: bool,
    pub sheets: Arc<dyn Sheets>,
    /// OpenGL och den som läser punkterna får inte ha texturerna samtidigt.
    busy: Mutex<()>,
}

impl Image {
    /// Texturerna är ens egna så länge svaret finns kvar.
    pub fn hold(&self) -> MutexGuard<'_, ()> {
        lock(&self.busy)
    }
}

#[derive(Default)]
struct Shelf {
    made_for: Option<((u32, u32), Way)>,
    free: VecDeque<Arc<Image>>,
    made: usize,
    /// Kortet hade inte plats för fler.
    full: bool,
}

/// Bilderna i en ström, och de som ingen har just nu.
#[derive(Default)]
pub struct Pool(Arc<Mutex<Shelf>>);

impl Pool {
    /// En ledig bild för den synliga delen, eller varför den får gå genom minnet. `make`
    /// gör texturerna till en ny.
    pub fn take(&self, luid: Luid, needs: &Needs, visible: Visible, make: impl FnOnce(Way) -> Res<Arc<dyn Sheets>>) -> Result<Arc<Surface>, &'static str> {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        const FULL: &str = "minnet på kortet räckte inte till en bild";
        let way = way(luid)?;
        let (x, y, width, height) = visible;
        if [x, y, width, height].iter().any(|v| v % 2 != 0) || width == 0 || height == 0 || x + width > needs.width || y + height > needs.height {
            return Err("den har udda mått");
        }
        let (size, deep) = ((width, height), needs.depth > 8);
        let mut shelf = lock(&self.0);
        if shelf.made_for != Some((size, way)) {
            // De andra försvinner när de kommer tillbaka.
            *shelf = Shelf { made_for: Some((size, way)), ..Shelf::default() };
        }
        let image = match shelf.free.pop_front() {
            Some(image) => image,
            None if shelf.full || shelf.made >= most(width, height, deep) => return Err(FULL),
            None => {
                let Ok(sheets) = make(way) else {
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

/// En bild som ligger på kortet. Den går att rita därifrån, och hämtas till datorns minne
/// om någon vill läsa den.
pub struct Surface {
    shelf: Arc<Mutex<Shelf>>,
    pub image: Arc<Image>,
    /// Var i den kodade bilden den börjar.
    pub at: (u32, u32),
    /// Den kodade bildens mått.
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
    /// Hela den kodade bilden, med den synliga delen på sin plats. Resten är svart.
    fn load(&self) -> Res<Pixels> {
        let (width, height) = self.coded;
        let size = if self.image.deep { 2 } else { 1 };
        let row = width * size;
        // Svart är 16 och 128, och tio bitar ligger överst i sexton.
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
        Ok(planes(&data[0], &data[1], row, width, height, self.image.deep))
    }
}

impl Memory for Surface {
    fn plane(&self, index: usize) -> View<'_> {
        // Är kortet borta är bilden det också.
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
