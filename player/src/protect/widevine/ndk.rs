//! What is used of the Android NDK: AMediaDrm, AMediaCrypto and AMediaCodec with encryption, in
//! `libmediandk.so`. Written by hand after the header files and the source in AOSP
//! (frameworks/av/media/ndk, Apache 2.0). Everything is loaded when an encrypted stream needs it.
//!
//! | | From Android |
//! |---|---|
//! | AMediaDrm, AMediaCrypto, AMediaCodec, AMediaFormat | 5 (21) |
//! | AMediaCodecCryptoInfo_setPattern | 7 (24), needed only for patterns (cbcs) |
//! | AMediaCodec_getName, AMediaCodec_releaseName | 9 (28), works without |
//! | AMediaDrm_setOnKeysChangeListener | 10 (29), works without |
use crate::protect::Id;
use std::ffi::{CStr, CString, c_char, c_int, c_long, c_void};
use std::ptr::{null, null_mut};
use std::sync::Arc;

pub type Raw = *mut c_void;

/// AMediaDrmByteArray, which is also AMediaDrmSessionId, AMediaDrmScope and AMediaDrmKeyId.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Bytes {
    pub data: *const u8,
    pub size: usize,
}

/// AMediaDrmKeyStatus.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct KeyStatus {
    pub id: Bytes,
    pub status: i32,
}

/// AMediaCodecBufferInfo.
#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct Info {
    pub offset: i32,
    pub size: i32,
    pub time: i64,
    pub flags: u32,
}

/// cryptoinfo_pattern_t: this many blocks encrypted, and this many clear.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Pattern {
    pub locked: i32,
    pub open: i32,
}

pub type OnEvent = unsafe extern "C" fn(Raw, *const Bytes, c_int, c_int, *const u8, usize);
pub type OnKeys = unsafe extern "C" fn(Raw, *const Bytes, *const KeyStatus, usize, bool);

/// AMediaDrmEventType.
pub const KEY_REQUIRED: i32 = 2;
pub const KEY_EXPIRED: i32 = 3;
pub const SESSION_RECLAIMED: i32 = 5;
/// AMediaDrmKeyStatusType.
pub const EXPIRED: i32 = 1;
pub const NOT_ALLOWED: i32 = 2;
/// KEY_TYPE_STREAMING.
const STREAMING: c_int = 1;
/// media_status_t.
pub const NOT_PROVISIONED: i32 = -20001;
pub const BUSY: i32 = -20002;
pub const REVOKED: i32 = -20003;
/// AMEDIACODEC_ERROR_INSUFFICIENT_RESOURCE and _RECLAIMED.
pub const TAKEN: i32 = 1100;
pub const RECLAIMED: i32 = 1101;
/// AMEDIACODEC_BUFFER_FLAG_END_OF_STREAM.
pub const END: u32 = 4;
const LATER: isize = -1;
const NEWS: [isize; 2] = [-2, -3];

macro_rules! table {
    ($($(#[$note:meta])* $name:ident = $symbol:literal ($($arg:ty),*) $(-> $out:ty)?;)* ; $($(#[$more:meta])* $maybe:ident = $extra:literal ($($given:ty),*) $(-> $back:ty)?;)*) => {
        /// The functions in `libmediandk.so`.
        pub struct Ndk {
            $($(#[$note])* pub $name: unsafe extern "C" fn($($arg),*) $(-> $out)?,)*
            $($(#[$more])* pub $maybe: Option<unsafe extern "C" fn($($given),*) $(-> $back)?>,)*
        }

        impl Ndk {
            /// `find` returns the address of a function, or null.
            ///
            /// # Safety
            /// What `find` returns looks as in the NDK.
            pub unsafe fn load(find: &dyn Fn(&CStr) -> *const c_void) -> Result<Arc<Self>, String> {
                // SAFETY: according to the above.
                unsafe {
                    Ok(Arc::new(Self {
                        $($name: {
                            let found = find($symbol);
                            if found.is_null() {
                                return Err(format!("Android is too old, {} is missing", $symbol.to_string_lossy()));
                            }
                            std::mem::transmute::<*const c_void, unsafe extern "C" fn($($arg),*) $(-> $out)?>(found)
                        },)*
                        $($maybe: {
                            let found = find($extra);
                            (!found.is_null()).then(|| std::mem::transmute::<*const c_void, unsafe extern "C" fn($($given),*) $(-> $back)?>(found))
                        },)*
                    }))
                }
            }
        }
    };
}

table! {
    supported = c"AMediaDrm_isCryptoSchemeSupported"(*const u8, *const c_char) -> bool;
    /// Returns something also when it failed. Then the next call says so.
    drm = c"AMediaDrm_createByUUID"(*const u8) -> Raw;
    drm_release = c"AMediaDrm_release"(Raw);
    on_event = c"AMediaDrm_setOnEventListener"(Raw, Option<OnEvent>) -> i32;
    open = c"AMediaDrm_openSession"(Raw, *mut Bytes) -> i32;
    close = c"AMediaDrm_closeSession"(Raw, *const Bytes) -> i32;
    request = c"AMediaDrm_getKeyRequest"(Raw, *const Bytes, *const u8, usize, *const c_char, c_int, *const c_void, usize, *mut *const u8, *mut usize) -> i32;
    provide = c"AMediaDrm_provideKeyResponse"(Raw, *const Bytes, *const u8, usize, *mut Bytes) -> i32;
    provision = c"AMediaDrm_getProvisionRequest"(Raw, *mut *const u8, *mut usize, *mut *const c_char) -> i32;
    provisioned = c"AMediaDrm_provideProvisionResponse"(Raw, *const u8, usize) -> i32;
    property = c"AMediaDrm_getPropertyString"(Raw, *const c_char, *mut *const c_char) -> i32;
    crypto = c"AMediaCrypto_new"(*const u8, *const c_void, usize) -> Raw;
    crypto_delete = c"AMediaCrypto_delete"(Raw);
    by_type = c"AMediaCodec_createDecoderByType"(*const c_char) -> Raw;
    by_name = c"AMediaCodec_createCodecByName"(*const c_char) -> Raw;
    delete = c"AMediaCodec_delete"(Raw) -> i32;
    configure = c"AMediaCodec_configure"(Raw, Raw, Raw, Raw, u32) -> i32;
    start = c"AMediaCodec_start"(Raw) -> i32;
    stop = c"AMediaCodec_stop"(Raw) -> i32;
    flush = c"AMediaCodec_flush"(Raw) -> i32;
    dequeue_input = c"AMediaCodec_dequeueInputBuffer"(Raw, i64) -> isize;
    input = c"AMediaCodec_getInputBuffer"(Raw, usize, *mut usize) -> *mut u8;
    queue_input = c"AMediaCodec_queueInputBuffer"(Raw, usize, c_long, usize, u64, u32) -> i32;
    queue_locked = c"AMediaCodec_queueSecureInputBuffer"(Raw, usize, c_long, Raw, u64, u32) -> i32;
    dequeue_output = c"AMediaCodec_dequeueOutputBuffer"(Raw, *mut Info, i64) -> isize;
    output = c"AMediaCodec_getOutputBuffer"(Raw, usize, *mut usize) -> *mut u8;
    output_format = c"AMediaCodec_getOutputFormat"(Raw) -> Raw;
    release_output = c"AMediaCodec_releaseOutputBuffer"(Raw, usize, bool) -> i32;
    lock = c"AMediaCodecCryptoInfo_new"(c_int, *const u8, *const u8, c_int, *const usize, *const usize) -> Raw;
    lock_delete = c"AMediaCodecCryptoInfo_delete"(Raw) -> i32;
    format = c"AMediaFormat_new"() -> Raw;
    format_delete = c"AMediaFormat_delete"(Raw) -> i32;
    format_number = c"AMediaFormat_setInt32"(Raw, *const c_char, i32);
    format_text = c"AMediaFormat_setString"(Raw, *const c_char, *const c_char);
    format_bytes = c"AMediaFormat_setBuffer"(Raw, *const c_char, *const c_void, usize);
    format_read = c"AMediaFormat_getInt32"(Raw, *const c_char, *mut i32) -> bool;
    ;
    on_keys = c"AMediaDrm_setOnKeysChangeListener"(Raw, Option<OnKeys>) -> i32;
    pattern = c"AMediaCodecCryptoInfo_setPattern"(Raw, *const Pattern);
    name = c"AMediaCodec_getName"(Raw, *mut *mut c_char) -> i32;
    name_release = c"AMediaCodec_releaseName"(Raw, *mut c_char);
}

fn check(code: i32) -> Result<(), i32> {
    if code == 0 { Ok(()) } else { Err(code) }
}

/// The system's own bytes, copied. They are valid only until the next call.
///
/// # Safety
/// `data` is null or `size` bytes long.
pub(super) unsafe fn copy(data: *const u8, size: usize) -> Vec<u8> {
    // SAFETY: according to the above.
    if data.is_null() || size == 0 { Vec::new() } else { unsafe { std::slice::from_raw_parts(data, size) }.to_vec() }
}

/// A session. Android 8 recognizes it by the pointer the system gave, newer ones by the content, so both
/// are kept. The pointer is valid until the session is closed.
#[derive(Clone)]
pub struct Name {
    at: usize,
    pub id: Vec<u8>,
}

impl Name {
    fn view(&self) -> Bytes {
        Bytes { data: self.at as *const u8, size: self.id.len() }
    }
}

/// An AMediaDrm. Only the thread that created it touches it.
pub struct Drm {
    ndk: Arc<Ndk>,
    pub raw: Raw,
}

impl Drop for Drm {
    fn drop(&mut self) {
        // SAFETY: it is ours, and all sessions are closed.
        unsafe { (self.ndk.drm_release)(self.raw) };
    }
}

impl Drm {
    pub fn new(ndk: &Arc<Ndk>, system: &Id) -> Option<Self> {
        // SAFETY: the number is sixteen bytes.
        unsafe {
            if !(ndk.supported)(system.as_ptr(), null()) {
                return None;
            }
            let raw = (ndk.drm)(system.as_ptr());
            (!raw.is_null()).then(|| Self { ndk: ndk.clone(), raw })
        }
    }

    pub fn listen(&self, event: OnEvent, keys: OnKeys) {
        // SAFETY: the functions live forever.
        unsafe {
            (self.ndk.on_event)(self.raw, Some(event));
            if let Some(listen) = self.ndk.on_keys {
                listen(self.raw, Some(keys));
            }
        }
    }

    pub fn property(&self, name: &CStr) -> Result<String, i32> {
        let mut text = null();
        // SAFETY: the text belongs to the system, and is read at once.
        unsafe {
            check((self.ndk.property)(self.raw, name.as_ptr(), &mut text))?;
            Ok(if text.is_null() { String::new() } else { CStr::from_ptr(text).to_string_lossy().into_owned() })
        }
    }

    pub fn open(&self) -> Result<Name, i32> {
        let mut id = Bytes { data: null(), size: 0 };
        // SAFETY: the answer is put in `id`, and copied at once.
        unsafe {
            check((self.ndk.open)(self.raw, &mut id))?;
            let name = Name { at: id.data as usize, id: copy(id.data, id.size) };
            if name.id.is_empty() { Err(0) } else { Ok(name) }
        }
    }

    pub fn close(&self, session: &Name) {
        // SAFETY: the session is open, and is not used any more.
        unsafe { (self.ndk.close)(self.raw, &session.view()) };
    }

    /// The request to the license server.
    pub fn request(&self, session: &Name, pssh: &[u8]) -> Result<Vec<u8>, i32> {
        let (mut data, mut size) = (null(), 0);
        // SAFETY: everything lives during the call, and the answer is copied at once.
        unsafe {
            check((self.ndk.request)(self.raw, &session.view(), pssh.as_ptr(), pssh.len(), c"video/mp4".as_ptr(), STREAMING, null(), 0, &mut data, &mut size))?;
            Ok(copy(data, size))
        }
    }

    pub fn provide(&self, session: &Name, answer: &[u8]) -> Result<(), i32> {
        let mut set = Bytes { data: null(), size: 0 };
        // SAFETY: as above.
        check(unsafe { (self.ndk.provide)(self.raw, &session.view(), answer.as_ptr(), answer.len(), &mut set) })
    }

    /// The request for a certificate for the device, and where it is to go.
    pub fn provision(&self) -> Result<(Vec<u8>, String), i32> {
        // The system refuses if the size is zero from the start, although it is only an output.
        let (mut data, mut size, mut url) = (null(), 1, null());
        // SAFETY: as above.
        unsafe {
            check((self.ndk.provision)(self.raw, &mut data, &mut size, &mut url))?;
            let url = if url.is_null() { String::new() } else { CStr::from_ptr(url).to_string_lossy().into_owned() };
            Ok((copy(data, size), url))
        }
    }

    pub fn provisioned(&self, answer: &[u8]) -> Result<(), i32> {
        // SAFETY: as above.
        check(unsafe { (self.ndk.provisioned)(self.raw, answer.as_ptr(), answer.len()) })
    }
}

/// An AMediaCrypto, which lets the decoder use the keys in a session.
struct Crypto {
    ndk: Arc<Ndk>,
    raw: Raw,
}

impl Drop for Crypto {
    fn drop(&mut self) {
        // SAFETY: it is ours, and the decoder is gone.
        unsafe { (self.ndk.crypto_delete)(self.raw) };
    }
}

/// What the decoder needs to know about the stream.
pub struct Settings<'a> {
    pub mime: &'a CStr,
    pub numbers: Vec<(&'static CStr, i32)>,
    pub private: &'a [Vec<u8>],
}

/// How a piece is encrypted.
pub struct Lock<'a> {
    pub key: &'a Id,
    pub iv: &'a Id,
    pub chained: bool,
    /// This many blocks encrypted and clear alternately. Zero is everything.
    pub pattern: (u32, u32),
    /// Clear and encrypted bytes alternately.
    pub parts: &'a [(usize, usize)],
}

pub enum Output {
    Ready(usize, Info),
    /// The format changed.
    News,
    Nothing,
}

/// A decoder. Only the thread that has it touches it.
pub struct Codec {
    ndk: Arc<Ndk>,
    raw: Raw,
    started: bool,
    /// A slot that is taken but not handed over, because it failed.
    held: Option<usize>,
    /// Released after the decoder.
    crypto: Option<Crypto>,
}

impl Drop for Codec {
    fn drop(&mut self) {
        // SAFETY: the decoder is ours.
        unsafe {
            if self.started {
                (self.ndk.stop)(self.raw);
            }
            (self.ndk.delete)(self.raw);
        }
    }
}

impl Codec {
    fn own(ndk: &Arc<Ndk>, raw: Raw) -> Option<Self> {
        (!raw.is_null()).then(|| Self { ndk: ndk.clone(), raw, started: false, held: None, crypto: None })
    }

    /// The system's usual decoder for the format.
    pub fn usual(ndk: &Arc<Ndk>, mime: &CStr) -> Option<Self> {
        // SAFETY: the name ends with a zero.
        Self::own(ndk, unsafe { (ndk.by_type)(mime.as_ptr()) })
    }

    pub fn named(ndk: &Arc<Ndk>, name: &str) -> Option<Self> {
        let name = CString::new(name).ok()?;
        // SAFETY: as above.
        Self::own(ndk, unsafe { (ndk.by_name)(name.as_ptr()) })
    }

    pub fn name(&self) -> Option<String> {
        let (name, release) = (self.ndk.name?, self.ndk.name_release?);
        let mut text = null_mut();
        // SAFETY: the text belongs to the system, and is given back when it has been read.
        unsafe {
            if name(self.raw, &mut text) != 0 || text.is_null() {
                return None;
            }
            let copy = CStr::from_ptr(text).to_string_lossy().into_owned();
            release(self.raw, text);
            Some(copy)
        }
    }

    /// `window` is zero for sound.
    pub fn start(&mut self, settings: &Settings, window: usize, system: &Id, session: &[u8]) -> Result<(), i32> {
        let ndk = self.ndk.clone();
        // SAFETY: the format is ours and is released, and everything in it is copied. The window is alive,
        // according to the one who gave it.
        unsafe {
            let raw = (ndk.crypto)(system.as_ptr(), session.as_ptr().cast(), session.len());
            if raw.is_null() {
                return Err(0);
            }
            let crypto = self.crypto.insert(Crypto { ndk: ndk.clone(), raw }).raw;
            let format = (ndk.format)();
            if format.is_null() {
                return Err(0);
            }
            (ndk.format_text)(format, c"mime".as_ptr(), settings.mime.as_ptr());
            for (key, value) in &settings.numbers {
                (ndk.format_number)(format, key.as_ptr(), *value);
            }
            for (key, data) in [c"csd-0", c"csd-1", c"csd-2"].into_iter().zip(settings.private) {
                (ndk.format_bytes)(format, key.as_ptr(), data.as_ptr().cast(), data.len());
            }
            let code = (ndk.configure)(self.raw, format, window as Raw, crypto, 0);
            (ndk.format_delete)(format);
            check(code)?;
            check((ndk.start)(self.raw))?;
        }
        self.started = true;
        Ok(())
    }

    /// Forgets everything on its way. It must be possible to start at the next piece.
    pub fn flush(&mut self) -> Result<(), i32> {
        self.held = None;
        // SAFETY: the decoder is running.
        check(unsafe { (self.ndk.flush)(self.raw) })
    }

    pub fn has_patterns(&self) -> bool {
        self.ndk.pattern.is_some()
    }

    /// Hands a piece to the decoder. False when it has no room right now, and `Err(0)` when the piece is
    /// larger than its buffer. After an error the same piece can be handed over again.
    pub fn give(&mut self, data: &[u8], lock: Option<&Lock>, time: u64, flags: u32) -> Result<bool, i32> {
        let ndk = &self.ndk;
        // SAFETY: the slot is ours from when we get it until we hand it over.
        unsafe {
            let at = match self.held {
                Some(at) => at,
                None => match (ndk.dequeue_input)(self.raw, 0) {
                    LATER => return Ok(false),
                    at if at < 0 => return Err(at as i32),
                    at => *self.held.insert(at as usize),
                },
            };
            let mut room = 0;
            let to = (ndk.input)(self.raw, at, &mut room);
            if !data.is_empty() {
                if to.is_null() || room < data.len() {
                    return Err(0);
                }
                to.copy_from_nonoverlapping(data.as_ptr(), data.len());
            }
            let Some(lock) = lock else {
                check((ndk.queue_input)(self.raw, at, 0, data.len(), time, flags))?;
                self.held = None;
                return Ok(true);
            };
            let (open, locked): (Vec<usize>, Vec<usize>) = lock.parts.iter().copied().unzip();
            // In the NDK the chain is 3, because the number goes straight to CryptoPlugin::Mode. In Java it is 2.
            let mode = if lock.chained { 3 } else { 1 };
            let info = (ndk.lock)(open.len() as c_int, lock.key.as_ptr(), lock.iv.as_ptr(), mode, open.as_ptr(), locked.as_ptr());
            if info.is_null() {
                return Err(0);
            }
            if lock.pattern != (0, 0)
                && let Some(set) = ndk.pattern
            {
                set(info, &Pattern { locked: lock.pattern.0 as i32, open: lock.pattern.1 as i32 });
            }
            let code = (ndk.queue_locked)(self.raw, at, 0, info, time, flags);
            (ndk.lock_delete)(info);
            check(code)?;
            self.held = None;
        }
        Ok(true)
    }

    pub fn output(&mut self) -> Result<Output, i32> {
        let mut info = Info::default();
        // SAFETY: the decoder is running.
        match unsafe { (self.ndk.dequeue_output)(self.raw, &mut info, 0) } {
            at if at >= 0 => Ok(Output::Ready(at as usize, info)),
            LATER => Ok(Output::Nothing),
            at if NEWS.contains(&at) => Ok(Output::News),
            code => Err(code as i32),
        }
    }

    /// Finished sound.
    pub fn sound(&self, at: usize, info: &Info) -> Vec<u8> {
        let mut room = 0;
        // SAFETY: the slot is ours until it is released, and nothing outside it is read.
        unsafe {
            let data = (self.ndk.output)(self.raw, at, &mut room);
            let (from, size) = (info.offset.max(0) as usize, info.size.max(0) as usize);
            if data.is_null() || from.checked_add(size).is_none_or(|end| end > room) { Vec::new() } else { copy(data.add(from), size) }
        }
    }

    /// Numbers from the format of what comes out.
    pub fn numbers<const N: usize>(&self, keys: [&CStr; N]) -> [Option<i32>; N] {
        // SAFETY: the format is ours and is released.
        unsafe {
            let format = (self.ndk.output_format)(self.raw);
            if format.is_null() {
                return [None; N];
            }
            let all = keys.map(|key| {
                let mut value = 0;
                (self.ndk.format_read)(format, key.as_ptr(), &mut value).then_some(value)
            });
            (self.ndk.format_delete)(format);
            all
        }
    }

    /// Shows the picture in the window, or releases it.
    pub fn release(&mut self, at: usize, show: bool) -> Result<(), i32> {
        // SAFETY: the slot came from `output`.
        check(unsafe { (self.ndk.release_output)(self.raw, at, show) })
    }
}

/// The system's own library.
#[cfg(target_os = "android")]
pub fn system() -> Result<Arc<Ndk>, String> {
    use std::sync::LazyLock;
    static ALL: LazyLock<Result<Arc<Ndk>, String>> = LazyLock::new(|| {
        let library = crate::library::open(&[c"libmediandk.so"]).ok_or("libmediandk.so does not exist")? as usize;
        // SAFETY: the library is open, is never closed, and looks as in the NDK.
        unsafe { Ndk::load(&|name| crate::library::find(library as Raw, name).map_or(null(), |found| found.cast_const())) }
    });
    ALL.clone()
}
