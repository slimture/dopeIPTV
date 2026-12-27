//! Lämnar bildens punkter till kortet genom en buffert som drivrutinen äger. På en Mac tar en
//! bild i 1080p rakt ur minnet 5–7 ms, det mesta på processorn, och genom bufferten 0,4
//! (docs/ide.md).
use super::UNPACK;
use std::ffi::{CStr, c_void};
use std::ptr::null;
use std::sync::atomic::AtomicBool;

type Get<'a> = &'a dyn Fn(&CStr) -> *const c_void;

/// Bilderna går genom bufferten. Påslaget där det är uppmätt att det går fortare, och annars
/// för den som mäter och provar.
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
/// Skriva, och inget av det gamla behövs.
const WRITE: u32 = 0x2 | 0x8;

/// En buffert för varje plan.
pub struct Buffers {
    f: Calls,
    names: [u32; 3],
}

impl Buffers {
    /// `None` när OpenGL saknar något av det som behövs.
    ///
    /// # Safety
    /// Sammanhanget är aktivt, som för `Renderer`, och vid alla andra anrop.
    pub unsafe fn new(get: Get) -> Option<Self> {
        let mut new = Self { f: Calls::load(get)?, names: [0; 3] };
        // SAFETY: enligt ovan.
        unsafe { (new.f.gen_buffers)(3, new.names.as_mut_ptr()) };
        Some(new)
    }

    /// Lägger punkterna i planets buffert, som sedan är den som texturen läser ur, från noll.
    /// Går det inte är ingen buffert vald, och punkterna får läsas ur minnet.
    ///
    /// # Safety
    /// Som för `new`.
    pub unsafe fn fill<T: Copy>(&self, plane: usize, samples: &[T]) -> bool {
        let f = &self.f;
        let size = size_of_val(samples) as isize;
        // SAFETY: bufferten är nyss gjord så stor som punkterna, och ligger inte i dem.
        unsafe {
            (f.bind_buffer)(UNPACK, self.names[plane]);
            // Ny plats varje gång: kortet kan läsa den förra ännu.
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
    /// Som för `new`.
    pub unsafe fn end(&self) {
        // SAFETY: enligt ovan.
        unsafe { (self.f.delete_buffers)(3, self.names.as_ptr()) };
    }
}
