//! Opus against libopus through FFmpeg. SILK goes through a filter of our own to 48 kHz,
//! so there it is the sound and not every sample that must match.
use crate::common::ffmpeg;
use crate::tools::*;
use dopeplayer::audio::{layout, opus::Decoder};

/// All sound with all channels, and how many packets were damaged.
fn raw(file: &[u8]) -> (usize, Vec<f32>, u64) {
    let (track, packets) = demux(file, 4000);
    let mut decoder = Decoder::new(&track.private).unwrap();
    let (mut pcm, mut channels) = (Vec::new(), 0);
    for packet in &packets {
        let (format, sound) = decoder.decode(&packet.data);
        assert_eq!(format.rate, 48_000);
        channels = format.channels;
        pcm.extend(sound);
    }
    (channels, pcm, decoder.damaged)
}

/// FFmpeg clips to 16 bits and writes the channels in the order from WAV.
fn alike(file: &[u8]) -> (Vec<f32>, Vec<f32>) {
    let theirs = floats(&ffmpeg(&["-flags2", "skip_manual", "-c:a", "libopus", "-i", "pipe:0", "-f", "f32le"], file));
    let (channels, ours, damaged) = raw(file);
    let order = layout::order(layout::vorbis(channels));
    let sorted = |frame: &[f32]| order.iter().map(|&c| frame[c].clamp(-1.0, 1.0)).collect::<Vec<_>>();
    let ours: Vec<f32> = ours.chunks(channels).flat_map(sorted).collect();
    assert_eq!((ours.len(), damaged), (theirs.len(), 0));
    (ours, theirs)
}

/// How strong the sound is compared with the difference, in decibels.
fn clarity(ours: &[f32], theirs: &[f32]) -> f64 {
    let sound: f64 = theirs.iter().map(|v| (*v as f64).powi(2)).sum();
    let error: f64 = ours.iter().zip(theirs).map(|(a, b)| (*a as f64 - *b as f64).powi(2)).sum();
    10.0 * (sound / (error + 1e-12)).log10()
}

/// Roughly a voice: overtones that glide and come in syllables.
fn voice(layout: &str, highest: usize) -> String {
    let one = |c: usize| {
        let tones: Vec<String> = (1..=highest / 130)
            .map(|k| format!("sin(2*PI*{k}*({}*t+6*sin(2*t)))/{}", 120 + 13 * c, k + 2))
            .collect();
        format!("0.3*({})*(0.55+0.45*sin(9*t))+0.002*(random(0)-0.5)", tones.join("+"))
    };
    let sound: Vec<String> = (0..if layout == "mono" { 1 } else { 2 }).map(one).collect();
    format!("aevalsrc={}:s=48000:d=3:c={layout}", sound.join("|"))
}

fn toc(file: &[u8]) -> std::collections::BTreeSet<u8> {
    demux(file, 9000).1.iter().map(|p| p.data[0] >> 3).collect()
}

#[test]
fn celt_som_libopus() {
    std::thread::scope(|scope| {
        for (layout, args) in [
            ("stereo", "-b:a 128k"), ("stereo", "-b:a 510k -frame_duration 10"), ("mono", "-b:a 64k"),
            ("stereo", "-b:a 96k -frame_duration 2.5 -application lowdelay"),
            ("mono", "-b:a 48k -frame_duration 5 -application lowdelay"),
            ("stereo", "-b:a 24k -frame_duration 10 -application lowdelay"),
            ("mono", "-b:a 16k -application lowdelay -cutoff 12000"), ("mono", "-b:a 20k -application lowdelay -cutoff 4000"),
            ("stereo", "-b:a 40k -application lowdelay -cutoff 8000"), ("stereo", "-b:a 160k -frame_duration 60"),
            ("stereo", "-b:a 120k -vbr off -frame_duration 120"), ("3.0", "-b:a 192k"), ("quad", "-b:a 256k"),
            ("5.0", "-b:a 256k"), ("5.1", "-b:a 384k"), ("7.1", "-b:a 512k"), ("5.1", "-b:a 384k -mapping_family 255"),
        ] {
            scope.spawn(move || {
                // Near full strength libopus rounds off the peaks when it becomes 16 bits.
                let file = encode(&source(48_000, layout, 2.0), &format!("-af volume=0.6 -c:a libopus {args} -f matroska"));
                assert!(toc(&file).iter().all(|c| *c >= 16), "{layout} {args}");
                let (ours, theirs) = alike(&file);
                let worst = worst(&ours, &theirs);
                println!("{layout} {args}: {worst:e} {:.1} dB", clarity(&ours, &theirs));
                assert!(worst < 5e-5, "{layout} {args}: {worst:e}");
            });
        }
    });
}

#[test]
fn silk_och_blandat_som_libopus() {
    std::thread::scope(|scope| {
        for (layout, args, configs, least) in [
            ("mono", "-b:a 10k -cutoff 4000", 0..4, 38.0), ("mono", "-b:a 12k -cutoff 6000 -frame_duration 60", 4..8, 38.0),
            ("mono", "-b:a 16k -cutoff 8000 -frame_duration 40", 8..12, 38.0),
            ("mono", "-b:a 16k -cutoff 8000 -frame_duration 10", 8..12, 38.0),
            ("stereo", "-b:a 20k -cutoff 8000", 8..12, 38.0),
            ("stereo", "-b:a 24k -cutoff 4000 -frame_duration 60", 0..4, 38.0),
            ("mono", "-b:a 24k -packet_loss 20 -fec on -cutoff 8000", 8..12, 38.0),
            ("mono", "-b:a 28k -cutoff 12000", 12..16, 38.0), ("stereo", "-b:a 40k -frame_duration 10", 12..16, 38.0),
            ("stereo", "-b:a 36k -frame_duration 20", 12..16, 38.0),
        ] {
            scope.spawn(move || {
                let args = format!("-c:a libopus -application voip {args} -f matroska");
                let file = encode(&voice(layout, 3000), &args);
                let (ours, theirs) = alike(&file);
                let clarity = clarity(&ours, &theirs);
                println!("{layout} {args}: {clarity:.1} dB {:?}", toc(&file));
                assert!(toc(&file).iter().any(|c| configs.contains(c)), "{args}: {:?}", toc(&file));
                assert!(clarity > least, "{layout} {args}: {clarity:.1} dB");
            });
        }
    });
}

#[test]
fn ts_och_matroska_ger_samma_ljud() {
    for (layout, args) in [("stereo", "-b:a 96k"), ("mono", "-b:a 16k"), ("5.1", "-b:a 256k"), ("7.1", "-b:a 300k")] {
        let make = |container: &str| {
            encode(&source(48_000, layout, 1.0), &format!("-af volume=0.5 -c:a libopus {args} -f {container}"))
        };
        let (mkv, ts) = (make("matroska"), make("mpegts"));
        let (_, first, _) = raw(&mkv);
        let (channels, second, damaged) = raw(&ts);
        assert_eq!(damaged, 0);
        // In TS the packets say what must be removed. Matroska has it in the file.
        let gone = first.len() - second.len();
        assert!(gone.is_multiple_of(channels) && gone / channels < 1920, "{layout}: {gone}");
        let start = 312 * channels;
        assert!(first[start..start + second.len()] == second[..], "{layout}");
        for size in [1, 191, 5000] {
            let played = play(&ts, size);
            assert!(played.errors.is_empty());
            assert_eq!(played.pcm.len() / played.format.unwrap().channels, second.len() / channels);
        }
    }
}

/// Several frames in one packet: all four ways, with and without padding.
#[test]
fn ramar_i_paket() {
    let file = encode(&source(48_000, "stereo", 1.0), "-c:a libopus -b:a 96k -f matroska");
    let (track, packets) = demux(&file, 4000);
    let frames: Vec<&[u8]> = packets.iter().take(48).map(|p| &p.data[1..]).collect();
    let first = packets[0].data[0] & !3;
    let play = |packets: &[Vec<u8>]| {
        let mut decoder = Decoder::new(&track.private).unwrap();
        let sound: Vec<f32> = packets.iter().flat_map(|p| decoder.decode(p).1).collect();
        (sound, decoder.damaged)
    };
    let alone = play(&frames.iter().map(|f| [&[first], *f].concat()).collect::<Vec<_>>());
    assert_eq!(alone.1, 0);
    let length = |n: usize| if n < 252 { vec![n as u8] } else { vec![(252 + n % 4) as u8, ((n - 252) / 4) as u8] };
    let pairs = frames.chunks(2).map(|f| [vec![first | 2], length(f[0].len()), f.concat()].concat());
    assert!(play(&pairs.collect::<Vec<_>>()) == alone);
    for padding in [0, 3, 254, 255, 700] {
        let many = frames.chunks(3).map(|f| {
            let mut packet = vec![first | 3, 0x80 | 3 | if padding > 0 { 0x40 } else { 0 }];
            if padding > 0 {
                let mut left = padding;
                while left > 254 {
                    packet.push(255);
                    left -= 254;
                }
                packet.push(left as u8);
            }
            f[..2].iter().for_each(|f| packet.extend(length(f.len())));
            packet.extend(f.concat());
            packet.resize(packet.len() + padding, 0);
            packet
        });
        assert!(play(&many.collect::<Vec<_>>()) == alone, "{padding}");
    }
    // Frames of equal length have no length written out.
    let file = encode(&source(48_000, "stereo", 1.0), "-c:a libopus -b:a 96k -vbr off -f matroska");
    let (_, packets) = demux(&file, 4000);
    let frames: Vec<&[u8]> = packets.iter().take(48).map(|p| &p.data[1..]).collect();
    let alone = play(&packets[..48].iter().map(|p| p.data.clone()).collect::<Vec<_>>());
    let pairs = frames.chunks(2).map(|f| [vec![first | 1], f.concat()].concat());
    assert!(play(&pairs.collect::<Vec<_>>()) == alone);
    let many = frames.chunks(6).map(|f| [vec![first | 3, 6], f.concat()].concat());
    assert!(play(&many.collect::<Vec<_>>()) == alone);
}

#[test]
fn styrka_och_tysta_kanaler() {
    let file = encode(&source(48_000, "stereo", 0.5), "-c:a libopus -b:a 96k -f matroska");
    let (track, packets) = demux(&file, 4000);
    let play = |private: &[u8]| {
        let mut decoder = Decoder::new(private).unwrap();
        packets.iter().flat_map(|p| decoder.decode(&p.data).1).collect::<Vec<f32>>()
    };
    let plain = play(&track.private);
    let mut louder = track.private.clone();
    louder[16..18].copy_from_slice(&(6 * 256i16).to_le_bytes());
    assert!(play(&louder).iter().zip(&plain).all(|(a, b)| (a - b * 1.995_262_3).abs() < 1e-5));
    // Four channels: right, silent, left, left.
    let mut mapped = track.private[..18].to_vec();
    mapped[9] = 4;
    mapped.extend([255, 1, 1, 1, 255, 0, 0]);
    let four = play(&mapped);
    for (four, two) in four.chunks(4).zip(plain.chunks(2)) {
        assert_eq!(four, [two[1], 0.0, two[0], two[0]]);
    }
    for wrong in [&[255, 1, 2, 0, 0, 0, 0][..], &[255, 1, 1, 0, 1, 2, 0], &[255, 0, 0, 0, 0, 0, 0], &[255, 1, 1, 0], &[3, 1, 1, 0, 0, 0, 0]] {
        let private = [&mapped[..18], wrong].concat();
        assert!(Decoder::new(&private).is_err(), "{wrong:?}");
    }
}

/// A lost packet must not be heard as a gap, and the error must fade away.
#[test]
fn forlust_doljs() {
    for (layout, args, highest) in [
        ("stereo", "-b:a 96k -application lowdelay", 3000), ("mono", "-b:a 16k -cutoff 8000 -application voip", 3000),
        ("stereo", "-b:a 40k -application voip", 3000),
    ] {
        let file = encode(&voice(layout, highest), &format!("-c:a libopus {args} -f matroska"));
        let (track, packets) = demux(&file, 4000);
        let play = |lost: &[usize]| {
            let mut decoder = Decoder::new(&track.private).unwrap();
            let decode = |(i, p): (usize, &dopeplayer::demux::Packet)| {
                decoder.decode(if lost.contains(&i) { &[] } else { &p.data }).1
            };
            packets.iter().enumerate().map(decode).collect::<Vec<_>>()
        };
        let whole = play(&[]);
        let holes = play(&[50, 80, 81]);
        let energy = |x: &[f32]| x.iter().map(|v| v * v).sum::<f32>();
        for (i, (whole, holes)) in whole.iter().zip(&holes).enumerate() {
            assert_eq!(whole.len(), holes.len());
            let clarity = clarity(holes, whole);
            match i {
                0..50 => assert!(whole == holes),
                50 | 80 => {
                    let ratio = energy(holes) / energy(whole);
                    println!("{args} paket {i}: {clarity:.1} dB, styrka {ratio:.2}");
                    assert!((0.1..3.0).contains(&ratio), "{args} {i}: {ratio}");
                }
                64..80 | 100.. => assert!(clarity > 15.0, "{args} {i}: {clarity:.1}"),
                _ => {}
            }
        }
        // A very long loss must become silent.
        let quiet = play(&(60..packets.len()).collect::<Vec<_>>());
        assert!(energy(quiet.last().unwrap()) < 1e-6);
    }
}

#[test]
fn start_mitt_i() {
    let file = encode(&source(48_000, "stereo", 2.0), "-af volume=0.5 -c:a libopus -b:a 128k -f matroska");
    let (track, packets) = demux(&file, 4000);
    let whole = play_packets(&track, &packets).pcm;
    let late = play_packets(&track, &packets[40..]).pcm;
    let whole = &whole[whole.len() - late.len()..];
    // The energy in a frame builds on the previous one, so it takes a few frames.
    let from = 20 * 960 * 2;
    assert!(worst(&late[from..], &whole[from..]) < 1e-3, "{}", worst(&late[from..], &whole[from..]));
}

#[test]
fn skadade_paket() {
    std::thread::scope(|scope| {
        for (layout, args) in [
            ("stereo", "-b:a 96k"), ("mono", "-b:a 14k -application voip"), ("stereo", "-b:a 40k -application voip"),
            ("5.1", "-b:a 200k -frame_duration 5 -application lowdelay"),
        ] {
            for container in ["matroska", "mpegts"] {
                scope.spawn(move || {
                    let file = encode(&source(48_000, layout, 1.0), &format!("-c:a libopus {args} -f {container}"));
                    let (track, packets) = demux(&file, 4000);
                    damage(&track, &packets, 40, 5760 * 20);
                });
            }
        }
    });
}
