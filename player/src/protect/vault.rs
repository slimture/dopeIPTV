//! What everyone reading the same stream knows about its protection, and the keys fetched for it.
//! The playlists, the files and the player each have their own thread and share the same one.
//!
//! Whoever reads the file notices that a key is missing, but it is the one with the connection
//! that asks the license server: many accounts allow only one. Therefore an order is left
//! here (`want`), and the reader holds the encrypted part until it is answered.
use super::widevine::{self, Maker, Module, Session};
use super::{Id, License, Protection, System, Systems, license::Unreadable};
use crate::net::Cause;
use crate::net::url::Url;
use std::fmt;
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// This many different protections are kept. A broadcast can change any number of times.
const MOST: usize = 64;
const MOST_KEYS: usize = 1000;
/// We have this many sessions open with the system. It does not have room for any number of them.
const MOST_SESSIONS: usize = 8;
/// Whoever has no connection of its own waits this long for someone else to ask. The one
/// recording from memory may be the only one left.
const LONELY: Duration = Duration::from_secs(15);
/// It takes this long before we ask again for a key that could not be had. Twice as
/// long each time.
const AGAIN: Duration = Duration::from_secs(30);
const LATEST: Duration = Duration::from_secs(300);

/// This many requests in a row may fail. After that it takes equally long before the next, also when it
/// is for a new key: a broadcast that changes often must not ask all the time.
const PATIENCE: u32 = 3;

/// Who may be asked for keys. Given keys always work.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Licensing {
    /// The one that is given, and otherwise the one the stream itself states.
    #[default]
    Stream,
    /// Only the one that is given.
    Given,
    /// Nobody.
    No,
}

/// How it went to get a key.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Outcome {
    /// The key came.
    Granted,
    /// The license line asks for something we do not do, so the server has not been asked.
    Unreadable,
    /// The server said no, with this code.
    Refused(u16),
    /// The server could not be reached or did not answer.
    Silent(Cause),
    /// The response was not a license.
    Wrong,
    /// The response was a license, but without the key.
    Missing,
    /// The device has no usable Widevine.
    Unsupported,
    /// There is one to ask, but `Licensing` does not allow it.
    Forbidden,
}

/// Who makes the request and receives the response.
#[derive(Clone)]
pub enum Way {
    /// We ourselves.
    Clear,
    /// The system's Widevine. A session that already exists is only to get a new license.
    System { pssh: Vec<u8>, session: Option<Arc<Session>> },
}

/// A request to the license server.
pub struct Order {
    pub way: Way,
    pub ids: Vec<Id>,
    pub url: Url,
    pub headers: Vec<(String, String)>,
    /// The first time anyone asks for these, so it is worth trying several times.
    pub patient: bool,
}

struct Failed {
    id: Id,
    until: Instant,
    wait: Duration,
}

/// Where a request is to go.
type Route = (Way, Url, Vec<(String, String)>);

/// What the user has given about Widevine, and the way to the system.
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
    /// Someone with a connection reads from here.
    served: bool,
    wanted: Vec<Id>,
    /// Someone has waited this long without the order being taken.
    lonely: Duration,
    /// Someone has taken the order.
    taken: bool,
    failed: Vec<Failed>,
    /// This many requests in a row have failed, and this long we do not ask for anything at all.
    row: u32,
    quiet: Option<Instant>,
    outcome: Option<Outcome>,
    device: Device,
    /// The latest that the stream said a Widevine license is to cover.
    pssh: Vec<u8>,
    module: Option<Arc<Module>>,
    /// Which session has the key.
    opened: Vec<(Id, Arc<Session>)>,
    /// The stream has been decrypted by the system. Then none of it may be saved.
    sealed: bool,
    /// The earliest time at which we try to renew a license again.
    renew_after: Option<Instant>,
}

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
}

#[derive(Clone, Default)]
pub struct Vault(Arc<Shared>);

/// The same stream, not the same content.
impl PartialEq for Vault {
    fn eq(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.0, &other.0)
    }
}

impl Eq for Vault {}

/// Neither keys nor addresses.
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

    /// The address that the stream itself states.
    fn stated(&self, system: System, ids: &[Id]) -> Option<Url> {
        let known = self.seen.iter().rev().filter(|p| p.system == system);
        let known = known.filter_map(|p| Some((p, Url::parse(p.address.as_deref()?).ok()?)));
        // A broadcast can have an address for each key.
        known.max_by_key(|(p, _)| p.ids.iter().any(|id| ids.contains(id))).map(|(_, url)| url)
    }

    /// What the license is to cover: the protection that names the key, otherwise what the stream said last.
    fn pssh(&self, ids: &[Id]) -> Option<Vec<u8>> {
        let mut ours = self.seen.iter().rev().filter(|p| p.system == System::Widevine && !p.pssh.is_empty());
        let has = |p: &&Protection| p.ids.iter().chain(&widevine::ids(&p.pssh)).any(|id| ids.contains(id));
        ours.find(has).map(|p| p.pssh.clone()).or_else(|| Some(self.pssh.clone()).filter(|p| !p.is_empty()))
    }

    /// Where the request is to go: the license line first, otherwise the address the stream itself states.
    /// Then none of the headers of the line come along.
    fn route(&self, ids: &[Id]) -> Result<Option<Route>, Unreadable> {
        self.route_as(self.licensing, ids)
    }

    /// Is there one to ask, that may not be asked?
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
        // The oldest session has to go. If it is still in use it lives until that is done.
        let mut all: Vec<Arc<Session>> = Vec::new();
        for (_, session) in self.opened.iter().rev() {
            if !all.iter().any(|s| Arc::ptr_eq(s, session)) {
                all.push(session.clone());
            }
        }
        all.truncate(MOST_SESSIONS);
        self.opened.retain(|o| all.iter().any(|s| Arc::ptr_eq(s, &o.1)));
    }

    /// The one the system wants a new license for.
    fn due(&self) -> Option<Arc<Session>> {
        let ready = self.renew_after.is_none_or(|at| at <= Instant::now());
        self.opened.iter().find(|o| ready && o.1.is_due() && !o.1.is_lost()).map(|o| o.1.clone())
    }

    fn settle(&mut self, ids: &[Id], result: Result<Vec<(Id, Id)>, Outcome>) {
        let now = Instant::now();
        let mut outcome = result.as_ref().err().copied().unwrap_or(Outcome::Granted);
        // If any keys came at all, the server is on our side. The system's keys show in the session.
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

    /// The stream says it has these. The same thing several times does no harm.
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

    /// The protections, in the order they have come.
    pub fn protections(&self) -> Vec<Protection> {
        self.lock().seen.clone()
    }

    /// The link that Apple's player needs to ask for the key, the latest the stream has stated.
    pub fn fairplay_link(&self) -> Option<String> {
        let state = self.lock();
        let mut links = state.seen.iter().rev().filter(|p| p.system == System::FairPlay).filter_map(|p| p.address.as_ref());
        links.find(|a| a.get(..6).is_some_and(|start| start.eq_ignore_ascii_case("skd://"))).cloned()
    }

    pub fn systems(&self) -> Systems {
        self.lock().seen.iter().map(|p| p.system).collect()
    }

    /// How it went when a key was last needed. Nothing when none has been needed, or when
    /// there is nobody to ask.
    pub fn outcome(&self) -> Option<Outcome> {
        self.lock().outcome
    }

    /// The cause when something cannot be decrypted. If the server is gone, the network is at fault.
    pub fn cause(&self) -> Cause {
        if let Some(Outcome::Silent(cause)) = self.outcome() { cause } else { Cause::Key }
    }

    /// What the user has given: keys, or who to ask.
    pub(crate) fn equip(&self, given: &[(Option<Id>, Id)], line: Option<Result<License, Unreadable>>) {
        let mut state = self.lock();
        (state.given, state.line) = (given.to_vec(), line);
    }

    /// Like `equip`, for Widevine. `system` exists only where the device can have it.
    pub(crate) fn equip_device(&self, device: Device) {
        self.lock().device = device;
    }

    /// The session that has the key, when it is the system that decrypts. It may be lost, and then
    /// a new one is on its way.
    pub(crate) fn session(&self, id: &Id) -> Option<Arc<Session>> {
        self.lock().session(id).cloned()
    }

    /// True when the system decrypts the stream. Then none of it may be saved.
    pub fn is_sealed(&self) -> bool {
        self.lock().sealed
    }

    /// The Widevine level of the device, "L1" or "L3". Empty when it is not used.
    pub fn level(&self) -> String {
        self.lock().module.as_ref().map(|m| m.level().into()).unwrap_or_default()
    }

    /// The system's module, created the first time it is needed.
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

    /// The session was lost. What it had the keys for needs a new one.
    pub(crate) fn lose(&self, session: &Arc<Session>) {
        session.lose();
        let ids: Vec<Id> = self.lock().opened.iter().filter(|o| Arc::ptr_eq(&o.1, session)).map(|o| o.0).collect();
        self.want(&ids);
    }

    /// Is the key ordered and on its way?
    pub(crate) fn is_wanted(&self, id: &Id) -> bool {
        self.lock().wanted.contains(id)
    }

    /// Is there anything to ask the license server for? Also a license to be renewed, and nobody
    /// waits for that.
    pub(crate) fn has_work(&self) -> bool {
        let state = self.lock();
        !state.wanted.is_empty() || !state.taken && state.due().is_some()
    }

    /// The caller has a connection, and takes care of the orders.
    pub(crate) fn serve(&self) {
        self.lock().served = true;
    }

    /// A given key goes before a fetched one.
    pub fn key(&self, id: &Id) -> Option<Id> {
        self.lock().key(id)
    }

    /// These keys are needed. True when it is worth waiting for them.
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
            // The same license as one we already have. The server gives no more than that.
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

    /// Is anyone waiting for an answer?
    pub(crate) fn is_waiting(&self) -> bool {
        !self.lock().wanted.is_empty()
    }

    /// Waits a short while for the one asking.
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

    /// The order, if nobody else has taken it.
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
        // One license at a time: the first key, and the others that belong to the same one.
        let mut ids = state.wanted.clone();
        let mut route = state.route(&ids[..1]);
        if let Ok(Some((Way::System { pssh, session }, ..))) = &mut route {
            ids.retain(|id| *id == state.wanted[0] || matches!(state.route(&[*id]), Ok(Some((Way::System { pssh: other, .. }, ..))) if other == *pssh));
            if let Some(session) = session.take().filter(|s| !s.is_lost()) {
                // It came while these were waiting.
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

    /// Whoever took the order was interrupted.
    pub(crate) fn give_back(&self) {
        self.lock().taken = false;
        self.0.changed.notify_all();
    }

    pub(crate) fn answer(&self, ids: &[Id], result: Result<Vec<(Id, Id)>, Outcome>) {
        self.lock().settle(ids, result);
        self.0.changed.notify_all();
    }

    /// Like `answer`, when the system has the keys.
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
            // The old license may still be valid. If it has run out, that shows when the picture is decrypted.
            Err(_) if renewal => {
                state.renew_after = Some(Instant::now() + AGAIN);
                (state.taken, state.lonely) = (false, Duration::ZERO);
            }
            Err(outcome) => state.settle(&order.ids, Err(outcome)),
        }
        drop(state);
        self.0.changed.notify_all();
    }

    /// Why something cannot be decrypted, for example "the picture" that is "encrypted". `given`:
    /// the user has given keys.
    pub(crate) fn why(&self, what: &str, locked: &str, given: bool) -> String {
        let state = self.lock();
        let systems: Systems = state.seen.iter().map(|p| p.system).collect();
        let tail = match state.outcome {
            Some(Outcome::Unreadable) => "the license line can't be read".into(),
            Some(Outcome::Refused(code)) => format!("the license server refused ({code})"),
            Some(Outcome::Silent(_)) => "the license server did not answer".into(),
            Some(Outcome::Wrong) => "the license server's answer can't be understood".into(),
            Some(Outcome::Missing) => "the license lacks the key".into(),
            Some(Outcome::Unsupported) => return format!("{what} is locked with Widevine, which the device does not support"),
            _ if given => "the key does not fit".into(),
            _ if state.device.system.is_some() && systems.has(System::Widevine) && !systems.has(System::ClearKey) => {
                let lacks = match &state.device.line {
                    _ if state.pssh.is_empty() => "the stream does not say which license it needs",
                    None => "the address of the license is missing",
                    Some(_) if state.licensing == Licensing::No => "no license may be fetched",
                    Some(_) if !state.served => "the license is only fetched for streams from the network",
                    Some(_) => "the key is missing",
                };
                return format!("{what} is locked with Widevine and {lacks}");
            }
            _ if !systems.has(System::ClearKey) && !systems.foreign().is_empty() => {
                return format!("{what} is locked with {}, which is not supported here", systems.foreign());
            }
            _ => "the key is missing".into(),
        };
        format!("{what} is {locked} and {tail}")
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
        assert_eq!((vault.protections().len(), vault.systems().to_string()), (2, "Widevine and PlayReady".into()));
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
        // After a no we do not ask again at once.
        assert!(!vault.want(&[a, b]) && !vault.is_waiting());
        assert_eq!(vault.why("the picture", "encrypted", false), "the picture is encrypted and the license server refused (403)");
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
        // A line we cannot follow is not replaced by the address of the stream.
        vault.equip(&[], line("https://rad/b||b{SSM}|"));
        assert!(!vault.want(&[[2; 16]]));
        assert_eq!((vault.outcome(), vault.cause()), (Some(Outcome::Unreadable), Cause::Key));
        vault.equip(&[(None, [7; 16])], line("https://rad/b"));
        assert!(!vault.want(&[[2; 16]]) && vault.key(&[2; 16]) == Some([7; 16]));
        // Without a line no headers come along to the address of the stream.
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
            // If there is nobody to ask, it is not forbidden.
            let vault = Vault::new(licensing);
            assert!(!vault.want(&[[1; 16]]) && vault.outcome().is_none(), "{licensing:?}");
            let vault = Vault::new(licensing);
            vault.serve();
            vault.equip(&[], line());
            assert_eq!(vault.want(&[[1; 16]]), from_line, "{licensing:?}");
            vault.equip(&[(None, [7; 16])], None);
            assert_eq!(vault.key(&[1; 16]), Some([7; 16]), "{licensing:?}");
        }
        // If nobody is asked it does not matter whether the line can be read.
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
        // ClearKey goes first when nobody has given a line for Widevine, because then we can do it all ourselves.
        assert_eq!(ask(Stream, None, system(), vec![wide(1), clear("https://egen/a", [1; 16])]), Some((false, "egen".into(), 0)));
        assert_eq!(ask(Stream, line(), system(), vec![wide(1), clear("https://egen/a", [1; 16])]), Some((true, "rad".into(), 1)));
        // Two licenses are requested separately, and only for what the stream has stated.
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
        // A key that comes restarts the count.
        assert!(ask(1, Err(Outcome::Wrong)) && ask(2, Ok(Vec::new())) && ask(3, Ok(vec![([3; 16], [9; 16])])));
        let asked = (4..200).filter(|n| ask(*n, Err(Outcome::Refused(403)))).count();
        assert_eq!((asked, vault.outcome()), (PATIENCE as usize, Some(Outcome::Refused(403))));
        assert!(vault.key(&[3; 16]).is_some() && !vault.is_waiting());
        // However many names are needed at once, the request does not get larger than this.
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
        assert_eq!(vault.why("the picture", "encrypted", false), "the picture is encrypted and the key is missing");
        vault.note([Protection::new(System::Widevine), Protection::new(System::Common), Protection::new(System::PlayReady)]);
        assert_eq!(vault.why("the picture", "encrypted", false), "the picture is locked with Widevine and PlayReady, which is not supported here");
        // If there is ClearKey, only the key is missing.
        vault.note([Protection::new(System::ClearKey)]);
        assert_eq!(vault.why("the picture", "encrypted", false), "the picture is encrypted and the key is missing");
    }
}
