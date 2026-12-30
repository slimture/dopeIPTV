//! All the way through `Decoder`: the right channel in the right speaker, damaged sound without
//! pops, and equally loud volume.
use crate::common::ffmpeg;
use crate::tools::*;
use dopeplayer::audio::decoder::Decoder;
use dopeplayer::audio::mix::Settings;
use dopeplayer::demux::{Packet, Track};

const TONES: [f64; 8] = [300.0, 500.0, 700.0, 60.0, 900.0, 1100.0, 1300.0, 1500.0];

fn settings(channels: usize) -> Settings {
    Settings { channels, ..Settings::default() }
}

fn run(track: &Track, packets: &[Packet], settings: Settings) -> (usize, Vec<f32>) {
    let mut decoder = Decoder::new(track.codec, &track.private).unwrap();
    decoder.set(settings);
    let (mut channels, mut pcm) = (0, Vec::new());
    for n in 0..=packets.len() {
        if let Some(packet) = packets.get(n) {
            if packet.discontinuity {
                decoder.reset();
            }
            decoder.push(&packet.data);
        }
        while let Some(sound) = decoder.next_frame(n == packets.len()) {
            if let Ok(sound) = sound {
                assert!(channels == 0 || channels == sound.format.channels);
                channels = sound.format.channels;
                pcm.extend(sound.pcm);
            }
        }
    }
    (channels, pcm)
}

/// The strength of a tone in a channel.
fn tone(pcm: &[f32], channels: usize, channel: usize, frequency: f64) -> f64 {
    let part: Vec<f64> = pcm.chunks(channels).skip(12_000).take(24_000).map(|f| f64::from(f[channel])).collect();
    let (mut a, mut b) = (0.0, 0.0);
    for (n, v) in part.iter().enumerate() {
        let (sin, cos) = (std::f64::consts::TAU * frequency * n as f64 / 48_000.0).sin_cos();
        a += v * sin;
        b += v * cos;
    }
    2.0 * a.hypot(b) / part.len() as f64
}

/// A tone of its own in each channel, in WAV order.
fn tones(layout: &str, count: usize) -> String {
    let all: Vec<String> = TONES[..count].iter().map(|f| format!("0.2*sin(2*PI*{f}*t)")).collect();
    format!("aevalsrc={}:s=48000:d=1:c={layout}", all.join("|"))
}

const SURROUND: [&str; 13] = [
    "-c:a ac3 -b:a 448k -f mpegts", "-c:a eac3 -b:a 448k -f mpegts", "-c:a aac -b:a 384k -f mpegts",
    "-c:a aac -b:a 384k -f matroska", "-strict -2 -c:a dca -b:a 1509k -f mpegts", "-c:a flac -f matroska",
    "-c:a libvorbis -q:a 6 -f matroska", "-c:a libopus -mapping_family 1 -b:a 384k -f matroska", "-c:a pcm_s16le -f matroska", "-c:a alac -f matroska",
    "-strict -2 -c:a truehd -f matroska", "-strict -2 -c:a truehd -f mpegts", "-strict -2 -c:a truehd -f mp4 -movflags frag_keyframe+delay_moov",
];

#[test]
fn varje_kanal_kommer_ut_i_sin_hogtalare() {
    for args in SURROUND {
        // Back is sometimes called sides, but in 5.1 it is the same speakers.
        for layout in if args.contains("ac3") || args.contains("dca") || args.contains("truehd") { &["5.1(side)"][..] } else { &["5.1"] } {
            let file = encode(&tones(layout, 6), args);
            let (track, packets) = demux(&file, 4096);
            let (channels, pcm) = run(&track, &packets, settings(6));
            assert_eq!(channels, 6, "{args}");
            // The encoders change the bass themselves, so the reference is FFmpeg's decoder.
            let other = floats(&ffmpeg(&["-drc_scale", "0", "-i", "pipe:0", "-ar", "48000", "-f", "f32le"], &file));
            let theirs: Vec<f64> = (0..6).map(|n| tone(&other, 6, n, TONES[n])).collect();
            for channel in 0..6 {
                for (n, frequency) in TONES[..6].iter().enumerate() {
                    let found = tone(&pcm, 6, channel, *frequency);
                    let wanted = if n == channel { theirs[n] } else { 0.0 };
                    assert!((found - wanted).abs() < 0.015, "{args}: kanal {channel}, ton {n}: {found}");
                }
            }
            // In stereo: left, center and back left, but not right and no bass.
            let (channels, pcm) = run(&track, &packets, settings(2));
            assert_eq!(channels, 2);
            let left: Vec<f64> = TONES[..6].iter().map(|f| tone(&pcm, 2, 0, *f)).collect();
            println!("{args}: vänster {left:.3?}");
            assert!(left[0] > 0.07 && left[2] > 0.04 && left[4] > 0.04 && left[1] < 0.005 && left[5] < 0.005, "{args}: {left:?}");
        }
    }
    // 7.1: back before side, and down to 5.1 with both pairs in the sides.
    for args in ["-c:a flac -f matroska", "-c:a pcm_s16le -f matroska", "-c:a libvorbis -q:a 6 -f matroska", "-c:a libopus -mapping_family 1 -b:a 512k -f matroska"] {
        let (track, packets) = demux(&encode(&tones("7.1", 8), args), 4096);
        let (channels, pcm) = run(&track, &packets, settings(8));
        assert_eq!(channels, 8, "{args}");
        for channel in 0..8 {
            assert!((tone(&pcm, 8, channel, TONES[channel]) - 0.2).abs() < 0.015, "{args}: {channel}");
        }
        let (channels, pcm) = run(&track, &packets, settings(6));
        let left = (tone(&pcm, channels, 4, TONES[4]), tone(&pcm, channels, 4, TONES[6]));
        assert!(channels == 6 && (left.0 - 0.141).abs() < 0.012 && (left.1 - 0.141).abs() < 0.012, "{args}: {left:?}");
    }
}

/// The largest jump between two samples in the same channel.
fn step(pcm: &[f32], channels: usize) -> f32 {
    pcm.iter().zip(&pcm[channels..]).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max)
}

#[test]
fn skadat_ljud_smaller_inte() {
    // Low tones: the whole one has small steps, so a pop shows clearly.
    let source = "aevalsrc=0.4*sin(2*PI*110*t)|0.4*sin(2*PI*150*t):s=48000:d=3:c=stereo";
    let mut worst: Vec<(f32, f32, String)> = Vec::new();
    for args in [
        "-c:a mp2 -b:a 192k -f mpegts", "-c:a libmp3lame -b:a 192k -f mpegts", "-c:a aac -b:a 128k -f mpegts", "-c:a aac -b:a 128k -f latm",
        "-c:a ac3 -b:a 192k -f mpegts", "-c:a eac3 -b:a 192k -f mpegts", "-strict -2 -c:a dca -b:a 768k -f mpegts",
        "-c:a flac -f matroska", "-c:a libvorbis -q:a 4 -f matroska", "-c:a libopus -b:a 128k -f matroska",
        "-strict -2 -c:a truehd -f matroska", "-c:a alac -f matroska",
    ] {
        let args = args.replace("-f latm", "-f mpegts -mpegts_flags latm");
        let (track, packets) = demux(&encode(source, &args), 4096);
        let (channels, whole) = run(&track, &packets, settings(2));
        let usual = step(&whole, channels);
        let mut random = Random(77);
        let (mut most, mut flipped, mut peak) = (0f32, 0f32, 0f32);
        for round in 0..30 {
            let mut broken = packets.clone();
            for (n, packet) in broken.iter_mut().enumerate() {
                if n % 7 != round % 7 || packet.data.is_empty() {
                    continue;
                }
                match round % 3 {
                    0 => packet.data.truncate(random.next() % packet.data.len()),
                    1 => packet.data.clear(),
                    _ => {
                        for _ in 0..4 {
                            let at = random.next() % packet.data.len();
                            packet.data[at] ^= 1 << (random.next() % 8);
                        }
                    }
                }
            }
            if args.contains("truehd") {
                // Each frame builds on the previous one, and nothing in it says that one is missing.
                // The packaging does, as in the player.
                (1..broken.len()).for_each(|n| broken[n].discontinuity = broken[n - 1].data.is_empty());
            }
            let (channels, pcm) = run(&track, &broken, settings(2));
            if channels > 0 {
                let most = if round % 3 == 2 { &mut flipped } else { &mut most };
                *most = most.max(step(&pcm, channels));
                peak = peak.max(pcm.iter().fold(0.0, |m, v| m.max(v.abs())));
            }
        }
        println!("{args}: största steg helt {usual:.3}, avhugget eller borta {most:.3}, ändrade bitar {flipped:.3}, topp {peak:.2}");
        worst.push((most, peak, args));
    }
    // Changed bits can give wrong sound that cannot be told from the right one, but never louder than this.
    for (most, peak, args) in worst {
        assert!(most < 0.1 && peak <= 2.0, "{args}: {most} {peak}");
    }
}

#[test]
fn kanaler_blir_lika_starka() {
    // The same tone sent at different strengths, and the stream says how much.
    let level = |codec: &str, dialogue: i32, loudness: bool| {
        let volume = 10f64.powf(f64::from(dialogue) / 20.0);
        let source = format!("aevalsrc={volume}*sin(2*PI*440*t)|{volume}*sin(2*PI*440*t):s=48000:d=1:c=stereo");
        let (track, packets) = demux(&encode(&source, &format!("-c:a {codec} -b:a 192k -dialnorm {dialogue} -f mpegts")), 4096);
        // Without the compression, which otherwise changes the strength itself.
        let (channels, pcm) = run(&track, &packets, Settings { channels: 2, loudness, compression: Some(false), ..Settings::default() });
        20.0 * tone(&pcm, channels, 0, 440.0).log10()
    };
    for codec in ["ac3", "eac3"] {
        for dialogue in [-10, -17, -23, -27, -30] {
            let (plain, equal) = (level(codec, dialogue, false), level(codec, dialogue, true));
            println!("{codec} dialnorm {dialogue}: {plain:.1} dB, lika starkt {equal:.1} dB");
            assert!((plain - f64::from(dialogue)).abs() < 0.3 && (equal + 23.0).abs() < 0.3);
        }
        assert!((level(codec, -31, true) + 31.0).abs() < 0.3, "31 betyder inget");
    }
}

/// Puts elements first in each ADTS frame.
fn insert(frame: &[u8], write: impl Fn(&mut Writer)) -> Vec<u8> {
    let start = if frame[1] & 1 == 0 { 9 } else { 7 };
    let mut out = Writer::default();
    write(&mut out);
    frame[start..].iter().for_each(|&b| out.put(b.into(), 8));
    let size = start + out.data.len();
    let mut head = frame[..start].to_vec();
    head[3] = head[3] & !3 | (size >> 11) as u8;
    head[4] = (size >> 3) as u8;
    head[5] = head[5] & 0x1f | (size << 5) as u8;
    [head, out.data].concat()
}

#[test]
fn aac_med_sandarens_uppgifter() {
    let args = "-c:a aac -b:a 192k -f mpegts";
    let (track, packets) = demux(&encode("aevalsrc=0.1*sin(2*PI*440*t)|0.1*sin(2*PI*440*t):s=48000:d=1:c=stereo", args), 4096);
    // A packet can have several frames.
    let change = |write: &dyn Fn(&mut Writer)| -> Vec<Packet> {
        let mut out = packets.clone();
        for packet in &mut out {
            let (mut at, mut data) = (0, Vec::new());
            while at + 7 <= packet.data.len() {
                let d = &packet.data[at..];
                let size = usize::from(d[3] & 3) << 11 | usize::from(d[4]) << 3 | usize::from(d[5] >> 5);
                data.extend(insert(&d[..size], write));
                at += size;
            }
            packet.data = data;
        }
        out
    };
    let level = |packets: &[Packet], loudness, compression| {
        let (channels, pcm) = run(&track, packets, Settings { channels: 2, loudness, compression, ..Settings::default() });
        20.0 * tone(&pcm, channels, 0, 440.0).log10()
    };
    // Fill of type 11: the speech at -20 dB, and 6 dB down in all bands.
    let range = |w: &mut Writer| {
        w.put(6, 3);
        w.put(4, 4);
        w.put(11, 4);
        w.put(0b0001, 4);
        w.put(80 << 1, 8);
        w.put(0x80 | 24, 8);
        w.put(0, 8);
    };
    let with = change(&range);
    let levels = [level(&with, false, None), level(&with, true, Some(false)), level(&with, true, None), level(&with, false, Some(true))];
    println!("AAC, dynamic_range_info: {levels:.2?}");
    for (found, wanted) in levels.iter().zip([-20.0, -23.0, -29.02, -26.02]) {
        assert!((found - wanted).abs() < 0.2, "{levels:?}");
    }
    // DVB in a data element: mode 1, 48.164 - 6.0206 * 9 = -6.02 dB. Takes precedence over the other.
    let both = change(&|w| {
        w.put(4, 3);
        w.put(0, 4);
        w.put(0, 1);
        w.put(5, 8);
        [0xbc, 0xc4, 0x04, 0x01, 0x90].iter().for_each(|&b| w.put(b, 8));
        range(w);
    });
    let levels = [level(&both, false, None), level(&both, true, None)];
    println!("AAC, DVB: {levels:.2?}");
    assert!((levels[0] + 20.0).abs() < 0.2 && (levels[1] + 29.02).abs() < 0.2, "{levels:?}");
}
