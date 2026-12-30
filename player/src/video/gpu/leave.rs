//! A closed stream gives back its memory on its own thread, so that the next channel does not
//! have to wait for it. If the program ends right then, the driver takes itself apart while the thread
//! still uses it, and the program crashes on its way out. So the end of the program waits here.
use super::device::lock;
use std::sync::{Condvar, Mutex};
#[cfg(any(target_os = "linux", test))]
use std::time::Duration;

/// The streams that are closed, and whose threads are not done.
pub struct Leaving {
    count: Mutex<isize>,
    changed: Condvar,
}

pub static LEAVING: Leaving = Leaving::new();

impl Leaving {
    const fn new() -> Self {
        Self { count: Mutex::new(0), changed: Condvar::new() }
    }

    /// The stream is closed, and its thread will soon end.
    pub fn begin(&self) {
        *lock(&self.count) += 1;
    }

    /// The thread has given back everything. If it ends by itself this comes before `begin`.
    pub fn done(&self) {
        *lock(&self.count) -= 1;
        self.changed.notify_all();
    }

    #[cfg(any(target_os = "linux", test))]
    fn wait(&self, patience: Duration) -> bool {
        let count = lock(&self.count);
        let (count, _) = self.changed.wait_timeout_while(count, patience, |count| *count > 0).unwrap_or_else(|e| e.into_inner());
        *count <= 0
    }
}

/// Makes the end of the program wait. Called when the driver is loaded: what is registered last runs
/// first, and thus before the driver's own.
pub fn guard() {
    #[cfg(target_os = "linux")]
    {
        /// It normally takes a few milliseconds. A GPU that hangs must not keep the program alive.
        const PATIENCE: Duration = Duration::from_secs(1);
        static ONCE: std::sync::Once = std::sync::Once::new();
        unsafe extern "C" {
            fn atexit(call: extern "C" fn()) -> std::ffi::c_int;
        }
        extern "C" fn end() {
            LEAVING.wait(PATIENCE);
        }
        // SAFETY: the function takes nothing, never panics, and lives as long as the library. If there is no room for it
        // the program ends as it did before.
        ONCE.call_once(|| {
            unsafe { atexit(end) };
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    #[test]
    fn slutet_vantar_pa_det_som_stangs() {
        static HERE: Leaving = Leaving::new();
        assert!(HERE.wait(Duration::ZERO), "inget stängs");
        HERE.begin();
        assert!(!HERE.wait(Duration::from_millis(20)), "tråden är inte klar");
        let thread = std::thread::spawn(|| {
            std::thread::sleep(Duration::from_millis(50));
            HERE.done();
        });
        let start = Instant::now();
        assert!(HERE.wait(Duration::from_secs(20)));
        assert!(start.elapsed() < Duration::from_secs(10), "den väntade ut hela tiden");
        thread.join().unwrap();
        // The thread ended before the stream was closed.
        HERE.done();
        HERE.begin();
        assert!(HERE.wait(Duration::ZERO));
    }
}
