//! RTMP against ffmpeg as the server, and against one of our own that breaks, delays and damages.
use super::common::{Temp, ffmpeg, wait_for_listener};
use super::hasty;
use super::rtsp::decoded;
use super::srt::Sender;
use super::tls::{Certificates, Front};
use dopeplayer::demux::{Codec, Demuxer, auto::Auto};
use dopeplayer::demux::keys::Keys;
use dopeplayer::net::{Cause, Chunk, Feed, Options, tls};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

pub fn film(extra: &[&str]) -> Vec<u8> {
    let inputs = ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=4", "-f", "lavfi", "-i", "sine=duration=4:r=48000", "-g", "25"];
    // In a file the length can be written in afterward.
    let to = Temp::unique(".flv");
    ffmpeg(&[&inputs[..], extra, &["-f", "flv", "-y", &to.0, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
    to.read()
}

pub const USUAL: &[&str] = &["-c:v", "libx264", "-preset", "veryfast", "-b:v", "2M", "-c:a", "aac"];

/// The pieces of an FLV file: the kind, the time and the content.
fn tags(flv: &[u8]) -> Vec<(u8, u32, Vec<u8>)> {
    let (mut at, mut out) = (13, Vec::new());
    while at + 11 < flv.len() {
        let number = |from: usize| u32::from_be_bytes([0, flv[from], flv[from + 1], flv[from + 2]]);
        let size = number(at + 1) as usize;
        out.push((flv[at], number(at + 4), flv[at + 11..at + 11 + size].to_vec()));
        at += 15 + size;
    }
    out
}

#[derive(Clone, Default)]
pub struct How {
    /// A film starts where the client asks. A live stream runs all the time.
    pub film: bool,
    /// How many times faster than in reality.
    pub speed: f64,
    /// Breaks after that many seconds, one for each connection.
    pub breaks: Vec<f64>,
    /// One byte in that many is wrong.
    pub broken: Option<usize>,
    /// Everything in pieces of this size, with a pause in between.
    pub drip: Option<usize>,
    /// The answer instead of a stream.
    pub refuse: Option<&'static str>,
    pub redirect: Option<String>,
}

pub struct Rtmp {
    pub port: u16,
    pub connections: Arc<AtomicUsize>,
    open: Arc<AtomicUsize>,
    /// What the clients sent after the handshake.
    heard: Arc<Mutex<Vec<u8>>>,
}

fn text(text: &str) -> Vec<u8> {
    [&[2, 0, text.len() as u8][..], text.as_bytes()].concat()
}

fn number(value: f64) -> Vec<u8> {
    [&[0][..], &value.to_be_bytes()].concat()
}

fn fields(all: &[(&str, &str)]) -> Vec<u8> {
    let each = all.iter().flat_map(|(n, v)| [&text(n)[1..], &text(v)].concat());
    [&[3][..], &each.collect::<Vec<_>>(), &[0, 0, 9]].concat()
}

/// A message, in parts of 4096 bytes.
fn message(kind: u8, time: u32, data: &[u8]) -> Vec<u8> {
    let channel = if kind == 8 { 4 } else { 6 };
    let mut out = [&[channel][..], &time.to_be_bytes()[1..], &(data.len() as u32).to_be_bytes()[1..], &[kind, 1, 0, 0, 0]].concat();
    for (n, part) in data.chunks(4096).enumerate() {
        out.extend((n > 0).then_some(0xc0 | channel));
        out.extend_from_slice(part);
    }
    out
}

impl Rtmp {
    pub fn new(flv: &[u8], how: How) -> Self {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let this = Self { port: listener.local_addr().unwrap().port(), connections: Arc::default(), open: Arc::default(), heard: Arc::default() };
        let (tags, begun, heard) = (Arc::new(tags(flv)), Instant::now(), this.heard.clone());
        let (connections, open) = (this.connections.clone(), this.open.clone());
        std::thread::spawn(move || {
            for stream in listener.incoming() {
                let (tags, how, heard, open) = (tags.clone(), how.clone(), heard.clone(), open.clone());
                let count = connections.fetch_add(1, Ordering::SeqCst);
                std::thread::spawn(move || {
                    // The previous one may need a while to notice that the client has hung up.
                    let came = Instant::now();
                    while how.broken.is_none() && open.load(Ordering::SeqCst) > 0 {
                        assert!(came.elapsed() < Duration::from_millis(500), "två förbindelser samtidigt");
                        std::thread::sleep(Duration::from_millis(1));
                    }
                    open.fetch_add(1, Ordering::SeqCst);
                    let _ = serve(stream.unwrap(), &tags, &how, begun, count, &heard);
                    open.fetch_sub(1, Ordering::SeqCst);
                });
            }
        });
        this
    }
}

fn serve(mut s: TcpStream, tags: &[(u8, u32, Vec<u8>)], how: &How, begun: Instant, count: usize, heard: &Mutex<Vec<u8>>) -> std::io::Result<()> {
    let mut hello = vec![0; 1537];
    s.read_exact(&mut hello)?;
    assert_eq!((hello[0], &hello[5..9]), (3, &[0; 4][..]));
    s.write_all(&[&[3][..], &[7; 1536], &hello[1..]].concat())?;
    s.read_exact(&mut hello[1..])?;
    assert_eq!(hello[1..], [7; 1536]);
    // Waits for commands by looking for their names.
    let wait = |s: &mut TcpStream, name: &str| -> std::io::Result<Vec<u8>> {
        let (mut got, mut part) = (Vec::new(), [0; 4096]);
        while !got.windows(name.len()).any(|w| w == name.as_bytes()) {
            let count = s.read(&mut part)?;
            if count == 0 {
                return Err(std::io::ErrorKind::UnexpectedEof.into());
            }
            got.extend_from_slice(&part[..count]);
        }
        heard.lock().unwrap().extend_from_slice(&got);
        Ok(got)
    };
    wait(&mut s, "fourCcList")?;
    s.write_all(&[message(5, 0, &[0, 0, 0x40, 0]), message(1, 0, &[0, 0, 16, 0])].concat())?;
    if let Some(to) = how.redirect.as_ref().filter(|_| count == 0) {
        // An object in the object: the outer one gets its end last.
        let outer = fields(&[("level", "error"), ("code", "NetConnection.Connect.Rejected")]);
        let inside = [&outer[..outer.len() - 3], &text("ex")[1..], &fields(&[("redirect", to)]), &[0, 0, 9]].concat();
        return s.write_all(&message(20, 0, &[text("_error"), number(1.0), vec![5], inside].concat()));
    }
    s.write_all(&message(20, 0, &[text("_result"), number(1.0), vec![5], fields(&[("code", "NetConnection.Connect.Success")])].concat()))?;
    wait(&mut s, "createStream")?;
    s.write_all(&message(20, 0, &[text("_result"), number(2.0), vec![5], number(1.0)].concat()))?;
    let asked = wait(&mut s, "play")?;
    let status = |code: &str| message(20, 0, &[text("onStatus"), number(0.0), vec![5], fields(&[("level", if how.refuse.is_some() { "error" } else { "status" }), ("code", code)])].concat());
    if let Some(code) = how.refuse {
        s.write_all(&status(code))?;
        // If it is closed with something left unread Windows throws the response away, and the client only
        // gets an interruption.
        s.shutdown(std::net::Shutdown::Write)?;
        let _ = s.set_read_timeout(Some(Duration::from_secs(1)));
        let _ = std::io::copy(&mut s, &mut std::io::sink());
        return Ok(());
    }
    s.write_all(&[message(4, 0, &[0, 6, 1, 2, 3, 4]), status("NetStream.Play.Start")].concat())?;
    // The place is the last number in the command.
    let at = asked.windows(4).position(|w| w == b"play").unwrap();
    let from = asked[at..].windows(9).filter(|w| w[0] == 0).map(|w| f64::from_be_bytes(w[1..9].try_into().unwrap())).find(|n| *n == -2000.0 || (100.0..5000.0).contains(n));
    let from = if how.film { from.unwrap().max(0.0) } else { begun.elapsed().as_secs_f64() * how.speed * 1000.0 };
    // A live stream starts with the latest key frame.
    let key = |t: &&(u8, u32, Vec<u8>)| t.0 == 9 && t.2[0] >> 4 == 1 && f64::from(t.1) <= from;
    let from = tags.iter().rfind(key).map_or(0, |t| t.1);
    let start = Instant::now();
    let _ = s.set_nodelay(true);
    let mut random = 5u64;
    for (n, (kind, time, data)) in tags.iter().enumerate().filter(|(n, t)| (*n < 3 || t.1 >= from) && (how.film || t.0 != 18)) {
        let when = Duration::from_secs_f64(f64::from(time.saturating_sub(from)) / 1000.0 / how.speed);
        std::thread::sleep(when.saturating_sub(start.elapsed()));
        if how.breaks.get(count).is_some_and(|b| start.elapsed().as_secs_f64() > *b) {
            return Ok(());
        }
        let mut out = message(*kind, if n < 3 { from } else { *time }, data);
        for byte in out.iter_mut().filter(|_| how.broken.is_some()) {
            random = random.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
            if (random >> 33) as usize % how.broken.unwrap() == 0 {
                *byte ^= 1 << (random >> 60 & 7);
            }
        }
        for part in out.chunks(how.drip.unwrap_or(usize::MAX)) {
            s.write_all(part)?;
            if how.drip.is_some() {
                std::thread::sleep(Duration::from_micros(200));
            }
        }
    }
    s.write_all(&status(if how.film { "NetStream.Play.Stop" } else { "NetStream.Play.UnpublishNotify" }))?;
    // The client is to hang up by itself.
    s.set_read_timeout(Some(Duration::from_secs(2)))?;
    while s.read(&mut hello)? > 0 {}
    Ok(())
}

/// Reads until it ends, or until `most` has passed.
fn read(feed: &mut Feed, most: Duration) -> (Vec<u8>, Vec<Chunk>) {
    let cancel = feed.cancel();
    let done = Arc::new(AtomicUsize::new(0));
    let ended = done.clone();
    let stop = std::thread::spawn(move || {
        let begun = Instant::now();
        while begun.elapsed() < most && ended.load(Ordering::SeqCst) == 0 {
            std::thread::sleep(Duration::from_millis(5));
        }
        cancel.cancel();
    });
    let (mut data, mut events, mut part, mut heads) = (Vec::new(), Vec::new(), vec![0; 9000], Vec::new());
    loop {
        match feed.read(&mut part) {
            Ok(Chunk::Data(count)) => data.extend_from_slice(&part[..count]),
            Ok(Chunk::End) => {
                events.push(Chunk::End);
                break;
            }
            Ok(event) => {
                events.push(event);
                heads.push(data.len());
            }
            Err(_) => break,
        }
    }
    done.store(1, Ordering::SeqCst);
    stop.join().unwrap();
    // After an interruption a new file header comes. Our reader can handle it, but not ffmpeg.
    for at in heads.into_iter().rev() {
        if data[at..].starts_with(b"FLV") {
            data.drain(at..at + 13);
        }
    }
    (data, events)
}

#[test]
fn rtmp_fran_ffmpeg() {
    let hevc: &[&str] = &["-c:v", "libx265", "-x265-params", "log-level=error", "-preset", "ultrafast", "-c:a", "aac"];
    std::thread::scope(|scope| {
        for (name, codecs, kinds) in [("h264", USUAL, [Codec::H264, Codec::Aac]), ("hevc", hevc, [Codec::Hevc, Codec::Aac])] {
            scope.spawn(move || {
                let source = Temp::with(&format!("rtmp-{name}.flv"), &film(codecs));
                let port = crate::common::free_port();
                let to = format!("rtmp://127.0.0.1:{port}/live/kanal");
                let args = ["-v", "error", "-re", "-i", &source.0, "-c", "copy", "-listen", "1", "-f", "flv", &to];
                let _sender = Sender(Command::new("ffmpeg").args(args).stdin(Stdio::null()).stdout(Stdio::null()).spawn().unwrap());
                wait_for_listener(port);
                let mut feed = Feed::new(&to, Options { waits: 0.1, response_timeout: Duration::from_secs(4), ..hasty() }).unwrap();
                let (data, events) = read(&mut feed, Duration::from_secs(8));
                let mut demuxer = Auto::new(None, Keys::default());
                demuxer.push(&data);
                demuxer.finish();
                let mut seen: Vec<_> = demuxer.tracks().iter().map(|t| t.codec).collect();
                seen.sort_by_key(|c| *c != kinds[0]);
                let (ours, theirs) = (decoded(&data), decoded(&source.read()));
                println!("{name}: {} bytes, {} av {} bilder, {events:?}", data.len(), ours.0.len(), theirs.0.len());
                assert_eq!(seen, kinds, "{name}");
                assert!(ours.0 == theirs.0 && ours.1 == theirs.1, "{name}");
            });
        }
    });
}

#[test]
fn rtmp_som_film_sandning_och_med_avbrott() {
    let flv = film(USUAL);
    let right = decoded(&flv);
    let quick = || Options { waits: 0.0, ..hasty() };
    let once = |how: How, address: &dyn Fn(u16) -> String, most: u64| {
        let server = Rtmp::new(&flv, how);
        let mut feed = Feed::new(&address(server.port), quick()).unwrap();
        let (data, events) = read(&mut feed, Duration::from_millis(most));
        (data, events, server)
    };
    let usual = |port: u16| format!("rtmp://jag:hemligt@127.0.0.1:{port}/vod/plats/film?token=x");

    let begun = Instant::now();
    let (data, events, server) = once(How { film: true, speed: 8.0, ..How::default() }, &usual, 5000);
    assert!(decoded(&data) == right && events == [Chunk::End] && begun.elapsed() < Duration::from_secs(4), "{events:?}");
    let heard = String::from_utf8_lossy(&server.heard.lock().unwrap()).into_owned();
    assert!(heard.contains("vod/plats") && heard.contains("film?token=x") && !heard.contains("hemligt") && !heard.contains("jag"));
    // A few bytes at a time.
    let (data, events, _) = once(How { film: true, speed: 50.0, drip: Some(700), ..How::default() }, &usual, 9000);
    assert!(decoded(&data) == right && events == [Chunk::End]);
    // Breaks twice, and continues where it was.
    let (data, events, server) = once(How { film: true, speed: 2.0, breaks: vec![0.7, 0.6], ..How::default() }, &usual, 9000);
    let sums = decoded(&data).0;
    let missing = right.0.iter().filter(|s| !sums.contains(s)).count();
    println!("film: {} bilder efter två avbrott, {missing} saknas", sums.len());
    assert_eq!((events, missing, server.connections.load(Ordering::SeqCst)), (vec![Chunk::Lost, Chunk::Lost, Chunk::End], 0, 3));
    // A live stream that breaks, and that then ends: then we wait for it to come back.
    let (data, events, server) = once(How { speed: 1.0, breaks: vec![1.2], ..How::default() }, &usual, 3000);
    println!("sändning: {} bilder, {events:?}", decoded(&data).0.len());
    assert!(events == [Chunk::Lost] && (60..=100).contains(&decoded(&data).0.len()));
    std::thread::sleep(Duration::from_millis(100));
    assert_eq!(server.open.load(Ordering::SeqCst), 0);

    // A new address from the server, and the different refusals.
    let target = Rtmp::new(&flv, How { film: true, speed: 50.0, ..How::default() });
    let to = format!("rtmp://127.0.0.1:{}/annan/plats", target.port);
    let (data, events, _) = once(How { redirect: Some(to), ..How::default() }, &|port| format!("rtmp://127.0.0.1:{port}/vod/x"), 4000);
    assert!(decoded(&data) == right && events == [Chunk::End]);
    for (code, cause, tries) in [("NetStream.Play.StreamNotFound", Cause::Missing, 1), ("NetStream.Play.Failed", Cause::Down, 5)] {
        let server = Rtmp::new(&flv, How { refuse: Some(code), ..How::default() });
        let error = super::everything(&mut Feed::new(&usual(server.port), quick()).unwrap()).unwrap_err();
        println!("{code}: {error}");
        assert_eq!((error.cause(), server.connections.load(Ordering::SeqCst)), (cause, tries));
        assert!(!error.to_string().contains("token"));
    }
}

#[test]
fn rtmps_och_skrap() {
    let flv = film(USUAL);
    let certificates = Certificates::new("rtmps");
    certificates.issue("dator", "DNS:localhost", &[]);
    let server = Rtmp::new(&flv, How { film: true, speed: 20.0, ..How::default() });
    let front = Front::new(&certificates, "dator", server.port);
    let options = Options { tls: tls::trusting(&certificates.path("ca.pem")).unwrap(), waits: 0.0, ..hasty() };
    let (data, events) = read(&mut Feed::new(&format!("rtmps://localhost:{}/vod/film", front.port), options.clone()).unwrap(), Duration::from_secs(5));
    assert!(decoded(&data) == decoded(&flv) && events == [Chunk::End]);
    let error = super::everything(&mut Feed::new(&format!("rtmps://127.0.0.1:{}/vod/film", front.port), options.clone()).unwrap()).unwrap_err();
    assert_eq!(error.cause(), Cause::Insecure);

    std::thread::scope(|scope| {
        for broken in [20, 300, 5000, 100_000] {
            let (flv, options) = (&flv, Options { waits: 0.05, ..options.clone() });
            scope.spawn(move || {
                let server = Rtmp::new(flv, How { film: true, speed: 4.0, broken: Some(broken), ..How::default() });
                let begun = Instant::now();
                let (data, events) = read(&mut Feed::new(&format!("rtmp://127.0.0.1:{}/vod/film", server.port), options).unwrap(), Duration::from_secs(4));
                println!("en byte av {broken} fel: {} bytes, {} händelser, {} förbindelser", data.len(), events.len(), server.connections.load(Ordering::SeqCst));
                assert!(begun.elapsed() < Duration::from_secs(5) && data.len() < 100 << 20);
                let mut demuxer = Auto::new(None, Keys::default());
                data.chunks(5000).for_each(|part| demuxer.push(part));
                demuxer.finish();
            });
        }
    });
    // The server never answers, and answers with something else.
    let quiet = TcpListener::bind("127.0.0.1:0").unwrap();
    let mut feed = Feed::new(&format!("rtmp://127.0.0.1:{}/a/b", quiet.local_addr().unwrap().port()), Options::default()).unwrap();
    let cancel = feed.cancel();
    let thread = std::thread::spawn(move || super::everything(&mut feed).unwrap_err().is_cancelled());
    std::thread::sleep(Duration::from_millis(100));
    let begun = Instant::now();
    cancel.cancel();
    assert!(thread.join().unwrap() && begun.elapsed() < Duration::from_millis(50));
}

/// The server never says what we ask for, but so much else that there is always more to read.
#[test]
fn rtmp_som_pratar_om_annat_ger_upp_i_tid() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            std::thread::spawn(move || {
                let (mut s, mut hello) = (stream.unwrap(), vec![0; 1 + 2 * 1536]);
                let _ = s.read_exact(&mut hello[..1537]).and_then(|()| s.write_all(&[&[3][..], &[7; 2 * 1536]].concat())).and_then(|()| s.read_exact(&mut hello[1537..]));
                // This much has arrived, over and over.
                let much = message(3, 0, &[0, 0, 0, 1]).repeat(50_000);
                while s.write_all(&much).is_ok() {}
            });
        }
    });
    let (send, receive) = std::sync::mpsc::channel();
    let mut feed = Feed::new(&format!("rtmp://127.0.0.1:{port}/a/b"), Options { waits: 0.0, ..hasty() }).unwrap();
    let cancel = feed.cancel();
    let begun = Instant::now();
    let reader = std::thread::spawn(move || send.send(super::everything(&mut feed).unwrap_err().to_string()));
    let error = receive.recv_timeout(Duration::from_secs(30));
    cancel.cancel();
    reader.join().unwrap().unwrap();
    println!("{error:?} på {:?}", begun.elapsed());
    assert!(error.expect("ska ge upp").contains("no answer in time"));
}

/// AVI, FLV and MPEG program stream from an ordinary web server, whole and without a length.
#[test]
fn aldre_filer_over_http() {
    use super::server::{Server, file};
    for (form, codecs) in [("flv", USUAL), ("avi", &["-c:v", "mpeg4", "-c:a", "libmp3lame"][..]), ("vob", &["-c:v", "mpeg2video", "-c:a", "mp2"][..])] {
        let source = Temp::with(&format!("http-{form}.mkv"), &ffmpeg(&[&["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=4", "-f", "lavfi", "-i", "sine=duration=4:r=48000"][..], codecs, &["-f", "matroska"]].concat(), &[]));
        let to = Temp::new(&format!("http-{form}.{form}"));
        ffmpeg(&["-i", &source.0, "-c", "copy", "-f", form, "-y", &to.0, "-map", "0", "-t", "0.1", "-f", "null"], &[]);
        let data = to.read();
        let copy = data.clone();
        let server = Server::single(move |r, s| file(r, s, &copy));
        let (got, _) = super::everything(&mut Feed::new(&server.url(&format!("/film.{form}")), hasty()).unwrap()).unwrap();
        assert!(got == data, "{form}");
        let copy = data.clone();
        let server = Server::single(move |_, s| {
            let _ = s.write_all(&[b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n", &copy[..]].concat());
            false
        });
        let (got, _) = read(&mut Feed::new(&server.url(&format!("/film.{form}")), Options { waits: 0.0, ..hasty() }).unwrap(), Duration::from_millis(700));
        assert!(got.starts_with(&data), "{form}");
    }
}
