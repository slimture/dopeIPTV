//! En server för tester, som kan bete sig hur illa som helst. Den räknar hur
//! många förbindelser klienten har öppna samtidigt.
#![allow(dead_code)]
use std::io::{Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Har klienten kvar sin ände? Systemet vet det direkt, även om ingen läser.
#[cfg(unix)]
fn is_open(stream: &TcpStream) -> bool {
    use std::ffi::{c_int, c_short};
    #[cfg(not(target_vendor = "apple"))]
    type Count = std::ffi::c_ulong;
    #[cfg(target_vendor = "apple")]
    type Count = std::ffi::c_uint;
    use std::os::fd::AsRawFd;
    #[repr(C)]
    struct PollFd(c_int, c_short, c_short);
    unsafe extern "C" {
        fn poll(fds: *mut PollFd, count: Count, ms: c_int) -> c_int;
    }
    // Apple har inget RDHUP. Där sägs det med HUP, om man frågar efter läsbart.
    let (ask, gone): (c_short, c_short) = if cfg!(target_vendor = "apple") { (1, 0x10 | 8 | 0x20) } else { (0x2000, -1) };
    let mut fd = PollFd(stream.as_raw_fd(), ask, 0);
    // SAFETY: en giltig fd och en giltig pekare.
    unsafe { poll(&mut fd, 1, 0) };
    fd.2 & gone == 0
}

/// Windows säger det inte medan något är oläst, men klienten väntar alltid på svar.
#[cfg(windows)]
fn is_open(stream: &TcpStream) -> bool {
    use std::os::windows::io::AsRawSocket;
    #[repr(C)]
    struct PollFd(usize, i16, i16);
    #[link(name = "ws2_32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn WSAPoll(fds: *mut PollFd, count: u32, ms: i32) -> i32;
    }
    const READABLE: i16 = 0x100;
    let mut fd = PollFd(stream.as_raw_socket() as usize, READABLE, 0);
    // SAFETY: en giltig förbindelse och en giltig pekare.
    let ready = unsafe { WSAPoll(&mut fd, 1, 0) } != 0;
    !ready || fd.2 & !READABLE == 0 && matches!(stream.peek(&mut [0]), Ok(count) if count > 0)
}

/// Klientens portar som är öppna på riktigt, enligt systemet: den som har sagt hej
/// då är inte kvar här, även om det inte har kommit fram till servern än.
#[cfg(target_os = "linux")]
fn client_ports() -> Option<std::collections::HashSet<u16>> {
    let table = std::fs::read_to_string("/proc/net/tcp").ok()?;
    let row = |line: &str| {
        let mut words = line.split_whitespace().skip(1);
        let (local, state) = (words.next()?, words.nth(1)?);
        (state == "01").then(|| u16::from_str_radix(local.rsplit(':').next()?, 16).ok())?
    };
    Some(table.lines().skip(1).filter_map(row).collect())
}

#[cfg(not(target_os = "linux"))]
fn client_ports() -> Option<std::collections::HashSet<u16>> {
    None
}

/// Klientens hej då kan ligga i kö, till exempel medan en tråd skriver, och länge
/// när datorn är upptagen. Linux vet ändå vad klienten har gjort. Annars räknas de
/// som är öppna i mer än ett par millisekunder.
fn count_open(streams: &[TcpStream]) -> usize {
    if streams.iter().any(is_open)
        && let Some(ports) = client_ports()
    {
        return streams.iter().filter(|s| s.peer_addr().is_ok_and(|at| ports.contains(&at.port()))).count();
    }
    let mut open: Vec<&TcpStream> = streams.iter().filter(|s| is_open(s)).collect();
    for _ in 0..20 {
        if !open.is_empty() {
            std::thread::sleep(Duration::from_micros(100));
            open.retain(|s| is_open(s));
        }
    }
    open.len()
}

#[derive(Debug, Clone)]
pub struct Request {
    pub path: String,
    pub head: String,
    pub range: Option<(usize, Option<usize>)>,
    /// Vilken förbindelse i ordningen, från noll.
    pub connection: usize,
    /// Vilken fråga i ordningen, från noll.
    pub number: usize,
    pub time: Instant,
}

#[derive(Default)]
struct State {
    streams: Mutex<Vec<TcpStream>>,
    peers: Mutex<Vec<u16>>,
    most: AtomicUsize,
    refused: AtomicUsize,
    requests: Mutex<Vec<Request>>,
    stop: AtomicBool,
}

pub struct Server {
    pub port: u16,
    state: Arc<State>,
    accepting: Option<std::thread::JoinHandle<()>>,
}

fn read_request(stream: &mut TcpStream) -> Option<String> {
    let mut data = Vec::new();
    let mut byte = [0];
    while !data.ends_with(b"\r\n\r\n") {
        if stream.read(&mut byte).ok()? == 0 {
            return None;
        }
        data.push(byte[0]);
    }
    String::from_utf8(data).ok()
}

impl Server {
    /// `handler` svarar på en fråga och säger om förbindelsen får leva kvar.
    pub fn new(handler: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> Self {
        Self::with(false, handler)
    }

    /// Som ett konto som bara tillåter en förbindelse: den andra nekas.
    pub fn single(handler: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> Self {
        Self::with(true, handler)
    }

    fn with(single: bool, handler: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let state = Arc::new(State::default());
        let handler = Arc::new(handler);
        let s = state.clone();
        let accepting = std::thread::spawn(move || {
            for (number, stream) in listener.incoming().enumerate() {
                let Ok(mut stream) = stream else { continue };
                if s.stop.load(Ordering::SeqCst) {
                    return;
                }
                let _ = stream.set_nodelay(true);
                s.peers.lock().unwrap().extend(stream.peer_addr().map(|p| p.port()));
                let mut streams = s.streams.lock().unwrap();
                let open = 1 + count_open(&streams);
                s.most.fetch_max(open, Ordering::SeqCst);
                streams.push(stream.try_clone().unwrap());
                drop(streams);
                let (s, handler) = (s.clone(), handler.clone());
                std::thread::spawn(move || {
                    while let Some(head) = read_request(&mut stream) {
                        let path = head.split(' ').nth(1).unwrap_or("").to_owned();
                        let range = head.lines().find_map(|l| l.strip_prefix("Range: bytes=")).and_then(|r| {
                            let (from, to) = r.split_once('-')?;
                            Some((from.parse().ok()?, to.parse().ok()))
                        });
                        let request = {
                            let mut requests = s.requests.lock().unwrap();
                            let request =
                                Request { path, head, range, connection: number, number: requests.len(), time: Instant::now() };
                            requests.push(request.clone());
                            request
                        };
                        if single && open > 1 {
                            s.refused.fetch_add(1, Ordering::SeqCst);
                            respond(&mut stream, "403 Forbidden", "", b"");
                            break;
                        }
                        if !handler(&request, &mut stream) {
                            break;
                        }
                    }
                    let _ = stream.shutdown(Shutdown::Both);
                });
            }
        });
        Self { port, state, accepting: Some(accepting) }
    }

    pub fn url(&self, path: &str) -> String {
        format!("http://127.0.0.1:{}{path}", self.port)
    }

    /// Flest samtidigt öppna, räknat varje gång en ny öppnades.
    pub fn most_open(&self) -> usize {
        self.state.most.load(Ordering::SeqCst)
    }

    pub fn open_now(&self) -> usize {
        count_open(&self.state.streams.lock().unwrap())
    }

    pub fn refused(&self) -> usize {
        self.state.refused.load(Ordering::SeqCst)
    }

    pub fn connections(&self) -> usize {
        self.state.streams.lock().unwrap().len()
    }

    /// Portarna som någon har ringt från, en för varje förbindelse.
    pub fn peers(&self) -> Vec<u16> {
        self.state.peers.lock().unwrap().clone()
    }

    pub fn requests(&self) -> Vec<Request> {
        self.state.requests.lock().unwrap().clone()
    }
}

/// Räkningen själv: två öppna är två, och en som just har stängts är ingen. Här sägs hej
/// då som spelaren gör. Att bara släppa förbindelsen räcker inte: startar ett annat prov
/// ett program just då har det en kopia ett ögonblick, se `tests/arv.rs`.
#[test]
fn rakningen_stammer() {
    let server = Server::new(|r, s| respond(s, "200 OK", "", r.path.as_bytes()));
    let open = || TcpStream::connect(("127.0.0.1", server.port)).unwrap();
    let wait = |count| while server.connections() < count { std::thread::yield_now() };
    let (a, b) = (open(), open());
    wait(2);
    assert_eq!((server.open_now(), server.most_open()), (2, 2));
    a.shutdown(Shutdown::Both).unwrap();
    drop(a);
    assert_eq!(server.open_now(), 1);
    b.shutdown(Shutdown::Both).unwrap();
    assert_eq!(server.open_now(), 0);
}

impl Drop for Server {
    fn drop(&mut self) {
        self.state.stop.store(true, Ordering::SeqCst);
        let _ = TcpStream::connect(("127.0.0.1", self.port));
        for stream in self.state.streams.lock().unwrap().iter() {
            let _ = stream.shutdown(Shutdown::Both);
        }
        let _ = self.accepting.take().unwrap().join();
    }
}

/// Ett helt svar. `extra` är färdiga rader.
pub fn respond(stream: &mut TcpStream, status: &str, extra: &str, body: &[u8]) -> bool {
    let head = format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\n{extra}\r\n", body.len());
    stream.write_all(head.as_bytes()).and_then(|()| stream.write_all(body)).is_ok()
}

/// En fil, i delar om klienten ber om det.
pub fn file(request: &Request, stream: &mut TcpStream, data: &[u8]) -> bool {
    let Some((from, to)) = request.range else { return respond(stream, "200 OK", "Accept-Ranges: bytes\r\n", data) };
    if from >= data.len() {
        return respond(stream, "416 Range Not Satisfiable", "", b"");
    }
    let to = to.map_or(data.len(), |to| (to + 1).min(data.len()));
    let range = format!("Content-Range: bytes {from}-{}/{}\r\n", to - 1, data.len());
    respond(stream, "206 Partial Content", &range, &data[from..to])
}

/// Nollställer förbindelsen i stället för att stänga den snyggt.
#[cfg(unix)]
pub fn reset(stream: &TcpStream) {
    use std::ffi::c_int;
    use std::os::fd::AsRawFd;
    #[repr(C)]
    struct Linger(c_int, c_int);
    unsafe extern "C" {
        fn setsockopt(fd: c_int, level: c_int, name: c_int, value: *const Linger, length: u32) -> c_int;
    }
    // SAFETY: SOL_SOCKET och SO_LINGER med en giltig struktur.
    unsafe { setsockopt(stream.as_raw_fd(), 1, 13, &Linger(1, 0), 8) };
}

/// Nollställer förbindelsen i stället för att stänga den snyggt.
#[cfg(windows)]
pub fn reset(stream: &TcpStream) {
    use std::os::windows::io::AsRawSocket;
    #[repr(C)]
    struct Linger(u16, u16);
    #[link(name = "ws2_32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn setsockopt(socket: usize, level: i32, name: i32, value: *const Linger, length: i32) -> i32;
    }
    // SAFETY: SOL_SOCKET och SO_LINGER med en giltig struktur.
    unsafe { setsockopt(stream.as_raw_socket() as usize, 0xffff, 0x80, &Linger(1, 0), 4) };
}

/// Skickar `data[from..]` i verklig tid, som en sändning. `now` är var i
/// sändningen vi är, från noll till ett. Slutar vid `until` eller när klienten går.
pub fn live(stream: &mut TcpStream, data: &[u8], from: usize, until: usize, now: impl Fn() -> f64) -> bool {
    let mut at = from;
    while at < until {
        let to = ((now() * data.len() as f64) as usize).min(until);
        if to > at {
            if stream.write_all(&data[at..to]).is_err() {
                return false;
            }
            at = to;
        } else {
            if !is_open(stream) {
                return false;
            }
            std::thread::sleep(Duration::from_millis(5));
        }
    }
    true
}
