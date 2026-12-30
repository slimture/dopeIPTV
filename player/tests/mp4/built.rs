//! Files built by hand, for what ffmpeg cannot write. ffprobe is the reference where it can read them,
//! otherwise it says so at the test.
use super::common::{Temp, ffprobe, hash};
use super::{play, play_from, read};
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto, mp4::Mp4Demuxer};
use std::io::{Read, Seek, SeekFrom, Write};

pub fn bx(kind: &[u8; 4], data: &[&[u8]]) -> Vec<u8> {
    let data = data.concat();
    [&(data.len() as u32 + 8).to_be_bytes()[..], kind, &data].concat()
}

/// With version and flags, and then numbers of four bytes.
pub fn full(kind: &[u8; 4], version: u8, flags: u32, words: &[u32]) -> Vec<u8> {
    let data: Vec<u8> = words.iter().flat_map(|w| w.to_be_bytes()).collect();
    bx(kind, &[&(u32::from(version) << 24 | flags).to_be_bytes(), &data])
}

fn wide(values: &[u64]) -> Vec<u32> {
    values.iter().flat_map(|v| [(v >> 32) as u32, *v as u32]).collect()
}

/// `elst` with one row per edit: length in the steps of the movie and place in the track.
fn edits(list: &[(u32, i32)]) -> Vec<u8> {
    let mut words = vec![list.len() as u32];
    list.iter().for_each(|e| words.extend([e.0, e.1 as u32, 0x1_0000]));
    bx(b"edts", &[&full(b"elst", 0, 0, &words)])
}

pub fn picture(kind: &[u8; 4], extra: &[u8]) -> Vec<u8> {
    let mut body = vec![0; 78];
    body[7] = 1;
    (body[25], body[27]) = (64, 48);
    bx(kind, &[&body, extra])
}

pub fn sound(kind: &[u8; 4], rate: u32, extra: &[u8]) -> Vec<u8> {
    let mut body = vec![0; 28];
    (body[7], body[17], body[19]) = (1, 1, 16);
    body[24..].copy_from_slice(&(rate << 16).to_be_bytes());
    bx(kind, &[&body, extra])
}

/// A track: `medium` is for example `vide`. `outer` is put in `trak`.
pub fn track(id: u32, medium: &[u8; 4], scale: u32, entry: &[u8], tables: &[Vec<u8>], outer: &[u8]) -> Vec<u8> {
    let mut place = vec![0, 0, id, 0, 10_000, 0, 0, 0, 0];
    place.extend([0x1_0000, 0, 0, 0, 0x1_0000, 0, 0, 0, 0x4000_0000, 64 << 16, 48 << 16]);
    let stsd = bx(b"stsd", &[&[0; 7], &[1], entry]);
    let handler = bx(b"hdlr", &[&[0; 8], medium, &[0; 13]]);
    let link = bx(b"dinf", &[&bx(b"dref", &[&[0; 7], &[1], &full(b"url ", 0, 1, &[])])]);
    let minf = bx(b"minf", &[&link, &bx(b"stbl", &[&stsd, &tables.concat()])]);
    let mdia = bx(b"mdia", &[&full(b"mdhd", 0, 0, &[0, 0, scale, 0, 0x55c4_0000]), &handler, &minf]);
    bx(b"trak", &[&full(b"tkhd", 0, 3, &place), outer, &mdia])
}

/// The clock of the movie runs in thousandths.
pub fn moov(parts: &[Vec<u8>]) -> Vec<u8> {
    let mut header = vec![0, 0, 1000, 0, 0x1_0000, 0x100_0000, 0, 0];
    header.extend([0x1_0000, 0, 0, 0, 0x1_0000, 0, 0, 0, 0x4000_0000, 0, 0, 0, 0, 0, 0, 99]);
    bx(b"moov", &[&full(b"mvhd", 0, 0, &header), &parts.concat()])
}

pub fn ftyp() -> Vec<u8> {
    bx(b"ftyp", &[b"isom\0\0\0\0isomiso6"])
}

/// Samples with their own content and different lengths.
fn payload(number: u32, size: u32) -> Vec<u8> {
    (0..size).map(|n| (number * 31 + n * 7 + 1) as u8).collect()
}

/// The packets from one track, as (time, length, content).
fn listed(packets: &[Packet], track: u32) -> Vec<(u64, u64, Vec<u8>)> {
    packets.iter().filter(|p| p.track == track).map(|p| (p.pts.unwrap(), p.duration.unwrap(), p.data.clone())).collect()
}

/// The same file, but with formats where ffprobe leaves the content alone.
fn neutral(data: &[u8]) -> Vec<u8> {
    let mut data = data.to_vec();
    for (from, to) in [(b"vp08", b"cvid"), (b".mp3", b"Qclp")] {
        for at in 0..data.len().min(5000).saturating_sub(4) {
            if data[at..at + 4] == from[..] {
                data[at..at + 4].copy_from_slice(to);
            }
        }
    }
    data
}

/// Compares time, marking and content with ffprobe, track by track.
fn same_as_ffprobe(name: &str, path: &str, packets: &[Packet], tracks: usize) {
    let theirs = ffprobe(&["-show_packets"], path);
    for index in 0..tracks {
        let a: Vec<_> = packets.iter().filter(|p| p.track == index as u32 + 1).collect();
        let b: Vec<_> = theirs.iter().filter(|p| p["stream_index"] == index.to_string()).collect();
        assert_eq!(a.len(), b.len(), "{name} {index}");
        for (n, (a, b)) in a.iter().zip(b).enumerate() {
            assert_eq!(hash(&a.data), b["data_hash"], "{name} {index} {n}");
            let time = b["pts_time"].parse::<f64>().unwrap();
            // What lies before the start gets time zero with us.
            let time = if a.trim_start > 0 { time.max(0.0) } else { time };
            assert!((a.pts.unwrap() as f64 / 90_000.0 - time).abs() < 1.2e-5, "{name} {index} {n}: {:?} {time}", a.pts);
            assert_eq!(a.keyframe, b["flags"].starts_with('K'), "{name} {index} {n}");
        }
    }
}

/// Forty samples in chunks of 3, 3, 5, 5, 5, 1, 1 and so on.
struct Layout {
    sizes: Vec<u32>,
    chunks: Vec<u32>,
}

impl Layout {
    fn new(size: impl Fn(u32) -> u32) -> Self {
        let mut chunks = vec![3, 3, 5, 5, 5];
        chunks.resize(5 + 19, 1);
        Self { sizes: (0..40).map(size).collect(), chunks }
    }

    /// The chunks with a gap between each, and where they start.
    fn data(&self, start: u64) -> (Vec<u8>, Vec<u64>) {
        let (mut data, mut places, mut sample) = (Vec::new(), Vec::new(), 0);
        for &count in &self.chunks {
            data.extend([0xee; 5]);
            places.push(start + data.len() as u64);
            for _ in 0..count {
                data.extend(payload(sample, self.sizes[sample as usize]));
                sample += 1;
            }
        }
        (data, places)
    }

    fn stsc(&self) -> Vec<u8> {
        full(b"stsc", 0, 0, &[3, 1, 3, 1, 3, 5, 1, 6, 1, 1])
    }
}

fn small(kind: &[u8; 4], places: &[u64]) -> Vec<u8> {
    let mut words = vec![places.len() as u32];
    if kind == b"stco" { words.extend(places.iter().map(|&p| p as u32)) } else { words.extend(wide(places)) }
    full(kind, 0, 0, &words)
}

/// Every way to write sizes and places, `ctts` with numbers below zero, and a frame rate that changes
/// along the way.
#[test]
fn tabeller_i_alla_former() {
    let bytes = |list: Vec<u8>| -> Vec<u32> {
        let mut list = list;
        list.resize(list.len().next_multiple_of(4), 0);
        list.chunks(4).map(|c| u32::from_be_bytes(c.try_into().unwrap())).collect()
    };
    for (name, bits, places) in [("stsz", 32, b"stco"), ("lika", 0, b"co64"), ("fyra", 4, b"stco"), ("atta", 8, b"co64"), ("sexton", 16, b"stco")] {
        let layout = Layout::new(|n| match bits {
            0 => 77,
            4 => 1 + n % 15,
            8 => 1 + n * 6,
            _ => 1 + n * 50,
        });
        let count = layout.sizes.len() as u32;
        let sizes = match bits {
            0 => full(b"stsz", 0, 0, &[77, count]),
            32 => full(b"stsz", 0, 0, &[&[0, count], &layout.sizes[..]].concat()),
            _ => {
                let mut list = match bits {
                    4 => layout.sizes.chunks(2).map(|c| (c[0] << 4 | c[1]) as u8).collect(),
                    8 => layout.sizes.iter().map(|&s| s as u8).collect(),
                    _ => layout.sizes.iter().flat_map(|&s| (s as u16).to_be_bytes()).collect::<Vec<u8>>(),
                };
                list.shrink_to_fit();
                full(b"stz2", 0, 0, &[&[bits, count], &bytes(list)[..]].concat())
            }
        };
        // Every fourth sample is a key frame. The order is I P B B: 0, 3, 1, 2.
        let shift = [0i32, 200, -100, -100];
        let mut ctts = vec![count];
        (0..count).for_each(|n| ctts.extend([1, shift[n as usize % 4] as u32]));
        let keys: Vec<u32> = (0..10).map(|n| n * 4 + 1).collect();
        let head = ftyp();
        let (data, starts) = layout.data(head.len() as u64 + 8);
        let tables = [
            full(b"stts", 0, 0, &[2, 20, 100, 20, 300]),
            full(b"ctts", 1, 0, &ctts),
            full(b"stss", 0, 0, &[&[10], &keys[..]].concat()),
            layout.stsc(),
            sizes,
            small(places, &starts),
        ];
        let movie = moov(&[track(1, b"vide", 2500, &picture(b"vp08", &[]), &tables, &[])]);
        let file = [head, bx(b"mdat", &[&data]), movie].concat();
        let (demuxer, packets) = read(&file, 100);
        assert_eq!((demuxer.losses, demuxer.error(), packets.len()), (0, None, 40), "{name}");
        for (n, p) in packets.iter().enumerate() {
            let decode = if n < 20 { n * 100 } else { 2000 + (n - 20) * 300 };
            let show = decode as i64 + i64::from(shift[n % 4]);
            let duration = if n < 20 { 3600 } else { 10_800 };
            assert_eq!((p.pts, p.duration, p.keyframe), (Some(show as u64 * 36), Some(duration), n % 4 == 0), "{name} {n}");
            assert_eq!(p.data, payload(n as u32, layout.sizes[n]), "{name} {n}");
        }
        let path = Temp::with(&format!("tabell-{name}.mp4"), &file);
        // ffprobe moves everything when an offset is below zero, so there only the content is compared.
        let theirs = ffprobe(&["-show_packets"], &path.0);
        assert!(packets.iter().map(|p| hash(&p.data)).eq(theirs.iter().map(|p| p["data_hash"].clone())), "{name}");
        let moved: Vec<_> = theirs.iter().map(|p| p["pts"].parse::<i64>().unwrap() * 36).collect();
        assert!(packets.iter().zip(&moved).all(|(a, b)| b - a.pts.unwrap() as i64 == moved[0]), "{name} {moved:?}");
    }
}

/// Places above 4 GB, in a file that is almost only holes.
#[test]
fn platser_over_fyra_gigabyte() {
    let layout = Layout::new(|n| 100 + n);
    let count = layout.sizes.len() as u32;
    let far = 6 << 30;
    let (data, starts) = layout.data(far);
    let tables = [
        full(b"stts", 0, 0, &[1, count, 100]),
        layout.stsc(),
        full(b"stsz", 0, 0, &[&[0, count], &layout.sizes[..]].concat()),
        small(b"co64", &starts),
    ];
    let movie = moov(&[track(1, b"vide", 2500, &picture(b"vp08", &[]), &tables, &[])]);
    let head = [ftyp(), movie].concat();
    let length = far + data.len() as u64;
    // The size is above 32 bits too.
    let wide_head = [&1u32.to_be_bytes()[..], b"mdat", &(length - head.len() as u64).to_be_bytes()].concat();
    // Fragments far away: a place of their own in `tfhd`, and an index with large numbers.
    let trex = |id| full(b"trex", 0, 0, &[id, 1, 0, 0, 0]);
    let empty = [full(b"stts", 0, 0, &[0]), full(b"stsc", 0, 0, &[0]), full(b"stsz", 0, 0, &[0, 0]), full(b"stco", 0, 0, &[0])];
    let entry = picture(b"vp08", &[]);
    let start = [ftyp(), moov(&[track(1, b"vide", 2500, &entry, &empty, &[]), bx(b"mvex", &[&trex(1)])])].concat();
    let mut pieces = vec![(0, start.clone())];
    let mut index = vec![1, 0, 4];
    for n in 0..4u32 {
        let at = if n == 0 { start.len() as u64 } else { u64::from(n) * (5 << 30) };
        let samples: Vec<_> = (0..10).map(|s| payload(n * 10 + s, 200)).collect();
        let header = |base: u64| {
            let mut words = vec![1];
            words.extend(wide(&[base]));
            words.extend([100, 200]);
            // The first is a key frame, the rest are not.
            let run = full(b"trun", 0, 5, &[10, 0, 0]);
            let rest = 0x1_0000;
            words.push(rest);
            let time = full(b"tfdt", 1, 0, &wide(&[u64::from(n) * 1000 + (1 << 33)]));
            bx(b"moof", &[&full(b"mfhd", 0, 0, &[n + 1]), &bx(b"traf", &[&full(b"tfhd", 0, 0x39, &words), &time, &run])])
        };
        let size = header(0).len() as u64;
        let next = u64::from(n + 1) * (5 << 30);
        let filler = [&1u32.to_be_bytes()[..], b"free", &(next - at - size - 2008).to_be_bytes()].concat();
        pieces.push((at, [header(at + size + 8), bx(b"mdat", &[&samples.concat()]), if n < 3 { filler } else { Vec::new() }].concat()));
        index.extend(wide(&[u64::from(n) * 1000 + (1 << 33), at]));
        index.push(0x0101_0100);
    }
    let register = full(b"tfra", 1, 0, &index);
    let size = register.len() as u32 + 8 + 16;
    let end = pieces[4].0 + pieces[4].1.len() as u64;
    pieces.push((end, bx(b"mfra", &[&register, &full(b"mfro", 0, 0, &[size])])));

    let whole = [(0, [head, wide_head].concat()), (far, data)];
    for (name, pieces, sizes) in [("tabell", &whole[..], &layout.sizes), ("bitar", &pieces, &vec![200; 40])] {
        let path = Temp::new(&format!("stor-{name}.mp4"));
        let mut file = std::fs::File::create_new(&path.0).unwrap();
        for (at, data) in pieces {
            file.seek(SeekFrom::Start(*at)).unwrap();
            file.write_all(&neutral(data)).unwrap();
        }
        let length = file.stream_position().unwrap();
        let mut file = std::fs::File::open(&path.0).unwrap();
        // Only our reader is told which format it is.
        let restore = |mut data: Vec<u8>, at: u64| {
            let found = data.windows(4).position(|w| w == b"cvid").filter(|_| at < 1000);
            found.into_iter().for_each(|f| data[f..f + 4].copy_from_slice(b"vp08"));
            data
        };
        let mut demuxer = Mp4Demuxer::new();
        let mut source = |at| {
            let mut out = Vec::new();
            file.seek(SeekFrom::Start(at)).unwrap();
            (&file).take(1000).read_to_end(&mut out).unwrap();
            restore(out, at)
        };
        let packets = play_from(&mut demuxer, 1000, &mut source);
        assert!(packets.before < 5000 && packets.jumps < 5, "{name}: {} {}", packets.before, packets.jumps);
        assert_eq!((demuxer.losses, packets.packets.len()), (0, 40), "{name}");
        for (n, p) in packets.packets.iter().enumerate() {
            assert_eq!(p.data, payload(n as u32, sizes[n]), "{name} {n}");
        }
        same_as_ffprobe(name, &path.0, &packets.packets, 1);
        let first = packets.packets[0].pts.unwrap();
        demuxer.seek(first + 25 * 3600, Some(length));
        let after = play_from(&mut demuxer, 1000, &mut source).packets;
        assert_eq!(after[0].pts, Some(first + if name == "tabell" { 25 } else { 20 } * 3600), "{name}");
        assert_eq!(after.last().unwrap().data, payload(39, sizes[39]), "{name}");
        // Without an index, in a file with gigabytes between the fragments.
        let mut demuxer = Mp4Demuxer::new();
        demuxer.seek(first + 25 * 3600, Some(length - 100));
        let after = play_from(&mut demuxer, 1000, &mut source);
        assert!(after.packets[0].pts <= Some(first + 25 * 3600) && after.packets.len() < 25, "{name}");
        println!("{name}: {} hopp och {} kB utan register", after.jumps, after.before >> 10);
    }
}

/// Edit lists with several edits, empty space, edits in the middle of a frame and the same piece twice.
/// The reference is worked out by hand from ISO 14496-12, 8.6.6: ffprobe writes other times when an
/// edit starts in the middle of a picture.
#[test]
fn klipplistor() {
    let count = 40;
    let build = |list: &[(u32, i32)], medium: &[u8; 4]| {
        let head = ftyp();
        let data: Vec<u8> = (0..count).flat_map(|n| payload(n, 50)).collect();
        // Pictures of 40 ms with every tenth a key frame, or sound in frames of 40 ms.
        let mut tables = vec![
            full(b"stts", 0, 0, &[1, count, 40]),
            full(b"stsc", 0, 0, &[1, 1, count, 1]),
            full(b"stsz", 0, 0, &[50, count]),
            full(b"stco", 0, 0, &[1, head.len() as u32 + 8]),
        ];
        let entry = if medium == b"vide" { picture(b"vp08", &[]) } else { sound(b".mp3", 1000, &[]) };
        if medium == b"vide" {
            tables.push(full(b"stss", 0, 0, &[4, 1, 11, 21, 31]));
        }
        [head, bx(b"mdat", &[&data]), moov(&[track(1, medium, 1000, &entry, &tables, &edits(list))])].concat()
    };
    // Which sample, when in ms, and how many ms are to be removed at the start and the end.
    type Want = Vec<(u32, u64, u64, u64)>;
    let run = |from: u32, to: u32, at: u64| -> Want { (from..to).map(|n| (n, at + u64::from(n - from) * 40, 0, 0)).collect() };
    let hidden = |from: u32, to: u32, at: u64| -> Want { (from..to).map(|n| (n, at, 40, 0)).collect() };
    let cases: Vec<(&str, &[(u32, i32)], &[u8; 4], Want)> = vec![
        ("tomrum", &[(500, -1), (400, 0)], b"vide", run(0, 10, 500)),
        ("tva", &[(80, 400), (120, 800)], b"vide", [run(10, 12, 0), run(20, 23, 80)].concat()),
        ("igen", &[(80, 400), (40, -1), (80, 400)], b"vide", [run(10, 12, 0), run(10, 12, 120)].concat()),
        ("bakat", &[(80, 800), (80, 0)], b"vide", [run(20, 22, 0), run(0, 2, 80)].concat()),
        ("mellan", &[(80, 480)], b"vide", [hidden(10, 12, 0), run(12, 14, 0)].concat()),
        ("ihop", &[(80, 400), (80, 480)], b"vide", run(10, 14, 0)),
        ("ljud", &[(100, 410)], b"soun", vec![(7, 0, 40, 0), (8, 0, 40, 0), (9, 0, 40, 0), (10, 0, 10, 0), (11, 30, 0, 0), (12, 70, 0, 10)]),
    ];
    for (name, list, medium, want) in cases {
        let (demuxer, packets) = read(&build(list, medium), 77);
        assert_eq!((demuxer.losses, demuxer.error()), (0, None), "{name}");
        let got: Vec<_> = packets.iter().map(|p| {
            let sample = (0..count).find(|&n| payload(n, 50) == p.data).unwrap();
            (sample, p.pts.unwrap() / 90, p.trim_start / 1_000_000, p.trim_end / 1_000_000)
        }).collect();
        assert_eq!(got, want, "{name}");
        assert_eq!(packets.iter().filter(|p| p.discontinuity).count(), if matches!(name, "tva" | "igen" | "bakat") { 1 } else { 0 }, "{name}");
        // Every place in the movie can be seeked to.
        let whole = build(list, medium);
        for time in (0..700).step_by(13) {
            let mut demuxer = Mp4Demuxer::new();
            demuxer.seek(time * 90, None);
            let after = play(&mut demuxer, &whole, 500).packets;
            assert!(after[0].keyframe && after.len() <= packets.len(), "{name} {time}");
            let tail = &packets[packets.len() - after.len()..];
            assert!(after.iter().zip(tail).all(|(a, b)| (a.pts, &a.data) == (b.pts, &b.data)), "{name} {time}");
            assert!(after[0].pts.unwrap() <= (time * 90).max(packets[0].pts.unwrap()), "{name} {time}");
        }
    }
}

/// How the places in a fragment are counted has changed several times. The same content must come out
/// regardless.
#[test]
fn aldre_regler_for_bitar() {
    let entries = [picture(b"vp08", &[]), sound(b".mp3", 1000, &[])];
    let empty = [full(b"stts", 0, 0, &[0]), full(b"stsc", 0, 0, &[0]), full(b"stsz", 0, 0, &[0, 0]), full(b"stco", 0, 0, &[0])];
    // The defaults are in `trex`: 100 steps, 60 bytes, and pictures are not key frames.
    let trex = [full(b"trex", 0, 0, &[1, 1, 100, 60, 0x1_0000]), full(b"trex", 0, 0, &[2, 1, 100, 60, 0])];
    let start = [
        ftyp(),
        moov(&[
            track(1, b"vide", 1000, &entries[0], &empty, &[]),
            track(2, b"soun", 1000, &entries[1], &empty, &[]),
            bx(b"mvex", &[&trex.concat()]),
        ]),
    ]
    .concat();
    let build = |rule: &str| {
        let mut file = start.clone();
        for n in 0..5u32 {
            let samples: Vec<Vec<u8>> = (0..10).map(|s| payload(n * 10 + s, 60)).collect();
            let at = file.len() as u64;
            let header = |size: u32| {
                let traf = |id: u32| {
                    let (first, before) = (id == 1, (id - 1) * 300);
                    let time = full(b"tfdt", 0, 0, &[n * 500]);
                    let key = |flags: u32| if first { flags | 4 } else { flags };
                    let flags = |words: &[u32]| [words, if first { &[0][..] } else { &[] }].concat();
                    let (head, run) = match rule {
                        // The place is counted from the start of the file.
                        "fran-filen" => {
                            let base = wide(&[at + u64::from(size) + 8]);
                            (full(b"tfhd", 0, 1, &[id, base[0], base[1]]), full(b"trun", 0, key(1), &flags(&[5, before])))
                        }
                        "moof" => (full(b"tfhd", 0, 0x2_0000, &[id]), full(b"trun", 0, key(1), &flags(&[5, size + 8 + before]))),
                        // The first is counted from `moof`, the next from where the previous one ended.
                        _ if first => (full(b"tfhd", 0, 0, &[id]), full(b"trun", 0, key(1), &flags(&[5, size + 8]))),
                        _ => (full(b"tfhd", 0, 0, &[id]), full(b"trun", 0, 0, &[5])),
                    };
                    let time = if rule == "utan-tid" { Vec::new() } else { time };
                    bx(b"traf", &[&head, &time, &run])
                };
                bx(b"moof", &[&full(b"mfhd", 0, 0, &[n + 1]), &traf(1), &traf(2)])
            };
            let size = header(0).len() as u32;
            file.extend([header(size), bx(b"mdat", &[&samples.concat()])].concat());
        }
        file
    };
    for rule in ["fran-filen", "moof", "foljer", "utan-tid"] {
        let file = build(rule);
        let (demuxer, packets) = read(&file, 333);
        assert_eq!((demuxer.losses, demuxer.error()), (0, None), "{rule}");
        for id in 1..=2 {
            let want: Vec<_> = (0..25u32).map(|n| (u64::from(n) * 9000, 9000, payload(n / 5 * 10 + n % 5 + (id - 1) * 5, 60))).collect();
            assert!(listed(&packets, id) == want, "{rule} {id}");
        }
        assert!(packets.iter().filter(|p| p.track == 1).enumerate().all(|(n, p)| p.keyframe == (n % 5 == 0)), "{rule}");
        let path = Temp::with(&format!("{rule}.mp4"), &neutral(&file));
    same_as_ffprobe(rule, &path.0, &packets, 2);
        // Without times there is nothing to search on: then they are added up from the start.
        for (length, time) in [(Some(file.len() as u64), 1_700), (None, 1_700), (None, 100), (Some(file.len() as u64), 2_400)] {
            let mut demuxer = Mp4Demuxer::new();
            demuxer.seek(time * 90, length);
            let after = play(&mut demuxer, &file, 333).packets;
            let from = time / 500 * 500;
            let first = after.iter().find(|p| p.track == 1).unwrap();
            assert_eq!((first.pts, first.keyframe), (Some(from * 90), true), "{rule} {time}");
            assert!(first.data == payload((from / 500) as u32 * 10, 60), "{rule} {time}");
        }
    }
}

/// Picture and sound each on their own in the file: they must still come out together, without a seek
/// for every packet.
#[test]
fn daligt_blandade_filer() {
    let (count, big, little) = (1500u32, 4000u32, 400u32);
    let head = ftyp();
    let data: Vec<u8> = (0..count).flat_map(|n| payload(n, big)).chain((0..count).flat_map(|n| payload(n, little))).collect();
    let tables = |size: u32, at: u32| {
        [
            full(b"stts", 0, 0, &[1, count, 40]),
            full(b"stsc", 0, 0, &[1, 1, count, 1]),
            full(b"stsz", 0, 0, &[size, count]),
            full(b"stco", 0, 0, &[1, at]),
        ]
    };
    let at = head.len() as u32 + 8;
    let movie = moov(&[
        track(1, b"vide", 1000, &picture(b"vp08", &[]), &tables(big, at), &[]),
        track(2, b"soun", 1000, &sound(b".mp3", 1000, &[]), &tables(little, at + big * count), &[]),
    ]);
    let moov_size = movie.len();
    let file = [head, bx(b"mdat", &[&data]), movie].concat();
    let mut demuxer = Mp4Demuxer::new();
    let played = play(&mut demuxer, &file, 16_384);
    assert_eq!((demuxer.losses, played.packets.len()), (0, 3000));
    let mut last = [0i64; 2];
    let mut apart = 0;
    for p in &played.packets {
        last[p.track as usize - 1] = p.pts.unwrap() as i64;
        apart = apart.max((last[0] - last[1]).abs());
    }
    println!("{} hopp för {} s, som mest {:.1} s isär", played.jumps, count / 25, apart as f64 / 90_000.0);
    assert!(apart < 5 * 90_000 && played.jumps < 80);
    // The content is long, so the header lies after what `neutral` searches in.
    let place = file.len() - moov_size;
    let path = Temp::with("isar.mp4", &[&file[..place], &neutral(&file[place..])].concat());
    same_as_ffprobe("isar", &path.0, &played.packets, 2);
}

/// Subtitles that ffmpeg does not write. There is no separate reference: the form is the one in ISO
/// 14496-30.
#[test]
fn webvtt_och_ttml() {
    let cue = |text: &str, place: &str| bx(b"vttc", &[&bx(b"sttg", &[place.as_bytes()]), &bx(b"payl", &[text.as_bytes()])]);
    let samples = [bx(b"vtte", &[]), [cue("Hej", "line:0"), cue("<i>då</i>", "")].concat(), b"<tt/>".to_vec()];
    let head = ftyp();
    let mut at = head.len() as u32 + 8;
    let mut tables = |index: &[usize]| {
        let sizes: Vec<u32> = index.iter().map(|&i| samples[i].len() as u32).collect();
        let start = at;
        at += sizes.iter().sum::<u32>();
        [
            full(b"stts", 0, 0, &[1, sizes.len() as u32, 2000]),
            full(b"stsc", 0, 0, &[1, 1, sizes.len() as u32, 1]),
            full(b"stsz", 0, 0, &[&[0, sizes.len() as u32], &sizes[..]].concat()),
            full(b"stco", 0, 0, &[1, start]),
        ]
    };
    let entry = |kind, extra: &[u8]| bx(kind, &[&[0; 7], &[1], extra]);
    let file = [
        head.clone(),
        bx(b"mdat", &[&samples.concat()]),
        moov(&[
            track(1, b"text", 1000, &entry(b"wvtt", &bx(b"vttC", &[b"WEBVTT\nSTYLE"])), &tables(&[0, 1]), &[]),
            track(2, b"subt", 1000, &entry(b"stpp", b"http://www.w3.org/ns/ttml\0\0\0"), &tables(&[2]), &[]),
        ]),
    ]
    .concat();
    let (demuxer, packets) = read(&file, 9);
    let tracks: Vec<_> = demuxer.tracks().iter().map(|t| (t.codec, &t.private[..])).collect();
    assert_eq!(tracks, [(Codec::WebVtt, &b"WEBVTT\nSTYLE"[..]), (Codec::Ttml, &[])]);
    let texts: Vec<_> = packets.iter().map(|p| {
        let text = |d: &[u8]| String::from_utf8(d.to_vec()).unwrap();
        (p.track, p.pts.unwrap() / 90, p.duration.unwrap() / 90, text(&p.data), text(&p.settings))
    }).collect();
    let want = [(1, 2000, 2000, "Hej", "line:0"), (1, 2000, 2000, "<i>då</i>", ""), (2, 0, 2000, "<tt/>", "0")];
    assert_eq!(texts, want.map(|(a, b, c, d, e)| (a, b, c, d.to_string(), e.to_string())));
}

/// A simple audio track with ten samples, for what applies to the whole file.
fn simple(at: u32, outer: &[u8]) -> Vec<u8> {
    let tables = [
        full(b"stts", 0, 0, &[1, 10, 40]),
        full(b"stsc", 0, 0, &[1, 1, 10, 1]),
        full(b"stsz", 0, 0, &[50, 10]),
        full(b"stco", 0, 0, &[1, at]),
    ];
    track(1, b"soun", 1000, &sound(b".mp3", 1000, &[]), &tables, outer)
}

fn ten() -> Vec<u8> {
    (0..10).flat_map(|n| payload(n, 50)).collect()
}

/// Old QuickTime files: packed header, languages by number, and a name on the track.
#[test]
fn packat_huvud_och_gamla_sprak() {
    let head = ftyp();
    let name = bx(b"udta", &[&bx(b"name", &[b"Kommentar"])]);
    let mut track = simple(head.len() as u32 + 8, &name);
    let place = track.windows(2).position(|w| w == [0x55, 0xc4]).unwrap();
    track[place..place + 2].copy_from_slice(&[0, 5]);
    let movie = neutral(&moov(&[track]));
    // Deflate without packing: the header in one single piece, and the checksum afterward.
    let length = movie.len() as u16;
    let (a, b) = movie.iter().fold((1u32, 0u32), |(a, b), &v| ((a + u32::from(v)) % 65_521, (b + a + u32::from(v)) % 65_521));
    let packed = [&[0x78, 1, 1][..], &length.to_le_bytes(), &(!length).to_le_bytes(), &movie, &(b << 16 | a).to_be_bytes()].concat();
    let cmvd = bx(b"cmvd", &[&(movie.len() as u32).to_be_bytes(), &packed]);
    let small = bx(b"moov", &[&bx(b"cmov", &[&bx(b"dcom", &[b"zlib"]), &cmvd])]);
    let file = [head, bx(b"mdat", &[&ten()]), small].concat();
    let (demuxer, packets) = read(&file, 100);
    assert_eq!((demuxer.error(), packets.len()), (None, 10));
    let track = &demuxer.tracks()[0];
    assert_eq!((track.language.as_deref(), track.name.as_deref()), (Some("swe"), Some("Kommentar")));
    same_as_ffprobe("cmov", &Temp::with("cmov.mov", &file).0, &packets, 1);
}

/// `mdat` without a size, a cut-off file, and a header that lies last in something that cannot be
/// seeked in.
#[test]
fn ofullstandiga_filer() {
    let head = ftyp();
    let size = moov(&[simple(0, &[])]).len();
    let movie = moov(&[simple((head.len() + size + 8) as u32, &[])]);
    let open = [&head[..], &movie, &[0, 0, 0, 0], b"mdat", &ten()].concat();
    let (demuxer, packets) = read(&open, 64);
    assert_eq!((demuxer.losses, packets.len()), (0, 10));
    let mut forward = Mp4Demuxer::forward_only();
    let played = play(&mut forward, &open, 64);
    assert_eq!((forward.losses, played.packets.len(), played.jumps), (0, 10, 0));

    let (demuxer, packets) = read(&open[..open.len() - 120], 64);
    assert_eq!((packets.len(), demuxer.error()), (7, None));
    assert!(demuxer.losses > 0);
    assert!(packets.iter().enumerate().all(|(n, p)| p.data == payload(n as u32, 50)));

    let last = [&head[..], &bx(b"mdat", &[&ten()]), &moov(&[simple(head.len() as u32 + 8, &[])])].concat();
    assert_eq!(read(&last, 64).1.len(), 10);
    let mut forward = Mp4Demuxer::forward_only();
    assert_eq!(play(&mut forward, &last, 64).packets.len(), 0);
    assert!(forward.error().unwrap().contains("is at the end"), "{:?}", forward.error());
    let (demuxer, _) = read(&last[..head.len() + 300], 64);
    assert!(demuxer.error().unwrap().contains("header is missing"), "{:?}", demuxer.error());
}

/// A broadcast sends the header over and over, and sometimes a new one.
#[test]
fn nytt_huvud_mitt_i() {
    let head = ftyp();
    let size = moov(&[simple(0, &[])]).len();
    let part = |at: usize, rate: u32| {
        let track = simple((at + head.len() + size + 8) as u32, &[]);
        let place = track.windows(4).rposition(|w| w == (1000u32 << 16).to_be_bytes()).unwrap();
        let track = [&track[..place], &(rate << 16).to_be_bytes(), &track[place + 4..]].concat();
        [&head[..], &moov(&[track]), &bx(b"mdat", &[&ten()])].concat()
    };
    let first = part(0, 1000);
    let mut demuxer = Mp4Demuxer::forward_only();
    let packets = play(&mut demuxer, &first, 50).packets;
    assert_eq!((packets.len(), demuxer.tracks()[0].audio.unwrap().rate), (10, 1000));
    // Like when HLS switches to a new part: the places are counted from where it starts.
    demuxer.discontinuity();
    let packets = play(&mut demuxer, &part(0, 2000), 50).packets;
    assert_eq!((packets.len(), demuxer.tracks()[0].audio.unwrap().rate, demuxer.losses), (10, 2000, 0));
    assert!(packets[0].discontinuity);
}

/// A broadcast that switches from TS to MP4 and back, with the sound on its own in a third kind. The
/// segments come one at a time, as from the network.
#[test]
fn formatet_kan_bytas_mitt_i() {
    let sound = |name, more: &str| super::film(name, &format!("-map 1 -t 1 -c:a mp2 {more}")).read();
    let ts = sound("byte.ts", "");
    let mp4 = sound("byte.mp4", "-movflags frag_keyframe+empty_moov");
    let mkv = sound("byte.mkv", "");
    let mut demuxer = Auto::new(None, Default::default());
    let (mut data, mut errors) = (Vec::new(), 0);
    for (n, part) in [&ts, &mp4, &mp4, &ts].into_iter().enumerate() {
        for (lane, part) in [(1, if n == 0 { &mkv[..] } else { &[] }), (0, part)] {
            demuxer.lane(lane);
            part.chunks(7).for_each(|c| demuxer.push(c));
            demuxer.boundary();
        }
        demuxer.finish();
        errors += usize::from(demuxer.error().is_some());
        let mut out = [Vec::new(), Vec::new()];
        while let Some(p) = demuxer.next_packet() {
            let from = demuxer.tracks().iter().position(|t| t.id == p.track).unwrap();
            assert_eq!(demuxer.tracks()[from].codec, Codec::MpegAudio);
            out[from].extend(p.data);
        }
        data.push(out);
        demuxer.restart();
    }
    // The picture's own comes first, but the separate one is the one selected.
    assert!(demuxer.tracks().iter().map(|t| t.default).eq([false, true]));
    assert!(data[0][0] == data[0][1] && data[0][0].len() > 10_000);
    assert!(data[1..].iter().all(|d| d[1].is_empty() && d[0] == data[0][0]));
    assert_eq!(errors, 0);
}

/// Encrypted files from ffmpeg: it must be said straight out, and what is not encrypted must be
/// playable.
#[test]
fn krypterade_spar() {
    let key = "-encryption_scheme cenc-aes-ctr -encryption_key 00112233445566778899aabbccddeeff -encryption_kid 0123456789abcdef0123456789abcdef";
    for (name, args, want) in [
        ("krypterad.mp4", format!("-map 0 -map 1 -c:v libx264 -preset veryfast -c:a aac {key}"), "the picture is encrypted"),
        ("krypterad.m4a", format!("-map 1 -c:a aac {key}"), "the sound is encrypted"),
        ("krypterad-bitar.mp4", format!("-map 0 -c:v libx264 -preset veryfast {key} -movflags frag_keyframe+empty_moov"), "the picture is encrypted"),
    ] {
        let (demuxer, packets) = read(&super::film(name, &args).read(), 5000);
        assert!(demuxer.error().is_some_and(|e| e.starts_with(want)), "{name}: {:?}", demuxer.error());
        assert_eq!(packets.len(), 0, "{name}");
        assert!(demuxer.tracks().iter().all(|t| matches!(t.codec, Codec::Unknown(_))), "{name}");
    }
}

/// The time follows how the file is divided, not how it is read.
#[test]
fn bitarnas_storlek_spelar_ingen_roll() {
    for (name, args) in [
        ("delad.mp4", "-map 0 -map 1 -map 2 -c:v libx264 -preset veryfast -c:a aac -c:s mov_text"),
        ("delad-bitar.mp4", "-map 0 -map 1 -c:v libx264 -preset veryfast -g 25 -c:a aac -movflags frag_keyframe+empty_moov+dash"),
    ] {
        let data = super::film(name, args).read();
        let whole = read(&data, usize::MAX).1;
        for chunk in [1, 2, 7, 188, 4097, 100_000] {
            assert!(read(&data, chunk).1 == whole, "{name} {chunk}");
        }
    }
}
