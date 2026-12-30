//! Secure connections through Schannel, which is in every Windows. The certificates are checked
//! separately afterwards, because then it is possible to choose issuers.
use super::Tls;
use super::certificate::{names_match, pem};
use crate::net::error::{Error, Kind};
use crate::net::socket::{Socket, Stream};
use std::ffi::{c_char, c_int, c_void};
use std::net::IpAddr;
use std::ptr::{null, null_mut};
use std::sync::Arc;
use std::time::Instant;

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Handle([usize; 2]);

#[repr(C)]
#[derive(Clone, Copy)]
struct Buffer {
    size: u32,
    kind: u32,
    data: *mut c_void,
}

#[repr(C)]
struct Buffers {
    version: u32,
    count: u32,
    list: *mut Buffer,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
struct Sizes {
    header: u32,
    trailer: u32,
    longest: u32,
    buffers: u32,
    block: u32,
}

/// SCH_CREDENTIALS, from Windows 10 1809. Required for TLS 1.3.
#[repr(C)]
struct New {
    version: u32,
    format: u32,
    count: u32,
    certificates: *const c_void,
    roots: *const c_void,
    mappers: u32,
    mapper: *const c_void,
    lifespan: u32,
    flags: u32,
    parameters: u32,
    parameter: *const Parameters,
}

#[repr(C)]
struct Parameters {
    protocols: u32,
    protocol: *const c_void,
    disabled: u32,
    disabled_ciphers: u32,
    disabled_cipher: *const c_void,
    flags: u32,
}

/// SCHANNEL_CRED, for older Windows.
#[repr(C)]
struct Old {
    version: u32,
    count: u32,
    certificates: *const c_void,
    roots: *const c_void,
    mappers: u32,
    mapper: *const c_void,
    algorithms: u32,
    algorithm: *const c_void,
    enabled: u32,
    weakest: u32,
    strongest: u32,
    lifespan: u32,
    flags: u32,
    format: u32,
}

#[link(name = "secur32", kind = "raw-dylib")]
unsafe extern "system" {
    fn AcquireCredentialsHandleW(
        principal: *const u16, package: *const u16, direction: u32, logon: *const c_void, data: *const c_void,
        get_key: *const c_void, argument: *const c_void, credentials: *mut Handle, expires: *mut i64,
    ) -> i32;
    fn FreeCredentialsHandle(credentials: *const Handle) -> i32;
    fn InitializeSecurityContextW(
        credentials: *const Handle, context: *const Handle, target: *const u16, wanted: u32, reserved: u32,
        representation: u32, input: *const Buffers, reserved2: u32, new: *mut Handle, output: *mut Buffers,
        got: *mut u32, expires: *mut i64,
    ) -> i32;
    fn DeleteSecurityContext(context: *const Handle) -> i32;
    fn ApplyControlToken(context: *const Handle, input: *const Buffers) -> i32;
    fn FreeContextBuffer(buffer: *mut c_void) -> i32;
    fn QueryContextAttributesW(context: *const Handle, what: u32, out: *mut c_void) -> i32;
    fn EncryptMessage(context: *const Handle, quality: u32, message: *mut Buffers, number: u32) -> i32;
    fn DecryptMessage(context: *const Handle, message: *mut Buffers, number: u32, quality: *mut u32) -> i32;
}

#[repr(C)]
#[derive(Clone, Copy)]
struct Blob {
    size: u32,
    data: *const u8,
}

#[repr(C)]
struct Algorithm {
    name: *const c_char,
    parameters: Blob,
}

#[repr(C)]
struct Bits {
    size: u32,
    data: *const u8,
    unused: u32,
}

/// CERT_INFO.
#[repr(C)]
struct Info {
    version: u32,
    serial: Blob,
    signature: Algorithm,
    issuer: Blob,
    from: [u32; 2],
    until: [u32; 2],
    subject: Blob,
    key_algorithm: Algorithm,
    key: Bits,
    issuer_id: Bits,
    subject_id: Bits,
    extensions: u32,
    extension: *const Extension,
}

#[repr(C)]
struct Extension {
    name: *const c_char,
    critical: c_int,
    value: Blob,
}

/// CERT_CONTEXT.
#[repr(C)]
struct Certificate {
    encoding: u32,
    data: *const u8,
    size: u32,
    info: *const Info,
    store: *mut c_void,
}

#[repr(C)]
struct Usage {
    kind: u32,
    list: Names,
}

#[repr(C)]
struct Names {
    count: u32,
    names: *const *const c_char,
}

/// CERT_CHAIN_PARA.
#[repr(C)]
struct ChainWish {
    size: u32,
    usage: Usage,
    policy: Usage,
    timeout: u32,
    check_freshness: c_int,
    freshness: u32,
    resync: *const c_void,
    strong: *const c_void,
    strong_flags: u32,
}

/// The start of CERT_CHAIN_CONTEXT.
#[repr(C)]
struct Chain {
    size: u32,
    /// Zero when everything is right.
    errors: u32,
}

/// CERT_CHAIN_ENGINE_CONFIG.
#[repr(C)]
struct EngineConfig {
    size: u32,
    restricted: [*const c_void; 3],
    additional: u32,
    additional_stores: *const c_void,
    flags: u32,
    timeout: u32,
    most_cached: u32,
    cycle: u32,
    only_roots: *const c_void,
    only_people: *const c_void,
    only_flags: u32,
}

#[repr(C)]
struct PolicyWish {
    size: u32,
    flags: u32,
    extra: *const ServerName,
}

#[repr(C)]
struct ServerName {
    size: u32,
    who: u32,
    skip: u32,
    name: *const u16,
}

#[repr(C)]
struct PolicyResult {
    size: u32,
    error: u32,
    place: [i32; 2],
    extra: *const c_void,
}

#[link(name = "crypt32", kind = "raw-dylib")]
unsafe extern "system" {
    fn CertOpenStore(provider: *const c_char, encoding: u32, legacy: usize, flags: u32, data: *const c_void) -> *mut c_void;
    fn CertCloseStore(store: *mut c_void, flags: u32) -> c_int;
    fn CertAddEncodedCertificateToStore(
        store: *mut c_void, encoding: u32, data: *const u8, size: u32, how: u32, out: *mut *const Certificate,
    ) -> c_int;
    fn CertCreateCertificateChainEngine(config: *const EngineConfig, engine: *mut *mut c_void) -> c_int;
    fn CertFreeCertificateChainEngine(engine: *mut c_void);
    fn CertGetCertificateChain(
        engine: *mut c_void, certificate: *const Certificate, time: *const c_void, store: *mut c_void,
        wish: *const ChainWish, flags: u32, reserved: *const c_void, chain: *mut *const Chain,
    ) -> c_int;
    fn CertFreeCertificateChain(chain: *const Chain);
    fn CertVerifyCertificateChainPolicy(
        policy: *const c_char, chain: *const Chain, wish: *const PolicyWish, result: *mut PolicyResult,
    ) -> c_int;
    fn CertFindExtension(name: *const c_char, count: u32, list: *const Extension) -> *const Extension;
    fn CertFreeCertificateContext(certificate: *const Certificate) -> c_int;
}

const OUTBOUND: u32 = 2;
const TLS_1_2: u32 = 0x800;
const TLS_1_3: u32 = 0x2000;
/// We check the certificate ourselves, never present one of our own and use no obsolete algorithms.
const FLAGS: u32 = 0x8 | 0x10 | 0x0040_0000;
/// A stream with order and encryption, Windows provides the memory, and we check ourselves.
const WANTED: u32 = 0x4 | 0x8 | 0x10 | 0x80 | 0x100 | 0x8000 | 0x8_0000;

const EMPTY: u32 = 0;
const DATA: u32 = 1;
const TOKEN: u32 = 2;
const EXTRA: u32 = 5;
const TRAILER: u32 = 6;
const HEADER: u32 = 7;

const OK: i32 = 0;
const CONTINUE: i32 = 0x0009_0312;
const NO_OWN_CERTIFICATE: i32 = 0x0009_0320;
const CLOSED: i32 = 0x0009_0317;
/// The server wants to change keys or sends a ticket.
const AGAIN: i32 = 0x0009_0321;
const INCOMPLETE: i32 = 0x8009_0318_u32 as i32;

const STREAM_SIZES: u32 = 4;
const REMOTE_CERTIFICATE: u32 = 0x53;

/// Has room for several records, which are at most about 18 kB.
const ROOM: usize = 64 << 10;
/// How much a connect may ask for at once.
const MOST: usize = 1 << 20;

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}

fn failed(status: i32) -> Error {
    let reason = std::io::Error::from_raw_os_error(status);
    Kind::Tls(format!("Schannel: {reason}")).into()
}

/// Issuers to trust instead of the system's.
struct Trust {
    store: *mut c_void,
    engine: *mut c_void,
}

// SAFETY: both may be used from several threads, and do not change after `new`.
unsafe impl Send for Trust {}
unsafe impl Sync for Trust {}

impl Trust {
    fn new(file: &str) -> Option<Self> {
        let all = pem(&std::fs::read(file).ok()?)?;
        // SAFETY: `this` cleans up even if something goes wrong, and the pointers are valid during the
        // calls.
        unsafe {
            const MEMORY: *const c_char = 2 as _;
            let mut this = Self { store: CertOpenStore(MEMORY, 0, 0, 0, null()), engine: null_mut() };
            if this.store.is_null() {
                return None;
            }
            for one in all {
                if CertAddEncodedCertificateToStore(this.store, 1, one.as_ptr(), one.len() as u32, 4, null_mut()) == 0 {
                    return None;
                }
            }
            let config = EngineConfig {
                size: size_of::<EngineConfig>() as u32, restricted: [null(); 3], additional: 0, additional_stores: null(),
                flags: 0, timeout: 0, most_cached: 0, cycle: 0, only_roots: this.store, only_people: null(), only_flags: 0,
            };
            (CertCreateCertificateChainEngine(&config, &mut this.engine) != 0).then_some(this)
        }
    }
}

impl Drop for Trust {
    fn drop(&mut self) {
        // SAFETY: released once, in this order.
        unsafe {
            if !self.engine.is_null() {
                CertFreeCertificateChainEngine(self.engine);
            }
            if !self.store.is_null() {
                CertCloseStore(self.store, 0);
            }
        }
    }
}

/// The server's certificate.
struct Remote(*const Certificate);

// SAFETY: owned by one thread at a time.
unsafe impl Send for Remote {}

impl Drop for Remote {
    fn drop(&mut self) {
        // SAFETY: released once.
        unsafe { CertFreeCertificateContext(self.0) };
    }
}

impl Remote {
    /// Is it valid for the address, or for any host name at all? Otherwise Windows accepts the subject's
    /// CN.
    fn has_name(&self, address: Option<IpAddr>) -> bool {
        // SAFETY: the certificate is valid as long as `self` is.
        unsafe {
            let info = &*(*self.0).info;
            let names = CertFindExtension(c"2.5.29.17".as_ptr(), info.extensions, info.extension);
            let value = match names.as_ref() {
                Some(names) if !names.value.data.is_null() => names.value,
                _ => return false,
            };
            names_match(std::slice::from_raw_parts(value.data, value.size as usize), address)
        }
    }

    /// Sometimes fetches issuers from the network, so it may take time.
    fn check(&self, host: &str, trust: Option<&Trust>, timeout: u32) -> Result<(), String> {
        let address = host.parse::<IpAddr>().ok();
        let purpose = c"1.3.6.1.5.5.7.3.1".as_ptr();
        let wish = ChainWish {
            size: size_of::<ChainWish>() as u32,
            usage: Usage { kind: 1, list: Names { count: 1, names: &purpose } },
            policy: Usage { kind: 0, list: Names { count: 0, names: null() } },
            timeout, check_freshness: 0, freshness: 0, resync: null(), strong: null(), strong_flags: 0,
        };
        let name = wide(host);
        // We compare addresses ourselves, because not every Windows does.
        const SKIP_NAME: u32 = 0x1000;
        let server = ServerName {
            size: size_of::<ServerName>() as u32, who: 2, skip: if address.is_some() { SKIP_NAME } else { 0 }, name: name.as_ptr(),
        };
        let policy = PolicyWish { size: size_of::<PolicyWish>() as u32, flags: 0, extra: &server };
        let mut result = PolicyResult { size: size_of::<PolicyResult>() as u32, error: 0, place: [0; 2], extra: null() };
        // SAFETY: all pointers are valid during the calls, and the chain is released once.
        let (error, errors) = unsafe {
            const SSL: *const c_char = 4 as _;
            let (engine, mut chain) = (trust.map_or(null_mut(), |t| t.engine), null());
            if CertGetCertificateChain(engine, self.0, null(), (*self.0).store, &wish, 0, null(), &mut chain) == 0 {
                return Err(std::io::Error::last_os_error().to_string());
            }
            let errors = (*chain).errors;
            let done = CertVerifyCertificateChainPolicy(SSL, chain, &policy, &mut result);
            CertFreeCertificateChain(chain);
            if done == 0 {
                return Err(std::io::Error::last_os_error().to_string());
            }
            (result.error, errors)
        };
        match error {
            // The rule for servers lets through a chain that does not reach an issuer in Wine, so the chain's
            // own errors also decide.
            0 if errors & 1 != 0 => Err("it has expired, or is not valid yet".into()),
            0 if errors != 0 => Err("it is not issued by anyone we trust".into()),
            0 if self.has_name(address) => Ok(()),
            0 | 0x800b_010f => Err("it is not valid for this host".into()),
            0x800b_0101 => Err("it has expired, or is not valid yet".into()),
            0x800b_0109 | 0x800b_010a | 0x800b_0112 => Err("it is not issued by anyone we trust".into()),
            other => Err(std::io::Error::from_raw_os_error(other as i32).to_string()),
        }
    }
}

/// The settings, which all connections share.
struct Credentials(Handle);

// SAFETY: may be used from several threads at once.
unsafe impl Send for Credentials {}
unsafe impl Sync for Credentials {}

impl Drop for Credentials {
    fn drop(&mut self) {
        // SAFETY: released once, when no connection uses them.
        unsafe { FreeCredentialsHandle(&self.0) };
    }
}

impl Credentials {
    fn new() -> Result<Self, Error> {
        let parameters =
            Parameters { protocols: 0, protocol: null(), disabled: !(TLS_1_2 | TLS_1_3), disabled_ciphers: 0, disabled_cipher: null(), flags: 0 };
        let new = New {
            version: 5, format: 0, count: 0, certificates: null(), roots: null(), mappers: 0, mapper: null(), lifespan: 0,
            flags: FLAGS, parameters: 1, parameter: &parameters,
        };
        let old = Old {
            version: 4, count: 0, certificates: null(), roots: null(), mappers: 0, mapper: null(), algorithms: 0,
            algorithm: null(), enabled: TLS_1_2, weakest: 0, strongest: 0, lifespan: 0, flags: FLAGS, format: 0,
        };
        let package = wide("Microsoft Unified Security Protocol Provider");
        let mut status = OK;
        for data in [(&raw const new).cast::<c_void>(), (&raw const old).cast()] {
            let (mut handle, mut expires) = (Handle::default(), 0);
            // SAFETY: all pointers are valid during the call.
            status = unsafe {
                AcquireCredentialsHandleW(
                    null(), package.as_ptr(), OUTBOUND, null(), data, null(), null(), &mut handle, &mut expires,
                )
            };
            if status == OK {
                return Ok(Self(handle));
            }
        }
        Err(failed(status))
    }
}

pub struct Schannel {
    credentials: Arc<Credentials>,
    trust: Option<Arc<Trust>>,
    verify: bool,
}

impl Schannel {
    /// Trusts the same issuers as the rest of the system, or only those in `authorities`.
    pub fn new(authorities: Option<&str>) -> Result<Self, Error> {
        let trust = match authorities {
            Some(file) => Some(Arc::new(Trust::new(file).ok_or_else(|| Kind::Tls("the issuers can't be read".into()))?)),
            None => None,
        };
        Ok(Self { credentials: Arc::new(Credentials::new()?), trust, verify: true })
    }

    /// Accepts any certificate. Only when the user has chosen it.
    pub fn unchecked() -> Result<Self, Error> {
        Ok(Self { credentials: Arc::new(Credentials::new()?), trust: None, verify: false })
    }
}

impl Tls for Schannel {
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error> {
        if host.contains('\0') {
            return Err(Kind::Address("error in the host name").into());
        }
        // An address is not sent as a name.
        let name = host.parse::<IpAddr>().is_err().then(|| wide(host));
        let mut secure = Secure {
            credentials: self.credentials.clone(), context: None, name, socket, sizes: Sizes::default(),
            data: vec![0; ROOM], plain: 0..0, raw: 0..0, message: Vec::new(), closed: false, broken: false,
        };
        secure.handshake(deadline)?;
        if self.verify {
            let mut remote = Remote(null());
            secure.query(REMOTE_CERTIFICATE, (&raw mut remote.0).cast())?;
            if remote.0.is_null() {
                return Err(Kind::Tls("the server has no certificate".into()).into());
            }
            let (trust, owned) = (self.trust.clone(), host.to_owned());
            let timeout = deadline.saturating_duration_since(Instant::now()).as_millis().clamp(1, 60_000) as u32;
            let checked = secure.socket.cancel().outside(deadline, move || remote.check(&owned, trust.as_deref(), timeout))?;
            checked.map_err(|why| Kind::Tls(format!("the certificate is not accepted ({why})")))?;
        }
        let mut sizes = Sizes::default();
        secure.query(STREAM_SIZES, (&raw mut sizes).cast())?;
        secure.sizes = sizes;
        Ok(Box::new(secure))
    }
}

struct Secure {
    credentials: Arc<Credentials>,
    context: Option<Handle>,
    name: Option<Vec<u16>>,
    socket: Socket,
    sizes: Sizes,
    /// What has arrived. It is decrypted in place: first `plain`, which is decrypted but not read, then
    /// `raw`, which is not decrypted yet.
    data: Vec<u8>,
    plain: std::ops::Range<usize>,
    raw: std::ops::Range<usize>,
    /// Reused for what is sent.
    message: Vec<u8>,
    /// The other side has said goodbye.
    closed: bool,
    /// After an error nothing more may be sent, not even a goodbye.
    broken: bool,
}

// SAFETY: a connection may be moved between threads, just not used by two at once.
unsafe impl Send for Secure {}

impl Secure {
    fn query(&self, what: u32, out: *mut c_void) -> Result<(), Error> {
        let context = self.context.as_ref().ok_or(Kind::Closed)?;
        // SAFETY: the caller gives a pointer of the right kind.
        let status = unsafe { QueryContextAttributesW(context, what, out) };
        if status == OK { Ok(()) } else { Err(failed(status)) }
    }

    /// Fetches more from the network. False when the other side has closed.
    fn fetch(&mut self, deadline: Instant) -> Result<bool, Error> {
        if self.raw.start > 0 && self.plain.is_empty() {
            self.data.copy_within(self.raw.clone(), 0);
            (self.raw, self.plain) = (0..self.raw.len(), 0..0);
        }
        if self.raw.end == self.data.len() {
            if self.data.len() >= MOST {
                return Err(Kind::TooLarge("an encrypted record").into());
            }
            self.data.resize(self.data.len() * 2, 0);
        }
        let count = self.socket.read(&mut self.data[self.raw.end..], deadline)?;
        self.raw.end += count;
        Ok(count > 0)
    }

    /// One step in the connect. Gives the answer and what should be sent.
    fn step(&mut self, input: bool) -> (i32, Vec<u8>) {
        let raw = &mut self.data[self.raw.clone()];
        let mut to = [
            Buffer { size: raw.len() as u32, kind: TOKEN, data: raw.as_mut_ptr().cast() },
            Buffer { size: 0, kind: EMPTY, data: null_mut() },
        ];
        let mut from = [Buffer { size: 0, kind: TOKEN, data: null_mut() }];
        let to_list = Buffers { version: 0, count: 2, list: to.as_mut_ptr() };
        let mut from_list = Buffers { version: 0, count: 1, list: from.as_mut_ptr() };
        let (mut new, mut got, mut expires) = (self.context.unwrap_or_default(), 0, 0);
        let old = self.context.as_ref().map_or(null(), |c| &raw const *c);
        let name = self.name.as_ref().map_or(null(), |n| n.as_ptr());
        let input = if input { &raw const to_list } else { null() };
        // SAFETY: all pointers are valid during the call, and the answer is released once.
        let (status, message) = unsafe {
            let status = InitializeSecurityContextW(
                &self.credentials.0, old, name, WANTED, 0, 0, input, 0, &mut new, &mut from_list, &mut got, &mut expires,
            );
            let mut message = Vec::new();
            if !from[0].data.is_null() {
                message.extend_from_slice(std::slice::from_raw_parts(from[0].data.cast(), from[0].size as usize));
                FreeContextBuffer(from[0].data);
            }
            (status, message)
        };
        if self.context.is_none() && status >= 0 {
            self.context = Some(new);
        }
        // What was left over belongs to the next step, or is already data.
        if status == OK || status == CONTINUE {
            let left = if !input.is_null() && to[1].kind == EXTRA { to[1].size as usize } else { 0 };
            self.raw.start = self.raw.end - left.min(self.raw.len());
        }
        (status, message)
    }

    fn handshake(&mut self, deadline: Instant) -> Result<(), Error> {
        let result = self.shake(deadline);
        self.broken |= result.is_err();
        result
    }

    fn shake(&mut self, deadline: Instant) -> Result<(), Error> {
        let mut input = self.context.is_some();
        loop {
            self.socket.check()?;
            let (status, message) = self.step(input);
            if !message.is_empty() {
                // If it does not work, that is because of the error, which is reported below.
                let sent = self.socket.write_all(&message, deadline);
                if status >= 0 {
                    sent?;
                }
            }
            input = true;
            let more = match status {
                OK => return Ok(()),
                CONTINUE => self.raw.is_empty(),
                NO_OWN_CERTIFICATE => false,
                INCOMPLETE => true,
                _ => return Err(failed(status)),
            };
            if more && !self.fetch(deadline)? {
                return Err(Kind::Closed.into());
            }
        }
    }

    /// Decrypts the next record if all of it has arrived. Gives the answer from Windows.
    fn decrypt(&mut self) -> i32 {
        let Some(context) = &self.context else { return CLOSED };
        let raw = &mut self.data[self.raw.clone()];
        let base = raw.as_mut_ptr();
        let empty = Buffer { size: 0, kind: EMPTY, data: null_mut() };
        let mut list = [Buffer { size: raw.len() as u32, kind: DATA, data: base.cast() }, empty, empty, empty];
        let mut message = Buffers { version: 0, count: 4, list: list.as_mut_ptr() };
        let mut quality = 0;
        // SAFETY: the list and the record are valid during the call. It is rewritten in place.
        let status = unsafe { DecryptMessage(context, &mut message, 0, &mut quality) };
        if status != OK && status != AGAIN && status != CLOSED {
            return status;
        }
        let end = self.raw.end;
        self.raw.start = end;
        for buffer in &list {
            let size = buffer.size as usize;
            match buffer.kind {
                EXTRA => self.raw.start = end - size.min(end),
                DATA if status == OK && size > 0 => {
                    let at = self.data.as_ptr().addr();
                    let start = (buffer.data.addr()).saturating_sub(at).min(end);
                    self.plain = start..(start + size).min(end);
                }
                _ => {}
            }
        }
        status
    }

    /// Makes sure that there is something decrypted. False when the other side has closed.
    fn fill(&mut self, deadline: Instant) -> Result<bool, Error> {
        while self.plain.is_empty() {
            self.socket.check()?;
            if self.closed {
                return Ok(false);
            }
            let status = if self.raw.is_empty() { INCOMPLETE } else { self.decrypt() };
            match status {
                OK => {}
                // Many servers close without saying goodbye. HTTP itself knows whether everything arrived.
                INCOMPLETE => self.closed = !self.fetch(deadline)?,
                CLOSED => self.closed = true,
                AGAIN => self.handshake(deadline)?,
                _ => {
                    self.broken = true;
                    return Err(failed(status));
                }
            }
        }
        Ok(true)
    }
}

impl Stream for Secure {
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        if out.is_empty() || !self.fill(deadline)? {
            return Ok(0);
        }
        let count = out.len().min(self.plain.len());
        out[..count].copy_from_slice(&self.data[self.plain.start..][..count]);
        self.plain.start += count;
        Ok(count)
    }

    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), Error> {
        let context = self.context.ok_or(Kind::Closed)?;
        let (header, trailer) = (self.sizes.header as usize, self.sizes.trailer as usize);
        for part in data.chunks((self.sizes.longest as usize).max(1)) {
            self.message.clear();
            self.message.resize(header, 0);
            self.message.extend_from_slice(part);
            self.message.resize(header + part.len() + trailer, 0);
            let base = self.message.as_mut_ptr();
            // SAFETY: the three parts are one after the other in `message`.
            let (status, list) = unsafe {
                let mut list = [
                    Buffer { size: header as u32, kind: HEADER, data: base.cast() },
                    Buffer { size: part.len() as u32, kind: DATA, data: base.add(header).cast() },
                    Buffer { size: trailer as u32, kind: TRAILER, data: base.add(header + part.len()).cast() },
                    Buffer { size: 0, kind: EMPTY, data: null_mut() },
                ];
                (EncryptMessage(&context, 0, &mut Buffers { version: 0, count: 4, list: list.as_mut_ptr() }, 0), list)
            };
            let length = list[..3].iter().map(|b| b.size as usize).sum::<usize>().min(self.message.len());
            let sent = if status == OK { self.socket.write_all(&self.message[..length], deadline) } else { Err(failed(status)) };
            // Half a record cannot be continued from.
            self.broken |= sent.is_err();
            sent?;
        }
        Ok(())
    }

    fn is_idle(&mut self) -> bool {
        // TLS 1.3 may have put tickets in the queue. The read takes care of them.
        !self.broken && matches!(self.fill(Instant::now()), Err(e) if e.kind == Kind::Timeout) && self.raw.is_empty()
    }
}

impl Drop for Secure {
    fn drop(&mut self) {
        let Some(context) = self.context else { return };
        if !self.broken {
            let mut what = 1u32; // SCHANNEL_SHUTDOWN
            let mut list = [Buffer { size: 4, kind: TOKEN, data: (&raw mut what).cast() }];
            // SAFETY: the pointers are valid during the call.
            unsafe { ApplyControlToken(&context, &Buffers { version: 0, count: 1, list: list.as_mut_ptr() }) };
            self.raw = 0..0;
            let (_, message) = self.step(false);
            let _ = self.socket.write_now(&message);
        }
        // SAFETY: released once.
        unsafe { DeleteSecurityContext(&context) };
    }
}

