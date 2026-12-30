//! Colors and HDR must come along from the file to the picture.
use crate::tools::{demuxer, run};
use dopeplayer::demux::{ColourInfo, Mastering};
use dopeplayer::video::vp9::Decoder;

const HDR: &str = "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:hdr10=1:max-cll=1000,400:\
    master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50):log-level=none";

fn convert(file: &[u8], args: &[&str], container: &str) -> Vec<u8> {
    let mut all = vec!["-v", "error", "-i", "-"];
    all.extend(args);
    all.extend(["-f", container]);
    if container == "mp4" {
        all.extend(["-movflags", "frag_keyframe+empty_moov"]);
    }
    all.push("-");
    run("ffmpeg", &all, file)
}

fn colour(file: &[u8]) -> ColourInfo {
    let mut demuxer = demuxer(file);
    let mut decoder = Decoder::new();
    let packet = demuxer.next_packet().unwrap();
    decoder.described = demuxer.tracks()[0].colour;
    decoder.push(&packet.data, packet.pts);
    decoder.next().unwrap().colour_info()
}

#[test]
fn hdr_foljer_med_bilden() {
    let source = ["-v", "error", "-f", "lavfi", "-i", "testsrc2=size=128x96:rate=25", "-frames:v", "3", "-pix_fmt", "yuv420p10le",
        "-c:v", "libx265", "-x265-params", HDR, "-f", "matroska", "-"];
    let hevc = run("ffmpeg", &source, &[]);
    let right = ColourInfo {
        primaries: 9,
        transfer: 16,
        matrix: 9,
        full_range: Some(false),
        mastering: Some(Mastering {
            primaries: [(34000, 16000), (13250, 34500), (7500, 3000)],
            white: (15635, 16450),
            brightest: 10_000_000,
            darkest: 50,
        }),
        light: Some((1000, 400)),
    };
    for container in ["webm", "mp4"] {
        let file = convert(&hevc, &["-c:v", "libvpx-vp9", "-cpu-used", "8", "-deadline", "realtime"], container);
        assert_eq!(colour(&file), right, "{container}");
    }
    // The same thing is read from the file for other formats.
    let file = convert(&hevc, &["-c", "copy", "-tag:v", "hvc1"], "mp4");
    let found = demuxer(&file).tracks()[0].colour.unwrap();
    assert_eq!((found.primaries, found.transfer, found.matrix), (9, 16, 9));
}

#[test]
fn full_skala_och_vanlig_hd() {
    for (matrix, range, wanted) in [("bt709", "pc", (1, true)), ("smpte170m", "tv", (6, false)), ("bt470bg", "tv", (5, false))] {
        let filter = format!("testsrc2=size=64x64,setparams=colorspace={matrix}:range={range}");
        let file = run("ffmpeg", &["-v", "error", "-f", "lavfi", "-i", &filter, "-frames:v", "1", "-pix_fmt", "yuv420p", "-c:v", "libvpx-vp9", "-f", "webm", "-"], &[]);
        let found = colour(&file);
        assert_eq!((found.matrix, found.full_range), (wanted.0, Some(wanted.1)), "{matrix}");
    }
}
