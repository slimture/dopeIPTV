//! RTSP 1.0 (RFC 2326). Everything goes on the same connection when the server supports it, otherwise
//! with UDP on the side. In `rtsps` the whole connection is encrypted. The pictures and the sound are
//! repacked as MPEG-TS, so that the rest of the player notices no difference.
use super::error::{Error, Kind};
use super::http::{Client, Transport, tunnel};
use super::rtp::{self, Order, Packet, Report};
use super::socket::{Socket, Stream};
use super::login::Login;
use super::line::{self, Direct, Line};
use super::{udp, wait::source};
use crate::demux::ts_write::TsWriter;
use message::{Address, Item, Message, join};
use sdp::Media;
use std::collections::VecDeque;
use std::net::{IpAddr, SocketAddr, UdpSocket};
use std::time::{Duration, Instant};
use unpack::{Frame, Unpack};

mod message;
mod sdp;
mod unpack;

pub(crate) use unpack::sound as aac_header;

const MAX_REDIRECTS: usize = 5;
/// If the server says nothing else, it forgets us after a minute.
const USUAL_TIMEOUT: u64 = 60;
/// How often we report that we are listening.
const REPORTS: Duration = Duration::from_secs(5);
/// This much we collect at the start. The server sends in real time, so without it pictures arrive
/// too late. Meanwhile we have time to learn how picture and sound belong together.
const HOLD: Duration = Duration::from_millis(300);
/// How long we wait for more when the film should be over.
const ENDING: Duration = Duration::from_millis(1500);
const MOST_HELD: usize = 2000;
/// The times start here, so that they do not go below zero.
const ZERO: i64 = 10 * 90_000;
/// Errors in the pace larger than this are corrected. More than `NONSENSE` is a broken clock.
const APART: i64 = 3600;
const NONSENSE: i64 = 60 * 90_000;
/// This is how often the tables come in the stream.
const TABLES: usize = 100;
/// This many packets are read after the goodbye, if the server keeps sending anyway.
const MOST_LEFT: usize = 100_000;

struct Track {
    unpack: Unpack,
    order: Order,
    payload: u8,
    clock: i64,
    /// The latest time, and the same time without wrapping around.
    last: Option<u32>,
    long: i64,
    /// The time `long` in the stream we make is `long` times the clock, plus this.
    shift: Option<i64>,
    /// The server's clock, and what `long` was at that moment.
    clocked: Option<(i64, i64)>,
    /// Where playback starts, according to the server.
    start: Option<u32>,
    url: String,
    udp: Option<Pair>,
    bye: bool,
}

/// The content and the reports, and where our reports go.
struct Pair {
    data: UdpSocket,
    reports: UdpSocket,
    to: Option<SocketAddr>,
    from: Vec<IpAddr>,
}

/// The way to the server.
enum Way {
    Plain(Socket),
    Secure(Box<dyn Stream>),
}

impl Way {
    fn stream(&mut self) -> &mut dyn Stream {
        match self {
            Self::Plain(socket) => socket,
            Self::Secure(stream) => &mut **stream,
        }
    }
}

struct Session {
    way: Way,
    input: Vec<u8>,
    /// How much of `input` is parsed.
    at: usize,
    address: Address,
    agent: String,
    login: Option<Login>,
    id: Option<String>,
    count: u32,
    tracks: Vec<Track>,
    writer: TsWriter,
    written: usize,
    /// Finished pictures and sounds that wait for the clocks to become known.
    held: Option<(Instant, Vec<(usize, Frame, i64)>)>,
    out: VecDeque<u8>,
    /// The connection is gone. Told when `out` has been read.
    gone: Option<Error>,
    alive: Duration,
    next_alive: Instant,
    next_report: Instant,
    /// How much longer it may be silent.
    left: Duration,
    /// The length of the film, if it has one, where we started in it and the latest time.
    length: Option<f64>,
    from: f64,
    latest: i64,
}

impl Drop for Session {
    fn drop(&mut self) {
        if self.id.is_some() {
            let text = self.compose("TEARDOWN", &self.address.text(), "");
            match &mut self.way {
                Way::Plain(socket) => socket.farewell(text.as_bytes()),
                // Only works when nothing is interrupted. Otherwise it is enough that it is closed.
                Way::Secure(stream) => drop(stream.write_all(text.as_bytes(), Instant::now())),
            }
        }
    }
}

impl line::Session for Session {
    type Address = Address;
    const SCHEME: &'static str = "RTSP";

    fn host(address: &Address) -> &str {
        &address.url.host
    }

    fn open(client: &mut Client, address: &Address, from: f64) -> Result<Self, Error> {
        let mut address = address.clone();
        for _ in 0..=MAX_REDIRECTS {
            let mut session = Self::connect(client, &address, from)?;
            let answer = session.ask(client, "DESCRIBE", &address.text(), "Accept: application/sdp\r\n")?;
            if (300..400).contains(&answer.status) {
                let to = answer.get("Location").ok_or(Kind::Malformed("a redirect without a target"))?;
                let to = Address::parse(&join(&address.text(), to))?;
                // The password does not follow along to another host.
                let home = to.url.same_place(&address.url);
                address = Address { user: to.user.or(address.user.filter(|_| home)), url: to.url };
                continue;
            }
            session.start(client, answer)?;
            return Ok(session);
        }
        Err(Kind::Redirects.into())
    }

    /// Zero when the film is over.
    fn read(&mut self, client: &Client, out: &mut [u8]) -> Result<usize, Error> {
        loop {
            self.release(false);
            if !self.out.is_empty() {
                let count = out.len().min(self.out.len());
                out.iter_mut().zip(self.out.drain(..count)).for_each(|(to, from)| *to = from);
                return Ok(count);
            }
            if let Some(error) = self.gone.take() {
                return Err(error);
            }
            if !self.tracks.is_empty() && self.tracks.iter().all(|t| t.bye) {
                self.rest()?;
                self.release(true);
                match () {
                    _ if !self.out.is_empty() => continue,
                    _ if self.length.is_some() => return Ok(0),
                    _ => return Err(Kind::Closed.into()),
                }
            }
            self.pump(client)?;
        }
    }

    fn streams(&self) -> Vec<(u8, Vec<u8>)> {
        self.tracks.iter().map(|t| t.unpack.stream.clone()).collect()
    }

    fn position(&self) -> f64 {
        self.length.map_or(0.0, |_| self.reached())
    }
}

/// The picture, and one of the sounds: preferably in a requested language.
fn choose(media: &[Media], languages: &[String], only_sound: bool) -> Vec<(Media, Unpack)> {
    let can = |what: &str| media.iter().filter(|m| m.what == what).filter_map(|m| Some((m.clone(), Unpack::new(m)?))).collect::<Vec<_>>();
    let (mut pictures, mut sounds) = (can("video"), can("audio"));
    let rank = |m: &Media| {
        let own = m.language.as_deref().unwrap_or("");
        languages.iter().position(|l| crate::player::tracks::same_language(l, own)).unwrap_or(languages.len())
    };
    sounds.sort_by_key(|s| rank(&s.0));
    // In a transport stream the sound is inside the picture.
    let apart = only_sound && sounds.iter().any(|s| !s.1.is_ts()) && !pictures.iter().any(|p| p.1.is_ts());
    pictures.truncate(if apart { 0 } else { 1 });
    if !pictures.iter().any(|p| p.1.is_ts()) {
        pictures.extend(sounds.into_iter().find(|s| !s.1.is_ts() || media.len() == 1));
    }
    pictures
}

impl Session {
    fn connect(client: &Client, address: &Address, from: f64) -> Result<Self, Error> {
        let options = &client.options;
        let deadline = Instant::now() + options.connect_timeout;
        let way = options.proxy.as_ref().unwrap_or(&address.url);
        let mut socket = Socket::connect(&way.host, way.port, client.cancel(), deadline)?;
        if let Some(proxy) = &options.proxy {
            tunnel(&mut socket, proxy, &address.url, deadline)?;
        }
        let way = if address.url.https { Way::Secure(options.tls.connect(socket, &address.url.host, deadline)?) } else { Way::Plain(socket) };
        let now = Instant::now();
        Ok(Self {
            way, input: Vec::new(), at: 0, address: address.clone(), agent: options.user_agent.chars().filter(|c| !c.is_control()).collect(),
            login: None, id: None, count: 0, tracks: Vec::new(), writer: TsWriter::new(Vec::new()), written: 0, held: None, out: VecDeque::new(), gone: None,
            alive: Duration::from_secs(USUAL_TIMEOUT / 2), next_alive: now, next_report: now, left: options.response_timeout, length: None,
            from, latest: ZERO,
        })
    }

    fn compose(&mut self, method: &str, uri: &str, more: &str) -> String {
        self.count += 1;
        let mut text = format!("{method} {uri} RTSP/1.0\r\nCSeq: {}\r\nUser-Agent: {}\r\n", self.count, self.agent);
        if let Some(id) = &self.id {
            text += &format!("Session: {id}\r\n");
        }
        if let Some((login, user)) = self.login.as_mut().zip(self.address.user.as_ref()) {
            text += &format!("Authorization: {}\r\n", login.line(&user.0, &user.1, method, uri));
        }
        text + more + "\r\n"
    }

    /// Asks and waits for the answer. What comes in between is handled.
    fn ask(&mut self, client: &Client, method: &str, uri: &str, more: &str) -> Result<Message, Error> {
        let mut tries = 0;
        loop {
            let text = self.compose(method, uri, more);
            let deadline = Instant::now() + client.options.response_timeout;
            self.way.stream().write_all(text.as_bytes(), deadline)?;
            let answer = loop {
                if Instant::now() >= deadline {
                    return Err(Kind::Timeout.into()); // Other things can keep coming forever.
                }
                match self.item()? {
                    Some(Item::Message(m)) if m.status == 0 => self.decline(&m, deadline)?,
                    // Servers that forget the number still answer in order.
                    Some(Item::Message(m)) if m.get("CSeq").is_none_or(|n| n == self.count.to_string()) => break m,
                    Some(Item::Message(_)) => {}
                    Some(Item::Data(channel, data)) => self.data(channel, &data),
                    None => self.fill(deadline)?,
                }
            };
            tries += 1;
            match answer.status {
                200..=399 => return Ok(answer),
                401 if tries < 3 && self.address.user.is_some() => {
                    self.login = Login::asked(answer.all("WWW-Authenticate"));
                    if self.login.is_none() {
                        return Err(Kind::Unsupported("the server's way of logging in").into());
                    }
                }
                code => return Err(Kind::Status { code, retry_after: None }.into()),
            }
        }
    }

    /// The server may ask what it wants, but we support none of it.
    fn decline(&mut self, message: &Message, deadline: Instant) -> Result<(), Error> {
        let number = message.get("CSeq").unwrap_or("0").to_owned();
        self.way.stream().write_all(format!("RTSP/1.0 501 Not Implemented\r\nCSeq: {number}\r\n\r\n").as_bytes(), deadline)
    }

    fn item(&mut self) -> Result<Option<Item>, Error> {
        let Some((item, size)) = message::next(&self.input[self.at..])? else { return Ok(None) };
        self.at += size;
        Ok(Some(item))
    }

    fn fill(&mut self, deadline: Instant) -> Result<(), Error> {
        self.input.drain(..self.at);
        self.at = 0;
        let old = self.input.len();
        self.input.resize(old + (64 << 10), 0);
        let result = self.way.stream().read(&mut self.input[old..], deadline);
        self.input.truncate(old + *result.as_ref().unwrap_or(&0));
        if result? == 0 { Err(Kind::Closed.into()) } else { Ok(()) }
    }

    /// Chooses streams and starts them.
    fn start(&mut self, client: &Client, described: Message) -> Result<(), Error> {
        let sdp = sdp::parse(&described.body)?;
        let own = self.address.text();
        let base = described.get("Content-Base").or(described.get("Content-Location")).unwrap_or(&own);
        let base = join(&own, if message::split(base).is_some() { base } else { "" });
        let whole = join(&base, sdp.control.as_deref().unwrap_or(""));
        self.length = sdp.length;
        let chosen = choose(&sdp.media, &client.options.languages, client.options.only_sound);
        if chosen.is_empty() {
            return Err(Kind::Unsupported("the stream's format").into());
        }
        let no_udp = if client.options.proxy.is_some() {
            Some("the server only sends over UDP, which does not go through a proxy")
        } else if matches!(self.way, Way::Secure(_)) {
            Some("the server only sends over UDP, which is not encrypted")
        } else {
            (client.options.rtsp == Transport::Tcp).then_some("the server only sends over UDP, and TCP is chosen")
        };
        let mut with_udp = client.options.rtsp == Transport::Udp;
        if with_udp && let Some(why) = no_udp {
            return Err(Kind::Unsupported(why).into());
        }
        for (at, (media, unpack)) in chosen.into_iter().enumerate() {
            let url = join(&base, media.control.as_deref().unwrap_or(""));
            let pair = loop {
                if with_udp {
                    break Some(self.set_up_udp(client, &url)?);
                }
                let wish = format!("Transport: RTP/AVP/TCP;unicast;interleaved={}-{}\r\n", 2 * at, 2 * at + 1);
                match self.ask(client, "SETUP", &url, &wish) {
                    Ok(answer) => {
                        self.remember(&answer);
                        let got = answer.get("Transport").unwrap_or("").to_ascii_lowercase();
                        let channel = got.split(';').find_map(|p| p.trim().strip_prefix("interleaved=")?.split('-').next()?.parse::<usize>().ok());
                        if !got.contains("tcp") || channel.is_some_and(|c| c != 2 * at) {
                            return Err(Kind::Malformed("the server's way of sending").into());
                        }
                        break None;
                    }
                    Err(Error { kind: Kind::Status { code: 461, .. }, .. }) if at == 0 => {
                        if let Some(why) = no_udp {
                            return Err(Kind::Unsupported(why).into());
                        }
                        with_udp = true;
                    }
                    Err(error) => return Err(error),
                }
            };
            self.tracks.push(Track {
                unpack, order: Order::default(), payload: media.payload, clock: media.clock.into(), last: None, long: 0, shift: None, clocked: None,
                start: None, url, udp: pair, bye: false,
            });
        }
        self.writer = TsWriter::new(self.tracks.iter().map(|t| t.unpack.stream.clone()).collect());
        let answer = self.ask(client, "PLAY", &whole, &format!("Range: npt={:.3}-\r\n", self.from))?;
        if answer.status >= 300 {
            return Err(Kind::Status { code: answer.status, retry_after: None }.into());
        }
        self.starts(answer.get("RTP-Info").unwrap_or(""));
        let now = Instant::now();
        (self.next_alive, self.next_report, self.left) = (now + self.alive, now + REPORTS, client.options.response_timeout);
        Ok(())
    }

    fn remember(&mut self, answer: &Message) {
        let Some(line) = answer.get("Session") else { return };
        let mut parts = line.split(';').map(str::trim);
        self.id = parts.next().map(str::to_owned).filter(|id| !id.is_empty());
        let timeout = parts.find_map(|p| p.strip_prefix("timeout=")?.trim().parse::<u64>().ok()).unwrap_or(USUAL_TIMEOUT);
        self.alive = Duration::from_secs(timeout.clamp(4, 600) / 2);
    }

    fn set_up_udp(&mut self, client: &Client, url: &str) -> Result<Pair, Error> {
        let peer = if let Way::Plain(socket) = &self.way { socket.peer() } else { None }.ok_or(Kind::Closed)?;
        let any = SocketAddr::new(if peer.is_ipv4() { IpAddr::from([0; 4]) } else { IpAddr::from([0u16; 8]) }, 0);
        // The content must have an even port, and the reports the next one.
        let pair = (0..50).find_map(|_| {
            let data = udp::bind(any).ok()?;
            let port = data.local_addr().ok()?.port();
            let reports = udp::bind(SocketAddr::new(any.ip(), port.checked_add(1)?)).ok()?;
            port.is_multiple_of(2).then_some((data, reports, port))
        });
        let (data, reports, port) = pair.ok_or(Kind::Io(std::io::ErrorKind::AddrInUse))?;
        let answer = self.ask(client, "SETUP", url, &format!("Transport: RTP/AVP;unicast;client_port={port}-{}\r\n", port + 1))?;
        self.remember(&answer);
        let got = answer.get("Transport").unwrap_or("");
        let part = |name: &str| got.split(';').find_map(|p| p.trim().strip_prefix(name));
        let ports: Vec<u16> = part("server_port=").unwrap_or("").split('-').filter_map(|p| p.parse().ok()).collect();
        if let Some(&first) = ports.first() {
            // Opens the way in through our router. Only to the host we are already talking to.
            let _ = data.send_to(&[0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], SocketAddr::new(peer.ip(), first));
        }
        let to = ports.get(1).map(|&p| SocketAddr::new(peer.ip(), p));
        let from = [Some(peer.ip()), part("source=").and_then(|s| s.parse().ok())].into_iter().flatten().collect();
        Ok(Pair { data, reports, to, from })
    }

    /// `url=...;seq=1;rtptime=2,url=...`: the time where each stream starts.
    fn starts(&mut self, info: &str) {
        let parts: Vec<(&str, Option<u32>)> = info
            .split("url=")
            .skip(1)
            .map(|p| (p.split(';').next().unwrap_or(""), p.split(';').find_map(|v| v.trim().trim_end_matches(',').strip_prefix("rtptime=")?.parse().ok())))
            .collect();
        let count = self.tracks.len();
        for (at, track) in self.tracks.iter_mut().enumerate() {
            let own = |p: &&(&str, _)| p.0 == track.url || !p.0.is_empty() && track.url.ends_with(p.0);
            let found = parts.iter().find(own).or(parts.get(at).filter(|_| parts.len() == count));
            track.start = found.and_then(|p| p.1);
        }
    }

    /// Waits for the next thing to arrive, and keeps the server alive.
    fn pump(&mut self, client: &Client) -> Result<(), Error> {
        let now = Instant::now();
        let soon = now + client.options.response_timeout;
        if now >= self.next_alive {
            self.next_alive = now + self.alive;
            let text = self.compose("OPTIONS", &self.address.text(), "");
            self.way.stream().write_all(text.as_bytes(), soon)?;
        }
        if now >= self.next_report {
            self.next_report = now + REPORTS;
            let report = rtp::listening();
            for at in 0..self.tracks.len() {
                match &self.tracks[at].udp {
                    Some(pair) => drop(pair.to.map(|to| pair.reports.send_to(&report, to))),
                    None => {
                        let head = [b'$', 2 * at as u8 + 1, 0, report.len() as u8];
                        self.way.stream().write_all(&[&head, &report[..]].concat(), soon)?;
                    }
                }
            }
        }
        let held = self.held.as_ref().map(|h| h.0);
        let due = self.tracks.iter().filter_map(|t| t.order.due());
        let deadline = due.chain(held).chain([self.next_alive, self.next_report, now + self.left]).min().unwrap_or(soon);
        if self.ending() {
            self.left = self.left.min(ENDING);
        }
        let deadline = deadline.min(now + self.left);
        let mut until = deadline;
        if let Way::Plain(socket) = &self.way {
            let mut sources = vec![socket.source()];
            for pair in self.tracks.iter().filter_map(|t| t.udp.as_ref()) {
                sources.extend([source(&pair.data), source(&pair.reports)]);
            }
            client.cancel().wait_any(&sources, deadline)?;
            until = Instant::now();
        }
        // When encrypted, something may already be unpacked, so then the read itself waits.
        let filled = self.fill(until);
        // Only the time we wait counts, not when the player is full.
        self.left = self.left.saturating_sub(now.elapsed());
        match filled {
            Err(error) if error.kind != Kind::Timeout => {
                if self.tracks.iter().any(|t| t.udp.is_some()) {
                    self.rest()?;
                    self.release(true);
                }
                // Some servers just close when the film is over.
                if error.kind == Kind::Closed && self.ending() {
                    return self.end();
                }
                if self.out.is_empty() {
                    return Err(error);
                }
                self.gone = Some(error);
                return Ok(());
            }
            _ => {}
        }
        let mut heard = false;
        while let Some(item) = self.item()? {
            match item {
                Item::Data(channel, data) => {
                    heard |= channel % 2 == 0;
                    self.data(channel, &data);
                }
                Item::Message(m) if m.status == 0 => self.decline(&m, soon)?,
                // The server no longer recognizes us.
                Item::Message(m) if m.status == 454 => return Err(Kind::Closed.into()),
                Item::Message(_) => {}
            }
        }
        let mut packet = Vec::new();
        for at in 0..self.tracks.len() {
            for kind in 0..2 {
                for _ in 0..256 {
                    let Some(pair) = &self.tracks[at].udp else { break };
                    let Some(from) = udp::receive(if kind == 0 { &pair.data } else { &pair.reports }, &mut packet)? else { break };
                    if pair.from.contains(&from.ip()) {
                        heard |= kind == 0;
                        self.data((2 * at + kind) as u8, &packet);
                    }
                }
            }
            self.deliver(at, Instant::now());
        }
        if heard {
            self.left = client.options.silence;
        } else if self.left.is_zero() && self.ending() {
            return self.end();
        } else if self.left.is_zero() {
            return Err(Kind::Timeout.into());
        }
        Ok(())
    }

    /// Have we reached the end of the film? Not all servers tell.
    fn ending(&self) -> bool {
        self.length.is_some_and(|l| self.reached() > l - 1.0)
    }

    fn end(&mut self) -> Result<(), Error> {
        self.tracks.iter_mut().for_each(|t| t.bye = true);
        Ok(())
    }

    fn data(&mut self, channel: u8, data: &[u8]) {
        let at = usize::from(channel / 2);
        let Some(track) = self.tracks.get_mut(at) else { return };
        if channel % 2 == 0 {
            if let Some(packet) = Packet::parse(data).filter(|p| p.kind == track.payload) {
                track.order.push(packet, Instant::now());
                self.deliver(at, Instant::now());
            }
            return;
        }
        for report in rtp::reports(data) {
            match report {
                Report::Bye => track.bye = true,
                Report::Clock(clock, time) => {
                    let long = track.last.map_or(0, |last| track.long + i64::from(time.wrapping_sub(last) as i32));
                    if track.last.is_none() {
                        track.last = Some(time);
                    }
                    track.clocked = Some((clock, long));
                }
            }
        }
        if channel % 2 == 1 {
            self.align();
        }
    }

    /// The last of it. The goodbye comes on a port of its own, and may be read before the pictures that
    /// are waiting when the computer is busy. After it no gap is worth waiting for.
    fn rest(&mut self) -> Result<(), Error> {
        let mut packet = Vec::new();
        for at in 0..self.tracks.len() {
            for kind in 0..2 {
                for _ in 0..MOST_LEFT {
                    let Some(pair) = &self.tracks[at].udp else { break };
                    let Some(from) = udp::receive(if kind == 0 { &pair.data } else { &pair.reports }, &mut packet)? else { break };
                    if pair.from.contains(&from.ip()) {
                        self.data((2 * at + kind) as u8, &packet);
                    }
                }
            }
            self.deliver(at, Instant::now() + rtp::PATIENCE);
        }
        Ok(())
    }

    /// `now`: what has waited too long by then is handed out, even if something is missing before it.
    fn deliver(&mut self, at: usize, now: Instant) {
        let mut frames = Vec::new();
        let track = &mut self.tracks[at];
        while let Some((packet, lost)) = track.order.pop(now) {
            let mut given = Vec::new();
            track.unpack.push(&packet, lost, &mut given);
            for frame in given {
                if let Some(time) = frame.time {
                    track.long += track.last.map_or(0, |last| i64::from(time.wrapping_sub(last) as i32));
                    track.last = Some(time);
                }
                frames.push((at, frame, track.long));
            }
        }
        if frames.is_empty() {
            return;
        }
        if track.unpack.is_ts() {
            frames.into_iter().for_each(|f| self.out.extend(f.1.data));
            return;
        }
        if track.shift.is_none() {
            let begun = self.tracks.iter().any(|t| t.shift.is_some());
            let (_, held) = self.held.get_or_insert_with(|| (Instant::now() + if begun { Duration::ZERO } else { HOLD }, Vec::new()));
            if held.len() < MOST_HELD {
                held.extend(frames);
            }
        } else if let Some((_, held)) = &mut self.held {
            held.extend(frames);
        } else {
            frames.into_iter().for_each(|(at, frame, long)| self.write(at, frame, long));
        }
    }

    /// Hands out what was waiting when the clocks are known, or when the time is up.
    fn release(&mut self, end: bool) {
        let Some((until, held)) = &self.held else { return };
        let first = |at: usize| held.iter().find(|h| h.0 == at).map(|h| h.2);
        let tracks = || self.tracks.iter().enumerate();
        let enough = |(at, t): (usize, &Track)| first(at).is_some_and(|f| (t.long - f) * 1000 >= t.clock * HOLD.as_millis() as i64);
        if !end && Instant::now() < *until && !tracks().all(enough) {
            return;
        }
        // The start that the server states must be close to what arrived.
        let start = |(at, t): (usize, &Track)| {
            let first = first(at)?;
            let ahead = i64::from(t.last?.wrapping_sub(t.start?) as i32) - (t.long - first);
            (ahead.abs() < 10 * t.clock).then_some(ZERO - (first - ahead) * 90_000 / t.clock)
        };
        let clocked = |(_, t): (usize, &Track)| t.clocked.map(|(clock, long)| clock - long * 90_000 / t.clock);
        let arrived = |at: usize| first(at).is_some();
        let known = tracks().all(|(at, t)| t.start.is_some() && (t.shift.is_some() || !arrived(at) || start((at, t)).is_some()));
        let clocks: Vec<i64> = tracks().filter_map(clocked).collect();
        let shifts: Vec<i64> = if known {
            tracks().map(|t| start(t).unwrap_or(i64::MIN)).collect()
        } else if clocks.len() == self.tracks.len() && tracks().all(|(at, t)| arrived(at) && t.shift.is_none()) {
            // What came first ends up at zero.
            let least = tracks().zip(&clocks).filter_map(|((at, t), c)| Some(first(at)? * 90_000 / t.clock + c)).min().unwrap_or(0);
            clocks.iter().map(|c| c - least + ZERO).collect()
        } else if self.tracks.len() == 1 || end || Instant::now() >= *until {
            // Nobody knows, so what arrived at the same time belongs together.
            let now = tracks().filter_map(|(_, t)| Some(t.long * 90_000 / t.clock + t.shift?)).max().unwrap_or(ZERO);
            tracks().map(|(at, t)| t.shift.or(first(at).map(|f| now - f * 90_000 / t.clock)).unwrap_or(i64::MIN)).collect()
        } else {
            return;
        };
        for (track, shift) in self.tracks.iter_mut().zip(shifts) {
            track.shift = track.shift.or(Some(shift).filter(|s| *s != i64::MIN));
        }
        let (_, held) = self.held.take().unwrap();
        held.into_iter().for_each(|(at, frame, long)| self.write(at, frame, long));
        self.align();
    }

    /// Corrects the sound by the server's clock, when it is known for all.
    fn align(&mut self) {
        let wrong = |t: &Track| {
            let (clock, long) = t.clocked?;
            Some(long * 90_000 / t.clock + t.shift? - clock)
        };
        let Some((first, others)) = self.tracks.split_first_mut() else { return };
        let Some(base) = wrong(first) else { return };
        for track in others {
            let Some(error) = wrong(track).map(|w| w - base) else { continue };
            if (APART..NONSENSE).contains(&error.abs()) {
                track.shift = track.shift.map(|s| s - error);
            }
        }
    }

    fn reached(&self) -> f64 {
        self.from + (self.latest - ZERO) as f64 / 90_000.0
    }

    fn write(&mut self, at: usize, frame: Frame, long: i64) {
        let track = &self.tracks[at];
        let mut out = Vec::new();
        if self.written.is_multiple_of(TABLES) {
            self.writer.tables(&mut out);
        }
        self.written += 1;
        if frame.lost {
            self.writer.lost(at, &mut out);
        }
        let time = frame.time.map(|_| long * 90_000 / track.clock + track.shift.unwrap_or(ZERO));
        self.latest = time.unwrap_or(0).max(self.latest);
        self.writer.packet(at, time.map(|t| t.rem_euclid(1 << 33) as u64), &frame.data, &mut out);
        self.out.extend(out);
    }
}

/// Is it such an address?
pub fn is_rtsp(address: &str) -> bool {
    message::split(address).is_some()
}

pub fn new(address: &str, waits: f32) -> Result<impl Direct + use<>, Error> {
    Ok(Line::<Session>::new(Address::parse(address)?, waits))
}
