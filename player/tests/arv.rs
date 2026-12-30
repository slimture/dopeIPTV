//! When the program starts something else, there is a copy of everything it has open in the new one,
//! until that is running. The player's connections must be closed anyway, since the account only allows
//! one. A test program of its own: here the moment is made long, and that would disturb other tests.
#![cfg(target_os = "linux")]
#[path = "common/server.rs"]
mod server;

use dopeplayer::audio::silent::Silent;
use dopeplayer::net::{Chunk, Feed, Options};
use dopeplayer::player::{Player, Source};
use server::{Server, live};
use std::io::Write;
use std::net::{TcpStream, UdpSocket};
use std::os::unix::process::CommandExt;
use std::process::Command;
use std::time::{Duration, Instant};

const HELD: Duration = Duration::from_millis(600);

/// Runs `then` while a new program is on its way and has copies of everything.
fn while_starting<T>(then: impl FnOnce() -> T) -> T {
    let (reader, writer) = std::io::pipe().unwrap();
    std::thread::scope(|scope| {
        scope.spawn(move || {
            let mut command = Command::new("true");
            let tell = writer.try_clone().unwrap();
            // SAFETY: the child only writes one byte and sleeps, and it is allowed to do that here.
            unsafe {
                command.pre_exec(move || {
                    (&tell).write_all(&[1])?;
                    std::thread::sleep(HELD);
                    Ok(())
                })
            };
            assert!(command.status().unwrap().success());
        });
        std::io::Read::read_exact(&mut &reader, &mut [0]).unwrap();
        let begun = Instant::now();
        let result = then();
        assert!(begun.elapsed() < HELD, "hann inte medan kopiorna fanns: {:?}", begun.elapsed());
        result
    })
}

fn channel() -> Server {
    let data = [&[0x47, 0x1f, 0xff, 0x10][..], &[0xff; 184]].concat().repeat(4000);
    Server::single(move |_, s| {
        let begun = Instant::now();
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok() && live(s, &data, 0, data.len(), || (0.2 + begun.elapsed().as_secs_f64() / 20.0).min(1.0))
    })
}

#[test]
fn inget_ar_oppet_fast_ett_program_startar() {
    // One after another: the copies in one test would disturb the other.
    forbindelsen_ar_stangd();
    samma_kanal_i_udp_igen();
}

fn forbindelsen_ar_stangd() {
    // This is how it is for one that only drops its own: the copy keeps it open.
    let server = channel();
    let plain = TcpStream::connect(("127.0.0.1", server.port)).unwrap();
    while server.connections() < 1 {
        std::thread::yield_now();
    }
    assert_eq!(while_starting(|| (drop(plain), server.open_now()).1), 1, "kopian ska finnas, annars provar det här inget");

    // The one that reads drops its own, and the one that changes channel opens a new one.
    let server = channel();
    let mut feed = Feed::new(&server.url("/1.ts"), Options::default()).unwrap();
    assert!(matches!(feed.read(&mut [0; 9000]), Ok(Chunk::Data(_))));
    assert_eq!(while_starting(|| (drop(feed), server.open_now()).1), 0);

    let server = channel();
    let net = |path: &str| Source::Net(Box::new(Feed::new(&server.url(path), Options::default()).unwrap()));
    let wait = |count| {
        let begun = Instant::now();
        while server.requests().len() < count {
            assert!(begun.elapsed() < Duration::from_secs(20));
            std::thread::sleep(Duration::from_millis(1));
        }
    };
    let player = Player::open(net("/1.ts"), Box::new(|| Box::new(Silent::new(1.0))));
    wait(1);
    while_starting(|| {
        player.change(net("/2.ts"));
        wait(2);
        assert_eq!(server.open_now(), 1);
        drop(player);
        assert_eq!(server.open_now(), 0);
    });
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// The port of a UDP channel is also left in the copy. The one that changes back has to wait a little.
fn samma_kanal_i_udp_igen() {
    let port = UdpSocket::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    let open = || {
        let mut feed = Feed::new(&format!("udp://@127.0.0.1:{port}"), Options::default()).unwrap();
        let (cancel, sender) = (feed.cancel(), UdpSocket::bind("127.0.0.1:0").unwrap());
        let done = std::sync::atomic::AtomicBool::new(false);
        std::thread::scope(|scope| {
            scope.spawn(|| {
                let begun = Instant::now();
                while !done.load(std::sync::atomic::Ordering::SeqCst) && begun.elapsed() < Duration::from_secs(20) {
                    let _ = sender.send_to(&[[0x47].as_slice(), &[0xff; 187]].concat(), ("127.0.0.1", port));
                    std::thread::sleep(Duration::from_millis(5));
                }
                cancel.cancel();
            });
            let result = feed.read(&mut [0; 9000]);
            done.store(true, std::sync::atomic::Ordering::SeqCst);
            assert!(matches!(result, Ok(Chunk::Data(_))), "{result:?}");
        });
        feed
    };
    let first = open();
    let begun = Instant::now();
    while_starting(|| {
        drop(first);
        assert!(UdpSocket::bind(("127.0.0.1", port)).is_err(), "kopian ska hålla porten");
    });
    // The child is finished here, so a new copy gets to hold the port while we open again.
    let held = UdpSocket::bind(("127.0.0.1", port)).unwrap();
    std::thread::scope(|scope| {
        scope.spawn(move || (std::thread::sleep(Duration::from_millis(200)), drop(held)));
        drop(open());
    });
    println!("{:?}", begun.elapsed());
}
