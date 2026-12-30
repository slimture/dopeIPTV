//! Hands the pixels of the picture to the GPU through a buffer that the driver owns. On a Mac a
//! 1080p picture straight from memory takes 5–7 ms, most of it on the CPU, and through the buffer 0.4
//! (docs/ide.md).
use super::UNPACK;
use std::ffi::{CStr, c_void};
use std::ptr::null;
use std::sync::atomic::AtomicBool;

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;

/// The pictures go through the buffer. On where it has been measured to be faster, and otherwise
/// for those who measure and test.
pub static BUFFERED: AtomicBool = AtomicBool::new(cfg!(target_os = "macos"));

super::share::functions! {
    Calls {
        gen_buffers = c"glGenBuffers"(i32, *mut u32);
        delete_buffers = c"glDeleteBuffers"(i32, *const u32);
        bind_buffer = c"glBindBuffer"(u32, u32);
        buffer_data = c"glBufferData"(u32, isize, *const c_void, u32);
        map = c"glMapBufferRange"(u32, isize, isize, u32) -> *mut c_void;
        unmap = c"glUnmapBuffer"(u32) -> u8;
    }
}

const STREAM: u32 = 0x88e0;
/// Write, and nothing of the old is needed.
const WRITE: u32 = 0x2 | 0x8;

/// One buffer for each plane.
pub struct Buffers {
    f: Calls,
    names: [u32; 3],
}

impl Buffers {
    /// `None` when OpenGL lacks something of what is needed.
    ///
    /// # Safety
    /// The context is current, as for `Renderer`, and in all other calls.
    pub unsafe fn new(get: Get) -> Option<Self> {
        let mut new = Self { f: Calls::load(get)?, names: [0; 3] };
        // SAFETY: as stated above.
        unsafe { (new.f.gen_buffers)(3, new.names.as_mut_ptr()) };
        Some(new)
    }

    /// Puts the pixels in the plane's buffer, which is then the one the texture reads from, from zero.
    /// If it fails, no buffer is bound, and the pixels have to be read from memory.
    ///
    /// # Safety
    /// As for `new`.
    pub unsafe fn fill<T: Copy>(&self, plane: usize, samples: &[T]) -> bool {
        let f = &self.f;
        let size = size_of_val(samples) as isize;
        // SAFETY: the buffer was just made as large as the pixels, and does not overlap them.
        unsafe {
            (f.bind_buffer)(UNPACK, self.names[plane]);
            // New storage every time: the GPU may still be reading the previous one.
            (f.buffer_data)(UNPACK, size, null(), STREAM);
            let to = (f.map)(UNPACK, 0, size, WRITE);
            if !to.is_null() {
                to.cast::<u8>().copy_from_nonoverlapping(samples.as_ptr().cast(), size as usize);
                if (f.unmap)(UNPACK) != 0 {
                    return true;
                }
            }
            (f.bind_buffer)(UNPACK, 0);
        }
        false
    }

    /// # Safety
    /// As for `new`.
    pub unsafe fn end(&self) {
        // SAFETY: as stated above.
        unsafe { (self.f.delete_buffers)(3, self.names.as_ptr()) };
    }
}
