//! Motion JPEG: frame by frame against FFmpeg, in AVI, MOV and Matroska.
use super::bild::{compare, damage, decode, film, play, visible, windows};
use super::common::Temp;
use super::{straight, tid};
use dopeplayer::demux::{Codec, Demuxer, Packet};
use dopeplayer::video::Sampling;
use std::time::Duration;

#[test]
fn samma_bilder_som_ffmpeg() {
    let cases = [
        ("mjpeg-420.avi", "yuvj420p", "352x288", "-q:v 3"),
        ("mjpeg-422.avi", "yuvj422p", "338x270", "-q:v 2"),
        ("mjpeg-444.avi", "yuvj444p", "352x288", "-q:v 8 -huffman default"),
        ("mjpeg-lag.avi", "yuvj420p", "176x144", "-q:v 31"),
        ("mjpeg-delar.avi", "yuvj420p", "352x288", "-q:v 4 -threads 4 -thread_type slice"),
        ("mjpeg.mov", "yuvj422p", "352x288", "-q:v 3"),
        ("mjpeg-mp4.mp4", "yuvj420p", "352x288", "-q:v 3"),
        ("mjpeg.mkv", "yuvj420p", "354x290", "-q:v 3"),
    ];
    for (name, pixels, size, options) in cases {
        let file = film(name, size, &format!("-pix_fmt {pixels} -c:v mjpeg {options}"));
        let (codec, ours) = play(&file.read()).unwrap();
        assert_eq!(codec, Codec::Mjpeg, "{name}");
        assert!(ours[0].format.colour.full_range);
        let (worst, share) = compare(name, &file.0, &ours, pixels);
        assert!(worst <= 1 && share < 0.01, "{name}");
    }
}

/// The pictures in an AVI without codes of their own and with two fields in each packet, as
/// capture cards wrote them.
#[test]
fn halvbilder_och_koder_som_inte_star_med() {
    for order in [1u8, 2] {
        let name = format!("mjpeg-halv{order}.avi");
        let file = film(&name, "352x144", "-pix_fmt yuvj422p -c:v mjpeg -q:v 3 -huffman default");
        let (demuxer, packets) = straight(&file.read(), 5000);
        // The marker after the start, and the tables removed.
        let mark = |data: &[u8]| {
            let mut out = [&[0xff, 0xd8, 0xff, 0xe0, 0, 16][..], b"AVI1", &[order], &[0; 9]].concat();
            let mut at = 2;
            while data[at + 1] != 0xda {
                let size = usize::from(data[at + 2]) << 8 | usize::from(data[at + 3]);
                if data[at + 1] != 0xc4 && data[at + 1] != 0xe0 {
                    out.extend(&data[at..at + 2 + size]);
                }
                at += 2 + size;
            }
            out.extend(&data[at..]);
            out
        };
        let joined: Vec<Packet> = packets.chunks_exact(2).map(|p| Packet { data: [mark(&p[0].data), mark(&p[1].data)].concat(), ..p[0].clone() }).collect();
        let ours = decode(Codec::Mjpeg, &joined, &demuxer.tracks()[0].private);
        let apart = decode(Codec::Mjpeg, &packets, &[]);
        assert_eq!((ours.len(), ours[0].format.height, ours[0].progressive, ours[0].top_first), (25, 288, false, false));
        let (whole, first) = (visible(&ours[3]), visible(&apart[6]));
        assert!(whole[352..704] == first[..352], "första halvbilden ligger fel");
        // The same thing in a real file, against FFmpeg.
        let packed: Vec<Vec<u8>> = joined.into_iter().map(|p| p.data).collect();
        let whole = Temp::with(&format!("{name}.mkv"), &windows(&packed, b"MJPG", (352, 288), &[]));
        let (worst, share) = compare(&name, &whole.0, &play(&whole.read()).unwrap().1, "yuvj422p");
        assert!(worst <= 1 && share < 0.01, "{name}");
    }
}

#[test]
fn skadade_bilder() {
    let file = film("mjpeg-skada.avi", "352x288", "-pix_fmt yuvj420p -c:v mjpeg -q:v 4 -threads 4 -thread_type slice");
    let (_, packets) = straight(&file.read(), 1 << 16);
    let (pictures, damaged, slowest) = damage(Codec::Mjpeg, &packets, &[], 60);
    println!("{pictures} bilder, {damaged} skadade, högst {slowest:?} per bild");
    assert!(pictures > 2000 && damaged > pictures / 4 && slowest < Duration::from_millis(40));
}

#[test]
fn farten() {
    let file = film("mjpeg-fart.avi", "1920x1080", "-pix_fmt yuvj422p -c:v mjpeg -q:v 3");
    let (_, packets) = straight(&file.read(), 1 << 16);
    let start = tid::busy();
    let ours = decode(Codec::Mjpeg, &packets, &[]);
    let each = (tid::busy() - start).as_secs_f64() * 1000.0 / ours.len() as f64;
    let rate = packets.iter().map(|p| p.data.len()).sum::<usize>() * 8 * 25 / packets.len() / 1_000_000;
    println!("full HD i 4:2:2, {rate} Mbit/s vid 25 bilder: {each:.2} ms per bild på en tråd");
    assert!(ours[0].format.sampling == Sampling::C422 && (cfg!(debug_assertions) || each < 40.0));
}
