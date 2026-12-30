//! Loads libraries from Windows's own folder, so that no one can put another one next to the app.
use std::ffi::{CStr, c_char, c_void};

#[link(name = "kernel32", kind = "raw-dylib")]
unsafe extern "system" {
    fn LoadLibraryExW(name: *const u16, file: *mut c_void, flags: u32) -> *mut c_void;
    fn GetProcAddress(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

/// A function in one of the system's libraries, which is never closed.
pub fn system32(library: &str, function: &CStr) -> Option<*mut c_void> {
    const SYSTEM32: u32 = 0x800;
    let name: Vec<u16> = library.encode_utf16().chain([0]).collect();
    // SAFETY: the names end with a zero.
    let found = unsafe {
        let library = LoadLibraryExW(name.as_ptr(), std::ptr::null_mut(), SYSTEM32);
        if library.is_null() { return None }
        GetProcAddress(library, function.as_ptr())
    };
    (!found.is_null()).then_some(found)
}
