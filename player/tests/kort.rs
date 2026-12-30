//! The computer's audio device for real, with silence. Skipped if there is
//! none, but not when DOPE_LJUDKORT says which one it is.
use dopeplayer::audio::output::{self, Control, Output, Wishes};
use dopeplayer::audio::{Card, Sink, mp2::Format};
use dopeplayer::player::{Player, Poll, Source};
use std::time::{Duration, Instant};

mod common;

const RATE: u32 = 44_100;

fn seconds(count: f64) -> Vec<f32> {
    vec![0.0; (count * f64::from(RATE)) as usize * 2]
}

#[test]
fn ljudkortet_haller_takten() {
    assert!(Card::new("finnsinte").configure(Format { rate: RATE, channels: 2 }).is_err());
    let wanted = std::env::var("DOPE_LJUDKORT").ok();
    let mut card = Card::new(wanted.as_deref().unwrap_or("default"));
    let format = Format { rate: RATE, channels: 2 };
    if let Err(error) = card.configure(format) {
        println!("inget ljudkort, hoppar över: {error}");
        assert!(wanted.is_none(), "{error}");
        return;
    }
    // Two seconds take two seconds, minus what is queued at the end.
    // What is written minus what is left must go in real time.
    let start = Instant::now();
    let mut worst: f64 = 0.0;
    let mut first = None;
    for n in 1..=100 {
        card.write(&seconds(0.02)).unwrap();
        if n == 1 {
            println!("kortet startade på {:.0} ms", start.elapsed().as_secs_f64() * 1000.0);
        }
        let heard = f64::from(n) * 0.02 - card.delay();
        let off = start.elapsed().as_secs_f64() - heard;
        // After half a second the device has got going.
        if n > 25 {
            worst = worst.max((off - *first.get_or_insert(off)).abs());
        }
    }
    let (taken, delay) = (start.elapsed().as_secs_f64(), card.delay());
    println!("2 s skrivna på {taken:.3} s, {delay:.3} s kvar, klockan hoppar högst {:.1} ms", worst * 1000.0);
    assert!((1.3..2.3).contains(&taken) && (0.01..0.6).contains(&delay));
    assert!(worst < 0.03, "klockan går ojämnt: {worst}");

    // Pause: nothing disappears.
    card.write(&seconds(0.1)).unwrap();
    card.pause(true);
    std::thread::sleep(Duration::from_millis(50));
    let before = card.delay();
    std::thread::sleep(Duration::from_millis(300));
    let after = card.delay();
    println!("paus: {before:.3} s kvar, 0,3 s senare {after:.3} s");
    assert!((before - after).abs() < 0.02);
    // Seeking while paused: everything disappears, and it is possible to continue.
    card.flush();
    assert!(card.delay() < 0.01, "{}", card.delay());
    card.pause(false);
    card.write(&seconds(0.3)).unwrap();
    let start = Instant::now();
    while card.delay() > 0.0 {
        assert!(start.elapsed() < Duration::from_secs(2), "blir aldrig tyst: {}", card.delay());
        std::thread::sleep(Duration::from_millis(5));
    }
    println!("tyst {:.0} ms efter det sista", start.elapsed().as_secs_f64() * 1000.0);
    // Empty for a while, and then a new format.
    std::thread::sleep(Duration::from_millis(300));
    card.write(&seconds(0.2)).unwrap();
    assert!(card.delay() > 0.01, "klockan går fel efter ett stopp: {}", card.delay());
    card.configure(Format { rate: 48_000, channels: 2 }).unwrap();
    card.write(&seconds(0.2)).unwrap();
}

/// The strength of a tone in a channel.
fn tone(pcm: &[f32], channels: usize, channel: usize, frequency: f64) -> f64 {
    let (mut a, mut b) = (0.0, 0.0);
    for (n, frame) in pcm.chunks_exact(channels).enumerate() {
        let (sin, cos) = (std::f64::consts::TAU * frequency * n as f64 / 48_000.0).sin_cos();
        a += f64::from(frame[channel]) * sin;
        b += f64::from(frame[channel]) * cos;
    }
    2.0 * a.hypot(b) / (pcm.len() / channels) as f64
}

/// A tone in each channel through the system's sound, recorded at the other end. Requires
/// the devices in `tests/ombud/ljud.sh`.
#[test]
fn varje_kanal_nar_sin_hogtalare() {
    if std::env::var("DOPE_SURROUND").is_err() {
        println!("inga låtsaskort med flera kanaler, hoppar över");
        return;
    }
    let devices = output::devices();
    println!("{devices:#?}");
    for (part, channels, map) in [
        ("5.1", 6, "front-left,front-right,front-center,lfe,side-left,side-right"),
        ("7.1", 8, "front-left,front-right,front-center,lfe,rear-left,rear-right,side-left,side-right"),
    ] {
        let device = devices.iter().find(|d| d.name.contains(part)).expect(part);
        assert_eq!((device.channels, device.default), (channels, false));
        let control = Control::new(Wishes::default());
        let mut output = Output::new(control.clone());
        assert_eq!(output.settings().channels, 2, "det vanliga är stereo");
        // Changed while it is playing.
        let format = Format { rate: 48_000, channels };
        output.configure(Format { channels: 2, ..format }).unwrap();
        (0..20).for_each(|_| output.write(&vec![0.0; 960]).unwrap());
        control.change(|w| w.device = device.id.clone());
        assert_eq!(output.settings().channels, channels);
        let source = format!("--device=prov{}.monitor", part.replace('.', ""));
        let file = std::env::temp_dir().join(format!("dope-kanaler-{part}-{}", std::process::id()));
        let mut recorder = std::process::Command::new("parec")
            .args([&source, "--rate=48000", "--format=float32le", &format!("--channels={channels}"), &format!("--channel-map={map}")])
            .stdout(std::fs::File::create(&file).unwrap())
            .spawn()
            .unwrap();
        output.configure(format).unwrap();
        let hertz = |channel: usize| 300.0 + 200.0 * channel as f64;
        for part in 0..250 {
            let sound: Vec<f32> = (0..480 * channels)
                .map(|n| 0.2 * (std::f64::consts::TAU * hertz(n % channels) * (part * 480 + n / channels) as f64 / 48_000.0).sin() as f32)
                .collect();
            output.write(&sound).unwrap();
        }
        recorder.kill().unwrap();
        recorder.wait().unwrap();
        let data = std::fs::read(&file).unwrap();
        std::fs::remove_file(&file).unwrap();
        assert_eq!(control.trouble(), None);
        let pcm: Vec<f32> = data.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect();
        // Half a second, a bit before the end: there it may already be silent.
        let end = pcm.len() / channels - 9600;
        let pcm = &pcm[(end - 24_000) * channels..end * channels];
        for channel in 0..channels {
            let found: Vec<f64> = (0..channels).map(|n| tone(pcm, channels, channel, hertz(n))).collect();
            println!("{part}, högtalare {channel}: {found:.3?}");
            for (n, v) in found.iter().enumerate() {
                assert!((v - if n == channel { 0.2 } else { 0.0 }).abs() < 0.02, "{part} {channel}: {found:?}");
            }
        }
    }
}

/// A film with a steady tone, while twice as many threads as cores compute at
/// full speed. What is heard is recorded: silence in the middle is a dropout.
#[test]
fn ljudet_haller_nar_alla_karnor_ar_fulla() {
    if std::env::var("DOPE_SURROUND").is_err() {
        println!("inget låtsaskort, hoppar över");
        return;
    }
    let film = common::ffmpeg(
        &[
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=50:duration=12", "-f", "lavfi", "-i",
            "sine=frequency=440:sample_rate=48000:duration=12", "-ac", "2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "ac3",
            "-f", "mpegts",
        ],
        &[],
    );
    let raw = ["--rate=48000", "--format=float32le", "--channels=2"];
    let record = |device: &str| {
        let file = common::Temp::new(&format!("{device}.pcm"));
        let out = std::fs::File::create(&file.0).unwrap();
        (std::process::Command::new("parec").arg(format!("--device={device}.monitor")).args(raw).stdout(out).spawn().unwrap(), file)
    };
    // The same tone from another program with two seconds in the queue, to another
    // device: what drops out there too is the system's sound, not the player.
    let tone: Vec<u8> = (0..12 * 48_000)
        .flat_map(|n| [0.1 * (std::f64::consts::TAU * 440.0 * f64::from(n) / 48_000.0).sin() as f32; 2])
        .flat_map(f32::to_le_bytes)
        .collect();
    let tone = common::Temp::with("ton.pcm", &tone);
    let mut recorders = [record("prov"), record("prov51")];
    let mut other = std::process::Command::new("pacat")
        .args(["--playback", "--device=prov51", "--latency-msec=2000"])
        .args(raw)
        .arg(&tone.0)
        .spawn()
        .unwrap();
    let player = Player::new(Box::new(|| Box::new(Card::new("default"))));
    player.change(Source::Stream(Box::new(std::io::Cursor::new(film))));
    let start = Instant::now();
    let busy = || start.elapsed() < Duration::from_secs(11);
    let threads = 2 * std::thread::available_parallelism().unwrap().get();
    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| while busy() { std::hint::spin_loop() });
        }
        while start.elapsed() < Duration::from_secs(20) {
            match player.poll(Instant::now()) {
                Poll::Show(_) => {}
                Poll::Wait(time) => std::thread::sleep(time),
                Poll::Ended => break,
            }
        }
    });
    let _ = other.kill();
    other.wait().unwrap();
    let [ours, theirs] = recorders.each_mut().map(|(recorder, file)| {
        recorder.kill().unwrap();
        recorder.wait().unwrap();
        let pcm: Vec<bool> = file.read().chunks_exact(8).map(|b| f32::from_le_bytes(b[..4].try_into().unwrap()).abs() > 1e-4).collect();
        let (first, last) = (pcm.iter().position(|&v| v).unwrap(), pcm.iter().rposition(|&v| v).unwrap());
        let gaps: Vec<usize> = pcm[first..last].split(|&v| v).map(|gap| gap.len() / 48).filter(|&ms| ms > 0).collect();
        println!("{:.2} s ljud, tyst mitt i (ms): {gaps:?}", (last - first) as f64 / 48_000.0);
        gaps.iter().sum::<usize>()
    });
    println!("{threads} trådar, spelaren {ours} ms tyst, det andra programmet {theirs}, {:?}", player.stats());
    let (mut after, mut events) = (0, Vec::new());
    while let Some((number, time, event)) = player.event(after) {
        println!("{:.2} s: {event}", time.as_secs_f64());
        after = number;
        events.push(event.to_string());
    }
    let dry = events.iter().any(|e| e.contains("ran out of sound"));
    assert!(!dry && ours <= theirs + 20, "{events:?}");
}

/// If the device says no to what is to be passed through untouched, ordinary sound works just as well
/// right after.
#[cfg(windows)]
#[test]
fn ett_nej_till_orort_ljud_stor_inget() {
    use dopeplayer::audio::passthrough::{Kind, Line};
    let mut card = Card::new("default");
    if card.configure(Format { rate: 48_000, channels: 2 }).is_err() {
        return;
    }
    for (kind, rate, channels) in [(Kind::Ac3, 48_000, 2), (Kind::Eac3, 192_000, 2), (Kind::TrueHd, 192_000, 8)] {
        let line = Line { kind, format: Format { rate, channels } };
        match card.pass(line) {
            Ok(()) => card.write_raw(&vec![0; line.frame() * rate as usize / 10]).unwrap(),
            Err(why) => println!("{kind}: {why}"),
        }
        card.configure(Format { rate: 48_000, channels: 2 }).unwrap();
        card.write(&seconds(0.2)).unwrap();
        assert!(card.delay() > 0.05, "{}", card.delay());
    }
}
