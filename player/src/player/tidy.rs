//! Efter stopp har spelaren släppt allt, men glibc behåller mycket av det i trådarnas
//! förråd, och processen ser ut att växa för varje kanal. Här lämnas det tillbaka till
//! systemet. Bara när inget spelar: annars skulle nästa kanal få hämta det igen.
use super::Shared;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::time::Duration;

/// Så länge väntar vi. Många program stoppar en kanal precis före nästa.
const CALM: Duration = Duration::from_millis(500);
const PATIENCE: usize = 10;

/// Spelare som finns just nu.
static ALIVE: AtomicUsize = AtomicUsize::new(0);

pub(super) fn begin() {
    ALIVE.fetch_add(1, SeqCst);
}

/// Spelaren är borta. Dess trådar kan ha lite kvar att släppa.
pub(super) fn end(shared: &Arc<Shared>) {
    if ALIVE.fetch_sub(1, SeqCst) > 1 || !cfg!(all(target_os = "linux", target_env = "gnu")) {
        return;
    }
    let left = Arc::downgrade(shared);
    // Går det inte att starta en tråd får det vara.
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
        // SAFETY: inga krav, och får anropas från vilken tråd som helst.
        unsafe { malloc_trim(0) };
    }
}
