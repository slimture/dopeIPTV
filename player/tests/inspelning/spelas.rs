//! Recording of what is already playing, from the same connection.
use super::avbrott::channel;
use super::common::Temp;
use super::server::{Server, live, respond};
use super::{FILM, Line, film, lines, net, sound, wanted, whole};
use dopeplayer::audio::silent::Silent;
use dopeplayer::player::{Player, Poll};
use dopeplayer::record::Phase;
use std::io::Write;
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

pub fn player() -> Player {
    Player::new(Box::new(|| Box::new(Silent::new(1.0))))
}

/// Plays until `enough`, as an app does.
pub fn play(player: &Player, name: &str, mut enough: impl FnMut(&Player) -> bool) {
    let begun = Instant::now();
    while !enough(player) {
        assert!(begun.elapsed() < Duration::from_secs(60), "{name}: {:?}, {:?}", player.recording(), player.error());
        match player.poll(Instant::now()) {
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(5))),
            Poll::Show(_) => {}
            Poll::Ended => std::thread::sleep(Duration::from_millis(5)),
        }
    }
}

/// What the player itself says it has been through.
pub fn log(player: &Player) -> Vec<String> {
    let mut last = 0;
    std::iter::from_fn(|| {
        let (number, time, event) = player.event(last)?;
        last = number;
        Some(format!("{:.1} s: {event}", time.as_secs_f64()))
    })
    .collect()
}

pub fn after(seconds: f64) -> impl FnMut(&Player) -> bool {
    let begun = Instant::now();
    move |_| begun.elapsed().as_secs_f64() > seconds
}

pub fn over(player: &Player) -> bool {
    player.recording().is_some_and(|r| matches!(r.phase, Phase::Done | Phase::Failed))
}

/// A continuous piece of the original, untouched. Returns where it started, in seconds.
pub fn piece_of(name: &str, right: &[Line], ours: &[Line]) -> f64 {
    let begins = ours[0].pieces[0].pts.unwrap();
    let first = right[0].pieces.iter().find(|p| p.hash == ours[0].pieces[0].hash).and_then(|p| p.pts).unwrap();
    assert!(ours[0].pieces[0].key && right.len() == ours.len(), "{name}");
    for (right, ours) in right.iter().zip(ours) {
        let want = wanted(right, first);
        assert!(want.len() >= ours.pieces.len() && ours.pieces.len() > 50, "{name}, {}", right.codec);
        for (n, (a, b)) in want.iter().zip(&ours.pieces).enumerate() {
            let moved = (b.pts.unwrap() - a.pts.unwrap(), b.dts.unwrap() - a.dts.unwrap());
            assert_eq!((&a.hash, moved), (&b.hash, (begins - first, begins - first)), "{name}, {} paket {n}", right.codec);
        }
    }
    (first - right[0].pieces[0].pts.unwrap()) as f64 / 90_000.0
}

#[test]
fn en_kanal_spelas_in_utan_en_forbindelse_till() {
    let data = film(20, FILM);
    let from = Temp::with("fran-spelas.ts", &data);
    let begun = Instant::now();
    let server = Server::single(move |r, s| match &r.path[..] {
        "/1.ts" => channel(s, &data, begun, 1.0, 0.0, 20.0),
        _ => respond(s, "404 Not Found", "", b""),
    });
    let (one, two) = (Temp::new("till-spelas-1.ts"), Temp::new("till-spelas-2.ts"));
    let player = player();
    assert_eq!(player.record(&one.0), Err("there is nothing to record".into()));
    assert_eq!(player.recording(), None);
    player.change(net(&server.url("/1.ts")));
    play(&player, "start", |p| p.stats().shown > 25);
    player.record(&one.0).unwrap();
    assert_eq!(player.record(&two.0), Err("a recording is already in progress".into()));
    // A pause stops the picture but not the recording.
    play(&player, "spelar", after(2.0));
    player.pause(true);
    let before = player.recording().unwrap();
    play(&player, "paus", after(2.0));
    let status = player.recording().unwrap();
    assert!(status.seconds > before.seconds + 1.4 && status.phase == Phase::Recording, "{before:?} {status:?}");
    player.pause(false);
    play(&player, "spelar", after(1.0));
    player.stop_recording();
    play(&player, "klart", over);
    let first = player.recording().unwrap();
    // One more, which ends when the channel is changed.
    player.record(&two.0).unwrap();
    play(&player, "igen", after(3.0));
    let stats = player.stats();
    player.change(net(&server.url("/2.ts")));
    play(&player, "byte", over);
    let second = player.recording().unwrap();
    assert_eq!((stats.dropped, stats.damaged, stats.reconnects), (0, 0, 0));
    drop(player);
    let right = lines(&from.0);
    for (name, file, status) in [("ett", &one, first), ("två", &two, second)] {
        assert_eq!((status.phase, status.joined, status.skipped, status.dropped, &status.error), (Phase::Done, 0, 0, 0, &None), "{name}: {status:?}");
        sound(name, &file.0);
        let began = piece_of(name, &right, &lines(&file.0));
        println!("{name}: från {began:.2} s in i sändningen, {:.2} s lång", status.seconds);
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// Over forty MB per second, for ten seconds.
static HEAVY: LazyLock<Arc<Vec<u8>>> = LazyLock::new(|| {
    let data = film(10, &["-map", "0", "-map", "1", "-vf", "scale=1280:720,noise=alls=100:allf=t", "-c:v", "mpeg2video", "-q:v", "1", "-qmin", "1", "-g", "12", "-c:a", "mp2"]);
    println!("{} MB på tio sekunder", data.len() >> 20);
    assert!(data.len() > 300 << 20, "provet är för lätt");
    Arc::new(data)
});

/// Sends it at its own pace, and then keeps the connection open.
fn heavy() -> Server {
    let data = HEAVY.clone();
    Server::single(move |_, s| {
        let _ = s.write_all(b"HTTP/1.1 200 OK\r\n\r\n");
        let begun = Instant::now();
        live(s, &data, 0, data.len(), || (begun.elapsed().as_secs_f64() / 10.0).min(1.0)) && live(s, &[0], 0, 1, || 0.0)
    })
}

/// A disk that stands still for six seconds: the picture keeps going, the memory has a limit, and
/// the file is joined where no more fit.
#[cfg(unix)]
#[test]
fn trog_disk_stor_inte_det_som_spelas() {
    trog_disk("trög", 0);
}

/// Then it waits in memory, until no more fits there either.
#[cfg(unix)]
#[test]
fn trog_disk_nar_sandningen_sparas() {
    trog_disk("trög-minnet", 100 << 20);
}

#[cfg(unix)]
fn trog_disk(name: &str, kept: usize) {
    let server = heavy();
    let (pipe, to) = (Temp::new(&format!("{name}.pipe")), Temp::new(&format!("{name}.ts")));
    assert!(std::process::Command::new("mkfifo").arg(&pipe.0).status().unwrap().success());
    let (from, copy) = (pipe.0.clone(), to.0.clone());
    let disk = std::thread::spawn(move || {
        let mut slow = std::fs::File::open(from).unwrap();
        std::thread::sleep(Duration::from_secs(6));
        std::io::copy(&mut slow, &mut std::fs::File::create(copy).unwrap()).unwrap()
    });
    let player = player();
    player.change(super::minnet::kept(&server.url("/1.ts"), kept));
    play(&player, "start", |p| p.stats().shown > 5);
    player.record(&pipe.0).unwrap();
    play(&player, "trög", |p| p.recording().unwrap().joined > 0);
    play(&player, "vidare", after(1.0));
    player.stop_recording();
    play(&player, "klart", over);
    let (status, stats) = (player.recording().unwrap(), player.stats());
    println!("{name}: {status:?}, {stats:?}, {:?}", log(&player));
    assert_eq!((status.phase, &status.error, disk.join().unwrap()), (Phase::Done, &None, status.bytes));
    assert!((status.dropped > 0) == (kept == 0) && stats.stalls == 0 && stats.reconnects == 0);
    drop(player);
    sound(name, &to.0);
}

/// A pause that is longer than the player's buffer: the file gets everything, the player skips.
#[test]
fn lang_paus_i_en_tung_kanal() {
    lang_paus("tung", 0);
}

/// The pause is longer than the memory too.
#[test]
fn lang_paus_nar_sandningen_sparas() {
    lang_paus("tung-minnet", 100 << 20);
}

fn lang_paus(name: &str, kept: usize) {
    let data = HEAVY.clone();
    let from = Temp::with(&format!("fran-{name}.ts"), &data);
    let server = heavy();
    let to = Temp::new(&format!("till-{name}.ts"));
    let player = player();
    player.change(super::minnet::kept(&server.url("/1.ts"), kept));
    play(&player, "start", |p| p.stats().shown > 5);
    player.record(&to.0).unwrap();
    player.pause(true);
    play(&player, "paus", |p| p.recording().unwrap().seconds > 8.0);
    player.pause(false);
    let shown = player.stats().shown;
    play(&player, "vidare", after(3.0));
    assert!(player.stats().shown > shown + 30, "{:?} {:?}", player.stats(), log(&player));
    player.stop_recording();
    play(&player, "klart", over);
    let status = player.recording().unwrap();
    assert_eq!((status.phase, status.joined, status.skipped, status.dropped), (Phase::Done, 0, 0, 0), "{status:?}");
    drop(player);
    piece_of(name, &lines(&from.0), &lines(&to.0));
    assert_eq!(server.most_open(), 1);
}

/// Whoever seeks in a film gets what is read before and after, in one piece. The film is
/// larger than what is read ahead, and the file is done when the film has been read.
#[test]
fn spolning_fogas_ihop() {
    let data = film(20, &["-map", "0", "-map", "1", "-vf", "noise=alls=100:allf=t", "-c:v", "mpeg2video", "-q:v", "1", "-qmin", "1", "-g", "12", "-c:a", "mp2"]);
    assert!(data.len() > 40 << 20, "{}", data.len());
    let (from, to) = (Temp::with("fran-spolad.ts", &data), Temp::new("till-spolad.ts"));
    let player = player();
    player.change(whole(&data));
    play(&player, "start", |p| p.stats().shown > 5);
    player.record(&to.0).unwrap();
    play(&player, "spelar", after(1.0));
    assert!(player.seek(15.0));
    play(&player, "slutet", over);
    let status = player.recording().unwrap();
    println!("spolad: {status:?}");
    assert_eq!((status.phase, status.joined, &status.error), (Phase::Done, 1, &None));
    assert!(status.seconds > 6.0 && status.seconds < 14.0);
    sound("spolad", &to.0);
    // The end is the end of the film.
    let last = |path: &str| lines(path)[0].pieces.last().unwrap().hash.clone();
    assert_eq!(last(&to.0), last(&from.0));
}
