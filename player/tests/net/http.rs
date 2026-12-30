use super::server::{Server, file, reset, respond};
use super::{everything, hasty, packets};
use dopeplayer::net::cancel::Cancel;
use dopeplayer::net::error::{Error, Kind};
use dopeplayer::net::http::Client;
use dopeplayer::net::url::Url;
use dopeplayer::net::{Chunk, Feed, Options};
use std::io::{Read, Write};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

fn client() -> Client {
    Client::new(hasty(), Cancel::new().unwrap())
}

fn fetch(client: &mut Client, address: &str) -> Result<Vec<u8>, Error> {
    client.small(&Url::parse(address).unwrap(), 1 << 20, "svaret").map(|r| r.0)
}

#[test]
fn servern_raknar_ratt() {
    // The counter is the proof in the other tests, so it must notice two.
    let server = Server::single(|_, s| respond(s, "200 OK", "", b"hej"));
    let (mut a, mut b) = (client(), client());
    assert!(fetch(&mut a, &server.url("/")).is_ok());
    assert_eq!((server.most_open(), server.open_now()), (1, 1));
    assert!(matches!(fetch(&mut b, &server.url("/")).unwrap_err().kind, Kind::Status { code: 403, .. }));
    assert_eq!((server.most_open(), server.refused()), (2, 1));
    a.close();
    b.close();
    assert_eq!(server.open_now(), 0);
}

#[test]
fn vanliga_svar_pa_samma_forbindelse() {
    let server = Server::new(|r, s| match r.path.as_str() {
        "/bitar" => {
            // Chunks that are split midway, with extensions and lines afterward.
            for part in ["HTTP/1.1 200 OK\r\nTransfer-Enc", "oding: chunked\r\n\r\n5;a=b\r\nhej h", "\r", "\n00a\r\nopp i skog",
                "\r\n0\r\nX-Efter: 1\r\n", "\r\n"] {
                s.write_all(part.as_bytes()).unwrap();
                std::thread::sleep(Duration::from_millis(5));
            }
            true
        }
        "/besked" => {
            s.write_all(b"HTTP/1.1 103 Early Hints\r\nLink: x\r\n\r\n").unwrap();
            respond(s, "200 OK", "", b"efter beskedet")
        }
        "/tomt" => s.write_all(b"HTTP/1.1 204 No Content\r\n\r\n").is_ok(),
        "/bara-lf" => s.write_all(b"HTTP/1.1 200 OK\nContent-Length: 2\n\nok").is_ok(),
        "/till-slutet" => {
            s.write_all("HTTP/1.0 200 OK\r\n\r\ntills det stängs".as_bytes()).unwrap();
            false
        }
        _ => respond(s, "200 OK", "", b"vanlig"),
    });
    let mut c = client();
    for (path, expected) in [
        ("/", "vanlig"), ("/bitar", "hej hopp i skog"), ("/besked", "efter beskedet"), ("/tomt", ""), ("/bara-lf", "ok"),
        ("/till-slutet", "tills det stängs"), ("/igen", "vanlig"),
    ] {
        assert_eq!(String::from_utf8(fetch(&mut c, &server.url(path)).unwrap()).unwrap(), expected, "{path}");
    }
    // Only the one that ends by closing costs a new one.
    assert_eq!((server.connections(), server.most_open()), (2, 1));
}

#[test]
fn servern_stanger_mellan_tva_fragor() {
    let server = Server::new(|r, s| respond(s, "200 OK", "", r.path.as_bytes()) && r.number % 2 == 0);
    let mut c = client();
    for i in 0..6 {
        assert_eq!(fetch(&mut c, &server.url(&format!("/{i}"))).unwrap(), format!("/{i}").as_bytes());
    }
    // And one that closes only when it sees the next request: that is asked once more.
    let server = Server::new(|r, s| (r.number == 1).then(|| reset(s)).is_none() && respond(s, "200 OK", "", b"x"));
    let mut c = client();
    assert!(fetch(&mut c, &server.url("/a")).is_ok());
    assert!(fetch(&mut c, &server.url("/b")).is_ok());
    let paths: Vec<String> = server.requests().into_iter().map(|r| r.path).collect();
    assert_eq!(paths, ["/a", "/b", "/b"]);
    assert_eq!(server.most_open(), 1);
}

#[test]
fn det_som_skickas() {
    let server = Server::new(|r, s| match r.path.as_str() {
        "/hem" => respond(s, "302 Found", "Location: /kvar\r\n", b"kort text"),
        "/bort" => {
            let port: u16 = r.head.lines().find_map(|l| l.strip_prefix("X-Port: ")).unwrap().parse().unwrap();
            respond(s, "302 Found", &format!("Location: http://127.0.0.1:{port}/framme\r\n"), b"")
        }
        _ => respond(s, "200 OK", "", b"x"),
    });
    let other = Server::new(|_, s| respond(s, "200 OK", "", b"x"));
    let mut options = hasty();
    options.user_agent = "Prov/1".into();
    let port = other.port.to_string();
    options.headers = [("Cookie", "kaka=1"), ("Referer", "http://x/"), ("X-Port", &port)]
        .map(|(a, b)| (a.into(), b.into()))
        .into();
    let mut c = Client::new(options.clone(), Cancel::new().unwrap());
    let with_user = |path| format!("http://namn:l%40sen@127.0.0.1:{}{path}", server.port);
    fetch(&mut c, &with_user("/hem")).unwrap();
    fetch(&mut c, &with_user("/bort")).unwrap();
    let requests = server.requests();
    assert_eq!(requests.iter().map(|r| r.path.as_str()).collect::<Vec<_>>(), ["/hem", "/kvar", "/bort"]);
    for request in &requests {
        let head = &request.head;
        for line in ["User-Agent: Prov/1", "Cookie: kaka=1", "Referer: http://x/", "Authorization: Basic bmFtbjpsQHNlbg=="] {
            assert!(head.contains(line), "{line} saknas i {head}");
        }
        assert!(head.starts_with(&format!("GET {} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\n", request.path, server.port)));
    }
    // The secrets do not go along to another computer.
    let head = &other.requests()[0].head;
    assert!(head.contains("Referer") && !head.contains("Cookie") && !head.contains("Authorization"), "{head}");
    assert_eq!((server.open_now(), other.open_now()), (0, 1), "den gamla stängs först");
    options.headers = vec![("X".into(), "a\r\nY: b".into())];
    let mut c = Client::new(options, Cancel::new().unwrap());
    assert!(matches!(fetch(&mut c, &server.url("/")).unwrap_err().kind, Kind::Malformed(_)));
}

#[test]
fn genom_en_proxy() {
    // The server does not exist: everything must come from the proxy, and nothing may go around it.
    let proxy = Server::new(|r, s| match r.path.as_str() {
        "http://tv.invalid/a?b=1" => respond(s, "302 Found", "Location: http://annan.invalid:81/c\r\n", b""),
        "http://annan.invalid:81/c" => respond(s, "200 OK", "", b"hej"),
        _ => respond(s, "403 Forbidden", "", b""),
    });
    let mut options = hasty();
    options.proxy = Some(Url::parse(&format!("http://namn:l%40sen@127.0.0.1:{}", proxy.port)).unwrap());
    let mut c = Client::new(options.clone(), Cancel::new().unwrap());
    assert_eq!(fetch(&mut c, "http://a:b@tv.invalid/a?b=1").unwrap(), b"hej");
    assert_eq!(fetch(&mut c, "https://tv.invalid/hemlis").unwrap_err().kind, Kind::Status { code: 403, retry_after: None });
    let requests = proxy.requests();
    for r in &requests {
        assert!(r.head.contains("\r\nProxy-Authorization: Basic bmFtbjpsQHNlbg==\r\n"), "{}", r.head);
    }
    assert!(requests[0].head.contains("\r\nHost: tv.invalid\r\n") && requests[0].head.contains("\r\nAuthorization: "));
    assert!(requests[1].head.contains("\r\nHost: annan.invalid:81\r\n") && !requests[1].head.contains("\r\nAuthorization: "));
    let last = &requests[2].head;
    assert!(last.starts_with("CONNECT tv.invalid:443 HTTP/1.1\r\nHost: tv.invalid:443\r\n") && !last.contains("hemlis"), "{last}");
    // A dead proxy gives an error, although the server can be reached directly.
    let server = Server::new(|_, s| respond(s, "200 OK", "", b"x"));
    let dead = std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    options.proxy = Some(Url::parse(&format!("http://127.0.0.1:{dead}")).unwrap());
    let mut c = Client::new(options, Cancel::new().unwrap());
    assert!(fetch(&mut c, &server.url("/")).is_err() && server.requests().is_empty());
}

#[test]
fn elaka_svar_ger_ett_fel_i_tid() {
    let server = Server::new(|r, s| {
        let mut say = |text: &str| s.write_all(text.as_bytes()).is_ok();
        match r.path.as_str() {
            "/snurra" => say("HTTP/1.1 301 X\r\nLocation: /snurra\r\nContent-Length: 0\r\n\r\n"),
            "/utan-mal" => say("HTTP/1.1 301 X\r\nContent-Length: 0\r\n\r\n"),
            "/till-ftp" => say("HTTP/1.1 301 X\r\nLocation: ftp://hemlis:hemlis@x/\r\nContent-Length: 0\r\n\r\n"),
            "/kort" => say("HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nkort") && false,
            "/tva-langder" => say("HTTP/1.1 200 OK\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\nhejsan"),
            "/minus" => say("HTTP/1.1 200 OK\r\nContent-Length: -5\r\n\r\nhejsan"),
            "/fel-bit" => say("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n-1\r\nhej\r\n"),
            "/stor-bit" => say("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nffffffffffffffff\r\nhej\r\n") && false,
            "/fel-slut" => say("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nhej\r\n0\r\n\r\n"),
            "/inte-http" => say("SSH-2.0-prov\r\n\r\n"),
            "/stor" => say("HTTP/1.1 200 OK\r\nContent-Length: 99999999999\r\n\r\nhej"),
            "/packad" => say("HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 3\r\n\r\nhej"),
            "/tyst" => {
                std::thread::sleep(Duration::from_secs(2));
                false
            }
            "/langt-huvud" => {
                say("HTTP/1.1 200 OK\r\n");
                while s.write_all(&[b'X'; 4096]).is_ok() {}
                false
            }
            "/manga-rader" => say(&format!("HTTP/1.1 200 OK\r\n{}\r\n", "A: b\r\n".repeat(5000))),
            "/utan-slut" => {
                say("HTTP/1.1 200 OK\r\n\r\n");
                while s.write_all(&[b'X'; 4096]).is_ok() {}
                false
            }
            "/droppar" => {
                // One byte at a time: never silent, but never finished.
                for byte in b"HTTP/1.1 200 OK\r\nX: ".iter().chain([b'x'; 200].iter()) {
                    if s.write_all(&[*byte]).is_err() {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(20));
                }
                false
            }
            "/besked" => {
                while s.write_all(b"HTTP/1.1 100 Continue\r\n\r\n").is_ok() {}
                false
            }
            _ => {
                reset(s);
                false
            }
        }
    });
    let mut seen = Vec::new();
    for (path, right) in [
        ("/snurra", (|k| *k == Kind::Redirects) as fn(&Kind) -> bool),
        ("/utan-mal", |k| matches!(k, Kind::Malformed(_))),
        ("/till-ftp", |k| matches!(k, Kind::Address(_))),
        ("/kort", |k| *k == Kind::Closed),
        ("/tva-langder", |k| matches!(k, Kind::Malformed(_))),
        ("/minus", |k| matches!(k, Kind::Malformed(_))),
        ("/fel-bit", |k| matches!(k, Kind::Malformed(_))),
        ("/stor-bit", |k| *k == Kind::Closed),
        ("/fel-slut", |k| matches!(k, Kind::Malformed(_))),
        ("/inte-http", |k| matches!(k, Kind::Malformed(_))),
        ("/stor", |k| matches!(k, Kind::TooLarge(_))),
        ("/packad", |k| matches!(k, Kind::Unsupported(_))),
        ("/tyst", |k| *k == Kind::Timeout),
        ("/langt-huvud", |k| matches!(k, Kind::TooLarge(_))),
        ("/manga-rader", |k| matches!(k, Kind::TooLarge(_))),
        ("/utan-slut", |k| matches!(k, Kind::TooLarge(_))),
        ("/droppar", |k| *k == Kind::Timeout),
        ("/besked", |k| matches!(k, Kind::Malformed(_))),
        ("/nollstalls", |k| *k == Kind::Closed || matches!(k, Kind::Io(_))),
    ] {
        let start = Instant::now();
        let error = fetch(&mut client(), &server.url(path)).unwrap_err();
        assert!(right(&error.kind), "{path}: {error:?}");
        assert!(start.elapsed() < Duration::from_millis(1500), "{path}: {:?}", start.elapsed());
        seen.push(format!("{path}: {error}"));
    }
    println!("{}", seen.join("\n"));
    assert_eq!(server.requests().iter().filter(|r| r.path == "/snurra").count(), 11);
}

#[test]
fn fel_visar_aldrig_adressen() {
    let server = Server::new(|r, s| match r.path.as_str() {
        "/live/kalle/hemlis/1.ts?t=hemlis" => respond(s, "302 Found", "Location: /bort/hemlis?hemlis\r\n", b""),
        "/lista/hemlis" => respond(s, "200 OK", "", b"#EXTM3U\n#EXTINF:1,\nhemlis.ts?hemlis\n#EXT-X-ENDLIST\n"),
        "/hemlis-mp4" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-MAP:URI=\"hemlis\"\n#EXTINF:1,\nhemlis.mp4\n"),
        "/text/hemlis" => respond(s, "200 OK", "", b"<html>hemlis</html>"),
        _ => respond(s, "404 Not Found", "", b"hemlis"),
    });
    let place = format!("http://kalle:hemlis@127.0.0.1:{}", server.port);
    for address in [
        format!("{place}/live/kalle/hemlis/1.ts?t=hemlis#hemlis"),
        format!("{place}/hemlis-mp4"),
        format!("{place}/borta/hemlis"),
        "http://kalle:hemlis@finns-inte.invalid/hemlis".into(),
        "http://kalle:hemlis@127.0.0.1:1/hemlis".into(),
        "https://kalle:hem/lis@127.0.0.1:1/hemlis".into(),
        "rtsp://kalle:hemlis@127.0.0.1:1/hemlis".into(),
    ] {
        let shown = match Feed::new(&address, hasty()) {
            Ok(mut feed) => {
                let error = if address.ends_with(":1/hemlis") {
                    // Can be tried again, so the error shows while it waits.
                    let (trouble, cancel) = (feed.trouble(), feed.cancel());
                    let reader = std::thread::spawn(move || everything(&mut feed).unwrap_err());
                    std::thread::sleep(Duration::from_millis(200));
                    let error = trouble.lock().unwrap().clone().unwrap();
                    cancel.cancel();
                    reader.join().unwrap();
                    error
                } else {
                    let start = Instant::now();
                    let error = everything(&mut feed).unwrap_err();
                    assert!(start.elapsed() < Duration::from_secs(8));
                    error
                };
                assert!(["http://", "rtsp://"].iter().any(|s| error.to_string().starts_with(s)), "{error}");
                format!("{error} {error:?} {}", feed_debug(&address))
            }
            Err(error) => format!("{error} {error:?}"),
        };
        println!("{shown}");
        for secret in ["hem", "lis", "kalle", "live", ".ts", "?"] {
            assert!(!shown.replace("finns-inte", "").contains(secret), "{secret} syns: {shown}");
        }
    }
}

fn feed_debug(address: &str) -> String {
    Url::parse(address).map_or(String::new(), |url| format!("{url} {url:?}"))
}

#[cfg(feature = "prov")]
#[test]
fn programmet_visar_aldrig_adressen() {
    // The program itself, with everything it prints. Without a screen and an audio device.
    let server = Server::new(|_, s| respond(s, "404 Not Found", "", b""));
    for (address, more) in [
        (format!("http://kalle:hemlis@127.0.0.1:{}/kalle/hemlis.ts", server.port), &["--device", "null"][..]),
        ("http://kalle:hem/lis@127.0.0.1/hemlis".into(), &[]),
        ("https//kalle:hemlis@127.0.0.1/hemlis".into(), &[]),
        ("http://kalle:hemlis@127.0.0.1/hemlis".into(), &["--wav", "/dev/null"]),
        ("http://kalle:hemlis@127.0.0.1/hemlis".into(), &["--bild", "/dev/null"]),
    ] {
        let output = std::process::Command::new(env!("CARGO_BIN_EXE_dopeplayer"))
            .arg(&address)
            .args(more)
            .env("SDL_VIDEO_DRIVER", "dummy")
            .env("SDL_RENDER_DRIVER", "software")
            .output()
            .unwrap();
        let text = String::from_utf8([output.stdout, output.stderr].concat()).unwrap();
        println!("{}", text.trim());
        assert!(!output.status.success() && !text.is_empty());
        assert!(!text.contains("hem") && !text.contains("lis") && !text.contains("kalle:"), "{text}");
    }
}

#[test]
fn avbryts_pa_en_gang() {
    let server = Server::new(|r, s| {
        if r.path == "/strom" {
            s.write_all(b"HTTP/1.1 200 OK\r\n\r\n").unwrap();
            s.write_all(&packets(10)).unwrap();
        }
        std::thread::sleep(Duration::from_secs(5));
        false
    });
    // Waits for a response, for data, for a server that does not accept, and between two attempts.
    let full = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let full_port = full.local_addr().unwrap().port();
    let mut fill = Vec::new();
    while let Ok(stream) =
        std::net::TcpStream::connect_timeout(&full.local_addr().unwrap(), Duration::from_millis(100))
    {
        fill.push(stream);
    }
    for address in [
        server.url("/svar"), server.url("/strom"), format!("http://127.0.0.1:{full_port}/"), "http://127.0.0.1:1/".into(),
    ] {
        let mut feed = Feed::new(&address, Options::default()).unwrap();
        let cancel = feed.cancel();
        let reader = std::thread::spawn(move || {
            let error = everything(&mut feed).unwrap_err();
            (error, Instant::now())
        });
        std::thread::sleep(Duration::from_millis(300));
        let start = Instant::now();
        cancel.cancel();
        let (error, stopped) = reader.join().unwrap();
        let time = stopped - start;
        println!("avbruten efter {time:?}");
        assert!(error.is_cancelled() && time < Duration::from_millis(50), "{error} {time:?}");
    }
    assert_eq!(server.open_now(), 0);
}

#[test]
fn fil_med_spolning() {
    let data = packets(20_000);
    let served = data.clone();
    // Closes often, and sometimes sends less than it promised.
    let server = Server::single(move |r, s| match r.connection {
        1 | 2 => {
            let from = r.range.unwrap().0;
            let head = format!("Content-Range: bytes {from}-{}/{}\r\n", served.len() - 1, served.len());
            let head = format!("HTTP/1.1 206 X\r\n{head}Content-Length: {}\r\n\r\n", served.len() - from);
            s.write_all(head.as_bytes()).unwrap();
            s.write_all(&served[from..from + 100_000]).unwrap();
            false
        }
        _ => file(r, s, &served) && r.connection != 0,
    });
    let mut feed = Feed::new(&server.url("/film"), hasty()).unwrap();
    let mut part = vec![0; 10_000];
    let mut read = |feed: &mut Feed, from: usize, length: usize| {
        let mut at = from;
        while at < from + length {
            let Chunk::Data(count) = feed.read(&mut part).unwrap() else { panic!() };
            assert!(part[..count] == data[at..at + count], "fel vid {at}");
            at += count;
        }
        at
    };
    read(&mut feed, 0, 50_000);
    assert_eq!(feed.length(), Some(data.len() as u64));
    // Seeks far ahead, a little ahead, a little back, and to the end.
    for (offset, length) in [(2_000_000, 500_000), (2_600_000, 50_000), (1_000_000, 150_000), (0, 10), (3_759_990, 10)] {
        feed.seek(offset as u64).unwrap();
        read(&mut feed, offset, length);
    }
    assert_eq!(feed.read(&mut [0; 10]).unwrap(), Chunk::End);
    feed.seek(3_000_000).unwrap();
    assert_eq!(read(&mut feed, 3_000_000, data.len() - 3_000_000), data.len());
    assert_eq!((server.most_open(), server.refused()), (1, 0));
    println!("{} förbindelser", server.connections());
}

#[test]
fn filen_byts_ut_eller_gar_inte_att_spola() {
    let data = packets(5000);
    let (a, b) = (data.clone(), data.clone());
    // If the whole file comes it is read past up to the right place.
    let whole = Server::new(move |r, s| {
        if r.number == 0 { file(r, s, &b) } else { respond(s, "200 OK", "", &b) }
    });
    let mut feed = Feed::new(&whole.url("/"), hasty()).unwrap();
    feed.read(&mut [0; 1000]).unwrap();
    feed.seek(900_000).unwrap();
    assert!(everything(&mut feed).unwrap().0 == data[900_000..]);
    let changed = Server::new(move |r, s| file(r, s, if r.number == 0 { &a } else { &a[188..] }));
    for (server, why) in [(changed, "has been replaced")] {
        let mut feed = Feed::new(&server.url("/"), hasty()).unwrap();
        let mut part = vec![0; 1000];
        feed.read(&mut part).unwrap();
        feed.seek(900_000).unwrap();
        // The second time the address is tried from the beginning, but it does not help.
        let cancel = feed.cancel();
        let trouble = feed.trouble();
        let reader = std::thread::spawn(move || everything(&mut feed).unwrap_err().to_string());
        std::thread::sleep(Duration::from_millis(500));
        let shown = trouble.lock().unwrap().as_ref().map(ToString::to_string);
        cancel.cancel();
        let error = shown.unwrap_or(reader.join().unwrap());
        assert!(error.contains(why), "{error}");
    }
}

#[test]
fn ipv6() {
    let listener = std::net::TcpListener::bind("[::1]:0").expect("testet behöver IPv6 på den här datorn");
    let port = listener.local_addr().unwrap().port();
    let server = std::thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let mut data = [0; 1000];
        let count = std::io::Read::read(&mut stream, &mut data).unwrap();
        respond(&mut stream, "200 OK", "", b"sex");
        String::from_utf8_lossy(&data[..count]).into_owned()
    });
    assert_eq!(fetch(&mut client(), &format!("http://[::1]:{port}/")).unwrap(), b"sex");
    assert!(server.join().unwrap().contains(&format!("Host: [::1]:{port}\r\n")));
}

/// A service that allows only one connection, and that notices the previous one is gone only when its
/// own thread has woken up and cleaned up, `late` after it left. Returns how many were refused.
fn strict(size: usize, late: Duration) -> (u16, Arc<AtomicUsize>) {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let refused = Arc::new(AtomicUsize::new(0));
    let (told, open) = (refused.clone(), Arc::new(AtomicUsize::new(0)));
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { continue };
            let free = open.fetch_add(1, Ordering::SeqCst) == 0;
            let (told, open) = (told.clone(), open.clone());
            std::thread::spawn(move || {
                let mut head = Vec::new();
                let mut byte = [0];
                while !head.ends_with(b"\r\n\r\n") && stream.read(&mut byte).is_ok_and(|n| n > 0) {
                    head.push(byte[0]);
                }
                if free {
                    let head = String::from_utf8_lossy(&head).into_owned();
                    let from: usize = head.split("Range: bytes=").nth(1).and_then(|r| r.split('-').next()?.parse().ok()).unwrap_or(0);
                    let answer = format!("HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {from}-{}/{size}\r\nContent-Length: {}\r\n\r\n", size - 1, size - from);
                    let part = [0x47; 64 << 10];
                    let mut left = size - from;
                    let mut fine = stream.write_all(answer.as_bytes()).is_ok();
                    while fine && left > 0 {
                        let count = left.min(part.len());
                        fine = stream.write_all(&part[..count]).is_ok();
                        left -= count;
                    }
                    std::thread::sleep(late);
                } else {
                    told.fetch_add(1, Ordering::SeqCst);
                    let _ = stream.write_all(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
                }
                open.fetch_sub(1, Ordering::SeqCst);
            });
        }
    });
    (port, refused)
}

#[test]
fn hopp_i_en_film_hos_en_tjanst_som_nekar_en_andra() {
    const SIZE: usize = 400 << 20;
    const JUMPS: usize = 40;
    for (name, late) in [("genast", 0), ("efter 5 ms", 5), ("efter 60 ms", 60)] {
        let (port, refused) = strict(SIZE, Duration::from_millis(late));
        let mut feed = Feed::new(&format!("http://127.0.0.1:{port}/film.mp4"), Options::default()).unwrap();
        let mut part = vec![0; 64 << 10];
        let mut read = |feed: &mut Feed| while !matches!(feed.read(&mut part).unwrap(), Chunk::Data(_)) {};
        read(&mut feed);
        let mut times: Vec<f64> = (0..JUMPS)
            .map(|n| {
                (0..10).for_each(|_| read(&mut feed));
                let begun = Instant::now();
                feed.seek(((n * 7919) % 97 * (SIZE / 100)) as u64).unwrap();
                read(&mut feed);
                begun.elapsed().as_secs_f64() * 1000.0
            })
            .collect();
        times.sort_by(f64::total_cmp);
        // The one that cleans up at once never refuses us, and a slow one gets at most one more request per
        // seek.
        let refused = refused.load(Ordering::SeqCst);
        assert!(times[JUMPS / 2] < if late < 15 { 60.0 } else { 300.0 } && refused <= if late < 15 { JUMPS / 10 } else { JUMPS + 4 }, "{name}: {refused}, {times:.0?}");
        println!("{name}: {} av {JUMPS} hopp nekades, {:.1} ms i mitten, {:.1} ms som mest", refused, times[JUMPS / 2], times[JUMPS - 1]);
    }
}

/// An archive that ends "now" is longer for each request. It is the same file, also with a new tag if
/// what we already have is unchanged. A shorter file, or one with other content, is a different one.
#[test]
fn filen_vaxer_medan_den_lases() {
    let data = packets(20_000);
    let half = data.len() / 2;
    let step = 188 * 100;
    let mut changed = data.clone();
    changed.iter_mut().skip(100).step_by(188).for_each(|b| *b ^= 1);
    // `asked`: how many requests after the first, when the reading continues and after a seek.
    for (name, tags, by, partial, same, asked) in [
        ("växt, utan märke", ["", ""], step as i64, true, true, [1, 1]),
        ("växt, samma märke", ["\"a\"", "\"a\""], step as i64, true, true, [1, 1]),
        ("växt, annat märke", ["\"a\"", "\"b\""], step as i64, true, true, [2, 3]),
        ("växt, märket kom sedan", ["", "\"b\""], step as i64, true, true, [2, 3]),
        ("växt, märket försvann", ["\"a\"", ""], step as i64, true, true, [2, 3]),
        ("lika lång, annat märke", ["\"a\"", "\"b\""], 0, true, false, [0, 0]),
        ("krympt, utan märke", ["", ""], -(step as i64), true, false, [0, 0]),
        ("krympt, samma märke", ["\"a\"", "\"a\""], -(step as i64), true, false, [0, 0]),
        ("växt, hela filen", ["", ""], step as i64, false, true, [1, 0]),
        ("krympt, hela filen", ["", ""], -(step as i64), false, false, [0, 0]),
        ("växt, hela filen, annat märke", ["\"a\"", "\"b\""], step as i64, false, true, [1, 0]),
        ("annat i, annat märke", ["\"a\"", "\"b\""], step as i64, true, false, [0, 0]),
        ("annat i, hela filen", ["\"a\"", "\"b\""], step as i64, false, false, [0, 0]),
    ] {
        for jump in [false, true] {
            if jump && !partial {
                continue; // Without ranges it is only possible to continue near the start.
            }
            let served = [data.clone(), if name.starts_with("annat i") { changed.clone() } else { data.clone() }];
            let server = Server::single(move |r, s| {
                let total = (half as i64 + by * r.connection.min(5) as i64) as usize;
                let from = r.range.map_or(0, |r| r.0);
                let tag = tags[r.connection.min(1)];
                let tag = if tag.is_empty() { String::new() } else { format!("ETag: {tag}\r\n") };
                let part = r.connection == 0 || partial;
                let from = if part { from } else { 0 };
                let head = if part { format!("206 X\r\nContent-Range: bytes {from}-{}/{total}\r\n", total - 1) } else { "200 OK\r\n".into() };
                s.write_all(format!("HTTP/1.1 {head}{tag}Content-Length: {}\r\n\r\n", total - from).as_bytes()).unwrap();
                // The first breaks off early, and the rest hold.
                let to = if r.connection == 0 { from + 60_000 } else { total };
                s.write_all(&served[r.connection.min(1)][from..to]).is_ok() && r.connection > 0
            });
            let mut feed = Feed::new(&server.url("/arkiv.ts"), hasty()).unwrap();
            let mut part = vec![0; 10_000];
            let mut at = 0;
            while at < 60_000 {
                let Chunk::Data(count) = feed.read(&mut part).unwrap() else { panic!("{name}") };
                assert!(part[..count] == data[at..at + count], "{name}");
                at += count;
            }
            assert_eq!(feed.length(), Some(half as u64), "{name}");
            if jump {
                at = 1_000_000;
                feed.seek(at as u64).unwrap();
            }
            let (cancel, trouble) = (feed.cancel(), feed.trouble());
            let whole = &data;
            std::thread::scope(|scope| {
                let reader = scope.spawn(move || {
                    let from = at;
                    loop {
                        match feed.read(&mut part) {
                            Ok(Chunk::Data(count)) => {
                                assert!(part[..count] == whole[at..at + count], "{name}");
                                at += count;
                            }
                            Ok(Chunk::End) => return (at, at - from, feed.length()),
                            Ok(_) => {}
                            Err(_) => return (at, at - from, feed.length()),
                        }
                    }
                });
                if same {
                    let asked = asked[usize::from(jump)];
                    let end = half + step * asked;
                    assert_eq!(reader.join().unwrap(), (end, end - if jump { 1_000_000 } else { 60_000 }, Some(end as u64)), "{name}, hopp {jump}");
                    assert_eq!((server.connections(), server.most_open()), (1 + asked, 1), "{name}, hopp {jump}");
                } else {
                    std::thread::sleep(Duration::from_millis(300));
                    let shown = trouble.lock().unwrap().as_ref().map(ToString::to_string);
                    cancel.cancel();
                    assert_eq!(reader.join().unwrap().1, 0, "{name}, hopp {jump}: ur en annan fil");
                    assert!(shown.as_ref().is_some_and(|s| s.contains("has been replaced")), "{name}, hopp {jump}: {shown:?}");
                }
            });
        }
    }
}

/// Reads to the end, asks if there is more and reads it. Returns everything, and the answers.
fn read_more(server: &Server, times: usize) -> (Vec<u8>, Vec<(bool, Duration)>, Feed) {
    let mut feed = Feed::new(&server.url("/arkiv.ts"), hasty()).unwrap();
    let (mut all, mut answers, mut part) = (Vec::new(), Vec::new(), vec![0; 50_000]);
    loop {
        match feed.read(&mut part).unwrap() {
            Chunk::Data(count) => all.extend_from_slice(&part[..count]),
            Chunk::End if answers.len() < times => {
                assert_eq!(server.open_now(), 0);
                let begun = Instant::now();
                answers.push((feed.more(), begun.elapsed()));
            }
            Chunk::End => return (all, answers, feed),
            _ => {}
        }
    }
}

/// The end of a file: one request, and only a yes when it is the same file and it is longer.
#[test]
fn finns_det_mer_i_filen() {
    let data = packets(20_000);
    let half = data.len() / 2;
    let mut changed = data.clone();
    changed.iter_mut().skip(100).step_by(188).for_each(|b| *b ^= 1);
    for (name, tags, by, again, code, grows, asked) in [
        ("lika lång", ["\"a\"", "\"a\""], 0, &data, 0, false, 1),
        ("växt", ["\"a\"", "\"a\""], 188_000, &data, 0, true, 1),
        ("växt, utan märke", ["", ""], 188_000, &data, 0, true, 1),
        ("växt, nytt märke", ["\"a\"", "\"b\""], 188_000, &data, 0, true, 2),
        ("annat i, nytt märke", ["\"a\"", "\"b\""], 188_000, &changed, 0, false, 2),
        ("krympt", ["", ""], -188_000, &data, 0, false, 1),
        ("lika lång, svarar ändå", ["", ""], 0, &data, 206, false, 1),
        ("fel", ["", ""], 188_000, &data, 500, false, 1),
        ("inget svar", ["", ""], 188_000, &data, 1, false, 1),
        ("lägger på", ["", ""], 188_000, &data, 2, false, 1),
    ] {
        let served = [data.clone(), again.clone()];
        let server = Server::single(move |r, s| {
            let new = r.connection.min(1);
            let total = (half as i64 + if new == 1 { by } else { 0 }) as usize;
            let from = r.range.map_or(0, |r| r.0);
            let tag = if tags[new].is_empty() { String::new() } else { format!("ETag: {}\r\n", tags[new]) };
            match code {
                1 if new == 1 => std::thread::sleep(Duration::from_secs(3)),
                2 if new == 1 => return false,
                500 if new == 1 => return respond(s, "500 X", "", b""),
                206 if new == 1 => return respond(s, "206 X", &format!("Content-Range: bytes {}-{}/{total}\r\n", from.min(total), total - 1), b""),
                _ => {}
            }
            if from >= total {
                return respond(s, "416 X", "", b"");
            }
            respond(s, "206 X", &format!("{tag}Content-Range: bytes {from}-{}/{total}\r\n", total - 1), &served[new][from..total])
        });
        let (all, answers, feed) = read_more(&server, 1);
        println!("{name}: {:?}, {} frågor", answers[0], server.requests().len());
        let length = if grows { half + 188_000 } else { half };
        assert!(all == data[..length] && feed.length() == Some(length as u64), "{name}: {} av {length}", all.len());
        assert_eq!((answers[0].0, server.requests().len(), server.most_open(), server.open_now()), (grows, 1 + asked, 1, 0), "{name}");
        assert!(answers[0].1 < Duration::from_millis(1000), "{name}: {:?}", answers[0].1);
        assert!(feed.trouble().lock().unwrap().is_none(), "{name}");
    }
}

/// The server makes a new tag every time. From the second time one request is enough.
#[test]
fn nytt_marke_varje_gang() {
    let data = packets(20_000);
    let served = data.clone();
    let server = Server::single(move |r, s| {
        let total = served.len() / 2 + 18_800 * r.number.min(9);
        let from = r.range.map_or(0, |r| r.0);
        respond(s, "206 X", &format!("ETag: \"{total}\"\r\nContent-Range: bytes {from}-{}/{total}\r\n", total - 1), &served[from..total])
    });
    let (all, answers, _) = read_more(&server, 4);
    assert!(all == data[..data.len() / 2 + 18_800 * 5], "{}", all.len());
    assert!(answers.iter().all(|a| a.0));
    assert_eq!((server.requests().len(), server.most_open()), (1 + 2 + 3, 1));
}
