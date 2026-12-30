//! RTSP and UDP in sync: when the server says how picture and sound belong together, when it only says
//! what the clock is, and when the connection breaks.
use super::nat::net;
use super::rtsp_server::{How, record, serve};
use super::{common::fair, check, film, watch, watch_until};
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use std::net::UdpSocket;
use std::time::{Duration, Instant};

#[test]
fn rtsp_i_takt() {
    fair(rtsp_i_takt_en_gang);
}

fn rtsp_i_takt_en_gang() {
    // The packets are counted from the first, so both must start at zero.
    let source = film(16, &["-f", "matroska"]);
    let show = record(&source, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let length = Some(16.0);
    std::thread::scope(|scope| {
        for (name, how) in [
            ("början känd", How { length, reports: false, ..How::default() }),
            ("början känd, udp", How { length, udp: true, ..How::default() }),
            // The sound comes 0.4 s too late, and only the clock reveals it.
            ("klockan känd", How { length, info: false, skew: 0.4, ..How::default() }),
        ] {
            let show = show.clone();
            scope.spawn(move || {
                let (server, seen) = serve(show, how);
                let address = format!("rtsp://127.0.0.1:{}/a", server.port);
                let mut seen_by_us = watch_until(net(&address), 1.0, Duration::from_secs(10), |_, _| {});
                if name == "klockan känd" {
                    // The correction comes with the first report.
                    seen_by_us.flashes.drain(..2);
                }
                let count = seen_by_us.flashes.len();
                check(name, &seen_by_us, count, 20.0);
                assert!(count >= 7 && seen_by_us.stats.dropped + seen_by_us.stats.damaged == 0, "{name} {count}");
                println!("{name}: första bilden {:?}, {} rapporter", seen_by_us.stats.first_picture, seen.reports.load(std::sync::atomic::Ordering::SeqCst));
                assert_eq!((server.most_open(), server.connections()), (1, 1));
            });
        }
        let copy = show.clone();
        scope.spawn(move || {
            let begun = Some(Instant::now() - Duration::from_secs(2));
            let (server, seen) = serve(copy, How { begun, breaks: vec![4.0], ..How::default() });
            let got = watch_until(net(&format!("rtsp://127.0.0.1:{}/a", server.port)), 1.0, Duration::from_secs(10), |_, _| {});
            // Like the others that break: at another speed a beep moves by up to 12 ms.
            check("sändning som bryts", &got, got.flashes.len(), 30.0);
            assert!(got.flashes.len() >= 8, "{}", got.flashes.len());
            assert_eq!((server.most_open(), server.connections(), seen.count("PLAY"), got.stats.reconnects), (1, 2, 2, 1));
        });
        scope.spawn(|| {
            let data = film(10, &[]);
            let port = super::common::free_port();
            let sender = std::thread::spawn(move || {
                let (socket, begun) = (UdpSocket::bind("127.0.0.1:0").unwrap(), Instant::now());
                for (n, part) in data.chunks(7 * 188).enumerate() {
                    let at = Duration::from_secs_f64(10.0 * (n * 7 * 188) as f64 / data.len() as f64);
                    std::thread::sleep(at.saturating_sub(begun.elapsed()));
                    let _ = socket.send_to(part, ("127.0.0.1", port));
                }
            });
            let feed = Feed::new(&format!("udp://@127.0.0.1:{port}"), Options::default()).unwrap();
            let got = watch_until(Source::Net(Box::new(feed)), 1.0, Duration::from_secs(9), |_, _| {});
            let mut got = got;
            // The channel has no reserve in the beginning: the first picture can stand still until the sound has
            // arrived.
            got.flashes.remove(0);
            check("udp", &got, got.flashes.len(), 20.0);
            assert!(got.flashes.len() >= 6, "{}", got.flashes.len());
            sender.join().unwrap();
        });
    });
    // A short film ends by itself.
    let source = film(3, &["-f", "matroska"]);
    let show = record(&source, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let (server, _) = serve(show, How { length: Some(3.0), ..How::default() });
    let got = watch(net(&format!("rtsp://127.0.0.1:{}/a", server.port)), 1.0, |_, _| {});
    check("kort film", &got, 3, 20.0);
    assert_eq!((got.stats.shown, server.connections()), (75, 1));
}
