//! Compares our HE-AAC with FFmpeg's, which is used only as the reference. The files in data are
//! made from invented sound with Fraunhofer's encoder through GStreamer (fdkaacenc).
use dopeplayer::audio::aac::{Decoder, Framing, Speaker, tables};
use std::f64::consts::PI;
use std::thread;

mod common;
#[path = "common/tid.rs"]
mod tid;
#[allow(dead_code)]
#[path = "common/aac.rs"]
mod made;
#[path = "common/ps.rs"]
mod ps;
#[path = "common/sbr.rs"]
mod sbr;
use made::*;

/// Sound in all low bands, so that the high ones have something to be created from.
const CORE: Allow = Allow { noise: false, tns: false, bands: 99, plain: true };

/// FFmpeg always makes two equal channels of mono HE-AAC in ADTS.
fn doubled(pcm: &[f32]) -> Vec<f32> {
    pcm.iter().flat_map(|&v| [v, v]).collect()
}

/// Random frames with SBR. `rate` is the sample rate of the core.
fn made_up(rate: usize, channels: usize, count: usize, seed: u32) -> Vec<Writer> {
    made_up_stereo(rate, channels, count, seed, None)
}

/// The same thing, and PS if `phases` is given.
fn made_up_stereo(rate: usize, channels: usize, count: usize, seed: u32, phases: Option<bool>) -> Vec<Writer> {
    let mut random = Random(seed);
    let (mut left, mut right) = (Source::default(), Source::default());
    let mut high = sbr::Source::new(&mut random, 2 * tables::RATES[rate], sbr::ALL);
    let mut sides = phases.map(ps::Source::new);
    (0..count)
        .map(|_| {
            let mut frame = Writer::default();
            frame.put(channels - 1, 3);
            frame.put(0, 4);
            frame.add(&match channels {
                1 => left.single(&mut random, rate, CORE),
                _ => left.pair(&mut right, &mut random, rate, CORE),
            });
            let extra = sides.as_mut().map(|s| s.frame(&mut random));
            frame.add(&sbr::fill(&high.frame(&mut random, channels, extra.as_ref())));
            frame
        })
        .collect()
}

fn wrap(rate: usize, channels: usize, frames: &[Writer]) -> Vec<u8> {
    frames.iter().flat_map(|f| adts(rate, channels, false, std::slice::from_ref(f))).collect()
}

/// AudioSpecificConfig that says it is SBR, with the output sample rate.
fn config(rate: usize, channels: usize, out: usize) -> Writer {
    let mut config = Writer::default();
    for (value, size) in [(5, 5), (rate, 4), (channels, 4), (out, 4), (2, 5), (0, 3)] {
        config.put(value, size);
    }
    config
}

#[test]
fn riktiga_strommar_blir_som_i_ffmpeg() {
    // A pure tone makes the filter in SBR so sensitive that rounding shows in the numbers: in
    // the same frames FFmpeg and FAAD2 differ just as much from each other. Therefore
    // two of the files get a larger limit, for a certain share of the sound.
    let files: [(&str, &[u8], u32, usize, f32, f32); 6] = [
        ("stereo", include_bytes!("data/he_stereo.aac"), 48_000, 2, 3e-4, 0.02),
        ("mono", include_bytes!("data/he_mono.aac"), 44_100, 1, 6e-4, 0.1),
        ("5.1", include_bytes!("data/he_51.aac"), 48_000, 6, 1e-5, 0.0),
        ("32 kHz", include_bytes!("data/he_32k.aac"), 32_000, 2, 1e-5, 0.0),
        ("PS 48 kHz", include_bytes!("data/ps_48k.aac"), 48_000, 2, 1e-5, 0.0),
        ("PS 44,1 kHz", include_bytes!("data/ps_44k.aac"), 44_100, 2, 1e-5, 0.0),
    ];
    for (name, data, rate, channels, limit, most) in files {
        let mut ours = play(data, Framing::Adts, 1000);
        let format = ours.format.unwrap();
        assert_eq!((format.rate, format.channels, ours.decoder.damaged), (rate, channels, 0), "{name}");
        if channels == 1 {
            ours.pcm = doubled(&ours.pcm);
        }
        let theirs = reference(data, "aac");
        assert_eq!(ours.pcm.len(), theirs.len(), "{name}");
        let error = worst(&ours.pcm, &theirs);
        let off = ours.pcm.iter().zip(&theirs).filter(|(a, b)| (**a - **b).abs() > 1e-5).count();
        let share = off as f32 / theirs.len() as f32;
        println!("{name}: {error:.1e}, {:.2} % över 1e-5", 100.0 * share);
        assert!(error < limit && share <= most, "{name}: {error} {share}");
    }
}

/// Everything SBR can do: divisions, tones, noise, coupling, filters and smoothing.
#[test]
fn slumpad_sbr_blir_som_i_ffmpeg() {
    thread::scope(|s| {
        for rate in 3..12 {
            for channels in [1, 2] {
                s.spawn(move || {
                    let mut most = 0f32;
                    for seed in 1..=8 {
                        let stream = wrap(rate, channels, &made_up(rate, channels, 60, seed * 7919));
                        let mut ours = play(&stream, Framing::Adts, 1000);
                        assert_eq!((ours.decoder.damaged, ours.decoder.skipped), (0, 0));
                        if channels == 1 {
                            ours.pcm = doubled(&ours.pcm);
                        }
                        let theirs = reference(&stream, "aac");
                        assert_eq!(ours.pcm.len(), theirs.len());
                        most = most.max(worst_relative(&ours.pcm, &theirs, 2));
                    }
                    println!("{} Hz, {channels} kanaler: {most:.1e}", 2 * tables::RATES[rate]);
                    assert!(most < 5e-5, "{rate} {channels}: {most}");
                });
            }
        }
    });
}

/// All divisions, scales and ways of mixing, and changes between them.
#[test]
fn slumpad_ps_blir_som_i_ffmpeg() {
    thread::scope(|s| {
        for seed in 1..=60 {
            s.spawn(move || {
                let stream = wrap(6, 1, &made_up_stereo(6, 1, 60, seed * 7919, Some(false)));
                let ours = play(&stream, Framing::Adts, 1000);
                assert_eq!((ours.format.unwrap().channels, ours.decoder.damaged), (2, 0));
                assert_eq!(ours.decoder.speakers(), [Speaker::FrontLeft, Speaker::FrontRight]);
                let theirs = reference(&stream, "aac");
                assert_eq!(ours.pcm.len(), theirs.len());
                let error = worst_relative(&ours.pcm, &theirs, 2);
                assert!(error < 5e-5, "{seed}: {error}");
            });
        }
    });
}

/// Removes everything below about 1.3 kHz at 48 kHz.
fn without_bass(pcm: &[f32], channel: usize) -> Vec<f32> {
    const HALF: i32 = 512;
    let filter: Vec<f32> = (-HALF..=HALF)
        .map(|n| {
            let (x, turn) = (n as f64 * 1300.0 / 24_000.0 * PI, n as f64 / HALF as f64 * PI);
            let low = if n == 0 { 1.0 } else { x.sin() / x } * 1300.0 / 24_000.0;
            let low = low * (0.42 + 0.5 * turn.cos() + 0.08 * (2.0 * turn).cos());
            (if n == 0 { 1.0 - low } else { -low }) as f32
        })
        .collect();
    let side: Vec<f32> = pcm[channel..].iter().step_by(2).copied().collect();
    side.windows(filter.len()).map(|w| w.iter().zip(&filter).map(|(a, b)| a * b).sum()).collect()
}

/// In the two lowest bands from the QMF FFmpeg computes in its own way: there the phase goes
/// from the mirrored value to the one that is not mirrored. We mirror
/// both, and therefore compare only what is above.
#[test]
fn faserna_blir_som_i_ffmpeg_ovanfor_basen() {
    thread::scope(|s| {
        for seed in 1..=24 {
            s.spawn(move || {
                let stream = wrap(6, 1, &made_up_stereo(6, 1, 40, seed * 7919, Some(true)));
                let ours = play(&stream, Framing::Adts, 1000);
                assert_eq!((ours.format.unwrap().channels, ours.decoder.damaged), (2, 0));
                let theirs = reference(&stream, "aac");
                assert_eq!(ours.pcm.len(), theirs.len());
                let difference: Vec<f32> = ours.pcm.iter().zip(&theirs).map(|(a, b)| a - b).collect();
                let top = theirs.iter().fold(0f32, |m, v| m.max(v.abs()));
                let whole = difference.iter().fold(0f32, |m, v| m.max(v.abs())) / top;
                for channel in 0..2 {
                    let error = without_bass(&difference, channel).iter().fold(0f32, |m, v| m.max(v.abs())) / top;
                    println!("PS {seed}: {error:.1e} ovanför basen, {whole:.1e} i allt");
                    assert!(error < 5e-5, "{seed}: {error}");
                }
            });
        }
    });
}

/// The output sample rate can be given in advance: double, or the same as the core's.
#[test]
fn takten_kan_vara_sagd_i_forvag() {
    for (rate, out) in [(6, 3), (3, 3), (6, 6)] {
        for channels in [1, 2] {
            let frames = made_up(rate, channels, 60, 77);
            let config = config(rate, channels, out);
            let stream = loas(&config, &frames);
            let ours = play(&stream, Framing::Latm, 1000);
            assert_eq!(ours.format.unwrap().rate, tables::RATES[out]);
            let theirs = reference(&stream, "loas");
            let theirs = if theirs.len() == 2 * ours.pcm.len() {
                theirs.iter().step_by(2).copied().collect()
            } else {
                theirs
            };
            assert_eq!((ours.pcm.len(), ours.decoder.damaged), (theirs.len(), 0));
            let error = worst_relative(&ours.pcm, &theirs, channels);
            println!("{} till {} Hz, {channels}: {error:.1e}", tables::RATES[rate], tables::RATES[out]);
            assert!(error < 5e-5, "{rate} {out} {channels}: {error}");
            // As in MKV.
            let mut raw = Decoder::raw(&config.bytes()).unwrap();
            let mut pcm = Vec::new();
            for frame in &frames {
                let mut frame = frame.clone();
                frame.put(7, 3);
                raw.push(&frame.bytes());
                pcm.extend(raw.next_frame(false).unwrap().1);
            }
            assert!(pcm == ours.pcm);
        }
    }
}

/// As in MKV and MP4, where the description can promise PS in two ways.
#[test]
fn stereo_kan_vara_lovad_i_beskrivningen() {
    let stream = include_bytes!("data/ps_48k.aac");
    let whole = play(stream, Framing::Adts, 1000).pcm;
    let config = |parts: &[(usize, u32)]| {
        let mut out = Writer::default();
        parts.iter().for_each(|&(value, size)| out.put(value, size));
        out.bytes()
    };
    let first = config(&[(29, 5), (6, 4), (1, 4), (3, 4), (2, 5), (0, 3)]);
    let last = config(&[(2, 5), (6, 4), (1, 4), (0, 3), (0x2b7, 11), (5, 5), (1, 1), (3, 4), (0x548, 11), (1, 1)]);
    let unsaid = config(&[(2, 5), (6, 4), (1, 4), (0, 3)]);
    for config in [first, last, unsaid] {
        let mut decoder = Decoder::raw(&config).unwrap();
        let mut pcm = Vec::new();
        for frame in frames(stream) {
            decoder.push(frame);
            let (format, samples) = decoder.next_frame(false).unwrap();
            assert_eq!((format.rate, format.channels), (48_000, 2));
            pcm.extend(samples);
        }
        assert!(pcm == whole);
    }
}

#[test]
fn trasig_data_kraschar_inte() {
    let whole = include_bytes!("data/he_stereo.aac");
    let made_up = wrap(6, 2, &made_up(6, 2, 40, 5));
    let phases = wrap(6, 1, &made_up_stereo(6, 1, 40, 5, Some(true)));
    thread::scope(|s| {
        let streams = [&whole[..], &made_up, &phases, include_bytes!("data/ps_48k.aac")];
        for (seed, stream) in streams.into_iter().enumerate() {
            s.spawn(move || {
                let mut random = Random(seed as u32 + 1);
                for _ in 0..150 {
                    let mut broken = stream.to_vec();
                    for _ in 0..random.below(60) {
                        let at = random.below(broken.len());
                        broken[at] = random.below(256) as u8;
                    }
                    let played = play(&broken, Framing::Adts, 1 + random.below(3000));
                    assert!(played.pcm.iter().all(|v| v.is_finite()));
                    assert!(played.pcm.len() <= broken.len() / 8 * 2048 * 8);
                }
            });
        }
    });
}

#[test]
fn fortsatter_efter_ett_hal() {
    let stream = include_bytes!("data/he_stereo.aac");
    let whole = play(stream, Framing::Adts, 1000).pcm;
    for chunk in [1, 7, 188, 100_000] {
        assert!(play(stream, Framing::Adts, chunk).pcm == whole);
    }
    let mut decoder = Decoder::new(Framing::Adts);
    let mut pcm = Vec::new();
    for part in [&stream[..4000], &stream[5000..]] {
        decoder.push(part);
        while let Some((_, samples)) = decoder.next_frame(false) {
            pcm.extend(samples);
        }
        decoder.reset();
    }
    assert!(pcm.len() < whole.len());
    // The noise restarts at another place, so the samples are not the same, but
    // the strength of the last second must be.
    let tail = 2 * 48_000;
    for channel in 0..2 {
        let last = |pcm: &[f32]| energy(&pcm[pcm.len() - tail..], channel, 2);
        let ratio = last(&pcm) / last(&whole);
        println!("Kanal {channel} efter hålet: {ratio}");
        assert!((ratio - 1.0).abs() < 0.03, "{ratio}");
    }
}

#[test]
fn hur_snabbt_det_gar() {
    for (name, data) in [
        ("HE-AAC", &include_bytes!("data/he_stereo.aac")[..]),
        ("HE-AACv2", &include_bytes!("data/ps_48k.aac")[..]),
    ] {
        // The fastest round, since other tests run at the same time.
        let hour = (0..20).map(|_| {
            let start = std::time::Instant::now();
            let played = play(data, Framing::Adts, 1316);
            let samples = played.pcm.len() / played.format.unwrap().channels;
            start.elapsed().as_secs_f64() * 3600.0 * 48_000.0 / samples as f64
        }).fold(f64::MAX, f64::min);
        println!("En timme stereo i {name} tar {hour:.1} s");
        // Only to notice if something gets much slower, even without optimization.
        assert!(hour < 1200.0 * tid::times());
    }
}
