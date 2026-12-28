//! Anropen till VideoToolbox, CoreMedia och CoreVideo.
use super::{Buffer, Codec, DROPPED, Heard, Shape, System};
use crate::apple::Object;
use crate::video::Sampling;
use std::ffi::{c_int, c_void};
use std::ptr::{null, null_mut};

/// Ett objekt från systemet, eller noll.
type Raw = *const c_void;

/// CMTime, som Apple packar till fyra byte.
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

/// Minne som inte gick att få, kCMBlockBufferStructureAllocationFailedErr.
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

/// En CVPixelBuffer med två plan.
pub struct Image(Object);

impl Image {
    #[cfg(test)]
    pub(crate) fn new(buffer: Object) -> Self {
        Self(buffer)
    }

    pub fn raw(&self) -> Raw {
        self.0.0
    }

    /// Ytan som kortet känner till, så länge bilden lever.
    #[cfg(target_os = "macos")]
    pub fn surface(&self) -> Option<Raw> {
        // SAFETY: bufferten lever.
        Some(unsafe { CVPixelBufferGetIOSurface(self.raw()) }).filter(|surface| !surface.is_null())
    }
}

impl Buffer for Image {
    fn size(&self) -> (usize, usize) {
        // SAFETY: bufferten lever.
        unsafe { (CVPixelBufferGetWidth(self.raw()), CVPixelBufferGetHeight(self.raw())) }
    }

    fn read(&self, plane: usize, f: &mut dyn FnMut(&[u8], usize)) -> bool {
        // SAFETY: minnet gäller medan bufferten är låst, och är så stort som
        // systemet säger. Ingen skriver i en färdig bild.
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
    /// Det som svaren går till. Släpps när sessionen är stängd.
    heard: *mut Heard<Image>,
}

// SAFETY: sessionen får användas från vilken tråd som helst, och `heard` är
// `Send` och `Sync`.
unsafe impl Send for Session {}

impl Session {
    /// Avkodas det av en krets, eller av systemets programvara?
    pub fn card(&self) -> bool {
        let mut out = null();
        // SAFETY: sessionen lever, och svaret är en CFBoolean som är vår.
        unsafe {
            let code = VTSessionCopyProperty(self.raw.0, kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder, null(), &mut out);
            Object::new(out).is_some_and(|value| code == 0 && CFBooleanGetValue(value.0) != 0)
        }
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        // SAFETY: efter väntan och Invalidate kommer inga fler svar, så `heard`
        // används inte mer.
        unsafe {
            VTDecompressionSessionWaitForAsynchronousFrames(self.raw.0);
            VTDecompressionSessionInvalidate(self.raw.0);
            drop(Box::from_raw(self.heard));
        }
    }
}

unsafe extern "C" fn heard(context: *mut c_void, number: *mut c_void, code: i32, info: u32, image: Raw, _: Time, _: Time) {
    // SAFETY: `context` lever så länge sessionen gör det, och bilden under
    // anropet. Vi tar en egen andel i den.
    let (heard, image) = unsafe { (&*context.cast::<Heard<Image>>(), if image.is_null() { None } else { Object::new(CFRetain(image)) }) };
    let result = match image {
        _ if code != 0 => Err(code),
        Some(image) if info & SKIPPED == 0 => Ok(Image(image)),
        _ => Err(DROPPED),
    };
    heard(number as usize, result);
}

/// Svaret när koden är noll och det finns ett objekt.
fn made(code: i32, out: Raw) -> Result<Object, i32> {
    match Object::new(out) {
        Some(object) if code == 0 => Ok(object),
        _ => Err(if code == 0 { NO_MEMORY } else { code }),
    }
}

fn dictionary(entries: &[(Raw, Raw)]) -> Result<Object, i32> {
    let (keys, values): (Vec<Raw>, Vec<Raw>) = entries.iter().copied().unzip();
    // SAFETY: listorna är lika långa, och ordboken tar egna andelar i allt.
    let raw = unsafe {
        CFDictionaryCreate(null(), keys.as_ptr(), values.as_ptr(), keys.len() as isize, &raw const kCFTypeDictionaryKeyCallBacks, &raw const kCFTypeDictionaryValueCallBacks)
    };
    made(0, raw)
}

/// Två plan, med de två färgerna om vartannat i det andra.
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

/// VP9 och AV1 beskrivs med rutan som de har i en MP4-fil.
fn boxed(codec: &[u8; 4], name: &[u8; 4], shape: &Shape, record: &[u8]) -> Result<Object, i32> {
    let mut out = null();
    // SAFETY: innehållet kopieras, och ordböckerna tar egna andelar i allt.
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

/// VP9 och AV1 är tillägg som programmet måste be om. Funktionen finns från macOS 11 och
/// iOS 26.2, så den får inte länkas. Görs en gång per format.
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
        // SAFETY: funktionen har den typen i VTUtilities.h, och biblioteket stängs aldrig.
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
        // SAFETY: listorna gäller under anropet, och innehållet kopieras.
        let code = unsafe {
            match codec {
                Codec::H264 => CMVideoFormatDescriptionCreateFromH264ParameterSets(null(), sets.len(), starts.as_ptr(), sizes.as_ptr(), 4, &mut out),
                Codec::Hevc => CMVideoFormatDescriptionCreateFromHEVCParameterSets(null(), sets.len(), starts.as_ptr(), sizes.as_ptr(), 4, null(), &mut out),
                Codec::Vp9 | Codec::Av1 => unreachable!("redan klart"),
            }
        };
        made(code, out)
    }

    fn open(&self, description: &Object, shape: &Shape, card: bool, to: Heard<Image>) -> Result<Session, i32> {
        let format = kind(shape);
        // SAFETY: alla objekt lever under anropen. `to` lever tills sessionen
        // är stängd, eller släpps här om den aldrig öppnades.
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
            // Båda fälten ska vara kvar som de är; vi flätar isär själva. Det är
            // det vanliga ändå, så det gör inget om kretsen inte har valet.
            VTSessionSetProperty(raw.0, kVTDecompressionPropertyKey_FieldMode, kVTDecompressionProperty_FieldMode_BothFields);
            Ok(Session { raw, heard: to })
        }
    }

    fn accepts(&self, session: &Session, description: &Object) -> bool {
        // SAFETY: båda lever.
        unsafe { VTDecompressionSessionCanAcceptFormatDescription(session.raw.0, description.0) != 0 }
    }

    fn decode(&self, session: &Session, description: &Object, sample: &[u8], number: usize) -> Result<(), i32> {
        let size = sample.len();
        // SAFETY: innehållet kopieras till systemets eget minne, som är lika
        // stort, och systemet tar egna andelar i det som det behöver efteråt.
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
