//! Files from FFmpeg, packet by packet against ffprobe.
use super::common::{Temp, ffmpeg, ffprobe, hash};
use super::{film, read};
use dopeplayer::demux::{Codec, Demuxer, Packet, mp4::Mp4Demuxer};
use std::collections::HashMap;

/// Is the packet only to be decoded, not seen or heard?
fn hidden(p: &Packet) -> bool {
    (p.trim_start + p.trim_end) * 9 / 100_000 + 2 >= p.duration.unwrap() && p.trim_start + p.trim_end > 0
}

/// All packets in each track, with the same time, length, marking and content.
/// `ordered`: and the tracks interleaved in the same order.
///
/// Without an edit list FFmpeg moves the picture to the largest offset below zero. Then the difference
/// is the same everywhere, `shift` seconds.
fn compare(name: &str, path: &str, ordered: bool, shift: f64) -> (Mp4Demuxer, Vec<Packet>) {
    let (demuxer, ours) = read(&std::fs::read(path).unwrap(), 5000);
    assert_eq!((demuxer.losses, demuxer.error()), (0, None), "{name}");
    compare_streams(name, path, &demuxer);
    let theirs = ffprobe(&["-show_packets"], path);
    let mut worst = 0f64;
    for (index, track) in demuxer.tracks().iter().enumerate() {
        let a: Vec<_> = ours.iter().filter(|p| p.track == track.id).collect();
        let b: Vec<_> = theirs.iter().filter(|p| p["stream_index"] == index.to_string()).collect();
        // FFmpeg sometimes reads more sound before the start than is needed.
        let extra = b.len().checked_sub(a.len()).unwrap_or_else(|| panic!("{name} {index}: {} mot {}", a.len(), b.len()));
        let discarded = |p: &HashMap<String, String>| p["flags"].contains('D');
        assert!(b[..extra].iter().all(|p| discarded(p)) && (extra == 0 || track.audio.is_some()), "{name} {index}: {extra} saknas");
        for (n, (a, b)) in a.into_iter().zip(&b[extra..]).enumerate() {
            let place = format!("{name}, spår {index}, paket {n}, {:?}, {:?} ({}, {})", a.pts, a.duration, a.trim_start, a.trim_end);
            assert_eq!((a.data.len().to_string(), hash(&a.data)), (b["size"].clone(), b["data_hash"].clone()), "{place}");
            assert_eq!(a.keyframe, b["flags"].starts_with('K'), "{place}");
            assert_eq!(hidden(a), discarded(b), "{place} {b:?}");
            assert!(!a.discontinuity, "{place}");
            let number = |key: &str| b.get(key).and_then(|v| v.parse::<f64>().ok());
            if !hidden(a) {
                let ours = a.pts.unwrap() as f64 / 90_000.0 - a.trim_start as f64 / 1e9;
                worst = worst.max((ours - number("pts_time").unwrap() + shift).abs());
            }
            // For video ffprobe gives the time to the next picture shown. The file gives the time to the next one
            // decoded.
            let next = next_decode(&theirs, b).filter(|_| track.video.is_some()).zip(number("dts_time")).map(|(b, a)| b - a);
            let lengths = [number("duration_time"), next];
            let ours = a.duration.unwrap() as f64 / 90_000.0;
            let near = |l: &f64| (ours - l).abs() < 1.2e-5 || (ours - a.trim_end as f64 / 1e9 - l).abs() < 1.2e-5;
            // A last text without a length gets one from ffprobe.
            if a.trim_start == 0 && lengths[0].is_some() && a.duration != Some(0) {
                assert!(lengths.iter().flatten().any(near), "{place} {lengths:?}");
            }
            let rate = track.audio.map_or(0, |a| u64::from(a.rate));
            let samples = |ns: u64| (ns * rate + 500_000_000) / 1_000_000_000;
            let skip = |key: &str| number(key).unwrap_or(0.0) as u64;
            if track.audio.is_some() && !hidden(a) {
                // If the track starts with empty space ffprobe misses the end: 283 packets, 1024 before and 288000
                // that are heard.
                let theirs = if name == "sen.mp4" && n == 282 { 768 } else { skip("side_datum/skip_samples:discard_padding") };
                assert_eq!(samples(a.trim_end), theirs, "{place}");
            }
        }
    }
    assert!(worst < 1.2e-5, "{name}: {worst}");
    if ordered {
        // In the order they lie in the file. ffprobe sometimes deviates by a couple of packets.
        let mut places: Vec<(u64, &String)> = theirs.iter().map(|p| (p["pos"].parse().unwrap(), &p["data_hash"])).collect();
        places.sort();
        let theirs = places.into_iter().map(|p| p.1.clone());
        assert!(ours.iter().map(|p| hash(&p.data)).eq(theirs), "{name}: annan ordning");
    }
    println!("{name}: {} paket, störst skillnad i tid {:.1} µs", ours.len(), worst * 1e6);
    (demuxer, ours)
}

/// When the next packet in the same track is decoded.
fn next_decode(all: &[HashMap<String, String>], this: &HashMap<String, String>) -> Option<f64> {
    let place = all.iter().position(|p| std::ptr::eq(p, this))?;
    all[place + 1..].iter().find(|p| p["stream_index"] == this["stream_index"])?["dts_time"].parse().ok()
}

fn compare_streams(name: &str, path: &str, demuxer: &Mp4Demuxer) {
    let theirs = ffprobe(&["-show_streams"], path);
    assert_eq!(theirs.len(), demuxer.tracks().len(), "{name}");
    for (a, b) in demuxer.tracks().iter().zip(&theirs) {
        let pcm = |big_endian, float| Codec::Pcm { big_endian, float };
        let codec = match b["codec_name"].as_str() {
            "h264" => Codec::H264,
            "hevc" => Codec::Hevc,
            "mpeg2video" | "mpeg1video" => Codec::Mpeg2Video,
            "mpeg4" => Codec::Mpeg4,
            "vp9" => Codec::Vp9,
            "av1" => Codec::Av1,
            "mp2" | "mp3" => Codec::MpegAudio,
            "aac" => Codec::Aac,
            "ac3" => Codec::Ac3,
            "eac3" => Codec::Eac3,
            "dts" => Codec::Dts,
            "truehd" => Codec::TrueHd,
            "opus" => Codec::Opus,
            "vorbis" => Codec::Vorbis,
            "flac" => Codec::Flac,
            "pcm_s16le" | "pcm_s24le" => pcm(false, false),
            "pcm_s16be" | "pcm_s24be" | "pcm_s32be" => pcm(true, false),
            "pcm_f32le" => pcm(false, true),
            "pcm_f32be" | "pcm_f64be" => pcm(true, true),
            "mov_text" => Codec::Tx3g,
            "dvd_subtitle" => Codec::VobSub,
            "webvtt" => Codec::WebVtt,
            other => panic!("{other}"),
        };
        assert_eq!(a.codec, codec, "{name}");
        assert_eq!(a.id.to_string(), b["id"].trim_start_matches("0x"), "{name}");
        assert_eq!(a.language, b.get("tag:language").filter(|l| *l != "und").cloned(), "{name}");
        assert_eq!(a.default, b["disposition:default"] == "1", "{name}");
        let private = match a.codec {
            Codec::Flac => &a.private[8..42],
            // Our own description, for the decoder.
            Codec::Pcm { .. } => {
                assert_eq!(dopeplayer::demux::AudioInfo::from_bytes(&a.private), a.audio, "{name}");
                &[]
            }
            _ => &a.private[..],
        };
        // Dolby's box may come along, although FFmpeg does not show it. MPEG-2 takes it from the picture.
        if !matches!(a.codec, Codec::Ac3 | Codec::Eac3 | Codec::Mpeg2Video | Codec::Dts | Codec::TrueHd) {
            assert_eq!(b.get("extradata_hash").cloned(), (!private.is_empty()).then(|| hash(private)), "{name} {:?}", a.codec);
        }
        if let Some(v) = a.video {
            assert_eq!((v.width.to_string(), v.height.to_string()), (b["width"].clone(), b["height"].clone()), "{name}");
            if let Some((w, h)) = b.get("display_aspect_ratio").and_then(|d| d.split_once(':')) {
                assert_eq!(v.display.0 * h.parse::<u32>().unwrap(), v.display.1 * w.parse::<u32>().unwrap(), "{name}");
            }
        }
        if let Some(s) = a.audio {
            assert_eq!((s.rate.to_string(), s.channels.to_string()), (b["sample_rate"].clone(), b["channels"].clone()), "{name}");
        }
    }
    let format = &ffprobe(&["-show_format"], path)[0];
    if let Some(duration) = demuxer.duration() {
        let theirs: f64 = format["duration"].parse().unwrap();
        // ffprobe sometimes includes the sound that is to be removed at the start. In indexes the start is not
        // always included.
        let limit = if theirs > 0.0 && demuxer.fragments() { 0.1 } else { 0.022 };
        assert!((duration as f64 / 90_000.0 - theirs).abs() < limit, "{name}: {duration} {theirs}");
    }
}

#[test]
fn samma_paket_som_ffprobe() {
    let x264 = "-c:v libx264 -preset veryfast -g 25 -bf 2";
    let variants: Vec<(&str, String)> = vec![
        ("h264.mp4", format!("-map 0 -map 1 -map 1 -map 2 {x264} -c:a:0 aac -c:a:1 ac3 -c:s mov_text -metadata:s:a:0 language=swe \
            -metadata:s:a:1 language=eng -metadata:s:s:0 language=fin -disposition:a:1 0")),
        ("faststart.mp4", format!("-map 0 -map 1 {x264} -c:a aac -movflags faststart")),
        ("hevc.mp4", "-map 0 -map 1 -map 1 -c:v libx265 -preset ultrafast -x265-params log-level=none:keyint=50 -c:a:0 eac3 -c:a:1 libopus -aspect 16:9 -tag:v hvc1".into()),
        ("hev1.mp4", "-map 0 -c:v libx265 -preset ultrafast -x265-params log-level=none -tag:v hev1".into()),
        ("avc3.mp4", format!("-map 0 {x264} -tag:v avc3")),
        ("mpeg2.mp4", "-map 0 -map 1 -c:v mpeg2video -bf 2 -c:a mp2".into()),
        ("mpeg2.mov", "-map 0 -map 1 -c:v mpeg2video -bf 2 -c:a pcm_s16be".into()),
        ("mpeg4.mp4", "-map 0 -map 1 -c:v mpeg4 -bf 2 -c:a libmp3lame".into()),
        ("vp9.mp4", "-map 0 -map 1 -c:v libvpx-vp9 -deadline realtime -cpu-used 8 -c:a flac".into()),
        ("av1.mp4", "-map 0 -map 1 -c:v libaom-av1 -usage realtime -cpu-used 8 -c:a libvorbis".into()),
        ("dts.mp4", "-map 1 -map 1 -strict -2 -ac 2 -c:a:0 dca -c:a:1 truehd".into()),
        ("pcm.mov", "-map 1 -map 1 -map 1 -map 1 -c:a:0 pcm_s16le -c:a:1 pcm_s24be -c:a:2 pcm_f32le -c:a:3 pcm_s24le -ac 2".into()),
        ("pcm.mp4", "-map 1 -map 1 -c:a:0 pcm_s16le -c:a:1 pcm_f32be".into()),
        ("aac.mov", format!("-map 0 -map 1 {x264} -c:a aac -metadata:s:a:0 language=swe")),
        ("form.mp4", format!("-map 0 {x264} -vf setsar=64/45")),
        ("ntsc.mp4", format!("-map 0 -map 1 {x264} -r 30000/1001 -c:a aac -ar 44100")),
        ("vfr.mp4", format!("-map 0 {x264} -vf select=not(mod(n\\,3))+not(mod(n\\,7)) -fps_mode vfr")),
        ("negativ.mp4", format!("-map 0 -map 1 {x264} -c:a aac -movflags negative_cts_offsets")),
        ("sen.mp4", format!("-map 0 -map 1 {x264} -c:a aac -af asetpts=PTS+0.7/TB")),
        ("utanlista.mp4", format!("-map 0 -map 1 {x264} -c:a aac -use_editlist 0")),
        ("timmar.m4a", "-map 1 -c:a aac -ar 96000 -ac 6".into()),
        ("bitar.mp4", format!("-map 0 -map 1 {x264} -c:a aac -movflags frag_keyframe+empty_moov")),
        ("bas.mp4", format!("-map 0 -map 1 -map 2 {x264} -c:a aac -c:s mov_text -movflags frag_keyframe+empty_moov+default_base_moof")),
        ("skilda.mp4", format!("-map 0 -map 1 {x264} -c:a mp2 -movflags frag_keyframe+empty_moov+separate_moof -frag_duration 400000")),
        ("blandad.mp4", format!("-map 0 -map 1 {x264} -c:a aac -movflags frag_keyframe")),
        ("dash.mp4", format!("-map 0 -map 1 {x264} -c:a aac -movflags dash+frag_keyframe+empty_moov+global_sidx")),
        ("cmaf.mp4", format!("-map 0 {x264} -movflags cmaf+frag_keyframe+empty_moov+negative_cts_offsets")),
        ("korta.mp4", format!("-map 0 -map 1 {x264} -c:a aac -movflags empty_moov -frag_duration 90000")),
        ("pcmbitar.mov", "-map 1 -c:a pcm_s16le -movflags empty_moov+frag_keyframe -frag_duration 500000".into()),
    ];
    std::thread::scope(|scope| {
        for part in variants.chunks(5) {
            scope.spawn(move || {
                for (name, args) in part {
                    let file = film(name, args);
                    let shift = if *name == "cmaf.mp4" { 0.04 } else { 0.0 };
                    compare(name, &file.0, true, shift);
                }
            });
        }
    });
}

/// Cut without transcoding: the beginning of the file is to be decoded but not shown.
#[test]
fn klippta_filer() {
    let film = film("oklippt.mp4", "-map 0 -map 1 -c:v libx264 -preset veryfast -g 30 -bf 2 -c:a aac");
    for (name, args) in [
        ("klippt.mp4", "-ss 1.72 -i FILM -c copy"),
        ("klippt.mov", "-ss 3.12 -i FILM -t 1.33 -c copy"),
        ("klippt-ljud.m4a", "-ss 2.5 -i FILM -map 0:a -c copy"),
        ("klippt-bitar.mp4", "-ss 1.72 -i FILM -c copy -movflags frag_keyframe+empty_moov"),
    ] {
        let file = Temp::new(name);
        let args = args.replace("FILM", &film.0);
        let args: Vec<_> = args.split_whitespace().collect();
        ffmpeg(&[&args[..], &["-y", &file.0, "-t", "0.1", "-f", "null"]].concat(), &[]);
        let (_, packets) = compare(name, &file.0, false, 0.0);
        println!("{name}: {} paket avkodas bara", packets.iter().filter(|p| hidden(p)).count());
    }
}
