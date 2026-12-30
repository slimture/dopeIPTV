//! Broken streams. Whatever comes in the decoder must not crash, hang or grow without limit, and the
//! next key frame makes everything whole.
use crate::kodade::encode;
use crate::slump::{BASE, Kind, Random, stream};
use crate::slump8;
use crate::tools::{Decoder, packets};
use dopeplayer::video::vp9::Frame;
use dopeplayer::video::{vp8, vp9};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Once, OnceLock};
use std::time::Duration;

static PANICS: AtomicUsize = AtomicUsize::new(0);

/// The decoder catches its own errors. Here they are counted, because they must not exist.
pub fn count_panics() {
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        let before = std::panic::take_hook();
        std::panic::set_hook(Box::new(move |info| {
            if info.location().is_some_and(|l| l.file().contains("video/vp")) {
                PANICS.fetch_add(1, Ordering::Relaxed);
            }
            before(info);
        }));
    });
}

pub fn no_panics() {
    assert_eq!(PANICS.load(Ordering::Relaxed), 0, "avkodaren snubblade");
}

const MOVING: &str = "testsrc2=size=176x144:rate=25";

/// The decoder and the streams to corrupt for it.
trait Codec: Decoder {
    /// Encoded streams. The first has several key frames.
    fn sources() -> &'static [Vec<Vec<u8>>];
    /// One of them, or random data.
    fn source(r: &mut Random) -> Vec<Vec<u8>>;
}

impl Codec for vp9::Decoder {
    fn sources() -> &'static [Vec<Vec<u8>>] {
        static SOURCES: OnceLock<Vec<Vec<Vec<u8>>>> = OnceLock::new();
        SOURCES.get_or_init(|| {
            let clip = |options: &[&str]| packets(&encode(MOVING, 30, "webm", "libvpx-vp9", options));
            vec![
                clip(&["-g", "12", "-auto-alt-ref", "1", "-lag-in-frames", "10"]),
                clip(&["-g", "15", "-error-resilient", "1", "-pix_fmt", "yuv444p"]),
                clip(&["-g", "100", "-pix_fmt", "yuv420p10le", "-frame-parallel", "1"]),
            ]
        })
    }

    fn source(r: &mut Random) -> Vec<Vec<u8>> {
        let small = Kind { max: (130, 130), resize: true, quant: 255, ..BASE };
        match r.below(5) {
            0 => stream(&small, r.next(), 8),
            1 => stream(&Kind { profile: 3, depth: 12, sub: (r.one_in(2), r.one_in(2)), ..small }, r.next(), 8),
            i => Self::sources()[i as usize - 2].clone(),
        }
    }
}

impl Codec for vp8::Decoder {
    fn sources() -> &'static [Vec<Vec<u8>>] {
        static SOURCES: OnceLock<Vec<Vec<Vec<u8>>>> = OnceLock::new();
        SOURCES.get_or_init(|| {
            let clip = |options: &[&str]| packets(&encode(MOVING, 30, "webm", "libvpx", options));
            vec![
                clip(&["-g", "12", "-auto-alt-ref", "1", "-lag-in-frames", "10", "-deadline", "good"]),
                clip(&["-g", "15", "-error-resilient", "1", "-slices", "4"]),
            ]
        })
    }

    fn source(r: &mut Random) -> Vec<Vec<u8>> {
        match r.below(3) {
            0 => slump8::stream(r.next(), 8),
            i => Self::sources()[i as usize - 1].clone(),
        }
    }
}

/// Corrupts the stream in one place.
fn damage(r: &mut Random, packets: &mut Vec<Vec<u8>>) {
    let at = r.below(packets.len() as u64) as usize;
    let length = packets[at].len();
    match r.below(10) {
        0..=3 if length > 0 => {
            let reach = if r.one_in(3) { length } else { length.min(60) };
            for _ in 0..1 + r.below(4) {
                let bit = r.below(8 * reach as u64) as usize;
                packets[at][bit / 8] ^= 0x80 >> (bit % 8);
            }
        }
        4 => packets[at].truncate(r.below(length as u64 + 1) as usize),
        5 => packets[at] = r.bytes(length.min(500)),
        6 => {
            let from = r.below(length as u64 + 1) as usize;
            let end = length.min(from + 40);
            let noise = r.bytes(end - from);
            packets[at][from..end].copy_from_slice(&noise);
        }
        7 if packets.len() > 1 => drop(packets.remove(at)),
        8 => packets.insert(at, packets[at].clone()),
        _ => {
            let other = r.below(packets.len() as u64) as usize;
            packets.swap(at, other);
        }
    }
}

/// Feeds in, with pauses in random places if `gaps` is there.
fn feed(decoder: &mut impl Decoder, packets: &[Vec<u8>], gaps: Option<u64>) -> Vec<Frame> {
    let mut gaps = gaps.map(|seed| Random(seed | 1));
    let mut frames = Vec::new();
    for (i, packet) in packets.iter().enumerate() {
        if gaps.as_mut().is_some_and(|r| r.one_in(20)) {
            decoder.discontinuity();
        }
        decoder.push(packet, Some(i as u64));
        frames.extend(std::iter::from_fn(|| decoder.poll()));
    }
    decoder.finish();
    frames.extend(std::iter::from_fn(|| decoder.next()));
    frames
}

fn pixels(frame: &Frame) -> Vec<u8> {
    let mut out = Vec::new();
    frame.write(&mut out).unwrap();
    out
}

fn same(a: &[Frame], b: &[Frame], what: &str) {
    assert_eq!(a.len(), b.len(), "{what}: olika många bilder");
    for (n, (a, b)) in a.iter().zip(b).enumerate() {
        assert_eq!((a.pts, a.key, a.damaged, a.format()), (b.pts, b.key, b.damaged, b.format()), "{what}: bild {n}");
        assert!(pixels(a) == pixels(b), "{what}: bild {n} har andra punkter");
    }
}

fn trash<D: Codec>(seeds: std::ops::Range<u64>) {
    count_panics();
    let seeds = match std::env::var("VPX_FRO") {
        Ok(seed) => seed.parse().map(|s| s..s + std::env::var("VPX_ANTAL").map_or(1, |n| n.parse().unwrap())).unwrap(),
        _ => seeds,
    };
    let whole = &D::sources()[0];
    let truth = feed(&mut D::default(), whole, None);
    let mut slowest = Duration::ZERO;
    for seed in seeds {
        let r = &mut Random(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) | 1);
        let mut packets = D::source(r);
        for _ in 0..1 + r.below(4) {
            damage(r, &mut packets);
        }
        let start = crate::tid::busy();
        let mut alone = D::default();
        let frames = feed(&mut alone, &packets, Some(seed));
        slowest = slowest.max(crate::tid::busy() - start);
        let mut together = D::default();
        together.set_threads(2 + seed as usize % 4);
        same(&frames, &feed(&mut together, &packets, Some(seed)), &format!("frö {seed}, en tråd mot flera"));
        // A whole stream afterward comes out whole, regardless of what happened before.
        let after = feed(&mut together, whole, None);
        assert_eq!(after.len(), truth.len(), "frö {seed}: efteråt");
        for (n, (a, b)) in after.iter().zip(&truth).enumerate() {
            assert!(a.damaged || pixels(a) == pixels(b), "frö {seed}: bild {n} efteråt sägs vara hel");
        }
        no_panics();
    }
    println!("långsammast {slowest:?}");
    assert!(slowest < crate::tid::seconds(5.0));
}

#[test]
fn skrap_ger_varken_krasch_eller_haveri() {
    trash::<vp9::Decoder>(1..500);
}

#[test]
fn skrap_ger_varken_krasch_eller_haveri_forts() {
    trash::<vp9::Decoder>(10_000..10_500);
}

#[test]
fn skrap_i_vp8() {
    trash::<vp8::Decoder>(1..500);
}

/// Pictures that are said to be whole are, when packets are missing and that is known.
#[test]
fn tappade_paket() {
    tappade_paket_i::<vp9::Decoder>();
    tappade_paket_i::<vp8::Decoder>();
}

fn tappade_paket_i<D: Codec>() {
    count_panics();
    for (which, packets) in D::sources().iter().enumerate() {
        let truth = feed(&mut D::default(), packets, None);
        let r = &mut Random(77 + which as u64);
        for round in 0..40 {
            let mut decoder = D::default();
            decoder.set_threads(1 + round % 4);
            let mut frames = Vec::new();
            let mut lost = false;
            let mut dropped = 0;
            for (i, packet) in packets.iter().enumerate() {
                if r.one_in(9) {
                    (lost, dropped) = (true, dropped + 1);
                    continue;
                }
                if std::mem::take(&mut lost) {
                    decoder.discontinuity();
                }
                decoder.push(packet, Some(i as u64));
            }
            decoder.finish();
            frames.extend(std::iter::from_fn(|| decoder.next()));
            let mut whole = 0;
            for frame in &frames {
                let Some(right) = truth.iter().find(|f| f.pts == frame.pts) else { continue };
                assert!(frame.damaged || pixels(frame) == pixels(right), "ström {which} varv {round}: {:?} sägs vara hel", frame.pts);
                whole += usize::from(!frame.damaged);
            }
            assert!(dropped > 0 || whole == frames.len());
        }
    }
    no_panics();
}

/// Everything after the key frame is whole again, also when the start is midway.
#[test]
fn nasta_nyckelbild_gor_allt_helt() {
    nasta_nyckelbild_gor_allt_helt_i::<vp9::Decoder>();
    nasta_nyckelbild_gor_allt_helt_i::<vp8::Decoder>();
}

fn nasta_nyckelbild_gor_allt_helt_i<D: Codec>() {
    let packets = &D::sources()[0];
    let truth = feed(&mut D::default(), packets, None);
    let keys: Vec<_> = truth.iter().filter(|f| f.key).map(|f| f.pts.unwrap()).collect();
    assert!(keys.len() >= 2, "{keys:?}");
    for start in 1..keys[1] {
        let mut decoder = D::default();
        decoder.set_threads(3);
        for i in start..packets.len() as u64 {
            decoder.push(&packets[i as usize], Some(i));
        }
        decoder.finish();
        let frames: Vec<_> = std::iter::from_fn(|| decoder.next()).collect();
        let after = |all: &[Frame]| all.iter().filter(|f| f.pts >= Some(keys[1])).cloned().collect::<Vec<_>>();
        same(&after(&frames), &after(&truth), "efter nyckelbilden");
        assert!(frames.iter().all(|f| f.damaged || f.pts >= Some(keys[1])));
    }
}

/// A header that claims that the picture is enormous must not take memory for it.
#[test]
fn for_stora_bilder_avbojs() {
    let mut decoder = vp9::Decoder::new();
    let mut packet = vec![0x82, 0x49, 0x83, 0x42, 0x20, 0xff, 0xff, 0xff, 0xff, 0x00, 0, 0, 0, 0, 0];
    packet.extend([0x55; 200]);
    decoder.push(&packet, None);
    assert!(decoder.next().is_none());
    assert_eq!(decoder.unsupported, Some("too large a picture"));
    let mut decoder = vp8::Decoder::new();
    let mut packet = vec![0x10, 0x08, 0, 0x9d, 0x01, 0x2a, 0xff, 0x3f, 0xff, 0x3f];
    packet.extend([0x55; 200]);
    decoder.push(&packet, None);
    assert!(decoder.next().is_none());
    assert_eq!(decoder.unsupported, Some("too large a picture"));
}

/// Whoever displays is woken when a picture is finished, and can stop at any time.
#[test]
fn vackning_och_avbrott() {
    vackning_och_avbrott_i::<vp9::Decoder>();
    vackning_och_avbrott_i::<vp8::Decoder>();
}

fn vackning_och_avbrott_i<D: Codec>() {
    let packets = &D::sources()[0];
    let woken = Arc::new(AtomicUsize::new(0));
    for stop in [1, 5, packets.len()] {
        let mut decoder = D::default();
        decoder.set_threads(4);
        let count = woken.clone();
        decoder.set_waker(Arc::new(move || {
            count.fetch_add(1, Ordering::Relaxed);
        }));
        packets[..stop].iter().for_each(|p| decoder.push(p, None));
        // Change of the number of threads midway.
        decoder.set_threads(2);
        assert!(decoder.ready());
    }
    assert!(woken.load(Ordering::Relaxed) >= packets.len());
}
