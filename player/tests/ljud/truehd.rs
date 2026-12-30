//! TrueHD and MLP against FFmpeg, bit for bit. FFmpeg's encoder makes at most 5.1 and
//! uses only a part of the format; the rest comes from streams of our own.
use crate::common::ffmpeg;
use crate::orort::units;
use crate::tools::*;
use dopeplayer::audio::ac3::Speaker::{self, *};
use dopeplayer::audio::mlp::Decoder;
use dopeplayer::demux::Codec;

/// The WAV order for what is in the tests.
const ORDER: [Speaker; 9] =
    [FrontLeft, FrontRight, FrontCenter, LowFrequency, BackLeft, BackRight, BackCenter, SideLeft, SideRight];

struct Out {
    /// In WAV order.
    samples: Vec<i32>,
    channels: usize,
    rate: u32,
    decoder: Decoder,
}

fn ours(data: &[u8], chunk: usize) -> Out {
    let mut out = Out { samples: Vec::new(), channels: 0, rate: 0, decoder: Decoder::default() };
    for n in 0..=data.chunks(chunk).len() {
        out.decoder.push(data.chunks(chunk).nth(n).unwrap_or(&[]));
        while let Some(frame) = out.decoder.next_frame(n == data.chunks(chunk).len()) {
            (out.channels, out.rate) = (frame.channels, frame.rate);
            let order: Vec<usize> = ORDER.iter().flat_map(|o| frame.speakers.iter().position(|s| s == o)).collect();
            assert_eq!(order.len(), frame.channels, "{:?}", frame.speakers);
            out.samples.extend(frame.samples.chunks(frame.channels).flat_map(|f| order.iter().map(|&c| f[c]).collect::<Vec<_>>()));
        }
    }
    out
}

fn theirs(format: &str, data: &[u8]) -> Vec<i32> {
    let raw = ffmpeg(&["-max_error_rate", "1", "-f", format, "-i", "pipe:0", "-c:a", "pcm_s32le", "-f", "s32le"], data);
    ints(&raw).into_iter().map(|v| v >> 8).collect()
}

fn same(name: &str, format: &str, data: &[u8], chunk: usize) -> Out {
    let (ours, theirs) = (ours(data, chunk), theirs(format, data));
    assert_eq!(ours.decoder.damaged(), 0, "{name}");
    if let Some(at) = ours.samples.iter().zip(&theirs).position(|(a, b)| a != b) {
        panic!("{name}: skiljer i prov {} kanal {}: {} mot {}", at / ours.channels, at % ours.channels, ours.samples[at], theirs[at]);
    }
    assert!(!theirs.is_empty() && ours.samples.len() == theirs.len(), "{name}: {} mot {}", ours.samples.len(), theirs.len());
    ours
}

#[test]
fn som_ffmpeg() {
    let cases = [
        ("truehd", 48_000, "mono", "s32p", ""), ("truehd", 48_000, "stereo", "s16p", ""), ("truehd", 48_000, "5.1(side)", "s32p", ""),
        ("truehd", 96_000, "5.1(side)", "s32p", "-max_interval 128"), ("truehd", 192_000, "stereo", "s32p", ""),
        ("truehd", 44_100, "5.0(side)", "s32p", "-lpc_type cholesky"), ("truehd", 88_200, "3.0", "s32p", ""),
        ("truehd", 176_400, "2.1", "s16p", "-max_interval 8"), ("mlp", 48_000, "stereo", "s16p", ""),
        ("mlp", 48_000, "5.1", "s32p", ""), ("mlp", 96_000, "5.1", "s32p", ""), ("mlp", 44_100, "quad", "s32p", ""),
        ("mlp", 192_000, "stereo", "s32p", ""),
    ];
    for (codec, rate, layout, format, more) in cases {
        let data = encode(&source(rate, layout, 1.03), &format!("-c:a {codec} -strict -2 -sample_fmt {format} {more} -f {codec}"));
        for chunk in [777, 1 << 20] {
            let out = same(&format!("{codec} {rate} {layout}"), codec, &data, chunk);
            // The stream's own checksum over the finished sound matches too.
            assert_eq!((out.rate, out.decoder.unequal), (rate, 0), "{codec} {rate} {layout}");
        }
    }
}

/// A substream as it looks right now, in a stream of our own.
#[derive(Default, Clone)]
struct Layer {
    first: usize,
    count: usize,
    measured: bool,
    checked: bool,
    length: usize,
    steps: Vec<usize>,
    codes: Vec<(usize, usize)>,
    exact: Vec<bool>,
}

/// The remainder against a polynomial of degree eight.
fn remainder(bits: impl Iterator<Item = bool>, start: u32, polynomial: u32) -> u64 {
    bits.fold(start, |left, bit| {
        let next = left << 1 | u32::from(bit);
        if next >> 8 != 0 { next ^ polynomial } else { next }
    }).into()
}

fn bits(data: &[u8], from: usize, to: usize) -> impl Iterator<Item = bool> {
    (from..to).map(|n| data[n / 8] >> (7 - n % 8) & 1 != 0)
}

impl Layer {
    fn restart(&mut self, w: &mut Writer, random: &mut Random, second: bool) {
        w.put(3, 2);
        let from = w.bits;
        w.put(0x31ea | u64::from(second), 14);
        w.put(random.next() as u64, 16);
        for value in [self.first, self.count - 1, self.count - 1, random.next() % 10] {
            w.put(value as u64, 4);
        }
        w.put(random.next() as u64, 23);
        w.put(random.next() as u64, 19);
        w.put(self.measured.into(), 1);
        w.put(random.next() as u64, 24);
        let mut places: Vec<usize> = (0..self.count).collect();
        (0..self.count).for_each(|n| places.swap(n, random.next() % self.count));
        places.iter().for_each(|&p| w.put(p as u64, 6));
        w.put(remainder(bits(&w.data, from, w.bits), 0, 0x11d), 8);
        (self.length, self.steps, self.codes) = (8, vec![0; self.count], vec![(0, 24); self.count]);
        self.exact.clear();
    }

    fn filter(&self, w: &mut Writer, random: &mut Random, order: usize, shift: usize, recursive: bool) {
        w.put(order as u64, 4);
        if order == 0 {
            return;
        }
        let scale = random.next() % 4;
        let width = 1 + random.next() % (16 - scale).min(shift + 1);
        [(shift, 4), (width, 5), (scale, 3)].iter().for_each(|&(v, n)| w.put(v as u64, n));
        (0..order).for_each(|_| w.put(random.next() as u64, width));
        let state = recursive && random.next() % 2 == 0;
        w.put(state.into(), 1);
        if state {
            let width = random.next() % 16;
            w.put(width as u64, 4);
            w.put(random.next() as u64 % 8, 4);
            (0..order).for_each(|_| w.put(random.next() as u64, width));
        }
    }

    /// `fresh` is the first block in the frame. Filters and matrices may change only once in each.
    fn describe(&mut self, w: &mut Writer, random: &mut Random, length: usize, fresh: bool, most: usize, second: bool) {
        w.put(0, 1); // What may be changed does not change.
        w.put((length != self.length).into(), 1);
        if length != self.length {
            w.put(length as u64, 9);
            self.length = length;
        }
        let matrices = fresh && random.next() % 2 == 0;
        w.put(matrices.into(), 1);
        if matrices {
            let count = random.next() % (most + 1);
            w.put(count as u64, 4);
            self.exact = (0..count).map(|_| random.next() % 2 == 0).collect();
            for &exact in &self.exact {
                let fraction = random.next() % 15;
                w.put((random.next() % self.count) as u64, 4);
                w.put(fraction as u64, 4);
                w.put(exact.into(), 1);
                for _ in 0..self.count + if second { 0 } else { 2 } {
                    let used = random.next() % 3 != 0;
                    w.put(used.into(), 1);
                    if used {
                        w.put(random.next() as u64, fraction + 2);
                    }
                }
                if second {
                    w.put(0, 4); // The noise requires a table that we do not have.
                }
            }
        }
        let shifts = random.next() % 4 == 0;
        w.put(shifts.into(), 1);
        if shifts {
            (0..self.count).for_each(|_| w.put(random.next() as u64 % 5, 4));
        }
        let steps = random.next() % 3 == 0;
        w.put(steps.into(), 1);
        if steps {
            self.steps.fill_with(|| random.next() % 5);
            self.steps.iter().for_each(|&s| w.put(s as u64, 4));
        }
        for n in self.first..self.count {
            let change = steps || random.next() % 2 == 0;
            w.put(change.into(), 1);
            if !change {
                continue;
            }
            let filters = fresh && random.next() % 2 == 0;
            w.put(filters.into(), 1);
            let (recursive, shift) = (random.next() % 5, random.next() % 16);
            if filters {
                let order = random.next() % (9 - recursive);
                self.filter(w, random, order, shift, false);
            }
            w.put(filters.into(), 1);
            if filters {
                self.filter(w, random, recursive, shift, true);
            }
            let offset = random.next() % 2 == 0;
            w.put(offset.into(), 1);
            if offset {
                w.put(random.next() as u64, 15);
            }
            let code = random.next() % 4;
            let low = self.steps[n] + random.next() % if code > 0 { 9 } else { 16 };
            self.codes[n] = (code, low);
            w.put(code as u64, 2);
            w.put(low as u64, 5);
        }
    }

    fn block(&self, w: &mut Writer, random: &mut Random) {
        let mut body = Writer { data: Vec::new(), bits: 0 };
        for _ in 0..self.length {
            self.exact.iter().filter(|e| **e).for_each(|_| body.put(random.next() as u64, 1));
            for n in self.first..self.count {
                let (code, low) = self.codes[n];
                if code > 0 {
                    let middle = random.next() % 2 == 0;
                    body.put(middle.into(), 1);
                    if middle {
                        body.put(random.next() as u64, 3 - code);
                    } else {
                        body.put(random.next() as u64, 1);
                        body.put(1, 1 + random.next() % 7);
                    }
                }
                body.put(random.next() as u64, low.saturating_sub(self.steps[n]));
            }
        }
        if self.measured {
            w.put(16 + body.bits as u64, 16);
        }
        bits(&body.data, 0, body.bits).for_each(|b| w.put(b.into(), 1));
        if self.measured {
            w.put(random.next() as u64, 8);
        }
    }

    fn unit(&mut self, random: &mut Random, begins: bool, samples: usize, last: Option<usize>, truehd: bool) -> Vec<u8> {
        // The second kind's mark exists only in TrueHD, and is required for more than six channels.
        let second = truehd && self.count != 6;
        let mut w = Writer { data: Vec::new(), bits: 0 };
        let mut left = samples;
        while left > 0 {
            let fresh = left == samples;
            let length = if left >= 16 && random.next() % 2 == 0 { 8 + random.next() % (left - 15) } else { left };
            if fresh && begins {
                self.restart(&mut w, random, second);
                self.describe(&mut w, random, length, true, if truehd { 8 } else { 6 }, second);
            } else if length != self.length || random.next() % 2 == 0 {
                w.put(2, 2);
                self.describe(&mut w, random, length, fresh, if truehd { 8 } else { 6 }, second);
            } else {
                w.put(0, 1);
            }
            self.block(&mut w, random);
            left -= length;
            w.put((left == 0).into(), 1);
        }
        w.put(0, w.bits.next_multiple_of(16) - w.bits);
        if let Some(short) = last {
            w.put(0xd234, 16);
            w.put(if truehd { 0x2000 | short as u64 } else { 0xd234 }, 16);
        }
        if self.checked {
            let parity = w.data.iter().fold(0xa9, |p, b| p ^ b);
            let crc = remainder(bits(&w.data, 0, w.bits), 0xa2, 0x163);
            w.put(parity.into(), 8);
            w.put(crc, 8);
        }
        w.data
    }
}

/// A stream with random content. `ends` is how many channels each substream is enough for.
fn built(random: &mut Random, truehd: bool, doubled: usize, ends: &[usize], places: [u16; 2], units: usize) -> Vec<u8> {
    let samples = 40 << doubled;
    let mut layers: Vec<Layer> = ends.iter().enumerate().map(|(n, &count)| {
        // A substream can build on the previous ones, or have everything itself.
        let first = if n > 0 && random.next() % 4 != 0 { ends[n - 1] } else { 0 };
        Layer { first, count, checked: random.next() % 2 == 0, measured: random.next() % 2 == 0, ..Layer::default() }
    }).collect();
    let mut out = Vec::new();
    for n in 0..units {
        let begins = n % 16 == 0;
        let last = (n + 1 == units).then(|| if truehd { random.next() % samples } else { 0 });
        let parts: Vec<Vec<u8>> = layers.iter_mut().map(|l| l.unit(random, begins, samples, last, truehd)).collect();
        let mut head = Vec::new();
        if begins {
            head.extend([0xf8, 0x72, 0x6f, if truehd { 0xba } else { 0xbb }]);
            if truehd {
                head.extend((u32::from(doubled as u8) << 28 | u32::from(places[0]) << 15 | u32::from(places[1])).to_be_bytes());
            } else {
                head.extend([0x2f, (doubled as u8) << 4 | 0xf, 0, places[0] as u8]);
            }
            let info = [0x10, 0x14, 0x3c, 0x7c][ends.len().min(3)];
            head.extend([0xb7, 0x52, 0, 0, 0, 0, 0x8c, 0x7f, (ends.len() as u8) << 4, info]);
            head.resize(24, 0);
            let crc = head.iter().fold(0u16, |crc, &b| {
                (0..8).fold(crc ^ u16::from(b) << 8, |c, _| c << 1 ^ if c >> 15 != 0 { 0x2d } else { 0 })
            });
            head.extend([0, 0]);
            head.extend(crc.to_be_bytes());
        }
        let mut list = Vec::new();
        let mut end = 0;
        for (part, layer) in parts.iter().zip(&layers) {
            end += part.len() / 2;
            let extra = truehd && random.next() % 3 == 0;
            let entry = end as u16 | u16::from(extra) << 15 | u16::from(!begins) << 14 | u16::from(layer.checked) << 13;
            list.extend(entry.to_be_bytes());
            if extra {
                list.extend([random.next() as u8, random.next() as u8]);
            }
        }
        let size = (4 + head.len() + list.len()) / 2 + end;
        assert!(size < 4096);
        let time = ((n * samples) as u16).to_be_bytes();
        let parity = [size as u8, (size >> 8) as u8, time[0], time[1]].iter().chain(&list).fold(0, |p, b| p ^ b);
        out.extend([(parity >> 4 ^ parity ^ 0xf) << 4 | (size >> 8) as u8, size as u8]);
        out.extend(time);
        out.extend(head);
        out.extend(list);
        out.extend(parts.concat());
    }
    out
}

#[test]
fn slumpade_strommar() {
    let mut random = Random(2024);
    for round in 0..120 {
        let doubled = [0, 0, 1, 2][round % 4];
        let (name, truehd, ends, places): (_, _, &[usize], _) = match round % 8 {
            0 => ("stereo", true, &[2], [1, 1]),
            1 => ("5.1", true, &[2, 6], [0xf, 0xf]),
            2 if round % 16 < 8 => ("7.1", true, &[2, 6, 8], [0xf, 0x4f]),
            2 | 3 => ("5.1 och 7.1 utan mellansteg", true, &[2, 6, 8], [0xf, 0x4f]),
            4 => ("7.1", true, &[2, 6, 8], [0xf, 0x4f]),
            5 => ("6.1", true, &[2, 6, 7], [0xf, 0x8f]),
            6 => ("mlp stereo", false, &[2], [1, 1]),
            _ => ("mlp 5.1", false, &[2, 6], [12, 0]),
        };
        let data = built(&mut random, truehd, if ends.len() == 3 { doubled.min(1) } else { doubled }, ends, places, 50);
        let out = same(&format!("{round}: {name}"), if truehd { "truehd" } else { "mlp" }, &data, 3000);
        assert_eq!(out.channels, *ends.last().unwrap());
    }
}

/// Blu-ray has ordinary AC-3 between the frames, for those who cannot handle TrueHD.
#[test]
fn blandat_med_ac3() {
    let source = source(48_000, "5.1(side)", 1.0);
    let data = encode(&source, "-c:a truehd -strict -2 -f truehd");
    let dolby = encode(&source, "-c:a ac3 -b:a 640k -f ac3");
    let mut others = dolby.chunks(2560);
    let mixed: Vec<u8> = units(&data).into_iter().enumerate().flat_map(|(n, unit)| {
        // Equal amounts of time from both: 1536 samples against 40.
        let other = if n % 38 == 0 { others.next().unwrap_or(&[]) } else { &[] };
        [other, &unit].concat()
    }).collect();
    assert!(mixed.len() > data.len() + 50_000);
    let whole = ours(&data, 1 << 20);
    for chunk in [100, 4000, 1 << 20] {
        let out = ours(&mixed, chunk);
        assert!(out.samples == whole.samples && out.decoder.damaged() == 0);
    }
}

/// From different places in the stream: silent or exactly right, and right within a couple of hundredths.
#[test]
fn borja_var_som_helst() {
    let data = encode(&source(48_000, "5.1(side)", 1.0), "-c:a truehd -strict -2 -f truehd");
    let whole = ours(&data, 1 << 20).samples;
    let mut random = Random(5);
    for _ in 0..40 {
        let from = random.next() % (data.len() / 2);
        let out = ours(&data[from..], 5000);
        assert!(whole.ends_with(&out.samples) && out.samples.len() > whole.len() / 3, "{from}");
        // A piece missing in the middle.
        let (at, size) = (data.len() / 2 + random.next() % 1000, 1 + random.next() % 9000);
        let out = ours(&[&data[..at], &data[at + size..]].concat(), 5000);
        let wrong = out.samples.chunks(6).zip(whole.chunks(6)).take_while(|(a, b)| a == b).count();
        let after = out.samples.iter().rev().zip(whole.iter().rev()).take_while(|(a, b)| a == b).count() / 6;
        assert!(out.decoder.damaged() > 0 && wrong + after > 45_000, "{wrong} {after}");
    }
}

#[test]
fn skadad_truehd() {
    let mut random = Random(31);
    for args in ["-c:a truehd -strict -2 -f matroska", "-c:a truehd -strict -2 -f mpegts"] {
        let (track, packets) = demux(&encode(&source(48_000, "5.1(side)", 0.5), args), 4096);
        assert_eq!(track.codec, Codec::TrueHd);
        damage(&track, &packets, 60, 40 * 200);
    }
    // Streams of our own have more that can go wrong, and half of them lack checksums that reveal it.
    for round in 0..300 {
        let ends: &[usize] = [&[2][..], &[2, 6], &[2, 6, 8]][round % 3];
        let mut data = built(&mut random, true, round % 2, ends, [0xf, 0x4f], 40);
        for _ in 0..1 + random.next() % 30 {
            let at = random.next() % data.len();
            data[at] = random.next() as u8;
        }
        let mut decoder = Decoder::default();
        let mut count = 0;
        for part in data.chunks(1 + random.next() % 3000) {
            decoder.push(part);
            while let Some(frame) = decoder.next_frame(false) {
                count += frame.samples.len() / frame.channels;
            }
        }
        assert!(count <= data.len() * 8, "{count}");
    }
}

/// How fast it goes. Run by hand.
#[test]
#[ignore]
fn fart() {
    for (rate, layout) in [(48_000, "5.1(side)"), (96_000, "5.1(side)"), (192_000, "stereo")] {
        let data = encode(&source(rate, layout, 20.0), "-c:a truehd -strict -2 -sample_fmt s32p -f truehd");
        let start = std::time::Instant::now();
        let mut decoder = Decoder::default();
        for part in data.chunks(4096) {
            decoder.push(part);
            while decoder.next_frame(false).is_some() {}
        }
        println!("{rate} {layout}: {:.0} gånger verklig tid, {} kbit/s", 20.0 / start.elapsed().as_secs_f64(), data.len() / 2500);
    }
}
