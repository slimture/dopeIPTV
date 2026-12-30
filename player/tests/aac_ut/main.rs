//! Our AAC encoder, decoded by us and by FFmpeg, and compared with FFmpeg's own.
#[path = "../common/mod.rs"]
mod common;
mod ljuden;
#[path = "../common/tid.rs"]
mod tid;
mod matt;

use common::ffmpeg;
use dopeplayer::audio::aac::{Decoder, Encoder, Framing};
use ljuden::RATE;

fn bytes(pcm: &[f32]) -> Vec<u8> {
    pcm.iter().flat_map(|v| v.to_le_bytes()).collect()
}

fn floats(raw: &[u8]) -> Vec<f32> {
    raw.as_chunks().0.iter().map(|b| f32::from_le_bytes(*b)).collect()
}

/// All frames, without headers.
fn frames(pcm: &[f32], rate: u32, channels: usize, bitrate: u32) -> (Encoder, Vec<Vec<u8>>) {
    let mut encoder = Encoder::new(rate, channels, bitrate).unwrap();
    let mut frames = Vec::new();
    // Uneven pieces, as in a live stream.
    for part in pcm.chunks(channels * 1537) {
        encoder.push(part);
        frames.extend(std::iter::from_fn(|| encoder.next_frame(false)));
    }
    frames.extend(std::iter::from_fn(|| encoder.next_frame(true)));
    (encoder, frames)
}

fn adts(encoder: &Encoder, frames: &[Vec<u8>]) -> Vec<u8> {
    frames.iter().flat_map(|f| [&encoder.header(f)[..], f].concat()).collect()
}

fn decode(stream: &[u8]) -> Vec<f32> {
    let mut decoder = Decoder::new(Framing::Adts);
    decoder.push(stream);
    let pcm = std::iter::from_fn(|| decoder.next_frame(true)).flat_map(|f| f.1).collect();
    assert_eq!((decoder.damaged, decoder.skipped, decoder.unsupported()), (0, 0, None));
    pcm
}

fn sounds(seconds: f32) -> [(&'static str, Vec<f32>); 5] {
    [("musik", ljuden::music(seconds)), ("tal", ljuden::speech(seconds)), ("slag", ljuden::hits(seconds)), ("toner", ljuden::tones(seconds)), ("jubel", ljuden::crowd(seconds))]
}

/// FFmpeg's encoder at the same bitrate.
fn theirs(pcm: &[f32], bitrate: u32) -> Vec<u8> {
    let (rate, bitrate) = (RATE.to_string(), bitrate.to_string());
    ffmpeg(&["-f", "f32le", "-ar", &rate, "-ac", "2", "-i", "pipe:0", "-c:a", "aac", "-b:a", &bitrate, "-f", "adts"], &bytes(pcm))
}

/// The measurement in docs/ide.md. All bitrates: `--ignored`.
#[test]
fn inte_samre_an_ffmpeg() {
    measure(&[192]);
}

#[test]
#[ignore]
fn alla_takter() {
    measure(&[64, 96, 128, 160, 192, 256]);
}

fn measure(rates: &[u32]) {
    println!("ljud   kbit/s  kodare   blev  medel  värst  slag    dB över det som döljs. Sedan brus mot ljud, från bas till diskant");
    let mut all = [[0.0; 3]; 2];
    for (name, pcm) in sounds(10.0) {
        for &kbps in rates {
            let begun = tid::busy();
            let (encoder, made) = frames(&pcm, RATE, 2, kbps * 1000);
            let speed = 10.0 / (tid::busy() - begun).as_secs_f32();
            let ours = adts(&encoder, &made);
            let other = theirs(&pcm, kbps * 1000);
            let mut reports = [("vi", &ours), ("ffmpeg", &other)].map(|(who, stream)| {
                let back = decode(stream);
                let r = matt::compare(&pcm, &back[2 * Encoder::DELAY..]);
                let took = stream.len() as f32 * 8.0 / 10.0 / 1000.0;
                let noise = [&r.noise[..4], &r.noise[4..10], &r.noise[10..17], &r.noise[17..23]].map(|n| n.iter().sum::<f32>() / n.len() as f32);
                println!("{name:6} {kbps:6}  {who:7} {took:5.1} {:6.1} {:6.1} {:5.1}   {}", r.heard, r.worst, r.early, noise.map(|n| format!("{n:5.0}")).concat());
                assert!(took < kbps as f32 * 1.06, "{name}: {took}");
                [r.heard, r.worst, r.early]
            });
            println!("       {speed:.0} gånger farten");
            for (sum, report) in all.iter_mut().zip(&mut reports) {
                sum.iter_mut().zip(report).for_each(|(s, r)| *s += *r / (5 * rates.len()) as f32);
            }
        }
    }
    let [ours, other] = all;
    println!("i genomsnitt: vi {ours:.1?}, ffmpeg {other:.1?}");
    assert!(ours[0] < other[0] + 1.5 && ours[1] < other[1] + 0.5 && ours[2] < other[2] + 0.5);
}

/// Decoded by both, at all sample rates and in mono and stereo: the same audio, in the right place.
#[test]
fn avkodas_av_ffmpeg() {
    let pcm = ljuden::music(3.0);
    for rate in [8000, 16_000, 22_050, 32_000, 44_100, 48_000, 96_000] {
        for channels in [1, 2] {
            let source: Vec<f32> = pcm.chunks(2).flat_map(|p| p[..channels].to_vec()).collect();
            let (encoder, made) = frames(&source, rate, channels, 96_000 * channels as u32);
            let count = source.len() / channels;
            assert_eq!(made.len(), count.div_ceil(1024) + 1);
            let stream = adts(&encoder, &made);
            let ours = decode(&stream);
            // FFmpeg reports the smallest error, and our helper accepts none.
            let other = floats(&ffmpeg(&["-xerror", "-err_detect", "explode", "-f", "aac", "-i", "pipe:0", "-c:a", "pcm_f32le", "-f", "f32le"], &stream));
            assert_eq!(ours.len(), other.len(), "{rate} {channels}");
            let apart = ours.iter().zip(&other).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max);
            assert!(apart < 1e-4, "{rate} {channels}: {apart}");
            let ours = &ours[Encoder::DELAY * channels..][..source.len()];
            let (noise, sound) = ours.iter().zip(&source).fold((0.0, 0.0), |(n, s), (a, b)| (n + (a - b).powi(2), s + b * b));
            let below = 10.0 * (sound / noise as f32).log10();
            println!("{rate} Hz, {channels} kanaler: {below:.1} dB");
            // Above 48 kHz the highest tones are not written.
            assert!(below > if rate > 48_000 { 5.0 } else { 12.0 }, "{rate} {channels}: {below}");
            // Raw, as in MP4 and MKV.
            let mut raw = Decoder::raw(&encoder.config()).unwrap();
            made.iter().for_each(|f| raw.push(f));
            let raw: Vec<f32> = std::iter::from_fn(|| raw.next_frame(true)).flat_map(|f| f.1).collect();
            assert_eq!(raw, decode(&stream));
        }
    }
}

/// Silence, the loudest possible, broken numbers and almost nothing at all.
#[test]
fn ytterligheter() {
    let square: Vec<f32> = (0..96_000).map(|n| if n / 2 % 37 < 18 { 1.0 } else { -1.0 }).collect();
    let mut noise = 1u32;
    let loud: Vec<f32> = (0..96_000).map(|_| {
        noise = noise.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        if noise >> 31 == 1 { 4.0 } else { -4.0 }
    }).collect();
    let odd: Vec<f32> = (0..96_000).map(|n| [f32::NAN, f32::INFINITY, 1e30, 0.5][n / 3 % 4]).collect();
    let mut once = vec![0.0; 96_000];
    once[50_001] = 1.0;
    for (name, pcm) in [("tystnad", vec![0.0; 96_000]), ("fyrkant", square), ("starkt brus", loud), ("trasigt", odd), ("en etta", once), ("svagt", vec![1e-20; 96_000]), ("ett prov", vec![0.5; 2])] {
        for bitrate in [8000, 64_000, 256_000, 500_000] {
            let (encoder, made) = frames(&pcm, RATE, 2, bitrate);
            let most = made.iter().map(Vec::len).max().unwrap() * 8;
            let all = made.iter().map(Vec::len).sum::<usize>() * 8;
            println!("{name}, {bitrate}: {all} bitar, den största {most}");
            assert!(most <= 2 * 6144, "{name}: {most}");
            assert!(name != "tystnad" || all < made.len() * 100, "{all}");
            let back = decode(&adts(&encoder, &made));
            assert!(back.iter().all(|v| v.is_finite() && v.abs() < 20.0), "{name}");
            ffmpeg(&["-xerror", "-err_detect", "explode", "-f", "aac", "-i", "pipe:0", "-f", "null"], &adts(&encoder, &made));
        }
    }
    assert!(Encoder::new(47_999, 2, 128_000).is_none() && Encoder::new(48_000, 3, 128_000).is_none());
}
