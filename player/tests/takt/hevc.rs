//! HEVC i takt: ur TS, MKV och MP4, spolat, och genom nätet som en
//! sändning i bitar med ett avbrott och med kanalbyten.
use super::nat::{alone, channel, net, pieces, server::{Server, respond}};
use super::{common::fair, check, errors, film, stream, watch};
use dopeplayer::audio::silent::Silent;
use dopeplayer::player::{Player, Poll, Source};
use std::io::{Cursor, Read};
use std::sync::Arc;
use std::time::{Duration, Instant};

// Kodaren får få trådar, för att inte störa de andra proven i takt.
const HEVC: [&str; 6] = ["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25"];

#[test]
fn hevc_i_takt() {
    fair(hevc_i_takt_en_gang);
}

fn hevc_i_takt_en_gang() {
    std::thread::scope(|scope| {
        for (name, extra) in [
            ("hevc i ts", &HEVC[..]),
            // Kodaren tar varje bild som ett fält: spelaren flätar ihop dem
            // två och två och gör sedan en hel bild av varje fält igen.
            ("hevc med fält i ts", &["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25:interlace=tff"]),
            ("hevc utan b-bilder i ts", &["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25:bframes=0"]),
            ("hevc i mkv", &["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25", "-f", "matroska"]),
            (
                "hevc och aac i mp4",
                &["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25", "-c:a", "aac", "-movflags", "faststart", "-f", "mp4"],
            ),
        ] {
            scope.spawn(move || {
                let seen = watch(stream(Cursor::new(film(6, extra))), 1.0, |_, _| {});
                check(name, &seen, 6, 20.0);
                assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (150, 0, 0), "{name}");
            });
        }
    });
}

#[test]
fn spolar_med_hevc() {
    fair(spolar_med_hevc_en_gang);
}

fn spolar_med_hevc_en_gang() {
    std::thread::scope(|scope| {
        for (name, extra) in [("mkv", &["-f", "matroska"][..]), ("mp4", &["-c:a", "aac", "-f", "mp4"])] {
            scope.spawn(move || {
                let hevc = ["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=50"];
                let film = film(12, &[&hevc[..], extra].concat());
                // Framåt till 8,5 efter två sekunder, sedan bakåt till 9,5 vid 11,5.
                let (mut forward, mut back) = (false, false);
                let seen = watch(Source::File(Box::new(Cursor::new(film))), 1.0, |player, time| {
                    if !forward && time.as_millis() > 2500 {
                        forward = player.seek(8.5);
                        assert!(forward, "{name}");
                    } else if !back && player.position().is_some_and(|p| p > 11.5) {
                        back = player.seek(9.5);
                    }
                });
                assert!(back, "{name}");
                // 0, 1, 2 | 9, 10, 11 | 10, 11
                check(&format!("spolat i hevc i {name}"), &seen, 8, 20.0);
                assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{name}: {:?}", seen.length);
            });
        }
    });
}

#[test]
fn hls_direkt_med_hevc_och_ett_avbrott() {
    // Fem sekunder av en sändning, sedan en annan med andra tider.
    let seconds = ["-force_key_frames", "expr:gte(t,n_forced)"];
    let mut all = pieces(&film(5, &[&HEVC[..], &seconds].concat()));
    let change = all.len();
    all.extend(pieces(&film(9, &[&HEVC[..], &seconds, &["-output_ts_offset", "3"]].concat())));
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
    check("hls med hevc och avbrott", &seen, 13, 30.0);
    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
    assert_eq!(seen.stats.shown, 13 * 25);
    alone(&server);
}

/// Kanalerna börjar mitt i en bildgrupp: det som kommer före första
/// nyckelbilden visas aldrig, och bilden kommer ändå snabbt.
#[test]
fn kanalbyten_med_hevc() {
    let data = Arc::new(film(16, &HEVC));
    let begun = Instant::now() - Duration::from_secs(2);
    let server = Server::single(move |_, s| channel(s, &data, begun, 1.5, 99.0));
    let sink = || -> Box<dyn dopeplayer::audio::Sink> { Box::new(Silent::new(1.0)) };
    let player = Player::open(net(&server.url("/0")), Box::new(sink));
    let mut times = Vec::new();
    for number in 1..=8 {
        let start = Instant::now();
        while player.stats().first_picture.is_none() || start.elapsed() < Duration::from_millis(600) {
            assert!(start.elapsed() < Duration::from_secs(5), "{:?}", player.error());
            match player.poll(Instant::now()) {
                Poll::Show(_) => {}
                Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(2))),
                Poll::Ended => panic!("{:?}", player.error()),
            }
        }
        times.push(player.stats().first_picture.unwrap());
        assert_eq!(player.stats().damaged, 0);
        player.change(net(&server.url(&format!("/{number}"))));
    }
    drop(player);
    let ms: Vec<String> = times.iter().map(|t| format!("{:.1}", t.as_secs_f64() * 1000.0)).collect();
    println!("hevc, från byte till bild, utan nätets fördröjning: {} ms", ms.join(" "));
    assert!(times.iter().all(|t| *t < Duration::from_millis(500)));
    alone(&server);
}

/// Ger lite i taget, som nätet gör.
struct Trickle(Cursor<Vec<u8>>);

impl Read for Trickle {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        let most = out.len().min(7 * 188);
        self.0.read(&mut out[..most])
    }
}

/// En sändning som byter bildformat mitt i, utan avbrott, till och från
/// HEVC: var avkodare får bara sitt eget, och ingen bild visas trasig.
#[test]
fn byter_till_och_fran_hevc() {
    let h264 = ["-c:v", "libx264", "-preset", "veryfast", "-g", "25"];
    std::thread::scope(|scope| {
        // Så börjar den nya precis där den gamla slutar, för ffmpeg flyttar
        // fram den gamla lika många bilder som kodaren vänder på.
        for (name, first, second, offset) in [
            ("mpeg2 och sedan hevc", &[][..], &HEVC[..], "6.04"),
            ("hevc och sedan mpeg2", &HEVC[..], &[][..], "6.08"),
            ("h264 och sedan hevc", &h264[..], &HEVC[..], "6.08"),
            ("hevc och sedan h264", &HEVC[..], &h264[..], "6.08"),
            ("två bilder för tidigt", &h264[..], &HEVC[..], "6"),
        ] {
            scope.spawn(move || {
                let mut data = film(6, first);
                data.extend(film(6, &[second, &["-output_ts_offset", offset]].concat()));
                let seen = watch(stream(Trickle(Cursor::new(data))), 1.0, |_, _| {});
                let errors = errors(&seen);
                println!("{name}: ms efter ljudet: {errors:.1?}; {:?}", seen.stats);
                let stats = &seen.stats;
                assert_eq!((seen.error.as_ref(), stats.damaged, stats.stalls), (None, 0, 0), "{name}");
                if offset == "6" {
                    // Den nyas första bilder har tider som redan är visade. Om
                    // just blinkningen syns beror på när skärmen frågar.
                    assert!(matches!(seen.flashes.len(), 11 | 12) && stats.shown >= 295 && stats.dropped <= 2, "{name}: {stats:?}");
                } else {
                    assert_eq!((seen.flashes.len(), stats.shown, stats.dropped), (12, 300, 0), "{name}");
                    assert!(errors.iter().all(|e| e.abs() < 20.0), "{name}: {errors:?}");
                }
            });
        }
    });
}
