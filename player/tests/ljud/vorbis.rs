//! Vorbis against FFmpeg's own decoder. Both compute with floating point. FFmpeg has to use
//! its ordinary C code: the shortcuts for ARM do not compute the same way (seen on an M1 Pro).
use crate::common::ffmpeg;
use crate::tools::*;
use dopeplayer::audio::{layout, vorbis::Decoder};

/// Writes bits with the least significant first.
#[derive(Default)]
struct Bits {
    data: Vec<u8>,
    count: usize,
}

impl Bits {
    fn put(&mut self, value: usize, size: usize) {
        for n in 0..size {
            if self.count.is_multiple_of(8) {
                self.data.push(0);
            }
            *self.data.last_mut().unwrap() |= ((value >> n & 1) as u8) << (self.count % 8);
            self.count += 1;
        }
    }

    /// Numbers without a minus sign or with one, as the codebooks have them.
    fn float(&mut self, value: f64) {
        let mantissa = (value.abs() * 1024.0).round() as usize;
        self.put(mantissa, 21);
        self.put(788 - 10, 10);
        self.put(usize::from(value < 0.0), 1);
    }
}

fn alike(file: &[u8]) -> (Vec<f32>, Vec<f32>) {
    let theirs = floats(&ffmpeg(&["-cpuflags", "0", "-flags2", "skip_manual", "-c:a", "vorbis", "-i", "pipe:0", "-f", "f32le"], file));
    let (track, packets) = demux(file, 4000);
    let mut decoder = Decoder::new(&track.private).unwrap();
    let mut ours = Vec::new();
    for packet in &packets {
        if let Some((format, sound)) = decoder.decode(&packet.data) {
            let order = layout::order(decoder.speakers());
            ours.extend(sound.chunks(format.channels).flat_map(|f| order.iter().map(|&c| f[c]).collect::<Vec<_>>()));
        }
    }
    assert_eq!(decoder.damaged, 0);
    // FFmpeg also plays the start of the first block, which is not heard in anyone else's.
    let extra = theirs.len() - ours.len();
    (ours, theirs[extra..].to_vec())
}

#[test]
fn som_ffmpeg() {
    std::thread::scope(|scope| {
        for (rate, layout, args) in [
            (44_100, "stereo", "libvorbis -q:a 4"), (44_100, "stereo", "libvorbis -q:a -1"),
            (48_000, "stereo", "libvorbis -q:a 10"), (48_000, "mono", "libvorbis -q:a 3"),
            (8000, "mono", "libvorbis -q:a 2"), (11_025, "stereo", "libvorbis -q:a 2"),
            (22_050, "stereo", "libvorbis -q:a 5"), (32_000, "stereo", "libvorbis -q:a 6"),
            (96_000, "stereo", "libvorbis -q:a 5"),
            (48_000, "3.0", "libvorbis -q:a 4"), (48_000, "quad", "libvorbis -q:a 4"), (48_000, "5.0", "libvorbis -q:a 4"),
            (48_000, "5.1", "libvorbis -q:a 4"), (48_000, "6.1", "libvorbis -q:a 4"), (48_000, "7.1", "libvorbis -q:a 4"),
            (44_100, "stereo", "vorbis -strict -2 -b:a 128k"),
        ] {
            scope.spawn(move || {
                let file = encode(&source(rate, layout, 2.0), &format!("-c:a {args} -f matroska"));
                let (ours, theirs) = alike(&file);
                let worst = worst(&ours, &theirs);
                println!("{rate} {layout} {args}: {worst:e} av {} {}", ours.len(), theirs.len());
                assert!(worst < 2e-6, "{rate} {layout} {args}: {worst:e}");
            });
        }
    });
}

#[derive(Clone, Copy, PartialEq)]
enum Values {
    None,
    /// Between -1 and 1.
    Around,
    /// Growing, like the frequencies in a filter.
    Rising,
}

/// A random complete tree, so that all bits can be read as some code.
/// The vectors are computed from few numbers, or are listed if `listed`.
fn book(w: &mut Bits, random: &mut Random, entries: usize, dimensions: usize, values: Values, listed: bool) {
    w.put(0x564342, 24);
    w.put(dimensions, 16);
    let unused = if entries > 1 && random.next().is_multiple_of(2) { random.next() % 4 } else { 0 };
    w.put(entries + unused, 24);
    let mut lengths = vec![0usize];
    while lengths.len() < entries {
        // Sometimes very skewed, so that the codes get long.
        let deepest = lengths.iter().position(|l| l == lengths.iter().max().unwrap()).unwrap();
        let at = if random.next().is_multiple_of(2) { deepest } else { random.next() % lengths.len() };
        if lengths[at] < 25 {
            let length = lengths.remove(at) + 1;
            lengths.extend([length; 2]);
        }
    }
    if entries == 1 {
        lengths[0] = 1;
    }
    if unused == 0 && random.next().is_multiple_of(2) {
        lengths.sort_unstable();
        w.put(1, 1);
        w.put(lengths[0] - 1, 5);
        let (mut at, mut length) = (0, lengths[0]);
        while at < entries {
            let count = lengths.iter().filter(|l| **l == length).count();
            w.put(count, (entries - at).ilog2() as usize + 1);
            (at, length) = (at + count, length + 1);
        }
    } else {
        w.put(0, 1);
        w.put(usize::from(unused > 0), 1);
        for n in 0..entries + unused {
            if unused > 0 {
                w.put(usize::from(n >= unused), 1);
            }
            if n >= unused {
                w.put(lengths[n - unused] - 1, 5);
            }
        }
    }
    if values == Values::None {
        w.put(0, 4);
        return;
    }
    let size = 2 + random.next() % 4;
    let highest = ((1 << size) - 1) as f64;
    let (lowest, step) = if values == Values::Around { (-1.0, 2.0 / highest) } else { (0.125, 0.25 / highest) };
    let total = entries + unused;
    let count = (1..).take_while(|r: &usize| r.pow(dimensions as u32) <= total).last().unwrap();
    let mut numbers: Vec<usize> = (0..count).map(|_| random.next() % (1 << size)).collect();
    if listed {
        let places = (0..total).flat_map(|n| (0..dimensions as u32).map(move |i| n / count.pow(i) % count));
        numbers = places.map(|n| numbers[n]).collect();
    }
    w.put(1 + usize::from(listed), 4);
    w.float(lowest);
    w.float(step);
    w.put(size - 1, 4);
    w.put(usize::from(values == Values::Rising), 1);
    numbers.iter().for_each(|&n| w.put(n, size));
}

#[derive(Clone)]
struct Stream {
    headers: [Vec<u8>; 3],
    packets: Vec<Vec<u8>>,
    /// Samples out after each packet.
    ends: Vec<usize>,
}

/// Random codebooks, floor curves of both kinds, all three kinds of residues and
/// several parts per packet. The sound itself is random bits.
fn odd_stream(random: &mut Random, filters: bool, listed: bool) -> Stream {
    let channels = 1 + random.next() % 6;
    let short = 6 + random.next() % 4;
    let sizes = [short, short + random.next() % 4];
    let mut w = Bits::default();
    b"\x01vorbis".iter().for_each(|&b| w.put(b as usize, 8));
    w.put(0, 32);
    w.put(channels, 8);
    w.put(48_000, 32);
    (0..3).for_each(|_| w.put(0, 32));
    w.put(sizes[0], 4);
    w.put(sizes[1], 4);
    w.put(1, 1);
    let first = w.data;

    let mut w = Bits::default();
    b"\x05vorbis".iter().for_each(|&b| w.put(b as usize, 8));
    // Books 0 to 3 are numbers, 4 to 7 shapes, 8 frequencies and 9 classes.
    w.put(9, 8);
    for entries in [2, 13, 40, 60] {
        book(&mut w, random, entries, 1, Values::None, listed);
    }
    let dimensions = [1, 2, 4, 8];
    for d in dimensions {
        let entries = 20 + random.next() % 200;
        book(&mut w, random, entries, d, Values::Around, listed);
    }
    book(&mut w, random, 60, 2, Values::Rising, listed);
    let (classes, each) = (2 + random.next() % 4, 1 + random.next() % 3);
    book(&mut w, random, classes.pow(each as u32), each, Values::None, listed);
    w.put(0, 6);
    w.put(0, 16);

    w.put(1, 6);
    for n in 0..2 {
        if n == 0 && filters {
            w.put(0, 16);
            w.put(3 + random.next() % 10, 8);
            w.put(48_000, 16);
            w.put(100 + random.next() % 200, 16);
            w.put(6, 6);
            w.put(20 + random.next() % 30, 8);
            // Only number 7 of the eight possible lacks a book.
            w.put(6, 4);
            (0..7).for_each(|_| w.put(8, 8));
            continue;
        }
        w.put(1, 16);
        let parts = 1 + random.next() % 6;
        w.put(parts, 5);
        let list: Vec<usize> = (0..parts).map(|_| random.next() % 3).collect();
        list.iter().for_each(|&c| w.put(c, 4));
        let mut points = Vec::new();
        for _ in 0..=*list.iter().max().unwrap() {
            let (size, choice) = (1 + random.next() % 5, random.next() % 3);
            points.push(size);
            w.put(size - 1, 3);
            w.put(choice, 2);
            if choice > 0 {
                w.put(random.next() % 4, 8);
            }
            (0..1 << choice).for_each(|_| w.put(random.next() % 5, 8));
        }
        // Step 3 has 86 heights in seven bits, so chance would give heights that do not exist.
        w.put([0, 1, 3][random.next() % 3], 2);
        // Points outside short blocks make FFmpeg slope the line wrong.
        w.put(sizes[0] - 1, 4);
        let mut taken = std::collections::BTreeSet::from([0]);
        for _ in 0..list.iter().map(|&c| points[c]).sum::<usize>() {
            let mut place = random.next() % (1 << (sizes[0] - 1));
            while !taken.insert(place) {
                place = (place + 1) % (1 << (sizes[0] - 1));
            }
            w.put(place, sizes[0] - 1);
        }
    }
    w.put(2, 6);
    for kind in 0..3 {
        w.put(kind, 16);
        let begin = random.next() % 20;
        w.put(begin, 24);
        w.put(begin + random.next() % ((1 << (sizes[0] - 1)) - begin), 24);
        w.put(8 * (1 + random.next() % 4) - 1, 24);
        w.put(classes - 1, 6);
        w.put(9, 8);
        let rounds: Vec<usize> = (0..classes).map(|_| random.next() & random.next() & 255).collect();
        for r in &rounds {
            w.put(r & 7, 3);
            w.put(usize::from(r >> 3 > 0), 1);
            if r >> 3 > 0 {
                w.put(r >> 3, 5);
            }
        }
        for _ in 0..rounds.iter().map(|r| r.count_ones()).sum::<u32>() {
            w.put(4 + random.next() % 4, 8);
        }
    }
    let width = |n: usize| (usize::BITS - n.leading_zeros()) as usize;
    w.put(3, 6);
    for _ in 0..4 {
        w.put(0, 16);
        let parts = 1 + random.next() % 3;
        w.put(usize::from(parts > 1), 1);
        if parts > 1 {
            w.put(parts - 1, 4);
        }
        // Each channel in at most one pair. Otherwise FFmpeg does not follow the order in 4.3.3.
        let pairs = random.next() % (channels / 2 + 1);
        w.put(usize::from(pairs > 0), 1);
        if pairs > 0 {
            w.put(pairs - 1, 8);
            let (first, swap) = (random.next() % channels, random.next() % 2);
            for n in 0..2 * pairs {
                w.put((first + (n ^ swap)) % channels, width(channels - 1));
            }
        }
        w.put(0, 2);
        if parts > 1 {
            (0..channels).for_each(|_| w.put(random.next() % parts, 4));
        }
        for _ in 0..parts {
            w.put(0, 8);
            w.put(random.next() % 2, 8);
            w.put(random.next() % 3, 8);
        }
    }
    w.put(4, 6);
    let modes: Vec<bool> = (0..5).map(|n| n % 2 == 1).collect();
    for &long in &modes {
        w.put(long.into(), 1);
        w.put(0, 32);
        w.put(random.next() % 4, 8);
    }
    w.put(1, 1);

    let headers = [first, [&b"\x03vorbis"[..], &[0; 8], &[1]].concat(), w.data];
    let mut decoder = Decoder::new(&laced(&headers)).unwrap();
    let picks: Vec<usize> = (0..60).map(|_| random.next() % modes.len()).collect();
    let long = |n: usize| modes[picks[n.min(picks.len() - 1)]];
    let (mut packets, mut ends) = (Vec::new(), Vec::new());
    for n in 0..picks.len() {
        let mut tries = 0;
        let packet = loop {
            let mut p = Bits::default();
            p.put(0, 1);
            p.put(picks[n], 3);
            if long(n) {
                p.put(long(n.saturating_sub(1)).into(), 1);
                p.put(long(n + 1).into(), 1);
            }
            // If no attempt works the packet is left silent, with only zeros.
            tries += 1;
            let sound = if tries < 40 { u32::MAX } else { 0 };
            p.data.extend((0..3000).flat_map(|_| (random.next() as u32 & sound).to_le_bytes()));
            // Chance can point to a book that does not exist, or give an unreasonably strong filter.
            let before = decoder.damaged;
            decoder.reset();
            decoder.decode(&p.data);
            let sound = decoder.decode(&p.data).map_or(Vec::new(), |(_, sound)| sound);
            if decoder.damaged == before && sound.iter().all(|v| v.abs() < 100.0) {
                break p.data;
            }
        };
        packets.push(packet);
        let size = |n| 1 << sizes[usize::from(long(n))];
        let more: usize = if n == 0 { 0 } else { (size(n - 1) + size(n)) / 4 };
        ends.push(ends.last().unwrap_or(&0) + more);
    }
    Stream { headers, packets, ends }
}

/// Ogg with one packet per page, so that FFmpeg can read the stream.
fn ogg(stream: &Stream) -> Vec<u8> {
    let mut file = Vec::new();
    let all = stream.headers.iter().map(|h| (h, 0)).chain(stream.packets.iter().zip(stream.ends.iter().copied()));
    for (n, (packet, end)) in all.enumerate() {
        let mut page = b"OggS\0".to_vec();
        page.push(if n == 0 { 2 } else { 0 });
        page.extend((end as u64).to_le_bytes());
        page.extend([1, 0, 0, 0]);
        page.extend((n as u32).to_le_bytes());
        page.extend([0; 4]);
        page.push((packet.len() / 255 + 1) as u8);
        page.extend(std::iter::repeat_n(255, packet.len() / 255));
        page.push((packet.len() % 255) as u8);
        page.extend(packet);
        let sum = crate::flac::crc(&page, 32, 0x04c1_1db7) as u32;
        page[22..26].copy_from_slice(&sum.to_le_bytes());
        file.extend(page);
    }
    file
}

fn laced(headers: &[Vec<u8>; 3]) -> Vec<u8> {
    let mut out = vec![2];
    for header in &headers[..2] {
        out.extend(std::iter::repeat_n(255, header.len() / 255));
        out.push((header.len() % 255) as u8);
    }
    out.extend(headers.concat());
    out
}

fn all(stream: &Stream) -> Vec<f32> {
    let mut decoder = Decoder::new(&laced(&stream.headers)).unwrap();
    let sound = stream.packets.iter().filter_map(|p| decoder.decode(p)).flat_map(|(_, sound)| sound).collect();
    assert_eq!(decoder.damaged, 0);
    sound
}

/// What the encoders never write: both kinds of floor curves and all kinds of residues.
#[test]
fn slumpade_strommar_som_ffmpeg() {
    std::thread::scope(|scope| {
        for first in 0..6 {
            scope.spawn(move || {
                let mut random = Random(77 + first * 1001);
                for round in 0..15 {
                    let filters = round % 3 == 0;
                    let seed = random.0;
                    let stream = odd_stream(&mut random, filters, false);
                    let ours = all(&stream);
                    let channels = stream.headers[0][11] as usize;
                    assert_eq!(ours.len(), stream.ends.last().unwrap() * channels);
                    // FFmpeg cannot handle listed vectors, but they must give the same sound.
                    let listed = odd_stream(&mut Random(seed), filters, true);
                    assert_ne!(listed.headers, stream.headers);
                    assert!(all(&listed) == ours);

                    let args = ["-cpuflags", "0", "-f", "ogg", "-c:a", "vorbis", "-i", "pipe:0", "-f", "f32le", "-c:a", "pcm_f32le"];
                    let theirs = floats(&ffmpeg(&args, &ogg(&stream)));
                    let order = layout::order(layout::vorbis(channels));
                    let ours: Vec<f32> = ours.chunks(channels).flat_map(|f| order.iter().map(|&c| f[c])).collect();
                    let theirs = &theirs[theirs.len() - ours.len()..];
                    let peak = theirs.iter().fold(1e-9f32, |m, v| m.max(v.abs()));
                    let worst = worst(&ours, theirs) / peak;
                    println!("{first} {round} filter {filters}: {worst:e} av {peak:e}");
                    let limit = if filters { 2e-4 } else { 1e-6 };
                    assert!(worst < limit, "{first} {round} filter {filters}: {worst:e} av {peak:e}");
                }
            });
        }
    });
}

#[test]
fn start_mitt_i_och_stycken() {
    let file = encode(&source(48_000, "5.1", 1.5), "-c:a libvorbis -q:a 3 -f matroska");
    let (track, packets) = demux(&file, 4096);
    let whole = play_packets(&track, &packets);
    assert_eq!(whole.format.unwrap().channels, 2);
    for chunk in [1, 187, 65_536] {
        assert_eq!(play(&file, chunk).pcm, whole.pcm, "{chunk}");
    }
    // A packet needs only the previous one, so everything except the first is exactly equal.
    for first in [1, 7, 20] {
        let part = play_packets(&track, &packets[first..]).pcm;
        assert_eq!(part, whole.pcm[whole.pcm.len() - part.len()..]);
        let before: usize = whole.frames[..first].iter().map(|f| f.1 * 2).sum();
        assert_eq!(part.len(), whole.pcm.len() - before);
    }
    // An empty packet means nothing, and a broken one starts over.
    let mut broken = packets.clone();
    broken[9].data = vec![1];
    let broken = play_packets(&track, &broken);
    assert_eq!(broken.errors.len(), 0);
    let tail = &broken.pcm[broken.pcm.len() - 4000..];
    assert_eq!(tail, &whole.pcm[whole.pcm.len() - 4000..]);
}

#[test]
fn trasig_data_kraschar_inte() {
    for (layout, args) in [("stereo", "-q:a 3"), ("5.1", "-q:a 1")] {
        let file = encode(&source(48_000, layout, 0.5), &format!("-c:a libvorbis {args} -f matroska"));
        let (track, packets) = demux(&file, 4096);
        damage(&track, &packets, 60, 8192);
    }
    // Broken codebooks and floor curves, also those the encoder never writes.
    let mut random = Random(3);
    let mut opened = 0;
    let whole: Vec<_> = (0..5).map(|n| odd_stream(&mut random, n % 2 == 0, n % 3 == 0)).collect();
    for round in 0..400 {
        let mut stream = whole[round % whole.len()].clone();
        for _ in 0..1 + random.next() % 3 {
            let setup = &mut stream.headers[2];
            let at = 7 + random.next() % (setup.len() - 7);
            setup[at] ^= 1 << (random.next() % 8);
        }
        let Ok(mut decoder) = Decoder::new(&laced(&stream.headers)) else { continue };
        opened += 1;
        for packet in &stream.packets[..20] {
            if let Some((format, sound)) = decoder.decode(&packet[..packet.len().min(random.next() % 9000)]) {
                assert!(sound.len() <= 8192 * format.channels);
            }
        }
    }
    println!("{opened} av 400 trasiga huvuden gick att öppna");
    assert!(opened > 20);
}
