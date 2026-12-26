//! Vems felet är när bilden står still: tittarens uppkoppling, servern eller
//! själva strömmen. Går det inte att veta säger vi det, i stället för att gissa.
use super::{EARLY, Player, SECOND, State};
use crate::net::error::{Cause, Error, Kind};
use std::time::Instant;

/// Talen är desamma i C och ändras aldrig.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(i32)]
pub enum Fault {
    /// Inget nät, eller så går namnet på servern inte att slå upp.
    Connection = 1,
    /// Servern svarar med ett fel, stänger, eller tar inte emot.
    Server = 2,
    /// Data kommer i tid men går inte att spela, eller så sänds kanalen inte.
    Stream = 3,
    /// För långsamt eller tyst. Det kan vara vem som helst av de två första.
    Slow = 4,
    /// Kontot: upptaget, fel eller nekat.
    Account = 5,
}

/// Så länge ska bilder ha saknats, fast det som skulle ha blivit dem har kommit.
const FROZEN: f64 = 1.0;
/// Så många sekunder av strömmen ska ha kommit utan att något gick att spela.
const USELESS: f64 = 1.0;

impl From<Cause> for Fault {
    fn from(cause: Cause) -> Self {
        match cause {
            Cause::Unreachable => Self::Connection,
            Cause::Full | Cause::Login | Cause::Blocked => Self::Account,
            Cause::Missing | Cause::Format | Cause::Key | Cause::Denied | Cause::File => Self::Stream,
            Cause::Down | Cause::Insecure => Self::Server,
            // De tre är bara för det som sparas.
            Cause::Silent | Cause::Container | Cause::DiskFull | Cause::Disk | Cause::Other => Self::Slow,
        }
    }
}

impl From<&Error> for Fault {
    fn from(error: &Error) -> Self {
        // En kanal som nyss spelades finns, så det är servern som stängde.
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
        // Bilden står still medan tiden går och det som behövs har avkodats.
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
    /// Vems felet är att bilden står still just nu. Inget så länge den rör sig,
    /// också när förbindelsen är borta men förrådet räcker.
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
