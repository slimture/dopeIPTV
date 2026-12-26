//! Hur länge en tyst men öppen förbindelse får vara tyst. Finns det mycket i
//! förråd är det ingen brådska, och många servrar ger ett försprång och är
//! sedan tysta tills verkligheten har kommit ikapp. Med ett konto som tål en
//! förbindelse är varje omkoppling i onödan en risk.
use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Så mycket mer än uppkopplingen tar ska finnas kvar när vi kopplar om.
const MARGIN: f64 = 1.0;
/// Så många gånger den vanliga gränsen som mest. Servern har sällan mer än så
/// att ge på nytt, så efter det går något förlorat om förbindelsen är död.
const MOST: f64 = 3.0;
/// Så mycket längre än den längsta tystnaden som gick över av sig själv.
const MORE: f64 = 1.25;
/// Kortare än så är inget att minnas.
pub const WORTH: f64 = 1.0;
/// Så tidigt kopplar vi om när förrådet annars tar slut före den vanliga gränsen.
const HASTY: f64 = 2.5;
/// Så ofta som mest. En server som ger lite i taget med långa uppehåll får
/// annars aldrig visa att tystnaden går över.
const SELDOM: Duration = Duration::from_secs(300);
/// Tätare än så frågar vi inte bara för att förrådet är litet.
const SPACING: f64 = 1.0;
/// Så länge får en server i appen vara tyst.
const RELAY: f64 = 60.0;

#[derive(Debug, Default)]
struct Level {
    left: Option<f64>,
    /// Finns när det spelas, för då minskar det.
    since: Option<Instant>,
    /// Det som väntar i minnet på att spelaren ska läsa det.
    kept: f64,
}

/// Så många sekunder spelaren har kvar. Spelaren skriver, nätet läser.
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

/// Den längsta tystnaden som gick över av sig själv, för varje server, så
/// länge programmet är i gång. Adresserna sparas inte.
#[derive(Clone, Default)]
pub struct Servers(Arc<Mutex<HashMap<u64, Known>>>);

#[derive(Default)]
struct Known {
    quiet: f64,
    /// När vi senast slutade spela något därifrån.
    left: Option<Instant>,
}

/// Så länge kan servern räkna en förbindelse som vi har stängt. En gissning.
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

    /// Slutade vi nyss, så att servern kan räkna den förbindelsen än?
    pub fn just_left(&self, host: &str, port: u16) -> bool {
        lock(&self.0).get(&Self::key(host, port)).and_then(|known| known.left).is_some_and(|left| left.elapsed() < COUNTED)
    }
}

pub struct Patience {
    pub supply: Supply,
    /// Den vanliga gränsen, när inget annat är känt.
    pub usual: f64,
    /// Så lång tid tog den senaste uppkopplingen, till de första bytes.
    pub opening: f64,
    /// Så länge måste vi vänta innan vi får koppla upp på nytt.
    pub wait: f64,
    /// När vi senast kopplade om före den vanliga gränsen.
    pub hasty: Option<Instant>,
    /// Den längsta tystnaden som gick över av sig själv.
    pub shown: f64,
    /// En server i appen. Är den tyst är det tjänsten bakom som är det, och då
    /// hjälper det inte att koppla om.
    pub relay: bool,
}

impl Patience {
    /// Så långt innan förrådet är slut ska en ny förbindelse sökas.
    fn need(&self) -> f64 {
        self.opening * 2.0 + MARGIN
    }

    /// Så länge får det vara tyst, när det har varit det i `silent` sekunder.
    pub fn limit(&self, silent: f64, now: Instant) -> f64 {
        if self.relay {
            return self.usual.max(RELAY);
        }
        let most = self.usual * MOST;
        let shown = (self.shown * MORE).min(most);
        let lately = self.hasty.is_some_and(|at| now.saturating_duration_since(at) < SELDOM);
        let least = if lately { self.usual } else { HASTY.min(self.usual) }.max(shown);
        let last = self.supply.left(now).map_or(0.0, |left| silent + left - self.need() - self.wait);
        // Hinner vi ändå inte före stoppet är det bättre att vara säker.
        if last >= least { last.min(most) } else { self.usual.max(shown) }
    }

    /// Vi kopplar om efter så lång tystnad.
    pub fn gave_up(&mut self, silent: f64, now: Instant) {
        if silent < self.usual {
            self.hasty = Some(now);
        }
    }

    /// Så länge väntar vi före nästa försök, när `wait` är det vanliga. Räcker
    /// förrådet till ett försök till innan det är slut görs det i tid.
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
        // Men inte tidigt gång på gång, och inte om servern har visat att det går över.
        p.supply.set(Some(5.0), true, now);
        p.gave_up(3.6, now);
        assert_eq!((p.limit(0.0, now), p.limit(0.0, now + SELDOM)), (5.0, 5.0));
        p.supply.set(Some(5.0), false, now);
        assert!((p.limit(0.0, now + SELDOM) - 3.6).abs() < 0.01);
        p.hasty = None;
        p.shown = 4.8;
        p.supply.set(Some(5.6), true, now);
        assert!((p.limit(0.0, now) - 6.0).abs() < 0.01);
        // I paus tar det inte slut, och det som väntar i minnet räknas.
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
