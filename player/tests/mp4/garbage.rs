//! Damaged files: no crash, nothing that never ends, and no unbounded memory. The randomness is the
//! same every time.
use super::built::{bx, ftyp, full, moov, picture, sound, track};
use super::{film, play};
use dopeplayer::demux::{Demuxer, mp4::Mp4Demuxer};
use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;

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

fn random(seed: &mut u64) -> usize {
    *seed ^= *seed << 13;
    *seed ^= *seed >> 7;
    *seed ^= *seed << 17;
    (*seed >> 8) as usize
}

fn torture(data: &[u8], seed: &mut u64) {
    let forward = random(seed).is_multiple_of(3);
    let used = peak(|| {
        let mut demuxer = if forward { Mp4Demuxer::forward_only() } else { Mp4Demuxer::new() };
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
                assert!(!forward, "kan inte hoppa");
                at = offset.min(data.len() as u64) as usize;
            } else if at == data.len() {
                if seeks == 4 {
                    break;
                }
                seeks += 1;
                if forward {
                    if seeks % 2 == 0 { demuxer.discontinuity() } else { demuxer.boundary() }
                    at = 0;
                    continue;
                }
                let length = (random(seed).is_multiple_of(2)).then_some(data.len() as u64);
                demuxer.seek((random(seed) % 700_000) as u64, length);
                at = demuxer.jump().map_or(at, |o| o.min(data.len() as u64) as usize);
            }
            assert!(fed < 100 * data.len() + 100_000, "tar aldrig slut");
        }
    });
    assert!(used < 8 * data.len() as isize + (4 << 20), "{used} bytes för en fil på {}", data.len());
}

/// Where the headers are: damage does the most there.
fn heads(data: &[u8]) -> Vec<(usize, usize)> {
    let (mut at, mut found) = (0, Vec::new());
    while let Some(head) = data.get(at..at + 8) {
        let size = u32::from_be_bytes(head[..4].try_into().unwrap()) as usize;
        if &head[4..] != b"mdat" {
            found.push((at, size));
        }
        at += size.max(8);
    }
    found
}

#[test]
fn trasig_data_kraschar_inte() {
    let codecs = "-map 0 -map 1 -c:v libx264 -preset veryfast -g 10 -b:v 200k -c:a aac";
    let sources: Vec<Vec<u8>> = [
        ("trasig-sist.mp4", format!("{codecs} -map 2 -c:s mov_text")),
        ("trasig-forst.mov", "-map 0 -map 1 -c:v mpeg2video -b:v 200k -bf 2 -c:a pcm_s16le -ar 8000 -movflags faststart".into()),
        ("trasig-bitar.mp4", format!("{codecs} -movflags frag_keyframe+empty_moov")),
        ("trasig-sidx.mp4", format!("{codecs} -movflags frag_keyframe+empty_moov+dash+global_sidx")),
        ("trasig-blandad.mp4", format!("{codecs} -movflags frag_keyframe")),
    ]
    .iter()
    .map(|(name, args)| film(name, args).read())
    .collect();
    let mut sources = sources;
    sources.push(super::kapitel::film("trasiga-kapitel.mp4", &[]));
    std::thread::scope(|scope| {
        for part in 0..6u64 {
            let sources = &sources;
            scope.spawn(move || {
                let mut seed = 0x9e37_79b9_7f4a_7c15 ^ (part + 1);
                for round in 0..1000 {
                    let mut broken = sources[round % sources.len()].clone();
                    let heads = heads(&broken);
                    for _ in 0..1 + random(&mut seed) % 40 {
                        // Usually in a header, otherwise anywhere.
                        let (from, size) = heads[random(&mut seed) % heads.len()];
                        let whole = random(&mut seed).is_multiple_of(4);
                        let (from, size) = if whole { (0, broken.len()) } else { (from, size) };
                        let at = (from + random(&mut seed) % size.max(1)).min(broken.len() - 1);
                        let end = broken.len().min(at + 4);
                        match random(&mut seed) % 6 {
                            0 => broken[at] ^= 1 << (random(&mut seed) % 8),
                            1 => broken[at..end].fill(0xff),
                            2 => broken[at..end].fill(0),
                            3 => broken[at] = random(&mut seed) as u8,
                            4 => {
                                let to = broken.len().min(at + random(&mut seed) % 3000);
                                broken.drain(at..to);
                            }
                            _ => {
                                let to = broken.len().min(at + random(&mut seed) % 3000);
                                let copy = broken[at..to].to_vec();
                                broken.splice(at..at, copy);
                            }
                        }
                        if broken.len() < 100 {
                            break;
                        }
                    }
                    torture(&broken, &mut seed);
                }
            });
        }
    });
}

/// Tables that claim there are billions of samples must not take space or time.
#[test]
fn elaka_tabeller() {
    let most = u32::MAX;
    let table = |stts: &[u32], stsc: &[u32], stsz: &[u32], stco: &[u32]| {
        [full(b"stts", 0, 0, stts), full(b"stsc", 0, 0, stsc), full(b"stsz", 0, 0, stsz), full(b"stco", 0, 0, stco)]
    };
    let edits = |list: &[u32]| bx(b"edts", &[&full(b"elst", 0, 0, &[&[list.len() as u32 / 3], list].concat())]);
    let repeated: Vec<u32> = (0..20_000).flat_map(|_| [most / 2, 0, 0x1_0000]).collect();
    let normal = table(&[1, 10, 40], &[1, 1, 10, 1], &[50, 10], &[1, 40]);
    let cases = [
        ("miljarder prov", table(&[1, most, 1], &[1, 1, most, 1], &[1, most], &[1, 0]), Vec::new()),
        ("tomma prov", table(&[1, most, 1], &[1, 1, most, 1], &[0, most], &[1, 0]), Vec::new()),
        ("långa tider", table(&[2, most, most / 3, most, most], &[1, 1, 10, 1], &[50, 10], &[1, 40]), Vec::new()),
        ("samma om igen", normal.clone(), edits(&repeated)),
        ("enorma prov", table(&[1, 10, 40], &[1, 1, 10, 1], &[most, 10], &[1, most]), Vec::new()),
        ("inga klumpar", table(&[1, 10, 40], &[0], &[50, 10], &[0]), Vec::new()),
    ];
    for (name, tables, outer) in cases {
        for (medium, entry) in [(b"vide", picture(b"vp08", &[])), (b"soun", sound(b"sowt", 8000, &[]))] {
            let movie = moov(&[track(1, medium, 1000, &entry, &tables, &outer)]);
            let file = [ftyp(), movie, bx(b"mdat", &[&[7; 5000]])].concat();
            let start = std::time::Instant::now();
            let (mut packets, mut size) = (0, 0);
            let used = peak(|| {
                let mut demuxer = Mp4Demuxer::new();
                // One step at a time, so that nothing piles up.
                let played = play(&mut demuxer, &file, 4096);
                (packets, size) = (played.packets.len(), played.packets.iter().map(|p| p.data.len()).sum());
                demuxer.seek(100, Some(file.len() as u64));
                play(&mut demuxer, &file, 4096);
            });
            println!("{name}: {packets} paket, {size} bytes, {used} bytes minne, {:?}", start.elapsed());
            assert!(start.elapsed().as_secs() < 3, "{name}");
            assert!(used < 4 << 20, "{name} {used}");
        }
    }
    // Fragments with many samples without content, over and over.
    let trex = full(b"trex", 0, 0, &[1, 1, 1, 1, 0]);
    let empty = table(&[0], &[0], &[0, 0], &[0]);
    let start = [ftyp(), moov(&[track(1, b"vide", 1000, &picture(b"vp08", &[]), &empty, &[]), bx(b"mvex", &[&trex])])].concat();
    let runs: Vec<u8> = (0..1000).flat_map(|_| full(b"trun", 0, 0, &[most])).collect();
    let moof = bx(b"moof", &[&bx(b"traf", &[&full(b"tfhd", 0, 0x2_0000, &[1]), &runs])]);
    let file = [start, moof.repeat(20)].concat();
    let began = std::time::Instant::now();
    let used = peak(|| {
        play(&mut Mp4Demuxer::new(), &file, 4096);
    });
    assert!(began.elapsed().as_secs() < 3 && used < 4 << 20, "{used} {:?}", began.elapsed());
}
