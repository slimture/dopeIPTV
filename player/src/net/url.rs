//! Addresses (RFC 3986). They are never shown in full, see `Display`.
use super::error::{Error, Kind};
use std::fmt;

const MAX: usize = 16 << 10;

#[derive(Clone, PartialEq, Eq)]
pub struct Url {
    pub https: bool,
    /// Without brackets when it is IPv6.
    pub host: String,
    pub port: u16,
    /// Path and query, ready to send.
    pub target: String,
    /// User name and password for Basic, already encoded.
    pub auth: Option<String>,
}

/// Only protocol and host: the rest may be secret.
impl fmt::Display for Url {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "{}://{}", if self.https { "https" } else { "http" }, self.host_text())
    }
}

impl fmt::Debug for Url {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}

fn bad(why: &'static str) -> Error {
    Kind::Address(why).into()
}

/// The protocol, if the text starts with one.
fn scheme(text: &str) -> Option<(&str, &str)> {
    let (scheme, rest) = text.split_once(':')?;
    let ok = scheme.starts_with(|c: char| c.is_ascii_alphabetic())
        && scheme.chars().all(|c| c.is_ascii_alphanumeric() || "+-.".contains(c));
    ok.then_some((scheme, rest))
}

/// Is it an address, and not a file?
pub fn is_address(text: &str) -> bool {
    text.contains("://")
}

impl Url {
    pub fn parse(text: &str) -> Result<Self, Error> {
        let text = text.trim();
        if text.len() > MAX {
            return Err(bad("too long"));
        }
        let (scheme, rest) = scheme(text).ok_or(bad("the protocol is missing"))?;
        let https = match scheme.to_ascii_lowercase().as_str() {
            "http" => false,
            "https" => true,
            _ => return Err(bad("that protocol does not work")),
        };
        let rest = rest.strip_prefix("//").ok_or(bad("the host is missing"))?;
        let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
        let (authority, tail) = rest.split_at(end);
        let (user, place) = match authority.rsplit_once('@') {
            Some((user, place)) => (Some(user), place),
            None => (None, authority),
        };
        let (host, port) = match place.strip_prefix('[') {
            Some(v6) => {
                let (host, port) = v6.split_once(']').ok_or(bad("error in the host name"))?;
                host.parse::<std::net::Ipv6Addr>().map_err(|_| bad("error in the host name"))?;
                (host, if port.is_empty() { None } else { Some(port.strip_prefix(':').ok_or(bad("wrong port"))?) })
            }
            None => match place.split_once(':') {
                Some((host, port)) => (host, Some(port)),
                None => (place, None),
            },
        };
        let v6 = place.starts_with('[');
        let ok = !host.is_empty() && host.len() <= 253;
        if !ok || !v6 && !host.bytes().all(|b| b.is_ascii_alphanumeric() || b"-._".contains(&b)) {
            return Err(bad("error in the host name"));
        }
        let port = match port {
            None | Some("") => if https { 443 } else { 80 },
            // Only digits: `parse` otherwise accepts a plus sign.
            Some(port) if port.bytes().all(|b| b.is_ascii_digit()) => {
                port.parse().ok().filter(|p| *p > 0).ok_or(bad("wrong port"))?
            }
            Some(_) => return Err(bad("wrong port")),
        };
        let auth = user.filter(|u| !u.is_empty()).map(|user| {
            let mut plain = percent_decode(user);
            if !user.contains(':') {
                plain.push(b':');
            }
            base64(&plain)
        });
        let tail = tail.split('#').next().unwrap_or("");
        let (path, query) = split_query(tail);
        let path = if path.is_empty() { "/".into() } else { remove_dots(path) };
        Ok(Self { https, host: host.to_ascii_lowercase(), port, target: encode(&path, query), auth })
    }

    /// An address found in a response from this one, complete or relative.
    pub fn join(&self, reference: &str) -> Result<Self, Error> {
        let reference = reference.trim();
        if reference.len() > MAX {
            return Err(bad("too long"));
        }
        if let Some((name, rest)) = scheme(reference) {
            // `http:file` is an old form that nobody uses.
            return if rest.starts_with("//") || !name.to_ascii_lowercase().starts_with("http") {
                Self::parse(reference)
            } else {
                Err(bad("the host is missing"))
            };
        }
        if reference.starts_with("//") {
            return Self::parse(&format!("{}:{reference}", if self.https { "https" } else { "http" }));
        }
        let reference = reference.split('#').next().unwrap_or("");
        let (path, query) = split_query(reference);
        let (base, base_query) = split_query(&self.target);
        let target = if path.is_empty() {
            encode(base, query.or(base_query))
        } else if path.starts_with('/') {
            encode(&remove_dots(path), query)
        } else {
            let folder = &base[..base.rfind('/').map_or(0, |at| at + 1)];
            encode(&remove_dots(&format!("{folder}{path}")), query)
        };
        if target.len() > 3 * MAX {
            return Err(bad("too long"));
        }
        Ok(Self { target, ..self.clone() })
    }

    pub fn same_place(&self, other: &Self) -> bool {
        (self.https, &self.host, self.port) == (other.https, &other.host, other.port)
    }

    /// May the login for this one be sent to `other`? Only the same host and port, or the same host when
    /// an ordinary address has become encrypted.
    pub(super) fn trusts(&self, other: &Self) -> bool {
        self.same_place(other) || self.host == other.host && (self.https, self.port, other.https, other.port) == (false, 80, true, 443)
    }

    /// The name and the password.
    pub(super) fn user(&self) -> Option<(String, String)> {
        let plain = String::from_utf8_lossy(&decode(self.auth.as_ref()?)?).into_owned();
        plain.split_once(':').map(|(name, password)| (name.to_owned(), password.to_owned()))
    }

    fn host_text(&self) -> String {
        if self.host.contains(':') { format!("[{}]", self.host) } else { self.host.clone() }
    }

    /// As in CONNECT, where the port is always included.
    pub(super) fn with_port(&self) -> String {
        format!("{}:{}", self.host_text(), self.port)
    }

    /// As in the Host line.
    pub(super) fn host_line(&self) -> String {
        let usual = if self.https { 443 } else { 80 };
        if self.port == usual { self.host_text() } else { format!("{}:{}", self.host_text(), self.port) }
    }
}

fn split_query(text: &str) -> (&str, Option<&str>) {
    match text.split_once('?') {
        Some((path, query)) => (path, Some(query)),
        None => (text, None),
    }
}

/// Removes `.` and `..` (RFC 3986, 5.2.4).
fn remove_dots(path: &str) -> String {
    let mut out: Vec<&str> = Vec::new();
    let mut parts = path.strip_prefix('/').unwrap_or(path).split('/').peekable();
    while let Some(part) = parts.next() {
        let last = parts.peek().is_none();
        match part {
            "." | ".." => {
                if part == ".." {
                    out.pop();
                }
                if last {
                    out.push("");
                }
            }
            _ => out.push(part),
        }
    }
    format!("/{}", out.join("/"))
}

/// Characters that are not allowed in a request are rewritten. Line breaks can therefore never
/// smuggle new lines into it.
fn encode(path: &str, query: Option<&str>) -> String {
    let mut out = String::with_capacity(path.len() + query.map_or(0, |q| q.len() + 1));
    let mut add = |text: &str| {
        for byte in text.bytes() {
            if byte.is_ascii_graphic() && !b"\"<>\\^`{|}#".contains(&byte) {
                out.push(byte as char);
            } else {
                out.push_str(&format!("%{byte:02X}"));
            }
        }
    };
    add(path);
    if let Some(query) = query {
        add("?");
        add(query);
    }
    out
}

/// Base64, also with the characters used in addresses. The padding at the end is not needed.
pub fn decode(text: &str) -> Option<Vec<u8>> {
    let (mut out, mut sum, mut bits) = (Vec::new(), 0u32, 0);
    for b in text.trim_end_matches('=').bytes() {
        let value = match b {
            b'A'..=b'Z' => b - b'A',
            b'a'..=b'z' => b - b'a' + 26,
            b'0'..=b'9' => b - b'0' + 52,
            b'+' | b'-' => 62,
            b'/' | b'_' => 63,
            _ => return None,
        };
        (sum, bits) = (sum << 6 | u32::from(value), bits + 6);
        if bits >= 8 {
            bits -= 8;
            out.push((sum >> bits) as u8);
        }
    }
    Some(out)
}

pub(crate) fn percent_decode(text: &str) -> Vec<u8> {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while at < bytes.len() {
        let digit = |i: usize| bytes.get(i).and_then(|b| (*b as char).to_digit(16)).map(|d| d as u8);
        if bytes[at] == b'%' && let Some((high, low)) = digit(at + 1).zip(digit(at + 2)) {
            out.push(high << 4 | low);
            at += 3;
        } else {
            out.push(bytes[at]);
            at += 1;
        }
    }
    out
}

pub(super) fn base64(data: &[u8]) -> String {
    const LETTERS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::new();
    for part in data.chunks(3) {
        let bits = part.iter().enumerate().fold(0, |bits, (i, b)| bits | u32::from(*b) << (16 - 8 * i));
        for i in 0..4 {
            let letter = LETTERS[(bits >> (18 - 6 * i) & 63) as usize] as char;
            out.push(if i <= part.len() { letter } else { '=' });
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn text(url: &Url) -> String {
        format!("{}://{}{}", if url.https { "https" } else { "http" }, url.host_line(), url.target)
    }

    #[test]
    fn exemplen_i_rfc_3986() {
        let base = Url::parse("http://a/b/c/d;p?q").unwrap();
        for (reference, expected) in [
            ("g", "http://a/b/c/g"), ("./g", "http://a/b/c/g"), ("g/", "http://a/b/c/g/"), ("/g", "http://a/g"),
            ("//g", "http://g/"), ("?y", "http://a/b/c/d;p?y"), ("g?y", "http://a/b/c/g?y"),
            ("#s", "http://a/b/c/d;p?q"), ("g#s", "http://a/b/c/g"), ("g?y#s", "http://a/b/c/g?y"),
            (";x", "http://a/b/c/;x"), ("g;x", "http://a/b/c/g;x"), ("g;x?y#s", "http://a/b/c/g;x?y"),
            ("", "http://a/b/c/d;p?q"), (".", "http://a/b/c/"), ("./", "http://a/b/c/"), ("..", "http://a/b/"),
            ("../", "http://a/b/"), ("../g", "http://a/b/g"), ("../..", "http://a/"), ("../../", "http://a/"),
            ("../../g", "http://a/g"), ("../../../g", "http://a/g"), ("../../../../g", "http://a/g"),
            ("/./g", "http://a/g"), ("/../g", "http://a/g"), ("g.", "http://a/b/c/g."), (".g", "http://a/b/c/.g"),
            ("g..", "http://a/b/c/g.."), ("..g", "http://a/b/c/..g"), ("./../g", "http://a/b/g"),
            ("./g/.", "http://a/b/c/g/"), ("g/./h", "http://a/b/c/g/h"), ("g/../h", "http://a/b/c/h"),
            ("g;x=1/./y", "http://a/b/c/g;x=1/y"), ("g;x=1/../y", "http://a/b/c/y"),
            ("g?y/./x", "http://a/b/c/g?y/./x"), ("g?y/../x", "http://a/b/c/g?y/../x"),
            ("g#s/../x", "http://a/b/c/g"), ("https://b:444/x", "https://b:444/x"),
        ] {
            assert_eq!(text(&base.join(reference).unwrap()), expected, "{reference}");
        }
    }

    #[test]
    fn delar_och_inloggning() {
        let url = Url::parse("HTTPS://Aladdin:open%20sesame@Exempel.TEST:8443/a b/å?x=\r\n#z").unwrap();
        assert_eq!(url.auth.as_deref(), Some("QWxhZGRpbjpvcGVuIHNlc2FtZQ=="), "exemplet i RFC 7617");
        assert_eq!(text(&url), "https://exempel.test:8443/a%20b/%C3%A5?x=%0D%0A");
        assert_eq!(Url::parse("http://h/a\r\nX: y").unwrap().target, "/a%0D%0AX:%20y");
        let url = Url::parse("http://[::1]:8080?q").unwrap();
        assert_eq!((url.host.as_str(), url.port, url.target.as_str()), ("::1", 8080, "/?q"));
        for wrong in [
            "", "fil.ts", "ftp://a/", "http:/a", "http://", "http:///x", "http://a:0/", "http://a:99999/",
            "http://a:+80/", "http://[::1/", "http://[x]/", "http://a b/", "http://å/", "http://u:p/w@a/",
        ] {
            assert!(matches!(Url::parse(wrong).unwrap_err().kind, Kind::Address(_)), "{wrong}");
        }
    }

    #[test]
    fn visar_aldrig_mer_an_protokoll_och_dator() {
        let secret = "https://anvandare:hemlis@exempel.test:81/live/anvandare/hemlis/1.ts?token=hemlis#hemlis";
        let url = Url::parse(secret).unwrap();
        assert_eq!(url.to_string(), "https://exempel.test");
        assert_eq!(format!("{url:?}"), "https://exempel.test");
        // An unread slash in the password makes the wrong part look like the host.
        for wrong in ["http://anvandare:hem/lis@exempel.test/", "http://hemlis hemlis/", "htp://a:hemlis@b/hemlis"] {
            let error = Url::parse(wrong).unwrap_err();
            let shown = format!("{error} {error:?}");
            assert!(!shown.contains("hem") && !shown.contains("anvandare"), "{shown}");
        }
    }
}
