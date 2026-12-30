//! Uncompressed sound must be exactly equal, bit for bit.
use crate::common::ffmpeg;
use crate::tools::*;
use dopeplayer::audio::pcm::Decoder;
use dopeplayer::demux::Codec;

/// All sound in the file, exactly.
fn exact(file: &[u8], chunk: usize) -> (u32, usize, Vec<f64>) {
    let (track, packets) = demux(file, chunk);
    let Codec::Pcm { big_endian, float } = track.codec else { panic!("{:?}", track.codec) };
    let decoder = Decoder::new(&track.private, big_endian, float).unwrap();
    let mut format = None;
    let mut samples = Vec::new();
    for packet in &packets {
        let sound = decoder.decode(&packet.data).unwrap();
        assert_eq!(*format.get_or_insert(sound.format), sound.format);
        samples.extend(sound.samples);
    }
    let format = format.unwrap();
    (format.rate, format.channels, samples)
}

#[test]
fn matroska_ar_exakt_som_ffmpeg() {
    for name in ["u8", "s16le", "s16be", "s24le", "s24be", "s32le", "s32be", "f32le", "f64le"] {
        for (rate, layout) in [(48_000, "stereo"), (44_100, "mono"), (96_000, "5.1"), (8000, "7.1")] {
            let file = encode(&source(rate, layout, 0.3), &format!("-c:a pcm_{name} -f matroska"));
            let theirs = doubles(&ffmpeg(&["-i", "pipe:0", "-f", "f64le"], &file));
            let (our_rate, _, ours) = exact(&file, 997);
            assert_eq!(our_rate, rate);
            assert!(ours == theirs, "{name} {rate} {layout}");
            assert!(ours.iter().any(|v| v.abs() > 0.3));
        }
    }
}

/// The description is in fields in MP4 and MOV, and eight bits sometimes have a sign there.
#[test]
fn mov_och_mp4_ar_exakt_som_ffmpeg() {
    let all = ["s8", "u8", "s16le", "s16be", "s24le", "s24be", "s32le", "s32be", "f32le", "f32be", "f64le", "f64be"];
    let mp4 = ["s16le", "s16be", "s24le", "s24be", "s32le", "s32be", "f32le", "f32be", "f64le", "f64be"];
    for (format, names) in [("mov", &all[..]), ("mp4", &mp4)] {
        for name in names {
            for (rate, layout) in [(48_000, "stereo"), (44_100, "mono"), (96_000, "5.1")] {
                let args = format!("-c:a pcm_{name} -movflags frag_keyframe+empty_moov -f {format}");
                let file = encode(&source(rate, layout, 0.3), &args);
                let theirs = doubles(&ffmpeg(&["-i", "pipe:0", "-f", "f64le"], &file));
                let (our_rate, _, ours) = exact(&file, 997);
                assert_eq!(our_rate, rate);
                assert!(ours == theirs, "{format} {name} {rate} {layout}");
                assert!(ours.iter().any(|v| v.abs() > 0.3));
            }
        }
    }
}

#[test]
fn bluray_ar_exakt_som_ffmpeg() {
    for layout in ["mono", "stereo", "3.0", "3.0(back)", "4.0", "quad(side)", "5.0(side)", "5.1(side)", "7.0", "7.1"] {
        for (rate, format) in [(48_000, "s16"), (96_000, "s32"), (192_000, "s32")] {
            // A file from Blu-ray has four extra bytes before each packet.
            let args = format!("-c:a pcm_bluray -sample_fmt {format} -mpegts_m2ts_mode 1 -f mpegts");
            let file = encode(&source(rate, layout, 0.2), &args);
            let theirs = doubles(&ffmpeg(&["-i", "pipe:0", "-f", "f64le"], &file));
            let (our_rate, _, ours) = exact(&file, 1000);
            assert_eq!(our_rate, rate);
            assert!(ours == theirs, "{layout} {rate} {format}");
            for chunk in [1, 191, 192, 193] {
                assert!(exact(&file, chunk).2 == ours, "{chunk}");
            }
        }
    }
}

#[test]
fn spelas_som_stereo() {
    let file = encode(&source(48_000, "5.1", 0.5), "-c:a pcm_s24le -f matroska");
    let played = play(&file, 4096);
    assert_eq!(played.format.map(|f| (f.rate, f.channels)), Some((48_000, 2)));
    assert_eq!(played.pcm.len(), 48_000);
    assert!(played.pcm.iter().all(|v| v.abs() <= 1.0) && played.pcm.iter().any(|v| v.abs() > 0.1));
}

#[test]
fn trasig_data_kraschar_inte() {
    for args in ["-c:a pcm_bluray -mpegts_m2ts_mode 1 -f mpegts", "-c:a pcm_s24be -f matroska"] {
        let (track, packets) = demux(&encode(&source(48_000, "stereo", 0.3), args), 4096);
        damage(&track, &packets, 40, 70_000);
    }
    assert!(Decoder::new(&[], false, false).is_err());
    assert!(Decoder::new(&[0; 12], false, false).is_err());
}
