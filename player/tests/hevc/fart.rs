//! Speed measurement. Runs only when HEVC_FART points out a folder with streams
//! (Annex B, files that end in .hevc), preferably with --release.
//! HEVC_TRADAR is the numbers of threads to measure with, separated by commas, and
//! HEVC_STROM a part of the name of the streams to measure.
//!
//! The streams behind the measured numbers were made with FFmpeg and libx265
//! (preset medium, 25 pictures per second, 6 Mbit/s in 1080p and 20 Mbit/s
//! in 2160p, 8 and 10 bits) from the sources
//! `mandelbrot=size=...:rate=25:maxiter=200:end_scale=0.02,noise=alls=6:allf=t`
//! and `testsrc2=size=...:rate=25`. FFmpeg was measured on the same streams with
//! `ffmpeg -threads n -i stream.hevc -f null -`.
use crate::tools::packet;
use dopeplayer::demux::Packet;
use dopeplayer::video::hevc::{Decoder, Playback};
use std::time::Instant;

/// The streams to measure on, with names, and the numbers of threads.
fn chosen() -> Option<(Vec<(String, Packet)>, Vec<usize>)> {
    let folder = std::env::var("HEVC_FART").ok()?;
    let only = std::env::var("HEVC_STROM").ok();
    let threads = match std::env::var("HEVC_TRADAR") {
        Ok(list) => list.split(',').map(|n| n.parse().expect("a number")).collect(),
        Err(_) => vec![1],
    };
    let mut files: Vec<_> = std::fs::read_dir(&folder).expect("the folder does not exist").flatten().map(|e| e.path()).collect();
    files.sort();
    let mut streams = Vec::new();
    for file in files.iter().filter(|f| f.extension().is_some_and(|e| e == "hevc")) {
        let name = file.file_stem().unwrap().to_string_lossy().into_owned();
        if only.as_ref().is_none_or(|only| name.contains(only.as_str())) {
            streams.push((name, packet(&std::fs::read(file).unwrap())));
        }
    }
    Some((streams, threads))
}

#[test]
fn bilder_per_sekund() {
    let Some((streams, threads)) = chosen() else { return };
    for (name, input) in &streams {
        for &count in &threads {
            // Best of three: the rest is disturbances.
            let mut best = f64::MAX;
            let mut frames = 0;
            for _ in 0..3 {
                let mut decoder = Decoder::new();
                decoder.verify_hash = false;
                decoder.set_threads(count);
                let started = Instant::now();
                decoder.push(input);
                frames = 0;
                while decoder.next_frame().is_some() {
                    frames += 1;
                }
                decoder.finish();
                while decoder.next_frame().is_some() {
                    frames += 1;
                }
                best = best.min(started.elapsed().as_secs_f64());
            }
            println!("{name}: {count} trådar, {frames} bilder, {:.1} bilder per sekund", frames as f64 / best);
        }
    }
}

/// The same measurement through what the player uses, where each picture is also
/// converted to the common picture with eight bits.
#[test]
fn bilder_per_sekund_i_spelaren() {
    let Some((streams, threads)) = chosen() else { return };
    for (name, input) in &streams {
        for &count in &threads {
            let mut best = f64::MAX;
            let mut frames = 0;
            for _ in 0..3 {
                let mut playback = Playback::new(&[], Playback::THREADS);
                playback.decoder().set_threads(count);
                let started = Instant::now();
                playback.push(input);
                frames = 0;
                while playback.next_picture(false).is_some() {
                    frames += 1;
                }
                playback.finish();
                while playback.next_picture(true).is_some() {
                    frames += 1;
                }
                best = best.min(started.elapsed().as_secs_f64());
            }
            println!("{name} i spelaren: {count} trådar, {frames} bilder, {:.1} bilder per sekund", frames as f64 / best);
        }
    }
}
