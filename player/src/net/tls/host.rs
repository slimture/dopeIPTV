//! Säkra förbindelser som värdprogrammet sköter, genom `dope_set_tls`. För
//! Android, där systemets kryptering bara går att nå från Java. Vi sköter
//! nätet, tidsgränserna och avbrotten.
use super::Tls;
use crate::net::error::{Error, Kind};
use crate::net::socket::{Socket, Stream};
use std::ffi::{CString, c_char, c_void};
use std::ops::Range;
use std::ptr::null;
use std::time::Instant;

type Step = unsafe extern "C" fn(*mut c_void, *const u8, usize, *mut usize, *mut u8, usize, *mut usize) -> i32;

/// Som `dope_tls` i `include/dopeplayer.h`, där allt beskrivs.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Functions {
    user: *mut c_void,
    open: Option<unsafe extern "C" fn(*mut c_void, *const c_char, i32, *const c_char) -> *mut c_void>,
    wrap: Option<Step>,
    unwrap: Option<Step>,
    error: Option<unsafe extern "C" fn(*mut c_void, *mut c_char, usize) -> usize>,
    close: Option<unsafe extern "C" fn(*mut c_void)>,
}

// SAFETY: värden lovar att de går att anropa från vilken tråd som helst.
unsafe impl Send for Functions {}
unsafe impl Sync for Functions {}

impl Functions {
    pub fn complete(&self) -> bool {
        self.open.is_some() && self.wrap.is_some() && self.unwrap.is_some() && self.error.is_some() && self.close.is_some()
    }
}

const READY: i32 = 0;
const WANTS_READ: i32 = 1;
const WANTS_WRITE: i32 = 2;
const CLOSED: i32 = 3;

/// Lovat i huvudfilen: rymmer alltid en hel post.
const ROOM: usize = 64 << 10;

pub struct Host {
    pub functions: Functions,
    pub verify: bool,
    /// Tomt för systemets.
    pub authorities: String,
}

impl Tls for Host {
    fn connect(&self, socket: Socket, host: &str, deadline: Instant) -> Result<Box<dyn Stream>, Error> {
        let name = CString::new(host).map_err(|_| Kind::Address("fel i datorns namn"))?;
        let file = CString::new(self.authorities.as_str()).map_err(|_| Kind::Tls("fel filnamn".into()))?;
        let file = if self.authorities.is_empty() { null() } else { file.as_ptr() };
        let open = self.functions.open.ok_or(Kind::Unsupported("kryptering"))?;
        // SAFETY: enligt löftena i huvudfilen.
        let session = unsafe { open(self.functions.user, name.as_ptr(), self.verify.into(), file) };
        if session.is_null() {
            return Err(Kind::Tls("programmets kryptering startar inte".into()).into());
        }
        let mut secure = Secure {
            functions: self.functions, session, socket, raw: vec![0; ROOM], waiting: 0..0, plain: vec![0; ROOM], ready: 0..0,
            message: vec![0; ROOM], closed: false,
        };
        secure.handshake(WANTS_WRITE, deadline)?;
        Ok(Box::new(secure))
    }
}

struct Secure {
    functions: Functions,
    session: *mut c_void,
    socket: Socket,
    /// Det som har kommit men inte är upplåst.
    raw: Vec<u8>,
    waiting: Range<usize>,
    /// Det som är upplåst men inte läst.
    plain: Vec<u8>,
    ready: Range<usize>,
    message: Vec<u8>,
    closed: bool,
}

// SAFETY: används av en tråd i taget, och värden lovar att det räcker.
unsafe impl Send for Secure {}

impl Secure {
    fn failed(&self) -> Error {
        let mut text = vec![0u8; 300];
        // SAFETY: bufferten är så lång som det sägs.
        let length = self.functions.error.map_or(0, |error| unsafe { error(self.session, text.as_mut_ptr().cast(), text.len()) });
        text.truncate(length.min(299));
        text.truncate(text.iter().position(|&b| b == 0).unwrap_or(text.len()));
        Kind::Tls(String::from_utf8_lossy(&text).into_owned()).into()
    }

    /// Låser in `data`, som kan vara tomt, och skickar det. Ger vad förbindelsen
    /// vill nu och hur mycket som togs.
    fn wrap(&mut self, data: &[u8], deadline: Instant) -> Result<(i32, usize), Error> {
        let (mut taken, mut made) = (0, 0);
        let wrap = self.functions.wrap.ok_or(Kind::Closed)?;
        // SAFETY: båda pekarna gäller så långt som det sägs.
        let status = unsafe {
            wrap(self.session, data.as_ptr(), data.len(), &mut taken, self.message.as_mut_ptr(), self.message.len(), &mut made)
        };
        let sent = self.socket.write_all(&self.message[..made.min(ROOM)], deadline);
        if status < 0 {
            return Err(self.failed());
        }
        sent?;
        Ok((status, taken.min(data.len())))
    }

    /// Låser upp det som har kommit. Ger vad förbindelsen vill nu, och om något
    /// alls hände.
    fn unwrap(&mut self) -> Result<(i32, bool), Error> {
        let (mut taken, mut made) = (0, 0);
        let unwrap = self.functions.unwrap.ok_or(Kind::Closed)?;
        let raw = &self.raw[self.waiting.clone()];
        // SAFETY: båda pekarna gäller så långt som det sägs.
        let status = unsafe { unwrap(self.session, raw.as_ptr(), raw.len(), &mut taken, self.plain.as_mut_ptr(), ROOM, &mut made) };
        if status < 0 {
            return Err(self.failed());
        }
        self.waiting.start += taken.min(raw.len());
        self.ready = 0..made.min(ROOM);
        Ok((status, taken > 0 || made > 0))
    }

    /// Falskt när andra sidan har stängt.
    fn fetch(&mut self, deadline: Instant) -> Result<bool, Error> {
        self.raw.copy_within(self.waiting.clone(), 0);
        self.waiting = 0..self.waiting.len();
        if self.waiting.end == self.raw.len() {
            return Err(Kind::TooLarge("krypterad post").into());
        }
        let count = self.socket.read(&mut self.raw[self.waiting.end..], deadline)?;
        self.waiting.end += count;
        Ok(count > 0)
    }

    fn handshake(&mut self, mut wants: i32, deadline: Instant) -> Result<(), Error> {
        while wants != READY {
            self.socket.check()?;
            match wants {
                WANTS_WRITE => wants = self.wrap(&[], deadline)?.0,
                WANTS_READ => {
                    let (next, moved) = if self.waiting.is_empty() { (WANTS_READ, false) } else { self.unwrap()? };
                    if next == WANTS_READ && !moved && !self.fetch(deadline)? {
                        return Err(Kind::Closed.into());
                    }
                    wants = next;
                }
                _ => return Err(Kind::Closed.into()),
            }
        }
        Ok(())
    }

    /// Ser till att det finns något upplåst. Falskt när andra sidan har stängt.
    fn fill(&mut self, deadline: Instant) -> Result<bool, Error> {
        while self.ready.is_empty() {
            self.socket.check()?;
            if self.closed {
                return Ok(false);
            }
            let (wants, moved) = if self.waiting.is_empty() { (WANTS_READ, false) } else { self.unwrap()? };
            match wants {
                CLOSED => self.closed = true,
                WANTS_WRITE if self.ready.is_empty() => self.handshake(WANTS_WRITE, deadline)?,
                // Många servrar stänger utan att säga hej då. HTTP vet själv om allt kom.
                _ if !moved => self.closed = !self.fetch(deadline)?,
                _ => {}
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
        let count = out.len().min(self.ready.len());
        out[..count].copy_from_slice(&self.plain[self.ready.start..][..count]);
        self.ready.start += count;
        Ok(count)
    }

    fn write_all(&mut self, mut data: &[u8], deadline: Instant) -> Result<(), Error> {
        while !data.is_empty() {
            self.socket.check()?;
            let (_, taken) = self.wrap(data, deadline)?;
            if taken == 0 {
                return Err(Kind::Closed.into());
            }
            data = &data[taken..];
        }
        Ok(())
    }

    fn is_idle(&mut self) -> bool {
        matches!(self.fill(Instant::now()), Err(e) if e.kind == Kind::Timeout) && self.waiting.is_empty()
    }
}

impl Drop for Secure {
    fn drop(&mut self) {
        if let Some(close) = self.functions.close {
            // SAFETY: släpps en gång.
            unsafe { close(self.session) };
        }
    }
}
