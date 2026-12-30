//! Live in one piece, when the server behaves badly.
use super::server::{Server, reset, respond};
use super::{hasty, packets};
use dopeplayer::net::{Cause, Chunk, Feed, Options};
use std::io::Write;
use std::time::{Duration, Instant};

/// Reads until that many bytes have come. Also returns the interruptions and where they came.
fn read(feed: &mut Feed, want: usize) -> (Vec<u8>, Vec<usize>) {
    let (mut data, mut breaks) = (Vec::new(), Vec::new());
    let mut part = vec![0; 4096];
    let start = Instant::now();
    while data.len() < want {
        assert!(start.elapsed() < Duration::from_secs(20));
        match feed.read(&mut part).unwrap() {
            Chunk::Data(count) => data.extend_from_slice(&part[..count]),
            Chunk::Lost => breaks.push(data.len()),
            other => panic!("{other:?}"),
        }
    }
    (data, breaks)
}

#[test]
fn hamtar_igen_vad_som_an_hander() {
    // Each connection gives ten packets and breaks in its own way.
    let piece = 10 * 188;
    let server = Server::single(move |r, s| {
        let n = r.connection;
        let data = &packets(80)[n.min(7) * piece..][..piece];
        let start = b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n";
        let mut ok = |parts: &[&[u8]]| parts.iter().for_each(|p| s.write_all(p).unwrap());
        match n {
            0 => ok(&[start, b"\r\n", data]),
            1 => {
                ok(&[start, b"Content-Length: 1000000\r\n\r\n", data]);
                std::thread::sleep(Duration::from_millis(100));
                reset(s);
            }
            // Silent, with the connection open.
            2 => {
                ok(&[start, b"\r\n", data]);
                std::thread::sleep(Duration::from_secs(8));
            }
            3 => return respond(s, "503 Busy", "", b"upptaget"),
            // Chunks, and an interruption in the middle of one.
            4 => ok(&[start, b"Transfer-Encoding: chunked\r\n\r\n1000\r\n", data]),
            // A web page instead of a live stream.
            5 => return respond(s, "200 OK", "", b"<html>Kontot</html>"),
            // Drips: never entirely silent.
            6 => {
                ok(&[start, b"\r\n", data]);
                while s.write_all(&[0x47]).is_ok() {
                    std::thread::sleep(Duration::from_millis(50));
                }
            }
            _ => {
                ok(&[start, b"\r\n", data]);
                std::thread::sleep(Duration::from_secs(8));
            }
        }
        false
    });
    let start = Instant::now();
    let options = Options { waits: 0.02, ..hasty() };
    let mut feed = Feed::new(&server.url("/1.ts"), options).unwrap();
    let (data, breaks) = read(&mut feed, 6 * piece);
    println!("sju avbrott på {:?}, bröts vid {breaks:?}", start.elapsed());
    assert_eq!(breaks.len(), 5);
    let all = packets(80);
    assert!(data.starts_with(&all[..3 * piece]) && data[breaks[2]..].starts_with(&all[4 * piece..5 * piece]));
    assert_eq!((server.connections(), server.most_open(), server.refused()), (8, 1, 0));
    assert_eq!(feed.trouble().lock().unwrap().clone(), None);
    drop(feed);
    assert_eq!(server.open_now(), 0);
}

#[test]
fn ger_upp_bara_om_det_aldrig_har_fungerat() {
    let codes = ["404 Not Found", "418 Nej"];
    let server = Server::new(move |r, s| respond(s, codes[usize::from(r.path == "/upptagen")], "", b""));
    let mut part = [0; 100];
    let start = Instant::now();
    assert!(Feed::new(&server.url("/borta"), hasty()).unwrap().read(&mut part).is_err());
    assert!(start.elapsed() < Duration::from_millis(200), "det som inte finns kommer inte");
    assert_eq!(server.requests().len(), 1);
    // An account can be busy for a while: 0, 1, 2 and 2 seconds.
    assert!(Feed::new(&server.url("/upptagen"), hasty()).unwrap().read(&mut part).is_err());
    let times: Vec<Instant> = server.requests()[1..].iter().map(|r| r.time).collect();
    let waits: Vec<u64> = times.windows(2).map(|w| (w[1] - w[0]).as_millis() as u64).collect();
    println!("mellan försöken: {waits:?} ms");
    assert_eq!(waits.iter().map(|w| (w + 100) / 1000).collect::<Vec<_>>(), [0, 1, 2, 2]);
}

#[test]
fn backar_nar_forbindelser_dor_direkt() {
    let server = Server::single(|_, s| {
        s.write_all(b"HTTP/1.1 200 OK\r\n\r\n").and_then(|()| s.write_all(&packets(20))).unwrap();
        false
    });
    let mut feed = Feed::new(&server.url("/"), hasty()).unwrap();
    read(&mut feed, 3 * 20 * 188);
    let times: Vec<Instant> = server.requests().iter().map(|r| r.time).collect();
    let waits: Vec<u128> = times.windows(2).map(|w| (w[1] - w[0]).as_millis()).collect();
    println!("mellan förbindelserna: {waits:?} ms");
    assert!(waits[0] < 200 && (3000..3300).contains(&waits[1]), "{waits:?}");
}

#[test]
fn orsaken_syns_och_styr_hur_ofta_vi_fragar() {
    let server = Server::single(|r, s| match r.path.as_str() {
        "/fullt" => respond(s, "403 Forbidden", "", b"<h1>Max connections reached</h1>"),
        "/407" => respond(s, "407 Proxy Authentication Required", "", b""),
        "/403" => respond(s, "403 Forbidden", "", b""),
        "/nekat" => respond(s, "401 Unauthorized", "", b""),
        "/slut" => respond(s, "200 OK", "", b"<html>Your subscription has expired</html>"),
        // The page never arrives: that must not take long.
        "/seg" => {
            let _ = s.write_all(b"HTTP/1.1 404 Not Found\r\nContent-Length: 100\r\n\r\nabc");
            std::thread::sleep(Duration::from_secs(2));
            false
        }
        _ => respond(s, "458 Full", "", b""),
    });
    for (path, cause, tries) in [
        ("/fullt", Cause::Full, 5), ("/458", Cause::Full, 5), ("/nekat", Cause::Login, 2), ("/407", Cause::Missing, 2), ("/403", Cause::Blocked, 2), ("/slut", Cause::Login, 2), ("/seg", Cause::Missing, 1),
    ] {
        let before = server.requests().len();
        let start = Instant::now();
        let mut feed = Feed::new(&server.url(path), Options { waits: 0.01, ..hasty() }).unwrap();
        assert!(feed.read(&mut [0; 100]).is_err());
        assert_eq!((feed.cause(), server.requests().len() - before), (Some(cause), tries), "{path}");
        assert!(start.elapsed() < Duration::from_secs(1), "{path}: {:?}", start.elapsed());
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// A service answers 407 on some channels, while the others work.
#[test]
fn en_nekad_kanal_sags_fort_men_ett_upptaget_konto_far_tid() {
    let server = Server::single(|r, s| match r.path.as_str() {
        "/nekad" => respond(s, "407 Proxy Authentication Required", "", b""),
        // The previous channel counts for a while longer.
        "/ny" if r.connection < 6 => respond(s, "403 Forbidden", "", b""),
        _ => {
            s.write_all(b"HTTP/1.1 200 OK\r\n\r\n").and_then(|()| s.write_all(&packets(20))).unwrap();
            std::thread::sleep(Duration::from_millis(200));
            false
        }
    });
    let options = hasty();
    let open = |path: &str| Feed::new(&server.url(path), options.clone()).unwrap();
    let mut part = [0; 4000];
    let mut feed = open("/nekad");
    let start = Instant::now();
    assert!(feed.read(&mut part).is_err());
    println!("nekad på {:?}", start.elapsed());
    assert!(start.elapsed() < Duration::from_millis(1500) && feed.cause() == Some(Cause::Missing));
    // The connection numbers so far: 0 and 1. This one is 2, and the next channel is refused three times.
    let mut feed = open("/gammal");
    assert!(feed.read(&mut part).is_ok());
    drop(feed);
    let start = Instant::now();
    assert!(open("/ny").read(&mut part).is_ok(), "det gick över");
    println!("upptaget konto: {:?}", start.elapsed());
    // 407 is never a busy account, not even soon after another channel.
    let before = server.requests().len();
    assert!(open("/nekad").read(&mut part).is_err());
    assert_eq!(server.requests().len() - before, 2);
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}
