//! The small part of CoreFoundation and CoreText that is needed on macOS, iOS and tvOS.
pub mod objc;
pub mod pixels;

use std::ffi::{CStr, c_char, c_long, c_void};
use std::path::PathBuf;
use std::ptr::null;

#[repr(C)]
struct Range {
    start: c_long,
    length: c_long,
}

#[link(name = "CoreFoundation", kind = "framework")]
unsafe extern "C" {
    fn CFRelease(object: *const c_void);
    fn CFStringCreateWithBytes(allocator: *const c_void, bytes: *const u8, size: c_long, encoding: u32, external: u8) -> *const c_void;
    fn CFStringGetCString(text: *const c_void, out: *mut c_char, size: c_long, encoding: u32) -> u8;
    fn CFURLGetFileSystemRepresentation(url: *const c_void, absolute: u8, out: *mut u8, size: c_long) -> u8;
}

#[link(name = "CoreText", kind = "framework")]
unsafe extern "C" {
    static kCTFontURLAttribute: *const c_void;
    fn CTFontCreateWithName(name: *const c_void, size: f64, matrix: *const c_void) -> *const c_void;
    fn CTFontCreateForString(font: *const c_void, text: *const c_void, range: Range) -> *const c_void;
    fn CTFontCopyAttribute(font: *const c_void, what: *const c_void) -> *const c_void;
}

const UTF8: u32 = 0x0800_0100;

/// A CoreFoundation object that is ours to release.
pub struct Object(pub *const c_void);

// SAFETY: the objects are immutable and their reference counts are thread-safe.
unsafe impl Send for Object {}
unsafe impl Sync for Object {}

impl Object {
    /// Nothing if the answer is null.
    pub fn new(raw: *const c_void) -> Option<Self> {
        // `then_some` would create the object anyway, and release null: then it crashes.
        (!raw.is_null()).then(|| Self(raw))
    }
}

impl Drop for Object {
    fn drop(&mut self) {
        // SAFETY: released once.
        unsafe { CFRelease(self.0) };
    }
}

pub fn text(text: &str) -> Option<Object> {
    // SAFETY: the text is valid during the call, and is copied.
    Object::new(unsafe { CFStringCreateWithBytes(null(), text.as_ptr(), text.len() as c_long, UTF8, 0) })
}

pub fn read(text: &Object) -> Option<String> {
    let mut out = [0; 400];
    // SAFETY: the buffer is as long as stated, and ends with a zero.
    unsafe {
        let done = CFStringGetCString(text.0, out.as_mut_ptr(), out.len() as c_long, UTF8);
        (done != 0).then(|| CStr::from_ptr(out.as_ptr()).to_string_lossy().into_owned())
    }
}

/// The file with a font that has the character, according to the system. On iOS and tvOS
/// they are in different places in different versions.
pub fn font_file(c: char) -> Option<PathBuf> {
    let (name, wanted) = (text("Helvetica Neue")?, text(c.encode_utf8(&mut [0; 4]))?);
    // SAFETY: all objects live during the calls, and the buffer is as long as stated.
    unsafe {
        let base = Object::new(CTFontCreateWithName(name.0, 12.0, null()))?;
        let range = Range { start: 0, length: c.len_utf16() as c_long };
        let font = Object::new(CTFontCreateForString(base.0, wanted.0, range))?;
        let url = Object::new(CTFontCopyAttribute(font.0, kCTFontURLAttribute))?;
        let mut out = [0u8; 1024];
        if CFURLGetFileSystemRepresentation(url.0, 1, out.as_mut_ptr(), out.len() as c_long) == 0 {
            return None;
        }
        Some(CStr::from_bytes_until_nul(&out).ok()?.to_str().ok()?.into())
    }
}
