//! The calls to VideoToolbox, CoreMedia and CoreVideo.
use super::{Buffer, Codec, DROPPED, Heard, Shape, System};
use crate::apple::Object;
use crate::video::Sampling;
use std::ffi::{c_int, c_void};
use std::ptr::{null, null_mut};

/// An object from the system, or null.
type Raw = *const c_void;

/// CMTime, which Apple packs to four bytes.
#[repr(C, packed(4))]
#[derive(Clone, Copy)]
struct Time {
    value: i64,
    scale: i32,
    flags: u32,
    epoch: i64,
}

#[repr(C)]
struct Callback {
    run: unsafe extern "C" fn(*mut c_void, *mut c_void, i32, u32, Raw, Time, Time),
    context: *mut c_void,
}

#[link(name = "VideoToolbox", kind = "framework")]
unsafe extern "C" {
    static kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder: Raw;
    static kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder: Raw;
    static kVTDecompressionPropertyKey_FieldMode: Raw;
    static kVTDecompressionProperty_FieldMode_BothFields: Raw;
    fn VTDecompressionSessionCreate(allocator: Raw, format: Raw, decoder: Raw, image: Raw, callback: *const Callback, out: *mut Raw) -> i32;
    fn VTDecompressionSessionInvalidate(session: Raw);
    fn VTDecompressionSessionDecodeFrame(session: Raw, sample: Raw, flags: u32, frame: *mut c_void, info: *mut u32) -> i32;
    fn VTDecompressionSessionCanAcceptFormatDescription(session: Raw, format: Raw) -> u8;
    fn VTDecompressionSessionWaitForAsynchronousFrames(session: Raw) -> i32;
    fn VTSessionSetProperty(session: Raw, key: Raw, value: Raw) -> i32;
    fn VTSessionCopyProperty(session: Raw, key: Raw, allocator: Raw, out: *mut Raw) -> i32;
}

#[link(name = "CoreMedia", kind = "framework")]
unsafe extern "C" {
    fn CMVideoFormatDescriptionCreateFromH264ParameterSets(allocator: Raw, count: usize, sets: *const *const u8, sizes: *const usize, length: c_int, out: *mut Raw) -> i32;
    fn CMVideoFormatDescriptionCreateFromHEVCParameterSets(allocator: Raw, count: usize, sets: *const *const u8, sizes: *const usize, length: c_int, more: Raw, out: *mut Raw) -> i32;
    static kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms: Raw;
    fn CMVideoFormatDescriptionCreate(allocator: Raw, codec: u32, width: i32, height: i32, extensions: Raw, out: *mut Raw) -> i32;
    fn CMBlockBufferCreateWithMemoryBlock(allocator: Raw, memory: *mut c_void, length: usize, inner: Raw, source: Raw, offset: usize, size: usize, flags: u32, out: *mut Raw) -> i32;
    fn CMBlockBufferReplaceDataBytes(from: *const c_void, to: Raw, offset: usize, length: usize) -> i32;
    fn CMSampleBufferCreateReady(allocator: Raw, data: Raw, format: Raw, samples: isize, times: isize, time: Raw, sizes: isize, size: *const usize, out: *mut Raw) -> i32;
}

#[link(name = "CoreVideo", kind = "framework")]
unsafe extern "C" {
    static kCVPixelBufferPixelFormatTypeKey: Raw;
    static kCVPixelBufferIOSurfacePropertiesKey: Raw;
    static kCVPixelBufferMetalCompatibilityKey: Raw;
    fn CVPixelBufferLockBaseAddress(buffer: Raw, flags: u64) -> i32;
    fn CVPixelBufferUnlockBaseAddress(buffer: Raw, flags: u64) -> i32;
    #[cfg(target_os = "macos")]
    fn CVPixelBufferGetIOSurface(buffer: Raw) -> Raw;
    fn CVPixelBufferGetWidth(buffer: Raw) -> usize;
    fn CVPixelBufferGetHeight(buffer: Raw) -> usize;
    fn CVPixelBufferGetHeightOfPlane(buffer: Raw, plane: usize) -> usize;
    fn CVPixelBufferGetBytesPerRowOfPlane(buffer: Raw, plane: usize) -> usize;
    fn CVPixelBufferGetBaseAddressOfPlane(buffer: Raw, plane: usize) -> *mut u8;
}

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    static kCFBooleanTrue: Raw;
    static kCFTypeDictionaryKeyCallBacks: c_void;
    static kCFTypeDictionaryValueCallBacks: c_void;
    fn CFRetain(object: Raw) -> Raw;
    fn CFDataCreate(allocator: Raw, bytes: *const u8, length: std::ffi::c_long) -> Raw;
    fn CFStringCreateWithBytes(allocator: Raw, bytes: *const u8, length: std::ffi::c_long, encoding: u32, external: u8) -> Raw;
    fn CFBooleanGetValue(value: Raw) -> u8;
    fn CFNumberCreate(allocator: Raw, kind: isize, value: *const c_void) -> Raw;
    fn CFDictionaryCreate(allocator: Raw, keys: *const Raw, values: *const Raw, count: isize, on_keys: *const c_void, on_values: *const c_void) -> Raw;
}

/// Memory that could not be had, kCMBlockBufferStructureAllocationFailedErr.
const NO_MEMORY: i32 = -12700;
/// kCFNumberSInt32Type.
const INT: isize = 3;
/// kVTDecodeFrame_EnableAsynchronousDecompression.
const ASYNC: u32 = 1;
/// kVTDecodeInfo_FrameDropped.
const SKIPPED: u32 = 1 << 1;
/// kCMBlockBufferAssureMemoryNowFlag.
const NOW: u32 = 1;
const READ_ONLY: u64 = 1;

/// A CVPixelBuffer with two planes.
pub struct Image(Object);

impl Image {
    #[cfg(test)]
    pub(crate) fn new(buffer: Object) -> Self {
        Self(buffer)
    }

    pub fn raw(&self) -> Raw {
        self.0.0
    }

    /// The surface the GPU knows, as long as the picture lives.
    #[cfg(target_os = "macos")]
    pub fn surface(&self) -> Option<Raw> {
        // SAFETY: the buffer is alive.
        Some(unsafe { CVPixelBufferGetIOSurface(self.raw()) }).filter(|surface| !surface.is_null())
    }
}

impl Buffer for Image {
    fn size(&self) -> (usize, usize) {
        // SAFETY: the buffer is alive.
        unsafe { (CVPixelBufferGetWidth(self.raw()), CVPixelBufferGetHeight(self.raw())) }
    }

    fn read(&self, plane: usize, f: &mut dyn FnMut(&[u8], usize)) -> bool {
        // SAFETY: the memory is valid while the buffer is locked, and is as large as
        // the system says. No one writes to a finished picture.
        unsafe {
            if CVPixelBufferLockBaseAddress(self.raw(), READ_ONLY) != 0 {
                return false;
            }
            let start = CVPixelBufferGetBaseAddressOfPlane(self.raw(), plane);
            let stride = CVPixelBufferGetBytesPerRowOfPlane(self.raw(), plane);
            if !start.is_null() {
                f(std::slice::from_raw_parts(start, stride * CVPixelBufferGetHeightOfPlane(self.raw(), plane)), stride);
            }
            CVPixelBufferUnlockBaseAddress(self.raw(), READ_ONLY);
            !start.is_null()
        }
    }
}

pub struct Session {
    raw: Object,
    /// Where the answers go. Dropped when the session is closed.
    heard: *mut Heard<Image>,
}

// SAFETY: the session may be used from any thread, and `heard` is
// `Send` and `Sync`.
unsafe impl Send for Session {}

impl Session {
    /// Is it decoded by hardware, or by the system's software?
    pub fn card(&self) -> bool {
        let mut out = null();
        // SAFETY: the session is alive, and the answer is a CFBoolean that is ours.
        unsafe {
            let code = VTSessionCopyProperty(self.raw.0, kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder, null(), &mut out);
            Object::new(out).is_some_and(|value| code == 0 && CFBooleanGetValue(value.0) != 0)
        }
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        // SAFETY: after the wait and Invalidate no more answers come, so `heard`
        // is not used anymore.
        unsafe {
            VTDecompressionSessionWaitForAsynchronousFrames(self.raw.0);
            VTDecompressionSessionInvalidate(self.raw.0);
            drop(Box::from_raw(self.heard));
        }
    }
}

unsafe extern "C" fn heard(context: *mut c_void, number: *mut c_void, code: i32, info: u32, image: Raw, _: Time, _: Time) {
    // SAFETY: `context` lives as long as the session does, and the picture during
    // the call. We take our own share in it.
    let (heard, image) = unsafe { (&*context.cast::<Heard<Image>>(), if image.is_null() { None } else { Object::new(CFRetain(image)) }) };
    let result = match image {
        _ if code != 0 => Err(code),
        Some(image) if info & SKIPPED == 0 => Ok(Image(image)),
        _ => Err(DROPPED),
    };
    heard(number as usize, result);
}

/// The answer when the code is zero and there is an object.
fn made(code: i32, out: Raw) -> Result<Object, i32> {
    match Object::new(out) {
        Some(object) if code == 0 => Ok(object),
        _ => Err(if code == 0 { NO_MEMORY } else { code }),
    }
}

fn dictionary(entries: &[(Raw, Raw)]) -> Result<Object, i32> {
    let (keys, values): (Vec<Raw>, Vec<Raw>) = entries.iter().copied().unzip();
    // SAFETY: the lists are equally long, and the dictionary takes its own shares in everything.
    let raw = unsafe {
        CFDictionaryCreate(null(), keys.as_ptr(), values.as_ptr(), keys.len() as isize, &raw const kCFTypeDictionaryKeyCallBacks, &raw const kCFTypeDictionaryValueCallBacks)
    };
    made(0, raw)
}

/// Two planes, with the two chroma components interleaved in the second.
fn kind(shape: &Shape) -> u32 {
    let name = match (shape.sampling == Sampling::C422, shape.depth > 8, shape.full) {
        (false, false, false) => b"420v",
        (false, false, true) => b"420f",
        (false, true, false) => b"x420",
        (false, true, true) => b"xf20",
        (true, false, false) => b"422v",
        (true, false, true) => b"422f",
        (true, true, false) => b"x422",
        (true, true, true) => b"xf22",
    };
    u32::from_be_bytes(*name)
}

const ASCII: u32 = 0x600;

/// VP9 and AV1 are described with the box they have in an MP4 file.
fn boxed(codec: &[u8; 4], name: &[u8; 4], shape: &Shape, record: &[u8]) -> Result<Object, i32> {
    let mut out = null();
    // SAFETY: the contents are copied, and the dictionaries take their own shares in everything.
    let code = unsafe {
        let data = made(0, CFDataCreate(null(), record.as_ptr(), record.len() as std::ffi::c_long))?;
        let name = made(0, CFStringCreateWithBytes(null(), name.as_ptr(), 4, ASCII, 0))?;
        let atoms = dictionary(&[(name.0, data.0)])?;
        let all = dictionary(&[(kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms, atoms.0)])?;
        let (_, _, width, height) = shape.visible;
        CMVideoFormatDescriptionCreate(null(), u32::from_be_bytes(*codec), width as i32, height as i32, all.0, &mut out)
    };
    made(code, out)
}

/// VP9 and AV1 are supplements the program must ask for. The function exists from macOS 11 and
/// iOS 26.2, so it must not be linked. Done once per format.
fn supplement(codec: Codec) {
    use std::sync::Once;
    static DONE: [Once; 2] = [const { Once::new() }; 2];
    let (once, name) = match codec {
        Codec::Vp9 => (&DONE[0], b"vp09"),
        Codec::Av1 => (&DONE[1], b"av01"),
        _ => return,
    };
    once.call_once(|| {
        let Some(library) = crate::library::open(&[c"/System/Library/Frameworks/VideoToolbox.framework/VideoToolbox"]) else { return };
        // SAFETY: the function has that type in VTUtilities.h, and the library is never closed.
        unsafe {
            if let Ok(ask) = crate::library::find(library, c"VTRegisterSupplementalVideoDecoderIfAvailable") {
                std::mem::transmute::<*mut c_void, unsafe extern "C" fn(u32)>(ask)(u32::from_be_bytes(*name));
            }
        }
    });
}

#[derive(Default)]
pub struct VideoToolbox;

impl System for VideoToolbox {
    type Buffer = Image;
    type Description = Object;
    type Session = Session;

    fn describe(&self, codec: Codec, shape: &Shape, sets: &[&[u8]]) -> Result<Object, i32> {
        supplement(codec);
        let record = sets.first().copied().unwrap_or_default();
        match codec {
            Codec::Vp9 => return boxed(b"vp09", b"vpcC", shape, record),
            Codec::Av1 => return boxed(b"av01", b"av1C", shape, record),
            Codec::H264 | Codec::Hevc => {}
        }
        let starts: Vec<*const u8> = sets.iter().map(|s| s.as_ptr()).collect();
        let sizes: Vec<usize> = sets.iter().map(|s| s.len()).collect();
        let mut out = null();
        // SAFETY: the lists are valid during the call, and the contents are copied.
        let code = unsafe {
            match codec {
                Codec::H264 => CMVideoFormatDescriptionCreateFromH264ParameterSets(null(), sets.len(), starts.as_ptr(), sizes.as_ptr(), 4, &mut out),
                Codec::Hevc => CMVideoFormatDescriptionCreateFromHEVCParameterSets(null(), sets.len(), starts.as_ptr(), sizes.as_ptr(), 4, null(), &mut out),
                Codec::Vp9 | Codec::Av1 => unreachable!("already done"),
            }
        };
        made(code, out)
    }

    fn open(&self, description: &Object, shape: &Shape, card: bool, to: Heard<Image>) -> Result<Session, i32> {
        let format = kind(shape);
        // SAFETY: all objects are alive during the calls. `to` lives until the session
        // is closed, or is dropped here if it was never opened.
        unsafe {
            let format = made(0, CFNumberCreate(null(), INT, (&raw const format).cast()))?;
            let image = dictionary(&[
                (kCVPixelBufferPixelFormatTypeKey, format.0),
                (kCVPixelBufferIOSurfacePropertiesKey, dictionary(&[])?.0),
                (kCVPixelBufferMetalCompatibilityKey, kCFBooleanTrue),
            ])?;
            let decoder = if card { Some(dictionary(&[(kVTVideoDecoderSpecification_RequireHardwareAcceleratedVideoDecoder, kCFBooleanTrue)])?) } else { None };
            let to = Box::into_raw(Box::new(to));
            let callback = Callback { run: heard, context: to.cast() };
            let mut out = null();
            let code = VTDecompressionSessionCreate(null(), description.0, decoder.as_ref().map_or(null(), |d| d.0), image.0, &callback, &mut out);
            let raw = match made(code, out) {
                Ok(raw) => raw,
                Err(code) => {
                    drop(Box::from_raw(to));
                    return Err(code);
                }
            };
            // Both fields must be left as they are; we separate them ourselves. That is
            // the default anyway, so it does not matter if the hardware lacks the option.
            VTSessionSetProperty(raw.0, kVTDecompressionPropertyKey_FieldMode, kVTDecompressionProperty_FieldMode_BothFields);
            Ok(Session { raw, heard: to })
        }
    }

    fn accepts(&self, session: &Session, description: &Object) -> bool {
        // SAFETY: both are alive.
        unsafe { VTDecompressionSessionCanAcceptFormatDescription(session.raw.0, description.0) != 0 }
    }

    fn decode(&self, session: &Session, description: &Object, sample: &[u8], number: usize) -> Result<(), i32> {
        let size = sample.len();
        // SAFETY: the contents are copied to the system's own memory, which is equally
        // large, and the system takes its own shares in what it needs afterwards.
        unsafe {
            let mut out = null();
            let code = CMBlockBufferCreateWithMemoryBlock(null(), null_mut(), size, null(), null(), 0, size, NOW, &mut out);
            let block = made(code, out)?;
            match CMBlockBufferReplaceDataBytes(sample.as_ptr().cast(), block.0, 0, size) {
                0 => {}
                code => return Err(code),
            }
            let mut out = null();
            let code = CMSampleBufferCreateReady(null(), block.0, description.0, 1, 0, null(), 1, &size, &mut out);
            let ready = made(code, out)?;
            match VTDecompressionSessionDecodeFrame(session.raw.0, ready.0, ASYNC, number as *mut c_void, null_mut()) {
                0 => Ok(()),
                code => Err(code),
            }
        }
    }
}
