//! SRT from the open draft draft-sharabayko-srt-01, no code copied. We call and receive. Packets that
//! are lost are requested again, and everything is handed out at the sender's pace a fixed time
//! later.
use super::cancel::Cancel;
use super::error::{Error, Kind};
use super::http::Client;
use super::line::{self, Direct, Line};
use super::socket::resolve;
use super::url::percent_decode;
use super::{udp, wait::source};
use key::Lock;
use order::Order;
use packet::{Hello, Packet, Sort, control, word, words};
use std::collections::VecDeque;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr, UdpSocket};
use std::time::{Duration, Instant};

mod key;
mod order;
mod packet;

/// We say that we support what version 1.5 supports.
const VERSION: u32 = 0x0001_0500;
/// The packets have times in both directions, can be encrypted, may be too late, and we ask for them
/// several times and see which ones are retransmitted.
const ABLE: u32 = 0x3f;
const LATENCY: Duration = Duration::from_millis(120);
const MOST_LATENCY: Duration = Duration::from_secs(20);
/// How often the greeting is repeated, and how often we say what has arrived.
const AGAIN: Duration = Duration::from_millis(250);
const REPORT: Duration = Duration::from_millis(10);
const ALIVE: Duration = Duration::from_secs(1);
/// A server that has nothing to send still says so every second.
const LEAST_SILENCE: Duration = Duration::from_secs(2);
/// What is to be handed out this soon may just as well go now.
const TOGETHER: Duration = Duration::from_millis(3);
/// How many gaps fit in one packet.
const GAPS: usize = 180;
const WAITING: usize = 256;

pub struct Address {
    host: String,
    port: u16,
    stream: String,
    password: String,
    /// Zero: as the server wants.
    length: usize,
    latency: Duration,
}

impl Address {
    /// `srt://host:port?streamid=...&passphrase=...&latency=...`
    fn parse(text: &str) -> Result<Self, Error> {
        let bad = |why| Error::from(Kind::Address(why));
        let rest = text.trim().get(6..).unwrap_or("");
        let (place, tail) = rest.split_at(rest.find(['/', '?']).unwrap_or(rest.len()));
        let (host, port) = place.rsplit_once(':').ok_or(bad("the port is missing"))?;
        let host = host.strip_prefix('[').and_then(|h| h.strip_suffix(']')).unwrap_or(host);
        let port = port.parse().ok().filter(|p| *p > 0).ok_or(bad("wrong port"))?;
        if host.is_empty() {
            return Err(Kind::Unsupported("SRT where the server calls us").into());
        }
        let mut address = Self { host: host.to_owned(), port, stream: String::new(), password: String::new(), length: 0, latency: LATENCY };
        for (name, value) in tail.split_once('?').map_or("", |t| t.1).split('&').filter_map(|p| p.split_once('=')) {
            let value = String::from_utf8(percent_decode(value)).map_err(|_| bad("the characters"))?;
            let number = || value.parse::<u64>().map_err(|_| bad("a number"));
            match name {
                "streamid" | "srt_streamid" => address.stream = value,
                "passphrase" => address.password = value,
                "pbkeylen" => address.length = number()? as usize,
                "latency" | "rcvlatency" => {
                    // In SRT it is milliseconds, but in FFmpeg microseconds. Nobody uses more than 20 s.
                    let (time, most) = (number()?, MOST_LATENCY.as_millis() as u64);
                    address.latency = if time > most { Duration::from_micros(time) } else { Duration::from_millis(time) }.min(MOST_LATENCY);
                }
                "mode" if value != "caller" => return Err(Kind::Unsupported("SRT where the server calls us").into()),
                _ => {}
            }
        }
        if address.stream.len() > 512 {
            return Err(bad("too long"));
        }
        if !matches!(address.length, 0 | 16 | 24 | 32) || !address.password.is_empty() && !(10..80).contains(&address.password.len()) {
            return Err(bad("the password must have 10 to 79 characters, and the key 16, 24 or 32"));
        }
        Ok(address)
    }
}

/// Why the server said no.
fn refused(kind: u32) -> Error {
    match kind.wrapping_sub(packet::REFUSED) {
        8 => Kind::Unsupported("the server's version of SRT").into(),
        11 | 10 => Kind::Status { code: 401, retry_after: None }.into(),
        code @ 1100..1600 => Kind::Status { code: code as u16 - 1000, retry_after: None }.into(),
        2 | 7 => Kind::Status { code: 403, retry_after: None }.into(),
        _ => Kind::Status { code: 503, retry_after: None }.into(),
    }
}

struct Session {
    socket: UdpSocket,
    /// The server's number, which our packets must have, and ours.
    to: u32,
    own: u32,
    begun: Instant,
    lock: Option<Lock>,
    order: Order,
    /// The reports: the number of the latest, what it said, and those that are not answered.
    reports: u32,
    told: u32,
    waiting: VecDeque<(u32, Instant)>,
    tick: Instant,
    /// The round-trip time, and how it varies, in microseconds.
    round: (u32, u32),
    /// Counted since the last report, and the rate: packets and bytes per second.
    counted: (u32, u32),
    rate: (f64, f64),
    sent: Instant,
    /// How long it has been silent while we waited, and without content.
    quiet: [Duration; 2],
    begins: bool,
    /// Content arrived that cannot be used: the key is missing, or the number is a completely different
    /// one.
    useless: bool,
    told_quiet: bool,
    closing: bool,
    ready: Vec<u8>,
    at: usize,
}

impl Drop for Session {
    fn drop(&mut self) {
        if !self.closing {
            self.send(Sort::Shutdown, 0, 0, &[]);
        }
    }
}

/// Sends the greeting until an answer to it arrives.
fn greet(socket: &UdpSocket, cancel: &Cancel, begun: Instant, hello: &Hello, deadline: Instant) -> Result<(Hello, u32), Error> {
    let mut data = Vec::new();
    loop {
        let now = Instant::now();
        if now >= deadline {
            return Err(Kind::Timeout.into());
        }
        // If nobody is receiving yet, an error can come here. We try until the time is up.
        let _ = socket.send(&control(Sort::Handshake, 0, 0, begun.elapsed().as_micros() as u32, 0, &hello.bytes()));
        let again = deadline.min(now + AGAIN);
        // If garbage keeps arriving it is always ready, so the clock has to decide.
        while Instant::now() < again && cancel.wait_any(&[source(socket)], again)? {
            while Instant::now() < again && udp::receive(socket, &mut data)?.is_some() {
                let Some((Packet::Control { sort: Sort::Handshake, time, body, .. }, _)) = packet::parse(&data).filter(|p| p.1 == hello.id) else { continue };
                let Some(answer) = Hello::parse(body) else { continue };
                if (packet::REFUSED..packet::REFUSED * 100).contains(&answer.kind) {
                    return Err(refused(answer.kind));
                }
                if answer.kind == hello.kind {
                    return Ok((answer, time));
                }
            }
        }
    }
}

impl line::Session for Session {
    type Address = Address;
    const SCHEME: &'static str = "SRT";

    fn host(address: &Address) -> &str {
        &address.host
    }

    fn open(client: &mut Client, address: &Address, _: f64) -> Result<Self, Error> {
        let deadline = Instant::now() + client.options.connect_timeout;
        let all = resolve(&address.host, address.port, client.cancel(), deadline)?;
        let mut result = Err(Kind::Resolve.into());
        for (at, to) in all.iter().enumerate() {
            let share = deadline.saturating_duration_since(Instant::now()) / (all.len() - at) as u32;
            result = Self::connect(client, address, *to, Instant::now() + share);
            // Only one that does not answer can be somewhere else.
            if !matches!(&result, Err(e) if e.kind == Kind::Timeout) {
                break;
            }
        }
        result
    }

    fn read(&mut self, client: &Client, out: &mut [u8]) -> Result<usize, Error> {
        loop {
            if self.at < self.ready.len() {
                let count = out.len().min(self.ready.len() - self.at);
                out[..count].copy_from_slice(&self.ready[self.at..self.at + count]);
                self.at += count;
                return Ok(count);
            }
            (self.at, self.quiet[1]) = (0, if self.ready.is_empty() { self.quiet[1] } else { Duration::ZERO });
            self.ready.clear();
            self.pump(client)?;
            let soon = Instant::now() + TOGETHER;
            while self.ready.len() < 256 << 10 && let Some(data) = self.order.pop(soon) {
                self.ready.extend(data);
            }
            if self.ready.is_empty() && self.closing && self.order.next_due().is_none() {
                return Err(Kind::Closed.into());
            }
        }
    }
}

impl Session {
    fn connect(client: &Client, address: &Address, to: SocketAddr, deadline: Instant) -> Result<Self, Error> {
        let any: IpAddr = if to.is_ipv4() { Ipv4Addr::UNSPECIFIED.into() } else { Ipv6Addr::UNSPECIFIED.into() };
        let socket = udp::bind(SocketAddr::new(any, 0))?;
        socket.connect(to).map_err(|e| Kind::Io(e.kind()))?;
        let mut numbers = [0; 8];
        key::random(&mut numbers)?;
        let own = word(&numbers, 0).unwrap_or(1) >> 2 | 1;
        let number = word(&numbers, 1).unwrap_or(1) & packet::NUMBERS;
        let begun = Instant::now();
        let mut hello = Hello {
            version: 4, lock: 0, flags: 2, number, largest: packet::LARGEST, window: order::MOST as u32, kind: packet::INDUCTION, id: own, cookie: 0, more: vec![],
        };
        let (first, _) = greet(&socket, client.cancel(), begun, &hello, deadline)?;
        if first.version < 5 || first.flags != packet::MAGIC {
            return Err(Kind::Unsupported("the server's version of SRT").into());
        }
        let latency = address.latency.as_millis() as u32;
        hello = Hello { version: 5, flags: 1, kind: packet::CONCLUSION, cookie: first.cookie, ..hello };
        hello.more.push((packet::ASK, words(&[VERSION, ABLE, latency << 16 | latency])));
        let mut lock = None;
        if !address.password.is_empty() {
            let asked = usize::from(first.lock) * 8;
            let length = if address.length > 0 { address.length } else if matches!(asked, 24 | 32) { asked } else { 16 };
            let (new, message) = Lock::new(&address.password, length)?;
            (lock, hello.lock) = (Some(new), length as u16 / 8);
            hello.flags |= 2;
            hello.more.push((packet::KEY, message));
        }
        if !address.stream.is_empty() {
            hello.flags |= 4;
            hello.more.push((packet::STREAM, packet::text(&address.stream)));
        }
        let (answer, time) = greet(&socket, client.cancel(), begun, &hello, deadline)?;
        let now = Instant::now();
        // A single word as the answer to the key says that it could not be opened.
        let locked_out = lock.is_some() && answer.get(packet::KEY_ANSWER).is_none_or(|k| k.len() <= 4);
        let theirs = answer.get(packet::ANSWER).and_then(|a| word(a, 2)).unwrap_or(0) & 0xffff;
        let latency = address.latency.max(Duration::from_millis(theirs.into())).min(MOST_LATENCY);
        let this = Self {
            socket, to: answer.id, own, begun, lock, order: Order::new(answer.number, time, latency, now), reports: 0, told: answer.number, waiting: VecDeque::new(),
            tick: now, round: (100_000, 50_000), counted: (0, 0), rate: (0.0, 0.0), sent: now, quiet: [Duration::ZERO; 2], begins: true, useless: false, told_quiet: false,
            closing: false, ready: Vec::new(), at: 0,
        };
        // The server thinks that we are in, so it is told that we are leaving.
        if locked_out { Err(refused(packet::REFUSED + 10)) } else { Ok(this) }
    }

    fn send(&mut self, sort: Sort, extra: u16, info: u32, body: &[u8]) {
        let packet = control(sort, extra, info, self.begun.elapsed().as_micros() as u32, self.to, body);
        // If it is full or gone, that counts as lost on the way.
        let _ = self.socket.send(&packet);
        self.sent = Instant::now();
    }

    /// How long we wait before the same thing is requested again.
    fn patience(&self) -> Duration {
        Duration::from_micros(u64::from(self.round.0) + 4 * u64::from(self.round.1)).clamp(Duration::from_millis(20), Duration::from_secs(1))
    }

    /// Waits for the next packet or until something has to be done.
    fn pump(&mut self, client: &Client) -> Result<(), Error> {
        let now = Instant::now();
        let limit = if self.begins { client.options.response_timeout } else { client.options.silence }.max(LEAST_SILENCE);
        let deadline = [Some(self.tick + REPORT), self.order.next_due()].into_iter().flatten().min().unwrap_or(now);
        client.cancel().wait_any(&[source(&self.socket)], deadline.max(now))?;
        // Only the time we wait counts, not when the player is full.
        let waited = now.elapsed();
        self.quiet = self.quiet.map(|q| q + waited);
        let mut data = Vec::new();
        for _ in 0..512 {
            if udp::receive(&self.socket, &mut data)?.is_none() {
                break;
            }
            self.packet(&data, Instant::now());
        }
        self.report(Instant::now());
        if self.closing {
            return Ok(());
        }
        if self.quiet[0] >= limit || self.begins && self.quiet[1] >= limit {
            return Err(Kind::Timeout.into());
        }
        // The server is there but sends nothing: it can start again at any time.
        let silent = self.quiet[1] >= limit;
        // But if it sends things that we cannot use, waiting never makes it better.
        if std::mem::take(&mut self.useless) && silent {
            return Err(Kind::Timeout.into());
        }
        if std::mem::replace(&mut self.told_quiet, silent) != silent {
            client.tell(silent.then(|| Error::from(Kind::Timeout)));
        }
        Ok(())
    }

    fn packet(&mut self, d: &[u8], now: Instant) {
        let Some((packet, _)) = packet::parse(d).filter(|p| p.1 == self.own) else { return };
        self.quiet[0] = Duration::ZERO;
        match packet {
            Packet::Data { number, lock, time, data } => {
                let mut data = data.to_vec();
                if lock > 0 && !self.lock.as_ref().is_some_and(|l| l.open(lock, number, &mut data)) {
                    self.useless = true;
                    return; // The key to this has not arrived.
                }
                self.useless |= !self.order.expects(number);
                self.begins = false;
                self.counted = (self.counted.0 + 1, self.counted.1 + d.len() as u32);
                if let Some(gap) = self.order.push(number, time, data, now) {
                    self.send(Sort::Missing, 0, 0, &packet::missing(&[gap]));
                }
            }
            Packet::Control { sort: Sort::AckAck, info, .. } if let Some(at) = self.waiting.iter().position(|w| w.0 == info) => {
                let Some((_, sent)) = self.waiting.drain(..=at).next_back() else { return };
                let took = now.saturating_duration_since(sent).as_micros() as u32;
                let (usual, vary) = self.round;
                self.round = ((usual / 8 * 7).saturating_add(took / 8), (vary / 4 * 3).saturating_add(usual.abs_diff(took) / 4));
            }
            Packet::Control { sort: Sort::Drop, body, .. } => {
                if let Some((from, to)) = word(body, 0).zip(word(body, 1)) {
                    self.order.give_up(from & packet::NUMBERS, to & packet::NUMBERS);
                }
            }
            // A new key. The answer is the same message, when it could be opened.
            Packet::Control { sort: Sort::More, extra: packet::KEY, body, .. } if self.lock.as_mut().is_some_and(|l| l.learn(body)) => {
                self.send(Sort::More, packet::KEY_ANSWER, 0, body);
            }
            Packet::Control { sort: Sort::Shutdown, .. } => self.closing = true,
            Packet::Control { .. } => {}
        }
    }

    /// Says what has arrived, what is missing and that we are here.
    fn report(&mut self, now: Instant) {
        let since = now.saturating_duration_since(self.tick);
        if since < REPORT {
            return;
        }
        self.tick = now;
        if self.closing {
            return;
        }
        let missing = self.order.missing(self.patience(), GAPS, now);
        if !missing.is_empty() {
            self.send(Sort::Missing, 0, 0, &packet::missing(&missing));
        }
        let mean = |old: f64, count: u32| old + (f64::from(count) / since.as_secs_f64() - old) / 16.0;
        self.rate = (mean(self.rate.0, self.counted.0), mean(self.rate.1, self.counted.1));
        self.counted = (0, 0);
        let reached = self.order.reached();
        let unheard = self.waiting.back().is_some_and(|w| now.saturating_duration_since(w.1) > self.patience());
        if reached != self.told || unheard {
            (self.reports, self.told) = (self.reports.wrapping_add(1).max(1), reached);
            if self.waiting.len() >= WAITING {
                self.waiting.pop_front();
            }
            self.waiting.push_back((self.reports, now));
            let room = self.order.room().max(2) as u32;
            let body = words(&[reached, self.round.0, self.round.1, room, self.rate.0 as u32, self.rate.0 as u32, self.rate.1 as u32]);
            self.send(Sort::Ack, 0, self.reports, &body);
        }
        if now.saturating_duration_since(self.sent) >= ALIVE {
            self.send(Sort::Alive, 0, 0, &[]);
        }
    }
}

/// Is it such an address?
pub fn is_srt(address: &str) -> bool {
    address.trim_start().get(..6).is_some_and(|a| a.eq_ignore_ascii_case("srt://"))
}

pub fn new(address: &str, waits: f32) -> Result<impl Direct + use<>, Error> {
    Ok(Line::<Session>::new(Address::parse(address)?, waits))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adresser() {
        let read = |text: &str| Address::parse(text).map(|a| (a.host, a.port, a.stream, a.password, a.latency.as_millis())).map_err(|e| e.to_string());
        let plain = |host: &str| Ok((host.to_owned(), 9000, String::new(), String::new(), 120));
        assert_eq!((read("srt://dator:9000"), read("SRT://[::1]:9000/?mode=caller")), (plain("dator"), plain("::1")));
        assert_eq!(
            read("srt://a:9000?streamid=#!::r=kanal%201,m=request&passphrase=ett+l%C3%A5ngt&latency=800"),
            Ok(("a".into(), 9000, "#!::r=kanal 1,m=request".into(), "ett+långt".into(), 800))
        );
        assert_eq!(read("srt://a:1?latency=250000").unwrap().4, 250);
        for wrong in ["srt://a", "srt://a:0", "srt://:9000", "srt://a:1?mode=listener", "srt://a:1?passphrase=kort", "srt://a:1?pbkeylen=17", "srt://a:1?latency=x"] {
            assert!(read(wrong).is_err(), "{wrong}");
        }
        assert!(is_srt(" SRT://a") && !is_srt("srtå://"));
    }
}
