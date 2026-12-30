//! What the player has released but glibc keeps is given back to the system: once when a channel
//! has got going, and when nothing is playing any more.
//!
//! After a stop the player has released everything, but glibc keeps much of it in the threads'
//! arenas, and the process seems to grow with every channel. Here it is given back to
//! the system. When nothing is playing, or the next channel would have to fetch it again.
//!
//! A channel that has begun is a different matter. While the picture was being set up, OpenGL and the
//! decoder released more than they kept, and nobody needs it again until the next channel.
use super::Shared;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};
use std::time::Duration;

/// We wait this long. Many programs stop a channel right before the next.
const CALM: Duration = Duration::from_millis(500);
const PATIENCE: usize = 10;

/// A channel has got going when it has had pictures for this long without another one beginning.
const GOING: Duration = Duration::from_secs(3);
/// How many channels have begun, and whether a thread is already waiting for the latest one.
static BEGUN: AtomicUsize = AtomicUsize::new(0);
static WAITING: AtomicBool = AtomicBool::new(false);

/// Players that exist right now.
static ALIVE: AtomicUsize = AtomicUsize::new(0);

pub(super) fn begin() {
    ALIVE.fetch_add(1, SeqCst);
}

/// The first picture has come, from a new channel or after a seek.
pub(super) fn picture() {
    BEGUN.fetch_add(1, SeqCst);
    if !cfg!(all(target_os = "linux", target_env = "gnu")) || WAITING.swap(true, SeqCst) {
        return;
    }
    let wait = || {
        loop {
            let begun = BEGUN.load(SeqCst);
            std::thread::sleep(GOING);
            if begun == BEGUN.load(SeqCst) {
                break;
            }
        }
        WAITING.store(false, SeqCst);
        // After the last stop `end` takes care of it.
        if ALIVE.load(SeqCst) > 0 {
            give_back();
        }
    };
    if std::thread::Builder::new().spawn(wait).is_err() {
        WAITING.store(false, SeqCst);
    }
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
