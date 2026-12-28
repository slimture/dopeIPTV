//! Ytor som lämnas ut som DMA-BUF:ar, på låtsas. Minnet är vanliga filer i minnet (memfd), som
//! Mesas llvmpipe tar in genom samma EGL-anrop som en DMA-BUF: den läser båda med mmap. Här
//! låtsas vi bara vilket kort EGL ritar på, och när kortet är klart. Resten är riktiga Mesa.
use super::strom::Decoded;
use super::ytor::{Fail, World};
use dopeplayer::video::Card;
use dopeplayer::video::card::Fault;
use dopeplayer::video::card::loan::Lend;
use dopeplayer::video::card::surfaces::{Visible, Needs};
use dopeplayer::video::vaapi::share::{Descriptor, FORMATS, Frame, INVALID, Key, Layer, Object, Surface, hinder};
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::ffi::{CStr, c_char, c_int, c_void};
use std::fs::File;
use std::os::fd::{AsRawFd, FromRawFd, IntoRawFd};
use std::os::unix::fs::{FileExt, MetadataExt};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex, Weak};

unsafe extern "C" {
    fn memfd_create(name: *const c_char, flags: u32) -> c_int;
}

/// Kortet som avkodar.
pub const NODE: &CStr = c"/dev/dri/prov-kort";

/// Hur ytorna lämnas ut.
#[derive(Debug, Clone, Copy)]
pub struct Way {
    /// Ljusstyrkan och färgerna i var sitt minne, eller i samma.
    pub apart: bool,
    /// Drivrutinen säger inte hur minnet ligger.
    pub silent: bool,
    /// Den lämnar något som vi inte känner igen.
    pub odd: bool,
    /// Som på ett riktigt kort: rutor i stället för rader, och uppgifter om packningen för sig.
    pub tiled: bool,
}

/// En påhittad modifierare, med olika tal i båda halvorna.
const TILED: u64 = 0x0100_0000_dead_0004;
const PACKING: (i32, i32) = (512, 128);

/// Minnet bakom ytorna i en session.
pub struct Yard {
    way: Way,
    pitch: usize,
    needs: Needs,
    files: Vec<Vec<File>>,
    /// Bilderna som är utlämnade, så länge någon har dem.
    shown: Mutex<Vec<Option<Weak<dyn Card>>>>,
}

/// Så många filer till våra ytor har programmet öppna.
pub fn open_files() -> usize {
    let all = std::fs::read_dir("/proc/self/fd").unwrap();
    all.filter_map(|f| std::fs::read_link(f.ok()?.path()).ok()).filter(|to| to.to_string_lossy().contains("dope-yta")).count()
}

/// Platsen där det första planet börjar, så att noll inte duger av en slump.
const START: usize = 4096;

impl Yard {
    pub fn new(needs: &Needs, way: Way, gap: usize) -> Self {
        let (width, height) = needs.room();
        let pitch = (width as usize * if needs.depth > 8 { 2 } else { 1 } + gap).next_multiple_of(256);
        let luma = START + pitch * height as usize;
        let sizes = if way.apart { vec![luma, START + pitch * height as usize / 2] } else { vec![luma + pitch * height as usize / 2] };
        let file = |size: &usize| {
            // SAFETY: ett namn med avslutande nolla, och filen är vår. 1 är MFD_CLOEXEC.
            let file = unsafe { File::from_raw_fd(memfd_create(c"dope-yta".as_ptr(), 1)) };
            file.set_len(*size as u64).unwrap();
            file
        };
        Self { way, pitch, needs: *needs, files: (0..needs.surfaces).map(|_| sizes.iter().map(file).collect()).collect(), shown: Mutex::new((0..needs.surfaces).map(|_| None).collect()) }
    }

    /// Ytan får en ny bild, och tills den är klar är det skräp på den.
    pub fn begin(&self, surface: usize) -> Result<(), String> {
        if self.shown.lock().unwrap()[surface].as_ref().is_some_and(|card| card.strong_count() > 0) {
            return Err("ytan fick en ny bild medan den gamla var utlånad".into());
        }
        for file in &self.files[surface] {
            let about = file.metadata().unwrap();
            if READING.lock().unwrap().iter().any(|&one| one == about.ino()) {
                return Err("ytan fick en ny bild medan OpenGL läste den gamla".into());
            }
            file.write_all_at(&vec![0x5a; about.len() as usize], 0).unwrap();
        }
        Ok(())
    }

    fn write(&self, surface: usize, picture: &Decoded) -> [(usize, usize); 2] {
        let luma = (0, START);
        let chroma = if self.way.apart { (1, START) } else { (0, START + self.pitch * self.needs.room().1 as usize) };
        let row = picture.width * if self.needs.depth > 8 { 2 } else { 1 };
        for ((file, at), data) in [luma, chroma].into_iter().zip([&picture.luma, &picture.chroma]) {
            for (y, line) in data.chunks(row).enumerate() {
                self.files[surface][file].write_all_at(line, (at + y * self.pitch) as u64).unwrap();
            }
        }
        [luma, chroma]
    }

    /// Det som `vaExportSurfaceHandle` ger, och hela vägen därifrån till bilden.
    pub fn lend(self: &Arc<Self>, world: &World, surface: usize, picture: &Decoded, (_, _, width, height): Visible) -> Result<Lend, Fault> {
        if world.fails(Fail::Export, world.exports.fetch_add(1, Ordering::Relaxed)).is_err() {
            return Ok(Lend::Not("drivrutinen lämnar inte ut ytan"));
        }
        let deep = self.needs.depth > 8;
        let places = self.write(surface, picture);
        let (w, h) = self.needs.room();
        let mut d = Descriptor { fourcc: 0, width: w, height: h, num_objects: self.files[surface].len() as u32, num_layers: 2, ..Default::default() };
        let modifier = if self.way.tiled { TILED } else if self.way.silent { INVALID } else { 0 };
        for (object, file) in d.objects.iter_mut().zip(&self.files[surface]) {
            let size = file.metadata().unwrap().len() as u32;
            *object = Object { fd: file.try_clone().unwrap().into_raw_fd(), size, modifier };
        }
        for (n, (file, at)) in places.into_iter().enumerate() {
            let format = FORMATS[usize::from(deep)][if self.way.odd { 1 - n } else { n }];
            d.layers[n] = Layer { format, num_planes: 1, object: [file as u32, 0, 0, 0], offset: [at as u32, 0, 0, 0], pitch: [self.pitch as u32, 0, 0, 0] };
            if self.way.tiled {
                let layer = &mut d.layers[n];
                (layer.num_planes, layer.object[1], layer.offset[1], layer.pitch[1]) = (2, layer.object[0], PACKING.0 as u32, PACKING.1 as u32);
            }
        }
        // SAFETY: filerna öppnades nyss för den som tar emot dem.
        Ok(match unsafe { Frame::take(&d, (width, height), deep) } {
            Err(why) => Lend::Not(why),
            Ok(frame) => {
                let yard = self.clone();
                Lend::Ready(Box::new(move |loan| {
                    let card: Arc<dyn Card> = Arc::new(Surface::new(frame, loan));
                    yard.shown.lock().unwrap()[surface] = Some(Arc::downgrade(&card));
                    card
                }))
            }
        })
    }

    pub fn hinder(&self, visible: Visible) -> Option<&'static str> {
        hinder(&Key::new(NODE.to_str().unwrap()), self.needs.depth > 8, visible)
    }
}

/// Minnen som OpenGL läser ur just nu, en gång för varje bild.
static READING: Mutex<Vec<u64>> = Mutex::new(Vec::new());

/// Vad som fattas eller går fel när OpenGL ska ta emot ytan.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refuse {
    Nothing,
    /// Som med GLX: inget är i gång i EGL.
    Glx,
    NoExtension,
    OtherCard,
    NoCard,
    /// Bara det äldre sättet att göra en textur av bilden.
    OldWay,
    /// Första eller andra planet går inte att öppna.
    Luma,
    Chroma,
    /// Bilden öppnas, men blir ingen textur.
    Texture,
}

type Get = Box<dyn Fn(&CStr) -> *const c_void>;

#[derive(Default)]
struct Here {
    get: Option<Get>,
    /// Vad varje stängsel väntar på, och hur många gånger det har frågats.
    fences: HashMap<usize, (Vec<u64>, usize)>,
    current: Vec<u64>,
    created: usize,
    imported: usize,
    /// Texturer som håller i en yta.
    textures: Vec<u32>,
}

thread_local! {
    static HERE: RefCell<Here> = RefCell::default();
    static REFUSE: Cell<Refuse> = const { Cell::new(Refuse::Nothing) };
    static ERROR: Cell<u32> = const { Cell::new(0) };
}

/// Så många plan har OpenGL tagit in.
pub fn imported() -> usize {
    HERE.with_borrow(|h| h.imported)
}

pub fn refuse(what: Refuse) {
    REFUSE.set(what);
}

macro_rules! real {
    ($name:literal, $out:ty, $($arg:expr => $kind:ty),*) => {{
        let at = HERE.with_borrow(|h| h.get.as_ref().unwrap()($name));
        // SAFETY: Mesas egen funktion, med rätt typer.
        unsafe { std::mem::transmute::<*const c_void, unsafe extern "C" fn($($kind),*) -> $out>(at)($($arg),*) }
    }};
}

const DEVICE: usize = 0x77;

extern "C" fn display() -> *mut c_void {
    if REFUSE.get() == Refuse::Glx { std::ptr::null_mut() } else { real!(c"eglGetCurrentDisplay", *mut c_void,) }
}

extern "C" fn query(display: *mut c_void, what: i32) -> *const c_char {
    if REFUSE.get() == Refuse::NoExtension && !display.is_null() {
        return c"EGL_KHR_image_base EGL_EXT_image_dma_buf_import".as_ptr();
    }
    real!(c"eglQueryString", *const c_char, display => *mut c_void, what => i32)
}

extern "C" fn attribute(_: *mut c_void, what: i32, out: *mut isize) -> u32 {
    assert_eq!(what, 0x322c);
    // SAFETY: den som frågar äger platsen.
    unsafe { *out = DEVICE as isize };
    1
}

extern "C" fn device_text(device: *mut c_void, what: i32) -> *const c_char {
    assert_eq!(device as usize, DEVICE);
    match (what, REFUSE.get()) {
        (0x3055, Refuse::NoCard) => c"EGL_MESA_device_software".as_ptr(),
        (0x3055, _) => c"EGL_EXT_device_drm EGL_EXT_device_drm_render_node".as_ptr(),
        (0x3377, Refuse::OtherCard) => c"/dev/dri/prov-annat".as_ptr(),
        (0x3377, _) => NODE.as_ptr(),
        _ => panic!("frågar efter {what:#x}"),
    }
}

extern "C" fn create(display: *mut c_void, context: *mut c_void, target: u32, buffer: *mut c_void, list: *const i32) -> *mut c_void {
    assert!(context.is_null() && buffer.is_null() && target == 0x3270);
    // SAFETY: listan slutar med EGL_NONE.
    let pairs: HashMap<i32, i32> = (0..).map(|n| unsafe { (*list.add(2 * n), *list.add(2 * n)) }).take_while(|p| p.0 != 0x3038).enumerate()
        // SAFETY: som ovan, och efter varje namn står ett värde.
        .map(|(n, (name, _))| (name, unsafe { *list.add(2 * n + 1) })).collect();
    assert_eq!(pairs[&0x30d2], 1, "punkterna får försvinna när bilden öppnas");
    assert_eq!(pairs.contains_key(&0x3443), pairs.contains_key(&0x3444));
    let first = HERE.with_borrow_mut(|h| {
        h.created += 1;
        h.created % 2 == 1
    });
    if (REFUSE.get(), first) == (Refuse::Luma, true) || (REFUSE.get(), first) == (Refuse::Chroma, false) {
        // Nästa försök börjar om med det första planet.
        HERE.with_borrow_mut(|h| h.created = 0);
        abandon();
        return std::ptr::null_mut();
    }
    // SAFETY: filen är öppen under anropet och lämnas orörd.
    let file = std::mem::ManuallyDrop::new(unsafe { File::from_raw_fd(pairs[&0x3272]) });
    assert!(file.as_raw_fd() >= 0);
    let name = file.metadata().unwrap().ino();
    // Mesa får veta hur minnet ligger på riktigt, efter att vi har sett att allt kom fram.
    let mut own: Vec<i32> = pairs.iter().filter(|(name, _)| !(0x3275..=0x327a).contains(*name) && !(0x3443..=0x344a).contains(*name)).flat_map(|(a, b)| [*a, *b]).collect();
    if pairs.get(&0x3443).is_some_and(|&low| low != 0) {
        let halves = (TILED as i32, (TILED >> 32) as i32);
        assert_eq!([(0x3443, 0x3444), (0x3445, 0x3446)].map(|(low, high)| (pairs[&low], pairs[&high])), [halves; 2]);
        assert_eq!((pairs[&0x3275], pairs[&0x3276], pairs[&0x3277]), (pairs[&0x3272], PACKING.0, PACKING.1));
    } else {
        assert!(!pairs.contains_key(&0x3275) && !pairs.contains_key(&0x3445));
        assert!(pairs.get(&0x3443).is_none_or(|&low| (low, pairs[&0x3444]) == (0, 0)));
    }
    own.push(0x3038);
    let list = own.as_ptr();
    let image = real!(c"eglCreateImageKHR", *mut c_void, display => *mut c_void, context => *mut c_void, target => u32, buffer => *mut c_void, list => *const i32);
    assert!(!image.is_null(), "Mesa tar inte emot {pairs:x?}");
    READING.lock().unwrap().push(name);
    HERE.with_borrow_mut(|h| {
        h.current.push(name);
        h.imported += 1;
    });
    image
}

/// Bilden som var på väg in ritas aldrig.
fn abandon() {
    let current = HERE.with_borrow_mut(|h| std::mem::take(&mut h.current));
    done(&current);
}

fn done(names: &[u64]) {
    let mut reading = READING.lock().unwrap();
    for name in names {
        let at = reading.iter().position(|one| one == name).expect("ett minne som läses");
        reading.swap_remove(at);
    }
}

extern "C" fn storage(target: u32, image: *mut c_void, list: *const i32) {
    if REFUSE.get() == Refuse::Texture {
        return ERROR.set(0x502);
    }
    assert_ne!(REFUSE.get(), Refuse::OldWay);
    real!(c"glEGLImageTargetTexStorageEXT", (), target => u32, image => *mut c_void, list => *const i32);
    holds();
}

extern "C" fn plain(target: u32, image: *mut c_void) {
    if REFUSE.get() == Refuse::Texture {
        HERE.with_borrow_mut(|h| h.created = 0);
        abandon();
        return ERROR.set(0x502);
    }
    real!(c"glEGLImageTargetTexture2DOES", (), target => u32, image => *mut c_void);
    holds();
}

extern "C" fn get_error() -> u32 {
    let own = ERROR.take();
    if own != 0 { own } else { real!(c"glGetError", u32,) }
}

extern "C" fn get_string(what: u32, n: u32) -> *const c_char {
    let text = real!(c"glGetStringi", *const c_char, what => u32, n => u32);
    // SAFETY: OpenGL:s egen text.
    let new = !text.is_null() && unsafe { CStr::from_ptr(text) } == c"GL_EXT_EGL_image_storage";
    if new && REFUSE.get() == Refuse::OldWay { c"GL_EXT_borttaget".as_ptr() } else { text }
}

/// Så många gånger får någon fråga innan kortet är klart.
const READY: usize = 3;

extern "C" fn fence(_: u32, _: u32) -> *mut c_void {
    HERE.with_borrow_mut(|h| {
        let name = (1..).find(|n| !h.fences.contains_key(n)).unwrap();
        let current = std::mem::take(&mut h.current);
        h.fences.insert(name, (current, 0));
        name as *mut c_void
    })
}

extern "C" fn finish() {
    real!(c"glFinish", (),);
    HERE.with_borrow_mut(|h| h.fences.values_mut().for_each(|f| f.1 = READY));
}

extern "C" fn client_wait(fence: *mut c_void, _: u32, _: u64) -> u32 {
    HERE.with_borrow_mut(|h| {
        let (_, asked) = h.fences.get_mut(&(fence as usize)).expect("ett stängsel");
        *asked += 1;
        if *asked < READY { 0x911b } else { 0x911c }
    })
}

/// Släpps det innan kortet är klart läses minnet för alltid, och det märks när någon skriver.
extern "C" fn delete_fence(fence: *mut c_void) {
    let (names, asked) = HERE.with_borrow_mut(|h| h.fences.remove(&(fence as usize)).expect("ett stängsel"));
    if asked >= READY {
        done(&names);
    }
}

/// OpenGL och EGL på låtsaskortet, ovanpå `get`.
pub fn over(get: Get) -> impl Fn(&CStr) -> *const c_void {
    HERE.set(Here { get: Some(get), ..Here::default() });
    READING.lock().unwrap().clear();
    |name| match name.to_bytes() {
        b"eglGetCurrentDisplay" => display as *const c_void,
        b"eglQueryString" => query as *const c_void,
        b"eglQueryDisplayAttribEXT" => attribute as *const c_void,
        b"eglQueryDeviceStringEXT" => device_text as *const c_void,
        b"eglCreateImageKHR" => create as *const c_void,
        b"glEGLImageTargetTexStorageEXT" => storage as *const c_void,
        b"glEGLImageTargetTexture2DOES" => plain as *const c_void,
        b"glDeleteTextures" => delete_textures as *const c_void,
        b"glGetError" => get_error as *const c_void,
        b"glGetStringi" => get_string as *const c_void,
        b"glFinish" => finish as *const c_void,
        b"glFenceSync" => fence as *const c_void,
        b"glClientWaitSync" => client_wait as *const c_void,
        b"glDeleteSync" => delete_fence as *const c_void,
        _ => HERE.with_borrow(|h| h.get.as_ref().unwrap()(name)),
    }
}

/// Texturen som är vald håller i ytan tills den släpps.
fn holds() {
    let mut texture = 0;
    real!(c"glGetIntegerv", (), 0x8069 => u32, &mut texture => *mut i32);
    HERE.with_borrow_mut(|h| h.textures.push(texture as u32));
}

extern "C" fn delete_textures(count: i32, names: *const u32) {
    // SAFETY: den som anropar har så många namn.
    let gone = unsafe { std::slice::from_raw_parts(names, count as usize) };
    HERE.with_borrow_mut(|h| h.textures.retain(|one| !gone.contains(one)));
    real!(c"glDeleteTextures", (), count => i32, names => *const u32);
}

/// Så många texturer håller i en yta.
pub fn held() -> usize {
    HERE.with_borrow(|h| h.textures.len())
}

/// Läser OpenGL fortfarande ur något minne?
pub fn still_read() -> usize {
    READING.lock().unwrap().len()
}
