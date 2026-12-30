//! Our encoder for AC-3 and E-AC-3, decoded by us and by FFmpeg, and compared with
//! FFmpeg's own.
#[path = "../common/mod.rs"]
mod common;
#[path = "../aac_ut/ljuden.rs"]
mod ljuden;
#[path = "../aac_ut/matt.rs"]
mod matt;
#[path = "../common/tid.rs"]
mod tid;

use common::ffmpeg;
use dopeplayer::audio::ac3::{Decoder, Encoder};
use ljuden::RATE;

fn bytes(pcm: &[f32]) -> Vec<u8> {
    pcm.iter().flat_map(|v| v.to_le_bytes()).collect()
}

fn floats(raw: &[u8]) -> Vec<f32> {
    raw.as_chunks().0.iter().map(|b| f32::from_le_bytes(*b)).collect()
}

fn name(enhanced: bool) -> &'static str {
    if enhanced { "eac3" } else { "ac3" }
}

fn encode_with(mut encoder: Encoder, pcm: &[f32], channels: usize) -> Vec<Vec<u8>> {
    let mut frames = Vec::new();
    // Uneven pieces, as in a live stream.
    for part in pcm.chunks(channels * 1537) {
        encoder.push(part);
        frames.extend(std::iter::from_fn(|| encoder.next_frame(false)));
    }
    frames.extend(std::iter::from_fn(|| encoder.next_frame(true)));
    frames
}

fn encode(pcm: &[f32], rate: u32, channels: usize, bitrate: u32, enhanced: bool) -> Vec<Vec<u8>> {
    encode_with(Encoder::new(rate, channels, bitrate, enhanced).unwrap(), pcm, channels)
}

fn decode(stream: &[u8]) -> Vec<f32> {
    let mut decoder = Decoder::new();
    decoder.push(stream);
    let pcm = std::iter::from_fn(|| decoder.next_frame(true)).flat_map(|f| f.unwrap().1).collect();
    assert_eq!((decoder.damaged, decoder.skipped), (0, 0));
    pcm
}

/// Decoded by FFmpeg, which must have nothing to complain about.
fn others(stream: &[u8], enhanced: bool) -> Vec<f32> {
    floats(&ffmpeg(&["-xerror", "-err_detect", "explode", "-drc_scale", "0", "-f", name(enhanced), "-i", "pipe:0", "-c:a", "pcm_f32le", "-f", "f32le"], stream))
}

/// FFmpeg's encoder at the same bitrate.
fn theirs(pcm: &[f32], channels: usize, bitrate: u32, enhanced: bool) -> Vec<u8> {
    let (rate, count, bitrate) = (RATE.to_string(), channels.to_string(), bitrate.to_string());
    let layout = if channels == 6 { "5.1(side)" } else { "stereo" };
    ffmpeg(&["-f", "f32le", "-ar", &rate, "-ac", &count, "-channel_layout", layout, "-i", "pipe:0", "-c:a", name(enhanced), "-b:a", &bitrate, "-f", name(enhanced)], &bytes(pcm))
}

fn sounds(seconds: f32) -> [(&'static str, Vec<f32>); 5] {
    [("musik", ljuden::music(seconds)), ("tal", ljuden::speech(seconds)), ("slag", ljuden::hits(seconds)), ("toner", ljuden::tones(seconds)), ("jubel", ljuden::crowd(seconds))]
}

/// 5.1: one sound in front, speech or another in the center, a third around, and bass.
fn around(seconds: f32) -> Vec<(&'static str, Vec<f32>)> {
    let all = sounds(seconds);
    let mix = |front: usize, center: usize, back: usize| {
        let mut low = 0.0f32;
        let parts = all[front].1.chunks(2).zip(all[center].1.chunks(2)).zip(all[back].1.chunks(2));
        parts.flat_map(|((f, c), b)| {
            low += 0.008 * (c[0] + f[0] - low);
            [0.7 * f[0], 0.7 * f[1], 0.7 * c[0], low, 0.4 * b[0], 0.4 * b[1]]
        }).collect::<Vec<f32>>()
    };
    vec![("film", mix(0, 1, 4)), ("match", mix(4, 1, 4)), ("konsert", mix(0, 3, 0)), ("slag", mix(2, 2, 2))]
}

/// The measurement in docs/ide.md. All bitrates: `--ignored`.
#[test]
fn inte_samre_an_ffmpeg() {
    measure(2, &[192], false);
    measure(6, &[448], false);
}

#[test]
#[ignore]
fn alla_takter() {
    for enhanced in [false, true] {
        measure(2, &[96, 128, 192, 256, 384], enhanced);
        measure(6, &[256, 384, 448, 640], enhanced);
    }
}

fn measure(channels: usize, rates: &[u32], enhanced: bool) {
    println!("ljud  kan  kbit/s  kodare  medel  värst  slag    dB över det som döljs. Sedan brus mot ljud, från bas till diskant");
    let list = if channels == 2 { sounds(10.0).to_vec() } else { around(10.0) };
    for &kbps in rates {
        let mut all = [[0.0; 3]; 2];
        for (what, pcm) in &list {
            let begun = tid::busy();
            let ours = encode(pcm, RATE, channels, kbps * 1000, enhanced).concat();
            let speed = 10.0 / (tid::busy() - begun).as_secs_f32();
            let other = theirs(pcm, channels, kbps * 1000, enhanced);
            for (n, (who, stream, delay)) in [("vi", &ours, Encoder::DELAY), ("ffmpeg", &other, 256)].into_iter().enumerate() {
                let back = decode(stream);
                let back = &back[delay * channels..];
                // The front channels, the center twice, and the sides.
                let pairs = if channels == 2 { vec![(0, 1)] } else { vec![(0, 1), (2, 2), (4, 5)] };
                let pick = |pcm: &[f32], (a, b): (usize, usize)| pcm.chunks(channels).flat_map(|f| [f[a], f[b]]).collect::<Vec<f32>>();
                let reports: Vec<matt::Report> = pairs.iter().map(|&p| matt::compare(&pick(pcm, p), &pick(back, p))).collect();
                let mean = |of: fn(&matt::Report) -> f32| reports.iter().map(of).sum::<f32>() / reports.len() as f32;
                let r = [mean(|r| r.heard), mean(|r| r.worst), mean(|r| r.early)];
                let noise: String = [0..4, 4..10, 10..17, 17..23].into_iter().map(|bands: std::ops::Range<usize>| {
                    let count = (bands.len() * reports.len()) as f32;
                    format!("{:5.0}", reports.iter().flat_map(|r| &r.noise[bands.clone()]).sum::<f32>() / count)
                }).collect();
                println!("{what:8} {channels} {}{kbps:4} {who:7} {:6.1} {:6.1} {:5.1}   {noise}", if enhanced { "e" } else { " " }, r[0], r[1], r[2]);
                all[n].iter_mut().zip(r).for_each(|(s, r)| *s += r / list.len() as f32);
            }
            println!("         {speed:.0} gånger farten");
        }
        let [ours, other] = all;
        println!("i genomsnitt {channels} {}{kbps}: vi {ours:.1?}, ffmpeg {other:.1?}", name(enhanced));
        // Below that FFmpeg cuts away more treble.
        assert!(kbps < 128 || ours[0] < other[0] + 0.5 && ours[1] < other[1] + 0.5 && ours[2] < other[2] + 0.5);
    }
}

/// Decoded by both, at all sample rates and with all channels: the same audio, in the right place.
#[test]
fn avkodas_av_ffmpeg() {
    let pcm = ljuden::music(3.0);
    let whole = &around(3.0)[0].1;
    for enhanced in [false, true] {
        for rate in [32_000, 44_100, 48_000] {
            for (channels, bitrate) in [(1, 64_000), (1, 96_000), (2, 96_000), (2, 128_000), (2, 192_000), (2, 640_000), (5, 384_000), (6, 256_000), (6, 384_000), (6, 448_000), (6, 640_000)] {
                let what = format!("{} {rate} Hz, {channels} kanaler, {bitrate}", name(enhanced));
                let source: Vec<f32> = match channels {
                    1 | 2 => pcm.chunks(2).flat_map(|p| p[..channels].to_vec()).collect(),
                    5 => whole.chunks(6).flat_map(|p| [p[0], p[1], p[2], p[4], p[5]]).collect(),
                    _ => whole.clone(),
                };
                let mut encoder = Encoder::new(rate, channels, bitrate, enhanced).unwrap();
                encoder.dither = false;
                let made = encode_with(encoder, &source, channels);
                let count = source.len() / channels;
                assert_eq!(made.len(), count.div_ceil(1536) + 1);
                let stream = made.concat();
                let took = stream.len() as f64 * 8.0 * f64::from(rate) / (made.len() * 1536) as f64;
                assert!((took / f64::from(bitrate) - 1.0).abs() < 0.005, "{what}: {took}");
                let ours = decode(&stream);
                let other = others(&stream, enhanced);
                assert_eq!(ours.len(), other.len(), "{what}");
                // The first time only one channel has short blocks FFmpeg takes the overlap of another
                // channel (it thinks that it has downmixed), so one block may differ.
                let mut apart: Vec<f32> = ours.chunks(256 * channels).zip(other.chunks(256 * channels)).map(|(a, b)| {
                    a.iter().zip(b).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max)
                }).collect();
                apart.sort_by(f32::total_cmp);
                let apart = apart[apart.len() - 2];
                let ours = &ours[Encoder::DELAY * channels..][..source.len()];
                let below: Vec<f32> = (0..channels).map(|c| {
                    let pairs = ours.iter().zip(&source).skip(c).step_by(channels);
                    let (noise, sound) = pairs.fold((0.0, 0.0), |(n, s), (a, b)| (n + (a - b).powi(2), s + b * b));
                    10.0 * (sound / noise as f32).log10()
                }).collect();
                println!("{what}: {below:.1?} dB, FFmpeg {apart:.1e} ifrån");
                assert!(apart < 1e-4, "{what}: {apart}");
                assert!(below.iter().all(|&b| b > if bitrate / channels as u32 > 92_000 { 8.0 } else { 3.0 }), "{what}: {below:?}");
            }
        }
    }
}

/// The dialogue level and the channels are in the stream, and each channel ends up in its place.
#[test]
fn niva_och_ordning() {
    // A tone in each channel, in WAV order. The bass gets a low one.
    let hertz = [500.0, 800.0, 1100.0, 60.0, 1400.0, 1700.0];
    let pcm: Vec<f32> = (0..RATE as usize * 2).flat_map(|n| hertz.map(|f: f64| (0.25 * (std::f64::consts::TAU * f * n as f64 / f64::from(RATE)).sin()) as f32)).collect();
    for enhanced in [false, true] {
        let mut encoder = Encoder::new(RATE, 6, 448_000, enhanced).unwrap();
        encoder.dialogue = 24;
        let stream = encode_with(encoder, &pcm, 6).concat();
        let mut decoder = Decoder::new();
        decoder.push(&stream);
        let (format, _) = decoder.next_frame(true).unwrap().unwrap();
        assert_eq!((format.rate, format.channels, decoder.dialogue), (RATE, 6, Some(24)));
        assert_eq!((decoder.mix.center, decoder.mix.surround), (std::f32::consts::FRAC_1_SQRT_2, std::f32::consts::FRAC_1_SQRT_2));
        for (who, back) in [("vi", decode(&stream)), ("ffmpeg", others(&stream, enhanced))] {
            let back = &back[Encoder::DELAY * 6..][..pcm.len()];
            for (c, f) in hertz.into_iter().enumerate() {
                let (mut dot, mut own, mut wrong) = (0.0f64, 0.0f64, 0.0f64);
                for (a, b) in back.iter().skip(c).step_by(6).zip(pcm.iter().skip(c).step_by(6)).skip(1000) {
                    dot += f64::from(a * b);
                    own += f64::from(b * b);
                    wrong += f64::from((a - b).powi(2));
                }
                let (level, below) = (20.0 * (dot / own).log10(), 10.0 * (own / wrong).log10());
                println!("{} av {who}, {f} Hz: nivå {level:+.3} dB, brus {below:.1} dB under", name(enhanced));
                assert!(level.abs() < 0.05 && below > 25.0, "{who} {c}: {level} {below}");
            }
        }
    }
}

/// Silence, the loudest possible, broken numbers and almost nothing at all, at the lowest and
/// highest bitrates. The decoder reports if a frame is wrong.
#[test]
fn ytterligheter() {
    let square: Vec<f32> = (0..96_000).map(|n| if n / 6 % 37 < 18 { 1.0 } else { -1.0 }).collect();
    let mut noise = 1u32;
    let mut random = || {
        noise = noise.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        noise
    };
    let loud: Vec<f32> = (0..96_000).map(|_| if random() >> 31 == 1 { 4.0 } else { -4.0 }).collect();
    let odd: Vec<f32> = (0..96_000).map(|n| [f32::NAN, f32::INFINITY, 1e30, 0.5][n / 6 % 4]).collect();
    // Different level in each block: the exponents must not take all the space.
    let wild: Vec<f32> = (0..96_000).map(|n| random() as i32 as f32 / 2f32.powi(31 + (n / 1536 * 7 % 23) as i32)).collect();
    let mut once = vec![0.0; 96_000];
    once[50_001] = 1.0;
    let mut sudden = vec![0.0; 96_000];
    sudden[48_000..].copy_from_slice(&loud[..48_000]);
    let all = [("tystnad", vec![0.0; 96_000]), ("fyrkant", square), ("starkt brus", loud), ("trasigt", odd), ("vilt", wild), ("en etta", once),
        ("plötsligt", sudden), ("svagt", vec![1e-20; 96_000]), ("ett prov", vec![0.5; 6])];
    for (what, pcm) in all {
        for enhanced in [false, true] {
            for channels in [1, 2, 6] {
                for bitrate in [1000, 192_000, 5_000_000] {
                    let encoder = Encoder::new(RATE, channels, bitrate, enhanced).unwrap();
                    let size = encoder.bitrate() as usize * 1536 / RATE as usize / 8;
                    let made = encode_with(encoder, &pcm, channels);
                    assert!(made.iter().all(|f| f.len() == size), "{what} {channels} {bitrate}: {:?}", made.iter().map(Vec::len).collect::<Vec<_>>());
                    let stream = made.concat();
                    let back = decode(&stream);
                    assert_eq!(back.len(), made.len() * 1536 * channels);
                    assert!(back.iter().all(|v| v.is_finite() && v.abs() < 20.0), "{what} {channels} {bitrate}");
                    others(&stream, enhanced);
                    if !enhanced {
                        made.iter().for_each(|f| assert!(first_part(f), "{what} {channels} {bitrate}"));
                    }
                }
            }
        }
    }
    for (rate, channels) in [(47_999, 2), (24_000, 2), (48_000, 0), (48_000, 3), (48_000, 8)] {
        assert!(Encoder::new(rate, channels, 192_000, false).is_none());
    }
}

/// Is the first checksum right, the one that only covers five eighths of the frame? Neither
/// we nor FFmpeg care about it, but old decoders do.
fn first_part(frame: &[u8]) -> bool {
    let words = frame.len() / 2;
    let end = 2 * (words / 2 + words / 8);
    let sum = frame[2..end].iter().flat_map(|b| (0..8).rev().map(move |n| u16::from(b >> n & 1))).fold(0u16, |sum, bit| {
        let out = sum >> 15 ^ bit;
        sum << 1 ^ if out == 1 { 0x8005 } else { 0 }
    });
    sum == 0
}
