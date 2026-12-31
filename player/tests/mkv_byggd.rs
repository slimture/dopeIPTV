//! Files that FFmpeg cannot write, built by hand. ffprobe reads them as the reference.
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto, mkv::MkvDemuxer};
use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;

mod common;
use common::{Temp, ffmpeg, ffprobe, hash};

/// Counts memory per thread, so that the tests do not disturb each other.
struct Counting;

thread_local! {
    static USED: Cell<isize> = const { Cell::new(0) };
    static PEAK: Cell<isize> = const { Cell::new(0) };
}

fn count(change: isize) {
    let used = USED.get() + change;
    USED.set(used);
    PEAK.set(PEAK.get().max(used));
}

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        count(layout.size() as isize);
        unsafe { System.alloc(layout) }
    }

    unsafe fn dealloc(&self, at: *mut u8, layout: Layout) {
        count(-(layout.size() as isize));
        unsafe { System.dealloc(at, layout) }
    }
}

#[global_allocator]
static ALLOCATOR: Counting = Counting;

/// How much more memory was used at the peak.
fn peak(work: impl FnOnce()) -> isize {
    let before = USED.get();
    PEAK.set(before);
    work();
    PEAK.get() - before
}

fn name(id: u32) -> Vec<u8> {
    id.to_be_bytes().into_iter().skip_while(|&b| b == 0).collect()
}

fn el(id: u32, data: &[u8]) -> Vec<u8> {
    [name(id), (data.len() as u64 | 1 << 56).to_be_bytes().to_vec(), data.to_vec()].concat()
}

fn unknown(id: u32, data: &[u8]) -> Vec<u8> {
    [name(id), vec![1, 255, 255, 255, 255, 255, 255, 255], data.to_vec()].concat()
}

fn num(id: u32, value: u64) -> Vec<u8> {
    let bytes = value.to_be_bytes();
    // An empty element means the default, not zero.
    el(id, &bytes[(value.leading_zeros() as usize / 8).min(7)..])
}

fn ebml() -> Vec<u8> {
    el(0x1a45dfa3, &[el(0x4282, b"matroska"), num(0x4287, 4), num(0x4285, 2)].concat())
}

fn info(scale: u64) -> Vec<u8> {
    el(0x1549a966, &num(0x2ad7b1, scale))
}

/// 16-bit sound at 8 kHz: the content comes out untouched in ffprobe.
fn sound(number: u64, extra: &[Vec<u8>]) -> Vec<u8> {
    let audio = el(0xe1, &[el(0xb5, &8000f32.to_be_bytes()), num(0x9f, 1), num(0x6264, 16)].concat());
    let fields = [num(0xd7, number), num(0x73c5, number), num(0x83, 2), el(0x86, b"A_PCM/INT/LIT"), audio].concat();
    el(0xae, &[fields, extra.concat()].concat())
}

fn head(scale: u64, tracks: &[Vec<u8>]) -> Vec<u8> {
    [info(scale), el(0x1654ae6b, &tracks.concat())].concat()
}

fn file(content: &[Vec<u8>]) -> Vec<u8> {
    [ebml(), el(0x18538067, &content.concat())].concat()
}

fn cluster(time: u64, blocks: &[Vec<u8>]) -> Vec<u8> {
    el(0x1f43b675, &[num(0xe7, time), blocks.concat()].concat())
}

fn block(track: u8, time: i16, flags: u8, data: &[u8]) -> Vec<u8> {
    [&[0x80 | track], &time.to_be_bytes()[..], &[flags], data].concat()
}

fn simple(track: u8, time: i16, flags: u8, data: &[u8]) -> Vec<u8> {
    el(0xa3, &block(track, time, 0x80 | flags, data))
}

fn read(data: &[u8], chunk: usize) -> (MkvDemuxer, Vec<Packet>) {
    let mut demuxer = MkvDemuxer::new();
    let mut packets = Vec::new();
    for part in data.chunks(chunk) {
        demuxer.push(part);
        packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    (demuxer, packets)
}

/// A segment that is a whole file of its own, as in DASH without an init segment. Its times go on from `from`, in
/// milliseconds. In some streams the lengths are not stated.
fn segment(from: u64, live: bool) -> Vec<u8> {
    let clusters: Vec<Vec<u8>> = (0..3)
        .map(|n| {
            let blocks: Vec<u8> = (0..4).flat_map(|k| simple(1, k * 10, 0, &noise(40 + 2 * (from as usize / 10 + n * 4 + k as usize)))).collect();
            let body = [num(0xe7, from + 40 * n as u64), blocks].concat();
            if live { unknown(0x1f43b675, &body) } else { el(0x1f43b675, &body) }
        })
        .collect();
    let body = [head(1_000_000, &[sound(1, &[])]), clusters.concat()].concat();
    [ebml(), if live { unknown(0x18538067, &body) } else { el(0x18538067, &body) }].concat()
}

/// A segment is cut off anywhere, and then comes another: after a seek, after an interruption, or because the server
/// ended it too early. Nothing of the first may end up in the other, and the other must be complete.
#[test]
fn en_avbruten_bit_stor_inte_nasta() {
    type Cut = fn(&mut Auto);
    let cuts: [(&str, Cut); 3] = [("spolning", Auto::restart), ("avbrott", |d| d.discontinuity()), ("för kort bit", |d| d.boundary())];
    let drain = |d: &mut Auto| std::iter::from_fn(|| d.next_packet()).collect::<Vec<_>>();
    for live in [false, true] {
        let (old, new) = (segment(5000, live), segment(1000, live));
        let clusters = new.windows(4).position(|w| w == [0x1f, 0x43, 0xb6, 0x75]).unwrap();
        let (before, wanted) = (read(&old, old.len()).1, read(&new, new.len()).1);
        assert_eq!((before.len(), wanted.len()), (12, 12));
        for (name, cut) in cuts {
            let mut wrong = Vec::new();
            // The other one can also lack a head, when that is in an init segment.
            for (part, headless) in [(&new[..], false), (&new[clusters..], true)] {
                for at in 0..=old.len() {
                    // With one to three bytes nobody can tell what it is, and then it counts as TS, whatever it was.
                    if headless && at < clusters || (1..4).contains(&at) && name != "spolning" {
                        continue;
                    }
                    let mut demuxer = Auto::new(None, Default::default());
                    demuxer.push(&old[..at]);
                    let mut first = drain(&mut demuxer);
                    cut(&mut demuxer);
                    first.extend(drain(&mut demuxer));
                    part.chunks(7).for_each(|part| demuxer.push(part));
                    demuxer.finish();
                    let after: Vec<Packet> = drain(&mut demuxer).into_iter().map(|p| Packet { discontinuity: false, ..p }).collect();
                    if first != before[..first.len()] || after != wanted {
                        wrong.push(at);
                    }
                }
            }
            println!("{name}, längder saknas: {live}, fel vid {} av {} ställen", wrong.len(), 2 * old.len() + 2 - clusters);
            assert!(wrong.is_empty(), "{name} {live}: {:?}", &wrong[..wrong.len().min(20)]);
        }
    }
}

/// Reads the file in pieces of different sizes, and checks that ffprobe gets the same content.
fn both(label: &str, data: &[u8]) -> (MkvDemuxer, Vec<Packet>, Vec<Option<f64>>) {
    let (demuxer, ours) = read(data, data.len());
    for chunk in [1, 3, 100] {
        assert!(read(data, chunk).1 == ours, "{label} {chunk}");
    }
    let temp = Temp::with(&format!("{label}.mkv"), data);
    let theirs = ffprobe(&["-show_packets"], &temp.0);
    let sums = |p: &std::collections::HashMap<String, String>| (p["size"].clone(), p["data_hash"].clone());
    assert_eq!(
        ours.iter().map(|p| (p.data.len().to_string(), hash(&p.data))).collect::<Vec<_>>(),
        theirs.iter().map(sums).collect::<Vec<_>>(),
        "{label}"
    );
    let times = theirs.iter().map(|p| p["pts_time"].parse().ok()).collect();
    (demuxer, ours, times)
}

/// Its own content for each length.
fn noise(length: usize) -> Vec<u8> {
    (0..length).map(|n| (n * 31 + length * 7 + n * n / 3) as u8).collect()
}

fn xiph(frames: &[Vec<u8>]) -> Vec<u8> {
    let mut data = vec![(frames.len() - 1) as u8];
    for frame in &frames[..frames.len() - 1] {
        data.extend(vec![255; frame.len() / 255]);
        data.push((frame.len() % 255) as u8);
    }
    [data, frames.concat()].concat()
}

/// The lengths as differences, in as few bytes as possible or more.
fn ebml_lace(frames: &[Vec<u8>], extra: usize) -> Vec<u8> {
    let mut data = vec![(frames.len() - 1) as u8];
    let mut last = 0i64;
    for (n, frame) in frames[..frames.len() - 1].iter().enumerate() {
        let size = frame.len() as i64;
        let mut length = 1;
        let value = loop {
            let half = (1i64 << (7 * length - 1)) - 1;
            let value = if n == 0 { size } else { size - last + half };
            let fits = if n == 0 { size < 2 * half + 1 } else { (-half..=half + 1).contains(&(size - last)) };
            if fits && length > extra {
                break value;
            }
            length += 1;
        };
        data.extend(&(value as u64 | 1 << (7 * length)).to_be_bytes()[8 - length..]);
        last = size;
    }
    [data, frames.concat()].concat()
}

#[test]
fn alla_satt_att_dela_ett_block() {
    let sizes = [[800, 500, 1000].to_vec(), vec![2, 254, 256, 510, 512, 64, 128, 6], vec![100; 20], vec![765, 2], vec![2; 256], vec![20_000, 40, 9000]];
    let mut blocks = Vec::new();
    let mut want = Vec::new();
    for sizes in &sizes {
        let frames: Vec<_> = sizes.iter().map(|&s| noise(s)).collect();
        let time = (blocks.len() * 100) as i16;
        blocks.push(simple(1, time, 1 << 1, &xiph(&frames)));
        for extra in 0..3 {
            blocks.push(simple(1, time + 10 + extra as i16, 3 << 1, &ebml_lace(&frames, extra)));
        }
        want.extend([&frames[..]; 4].concat());
        if sizes.iter().all(|s| s == &sizes[0]) {
            blocks.push(simple(1, time + 20, 2 << 1, &[&[(frames.len() - 1) as u8], &frames.concat()[..]].concat()));
            want.extend(frames);
        }
    }
    let data = file(&[head(1_000_000, &[sound(1, &[])]), cluster(0, &blocks)]);
    let (demuxer, packets, _) = both("delade", &data);
    assert_eq!(demuxer.losses, 0);
    assert!(packets.iter().map(|p| &p.data).eq(&want));
}

/// The examples in RFC 9559, tables 36 and 38.
#[test]
fn exemplen_i_standarden() {
    let frames = [noise(800), noise(500), noise(1000)];
    assert_eq!(xiph(&frames)[..7], [2, 0xff, 0xff, 0xff, 0x23, 0xff, 0xf5]);
    assert_eq!(ebml_lace(&frames, 0)[..5], [2, 0x43, 0x20, 0x5e, 0xd3]);
}

#[test]
fn tider_i_delade_block() {
    let frames = [noise(80), noise(80), noise(80), noise(80)];
    // With a known frame length, 5 ms, and without, with and without the length of the block.
    let tracks = [sound(1, &[num(0x23e383, 5_000_000)]), sound(2, &[])];
    let group = |track, time, extra: &[Vec<u8>]| el(0xa0, &[vec![el(0xa1, &block(track, time, 2, &xiph(&frames)))], extra.to_vec()].concat().concat());
    let data = file(&[
        head(1_000_000, &tracks),
        cluster(1000, &[simple(1, -3, 2, &xiph(&frames)), group(2, 40, &[num(0x9b, 20)]), group(2, 60, &[])]),
    ]);
    let (_, packets, theirs) = both("tider", &data);
    let ms: Vec<Option<u64>> = packets.iter().map(|p| p.pts.map(|t| t / 90)).collect();
    let want = [997, 1002, 1007, 1012, 1040, 1045, 1050, 1055, 1060].map(Some);
    assert_eq!(ms[..9], want);
    assert_eq!(ms[9..], [None; 3]);
    for (a, b) in ms.iter().zip(theirs) {
        // ffprobe can work out times from the length of the sound, but must not contradict.
        if let (Some(a), Some(b)) = (a, b) {
            assert_eq!(*a, (b * 1000.0).round() as u64);
        }
    }
    assert!(packets[..8].iter().all(|p| p.duration == Some(450)));
    assert!(packets[8..].iter().all(|p| p.duration.is_none()));
}

/// Packed with zlib (by FFmpeg's PNG writer), and with the beginning removed.
#[test]
fn packade_ramar() {
    let input = "testsrc2=s=64x48:d=1:r=1";
    let from = ["-f", "lavfi", "-i", input, "-frames:v", "1", "-pix_fmt", "gray"];
    let raw = ffmpeg(&[&from[..], &["-f", "rawvideo"]].concat(), &[]);
    let png = ffmpeg(&[&from[..], &["-c:v", "png", "-pred", "none", "-f", "image2pipe"]].concat(), &[]);
    let at = png.windows(4).position(|w| w == b"IDAT").unwrap();
    let length = u32::from_be_bytes(png[at - 4..at].try_into().unwrap()) as usize;
    let packed = &png[at + 4..at + 4 + length];
    // PNG puts a zero before each row.
    let plain: Vec<u8> = raw.chunks(64).flat_map(|r| [&[0], r].concat()).collect();

    let encoding = |order, scope, algorithm, settings: &[u8]| {
        el(0x6240, &[num(0x5031, order), num(0x5032, scope), num(0x5033, 0),
            el(0x5034, &[num(0x4254, algorithm), el(0x4255, settings)].concat())].concat())
    };
    // Empty elements mean defaults: order zero, all frames, zlib.
    let zlib = el(0x6d80, &el(0x6240, &el(0x5034, &[])));
    let stripped = el(0x6d80, &encoding(0, 1, 3, &[9, 8, 7, 6]));
    let private = [el(0x6d80, &encoding(0, 3, 0, &[])), el(0x63a2, packed)];
    let data = file(&[
        head(1_000_000, &[sound(1, &[zlib]), sound(2, &[stripped]), sound(3, &private)]),
        cluster(0, &[simple(1, 0, 0, packed), simple(2, 0, 0, &noise(500)), simple(2, 100, 2, &xiph(&[noise(10), noise(20)])),
            simple(3, 0, 0, packed)]),
    ]);
    let (demuxer, packets, _) = both("packade", &data);
    assert_eq!(demuxer.tracks()[2].private, plain);
    assert!(packets[0].data == plain && packets[4].data == plain);
    assert_eq!(packets[1].data[..4], [9, 8, 7, 6]);

    // Two in a row: first the beginning was removed, then it was packed. Undone backward.
    let double = el(0x6d80, &[encoding(0, 1, 3, &[1, 2]), encoding(1, 1, 0, &[])].concat());
    let data = file(&[head(1_000_000, &[sound(1, &[double])]), cluster(0, &[simple(1, 0, 0, packed)])]);
    assert_eq!(read(&data, 100).1[0].data, [&[1, 2], &plain[..]].concat());

    // What we cannot unpack is not handed out, and the track cannot be selected.
    for odd in [encoding(0, 1, 1, &[]), encoding(0, 1, 2, &[]), el(0x6240, &num(0x5033, 1))] {
        let tracks = [sound(1, &[el(0x6d80, &odd)]), sound(2, &[])];
        let data = file(&[head(1_000_000, &tracks), cluster(0, &[simple(1, 0, 0, &noise(9)), simple(2, 0, 0, &noise(8))])]);
        let (demuxer, packets) = read(&data, 100);
        assert_eq!(demuxer.tracks()[0].codec, Codec::Unknown(0));
        assert_eq!(packets.len(), 1);
        assert_eq!(packets[0].track, 2);
    }
    // A broken frame is marked on the next one.
    let mut bad = packed.to_vec();
    bad[length / 2] ^= 0x55;
    let zlib = el(0x6d80, &el(0x6240, &el(0x5034, &[])));
    let data = file(&[head(1_000_000, &[sound(1, &[zlib])]), cluster(0, &[simple(1, 0, 0, &bad), simple(1, 9, 0, packed)])]);
    let (demuxer, packets) = read(&data, 100);
    assert_eq!((demuxer.losses, packets.len(), packets[0].discontinuity), (1, 1, true));
}

#[test]
fn finare_klocka_an_millisekunder() {
    // One step per audio sample at 48 kHz: 20833 ns, rounded in the file.
    let blocks: Vec<_> = (0..30).map(|n| simple(1, n * 1001, 0, &noise(100))).collect();
    let data = file(&[head(20_833, &[sound(1, &[])]), cluster(5_000_000, &blocks)]);
    let (_, packets, theirs) = both("fin", &data);
    for (n, (packet, theirs)) in packets.iter().zip(theirs).enumerate() {
        let exact = (5_000_000 + n as u64 * 1001) as f64 * 20_833e-9;
        let ours = packet.pts.unwrap() as f64 / 90_000.0;
        assert!((ours - exact).abs() < 5.6e-6, "{ours} {exact}");
        assert!((ours - theirs.unwrap()).abs() < 7e-6);
    }
}

#[test]
fn falten_i_ett_spar() {
    let track = sound(1, &[num(0x88, 0), num(0x55aa, 1), num(0x56aa, 6_500_000), num(0x56bb, 80_000_000),
        el(0x22b59c, b"swe"), el(0x22b59d, b"sv-SE"), el(0x536e, "Åsa\0\0".as_bytes()), num(0x23e383, 20_000_000)]);
    let off = sound(2, &[num(0xb9, 0)]);
    let padded = el(0xa0, &[el(0xa1, &block(1, 20, 0, &noise(50))), el(0x75a2, &7_000_000i32.to_be_bytes()), num(0xfb, 0)].concat());
    let start = el(0xa0, &[el(0xa1, &block(1, 40, 0, &noise(51))), el(0x75a2, &(-2_000_000i32).to_be_bytes())].concat());
    let data = file(&[head(1_000_000, &[track, off, sound(3, &[])]), cluster(0, &[simple(1, 0, 0, &noise(40)), padded, start])]);
    let (demuxer, packets) = read(&data, 10);
    let [track, plain] = demuxer.tracks() else { panic!("avstängda spår ska inte vara med") };
    assert_eq!((track.language.as_deref(), track.name.as_deref()), (Some("sv-SE"), Some("Åsa")));
    assert_eq!((track.default, track.forced, track.seek_pre_roll), (false, true, 80_000_000));
    assert_eq!((plain.language.as_deref(), plain.default, plain.forced), (Some("eng"), true, false));
    // 6.5 ms before zero: the time starts at zero and what comes before is to be removed.
    assert_eq!((packets[0].pts, packets[0].trim_start, packets[0].keyframe), (Some(0), 6_500_000, true));
    assert_eq!((packets[1].pts, packets[1].trim_end, packets[1].keyframe), (Some(1215), 7_000_000, false));
    assert_eq!((packets[2].trim_start, packets[2].duration), (2_000_000, Some(1800)));
}

#[test]
fn bifogade_filer_tar_inget_minne() {
    let attachment = el(0x1941a469, &vec![0x1f; 40 << 20]);
    let data = file(&[head(1_000_000, &[sound(1, &[])]), attachment, el(0xec, &vec![0; 1 << 20]), cluster(0, &[simple(1, 0, 0, &noise(99))])]);
    let mut packets = Vec::new();
    let used = peak(|| packets = read(&data, 4096).1);
    assert_eq!(packets.len(), 1);
    assert!(used < 100_000, "{used}");
}

#[test]
fn pahittade_langder_tar_inget_minne() {
    let start = [ebml(), unknown(0x18538067, &head(1_000_000, &[sound(1, &[])])), unknown(0x1f43b675, &num(0xe7, 0))].concat();
    // Claims to be 60 MB but ends after a few bytes.
    for id in [0xa3, 0xa0, 0x1c53bb6b] {
        let lie = [name(id), (60u64 << 20 | 1 << 56).to_be_bytes().to_vec(), vec![0x81, 0, 0, 0x80, 1, 2, 3]].concat();
        let data = [&start[..], &lie].concat();
        let used = peak(|| drop(read(&data, 100)));
        assert!(used < 100_000, "{used}");
    }
    // 256 frames that each are to get a long beginning back.
    let settings = el(0x6d80, &el(0x6240, &el(0x5034, &[num(0x4254, 3), el(0x4255, &vec![1; 1 << 20])].concat())));
    let lace = [vec![255], vec![0; 256]].concat();
    let data = file(&[head(1_000_000, &[sound(1, &[settings])]), cluster(0, &[simple(1, 0, 4, &lace)])]);
    let used = peak(|| drop(read(&data, 4096)));
    assert!(used < 5 << 20, "{used}");
}

#[test]
fn hittar_tillbaka_efter_skrap() {
    let clusters: Vec<_> = (0..10).map(|n| cluster(n * 100, &[simple(1, 0, 0, &noise(300)), simple(1, 50, 0, &noise(301))])).collect();
    let start = [ebml(), unknown(0x18538067, &head(1_000_000, &[sound(1, &[])]))].concat();
    let clean = [&start[..], &clusters.concat()].concat();
    let whole = read(&clean, 100).1;
    // Garbage between two clusters, with a false cluster name in it.
    let junk = [&[0, 0, 7, 0x1f, 0x43, 0xb6, 0x75, 0x81, 3][..], &noise(200)].concat();
    let dirty = [&start[..], &clusters[..4].concat(), &junk, &clusters[4..].concat()].concat();
    for chunk in [1, 50, dirty.len()] {
        let (demuxer, packets) = read(&dirty, chunk);
        assert_eq!(demuxer.skipped, junk.len() as u64);
        assert!(packets[8].discontinuity && packets.iter().filter(|p| p.discontinuity).count() == 1);
        assert!(packets.iter().map(|p| (&p.data, p.pts)).eq(whole.iter().map(|p| (&p.data, p.pts))), "{chunk}");
    }
    // A gap in the middle of a cluster: the rest is included, except what was in the way.
    let at = start.len() + clusters[0].len() * 4 + 200;
    let cut = [&clean[..at], &clean[at + 200..]].concat();
    let packets = read(&cut, 100).1;
    assert!(packets.len() >= 17);
    assert!(packets[packets.len() - 8..].iter().map(|p| &p.data).eq(whole[12..].iter().map(|p| &p.data)));
}

/// A large file without an index, with a long way between the key frames.
#[test]
fn hoppar_utan_register_i_en_stor_fil() {
    let video = el(0xae, &[num(0xd7, 1), num(0x83, 1), el(0x86, b"V_MPEG2")].concat());
    let mut data = [ebml(), unknown(0x18538067, &head(1_000_000, &[video, sound(2, &[])]))].concat();
    for n in 0..300u64 {
        // Every fortieth is a key frame: about 8 MB between them. The sound is in clusters of its own.
        let time = n * 500;
        let key = if n % 40 == 0 { 0x80 } else { 0 };
        data.extend(cluster(time, &[el(0xa3, &block(1, 0, key, &noise(200_000 + n as usize)))]));
        data.extend(cluster(time + 10, &[simple(2, 0, 0, &noise(100))]));
    }
    let mut demuxer = MkvDemuxer::new();
    let (mut most, mut most_read) = (0, 0);
    for target in [149_000u64, 0, 100_000, 99_999, 19_999, 20_000, 60_001, 1_000_000, 45_678] {
        demuxer.seek(target * 90, Some(data.len() as u64));
        let (mut at, mut jumps, mut fed) = (0, 0, 0);
        let first = loop {
            if let Some(offset) = demuxer.jump() {
                at = offset as usize;
                jumps += 1;
            }
            let part = &data[at.min(data.len())..data.len().min(at + 65_536)];
            if part.is_empty() { demuxer.finish() } else { demuxer.push(part) }
            at += part.len();
            fed += part.len();
            if let Some(packet) = std::iter::from_fn(|| demuxer.next_packet()).find(|p| p.track == 1) {
                break packet;
            }
            assert!(jumps < 60);
        };
        let want = (target / 500).min(299) / 40 * 40;
        assert_eq!((first.pts, first.data.len() as u64), (Some(want * 500 * 90), 200_000 + want), "{target}");
        (most, most_read) = (most.max(jumps), most_read.max(fed));
    }
    assert!(most <= 12 && most_read < 14 << 20, "{most} hopp och {most_read} byte");
    println!("{} MB: som mest {most} hopp och {} MB läst", data.len() >> 20, most_read >> 20);
}

fn random(seed: &mut u64) -> usize {
    *seed ^= *seed << 13;
    *seed ^= *seed >> 7;
    *seed ^= *seed << 17;
    (*seed >> 11) as usize
}

/// Seeks around in broken files, with a limit on the number of rounds and on the memory.
fn torture(data: &[u8], seed: &mut u64) {
    let used = peak(|| {
        let mut demuxer = MkvDemuxer::new();
        let (mut at, mut fed) = (0, 0);
        let mut seeks = 0;
        let chunk = 1 + random(seed) % 5000;
        loop {
            let end = data.len().min(at + chunk);
            if at < end {
                demuxer.push(&data[at..end]);
                fed += end - at;
                at = end;
            } else {
                demuxer.finish();
                fed += 100;
            }
            while demuxer.next_packet().is_some() {}
            if let Some(offset) = demuxer.jump() {
                at = offset.min(data.len() as u64) as usize;
            } else if at == data.len() {
                if seeks == 4 {
                    break;
                }
                seeks += 1;
                let length = (random(seed).is_multiple_of(2)).then_some(data.len() as u64);
                demuxer.seek((random(seed) % 700_000) as u64, length);
                at = demuxer.jump().map_or(at, |o| o.min(data.len() as u64) as usize);
            }
            assert!(fed < 60 * data.len() + 100_000, "tar aldrig slut");
        }
    });
    assert!(used < 4 * data.len() as isize + (4 << 20), "{used} bytes för en fil på {}", data.len());
}

#[test]
fn trasig_data_kraschar_inte() {
    let source = |extra: &[&str]| {
        let out = Temp::new(&format!("trasig{}.mkv", extra.len()));
        let args = ["-f", "lavfi", "-i", "testsrc2=s=160x120:r=25:d=6", "-f", "lavfi", "-i", "sine=r=48000:d=6", "-c:v", "libx264",
            "-preset", "veryfast", "-g", "10", "-c:a", "aac"];
        ffmpeg(&[&args[..], extra, &["-y", &out.0, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
        out.read()
    };
    let film = source(&[]);
    let live = source(&["-live", "1"]);
    let frames: Vec<_> = (0..200).map(noise).collect();
    let built = file(&[
        head(1_000_000, &[sound(1, &[]), sound(2, &[el(0x6d80, &el(0x6240, &el(0x5034, &[])))])]),
        cluster(0, &[simple(1, 0, 2, &xiph(&frames)), simple(1, 9, 6, &ebml_lace(&frames, 1)), simple(2, 0, 6, &ebml_lace(&frames, 0))]),
        cluster(3000, &[el(0xa0, &[el(0xa1, &block(1, 0, 6, &ebml_lace(&frames, 0))), num(0x9b, 77)].concat())]),
    ]);
    std::thread::scope(|scope| {
        for part in 0..8u64 {
            let sources = [&film, &live, &built];
            scope.spawn(move || {
                let mut seed = 0x9e37_79b9_7f4a_7c15 ^ (part + 1);
                for round in 0..1500 {
                    let mut broken = sources[round % 3].clone();
                    // Every third time only in the beginning, where most things are controlled.
                    let reach = if round % 9 < 3 { broken.len().min(1500) } else { broken.len() };
                    for _ in 0..1 + random(&mut seed) % 60 {
                        let at = random(&mut seed) % reach;
                        broken[at] = random(&mut seed) as u8;
                    }
                    if round % 4 == 0 {
                        broken.truncate(random(&mut seed) % broken.len());
                    }
                    if round % 5 == 0 && broken.len() > 1000 {
                        let from = random(&mut seed) % (broken.len() - 500);
                        broken.drain(from..from + random(&mut seed) % 500);
                    }
                    torture(&broken, &mut seed);
                }
            });
        }
    });
}
