//! Files on servers that cause trouble midway: archives that grow, a web page instead of the file,
//! ranges that are promised but never given, and addresses that are valid only once. The requests are
//! counted.
use super::server::{Request, Server, file, reset, respond};
use super::{everything, hasty, packets};
use dopeplayer::net::http::Note;
use dopeplayer::net::{Cause, Chunk, Feed, Options};
use std::io::Write;
use std::net::TcpStream;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

/// A range of the file with a tag, at no more than this many bytes per second.
fn slowly(r: &Request, s: &mut TcpStream, data: &[u8], tag: &str, rate: usize) -> bool {
    let from = r.range.map_or(0, |r| r.0);
    if from >= data.len() {
        return respond(s, "416 X", "", b"");
    }
    let (total, begun) = (data.len(), Instant::now());
    let head = format!("HTTP/1.1 206 X\r\nETag: \"{tag}\"\r\nContent-Range: bytes {from}-{}/{total}\r\nContent-Length: {}\r\n\r\n", total - 1, total - from);
    let mut fine = s.write_all(head.as_bytes()).is_ok();
    for (n, part) in data[from..].chunks(10_000).enumerate() {
        if !fine {
            return false;
        }
        std::thread::sleep(Duration::from_secs_f64((n * 10_000) as f64 / rate as f64).saturating_sub(begun.elapsed()));
        fine = s.write_all(part).is_ok();
    }
    fine
}

/// Reads `length` bytes and checks that they are right.
fn read(feed: &mut Feed, data: &[u8], from: usize, length: usize) {
    let (mut at, mut part) = (from, vec![0; 64 << 10]);
    while at < from + length {
        match feed.read(&mut part).unwrap() {
            Chunk::Data(count) => {
                assert!(part[..count] == data[at..at + count], "fel vid {at}");
                at += count;
            }
            Chunk::Nothing => {}
            other => panic!("{other:?} vid {at}"),
        }
    }
}

/// The player reads the end first, for the length, and then seeks back. Meanwhile the file has grown
/// and got a new tag. What is compared is then the end, and the way there must not be read.
#[test]
fn tillbaka_fran_slutet_i_ett_arkiv_som_vaxer() {
    const HALF: usize = 188 * 70_000;
    let data = packets(80_000);
    let mut changed = data.clone();
    changed.iter_mut().skip(100).step_by(188).for_each(|b| *b ^= 1);
    for same in [true, false] {
        let served = [data.clone(), if same { data.clone() } else { changed.clone() }];
        let server = Server::single(move |r, s| {
            let total = HALF + 188 * 100 * r.number;
            // The first seek takes three requests.
            slowly(r, s, &served[usize::from(r.number > 3)][..total], &total.to_string(), 500_000)
        });
        let mut feed = Feed::new(&server.url("/arkiv.ts"), hasty()).unwrap();
        read(&mut feed, &data, 0, 1000);
        feed.seek(HALF as u64 - 100_000).unwrap();
        read(&mut feed, &data, HALF - 100_000, 50_000);
        for (n, to) in [16_384, 6_000_000, 1_000_000].into_iter().enumerate() {
            let (begun, before) = (Instant::now(), server.requests().len());
            feed.seek(to as u64).unwrap();
            if !same {
                let (trouble, cancel) = (feed.trouble(), feed.cancel());
                let reader = std::thread::spawn(move || everything(&mut feed).map(|a| a.0.len()));
                std::thread::sleep(Duration::from_millis(500));
                let shown = trouble.lock().unwrap().as_ref().map(ToString::to_string);
                cancel.cancel();
                assert!(reader.join().unwrap().is_err() && shown.as_ref().is_some_and(|s| s.contains("has been replaced")), "{shown:?}");
                break;
            }
            read(&mut feed, &data, to, 30_000);
            let (time, asked) = (begun.elapsed().as_secs_f64(), server.requests().len() - before);
            println!("hopp {n} till {to}: {time:.2} s, {asked} frågor");
            assert!(time < 1.5 && asked <= 3, "{time:.2} s, {asked} frågor");
        }
        assert_eq!((server.most_open(), server.refused()), (1, 0));
    }
}

/// A film that breaks at `cut`. Then the server answers with `page` this many times.
fn interrupted(data: Vec<u8>, cut: usize, times: usize, page: impl Fn(&mut TcpStream) -> bool + Send + Sync + 'static) -> Server {
    Server::single(move |r, s| {
        if (1..=times).contains(&r.number) {
            return page(s);
        }
        if r.number > 0 {
            return file(r, s, &data);
        }
        let head = format!("HTTP/1.1 206 X\r\nContent-Range: bytes 0-{}/{}\r\nContent-Length: {}\r\n\r\n", data.len() - 1, data.len(), data.len());
        s.write_all(head.as_bytes()).and_then(|()| s.write_all(&data[..cut])).is_ok() && false
    })
}

/// A web page instead of the file is an error that can pass, like a 503.
#[test]
fn en_webbsida_mitt_i_filmen() {
    let data = packets(20_000);
    let html = |s: &mut TcpStream| respond(s, "200 OK", "Content-Type: text/html; charset=utf-8\r\n", b"<html><h1>Vi \xc3\xa4r strax tillbaka</h1></html>");
    let bare = |s: &mut TcpStream| respond(s, "200 OK", "", b"\r\n<!DOCTYPE html><html>nginx</html>");
    let json = |s: &mut TcpStream| respond(s, "200 OK", "Content-Type: application/json\r\n", b"{\"status\":\"busy\"}");
    // Without a length, and longer than where the film had got to.
    let long = |s: &mut TcpStream| s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n").and_then(|()| s.write_all(&[b' '; 200_000])).is_ok() && false;
    type Page = fn(&mut TcpStream) -> bool;
    let pages: [(&str, Page, usize); 5] = [("html", html, 1_000_000), ("utan sort", bare, 1_000_000), ("json", json, 1_000_000), ("html i början", html, 100_000), ("lång i början", long, 100_000)];
    for (name, page, cut) in pages {
        for times in [1, 3] {
            let server = interrupted(data.clone(), cut, times, page);
            let mut feed = Feed::new(&server.url("/film"), Options { waits: 0.05, ..hasty() }).unwrap();
            let (got, events) = everything(&mut feed).unwrap_or_else(|e| panic!("{name}, {times}: {e}"));
            assert!(got == data && events.is_empty(), "{name}: {} av {}", got.len(), data.len());
            assert_eq!((server.requests().len(), server.most_open()), (2 + times, 1), "{name}");
        }
    }
    // If it never passes it ends after as many attempts as with 503.
    let down = |s: &mut TcpStream| respond(s, "503 X", "", b"");
    let full = |s: &mut TcpStream| respond(s, "200 OK", "Content-Type: text/html\r\n", b"<html>Maximum connections reached</html>");
    let ways: [(&str, Page, Cause); 3] = [("503", down, Cause::Down), ("html", html, Cause::Format), ("fullt", full, Cause::Full)];
    for (name, page, cause) in ways {
        let server = interrupted(data.clone(), 1_000_000, usize::MAX, page);
        let mut feed = Feed::new(&server.url("/film"), Options { waits: 0.005, ..hasty() }).unwrap();
        let error = everything(&mut feed).unwrap_err();
        println!("{name}: {error}, {} frågor", server.requests().len());
        assert_eq!((error.cause(), server.requests().len()), (cause, 10), "{name}");
    }
    // On the very first request it is as before.
    let server = Server::single(move |_, s| html(s));
    let begun = Instant::now();
    let error = everything(&mut Feed::new(&server.url("/film"), Options { waits: 0.05, ..hasty() }).unwrap()).unwrap_err();
    println!("först: {error}, {} frågor, {:?}", server.requests().len(), begun.elapsed());
    assert_eq!((error.cause(), server.requests().len()), (Cause::Format, 5));
}

const PROMISE: &str = "Accept-Ranges: bytes\r\nETag: \"a\"\r\n";

/// The server promises ranges but always sends the whole file. Then it cannot be seeked, but it can be
/// played.
#[test]
fn delar_som_utlovas_men_aldrig_ges() {
    let data = packets(20_000);
    for (name, size, asked) in [("stor", data.len(), 2), ("liten", 188 * 1000, 1)] {
        let served = data[..size].to_vec();
        let server = Server::single(move |_, s| respond(s, "200 OK", PROMISE, &served));
        let mut feed = Feed::new(&server.url("/film"), hasty()).unwrap();
        read(&mut feed, &data, 0, 1000);
        assert_eq!(feed.length().is_none(), name == "stor", "{name}");
        drop(feed);
        let mut feed = Feed::new(&server.url("/film"), hasty()).unwrap();
        let before = server.requests().len();
        let (got, events) = everything(&mut feed).unwrap();
        assert!(got == data[..size] && events.is_empty(), "{name}: {}", got.len());
        assert_eq!((server.requests().len() - before, server.most_open(), server.refused()), (asked, 1, 0), "{name}");
    }
}

/// Other servers answer with the whole file only when the whole of it is asked for. They give ranges.
#[test]
fn hela_filen_forst_och_sedan_delar() {
    let data = packets(20_000);
    // The second request goes well, is refused, or gets a web page. The film plays anyway.
    for (name, second) in [("bra", ""), ("503", "503 X"), ("403", "403 X"), ("sida", "200 OK"), ("inget svar", "tyst")] {
        let served = data.clone();
        let server = Server::single(move |r, s| match r.number {
            0 => respond(s, "200 OK", PROMISE, &served),
            1 if second == "tyst" => {
                std::thread::sleep(Duration::from_secs(1));
                false
            }
            1 if !second.is_empty() => respond(s, second, "Content-Type: text/html\r\n", b"<html>nej</html>"),
            _ => file(r, s, &served),
        });
        let mut feed = Feed::new(&server.url("/film"), Options { waits: 0.05, ..hasty() }).unwrap();
        read(&mut feed, &data, 0, 700_000);
        assert_eq!(feed.length(), Some(data.len() as u64), "{name}");
        feed.seek(3_000_000).unwrap();
        read(&mut feed, &data, 3_000_000, data.len() - 3_000_000);
        println!("{name}: {} frågor", server.requests().len());
        assert!(server.requests().len() <= 3 + usize::from(!second.is_empty()) + usize::from(name == "403") && server.most_open() == 1, "{name}");
    }
}

/// If seeking is impossible it is still possible to continue a TS that breaks, without anything coming
/// twice. A file that is replaced before anything has played is the new file.
#[test]
fn hela_filen_bryts_eller_byts_ut() {
    let data = packets(20_000);
    let served = data.clone();
    let server = Server::single(move |r, s| {
        let to = if r.number == 1 { 1_000_000 } else { served.len() };
        s.write_all(format!("HTTP/1.1 200 OK\r\n{PROMISE}Content-Length: {}\r\n\r\n", served.len()).as_bytes()).and_then(|()| s.write_all(&served[..to])).is_ok() && r.number != 1
    });
    let (got, events) = everything(&mut Feed::new(&server.url("/film"), hasty()).unwrap()).unwrap();
    assert!(got == data && events.is_empty(), "{} {events:?}", got.len());
    assert_eq!((server.requests().len(), server.most_open()), (3, 1));
    let served = data.clone();
    let server = Server::single(move |r, s| respond(s, "200 OK", PROMISE, if r.number == 0 { &served } else { &served[188 * 5000..] }));
    let (got, _) = everything(&mut Feed::new(&server.url("/film"), hasty()).unwrap()).unwrap();
    assert!(got == data[188 * 5000..], "{}", got.len());
}

/// The address we are sent to is valid only once.
#[test]
fn en_adress_som_bara_galler_en_gang() {
    let data = packets(20_000);
    for code in [401, 403, 404, 410] {
        let (served, valid) = (data.clone(), AtomicUsize::new(0));
        let server = Server::single(move |r, s| {
            if r.path == "/film" {
                valid.store(r.number + 1, Ordering::SeqCst);
                return respond(s, "302 X", &format!("Location: /t/{}\r\n", r.number + 1), b"");
            }
            let mine = r.path.strip_prefix("/t/").and_then(|n| n.parse().ok()).unwrap();
            if valid.compare_exchange(mine, 0, Ordering::SeqCst, Ordering::SeqCst).is_err() {
                return respond(s, &format!("{code} X"), "", b"");
            }
            file(r, s, &served)
        });
        let mut feed = Feed::new(&server.url("/film"), hasty()).unwrap();
        read(&mut feed, &data, 0, 50_000);
        for (n, to) in [2_000_000, 1_000_000, 3_000_000].into_iter().enumerate() {
            let (begun, before) = (Instant::now(), server.requests().len());
            feed.seek(to as u64).unwrap();
            read(&mut feed, &data, to, 10_000);
            let (time, paths) = (begun.elapsed(), server.requests()[before..].iter().map(|r| r.path.clone()).collect::<Vec<_>>());
            println!("{code}, hopp {n}: {time:.0?}, {paths:?}");
            // The first time we do not know that. A 403 can be our previous connection, and is asked again.
            let most = if n > 0 { 2 } else { 3 + usize::from(code == 403) };
            assert!(time < Duration::from_millis(400) && paths.len() <= most, "{code}, hopp {n}: {time:?} {paths:?}");
        }
        assert!(feed.trouble().lock().unwrap().is_none());
        assert_eq!((server.most_open(), server.refused()), (1, 0));
    }
}

/// When the first address refuses too there are no more requests than before.
#[test]
fn bada_adresserna_nekar() {
    let data = packets(20_000);
    for (code, most) in [(404, 10), (403, 13)] {
        let served = data.clone();
        let server = Server::single(move |r, s| match (r.number, &r.path[..]) {
            (0, _) => respond(s, "302 X", "Location: /t/1\r\n", b""),
            (1, _) => file(r, s, &served),
            _ => respond(s, &format!("{code} X"), "", b""),
        });
        let mut feed = Feed::new(&server.url("/film"), Options { waits: 0.005, ..hasty() }).unwrap();
        read(&mut feed, &data, 0, 50_000);
        feed.seek(2_000_000).unwrap();
        let error = everything(&mut feed).unwrap_err();
        let asked = server.requests().len() - 2;
        println!("{code}: {error}, {asked} frågor");
        // That is how many there were before. A 403 soon after we have hung up is asked again once.
        assert!(asked <= most, "{asked}");
    }
}

/// The server gives ranges first, and then the whole file on a seek. What comes is still the right
/// place.
#[test]
fn delar_forst_och_sedan_hela_filen() {
    let data = packets(40_000);
    // The whole file forever, only once, without a length, and one that breaks on the way there.
    for (name, until) in [("alltid", usize::MAX), ("en gång", 1), ("utan längd", usize::MAX), ("bryts", usize::MAX)] {
        let served = data.clone();
        let server = Server::single(move |r, s| {
            if r.number == 0 || r.number > until {
                return file(r, s, &served);
            }
            if name == "utan längd" {
                return s.write_all(b"HTTP/1.1 200 OK\r\n\r\n").and_then(|()| s.write_all(&served)).is_ok() && false;
            }
            if name == "bryts" && r.number == 1 {
                let head = format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", served.len());
                return s.write_all(head.as_bytes()).and_then(|()| s.write_all(&served[..2_000_000])).is_ok() && false;
            }
            respond(s, "200 OK", "", &served)
        });
        let mut feed = Feed::new(&server.url("/film"), Options { waits: 0.05, ..hasty() }).unwrap();
        read(&mut feed, &data, 0, 50_000);
        for to in [4_000_000, 1_000_000, 6_000_000, 100_000] {
            feed.seek(to as u64).unwrap();
            read(&mut feed, &data, to, 300_000);
        }
        feed.seek(5_000_000).unwrap();
        read(&mut feed, &data, 5_000_000, data.len() - 5_000_000);
        assert_eq!(feed.read(&mut [0; 100]), Ok(Chunk::End), "{name}");
        println!("{name}: {} frågor", server.requests().len());
        // Forward it reads on in the same response, so only the seeks backward ask.
        assert!(server.requests().len() <= 7 && server.most_open() == 1, "{name}: {}", server.requests().len());
    }
}

/// The request that tests the promise of ranges gets no response, and then the whole file comes every
/// time.
#[test]
fn loftet_om_delar_far_inget_svar() {
    let data = packets(20_000);
    let served = data.clone();
    let server = Server::single(move |r, s| if r.number == 1 { false } else { respond(s, "200 OK", PROMISE, &served) });
    let mut feed = Feed::new(&server.url("/film"), Options { waits: 0.05, ..hasty() }).unwrap();
    read(&mut feed, &data, 0, 700_000);
    feed.seek(3_000_000).unwrap();
    read(&mut feed, &data, 3_000_000, data.len() - 3_000_000);
    assert_eq!(feed.read(&mut [0; 100]), Ok(Chunk::End));
}

/// An empty response with 200 when a film reconnects is an error that can pass.
#[test]
fn tomt_svar_mitt_i_filmen() {
    let data = packets(20_000);
    let empty = |s: &mut TcpStream| respond(s, "200 OK", "", b"");
    let bare = |s: &mut TcpStream| s.write_all(b"HTTP/1.1 200 OK\r\n\r\n").is_ok() && false;
    type Page = fn(&mut TcpStream) -> bool;
    let pages: [(&str, Page); 2] = [("längden noll", empty), ("utan längd", bare)];
    for (name, page) in pages {
        for cut in [100_000, 1_000_000] {
            for times in [1, 3] {
                let server = interrupted(data.clone(), cut, times, page);
                let mut feed = Feed::new(&server.url("/film"), Options { waits: 0.05, ..hasty() }).unwrap();
                let (got, events) = everything(&mut feed).unwrap_or_else(|e| panic!("{name}, {cut}, {times}: {e}"));
                assert!(got == data && events.is_empty(), "{name}: {} av {}", got.len(), data.len());
                assert_eq!((server.requests().len(), server.most_open()), (2 + times, 1), "{name}");
            }
            // If it never passes it ends, as with 503.
            let server = interrupted(data.clone(), cut, usize::MAX - 1, page);
            let error = everything(&mut Feed::new(&server.url("/film"), Options { waits: 0.01, ..hasty() }).unwrap()).unwrap_err();
            println!("{name}, {cut}: {error}, {} frågor", server.requests().len());
            assert!((5..=12).contains(&server.requests().len()), "{name}: {} frågor", server.requests().len());
        }
    }
}

fn told(notes: &dopeplayer::net::http::Notes) -> Vec<String> {
    let notes = notes.lock().unwrap();
    notes.iter().filter_map(|n| if let Note::Again(error) = &n.1 { Some(error.kind.to_string()) } else { None }).collect()
}

/// The server breaks the new connection while it counts the old one. We closed the old one ourselves,
/// so it is not an interruption to report. If it breaks once more it is the server.
#[test]
fn ett_avbrott_som_vi_orsakade_sags_inte() {
    let data = packets(20_000);
    for breaks in [1, 2] {
        let copy = data.clone();
        let server = Server::new(move |r, s| {
            if (1..=breaks).contains(&r.number) {
                reset(s);
                return false;
            }
            slowly(r, s, &copy, "a", 1_000_000)
        });
        // A seek in a file.
        let mut feed = Feed::new(&server.url("/film"), Options::default()).unwrap();
        read(&mut feed, &data, 0, 100_000);
        feed.seek(3_000_000).unwrap();
        let begun = Instant::now();
        read(&mut feed, &data, 3_000_000, 1);
        println!("hopp, {breaks} avbrott, {:.2} s: {:?}", begun.elapsed().as_secs_f64(), told(&feed.notes()));
        assert_eq!(told(&feed.notes()).len(), breaks - 1);
    }
    for breaks in [1, 2] {
        // A switch to another address on the same server.
        let copy = data.clone();
        let server = Server::new(move |r, s| {
            if (1..=breaks).contains(&r.number) {
                reset(s);
                return false;
            }
            slowly(r, s, &copy, "a", 1_000_000)
        });
        let options = Options::default();
        let mut feed = Feed::new(&server.url("/1"), options.clone()).unwrap();
        read(&mut feed, &data, 0, 100_000);
        drop(feed);
        let mut feed = Feed::new(&server.url("/2"), options).unwrap();
        let begun = Instant::now();
        read(&mut feed, &data, 0, 1);
        println!("byte, {breaks} avbrott, {:.2} s: {:?}", begun.elapsed().as_secs_f64(), told(&feed.notes()));
        assert_eq!(told(&feed.notes()).len(), breaks - 1);
    }
}

/// In the middle of a film that no one has touched it is a real interruption, even the first.
#[test]
fn ett_riktigt_avbrott_sags() {
    let data = packets(20_000);
    let copy = data.clone();
    let server = Server::new(move |r, s| {
        if r.number > 0 {
            return slowly(r, s, &copy, "a", 10_000_000);
        }
        let head = format!("HTTP/1.1 206 X\r\nETag: \"a\"\r\nContent-Range: bytes 0-{}/{}\r\nContent-Length: {}\r\n\r\n", copy.len() - 1, copy.len(), copy.len());
        let _ = s.write_all(head.as_bytes()).and_then(|_| s.write_all(&copy[..500_000]));
        std::thread::sleep(Duration::from_millis(100));
        reset(s);
        false
    });
    let mut feed = Feed::new(&server.url("/film"), Options::default()).unwrap();
    read(&mut feed, &data, 0, 1_000_000);
    println!("riktigt avbrott: {:?}", told(&feed.notes()));
    assert_eq!(told(&feed.notes()).len(), 1);
}
