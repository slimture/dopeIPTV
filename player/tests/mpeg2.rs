//! Compares our pictures with FFmpeg's, which are only used as the reference.
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};
use dopeplayer::video::mpeg2::{Decoder, Kind, Picture};
use std::sync::Arc;

mod common;
use common::ffmpeg;

const SIZE: &str = "720x576";

fn stream(size: &str, options: &[&str]) -> Vec<u8> {
    let source = format!("testsrc2=size={size}:rate=50:duration=1.2,noise=alls=12:allf=t");
    let mut args = vec!["-f", "lavfi", "-i", &source, "-pix_fmt", "yuv420p", "-c:v", "mpeg2video"];
    args.extend(options);
    args.extend(["-f", "mpegts"]);
    ffmpeg(&args, &[])
}

fn play(ts: &[u8], chunk: usize) -> Vec<Arc<Picture>> {
    play_with(ts, chunk, 1)
}

fn play_with(ts: &[u8], chunk: usize, threads: usize) -> Vec<Arc<Picture>> {
    let mut demuxer = TsDemuxer::new();
    let mut decoder = Decoder::with_threads(threads);
    let mut pictures = Vec::new();
    let mut take = |demuxer: &mut TsDemuxer, decoder: &mut Decoder| {
        while let Some(packet) = demuxer.next_packet() {
            let codec = demuxer.tracks().iter().find(|t| t.id == packet.track).map(|t| t.codec);
            if codec == Some(Codec::Mpeg2Video) {
                if packet.discontinuity {
                    decoder.discontinuity();
                }
                if packet.torn {
                    decoder.push_torn(&packet.data, packet.pts);
                } else {
                    decoder.push(&packet.data, packet.pts);
                }
            }
        }
        while let Some(picture) = decoder.next_picture() {
            pictures.push(picture);
        }
    };
    for part in ts.chunks(chunk) {
        demuxer.push(part);
        take(&mut demuxer, &mut decoder);
    }
    demuxer.finish();
    take(&mut demuxer, &mut decoder);
    decoder.finish();
    take(&mut demuxer, &mut decoder);
    pictures
}

fn visible(p: &Picture) -> Vec<u8> {
    let mut out = Vec::new();
    p.write(&mut out).unwrap();
    out
}

#[test]
fn samma_bilder_som_ffmpeg() {
    let interlaced = ["-vf", "tinterlace=interleave_top,fieldorder=tff", "-flags", "+ildct+ilme"];
    let cases: &[(&str, &str, &[&str])] = &[
        ("bara I", SIZE, &["-g", "1", "-q:v", "3"]),
        ("I och P", SIZE, &["-g", "12", "-bf", "0", "-q:v", "4"]),
        ("B-bilder", SIZE, &["-g", "12", "-bf", "2", "-q:v", "4"]),
        ("låg kvalitet", SIZE, &["-g", "12", "-bf", "2", "-q:v", "28"]),
        ("andra tabellen", SIZE, &["-g", "12", "-bf", "2", "-q:v", "3", "-intra_vlc", "1", "-alternate_scan", "1"]),
        ("ojämn kvantisering", SIZE, &["-g", "12", "-bf", "2", "-q:v", "9", "-non_linear_quant", "1", "-qmax", "28"]),
        ("noggrann DC", SIZE, &["-g", "12", "-bf", "2", "-q:v", "2", "-dc", "10"]),
        ("udda storlek", "338x270", &["-g", "12", "-bf", "2", "-q:v", "4"]),
        ("full HD", "1920x1080", &["-g", "12", "-bf", "2", "-q:v", "5"]),
        ("sammanflätad", SIZE, &["-g", "12", "-bf", "2", "-q:v", "4", interlaced[0], interlaced[1], interlaced[2], interlaced[3]]),
        ("sammanflätad, andra tabellen", SIZE, &["-g", "12", "-bf", "2", "-q:v", "4", "-intra_vlc", "1", "-alternate_scan", "1", interlaced[0], interlaced[1], interlaced[2], interlaced[3]]),
    ];
    for (name, size, options) in cases {
        let ts = stream(size, options);
        let ours = play(&ts, 1316);
        // An accurate conversion, so that only real errors show.
        let raw = ffmpeg(
            &["-idct", "faani", "-i", "pipe:0", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p"],
            &ts,
        );
        let frame = visible(&ours[0]).len();
        assert_eq!(raw.len() / frame, ours.len(), "{name}: antal bilder");
        let (mut worst, mut different, mut total) = (0, 0u64, 0u64);
        for (index, (picture, theirs)) in ours.iter().zip(raw.chunks_exact(frame)).enumerate() {
            assert!(!picture.damaged, "{name}: bild {index} är märkt som skadad");
            let mut local = 0;
            for (a, b) in visible(picture).iter().zip(theirs) {
                let difference = a.abs_diff(*b);
                local = local.max(difference);
                different += u64::from(difference > 0);
                total += 1;
            }
            assert!(local <= 2, "{name}: bild {index} ({:?}) skiljer {local}", picture.kind);
            worst = worst.max(local);
        }
        let share = different as f64 / total as f64;
        let kinds = [Kind::I, Kind::P, Kind::B].map(|k| ours.iter().filter(|p| p.kind == k).count());
        println!("{name}: {} bilder (I, P, B: {kinds:?}), störst skillnad {worst}, {:.4} % av punkterna", ours.len(), share * 100.0);
        assert!(share < 0.01, "{name}: {share}");
        let times: Vec<u64> = ours.iter().map(|p| p.pts.unwrap()).collect();
        assert!(times.is_sorted_by(|a, b| a < b), "{name}: {times:?}");
    }
}

#[test]
fn storleken_pa_bitarna_spelar_ingen_roll() {
    let ts = stream("320x240", &["-g", "12", "-bf", "2"]);
    let all = |chunk| play(&ts, chunk).iter().map(|p| (p.pts, visible(p))).collect::<Vec<_>>();
    let whole = all(ts.len());
    for chunk in [1, 188, 189, 5000] {
        assert!(all(chunk) == whole, "{chunk}");
    }
}

#[test]
fn hal_marks_och_laker() {
    let ts = stream("320x240", &["-g", "12", "-bf", "2", "-q:v", "3"]);
    let whole = play(&ts, 1316);
    let middle = ts.len() / 188 / 2 * 188;
    let mut cut = ts[..middle].to_vec();
    cut.extend(&ts[middle + 8 * 188..]);
    let played = play(&cut, 1316);
    assert!(played.iter().any(|p| p.damaged));
    assert!(!played.last().unwrap().damaged);
    // What is not marked must be entirely right.
    for picture in played.iter().filter(|p| !p.damaged) {
        let same = whole.iter().find(|p| p.pts == picture.pts).unwrap();
        assert!(visible(picture) == visible(same), "{:?}", picture.pts);
    }
}

#[test]
fn trasig_data_kraschar_inte() {
    let ts = stream("176x144", &["-g", "6", "-bf", "2", "-flags", "+ildct+ilme"]);
    let mut seed = 1u32;
    let mut random = || {
        seed ^= seed << 13;
        seed ^= seed >> 17;
        seed ^= seed << 5;
        seed as usize
    };
    for _ in 0..300 {
        let mut broken = ts.clone();
        for _ in 0..1 + random() % 200 {
            let at = random() % broken.len();
            // The packet headers are left alone, so that the errors reach the decoder.
            if at % 188 > 12 {
                broken[at] = random() as u8;
            }
        }
        play(&broken, 1 + random() % 5000);
    }
}

/// The helpers are used only in large pictures, and when everything comes at once.
#[test]
fn flera_tradar_ger_samma_bilder() {
    let ts = stream("1920x1088", &["-g", "6", "-bf", "2", "-q:v", "9", "-flags", "+ildct+ilme"]);
    let mut broken = ts.clone();
    for at in (40_000..broken.len()).step_by(70_001).filter(|at| at % 188 > 12) {
        broken[at] ^= 0x55;
    }
    let all = |ts: &[u8], threads| play_with(ts, ts.len(), threads).iter().map(|p| (p.pts, p.damaged, visible(p))).collect::<Vec<_>>();
    for ts in [&ts, &broken] {
        let one = all(ts, 1);
        assert!(one.len() > 40);
        for threads in [2, 8] {
            assert!(all(ts, threads) == one, "{threads}");
        }
    }
}
