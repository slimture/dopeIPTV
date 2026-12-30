//! The picture as a CVPixelBuffer, for picture-in-picture and other parts of the system that show
//! pictures themselves. Made without the GPU, which an app in the background may not use.
use super::Object;
use crate::video::toolbox::{Buffer, Surface, system::Image};
use crate::video::{Colour, Matrix, Picture, Pixels, Primaries, Samples, Sampling, Transfer};
use std::ffi::c_void;
use std::ptr::null;
use std::sync::Arc;

type Raw = *const c_void;

#[link(name = "CoreVideo", kind = "framework")]
unsafe extern "C" {
    static kCVPixelBufferIOSurfacePropertiesKey: Raw;
    static kCVImageBufferYCbCrMatrixKey: Raw;
    static kCVImageBufferYCbCrMatrix_ITU_R_601_4: Raw;
    static kCVImageBufferYCbCrMatrix_ITU_R_709_2: Raw;
    static kCVImageBufferYCbCrMatrix_ITU_R_2020: Raw;
    static kCVImageBufferColorPrimariesKey: Raw;
    static kCVImageBufferColorPrimaries_ITU_R_709_2: Raw;
    static kCVImageBufferColorPrimaries_ITU_R_2020: Raw;
    static kCVImageBufferColorPrimaries_P3_D65: Raw;
    static kCVImageBufferTransferFunctionKey: Raw;
    static kCVImageBufferTransferFunction_ITU_R_709_2: Raw;
    static kCVImageBufferTransferFunction_SMPTE_ST_2084_PQ: Raw;
    static kCVImageBufferTransferFunction_ITU_R_2100_HLG: Raw;
    fn CVPixelBufferCreate(allocator: Raw, width: usize, height: usize, format: u32, attributes: Raw, out: *mut Raw) -> i32;
    fn CVPixelBufferLockBaseAddress(buffer: Raw, flags: u64) -> i32;
    fn CVPixelBufferUnlockBaseAddress(buffer: Raw, flags: u64) -> i32;
    fn CVPixelBufferGetBytesPerRowOfPlane(buffer: Raw, plane: usize) -> usize;
    fn CVPixelBufferGetHeightOfPlane(buffer: Raw, plane: usize) -> usize;
    fn CVPixelBufferGetBaseAddressOfPlane(buffer: Raw, plane: usize) -> *mut u8;
    fn CVBufferSetAttachment(buffer: Raw, key: Raw, value: Raw, mode: u32);
}

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    static kCFTypeDictionaryKeyCallBacks: c_void;
    static kCFTypeDictionaryValueCallBacks: c_void;
    fn CFRetain(object: Raw) -> Raw;
    fn CFDictionaryCreate(allocator: Raw, keys: *const Raw, values: *const Raw, count: isize, on_keys: Raw, on_values: Raw) -> Raw;
}

/// The chip's own surface when possible, otherwise a copy in eight or ten bits.
pub fn buffer(picture: &Arc<Picture>) -> Option<Object> {
    // The system does not know the colors of Dolby Vision profile 5, so it becomes ordinary HDR first.
    if !picture.is_odd()
        && let Pixels::Card { owner, .. } = &picture.pixels
        && let Some(surface) = owner.any().downcast_ref::<Surface<Image>>()
        && surface.buffer.size() == (picture.format.width, picture.format.height)
    {
        // SAFETY: the surface lives as long as the picture does, and we take a share of our own.
        let buffer = Object::new(unsafe { CFRetain(surface.buffer.raw()) })?;
        // The chip marks the surface with what the stream says, even when it is wrong.
        mark(&buffer, picture.format.colours());
        return Some(buffer);
    }
    let fits = |p: &Picture| !p.is_odd() && matches!(p.format.sampling, Sampling::C420 | Sampling::C422) && matches!(p.format.depth, (8, 8) | (10, 10)) && p.format.colours().matrix != Matrix::Rgb;
    if fits(picture) { copy(picture) } else { copy(&picture.plain()) }
}

fn copy(picture: &Picture) -> Option<Object> {
    let format = &picture.format;
    let deep = format.depth.0 > 8;
    let kind = match (format.sampling, deep, format.colour.full_range) {
        (Sampling::C422, false, false) => b"422v",
        (Sampling::C422, false, true) => b"422f",
        (Sampling::C422, true, false) => b"x422",
        (Sampling::C422, true, true) => b"xf22",
        (_, false, false) => b"420v",
        (_, false, true) => b"420f",
        (_, true, false) => b"x420",
        (_, true, true) => b"xf20",
    };
    // SAFETY: everything lives during the calls, and every row is written within the plane's memory.
    unsafe {
        let (keys, values) = (&raw const kCFTypeDictionaryKeyCallBacks, &raw const kCFTypeDictionaryValueCallBacks);
        let empty = Object::new(CFDictionaryCreate(null(), null(), null(), 0, keys, values))?;
        let attributes = Object::new(CFDictionaryCreate(null(), &kCVPixelBufferIOSurfacePropertiesKey, &empty.0, 1, keys, values))?;
        let mut out = null();
        let code = CVPixelBufferCreate(null(), format.width, format.height, u32::from_be_bytes(*kind), attributes.0, &mut out);
        let buffer = Object::new(out).filter(|_| code == 0)?;
        if CVPixelBufferLockBaseAddress(buffer.0, 0) != 0 {
            return None;
        }
        for n in 0..2 {
            let (start, stride) = (CVPixelBufferGetBaseAddressOfPlane(buffer.0, n), CVPixelBufferGetBytesPerRowOfPlane(buffer.0, n));
            if start.is_null() {
                CVPixelBufferUnlockBaseAddress(buffer.0, 0);
                return None;
            }
            let plane = std::slice::from_raw_parts_mut(start, stride * CVPixelBufferGetHeightOfPlane(buffer.0, n));
            if n == 0 { fill(plane, stride, picture, &[0]) } else { fill(plane, stride, picture, &[1, 2]) }
        }
        CVPixelBufferUnlockBaseAddress(buffer.0, 0);
        mark(&buffer, format.colours());
        Some(buffer)
    }
}

/// Tells the system how the colors are to be shown.
fn mark(buffer: &Object, colour: Colour) {
    // SAFETY: everything lives during the calls, and the marking is thread-safe.
    unsafe {
        let matrix = match colour.matrix {
            Matrix::Bt601 => kCVImageBufferYCbCrMatrix_ITU_R_601_4,
            Matrix::Bt2020 => kCVImageBufferYCbCrMatrix_ITU_R_2020,
            _ => kCVImageBufferYCbCrMatrix_ITU_R_709_2,
        };
        let primaries = match colour.primaries {
            Primaries::Bt2020 => kCVImageBufferColorPrimaries_ITU_R_2020,
            Primaries::P3 => kCVImageBufferColorPrimaries_P3_D65,
            _ => kCVImageBufferColorPrimaries_ITU_R_709_2,
        };
        let transfer = match colour.transfer {
            Transfer::Pq => kCVImageBufferTransferFunction_SMPTE_ST_2084_PQ,
            Transfer::Hlg => kCVImageBufferTransferFunction_ITU_R_2100_HLG,
            Transfer::Sdr => kCVImageBufferTransferFunction_ITU_R_709_2,
        };
        for (key, value) in [(kCVImageBufferYCbCrMatrixKey, matrix), (kCVImageBufferColorPrimariesKey, primaries), (kCVImageBufferTransferFunctionKey, transfer)] {
            // 1: follows along when the buffer is copied.
            CVBufferSetAttachment(buffer.0, key, value, 1);
        }
    }
}

/// The picture's planes interleaved. Ten bits are at the top of each word.
fn fill(out: &mut [u8], stride: usize, picture: &Picture, planes: &[usize]) {
    for (part, &plane) in planes.iter().enumerate() {
        let view = picture.plane(plane);
        for (y, row) in out.chunks_mut(stride.max(1)).take(view.height).enumerate() {
            let from = y * view.stride..y * view.stride + view.width;
            match view.samples {
                Samples::U8(samples) => row.iter_mut().skip(part).step_by(planes.len()).zip(&samples[from]).for_each(|(o, &v)| *o = v),
                Samples::U16(samples) => {
                    let points = row.chunks_exact_mut(2).skip(part).step_by(planes.len());
                    points.zip(&samples[from]).for_each(|(o, &v)| o.copy_from_slice(&(v << 6).to_le_bytes()));
                }
            }
        }
    }
}

/// Is the buffer marked with the usual matrix for small pictures, and nothing else?
#[cfg(test)]
pub(crate) fn marked_601(buffer: &Object) -> bool {
    #[link(name = "CoreVideo", kind = "framework")]
    unsafe extern "C" {
        fn CVBufferCopyAttachment(buffer: Raw, key: Raw, mode: *mut u32) -> Raw;
    }
    #[link(name = "CoreFoundation", kind = "framework")]
    unsafe extern "C" {
        fn CFEqual(a: Raw, b: Raw) -> u8;
    }
    // SAFETY: the buffer is alive, and the answer is ours to release.
    unsafe {
        let found = Object::new(CVBufferCopyAttachment(buffer.0, kCVImageBufferYCbCrMatrixKey, std::ptr::null_mut()));
        found.is_some_and(|f| CFEqual(f.0, kCVImageBufferYCbCrMatrix_ITU_R_601_4) != 0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::video::toolbox::Shape;
    use crate::video::{Kind, Memory, Plane, VideoFormat};

    #[test]
    fn samma_punkter_i_systemets_buffert() {
        for (sampling, depth) in [(Sampling::C420, 8), (Sampling::C420, 10), (Sampling::C422, 8), (Sampling::C422, 10)] {
            let format = VideoFormat { width: 358, height: 202, sampling, depth: (depth, depth), ..VideoFormat::default() };
            let value = |n: usize, plane: usize| (n * 7919 + plane * 31) % (1 << depth);
            let made = |plane: usize| {
                let (w, h) = format.plane(plane);
                (0..w * h).map(move |n| value(n, plane))
            };
            let stride = |plane: usize| format.plane(plane).0;
            let pixels: Pixels = if depth == 8 {
                [0, 1, 2].map(|p| Plane { data: made(p).map(|v| v as u8).collect::<Vec<_>>(), stride: stride(p) }).into()
            } else {
                [0, 1, 2].map(|p| Plane { data: made(p).map(|v| v as u16).collect::<Vec<_>>(), stride: stride(p) }).into()
            };
            let picture = Arc::new(Picture { format, kind: Kind::I, pixels, pts: None, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None });
            let size = (358, 202);
            let shape = Shape { coded: size, visible: (0, 0, 358, 202), sampling, depth, full: false };
            let surface = Surface::new(Image::new(buffer(&picture).unwrap()), shape).unwrap();
            for plane in 0..3 {
                let got: Vec<usize> = match surface.plane(plane).samples {
                    Samples::U8(s) => s.iter().map(|&v| v.into()).collect(),
                    Samples::U16(s) => s.iter().map(|&v| v.into()).collect(),
                };
                assert!(got.into_iter().eq(made(plane)), "{sampling:?} {depth} plan {plane}");
            }
        }
    }
}
