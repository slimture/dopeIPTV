//! MP3, and what in layers 1 and 2 FFmpeg's encoder cannot write: then valid
//! frames are generated at random, and FFmpeg's decoder is the reference anyway.
use crate::common::{Temp, ffmpeg};
use crate::tools::*;
use dopeplayer::audio::mp2::{Decoder, Format};

struct Mpeg {
    formats: Vec<Format>,
    pcm: Vec<f32>,
    decoder: Decoder,
}

fn decode(data: &[u8], chunk: usize) -> Mpeg {
    let (mut decoder, mut formats, mut pcm) = (Decoder::new(), Vec::new(), Vec::new());
    for (n, part) in data.chunks(chunk).enumerate() {
        decoder.push(part);
        let end = (n + 1) * chunk >= data.len();
        while let Some((format, samples)) = decoder.next_frame(end) {
            formats.push(format);
            pcm.extend(samples);
        }
    }
    Mpeg { formats, pcm, decoder }
}

fn reference(data: &[u8], layer: u32) -> Vec<f32> {
    let args = ["-flags2", "skip_manual", "-f", "mp3", "-c:a", &format!("mp{layer}float"), "-i", "pipe:0", "-f", "f32le"];
    floats(&ffmpeg(&args, data))
}

#[test]
fn mp3_som_ffmpeg() {
    std::thread::scope(|scope| {
        for (rate, layout, args) in [
            (48_000, "stereo", "-b:a 320k"), (48_000, "stereo", "-b:a 128k"), (48_000, "mono", "-b:a 64k"),
            (44_100, "stereo", "-b:a 192k"), (44_100, "stereo", "-q:a 2"), (44_100, "stereo", "-q:a 9"),
            (44_100, "stereo", "-b:a 128k -joint_stereo 0"), (32_000, "stereo", "-b:a 96k"), (32_000, "mono", "-b:a 32k"),
            (24_000, "stereo", "-b:a 160k"), (24_000, "mono", "-b:a 32k"), (22_050, "stereo", "-b:a 64k"),
            (16_000, "stereo", "-b:a 48k"), (12_000, "stereo", "-b:a 32k"), (11_025, "mono", "-b:a 16k"),
            (8000, "stereo", "-b:a 24k"), (8000, "mono", "-b:a 8k"),
        ] {
            scope.spawn(move || {
                let data = encode(&source(rate, layout, 2.0), &format!("-c:a libmp3lame {args} -write_xing 0 -id3v2_version 0 -f mp3"));
                let theirs = reference(&data, 3);
                let ours = decode(&data, 1000);
                let channels = if layout == "mono" { 1 } else { 2 };
                assert!(ours.formats.iter().all(|&f| f == Format { rate, channels }));
                assert_eq!((ours.decoder.skipped, ours.decoder.damaged), (0, 0), "{rate} {layout} {args}");
                assert_eq!(ours.pcm.len(), theirs.len(), "{rate} {layout} {args}");
                let off = worst(&ours.pcm, &theirs);
                println!("MP3 {rate} {layout} {args}: störst skillnad {off:e}");
                // Half a step in 16-bit sound.
                assert!(off < 1.0 / 65536.0, "{rate} {layout} {args}: {off}");
                assert!(theirs.iter().any(|v| v.abs() > 0.2));
            });
        }
    });
}

/// Random but valid frames: all tables, block types, mixed blocks,
/// scale factors, mid and side, and a channel with a position.
fn random_mp3(seed: u32, half: bool, rate: u8, mode: u8) -> Vec<u8> {
    let mut random = Random(seed);
    let channels = if mode == 3 { 1 } else { 2 };
    let hz = [44_100, 48_000, 32_000][usize::from(rate)] >> u32::from(half);
    let (kbps, side, parts) =
        if half { (160, if channels == 1 { 9 } else { 17 }, 1) } else { (320, if channels == 1 { 17 } else { 32 }, 2) };
    let size = (if half { 72_000 } else { 144_000 }) * kbps / hz;
    let main = size - 4 - side;
    let mut kept = 0;
    let (mut last, mut mixed) = ([0u64; 2], [0u64; 2]);
    let mut data = Vec::new();
    for _ in 0..60 {
        let mut w = Writer::default();
        w.put(0x7ff, 11);
        w.put(if half { 2 } else { 3 }, 2);
        w.put(0b011, 3);
        w.put(14, 4);
        w.put(rate.into(), 2);
        w.put(0, 2);
        w.put(mode.into(), 2);
        w.put(if mode == 1 { random.next() as u64 } else { 0 }, 2);
        w.put(0, 4);
        let back = if half && mode == 1 { 0 } else { random.next() % (kept + 1) };
        w.put(back as u64, if half { 8 } else { 9 });
        w.put(0, if half { channels } else if channels == 1 { 5 } else { 3 });
        // Long and short blocks may follow each other only in a certain order.
        let kinds: Vec<u64> = (0..2 * parts)
            .map(|n| {
                let last = &mut last[n % 2];
                *last = [[0, 1], [2, 2], [2, 3], [0, 1]][*last as usize][random.next() % 2];
                *last
            })
            .collect();
        if !half {
            for ch in 0..channels {
                // Only between long blocks can scale factors apply again.
                let long = kinds[ch] != 2 && kinds[2 + ch] != 2;
                w.put(if long { random.next() as u64 & 15 } else { 0 }, 4);
            }
        }
        let most = ((main + back) * 8 / (parts * channels)).min(4095);
        let mut used = 0;
        let mut fix = None;
        for part in 0..parts {
            for ch in 0..channels {
                let kind = kinds[2 * part + ch];
                // The right channel ends earlier, so that the rest is a position.
                let most = if ch == 1 && mode == 1 { 600 + random.next() % 500 } else { most };
                let bits = most - random.next() % 400;
                fix = (half && mode == 1 && ch == 1).then_some((used, 0));
                used += bits;
                w.put(bits as u64, 12);
                w.put((random.next() % ((most - 550) / 47 + 1)) as u64, 9);
                w.put(110 + random.next() as u64 % 20, 8);
                let places = half && mode == 1 && ch == 1;
                let compress = random.next() % if places { 360 } else { 512 };
                fix = fix.map(|f| (f.0, compress));
                w.put(compress as u64, if half { 9 } else { 4 });
                let mut table = || [0, 4, 14].iter().fold(random.next() as u64 % 32, |t, &no| if t == no { 7 } else { t });
                if matches!(kind, 1..=3) {
                    w.put(1 << 2 | kind, 3);
                    let tables = [table(), table()];
                    if kind == 1 {
                        mixed[ch] = random.next() as u64 & 1;
                    }
                    w.put(mixed[ch], 1);
                    tables.iter().for_each(|&t| w.put(t, 5));
                    w.put(random.next() as u64 & 0x1ff, 9);
                } else {
                    w.put(0, 1);
                    let tables = [table(), table(), table()];
                    tables.iter().for_each(|&t| w.put(t, 5));
                    w.put(random.next() as u64 & 0x7f, 7);
                }
                w.put(random.next() as u64, if half { 2 } else { 3 });
            }
        }
        assert_eq!(w.bits, 8 * (4 + side));
        w.data.resize_with(size, || (random.next() >> 5) as u8);
        if let Some((from, compress)) = fix {
            // Only ones means no position, and there FFmpeg does not do as the standard.
            let c = compress / 2;
            let mut at = from;
            let counts = [[7, 7, 7], [12, 12, 12], [6, 15, 12]]
                [if kinds[1] != 2 { 0 } else { 1 + mixed[1] as usize }];
            for (size, count) in [c / 36, c % 36 / 6, c % 6].into_iter().zip(counts) {
                for _ in 0..count {
                    if size > 0 {
                        w.data[4 + side + at / 8] &= !(0x80 >> (at % 8));
                    }
                    at += size;
                }
            }
        }
        kept = (back + main - used.div_ceil(8)).min(if half { 255 } else { 511 });
        data.extend(w.data);
    }
    data
}

#[test]
fn slumpade_mp3_ramar_som_ffmpeg() {
    let mut largest = 0f32;
    for half in [false, true] {
        for rate in 0..3 {
            for mode in [0, 1, 1, 3] {
                let data = random_mp3(1 + rate as u32 * 7 + mode as u32 * 31, half, rate, mode);
                let theirs = reference(&data, 3);
                let ours = decode(&data, data.len());
                assert_eq!((ours.decoder.skipped, ours.decoder.damaged), (0, 0));
                assert_eq!(ours.pcm.len(), theirs.len());
                let peak = theirs.iter().fold(0f32, |m, v| m.max(v.abs()));
                let off = worst(&ours.pcm, &theirs) / peak;
                largest = largest.max(off);
                assert!(peak > 1e-4 && off < 1e-5, "MPEG-2 {half}, takt {rate}, läge {mode}: {off} av {peak}");
            }
        }
    }
    println!("Slumpade MP3-ramar: störst skillnad {largest:e} av toppnivån");
}

/// Random frames in layer 2 with channels that share values, which FFmpeg's encoder never writes.
fn random_mp2(seed: u32, mode: u64) -> Vec<u8> {
    let mut random = Random(seed);
    let mut data = Vec::new();
    for _ in 0..40 {
        let extension = random.next() % 4;
        let bound = if mode == 1 { 4 * (extension + 1) } else { 32 };
        let mut w = Writer::default();
        w.put(0xfffd, 16);
        w.put(0xe, 4);
        w.put(0, 4);
        w.put(mode, 2);
        w.put(extension as u64, 2);
        w.put(0, 4);
        // Number of steps for the smallest choices, at the sample rate 44.1 kHz.
        let choices = |band: usize| -> (&[u64], usize) {
            match band {
                0..=2 => (&[0, 3, 7, 15, 31, 63, 127, 255, 511], 4),
                3..=10 => (&[0, 3, 5, 7, 9, 15, 31, 63, 127], 4),
                11..=22 => (&[0, 3, 5, 7, 9], 3),
                _ => (&[0, 3, 5], 2),
            }
        };
        let channels = if mode == 3 { 1 } else { 2 };
        let own = |band: usize| if band < bound { channels } else { 1 };
        let mut steps = [[0u64; 2]; 30];
        for (band, steps) in steps.iter_mut().enumerate() {
            for ch in 0..own(band) {
                let (table, size) = choices(band);
                let choice = random.next() % table.len();
                w.put(choice as u64, size);
                steps[ch] = table[choice];
            }
            if own(band) < channels {
                steps[1] = steps[0];
            }
        }
        let mut sharing = Vec::new();
        for &used in steps.iter().flat_map(|s| &s[..channels]).filter(|&&s| s > 0) {
            sharing.push(random.next() as u64 % 4);
            w.put(*sharing.last().unwrap(), 2);
            assert!(used > 0);
        }
        for sharing in sharing {
            for _ in 0..[3, 2, 1, 2][sharing as usize] {
                w.put(6 + random.next() as u64 % 50, 6);
            }
        }
        for _ in 0..12 {
            for (band, steps) in steps.iter().enumerate() {
                for &steps in steps[..own(band)].iter().filter(|&&s| s > 0) {
                    match steps {
                        3 | 5 | 9 => w.put(random.next() as u64 % steps.pow(3), if steps == 3 { 5 } else if steps == 5 { 7 } else { 10 }),
                        _ => (0..3).for_each(|_| w.put(random.next() as u64 % steps, steps.count_ones() as usize)),
                    }
                }
            }
        }
        assert!(w.data.len() <= 1253);
        w.data.resize(1253, 0);
        data.extend(w.data);
    }
    data
}

fn random_mp1(seed: u32, mode: u64) -> Vec<u8> {
    let mut random = Random(seed);
    let mut data = Vec::new();
    for _ in 0..100 {
        let extension = random.next() % 4;
        let bound = if mode == 1 { 4 * (extension + 1) } else { 32 };
        let channels = if mode == 3 { 1 } else { 2 };
        let own = |band: usize| if band < bound { channels } else { 1 };
        let mut w = Writer::default();
        w.put(0xffff, 16);
        w.put(0xe4, 8);
        w.put(mode, 2);
        w.put(extension as u64, 2);
        w.put(0, 4);
        let mut sizes = [[0; 2]; 32];
        for (band, sizes) in sizes.iter_mut().enumerate() {
            for size in &mut sizes[..own(band)] {
                *size = random.next() % if mode == 3 { 11 } else { 4 };
                w.put(*size as u64, 4);
            }
            if own(band) < channels {
                sizes[1] = sizes[0];
            }
        }
        for _ in sizes.iter().flat_map(|s| &s[..channels]).filter(|&&s| s > 0) {
            w.put(6 + random.next() as u64 % 50, 6);
        }
        for _ in 0..12 {
            for (band, sizes) in sizes.iter().enumerate() {
                for &size in sizes[..own(band)].iter().filter(|&&s| s > 0) {
                    w.put(random.next() as u64 % ((2 << size) - 1), size + 1);
                }
            }
        }
        assert!(w.data.len() <= 448);
        w.data.resize(448, 0);
        data.extend(w.data);
    }
    data
}

#[test]
fn slumpade_ramar_i_lager_1_och_2_som_ffmpeg() {
    for mode in [0, 1, 3] {
        for (layer, data) in [(1, random_mp1(5, mode)), (2, random_mp2(5, mode))] {
            let theirs = reference(&data, layer);
            let ours = decode(&data, data.len());
            assert_eq!(ours.decoder.skipped, 0);
            assert_eq!(ours.pcm.len(), theirs.len());
            let peak = theirs.iter().fold(0f32, |m, v| m.max(v.abs()));
            let off = worst(&ours.pcm, &theirs) / peak;
            println!("Lager {layer}, läge {mode}: störst skillnad {off:e} av toppnivån {peak}");
            assert!(peak > 0.01 && off < 3e-5, "{layer} {mode}: {off}");
        }
    }
}

fn song() -> Vec<u8> {
    encode(&source(44_100, "stereo", 3.0), "-c:a libmp3lame -b:a 128k -write_xing 0 -id3v2_version 0 -f mp3")
}

#[test]
fn storleken_pa_bitarna_spelar_ingen_roll() {
    let data = song();
    let whole = decode(&data, data.len());
    for chunk in [1, 2, 417, 418, 5000] {
        assert_eq!(decode(&data, chunk).pcm, whole.pcm, "{chunk}");
    }
}

#[test]
fn borjar_mitt_i_och_fortsatter_efter_ett_hal() {
    let data = song();
    let whole = decode(&data, data.len());
    let late = decode(&data[data.len() / 2 + 100..], 1000);
    let cut = decode(&[&data[..data.len() / 2], &data[data.len() / 2 + 700..]].concat(), 1000);
    for played in [late, cut] {
        assert!(played.decoder.damaged <= 3, "{}", played.decoder.damaged);
        // As soon as the bits from earlier frames are there the sound is exactly the same.
        let tail = whole.pcm.len() / 2 - 6 * 1152 * 2;
        assert_eq!(played.pcm[played.pcm.len() - tail..], whole.pcm[whole.pcm.len() - tail..]);
    }
}

#[test]
fn kodarens_anteckning_ar_inget_ljud() {
    let sound = source(44_100, "stereo", 1.0);
    let plain = encode(&sound, "-c:a libmp3lame -b:a 128k -write_xing 0 -id3v2_version 0 -f mp3");
    let file = Temp::new("anteckning.mp3");
    encode(&sound, &format!("-c:a libmp3lame -b:a 128k -id3v2_version 0 -y {} -f null", file.0));
    let ours = decode(&file.read(), 1000);
    // One second, and the rest is silence around it.
    let padding = ours.decoder.padding().unwrap();
    assert_eq!((padding.start, ours.pcm.len() / 2 - padding.start - padding.end), (576, 44_100));
    assert_eq!(ours.pcm, decode(&plain, 1000).pcm);
}

#[test]
fn spelas_ur_matroska_och_ts() {
    for (name, args) in [("ts", "-f mpegts"), ("mkv", "-f matroska")] {
        for (rate, kbps) in [(48_000, 192), (24_000, 64)] {
            let file = encode(&source(rate, "stereo", 1.0), &format!("-c:a libmp3lame -b:a {kbps}k {args}"));
            let played = play(&file, 1316);
            let raw = ffmpeg(&["-flags2", "skip_manual", "-c:a", "mp3float", "-i", "pipe:0", "-f", "f32le"], &file);
            assert_eq!(played.format, Some(Format { rate, channels: 2 }));
            assert!(played.errors.is_empty());
            let theirs = floats(&raw);
            assert_eq!(played.pcm.len(), theirs.len(), "{name} {rate}");
            assert!(worst(&played.pcm, &theirs) < 1.0 / 65536.0);
        }
    }
}

#[test]
fn trasig_data_kraschar_inte() {
    for half in [false, true] {
        for mode in [1, 3] {
            let data = random_mp3(3, half, 0, mode);
            let mut random = Random(9);
            for _ in 0..40 {
                let mut broken = data.clone();
                for _ in 0..300 {
                    let at = random.next() % broken.len();
                    broken[at] = random.next() as u8;
                }
                broken.truncate(random.next() % broken.len());
                let played = decode(&broken, 1 + random.next() % 5000);
                assert!(played.pcm.len() <= (broken.len() / 24 + 1) * 1152 * 2);
                assert!(played.pcm.iter().all(|v| v.is_finite()));
            }
        }
    }
}
