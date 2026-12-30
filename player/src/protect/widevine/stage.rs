//! Who has the window. The system's decoder draws the protected picture straight into it, and only one
//! at a time can draw into a window. Either the app has given one of its own for the protected picture
//! (`give`), or our own display lends out its window for as long as it is needed (`offer`, `lend`).
//!
//! Whoever takes back a window waits until the decoder has released it, because afterwards it may
//! disappear.
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

const STEP: Duration = Duration::from_millis(50);
/// We wait this long for a window when nobody has said there is one.
const PATIENCE: Duration = Duration::from_millis(1500);
/// A decoder may hold on to the window this long.
pub const RELEASE: Duration = Duration::from_secs(5);

/// Wakes the display when someone starts or stops needing its window.
pub type Wake = Arc<dyn Fn() + Send + Sync>;

#[derive(Default)]
struct State {
    /// The app's own window for the protected picture, and whether it has said anything about it at all.
    given: usize,
    known: bool,
    /// Our own display can lend out its window, and the one it has lent out.
    offered: Option<Wake>,
    lent: usize,
    /// This many decoders are waiting for a window or have it.
    wanting: usize,
    holder: Option<usize>,
    revoked: bool,
}

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
}

#[derive(Clone, Default)]
pub struct Stage(Arc<Shared>);

/// The window, until it is released.
pub struct Grip {
    stage: Stage,
    pub window: usize,
    _want: Want,
}

/// Someone needs the window, or soon will again.
pub struct Want(Stage);

impl Drop for Want {
    fn drop(&mut self) {
        let mut state = self.0.lock();
        state.wanting -= 1;
        Stage::wake(state);
    }
}

impl Drop for Grip {
    fn drop(&mut self) {
        let mut state = self.stage.lock();
        (state.holder, state.revoked) = (None, false);
        drop(state);
        self.stage.0.changed.notify_all();
    }
}

impl Grip {
    /// The window is to be given back now.
    pub fn is_revoked(&self) -> bool {
        self.stage.lock().revoked
    }
}

impl Stage {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.0.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Waits until nobody has `window`. False when it took too long.
    fn clear(&self, mut state: MutexGuard<State>, window: usize) -> bool {
        let end = Instant::now() + RELEASE;
        while state.holder == Some(window) {
            state.revoked = true;
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            state = self.0.changed.wait_timeout(state, left).unwrap_or_else(PoisonError::into_inner).0;
        }
        true
    }

    /// The app's own window for the protected picture. Zero takes it back. The previous one is released
    /// afterwards, if the answer is true.
    pub fn give(&self, window: usize) -> bool {
        let mut state = self.lock();
        let before = std::mem::replace(&mut state.given, window);
        state.known = true;
        self.0.changed.notify_all();
        Self::wake(state);
        let state = self.lock();
        // Whoever has borrowed the display's window is to switch to the app's own.
        let old = if before == 0 { state.lent } else { before };
        old == 0 || old == window || self.clear(state, old)
    }

    pub fn want(&self) -> Want {
        let mut state = self.lock();
        state.wanting += 1;
        Self::wake(state);
        Want(self.clone())
    }

    /// Notifies the display, without holding the lock.
    fn wake(state: MutexGuard<State>) {
        let wake = state.offered.clone();
        drop(state);
        wake.iter().for_each(|wake| wake());
    }

    /// Our own display exists, or no longer exists.
    pub fn offer(&self, here: Option<Wake>) {
        self.lock().offered = here;
        self.0.changed.notify_all();
    }

    /// Does anyone need the display's window?
    pub fn wants(&self) -> bool {
        let state = self.lock();
        state.wanting > 0 && state.given == 0
    }

    pub fn lend(&self, window: usize) {
        self.lock().lent = window;
        self.0.changed.notify_all();
    }

    pub fn take_back(&self) -> bool {
        let mut state = self.lock();
        match std::mem::take(&mut state.lent) {
            0 => true,
            window => self.clear(state, window),
        }
    }

    /// Waits for a window. Nothing when `closed` becomes true, and an error when there is nothing
    /// to wait for.
    pub fn take(&self, closed: &dyn Fn() -> bool) -> Result<Option<Grip>, String> {
        let begun = Instant::now();
        let want = self.want();
        loop {
            if closed() {
                return Ok(None);
            }
            let mut state = self.lock();
            let window = if state.given != 0 { state.given } else { state.lent };
            if window != 0 && state.holder.is_none() {
                (state.holder, state.revoked) = (Some(window), false);
                drop(state);
                return Ok(Some(Grip { stage: self.clone(), window, _want: want }));
            }
            // Someone still has the window, or will give it shortly: the app may be in the background.
            let hopeful = window != 0 || state.known || state.offered.is_some();
            if !hopeful && begun.elapsed() > PATIENCE {
                return Err("the picture is copy-protected and can only be shown straight in a window: the app must give the surface's ANativeWindow to dope_protected_window".into());
            }
            drop(self.0.changed.wait_timeout(state, STEP).unwrap_or_else(PoisonError::into_inner));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fonstret_gar_runt() {
        let never = || false;
        let stage = Stage::default();
        assert!(stage.take(&never).is_err_and(|e| e.contains("dope_protected_window")));
        assert!(!stage.wants() && stage.take(&|| true).unwrap().is_none());
        // The display's own, on request.
        stage.offer(Some(Arc::new(|| {})));
        let asking = std::thread::spawn({
            let stage = stage.clone();
            move || stage.take(&|| false).unwrap().unwrap()
        });
        while !stage.wants() {
            std::thread::yield_now();
        }
        stage.lend(7);
        let grip = asking.join().unwrap();
        assert!(grip.window == 7 && !grip.is_revoked() && stage.wants());
        // Whoever takes it back waits until it is released.
        let holder = std::thread::spawn(move || {
            while !grip.is_revoked() {
                std::thread::yield_now();
            }
        });
        assert!(stage.take_back());
        holder.join().unwrap();
        assert!(!stage.wants());
        // The app's own goes first, and then the display's is not needed.
        stage.lend(7);
        assert!(stage.give(9));
        let grip = stage.take(&never).unwrap().unwrap();
        assert!(grip.window == 9 && !stage.wants());
        drop(grip);
        assert!(stage.give(0) && stage.take(&never).unwrap().unwrap().window == 7);
    }
}
