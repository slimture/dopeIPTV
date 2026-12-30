//! SRT against ffmpeg as the sender, directly and through a network that loses, delays, reorders and
//! corrupts.
use super::common::{Temp, ffmpeg, free_port, wait_for_udp};
use super::hasty;
use super::rtsp::decoded;
use dopeplayer::net::{Cause, Chunk, Feed, Options};
use std::net::{SocketAddr, UdpSocket};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

fn film(seconds: usize) -> Vec<u8> {
    let picture = format!("testsrc2=size=640x360:rate=25:duration={seconds}");
    let sound = format!("sine=duration={seconds}:r=48000");
    let inputs = ["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound, "-g", "25"];
    ffmpeg(&[&inputs[..], &["-c:v", "libx264", "-preset", "veryfast", "-b:v", "3M", "-c:a", "aac", "-f", "mpegts"]].concat(), &[])
}

pub struct Sender(pub Child);

impl Drop for Sender {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

/// ffmpeg that waits for us to call, and then sends in real time. It is accepting now.
fn sender(file: &str, port: u16, how: &str) -> Sender {
    let to = format!("srt://127.0.0.1:{port}?mode=listener{how}");
    let args = ["-v", "error", "-re", "-i", file, "-c", "copy", "-f", "mpegts", &to];
    let sender = Sender(Command::new("ffmpeg").args(args).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap());
    wait_for_udp(port);
    sender
}

#[derive(Clone, Default)]
struct Way {
    /// How many of a thousand packets get lost, come twice, or have a byte changed.
    lost: usize,
    twice: usize,
    broken: usize,
    /// Milliseconds each way, and how much more sometimes.
    delay: u64,
    shake: u64,
    /// Nothing gets through between these times, in seconds.
    gone: Option<(f64, f64)>,
}

/// The network between us and the server.
struct Relay {
    port: u16,
    stop: Arc<AtomicBool>,
    dropped: Arc<AtomicUsize>,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl Relay {
    fn new(to: u16, way: Way) -> Self {
        let sockets = [UdpSocket::bind("127.0.0.1:0").unwrap(), UdpSocket::bind("127.0.0.1:0").unwrap()];
        sockets.iter().for_each(|s| s.set_read_timeout(Some(Duration::from_millis(1))).unwrap());
        let port = sockets[0].local_addr().unwrap().port();
        let (stop, dropped) = (Arc::new(AtomicBool::new(false)), Arc::new(AtomicUsize::new(0)));
        let (ended, count) = (stop.clone(), dropped.clone());
        let thread = std::thread::spawn(move || {
            let (mut random, mut client, begun) = (9u64, None, Instant::now());
            let mut next = move |below: usize| {
                random = random.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                (random >> 33) as usize % below
            };
            let mut waiting: Vec<(Instant, usize, Vec<u8>)> = Vec::new();
            let mut data = vec![0; 2000];
            while !ended.load(Ordering::SeqCst) {
                for from in 0..2 {
                    while let Ok((size, address)) = sockets[from].recv_from(&mut data) {
                        if from == 0 {
                            client = Some(address);
                        }
                        let now = begun.elapsed().as_secs_f64();
                        if next(1000) < way.lost || way.gone.is_some_and(|g| (g.0..g.1).contains(&now)) {
                            count.fetch_add(1, Ordering::SeqCst);
                            continue;
                        }
                        let mut packet = data[..size].to_vec();
                        if next(1000) < way.broken {
                            packet[next(size)] ^= 1 << next(8);
                        }
                        let late = if next(10) == 0 { way.shake } else { 0 };
                        for _ in 0..if next(1000) < way.twice { 2 } else { 1 } {
                            waiting.push((Instant::now() + Duration::from_millis(way.delay + late), 1 - from, packet.clone()));
                        }
                    }
                }
                let now = Instant::now();
                waiting.retain(|(at, to_socket, packet)| {
                    if *at > now {
                        return true;
                    }
                    let place = if *to_socket == 1 { Some(SocketAddr::from(([127, 0, 0, 1], to))) } else { client };
                    let _ = place.map(|p| sockets[*to_socket].send_to(packet, p));
                    false
                });
            }
        });
        Self { port, stop, dropped, thread: Some(thread) }
    }
}

impl Drop for Relay {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        let _ = self.thread.take().unwrap().join();
    }
}

/// Everything until the sender has finished, and what happened. Its goodbye is sent only once, and can
/// get lost like everything else. Then it is noticed by the silence, and the player calls again
/// forever, so here it is enough that the sender is gone and that the player has noticed.
fn until_closed(feed: &mut Feed, sender: &mut Sender) -> (Vec<u8>, Vec<Chunk>) {
    const MOST: Duration = Duration::from_secs(90);
    let (cancel, trouble) = (feed.cancel(), feed.trouble());
    let done = Arc::new(AtomicBool::new(false));
    let ended = done.clone();
    std::thread::scope(|scope| {
        let watch = scope.spawn(move || {
            let begun = Instant::now();
            let gone = |s: &mut Sender| s.0.try_wait().unwrap().is_some();
            while !ended.load(Ordering::SeqCst) && begun.elapsed() < MOST && !(trouble.lock().unwrap().is_some() && gone(sender)) {
                std::thread::sleep(Duration::from_millis(5));
            }
            cancel.cancel();
            let why = trouble.lock().unwrap().as_ref().map(ToString::to_string);
            assert!(begun.elapsed() < MOST, "tar aldrig slut: {why:?}");
            why
        });
        let (mut data, mut events, mut part) = (Vec::new(), Vec::new(), vec![0; 9000]);
        loop {
            match feed.read(&mut part) {
                Ok(Chunk::Data(count)) => data.extend_from_slice(&part[..count]),
                Ok(event) => events.push(event),
                Err(_) => break,
            }
        }
        done.store(true, Ordering::SeqCst);
        println!("slut: {:?}", watch.join().unwrap());
        (data, events)
    })
}

#[test]
fn srt_med_losenord_och_genom_ett_daligt_nat() {
    let film = Temp::with("srt.ts", &film(7));
    let right = decoded(&film.read());
    let secret = "&passphrase=ett-hemligt-ord";
    std::thread::scope(|scope| {
        for (name, how, ours, way) in [
            ("direkt", "", "?streamid=%23!::r=kanal", Way::default()),
            ("aes-128", "&passphrase=ett-hemligt-ord", "?passphrase=ett-hemligt-ord", Way::default()),
            // New keys come midway.
            ("aes-256", "&passphrase=ett-hemligt-ord&pbkeylen=32&kmrefreshrate=600&kmpreannounce=200", "?passphrase=ett-hemligt-ord", Way::default()),
            ("aes-192 med tapp", "&passphrase=ett-hemligt-ord", "?passphrase=ett-hemligt-ord&pbkeylen=24&latency=500", Way { lost: 50, delay: 20, ..Way::default() }),
            ("tio av hundra borta", "", "?latency=1000", Way { lost: 100, twice: 20, delay: 30, shake: 25, ..Way::default() }),
            ("borta en halv sekund", "", "?latency=1500", Way { delay: 10, gone: Some((3.0, 3.5)), ..Way::default() }),
        ] {
            let (film, right) = (&film, &right);
            scope.spawn(move || {
                let port = free_port();
                let mut sender = sender(&film.0, port, how);
                let relay = Relay::new(port, way);
                // The sender only accepts once, so the first call must be allowed to finish.
                let options = Options { connect_timeout: Duration::from_secs(10), response_timeout: Duration::from_secs(4), ..hasty() };
                let mut feed = Feed::new(&format!("srt://127.0.0.1:{}{ours}", relay.port), options).unwrap();
                let begun = Instant::now();
                let (data, events) = until_closed(&mut feed, &mut sender);
                println!("{name}: {} bytes på {:?}, början {:02x?}, {events:?}", data.len(), begun.elapsed(), &data[..data.len().min(16)]);
                let got = decoded(&data);
                println!("{name}: {} bytes, {} av {} bilder på {:?}, {} paket tappade på vägen", data.len(), got.0.len(), right.0.len(), begun.elapsed(), relay.dropped.load(Ordering::SeqCst));
                assert_eq!(events, [], "{name}");
                let wrong: Vec<usize> = (0..right.0.len()).filter(|&n| got.0.get(n) != Some(&right.0[n])).collect();
                println!("{name}: fel {wrong:?}");
                // The sender hangs up without resending what was lost last, so the last second is not ours.
                assert!(wrong.iter().all(|n| n + 25 >= right.0.len()), "{name}: {wrong:?}");
                assert!(data.len() % 188 == 0 && data.chunks(188).all(|p| p[0] == 0x47), "{name}");
            });
        }
        scope.spawn(|| {
            for (theirs, ours, cause) in [(secret, "?passphrase=ett-annat-ord", Cause::Login), (secret, "", Cause::Login)] {
                let port = free_port();
                let _sender = sender(&film.0, port, theirs);
                let mut feed = Feed::new(&format!("srt://127.0.0.1:{port}{ours}"), Options { waits: 0.1, ..hasty() }).unwrap();
                let error = super::everything(&mut feed).unwrap_err();
                println!("{ours}: {error}");
                assert!(error.cause() == cause && !error.to_string().contains("ord"), "{error}");
            }
        });
    });
}

/// The server is gone for a while and comes back, and everything can be cancelled at once.
#[test]
fn srt_kopplas_upp_igen_och_avbryts() {
    let film = Temp::with("srt-igen.ts", &film(20));
    let port = free_port();
    let first = sender(&film.0, port, "");
    let mut feed = Feed::new(&format!("srt://127.0.0.1:{port}"), Options { waits: 0.2, connect_timeout: Duration::from_secs(4), ..hasty() }).unwrap();
    let cancel = feed.cancel();
    let reader = std::thread::spawn(move || {
        let (mut events, mut part, mut sizes) = (Vec::new(), vec![0; 9000], vec![0]);
        loop {
            match feed.read(&mut part) {
                Ok(Chunk::Data(count)) => *sizes.last_mut().unwrap() += count,
                Ok(event) => (_, _) = (events.push(event), sizes.push(0)),
                Err(error) => return (events, sizes, error.is_cancelled(), Instant::now()),
            }
        }
    });
    std::thread::sleep(Duration::from_secs(3));
    drop(first); // Dies without saying anything.
    std::thread::sleep(Duration::from_secs(1));
    let _second = sender(&film.0, port, "");
    std::thread::sleep(Duration::from_secs(6));
    let begun = Instant::now();
    cancel.cancel();
    let (events, sizes, cancelled, at) = reader.join().unwrap();
    println!("{events:?} {sizes:?}, avbrutet på {:?}", at - begun);
    assert!(cancelled && at - begun < Duration::from_millis(50) && events == [Chunk::Lost] && sizes.iter().all(|s| *s > 100_000));

    // No one answers at all.
    let quiet = UdpSocket::bind("127.0.0.1:0").unwrap();
    let options = Options { waits: 0.0, connect_timeout: Duration::from_millis(300), ..hasty() };
    let begun = Instant::now();
    let error = super::everything(&mut Feed::new(&format!("srt://127.0.0.1:{}", quiet.local_addr().unwrap().port()), options.clone()).unwrap()).unwrap_err();
    assert!(error.cause() == Cause::Silent && begun.elapsed() < Duration::from_secs(4), "{error} {:?}", begun.elapsed());
    let proxy = dopeplayer::net::url::Url::parse("http://127.0.0.1:9").ok();
    assert!(Feed::new("srt://127.0.0.1:9", Options { proxy, ..options }).err().unwrap().to_string().contains("through a proxy"));
}

/// Damaged packets may give a broken picture, but never a crash or a stall for good.
#[test]
fn srt_med_skrap() {
    let film = Temp::with("srt-skrap.ts", &film(4));
    std::thread::scope(|scope| {
        for (broken, how) in [(100, ""), (500, ""), (200, "&passphrase=ett-hemligt-ord"), (1000, "")] {
            let film = &film;
            scope.spawn(move || {
                let port = free_port();
                let _sender = sender(&film.0, port, how);
                let relay = Relay::new(port, Way { broken, ..Way::default() });
                let mut feed = Feed::new(&format!("srt://127.0.0.1:{}?x=1{how}", relay.port), Options { waits: 0.1, ..hasty() }).unwrap();
                let cancel = feed.cancel();
                let stop = std::thread::spawn(move || (std::thread::sleep(Duration::from_secs(6)), cancel.cancel()));
                let (mut size, mut part) = (0, vec![0; 9000]);
                while let Ok(chunk) = feed.read(&mut part) {
                    size += if let Chunk::Data(count) = chunk { count } else { 0 };
                }
                stop.join().unwrap();
                println!("{broken} av tusen skadade{how}: {size} bytes kom fram");
                assert!(size > 100_000 || broken > 500);
            });
        }
    });
}

/// A server of our own, which answers the handshake and after a while sends things no one can use:
/// encrypted with a key that has never come, or with entirely different numbers.
fn strange(socket: &UdpSocket, stop: &AtomicBool, greetings: &AtomicUsize, locked: bool) {
    const NUMBERS: u32 = 0x7fff_ffff;
    let word = |d: &[u8], at: usize| u32::from_be_bytes(d[4 * at..4 * at + 4].try_into().unwrap());
    let words = |all: &[u32]| all.iter().flat_map(|w| w.to_be_bytes()).collect::<Vec<u8>>();
    socket.set_read_timeout(Some(Duration::from_millis(5))).unwrap();
    let (mut data, mut to) = ([0; 2000], None);
    while !stop.load(Ordering::SeqCst) {
        if let Ok((size, from)) = socket.recv_from(&mut data) {
            let d = &data[..size];
            if size < 64 || word(d, 0) != 1 << 31 {
                continue;
            }
            // The handshake: the number of the first packet, the round, and who is calling.
            let (number, kind, id) = (word(d, 6), word(d, 9), word(d, 10));
            let first = kind == 1;
            greetings.fetch_add(first.into(), Ordering::SeqCst);
            let mut answer = words(&[1 << 31, 0, 0, id, 5, if first { 0x4a17 } else { 3 }, number, 1500, 8192, kind, 77, 1234, 0, 0, 0, 0]);
            let mut more = &d[64..];
            while !first && more.len() >= 4 {
                // The question gets an answer, and the key is sent back as it is.
                let (sort, size) = (word(more, 0) >> 16, 4 * (word(more, 0) & 0xffff) as usize);
                let body = if sort == 1 { words(&[0x1_0500, 0x3f, 120 << 16 | 120]) } else { more[4..4 + size].to_vec() };
                answer.extend(words(&[(sort + 1) << 16 | body.len() as u32 / 4]));
                answer.extend(body);
                more = &more[4 + size..];
            }
            socket.send_to(&answer, from).unwrap();
            if !first {
                to = Some((from, id, number, Instant::now()));
            }
        }
        if let Some((from, id, number, begun)) = &mut to {
            let strange = begun.elapsed() > Duration::from_millis(400);
            let sent = if strange && !locked { number.wrapping_add(1 << 24) } else { *number } & NUMBERS;
            let lock = u32::from(strange && locked) << 28;
            let head = words(&[sent, 3 << 30 | lock | 1, begun.elapsed().as_micros() as u32, *id]);
            socket.send_to(&[head, super::packets(7)].concat(), *from).unwrap();
            *number = number.wrapping_add(1) & NUMBERS;
        }
    }
}

/// If data comes that cannot be used waiting never makes it better. Then it connects anew, instead of
/// the picture standing still forever.
#[test]
fn srt_med_fel_nyckel_eller_nummer_kopplas_upp_igen() {
    std::thread::scope(|scope| {
        for locked in [true, false] {
            scope.spawn(move || {
                let socket = UdpSocket::bind("127.0.0.1:0").unwrap();
                let port = socket.local_addr().unwrap().port();
                let (stop, greetings) = (AtomicBool::new(false), AtomicUsize::new(0));
                std::thread::scope(|scope| {
                    scope.spawn(|| strange(&socket, &stop, &greetings, locked));
                    let options = Options { waits: 0.1, connect_timeout: Duration::from_secs(5), ..hasty() };
                    let mut feed = Feed::new(&format!("srt://127.0.0.1:{port}?passphrase=ett-hemligt-ord"), options).unwrap();
                    let cancel = feed.cancel();
                    let (mut sizes, mut part, begun) = (vec![0], vec![0; 9000], Instant::now());
                    let stop = &stop;
                    scope.spawn(move || {
                        while !stop.load(Ordering::SeqCst) && begun.elapsed() < Duration::from_secs(20) {
                            std::thread::sleep(Duration::from_millis(5));
                        }
                        cancel.cancel();
                    });
                    while let Ok(chunk) = feed.read(&mut part) {
                        match chunk {
                            Chunk::Data(count) => *sizes.last_mut().unwrap() += count,
                            event => {
                                assert_eq!(event, Chunk::Lost);
                                sizes.push(0);
                            }
                        }
                        if sizes.len() == 2 && sizes[1] > 0 {
                            break;
                        }
                    }
                    stop.store(true, Ordering::SeqCst);
                    println!("låst {locked}: {sizes:?} på {:?}, {} samtal", begun.elapsed(), greetings.load(Ordering::SeqCst));
                    assert!(sizes.len() == 2 && sizes.iter().all(|s| *s > 0), "{sizes:?}");
                });
            });
        }
    });
}
