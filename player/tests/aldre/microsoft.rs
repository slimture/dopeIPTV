//! Microsoft's MPEG-4 (DivX 3, version 2 and 1), WMV7 and WMV8: picture by picture against FFmpeg.
use super::bild::{compare, compare_by, damage, decode, film, play, share, visible, windows};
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
        // So small and with such a low bitrate that the pixels beside are used.
        ("wmv7-liten.asf", Codec::Wmv(1), "160x112", "-c:v wmv1 -b:v 90k"),
    ];
    for (name, codec, size, options) in cases {
        let file = film(name, size, options);
        let (found, ours) = play(&file.read()).unwrap();
        assert_eq!(found, codec, "{name}");
        // The error grows with the pictures, since each builds on the previous one and the inverses differ.
        let (worst, share) = compare(name, &file.0, &ours, "yuv420p");
        assert!(worst <= 3 && share < 0.25, "{name}");
    }
}

/// WMV8 has an integer transform of its own, so there every pixel must be equal.
#[test]
fn wmv8_ar_exakt() {
    let cases = [
        ("wmv8.asf", "352x288", "-c:v wmv2 -q:v 2"),
        ("wmv8.avi", "338x270", "-c:v wmv2 -q:v 14"),
        ("wmv8.mkv", "354x290", "-c:v wmv2 -q:v 31 -g 7"),
        ("wmv8-liten.asf", "160x112", "-c:v wmv2 -b:v 90k"),
    ];
    for (name, size, options) in cases {
        let file = film(name, size, options);
        let (found, ours) = play(&file.read()).unwrap();
        assert_eq!(found, Codec::Wmv(2), "{name}");
        assert_eq!(compare_by("auto", name, &file.0, &ours, "yuv420p"), (0, 0.0), "{name}");
    }
}

/// FFmpeg's pictures from packets 20 ms apart. A picture where nothing changes is
/// sometimes not output by FFmpeg, and then one of those beside it fills the place.
fn facit(name: &str, stream: &[Vec<u8>], fourcc: &[u8; 4], size: (u16, u16), private: &[u8], transform: &str) -> Vec<u8> {
    let file = Temp::with(name, &windows(stream, fourcc, size, private));
    ffmpeg(&["-threads", "1", "-flags", "+bitexact", "-idct", transform, "-i", &file.0, "-fps_mode", "cfr", "-r", "50", "-f", "rawvideo", "-pix_fmt", "yuv420p"], &[])
}

fn numbered(stream: &[Vec<u8>]) -> Vec<Packet> {
    stream.iter().enumerate().map(|(n, d)| Packet { pts: Some(n as u64 * 3600), data: d.clone(), ..Packet::default() }).collect()
}

/// Pictures with motion made of pure chance: that reaches all codewords, also those that
/// FFmpeg's encoder never writes. Everything that could be read must be equal.
#[test]
fn slumpade_bilder() {
    // In WMV8 the description says what may be used: quarter pixels, smoothed
    // edges, split blocks and choice of neighbor.
    let old = [("msmpeg4", b"DIV3", Codec::MsMpeg4(3), 0), ("msmpeg4v2", b"MP42", Codec::MsMpeg4(2), 0), ("wmv1", b"WMV1", Codec::Wmv(1), 0)];
    let new = [0, 0x80, 0x40, 0x20, 0x08, 0xe8].map(|flags| ("wmv2", b"WMV2", Codec::Wmv(2), flags));
    for (encoder, name, codec, flags) in old.into_iter().chain(new) {
        let eight = codec == Codec::Wmv(2);
        let file = film(&format!("slump-{encoder}.avi"), "64x48", &format!("-c:v {encoder} -q:v 3 -g 1"));
        let (demuxer, packets) = straight(&file.read(), 1 << 16);
        let mut private = demuxer.tracks()[0].private.clone();
        if eight {
            private[10] = private[10] & 0x17 | flags;
        }
        let mut random = random(5);
        let mut stream = Vec::new();
        for packet in &packets {
            let mut bits: Vec<u8> = (0..2500).map(|_| random(256) as u8).collect();
            // A picture with motion, and a quantization that is not zero.
            let quant = 1 + random(31) as u8;
            bits[0] = if eight { 0x80 | quant << 2 | bits[0] & 3 } else { 0x40 | quant << 1 | bits[0] & 1 };
            stream.extend([packet.data.clone(), bits]);
        }
        // A whole one last, since otherwise FFmpeg can stop one picture too early.
        stream.push(packets[0].data.clone());
        let ours = decode(codec, &numbered(&stream), &private);
        let raw = facit(&format!("slump-{encoder}.mkv"), &stream, name, (64, 48), &private[8..], if eight { "auto" } else { "faani" });
        let size = visible(&ours[0]).len();
        assert_eq!((ours.len(), raw.len() / size), (stream.len(), stream.len()));
        let mut read = 0;
        for (n, picture) in ours.iter().enumerate().filter(|p| !p.1.damaged) {
            if eight && n > 0 && visible(picture) == visible(&ours[n - 1]) {
                continue; // FFmpeg never output that one, and fills in with one of those beside it.
            }
            let (worst, ..) = share(std::slice::from_ref(picture), &raw[n * size..][..size]);
            assert!(worst <= if eight { 0 } else { 2 }, "{encoder} {flags:x}: bild {n} skiljer {worst}");
            read += n % 2;
        }
        println!("{encoder} {flags:x}: {read} av {} slumpade bilder gick att läsa, och är lika", packets.len());
        assert!(read >= 10);
    }
}

/// No free encoder can write version 1. Every other picture is whole and every other has
/// motion, and everything after the header is random.
#[test]
fn slump_i_version_1() {
    let size = 32 * 32 * 3 / 2;
    let private = [32u32.to_le_bytes(), 32u32.to_le_bytes()].concat();
    let mut random = random(11);
    let stream: Vec<Vec<u8>> = (0..4000u64)
        .map(|n| {
            let (moving, quant) = (n % 2, 1 + n / 2 % 31);
            // Start code, the number of the picture, kind, quantization, and how high a part is.
            let head = 0x100 << 32 | (n % 31) << 27 | moving << 25 | quant << 20 | (1 - moving) << 15;
            let after = random(if moving == 1 { 1 << 20 } else { 1 << 15 }) as u64;
            let mut bits = (head | after).to_be_bytes().to_vec();
            bits.extend((0..1500).map(|_| random(256) as u8));
            bits
        })
        .collect();
    let ours = decode(Codec::MsMpeg4(1), &numbered(&stream), &private);
    let raw = facit("slump-version-1.mkv", &stream, b"MPG4", (32, 32), &[], "faani");
    assert_eq!((ours.len(), raw.len() / size), (stream.len(), stream.len()));
    let mut read = [0; 2];
    // The random data can count the DC up far past black and white. No encoder writes
    // that, and there FFmpeg's numbers wrap around. The block then becomes all black or white.
    let outside = |picture: &[u8]| {
        let full = |v: u8| v == 0 || v == 255;
        let sizes = [(0, 32, 32), (32 * 32, 16, 16), (32 * 32 * 5 / 4, 16, 16)];
        sizes.iter().any(|&(from, wide, high)| {
            let blocks = (0..high / 8).flat_map(|y| (0..wide / 8).map(move |x| (x * 8, y * 8)));
            blocks.into_iter().any(|(x, y)| (0..64).filter(|i| full(picture[from + (y + i / 8) * wide + x + i % 8])).count() > 24)
        })
    };
    // A picture with motion needs the one before to have been whole too.
    let whole = |n: usize| !ours[n].damaged && !outside(&visible(&ours[n]));
    let mut skipped = 0;
    for n in (0..ours.len()).filter(|&n| !ours[n].damaged) {
        if !whole(n) || n % 2 == 1 && !whole(n - 1) {
            skipped += 1;
            continue;
        }
        let (worst, ..) = share(std::slice::from_ref(&ours[n]), &raw[n * size..][..size]);
        assert!(worst <= 2, "bild {n} skiljer {worst}");
        read[n % 2] += 1;
    }
    println!("{skipped} hoppades över");
    println!("version 1: {read:?} av 2000 hela och 2000 med rörelse gick att läsa, och är lika");
    assert!(read[0] > 50 && read[1] > 5);
    let (pictures, damaged, slowest) = damage(Codec::MsMpeg4(1), &numbered(&stream[..400]), &private, 20);
    println!("version 1: {pictures} bilder, {damaged} skadade, högst {slowest:?} per bild");
}

/// No free encoder can write the second kind of pictures without motion in WMV8, so
/// those are random too.
#[test]
fn slumpade_bilder_med_gissade_block() {
    let size = 32 * 32 * 3 / 2;
    // With and without smoothed edges.
    for flags in [0x54, 0x14] {
        let private = [&32u32.to_le_bytes()[..], &32u32.to_le_bytes(), &[0xc8, 0x64, flags, 0x80]].concat();
        let mut random = random(9);
        let stream: Vec<Vec<u8>> = (0..3000)
            .map(|n| {
                let mut bits: Vec<u8> = (0..1200).map(|_| random(256) as u8).collect();
                // At one FFmpeg makes even blocks black, since 65536 / 1 does not fit in its table.
                let quant = 2 + (n % 30) as u8;
                bits[0] &= 0x7f;
                bits[1] = quant << 3 | 4 | bits[1] & 3;
                bits
            })
            .collect();
        let ours = decode(Codec::Wmv(2), &numbered(&stream), &private);
        let raw = facit("slump-gissade.mkv", &stream, b"WMV2", (32, 32), &private[8..], "auto");
        assert_eq!((ours.len(), raw.len() / size), (stream.len(), stream.len()));
        let whole: Vec<_> = ours.iter().enumerate().filter(|p| !p.1.damaged).collect();
        println!("{flags:x}: {} av {} gick att läsa", whole.len(), ours.len());
        let wrong: Vec<_> = whole.iter().filter(|(n, picture)| visible(picture) != raw[n * size..][..size]).map(|p| p.0).collect();
        assert!(wrong.is_empty(), "skiljer: {wrong:?}");
        assert!(whole.len() > 50);
    }
}

#[test]
fn skadade_bilder() {
    for (encoder, codec) in [("msmpeg4", Codec::MsMpeg4(3)), ("msmpeg4v2", Codec::MsMpeg4(2)), ("wmv1", Codec::Wmv(1)), ("wmv2", Codec::Wmv(2))] {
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
