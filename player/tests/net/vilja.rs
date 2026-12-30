//! What the user has chosen: no new attempts, and a limit on the picture height.
use super::common::Temp;
use super::rtmp::{How, Rtmp, USUAL, film};
use super::server::{Server, respond};
use super::{everything, hasty, packets};
use dopeplayer::net::{Cause, Chunk, Error, Feed, Options};
use std::io::Write;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};

/// How much came, and the error it ended with.
fn once(address: &str) -> (usize, Error) {
    let mut feed = Feed::new(address, Options { reconnect: false, waits: 100.0, ..hasty() }).unwrap();
    let (mut count, mut part, begun) = (0, vec![0; 64 << 10], Instant::now());
    loop {
        match feed.read(&mut part) {
            Ok(Chunk::Data(more)) => count += more,
            Ok(Chunk::Lost | Chunk::End) => panic!("kopplade om efter {count}"),
            Ok(_) => {}
            Err(error) => {
                println!("{count} bytes på {:?}: {error}", begun.elapsed());
                assert!(begun.elapsed() < Duration::from_secs(4));
                return (count, error);
            }
        }
    }
}

#[test]
fn utan_nya_forsok_sags_felet_direkt() {
    let server = Server::single(|r, s| match r.path.as_str() {
        "/nekad" => respond(s, "503 Busy", "", b""),
        // A live stream that is closed, one that goes silent, and a file that breaks.
        "/bryts" | "/tyst" => {
            let _ = s.write_all(&[b"HTTP/1.1 200 OK\r\n\r\n", &packets(100)[..]].concat());
            r.path == "/tyst" && { std::thread::sleep(Duration::from_secs(3)); false }
        }
        "/film" => {
            let _ = s.write_all(&[b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 0-375999/376000\r\nContent-Length: 376000\r\n\r\n", &packets(100)[..]].concat());
            false
        }
        "/lista" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n1.ts\n#EXTINF:1,\n2.ts\n#EXTINF:1,\n3.ts\n#EXT-X-ENDLIST\n"),
        "/1.ts" => respond(s, "200 OK", "", &packets(100)),
        _ => respond(s, "500 Error", "", b""),
    });
    for (path, bytes, cause) in [("/nekad", 0, Cause::Down), ("/bryts", 18_800, Cause::Missing), ("/tyst", 18_800, Cause::Silent), ("/film", 18_800, Cause::Missing), ("/lista", 18_800, Cause::Down)] {
        let before = server.requests().len();
        let (count, error) = once(&server.url(path));
        assert_eq!((count, error.cause()), (bytes, cause), "{path}");
        assert_eq!(server.requests().len() - before, if path == "/lista" { 3 } else { 1 }, "{path}");
    }
    // The other protocols share the same path: RTMP that breaks, and RTSP that no one answers.
    let rtmp = Rtmp::new(&film(USUAL), How { speed: 1.0, breaks: vec![0.5], ..How::default() });
    assert!(once(&format!("rtmp://127.0.0.1:{}/a/b", rtmp.port)).0 > 1000 && rtmp.connections.load(Ordering::SeqCst) == 1);
    assert_eq!(once("rtsp://127.0.0.1:1/a").1.cause(), Cause::Down);
}

#[test]
fn hogst_sa_hog_bild() {
    let master = "#EXTM3U\n\
        #EXT-X-STREAM-INF:BANDWIDTH=9000000,RESOLUTION=3840x2160\n/2160/l\n#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080\n/1080/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720\n/720/l\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=640x360\n/360/l\n";
    let forms: String = [(2160, 9), (1080, 6), (720, 3), (360, 1)].map(|(h, b)| format!("<Representation id='{h}' height='{h}' bandwidth='{b}000000'/>")).concat();
    let mpd = format!("<MPD mediaPresentationDuration='PT2S'><Period><AdaptationSet contentType='video' mimeType='video/mp2t'>\
        <SegmentTemplate media='/$RepresentationID$/$Number$' duration='1'/>{forms}</AdaptationSet></Period></MPD>");
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/hls" => respond(s, "200 OK", "", master.as_bytes()),
        "/dash" => respond(s, "200 OK", "", mpd.as_bytes()),
        path if path.ends_with("/l") => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n1\n#EXTINF:1,\n2\n#EXT-X-ENDLIST\n"),
        _ => respond(s, "200 OK", "", &packets(20)),
    });
    for path in ["/hls", "/dash"] {
        for (max_height, max_bitrate, expected, right) in [
            (None, None, None, "/2160/"), (Some(1080), None, None, "/1080/"), (Some(1079), None, None, "/720/"), (Some(1080), Some(4_000_000), None, "/720/"),
            (Some(100), None, None, "/360/"), (Some(720), None, Some(100_000_000), "/720/"), (Some(1080), None, Some(1_500_000), "/360/"),
        ] {
            let before = server.requests().len();
            everything(&mut Feed::new(&server.url(path), Options { max_height, max_bitrate, expected, waits: 0.0, ..hasty() }).unwrap()).unwrap();
            let asked: Vec<String> = server.requests()[before + 1..].iter().map(|r| r.path.clone()).collect();
            assert!(!asked.is_empty() && asked.iter().all(|p| p.starts_with(right) || expected == Some(1_500_000)) && asked[0].starts_with(right), "{path} {max_height:?} {max_bitrate:?}: {asked:?}");
            assert!(max_height.is_none_or(|h| h < 1000 || !asked.iter().any(|p| p.starts_with("/2160/"))));
        }
    }
}

/// From Python: the error is visible, and what had arrived was played.
#[test]
#[cfg_attr(windows, ignore = "programmen körs av Linux under wine, och laddar ingen dll")]
fn fran_python() {
    const PROGRAM: &str = r#"
import sys, time
sys.path.insert(0, sys.argv[1])
import dopeplayer
p = dopeplayer.Player("null")
p.set("reconnect", "no"); p.set("max-height", 720)
p.open(sys.argv[2])
shown, end = 0, time.time() + 15
while p.error is None and time.time() < end: shown += p.wait_frame(20)
while not p.state.ended and time.time() < end: shown += p.wait_frame(20)
# The audio device "null" runs faster than the clock, so some pictures are not shown in time.
print("klart", shown, p.state.dropped, p.error)
assert p.error and shown + p.state.dropped >= 45 and p.state.reconnects == 0
"#;
    let source = Temp::with("vilja.ts", &super::common::ffmpeg(&["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2", "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "mpeg2video", "-c:a", "mp2", "-f", "mpegts"], &[]));
    let server = Server::single(move |_, s| {
        let _ = s.write_all(&[b"HTTP/1.1 200 OK\r\n\r\n", &source.read()[..]].concat());
        false
    });
    let output = std::process::Command::new("python3").args(["-c", PROGRAM, &format!("{}/python", env!("CARGO_MANIFEST_DIR")), &server.url("/a")]).env("DOPEPLAYER_LIB", super::common::library()).output().unwrap();
    let text = String::from_utf8_lossy(&[output.stdout, output.stderr].concat()).into_owned();
    println!("{text}");
    assert!(output.status.success() && server.connections() == 1, "{text}");
}

/// The main list only gives the bit rate. Then the height shows only in the segments, and that must be
/// enough.
#[test]
fn hogst_sa_hog_bild_utan_att_listan_sager_det() {
    const HEIGHTS: [(u32, u32); 4] = [(1080, 5_000_000), (720, 2_200_000), (480, 1_400_000), (360, 800_000)];
    // Three segments in TS and in fMP4 of each, as real picture.
    let mut files = std::collections::HashMap::new();
    for (height, _) in HEIGHTS {
        for (kind, more) in [("ts", &["-hls_segment_type", "mpegts"][..]), ("mp4", &["-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4"])] {
            let folder = Temp::new(&format!("hojd-{height}-{kind}"));
            std::fs::create_dir_all(&folder.0).unwrap();
            let (size, list) = (format!("testsrc2=size={}x{height}:rate=10:duration=3", height * 16 / 9 / 2 * 2), format!("{}/l", folder.0));
            let name = format!("{}/%d.bit", folder.0);
            super::common::ffmpeg(&[&["-f", "lavfi", "-i", &size, "-c:v", "libx264", "-preset", "ultrafast", "-g", "10", "-f", "hls", "-hls_time", "1", "-hls_playlist_type", "vod", "-hls_segment_filename", &name][..],
                more, &["-y", &list, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
            for entry in std::fs::read_dir(&folder.0).unwrap().map(|e| e.unwrap()) {
                files.insert(format!("/{kind}/{height}/{}", entry.file_name().to_str().unwrap()), std::fs::read(entry.path()).unwrap());
            }
            std::fs::remove_dir_all(&folder.0).unwrap();
        }
    }
    let all = std::sync::Arc::new(files);
    let files = all.clone();
    let server = Server::single(move |r, s| match r.path.rsplit_once('/').unwrap() {
        (kind, "m") => {
            let lines = HEIGHTS.map(|(h, b)| format!("#EXT-X-STREAM-INF:BANDWIDTH={b}\n{h}/l\n")).concat();
            assert!(kind == "/ts" || kind == "/mp4");
            respond(s, "200 OK", "", format!("#EXTM3U\n{lines}").as_bytes())
        }
        // A long film of the same three segments, for the one that needs time to go up in quality.
        (folder, "l") if r.head.contains("X-Lang") => {
            let init = if folder.starts_with("/mp4") { "#EXT-X-MAP:URI=\"init.mp4\"\n" } else { "" };
            let bits: String = (0..24).map(|n| format!("#EXTINF:1,\n{}.bit\n", n % 3)).collect();
            respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{init}{bits}#EXT-X-ENDLIST\n").as_bytes())
        }
        _ => match files.get(&r.path) {
            Some(data) => respond(s, "200 OK", "", data),
            None => respond(s, "404 Not Found", "", b""),
        },
    });
    for kind in ["ts", "mp4"] {
        // The limit, the variant that is to be played, and how many requests it may cost at most beyond that.
        for (most, right, extra) in [(None, 1080, 0), (Some(1080), 1080, 0), (Some(720), 720, 2), (Some(600), 480, 2), (Some(480), 480, 2), (Some(100), 360, 0)] {
            let before = server.requests().len();
            let (data, _) = everything(&mut Feed::new(&server.url(&format!("/{kind}/m")), Options { max_height: most, waits: 0.0, ..hasty() }).unwrap()).unwrap();
            let asked: Vec<String> = server.requests()[before..].iter().map(|r| r.path.clone()).collect();
            let own = |name: &str| all.get(&format!("/{kind}/{right}/{name}")).cloned().unwrap_or_default();
            let whole = [own("init.mp4"), own("0.bit"), own("1.bit"), own("2.bit")].concat();
            println!("{kind} {most:?}: {} frågor", asked.len());
            assert!(data == whole, "{kind} {most:?}: fel bild, {asked:?}");
            assert!(asked.len() <= if kind == "ts" { 5 } else { 6 } + extra, "{kind} {most:?}: {asked:?}");
        }
        // On the way up from the lightest it stops below the limit, and the one too high is tried once.
        let options = Options { max_height: Some(480), expected: Some(1), headers: vec![("X-Lang".into(), "1".into())], waits: 0.0, ..hasty() };
        let before = server.requests().len();
        let mut feed = Feed::new(&server.url(&format!("/{kind}/m")), options).unwrap();
        let (mut part, mut bit, mut heights) = (vec![0; 64 << 10], Vec::new(), Vec::new());
        loop {
            match feed.read(&mut part).unwrap() {
                Chunk::Data(count) => bit.extend_from_slice(&part[..count]),
                Chunk::Segment => {
                    let whole = HEIGHTS.iter().find(|(h, _)| (0..3).any(|n| {
                        let (own, init) = (|name: &str| all.get(&format!("/{kind}/{h}/{name}")).cloned().unwrap_or_default(), "init.mp4");
                        let body = own(&format!("{n}.bit"));
                        // After a switch the new header must come, although it has the same name.
                        kind == "ts" && bit == body || heights.last() == Some(h) && bit == body || bit == [own(init), body].concat()
                    }));
                    heights.push(whole.expect("en bit som inte hör till någon variant, eller fel huvud").0);
                    bit.clear();
                }
                Chunk::End => break,
                _ => {}
            }
        }
        heights.dedup();
        let tried = server.requests()[before..].iter().filter(|r| r.path.ends_with("/720/l")).count();
        println!("{kind} uppåt: {heights:?}, 720 provades {tried} gång");
        assert!(heights == [360, 480] && tried == 1, "{kind}: {heights:?} {tried}");
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}
