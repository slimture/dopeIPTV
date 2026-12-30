//! Everything through the proxy: every kind of traffic, from Python, where the servers count who calls.
//! They can be reached directly, so a way around would both have worked and been seen.
use super::common::{Temp, ffmpeg, library};
use super::hls::{KEY, openssl};
use super::rtmp::{How, Rtmp, USUAL, film};
use super::rtsp_server;
use super::server::{Request, Server, file, respond};
use super::tls::{Certificates, Front};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};
use std::process::Command;
use std::sync::{Arc, Mutex};

/// What the proxy has done: the ports it has called from, and the first lines it has received.
#[derive(Default)]
pub struct Log {
    pub ports: Mutex<Vec<u16>>,
    pub asked: Mutex<Vec<String>>,
    /// The port that is refused, and the response then.
    pub refused: Option<(u16, &'static str)>,
}

/// A proxy where all names are this computer. The rest goes straight through, so the servers see the
/// whole address.
pub fn proxy(log: Arc<Log>) -> u16 {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    std::thread::spawn(move || {
        for client in listener.incoming() {
            let log = log.clone();
            std::thread::spawn(move || serve(client.unwrap(), &log));
        }
    });
    port
}

fn serve(mut client: TcpStream, log: &Log) -> Option<()> {
    let (mut head, mut byte) = (Vec::new(), [0]);
    while !head.ends_with(b"\r\n\r\n") {
        client.read_exact(&mut byte).ok()?;
        head.push(byte[0]);
    }
    let text = String::from_utf8(head.clone()).unwrap();
    let first = text.lines().next().unwrap().to_owned();
    assert!(text.contains("\r\nProxy-Authorization: Basic YTpi\r\n"), "{text}");
    let target = first.split(' ').nth(1).unwrap();
    let place = target.strip_prefix("http://").unwrap_or(target).split('/').next().unwrap();
    if let Some((_, answer)) = log.refused.filter(|(port, _)| place.ends_with(&format!(":{port}"))) {
        log.asked.lock().unwrap().push(first);
        // If it is closed with something unread Windows breaks the connection, and then the response is lost.
        let length = text.lines().find_map(|l| l.strip_prefix("Content-Length: ")).map_or(0, |l| l.parse().unwrap());
        client.read_exact(&mut vec![0; length]).ok()?;
        client.write_all(answer.as_bytes()).ok()?;
        return client.shutdown(Shutdown::Both).ok();
    }
    let mut server = TcpStream::connect(("127.0.0.1", place.rsplit_once(':').unwrap().1.parse::<u16>().unwrap())).ok()?;
    log.ports.lock().unwrap().push(server.local_addr().unwrap().port());
    if first.starts_with("CONNECT ") {
        client.write_all(b"HTTP/1.1 200 OK\r\n\r\n").ok()?;
    } else {
        server.write_all(&head).ok()?;
    }
    log.asked.lock().unwrap().push(first);
    let (mut a, mut b) = (client.try_clone().ok()?, server.try_clone().ok()?);
    std::thread::spawn(move || {
        let _ = std::io::copy(&mut a, &mut b);
        let _ = b.shutdown(Shutdown::Both);
    });
    let _ = std::io::copy(&mut server, &mut client);
    let _ = client.shutdown(Shutdown::Both);
    Some(())
}

/// The path in the address, which is complete when the request came through the proxy.
pub fn path(r: &Request) -> &str {
    r.path.strip_prefix("http://").and_then(|p| p.find('/').map(|at| &p[at..])).unwrap_or(&r.path)
}

fn give(files: &HashMap<&str, Vec<u8>>, r: &Request, s: &mut TcpStream) -> bool {
    match files.get(path(r)) {
        Some(data) => file(r, s, data),
        None => respond(s, "404 Not Found", "", b""),
    }
}

const PYTHON: &str = r#"
import sys, time
sys.path.insert(0, sys.argv[1])
import dopeplayer as d
proxy, ca, a, b, safe, rtsp, rtmp, out = sys.argv[2:]
def player():
    p = d.Player("null")
    p.set("proxy", proxy); p.set("tls-ca-file", ca)
    return p
def show(p, name, *address, sound=True, **more):
    p.open(*address, **more)
    n = 0
    for _ in range(1000):
        n += p.wait_frame(10)
        if n > 5 and (not sound or any(t.kind == d.AUDIO for t in p.tracks)): break
    assert n > 5 and p.error is None, (name, n, p.error, list(p.events()))
    assert not sound or any(t.kind == d.AUDIO for t in p.tracks), name
p = player()
show(p, "ts efter omdirigering", a + "/start.ts")
# A subtitle that lies with someone else, behind a redirect.
assert p.choose(d.TEXT, p.add_text(a + "/text.srt", "swe", "egen"))
time.sleep(2)
show(p, "hls", a + "/hls/alla.m3u8")
show(p, "dash", a + "/film.mpd", sound=False)
show(p, "https", safe + "/hls/alla.m3u8")
show(p, "par", a + "/bild.mp4", audio=b + "/ljud.mp4")
show(p, "rtsp", rtsp)
show(p, "rtmp", rtmp)
p.set("timeshift", 20)
show(p, "timeshift", a + "/hls/alla.m3u8")
p.stop()
assert p.record(out, a + "/hls/alla.m3u8")
while p.recording.state < 3: time.sleep(0.01)
assert p.recording.state == 3 and p.record_error is None, p.record_error
# UDP does not go through a proxy, and then not at all. Nor does an encrypted or other kind of proxy.
for address in ("udp://127.0.0.1:9", "rtp://127.0.0.1:9", "srt://127.0.0.1:9"):
    try: p.open(address); raise SystemExit(address)
    except OSError as e: assert "proxy" in str(e), e
for bad in ("https://127.0.0.1:1", "socks5://127.0.0.1:1", "127.0.0.1:1"):
    try: p.set("proxy", bad); raise SystemExit(bad)
    except ValueError: pass
p.close()
print("klart")
"#;

// The null audio device exists only in ALSA, and on a Mac it would have been heard.
#[test]
#[cfg_attr(not(target_os = "linux"), ignore = "spelar genom ALSA:s null")]
fn inget_gar_forbi_proxyn() {
    let source = Temp::with("genom.mkv", &ffmpeg(&["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=4", "-f", "lavfi", "-i", "sine=duration=4:r=48000",
        "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-c:a", "aac", "-f", "matroska"], &[]));
    let make = |args: &[&str]| ffmpeg(&[&["-i", &source.0, "-c", "copy"][..], args].concat(), &[]);
    let bits = ["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof"];
    let (picture, sound) = (make(&[&["-map", "0:v"][..], &bits].concat()), make(&[&["-map", "0:a"][..], &bits].concat()));
    let (both, one, two) = (make(&["-f", "mpegts"]), make(&["-map", "0:v", "-f", "mpegts"]), make(&["-map", "0:a", "-f", "mpegts"]));
    let list = |more: &str, name: &str| format!("#EXTM3U\n#EXT-X-TARGETDURATION:4\n{more}#EXTINF:4,\n{name}\n#EXT-X-ENDLIST\n").into_bytes();
    // Everything except the first is on the other server.
    let mut files = HashMap::from([
        ("/film.ts", both), ("/bild.mp4", picture.clone()), ("/ljud.mp4", sound), ("/film.mp4", picture),
        ("/hls/1.ts", openssl("-e", &format!("{:032x}", 0), &one)), ("/hls/2.ts", two), ("/hls/nyckel", KEY.to_vec()),
        ("/hls/ljud.m3u8", list("", "2.ts")), ("/text.srt", b"1\n00:00:00,000 --> 00:00:09,000\nhej\n".to_vec()),
    ]);
    files.insert("/hls/bild.m3u8", list("#EXT-X-KEY:METHOD=AES-128,URI=\"nyckel\"\n", "1.ts"));
    let far = Server::new({
        let files = files.clone();
        move |r, s| give(&files, r, s)
    });
    let to = far.url("");
    files.insert("/hls/alla.m3u8", format!("#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"x\",DEFAULT=YES,URI=\"{to}/hls/ljud.m3u8\"\n\
        #EXT-X-STREAM-INF:BANDWIDTH=900000,AUDIO=\"a\"\n{to}/hls/bild.m3u8\n").into_bytes());
    files.insert("/film.mpd", format!("<MPD type=\"static\" mediaPresentationDuration=\"PT4S\"><Period><AdaptationSet mimeType=\"video/mp4\">\
        <SegmentTemplate media=\"film.mp4\" duration=\"4\" startNumber=\"1\"/><Representation id=\"1\" bandwidth=\"900000\" codecs=\"avc1.64000d\"><BaseURL>{to}/</BaseURL>\
        </Representation></AdaptationSet></Period></MPD>").into_bytes());
    let near = Server::new(move |r, s| match path(r) {
        "/start.ts" => respond(s, "302 Found", &format!("Location: {to}/film.ts\r\n"), b""),
        "/text.srt" => respond(s, "302 Found", &format!("Location: {to}/text.srt\r\n"), b""),
        _ => give(&files, r, s),
    });

    let certificates = Certificates::new("genom");
    certificates.issue("dator", "DNS:tv.invalid", &[]);
    let front = Front::new(&certificates, "dator", near.port);
    let show = rtsp_server::record(&source.read(), &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let (rtsp, _) = rtsp_server::serve(show, rtsp_server::How { length: Some(4.0), ..Default::default() });
    let rtmp = Rtmp::new(&film(USUAL), How { film: true, speed: 1.0, ..How::default() });
    let (log, out) = (Arc::<Log>::default(), Temp::new("genom-ut.ts"));
    let proxy = proxy(log.clone());
    let output = Command::new("python3")
        .args(["-c", PYTHON, &format!("{}/python", env!("CARGO_MANIFEST_DIR")), &format!("http://a:b@127.0.0.1:{proxy}"), &certificates.path("ca.pem"), &near.url(""), &far.url("")])
        .args([format!("https://tv.invalid:{}", front.port), format!("rtsp://tv.invalid:{}/a", rtsp.port), format!("rtmp://tv.invalid:{}/a/b", rtmp.port), out.0.clone()])
        .env("DOPEPLAYER_LIB", library())
        .output()
        .unwrap();
    let text = String::from_utf8_lossy(&[output.stdout, output.stderr].concat()).into_owned();
    assert!(output.status.success() && text.contains("klart"), "{}\n{text}\n{:?}", text.trim_end().lines().last().unwrap_or("inget sagt"), log.asked.lock().unwrap());

    let ports = log.ports.lock().unwrap().clone();
    // The encrypted server has its own connections to `near`, so there the requests are counted instead.
    let outside = |s: &Server| s.peers().iter().filter(|p| !ports.contains(p)).count();
    let whole = near.requests().iter().filter(|r| r.path.starts_with("http://")).count();
    println!("{} förbindelser genom proxyn, {} förbi: {} frågor nära, {} långt bort", ports.len(), outside(&far) + outside(&rtsp), near.requests().len(), far.requests().len());
    assert_eq!((outside(&far), outside(&rtsp)), (0, 0));
    // The count really sees whoever goes around.
    drop(TcpStream::connect(("127.0.0.1", far.port)).unwrap());
    while outside(&far) == 0 {
        std::thread::yield_now();
    }
    let safe: Vec<String> = near.requests().iter().filter(|r| !r.path.starts_with("http://")).map(|r| r.path.clone()).collect();
    assert!(!safe.is_empty() && safe.iter().all(|p| p == "/hls/alla.m3u8") && whole >= 7, "{safe:?}");
    assert!(near.requests().iter().filter(|r| r.path.starts_with("http://")).all(|r| ports.contains(&near.peers()[r.connection])));
    let seen: Vec<String> = far.requests().iter().map(|r| path(r).to_owned()).collect();
    for name in ["/film.ts", "/text.srt", "/hls/bild.m3u8", "/hls/ljud.m3u8", "/hls/1.ts", "/hls/2.ts", "/hls/nyckel", "/film.mp4", "/ljud.mp4"] {
        assert!(seen.iter().any(|s| s == name), "{name} hämtades aldrig: {seen:?}");
    }
    let asked = log.asked.lock().unwrap();
    for port in [front.port, rtsp.port, rtmp.port] {
        assert!(asked.contains(&format!("CONNECT tv.invalid:{port} HTTP/1.1")), "{asked:?}");
    }
}
