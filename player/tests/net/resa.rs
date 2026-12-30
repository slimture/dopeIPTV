//! The simulated journey (`src/net/simulate.rs`) against a server that sends as fast as it can.
use super::server::Server;
use super::{hasty, packets};
use dopeplayer::net::{Cause, Chunk, Feed, Options};
use std::io::Write;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

#[test]
fn en_resa_bromsar_och_bryter() {
    let server = Server::single(|r, s| {
        // Something new every time, because the same thing again is a file that starts over.
        let data = packets(1000 + r.connection)[188 * r.connection..].to_vec();
        let _ = s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n");
        while s.write_all(&data).is_ok() {}
        false
    });
    let options = Options { response_timeout: Duration::from_secs(3), waits: 0.1, ..hasty() };
    // 1 s at 8 Mbit/s, tunnel, 1 s at 4, silent for good for 2 s, and then good.
    options.simulate.set(Some("0/1,8000,40,ko;0.8,0,40,bu;1,4000,40,ko;2,0,40,dv;90,16000,40,ko".parse().unwrap()));
    let mut feed = Feed::new(&server.url("/1.ts"), options.clone()).unwrap();
    let start = Instant::now();
    let (trouble, no_name) = (feed.trouble(), Arc::new(AtomicBool::new(false)));
    let seen = no_name.clone();
    std::thread::spawn(move || {
        while start.elapsed() < Duration::from_secs(2) {
            if trouble.lock().unwrap().as_ref().is_some_and(|e| e.cause() == Cause::Unreachable) {
                seen.store(true, Ordering::Relaxed);
            }
            std::thread::sleep(Duration::from_millis(5));
        }
    });
    let mut part = vec![0; 64 << 10];
    let (mut sizes, mut lost) = ([0; 6], Vec::new());
    while start.elapsed() < Duration::from_millis(5800) {
        match feed.read(&mut part).unwrap() {
            Chunk::Data(count) => sizes[start.elapsed().as_secs().min(5) as usize] += count,
            Chunk::Lost => lost.push(start.elapsed().as_secs_f64()),
            other => panic!("{other:?}"),
        }
    }
    println!("{sizes:?} {lost:?}");
    assert!((700_000..1_050_000).contains(&sizes[0]), "8 Mbit/s: {sizes:?}");
    assert!(sizes[2] < 700_000 && sizes[3] < 70_000, "{sizes:?}");
    assert!(no_name.load(Ordering::Relaxed), "namnet gick att slå upp i tunneln");
    assert!(lost.len() == 2 && (1.8..2.6).contains(&lost[0]) && lost[1] > 4.8, "{lost:?}");
    // Off while it plays: then it is as fast as the computer.
    options.simulate.set(None);
    let (since, mut fast) = (Instant::now(), 0);
    while since.elapsed() < Duration::from_millis(300) {
        if let Chunk::Data(count) = feed.read(&mut part).unwrap() {
            fast += count;
        }
    }
    assert!(fast > 10_000_000, "{fast}");
    assert!(server.most_open() <= 1);
}
