//! Limits: what the worst a stream can come up with may cost in memory and
//! time.
use crate::tools::{self, Random, kind, units};
use crate::trasigt;
use dopeplayer::demux::Packet;
use dopeplayer::video::hevc::Decoder;
use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;
use std::time::Instant;

/// Counts the memory each thread has requested, so that a test sees its
/// own peak although other tests run at the same time.
struct Counting;

thread_local! {
    static NOW: Cell<usize> = const { Cell::new(0) };
    static PEAK: Cell<usize> = const { Cell::new(0) };
}

fn count(added: usize, removed: usize) {
    let _ = NOW.try_with(|now| {
        now.set((now.get() + added).saturating_sub(removed));
        let _ = PEAK.try_with(|peak| peak.set(peak.get().max(now.get())));
    });
}

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        count(layout.size(), 0);
        unsafe { System.alloc(layout) }
    }

    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        count(layout.size(), 0);
        unsafe { System.alloc_zeroed(layout) }
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        count(0, layout.size());
        unsafe { System.dealloc(ptr, layout) }
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        count(size, layout.size());
        unsafe { System.realloc(ptr, layout, size) }
    }
}

#[global_allocator]
static COUNTING: Counting = Counting;

const MIB: usize = 1 << 20;

/// What a run cost: most memory beyond what was there before, number of
/// pictures that came out, and bytes per second.
#[derive(Debug, Clone, Copy)]
struct Cost {
    peak: usize,
    frames: usize,
    speed: f64,
}

/// Feeds a new decoder, which decodes in this thread, with `first` and
/// then `total` bytes that `fill` puts in packets of `size` bytes. The pictures
/// are thrown away at once.
fn feed(first: &[u8], total: usize, size: usize, mut fill: impl FnMut(&mut Vec<u8>)) -> Cost {
    let mut packet = Packet { data: Vec::with_capacity(2 * size + first.len()), ..Packet::default() };
    let before = NOW.with(Cell::get);
    PEAK.with(|peak| peak.set(before));
    let started = Instant::now();
    let mut decoder = Decoder::new();
    packet.data.extend(first);
    let (mut fed, mut frames) = (0, 0);
    while fed < total {
        while packet.data.len() < size {
            fill(&mut packet.data);
        }
        fed += packet.data.len();
        decoder.push(&packet);
        frames += std::iter::from_fn(|| decoder.next_frame()).count();
        packet.data.clear();
    }
    decoder.finish();
    frames += std::iter::from_fn(|| decoder.next_frame()).count();
    Cost { peak: PEAK.with(Cell::get) - before, frames, speed: fed as f64 / started.elapsed().as_secs_f64() }
}

/// Puts the stream in the packets over and over, `step` bytes at a time.
fn looped(stream: &[u8], step: usize) -> impl FnMut(&mut Vec<u8>) {
    let mut at = 0;
    move |data| {
        let end = (at + step).min(stream.len());
        data.extend(&stream[at..end]);
        at = if end == stream.len() { 0 } else { end };
    }
}

#[test]
fn det_varsta_en_strom_kan_gora() {
    let mut costs: Vec<(&str, Cost)> = Vec::new();
    let mut run = |name: &'static str, cost: Cost| {
        let (peak, speed) = (cost.peak as f64 / MIB as f64, cost.speed / MIB as f64);
        eprintln!("{name}: {peak:.1} MiB som mest, {} bilder, {speed:.1} MiB/s", cost.frames);
        costs.push((name, cost));
    };
    // A slice from an IDR picture: type 19.
    let unit = [0, 0, 1, 19 << 1, 1];
    run("ingen startkod", feed(&[], 12 * MIB, 65536, |data| data.extend([0x55; 4096])));
    run("bara nollor", feed(&[], 12 * MIB, 65536, |data| data.extend([0; 4096])));
    run("en enhet utan slut", feed(&unit, 12 * MIB, 65536, |data| data.extend([0xaa; 4096])));
    run("en byte i taget", feed(&unit, MIB, 1, |data| data.push(0xaa)));
    run("tomma enheter", feed(&[], 12 * MIB, 65536, |data| data.extend([0, 0, 1])));
    run("skräp", feed(&[], 12 * MIB, 65536, |data| data.extend([0, 0, 1, 0x42, 0x01, 0xff, 0x26, 0xff])));

    // The same slice from the middle of the picture over and over: each one becomes a new
    // half picture.
    let stream = tools::encode_as("testsrc2=size=320x240:rate=25", 2, &[], "slices=4:bframes=0", "hevc");
    let all = units(&stream);
    let first = all.iter().position(|unit| kind(unit) == 19 || kind(unit) == 20).expect("ingen IDR-bild");
    assert!(all[first][2] & 0x80 != 0 && (1..4).all(|n| kind(all[first + n]) == kind(all[first]) && all[first + n][2] & 0x80 == 0));
    let start = tools::stream(all[..=first].iter().copied());
    let small = tools::stream([all[first + 1]]);
    run("skivor utan slut", feed(&start, 6 * MIB, 65536, |data| data.extend(&small)));

    // A picture that is larger than we accept: four slices of 6 MiB each.
    let mut huge = tools::stream(all[..first].iter().copied());
    for slice in &all[first..first + 4] {
        let mut padded = tools::stream([*slice]);
        padded.resize(6 * MIB, 0x55);
        huge.extend(padded);
    }
    run("en bild på 24 MiB", feed(&[], 72 * MIB, 65536, looped(&huge, 65536)));

    // Parameters over and over, and never a picture.
    let parameters = tools::stream(all[..first].iter().copied().filter(|unit| (32..=34).contains(&kind(unit))));
    run("bara parametrar", feed(&[], 12 * MIB, 65536, looped(&parameters, usize::MAX)));

    let cost = |name: &str| costs.iter().find(|(n, _)| *n == name).unwrap().1;
    // The limits are reached: a unit of 8 MiB, a picture of 16 MiB.
    assert!(cost("en enhet utan slut").peak >= 8 * MIB && cost("en bild på 24 MiB").peak >= 16 * MIB);
    assert!(cost("skivor utan slut").frames > 5000 && cost("en bild på 24 MiB").frames == 3);
    // And it never grows further than this.
    let worst = costs.iter().map(|(_, cost)| cost.peak).max().unwrap();
    assert!(worst <= 80 * MIB, "{} MiB", worst / MIB);
    // Nothing may get stuck. The measure is rough, since other tests run at the same time.
    for (name, cost) in &costs {
        assert!(cost.speed > 20_000.0, "{name}: {:.0} byte i sekunden", cost.speed);
    }
}

#[test]
fn minnet_vaxer_inte_med_strommens_langd() {
    let stream = tools::encode_as("testsrc2=size=320x240:rate=25", 24, &[], "bframes=3:keyint=12:ref=4:open-gop=1", "hevc");
    let short = feed(&[], 3 * stream.len(), 3000, looped(&stream, 1500));
    let long = feed(&[], 40 * stream.len(), 3000, looped(&stream, 1500));
    eprintln!("kort: {:.2} MiB och {} bilder, lång: {:.2} MiB och {} bilder", short.peak as f64 / MIB as f64, short.frames, long.peak as f64 / MIB as f64, long.frames);
    assert!(short.frames >= 60 && long.frames >= 900);
    assert!(long.peak <= short.peak + short.peak / 8, "{} och {}", short.peak, long.peak);
    // The pictures are 115 kB: the picture buffer, what is waiting to be
    // reused and the working memory fit with a good margin.
    assert!(long.peak < 6 * MIB, "{} byte", long.peak);
}

#[test]
fn trasiga_strommar_haller_sig_inom_ramarna() {
    let sources = &trasigt::sources()[..trasigt::OWN];
    let (mut worst, mut frames) = (0, 0);
    for n in 0..150 {
        let mut r = Random::round(0x6772_616e, n);
        let mut nals = sources[r.below(sources.len())].clone();
        for _ in 0..1 + r.below(6) {
            trasigt::damage(&mut r, &mut nals, sources);
        }
        let stream = tools::stream(nals.iter().map(Vec::as_slice));
        let cost = feed(&[], 2 * stream.len(), 1 + r.below(3000), looped(&stream, 1 + r.below(3000)));
        worst = worst.max(cost.peak);
        frames += cost.frames;
    }
    eprintln!("150 trasiga strömmar: {:.2} MiB som mest, {frames} bilder", worst as f64 / MIB as f64);
    assert!(frames > 2000);
    // The largest pictures are 128x128 with 16 bits per pixel: 49 kB.
    assert!(worst < 4 * MIB, "{worst} byte");
}
