//! Så mycket av Objective-C som behövs för att anropa Metal.
use std::ffi::{CStr, c_char, c_void};

/// Ett objekt från systemet, eller noll.
pub type Raw = *const c_void;

#[link(name = "objc", kind = "dylib")]
unsafe extern "C" {
    pub fn objc_msgSend();
    fn objc_getClass(name: *const c_char) -> Raw;
    fn sel_registerName(name: *const c_char) -> Raw;
    fn objc_retain(object: Raw) -> Raw;
    fn objc_release(object: Raw);
    fn objc_autoreleasePoolPush() -> *mut c_void;
    fn objc_autoreleasePoolPop(pool: *mut c_void);
}

pub fn class(name: &CStr) -> Raw {
    // SAFETY: namnet gäller under anropet.
    unsafe { objc_getClass(name.as_ptr()) }
}

pub fn selector(name: &CStr) -> Raw {
    // SAFETY: som ovan.
    unsafe { sel_registerName(name.as_ptr()) }
}

/// Anropar en metod: `send!(objekt, c"metod:", värde => typ; svarets typ)`.
/// Typerna ska vara precis metodens, och ett svar får inte vara större än 16 byte.
macro_rules! send {
    ($object:expr, $name:literal $(, $value:expr => $type:ty)*) => { send!($object, $name $(, $value => $type)*; ()) };
    ($object:expr, $name:literal $(, $value:expr => $type:ty)*; $out:ty) => {
        std::mem::transmute::<unsafe extern "C" fn(), unsafe extern "C" fn($crate::apple::objc::Raw, $crate::apple::objc::Raw $(, $type)*) -> $out>(
            $crate::apple::objc::objc_msgSend,
        )($object, $crate::apple::objc::selector($name) $(, $value)*)
    };
}
pub(crate) use send;

/// En egen andel i ett objekt.
pub struct Own(Raw);

// SAFETY: Metals objekt och CoreVideos texturer får flyttas mellan trådar, och
// räkningen av ägare är trådsäker.
unsafe impl Send for Own {}

impl Own {
    /// Ett objekt som redan är vårt, från `new...` eller `Create`.
    ///
    /// # Safety
    /// `raw` är noll eller ett objekt med en andel som ingen annan släpper.
    pub unsafe fn new(raw: Raw) -> Option<Self> {
        (!raw.is_null()).then(|| Self(raw))
    }

    /// Ett objekt som någon annan äger, eller som släpps av sig självt.
    ///
    /// # Safety
    /// `raw` är noll eller ett levande objekt.
    pub unsafe fn shared(raw: Raw) -> Option<Self> {
        // SAFETY: enligt ovan.
        unsafe { Self::new(if raw.is_null() { raw } else { objc_retain(raw) }) }
    }

    pub fn raw(&self) -> Raw {
        self.0
    }
}

impl Drop for Own {
    fn drop(&mut self) {
        // SAFETY: vår andel, som släpps en gång.
        unsafe { objc_release(self.0) };
    }
}

/// Det som systemet släpper av sig självt släpps när den här gör det.
pub struct Pool(*mut c_void);

impl Pool {
    pub fn new() -> Self {
        // SAFETY: får alltid anropas.
        Self(unsafe { objc_autoreleasePoolPush() })
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        // SAFETY: samma tråd, och den senast öppnade.
        unsafe { objc_autoreleasePoolPop(self.0) };
    }
}
