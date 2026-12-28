//! När lagret ska byta mellan vanlig bild och HDR. Utan något från Apple, så att reglerna går att
//! prova överallt.
//!
//! Lagret ändras bara i programmets huvudtråd, och bara när ingen bild är på väg till skärmen:
//! annars kan en bild visas med den andra sortens färger. Först knackar vi på hos huvudtråden, och
//! filmen går vidare som förut så länge. När den har svarat får de sista bilderna synas, och sedan
//! görs bytet. En huvudtråd som är upptagen, eller som aldrig svarar, stoppar alltså inte bilden.
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// Vanlig bild, eller HDR med så ljus ljusaste punkt i cd/m².
pub(crate) type Look = Option<u32>;

/// Så länge får bytet dröja sedan huvudtråden svarade en gång. Sedan går filmen vidare som förut.
const MOST: Duration = Duration::from_millis(250);
/// Hann den inte försöker vi igen efter så lång tid.
const AGAIN: Duration = Duration::from_secs(2);
/// Så ofta får bara ljusstyrkan bytas, för varje byte kostar någon bild.
const STEADY: Duration = Duration::from_secs(10);

#[derive(Clone, Copy, PartialEq, Debug)]
enum Phase {
    Rest,
    /// Huvudtråden ska svara.
    Knocked,
    Answered,
    /// Den ska göra bytet.
    Asked(Instant),
}

struct State {
    have: Look,
    want: Look,
    phase: Phase,
    /// Ökar för varje byte, så att en yta från före det inte används.
    round: u64,
    changed: Option<Instant>,
    rest: Option<Instant>,
}

/// Vad tråden som ritar ska göra.
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Step {
    Draw,
    /// Vänta högst så länge. Den väcks före det när något händer.
    Wait(Duration),
    /// Be huvudtråden köra `visit`, och vänta sedan högst så länge.
    Post(Duration),
}

pub(super) struct Dress(Mutex<State>);

impl Dress {
    /// Lagret är inställt för vanlig bild.
    pub(super) fn new() -> Self {
        Self(Mutex::new(State { have: None, want: None, phase: Phase::Rest, round: 0, changed: None, rest: None }))
    }

    fn open(&self) -> MutexGuard<'_, State> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub(super) fn round(&self) -> u64 {
        self.open().round
    }

    /// Nästa bild vill visas så här. Sant när huvudtråden ska köra `visit`.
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

    /// Får nästa bild ritas? `flying`: så länge är det värt att vänta på dem som är på väg, eller inget.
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

    /// I huvudtråden. `change` ställer in lagret, och görs aldrig sedan bytet har avbrutits. Sant när
    /// den som ritar ska väckas.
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

    /// Lagret används inte mer. Sedan det här svarade ändras det inte heller.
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
        assert_eq!(dress.step(none, now), Step::Draw);
        // Och tillbaka, genast.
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
        // Den svarade, men hann sedan inte.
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
