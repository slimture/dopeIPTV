//! Windows Media Audio Lossless against FFmpeg, bit by bit. FFmpeg cannot encode
//! the format, so the streams are written here with random filters and random residuals.
use super::wmapro::facit;
use super::{random, tid};
use dopeplayer::audio::wmalossless::Decoder;
use std::time::Duration;

const BLOCK: usize = 8192;
const WIDTH: u32 = 17;

#[derive(Clone, Copy)]
struct Kind {
    channels: usize,
    rate: u32,
    halvings: u32,
    depth: u32,
    /// More flags: 0x80 and 0x100.
    flags: u16,
}

impl Kind {
    fn private(&self) -> Vec<u8> {
        let mask: u32 = [4, 3, 7, 0x33, 0x37, 0x3f, 0x13f, 0x63f][self.channels - 1];
        let flags = self.flags | (self.halvings as u16) << 3;
        let depth = (self.depth as u16).to_le_bytes();
        [
            &[0x63, 1, self.channels as u8, 0][..], &self.rate.to_le_bytes(), &100_000u32.to_le_bytes(), &(BLOCK as u16).to_le_bytes(),
            &depth, &[18, 0], &depth, &mask.to_le_bytes(), &[0; 8], &flags.to_le_bytes(), &[0; 2],
        ]
        .concat()
    }

    fn frame(&self) -> usize {
        if self.rate > 48_000 { 4096 } else if self.rate > 22_050 { 2048 } else { 1024 }
    }
}

#[derive(Default)]
struct Writer(Vec<bool>);

impl Writer {
    fn put(&mut self, value: u32, size: u32) {
        self.0.extend((0..size).rev().map(|n| value >> n & 1 != 0));
    }
}

/// Writes frames. `loud` is how large the residuals are.
struct Source<'a> {
    kind: Kind,
    next: &'a mut dyn FnMut(usize) -> usize,
    loud: usize,
    pace: u32,
    mixed: bool,
    averages: [u64; 8],
    started: bool,
}

impl Source<'_> {
    fn pick(&mut self, below: usize) -> u32 {
        (self.next)(below) as u32
    }

    fn frame(&mut self) -> Writer {
        let mut out = Writer::default();
        let Kind { channels, halvings, .. } = self.kind;
        let frame = self.kind.frame();
        let shortest = frame >> halvings;
        // How the frame is split. All channels the same, as in all real files.
        let same = self.pick(2);
        out.put(same, 1);
        let mut lengths = Vec::new();
        let mut left = frame;
        while left > 0 {
            let length = if left == shortest || self.pick(3) == 0 { left } else { (1 + self.pick(left / shortest) as usize) * shortest };
            if halvings > 0 && same == 0 && channels > 1 && left != shortest {
                out.put((1 << channels) - 1, channels as u32);
            }
            if left != shortest {
                out.put((length / shortest) as u32 - 1, halvings);
            }
            left -= length;
            lengths.push(length);
        }
        if self.kind.flags & 0x80 != 0 {
            let dimmed = self.pick(256);
            out.put(dimmed, 8);
        }
        // The end can be cut. The start too, but FFmpeg does not do that.
        if self.pick(6) == 0 {
            let cut = self.pick(frame / 2);
            out.put(0b101, 3);
            out.put(cut, frame.ilog2() + 1);
        } else {
            out.put(0, 1);
        }
        for length in lengths {
            self.tile(&mut out, length);
        }
        out
    }

    fn tile(&mut self, out: &mut Writer, length: usize) {
        let Kind { channels, depth, flags, .. } = self.kind;
        let start = !self.started || self.pick(6) == 0;
        out.put(start.into(), 1);
        if start {
            self.start(out);
            self.started = true;
        }
        let raw = self.pick(12) == 0;
        out.put(raw.into(), 1);
        let padding = if self.pick(5) == 0 { self.pick(8) } else { 0 };
        if raw {
            out.put(u32::from(padding > 0), 1);
            out.put(padding, if padding > 0 { 5 } else { 0 });
            for _ in 0..length * channels {
                let value = self.pick(1 << (depth - padding));
                out.put(value, depth - padding);
            }
            return;
        }
        let coded: Vec<bool> = (0..channels).map(|_| self.pick(8) > 0).collect();
        coded.iter().for_each(|&c| out.put(c.into(), 1));
        out.put(0, u32::from(flags & 0x100 != 0));
        out.put(u32::from(padding > 0), 1);
        out.put(padding, if padding > 0 { 5 } else { 0 });
        for c in (0..channels).filter(|&c| coded[c]) {
            let sudden = self.pick(4) == 0;
            out.put(sudden.into(), 1);
            if sudden {
                let place = self.pick(length);
                out.put(place, length.ilog2());
            }
            let mut left = length;
            if start {
                let mean = self.pick(2 * self.loud + 1);
                self.averages[c] = u64::from(mean) << (self.pace + 1);
                out.put(mean, depth);
                let first = self.pick(200);
                out.put(first, depth + u32::from(self.mixed));
                left -= 1;
            }
            for _ in 0..left {
                // Usually small, and now and then a very large one.
                let most = if self.pick(2000) == 0 { self.loud * 200 } else { self.loud };
                let number = self.pick(2 * most + 1).min(self.pick(2 * most + 1));
                self.number(out, number, c);
            }
        }
    }

    fn number(&mut self, out: &mut Writer, number: u32, c: usize) {
        let mean = (self.averages[c] + (1 << self.pace)) >> (self.pace + 1);
        let wide = mean.max(1).next_power_of_two().ilog2();
        let high = number >> wide;
        if high < 32 {
            (0..high).for_each(|_| out.put(1, 1));
            out.put(0, 1);
        } else {
            let size = 32 - (high - 32).max(1).leading_zeros();
            out.put(u32::MAX, 32);
            out.put(0, 1);
            out.put(size - 1, 5);
            out.put(high - 32, size);
        }
        out.put(number & ((1 << wide) - 1), wide);
        self.averages[c] = self.averages[c] + u64::from(number) - (self.averages[c] >> self.pace);
    }

    fn start(&mut self, out: &mut Writer) {
        let channels = self.kind.channels;
        let [echo, mixed, across] = std::array::from_fn(|_| self.pick(2) == 0);
        self.mixed = mixed;
        out.put(0, 1);
        [echo, mixed, across].iter().for_each(|&f| out.put(f.into(), 1));
        if echo {
            let order = 1 + self.pick(3);
            let shift = 5 + self.pick(3);
            out.put(order - 1, 4);
            out.put(shift, 4);
            for _ in 0..order {
                // Together less than one, otherwise the audio grows.
                let value = self.pick((1 << shift) / order as usize);
                out.put(value, shift);
            }
        }
        if across {
            let order = 1 + self.pick(4);
            let shift = 6 + self.pick(9);
            out.put(order - 1, 4);
            out.put(shift, 4);
            let told = self.pick(3) == 0;
            out.put(told.into(), 1);
            if told {
                let wide = self.pick(shift as usize);
                out.put(wide, 32 - shift.leading_zeros());
                for _ in 0..channels * channels * 2 * order as usize + channels * (channels - 1) / 2 {
                    let value = self.pick(4 << wide);
                    out.put(value, wide + 2);
                }
            }
        }
        let told = self.pick(3) == 0;
        out.put(told.into(), 1);
        for _ in 0..channels {
            let count = 1 + self.pick(3);
            let filters: Vec<(u32, u32)> = (0..count).map(|_| (if self.pick(4) == 0 { 8 } else { 16 + 16 * self.pick(16) }, 8 + self.pick(6))).collect();
            out.put(count - 1, 3);
            filters.iter().for_each(|f| out.put(f.0 / 8 - 1, 7));
            filters.iter().for_each(|f| out.put(f.1, 4));
            for (order, shift) in filters.into_iter().filter(|_| told) {
                let count = 1 + self.pick(order as usize);
                let wide = self.pick(shift as usize);
                out.put(count - 1, order.next_power_of_two().ilog2());
                out.put(wide, 32 - shift.leading_zeros());
                for _ in 0..count {
                    let value = self.pick(4 << wide);
                    out.put(value, wide + 2);
                }
            }
        }
        self.pace = 3 + self.pick(5);
        out.put(self.pace, 3);
        let step = if self.pick(4) == 0 { self.pick(4) } else { 0 };
        out.put(step, 8);
        self.averages = [0; 8];
    }
}

/// Puts the frames one after another in packets of equal length.
fn packets(frames: Vec<Writer>) -> Vec<Vec<u8>> {
    let room = BLOCK * 8 - 6 - WIDTH as usize;
    let count = frames.len();
    let (mut bits, mut starts) = (Vec::new(), Vec::new());
    for (n, frame) in frames.into_iter().enumerate() {
        starts.push(bits.len());
        bits.extend(frame.0);
        // One more frame in the same packet, if there is room for it.
        let more = n + 1 < count && !(bits.len() + 1).is_multiple_of(room);
        bits.push(more);
    }
    let ends = bits.len();
    bits.resize(ends.next_multiple_of(room), false);
    let parts = bits.chunks(room).enumerate().map(|(n, part)| {
        let from = n * room;
        // This much of the packet belongs to a frame that started earlier.
        // Without a new frame it is the whole packet, as in real files.
        let next = starts.iter().copied().find(|&s| s >= from).unwrap_or(from + BLOCK * 8);
        let mut out = Writer::default();
        out.put(n as u32 & 15, 4);
        out.put(2, 2);
        out.put((next - from).min((1 << WIDTH) - 1) as u32, WIDTH);
        out.0.extend(part);
        out.0.chunks(8).map(|b| b.iter().fold(0, |v, &b| v << 1 | u8::from(b))).collect()
    });
    parts.collect()
}

fn stream(kind: Kind, frames: usize, seed: u64) -> Vec<Vec<u8>> {
    let mut next = random(seed);
    let loud = [3, 60, 3000][next(3)];
    let mut source = Source { kind, next: &mut next, loud, pace: 0, mixed: false, averages: [0; 8], started: false };
    packets((0..frames).map(|_| source.frame()).collect())
}

const KINDS: [Kind; 8] = [
    Kind { channels: 1, rate: 44_100, halvings: 0, depth: 16, flags: 0 },
    Kind { channels: 2, rate: 44_100, halvings: 4, depth: 16, flags: 0 },
    Kind { channels: 2, rate: 48_000, halvings: 4, depth: 24, flags: 0x100 },
    Kind { channels: 2, rate: 96_000, halvings: 2, depth: 24, flags: 0x180 },
    Kind { channels: 3, rate: 48_000, halvings: 3, depth: 16, flags: 0x80 },
    Kind { channels: 1, rate: 22_050, halvings: 1, depth: 24, flags: 0x100 },
    Kind { channels: 6, rate: 48_000, halvings: 1, depth: 24, flags: 0x100 },
    Kind { channels: 8, rate: 48_000, halvings: 0, depth: 16, flags: 0 },
];

#[test]
fn slumpade_strommar() {
    for (n, kind) in KINDS.into_iter().enumerate() {
        let (mut samples, mut count) = (0, 0);
        for seed in 0..12 {
            let packets = stream(kind, 12, seed * 100 + n as u64);
            let (facit, log) = facit(&kind.private(), kind.rate, &packets);
            let mut decoder = Decoder::new(&kind.private()).unwrap();
            let ours: Vec<f32> = packets.iter().flat_map(|p| decoder.decode(p)).collect();
            let same = ours.iter().zip(&facit).take_while(|(a, b)| a == b).count();
            assert_eq!((same, decoder.damaged), (facit.len(), 0), "{n} {seed}: vi har {}, ram {}\n{log:.600}", ours.len(), same / kind.channels / kind.frame());
            assert_eq!(ours.len(), facit.len(), "{n} {seed}");
            samples += ours.len();
            count += packets.len();
        }
        println!("{} kanaler, {} Hz, {} bitar: {samples} punkter i {count} paket bit för bit lika", kind.channels, kind.rate, kind.depth);
    }
}

/// After a seek it is silent until the next restart, and then right.
#[test]
fn efter_ett_hopp() {
    for (n, kind) in KINDS.into_iter().enumerate() {
        let packets = stream(kind, 400, n as u64 + 900);
        let middle = packets.len() / 2;
        let mut decoder = Decoder::new(&kind.private()).unwrap();
        let _ = packets[..middle].iter().flat_map(|p| decoder.decode(p)).count();
        let whole: Vec<f32> = packets[middle..].iter().flat_map(|p| decoder.decode(p)).collect();
        let mut decoder = Decoder::new(&kind.private()).unwrap();
        packets[..3].iter().for_each(|p| drop(decoder.decode(p)));
        decoder.reset();
        let ours: Vec<f32> = packets[middle..].iter().flat_map(|p| decoder.decode(p)).collect();
        // The frame that started in an earlier packet is not included.
        let tail = &whole[whole.len() - ours.len()..];
        let wrong = ours.chunks(kind.channels).zip(tail.chunks(kind.channels)).rposition(|(a, b)| a != b).map_or(0, |at| at + 1);
        let quiet = ours[..wrong * kind.channels].iter().filter(|v| **v != 0.0).count();
        println!("{n}: {} paket, rätt efter {wrong} av {} punkter", packets.len(), ours.len() / kind.channels);
        assert!(decoder.damaged == 0 && wrong < ours.len() / kind.channels / 2, "{} skadade", decoder.damaged);
        // Tiles without prediction are heard anyway.
        assert!(quiet <= wrong * kind.channels / 3, "{quiet} av {wrong}");
    }
}

#[test]
fn skadade_paket() {
    let (mut damaged, mut refused, mut longest) = (0, 0, Duration::ZERO);
    let mut next = random(0x1234_5678);
    for (seed, kind) in KINDS.into_iter().enumerate() {
        let packets = stream(kind, 20, seed as u64 + 50);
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
                assert!(pcm.len() <= (1 << 23), "{} punkter", pcm.len());
                assert!(pcm.iter().all(|v| v.abs() <= 1.0), "för starkt");
            }
            damaged += decoder.damaged;
        }
    }
    println!("{refused} beskrivningar avvisade, {damaged} skadade, högst {longest:?} per paket");
    assert!(damaged > 1000 && (cfg!(debug_assertions) || longest < Duration::from_millis(1000)));
}

#[test]
fn farten() {
    for kind in [&KINDS[1], &KINDS[2], &KINDS[6]] {
        let packets = stream(*kind, 200, 3);
        let mut decoder = Decoder::new(&kind.private()).unwrap();
        let start = tid::busy();
        let samples: usize = packets.iter().map(|p| decoder.decode(p).len()).sum();
        let seconds = samples as f64 / kind.channels as f64 / f64::from(kind.rate);
        let each = (tid::busy() - start).as_secs_f64() * 1000.0 / seconds;
        println!("WMA Lossless, {} kanaler, {} bitar: {each:.2} ms räknetid per sekund", kind.channels, kind.depth);
        assert!(cfg!(debug_assertions) || each < 150.0);
    }
}
