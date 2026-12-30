//! The rules around the question to the license server: who may be asked, the way there, how often,
//! what goes along and how many connections there are.
use super::cenc::{KEY, KID, OTHER, turn};
use super::common::{Temp, library};
use super::genom::{self, Log};
use super::licens::{ADDRESS, FILM, asked, dash, facit, grant, hls, question, read, read_from, serve};
use super::server::{Request, Server, file, live, respond};
use super::tls::{Certificates, Front};
use super::{hasty, tid};
use dopeplayer::demux::keys::Keys;
use dopeplayer::net::{Feed, Options, tls, url::Url};
use dopeplayer::player::Source;
use dopeplayer::protect::{Licensing, Outcome};
use dopeplayer::record::{self, Goal, Phase};
use std::net::TcpStream;
use std::process::Command;
use std::sync::Arc;
use std::time::{Duration, Instant};

const LOCKED: &str = "the picture is encrypted and the key is missing";

fn mode(license: Licensing) -> Options {
    Options { license, ..hasty() }
}

/// The stream's own address is in DASH, and in HLS as `URI` in the line with the key.
#[test]
fn vem_som_far_fragas() {
    let film = FILM.clone();
    let own = Server::new(grant);
    let from_list = own.url(ADDRESS);
    let server = Server::single(move |r, s| match &r.path[..] {
        ADDRESS => grant(r, s),
        "/dash" => respond(s, "200 OK", "", dash(&film, &from_list).as_bytes()),
        "/hls" => respond(s, "200 OK", "", hls(&film).replace("URI=\"x\"", &format!("URI=\"{from_list}\"")).as_bytes()),
        // A line for Kodi in the stream itself is nothing we obey, in any form of list.
        "/rad" => {
            let kodi = format!("#EXTM3U\n#KODIPROP:inputstream.adaptive.license_type=org.w3.clearkey\n#KODIPROP:inputstream.adaptive.license_key={from_list}\n");
            respond(s, "200 OK", "", hls(&film).replacen("#EXTM3U\n", &kodi, 1).as_bytes())
        }
        "/pekare" => {
            let host = r.head.lines().find_map(|l| l.strip_prefix("Host: ")).unwrap();
            respond(s, "200 OK", "", format!("#EXTM3U\n#KODIPROP:inputstream.adaptive.license_key={from_list}\n#EXTINF:-1,x\nhttp://{host}/f\n").as_bytes())
        }
        _ => file(r, s, &film),
    });
    let line = server.url(ADDRESS);
    let key = format!("{KID}:{KEY}");
    let mut before = (0, 0);
    // What is given, and whether the stream's own server and the given one get the question.
    for (license, given, listed, wanted) in [
        (Licensing::Stream, "", true, Some(true)), (Licensing::Stream, &line[..], true, Some(false)), (Licensing::Stream, &key, true, None),
        (Licensing::Given, "", true, None), (Licensing::Given, &line, true, Some(false)), (Licensing::Given, &key, true, None),
        (Licensing::No, "", true, None), (Licensing::No, &line, true, None), (Licensing::No, &key, true, None),
        (Licensing::Stream, "", false, None), (Licensing::Given, &line, false, Some(false)),
    ] {
        for path in if listed { ["/dash", "/hls"] } else { ["/rad", "/pekare"] } {
            for timeshift in [0, 64 << 20] {
                let got = read(&server.url(path), given, Options { timeshift, ..mode(license) });
                let now = (own.requests().len(), asked(&server));
                let name = format!("{license:?} {path} {timeshift} {}", given.len());
                assert_eq!((now.0 - before.0, now.1 - before.1), (usize::from(wanted == Some(true)), usize::from(wanted == Some(false))), "{name}");
                before = now;
                let open = wanted.is_some() || given == key;
                assert_eq!(got.error.as_deref(), Some(LOCKED).filter(|_| !open), "{name}");
                // There is someone to ask, but asking is not allowed. With the key given no one is needed.
                let barred = !open && match license {
                    Licensing::Stream => false,
                    Licensing::Given => listed,
                    Licensing::No => true,
                };
                let outcome = if barred { Some(Outcome::Forbidden) } else { wanted.map(|_| Outcome::Granted) };
                assert_eq!(got.outcome, outcome, "{name}");
            }
        }
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// All the way through the C interface, for each thing that reads a stream.
const PYTHON: &str = r#"
import sys, time
sys.path.insert(0, sys.argv[1])
import dopeplayer as d
base, sound, line, key, out = sys.argv[2:]
said = []
def player(mode, given, **more):
    p = d.Player("null")
    p.set("license", mode); p.set("clearkey", given)
    for name, value in more.items(): p.set(name, value)
    return p
for mode, given, opens, asks in [("stream", "", True, True), ("given", "", False, False), ("no", "", False, False),
                                 ("given", line, True, True), ("no", line, False, False), ("no", key, True, False)]:
    print("läge", mode, len(given), flush=True)
    wanted = d.LICENSE_GRANTED if asks else d.LICENSE_NONE if opens else d.LICENSE_FORBIDDEN
    for more in ({}, {"timeshift": 20}):
        p = player(mode, given, **more)
        p.open(base + "/dash")
        n = 0
        for _ in range(400):
            n += p.wait_frame(10)
            said.extend([p.error, p.fault, list(p.events()), bytes(p.info)])
            if n > 3 or p.error: break
        assert (n > 3) == opens and p.info.license == wanted, (mode, more, n, p.error, p.info.license)
        assert opens or p.reason == 13, p.reason
        p.close()
    p = player(mode, given)
    p.open(base + "/dash", audio=sound + "/dash")
    n = 0
    for _ in range(400):
        n += p.wait_frame(10)
        said.extend([p.error, list(p.events())])
        if n > 3 or p.error: break
    assert (n > 3) == opens and p.info.license == wanted, (mode, "par", n, p.error)
    p.close()
    p = player(mode, given)
    if __import__("os").path.exists(out): __import__("os").remove(out)
    assert p.record(out, base + "/dash"), p.record_error
    while p.recording.state < 3: time.sleep(0.01)
    said.extend([p.record_error, list(p.events())])
    assert (p.recording.state == 3) == opens, (mode, "inspelning", p.record_error)
    try: seen = p.look(base + "/dash"); said.append(repr(seen))
    except (OSError, ValueError) as e: said.append(str(e))
    picture = None
    try: picture = p.picture(base + "/dash", 1)
    except (OSError, ValueError) as e: said.append(str(e))
    assert bool(picture) == opens, (mode, "bild", picture and len(picture))
    p.close()
# A server that refuses: nothing of what is said reveals anything.
p = player("given", line.replace("/licens", "/nekar") + "|X-Konto=hemlis&Authorization=Bearer+hemlis")
p.open(base + "/dash")
for _ in range(400):
    p.wait_frame(10)
    if p.error: break
assert p.info.license == d.LICENSE_REFUSED and p.info.license_code == 403 and p.reason == 13, p.error
said.extend([p.error, p.fault, list(p.events()), bytes(p.info), bytes(p.state) if hasattr(p.state, "_fields_") else p.state])
p.close()
try: p = d.Player("null"); p.set("license", "ja"); raise SystemExit("godtogs")
except ValueError: pass
p.close()
text = repr(said)
for secret in ("hemlig", "hemlis", "licens?", "/licens", "/nekar", "X-Konto", *key.split(":")):
    assert secret not in text, (secret, text[max(0, text.find(secret) - 200):][:400])
print("klart")
"#;

#[test]
#[cfg_attr(not(target_os = "linux"), ignore = "spelar genom ALSA:s null")]
fn valet_galler_overallt() {
    let answer = |r: &Request, s: &mut TcpStream| grant(r, s);
    let film = FILM.clone();
    let build = move || {
        let film = film.clone();
        Server::new(move |r, s| {
            let host = r.head.lines().find_map(|l| l.strip_prefix("Host: ")).unwrap();
            match &r.path[..] {
                "/dash" => respond(s, "200 OK", "", dash(&film, &format!("http://{host}{ADDRESS}")).as_bytes()),
                ADDRESS => answer(r, s),
                path if path.starts_with("/nekar") => {
                    question(r, s);
                    respond(s, "403 Forbidden", "", b"hemlig")
                }
                _ => file(r, s, &film),
            }
        })
    };
    let (server, sound, out) = (build(), build(), Temp::new("licensval.mkv"));
    let output = Command::new("python3")
        .args(["-c", PYTHON, &format!("{}/python", env!("CARGO_MANIFEST_DIR")), &server.url(""), &sound.url(""), &server.url(ADDRESS), &format!("{KID}:{KEY}"), &out.0])
        .env("DOPEPLAYER_LIB", library())
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&[output.stdout, output.stderr].concat()).into_owned();
    assert!(output.status.success() && text.contains("klart"), "{text}");
    println!("{} frågor om nycklar", asked(&server) + asked(&sound));
}

fn through(proxy: u16, ca: Option<&str>) -> Options {
    let mut options = Options { proxy: Some(Url::parse(&format!("http://a:b@127.0.0.1:{proxy}")).unwrap()), connect_timeout: tid::seconds(2.0), response_timeout: tid::seconds(2.0), ..hasty() };
    if let Some(ca) = ca {
        options.tls = tls::trusting(ca).unwrap();
    }
    options
}

#[test]
fn fragan_gar_genom_proxyn() {
    let film = FILM.clone();
    let right = facit(&film);
    let certificates = Certificates::new("licensval");
    certificates.issue("dator", "DNS:licens.invalid,IP:127.0.0.1", &[]);
    let ca = certificates.path("ca.pem");
    let stream = Server::single({
        let film = film.clone();
        move |r, s| file(r, s, &film)
    });
    // Encrypted, then ordinary on another server, and back to the encrypted one.
    let there = Arc::new(std::sync::OnceLock::<String>::new());
    let safe = Server::new({
        let there = there.clone();
        move |r, s| if r.path == "/mal" { grant(r, s) } else { question(r, s); respond(s, "307 X", &format!("Location: {}\r\n", there.get().unwrap()), b"") }
    });
    let front = Front::new(&certificates, "dator", safe.port);
    let back = format!("https://licens.invalid:{}/mal", front.port);
    let plain = Server::new(move |r, s| { question(r, s); respond(s, "302 X", &format!("Location: {back}\r\n"), b"") });
    there.set(format!("http://annan.invalid:{}/x", plain.port)).unwrap();
    let log = Arc::<Log>::default();
    let proxy = genom::proxy(log.clone());
    // The names do not exist, so a way around would not have arrived either.
    let got = read(&stream.url("/f"), &format!("https://licens.invalid:{}/licens?hemlig=1", front.port), through(proxy, Some(&ca)));
    assert_eq!((&got.error, got.outcome), (&None, Some(Outcome::Granted)));
    assert!(got.data() == right.data());
    let asked = log.asked.lock().unwrap().clone();
    let count = |start: &str| asked.iter().filter(|a| a.starts_with(start)).count();
    assert_eq!((count(&format!("CONNECT licens.invalid:{} ", front.port)), count(&format!("POST http://annan.invalid:{}/x ", plain.port))), (2, 1), "{asked:?}");
    assert!(!asked.iter().any(|a| a.contains("hemlig")), "proxyn ser inget av den krypterade frågan");
    let ports = log.ports.lock().unwrap().clone();
    assert!(plain.peers().iter().chain(&stream.peers()).all(|p| ports.contains(p)));
    assert_eq!(stream.refused(), 0);
}

#[test]
fn nekar_proxyn_gar_vi_inte_forbi() {
    let certificates = Certificates::new("licensnej");
    certificates.issue("dator", "IP:127.0.0.1", &[]);
    let ca = certificates.path("ca.pem");
    let film = FILM.clone();
    let stream = Server::single(move |r, s| file(r, s, &film));
    let license = Server::new(grant);
    let front = Front::new(&certificates, "dator", license.port);
    for safe in [false, true] {
        let port = if safe { front.port } else { license.port };
        for (answer, outcome) in [
            ("HTTP/1.1 403 Nej\r\nContent-Length: 0\r\n\r\n", Some(403)), ("HTTP/1.1 407 Nej\r\nContent-Length: 0\r\n\r\n", Some(407)),
            ("HTTP/1.1 502 Nej\r\nContent-Length: 0\r\n\r\n", Some(502)), ("", None),
        ] {
            let log = Arc::new(Log { refused: Some((port, answer)), ..Log::default() });
            let proxy = genom::proxy(log.clone());
            let line = format!("http{}://127.0.0.1:{port}/licens", if safe { "s" } else { "" });
            let got = read(&stream.url("/f"), &line, through(proxy, Some(&ca)));
            let tries = log.asked.lock().unwrap().iter().filter(|a| a.contains(&format!(":{port}"))).count();
            println!("{safe} {outcome:?}: {:?} {tries} försök {:?}", got.outcome, got.time);
            match outcome {
                Some(code) => assert_eq!(got.outcome, Some(Outcome::Refused(code)), "{safe}"),
                None => assert!(matches!(got.outcome, Some(Outcome::Silent(_))), "{safe} {:?}", got.outcome),
            }
            assert!((1..=4).contains(&tries) && got.error.is_some(), "{safe} {tries}");
            assert_eq!(license.connections(), 0, "{safe} {outcome:?}: en väg förbi");
        }
    }
}

#[test]
fn bara_webben_och_med_tak() {
    let elsewhere = Server::new(|_, _| panic!("ingen ska hit"));
    let port = elsewhere.port;
    for to in [
        format!("ftp://127.0.0.1:{port}/x"), format!("rtsp://127.0.0.1:{port}/x"), format!("rtmp://127.0.0.1:{port}/x"), "file:///etc/passwd".into(),
        "data:application/json,{}".into(), "skd://x".into(), "javascript:1".into(), "http:".into(), String::new(),
    ] {
        let answer = to.clone();
        let server = serve(FILM.clone(), None, move |r, s| { question(r, s); respond(s, "302 X", &format!("Location: {answer}\r\n"), b"") });
        let got = read(&server.url("/dash"), "", hasty());
        // An empty target is the same address again.
        assert_eq!((got.outcome, asked(&server)), (Some(Outcome::Wrong), if to.is_empty() { 11 } else { 1 }), "{to}");
        assert!(got.time < Duration::from_secs(2), "{to} {:?}", got.time);
        // The same addresses in the stream, or as given.
        if to.contains(':') && !to.starts_with("http") {
            let server = serve(FILM.clone(), Some(to.clone()), |_, _| panic!("ingen ska hit"));
            let got = read(&server.url("/dash"), "", hasty());
            assert_eq!((got.error.as_deref(), got.outcome), (Some(LOCKED), None), "{to}");
            assert!(Keys::parse(&to).is_none_or(|_| read(&server.url("/dash"), &to, hasty()).outcome == Some(Outcome::Unreadable)), "{to}");
        }
    }
    assert_eq!(elsewhere.connections(), 0);
    // Around in a ring, and each step just below the limit for a response: all of it together still gets
    // an end.
    let ring = serve(FILM.clone(), None, |r, s| {
        question(r, s);
        std::thread::sleep(Duration::from_millis(450));
        respond(s, "307 X", &format!("Location: {ADDRESS}\r\n"), b"")
    });
    let got = read(&ring.url("/dash"), "", hasty());
    println!("i en långsam ring: {:?} {} frågor {:?}", got.outcome, asked(&ring), got.time);
    assert!(matches!(got.outcome, Some(Outcome::Silent(_))) && asked(&ring) <= 7 && got.time < Duration::from_millis(3600), "{:?}", got.time);
    // One byte at a time is no response.
    let drip = serve(FILM.clone(), None, |r, s| {
        question(r, s);
        (0..200).all(|n| {
            std::thread::sleep(Duration::from_millis(40));
            std::io::Write::write_all(s, if n == 0 { b"HTTP/1.1 200 OK\r\nX: " } else { b"x" }).is_ok()
        })
    });
    let got = read(&drip.url("/dash"), "", hasty());
    assert!(matches!(got.outcome, Some(Outcome::Silent(_))) && asked(&drip) == 1 && got.time < Duration::from_secs(2), "{:?} {:?}", got.outcome, got.time);
}

/// The stream and the license on the same server, which sends us on and gets us back.
#[test]
fn inget_hemligt_foljer_med_en_kedja() {
    let film = FILM.clone();
    let home = Arc::new(std::sync::OnceLock::<String>::new());
    let other = Server::new({
        let home = home.clone();
        move |r, s| { question(r, s); respond(s, "307 X", &format!("Location: {}\r\n", home.get().unwrap()), b"") }
    });
    let to = other.url("/b");
    let server = Server::single(move |r, s| match &r.path[..] {
        ADDRESS => { question(r, s); respond(s, "307 X", "Location: /steg\r\n", b"") }
        "/steg" => { question(r, s); respond(s, "307 X", &format!("Location: {to}\r\n"), b"") }
        "/tillbaka" => { question(r, s); respond(s, "307 X", "Location: /sist\r\n", b"") }
        "/sist" => grant(r, s),
        _ => file(r, s, &film),
    });
    home.set(server.url("/tillbaka")).unwrap();
    let named = |path: &str| server.url(path).replace("http://", "http://namn:losen@");
    let options = || Options { headers: vec![("Authorization".into(), "Bearer strom".into()), ("Cookie".into(), "strom=1".into())], ..hasty() };
    let line = |address: &str| format!("{address}|X-Konto=rad&Cookie=rad%3D1");
    // The headers of the line, the login in the address of the line, and the stream's own.
    for (address, given, options) in [
        (server.url("/f"), line(&server.url(ADDRESS)), options()),
        (server.url("/f"), line(&named(ADDRESS)), hasty()),
        (named("/f"), server.url(ADDRESS), hasty()),
        (server.url("/f"), server.url(ADDRESS), options()),
    ] {
        let from = (server.requests().len(), other.requests().len());
        let got = read(&address, &given, options);
        assert_eq!((got.error, got.outcome), (None, Some(Outcome::Granted)));
        let requests = server.requests().split_off(from.0);
        let secret = |head: &str| ["Authorization", "Cookie", "X-Konto"].iter().filter(|n| head.contains(&format!("\r\n{n}: "))).count();
        for r in requests.iter().filter(|r| r.head.starts_with("POST ")) {
            // To our own server, until someone else has been allowed to decide the way.
            let own = r.path == ADDRESS || r.path == "/steg";
            assert_eq!(secret(&r.head) > 0, own, "{}", r.head);
        }
        assert_eq!(requests.iter().filter(|r| r.head.starts_with("POST ")).count(), 4);
        let there = other.requests().split_off(from.1);
        assert!(there.len() == 1 && secret(&there[0].head) == 0, "{}", there[0].head);
        // And the stream still has its own afterward.
        let after = requests.iter().rposition(|r| r.head.starts_with("POST ")).unwrap();
        let sent = |r: &Request| (r.head.contains("strom"), r.head.contains("Authorization"));
        assert!(requests.len() > after + 1 && requests[after + 1..].iter().all(|r| sent(r) == sent(&requests[0]) && !r.head.contains("rad")));
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// A film where each fragment has a key of its own, and the server refuses all.
#[test]
fn manga_namn_som_nekas_ger_fa_fragor() {
    let name = |n: usize| format!("{:032x}", 0xabc0 + n);
    let film = (0..8).fold(FILM.clone(), |film, n| turn(&film, 1, n..n + 1, &name(n)));
    // The key to the sound is given, so the film is read to the end. Three questions. A no soon after the
    // file has been hung up is tried once more, and a broken server gets three attempts the first time.
    for (status, most) in [("403 Nej", 6), ("500 Oj", 5), ("200 OK", 3)] {
        for path in ["/dash", "/hls", "/f", "/hel"] {
            let server = serve(film.clone(), None, move |r, s| { question(r, s); respond(s, status, "", b"") });
            let line = format!(r#"{{"org.w3.clearkey":{{"license":{{"server_url":"{}","keyids":{{"{KID}":"{KEY}"}}}}}}}}"#, server.url(ADDRESS));
            let got = read(&server.url(path), &line, hasty());
            println!("{status} {path}: {} frågor, {} paket, {:?} {:?}", asked(&server), got.packets.len(), got.error, got.time);
            assert!((1..=most).contains(&asked(&server)), "{status} {path}: {}", asked(&server));
            assert_eq!((server.most_open(), server.refused()), (1, 0), "{status} {path}");
        }
    }
}

/// Without a length and four times faster than real time, like a channel. Each request gets it from the
/// start.
fn slowly(s: &mut TcpStream, data: &[u8]) -> bool {
    let _ = std::io::Write::write_all(s, b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\n\r\n");
    let from = Instant::now();
    live(s, data, 0, data.len(), move || from.elapsed().as_secs_f64() / 2.0);
    false
}

/// If the license is on the same server as the stream the stream's connection is closed before the
/// question is asked, whatever is reading. The server refuses a second one, and counts.
#[test]
fn aldrig_tva_forbindelser_till_samma_server() {
    let film = turn(&FILM, 1, 3..6, OTHER);
    let begun = Instant::now();
    let sent = film.clone();
    let server = Server::single(move |r, s| {
        let host = r.head.lines().find_map(|l| l.strip_prefix("Host: ")).unwrap();
        match &r.path[..] {
            ADDRESS => grant(r, s),
            "/dash" => respond(s, "200 OK", "", dash(&sent, &format!("http://{host}{ADDRESS}")).as_bytes()),
            "/hls" => respond(s, "200 OK", "", hls(&sent).as_bytes()),
            "/hel" => respond(s, "200 OK", "Accept-Ranges: none\r\n", &sent),
            "/live" => slowly(s, &sent),
            _ => file(r, s, &sent),
        }
    });
    let line = server.url(ADDRESS);
    let mut last = 0;
    for path in ["/f", "/hel", "/live", "/hls", "/dash"] {
        for timeshift in [0, 64 << 20] {
            let feed = Feed::new(&server.url(path), Options { timeshift, reconnect: path != "/live", ..hasty() }).unwrap();
            let got = read_from(feed, &line, |packets| path == "/live" && packets.len() > 400);
            println!("{path} {timeshift}: {} paket, {} frågor, flest {}, nekade {}", got.packets.len(), asked(&server) - last, server.most_open(), server.refused());
            assert_eq!(got.outcome, Some(Outcome::Granted), "{path} {:?}", got.error);
            assert!(asked(&server) - last >= 2 && got.packets.len() > 300, "{path}");
            assert_eq!((server.most_open(), server.refused()), (1, 0), "{path} {timeshift}");
            last = asked(&server);
        }
        let out = Temp::unique(".mkv");
        let input = Source::Net(Box::new(Feed::new(&server.url(path), hasty()).unwrap()));
        let recording = record::start_as(vec![input], Goal::File(out.0.clone()), Keys::parse(&line).unwrap(), record::Options::default()).unwrap();
        let start = Instant::now();
        while !recording.is_over() && start.elapsed() < Duration::from_secs(if path == "/live" { 3 } else { 10 }) {
            std::thread::sleep(Duration::from_millis(10));
        }
        let status = recording.finish();
        println!("{path} inspelning: {} frågor, flest {}, nekade {}", asked(&server) - last, server.most_open(), server.refused());
        assert!(status.error.is_none() && matches!(status.phase, Phase::Done), "{path} {status:?}");
        assert!(asked(&server) - last >= 1, "{path}");
        assert_eq!((server.most_open(), server.refused()), (1, 0), "{path} inspelning");
        last = asked(&server);
    }
    println!("allt tog {:?}", begun.elapsed());
}

/// Picture and sound from separate addresses have two connections. The one that asks closes its own, so
/// there is never a third.
#[test]
fn ett_par_har_hogst_tva() {
    let film = turn(&FILM, 1, 3..6, OTHER);
    for (first, second) in [("/f", "/f"), ("/hls", "/hls"), ("/dash", "/dash"), ("/hel", "/f"), ("/live", "/live")] {
        let sent = film.clone();
        let server = Server::new(move |r, s| {
            let host = r.head.lines().find_map(|l| l.strip_prefix("Host: ")).unwrap();
            match &r.path[..] {
                ADDRESS => { std::thread::sleep(Duration::from_millis(100)); grant(r, s) }
                "/dash" => respond(s, "200 OK", "", dash(&sent, &format!("http://{host}{ADDRESS}")).as_bytes()),
                "/hls" => respond(s, "200 OK", "", hls(&sent).as_bytes()),
                "/hel" => respond(s, "200 OK", "Accept-Ranges: none\r\n", &sent),
                "/live" => slowly(s, &sent),
                _ => file(r, s, &sent),
            }
        });
        let slow = first == "/live";
        let one = |path: &str| Feed::new(&server.url(path), Options { reconnect: !slow, ..hasty() }).unwrap();
        let got = read_from(Feed::pair(one(first), one(second)), &server.url(ADDRESS), |packets| slow && packets.len() > 700);
        println!("{first} och {second}: {} paket, {} frågor, flest {}", got.packets.len(), asked(&server), server.most_open());
        assert_eq!((got.error.as_deref(), got.outcome), (None, Some(Outcome::Granted)), "{first}");
        assert!(server.most_open() <= 2 && (!slow || server.most_open() == 2) && asked(&server) == 2, "{first} {} {}", server.most_open(), asked(&server));
    }
}
