//! Compares our AAC audio with FFmpeg's, which is only used as the reference.
use dopeplayer::audio::aac::{Decoder, Format, Framing, Speaker, Unsupported, tables};
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};
use std::thread;

mod common;
#[path = "common/tid.rs"]
mod tid;
use common::ffmpeg;
#[allow(dead_code)]
#[path = "common/aac.rs"]
mod made;
use made::*;

/// Half a step in 16-bit audio.
const TINY: f32 = 1.0 / 65536.0;

/// Sweeps, tones, noise and bangs, different in each channel.
fn sound(rate: u32, channels: usize, seconds: u32) -> String {
    let parts: Vec<String> = (0..channels)
        .map(|c| {
            let c1 = c + 1;
            format!(
                "0.25*sin(2*PI*({}*t+{}*t*t))+0.1*sin(2*PI*{}*t)+0.1*(random({c})-0.5)*gt(mod(t\\,1)\\,0.5)\
                 +0.5*(random({c1})-0.5)*lt(mod(t+0.07*{c}\\,0.4)\\,0.004)",
                60 * c1, rate as usize / (8 * seconds as usize) / c1, 440 * c1,
            )
        })
        .collect();
    format!("aevalsrc={}:s={rate}:d={seconds}", parts.join("|"))
}

fn encode(rate: u32, layout: &str, channels: usize, kbps: u32, options: &[&str], format: &[&str]) -> Vec<u8> {
    let sound = format!("{}:c={layout}", sound(rate, channels, 2));
    let bitrate = format!("{kbps}k");
    let mut args = vec!["-f", "lavfi", "-i", &sound, "-c:a", "aac", "-b:a", &bitrate];
    args.extend(options);
    args.extend(format);
    ffmpeg(&args, &[])
}

/// Random frames that use everything in LC.
fn made_up(rate: usize, channels: usize, count: usize, allow: Allow, seed: u32) -> Vec<Writer> {
    let mut random = Random(seed);
    let (mut left, mut right) = (Source::default(), Source::default());
    (0..count)
        .map(|_| {
            let mut frame = Writer::default();
            frame.put(channels - 1, 3);
            frame.put(0, 4);
            frame.add(&match channels {
                1 => left.single(&mut random, rate, allow),
                _ => left.pair(&mut right, &mut random, rate, allow),
            });
            frame
        })
        .collect()
}

fn wrap(rate: usize, channels: usize, frames: &[Writer]) -> Vec<u8> {
    frames.iter().flat_map(|f| adts(rate, channels, false, std::slice::from_ref(f))).collect()
}

#[test]
fn samma_ljud_som_ffmpeg() {
    let cases: &[(u32, &str, usize, u32, &str)] = &[
        (96_000, "stereo", 2, 256, "nmr"),
        (88_200, "mono", 1, 128, "fast"),
        (64_000, "stereo", 2, 128, "twoloop"),
        (48_000, "stereo", 2, 32, "nmr"),
        (48_000, "stereo", 2, 96, "nmr"),
        (48_000, "stereo", 2, 192, "twoloop"),
        (48_000, "stereo", 2, 320, "nmr"),
        (48_000, "mono", 1, 64, "nmr"),
        (48_000, "2.1", 3, 192, "nmr"),
        (48_000, "3.0", 3, 192, "nmr"),
        (48_000, "4.0", 4, 256, "twoloop"),
        (48_000, "quad", 4, 256, "nmr"),
        (48_000, "5.0", 5, 256, "nmr"),
        (48_000, "5.1", 6, 384, "nmr"),
        (48_000, "6.1", 7, 384, "nmr"),
        (44_100, "stereo", 2, 128, "nmr"),
        (44_100, "5.1", 6, 256, "fast"),
        (32_000, "stereo", 2, 96, "nmr"),
        (24_000, "stereo", 2, 64, "twoloop"),
        (22_050, "mono", 1, 32, "nmr"),
        (16_000, "stereo", 2, 48, "nmr"),
        (12_000, "mono", 1, 24, "nmr"),
        (11_025, "stereo", 2, 32, "nmr"),
        (8_000, "mono", 1, 16, "nmr"),
    ];
    thread::scope(|s| {
        for &(rate, layout, channels, kbps, coder) in cases {
            s.spawn(move || {
                let options = ["-aac_pns", "0", "-aac_coder", coder];
                let stream = encode(rate, layout, channels, kbps, &options, &["-f", "adts"]);
                let ours = play(&stream, Framing::Adts, 1316);
                let theirs = reference(&stream, "aac");
                let name = format!("{rate} Hz, {layout}, {kbps} kbit/s, {coder}");
                assert_eq!(ours.format, Some(Format { rate, channels }), "{name}");
                assert_eq!(ours.pcm.len(), theirs.len(), "{name}");
                assert_eq!((ours.decoder.skipped, ours.decoder.damaged), (0, 0), "{name}");
                let worst = worst(&ours.pcm, &theirs);
                println!("{name}: störst skillnad {worst:e}");
                assert!(theirs.iter().any(|v| v.abs() > 0.2), "{name}");
                assert!(worst < TINY, "{name}: {worst}");
            });
        }
    });
}

#[test]
fn slumpade_ramar_blir_som_i_ffmpeg() {
    // All windows, codebooks, codewords and tools, at all sample rates.
    thread::scope(|s| {
        for rate in 0..tables::RATES.len() {
            for channels in [1, 2] {
                s.spawn(move || {
                    let stream = wrap(rate, channels, &made_up(rate, channels, 500, ALL, 7 + rate as u32));
                    let ours = play(&stream, Framing::Adts, 1316);
                    let theirs = reference(&stream, "aac");
                    assert_eq!(ours.pcm.len(), theirs.len());
                    assert_eq!((ours.decoder.skipped, ours.decoder.damaged), (0, 0));
                    let worst = worst_relative(&ours.pcm, &theirs, channels);
                    println!("{} Hz, {channels} kanaler: störst skillnad {worst:e} av toppen", tables::RATES[rate]);
                    assert!(worst < 5e-5, "{rate} {channels}: {worst}");
                });
            }
        }
    });
}

#[test]
fn brus_har_samma_styrka_som_i_ffmpeg() {
    let stream = encode(48_000, "stereo", 2, 64, &["-aac_coder", "twoloop"], &["-f", "adts"]);
    let quiet = Allow { noise: true, tns: false, bands: 99, plain: false };
    let made_up = wrap(3, 1, &made_up(3, 1, 400, quiet, 3));
    for (stream, channels) in [(stream, 2), (made_up, 1)] {
        let ours = play(&stream, Framing::Adts, 1316);
        let theirs = reference(&stream, "aac");
        assert_eq!(ours.pcm.len(), theirs.len());
        // The noise differs, otherwise this tests nothing.
        assert!(worst(&ours.pcm, &theirs) > 1e-3);
        for channel in 0..channels {
            let ratio = energy(&ours.pcm, channel, channels) / energy(&theirs, channel, channels);
            println!("Kanal {channel}: {ratio} av FFmpegs energi");
            assert!((ratio - 1.0).abs() < 0.02, "{ratio}");
        }
    }
}

#[test]
fn bara_brus_har_ratt_styrka() {
    // Nothing but noise in a single band.
    let stream: Vec<u8> = (0..400)
        .flat_map(|_| {
            let mut frame = Writer::default();
            frame.put(0, 7);
            frame.put(200, 8);
            frame.put(0, 4);
            frame.put(40, 6);
            frame.put(0, 1);
            frame.put(0, 4);
            frame.put(31, 5);
            frame.put(39 - 31, 5);
            frame.put(13, 4);
            frame.put(1, 5);
            frame.put(256 + 2, 9);
            frame.put(0, 3);
            adts(3, 1, false, &[frame])
        })
        .collect();
    let ours = play(&stream, Framing::Adts, 1316);
    let theirs = reference(&stream, "aac");
    assert_eq!((ours.pcm.len(), ours.decoder.damaged), (theirs.len(), 0));
    let ratio = energy(&ours.pcm, 0, 1) / energy(&theirs, 0, 1);
    println!("{ratio} av FFmpegs energi");
    assert!((ratio - 1.0).abs() < 0.02, "{ratio}");
}

/// Through the TS reader, as in the player.
fn play_ts(ts: &[u8], chunk: usize) -> Played {
    let mut demuxer = TsDemuxer::new();
    let (mut decoder, mut format, mut pcm) = (None, None, Vec::new());
    let mut take = |demuxer: &mut TsDemuxer, end: bool| {
        while let Some(packet) = demuxer.next_packet() {
            let decoder = decoder.get_or_insert_with(|| {
                Decoder::new(match demuxer.tracks()[0].codec {
                    Codec::Aac => Framing::Adts,
                    Codec::AacLatm => Framing::Latm,
                    other => panic!("{other:?}"),
                })
            });
            if packet.discontinuity {
                decoder.reset();
            }
            decoder.push(&packet.data);
            while let Some((f, samples)) = decoder.next_frame(false) {
                format = Some(f);
                pcm.extend(samples);
            }
        }
        while end && let Some((_, samples)) = decoder.as_mut().unwrap().next_frame(true) {
            pcm.extend(samples);
        }
    };
    for part in ts.chunks(chunk) {
        demuxer.push(part);
        take(&mut demuxer, false);
    }
    demuxer.finish();
    take(&mut demuxer, true);
    Played { format, pcm, decoder: decoder.unwrap() }
}

fn stereo(format: &[&str]) -> Vec<u8> {
    encode(48_000, "stereo", 2, 128, &["-aac_pns", "0"], format)
}

const LATM: [&str; 4] = ["-f", "mpegts", "-mpegts_flags", "latm"];

#[test]
fn samma_ljud_i_alla_inslagningar() {
    let adts = stereo(&["-f", "adts"]);
    let whole = play(&adts, Framing::Adts, 1000).pcm;
    assert!(worst(&whole, &reference(&adts, "aac")) < TINY);
    let ts = play_ts(&stereo(&["-f", "mpegts"]), 1316);
    assert_eq!((ts.pcm == whole, ts.decoder.skipped, ts.decoder.damaged), (true, 0, 0));
    let latm = play_ts(&stereo(&LATM), 1316);
    assert_eq!((latm.pcm == whole, latm.decoder.skipped, latm.decoder.damaged), (true, 0, 0));
    // As in MKV: 48 kHz, two channels, LC.
    let mut raw = Decoder::raw(&[0x11, 0x90]).unwrap();
    let mut pcm = Vec::new();
    for frame in frames(&adts) {
        raw.push(frame);
        pcm.extend(raw.next_frame(false).unwrap().1);
    }
    assert!(pcm == whole);
}

#[test]
fn hogtalarna_star_i_samma_ordning_som_i_ffmpeg() {
    use Speaker::*;
    let front = [FrontLeft, FrontRight, FrontCenter];
    let surround = [&front[..], &[Lfe, BackLeft, BackRight]].concat();
    let cases = [
        ("mono", vec![FrontCenter]),
        ("stereo", front[..2].to_vec()),
        ("3.0", front.to_vec()),
        ("4.0", [&front[..], &[BackCenter]].concat()),
        ("quad", [&front[..2], &[BackLeft, BackRight]].concat()),
        ("5.0", [&front[..], &[BackLeft, BackRight]].concat()),
        ("5.1", surround.clone()),
        ("6.1", [&surround[..], &[BackCenter]].concat()),
        ("7.1(wide)", [&surround[..], &[FrontLeftOfCenter, FrontRightOfCenter]].concat()),
        ("7.1", [&surround[..], &[SideLeft, SideRight]].concat()),
    ];
    thread::scope(|s| {
        for (name, speakers) in &cases {
            s.spawn(move || {
                let stream = encode(48_000, name, speakers.len(), 448, &["-aac_pns", "0"], &["-f", "latm"]);
                let ours = play(&stream, Framing::Latm, 1000);
                let theirs = reference(&stream, "loas");
                assert_eq!(ours.decoder.speakers(), *speakers, "{name}");
                assert_eq!(ours.pcm.len(), theirs.len(), "{name}");
                assert!(worst(&ours.pcm, &theirs) < TINY, "{name}");
            });
        }
    });
    // Layout 7 in ADTS is read as ordinary 7.1, as FFmpeg does.
    let options = ["-aac_pns", "0", "-aac_allow_71wide", "1"];
    let stream = encode(48_000, "7.1(wide)", 8, 448, &options, &["-f", "adts"]);
    let ours = play(&stream, Framing::Adts, 1000);
    assert_eq!(ours.decoder.speakers(), cases[9].1);
    assert!(worst(&ours.pcm, &reference(&stream, "aac")) < TINY);
}

#[test]
fn flera_block_och_kontrollsumma_andrar_inget() {
    let frames = made_up(3, 2, 120, ALL, 11);
    let whole = play(&wrap(3, 2, &frames), Framing::Adts, 1000).pcm;
    for (crc, blocks) in [(true, 1), (false, 2), (true, 3), (true, 4)] {
        let short: Vec<&[Writer]> = frames.chunks(blocks).collect();
        // ADTS holds 8191 bytes, so the longest ones have to go alone.
        let mut stream = Vec::new();
        for part in short {
            if part.iter().map(Writer::len).sum::<usize>() / 8 < 8000 {
                stream.extend(adts(3, 2, crc, part));
            } else {
                part.iter().for_each(|f| stream.extend(adts(3, 2, crc, std::slice::from_ref(f))));
            }
        }
        let played = play(&stream, Framing::Adts, 1000);
        assert_eq!((played.decoder.skipped, played.decoder.damaged), (0, 0));
        assert!(played.pcm == whole, "{crc} {blocks}");
    }
}

/// FFmpeg does not add coupled elements, so here there is no reference from outside.
/// But the sum is linear: it must be the audio without coupling plus the coupled audio.
#[test]
fn kopplade_element_laggs_till() {
    for plain in [false, true] {
        let mut random = Random(5);
        let (mut left, mut right, mut third) = (Source::default(), Source::default(), Source::default());
        let allow = Allow { tns: false, plain, ..ALL };
        let wrap = |pair: &Writer, coupling: Option<&Writer>| {
            let mut frame = Writer::default();
            frame.put(5, 3);
            frame.put(0, 4);
            frame.add(&layout(3, [&[(true, 2)], &[], &[]], &[], &[7]));
            frame.align();
            frame.put(0, 8);
            for (id, tag, part) in [(2, 7, coupling), (1, 2, Some(pair))] {
                if let Some(part) = part {
                    frame.put(id, 3);
                    frame.put(tag, 4);
                    frame.add(part);
                }
            }
            adts(3, 0, false, &[frame])
        };
        // The level in the right channel differs between the frames and the audio overlaps:
        // a new stream for each test, and only its first frame is compared.
        for _ in 0..200 {
            let pair = left.pair(&mut right, &mut random, 3, allow);
            let coupled = third.coupling(&mut random, 3, allow, 2);
            let mut single = Writer::default();
            single.put(0, 7);
            single.add(&coupled.alone);
            let sum = play(&wrap(&pair, Some(&coupled.element)), Framing::Adts, 9999);
            let base = play(&wrap(&pair, None), Framing::Adts, 9999).pcm;
            let extra = play(&adts(3, 1, false, &[single]), Framing::Adts, 9999).pcm;
            assert_eq!((sum.pcm.len(), sum.decoder.damaged), (2048, 0));
            let expected: Vec<f32> = (0..2048).map(|i| base[i] + coupled.gains[i % 2] * extra[i / 2]).collect();
            let error = worst_relative(&sum.pcm, &expected, 2);
            assert!(error < 1e-5, "{plain}: {error}");
        }
    }
}

#[test]
fn det_vi_inte_kan_blir_ett_fel_och_inget_ljud() {
    // Main, SSR, LTP, xHE-AAC and 960 values per frame.
    let kinds = [
        (&[0x09, 0x90][..], Unsupported::ObjectType(1)),
        (&[0x19, 0x90], Unsupported::ObjectType(3)),
        (&[0x21, 0x90], Unsupported::ObjectType(4)),
        (&[0xf9, 0x46, 0x40], Unsupported::ObjectType(42)),
        (&[0x11, 0x94], Unsupported::FrameLength),
        (&[0x11, 0xe8], Unsupported::Channels),
        (&[], Unsupported::Config),
    ];
    for (config, expected) in kinds {
        assert_eq!(Decoder::raw(config).err(), Some(expected), "{config:x?}");
    }
    let mut stream = stereo(&["-f", "adts"]);
    let mut at = 0;
    while at < stream.len() {
        stream[at + 2] &= 0x3f; // Says that it is of type Main.
        at += usize::from(stream[at + 3] & 3) << 11 | usize::from(stream[at + 4]) << 3 | usize::from(stream[at + 5] >> 5);
    }
    let played = play(&stream, Framing::Adts, 1000);
    assert_eq!((played.pcm.len(), played.decoder.unsupported()), (0, Some(Unsupported::ObjectType(1))));
}

#[test]
fn storleken_pa_bitarna_spelar_ingen_roll() {
    for (stream, framing) in [(stereo(&["-f", "adts"]), Framing::Adts), (stereo(&["-f", "latm"]), Framing::Latm)] {
        let whole = play(&stream, framing, stream.len());
        assert!(whole.pcm.len() > 100_000);
        for chunk in [1, 6, 7, 1000, 4096] {
            assert!(play(&stream, framing, chunk).pcm == whole.pcm, "{framing:?} {chunk}");
        }
    }
}

#[test]
fn hittar_takten_i_skrap() {
    for (stream, framing) in [(stereo(&["-f", "adts"]), Framing::Adts), (stereo(&["-f", "latm"]), Framing::Latm)] {
        // The junk contains the start of both kinds of headers.
        let mut dirty = [0xff, 0xf1, 0x4c, 0x80, 0x20, 0x1f, 0xfc, 0x56, 0xe0, 0x11, 1, 2, 3].repeat(9);
        dirty.extend(&stream);
        let played = play(&dirty, framing, 1000);
        assert_eq!(played.decoder.skipped, 117);
        assert!(played.pcm == play(&stream, framing, 1000).pcm);
    }
}

#[test]
fn fortsatter_efter_ett_hal() {
    for flags in [&["-f", "mpegts"][..], &LATM] {
        let ts = stereo(flags);
        let whole = play_ts(&ts, 1316);
        let middle = ts.len() / 188 / 2 * 188;
        let mut cut = ts[..middle].to_vec();
        cut.extend(&ts[middle + 5 * 188..]);
        let played = play_ts(&cut, 1316);
        assert!(played.pcm.len() < whole.pcm.len() && played.pcm.len() > whole.pcm.len() * 8 / 10);
        let tail = 20_000;
        assert!(played.pcm[played.pcm.len() - tail..] == whole.pcm[whole.pcm.len() - tail..]);
    }
}

#[test]
fn trasig_data_kraschar_inte() {
    let made_up = wrap(3, 2, &made_up(3, 2, 60, ALL, 9));
    let streams =
        [(stereo(&["-f", "adts"]), Framing::Adts), (stereo(&["-f", "latm"]), Framing::Latm), (made_up, Framing::Adts)];
    thread::scope(|s| {
        for (stream, framing) in &streams {
            s.spawn(move || {
                let mut random = Random(1);
                for _ in 0..100 {
                    let mut broken = stream.clone();
                    for _ in 0..random.below(200) {
                        let at = random.below(broken.len());
                        broken[at] = random.below(256) as u8;
                    }
                    broken.truncate(random.below(broken.len()));
                    let played = play(&broken, *framing, 1 + random.below(5000));
                    assert!(played.pcm.iter().all(|v| v.is_finite()));
                    // A frame is at least eight bytes, so it cannot be more than that.
                    assert!(played.pcm.len() <= broken.len() / 8 * 1024 * 8);
                }
                // Whole frames with random content, as in a damaged file.
                for config in [&[0x11, 0x90][..], &[0x11, 0xb0]] {
                    let mut decoder = Decoder::raw(config).unwrap();
                    for _ in 0..3000 {
                        let frame: Vec<u8> = (0..random.below(600)).map(|_| random.below(256) as u8).collect();
                        decoder.push(&frame);
                        while let Some((format, pcm)) = decoder.next_frame(false) {
                            assert_eq!(pcm.len(), 1024 * format.channels);
                            assert!(pcm.iter().all(|v| v.is_finite()));
                        }
                    }
                    let _ = Decoder::raw(&(0..random.below(20)).map(|_| random.below(256) as u8).collect::<Vec<_>>());
                }
            });
        }
    });
}

#[test]
fn hur_snabbt_det_gar() {
    let stream = stereo(&["-f", "adts"]);
    let start = std::time::Instant::now();
    let samples: usize = (0..20).map(|_| play(&stream, Framing::Adts, 1316).pcm.len() / 2).sum();
    let hour = start.elapsed().as_secs_f64() * 3600.0 * 48_000.0 / samples as f64;
    println!("En timme stereo tar {hour:.1} s");
    // Only to notice if something becomes much slower, even without optimization.
    assert!(hour < 600.0 * tid::times());
}
