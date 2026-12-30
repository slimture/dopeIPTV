//! Lists that only point to the stream: M3U with and without a header, PLS and ASX.
use super::rtmp::{How, Rtmp, USUAL, film};
use super::server::{Request, Server, respond};
use super::{hasty, packets};
use dopeplayer::net::{Cause, Chunk, Error, Feed, Options};
use std::io::Write;
use std::net::TcpStream;
use std::time::{Duration, Instant};

fn options() -> Options {
    Options { waits: 0.02, ..hasty() }
}

fn host(r: &Request) -> &str {
    r.head.lines().find_map(|l| l.strip_prefix("Host: ")).unwrap()
}

/// Reads until `enough` bytes have come, or until there is an error.
pub fn some(feed: &mut Feed, enough: usize) -> Result<Vec<u8>, Error> {
    let (mut data, mut part) = (Vec::new(), vec![0; 64 << 10]);
    while data.len() < enough {
        match feed.read(&mut part)? {
            Chunk::Data(count) => data.extend_from_slice(&part[..count]),
            Chunk::End => break,
            _ => {}
        }
    }
    Ok(data)
}

/// A live stream that never ends by itself.
fn channel(s: &mut TcpStream) -> bool {
    let _ = s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n");
    let data = packets(100);
    while s.write_all(&data).is_ok() {
        std::thread::sleep(Duration::from_millis(2));
    }
    false
}

fn answer(r: &Request, s: &mut TcpStream) -> bool {
    let place = format!("http://{}", host(r));
    let text = match &r.path[..] {
        "/kanal" => return channel(s),
        "/ensam" => format!("{place}/kanal\n"),
        "/m3u" => format!("\u{feff}# en kommentar\r\n\r\n{place}/borta\r\n{place}/sida\r\n{place}/kanal\r\n"),
        "/namn" => "#EXTINF:-1,Kanal ett\n#EXTVLCOPT:http-user-agent=x\nkanal\n".into(),
        "/huvud" => format!("#EXTM3U\n#EXTINF:-1 tvg-id=\"x\",Kanal ett\n{place}/kanal\n"),
        "/bart" => format!("#EXTM3U\n{place}/kanal\n"),
        "/pls" => format!("[playlist]\nNumberOfEntries=2\nFile2={place}/kanal\nTitle1=x\nFile1={place}/borta\nVersion=2\n"),
        "/asx" => format!("<ASX version=\"3.0\"><Title>x</Title><Entry><REF HREF = \"{place}/borta?a=1&amp;b=2\"/></Entry><entry><ref href='{place}/kanal'/></entry></ASX>"),
        "/ref" => format!("[Reference]\nRef1={place}/kanal\nRef2={place}/borta\n"),
        "/djupt" => format!("{place}/pls\n"),
        "/rakt" => "#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nbit\n#EXTINF:1,\nbit\n#EXT-X-ENDLIST\n".into(),
        "/bit" => return respond(s, "200 OK", "", &packets(100)),
        "/runt" => format!("{place}/runt\n{place}/runt\n{place}/runt\n"),
        "/borta-alla" => format!("{place}/borta\n{place}/sida\n"),
        "/fil" => "file:///etc/passwd\n".into(),
        "/sida" => "<html>nej</html>".into(),
        path if path.starts_with("/proto-") => format!("#EXTM3U\n#EXTINF:0,x\n{}://hemlis:ord@127.0.0.1:1/a\n", &path[7..]),
        _ => return respond(s, "404 Not Found", "", b""),
    };
    respond(s, "200 OK", "", text.as_bytes())
}

#[test]
fn foljer_listan_till_strommen() {
    for path in ["/ensam", "/m3u", "/namn", "/huvud", "/bart", "/pls", "/asx", "/ref", "/djupt", "/rakt"] {
        let server = Server::single(answer);
        let begun = Instant::now();
        let mut feed = Feed::new(&server.url(path), options()).unwrap();
        let data = some(&mut feed, 30_000).unwrap_or_else(|e| panic!("{path}: {e}"));
        assert!(data.len() >= 30_000 && data[0] == 0x47, "{path}: {}", data.len());
        println!("{path}: {} frågor, {:?}", server.requests().len(), begun.elapsed());
        assert!(begun.elapsed() < Duration::from_secs(1), "{path}");
        assert!(feed.is_live() == (path != "/rakt"), "{path}");
        drop(feed);
        assert_eq!((server.most_open(), server.refused()), (1, 0), "{path}");
    }
}

#[test]
fn fel_i_listan_sags_i_tid() {
    let server = Server::single(answer);
    for (path, cause, words, most) in [("/runt", Cause::Format, "playlists", 12), ("/borta-alla", Cause::Missing, "404", 2), ("/fil", Cause::Denied, "must not be followed", 1)] {
        let (before, begun) = (server.requests().len(), Instant::now());
        let error = some(&mut Feed::new(&server.url(path), options()).unwrap(), 1).unwrap_err();
        println!("{path}: {error}, {} frågor, {:?}", server.requests().len() - before, begun.elapsed());
        assert!(error.cause() == cause && error.to_string().contains(words), "{path}: {error}");
        assert!(server.requests().len() - before <= most + 1 && begun.elapsed() < Duration::from_secs(2), "{path}");
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

#[test]
fn andra_protokoll_foljs_bara_nar_appen_tillater_det() {
    let server = Server::single(answer);
    for name in ["rtsp", "rtsps", "rtmp", "rtmps", "srt", "udp", "rtp", "mms", "ftp"] {
        let (before, begun) = (server.requests().len(), Instant::now());
        let error = some(&mut Feed::new(&server.url(&format!("/proto-{name}")), options()).unwrap(), 1).unwrap_err();
        assert!(error.cause() == Cause::Denied && begun.elapsed() < Duration::from_millis(500), "{name}: {error}");
        assert!(error.to_string().contains("must not be followed") && !error.to_string().contains("hemlis"), "{error}");
        assert_eq!(server.requests().len() - before, 1, "{name}");
    }
    let rtmp = Rtmp::new(&film(USUAL), How { speed: 1.0, ..How::default() });
    let port = rtmp.port;
    let list = Server::single(move |_, s| respond(s, "200 OK", "", format!("#EXTM3U\n#EXTINF:-1,x\nrtmp://127.0.0.1:{port}/a/b\n").as_bytes()));
    let follow = vec!["http".into(), "https".into(), "rtmp".into()];
    let mut feed = Feed::new(&list.url("/l"), Options { follow, ..options() }).unwrap();
    assert!(some(&mut feed, 1000).unwrap().len() >= 1000);
    assert_eq!((list.requests().len(), list.open_now(), feed.list()), (1, 0, Some("RTMP")));
}

/// If an entry cannot be opened, or gives nothing, the next is tried. This applies to all protocols.
#[test]
fn nasta_provas_vad_det_an_ar_for_protokoll() {
    let closed = || std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    let silent = std::net::TcpListener::bind("127.0.0.1:0").unwrap(); // Accepts but never answers.
    let hush = silent.local_addr().unwrap().port();
    let rtmp = Rtmp::new(&film(USUAL), How { speed: 1.0, ..How::default() });
    let follow: Vec<String> = ["http", "rtsp", "rtmp", "srt", "udp"].map(String::from).into();
    let options = || Options { follow: follow.clone(), response_timeout: Duration::from_millis(300), connect_timeout: Duration::from_millis(300), ..options() };
    let bad = [
        format!("rtsp://127.0.0.1:{}/a", closed()), format!("rtsp://127.0.0.1:{hush}/a"), format!("rtmp://127.0.0.1:{}/a/b", closed()), format!("rtmp://127.0.0.1:{hush}/a/b"),
        format!("srt://127.0.0.1:{}", closed()), format!("udp://127.0.0.1:{}", closed()), "rtmp://".into(), "udp://namn:1".into(),
    ];
    let good = format!("rtmp://127.0.0.1:{}/a/b", rtmp.port);
    for first in &bad {
        for last in ["kanal", &good] {
            let text = format!("[playlist]\nFile1={first}\nFile2={last}\n");
            let server = Server::single(move |r, s| if r.path == "/l" { respond(s, "200 OK", "", text.as_bytes()) } else { answer(r, s) });
            let begun = Instant::now();
            let mut feed = Feed::new(&server.url("/l"), options()).unwrap();
            let data = some(&mut feed, 1000).unwrap_or_else(|e| panic!("{first} {last}: {e}"));
            println!("{first}, sedan {last}: {:?}", begun.elapsed());
            assert!(data.starts_with(if last == "kanal" { b"G" } else { b"FLV" }) && begun.elapsed() < Duration::from_secs(2), "{first} {last}");
            assert_eq!(server.requests().iter().filter(|r| r.path == "/l").count(), 1, "listan räcker att läsa en gång");
            drop(feed);
            assert_eq!((server.most_open(), server.refused()), (1, 0));
        }
    }
    // If none of them works that is reported, after as many rounds as for http.
    let text = format!("{}\n{}\n", bad[0], bad[2]);
    let server = Server::single(move |_, s| respond(s, "200 OK", "", text.as_bytes()));
    let begun = Instant::now();
    let error = some(&mut Feed::new(&server.url("/l"), options()).unwrap(), 1).unwrap_err();
    println!("{error}, {} varv, {:?}", server.requests().len(), begun.elapsed());
    assert!(error.cause() == Cause::Down && server.requests().len() == 5 && begun.elapsed() < Duration::from_secs(3), "{error}");
}

/// The address in the list stops being valid midway. Then the list is read once more.
#[test]
fn listan_lases_om_nar_adressen_har_gatt_ut() {
    let server = Server::single(|r, s| match &r.path[..] {
        "/l" => {
            let text = format!("http://{}/{}\n", host(r), if r.connection < 2 { "a" } else { "b" });
            respond(s, "200 OK", "", text.as_bytes())
        }
        "/a" if r.connection < 2 => {
            let _ = s.write_all(&[b"HTTP/1.1 200 OK\r\n\r\n", &packets(100)[..]].concat());
            false
        }
        "/b" => channel(s),
        _ => respond(s, "404 Not Found", "", b""),
    });
    let mut feed = Feed::new(&server.url("/l"), options()).unwrap();
    assert!(some(&mut feed, 60_000).unwrap().len() >= 60_000);
    let paths: Vec<String> = server.requests().iter().map(|r| r.path.clone()).collect();
    println!("{paths:?}");
    assert!(paths[..2] == ["/l", "/a"] && paths.last().unwrap() == "/b" && paths.len() <= 8);
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}
