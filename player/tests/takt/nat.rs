//! The same flashes and beeps, but over the network, from servers that behave badly. The server refuses
//! a second connection, and counts them.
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

/// A channel that has been sending since `begun`. Whoever connects gets the latest `back` seconds at
/// once, and the connection holds until `until`.
pub fn channel(s: &mut TcpStream, data: &[u8], begun: Instant, back: f64, until: f64) -> bool {
    if s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_err() {
        return false;
    }
    let position = |time: f64| (time / SECONDS * data.len() as f64).clamp(0.0, data.len() as f64) as usize;
    // Anywhere in the stream, but aligned to the packets.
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
    let refused: Vec<&String> = log.iter().filter(|l| l.contains("the server answered 403")).collect();
    assert!(refused.len() == 1 && refused[0].starts_with("trying again: http://127.0.0.1"), "{log:?}");
    assert!(!log.concat().contains("kalle") && !log.concat().contains("hemlis"));
    alone(&server);
}

pub fn alone(server: &Server) {
    assert_eq!((server.most_open(), server.refused(), server.open_now()), (1, 0, 0), "fler än en förbindelse");
}

#[test]
fn bryts_men_det_nya_overlappar() {
    // Closes at 4, resets at 7 and breaks in the middle of a packet at 8. The last two are short, so the
    // third has to wait 3 s: that too must be overlapped.
    let data = CHANNEL.clone(); // First, because it can take time to make.
    let begun = Instant::now() - seconds(1.5);
    let server = Server::single(move |r, s| {
        let until = [4.0, 7.0, 99.0][r.connection.min(2)];
        channel(s, &data, begun, 5.0, until);
        if r.connection == 1 {
            std::thread::sleep(Duration::from_millis(50));
            reset(s);
        } else if r.connection > 1 {
            // Everything is sent in advance. The live stream does not end because of that.
            std::thread::sleep(seconds(7.0));
        }
        false
    });
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(SECONDS - 1.0), |_, _| {});
    // Everything is played, once: 0 to 13. The reserve is 1.5 s and the wait 3 s, so the picture stands
    // still for about 1.5 s.
    check("bryts två gånger, med överlapp", &seen, 14, 30.0);
    assert_eq!((seen.stats.reconnects, seen.stats.dropped, seen.stats.damaged), (2, 0, 0));
    assert!(seen.stats.repeated > 100, "{:?}", seen.stats);
    // Not a single picture is missing or comes twice, despite two interruptions.
    assert!(seen.pts.len() > 300 && seen.pts.windows(2).all(|w| w[1] - w[0] == 3600), "{:?}", seen.pts);
    alone(&server);
}

#[test]
fn bryts_och_fortsatter_dar_den_slutade() {
    // The server closes halfway between two key frames, and the new connection joins in where the live
    // stream is at that moment. Almost nothing is missing, so the picture must roll on without waiting for
    // the next key frame, which comes only after ten seconds.
    std::thread::scope(|scope| {
        for (name, options) in [
            ("h264", &["-c:v", "libx264", "-g", "250", "-sc_threshold", "0"][..]),
            ("hevc", &["-c:v", "libx265", "-x265-params", "keyint=250:min-keyint=250:scenecut=0:log-level=none"]),
            ("mpeg-2", &["-g", "250", "-sc_threshold", "1000000000"]),
        ] {
            scope.spawn(move || {
                let data = film(SECONDS as u32, &[options, &["-muxrate", "3M"]].concat());
                let begun = Instant::now();
                let server = Server::single(move |r, s| channel(s, &data, begun, 1.0 - r.connection as f64, [5.3, 99.0][r.connection.min(1)]) && false);
                let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(8.5), |_, _| {});
                // In the beginning the first picture may stand still while the reserve is built.
                let moving = seen.shown.iter().position(|t| *t - seen.shown[0] > seconds(1.0)).unwrap();
                let still = seen.shown[moving..].windows(2).map(|w| w[1] - w[0]).max().unwrap();
                let gap = seen.pts.windows(2).map(|w| w[1].saturating_sub(w[0]) / 90).max().unwrap();
                println!("{name}: stilla som mest {still:?}, saknar som mest {gap} ms, {:?}", seen.stats);
                assert_eq!((seen.stats.reconnects, seen.stats.stalls), (1, 0), "{name}");
                assert!(still < seconds(0.3) && gap < 300 && seen.pts.len() > 185, "{name}: {still:?}, {gap} ms, {} bilder", seen.pts.len());
                alone(&server);
            });
        }
    });
}

#[test]
fn blir_tyst_och_kommer_tillbaka_langre_fram() {
    // Goes silent at 4, without closing. That takes 5 s to notice, and what was sent meanwhile is gone.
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
    // A new source with the clock at an entirely different time, and response 503 for a while.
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

/// Eight seconds, then 404 for everything, except for a single response when the picture already stands
/// still. After it data is missing again, and that must be visible as long as it is so.
#[test]
fn det_syns_att_kanalen_star_still() {
    std::thread::scope(|scope| {
        let late = ["-output_ts_offset", "8"];
        let ways = [
            ("bara 404", vec![], None),
            ("bara bild, bara 404", vec!["-an"], None),
            ("bara ljud, bara 404", vec!["-vn"], None),
            ("en stund till", vec![], Some(film(2, &late))),
            // Then the picture runs by itself until it too has ended.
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

/// The same film once more when the picture already stands still: then it is over. The last pictures
/// are shown, and the end is reported.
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
    // Every third second nothing comes for 0.9 s, and then everything at once.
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
    // One stall is enough to learn. With a fixed reserve there were two.
    assert_eq!(seen.stats.stalls, 1);
    assert!(log.iter().any(|l| l.contains("unevenly")), "{log:?}");
    assert_eq!((seen.stats.dropped, seen.stats.damaged), (0, 0));
    alone(&server);
}

/// Splits a film into segments with ffmpeg, of one second.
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
    // Five seconds of one broadcast, then another with other times.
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
    // Starts three segments from the end, that is at number 1.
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

/// The server gives five seconds of film in one and a half when we seek. Meanwhile one picture on the way
/// is shown, and it changes neither the place, the numbers nor when the sound starts.
#[test]
fn en_bild_pa_vagen_nar_servern_ar_langsam() {
    let mkv = Arc::new(film(16, &["-g", "150", "-f", "matroska"]));
    std::thread::scope(|scope| {
        for (paused, sluggish) in [(false, true), (true, true), (false, false)] {
            let mkv = mkv.clone();
            scope.spawn(move || {
                let slow = Arc::new(AtomicBool::new(false));
                let late = slow.clone();
                let second = mkv.len() / 16;
                let server = Server::single(move |r, s| {
                    let from = r.range.map_or(0, |(from, _)| from);
                    if !late.load(Ordering::SeqCst) || from < second {
                        return file(r, s, &mkv);
                    }
                    let head = format!(
                        "HTTP/1.1 206 Partial Content\r\nContent-Length: {}\r\nContent-Range: bytes {from}-{}/{}\r\n\r\n",
                        mkv.len() - from, mkv.len() - 1, mkv.len()
                    );
                    let (first, rest) = mkv[from..].split_at((5 * second).min(mkv.len() - from));
                    s.write_all(head.as_bytes()).is_ok()
                        && first.chunks(second / 10).all(|part| {
                            std::thread::sleep(Duration::from_millis(30));
                            s.write_all(part).is_ok()
                        })
                        && s.write_all(rest).is_ok()
                });
                let (mut asked, mut log, mut last) = (None, Vec::new(), 0);
                let seen = watch_until(net(&server.url("/film.mkv")), 1.0, seconds(6.0), |player, time| {
                    if asked.is_none() && time > seconds(1.5) {
                        slow.store(sluggish, Ordering::SeqCst);
                        player.pause(paused);
                        assert!(player.seek(11.0));
                        asked = Some(Instant::now());
                    }
                    while let Some((number, _, event)) = player.event(last) {
                        last = number;
                        log.extend(Some(event.to_string()).filter(|e| e.starts_with("seek to")));
                    }
                    if asked.is_some() && log.is_empty() {
                        assert!(player.position().is_some_and(|p| (p - 11.0).abs() < 0.05), "{:?}", player.position());
                    }
                });
                let asked = asked.unwrap();
                let after: Vec<(f64, f64)> = seen.pts.iter().zip(&seen.shown).filter(|(_, at)| **at > asked)
                    .map(|(pts, at)| (*pts as f64 / 90_000.0, (*at - asked).as_secs_f64())).collect();
                println!("pausad {paused}, långsam {sluggish}: {:.2?} {log:?}", &after[..after.len().min(3)]);
                assert_eq!((seen.pts.len(), log.len(), seen.error), (seen.shown.len(), 1, None));
                let right = usize::from(sluggish);
                assert_eq!(seen.stats.shown as usize + right, seen.shown.len());
                if sluggish {
                    assert!((5.9..10.71).contains(&after[0].0) && (0.5..1.0).contains(&after[0].1), "{:?}", after[0]);
                }
                assert!((after[right].0 - 11.0).abs() < 0.05, "{:?}", after[right]);
                assert!(after[right..].windows(2).all(|w| w[1].0 > w[0].0));
                assert!(!paused || after.len() == right + 1, "{after:?}");
                // No sound before the right picture.
                let begins = asked + seconds(after[right].1);
                assert!(seen.beeps.iter().all(|b| *b < asked || *b + seconds(0.03) > begins), "ljud för tidigt");
            });
        }
    });
}

/// A file on a disk that is far away.
struct Far {
    file: std::io::Cursor<Vec<u8>>,
    slow: Arc<AtomicBool>,
}

impl std::io::Read for Far {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        if self.slow.swap(false, Ordering::SeqCst) {
            std::thread::sleep(Duration::from_millis(1300));
        }
        self.file.read(out)
    }
}

impl std::io::Seek for Far {
    fn seek(&mut self, to: std::io::SeekFrom) -> std::io::Result<u64> {
        self.file.seek(to)
    }
}

/// The log says what a slow seek in a file went to, and nothing extra about a quick one.
#[test]
fn langsam_spolning_i_fil_forklaras() {
    let mkv = film(16, &["-g", "50", "-f", "matroska"]);
    for sluggish in [true, false] {
        let slow = Arc::new(AtomicBool::new(false));
        let far = Far { file: std::io::Cursor::new(mkv.clone()), slow: slow.clone() };
        let (mut asked, mut log, mut last) = (false, Vec::new(), 0);
        watch_until(Source::File(Box::new(far)), 1.0, seconds(4.0), |player, time| {
            if !asked && time > seconds(1.0) {
                slow.store(sluggish, Ordering::SeqCst);
                assert!(player.seek(11.0));
                asked = true;
            }
            while let Some((number, _, event)) = player.event(last) {
                last = number;
                log.extend(Some(event.to_string()).filter(|e| e.starts_with("seek to")));
            }
        });
        println!("{log:?}");
        assert_eq!(log.len(), 1);
        let told = log[0].contains(". It read ") && log[0].contains("the slowest read took 1.3") && log[0].contains("the first packet with picture came after 1.3");
        assert_eq!((told, log[0].contains("It read")), (sluggish, sluggish), "{log:?}");
    }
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

/// An account with several channels, where everything is the same film.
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
    // Ten switches at once: only the last may remain.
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
        // A pipe that never says anything can be left too.
        let (reader, _writer) = std::io::pipe().unwrap();
        let player = Player::open(Source::pipe(reader).unwrap(), Box::new(|| Box::new(Silent::new(1.0))));
        std::thread::sleep(Duration::from_millis(100));
        let start = Instant::now();
        drop(player);
        assert!(start.elapsed() < Duration::from_millis(50), "{:?}", start.elapsed());
    }
}

/// The server promises ranges but always sends the whole file. The film plays from start to end, and a
/// seek gets a no instead of ending it.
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
                // Larger than what is read through instead of asking anew.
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

/// The server gives ranges of the file for the first two seconds, and then only the whole file. A seek
/// forward and one back must end up right anyway, and the film plays to the end.
#[test]
fn hela_filen_vid_ett_hopp() {
    fair(|| {
        let big = ["-g", "25", "-b:v", "4M", "-minrate", "4M", "-maxrate", "4M", "-bufsize", "2M"];
        let films = [
            ("ts", film(12, &[&big[..], &["-muxrate", "5M"]].concat())),
            ("mkv", film(12, &[&big[..], &["-f", "matroska"]].concat())),
            ("mp4", film(12, &[&big[..], &["-c:a", "aac", "-f", "mp4", "-movflags", "faststart"]].concat())),
            ("mp4, registret sist", film(12, &[&big[..], &["-c:a", "aac", "-f", "mp4"]].concat())),
        ];
        std::thread::scope(|scope| {
            for (name, data) in &films {
                // Bytes per second: as fast as possible, and four megabytes.
                for rate in [f64::MAX, 4e6] {
                    scope.spawn(move || {
                        let (copy, begun) = (data.clone(), Instant::now());
                        let server = Server::single(move |r, s| {
                            let (whole, begins) = (begun.elapsed() > seconds(2.0), Instant::now());
                            let from = if whole { 0 } else { r.range.map_or(0, |r| r.0) };
                            let head = if whole {
                                format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", copy.len())
                            } else {
                                format!("HTTP/1.1 206 X\r\nContent-Range: bytes {from}-{}/{}\r\nContent-Length: {}\r\n\r\n", copy.len() - 1, copy.len(), copy.len() - from)
                            };
                            let mut fine = s.write_all(head.as_bytes()).is_ok();
                            for (n, part) in copy[from..].chunks(20_000).enumerate() {
                                if !fine {
                                    return false;
                                }
                                // Only after the seek: the first picture is shown before the sound has come, so a slow start sets them
                                // apart without anything being wrong.
                                if whole {
                                    std::thread::sleep(seconds((n * 20_000) as f64 / rate).saturating_sub(begins.elapsed()));
                                }
                                fine = s.write_all(part).is_ok();
                            }
                            fine
                        });
                        let name = format!("{name}, {} MB, {}", data.len() / 1_000_000, if rate > 1e9 { "fort" } else { "4 MB/s" });
                        let (mut stage, mut asked, mut waits) = (0, Instant::now(), Vec::new());
                        let seen = watch_until(net(&server.url("/film")), 1.0, seconds(40.0), |player, time| {
                            let at = player.position().unwrap_or(0.0);
                            if stage == 0 && time > seconds(2.5) {
                                assert!(player.seek(8.5));
                                (stage, asked) = (1, Instant::now());
                            } else if stage == 1 && at > 11.4 {
                                assert!(player.seek(5.5));
                                (stage, asked) = (2, Instant::now());
                            } else if waits.len() < stage && at > [0.0, 8.6, 5.6][stage] {
                                waits.push(asked.elapsed().as_secs_f64() - 0.1);
                            }
                        });
                        println!("{name}: hoppen tog {waits:.2?}, {} frågor, {} blink, {:?}, {:?}", server.requests().len(), seen.flashes.len(), seen.error, seen.stats);
                        // 0, 1, 2 | 9, 10, 11 | 6 to 11
                        assert_eq!((stage, seen.error.clone()), (2, None), "{name}");
                        check(&name, &seen, 12, 30.0);
                        assert_eq!(seen.stats.damaged, 0, "{name}");
                        alone(&server);
                    });
                }
            }
        });
    });
}

/// The log says where to, how long it took and what it was due to, but never the address.
#[test]
fn loggen_sager_hur_lang_tid_ett_hopp_tog() {
    fair(|| {
        let data = film(30, &["-g", "25", "-muxrate", "2M"]);
        let slow = Arc::new(AtomicBool::new(false));
        let late = slow.clone();
        let server = Server::single(move |r, s| {
            if late.load(Ordering::SeqCst) {
                std::thread::sleep(Duration::from_millis(400));
            }
            file(r, s, &data)
        });
        let (mut log, mut last, mut step) = (Vec::new(), 0, 0);
        watch_until(net(&server.url("/film/kalle/hemlis/1.ts")), 1.0, seconds(6.0), |player, time| {
            // A seek that only reads, and two close together where the server delays.
            if step == 0 && time > seconds(1.0) {
                assert!(player.seek(12.0));
                step = 1;
            } else if step == 1 && time > seconds(3.0) {
                slow.store(true, Ordering::SeqCst);
                assert!(player.seek(5.0) && player.seek(21.0));
                step = 2;
            }
            while let Some((number, _, event)) = player.event(last) {
                last = number;
                let event = event.to_string();
                assert!(!event.contains("kalle") && !event.contains("hemlis"));
                if event.starts_with("seek to") {
                    println!("{event}");
                    log.push(event);
                }
            }
        });
        assert!(log.len() == 2 && log[0].starts_with("seek to 0:00:12: ") && log[1].starts_with("seek to 0:00:21: "), "{log:?}");
        assert!(!log[0].contains("One seek before") && log[1].ends_with(". One seek before it did not have time to show anything"), "{log:?}");
        // To the first picture, waiting for the server and reading.
        let times: Vec<Vec<f64>> = log.iter().map(|l| l.split_whitespace().filter_map(|w| w.parse().ok()).collect()).collect();
        assert!(times[0][0] < 0.35 && times[0][1] < 0.2, "{log:?}");
        assert!(times[1][1] >= 0.4 && times[1][2] < 0.35 && (times[1][0] - times[1][1] - times[1][2]).abs() < 0.02, "{log:?}");
    });
}

/// A channel that the server breaks after one second. If the app changes channel soon after it was the
/// app that closed, and that is nothing to report. Otherwise it is an interruption.
#[test]
fn loggen_sager_avbrott_men_inte_nar_vi_byter_kanal() {
    let data = CHANNEL.clone();
    for changes in [true, false] {
        let begun = Instant::now();
        let broken = Arc::new(AtomicBool::new(false));
        let (data, told) = (data.clone(), broken.clone());
        let server = Server::new(move |r, s| {
            // Whoever changes channel has closed the previous one, so no one answers there any more.
            let gone = changes && r.path == "/1.ts";
            if r.connection == 0 || !gone {
                channel(s, &data, begun, 2.0, if r.connection == 0 { 1.0 } else { 99.0 });
            }
            if r.connection == 0 || gone {
                reset(s);
                told.store(true, Ordering::SeqCst);
            }
            false
        });
        let (mut log, mut last, mut since) = (Vec::new(), 0, None);
        watch_until(net(&server.url("/1.ts")), 1.0, seconds(3.0), |player, _| {
            if broken.load(Ordering::SeqCst) && since.is_none() {
                since = Some(Instant::now());
            }
            if changes && since.is_some_and(|s| s.elapsed() > Duration::from_millis(60)) && server.requests().iter().all(|r| r.path != "/2.ts") {
                player.change(net(&server.url("/2.ts")));
                std::thread::sleep(Duration::from_millis(30));
            }
            while let Some((number, _, event)) = player.event(last) {
                last = number;
                log.push(event.to_string());
            }
        });
        println!("byter {changes}: {log:#?}");
        let again = log.iter().filter(|l| l.starts_with("trying again")).count();
        assert_eq!(again, usize::from(!changes), "{log:?}");
    }
}

/// A piece of the broadcast is lost on the way to the server. If the buffer is smaller than that the
/// picture stops, and then it must not stop once more for the same piece. The channel is then as far
/// behind the broadcast as before.
#[test]
fn ett_stycke_som_forsvinner_kostar_bara_en_gang() {
    let data = film(SECONDS as u32, &["-g", "12", "-muxrate", "3M"]);
    fair(|| {
        std::thread::scope(|scope| {
            for lost in [0.8, 1.0, 1.5] {
                let data = data.clone();
                scope.spawn(move || {
                    let begun = Instant::now();
                    let server = Server::single(move |_, s| {
                        channel(s, &data, begun, 0.0, 5.0);
                        std::thread::sleep(seconds(5.0 + lost).saturating_sub(begun.elapsed()));
                        let position = |time: f64| (time / SECONDS * data.len() as f64) as usize / 188 * 188;
                        live(s, &data, position(5.0 + lost), data.len(), || begun.elapsed().as_secs_f64() / SECONDS) && false
                    });
                    let seen = watch_until(net(&server.url("/1.ts")), 1.0, seconds(11.0), |_, _| {});
                    // How long after its own time each picture is shown.
                    let behind: Vec<f64> = seen.shown.iter().zip(&seen.pts).map(|(at, pts)| (*at - begun).as_secs_f64() - *pts as f64 / 90_000.0).collect();
                    let gap = seen.pts.windows(2).position(|w| w[1] - w[0] > 45_000).expect("stycket");
                    let (before, after) = (behind[gap / 2], behind[gap + 30]);
                    let still = seen.shown.windows(2).map(|w| (w[1] - w[0]).as_secs_f64()).skip(25).filter(|s| *s > 0.15).sum::<f64>();
                    println!("{lost} s: {:.2} s längre efter, stod still {still:.2} s, {:?}", after - before, seen.stats);
                    assert!(seen.stats.stalls == 1 && after - before < 0.4 && still < lost + 0.9, "{lost} s: {:.2} s längre efter, stilla {still:.2} s", after - before);
                    alone(&server);
                });
            }
        });
    });
}
