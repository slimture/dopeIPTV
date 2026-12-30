//! Several threads must give the same pictures as one, in the same order, whatever
//! happens to the stream.
use crate::tools::{self, Random, bytes, decode_with, packets};
use dopeplayer::demux::Packet;
use dopeplayer::video::hevc::{Decoder, Frame, Trust};

/// Everything that is said about a picture, and its content.
type Told = (Vec<u8>, Option<u64>, i32, bool, Trust, bool);

fn told(frames: &[Frame]) -> Vec<Told> {
    frames.iter().map(|frame| (bytes(frame), frame.pts, frame.poc, frame.damaged, frame.trust, frame.key)).collect()
}

/// Three streams: pictures that build on each other in all directions, slices in
/// a format with more chroma, and rows that can be decoded separately.
fn streams() -> Vec<Vec<Packet>> {
    let settings: [(&str, &[&str], &str); 3] = [
        ("testsrc2=size=320x240:rate=25", &[], "bframes=4:b-pyramid=1:ref=4:keyint=14:open-gop=1:weightb=1:hash=1"),
        ("testsrc2=size=160x120:rate=25", &["-pix_fmt", "yuv422p10le"], "bframes=0:slices=3:keyint=9"),
        ("testsrc2=size=322x246:rate=25", &[], "bframes=2:ctu=16:keyint=30:hash=3"),
    ];
    settings.iter().map(|(source, options, params)| packets(&tools::encode(source, 30, options, params))).collect()
}

/// The same stream with gaps and flipped bits.
fn spoiled(packets: &[Packet], random: &mut Random) -> Vec<Packet> {
    let mut packets = packets.to_vec();
    for _ in 0..1 + random.below(3) {
        let at = 1 + random.below(packets.len() - 1);
        match random.below(3) {
            0 => {
                packets.remove(at);
                if let Some(next) = packets.get_mut(at) {
                    next.discontinuity = random.flag();
                }
            }
            1 => packets.swap(at, at - 1),
            _ => {
                let data = &mut packets[at].data;
                let byte = random.below(data.len());
                data[byte] ^= 1 << random.below(8);
            }
        }
    }
    packets
}

#[test]
fn samma_bilder_med_flera_tradar() {
    for (number, stream) in streams().iter().enumerate() {
        let (alone, decoder) = decode_with(stream, 1);
        assert_eq!(alone.len(), 30);
        assert!(alone.iter().all(|frame| !frame.damaged && frame.trust == Trust::Safe), "ström {number}");
        for threads in [2, 3, 8] {
            let (frames, other) = decode_with(stream, threads);
            assert!(told(&frames) == told(&alone), "ström {number}, {threads} trådar");
            assert_eq!((other.hash_matches, other.hash_mismatches), (decoder.hash_matches, decoder.hash_mismatches));
        }
        // What is broken must be broken in the same way.
        let mut damaged = 0;
        for round in 0..12 {
            let spoiled = spoiled(stream, &mut Random::round(0x7472_6164, round));
            let (alone, decoder) = decode_with(&spoiled, 1);
            for threads in [2, 5] {
                let (frames, other) = decode_with(&spoiled, threads);
                assert!(told(&frames) == told(&alone), "ström {number}, omgång {round}, {threads} trådar");
                assert_eq!((other.hash_matches, other.hash_mismatches), (decoder.hash_matches, decoder.hash_mismatches));
            }
            damaged += alone.iter().filter(|frame| frame.damaged).count();
        }
        assert!(damaged > 10, "ström {number}: {damaged} skadade bilder");
    }
}

#[test]
fn bilderna_drojer_hogst_ett_varv() {
    // With several threads the pictures come later, but never more than one picture
    // fewer than there are threads, and after `finish` everything comes.
    let stream = &streams()[0];
    let mut counts = Vec::new();
    for threads in [1, 4] {
        let mut decoder = Decoder::new();
        decoder.set_threads(threads);
        let mut out = Vec::new();
        let mut total = 0;
        for packet in stream {
            decoder.push(packet);
            total += std::iter::from_fn(|| decoder.next_frame()).count();
            out.push(total);
        }
        decoder.finish();
        total += std::iter::from_fn(|| decoder.next_frame()).count();
        assert_eq!(total, 30);
        counts.push(out);
    }
    for (alone, threaded) in counts[0].iter().zip(&counts[1]) {
        assert!(threaded <= alone && threaded + 4 > *alone, "{alone} bilder med en tråd, {threaded} med fyra");
    }
}

#[test]
fn byter_antal_tradar_och_slutar_mitt_i() {
    let stream = &streams()[0];
    let (alone, _) = decode_with(stream, 1);
    let mut decoder = Decoder::new();
    let mut frames = Vec::new();
    for (number, packet) in stream.iter().enumerate() {
        if number % 5 == 0 {
            decoder.set_threads([3, 1, 6, 2][number / 5 % 4]);
        }
        decoder.push(packet);
        frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    }
    decoder.finish();
    frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    assert!(told(&frames) == told(&alone));

    // A decoder that is dropped in the middle of its work must not hang, and
    // the pictures already given out must be readable afterwards.
    let mut decoder = Decoder::new();
    decoder.set_threads(4);
    let mut kept = Vec::new();
    for packet in &stream[..20] {
        decoder.push(packet);
        kept.extend(decoder.next_frame());
    }
    drop(decoder);
    assert!(!kept.is_empty());
    assert!(told(&kept) == told(&alone[..kept.len()]));
}
