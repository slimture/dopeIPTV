//! Laddar systemets bibliotek när de behövs, inte vid start. Så kommer spelaren
//! i gång även där ett av dem saknas, och felet säger vilket.
use std::ffi::{CStr, c_char, c_int, c_void};

unsafe extern "C" {
    fn dlopen(name: *const c_char, flags: c_int) -> *mut c_void;
    fn dlsym(library: *mut c_void, name: *const c_char) -> *mut c_void;
}

/// Allt på en gång, och bara för oss.
const NOW: c_int = if cfg!(all(target_os = "android", target_pointer_width = "32")) { 0 } else { 2 };

/// Ger det första som finns. Stängs aldrig, för det kan ha egna trådar.
pub fn open(names: &[&CStr]) -> Option<*mut c_void> {
    // SAFETY: namnen slutar med en nolla.
    names.iter().map(|name| unsafe { dlopen(name.as_ptr(), NOW) }).find(|library| !library.is_null())
}

/// Letar också i de bibliotek som `library` självt har laddat.
///
/// # Safety
/// `library` är från `open`.
pub unsafe fn find(library: *mut c_void, name: &CStr) -> Result<*mut c_void, String> {
    // SAFETY: enligt ovan.
    let found = unsafe { dlsym(library, name.as_ptr()) };
    if found.is_null() { Err(format!("{} saknas", name.to_string_lossy())) } else { Ok(found) }
}

/// Funktioner i ett bibliotek som laddas av `load()`. Den ska ha lyckats innan
/// någon av dem anropas.
// iPhone och Apple TV öppnar bara enstaka funktioner, inte hela listor.
#[cfg_attr(all(target_vendor = "apple", not(target_os = "macos")), allow(unused_macros))]
macro_rules! library {
    ($what:literal in $names:expr; $(fn $name:ident($($arg:ident: $kind:ty),* $(,)?) $(-> $out:ty)?;)*) => {
        #[allow(non_snake_case)]
        struct Functions { $($name: unsafe extern "C" fn($($kind),*) $(-> $out)?,)* }

        fn functions() -> &'static Result<Functions, String> {
            static ALL: std::sync::LazyLock<Result<Functions, String>> = std::sync::LazyLock::new(|| {
                let library = crate::library::open($names).ok_or(concat!($what, " finns inte på datorn"))?;
                // SAFETY: biblioteket är öppet, och funktionerna ser ut så enligt dess huvudfiler.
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
            let all = functions().as_ref().expect("biblioteket är laddat");
            // SAFETY: samma löfte som den här funktionen kräver.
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
        assert_eq!(load().unwrap_err(), "Provbiblioteket finns inte på datorn");
        let c = super::open(&[c"libfinns-inte.so.0", c"libc.so.6"]);
        // SAFETY: öppnat nyss.
        assert!(c.is_none_or(|c| unsafe { super::find(c, c"finns_inte").unwrap_err() == "finns_inte saknas" && super::find(c, c"abs").is_ok() }));
        let _ = finns_inte as unsafe fn() -> _;
    }
}
