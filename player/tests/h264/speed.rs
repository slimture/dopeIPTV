//! Hur fort det går. Mäts inte till vardags: tiden beror på vad annat
//! datorn gör.
//!
//!     H264_FILE=film.ts H264_THREADS=1 cargo test --release --test h264 hastighet -- --ignored --nocapture
//!
//! Filen är en transportström eller en ren H.264-ström. Jämför med
//! `ffmpeg -threads 1 -benchmark -i film.ts -f null -`. Med H264_PLAIN
//! räknas allt utan SIMD.
use crate::tools;
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::Decoder;
use std::time::Instant;

#[test]
#[ignore = "mätning: läser H264_FILE och H264_THREADS"]
fn hastighet() {
    let file = std::env::var("H264_FILE").expect("H264_FILE ska peka på en ström");
    let threads: usize = std::env::var("H264_THREADS").ok().and_then(|t| t.parse().ok()).unwrap_or(1);
    // Med H264_SHOW räknas också omräkningen till en bild att visa.
    let show = std::env::var("H264_SHOW").is_ok();
    dopeplayer::video::h264::plain(std::env::var("H264_PLAIN").is_ok());
    let data = std::fs::read(&file).unwrap();
    let packets = if data.first() == Some(&0x47) {
        tools::packets(&data)
    } else {
        data.chunks(1 << 16).map(|chunk| Packet { data: chunk.to_vec(), ..Packet::default() }).collect()
    };
    let mut best = f64::MAX;
    let mut pictures = 0;
    for _ in 0..3 {
        let started = Instant::now();
        let mut decoder = Decoder::with_threads(threads);
        pictures = 0;
        let mut take = |output: dopeplayer::video::h264::Output| {
            assert!(!output.damaged);
            if show {
                std::hint::black_box(output.picture());
            }
            pictures += 1;
        };
        for packet in &packets {
            decoder.push(packet);
            while let Some(output) = decoder.poll() {
                take(output);
            }
        }
        decoder.finish();
        while let Some(output) = decoder.next() {
            take(output);
        }
        best = best.min(started.elapsed().as_secs_f64());
    }
    println!("{file}: {pictures} bilder, {threads} trådar, {:.2} s, {:.1} bilder i sekunden", best, pictures as f64 / best);
}
