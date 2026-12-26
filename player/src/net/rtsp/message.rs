//! Frågor och svar i RTSP (RFC 2326).
use super::super::error::{Error, Kind};
use super::super::url::{Url, percent_decode};

const MAX_HEAD: usize = 64 << 10;
const MAX_BODY: usize = 1 << 20;

/// Adressen till en ström. Skrivs aldrig ut med lösenord.
#[derive(Clone)]
pub struct Address {
    /// Datorn, porten och vägen.
    pub url: Url,
    pub user: Option<(String, String)>,
}

impl Address {
    /// `text` börjar med `rtsp://`, eller `rtsps://` när allt ska vara krypterat.
    pub fn parse(text: &str) -> Result<Self, Error> {
        let (secure, rest) = split(text).ok_or(Kind::Address("det protokollet går inte"))?;
        let mut url = Url::parse(&format!("http{}://{rest}", if secure { "s" } else { "" }))?;
        let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
        let (user, place) = rest[..end].rsplit_once('@').map_or((None, &rest[..end]), |(u, p)| (Some(u), p));
        let port = place.rsplit(']').next().unwrap_or("").rsplit_once(':').is_some_and(|p| !p.1.is_empty());
        if !port {
            url.port = usual(secure);
        }
        let user = user.filter(|u| !u.is_empty()).map(|user| {
            let (name, password) = user.split_once(':').unwrap_or((user, ""));
            let plain = |text| String::from_utf8_lossy(&percent_decode(text)).into_owned();
            (plain(name), plain(password))
        });
        url.auth = None;
        if rest[end..].is_empty() {
            url.target.clear();
        }
        Ok(Self { url, user })
    }

    /// Så som den står i en fråga: utan inloggning.
    pub fn text(&self) -> String {
        let host = if self.url.host.contains(':') { format!("[{}]", self.url.host) } else { self.url.host.clone() };
        let port = if self.url.port == usual(self.url.https) { String::new() } else { format!(":{}", self.url.port) };
        format!("rtsp{}://{host}{port}{}", if self.url.https { "s" } else { "" }, self.url.target)
    }
}

fn usual(secure: bool) -> u16 {
    if secure { 322 } else { 554 }
}

/// Är det krypterat, och det som kommer efter protokollet.
pub fn split(text: &str) -> Option<(bool, &str)> {
    let (scheme, rest) = text.trim().split_once("://")?;
    let secure = scheme.eq_ignore_ascii_case("rtsps");
    (secure || scheme.eq_ignore_ascii_case("rtsp")).then_some((secure, rest))
}

/// Adressen till en ström i beskrivningen.
pub fn join(base: &str, control: &str) -> String {
    let whole = match control {
        "" | "*" => base.to_owned(),
        _ if split(control).is_some() => control.to_owned(),
        _ if base.ends_with('/') => format!("{base}{}", control.trim_start_matches('/')),
        _ => format!("{base}/{}", control.trim_start_matches('/')),
    };
    // Inget från servern får bli en ny rad i frågan.
    whole.bytes().map(|b| if b.is_ascii_graphic() { char::from(b).to_string() } else { format!("%{b:02X}") }).collect()
}

#[derive(Debug, Default)]
pub struct Message {
    /// Noll när det är servern som frågar.
    pub status: u16,
    fields: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl Message {
    pub fn get(&self, name: &str) -> Option<&str> {
        self.all(name).next()
    }

    pub fn all(&self, name: &str) -> impl Iterator<Item = &str> {
        self.fields.iter().filter(move |f| f.0.eq_ignore_ascii_case(name)).map(|f| f.1.as_str())
    }
}

/// Det som kommer på förbindelsen.
pub enum Item {
    /// Kanalens nummer, och ett paket.
    Data(u8, Vec<u8>),
    Message(Message),
}

/// Nästa hela sak i `data`, och hur många bytes den tog. `None` när mer behövs.
pub fn next(data: &[u8]) -> Result<Option<(Item, usize)>, Error> {
    let mut from = 0;
    // Skräp mellan sakerna förekommer.
    while let Some(&byte) = data.get(from)
        && byte != b'$'
        && !byte.is_ascii_uppercase()
    {
        from += 1;
    }
    let d = &data[from..];
    if let [b'$', channel, high, low, rest @ ..] = d {
        let size = usize::from(*high) << 8 | usize::from(*low);
        return Ok(rest.get(..size).map(|d| (Item::Data(*channel, d.to_vec()), from + 4 + size)));
    }
    if d.len() < 4 || d[0] == b'$' {
        return Ok(None);
    }
    let end = d.windows(4).position(|w| w == b"\r\n\r\n").map(|at| at + 4);
    let Some(end) = end.or_else(|| d.windows(2).position(|w| w == b"\n\n").map(|at| at + 2)) else {
        return if d.len() > MAX_HEAD { Err(Kind::Malformed("inte RTSP").into()) } else { Ok(None) };
    };
    let text = String::from_utf8_lossy(&d[..end]);
    let mut lines = text.lines();
    let first = lines.next().unwrap_or("");
    let status = match first.strip_prefix("RTSP/") {
        Some(rest) => rest.split_whitespace().nth(1).and_then(|c| c.parse().ok()).filter(|c| (100..1000).contains(c)),
        None => first.contains(" RTSP/").then_some(0),
    };
    let status = status.ok_or(Kind::Malformed("inte RTSP"))?;
    let fields = lines.filter_map(|l| l.split_once(':')).map(|(n, v)| (n.trim().to_owned(), v.trim().to_owned())).take(200);
    let mut message = Message { status, fields: fields.collect(), body: Vec::new() };
    let size = message.get("Content-Length").map_or(Some(0), |l| l.parse::<usize>().ok()).ok_or(Kind::Malformed("längden"))?;
    if size > MAX_BODY {
        return Err(Kind::TooLarge("beskrivningen av strömmarna").into());
    }
    let Some(body) = d.get(end..end + size) else { return Ok(None) };
    message.body = body.to_vec();
    Ok(Some((Item::Message(message), from + end + size)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adresser_utan_hemligheter() {
        let a = Address::parse("rtsp://jag:p%40ss:x@Dator/a/b?c=1").unwrap();
        assert_eq!((a.text().as_str(), a.url.port), ("rtsp://dator/a/b?c=1", 554));
        assert_eq!(a.user, Some(("jag".into(), "p@ss:x".into())));
        assert_eq!(Address::parse("RTSP://[::1]:8554").unwrap().text(), "rtsp://[::1]:8554");
        assert_eq!(Address::parse("rtsp://a:80/").unwrap().url.port, 80);
        assert!(Address::parse("rtsp://").is_err() && Address::parse("http://a").is_err());
        let safe = Address::parse("rtsps://a/b").unwrap();
        assert_eq!((safe.text().as_str(), safe.url.port), ("rtsps://a/b", 322));
        assert_eq!(join("rtsps://a/b", "rtsps://a/c"), "rtsps://a/c");
        assert_eq!(join("rtsp://a/b", "trackID=1"), "rtsp://a/b/trackID=1");
        assert_eq!(join("rtsp://a/b/", "x\r\ny"), "rtsp://a/b/x%0D%0Ay");
        assert_eq!((join("rtsp://a/b", "*"), join("rtsp://a/b", "rtsp://a/c")), ("rtsp://a/b".into(), "rtsp://a/c".into()));
    }

    #[test]
    fn delar_upp_det_som_kommer() {
        let all = b"\r\nRTSP/1.0 200 OK\r\nCSeq: 2\r\nContent-Length: 3\r\n\r\nabc$\x01\0\x02hiOPTIONS * RTSP/1.0\r\nCSeq: 9\r\n\r\n";
        let (mut at, mut seen) = (0, Vec::new());
        while let Some((item, size)) = next(&all[at..]).unwrap() {
            at += size;
            seen.push(match item {
                Item::Data(channel, d) => format!("{channel} {d:?}"),
                Item::Message(m) => format!("{} {:?} {:?}", m.status, m.get("cseq"), m.body),
            });
        }
        assert_eq!(seen, ["200 Some(\"2\") [97, 98, 99]", "1 [104, 105]", "0 Some(\"9\") []"]);
        for length in 0..all.len() {
            let _ = next(&all[..length]);
        }
        assert!(next(b"HTTP/1.1 200 OK\r\n\r\n").is_err());
    }
}
