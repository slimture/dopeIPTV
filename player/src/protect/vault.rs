//! Det alla som läser samma ström vet om dess skydd, och nycklarna som har hämtats till den.
//! Listorna, filerna och spelaren har varsin tråd och delar samma.
//!
//! Den som läser filen märker att en nyckel saknas, men det är den som har förbindelsen
//! som frågar licensservern: många konton tillåter bara en. Därför lämnas en beställning
//! här (`want`), och läsaren väntar med det låsta tills den är besvarad.
use super::{Id, License, Protection, System, Systems, license::Unreadable};
use crate::net::Cause;
use crate::net::url::Url;
use std::fmt;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Så många olika skydd sparas. En sändning kan byta hur ofta som helst.
const MOST: usize = 64;
const MOST_KEYS: usize = 1000;
/// Så länge väntar den som inte själv har en förbindelse på att någon annan ska fråga. Den
/// som spelar in ur minnet kan vara ensam kvar.
const LONELY: Duration = Duration::from_secs(15);
/// Så länge dröjer det innan vi frågar igen efter en nyckel som inte gick att få. Dubbelt så
/// länge varje gång.
const AGAIN: Duration = Duration::from_secs(30);
const LATEST: Duration = Duration::from_secs(300);

/// Så många frågor i rad får gå fel. Sedan dröjer det lika länge innan nästa, också när den
/// gäller en ny nyckel: en sändning som byter ofta ska inte fråga i ett.
const PATIENCE: u32 = 3;

/// Vem som får frågas efter nycklar. Givna nycklar går alltid bra.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Licensing {
    /// Den som är angiven, och annars den som strömmen själv säger.
    #[default]
    Stream,
    /// Bara den som är angiven.
    Given,
    /// Ingen.
    No,
}

/// Hur det gick att få en nyckel.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    /// Nyckeln kom.
    Granted,
    /// Licensraden ber om något vi inte gör, så servern har inte tillfrågats.
    Unreadable,
    /// Servern sade nej, med den här koden.
    Refused(u16),
    /// Servern gick inte att nå eller svarade inte.
    Silent(Cause),
    /// Svaret var ingen licens.
    Wrong,
    /// Svaret var en licens, men utan nyckeln.
    Missing,
}

/// En fråga till licensservern.
pub struct Order {
    pub ids: Vec<Id>,
    pub url: Url,
    pub headers: Vec<(String, String)>,
    /// Första gången någon frågar efter de här, så det är värt att försöka flera gånger.
    pub patient: bool,
}

struct Failed {
    id: Id,
    until: Instant,
    wait: Duration,
}

#[derive(Default)]
struct State {
    licensing: Licensing,
    seen: Vec<Protection>,
    given: Vec<(Option<Id>, Id)>,
    line: Option<Result<License, Unreadable>>,
    keys: Vec<(Id, Id)>,
    /// Någon med en förbindelse läser härifrån.
    served: bool,
    wanted: Vec<Id>,
    /// Så länge har någon väntat utan att beställningen har tagits.
    lonely: Duration,
    /// Någon har tagit beställningen.
    taken: bool,
    failed: Vec<Failed>,
    /// Så många frågor i rad har gått fel, och så länge frågar vi inte om något alls.
    row: u32,
    quiet: Option<Instant>,
    outcome: Option<Outcome>,
}

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
}

#[derive(Clone, Default)]
pub struct Vault(Arc<Shared>);

/// Varken nycklar eller adresser.
impl fmt::Debug for Vault {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("Vault")
    }
}

fn given(keys: &[(Option<Id>, Id)], id: &Id) -> Option<Id> {
    let exact = keys.iter().find(|k| k.0.as_ref() == Some(id));
    exact.or_else(|| keys.iter().find(|k| k.0.is_none())).map(|k| k.1)
}

impl State {
    fn key(&self, id: &Id) -> Option<Id> {
        given(&self.given, id).or_else(|| self.keys.iter().find(|k| k.0 == *id).map(|k| k.1))
    }

    /// Vart frågan ska: licensraden först, annars den adress som strömmen själv säger. Då följer
    /// inga av radens rubriker med.
    fn address(&self, ids: &[Id]) -> Result<Option<(Url, Vec<(String, String)>)>, Unreadable> {
        if self.licensing == Licensing::No {
            return Ok(None);
        }
        match &self.line {
            Some(Err(why)) => return Err(*why),
            Some(Ok(line)) if line.system == System::ClearKey => return Ok(Some((line.url.clone(), line.headers.clone()))),
            Some(Ok(_)) => return Ok(None),
            None if self.licensing == Licensing::Given => return Ok(None),
            None => {}
        }
        let known = self.seen.iter().rev().filter(|p| p.system == System::ClearKey);
        let known = known.filter_map(|p| Some((p, Url::parse(p.address.as_deref()?).ok()?)));
        // En sändning kan ha en adress för varje nyckel.
        let best = known.max_by_key(|(p, _)| p.ids.iter().any(|id| ids.contains(id)));
        Ok(best.map(|(_, url)| (url, Vec::new())))
    }

    fn settle(&mut self, ids: &[Id], result: Result<Vec<(Id, Id)>, Outcome>) {
        let now = Instant::now();
        let mut outcome = result.as_ref().err().copied().unwrap_or(Outcome::Granted);
        // Kom det nycklar över huvud taget är servern på vår sida.
        self.row = if result.as_ref().is_ok_and(|keys| !keys.is_empty()) { 0 } else { self.row.saturating_add(1) };
        self.quiet = self.row.checked_sub(PATIENCE).map(|more| now + (AGAIN * (1 << more.min(8))).min(LATEST));
        for (id, key) in result.unwrap_or_default() {
            self.keys.retain(|k| k.0 != id);
            if self.keys.len() >= MOST_KEYS {
                self.keys.remove(0);
            }
            self.keys.push((id, key));
        }
        for id in ids {
            let before = self.failed.iter().position(|f| f.id == *id).map(|at| self.failed.remove(at));
            if self.key(id).is_some() {
                continue;
            }
            if outcome == Outcome::Granted {
                outcome = Outcome::Missing;
            }
            let wait = before.map_or(AGAIN, |f| (2 * f.wait).min(LATEST));
            if self.failed.len() >= MOST_KEYS {
                self.failed.remove(0);
            }
            self.failed.push(Failed { id: *id, until: now + wait, wait });
        }
        self.outcome = Some(outcome);
        self.wanted.retain(|id| !ids.contains(id));
        (self.taken, self.lonely) = (false, Duration::ZERO);
    }
}

impl Vault {
    pub fn new(licensing: Licensing) -> Self {
        let vault = Self::default();
        vault.lock().licensing = licensing;
        vault
    }

    fn lock(&self) -> MutexGuard<'_, State> {
        self.0.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Strömmen säger att den har de här. Samma sak flera gånger gör inget.
    pub fn note(&self, found: impl IntoIterator<Item = Protection>) {
        let mut found = found.into_iter().peekable();
        if found.peek().is_none() {
            return;
        }
        let mut state = self.lock();
        for protection in found {
            if state.seen.contains(&protection) {
                continue;
            }
            if state.seen.len() >= MOST {
                state.seen.remove(0);
            }
            state.seen.push(protection);
        }
    }

    /// Skydden, i den ordning de har kommit.
    pub fn protections(&self) -> Vec<Protection> {
        self.lock().seen.clone()
    }

    pub fn systems(&self) -> Systems {
        self.lock().seen.iter().map(|p| p.system).collect()
    }

    /// Hur det gick när en nyckel behövdes senast. Inget när ingen har behövts, eller när det
    /// inte finns någon att fråga.
    pub fn outcome(&self) -> Option<Outcome> {
        self.lock().outcome
    }

    /// Orsaken när något inte går att låsa upp. Är servern borta är det nätet det är fel på.
    pub fn cause(&self) -> Cause {
        if let Some(Outcome::Silent(cause)) = self.outcome() { cause } else { Cause::Key }
    }

    /// Det som användaren har angett: nycklar, eller vem som ska frågas.
    pub(crate) fn equip(&self, given: &[(Option<Id>, Id)], line: Option<Result<License, Unreadable>>) {
        let mut state = self.lock();
        (state.given, state.line) = (given.to_vec(), line);
    }

    /// Den som anropar har en förbindelse, och tar hand om beställningarna.
    pub(crate) fn serve(&self) {
        self.lock().served = true;
    }

    /// En given nyckel går före en hämtad.
    pub fn key(&self, id: &Id) -> Option<Id> {
        self.lock().key(id)
    }

    /// De här nycklarna behövs. Sant när det är värt att vänta på dem.
    pub(crate) fn want(&self, ids: &[Id]) -> bool {
        if ids.is_empty() {
            return false;
        }
        let mut state = self.lock();
        let now = Instant::now();
        let ids: Vec<Id> = ids.iter().copied().filter(|id| state.key(id).is_none() && !state.failed.iter().any(|f| f.id == *id && f.until > now)).collect();
        if ids.is_empty() || state.quiet.is_some_and(|until| until > now) {
            return false;
        }
        match state.address(&ids) {
            Err(Unreadable) => {
                state.outcome = Some(Outcome::Unreadable);
                return false;
            }
            Ok(None) => return false,
            Ok(Some(_)) if !state.served => return false,
            Ok(Some(_)) => {}
        }
        for id in ids {
            if state.wanted.len() < MOST_KEYS && !state.wanted.contains(&id) {
                state.wanted.push(id);
            }
        }
        self.0.changed.notify_all();
        true
    }

    /// Väntar någon på ett svar?
    pub(crate) fn is_waiting(&self) -> bool {
        !self.lock().wanted.is_empty()
    }

    /// Väntar en liten stund på den som frågar.
    pub(crate) fn rest(&self, time: Duration) {
        let state = self.lock();
        if state.wanted.is_empty() {
            return;
        }
        let begun = Instant::now();
        let mut state = self.0.changed.wait_timeout(state, time).unwrap_or_else(|e| e.into_inner()).0;
        if state.taken || state.wanted.is_empty() {
            return;
        }
        state.lonely += begun.elapsed();
        if state.lonely > LONELY {
            let ids = std::mem::take(&mut state.wanted);
            state.settle(&ids, Err(Outcome::Silent(Cause::Silent)));
        }
    }

    /// Beställningen, om ingen annan har tagit den.
    pub(crate) fn take(&self) -> Option<Order> {
        let mut state = self.lock();
        if state.taken || state.wanted.is_empty() {
            return None;
        }
        let ids = state.wanted.clone();
        let Ok(Some((url, headers))) = state.address(&ids) else {
            state.settle(&ids, Err(Outcome::Missing));
            return None;
        };
        state.taken = true;
        let patient = state.row == 0 && !state.failed.iter().any(|f| ids.contains(&f.id));
        Some(Order { ids, url, headers, patient })
    }

    /// Den som tog beställningen blev avbruten.
    pub(crate) fn give_back(&self) {
        self.lock().taken = false;
        self.0.changed.notify_all();
    }

    pub(crate) fn answer(&self, ids: &[Id], result: Result<Vec<(Id, Id)>, Outcome>) {
        self.lock().settle(ids, result);
        self.0.changed.notify_all();
    }

    /// Varför något inte går att låsa upp, till exempel "bilden" som är "krypterad". `given`:
    /// användaren har angett nycklar.
    pub(crate) fn why(&self, what: &str, locked: &str, given: bool) -> String {
        let state = self.lock();
        let systems: Systems = state.seen.iter().map(|p| p.system).collect();
        let tail = match state.outcome {
            Some(Outcome::Unreadable) => "licensraden går inte att läsa".into(),
            Some(Outcome::Refused(code)) => format!("licensservern nekade ({code})"),
            Some(Outcome::Silent(_)) => "licensservern svarade inte".into(),
            Some(Outcome::Wrong) => "licensserverns svar går inte att förstå".into(),
            Some(Outcome::Missing) => "licensen saknar nyckeln".into(),
            _ if given => "nyckeln passar inte".into(),
            _ if !systems.has(System::ClearKey) && !systems.foreign().is_empty() => {
                return format!("{what} är låst med {}, som inte stöds här", systems.foreign());
            }
            _ => "nyckeln saknas".into(),
        };
        format!("{what} är {locked} och {tail}")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn samma_skydd_sags_en_gang_och_gamla_faller_bort() {
        let vault = Vault::default();
        let some = |n: u8| Protection { ids: vec![[n; 16]], ..Protection::new(System::Widevine) };
        vault.note([some(1), some(1), Protection::new(System::PlayReady)]);
        vault.clone().note([some(1)]);
        assert_eq!((vault.protections().len(), vault.systems().to_string()), (2, "Widevine och PlayReady".into()));
        vault.note((0..200).map(some));
        assert_eq!((vault.protections().len(), vault.protections()[63].ids[0]), (MOST, [199; 16]));
    }

    fn clear(address: &str, id: Id) -> Protection {
        Protection { ids: vec![id], address: Some(address.into()), ..Protection::new(System::ClearKey) }
    }

    #[test]
    fn bestallningar_och_svar() {
        let vault = Vault::default();
        let (a, b, key) = ([1; 16], [2; 16], [9; 16]);
        assert!(!vault.want(&[a]) && !vault.is_waiting(), "ingen adress");
        vault.note([clear("https://en/a", a), clear("https://en/b", b)]);
        assert!(!vault.want(&[a]), "ingen som kan fråga");
        vault.serve();
        assert!(vault.want(&[a]) && vault.is_waiting() && vault.key(&a).is_none());
        let order = vault.take().unwrap();
        assert_eq!((order.ids, order.url.target.as_str(), order.patient), (vec![a], "/a", true));
        assert!(vault.take().is_none(), "bara en frågar");
        assert!(vault.want(&[b]), "en till kommer på köpet");
        vault.answer(&[a], Ok(vec![(a, key)]));
        assert_eq!((vault.key(&a), vault.outcome()), (Some(key), Some(Outcome::Granted)));
        assert_eq!(vault.take().unwrap().url.target, "/b");
        vault.answer(&[b], Err(Outcome::Refused(403)));
        // Ett nej frågar vi inte om genast.
        assert!(!vault.want(&[a, b]) && !vault.is_waiting());
        assert_eq!(vault.why("bilden", "krypterad", false), "bilden är krypterad och licensservern nekade (403)");
    }

    #[test]
    fn raden_gar_fore_strommen_och_nyckeln_fore_raden() {
        let vault = Vault::default();
        vault.serve();
        vault.note([clear("https://strom/a", [1; 16])]);
        let line = |text| License::parse(Some(System::ClearKey), text);
        vault.equip(&[], line("https://rad/b|X=1"));
        assert!(vault.want(&[[1; 16]]));
        let order = vault.take().unwrap();
        assert_eq!((order.url.host.as_str(), order.headers.len()), ("rad", 1));
        vault.answer(&order.ids, Err(Outcome::Wrong));
        // En rad vi inte kan följa ersätts inte av strömmens adress.
        vault.equip(&[], line("https://rad/b||b{SSM}|"));
        assert!(!vault.want(&[[2; 16]]));
        assert_eq!((vault.outcome(), vault.cause()), (Some(Outcome::Unreadable), Cause::Key));
        vault.equip(&[(None, [7; 16])], line("https://rad/b"));
        assert!(!vault.want(&[[2; 16]]) && vault.key(&[2; 16]) == Some([7; 16]));
        // Utan rad följer inga rubriker med till strömmens adress.
        vault.equip(&[], None);
        assert!(vault.want(&[[3; 16]]));
        assert_eq!(vault.take().map(|o| (o.url.host, o.headers.len())), Some(("strom".into(), 0)));
    }

    #[test]
    fn vem_som_far_fragas() {
        let line = || License::parse(Some(System::ClearKey), "https://rad/b");
        for (licensing, from_line, from_stream) in [(Licensing::Stream, true, true), (Licensing::Given, true, false), (Licensing::No, false, false)] {
            let vault = Vault::new(licensing);
            vault.serve();
            vault.note([clear("https://strom/a", [1; 16])]);
            assert_eq!((vault.want(&[[1; 16]]), vault.is_waiting(), vault.outcome()), (from_stream, from_stream, None), "{licensing:?}");
            let vault = Vault::new(licensing);
            vault.serve();
            vault.equip(&[], line());
            assert_eq!(vault.want(&[[1; 16]]), from_line, "{licensing:?}");
            vault.equip(&[(None, [7; 16])], None);
            assert_eq!(vault.key(&[1; 16]), Some([7; 16]), "{licensing:?}");
        }
        // Frågas ingen spelar det ingen roll om raden går att läsa.
        let vault = Vault::new(Licensing::No);
        vault.equip(&[], License::parse(Some(System::ClearKey), "https://rad/b||b{SSM}|"));
        assert!(!vault.want(&[[1; 16]]) && vault.outcome().is_none());
    }

    #[test]
    fn manga_nej_i_rad_ger_en_paus() {
        let vault = Vault::default();
        vault.serve();
        vault.equip(&[], License::parse(Some(System::ClearKey), "https://rad/b"));
        let ask = |n: u8, result| {
            let asked = vault.want(&[[n; 16]]);
            if asked {
                let order = vault.take().unwrap();
                vault.answer(&order.ids, result);
            }
            asked
        };
        // En nyckel som kommer börjar om räkningen.
        assert!(ask(1, Err(Outcome::Wrong)) && ask(2, Ok(Vec::new())) && ask(3, Ok(vec![([3; 16], [9; 16])])));
        let asked = (4..200).filter(|n| ask(*n, Err(Outcome::Refused(403)))).count();
        assert_eq!((asked, vault.outcome()), (PATIENCE as usize, Some(Outcome::Refused(403))));
        assert!(vault.key(&[3; 16]).is_some() && !vault.is_waiting());
        // Hur många namn som än behövs på en gång blir frågan inte större än så.
        let vault = Vault::default();
        vault.serve();
        vault.equip(&[], License::parse(Some(System::ClearKey), "https://rad/b"));
        let many: Vec<Id> = (0..5000u128).map(u128::to_be_bytes).collect();
        assert!(vault.want(&many) && vault.take().unwrap().ids.len() == MOST_KEYS);
    }

    #[test]
    fn beskedet_sager_vilket_skydd_det_ar() {
        let vault = Vault::default();
        assert_eq!(vault.why("bilden", "krypterad", false), "bilden är krypterad och nyckeln saknas");
        vault.note([Protection::new(System::Widevine), Protection::new(System::Common), Protection::new(System::PlayReady)]);
        assert_eq!(vault.why("bilden", "krypterad", false), "bilden är låst med Widevine och PlayReady, som inte stöds här");
        // Finns ClearKey är det bara nyckeln som fattas.
        vault.note([Protection::new(System::ClearKey)]);
        assert_eq!(vault.why("bilden", "krypterad", false), "bilden är krypterad och nyckeln saknas");
    }
}
