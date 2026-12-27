//! Samma blinkningar och pip, men genom nätet, från servrar som beter sig
//! illa. Servern nekar en andra förbindelse, och räknar dem.
#[path = "../common/server.rs"]
pub mod server;

use super::{check, common::fair, film, watch, watch_until};
use dopeplayer::audio::silent::Silent;
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::{Player, Poll, Source};
use server::{Server, file, live, reset, respond};
use std::io::Write;
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

const SECONDS: f64 = 16.0;
static CHANNEL: LazyLock<Arc<Vec<u8>>> = LazyLock::new(|| Arc::new(film(SECONDS as u32, &[])));

pub fn net(address: &str) -> Source {
    Source::Net(Box::new(Feed::new(address, Options::default()).unwrap()))
}

fn seconds(s: f64) -> Duration {
    Duration::from_secs_f64(s)
}

/// En kanal som har sänt sedan `begun`. Den som kopplar upp sig får de senaste
/// `back` sekunderna direkt, och förbindelsen håller till `until`.
pub fn channel(s: &mut TcpStream, data: &[u8], begun: Instant, back: f64, until: f64) -> bool {
    if s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_err() {
        return false;
    }
    let position = |time: f64| (time / SECONDS * data.len() as f64).clamp(0.0, data.len() as f64) as usize;
    // Var som helst i strömmen, men i takt med paketen.
    let from = position(begun.elapsed().as_secs_f64() - back) / 188 * 188;
    live(s, data, from, position(until), || (begun.elapsed().as_secs_f64() / SECONDS).min(1.0))
}

#[test]
fn loggen_sager_att_servern_nekar_men_inte_adressen() {
    let server = Server::single(|r, s| {
        if r.connection < 1 {
            return respond(s, "403 Forbidden", "", b"");
        }
        file(r, s, &film(2, &[]))
    });
    let (mut log, mut last) = (Vec::new(), 0);
    watch(net(&server.url("/live/kalle/hemlis/1.ts")), 1.0, |player, _| {
        while let Some((number, _, event)) = player.event(last) {
            last = number;
            log.push(event.to_string());
        }
    });
    println!("{log:?}");
    let refused: Vec<&String> = log.iter().filter(|l| l.contains("servern svarade 403")).collect();
    assert!(refused.len() == 1 && refused[0].starts_with("försöker igen: http://127.0.0.1"), "{log:?}");
    assert!(!log.concat().contains("kalle") && !log.concat().contains("hemlis"));
    alone(&server);
}

pub fn alone(server: &Server) {
    assert_eq!((server.most_open(), server.refused(), server.open_now()), (1, 0, 0), "fler än en förbindelse");
}

#[test]
fn bryts_men_det_nya_overlappar() {
    // Stängs vid 4, nollställs vid 7 och går sönder mitt i ett paket vid 8. De
    // två sista är korta, så den tredje får vänta 3 s: även det ska överlappas.
    let data = CHANNEL.clone(); // Först, för den kan ta tid att göra.
    let begun = Instant::now() - seconds(1.5);
    let server = Server::single(move |r, s| {
        let until = [4.0, 7.0, 99.0][r.connection.min(2)];
        channel(s, &data, begun, 5.0, until);
        if r.connection == 1 {
            std::thread::sleep(Duration::from_millis(50));
            reset(s);
        } else if r.connection > 1 {
            // Allt är skickat i förväg. Sändningen tar inte slut för det.
            std::thread::sleep(seconds(7.0));
        }
        false
    });
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(SECONDS - 1.0), |_, _| {});
    // Allt spelas, en gång: 0 till 13. Reserven är 1,5 s och väntan 3 s, så
    // bilden står still omkring 1,5 s.
    check("bryts två gånger, med överlapp", &seen, 14, 30.0);
    assert_eq!((seen.stats.reconnects, seen.stats.dropped, seen.stats.damaged), (2, 0, 0));
    assert!(seen.stats.repeated > 100, "{:?}", seen.stats);
    // Ingen enda bild saknas eller kommer två gånger, trots två avbrott.
    assert!(seen.pts.len() > 300 && seen.pts.windows(2).all(|w| w[1] - w[0] == 3600), "{:?}", seen.pts);
    alone(&server);
}

#[test]
fn blir_tyst_och_kommer_tillbaka_langre_fram() {
    // Tystnar vid 4, utan att stänga. Det tar 5 s att märka, och det som
    // sändes under tiden är borta.
    let data = CHANNEL.clone();
    let begun = Instant::now() - seconds(1.0);
    let server = Server::single(move |r, s| {
        if r.connection == 0 {
            channel(s, &data, begun, 1.0, 4.0);
            while live(s, &[0], 0, 1, || 0.0) {}
            return false;
        }
        channel(s, &data, begun, 1.0, 99.0)
    });
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(14.0), |_, _| {});
    check("tyst i fem sekunder", &seen, seen.flashes.len(), 30.0);
    assert!((8..=11).contains(&seen.flashes.len()), "{}", seen.flashes.len());
    assert!(seen.stats.stalls >= 1 && seen.stats.reconnects == 1 && seen.stats.damaged == 0);
    let still = seen.flashes.windows(2).map(|w| w[1] - w[0]).max().unwrap();
    println!("bilden stod still som mest {still:?} mellan två blinkningar");
    assert!(still < seconds(8.0), "{still:?}");
    alone(&server);
}

#[test]
fn kommer_tillbaka_med_andra_tider() {
    // Ny källa med klockan på en helt annan tid, och svar 503 en stund.
    let (first, second) = (CHANNEL.clone(), film(SECONDS as u32, &["-output_ts_offset", "7000"]));
    let begun = Instant::now() - seconds(1.0);
    let server = Server::single(move |r, s| match r.connection {
        0 => channel(s, &first, begun, 1.0, 5.0) && false,
        1 | 2 => respond(s, "503 Service Unavailable", "", b"") && false,
        _ => channel(s, &second, begun, 1.0, 99.0),
    });
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(13.0), |_, _| {});
    check("andra tider", &seen, seen.flashes.len(), 30.0);
    assert!(seen.flashes.len() >= 9 && seen.stats.reconnects == 1 && seen.stats.damaged == 0, "{:?}", seen.stats);
    assert_eq!(server.connections(), 4);
    alone(&server);
}

/// Åtta sekunder, sedan 404 på allt, så när som på ett enda svar när bilden redan står
/// still. Efter det saknas data igen, och det ska synas så länge det är så.
#[test]
fn det_syns_att_kanalen_star_still() {
    std::thread::scope(|scope| {
        let late = ["-output_ts_offset", "8"];
        let ways = [
            ("bara 404", vec![], None),
            ("bara bild, bara 404", vec!["-an"], None),
            ("bara ljud, bara 404", vec!["-vn"], None),
            ("en stund till", vec![], Some(film(2, &late))),
            // Då går bilden själv tills den också är slut.
            ("en stund till utan ljud", vec![], Some(film(3, &[&late[..], &["-an"]].concat()))),
        ];
        for (way, extra, more) in ways {
            scope.spawn(move || {
                let (data, begun, given) = (film(8, &extra), Instant::now(), AtomicBool::new(false));
                let server = Server::single(move |r, s| {
                    let data = match &more {
                        _ if r.connection == 0 => &data,
                        Some(more) if begun.elapsed() > seconds(9.0) && !given.swap(true, Ordering::SeqCst) => more,
                        _ => return respond(s, "404 Not Found", "", b""),
                    };
                    let head = b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n";
                    s.write_all(head).and_then(|()| s.write_all(data)).is_ok() && false
                });
                let (mut log, mut last, mut told) = (Vec::new(), 0, Vec::new());
                watch_until(net(&server.url("/1.ts")), 1.0, seconds(20.0), |player, time| {
                    while let Some((number, at, event)) = player.event(last) {
                        last = number;
                        log.push(format!("{:.1} s: {event}", at.as_secs_f64()));
                    }
                    if time > seconds(17.0) {
                        told.push((player.position().unwrap(), player.is_waiting(), player.fault()));
                    }
                });
                println!("{way}: {:?} till {:?}\n{}", told.first(), told.last(), log.join("\n"));
                assert!(told.len() > 100 && told.iter().all(|t| t.1 && t.2.is_some() && t.0 == told[0].0), "{way}: {:?}", told.first());
            });
        }
    });
}

/// Samma film en gång till när bilden redan står still: då är den slut. De sista bilderna
/// visas, och slutet sägs.
#[test]
fn slutet_kommer_ocksa_efter_ett_stopp() {
    let (data, begun) = (film(4, &[]), Instant::now());
    let server = Server::single(move |r, s| {
        if r.connection > 0 && begun.elapsed() < seconds(5.0) {
            return respond(s, "404 Not Found", "", b"");
        }
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").and_then(|()| s.write_all(&data)).is_ok() && false
    });
    let (mut log, mut last) = (Vec::new(), 0);
    let seen = watch(net(&server.url("/1.ts")), 1.0, |player, _| {
        while let Some((number, _, event)) = player.event(last) {
            last = number;
            log.push(event.to_string());
        }
    });
    println!("slut efter {:?}: {:?} {log:?}", seen.length, seen.stats);
    assert_eq!((seen.stats.stalls, seen.stats.shown, seen.stats.dropped), (1, 100, 0));
}

#[test]
fn bara_bild_star_still_och_gar_vidare() {
    let data = film(SECONDS as u32, &["-an"]);
    let begun = Instant::now() - seconds(1.0);
    let server = Server::single(move |r, s| {
        if r.connection == 0 {
            channel(s, &data, begun, 1.0, 4.0);
            std::thread::sleep(seconds(1.5));
            return false;
        }
        channel(s, &data, begun, 5.0, 99.0)
    });
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(10.0), |_, _| {});
    println!("bara bild: {:?}", seen.stats);
    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.reconnects), (0, 0, 1));
    assert!((8..=10).contains(&seen.flashes.len()), "{}", seen.flashes.len());
    alone(&server);
}

#[test]
fn lar_sig_hur_ojamn_kanalen_ar() {
    // Var tredje sekund kommer inget på 0,9 s, och sedan allt på en gång.
    let data = CHANNEL.clone();
    let begun = Instant::now() - seconds(0.5);
    let server = Server::single(move |_, s| {
        if s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_err() {
            return false;
        }
        live(s, &data, 0, data.len(), || {
            let time = begun.elapsed().as_secs_f64();
            let time = if time % 3.0 > 2.1 { time - time % 3.0 + 2.1 } else { time };
            (time / SECONDS).min(1.0)
        })
    });
    let (mut log, mut last) = (Vec::new(), 0);
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(14.0), |player, _| {
        while let Some((number, time, event)) = player.event(last) {
            last = number;
            log.push(format!("{:.1} s: {event}", time.as_secs_f64()));
        }
    });
    println!("ojämn kanal: {:?}\n{}", seen.stats, log.join("\n"));
    // Ett stopp räcker för att lära sig. Med fast reserv blev det två.
    assert_eq!(seen.stats.stalls, 1);
    assert!(log.iter().any(|l| l.contains("ojämnt")), "{log:?}");
    assert_eq!((seen.stats.dropped, seen.stats.damaged), (0, 0));
    alone(&server);
}

/// Delar en film i bitar med ffmpeg, på en sekund.
pub fn pieces(film: &[u8]) -> Vec<Vec<u8>> {
    let folder = super::common::Temp::new(&format!("bitar-{:?}", std::thread::current().id()).replace(['(', ')'], ""));
    std::fs::create_dir_all(&folder.0).unwrap();
    let to = format!("{}/%03d.ts", folder.0);
    super::ffmpeg(&["-i", "pipe:0", "-c", "copy", "-f", "segment", "-segment_time", "1", &to, "-f", "null"], film);
    let mut names: Vec<_> = std::fs::read_dir(&folder.0).unwrap().map(|e| e.unwrap().path()).collect();
    names.sort();
    let out = names.iter().map(|n| std::fs::read(n).unwrap()).collect();
    std::fs::remove_dir_all(&folder.0).unwrap();
    out
}

#[test]
fn hls_direkt_med_ett_avbrott_mitt_i() {
    // Fem sekunder av en sändning, sedan en annan med andra tider.
    let options = ["-force_key_frames", "expr:gte(t,n_forced)"];
    let mut all = pieces(&film(5, &options));
    let change = all.len();
    all.extend(pieces(&film(9, &["-force_key_frames", "expr:gte(t,n_forced)", "-output_ts_offset", "3"])));
    assert_eq!((change, all.len()), (5, 14));
    let begun = Instant::now();
    let server = Server::single(move |r, s| {
        if !r.path.ends_with(".m3u8") {
            return respond(s, "200 OK", "", &all[r.path[1..].parse::<usize>().unwrap()]);
        }
        let end = (4 + begun.elapsed().as_secs() as usize).min(all.len());
        let first = end - 4;
        let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{first}\n");
        for n in first..end {
            text += if n == change { "#EXT-X-DISCONTINUITY\n" } else { "" };
            text += &format!("#EXTINF:1,\n/{n}\n");
        }
        text += if end == all.len() { "#EXT-X-ENDLIST\n" } else { "" };
        respond(s, "200 OK", "", text.as_bytes())
    });
    let seen = watch(net(&server.url("/tv.m3u8")), 1.0, |_, _| {});
    // Börjar tre bitar från slutet, alltså vid nummer 1.
    check("hls med avbrott", &seen, 13, 30.0);
    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
    assert_eq!(seen.stats.shown, 13 * 25);
    println!("{} förbindelser, {} frågor", server.connections(), server.requests().len());
    alone(&server);
}

#[test]
fn spolar_i_mkv_genom_natet() {
    let mkv = film(12, &["-g", "50", "-f", "matroska"]);
    let server = Server::single(move |r, s| file(r, s, &mkv));
    let (mut forward, mut back) = (false, false);
    let seen = watch(net(&server.url("/film.mkv")), 1.0, |player, time| {
        if !forward && time.as_millis() > 2500 {
            forward = player.seek(8.5);
            assert!(forward);
        } else if !back && player.position().is_some_and(|p| p > 11.5) {
            back = player.seek(9.5);
        }
    });
    check("mkv genom nätet", &seen, 8, 20.0);
    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
    alone(&server);
}

#[test]
fn hls_film_gar_att_spola() {
    let options = ["-force_key_frames", "expr:gte(t,n_forced)", "-output_ts_offset", "900"];
    let all = pieces(&film(10, &options));
    assert_eq!(all.len(), 10);
    let server = Server::single(move |r, s| {
        if r.path != "/l" {
            return respond(s, "200 OK", "", &all[r.path[1..].parse::<usize>().unwrap()]);
        }
        let list: String = (0..all.len()).map(|n| format!("#EXTINF:1,\n/{n}\n")).collect();
        respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{list}#EXT-X-ENDLIST\n").as_bytes())
    });
    let mut done = false;
    let seen = watch(net(&server.url("/l")), 1.0, |player, time| {
        if !done && time.as_millis() > 2500 {
            let at = player.position().unwrap();
            assert!((at - time.as_secs_f64()).abs() < 0.3, "räknat från filmens början: {at}");
            assert_eq!(player.duration(), Some(10.0));
            done = player.seek(6.5);
            assert!(done);
        }
    });
    // 0, 1, 2 | 7, 8, 9
    check("hls-film", &seen, 6, 20.0);
    assert_eq!((seen.stats.dropped, seen.stats.damaged), (0, 0));
    assert!((seen.length.as_secs_f64() - 6.0).abs() < 0.6, "{:?}", seen.length);
    alone(&server);
}

/// Ett konto med flera kanaler, där allt är samma film.
fn two_channels() -> Server {
    let data = CHANNEL.clone();
    let begun = Instant::now() - seconds(2.0);
    Server::single(move |_, s| channel(s, &data, begun, 1.5, 99.0))
}

#[test]
fn kanalbyten() {
    fair(kanalbyten_en_gang);
}

fn kanalbyten_en_gang() {
    let server = two_channels();
    let sink = || -> Box<dyn dopeplayer::audio::Sink> { Box::new(Silent::new(1.0)) };
    let player = Player::open(net(&server.url("/0")), Box::new(sink));
    let mut times = Vec::new();
    for number in 1..=8 {
        let start = Instant::now();
        while player.stats().first_picture.is_none() || start.elapsed() < Duration::from_millis(600) {
            assert!(start.elapsed() < seconds(5.0), "{:?}", player.error());
            match player.poll(Instant::now()) {
                Poll::Show(_) => {}
                Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(2))),
                Poll::Ended => panic!("{:?}", player.error()),
            }
        }
        times.push(player.stats().first_picture.unwrap());
        assert_eq!(server.open_now(), 1);
        let changed = Instant::now();
        player.change(net(&server.url(&format!("/{number}"))));
        assert!(changed.elapsed() < Duration::from_millis(5), "bytet får inte hålla upp fönstret");
        assert_eq!(player.stats().first_picture, None);
    }
    // Tio byten på en gång: bara den sista får bli kvar.
    for number in 0..10 {
        player.change(net(&server.url(&format!("/snabb{number}"))));
    }
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(server.open_now(), 1);
    assert_eq!(server.requests().last().unwrap().path, "/snabb9");
    let start = Instant::now();
    drop(player);
    let closed = start.elapsed();
    let ms: Vec<String> = times.iter().map(|t| format!("{:.1}", t.as_secs_f64() * 1000.0)).collect();
    println!("från byte till bild, utan nätets fördröjning: {} ms; stängd på {closed:?}", ms.join(" "));
    assert!(closed < Duration::from_millis(100));
    assert!(times.iter().all(|t| *t < Duration::from_millis(500)));
    alone(&server);
}

#[test]
fn stangs_genast_fran_en_tyst_server() {
    fair(stangs_genast_fran_en_tyst_server_en_gang);
}

fn stangs_genast_fran_en_tyst_server_en_gang() {
    let server = Server::single(|_, _| {
        std::thread::sleep(seconds(3.0));
        false
    });
    let player = Player::open(net(&server.url("/")), Box::new(|| Box::new(Silent::new(1.0))));
    std::thread::sleep(Duration::from_millis(200));
    assert_eq!(server.open_now(), 1);
    let start = Instant::now();
    drop(player);
    assert!(start.elapsed() < Duration::from_millis(50), "{:?}", start.elapsed());
    assert_eq!(server.open_now(), 0);
    #[cfg(unix)]
    {
        // Ett rör som aldrig säger något går också att lämna.
        let (reader, _writer) = std::io::pipe().unwrap();
        let player = Player::open(Source::pipe(reader).unwrap(), Box::new(|| Box::new(Silent::new(1.0))));
        std::thread::sleep(Duration::from_millis(100));
        let start = Instant::now();
        drop(player);
        assert!(start.elapsed() < Duration::from_millis(50), "{:?}", start.elapsed());
    }
}

/// Servern lovar delar men skickar alltid hela filen. Filmen spelas från början till slut, och
/// ett hopp får nej i stället för att avsluta den.
#[test]
fn lovar_delar_men_skickar_hela_filen() {
    std::thread::scope(|scope| {
        let mp4 = ["-c:a", "aac", "-f", "mp4"];
        for (name, extra) in [
            ("ts", vec![]),
            ("mkv", vec!["-f", "matroska"]),
            ("mp4, registret först", [&mp4[..], &["-movflags", "faststart"]].concat()),
            ("mp4, registret sist", mp4.to_vec()),
        ] {
            scope.spawn(move || {
                // Större än det som läses igenom i stället för att fråga på nytt.
                let data = film(8, &[&extra[..], &["-b:v", "4M", "-minrate", "4M", "-maxrate", "4M", "-bufsize", "2M"]].concat());
                let size = data.len();
                let server = Server::single(move |_, s| respond(s, "200 OK", "Accept-Ranges: bytes\r\n", &data));
                let mut answer = None;
                let seen = watch(net(&server.url("/film")), 1.0, |player, time| {
                    if answer.is_none() && time > seconds(3.0) {
                        answer = Some(player.seek(6.0));
                    }
                });
                println!("{name}, {size} bytes: hopp {answer:?}, {:?}, slut efter {:.1?}, {} frågor, {:?}", seen.error, seen.length, server.requests().len(), seen.stats);
                if name.ends_with("sist") {
                    assert!(seen.error.is_some() || seen.stats.shown == 200, "{name}: {:?}", seen.stats);
                } else {
                    assert_eq!((seen.error, seen.stats.shown, answer), (None, 200, Some(false)), "{name}");
                }
                alone(&server);
            });
        }
    });
}
