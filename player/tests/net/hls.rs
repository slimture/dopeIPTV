//! HLS: files that ffmpeg has made, and live streams that the server makes up.
use super::common::{Temp, ffmpeg};
use super::server::{Request, Server, file, respond};
use super::{everything, hasty, packets};
use dopeplayer::net::{Cause, Chunk, Feed, Options};
use std::collections::HashMap;
use std::io::Write;
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

type Files = Arc<HashMap<String, Vec<u8>>>;

pub const KEY: &[u8; 16] = b"en nyckel, 16 b!";

/// Eight seconds of film, divided in six ways.
static FILM: LazyLock<Files> = LazyLock::new(|| {
    let folder = Temp::new("hls");
    let film = ffmpeg(
        &["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=8", "-f", "lavfi", "-i", "sine=duration=8", "-g", "25",
            "-c:v", "mpeg2video", "-c:a", "mp2", "-f", "mpegts"],
        &[],
    );
    let mut files = HashMap::new();
    for (name, extra) in [
        ("vanlig", &[][..]), ("ett", &["-hls_flags", "single_file"]), ("last", &["-hls_key_info_file", "INFO"]),
        ("iv", &["-hls_key_info_file", "INFO-IV"]), ("mp4", &["-hls_segment_type", "fmp4", "-c:v", "mpeg4", "-g", "50", "-c:a", "aac"]),
        ("mp4-ett", &["-hls_segment_type", "fmp4", "-hls_flags", "single_file", "-c:a", "aac"]),
    ] {
        let to = format!("{}/{name}", folder.0);
        std::fs::create_dir_all(&to).unwrap();
        std::fs::write(format!("{to}/nyckel"), KEY).unwrap();
        std::fs::write(format!("{to}/info"), format!("nyckel?hemlig=1\n{to}/nyckel\n")).unwrap();
        std::fs::write(format!("{to}/info-iv"), format!("nyckel\n{to}/nyckel\n00112233445566778899aabbccddeeff\n")).unwrap();
        let extra: Vec<String> = extra
            .iter()
            .map(|e| e.replace("INFO-IV", &format!("{to}/info-iv")).replace("INFO", &format!("{to}/info")))
            .collect();
        let mut args = vec!["-i", "pipe:0", "-c", "copy", "-start_number", "3"];
        args.extend(extra.iter().map(String::as_str));
        let list = format!("{to}/lista.m3u8");
        args.extend(["-hls_time", "2", "-hls_list_size", "0", "-f", "hls", &list]);
        args.push("-y");
        // `ffmpeg` adds pipe:1, which must not be here.
        let mut child = Command::new("ffmpeg")
            .args(["-hide_banner", "-loglevel", "error"])
            .args(&args)
            .stdin(std::process::Stdio::piped())
            .spawn()
            .unwrap();
        child.stdin.take().unwrap().write_all(&film).unwrap();
        assert!(child.wait().unwrap().success(), "{name}");
        for entry in std::fs::read_dir(&to).unwrap() {
            let path = entry.unwrap().path();
            let key = format!("/{name}/{}", path.file_name().unwrap().to_str().unwrap());
            files.insert(key, std::fs::read(&path).unwrap());
        }
    }
    std::fs::remove_dir_all(&folder.0).unwrap();
    Arc::new(files)
});

fn give(files: &Files, r: &Request, s: &mut std::net::TcpStream) -> bool {
    match files.get(r.path.split('?').next().unwrap()) {
        Some(data) => file(r, s, data),
        None => respond(s, "404 Not Found", "", b""),
    }
}

fn hex(data: &[u8]) -> String {
    data.iter().map(|b| format!("{b:02x}")).collect()
}

/// Encrypts or decrypts with the program openssl.
pub fn openssl(way: &str, iv: &str, data: &[u8]) -> Vec<u8> {
    // The tests run at the same time, so each gets its own file.
    static COUNT: AtomicUsize = AtomicUsize::new(0);
    let file = Temp::with(&format!("last-{}", COUNT.fetch_add(1, Ordering::Relaxed)), data);
    let args = ["enc", way, "-aes-128-cbc", "-K", &hex(KEY), "-iv", iv, "-in", &file.0];
    let output = Command::new("openssl").args(args).output().unwrap();
    assert!(output.status.success());
    output.stdout
}

/// The segments in order, as openssl decrypts them.
fn reference(name: &str) -> Vec<u8> {
    let list = String::from_utf8(FILM[&format!("/{name}/lista.m3u8")].clone()).unwrap();
    let mut out = FILM.get(&format!("/{name}/init.mp4")).cloned().unwrap_or_default();
    let mut iv = None;
    for line in list.lines() {
        if let Some((_, value)) = line.split_once("IV=0x") {
            iv = Some(value);
        }
        if !line.starts_with('#') {
            let data = &FILM[&format!("/{name}/{line}")];
            out.extend(iv.map_or(data.clone(), |iv| openssl("-d", iv, data)));
        }
    }
    out
}

#[test]
fn filmer_fran_ffmpeg() {
    LazyLock::force(&FILM);
    let server = Server::single(|r, s| give(&FILM, r, s));
    for name in ["vanlig", "ett", "last", "iv", "mp4", "mp4-ett"] {
        let mut feed = Feed::new(&server.url(&format!("/{name}/lista.m3u8")), hasty()).unwrap();
        let (data, events) = everything(&mut feed).unwrap();
        let expected = match name {
            "ett" => FILM["/ett/lista.ts"].clone(),
            // Everything in one file, with the header first and one part per segment. The index at the end belongs
            // to none.
            "mp4-ett" => {
                let file = &FILM["/mp4-ett/lista.m4s"];
                let index = file.windows(4).rposition(|w| w == b"mfra").map_or(file.len(), |at| at - 4);
                file[..index].to_vec()
            }
            _ => reference(name),
        };
        assert!(data == expected, "{name}: {} mot {}", data.len(), expected.len());
        assert_eq!((events[0], events.len()), (Chunk::At(0), 5), "{name}: {events:?}");
        assert!((feed.duration().unwrap() - 8 * 90_000).abs() < 9000, "{name}: {:?}", feed.duration());
        // Seek to the middle of the film: the right segment, and everything after it.
        feed.seek_time(5 * 90_000);
        let (rest, events) = everything(&mut feed).unwrap();
        let Chunk::At(at) = events[0] else { panic!() };
        assert!((at - 4 * 90_000).abs() < 9000, "{at}");
        assert!(data.ends_with(&rest) && rest.len() < data.len() * 2 / 3 && rest.len() > data.len() / 3);
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
    println!("{} frågor på {} förbindelser", server.requests().len(), server.connections());
    assert!(reference("last") == reference("vanlig") && reference("iv") == reference("vanlig"));
}

#[test]
fn utan_iv_galler_bitens_nummer() {
    LazyLock::force(&FILM); // Takes time to make, and the server must answer fast.
    let server = Server::single(|r, s| {
        let list = String::from_utf8(FILM["/vanlig/lista.m3u8"].clone()).unwrap();
        let name = r.path.strip_prefix("/vanlig/").unwrap();
        if name == "lista.m3u8" {
            let key = "#EXT-X-KEY:METHOD=AES-128,URI=\"nyckel\"\n#EXTINF";
            return respond(s, "200 OK", "", list.replacen("#EXTINF", key, 1).as_bytes());
        }
        // The first segment has number 3.
        match list.lines().filter(|l| !l.starts_with('#')).position(|l| l == name) {
            Some(at) => respond(s, "200 OK", "", &openssl("-e", &format!("{:032x}", at + 3), &FILM[&r.path])),
            None => give(&FILM, r, s),
        }
    });
    let mut feed = Feed::new(&server.url("/vanlig/lista.m3u8"), hasty()).unwrap();
    assert!(everything(&mut feed).unwrap().0 == reference("vanlig"));
}

#[test]
fn en_bit_som_bryts_fortsatter_pa_samma_byte() {
    LazyLock::force(&FILM); // Takes time to make, and the server must answer fast.
    for name in ["vanlig", "last"] {
        let broken = Mutex::new(HashMap::new());
        let server = Server::single(move |r, s| {
            let data = FILM.get(r.path.split('?').next().unwrap()).unwrap();
            let times = broken.lock().unwrap().entry(r.path.clone()).and_modify(|n| *n += 1).or_insert(0).to_owned();
            if times == 0 && r.path.ends_with(".ts") {
                s.write_all(format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", data.len()).as_bytes()).unwrap();
                s.write_all(&data[..data.len() / 2]).unwrap();
                return false;
            }
            respond(s, "200 OK", "", data)
        });
        let options = Options { waits: 0.01, ..hasty() };
        let mut feed = Feed::new(&server.url(&format!("/{name}/lista.m3u8")), options).unwrap();
        let (data, events) = everything(&mut feed).unwrap();
        assert!(data == reference(name), "{name}");
        assert!(!events.contains(&Chunk::Skipped) && !events.contains(&Chunk::Lost), "{events:?}");
        assert_eq!((server.most_open(), server.refused()), (1, 0));
    }
}

/// Segment number `n` in a made-up live stream.
fn piece(n: u64) -> Vec<u8> {
    let mut data = packets(20);
    data.iter_mut().skip(12).step_by(188).for_each(|b| *b = n as u8);
    data
}

fn numbers(data: &[u8]) -> Vec<u8> {
    let mut numbers: Vec<u8> = data.chunks_exact(188).map(|p| p[12]).collect();
    numbers.dedup();
    numbers
}

/// A list of the segments `range`, one second long.
fn list(range: std::ops::Range<u64>, more: &str) -> String {
    let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{}\n", range.start);
    range.for_each(|n| text += &format!("#EXTINF:1.0,\n{n}.ts\n"));
    text + more
}

fn number(path: &str) -> u64 {
    path.trim_matches(|c: char| !c.is_ascii_digit()).parse().unwrap()
}

#[test]
fn direktsant_fran_slutet_av_listan() {
    let begun = Instant::now();
    let server = Server::single(move |r, s| {
        if r.path == "/tv" {
            return respond(s, "302 Found", "Location: /a/lista.m3u8?token=1\r\n", b"");
        }
        if r.path.starts_with("/a/lista") {
            let end = 100 + begun.elapsed().as_secs();
            let ended = if end >= 105 { "#EXT-X-ENDLIST\n" } else { "" };
            return respond(s, "200 OK", "", list(end - 6..end.min(105), ended).as_bytes());
        }
        // A segment that never exists.
        if number(&r.path) == 101 { respond(s, "404 Not Found", "", b"") } else { respond(s, "200 OK", "", &piece(number(&r.path))) }
    });
    let options = Options { waits: 0.1, ..hasty() };
    let mut feed = Feed::new(&server.url("/tv"), options).unwrap();
    let mut data = vec![0; 188];
    let start = Instant::now();
    while !matches!(feed.read(&mut data).unwrap(), Chunk::Data(188)) {}
    println!("första data efter {:?}", start.elapsed());
    assert!(start.elapsed() < Duration::from_millis(200));
    assert_eq!(feed.duration(), None);
    let (rest, events) = everything(&mut feed).unwrap();
    data.extend(rest);
    // Three target durations from the end: 97, 98 and 99 exist already.
    assert_eq!(numbers(&data), [97, 98, 99, 100, 102, 103, 104]);
    assert_eq!(events.iter().filter(|e| **e == Chunk::Skipped).count(), 1, "{events:?}");
    let requests = server.requests();
    let lists: Vec<Instant> = requests.iter().filter(|r| r.path.contains("lista")).map(|r| r.time).collect();
    let waits: Vec<u128> = lists.windows(2).map(|w| (w[1] - w[0]).as_millis()).collect();
    println!("mellan listorna: {waits:?} ms, {} förbindelser", server.connections());
    // Never more often than half a target duration, except when a segment is missing.
    assert!(waits.iter().filter(|w| **w < 490).count() <= 3, "{waits:?}");
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// Without a player, as in a recording. Segments in the middle of the list that are gone are skipped,
/// and everything that answers 404 for a while but then exists is included, in order and once.
#[test]
fn bitar_som_ar_borta_och_bitar_som_kommer_tillbaka() {
    type Gone = fn(u64, f64) -> bool;
    let cases: [(&str, Gone, Vec<u8>, usize); 2] = [
        ("borta", |n, _| matches!(n, 9 | 10 | 11 | 20), (7..9).chain(12..20).chain(21..26).collect(), 2),
        ("borta en stund", |_, time| (1.0..3.0).contains(&time), (7..26).collect(), 0),
    ];
    for (name, gone, right, holes) in cases {
        let begun = Instant::now();
        let server = Server::single(move |r, s| {
            let time = begun.elapsed().as_secs_f64();
            if r.path == "/l" {
                let end = 10 + (2.0 * time) as u64;
                let ended = if end >= 26 { "#EXT-X-ENDLIST\n" } else { "" };
                return respond(s, "200 OK", "", list(end - 8..end.min(26), ended).as_bytes());
            }
            let n = number(&r.path);
            if gone(n, time) { respond(s, "404 Not Found", "", b"") } else { respond(s, "200 OK", "", &piece(n)) }
        });
        let mut feed = Feed::new(&server.url("/l"), Options { waits: 0.2, ..hasty() }).unwrap();
        let (data, events) = everything(&mut feed).unwrap();
        let asked = server.requests().iter().filter(|r| r.path != "/l").count();
        println!("{name}: {:?}, {asked} frågor efter bitar, {events:?}", numbers(&data));
        assert_eq!((numbers(&data), events.iter().filter(|e| **e == Chunk::Skipped).count()), (right, holes), "{name}");
        assert_eq!((server.most_open(), server.refused()), (1, 0));
    }
}

#[test]
fn servern_borjar_om_och_lagger_sig_efter() {
    let asked = Mutex::new(0);
    let server = Server::single(move |r, s| {
        if r.path != "/l" {
            return respond(s, "200 OK", "", &piece(number(&r.path)));
        }
        let mut asked = asked.lock().unwrap();
        *asked += 1;
        let text = match *asked {
            1 => list(50..53, ""),
            2 => list(49..52, ""), // An old copy.
            3 => list(51..54, ""),
            4 => list(0..2, ""), // Restarted.
            5 => return respond(s, "500 Oj", "", b""),
            _ => list(1..3, "#EXT-X-DISCONTINUITY\n#EXTINF:1,\n3.ts\n#EXT-X-ENDLIST\n"),
        };
        respond(s, "200 OK", "", text.as_bytes())
    });
    let mut feed = Feed::new(&server.url("/l"), Options { waits: 0.1, ..hasty() }).unwrap();
    let (data, events) = everything(&mut feed).unwrap();
    assert_eq!(numbers(&data), [50, 51, 52, 53, 0, 1, 2, 3]);
    let breaks: Vec<Chunk> = events.into_iter().filter(|e| !matches!(e, Chunk::Segment | Chunk::At(_))).collect();
    assert_eq!(breaks, [Chunk::Skipped, Chunk::New]);
}

/// If the server refuses a segment in a film with 502 it gets a few attempts. If that does not work
/// either the film continues with the next one, but if the server is gone entirely the film stops where
/// it broke.
#[test]
fn en_nekad_bit_stoppar_inte_filmen() {
    let count = Arc::new(Mutex::new(HashMap::<String, usize>::new()));
    let server = Server::single(move |r, s| {
        if r.path.ends_with("/l") {
            return respond(s, "200 OK", "", list(0..9, "#EXT-X-ENDLIST\n").as_bytes());
        }
        let n = number(&r.path);
        let tries = { let mut c = count.lock().unwrap(); let t = c.entry(r.path.clone()).or_default(); *t += 1; *t };
        match (&r.path[..3], n) {
            // A gap, and an error that passes.
            ("/a/", 3) => respond(s, "502 Bad Gateway", "", b""),
            ("/a/", 5) if tries < 4 => respond(s, "503 Service Unavailable", "", b""),
            ("/b/", 3 | 4) => respond(s, "403 Forbidden", "", b""),
            ("/c/", 4..) => respond(s, "502 Bad Gateway", "", b""),
            _ => respond(s, "200 OK", "", &piece(n)),
        }
    });
    let options = || Options { waits: 0.02, ..hasty() };
    for (path, right) in [("/a/l", vec![0, 1, 2, 4, 5, 6, 7, 8]), ("/b/l", vec![0, 1, 2, 5, 6, 7, 8])] {
        let mut feed = Feed::new(&server.url(path), options()).unwrap();
        let (data, events) = everything(&mut feed).unwrap();
        assert_eq!(numbers(&data), right, "{path}");
        assert_eq!(events.iter().filter(|e| **e == Chunk::Skipped).count(), 9 - right.len(), "{path} {events:?}");
    }
    let mut feed = Feed::new(&server.url("/c/l"), options()).unwrap();
    let (mut data, mut part) = (Vec::new(), vec![0; 64 << 10]);
    let error = loop {
        match feed.read(&mut part) {
            Ok(Chunk::Data(n)) => data.extend_from_slice(&part[..n]),
            Ok(Chunk::End) => panic!("filmen tog slut fast servern var borta"),
            Ok(_) => {}
            Err(error) => break error,
        }
    };
    assert_eq!((numbers(&data), error.cause()), (vec![0, 1, 2, 3], Cause::Down));
    let asked = |path: &str| server.requests().iter().filter(|r| r.path == path).count();
    println!("frågor: {} {} {} | {} {} {}", asked("/a/3.ts"), asked("/a/5.ts"), asked("/b/3.ts"), asked("/c/4.ts"), asked("/c/5.ts"), asked("/c/6.ts"));
    assert!(asked("/a/3.ts") == 5 && asked("/a/5.ts") == 4 && asked("/b/3.ts") == 2 && asked("/c/7.ts") == 0);
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

#[test]
fn hoppar_fram_nar_bitarna_har_forsvunnit() {
    // Someone pauses so long that the list has moved on.
    let begun = Instant::now();
    let server = Server::single(move |r, s| {
        let end = 20 + begun.elapsed().as_millis() as u64 / 200;
        if r.path == "/l" {
            return respond(s, "200 OK", "", list(end - 4..end, "").as_bytes());
        }
        let n = number(&r.path);
        if n + 4 < end { respond(s, "404 Not Found", "", b"") } else { respond(s, "200 OK", "", &piece(n)) }
    });
    let mut feed = Feed::new(&server.url("/l"), Options { waits: 0.05, ..hasty() }).unwrap();
    let mut part = vec![0; 64 << 10];
    while !matches!(feed.read(&mut part).unwrap(), Chunk::Data(_)) {}
    std::thread::sleep(Duration::from_secs(3));
    let start = Instant::now();
    loop {
        match feed.read(&mut part).unwrap() {
            Chunk::Skipped => break,
            Chunk::Nothing => {}
            other => assert!(start.elapsed() < Duration::from_secs(3), "{other:?}"),
        }
    }
    let Chunk::Data(_) = feed.read(&mut part).unwrap() else { panic!() };
    println!("hoppade till {} efter {:?}", part[12], start.elapsed());
    assert!(part[12] >= 32);
}

#[test]
fn valet_av_variant() {
    let master = "#EXTM3U\n\
        #EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",URI=\"ljud.m3u8\"\n\
        #EXT-X-STREAM-INF:BANDWIDTH=9000000,AUDIO=\"a\"\n/1/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=8000000,AUDIO=\"a\",CODECS=\"hvc1.2.4.L153.B0,mp4a.40.2\"\n/2/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=20000000,CODECS=\"dvh1.05.06,mp4a.40.2\"\n/8/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=30000000,CODECS=\"hvc1.9.10.L153,mp4a.40.2\"\n/9/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=3000000,CODECS=\"avc1.4d401f,mp4a.40.2\"\n/3/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=6000000,CODECS=\"avc1.640028,mp4a.40.2\"\n/4/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=1000000\n/5/l\n";
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/master" => respond(s, "200 OK", "", master.as_bytes()),
        // The list with the sound does not exist, and the next variant is without a picture.
        "/utan-ljud" => {
            let media = "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",URI=\"/4/l\"\n";
            let text = format!("{media}#EXT-X-STREAM-INF:BANDWIDTH=9,AUDIO=\"a\"\n/3/l\n#EXT-X-STREAM-INF:BANDWIDTH=5,CODECS=\"mp4a.40.2\"\n/2/l\n");
            respond(s, "200 OK", "", text.as_bytes())
        }
        "/4/l" => respond(s, "404 Not Found", "", b""),
        "/ljud.m3u8" => respond(s, "200 OK", "", list(1..2, "#EXT-X-ENDLIST\n").replace("1.ts", "/7/1.ts").as_bytes()),
        path if path.ends_with("/l") => respond(s, "200 OK", "", list(1..2, "#EXT-X-ENDLIST\n").as_bytes()),
        path => respond(s, "200 OK", "", &piece(u64::from(path.as_bytes()[1] - b'0'))),
    });
    let choice = |path, max_bitrate| {
        let mut feed = Feed::new(&server.url(path), Options { max_bitrate, ..hasty() }).unwrap();
        numbers(&everything(&mut feed).unwrap().0)
    };
    // The best that can be shown, with its sound first: HEVC goes further than H.264, and Dolby Vision
    // profile 5 works, but screen content we cannot do.
    assert_eq!(choice("/master", None), [8]);
    assert_eq!(choice("/master", Some(19_000_000)), [7, 2]);
    // The best below the limit does not exist, so the next of those we can probably play.
    assert_eq!(choice("/master", Some(7_000_000)), [3]);
    assert_eq!(choice("/master", Some(2_000_000)), [5]);
    assert_eq!(choice("/master", Some(1000)), [5], "hellre den lättaste än ingen");
    assert_eq!(choice("/utan-ljud", None), [2]);
    // Without a picture: the sound's own list, or what works when it is missing.
    let blind = |path| numbers(&everything(&mut Feed::new(&server.url(path), Options { only_sound: true, ..hasty() }).unwrap()).unwrap().0);
    assert_eq!((blind("/master"), blind("/utan-ljud")), (vec![7], vec![2]));
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// The log tells a playlist that is missing from one whose pieces are missing.
#[test]
fn felet_sager_om_det_var_listan_eller_en_bit() {
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/bitar" => respond(s, "200 OK", "", list(1..4, "#EXT-X-ENDLIST\n").as_bytes()),
        _ => respond(s, "404 Not Found", "", b""),
    });
    let error = |path| match Feed::new(&server.url(path), hasty()) {
        Ok(mut feed) => everything(&mut feed).unwrap_err(),
        Err(error) => error,
    };
    let (none, pieces) = (error("/ingen"), error("/bitar"));
    assert!(none.to_string().ends_with(": the server answered 404"), "{none}");
    assert!(pieces.to_string().ends_with(": the server answered 404 for a piece of the stream"), "{pieces}");
    assert_eq!(none.cause(), pieces.cause());
}

#[test]
fn tar_en_lattare_variant_nar_natet_ar_langsamt() {
    let master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000\n/tung/l\n#EXT-X-STREAM-INF:BANDWIDTH=100000\n/latt/l\n";
    let server = Server::single(move |r, s| {
        if r.path == "/m" {
            return respond(s, "200 OK", "", master.as_bytes());
        }
        let heavy = r.path.starts_with("/tung");
        if r.path.ends_with("/l") {
            let text = list(1..7, "#EXT-X-ENDLIST\n").replace("TION:1", "TION:0.1").replace("INF:1.0", "INF:0.1");
            return respond(s, "200 OK", "", text.as_bytes());
        }
        let data = piece(number(&r.path) + if heavy { 100 } else { 0 });
        s.write_all(format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", data.len()).as_bytes()).unwrap();
        for part in data.chunks(1000) {
            std::thread::sleep(Duration::from_millis(if heavy { 60 } else { 5 }));
            if s.write_all(part).is_err() {
                return false;
            }
        }
        true
    });
    let mut feed = Feed::new(&server.url("/m"), hasty()).unwrap();
    let (data, events) = everything(&mut feed).unwrap();
    assert_eq!(numbers(&data), [101, 102, 3, 4, 5, 6]);
    assert_eq!(events.iter().filter(|e| **e == Chunk::New).count(), 1);
}

#[test]
fn tar_en_mindre_bild_nar_datorn_inte_hinner() {
    let master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000,RESOLUTION=3840x2160,CODECS=\"hvc1.2.4.L153\"\n/1/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=300000,RESOLUTION=3840x2160,CODECS=\"hvc1.2.4.L153\"\n/2/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=200000,RESOLUTION=1920x1080,CODECS=\"avc1.640028\"\n/3/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=150000,RESOLUTION=1920x1080,CODECS=\"hvc1.1.6.L120\"\n/4/l\n\
        #EXT-X-STREAM-INF:BANDWIDTH=100000,RESOLUTION=1280x720,CODECS=\"avc1.64001f\"\n/5/l\n";
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/m" => respond(s, "200 OK", "", master.as_bytes()),
        path if path.ends_with("/l") => respond(s, "200 OK", "", list(1..9, "#EXT-X-ENDLIST\n").as_bytes()),
        path => respond(s, "200 OK", "", &piece(u64::from(path.as_bytes()[1] - b'0') * 10 + number(&path[3..]))),
    });
    let mut feed = Feed::new(&server.url("/m"), hasty()).unwrap();
    let (mut data, mut part, mut pieces) = (Vec::new(), vec![0; 64 << 10], 0);
    loop {
        match feed.read(&mut part).unwrap() {
            Chunk::Data(count) => data.extend_from_slice(&part[..count]),
            Chunk::Segment => {
                pieces += 1;
                match pieces {
                    2 => feed.lighten(2160),
                    // The picture on the screen is still from the previous variant.
                    4 => feed.lighten(2160),
                    5 => feed.lighten(1080),
                    // There is no smaller one.
                    7 => feed.lighten(720),
                    _ => {}
                }
            }
            Chunk::End => break,
            _ => {}
        }
    }
    // HEVC at 150 counts as H.264 at 225, so before the one at 200.
    assert_eq!(numbers(&data), [11, 12, 13, 44, 45, 46, 57, 58]);
}

#[test]
fn fel_nyckel_och_fel_innehall() {
    LazyLock::force(&FILM); // Takes time to make, and the server must answer fast.
    let server = Server::new(|r, s| match r.path.as_str() {
        "/last/nyckel?hemlig=1" => respond(s, "200 OK", "", b"fel nyckel, 16 b"),
        "/kort/nyckel" => respond(s, "200 OK", "", b"kort"),
        "/kort/l" => {
            let text = "#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"nyckel\"\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n";
            respond(s, "200 OK", "", text.as_bytes())
        }
        "/annat/l" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,KEYFORMAT=\"com.x\",URI=\"skd://x\"\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n"),
        "/nekad/l" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI=\"nyckel\"\n#EXTINF:1,\na.ts\n#EXT-X-ENDLIST\n"),
        "/nekad/nyckel" => respond(s, "403 Forbidden", "", b""),
        "/ljud" => respond(s, "200 OK", "", b"#EXTM3U\n#EXTINF:1,\na.aac\n#EXT-X-ENDLIST\n"),
        "/a.aac" => respond(s, "200 OK", "", b"<html>utloggad</html>"),
        _ => give(&FILM, r, s),
    });
    for (path, why, cause) in [("/last/lista.m3u8", "the key does not fit", Cause::Key), ("/kort/l", "the key", Cause::Key), ("/ljud", "neither picture", Cause::Format), ("/annat/l", "copy protection", Cause::Key), ("/nekad/l", "403", Cause::Key)] {
        let mut feed = Feed::new(&server.url(path), Options { waits: 0.01, ..hasty() }).unwrap();
        let error = everything(&mut feed).unwrap_err();
        assert!(error.to_string().contains(why) && error.cause() == cause, "{error} {:?}", error.cause());
    }
}

/// Everything that came on each lane, and in which order it happened.
fn lanes(feed: &mut Feed) -> ([Vec<u8>; 2], Vec<String>) {
    let (mut data, mut order, mut at) = ([Vec::new(), Vec::new()], Vec::new(), 0);
    let mut part = vec![0; 64 << 10];
    loop {
        match feed.read(&mut part).unwrap() {
            Chunk::Data(count) => {
                data[at].extend_from_slice(&part[..count]);
                order.push(format!("{at}:{}", part[12]));
            }
            Chunk::Lane(lane) => at = lane,
            Chunk::Segment | Chunk::Nothing => {}
            Chunk::End => return (data, order),
            other => order.push(format!("{other:?}")),
        }
    }
}

const TWO: &str = "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",URI=\"ljud\"\n#EXT-X-STREAM-INF:BANDWIDTH=9,AUDIO=\"a\"\nbild\n";

#[test]
fn ljudet_for_sig_pa_samma_forbindelse() {
    // Picture in segments of two seconds, sound in three, with a discontinuity at six and a new header
    // there.
    let server = Server::single(|r, s| {
        let list = |step: usize, name: &str| {
            let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:3\n#EXT-X-MAP:URI=\"{name}/90\"\n");
            for n in (0..12).step_by(step) {
                if n == 6 {
                    text += &format!("#EXT-X-DISCONTINUITY\n#EXT-X-MAP:URI=\"{name}/91\"\n");
                }
                text += &format!("#EXTINF:{step},\n{name}/{n}\n");
            }
            text + "#EXT-X-ENDLIST\n"
        };
        match r.path.as_str() {
            "/m" => respond(s, "200 OK", "", TWO.as_bytes()),
            "/bild" => respond(s, "200 OK", "", list(2, "b").as_bytes()),
            "/ljud" => respond(s, "200 OK", "", list(3, "l").as_bytes()),
            "/m2" => respond(s, "200 OK", "", TWO.replace("ljud", "ljud2").as_bytes()),
            "/ljud2" => respond(s, "200 OK", "", list(3, "l").replace("INF:3", "INF:3.02").as_bytes()),
            path => respond(s, "200 OK", "", &piece(number(path) + if path.starts_with("/l") { 100 } else { 0 })),
        }
    });
    let mut feed = Feed::new(&server.url("/m"), hasty()).unwrap();
    let (data, order) = lanes(&mut feed);
    assert_eq!(numbers(&data[0]), [90, 0, 2, 4, 91, 6, 8, 10]);
    assert_eq!(numbers(&data[1]), [190, 100, 103, 191, 106, 109]);
    // The one furthest behind is fetched, and the discontinuity is reported once when both are there.
    let want = "At(0) 1:190 1:100 0:90 0:0 0:2 1:103 0:4 New 1:191 1:106 0:91 0:6 0:8 1:109 0:10";
    assert_eq!(order.join(" "), want);
    assert_eq!(feed.duration(), Some(12 * 90_000));
    // The seek starts where the earliest of the segments does. The header is already delivered.
    feed.seek_time(8 * 90_000 + 5);
    assert_eq!(lanes(&mut feed).1.join(" "), "At(540000) 1:106 0:8 1:109 0:10");
    feed.seek_time(5 * 90_000);
    let want = "At(270000) 1:190 1:103 0:90 0:4 New 1:191 1:106 0:91 0:6 0:8 1:109 0:10";
    assert_eq!(lanes(&mut feed).1.join(" "), want);
    // The segments of the sound are slightly longer, so at the seek only the picture lies after the
    // discontinuity. It waits for the sound. Header 91 is already delivered.
    let mut feed = Feed::new(&server.url("/m2"), hasty()).unwrap();
    lanes(&mut feed);
    feed.seek_time(7 * 90_000);
    assert_eq!(lanes(&mut feed).1.join(" "), "At(271800) 1:190 1:103 New 0:6 1:191 1:106 0:8 1:109 0:10");
    assert_eq!((server.most_open(), server.refused()), (1, 0));
    println!("{} frågor på {} förbindelser", server.requests().len(), server.connections());
}

#[test]
fn direktsant_med_ljudet_for_sig() {
    // The same live stream with clock times, with the same numbers, and with only the end in common.
    std::thread::scope(|scope| {
        for way in ["klockslag", "nummer", "slutet"] {
            scope.spawn(move || {
                let begun = Instant::now();
                let server = Server::single(move |r, s| {
                    if r.path == "/m" {
                        return respond(s, "200 OK", "", TWO.as_bytes());
                    }
                    let sound = r.path == "/ljud";
                    if sound || r.path == "/bild" {
                        let end = (10 + begun.elapsed().as_secs()).min(14);
                        let ended = if end == 14 { "#EXT-X-ENDLIST\n" } else { "" };
                        let mut text = list(end - 6..end, ended);
                        if way == "klockslag" {
                            let time = format!("#EXT-X-PROGRAM-DATE-TIME:2026-12-24T15:00:{:02}Z\n#EXTINF", end - 6);
                            text = text.replacen("#EXTINF", &time, 1);
                        }
                        // The numbers of the sound are different, and in the `slutet` case also how far back the list reaches.
                        if sound && way != "nummer" {
                            text = text.replace(&format!("SEQUENCE:{}", end - 6), &format!("SEQUENCE:{}", end + 700));
                        }
                        return respond(s, "200 OK", "", text.replace(".ts", if sound { ".l" } else { ".ts" }).as_bytes());
                    }
                    respond(s, "200 OK", "", &piece(number(&r.path) + if r.path.ends_with('l') { 100 } else { 0 }))
                });
                let mut feed = Feed::new(&server.url("/m"), hasty()).unwrap();
                let start = Instant::now();
                let ([picture, sound], order) = lanes(&mut feed);
                assert_eq!(numbers(&picture), [7, 8, 9, 10, 11, 12, 13], "{way} {order:?}");
                let first = if way == "slutet" { 106 } else { 107 };
                assert_eq!(numbers(&sound), (first..=113).collect::<Vec<u8>>(), "{way} {order:?}");
                // They keep together: never more than two segments apart.
                let mut last = [6i32, 6];
                for item in order.iter().filter(|o| !o.starts_with("At")) {
                    let (lane, number) = item.split_once(':').unwrap();
                    let lane: usize = lane.parse().unwrap();
                    last[lane] = number.parse::<i32>().unwrap() - 100 * lane as i32;
                    assert!((last[0] - last[1]).abs() <= 2, "{way} {order:?}");
                }
                assert!(start.elapsed() < Duration::from_secs(6), "{way} {:?}", start.elapsed());
                assert_eq!((server.most_open(), server.refused()), (1, 0));
                println!("{way}: {} frågor på {} förbindelser", server.requests().len(), server.connections());
            });
        }
    });
}

/// Segments that are missing, break and have keys, in the separate sound.
#[test]
fn ljudet_for_sig_med_fel_pa_vagen() {
    let times = Mutex::new(HashMap::new());
    let server = Server::single(move |r, s| {
        let nth = *times.lock().unwrap().entry(r.path.clone()).and_modify(|n| *n += 1).or_insert(0);
        let key = "#EXT-X-KEY:METHOD=AES-128,URI=\"nyckel\",IV=0x00000000000000000000000000000007\n#EXT-X-MAP:URI=\"150.l\"\n#EXTINF";
        let iv = format!("{:032x}", 7);
        match r.path.as_str() {
            "/m" => respond(s, "200 OK", "", TWO.as_bytes()),
            "/bild" => respond(s, "200 OK", "", list(0..6, "#EXT-X-ENDLIST\n").as_bytes()),
            "/ljud" => respond(s, "200 OK", "", list(0..6, "#EXT-X-ENDLIST\n").replace(".ts", ".l").replacen("#EXTINF", key, 1).as_bytes()),
            "/nyckel" => respond(s, "200 OK", "", KEY),
            // The header answers with an error once, and number two breaks midway.
            "/150.l" if nth == 0 => respond(s, "503 Vänta", "", b""),
            path if path.ends_with(".l") => {
                let data = openssl("-e", &iv, &piece(number(path) + if path == "/150.l" { 0 } else { 100 }));
                if path == "/2.l" && nth == 0 {
                    s.write_all(format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", data.len()).as_bytes()).unwrap();
                    s.write_all(&data[..data.len() / 2]).unwrap();
                    return false;
                }
                respond(s, "200 OK", "", &data)
            }
            path => respond(s, "200 OK", "", &piece(number(path))),
        }
    });
    let mut feed = Feed::new(&server.url("/m"), Options { waits: 0.01, ..hasty() }).unwrap();
    let ([picture, sound], order) = lanes(&mut feed);
    assert!(picture == (0..6).flat_map(piece).collect::<Vec<_>>());
    assert!(sound == [150, 100, 101, 102, 103, 104, 105].into_iter().flat_map(piece).collect::<Vec<_>>(), "{order:?}");
    assert_eq!((server.most_open(), server.refused()), (1, 0));
    assert_eq!(server.requests().iter().filter(|r| r.path == "/nyckel").count(), 1);
}

#[test]
fn borjar_med_varianten_som_natet_klarade_forra_gangen() {
    let master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=8000000\n/hog/l\n#EXT-X-STREAM-INF:BANDWIDTH=4000000\n/mellan/l\n#EXT-X-STREAM-INF:BANDWIDTH=1000000\n/lag/l\n";
    for (expected, first) in [(None, "/hog/"), (Some(20_000_000), "/hog/"), (Some(6_000_000), "/mellan/"), (Some(100), "/lag/")] {
        let server = Server::single(move |r, s| match r.path.as_str() {
            "/m" => respond(s, "200 OK", "", master.as_bytes()),
            path if path.ends_with("/l") => respond(s, "200 OK", "", list(1..4, "#EXT-X-ENDLIST\n").as_bytes()),
            path => respond(s, "200 OK", "", &piece(number(path))),
        });
        let mut feed = Feed::new(&server.url("/m"), Options { expected, ..hasty() }).unwrap();
        everything(&mut feed).unwrap();
        assert!(server.requests()[1].path.starts_with(first), "{expected:?}: {}", server.requests()[1].path);
        assert!(feed.speed().is_some(), "farten går att minnas");
    }
}
