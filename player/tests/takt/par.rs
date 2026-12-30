//! Picture and sound from separate addresses on the same clock, with their own headers, seeking, pause
//! and an interruption in only one of them.
use super::mp4::seeks;
use super::nat::{alone, server::{Request, Server, file, live, respond}};
use super::{Seen, check, errors, film, watch, watch_until};
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::{Player, Source};
use std::io::Write;
use std::net::TcpStream;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const SOUND: [&str; 3] = ["-vn", "-c:a", "aac"];

fn pair(picture: &str, sound: &str) -> Source {
    let feed = |address: &str, name: &str| {
        let headers = vec![(name.to_owned(), "ja".to_owned()), ("User-Agent".to_owned(), name.to_owned())];
        Feed::new(address, Options { headers, ..Options::default() }).unwrap()
    };
    Source::Net(Box::new(Feed::pair(feed(picture, "X-Bild"), feed(sound, "X-Ljud"))))
}

/// Answers only whoever sends the right headers, and not the other's.
fn guarded(own: &'static str, other: &'static str, give: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> Server {
    Server::single(move |r, s| {
        let right = r.head.contains(&format!("{own}: ja")) && r.head.contains(&format!("User-Agent: {own}")) && !r.head.contains(other);
        if right { give(r, s) } else { respond(s, "403 Forbidden", "", b"") }
    })
}

fn servers(picture: Vec<u8>, sound: Vec<u8>) -> [Server; 2] {
    [guarded("X-Bild", "X-Ljud", move |r, s| file(r, s, &picture)), guarded("X-Ljud", "X-Bild", move |r, s| file(r, s, &sound))]
}

#[test]
fn bild_och_ljud_fran_varsin_adress() {
    let bits = ["-movflags", "frag_keyframe+empty_moov+default_base_moof", "-frag_duration", "1000000"];
    std::thread::scope(|scope| {
        for (name, picture, sound) in [
            ("huvudet sist", film(12, &["-an", "-f", "mp4"]), film(12, &[&SOUND[..], &["-f", "mp4"]].concat())),
            ("i bitar", film(12, &[&["-an", "-f", "mp4", "-g", "25"][..], &bits[..2]].concat()), film(12, &[&SOUND[..], &["-f", "mp4"], &bits].concat())),
            ("mp4 och mkv", film(12, &["-an", "-f", "mp4", "-movflags", "faststart"]), film(12, &["-vn", "-c:a", "libopus", "-f", "matroska"])),
        ] {
            scope.spawn(move || {
                let [picture, sound] = servers(picture, sound);
                // Forward to 8.5 and back to 9.5.
                let seen = watch(pair(&picture.url("/b"), &sound.url("/l")), 1.0, seeks(true));
                check(name, &seen, 8, 30.0);
                assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                println!("{name}: {} och {} förbindelser", picture.connections(), sound.connections());
                alone(&picture);
                alone(&sound);
            });
        }
        scope.spawn(|| {
            // Two playlists, with plain audio in one and the clock far from zero.
            let files = super::hls::all(12);
            let answer = super::hls::answer(files.clone(), 12, 12, None);
            let picture = guarded("X-Bild", "X-Ljud", answer);
            let sound = guarded("X-Ljud", "X-Bild", super::hls::answer(files, 12, 12, None));
            let seen = watch(pair(&picture.url("/bild.m3u8"), &sound.url("/en.m3u8")), 1.0, seeks(true));
            check("hls", &seen, 8, 30.0);
            assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
            alone(&picture);
            alone(&sound);
        });
    });
}

/// The beeps, in seconds from the first flash.
fn beeps(seen: &Seen) -> Vec<f64> {
    seen.beeps.iter().map(|b| b.saturating_duration_since(seen.flashes[0]).as_secs_f64()).collect()
}

#[test]
fn bara_det_ena_bryts() {
    let (picture, sound) = (film(20, &["-an", "-f", "mp4", "-movflags", "faststart"]), film(20, &[&SOUND[..], &["-f", "mp4", "-movflags", "faststart"]].concat()));
    std::thread::scope(|scope| {
        // The server gives two seconds ahead, is gone from three to nine, and then continues.
        let begun = Arc::new(Mutex::new(None));
        let slow = |data: Vec<u8>, own, other| {
            let begun = begun.clone();
            guarded(own, other, move |r, s| {
                let since = *begun.lock().unwrap().get_or_insert_with(Instant::now);
                let now = move || since.elapsed().as_secs_f64();
                if (3.0..9.0).contains(&now()) {
                    return false;
                }
                let from = r.range.map_or(0, |r| r.0);
                let head = format!("HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {from}-{}/{}\r\nContent-Length: {}\r\n\r\n", data.len() - 1, data.len(), data.len() - from);
                let early = now() < 3.0;
                let end = if early { data.len() / 4 } else { data.len() };
                s.write_all(head.as_bytes()).is_ok() && live(s, &data, from, end, || ((now() + 2.0) / 20.0).min(1.0)) && !early
            })
        };
        let whole = picture.clone();
        let (a, b) = (guarded("X-Bild", "X-Ljud", move |r, s| file(r, s, &whole)), slow(sound.clone(), "X-Ljud", "X-Bild"));
        scope.spawn(move || {
            let seen = watch_until(pair(&a.url("/b"), &b.url("/l")), 1.0, Duration::from_secs(16), |_, _| {});
            println!("ljudet bryts: {:.2?} {:.2?} {:.0?} {:?}", seen.flashes.iter().map(|f| f.duration_since(seen.flashes[0]).as_secs_f64()).collect::<Vec<_>>(), beeps(&seen), errors(&seen), seen.stats);
            assert!(seen.error.is_none() && seen.flashes.len() >= 14 && seen.stats.damaged == 0, "{} {:?}", seen.flashes.len(), seen.stats);
            let late: Vec<f64> = beeps(&seen).into_iter().filter(|b| *b > 11.0).collect();
            assert!(late.len() >= 3 && seen.beeps.iter().rev().take(3).all(|b| seen.flashes.iter().any(|f| f.max(b).duration_since(*f.min(b)).as_millis() < 60)), "{late:?}");
            alone(&a);
            alone(&b);
        });
        // The sound does not exist at all: the picture runs anyway, and it is said why.
        scope.spawn(|| {
            let b = Server::single(|_, s| respond(s, "404 Not Found", "", b""));
            let whole = picture.clone();
            let a = guarded("X-Bild", "X-Ljud", move |r, s| file(r, s, &whole));
            let told = Mutex::new(Vec::new());
            let seen = watch_until(pair(&a.url("/b"), &b.url("/l")), 1.0, Duration::from_secs(5), |player: &Player, _| {
                let after = told.lock().unwrap().last().map_or(0, |t: &(u64, String)| t.0);
                told.lock().unwrap().extend(player.event(after).map(|e| (e.0, e.2.to_string())));
            });
            let told = told.into_inner().unwrap();
            println!("utan ljud: {told:?} {:?}", seen.stats);
            assert!(seen.stats.shown > 90 && seen.beeps.is_empty());
            assert!(told.iter().any(|t| t.1.contains("address of its own")) && !told.iter().any(|t| t.1.contains("/l")), "{told:?}");
            alone(&a);
        });
    });
}
