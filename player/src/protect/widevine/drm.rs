//! The system's Widevine: a thread that has the module, and the sessions in it.
//!
//! The calls can take several seconds on a slow phone, and one that hangs must not take down whoever
//! reads the stream. So everything is done on the module's thread, and the caller waits only so long.
use super::ndk::{self, Bytes, Drm, KeyStatus, Name, Ndk, Raw};
use crate::protect::Id;
use std::ffi::c_int;
use std::sync::mpsc::{RecvTimeoutError, Sender, channel};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

/// The number of Widevine.
pub const SYSTEM: Id = 0xedef8ba9_79d6_4ace_a3c8_27dcd51d21ed_u128.to_be_bytes();
/// A call may take this long.
const TIME: Duration = Duration::from_secs(10);
const STEP: Duration = Duration::from_millis(50);
/// No license has more keys than this.
const MOST_KEYS: usize = 1000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Trouble {
    Cancelled,
    /// The system did not answer in time.
    Silent,
    /// The device has no usable Widevine.
    Missing,
    /// `media_status_t`.
    Code(i32),
}

type Job = Box<dyn FnOnce(&Drm) + Send>;
type Stop<'a> = &'a dyn Fn() -> bool;

fn lock<T>(what: &Mutex<T>) -> MutexGuard<'_, T> {
    what.lock().unwrap_or_else(PoisonError::into_inner)
}

/// What the system has said about a session.
#[derive(Default)]
struct Status {
    keys: Vec<(Vec<u8>, i32)>,
    renew: bool,
    lost: bool,
}

type Board = Mutex<Vec<(Vec<u8>, Arc<Mutex<Status>>)>>;

/// The listeners are only told which module it concerns, so this says whose it is.
static ALL: Mutex<Vec<(usize, Arc<Board>)>> = Mutex::new(Vec::new());

/// # Safety
/// `session` is null or as the NDK promises.
unsafe fn tell(raw: Raw, session: *const Bytes, change: impl FnOnce(&mut Status)) {
    let Some(board) = lock(&ALL).iter().find(|a| a.0 == raw as usize).map(|a| a.1.clone()) else { return };
    // SAFETY: according to the above.
    let Some(id) = (unsafe { session.as_ref().map(|s| ndk::copy(s.data, s.size)) }) else { return };
    let status = lock(&board).iter().find(|s| s.0 == id).map(|s| s.1.clone());
    if let Some(status) = status {
        change(&mut lock(&status));
    }
}

unsafe extern "C" fn on_event(raw: Raw, session: *const Bytes, event: c_int, _: c_int, _: *const u8, _: usize) {
    // SAFETY: the system calls according to the NDK.
    unsafe {
        tell(raw, session, |s| match event {
            ndk::KEY_REQUIRED | ndk::KEY_EXPIRED => s.renew = true,
            ndk::SESSION_RECLAIMED => s.lost = true,
            _ => {}
        });
    }
}

unsafe extern "C" fn on_keys(raw: Raw, session: *const Bytes, keys: *const KeyStatus, count: usize, _: bool) {
    if keys.is_null() || count > MOST_KEYS {
        return;
    }
    // SAFETY: as above.
    unsafe {
        let keys = std::slice::from_raw_parts(keys, count).iter().map(|k| (ndk::copy(k.id.data, k.id.size), k.status)).collect();
        tell(raw, session, |s| s.keys = keys);
    }
}

/// Widevine on the device. Ends when the last session is closed.
pub struct Module {
    ndk: Arc<Ndk>,
    /// "L1" when everything is protected all the way to the screen, "L3" when it is only software.
    level: String,
    board: Arc<Board>,
    jobs: Sender<Job>,
}

impl Module {
    pub fn new(ndk: &Arc<Ndk>, stop: Stop) -> Result<Arc<Self>, Trouble> {
        let (jobs, work) = channel::<Job>();
        let (tell, told) = channel();
        let board = Arc::new(Board::default());
        let (theirs, own) = (ndk.clone(), board.clone());
        let run = move || {
            let Some(drm) = Drm::new(&theirs, &SYSTEM) else {
                let _ = tell.send(None);
                return;
            };
            let at = drm.raw as usize;
            lock(&ALL).push((at, own));
            drm.listen(on_event, on_keys);
            // If not even this works the module is broken, although the system said it existed.
            let level = drm.property(c"securityLevel").ok();
            let works = level.is_some();
            if tell.send(level).is_ok() && works {
                work.into_iter().for_each(|job| job(&drm));
            }
            lock(&ALL).retain(|a| a.0 != at);
        };
        std::thread::Builder::new().name("widevine".into()).spawn(run).map_err(|_| Trouble::Missing)?;
        let level = wait(&told, stop)?.ok_or(Trouble::Missing)?;
        Ok(Arc::new(Self { ndk: ndk.clone(), level, board, jobs }))
    }

    pub fn ndk(&self) -> &Arc<Ndk> {
        &self.ndk
    }

    pub fn level(&self) -> &str {
        &self.level
    }

    fn ask<T: Send + 'static>(&self, stop: Stop, job: impl FnOnce(&Drm) -> Result<T, i32> + Send + 'static) -> Result<T, Trouble> {
        let (tell, told) = channel();
        let job = move |drm: &Drm| drop(tell.send(job(drm)));
        self.jobs.send(Box::new(job)).map_err(|_| Trouble::Missing)?;
        wait(&told, stop)?.map_err(Trouble::Code)
    }

    /// The request for a certificate for the device, and where it is to go.
    pub fn provision(&self, stop: Stop) -> Result<(Vec<u8>, String), Trouble> {
        self.ask(stop, Drm::provision)
    }

    pub fn provisioned(&self, answer: Vec<u8>, stop: Stop) -> Result<(), Trouble> {
        self.ask(stop, move |drm| drm.provisioned(&answer))
    }
}

fn wait<T>(told: &std::sync::mpsc::Receiver<T>, stop: Stop) -> Result<T, Trouble> {
    let end = Instant::now() + TIME;
    loop {
        match told.recv_timeout(STEP) {
            Ok(answer) => return Ok(answer),
            Err(RecvTimeoutError::Disconnected) => return Err(Trouble::Missing),
            Err(_) if stop() => return Err(Trouble::Cancelled),
            Err(_) if Instant::now() > end => return Err(Trouble::Silent),
            Err(_) => {}
        }
    }
}

/// A session, with the keys of a license. They never come out here.
pub struct Session {
    module: Arc<Module>,
    name: Name,
    /// What the license covers.
    pub pssh: Vec<u8>,
    status: Arc<Mutex<Status>>,
}

impl Drop for Session {
    fn drop(&mut self) {
        lock(&self.module.board).retain(|s| !Arc::ptr_eq(&s.1, &self.status));
        let name = self.name.clone();
        let _ = self.module.jobs.send(Box::new(move |drm| drm.close(&name)));
    }
}

impl Session {
    pub fn open(module: &Arc<Module>, pssh: Vec<u8>, stop: Stop) -> Result<Arc<Self>, Trouble> {
        let board = module.board.clone();
        let (name, status) = module.ask(stop, move |drm| {
            let name = drm.open()?;
            let status = Arc::new(Mutex::new(Status::default()));
            lock(&board).push((name.id.clone(), status.clone()));
            Ok((name, status))
        })?;
        Ok(Arc::new(Self { module: module.clone(), name, pssh, status }))
    }

    /// The request to the license server.
    pub fn request(&self, stop: Stop) -> Result<Vec<u8>, Trouble> {
        let (name, pssh) = (self.name.clone(), self.pssh.clone());
        self.module.ask(stop, move |drm| drm.request(&name, &pssh))
    }

    /// The server's response.
    pub fn provide(&self, answer: Vec<u8>, stop: Stop) -> Result<(), Trouble> {
        lock(&self.status).renew = false;
        let name = self.name.clone();
        self.module.ask(stop, move |drm| drm.provide(&name, &answer))
    }

    pub fn module(&self) -> &Arc<Module> {
        &self.module
    }

    pub fn id(&self) -> &[u8] {
        &self.name.id
    }

    /// The system wants a new license.
    pub fn is_due(&self) -> bool {
        lock(&self.status).renew
    }

    /// It can no longer be used.
    pub fn lose(&self) {
        lock(&self.status).lost = true;
    }

    /// The system has taken back the session.
    pub fn is_lost(&self) -> bool {
        lock(&self.status).lost
    }

    /// What the system says about the key: `Some(None)` when the license does not have it, and `None` when
    /// the system has not said anything at all (before Android 10).
    pub fn status(&self, id: &Id) -> Option<Option<i32>> {
        let status = lock(&self.status);
        (!status.keys.is_empty()).then(|| status.keys.iter().find(|k| k.0 == id).map(|k| k.1))
    }
}
