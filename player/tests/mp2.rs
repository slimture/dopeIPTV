//! Compares our sound with FFmpeg's, which is only used as the reference.
use dopeplayer::audio::mp2::{Decoder, Format};
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};

mod common;
use common::ffmpeg;

/// Sweeps and noise, so that all frequency bands get something to do.
fn stream(rate: u32, channels: u32, kbps: u32) -> Vec<u8> {
    let sound = format!(
        "aevalsrc=0.3*sin(2*PI*(100*t+{}*t*t))+0.2*(random(0)-0.5)|0.3*sin(2*PI*440*t)+0.1*(random(1)-0.5):s={rate}:d=3",
        rate / 8
    );
    ffmpeg(
        &[
            "-f", "lavfi", "-i", &sound, "-ac", &channels.to_string(), "-c:a", "mp2", "-b:a",
            &format!("{kbps}k"), "-f", "mpegts",
        ],
        &[],
    )
}

struct Played {
    format: Option<Format>,
    pcm: Vec<f32>,
    losses: u64,
    skipped: u64,
}

fn play(ts: &[u8], chunk: usize) -> Played {
    let mut demuxer = TsDemuxer::new();
    let mut decoder = Decoder::new();
    let mut played = Played { format: None, pcm: Vec::new(), losses: 0, skipped: 0 };
    let mut take = |demuxer: &mut TsDemuxer, decoder: &mut Decoder, end: bool| {
        while let Some(packet) = demuxer.next_packet() {
            let codec = demuxer.tracks().iter().find(|t| t.id == packet.track).map(|t| t.codec);
            if codec != Some(Codec::MpegAudio) {
                continue;
            }
            if packet.discontinuity {
                decoder.reset();
            }
            decoder.push(&packet.data);
            while let Some((format, pcm)) = decoder.next_frame(false) {
                played.format = Some(format);
                played.pcm.extend(pcm);
            }
        }
        while end && let Some((format, pcm)) = decoder.next_frame(true) {
            played.format = Some(format);
            played.pcm.extend(pcm);
        }
    };
    for part in ts.chunks(chunk) {
        demuxer.push(part);
        take(&mut demuxer, &mut decoder, false);
    }
    demuxer.finish();
    take(&mut demuxer, &mut decoder, true);
    played.losses = demuxer.losses;
    played.skipped = demuxer.skipped + decoder.skipped;
    played
}

#[test]
fn samma_ljud_som_ffmpeg() {
    for (rate, channels, kbps) in [
        (48_000, 2, 64), (48_000, 2, 128), (48_000, 2, 192), (48_000, 2, 384), (48_000, 1, 64),
        (44_100, 2, 96), (44_100, 2, 128), (44_100, 2, 192), (44_100, 1, 192),
        (32_000, 2, 64), (32_000, 2, 128), (32_000, 2, 256),
        (24_000, 2, 64), (22_050, 2, 96), (16_000, 1, 32),
    ] {
        let ts = stream(rate, channels, kbps);
        let ours = play(&ts, 1316);
        let raw = ffmpeg(&["-c:a", "mp2float", "-i", "pipe:0", "-map", "0:a", "-f", "f32le"], &ts);
        let theirs: Vec<f32> =
            raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect();
        assert_eq!(ours.format, Some(Format { rate, channels: channels as usize }));
        assert_eq!(ours.pcm.len(), theirs.len(), "{rate} {channels} {kbps}");
        assert_eq!((ours.losses, ours.skipped), (0, 0));
        let worst = ours.pcm.iter().zip(&theirs).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max);
        let loudest = theirs.iter().fold(0f32, |m, v| m.max(v.abs()));
        println!("{rate} Hz, {channels} kanaler, {kbps} kbit/s: störst skillnad {worst:e}, toppnivå {loudest}");
        assert!(loudest > 0.1);
        // Half a step in 16-bit sound.
        assert!(worst < 1.0 / 65536.0, "{rate} {channels} {kbps}: {worst}");
    }
}

#[test]
fn storleken_pa_bitarna_spelar_ingen_roll() {
    let ts = stream(48_000, 2, 192);
    let whole = play(&ts, ts.len());
    for chunk in [1, 187, 188, 189, 4096] {
        assert_eq!(play(&ts, chunk).pcm, whole.pcm, "{chunk}");
    }
}

#[test]
fn hittar_takten_i_skrap() {
    let ts = stream(48_000, 2, 192);
    let mut dirty = vec![0x47; 100];
    dirty.extend([1, 2, 3]);
    dirty.extend(&ts);
    assert_eq!(play(&dirty, 1000).pcm, play(&ts, 1000).pcm);
}

#[test]
fn fortsatter_efter_ett_hal() {
    let ts = stream(48_000, 2, 192);
    let whole = play(&ts, 1316);
    let middle = ts.len() / 188 / 2 * 188;
    let mut cut = ts[..middle].to_vec();
    cut.extend(&ts[middle + 5 * 188..]);
    let played = play(&cut, 1316);
    assert!(played.losses > 0);
    assert!(played.pcm.len() > whole.pcm.len() * 8 / 10);
    // Long after the gap the sound is exactly the same again.
    let tail = 20_000;
    assert_eq!(played.pcm[played.pcm.len() - tail..], whole.pcm[whole.pcm.len() - tail..]);
}

#[test]
fn trasig_data_kraschar_inte() {
    let ts = stream(48_000, 2, 192);
    let mut seed = 1u32;
    let mut random = || {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        seed as usize
    };
    for _ in 0..200 {
        let mut broken = ts.clone();
        for _ in 0..200 {
            let at = random() % broken.len();
            broken[at] = random() as u8;
        }
        broken.truncate(random() % broken.len());
        play(&broken, 1 + random() % 5000);
    }
}
