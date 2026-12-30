//! AC-3 and E-AC-3 from the outside, as the player uses them. The accuracy against FFmpeg
//! is tested in `src/audio/ac3/tests.rs`, where the noise can be turned off in the stream.
use dopeplayer::audio::ac3::{Decoder, Error, Format, Speaker};

mod common;
use common::ffmpeg;

const FRAME: usize = 1536;

fn stream(name: &str, channels: usize, kbps: u32, seconds: u32) -> Vec<u8> {
    let sound: Vec<String> =
        (0..channels).map(|c| format!("0.3*sin(2*PI*{}*t)+0.2*(random({c})-0.5)", 200 + 300 * c)).collect();
    let layout = if channels == 6 { "5.1(side)" } else { "stereo" };
    let source = format!("aevalsrc={}:s=48000:d={seconds}:c={layout}", sound.join("|"));
    ffmpeg(&["-f", "lavfi", "-i", &source, "-c:a", name, "-b:a", &format!("{kbps}k"), "-f", name], &[])
}

struct Played {
    formats: Vec<Format>,
    pcm: Vec<f32>,
    errors: Vec<Error>,
    decoder: Decoder,
}

fn play_with(mut decoder: Decoder, data: &[u8], chunk: usize) -> Played {
    let (mut formats, mut pcm, mut errors) = (Vec::new(), Vec::new(), Vec::new());
    let mut take = |decoder: &mut Decoder, end: bool| {
        while let Some(frame) = decoder.next_frame(end) {
            match frame {
                Ok((format, samples)) => {
                    formats.push(format);
                    pcm.extend(samples);
                }
                Err(error) => errors.push(error),
            }
        }
    };
    for part in data.chunks(chunk) {
        decoder.push(part);
        take(&mut decoder, false);
    }
    take(&mut decoder, true);
    Played { formats, pcm, errors, decoder }
}

fn play(data: &[u8], chunk: usize) -> Played {
    let mut decoder = Decoder::new();
    // The noise depends on how many frames have passed, so without it everything can be compared.
    decoder.dither = false;
    play_with(decoder, data, chunk)
}

#[test]
fn storleken_pa_bitarna_spelar_ingen_roll() {
    for data in [stream("ac3", 2, 192, 1), stream("eac3", 6, 384, 1)] {
        let whole = play(&data, data.len());
        assert!(!whole.pcm.is_empty() && whole.errors.is_empty());
        for chunk in [1, 2, 767, 768, 769, 5000] {
            let played = play(&data, chunk);
            assert_eq!(played.pcm, whole.pcm, "{chunk}");
            assert_eq!((played.decoder.skipped, played.decoder.damaged), (0, 0));
        }
    }
}

#[test]
fn hittar_takten_i_skrap() {
    let data = stream("ac3", 6, 448, 1);
    // Also something that looks like the start of a frame.
    let mut dirty = vec![0x0b, 0x77, 0, 0, 0x1e, 0x40, 1, 2, 3, 0x0b];
    dirty.extend(&data);
    let played = play(&dirty, 1000);
    assert_eq!(played.pcm, play(&data, 1000).pcm);
    assert_eq!(played.decoder.skipped, 10);
}

#[test]
fn fortsatter_efter_ett_hal() {
    for name in ["ac3", "eac3"] {
        let data = stream(name, 6, 384, 2);
        let whole = play(&data, 1316);
        let middle = data.len() / 2;
        let cut = [&data[..middle], &data[middle + 900..]].concat();
        let played = play(&cut, 1316);
        assert!(played.errors.is_empty());
        assert!(played.formats.len() >= whole.formats.len() - 3);
        // Two frames after the gap the audio is exactly the same again.
        let tail = (whole.formats.len() / 2 - 3) * FRAME * 6;
        assert_eq!(played.pcm[played.pcm.len() - tail..], whole.pcm[whole.pcm.len() - tail..]);
    }
}

#[test]
fn trasig_ram_blir_tystnad_utan_att_tiden_flyttas() {
    let data = stream("ac3", 2, 192, 1);
    let whole = play(&data, data.len());
    let mut broken = data.clone();
    broken[768 * 10 + 300] ^= 0x10;
    let played = play(&broken, 1000);
    assert_eq!((played.decoder.damaged, played.decoder.skipped), (1, 0));
    assert_eq!(played.pcm.len(), whole.pcm.len());
    // The first 256 samples fade out the frame before, then it is silent.
    assert!(played.pcm[(10 * FRAME + 256) * 2..11 * FRAME * 2].iter().all(|&v| v == 0.0));
    assert_eq!(played.pcm[..10 * FRAME * 2], whole.pcm[..10 * FRAME * 2]);
    assert_eq!(played.pcm[(11 * FRAME + 256) * 2..], whole.pcm[(11 * FRAME + 256) * 2..]);
}

#[test]
fn nollstallning_borjar_om() {
    let data = stream("eac3", 6, 384, 1);
    let mut decoder = play(&data, 1316).decoder;
    decoder.push(&data[..500]);
    decoder.reset();
    decoder.push(&data);
    let mut again = Vec::new();
    while let Some(frame) = decoder.next_frame(true) {
        again.extend(frame.unwrap().1);
    }
    assert_eq!(again, play(&data, 1316).pcm);
}

#[test]
fn trasig_data_kraschar_inte() {
    let mut seed = 1u32;
    let mut random = || {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        seed as usize
    };
    for data in [stream("ac3", 6, 384, 1), stream("eac3", 2, 96, 1)] {
        for _ in 0..40 {
            let mut broken = data.clone();
            for _ in 0..30 {
                let at = random() % broken.len();
                broken[at] = random() as u8;
            }
            broken.truncate(random() % broken.len());
            let played = play(&broken, 1 + random() % 5000);
            // Never more audio than the smallest frames in E-AC-3 can carry.
            assert!(played.pcm.len() <= (broken.len() / 16 + 1) * FRAME * 16);
        }
    }
}

/// The noise is random, so only the level can be compared: what differs from the audio without noise.
#[test]
fn bruset_ar_lika_starkt_som_ffmpegs() {
    for name in ["ac3", "eac3"] {
        let data = stream(name, 2, 96, 60);
        let raw = ffmpeg(&["-drc_scale", "0", "-f", name, "-i", "pipe:0", "-f", "f32le"], &data);
        let theirs: Vec<f32> = raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect();
        let [quiet, noisy] = [false, true].map(|dither| {
            let mut decoder = Decoder::new();
            (decoder.dither, decoder.compression) = (dither, 0.0);
            play_with(decoder, &data, 4096).pcm
        });
        assert_eq!(quiet.len(), theirs.len());
        let power = |a: &[f32]| a.iter().zip(&quiet).map(|(a, b)| f64::from(a - b).powi(2)).sum::<f64>();
        let level = 10.0 * (power(&noisy) / power(&theirs)).log10();
        println!("{name}: vårt brus är {level:.3} dB starkare, {:.1} dB under ljudet",
            10.0 * (theirs.iter().map(|&v| f64::from(v).powi(2)).sum::<f64>() / power(&theirs)).log10());
        assert!(level.abs() < 0.2, "{level}");
    }
}

#[test]
fn kanalerna_ligger_som_i_ffmpeg() {
    use Speaker::*;
    let played = play(&stream("ac3", 6, 448, 1), 4096);
    let format = played.formats[0];
    assert!(played.formats.iter().all(|&f| f == format));
    assert_eq!((format.rate, format.channels, format.dual_mono), (48_000, 6, false));
    let order: Vec<Speaker> = format.speakers().collect();
    assert_eq!(order, [FrontLeft, FrontRight, FrontCenter, LowFrequency, SideLeft, SideRight]);
}

#[test]
fn det_som_inte_stods_sags_tydligt() {
    let ac3 = stream("ac3", 2, 192, 1);
    let eac3 = stream("eac3", 2, 192, 1);
    let cases: [(&str, &[u8], usize, u8); 4] = [
        ("half", &ac3, 5, 9 << 3),
        ("newer", &eac3, 5, 17 << 3),
        ("reserved", &eac3, 2, 3 << 6),
        ("half", &eac3, 4, 3 << 6),
    ];
    for (name, data, at, value) in cases {
        let mut frame = data[..768].to_vec();
        frame[at] |= value;
        seal(&mut frame);
        let played = play(&frame, 768);
        assert!(played.pcm.is_empty());
        let [Error::Unsupported(what)] = played.errors[..] else { panic!("{name}: {:?}", played.errors) };
        println!("{name}: {what}");
        assert!(what.contains(name), "{what}");
    }
}

fn seal(frame: &mut [u8]) {
    let end = frame.len() - 2;
    let mut sum = 0u16;
    for &byte in &frame[2..end] {
        sum ^= u16::from(byte) << 8;
        for _ in 0..8 {
            sum = sum << 1 ^ if sum & 0x8000 != 0 { 0x8005 } else { 0 };
        }
    }
    frame[end..].copy_from_slice(&sum.to_be_bytes());
}

/// Run by hand: `cargo test --release --test ac3 -- --ignored --nocapture`.
#[test]
#[ignore]
fn farten_for_en_timme() {
    for (name, kbps) in [("ac3", 448), ("eac3", 384)] {
        let data = stream(name, 6, kbps, 60);
        let mut decoder = Decoder::new();
        let start = std::time::Instant::now();
        let mut samples = 0;
        for _ in 0..60 {
            for part in data.chunks(1316) {
                decoder.push(part);
                while let Some(frame) = decoder.next_frame(false) {
                    samples += frame.unwrap().1.len();
                }
            }
        }
        let took = start.elapsed().as_secs_f64();
        let sound = samples as f64 / 6.0 / 48_000.0;
        println!("{name} 5.1 {kbps} kbit/s: {sound:.0} s ljud på {took:.2} s, {:.0} gånger fortare", sound / took);
    }
}
