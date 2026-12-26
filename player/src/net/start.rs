//! Börjar koppla upp utan att vänta, vilket standardbiblioteket inte kan.
use std::ffi::{c_int, c_void};
use std::io::{Error, ErrorKind};
use std::net::{SocketAddr, TcpStream};

const INET: u16 = 2;
const STREAM: c_int = 1;

#[repr(C)]
struct V4 {
    head: u16,
    port: [u8; 2],
    address: [u8; 4],
    zero: [u8; 8],
}

#[repr(C)]
struct V6 {
    head: u16,
    port: [u8; 2],
    flow: u32,
    address: [u8; 16],
    scope: u32,
}

/// Linux och Android.
#[cfg(any(target_os = "linux", target_os = "android"))]
mod system {
    use super::{Error, STREAM, TcpStream, c_int, c_void};
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

    unsafe extern "C" {
        fn socket(family: c_int, kind: c_int, protocol: c_int) -> c_int;
        fn connect(fd: c_int, address: *const c_void, length: u32) -> c_int;
    }

    pub const INET6: u16 = 10;
    pub const IN_PROGRESS: c_int = 115;
    const NONBLOCK: c_int = 0o4000;
    const CLOEXEC: c_int = 0o2_000_000;

    pub const fn head(family: u16, _: usize) -> u16 {
        family
    }

    pub fn open(family: u16) -> std::io::Result<TcpStream> {
        // SAFETY: skapar en ny fd, som ägs av `TcpStream` direkt efteråt.
        unsafe {
            let fd = socket(family.into(), STREAM | NONBLOCK | CLOEXEC, 0);
            if fd < 0 { Err(Error::last_os_error()) } else { Ok(TcpStream::from(OwnedFd::from_raw_fd(fd))) }
        }
    }

    /// # Safety
    /// `address` är en giltig adress som är `length` lång.
    pub unsafe fn begin(stream: &TcpStream, address: *const c_void, length: usize) -> std::io::Result<()> {
        // SAFETY: enligt ovan.
        if unsafe { connect(stream.as_raw_fd(), address, length as u32) } < 0 { Err(Error::last_os_error()) } else { Ok(()) }
    }
}

/// macOS, iOS och tvOS. Bara kompilerat, inte provat.
#[cfg(target_vendor = "apple")]
mod system {
    use super::{Error, STREAM, TcpStream, c_int, c_void};
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

    unsafe extern "C" {
        fn socket(family: c_int, kind: c_int, protocol: c_int) -> c_int;
        fn connect(fd: c_int, address: *const c_void, length: u32) -> c_int;
        fn fcntl(fd: c_int, what: c_int, ...) -> c_int;
        fn setsockopt(fd: c_int, level: c_int, name: c_int, value: *const c_int, length: u32) -> c_int;
    }

    pub const INET6: u16 = 30;
    pub const IN_PROGRESS: c_int = 36;
    const SET_FD: c_int = 2;
    const CLOEXEC: c_int = 1;
    const SOCKET: c_int = 0xffff;
    /// Utan den fälls hela programmet när andra sidan har stängt.
    const NO_SIGPIPE: c_int = 0x1022;

    /// Här är första byten längden och nästa familjen.
    pub const fn head(family: u16, length: usize) -> u16 {
        u16::from_ne_bytes([length as u8, family as u8])
    }

    pub fn open(family: u16) -> std::io::Result<TcpStream> {
        // SAFETY: skapar en ny fd, som ägs av `TcpStream` direkt efteråt.
        unsafe {
            let fd = socket(family.into(), STREAM, 0);
            if fd < 0 {
                return Err(Error::last_os_error());
            }
            let stream = TcpStream::from(OwnedFd::from_raw_fd(fd));
            fcntl(fd, SET_FD, CLOEXEC);
            if setsockopt(fd, SOCKET, NO_SIGPIPE, &1, 4) < 0 {
                return Err(Error::last_os_error());
            }
            stream.set_nonblocking(true)?;
            Ok(stream)
        }
    }

    /// # Safety
    /// `address` är en giltig adress som är `length` lång.
    pub unsafe fn begin(stream: &TcpStream, address: *const c_void, length: usize) -> std::io::Result<()> {
        // SAFETY: enligt ovan.
        if unsafe { connect(stream.as_raw_fd(), address, length as u32) } < 0 { Err(Error::last_os_error()) } else { Ok(()) }
    }
}

#[cfg(windows)]
mod system {
    use super::{Error, STREAM, TcpStream, c_int, c_void};
    use std::os::windows::io::{AsRawSocket, FromRawSocket, OwnedSocket};
    use std::sync::Once;

    #[link(name = "ws2_32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn WSAStartup(version: u16, data: *mut c_void) -> c_int;
        fn WSASocketW(family: c_int, kind: c_int, protocol: c_int, info: *const c_void, group: u32, flags: u32) -> usize;
        fn connect(socket: usize, address: *const c_void, length: c_int) -> c_int;
        fn WSAGetLastError() -> c_int;
    }

    pub const INET6: u16 = 23;
    /// WSAEWOULDBLOCK, som Windows säger när det är på väg.
    pub const IN_PROGRESS: c_int = 10035;
    const TCP: c_int = 6;
    const OVERLAPPED: u32 = 1;
    const NO_INHERIT: u32 = 0x80;

    pub const fn head(family: u16, _: usize) -> u16 {
        family
    }

    fn last() -> Error {
        // SAFETY: läser bara trådens senaste fel.
        Error::from_raw_os_error(unsafe { WSAGetLastError() })
    }

    pub fn open(family: u16) -> std::io::Result<TcpStream> {
        static STARTED: Once = Once::new();
        // Får göras flera gånger, så det krockar inte med standardbiblioteket.
        // SAFETY: WSADATA är cirka 400 bytes.
        STARTED.call_once(|| unsafe {
            WSAStartup(0x202, [0u64; 64].as_mut_ptr().cast());
        });
        // SAFETY: skapar en ny förbindelse, som ägs av `TcpStream` direkt efteråt.
        let stream = unsafe {
            let socket = WSASocketW(family.into(), STREAM, TCP, std::ptr::null(), 0, OVERLAPPED | NO_INHERIT);
            if socket == usize::MAX {
                return Err(last());
            }
            TcpStream::from(OwnedSocket::from_raw_socket(socket as _))
        };
        stream.set_nonblocking(true)?;
        Ok(stream)
    }

    /// # Safety
    /// `address` är en giltig adress som är `length` lång.
    pub unsafe fn begin(stream: &TcpStream, address: *const c_void, length: usize) -> std::io::Result<()> {
        // SAFETY: enligt ovan.
        if unsafe { connect(stream.as_raw_socket() as usize, address, length as c_int) } != 0 { Err(last()) } else { Ok(()) }
    }
}

/// När den är redo att skriva till är det klart, eller misslyckat.
pub fn start(address: SocketAddr) -> std::io::Result<TcpStream> {
    use system::{INET6, begin, head, open};
    let port = address.port().to_be_bytes();
    let (stream, result) = match address {
        SocketAddr::V4(a) => {
            let stream = open(INET)?;
            let raw = V4 { head: head(INET, size_of::<V4>()), port, address: a.ip().octets(), zero: [0; 8] };
            // SAFETY: V4 är uppbyggd som sockaddr_in och gäller under anropet.
            let result = unsafe { begin(&stream, (&raw const raw).cast(), size_of::<V4>()) };
            (stream, result)
        }
        SocketAddr::V6(a) => {
            let stream = open(INET6)?;
            let raw = V6 { head: head(INET6, size_of::<V6>()), port, flow: 0, address: a.ip().octets(), scope: a.scope_id() };
            // SAFETY: V6 är uppbyggd som sockaddr_in6 och gäller under anropet.
            let result = unsafe { begin(&stream, (&raw const raw).cast(), size_of::<V6>()) };
            (stream, result)
        }
    };
    match result {
        Err(error) if error.raw_os_error() != Some(system::IN_PROGRESS) && error.kind() != ErrorKind::Interrupted => Err(error),
        _ => Ok(stream),
    }
}
