//! Channel after channel: what a channel took is gone when it is stopped.
use super::{MB, NOW, alone, mb};
use dopeplayer::audio::silent::Silent;
use dopeplayer::player::{Player, Poll, Source};
use std::io::Cursor;
use std::sync::atomic::Ordering::Relaxed;
use std::time::{Duration, Instant};

/// How much memory the process has according to the system.
fn resident() -> usize {
    let text = std::fs::read_to_string("/proc/self/statm").unwrap_or_default();
    text.split(' ').nth(1).and_then(|n| n.parse::<usize>().ok()).map_or(0, |n| n * 4096)
}

/// Plays for a while. Returns the time to the first picture.
fn play(player: &Player, file: &[u8], time: Duration) -> Duration {
    let start = Instant::now();
    player.change(Source::File(Box::new(Cursor::new(file.to_vec()))));
    let mut first = None;
    while start.elapsed() < time || first.is_none() {
        assert!(start.elapsed() < Duration::from_secs(20), "ingen bild");
        match player.poll(Instant::now()) {
            Poll::Show(_) => _ = first.get_or_insert(start.elapsed()),
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(1))),
            Poll::Ended => break,
        }
    }
    first.unwrap()
}

#[test]
fn inget_ligger_kvar_efter_stopp() {
    let _alone = alone();
    for (name, args) in [
        ("H.264", &["-c:v", "libx264", "-preset", "veryfast"][..]), ("HEVC", &["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none"][..]),
    ] {
        let from = ["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=50:duration=4", "-f", "lavfi", "-i", "sine=duration=4", "-c:a", "aac"];
        let file = super::ffmpeg(&[&from[..], args, &["-pix_fmt", "yuv420p", "-f", "mpegts"]].concat(), &[]);
        let (mut at_once, mut gone) = (Vec::new(), Duration::ZERO);
        let (mut left, mut playing, mut system, mut first) = (Vec::new(), 0, Vec::new(), Vec::new());
        for _ in 0..30 {
            let before = NOW.load(Relaxed);
            let player = Player::new(Box::new(|| Box::new(Silent::new(1.0))));
            first.push(play(&player, &file, Duration::from_millis(400)));
            playing = playing.max(NOW.load(Relaxed).saturating_sub(before));
            drop(player);
            at_once.push(NOW.load(Relaxed) as isize - before as isize);
            // The heavy parts are released in other threads, so that whoever stops does not wait.
            let start = Instant::now();
            while NOW.load(Relaxed) as isize - before as isize > MB as isize / 16 && start.elapsed() < Duration::from_secs(3) {
                std::thread::sleep(Duration::from_millis(1));
            }
            gone = gone.max(start.elapsed());
            left.push(NOW.load(Relaxed) as isize - before as isize);
            system.push(mb(resident()) as usize);
        }
        let grown = resident();
        std::thread::sleep(Duration::from_millis(900));
        let rested = resident();
        first.sort();
        println!("{name}: {:.0} MB när den spelar. Kvar genast efter stopp {:.0} MB och inom {gone:.0?} {} byte. Processen {system:?} MB, och en stund senare {:.0}. Första bilden {:.1} ms",
            mb(playing), mb(at_once.iter().copied().max().unwrap_or(0).max(0) as usize), left.iter().max().unwrap(), mb(rested), first[15].as_secs_f64() * 1e3);
        assert!(rested <= grown + MB, "{name}: {:.0} MB blev {:.0}", mb(grown), mb(rested));
        assert!(left[1..].iter().all(|l| *l < MB as isize / 16), "{name}: {left:?}");
    }
}
