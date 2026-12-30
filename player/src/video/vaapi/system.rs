//! The calls to libva, which is loaded only when someone wants to decode on the GPU.
//! The constants and sizes are from libva's header files (MIT).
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

/// The path to the GPU without a window.
mod drm {
    use std::ffi::{c_int, c_void};

    crate::library::library! {
        "VA-API for DRM" in &[c"libva-drm.so.2"];
        fn vaGetDisplayDRM(file: c_int) -> *mut c_void;
    }

    pub fn display(file: c_int) -> Result<*mut c_void, String> {
        load()?;
        // SAFETY: the library is loaded, and the file is open.
        Ok(unsafe { vaGetDisplayDRM(file) })
    }
}

/// Exporting a surface came in libva 2.1 (2018). Without it the pictures go through memory.
mod export {
    use super::{Display, Status};
    use std::ffi::{c_uint, c_void};

    crate::library::library! {
        "VA-API" in &[c"libva.so.2"];
        fn vaExportSurfaceHandle(display: Display, surface: c_uint, kind: u32, flags: u32, out: *mut c_void) -> Status;
    }

    /// VA_SURFACE_ATTRIB_MEM_TYPE_DRM_PRIME_2, and read-only, with one layer for each plane.
    const PRIME: u32 = 0x4000_0000;
    const READ_SEPARATE: u32 = 0x1 | 0x4;

    /// # Safety
    /// The surface is from `display`, and the caller holds the turn.
    pub unsafe fn surface(display: Display, surface: c_uint) -> Option<super::Descriptor> {
        load().ok()?;
        let mut out = super::Descriptor::default();
        // SAFETY: as stated above, and `out` is the struct that type fills in.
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

/// VASurfaceAttrib, with an integer as value.
#[repr(C)]
struct SurfaceAttribute {
    kind: c_int,
    flags: u32,
    value: c_int,
    pad: u32,
    /// The rest of the value, which can be a pointer.
    number: u64,
}

/// VAImageFormat.
#[repr(C)]
#[derive(Clone, Copy)]
struct ImageFormat {
    fourcc: u32,
    byte_order: u32,
    bits: u32,
    /// The depth, the color masks and what is reserved.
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
    /// The palette and what is reserved.
    rest: [u32; 7],
}

const _: () = {
    use std::mem::offset_of;
    assert!(size_of::<Attribute>() == 8 && size_of::<SurfaceAttribute>() == 24 && offset_of!(SurfaceAttribute, number) == 16);
    assert!(size_of::<ImageFormat>() == 48 && size_of::<Image>() == 120 && offset_of!(Image, buffer) == 52);
    assert!(offset_of!(Image, size) == 60 && offset_of!(Image, pitches) == 68 && offset_of!(Image, offsets) == 80);
};

const SUCCESS: Status = 0;
/// VAEntrypointVLD: the GPU reads the stream's bits itself.
const DECODE: c_int = 1;
/// VAConfigAttribRTFormat, VAConfigAttribMaxPictureWidth and -Height.
const RT_FORMAT: c_int = 0;
const MAX_WIDTH: c_int = 18;
const MAX_HEIGHT: c_int = 19;
const NOT_SUPPORTED: u32 = 0x8000_0000;
/// VASurfaceRendering, while the GPU is working.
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

/// VA_RT_FORMAT_YUV420, with eight or ten bits.
fn format(depth: u8) -> u32 {
    if depth > 8 { 0x100 } else { 1 }
}

/// The error in plain text. What may pass gives software the picture now and the GPU a new chance.
fn check(what: &str, status: Status) -> Res<()> {
    if status == SUCCESS {
        return Ok(());
    }
    // SAFETY: the library is loaded, and the text is static.
    let why = unsafe { CStr::from_ptr(vaErrorStr(status)) }.to_string_lossy();
    let text = format!("{what}: {why} ({status:#x})");
    // Errors of these kinds are due to the stream and will be the same next time.
    Err(if matches!(status, 0xa..=0xf | 0x12..=0x14 | 0x16) { Fault::Never(text) } else { Fault::Gone(text) })
}

/// An open GPU. All calls take turns: old drivers cannot stand two threads.
struct Shared {
    display: Display,
    turn: Mutex<()>,
    name: String,
    /// NVIDIA's GPUs through nvidia-vaapi-driver, which has quirks (docs/grafikkort.md).
    nvidia: bool,
    key: Key,
    /// Closed after `vaTerminate`.
    _file: File,
}

// SAFETY: libva's handles may be used from all threads, and `turn` makes sure it is one at a time.
unsafe impl Send for Shared {}
// SAFETY: the same.
unsafe impl Sync for Shared {}

impl Drop for Shared {
    fn drop(&mut self) {
        // SAFETY: no one uses the GPU anymore.
        unsafe { vaTerminate(self.display) };
    }
}

impl Shared {
    fn open(path: &str) -> Res<Self> {
        let file = File::options().read(true).write(true).open(path).map_err(|e| format!("{path}: {e}"))?;
        let display = drm::display(file.as_raw_fd())?;
        if display.is_null() {
            return Err(format!("{path}: VA-API does not accept the GPU").into());
        }
        let (mut major, mut minor) = (0, 0);
        // SAFETY: the display is valid. Otherwise the library prints what it does in the terminal.
        let (status, name) = unsafe {
            vaSetInfoCallback(display, std::ptr::null(), null_mut());
            vaSetErrorCallback(display, std::ptr::null(), null_mut());
            let status = vaInitialize(display, &mut major, &mut minor);
            let name = if status == SUCCESS { vaQueryVendorString(display) } else { std::ptr::null() };
            (status, if name.is_null() { "unknown GPU".into() } else { CStr::from_ptr(name).to_string_lossy().into_owned() })
        };
        if status != SUCCESS {
            // SAFETY: a failed attempt must also be returned.
            unsafe { vaTerminate(display) };
        }
        // Without a driver it will not be better next time.
        check("VA-API has no driver for the GPU", status).map_err(|fault| Fault::Never(fault.why().into()))?;
        Ok(Self { display, turn: Mutex::new(()), nvidia: name.contains("NVDEC"), name, key: Key::new(path), _file: file })
    }

    /// Can the GPU decode this, and at that size?
    fn supports(&self, codec: Codec, depth: u8, size: Option<(u32, u32)>) -> bool {
        // The deblocking filter goes wrong in that driver, also with FFmpeg.
        if self.nvidia && codec == Codec::Vp9 {
            return false;
        }
        let _turn = lock(&self.turn);
        let profile = profile(codec, depth);
        // SAFETY: the lists are as long as the library says they need to be.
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

/// The first GPU that handles the stream's type.
pub struct Device(Arc<Shared>);

impl Device {
    pub fn new(codec: Codec) -> Res<Self> {
        load().map_err(Fault::Missing)?;
        let mut why = Vec::new();
        for path in (128..136).map(|n| format!("/dev/dri/renderD{n}")).filter(|path| std::path::Path::new(path).exists()) {
            match Shared::open(&path) {
                Ok(shared) if shared.supports(codec, 8, None) => return Ok(Self(Arc::new(shared))),
                Ok(shared) => why.push(format!("{} does not decode {codec:?} through VA-API", shared.name)),
                Err(fault) => why.push(fault.why().to_string()),
            }
        }
        Err(if why.is_empty() { Fault::Missing("VA-API finds no GPU".into()) } else { Fault::Never(why.join(", ")) })
    }
}

/// Can anyone draw directly from the GPU that decodes `codec`?
pub fn reachable(codec: Codec) -> Result<(), String> {
    let device = Device::new(codec).map_err(|fault| fault.why().to_string())?;
    hinder(&device.0.key, false, (0, 0, 0, 0)).map_or(Ok(()), |why| Err(why.into()))
}

/// The first GPU's driver, whatever it decodes.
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

    /// The text is the driver's own, and includes the version.
    fn driver(&self) -> String {
        self.0.name.clone()
    }

    /// The decoder in NVIDIA's GPUs has 32 pictures. With more surfaces they trade places, and then a
    /// reference can disappear.
    fn limit(&self) -> u32 {
        if self.0.nvidia { 32 } else { u32::MAX }
    }

    fn open(&self, needs: &Needs) -> Res<Session> {
        let shared = &self.0;
        if !shared.supports(needs.codec, needs.depth, Some((needs.width, needs.height))) {
            return Err(format!("{} does not decode {:?} with {} bits at {}x{}", shared.name, needs.codec, needs.depth, needs.width, needs.height).into());
        }
        // What has been created is also torn down when the rest fails. By then the turn is already released.
        let mut parts = Parts { shared: shared.clone(), config: None, surfaces: Vec::new(), context: None };
        let _turn = lock(&shared.turn);
        let display = shared.display;
        // The surfaces are as large as the decoder, and the driver adds what the GPU needs.
        // NVIDIA's looks for the chroma where the surface's rows end, in a picture with the
        // decoder's dimensions.
        let (width, height) = (needs.width, needs.height);
        // SAFETY: all lists and places for answers are alive during the calls.
        unsafe {
            let mut wanted = Attribute { kind: RT_FORMAT, value: format(needs.depth) };
            let mut config = 0;
            check("the GPU does not accept the stream", vaCreateConfig(display, profile(needs.codec, needs.depth), DECODE, &mut wanted, 1, &mut config))?;
            parts.config = Some(config);
            // VASurfaceAttribPixelFormat, which can be chosen (VA_SURFACE_ATTRIB_SETTABLE), and an integer.
            let mut kind = SurfaceAttribute { kind: 1, flags: 2, value: 1, pad: 0, number: if needs.depth > 8 { P010 } else { NV12 }.into() };
            let mut surfaces = vec![0; needs.surfaces as usize];
            let status = vaCreateSurfaces(display, format(needs.depth), width, height, surfaces.as_mut_ptr(), needs.surfaces, &mut kind, 1);
            check("the surfaces can't be created", status)?;
            parts.surfaces = surfaces;
            let mut context = 0;
            const PROGRESSIVE: c_int = 1;
            let status = vaCreateContext(display, config, needs.width as c_int, needs.height as c_int, PROGRESSIVE, parts.surfaces.as_mut_ptr(), needs.surfaces as c_int, &mut context);
            check("the decoder does not start", status)?;
            parts.context = Some(context);
        }
        Ok(Session { parts, needs: *needs, stages: Default::default(), image: Mutex::new(None), last: Mutex::new(None) })
    }
}

/// What is to be torn down in order. Whoever tears down must not hold the turn.
struct Parts {
    shared: Arc<Shared>,
    config: Option<c_uint>,
    surfaces: Vec<c_uint>,
    context: Option<c_uint>,
}

impl Drop for Parts {
    fn drop(&mut self) {
        // Whoever drew the last picture may tear down while the GPU decodes the next stream.
        let _turn = lock(&self.shared.turn);
        let display = self.shared.display;
        // SAFETY: everything is created here and is not used anymore.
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
    /// The surface to be read for each slot.
    stages: [Mutex<Option<c_uint>>; STAGES],
    /// The picture in ordinary memory, through which the surfaces are read. Created when needed.
    image: Mutex<Option<Image>>,
    /// The surface that got the latest picture, or the latest field.
    last: Mutex<Option<usize>>,
}

impl Drop for Session {
    fn drop(&mut self) {
        if let Some(image) = lock(&self.image).take() {
            let _turn = lock(&self.parts.shared.turn);
            // SAFETY: created here. The thread that read is finished.
            unsafe { vaDestroyImage(self.parts.shared.display, image.id) };
        }
    }
}

/// Buffers for a picture, torn down when the GPU has received them.
struct Filled<'a> {
    display: Display,
    context: c_uint,
    list: &'a mut Vec<c_uint>,
}

impl Filled<'_> {
    fn add(&mut self, kind: c_int, data: &[u8]) -> Res<()> {
        self.add_all(kind, data, 1)
    }

    /// `count` records one after another in the same buffer.
    fn add_all(&mut self, kind: c_int, data: &[u8], count: usize) -> Res<()> {
        let mut buffer = 0;
        // SAFETY: the GPU reads `data` during the call and never writes to it.
        let status = unsafe { vaCreateBuffer(self.display, self.context, kind, (data.len() / count) as c_uint, count as c_uint, data.as_ptr().cast_mut().cast(), &mut buffer) };
        check("the GPU does not accept the buffer", status)?;
        self.list.push(buffer);
        Ok(())
    }
}

impl Drop for Filled<'_> {
    fn drop(&mut self) {
        for &buffer in &*self.list {
            // SAFETY: created here, and the GPU itself keeps what it needs.
            unsafe { vaDestroyBuffer(self.display, buffer) };
        }
    }
}

impl Session {
    /// Is the surface decoded? An error when the driver says it went wrong.
    fn finished(&self, surface: c_uint) -> Res<bool> {
        let shared = &self.parts.shared;
        if shared.nvidia {
            // It does not answer whether the picture is ready (VA_STATUS_ERROR_UNIMPLEMENTED), so it has to
            // be waited for. Without the turn, so that the decoder can go on: that driver has its own locks.
            // SAFETY: the surface is created on this GPU.
            check("the GPU did not decode the picture", unsafe { vaSyncSurface(shared.display, surface) })?;
            return Ok(true);
        }
        let _turn = lock(&shared.turn);
        let mut status = 0;
        // SAFETY: the surface is created on this GPU.
        check("the GPU does not answer about the picture", unsafe { vaQuerySurfaceStatus(shared.display, surface, &mut status) })?;
        if status & RENDERING != 0 {
            return Ok(false);
        }
        // Ready, so it does not wait: but here the driver says whether something went wrong.
        // SAFETY: as above.
        check("the GPU did not decode the picture", unsafe { vaSyncSurface(shared.display, surface) })?;
        Ok(true)
    }

    /// Hands a decoded surface to `take`, in ordinary memory.
    fn fetch(&self, surface: c_uint, take: &mut dyn FnMut(Mapped)) -> Res<()> {
        let shared = &self.parts.shared;
        // A copy in ordinary memory is usually much faster to read than the surface itself.
        let mut kept = lock(&self.image);
        if self.get(surface, &mut kept)?
            && let Some(image) = &*kept
        {
            return self.take(image, take);
        }
        // SAFETY: only numbers, and the driver fills them in.
        let mut image: Image = unsafe { std::mem::zeroed() };
        {
            let _turn = lock(&shared.turn);
            // SAFETY: the surface is created on this GPU.
            check("the picture can't be fetched", unsafe { vaDeriveImage(shared.display, surface, &mut image) })?;
        }
        let result = self.take(&image, take);
        let _turn = lock(&shared.turn);
        // SAFETY: just created, and no one reads it anymore.
        unsafe { vaDestroyImage(shared.display, image.id) };
        result
    }

    /// The size of a slice's record, for each type.
    fn control(&self) -> usize {
        use super::params::*;
        match self.needs.codec {
            Codec::H264 => size_of::<VASliceParameterBufferH264>(),
            Codec::Hevc => size_of::<VASliceParameterBufferHEVC>(),
            Codec::Vp9 => size_of::<VASliceParameterBufferVP9>(),
            Codec::Av1 => size_of::<VASliceParameterBufferAV1>(),
        }
    }

    /// Hands what is in `image` to `take`.
    fn take(&self, image: &Image, take: &mut dyn FnMut(Mapped)) -> Res<()> {
        let display = self.parts.shared.display;
        let (width, height) = (self.needs.width as usize, self.needs.height as usize);
        let row = width * if self.needs.depth > 8 { 2 } else { 1 };
        let pitch = image.pitches[0] as usize;
        let ends = [height, height / 2].iter().zip(image.offsets).map(|(rows, at)| at as usize + (rows - 1) * pitch + row).max();
        let right = image.format.fourcc == if self.needs.depth > 8 { P010 } else { NV12 };
        if !right || image.planes != 2 || image.pitches[1] as usize != pitch || pitch < row || ends.is_none_or(|end| end > image.size as usize) {
            return Err("the GPU's picture is laid out in a way that we can't read".into());
        }
        let mut memory = null_mut();
        {
            let _turn = lock(&self.parts.shared.turn);
            // SAFETY: the picture's own buffer.
            check("the picture can't be read", unsafe { vaMapBuffer(display, image.buffer, &mut memory) })?;
        }
        if !memory.is_null() {
            // SAFETY: the buffer is `size` bytes until it is released below.
            let all = unsafe { std::slice::from_raw_parts(memory.cast::<u8>(), image.size as usize) };
            let part = |plane: usize, rows: usize| &all[image.offsets[plane] as usize..][..(rows - 1) * pitch + row];
            take(Mapped { luma: part(0, height), chroma: part(1, height / 2), pitch });
        }
        let _turn = lock(&self.parts.shared.turn);
        // SAFETY: no one reads the memory anymore.
        check("the picture can't be released", unsafe { vaUnmapBuffer(display, image.buffer) })
    }

    /// Copies the surface to the picture in ordinary memory. False when the driver cannot.
    fn get(&self, surface: c_uint, kept: &mut Option<Image>) -> Res<bool> {
        let _turn = lock(&self.parts.shared.turn);
        let display = self.parts.shared.display;
        let (width, height) = (self.needs.width, self.needs.height);
        // SAFETY: all places for answers are alive during the calls, and the picture has the
        // surface's dimensions.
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
        let (display, context) = (shared.display, self.parts.context.ok_or("no decoder")?);
        let _turn = lock(&shared.turn);
        if lock(&self.last).replace(surface) == Some(surface) && shared.nvidia {
            // The second field. Otherwise that driver says that the picture is ready after the first.
            // SAFETY: the surface is created on this GPU.
            check("the GPU did not decode the field", unsafe { vaSyncSurface(display, self.parts.surfaces[surface]) })?;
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
        // The tiles in AV1 come together, and the slices in the others separately. That is what most do, and
        // how the drivers are tested: NVIDIA's loses all tiles but the first otherwise.
        let together = self.needs.codec == Codec::Av1;
        if together {
            filled.add_all(CONTROL, &buffers.control, buffers.control.len() / self.control())?;
            filled.add(DATA, &buffers.data)?;
        }
        for slice in buffers.control.chunks_exact(self.control()).filter(|_| !together) {
            let number = |at: usize| u32::from_le_bytes([slice[at], slice[at + 1], slice[at + 2], slice[at + 3]]) as usize;
            let (size, start) = (number(0), number(4));
            let data = buffers.data.get(start..).and_then(|d| d.get(..size)).ok_or("a slice outside the picture")?;
            let mut slice = slice.to_vec();
            slice[4..8].fill(0);
            filled.add(CONTROL, &slice)?;
            filled.add(DATA, data)?;
        }
        // SAFETY: the surface, the decoder and the buffers are created on this GPU. The picture is also
        // ended when something went wrong.
        unsafe {
            check("the GPU does not start on the picture", vaBeginPicture(display, context, self.parts.surfaces[surface]))?;
            let rendered = vaRenderPicture(display, context, filled.list.as_mut_ptr(), filled.list.len() as c_int);
            let ended = vaEndPicture(display, context);
            check("the GPU does not accept the picture", rendered)?;
            check("the GPU does not decode the picture", ended)
        }
    }

    fn copy(&self, surface: usize, stage: usize) -> Res<()> {
        *lock(&self.stages[stage]) = Some(self.parts.surfaces[surface]);
        Ok(())
    }

    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Res<bool> {
        let mut stage = lock(&self.stages[stage]);
        let surface = stage.ok_or("no picture to read")?;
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
        let surface = stage.ok_or("no picture to hand out")?;
        // After that everything is written, which `vaExportSurfaceHandle` requires of whoever is to read.
        if !self.finished(surface)? {
            return Ok(Lend::Later);
        }
        let shared = &self.parts.shared;
        let exported = {
            let _turn = lock(&shared.turn);
            // SAFETY: the surface is created on this GPU.
            unsafe { export::surface(shared.display, surface) }
        };
        let Some(exported) = exported else { return Ok(Lend::Not("the driver does not hand out the surface")) };
        // SAFETY: the driver just filled it in, and the files are ours.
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

    /// With a real GPU: the name and what it handles. Without: a clear answer, and no crash.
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
