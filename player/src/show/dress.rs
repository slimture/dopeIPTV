//! When the layer is to switch between ordinary picture and HDR. Without anything from Apple, so that the
//! rules can be tested everywhere.
//!
//! The layer is changed only in the program's main thread, and only when no picture is on its way to the
//! screen: otherwise a picture can be shown with the colors of the other kind. First we knock at the main
//! thread, and the film goes on as before meanwhile. When it has answered, the last pictures get to be
//! seen, and then the switch is made. A main thread that is busy, or that never answers, thus does not stop
//! the picture.
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// Ordinary picture, or HDR with a brightest pixel this bright in cd/m².
pub(crate) type Look = Option<u32>;

/// The switch may take this long after the main thread answered once. Then the film goes on as before.
const MOST: Duration = Duration::from_millis(250);
/// If it did not make it we try again after this long.
const AGAIN: Duration = Duration::from_secs(2);
/// The brightness alone may be changed only this often, because every change costs some picture.
const STEADY: Duration = Duration::from_secs(10);

#[derive(Clone, Copy, PartialEq, Debug)]
enum Phase {
    Rest,
    /// The main thread is to answer.
    Knocked,
    Answered,
    /// It is to make the switch.
    Asked(Instant),
}

struct State {
    have: Look,
    want: Look,
    phase: Phase,
    /// Increases for each switch, so that a surface from before it is not used.
    round: u64,
    changed: Option<Instant>,
    rest: Option<Instant>,
}

/// What the drawing thread is to do.
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Step {
    Draw,
    /// Wait at most this long. It is woken before that when something happens.
    Wait(Duration),
    /// Ask the main thread to run `visit`, and then wait at most this long.
    Post(Duration),
}

pub(super) struct Dress(Mutex<State>);

impl Dress {
    /// The layer is set for ordinary picture.
    pub(super) fn new() -> Self {
        Self(Mutex::new(State { have: None, want: None, phase: Phase::Rest, round: 0, changed: None, rest: None }))
    }

    fn open(&self) -> MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub(super) fn round(&self) -> u64 {
        self.open().round
    }

    /// Is the layer set for HDR?
    pub(super) fn wide(&self) -> bool {
        self.open().have.is_some()
    }

    /// The next picture wants to be shown like this. True when the main thread is to run `visit`.
    pub(super) fn wish(&self, want: Look, now: Instant) -> bool {
        let mut s = self.open();
        s.want = want;
        if want == s.have {
            s.phase = Phase::Rest;
            return false;
        }
        let steady = want.is_some() && s.have.is_some() && s.changed.is_some_and(|at| now.saturating_duration_since(at) < STEADY);
        if s.phase != Phase::Rest || steady || s.rest.is_some_and(|until| now < until) {
            return false;
        }
        s.phase = Phase::Knocked;
        true
    }

    /// May the next picture be drawn? `flying`: how long it is worth waiting for those on their way, or
    /// nothing.
    pub(super) fn step(&self, flying: impl FnOnce() -> Option<Duration>, now: Instant) -> Step {
        let mut s = self.open();
        match s.phase {
            Phase::Rest | Phase::Knocked => Step::Draw,
            Phase::Answered => {
                if let Some(left) = flying() {
                    return Step::Wait(left);
                }
                s.phase = Phase::Asked(now);
                Step::Post(MOST)
            }
            Phase::Asked(at) => {
                let left = MOST.saturating_sub(now.saturating_duration_since(at));
                if left.is_zero() {
                    (s.phase, s.rest) = (Phase::Rest, Some(now + AGAIN));
                    return Step::Draw;
                }
                Step::Wait(left)
            }
        }
    }

    /// In the main thread. `change` sets the layer, and is never done after the switch has been aborted. True
    /// when the drawing thread is to be woken.
    pub(super) fn visit(&self, change: impl FnOnce(Look)) -> bool {
        let mut s = self.open();
        match s.phase {
            Phase::Rest | Phase::Answered => false,
            Phase::Knocked => {
                s.phase = Phase::Answered;
                true
            }
            Phase::Asked(_) => {
                change(s.want);
                (s.have, s.phase, s.round, s.changed) = (s.want, Phase::Rest, s.round + 1, Some(Instant::now()));
                true
            }
        }
    }

    /// The layer is not used any more. After this has returned it is not changed either.
    pub(super) fn cancel(&self) {
        self.open().phase = Phase::Rest;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const HDR: Look = Some(1000);

    fn none() -> Option<Duration> {
        None
    }

    #[test]
    fn bytet_vantar_pa_bilderna_som_ar_pa_vag() {
        let (dress, now) = (Dress::new(), Instant::now());
        assert!(!dress.wish(None, now), "det är redan så");
        assert!(dress.wish(HDR, now));
        assert!(!dress.wish(HDR, now), "en knackning räcker");
        assert_eq!(dress.step(none, now), Step::Draw, "filmen går tills någon svarar");
        assert!(dress.visit(|_| panic!("bilder kan vara på väg")));
        let left = Duration::from_millis(40);
        assert_eq!(dress.step(|| Some(left), now), Step::Wait(left));
        assert!(!dress.visit(|_| panic!("de är inte framme")));
        assert_eq!(dress.step(none, now), Step::Post(MOST));
        assert_eq!(dress.step(none, now), Step::Wait(MOST));
        let mut seen = None;
        assert!(dress.visit(|look| seen = look));
        assert_eq!((seen, dress.round()), (HDR, 1));
        assert!(dress.wide());
        assert_eq!(dress.step(none, now), Step::Draw);
        // And back, at once.
        assert!(dress.wish(None, now));
    }

    #[test]
    fn en_huvudtrad_som_inte_svarar_stoppar_inget() {
        let (dress, now) = (Dress::new(), Instant::now());
        assert!(dress.wish(HDR, now));
        for s in 0..100 {
            assert_eq!(dress.step(none, now + Duration::from_secs(s)), Step::Draw);
            assert!(!dress.wish(HDR, now + Duration::from_secs(s)), "bara ett anrop får vänta där");
        }
        // It answered, but then did not make it.
        assert!(dress.visit(|_| panic!()));
        assert_eq!(dress.step(none, now), Step::Post(MOST));
        assert_eq!(dress.step(none, now + MOST), Step::Draw);
        assert!(!dress.visit(|_| panic!("för sent, bilder kan vara på väg igen")));
        assert!(!dress.wish(HDR, now + MOST));
        assert!(dress.wish(HDR, now + MOST + AGAIN));
        assert_eq!(dress.round(), 0);
    }

    #[test]
    fn det_som_angras_gors_inte() {
        let (dress, now) = (Dress::new(), Instant::now());
        for cancel in [false, true] {
            assert!(dress.wish(HDR, now) && dress.visit(|_| panic!()));
            assert_eq!(dress.step(none, now), Step::Post(MOST));
            if cancel {
                dress.cancel();
            } else {
                assert!(!dress.wish(None, now));
            }
            assert!(!dress.visit(|_| panic!()));
        }
    }

    #[test]
    fn ljusstyrkan_byts_inte_hela_tiden() {
        let (dress, now) = (Dress::new(), Instant::now());
        assert!(dress.wish(HDR, now) && dress.visit(|_| {}));
        dress.step(none, now);
        assert!(dress.visit(|_| {}));
        let now = Instant::now();
        assert!(!dress.wish(Some(4000), now));
        assert!(dress.wish(Some(4000), now + STEADY));
        dress.cancel();
        assert!(dress.wish(None, now), "vanlig bild väntar inte");
    }
}
