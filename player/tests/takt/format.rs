//! Pictures in formats that no decoder handles: that must be said, and the sound must be heard.
use super::{Seen, film, stream, watch};
use super::mp4::whole;
use dopeplayer::demux::Codec;
use dopeplayer::net::Cause;
use dopeplayer::video::refusal;
use std::io::Cursor;
use std::time::Duration;

/// Flips one bit in each header, so that it says that it cannot be done, and why. `before` is what
/// comes before the header when it does not lie like that in the file. No tools make such films: FFmpeg
/// and x264 cannot handle them either.
fn broken(mut film: Vec<u8>, codec: Codec, mark: &[u8], before: &[u8], wanted: &str, only: Option<usize>) -> Vec<u8> {
    let look = |d: &[u8]| refusal::look(codec, &[before, d].concat());
    let (mut changed, mut seen) = (0, 0);
    for at in 0..film.len() {
        let end = (at + 60).min(film.len());
        if !film[at..end].starts_with(mark) || look(&film[at..end]) != Some(Ok(())) {
            continue;
        }
        seen += 1;
        if only.is_some_and(|n| n != seen) {
            continue;
        }
        for bit in 8 * mark.len()..8 * (end - at) {
            let flip = 0x80 >> (bit % 8);
            film[at + bit / 8] ^= flip;
            if look(&film[at..end]) == Some(Err(wanted)) {
                changed += 1;
                break;
            }
            film[at + bit / 8] ^= flip;
        }
    }
    println!("{codec:?}: {changed} huvuden");
    // In Matroska it is there only once, in the description.
    assert!(changed >= if before.is_empty() && only.is_none() { 5 } else { 1 }, "{wanted}");
    film
}

struct Told {
    after: Duration,
    cause: Option<Cause>,
    failed: bool,
}

fn told(input: dopeplayer::player::Source) -> (Seen, Option<Told>) {
    let mut told = None;
    let seen = watch(input, 1.0, |player, after| {
        if told.is_none() && player.error().is_some() {
            told = Some(Told { after, cause: player.cause(), failed: player.has_failed() });
        }
        // It gives up only when it is certain that no sound is coming, and that can take a little while.
        if let Some(told) = &mut told {
            told.failed = player.has_failed();
        }
    });
    (seen, told)
}

#[test]
fn format_som_inte_gar_sags_och_ljudet_spelas() {
    let x264 = |format: &'static str| ["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-pix_fmt", format];
    let sequence: &[u8] = &[0, 0, 1, 0x67];
    let hevc = ["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25", "-pix_fmt", "yuv444p"];
    let vp9 = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-g", "25", "-pix_fmt", "yuv444p", "-c:a", "libopus", "-f", "matroska"];
    let av1 = ["-c:v", "libsvtav1", "-preset", "12", "-g", "25", "-svtav1-params", "avif=0", "-c:a", "libopus", "-f", "matroska"];
    type Break = (Codec, &'static [u8], &'static str);
    let films: [(&str, Vec<&str>, Option<Break>, &str); 8] = [
        ("H.264, färgplan", x264("yuv444p").into(), Some((Codec::H264, sequence, "4:4:4 and the colors separately (separate_colour_plane)")), "H.264 with 4:4:4 and the colors separately (separate_colour_plane)"),
        ("H.264, olika djup", x264("yuv420p10le").into(), Some((Codec::H264, sequence, "different bit depths for luma and chroma")), "H.264 with different bit depths for luma and chroma"),
        ("HEVC", hevc.into(), Some((Codec::Hevc, &[0, 0, 1, 0x42, 1], "separate color planes")), "HEVC with separate color planes"),
        ("MPEG-2 4:2:2", vec!["-pix_fmt", "yuv422p"], None, "MPEG-2 with 4:2:2 color"),
        ("VP9", vp9.into(), Some((Codec::Vp9, &[], "reserved bit")), "VP9 with reserved bit"),
        ("AV1", av1.into(), Some((Codec::Av1, &[0x0a], "unknown profile")), "AV1 with unknown profile"),
        ("H.264 i Matroska", [&x264("yuv444p")[..], &["-f", "matroska"]].concat(), Some((Codec::H264, &[0x67], "4:4:4 and the colors separately (separate_colour_plane)")), "H.264 with 4:4:4 and the colors separately (separate_colour_plane)"),
        ("det som går", x264("yuv422p10le").into(), None, ""),
    ];
    std::thread::scope(|scope| {
        for (name, args, flip, wanted) in films {
            scope.spawn(move || {
                for silent in [false, true] {
                    let args = [&args[..], if silent { &["-an"] } else { &[] }].concat();
                    let data = film(5, &args);
                    let data = match flip {
                        // In Matroska the length comes before the part, instead of a start code.
                        Some((codec, mark, why)) if name.contains("Matroska") => broken(data, codec, mark, &[0, 0, 1], why, None),
                        Some((codec, mark, why)) => broken(data, codec, mark, &[], why, None),
                        None => data,
                    };
                    let input = if args.contains(&"matroska") { whole(&data) } else { stream(Cursor::new(data)) };
                    let (seen, told) = told(input);
                    let when = told.as_ref().map(|t| (t.after, t.failed));
                    println!("{name}, tyst {silent}: {:?} {when:?} {} pip, slut efter {:?}, {:?}", seen.error, seen.beeps.len(), seen.length, seen.stats);
                    if wanted.is_empty() {
                        assert!(seen.error.is_none() && seen.stats.shown == 125, "{name}");
                        continue;
                    }
                    let told = told.expect("inget fel sades");
                    assert_eq!(seen.error, Some(format!("the picture can't be shown: {wanted} is not supported")), "{name}");
                    assert!(told.cause == Some(Cause::Format) && told.after < Duration::from_secs(2) && seen.stats.shown == 0, "{name} {:?}", told.after);
                    assert_eq!((told.failed, seen.beeps.len()), (silent, if silent { 0 } else { 5 }), "{name}");
                    assert!(if silent { seen.length < Duration::from_secs(2) } else { seen.length > Duration::from_secs(4) }, "{name} {:?}", seen.length);
                }
            });
        }
    });
}

/// A program in the middle of a channel has a format that does not work. That is said then, and the
/// error is gone when the picture is back.
#[test]
fn formatet_byts_mitt_i_och_tillbaka() {
    let data = film(5, &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-sc_threshold", "0", "-pix_fmt", "yuv444p"]);
    let data = broken(data, Codec::H264, &[0, 0, 1, 0x67], &[], "4:4:4 and the colors separately (separate_colour_plane)", Some(3));
    let (seen, told) = told(stream(Cursor::new(data)));
    let told = told.expect("inget fel sades");
    println!("efter {:?}, sedan {:?}, {:?} {} pip", told.after, seen.error, seen.stats, seen.beeps.len());
    assert!((1.0..3.0).contains(&told.after.as_secs_f64()) && !told.failed && told.cause == Some(Cause::Format));
    assert_eq!((seen.error, seen.beeps.len(), seen.stats.shown), (None, 5, 100));
}

/// The container has a video track, but we do not recognize the format. The sound is played, and it is
/// said.
#[test]
fn okant_format_i_behallaren_sags() {
    let named = |kind: &str, from: &[u8], to: &[u8]| {
        let mut data = film(5, &["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "aac", "-f", kind]);
        let at = data.windows(from.len()).position(|w| w == from).unwrap();
        data[at..at + to.len()].copy_from_slice(to);
        data
    };
    for (data, format) in [
        (film(5, &["-c:v", "ffv1", "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "matroska"]), "V_FFV1"),
        (named("matroska", b"V_VP9", b"V_XP9"), "V_XP9"),
        (named("matroska", b"\x86\x85V_VP9", b"\xec"), "V_UNKNOWN"),
        (named("mp4", b"vp09", b"xp09"), "xp09"),
        (film(5, &["-c:v", "prores_ks", "-pix_fmt", "yuv422p10le", "-c:a", "pcm_s16le", "-f", "mov"]), "apch (ProRes)"),
        (film(5, &["-c:v", "libtheora", "-c:a", "libvorbis", "-f", "ogg"]), "Theora"),
    ] {
        let (seen, told) = told(whole(&data));
        let told = told.expect("inget fel sades");
        println!("{format}: {:?} efter {:?}, {} pip", seen.error, told.after, seen.beeps.len());
        assert_eq!(seen.error, Some(format!("the picture can't be shown: {format} is not supported")));
        assert!(told.cause == Some(Cause::Format) && !told.failed && told.after < Duration::from_secs(2) && seen.beeps.len() == 5, "{format}");
    }
}

/// If neither picture nor sound works it ends at once, but it must not look like an ordinary end.
#[test]
fn ljud_som_inte_gar_ar_ett_fel() {
    let twelve = |args: &[&str]| {
        let mut data = film(5, &[args, &["-c:a", "pcm_s16le", "-f", "matroska"]].concat());
        // BitDepth in Matroska: no one makes sound with twelve bits for us.
        let at = data.windows(4).position(|w| w == [0x62, 0x64, 0x81, 16]).unwrap();
        data[at + 3] = 12;
        data
    };
    for (name, args, failed) in [("utan bild", &["-vn"][..], true), ("ProRes", &["-c:v", "prores_ks", "-pix_fmt", "yuv422p10le"], true), ("MPEG-2", &[], false)] {
        let (seen, told) = told(whole(&twelve(args)));
        let told = told.expect("inget fel sades");
        println!("{name}: {:?} {:?} {}, slut efter {:?}", seen.error, told.cause, told.failed, seen.length);
        assert!(seen.error.is_some_and(|e| e.contains("12 bits")), "{name}");
        assert_eq!((told.cause, told.failed, seen.stats.shown), (Some(Cause::Format), failed, if failed { 0 } else { 125 }), "{name}");
    }
}
