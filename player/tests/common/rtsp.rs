//! An RTSP server for tests. The packets are made by ffmpeg.
#![allow(dead_code)]
use super::common::{Temp, ffmpeg};
use super::server::{Request, Server};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream, UdpSocket};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// The packets in a stream, with the time they are to be sent.
#[derive(Clone)]
pub struct Line {
    pub clock: f64,
    pub packets: Vec<(f64, Vec<u8>)>,
}

#[derive(Clone)]
pub struct Show {
    pub sdp: String,
    pub lines: Vec<Line>,
}

pub fn word(d: &[u8], at: usize) -> u32 {
    u32::from_be_bytes(d[at..at + 4].try_into().unwrap())
}

/// Lets ffmpeg pack the streams. Each part of `outputs` is one of them.
pub fn record(film: &[u8], outputs: &[&[&str]]) -> Show {
    // On a busy computer packets can be lost already here. Then try slower.
    ["20", "10", "5"].iter().find_map(|speed| try_record(film, outputs, speed)).expect("testet tappade paket")
}

/// With the player's large queues, since otherwise a whole picture does not fit in Windows.
fn room() -> UdpSocket {
    let socket = dopeplayer::net::udp::bind("127.0.0.1:0".parse().unwrap()).unwrap();
    socket.set_nonblocking(false).unwrap();
    socket
}

fn try_record(film: &[u8], outputs: &[&[&str]], speed: &str) -> Option<Show> {
    let sdp = Temp::unique(".sdp");
    let sockets: Vec<UdpSocket> = outputs.iter().map(|_| room()).collect();
    let mut args: Vec<String> = ["-readrate", speed, "-i", "pipe:0"].map(str::to_owned).into();
    // ffmpeg does not describe whole TS streams.
    let ts = outputs[0].contains(&"rtp_mpegts");
    if !ts {
        args.extend(["-sdp_file".into(), sdp.0.clone()]);
    }
    for (socket, output) in sockets.iter().zip(outputs) {
        args.extend(output.iter().map(|a| a.to_string()));
        // The reports go to a port where nobody listens: the server makes its own.
        args.push(format!("rtp://127.0.0.1:{}?rtcpport=9&pkt_size=1200", socket.local_addr().unwrap().port()));
    }
    args.extend(["-map", "0", "-t", "0.1", "-f", "null"].map(str::to_owned));
    let done = AtomicBool::new(false);
    struct Done<'a>(&'a AtomicBool);
    impl Drop for Done<'_> {
        fn drop(&mut self) {
            self.0.store(true, Ordering::SeqCst);
        }
    }
    let packets: Vec<Vec<Vec<u8>>> = std::thread::scope(|scope| {
        let threads: Vec<_> = sockets
            .iter()
            .map(|socket| {
                socket.set_read_timeout(Some(Duration::from_millis(50))).unwrap();
                scope.spawn(|| {
                    let (mut all, mut part) = (Vec::new(), [0; 2000]);
                    loop {
                        match socket.recv(&mut part) {
                            Ok(count) => all.push(part[..count].to_vec()),
                            Err(_) if done.load(Ordering::SeqCst) => return all,
                            Err(_) => {}
                        }
                    }
                })
            })
            .collect();
        let guard = Done(&done);
        ffmpeg(&args.iter().map(String::as_str).collect::<Vec<_>>(), film);
        drop(guard);
        threads.into_iter().map(|t| t.join().unwrap()).collect()
    });
    let whole = |p: &Vec<Vec<u8>>| !p.is_empty() && p.windows(2).all(|w| word(&w[1], 0) as u16 == (word(&w[0], 0) as u16).wrapping_add(1));
    if !packets.iter().all(whole) {
        return None;
    }
    let mut text = if ts { "v=0\r\nm=video 0 RTP/AVP 33\r\n".into() } else { String::from_utf8(sdp.read()).unwrap() };
    text = text.trim_start_matches("SDP:").trim_start().to_owned();
    let mut lines = Vec::new();
    for (n, packets) in packets.into_iter().enumerate() {
        let from = text.match_indices("m=").nth(n).unwrap().0;
        let block = &text[from..];
        let block = block[2..].find("m=").map_or(block, |end| &block[..end + 2]);
        let clock = block.split("a=rtpmap:").nth(1).and_then(|m| m.split(['/', '\r', '\n']).nth(1)?.parse().ok()).unwrap_or(90_000.0);
        let (first, mut time) = (word(&packets[0], 4), 0.0f64);
        let packets = packets.into_iter().map(|p| {
            time = time.max(f64::from(word(&p, 4).wrapping_sub(first) as i32) / clock);
            (time, p)
        });
        lines.push(Line { clock, packets: packets.collect() });
        let end = from + text[from..].find('\n').unwrap() + 1;
        text.insert_str(end, &format!("a=control:spar{n}\r\n"));
    }
    Some(Show { sdp: text, lines })
}

#[derive(Clone)]
pub struct How {
    pub udp: bool,
    /// The length of the film, otherwise it is a live stream.
    pub length: Option<f64>,
    /// How much faster than in reality.
    pub speed: f64,
    /// Says where the times start in the answer to PLAY.
    pub info: bool,
    /// Says what the clock is in reports. `skew`: the audio times are this wrong on arrival.
    pub reports: bool,
    pub skew: f64,
    /// This is how long each connection lasts.
    pub breaks: Vec<f64>,
    /// A live stream that started then. Whoever comes gets the video from the latest whole second.
    pub begun: Option<Instant>,
    /// Name and password: checked by `check`.
    pub login: bool,
    /// Every hundredth packet comes out of order, and these never come.
    pub shuffle: bool,
    pub drops: Vec<usize>,
}

impl Default for How {
    fn default() -> Self {
        Self { udp: false, length: None, speed: 1.0, info: true, reports: true, skew: 0.0, breaks: vec![], begun: None, login: false, shuffle: false, drops: vec![] }
    }
}

#[derive(Default)]
pub struct Seen {
    pub heads: Mutex<Vec<String>>,
    pub played: AtomicUsize,
    pub reports: AtomicUsize,
}

impl Seen {
    pub fn count(&self, method: &str) -> usize {
        self.heads.lock().unwrap().iter().filter(|h| h.starts_with(method)).count()
    }
}

fn field<'a>(head: &'a str, name: &str) -> &'a str {
    head.lines().find_map(|l| l.strip_prefix(name)?.strip_prefix(": ")).unwrap_or("")
}

pub fn serve(show: Show, how: How) -> (Server, Arc<Seen>) {
    let seen = Arc::new(Seen::default());
    let (copy, ports) = (seen.clone(), Mutex::new(Vec::<[u16; 2]>::new()));
    let sockets = Arc::new([UdpSocket::bind("127.0.0.1:0").unwrap(), UdpSocket::bind("127.0.0.1:0").unwrap()]);
    sockets[1].set_nonblocking(true).unwrap();
    let server = Server::single(move |r: &Request, s: &mut TcpStream| {
        copy.heads.lock().unwrap().push(r.head.clone());
        let head = &r.head;
        let method = head.split(' ').next().unwrap();
        let number = field(head, "CSeq");
        let mut say = |status: &str, more: &str, body: &str| {
            let text = format!("RTSP/1.0 {status}\r\nCSeq: {number}\r\n{more}Content-Length: {}\r\n\r\n{body}", body.len());
            s.write_all(text.as_bytes()).is_ok()
        };
        if how.login && !field(head, "Authorization").starts_with("Digest username=\"jag\"") {
            return say("401 Unauthorized", "WWW-Authenticate: Digest realm=\"tv\", nonce=\"abc\"\r\nWWW-Authenticate: Basic realm=\"tv\"\r\n", "");
        }
        match method {
            "DESCRIBE" => {
                let range = how.length.map_or("a=range:npt=now-\r\n".into(), |l| format!("a=range:npt=0-{l}\r\n"));
                let at = show.sdp.find("m=").unwrap();
                let base = format!("Content-Type: application/sdp\r\nContent-Base: {}/\r\n", r.path);
                say("200 OK", &base, &format!("{}{range}{}", &show.sdp[..at], &show.sdp[at..]))
            }
            "SETUP" => {
                let wish = field(head, "Transport");
                let session = "Session: 1234;timeout=6\r\n";
                if how.udp {
                    let Some(own) = wish.split("client_port=").nth(1) else { return say("461 Unsupported Transport", "", "") };
                    let pair: Vec<u16> = own.split('-').map(|p| p.parse().unwrap()).collect();
                    let mut ports = ports.lock().unwrap();
                    if r.path.ends_with("spar0") {
                        ports.clear();
                    }
                    ports.push([pair[0], pair[1]]);
                    let own = [0, 1].map(|n| sockets[n].local_addr().unwrap().port());
                    return say("200 OK", &format!("{session}Transport: RTP/AVP;unicast;client_port={}-{};server_port={}-{}\r\n", pair[0], pair[1], own[0], own[1]), "");
                }
                say("200 OK", &format!("{session}Transport: {wish}\r\n"), "")
            }
            "PLAY" => {
                let connection = copy.played.fetch_add(1, Ordering::SeqCst);
                let from = match how.begun {
                    Some(begun) => (begun.elapsed().as_secs_f64() - 0.5).floor().max(0.0),
                    None => field(head, "Range").trim_start_matches("npt=").trim_end_matches('-').parse().unwrap(),
                };
                let first = |line: &Line| (f64::from(word(&line.packets[0].1, 4)) + from * line.clock) as u64 as u32;
                let info: Vec<String> = show.lines.iter().enumerate().map(|(n, l)| format!("url={}/spar{n};seq=1;rtptime={}", r.path, first(l))).collect();
                let info = if how.info { format!("RTP-Info: {}\r\n", info.join(",")) } else { String::new() };
                if !say("200 OK", &format!("Session: 1234\r\n{info}"), "") {
                    return false;
                }
                let ports = ports.lock().unwrap().clone();
                play(&show, &how, from, connection, s, &sockets, &ports, &copy);
                false
            }
            "TEARDOWN" => false,
            _ => say("200 OK", "", ""),
        }
    });
    (server, seen)
}

#[allow(clippy::too_many_arguments)]
fn play(show: &Show, how: &How, from: f64, connection: usize, s: &mut TcpStream, sockets: &[UdpSocket; 2], ports: &[[u16; 2]], seen: &Seen) {
    let gone = AtomicBool::new(false);
    let mut input = s.try_clone().unwrap();
    std::thread::scope(|scope| {
        let gone = &gone;
        scope.spawn(move || {
            let mut byte = [0];
            let mut text = Vec::new();
            while !gone.load(Ordering::SeqCst) && matches!(input.read(&mut byte), Ok(1)) {
                if text.is_empty() && byte[0] == b'$' {
                    let mut rest = [0; 3];
                    let _ = input.read_exact(&mut rest);
                    let mut report = vec![0; usize::from(rest[2])];
                    let _ = input.read_exact(&mut report);
                    assert_eq!((rest[0] % 2, &report[..2]), (1, &[0x80, 201][..]));
                    seen.reports.fetch_add(1, Ordering::SeqCst);
                    continue;
                }
                text.push(byte[0]);
                if text.ends_with(b"\r\n\r\n") {
                    let head = String::from_utf8(std::mem::take(&mut text)).unwrap();
                    let answer = format!("RTSP/1.0 200 OK\r\nCSeq: {}\r\n\r\n", field(&head, "CSeq"));
                    let _ = input.write_all(answer.as_bytes());
                    seen.heads.lock().unwrap().push(head);
                }
            }
            gone.store(true, Ordering::SeqCst);
        });
        // Everything in the order it is to be sent. `spar`, report and content.
        let mut all: Vec<(f64, usize, bool, Vec<u8>)> = Vec::new();
        for (n, line) in show.lines.iter().enumerate() {
            let late = if n == 1 { how.skew } else { 0.0 };
            let packets = line.packets.iter().enumerate().filter(|(at, p)| p.0 >= from && !(n == 0 && how.drops.contains(at)));
            all.extend(packets.map(|(_, (time, p))| (time - from + late, n, false, p.clone())));
            for second in 0..if how.reports { 60 } else { 0 } {
                let time = f64::from(second) + 0.3;
                let mut report = vec![0x80, 200, 0, 6, 0, 0, 0, 9];
                report.extend((((1000.0 + from + time) * 4_294_967_296.0) as u64).to_be_bytes());
                report.extend((word(&line.packets[0].1, 4).wrapping_add(((from + time) * line.clock) as u32)).to_be_bytes());
                report.extend([0; 8]);
                all.push((time, n, true, report));
            }
        }
        all.sort_by(|a, b| a.0.total_cmp(&b.0));
        let end = all.iter().filter(|p| !p.2).map(|p| p.0).fold(0.0, f64::max);
        all.retain(|p| p.0 <= end);
        if how.shuffle {
            (50..all.len() - 1).step_by(100).for_each(|n| all.swap(n, n + 1));
        }
        let begun = Instant::now();
        let ahead = how.begun.map_or(0.0, |b| b.elapsed().as_secs_f64() - from);
        for (time, n, report, data) in all.into_iter().chain((0..show.lines.len()).map(|n| (end, n, true, vec![0x81, 203, 0, 1, 0, 0, 0, 9]))) {
            let until = begun + Duration::from_secs_f64((time / how.speed - ahead).max(0.0));
            while Instant::now() < until && !gone.load(Ordering::SeqCst) {
                std::thread::sleep((until - Instant::now()).min(Duration::from_millis(20)));
            }
            if gone.load(Ordering::SeqCst) || how.breaks.get(connection).is_some_and(|b| begun.elapsed().as_secs_f64() > *b) {
                break;
            }
            let kind = usize::from(report);
            let ok = if how.udp {
                if how.speed > 1.0 {
                    std::thread::sleep(Duration::from_micros(50));
                }
                ports.get(n).is_none_or(|p| sockets[kind].send_to(&data, SocketAddr::from(([127, 0, 0, 1], p[kind]))).is_ok())
            } else {
                let head = [b'$', (2 * n + kind) as u8, (data.len() >> 8) as u8, data.len() as u8];
                s.write_all(&[&head, &data[..]].concat()).is_ok()
            };
            if !ok {
                break;
            }
        }
        let mut part = [0; 100];
        while how.udp && sockets[1].recv(&mut part).is_ok() {
            seen.reports.fetch_add(1, Ordering::SeqCst);
        }
        gone.store(true, Ordering::SeqCst);
        // Lets the client finish reading the last of it before we hang up.
        let _ = s.shutdown(std::net::Shutdown::Write);
        std::thread::sleep(Duration::from_millis(100));
        let _ = s.shutdown(std::net::Shutdown::Both);
    });
}
