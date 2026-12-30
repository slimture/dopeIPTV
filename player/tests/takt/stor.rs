//! Test bench: the same disturbances every time, and what the viewer notices of them. `cargo test
//! --test takt stor:: -- --nocapture` prints the table.
use super::nat::{alone, net, server::{Server, live, respond}};
use super::{Seen, common::fair, errors, film, watch_until};
use dopeplayer::audio::silent::Silent;
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::pulse::Event;
use dopeplayer::player::{Player, Poll, Source};
use std::io::{Cursor, Write};
use std::net::{TcpStream, UdpSocket};
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

const LONG: f64 = 50.0;
static CHANNEL: LazyLock<Arc<Vec<u8>>> = LazyLock::new(|| Arc::new(film(LONG as u32, &[])));

/// What is noticed: stalls that show (over 120 ms without a new picture), and the time in them.
#[derive(Debug, Default)]
pub struct Felt {
    pub first: f64,
    pub stops: usize,
    pub still: f64,
    /// Picture against sound at most, in ms.
    pub apart: f64,
    pub log: Vec<String>,
}

pub fn felt(source: dopeplayer::player::Source, seconds: f64) -> (Felt, Seen) {
    let (mut log, mut last, mut shows, mut shown) = (Vec::new(), 0, Vec::new(), 0);
    let seen = watch_until(source, 1.0, Duration::from_secs_f64(seconds), |player, _| {
        while let Some((number, time, event)) = player.event(last) {
            last = number;
            log.push(format!("{:.1} s: {event}", time.as_secs_f64()));
        }
        let now = player.stats().shown;
        if now != shown {
            shown = now;
            shows.push(Instant::now());
        }
    });
    let still: Vec<&[Instant]> = shows.windows(2).filter(|w| (w[1] - w[0]).as_secs_f64() > 0.12).collect();
    let gaps: Vec<f64> = still.iter().map(|w| (w[1] - w[0]).as_secs_f64()).collect();
    // If the picture stands still on a flash it does not belong with any beep.
    let mut seen = seen;
    if std::env::var_os("VISA").is_some() {
        let at = |i: &Instant| (*i - shows[0]).as_secs_f64();
        println!("still {:.2?}\nblink {:.2?}\npip {:.2?}", still.iter().map(|w| (at(&w[0]), at(&w[1]))).collect::<Vec<_>>(), seen.flashes.iter().map(at).collect::<Vec<_>>(), seen.beeps.iter().map(at).collect::<Vec<_>>());
    }
    seen.flashes.retain(|f| !still.iter().any(|w| (w[0] - Duration::from_millis(60)..w[1]).contains(f)));
    let felt = Felt {
        first: seen.stats.first_picture.map_or(f64::NAN, |t| t.as_secs_f64() * 1000.0),
        // A lone picture in the middle is the same stall.
        stops: still.len() - still.windows(2).filter(|w| w[1][0] - w[0][1] < Duration::from_millis(100)).count(),
        still: gaps.iter().fold(0.0, |a, g| a + g),
        apart: errors(&seen).iter().fold(0.0, |a, e| e.abs().max(a)),
        log,
    };
    (felt, seen)
}

/// `clock` converts the time since the start to how much of the channel has been sent.
pub fn send(s: &mut TcpStream, data: &[u8], from: f64, clock: impl Fn(f64) -> f64) -> bool {
    if s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_err() {
        return false;
    }
    let from = (from / LONG * data.len() as f64) as usize / 188 * 188;
    let begun = Instant::now();
    live(s, data, from, data.len(), || (clock(begun.elapsed().as_secs_f64()) / LONG).min(1.0))
}

type Clock = fn(f64) -> f64;
/// Nothing comes the last part of each round, and then everything at once.
fn jerky(time: f64, every: f64, still: f64) -> f64 {
    let at = time % every;
    if at > every - still { time - at + every - still } else { time }
}

fn tell(name: &str, felt: &Felt, seen: &Seen) {
    println!("{name}: {} stopp, {:.2} s still, första bilden {:.0} ms, bild mot ljud {:.0} ms, tappade {}\n    {}",
        felt.stops, felt.still, felt.first, felt.apart, seen.stats.dropped, felt.log.join("\n    "));
}

/// Like a real channel, read from the log of December 25, 2026: the buffer in seconds. The log starts
/// at 5 s. The points before are assumed: 2 s silent, without it running out. After the silence about
/// 1.2 s is left, because the player rightly warns below 1 s.
fn real(time: f64) -> f64 {
    const RESERVE: [(f64, f64); 9] = [(0.0, 3.4), (2.0, 1.4), (2.2, 10.0), (5.0, 13.3), (10.0, 12.8), (15.0, 8.2), (20.0, 9.0), (25.0, 8.4), (40.0, 9.8)];
    let next = RESERVE.iter().position(|p| p.0 > time).unwrap_or(RESERVE.len() - 1);
    let (a, b) = (RESERVE[next - 1], RESERVE[next]);
    time + a.1 + (b.1 - a.1) * (time - a.0) / (b.0 - a.0)
}

#[test]
fn riktig_kanal_ger_inget_larm() {
    fair(riktig_kanal_ger_inget_larm_en_gang);
}

fn riktig_kanal_ger_inget_larm_en_gang() {
    let data = CHANNEL.clone();
    let server = Server::single(move |_, s| send(s, &data, 0.0, real));
    let (felt, seen) = felt(net(&server.url("/1.ts")), 30.0);
    tell("riktig kanal", &felt, &seen);
    assert!(felt.stops == 0 && seen.stats.stalls == 0, "{felt:?}");
    let log = felt.log.concat();
    assert!(!log.contains("unevenly") && !log.contains("slower"), "{log}");
    assert!(!log.contains("the buffer fell"), "8 s räcker gott: {log}");
    // The server gave the head start, so there is nothing to catch up.
    let beeps = &seen.beeps;
    let (span, count) = ((beeps[beeps.len() - 1] - beeps[0]).as_secs_f64(), (beeps.len() - 1) as f64);
    assert!((span - count).abs() < 0.05, "{count} pip på {span:.2} s");
    alone(&server);
}

#[test]
fn hog_bithastighet_far_lika_langt_forrad() {
    // About 8 MB is only a few seconds here.
    let data = film(12, &["-vf", "noise=alls=100:allf=t", "-q:v", "1", "-g", "1", "-bf", "0"]);
    println!("{:.0} Mbit/s", data.len() as f64 * 8.0 / 12e6);
    assert!(data.len() > 14 << 20, "{}", data.len());
    let server = Server::single(move |_, s| {
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").and_then(|()| s.write_all(&data)).is_ok()
    });
    let mut most: f64 = 0.0;
    watch_until(net(&server.url("/1.ts")), 1.0, Duration::from_secs(2), |player, _| most = most.max(player.buffered()));
    assert!(most > 9.0, "{most:.1} s i förråd");
}

/// The program's memory right now, in MB.
fn memory() -> f64 {
    let text = std::fs::read_to_string("/proc/self/statm").unwrap_or_default();
    text.split(' ').nth(1).and_then(|p| p.parse::<f64>().ok()).unwrap_or(0.0) * 4096.0 / 1e6
}

/// Run by itself to trust the memory: other tests in the same program are counted too.
#[test]
fn stort_forrad_stor_inte_zappning_eller_paus() {
    fair(stort_forrad_stor_inte_zappning_eller_paus_en_gang);
}

fn stort_forrad_stor_inte_zappning_eller_paus_en_gang() {
    // Like 4K at a high bit rate: the server gives all it has at once.
    let data = Arc::new(film(40, &["-vf", "noise=alls=100:allf=t", "-s", "448x336", "-q:v", "1", "-g", "1", "-bf", "0"]));
    let rate = data.len() as f64 / 40.0;
    let sent = data.clone();
    let server = Server::single(move |_, s| {
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").and_then(|()| s.write_all(&sent)).is_ok()
    });
    let before = memory();
    let player = Player::open(net(&server.url("/0")), Box::new(|| Box::new(Silent::new(1.0))));
    let run = |seconds: f64, until_picture: bool| {
        let start = Instant::now();
        while start.elapsed().as_secs_f64() < seconds && !(until_picture && player.stats().first_picture.is_some()) {
            if let Poll::Wait(time) = player.poll(Instant::now()) {
                std::thread::sleep(time.min(Duration::from_millis(5)));
            }
        }
    };
    let (mut zaps, mut most, mut calls) = (Vec::new(), 0.0f64, Vec::new());
    for n in 1..=5 {
        run(2.0, false);
        most = most.max(player.buffered() * rate / 1e6);
        let start = Instant::now();
        player.change(net(&server.url(&format!("/{n}"))));
        calls.push(start.elapsed().as_secs_f64() * 1000.0);
        run(5.0, true);
        zaps.push(player.stats().first_picture.unwrap().as_secs_f64() * 1000.0);
    }
    let full = memory() - before;
    run(1.0, false);
    player.pause(true);
    let at = player.position().unwrap();
    run(3.0, false);
    let kept = player.buffered() * rate / 1e6;
    player.pause(false);
    run(1.5, false);
    let moved = player.position().unwrap() - at;
    println!("{:.0} Mbit/s: som mest {most:.0} MB i förråd, {kept:.0} MB efter pausen, minnet {full:.0} MB större efter bytena än före; bytet tog {calls:.1?} ms och bilden kom efter {zaps:.0?} ms", rate * 8.0 / 1e6);
    assert!(most > 30.0 && most.max(kept) < 72.0, "{most} {kept}");
    assert!(calls.iter().all(|t| *t < 20.0) && zaps.iter().all(|t| *t < 500.0), "{calls:?} {zaps:?}");
    assert!((1.3..1.7).contains(&moved) && player.stats().stalls == 0, "{moved} {:?}", player.stats());
    drop(player);
    alone(&server);
}

#[test]
fn storningar() {
    // Last: how many times data may run out, and how long it may stand still.
    let kinds: [(&str, Clock, u64, f64); 7] = [
        ("jämn, utan försprång", |t| t, 0, 0.7),
        ("ryckig 0,9 s var 3:e", |t| jerky(t, 3.0, 0.9), 1, 2.2),
        ("ryckig, 1 s försprång", |t| jerky(t, 5.0, 1.4) + 1.0, 1, 1.6),
        ("ryckig, 5 s försprång", |t| jerky(t, 5.0, 2.0) + 5.0, 0, 0.0),
        ("3 % för långsam", |t| t * 0.97 + 0.5, 0, 0.0),
        ("tyst 2 s, en gång", |t| if t > 8.0 && t < 10.0 { 8.5 } else { t + 0.5 }, 1, 1.9),
        ("allt värre", |t| jerky(t, 4.0, (t / 16.0).min(1.6)) + 0.3, 3, 2.0),
    ];
    let data = CHANNEL.clone();
    std::thread::scope(|scope| {
        for (name, clock, stalls, still) in kinds {
            let data = data.clone();
            scope.spawn(move || {
                let server = Server::single(move |_, s| send(s, &data, 0.0, clock));
                let (felt, seen) = felt(net(&server.url("/1.ts")), 34.0);
                tell(name, &felt, &seen);
                assert!(seen.stats.stalls <= stalls && felt.still <= still, "{name}: {felt:?}");
                assert_eq!(seen.stats.damaged, 0);
                assert!(felt.apart < 40.0, "{name}: {} ms", felt.apart);
                alone(&server);
            });
        }
    });
}

#[test]
fn minnet_gor_att_kanalen_inte_stannar_nasta_gang() {
    let data = CHANNEL.clone();
    let server = Server::single(move |_, s| send(s, &data, 0.0, |t| jerky(t + 0.5, 3.0, 0.9)));
    let player = Player::new(Box::new(|| Box::new(Silent::new(1.0))));
    let mut stalls = Vec::new();
    let mut memory = None;
    for _ in 0..2 {
        assert!(memory.as_deref().is_none_or(|m| player.recall(m)));
        player.change(net(&server.url("/hemlis")));
        let start = Instant::now();
        while start.elapsed().as_secs_f64() < 14.0 {
            if let Poll::Wait(time) = player.poll(Instant::now()) {
                std::thread::sleep(time.min(Duration::from_millis(5)));
            }
        }
        stalls.push((player.stats().stalls, player.stats().first_picture.unwrap().as_millis()));
        memory = player.memory();
    }
    println!("stopp och första bilden (ms), utan och med minne: {stalls:?}; {memory:?}");
    assert!(stalls[0].0 >= 1 && stalls[1].0 == 0, "{stalls:?}");
    assert!(memory.is_some_and(|m| m.starts_with("v1 reserve=") && !m.contains("hemlis")));
    drop(player);
    alone(&server);
}

#[test]
fn avstandet_minns_en_lang_tystnad() {
    // Silent for 2.6 s after 23 s, with a 2 s head start: the first time it is not enough.
    let data = CHANNEL.clone();
    let server = Server::single(move |_, s| send(s, &data, 0.0, |t| if t > 23.0 && t < 25.6 { 25.0 } else { t + 2.0 }));
    let player = Player::new(Box::new(|| Box::new(Silent::new(1.0))));
    let mut seen = Vec::new();
    for _ in 0..2 {
        if let Some(memory) = player.memory() {
            println!("{memory}");
            assert!(player.recall(&memory));
        }
        player.change(net(&server.url("/1")));
        let start = Instant::now();
        while start.elapsed().as_secs_f64() < 27.5 {
            if let Poll::Wait(time) = player.poll(Instant::now()) {
                std::thread::sleep(time.min(Duration::from_millis(5)));
            }
        }
        seen.push((player.stats().stalls, player.stats().first_picture.unwrap().as_millis()));
    }
    println!("stopp och första bilden (ms), utan och med minne: {seen:?}");
    assert!(seen[0].0 == 1 && seen[1].0 == 0, "{seen:?}");
    assert!(seen[1].1 < 300, "första bilden får inte vänta: {seen:?}");
    drop(player);
    alone(&server);
}

#[test]
fn bara_bild_far_ocksa_reserv() {
    let data = film(20, &["-an"]);
    let server = Server::single(move |_, s| {
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok() && {
            let begun = Instant::now();
            live(s, &data, 0, data.len(), || (jerky(begun.elapsed().as_secs_f64(), 3.0, 0.7) / 20.0).min(1.0))
        }
    });
    let (felt, seen) = felt(net(&server.url("/1.ts")), 15.0);
    tell("bara bild, ryckig", &felt, &seen);
    assert!(seen.stats.stalls <= 1 && felt.still < 2.0, "{felt:?}");
    assert_eq!((seen.stats.dropped, seen.stats.damaged), (0, 0));
    alone(&server);
}

#[test]
fn udp_utan_avbrott_fran_borjan() {
    fair(udp_utan_avbrott_fran_borjan_en_gang);
}

fn udp_utan_avbrott_fran_borjan_en_gang() {
    let data = film(14, &[]);
    let port = super::common::free_port();
    let sender = std::thread::spawn(move || {
        let (socket, begun) = (UdpSocket::bind("127.0.0.1:0").unwrap(), Instant::now());
        for (n, part) in data.chunks(7 * 188).enumerate() {
            let at = 14.0 * (n * 7 * 188) as f64 / data.len() as f64;
            // Like a home network: every eighth fraction is delayed by 60 ms.
            let at = at + if n % 40 < 5 { 0.06 } else { 0.0 };
            std::thread::sleep(Duration::from_secs_f64(at).saturating_sub(begun.elapsed()));
            let _ = socket.send_to(part, ("127.0.0.1", port));
        }
    });
    let (felt, seen) = felt(net(&format!("udp://@127.0.0.1:{port}")), 12.0);
    tell("udp", &felt, &seen);
    sender.join().unwrap();
    // The only thing that may stand still is the first picture, while the reserve arrives.
    assert!(seen.stats.stalls == 0 && felt.stops <= 1 && felt.still < 0.8, "{felt:?}");
    assert!(felt.apart < 30.0 && seen.stats.dropped + seen.stats.damaged == 0, "{felt:?}");
}

/// A head start, silent until reality has caught up, and then in pace. Read from the log of December
/// 25, 2026: 3.2 and 3.6 s silent, and once over 5 s.
#[test]
fn tyst_efter_forspranget_ar_inget_fel() {
    let data = CHANNEL.clone();
    std::thread::scope(|scope| {
        for (name, ahead, silent) in [("3,2 s", 10.3, 3.2), ("3,6 s", 9.7, 3.6), ("7 s", 11.5, 7.0)] {
            let data = data.clone();
            scope.spawn(move || {
                // What is missing comes at once after the silence.
                let server = Server::single(move |_, s| send(s, &data, 0.0, |t| if t < silent { ahead } else { t + ahead - 2.0 }));
                let (felt, seen) = felt(net(&server.url("/1.ts")), 16.0);
                tell(name, &felt, &seen);
                assert!(felt.stops == 0 && seen.stats.stalls == 0 && seen.stats.reconnects == 0, "{name}: {felt:?}");
                assert_eq!(server.connections(), 1);
                alone(&server);
            });
        }
    });
}

/// The reported buffer is what there is until it really runs out, including what has already been
/// handed to the audio device.
#[test]
fn forradet_racker_sa_lange_som_det_sags() {
    let data = CHANNEL.clone();
    let server = Server::single(move |r, s| {
        if r.connection > 0 {
            return respond(s, "503 Busy", "", b"");
        }
        let end = data.len() / LONG as usize * 9 / 188 * 188;
        let sent = s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").and_then(|()| s.write_all(&data[..end])).is_ok();
        while sent && live(s, &[0], 0, 1, || 0.0) {}
        false
    });
    let (mut said, mut empty, mut left, mut last) = (None, None, None, 0);
    let options = Options { waits: 0.1, ..Options::default() };
    watch_until(Source::Net(Box::new(Feed::new(&server.url("/1.ts"), options).unwrap())), 1.0, Duration::from_secs(11), |player, time| {
        let time = time.as_secs_f64();
        if time > 3.0 && said.is_none() {
            said = Some(time + player.buffered());
        }
        while let Some((number, at, event)) = player.event(last) {
            last = number;
            match event {
                Event::Quiet { left: some, .. } => left = Some(at.as_secs_f64() + some.unwrap()),
                Event::Stalled if empty.is_none() => empty = Some(at.as_secs_f64()),
                _ => {}
            }
        }
    });
    println!("tar slut vid {empty:.2?}. Sagt vid 3 s: {said:.2?}, och vid omkopplingen: {left:.2?}");
    let empty = empty.unwrap();
    assert!([said, left].iter().all(|t| (t.unwrap() - empty).abs() < 0.15), "{said:?} {left:?} {empty}");
    alone(&server);
}

#[test]
fn tystnaden_minns_per_server() {
    let data = CHANNEL.clone();
    let server = Server::single(move |_, s| send(s, &data, 0.0, |t| if t < 2.5 { 8.0 } else { t + 7.0 }));
    let options = Options::default();
    let open = |path: &str| Source::Net(Box::new(Feed::new(&server.url(path), options.clone()).unwrap()));
    let mut memory = Vec::new();
    for (path, seconds) in [("/hemlis1", 5.0), ("/hemlis2", 1.0)] {
        let mut last = None;
        watch_until(open(path), 1.0, Duration::from_secs_f64(seconds), |player, _| last = player.memory());
        memory.push(last.unwrap());
    }
    println!("{memory:?}");
    let quiet = |text: &str| text.split_once("quiet=").and_then(|q| q.1.parse::<f64>().ok());
    // The second channel knows it already, before it has been silent itself.
    assert!(memory.iter().all(|m| quiet(m).is_some_and(|q| (2.0..2.7).contains(&q)) && !m.contains("hemlis")), "{memory:?}");
    let elsewhere = Feed::new("http://127.0.0.2:1/", options.clone()).unwrap();
    assert_eq!(elsewhere.quiet(), 0.0);
    alone(&server);
}

/// Open but dead: then the new connection makes it before the stall. And one that is really closed is
/// reconnected at once, even if the server first resets.
#[test]
fn kopplar_om_i_god_tid_och_genast_nar_den_ar_bruten() {
    let data = CHANNEL.clone();
    std::thread::scope(|scope| {
        for closed in [false, true] {
            let data = data.clone();
            scope.spawn(move || {
                let (begun, asked) = (Instant::now(), Arc::new(std::sync::Mutex::new(Vec::new())));
                let times = asked.clone();
                let server = Server::single(move |r, s| {
                    let now = begun.elapsed().as_secs_f64();
                    times.lock().unwrap().push(now);
                    match r.connection {
                        0 => {
                            // To 14 s into the channel, sent at 6 s.
                            let end = data.len() * 14 / LONG as usize / 188 * 188;
                            let sent = s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
                                && live(s, &data, 0, end, || (begun.elapsed().as_secs_f64() + 8.0) / LONG);
                            while sent && !closed && live(s, &[0], 0, 1, || 0.0) {}
                            false
                        }
                        1 if closed => {
                            super::nat::server::reset(s);
                            false
                        }
                        _ => send(s, &data, now, |t| now + t + 8.0),
                    }
                });
                let (felt, seen) = felt(net(&server.url("/1.ts")), 20.0);
                tell(if closed { "stängd" } else { "öppen men död" }, &felt, &seen);
                let asked = asked.lock().unwrap().clone();
                println!("frågade vid {asked:.1?}");
                assert!(felt.stops == 0 && seen.stats.stalls == 0 && seen.stats.reconnects == 1, "{felt:?}");
                assert!(seen.pts.windows(2).all(|w| w[1] - w[0] == 3600), "inget saknas");
                if closed {
                    assert!(asked[1] < 6.4, "genast: {asked:?}");
                } else {
                    assert!((12.0..13.4).contains(&asked[1]), "i god tid, men inte före: {asked:?}");
                    assert!(felt.log.concat().contains("so we reconnect with"), "{felt:?}");
                }
                alone(&server);
            });
        }
    });
}

/// The same connection all the time, but the times in the stream change midway.
#[test]
fn tider_som_hoppar_marks_inte() {
    let part = |seconds, offset: &str, extra: &[&str]| film(seconds, &[&["-output_ts_offset", offset][..], extra].concat());
    let h264 = ["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-c:a", "aac"];
    let kinds = [
        ("börjar om från noll", vec![part(6, "5000", &[]), part(8, "0", &[])]),
        ("hoppar framåt", vec![part(6, "0", &[]), part(8, "20000", &[])]),
        ("byter också format", vec![part(6, "900", &[]), part(8, "0", &h264)]),
        ("lite bakåt, och igen", vec![part(5, "10", &[]), part(4, "7", &[]), part(5, "2", &[])]),
    ];
    std::thread::scope(|scope| {
        for (name, parts) in kinds {
            scope.spawn(move || {
                let data = parts.concat();
                // The parts are of different sizes, so the rate is worked out per part.
                let mut ends = vec![(0.0, 0.0)];
                for (part, seconds) in parts.iter().zip(if parts.len() == 2 { vec![6.0, 8.0] } else { vec![5.0, 4.0, 5.0] }) {
                    let last = ends[ends.len() - 1];
                    ends.push((last.0 + seconds, last.1 + part.len() as f64 / data.len() as f64));
                }
                let place = move |t: f64| {
                    let next = ends.iter().position(|e| e.0 > t).unwrap_or(ends.len() - 1);
                    let (a, b) = (ends[next - 1], ends[next]);
                    (a.1 + (b.1 - a.1) * (t - a.0) / (b.0 - a.0)).min(1.0)
                };
                let server = Server::single(move |_, s| {
                    let begun = Instant::now();
                    s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
                        && live(s, &data, 0, data.len(), || place(begun.elapsed().as_secs_f64() + 1.5))
                });
                let (mut places, mut top) = (Vec::new(), 0.0f64);
                let seen = watch_until(net(&server.url("/1.ts")), 1.0, Duration::from_secs(12), |player, _| {
                    places.extend(player.position());
                    top = top.max(player.buffered());
                });
                let off: Vec<f64> = errors(&seen);
                let steps = places.windows(2).map(|w| w[1] - w[0]);
                let (least, most) = steps.fold((0.0f64, 0.0f64), |(a, b), s| (a.min(s), b.max(s)));
                println!("{name}: {:?}, bild mot ljud {off:.0?}, platsen hoppar {least:.2} till {most:.2}, förråd {top:.1}", seen.stats);
                assert!(least > -0.05 && most < 0.3, "{name}: platsen hoppar {least:.2} till {most:.2}");
                assert!(top < 4.0 && seen.stats.stalls == 0 && seen.stats.dropped <= 2, "{name}: {:?}", seen.stats);
                assert!(seen.flashes.len() >= 11 && off.iter().all(|e| e.abs() < 30.0), "{name}: {off:?}");
                alone(&server);
            });
        }
    });
}

#[test]
fn tiden_borjar_om_i_ror_och_filer() {
    let mut data = film(5, &["-output_ts_offset", "900"]);
    data.extend(film(5, &[]));
    std::thread::scope(|scope| {
        for file in [false, true] {
            let input = Cursor::new(data.clone());
            scope.spawn(move || {
                let source = if file { Source::File(Box::new(input)) } else { Source::Stream(Box::new(input)) };
                let seen = watch_until(source, 1.0, Duration::from_secs(12), |_, _| {});
                println!("fil {file}: {:.0?} {:?}", errors(&seen), seen.stats);
                assert!(seen.beeps.len() == 10 && seen.flashes.len() == 10, "fil {file}: {} pip, {} blink", seen.beeps.len(), seen.flashes.len());
                // In such a file the length is guessed wrong, and the first beep comes 0.3 s late.
                let late = errors(&seen).split_off(usize::from(file));
                assert!(late.iter().all(|e| e.abs() < 40.0), "fil {file}: {:?}", errors(&seen));
            });
        }
    });
}

#[test]
fn tar_igen_efter_ett_avbrott_om_man_vill_ligga_nara() {
    fair(tar_igen_efter_ett_avbrott_om_man_vill_ligga_nara_en_gang);
}

fn tar_igen_efter_ett_avbrott_om_man_vill_ligga_nara_en_gang() {
    let gained = after_a_break(Some(0.5));
    assert!((0.3..0.55).contains(&gained), "{gained:.2} s på 16 s");
}

#[test]
fn ligger_kvar_langre_efter_nar_ett_avbrott_har_stannat_bilden() {
    let gained = after_a_break(None);
    assert!((-0.7..-0.3).contains(&gained), "{gained:.2} s på 16 s");
}

/// Breaks at 5 and is gone for three seconds. Then everything that was missed comes, so we are behind
/// the live stream. Returns how much was caught up, without it being heard.
fn after_a_break(most: Option<f64>) -> f64 {
    let data = CHANNEL.clone();
    let begun = Instant::now();
    let server = Server::single(move |r, s| {
        let now = begun.elapsed().as_secs_f64();
        if r.connection > 0 && now < 8.0 {
            return respond(s, "503 Service Unavailable", "", b"");
        }
        let from = if r.connection == 0 { 0.0 } else { 3.0 };
        let until = if r.connection == 0 { 5.5 } else { LONG };
        if s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_err() {
            return false;
        }
        let place = |t: f64| (t / LONG * data.len() as f64) as usize / 188 * 188;
        live(s, &data, place(from), place(until), || ((begun.elapsed().as_secs_f64() + 0.5) / LONG).min(1.0));
        false
    });
    let mut places: Vec<(f64, f64)> = Vec::new();
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, Duration::from_secs(30), |player, time| {
        player.stay_within(most);
        let time = time.as_secs_f64();
        if places.last().is_none_or(|p| time - p.0 > 0.5) {
            places.extend(player.position().map(|p| (time, p)));
        }
    });
    let behind = |at: f64| places.iter().find(|p| p.0 >= at).map(|p| p.0 - p.1).unwrap();
    println!("efter sändningen vid 13 s: {:.2} s, vid 29 s: {:.2} s; {:?}", behind(13.0), behind(29.0), seen.stats);
    let gained = behind(13.0) - behind(29.0);
    assert!(seen.stats.stalls == 1 && seen.stats.reconnects == 1 && seen.stats.dropped <= 1 && seen.stats.damaged == 0, "{:?}", seen.stats);
    let late: Vec<f64> = errors(&seen).split_off(9);
    assert!(late.iter().all(|e| e.abs() < 20.0), "{late:?}");
    alone(&server);
    gained
}

/// Like a channel with a low bit rate where you come in midway.
#[test]
fn starttid_i_lag_takt() {
    for (name, extra) in [
        ("mpeg-2", &["-b:v", "150k"][..]),
        ("h264", &["-c:v", "libx264", "-preset", "veryfast", "-b:v", "100k", "-g", "25", "-b:a", "32k"]),
        ("h264, bild var annan s", &["-c:v", "libx264", "-preset", "veryfast", "-b:v", "100k", "-g", "50", "-b:a", "32k"]),
    ] {
        let data = Arc::new(film(LONG as u32, extra));
        let sent = data.clone();
        for lead in [0.0, 1.0, 4.0] {
            let data = sent.clone();
            let server = Server::single(move |_, s| send(s, &data, 10.3, move |t| t + 10.3 + lead));
            let (felt, _) = felt(net(&server.url("/1.ts")), 5.0);
            println!("{name}, {:.0} kbit/s, {lead} s på en gång: första bilden {:.0} ms, {} stopp {:.2} s", data_rate(&sent), felt.first, felt.stops, felt.still);
        }
    }
    let _ = respond;
}

fn data_rate(data: &[u8]) -> f64 {
    data.len() as f64 * 8.0 / LONG / 1000.0
}
