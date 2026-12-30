//! Secure connections through the system's OpenSSL (Apache 2.0).
use super::Tls;
use crate::library::library;
use crate::net::cancel::For;
use crate::net::error::{Error, Kind};
use crate::net::socket::{Socket, Stream};
use std::ffi::{CStr, CString, c_char, c_int, c_long, c_uint, c_ulong, c_void};
use std::net::IpAddr;
use std::ptr::null_mut;
use std::time::Instant;

// libcrypto comes along with libssl, so that the two always belong together.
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
/// Many servers close without saying goodbye. HTTP itself knows whether everything arrived.
const IGNORE_UNEXPECTED_EOF: u64 = 1 << 7;
const NO_PARTIAL_WILDCARDS: c_uint = 4;
/// Otherwise OpenSSL 3 accepts the subject's CN when the certificate is only valid for things other
/// than host names.
const NEVER_CHECK_SUBJECT: c_uint = 0x20;
const WANT_READ: c_int = 2;
const WANT_WRITE: c_int = 3;
const SYSCALL: c_int = 5;
const ZERO_RETURN: c_int = 6;

pub struct OpenSsl {
    context: *mut c_void,
}

// SAFETY: an SSL_CTX may be shared between threads once it is configured, and it is never changed
// after `new`.
unsafe impl Send for OpenSsl {}
unsafe impl Sync for OpenSsl {}

fn failed(what: &str) -> Error {
    // SAFETY: gives a constant text or null.
    let reason = unsafe {
        let text = ERR_reason_error_string(ERR_get_error());
        ERR_clear_error();
        if text.is_null() { None } else { Some(CStr::from_ptr(text).to_string_lossy()) }
    };
    Kind::Tls(reason.map_or(what.into(), |r| format!("{what} ({r})"))).into()
}

impl OpenSsl {
    /// Trusts the same issuers as the rest of the system, or only those in `authorities`.
    pub fn new(authorities: Option<&str>) -> Result<Self, Error> {
        Self::with(authorities, VERIFY_PEER)
    }

    /// Accepts any certificate. Only when the user has chosen it.
    pub fn unchecked() -> Result<Self, Error> {
        Self::with(None, VERIFY_NONE)
    }

    fn with(authorities: Option<&str>, verify: c_int) -> Result<Self, Error> {
        load().map_err(Kind::Tls)?;
        let file = authorities.map(CString::new).transpose().map_err(|_| Kind::Tls("wrong file name".into()))?;
        // SAFETY: `this` cleans up even if something here goes wrong.
        unsafe {
            let this = Self { context: SSL_CTX_new(TLS_client_method()) };
            if this.context.is_null() {
                return Err(failed("OpenSSL does not start"));
            }
            SSL_CTX_set_verify(this.context, verify, std::ptr::null());
            SSL_CTX_set_options(this.context, IGNORE_UNEXPECTED_EOF);
            let loaded = match &file {
                Some(file) => SSL_CTX_load_verify_locations(this.context, file.as_ptr(), std::ptr::null()),
                None => SSL_CTX_set_default_verify_paths(this.context),
            };
            if loaded != 1 || SSL_CTX_ctrl(this.context, SET_MIN_VERSION, TLS_1_2, null_mut()) != 1 {
                return Err(failed("the issuers can't be read"));
            }
            Ok(this)
        }
    }
}

impl Drop for OpenSsl {
    fn drop(&mut self) {
        // SAFETY: released once. Open connections hold their own references.
        unsafe { SSL_CTX_free(self.context) };
    }
}

struct Secure {
    ssl: *mut c_void,
    socket: Socket,
    /// After an error nothing more may be sent, not even a goodbye.
    broken: bool,
}

// SAFETY: an SSL may be moved between threads, just not used by two at once.
unsafe impl Send for Secure {}

impl Secure {
    /// Runs a step until it is done. `Ok(0)` means that the other side closed.
    fn run(&mut self, deadline: Instant, step: impl Fn(*mut c_void) -> c_int) -> Result<usize, Error> {
        loop {
            self.socket.check()?;
            // SAFETY: the error queue belongs to the thread and must be empty before each step.
            unsafe { ERR_clear_error() };
            let result = step(self.ssl);
            if result > 0 {
                return Ok(result as usize);
            }
            // SAFETY: `ssl` is open.
            let error = unsafe { SSL_get_error(self.ssl, result) };
            match error {
                WANT_READ => self.socket.wait(For::Reading, deadline)?,
                WANT_WRITE => self.socket.wait(For::Writing, deadline)?,
                ZERO_RETURN => return Ok(0),
                _ => {
                    self.broken = true;
                    // SAFETY: as above.
                    let verified = unsafe { SSL_get_verify_result(self.ssl) };
                    if verified != 0 {
                        // SAFETY: always gives a constant text.
                        let why = unsafe { CStr::from_ptr(X509_verify_cert_error_string(verified)) };
                        return Err(Kind::Tls(format!("the certificate is not accepted ({})", why.to_string_lossy())).into());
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
        let name = CString::new(host).map_err(|_| Kind::Address("error in the host name"))?;
        // SAFETY: the pointers are valid during the calls. `secure` owns both the SSL and the connection,
        // and releases the SSL first.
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
        // SAFETY: `ssl` is open.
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
        // SAFETY: `out` has room for `room` bytes.
        self.run(deadline, |ssl| unsafe { SSL_read(ssl, to.cast(), room) })
    }

    fn write_all(&mut self, mut data: &[u8], deadline: Instant) -> Result<(), Error> {
        while !data.is_empty() {
            // SAFETY: `data` stays in place and has the same length at every attempt.
            let sent = self.run(deadline, |ssl| unsafe { SSL_write(ssl, data.as_ptr().cast(), size(data.len())) })?;
            if sent == 0 {
                return Err(Kind::Closed.into());
            }
            data = &data[sent..];
        }
        Ok(())
    }

    fn is_idle(&mut self) -> bool {
        // TLS 1.3 may have put tickets in the queue. They show up as WANT_READ, because the read takes care
        // of them itself.
        let mut byte = 0u8;
        let to = &raw mut byte;
        let result = self.run(Instant::now(), |ssl| unsafe { SSL_read(ssl, to.cast(), 1) });
        matches!(result, Err(e) if e.kind == Kind::Timeout) && !self.broken
    }
}

impl Drop for Secure {
    fn drop(&mut self) {
        // SAFETY: released once. SSL_free does not touch the connection, which we own.
        unsafe {
            if !self.ssl.is_null() {
                if !self.broken {
                    ERR_clear_error();
                    SSL_shutdown(self.ssl); // Does not wait for an answer.
                    ERR_clear_error();
                }
                SSL_free(self.ssl);
            }
        }
    }
}
