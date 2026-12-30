//! Windows Media Audio Professional against FFmpeg. FFmpeg cannot encode the format,
//! so the streams are written here: frames with random bits, which still reach all syntax.
use super::bild::element;
use super::common::Temp;
use super::{random, tid};
use dopeplayer::audio::wmapro::Decoder;
use std::process::Command;
use std::time::Duration;

const BLOCK: usize = 4096;
/// The bits that say the length of a frame.
const WIDTH: usize = 16;

struct Kind {
    channels: usize,
    rate: u32,
    halvings: usize,
    depth: u16,
}

impl Kind {
    fn private(&self) -> Vec<u8> {
        let mask: u32 = [4, 3, 7, 0x33, 0x37, 0x3f, 0x13f, 0x63f][self.channels - 1];
        let flags = 0x40 | (self.halvings as u16) << 3;
        [
            &[0x62, 1, self.channels as u8, 0][..], &self.rate.to_le_bytes(), &24_000u32.to_le_bytes(), &(BLOCK as u16).to_le_bytes(),
            &self.depth.to_le_bytes(), &[18, 0], &self.depth.to_le_bytes(), &mask.to_le_bytes(), &[0; 8], &flags.to_le_bytes(), &[0; 2],
        ]
        .concat()
    }

    fn frame(&self) -> usize {
        match self.rate {
            ..=16_000 => 512,
            ..=22_050 => 1024,
            ..=48_000 => 2048,
            _ => 4096,
        }
    }

    /// A frame in one piece where no channel has anything to say.
    fn silence(&self) -> Vec<bool> {
        let tiles = ["", "10", "10", "100", "10", "1000"][self.halvings];
        let mixed = match self.channels {
            1 => "0".into(),
            2 => "01000".into(),
            n => format!("0{}0{}", "1".repeat(n), "0".repeat(n)),
        };
        format!("{tiles}{}000{mixed}", if self.channels > 1 { "0" } else { "" }).chars().map(|c| c == '1').collect()
    }
}

/// A packet with a single frame, which claims to be `length` bits.
fn packet(number: usize, length: usize, body: &[bool]) -> Vec<u8> {
    let mut out = vec![0u8; BLOCK];
    let head = (number as u32 & 15) << 28 | 2 << 26;
    let head = u64::from(head) << 32 | (length as u64) << (64 - 6 - 2 * WIDTH);
    out[..8].copy_from_slice(&head.to_be_bytes());
    let from = 6 + 2 * WIDTH;
    for (at, _) in body.iter().enumerate().filter(|b| *b.1).map(|(n, b)| (from + n, b)).take_while(|b| b.0 < BLOCK * 8) {
        out[at / 8] |= 0x80 >> (at % 8);
    }
    out
}

/// What FFmpeg makes of the packets, and what it says about them.
pub fn facit(private: &[u8], rate: u32, packets: &[Vec<u8>]) -> (Vec<f32>, String) {
    let sound = [element(&[0xb5], &f64::from(rate).to_be_bytes()), element(&[0x9f], &[private[2]])].concat();
    let track = [
        element(&[0xd7], &[1]), element(&[0x83], &[2]), element(&[0x86], b"A_MS/ACM"), element(&[0x63, 0xa2], private), element(&[0xe1], &sound),
    ];
    let mut segment = element(&[0x16, 0x54, 0xae, 0x6b], &element(&[0xae], &track.concat()));
    for (n, packet) in packets.iter().enumerate() {
        let block = element(&[0xa3], &[&[0x81, 0, 0, 0x80][..], packet].concat());
        segment.extend(element(&[0x1f, 0x43, 0xb6, 0x75], &[element(&[0xe7], &(n as u32 * 1000).to_be_bytes()), block].concat()));
    }
    let head = element(&[0x1a, 0x45, 0xdf, 0xa3], &element(&[0x42, 0x82], b"matroska"));
    let file = Temp::new(&format!("wmapro-{:?}.mka", std::thread::current().id()));
    std::fs::write(&file.0, [head, element(&[0x18, 0x53, 0x80, 0x67], &segment)].concat()).unwrap();
    let out = Command::new("ffmpeg")
        .args(["-v", "warning", "-threads", "1", "-flags", "+bitexact", "-i", &file.0, "-c:a", "pcm_f32le", "-f", "f32le", "-"])
        .output()
        .expect("testerna behöver ffmpeg");
    let pcm = out.stdout.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect();
    (pcm, String::from_utf8_lossy(&out.stderr).into_owned())
}

/// How many bits FFmpeg reads in each frame, or nothing when it does not work.
/// The frames say the wrong length, and then FFmpeg tells how many were left over.
fn used(kind: &Kind, bodies: &[Vec<bool>]) -> Vec<Option<usize>> {
    let length = BLOCK * 8 - 6 - WIDTH;
    let packets: Vec<_> = bodies.iter().enumerate().map(|(n, b)| packet(n, length, b)).collect();
    let (_, log) = facit(&kind.private(), kind.rate, &packets);
    let mut out = Vec::new();
    let mut last = None;
    for line in log.lines() {
        if line.contains("Error submitting") {
            out.push(last.take());
        } else if let Some((_, rest)) = line.split_once("skip ") {
            last = rest.split(' ').next().and_then(|n| n.parse::<i64>().ok()).and_then(|n| usize::try_from((length - WIDTH - 1) as i64 - n).ok());
        }
    }
    assert_eq!(out.len(), bodies.len(), "FFmpeg avvisade inte alla: {log:.2000}");
    out
}

/// Frames with random bits, which FFmpeg can read, each followed by silence.
/// And how many FFmpeg reads but we do not.
fn stream(kind: &Kind, count: usize, seed: u64) -> (Vec<Vec<u8>>, usize) {
    let mut next = random(seed);
    let bodies: Vec<Vec<bool>> = (0..count).map(|_| (0..1500).map(|_| next(2) == 1).collect()).collect();
    let silence = kind.silence();
    let mut frames = vec![silence.clone()];
    let mut refused = 0;
    for (body, used) in bodies.iter().zip(used(kind, &bodies)) {
        let Some(used) = used.filter(|&u| u < BLOCK * 8 - 100) else { continue };
        // One that cuts away samples moves everything after it.
        let whole = packet(0, used + WIDTH + 2, &body[..used.min(body.len())]);
        let mut decoder = Decoder::new(&kind.private()).unwrap();
        let cut = decoder.decode(&whole).len() != kind.frame() * kind.channels;
        refused += decoder.damaged as usize;
        if !cut && decoder.damaged == 0 {
            frames.push((0..used).map(|n| body.get(n) == Some(&true)).collect());
            frames.push(silence.clone());
        }
    }
    (frames.iter().enumerate().map(|(n, f)| packet(n, f.len() + WIDTH + 2, f)).collect(), refused)
}

const KINDS: [Kind; 12] = [
    Kind { channels: 1, rate: 48_000, halvings: 0, depth: 16 },
    Kind { channels: 1, rate: 44_100, halvings: 2, depth: 24 },
    Kind { channels: 2, rate: 48_000, halvings: 0, depth: 16 },
    Kind { channels: 2, rate: 44_100, halvings: 1, depth: 16 },
    Kind { channels: 2, rate: 96_000, halvings: 4, depth: 24 },
    Kind { channels: 2, rate: 22_050, halvings: 3, depth: 16 },
    Kind { channels: 3, rate: 48_000, halvings: 2, depth: 16 },
    Kind { channels: 4, rate: 48_000, halvings: 0, depth: 16 },
    Kind { channels: 5, rate: 44_100, halvings: 1, depth: 24 },
    Kind { channels: 6, rate: 48_000, halvings: 0, depth: 24 },
    Kind { channels: 6, rate: 48_000, halvings: 4, depth: 24 },
    Kind { channels: 8, rate: 96_000, halvings: 2, depth: 24 },
];

#[test]
fn slumpade_ramar() {
    let (mut right, mut all) = (0, 0);
    for (seed, kind) in KINDS.iter().enumerate() {
        let (packets, refused) = stream(kind, 900, seed as u64 + 1);
        let (facit, log) = facit(&kind.private(), kind.rate, &packets);
        let mut decoder = Decoder::new(&kind.private()).unwrap();
        let ours: Vec<f32> = packets.iter().flat_map(|p| decoder.decode(p)).collect();
        // FFmpeg does not output the first frame.
        let size = kind.frame() * kind.channels;
        let pairs = ours[size..].chunks_exact(2 * size).zip(facit.chunks_exact(2 * size));
        let (mut good, mut count, mut worst) = (0, 0, 0f32);
        for (n, (a, b)) in pairs.enumerate() {
            let most = b.iter().fold(1e-9f32, |m, v| m.max(v.abs()));
            let error = a.iter().zip(b).fold(0f32, |m, (a, b)| m.max((a - b).abs())) / most;
            count += 1;
            if error < 1e-4 {
                good += 1;
                worst = worst.max(error);
            } else {
                println!("  ram {n}: {error}");
            }
        }
        println!(
            "{} kanaler, {} Hz, {} halveringar: {good} av {count} ramar lika, störst fel {worst:e} av det starkaste, {refused} går bara i FFmpeg{}",
            kind.channels, kind.rate, kind.halvings, if log.contains("Error") { ", som klagade" } else { "" }
        );
        right += good;
        all += count;
    }
    println!("{right} av {all}");
    // One in a hundred may differ: a tile that says that the level is as before, when
    // none has been given in the frame. There FFmpeg uses leftovers from an older frame.
    assert!(all > 700 && (all - right) * 100 <= all);
}

/// After a seek nothing of the old audio may be heard, and the frame must be as it
/// is in a new decoder. Only the frame after is whole, since they overlap.
#[test]
fn efter_ett_hopp() {
    for (seed, kind) in KINDS.iter().enumerate() {
        let (packets, _) = stream(kind, 100, seed as u64 + 90);
        let all = |decoder: &mut Decoder, packets: &[Vec<u8>]| packets.iter().map(|p| decoder.decode(p)).collect::<Vec<_>>();
        let mut decoder = Decoder::new(&kind.private()).unwrap();
        let through = all(&mut decoder, &packets);
        let middle = packets.len() / 2 / 2 * 2;
        decoder.reset();
        let jumped = all(&mut decoder, &packets[middle..]);
        let fresh = all(&mut Decoder::new(&kind.private()).unwrap(), &packets[middle..]);
        assert!(jumped == fresh && jumped[1..] == through[middle + 1..] && decoder.damaged == 0);
    }
}

/// Damaged packets and descriptions may give noise but never crash, hang or
/// give an unreasonable amount of audio.
#[test]
fn skadade_ramar() {
    let (mut damaged, mut refused, mut longest) = (0, 0, Duration::ZERO);
    let mut next = random(0x1234_5678);
    for (seed, kind) in KINDS.iter().enumerate() {
        let (packets, _) = stream(kind, 60, seed as u64 + 50);
        for round in 0..40 {
            let mut told = kind.private();
            for _ in 0..round % 3 {
                let at = 2 + next(told.len() - 2);
                told[at] = if round % 2 == 0 { told[at] ^ 1 << next(8) } else { next(256) as u8 };
            }
            let Ok(mut decoder) = Decoder::new(&told) else {
                refused += 1;
                continue;
            };
            for packet in &packets {
                let mut data = packet.clone();
                for _ in 0..next(6) {
                    let reach = [12, 200, BLOCK][next(3)];
                    let at = next(reach);
                    data[at] = next(256) as u8;
                }
                match next(12) {
                    0 => data.truncate(next(BLOCK)),
                    1 => data.iter_mut().for_each(|b| *b = next(256) as u8),
                    2 => decoder.reset(),
                    _ => {}
                }
                let start = tid::busy();
                let pcm = decoder.decode(&data);
                longest = longest.max(tid::busy() - start);
                assert!(pcm.len() <= (1 << 22) + 8192 * 8, "{} punkter", pcm.len());
                assert!(pcm.iter().all(|v| v.is_finite()), "inte tal");
            }
            damaged += decoder.damaged;
        }
    }
    println!("{refused} beskrivningar avvisade, {damaged} skadade, högst {longest:?} per paket");
    assert!(damaged > 1000 && (cfg!(debug_assertions) || longest < Duration::from_millis(100)));
}

/// Eight channels at 96 kHz is the heaviest there is in real files.
#[test]
fn farten() {
    let kind = &KINDS[11];
    let (packets, _) = stream(kind, 200, 3);
    let packets: Vec<_> = (0..200).flat_map(|_| &packets).collect();
    let mut decoder = Decoder::new(&kind.private()).unwrap();
    let start = tid::busy();
    let samples: usize = packets.iter().map(|p| decoder.decode(p).len()).sum();
    let seconds = samples as f64 / kind.channels as f64 / f64::from(kind.rate);
    let each = (tid::busy() - start).as_secs_f64() * 1000.0 / seconds;
    println!("WMA Pro, {} kanaler i {} Hz: {each:.2} ms räknetid per sekund", kind.channels, kind.rate);
    assert!(cfg!(debug_assertions) || each < 60.0);
}
