//! Tests the GPU while a film plays in software: every answer the test can give,
//! what aborts it, and that it never disturbs what is playing.
#[path = "common/kort.rs"]
mod common;
#[path = "gpu/mod.rs"]
mod gpu;
#[allow(dead_code)]
#[path = "common/mod.rs"]
mod verktyg;

use common::{Break, Log, choice};
use dopeplayer::audio::silent::Silent;
use dopeplayer::player::{Load, Player, Poll, Source, Trial};
use dopeplayer::demux::{Demuxer, auto::Auto, keys::Keys};
use dopeplayer::video::card::trial::{LEAST, Outcome, Verdict, sum};
use dopeplayer::video::card::{self, Choice, Fault, Maker};
use dopeplayer::video::{Decoder, Picture, effort};
use gpu::drivrutin::{Fail, Setup};
use std::io::Cursor;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::sync_channel;
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

/// Only one GPU test at a time runs in a process, and the tests measure real time. If a picture is
/// dropped because the computer kept our threads waiting it is redone: then it is right that the GPU
/// test is aborted.
fn alone(test: impl Fn()) {
    static ONE: Mutex<()> = Mutex::new(());
    let _one = ONE.lock().unwrap_or_else(|e| e.into_inner());
    verktyg::fair(test);
}

const X264: [&str; 6] = ["-c:v", "libx264", "-preset", "veryfast", "-x264-params", "keyint=25:bframes=2:threads=2"];
const X265: [&str; 6] = ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25:bframes=2"];

fn film(seconds: u32, size: &str, format: &str, extra: &[&str]) -> Vec<u8> {
    let picture = format!("testsrc2=size={size}:rate=25:duration={seconds}");
    let sound = format!("sine=frequency=440:sample_rate=48000:duration={seconds}");
    let mut args = vec!["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound, "-pix_fmt", format];
    args.extend(extra);
    if !extra.contains(&"-f") {
        args.extend(["-c:a", "mp2", "-f", "mpegts"]);
    }
    verktyg::ffmpeg(&args, &[])
}

/// Where the CPU time must be visible. Wine counts it in steps of 10 ms, and does not reach a single
/// one with a small film.
const HEAVY: &str = if cfg!(windows) { "1280x720" } else { "320x240" };

static H264: LazyLock<Vec<u8>> = LazyLock::new(|| film(45, "320x240", "yuv420p", &X264));

fn source(film: &[u8]) -> Source {
    Source::Stream(Box::new(Cursor::new(film.to_vec())))
}

fn player(film: &[u8]) -> Player {
    Player::open(source(film), Box::new(|| Box::new(Silent::new(1.0))))
}

/// Keeps playing until `done` says yes, and returns how long it took.
fn play(player: &Player, most: f64, mut done: impl FnMut(&Player) -> bool) -> Duration {
    let begun = Instant::now();
    while !done(player) {
        assert!(begun.elapsed().as_secs_f64() < most, "blir aldrig klart: {:?}, {:?}", player.trial(), events(player));
        match player.poll(Instant::now()) {
            Poll::Show(_) => {}
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(5))),
            Poll::Ended => std::thread::sleep(Duration::from_millis(5)),
        }
    }
    begun.elapsed()
}

fn events(player: &Player) -> Vec<String> {
    let mut after = 0;
    std::iter::from_fn(|| player.event(after).map(|(n, _, event)| (after = n, event.to_string()).1)).collect()
}

fn begin(player: &Player) {
    play(player, 20.0, |p| p.stats().shown > 10);
}

fn answer(player: &Player) -> Option<Outcome> {
    if let Trial::Done { outcome, .. } = player.trial() { Some(outcome) } else { None }
}

/// Tests the GPU, and returns the answer. The playback must not have dropped anything.
fn tried(player: &Player, maker: Maker, what: &str) -> Outcome {
    assert!(player.try_card_on(maker), "{what}: {:?}", player.trial());
    let time = play(player, 25.0, |p| answer(p).is_some());
    let outcome = answer(player).unwrap();
    println!("{what}: {outcome:?} efter {:.1} s, {:?}", time.as_secs_f64(), player.load());
    outcome
}

fn untouched(player: &Player, what: &str) {
    let stats = player.stats();
    assert_eq!((stats.dropped, stats.damaged), (0, 0), "{what}: {stats:?}");
    assert!(events(player).iter().all(|e| !e.contains("http")));
}

fn fake(log: &Arc<Log>, fails: Option<(usize, Break)>) -> Maker {
    let Choice::Engine(maker, _) = choice(log, Duration::from_secs(600), move |_| fails) else { unreachable!() };
    maker
}

fn vulkan(setup: Setup) -> (Maker, gpu::Cards) {
    let cards = gpu::cards(Duration::from_secs(600), move |_| setup);
    let Choice::Engine(maker, _) = &cards.choice else { unreachable!() };
    (maker.clone(), cards)
}

#[test]
fn varje_format_klarar_det() {
    alone(varje_format_klarar_det_en_gang);
}

fn varje_format_klarar_det_en_gang() {
    let mkv = ["-c:a", "aac", "-f", "matroska"];
    let vp9 = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "1M", "-g", "25"];
    let av1 = ["-c:v", "libsvtav1", "-preset", "12", "-crf", "40", "-g", "25"];
    for (what, format, extra) in [
        ("H.264", "yuv420p", X264.to_vec()),
        ("HEVC", "yuv420p", X265.to_vec()),
        ("HEVC, tio bitar", "yuv420p10le", X265.to_vec()),
        ("VP9", "yuv420p", [&vp9[..], &mkv].concat()),
        ("AV1", "yuv420p", [&av1[..], &mkv].concat()),
        ("AV1, tio bitar", "yuv420p10le", [&av1[..], &mkv].concat()),
    ] {
        let film = film(30, HEAVY, format, &extra);
        let player = player(&film);
        begin(&player);
        let (maker, cards) = vulkan(Setup::default());
        #[cfg_attr(target_vendor = "apple", allow(unused_mut))]
        let mut makers = vec![("Vulkan", maker)];
        #[cfg(not(target_vendor = "apple"))]
        let surfaces = gpu::ytor::makers(gpu::ytor::Setup::default());
        #[cfg(not(target_vendor = "apple"))]
        makers.extend(surfaces.iter().map(|(name, maker, _)| (*name, maker.clone())));
        for (name, maker) in makers {
            let what = format!("{what}, {name}");
            let outcome = tried(&player, maker, &what);
            assert_eq!(outcome.verdict, Verdict::Good, "{what}: {outcome:?}");
            assert!(outcome.compared >= 40 && outcome.time > 0.0 && !outcome.name.is_empty() && !outcome.driver.is_empty(), "{what}: {outcome:?}");
            let Trial::Done { software, interval, .. } = player.trial() else { unreachable!() };
            assert!((interval - 40.0).abs() < 0.5 && software > 0.0, "{what}: {interval} {software}");
            untouched(&player, &what);
        }
        assert!(cards.sound(what) > 40);
        #[cfg(not(target_vendor = "apple"))]
        for (name, _, worlds) in &surfaces {
            worlds.lock().unwrap().iter().for_each(|w| assert_eq!(*w.wrong.lock().unwrap(), Vec::<String>::new(), "{what}, {name}"));
        }
    }
}

/// No GPU has H.264 in ten bits, and the decoder says so itself.
#[test]
fn tio_bitar_i_h264() {
    alone(tio_bitar_i_h264_en_gang);
}

fn tio_bitar_i_h264_en_gang() {
    let film = film(12, "320x240", "yuv420p10le", &X264);
    let player = player(&film);
    begin(&player);
    let (maker, _cards) = vulkan(Setup::default());
    let outcome = tried(&player, maker, "H.264, tio bitar");
    assert_eq!(outcome.verdict, Verdict::Unsupported, "{outcome:?}");
    untouched(&player, "H.264, tio bitar");
}

#[test]
fn varje_svar() {
    alone(varje_svar_en_gang);
}

fn varje_svar_en_gang() {
    let player = player(&H264);
    begin(&player);
    let log = Arc::new(Log::default());
    for (what, fails, verdict) in [
        ("rätt", None, Verdict::Good),
        ("en punkt fel", Some((20, Break::Flip)), Verdict::Wrong),
        ("långsamt", Some((0, Break::Slow)), Verdict::Slow),
        // Above the limit of 24 ms together, but they are done at the same time during playback.
        ("långt till minnet", Some((0, Break::Fetch)), Verdict::Good),
        ("klarar inte strömmen", Some((0, Break::Never)), Verdict::Unsupported),
        ("tappas", Some((5, Break::Answer)), Verdict::NotNow),
        ("vår kod går sönder", Some((5, Break::Panic)), Verdict::NotNow),
    ] {
        let outcome = tried(&player, fake(&log, fails), what);
        assert_eq!(outcome.verdict, verdict, "{what}: {outcome:?}");
        assert_eq!(outcome.why.is_empty(), verdict == Verdict::Good);
        if matches!(verdict, Verdict::Good | Verdict::Wrong | Verdict::Slow) {
            assert!(outcome.compared >= LEAST && outcome.name == "låtsaskort");
        }
        if fails.is_some_and(|f| f.1 == Break::Fetch) {
            assert!((14.0..24.0).contains(&outcome.time), "{what}: {outcome:?}");
        }
        untouched(&player, what);
        common::sound(&log);
    }
    let missing: Maker = Arc::new(|_| Err(Fault::Missing("no GPU".into())));
    assert_eq!(tried(&player, missing, "no GPU").verdict, Verdict::NoCard);
    untouched(&player, "no GPU");
    let told = events(&player).iter().filter(|e| e.contains("the test of the GPU")).count();
    assert_eq!(told, 8, "{:?}", events(&player));
}

/// The GPU never answers for a picture. Our own code notices after a couple of seconds.
#[test]
fn en_bild_som_aldrig_blir_klar() {
    alone(en_bild_som_aldrig_blir_klar_en_gang);
}

fn en_bild_som_aldrig_blir_klar_en_gang() {
    let player = player(&H264);
    begin(&player);
    let (hangs, _cards) = vulkan(Setup { fail: Some((Fail::Hang, 10)), ..Setup::default() });
    for (what, maker) in [("låtsaskort", fake(&Arc::default(), Some((10, Break::Hang)))), ("Vulkan", hangs)] {
        assert_eq!(tried(&player, maker, what).verdict, Verdict::Silent);
        untouched(&player, what);
    }
}

/// Releases the driver, also when the test fails.
struct Free(Arc<AtomicBool>);

impl Drop for Free {
    fn drop(&mut self) {
        self.0.store(true, Ordering::Relaxed);
    }
}

/// A driver that does not return from a call until it is released.
fn stuck() -> (Maker, Free) {
    let free = Arc::new(AtomicBool::new(false));
    let wait = free.clone();
    let maker: Maker = Arc::new(move |_| {
        while !wait.load(Ordering::Relaxed) {
            std::thread::sleep(Duration::from_millis(5));
        }
        Err(Fault::Gone("till slut".into()))
    });
    (maker, Free(free))
}

#[test]
fn en_drivrutin_som_sitter_fast() {
    alone(en_drivrutin_som_sitter_fast_en_gang);
}

fn en_drivrutin_som_sitter_fast_en_gang() {
    let player = player(&H264);
    begin(&player);
    let (maker, free) = stuck();
    assert_eq!(tried(&player, maker, "sitter fast").verdict, Verdict::Silent);
    untouched(&player, "sitter fast");
    // No new test gets stuck in the same place, and the answer comes directly.
    assert!(!player.try_card_on(fake(&Arc::default(), None)));
    assert_eq!(answer(&player).unwrap().verdict, Verdict::Silent);
    // Whoever has chosen the GPU gets the software instead of getting stuck.
    player.use_card(Choice::parse("auto").unwrap());
    player.change(source(&H264));
    begin(&player);
    assert!(events(&player).iter().any(|e| e.contains("does not answer")), "{:?}", events(&player));
    player.use_card(Choice::No);
    let begun = Instant::now();
    drop(player);
    assert!(begun.elapsed() < Duration::from_millis(400), "{:?}", begun.elapsed());
    drop(free);
    std::thread::sleep(Duration::from_millis(100));
    let again = self::player(&H264);
    begin(&again);
    assert_eq!(tried(&again, fake(&Arc::default(), None), "efteråt").verdict, Verdict::Good);
}

/// Aborts at different points in the test: while it collects, and while the GPU decodes.
#[test]
fn byte_och_stangning_mitt_i() {
    alone(byte_och_stangning_mitt_i_en_gang);
}

fn byte_och_stangning_mitt_i_en_gang() {
    let log = Arc::new(Log::default());
    for wait in [0, 1500, 2600, 3200] {
        for close in [false, true] {
            let player = player(&H264);
            begin(&player);
            assert!(player.try_card_on(fake(&log, Some((0, Break::Slow)))));
            assert!(player.try_card_on(fake(&log, None)), "ett prov pågår redan");
            let begun = Instant::now();
            play(&player, 10.0, |_| begun.elapsed() >= Duration::from_millis(wait));
            let begun = Instant::now();
            if close {
                drop(player);
                assert!(begun.elapsed() < Duration::from_millis(400), "{:?}", begun.elapsed());
            } else {
                player.change(source(&H264));
                assert!(begun.elapsed() < Duration::from_millis(100), "{:?}", begun.elapsed());
                assert_eq!(player.trial(), Trial::None);
                begin(&player);
                assert_eq!((player.trial(), player.stats().dropped), (Trial::None, 0));
                // The previous test is gone, so a new one can be made.
                assert_eq!(tried(&player, fake(&log, None), "efter bytet").verdict, Verdict::Good);
                untouched(&player, "efter bytet");
            }
            let begun = Instant::now();
            while log.alive.load(Ordering::Relaxed) > 0 {
                assert!(begun.elapsed().as_secs() < 5, "kortet släpps inte");
                std::thread::sleep(Duration::from_millis(5));
            }
        }
    }
    common::sound(&log);
}

#[test]
fn det_som_inte_gar_att_prova() {
    alone(det_som_inte_gar_att_prova_en_gang);
}

fn det_som_inte_gar_att_prova_en_gang() {
    let log = Arc::new(Log::default());
    let quiet = Player::new(Box::new(|| Box::new(Silent::new(1.0))));
    assert_eq!(quiet.trial(), Trial::None);
    assert!(!quiet.try_card_on(fake(&log, None)));
    assert_eq!(answer(&quiet).unwrap().verdict, Verdict::NotNow);
    // No GPU decodes the format.
    let old = film(8, "320x240", "yuv420p", &["-c:v", "mpeg2video", "-g", "12"]);
    let player = player(&old);
    begin(&player);
    assert!(!player.try_card_on(fake(&log, None)));
    assert_eq!(answer(&player).unwrap().verdict, Verdict::Unsupported);
    // The GPU is already decoding.
    player.use_card(choice(&log, Duration::from_secs(600), |_| None));
    player.change(source(&H264));
    begin(&player);
    assert!(player.load().on_card && !player.try_card_on(fake(&log, None)));
    assert_eq!(answer(&player).unwrap().verdict, Verdict::NotNow);
    // The film ends before there is anything to test.
    player.use_card(Choice::No);
    player.change(source(&film(4, "320x240", "yuv420p", &X264)));
    play(&player, 20.0, |p| p.stats().shown > 85);
    assert!(player.try_card_on(fake(&log, None)) || answer(&player).is_some());
    play(&player, 25.0, |p| answer(p).is_some());
    assert_eq!(answer(&player).unwrap().verdict, Verdict::NotNow);
    assert_eq!(log.opened.load(Ordering::Relaxed), 1, "kortet öppnades bara av spelaren");
}

/// Whoever shows the pictures does not keep up: then the test is aborted at once.
#[test]
fn en_bild_for_sent_avbryter() {
    alone(en_bild_for_sent_avbryter_en_gang);
}

fn en_bild_for_sent_avbryter_en_gang() {
    let log = Arc::new(Log::default());
    let player = player(&H264);
    begin(&player);
    assert!(player.try_card_on(fake(&log, Some((0, Break::Slow)))));
    let begun = Instant::now();
    play(&player, 10.0, |_| begun.elapsed() > Duration::from_millis(500));
    assert_eq!(player.trial(), Trial::Working);
    std::thread::sleep(Duration::from_millis(300));
    play(&player, 1.0, |p| answer(p).is_some());
    let outcome = answer(&player).unwrap();
    assert_eq!(outcome.verdict, Verdict::NotNow, "{outcome:?}");
    assert!(outcome.why.contains("too late"), "{outcome:?}");
    // Pictures have just been dropped, so now only what is worse than before aborts. The thread from the
    // aborted test is gone shortly after the answer, and only then is it possible to start over.
    let begun = Instant::now();
    while !player.try_card_on(fake(&log, None)) {
        assert!(begun.elapsed() < Duration::from_millis(200), "{:?}", player.trial());
        std::thread::sleep(Duration::from_millis(1));
    }
    let before = player.stats().dropped;
    assert_eq!(tried(&player, fake(&log, None), "efter tappade bilder").verdict, Verdict::Good);
    assert_eq!(player.stats().dropped, before);
}

/// How much memory the process has, in kB.
fn memory() -> Option<i64> {
    let text = std::fs::read_to_string("/proc/self/status").ok()?;
    text.lines().find_map(|l| l.strip_prefix("VmRSS:"))?.trim().trim_end_matches(" kB").parse().ok()
}

#[test]
fn manga_prov_i_rad_vaxer_inte() {
    // Each new thread can get an arena of its own from glibc, and they grow differently from time to time.
    // It looks like a leak but is not. With a single arena the memory stands completely still, so
    // the test reruns itself with that. glibc reads the setting only when the program starts.
    const ONE: &str = "MALLOC_ARENA_MAX";
    if cfg!(target_os = "linux") && std::env::var_os(ONE).is_none() {
        return alone(|| {
            let mut again = std::process::Command::new(std::env::current_exe().unwrap());
            again.args(["--exact", "manga_prov_i_rad_vaxer_inte", "--nocapture"]).env(ONE, "1");
            assert!(again.status().unwrap().success());
        });
    }
    alone(manga_prov_i_rad_vaxer_inte_en_gang);
}

fn manga_prov_i_rad_vaxer_inte_en_gang() {
    let film = film(60, "640x360", "yuv420p", &X264);
    let player = player(&film);
    begin(&player);
    let log = Arc::new(Log::default());
    let mut sizes = Vec::new();
    for n in 0..14 {
        assert_eq!(tried(&player, fake(&log, None), &format!("prov {n}")).verdict, Verdict::Good);
        sizes.extend(memory());
    }
    untouched(&player, "många prov");
    common::sound(&log);
    println!("minne efter varje prov, kB: {sizes:?}");
    // The threads' arenas grow in single steps of a few MB. Something that is left behind grows every time:
    // the packets from one test are several hundred kB, and a single picture 345.
    let grew = sizes.windows(2).skip(3).filter(|w| w[1] - w[0] > 200).count();
    assert!(grew <= 4, "{sizes:?}");
}

/// The numbers that say how close to the limit the software is.
#[test]
fn belastningen_ar_rimlig() {
    alone(belastningen_ar_rimlig_en_gang);
}

fn belastningen_ar_rimlig_en_gang() {
    let player = player(&film(45, HEAVY, "yuv420p", &X264));
    assert_eq!(player.load().share, None);
    begin(&player);
    // Wine counts each thread's time in steps of 10 ms, so there it can take a while before anything shows.
    play(&player, 20.0, |p| p.load().share.is_some_and(|share| share > 0.0 || cfg!(not(windows))));
    let Load { share, picture, interval, cores, skipped, lately, on_card, .. } = player.load();
    assert!(share.is_some_and(|s| s > 0.0 && s < 0.3) && picture > 0.0 && (interval - 40.0).abs() < 1.0 && cores > 0, "{:?}", player.load());
    assert_eq!((skipped, lately, on_card), (0, 0, false));
    player.set_speed(2.0);
    let fast = player.load();
    assert!((fast.interval - 20.0).abs() < 1.0 && fast.share > share, "{fast:?}");
}

/// Where the limit is: raises the speed one step at a time until pictures are skipped. Run separately
/// with different numbers of cores, like `taskset -c 8,9 ... mat_gransen --ignored`. DOPE_MATFILM is a
/// film of your own, and DOPE_MATFART the speeds, like "0.5 0.75 1".
#[test]
#[ignore]
fn mat_gransen() {
    let film = std::env::var("DOPE_MATFILM").map_or_else(|_| film(60, "1920x1080", "yuv420p", &X264), |f| std::fs::read(f).unwrap());
    let player = player(&film);
    begin(&player);
    let mut before = player.stats().dropped;
    let speeds = std::env::var("DOPE_MATFART").unwrap_or("0.5 0.75 1 1.5 2 3 4".into());
    for speed in speeds.split(' ').map(|n| n.parse().unwrap()) {
        player.set_speed(speed);
        let begun = Instant::now();
        let (mut most, mut strain) = (0f64, Vec::new());
        while begun.elapsed().as_secs() < 5 && !matches!(player.poll(Instant::now()), Poll::Ended) {
            std::thread::sleep(Duration::from_millis(1));
            let load = player.load();
            most = most.max(load.share.unwrap_or(0.0));
            if strain.last() != Some(&load.strain()) {
                strain.push(load.strain());
            }
        }
        let (load, dropped) = (player.load(), player.stats().dropped);
        println!("fart {speed:.2}: {:.2}, som mest {most:.2}, {:.1} ms av {:.1} på {} kärnor, {} överhoppade, {} knappa, {} tappade, {strain:?}",
            load.share.unwrap_or(0.0), load.picture, load.interval, load.cores, load.lately, load.thin, dropped - before);
        before = dropped;
    }
}

/// What the test costs in time and memory, with a large film. DOPE_MATFILM as above.
#[test]
#[ignore]
fn mat_kostnaden() {
    let film = std::env::var("DOPE_MATFILM").map_or_else(|_| film(60, "3840x2160", "yuv420p10le", &X265), |f| std::fs::read(f).unwrap());
    let player = player(&film);
    begin(&player);
    let ticks = || {
        let text = std::fs::read_to_string("/proc/self/stat").unwrap();
        let rest: Vec<f64> = text.rsplit(')').next().unwrap().split_whitespace().skip(11).take(2).map(|n| n.parse().unwrap()).collect();
        (rest[0] + rest[1]) * 10.0
    };
    // Opens and fails directly: what is left is collecting and counting.
    let collects: Maker = Arc::new(|_| Err(Fault::Never("bara samlar".into())));
    for (what, maker) in [("inget prov", None), ("bara samlar", Some(collects)), ("låtsaskort", Some(fake(&Arc::default(), None))), ("inget prov", None)] {
        let (cpu, begun, start) = (ticks(), Instant::now(), memory().unwrap_or(0));
        let mut most = start;
        if let Some(maker) = maker {
            assert!(player.try_card_on(maker));
        }
        play(&player, 10.0, |p| {
            most = most.max(memory().unwrap_or(0));
            begun.elapsed().as_secs() >= 8 && p.trial() != Trial::Working
        });
        println!("{what}: {:.0} ms processortid på {:.1} s, minnet {} MB och som mest {} MB, {:?}, {:?}", ticks() - cpu, begun.elapsed().as_secs_f64(), start / 1024, most / 1024, player.trial(), player.stats().dropped);
    }
}

/// The computer's own GPU. The answer depends on the computer, so it is printed. A GPU that says it can
/// handle the stream must have done every picture right, and what is playing may never be disturbed.
#[test]
#[ignore = "kräver ett riktigt grafikkort"]
fn datorns_eget_kort() {
    alone(datorns_eget_kort_en_gang);
}

fn datorns_eget_kort_en_gang() {
    let mkv = ["-c:a", "aac", "-f", "matroska"];
    let vp9 = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "3M", "-g", "25"];
    let av1 = ["-c:v", "libsvtav1", "-preset", "12", "-crf", "40", "-g", "25"];
    for (what, size, format, extra) in [
        ("H.264 720p", "1280x720", "yuv420p", X264.to_vec()),
        ("H.264 1080p", "1920x1080", "yuv420p", X264.to_vec()),
        ("H.264, tio bitar", "1280x720", "yuv420p10le", X264.to_vec()),
        ("HEVC 1080p", "1920x1080", "yuv420p", X265.to_vec()),
        ("HEVC 4K, tio bitar", "3840x2160", "yuv420p10le", X265.to_vec()),
        ("VP9 720p", "1280x720", "yuv420p", [&vp9[..], &mkv].concat()),
        ("AV1 720p", "1280x720", "yuv420p", [&av1[..], &mkv].concat()),
    ] {
        let film = film(20, size, format, &extra);
        let player = player(&film);
        begin(&player);
        if player.try_card() {
            play(&player, 25.0, |p| answer(p).is_some());
        }
        let outcome = answer(&player).unwrap();
        println!("MÄTT {what}: {outcome:?}, {:?}", player.load());
        assert!(!matches!(outcome.verdict, Verdict::Wrong | Verdict::Silent), "{what}: {outcome:?}");
        untouched(&player, what);
    }
}

/// Where the time for a picture on the computer's own GPU goes, in HEVC 4K ten bits or DOPE_MATFILM,
/// with ordinary threads and with threads that let everything else go first. Nothing plays meanwhile.
#[test]
#[ignore = "kräver ett riktigt grafikkort"]
fn mat_delarna() {
    let film = std::env::var("DOPE_MATFILM").map_or_else(|_| film(4, "3840x2160", "yuv420p10le", &X265), |f| std::fs::read(f).unwrap());
    let mut demuxer = Auto::new(None, Keys::default());
    demuxer.push(&film);
    demuxer.finish();
    let track = demuxer.tracks().iter().find(|t| Decoder::can_play(t.codec)).expect("ingen bild").clone();
    let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == track.id).take(200).collect();
    let fetch = |picture: &Picture| (0..3).for_each(|plane| _ = picture.plane(plane));
    // How the pictures are taken care of: not at all, fetched in the same thread that waits for the GPU,
    // fetched and converted in a thread that goes last, or fetched in a thread of its own as during
    // playback.
    let run = |how: usize| {
        let mut decoder = Decoder::with_threads(track.codec, &track.private, 1).unwrap();
        decoder.use_card(&Choice::Only(card::fresh()));
        let (mut waits, mut fetches, mut ends) = (Vec::new(), Vec::new(), Vec::new());
        let ms = |from: Instant| from.elapsed().as_secs_f64() * 1000.0;
        let others = std::thread::scope(|scope| {
            let (sender, pictures) = sync_channel::<Arc<Picture>>(if how == 3 { 2 } else { 1 });
            let other = scope.spawn(move || {
                if how == 2 {
                    effort::give_way();
                }
                let one = |picture: Arc<Picture>| {
                    let begun = Instant::now();
                    if how == 2 { _ = sum(&picture) } else { fetch(&picture) }
                    (ms(begun), Instant::now())
                };
                pictures.into_iter().map(one).collect::<Vec<_>>()
            });
            let mut wait = 0.0;
            for packet in packets.iter().map(Some).chain([None]) {
                let mut begun = Instant::now();
                match packet {
                    Some(packet) => decoder.push(packet),
                    None => decoder.finish(),
                }
                while let Some(picture) = decoder.next_picture(packet.is_none()) {
                    waits.push(std::mem::take(&mut wait) + ms(begun));
                    if how == 1 || how == 2 {
                        let begun = Instant::now();
                        fetch(&picture);
                        fetches.push(ms(begun));
                    }
                    if how >= 2 {
                        sender.send(picture).unwrap();
                    }
                    ends.push(Instant::now());
                    begun = Instant::now();
                }
                wait += ms(begun);
            }
            drop(sender);
            other.join().unwrap()
        });
        let news: Vec<_> = std::iter::from_fn(|| decoder.news()).collect();
        assert!(ends.len() + 8 > packets.len(), "{news:?}, {} bilder av {}", ends.len(), packets.len());
        let last = if how == 3 { others.iter().map(|o| o.1).collect() } else { ends };
        let each = (last[last.len() - 1] - last[0]).as_secs_f64() * 1000.0 / (last.len() - 1) as f64;
        let mean = |all: &[f64]| all.iter().sum::<f64>() / all.len().max(1) as f64;
        let other: Vec<f64> = others.iter().map(|o| o.0).collect();
        (each, mean(&waits[1..]), mean(&fetches), mean(&other), last.len())
    };
    for round in 1..=2 {
        for low in [false, true] {
            for (how, what) in ["bara kortet", "kortet och hämtning i samma tråd", "som första delen av provet, med summor", "som uppspelningen, hämtning i egen tråd"].iter().enumerate() {
                let (each, wait, fetch, other, count) = if low { effort::behind(|| run(how)) } else { run(how) };
                println!("MÄTT varv {round}, {} prioritet, {what}: {each:.1} ms per bild ({count} bilder). Väntan på kortet {wait:.1}, hämtning i samma tråd {fetch:.1}, i den andra tråden {other:.1}",
                    if low { "låg" } else { "vanlig" });
            }
        }
    }
}
