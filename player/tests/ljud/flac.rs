//! FLAC must be exactly equal, bit for bit.
use crate::common::{Temp, ffmpeg};
use crate::tools::*;
use dopeplayer::audio::flac::Decoder;

struct Played {
    rate: u32,
    channels: usize,
    bits: u32,
    samples: Vec<i32>,
    intact: Option<bool>,
    damaged: u64,
}

fn exact(file: &[u8]) -> Played {
    let (track, packets) = demux(file, 5000);
    let mut decoder = Decoder::new(&track.private);
    decoder.verify();
    let mut played = Played { rate: 0, channels: 0, bits: 0, samples: Vec::new(), intact: None, damaged: 0 };
    for packet in &packets {
        let frame = decoder.decode(&packet.data).unwrap();
        (played.rate, played.channels, played.bits) = (frame.format.rate, frame.format.channels, frame.bits);
        played.samples.extend(frame.samples);
    }
    played.intact = decoder.intact();
    played.damaged = decoder.damaged;
    played
}

/// To a file and not a pipe, so that FFmpeg can go back and write the checksum.
fn encode_file(source: &str, args: &str) -> Vec<u8> {
    let file = Temp::new(&format!("{:x}.mkv", args.len() * 7919 + source.len() * 31 + source.as_ptr() as usize));
    encode(source, &format!("{args} -y {} -f null", file.0));
    file.read()
}

#[test]
fn exakt_som_ffmpeg() {
    std::thread::scope(|scope| {
        for (rate, layout, args) in [
            (44_100, "stereo", "-sample_fmt s16"), (44_100, "stereo", "-sample_fmt s16 -compression_level 0"),
            (44_100, "stereo", "-sample_fmt s16 -compression_level 12"), (48_000, "mono", "-sample_fmt s16 -lpc_type none"),
            (48_000, "stereo", "-sample_fmt s16 -lpc_type fixed"), (48_000, "stereo", "-sample_fmt s16 -ch_mode left_side"),
            (48_000, "stereo", "-sample_fmt s16 -ch_mode right_side"), (48_000, "stereo", "-sample_fmt s16 -ch_mode mid_side"),
            (48_000, "stereo", "-sample_fmt s32"), (96_000, "stereo", "-sample_fmt s32 -compression_level 12"),
            (48_000, "stereo", "-sample_fmt s32 -strict -2 -bits_per_raw_sample 32"),
            (48_000, "stereo", "-sample_fmt s32 -strict -2 -bits_per_raw_sample 32 -ch_mode mid_side"),
            (192_000, "mono", "-sample_fmt s32"), (48_000, "5.1", "-sample_fmt s32"), (48_000, "7.1", "-sample_fmt s16"),
            (44_100, "3.0", "-sample_fmt s16"), (44_100, "quad", "-sample_fmt s16"), (44_100, "5.0", "-sample_fmt s16"),
            (8000, "mono", "-sample_fmt s16 -frame_size 100"), (22_050, "stereo", "-sample_fmt s16 -frame_size 16384"),
            (12_345, "stereo", "-sample_fmt s16"),
        ] {
            scope.spawn(move || {
                let file = encode_file(&source(rate, layout, 0.5), &format!("-c:a flac {args} -f matroska"));
                let theirs = ints(&ffmpeg(&["-i", "pipe:0", "-f", "s32le"], &file));
                let ours = exact(&file);
                assert_eq!(ours.rate, rate);
                assert_eq!(ours.samples.len(), theirs.len(), "{rate} {layout} {args}");
                let shift = 32 - ours.bits;
                assert!(ours.samples.iter().zip(&theirs).all(|(a, b)| a << shift == *b), "{rate} {layout} {args}");
                assert_eq!((ours.intact, ours.damaged), (Some(true), 0), "{rate} {layout} {args}");
                println!("FLAC {rate} {layout} {args}: {} bitar, exakt lika", ours.bits);
            });
        }
    });
}

/// Bits written with a sign.
fn put(w: &mut Writer, value: i64, count: usize) {
    w.put(value as u64, count);
}

/// A frame with everything the encoders rarely or never write, and the sound that must
/// come out. Nothing if the sound happened to get too loud.
fn odd_frame(random: &mut Random, bits: usize, channels: usize, number: u64) -> Option<(Vec<u8>, Vec<i64>)> {
    let block = [192, 256, 77, 1, 16, 4096][random.next() % 6];
    let mut w = Writer::default();
    w.put(0xfff8, 16);
    match block {
        192 => w.put(1, 4),
        256 => w.put(8, 4),
        4096 => w.put(12, 4),
        _ => w.put(7, 4),
    }
    w.put(13, 4);
    w.put(channels as u64 - 1, 4);
    w.put([(8, 1), (12, 2), (16, 4), (20, 5), (24, 6), (32, 7)].iter().find(|b| b.0 == bits).unwrap().1, 3);
    w.put(0, 1);
    w.put(number, 8);
    if !matches!(block, 192 | 256 | 4096) {
        w.put(block as u64 - 1, 16);
    }
    w.put(48_000, 16);
    let sum = crc(&w.data, 8, 7);
    w.put(sum, 8);
    let mut sound = Vec::new();
    for _ in 0..channels {
        let wasted = random.next() % 4;
        let depth = bits - wasted;
        w.put(0, 1);
        let kind = random.next() % 5;
        let code = |kind: usize, w: &mut Writer| {
            w.put(kind as u64, 6);
            w.put(u64::from(wasted > 0), 1);
            if wasted > 0 {
                w.put(1, wasted);
            }
        };
        let limit = 1i64 << (depth - 1);
        let mut samples: Vec<i64>;
        if kind == 0 {
            code(0, &mut w);
            let value = random.next() as i64 % limit - limit / 2;
            put(&mut w, value, depth);
            samples = vec![value; block];
        } else if kind == 1 {
            code(1, &mut w);
            samples = (0..block).map(|_| (random.next() as i64 * 77) % limit).collect();
            samples.iter().for_each(|&v| put(&mut w, v, depth));
        } else {
            // A prediction, with the error coded in every way there is.
            let (order, weights, shift) = if kind == 2 {
                let order = (random.next() % 5).min(block);
                (order, [&[][..], &[1], &[2, -1], &[3, -3, 1], &[4, -6, 4, -1]][order].to_vec(), 0)
            } else {
                let order = (1 + random.next() % 32).min(block);
                // Weights that together are below one, so that the sound does not grow.
                (order, (0..order).map(|_| (random.next() % 61) as i64 - 30).collect(), 10)
            };
            code(if kind == 2 { 8 + order } else { 31 + order }, &mut w);
            samples = (0..order).map(|_| random.next() as i64 % 8).collect();
            samples.iter().for_each(|&v| put(&mut w, v, depth));
            if kind > 2 {
                w.put(6, 4);
                w.put(shift, 5);
                weights.iter().for_each(|&v| put(&mut w, v, 7));
            }
            let size = 4 + random.next() % 2;
            w.put(size as u64 - 4, 2);
            let mut parts = random.next() % 4;
            while !block.is_multiple_of(1 << parts) || block >> parts < order {
                parts -= 1;
            }
            w.put(parts as u64, 4);
            for part in 0..1 << parts {
                let escaped = random.next().is_multiple_of(4);
                let parameter = if escaped { (1 << size) - 1 } else { random.next() % 6 };
                w.put(parameter as u64, size);
                let width = random.next() % 5;
                if escaped {
                    w.put(width as u64, 5);
                }
                for _ in if part == 0 { order } else { 0 }..block >> parts {
                    let error = if escaped && width == 0 { 0 } else {
                        let half = if escaped { 1 << (width - 1) } else { 4 };
                        random.next() as i64 % (2 * half) - half
                    };
                    let guess: i64 = weights.iter().zip(samples.iter().rev()).map(|(a, b)| a * b).sum();
                    samples.push(error + (guess >> shift));
                    if escaped {
                        put(&mut w, error, width);
                    } else {
                        let folded = if error < 0 { -2 * error - 1 } else { 2 * error } as u64;
                        w.put(0, (folded >> parameter) as usize);
                        w.put(1, 1);
                        w.put(folded, parameter);
                    }
                }
            }
        }
        if samples.iter().any(|v| !(-limit..limit).contains(v)) {
            return None;
        }
        sound.push(samples.iter().map(|v| v << wasted).collect::<Vec<_>>());
    }
    w.bits = w.data.len() * 8;
    let sum = crc(&w.data, 16, 0x8005);
    w.put(sum, 16);
    Some((w.data, (0..block).flat_map(|n| sound.iter().map(move |c| c[n]).collect::<Vec<_>>()).collect()))
}

pub fn crc(data: &[u8], size: u32, polynomial: u64) -> u64 {
    data.iter().fold(0, |sum, &byte| {
        (0..8).fold(sum ^ u64::from(byte) << (size - 8), |c, _| {
            (c << 1 ^ if c >> (size - 1) & 1 != 0 { polynomial } else { 0 }) & ((1 << size) - 1)
        })
    })
}

#[test]
fn handskrivna_ramar() {
    let mut random = Random(11);
    for bits in [8, 12, 16, 20, 24, 32] {
        for channels in [1, 2, 3, 8] {
            let mut stream = b"fLaC\x80\0\0\x22".to_vec();
            let mut w = Writer::default();
            [(1, 16), (4096, 16), (0, 24), (0, 24), (48_000, 20), (channels as u64 - 1, 3), (bits as u64 - 1, 5), (0, 36)]
                .iter()
                .for_each(|&(value, size)| w.put(value, size));
            stream.extend(w.data);
            stream.extend([0; 16]);
            let mut decoder = Decoder::new(&stream);
            let mut wanted = Vec::new();
            for number in 0..30 {
                let (data, sound) =
                    std::iter::repeat_with(|| odd_frame(&mut random, bits, channels, number)).flatten().next().unwrap();
                let frame = decoder.decode(&data).unwrap();
                assert!(!frame.damaged && frame.samples.iter().map(|&v| i64::from(v)).eq(sound.iter().copied()));
                assert_eq!((frame.bits as usize, frame.format.channels), (bits, channels));
                stream.extend(data);
                wanted.extend(sound);
            }
            if bits == 12 || bits == 20 {
                continue; // FFmpeg reads them only when the stream says 16 or 24.
            }
            // FFmpeg must read the stream this way too, otherwise the test itself is wrong.
            let theirs = ints(&ffmpeg(&["-loglevel", "fatal", "-f", "flac", "-i", "pipe:0", "-f", "s32le"], &stream));
            assert_eq!(theirs.len(), wanted.len(), "{bits} {channels}");
            assert!(theirs.iter().zip(&wanted).all(|(a, b)| i64::from(*a) == b << (32 - bits)), "{bits} {channels}");
        }
    }
}

#[test]
fn kanalernas_plats_star_i_filen() {
    use dopeplayer::audio::aac::Speaker::*;
    for (layout, wanted) in [
        ("2.1", [FrontLeft, FrontRight, Lfe]),
        ("3.0(back)", [FrontLeft, FrontRight, BackCenter]),
        ("3.0", [FrontLeft, FrontRight, FrontCenter]),
    ] {
        let (track, packets) = demux(&encode_file(&source(48_000, layout, 0.1), "-loglevel fatal -c:a flac -f matroska"), 4096);
        assert_eq!(Decoder::new(&track.private).decode(&packets[0].data).unwrap().speakers, wanted);
    }
}

#[test]
fn trasig_ram_blir_tyst_och_lika_lang() {
    let file = encode_file(&source(48_000, "stereo", 1.0), "-c:a flac -sample_fmt s16 -f matroska");
    let (track, mut packets) = demux(&file, 4096);
    let whole = play_packets(&track, &packets);
    let at = packets[3].data.len() / 2;
    packets[3].data[at] ^= 4;
    let broken = play_packets(&track, &packets);
    assert_eq!(broken.pcm.len(), whole.pcm.len());
    let one = whole.frames[0].1 * 2;
    // The transition to silence, and back, takes 4 ms.
    let fade = 2 * 192;
    assert!(broken.pcm[3 * one + fade..4 * one].iter().all(|&v| v == 0.0));
    assert_eq!(broken.pcm[4 * one + fade..], whole.pcm[4 * one + fade..]);
    // The frames do not depend on each other, so it is possible to start anywhere.
    assert_eq!(play_packets(&track, &packets[4..]).pcm, whole.pcm[4 * one..]);
}

#[test]
fn trasig_data_kraschar_inte() {
    for (layout, args) in [("5.1", "-sample_fmt s32"), ("stereo", "-sample_fmt s16")] {
        let (track, packets) = demux(&encode_file(&source(48_000, layout, 0.3), &format!("-c:a flac {args} -f matroska")), 4096);
        damage(&track, &packets, 60, 65_536);
        // Without the right checksum last everything stops there, so make the checksum right too.
        let mut random = Random(5);
        let mut decoder = Decoder::new(&track.private);
        for _ in 0..3000 {
            let mut data = packets[random.next() % packets.len()].data.clone();
            let end = data.len() - 2;
            for _ in 0..1 + random.next() % 3 {
                let at = 7 + random.next() % (end - 7).min(60);
                data[at] = random.next() as u8;
            }
            let sum = crc(&data[..end], 16, 0x8005) as u16;
            data[end..].copy_from_slice(&sum.to_be_bytes());
            if let Some(frame) = decoder.decode(&data) {
                assert!(frame.samples.len() <= 65_536 * 8);
            }
        }
    }
}
