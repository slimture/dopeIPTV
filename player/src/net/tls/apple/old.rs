//! Reserven: Secure Transport, som är utfasat och stannar vid TLS 1.2. Används
//! bara när Network.framework aldrig kommer i gång. Bara kompilerat, inte provat.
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
/// Stannar när certifikatet har kommit, så att vi kontrollerar det.
const BREAK_ON_SERVER: i32 = 0;

const OK: i32 = 0;
const WOULD_BLOCK: i32 = -9803;
const CLOSED: i32 = -9805;
const CLOSED_ABORT: i32 = -9806;
const CLOSED_NO_NOTIFY: i32 = -9816;
const SERVER_ARRIVED: i32 = -9841;

/// Högst en post åt gången, så att det är känt vad som ligger i kö.
const PART: usize = 16 << 10;

/// Det som systemet får tillbaka i sina anrop.
struct Link {
    socket: Socket,
    /// Vad som hindrade den senaste överföringen.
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
    // SAFETY: `link` är från `connect` och används bara av den som just nu
    // anropar systemet. `out` rymmer `size` bytes.
    let (link, size) = unsafe { (&mut *link.cast_mut().cast::<Link>(), &mut *size) };
    // SAFETY: som ovan.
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
    // SAFETY: som i `receive`.
    let (link, size) = unsafe { (&mut *link.cast_mut().cast::<Link>(), &mut *size) };
    // SAFETY: som i `receive`.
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
    // SAFETY: ger ett nytt objekt eller noll.
    let context = Object::new(unsafe { SSLCreateContext(null(), CLIENT, STREAM) }).ok_or_else(|| failed(OK))?;
    let link = Box::into_raw(Box::new(Link { socket, blocked: For::Reading, error: None }));
    let mut secure = Secure { context, link, broken: false };
    // SAFETY: `link` lever längre än `context`, som bara `secure` använder.
    unsafe {
        let raw = secure.context.0;
        let mut all = vec![
            SSLSetIOFuncs(raw, receive, send), SSLSetConnection(raw, link.cast()),
            SSLSetProtocolVersionMin(raw, TLS_1_2), SSLSetSessionOption(raw, BREAK_ON_SERVER, 1),
        ];
        // En adress skickas inte som namn.
        if host.parse::<IpAddr>().is_err() {
            all.push(SSLSetPeerDomainName(raw, host.as_ptr().cast(), host.len()));
        }
        if let Some(&bad) = all.iter().find(|&&status| status != OK) {
            return Err(failed(bad));
        }
    }
    loop {
        // SAFETY: `context` är öppen.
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
    /// Ägs härifrån, men systemet har också en pekare till den.
    link: *mut Link,
    /// Efter ett fel får inget mer skickas, inte ens ett hej då.
    broken: bool,
}

// SAFETY: får flyttas mellan trådar, bara inte användas av två samtidigt.
unsafe impl Send for Secure {}

impl Secure {
    fn link(&mut self) -> &mut Link {
        // SAFETY: systemet använder den bara under sina anrop, och de görs inte nu.
        unsafe { &mut *self.link }
    }

    fn check(&mut self, host: &str, how: Arc<Trust>, deadline: Instant) -> Result<(), Error> {
        let mut trust = null();
        // SAFETY: `context` är öppen.
        let status = unsafe { SSLCopyPeerTrust(self.context.0, &mut trust) };
        self.broken = true; // Tills det är godkänt.
        let trust = Object::new(trust).ok_or_else(|| failed(status))?;
        let host = host.to_owned();
        let cancel = self.link().socket.cancel().clone();
        cancel.outside(deadline, move || how.check(&trust, &host))?.map_err(Kind::Tls)?;
        self.broken = false;
        Ok(())
    }

    /// Kör ett steg tills det är klart, stängt eller certifikatet har kommit.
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
            // SAFETY: `out` rymmer `room` bytes.
            let status = unsafe { SSLRead(context, to.cast(), room, &mut done) };
            if done > 0 { OK } else { status }
        })?;
        // Många servrar stänger utan att säga hej då. HTTP vet själv om allt kom.
        Ok(done)
    }

    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), Error> {
        for part in data.chunks(PART) {
            // Fick allt inte plats ligger det i kö, och skickas av ett tomt anrop.
            let mut next = (part.as_ptr(), part.len());
            let sent = self.run(deadline, |context| {
                let mut done = 0;
                let (from, size) = std::mem::replace(&mut next, (null_mut::<u8>().cast_const(), 0));
                // SAFETY: `part` gäller under anropet, eller så är det tomt.
                unsafe { SSLWrite(context, from.cast(), size, &mut done) }
            });
            // En halv post går inte att fortsätta på.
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
        // SAFETY: systemet använder inte `link` efter det sista anropet.
        unsafe {
            if !self.broken {
                SSLClose(self.context.0); // Väntar inte på svar.
            }
            drop(Box::from_raw(self.link));
        }
    }
}
