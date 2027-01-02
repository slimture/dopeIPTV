//! Picture and sound in sync, measured on what is noticed: the film flashes and beeps at the same time
//! once per second. The audio device is a pretend one but runs in real time.
use dopeplayer::audio::{Sink, mp2::Format, silent::Silent};
use dopeplayer::demux::keys::Keys;
use dopeplayer::player::{Player, Poll, Source, Stats};
use std::io::{Cursor, Read};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

mod common;
#[path = "common/cenc.rs"]
mod cenc;
#[allow(dead_code)]
#[path = "common/avi.rs"]
mod bygge;
#[path = "takt/aldre.rs"]
mod aldre;
#[path = "takt/byten.rs"]
mod byten;
#[path = "takt/borja.rs"]
mod borja;
#[path = "takt/av1.rs"]
mod av1;
#[path = "takt/krypt.rs"]
mod krypt;
#[path = "takt/licens.rs"]
mod licens;
#[path = "common/drm.rs"]
mod drm;
#[path = "takt/widevine.rs"]
mod widevine;
#[path = "takt/ttml.rs"]
mod ttml;
#[path = "takt/dash.rs"]
mod dash;
#[path = "takt/hal.rs"]
mod hal;
#[path = "takt/hls.rs"]
mod hls;
#[path = "takt/saknas.rs"]
mod saknas;
#[path = "takt/direkt.rs"]
mod direkt;
#[path = "takt/h264.rs"]
mod h264;
#[path = "takt/hevc.rs"]
mod hevc;
#[path = "takt/mp4.rs"]
mod mp4;
#[path = "takt/nat.rs"]
mod nat;
use nat::server;
#[path = "takt/rtsp.rs"]
mod rtsp;
#[path = "common/rtsp.rs"]
mod rtsp_server;
#[path = "takt/vpx.rs"]
mod vpx;
#[path = "takt/stor.rs"]
mod stor;
#[path = "takt/format.rs"]
mod format;
#[path = "takt/fel.rs"]
mod fel;
#[path = "takt/minns.rs"]
mod minns;
#[path = "takt/par.rs"]
mod par;
#[path = "takt/ts.rs"]
mod ts;
#[path = "takt/vaxer.rs"]
mod vaxer;
#[path = "takt/spar.rs"]
mod spar;
#[allow(dead_code)]
#[path = "common/cc.rs"]
mod cc;
#[path = "takt/textning.rs"]
mod textning;
#[path = "takt/flata.rs"]
mod flata;
#[path = "takt/skarm.rs"]
mod skarm;
#[path = "takt/orort.rs"]
mod orort;
#[path = "takt/kvalitet.rs"]
mod kvalitet;
#[path = "takt/styra.rs"]
mod styra;
use common::{fair, ffmpeg};

type Times = Arc<Mutex<Vec<Instant>>>;

/// Notes when each beep is heard.
struct Listening {
    inner: Silent,
    speed: f64,
    format: Format,
    quiet: usize,
    beeps: Times,
}

impl Sink for Listening {
    fn configure(&mut self, format: Format) -> Result<(), String> {
        self.format = format;
        self.inner.configure(format)
    }

    fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        let start = Instant::now() + Duration::from_secs_f64(self.inner.delay() / self.speed);
        for (i, frame) in samples.chunks_exact(self.format.channels).enumerate() {
            if frame[0].abs() > 0.1 {
                if self.quiet > self.format.rate as usize / 4 {
                    let after = i as f64 / f64::from(self.format.rate) / self.speed;
                    self.beeps.lock().unwrap().push(start + Duration::from_secs_f64(after));
                }
                self.quiet = 0;
            } else {
                self.quiet += 1;
            }
        }
        self.inner.write(samples)
    }

    fn delay(&mut self) -> f64 {
        self.inner.delay()
    }

    fn flush(&mut self) {
        self.inner.flush();
        self.quiet = 1 << 20;
        // What was in the queue is never heard.
        let now = Instant::now();
        self.beeps.lock().unwrap().retain(|&beep| beep <= now);
    }

    fn pause(&mut self, paused: bool) {
        self.inner.pause(paused);
    }
}

fn film(seconds: u32, extra: &[&str]) -> Vec<u8> {
    let picture = format!("color=black:size=320x240:rate=25:duration={seconds}");
    let sound = format!("aevalsrc=if(lt(mod(t\\,1)\\,0.04)\\,0.8*sin(2*PI*1000*t+1)\\,0):s=48000:d={seconds}");
    let mut args = vec![
        "-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound, "-vf",
        "drawbox=color=white:t=fill:enable=lt(mod(t\\,1)\\,0.04)", "-pix_fmt", "yuv420p", "-c:v", "mpeg2video",
        "-g", "12", "-bf", "2", "-q:v", "3", "-c:a", "mp2", "-b:a", "192k",
    ];
    args.extend(extra);
    if ["mp4", "mov"].iter().any(|f| extra.contains(f)) || extra.contains(&"avi") {
        // The header or the index is written last, so it must be a file.
        let file = common::Temp::unique(".mp4");
        args.extend(["-y", &file.0, "-map", "0", "-t", "0.1", "-f", "null"]);
        ffmpeg(&args, &[]);
        return file.read();
    }
    if !extra.contains(&"-f") {
        args.extend(["-f", "mpegts"]);
    }
    ffmpeg(&args, &[])
}

static FILM: LazyLock<Vec<u8>> = LazyLock::new(|| film(12, &[]));

struct Seen {
    flashes: Vec<Instant>,
    beeps: Vec<Instant>,
    stats: Stats,
    error: Option<String>,
    length: Duration,
    /// The times of the pictures that were shown.
    pts: Vec<u64>,
    /// When each picture was shown.
    shown: Vec<Instant>,
}

fn stream(input: impl Read + Send + 'static) -> Source {
    Source::Stream(Box::new(input))
}

fn watch(input: Source, speed: f64, each: impl FnMut(&Player, Duration)) -> Seen {
    watch_until(input, speed, Duration::MAX, each)
}

/// A live stream never ends, so someone must turn it off.
fn watch_until(input: Source, speed: f64, stop: Duration, each: impl FnMut(&Player, Duration)) -> Seen {
    watch_locked(input, Keys::default(), speed, stop, each)
}

fn listening(speed: f64, beeps: Times) -> Listening {
    let format = Format { rate: 48_000, channels: 2 };
    Listening { inner: Silent::new(speed), speed, format, quiet: 1 << 20, beeps }
}

fn watch_locked(input: Source, keys: Keys, speed: f64, stop: Duration, each: impl FnMut(&Player, Duration)) -> Seen {
    watch_on(move |beeps| Box::new(listening(speed, beeps)), input, keys, stop, each)
}

fn watch_on(
    card: impl FnOnce(Times) -> Box<dyn Sink> + Send + 'static, input: Source, keys: Keys, stop: Duration, each: impl FnMut(&Player, Duration),
) -> Seen {
    watch_from(None, card, input, keys, stop, each)
}

fn watch_from(
    first: Option<f64>, card: impl FnOnce(Times) -> Box<dyn Sink> + Send + 'static, input: Source, keys: Keys, stop: Duration,
    mut each: impl FnMut(&Player, Duration),
) -> Seen {
    let beeps = Times::default();
    let heard = beeps.clone();
    let player = Player::new(Box::new(move || card(heard)));
    player.set_keys(keys);
    player.start_at(first);
    player.change(input);
    let start = Instant::now();
    let mut flashes = Vec::new();
    let mut dark = true;
    let (mut pts, mut shown) = (Vec::new(), Vec::new());
    loop {
        assert!(start.elapsed() < Duration::from_secs(40), "spelaren fastnade: {:?}", player.stats());
        if start.elapsed() > stop {
            break;
        }
        each(&player, start.elapsed());
        match player.poll(Instant::now()) {
            Poll::Show(picture) => {
                let plain = picture.plain();
                let (y, stride) = plain.bytes(0);
                let bright = y[stride * 120 + 160] > 128;
                if bright && dark {
                    flashes.push(Instant::now());
                }
                dark = !bright;
                shown.push(Instant::now());
                pts.extend(picture.pts);
            }
            // Often, so that `each` sees a change when it happens and not at the next picture.
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(5))),
            Poll::Ended => break,
        }
    }
    let beeps = beeps.lock().unwrap().clone();
    Seen { flashes, beeps, stats: player.stats(), error: player.error(), length: start.elapsed(), pts, shown }
}

/// How long after its beep each flash came, in milliseconds.
fn errors(seen: &Seen) -> Vec<f64> {
    let apart = |a: Instant, b: Instant| {
        if a > b { (a - b).as_secs_f64() * 1000.0 } else { -(b - a).as_secs_f64() * 1000.0 }
    };
    seen.flashes
        .iter()
        .filter_map(|&f| seen.beeps.iter().map(|&b| apart(f, b)).min_by(|a, b| a.abs().total_cmp(&b.abs())))
        .collect()
}

/// The first picture is shown before the sound has started, and if the computer is busy that is noticed
/// only a step of 10 ms later. The rest must be right.
fn on_time(at: usize, error: f64, limit: f64) -> bool {
    // Wine wakes threads a little later.
    let more = if at == 0 { 10.0 } else { 0.0 } + if cfg!(windows) { 10.0 } else { 0.0 };
    error.abs() < limit + more
}

fn check(name: &str, seen: &Seen, flashes: usize, limit: f64) {
    let errors = errors(seen);
    let text: Vec<String> = errors.iter().map(|e| format!("{e:.1}")).collect();
    println!("{name}: ms efter ljudet: {}; {:?}", text.join(" "), seen.stats);
    assert_eq!(seen.error, None);
    assert_eq!(seen.flashes.len(), flashes, "{name}: blinkningar");
    assert!((0..errors.len()).all(|at| on_time(at, errors[at], limit)), "{name}: {errors:?}");
}

#[test]
fn i_takt_med_ljudkort_som_gar_fel() {
    fair(i_takt_med_ljudkort_som_gar_fel_en_gang);
}

fn i_takt_med_ljudkort_som_gar_fel_en_gang() {
    // Two percent is a hundred times more than a real audio device, so twelve seconds here test as much as
    // twenty minutes in reality.
    std::thread::scope(|scope| {
        for speed in [1.0, 1.02, 0.98] {
            scope.spawn(move || {
                let seen = watch(stream(Cursor::new(FILM.clone())), speed, |_, _| {});
                check(&format!("fart {speed}"), &seen, 12, 20.0);
                assert_eq!((seen.stats.dropped, seen.stats.stalls), (0, 0));
                assert_eq!(seen.stats.shown, 300);
                let expected = 12.0 / speed;
                assert!((seen.length.as_secs_f64() - expected).abs() < 0.5, "{:?}", seen.length);
            });
        }
    });
}

/// Gives data in real time, with a pause.
struct Live {
    data: Vec<u8>,
    at: usize,
    start: Option<Instant>,
    seconds: f64,
    lead: f64,
    gap: Option<(f64, f64)>,
}

impl Read for Live {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        let start = *self.start.get_or_insert_with(Instant::now);
        loop {
            let mut time = start.elapsed().as_secs_f64() + self.lead;
            if let Some((from, length)) = self.gap {
                time = if time < from { time } else { from.max(time - length) };
            }
            let upto = ((time / self.seconds * self.data.len() as f64) as usize).min(self.data.len());
            if upto > self.at || self.at == self.data.len() {
                let count = (upto - self.at).min(out.len());
                out[..count].copy_from_slice(&self.data[self.at..self.at + count]);
                self.at += count;
                return Ok(count);
            }
            std::thread::sleep(Duration::from_millis(5));
        }
    }
}

#[test]
fn star_still_nar_natet_gor_det_och_gar_vidare_i_takt() {
    let live = Live {
        data: FILM.clone(), at: 0, start: None, seconds: 12.0, lead: 1.0, gap: Some((5.0, 5.0)),
    };
    let seen = watch(stream(live), 1.0, |_, _| {});
    check("fem sekunder utan data", &seen, 12, 30.0);
    assert!(seen.stats.stalls >= 1);
    assert_eq!(seen.stats.damaged, 0);
}

#[test]
fn paus() {
    let seen = watch(stream(Cursor::new(FILM.clone())), 1.0, |player, time| {
        player.pause((3000..4500).contains(&time.as_millis()));
    });
    // Flashes near the pause are compared too: the sound in the queue is played after it.
    assert_eq!(seen.stats.dropped, 0, "{:?}", seen.stats);
    assert_eq!(seen.flashes.len(), 12);
    assert!((seen.length.as_secs_f64() - 13.5).abs() < 0.5, "{:?}", seen.length);
    let late: Vec<f64> = errors(&seen).split_off(4);
    println!("efter paus: {late:.1?}");
    assert!(late.iter().all(|e| e.abs() < 20.0), "{late:?}");
}

#[test]
fn raknaren_slar_runt_mitt_i() {
    // 2^33 / 90000 seconds is 95443.7: start five seconds before.
    let film = film(10, &["-output_ts_offset", "95437"]);
    let seen = watch(stream(Cursor::new(film)), 1.0, |_, _| {});
    check("räknaren slår runt", &seen, 10, 20.0);
    assert_eq!(seen.stats.dropped, 0);
}

#[test]
fn strommen_hoppar_till_en_annan_tid() {
    // Like when a channel changes source: the same film again, with entirely different times.
    let mut film = film(5, &[]);
    film.extend(self::film(5, &["-output_ts_offset", "5000"]));
    let seen = watch(stream(Cursor::new(film)), 1.0, |_, _| {});
    check("hopp i tiden", &seen, 10, 40.0);
}

#[test]
fn bara_bild_och_bara_ljud() {
    std::thread::scope(|scope| {
        scope.spawn(|| {
            let seen = watch(stream(Cursor::new(film(4, &["-an"]))), 1.0, |_, _| {});
            assert_eq!((seen.flashes.len(), seen.stats.shown, seen.stats.dropped), (4, 100, 0));
            assert!((seen.length.as_secs_f64() - 4.0).abs() < 0.3, "{:?}", seen.length);
        });
        scope.spawn(|| {
            let seen = watch(stream(Cursor::new(film(4, &["-vn"]))), 1.0, |_, _| {});
            assert_eq!((seen.beeps.len(), seen.stats.shown), (4, 0));
        });
        scope.spawn(|| {
            let seen = watch(stream(Cursor::new(vec![7; 100_000])), 1.0, |_, _| {});
            assert!(seen.error.is_some());
        });
    });
}

/// AC-4 can't be played. The picture goes on with a message, and another sound is chosen if there is one.
#[test]
fn ac4_sags_och_bilden_gar_vidare() {
    let made = |sounds: &[&str]| {
        let mut film = film(4, &[&["-map", "0:v"], sounds, &["-c:a", "aac", "-movflags", "+faststart", "-f", "mp4"]].concat());
        // The first sound's box in stsd. The header comes first.
        let at = film.windows(4).position(|w| w == b"mp4a").unwrap();
        film[at..at + 4].copy_from_slice(b"ac-4");
        film
    };
    let alone = watch(stream(Cursor::new(made(&["-map", "1:a"]))), 1.0, |_, _| {});
    assert_eq!((alone.flashes.len(), alone.stats.shown, alone.beeps.len()), (4, 100, 0));
    assert_eq!(alone.error.as_deref(), Some("the sound can't be played: AC-4 is not supported"));
    let both = watch(stream(Cursor::new(made(&["-map", "1:a", "-map", "1:a"]))), 1.0, |_, _| {});
    assert_eq!((both.flashes.len(), both.stats.shown, both.beeps.len()), (4, 100, 4));
    assert_eq!(both.error, None);
}

#[test]
fn dolby_och_aac_i_takt() {
    fair(dolby_och_aac_i_takt_en_gang);
}

fn dolby_och_aac_i_takt_en_gang() {
    std::thread::scope(|scope| {
        for (codec, channels, container) in
            [("ac3", "6", "mpegts"), ("eac3", "6", "mpegts"), ("ac3", "2", "matroska"), ("eac3", "1", "matroska"),
             ("aac", "2", "mpegts"), ("aac", "6", "matroska")]
        {
            scope.spawn(move || {
                let film = film(6, &["-c:a", codec, "-ac", channels, "-f", container]);
                let name = format!("{codec}, {channels} kanaler, {container}");
                let seen = watch(stream(Cursor::new(film)), 1.0, |_, _| {});
                check(&name, &seen, 6, 20.0);
                assert_eq!((seen.stats.shown, seen.stats.dropped), (150, 0));
            });
        }
    });
}

#[test]
fn spolar_i_mkv() {
    fair(spolar_i_mkv_en_gang);
}

fn spolar_i_mkv_en_gang() {
    let mkv = film(12, &["-g", "50", "-f", "matroska"]);
    std::thread::scope(|scope| {
        scope.spawn(|| {
            // The whole film, from a file and from a pipe.
            let seen = watch(stream(Cursor::new(mkv.clone())), 1.0, |player, _| assert!(!player.seek(1.0)));
            check("mkv", &seen, 12, 20.0);
            assert_eq!((seen.stats.shown, seen.stats.dropped), (300, 0));
        });
        scope.spawn(|| {
            // Forward to 8.5 after two seconds, then back to 9.5 at 11.5.
            let (mut forward, mut back) = (false, false);
            let seen = watch(Source::File(Box::new(Cursor::new(mkv.clone()))), 1.0, |player, time| {
                if !forward && time.as_millis() > 2500 {
                    forward = player.seek(8.5);
                    assert!(forward);
                    assert_eq!(player.position(), Some(8.5));
                } else if !back && player.position().is_some_and(|p| p > 11.5) {
                    back = player.seek(9.5);
                }
            });
            assert!(back);
            // 0, 1, 2 | 9, 10, 11 | 10, 11
            check("spolat", &seen, 8, 20.0);
            assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
            assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{:?}", seen.length);
        });
        scope.spawn(|| {
            // While paused the new picture shows, but nothing moves.
            let mut step = 0;
            let seen = watch(Source::File(Box::new(Cursor::new(mkv.clone()))), 1.0, |player, time| {
                let ms = time.as_millis();
                if step == 0 && ms > 1500 {
                    player.pause(true);
                    assert!(player.seek(9.5));
                    step = 1;
                } else if step == 1 && ms > 3000 {
                    let at = player.position().unwrap();
                    assert!((at - 9.5).abs() < 0.05, "{at}");
                    player.pause(false);
                    step = 2;
                }
            });
            check("spolat under paus", &seen, 4, 20.0);
        });
    });
}
