//! Responses without a length from a server that ignores Range: chunked with a clean end, and where the
//! connection is just closed. The requests are counted.
use super::server::{Request, Server, respond};
use super::{everything, hasty, packets};
use dopeplayer::net::{Chunk, Feed, Options};
use std::io::Write;
use std::net::TcpStream;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, PartialEq, Debug)]
enum How {
    Chunked,
    Closed,
}

const BOTH: [How; 2] = [How::Chunked, How::Closed];

/// All of `data` in the way `how`. False when the connection is to be closed.
fn plain(s: &mut TcpStream, how: How, data: &[u8]) -> bool {
    if how == How::Closed {
        let _ = s.write_all(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n").and_then(|()| s.write_all(data));
        return false;
    }
    let mut fine = s.write_all(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n").is_ok();
    for part in data.chunks(10_007) {
        fine &= s.write_all(format!("{:x}\r\n", part.len()).as_bytes()).and_then(|()| s.write_all(part)).and_then(|()| s.write_all(b"\r\n")).is_ok();
    }
    fine && s.write_all(b"0\r\n\r\n").is_ok()
}

fn asked(server: &Server, path: &str) -> usize {
    server.requests().iter().filter(|r: &&Request| r.path == path).count()
}

fn feed(server: &Server, path: &str) -> Feed {
    Feed::new(&server.url(path), Options { waits: 0.05, ..hasty() }).unwrap()
}

#[test]
fn en_fil_som_ar_slut_ar_ingen_kanal() {
    let mkv = [&[0x1a, 0x45, 0xdf, 0xa3][..], &packets(5000)].concat();
    for how in BOTH {
        for (name, data, most) in [("ts", packets(5000), 2), ("stor ts", packets(100_000), 2), ("mkv", mkv.clone(), 1)] {
            let right = data.clone();
            let server = Server::single(move |_, s| plain(s, how, &data));
            let mut feed = feed(&server, "/film");
            let begun = Instant::now();
            let (got, events) = everything(&mut feed).unwrap();
            println!("{how:?} {name}: {} frågor, {:?}", asked(&server, "/film"), begun.elapsed());
            assert!(got == right && events.is_empty(), "{how:?} {name}: {} av {}, {events:?}", got.len(), right.len());
            assert!(asked(&server, "/film") <= most && feed.trouble().lock().unwrap().is_none());
            assert_eq!((server.most_open(), server.refused(), server.open_now()), (1, 0, 0));
            // And the end remains.
            assert_eq!(feed.read(&mut [0; 100]).unwrap(), Chunk::End);
        }
    }
}

/// A file that breaks midway continues where it was, instead of from the start.
#[test]
fn en_bruten_fil_fortsatter() {
    let film = packets(5000);
    let right = film.clone();
    let server = Server::single(move |r, s| {
        let end = [300_000, 600_000, film.len()][r.connection.min(2)];
        let _ = s.write_all(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n");
        let _ = s.write_all(format!("{:x}\r\n", film.len()).as_bytes()).and_then(|()| s.write_all(&film[..end]));
        end == film.len() && s.write_all(b"\r\n0\r\n\r\n").is_ok()
    });
    let (got, events) = everything(&mut feed(&server, "/film")).unwrap();
    assert!(got == right && events.is_empty(), "{} {events:?}", got.len());
    assert!(asked(&server, "/film") <= 4 && server.refused() == 0);
}

/// Channels give something new every time, or the same seconds once more from a memory and then new.
#[test]
fn en_kanal_kopplar_om_efter_ett_rent_slut() {
    let size = 188 * 1000;
    for how in BOTH {
        let server = Server::single(move |r, s| plain(s, how, &packets(5000)[r.connection.min(4) * size..][..size]));
        let mut new = feed(&server, "/kanal");
        let (mut data, mut lost) = (Vec::new(), 0);
        let mut part = vec![0; 64 << 10];
        while data.len() < 5 * size {
            match new.read(&mut part).unwrap() {
                Chunk::Data(count) => data.extend_from_slice(&part[..count]),
                Chunk::Lost => lost += 1,
                other => assert_eq!(other, Chunk::Nothing, "{how:?}"),
            }
        }
        assert!(data == packets(5000) && lost == 4, "{how:?}: {lost}");
        // From the memory: the second time the same beginning, but longer.
        let server = Server::single(move |r, s| plain(s, how, &packets(5000)[..size * (r.connection + 1).min(3)]));
        let (data, events) = everything(&mut feed(&server, "/minne")).unwrap();
        assert!(data == [packets(1000), packets(2000), packets(3000)].concat() && events.len() == 2, "{how:?}: {} {events:?}", data.len());
        // Only tables, and then closed: too little to be a file.
        let server = Server::single(move |_, s| plain(s, how, &packets(20)));
        let mut few = feed(&server, "/tabeller");
        let begun = Instant::now();
        while asked(&server, "/tabeller") < 4 {
            assert!(few.read(&mut part).unwrap() != Chunk::End && begun.elapsed() < Duration::from_secs(10));
        }
    }
}

#[test]
fn listor_och_delar_utan_langd() {
    for how in BOTH {
        for live in [false, true] {
            let begun = Instant::now();
            let server = Server::single(move |r, s| {
                if r.path == "/l" {
                    let end = if live { (4 + begun.elapsed().as_secs() as usize).min(7) } else { 6 };
                    let mut text = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:0\n".to_owned();
                    (0..end).for_each(|n| text += &format!("#EXTINF:1.0,\n{n}.ts\n"));
                    text += if !live || end == 7 { "#EXT-X-ENDLIST\n" } else { "" };
                    return plain(s, how, text.as_bytes());
                }
                let Some(n) = r.path.trim_matches(['/', '.', 't', 's']).parse::<usize>().ok() else { return respond(s, "404 Not Found", "", b"") };
                plain(s, how, &packets(7000)[n * 188_000..][..188_000])
            });
            let mut feed = feed(&server, "/l");
            let (data, events) = everything(&mut feed).unwrap();
            let (first, last) = if live { (1, 7) } else { (0, 6) };
            assert!(data == packets(7000)[first * 188_000..last * 188_000], "{how:?} {live}: {}", data.len());
            assert!(!events.contains(&Chunk::Lost) && !events.contains(&Chunk::Skipped), "{events:?}");
            assert!((first..last).all(|n| asked(&server, &format!("/{n}.ts")) == 1), "{how:?} {live}");
            println!("{how:?}, {}: {} frågor efter listan", if live { "direkt" } else { "färdig" }, asked(&server, "/l"));
            assert!(if live { asked(&server, "/l") <= 8 } else { asked(&server, "/l") == 1 });
            assert_eq!((server.most_open(), server.refused()), (1, 0), "{how:?} {live}");
        }
    }
}
