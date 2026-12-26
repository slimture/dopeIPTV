//! Fartmätning. Körs bara när HEVC_FART pekar ut en mapp med strömmar
//! (bilaga B, filer som slutar på .hevc), helst med --release.
//! HEVC_TRADAR är antalen trådar att mäta med, med komma emellan, och
//! HEVC_STROM en del av namnet på de strömmar som ska mätas.
//!
//! Strömmarna bakom de uppmätta talen gjordes med FFmpeg och libx265
//! (preset medium, 25 bilder per sekund, 6 Mbit/s i 1080p och 20 Mbit/s
//! i 2160p, 8 och 10 bitar) ur källorna
//! `mandelbrot=size=...:rate=25:maxiter=200:end_scale=0.02,noise=alls=6:allf=t`
//! och `testsrc2=size=...:rate=25`. FFmpeg mättes på samma strömmar med
//! `ffmpeg -threads n -i ström.hevc -f null -`.
use crate::tools::packet;
use dopeplayer::demux::Packet;
use dopeplayer::video::hevc::{Decoder, Playback};
use std::time::Instant;

/// Strömmarna att mäta på, med namn, och antalen trådar.
fn chosen() -> Option<(Vec<(String, Packet)>, Vec<usize>)> {
    let folder = std::env::var("HEVC_FART").ok()?;
    let only = std::env::var("HEVC_STROM").ok();
    let threads = match std::env::var("HEVC_TRADAR") {
        Ok(list) => list.split(',').map(|n| n.parse().expect("ett tal")).collect(),
        Err(_) => vec![1],
    };
    let mut files: Vec<_> = std::fs::read_dir(&folder).expect("mappen finns inte").flatten().map(|e| e.path()).collect();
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
            // Bäst av tre: resten är störningar.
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

/// Samma mätning genom det som spelaren använder, där varje bild också
/// räknas om till den gemensamma bilden med åtta bitar.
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
