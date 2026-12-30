//! ClearKey from a license server with the whole player: film, live stream, seeking back and recording.
//! And the notice when the stream is encrypted with something else.
use super::cenc::{BITS, KEY, KID, OTHER, PLAYREADY, WIDEVINE, bytes, lock, pieces, pssh, repair, turn, within_head};
use super::common::{Temp, fair};
use super::nat::{alone, net, server::{Request, Server, file, respond}};
use super::{Keys, film, watch_locked};
use dopeplayer::net::{Cause, Feed, Options};
use dopeplayer::player::Source;
use dopeplayer::protect::{Outcome, System};
use dopeplayer::record::{self, Goal, Phase};
use std::io::{Cursor, Read};
use std::net::TcpStream;
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

const LONG: usize = 40;
/// From here on the picture has another key.
const TURN: usize = 16;

/// One flash and one beep per second, in encrypted fragments of one second. The picture changes key.
static CHANNEL: LazyLock<Arc<Vec<u8>>> = LazyLock::new(|| {
    let clear = film(LONG as u32, &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-sc_threshold", "0", "-bf", "0", "-c:a", "aac", "-movflags", BITS.split_once(' ').unwrap().1, "-f", "mp4"]);
    let locked = repair(&lock(&Temp::with("takt-licens.mp4", &clear), "takt-licens-last.mp4", BITS).read());
    Arc::new(turn(&locked, 1, TURN..LONG, OTHER))
});

fn name(id: &str) -> String {
    const SIGNS: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let number = bytes(id).iter().fold(0u128, |n, b| n << 8 | u128::from(*b));
    (0..22).map(|n| char::from(SIGNS[if n < 21 { number >> (122 - 6 * n) } else { number << 4 } as usize & 63])).collect()
}

/// The question that came after the header.
fn asked_for(r: &Request, s: &mut TcpStream) -> String {
    let size = r.head.lines().find_map(|l| l.strip_prefix("Content-Length: ")).unwrap().parse().unwrap();
    let mut asked = vec![0; size];
    s.read_exact(&mut asked).unwrap();
    String::from_utf8(asked).unwrap()
}

/// Gives only the key that is asked for.
fn license(r: &Request, s: &mut TcpStream) -> bool {
    let asked = asked_for(r, s);
    let keys: Vec<_> = [KID, OTHER].into_iter().map(name).filter(|n| asked.contains(n)).map(|n| format!("{{\"kty\":\"oct\",\"kid\":\"{n}\",\"k\":\"{}\"}}", name(KEY))).collect();
    respond(s, "200 OK", "", format!("{{\"keys\":[{}]}}", keys.join(",")).as_bytes())
}

/// The same film as a live stream in DASH and HLS since `begun`, and as a file.
fn serve(begun: Instant) -> Server {
    serve_with(begun, CHANNEL.clone())
}

fn serve_with(begun: Instant, data: Arc<Vec<u8>>) -> Server {
    let (head, parts) = pieces(&data);
    Server::single(move |r, s| {
        let now = (begun.elapsed().as_secs() as usize).min(LONG);
        match &r.path[..] {
            "/licens" => license(r, s),
            "/nekar" => {
                asked_for(r, s);
                respond(s, "403 Forbidden", "", b"")
            }
            "/fil" => file(r, s, &data),
            "/mpd" => {
                let start = std::time::SystemTime::now().duration_since(std::time::SystemTime::UNIX_EPOCH).unwrap() - begun.elapsed();
                let text = format!("<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\" type=\"dynamic\" availabilityStartTime=\"{}\" timeShiftBufferDepth=\"PT8S\" minimumUpdatePeriod=\"PT30S\"><Period id=\"0\" start=\"PT0S\">\
                    <AdaptationSet mimeType=\"video/mp4\"><ContentProtection schemeIdUri=\"urn:uuid:{}\"/>\
                    <SegmentTemplate duration=\"1\" startNumber=\"0\" media=\"/$Number$\" initialization=\"/i\"/><Representation id=\"0\" bandwidth=\"1000\"/></AdaptationSet></Period></MPD>",
                    super::dash::stamp(start.as_secs_f64()), "edef8ba9-79d6-4ace-a3c8-27dcd51d21ed");
                respond(s, "200 OK", "", text.as_bytes())
            }
            "/m3u8" => {
                let from = now.saturating_sub(8);
                let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{from}\n#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT=\"org.w3.clearkey\",URI=\"x\"\n#EXT-X-MAP:URI=\"/i\"\n");
                (from..now).for_each(|n| text += &format!("#EXTINF:1,\n/{n}\n"));
                respond(s, "200 OK", "", (text + if now == LONG { "#EXT-X-ENDLIST\n" } else { "" }).as_bytes())
            }
            "/i" => respond(s, "200 OK", "", &data[..head]),
            path => match path[1..].parse::<usize>().ok().and_then(|n| parts.get(n).filter(|_| n < now)) {
                Some(&(at, size)) => respond(s, "200 OK", "", &data[at..at + size]),
                None => respond(s, "404 Not Found", "", b""),
            },
        }
    })
}

fn asked(server: &Server) -> usize {
    server.requests().iter().filter(|r| r.path == "/licens").count()
}

fn line(server: &Server) -> Keys {
    Keys::parse(&server.url("/licens")).unwrap()
}

/// The key is changed midway, and that must be neither seen nor heard.
#[test]
fn licens_i_film_och_sandning() {
    fair(licens_i_film_och_sandning_en_gang);
}

fn licens_i_film_och_sandning_en_gang() {
    let _ = &*CHANNEL;
    std::thread::scope(|scope| {
        for path in ["/fil", "/mpd", "/m3u8"] {
            scope.spawn(move || {
                let server = serve(Instant::now() - Duration::from_secs(TURN as u64 - 4));
                let mut outcome = None;
                let seen = watch_locked(net(&server.url(path)), line(&server), 1.0, Duration::from_secs(if path == "/fil" { 20 } else { 12 }), |player, _| outcome = player.info().license);
                println!("{path}: {:?} blink {} pip {} frågor om nycklar {} {outcome:?}", seen.stats, seen.flashes.len(), seen.beeps.len(), asked(&server));
                assert_eq!((seen.error.as_deref(), outcome, seen.stats.damaged, seen.stats.stalls), (None, Some(Outcome::Granted), 0, 0), "{path}");
                assert!(seen.flashes.len() >= 9 && seen.beeps.len() >= 9, "{path}");
                assert_eq!(asked(&server), 2, "{path}");
                alone(&server);
            });
        }
    });
}

/// The whole film is read before the license has come. The beginning must still be included.
#[test]
fn kort_film_med_sen_licens_borjar_fran_borjan() {
    fair(kort_film_med_sen_licens_borjar_fran_borjan_en_gang);
}

fn kort_film_med_sen_licens_borjar_fran_borjan_en_gang() {
    let clear = film(4, &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-sc_threshold", "0", "-bf", "0", "-c:a", "aac", "-movflags", BITS.split_once(' ').unwrap().1, "-f", "mp4"]);
    let data = Arc::new(repair(&lock(&Temp::with("takt-licens-kort.mp4", &clear), "takt-licens-kort-last.mp4", BITS).read()));
    std::thread::scope(|scope| {
        for (path, late) in [("/fil", 0), ("/fil", 700), ("/hel", 0), ("/hel", 700)] {
            let data = data.clone();
            scope.spawn(move || {
                let server = Server::single(move |r, s| match &r.path[..] {
                    "/licens" => {
                        std::thread::sleep(Duration::from_millis(late));
                        license(r, s)
                    }
                    "/fil" => file(r, s, &data),
                    // Without ranges, so that everything must be read from the start.
                    _ => respond(s, "200 OK", "", &data),
                });
                let seen = watch_locked(net(&server.url(path)), line(&server), 1.0, Duration::MAX, |_, _| {});
                println!("{path} {late} ms: {:?} blink {} pip {} {:?}", seen.stats, seen.flashes.len(), seen.beeps.len(), seen.error);
                assert_eq!((seen.error.as_deref(), seen.flashes.len(), seen.beeps.len(), seen.stats.shown, seen.stats.dropped), (None, 4, 4, 100, 0), "{path} {late}");
            });
        }
    });
}

/// The live stream is saved, and whoever seeks back past the change does not need to ask again.
#[test]
fn licens_nar_man_spolar_tillbaka() {
    fair(licens_nar_man_spolar_tillbaka_en_gang);
}

fn licens_nar_man_spolar_tillbaka_en_gang() {
    let _ = &*CHANNEL;
    std::thread::scope(|scope| {
        for path in ["/mpd", "/m3u8"] {
            scope.spawn(move || {
                let server = serve(Instant::now() - Duration::from_secs(TURN as u64 - 3));
                let input = Source::Net(Box::new(Feed::new(&server.url(path), Options { timeshift: 64 << 20, ..Options::default() }).unwrap()));
                let mut back = None;
                let seen = watch_locked(input, line(&server), 1.0, Duration::from_secs(15), |player, time| {
                    if back.is_none() && time > Duration::from_secs(9) {
                        let (now, (from, _)) = (player.position().unwrap(), player.window().unwrap());
                        assert!(player.seek(from + 0.5));
                        back = Some(now - from);
                    }
                });
                println!("{path}: {:?} blink {} pip {} bakåt {back:?} frågor om nycklar {}", seen.stats, seen.flashes.len(), seen.beeps.len(), asked(&server));
                assert!(back.unwrap() > 6.0, "{path}");
                assert!(seen.error.is_none() && seen.stats.damaged == 0 && seen.flashes.len() >= 11 && seen.beeps.len() >= 11, "{path} {:?}", seen.error);
                assert_eq!(asked(&server), 2, "{path}");
                alone(&server);
            });
        }
    });
}

/// The server refuses, and the picture needs a key all the time: a new one for each second. The sound
/// plays on when it is clear, and the server gets only a few questions.
#[test]
fn nekad_licens_fragas_inte_i_ett() {
    let name = |n: usize| format!("{:032x}", 0xabc0 + n);
    let turned = Arc::new((0..LONG).fold(CHANNEL.to_vec(), |film, n| turn(&film, 1, n..n + 1, &name(n))));
    std::thread::scope(|scope| {
        for path in ["/fil", "/mpd", "/m3u8"] {
            for (data, open) in [(turned.clone(), true), (CHANNEL.clone(), false)] {
                scope.spawn(move || {
                    let server = serve_with(Instant::now() - Duration::from_secs(12), data);
                    let line = if open { format!(r#"{{"org.w3.clearkey":{{"license":{{"server_url":"{}","keyids":{{"{KID}":"{KEY}"}}}}}}}}"#, server.url("/nekar")) } else { server.url("/nekar") };
                    let seen = watch_locked(net(&server.url(path)), Keys::parse(&line).unwrap(), 1.0, Duration::from_secs(12), |_, _| {});
                    let asked = server.requests().iter().filter(|r| r.path == "/nekar").count();
                    println!("{path} {open}: {asked} frågor på {:?}, pip {}, {:?}, {} hämtningar", seen.length, seen.beeps.len(), seen.error, server.requests().len());
                    assert!((1..=6).contains(&asked), "{path} {open} {asked}");
                    assert!(open || seen.error.as_deref() == Some("the picture is encrypted and the license server refused (403)"), "{path} {:?}", seen.error);
                    assert!(!open || seen.beeps.len() >= 8, "{path} {}", seen.beeps.len());
                    alone(&server);
                });
            }
        }
    });
}

#[test]
fn licens_nar_man_spelar_in() {
    let _ = &*CHANNEL;
    std::thread::scope(|scope| {
        for path in ["/fil", "/m3u8", "/mpd"] {
            scope.spawn(move || {
                // The list in HLS ends, and the others are stopped.
                let server = serve(Instant::now() - Duration::from_secs(if path == "/m3u8" { LONG as u64 - 6 } else { TURN as u64 - 4 }));
                let out = Temp::unique(".mkv");
                let recording = record::start_as(vec![net(&server.url(path))], Goal::File(out.0.clone()), line(&server), record::Options::default()).unwrap();
                let begun = Instant::now();
                while !recording.is_over() && begun.elapsed() < Duration::from_secs(10) {
                    std::thread::sleep(Duration::from_millis(20));
                }
                let status = recording.finish();
                assert!(status.error.is_none() && matches!(status.phase, Phase::Done), "{path}: {status:?}");
                assert_eq!(asked(&server), 2, "{path}");
                alone(&server);
                let seen = super::watch_until(Source::File(Box::new(Cursor::new(out.read()))), 1.0, Duration::from_secs(9), |_, _| {});
                println!("{path}: {:?} blink {} pip {}", seen.stats, seen.flashes.len(), seen.beeps.len());
                assert!(seen.error.is_none() && seen.stats.damaged == 0 && seen.flashes.len() >= 8 && seen.beeps.len() >= 8, "{path}");
            });
        }
    });
}

/// Encrypted with something we cannot handle: it must be said at once, which one it is, and a license
/// line for that system must not be sent anywhere.
#[test]
fn last_med_widevine_sager_det() {
    let clear = CHANNEL.clone();
    let boxes = [pssh(WIDEVINE), pssh(PLAYREADY)].concat();
    let locked = within_head(&clear, &boxes);
    let both = "the picture is locked with Widevine and PlayReady, which is not supported here";
    let list = |data: &[u8], key: &str| {
        let (head, parts) = pieces(data);
        let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{key}\n#EXT-X-MAP:URI=\"/fil\",BYTERANGE=\"{head}@0\"\n");
        parts.iter().for_each(|(at, size)| text += &format!("#EXTINF:1,\n#EXT-X-BYTERANGE:{size}@{at}\n/fil\n"));
        text + "#EXT-X-ENDLIST\n"
    };
    let wide = "#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT=\"urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed\",URI=\"data:text/plain;base64,AAAA\"";
    let fair = "#EXT-X-KEY:METHOD=SAMPLE-AES,KEYFORMAT=\"com.apple.streamingkeydelivery\",URI=\"skd://x\"";
    let cases = [
        ("mp4", String::new(), both),
        ("hls", list(&locked, wide), both),
        ("hls, FairPlay", list(&clear, fair), "the picture is locked with FairPlay, which is not supported here"),
    ];
    for (name, text, wanted) in cases {
        let data = if name.contains("Fair") { clear.to_vec() } else { locked.clone() };
        let server = Server::single(move |r, s| match &r.path[..] {
            "/fil" => file(r, s, &data),
            "/licens" => panic!("ingen ska fråga"),
            _ => respond(s, "200 OK", "", text.as_bytes()),
        });
        let (mut cause, mut info, mut link) = (None, None, None);
        let path = if name == "mp4" { "/fil" } else { "/m" };
        let seen = watch_locked(net(&server.url(path)), Keys::default(), 1.0, Duration::from_secs(8), |player, _| {
            cause = player.cause().or(cause);
            info = Some(player.info());
            link = player.fairplay_link();
        });
        let info = info.unwrap();
        assert_eq!((link.as_deref(), info.license), (Some("skd://x").filter(|_| name.contains("Fair")), None), "{name}");
        let systems = info.systems;
        println!("{name}: {:?} {cause:?} {systems} efter {:?}", seen.error, seen.length);
        assert_eq!((seen.error.as_deref(), cause), (Some(wanted), Some(Cause::Key)), "{name}");
        assert!(systems.has(if name.contains("Fair") { System::FairPlay } else { System::Widevine }) && !systems.has(System::ClearKey), "{name}");
        assert!(seen.length < Duration::from_secs(1), "{name} {:?}", seen.length);
        alone(&server);
    }
}
