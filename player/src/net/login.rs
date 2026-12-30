//! Login in HTTP and RTSP: Basic (RFC 7617) and Digest (RFC 7616 and 2617), where the password is
//! never sent, only a hash that is valid once.
use super::sum::{hex, sha256};
use super::url::base64;
use crate::audio::md5::Md5;

/// How the server wants us to log in.
#[derive(Clone)]
pub enum Login {
    Basic,
    Digest(Digest),
}

#[derive(Clone)]
pub struct Digest {
    /// SHA-256 instead of MD5, and the name of the method if the server wrote one.
    sha: bool,
    name: Option<String>,
    /// The hash of the password is mixed with our part, once and for all.
    session: bool,
    realm: String,
    nonce: String,
    opaque: Option<String>,
    qop: bool,
    /// The user name must also be a hash.
    hashed: bool,
    /// Our part. It only has to be new, not secret.
    own: String,
    count: u32,
    /// The previous answer was right but too old.
    pub stale: bool,
}

fn md5(text: &str) -> String {
    let mut sum = Md5::new();
    sum.push(text.as_bytes());
    hex(&sum.finish())
}

/// A way to log in, and what belongs to it: `Digest realm="a, b", nonce="c"`.
type Offer = (String, Vec<(String, String)>);

/// Everything that is offered. Several can be on the same line, with commas between them.
fn offers(line: &str) -> Vec<Offer> {
    let mut all: Vec<Offer> = Vec::new();
    let mut left = line;
    loop {
        left = left.trim_start_matches(|c: char| c == ',' || c.is_whitespace());
        let end = left.find(|c: char| c == ',' || c == '=' || c.is_whitespace()).unwrap_or(left.len());
        let (name, rest) = left.split_at(end);
        if left.is_empty() {
            return all;
        }
        let Some(value) = rest.trim_start().strip_prefix('=') else {
            all.push((name.to_owned(), Vec::new()));
            left = rest;
            continue;
        };
        let value = value.trim_start();
        let (value, rest) = match value.strip_prefix('"') {
            Some(quoted) => {
                let (mut text, mut chars) = (String::new(), quoted.char_indices());
                let mut end = quoted.len();
                while let Some((at, c)) = chars.next() {
                    match c {
                        '"' => {
                            end = at + 1;
                            break;
                        }
                        '\\' => text.extend(chars.next().map(|c| c.1)),
                        _ => text.push(c),
                    }
                }
                (text, &quoted[end..])
            }
            None => {
                let (value, rest) = value.split_at(value.find(',').unwrap_or(value.len()));
                (value.trim().to_owned(), rest)
            }
        };
        if let Some(offer) = all.last_mut() {
            offer.1.push((name.to_owned(), value));
        }
        left = rest;
    }
}

fn quote(text: &str) -> String {
    text.chars().filter(|c| !c.is_control()).flat_map(|c| "\"\\".contains(c).then_some('\\').into_iter().chain([c])).collect()
}

impl Digest {
    fn new((scheme, values): &Offer) -> Option<Self> {
        let value = |name: &str| values.iter().find(|v| v.0.eq_ignore_ascii_case(name)).map(|v| v.1.clone());
        let yes = |name: &str| value(name).is_some_and(|v| v.eq_ignore_ascii_case("true"));
        let name = value("algorithm");
        let lower = name.as_deref().unwrap_or("MD5").to_ascii_lowercase();
        let (plain, session) = lower.strip_suffix("-sess").map_or((&lower[..], false), |l| (l, true));
        let sha = match plain {
            "md5" => false,
            "sha-256" => true,
            _ => return None,
        };
        let nonce = scheme.eq_ignore_ascii_case("Digest").then(|| value("nonce"))??;
        let own = md5(&format!("{nonce}{:?}{:p}", std::time::SystemTime::now(), values));
        Some(Self {
            sha, name, session, realm: value("realm")?, nonce, opaque: value("opaque"), hashed: yes("userhash"), own, count: 0, stale: yes("stale"),
            qop: value("qop").is_some_and(|q| q.split(',').any(|q| q.trim().eq_ignore_ascii_case("auth"))),
        })
    }

    fn sum(&self, text: &str) -> String {
        if self.sha { hex(&sha256(text.as_bytes())) } else { md5(text) }
    }

    fn line(&mut self, name: &str, password: &str, method: &str, uri: &str) -> String {
        self.count += 1;
        let Self { realm, nonce, own, count, .. } = &*self;
        let mut ours = self.sum(&format!("{name}:{realm}:{password}"));
        if self.session {
            ours = self.sum(&format!("{ours}:{nonce}:{own}"));
        }
        let asked = self.sum(&format!("{method}:{uri}"));
        let (sum, mut more) = if self.qop {
            (self.sum(&format!("{ours}:{nonce}:{count:08x}:{own}:auth:{asked}")), format!(", qop=auth, nc={count:08x}, cnonce=\"{own}\""))
        } else {
            (self.sum(&format!("{ours}:{nonce}:{asked}")), if self.session { format!(", cnonce=\"{own}\"") } else { String::new() })
        };
        more.extend(self.opaque.iter().map(|o| format!(", opaque=\"{}\"", quote(o))));
        more.extend(self.name.iter().map(|n| format!(", algorithm={n}")));
        more.extend(self.hashed.then_some(", userhash=true"));
        let name = if self.hashed { self.sum(&format!("{name}:{realm}")) } else { quote(name) };
        format!("Digest username=\"{name}\", realm=\"{}\", nonce=\"{}\", uri=\"{uri}\", response=\"{sum}\"{more}", quote(realm), quote(nonce))
    }
}

impl Login {
    /// The most secure of what the server offers that we support.
    pub fn asked<'a>(lines: impl Iterator<Item = &'a str>) -> Option<Self> {
        let offers: Vec<Offer> = lines.flat_map(offers).collect();
        let digest = offers.iter().filter_map(Digest::new).max_by_key(|d| d.sha);
        digest.map(Self::Digest).or_else(|| offers.iter().any(|o| o.0.eq_ignore_ascii_case("Basic")).then_some(Self::Basic))
    }

    /// What goes after `Authorization:`.
    pub fn line(&mut self, name: &str, password: &str, method: &str, uri: &str) -> String {
        match self {
            Self::Basic => format!("Basic {}", base64(format!("{name}:{password}").as_bytes())),
            Self::Digest(digest) => digest.line(name, password, method, uri),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const OLD: &str = "Digest realm=\"testrealm@host.com\", nonce=\"dcd98b7102dd2f0e8b11d0f600bfb0c093\", opaque=\"5ccc069c403ebaf9f0171e9517f40e41\"";

    fn asked(lines: &[&str]) -> Option<Login> {
        Login::asked(lines.iter().copied())
    }

    /// With the value of our part that the example has.
    fn example(line: &str, own: &str, name: &str, password: &str) -> String {
        let Some(Login::Digest(mut digest)) = asked(&[line]) else { panic!("{line}") };
        digest.own = own.into();
        digest.line(name, password, "GET", "/dir/index.html")
    }

    /// The examples in RFC 7616, 3.9.1, and RFC 2617, 3.5, with and without `qop`.
    #[test]
    fn exemplen_i_standarden() {
        let both = "realm=\"http-auth@example.org\", qop=\"auth, auth-int\", nonce=\"7ypf/xlj9XXwfDPEoM4URrv/xwf94BcCAzFZH4GiTo0v\", opaque=\"FQhe/qaU925kfnzjCev0ciny7QMkPqMAFRtzCUYo5tdS\"";
        let own = "f2/wE4q74E6zIJEtWaHKaf5wv/H5QzzpXusqGemxURZJ";
        for (name, sum) in [("MD5", "8ca523f5e9506fed4657c9700eebdbec"), ("SHA-256", "753927fa0e85d155564e2e272a28d1802ca10daf4496794697cf8db5856cb6c1")] {
            let line = example(&format!("Digest {both}, algorithm={name}"), own, "Mufasa", "Circle of Life");
            for part in [&format!("response=\"{sum}\"")[..], "nc=00000001", "qop=auth,", &format!("algorithm={name}"), "username=\"Mufasa\"", "opaque=\"FQhe/", &format!("cnonce=\"{own}\"")] {
                assert!(line.contains(part), "{part} saknas i {line}");
            }
            assert!(!line.contains("Circle") && !line.contains("userhash"));
        }
        let line = example(&format!("{OLD}, qop=\"auth,auth-int\""), "0a4f113b", "Mufasa", "Circle Of Life");
        assert!(line.contains("response=\"6629fae49393a05397450978507c4ef1\""), "{line}");
        assert!(example(OLD, "", "Mufasa", "Circle Of Life").contains("response=\"670fd8c2df070c60b045671b8b24ff02\""));
        // The name as a hash: the same answer, but the name is not visible.
        let line = example(&format!("{OLD}, userhash=true"), "", "Mufasa", "Circle Of Life");
        assert!(line.contains("userhash=true") && line.contains("670fd8c2") && !line.contains("Mufasa"));
    }

    #[test]
    fn valet_av_satt() {
        let sha = |login: Option<Login>| match login {
            Some(Login::Digest(d)) => Some(d.sha),
            _ => None,
        };
        // Separately or on the same line.
        assert_eq!(sha(asked(&["Basic realm=\"x\"", OLD])), Some(false));
        assert_eq!(sha(asked(&["Digest realm=\"a, b=c\",nonce=\"y\" , algorithm=SHA-256, Basic realm=\"x\", Digest realm=x, nonce=z"])), Some(true));
        assert_eq!(sha(asked(&["NTLM, Digest realm=\"x\", nonce=\"y\", algorithm=MD5-sess"])), Some(false));
        assert!(matches!(asked(&["Digest realm=\"x\", nonce=\"y\", algorithm=SHA-512-256, Basic realm=x"]), Some(Login::Basic)));
        assert!(asked(&["Bearer abc==", "Digest realm=\"x\"", "", "=", "\"", "Digest realm=\"x, nonce=y", ",,=\"\\"]).is_none());
        assert_eq!(Login::Basic.line("Aladdin", "open sesame", "GET", "/"), "Basic QWxhZGRpbjpvcGVuIHNlc2FtZQ==");
        // The counter advances, our part stays the same, and nothing can become a new line or a new value.
        let mut login = asked(&["Digest realm=\"a\\\"b\", nonce=\"n\", qop=auth, stale=TRUE"]).unwrap();
        assert!(matches!(&login, Login::Digest(d) if d.stale && d.realm == "a\"b"));
        assert!(login.line("j\"\r\nX: y", "", "GET", "/").contains("nc=00000001") && login.line("jag", "", "GET", "/").contains("nc=00000002"));
        assert!(login.line("j\"\r\nX: y", "", "GET", "/").starts_with("Digest username=\"j\\\"X: y\", realm=\"a\\\"b\""));
    }
}
