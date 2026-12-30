//! MP4 and MKV: the same content as when ffmpeg remuxes, and a file that holds all the way.
use super::common::{Temp, ffmpeg, ffprobe};
use super::avbrott::joined;
use super::writer::{Ts, clut, composition, dvb_pes};
use super::{FILM, Keys, all, film, is_picture, lines, pictures, save, whole};
use dopeplayer::demux::{Demuxer, auto::Auto, ts::TsDemuxer};
use std::process::Command;

const HEVC: [&str; 6] = ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "keyint=25:log-level=error"];

/// The boxes at the top level: the names, and where they are.
fn boxes(data: &[u8]) -> Vec<(String, usize, usize)> {
    let (mut at, mut out) = (0, Vec::new());
    while at < data.len() {
        let size = u32::from_be_bytes(data[at..at + 4].try_into().unwrap()) as usize;
        let size = if size == 1 { u64::from_be_bytes(data[at + 8..at + 16].try_into().unwrap()) as usize } else { size };
        out.push((String::from_utf8_lossy(&data[at + 4..at + 8]).into_owned(), at, size));
        assert!(size >= 8 && at + size <= data.len(), "{out:?} i {}", data.len());
        at += size;
    }
    out
}

fn names(data: &[u8]) -> String {
    boxes(data).into_iter().map(|b| b.0).collect::<Vec<_>>().join(" ")
}

/// ffmpeg must be able to decode everything without a single complaint.
pub fn clean(name: &str, path: &str) {
    let out = Command::new("ffmpeg").args(["-v", "error", "-i", path, "-map", "0:v?", "-map", "0:a?", "-f", "null", "-"]).output().unwrap();
    assert!(out.status.success() && out.stderr.is_empty(), "{name}: {}", String::from_utf8_lossy(&out.stderr));
}

/// The same pictures, the same frames of sound and the same times as in the reference, from the first
/// picture.
fn like(name: &str, facit: &str, path: &str) {
    let (right, ours) = (lines(facit), lines(path));
    if right.iter().any(is_picture) {
        let (theirs, mine) = (pictures(facit), pictures(path));
        let wrong = theirs.iter().zip(&mine).position(|(a, b)| a != b);
        assert_eq!((wrong, mine.len()), (None, theirs.len()), "{name}");
    }
    let start = |lines: &[super::Line]| lines[0].pieces.iter().find(|p| p.key).unwrap().pts.unwrap();
    let (a0, b0) = (start(&right), start(&ours));
    assert_eq!(ours.len(), right.len(), "{name}");
    for (right, ours) in right.iter().zip(&ours) {
        let (codec, picture) = (&right.codec, is_picture(right));
        assert_eq!((&ours.codec, &ours.language), (codec, &right.language), "{name}");
        let want: Vec<_> = right.pieces.iter().filter(|p| p.pts.unwrap() - a0 >= -90).collect();
        println!("{name}, {codec}: {} av {}", ours.pieces.len(), want.len());
        assert_eq!(ours.pieces.len(), want.len(), "{name}, {codec}");
        for (n, (a, b)) in want.iter().zip(&ours.pieces).enumerate() {
            assert!(picture || a.hash == b.hash, "{name}, {codec} paket {n}");
            assert_eq!(a.key, b.key, "{name}, {codec} paket {n}");
            let by = (b.pts.unwrap() - b0) - (a.pts.unwrap() - a0);
            assert!(by.abs() <= 180, "{name}, {codec} paket {n}: {by}");
        }
    }
}

/// ffmpeg remuxes `from` to a new file.
fn packed(from: &str, to: &str, extra: &[&str]) {
    ffmpeg(&[&["-i", from, "-map", "0", "-c", "copy"], extra, &["-y", to, "-map", "0:0", "-t", "0.1", "-f", "null"]].concat(), &[]);
}

#[test]
fn blir_som_nar_ffmpeg_gor_det() {
    let hevc = [&HEVC[..], &["-c:a", "eac3"]].concat();
    let sources: [(&str, &[&str], &str); 7] = [
        ("ts med h264", FILM, "mpegts"),
        ("mp4 med h264", FILM, "mp4"),
        ("mkv med h264", FILM, "matroska"),
        ("ts med hevc", &hevc, "mpegts"),
        ("mkv med hevc", &hevc, "matroska"),
        ("ts med mpeg2", &["-c:v", "mpeg2video", "-g", "12", "-bf", "2", "-c:a", "mp2"], "mpegts"),
        ("bara ljud", &["-map", "1", "-c:a", "aac", "-ar", "44100"], "mpegts"),
    ];
    std::thread::scope(|scope| {
        for (n, (name, extra, format)) in sources.into_iter().enumerate() {
            scope.spawn(move || {
                let data = film(6, &[extra, &["-f", format]].concat());
                let from = Temp::with(&format!("format-fran-{n}.{format}"), &data);
                for end in ["mp4", "mkv"] {
                    let name = format!("{name} till {end}");
                    let (theirs, to) = (Temp::new(&format!("format-facit-{n}.{end}")), Temp::new(&format!("format-till-{n}.{end}")));
                    packed(&from.0, &theirs.0, &[]);
                    let status = save(&name, whole(&data), Keys::default(), &to.0);
                    assert!((status.seconds - 6.0).abs() < 0.2 && status.joined == 0 && status.omitted.is_empty(), "{name}: {status:?}");
                    if end == "mp4" {
                        // From a pipe ffmpeg writes no length in MKV. Then the table does not fit at the beginning.
                        let order = if format == "matroska" { "ftyp free mdat moov" } else { "ftyp free moov free mdat" };
                        assert_eq!(names(&to.read()), order, "{name}");
                    }
                    clean(&name, &to.0);
                    like(&name, &theirs.0, &to.0);
                    let long = |path: &str| ffprobe(&["-show_entries", "format=duration"], path)[0]["duration"].parse::<f64>().unwrap();
                    assert!((long(&to.0) - long(&theirs.0)).abs() < 0.07, "{name}: {} {}", long(&to.0), long(&theirs.0));
                }
            });
        }
    });
}

/// What it says about the tracks: shape, colors, language and name.
fn about(path: &str) -> Vec<Vec<(String, String)>> {
    let what = "stream=index,codec_name,profile,width,height,sample_aspect_ratio,pix_fmt,color_range,color_space,color_transfer,color_primaries,sample_rate,channels,r_frame_rate:stream_tags=language,title:stream_side_data=rotation";
    let mut all: Vec<Vec<(String, String)>> = ffprobe(&["-show_entries", what], path).into_iter().map(|s| s.into_iter().collect()).collect();
    all.iter_mut().for_each(|s| s.sort());
    all
}

/// Everything MKV can carry, and how it is to be shown.
#[test]
fn alla_format_i_mkv() {
    let text = Temp::with("format-text.srt", "1\n00:00:00,500 --> 00:00:01,250\nHej på dig\n\n2\n00:00:02,000 --> 00:00:03,500\nTvå\nrader\n\n".as_bytes());
    let picture = "testsrc2=size=320x240:rate=25:duration=4";
    let sound = "anoisesrc=duration=4:r=48000:seed=2:a=0.3";
    let inputs = ["-f", "lavfi", "-i", picture, "-f", "lavfi", "-i", sound, "-i", &text.0];
    let hdr = ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=error:keyint=25:open-gop=0:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50):max-cll=1000,400"];
    std::thread::scope(|scope| {
        for (n, (name, extra)) in [
            ("vp9 och opus", &["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-g", "25", "-c:a", "libopus"][..]),
            ("vp8 och vorbis", &["-c:v", "libvpx", "-deadline", "realtime", "-g", "25", "-c:a", "libvorbis"]),
            ("h264 och flac", &["-c:v", "libx264", "-g", "25", "-vf", "setsar=16/11", "-c:a", "flac"]),
            ("hdr och pcm", &[&hdr[..], &["-c:a", "pcm_s24le"]].concat()),
        ]
        .into_iter()
        .enumerate()
        {
            let extra = extra.to_vec();
            scope.spawn(move || {
                let from = Temp::new(&format!("format-alla-{n}.mkv"));
                let maps = ["-map", "0", "-map", "1", "-map", "2", "-map", "2", "-c:s:0", "srt", "-c:s:1", "ass", "-metadata:s:a:0", "language=swe", "-metadata:s:a:0", "title=Med röst", "-metadata:s:s:0", "language=fin"];
                ffmpeg(&[&inputs[..], &maps, &extra, &["-y", &from.0, "-map", "0:0", "-t", "0.1", "-f", "null"]].concat(), &[]);
                let to = Temp::new(&format!("format-alla-till-{n}.mkv"));
                let status = save(name, whole(&from.read()), Keys::default(), &to.0);
                assert!(status.omitted.is_empty(), "{name}: {status:?}");
                clean(name, &to.0);
                like(name, &from.0, &to.0);
                assert_eq!(about(&to.0), about(&from.0), "{name}");
                let texts = |path: &str| ffprobe(&["-select_streams", "s", "-show_packets", "-show_entries", "packet=stream_index,pts_time,duration_time,data_hash"], path);
                assert_eq!((texts(&to.0).len(), texts(&to.0)), (4, texts(&from.0)), "{name}");
            });
        }
    });
}

/// The resolution and the sound change midway, as when a broadcast goes to commercials and back.
#[test]
fn byter_form_mitt_i() {
    let part = |size: &str, rate: &str| {
        film(3, &["-map", "0", "-map", "1", "-vf", &format!("scale={size}"), "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-c:a", "aac", "-ar", rate])
    };
    let (a, b) = (part("320:240", "48000"), part("256:144", "44100"));
    let data = joined(&[a.clone(), b, a]);
    let ts = Temp::new("format-byte.ts");
    all("byte", whole(&data), Keys::default(), &ts.0);
    // Everything in the same size, so that it can be compared.
    let seen = |path: &str| {
        let out = ffmpeg(&["-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-vf", "scale=160:120", "-f", "framecrc"], &[]);
        String::from_utf8(out).unwrap().lines().filter(|l| !l.starts_with('#')).map(|l| l.rsplit(',').next().unwrap().trim().to_owned()).collect::<Vec<_>>()
    };
    let right = seen(&ts.0);
    assert_eq!(right.len(), 225);
    for end in ["mp4", "mkv"] {
        let to = Temp::new(&format!("format-byte.{end}"));
        let status = save(end, whole(&data), Keys::default(), &to.0);
        assert_eq!(status.joined, 2, "{end}");
        clean(end, &to.0);
        let ours = seen(&to.0);
        assert_eq!((right.iter().zip(&ours).position(|(a, b)| a != b), ours.len()), (None, right.len()), "{end}");
        // And when someone jumps straight into the last part.
        let late = ffmpeg(&["-ss", "7", "-i", &to.0, "-map", "0:v", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray"], &[]);
        assert_eq!(late.len(), 320 * 240, "{end}");
    }
}

/// Our own reader sees the same thing in our file as in the one from ffmpeg.
#[test]
fn vi_laser_det_vi_skriver() {
    let data = film(6, FILM);
    let from = Temp::with("format-egen.ts", &data);
    let read = |data: &[u8]| {
        let mut demuxer = Auto::new(Some(data.len() as u64), Keys::default());
        let (mut at, mut out) = (0, Vec::new());
        loop {
            if let Some(jump) = demuxer.jump() {
                at = jump as usize;
            }
            let end = (at + 50_000).min(data.len());
            if at >= data.len() { demuxer.finish() } else { demuxer.push(&data[at..end]) }
            while let Some(p) = demuxer.next_packet() {
                out.push((p.track, p.pts.unwrap() as i64, p.keyframe));
            }
            if at >= data.len() {
                break;
            }
            at = end;
        }
        (demuxer.duration().unwrap(), demuxer.tracks().iter().map(|t| (t.codec, t.language.clone(), t.default)).collect::<Vec<_>>(), out)
    };
    for end in ["mp4", "mkv"] {
        let (theirs, to) = (Temp::new(&format!("format-egen-facit.{end}")), Temp::new(&format!("format-egen-till.{end}")));
        packed(&from.0, &theirs.0, &[]);
        save(end, whole(&data), Keys::default(), &to.0);
        let ((a_long, a_tracks, a), (b_long, b_tracks, b)) = (read(&theirs.read()), read(&to.read()));
        assert!(a_long.abs_diff(b_long) < 9000, "{end}: {a_long} {b_long}");
        println!("{end}: {a_tracks:?} {b_tracks:?}");
        assert_eq!(b_tracks.iter().map(|t| (t.0, &t.1)).collect::<Vec<_>>(), a_tracks.iter().map(|t| (t.0, &t.1)).collect::<Vec<_>>(), "{end}");
        for track in 1..=3 {
            // The files start at different times, but video and sound must belong together.
            let of = |all: &[(u32, i64, bool)], n: u32| all.iter().filter(|p| p.0 == n).map(|p| (p.1, p.2)).collect::<Vec<_>>();
            let zero = |all: &[(u32, i64, bool)]| of(all, 1)[0].0;
            let (right, ours) = (of(&a, track), of(&b, track));
            let right: Vec<_> = right.into_iter().filter(|p| p.0 >= zero(&a) - 90).collect();
            assert_eq!(ours.len(), right.len(), "{end}, spår {track}");
            for (x, y) in right.iter().zip(&ours) {
                assert!(((x.0 - zero(&a)) - (y.0 - zero(&b))).abs() <= 180 && x.1 == y.1, "{end}, spår {track}: {x:?} {y:?}");
            }
        }
    }
}

/// DVB subtitles are laid out differently in MKV.
#[test]
fn dvb_texter_i_mkv() {
    let dvb = [&[0x59, 8][..], b"nor", &[0x10, 0, 2, 0, 3]].concat();
    let picture = film(4, &["-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "0"]);
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&picture);
    demuxer.finish();
    let mut ts = Ts::new(&[(0x101, 0x1b, vec![]), (0x103, 6, dvb)]);
    for n in 0.. {
        let Some(packet) = demuxer.next_packet() else { break };
        ts.pes(0x101, packet.pts.unwrap(), &packet.data);
        if n % 10 == 0 {
            ts.pes(0x103, packet.pts.unwrap(), &dvb_pes(&[composition(2, 5, 2, &[]), clut(2, 0, 4, true, &[(n, [1, 2, 3, 4])])]));
        }
    }
    let (from, to, theirs) = (Temp::with("format-dvb.ts", &ts.data), Temp::new("format-dvb-till.mkv"), Temp::new("format-dvb-facit.mkv"));
    save("dvb", whole(&ts.data), Keys::default(), &to.0);
    packed(&from.0, &theirs.0, &[]);
    let (right, ours) = (lines(&theirs.0), lines(&to.0));
    assert_eq!((&ours[1].codec[..], ours[1].language.as_deref()), ("dvb_subtitle", Some("nor")));
    let hashes = |l: &super::Line| l.pieces.iter().map(|p| p.hash.clone()).collect::<Vec<_>>();
    assert_eq!((hashes(&ours[1]).len(), hashes(&ours[1])), (10, hashes(&right[1])));
    let private = |path: &str| ffprobe(&["-select_streams", "s", "-show_streams", "-show_entries", "stream=extradata_hash"], path)[0].get("extradata_hash").cloned();
    assert_eq!(private(&to.0), private(&theirs.0));
    // In MP4 there is no place for them, and that is reported.
    let to = Temp::new("format-dvb-till.mp4");
    assert_eq!(save("dvb i mp4", whole(&ts.data), Keys::default(), &to.0).omitted, ["DvbSubtitle can't be saved in MP4"]);
    clean("dvb i mp4", &to.0);
}

/// The times jump, and another sound comes midway. Our TS is tested separately, and is the reference.
#[test]
fn hopp_och_ett_spar_till() {
    let part = |offset: &str, sounds: &[&str]| film(4, &[&["-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-c:a", "aac", "-output_ts_offset", offset][..], sounds].concat());
    let (one, two) = (&["-map", "1"][..], &["-map", "1", "-map", "1", "-c:a:1", "ac3"][..]);
    let data = joined(&[part("100", one), part("50000", two), part("3", two)]);
    let ts = Temp::new("format-hopp.ts");
    all("hopp", whole(&data), Keys::default(), &ts.0);
    for end in ["mp4", "mkv"] {
        let (theirs, to) = (Temp::new(&format!("format-hopp-facit.{end}")), Temp::new(&format!("format-hopp-till.{end}")));
        packed(&ts.0, &theirs.0, &[]);
        let status = save(end, whole(&data), Keys::default(), &to.0);
        assert_eq!((status.joined, &status.omitted[..]), (2, &[][..]), "{end}");
        clean(end, &to.0);
        assert_eq!(lines(&to.0).len(), 3, "{end}");
        like(end, &theirs.0, &to.0);
    }
}

/// If the computer dies right before the tables are swapped the file must still be playable, with
/// everything in it.
#[test]
fn innan_bytet_gar_allt_att_spela() {
    for (name, format) in [("först", "mpegts"), ("sist", "matroska")] {
        let to = Temp::new(&format!("format-bytet-{name}.mp4"));
        save(name, whole(&film(4, &[FILM, &["-f", format]].concat())), Keys::default(), &to.0);
        let right = lines(&to.0);
        let mut data = to.read();
        let all = boxes(&data);
        let (free, big) = (all.iter().find(|b| b.0 == "free").unwrap().1, all.iter().find(|b| b.0 == "mdat").unwrap().1);
        data[free..free + 4].copy_from_slice(&((big + 16 - free) as u32).to_be_bytes());
        assert!(names(&data).starts_with("ftyp free moov moof mdat moof mdat"), "{name}: {}", names(&data));
        assert_eq!(names(&data).matches("moov").count(), 1, "{name}");
        let before = Temp::with(&format!("format-fore-{name}.mp4"), &data);
        clean(name, &before.0);
        for (a, b) in right.iter().zip(lines(&before.0)) {
            assert_eq!(a.pieces.len(), b.pieces.len(), "{name}");
            for (x, y) in a.pieces.iter().zip(&b.pieces) {
                // It rounds the time to the film's clock one more time.
                assert!((&x.hash, x.key) == (&y.hash, y.key) && (x.pts.unwrap() - y.pts.unwrap()).abs() < 9, "{name}: {x:?} {y:?}");
            }
        }
    }
}
