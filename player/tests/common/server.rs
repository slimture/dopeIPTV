//! A server for tests, which can behave as badly as you like. It counts how
//! many connections the client has open at the same time.
#![allow(dead_code)]
use std::io::{Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// Does the client still have its end? The system knows at once, even if nobody reads.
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
    // Apple has no RDHUP. There it is said with HUP, if you ask about readable.
    let (ask, gone): (c_short, c_short) = if cfg!(target_vendor = "apple") { (1, 0x10 | 8 | 0x20) } else { (0x2000, -1) };
    let mut fd = PollFd(stream.as_raw_fd(), ask, 0);
    // SAFETY: a valid fd and a valid pointer.
    unsafe { poll(&mut fd, 1, 0) };
    fd.2 & gone == 0
}

/// Windows does not say it while something is unread, but the client always waits for an answer.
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
    // SAFETY: a valid connection and a valid pointer.
    let ready = unsafe { WSAPoll(&mut fd, 1, 0) } != 0;
    !ready || fd.2 & !READABLE == 0 && matches!(stream.peek(&mut [0]), Ok(count) if count > 0)
}

/// The client's ports that are really open, according to the system: one that has said
/// goodbye is no longer here, even if that has not reached the server yet.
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

/// The client's goodbye can be queued, for example while a thread is writing, and for long
/// when the computer is busy. Linux still knows what the client has done. Otherwise those
/// that are open for more than a couple of milliseconds are counted.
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
    /// Which connection in order, from zero.
    pub connection: usize,
    /// Which request in order, from zero.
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
    /// `handler` answers a request and says whether the connection may live on.
    pub fn new(handler: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> Self {
        Self::with(false, handler)
    }

    /// Like an account that only allows one connection: the second is refused.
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

    /// The most open at the same time, counted every time a new one was opened.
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

    /// The ports that someone has connected from, one for each connection.
    pub fn peers(&self) -> Vec<u16> {
        self.state.peers.lock().unwrap().clone()
    }

    pub fn requests(&self) -> Vec<Request> {
        self.state.requests.lock().unwrap().clone()
    }
}

/// The counting itself: two open are two, and one that has just been closed is none. Here goodbye
/// is said as the player does. Just dropping the connection is not enough: if another test starts
/// a program at that moment, it has a copy for an instant, see `tests/arv.rs`.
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

/// A whole response. `extra` is finished header lines.
pub fn respond(stream: &mut TcpStream, status: &str, extra: &str, body: &[u8]) -> bool {
    let head = format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\n{extra}\r\n", body.len());
    stream.write_all(head.as_bytes()).and_then(|()| stream.write_all(body)).is_ok()
}

/// A file, in parts if the client asks for it.
pub fn file(request: &Request, stream: &mut TcpStream, data: &[u8]) -> bool {
    let Some((from, to)) = request.range else { return respond(stream, "200 OK", "Accept-Ranges: bytes\r\n", data) };
    if from >= data.len() {
        return respond(stream, "416 Range Not Satisfiable", "", b"");
    }
    let to = to.map_or(data.len(), |to| (to + 1).min(data.len()));
    let range = format!("Content-Range: bytes {from}-{}/{}\r\n", to - 1, data.len());
    respond(stream, "206 Partial Content", &range, &data[from..to])
}

/// Resets the connection instead of closing it cleanly.
#[cfg(unix)]
pub fn reset(stream: &TcpStream) {
    use std::ffi::c_int;
    use std::os::fd::AsRawFd;
    #[repr(C)]
    struct Linger(c_int, c_int);
    unsafe extern "C" {
        fn setsockopt(fd: c_int, level: c_int, name: c_int, value: *const Linger, length: u32) -> c_int;
    }
    // SAFETY: SOL_SOCKET and SO_LINGER with a valid structure.
    unsafe { setsockopt(stream.as_raw_fd(), 1, 13, &Linger(1, 0), 8) };
}

/// Resets the connection instead of closing it cleanly.
#[cfg(windows)]
pub fn reset(stream: &TcpStream) {
    use std::os::windows::io::AsRawSocket;
    #[repr(C)]
    struct Linger(u16, u16);
    #[link(name = "ws2_32", kind = "raw-dylib")]
    unsafe extern "system" {
        fn setsockopt(socket: usize, level: i32, name: i32, value: *const Linger, length: i32) -> i32;
    }
    // SAFETY: SOL_SOCKET and SO_LINGER with a valid structure.
    unsafe { setsockopt(stream.as_raw_socket() as usize, 0xffff, 0x80, &Linger(1, 0), 4) };
}

/// Sends `data[from..]` in real time, like a live stream. `now` is where in
/// the live stream we are, from zero to one. Ends at `until` or when the client leaves.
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
