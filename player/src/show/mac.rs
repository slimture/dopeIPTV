//! Visningen på en Mac, i ett NSOpenGLContext som programmet har satt på sin vy. Vyn,
//! storleken och `update` hör till fönstrets tråd och görs av programmet.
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

/// Tråden väcks på den tid den har bett om. Går det inte är den som förut.
pub(super) fn punctual() {
    const TIME_CONSTRAINT: u32 = 2;
    let mut base = Timebase { up: 1, down: 1 };
    // SAFETY: gäller bara trådens egen turordning, och pekarna gäller under anropen.
    unsafe {
        mach_timebase_info(&mut base);
        let ticks = |us: u64| (us * 1000 * u64::from(base.down) / u64::from(base.up.max(1))) as u32;
        // Hur ofta, hur mycket arbete, hur fort det ska vara klart, och att andra får avbryta.
        thread_policy_set(mach_thread_self(), TIME_CONSTRAINT, [ticks(8000), ticks(2000), ticks(6000), 1].as_ptr(), 4);
    }
}

pub struct Mac {
    context: Own,
    cgl: *const c_void,
    library: *mut c_void,
    /// Bildens egen andel av det som systemet släpper av sig självt.
    pool: Option<Pool>,
}

// SAFETY: sammanhanget används bara med sitt lås taget, så som Apple beskriver för
// OpenGL på flera trådar. `pool` är tom när den flyttas.
unsafe impl Send for Mac {}

impl Mac {
    /// # Safety
    /// `context` är noll eller ett levande NSOpenGLContext.
    pub unsafe fn new(context: Raw) -> Result<Self, String> {
        load()?;
        let library = library::open(&[FRAMEWORK]).ok_or("OpenGL finns inte på datorn")?;
        // SAFETY: enligt ovan.
        unsafe {
            let context = Own::shared(context).ok_or("sammanhanget saknas")?;
            let cgl = send!(context.raw(), c"CGLContextObj"; Raw);
            if cgl.is_null() {
                return Err("sammanhanget är tomt".into());
            }
            Ok(Self { context, cgl, library, pool: None })
        }
    }
}

impl Screen for Mac {
    /// Systemet samlar annars ihop väckningar, och då kommer bilden upp till fyra ms fel.
    fn raise(&self) {
        crate::audio::urgent::raise();
        punctual();
    }

    fn address(&self, name: &CStr) -> *const c_void {
        // SAFETY: biblioteket är öppet.
        unsafe { library::find(self.library, name) }.map_or(std::ptr::null(), |found| found.cast_const())
    }

    fn begin(&mut self) -> bool {
        // SAFETY: sammanhanget lever så länge vi har en andel i det.
        unsafe {
            if CGLLockContext(self.cgl) != 0 {
                return false;
            }
            self.pool = Some(Pool::new());
            send!(self.context.raw(), c"makeCurrentContext");
            // Bytet väntar inte på skärmen: det hålls ett lås som alla fönster delar.
            CGLSetParameter(self.cgl, SWAP_INTERVAL, &0);
        }
        true
    }

    fn swap(&mut self) -> bool {
        super::lock(None);
        // SAFETY: som ovan.
        unsafe { send!(self.context.raw(), c"flushBuffer") };
        super::unlock();
        true
    }

    fn end(&mut self) {
        self.pool = None;
        // SAFETY: låset togs i `begin`, i samma tråd.
        unsafe { CGLUnlockContext(self.cgl) };
    }

    fn leave(&mut self) {
        let _pool = Pool::new();
        // SAFETY: klassen finns när ett sammanhang gör det.
        unsafe { send!(class(c"NSOpenGLContext"), c"clearCurrentContext") };
    }
}
