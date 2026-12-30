//! After a stop the player has released everything, but glibc keeps much of it in the threads'
//! arenas, and the process seems to grow with every channel. Here it is given back to
//! the system. Only when nothing is playing: otherwise the next channel would have to fetch it again.
use super::Shared;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::time::Duration;

/// We wait this long. Many programs stop a channel right before the next.
const CALM: Duration = Duration::from_millis(500);
const PATIENCE: usize = 10;

/// Players that exist right now.
static ALIVE: AtomicUsize = AtomicUsize::new(0);

pub(super) fn begin() {
    ALIVE.fetch_add(1, SeqCst);
}

/// The player is gone. Its threads may have a little left to release.
pub(super) fn end(shared: &Arc<Shared>) {
    if ALIVE.fetch_sub(1, SeqCst) > 1 || !cfg!(all(target_os = "linux", target_env = "gnu")) {
        return;
    }
    let left = Arc::downgrade(shared);
    // If a thread cannot be started, let it be.
    let _ = std::thread::Builder::new().spawn(move || {
        for _ in 0..PATIENCE {
            std::thread::sleep(CALM);
            if ALIVE.load(SeqCst) > 0 {
                return;
            }
            if left.strong_count() == 0 {
                return give_back();
            }
        }
    });
}

fn give_back() {
    #[cfg(all(target_os = "linux", target_env = "gnu"))]
    {
        unsafe extern "C" {
            fn malloc_trim(pad: usize) -> std::ffi::c_int;
        }
        // SAFETY: no requirements, and may be called from any thread.
        unsafe { malloc_trim(0) };
    }
}
