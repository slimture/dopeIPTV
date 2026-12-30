//! How long we wait before the next attempt.
use super::error::{Cause, Error, Kind};
use std::time::{Duration, Instant};

/// If the connection dies within this time, it is probably the server that is unwilling. Many services
/// hang up after ten or twelve seconds, time after time, even though everything arrived as it should.
/// There every wait costs a piece of the broadcast.
const SOON: Duration = Duration::from_secs(5);
/// An interruption is usually over in fifteen seconds, so close together until then.
const USUAL: [u64; 10] = [0, 1, 2, 2, 2, 2, 2, 3, 6, 12];
/// Without a network nothing reaches the server, so then it costs nothing to ask.
const NO_NETWORK: u64 = 2;
const UNWANTED: [u64; 3] = [3, 6, 12];
/// The account is busy: the other connection is often released after a while.
const FULL: [u64; 5] = [2, 4, 8, 15, 30];
/// A denial seldom changes by itself, and frequent requests can lead to a ban.
const DENIED: [u64; 4] = [1, 10, 30, 60];
const MOST_ASKED: Duration = Duration::from_secs(30);

#[derive(Debug)]
pub struct Backoff {
    scale: f32,
    /// Failed attempts in a row.
    failed: usize,
    /// Connections in a row that died shortly after they were opened.
    short: usize,
    opened: Option<Instant>,
}

impl Backoff {
    pub fn new(scale: f32) -> Self {
        Self { scale: scale.clamp(0.0, 100.0), failed: 0, short: 0, opened: None }
    }

    /// Data has started to arrive on a new connection.
    pub fn working(&mut self, now: Instant) {
        self.failed = 0;
        self.opened = Some(now);
    }

    /// A connection that worked is gone.
    pub fn lost(&mut self, now: Instant) -> Duration {
        let soon = self.opened.take().is_some_and(|opened| now.saturating_duration_since(opened) < SOON);
        self.short = if soon { self.short + 1 } else { 0 };
        self.next()
    }

    /// How long we would have to wait if the connection disappeared now.
    pub fn coming(&self, now: Instant) -> Duration {
        Self { ..*self }.lost(now)
    }

    /// Denied, but it may pass soon.
    pub fn again(&mut self) -> Duration {
        self.next()
    }

    /// It was not possible to open a new one.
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

    /// Is it time to give up on an address that has never worked, after `most`
    /// attempts? An account or a channel that is denied does not get accepted by trying more than twice.
    pub fn is_enough(&self, error: &Error, most: usize) -> bool {
        self.failed >= if denied(error) { most.min(2) } else { most }
    }

    /// How many attempts in a row have failed.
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

/// A response that does not change because we ask again. 407 is a channel that is not broadcasting.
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
        // A long broadcast that is interrupted, and a server that is gone for a while.
        b.working(start);
        let mut waits = vec![b.lost(after(3600)).as_secs()];
        waits.extend((0..10).map(|_| b.refused(&closed).as_secs()));
        assert_eq!(waits, [0, 1, 2, 2, 2, 2, 2, 3, 6, 12, 12]);
        // In a tunnel we keep asking, and are running shortly after it.
        assert_eq!(b.refused(&Error::from(Kind::Resolve)).as_secs(), 2);
        // Connections that die immediately, time after time.
        let waits: Vec<u64> = (0..6)
            .map(|i| {
                b.working(after(4000 + i * 30));
                b.lost(after(4000 + i * 30 + 3)).as_secs()
            })
            .collect();
        assert_eq!(waits, [0, 3, 6, 12, 12, 12]);
        // A server that hangs up every twelve seconds is simply reconnected to.
        let waits = (0..6).map(|i| {
            b.working(after(4500 + i * 12));
            b.lost(after(4512 + i * 12)).as_secs()
        });
        assert!(waits.eq([0; 6]));
        // One that lasted makes everything forgotten.
        b.working(after(5000));
        assert_eq!(b.lost(after(5030)).as_secs(), 0);
        // A busy account gets more time, and a denied one only two attempts.
        let status = |code| Error::from(Kind::Status { code, retry_after: None });
        let mut b = Backoff::new(1.0);
        let waits: Vec<u64> = (0..6).map(|_| b.refused(&status(429)).as_secs()).collect();
        assert_eq!(waits, [2, 4, 8, 15, 30, 30]);
        let mut b = Backoff::new(1.0);
        b.refused(&status(401));
        assert!(!b.is_enough(&status(401), 5));
        b.refused(&status(401));
        assert!(b.is_enough(&status(401), 5) && b.is_enough(&status(407), 5) && !b.is_enough(&status(429), 5));
        // The server may ask for more time, but not for any length of time.
        let asked = |s| Error::from(Kind::Status { code: 503, retry_after: Some(Duration::from_secs(s)) });
        assert_eq!(b.refused(&asked(9)).as_secs(), 9);
        assert_eq!(b.refused(&asked(9999)).as_secs(), 30);
    }
}
