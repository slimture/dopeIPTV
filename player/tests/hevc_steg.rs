//! Where the time goes in HEVC on one thread, step by step, next to FFmpeg on the same films:
//!
//!     cargo test --release --features steg --test hevc_steg -- --ignored --nocapture
//!
//! A thread reads which step the decoder is in a few thousand times per second. It costs
//! the decoder one write when a step starts and one when it ends.
#![cfg(feature = "steg")]
use dopeplayer::demux::{Demuxer, Packet, auto::Auto, keys::Keys};
use dopeplayer::video::Decoder;
use dopeplayer::video::hevc::step;
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

#[path = "common/mod.rs"]
mod common;
use common::{Temp, ffmpeg};

/// How long each film is measured, in seconds.
const LONG: f64 = 6.0;

fn decode(packets: &[Packet], codec: dopeplayer::demux::Codec, private: &[u8]) -> usize {
    let mut decoder = Decoder::with_threads(codec, private, 1).unwrap();
    let mut count = 0;
    for packet in packets {
        decoder.push(packet);
        while decoder.next_picture(false).is_some() {
            count += 1;
        }
    }
    decoder.finish();
    while decoder.next_picture(true).is_some() {
        count += 1;
    }
    count
}

/// The CPU time in FFmpeg in ms per picture, without startup and reading of the file.
fn theirs(path: &str, frames: usize, filter: &[&str]) -> f64 {
    let run = |input: &[&str], rest: &[&str]| {
        let args = [&["-v", "info", "-benchmark"][..], input, &["-i", path, "-map", "0:v"], rest, &["-f", "null", "-"]].concat();
        let out = Command::new("ffmpeg").args(args).output().unwrap();
        let said = String::from_utf8_lossy(&out.stderr).into_owned();
        said.split("utime=").nth(1).and_then(|t| t.split('s').next()?.trim().parse::<f64>().ok()).unwrap_or_else(|| panic!("{said}"))
    };
    let one = || {
        let decoding = [&["-threads", "1"][..], filter].concat();
        run(&decoding, &["-fps_mode", "passthrough"]) - run(&["-threads", "1"], &["-c", "copy"])
    };
    (0..4).map(|_| one()).fold(f64::MAX, f64::min) * 1e3 / frames as f64
}

#[test]
#[ignore = "mätning"]
fn var_tiden_går() {
    for (name, source, frames, preset, rate) in [
        ("provet i fart.rs", "testsrc2=size=1920x1080:rate=50,noise=alls=8:allf=t,format=yuv420p", 250, "fast", "8M"),
        ("rörlig bild", "mandelbrot=size=1920x1080:rate=25:maxiter=100:end_scale=0.02,noise=alls=6:allf=t,format=yuv420p", 120, "medium", "6M"),
    ] {
        let film = Temp::unique(".mkv");
        let count = frames.to_string();
        let args = [
            "-f", "lavfi", "-i", source, "-frames:v", &count, "-c:v", "libx265", "-preset", preset, "-x265-params", "log-level=none",
            "-b:v", rate, "-y", &film.0, "-map", "0", "-t", "0.1", "-f", "null",
        ];
        ffmpeg(&args, &[]);
        let mut demuxer = Auto::new(None, Keys::default());
        demuxer.push(&film.read());
        demuxer.finish();
        let track = demuxer.tracks().iter().find(|t| Decoder::can_play(t.codec)).expect("ingen bild").clone();
        let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == track.id).collect();

        let done = AtomicBool::new(false);
        let (mut best, mut hits, mut total) = (f64::MAX, vec![0u64; step::NAMES.len()], 0u64);
        std::thread::scope(|scope| {
            let sampler = scope.spawn(|| {
                let mut hits = vec![0u64; step::NAMES.len()];
                while !done.load(Ordering::Relaxed) {
                    std::thread::sleep(Duration::from_micros(97));
                    hits[step::now()] += 1;
                }
                hits
            });
            let start = Instant::now();
            while start.elapsed().as_secs_f64() < LONG {
                let round = Instant::now();
                assert_eq!(decode(&packets, track.codec, &track.private), frames);
                best = best.min(round.elapsed().as_secs_f64());
            }
            done.store(true, Ordering::Relaxed);
            hits = sampler.join().unwrap();
            total = hits.iter().sum();
        });
        let ms = best * 1e3 / frames as f64;
        println!("\n{name}: vi {ms:.3} ms per bild ({:.0} b/s), {total} avläsningar", 1e3 / ms);
        for (label, filter) in [("hela", &[][..]), ("utan kantfilter och SAO", &["-skip_loop_filter", "all"])] {
            let ms = theirs(&film.0, frames, filter);
            println!("FFmpeg {label}: {ms:.3} ms per bild ({:.0} b/s)", 1e3 / ms);
        }
        for (name, hits) in step::NAMES.iter().zip(&hits).filter(|(_, hits)| **hits > 0) {
            let share = *hits as f64 / total as f64;
            println!("{:>6.1} % {:>7.3} ms  {name}", share * 100.0, share * ms);
        }
    }
}
