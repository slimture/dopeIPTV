//! Memory: the decoders keep their limit, the viewer is told when the picture does not fit, and nothing
//! is left behind after a channel. Everything requested is counted here, byte by byte.
use dopeplayer::audio::silent::Silent;
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto};
use dopeplayer::net::Cause;
use dopeplayer::player::{Player, Poll, Source};
use dopeplayer::video::{Decoder, Picture, Samples, budget};
use std::alloc::{GlobalAlloc, Layout, System};
use std::io::Cursor;
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

mod common;
use common::ffmpeg;
#[path = "minne/filer.rs"]
mod filer;
#[path = "minne/kvar.rs"]
mod kvar;

struct Counting;

static NOW: AtomicUsize = AtomicUsize::new(0);
static MOST: AtomicUsize = AtomicUsize::new(0);

fn add(size: usize) {
    MOST.fetch_max(NOW.fetch_add(size, Relaxed) + size, Relaxed);
}

// SAFETY: everything is passed on to the system's allocator, and is only counted.
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        add(layout.size());
        // SAFETY: the caller's promise.
        unsafe { System.alloc(layout) }
    }

    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        add(layout.size());
        // SAFETY: the caller's promise.
        unsafe { System.alloc_zeroed(layout) }
    }

    unsafe fn dealloc(&self, data: *mut u8, layout: Layout) {
        NOW.fetch_sub(layout.size(), Relaxed);
        // SAFETY: the caller's promise.
        unsafe { System.dealloc(data, layout) }
    }

    unsafe fn realloc(&self, data: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        add(size);
        NOW.fetch_sub(layout.size(), Relaxed);
        // SAFETY: the caller's promise.
        unsafe { System.realloc(data, layout, size) }
    }
}

#[global_allocator]
static COUNTING: Counting = Counting;

/// One test at a time, because the counter is shared.
fn alone() -> MutexGuard<'static, ()> {
    static LOCK: Mutex<()> = Mutex::new(());
    LOCK.lock().unwrap_or_else(|e| e.into_inner())
}

/// The most bytes taken at once while `run` ran, beyond what was there already.
fn most<T>(run: impl FnOnce() -> T) -> (T, usize) {
    let before = NOW.load(Relaxed);
    MOST.store(before, Relaxed);
    let out = run();
    (out, MOST.load(Relaxed) - before)
}

const MB: usize = 1 << 20;

fn mb(bytes: usize) -> f64 {
    bytes as f64 / MB as f64
}

struct Stream {
    codec: Codec,
    private: Vec<u8>,
    packets: Vec<Packet>,
}

fn coded(size: &str, frames: u32, args: &[&str]) -> Stream {
    let source = format!("testsrc2=size={size}:rate=25");
    let frames = frames.to_string();
    let file = ffmpeg(&[&["-f", "lavfi", "-i", &source, "-frames:v", &frames][..], args, &["-f", "matroska"]].concat(), &[]);
    let mut demuxer = Auto::new(None, Default::default());
    file.chunks(20_000).for_each(|piece| demuxer.push(piece));
    demuxer.finish();
    let packets = std::iter::from_fn(|| demuxer.next_packet()).collect();
    let track = &demuxer.tracks()[0];
    Stream { codec: track.codec, private: track.private.to_vec(), packets }
}

fn sum(picture: &Picture) -> u64 {
    let mut sum = 0u64;
    let mut add = |v: u64| sum = (sum ^ v).wrapping_mul(0x100_0000_01b3).rotate_left(5);
    for view in (0..3).map(|i| picture.plane(i)) {
        for y in 0..view.height {
            let row = y * view.stride..y * view.stride + view.width;
            match view.samples {
                Samples::U8(s) => s[row].iter().for_each(|&v| add(v.into())),
                Samples::U16(s) => s[row].iter().for_each(|&v| add(v.into())),
            }
        }
    }
    sum
}

struct Played {
    sums: Vec<u64>,
    refused: u64,
    most: usize,
}

/// Decodes everything. The viewer holds `held` pictures, like the player's queue.
fn decode(stream: &Stream, limit: usize, threads: usize, held: usize, check: bool) -> Played {
    let ((sums, refused), most) = most(|| {
        let mut decoder = Decoder::with_threads(stream.codec, &stream.private, threads).unwrap();
        decoder.set_memory(limit);
        let mut queue: std::collections::VecDeque<Arc<Picture>> = Default::default();
        let mut sums = Vec::new();
        let mut take = |decoder: &mut Decoder, wait: bool| {
            while let Some(picture) = decoder.next_picture(wait) {
                sums.push(if check && !picture.damaged { sum(&picture) } else { 0 });
                queue.push_back(picture);
                while queue.len() > held {
                    queue.pop_front();
                }
            }
        };
        for packet in &stream.packets {
            decoder.push(packet);
            take(&mut decoder, false);
        }
        decoder.finish();
        take(&mut decoder, true);
        let refused = decoder.refused();
        (sums, refused)
    });
    Played { sums, refused, most }
}

/// All formats that have a limit, with much to keep track of. `deep`: only those in 10 bits.
fn formats(size: &'static str, frames: u32, deep: bool) -> impl Iterator<Item = (&'static str, Stream)> {
    const X264: &[&str] = &["-c:v", "libx264", "-preset", "veryfast", "-refs", "5", "-bf", "3", "-pix_fmt"];
    const X265: &[&str] = &["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:pools=4:frame-threads=1:keyint=30:bframes=3:ref=5", "-pix_fmt"];
    const VP9: &[&str] = &["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1", "-pix_fmt"];
    const VP8: &[&str] = &["-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-pix_fmt"];
    const AV1: &[&str] = &["-c:v", "libsvtav1", "-preset", "12", "-pix_fmt"];
    let all = [
        ("H.264 8", X264), ("H.264 10", X264), ("HEVC 8", X265), ("HEVC 10", X265), ("VP9 8", VP9), ("VP9 10", VP9), ("VP8", VP8), ("AV1 10", AV1),
    ];
    all.into_iter().filter(move |f| !deep || f.0.ends_with("10")).map(move |(name, args)| {
        let pixels = if name.ends_with("10") { "yuv420p10le" } else { "yuv420p" };
        (name, coded(size, frames, &[args, &[pixels]].concat()))
    })
}

/// A limit that makes the pictures wait for each other changes nothing in them, and with the limit the
/// memory is kept. Too low a limit gives no pictures but nothing else either.
#[test]
fn granserna_haller_i_alla_format() {
    let _alone = alone();
    for (name, stream) in formats("1280x720", 40, false) {
        let free = decode(&stream, usize::MAX, 16, 2, true);
        assert_eq!((free.sums.len(), free.refused), (40, 0), "{name}");
        // A picture in 8 bits is 1.4 MB, and with deeper bits twice that.
        let limit = if name.ends_with("10") { 42 * MB } else { 28 * MB };
        for threads in [1, 2, 16] {
            let tight = decode(&stream, limit, threads, 2, true);
            println!("{name}, {threads} trådar: {:.1} MB av {:.0}, utan gräns {:.1}", mb(tight.most), mb(limit), mb(free.most));
            assert_eq!(tight.refused, 0, "{name} med {threads} trådar");
            assert!(tight.sums == free.sums, "{name} med {threads} trådar");
            assert!(tight.most < limit + 12 * MB, "{name}: {:.1} MB", mb(tight.most));
            let none = decode(&stream, MB, threads, 2, false);
            assert!(none.sums.is_empty() && none.refused > 0, "{name}: {} bilder, {} nekade", none.sums.len(), none.refused);
        }
    }
}

/// Everything is fed in before any picture is fetched. Finished pictures take the memory, so the rest
/// has to wait until they are fetched instead of being refused.
#[test]
fn det_som_inte_ryms_vantar_pa_att_bilderna_hamtas() {
    let _alone = alone();
    for (name, stream) in formats("1280x720", 40, false).filter(|f| f.0.starts_with("AV1") || f.0.starts_with("HEVC")) {
        let free = decode(&stream, usize::MAX, 16, 2, true);
        let limit = if name.ends_with("10") { 42 * MB } else { 28 * MB };
        for threads in [1, 2, 16] {
            let ((sums, refused), most) = most(|| {
                let mut decoder = Decoder::with_threads(stream.codec, &stream.private, threads).unwrap();
                decoder.set_memory(limit);
                stream.packets.iter().for_each(|packet| decoder.push(packet));
                decoder.finish();
                let mut queue = std::collections::VecDeque::new();
                let mut sums = Vec::new();
                while let Some(picture) = decoder.next_picture(true) {
                    sums.push(sum(&picture));
                    queue.push_back(picture);
                    if queue.len() > 2 {
                        queue.pop_front();
                    }
                }
                (sums, decoder.refused())
            });
            println!("{name}, {threads} trådar, allt på en gång: {:.1} MB, {} bilder och {refused} nekade", mb(most), sums.len());
            assert_eq!(refused, 0, "{name} med {threads} trådar");
            assert!(sums == free.sums, "{name} med {threads} trådar: {} bilder", sums.len());
            assert!(most < limit + 12 * MB, "{name}: {:.1} MB", mb(most));
        }
    }
}

/// A picture that is shown once more costs a few bytes in the stream, but with film grain a whole
/// picture in memory. They are made a few at a time, however many are requested before anyone fetches.
#[test]
fn samma_bild_med_korn_om_och_om_igen_haller_gransen() {
    let _alone = alone();
    let args = ["-c:v", "libsvtav1", "-preset", "12", "-svtav1-params", "film-grain=20", "-pix_fmt", "yuv420p10le"];
    let stream = coded("1280x720", 40, &args);
    let small = stream.packets.iter().position(|p| p.data.len() < 60).expect("ingen bild visas en gång till");
    let limit = 60 * MB;
    let ((shown, refused), most) = most(|| {
        let mut decoder = Decoder::with_threads(stream.codec, &stream.private, 8).unwrap();
        decoder.set_memory(limit);
        for packet in &stream.packets[..=small] {
            decoder.push(packet);
            while decoder.next_picture(true).is_some() {}
        }
        (0..300).for_each(|_| decoder.push(&stream.packets[small]));
        decoder.finish();
        (std::iter::from_fn(|| decoder.next_picture(true)).count(), decoder.refused())
    });
    println!("samma bild 300 gånger: {:.1} MB, {shown} bilder och {refused} nekade", mb(most));
    assert_eq!(refused, 0);
    assert!(shown > 0 && most < limit + 12 * MB, "{shown} bilder, {:.1} MB", mb(most));
}

/// Whoever feeds without releasing the pictures gets a no instead of the memory growing.
#[test]
fn den_som_haller_alla_bilder_far_nej() {
    let _alone = alone();
    for (name, stream) in formats("1280x720", 60, false) {
        for threads in [1, 16] {
            let limit = 48 * MB;
            let played = decode(&stream, limit, threads, usize::MAX, false);
            println!("{name}, {threads} trådar: {:.1} MB, {} bilder och {} nekade", mb(played.most), played.sums.len(), played.refused);
            assert!(played.refused > 0 && played.sums.len() > 5, "{name}");
            assert!(played.most < limit + 12 * MB, "{name}: {:.1} MB", mb(played.most));
        }
    }
}

/// With the ordinary limits: 8K in 10 bits works on a computer, and 4K in 10 bits on a phone, with the
/// player's queue and the maximum number of threads.
#[test]
fn det_vanliga_far_plats() {
    let _alone = alone();
    let phone = 768 * MB;
    for (size, limit, held) in [("3840x2160", phone, 5), ("7680x4320", 3 << 30, 5)] {
        for (name, stream) in formats(size, 24, true) {
            for threads in [4, 16] {
                let played = decode(&stream, limit, threads, held, false);
                println!("{size} {name}, {threads} trådar: {:.0} MB av {:.0}", mb(played.most), mb(limit));
                assert_eq!((played.sums.len(), played.refused), (24, 0), "{size} {name}");
                assert!(played.most < limit + limit / 8, "{size} {name}: {:.0} MB", mb(played.most));
            }
        }
    }
    assert_eq!(budget::USUAL, 3 << 30);
}

/// How much the worst that may be decoded takes, without a limit and with one. Run by hand: it takes
/// many GB, also in the encoders.
#[test]
#[ignore]
fn det_varsta() {
    let _alone = alone();
    let x265: &[&str] = &["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:pools=8:frame-threads=1:bframes=0:rc-lookahead=1:ref=16:allow-non-conformance=1:keyint=99", "-pix_fmt", "yuv444p12le"];
    let x264: &[&str] = &["-c:v", "libx264", "-preset", "ultrafast", "-refs", "16", "-bf", "0", "-rc-lookahead", "0", "-threads", "4", "-pix_fmt", "yuv444p10le"];
    let vp9: &[&str] = &["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-row-mt", "1", "-lag-in-frames", "0", "-pix_fmt", "yuv444p12le"];
    for (name, args) in [("HEVC 4:4:4 12", x265), ("H.264 4:4:4 10", x264), ("VP9 4:4:4 12", vp9)] {
        let stream = coded("8192x4320", 24, args);
        for threads in [1, 8, 24] {
            let [free, tight] = [usize::MAX, budget::USUAL].map(|limit| {
                let start = Instant::now();
                (decode(&stream, limit, threads, 5, false), start.elapsed())
            });
            let say = |p: &(Played, Duration)| format!("{:.2} GB, {} bilder, {} nekade, {:.1} s", p.0.most as f64 / 1e9, p.0.sums.len(), p.0.refused, p.1.as_secs_f64());
            println!("{name}, {threads} trådar: utan gräns {}; med {}", say(&free), say(&tight));
            assert!(tight.0.most < budget::USUAL + budget::USUAL / 8);
        }
    }
}

struct Watched {
    error: Option<String>,
    cause: Option<Cause>,
    shown: u64,
    failed: bool,
    position: f64,
}

/// Plays in real time until it ends.
fn watch(file: Vec<u8>, limit: usize) -> Watched {
    let player = Player::new(Box::new(|| Box::new(Silent::new(1.0))));
    player.limit_memory(Some(limit));
    player.change(Source::File(Box::new(Cursor::new(file))));
    let start = Instant::now();
    let (mut position, mut error) = (0f64, None);
    loop {
        assert!(start.elapsed() < Duration::from_secs(30), "spelaren fastnade");
        position = player.position().unwrap_or(0.0).max(position);
        error = error.or_else(|| player.error().zip(Some(player.cause())));
        match player.poll(Instant::now()) {
            Poll::Show(_) => {}
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(10))),
            Poll::Ended => break,
        }
    }
    let (error, cause) = error.map_or((None, None), |(e, c)| (Some(e), c));
    Watched { error, cause, shown: player.stats().shown, failed: player.has_failed(), position }
}

#[test]
fn tittaren_far_veta_och_ljudet_gar_vidare() {
    let _alone = alone();
    let vp9 = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8"];
    for (name, codec) in [
        ("H.264", &["-c:v", "libx264", "-preset", "veryfast"][..]), ("HEVC", &["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none"][..]),
        ("VP9", &vp9[..]), ("AV1", &["-c:v", "libsvtav1", "-preset", "12"][..]),
    ] {
        for sound in [true, false] {
            let mut args = vec!["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=4", "-f", "lavfi", "-i", "sine=duration=4", "-map", "0"];
            args.extend(if sound { &["-map", "1", "-c:a", "aac"][..] } else { &[] });
            args.extend(codec);
            args.extend(["-pix_fmt", "yuv420p", "-f", "matroska"]);
            let file = ffmpeg(&args, &[]);
            let seen = watch(file.clone(), MB);
            println!("{name}, ljud {sound}: {:?}, {} bilder, till {:.1} s", seen.error, seen.shown, seen.position);
            assert_eq!(seen.error, Some(format!("the picture can't be shown: {name} in this size needs more memory than the player may take")));
            assert_eq!((seen.cause, seen.shown, seen.failed), (Some(Cause::Format), 0, !sound), "{name}");
            assert!(!sound || seen.position > 3.5, "{name}: ljudet slutade vid {:.1} s", seen.position);
            if sound {
                let fine = watch(file, 256 * MB);
                assert!(fine.error.is_none() && fine.shown > 90, "{name}: {:?}, {} bilder", fine.error, fine.shown);
            }
        }
    }
}
