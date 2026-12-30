//! MPEG program stream: as .mpg, .vob and VCD, with MPEG-1 and MPEG-2.
use super::common::{ffmpeg, ffprobe};
use super::tid;
use super::{Drive, SECOND, film, random};
use dopeplayer::demux::{Codec, Demuxer, Packet, ps::PsDemuxer};
use dopeplayer::video::{Decoder, Kind, Picture};
use std::sync::Arc;
use std::time::Duration;

const BOTH: &str = "-map 0 -map 1";

fn decode(packets: &[Packet], codec: Codec, private: &[u8]) -> Vec<Arc<Picture>> {
    let mut decoder = Decoder::new(codec, private).unwrap();
    let mut out = Vec::new();
    for packet in packets {
        decoder.push(packet);
        out.extend(std::iter::from_fn(|| decoder.next_picture(false)));
    }
    decoder.finish();
    out.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    out
}

/// Straight ahead, as from a pipe.
fn straight(data: &[u8], chunk: usize) -> (PsDemuxer, Vec<Packet>) {
    let mut demuxer = PsDemuxer::new();
    let mut out = Vec::new();
    for part in data.chunks(chunk) {
        demuxer.push(part);
        out.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    out.extend(std::iter::from_fn(|| demuxer.next_packet()));
    (demuxer, out)
}

fn of(packets: &[Packet], track: u32) -> Vec<Packet> {
    packets.iter().filter(|p| p.track == track).cloned().collect()
}

#[test]
fn samma_innehall_som_ffmpeg() {
    use Codec::{Ac3, Dts, MpegAudio, Mpeg2Video, Pcm};
    let pcm = Pcm { big_endian: true, float: false };
    for (name, args, codec, copy) in [
        ("vcd.mpg", "-c:v mpeg1video -c:a mp2 -f mpeg", MpegAudio, "-c copy -f mp2"),
        ("mpeg2.mpg", "-c:v mpeg2video -bf 2 -c:a mp2 -f vob", MpegAudio, "-c copy -f mp2"),
        ("ac3.vob", "-c:v mpeg2video -bf 2 -b:v 5M -c:a ac3 -f vob", Ac3, "-c copy -f ac3"),
        ("dts.vob", "-c:v mpeg2video -bf 2 -c:a dca -strict -2 -f vob", Dts, "-c copy -f dts"),
        ("lpcm16.vob", "-c:v mpeg2video -c:a pcm_dvd -sample_fmt s16 -ac 2 -f vob", pcm, "-c:a pcm_s16be -f s16be"),
        ("lpcm24.vob", "-c:v mpeg2video -c:a pcm_dvd -sample_fmt s32 -ac 2 -f vob", pcm, "-c:a pcm_s24be -f s24be"),
        ("lpcm51.vob", "-c:v mpeg2video -b:v 1M -c:a pcm_dvd -sample_fmt s16 -ac 6 -f vob", pcm, "-c:a pcm_s16be -f s16be"),
    ] {
        let file = film(name, 5, &format!("{BOTH} {args}"));
        let data = file.read();
        let (demuxer, packets) = straight(&data, 4096);
        for chunk in [1, 7, 100_000] {
            assert!(straight(&data, chunk).1 == packets, "{name}: bitar om {chunk}");
        }
        let kinds: Vec<_> = demuxer.tracks().iter().map(|t| t.codec).collect();
        let (video, audio) = (demuxer.tracks().iter().find(|t| t.codec == Mpeg2Video).unwrap(), demuxer.tracks().iter().find(|t| t.codec == codec));
        let audio = audio.unwrap_or_else(|| panic!("{name}: {kinds:?}"));
        let raw = |args: &str| ffmpeg(&[&["-i", &file.0][..], &args.split(' ').collect::<Vec<_>>()].concat(), &[]);
        let joined = |id: u32| of(&packets, id).into_iter().flat_map(|p| p.data).collect::<Vec<u8>>();
        let (picture, sound) = (joined(video.id), joined(audio.id));
        let right = raw(&format!("-map 0:v -c copy -f {}", if name == "vcd.mpg" { "mpeg1video" } else { "mpeg2video" }));
        let apart = picture.iter().zip(&right).position(|(a, b)| a != b);
        assert!(picture == right, "{name}: bilden, {} mot {} bytes, olika vid {apart:?}", picture.len(), right.len());
        let right = raw(&format!("-map 0:a {copy}"));
        assert!(sound == right, "{name}: ljudet, {} mot {} bytes", sound.len(), right.len());
        // Every picture is one packet, and the times are those of the file.
        let theirs = ffprobe(&["-select_streams", "v", "-show_entries", "packet=pts,size"], &file.0);
        let ours = of(&packets, video.id);
        assert_eq!(ours.len(), theirs.len(), "{name}");
        let mut told = 0;
        for (a, b) in ours.iter().zip(&theirs) {
            if let Some(pts) = a.pts {
                told += 1;
                assert_eq!(pts.to_string(), b["pts"], "{name}");
            }
        }
        let pictures = decode(&ours, Mpeg2Video, &[]);
        assert_eq!(pictures.len(), 125, "{name}");
        assert!(pictures.iter().all(|p| !p.damaged), "{name}");
        println!("{name}: {} bilder, {told} med egen tid, {} bytes ljud", ours.len(), sound.len());
    }
}

/// MPEG-1 frame by frame, also with a single slice for the whole picture.
#[test]
fn mpeg1_som_ffmpeg() {
    for (name, args) in [
        ("bara I", "-g 1 -q:v 3"),
        ("I och P", "-g 12 -q:v 4"),
        ("B-bilder", "-g 12 -bf 2 -q:v 4"),
        ("låg kvalitet", "-g 12 -bf 2 -q:v 28"),
        ("hög kvalitet", "-g 12 -bf 2 -q:v 1 -qmin 1"),
        ("en del per bild", "-g 12 -bf 2 -q:v 5 -threads 1 -slices 1"),
    ] {
        let file = film(&format!("mpeg1-{}.mpg", name.replace(' ', "-")), 3, &format!("-map 0 -c:v mpeg1video {args} -f mpeg"));
        let data = file.read();
        let (demuxer, packets) = straight(&data, 4096);
        let ours = decode(&packets, demuxer.tracks()[0].codec, &[]);
        let raw = ffmpeg(&["-threads", "1", "-idct", "faani", "-i", &file.0, "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "yuv420p"], &[]);
        let frame = 352 * 288 * 3 / 2;
        assert_eq!((ours.len(), raw.len() / frame), (75, 75), "{name}");
        let (mut worst, mut different) = (0, 0u64);
        for (n, (picture, theirs)) in ours.iter().zip(raw.chunks_exact(frame)).enumerate() {
            let mut own = Vec::new();
            picture.write(&mut own).unwrap();
            let most = own.iter().zip(theirs).map(|(a, b)| a.abs_diff(*b)).max().unwrap();
            assert!(most <= 2 && !picture.damaged, "{name}: bild {n} ({:?}) skiljer {most}", picture.kind);
            worst = worst.max(most);
            different += own.iter().zip(theirs).filter(|(a, b)| a != b).count() as u64;
        }
        let kinds = [Kind::I, Kind::P, Kind::B].map(|k| ours.iter().filter(|p| p.kind == k).count());
        println!("{name}: I, P, B: {kinds:?}, störst skillnad {worst}, {:.4} % av punkterna", different as f64 / raw.len() as f64 * 100.0);
    }
}

/// FFmpeg packs small pictures any way it likes, also with the header in one packet and the picture in
/// the next. Then a picture sometimes got the time of the next one, and those that came after it were
/// thrown away.
#[test]
fn varje_egen_tid_ar_bildens_egen() {
    for codec in ["mpeg1video", "mpeg2video"] {
        for quality in ["2", "3", "5", "8", "12", "20", "31"] {
            let args = ["-f", "lavfi", "-i", "color=black:size=320x240:rate=25:duration=16", "-f", "lavfi", "-i", "sine=duration=16:r=48000", "-pix_fmt", "yuv420p",
                "-g", "12", "-bf", "2", "-c:a", "mp2", "-b:a", "192k", "-c:v", codec, "-q:v", quality, "-f", "vob"];
            let (demuxer, packets) = straight(&ffmpeg(&args, &[]), 1316);
            let picture = demuxer.tracks().iter().find(|t| t.codec != Codec::MpegAudio).unwrap();
            let shown = decode(&of(&packets, picture.id), picture.codec, &[]);
            let times: Vec<_> = shown.iter().enumerate().filter_map(|(n, p)| Some((n as i64, p.pts? as i64))).collect();
            let wrong: Vec<_> = times.iter().filter(|(n, time)| time - times[0].1 != (n - times[0].0) * 3600).collect();
            assert!(shown.len() == 400 && times.len() > 20 && wrong.is_empty(), "{codec} {quality}: {} bilder, {} tider, fel {wrong:?}", shown.len(), times.len());
        }
    }
}

/// A VCD file as Windows shows it: sectors of 2352 bytes in RIFF.
fn sectors(program: &[u8]) -> Vec<u8> {
    let mut out = [&b"RIFF"[..], &[0; 4], b"CDXAfmt ", &[16, 0, 0, 0], &[0; 16], b"data", &[0; 4]].concat();
    for (n, part) in program.chunks(2048).enumerate() {
        out.extend([0]);
        out.extend([0xff; 10]);
        out.extend([0, 0, (n / 75) as u8, (n % 75) as u8, 2, 1, 1, 0x62, 0x0f, 1, 1, 0x62, 0x0f]);
        out.extend(part);
        out.extend(vec![0; 2324 - part.len()]);
        out.extend([0xa5, 0x5a, 0x12, 0x34]);
    }
    out
}

#[test]
fn vcd_i_sektorer() {
    let file = film("skiva.mpg", 4, &format!("{BOTH} -c:v mpeg1video -c:a mp2 -b:v 1M -maxrate 1M -bufsize 320k -f vcd"));
    let data = file.read();
    let (right, packets) = straight(&data, 4096);
    let (demuxer, found) = straight(&sectors(&data), 4096);
    assert_eq!(demuxer.tracks(), right.tracks());
    assert_eq!(found.len(), packets.len());
    assert!(found == packets, "samma paket, utan att något räknas som tappat");
    assert!(found.iter().all(|p| !p.discontinuity));
}

#[test]
fn hoppar_i_programstrom() {
    for (name, args) in [
        ("hopp.vob", "-c:v mpeg2video -g 25 -bf 2 -b:v 3M -c:a ac3 -f vob"),
        ("hopp.mpg", "-c:v mpeg1video -g 25 -b:v 1M -c:a mp2 -f mpeg"),
    ] {
        let file = film(name, 40, &format!("{BOTH} {args}"));
        let data = file.read();
        let mut drive = Drive::new(&data);
        while drive.demuxer.duration().is_none() {
            assert!(drive.step(), "{name}: ingen längd");
            while drive.demuxer.next_packet().is_some() {}
        }
        let length = drive.demuxer.duration().unwrap() as f64 / SECOND as f64;
        assert!((length - 40.0).abs() < 0.1 && drive.demuxer.can_seek(), "{name}: {length}");
        let video = drive.demuxer.tracks().iter().find(|t| t.codec.is_video()).unwrap().id;
        let mut most = 0;
        for goal in [30.0, 5.5, 39.5, 0.0, 17.2, 12.0] {
            let packets = drive.seek((goal * SECOND as f64) as u64);
            most = most.max(drive.jumps);
            let first = packets.iter().find(|p| p.track == video).unwrap();
            let at = first.pts.unwrap() as f64 / SECOND as f64;
            assert!(at <= goal + 0.05 && goal - at < 1.2, "{name}: till {goal} blev {at}");
            assert!(first.data.starts_with(&[0, 0, 1, 0xb3]), "{name}: ingen nyckelbild");
            let pictures = decode(&of(&packets, video), Codec::Mpeg2Video, &[]);
            assert!(pictures.iter().all(|p| !p.damaged), "{name}: skadad efter hopp till {goal}");
            let last = packets.iter().filter_map(|p| p.pts).max().unwrap() as f64 / SECOND as f64;
            assert!(last > 39.8, "{name}: slutar vid {last}");
        }
        println!("{name}: högst {most} hopp i filen");
    }
}

#[test]
fn trasiga_programstrommar() {
    let films = ["-c:v mpeg2video -bf 2 -c:a ac3 -f vob", "-c:v mpeg1video -c:a mp2 -f mpeg", "-c:v mpeg2video -c:a pcm_dvd -f vob"]
        .map(|args| film("trasig.mpg", 3, &format!("{BOTH} {args}")).read());
    let mut random = random(11);
    let (mut slowest, mut pictures) = (Duration::ZERO, 0);
    for round in 0..240 {
        let mut data = films[round % 3].clone();
        match round % 4 {
            0 => data.truncate(random(data.len())),
            1 => drop(data.drain(..random(data.len() / 2))),
            2 => {
                let at = random(data.len() - 5000);
                data.drain(at..at + random(5000));
            }
            _ => {}
        }
        for _ in 0..random(60) {
            let at = random(data.len());
            if at < data.len() {
                data[at] = random(256) as u8;
            }
        }
        let start = tid::busy();
        let mut drive = Drive::new(&data);
        let mut packets = drive.rest();
        packets.extend(drive.seek(random(5) as u64 * SECOND));
        let tracks = drive.demuxer.tracks();
        if let Some(track) = tracks.iter().find(|t| t.codec.is_video()) {
            pictures += decode(&of(&packets, track.id), track.codec, &[]).len();
        }
        slowest = slowest.max(tid::busy() - start);
    }
    println!("240 skadade filer, {pictures} bilder, långsammast {slowest:?}");
    assert!(pictures > 10_000 && slowest < Duration::from_secs(3));
}

/// The subtitles on DVD are split between several parts, and say themselves how long they are.
#[test]
fn texter_fran_dvd() {
    let data = film("text.vob", 2, &format!("{BOTH} -c:v mpeg2video -c:a ac3 -f vob")).read();
    let words: Vec<u8> = [&3000u16.to_be_bytes()[..], &(0..2998).map(|n| n as u8).collect::<Vec<_>>()].concat();
    let part = |time: Option<u8>, body: &[u8]| {
        let head = if let Some(time) = time { vec![0x80, 0x80, 5, 0x21, 0, 1, time, 1] } else { vec![0x80, 0, 0] };
        let size = (head.len() + 1 + body.len()) as u16;
        [&[0, 0, 1, 0xbd][..], &size.to_be_bytes(), &head, &[0x21], body].concat()
    };
    // Before the tenth packet in the file, so that the track exists from the start.
    let at = data.windows(4).enumerate().filter(|w| w.1 == [0, 0, 1, 0xba]).nth(10).unwrap().0;
    let mixed = [&data[..at], &part(Some(180), &words[..2000]), &part(None, &words[2000..]), &data[at..]].concat();
    let (demuxer, packets) = straight(&mixed, 777);
    let track = demuxer.tracks().iter().find(|t| t.codec == Codec::VobSub).unwrap();
    assert_eq!(track.private, b"size: 352x288\n");
    let found = of(&packets, track.id);
    assert_eq!((found.len(), found[0].pts), (1, Some(180 << 7)));
    assert!(found[0].data == words);
}
