//! Broken streams. Whatever comes in, the decoder must not crash,
//! hang or grow without limit, and what comes out must be consistent.
use crate::konformans;
use crate::tools::{self, Random};
use dopeplayer::demux::Packet;
use dopeplayer::video::hevc::{Decoder, Frame};
use std::sync::OnceLock;
use std::sync::mpsc;
use std::time::Duration;

const SEED: u64 = 0x5eed_4e7c_0bad_2026;

/// Small streams from libx265 with different tools enabled, as NAL units
/// without start codes. With HEVC_KONFORMANS the test streams are included.
pub fn sources() -> &'static [Vec<Vec<u8>>] {
    static STREAMS: OnceLock<Vec<Vec<Vec<u8>>>> = OnceLock::new();
    STREAMS.get_or_init(|| {
        let options: [(&str, &[&str], &str); OWN] = [
            ("96x80", &[], "ctu=16:bframes=3:ref=3:keyint=12:min-keyint=12:open-gop=1:weightp=1:weightb=1:hash=1"),
            ("128x96", &[], "ctu=32:slices=2:bframes=0:keyint=10:tskip=1:cu-lossless=1:aq-mode=2"),
            ("128x128", &["-pix_fmt", "yuv420p10le"], "ctu=64:amp=1:rect=1:bframes=4:scaling-list=default:hash=3"),
            ("64x64", &["-pix_fmt", "yuv422p"], "ctu=16:bframes=2:keyint=8:hash=1"),
            ("80x64", &["-pix_fmt", "yuv444p12le"], "ctu=32:bframes=1:keyint=6:temporal-layers=1"),
        ];
        let split = |stream: &[u8]| tools::units(stream).into_iter().map(<[u8]>::to_vec).collect();
        let mut streams: Vec<Vec<Vec<u8>>> = options
            .iter()
            .map(|(size, options, params)| {
                split(&tools::encode_as(&format!("testsrc2=size={size}:rate=25"), 24, options, params, "hevc"))
            })
            .collect();
        // The largest test streams take too long for many rounds.
        streams.extend(konformans::streams().iter().filter(|(_, data)| data.len() < 300_000).map(|(_, data)| split(data)));
        streams
    })
}

/// This many of the streams come from libx265. They are small.
pub const OWN: usize = 5;

/// Damages the stream in one place. What is borrowed from other streams is taken
/// from `others`.
pub fn damage(r: &mut Random, nals: &mut Vec<Vec<u8>>, others: &[Vec<Vec<u8>>]) {
    if nals.is_empty() {
        return;
    }
    let at = r.below(nals.len());
    let length = nals[at].len();
    match r.below(14) {
        // Bits flip: in the header or anywhere.
        0..=5 if length > 0 => {
            let reach = if r.below(3) == 0 { length.min(40) } else { length };
            for _ in 0..1 + r.below(3) {
                let bit = r.below(8 * reach);
                nals[at][bit / 8] ^= 0x80 >> (bit % 8);
            }
        }
        // A byte becomes anything.
        6 if length > 0 => nals[at][r.below(length)] = r.below(256) as u8,
        // The unit ends early.
        7 => nals[at].truncate(r.below(length + 1)),
        // The unit disappears, comes twice or changes place.
        8 => drop(nals.remove(at)),
        9 => nals.insert(at, nals[at].clone()),
        10 => {
            let other = r.below(nals.len());
            nals.swap(at, other);
        }
        // A unit from another stream, for example other parameters.
        11 | 12 => {
            let from = &others[r.below(others.len())];
            let pick = if r.flag() { r.below(from.len().min(4)) } else { r.below(from.len()) };
            nals.insert(at, from[pick].clone());
        }
        // Garbage.
        _ => {
            let garbage = (0..r.below(60)).map(|_| r.below(256) as u8).collect();
            nals.insert(at, garbage);
        }
    }
}

fn packet(data: &[u8], pts: Option<u64>, discontinuity: bool) -> Packet {
    Packet { track: 0, pts, discontinuity, data: data.to_vec(), ..Packet::default() }
}

/// Feeds the stream in one of several ways, with random times and gaps.
fn feed(r: &mut Random, nals: &[Vec<u8>]) -> (Vec<Frame>, Decoder) {
    let mut decoder = Decoder::new();
    decoder.set_threads(tools::threads());
    let mut frames = Vec::new();
    let mut clock = 0;
    let mut time = |r: &mut Random| {
        clock += r.below(4000) as u64;
        (r.below(8) > 0).then_some(clock)
    };
    let mut drain = |decoder: &mut Decoder| frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    match r.below(3) {
        // A byte stream, cut anywhere.
        0 => {
            let stream = tools::stream(nals.iter().map(Vec::as_slice));
            let mut rest = &stream[..];
            while !rest.is_empty() {
                let most = [8, 200, 4000][r.below(3)];
                let (data, after) = rest.split_at((1 + r.below(most)).min(rest.len()));
                decoder.push(&packet(data, time(r), r.below(60) == 0));
                drain(&mut decoder);
                rest = after;
            }
        }
        // Packets that end between two units, as in a transport stream.
        1 => {
            let mut rest = nals;
            while !rest.is_empty() {
                let (units, after) = rest.split_at((1 + r.below(4)).min(rest.len()));
                decoder.push(&packet(&tools::stream(units.iter().map(Vec::as_slice)), time(r), r.below(40) == 0));
                drain(&mut decoder);
                rest = after;
            }
        }
        // Unit by unit.
        _ => {
            for nal in nals {
                match r.below(40) {
                    0 => decoder.discontinuity(),
                    1..=6 => decoder.end_of_access_unit(),
                    _ => {}
                }
                decoder.push_nal(nal, time(r));
                drain(&mut decoder);
            }
        }
    }
    decoder.finish();
    drain(&mut decoder);
    (frames, decoder)
}

/// What the rounds gave, so that the test does not pass while idling.
#[derive(Debug, Default)]
struct Totals {
    frames: usize,
    damaged: usize,
    whole: usize,
    hash_matches: u64,
    hash_mismatches: u64,
    refused: u64,
}

/// What must hold whatever came in.
fn sane(frames: &[Frame], decoder: &Decoder, units: usize, totals: &mut Totals) {
    assert!(frames.len() <= units, "{} bilder ur {units} enheter", frames.len());
    for frame in frames {
        let format = frame.format();
        let (x, y, w, h) = frame.crop;
        assert!(w > 0 && h > 0 && x + w <= format.width && y + h <= format.height, "beskärningen {:?} i {format:?}", frame.crop);
        for index in 0..if format.chroma == 0 { 1 } else { 3 } {
            let plane = frame.plane(index);
            assert_eq!((plane.width, plane.height), format.plane(index));
        }
        totals.damaged += usize::from(frame.damaged);
        totals.whole += usize::from(!frame.damaged);
    }
    totals.frames += frames.len();
    totals.hash_matches += decoder.hash_matches;
    totals.hash_mismatches += decoder.hash_mismatches;
    totals.refused += decoder.refused;
}

/// The content of the pictures and what is said about them, for comparisons.
fn summary(frames: &[Frame]) -> Vec<(Vec<u8>, bool, Option<u64>, i32)> {
    frames.iter().map(|frame| (tools::bytes(frame), frame.damaged, frame.pts, frame.poc)).collect()
}

/// One round: a stream, damaged and fed in a random way.
fn round(n: u64, totals: &mut Totals) {
    let mut r = Random::round(SEED, n);
    let mut nals = sources()[r.below(sources().len())].clone();
    // Every eighth stream may stay as it is.
    let untouched = r.below(8) == 0;
    if !untouched {
        for _ in 0..1 + r.below(6) {
            damage(&mut r, &mut nals, sources());
        }
    }
    let (frames, decoder) = feed(&mut r, &nals);
    sane(&frames, &decoder, nals.len(), totals);
    // The same bytes must give the same pictures however they are cut, when nothing in
    // the packets tells them apart.
    if n % 4 == 0 {
        let stream = tools::stream(nals.iter().map(Vec::as_slice));
        let (whole, _) = tools::decode(&[packet(&stream, None, false)]);
        let mut pieces = Vec::new();
        let mut rest = &stream[..];
        while !rest.is_empty() {
            let (data, after) = rest.split_at((1 + r.below(300)).min(rest.len()));
            pieces.push(packet(data, None, false));
            rest = after;
        }
        let (split, _) = tools::decode(&pieces);
        assert!(summary(&split) == summary(&whole), "styckningen ändrade något");
        if untouched {
            assert!(whole.iter().all(|frame| !frame.damaged), "en hel ström gav skadade bilder");
        }
    }
}

#[test]
fn trasiga_strommar() {
    // With HEVC_OMGANG set only that round is run, for debugging, and with
    // HEVC_OMGANGAR as many rounds as it says.
    let number = |name: &str| std::env::var(name).ok().map(|n| n.parse::<u64>().expect("a number"));
    let rounds = number("HEVC_OMGANGAR").unwrap_or(400);
    let only = number("HEVC_OMGANG");
    sources();
    // The rounds run in their own thread, so that one that hangs is noticed.
    let (report, progress) = mpsc::channel();
    let worker = std::thread::spawn(move || {
        let mut totals = Totals::default();
        for n in only.map_or(0..rounds, |n| n..n + 1) {
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| round(n, &mut totals)));
            if let Err(panic) = result {
                eprintln!("omgång {n} gick fel");
                std::panic::resume_unwind(panic);
            }
            let _ = report.send(n);
        }
        totals
    });
    let mut last = 0;
    loop {
        match progress.recv_timeout(Duration::from_secs(60)) {
            Ok(n) => last = n,
            Err(mpsc::RecvTimeoutError::Timeout) => panic!("omgången efter {last} hänger sig"),
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
    let totals = match worker.join() {
        Ok(totals) => totals,
        Err(panic) => std::panic::resume_unwind(panic),
    };
    eprintln!("trasiga strömmar, {rounds} omgångar: {totals:?}");
    if only.is_none() && rounds >= 400 {
        assert!(totals.frames > 2000 && totals.damaged > 500 && totals.whole > 500, "{totals:?}");
        assert!(totals.hash_matches > 100 && totals.hash_mismatches > 20, "{totals:?}");
    }
}
