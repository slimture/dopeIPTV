//! Anropen till libva, som laddas först när någon vill avkoda på kortet.
//! Konstanterna och måtten är ur libvas huvudfiler (MIT).
#![allow(clippy::upper_case_acronyms)]
use std::ffi::{CStr, c_char, c_int, c_uint, c_void};
use std::fs::File;
use std::os::fd::AsRawFd;
use std::ptr::null_mut;
use std::sync::{Arc, Mutex};

use super::params::Va;
use super::share::{Descriptor, Frame, Key, Surface, hinder};
use crate::video::card::loan::Lend;
use crate::video::card::surfaces::{self, Visible, Buffers, Mapped, Needs, Res, STAGES, System, lock};
use crate::video::card::{Codec, Fault};

type Display = *mut c_void;
type Status = c_int;

crate::library::library! {
    "VA-API" in &[c"libva.so.2"];
    fn vaInitialize(display: Display, major: *mut c_int, minor: *mut c_int) -> Status;
    fn vaTerminate(display: Display) -> Status;
    fn vaErrorStr(status: Status) -> *const c_char;
    fn vaQueryVendorString(display: Display) -> *const c_char;
    fn vaSetInfoCallback(display: Display, callback: *const c_void, context: *mut c_void) -> *const c_void;
    fn vaSetErrorCallback(display: Display, callback: *const c_void, context: *mut c_void) -> *const c_void;
    fn vaMaxNumEntrypoints(display: Display) -> c_int;
    fn vaQueryConfigEntrypoints(display: Display, profile: c_int, list: *mut c_int, count: *mut c_int) -> Status;
    fn vaGetConfigAttributes(display: Display, profile: c_int, entry: c_int, list: *mut Attribute, count: c_int) -> Status;
    fn vaCreateConfig(display: Display, profile: c_int, entry: c_int, list: *mut Attribute, count: c_int, config: *mut c_uint) -> Status;
    fn vaDestroyConfig(display: Display, config: c_uint) -> Status;
    fn vaCreateSurfaces(display: Display, format: c_uint, width: c_uint, height: c_uint, surfaces: *mut c_uint, count: c_uint, list: *mut SurfaceAttribute, attributes: c_uint) -> Status;
    fn vaDestroySurfaces(display: Display, surfaces: *mut c_uint, count: c_int) -> Status;
    fn vaCreateContext(display: Display, config: c_uint, width: c_int, height: c_int, flag: c_int, targets: *mut c_uint, count: c_int, context: *mut c_uint) -> Status;
    fn vaDestroyContext(display: Display, context: c_uint) -> Status;
    fn vaCreateBuffer(display: Display, context: c_uint, kind: c_int, size: c_uint, count: c_uint, data: *mut c_void, buffer: *mut c_uint) -> Status;
    fn vaDestroyBuffer(display: Display, buffer: c_uint) -> Status;
    fn vaMapBuffer(display: Display, buffer: c_uint, memory: *mut *mut c_void) -> Status;
    fn vaUnmapBuffer(display: Display, buffer: c_uint) -> Status;
    fn vaBeginPicture(display: Display, context: c_uint, target: c_uint) -> Status;
    fn vaRenderPicture(display: Display, context: c_uint, buffers: *mut c_uint, count: c_int) -> Status;
    fn vaEndPicture(display: Display, context: c_uint) -> Status;
    fn vaQuerySurfaceStatus(display: Display, target: c_uint, status: *mut c_int) -> Status;
    fn vaSyncSurface(display: Display, target: c_uint) -> Status;
    fn vaCreateImage(display: Display, format: *mut ImageFormat, width: c_int, height: c_int, image: *mut Image) -> Status;
    fn vaDeriveImage(display: Display, surface: c_uint, image: *mut Image) -> Status;
    fn vaDestroyImage(display: Display, image: c_uint) -> Status;
    fn vaGetImage(display: Display, surface: c_uint, x: c_int, y: c_int, width: c_uint, height: c_uint, image: c_uint) -> Status;
}

/// Vägen till kortet utan fönster.
mod drm {
    use std::ffi::{c_int, c_void};

    crate::library::library! {
        "VA-API för DRM" in &[c"libva-drm.so.2"];
        fn vaGetDisplayDRM(file: c_int) -> *mut c_void;
    }

    pub fn display(file: c_int) -> Result<*mut c_void, String> {
        load()?;
        // SAFETY: biblioteket är laddat, och filen är öppen.
        Ok(unsafe { vaGetDisplayDRM(file) })
    }
}

/// Att lämna ut en yta kom i libva 2.1 (2018). Utan den går bilderna genom minnet.
mod export {
    use super::{Display, Status};
    use std::ffi::{c_uint, c_void};

    crate::library::library! {
        "VA-API" in &[c"libva.so.2"];
        fn vaExportSurfaceHandle(display: Display, surface: c_uint, kind: u32, flags: u32, out: *mut c_void) -> Status;
    }

    /// VA_SURFACE_ATTRIB_MEM_TYPE_DRM_PRIME_2, och bara för att läsa, med ett lager för varje plan.
    const PRIME: u32 = 0x4000_0000;
    const READ_SEPARATE: u32 = 0x1 | 0x4;

    /// # Safety
    /// Ytan är från `display`, och den som anropar har tur.
    pub unsafe fn surface(display: Display, surface: c_uint) -> Option<super::Descriptor> {
        load().ok()?;
        let mut out = super::Descriptor::default();
        // SAFETY: enligt ovan, och `out` är strukturen som den sorten fyller i.
        let status = unsafe { vaExportSurfaceHandle(display, surface, PRIME, READ_SEPARATE, (&raw mut out).cast()) };
        (status == super::SUCCESS).then_some(out)
    }
}

/// VAConfigAttrib.
#[repr(C)]
struct Attribute {
    kind: c_int,
    value: u32,
}

/// VASurfaceAttrib, med ett heltal som värde.
#[repr(C)]
struct SurfaceAttribute {
    kind: c_int,
    flags: u32,
    value: c_int,
    pad: u32,
    /// Resten av värdet, som kan vara en pekare.
    number: u64,
}

/// VAImageFormat.
#[repr(C)]
#[derive(Clone, Copy)]
struct ImageFormat {
    fourcc: u32,
    byte_order: u32,
    bits: u32,
    /// Djupet, färgernas masker och det som är ledigt.
    rest: [u32; 9],
}

/// VAImage.
#[repr(C)]
#[derive(Clone, Copy)]
struct Image {
    id: u32,
    format: ImageFormat,
    buffer: u32,
    width: u16,
    height: u16,
    size: u32,
    planes: u32,
    pitches: [u32; 3],
    offsets: [u32; 3],
    /// Paletten och det som är ledigt.
    rest: [u32; 7],
}

const _: () = {
    use std::mem::offset_of;
    assert!(size_of::<Attribute>() == 8 && size_of::<SurfaceAttribute>() == 24 && offset_of!(SurfaceAttribute, number) == 16);
    assert!(size_of::<ImageFormat>() == 48 && size_of::<Image>() == 120 && offset_of!(Image, buffer) == 52);
    assert!(offset_of!(Image, size) == 60 && offset_of!(Image, pitches) == 68 && offset_of!(Image, offsets) == 80);
};

const SUCCESS: Status = 0;
/// VAEntrypointVLD: kortet läser strömmens bitar självt.
const DECODE: c_int = 1;
/// VAConfigAttribRTFormat, VAConfigAttribMaxPictureWidth och -Height.
const RT_FORMAT: c_int = 0;
const MAX_WIDTH: c_int = 18;
const MAX_HEIGHT: c_int = 19;
const NOT_SUPPORTED: u32 = 0x8000_0000;
/// VASurfaceRendering, medan kortet håller på.
const RENDERING: c_int = 1;
const NV12: u32 = u32::from_le_bytes(*b"NV12");
const P010: u32 = u32::from_le_bytes(*b"P010");

fn profile(codec: Codec, depth: u8) -> c_int {
    match (codec, depth) {
        (Codec::H264, _) => 7,
        (Codec::Hevc, 8) => 17,
        (Codec::Hevc, _) => 18,
        (Codec::Vp9, 8) => 19,
        (Codec::Vp9, _) => 21,
        (Codec::Av1, _) => 32,
    }
}

/// VA_RT_FORMAT_YUV420, med åtta eller tio bitar.
fn format(depth: u8) -> u32 {
    if depth > 8 { 0x100 } else { 1 }
}

/// Felet i klartext. Det som kan gå över ger programvaran bilden nu och kortet en ny chans.
fn check(what: &str, status: Status) -> Res<()> {
    if status == SUCCESS {
        return Ok(());
    }
    // SAFETY: biblioteket är laddat, och texten är fast.
    let why = unsafe { CStr::from_ptr(vaErrorStr(status)) }.to_string_lossy();
    let text = format!("{what}: {why} ({status:#x})");
    // Fel av de här sorterna beror på strömmen och blir likadana nästa gång.
    Err(if matches!(status, 0xa..=0xf | 0x12..=0x14 | 0x16) { Fault::Never(text) } else { Fault::Gone(text) })
}

/// Ett öppet kort. Alla anrop tar tur: gamla drivrutiner tål inte två trådar.
struct Shared {
    display: Display,
    turn: Mutex<()>,
    name: String,
    /// NVIDIA:s kort genom nvidia-vaapi-driver, som har egenheter (docs/grafikkort.md).
    nvidia: bool,
    key: Key,
    /// Stängs efter `vaTerminate`.
    _file: File,
}

// SAFETY: libvas handtag får användas från alla trådar, och `turn` ser till att det är en i taget.
unsafe impl Send for Shared {}
// SAFETY: samma.
unsafe impl Sync for Shared {}

impl Drop for Shared {
    fn drop(&mut self) {
        // SAFETY: ingen använder kortet längre.
        unsafe { vaTerminate(self.display) };
    }
}

impl Shared {
    fn open(path: &str) -> Res<Self> {
        let file = File::options().read(true).write(true).open(path).map_err(|e| format!("{path}: {e}"))?;
        let display = drm::display(file.as_raw_fd())?;
        if display.is_null() {
            return Err(format!("{path}: VA-API tar inte emot kortet").into());
        }
        let (mut major, mut minor) = (0, 0);
        // SAFETY: visningen är giltig. Biblioteket skriver annars i terminalen vad det gör.
        let (status, name) = unsafe {
            vaSetInfoCallback(display, std::ptr::null(), null_mut());
            vaSetErrorCallback(display, std::ptr::null(), null_mut());
            let status = vaInitialize(display, &mut major, &mut minor);
            let name = if status == SUCCESS { vaQueryVendorString(display) } else { std::ptr::null() };
            (status, if name.is_null() { "okänt kort".into() } else { CStr::from_ptr(name).to_string_lossy().into_owned() })
        };
        if status != SUCCESS {
            // SAFETY: också ett misslyckat försök ska lämnas tillbaka.
            unsafe { vaTerminate(display) };
        }
        // Utan drivrutin blir det inte bättre nästa gång.
        check("VA-API har ingen drivrutin för kortet", status).map_err(|fault| Fault::Never(fault.why().into()))?;
        Ok(Self { display, turn: Mutex::new(()), nvidia: name.contains("NVDEC"), name, key: Key::new(path), _file: file })
    }

    /// Kan kortet avkoda det här, och i den storleken?
    fn supports(&self, codec: Codec, depth: u8, size: Option<(u32, u32)>) -> bool {
        // Kantfiltret blir fel i den drivrutinen, också med FFmpeg.
        if self.nvidia && codec == Codec::Vp9 {
            return false;
        }
        let _turn = lock(&self.turn);
        let profile = profile(codec, depth);
        // SAFETY: listorna är så långa som biblioteket säger att de behöver vara.
        unsafe {
            let mut entries = vec![0; vaMaxNumEntrypoints(self.display).max(1) as usize];
            let mut count = 0;
            if vaQueryConfigEntrypoints(self.display, profile, entries.as_mut_ptr(), &mut count) != SUCCESS || !entries.iter().take(count as usize).any(|&e| e == DECODE) {
                return false;
            }
            let mut list = [RT_FORMAT, MAX_WIDTH, MAX_HEIGHT].map(|kind| Attribute { kind, value: NOT_SUPPORTED });
            if vaGetConfigAttributes(self.display, profile, DECODE, list.as_mut_ptr(), 3) != SUCCESS {
                return false;
            }
            let formats = list[0].value;
            let fits = |most: u32, own: u32| most == NOT_SUPPORTED || most == 0 || own <= most;
            formats != NOT_SUPPORTED && formats & format(depth) != 0 && size.is_none_or(|(w, h)| fits(list[1].value, w) && fits(list[2].value, h))
        }
    }
}

/// Det första kortet som klarar strömmens sort.
pub struct Device(Arc<Shared>);

impl Device {
    pub fn new(codec: Codec) -> Res<Self> {
        load().map_err(Fault::Missing)?;
        let mut why = Vec::new();
        for path in (128..136).map(|n| format!("/dev/dri/renderD{n}")).filter(|path| std::path::Path::new(path).exists()) {
            match Shared::open(&path) {
                Ok(shared) if shared.supports(codec, 8, None) => return Ok(Self(Arc::new(shared))),
                Ok(shared) => why.push(format!("{} avkodar inte {codec:?} genom VA-API", shared.name)),
                Err(fault) => why.push(fault.why().to_string()),
            }
        }
        Err(if why.is_empty() { Fault::Missing("VA-API hittar inget grafikkort".into()) } else { Fault::Never(why.join(", ")) })
    }
}

/// Kan någon rita direkt från kortet som avkodar `codec`?
pub fn reachable(codec: Codec) -> Result<(), String> {
    let device = Device::new(codec).map_err(|fault| fault.why().to_string())?;
    hinder(&device.0.key, false, (0, 0, 0, 0)).map_or(Ok(()), |why| Err(why.into()))
}

/// Det första kortets drivrutin, vad den än avkodar.
pub fn identity() -> Option<(String, String)> {
    load().ok()?;
    let name = (128..136).find_map(|n| Shared::open(&format!("/dev/dri/renderD{n}")).ok())?.name.clone();
    Some((name.clone(), name))
}

impl System for Device {
    type Session = Session;
    type Words = Va;

    fn name(&self) -> String {
        self.0.name.clone()
    }

    /// Texten är drivrutinens egen, och har versionen i sig.
    fn driver(&self) -> String {
        self.0.name.clone()
    }

    /// Avkodaren i NVIDIA:s kort har 32 bilder. Med fler ytor byter de plats, och då kan en
    /// referens försvinna.
    fn limit(&self) -> u32 {
        if self.0.nvidia { 32 } else { u32::MAX }
    }

    fn open(&self, needs: &Needs) -> Res<Session> {
        let shared = &self.0;
        if !shared.supports(needs.codec, needs.depth, Some((needs.width, needs.height))) {
            return Err(format!("{} avkodar inte {:?} med {} bitar i {}x{}", shared.name, needs.codec, needs.depth, needs.width, needs.height).into());
        }
        // Det som hinner skapas rivs också när resten går fel. Då är turen redan släppt.
        let mut parts = Parts { shared: shared.clone(), config: None, surfaces: Vec::new(), context: None };
        let _turn = lock(&shared.turn);
        let display = shared.display;
        // Ytorna är så stora som avkodaren, och drivrutinen lägger till det som kortet behöver.
        // NVIDIA:s letar efter färgerna där ytans rader tar slut, i en bild med avkodarens mått.
        let (width, height) = (needs.width, needs.height);
        // SAFETY: alla listor och platser för svar lever under anropen.
        unsafe {
            let mut wanted = Attribute { kind: RT_FORMAT, value: format(needs.depth) };
            let mut config = 0;
            check("kortet tar inte emot strömmen", vaCreateConfig(display, profile(needs.codec, needs.depth), DECODE, &mut wanted, 1, &mut config))?;
            parts.config = Some(config);
            // VASurfaceAttribPixelFormat, som går att välja (VA_SURFACE_ATTRIB_SETTABLE), och ett heltal.
            let mut kind = SurfaceAttribute { kind: 1, flags: 2, value: 1, pad: 0, number: if needs.depth > 8 { P010 } else { NV12 }.into() };
            let mut surfaces = vec![0; needs.surfaces as usize];
            let status = vaCreateSurfaces(display, format(needs.depth), width, height, surfaces.as_mut_ptr(), needs.surfaces, &mut kind, 1);
            check("ytorna går inte att skapa", status)?;
            parts.surfaces = surfaces;
            let mut context = 0;
            const PROGRESSIVE: c_int = 1;
            let status = vaCreateContext(display, config, needs.width as c_int, needs.height as c_int, PROGRESSIVE, parts.surfaces.as_mut_ptr(), needs.surfaces as c_int, &mut context);
            check("avkodaren startar inte", status)?;
            parts.context = Some(context);
        }
        Ok(Session { parts, needs: *needs, stages: Default::default(), image: Mutex::new(None), last: Mutex::new(None) })
    }
}

/// Det som ska rivas i ordning. Den som river ska inte ha tur.
struct Parts {
    shared: Arc<Shared>,
    config: Option<c_uint>,
    surfaces: Vec<c_uint>,
    context: Option<c_uint>,
}

impl Drop for Parts {
    fn drop(&mut self) {
        // Den som ritade den sista bilden kan riva medan kortet avkodar nästa ström.
        let _turn = lock(&self.shared.turn);
        let display = self.shared.display;
        // SAFETY: allt är skapat här och används inte mer.
        unsafe {
            if let Some(context) = self.context {
                vaDestroyContext(display, context);
            }
            if !self.surfaces.is_empty() {
                vaDestroySurfaces(display, self.surfaces.as_mut_ptr(), self.surfaces.len() as c_int);
            }
            if let Some(config) = self.config {
                vaDestroyConfig(display, config);
            }
        }
    }
}

pub struct Session {
    parts: Parts,
    needs: Needs,
    /// Ytan som ska läsas för varje plats.
    stages: [Mutex<Option<c_uint>>; STAGES],
    /// Bilden i vanligt minne, som ytorna läses genom. Skapas när den behövs.
    image: Mutex<Option<Image>>,
    /// Ytan som fick den senaste bilden, eller det senaste fältet.
    last: Mutex<Option<usize>>,
}

impl Drop for Session {
    fn drop(&mut self) {
        if let Some(image) = lock(&self.image).take() {
            let _turn = lock(&self.parts.shared.turn);
            // SAFETY: skapad här. Tråden som läste är slut.
            unsafe { vaDestroyImage(self.parts.shared.display, image.id) };
        }
    }
}

/// Buffertar till en bild, som rivs när kortet har fått dem.
struct Filled<'a> {
    display: Display,
    context: c_uint,
    list: &'a mut Vec<c_uint>,
}

impl Filled<'_> {
    fn add(&mut self, kind: c_int, data: &[u8]) -> Res<()> {
        self.add_all(kind, data, 1)
    }

    /// `count` poster efter varandra i samma buffert.
    fn add_all(&mut self, kind: c_int, data: &[u8], count: usize) -> Res<()> {
        let mut buffer = 0;
        // SAFETY: kortet läser `data` under anropet och skriver aldrig i det.
        let status = unsafe { vaCreateBuffer(self.display, self.context, kind, (data.len() / count) as c_uint, count as c_uint, data.as_ptr().cast_mut().cast(), &mut buffer) };
        check("kortet tar inte emot bufferten", status)?;
        self.list.push(buffer);
        Ok(())
    }
}

impl Drop for Filled<'_> {
    fn drop(&mut self) {
        for &buffer in &*self.list {
            // SAFETY: skapad här, och kortet håller själv det som det behöver.
            unsafe { vaDestroyBuffer(self.display, buffer) };
        }
    }
}

impl Session {
    /// Är ytan avkodad? Ett fel när drivrutinen säger att det gick snett.
    fn finished(&self, surface: c_uint) -> Res<bool> {
        let shared = &self.parts.shared;
        if shared.nvidia {
            // Den svarar inte på om bilden är klar (VA_STATUS_ERROR_UNIMPLEMENTED), så den får
            // väntas in. Utan tur, så att avkodaren kan fortsätta: den drivrutinen har egna lås.
            // SAFETY: ytan är skapad på det här kortet.
            check("kortet avkodade inte bilden", unsafe { vaSyncSurface(shared.display, surface) })?;
            return Ok(true);
        }
        let _turn = lock(&shared.turn);
        let mut status = 0;
        // SAFETY: ytan är skapad på det här kortet.
        check("kortet svarar inte om bilden", unsafe { vaQuerySurfaceStatus(shared.display, surface, &mut status) })?;
        if status & RENDERING != 0 {
            return Ok(false);
        }
        // Klar, så den väntar inte: men här säger drivrutinen om något gick fel.
        // SAFETY: som ovan.
        check("kortet avkodade inte bilden", unsafe { vaSyncSurface(shared.display, surface) })?;
        Ok(true)
    }

    /// Lämnar en avkodad yta till `take`, i vanligt minne.
    fn fetch(&self, surface: c_uint, take: &mut dyn FnMut(Mapped)) -> Res<()> {
        let shared = &self.parts.shared;
        // En kopia i vanligt minne går oftast mycket fortare att läsa än ytan själv.
        let mut kept = lock(&self.image);
        if self.get(surface, &mut kept)?
            && let Some(image) = &*kept
        {
            return self.take(image, take);
        }
        // SAFETY: bara tal, och drivrutinen fyller i dem.
        let mut image: Image = unsafe { std::mem::zeroed() };
        {
            let _turn = lock(&shared.turn);
            // SAFETY: ytan är skapad på det här kortet.
            check("bilden går inte att hämta", unsafe { vaDeriveImage(shared.display, surface, &mut image) })?;
        }
        let result = self.take(&image, take);
        let _turn = lock(&shared.turn);
        // SAFETY: skapad nyss, och ingen läser den längre.
        unsafe { vaDestroyImage(shared.display, image.id) };
        result
    }

    /// Storleken på en skivas post, för varje sort.
    fn control(&self) -> usize {
        use super::params::*;
        match self.needs.codec {
            Codec::H264 => size_of::<VASliceParameterBufferH264>(),
            Codec::Hevc => size_of::<VASliceParameterBufferHEVC>(),
            Codec::Vp9 => size_of::<VASliceParameterBufferVP9>(),
            Codec::Av1 => size_of::<VASliceParameterBufferAV1>(),
        }
    }

    /// Lämnar det som ligger i `image` till `take`.
    fn take(&self, image: &Image, take: &mut dyn FnMut(Mapped)) -> Res<()> {
        let display = self.parts.shared.display;
        let (width, height) = (self.needs.width as usize, self.needs.height as usize);
        let row = width * if self.needs.depth > 8 { 2 } else { 1 };
        let pitch = image.pitches[0] as usize;
        let ends = [height, height / 2].iter().zip(image.offsets).map(|(rows, at)| at as usize + (rows - 1) * pitch + row).max();
        let right = image.format.fourcc == if self.needs.depth > 8 { P010 } else { NV12 };
        if !right || image.planes != 2 || image.pitches[1] as usize != pitch || pitch < row || ends.is_none_or(|end| end > image.size as usize) {
            return Err("kortets bild ligger på ett sätt som vi inte kan läsa".into());
        }
        let mut memory = null_mut();
        {
            let _turn = lock(&self.parts.shared.turn);
            // SAFETY: bildens egen buffert.
            check("bilden går inte att läsa", unsafe { vaMapBuffer(display, image.buffer, &mut memory) })?;
        }
        if !memory.is_null() {
            // SAFETY: bufferten är `size` byte tills den släpps nedan.
            let all = unsafe { std::slice::from_raw_parts(memory.cast::<u8>(), image.size as usize) };
            let part = |plane: usize, rows: usize| &all[image.offsets[plane] as usize..][..(rows - 1) * pitch + row];
            take(Mapped { luma: part(0, height), chroma: part(1, height / 2), pitch });
        }
        let _turn = lock(&self.parts.shared.turn);
        // SAFETY: ingen läser minnet längre.
        check("bilden går inte att släppa", unsafe { vaUnmapBuffer(display, image.buffer) })
    }

    /// Kopierar ytan till bilden i vanligt minne. Falskt när drivrutinen inte kan.
    fn get(&self, surface: c_uint, kept: &mut Option<Image>) -> Res<bool> {
        let _turn = lock(&self.parts.shared.turn);
        let display = self.parts.shared.display;
        let (width, height) = (self.needs.width, self.needs.height);
        // SAFETY: alla platser för svar lever under anropen, och bilden har ytans mått.
        unsafe {
            if kept.is_none() {
                let (fourcc, bits) = if self.needs.depth > 8 { (P010, 24) } else { (NV12, 12) };
                // VA_LSB_FIRST.
                let mut format = ImageFormat { fourcc, byte_order: 1, bits, rest: [0; 9] };
                let mut image = std::mem::zeroed();
                if vaCreateImage(display, &mut format, width as c_int, height as c_int, &mut image) != SUCCESS {
                    return Ok(false);
                }
                *kept = Some(image);
            }
            let Some(image) = kept else { return Ok(false) };
            Ok(vaGetImage(display, surface, 0, 0, width, height, image.id) == SUCCESS)
        }
    }
}

impl surfaces::Session for Session {
    fn surface(&self, slot: usize) -> u32 {
        self.parts.surfaces[slot]
    }

    fn decode(&self, surface: usize, buffers: &Buffers) -> Res<()> {
        let shared = &self.parts.shared;
        let (display, context) = (shared.display, self.parts.context.ok_or("ingen avkodare")?);
        let _turn = lock(&shared.turn);
        if lock(&self.last).replace(surface) == Some(surface) && shared.nvidia {
            // Det andra fältet. Den drivrutinen säger annars att bilden är klar efter det första.
            // SAFETY: ytan är skapad på det här kortet.
            check("kortet avkodade inte fältet", unsafe { vaSyncSurface(display, self.parts.surfaces[surface]) })?;
        }
        let mut list = Vec::new();
        let mut filled = Filled { display, context, list: &mut list };
        const PICTURE: c_int = 0;
        const MATRIX: c_int = 1;
        const CONTROL: c_int = 4;
        const DATA: c_int = 5;
        filled.add(PICTURE, &buffers.picture)?;
        if let Some(matrix) = &buffers.matrix {
            filled.add(MATRIX, matrix)?;
        }
        // Rutorna i AV1 kommer tillsammans, och skivorna i de andra för sig. Så gör de flesta, och
        // så är drivrutinerna provade: NVIDIA:s tappar bort alla rutor utom den första annars.
        let together = self.needs.codec == Codec::Av1;
        if together {
            filled.add_all(CONTROL, &buffers.control, buffers.control.len() / self.control())?;
            filled.add(DATA, &buffers.data)?;
        }
        for slice in buffers.control.chunks_exact(self.control()).filter(|_| !together) {
            let number = |at: usize| u32::from_le_bytes([slice[at], slice[at + 1], slice[at + 2], slice[at + 3]]) as usize;
            let (size, start) = (number(0), number(4));
            let data = buffers.data.get(start..).and_then(|d| d.get(..size)).ok_or("en skiva utanför bilden")?;
            let mut slice = slice.to_vec();
            slice[4..8].fill(0);
            filled.add(CONTROL, &slice)?;
            filled.add(DATA, data)?;
        }
        // SAFETY: ytan, avkodaren och buffertarna är skapade på det här kortet. Bilden avslutas
        // också när något gick fel.
        unsafe {
            check("kortet börjar inte på bilden", vaBeginPicture(display, context, self.parts.surfaces[surface]))?;
            let rendered = vaRenderPicture(display, context, filled.list.as_mut_ptr(), filled.list.len() as c_int);
            let ended = vaEndPicture(display, context);
            check("kortet tar inte emot bilden", rendered)?;
            check("kortet avkodar inte bilden", ended)
        }
    }

    fn copy(&self, surface: usize, stage: usize) -> Res<()> {
        *lock(&self.stages[stage]) = Some(self.parts.surfaces[surface]);
        Ok(())
    }

    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Res<bool> {
        let mut stage = lock(&self.stages[stage]);
        let surface = stage.ok_or("ingen bild att läsa")?;
        if !self.finished(surface)? {
            return Ok(false);
        }
        *stage = None;
        self.fetch(surface, take).map(|()| true)
    }

    const LENDS: bool = true;

    fn hinder(&self, visible: Visible) -> Option<&'static str> {
        hinder(&self.parts.shared.key, self.needs.depth > 8, visible)
    }

    fn lend(&self, stage: usize, (_, _, width, height): Visible) -> Res<Lend> {
        let mut stage = lock(&self.stages[stage]);
        let surface = stage.ok_or("ingen bild att lämna ut")?;
        // Efter det är allt skrivet, som `vaExportSurfaceHandle` kräver av den som ska läsa.
        if !self.finished(surface)? {
            return Ok(Lend::Later);
        }
        let shared = &self.parts.shared;
        let exported = {
            let _turn = lock(&shared.turn);
            // SAFETY: ytan är skapad på det här kortet.
            unsafe { export::surface(shared.display, surface) }
        };
        let Some(exported) = exported else { return Ok(Lend::Not("drivrutinen lämnar inte ut ytan")) };
        // SAFETY: drivrutinen fyllde i den nyss, och filerna är våra.
        Ok(match unsafe { Frame::take(&exported, (width, height), self.needs.depth > 8) } {
            Ok(frame) => {
                *stage = None;
                Lend::Ready(Box::new(|loan| Arc::new(Surface::new(frame, loan))))
            }
            Err(why) => Lend::Not(why),
        })
    }

    fn load(&self, surface: usize, take: &mut dyn FnMut(Mapped)) -> Res<()> {
        self.fetch(self.parts.surfaces[surface], take)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Med ett riktigt kort: namnet och vad det klarar. Utan: ett klart besked, och ingen krasch.
    #[test]
    fn libva_svarar() {
        for codec in [Codec::H264, Codec::Hevc, Codec::Vp9, Codec::Av1] {
            match Device::new(codec) {
                Ok(device) => println!("{codec:?}: {}, tio bitar: {}", device.name(), device.0.supports(codec, 10, None)),
                Err(why) => {
                    println!("{codec:?}: {}", why.why());
                    assert!(matches!(why, Fault::Never(_) | Fault::Missing(_)) && !why.why().is_empty());
                }
            }
        }
    }
}
