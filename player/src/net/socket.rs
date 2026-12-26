//! En TCP-förbindelse där allt som väntar har en tidsgräns och går att avbryta.
use super::cancel::{Cancel, For};
use super::error::{Error, Kind};
use super::start::start;
use super::wait::{Source, source};
use std::io::{ErrorKind, Read, Write};
use std::net::{IpAddr, SocketAddr, TcpStream, ToSocketAddrs};
use std::time::{Duration, Instant};

/// Finns det fler adresser att prova väntar vi inte längre än så på en.
const PER_ADDRESS: Duration = Duration::from_secs(3);
const MOST_ADDRESSES: usize = 8;

/// Det som HTTP går genom: en vanlig förbindelse eller en krypterad.
pub trait Stream: Send {
    /// Noll betyder att andra sidan har stängt.
    fn read(&mut self, out: &mut [u8], deadline: Instant) -> Result<usize, Error>;
    fn write_all(&mut self, data: &[u8], deadline: Instant) -> Result<(), Error>;
    /// Tyst och öppen, så att en ny fråga kan ställas?
    fn is_idle(&mut self) -> bool;
}

pub struct Socket {
    inner: TcpStream,
    cancel: Cancel,
}

fn io(error: std::io::Error) -> Error {
    Kind::Io(error.kind()).into()
}

/// Namnet slås upp i en egen tråd, för systemet låter ingen avbryta det.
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
    /// Provar datorns adresser en i taget, aldrig två samtidigt.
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

    /// För bibliotek som läser och skriver själva.
    #[cfg(target_os = "linux")]
    pub fn fd(&self) -> std::ffi::c_int {
        std::os::fd::AsRawFd::as_raw_fd(&self.inner)
    }

    /// Det som finns nu, utan att vänta.
    #[cfg(any(target_vendor = "apple", test))]
    pub fn read_now(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        self.inner.read(out)
    }

    /// Skickar det som får plats nu, utan att vänta.
    #[cfg(any(windows, target_vendor = "apple"))]
    pub fn write_now(&mut self, data: &[u8]) -> std::io::Result<usize> {
        self.inner.write(data)
    }

    #[cfg(any(windows, target_vendor = "apple", test))]
    pub fn cancel(&self) -> &Cancel {
        &self.cancel
    }

    /// För den som väntar på flera.
    pub fn source(&self) -> Source<'_> {
        source(&self.inner)
    }

    pub fn peer(&self) -> Option<SocketAddr> {
        self.inner.peer_addr().ok()
    }

    /// Säger ett sista ord om det går direkt, även när allt är avbrutet.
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
        // Säger hej då även om en annan process råkar ha ärvt förbindelsen.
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
        // Något att läsa är antingen ett slut eller ett svar ingen bad om.
        matches!(self.inner.peek(&mut [0]), Err(e) if e.kind() == ErrorKind::WouldBlock)
    }
}
