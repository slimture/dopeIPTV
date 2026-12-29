//! Nycklar från en licensserver, enligt W3C:s format för ClearKey. Allt på den här datorn,
//! med ffmpeg som låser filmen. Servern med strömmen nekar en andra förbindelse, så här syns
//! också att licensen hämtas på den enda.
use super::cenc::{BITS, KEY, KID, OTHER, bytes, lock, pieces, repair, turn};
use super::common::{Temp, ffmpeg};
use super::server::{Request, Server, file, respond};
use super::hasty;
use dopeplayer::demux::{Demuxer, Packet, auto::Auto, keys::Keys};
use dopeplayer::net::{Cause, Chunk, Feed, Options};
use dopeplayer::protect::Outcome;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

pub const ADDRESS: &str = "/licens?hemlig=1";

/// Åtta sekunder i bitar om en sekund, och samma sak låst.
pub static FILM: LazyLock<Vec<u8>> = LazyLock::new(|| {
    let args = format!("-f lavfi -i testsrc2=size=160x120:rate=25:duration=8 -f lavfi -i sine=duration=8:r=48000 -g 25 -c:v libx264 -preset veryfast -bf 0 -c:a aac {BITS} -f mp4");
    let clear = ffmpeg(&args.split(' ').collect::<Vec<_>>(), &[]);
    repair(&lock(&Temp::with("licens.mp4", &clear), "licens-last.mp4", BITS).read())
});

/// Som i en adress, utan utfyllnad.
pub fn base64(data: &[u8]) -> String {
    const SIGNS: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
    let mut out = String::new();
    for part in data.chunks(3) {
        let word = part.iter().fold(0, |n, b| n << 8 | u32::from(*b)) << (8 * (3 - part.len()));
        (0..=part.len()).for_each(|i| out.push(SIGNS[(word >> (18 - 6 * i) & 63) as usize].into()));
    }
    out
}

/// Frågan som kom efter huvudet.
pub fn question(r: &Request, s: &mut TcpStream) -> String {
    let line = |name: &str| r.head.lines().find_map(|l| l.strip_prefix(name)).map(str::trim);
    assert!(r.head.starts_with("POST ") && line("Content-Type:").is_some(), "{}", r.head);
    let mut body = vec![0; line("Content-Length:").unwrap().parse().unwrap()];
    s.read_exact(&mut body).unwrap();
    String::from_utf8(body).unwrap()
}

/// Svarar med nycklarna som det frågas efter, om de finns. Alla har samma innehåll.
pub fn grant(r: &Request, s: &mut TcpStream) -> bool {
    let asked = question(r, s);
    assert!(asked.starts_with("{\"kids\":[\"") && asked.ends_with("],\"type\":\"temporary\"}"), "{asked}");
    let keys: Vec<_> = [KID, OTHER].iter().map(|k| base64(&bytes(k))).filter(|k| asked.contains(k)).collect();
    let keys: Vec<_> = keys.iter().map(|k| format!("{{\"kty\":\"oct\",\"kid\":\"{k}\",\"k\":\"{}\"}}", base64(&bytes(KEY)))).collect();
    respond(s, "200 OK", "Content-Type: application/json\r\n", format!("{{\"keys\":[{}],\"type\":\"temporary\"}}", keys.join(",")).as_bytes())
}

pub struct Got {
    pub packets: Vec<Packet>,
    pub error: Option<String>,
    pub outcome: Option<Outcome>,
    pub cause: Cause,
    pub time: Duration,
}

impl Got {
    pub fn data(&self) -> Vec<(u32, Option<u64>, &[u8])> {
        self.packets.iter().map(|p| (p.track, p.pts, &p.data[..])).collect()
    }
}

/// Läser allt, så som spelaren gör. Slutar vid ett fel i filen. Det som sägs får aldrig
/// avslöja nyckeln eller vart frågan gick.
pub fn read(address: &str, keys: &str, options: Options) -> Got {
    read_from(Feed::new(address, options).unwrap(), keys, |_| false)
}

/// `enough` säger när det räcker, för en sändning.
pub fn read_from(mut feed: Feed, keys: &str, enough: impl Fn(&[Packet]) -> bool) -> Got {
    let begun = Instant::now();
    let keys = Keys::parse(keys).unwrap().within(&feed.vault());
    let (notes, trouble) = (feed.notes(), feed.trouble());
    let mut demuxer: Option<Auto> = None;
    let (mut packets, mut error, mut part) = (Vec::new(), None, vec![0; 20_000]);
    while error.is_none() {
        if let Some(jump) = demuxer.as_mut().and_then(Auto::next_jump) {
            feed.seek_in(jump.0, jump.1).unwrap();
        }
        let chunk = match feed.read(&mut part) {
            Ok(chunk) => chunk,
            Err(why) => {
                error = Some(why.to_string());
                break;
            }
        };
        let demuxer = demuxer.get_or_insert_with(|| Auto::new(feed.length(), keys.clone()));
        match chunk {
            Chunk::Data(count) => demuxer.push(&part[..count]),
            Chunk::Key(secret) => demuxer.unlock(secret),
            Chunk::Lane(lane) => demuxer.lane(lane),
            Chunk::Shift(by) => demuxer.shift(by),
            Chunk::Segment => demuxer.boundary(),
            Chunk::Lost => demuxer.discontinuity(),
            Chunk::New | Chunk::End => demuxer.finish(),
            _ => {}
        }
        packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
        error = demuxer.error().map(str::to_owned);
        if chunk == Chunk::End && demuxer.next_jump().is_none() || enough(&packets) {
            break;
        }
    }
    let vault = feed.vault();
    let said = format!("{error:?} {:?} {:?} {vault:?} {keys:?} {:?}", notes.lock().unwrap(), trouble.lock().unwrap(), vault.protections());
    for secret in ["hemlig", "/licens", "licens?", "Bearer", KEY, &base64(&bytes(KEY))] {
        assert!(!said.contains(secret), "{secret} syns i {said}");
    }
    Got { packets, error, outcome: vault.outcome(), cause: vault.cause(), time: begun.elapsed() }
}

pub fn hls(data: &[u8]) -> String {
    let (head, parts) = pieces(data);
    let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,KEYFORMAT=\"org.w3.clearkey\",URI=\"x\"\n#EXT-X-MAP:URI=\"/f\",BYTERANGE=\"{head}@0\"\n");
    parts.iter().for_each(|(at, size)| text += &format!("#EXTINF:1,\n#EXT-X-BYTERANGE:{size}@{at}\n/f\n"));
    text + "#EXT-X-ENDLIST\n"
}

pub fn dash(data: &[u8], license: &str) -> String {
    let (head, parts) = pieces(data);
    let mut text = format!("<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\" xmlns:dashif=\"https://dashif.org/CPS\" type=\"static\" mediaPresentationDuration=\"PT8S\"><Period><AdaptationSet mimeType=\"video/mp4\">\
        <ContentProtection schemeIdUri=\"urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed\"/>\
        <ContentProtection schemeIdUri=\"urn:uuid:e2719d58-a985-b3c9-781a-b030af78d30e\"><dashif:Laurl>{license}</dashif:Laurl></ContentProtection>\
        <Representation id=\"1\" bandwidth=\"1000\"><BaseURL>/f</BaseURL><SegmentList duration=\"1\"><Initialization range=\"0-{}\"/>", head - 1);
    parts.iter().for_each(|(at, size)| text += &format!("<SegmentURL mediaRange=\"{at}-{}\"/>", at + size - 1));
    text + "</SegmentList></Representation></AdaptationSet></Period></MPD>"
}

/// Servern med strömmen, i alla former, och licensen från `answer`.
pub fn serve(film: Vec<u8>, license: Option<String>, answer: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> Server {
    Server::single(move |r, s| {
        let host = r.head.lines().find_map(|l| l.strip_prefix("Host: ")).unwrap();
        let license = license.clone().unwrap_or(format!("http://{host}{ADDRESS}"));
        match &r.path[..] {
            ADDRESS => answer(r, s),
            "/dash" => respond(s, "200 OK", "", dash(&film, &license).as_bytes()),
            "/hls" => respond(s, "200 OK", "", hls(&film).as_bytes()),
            // Ingen längd, inga delar, eller som en fil.
            "/hel" => respond(s, "200 OK", "Accept-Ranges: none\r\n", &film),
            _ => file(r, s, &film),
        }
    })
}

pub fn asked(server: &Server) -> usize {
    server.requests().iter().filter(|r| r.path == ADDRESS).count()
}

pub fn facit(film: &[u8]) -> Got {
    let film = film.to_vec();
    let server = serve(film, None, |_, _| panic!("nyckeln är given"));
    let got = read(&server.url("/f"), &format!("{KID}:{KEY},{OTHER}:{KEY}"), hasty());
    assert!(got.error.is_none() && got.packets.len() > 500 && got.outcome.is_none(), "{:?} {}", got.error, got.packets.len());
    got
}

#[test]
fn nyckeln_hamtas_i_alla_former() {
    // Mitt i filmen byter bilden nyckel, och då ska den nya hämtas.
    let film = turn(&FILM, 1, 3..6, OTHER);
    let right = facit(&film);
    for (path, given) in [("/dash", false), ("/dash", true), ("/hls", true), ("/f", true), ("/hel", true)] {
        let server = serve(film.clone(), None, grant);
        let line = format!("{}|X-Konto=a%20b&User-Agent=Egen|R{{SSM}}|R", server.url(ADDRESS));
        let got = read(&server.url(path), if given { &line } else { "" }, hasty());
        let requests = server.requests();
        println!("{path} {given}: {} frågor, {} om nycklar, {} förbindelser, {:?}", requests.len(), asked(&server), server.connections(), got.time);
        assert_eq!((&got.error, got.outcome), (&None, Some(Outcome::Granted)), "{path}");
        assert!(got.data() == right.data() && got.packets.iter().all(|p| !p.discontinuity), "{path}: {} paket av {}", got.packets.len(), right.packets.len());
        assert_eq!((asked(&server), server.most_open(), server.refused()), (2, 1, 0), "{path}");
        for r in requests.iter().filter(|r| r.path == ADDRESS) {
            let mine = r.head.contains("X-Konto: a b\r\n") && r.head.contains("User-Agent: Egen\r\n") && !r.head.contains("dopeplayer");
            assert_eq!(mine, given, "{}", r.head);
            assert!(r.head.contains("Content-Type: application/json\r\n"));
        }
        assert!(requests.iter().filter(|r| r.path != ADDRESS).all(|r| !r.head.contains("X-Konto") && r.head.starts_with("GET ")));
    }
}

#[test]
fn det_som_ar_hemligt_stannar_hos_sin_server() {
    let film = FILM.clone();
    let right = facit(&film);
    let other = Server::new(|r, s| if r.path == "/mal" { grant(r, s) } else { question(r, s); respond(s, "307 Temporary Redirect", "Location: /mal\r\n", b"") });
    let first = Server::new({
        let to = other.url("/vidare");
        move |r, s| { question(r, s); respond(s, "302 Found", &format!("Location: {to}\r\n"), b"") }
    });
    let options = || Options { headers: vec![("Authorization".into(), "Bearer strom".into()), ("Cookie".into(), "strom=1".into()), ("Referer".into(), "http://sida".into()), ("X-Token".into(), "kontot".into()), ("User-Agent".into(), "Tv/1".into())], ..hasty() };
    // Adressen i strömmen, och en egen rad: då är det den egna som gäller.
    for own in [false, true] {
        let server = serve(film.clone(), Some(if own { "http://127.0.0.1:1/fel".into() } else { first.url(ADDRESS) }), |_, _| panic!("licensen finns någon annanstans"));
        let line = if own { format!("{}|Authorization=Bearer+rad&Cookie=rad%3D1", first.url(ADDRESS)) } else { String::new() };
        let got = read(&server.url("/dash"), &line, options());
        assert!(got.error.is_none() && got.data() == right.data(), "{:?}", got.error);
        assert!(server.requests().iter().all(|r| r.head.contains("Bearer strom") && r.head.contains("strom=1") && r.head.contains("X-Token: kontot\r\n") && !r.head.contains("rad")));
        assert_eq!((server.most_open(), server.refused()), (1, 0));
    }
    let heads = |server: &Server| server.requests().into_iter().map(|r| r.head).collect::<Vec<_>>();
    let (here, there) = (heads(&first), heads(&other));
    assert_eq!((here.len(), there.len()), (2, 4));
    // Strömmens rader stannar hos strömmens server, vad de än heter. Bara spelarens namn följer med.
    for hidden in ["strom", "X-Token", "kontot", "Referer"] {
        assert!(here.iter().chain(&there).all(|h| !h.contains(hidden)), "{hidden}");
    }
    assert!(here.iter().chain(&there).all(|h| h.matches("User-Agent: ").count() == 1 && h.contains("User-Agent: Tv/1\r\n")));
    assert!(!here[0].contains("Authorization") && here[1].contains("Authorization: Bearer rad\r\n") && here[1].contains("Cookie: rad=1\r\n"));
    // Efter en omdirigering till en annan dator följer radens rubriker inte med.
    assert!(there.iter().all(|h| !h.contains("Authorization") && !h.contains("Cookie") && h.starts_with("POST ")));
}

/// Är det strömmens egen server som har licenserna får den samma rader som strömmen, tills den skickar
/// frågan någon annanstans.
#[test]
fn strommens_rader_till_strommens_egen_licensserver() {
    let other = Server::new(grant);
    let to = other.url("/mal");
    let away = Arc::new(AtomicBool::new(false));
    let leave = away.clone();
    let server = serve(FILM.clone(), None, move |r, s| {
        if !leave.load(Ordering::SeqCst) {
            return grant(r, s);
        }
        question(r, s);
        respond(s, "307 Temporary Redirect", &format!("Location: {to}\r\n"), b"")
    });
    let options = || Options { headers: vec![("X-Token".into(), "kontot".into())], ..hasty() };
    for gone in [false, true] {
        away.store(gone, Ordering::SeqCst);
        let got = read(&server.url("/dash"), &server.url(ADDRESS), options());
        assert!(got.error.is_none() && got.outcome == Some(Outcome::Granted), "{gone}: {:?}", got.error);
    }
    assert!(server.requests().iter().all(|r| r.head.contains("X-Token: kontot\r\n")));
    let there = other.requests();
    assert!(!there.is_empty() && there.iter().all(|r| !r.head.contains("X-Token")));
}

#[test]
fn inloggning_och_se_other() {
    // Namnet i adressen till licensen, och ett svar som ska hämtas med GET.
    let server = serve(FILM.clone(), None, |r, s| {
        if !r.head.contains("Authorization: Basic YTpi\r\n") {
            question(r, s);
            return respond(s, "401 Unauthorized", "WWW-Authenticate: Basic\r\n", b"");
        }
        question(r, s);
        respond(s, "303 See Other", "Location: /svar\r\n", b"")
    });
    let line = server.url(ADDRESS).replace("http://", "http://a:b@");
    let got = read(&server.url("/hls"), &line, hasty());
    // /svar är filmen själv, som inte är en licens.
    assert_eq!((got.outcome, server.refused()), (Some(Outcome::Wrong), 0));
    let last = server.requests().into_iter().find(|r| r.path == "/svar").unwrap();
    assert!(last.head.starts_with("GET ") && !last.head.contains("Content-Length") && !last.head.contains("Content-Type"));
}

type Answer = fn(&Request, &mut TcpStream) -> bool;

#[test]
fn fel_fran_licensservern_sags_som_de_ar() {
    const WRONG: &str = "bilden är krypterad och licensserverns svar går inte att förstå";
    const MISSING: &str = "bilden är krypterad och licensen saknar nyckeln";
    const SILENT: &str = "bilden är krypterad och licensservern svarade inte";
    fn say(r: &Request, s: &mut TcpStream, status: &str, body: &[u8]) -> bool {
        question(r, s);
        respond(s, status, "", body)
    }
    let cases: [(&str, Answer, Outcome, Cause, &str, usize); 13] = [
        ("401", |r, s| say(r, s, "401 Unauthorized", b""), Outcome::Refused(401), Cause::Key, "bilden är krypterad och licensservern nekade (401)", 1),
        ("403", |r, s| say(r, s, "403 Forbidden", b"nej"), Outcome::Refused(403), Cause::Key, "bilden är krypterad och licensservern nekade (403)", 1),
        ("500", |r, s| say(r, s, "500 Oj", b""), Outcome::Refused(500), Cause::Key, "bilden är krypterad och licensservern nekade (500)", 3),
        ("trasig JSON", |r, s| say(r, s, "200 OK", b"{\"keys\":[{\"kty\":\"oct\""), Outcome::Wrong, Cause::Key, WRONG, 1),
        ("en sida", |r, s| say(r, s, "200 OK", b"<html>hej</html>"), Outcome::Wrong, Cause::Key, WRONG, 1),
        ("inget", |r, s| say(r, s, "200 OK", b""), Outcome::Wrong, Cause::Key, WRONG, 1),
        ("djup JSON", |r, s| say(r, s, "200 OK", &[b'['; 60_000]), Outcome::Wrong, Cause::Key, WRONG, 1),
        ("för stort", |r, s| say(r, s, "200 OK", &vec![b' '; 100_000]), Outcome::Wrong, Cause::Key, WRONG, 1),
        ("utan slut", |r, s| {
            question(r, s);
            let _ = s.write_all(b"HTTP/1.1 200 OK\r\n\r\n");
            while s.write_all(&[b' '; 10_000]).is_ok() {}
            false
        }, Outcome::Wrong, Cause::Key, WRONG, 1),
        ("inga nycklar", |r, s| say(r, s, "200 OK", b"{\"keys\":[]}"), Outcome::Missing, Cause::Key, MISSING, 1),
        ("en annan nyckel", |r, s| say(r, s, "200 OK", b"{\"keys\":[{\"kty\":\"oct\",\"kid\":\"AAAAAAAAAAAAAAAAAAAAAA\",\"k\":\"AAAAAAAAAAAAAAAAAAAAAA\"}]}"), Outcome::Missing, Cause::Key, MISSING, 1),
        ("tyst", |r, s| {
            question(r, s);
            std::thread::sleep(Duration::from_secs(3));
            false
        }, Outcome::Silent(Cause::Silent), Cause::Silent, SILENT, 1),
        ("stänger", |r, s| {
            question(r, s);
            false
        }, Outcome::Silent(Cause::Down), Cause::Down, SILENT, 3),
    ];
    for (name, answer, outcome, cause, text, times) in cases {
        for path in ["/dash", "/f"] {
            let server = serve(FILM.clone(), None, answer);
            let line = if path == "/f" { server.url(ADDRESS) } else { String::new() };
            let got = read(&server.url(path), &line, hasty());
            println!("{name} {path}: {:?} {:?}", got.error, got.time);
            assert_eq!((got.error.as_deref(), got.outcome, got.cause), (Some(text), Some(outcome), cause), "{name} {path}");
            // Strax efter att filen har lagts på prövas ett nej en gång till, som för allt annat:
            // kontot kan ännu räkna den förra förbindelsen.
            let twice = usize::from(name == "403" && path == "/f" && asked(&server) == 2)
                // Och hann servern lägga på en förbindelse som redan var öppen ställs samma fråga på en ny.
                + usize::from(name == "stänger" && path == "/dash" && asked(&server) == 4);
            assert_eq!((asked(&server), server.most_open(), server.refused()), (times + twice, 1, 0), "{name} {path}");
            assert!(got.time < Duration::from_secs(3), "{name} {path} {:?}", got.time);
        }
    }
}

#[test]
fn raden_som_inte_gar_att_folja_och_ingen_alls() {
    let server = serve(FILM.clone(), None, |_, _| panic!("ingen ska fråga"));
    let line = format!("{}||b{{SSM}}|", server.url(ADDRESS));
    let got = read(&server.url("/dash"), &line, hasty());
    assert_eq!((got.error.as_deref(), got.outcome, got.cause), (Some("bilden är krypterad och licensraden går inte att läsa"), Some(Outcome::Unreadable), Cause::Key));
    // En given nyckel går före servern, också när den är fel.
    let got = read(&server.url("/dash"), &format!("{KID}:{KEY}"), hasty());
    assert_eq!((got.error, got.outcome), (None, None));
    // Ingen server alls: då är det bara nyckeln som saknas.
    let got = read(&server.url("/hls"), "", hasty());
    assert_eq!((got.error.as_deref(), got.outcome), (Some("bilden är krypterad och nyckeln saknas"), None));
}

/// Den som byter kanal ska inte vänta på en licensserver som är tyst.
#[test]
fn avbrott_medan_licensen_hamtas() {
    let server = serve(FILM.clone(), None, |r, s| {
        question(r, s);
        std::thread::sleep(Duration::from_secs(4));
        false
    });
    let mut feed = Feed::new(&server.url("/dash"), Options { response_timeout: Duration::from_secs(20), ..hasty() }).unwrap();
    let (vault, cancel) = (feed.vault(), feed.cancel());
    Keys::default().within(&vault);
    let reader = std::thread::spawn(move || {
        let mut part = [0; 1000];
        while feed.read(&mut part).is_ok() {}
        Instant::now()
    });
    let begun = Instant::now();
    while asked(&server) == 0 {
        assert!(begun.elapsed() < Duration::from_secs(5));
        std::thread::sleep(Duration::from_millis(5));
    }
    let begun = Instant::now();
    cancel.cancel();
    assert!(reader.join().unwrap() - begun < Duration::from_millis(200));
}
