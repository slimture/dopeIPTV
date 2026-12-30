//! Compares our Matroska reader with ffprobe, which is only used as the reference.
use dopeplayer::demux::annexb::AnnexB;
use dopeplayer::demux::{Codec, Demuxer, Packet, mkv::MkvDemuxer};

mod common;
use common::{Temp, ffmpeg, ffprobe, hash};

const VIDEO: &str = "testsrc2=s=320x240:r=25:d=6";
const SOUND: &str = "sine=440:r=48000:d=6";
const TEXT: &str = "1\n00:00:00,500 --> 00:00:01,500\nHej å ä ö\n\n2\n00:00:02,000 --> 00:00:05,250\nTvå\nrader\n";

/// Makes a real file, so that index and lengths are written as in an ordinary film.
fn film(name: &str, args: &[&str]) -> Temp {
    let text = Temp::with(&format!("{name}.srt"), TEXT.as_bytes());
    let file = Temp::new(name);
    let inputs = ["-f", "lavfi", "-i", VIDEO, "-f", "lavfi", "-i", SOUND, "-i", &text.0];
    ffmpeg(&[&inputs[..], args, &["-y", &file.0, "-map", "0:v", "-f", "null"]].concat(), &[]);
    file
}

fn read(data: &[u8], chunk: usize) -> (MkvDemuxer, Vec<Packet>) {
    let mut demuxer = MkvDemuxer::new();
    let mut packets = Vec::new();
    for part in data.chunks(chunk) {
        demuxer.push(part);
        packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
    (demuxer, packets)
}

/// All packets in the same order, with the same time, length, marking and content.
fn compare(name: &str, path: &str) -> (MkvDemuxer, Vec<Packet>) {
    let (demuxer, ours) = read(&std::fs::read(path).unwrap(), 5000);
    assert_eq!((demuxer.losses, demuxer.skipped), (0, 0), "{name}");
    compare_streams(name, path, &demuxer);
    let theirs = ffprobe(&["-show_packets"], path);
    assert_eq!(ours.len(), theirs.len(), "{name}");
    assert!(!ours.is_empty(), "{name}");
    let mut worst = 0f64;
    for (n, (a, b)) in ours.iter().zip(&theirs).enumerate() {
        let track = demuxer.tracks().iter().position(|t| t.id == a.track).unwrap();
        assert_eq!(track.to_string(), b["stream_index"], "{name} {n}");
        assert_eq!((a.data.len().to_string(), hash(&a.data)), (b["size"].clone(), b["data_hash"].clone()), "{name} {n}");
        assert_eq!(a.keyframe, b["flags"].starts_with('K'), "{name} {n}");
        assert!(!a.discontinuity);
        // ffprobe writes time before zero, we write how much is to be removed.
        let trimmed = a.trim_start as f64 / 1e9;
        let theirs: f64 = b["pts_time"].parse().unwrap();
        if theirs >= 0.0 || a.trim_start > 0 {
            let off = (a.pts.unwrap() as f64 / 90_000.0 - trimmed - theirs).abs();
            worst = worst.max(off);
        }
        let skip = |key: &str| b.get(key).map_or(0, |v| v.parse::<u64>().unwrap());
        let rate = demuxer.tracks()[track].audio.map_or(0, |a| u64::from(a.rate));
        let samples = |ns: u64| (ns * rate + 500_000_000) / 1_000_000_000;
        assert_eq!(samples(a.trim_start), skip("side_datum/skip_samples:skip_samples"), "{name} {n}");
        assert_eq!(samples(a.trim_end), skip("side_datum/skip_samples:discard_padding"), "{name} {n}");
    }
    // ffprobe rounds to milliseconds when the track has a delay.
    let delayed = ours.iter().any(|p| p.trim_start > 0);
    assert!(worst < if delayed { 0.000_51 } else { 0.000_001 }, "{name}: {worst}");
    println!("{name}: {} paket, störst skillnad i tid {:.1} µs", ours.len(), worst * 1e6);
    (demuxer, ours)
}

fn compare_streams(name: &str, path: &str, demuxer: &MkvDemuxer) {
    let theirs = ffprobe(&["-show_streams"], path);
    assert_eq!(theirs.len(), demuxer.tracks().len(), "{name}");
    for (a, b) in demuxer.tracks().iter().zip(&theirs) {
        let codec = match b["codec_name"].as_str() {
            "h264" => Codec::H264,
            "hevc" => Codec::Hevc,
            "mpeg2video" => Codec::Mpeg2Video,
            "mpeg4" => Codec::Mpeg4,
            "vp8" => Codec::Vp8,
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
            "pcm_s16le" => Codec::Pcm { big_endian: false, float: false },
            "pcm_s24be" => Codec::Pcm { big_endian: true, float: false },
            "pcm_f32le" => Codec::Pcm { big_endian: false, float: true },
            "subrip" => Codec::Text,
            "ass" => Codec::Ass,
            "webvtt" => Codec::WebVtt,
            "dvb_subtitle" => Codec::DvbSubtitle,
            other => panic!("{other}"),
        };
        assert_eq!(a.codec, codec, "{name}");
        assert_eq!(a.language, b.get("tag:language").cloned(), "{name}");
        assert_eq!(a.name.as_ref(), b.get("tag:title"), "{name}");
        assert_eq!(a.default, b["disposition:default"] == "1", "{name}");
        assert_eq!(a.forced, b["disposition:forced"] == "1", "{name}");
        // For MPEG-2 FFmpeg takes it from the picture, and in FLAC it removes the header.
        if let Some(theirs) = b.get("extradata_hash")
            && !matches!(a.codec, Codec::Flac | Codec::Mpeg2Video)
        {
            assert_eq!(&hash(&a.private), theirs, "{name}");
        }
        if let Some(v) = a.video {
            assert_eq!((v.width.to_string(), v.height.to_string()), (b["width"].clone(), b["height"].clone()), "{name}");
            let (w, h) = b["display_aspect_ratio"].split_once(':').unwrap();
            assert_eq!(v.display.0 * h.parse::<u32>().unwrap(), v.display.1 * w.parse::<u32>().unwrap(), "{name}");
        }
        if let Some(s) = a.audio {
            assert_eq!((s.rate.to_string(), s.channels.to_string()), (b["sample_rate"].clone(), b["channels"].clone()), "{name}");
        }
    }
    let format = &ffprobe(&["-show_format"], path)[0];
    if let Some(duration) = demuxer.duration {
        assert!((duration as f64 / 90_000.0 - format["duration"].parse::<f64>().unwrap()).abs() < 0.000_02, "{name}");
    }
}

#[test]
fn samma_paket_som_ffprobe() {
    let variants: &[(&str, &str)] = &[
        ("h264.mkv", "-map 0 -map 1 -map 1 -map 2 -c:v libx264 -preset veryfast -g 25 -c:a:0 aac -c:a:1 libopus -c:s srt \
          -metadata:s:a:0 language=swe -metadata:s:a:1 language=eng -metadata:s:a:1 title=Kommentar \
          -disposition:a:0 default -disposition:s:0 forced"),
        ("hevc.mkv", "-map 0 -map 1 -map 1 -c:v libx265 -preset ultrafast -x265-params log-level=none -g 50 -c:a:0 ac3 -c:a:1 eac3 -aspect 16:9"),
        ("mpeg2.mkv", "-map 0 -map 1 -c:v mpeg2video -bf 2 -c:a mp2 -cluster_time_limit 500"),
        ("mpeg4.mkv", "-map 0 -map 1 -map 2 -c:v mpeg4 -bf 2 -c:a libmp3lame -c:s ass"),
        ("vp9.webm", "-map 0 -map 1 -map 2 -c:v libvpx-vp9 -deadline realtime -cpu-used 8 -c:a libvorbis -c:s webvtt"),
        ("vp8.webm", "-map 0 -map 1 -c:v libvpx -deadline realtime -c:a libopus"),
        ("av1.mkv", "-map 0 -map 1 -c:v libaom-av1 -usage realtime -cpu-used 8 -c:a flac"),
        ("pcm.mkv", "-map 1 -map 1 -map 1 -c:a:0 pcm_s16le -c:a:1 pcm_s24be -c:a:2 pcm_f32le"),
        ("dts.mkv", "-map 1 -map 1 -strict -2 -ac 2 -c:a:0 dca -c:a:1 truehd"),
        ("live.mkv", "-map 0 -map 1 -c:v libx264 -preset veryfast -g 25 -c:a aac -live 1"),
        ("korta.mkv", "-map 0 -map 1 -c:v libx264 -preset veryfast -c:a ac3 -cluster_size_limit 3000 -write_crc32 0"),
        ("register.mkv", "-map 0 -map 1 -c:v libx264 -preset veryfast -c:a aac -reserve_index_space 5000"),
        ("framst.mkv", "-map 0 -map 1 -c:v libx264 -preset veryfast -c:a aac -cues_to_front 1"),
    ];
    std::thread::scope(|scope| {
        for &(name, args) in variants {
            scope.spawn(move || {
                let args: Vec<_> = args.split_whitespace().collect();
                let file = film(name, &args);
                compare(name, &file.0);
            });
        }
    });
}

/// Like a live stream: neither the segment nor the clusters say how long they are.
#[test]
fn okanda_langder() {
    let mut data = ffmpeg(
        &["-f", "lavfi", "-i", VIDEO, "-f", "lavfi", "-i", SOUND, "-c:v", "libx264", "-preset", "veryfast", "-c:a", "ac3",
          "-live", "1", "-f", "matroska"], &[]);
    assert!(data.windows(12).any(|w| w == [0x18, 0x53, 0x80, 0x67, 1, 255, 255, 255, 255, 255, 255, 255]));
    // FFmpeg writes the length of the cluster anyway. All ones means unknown.
    let clusters: Vec<usize> =
        data.windows(4).enumerate().filter(|(_, w)| *w == [0x1f, 0x43, 0xb6, 0x75]).map(|(n, _)| n + 4).collect();
    assert!(clusters.len() > 1);
    for at in clusters {
        let length = data[at].leading_zeros() as usize + 1;
        data[at] = (0x1ff >> length) as u8;
        data[at + 1..at + length].fill(0xff);
    }
    let ts = Temp::with("okand.mkv", &data);
    let (_, packets) = compare("okand", &ts.0);
    // A broadcast that restarts midway: everything comes once more.
    let twice = [&data[..], &data[..]].concat();
    let (demuxer, both) = read(&twice, 1000);
    assert_eq!(both.len(), packets.len() * 2);
    assert_eq!(demuxer.tracks().len(), 2);
    assert!(both[packets.len()..] == packets[..]);
}

#[test]
fn storleken_pa_bitarna_spelar_ingen_roll() {
    let file = film("bitar.mkv", &["-map", "0", "-map", "1", "-map", "2", "-c:v", "mpeg2video", "-c:a", "aac", "-c:s", "srt"]);
    let data = file.read();
    let whole = read(&data, data.len()).1;
    for chunk in [1, 2, 7, 188, 4096, 65_536] {
        assert!(read(&data, chunk).1 == whole, "{chunk}");
    }
}

#[test]
fn kapitel_och_sprak() {
    let meta = Temp::with("kapitel.txt", ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1500\ntitle=Början\n\
        [CHAPTER]\nTIMEBASE=1/1000\nSTART=1500\nEND=6000\ntitle=Slutet å\n".as_bytes());
    let file = Temp::new("kapitel.mkv");
    ffmpeg(&["-f", "lavfi", "-i", SOUND, "-i", &meta.0, "-map_chapters", "1", "-c:a", "ac3", "-y", &file.0,
             "-t", "0.1", "-f", "null"], &[]);
    let (demuxer, _) = compare("kapitel", &file.0);
    let theirs = ffprobe(&["-show_chapters"], &file.0);
    assert_eq!(demuxer.chapters.len(), 2);
    for (a, b) in demuxer.chapters.iter().zip(theirs) {
        assert_eq!(a.title.as_ref(), Some(&b["tag:title"]));
        assert!((a.start as f64 / 90_000.0 - b["start_time"].parse::<f64>().unwrap()).abs() < 1e-5);
        assert!((a.end.unwrap() as f64 / 90_000.0 - b["end_time"].parse::<f64>().unwrap()).abs() < 1e-5);
    }
}

struct Jumped {
    packets: Vec<Packet>,
    jumps: usize,
    read: usize,
}

/// Does what a player does: reads where the reader wants, to the end of the file.
fn jump(demuxer: &mut MkvDemuxer, data: &[u8], time: u64, length: Option<u64>) -> Jumped {
    let mut result = Jumped { packets: Vec::new(), jumps: 0, read: 0 };
    demuxer.seek(time, length);
    let mut at = 0;
    loop {
        if let Some(offset) = demuxer.jump() {
            at = offset as usize;
            result.jumps += 1;
            assert!(result.jumps < 100, "hoppar utan slut");
        }
        let part = data.get(at..data.len().min(at + 4096)).unwrap_or(&[]);
        if part.is_empty() {
            demuxer.finish();
        } else {
            demuxer.push(part);
        }
        at += part.len();
        while let Some(packet) = demuxer.next_packet() {
            if result.packets.is_empty() {
                result.read += at;
            }
            result.packets.push(packet);
        }
        if part.is_empty() {
            match demuxer.jump() {
                Some(offset) => {
                    at = offset as usize;
                    result.jumps += 1;
                    demuxer.push(&[]);
                }
                None => return result,
            }
        }
    }
}

/// Seeks here and there and compares with ffprobe's key frames.
fn check_seeking(name: &str, path: &str, data: &[u8], length: Option<u64>) {
    let (whole, all) = read(data, 65_536);
    let video = whole.tracks()[0].id;
    let keys: Vec<(u64, String)> = ffprobe(&["-show_packets", "-select_streams", "v"], path)
        .iter()
        .filter(|p| p["flags"].starts_with('K'))
        .map(|p| ((p["pts_time"].parse::<f64>().unwrap() * 90_000.0).round() as u64, p["data_hash"].clone()))
        .collect();
    assert!(keys.len() > 3);
    let mut times: Vec<u64> = keys.iter().flat_map(|k| [k.0.saturating_sub(1), k.0, k.0 + 1]).collect();
    times.extend((0..20).map(|n| n * 90_000 * 7 / 20));
    // In an order that makes it seek both forward and backward.
    times.sort_by_key(|t| t * 7919 % 1009);
    let mut demuxer = MkvDemuxer::new();
    let mut most = 0;
    for time in times {
        let jumped = jump(&mut demuxer, data, time, length);
        most = most.max(jumped.jumps);
        let want = keys.iter().rev().find(|k| k.0 <= time).unwrap_or(&keys[0]);
        let first = jumped.packets.iter().find(|p| p.track == video).unwrap();
        assert_eq!((first.pts, hash(&first.data)), (Some(want.0), want.1.clone()), "{name} {time}");
        assert!(first.keyframe && first.discontinuity);
        // The rest of each track is exactly as when the file is read straight through.
        for track in whole.tracks() {
            let ours: Vec<_> = jumped.packets.iter().filter(|p| p.track == track.id).collect();
            let straight: Vec<_> = all.iter().filter(|p| p.track == track.id).collect();
            let tail = &straight[straight.len() - ours.len()..];
            assert!(ours.iter().zip(tail).all(|(a, b)| a.pts == b.pts && a.data == b.data), "{name} {time}");
            if track.audio.is_some() && time < 5 * 90_000 {
                assert!(ours[0].pts.unwrap() <= time.max(ours[0].duration.unwrap()), "{name} {time}: ljudet börjar för sent");
            }
        }
    }
    println!("{name}: {} nyckelbilder, som mest {most} hopp", keys.len());
}

#[test]
fn hoppar_till_ratt_nyckelbild() {
    let args = |extra: &str| {
        format!("-map 0 -map 1 -map 2 -c:v libx264 -preset veryfast -bf 2 -g 20 -keyint_min 5 -b:v 8M -c:a aac -c:s srt {extra}")
    };
    std::thread::scope(|scope| {
        for (name, extra) in [
            ("sist", ""),
            ("forst", "-cues_to_front 1"),
            ("reserverat", "-reserve_index_space 5000"),
            // Several key frames in the same cluster.
            ("langa", "-g 8 -cluster_time_limit 4000"),
            ("direkt", "-live 1"),
        ] {
            let args = args(extra);
            scope.spawn(move || {
                let file = film(&format!("hopp-{name}.mkv"), &args.split_whitespace().collect::<Vec<_>>());
                let data = file.read();
                check_seeking(name, &file.0, &data, Some(data.len() as u64));
                if name == "direkt" {
                    check_seeking("direkt utan längd", &file.0, &data, None);
                }
                if name != "sist" {
                    return;
                }
                // The index points wrong, is missing or is cut off.
                let cues = data.windows(4).rposition(|w| w == [0x1c, 0x53, 0xbb, 0x6b]).unwrap();
                let mut broken = data.clone();
                broken[cues + 30] ^= 1;
                check_seeking("fel summa", &file.0, &broken, Some(broken.len() as u64));
                broken[cues..cues + 4].fill(0);
                check_seeking("inget register", &file.0, &broken, Some(broken.len() as u64));
                check_seeking("avklippt", &file.0, &data[..cues], Some(cues as u64));
                check_seeking("okänd längd", &file.0, &data[..cues], None);
            });
        }
    });
}

/// Right sum but wrong place: the reader must notice it on arrival.
#[test]
fn register_som_pekar_fel() {
    let file = film("pekar.mkv", &["-map", "0", "-c:v", "mpeg2video", "-g", "20", "-write_crc32", "0"]);
    let mut data = file.read();
    let cues = data.windows(4).rposition(|w| w == [0x1c, 0x53, 0xbb, 0x6b]).unwrap();
    let mut changed = 0;
    for at in cues..data.len() - 4 {
        // CueClusterPosition with two to four bytes: move it slightly.
        if data[at] == 0xf1 && matches!(data[at + 1], 0x82..=0x84) {
            let last = at + 1 + usize::from(data[at + 1] & 0x0f);
            data[last] ^= 0x15;
            changed += 1;
        }
    }
    assert!(changed > 3);
    check_seeking("pekar fel", &file.0, &data, Some(data.len() as u64));
}

/// We repack to start codes, FFmpeg decodes: the pictures must be the same.
#[test]
fn startkoder_ger_samma_bild() {
    for (name, codec, format, args) in [
        ("b264.mkv", Codec::H264, "h264", "-c:v libx264 -preset veryfast -g 25"),
        ("b264aud.mkv", Codec::H264, "h264", "-c:v libx264 -preset veryfast -g 25 -x264-params aud=1:slices=4"),
        ("b265.mkv", Codec::Hevc, "hevc", "-c:v libx265 -preset ultrafast -x265-params log-level=none:keyint=25:aud=1"),
    ] {
        let file = film(name, &[&["-map", "0"], &args.split_whitespace().collect::<Vec<_>>()[..]].concat());
        let (demuxer, packets) = read(&file.read(), 10_000);
        let start = |from: usize| {
            let mut convert = AnnexB::new(codec, &demuxer.tracks()[0].private).unwrap();
            packets[from..].iter().flat_map(|p| convert.convert(&p.data, p.keyframe)).collect::<Vec<u8>>()
        };
        let decode = ["-f", "rawvideo", "-pix_fmt", "yuv420p"];
        let theirs = ffmpeg(&[&["-i", &file.0, "-fps_mode", "passthrough"][..], &decode].concat(), &[]);
        let ours = ffmpeg(&[&["-f", format, "-i", "pipe:0", "-fps_mode", "passthrough"][..], &decode].concat(), &start(0));
        assert_eq!(ours.len(), 150 * 320 * 240 * 3 / 2, "{name}");
        assert!(ours == theirs, "{name}");
        // It also works from a later key frame, because the parameters come along.
        let key = packets.iter().enumerate().filter(|(_, p)| p.keyframe).nth(3).unwrap().0;
        let late = ffmpeg(&[&["-f", format, "-i", "pipe:0", "-fps_mode", "passthrough"][..], &decode].concat(), &start(key));
        assert!(late.len() > 320 * 240 * 3 / 2 * 40 && theirs.ends_with(&late), "{name}");
        // The parts are the same as when FFmpeg does the same thing.
        let filter = format!("{format}_mp4toannexb");
        let bsf = ffmpeg(&["-i", &file.0, "-c", "copy", "-bsf:v", &filter, "-f", format], &[]);
        assert_eq!(slices(&start(0), codec), slices(&bsf, codec), "{name}");
    }
}

/// The checksum of each part that is picture, not parameters.
fn slices(data: &[u8], codec: Codec) -> Vec<String> {
    let starts: Vec<usize> = data.windows(3).enumerate().filter(|(_, w)| *w == [0, 0, 1]).map(|(n, _)| n + 3).collect();
    let ends = starts.iter().skip(1).map(|s| s - 3).chain([data.len()]);
    let mut slices = Vec::new();
    for (&start, end) in starts.iter().zip(ends) {
        let mut unit = &data[start..end];
        while let [rest @ .., 0] = unit {
            unit = rest;
        }
        let picture = if codec == Codec::Hevc { unit[0] >> 1 & 0x3f < 32 } else { matches!(unit[0] & 0x1f, 1..=5) };
        if picture {
            slices.push(hash(unit));
        }
    }
    assert!(slices.len() >= 150);
    slices
}

#[test]
fn parametrar_som_byts_foljer_med() {
    // avcC with one SPS (number 0) and one PPS (number 0), lengths of two bytes.
    let (sps, pps, new_pps) = ([0x67, 100, 0, 30, 0x80, 1], [0x68, 0x80, 1], [0x68, 0x80, 2]);
    let private = [&[1, 100, 0, 30, 0xfd, 0xe1, 0, 6][..], &sps, &[1, 0, 3], &pps].concat();
    let mut convert = AnnexB::new(Codec::H264, &private).unwrap();
    let start = [0, 0, 0, 1];
    let key = [&[0, 3, 0x65, 1, 2][..]].concat();
    let out = |sets: &[&[u8]]| sets.iter().flat_map(|s| [&start, *s].concat()).collect::<Vec<u8>>();
    assert_eq!(convert.convert(&key, true), out(&[&sps, &pps, &[0x65, 1, 2]]));
    assert_eq!(convert.convert(&[0, 2, 0x41, 9], false), out(&[&[0x41, 9]]));
    // The delimiter stays first.
    assert_eq!(convert.convert(&[0, 2, 9, 16, 0, 2, 0x65, 7], true), out(&[&[9, 16], &sps, &pps, &[0x65, 7]]));
    // A new PPS with the same number also applies to the next key frame.
    convert.convert(&[&[0, 3][..], &new_pps, &[0, 2, 0x41, 9]].concat(), false);
    assert_eq!(convert.convert(&key, true), out(&[&sps, &new_pps, &[0x65, 1, 2]]));
    // Broken length: the whole one before it is included.
    assert_eq!(convert.convert(&[0, 2, 0x41, 9, 0, 200, 1], false), out(&[&[0x41, 9]]));
    assert!(AnnexB::new(Codec::H264, &private[..9]).is_none());
    assert!(AnnexB::new(Codec::Aac, &private).is_none());
}

/// Byte by byte, in all positions: no crash.
#[test]
fn trasiga_parametrar_kraschar_inte() {
    let file = film("param.mkv", &["-map", "0", "-t", "0.2", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none"]);
    let (demuxer, packets) = read(&file.read(), 10_000);
    let private = &demuxer.tracks()[0].private;
    for at in 0..private.len() {
        AnnexB::new(Codec::Hevc, &private[..at]);
        for value in [0, 1, 0x7f, 0xff] {
            let mut broken = private.clone();
            broken[at] = value;
            if let Some(mut convert) = AnnexB::new(Codec::Hevc, &broken) {
                convert.convert(&packets[1].data, true);
            }
            if let Some(mut convert) = AnnexB::new(Codec::H264, &broken) {
                convert.convert(&packets[1].data, true);
            }
        }
    }
}
