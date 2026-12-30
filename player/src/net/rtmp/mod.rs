//! RTMP and RTMPS, for watching. Written from Adobe's open specification (1.0) and the extension
//! "Enhanced RTMP", no code copied. The sound and the picture are the same as in an FLV file, so they
//! are passed on as one.
use super::error::{Cause, Error, Kind};
use super::http::{Client, tunnel};
use super::line::{self, Direct, Line};
use super::socket::{Socket, Stream};
use super::url::Url;
use amf::Value;
use chunks::{Message, Reader};
use std::time::{Duration, Instant};

mod amf;
mod chunks;

const HANDSHAKE: usize = 1536;
/// This much the server may send before it wants to hear from us.
const WINDOW: u32 = 2_500_000;
const MAX_REDIRECTS: usize = 5;
/// The live stream, or the film if it is not one.
const LIVE_OR_FILM: f64 = -2000.0;
/// This much we want the server to keep buffered for us, in milliseconds.
const AHEAD: u32 = 3000;
/// Each sound and picture in FLV has this much before it, and the file this.
const TAG: usize = 11;
const FLV: [u8; 13] = [b'F', b'L', b'V', 1, 5, 0, 0, 0, 9, 0, 0, 0, 0];

#[derive(Clone)]
pub struct Address {
    /// The host and the port. `https` is RTMPS.
    url: Url,
    app: String,
    stream: String,
    /// What the server is told about the address, and our own lines such as `swfUrl`.
    own: Vec<(&'static str, String)>,
}

impl Address {
    /// `rtmp://host/app/stream`, and then perhaps `name=value` with spaces between.
    fn parse(text: &str) -> Result<Self, Error> {
        let bad = |why| Error::from(Kind::Address(why));
        let mut words = text.split_whitespace();
        let (scheme, rest) = words.next().and_then(|w| w.split_once("://")).ok_or(bad("the protocol is missing"))?;
        let secure = scheme.eq_ignore_ascii_case("rtmps");
        let (place, path) = rest.split_at(rest.find(['/', '?']).unwrap_or(rest.len()));
        let mut url = Url::parse(&format!("http{}://{place}/", if secure { "s" } else { "" }))?;
        let port = place.rsplit(['@', ']']).next().unwrap_or("").rsplit_once(':').is_some_and(|p| !p.1.is_empty());
        if !port && !secure {
            url.port = 1935;
        }
        url.auth = None;
        let path = path.strip_prefix('/').unwrap_or(path);
        // The app is one or two parts: `app/stream` or `app/place/stream`.
        let plain = path.split('?').next().unwrap_or("");
        let slashes: Vec<usize> = plain.match_indices('/').map(|m| m.0).collect();
        let cut = match slashes[..] {
            [] => plain.len(),
            [one] => one,
            [one, two, ..] => if plain[one..two].contains(':') || path.starts_with("ondemand/") { one } else { two },
        };
        let (app, stream) = (path[..cut].to_owned(), path[cut..].trim_start_matches('/').to_owned());
        let mut this = Self { url, app, stream: named(&stream), own: Vec::new() };
        for (name, value) in words.filter_map(|w| w.split_once('=')) {
            match name {
                "app" => this.app = value.to_owned(),
                "playpath" => this.stream = value.to_owned(),
                "tcUrl" => this.own.push(("tcUrl", value.to_owned())),
                "swfUrl" | "swfVfy" => this.own.push(("swfUrl", value.to_owned())),
                "pageUrl" => this.own.push(("pageUrl", value.to_owned())),
                "flashVer" => this.own.push(("flashVer", value.to_owned())),
                _ => {}
            }
        }
        if [&this.app, &this.stream].iter().any(|t| t.len() > 4096) {
            return Err(bad("too long"));
        }
        Ok(this)
    }

    /// What the server recognizes the place by.
    fn place(&self) -> String {
        if let Some((_, own)) = self.own.iter().find(|o| o.0 == "tcUrl") {
            return own.clone();
        }
        let host = self.url.with_port();
        let usual = if self.url.https { ":443" } else { ":1935" };
        format!("rtmp{}://{}/{}", if self.url.https { "s" } else { "" }, host.strip_suffix(usual).unwrap_or(&host), self.app)
    }
}

/// Films have another name for the server than in the address.
fn named(stream: &str) -> String {
    let (name, query) = stream.split_at(stream.find('?').unwrap_or(stream.len()));
    match name.rsplit_once('.').map(|(before, end)| (before, end.to_ascii_lowercase())) {
        Some((before, end)) if end == "flv" => format!("{before}{query}"),
        Some((_, end)) if matches!(&end[..], "mp4" | "f4v" | "mov") && !name.contains(':') => format!("mp4:{stream}"),
        _ => stream.to_owned(),
    }
}

struct Session {
    stream: Box<dyn Stream>,
    reader: Reader,
    input: Vec<u8>,
    at: usize,
    /// How much has arrived, how much we have reported, and how often the server wants to know.
    taken: u32,
    told: u32,
    window: u32,
    /// Sound, pictures and texts, as in an FLV file.
    ready: Vec<u8>,
    given: usize,
    /// How long it has been silent while we waited, and whether anything has arrived yet.
    quiet: Duration,
    begun: bool,
    /// It is a film with a length, and how far we have come, in milliseconds.
    film: bool,
    latest: u32,
    over: bool,
}

/// What the server thought of a command.
struct Reply {
    values: Vec<Value>,
}

impl Reply {
    fn name(&self) -> &str {
        self.values.first().and_then(Value::str).unwrap_or("")
    }

    fn info(&self) -> &Value {
        self.values.get(3).unwrap_or(&Value::Null)
    }

    fn code(&self) -> &str {
        self.info().get("code").and_then(Value::str).unwrap_or("")
    }

    /// The error, with what the server itself says about it.
    fn error(&self) -> Error {
        let about = self.info().get("description").and_then(Value::str).unwrap_or("");
        let status = match self.code().rsplit('.').next().unwrap_or("") {
            "StreamNotFound" | "InvalidApp" | "UnpublishNotify" => 404,
            "Rejected" | "Denied" => 403,
            _ => 500,
        };
        Error::from(Kind::Status { code: status, retry_after: None }).because(Cause::from_page(about.as_bytes()))
    }
}

impl line::Session for Session {
    type Address = Address;
    const SCHEME: &'static str = "RTMP";

    fn host(address: &Address) -> &str {
        &address.url.host
    }

    fn open(client: &mut Client, address: &Address, from: f64) -> Result<Self, Error> {
        let mut address = address.clone();
        for _ in 0..=MAX_REDIRECTS {
            let mut session = Self::connect(client, &address)?;
            let Some(to) = session.begin(client, &address, from)? else { return Ok(session) };
            let own = std::mem::take(&mut address.own);
            let new = Address::parse(&to)?;
            // If it only says which app it is, the same stream applies.
            let stream = if new.stream.is_empty() { address.stream } else { new.stream };
            address = Address { stream, own: own.into_iter().filter(|o| o.0 != "tcUrl").collect(), ..new };
        }
        Err(Kind::Redirects.into())
    }

    fn read(&mut self, client: &Client, out: &mut [u8]) -> Result<usize, Error> {
        loop {
            if self.given < self.ready.len() {
                let count = out.len().min(self.ready.len() - self.given);
                out[..count].copy_from_slice(&self.ready[self.given..self.given + count]);
                self.given += count;
                return Ok(count);
            }
            self.ready.clear();
            self.given = 0;
            if self.over {
                return if self.film { Ok(0) } else { Err(Kind::Closed.into()) };
            }
            let limit = if self.begun { client.options.silence } else { client.options.response_timeout };
            let start = Instant::now();
            let message = self.message(start + limit.saturating_sub(self.quiet));
            self.quiet += start.elapsed();
            match message {
                Ok(message) => {
                    if matches!(message.kind, chunks::SOUND | chunks::PICTURE | chunks::MANY) {
                        (self.quiet, self.begun) = (Duration::ZERO, true);
                    }
                    if let Some(reply) = self.take(message, start + client.options.response_timeout)? {
                        self.status(&reply)?;
                    }
                }
                // Some servers just close when the film is over.
                Err(error) if error.kind == Kind::Closed && self.film => self.over = true,
                Err(error) => return Err(error),
            }
            if self.quiet >= limit {
                return Err(Kind::Timeout.into());
            }
        }
    }

    fn position(&self) -> f64 {
        if self.film { f64::from(self.latest) / 1000.0 } else { 0.0 }
    }
}

impl Session {
    fn connect(client: &Client, address: &Address) -> Result<Self, Error> {
        let options = &client.options;
        let deadline = Instant::now() + options.connect_timeout;
        let way = options.proxy.as_ref().unwrap_or(&address.url);
        let mut socket = Socket::connect(&way.host, way.port, client.cancel(), deadline)?;
        if let Some(proxy) = &options.proxy {
            tunnel(&mut socket, proxy, &address.url, deadline)?;
        }
        let stream = if address.url.https { options.tls.connect(socket, &address.url.host, deadline)? } else { Box::new(socket) };
        let mut this = Self {
            stream, reader: Reader::new(), input: Vec::new(), at: 0, taken: 0, told: 0, window: WINDOW, ready: FLV.to_vec(), given: 0,
            quiet: Duration::ZERO, begun: false, film: false, latest: 0, over: false,
        };
        // Version 3, time zero and something that looks random. The server sends it back.
        let mut hello = vec![0; 1 + HANDSHAKE];
        hello[0] = 3;
        hello.iter_mut().enumerate().skip(9).for_each(|(n, b)| *b = (n * 167 >> 3) as u8);
        this.stream.write_all(&hello, deadline)?;
        while this.input.len() < 1 + HANDSHAKE {
            this.fill(deadline)?;
        }
        if this.input[0] != 3 {
            return Err(Kind::Malformed("not RTMP").into());
        }
        let theirs = this.input[1..=HANDSHAKE].to_vec();
        this.stream.write_all(&theirs, deadline)?;
        while this.input.len() < 1 + 2 * HANDSHAKE {
            this.fill(deadline)?;
        }
        this.at = 1 + 2 * HANDSHAKE;
        Ok(this)
    }

    fn fill(&mut self, deadline: Instant) -> Result<(), Error> {
        self.input.drain(..self.at);
        self.at = 0;
        let old = self.input.len();
        self.input.resize(old + (64 << 10), 0);
        let result = self.stream.read(&mut self.input[old..], deadline);
        let count = *result.as_ref().unwrap_or(&0);
        self.input.truncate(old + count);
        self.taken = self.taken.wrapping_add(count as u32);
        if result? == 0 { Err(Kind::Closed.into()) } else { Ok(()) }
    }

    /// The next complete message.
    fn message(&mut self, deadline: Instant) -> Result<Message, Error> {
        loop {
            match self.reader.next(&self.input[self.at..])? {
                Some((used, message)) => {
                    self.at += used;
                    if let Some(message) = message {
                        return Ok(message);
                    }
                }
                None => self.fill(deadline)?,
            }
        }
    }

    fn send(&mut self, id: u8, kind: u8, stream: u32, data: Vec<u8>, deadline: Instant) -> Result<(), Error> {
        self.stream.write_all(&chunks::write(id, &Message { kind, time: 0, stream, data }), deadline)
    }

    fn command(&mut self, stream: u32, values: &[Value], deadline: Instant) -> Result<(), Error> {
        let mut data = Vec::new();
        values.iter().for_each(|v| v.write(&mut data));
        self.send(if stream > 0 { 8 } else { 3 }, chunks::COMMAND, stream, data, deadline)
    }

    /// Connects to the app and starts the stream. Can give a new address instead.
    fn begin(&mut self, client: &Client, address: &Address, from: f64) -> Result<Option<String>, Error> {
        let deadline = Instant::now() + client.options.response_timeout;
        let text = |name: &str, value: &str| (name.to_owned(), Value::text(value));
        let number = |name: &str, value: f64| (name.to_owned(), Value::Number(value));
        let own = |name: &str| address.own.iter().find(|o| o.0 == name).map(|o| &o.1[..]);
        let mut about = vec![text("app", &address.app), text("flashVer", own("flashVer").unwrap_or("LNX 9,0,124,2"))];
        about.extend(["swfUrl", "pageUrl"].into_iter().filter_map(|n| Some(text(n, own(n)?))));
        let kinds = ["av01", "vp09", "hvc1", "avc1", "Opus", "ac-3", "ec-3", "mp4a", "fLaC", ".mp3"];
        about.extend([
            text("tcUrl", &address.place()),
            ("fpad".to_owned(), Value::Bool(false)),
            number("capabilities", 15.0), number("audioCodecs", 4071.0), number("videoCodecs", 252.0), number("videoFunction", 1.0), number("objectEncoding", 0.0),
            ("fourCcList".to_owned(), Value::List(kinds.map(Value::text).to_vec())),
        ]);
        self.command(0, &[Value::text("connect"), Value::Number(1.0), Value::Object(about)], deadline)?;
        let reply = self.answer(1.0, deadline)?;
        if reply.name() == "_error" {
            let to = reply.info().get("ex").and_then(|e| e.get("redirect")).and_then(Value::str);
            return if to.is_some_and(is_rtmp) { Ok(to.map(str::to_owned)) } else { Err(reply.error()) };
        }
        self.send(2, chunks::WINDOW, 0, WINDOW.to_be_bytes().to_vec(), deadline)?;
        self.command(0, &[Value::text("createStream"), Value::Number(2.0), Value::Null], deadline)?;
        let reply = self.answer(2.0, deadline)?;
        let stream = Some(reply.info()).and_then(Value::number).filter(|_| reply.name() == "_result").ok_or_else(|| reply.error())? as u32;
        let start = if from > 0.0 { from * 1000.0 } else { LIVE_OR_FILM };
        self.command(stream, &[Value::text("play"), Value::Number(3.0), Value::Null, Value::text(&address.stream), Value::Number(start)], deadline)?;
        self.send(2, chunks::EVENT, 0, [&[0, 3][..], &stream.to_be_bytes(), &AHEAD.to_be_bytes()].concat(), deadline)?;
        // Only when it starts do we know whether it exists. Some say nothing and just send.
        while !self.over {
            in_time(deadline)?;
            let message = self.message(deadline)?;
            let media = matches!(message.kind, chunks::SOUND | chunks::PICTURE | chunks::MANY);
            let reply = self.take(message, deadline)?;
            if let Some(reply) = &reply {
                self.status(reply)?;
            }
            if media || reply.is_some_and(|r| r.code() == "NetStream.Play.Start") {
                break;
            }
        }
        Ok(None)
    }

    /// The answer to the command with that number. What comes in between is handled.
    fn answer(&mut self, number: f64, deadline: Instant) -> Result<Reply, Error> {
        loop {
            in_time(deadline)?;
            let message = self.message(deadline)?;
            if let Some(reply) = self.take(message, deadline)?
                && matches!(reply.name(), "_result" | "_error")
                && reply.values.get(1).and_then(Value::number) == Some(number)
            {
                return Ok(reply);
            }
        }
    }

    /// A notice about the stream.
    fn status(&mut self, reply: &Reply) -> Result<(), Error> {
        match reply.code() {
            "NetStream.Play.Stop" | "NetStream.Play.Complete" | "NetStream.Play.UnpublishNotify" => self.over = true,
            code if code.ends_with("Failed") || code.ends_with("NotFound") || reply.info().get("level").and_then(Value::str) == Some("error") => {
                return Err(reply.error());
            }
            "NetConnection.Connect.Closed" => self.over = true,
            _ => {}
        }
        Ok(())
    }

    /// Handles a message. An answer or notice is returned.
    fn take(&mut self, message: Message, deadline: Instant) -> Result<Option<Reply>, Error> {
        if self.taken.wrapping_sub(self.told) >= self.window / 2 {
            self.told = self.taken;
            self.send(2, chunks::TAKEN, 0, self.taken.to_be_bytes().to_vec(), deadline)?;
        }
        let Message { kind, time, data, .. } = message;
        match (kind, &data[..]) {
            (chunks::WINDOW, [a, b, c, d, ..]) => self.window = u32::from_be_bytes([*a, *b, *c, *d]).max(1000),
            // Are we still here?
            (chunks::EVENT, [0, 6, rest @ ..]) => self.send(2, chunks::EVENT, 0, [&[0, 7], rest].concat(), deadline)?,
            (chunks::EVENT, [0, 1, ..]) if self.film => self.over = true,
            (chunks::SOUND | chunks::PICTURE, [_, ..]) => self.tag(kind, time, &data),
            (chunks::MANY, _) => {
                let (mut left, mut shift) = (&data[..], None);
                while let Some((head, rest)) = left.split_at_checked(TAG) {
                    let size = usize::from(head[1]) << 16 | usize::from(head[2]) << 8 | usize::from(head[3]);
                    let own = u32::from_be_bytes([head[7], head[4], head[5], head[6]]);
                    let Some(body) = rest.get(..size) else { break };
                    let shift = *shift.get_or_insert(time.wrapping_sub(own));
                    if matches!(head[0], chunks::SOUND | chunks::PICTURE) && size > 0 {
                        self.tag(head[0], own.wrapping_add(shift), body);
                    }
                    left = rest.get(size + 4..).unwrap_or(&[]);
                }
            }
            (chunks::DATA | chunks::DATA3, _) => {
                let data = if kind == chunks::DATA3 { data.get(1..).unwrap_or(&[]) } else { &data };
                let values = amf::read(data);
                if values.first().and_then(Value::str) == Some("onMetaData") {
                    let length = values.get(1).and_then(|v| v.get("duration")).and_then(Value::number);
                    self.film |= length.is_some_and(|l| l > 1.0);
                    self.tag(chunks::DATA, time, data);
                } else if values.first().and_then(Value::str) == Some("onStatus") {
                    // This is how the end of a film is announced.
                    return Ok(Some(Reply { values: vec![Value::text("onStatus"), Value::Null, Value::Null, values.into_iter().nth(1).unwrap_or(Value::Null)] }));
                }
            }
            (chunks::COMMAND | chunks::COMMAND3, _) => {
                let data = if kind == chunks::COMMAND3 { data.get(1..).unwrap_or(&[]) } else { &data };
                return Ok(Some(Reply { values: amf::read(data) }));
            }
            _ => {}
        }
        Ok(None)
    }

    /// As in a file: the kind, the length, the time, the content and the length once more.
    fn tag(&mut self, kind: u8, time: u32, data: &[u8]) {
        let [far, high, middle, low] = time.to_be_bytes();
        let size = data.len() as u32;
        self.latest = self.latest.max(time);
        self.ready.push(kind);
        self.ready.extend(&size.to_be_bytes()[1..]);
        self.ready.extend([high, middle, low, far, 0, 0, 0]);
        self.ready.extend_from_slice(data);
        self.ready.extend((size + TAG as u32).to_be_bytes());
    }
}

/// Things other than the answer can keep coming forever, and then the read never waits.
fn in_time(deadline: Instant) -> Result<(), Error> {
    if Instant::now() >= deadline { Err(Kind::Timeout.into()) } else { Ok(()) }
}

/// Is it such an address?
pub fn is_rtmp(address: &str) -> bool {
    address.trim_start().split_once("://").is_some_and(|(s, _)| s.eq_ignore_ascii_case("rtmp") || s.eq_ignore_ascii_case("rtmps"))
}

pub fn new(address: &str, waits: f32) -> Result<impl Direct + use<>, Error> {
    Ok(Line::<Session>::new(Address::parse(address)?, waits))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adresser() {
        let read = |text: &str| Address::parse(text).map(|a| (a.place(), a.stream)).map_err(|e| e.to_string());
        let right = |place: &str, stream: &str| Ok((place.to_owned(), stream.to_owned()));
        assert_eq!(read("rtmp://dator/live/kanal?token=a/b"), right("rtmp://dator/live", "kanal?token=a/b"));
        assert_eq!(read("RTMPS://dator:444/live/plats/kanal"), right("rtmps://dator:444/live/plats", "kanal"));
        assert_eq!(read("rtmp://jag:hemligt@[::1]/vod/mp4:mapp/film.mp4"), right("rtmp://[::1]/vod", "mp4:mapp/film.mp4"));
        assert_eq!((read("rtmp://a/vod/film.mp4"), read("rtmp://a/vod/film.flv?x")), (right("rtmp://a/vod", "mp4:film.mp4"), right("rtmp://a/vod", "film?x")));
        assert_eq!(read("rtmp://a:1935 app=live/x playpath=k1 swfUrl=http://b/c.swf live=1"), right("rtmp://a/live/x", "k1"));
        assert_eq!((read("rtmp://a/live"), read("rtmp://a")), (right("rtmp://a/live", ""), right("rtmp://a/", "")));
        assert!(read("rtmp://").is_err() && read("rtmp:/a").is_err() && read("").is_err());
        assert!(is_rtmp("rtmps://a") && !is_rtmp("rtmpe://a") && !is_rtmp("rtmp:"));
        assert_eq!((Address::parse("rtmp://a/b/c").unwrap().url.port, Address::parse("rtmps://a/b/c").unwrap().url.port), (1935, 443));
    }
}
