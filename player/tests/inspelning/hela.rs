//! Whole films, in all formats that TS can carry, and those it cannot.
use super::cc::{Coder, descriptor, with_captions};
use super::common::{Temp, ffmpeg};
use super::writer::{Flags, Ts, clut, composition, dvb_pes, header, row, teletext_pes};
use super::{FILM, Keys, Line, about, alike, all, film, lines, record, same, wait, whole};
use dopeplayer::demux::{Codec, Demuxer, PageKind, captions::Carrier, ts::TsDemuxer};
use dopeplayer::record::Phase;

const HEVC: [&str; 6] = ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "keyint=25:log-level=error"];

#[test]
fn ts_kommer_tillbaka_paket_for_paket() {
    let hevc = [&HEVC[..], &["-c:a", "eac3"]].concat();
    std::thread::scope(|scope| {
        for (name, extra) in [
            ("h264, aac och ac3", FILM),
            ("mpeg2 och mp2", &["-c:v", "mpeg2video", "-g", "12", "-bf", "2", "-c:a", "mp2"]),
            ("hevc och eac3", &hevc),
            ("bara ljud", &["-map", "1", "-c:a", "aac"]),
            ("öppna grupper", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "3", "-x264-params", "open-gop=1:b-pyramid=2", "-c:a", "mp2"]),
            ("opus", &["-c:v", "libx264", "-preset", "veryfast", "-c:a", "libopus"]),
        ] {
            scope.spawn(move || {
                let data = film(6, extra);
                let (from, to) = (Temp::with(&format!("fran-{name}.ts"), &data), Temp::new(&format!("till-{name}.ts")));
                let status = all(name, whole(&data), Keys::default(), &to.0);
                same(name, &lines(&from.0), &lines(&to.0));
                assert!((status.seconds - 6.0).abs() < 0.2, "{name}: {status:?}");
                assert_eq!((status.joined, status.skipped, status.dropped, status.reconnects), (0, 0, 0, 0), "{name}");
                println!("{name}: {} bytes blev {}", data.len(), status.bytes);
            });
        }
    });
}

/// The closed captions are in the picture, but what they are called is in the table.
#[test]
fn den_dolda_textningen_foljer_med() {
    let mut coder = Coder::default();
    coder.pop(30, 1, &[(15, 0, "HELLO")]);
    let about = descriptor(&[("eng", false, 1), ("spa", false, 3), ("fra", true, 6)]);
    let plain = film(3, &["-c:v", "mpeg2video", "-g", "12", "-bf", "2", "-c:a", "mp2"]);
    let data = with_captions(&plain, &about, &coder);
    let to = Temp::new("dold.ts");
    all("dold", whole(&data), Keys::default(), &to.0);
    let read = |data: &[u8]| {
        let mut demuxer = TsDemuxer::new();
        demuxer.push(data);
        demuxer.finish();
        let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).collect();
        let picture = demuxer.tracks().iter().find(|t| t.codec.is_video()).unwrap().clone();
        let of = packets.iter().filter(|p| p.track == picture.id);
        (picture.pages.clone(), of.map(|p| Carrier::Mpeg2.read(&p.data)).collect::<Vec<_>>())
    };
    let (right, got) = (read(&data), read(&to.read()));
    let pages: Vec<_> = got.0.iter().map(|p| (p.language.as_deref().unwrap(), p.kind)).collect();
    let kind = |digital, number| PageKind::Caption { digital, number };
    assert_eq!(pages, [("eng", kind(false, 1)), ("spa", kind(false, 3)), ("fra", kind(true, 6))]);
    assert!(got.1.concat().len() > 60 * 6 && right == got);
}

/// ffmpeg does the same thing from MP4 and MKV, and is the reference for how it is to be laid out in TS.
#[test]
fn mp4_och_mkv_blir_som_nar_ffmpeg_gor_det() {
    let hevc = [&HEVC[..], &["-c:a", "aac"]].concat();
    std::thread::scope(|scope| {
        for (n, (name, extra, format)) in [("mp4", FILM, "mp4"), ("mkv", FILM, "matroska"), ("hevc i mp4", &hevc, "mp4"), ("hevc i mkv", &hevc, "matroska")].into_iter().enumerate() {
            scope.spawn(move || {
                let data = film(6, &[extra, &["-f", format]].concat());
                let from = Temp::with(&format!("fran-{n}.{format}"), &data);
                let theirs = Temp::with(&format!("facit-{n}.ts"), &ffmpeg(&["-i", &from.0, "-map", "0", "-c", "copy", "-f", "mpegts"], &[]));
                let to = Temp::new(&format!("till-{n}.ts"));
                let status = all(name, whole(&data), Keys::default(), &to.0);
                assert!((status.seconds - 6.0).abs() < 0.2 && status.joined == 0, "{name}: {status:?}");
                alike(name, &theirs.0, &to.0);
            });
        }
    });
}

/// Teletext and DVB subtitles, with pages and languages in the table.
#[test]
fn texterna_foljer_med() {
    let page = [&[0x56, 10][..], b"swe", &[2 << 3, 0x99], b"fin", &[5 << 3 | 1, 0x50]].concat();
    let dvb = [&[0x59, 8][..], b"nor", &[0x10, 0, 2, 0, 3]].concat();
    let picture = film(6, &["-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "0"]);
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&picture);
    demuxer.finish();
    let mut ts = Ts::new(&[(0x101, 0x1b, vec![]), (0x102, 6, page), (0x103, 6, dvb)]);
    let mut n = 0u8;
    while let Some(packet) = demuxer.next_packet() {
        let pts = packet.pts.unwrap();
        ts.pes(0x101, pts, &packet.data);
        if n % 10 == 0 {
            let flags = Flags { erase: true, subtitle: true, ..Flags::default() };
            ts.pes(0x102, pts, &teletext_pes(&[header(0, 0x99, flags, b""), row(0, 20, &[b'a' + n / 10; 9])]));
            ts.pes(0x103, pts + 5, &dvb_pes(&[composition(2, 5, 2, &[]), clut(2, 0, 4, true, &[(n, [1, 2, 3, 4])])]));
        }
        n += 1;
    }
    let (from, to) = (Temp::with("fran-text.ts", &ts.data), Temp::new("till-text.ts"));
    all("text", whole(&ts.data), Keys::default(), &to.0);
    let (right, ours) = (lines(&from.0), lines(&to.0));
    assert_eq!(about(&ours), [("h264", None), ("dvb_teletext", Some("swe,fin")), ("dvb_subtitle", Some("nor"))]);
    let hashes = |lines: &[Line], at: usize| lines[at].pieces.iter().map(|p| p.hash.clone()).collect::<Vec<_>>();
    // ffprobe replaces the times of the text with the clock in the stream, so we read them ourselves.
    let times = |data: &[u8]| {
        let mut demuxer = TsDemuxer::new();
        demuxer.push(data);
        demuxer.finish();
        let all: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).map(|p| (p.track, p.pts.unwrap())).collect();
        let (picture, first) = all[0];
        let mut all: Vec<_> = all.into_iter().map(|(track, t)| (track - picture, t as i64 - first as i64)).collect();
        all.sort_unstable();
        all
    };
    assert_eq!(times(&to.read()), times(&ts.data));
    for at in 0..3 {
        assert!(!hashes(&right, at).is_empty());
        assert_eq!(hashes(&ours, at), hashes(&right, at), "spår {at}");
    }
    let mut back = TsDemuxer::new();
    back.push(&to.read());
    let text = back.tracks().iter().find(|t| t.codec == Codec::Teletext).unwrap();
    let kinds: Vec<_> = text.pages.iter().map(|p| (p.language.clone().unwrap(), p.hearing_impaired, p.kind)).collect();
    assert!(matches!(&kinds[..], [(a, false, PageKind::Teletext { page: 0x99, subtitle: true, .. }), (b, true, PageKind::Teletext { magazine: 1, page: 0x50, .. })] if a == "swe" && b == "fin"), "{kinds:?}");
}

#[test]
fn det_som_inte_gar_sags() {
    let to = Temp::new("till-vp9.ts");
    let vp9 = film(1, &["-map", "0", "-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-f", "matroska"]);
    let recording = record::start(whole(&vp9), &to.0, Keys::default(), &[]).unwrap();
    wait("vp9", &recording, |_| false);
    let status = recording.finish();
    assert_eq!((status.phase, status.error.as_deref()), (Phase::Failed, Some("Vp9 can't be saved in TS")));
    // A sound that does not work does not prevent the rest.
    let to = Temp::new("till-flac.ts");
    let flac = film(2, &["-map", "0", "-map", "1", "-map", "1", "-c:v", "libx264", "-c:a:0", "aac", "-c:a:1", "flac", "-f", "matroska"]);
    let status = all("flac", whole(&flac), Keys::default(), &to.0);
    assert_eq!(status.omitted, ["Flac can't be saved in TS"]);
    assert_eq!(lines(&to.0).len(), 2);
    // Garbage is an error.
    let to = Temp::new("till-skrap.ts");
    let recording = record::start(whole(&[7; 300_000]), &to.0, Keys::default(), &[]).unwrap();
    wait("skräp", &recording, |_| false);
    let status = recording.finish();
    println!("skräp: {status:?}");
    assert_eq!(status.phase, Phase::Failed);
}
