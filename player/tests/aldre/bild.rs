//! Shared by the older video formats: decode, compare with FFmpeg and damage.
use super::common::{Temp, ffmpeg};
use super::{Drive, random, tid};
use dopeplayer::demux::{Codec, Demuxer, Packet};
use dopeplayer::video::{Decoder, Picture, Samples};
use std::sync::Arc;
use std::time::Duration;

/// A moving, noisy picture with a couple of seconds of audio, in the file that `name` says.
pub fn film(name: &str, size: &str, options: &str) -> Temp {
    let file = Temp::new(name);
    let source = format!("testsrc2=s={size}:r=25:d=2,noise=alls=10:allf=t,rotate=0.05*sin(3*t):bilinear=1");
    let options: Vec<_> = options.split_whitespace().collect();
    ffmpeg(&[&["-f", "lavfi", "-i", &source][..], &options, &["-y", &file.0, "-t", "0", "-f", "null"]].concat(), &[]);
    file
}

pub fn decode(codec: Codec, packets: &[Packet], private: &[u8]) -> Vec<Arc<Picture>> {
    let mut decoder = Decoder::new(codec, private).unwrap_or_else(|| panic!("ingen avkodare för {codec:?}"));
    let mut out = Vec::new();
    for packet in packets {
        decoder.push(packet);
        out.extend(std::iter::from_fn(|| decoder.next_picture(false)));
    }
    decoder.finish();
    out.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    out
}

/// The video track of a file, decoded.
pub fn play(data: &[u8]) -> Option<(Codec, Vec<Arc<Picture>>)> {
    let (codec, packets, private) = packets(data)?;
    Some((codec, decode(codec, &packets, &private)))
}

/// The video packets of a film.
pub fn packets(data: &[u8]) -> Option<(Codec, Vec<Packet>, Vec<u8>)> {
    let mut drive = Drive::new(data);
    let packets = drive.rest();
    let demuxer = drive.demuxer;
    let track = demuxer.tracks().iter().find(|t| t.video.is_some() || t.codec.is_video()).filter(|t| Decoder::can_play(t.codec))?;
    let packets: Vec<_> = packets.into_iter().filter(|p| p.track == track.id).collect();
    Some((track.codec, packets, track.private.clone()))
}

/// All visible pixels, as the decoder made them.
pub fn visible(p: &Picture) -> Vec<u8> {
    let mut out = Vec::new();
    for n in 0..3 {
        let view = p.plane(n);
        let Samples::U8(samples) = view.samples else { panic!("fler än åtta bitar") };
        (0..view.height).for_each(|y| out.extend_from_slice(&samples[y * view.stride..][..view.width]));
    }
    out
}

/// The largest difference in a pixel, and how large a share of them differ.
pub fn compare(name: &str, path: &str, ours: &[Arc<Picture>], pixels: &str) -> (u8, f64) {
    compare_by("faani", name, path, ours, pixels)
}

/// With a certain transform in FFmpeg. "auto" is the format's own.
pub fn compare_by(transform: &str, name: &str, path: &str, ours: &[Arc<Picture>], pixels: &str) -> (u8, f64) {
    let raw = ffmpeg(
        &["-threads", "1", "-flags", "+bitexact", "-idct", transform, "-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", pixels],
        &[],
    );
    let frame = visible(&ours[0]).len();
    assert_eq!((raw.len() / frame, raw.len() % frame), (ours.len(), 0), "{name}: antal bilder");
    assert!(ours.iter().all(|p| !p.damaged), "{name}: märkt som skadad");
    let (worst, share, wrong) = share(ours, &raw);
    if let Some(index) = wrong {
        println!("{name}: bild {index} ({:?}) skiljer", ours[index].kind);
    }
    println!("{name}: {} bilder, störst skillnad {worst}, {:.4} % av punkterna", ours.len(), share * 100.0);
    let times: Vec<u64> = ours.iter().map(|p| p.pts.unwrap()).collect();
    assert!(times.is_sorted_by(|a, b| a < b), "{name}: {times:?}");
    (worst, share)
}

/// Cuts off, swaps bytes and fills with junk. Returns the pictures and the longest
/// computation time for a round, divided by the packets.
pub fn damage(codec: Codec, packets: &[Packet], private: &[u8], rounds: usize) -> (usize, usize, Duration) {
    let mut random = random(7);
    let (mut slowest, mut pictures, mut damaged) = (Duration::ZERO, 0, 0);
    for round in 0..rounds {
        let mut packets = packets.to_vec();
        for packet in packets.iter_mut().filter(|p| !p.data.is_empty()) {
            match random(6) {
                0 => packet.data.truncate(random(packet.data.len() + 1)),
                1 | 2 => {
                    for _ in 0..=random(8) {
                        let at = random(packet.data.len());
                        packet.data[at] = random(256) as u8;
                    }
                }
                3 if round % 4 == 0 => packet.data.iter_mut().skip(5).for_each(|b| *b = random(256) as u8),
                _ => {}
            }
        }
        let mut private = private.to_vec();
        if round % 5 == 4 && !private.is_empty() {
            let at = random(private.len());
            private[at] = random(256) as u8;
        }
        if Decoder::new(codec, &private).is_none() {
            continue; // The description cannot be used at all.
        }
        let start = tid::busy();
        let out = decode(codec, &packets, &private);
        slowest = slowest.max((tid::busy() - start) / packets.len() as u32);
        pictures += out.len();
        damaged += out.iter().filter(|p| p.damaged).count();
    }
    (pictures, damaged, slowest)
}

/// Bytes in an EBML element with a length of eight bytes.
pub fn element(id: &[u8], body: &[u8]) -> Vec<u8> {
    [id, &(1u64 << 56 | body.len() as u64).to_be_bytes(), body].concat()
}

/// As mkvmerge does with an AVI: the packets as they are, with the time they are decoded.
pub fn windows(chunks: &[Vec<u8>], name: &[u8; 4], (width, height): (u16, u16), private: &[u8]) -> Vec<u8> {
    let long = |n: u16| u32::from(n).to_le_bytes();
    let picture = [&40u32.to_le_bytes()[..], &long(width), &long(height), &[1, 0, 24, 0], name, &[0; 20], private].concat();
    let size = [element(&[0xb0], &width.to_be_bytes()), element(&[0xba], &height.to_be_bytes())].concat();
    let track = [
        element(&[0xd7], &[1]), element(&[0x83], &[1]), element(&[0x86], b"V_MS/VFW/FOURCC"), element(&[0x23, 0xe3, 0x83], &20_000_000u32.to_be_bytes()),
        element(&[0x63, 0xa2], &picture), element(&[0xe0], &size),
    ];
    let mut segment = element(&[0x16, 0x54, 0xae, 0x6b], &element(&[0xae], &track.concat()));
    for (n, chunk) in chunks.iter().enumerate().filter(|c| !c.1.is_empty()) {
        let block = element(&[0xa3], &[&[0x81, 0, 0, if n % 12 == 0 { 0x80 } else { 0 }][..], chunk].concat());
        let time = element(&[0xe7], &(n as u32 * 20).to_be_bytes());
        segment.extend(element(&[0x1f, 0x43, 0xb6, 0x75], &[time, block].concat()));
    }
    let head = element(&[0x1a, 0x45, 0xdf, 0xa3], &element(&[0x42, 0x82], b"matroska"));
    [head, element(&[0x18, 0x53, 0x80, 0x67], &segment)].concat()
}

/// The largest difference in a pixel, how large a share of them differ, and the
/// first picture that differs more than the rounding can give.
pub fn share(ours: &[Arc<Picture>], raw: &[u8]) -> (u8, f64, Option<usize>) {
    let (mut worst, mut different, mut total, mut wrong) = (0, 0u64, 0, None);
    let mut rest = raw;
    for (index, picture) in ours.iter().enumerate() {
        let own = visible(picture);
        let Some((theirs, after)) = rest.split_at_checked(own.len()) else { break };
        rest = after;
        let mut local = 0;
        for (a, b) in own.iter().zip(theirs) {
            local = local.max(a.abs_diff(*b));
            different += u64::from(a != b);
        }
        total += own.len();
        worst = worst.max(local);
        if local > 2 && wrong.is_none() {
            wrong = Some(index);
        }
    }
    (worst, different as f64 / total.max(1) as f64, wrong)
}
