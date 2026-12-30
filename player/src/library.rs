//! Loads the system's libraries when they are needed, not at startup. This way the player
//! starts even where one of them is missing, and the error says which one.
use std::ffi::{CStr, c_char, c_int, c_void};

unsafe extern "C" {
    fn dlopen(name: *const c_char, flags: c_int) -> *mut c_void;
    fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

/// Everything at once, and only for us.
const NOW: c_int = if cfg!(all(target_os = "android", target_pointer_width = "32")) { 0 } else { 2 };

/// Returns the first one that exists. Never closed, because it may have threads of its own.
pub fn open(names: &[&CStr]) -> Option<*mut c_void> {
    // SAFETY: the names end with a zero.
    names.iter().map(|name| unsafe { dlopen(name.as_ptr(), NOW) }).find(|library| !library.is_null())
}

/// Also searches the libraries that `library` itself has loaded.
///
/// # Safety
/// `library` is from `open`.
pub unsafe fn find(library: *mut c_void, name: &CStr) -> Result<*mut c_void, String> {
    // SAFETY: as stated above.
    let found = unsafe { dlsym(library, name.as_ptr()) };
    if found.is_null() { Err(format!("{} is missing", name.to_string_lossy())) } else { Ok(found) }
}

/// Functions in a library that is loaded by `load()`. It must have succeeded before
/// any of them is called.
// iPhone and Apple TV only open single functions, not whole lists.
#[cfg_attr(all(target_vendor = "apple", not(target_os = "macos")), allow(unused_macros))]
macro_rules! library {
    ($what:literal in $names:expr; $(fn $name:ident($($arg:ident: $kind:ty),* $(,)?) $(-> $out:ty)?;)*) => {
        #[allow(non_snake_case)]
        struct Functions { $($name: unsafe extern "C" fn($($kind),*) $(-> $out)?,)* }

        fn functions() -> &'static Result<Functions, String> {
            static ALL: std::sync::LazyLock<Result<Functions, String>> = std::sync::LazyLock::new(|| {
                let library = crate::library::open($names).ok_or(concat!($what, " is not on this computer"))?;
                // SAFETY: the library is open, and the functions have these signatures according to its header files.
                Ok(unsafe { Functions { $($name: std::mem::transmute::<*mut std::ffi::c_void, unsafe extern "C" fn($($kind),*) $(-> $out)?>(
                    crate::library::find(library, const {
                        match std::ffi::CStr::from_bytes_with_nul(concat!(stringify!($name), "\0").as_bytes()) {
                            Ok(name) => name,
                            Err(_) => unreachable!(),
                        }
                    }).map_err(|e| format!(concat!($what, ": {}"), e))?,
                ),)* } })
            });
            &ALL
        }

        fn load() -> Result<(), String> {
            functions().as_ref().map(|_| ()).map_err(Clone::clone)
        }

        $(#[allow(non_snake_case)]
        unsafe fn $name($($arg: $kind),*) $(-> $out)? {
            let all = functions().as_ref().expect("the library is loaded");
            // SAFETY: the same promise that this function requires.
            unsafe { (all.$name)($($arg),*) }
        })*
    };
}
#[cfg_attr(all(target_vendor = "apple", not(target_os = "macos")), allow(unused_imports))]
pub(crate) use library;

#[cfg(test)]
mod tests {
    library! { "Provbiblioteket" in &[c"libfinns-inte.so.0"]; fn finns_inte() -> std::ffi::c_int; }

    #[test]
    fn det_som_saknas_ger_ett_fel_och_ingen_krasch() {
        assert_eq!(load().unwrap_err(), "Provbiblioteket is not on this computer");
        let c = super::open(&[c"libfinns-inte.so.0", c"libc.so.6"]);
        // SAFETY: just opened.
        assert!(c.is_none_or(|c| unsafe { super::find(c, c"finns_inte").unwrap_err() == "finns_inte is missing" && super::find(c, c"abs").is_ok() }));
        let _ = finns_inte as unsafe fn() -> _;
    }
}
