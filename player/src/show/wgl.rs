//! Display on Windows, with a context of our own from WGL on the program's window.
use super::dxgi::Wide;
use super::{Screen, Shared};
use crate::gl::Renderer;
use crate::video::Picture;
use crate::library::system32;
use std::ffi::{CStr, c_char, c_void};
use std::ptr::{null, null_mut};
use std::sync::Arc;

type Handle = *mut c_void;

/// PIXELFORMATDESCRIPTOR.
#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Format {
    size: u16,
    version: u16,
    flags: u32,
    kind: u8,
    color_bits: u8,
    /// The colors' own bits and positions, and what is not used.
    parts: [u8; 13],
    depth_bits: u8,
    stencil_bits: u8,
    aux: u8,
    layer: u8,
    reserved: u8,
    masks: [u32; 3],
}

const _: () = assert!(size_of::<Format>() == 40);

#[link(name = "user32", kind = "raw-dylib")]
unsafe extern "system" {
    fn GetDC(window: Handle) -> Handle;
    fn ReleaseDC(window: Handle, dc: Handle) -> i32;
    fn CreateWindowExW(
        extra: u32, class: *const u16, name: *const u16, style: u32, x: i32, y: i32, w: i32, h: i32, parent: Handle, menu: Handle, app: Handle,
        data: *const c_void,
    ) -> Handle;
    fn DestroyWindow(window: Handle) -> i32;
}

#[link(name = "gdi32", kind = "raw-dylib")]
unsafe extern "system" {
    fn ChoosePixelFormat(dc: Handle, wanted: *const Format) -> i32;
    fn GetPixelFormat(dc: Handle) -> i32;
    fn SetPixelFormat(dc: Handle, format: i32, wanted: *const Format) -> i32;
    fn SwapBuffers(dc: Handle) -> i32;
}

#[link(name = "opengl32", kind = "raw-dylib")]
unsafe extern "system" {
    fn wglCreateContext(dc: Handle) -> Handle;
    fn wglDeleteContext(context: Handle) -> i32;
    fn wglMakeCurrent(dc: Handle, context: Handle) -> i32;
    fn wglGetProcAddress(name: *const c_char) -> *const c_void;
}

#[link(name = "kernel32", kind = "raw-dylib")]
unsafe extern "system" {
    fn GetCurrentThread() -> Handle;
    fn SetThreadPriority(thread: Handle, level: i32) -> i32;
}

#[link(name = "winmm", kind = "raw-dylib")]
unsafe extern "system" {
    fn timeBeginPeriod(ms: u32) -> u32;
    fn timeEndPeriod(ms: u32) -> u32;
}

/// Sets up the window for OpenGL, which can be done only once. Done in the window's own thread, because
/// drivers can send messages to it.
///
/// # Safety
/// `window` is null or a live window in this thread.
pub unsafe fn prepare(window: Handle) -> bool {
    if window.is_null() {
        return false;
    }
    // SAFETY: as stated above.
    unsafe {
        let dc = GetDC(window);
        let done = !dc.is_null() && set(dc);
        ReleaseDC(window, dc);
        done
    }
}

unsafe fn set(dc: Handle) -> bool {
    // Can be drawn in a window, with OpenGL and two buffers.
    let wanted = Format { size: 40, version: 1, flags: 0x4 | 0x20 | 0x1, color_bits: 24, ..Format::default() };
    // SAFETY: `dc` is from `GetDC`.
    unsafe {
        GetPixelFormat(dc) != 0 || {
            let format = ChoosePixelFormat(dc, &wanted);
            format != 0 && SetPixelFormat(dc, format, &wanted) != 0
        }
    }
}

/// Otherwise threads wake only every fifteenth millisecond. As long as this exists.
pub(super) struct Punctual;

impl Punctual {
    pub(super) fn new() -> Self {
        // SAFETY: affects only how often Windows wakes the program.
        unsafe { timeBeginPeriod(1) };
        Self
    }
}

impl Drop for Punctual {
    fn drop(&mut self) {
        // SAFETY: as many times as `timeBeginPeriod`.
        unsafe { timeEndPeriod(1) };
    }
}

/// The thread may go before others. Not like the audio: a heavy picture on a weak computer must never get
/// in its way.
pub(super) fn raise() {
    // SAFETY: affects only the thread itself. 2 is THREAD_PRIORITY_HIGHEST.
    unsafe { SetThreadPriority(GetCurrentThread(), 2) };
}

pub struct Wgl {
    context: Handle,
    window: Handle,
    dc: Handle,
    current: bool,
    /// Our own hidden window, when nothing else is left at the end.
    last: Handle,
    size: [i32; 2],
    /// Shows HDR on top of the window, when the program says it can.
    wide: Wide,
    _punctual: Punctual,
}

// SAFETY: everything is used in one thread at a time, and the context is not current when it moves.
unsafe impl Send for Wgl {}

impl Wgl {
    /// # Safety
    /// `window` is null or a live window in this thread.
    pub unsafe fn new(window: Handle) -> Result<Self, String> {
        // SAFETY: as stated above.
        unsafe {
            if !prepare(window) {
                return Err("the window can't be used with OpenGL".into());
            }
            let dc = GetDC(window);
            let context = wglCreateContext(dc);
            ReleaseDC(window, dc);
            if context.is_null() {
                return Err("Windows gave no context for OpenGL".into());
            }
            Ok(Self { context, window: null_mut(), dc: null_mut(), current: false, last: null_mut(), size: [0; 2], wide: Wide::default(), _punctual: Punctual::new() })
        }
    }

    unsafe fn activate(&mut self, window: Handle) -> bool {
        // SAFETY: the window lives until the program has been told that it is released.
        unsafe {
            self.dc = GetDC(window);
            self.current = !self.dc.is_null() && wglMakeCurrent(self.dc, self.context) != 0;
            if self.current {
                // The swap does not wait for the display: a hidden window could have waited forever.
                let interval = self.address(c"wglSwapIntervalEXT");
                if !interval.is_null() {
                    std::mem::transmute::<*const c_void, unsafe extern "system" fn(i32) -> i32>(interval)(0);
                }
            } else {
                self.release(window);
            }
        }
        self.current
    }

    unsafe fn release(&mut self, window: Handle) {
        // SAFETY: `dc` was taken in the same thread.
        unsafe {
            if self.current {
                wglMakeCurrent(null_mut(), null_mut());
            }
            if !self.dc.is_null() {
                ReleaseDC(window, self.dc);
            }
        }
        (self.current, self.dc) = (false, null_mut());
    }
}

impl Screen for Wgl {
    fn window(&mut self, window: usize) {
        self.wide.close(self.current);
        // SAFETY: the previous one is still alive.
        unsafe { self.release(self.window) };
        self.window = window as Handle;
        self.wide.window(window);
    }

    fn meet(&mut self, shared: &Arc<Shared>) {
        self.wide.meet(shared);
    }

    fn hdr(&mut self, on: bool) {
        self.wide.hdr(on);
    }

    fn size(&mut self, size: [i32; 2]) {
        self.size = size;
    }

    fn aim(&mut self, renderer: &mut Renderer, picture: Option<&Picture>, at: (u32, bool)) -> (u32, bool) {
        let mut wide = std::mem::take(&mut self.wide);
        let at = wide.aim(&|name| self.address(name), renderer, picture, at, self.size);
        self.wide = wide;
        at
    }

    fn raise(&self) {
        raise();
    }

    fn address(&self, name: &CStr) -> *const c_void {
        // SAFETY: the name ends with a zero, and the context is current.
        let found = unsafe { wglGetProcAddress(name.as_ptr()) };
        // Some drivers answer with small numbers instead of null. The oldest exists only in the library.
        match found as isize {
            -1..=3 => system32("opengl32.dll", name).map_or(null(), |found| found.cast_const()),
            _ => found,
        }
    }

    fn begin(&mut self) -> bool {
        // SAFETY: as in `activate`.
        self.current || !self.window.is_null() && unsafe { self.activate(self.window) }
    }

    fn begin_last(&mut self) -> bool {
        if self.begin() {
            return true;
        }
        let class: Vec<u16> = "STATIC\0".encode_utf16().collect();
        // SAFETY: the window is our own, is never shown and is released in `leave`. -3 is HWND_MESSAGE.
        unsafe {
            self.last = CreateWindowExW(0, class.as_ptr(), null(), 0, 0, 0, 1, 1, -3isize as Handle, null_mut(), null_mut(), null());
            prepare(self.last) && self.activate(self.last)
        }
    }

    fn swap(&mut self) -> bool {
        let dc = self.dc;
        // SAFETY: as above.
        self.wide.swap(|| unsafe { SwapBuffers(dc) != 0 })
    }

    fn end(&mut self) {}

    fn leave(&mut self) {
        self.wide.close(self.current);
        // SAFETY: as above.
        unsafe {
            if self.last.is_null() {
                self.release(self.window);
            } else {
                self.release(self.last);
                DestroyWindow(self.last);
                self.last = null_mut();
            }
        }
    }
}

impl Drop for Wgl {
    fn drop(&mut self) {
        // SAFETY: created in `new`, and not current after `leave`.
        unsafe { wglDeleteContext(self.context) };
    }
}
