//! RTSP and UDP. ffmpeg packs the streams, and is the reference for what we unpack.
use super::common::{Temp, ffmpeg};
use super::rtsp_server::{How, record, serve, word};
use super::{everything, hasty};
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};
use super::tls::{Certificates, Front};
use dopeplayer::net::{Chunk, Feed, Options, error::Kind, http::Transport, tls, url::Url};
use std::io::{Read, Write};
use std::net::{TcpListener, UdpSocket};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

fn film(extra: &[&str]) -> Vec<u8> {
    let inputs = ["-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=4", "-f", "lavfi", "-i", "sine=duration=4:r=48000", "-g", "25"];
    ffmpeg(&[&inputs[..], extra, &["-f", "matroska"]].concat(), &[])
}

/// What ffmpeg decodes from a file: a checksum per picture, and the sound.
pub fn decoded(data: &[u8]) -> (Vec<String>, Vec<u8>) {
    let file = Temp::unique("");
    std::fs::write(&file.0, data).unwrap();
    let sums = ffmpeg(&["-i", &file.0, "-map", "0:v", "-fps_mode", "passthrough", "-f", "framemd5"], &[]);
    let sums = String::from_utf8(sums).unwrap().lines().filter(|l| !l.starts_with('#')).map(|l| l.rsplit(' ').next().unwrap().to_owned()).collect();
    (sums, ffmpeg(&["-i", &file.0, "-map", "0:a", "-ac", "1", "-f", "s16le"], &[]))
}

#[test]
fn rtsp_med_alla_format() {
    let x264: &[&str] = &["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"];
    let x265: &[&str] = &["-c:v", "libx265", "-x265-params", "log-level=error", "-preset", "ultrafast", "-c:a", "mp2"];
    let mpeg: &[&str] = &["-c:v", "mpeg2video", "-q:v", "3", "-c:a", "mp2"];
    let picture: &[&str] = &["-map", "0:v", "-c", "copy", "-f", "rtp"];
    let sound: &[&str] = &["-map", "0:a", "-c", "copy", "-f", "rtp"];
    let latm: &[&str] = &["-map", "0:a", "-c", "copy", "-f", "rtp", "-rtpflags", "latm"];
    let small: &[&str] = &["-map", "0:v", "-c", "copy", "-f", "rtp", "-rtpflags", "h264_mode0"];
    let length = Some(4.0);
    let all = [
        ("h264 och aac", x264, [picture, sound], How { login: true, ..How::default() }, [Codec::H264, Codec::Aac]),
        ("h264 och latm, udp", x264, [picture, latm], How { udp: true, shuffle: true, ..How::default() }, [Codec::H264, Codec::Aac]),
        ("hevc och mp2", x265, [picture, sound], How { info: false, ..How::default() }, [Codec::Hevc, Codec::MpegAudio]),
        ("mpeg2 och mp2, udp", mpeg, [picture, sound], How { udp: true, ..How::default() }, [Codec::Mpeg2Video, Codec::MpegAudio]),
        ("små paket", x264, [small, sound], How { reports: false, info: false, ..How::default() }, [Codec::H264, Codec::Aac]),
    ];
    let one = |(name, codecs, outputs, how, kinds): (&str, &[&str], [&[&str]; 2], How, [Codec; 2])| {
        let extra: &[&str] = if name == "små paket" { &["-x264-params", "slice-max-size=1000"] } else { &[] };
        let source = film(&[codecs, extra].concat());
        let show = record(&source, &outputs);
        let count: usize = show.lines.iter().map(|l| l.packets.len()).sum();
        let (server, seen) = serve(show, How { length, speed: 8.0, ..how.clone() });
        let user = if how.login { "jag:hem%6Cigt@" } else { "" };
        let mut feed = Feed::new(&format!("rtsp://{user}127.0.0.1:{}/film?x=1", server.port), hasty()).unwrap();
        let begun = Instant::now();
        let (data, events) = everything(&mut feed).unwrap();
        assert_eq!(events, [], "{name}");
        let mut demuxer = TsDemuxer::new();
        demuxer.push(&data);
        demuxer.finish();
        assert_eq!(demuxer.tracks().iter().map(|t| t.codec).collect::<Vec<_>>(), kinds, "{name}");
        while let Some(packet) = demuxer.next_packet() {
            assert!(!packet.discontinuity, "{name}");
        }
        let (ours, theirs) = (decoded(&data), decoded(&source));
        assert!(ours.0.len() == 100 && ours.0 == theirs.0, "{name}: {} bilder", ours.0.len());
        // The padding first and last is not marked in TS.
        let middle = &theirs.1[theirs.1.len() / 4 / 2 * 2..theirs.1.len() / 2 / 2 * 2];
        assert!(ours.1.windows(middle.len()).step_by(2).any(|w| w == middle), "{name}: ljudet");
        println!("{name}: {count} paket på {:?}, {} rapporter", begun.elapsed(), seen.reports.load(Ordering::SeqCst));
        assert_eq!((server.most_open(), server.connections(), server.refused()), (1, 1, 0), "{name}");
        assert_eq!(seen.count("PLAY"), 1, "{name}");
    };
    std::thread::scope(|scope| all.into_iter().for_each(|a| drop(scope.spawn(|| one(a)))));
}

/// Does anything reach a group without the player? A VPN or a firewall can stop it.
fn groups_work(group: &str) -> bool {
    let group: std::net::Ipv4Addr = group.parse().unwrap();
    let get = UdpSocket::bind("0.0.0.0:0").unwrap();
    get.set_read_timeout(Some(Duration::from_millis(100))).unwrap();
    let port = get.local_addr().unwrap().port();
    let send = UdpSocket::bind("0.0.0.0:0").unwrap();
    get.join_multicast_v4(&group, &std::net::Ipv4Addr::UNSPECIFIED).is_ok()
        && (0..30).any(|_| send.send_to(b"hej", (group, port)).is_ok() && get.recv(&mut [0; 8]).is_ok())
}

/// Everything in one stream of MPEG-TS, as from a set-top box.
#[test]
fn rtsp_och_udp_med_ts() {
    let film = ffmpeg(&["-i", "pipe:0", "-c", "copy", "-f", "mpegts"], &film(&["-c:v", "mpeg2video", "-c:a", "mp2"]));
    let show = record(&film, &[&["-map", "0", "-c", "copy", "-f", "rtp_mpegts"]]);
    let right: Vec<u8> = show.lines[0].packets.iter().flat_map(|p| p.1[12..].to_vec()).collect();
    let (server, _) = serve(show.clone(), How { length: Some(4.0), speed: 8.0, ..How::default() });
    let mut feed = Feed::new(&format!("RTSP://127.0.0.1:{}", server.port), hasty()).unwrap();
    assert!(everything(&mut feed).unwrap() == (right.clone(), vec![]));

    // The same thing straight to us, and to a group on this computer.
    for (name, group, rtp) in [("rtp", None, true), ("udp", None, false), ("grupp", Some("239.255.77.3"), true)] {
        if group.is_some_and(|group| !groups_work(group)) {
            println!("{name}: datorn släpper inte fram grupper just nu, så det provas inte");
            continue;
        }
        let free = crate::common::free_port();
        let to = group.unwrap_or("127.0.0.1");
        let scheme = if rtp { "rtp" } else { "udp" };
        // The first packet of a group can be half a second on its way, so there the player's ordinary patience
        // with them applies.
        let usual = Options::default().response_timeout;
        let response_timeout = if group.is_some() { usual } else { hasty().response_timeout };
        let options = Options { response_timeout, ..hasty() };
        let mut feed = Feed::new(&format!("{scheme}://@{to}:{free}"), options).unwrap();
        let cancel = feed.cancel();
        let (trouble, copy) = (feed.trouble(), show.clone());
        let come = std::sync::Arc::new(AtomicUsize::new(0));
        let arrived = come.clone();
        let sender = std::thread::spawn(move || {
            let socket = UdpSocket::bind("0.0.0.0:0").unwrap();
            let half = copy.lines[0].packets.len() / 2;
            std::thread::sleep(Duration::from_millis(100));
            for (n, (_, packet)) in copy.lines[0].packets.iter().enumerate() {
                if n == half {
                    // Silent until it has been noticed, and then back. If it is not noticed the reader is cancelled,
                    // otherwise it waits forever.
                    let quiet = Instant::now();
                    let told = loop {
                        std::thread::sleep(Duration::from_millis(10));
                        let told = trouble.lock().unwrap().as_ref().map(|t| t.to_string());
                        if told.is_some() || quiet.elapsed() > Duration::from_secs(5) {
                            break told;
                        }
                    };
                    println!("{to}: tystnaden märktes efter {:?}, {} bytes av {} skickade", quiet.elapsed(), arrived.load(Ordering::SeqCst), 1316 * half);
                    if !told.as_ref().is_some_and(|t| t.contains("no answer in time")) {
                        cancel.cancel();
                        panic!("{to}: {told:?}");
                    }
                }
                // Something else that happens to come to the same port.
                let _ = socket.send_to(b"skr\xe4p", (to, free));
                if socket.send_to(if rtp { packet } else { &packet[12..] }, (to, free)).is_err() {
                    return false; // The computer has no network for groups.
                }
                std::thread::sleep(Duration::from_micros(200));
            }
            std::thread::sleep(Duration::from_millis(100));
            cancel.cancel();
            true
        });
        let (mut data, mut events, mut part) = (Vec::new(), Vec::new(), vec![0; 5000]);
        let error = loop {
            match feed.read(&mut part) {
                Ok(Chunk::Data(count)) => {
                    data.extend_from_slice(&part[..count]);
                    come.store(data.len(), Ordering::SeqCst);
                }
                Ok(event) => events.push(event),
                Err(error) => break error,
            }
        };
        println!("{name}: slutade med {error}, {} bytes", data.len());
        if !sender.join().unwrap() {
            println!("{name}: gick inte att prova här");
            continue;
        }
        assert!(error.is_cancelled(), "{name}: {error}");
        assert!(data == right, "{name}: {} av {}", data.len(), right.len());
        assert_eq!(events, [Chunk::Lost], "{name}");
    }
}

/// Packets that get lost only take the picture they belong to, and if the connection breaks the film
/// continues where it was.
#[test]
fn rtsp_med_hal_och_avbrott() {
    let source = film(&["-c:v", "mpeg2video", "-q:v", "3", "-c:a", "mp2"]);
    let show = record(&source, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let how = How { udp: true, length: Some(4.0), speed: 4.0, drops: vec![200], ..How::default() };
    let (server, _) = serve(show.clone(), how);
    let mut feed = Feed::new(&format!("rtsp://127.0.0.1:{}/x", server.port), hasty()).unwrap();
    let (data, _) = everything(&mut feed).unwrap();
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&data);
    demuxer.finish();
    let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == demuxer_picture()).collect();
    assert_eq!((packets.len(), packets.iter().filter(|p| p.discontinuity).count()), (100, 1));

    let (server, seen) = serve(show, How { length: Some(4.0), speed: 2.0, breaks: vec![1.0], ..How::default() });
    let mut feed = Feed::new(&format!("rtsp://127.0.0.1:{}/x", server.port), hasty()).unwrap();
    assert_eq!(everything(&mut feed).unwrap().1, [Chunk::Lost]);
    let heads = seen.heads.lock().unwrap();
    let from: Vec<f64> = heads.iter().filter(|h| h.starts_with("PLAY")).map(|h| h.split("npt=").nth(1).unwrap().split('-').next().unwrap().parse().unwrap()).collect();
    assert!(from[0] == 0.0 && (1.6..2.2).contains(&from[1]), "{from:?}");
    assert_eq!((server.most_open(), server.connections()), (1, 2));
}

/// The server has already sent everything and said goodbye when the viewer gets around to reading.
/// Everything that is waiting must still arrive.
#[test]
fn rtsp_slutet_kommer_fram_pa_en_langsam_dator() {
    let source = film(&["-c:v", "mpeg2video", "-q:v", "3", "-c:a", "mp2"]);
    let show = record(&source, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let most = show.lines.iter().map(|l| l.packets.len()).max().unwrap();
    assert!(most > 400, "för få paket för att vänta: {most}");
    let (server, _) = serve(show, How { udp: true, length: Some(4.0), speed: 1000.0, ..How::default() });
    let mut feed = Feed::new(&format!("rtsp://127.0.0.1:{}/x", server.port), hasty()).unwrap();
    let mut first = super::pekare::some(&mut feed, 1).unwrap();
    std::thread::sleep(Duration::from_millis(1500));
    first.extend(everything(&mut feed).unwrap().0);
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&first);
    demuxer.finish();
    let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == demuxer_picture()).collect();
    assert_eq!((packets.len(), packets.iter().filter(|p| p.discontinuity).count()), (100, 0));
}

fn demuxer_picture() -> u32 {
    dopeplayer::demux::ts_write::TsWriter::id(0)
}

/// A server that answers whatever it wants to each request, and counts them.
fn answers(replies: Vec<&'static [u8]>) -> (u16, std::thread::JoinHandle<String>) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let thread = std::thread::spawn(move || {
        let (mut stream, _) = listener.accept().unwrap();
        let (mut heads, mut part) = (String::new(), [0; 4096]);
        for reply in replies {
            let count = stream.read(&mut part).unwrap_or(0);
            heads += &String::from_utf8_lossy(&part[..count]);
            let _ = stream.write_all(reply);
        }
        heads
    });
    (port, thread)
}

#[test]
fn rtsp_fel_och_proxy() {
    let quick = || Options { waits: 0.0, ..hasty() };
    let ask = |port: u16, options: Options| everything(&mut Feed::new(&format!("rtsp://namnet:hemligt@127.0.0.1:{port}/vägen"), options).unwrap()).unwrap_err().to_string();
    for (reply, why) in [
        (&b"RTSP/1.0 404 Not Found\r\n\r\n"[..], "the server answered 404"),
        (b"RTSP/1.0 200 OK\r\nContent-Length: 6\r\n\r\nv=0\r\nx", "not supported yet: the stream's format"),
        (b"RTSP/1.0 200 OK\r\nContent-Length: 40\r\n\r\nv=0\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 VP8", "not supported yet: the stream's format"),
    ] {
        let (port, thread) = answers(vec![reply]);
        let error = ask(port, quick());
        assert_eq!(error, format!("rtsp://127.0.0.1: {why}"));
        let heads = thread.join().unwrap();
        assert!(heads.starts_with("DESCRIBE rtsp://127.0.0.1:") && !heads.contains("hemligt") && !heads.contains("namnet"), "{heads}");
    }
    // Through a proxy, which sees the computer but no more. The server only wants UDP: then the answer is
    // no.
    let (port, thread) = answers(vec![
        b"HTTP/1.1 200 OK\r\n\r\n",
        b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Length: 27\r\n\r\nv=0\r\nm=video 0 RTP/AVP 33\r\n",
        b"RTSP/1.0 461 Unsupported Transport\r\nCSeq: 2\r\n\r\n",
    ]);
    let proxy = || Url::parse(&format!("http://127.0.0.1:{port}")).ok();
    let error = everything(&mut Feed::new("rtsp://finns.inte/x", Options { proxy: proxy(), ..quick() }).unwrap()).unwrap_err().to_string();
    assert!(error.contains("does not go through a proxy"), "{error}");
    assert!(thread.join().unwrap().starts_with("CONNECT finns.inte:554 HTTP/1.1\r\n"));
    for address in ["udp://@239.1.1.1:5000", "rtp://@:5000"] {
        let error = Feed::new(address, Options { proxy: proxy(), ..quick() }).err().unwrap();
        assert!(error.to_string().contains("does not go through a proxy"));
    }
}

/// Encrypted, with a certificate we trust, and the transport that the user has chosen.
#[test]
fn rtsps_och_vald_vag() {
    let source = film(&["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"]);
    let show = record(&source, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let certificates = Certificates::new("rtsps");
    certificates.issue("dator", "DNS:localhost", &[]);
    let trusting = |rtsp| Options { tls: tls::trusting(&certificates.path("ca.pem")).unwrap(), rtsp, waits: 0.0, ..hasty() };
    let serve = |how: How| serve(show.clone(), How { length: Some(4.0), speed: 8.0, ..how });

    let (server, seen) = serve(How { login: true, breaks: vec![0.2], ..How::default() });
    let front = Front::new(&certificates, "dator", server.port);
    let mut feed = Feed::new(&format!("rtsps://jag:hem%6Cigt@localhost:{}/film", front.port), trusting(Transport::Auto)).unwrap();
    let (data, events) = everything(&mut feed).unwrap();
    assert_eq!(events, [Chunk::Lost]);
    assert!(decoded(&data).0.len() >= 95 && seen.count("DESCRIBE rtsps://localhost") >= 2 && server.most_open() == 1);
    // The wrong name in the certificate, and a server that can only do UDP.
    let error = everything(&mut Feed::new(&format!("rtsps://127.0.0.1:{}/film", front.port), trusting(Transport::Auto)).unwrap()).unwrap_err();
    assert!(matches!(error.kind, Kind::Tls(_)), "{error}");
    let (server, _) = serve(How { udp: true, ..How::default() });
    let front = Front::new(&certificates, "dator", server.port);
    for way in [Transport::Auto, Transport::Udp] {
        let error = everything(&mut Feed::new(&format!("rtsps://localhost:{}/film", front.port), trusting(way)).unwrap()).unwrap_err().to_string();
        assert!(error.contains("is not encrypted"), "{error}");
    }

    // The server can only do UDP. Whoever has chosen TCP is told so, and whoever has chosen UDP does not
    // ask for anything else.
    for (way, tries) in [(Transport::Auto, 3), (Transport::Udp, 2), (Transport::Tcp, 1)] {
        let (server, seen) = serve(How { udp: true, ..How::default() });
        let result = everything(&mut Feed::new(&format!("rtsp://127.0.0.1:{}/film", server.port), trusting(way)).unwrap());
        assert_eq!(seen.count("SETUP"), tries, "{way:?}");
        match way {
            Transport::Tcp => assert!(result.unwrap_err().to_string().contains("TCP is chosen")),
            _ => assert_eq!(decoded(&result.unwrap().0).0.len(), 100, "{way:?}"),
        }
    }
}

/// Cancelled at once in all states, and the server is told.
#[test]
fn rtsp_avbryts_genast() {
    let source = film(&["-c:v", "mpeg2video", "-c:a", "mp2"]);
    let show = record(&source, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    for udp in [false, true] {
        let (server, seen) = serve(show.clone(), How { udp, ..How::default() });
        let mut feed = Feed::new(&format!("rtsp://127.0.0.1:{}/x", server.port), Options::default()).unwrap();
        let cancel = feed.cancel();
        let thread = std::thread::spawn(move || {
            let error = everything(&mut feed).unwrap_err();
            (error.is_cancelled(), Instant::now())
        });
        std::thread::sleep(Duration::from_millis(700));
        let begun = Instant::now();
        cancel.cancel();
        let (cancelled, at) = thread.join().unwrap();
        assert!(cancelled && at - begun < Duration::from_millis(50), "{:?}", at - begun);
        std::thread::sleep(Duration::from_millis(150));
        assert_eq!((seen.count("TEARDOWN"), server.open_now()), (1, 0));
    }
    // And when the server never answers.
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let mut feed = Feed::new(&format!("rtsp://127.0.0.1:{}/x", listener.local_addr().unwrap().port()), Options::default()).unwrap();
    let cancel = feed.cancel();
    let thread = std::thread::spawn(move || everything(&mut feed).unwrap_err().is_cancelled());
    std::thread::sleep(Duration::from_millis(100));
    let begun = Instant::now();
    cancel.cancel();
    assert!(thread.join().unwrap() && begun.elapsed() < Duration::from_millis(50));
}

/// Broken packets and responses may give anything except a crash, an endless loop or much memory.
#[test]
fn rtsp_med_skrap() {
    let source = film(&["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-t", "1"]);
    let show = record(&source, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let mut random = 7u64;
    let mut next = move |below: usize| {
        random = random.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        (random >> 33) as usize % below
    };
    let (begun, total) = (Instant::now(), AtomicUsize::new(0));
    std::thread::scope(|scope| {
        for round in 0..24 {
            let mut show = show.clone();
            for line in &mut show.lines {
                for (_, packet) in &mut line.packets {
                    if next(10) == 0 {
                        let (at, value) = (next(packet.len().min(40)), next(256) as u8);
                        packet[at] = value;
                    }
                    if next(30) == 0 {
                        packet.truncate(next(packet.len()).max(8));
                    }
                }
            }
            if round % 3 == 0 {
                let at = show.sdp.find("m=").unwrap() + next(show.sdp.len() - show.sdp.find("m=").unwrap());
                if show.sdp.is_char_boundary(at) && show.sdp.is_char_boundary(at + 1) {
                    show.sdp.replace_range(at..at + 1, "9");
                }
            }
            let total = &total;
            scope.spawn(move || {
                assert!(show.lines.iter().all(|l| l.packets.iter().all(|p| p.1.len() >= 8 && word(&p.1, 4) < u32::MAX)));
                let (server, _) = serve(show, How { udp: round % 2 == 0, length: Some(1.0), speed: 10.0, ..How::default() });
                let mut feed = Feed::new(&format!("rtsp://127.0.0.1:{}/x", server.port), Options { waits: 0.0, ..hasty() }).unwrap();
                let (cancel, mut size, mut part) = (feed.cancel(), 0, vec![0; 9000]);
                let limit = Instant::now() + Duration::from_secs(5);
                while let Ok(chunk) = feed.read(&mut part) {
                    match chunk {
                        Chunk::Data(count) => size += count,
                        Chunk::End => break,
                        _ => {}
                    }
                    if Instant::now() > limit {
                        cancel.cancel();
                    }
                }
                assert!(size < 50 << 20);
                total.fetch_add(size, Ordering::SeqCst);
            });
        }
    });
    println!("{:?}, {total:?} bytes kom fram", begun.elapsed());
    assert!(total.into_inner() > 1 << 20);
}
