//! Säkra förbindelser genom systemets OpenSSL (Apache 2.0).
use super::Tls;
use crate::library::library;
use crate::net::cancel::For;
use crate::net::error::{Error, Kind};
use crate::net::socket::{Socket, Stream};
use std::ffi::{CStr, CString, c_char, c_int, c_long, c_uint, c_ulong, c_void};
use std::net::IpAddr;
use std::ptr::null_mut;
use std::time::Instant;

// libcrypto följer med libssl, så att de två alltid hör ihop.
library! { "OpenSSL" in &[c"libssl.so.4", c"libssl.so.3", c"libssl.so.1.1", c"libssl.so"];
    fn TLS_client_method() -> *const c_void;
    fn SSL_CTX_new(method: *const c_void) -> *mut c_void;
    fn SSL_CTX_free(context: *mut c_void);
    fn SSL_CTX_ctrl(context: *mut c_void, what: c_int, number: c_long, data: *mut c_void) -> c_long;
    fn SSL_CTX_set_options(context: *mut c_void, options: u64) -> u64;
    fn SSL_CTX_set_verify(context: *mut c_void, mode: c_int, callback: *const c_void);
    fn SSL_CTX_set_default_verify_paths(context: *mut c_void) -> c_int;
    fn SSL_CTX_load_verify_locations(context: *mut c_void, file: *const c_char, folder: *const c_char) -> c_int;
    fn SSL_new(context: *mut c_void) -> *mut c_void;
    fn SSL_free(ssl: *mut c_void);
    fn SSL_set_fd(ssl: *mut c_void, fd: c_int) -> c_int;
    fn SSL_ctrl(ssl: *mut c_void, what: c_int, number: c_long, data: *mut c_void) -> c_long;
    fn SSL_get0_param(ssl: *mut c_void) -> *mut c_void;
    fn SSL_connect(ssl: *mut c_void) -> c_int;
    fn SSL_read(ssl: *mut c_void, out: *mut c_void, size: c_int) -> c_int;
    fn SSL_write(ssl: *mut c_void, data: *const c_void, size: c_int) -> c_int;
    fn SSL_shutdown(ssl: *mut c_void) -> c_int;
    fn SSL_get_error(ssl: *const c_void, result: c_int) -> c_int;
    fn SSL_get_verify_result(ssl: *const c_void) -> c_long;
    fn X509_VERIFY_PARAM_set1_host(param: *mut c_void, name: *const c_char, length: usize) -> c_int;
    fn X509_VERIFY_PARAM_set1_ip_asc(param: *mut c_void, ip: *const c_char) -> c_int;
    fn X509_VERIFY_PARAM_set_hostflags(param: *mut c_void, flags: c_uint);
    fn X509_verify_cert_error_string(error: c_long) -> *const c_char;
    fn ERR_clear_error();
    fn ERR_get_error() -> c_ulong;
    fn ERR_reason_error_string(error: c_ulong) -> *const c_char;
}

const VERIFY_NONE: c_int = 0;
const VERIFY_PEER: c_int = 1;
const SET_HOST_NAME: c_int = 55;
const SET_MIN_VERSION: c_int = 123;
const TLS_1_2: c_long = 0x303;
/// Många servrar stänger utan att säga hej då. HTTP vet själv om allt kom.
const IGNORE_UNEXPECTED_EOF: u64 = 1 << 7;
const NO_PARTIAL_WILDCARDS: c_uint = 4;
/// Annars godtar OpenSSL 3 ämnets CN när certifikatet bara gäller annat än datornamn.
const NEVER_CHECK_SUBJECT: c_uint = 0x20;
const WANT_READ: c_int = 2;
const WANT_WRITE: c_int = 3;
const SYSCALL: c_int = 5;
const ZERO_RETURN: c_int = 6;

pub struct OpenSsl {
    context: *mut c_void,
}

// SAFETY: en SSL_CTX får delas mellan trådar när den är färdiginställd, och
// den ändras aldrig efter `new`.
unsafe impl Send for OpenSsl {}
unsafe impl Sync for OpenSsl {}

fn failed(what: &str) -> Error {
    // SAFETY: ger en fast text eller noll.
    let reason = unsafe {
        let text = ERR_reason_error_string(ERR_get_error());
        ERR_clear_error();
        if text.is_null() { None } else { Some(CStr::from_ptr(text).to_string_lossy()) }
    };
    Kind::Tls(reason.map_or(what.into(), |r| format!("{what} ({r})"))).into()
}

impl OpenSsl {
    /// Litar på samma utfärdare som resten av systemet, eller bara på dem i `authorities`.
    pub fn new(authorities: Option<&str>) -> Result<Self, Error> {
        Self::with(authorities, VERIFY_PEER)
    }

    /// Godtar vilket certifikat som helst. Bara när användaren har valt det.
    pub fn unchecked() -> Result<Self, Error> {
        Self::with(None, VERIFY_NONE)
    }

    fn with(authorities: Option<&str>, verify: c_int) -> Result<Self, Error> {
        load().map_err(Kind::Tls)?;
        let file = authorities.map(CString::new).transpose().map_err(|_| Kind::Tls("fel filnamn".into()))?;
        // SAFETY: `this` städar även om något här går fel.
        unsafe {
            let this = Self { context: SSL_CTX_new(TLS_client_method()) };
            if this.context.is_null() {
                return Err(failed("OpenSSL startar inte"));
            }
            SSL_CTX_set_verify(this.context, verify, std::ptr::null());
            SSL_CTX_set_options(this.context, IGNORE_UNEXPECTED_EOF);
            let loaded = match &file {
                Some(file) => SSL_CTX_load_verify_locations(this.context, file.as_ptr(), std::ptr::null()),
                None => SSL_CTX_set_default_verify_paths(this.context),
            };
            if loaded != 1 || SSL_CTX_ctrl(this.context, SET_MIN_VERSION, TLS_1_2, null_mut()) != 1 {
                return Err(failed("utfärdarna går inte att läsa"));
            }
            Ok(this)
        }
    }
}

impl Drop for OpenSsl {
    fn drop(&mut self) {
        // SAFETY: släpps en gång. Öppna förbindelser håller egna referenser.
        unsafe { SSL_CTX_free(self.context) };
    }
}

struct Secure {
    ssl: *mut c_void,
    socket: Socket,
    /// Efter ett fel får inget mer skickas, inte ens ett hej då.
    broken: bool,
}

// SAFETY: en SSL får flyttas mellan trådar, bara inte användas av två samtidigt.
unsafe impl Send for Secure {}

impl Secure {
    /// Kör ett steg tills det är klart. `Ok(0)` betyder att andra sidan stängde.
    fn run(&mut self, deadline: Instant, step: impl Fn(*mut c_void) -> c_int) -> Result<usize, Error> {
        loop {
            self.socket.check()?;
            // SAFETY: felkön hör till tråden och ska vara tom före varje steg.
            unsafe { ERR_clear_error() };
            let result = step(self.ssl);
            if result > 0 {
                return Ok(result as usize);
            }
            // SAFETY: `ssl` är öppen.
            let error = unsafe { SSL_get_error(self.ssl, result) };
            match error {
                WANT_READ => self.socket.wait(For::Reading, deadline)?,
                WANT_WRITE => self.socket.wait(For::Writing, deadline)?,
                ZERO_RETURN => return Ok(0),
                _ => {
                    self.broken = true;
                    // SAFETY: som ovan.
                    let verified = unsafe { SSL_get_verify_result(self.ssl) };
                    if verified != 0 {
                        // SAFETY: ger alltid en fast text.
                        let why = unsafe { CStr::from_ptr(X509_verify_cert_error_string(verified)) };
                        return Err(Kind::Tls(format!("certifikatet godkänns inte ({})", why.to_string_lossy())).into());
                    }
                    if error == SYSCALL {
                        let kind = std::io::Error::last_os_error().kind();
                        return Err(Kind::Io(kind).into());
                    }
                    return Err(failed("OpenSSL"));
                }
            }
        }
    }
}

impl Tls for OpenSsl {
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error> {
        let name = CString::new(host).map_err(|_| Kind::Address("fel i datorns namn"))?;
        // SAFETY: pekarna gäller under anropen. `secure` äger både SSL och
        // förbindelsen, och släpper SSL först.
        let mut secure = unsafe {
            let secure = Secure { ssl: SSL_new(self.context), socket, broken: false };
            if secure.ssl.is_null() {
                return Err(failed("OpenSSL"));
            }
            let param = SSL_get0_param(secure.ssl);
            let ok = if host.parse::<IpAddr>().is_ok() {
                X509_VERIFY_PARAM_set1_ip_asc(param, name.as_ptr())
            } else {
                X509_VERIFY_PARAM_set_hostflags(param, NO_PARTIAL_WILDCARDS | NEVER_CHECK_SUBJECT);
                let name = name.as_ptr();
                let sent = SSL_ctrl(secure.ssl, SET_HOST_NAME, 0, name.cast_mut().cast()) == 1;
                c_int::from(sent && X509_VERIFY_PARAM_set1_host(param, name, 0) == 1)
            };
            if ok != 1 || SSL_set_fd(secure.ssl, secure.socket.fd()) != 1 {
                return Err(failed("OpenSSL"));
            }
            secure
        };
        // SAFETY: `ssl` är öppen.
        match secure.run(deadline, |ssl| unsafe { SSL_connect(ssl) })? {
            0 => Err(Kind::Closed.into()),
            _ => Ok(Box::new(secure)),
        }
    }
}

fn size(length: usize) -> c_int {
    length.min(1 << 30) as c_int
}

impl Stream for Secure {
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        if out.is_empty() {
            return Ok(0);
        }
        let (to, room) = (out.as_mut_ptr(), size(out.len()));
        // SAFETY: `out` rymmer `room` bytes.
        self.run(deadline, |ssl| unsafe { SSL_read(ssl, to.cast(), room) })
    }

    fn write_all(&mut self, mut data: &[u8], deadline: Instant) -> Result<(), Error> {
        while !data.is_empty() {
            // SAFETY: `data` ligger still och är lika lång vid varje försök.
            let sent = self.run(deadline, |ssl| unsafe { SSL_write(ssl, data.as_ptr().cast(), size(data.len())) })?;
            if sent == 0 {
                return Err(Kind::Closed.into());
            }
            data = &data[sent..];
        }
        Ok(())
    }

    fn is_idle(&mut self) -> bool {
        // TLS 1.3 kan ha lagt biljetter i kön. De syns som WANT_READ, för
        // läsningen tar hand om dem själv.
        let mut byte = 0u8;
        let to = &raw mut byte;
        let result = self.run(Instant::now(), |ssl| unsafe { SSL_read(ssl, to.cast(), 1) });
        matches!(result, Err(e) if e.kind == Kind::Timeout) && !self.broken
    }
}

impl Drop for Secure {
    fn drop(&mut self) {
        // SAFETY: släpps en gång. SSL_free rör inte förbindelsen, som vi äger.
        unsafe {
            if !self.ssl.is_null() {
                if !self.broken {
                    ERR_clear_error();
                    SSL_shutdown(self.ssl); // Väntar inte på svar.
                    ERR_clear_error();
                }
                SSL_free(self.ssl);
            }
        }
    }
}
