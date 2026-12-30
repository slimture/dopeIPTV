//! Whose fault it is when the picture stands still: the viewer's connection, the server or the stream
//! itself. If it is not possible to know we say so, instead of guessing.
use super::{EARLY, Player, SECOND, State};
use crate::net::error::{Cause, Error, Kind};
use std::time::Instant;

/// The numbers are the same in C and never change.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(i32)]
pub enum Fault {
    /// No network, or the name of the server cannot be looked up.
    Connection = 1,
    /// The server answers with an error, closes, or does not accept.
    Server = 2,
    /// Data arrives in time but cannot be played, or the channel is not being broadcast.
    Stream = 3,
    /// Too slow or silent. It can be either of the first two.
    Slow = 4,
    /// The account: busy, wrong or denied.
    Account = 5,
}

/// How long pictures must have been missing, although what should have become them has arrived.
const FROZEN: f64 = 1.0;
/// How many seconds of the stream must have arrived without anything being playable.
const USELESS: f64 = 1.0;

impl From<Cause> for Fault {
    fn from(cause: Cause) -> Self {
        match cause {
            Cause::Unreachable => Self::Connection,
            Cause::Full | Cause::Login | Cause::Blocked => Self::Account,
            Cause::Missing | Cause::Format | Cause::Key | Cause::Denied | Cause::File | Cause::Cut => Self::Stream,
            Cause::Down | Cause::Insecure => Self::Server,
            // These three are only for what is saved.
            Cause::Silent | Cause::Container | Cause::DiskFull | Cause::Disk | Cause::Other => Self::Slow,
        }
    }
}

impl From<&Error> for Fault {
    fn from(error: &Error) -> Self {
        // A channel that was just playing exists, so it is the server that closed.
        if error.kind == Kind::Closed { Self::Server } else { error.cause().into() }
    }
}

impl State {
    fn fault(&self, now: Instant) -> Option<Fault> {
        if self.paused || self.read && !self.gave_up {
            return None;
        }
        if self.gave_up {
            return self.cause.map(Fault::from);
        }
        let clock = self.time(now);
        // The picture stands still while time passes and what is needed has been decoded.
        let frozen = |time: f64| self.shown.is_some_and(|shown| time - shown as f64 > FROZEN * SECOND as f64);
        let none = clock.is_some_and(|time| self.pictures.front().is_none_or(|p| p.0 as f64 > time + EARLY));
        if none && !self.clock.is_stopped() && clock.is_some_and(frozen) && self.taken.is_some_and(|t| frozen(t as f64)) {
            return Some(Fault::Stream);
        }
        if !self.clock.is_stopped() && clock.is_some() {
            return self.useless.then_some(Fault::Stream);
        }
        if let Some(cause) = self.behind_it {
            return Some(cause.into());
        }
        let trouble = self.trouble.as_ref().and_then(|t| t.lock().unwrap_or_else(|e| e.into_inner()).as_ref().map(Fault::from));
        if trouble.is_some() || self.stalled.is_none() {
            return trouble;
        }
        let useless = self.rate_before.is_some_and(|rate| self.received as f64 > rate * USELESS);
        let nothing = self.here(now).is_none_or(|here| here < 0.1);
        Some(if useless && nothing { Fault::Stream } else { Fault::Slow })
    }
}

impl Player {
    /// Whose fault it is that the picture stands still right now. None as long as it moves, also when the
    /// connection is gone but the buffer lasts.
    pub fn fault(&self) -> Option<Fault> {
        self.shared.lock().fault(Instant::now())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::ErrorKind;

    #[test]
    fn vems_felet_ar() {
        let status = |code| Kind::Status { code, retry_after: None };
        for (kind, fault) in [
            (Kind::Resolve, Fault::Connection), (Kind::Io(ErrorKind::NetworkUnreachable), Fault::Connection), (Kind::Io(ErrorKind::NetworkDown), Fault::Connection),
            (Kind::Closed, Fault::Server), (Kind::Io(ErrorKind::ConnectionRefused), Fault::Server), (Kind::Io(ErrorKind::ConnectionReset), Fault::Server), (status(502), Fault::Server),
            (status(404), Fault::Stream), (Kind::NotMedia, Fault::Stream), (status(401), Fault::Account), (status(429), Fault::Account), (Kind::Timeout, Fault::Slow),
        ] {
            assert_eq!(Fault::from(&Error::from(kind.clone())), fault, "{kind:?}");
        }
    }
}
