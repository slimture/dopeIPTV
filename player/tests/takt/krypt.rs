//! Encrypted films with a key: from a file, and with HLS and DASH.
use super::cenc::{BITS, KEY, KID, OTHER, convert, lock, open_starts, pieces, rename, repair, turn};
use super::common::Temp;
use super::mp4::{Files, SECONDS, give, seeks, whole};
use super::nat::{alone, net, server::{Server, respond}};
use super::common::fair;
use super::{Keys, Seen, check, film, watch, watch_locked};
use dopeplayer::net::Cause;
use std::time::{Duration, Instant};

#[test]
fn lasta_filmer_med_nyckel() {
    let clear = |sound: &[&str]| film(12, &[&SECONDS[..], sound, &BITS.split(' ').collect::<Vec<_>>(), &["-c:a", "aac", "-f", "mp4"]].concat());
    let locked = |name: &str, data: &[u8], bits: &str| repair(&lock(&Temp::with(&format!("takt-{name}.mp4"), data), &format!("takt-last-{name}.mp4"), bits).read());
    let both = locked("allt", &clear(&["-g", "50", "-sc_threshold", "1000000000"]), BITS);
    // Separately they need an edit list, and it is not written with empty_moov: then the picture is 40 ms
    // and the sound 21 ms wrong already in the files.
    let listed = "frag_keyframe+delay_moov+default_base_moof";
    let single = |args: &[&str]| film(12, &[args, &["-movflags", listed, "-c:a", "aac", "-f", "mp4"]].concat());
    let picture = locked("bild", &single(&[&SECONDS[..], &["-g", "50", "-sc_threshold", "1000000000", "-an"]].concat()), &format!("-movflags {listed}"));
    let sound = locked("ljud", &single(&["-vn"]), "-movflags delay_moov+default_base_moof -frag_duration 1000000");
    let given = format!("{KID}:{KEY}");
    let hls = |data: Vec<u8>, key: &str| -> Files {
        let (head, parts) = pieces(&data);
        let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{key}\n#EXT-X-MAP:URI=\"/f\",BYTERANGE=\"{head}@0\"\n");
        parts.iter().for_each(|(at, size)| text += &format!("#EXTINF:1,\n#EXT-X-BYTERANGE:{size}@{at}\n/f\n"));
        let key = (0..16).map(|i| u8::from_str_radix(&KEY[2 * i..2 * i + 2], 16).unwrap()).collect();
        [("/m".into(), (text + "#EXT-X-ENDLIST\n").into_bytes()), ("/f".into(), data), ("/k".into(), key)].into()
    };
    let dash: Files = {
        let mut text = "<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\" type=\"static\" mediaPresentationDuration=\"PT12S\"><Period>".to_string();
        for (kind, data) in [("video", &picture), ("audio", &sound)] {
            let (head, parts) = pieces(data);
            text += &format!("<AdaptationSet mimeType=\"{kind}/mp4\"><ContentProtection schemeIdUri=\"urn:mpeg:dash:mp4protection:2011\" value=\"cenc\"/>\
                <Representation id=\"{kind}\" bandwidth=\"1000\"><BaseURL>/{kind}</BaseURL><SegmentList duration=\"1\"><Initialization range=\"0-{}\"/>", head - 1);
            parts.iter().for_each(|(at, size)| text += &format!("<SegmentURL mediaRange=\"{at}-{}\"/>", at + size - 1));
            text += "</SegmentList></Representation></AdaptationSet>";
        }
        [("/m".into(), (text + "</Period></MPD>").into_bytes()), ("/video".into(), picture), ("/audio".into(), sound)].into()
    };
    let films: [(&str, Option<()>, Files, &str); 5] = [
        ("fil", None, [("/m".into(), both.clone())].into(), given.as_str()),
        ("fil, cbcs", None, [("/m".into(), convert(&both, b"cbcs", true))].into(), &given),
        ("dash", Some(()), dash, &given),
        // The key for another system cannot be fetched, but is given.
        ("hls, given nyckel", Some(()), hls(convert(&both, b"cbcs", false), "#EXT-X-KEY:METHOD=SAMPLE-AES,KEYFORMAT=\"com.x\",URI=\"skd://x\""), &given),
        ("hls, hämtad nyckel", Some(()), hls(convert(&both, b"cbcs", true), "#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"/k\""), ""),
    ];
    std::thread::scope(|scope| {
        for (name, through_net, files, keys) in films {
            scope.spawn(move || {
                let input = whole(&files["/m"]);
                let server = Server::single(move |r, s| give(&files, r, s));
                let input = if through_net.is_some() { net(&server.url("/m")) } else { input };
                let seen = watch_locked(input, Keys::parse(keys).unwrap(), 1.0, Duration::MAX, seeks(true));
                check(name, &seen, 8, 20.0);
                assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                if through_net.is_some() {
                    println!("{name}: {} frågor på {} förbindelser", server.requests().len(), server.connections());
                    alone(&server);
                }
            });
        }
    });
    // Without a key that is to be said at once, not read on.
    let seen = watch(whole(&both), 1.0, |_, _| {});
    assert_eq!(seen.error.as_deref(), Some("the picture is encrypted and the key is missing"));
    assert!(seen.length < Duration::from_secs(1));
}

/// A live stream where the key has the right name but the wrong content. Nothing is shown, and that
/// must be said within a few seconds instead of being silent forever.
#[test]
fn direkt_med_fel_nyckel_sager_det() {
    let clear = |sound: &[&str]| film(40, &[&SECONDS[..], sound, &BITS.split(' ').collect::<Vec<_>>(), &["-c:a", "aac", "-f", "mp4"]].concat());
    let locked = |name: &str, data: &[u8], bits: &str| repair(&lock(&Temp::with(&format!("takt-{name}.mp4"), data), &format!("takt-last-{name}.mp4"), bits).read());
    let (plain, bits) = (clear(&["-vn", "-movflags", "empty_moov+default_base_moof", "-frag_duration", "1000000"]), "-movflags empty_moov+default_base_moof -frag_duration 1000000");
    let (picture, sound) = (locked("fel-bild", &clear(&["-an"]), BITS), locked("fel-ljud", &plain, bits));
    let wrong = format!("{KID}:{}", KEY.chars().rev().collect::<String>());
    std::thread::scope(|scope| {
        for (name, sound, list) in [("dash", &sound, "/mpd"), ("hls", &sound, "/m3u8"), ("dash med olåst ljud", &plain, "/mpd")] {
            let (picture, wrong) = (&picture, &wrong);
            scope.spawn(move || {
                let begun = Instant::now() - Duration::from_secs(10);
                let files = [picture.clone(), sound.clone()];
                let server = Server::single(move |r, s| {
                    let now = begun.elapsed().as_secs() as usize;
                    let part = |lane: usize, n: Option<usize>| {
                        let (head, parts) = pieces(&files[lane]);
                        n.map_or(files[lane][..head].to_vec(), |n| files[lane][parts[n].0..][..parts[n].1].to_vec())
                    };
                    let lane = usize::from(r.path.starts_with("/1"));
                    match &r.path[..] {
                        "/mpd" => {
                            let set = |n: usize, kind: &str| format!("<AdaptationSet mimeType=\"{kind}/mp4\"><SegmentTemplate duration=\"1\" startNumber=\"0\" media=\"/{n}/$Number$\" initialization=\"/{n}/i\"/>\
                                <Representation id=\"{n}\" bandwidth=\"1000\"/></AdaptationSet>");
                            let start = std::time::SystemTime::now().duration_since(std::time::SystemTime::UNIX_EPOCH).unwrap() - begun.elapsed();
                            let text = format!("<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\" type=\"dynamic\" availabilityStartTime=\"{}\" timeShiftBufferDepth=\"PT8S\" minimumUpdatePeriod=\"PT30S\">\
                                <Period id=\"0\" start=\"PT0S\">{}{}</Period></MPD>", super::dash::stamp(start.as_secs_f64()), set(0, "video"), set(1, "audio"));
                            respond(s, "200 OK", "", text.as_bytes())
                        }
                        "/m3u8" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"x\",DEFAULT=YES,URI=\"/1/l\"\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=320x240,AUDIO=\"a\"\n/0/l\n"),
                        path if path.ends_with("/l") => {
                            let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{}\n#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT=\"com.x\",URI=\"skd://x\"\n#EXT-X-MAP:URI=\"/{lane}/i\"\n", now - 6);
                            (now - 6..now).for_each(|n| text += &format!("#EXTINF:1,\n/{lane}/{n}\n"));
                            respond(s, "200 OK", "", text.as_bytes())
                        }
                        path => respond(s, "200 OK", "", &part(lane, path[3..].parse().ok())),
                    }
                });
                let mut told = None;
                let seen = watch_locked(net(&server.url(list)), Keys::parse(wrong).unwrap(), 1.0, Duration::from_secs(9), |player, time| {
                    if told.is_none() && player.error().is_some() {
                        told = Some((time, player.cause(), player.has_failed()));
                    }
                });
                println!("{name}: {told:?} {:?} {:?} pip: {}", seen.error, seen.stats, seen.beeps.len());
                let (time, cause, _) = told.expect("inget fel sades");
                assert!(time < Duration::from_secs(5) && cause == Some(Cause::Key), "{name} {time:?} {cause:?}");
                assert_eq!(seen.error.as_deref(), Some("the picture is encrypted and the key does not fit"), "{name}");
                assert!(seen.stats.shown == 0 && seen.stats.damaged >= 25, "{name}: {:?}", seen.stats);
                // If the sound can be played it is. Otherwise it is over, and the connection closed.
                let sounds = name.contains("olåst");
                assert!(if sounds { seen.beeps.len() >= 5 } else { seen.length < Duration::from_secs(6) }, "{name} {:?} {}", seen.length, seen.beeps.len());
                alone(&server);
            });
        }
    });
}

/// A film where the tracks each have their own name for the key, in fragments of one second.
fn filmed(name: &str, args: &[&str], sound: &[&str]) -> Vec<u8> {
    let clear = film(12, &[args, &BITS.split(' ').collect::<Vec<_>>(), &["-g", "25", "-pix_fmt", "yuv420p"], sound, &["-f", "mp4"]].concat());
    repair(&lock(&Temp::with(&format!("takt-{name}.mp4"), &clear), &format!("takt-last-{name}.mp4"), BITS).read())
}

const X264: [&str; 6] = ["-c:v", "libx264", "-preset", "veryfast", "-sc_threshold", "0"];
const VP9: [&str; 6] = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8"];
const AV1: [&str; 4] = ["-c:v", "libsvtav1", "-preset", "12"];
const AAC: [&str; 2] = ["-c:a", "aac"];

const PICTURE_WRONG: &str = "the picture is encrypted and the key does not fit";
const PICTURE_GONE: &str = "the picture is encrypted and the new key is missing";
const SOUND_WRONG: &str = "the sound is encrypted and the key does not fit";
const SOUND_GONE: &str = "the sound is encrypted and the new key is missing";

/// What was said, and when.
type Told = Vec<(Duration, Option<String>, Option<Cause>)>;

fn told(input: dopeplayer::player::Source, keys: &str) -> (Seen, Told, bool) {
    let (mut told, mut failed) = (Told::new(), false);
    let seen = watch_locked(input, Keys::parse(keys).unwrap(), 1.0, Duration::from_secs(20), |player, time| {
        failed = player.has_failed();
        let now = (player.error(), player.cause());
        if told.last().map_or(now.0.is_some(), |l| (l.1.as_ref(), l.2) != (now.0.as_ref(), now.1)) {
            told.push((time, now.0, now.1));
        }
    });
    (seen, told, failed)
}

/// Keys to the picture and the sound when the sound is called `OTHER`: right and wrong content.
fn keys() -> (String, String, String) {
    let back = KEY.chars().rev().collect::<String>();
    (format!("{KID}:{KEY}"), format!("{KID}:{back}"), format!("{KID}:{KEY},{OTHER}:{back}"))
}

/// The wrong key from the start. Noise in VP9, AV1 and Opus can be decoded, but must be neither seen
/// nor heard. If one of the tracks can be played it must be.
#[test]
fn fel_nyckel_till_bilden_eller_ljudet() {
    fair(fel_nyckel_till_bilden_eller_ljudet_en_gang);
}

fn fel_nyckel_till_bilden_eller_ljudet_en_gang() {
    let (right, wrong, half) = keys();
    let both = half.replace(KEY, &KEY.chars().rev().collect::<String>());
    let (vp9, av1, h264) = (filmed("vp9", &VP9, &AAC), filmed("av1", &AV1, &AAC), filmed("h264", &X264, &AAC));
    let (opus, radio) = (filmed("opus", &X264, &["-c:a", "libopus"]), filmed("radio", &["-vn"], &AAC));
    let opened = open_starts(&vp9);
    // What is to be seen and heard, and the error that remains in the end.
    type Case<'a> = (&'a str, Vec<u8>, &'a str, (bool, bool), Option<&'a str>);
    let films: [Case; 15] = [
        ("vp9, rätt", vp9.clone(), &right, (true, true), None),
        ("vp9 med öppna huvuden, rätt", opened.clone(), &right, (true, true), None),
        ("av1, rätt", av1.clone(), &right, (true, true), None),
        ("opus, rätt", opus.clone(), &right, (true, true), None),
        ("vp9", vp9, &wrong, (false, false), Some(PICTURE_WRONG)),
        ("vp9 med öppna huvuden", opened.clone(), &wrong, (false, false), Some(PICTURE_WRONG)),
        ("av1", av1.clone(), &wrong, (false, false), Some(PICTURE_WRONG)),
        ("h264 och aac med olika nycklar", rename(&h264, 1, OTHER), &both, (false, false), Some(PICTURE_WRONG)),
        ("bara ljud", radio, &wrong, (false, false), Some(SOUND_WRONG)),
        ("vp9, bara bilden", rename(&opened, 0, OTHER), &half, (false, true), Some(PICTURE_WRONG)),
        ("av1, bara bilden", rename(&av1, 0, OTHER), &half, (false, true), Some(PICTURE_WRONG)),
        ("av1, bilden saknar nyckel", rename(&av1, 0, OTHER), &right, (false, true), Some(PICTURE_WRONG)),
        ("aac, bara ljudet", rename(&h264, 1, OTHER), &half, (true, false), Some(SOUND_WRONG)),
        ("opus, bara ljudet", rename(&opus, 1, OTHER), &half, (true, false), Some(SOUND_WRONG)),
        ("aac, ljudet saknar nyckel", rename(&h264, 1, OTHER), &right, (true, false), Some(SOUND_WRONG)),
    ];
    for some in films.chunks(5) {
        std::thread::scope(|scope| {
            for (name, data, keys, (sees, hears), wanted) in some {
                scope.spawn(move || {
                    let (seen, told, failed) = told(whole(data), keys);
                    println!("{name}: {told:?} {:?} blink {} pip {} slut efter {:?}", seen.stats, seen.flashes.len(), seen.beeps.len(), seen.length);
                    assert_eq!(seen.error.as_deref(), *wanted, "{name}");
                    assert!(told.first().is_none_or(|t| t.0 < Duration::from_secs(2)) && told.iter().all(|t| t.2 == Some(Cause::Key)), "{name}");
                    if *sees {
                        assert_eq!((seen.stats.shown + seen.stats.dropped, seen.stats.damaged, seen.flashes.len()), (300, 0, 12), "{name}");
                        assert!(seen.stats.dropped < 5, "{name}");
                    } else {
                        // Some noise gets through before it can be told.
                        assert!(seen.stats.shown < 25, "{name}: {}", seen.stats.shown);
                    }
                    // The sound starts with the picture. If the first one, which is noise, comes late a few beeps are
                    // missing.
                    let least = if *sees { 12 } else { 9 };
                    assert!(if *hears { (least..=12).contains(&seen.beeps.len()) } else { seen.beeps.is_empty() }, "{name}: {} pip", seen.beeps.len());
                    // The noise is different every time. Sometimes nothing in it looks like the start of a picture, and
                    // then ten seconds of the film are read before it can be said that the key is wrong: 4.45 s measured.
                    assert!(failed != (*sees || *hears) && (*sees || *hears || seen.length < Duration::from_secs(6)), "{name} {:?}", seen.length);
                });
            }
        });
    }
}

/// In the middle of the film the key is replaced by one that is missing, or that has the wrong content,
/// and then back. The error is said, the other track plays all the time, and the error is gone
/// afterward.
#[test]
fn byte_till_okand_nyckel_och_tillbaka() {
    fair(byte_till_okand_nyckel_och_tillbaka_en_gang);
}

fn byte_till_okand_nyckel_och_tillbaka_en_gang() {
    let (right, _, half) = keys();
    let (vp9, av1, h264) = (open_starts(&filmed("byte-vp9", &VP9, &AAC)), filmed("byte-av1", &AV1, &AAC), filmed("byte-h264", &X264, &AAC));
    let silent = filmed("byte-tyst", &X264, &["-an"]);
    let picture = |data: &[u8]| turn(data, 1, 3..8, OTHER);
    // The header gives the new name instead of the segments.
    let hls = |tracks: &[usize]| -> Files {
        let (head, parts) = pieces(&h264);
        let other = tracks.iter().fold(h264.clone(), |d, &n| rename(&d, n, OTHER));
        let mut text = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT=\"com.x\",URI=\"skd://x\"\n".to_string();
        for (n, (at, size)) in parts.iter().enumerate() {
            let name = if (3..8).contains(&n) { "/g" } else { "/f" };
            if matches!(n, 0 | 3 | 8) {
                text += &format!("#EXT-X-MAP:URI=\"{name}\",BYTERANGE=\"{head}@0\"\n");
            }
            text += &format!("#EXTINF:1,\n#EXT-X-BYTERANGE:{size}@{at}\n{name}\n");
        }
        [("/m".into(), (text + "#EXT-X-ENDLIST\n").into_bytes()), ("/f".into(), h264.clone()), ("/g".into(), other)].into()
    };
    let file = |data: Vec<u8>| -> Files { [("/m".into(), data)].into() };
    type Case<'a> = (&'a str, Files, &'a str, (usize, usize), &'a str);
    let films: [Case; 12] = [
        ("bilden saknas", file(picture(&h264)), &right, (7, 12), PICTURE_GONE),
        ("bilden är brus", file(picture(&h264)), &half, (7, 12), PICTURE_WRONG),
        ("bilden är brus, vp9", file(picture(&vp9)), &half, (7, 12), PICTURE_WRONG),
        ("bilden är brus, av1", file(picture(&av1)), &half, (7, 12), PICTURE_WRONG),
        ("bilden saknas, inget ljud", file(picture(&silent)), &right, (7, 0), PICTURE_GONE),
        ("ljudet saknas", file(turn(&h264, 2, 3..8, OTHER)), &right, (12, 7), SOUND_GONE),
        ("ljudet är brus", file(turn(&h264, 2, 3..8, OTHER)), &half, (12, 7), SOUND_WRONG),
        ("båda saknas", file(turn(&picture(&h264), 2, 3..8, OTHER)), &right, (7, 7), PICTURE_GONE),
        ("hls, bilden saknas", hls(&[0]), &right, (7, 12), PICTURE_GONE),
        ("hls, bilden är brus", hls(&[0]), &half, (7, 12), PICTURE_WRONG),
        ("hls, ljudet saknas", hls(&[1]), &right, (12, 7), SOUND_GONE),
        ("hls, båda saknas", hls(&[0, 1]), &right, (7, 7), PICTURE_GONE),
    ];
    for some in films.chunks(4) {
        std::thread::scope(|scope| {
            for (name, files, keys, (flashes, beeps), wanted) in some {
                scope.spawn(move || {
                    let copy = files.clone();
                    let server = Server::single(move |r, s| give(&copy, r, s));
                    let input = if files.len() == 1 { whole(&files["/m"]) } else { net(&server.url("/m")) };
                    let (seen, told, failed) = told(input, keys);
                    println!("{name}: {told:?} {:?} blink {} pip {} slut efter {:?}", seen.stats, seen.flashes.len(), seen.beeps.len(), seen.length);
                    let [begins, .., ends] = &told[..] else { panic!("{name}: {told:?}") };
                    assert!((2.0..5.5).contains(&begins.0.as_secs_f64()) && told.iter().any(|t| t.1.as_deref() == Some(wanted) && t.2 == Some(Cause::Key)), "{name}");
                    assert!((7.5..9.5).contains(&ends.0.as_secs_f64()) && ends.1.is_none() && ends.2.is_none(), "{name}");
                    // Noise in AV1 and VP9 can look like a flash, or hide one.
                    let near = if name.contains('9') || name.contains("av1") { 1 } else { 0 };
                    assert!(seen.flashes.len().abs_diff(*flashes) <= near && seen.beeps.len() == *beeps, "{name}");
                    assert!(!failed && seen.stats.stalls == 0 && (11.5..13.5).contains(&seen.length.as_secs_f64()), "{name}");
                });
            }
        });
    }
}

/// Encrypts the packets in TS that `locked` points out, like a channel for those with a card in the
/// receiver. It gets the place of the packet, from 0 to 1, and whether it is the picture.
fn scramble(data: &[u8], locked: impl Fn(f64, bool) -> bool) -> Vec<u8> {
    let (mut data, all) = (data.to_vec(), data.len() as f64);
    for (n, packet) in data.chunks_mut(188).enumerate() {
        let pid = u16::from_be_bytes([packet[1] & 31, packet[2]]);
        if (256..258).contains(&pid) && packet[3] & 0x10 != 0 && locked((n * 188) as f64 / all, pid == 256) {
            packet[3] |= 0x80;
            let from = if packet[3] & 0x20 != 0 { 5 + usize::from(packet[4]) } else { 4 };
            packet[from..].iter_mut().for_each(|b| *b ^= 0x5a);
        }
    }
    data
}

#[test]
fn last_kanal_i_ts_sager_att_nyckeln_saknas() {
    const LONG: f64 = 16.0;
    const WHY: &str = "the broadcast is encrypted and the key is missing";
    let clear = film(LONG as u32, &[]);
    std::thread::scope(|scope| {
        for (name, data) in [
            ("allt", scramble(&clear, |_, _| true)),
            ("bara bilden", scramble(&clear, |_, picture| picture)),
            ("de första sekunderna", scramble(&clear, |at, _| at < 2.0 / LONG)),
            ("efter ett tag", scramble(&clear, |at, _| (4.0 / LONG..12.0 / LONG).contains(&at))),
        ] {
            scope.spawn(move || {
                let begun = Instant::now();
                let server = Server::single(move |_, s| super::nat::channel(s, &data, begun, 1.0, LONG));
                let mut told = None;
                let seen = super::watch_until(net(&server.url("/1.ts")), 1.0, Duration::from_secs(15), |player, time| {
                    if told.is_none() && player.cause() == Some(Cause::Key) {
                        told = Some((time, player.error()));
                    }
                });
                println!("{name}: {told:?} {:?} pip: {} {:?}", seen.length, seen.beeps.len(), seen.stats);
                if name == "allt" {
                    let (time, error) = told.expect("inget fel sades");
                    assert!((4.5..7.0).contains(&time.as_secs_f64()) && error.as_deref() == Some(WHY), "{time:?} {error:?}");
                    assert!(seen.length < Duration::from_secs(8) && seen.stats.shown == 0, "{:?}", seen.length);
                    assert_eq!(server.connections(), 1);
                } else {
                    assert_eq!(told, None, "{name}");
                    assert!(seen.beeps.len() >= 4, "{name}: {}", seen.beeps.len());
                }
                alone(&server);
            });
        }
        // A file is read all at once, and then no one has to wait.
        scope.spawn(|| {
            let seen = watch(whole(&scramble(&clear, |_, _| true)), 1.0, |_, _| {});
            assert_eq!(seen.error.as_deref(), Some(WHY));
            assert!(seen.length < Duration::from_secs(2), "{:?}", seen.length);
        });
    });
}
