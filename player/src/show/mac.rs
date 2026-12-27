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

    fn swap(&mut self) {
        super::lock(None);
        // SAFETY: som ovan.
        unsafe { send!(self.context.raw(), c"flushBuffer") };
        super::unlock();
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
