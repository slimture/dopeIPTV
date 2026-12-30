//! Windows Media Audio 1 and 2 against FFmpeg.
use super::common::{Temp, ffmpeg};
use super::{Drive, random, tid};
use dopeplayer::audio::wma::Decoder;
use dopeplayer::demux::{Codec, Demuxer, Packet};
use std::time::Duration;

/// The audio packets and the description.
pub fn packets(data: &[u8]) -> Option<(Vec<Packet>, Vec<u8>)> {
    let mut drive = Drive::new(data);
    let packets = drive.rest();
    let track = drive.demuxer.tracks().iter().find(|t| matches!(t.codec, Codec::Wma(1..=4)))?;
    Some((packets.into_iter().filter(|p| p.track == track.id).collect(), track.private.clone()))
}

pub fn decode(packets: &[Packet], private: &[u8]) -> (Vec<f32>, u64) {
    if private[..2] == [0x63, 1] {
        let mut decoder = dopeplayer::audio::wmalossless::Decoder::new(private).unwrap();
        let pcm = packets.iter().flat_map(|p| decoder.decode(&p.data)).collect();
        return (pcm, decoder.damaged);
    }
    if private[..2] == [0x62, 1] {
        let mut decoder = dopeplayer::audio::wmapro::Decoder::new(private).unwrap();
        let pcm = packets.iter().flat_map(|p| decoder.decode(&p.data)).collect();
        return (pcm, decoder.damaged);
    }
    let mut decoder = Decoder::new(private).unwrap();
    let pcm = packets.iter().flat_map(|p| decoder.decode(&p.data)).collect();
    (pcm, decoder.damaged)
}

pub fn facit(path: &str) -> Vec<f32> {
    let raw = ffmpeg(&["-i", path, "-map", "0:a:0", "-f", "f32le", "-c:a", "pcm_f32le"], &[]);
    raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
}

/// How far below the audio the error is, in decibels, and how many samples FFmpeg
/// skipped at the start. It throws away the first two frames.
pub fn distance(ours: &[f32], facit: &[f32], channels: usize) -> (f64, usize) {
    let mut best = (f64::MIN, 0);
    for skip in (0..=8192).step_by(256) {
        let pairs = || ours.get(skip * channels..).unwrap_or(&[]).iter().zip(facit);
        let error: f64 = pairs().map(|(a, b)| f64::from(a - b).powi(2)).sum();
        let sound: f64 = pairs().map(|(_, b)| f64::from(*b).powi(2)).sum();
        let level = 10.0 * (sound / error.max(1e-30)).log10();
        if level > best.0 {
            best = (level, skip);
        }
    }
    best
}

fn film(name: &str, rate: u32, channels: u32, options: &str) -> Temp {
    let file = Temp::new(name);
    let source = format!("aevalsrc=0.4*sin(440*2*PI*t)+0.2*sin(3000*2*PI*t)*sin(5*t)+0.1*random(0)|0.3*sin(660*2*PI*t)+0.1*random(1):s={rate}:d=6");
    let options: Vec<_> = options.split_whitespace().collect();
    let channels = channels.to_string();
    ffmpeg(&[&["-f", "lavfi", "-i", &source, "-ac", &channels][..], &options, &["-y", &file.0, "-t", "0", "-f", "null"]].concat(), &[]);
    file
}

#[test]
fn samma_ljud_som_ffmpeg() {
    for (name, rate, channels, options) in [
        ("wma2-hog.asf", 44100, 2, "-c:a wmav2 -b:a 192k"),
        ("wma2-128.asf", 44100, 2, "-c:a wmav2 -b:a 128k"),
        ("wma2-mono.asf", 44100, 1, "-c:a wmav2 -b:a 64k"),
        ("wma2-48.avi", 48000, 2, "-c:a wmav2 -b:a 160k"),
        ("wma2-32.asf", 32000, 2, "-c:a wmav2 -b:a 96k"),
        ("wma2-22.asf", 22050, 2, "-c:a wmav2 -b:a 64k"),
        ("wma2-8.asf", 8000, 1, "-c:a wmav2 -b:a 24k"),
        ("wma1.asf", 44100, 2, "-c:a wmav1 -b:a 128k"),
        ("wma1-mono.asf", 22050, 1, "-c:a wmav1 -b:a 48k"),
    ] {
        let file = film(name, rate, channels, options);
        let (packets, private) = packets(&file.read()).unwrap();
        let (ours, damaged) = decode(&packets, &private);
        let facit = facit(&file.0);
        let (level, skip) = distance(&ours, &facit, channels as usize);
        println!("{name}: {} paket, felet ligger {level:.1} dB under ljudet, FFmpeg börjar {skip} punkter in", packets.len());
        assert!(damaged == 0 && level > 90.0, "{name}: {damaged} skadade");
        assert!(ours.len() + 4096 * 2 * channels as usize >= facit.len(), "{name}: för kort");
    }
}

/// Packets and descriptions with random errors may give noise but never crash,
/// hang or give an unreasonable amount of audio.
#[test]
fn skadat_ljud() {
    for (name, rate, options) in [("wma2-skada.asf", 44100, "-c:a wmav2 -b:a 64k"), ("wma1-skada.asf", 22050, "-c:a wmav1 -b:a 32k")] {
        let file = film(name, rate, 2, options);
        let (packets, private) = packets(&file.read()).unwrap();
        let mut next = random(0x9e37_79b9);
        let (mut damaged, mut refused, mut longest) = (0, 0, Duration::ZERO);
        for round in 0..400 {
            let mut told = private.clone();
            // Flags, bitrate and packet length control how the rest is read.
            if round % 4 != 0 {
                for _ in 0..1 + round % 3 {
                    let at = 2 + next(told.len() - 2);
                    told[at] = if round % 2 == 0 { told[at] ^ 1 << next(8) } else { next(256) as u8 };
                }
            }
            let Ok(mut decoder) = Decoder::new(&told) else {
                refused += 1;
                continue;
            };
            for packet in &packets {
                let mut data = packet.data.to_vec();
                for _ in 0..next(6) {
                    let at = next(data.len());
                    data[at] = next(256) as u8;
                }
                if next(8) == 0 {
                    data.truncate(next(data.len()));
                }
                let start = tid::busy();
                let pcm = decoder.decode(&data);
                longest = longest.max(tid::busy() - start);
                assert!(pcm.len() <= data.len() * 8 * 2048 * 2, "{name}: {} punkter ur {} bytes", pcm.len(), data.len());
                assert!(pcm.iter().all(|v| v.is_finite()), "{name}: inte tal");
            }
            damaged += decoder.damaged;
        }
        println!("{name}: 400 varv med {} paket, {refused} beskrivningar avvisade, {damaged} skadade, högst {longest:?} per paket", packets.len());
        assert!(damaged > 1000 && longest < Duration::from_millis(100));
    }
}

#[test]
fn farten() {
    let file = film("wma2-fart.asf", 48000, 2, "-c:a wmav2 -b:a 192k");
    let (packets, private) = packets(&file.read()).unwrap();
    let start = tid::busy();
    let (ours, _) = decode(&packets, &private);
    let each = (tid::busy() - start).as_secs_f64() * 1000.0 / (ours.len() as f64 / 96_000.0);
    println!("WMA 2, 192 kbit/s: {each:.2} ms räknetid per sekund ljud");
    assert!(cfg!(debug_assertions) || each < 20.0);
}
