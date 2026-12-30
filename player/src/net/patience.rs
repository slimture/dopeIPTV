//! How long a silent but open connection may stay silent. With plenty in the buffer there is no
//! hurry, and many servers give a head start and are then silent until real time has caught up. With
//! an account that allows one connection, every needless reconnect is a risk.
use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// This much more than connecting takes must be left when we reconnect.
const MARGIN: f64 = 1.0;
/// This many times the usual limit at most. The server rarely has more than that to give again, so
/// after that something is lost if the connection is dead.
const MOST: f64 = 3.0;
/// This much longer than the longest silence that ended by itself.
const MORE: f64 = 1.25;
/// Shorter than this is not worth remembering.
pub const WORTH: f64 = 1.0;
/// This is how early we reconnect when the buffer would otherwise run out before the usual limit.
const HASTY: f64 = 2.5;
/// This often at most. A server that gives a little at a time with long pauses would otherwise never
/// get to show that the silence ends.
const SELDOM: Duration = Duration::from_secs(300);
/// We do not ask more often than this just because the buffer is small.
const SPACING: f64 = 1.0;
/// This is how long a server in the app may be silent.
const RELAY: f64 = 60.0;

#[derive(Debug, Default)]
struct Level {
    left: Option<f64>,
    /// Present when playing, because then it shrinks.
    since: Option<Instant>,
    /// What waits in memory for the player to read it.
    kept: f64,
}

/// How many seconds the player has left. The player writes, the network reads.
#[derive(Clone, Default)]
pub struct Supply(Arc<Mutex<Level>>);

fn lock<T>(value: &Mutex<T>) -> MutexGuard<'_, T> {
    value.lock().unwrap_or_else(|e| e.into_inner())
}

impl Supply {
    pub fn set(&self, left: Option<f64>, plays: bool, now: Instant) {
        let mut level = lock(&self.0);
        (level.left, level.since) = (left, plays.then_some(now));
    }

    pub fn keep(&self, seconds: f64) {
        lock(&self.0).kept = seconds;
    }

    pub fn left(&self, now: Instant) -> Option<f64> {
        let level = lock(&self.0);
        let gone = level.since.map_or(0.0, |since| now.saturating_duration_since(since).as_secs_f64());
        level.left.map(|left| (left + level.kept - gone).max(0.0))
    }
}

/// The longest silence that ended by itself, for each server, as long as the program is running. The
/// addresses are not saved.
#[derive(Clone, Default)]
pub struct Servers(Arc<Mutex<HashMap<u64, Known>>>);

#[derive(Default)]
struct Known {
    quiet: f64,
    /// When we last stopped playing something from there.
    left: Option<Instant>,
}

/// How long the server may count a connection that we have closed. A guess.
const COUNTED: Duration = Duration::from_secs(5);

impl Servers {
    fn key(host: &str, port: u16) -> u64 {
        let mut hasher = DefaultHasher::new();
        (host, port).hash(&mut hasher);
        hasher.finish()
    }

    pub fn quiet(&self, host: &str, port: u16) -> f64 {
        lock(&self.0).get(&Self::key(host, port)).map_or(0.0, |known| known.quiet)
    }

    pub fn heard(&self, host: &str, port: u16, silent: f64) {
        self.change(host, port, |known| known.quiet = known.quiet.max(silent));
    }

    fn change(&self, host: &str, port: u16, change: impl FnOnce(&mut Known)) {
        let mut servers = lock(&self.0);
        if servers.len() > 1000 {
            servers.clear();
        }
        change(servers.entry(Self::key(host, port)).or_default());
    }

    pub fn leave(&self, host: &str, port: u16) {
        self.change(host, port, |known| known.left = Some(Instant::now()));
    }

    /// Did we stop just now, so that the server may still count that connection?
    pub fn just_left(&self, host: &str, port: u16) -> bool {
        lock(&self.0).get(&Self::key(host, port)).and_then(|known| known.left).is_some_and(|left| left.elapsed() < COUNTED)
    }
}

pub struct Patience {
    pub supply: Supply,
    /// The usual limit, when nothing else is known.
    pub usual: f64,
    /// How long the latest connect took, to the first bytes.
    pub opening: f64,
    /// How long we must wait before we may connect again.
    pub wait: f64,
    /// When we last reconnected before the usual limit.
    pub hasty: Option<Instant>,
    /// The longest silence that ended by itself.
    pub shown: f64,
    /// A server in the app. If it is silent, the service behind it is, and then reconnecting does not
    /// help.
    pub relay: bool,
}

impl Patience {
    /// How long before the buffer ends a new connection must be sought.
    fn need(&self) -> f64 {
        self.opening * 2.0 + MARGIN
    }

    /// How long it may be silent, when it has been so for `silent` seconds.
    pub fn limit(&self, silent: f64, now: Instant) -> f64 {
        if self.relay {
            return self.usual.max(RELAY);
        }
        let most = self.usual * MOST;
        let shown = (self.shown * MORE).min(most);
        let lately = self.hasty.is_some_and(|at| now.saturating_duration_since(at) < SELDOM);
        let least = if lately { self.usual } else { HASTY.min(self.usual) }.max(shown);
        let last = self.supply.left(now).map_or(0.0, |left| silent + left - self.need() - self.wait);
        // If we cannot make it before the stall anyway, it is better to be sure.
        if last >= least { last.min(most) } else { self.usual.max(shown) }
    }

    /// We reconnect after a silence this long.
    pub fn gave_up(&mut self, silent: f64, now: Instant) {
        if silent < self.usual {
            self.hasty = Some(now);
        }
    }

    /// How long we wait before the next attempt, when `wait` is the usual. If the buffer lasts for one
    /// more attempt before it ends, that attempt is made in time.
    pub fn before_end(&self, wait: Duration, now: Instant) -> Duration {
        let spare = self.supply.left(now).map_or(0.0, |left| left - self.need());
        if spare >= SPACING { wait.min(Duration::from_secs_f64(spare)) } else { wait }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mer_forrad_ger_mer_talamod() {
        let now = Instant::now();
        let mut p = Patience { supply: Supply::default(), usual: 5.0, opening: 0.2, wait: 0.0, hasty: None, shown: 0.0, relay: false };
        let later = |s: f64| now + Duration::from_secs_f64(s);
        assert_eq!(p.limit(0.0, now), 5.0, "inget är känt");
        for (left, limit) in [(0.5, 5.0), (3.5, 5.0), (5.0, 3.6), (6.0, 4.6), (8.0, 6.6), (11.5, 10.1), (30.0, 15.0)] {
            p.supply.set(Some(left), true, now);
            assert!((p.limit(0.0, now) - limit).abs() < 0.01, "{left}: {}", p.limit(0.0, now));
            assert!((p.limit(3.0, later(3.0)) - limit).abs() < 0.01, "samma svar medan tiden går");
        }
        // But not early time after time, and not if the server has shown that the silence ends.
        p.supply.set(Some(5.0), true, now);
        p.gave_up(3.6, now);
        assert_eq!((p.limit(0.0, now), p.limit(0.0, now + SELDOM)), (5.0, 5.0));
        p.supply.set(Some(5.0), false, now);
        assert!((p.limit(0.0, now + SELDOM) - 3.6).abs() < 0.01);
        p.hasty = None;
        p.shown = 4.8;
        p.supply.set(Some(5.6), true, now);
        assert!((p.limit(0.0, now) - 6.0).abs() < 0.01);
        // When paused it does not run out, and what waits in memory counts.
        p.supply.set(Some(7.4), false, now);
        assert!((p.limit(4.0, later(4.0)) - 10.0).abs() < 0.01);
        p.supply.keep(2.0);
        assert_eq!(p.supply.left(later(4.0)), Some(9.4));
    }

    #[test]
    fn forsoker_igen_innan_forradet_ar_slut() {
        let now = Instant::now();
        let p = Patience { supply: Supply::default(), usual: 5.0, opening: 0.1, wait: 0.0, hasty: None, shown: 0.0, relay: false };
        let wait = |left: f64, usual: u64| {
            p.supply.set(Some(left), true, now);
            p.before_end(Duration::from_secs(usual), now).as_secs_f64()
        };
        assert!((wait(5.0, 6) - 3.8).abs() < 0.01);
        assert_eq!((wait(9.0, 6), wait(5.0, 0)), (6.0, 0.0), "aldrig senare än vanligt");
        assert_eq!((wait(1.5, 6), wait(0.0, 12)), (6.0, 12.0), "hinner inte ändå");
    }

    #[test]
    fn servrar_minns_den_langsta() {
        let servers = Servers::default();
        servers.heard("a", 80, 3.2);
        servers.clone().heard("a", 80, 2.0);
        assert_eq!((servers.quiet("a", 80), servers.quiet("a", 81), servers.quiet("b", 80)), (3.2, 0.0, 0.0));
    }
}
