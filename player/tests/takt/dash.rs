//! DASH: films in all the ways an MPD can say where the segments are, and live streams that change
//! period.
use super::common::{Temp, ffmpeg};
use super::mp4::{APART, FMP4, Files, SECONDS, give, hls, seeks};
use super::nat::{alone, net, server::{Server, respond}};
use super::{check, film, watch, watch_until};
use std::time::{Duration, Instant, SystemTime};

/// A film made by ffmpeg, with the description in `/m`.
pub fn dash(name: &str, film: &[u8], extra: &[&str]) -> Files {
    let folder = Temp::unique(name);
    std::fs::create_dir_all(&folder.0).unwrap();
    let list = format!("{}/m", folder.0);
    let args = ["-i", "pipe:0", "-map", "0:v", "-map", "0:a", "-c", "copy", "-f", "dash", "-seg_duration", "2"];
    ffmpeg(&[&args[..], extra, &["-y", &list, "-map", "0:a", "-t", "0.1", "-f", "null"]].concat(), film);
    let files = std::fs::read_dir(&folder.0).unwrap().map(|e| e.unwrap().path());
    let files = files.map(|p| (format!("/{}", p.file_name().unwrap().to_str().unwrap()), std::fs::read(p).unwrap())).collect();
    std::fs::remove_dir_all(&folder.0).unwrap();
    files
}

/// Replaces the lists of segments with the place of the index in each file.
fn with_index(files: &mut Files) {
    let mut text = String::from_utf8(files["/m"].clone()).unwrap();
    while let Some(from) = text.find("<SegmentList") {
        let to = text.find("</SegmentList>").unwrap() + "</SegmentList>".len();
        let before = &text[..from];
        let name = &before[before.rfind("<BaseURL>").unwrap() + 9..before.rfind("</BaseURL>").unwrap()];
        let data = &files[&format!("/{name}")];
        let at = data.windows(4).position(|w| w == b"sidx").unwrap() - 4;
        let size = u32::from_be_bytes(data[at..at + 4].try_into().unwrap()) as usize;
        let base = format!("<SegmentBase indexRange=\"{at}-{}\"><Initialization range=\"0-{}\"/></SegmentBase>", at + size - 1, at - 1);
        text.replace_range(from..to, &base);
    }
    files.insert("/m".into(), text.into_bytes());
}

#[test]
fn dash_filmer_gar_att_spola() {
    let film = film(12, &[&SECONDS[..], &["-c:a", "aac", "-f", "matroska"]].concat());
    let mut indexed = dash("dash-register", &film, &["-single_file", "1", "-global_sidx", "1"]);
    with_index(&mut indexed);
    let films = [
        ("tidslinje", dash("dash-tid", &film, &[])),
        ("bara nummer", dash("dash-nummer", &film, &["-use_timeline", "0"])),
        ("lista", dash("dash-lista", &film, &["-use_template", "0"])),
        ("delar av en fil", dash("dash-en", &film, &["-single_file", "1"])),
        ("register", indexed),
    ];
    std::thread::scope(|scope| {
        for (name, files) in films {
            scope.spawn(move || {
                let server = Server::single(move |r, s| give(&files, r, s));
                let seen = watch(net(&server.url("/m")), 1.0, seeks(true));
                // 0, 1, 2 | 9, 10, 11 | 10, 11
                check(name, &seen, 8, 20.0);
                assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{name} {:?}", seen.length);
                println!("{name}: {} frågor på {} förbindelser", server.requests().len(), server.connections());
                alone(&server);
            });
        }
    });
}

/// Turns the first sound into AC-4, in the description and in the header of the file.
fn unplayable_sound(mut files: Files) -> Files {
    let text = String::from_utf8(files["/m"].clone()).unwrap();
    files.insert("/m".into(), text.replacen("mp4a.40.2", "ac-4.02.01.03", 1).into_bytes());
    let head = files.iter_mut().filter(|f| f.0.contains("init") && f.1.windows(4).any(|w| w == b"mp4a")).min_by_key(|f| f.0.clone()).unwrap().1;
    let at = head.windows(4).position(|w| w == b"mp4a").unwrap();
    head[at..at + 4].copy_from_slice(b"ac-4");
    files
}

#[test]
fn ac4_i_dash_sags_och_bilden_gar_vidare() {
    let made = |name: &str, sounds: &[&str]| {
        let film = film(4, &[&["-map", "0:v"], sounds, &SECONDS, &["-c:a", "aac", "-f", "matroska"]].concat());
        let files = unplayable_sound(dash(name, &film, &[]));
        let server = Server::single(move |r, s| give(&files, r, s));
        watch(net(&server.url("/m")), 1.0, |_, _| {})
    };
    let only = made("dash-ac4", &["-map", "1:a"]);
    assert_eq!((only.flashes.len(), only.stats.shown, only.beeps.len()), (4, 100, 0));
    assert_eq!(only.error.as_deref(), Some("the sound can't be played: AC-4 is not supported"));
    let both = made("dash-ac4-aac", &["-map", "1:a", "-map", "1:a"]);
    assert_eq!((both.flashes.len(), both.stats.shown, both.beeps.len()), (4, 100, 4));
    assert_eq!(both.error, None);
}

const HEAD: &str = "<?xml version=\"1.0\"?>\n<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\"";

/// Seconds from 1970 as a time in XML.
pub fn stamp(time: f64) -> String {
    let (days, rest) = ((time / 86_400.0).floor(), time.rem_euclid(86_400.0));
    // No month is needed: the days are counted from January 1, 1970 in whole years of 365 and leap days.
    let (mut year, mut left) = (1970, days as i64);
    let leap = |y: i64| y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
    while left >= 365 + i64::from(leap(year)) {
        left -= 365 + i64::from(leap(year));
        year += 1;
    }
    let mut month = 0;
    let lengths = [31, 28 + i64::from(leap(year)), 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    while left >= lengths[month] {
        left -= lengths[month];
        month += 1;
    }
    format!("{year}-{:02}-{:02}T{:02}:{:02}:{:06.3}Z", month + 1, left + 1, (rest / 3600.0) as u32, (rest / 60.0) as u32 % 60, rest % 60.0)
}

/// Two programs after each other, each with its own count of the time, in segments of one second.
pub fn two_programs() -> [Files; 2] {
    let part = |seconds, channels, offset: &str| {
        let film = film(seconds, &[&SECONDS[..], &["-c:a", "aac", "-ac", channels, "-f", "matroska"]].concat());
        let made = hls(&format!("dash-direkt-{offset}"), &film, &[&APART[..], &FMP4, &["-output_ts_offset", offset]].concat());
        let mut files = Files::new();
        for lane in ["bild", "ljud"] {
            let text = String::from_utf8(made[&format!("/{lane}.m3u8")].clone()).unwrap();
            let map = text.lines().find_map(|l| l.strip_prefix("#EXT-X-MAP:URI=\"")).unwrap().trim_end_matches('"');
            files.insert(format!("{lane}/i"), made[&format!("/{map}")].clone());
            let mut lengths = String::new();
            for (n, line) in text.lines().filter(|l| !l.starts_with('#')).enumerate() {
                files.insert(format!("{lane}/{n}"), made[&format!("/{line}")].clone());
            }
            text.lines().filter_map(|l| l.strip_prefix("#EXTINF:")).for_each(|l| lengths += &format!("{}\n", l.trim_end_matches(',')));
            files.insert(format!("{lane}/längder"), lengths.into_bytes());
        }
        files
    };
    [part(40, "2", "100"), part(20, "6", "700")]
}

/// `/m`: with numbers and a clock that runs entirely differently. `/t`: with times that are filled in
/// along the way.
pub fn broadcast(programs: [Files; 2], started: Instant) -> Server {
    const AWAY: f64 = 123_456.0;
    let now = || SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).unwrap().as_secs_f64() + AWAY;
    let begun = now() - started.elapsed().as_secs_f64();
    Server::single(move |r, s| {
        if r.path == "/klocka" {
            return respond(s, "200 OK", "", stamp(now()).as_bytes());
        }
        let here = started.elapsed().as_secs_f64();
        let period = |n: usize, body: [String; 2]| {
            let [picture, sound] = body;
            let start = [0, 40][n];
            format!(
                "<Period id=\"p{n}\" start=\"PT{start}S\"><BaseURL>{n}/</BaseURL>\
                 <AdaptationSet mimeType=\"video/mp4\">{picture}<Representation id=\"bild\" bandwidth=\"900000\"/></AdaptationSet>\
                 <AdaptationSet mimeType=\"audio/mp4\" codecs=\"mp4a.40.2\" lang=\"sv\">{sound}<Representation id=\"ljud\" bandwidth=\"90000\"/></AdaptationSet></Period>"
            )
        };
        if r.path == "/m" {
            let body = |n: usize| {
                let offset = [100, 700][n];
                let one = format!("<SegmentTemplate duration=\"1\" startNumber=\"0\" presentationTimeOffset=\"{offset}\" media=\"$RepresentationID$/$Number$\" initialization=\"$RepresentationID$/i\"/>");
                period(n, [one.clone(), one])
            };
            let text = format!(
                "{HEAD} type=\"dynamic\" availabilityStartTime=\"{}\" timeShiftBufferDepth=\"PT60S\" minimumUpdatePeriod=\"PT30S\">{}{}\
                 <UTCTiming schemeIdUri=\"urn:mpeg:dash:utc:http-iso:2014\" value=\"/klocka\"/></MPD>",
                stamp(begun), body(0), body(1)
            );
            return respond(s, "200 OK", "", text.as_bytes());
        }
        if r.path == "/t" {
            let mut text = format!("{HEAD} type=\"dynamic\" availabilityStartTime=\"{}\" timeShiftBufferDepth=\"PT6S\" minimumUpdatePeriod=\"PT0S\">", stamp(begun));
            for (n, files) in programs.iter().enumerate() {
                let start = [0.0, 40.0][n];
                let lines = ["bild", "ljud"].map(|lane| {
                    let mut at = 0.0f64;
                    let (mut out, mut first) = (String::new(), None);
                    let lengths = String::from_utf8(files[&format!("{lane}/längder")].clone()).unwrap();
                    for (k, length) in lengths.lines().map(|l| l.parse::<f64>().unwrap()).enumerate() {
                        let end = start + at + length;
                        if end <= here && end > here - 7.0 {
                            first.get_or_insert(k);
                            let ticks = |t: f64| ((t + [100.0, 700.0][n]) * 90_000.0).round() as u64;
                            out += &format!("<S t=\"{}\" d=\"{}\"/>", ticks(at), ticks(at + length) - ticks(at));
                        }
                        at += length;
                    }
                    let first = first?;
                    Some(format!("<SegmentTemplate timescale=\"90000\" startNumber=\"{first}\" presentationTimeOffset=\"{}\" media=\"$RepresentationID$/$Number$\" initialization=\"$RepresentationID$/i\"><SegmentTimeline>{out}</SegmentTimeline></SegmentTemplate>", [9_000_000, 63_000_000][n]))
                });
                if let [Some(picture), Some(sound)] = lines {
                    text += &period(n, [picture, sound]);
                }
            }
            return respond(s, "200 OK", "", (text + "</MPD>").as_bytes());
        }
        let (program, name) = r.path[1..].split_once('/').unwrap();
        let program: usize = program.parse().unwrap();
        // What has not been sent yet does not exist.
        let early = name.rsplit('/').next().unwrap().parse::<f64>().is_ok_and(|k| k + [1.0, 41.0][program] > here + 0.3);
        match programs[program].get(name).filter(|_| !early) {
            Some(data) => respond(s, "200 OK", "", data),
            None => respond(s, "404 Not Found", "", b""),
        }
    })
}

#[test]
fn dash_direkt_genom_tva_perioder() {
    let programs = two_programs();
    std::thread::scope(|scope| {
        let copy = programs.clone();
        scope.spawn(move || {
            let server = broadcast(copy, Instant::now() - Duration::from_secs_f64(38.5));
            let mut back = false;
            let seen = watch_until(net(&server.url("/m")), 1.0, Duration::from_secs(14), |player, time| {
                let Some(at) = player.position() else { return };
                if !back && time.as_millis() > 7000 {
                    let (from, to) = player.window().unwrap();
                    println!("vid {at:.2}, mellan {from:.1} och {to:.1}");
                    assert!((41.0..43.5).contains(&at) && from == 1.0 && (41.0..43.0).contains(&to));
                    back = player.seek(37.4);
                    assert!(back);
                } else if back && time.as_millis() > 8000 {
                    assert!((at - 37.4 - time.as_secs_f64() + 7.0).abs() < 0.3, "{at} efter {time:?}");
                }
            });
            // The key frames are at whole seconds. 36 to 42 and then 38 to 44.
            check("nummer", &seen, seen.flashes.len(), 40.0);
            assert!((13..=14).contains(&seen.flashes.len()), "{}", seen.flashes.len());
            assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
            let requests = server.requests();
            println!("första bilden {:?}, {} frågor på {} förbindelser", seen.stats.first_picture, requests.len(), server.connections());
            assert_eq!(requests.iter().filter(|r| r.path == "/klocka").count(), 1);
            assert_eq!(requests.iter().filter(|r| r.path == "/m").count(), 1);
            alone(&server);
        });
        scope.spawn(move || {
            let server = broadcast(programs, Instant::now() - Duration::from_secs_f64(34.5));
            let seen = watch_until(net(&server.url("/t")), 1.0, Duration::from_secs(14), |player, _| assert!(player.window().is_none()));
            check("tidslinje", &seen, seen.flashes.len(), 40.0);
            assert!((13..=15).contains(&seen.flashes.len()), "{}", seen.flashes.len());
            assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
            let lists: Vec<Instant> = server.requests().iter().filter(|r| r.path == "/t").map(|r| r.time).collect();
            println!("{} hämtningar av MPD av {} frågor på {} förbindelser", lists.len(), server.requests().len(), server.connections());
            assert!(lists.len() <= 32);
            alone(&server);
        });
    });
}
