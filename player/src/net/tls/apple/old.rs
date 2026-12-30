//! The fallback: Secure Transport, which is deprecated and stops at TLS 1.2. Used only when
//! Network.framework never gets going. Only compiled, not tested.
use super::{Trust, failed};
use crate::apple::Object;
use crate::net::cancel::For;
use crate::net::error::{Error, Kind};
use crate::net::socket::{Socket, Stream};
use std::ffi::{c_char, c_void};
use std::io::ErrorKind;
use std::net::IpAddr;
use std::ptr::{null, null_mut};
use std::sync::Arc;
use std::time::Instant;

type Transfer = unsafe extern "C" fn(*const c_void, *mut c_void, *mut usize) -> i32;

#[link(name = "Security", kind = "framework")]
unsafe extern "C" {
    fn SSLCreateContext(allocator: *const c_void, side: i32, kind: i32) -> *const c_void;
    fn SSLSetIOFuncs(context: *const c_void, read: Transfer, write: Transfer) -> i32;
    fn SSLSetConnection(context: *const c_void, connection: *const c_void) -> i32;
    fn SSLSetPeerDomainName(context: *const c_void, name: *const c_char, size: usize) -> i32;
    fn SSLSetProtocolVersionMin(context: *const c_void, version: i32) -> i32;
    fn SSLSetSessionOption(context: *const c_void, option: i32, value: u8) -> i32;
    fn SSLHandshake(context: *const c_void) -> i32;
    fn SSLCopyPeerTrust(context: *const c_void, trust: *mut *const c_void) -> i32;
    fn SSLRead(context: *const c_void, out: *mut c_void, size: usize, done: *mut usize) -> i32;
    fn SSLWrite(context: *const c_void, data: *const c_void, size: usize, done: *mut usize) -> i32;
    fn SSLClose(context: *const c_void) -> i32;
}

const CLIENT: i32 = 1;
const STREAM: i32 = 0;
const TLS_1_2: i32 = 8;
/// Stops when the certificate has arrived, so that we check it.
const BREAK_ON_SERVER: i32 = 0;

const OK: i32 = 0;
const WOULD_BLOCK: i32 = -9803;
const CLOSED: i32 = -9805;
const CLOSED_ABORT: i32 = -9806;
const CLOSED_NO_NOTIFY: i32 = -9816;
const SERVER_ARRIVED: i32 = -9841;

/// At most one record at a time, so that it is known what is queued.
const PART: usize = 16 << 10;

/// What the system gets back in its calls.
struct Link {
    socket: Socket,
    /// What blocked the latest transfer.
    blocked: For,
    error: Option<ErrorKind>,
}

impl Link {
    fn end(&mut self, error: &std::io::Error, blocked: For) -> i32 {
        match error.kind() {
            ErrorKind::WouldBlock => {
                self.blocked = blocked;
                WOULD_BLOCK
            }
            kind => {
                self.error = Some(kind);
                CLOSED_ABORT
            }
        }
    }
}

unsafe extern "C" fn receive(link: *const c_void, out: *mut c_void, size: *mut usize) -> i32 {
    // SAFETY: `link` is from `connect` and is used only by whoever is calling the system right now.
    // `out` has room for `size` bytes.
    let (link, size) = unsafe { (&mut *link.cast_mut().cast::<Link>(), &mut *size) };
    // SAFETY: as above.
    let out = unsafe { std::slice::from_raw_parts_mut(out.cast::<u8>(), *size) };
    *size = 0;
    while *size < out.len() {
        match link.socket.read_now(&mut out[*size..]) {
            Ok(0) => return CLOSED,
            Ok(count) => *size += count,
            Err(e) if e.kind() == ErrorKind::Interrupted => {}
            Err(e) => return link.end(&e, For::Reading),
        }
    }
    OK
}

unsafe extern "C" fn send(link: *const c_void, data: *mut c_void, size: *mut usize) -> i32 {
    // SAFETY: as in `receive`.
    let (link, size) = unsafe { (&mut *link.cast_mut().cast::<Link>(), &mut *size) };
    // SAFETY: as in `receive`.
    let data = unsafe { std::slice::from_raw_parts(data.cast::<u8>(), *size) };
    *size = 0;
    while *size < data.len() {
        match link.socket.write_now(&data[*size..]) {
            Ok(count) => *size += count,
            Err(e) if e.kind() == ErrorKind::Interrupted => {}
            Err(e) => return link.end(&e, For::Writing),
        }
    }
    OK
}

pub fn connect(trust: &Arc<Trust>, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error> {
    // SAFETY: gives a new object or null.
    let context = Object::new(unsafe { SSLCreateContext(null(), CLIENT, STREAM) }).ok_or_else(|| failed(OK))?;
    let link = Box::into_raw(Box::new(Link { socket, blocked: For::Reading, error: None }));
    let mut secure = Secure { context, link, broken: false };
    // SAFETY: `link` lives longer than `context`, which only `secure` uses.
    unsafe {
        let raw = secure.context.0;
        let mut all = vec![
            SSLSetIOFuncs(raw, receive, send), SSLSetConnection(raw, link.cast()),
            SSLSetProtocolVersionMin(raw, TLS_1_2), SSLSetSessionOption(raw, BREAK_ON_SERVER, 1),
        ];
        // An address is not sent as a name.
        if host.parse::<IpAddr>().is_err() {
            all.push(SSLSetPeerDomainName(raw, host.as_ptr().cast(), host.len()));
        }
        if let Some(&bad) = all.iter().find(|&&status| status != OK) {
            return Err(failed(bad));
        }
    }
    loop {
        // SAFETY: `context` is open.
        match secure.run(deadline, |context| unsafe { SSLHandshake(context) })? {
            OK => return Ok(Box::new(secure)),
            SERVER_ARRIVED if trust.verify => secure.check(host, trust.clone(), deadline)?,
            SERVER_ARRIVED => {}
            _ => return Err(Kind::Closed.into()),
        }
    }
}

struct Secure {
    context: Object,
    /// Owned from here, but the system also has a pointer to it.
    link: *mut Link,
    /// After an error nothing more may be sent, not even a goodbye.
    broken: bool,
}

// SAFETY: may be moved between threads, just not used by two at once.
unsafe impl Send for Secure {}

impl Secure {
    fn link(&mut self) -> &mut Link {
        // SAFETY: the system uses it only during its calls, and none are being made now.
        unsafe { &mut *self.link }
    }

    fn check(&mut self, host: &str, how: Arc<Trust>, deadline: Instant) -> Result<(), Error> {
        let mut trust = null();
        // SAFETY: `context` is open.
        let status = unsafe { SSLCopyPeerTrust(self.context.0, &mut trust) };
        self.broken = true; // Until it is approved.
        let trust = Object::new(trust).ok_or_else(|| failed(status))?;
        let host = host.to_owned();
        let cancel = self.link().socket.cancel().clone();
        cancel.outside(deadline, move || how.check(&trust, &host))?.map_err(Kind::Tls)?;
        self.broken = false;
        Ok(())
    }

    /// Runs a step until it is done, closed or the certificate has arrived.
    fn run(&mut self, deadline: Instant, mut step: impl FnMut(*const c_void) -> i32) -> Result<i32, Error> {
        loop {
            self.link().socket.check()?;
            match step(self.context.0) {
                WOULD_BLOCK => {
                    let link = self.link();
                    link.socket.wait(link.blocked, deadline)?;
                }
                status @ (OK | SERVER_ARRIVED | CLOSED | CLOSED_NO_NOTIFY) => return Ok(status),
                status => {
                    self.broken = true;
                    return Err(self.link().error.take().map_or_else(|| failed(status), |kind| Kind::Io(kind).into()));
                }
            }
        }
    }
}

impl Stream for Secure {
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        if out.is_empty() {
            return Ok(0);
        }
        let (to, room, mut done) = (out.as_mut_ptr(), out.len(), 0);
        self.run(deadline, |context| {
            // SAFETY: `out` has room for `room` bytes.
            let status = unsafe { SSLRead(context, to.cast(), room, &mut done) };
            if done > 0 { OK } else { status }
        })?;
        // Many servers close without saying goodbye. HTTP itself knows whether everything arrived.
        Ok(done)
    }

    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), Error> {
        for part in data.chunks(PART) {
            // If not everything fit it is queued, and is sent by an empty call.
            let mut next = (part.as_ptr(), part.len());
            let sent = self.run(deadline, |context| {
                let mut done = 0;
                let (from, size) = std::mem::replace(&mut next, (null_mut::<u8>().cast_const(), 0));
                // SAFETY: `part` is valid during the call, or else it is empty.
                unsafe { SSLWrite(context, from.cast(), size, &mut done) }
            });
            // Half a record cannot be continued from.
            self.broken |= sent != Ok(OK);
            if sent? != OK {
                return Err(Kind::Closed.into());
            }
        }
        Ok(())
    }

    fn is_idle(&mut self) -> bool {
        matches!(self.read(&mut [0], Instant::now()), Err(e) if e.kind == Kind::Timeout) && !self.broken
    }
}

impl Drop for Secure {
    fn drop(&mut self) {
        // SAFETY: the system does not use `link` after the last call.
        unsafe {
            if !self.broken {
                SSLClose(self.context.0); // Does not wait for an answer.
            }
            drop(Box::from_raw(self.link));
        }
    }
}
