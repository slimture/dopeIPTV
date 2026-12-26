//! Laddar bibliotek ur Windows egen mapp, så att ingen kan lägga ett annat bredvid appen.
use std::ffi::{CStr, c_char, c_void};

#[link(name = "kernel32", kind = "raw-dylib")]
unsafe extern "system" {
    fn LoadLibraryExW(name: *const u16, file: *mut c_void, flags: u32) -> *mut c_void;
    fn GetProcAddress(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

/// En funktion i ett av systemets bibliotek, som aldrig stängs.
pub fn system32(library: &str, function: &CStr) -> Option<*mut c_void> {
    const SYSTEM32: u32 = 0x800;
    let name: Vec<u16> = library.encode_utf16().chain([0]).collect();
    // SAFETY: namnen slutar med en nolla.
    let found = unsafe {
        let library = LoadLibraryExW(name.as_ptr(), std::ptr::null_mut(), SYSTEM32);
        if library.is_null() { return None }
        GetProcAddress(library, function.as_ptr())
    };
    (!found.is_null()).then_some(found)
}
