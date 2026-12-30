//! A TCP connection where everything that waits has a deadline and can be cancelled.
use super::cancel::{Cancel, For};
use super::error::{Error, Kind};
use super::start::start;
use super::wait::{Source, source};
use std::io::{ErrorKind, Read, Write};
use std::net::{IpAddr, SocketAddr, TcpStream, ToSocketAddrs};
use std::time::{Duration, Instant};

/// If there are more addresses to try, we wait no longer than this for one.
const PER_ADDRESS: Duration = Duration::from_secs(3);
const MOST_ADDRESSES: usize = 8;

/// What HTTP goes through: an ordinary connection or an encrypted one.
pub trait Stream: Send {
    /// Zero means that the other side has closed.
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error>;
    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), Error>;
    /// Silent and open, so that a new request can be made?
    fn is_idle(&mut self) -> bool;
}

pub struct Socket {
    inner: TcpStream,
    cancel: Cancel,
}

fn io(error: std::io::Error) -> Error {
    Kind::Io(error.kind()).into()
}

/// The name is looked up in a thread of its own, because the system lets nobody cancel it.
pub(super) fn resolve(host: &str, port: u16, cancel: &Cancel, deadline: Instant) -> Result<Vec<SocketAddr>, Error> {
    if let Ok(ip) = host.parse::<IpAddr>() {
        return Ok(vec![SocketAddr::new(ip, port)]);
    }
    let host = host.to_owned();
    let find = move || (host.as_str(), port).to_socket_addrs().map(|a| a.take(MOST_ADDRESSES).collect::<Vec<_>>());
    match cancel.outside(deadline, find) {
        Ok(Ok(found)) if !found.is_empty() => Ok(found),
        Err(error) if error.kind != Kind::Closed => Err(error),
        _ => Err(Kind::Resolve.into()),
    }
}

impl Socket {
    /// Tries the addresses of the host one at a time, never two at once.
    pub fn connect(host: &str, port: u16, cancel: &Cancel, deadline: Instant) -> Result<Self, Error> {
        let addresses = resolve(host, port, cancel, deadline)?;
        let mut result = Err(Kind::Resolve.into());
        for (at, address) in addresses.iter().enumerate() {
            let soon = Instant::now() + PER_ADDRESS;
            let limit = if at + 1 < addresses.len() { deadline.min(soon) } else { deadline };
            result = Self::connect_to(*address, cancel, limit);
            match &result {
                Err(error) if !error.is_cancelled() => {}
                _ => break,
            }
        }
        result
    }

    fn connect_to(address: SocketAddr, cancel: &Cancel, deadline: Instant) -> Result<Self, Error> {
        cancel.check()?;
        let inner = start(address).map_err(io)?;
        if !cancel.wait(source(&inner), For::Writing, Some(deadline))? {
            return Err(Kind::Timeout.into());
        }
        if let Some(error) = inner.take_error().map_err(io)? {
            return Err(io(error));
        }
        let _ = inner.set_nodelay(true);
        Ok(Self { inner, cancel: cancel.clone() })
    }

    /// For libraries that read and write themselves.
    #[cfg(target_os = "linux")]
    pub fn fd(&self) -> std::ffi::c_int {
        std::os::fd::AsRawFd::as_raw_fd(&self.inner)
    }

    /// What is there now, without waiting.
    #[cfg(any(target_vendor = "apple", test))]
    pub fn read_now(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        self.inner.read(out)
    }

    /// Sends what fits now, without waiting.
    #[cfg(any(windows, target_vendor = "apple"))]
    pub fn write_now(&mut self, data: &[u8]) -> std::io::Result<usize> {
        self.inner.write(data)
    }

    #[cfg(any(windows, target_vendor = "apple", test))]
    pub fn cancel(&self) -> &Cancel {
        &self.cancel
    }

    /// For a caller that waits for several.
    pub fn source(&self) -> Source<'_> {
        source(&self.inner)
    }

    pub fn peer(&self) -> Option<SocketAddr> {
        self.inner.peer_addr().ok()
    }

    /// Says a last word if it can be done at once, even when everything is cancelled.
    pub fn farewell(&mut self, data: &[u8]) {
        let _ = self.inner.write(data);
    }

    pub fn check(&self) -> Result<(), Error> {
        self.cancel.check()
    }

    pub fn wait(&self, what: For, deadline: Instant) -> Result<(), Error> {
        match self.cancel.wait(source(&self.inner), what, Some(deadline))? {
            true => Ok(()),
            false => Err(Kind::Timeout.into()),
        }
    }
}

impl Drop for Socket {
    fn drop(&mut self) {
        // Says goodbye even if another process happens to have inherited the connection.
        let _ = self.inner.shutdown(std::net::Shutdown::Both);
    }
}

impl Stream for Socket {
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error> {
        loop {
            self.check()?;
            match self.inner.read(out) {
                Ok(count) => return Ok(count),
                Err(e) if e.kind() == ErrorKind::WouldBlock => self.wait(For::Reading, deadline)?,
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(e) => return Err(io(e)),
            }
        }
    }

    fn write_all(&mut self, mut data: &[u8], deadline: Instant) -> Result<(), Error> {
        while !data.is_empty() {
            self.check()?;
            match self.inner.write(data) {
                Ok(count) => data = &data[count..],
                Err(e) if e.kind() == ErrorKind::WouldBlock => self.wait(For::Writing, deadline)?,
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(e) => return Err(io(e)),
            }
        }
        Ok(())
    }

    fn is_idle(&mut self) -> bool {
        // Something to read is either an end or an answer nobody asked for.
        matches!(self.inner.peek(&mut [0]), Err(e) if e.kind() == ErrorKind::WouldBlock)
    }
}
