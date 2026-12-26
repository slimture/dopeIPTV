//! UDP: kanaler som sänds till en grupp (multicast) eller rakt till oss, med
//! MPEG-TS direkt eller i RTP (RFC 2250).
use super::cancel::Cancel;
use super::error::{Error, Kind};
use super::rtp::{Order, Packet};
use super::url::Url;
use super::wait::source;
use super::{Chunk, http::Client};
use std::io::ErrorKind;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, UdpSocket};
use std::time::{Duration, Instant};

/// Större paket finns inte.
const LARGEST: usize = 65_536;
/// Så mycket samlar systemet medan vi gör annat, om det får.
const ROOM: i32 = 4 << 20;

/// `None` när inget har kommit.
pub fn receive(socket: &UdpSocket, out: &mut Vec<u8>) -> Result<Option<SocketAddr>, Error> {
    out.resize(LARGEST, 0);
    let result = socket.recv_from(out);
    out.truncate(result.as_ref().map_or(0, |r| r.0));
    match result {
        Ok((_, from)) => Ok(Some(from)),
        // Ett tidigare paket från oss kom inte fram: det spelar ingen roll.
        Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::Interrupted | ErrorKind::ConnectionRefused | ErrorKind::ConnectionReset) => Ok(None),
        Err(e) => Err(Kind::Io(e.kind()).into()),
    }
}

/// En plats för paket. Port noll är vilken som helst.
pub fn bind(address: SocketAddr) -> Result<UdpSocket, Error> {
    let io = |e: std::io::Error| Error::from(Kind::Io(e.kind()));
    let socket = UdpSocket::bind(address).map_err(io)?;
    socket.set_nonblocking(true).map_err(io)?;
    roomy(&socket);
    Ok(socket)
}

/// Startar programmet något annat just när vi släpper en port har det nya kvar den ett
/// ögonblick. Så länge väntar vi, för den som byter tillbaka till samma kanal.
const BUSY: Duration = Duration::from_secs(1);
const NAP: Duration = Duration::from_millis(10);

/// Som `bind`, men väntar en stund på en port som är upptagen.
fn free(cancel: &Cancel, address: SocketAddr) -> Result<UdpSocket, Error> {
    let begun = Instant::now();
    loop {
        match bind(address) {
            Err(e) if e.kind == Kind::Io(ErrorKind::AddrInUse) && begun.elapsed() < BUSY => cancel.sleep(NAP)?,
            result => return result,
        }
    }
}

/// Går det inte får det vara.
#[cfg(unix)]
fn roomy(socket: &UdpSocket) {
    use std::ffi::c_int;
    unsafe extern "C" {
        fn setsockopt(fd: c_int, level: c_int, name: c_int, value: *const c_int, length: u32) -> c_int;
    }
    // Apple har andra nummer.
    const APPLE: bool = cfg!(target_vendor = "apple");
    const SOCKET: c_int = if APPLE { 0xffff } else { 1 };
    const RECEIVE_BUFFER: c_int = if APPLE { 0x1002 } else { 8 };
    let room = ROOM;
    // SAFETY: en öppen fd och ett tal som gäller under anropet.
    unsafe { setsockopt(std::os::fd::AsRawFd::as_raw_fd(socket), SOCKET, RECEIVE_BUFFER, &room, 4) };
}

/// Som ovan.
#[cfg(windows)]
fn roomy(socket: &UdpSocket) {
    use std::ffi::{c_int, c_void};
    use std::os::windows::io::AsRawSocket;
    #[link(name = "ws2_32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn setsockopt(socket: usize, level: c_int, name: c_int, value: *const c_void, length: c_int) -> c_int;
    }
    const SOCKET: c_int = 0xffff;
    const RECEIVE_BUFFER: c_int = 0x1002;
    let room = ROOM;
    // SAFETY: öppen, och ett tal som gäller under anropet.
    unsafe { setsockopt(socket.as_raw_socket() as usize, SOCKET, RECEIVE_BUFFER, (&raw const room).cast(), 4) };
}

/// En kanal på en adress som `udp://@239.0.0.1:1234`.
pub struct Channel {
    group: IpAddr,
    port: u16,
    /// Bara paket härifrån gäller, när adressen säger det.
    from: Option<IpAddr>,
    rtp: bool,
    socket: Option<UdpSocket>,
    order: Order,
    packet: Vec<u8>,
    /// Det som är mottaget men inte lämnat vidare.
    ready: Vec<u8>,
    at: usize,
    begun: bool,
    /// När det senaste som gick att använda kom, och om vi har sagt att det är tyst.
    since: Instant,
    quiet: bool,
}

impl Channel {
    pub fn new(address: &str) -> Result<Self, Error> {
        let bad = |why| Error::from(Kind::Address(why));
        let (scheme, rest) = address.trim().split_once("://").ok_or(bad("protokollet saknas"))?;
        let rest = rest.split(['/', '?', '#']).next().unwrap_or("");
        // Före @ står vem som sänder. Inget där betyder att det inte spelar någon roll.
        let (from, place) = rest.rsplit_once('@').unwrap_or(("", rest));
        let from = match from.trim_matches(['[', ']']) {
            "" => None,
            from => Some(from.parse().map_err(|_| bad("fel i avsändaren"))?),
        };
        let (host, port) = place.rsplit_once(':').ok_or(bad("porten saknas"))?;
        let port = port.parse().ok().filter(|p| *p > 0).ok_or(bad("fel port"))?;
        let group = match host.trim_matches(['[', ']']) {
            "" => IpAddr::V4(Ipv4Addr::UNSPECIFIED),
            host => host.parse().map_err(|_| bad("här behövs siffror, inte ett namn"))?,
        };
        Ok(Self {
            group, port, from, rtp: scheme.eq_ignore_ascii_case("rtp"), socket: None, order: Order::default(), packet: Vec::new(),
            ready: Vec::new(), at: 0, begun: false, since: Instant::now(), quiet: false,
        })
    }

    fn place(&self, error: Error) -> Error {
        error.from_place(if self.rtp { "rtp" } else { "udp" }, &self.group.to_string())
    }

    fn join(&self, cancel: &Cancel) -> Result<UdpSocket, Error> {
        let io = |e: std::io::Error| Error::from(Kind::Io(e.kind()));
        if !self.group.is_multicast() {
            // Är adressen inte vår egen menas bara porten.
            let any: IpAddr = if self.group.is_ipv4() { Ipv4Addr::UNSPECIFIED.into() } else { Ipv6Addr::UNSPECIFIED.into() };
            return match free(cancel, SocketAddr::new(self.group, self.port)) {
                Err(e) if e.kind == Kind::Io(ErrorKind::AddrNotAvailable) => free(cancel, SocketAddr::new(any, self.port)),
                result => result,
            };
        }
        // Bunden till gruppen kommer inget från andra grupper på samma port, men
        // det låter Windows ingen göra.
        let own: IpAddr = match self.group {
            group if cfg!(not(windows)) => group,
            IpAddr::V4(_) => Ipv4Addr::UNSPECIFIED.into(),
            IpAddr::V6(_) => Ipv6Addr::UNSPECIFIED.into(),
        };
        let socket = free(cancel, SocketAddr::new(own, self.port))?;
        match self.group {
            IpAddr::V4(group) => socket.join_multicast_v4(&group, &Ipv4Addr::UNSPECIFIED).map_err(io)?,
            IpAddr::V6(group) => socket.join_multicast_v6(&group, 0).map_err(io)?,
        }
        Ok(socket)
    }

    pub fn close(&mut self) {
        self.socket = None;
    }

    /// Väntar in det första. Kommer inget lämnas porten tillbaka.
    pub fn begin(&mut self, client: &mut Client) -> Result<Vec<u8>, Error> {
        let mut part = vec![0; 16 << 10];
        let result = self.read(client, &mut part);
        if !matches!(result, Ok(Chunk::Data(_))) {
            self.close();
        }
        part.truncate(if let Chunk::Data(count) = result? { count } else { 0 });
        Ok(part)
    }

    pub fn read(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Chunk, Error> {
        self.next(client, out).map_err(|e| if e.is_cancelled() { e } else { self.place(e) })
    }

    fn next(&mut self, client: &mut Client, out: &mut [u8]) -> Result<Chunk, Error> {
        loop {
            if self.at < self.ready.len() {
                let count = out.len().min(self.ready.len() - self.at);
                out[..count].copy_from_slice(&self.ready[self.at..self.at + count]);
                self.at += count;
                return Ok(Chunk::Data(count));
            }
            if !self.ready.is_empty() {
                (self.at, self.begun, self.since) = (0, true, Instant::now());
                self.ready.clear();
            }
            if self.socket.is_none() {
                (self.socket, self.since) = (Some(self.join(client.cancel())?), Instant::now());
            }
            let socket = self.socket.as_ref().unwrap();
            let limit = if self.begun { client.options.silence } else { client.options.response_timeout };
            let deadline = self.order.due().unwrap_or(self.since + limit);
            client.cancel().wait_any(&[source(socket)], deadline)?;
            // Töm allt som har samlats.
            for _ in 0..256 {
                let Some(from) = receive(socket, &mut self.packet)? else { break };
                if self.from.is_some_and(|ip| ip != from.ip()) {
                    continue;
                }
                let whole = |d: &[u8]| d.len().is_multiple_of(188) && d.first() == Some(&0x47);
                if whole(&self.packet) {
                    self.ready.extend_from_slice(&self.packet);
                } else if let Some(packet) = Packet::parse(&self.packet)
                    && whole(&packet.data)
                {
                    self.order.push(packet, Instant::now());
                }
            }
            // Fattas något märker TS-läsaren det på paketens räknare.
            while let Some((packet, _)) = self.order.pop(Instant::now()) {
                self.ready.extend_from_slice(&packet.data);
            }
            if !self.ready.is_empty() {
                if std::mem::take(&mut self.quiet) {
                    client.tell(None);
                    return Ok(Chunk::Lost);
                }
            } else if self.order.due().is_none() && Instant::now() >= self.since + limit {
                if !self.begun {
                    return Err(Kind::Timeout.into());
                }
                // Sändningen kan komma tillbaka när som helst. Det finns inget att koppla upp på nytt.
                client.tell(Some(self.place(Kind::Timeout.into())));
                (self.quiet, self.since) = (true, Instant::now());
            }
        }
    }
}

/// Är det en sådan adress? Går allt genom en proxy ska den nekas.
pub fn is_channel(address: &str) -> bool {
    let address = address.trim_start();
    ["udp://", "rtp://"].iter().any(|s| address.get(..6).is_some_and(|a| a.eq_ignore_ascii_case(s)))
}

/// `Feed` behöver en adress även här, men den används aldrig.
pub fn no_url() -> Url {
    Url { https: false, host: "0.0.0.0".into(), port: 1, target: "/".into(), auth: None }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adresser() {
        let read = |text: &str| Channel::new(text).map(|c| (c.group.to_string(), c.port, c.from.map(|f| f.to_string()), c.rtp)).ok();
        assert_eq!(read("udp://@239.1.2.3:5000"), Some(("239.1.2.3".into(), 5000, None, false)));
        assert_eq!(read("RTP://10.0.0.1@239.1.2.3:5000/?x=1"), Some(("239.1.2.3".into(), 5000, Some("10.0.0.1".into()), true)));
        assert_eq!(read("udp://@:5000"), Some(("0.0.0.0".into(), 5000, None, false)));
        assert_eq!(read("udp://[ff02::1]:5"), Some(("ff02::1".into(), 5, None, false)));
        for wrong in ["udp://239.1.2.3", "udp://namn:5", "udp://a@239.1.2.3:5", "udp://@239.1.2.3:0", "udp://"] {
            assert_eq!(read(wrong), None, "{wrong}");
        }
        assert!(is_channel("udp://@a") && is_channel("RTP://a") && !is_channel("rtsp://a") && !is_channel("udå"));
    }
}
