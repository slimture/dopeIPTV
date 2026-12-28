//! Vem som har fönstret. Systemets avkodare ritar det låsta rakt i det, och bara en i taget kan
//! rita i ett fönster. Antingen har appen gett ett eget till det låsta (`give`), eller så lånar
//! vår egen visning ut sitt så länge det behövs (`offer`, `lend`).
//!
//! Den som tar tillbaka ett fönster väntar tills avkodaren har släppt det, för efteråt kan det
//! försvinna.
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

const STEP: Duration = Duration::from_millis(50);
/// Så länge väntar vi på ett fönster när ingen har sagt att det finns ett.
const PATIENCE: Duration = Duration::from_millis(1500);
/// Så länge får en avkodare hålla kvar fönstret.
pub const RELEASE: Duration = Duration::from_secs(5);

/// Väcker visningen när någon börjar eller slutar behöva dess fönster.
pub type Wake = Arc<dyn Fn() + Send + Sync>;

#[derive(Default)]
struct State {
    /// Appens eget fönster för det låsta, och om den har sagt något om det alls.
    given: usize,
    known: bool,
    /// Vår egen visning kan låna ut sitt, och det som den har lånat ut.
    offered: Option<Wake>,
    lent: usize,
    /// Så många avkodare väntar på ett fönster eller har det.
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

/// Fönstret, tills det släpps.
pub struct Grip {
    stage: Stage,
    pub window: usize,
    _want: Want,
}

/// Någon behöver fönstret, eller gör det snart igen.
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
    /// Fönstret ska lämnas tillbaka nu.
    pub fn is_revoked(&self) -> bool {
        self.stage.lock().revoked
    }
}

impl Stage {
    fn lock(&self) -> MutexGuard<'_, State> {
        self.0.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Väntar tills ingen har `window`. Falskt när det tog för lång tid.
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

    /// Appens eget fönster för det låsta. Noll tar tillbaka det. Det förra är släppt efteråt, om
    /// svaret är sant.
    pub fn give(&self, window: usize) -> bool {
        let mut state = self.lock();
        let before = std::mem::replace(&mut state.given, window);
        state.known = true;
        self.0.changed.notify_all();
        Self::wake(state);
        let state = self.lock();
        // Den som har lånat visningens fönster ska byta till appens eget.
        let old = if before == 0 { state.lent } else { before };
        old == 0 || old == window || self.clear(state, old)
    }

    pub fn want(&self) -> Want {
        let mut state = self.lock();
        state.wanting += 1;
        Self::wake(state);
        Want(self.clone())
    }

    /// Säger till visningen, utan att hålla låset.
    fn wake(state: MutexGuard<State>) {
        let wake = state.offered.clone();
        drop(state);
        wake.iter().for_each(|wake| wake());
    }

    /// Vår egen visning finns, eller finns inte längre.
    pub fn offer(&self, here: Option<Wake>) {
        self.lock().offered = here;
        self.0.changed.notify_all();
    }

    /// Behöver någon visningens fönster?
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

    /// Väntar på ett fönster. Inget när `closed` blir sant, och ett fel när det inte finns något
    /// att vänta på.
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
            // Någon har fönstret ännu, eller ger det strax: appen kan ligga i bakgrunden.
            let hopeful = window != 0 || state.known || state.offered.is_some();
            if !hopeful && begun.elapsed() > PATIENCE {
                return Err("bilden är kopieringsskyddad och kan bara visas rakt i ett fönster: appen måste lämna ytans ANativeWindow till dope_protected_window".into());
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
        // Visningens eget, på begäran.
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
        // Den som tar tillbaka det väntar tills det är släppt.
        let holder = std::thread::spawn(move || {
            while !grip.is_revoked() {
                std::thread::yield_now();
            }
        });
        assert!(stage.take_back());
        holder.join().unwrap();
        assert!(!stage.wants());
        // Appens eget går före, och då behövs inte visningens.
        stage.lend(7);
        assert!(stage.give(9));
        let grip = stage.take(&never).unwrap().unwrap();
        assert!(grip.window == 9 && !stage.wants());
        drop(grip);
        assert!(stage.give(0) && stage.take(&never).unwrap().unwrap().window == 7);
    }
}
