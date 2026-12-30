//! Compares the decompression with zlib, through PNG pictures that FFmpeg has compressed.
use dopeplayer::demux::inflate::zlib;

mod common;
use common::ffmpeg;

/// The picture uncompressed and the same thing compressed. PNG puts one byte before each row.
fn picture(source: &str, width: usize, level: &str) -> (Vec<u8>, Vec<u8>) {
    let from = ["-f", "lavfi", "-i", source, "-frames:v", "1", "-pix_fmt", "gray"];
    let raw = ffmpeg(&[&from[..], &["-f", "rawvideo"]].concat(), &[]);
    let png = ffmpeg(
        &[&from[..], &["-c:v", "png", "-pred", "none", "-compression_level", level, "-f", "image2pipe"]].concat(),
        &[],
    );
    let rows = raw.chunks(width).flat_map(|row| [&[0], row].concat()).collect();
    let (mut at, mut packed) = (8, Vec::new());
    while at < png.len() {
        let length = u32::from_be_bytes(png[at..at + 4].try_into().unwrap()) as usize;
        if &png[at + 4..at + 8] == b"IDAT" {
            packed.extend(&png[at + 8..at + 8 + length]);
        }
        at += 12 + length;
    }
    (rows, packed)
}

#[test]
fn packar_upp_som_zlib() {
    let mut kinds = [0; 3];
    for (source, width) in [
        ("testsrc2=s=640x360", 640), ("mandelbrot=s=320x240", 320), ("color=c=gray:s=16x4", 16),
        ("color=c=gray:s=1000x1000", 1000),
    ] {
        for level in ["0", "1", "6", "9"] {
            let (raw, packed) = picture(source, width, level);
            kinds[usize::from(packed[2] >> 1 & 3)] += 1;
            assert!(zlib(&packed, raw.len()).as_deref() == Some(&raw[..]), "{source} {level}");
            assert_eq!(zlib(&packed, raw.len() - 1), None);
            assert_eq!(zlib(&packed[..packed.len() - 1], raw.len()), None);
        }
    }
    // Stored, fixed codes and dynamic codes: all three ways are tested.
    assert!(kinds.iter().all(|&k| k > 0), "{kinds:?}");
}
