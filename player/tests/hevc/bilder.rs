//! Decoded pictures compared with FFmpeg, pixel for pixel, over as many
//! of the encoder's settings as libx265 has.
use crate::tools::{decode, differ, encode_as, packet, raw};

/// Encodes with libx265 and requires that our pictures are FFmpeg's.
fn same(source: &str, frames: u32, options: &[&str], params: &str) {
    let stream = encode_as(source, frames, options, params, "hevc");
    let (ours, decoder) = decode(&[packet(&stream)]);
    let (theirs, complaints) = raw(&stream, "hevc", false);
    assert!(complaints.is_empty(), "{params}: FFmpeg klagar: {complaints}");
    assert_eq!(ours.len() as u32, frames, "{params}: antal bilder");
    if let Some(difference) = differ(&ours, &theirs) {
        panic!("{options:?} {params}: {difference}");
    }
    assert!(ours.iter().all(|frame| !frame.damaged), "{params}: skadade bilder");
    assert_eq!(decoder.hash_mismatches, 0, "{params}");
    if params.contains("hash=") {
        assert_eq!(decoder.hash_matches, u64::from(frames), "{params}: summorna i strömmen");
    }
}

const SMALL: &str = "testsrc2=size=320x240:rate=25";
const TINY: &str = "testsrc2=size=128x96:rate=25";

/// All settings in the list, with the same source.
fn all(source: &str, frames: u32, options: &[&str], params: &[&str]) {
    for params in params {
        same(source, frames, options, params);
    }
}

#[test]
fn intrabilder() {
    all(SMALL, 3, &[], &["keyint=1:no-deblock=1:no-sao=1", "keyint=1", "keyint=1:hash=1", "keyint=1:hash=3"]);
}

#[test]
fn bilder_som_bygger_pa_andra() {
    all(SMALL, 10, &[], &["bframes=0", "bframes=3", "bframes=8:b-pyramid=1:ref=5", "bframes=2:hash=1"]);
}

#[test]
fn blockens_storlekar() {
    let params = [
        "ctu=16:min-cu-size=8",
        "ctu=32:min-cu-size=16:max-tu-size=16",
        "ctu=64:amp=1:rect=1:max-merge=5",
        "ctu=32:tu-intra-depth=4:tu-inter-depth=4:max-merge=1",
        "ctu=64:min-cu-size=32:max-tu-size=32",
    ];
    all(SMALL, 8, &[], &params);
}

#[test]
fn verktyg_i_resten() {
    let params = [
        "tskip=1:tskip-fast=0",
        "cu-lossless=1",
        "lossless=1",
        "scaling-list=default",
        "signhide=0",
        "aq-mode=3:qg-size=16:cbqpoffs=3:crqpoffs=-2",
        "qp=1",
        "qp=50",
    ];
    all(SMALL, 6, &[], &params);
}

#[test]
fn filter_och_prediktion() {
    let params = [
        "sao=0",
        "deblock=-2,3",
        "no-deblock=1",
        "strong-intra-smoothing=0",
        "constrained-intra=1",
        "temporal-mvp=0",
        "limit-sao=1",
    ];
    all(SMALL, 8, &[], &params);
}

#[test]
fn viktad_prediktion() {
    // The picture fades in and out, so that the encoder has something to weight.
    let source = "testsrc2=size=320x240:rate=25,fade=in:0:8,fade=out:10:8";
    all(source, 18, &[], &["weightp=1:weightb=1:bframes=3", "weightp=1:bframes=0:ref=4"]);
    all(source, 18, &["-pix_fmt", "yuv420p10le"], &["weightp=1:weightb=1:bframes=3"]);
}

#[test]
fn skivor_och_rader() {
    let params = ["wpp=1:pools=4", "wpp=0", "slices=4", "slices=3:bframes=3"];
    all(SMALL, 8, &[], &params);
}

#[test]
fn bildernas_ordning() {
    let params = [
        "open-gop=1:keyint=8:min-keyint=8:bframes=3",
        "open-gop=0:keyint=6:min-keyint=6:bframes=2",
        "log2-max-poc-lsb=4:bframes=4",
        "temporal-layers=3:bframes=3",
        "intra-refresh=1:bframes=0:keyint=10",
        "repeat-headers=1:aud=1:hrd=1:vbv-bufsize=1000:vbv-maxrate=1000",
        "opt-qp-pps=1:opt-ref-list-length-pps=1:ref=4",
    ];
    all(SMALL, 20, &[], &params);
}

#[test]
fn radsprang() {
    same(SMALL, 12, &[], "interlace=tff:bframes=2");
    same(SMALL, 12, &[], "field=1:bframes=2");
}

#[test]
fn farger_och_bitdjup() {
    let formats = [
        "yuv420p10le",
        "yuv420p12le",
        "yuv422p",
        "yuv422p10le",
        "yuv422p12le",
        "yuv444p",
        "yuv444p10le",
        "yuv444p12le",
        "gray",
        "gray10le",
        "gray12le",
    ];
    for format in formats {
        same(TINY, 8, &["-pix_fmt", format], "bframes=2:hash=1");
        same(TINY, 4, &["-pix_fmt", format], "keyint=1:tskip=1:cu-lossless=1:scaling-list=default:hash=3");
    }
}

#[test]
fn udda_storlekar() {
    // libx265 cannot handle all small sizes; these can be encoded.
    for size in ["318x242", "322x246", "64x64"] {
        same(&format!("testsrc2=size={size}:rate=25"), 5, &[], "bframes=1");
    }
    for size in ["16x16", "640x16", "18x130", "130x18", "70x38"] {
        let source = format!("testsrc2=size={size}:rate=25");
        same(&source, 5, &[], "bframes=1:ctu=16");
        same(&source, 5, &["-pix_fmt", "yuv444p10le"], "bframes=1:ctu=16");
        same(&source, 5, &["-pix_fmt", "yuv422p"], "bframes=1:ctu=16");
    }
    same("testsrc2=size=66x34:rate=25", 5, &[], "bframes=1:ctu=32");
}
