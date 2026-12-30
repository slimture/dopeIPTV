//! HTTPS against openssl s_server, with certificates made for the occasion.
use super::common::Temp;
use super::server::Server;
use super::{everything, hasty, packets, tid};
use dopeplayer::net::cancel::Cancel;
use dopeplayer::net::error::Kind;
use dopeplayer::net::http::Client;
use dopeplayer::net::tls;
use dopeplayer::net::url::Url;
use dopeplayer::net::{Error, Feed};
use std::io::{Read, Write};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::time::{Duration, Instant};

/// This is how the system's encryption says that the name or the time is wrong.
const WRONG_NAME: &str = if cfg!(windows) {
    "not valid for this host"
} else if cfg!(target_vendor = "apple") {
    "does not match"
} else {
    "mismatch"
};
const EXPIRED: &str = "expired";

fn openssl(args: &[&str]) {
    let output = Command::new("openssl").args(args).output().expect("testerna behöver openssl");
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
}

pub struct Certificates {
    folder: Temp,
}

impl Certificates {
    pub fn new(name: &str) -> Self {
        let folder = Temp::new(name);
        std::fs::create_dir_all(&folder.0).unwrap();
        let this = Self { folder };
        let (key, file) = (this.path("ca.key"), this.path("ca.pem"));
        openssl(&[
            "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc", "-keyout", &key, "-out",
            &file, "-subj", "/CN=Prov", "-days", "2",
        ]);
        this
    }

    pub fn path(&self, name: &str) -> String {
        format!("{}/{name}", self.folder.0)
    }

    /// A certificate for `names`, for example "DNS:localhost".
    pub fn issue(&self, name: &str, names: &str, extra: &[&str]) {
        let (key, file) = (self.path(&format!("{name}.key")), self.path(&format!("{name}.pem")));
        let (ca, ca_key, names) = (self.path("ca.pem"), self.path("ca.key"), format!("subjectAltName={names}"));
        let mut args = vec![
            "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-noenc", "-keyout", &key, "-out",
            &file, "-subj", "/CN=localhost", "-CA", &ca, "-CAkey", &ca_key, "-addext", &names, "-addext",
            "basicConstraints=critical,CA:FALSE", "-addext", "extendedKeyUsage=serverAuth", // Required by Apple.
        ];
        args.extend(if extra.is_empty() { &["-days", "2"] } else { extra });
        openssl(&args);
    }
}

impl Drop for Certificates {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.folder.0);
    }
}

/// Sends what is written to it, as a single response per connection.
pub struct SServer {
    child: Child,
    input: ChildStdin,
    /// What the client sends.
    heard: ChildStdout,
    pub port: u16,
}

impl SServer {
    pub fn new(certificates: &Certificates, name: &str, extra: &[&str]) -> Self {
        // Free just now, so probably still free.
        let port = crate::common::free_port();
        let mut child = Command::new("openssl")
            .args(["s_server", "-quiet", "-accept", &format!("127.0.0.1:{port}")])
            .args(["-cert", &certificates.path(&format!("{name}.pem"))])
            .args(["-key", &certificates.path(&format!("{name}.key"))])
            .args(extra)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .unwrap();
        let (input, heard) = (child.stdin.take().unwrap(), child.stdout.take().unwrap());
        let start = Instant::now();
        while std::net::TcpStream::connect(("127.0.0.1", port)).is_err() {
            assert!(start.elapsed() < Duration::from_secs(5));
            std::thread::sleep(Duration::from_millis(10));
        }
        Self { child, input, heard, port }
    }

    /// Answers when the request has arrived. Before that what is written is thrown away.
    pub fn answer(&mut self, response: &[u8]) {
        let mut heard = Vec::new();
        while !heard.ends_with(b"\r\n\r\n") {
            let mut byte = [0];
            self.heard.read_exact(&mut byte).unwrap();
            heard.push(byte[0]);
        }
        assert!(heard.starts_with(b"GET / HTTP/1.1\r\nHost: "));
        self.input.write_all(response).unwrap();
    }
}

impl Drop for SServer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// Accepts encrypted and passes it on to an ordinary server, any number of times.
const FRONT: &str = r#"
import socket, ssl, sys, threading
ways = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ways.load_cert_chain(sys.argv[1], sys.argv[2])
door = socket.create_server(("127.0.0.1", 0))
print(door.getsockname()[1], flush=True)
def carry(a, b):
    try:
        while data := a.recv(65536): b.sendall(data)
    except OSError: pass
    for s in (a, b):
        try: s.shutdown(socket.SHUT_RDWR)
        except OSError: pass
def serve(plain):
    try: safe = ways.wrap_socket(plain, server_side=True)
    except OSError: return
    inner = socket.create_connection(("127.0.0.1", int(sys.argv[3])))
    threading.Thread(target=carry, args=(safe, inner), daemon=True).start()
    carry(inner, safe)
while True: threading.Thread(target=serve, args=(door.accept()[0],), daemon=True).start()
"#;

pub struct Front {
    child: Child,
    pub port: u16,
}

impl Front {
    pub fn new(certificates: &Certificates, name: &str, inner: u16) -> Self {
        let (file, key) = (certificates.path(&format!("{name}.pem")), certificates.path(&format!("{name}.key")));
        let mut child = Command::new("python3").args(["-c", FRONT, &file, &key, &inner.to_string()]).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().unwrap();
        let mut line = String::new();
        std::io::BufRead::read_line(&mut std::io::BufReader::new(child.stdout.take().unwrap()), &mut line).unwrap();
        Self { child, port: line.trim().parse().unwrap() }
    }
}

impl Drop for Front {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn feed(address: &str, authorities: Option<&str>) -> Feed {
    let mut options = hasty();
    (options.connect_timeout, options.response_timeout) = (tid::seconds(2.0), tid::seconds(3.0));
    if let Some(file) = authorities {
        options.tls = tls::trusting(file).unwrap();
    }
    Feed::new(address, options).unwrap()
}

#[test]
fn ratt_certifikat_godkanns_och_fel_nekas() {
    let certificates = Certificates::new("tls");
    let ca = certificates.path("ca.pem");
    certificates.issue("dator", "DNS:localhost", &[]);
    certificates.issue("nummer", "IP:127.0.0.1", &[]);
    certificates.issue("annan", "DNS:exempel.test", &[]);
    certificates.issue("gammal", "DNS:localhost", &["-not_before", "20200101000000Z", "-not_after", "20210101000000Z"]);
    let body = packets(3000);
    let response = [b"HTTP/1.1 206 X\r\nContent-Range: bytes 0-563999/564000\r\nContent-Length: 564000\r\n\r\n", &body[..]].concat();
    for (name, extra) in [("dator", "-tls1_3"), ("dator", "-tls1_2"), ("nummer", "-tls1_3")] {
        let mut server = SServer::new(&certificates, name, &[extra]);
        let host = if name == "nummer" { "127.0.0.1" } else { "localhost" };
        let mut feed = feed(&format!("https://{host}:{}/", server.port), Some(&ca));
        let reader = std::thread::spawn(move || everything(&mut feed));
        server.answer(&response);
        let (data, _) = reader.join().unwrap().unwrap();
        assert!(data == body, "{name} {extra}: {} bytes", data.len());
    }
    let refused = |name: &str, extra: &str, host: &str, ca: Option<&str>| -> Error {
        let server = SServer::new(&certificates, name, &[extra]);
        let start = Instant::now();
        let error = everything(&mut feed(&format!("https://hemlis:hemlis@{host}:{}/hemlis", server.port), ca)).unwrap_err();
        println!("{name} som {host}: {error}");
        assert!(matches!(error.kind, Kind::Tls(_)), "{error:?}");
        assert!(!error.to_string().contains("hemlis"));
        assert!(start.elapsed() < tid::seconds(1.0), "ett fel certifikat blir inte rätt av att vänta");
        error
    };
    assert!(refused("dator", "-tls1_3", "127.0.0.1", Some(&ca)).to_string().contains(WRONG_NAME));
    assert!(refused("nummer", "-tls1_3", "localhost", Some(&ca)).to_string().contains(WRONG_NAME));
    assert!(refused("annan", "-tls1_2", "localhost", Some(&ca)).to_string().contains(WRONG_NAME));
    assert!(refused("gammal", "-tls1_3", "localhost", Some(&ca)).to_string().contains(EXPIRED));
    // The system does not know our issuer.
    refused("dator", "-tls1_3", "localhost", None);
}

#[test]
fn krypterat_genom_en_proxy() {
    let certificates = Certificates::new("tls-proxy");
    certificates.issue("dator", "DNS:tv.invalid", &[]);
    let body = packets(3000);
    let response = [b"HTTP/1.1 200 OK\r\nContent-Length: 564000\r\n\r\n", &body[..]].concat();
    let ca = certificates.path("ca.pem");
    // The right issuer, the wrong issuer, and without checking.
    for (tls, good) in [(tls::trusting(&ca), true), (Ok(tls::system()), false), (tls::unchecked(), true)] {
        let mut server = SServer::new(&certificates, "dator", &[]);
        let to = server.port;
        let proxy = Server::new(move |r, s| {
            assert_eq!(r.path, "tv.invalid:443");
            s.write_all(b"HTTP/1.1 200 Connection established\r\n\r\n").unwrap();
            let mut far = std::net::TcpStream::connect(("127.0.0.1", to)).unwrap();
            let (mut a, mut b) = (s.try_clone().unwrap(), far.try_clone().unwrap());
            std::thread::spawn(move || std::io::copy(&mut a, &mut b));
            let _ = std::io::copy(&mut far, s);
            false
        });
        let mut options = hasty();
        options.response_timeout = Duration::from_secs(3);
        options.tls = tls.unwrap();
        options.proxy = Some(Url::parse(&proxy.url("")).unwrap());
        let mut feed = Feed::new("https://tv.invalid/", options).unwrap();
        let reader = std::thread::spawn(move || everything(&mut feed));
        if good {
            server.answer(&response);
            assert!(reader.join().unwrap().unwrap().0 == body);
        } else {
            let error = reader.join().unwrap().unwrap_err();
            assert!(matches!(error.kind, Kind::Tls(_)), "{error}");
        }
    }
}

#[test]
fn flera_fragor_pa_samma_krypterade_forbindelse() {
    let certificates = Certificates::new("tls-flera");
    certificates.issue("dator", "DNS:localhost", &[]);
    // TLS 1.3 sends tickets after the connection is made. They must not look like a response.
    for version in ["-tls1_3", "-tls1_2"] {
        let mut server = SServer::new(&certificates, "dator", &[version, "-naccept", "2"]);
        let mut options = hasty();
        options.response_timeout = Duration::from_secs(3);
        options.tls = tls::trusting(&certificates.path("ca.pem")).unwrap();
        let mut client = Client::new(options, Cancel::new().unwrap());
        let url = Url::parse(&format!("https://localhost:{}/", server.port)).unwrap();
        let reader = std::thread::spawn(move || {
            (0..5).map(|_| {
                std::thread::sleep(Duration::from_millis(20));
                client.small(&url, 1 << 20, "svaret").unwrap().0
            }).collect::<Vec<_>>()
        });
        for n in 0..5 {
            let body = packets(n * 40);
            server.answer(&[format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", body.len()).as_bytes(), &body].concat());
        }
        // The server ends after two connections: the check that it is up, and our only one.
        let answers = reader.join().unwrap();
        assert!((0..5).all(|n| answers[n] == packets(n * 40)), "{version}");
    }
}

#[test]
fn avbryts_ocksa_krypterat() {
    let certificates = Certificates::new("tls-avbryt");
    certificates.issue("dator", "DNS:localhost", &[]);
    let mut server = SServer::new(&certificates, "dator", &[]);
    let mut feed = feed(&format!("https://localhost:{}/", server.port), Some(&certificates.path("ca.pem")));
    let cancel = feed.cancel();
    let reader = std::thread::spawn(move || {
        let error = everything(&mut feed).unwrap_err();
        (error, Instant::now())
    });
    server.answer(&[b"HTTP/1.1 200 OK\r\n\r\n", &packets(100)[..]].concat());
    std::thread::sleep(Duration::from_millis(250));
    let start = Instant::now();
    cancel.cancel();
    let (error, stopped) = reader.join().unwrap();
    println!("avbruten efter {:?}", stopped - start);
    assert!(error.is_cancelled() && stopped - start < Duration::from_millis(50), "{error}");
}
