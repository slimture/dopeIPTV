//! Microsofts MPEG-4 (DivX 3 och version 2) och WMV7: bild för bild mot FFmpeg.
use super::bild::{compare, damage, decode, film, play, share, visible, windows};
use super::common::{Temp, ffmpeg};
use super::{random, straight, tid};
use dopeplayer::demux::{Codec, Demuxer, Packet};
use std::time::Duration;

#[test]
fn samma_bilder_som_ffmpeg() {
    let cases = [
        ("divx3.avi", Codec::MsMpeg4(3), "352x288", "-c:v msmpeg4 -q:v 5"),
        ("divx3-fin.avi", Codec::MsMpeg4(3), "338x270", "-c:v msmpeg4 -q:v 2 -g 7"),
        ("divx3-grov.avi", Codec::MsMpeg4(3), "352x288", "-c:v msmpeg4 -q:v 31"),
        ("divx3.asf", Codec::MsMpeg4(3), "352x288", "-c:v msmpeg4 -b:v 600k"),
        ("mp42.avi", Codec::MsMpeg4(2), "352x288", "-c:v msmpeg4v2 -q:v 2"),
        ("mp42-grov.avi", Codec::MsMpeg4(2), "354x290", "-c:v msmpeg4v2 -q:v 20"),
        ("wmv7.asf", Codec::Wmv(1), "352x288", "-c:v wmv1 -q:v 2"),
        ("wmv7.avi", Codec::Wmv(1), "338x270", "-c:v wmv1 -q:v 14"),
        // Så liten och med så låg takt att punkterna bredvid används.
        ("wmv7-liten.asf", Codec::Wmv(1), "160x112", "-c:v wmv1 -b:v 90k"),
    ];
    for (name, codec, size, options) in cases {
        let file = film(name, size, options);
        let (found, ours) = play(&file.read()).unwrap();
        assert_eq!(found, codec, "{name}");
        // Felet växer med bilderna, för varje bygger på den förra och inverterna är olika.
        let (worst, share) = compare(name, &file.0, &ours, "yuv420p");
        assert!(worst <= 3 && share < 0.25, "{name}");
    }
}

/// Bilder med rörelse av bara slump: där når man alla kodord, också dem som
/// FFmpegs kodare aldrig skriver. Allt som gick att läsa ska vara lika.
#[test]
fn slumpade_bilder() {
    for (encoder, name, codec) in [("msmpeg4", b"DIV3", Codec::MsMpeg4(3)), ("msmpeg4v2", b"MP42", Codec::MsMpeg4(2)), ("wmv1", b"WMV1", Codec::Wmv(1))] {
        let file = film(&format!("slump-{encoder}.avi"), "64x48", &format!("-c:v {encoder} -q:v 3 -g 1"));
        let (demuxer, packets) = straight(&file.read(), 1 << 16);
        let mut random = random(5);
        let mut stream = Vec::new();
        for packet in &packets {
            let mut bits: Vec<u8> = (0..2500).map(|_| random(256) as u8).collect();
            // En bild med rörelse, och en kvantisering som inte är noll.
            bits[0] = 0x40 | (1 + random(31) as u8) << 1 | bits[0] & 1;
            stream.extend([packet.data.clone(), bits]);
        }
        let ours: Vec<Packet> = stream.iter().enumerate().map(|(n, d)| Packet { pts: Some(n as u64 * 3600), data: d.clone(), ..Packet::default() }).collect();
        let ours = decode(codec, &ours, &demuxer.tracks()[0].private);
        let whole = Temp::with(&format!("slump-{encoder}.mkv"), &windows(&stream, name, (64, 48), &[]));
        let raw = ffmpeg(
            &["-threads", "1", "-flags", "+bitexact", "-idct", "faani", "-i", &whole.0, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p"], &[],
        );
        let size = visible(&ours[0]).len();
        assert_eq!((ours.len(), raw.len() / size), (stream.len(), stream.len()));
        let mut read = 0;
        for (n, picture) in ours.iter().enumerate().filter(|p| !p.1.damaged) {
            let (worst, ..) = share(std::slice::from_ref(picture), &raw[n * size..][..size]);
            assert!(worst <= 2, "{encoder}: bild {n} skiljer {worst}");
            read += n % 2;
        }
        println!("{encoder}: {read} av {} slumpade bilder gick att läsa, och är lika", packets.len());
        assert!(read >= 10);
    }
}

#[test]
fn skadade_bilder() {
    for (encoder, codec) in [("msmpeg4", Codec::MsMpeg4(3)), ("msmpeg4v2", Codec::MsMpeg4(2)), ("wmv1", Codec::Wmv(1))] {
        let file = film(&format!("{encoder}-skada.avi"), "352x288", &format!("-c:v {encoder} -q:v 4"));
        let (demuxer, packets) = straight(&file.read(), 1 << 16);
        let (pictures, damaged, slowest) = damage(codec, &packets, &demuxer.tracks()[0].private, 60);
        println!("{encoder}: {pictures} bilder, {damaged} skadade, högst {slowest:?} per bild");
        assert!(pictures > 1500 && damaged > pictures / 4 && slowest < Duration::from_millis(40));
    }
}

#[test]
fn farten() {
    let file = film("divx3-fart.avi", "1280x720", "-c:v msmpeg4 -q:v 4");
    let (demuxer, packets) = straight(&file.read(), 1 << 16);
    let start = tid::busy();
    let ours = decode(Codec::MsMpeg4(3), &packets, &demuxer.tracks()[0].private);
    let each = (tid::busy() - start).as_secs_f64() * 1000.0 / ours.len() as f64;
    let rate = packets.iter().map(|p| p.data.len()).sum::<usize>() * 8 * 25 / packets.len() / 1_000_000;
    println!("DivX 3 i 720p, {rate} Mbit/s vid 25 bilder: {each:.2} ms per bild på en tråd");
    assert!(cfg!(debug_assertions) || each < 40.0);
}
