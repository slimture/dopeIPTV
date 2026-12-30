//! The limit for how much memory the decoder may take: `Settings::max_memory`.
use crate::spelare::{MOVING, aomenc, ivf_packets};
use dopeplayer::video::av1::{Decoder, Settings, Stats};

/// The pictures that come out with `max_memory` bytes and `threads` threads, where
/// the feeder only fetches after every `fetch`th input.
fn decode(stream: &[u8], max_memory: usize, threads: usize, fetch: usize) -> (Vec<Vec<u8>>, Stats) {
    let mut decoder = Decoder::new(Settings { max_memory, threads, ..Settings::default() });
    let mut frames = Vec::new();
    let mut take = |decoder: &mut Decoder, wait: bool| {
        while let Some(frame) = if wait { decoder.next() } else { decoder.poll() } {
            let mut out = Vec::new();
            frame.write(&mut out).unwrap();
            frames.push(out);
        }
    };
    for (n, packet) in ivf_packets(stream).iter().enumerate() {
        decoder.push(&packet.data, None);
        if (n + 1) % fetch == 0 {
            take(&mut decoder, false);
        }
    }
    decoder.finish();
    take(&mut decoder, true);
    let stats = decoder.stats();
    (frames, stats)
}

const UNLIMITED: usize = usize::MAX;

#[test]
fn trangt_om_minne_ger_samma_bilder() {
    // 352x288 is 384x384 in memory: 0.2 MB per picture in 8 bits, twice that in 10.
    for (format, options, room) in [
        ("yuv420p", &["--film-grain-test=2"][..], 5 << 20),
        ("yuv420p10le", &["--bit-depth=10", "--superres-mode=1", "--superres-denominator=13"][..], 10 << 20),
    ] {
        let stream = aomenc(MOVING, format, 24, options);
        let (right, _) = decode(&stream, UNLIMITED, 1, 1);
        assert_eq!(right.len(), 24);
        for threads in [1, 2, 8] {
            let (frames, stats) = decode(&stream, room, threads, 1);
            assert_eq!(stats.error, None, "{format} med {threads} trådar");
            assert!(frames == right, "{format} med {threads} trådar");
        }
    }
}

#[test]
fn det_som_inte_ryms_ger_ett_tydligt_fel() {
    let stream = aomenc(MOVING, "yuv420p", 24, &[]);
    for threads in [1, 8] {
        let (frames, stats) = decode(&stream, 100 << 10, threads, 1);
        assert_eq!(frames.len(), 0);
        assert_eq!(stats.error, Some("the picture needs more memory than the decoder may take"));
        assert!(stats.skipped > 0);
    }
}

/// Pictures that nobody has fetched take up the memory. The rest wait until they are fetched, and
/// all are right.
#[test]
fn det_som_matas_in_vantar_pa_den_som_hamtar() {
    for options in [&["--lag-in-frames=0"][..], &["--film-grain-test=2", "--lag-in-frames=12"]] {
        let stream = aomenc(MOVING, "yuv420p", 60, options);
        let (right, _) = decode(&stream, UNLIMITED, 1, 1);
        assert_eq!(right.len(), 60);
        for threads in [1, 2, 8] {
            let (frames, stats) = decode(&stream, 6 << 20, threads, usize::MAX);
            assert_eq!(stats.error, None, "{options:?} med {threads} trådar");
            assert!(frames == right, "{options:?} med {threads} trådar: {} bilder", frames.len());
        }
    }
}

/// One that feeds but never fetches gets an error instead of the memory growing, and can
/// fetch and continue at the next key frame.
#[test]
fn den_som_aldrig_hamtar_far_fel() {
    let stream = aomenc(MOVING, "yuv420p", 24, &["--lag-in-frames=0"]);
    let packets = ivf_packets(&stream);
    let once: usize = packets.iter().map(|p| p.data.len()).sum();
    let rounds = (6 << 20) / once + 8;
    for threads in [1, 8] {
        let mut decoder = Decoder::new(Settings { max_memory: 6 << 20, threads, ..Settings::default() });
        for _ in 0..rounds {
            packets.iter().for_each(|packet| decoder.push(&packet.data, None));
        }
        let stats = decoder.stats();
        assert_eq!(stats.error, Some("the picture needs more memory than the decoder may take"));
        assert!(stats.skipped as usize >= packets.len(), "{} nekade", stats.skipped);
        let taken = std::iter::from_fn(|| decoder.next()).count();
        assert!((packets.len()..rounds * packets.len()).contains(&taken), "{taken} bilder");
        packets.iter().for_each(|packet| decoder.push(&packet.data, None));
        assert_eq!(std::iter::from_fn(|| decoder.next()).filter(|frame| !frame.damaged).count(), 24);
    }
}

/// Showing a picture once more costs a few bytes in the stream, but with
/// film grain a whole picture in memory. They are made a few at a time (`tests/minne.rs` measures it).
#[test]
fn samma_bild_om_och_om_igen_med_korn() {
    let stream = aomenc(MOVING, "yuv420p", 24, &["--film-grain-test=2", "--lag-in-frames=12"]);
    let mut decoder = Decoder::new(Settings { max_memory: 8 << 20, threads: 2, ..Settings::default() });
    let mut again = 0;
    for packet in ivf_packets(&stream) {
        decoder.push(&packet.data, None);
        while decoder.next().is_some() {}
        if packet.data.len() < 40 && again == 0 {
            (0..500).for_each(|_| decoder.push(&packet.data, None));
            again = std::iter::from_fn(|| decoder.next()).count();
        }
    }
    assert_eq!((again, decoder.stats().error), (500, None));
}

/// The largest picture accepted in the formats the player meets, with the default
/// settings.
#[test]
fn atta_k_gar_med_vanliga_installningar() {
    for (format, bits) in [("yuv420p", "--bit-depth=8"), ("yuv420p10le", "--bit-depth=10")] {
        let stream = aomenc("testsrc2=size=7680x4320:rate=25", format, 10, &[bits, "--cpu-used=9", "--rt", "--threads=8", "--tile-columns=3", "--cq-level=50"]);
        for threads in [1, 8] {
            let (frames, stats) = decode(&stream, Settings::default().max_memory, threads, 1);
            assert_eq!((frames.len(), stats.error), (10, None), "{format} med {threads} trådar");
        }
    }
}
