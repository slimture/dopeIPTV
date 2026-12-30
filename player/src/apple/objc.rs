//! As much of Objective-C as is needed to call Metal.
use std::ffi::{CStr, c_char, c_void};

/// An object from the system, or null.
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
    // SAFETY: the name is valid during the call.
    unsafe { objc_getClass(name.as_ptr()) }
}

pub fn selector(name: &CStr) -> Raw {
    // SAFETY: as above.
    unsafe { sel_registerName(name.as_ptr()) }
}

/// Calls a method: `send!(object, c"method:", value => type; type of the answer)`.
/// The types must be exactly those of the method, and an answer must not be larger than 16 bytes.
macro_rules! send {
    ($object:expr, $name:literal $(, $value:expr => $type:ty)*) => { send!($object, $name $(, $value => $type)*; ()) };
    ($object:expr, $name:literal $(, $value:expr => $type:ty)*; $out:ty) => {
        std::mem::transmute::<unsafe extern "C" fn(), unsafe extern "C" fn($crate::apple::objc::Raw, $crate::apple::objc::Raw $(, $type)*) -> $out>(
            $crate::apple::objc::objc_msgSend,
        )($object, $crate::apple::objc::selector($name) $(, $value)*)
    };
}
pub(crate) use send;

/// Our own share in an object.
pub struct Own(Raw);

// SAFETY: Metal's objects and CoreVideo's textures may be moved between threads, and
// the reference counting is thread-safe.
unsafe impl Send for Own {}

impl Own {
    /// An object that is already ours, from `new...` or `Create`.
    ///
    /// # Safety
    /// `raw` is null or an object with a share that nobody else releases.
    pub unsafe fn new(raw: Raw) -> Option<Self> {
        (!raw.is_null()).then(|| Self(raw))
    }

    /// An object that someone else owns, or that is released by itself.
    ///
    /// # Safety
    /// `raw` is null or a live object.
    pub unsafe fn shared(raw: Raw) -> Option<Self> {
        // SAFETY: as stated above.
        unsafe { Self::new(if raw.is_null() { raw } else { objc_retain(raw) }) }
    }

    pub fn raw(&self) -> Raw {
        self.0
    }
}

impl Drop for Own {
    fn drop(&mut self) {
        // SAFETY: our share, released once.
        unsafe { objc_release(self.0) };
    }
}

/// What the system releases by itself is released when this is dropped.
pub struct Pool(*mut c_void);

impl Pool {
    pub fn new() -> Self {
        // SAFETY: may always be called.
        Self(unsafe { objc_autoreleasePoolPush() })
    }
}

impl Drop for Pool {
    fn drop(&mut self) {
        // SAFETY: the same thread, and the most recently opened one.
        unsafe { objc_autoreleasePoolPop(self.0) };
    }
}
