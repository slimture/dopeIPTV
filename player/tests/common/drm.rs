//! A mock Widevine: MediaDrm, MediaCrypto and MediaCodec in `libmediandk.so`, where the decoder is our
//! own software. It decrypts the samples with the key from the license, exactly as it is told, so a
//! wrong initialization vector, parts, pattern or start codes give broken pictures. Everything created
//! is counted, and what is used wrongly ends up in `wrong`.
#![allow(dead_code)]
use dopeplayer::audio::decoder::Decoder as SoundDecoder;
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::net::aes::{Cbc, Ctr};
use dopeplayer::protect::Id;
use dopeplayer::protect::widevine::drm::SYSTEM;
use dopeplayer::protect::widevine::ndk::{BUSY, Bytes, END, Info, KEY_REQUIRED, KeyStatus, NOT_PROVISIONED, OnEvent, OnKeys, Pattern, RECLAIMED, SESSION_RECLAIMED, TAKEN};
use dopeplayer::protect::widevine::{Maker, Ndk};
use dopeplayer::video::Decoder;
use std::collections::{HashMap, VecDeque};
use std::ffi::{CStr, CString, c_char, c_int, c_long, c_void};
use std::ptr::{null, null_mut};
use std::sync::atomic::{AtomicBool, AtomicIsize, AtomicU32, AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant};

type Raw = *mut c_void;

/// An error that nothing in the player recognizes.
pub const BROKEN: i32 = -4242;
/// AMediaDrmKeyStatusType.
pub const USABLE: u8 = 0;
pub const NOT_ALLOWED: u8 = 2;

#[derive(Debug, Clone, Default)]
pub struct Setup {
    /// "L1" requires the decoder to be the protected one.
    pub level: &'static str,
    /// The device has no Widevine.
    pub missing: bool,
    /// The module exists but is broken.
    pub broken: bool,
    /// Android 8: sessions are recognized by the pointer, and the state of the keys and the name of the
    /// decoder are missing.
    pub old: bool,
    /// The certificate request goes here. Empty when the device already has one.
    pub certificate: String,
    /// This many times all sessions are busy.
    pub busy: usize,
    /// This many times the decoders are busy.
    pub taken: usize,
    /// The device has no decoder for the format.
    pub blind: bool,
    /// The audio as floats instead of sixteen bits.
    pub float: bool,
    /// The decoder accepts input but never outputs anything.
    pub mute: bool,
    /// This many pictures may be out of the decoder at the same time.
    pub buffers: usize,
}

/// A picture that was shown in a window.
#[derive(Debug, Clone, Copy)]
pub struct Seen {
    pub window: usize,
    pub at: Instant,
    /// In 90 kHz.
    pub time: u64,
    pub bright: bool,
}

#[derive(Default)]
pub struct World {
    pub setup: Setup,
    wrong: Mutex<Vec<String>>,
    /// Things that exist, in the order of `Kind`.
    alive: [AtomicIsize; 6],
    pub shown: Mutex<Vec<Seen>>,
    /// Pictures that were not shown.
    pub dropped: AtomicUsize,
    pub damaged: AtomicUsize,
    /// All decoders that have started, with the window.
    pub started: Mutex<Vec<(String, usize)>>,
    /// This many samples were encrypted, and how: (chain, pattern).
    pub locks: Mutex<HashMap<(bool, (i32, i32)), usize>>,
    pub open_samples: AtomicUsize,
    pub licenses: AtomicUsize,
    pub certified: AtomicBool,
    busy: AtomicUsize,
    taken: AtomicUsize,
    sessions: Mutex<Vec<Arc<Session>>>,
    /// The windows that decoders hold, and those that the app has removed.
    held: Mutex<Vec<usize>>,
    pub gone: Mutex<Vec<usize>>,
    drms: Mutex<Vec<usize>>,
    /// Decoders started before this have been reclaimed by the system.
    era: AtomicU32,
    number: AtomicUsize,
}

#[derive(Clone, Copy)]
enum Kind {
    Drm,
    Session,
    Crypto,
    Codec,
    Format,
    Lock,
}

struct Session {
    /// The pointer to here is the name in Android 8.
    id: Box<[u8]>,
    keys: Mutex<Vec<(Id, Id, u8)>>,
}

impl World {
    pub fn new(setup: Setup) -> Arc<Self> {
        let setup = Setup { level: if setup.level.is_empty() { "L3" } else { setup.level }, buffers: if setup.buffers == 0 { 8 } else { setup.buffers }, ..setup };
        let world = Self { busy: setup.busy.into(), taken: setup.taken.into(), certified: setup.certificate.is_empty().into(), setup, ..Self::default() };
        Arc::new(world)
    }

    fn wrong(&self, what: impl Into<String>) {
        self.wrong.lock().unwrap().push(what.into());
    }

    fn count(&self, kind: Kind, change: isize) {
        self.alive[kind as usize].fetch_add(change, SeqCst);
    }

    pub fn sessions(&self) -> usize {
        self.sessions.lock().unwrap().len()
    }

    /// Everything is released and nothing went wrong. The threads get a while.
    pub fn check(&self, name: &str) {
        let begun = Instant::now();
        let alive = || self.alive.each_ref().map(|a| a.load(SeqCst));
        while alive() != [0; 6] && begun.elapsed() < Duration::from_secs(5) {
            std::thread::sleep(Duration::from_millis(5));
        }
        assert_eq!(alive(), [0; 6], "{name}: modul, session, crypto, avkodare, format och lås som finns kvar");
        assert_eq!(*self.wrong.lock().unwrap(), Vec::<String>::new(), "{name}");
        assert_eq!(self.damaged.load(SeqCst), 0, "{name}: trasigt i avkodaren");
    }

    /// The system says something about all sessions, from a thread of its own as in reality.
    fn tell(&self, event: i32) {
        for raw in self.drms.lock().unwrap().iter().copied() {
            let Some((_, drm)) = (unsafe { Shell::<Drm>::get(raw as Raw) }) else { continue };
            let Some(call) = drm.inside.lock().unwrap().on_event else { continue };
            for session in self.sessions.lock().unwrap().iter() {
                let id = Bytes { data: session.id.as_ptr(), size: session.id.len() };
                unsafe { call(raw as Raw, &id, event, 0, null(), 0) };
            }
        }
    }

    /// The licenses need to be renewed.
    pub fn ask_renewal(&self) {
        self.tell(KEY_REQUIRED);
    }

    /// The system reclaims the sessions, with the keys.
    pub fn reclaim_sessions(&self) {
        self.sessions.lock().unwrap().iter().for_each(|s| s.keys.lock().unwrap().clear());
        self.tell(SESSION_RECLAIMED);
    }

    /// The system takes the decoders that are running.
    pub fn reclaim_codecs(&self) {
        self.era.fetch_add(1, SeqCst);
    }

    fn session(&self, name: *const Bytes) -> Option<Arc<Session>> {
        let name = unsafe { &*name };
        let id = unsafe { std::slice::from_raw_parts(name.data, name.size) };
        let found = self.sessions.lock().unwrap().iter().find(|s| if self.setup.old { s.id.as_ptr() == name.data } else { *s.id == *id }).cloned();
        if found.is_none() {
            self.wrong("en session som inte finns");
        }
        found
    }
}

/// The license that the mock server gives: it applies to the session that asked.
pub fn license(question: &[u8], keys: &[(Id, Id, u8)]) -> Vec<u8> {
    let mut out = [b"LICENS", &question[5..21]].concat();
    keys.iter().for_each(|(id, key, status)| out.extend([&id[..], key, &[*status]].concat()));
    out
}

/// The request starts like this, and then the session and what the stream said follow.
pub const QUESTION: &[u8] = b"FRAGA";
pub const CERTIFICATE: &[u8] = b"CERTIFIKAT";

/// What is behind a pointer. The shell is never released, so that anyone using something too late
/// shows up instead of reading junk.
struct Shell<T> {
    world: Weak<World>,
    kind: Kind,
    alive: AtomicBool,
    inside: Mutex<T>,
}

impl<T> Shell<T> {
    fn make(world: &Arc<World>, kind: Kind, inside: T) -> Raw {
        world.count(kind, 1);
        Box::into_raw(Box::new(Self { world: Arc::downgrade(world), kind, alive: AtomicBool::new(true), inside: Mutex::new(inside) })).cast()
    }

    unsafe fn get(raw: Raw) -> Option<(Arc<World>, &'static Self)> {
        let shell = unsafe { &*raw.cast::<Self>() };
        let world = shell.world.upgrade()?;
        if !shell.alive.load(SeqCst) {
            world.wrong(format!("sort {} används efter att den släppts", shell.kind as usize));
        }
        Some((world, shell))
    }

    unsafe fn delete(raw: Raw) -> Option<(Arc<World>, &'static Self)> {
        let (world, shell) = unsafe { Self::get(raw) }?;
        if shell.alive.swap(false, SeqCst) {
            world.count(shell.kind, -1);
        }
        Some((world, shell))
    }
}

struct Drm {
    /// The latest answer is only valid until the next call.
    last: Vec<u8>,
    text: CString,
    on_event: Option<OnEvent>,
    on_keys: Option<OnKeys>,
}

impl Drm {
    fn answer(&mut self, data: Vec<u8>) -> *const u8 {
        self.last.fill(0xEE);
        self.last = data;
        self.last.as_ptr()
    }
}

#[derive(Default)]
struct Format {
    texts: HashMap<String, String>,
    numbers: HashMap<String, i32>,
    bytes: HashMap<String, Vec<u8>>,
}

struct Lock {
    key: Id,
    iv: Id,
    chained: bool,
    pattern: Pattern,
    parts: Vec<(usize, usize)>,
}

enum Works {
    Picture(Decoder),
    Sound(SoundDecoder),
}

enum Ready {
    Picture(bool),
    Sound(Vec<u8>),
    End,
}

struct Playing {
    mime: String,
    secure: bool,
    window: usize,
    session: Option<Arc<Session>>,
    private: Vec<Vec<u8>>,
    works: Option<Works>,
    sound: (u32, usize),
    /// The description is given but not used yet. A flush then forgets it.
    fresh: bool,
    produced: bool,
    input: Vec<Vec<u8>>,
    free: Vec<bool>,
    ready: VecDeque<(i64, Ready)>,
    out: HashMap<usize, (i64, Ready)>,
    next: usize,
    told: bool,
    times: Vec<i64>,
    ended: bool,
    era: u32,
}

const SLOTS: usize = 16;
static WORLDS: Mutex<[Weak<World>; SLOTS]> = Mutex::new([const { Weak::new() }; SLOTS]);

fn world<const N: usize>() -> Option<Arc<World>> {
    WORLDS.lock().unwrap()[N].upgrade()
}

/// The functions that get no pointer to find their world with, one of each per slot.
macro_rules! slots {
    ($name:ident) => {
        slots!($name; 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15)
    };
    ($name:ident; $($n:literal)*) => { [$($name::<$n> as *const c_void),*] };
}

/// The library in that world, as the player fetches it.
pub fn maker(world: &Arc<World>) -> Maker {
    let ndk = load(world);
    Arc::new(move || Ok(ndk.clone()))
}

pub fn load(world: &Arc<World>) -> Arc<Ndk> {
    let slot = loop {
        let mut worlds = WORLDS.lock().unwrap();
        if let Some(slot) = worlds.iter().position(|world| world.strong_count() == 0) {
            worlds[slot] = Arc::downgrade(world);
            break slot;
        }
        drop(worlds);
        std::thread::sleep(Duration::from_millis(5));
    };
    let old = world.setup.old;
    let find = move |name: &CStr| -> *const c_void {
        match name.to_str().unwrap() {
            "AMediaDrm_setOnKeysChangeListener" | "AMediaCodec_getName" | "AMediaCodec_releaseName" if old => null(),
            "AMediaDrm_isCryptoSchemeSupported" => slots!(supported)[slot],
            "AMediaDrm_createByUUID" => slots!(drm_new)[slot],
            "AMediaCrypto_new" => slots!(crypto_new)[slot],
            "AMediaCodec_createDecoderByType" => slots!(by_type)[slot],
            "AMediaCodec_createCodecByName" => slots!(by_name)[slot],
            "AMediaCodecCryptoInfo_new" => slots!(lock_new)[slot],
            "AMediaFormat_new" => slots!(format_new)[slot],
            "AMediaDrm_release" => drm_release as *const c_void,
            "AMediaDrm_setOnEventListener" => on_event as *const c_void,
            "AMediaDrm_setOnKeysChangeListener" => on_keys as *const c_void,
            "AMediaDrm_openSession" => open as *const c_void,
            "AMediaDrm_closeSession" => close as *const c_void,
            "AMediaDrm_getKeyRequest" => request as *const c_void,
            "AMediaDrm_provideKeyResponse" => provide as *const c_void,
            "AMediaDrm_getProvisionRequest" => provision as *const c_void,
            "AMediaDrm_provideProvisionResponse" => provisioned as *const c_void,
            "AMediaDrm_getPropertyString" => property as *const c_void,
            "AMediaCrypto_delete" => crypto_delete as *const c_void,
            "AMediaCodec_delete" => codec_delete as *const c_void,
            "AMediaCodec_configure" => configure as *const c_void,
            "AMediaCodec_start" => start as *const c_void,
            "AMediaCodec_stop" => stop as *const c_void,
            "AMediaCodec_flush" => flush as *const c_void,
            "AMediaCodec_dequeueInputBuffer" => dequeue_input as *const c_void,
            "AMediaCodec_getInputBuffer" => input as *const c_void,
            "AMediaCodec_queueInputBuffer" => queue_input as *const c_void,
            "AMediaCodec_queueSecureInputBuffer" => queue_locked as *const c_void,
            "AMediaCodec_dequeueOutputBuffer" => dequeue_output as *const c_void,
            "AMediaCodec_getOutputBuffer" => output as *const c_void,
            "AMediaCodec_getOutputFormat" => output_format as *const c_void,
            "AMediaCodec_releaseOutputBuffer" => release_output as *const c_void,
            "AMediaCodec_getName" => name_of as *const c_void,
            "AMediaCodec_releaseName" => name_release as *const c_void,
            "AMediaCodecCryptoInfo_delete" => lock_delete as *const c_void,
            "AMediaCodecCryptoInfo_setPattern" => lock_pattern as *const c_void,
            "AMediaFormat_delete" => format_delete as *const c_void,
            "AMediaFormat_setInt32" => format_number as *const c_void,
            "AMediaFormat_setString" => format_text as *const c_void,
            "AMediaFormat_setBuffer" => format_bytes as *const c_void,
            "AMediaFormat_getInt32" => format_read as *const c_void,
            other => panic!("{other} finns inte i låtsasbiblioteket"),
        }
    };
    unsafe { Ndk::load(&find) }.unwrap()
}

fn id(raw: *const u8) -> Id {
    unsafe { *raw.cast::<Id>() }
}

unsafe extern "C" fn supported<const N: usize>(uuid: *const u8, _: *const c_char) -> bool {
    world::<N>().is_some_and(|world| !world.setup.missing && id(uuid) == SYSTEM)
}

unsafe extern "C" fn drm_new<const N: usize>(_: *const u8) -> Raw {
    let Some(world) = world::<N>() else { return null_mut() };
    let raw = Shell::make(&world, Kind::Drm, Drm { last: Vec::new(), text: CString::default(), on_event: None, on_keys: None });
    world.drms.lock().unwrap().push(raw as usize);
    raw
}

unsafe extern "C" fn drm_release(raw: Raw) {
    if let Some((world, _)) = unsafe { Shell::<Drm>::delete(raw) } {
        world.drms.lock().unwrap().retain(|d| *d != raw as usize);
        if world.sessions() != 0 {
            world.wrong("modulen släpps med öppna sessioner");
        }
    }
}

unsafe extern "C" fn on_event(raw: Raw, call: Option<OnEvent>) -> i32 {
    let Some((_, drm)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    drm.inside.lock().unwrap().on_event = call;
    0
}

unsafe extern "C" fn on_keys(raw: Raw, call: Option<OnKeys>) -> i32 {
    let Some((_, drm)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    drm.inside.lock().unwrap().on_keys = call;
    0
}

unsafe extern "C" fn property(raw: Raw, name: *const c_char, out: *mut *const c_char) -> i32 {
    let Some((world, drm)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    if world.setup.broken || text(name) != "securityLevel" {
        return BROKEN;
    }
    let mut drm = drm.inside.lock().unwrap();
    drm.text = CString::new(world.setup.level).unwrap();
    unsafe { *out = drm.text.as_ptr() };
    0
}

/// Counts down. True as long as there is any left.
fn left(count: &AtomicUsize) -> bool {
    count.fetch_update(SeqCst, SeqCst, |n| n.checked_sub(1)).is_ok()
}

unsafe extern "C" fn open(raw: Raw, out: *mut Bytes) -> i32 {
    let Some((world, _)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    if !world.certified.load(SeqCst) {
        return NOT_PROVISIONED;
    }
    if left(&world.busy) {
        return BUSY;
    }
    let number = world.number.fetch_add(1, SeqCst) as u8;
    let id = [&b"session"[..], &[number; 9]].concat().into_boxed_slice();
    unsafe { *out = Bytes { data: id.as_ptr(), size: id.len() } };
    world.sessions.lock().unwrap().push(Arc::new(Session { id, keys: Mutex::default() }));
    world.count(Kind::Session, 1);
    0
}

unsafe extern "C" fn close(raw: Raw, name: *const Bytes) -> i32 {
    let Some((world, _)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    let Some(session) = world.session(name) else { return BROKEN };
    world.sessions.lock().unwrap().retain(|s| !Arc::ptr_eq(s, &session));
    if Arc::strong_count(&session) > 1 {
        world.wrong("en session stängs medan en avkodare använder den");
    }
    world.count(Kind::Session, -1);
    0
}

#[allow(clippy::too_many_arguments)]
unsafe extern "C" fn request(
    raw: Raw, name: *const Bytes, data: *const u8, size: usize, mime: *const c_char, kind: c_int, _: *const c_void, extra: usize, out: *mut *const u8, length: *mut usize,
) -> i32 {
    let Some((world, drm)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    let Some(session) = world.session(name) else { return BROKEN };
    let pssh = unsafe { std::slice::from_raw_parts(data, size) };
    if kind != 1 || extra != 0 || text(mime) != "video/mp4" || pssh.get(4..8) != Some(b"pssh") || pssh.get(12..28) != Some(&SYSTEM) {
        world.wrong("fel sorts fråga");
    }
    let question = [QUESTION, &session.id, pssh].concat();
    unsafe {
        *length = question.len();
        *out = drm.inside.lock().unwrap().answer(question);
    }
    0
}

unsafe extern "C" fn provide(raw: Raw, name: *const Bytes, data: *const u8, size: usize, set: *mut Bytes) -> i32 {
    let Some((world, drm)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    let Some(session) = world.session(name) else { return BROKEN };
    let data = unsafe { std::slice::from_raw_parts(data, size) };
    unsafe { *set = Bytes { data: null(), size: 0 } };
    let Some(keys) = data.strip_prefix(b"LICENS").and_then(|d| d.strip_prefix(&*session.id)).filter(|d| d.len() % 33 == 0) else { return BROKEN };
    let new: Vec<(Id, Id, u8)> = keys.chunks(33).map(|k| (k[..16].try_into().unwrap(), k[16..32].try_into().unwrap(), k[32])).collect();
    *session.keys.lock().unwrap() = new.clone();
    world.licenses.fetch_add(1, SeqCst);
    let call = drm.inside.lock().unwrap().on_keys;
    if let Some(call) = call {
        let id = Bytes { data: session.id.as_ptr(), size: session.id.len() };
        let status: Vec<KeyStatus> = new.iter().map(|k| KeyStatus { id: Bytes { data: k.0.as_ptr(), size: 16 }, status: i32::from(k.2) }).collect();
        unsafe { call(raw, &id, status.as_ptr(), status.len(), true) };
    }
    0
}

unsafe extern "C" fn provision(raw: Raw, out: *mut *const u8, size: *mut usize, url: *mut *const c_char) -> i32 {
    let Some((world, drm)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    // This is what AOSP does.
    if out.is_null() || size.is_null() || unsafe { *size } == 0 || url.is_null() {
        return BROKEN;
    }
    let mut drm = drm.inside.lock().unwrap();
    drm.text = CString::new(world.setup.certificate.clone()).unwrap();
    unsafe {
        *url = drm.text.as_ptr();
        *size = 6;
        *out = drm.answer(b"BEGARA".to_vec());
    }
    0
}

unsafe extern "C" fn provisioned(raw: Raw, data: *const u8, size: usize) -> i32 {
    let Some((world, _)) = (unsafe { Shell::<Drm>::get(raw) }) else { return BROKEN };
    if unsafe { std::slice::from_raw_parts(data, size) } != CERTIFICATE {
        return BROKEN;
    }
    world.certified.store(true, SeqCst);
    0
}

struct Crypto(Option<Arc<Session>>);

unsafe extern "C" fn crypto_new<const N: usize>(uuid: *const u8, data: *const c_void, size: usize) -> Raw {
    let Some(world) = world::<N>() else { return null_mut() };
    let name = unsafe { std::slice::from_raw_parts(data.cast::<u8>(), size) };
    // Here the content is enough even in Android 8.
    let session = world.sessions.lock().unwrap().iter().find(|s| *s.id == *name).cloned();
    if id(uuid) != SYSTEM || session.is_none() {
        world.wrong("AMediaCrypto utan rätt session");
    }
    Shell::make(&world, Kind::Crypto, Crypto(session))
}

unsafe extern "C" fn crypto_delete(raw: Raw) {
    if let Some((_, crypto)) = unsafe { Shell::<Crypto>::delete(raw) } {
        crypto.inside.lock().unwrap().0 = None;
    }
}

type CodecShell = Shell<Playing>;

fn codec(world: &Arc<World>, mime: &str, secure: bool) -> Raw {
    if world.setup.blind && mime.starts_with("video") {
        return null_mut();
    }
    let inside = Playing {
        mime: mime.into(), secure, window: 0, session: None, private: Vec::new(), works: None, sound: (0, 0), fresh: false, produced: false, input: vec![Vec::new(); 3],
        free: vec![true; 3], ready: VecDeque::new(), out: HashMap::new(), next: 0, told: false, times: Vec::new(), ended: false, era: world.era.load(SeqCst),
    };
    Shell::make(world, Kind::Codec, inside)
}

unsafe extern "C" fn by_type<const N: usize>(mime: *const c_char) -> Raw {
    world::<N>().map_or(null_mut(), |world| codec(&world, &text(mime), false))
}

unsafe extern "C" fn by_name<const N: usize>(name: *const c_char) -> Raw {
    let (Some(world), name) = (world::<N>(), text(name)) else { return null_mut() };
    match name.strip_prefix("c2.prov.").and_then(|n| n.strip_suffix(".secure")) {
        Some(mime) if world.setup.level == "L1" => codec(&world, &mime.replace('_', "/"), true),
        _ => null_mut(),
    }
}

unsafe extern "C" fn codec_delete(raw: Raw) -> i32 {
    if let Some((world, shell)) = unsafe { CodecShell::delete(raw) } {
        let mut c = shell.inside.lock().unwrap();
        world.held.lock().unwrap().retain(|w| *w != c.window || *w == 0);
        (c.works, c.session) = (None, None);
        c.ready.clear();
        c.out.clear();
    }
    0
}

unsafe extern "C" fn name_of(raw: Raw, out: *mut *mut c_char) -> i32 {
    let Some((_, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let name = format!("c2.prov.{}", shell.inside.lock().unwrap().mime.replace('/', "_"));
    unsafe { *out = CString::new(name).unwrap().into_raw() };
    0
}

unsafe extern "C" fn name_release(_: Raw, name: *mut c_char) {
    drop(unsafe { CString::from_raw(name) });
}

unsafe extern "C" fn configure(raw: Raw, format: Raw, window: Raw, crypto: Raw, flags: u32) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let Some((_, format)) = (unsafe { Shell::<Format>::get(format) }) else { return BROKEN };
    let Some((_, crypto)) = (unsafe { Shell::<Crypto>::get(crypto) }) else { return BROKEN };
    if left(&world.taken) {
        return TAKEN;
    }
    let (mut c, format) = (shell.inside.lock().unwrap(), format.inside.lock().unwrap());
    let picture = c.mime.starts_with("video");
    if format.texts.get("mime") != Some(&c.mime) || flags != 0 || window.is_null() == picture {
        world.wrong("fel sorts inställning");
    }
    let needed: &[&str] = if picture { &["width", "height", "max-input-size"] } else { &["sample-rate", "channel-count", "max-input-size"] };
    if !needed.iter().all(|key| format.numbers.get(*key).is_some_and(|n| *n > 0)) {
        world.wrong(format!("fel tal i formatet: {:?}", format.numbers));
    }
    if picture {
        let window = window as usize;
        let mut held = world.held.lock().unwrap();
        if held.contains(&window) {
            world.wrong("två avkodare i samma fönster");
            return BROKEN;
        }
        if world.gone.lock().unwrap().contains(&window) {
            world.wrong("ett fönster som är borta");
            return BROKEN;
        }
        held.push(window);
        c.window = window;
    }
    c.session = crypto.inside.lock().unwrap().0.clone();
    c.private = ["csd-0", "csd-1", "csd-2"].iter().filter_map(|key| format.bytes.get(*key).cloned()).collect();
    c.sound = (format.numbers.get("sample-rate").copied().unwrap_or(0) as u32, 0);
    let largest = format.numbers["max-input-size"] as usize;
    c.input.iter_mut().for_each(|input| *input = vec![0; largest]);
    world.started.lock().unwrap().push((if c.secure { format!("{}.secure", c.mime) } else { c.mime.clone() }, window as usize));
    0
}

impl Playing {
    fn begin(&mut self, world: &World) {
        let kind = match &self.mime[..] {
            "video/avc" => Codec::H264,
            "video/hevc" => Codec::Hevc,
            "video/x-vnd.on2.vp9" => Codec::Vp9,
            "video/av01" => Codec::Av1,
            "audio/mp4a-latm" => Codec::Aac,
            "audio/opus" => Codec::Opus,
            other => return world.wrong(format!("okänt format {other}")),
        };
        self.works = if self.mime.starts_with("video") {
            Decoder::with_threads(kind, &[], 1).map(Works::Picture)
        } else {
            let private = self.private.first().map_or(&[][..], |p| p);
            SoundDecoder::new(kind, private).ok().map(Works::Sound)
        };
        if self.works.is_none() {
            world.wrong("avkodaren tar inte beskrivningen");
        }
    }

    fn put(&mut self, world: &World, mut data: Vec<u8>, time: i64, end: bool) {
        if end {
            self.ended = true;
        } else if self.times.contains(&time) {
            world.wrong(format!("två prov med tiden {time}"));
        } else {
            self.times.push(time);
        }
        match &mut self.works {
            Some(Works::Picture(decoder)) => {
                if std::mem::take(&mut self.fresh) {
                    let private = if self.mime.contains("avc") || self.mime.contains("hevc") { self.private.concat() } else { Vec::new() };
                    data = [private, data].concat();
                }
                if end {
                    decoder.finish();
                } else {
                    decoder.push(&Packet { data, pts: Some(time as u64), ..Packet::default() });
                }
                while let Some(picture) = decoder.next_picture(true) {
                    if picture.damaged {
                        world.damaged.fetch_add(1, SeqCst);
                    }
                    let plain = picture.plain();
                    let (y, stride) = plain.bytes(0);
                    let time = picture.pts.unwrap() as i64;
                    self.times.retain(|t| *t != time);
                    self.ready.push_back((time, Ready::Picture(y[stride * (picture.format.height / 2) + picture.format.width / 2] > 128)));
                }
            }
            Some(Works::Sound(decoder)) => {
                decoder.push(&data);
                while let Some(sound) = decoder.next_frame(end) {
                    let Ok(sound) = sound else {
                        world.damaged.fetch_add(1, SeqCst);
                        continue;
                    };
                    self.sound = (sound.format.rate, sound.format.channels);
                    // Junk first, since the audio does not always start where the buffer does.
                    let mut out = vec![0xAA; 8];
                    for s in sound.pcm {
                        if world.setup.float { out.extend(s.to_ne_bytes()) } else { out.extend(((s * 32767.0).clamp(-32768.0, 32767.0) as i16).to_ne_bytes()) }
                    }
                    self.ready.push_back((time, Ready::Sound(out)));
                }
                self.times.clear();
            }
            None => world.wrong("avkodaren är inte i gång"),
        }
        if end {
            self.ready.push_back((0, Ready::End));
        }
        if world.setup.mute {
            self.ready.clear();
        }
    }
}

unsafe extern "C" fn start(raw: Raw) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let mut c = shell.inside.lock().unwrap();
    c.begin(&world);
    c.fresh = true;
    0
}

unsafe extern "C" fn stop(raw: Raw) -> i32 {
    unsafe { CodecShell::get(raw) };
    0
}

unsafe extern "C" fn flush(raw: Raw) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let mut c = shell.inside.lock().unwrap();
    if c.era != world.era.load(SeqCst) {
        return RECLAIMED;
    }
    if !c.produced {
        world.wrong("töms innan något har kommit ut, och då är beskrivningen glömd");
    }
    c.begin(&world);
    c.fresh = true;
    c.ready.clear();
    c.out.clear();
    c.times.clear();
    c.ended = false;
    c.free.fill(true);
    0
}

unsafe extern "C" fn dequeue_input(raw: Raw, _: i64) -> isize {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN as isize };
    let mut c = shell.inside.lock().unwrap();
    if c.era != world.era.load(SeqCst) {
        return BROKEN as isize;
    }
    if c.ready.len() >= 6 {
        return -1;
    }
    let Some(at) = c.free.iter().position(|free| *free) else { return -1 };
    c.free[at] = false;
    at as isize
}

unsafe extern "C" fn input(raw: Raw, at: usize, size: *mut usize) -> *mut u8 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return null_mut() };
    let mut c = shell.inside.lock().unwrap();
    if c.free[at] {
        world.wrong("skriver i en plats som inte är hämtad");
    }
    unsafe { *size = c.input[at].len() };
    c.input[at].as_mut_ptr()
}

unsafe extern "C" fn queue_input(raw: Raw, at: usize, offset: c_long, size: usize, time: u64, flags: u32) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let mut c = shell.inside.lock().unwrap();
    if c.era != world.era.load(SeqCst) {
        return RECLAIMED;
    }
    if c.ended {
        world.wrong("ett prov efter slutet");
    }
    c.free[at] = true;
    let data = c.input[at][offset as usize..][..size].to_vec();
    if flags & END == 0 {
        world.open_samples.fetch_add(1, SeqCst);
    }
    c.put(&world, data, time as i64, flags & END != 0);
    0
}

unsafe extern "C" fn queue_locked(raw: Raw, at: usize, offset: c_long, lock: Raw, time: u64, flags: u32) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let Some((_, lock)) = (unsafe { Shell::<Lock>::get(lock) }) else { return BROKEN };
    let (mut c, lock) = (shell.inside.lock().unwrap(), lock.inside.lock().unwrap());
    if c.era != world.era.load(SeqCst) {
        return RECLAIMED;
    }
    let picture = c.mime.starts_with("video");
    if world.setup.level == "L1" && picture && !c.secure {
        return BROKEN;
    }
    let key = c.session.as_ref().and_then(|s| s.keys.lock().unwrap().iter().find(|k| k.0 == lock.key).copied());
    let Some((_, key, USABLE)) = key else { return BROKEN };
    let size: usize = lock.parts.iter().map(|p| p.0 + p.1).sum();
    if c.ended || flags != 0 || size == 0 || size > c.input[at].len() {
        world.wrong("fel sorts prov");
        return BROKEN;
    }
    let mut data = c.input[at][offset as usize..][..size].to_vec();
    let (mut ctr, mut cbc) = (Ctr::new(&key, lock.iv), Cbc::new(&key, lock.iv));
    let step = match lock.pattern {
        Pattern { locked: 0, open: 0 } => None,
        Pattern { locked, open } => Some((16 * locked as usize, 16 * (locked + open) as usize)),
    };
    let mut from = 0;
    for &(open, locked) in &lock.parts {
        let part = &mut data[from + open..from + open + locked];
        from += open + locked;
        if step.is_some() {
            cbc.restart(lock.iv);
        }
        for some in part.chunks_mut(step.map_or(usize::MAX, |s| s.1)) {
            let length = step.map_or(some.len(), |s| s.0).min(some.len());
            // With a pattern or chain the rest of a block is clear.
            let length = if lock.chained || step.is_some() { length / 16 * 16 } else { length };
            if lock.chained { cbc.decrypt(&mut some[..length]) } else { ctr.apply(&mut some[..length]) }
        }
    }
    *world.locks.lock().unwrap().entry((lock.chained, (lock.pattern.locked, lock.pattern.open))).or_default() += 1;
    if matches!(&c.mime[..], "video/avc" | "video/hevc") && data.first_chunk() != Some(&[0, 0, 0, 1]) {
        world.wrong("provet börjar inte med en startkod");
    }
    c.free[at] = true;
    c.put(&world, data, time as i64, false);
    0
}

unsafe extern "C" fn dequeue_output(raw: Raw, info: *mut Info, _: i64) -> isize {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN as isize };
    let mut c = shell.inside.lock().unwrap();
    if c.era != world.era.load(SeqCst) {
        return BROKEN as isize;
    }
    if c.ready.is_empty() || c.out.len() >= world.setup.buffers {
        return -1;
    }
    if !std::mem::replace(&mut c.told, true) {
        return -2;
    }
    let (time, ready) = c.ready.pop_front().unwrap();
    let (offset, size) = match &ready {
        Ready::Picture(_) => (0, 1),
        Ready::Sound(data) => (8, data.len() as i32 - 8),
        Ready::End => (0, 0),
    };
    let at = c.next;
    c.next += 1;
    c.produced = true;
    unsafe { *info = Info { offset, size, time, flags: if matches!(ready, Ready::End) { END } else { 0 } } };
    c.out.insert(at, (time, ready));
    at as isize
}

unsafe extern "C" fn output(raw: Raw, at: usize, size: *mut usize) -> *mut u8 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return null_mut() };
    let mut c = shell.inside.lock().unwrap();
    match c.out.get_mut(&at) {
        Some((_, Ready::Sound(data))) => {
            unsafe { *size = data.len() };
            data.as_mut_ptr()
        }
        _ => {
            world.wrong("läser det som inte går att läsa");
            null_mut()
        }
    }
}

unsafe extern "C" fn output_format(raw: Raw) -> Raw {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return null_mut() };
    let sound = shell.inside.lock().unwrap().sound;
    let mut format = Format::default();
    for (key, value) in [("sample-rate", sound.0 as i32), ("channel-count", sound.1 as i32)] {
        format.numbers.insert(key.into(), value);
    }
    if world.setup.float {
        format.numbers.insert("pcm-encoding".into(), 4);
    }
    Shell::make(&world, Kind::Format, format)
}

unsafe extern "C" fn release_output(raw: Raw, at: usize, render: bool) -> i32 {
    let Some((world, shell)) = (unsafe { CodecShell::get(raw) }) else { return BROKEN };
    let mut c = shell.inside.lock().unwrap();
    if c.era != world.era.load(SeqCst) {
        return BROKEN;
    }
    match c.out.remove(&at) {
        Some((time, Ready::Picture(bright))) if render => {
            if world.gone.lock().unwrap().contains(&c.window) {
                world.wrong("ritar i ett fönster som är borta");
            }
            world.shown.lock().unwrap().push(Seen { window: c.window, at: Instant::now(), time: (time as u64 * 9).div_ceil(100), bright });
        }
        Some((_, Ready::Picture(_))) => {
            world.dropped.fetch_add(1, SeqCst);
        }
        Some(_) if render => world.wrong("visar det som inte är en bild"),
        Some(_) => {}
        None => {
            world.wrong("en plats släpps som inte är tagen");
            return BROKEN;
        }
    }
    0
}

unsafe extern "C" fn lock_new<const N: usize>(count: c_int, key: *const u8, iv: *const u8, mode: c_int, open: *const usize, locked: *const usize) -> Raw {
    let Some(world) = world::<N>() else { return null_mut() };
    if count <= 0 || !matches!(mode, 1 | 3) {
        world.wrong(format!("{count} delar med låset {mode}"));
    }
    let parts = (0..count as usize).map(|n| unsafe { (*open.add(n), *locked.add(n)) }).collect();
    Shell::make(&world, Kind::Lock, Lock { key: id(key), iv: id(iv), chained: mode == 3, pattern: Pattern { locked: 0, open: 0 }, parts })
}

unsafe extern "C" fn lock_pattern(raw: Raw, pattern: *const Pattern) {
    if let Some((_, shell)) = unsafe { Shell::<Lock>::get(raw) } {
        shell.inside.lock().unwrap().pattern = unsafe { *pattern };
    }
}

unsafe extern "C" fn lock_delete(raw: Raw) -> i32 {
    unsafe { Shell::<Lock>::delete(raw) };
    0
}

unsafe extern "C" fn format_new<const N: usize>() -> Raw {
    world::<N>().map_or(null_mut(), |world| Shell::make(&world, Kind::Format, Format::default()))
}

unsafe extern "C" fn format_delete(raw: Raw) -> i32 {
    unsafe { Shell::<Format>::delete(raw) };
    0
}

fn text(raw: *const c_char) -> String {
    unsafe { CStr::from_ptr(raw) }.to_str().unwrap().into()
}

unsafe extern "C" fn format_number(raw: Raw, name: *const c_char, value: i32) {
    if let Some((_, shell)) = unsafe { Shell::<Format>::get(raw) } {
        shell.inside.lock().unwrap().numbers.insert(text(name), value);
    }
}

unsafe extern "C" fn format_text(raw: Raw, name: *const c_char, value: *const c_char) {
    if let Some((_, shell)) = unsafe { Shell::<Format>::get(raw) } {
        shell.inside.lock().unwrap().texts.insert(text(name), text(value));
    }
}

unsafe extern "C" fn format_bytes(raw: Raw, name: *const c_char, data: *const c_void, size: usize) {
    if let Some((_, shell)) = unsafe { Shell::<Format>::get(raw) } {
        let data = unsafe { std::slice::from_raw_parts(data.cast::<u8>(), size) }.to_vec();
        shell.inside.lock().unwrap().bytes.insert(text(name), data);
    }
}

unsafe extern "C" fn format_read(raw: Raw, name: *const c_char, out: *mut i32) -> bool {
    let Some((_, shell)) = (unsafe { Shell::<Format>::get(raw) }) else { return false };
    match shell.inside.lock().unwrap().numbers.get(&text(name)) {
        Some(value) => {
            unsafe { *out = *value };
            true
        }
        None => false,
    }
}
