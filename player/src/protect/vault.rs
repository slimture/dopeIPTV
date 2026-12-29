//! Det alla som läser samma ström vet om dess skydd, och nycklarna som har hämtats till den.
//! Listorna, filerna och spelaren har varsin tråd och delar samma.
//!
//! Den som läser filen märker att en nyckel saknas, men det är den som har förbindelsen
//! som frågar licensservern: många konton tillåter bara en. Därför lämnas en beställning
//! här (`want`), och läsaren väntar med det låsta tills den är besvarad.
use super::widevine::{self, Maker, Module, Session};
use super::{Id, License, Protection, System, Systems, license::Unreadable};
use crate::net::Cause;
use crate::net::url::Url;
use std::fmt;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// Så många olika skydd sparas. En sändning kan byta hur ofta som helst.
const MOST: usize = 64;
const MOST_KEYS: usize = 1000;
/// Så många sessioner har vi öppna hos systemet. Det har inte plats för hur många som helst.
const MOST_SESSIONS: usize = 8;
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
    /// Enheten har inget Widevine som går att använda.
    Unsupported,
    /// Det finns en att fråga, men `Licensing` tillåter det inte.
    Forbidden,
}

/// Vem som ställer frågan och tar emot svaret.
#[derive(Clone)]
pub enum Way {
    /// Vi själva.
    Clear,
    /// Systemets Widevine. En session som redan finns ska bara få en ny licens.
    System { pssh: Vec<u8>, session: Option<Arc<Session>> },
}

/// En fråga till licensservern.
pub struct Order {
    pub way: Way,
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

/// Vart en fråga ska.
type Route = (Way, Url, Vec<(String, String)>);

/// Det som användaren har angett om Widevine, och vägen till systemet.
#[derive(Clone, Default)]
pub(crate) struct Device {
    pub line: Option<Result<License, Unreadable>>,
    pub system: Option<Maker>,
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
    device: Device,
    /// Det senaste som strömmen sade att en licens för Widevine ska gälla.
    pssh: Vec<u8>,
    module: Option<Arc<Module>>,
    /// Vilken session som har nyckeln.
    opened: Vec<(Id, Arc<Session>)>,
    /// Strömmen har låsts upp av systemet. Då får inget av den sparas.
    sealed: bool,
    /// Tidigast då försöker vi förnya en licens igen.
    renew_after: Option<Instant>,
}

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
}

#[derive(Clone, Default)]
pub struct Vault(Arc<Shared>);

/// Samma ström, inte samma innehåll.
impl PartialEq for Vault {
    fn eq(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.0, &other.0)
    }
}

impl Eq for Vault {}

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

    fn session(&self, id: &Id) -> Option<&Arc<Session>> {
        self.opened.iter().find(|o| o.0 == *id).map(|o| &o.1)
    }

    fn is_known(&self, id: &Id) -> bool {
        self.key(id).is_some() || self.session(id).is_some_and(|s| !s.is_lost())
    }

    /// Adressen som strömmen själv säger.
    fn stated(&self, system: System, ids: &[Id]) -> Option<Url> {
        let known = self.seen.iter().rev().filter(|p| p.system == system);
        let known = known.filter_map(|p| Some((p, Url::parse(p.address.as_deref()?).ok()?)));
        // En sändning kan ha en adress för varje nyckel.
        known.max_by_key(|(p, _)| p.ids.iter().any(|id| ids.contains(id))).map(|(_, url)| url)
    }

    /// Det som licensen ska gälla: skyddet som nämner nyckeln, annars det som strömmen sade sist.
    fn pssh(&self, ids: &[Id]) -> Option<Vec<u8>> {
        let mut ours = self.seen.iter().rev().filter(|p| p.system == System::Widevine && !p.pssh.is_empty());
        let has = |p: &&Protection| p.ids.iter().chain(&widevine::ids(&p.pssh)).any(|id| ids.contains(id));
        ours.find(has).map(|p| p.pssh.clone()).or_else(|| Some(self.pssh.clone()).filter(|p| !p.is_empty()))
    }

    /// Vart frågan ska: licensraden först, annars den adress som strömmen själv säger. Då följer
    /// inga av radens rubriker med.
    fn route(&self, ids: &[Id]) -> Result<Option<Route>, Unreadable> {
        self.route_as(self.licensing, ids)
    }

    /// Finns det en att fråga, som inte får frågas?
    fn is_forbidden(&self, ids: &[Id]) -> bool {
        matches!((self.route(ids), self.route_as(Licensing::Stream, ids)), (Ok(None), Ok(Some(_))))
    }

    fn route_as(&self, licensing: Licensing, ids: &[Id]) -> Result<Option<Route>, Unreadable> {
        if licensing == Licensing::No {
            return Ok(None);
        }
        match &self.line {
            Some(Err(why)) => return Err(*why),
            Some(Ok(line)) if line.system == System::ClearKey => return Ok(Some((Way::Clear, line.url.clone(), line.headers.clone()))),
            Some(Ok(_)) => return Ok(None),
            None => {}
        }
        let pssh = self.device.system.as_ref().and_then(|_| self.pssh(ids));
        let system = |pssh: Vec<u8>| {
            let session = self.opened.iter().find(|o| o.1.pssh == pssh).map(|o| o.1.clone());
            Way::System { pssh, session }
        };
        match (&self.device.line, pssh.clone()) {
            (Some(Err(why)), Some(_)) => return Err(*why),
            (Some(Ok(line)), Some(pssh)) => return Ok(Some((system(pssh), line.url.clone(), line.headers.clone()))),
            _ => {}
        }
        if licensing == Licensing::Given {
            return Ok(None);
        }
        if let Some(url) = self.stated(System::ClearKey, ids) {
            return Ok(Some((Way::Clear, url, Vec::new())));
        }
        Ok(pssh.and_then(|pssh| Some((system(pssh), self.stated(System::Widevine, ids)?, Vec::new()))))
    }

    fn open(&mut self, ids: &[Id], session: &Arc<Session>) {
        self.sealed = true;
        self.opened.retain(|o| !ids.contains(&o.0));
        self.opened.extend(ids.iter().map(|id| (*id, session.clone())));
        if self.opened.len() > MOST_KEYS {
            self.opened.remove(0);
        }
        // Den äldsta sessionen får gå. Används den ännu lever den tills det är klart.
        let mut all: Vec<Arc<Session>> = Vec::new();
        for (_, session) in self.opened.iter().rev() {
            if !all.iter().any(|s| Arc::ptr_eq(s, session)) {
                all.push(session.clone());
            }
        }
        all.truncate(MOST_SESSIONS);
        self.opened.retain(|o| all.iter().any(|s| Arc::ptr_eq(s, &o.1)));
    }

    /// Den som systemet vill ha en ny licens till.
    fn due(&self) -> Option<Arc<Session>> {
        let ready = self.renew_after.is_none_or(|at| at <= Instant::now());
        self.opened.iter().find(|o| ready && o.1.is_due() && !o.1.is_lost()).map(|o| o.1.clone())
    }

    fn settle(&mut self, ids: &[Id], result: Result<Vec<(Id, Id)>, Outcome>) {
        let now = Instant::now();
        let mut outcome = result.as_ref().err().copied().unwrap_or(Outcome::Granted);
        // Kom det nycklar över huvud taget är servern på vår sida. Systemets nycklar syns i sessionen.
        let granted = result.as_ref().is_ok_and(|keys| !keys.is_empty() || ids.iter().any(|id| self.session(id).is_some()));
        self.row = if granted { 0 } else { self.row.saturating_add(1) };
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
            if self.is_known(id) {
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
            if protection.system == System::Widevine && !protection.pssh.is_empty() {
                state.pssh.clone_from(&protection.pssh);
            }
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

    /// Länken som Apples spelare behöver för att be om nyckeln, den senaste som strömmen har sagt.
    pub fn fairplay_link(&self) -> Option<String> {
        let state = self.lock();
        let mut links = state.seen.iter().rev().filter(|p| p.system == System::FairPlay).filter_map(|p| p.address.as_ref());
        links.find(|a| a.get(..6).is_some_and(|start| start.eq_ignore_ascii_case("skd://"))).cloned()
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

    /// Som `equip`, för Widevine. `system` finns bara där enheten kan ha det.
    pub(crate) fn equip_device(&self, device: Device) {
        self.lock().device = device;
    }

    /// Sessionen som har nyckeln, när det är systemet som låser upp. Den kan vara förlorad, och då
    /// är en ny på väg.
    pub(crate) fn session(&self, id: &Id) -> Option<Arc<Session>> {
        self.lock().session(id).cloned()
    }

    /// Sant när systemet låser upp strömmen. Då får inget av den sparas.
    pub fn is_sealed(&self) -> bool {
        self.lock().sealed
    }

    /// Widevines nivå på enheten, "L1" eller "L3". Tom när det inte används.
    pub fn level(&self) -> String {
        self.lock().module.as_ref().map(|m| m.level().into()).unwrap_or_default()
    }

    /// Systemets modul, som görs första gången den behövs.
    pub(crate) fn module(&self, stop: &dyn Fn() -> bool) -> Result<Arc<Module>, widevine::Trouble> {
        let maker = {
            let state = self.lock();
            if let Some(module) = &state.module {
                return Ok(module.clone());
            }
            state.device.system.clone().ok_or(widevine::Trouble::Missing)?
        };
        let ndk = maker().map_err(|_| widevine::Trouble::Missing)?;
        let module = Module::new(&ndk, stop)?;
        self.lock().module = Some(module.clone());
        Ok(module)
    }

    /// Sessionen gick förlorad. Det som den hade nycklarna till behöver en ny.
    pub(crate) fn lose(&self, session: &Arc<Session>) {
        session.lose();
        let ids: Vec<Id> = self.lock().opened.iter().filter(|o| Arc::ptr_eq(&o.1, session)).map(|o| o.0).collect();
        self.want(&ids);
    }

    /// Är nyckeln beställd och på väg?
    pub(crate) fn is_wanted(&self, id: &Id) -> bool {
        self.lock().wanted.contains(id)
    }

    /// Finns något att fråga licensservern om? Också en licens som ska förnyas, och den väntar
    /// ingen på.
    pub(crate) fn has_work(&self) -> bool {
        let state = self.lock();
        !state.wanted.is_empty() || !state.taken && state.due().is_some()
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
        let ids: Vec<Id> = ids.iter().copied().filter(|id| !state.is_known(id) && !state.failed.iter().any(|f| f.id == *id && f.until > now)).collect();
        if ids.is_empty() {
            return false;
        }
        match state.route(&ids) {
            Err(Unreadable) => {
                state.outcome = Some(Outcome::Unreadable);
                return false;
            }
            Ok(None) => {
                if state.is_forbidden(&ids) {
                    state.outcome = Some(Outcome::Forbidden);
                }
                return false;
            }
            // Samma licens som en vi redan har. Mer än den ger inte servern.
            Ok(Some((Way::System { session: Some(session), .. }, ..))) if !session.is_lost() => {
                state.open(&ids, &session);
                return false;
            }
            Ok(Some(_)) if !state.served || state.quiet.is_some_and(|until| until > now) => return false,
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
        if state.taken {
            return None;
        }
        if state.wanted.is_empty() {
            let session = state.due()?;
            let ids: Vec<Id> = state.opened.iter().filter(|o| Arc::ptr_eq(&o.1, &session)).map(|o| o.0).collect();
            let Ok(Some((Way::System { pssh, .. }, url, headers))) = state.route(&ids) else {
                state.renew_after = Some(Instant::now() + LATEST);
                return None;
            };
            state.taken = true;
            return Some(Order { way: Way::System { pssh, session: Some(session) }, ids, url, headers, patient: false });
        }
        // En licens åt gången: den första nyckeln, och de andra som hör till samma.
        let mut ids = state.wanted.clone();
        let mut route = state.route(&ids[..1]);
        if let Ok(Some((Way::System { pssh, session }, ..))) = &mut route {
            ids.retain(|id| *id == state.wanted[0] || matches!(state.route(&[*id]), Ok(Some((Way::System { pssh: other, .. }, ..))) if other == *pssh));
            if let Some(session) = session.take().filter(|s| !s.is_lost()) {
                // Den kom medan de här väntade.
                state.open(&ids, &session);
                state.settle(&ids, Ok(Vec::new()));
                drop(state);
                self.0.changed.notify_all();
                return self.take();
            }
        } else {
            route = state.route(&ids);
        }
        let Ok(Some((way, url, headers))) = route else {
            state.settle(&ids, Err(Outcome::Missing));
            return None;
        };
        state.taken = true;
        let patient = state.row == 0 && !state.failed.iter().any(|f| ids.contains(&f.id));
        Some(Order { way, ids, url, headers, patient })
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

    /// Som `answer`, när systemet har nycklarna.
    pub(crate) fn answer_session(&self, order: &Order, result: Result<Arc<Session>, Outcome>) {
        let mut state = self.lock();
        let renewal = !state.wanted.iter().any(|id| order.ids.contains(id));
        match result {
            Ok(session) => {
                state.renew_after = None;
                if !renewal {
                    state.open(&order.ids, &session);
                }
                state.settle(&order.ids, Ok(Vec::new()));
            }
            // Den gamla licensen kan gälla ännu. Är den slut märks det när bilden ska låsas upp.
            Err(_) if renewal => {
                state.renew_after = Some(Instant::now() + AGAIN);
                (state.taken, state.lonely) = (false, Duration::ZERO);
            }
            Err(outcome) => state.settle(&order.ids, Err(outcome)),
        }
        drop(state);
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
            Some(Outcome::Unsupported) => return format!("{what} är låst med Widevine, som enheten inte har stöd för"),
            _ if given => "nyckeln passar inte".into(),
            _ if state.device.system.is_some() && systems.has(System::Widevine) && !systems.has(System::ClearKey) => {
                let lacks = match &state.device.line {
                    _ if state.pssh.is_empty() => "strömmen säger inte vilken licens den behöver",
                    None => "adressen till licensen saknas",
                    Some(_) if state.licensing == Licensing::No => "ingen licens får hämtas",
                    Some(_) if !state.served => "licensen hämtas bara till strömmar från nätet",
                    Some(_) => "nyckeln saknas",
                };
                return format!("{what} är låst med Widevine och {lacks}");
            }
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
            let outcome = Some(Outcome::Forbidden).filter(|_| !from_stream);
            assert_eq!((vault.want(&[[1; 16]]), vault.is_waiting(), vault.outcome()), (from_stream, from_stream, outcome), "{licensing:?}");
            // Finns det ingen att fråga är det inget förbud.
            let vault = Vault::new(licensing);
            assert!(!vault.want(&[[1; 16]]) && vault.outcome().is_none(), "{licensing:?}");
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
    fn widevine_fragas_bara_dar_systemet_finns() {
        let wide = |n: u8| Protection { address: Some(format!("https://strom/{n}")), ..Protection::from_data(System::Widevine, widevine::drm::SYSTEM, &[&[0x12, 16][..], &[n; 16]].concat()) };
        let maker: Maker = Arc::new(|| Err("finns inte".into()));
        let line = || License::parse(Some(System::Widevine), "https://rad/w|X=1");
        let ask = |licensing, line, system, seen: Vec<Protection>| {
            let vault = Vault::new(licensing);
            vault.lock().device = Device { line, system };
            vault.serve();
            vault.note(seen);
            vault.want(&[[1; 16]]);
            vault.take().map(|o| (matches!(o.way, Way::System { .. }), o.url.host, o.headers.len()))
        };
        let system = || Some(maker.clone());
        use Licensing::*;
        assert_eq!(ask(Stream, line(), None, vec![wide(1)]), None, "utan systemet");
        assert_eq!(ask(Stream, line(), system(), vec![wide(1)]), Some((true, "rad".into(), 1)));
        assert_eq!(ask(Stream, None, system(), vec![wide(1)]), Some((true, "strom".into(), 0)));
        assert_eq!(ask(Given, line(), system(), vec![wide(1)]), Some((true, "rad".into(), 1)));
        assert_eq!(ask(Given, None, system(), vec![wide(1)]), None);
        assert_eq!(ask(No, line(), system(), vec![wide(1)]), None);
        // ClearKey går före när ingen har angett en rad för Widevine, för då kan vi göra allt själva.
        assert_eq!(ask(Stream, None, system(), vec![wide(1), clear("https://egen/a", [1; 16])]), Some((false, "egen".into(), 0)));
        assert_eq!(ask(Stream, line(), system(), vec![wide(1), clear("https://egen/a", [1; 16])]), Some((true, "rad".into(), 1)));
        // Två licenser frågas var för sig, och bara om det som strömmen har sagt.
        let vault = Vault::default();
        vault.lock().device = Device { line: line(), system: system() };
        vault.serve();
        vault.note([wide(1), wide(2)]);
        assert!(vault.want(&[[1; 16], [2; 16]]));
        for n in [1, 2] {
            let order = vault.take().unwrap();
            assert!(order.ids == [[n; 16]] && matches!(&order.way, Way::System { pssh, session: None } if *pssh == wide(n).pssh));
            vault.answer_session(&order, Err(Outcome::Refused(403)));
        }
        assert!(vault.take().is_none() && !vault.is_sealed() && !vault.want(&[[1; 16]]));
        assert_eq!(vault.module(&|| false).err(), Some(widevine::Trouble::Missing));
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
    fn lanken_till_fairplay_ar_den_senaste() {
        let vault = Vault::default();
        let fair = |address: &str| Protection { address: Some(address.into()), ..Protection::new(System::FairPlay) };
        vault.note([Protection::new(System::FairPlay), clear("skd://fel", [1; 16]), fair("https://fel"), fair("å"), fair("skd:/å/")]);
        assert_eq!(vault.fairplay_link(), None);
        vault.note([fair("skd://ett"), fair("SKD://två"), fair("data:,x")]);
        assert_eq!(vault.fairplay_link().as_deref(), Some("SKD://två"));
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
