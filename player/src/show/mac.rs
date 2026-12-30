//! Display on a Mac, in an NSOpenGLContext that the program has set on its view. The view, the size
//! and `update` belong to the window's thread and are handled by the program.
use super::Screen;
use crate::apple::objc::{Own, Pool, Raw, class, send};
use crate::library::{self, library};
use std::ffi::{CStr, c_int, c_void};

const FRAMEWORK: &CStr = c"/System/Library/Frameworks/OpenGL.framework/OpenGL";
/// kCGLCPSwapInterval.
const SWAP_INTERVAL: c_int = 222;

library! { "OpenGL" in &[FRAMEWORK];
    fn CGLLockContext(context: *const c_void) -> c_int;
    fn CGLUnlockContext(context: *const c_void) -> c_int;
    fn CGLSetParameter(context: *const c_void, name: c_int, value: *const c_int) -> c_int;
}

#[repr(C)]
struct Timebase {
    up: u32,
    down: u32,
}

unsafe extern "C" {
    fn mach_thread_self() -> u32;
    fn thread_policy_set(thread: u32, flavor: u32, policy: *const u32, count: u32) -> i32;
    fn mach_timebase_info(out: *mut Timebase) -> i32;
}

/// The thread is woken at the time it has asked for. If that does not work it stays as before.
pub(super) fn punctual() {
    const TIME_CONSTRAINT: u32 = 2;
    let mut base = Timebase { up: 1, down: 1 };
    // SAFETY: affects only the thread's own scheduling, and the pointers are valid during the calls.
    unsafe {
        mach_timebase_info(&mut base);
        let ticks = |us: u64| (us * 1000 * u64::from(base.down) / u64::from(base.up.max(1))) as u32;
        // How often, how much work, how soon it must be done, and that others may interrupt.
        thread_policy_set(mach_thread_self(), TIME_CONSTRAINT, [ticks(8000), ticks(2000), ticks(6000), 1].as_ptr(), 4);
    }
}

pub struct Mac {
    context: Own,
    cgl: *const c_void,
    library: *mut c_void,
    /// The picture's own share of what the system releases by itself.
    pool: Option<Pool>,
}

// SAFETY: the context is used only with its lock held, as Apple describes for
// OpenGL on several threads. `pool` is empty when it moves.
unsafe impl Send for Mac {}

impl Mac {
    /// # Safety
    /// `context` is null or a live NSOpenGLContext.
    pub unsafe fn new(context: Raw) -> Result<Self, String> {
        load()?;
        let library = library::open(&[FRAMEWORK]).ok_or("OpenGL is not on this computer")?;
        // SAFETY: as stated above.
        unsafe {
            let context = Own::shared(context).ok_or("the context is missing")?;
            let cgl = send!(context.raw(), c"CGLContextObj"; Raw);
            if cgl.is_null() {
                return Err("the context is empty".into());
            }
            Ok(Self { context, cgl, library, pool: None })
        }
    }
}

impl Screen for Mac {
    /// The system otherwise coalesces wakeups, and then the picture comes up to four ms off.
    fn raise(&self) {
        crate::audio::urgent::raise();
        punctual();
    }

    fn address(&self, name: &CStr) -> *const c_void {
        // SAFETY: the library is open.
        unsafe { library::find(self.library, name) }.map_or(std::ptr::null(), |found| found.cast_const())
    }

    fn begin(&mut self) -> bool {
        // SAFETY: the context lives as long as we hold a share in it.
        unsafe {
            if CGLLockContext(self.cgl) != 0 {
                return false;
            }
            self.pool = Some(Pool::new());
            send!(self.context.raw(), c"makeCurrentContext");
            // The swap does not wait for the display: a lock that all windows share is held during it.
            CGLSetParameter(self.cgl, SWAP_INTERVAL, &0);
        }
        true
    }

    fn swap(&mut self) -> bool {
        super::lock(None);
        // SAFETY: as above.
        unsafe { send!(self.context.raw(), c"flushBuffer") };
        super::unlock();
        true
    }

    fn end(&mut self) {
        self.pool = None;
        // SAFETY: the lock was taken in `begin`, in the same thread.
        unsafe { CGLUnlockContext(self.cgl) };
    }

    fn leave(&mut self) {
        let _pool = Pool::new();
        // SAFETY: the class exists when a context does.
        unsafe { send!(class(c"NSOpenGLContext"), c"clearCurrentContext") };
    }
}
