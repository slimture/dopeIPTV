//! Väntan med händelser, som är det enda i Windows som kan vänta på både en
//! förbindelse och något annat.
use super::{For, Other};
use std::ffi::{c_int, c_long, c_void};
use std::io::Error;
use std::os::windows::io::{AsRawHandle, AsRawSocket, AsSocket, BorrowedSocket, FromRawHandle, OwnedHandle};
use std::ptr::{null, null_mut};
use std::time::Duration;

#[link(name = "kernel32", kind = "raw-dylib")]
unsafe extern "system" {
    fn CreateEventW(security: *const c_void, manual: c_int, set: c_int, name: *const u16) -> *mut c_void;
    fn SetEvent(event: *mut c_void) -> c_int;
    fn WaitForMultipleObjects(count: u32, handles: *const *mut c_void, all: c_int, ms: u32) -> u32;
}

#[link(name = "ws2_32", kind = "raw-dylib")]
unsafe extern "system" {
    fn WSAEventSelect(socket: usize, event: *mut c_void, what: c_long) -> c_int;
    fn select(count: c_int, read: *mut Set, write: *mut Set, failed: *mut Set, time: *const Time) -> c_int;
    fn WSAGetLastError() -> c_int;
}

/// En `fd_set` med plats för en.
#[repr(C)]
struct Set {
    count: u32,
    socket: usize,
}

#[repr(C)]
struct Time {
    seconds: c_long,
    micros: c_long,
}

const READ: c_long = 1;
const WRITE: c_long = 2;
const CONNECT: c_long = 16;
const CLOSE: c_long = 32;
const FAILED: u32 = u32::MAX;
/// Händelserna sägs bara till en gång, så vi ser efter själva ibland också.
const LONGEST: u128 = 100;

pub type Source<'a> = BorrowedSocket<'a>;

pub fn source(of: &impl AsSocket) -> Source<'_> {
    of.as_socket()
}

pub struct Signal(OwnedHandle);

fn event(manual: bool) -> std::io::Result<OwnedHandle> {
    // SAFETY: en ny händelse, som ägs härifrån.
    unsafe {
        let handle = CreateEventW(null(), manual.into(), 0, null());
        if handle.is_null() { Err(Error::last_os_error()) } else { Ok(OwnedHandle::from_raw_handle(handle)) }
    }
}

impl Signal {
    /// Går aldrig tillbaka: den som väntar efteråt väcks också.
    pub fn new() -> std::io::Result<Self> {
        event(true).map(Self)
    }

    pub fn set(&self) {
        // SAFETY: händelsen är öppen.
        unsafe { SetEvent(self.0.as_raw_handle()) };
    }
}

/// Är förbindelsen redo just nu?
fn ready(socket: usize, what: For) -> std::io::Result<bool> {
    let set = || Set { count: 1, socket };
    let (mut one, mut failed, now) = (set(), set(), Time { seconds: 0, micros: 0 });
    // En uppkoppling som inte gick syns bara bland de misslyckade.
    // SAFETY: pekarna gäller under anropet, och varje lista rymmer den enda.
    let count = unsafe {
        match what {
            For::Reading => select(0, &mut one, null_mut(), null_mut(), &now),
            For::Writing => select(0, null_mut(), &mut one, &mut failed, &now),
        }
    };
    // SAFETY: läser bara trådens senaste fel.
    if count < 0 { Err(Error::from_raw_os_error(unsafe { WSAGetLastError() })) } else { Ok(count > 0) }
}

/// Släpper händelsen, så att inget når den när den är stängd.
struct Selected(usize);

impl Drop for Selected {
    fn drop(&mut self) {
        // SAFETY: förbindelsen är lånad så länge och alltså öppen.
        unsafe { WSAEventSelect(self.0, null_mut(), 0) };
    }
}

fn any_ready(sockets: &[Selected], what: For) -> std::io::Result<bool> {
    for socket in sockets {
        if ready(socket.0, what)? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Väntar på `other` eller `stop`. Sant om det var `other`. Kan också komma
/// tillbaka utan att något har hänt.
pub fn wait(stop: &Signal, other: Option<Other>, left: Option<Duration>) -> std::io::Result<bool> {
    // Uppåt, annars snurrar vi den sista millisekunden.
    let mut ms = left.map_or(u128::MAX, |left| left.as_micros().div_ceil(1000));
    let mut handles = [stop.0.as_raw_handle(), null_mut()];
    let own;
    let mut selected = Vec::new();
    let mut ready_for = None;
    let count = match other {
        None => 1,
        Some(Other::Signal(signal)) => {
            handles[1] = signal.0.as_raw_handle();
            2
        }
        Some(Other::Sockets(sockets, what)) => {
            own = event(false)?;
            handles[1] = own.as_raw_handle();
            let events = if what == For::Reading { READ | CLOSE } else { WRITE | CONNECT };
            for socket in sockets {
                let socket = socket.as_raw_socket() as usize;
                // SAFETY: båda är öppna, och `Selected` skiljer dem åt igen.
                if unsafe { WSAEventSelect(socket, handles[1], events) } != 0 {
                    // SAFETY: som ovan.
                    return Err(Error::from_raw_os_error(unsafe { WSAGetLastError() }));
                }
                selected.push(Selected(socket));
            }
            // Efteråt, så att inget kan hända däremellan utan att synas.
            if any_ready(&selected, what)? {
                return Ok(true);
            }
            ready_for = Some(what);
            ms = ms.min(LONGEST);
            2
        }
    };
    // SAFETY: händelserna är öppna under hela väntan.
    let result = unsafe { WaitForMultipleObjects(count, handles.as_ptr(), 0, ms.min(1 << 30) as u32) };
    match (result, ready_for) {
        (FAILED, _) => Err(Error::last_os_error()),
        (_, Some(what)) => any_ready(&selected, what),
        (result, None) => Ok(result == 1),
    }
}
