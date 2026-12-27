//! Hur länge vi väntar före nästa försök.
use super::error::{Cause, Error, Kind};
use std::time::{Duration, Instant};

/// Dör förbindelsen inom så här lång tid är det troligen servern som inte vill. Många tjänster
/// lägger på efter tio eller tolv sekunder, gång på gång, fast allt kom som det skulle. Där
/// kostar varje väntan en bit av sändningen.
const SOON: Duration = Duration::from_secs(5);
/// Ett avbrott är oftast över på en kvart minut, så tätt till dess.
const USUAL: [u64; 10] = [0, 1, 2, 2, 2, 2, 2, 3, 6, 12];
/// Utan nät kommer inget fram till servern, så då kostar det inget att fråga.
const NO_NETWORK: u64 = 2;
const UNWANTED: [u64; 3] = [3, 6, 12];
/// Kontot är upptaget: den andra förbindelsen släpps ofta efter en stund.
const FULL: [u64; 5] = [2, 4, 8, 15, 30];
/// Nekat ändrar sig sällan av sig självt, och täta frågor kan ge spärr.
const DENIED: [u64; 4] = [1, 10, 30, 60];
const MOST_ASKED: Duration = Duration::from_secs(30);

#[derive(Debug)]
pub struct Backoff {
    scale: f32,
    /// Misslyckade försök i rad.
    failed: usize,
    /// Förbindelser i rad som dog strax efter att de öppnats.
    short: usize,
    opened: Option<Instant>,
}

impl Backoff {
    pub fn new(scale: f32) -> Self {
        Self { scale: scale.clamp(0.0, 100.0), failed: 0, short: 0, opened: None }
    }

    /// Data har börjat komma på en ny förbindelse.
    pub fn working(&mut self, now: Instant) {
        self.failed = 0;
        self.opened = Some(now);
    }

    /// En förbindelse som fungerade är borta.
    pub fn lost(&mut self, now: Instant) -> Duration {
        let soon = self.opened.take().is_some_and(|opened| now.saturating_duration_since(opened) < SOON);
        self.short = if soon { self.short + 1 } else { 0 };
        self.next()
    }

    /// Så länge skulle vi få vänta om förbindelsen försvann nu.
    pub fn coming(&self, now: Instant) -> Duration {
        Self { ..*self }.lost(now)
    }

    /// Nekad, men det kan gå över strax.
    pub fn again(&mut self) -> Duration {
        self.next()
    }

    /// Det gick inte att öppna en ny.
    pub fn refused(&mut self, error: &Error) -> Duration {
        let asked = match error.kind {
            Kind::Status { retry_after: Some(time), .. } => time.min(MOST_ASKED),
            _ => Duration::ZERO,
        };
        let least = match error.cause() {
            Cause::Full => FULL[self.failed.min(FULL.len() - 1)],
            _ if denied(error) => DENIED[self.failed.min(DENIED.len() - 1)],
            _ => 0,
        };
        if error.cause() == Cause::Unreachable {
            return self.next().min(Duration::from_secs(NO_NETWORK).mul_f32(self.scale));
        }
        self.next().max(asked).max(Duration::from_secs(least).mul_f32(self.scale))
    }

    /// Är det dags att ge upp en adress som aldrig har fungerat, efter `most`
    /// försök? Ett konto eller en kanal som nekas godkänns inte av fler än två.
    pub fn is_enough(&self, error: &Error, most: usize) -> bool {
        self.failed >= if denied(error) { most.min(2) } else { most }
    }

    /// Så många försök i rad har misslyckats.
    pub fn failures(&self) -> usize {
        self.failed
    }

    fn next(&mut self) -> Duration {
        let usual = USUAL[self.failed.min(USUAL.len() - 1)];
        let unwanted = self.short.checked_sub(2).map_or(0, |n| UNWANTED[n.min(UNWANTED.len() - 1)]);
        self.failed += 1;
        Duration::from_secs(usual.max(unwanted)).mul_f32(self.scale)
    }
}

/// Ett svar som inte ändras av att vi frågar igen. 407 är en kanal som inte sänder.
pub(super) fn denied(error: &Error) -> bool {
    match error.cause() {
        Cause::Login | Cause::Blocked => true,
        Cause::Missing => matches!(error.kind, Kind::Status { code: 407, .. }),
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vantar_langre_nar_det_inte_blir_battre() {
        let start = Instant::now();
        let after = |s| start + Duration::from_secs(s);
        let closed = Error::from(Kind::Closed);
        let mut b = Backoff::new(1.0);
        // En lång sändning som bryts, och en server som är borta ett tag.
        b.working(start);
        let mut waits = vec![b.lost(after(3600)).as_secs()];
        waits.extend((0..10).map(|_| b.refused(&closed).as_secs()));
        assert_eq!(waits, [0, 1, 2, 2, 2, 2, 2, 3, 6, 12, 12]);
        // I en tunnel frågar vi hela tiden, och är i gång strax efter den.
        assert_eq!(b.refused(&Error::from(Kind::Resolve)).as_secs(), 2);
        // Förbindelser som dör direkt, gång på gång.
        let waits: Vec<u64> = (0..6)
            .map(|i| {
                b.working(after(4000 + i * 30));
                b.lost(after(4000 + i * 30 + 3)).as_secs()
            })
            .collect();
        assert_eq!(waits, [0, 3, 6, 12, 12, 12]);
        // En server som lägger på var tolfte sekund är bara att ansluta till igen.
        let waits = (0..6).map(|i| {
            b.working(after(4500 + i * 12));
            b.lost(after(4512 + i * 12)).as_secs()
        });
        assert!(waits.eq([0; 6]));
        // En som höll gör att allt är glömt.
        b.working(after(5000));
        assert_eq!(b.lost(after(5030)).as_secs(), 0);
        // Ett upptaget konto får längre tid, och ett nekat bara två försök.
        let status = |code| Error::from(Kind::Status { code, retry_after: None });
        let mut b = Backoff::new(1.0);
        let waits: Vec<u64> = (0..6).map(|_| b.refused(&status(429)).as_secs()).collect();
        assert_eq!(waits, [2, 4, 8, 15, 30, 30]);
        let mut b = Backoff::new(1.0);
        b.refused(&status(401));
        assert!(!b.is_enough(&status(401), 5));
        b.refused(&status(401));
        assert!(b.is_enough(&status(401), 5) && b.is_enough(&status(407), 5) && !b.is_enough(&status(429), 5));
        // Servern får be om längre tid, men inte hur lång som helst.
        let asked = |s| Error::from(Kind::Status { code: 503, retry_after: Some(Duration::from_secs(s)) });
        assert_eq!(b.refused(&asked(9)).as_secs(), 9);
        assert_eq!(b.refused(&asked(9999)).as_secs(), 30);
    }
}
