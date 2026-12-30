//! What comes with each picture besides the pixels: colors, HDR,
//! the shape of the pixels, the frame rate and how the picture is to be shown. What we expect
//! is written here as it was given to the encoder, and ffprobe must say the same.
use crate::tools::{decode, encode_as, frames_info, packet, stream_info};
use dopeplayer::video::hevc::Frame;
use dopeplayer::video::hevc::sei::{ContentLight, MasteringDisplay};
use std::collections::HashMap;

const SOURCE: &str = "testsrc2=size=128x96:rate=25";

/// The names ffprobe gives the numbers in ITU-T H.273.
fn primaries(value: u8) -> &'static str {
    match value {
        1 => "bt709",
        5 => "bt470bg",
        9 => "bt2020",
        12 => "smpte432",
        _ => "unknown",
    }
}

fn transfer(value: u8) -> &'static str {
    match value {
        1 => "bt709",
        14 => "bt2020-10",
        16 => "smpte2084",
        18 => "arib-std-b67",
        _ => "unknown",
    }
}

fn matrix(value: u8) -> &'static str {
    match value {
        1 => "bt709",
        5 => "bt470bg",
        9 => "bt2020nc",
        _ => "unknown",
    }
}

/// Compares what the picture carries with ffprobe, field by field.
fn compare(frame: &Frame, theirs: &HashMap<String, String>, what: &str) {
    let get = |key: &str| theirs.get(key).map_or("", |value| value.as_str());
    let colour = &frame.colour;
    assert_eq!(primaries(colour.primaries), get("color_primaries"), "{what}");
    assert_eq!(transfer(colour.transfer()), get("color_transfer"), "{what}");
    assert_eq!(matrix(colour.matrix), get("color_space"), "{what}");
    assert_eq!(if colour.full_range { "pc" } else { "tv" }, get("color_range"), "{what}");
    let (_, _, width, height) = frame.crop;
    assert_eq!((width.to_string().as_str(), height.to_string().as_str()), (get("width"), get("height")), "{what}");
    let aspect = frame.aspect.map_or("N/A".to_string(), |(w, h)| format!("{w}:{h}"));
    assert_eq!(aspect, get("sample_aspect_ratio").replace("0:1", "N/A"), "{what}");
    assert_eq!(u8::from(frame.key).to_string(), get("key_frame"), "{what}");
    let kind = format!("{:?}", frame.kind);
    assert_eq!(kind, get("pict_type"), "{what}");
    // FFmpeg counts a picture as a field when pic_struct says so (table D.2).
    let structure = frame.pic_timing.map_or(0, |timing| timing.pic_struct);
    assert_eq!(u8::from(matches!(structure, 1 | 2 | 9..=12)).to_string(), get("interlaced_frame"), "{what}");
    assert_eq!(u8::from(matches!(structure, 1 | 9 | 11)).to_string(), get("top_field_first"), "{what}");
    match colour.mastering_display {
        Some(display) => {
            let point = |name: &str| (get(&format!("{name}_x")).to_string(), get(&format!("{name}_y")).to_string());
            let ours = |(x, y): (u16, u16)| (format!("{x}/50000"), format!("{y}/50000"));
            // In the stream they are in the order green, blue, red.
            assert_eq!(ours(display.primaries[0]), point("green"), "{what}");
            assert_eq!(ours(display.primaries[1]), point("blue"), "{what}");
            assert_eq!(ours(display.primaries[2]), point("red"), "{what}");
            assert_eq!(ours(display.white_point), point("white_point"), "{what}");
            assert_eq!(format!("{}/10000", display.max_luminance), get("max_luminance"), "{what}");
            assert_eq!(format!("{}/10000", display.min_luminance), get("min_luminance"), "{what}");
        }
        None => assert_eq!(get("max_luminance"), "", "{what}"),
    }
    match colour.content_light {
        Some(light) => {
            assert_eq!(light.max_content_light_level.to_string(), get("max_content"), "{what}");
            assert_eq!(light.max_pic_average_light_level.to_string(), get("max_average"), "{what}");
        }
        None => assert_eq!(get("max_content"), "", "{what}"),
    }
}

/// Encodes, decodes and compares every picture with ffprobe.
fn described(source: &str, options: &[&str], params: &str) -> Vec<Frame> {
    let stream = encode_as(source, 9, options, &format!("keyint=4:min-keyint=4:scenecut=0:bframes=2:{params}"), "hevc");
    let (frames, _) = decode(&[packet(&stream)]);
    let theirs = frames_info(&stream, "hevc");
    assert_eq!(frames.len(), 9, "{params}");
    assert_eq!(theirs.len(), 9, "{params}");
    for (number, (frame, theirs)) in frames.iter().zip(&theirs).enumerate() {
        compare(frame, theirs, &format!("{params}, bild {number}"));
    }
    let rate = stream_info(&stream, "hevc").into_iter().find(|(key, _)| key == "r_frame_rate").unwrap().1;
    assert!(frames.iter().all(|frame| frame.rate.map(|(n, d)| format!("{n}/{d}")) == Some(rate.clone())), "{params}: {rate}");
    frames
}

#[test]
fn hdr10() {
    let display = "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)";
    let params = format!("colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:{display}:max-cll=1000,400:chromaloc=2:hdr10=1");
    let frames = described(SOURCE, &["-pix_fmt", "yuv420p10le"], &params);
    let expected = MasteringDisplay {
        primaries: [(13250, 34500), (7500, 3000), (34000, 16000)],
        white_point: (15635, 16450),
        max_luminance: 10_000_000,
        min_luminance: 1,
    };
    for frame in &frames {
        let colour = &frame.colour;
        assert_eq!((colour.primaries, colour.transfer, colour.matrix, colour.full_range), (9, 16, 9, false));
        assert!(colour.pq() && !colour.hlg());
        assert_eq!(colour.chroma_loc, Some((2, 2)));
        assert_eq!(colour.mastering_display, Some(expected));
        assert_eq!(colour.content_light, Some(ContentLight { max_content_light_level: 1000, max_pic_average_light_level: 400 }));
        assert_eq!(frame.format().depth_luma, 10);
    }
}

#[test]
fn hlg() {
    // Straightforward, and as a stream that can also be shown as ordinary
    // (alternative transfer characteristics).
    let frames = described(SOURCE, &["-pix_fmt", "yuv420p10le"], "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc");
    assert!(frames.iter().all(|frame| frame.colour.hlg() && frame.colour.transfer == 18 && frame.colour.preferred_transfer.is_none()));
    let frames = described(SOURCE, &["-pix_fmt", "yuv420p10le"], "colorprim=bt2020:transfer=bt2020-10:colormatrix=bt2020nc:atc-sei=18");
    assert!(frames.iter().all(|frame| frame.colour.hlg() && frame.colour.transfer == 14 && frame.colour.preferred_transfer == Some(18)));
    assert!(frames.iter().all(|frame| frame.colour.mastering_display.is_none() && frame.colour.content_light.is_none()));
}

#[test]
fn vanliga_farger_och_inga_alls() {
    let frames = described(SOURCE, &[], "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=full");
    assert!(frames.iter().all(|frame| frame.colour.full_range && frame.colour.primaries == 1 && !frame.colour.pq() && !frame.colour.hlg()));
    let frames = described(SOURCE, &[], "colorprim=bt470bg:colormatrix=bt470bg");
    assert!(frames.iter().all(|frame| (frame.colour.primaries, frame.colour.transfer, frame.colour.matrix) == (5, 2, 5)));
    // Nothing said: 2 means unknown.
    let frames = described(SOURCE, &[], "info=0");
    assert!(frames.iter().all(|frame| (frame.colour.primaries, frame.colour.transfer, frame.colour.matrix) == (2, 2, 2)));
    assert!(frames.iter().all(|frame| !frame.colour.full_range && frame.colour.chroma_loc.is_none()));
}

#[test]
fn form_takt_och_beskarning() {
    // The shape from the table (16:11 is number 4 in table E.1) and written out.
    let frames = described(SOURCE, &["-vf", "setsar=16/11"], "info=0");
    assert!(frames.iter().all(|frame| frame.aspect == Some((16, 11)) && frame.rate == Some((25, 1))));
    let frames = described("testsrc2=size=318x242:rate=30000/1001", &["-vf", "setsar=64/45"], "info=0");
    for frame in &frames {
        assert_eq!((frame.aspect, frame.rate), (Some((64, 45)), Some((30000, 1001))));
        // The coded picture is larger than the one shown.
        assert_eq!(frame.crop, (0, 0, 318, 242));
        assert_eq!((frame.format().width, frame.format().height), (320, 248));
        assert!(frame.plane(0).width == 320 && frame.plane(0).stride >= 320 && frame.plane(1).height == 124);
    }
}

#[test]
fn falt() {
    // Each picture is a field, alternating top and bottom.
    let frames = described(SOURCE, &[], "interlace=tff");
    let structures: Vec<u8> = frames.iter().map(|frame| frame.pic_timing.expect("ingen pic_timing").pic_struct).collect();
    assert!(structures.iter().all(|structure| matches!(structure, 1 | 2 | 9..=12)), "{structures:?}");
    assert!(structures.iter().any(|structure| matches!(structure, 1 | 9 | 11)), "{structures:?}");
    assert!(structures.iter().any(|structure| matches!(structure, 2 | 10 | 12)), "{structures:?}");
    let frames = described(SOURCE, &[], "interlace=bff");
    assert!(matches!(frames[0].pic_timing.unwrap().pic_struct, 2 | 10 | 12));
}
