//! Direct3D 11 in Windows, called directly. The interfaces are Microsoft's
//! COM: a pointer to a table of functions, in an order that never changes.
use std::ffi::c_void;
use std::ptr::{null, null_mut};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use super::direct::{Luid, Pool};
use super::dxva::Dxva;
use super::split::{Split, Splitter};
use crate::video::card::surfaces::{self, Buffers, Mapped, Needs, Res, STAGES, Shown, System, Visible, lock};
use crate::video::card::{Codec, Fault};

pub(crate) type Hresult = i32;

pub(crate) const S_OK: Hresult = 0;
const OUT_OF_MEMORY: Hresult = 0x8007_000e_u32 as i32;
/// The GPU is not done yet, said in two ways.
const PENDING: Hresult = 0x8000_000a_u32 as i32;
const STILL_DRAWING: Hresult = 0x887a_000a_u32 as i32;

#[repr(C)]
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct Guid(pub u32, pub u16, pub u16, pub [u8; 8]);

const VIDEO_DEVICE: Guid = Guid(0x10ec4d5b, 0x975a, 0x4689, [0xb9, 0xe4, 0xd0, 0xaa, 0xc3, 0x0f, 0xe3, 0x33]);
const VIDEO_CONTEXT: Guid = Guid(0x61f21c45, 0x3c0e, 0x4a74, [0x9c, 0xea, 0x67, 0x10, 0x0d, 0x9a, 0xd5, 0xe4]);
pub(crate) const MULTITHREAD: Guid = Guid(0x9b7e4e00, 0x342c, 0x4106, [0xa1, 0x9f, 0x4f, 0x27, 0x04, 0xf6, 0x89, 0xf0]);
pub(crate) const TEXTURE2D: Guid = Guid(0x6f15aaf2, 0xd208, 0x4e89, [0x9a, 0xb4, 0x48, 0x95, 0x35, 0xd3, 0x4f, 0x9c]);
pub(crate) const DXGI_DEVICE: Guid = Guid(0x54ec77fa, 0x1377, 0x44e6, [0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c]);

/// What starts with 1b81be and ends the same way: the older decoders in DXVA.
const fn old(first: u32) -> Guid {
    Guid(first, 0xa0c7, 0x11d3, [0xb9, 0x84, 0x00, 0xc0, 0x4f, 0x2e, 0x73, 0xc5])
}
const NO_ENCRYPTION: Guid = old(0x1b81bed0);
const H264: Guid = old(0x1b81be68);
const HEVC_MAIN: Guid = Guid(0x5b11d51b, 0x2f4c, 0x4452, [0xbc, 0xc3, 0x09, 0xf2, 0xa1, 0x16, 0x0c, 0xc0]);
const HEVC_MAIN10: Guid = Guid(0x107af0e0, 0xef1a, 0x4d19, [0xab, 0xa8, 0x67, 0xa1, 0x63, 0x07, 0x3d, 0x13]);
const VP9_PROFILE0: Guid = Guid(0x463707f8, 0xa1d0, 0x4585, [0x87, 0x6d, 0x83, 0xaa, 0x6d, 0x60, 0xb8, 0x9e]);
const VP9_PROFILE2: Guid = Guid(0xa4c749ef, 0x6ecf, 0x48aa, [0x84, 0x48, 0x50, 0xa7, 0xa1, 0x16, 0x5f, 0xf7]);
const AV1_PROFILE0: Guid = Guid(0xb8be4ccb, 0xcf53, 0x46ba, [0x8d, 0x59, 0xd6, 0xb8, 0xa6, 0xda, 0x5d, 0x2a]);

pub(super) const NV12: u32 = 103;
pub(super) const P010: u32 = 104;

fn profile(codec: Codec, depth: u8) -> (Guid, u32) {
    match (codec, depth > 8) {
        (Codec::H264, _) => (H264, NV12),
        (Codec::Hevc, false) => (HEVC_MAIN, NV12),
        (Codec::Hevc, true) => (HEVC_MAIN10, P010),
        (Codec::Vp9, false) => (VP9_PROFILE0, NV12),
        (Codec::Vp9, true) => (VP9_PROFILE2, P010),
        (Codec::Av1, false) => (AV1_PROFILE0, NV12),
        (Codec::Av1, true) => (AV1_PROFILE0, P010),
    }
}

#[repr(C)]
struct DecoderDesc {
    profile: Guid,
    width: u32,
    height: u32,
    format: u32,
}

#[repr(C)]
struct DecoderConfig {
    bitstream_encryption: Guid,
    control_encryption: Guid,
    residual_encryption: Guid,
    bitstream_raw: u32,
    others: [u32; 11],
    min_render_targets: u16,
    decoder_specific: u16,
}

#[repr(C)]
pub(crate) struct TextureDesc {
    pub width: u32,
    pub height: u32,
    pub mips: u32,
    pub array: u32,
    pub format: u32,
    pub samples: [u32; 2],
    pub usage: u32,
    pub bind: u32,
    pub cpu: u32,
    pub misc: u32,
}

/// D3D11_SHADER_RESOURCE_VIEW_DESC.
#[repr(C)]
pub(crate) struct SourceDesc {
    pub format: u32,
    pub dimension: u32,
    pub first_mip: u32,
    pub mips: u32,
    pub unused: [u32; 2],
}

#[repr(C)]
struct ViewDesc {
    profile: Guid,
    dimension: u32,
    slice: u32,
}

#[repr(C)]
struct BufferDesc {
    kind: u32,
    index: u32,
    offset: u32,
    size: u32,
    first_macroblock: u32,
    macroblocks: u32,
    width: u32,
    height: u32,
    stride: u32,
    reserved: u32,
    iv: *mut c_void,
    iv_size: u32,
    partial_encryption: i32,
    encrypted: [u32; 3],
}

#[repr(C)]
pub(crate) struct MappedResource {
    pub data: *mut u8,
    pub row_pitch: u32,
    pub depth_pitch: u32,
}

#[repr(C)]
pub(crate) struct AdapterDesc {
    pub description: [u16; 128],
    pub ids: [u32; 4],
    pub memory: [usize; 3],
    pub luid: [u32; 2],
}

const _: () = assert!(size_of::<DecoderDesc>() == 28 && size_of::<DecoderConfig>() == 100 && size_of::<TextureDesc>() == 44 && size_of::<ViewDesc>() == 24);
#[cfg(target_pointer_width = "64")]
const _: () = assert!(size_of::<BufferDesc>() == 72 && size_of::<MappedResource>() == 16 && size_of::<AdapterDesc>() == 304);

/// Runs the function at a slot in the table of an interface. The answer is an Hresult.
macro_rules! call {
    ($com:expr, $slot:literal $(, $arg:expr => $kind:ty)*) => {{
        let com: &$crate::video::d3d11::system::Com = $com;
        com.method::<unsafe extern "system" fn(*mut std::ffi::c_void $(, $kind)*) -> $crate::video::d3d11::system::Hresult>($slot)(com.0 $(, $arg)*)
    }};
}
pub(crate) use call;

/// Runs a function that creates something and puts it in its last argument.
macro_rules! make {
    ($com:expr, $slot:literal $(, $arg:expr => $kind:ty)*) => {{
        let mut out = std::ptr::null_mut();
        let code = $crate::video::d3d11::system::call!($com, $slot $(, $arg => $kind)*, &mut out => *mut *mut std::ffi::c_void);
        $crate::video::d3d11::system::made(code, out)
    }};
}
pub(crate) use make;

/// Runs a function that answers nothing.
macro_rules! run {
    ($com:expr, $slot:literal $(, $arg:expr => $kind:ty)*) => {{
        let com: &$crate::video::d3d11::system::Com = $com;
        com.method::<unsafe extern "system" fn(*mut std::ffi::c_void $(, $kind)*)>($slot)(com.0 $(, $arg)*)
    }};
}
pub(crate) use run;

/// An interface in COM, which is released when it is no longer needed.
pub(crate) struct Com(pub *mut c_void);

// SAFETY: the device is opened for several threads, and the context does its own locking.
unsafe impl Send for Com {}
unsafe impl Sync for Com {}

impl Drop for Com {
    fn drop(&mut self) {
        // SAFETY: we own a reference. Release is third in all tables.
        unsafe { self.method::<unsafe extern "system" fn(*mut c_void) -> u32>(2)(self.0) };
    }
}

impl Com {
    /// The function at a place in the table.
    ///
    /// # Safety
    /// `F` must be the type of the function, with `self.0` first.
    pub unsafe fn method<F: Copy>(&self, slot: usize) -> F {
        const { assert!(size_of::<F>() == size_of::<*const c_void>()) };
        // SAFETY: a live interface starts with a pointer to its table.
        unsafe { (*self.0.cast::<*const *const c_void>()).add(slot).cast::<F>().read() }
    }

    /// Another interface to the same thing.
    pub fn query(&self, id: &Guid) -> Option<Com> {
        let mut out = null_mut();
        // SAFETY: QueryInterface is first in all tables.
        let code = unsafe { self.method::<unsafe extern "system" fn(*mut c_void, *const Guid, *mut *mut c_void) -> Hresult>(0)(self.0, id, &mut out) };
        made(code, out).ok()
    }
}

/// What a call created.
pub(crate) fn made(code: Hresult, out: *mut c_void) -> Result<Com, Hresult> {
    if code < 0 || out.is_null() { Err(code) } else { Ok(Com(out)) }
}

/// The GPU, opened. Shared by all streams.
pub(super) struct Device {
    pub device: Com,
    pub context: Com,
    video: Com,
    decoding: Com,
    name: String,
    driver: String,
    /// The number of the GPU, as OpenGL also knows it.
    luid: Luid,
    /// A picture must be completely submitted before another stream starts on its own.
    pub turn: Mutex<()>,
}

pub(crate) type CreateDevice = unsafe extern "system" fn(*mut c_void, u32, *mut c_void, u32, *const u32, u32, u32, *mut *mut c_void, *mut u32, *mut *mut c_void) -> Hresult;

impl Device {
    pub fn open() -> Res<Self> {
        let found = crate::library::system32("d3d11.dll", c"D3D11CreateDevice").ok_or_else(|| Fault::Missing("Direct3D 11 is not on this computer".into()))?;
        // SAFETY: the function has that type.
        let create = unsafe { std::mem::transmute::<*mut c_void, CreateDevice>(found) };
        const HARDWARE: u32 = 1;
        const VIDEO_SUPPORT: u32 = 0x800;
        const SDK_VERSION: u32 = 7;
        let (mut device, mut context) = (null_mut(), null_mut());
        // SAFETY: the out pointers are alive, and the rest may be empty.
        let code = unsafe { create(null_mut(), HARDWARE, null_mut(), VIDEO_SUPPORT, null(), 0, SDK_VERSION, &mut device, null_mut(), &mut context) };
        let device = made(code, device).map_err(|code| Fault::Missing(format!("Direct3D 11 does not start ({code:#010x})")))?;
        let context = made(code, context).map_err(|_| "Direct3D 11 gave no context")?;
        let video = device.query(&VIDEO_DEVICE).ok_or("the GPU does not decode video")?;
        let decoding = context.query(&VIDEO_CONTEXT).ok_or("the GPU does not decode video")?;
        let shared = device.query(&MULTITHREAD).ok_or("the GPU can't be shared between threads")?;
        // SAFETY: SetMultithreadProtected.
        unsafe { shared.method::<unsafe extern "system" fn(*mut c_void, i32) -> i32>(5)(shared.0, 1) };
        let (name, driver, luid) = Self::name(&device).unwrap_or_else(|| ("the GPU".into(), String::new(), [0; 8]));
        Ok(Self { device, context, video, decoding, name, driver, luid, turn: Mutex::new(()) })
    }

    /// The name of the GPU, the version of the driver and the number of the GPU.
    fn name(device: &Com) -> Option<(String, String, Luid)> {
        let dxgi = device.query(&DXGI_DEVICE)?;
        let mut adapter = null_mut();
        // SAFETY: IDXGIDevice::GetAdapter.
        let code = unsafe { dxgi.method::<unsafe extern "system" fn(*mut c_void, *mut *mut c_void) -> Hresult>(7)(dxgi.0, &mut adapter) };
        let adapter = made(code, adapter).ok()?;
        let mut desc = AdapterDesc { description: [0; 128], ids: [0; 4], memory: [0; 3], luid: [0; 2] };
        // SAFETY: IDXGIAdapter::GetDesc.
        let code = unsafe { adapter.method::<unsafe extern "system" fn(*mut c_void, *mut AdapterDesc) -> Hresult>(8)(adapter.0, &mut desc) };
        let end = desc.description.iter().position(|&c| c == 0).unwrap_or(128);
        let mut version = [0u16; 4];
        // SAFETY: IDXGIAdapter::CheckInterfaceSupport, which gives the version as a 64-bit number.
        let told = unsafe { adapter.method::<unsafe extern "system" fn(*mut c_void, *const Guid, *mut [u16; 4]) -> Hresult>(9)(adapter.0, &DXGI_DEVICE, &mut version) };
        let [d, c, b, a] = version;
        let driver = if told >= 0 { format!("{a}.{b}.{c}.{d}") } else { String::new() };
        let mut luid = [0; 8];
        luid.iter_mut().zip(desc.luid.iter().flat_map(|part| part.to_ne_bytes())).for_each(|(to, from)| *to = from);
        (code >= 0 && end > 0).then(|| (String::from_utf16_lossy(&desc.description[..end]), driver, luid))
    }

    /// Is the GPU removed, or the driver restarted?
    pub fn lost(&self) -> bool {
        // SAFETY: GetDeviceRemovedReason.
        unsafe { self.device.method::<unsafe extern "system" fn(*mut c_void) -> Hresult>(39)(self.device.0) != S_OK }
    }

    pub fn fault(&self, what: &str, code: Hresult) -> Fault {
        let lost = if self.lost() { ", the GPU is gone" } else { "" };
        Fault::Gone(format!("{what} ({code:#010x}{lost})"))
    }

    fn supports(&self, codec: Codec, depth: u8) -> bool {
        let (profile, format) = profile(codec, depth);
        let mut yes = 0;
        // SAFETY: CheckVideoDecoderFormat.
        let code = unsafe { self.video.method::<unsafe extern "system" fn(*mut c_void, *const Guid, u32, *mut i32) -> Hresult>(13)(self.video.0, &profile, format, &mut yes) };
        code >= 0 && yes != 0
    }

    pub fn texture(&self, desc: &TextureDesc) -> Result<Com, Hresult> {
        let mut out = null_mut();
        // SAFETY: CreateTexture2D, without initial contents.
        let code = unsafe { self.device.method::<unsafe extern "system" fn(*mut c_void, *const TextureDesc, *const c_void, *mut *mut c_void) -> Hresult>(5)(self.device.0, desc, null(), &mut out) };
        made(code, out)
    }

    /// A picture in ordinary memory, which the GPU can copy to.
    pub fn staging(&self, room: (u32, u32), format: u32) -> Result<Com, Hresult> {
        const STAGING: u32 = 3;
        const CPU_READ: u32 = 0x20000;
        self.texture(&TextureDesc { width: room.0, height: room.1, mips: 1, array: 1, format, samples: [1, 0], usage: STAGING, bind: 0, cpu: CPU_READ, misc: 0 })
    }

    pub fn copy(&self, to: &Com, from: &Com, slice: u32) {
        type Copy = unsafe extern "system" fn(*mut c_void, *mut c_void, u32, u32, u32, u32, *mut c_void, u32, *const c_void);
        // SAFETY: CopySubresourceRegion on the whole surface, and Flush so that it starts.
        unsafe {
            self.context.method::<Copy>(46)(self.context.0, to.0, 0, 0, 0, 0, from.0, slice, null());
            self.context.method::<unsafe extern "system" fn(*mut c_void)>(111)(self.context.0);
        }
    }

    /// Hands a picture in ordinary memory to `take`, or gives false when the GPU is not done with it.
    pub fn mapped(&self, stage: &Com, take: &mut dyn FnMut(&MappedResource)) -> Res<bool> {
        type Map = unsafe extern "system" fn(*mut c_void, *mut c_void, u32, u32, u32, *mut MappedResource) -> Hresult;
        const READ: u32 = 1;
        const DO_NOT_WAIT: u32 = 0x100000;
        let mut mapped = MappedResource { data: null_mut(), row_pitch: 0, depth_pitch: 0 };
        // SAFETY: Map.
        let code = unsafe { self.context.method::<Map>(14)(self.context.0, stage.0, 0, READ, DO_NOT_WAIT, &mut mapped) };
        if code == STILL_DRAWING {
            return Ok(false);
        }
        if code < 0 || mapped.data.is_null() {
            return Err(self.fault("the picture can't be read", code));
        }
        take(&mapped);
        // SAFETY: Unmap.
        unsafe { self.context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, u32)>(15)(self.context.0, stage.0, 0) };
        Ok(true)
    }

    /// False when the GPU is not done with the picture.
    fn read(&self, stage: &Com, needs: &Needs, take: &mut dyn FnMut(Mapped)) -> Res<bool> {
        let row = needs.width as usize * if needs.depth > 8 { 2 } else { 1 };
        let (height, room) = (needs.height as usize, needs.room().1 as usize);
        self.mapped(stage, &mut |mapped| {
            let pitch = mapped.row_pitch as usize;
            if pitch >= row {
                // Chroma starts after all the rows of the surface, also those below the picture.
                // SAFETY: the surface is locked as long as this goes on, and this is how NV12 and P010 are laid out.
                let part = |start: usize, rows: usize| unsafe { std::slice::from_raw_parts(mapped.data.add(start * pitch).cast_const(), (rows - 1) * pitch + row) };
                take(Mapped { luma: part(0, height), chroma: part(room, height / 2), pitch });
            }
        })
    }
}

/// The GPU that was opened last. Opening it takes time, and a channel change must not wait for it.
static OPENED: Mutex<Option<Arc<Device>>> = Mutex::new(None);

pub struct Direct3d(Arc<Device>);

impl Direct3d {
    /// The GPU, if it decodes the format.
    pub fn new(codec: Codec) -> Res<Self> {
        let mut opened = lock(&OPENED);
        let device = match opened.take().filter(|device| !device.lost()) {
            Some(device) => device,
            None => Arc::new(Device::open()?),
        };
        *opened = Some(device.clone());
        drop(opened);
        Self::on(device, codec)
    }

    /// A separate one, which is not shared with anyone and is closed when it is dropped.
    pub fn fresh(codec: Codec) -> Res<Self> {
        Self::on(Arc::new(Device::open()?), codec)
    }

    fn on(device: Arc<Device>, codec: Codec) -> Res<Self> {
        if !device.supports(codec, 8) {
            return Err(Fault::Never(format!("{} does not decode {codec:?}", device.name)));
        }
        Ok(Self(device))
    }
}

pub fn identity() -> Option<(String, String)> {
    let device = Device::open().ok()?;
    Some((device.name.clone(), device.driver.clone()))
}

impl System for Direct3d {
    type Session = Session;
    type Words = Dxva;

    fn name(&self) -> String {
        self.0.name.clone()
    }

    fn driver(&self) -> String {
        self.0.driver.clone()
    }

    fn open(&self, needs: &Needs) -> Res<Session> {
        let device = &self.0;
        let (profile, format) = profile(needs.codec, needs.depth);
        if !device.supports(needs.codec, needs.depth) {
            return Err(Fault::Never(format!("{} does not decode {:?} in {} bits", device.name, needs.codec, needs.depth)));
        }
        let room = needs.room();
        let desc = DecoderDesc { profile, width: needs.width, height: needs.height, format };
        let config = Self::config(device, needs, &desc)?;
        let mut decoder = null_mut();
        // SAFETY: CreateVideoDecoder.
        let code = unsafe { device.video.method::<unsafe extern "system" fn(*mut c_void, *const DecoderDesc, *const DecoderConfig, *mut *mut c_void) -> Hresult>(3)(device.video.0, &desc, &config, &mut decoder) };
        let failed = |what: &str, code: Hresult| match code {
            OUT_OF_MEMORY => Fault::Gone("the GPU's memory is full".into()),
            _ if device.lost() => Fault::Gone(format!("{what} ({code:#010x})")),
            _ => Fault::Never(format!("{what} ({code:#010x})")),
        };
        let decoder = made(code, decoder).map_err(|code| failed("the decoder does not start", code))?;
        const DECODER: u32 = 0x200;
        let texture = device
            .texture(&TextureDesc { width: room.0, height: room.1, mips: 1, array: needs.surfaces, format, samples: [1, 0], usage: 0, bind: DECODER, cpu: 0, misc: 0 })
            .map_err(|code| failed("the surfaces can't be created", code))?;
        const TEXTURE2D: u32 = 1;
        let view = |slice| {
            let desc = ViewDesc { profile, dimension: TEXTURE2D, slice };
            let mut out = null_mut();
            // SAFETY: CreateVideoDecoderOutputView.
            let code = unsafe { device.video.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, *const ViewDesc, *mut *mut c_void) -> Hresult>(7)(device.video.0, texture.0, &desc, &mut out) };
            made(code, out).map_err(|code| failed("the surfaces can't be written to", code))
        };
        let views = (0..needs.surfaces).map(view).collect::<Res<Vec<_>>>()?;
        Ok(Session { device: device.clone(), needs: *needs, format, decoder, texture, views, stages: Default::default(), pool: Pool::default(), splitter: Mutex::default() })
    }
}

impl Direct3d {
    /// The way of accepting the stream as it is: short slice headers, without encryption.
    fn config(device: &Device, needs: &Needs, desc: &DecoderDesc) -> Res<DecoderConfig> {
        let mut count = 0;
        // SAFETY: GetVideoDecoderConfigCount.
        let code = unsafe { device.video.method::<unsafe extern "system" fn(*mut c_void, *const DecoderDesc, *mut u32) -> Hresult>(14)(device.video.0, desc, &mut count) };
        if code < 0 || count == 0 {
            return Err(Fault::Never(format!("{} does not decode {:?} at {}x{}", device.name, needs.codec, needs.width, needs.height)));
        }
        let short = if needs.codec == Codec::H264 { 2 } else { 1 };
        for index in 0..count {
            // SAFETY: only numbers, and GetVideoDecoderConfig fills them in.
            let (code, config) = unsafe {
                let mut config: DecoderConfig = std::mem::zeroed();
                let code = device.video.method::<unsafe extern "system" fn(*mut c_void, *const DecoderDesc, u32, *mut DecoderConfig) -> Hresult>(15)(device.video.0, desc, index, &mut config);
                (code, config)
            };
            if code >= 0 && config.bitstream_raw == short && config.bitstream_encryption == NO_ENCRYPTION {
                return Ok(config);
            }
        }
        Err(Fault::Never(format!("{} does not accept {:?} in any way that we know", device.name, needs.codec)))
    }
}

pub struct Session {
    device: Arc<Device>,
    needs: Needs,
    format: u32,
    decoder: Com,
    texture: Com,
    views: Vec<Com>,
    /// Created when needed, because usually a couple are enough.
    stages: [Mutex<Option<Com>>; STAGES],
    /// Pictures that OpenGL can be given, and what fills them in a certain size, if possible.
    pool: Pool,
    splitter: Mutex<Option<((u32, u32), Option<Splitter>)>>,
}

const PICTURE: u32 = 0;
const MATRIX: u32 = 4;
const CONTROL: u32 = 5;
const BITSTREAM: u32 = 6;

impl Session {
    fn fill(&self, kind: u32, data: &[u8]) -> Res<BufferDesc> {
        let (device, context) = (&self.device, &self.device.decoding);
        let (mut size, mut memory) = (0, null_mut());
        type Get = unsafe extern "system" fn(*mut c_void, *mut c_void, u32, *mut u32, *mut *mut c_void) -> Hresult;
        // SAFETY: GetDecoderBuffer.
        let code = unsafe { context.method::<Get>(7)(context.0, self.decoder.0, kind, &mut size, &mut memory) };
        if code < 0 || memory.is_null() {
            return Err(device.fault("the GPU gives no buffer", code));
        }
        let fits = data.len() <= size as usize;
        // SAFETY: the buffer is at least this large, and ReleaseDecoderBuffer gives it back.
        let code = unsafe {
            if fits {
                std::ptr::copy_nonoverlapping(data.as_ptr(), memory.cast(), data.len());
            }
            context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, u32) -> Hresult>(8)(context.0, self.decoder.0, kind)
        };
        if !fits {
            return Err(Fault::Gone(format!("the picture does not fit in the GPU's buffer, {} of {size} bytes", data.len())));
        }
        if code < 0 {
            return Err(device.fault("the GPU does not accept the buffer", code));
        }
        let macroblocks = if self.needs.codec == Codec::H264 && matches!(kind, CONTROL | BITSTREAM) { self.needs.width * self.needs.height / 256 } else { 0 };
        Ok(BufferDesc {
            kind,
            index: 0,
            offset: 0,
            size: data.len() as u32,
            first_macroblock: 0,
            macroblocks,
            width: 0,
            height: 0,
            stride: 0,
            reserved: 0,
            iv: null_mut(),
            iv_size: 0,
            partial_encryption: 0,
            encrypted: [0; 3],
        })
    }

    fn begin(&self, surface: usize) -> Res<()> {
        let context = &self.device.decoding;
        type Begin = unsafe extern "system" fn(*mut c_void, *mut c_void, *mut c_void, u32, *const c_void) -> Hresult;
        for _ in 0..500 {
            // SAFETY: DecoderBeginFrame, without a key.
            let code = unsafe { context.method::<Begin>(9)(context.0, self.decoder.0, self.views[surface].0, 0, null()) };
            match code {
                PENDING | STILL_DRAWING => std::thread::sleep(Duration::from_millis(1)),
                code if code < 0 => return Err(self.device.fault("the GPU does not start on the picture", code)),
                _ => return Ok(()),
            }
        }
        Err(Fault::Gone("the GPU is busy".into()))
    }
}

impl surfaces::Session for Session {
    fn decode(&self, surface: usize, buffers: &Buffers) -> Res<()> {
        let context = &self.device.decoding;
        let _turn = lock(&self.device.turn);
        self.begin(surface)?;
        let parts = [(PICTURE, Some(&buffers.picture)), (MATRIX, buffers.matrix.as_ref()), (CONTROL, Some(&buffers.control)), (BITSTREAM, Some(&buffers.data))];
        let filled: Res<Vec<_>> = parts.iter().filter_map(|&(kind, data)| Some(self.fill(kind, data?))).collect();
        let submitted = filled.and_then(|list| {
            // SAFETY: SubmitDecoderBuffers.
            let code = unsafe { context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, u32, *const BufferDesc) -> Hresult>(11)(context.0, self.decoder.0, list.len() as u32, list.as_ptr()) };
            if code < 0 { Err(self.device.fault("the GPU does not accept the picture", code)) } else { Ok(()) }
        });
        // The picture must be ended also when something went wrong.
        // SAFETY: DecoderEndFrame.
        let code = unsafe { context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void) -> Hresult>(10)(context.0, self.decoder.0) };
        submitted?;
        if code < 0 { Err(self.device.fault("the GPU does not finish the picture", code)) } else { Ok(()) }
    }

    fn copy(&self, surface: usize, stage: usize) -> Res<()> {
        let mut stage = lock(&self.stages[stage]);
        if stage.is_none() {
            *stage = Some(self.device.staging(self.needs.room(), self.format).map_err(|code| self.device.fault("the memory for the picture can't be created", code))?);
        }
        let _turn = lock(&self.device.turn);
        if let Some(stage) = &*stage {
            self.device.copy(stage, &self.texture, surface as u32);
        }
        Ok(())
    }

    fn show(&self, surface: usize, visible: Visible) -> Result<Arc<dyn Shown>, &'static str> {
        let (device, deep, size) = (&self.device, self.needs.depth > 8, (visible.2, visible.3));
        let shown = self.pool.take(device.luid, &self.needs, visible, |way| Ok(Arc::new(Split::new(device, way, deep, size)?)))?;
        const FAILED: &str = "the GPU could not split up the picture";
        let to = (&*shown.image.sheets as &dyn std::any::Any).downcast_ref::<Split>().ok_or(FAILED)?;
        let mut place = lock(&self.splitter);
        if place.as_ref().is_none_or(|(made_for, _)| *made_for != size) {
            *place = Some((size, Splitter::new(device, self.format, deep, size).ok()));
        }
        let splitter = place.as_ref().and_then(|(_, splitter)| splitter.as_ref()).ok_or(FAILED)?;
        let _turn = lock(&device.turn);
        splitter.run(device, &self.texture, surface as u32, visible, to).map_err(|_| FAILED)?;
        Ok(shown)
    }

    fn note(&self) -> Option<&'static str> {
        super::direct::note(self.device.luid)
    }

    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Res<bool> {
        let stage = lock(&self.stages[stage]);
        self.device.read(stage.as_ref().ok_or("no picture to read")?, &self.needs, take)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// With a real GPU: the name and what it can handle. Without: a clear answer.
    #[test]
    fn direct3d_svarar() {
        for codec in [Codec::H264, Codec::Hevc, Codec::Vp9, Codec::Av1] {
            match Direct3d::new(codec) {
                Ok(system) => println!("{codec:?}: {}, tio bitar: {}", system.name(), system.0.supports(codec, 10)),
                Err(why) => println!("{codec:?}: {}", why.why()),
            }
        }
    }

    /// The path from the GPU's surface to ordinary memory, with known contents.
    #[test]
    fn ytan_gar_att_lasa() {
        let device = match Device::open() {
            Ok(device) => device,
            Err(why) => return println!("provas inte: {}", why.why()),
        };
        println!("{}", device.name);
        for (depth, format) in [(8, NV12), (10, P010)] {
            let needs = Needs { codec: Codec::H264, depth, width: 48, height: 34, surfaces: 1 };
            let room = needs.room();
            const CPU_READ_WRITE: u32 = 0x30000;
            let from = device.texture(&TextureDesc { width: room.0, height: room.1, mips: 1, array: 1, format, samples: [1, 0], usage: 3, bind: 0, cpu: CPU_READ_WRITE, misc: 0 });
            let (from, to) = match (from, device.staging(room, format)) {
                (Ok(from), Ok(to)) => (from, to),
                (Err(code), _) | (_, Err(code)) => {
                    println!("{depth} bitar provas inte: {code:#010x}");
                    continue;
                }
            };
            let mut mapped = MappedResource { data: null_mut(), row_pitch: 0, depth_pitch: 0 };
            let size = if depth > 8 { 2 } else { 1 };
            // SAFETY: Map for writing, the whole surface, and Unmap.
            unsafe {
                let code = device.context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, u32, u32, u32, *mut MappedResource) -> Hresult>(14)(device.context.0, from.0, 0, 2, 0, &mut mapped);
                assert_eq!(code, S_OK);
                for y in 0..room.1 as usize * 3 / 2 {
                    for x in 0..room.0 as usize * size {
                        mapped.data.add(y * mapped.row_pitch as usize + x).write((y * 7 + x) as u8);
                    }
                }
                device.context.method::<unsafe extern "system" fn(*mut c_void, *mut c_void, u32)>(15)(device.context.0, from.0, 0);
            }
            device.copy(&to, &from, 0);
            let mut checked = 0;
            let mut check = |m: Mapped| {
                for (part, first, rows) in [(m.luma, 0, 34), (m.chroma, room.1 as usize, 17)] {
                    for y in 0..rows {
                        for x in 0..48 * size {
                            assert_eq!(part[y * m.pitch + x], ((first + y) * 7 + x) as u8, "{depth} bitar, {x} {y}");
                            checked += 1;
                        }
                    }
                }
            };
            while !device.read(&to, &needs, &mut check).unwrap_or_else(|why| panic!("{}", why.why())) {
                std::thread::sleep(Duration::from_millis(1));
            }
            assert_eq!(checked, 48 * size * 51);
            println!("{depth} bitar: rätt");
        }
    }
}
