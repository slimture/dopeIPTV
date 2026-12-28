//! Det som används av Androids NDK: AMediaDrm, AMediaCrypto och AMediaCodec med lås, i
//! `libmediandk.so`. Skrivet för hand efter huvudfilerna och källan i AOSP
//! (frameworks/av/media/ndk, Apache 2.0). Allt hämtas när en låst ström behöver det.
//!
//! | | Från Android |
//! |---|---|
//! | AMediaDrm, AMediaCrypto, AMediaCodec, AMediaFormat | 5 (21) |
//! | AMediaCodecCryptoInfo_setPattern | 7 (24), behövs bara för mönster (cbcs) |
//! | AMediaCodec_getName, AMediaCodec_releaseName | 9 (28), klarar sig utan |
//! | AMediaDrm_setOnKeysChangeListener | 10 (29), klarar sig utan |
use crate::protect::Id;
use std::ffi::{CStr, CString, c_char, c_int, c_long, c_void};
use std::ptr::{null, null_mut};
use std::sync::Arc;

pub type Raw = *mut c_void;

/// AMediaDrmByteArray, som också är AMediaDrmSessionId, AMediaDrmScope och AMediaDrmKeyId.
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

/// cryptoinfo_pattern_t: så många block låsta, och så många öppna.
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
/// AMEDIACODEC_ERROR_INSUFFICIENT_RESOURCE och _RECLAIMED.
pub const TAKEN: i32 = 1100;
pub const RECLAIMED: i32 = 1101;
/// AMEDIACODEC_BUFFER_FLAG_END_OF_STREAM.
pub const END: u32 = 4;
const LATER: isize = -1;
const NEWS: [isize; 2] = [-2, -3];

macro_rules! table {
    ($($(#[$note:meta])* $name:ident = $symbol:literal ($($arg:ty),*) $(-> $out:ty)?;)* ; $($(#[$more:meta])* $maybe:ident = $extra:literal ($($given:ty),*) $(-> $back:ty)?;)*) => {
        /// Funktionerna i `libmediandk.so`.
        pub struct Ndk {
            $($(#[$note])* pub $name: unsafe extern "C" fn($($arg),*) $(-> $out)?,)*
            $($(#[$more])* pub $maybe: Option<unsafe extern "C" fn($($given),*) $(-> $back)?>,)*
        }

        impl Ndk {
            /// `find` ger adressen till en funktion, eller noll.
            ///
            /// # Safety
            /// Det som `find` ger ser ut som i NDK:n.
            pub unsafe fn load(find: &dyn Fn(&CStr) -> *const c_void) -> Result<Arc<Self>, String> {
                // SAFETY: enligt ovan.
                unsafe {
                    Ok(Arc::new(Self {
                        $($name: {
                            let found = find($symbol);
                            if found.is_null() {
                                return Err(format!("Android är för gammalt, {} saknas", $symbol.to_string_lossy()));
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
    /// Ger något också när det inte gick. Då säger nästa anrop det.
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

/// Systemets egna byte, kopierade. De gäller bara till nästa anrop.
///
/// # Safety
/// `data` är noll eller `size` byte lång.
pub(super) unsafe fn copy(data: *const u8, size: usize) -> Vec<u8> {
    // SAFETY: enligt ovan.
    if data.is_null() || size == 0 { Vec::new() } else { unsafe { std::slice::from_raw_parts(data, size) }.to_vec() }
}

/// En session. Android 8 känner igen den på pekaren som systemet gav, nyare på innehållet, så båda
/// sparas. Pekaren gäller tills sessionen stängs.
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

/// En AMediaDrm. Bara tråden som gjorde den rör den.
pub struct Drm {
    ndk: Arc<Ndk>,
    pub raw: Raw,
}

impl Drop for Drm {
    fn drop(&mut self) {
        // SAFETY: den är vår, och alla sessioner är stängda.
        unsafe { (self.ndk.drm_release)(self.raw) };
    }
}

impl Drm {
    pub fn new(ndk: &Arc<Ndk>, system: &Id) -> Option<Self> {
        // SAFETY: numret är sexton byte.
        unsafe {
            if !(ndk.supported)(system.as_ptr(), null()) {
                return None;
            }
            let raw = (ndk.drm)(system.as_ptr());
            (!raw.is_null()).then(|| Self { ndk: ndk.clone(), raw })
        }
    }

    pub fn listen(&self, event: OnEvent, keys: OnKeys) {
        // SAFETY: funktionerna lever för alltid.
        unsafe {
            (self.ndk.on_event)(self.raw, Some(event));
            if let Some(listen) = self.ndk.on_keys {
                listen(self.raw, Some(keys));
            }
        }
    }

    pub fn property(&self, name: &CStr) -> Result<String, i32> {
        let mut text = null();
        // SAFETY: texten är systemets, och läses genast.
        unsafe {
            check((self.ndk.property)(self.raw, name.as_ptr(), &mut text))?;
            Ok(if text.is_null() { String::new() } else { CStr::from_ptr(text).to_string_lossy().into_owned() })
        }
    }

    pub fn open(&self) -> Result<Name, i32> {
        let mut id = Bytes { data: null(), size: 0 };
        // SAFETY: svaret läggs i `id`, och kopieras genast.
        unsafe {
            check((self.ndk.open)(self.raw, &mut id))?;
            let name = Name { at: id.data as usize, id: copy(id.data, id.size) };
            if name.id.is_empty() { Err(0) } else { Ok(name) }
        }
    }

    pub fn close(&self, session: &Name) {
        // SAFETY: sessionen är öppen, och används inte mer.
        unsafe { (self.ndk.close)(self.raw, &session.view()) };
    }

    /// Frågan till licensservern.
    pub fn request(&self, session: &Name, pssh: &[u8]) -> Result<Vec<u8>, i32> {
        let (mut data, mut size) = (null(), 0);
        // SAFETY: allt lever under anropet, och svaret kopieras genast.
        unsafe {
            check((self.ndk.request)(self.raw, &session.view(), pssh.as_ptr(), pssh.len(), c"video/mp4".as_ptr(), STREAMING, null(), 0, &mut data, &mut size))?;
            Ok(copy(data, size))
        }
    }

    pub fn provide(&self, session: &Name, answer: &[u8]) -> Result<(), i32> {
        let mut set = Bytes { data: null(), size: 0 };
        // SAFETY: som ovan.
        check(unsafe { (self.ndk.provide)(self.raw, &session.view(), answer.as_ptr(), answer.len(), &mut set) })
    }

    /// Frågan om ett certifikat till enheten, och vart den ska.
    pub fn provision(&self) -> Result<(Vec<u8>, String), i32> {
        // Systemet nekar om storleken är noll från början, fast den bara är ett svar.
        let (mut data, mut size, mut url) = (null(), 1, null());
        // SAFETY: som ovan.
        unsafe {
            check((self.ndk.provision)(self.raw, &mut data, &mut size, &mut url))?;
            let url = if url.is_null() { String::new() } else { CStr::from_ptr(url).to_string_lossy().into_owned() };
            Ok((copy(data, size), url))
        }
    }

    pub fn provisioned(&self, answer: &[u8]) -> Result<(), i32> {
        // SAFETY: som ovan.
        check(unsafe { (self.ndk.provisioned)(self.raw, answer.as_ptr(), answer.len()) })
    }
}

/// En AMediaCrypto, som låter avkodaren använda nycklarna i en session.
struct Crypto {
    ndk: Arc<Ndk>,
    raw: Raw,
}

impl Drop for Crypto {
    fn drop(&mut self) {
        // SAFETY: den är vår, och avkodaren är borta.
        unsafe { (self.ndk.crypto_delete)(self.raw) };
    }
}

/// Det som avkodaren ska veta om strömmen.
pub struct Settings<'a> {
    pub mime: &'a CStr,
    pub numbers: Vec<(&'static CStr, i32)>,
    pub private: &'a [Vec<u8>],
}

/// Hur en bit är låst.
pub struct Lock<'a> {
    pub key: &'a Id,
    pub iv: &'a Id,
    pub chained: bool,
    /// Så många block låsta och öppna om vartannat. Noll är allt.
    pub pattern: (u32, u32),
    /// Öppna och låsta byte om vartannat.
    pub parts: &'a [(usize, usize)],
}

pub enum Output {
    Ready(usize, Info),
    /// Formatet ändrades.
    News,
    Nothing,
}

/// En avkodare. Bara tråden som har den rör den.
pub struct Codec {
    ndk: Arc<Ndk>,
    raw: Raw,
    started: bool,
    /// En plats som är tagen men inte lämnad, för att det gick fel.
    held: Option<usize>,
    /// Släpps efter avkodaren.
    crypto: Option<Crypto>,
}

impl Drop for Codec {
    fn drop(&mut self) {
        // SAFETY: avkodaren är vår.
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

    /// Systemets vanliga avkodare för formatet.
    pub fn usual(ndk: &Arc<Ndk>, mime: &CStr) -> Option<Self> {
        // SAFETY: namnet slutar med en nolla.
        Self::own(ndk, unsafe { (ndk.by_type)(mime.as_ptr()) })
    }

    pub fn named(ndk: &Arc<Ndk>, name: &str) -> Option<Self> {
        let name = CString::new(name).ok()?;
        // SAFETY: som ovan.
        Self::own(ndk, unsafe { (ndk.by_name)(name.as_ptr()) })
    }

    pub fn name(&self) -> Option<String> {
        let (name, release) = (self.ndk.name?, self.ndk.name_release?);
        let mut text = null_mut();
        // SAFETY: texten är systemets, och lämnas tillbaka när den är läst.
        unsafe {
            if name(self.raw, &mut text) != 0 || text.is_null() {
                return None;
            }
            let copy = CStr::from_ptr(text).to_string_lossy().into_owned();
            release(self.raw, text);
            Some(copy)
        }
    }

    /// `window` är noll för ljud.
    pub fn start(&mut self, settings: &Settings, window: usize, system: &Id, session: &[u8]) -> Result<(), i32> {
        let ndk = self.ndk.clone();
        // SAFETY: formatet är vårt och släpps, och allt i det kopieras. Fönstret lever, enligt den som gav det.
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

    /// Glömmer allt som är på väg. Nästa bit måste gå att börja på.
    pub fn flush(&mut self) -> Result<(), i32> {
        self.held = None;
        // SAFETY: avkodaren är i gång.
        check(unsafe { (self.ndk.flush)(self.raw) })
    }

    pub fn has_patterns(&self) -> bool {
        self.ndk.pattern.is_some()
    }

    /// Lämnar en bit till avkodaren. Falskt när den inte har plats just nu, och `Err(0)` när biten är
    /// större än dess buffert. Efter ett fel går samma bit att lämna igen.
    pub fn give(&mut self, data: &[u8], lock: Option<&Lock>, time: u64, flags: u32) -> Result<bool, i32> {
        let ndk = &self.ndk;
        // SAFETY: platsen är vår från det att vi får den tills vi lämnar den.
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
            // I NDK:n är kedjan 3, för talet går rakt till CryptoPlugin::Mode. I Java är den 2.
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
        // SAFETY: avkodaren är i gång.
        match unsafe { (self.ndk.dequeue_output)(self.raw, &mut info, 0) } {
            at if at >= 0 => Ok(Output::Ready(at as usize, info)),
            LATER => Ok(Output::Nothing),
            at if NEWS.contains(&at) => Ok(Output::News),
            code => Err(code as i32),
        }
    }

    /// Färdigt ljud.
    pub fn sound(&self, at: usize, info: &Info) -> Vec<u8> {
        let mut room = 0;
        // SAFETY: platsen är vår tills den släpps, och inget läses utanför den.
        unsafe {
            let data = (self.ndk.output)(self.raw, at, &mut room);
            let (from, size) = (info.offset.max(0) as usize, info.size.max(0) as usize);
            if data.is_null() || from.checked_add(size).is_none_or(|end| end > room) { Vec::new() } else { copy(data.add(from), size) }
        }
    }

    /// Tal ur formatet på det som kommer ut.
    pub fn numbers<const N: usize>(&self, keys: [&CStr; N]) -> [Option<i32>; N] {
        // SAFETY: formatet är vårt och släpps.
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

    /// Visar bilden i fönstret, eller släpper den.
    pub fn release(&mut self, at: usize, show: bool) -> Result<(), i32> {
        // SAFETY: platsen kom ur `output`.
        check(unsafe { (self.ndk.release_output)(self.raw, at, show) })
    }
}

/// Systemets eget bibliotek.
#[cfg(target_os = "android")]
pub fn system() -> Result<Arc<Ndk>, String> {
    use std::sync::LazyLock;
    static ALL: LazyLock<Result<Arc<Ndk>, String>> = LazyLock::new(|| {
        let library = crate::library::open(&[c"libmediandk.so"]).ok_or("libmediandk.so finns inte")? as usize;
        // SAFETY: biblioteket är öppet, stängs aldrig, och ser ut som i NDK:n.
        unsafe { Ndk::load(&|name| crate::library::find(library as Raw, name).map_or(null(), |found| found.cast_const())) }
    });
    ALL.clone()
}
