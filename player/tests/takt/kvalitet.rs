//! The network becomes too slow in the middle of a segment, and the same segment is fetched again in a lighter
//! quality. Nothing may stop, be played twice or come out of step.
use super::dash::{dash, stamp};
use super::mp4::{APART, FMP4, Files, SECONDS, hls};
use super::nat::{alone, net, server::{Server, file, respond}};
use super::{check, common::fair, film, watch, watch_until};
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use std::io::Write;
use std::time::{Duration, Instant};

const LENGTH: u32 = 20;
const H264: [&str; 4] = ["-c:v", "libx264", "-preset", "veryfast"];
const MASTER: &str = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=6000000,CODECS=\"CA,mp4a.40.2\"\n/a/LIST\n#EXT-X-STREAM-INF:BANDWIDTH=600000,CODECS=\"CB,mp4a.40.2\"\n/b/LIST\n";

/// Sends it slowly, in so many seconds.
fn slowly(s: &mut std::net::TcpStream, data: &[u8], seconds: f64) -> bool {
    if s.write_all(format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", data.len()).as_bytes()).is_err() {
        return false;
    }
    let parts = (seconds * 20.0).ceil().max(1.0);
    for part in data.chunks((data.len() as f64 / parts).ceil() as usize) {
        std::thread::sleep(Duration::from_secs_f64(seconds / parts));
        if s.write_all(part).is_err() {
            return false;
        }
    }
    true
}

struct Case {
    name: &'static str,
    first: Vec<&'static str>,
    second: Vec<&'static str>,
    pack: Vec<&'static str>,
    /// Where the clock of the second one starts, and how long its segments are.
    zero: &'static str,
    long: &'static str,
    dash: bool,
}

fn made(case: &Case) -> Files {
    let codec = |c: &[&'static str]| if c.contains(&"libx265") { "hvc1.1.6.L60" } else { "avc1.4d400d" };
    let mut all = Files::new();
    for (folder, codecs, zero, long) in [("a", &case.first, "900", "4"), ("b", &case.second, case.zero, case.long)] {
        let film = film(LENGTH, &[&SECONDS[..], codecs, &["-c:a", "aac", "-f", "matroska"]].concat());
        let name = format!("kvalitet-{}-{folder}", case.name.replace(' ', "-"));
        let files = if case.dash {
            dash(&name, &film, &[&case.pack[..], &["-seg_duration", long]].concat())
        } else {
            hls(&name, &film, &[&case.pack[..], &["-hls_time", long, "-output_ts_offset", zero]].concat())
        };
        all.extend(files.into_iter().map(|(path, data)| (format!("/{folder}{path}"), data)));
    }
    if case.dash {
        // The picture of the second one as one more choice in the first.
        let text = |f: &str| String::from_utf8(all[&format!("/{f}/m")].clone()).unwrap();
        let picture = |t: &str| {
            let from = t.find("<Representation").unwrap();
            (from, t.find("</Representation>").unwrap() + "</Representation>".len())
        };
        let rate = |t: &str, rate: &str| {
            let from = t.find("bandwidth=\"").unwrap() + 11;
            format!("{}{rate}{}", &t[..from], &t[from + t[from..].find('"').unwrap()..])
        };
        let (a, b) = (text("a"), text("b"));
        let ((from, to), (second, end)) = (picture(&a), picture(&b));
        let first = rate(&a[from..to], "6000000").replace("init-stream", "/a/init-stream").replace("chunk-stream", "/a/chunk-stream");
        let second = rate(&b[second..end], "600000").replace("$RepresentationID$", "0").replace("init-stream", "/b/init-stream").replace("chunk-stream", "/b/chunk-stream");
        let second = second.replacen("id=\"0\"", "id=\"9\"", 1);
        let rest = a[to..].replace("init-stream", "/a/init-stream").replace("chunk-stream", "/a/chunk-stream");
        all.insert("/m".into(), format!("{}{first}{second}{rest}", &a[..from]).into_bytes());
    } else {
        let apart = case.pack.contains(&APART[0]);
        let mut text = MASTER.replace("LIST", if apart { "bild.m3u8" } else { "allt.m3u8" });
        text = text.replace("CA", codec(&case.first)).replace("CB", codec(&case.second));
        if apart {
            text = text.replace("#EXT-X-STREAM-INF:", "#EXT-X-STREAM-INF:AUDIO=\"l\",");
            text += "#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"l\",NAME=\"x\",DEFAULT=YES,URI=\"/a/ljud.m3u8\"\n";
        }
        all.insert("/m".into(), text.into_bytes());
    }
    all
}

/// Is it a segment of the picture, and not a list, a header or the sound?
fn is_picture(path: &str) -> bool {
    !path.contains("m3u8") && !path.contains("init") && !path.contains("ljud") && !path.contains("stream1") && path != "/m"
}

fn paths(server: &Server) -> Vec<String> {
    server.requests().iter().map(|r| r.path.clone()).filter(|p| is_picture(p)).collect()
}

#[test]
fn en_tung_bit_avbryts_och_tas_i_lagre_kvalitet() {
    let h264 = H264.to_vec();
    let hevc = vec!["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25:open-gop=0"];
    let case = |name, pack: &[&'static str]| Case { name, first: h264.clone(), second: h264.clone(), pack: pack.to_vec(), zero: "900", long: "4", dash: false };
    let cases = [
        case("ts", &[]),
        Case { zero: "5000", ..case("ts med andra tider", &[]) },
        case("ts, ljudet för sig", &APART),
        case("fmp4", &FMP4),
        case("fmp4, ljudet för sig", &[APART, FMP4].concat()),
        Case { first: hevc.clone(), ..case("hevc till h264", &FMP4) },
        Case { second: hevc, ..case("h264 till hevc i ts", &[]) },
        Case { dash: true, ..case("dash", &[]) },
        Case { dash: true, long: "5", ..case("dash med andra längder", &[]) },
    ];
    let made: Vec<_> = std::thread::scope(|scope| {
        let all: Vec<_> = cases.iter().map(|case| scope.spawn(move || (case.name, made(case)))).collect();
        all.into_iter().map(|one| one.join().unwrap()).collect()
    });
    fair(|| {
        std::thread::scope(|scope| {
            for (name, files) in &made {
                let files = files.clone();
                scope.spawn(move || {
                    let seen_heavy = std::sync::atomic::AtomicUsize::new(0);
                    let server = Server::single(move |r, s| {
                        if !is_picture(&r.path) {
                            return match files.get(&r.path) { Some(data) => file(r, s, data), None => respond(s, "404 Not Found", "", b"") };
                        }
                        let heavy = r.path.starts_with("/a/");
                        // The first is fast, and then four seconds take sixteen.
                        let slow = heavy && seen_heavy.fetch_add(1, std::sync::atomic::Ordering::Relaxed) > 0;
                        slowly(s, &files[&r.path], if slow { 16.0 } else { 0.4 })
                    });
                    let mut seen = watch(net(&server.url("/m")), 1.0, |_, _| {});
                    // The first segment comes slowly, so the first picture is shown before there is sound.
                    assert_eq!(seen.flashes.len(), LENGTH as usize, "{name}");
                    seen.flashes.remove(0);
                    let steps: Vec<i64> = seen.pts.windows(2).map(|w| w[1] as i64 - w[0] as i64).collect();
                    let missing: i64 = steps.iter().map(|s| (s + 1800) / 3600 - 1).filter(|n| *n > 0).sum();
                    println!("{name}: {:?}, saknas {missing}, minsta steg {:?}, pip {}", paths(&server), steps.iter().min(), seen.beeps.len());
                    check(name, &seen, LENGTH as usize - 1, 20.0);
                    let asked = paths(&server);
                    assert_eq!(asked.iter().filter(|p| p.starts_with("/a/")).count(), 2, "{name}: {asked:?}");
                    assert!(steps.iter().all(|s| *s > 0), "{name}: en bild kom två gånger");
                    assert!(missing <= 4, "{name}: {missing} bilder saknas");
                    assert_eq!((seen.stats.stalls, seen.beeps.len()), (0, LENGTH as usize), "{name}");
                    alone(&server);
                });
            }
        });
    });
}

/// A dip that ends by itself changes nothing, and a lighter one that does not exist leads back.
#[test]
fn en_kort_svacka_ger_inget_byte_och_en_lista_som_saknas_gar_tillbaka() {
    let case = Case { name: "svacka", first: H264.to_vec(), second: H264.to_vec(), pack: vec![], zero: "900", long: "4", dash: false };
    let files = made(&case);
    fair(|| {
        std::thread::scope(|scope| {
            for (name, slow, lacks) in [("svacka", 5.0, false), ("listan saknas", 16.0, true)] {
                let files = files.clone();
                scope.spawn(move || {
                    let count = std::sync::atomic::AtomicUsize::new(0);
                    let server = Server::single(move |r, s| {
                        if lacks && r.path == "/b/allt.m3u8" {
                            return respond(s, "404 Not Found", "", b"");
                        }
                        if !is_picture(&r.path) {
                            return file(r, s, &files[&r.path]);
                        }
                        let at = count.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                        slowly(s, &files[&r.path], if at == 2 - usize::from(lacks) { slow } else { 0.4 })
                    });
                    let mut seen = watch(net(&server.url("/m")), 1.0, |_, _| {});
                    println!("{name}: {:?}, {:?}", paths(&server), seen.stats);
                    assert_eq!(seen.flashes.len(), LENGTH as usize, "{name}");
                    seen.flashes.remove(0); // Before there is sound, as above.
                    check(name, &seen, LENGTH as usize - 1, 20.0);
                    assert!(paths(&server).iter().all(|p| p.starts_with("/a/")), "{name}");
                    assert!(seen.pts.windows(2).all(|w| w[1] > w[0]), "{name}");
                    assert_eq!((seen.stats.shown, seen.stats.stalls), (25 * u64::from(LENGTH), 0), "{name}");
                });
            }
        });
    });
}

/// Seeking, recording and a live stream while the segment is given up.
#[test]
fn avbruten_bit_med_spolning_inspelning_och_direkt() {
    let case = Case { name: "samtidigt", first: H264.to_vec(), second: H264.to_vec(), pack: vec![], zero: "900", long: "4", dash: false };
    let files = made(&case);
    let slow = move |files: Files, live: Option<Instant>| {
        let count = std::sync::atomic::AtomicUsize::new(0);
        Server::single(move |r, s| {
            if let Some(begun) = live.filter(|_| r.path.ends_with("allt.m3u8")) {
                let last = 3 + begun.elapsed().as_secs() as usize / 4;
                let parts: String = (last - 3..last.min(5)).map(|n| format!("#EXTINF:4.0,\nallt{n}.ts\n")).collect();
                let end = if last >= 5 { "#EXT-X-ENDLIST\n" } else { "" };
                let text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:{}\n{parts}{end}", last - 3);
                return respond(s, "200 OK", "", text.as_bytes());
            }
            if !is_picture(&r.path) {
                return file(r, s, &files[&r.path]);
            }
            let heavy = r.path.starts_with("/a/") && count.fetch_add(1, std::sync::atomic::Ordering::Relaxed) > 0;
            slowly(s, &files[&r.path], if heavy { 16.0 } else { 0.4 })
        })
    };
    fair(|| {
        std::thread::scope(|scope| {
            for (n, at) in [1.2, 1.6, 2.0, 2.4, 2.8].into_iter().enumerate() {
                for to in [0.5, 9.0] {
                    let files = files.clone();
                    scope.spawn(move || {
                        let name = format!("spolar efter {at} till {to}");
                        let server = slow(files, None);
                        let mut done = false;
                        let seen = watch(net(&server.url("/m")), 1.0, |player, now| {
                            if !done && now.as_secs_f64() > at {
                                done = player.seek(to);
                            }
                        });
                        println!("{name}: {:?}, {} blink, {:?}", paths(&server), seen.flashes.len(), seen.stats);
                        assert!(seen.error.is_none() && done, "{n} {name}");
                        let back = seen.pts.windows(2).filter(|w| w[1] <= w[0]).count();
                        assert!(back <= usize::from(to < at), "{name}: {back} bakåt");
                        // All that is after the place has been shown.
                        assert!(seen.pts.len() as f64 >= (f64::from(LENGTH) - to) * 25.0 - 4.0, "{name}");
                        let errors = super::errors(&seen);
                        assert!(errors.iter().rev().take(8).all(|e| e.abs() < 20.0), "{name}: {errors:?}");
                        alone(&server);
                    });
                }
            }
            for at in [0.5, 2.0, 3.0] {
                let files = files.clone();
                scope.spawn(move || {
                    let out = super::common::Temp::unique("kvalitet.ts");
                    let server = slow(files, None);
                    let mut done = false;
                    let seen = watch(net(&server.url("/m")), 1.0, |player, now| {
                        if !done && now.as_secs_f64() > at {
                            player.record(&out.0).unwrap();
                            done = true;
                        }
                    });
                    println!("spelar in efter {at}: {:?}, {:?}, {} byte", paths(&server), seen.stats, out.read().len());
                    assert!(seen.error.is_none() && seen.pts.windows(2).all(|w| w[1] > w[0]));
                    let times = super::common::ffmpeg(&["-i", &out.0, "-map", "0:v", "-f", "rawvideo", "-s", "16x16", "-pix_fmt", "gray"], &[]).len() / 256;
                    println!("spelar in efter {at}: {times} bilder i filen");
                    assert!(times >= 25 * (LENGTH as usize - 5), "{times}");
                    alone(&server);
                });
            }
            let files = files.clone();
            scope.spawn(move || {
                let server = slow(files, Some(Instant::now()));
                let seen = watch(net(&server.url("/m")), 1.0, |_, _| {});
                println!("direkt: {:?}, {:?}", paths(&server), seen.stats);
                assert!(paths(&server).iter().any(|p| p.starts_with("/b/")));
                assert!(seen.error.is_none() && seen.pts.windows(2).all(|w| w[1] > w[0] && w[1] - w[0] <= 3 * 3600));
                assert_eq!(seen.stats.stalls, 0);
                alone(&server);
            });
        });
    });
}

/// The same as in the first test, but live and with time shift. What was given up must not be left when
/// someone seeks back: there everything is whole, and nothing is fetched again.
#[test]
fn avbruten_bit_med_tidsforskjutning_ar_hel_nar_man_spolar_tillbaka() {
    let h264 = H264.to_vec();
    let hevc = vec!["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25:open-gop=0"];
    let case = |name, pack: &[&'static str]| Case { name, first: h264.clone(), second: h264.clone(), pack: pack.to_vec(), zero: "900", long: "4", dash: false };
    let cases = [
        case("sparad ts", &[]),
        Case { zero: "5000", ..case("sparad ts med andra tider", &[]) },
        case("sparad ts, ljudet för sig", &APART),
        case("sparad fmp4", &FMP4),
        case("sparad fmp4, ljudet för sig", &[APART, FMP4].concat()),
        Case { first: hevc, ..case("sparad hevc till h264", &FMP4) },
        Case { dash: true, ..case("sparad dash", &["-use_timeline", "0"]) },
    ];
    let made: Vec<_> = std::thread::scope(|scope| {
        let all: Vec<_> = cases.iter().map(|case| scope.spawn(move || (case.name, case.dash, made(case)))).collect();
        all.into_iter().map(|one| one.join().unwrap()).collect()
    });
    fair(|| {
        std::thread::scope(|scope| {
            for &(name, dash, ref files) in &made {
                // Straight through, back over the place when all is here, and back while the lighter one is played.
                for back in [None, Some((11.0, 1.0)), Some((6.5, 2.0))] {
                    let files = files.clone();
                    scope.spawn(move || {
                        let name = format!("{name}, {back:?}");
                        let (begun, stamp) = (Instant::now(), stamp(std::time::SystemTime::UNIX_EPOCH.elapsed().unwrap().as_secs_f64() - 12.0));
                        let heavy = std::sync::atomic::AtomicUsize::new(0);
                        let server = Server::single(move |r, s| {
                            let Some(data) = files.get(&r.path) else { return respond(s, "404 Not Found", "", b"") };
                            if is_picture(&r.path) {
                                let slow = r.path.starts_with("/a/") && heavy.fetch_add(1, std::sync::atomic::Ordering::Relaxed) > 0;
                                slowly(s, data, if slow { 16.0 } else { 0.4 })
                            } else if dash && r.path == "/m" {
                                let text = String::from_utf8_lossy(data).replace("type=\"static\"", &format!("type=\"dynamic\" availabilityStartTime=\"{stamp}\" timeShiftBufferDepth=\"PT60S\" suggestedPresentationDelay=\"PT12S\" minimumUpdatePeriod=\"PT30S\""));
                                respond(s, "200 OK", "", text.as_bytes())
                            } else if r.path.ends_with(".m3u8") {
                                // Three segments at first, and then one more every four seconds.
                                let most = 3 + begun.elapsed().as_secs() as usize / 4;
                                let (mut text, mut count) = (String::new(), 0);
                                for line in String::from_utf8_lossy(data).lines().filter(|l| !l.contains("PLAYLIST-TYPE")) {
                                    count += usize::from(line.starts_with("#EXTINF"));
                                    if count > most {
                                        break;
                                    }
                                    text += &format!("{line}\n");
                                }
                                respond(s, "200 OK", "", text.as_bytes())
                            } else {
                                file(r, s, data)
                            }
                        });
                        let options = Options { timeshift: 64 << 20, ..Options::default() };
                        let (mut jumped, mut before) = (None, 0);
                        let mut count = 0;
                        let input = Source::Net(Box::new(Feed::new(&server.url("/m"), options).unwrap()));
                        let seen = watch_until(input, 1.0, Duration::from_secs(32), |player, now| {
                            count = player.stats().shown as usize;
                            if let Some((at, to)) = back && jumped.is_none() && now.as_secs_f64() > at && player.seek(to) {
                                (jumped, before) = (Some(now), count);
                            }
                        });
                        let asked = paths(&server);
                        let split = before.min(seen.pts.len());
                        // A picture or two from before may be shown after the order.
                        let turn = (split.saturating_sub(3)..seen.pts.len().saturating_sub(1)).find(|n| seen.pts[n + 1] < seen.pts[*n]).map_or(0, |n| n + 1);
                        let steps = |pts: &[u64]| pts.windows(2).map(|w| (w[1] as i64 - w[0] as i64 + 1800).div_euclid(3600)).collect::<Vec<_>>();
                        let (first, last) = (steps(&seen.pts[..turn]), steps(&seen.pts[turn..]));
                        let lost = |s: &[i64]| s.iter().map(|n| (n - 1).max(0)).sum::<i64>();
                        println!("{name}: {asked:?}, {} och {} bilder, saknas {} och {}, {} blink, {} pip, {:?}", turn, seen.pts.len() - turn, lost(&first), lost(&last), seen.flashes.len(), seen.beeps.len(), seen.stats);
                        assert!(seen.error.is_none() && first.iter().chain(&last).all(|n| *n > 0), "{name}: en bild kom två gånger");
                        assert_eq!(back.is_some(), turn > 0, "{name}");
                        assert_eq!(asked.iter().filter(|p| p.starts_with("/a/")).count(), 2, "{name}");
                        assert_eq!(asked.iter().collect::<std::collections::HashSet<_>>().len(), asked.len(), "{name}: något hämtades igen");
                        if back.is_some() {
                            // With another clock the sound decides the time, and it does not end exactly where the picture does.
                            assert!(lost(&last) <= i64::from(name.contains("andra tider")), "{name}: det sparade är inte helt");
                            assert!(last.len() as f64 > (f64::from(LENGTH) - back.unwrap().1) * 25.0 - 10.0, "{name}: {}", last.len());
                        } else {
                            assert!(lost(&last) <= 4 && seen.flashes.len() == LENGTH as usize && seen.beeps.len() == LENGTH as usize, "{name}");
                            // The description in DASH never says that it is over, so there it waits for more at the end.
                            assert_eq!(seen.stats.stalls, u64::from(dash), "{name}");
                        }
                        let errors = super::errors(&seen);
                        // The very first comes before there is sound, and a seek can cut one in half.
                        assert!(errors.iter().skip(1).filter(|e| e.abs() > 20.0).count() <= 2 * usize::from(back.is_some()), "{name}: {errors:?}");
                        alone(&server);
                    });
                }
            }
        });
    });
}

/// With time shift: a recording, a lighter quality that does not exist and seeking while the segment is given up.
#[test]
fn avbruten_bit_med_tidsforskjutning_och_inspelning() {
    let case = Case { name: "sparad samtidigt", first: H264.to_vec(), second: H264.to_vec(), pack: vec![], zero: "900", long: "4", dash: false };
    let files = made(&case);
    enum What { Record(f64), Lacks, Seek(f64, f64) }
    use What::*;
    fair(|| {
        std::thread::scope(|scope| {
            for (name, what) in [
                ("spelar in från start", Record(0.1)), ("spelar in medan den tunga biten kommer", Record(1.0)), ("spelar in efteråt", Record(3.0)),
                ("listan saknas", Lacks), ("spolar direkt", Seek(1.3, 0.5)), ("spolar i skarven", Seek(1.6, 0.5)), ("spolar strax efter", Seek(2.2, 1.0)),
            ] {
                let files = files.clone();
                scope.spawn(move || {
                    let (begun, lacks) = (Instant::now(), matches!(what, Lacks));
                    let heavy = std::sync::atomic::AtomicUsize::new(0);
                    let server = Server::single(move |r, s| {
                        if lacks && r.path == "/b/allt.m3u8" {
                            return respond(s, "404 Not Found", "", b"");
                        }
                        if r.path.ends_with("allt.m3u8") {
                            let last = (3 + begun.elapsed().as_secs() as usize / 4).min(5);
                            let parts: String = (0..last).map(|n| format!("#EXTINF:4.0,\nallt{n}.ts\n")).collect();
                            let end = if last == 5 { "#EXT-X-ENDLIST\n" } else { "" };
                            return respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:4\n{parts}{end}").as_bytes());
                        }
                        if !is_picture(&r.path) {
                            return file(r, s, &files[&r.path]);
                        }
                        let slow = r.path.starts_with("/a/") && heavy.fetch_add(1, std::sync::atomic::Ordering::Relaxed) == 1;
                        slowly(s, &files[&r.path], if slow { 16.0 } else { 0.4 })
                    });
                    let out = super::common::Temp::unique("sparad.ts");
                    let options = Options { timeshift: 64 << 20, ..Options::default() };
                    let mut done = false;
                    let seen = watch(Source::Net(Box::new(Feed::new(&server.url("/m"), options).unwrap())), 1.0, |player, now| match what {
                        Record(at) if !done && now.as_secs_f64() > at => done = player.record(&out.0).is_ok(),
                        Seek(at, to) if !done && now.as_secs_f64() > at => done = player.seek(to),
                        _ => {}
                    });
                    let back = seen.pts.windows(2).filter(|w| w[1] <= w[0]).count();
                    println!("{name}: {:?}, {} bilder, {back} bakåt, {} blink, {:?}", paths(&server), seen.pts.len(), seen.flashes.len(), seen.stats);
                    assert!(seen.error.is_none() && (done || lacks), "{name}");
                    assert!(back <= usize::from(matches!(what, Seek(..))), "{name}: {back}");
                    let errors = super::errors(&seen);
                    println!("{name}: ms efter ljudet: {errors:.1?}");
                    assert!(errors.iter().rev().take(15).all(|e| e.abs() < 20.0), "{name}: {errors:?}");
                    match what {
                        Lacks => {
                            assert!(paths(&server).iter().all(|p| p.starts_with("/a/")), "{name}");
                            assert_eq!((seen.pts.len(), seen.stats.stalls), (25 * LENGTH as usize, 0), "{name}");
                        }
                        Seek(_, to) => assert!(seen.pts.len() as f64 >= (f64::from(LENGTH) - to) * 25.0 - 4.0, "{name}"),
                        Record(at) => {
                            let times = super::common::ffmpeg(&["-i", &out.0, "-map", "0:v", "-f", "rawvideo", "-s", "16x16", "-pix_fmt", "gray"], &[]).len() / 256;
                            println!("{name}: {times} bilder i filen");
                            // Everything from the order on, and not much twice.
                            assert!((25 * (LENGTH as usize - at as usize - 1) - 4..=25 * LENGTH as usize + 25).contains(&times), "{name}: {times}");
                            assert!(seen.stats.shown >= 25 * u64::from(LENGTH) - 4, "{name}");
                        }
                    }
                    alone(&server);
                });
            }
        });
    });
}

/// While someone records no segment is given up, but the next one is to be the lighter one. While the slow
/// one was fetched the live list grew old, so it does not say that there is more.
#[test]
fn direkt_med_tidsforskjutning_byter_efter_en_langsam_bit() {
    let case = Case { name: "forskjutet", first: H264.to_vec(), second: H264.to_vec(), pack: vec![], zero: "900", long: "4", dash: false };
    let files = made(&case);
    fair(|| {
        std::thread::scope(|scope| {
            // The whole list or a window that moves, and the same numbers in both qualities or not.
            for (window, other, slow) in [(5, 0, 7.0), (2, 0, 7.0), (5, 1000, 7.0), (2, 0, 14.0)] {
                let files = files.clone();
                scope.spawn(move || {
                    let begun = Instant::now();
                    let server = Server::single(move |r, s| {
                        if r.path.ends_with("allt.m3u8") {
                            let last = (2 + begun.elapsed().as_secs() as usize / 4).min(5);
                            let first = last.saturating_sub(window);
                            let parts: String = (first..last).map(|n| format!("#EXTINF:4.0,\nallt{n}.ts\n")).collect();
                            let end = if last == 5 { "#EXT-X-ENDLIST\n" } else { "" };
                            let number = first + if r.path.starts_with("/b/") { other } else { 0 };
                            return respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MEDIA-SEQUENCE:{number}\n{parts}{end}").as_bytes());
                        }
                        if !is_picture(&r.path) {
                            return file(r, s, &files[&r.path]);
                        }
                        slowly(s, &files[&r.path], if r.path.starts_with("/a/") && !r.path.contains("allt0") { slow } else { 0.4 })
                    });
                    let (out, mut recording) = (super::common::Temp::unique("langsam.ts"), false);
                    let options = Options { timeshift: 64 << 20, ..Options::default() };
                    let seen = watch(Source::Net(Box::new(Feed::new(&server.url("/m"), options).unwrap())), 1.0, |player, _| recording = recording || player.record(&out.0).is_ok());
                    assert!(recording);
                    let asked = paths(&server);
                    println!("fönster {window}, {slow} s, andra nummer {other}: {asked:?}, {:?}", seen.stats);
                    assert_eq!(asked[..2], ["/a/allt0.ts", "/a/allt1.ts"]);
                    // With other numbers it is only known roughly where it is, and then it is better a little early.
                    let after = if other > 0 && asked[2] == "/b/allt1.ts" { &asked[3..] } else { &asked[2..] };
                    // After 14 seconds only 3 and 4 are left in the list, and then it is the oldest of them.
                    let wanted = &["/b/allt2.ts", "/b/allt3.ts", "/b/allt4.ts"][usize::from(slow > 8.0)..];
                    assert_eq!(after, wanted, "{window} {other} {slow}");
                    assert!(seen.error.is_none());
                    alone(&server);
                });
            }
        });
    });
}
