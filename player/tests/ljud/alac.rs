//! ALAC against FFmpeg, bit for bit. FFmpeg's encoder uses only a part of the format;
//! the rest comes from frames of our own.
use crate::common::{Temp, ffmpeg};
use crate::tools::*;
use dopeplayer::audio::alac::Decoder;
use dopeplayer::demux::{Codec, Packet, Track};

fn exact(track: &Track, packets: &[Packet]) -> (Vec<i32>, u32, u64) {
    let mut decoder = Decoder::new(&track.private).unwrap();
    let (mut samples, mut rate) = (Vec::new(), 0);
    for packet in packets {
        let frame = decoder.decode(&packet.data).unwrap();
        rate = frame.format.rate;
        samples.extend(frame.samples.iter().map(|v| v << (32 - frame.bits)));
    }
    (samples, rate, decoder.damaged)
}

fn same(name: &str, ours: &[i32], theirs: &[i32]) {
    if let Some(at) = ours.iter().zip(theirs).position(|(a, b)| a != b) {
        panic!("{name}: skiljer vid {at}: {} mot {}", ours[at], theirs[at]);
    }
    assert!(!ours.is_empty() && ours.len() == theirs.len(), "{name}: {} mot {}", ours.len(), theirs.len());
}

#[test]
fn exakt_som_ffmpeg() {
    std::thread::scope(|scope| {
        for (n, (rate, layout, format, more)) in [
            (44_100, "stereo", "s16p", ""), (44_100, "stereo", "s32p", ""), (48_000, "mono", "s16p", ""), (96_000, "stereo", "s32p", ""),
            (44_100, "stereo", "s16p", "-compression_level 0"), (44_100, "stereo", "s16p", "-compression_level 1"),
            (48_000, "stereo", "s16p", "-min_prediction_order 1 -max_prediction_order 30"), (48_000, "3.0", "s16p", ""), (48_000, "4.0", "s32p", ""),
            (48_000, "5.0", "s16p", ""), (48_000, "5.1", "s32p", ""), (48_000, "6.1(back)", "s16p", ""), (48_000, "7.1(wide)", "s32p", ""), (192_000, "stereo", "s32p", ""),
        ].into_iter().enumerate() {
            for container in ["matroska", "ipod", "mov"] {
                scope.spawn(move || {
                    let file = Temp::new(&format!("alac{n}.{container}"));
                    let plain = layout.trim_end_matches("(back)").trim_end_matches("(wide)");
                    let sound = source(rate, plain, 0.7).replace(&format!("c={plain}"), &format!("c={layout}"));
                    encode(&sound, &format!("-c:a alac -sample_fmt {format} {more} {} -f {container} -y {} -f null", if container == "matroska" { "" } else { "-movflags faststart" }, file.0));
                    let file = file.read();
                    let (track, packets) = demux(&file, 5000);
                    assert_eq!(track.codec, Codec::Alac);
                    let (ours, heard, damaged) = exact(&track, &packets);
                    let name = format!("{rate} {layout} {format} {more} {container}");
                    same(&name, &ours, &ints(&ffmpeg(&["-i", "pipe:0", "-f", "s32le"], &file)));
                    assert_eq!((heard, damaged), (rate, 0), "{name}");
                });
            }
        }
    });
}

/// A file with one track, as simple as it can be.
fn matroska(cookie: &[u8], rate: u32, channels: u8, packets: &[Vec<u8>]) -> Vec<u8> {
    let el = |id: &[u8], body: &[u8]| [id, &(1u64 << 56 | body.len() as u64).to_be_bytes(), body].concat();
    let audio = [el(&[0xb5], &(rate as f32).to_be_bytes()), el(&[0x9f], &[channels])].concat();
    let track = [el(&[0xd7], &[1]), el(&[0x73, 0xc5], &[1]), el(&[0x83], &[2]), el(&[0x86], b"A_ALAC"), el(&[0x63, 0xa2], cookie), el(&[0xe1], &audio)];
    let blocks: Vec<u8> = packets.iter().enumerate().flat_map(|(n, p)| el(&[0xa3], &[&[0x81, (n >> 8) as u8, n as u8, 0x80], &p[..]].concat())).collect();
    let segment = [
        el(&[0x15, 0x49, 0xa9, 0x66], &el(&[0x2a, 0xd7, 0xb1], &1_000_000u32.to_be_bytes())),
        el(&[0x16, 0x54, 0xae, 0x6b], &el(&[0xae], &track.concat())),
        el(&[0x1f, 0x43, 0xb6, 0x75], &[el(&[0xe7], &[0]), blocks].concat()),
    ];
    [el(&[0x1a, 0x45, 0xdf, 0xa3], &el(&[0x42, 0x82], b"matroska")), el(&[0x18, 0x53, 0x80, 0x67], &segment.concat())].concat()
}

struct Coder {
    depth: u32,
    length: usize,
    pace: u32,
    start: u32,
    longest: u32,
}

/// Whole multiples of `step` as ones, and the rest with `size` bits. Large numbers are written as they
/// are.
fn number(w: &mut Writer, value: u32, size: u32, step: u32, width: u32) {
    let (ones, rest) = (value / step, value % step);
    if ones >= 9 {
        w.put(0x1ff, 9);
        return w.put(value.into(), width as usize);
    }
    w.put((1 << (ones + 1)) - 2, ones as usize + 1);
    if rest == 0 { w.put(0, size as usize - 1) } else { w.put(u64::from(rest) + 1, size as usize) }
}

impl Coder {
    fn residual(&self, w: &mut Writer, random: &mut Random, count: usize, width: u32, factor: u32) {
        let (mut mean, mut odd, mut at) = (self.start, 0, 0);
        let pace = self.pace * factor / 4;
        while at < count {
            let size = ((mean >> 9) + 3).ilog2().min(self.longest);
            // Mostly small numbers, and after zeros never another zero.
            let most = [1, 2, 8, width - 1, 5][random.next() % 5].min(width - 1);
            let value = (random.next() as u32 & ((1 << most) - 1)).max(odd);
            number(w, value - odd, size, (1 << size) - 1, width);
            at += 1;
            mean = if value - odd > 0xffff { 0xffff } else {
                (i64::from(pace) * i64::from(value) + i64::from(mean) - (i64::from(pace) * i64::from(mean) >> 9)) as u32
            };
            odd = 0;
            if mean << 2 < 512 && at < count {
                let size = mean.leading_zeros() - 24 + ((mean + 16) >> 6);
                let zeros = if random.next() % 3 == 0 { random.next() % (count - at + 1) } else { random.next() % 4.min(count - at + 1) };
                number(w, zeros as u32, size, ((1 << size) - 1) & ((1 << self.longest) - 1), 16);
                at += zeros;
                (odd, mean) = (1, 0);
            }
        }
    }

    fn element(&self, w: &mut Writer, random: &mut Random, kind: u64, channels: usize, count: usize) {
        // FFmpeg refuses two uncoded channels of 32 bits.
        let plain = random.next() % 8 == 0 && (self.depth < 32 || channels == 1);
        // Two channels need one more bit, and more than 32 does not fit.
        let low = if self.depth == 32 { 1 + random.next() as u32 % 2 } else { random.next() as u32 % 2 };
        w.put(kind, 3);
        w.put(random.next() as u64, 4);
        w.put(0, 12);
        w.put((count != self.length).into(), 1);
        w.put(if plain { 0 } else { low.into() }, 2);
        w.put(plain.into(), 1);
        if count != self.length {
            w.put(count as u64, 32);
        }
        if plain {
            return (0..count * channels).for_each(|_| w.put(random.next() as u64, self.depth as usize));
        }
        w.put(random.next() as u64 % 16, 8);
        w.put(random.next() as u64 % 40, 8);
        let mut factors = Vec::new();
        for _ in 0..channels {
            w.put([0, 0, 15][random.next() % 3], 4);
            w.put(1 + random.next() as u64 % 15, 4);
            factors.push(1 + random.next() as u32 % 7);
            w.put(factors[factors.len() - 1].into(), 3);
            let weights = [0, 4, 8, 31, random.next() % 31][random.next() % 5];
            w.put(weights as u64, 5);
            (0..weights).for_each(|_| w.put((random.next() as u64 % 4000).wrapping_sub(2000), 16));
        }
        (0..count * channels).for_each(|_| w.put(random.next() as u64, 8 * low as usize));
        for factor in factors {
            self.residual(w, random, count, self.depth - 8 * low + channels as u32 - 1, factor);
        }
    }
}

#[test]
fn slumpade_ramar_som_ffmpeg() {
    let mut random = Random(4711);
    for round in 0..60 {
        let coder = Coder {
            depth: [16, 24, 20, 32][round % 4], length: [4096, 512, 100][round % 3],
            // With zero FFmpeg and Apple compute differently, and no encoder does that.
            pace: 4 + random.next() as u32 % 60, start: 1 + random.next() as u32 % 100, longest: 10 + random.next() as u32 % 5,
        };
        let layout: &[(u64, usize)] = [&[(1, 2)][..], &[(0, 1)], &[(0, 1), (1, 2), (1, 2), (3, 1)], &[(0, 1), (1, 2), (1, 2), (1, 2), (3, 1)]][round % 5 % 4];
        let channels: usize = layout.iter().map(|e| e.1).sum();
        let packets: Vec<Vec<u8>> = (0..6).map(|n| {
            let count = if n == 5 { 33 + random.next() % (coder.length - 33) } else { coder.length };
            let mut w = Writer::default();
            layout.iter().for_each(|&(kind, channels)| coder.element(&mut w, &mut random, kind, channels, count));
            w.put(7, 3);
            w.data
        }).collect();
        let mut cookie = (coder.length as u32).to_be_bytes().to_vec();
        cookie.extend([0, coder.depth as u8, coder.pace as u8, coder.start as u8, coder.longest as u8, channels as u8, 0, 255]);
        cookie.extend([0; 8]);
        cookie.extend(48_000u32.to_be_bytes());
        let file = matroska(&cookie, 48_000, channels as u8, &packets);
        let (track, packets) = demux(&file, 5000);
        let (ours, _, damaged) = exact(&track, &packets);
        let name = format!("{round}: {} bitar, {channels} kanaler, {} prov", coder.depth, coder.length);
        assert_eq!(damaged, 0, "{name}");
        same(&name, &ours, &ints(&ffmpeg(&["-i", "pipe:0", "-f", "s32le"], &file)));
    }
}

#[test]
fn trasig_data_kraschar_inte() {
    for (layout, format) in [("stereo", "s16p"), ("5.1", "s32p")] {
        let (track, packets) = demux(&encode(&source(48_000, layout, 0.4), &format!("-c:a alac -sample_fmt {format} -f matroska")), 4096);
        damage(&track, &packets, 60, 65_536);
    }
}
