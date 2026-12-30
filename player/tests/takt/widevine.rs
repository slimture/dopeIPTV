//! Widevine through the system with the whole player, against a pretend Android (`common/drm.rs`) and a
//! pretend license server. The encrypted content is decoded there by our own software, with the key
//! from the license.
use super::cenc::{BITS, KEY, KID, OTHER, bytes, convert, lock, pieces, repair, turn, within_head};
use super::common::{Temp, fair};
use super::drm::{CERTIFICATE, NOT_ALLOWED, QUESTION, Setup, USABLE, World, license, maker};
use super::nat::{alone, server::{Request, Server, file, respond}};
use super::{Keys, Listening, Seen, Times, check, film, listening};
use dopeplayer::net::{Cause, Feed, Options};
use dopeplayer::player::{Player, Poll, Source};
use dopeplayer::protect::widevine::{Stage, drm::SYSTEM};
use dopeplayer::protect::{Id, License, Licensing, Outcome, Protection, System};
use std::io::Read;
use std::net::TcpStream;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

const LONG: usize = 12;
const WINDOW: usize = 0x7000;
/// From here on the picture has another key.
const TURN: usize = 5;
const NEVER: Duration = Duration::from_secs(38);

/// One flash and one beep per second, in fragments of one second, clear and encrypted.
static CLEAR: LazyLock<Vec<u8>> = LazyLock::new(|| {
    film(LONG as u32, &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-sc_threshold", "0", "-bf", "2", "-c:a", "aac", "-movflags", BITS.split_once(' ').unwrap().1, "-f", "mp4"])
});
static LOCKED: LazyLock<Vec<u8>> = LazyLock::new(|| repair(&lock(&Temp::with("takt-widevine.mp4", &CLEAR), "takt-widevine-last.mp4", BITS).read()));

/// What the stream says to the system: which keys the license is to have.
fn wide(ids: &[&str]) -> Vec<u8> {
    let data: Vec<u8> = ids.iter().flat_map(|id| [&[0x12, 16][..], &bytes(id)].concat()).collect();
    Protection::from_data(System::Widevine, SYSTEM, &data).pssh
}

fn with(data: &[u8], ids: &[&str]) -> Vec<u8> {
    within_head(data, &wide(ids))
}

/// What the server got, and the answer it gives.
struct Desk {
    questions: Mutex<Vec<(String, Vec<u8>)>>,
    keys: Vec<(Id, Id, u8)>,
}

impl Desk {
    fn new(keys: &[(&str, u8)]) -> Arc<Self> {
        Arc::new(Self { questions: Mutex::default(), keys: keys.iter().map(|k| (bytes(k.0), bytes(KEY), k.1)).collect() })
    }

    fn both() -> Arc<Self> {
        Self::new(&[(KID, USABLE), (OTHER, USABLE)])
    }

    fn count(&self) -> usize {
        self.questions.lock().unwrap().len()
    }

    fn asked(&self, r: &Request, s: &mut TcpStream) -> Vec<u8> {
        let size = r.head.lines().find_map(|l| l.strip_prefix("Content-Length: ")).unwrap().parse().unwrap();
        let mut body = vec![0; size];
        s.read_exact(&mut body).unwrap();
        self.questions.lock().unwrap().push((r.head.clone(), body.clone()));
        body
    }

    /// Gives the keys that the question names and the server has.
    fn answer(&self, r: &Request, s: &mut TcpStream) -> bool {
        let body = self.asked(r, s);
        assert!(body.starts_with(QUESTION));
        let keys: Vec<_> = self.keys.iter().filter(|k| body.windows(16).any(|w| w == k.0)).copied().collect();
        respond(s, "200 OK", "", &license(&body, &keys))
    }
}

/// The file at `/fil` and the license at `/licens`.
fn serve(data: Vec<u8>, desk: &Arc<Desk>) -> Server {
    let desk = desk.clone();
    Server::single(move |r, s| match &r.path[..] {
        "/fil" => file(r, s, &data),
        path if path.starts_with("/licens") => desk.answer(r, s),
        _ => respond(s, "404 Not Found", "", b""),
    })
}

struct Set {
    keys: Keys,
    stage: Stage,
    options: Options,
}

fn set(world: &Arc<World>, line: &str) -> Set {
    let line = (!line.is_empty()).then(|| License::parse(Some(System::Widevine), line).unwrap());
    let stage = Stage::default();
    assert!(stage.give(WINDOW));
    Set { keys: Keys::default().with_widevine(line, Some(maker(world))), stage, options: Options::default() }
}

fn player(set: &Set, address: &str, beeps: &Times) -> Player {
    let heard = beeps.clone();
    let player = Player::new(Box::new(move || Box::new(listening(1.0, heard)) as Box<Listening>));
    player.set_keys(set.keys.clone());
    player.set_stage(set.stage.clone());
    player.change(Source::Net(Box::new(Feed::new(address, set.options.clone()).unwrap())));
    player
}

/// Plays to the end, and checks what ended up in the window.
fn watch(world: &Arc<World>, set: &Set, address: &str, stop: Duration, mut each: impl FnMut(&Player, Duration)) -> Seen {
    let beeps = Times::default();
    let player = player(set, address, &beeps);
    let start = Instant::now();
    let mut pts = Vec::new();
    while start.elapsed() < stop {
        assert!(start.elapsed() < Duration::from_secs(40), "spelaren fastnade: {:?}", player.stats());
        each(&player, start.elapsed());
        match player.poll(Instant::now()) {
            Poll::Show(picture) => {
                assert!(picture.is_sealed() == player.is_sealed());
                pts.extend(picture.pts);
            }
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(5))),
            Poll::Ended => break,
        }
    }
    let (length, stats, error) = (start.elapsed(), player.stats(), player.error());
    drop(player);
    let shown = world.shown.lock().unwrap();
    let flashes = shown.iter().enumerate().filter(|(n, s)| s.bright && (*n == 0 || !shown[n - 1].bright)).map(|s| s.1.at).collect();
    let beeps = beeps.lock().unwrap().clone();
    Seen { flashes, beeps, stats, error, length, pts, shown: shown.iter().map(|s| s.at).collect() }
}

fn drain(world: Arc<World>, name: &str, set: Set) {
    drop(set);
    world.check(name);
}

/// Picture and sound in sync, with all encryption schemes the system can handle. The license is fetched
/// once on the stream's only connection, and the question is the system's own.
#[test]
fn widevine_film() {
    fair(widevine_film_en_gang);
}

fn widevine_film_en_gang() {
    let cbcs = |fixed| convert(&LOCKED, b"cbcs", fixed);
    // The picture encrypted and the sound clear, like many broadcasts.
    let picture = {
        let clear = film(LONG as u32, &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-sc_threshold", "0", "-an", "-movflags", BITS.split_once(' ').unwrap().1, "-f", "mp4"]);
        repair(&lock(&Temp::with("takt-widevine-b.mp4", &clear), "takt-widevine-b-last.mp4", BITS).read())
    };
    let l1 = Setup { level: "L1", ..Setup::default() };
    let old = Setup { old: true, ..Setup::default() };
    let few = Setup { float: true, buffers: 5, ..Setup::default() };
    let cases = [
        ("cenc", LOCKED.clone(), Setup::default(), true),
        ("cbcs, L1", cbcs(true), l1, true),
        ("cbcs med egna början, Android 8", cbcs(false), old, true),
        ("cenc, flyttal och få buffertar", LOCKED.clone(), few, true),
        ("bara bild", picture, Setup::default(), false),
    ];
    std::thread::scope(|scope| {
        for (name, data, setup, sound) in cases {
            scope.spawn(move || {
                let (world, desk) = (World::new(setup), Desk::both());
                let pssh = wide(&[KID]);
                let server = serve(within_head(&data, &pssh), &desk);
                let set = set(&world, &format!("{}|X-Rad=ja&User-Agent=Prov", server.url("/licens")));
                let (mut outcome, mut level) = (None, String::new());
                let seen = watch(&world, &set, &server.url("/fil"), NEVER, |player, _| {
                    let info = player.info();
                    outcome = info.license.or(outcome);
                    if !info.level.is_empty() {
                        level.clone_from(&info.level);
                    }
                });
                println!("{name}: {:?} lås {:?} avkodare {:?}", seen.stats, world.locks.lock().unwrap(), world.started.lock().unwrap());
                if sound {
                    check(name, &seen, LONG, 25.0);
                    assert_eq!(seen.beeps.len(), LONG, "{name}");
                } else {
                    assert_eq!((seen.error.as_deref(), seen.flashes.len()), (None, LONG), "{name}");
                }
                assert_eq!((seen.stats.damaged, seen.stats.stalls, outcome), (0, 0, Some(Outcome::Granted)), "{name}");
                assert_eq!(level, world.setup.level, "{name}");
                assert!(seen.stats.dropped < 5 && world.shown.lock().unwrap().len() + seen.stats.dropped as usize >= 25 * LONG, "{name}: {}", world.shown.lock().unwrap().len());
                assert!(world.shown.lock().unwrap().iter().all(|s| s.window == WINDOW), "{name}");
                let locks = world.locks.lock().unwrap().clone();
                assert!(if name.starts_with("cbcs") { locks[&(true, (1, 9))] >= 25 * LONG } else { locks[&(false, (0, 0))] >= 25 * LONG }, "{name} {locks:?}");
                let codecs = world.started.lock().unwrap().iter().filter(|s| s.0.contains("video")).cloned().collect::<Vec<_>>();
                assert_eq!(codecs, [(if name.ends_with("L1") { "video/avc.secure" } else { "video/avc" }.to_owned(), WINDOW)], "{name}");
                let questions = desk.questions.lock().unwrap();
                let [(head, body)] = &questions[..] else { panic!("{name}: {} frågor", questions.len()) };
                assert!(body.ends_with(&pssh) && head.starts_with("POST /licens "), "{name}");
                for part in ["\r\nX-Rad: ja\r\n", "\r\nUser-Agent: Prov\r\n", "\r\nContent-Type: application/octet-stream\r\n"] {
                    assert!(head.contains(part), "{name}: {part}");
                }
                assert!(server.requests().iter().filter(|r| r.path == "/fil").all(|r| !r.head.contains("X-Rad")), "{name}");
                alone(&server);
                drain(world.clone(), name, set);
            });
        }
    });
}

/// The same film in HLS and DASH. The address is only in the stream, and the headers of the line must
/// not go there.
#[test]
fn widevine_i_listor() {
    fair(widevine_i_listor_en_gang);
}

fn widevine_i_listor_en_gang() {
    let data = with(&LOCKED, &[KID]);
    std::thread::scope(|scope| {
        for (name, own) in [("hls", true), ("dash", false), ("dash med rad", true)] {
            let data = data.clone();
            scope.spawn(move || {
                let (world, desk) = (World::new(Setup::default()), Desk::both());
                let theirs = desk.clone();
                let server = Server::single(move |r, s| {
                    let (head, parts) = pieces(&data);
                    match &r.path[..] {
                        "/fil" => file(r, s, &data),
                        "/m3u8" => {
                            let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT=\"urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed\",URI=\"x\"\n#EXT-X-MAP:URI=\"/fil\",BYTERANGE=\"{head}@0\"\n");
                            parts.iter().for_each(|(at, size)| text += &format!("#EXTINF:1,\n#EXT-X-BYTERANGE:{size}@{at}\n/fil\n"));
                            respond(s, "200 OK", "", (text + "#EXT-X-ENDLIST\n").as_bytes())
                        }
                        "/mpd" => {
                            let host = r.head.lines().find_map(|l| l.strip_prefix("Host: ")).unwrap();
                            let mut text = format!("<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\" type=\"static\" mediaPresentationDuration=\"PT{LONG}S\"><Period><AdaptationSet mimeType=\"video/mp4\">\
                                <ContentProtection schemeIdUri=\"urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed\"><dashif:Laurl xmlns:dashif=\"https://dashif.org/CPS\">http://{host}/licens-i-mpd</dashif:Laurl></ContentProtection>\
                                <Representation id=\"0\" bandwidth=\"1000\"><BaseURL>/fil</BaseURL><SegmentList duration=\"1\"><Initialization range=\"0-{}\"/>", head - 1);
                            parts.iter().for_each(|(at, size)| text += &format!("<SegmentURL mediaRange=\"{at}-{}\"/>", at + size - 1));
                            respond(s, "200 OK", "", (text + "</SegmentList></Representation></AdaptationSet></Period></MPD>").as_bytes())
                        }
                        path if path.starts_with("/licens") => theirs.answer(r, s),
                        _ => respond(s, "404 Not Found", "", b""),
                    }
                });
                let line = if own { format!("{}|X-Rad=ja", server.url("/licens-i-rad")) } else { String::new() };
                let set = set(&world, &line);
                let seen = watch(&world, &set, &server.url(if name == "hls" { "/m3u8" } else { "/mpd" }), NEVER, |_, _| {});
                check(name, &seen, LONG, 25.0);
                assert_eq!((seen.stats.damaged, seen.stats.stalls, seen.beeps.len()), (0, 0, LONG), "{name}");
                let questions = desk.questions.lock().unwrap();
                let [(head, _)] = &questions[..] else { panic!("{name}: {} frågor", questions.len()) };
                assert_eq!((head.contains("X-Rad"), head.starts_with("POST /licens-i-rad ")), (own, own), "{name}");
                assert!(own || head.starts_with("POST /licens-i-mpd "), "{name}");
                alone(&server);
                drain(world.clone(), name, set);
            });
        }
    });
}

/// The key is changed midway: in the same license, or in one of its own. Then a new session and a new
/// decoder are needed, and the change must not be visible.
#[test]
fn widevine_byter_nyckel() {
    fair(widevine_byter_nyckel_en_gang);
}

fn widevine_byter_nyckel_en_gang() {
    let turned = turn(&LOCKED, 1, TURN..LONG, OTHER);
    let one = with(&turned, &[KID, OTHER]);
    let two = with(&with(&turned, &[KID]), &[OTHER]);
    std::thread::scope(|scope| {
        for (name, data, licenses) in [("en licens", one, 1), ("två licenser", two, 2)] {
            scope.spawn(move || {
                let (world, desk) = (World::new(Setup::default()), Desk::both());
                let server = serve(data, &desk);
                let set = set(&world, &server.url("/licens"));
                let seen = watch(&world, &set, &server.url("/fil"), NEVER, |_, _| {});
                check(name, &seen, LONG, 25.0);
                assert_eq!((seen.stats.damaged, seen.stats.stalls, seen.beeps.len(), desk.count()), (0, 0, LONG, licenses), "{name}");
                assert_eq!(world.started.lock().unwrap().iter().filter(|s| s.0.contains("video")).count(), licenses, "{name}");
                assert!(seen.stats.dropped < 5, "{name}: {:?}", seen.stats);
                alone(&server);
                drain(world.clone(), name, set);
            });
        }
    });
}

/// The device needs a certificate first. It is fetched from the system's address, without anything that
/// belongs to the provider.
#[test]
fn widevine_behover_certifikat() {
    let desk = Desk::both();
    let (theirs, data) = (desk.clone(), with(&LOCKED, &[KID]));
    let server = Server::single(move |r, s| match &r.path[..] {
        "/fil" => file(r, s, &data),
        "/licens" => theirs.answer(r, s),
        "/cert?a=b&signedRequest=BEGARA" if r.head.starts_with("POST ") => respond(s, "200 OK", "", CERTIFICATE),
        _ => respond(s, "404 Not Found", "", b""),
    });
    let world = World::new(Setup { certificate: server.url("/cert?a=b"), busy: 1, ..Setup::default() });
    let mut set = set(&world, &format!("{}|X-Rad=ja", server.url("/licens")));
    set.options.headers.push(("X-Hemlig".into(), "ja".into()));
    set.options.user_agent = "Leverantorens".into();
    let seen = watch(&world, &set, &server.url("/fil"), Duration::from_secs(5), |_, _| {});
    assert!(seen.error.is_none() && seen.flashes.len() >= 3 && seen.beeps.len() >= 3, "{:?} {}", seen.error, seen.flashes.len());
    let requests = server.requests();
    let found: Vec<_> = requests.iter().filter(|r| r.path.starts_with("/cert")).collect();
    assert_eq!((found.len(), desk.count()), (1, 1));
    for secret in ["X-Rad", "X-Hemlig", "Leverantorens"] {
        assert!(!found[0].head.contains(secret), "{secret}");
    }
    assert!(requests.iter().filter(|r| r.path == "/fil").all(|r| r.head.contains("X-Hemlig") && r.head.contains("Leverantorens")));
    alone(&server);
    drain(world.clone(), "certifikat", set);
}

/// Everything that can go wrong must be said quickly, with the right words, and without a black picture
/// or sound.
#[test]
fn widevine_fel_sags() {
    fair(widevine_fel_sags_en_gang);
}

fn widevine_fel_sags_en_gang() {
    type Handler = fn(&Desk, &Request, &mut TcpStream) -> bool;
    struct Case {
        name: &'static str,
        setup: Setup,
        handler: Handler,
        line: &'static str,
        wanted: &'static str,
        outcome: Option<Outcome>,
        licensing: Licensing,
        window: bool,
        within: u64,
    }
    let usual: Handler = Desk::answer;
    let base = |name, wanted| Case { name, setup: Setup::default(), handler: usual, line: "|", wanted, outcome: None, licensing: Licensing::Stream, window: true, within: 3 };
    let unsupported = "the picture is locked with Widevine, which the device does not support";
    let cases = [
        Case { setup: Setup { missing: true, ..Setup::default() }, outcome: Some(Outcome::Unsupported), ..base("inget Widevine", unsupported) },
        Case { setup: Setup { broken: true, ..Setup::default() }, outcome: Some(Outcome::Unsupported), ..base("trasigt Widevine", unsupported) },
        Case { setup: Setup { busy: 100, ..Setup::default() }, outcome: Some(Outcome::Unsupported), within: 5, ..base("alla sessioner upptagna", unsupported) },
        Case { setup: Setup { certificate: "http://127.0.0.1:1/x".into(), ..Setup::default() }, within: 14, ..base("certifikatet går inte att hämta", "the picture is encrypted and the license server did not answer") },
        Case { line: "||b{SSM}|", outcome: Some(Outcome::Unreadable), ..base("raden", "the picture is encrypted and the license line can't be read") },
        Case { handler: |d, r, s| { d.asked(r, s); respond(s, "403 Forbidden", "", b"nej") }, outcome: Some(Outcome::Refused(403)), ..base("nekad", "the picture is encrypted and the license server refused (403)") },
        Case { handler: |d, r, s| { d.asked(r, s); std::thread::sleep(Duration::from_secs(16)); false }, outcome: Some(Outcome::Silent(Cause::Silent)), within: 12, ..base("tyst", "the picture is encrypted and the license server did not answer") },
        Case { handler: |d, r, s| { d.asked(r, s); respond(s, "200 OK", "", b"<html>") }, outcome: Some(Outcome::Wrong), ..base("skräp", "the picture is encrypted and the license server's answer can't be understood") },
        Case { handler: |d, r, s| { d.asked(r, s); respond(s, "200 OK", "", &vec![7; (1 << 20) + 1]) }, outcome: Some(Outcome::Wrong), ..base("för stort", "the picture is encrypted and the license server's answer can't be understood") },
        Case { handler: |d, r, s| { let b = d.asked(r, s); respond(s, "200 OK", "", &license(&b, &[(bytes(OTHER), bytes(KEY), USABLE)])) }, ..base("fel nyckel i licensen", "the picture can't be shown: the license lacks the key") },
        Case { handler: |d, r, s| { let b = d.asked(r, s); respond(s, "200 OK", "", &license(&b, &[(bytes(KID), bytes(KEY), NOT_ALLOWED)])) }, ..base("HDCP", "the picture can't be shown: the license does not allow the screen (HDCP)") },
        Case { setup: Setup { blind: true, ..Setup::default() }, ..base("no decoder", "the picture can't be shown: the device can't decode video/avc") },
        Case { setup: Setup { taken: 100, ..Setup::default() }, within: 5, ..base("avkodarna upptagna", "the picture can't be shown: the device's decoders are busy") },
        Case { setup: Setup { mute: true, ..Setup::default() }, within: 9, ..base("tyst avkodare", "the picture can't be shown: the system's decoder does not answer") },
        Case { window: false, within: 4, ..base("inget fönster", "the picture is copy-protected and can only be shown straight in a window: the app must give the surface's ANativeWindow to dope_protected_window") },
        Case { line: "", ..base("ingen adress", "the picture is locked with Widevine and the address of the license is missing") },
        Case { licensing: Licensing::No, ..base("ingen får frågas", "the picture is locked with Widevine and no license may be fetched") },
    ];
    let film = Arc::new(with(&LOCKED, &[KID]));
    for some in cases.chunks(6) {
        std::thread::scope(|scope| {
            for case in some {
                let film = film.clone();
                scope.spawn(move || {
                    let name = case.name;
                    let (world, desk) = (World::new(case.setup.clone()), Desk::both());
                    let (theirs, handler) = (desk.clone(), case.handler);
                    let server = Server::single(move |r, s| if r.path == "/licens" { handler(&theirs, r, s) } else { file(r, s, &film) });
                    let line = case.line.strip_prefix('|').map_or(String::new(), |rest| if rest.is_empty() { server.url("/licens") } else { format!("{}|{rest}", server.url("/licens")) });
                    let mut set = set(&world, &line);
                    set.options.license = case.licensing;
                    if !case.window {
                        set.stage = Stage::default();
                    }
                    let (mut told, mut cause, mut outcome, mut failed) = (None, None, None, false);
                    let seen = watch(&world, &set, &server.url("/fil"), Duration::from_secs(20), |player, time| {
                        if player.error().is_some() {
                            told.get_or_insert(time);
                        }
                        (cause, outcome, failed) = (player.cause().or(cause), player.info().license.or(outcome), player.has_failed());
                    });
                    println!("{name}: {:?} {cause:?} {outcome:?} efter {told:?}, slut {:?}, {} pip", seen.error, seen.length, seen.beeps.len());
                    assert_eq!(seen.error.as_deref(), Some(case.wanted), "{name}");
                    assert!(case.outcome.is_none() || case.outcome == outcome, "{name} {outcome:?}");
                    assert!(cause.is_some() && failed && told.unwrap() < Duration::from_secs(case.within), "{name}: {cause:?} {told:?}");
                    assert!(world.shown.lock().unwrap().is_empty() && seen.beeps.len() <= if case.within > 3 { 10 } else { 3 }, "{name}: {}", seen.beeps.len());
                    assert!(name != "raden" || desk.count() == 0);
                    assert_eq!((server.most_open(), server.refused()), (1, 0), "{name}");
                    drain(world.clone(), name, set);
                });
            }
        });
    }
}

/// The license is renewed, the decoder or the whole session is taken from us, the window disappears and
/// comes back, someone seeks or pauses. Afterward it goes on in sync.
#[test]
fn widevine_avbrott() {
    fair(widevine_avbrott_en_gang);
}

fn widevine_avbrott_en_gang() {
    let film = Arc::new(with(&LOCKED, &[KID]));
    std::thread::scope(|scope| {
        for (name, licenses, least) in [("förnyas", 2, 12), ("avkodaren tas", 1, 10), ("sessionen tas", 2, 10), ("fönstret byts", 1, 9), ("spolar", 1, 8), ("pausar", 1, 12)] {
            let film = film.clone();
            scope.spawn(move || {
                let (world, desk) = (World::new(Setup::default()), Desk::both());
                let server = serve(film.to_vec(), &desk);
                let set = set(&world, &server.url("/licens"));
                let (stage, step) = (set.stage.clone(), AtomicUsize::new(0));
                let seen = watch(&world, &set, &server.url("/fil"), NEVER, |player, time| {
                    let now = time > Duration::from_millis(4300) && step.swap(1, SeqCst) == 0;
                    match name {
                        "förnyas" if now => world.ask_renewal(),
                        "avkodaren tas" if now => world.reclaim_codecs(),
                        "sessionen tas" if now => world.reclaim_sessions(),
                        "fönstret byts" if now => {
                            assert!(stage.give(0), "fönstret släpptes inte");
                            world.gone.lock().unwrap().push(WINDOW);
                        }
                        "fönstret byts" if time > Duration::from_secs(6) => assert!(stage.give(WINDOW + 1)),
                        "spolar" if now => assert!(player.seek(8.5)),
                        "pausar" => player.pause((4300..6000).contains(&time.as_millis())),
                        _ => {}
                    }
                });
                let errors = super::errors(&seen);
                println!("{name}: {:?} blink {} pip {} frågor {} fel {errors:.1?} avkodare {:?}", seen.stats, seen.flashes.len(), seen.beeps.len(), desk.count(), world.started.lock().unwrap());
                assert_eq!((seen.error.as_deref(), desk.count()), (None, licenses), "{name}");
                assert!(seen.flashes.len() >= least && seen.beeps.len() >= least.min(8), "{name}");
                // The last ones are long after the interruption.
                assert!(errors[errors.len() - 3..].iter().all(|e| e.abs() < 30.0), "{name}: {errors:?}");
                if name == "fönstret byts" {
                    assert_eq!(world.shown.lock().unwrap().last().unwrap().window, WINDOW + 1);
                }
                alone(&server);
                drop(stage);
                drain(world.clone(), name, set);
            });
        }
    });
}

/// Broken samples and broken boxes must never give a crash or hang, only missing pictures or an error.
#[test]
fn widevine_med_skadad_film() {
    let good = with(&LOCKED, &[KID]);
    let (head, _) = pieces(&good);
    std::thread::scope(|scope| {
        for seed in 0..6u32 {
            let mut data = good.clone();
            // Let the file's boxes be whole in half of them, so that the damage reaches the decoder.
            let mut random = 0x9E37_79B9u32.wrapping_mul(seed + 1);
            for _ in 0..40 {
                random ^= random << 13;
                random ^= random >> 17;
                random ^= random << 5;
                let at = if seed % 2 == 0 { head + random as usize % (data.len() - head) } else { random as usize % data.len() };
                data[at] ^= (random >> 24) as u8 | 1;
            }
            scope.spawn(move || {
                let (world, desk) = (World::new(Setup::default()), Desk::both());
                let server = serve(data, &desk);
                let set = set(&world, &server.url("/licens"));
                let seen = watch(&world, &set, &server.url("/fil"), Duration::from_secs(16), |_, _| {});
                println!("{seed}: {:?} {:?} visade {}", seen.error, seen.stats, world.shown.lock().unwrap().len());
                // The damage shows in the decoder, and that is the intention here.
                world.damaged.store(0, SeqCst);
                drain(world.clone(), "skadad", set);
            });
        }
    });
}

/// What is protected cannot be recorded or seeked in on disk, and clear streams never touch the system.
#[test]
fn widevine_sparas_inte_och_oppet_ar_som_vanligt() {
    let (world, desk) = (World::new(Setup::default()), Desk::both());
    let server = serve(with(&LOCKED, &[KID]), &desk);
    let mut set = set(&world, &server.url("/licens"));
    let folder = std::env::temp_dir().join(format!("dope-widevine-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    set.options.timeshift = 64 << 20;
    set.options.timeshift_folder = Some(folder.clone());
    let out = Temp::unique(".mkv");
    let mut refused = None;
    let seen = watch(&world, &set, &server.url("/fil"), Duration::from_secs(4), |player, time| {
        if refused.is_none() && time > Duration::from_secs(2) {
            refused = Some(player.record(&out.0).unwrap_err());
            assert!(std::fs::read_dir(&folder).unwrap().next().is_none(), "något sparades");
        }
    });
    println!("{refused:?}");
    assert!(seen.error.is_none() && seen.flashes.len() >= 3 && refused.unwrap().contains("copy-protected"));
    assert!(!std::path::Path::new(&out.0).exists());
    std::fs::remove_dir_all(&folder).unwrap();
    drain(world.clone(), "sparas", set);
    // Without encryption.
    let (world, desk) = (World::new(Setup { missing: true, ..Setup::default() }), Desk::both());
    let server = serve(CLEAR.clone(), &desk);
    let set = self::set(&world, &server.url("/licens"));
    let mut shown = 0;
    let seen = watch(&world, &set, &server.url("/fil"), Duration::from_secs(4), |player, _| {
        shown = player.stats().shown;
        assert!(!player.is_sealed());
    });
    assert!(seen.error.is_none() && shown >= 80 && seen.beeps.len() >= 3 && desk.count() == 0 && world.started.lock().unwrap().is_empty());
    drain(world.clone(), "öppet", set);
}

/// A live stream that changes key, with seeking back on disk chosen: it is only in memory, and can be
/// seeked in across the change without new questions. The license is renewed by the thread that has the
/// connection.
#[test]
fn widevine_sandning_med_tillbakaspolning() {
    fair(widevine_sandning_med_tillbakaspolning_en_gang);
}

fn widevine_sandning_med_tillbakaspolning_en_gang() {
    const START: u64 = 4;
    let data = with(&with(&turn(&LOCKED, 1, 6..LONG, OTHER), &[KID]), &[OTHER]);
    let (world, desk) = (World::new(Setup::default()), Desk::both());
    let (theirs, begun) = (desk.clone(), Instant::now() - Duration::from_secs(START));
    let server = Server::single(move |r, s| {
        let (head, parts) = pieces(&data);
        let now = (begun.elapsed().as_secs() as usize).min(LONG);
        match &r.path[..] {
            "/m3u8" => {
                let from = now.saturating_sub(4);
                let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{from}\n#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT=\"urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed\",URI=\"x\"\n#EXT-X-MAP:URI=\"/i\"\n");
                (from..now).for_each(|n| text += &format!("#EXTINF:1,\n/{n}\n"));
                respond(s, "200 OK", "", (text + if now == LONG { "#EXT-X-ENDLIST\n" } else { "" }).as_bytes())
            }
            "/licens" => theirs.answer(r, s),
            "/i" => respond(s, "200 OK", "", &data[..head]),
            path => match path[1..].parse::<usize>().ok().and_then(|n| parts.get(n).filter(|_| n < now)) {
                Some(&(at, size)) => respond(s, "200 OK", "", &data[at..at + size]),
                None => respond(s, "404 Not Found", "", b""),
            },
        }
    });
    let mut set = set(&world, &server.url("/licens"));
    let folder = std::env::temp_dir().join(format!("dope-widevine-hls-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    (set.options.timeshift, set.options.timeshift_folder) = (64 << 20, Some(folder.clone()));
    let (mut back, mut asked, mut events, mut last) = (None, 0, Vec::new(), 0);
    let mut renewed = false;
    let seen = watch(&world, &set, &server.url("/m3u8"), Duration::from_secs(16), |player, time| {
        while let Some((number, _, event)) = player.event(last) {
            last = number;
            events.push(event.to_string());
        }
        if !renewed && time > Duration::from_secs(3) {
            renewed = true;
            world.ask_renewal();
        }
        if back.is_none() && time > Duration::from_secs(7) {
            asked = desk.count();
            let (now, (from, _)) = (player.position().unwrap(), player.window().unwrap());
            assert!(player.seek(from + 0.5));
            back = Some(now - from);
        }
        assert_eq!(std::fs::read_dir(&folder).unwrap().map(|f| f.unwrap().metadata().map_or(0, |m| m.len())).sum::<u64>(), 0, "något sparades");
    });
    // Gaps in what was shown: where in the film, and for how long.
    let gaps: Vec<_> = world.shown.lock().unwrap().windows(2).filter(|w| w[1].at - w[0].at > Duration::from_millis(100)).map(|w| (w[0].time / 3600, w[1].time / 3600, w[1].at - w[0].at)).collect();
    println!("luckor {gaps:?}");
    let last = world.shown.lock().unwrap().last().unwrap().at;
    assert!(gaps.is_empty() && seen.beeps.last().unwrap().saturating_duration_since(last) < Duration::from_secs(1), "bilden stannade: {gaps:?}");
    println!("{:?} blink {} pip {} bakåt {back:?} frågor {asked} och {} {events:#?}", seen.stats, seen.flashes.len(), seen.beeps.len(), desk.count());
    assert!(seen.error.is_none() && back.unwrap() > 4.0 && seen.flashes.len() >= 15 && seen.beeps.len() >= 15, "{:?}", seen.error);
    assert!(events.iter().any(|e| e.contains("only kept in memory")));
    // Two licenses and one or two renewals, and nothing more after the seek.
    assert!((3..=4).contains(&asked) && desk.count() == asked, "{asked} {}", desk.count());
    std::fs::remove_dir_all(&folder).unwrap();
    alone(&server);
    drain(world.clone(), "sändning", set);
}
