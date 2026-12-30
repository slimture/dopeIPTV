//! Seeking in TS files: the right key frame, and then the same packets as when reading straight
//! through.
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto, keys::Keys, ts::TsDemuxer, ts_file::TsFile};
use std::time::Instant;

mod common;
#[path = "ts_spolning/klockan.rs"]
mod klockan;
use common::ffmpeg;

const SECOND: u64 = 90_000;
const PART: usize = 32 << 10;

/// Reads like the player does, and counts the seeks and everything that was read.
struct Drive<'a> {
    data: &'a [u8],
    demuxer: TsFile,
    at: usize,
    jumps: usize,
    bytes: usize,
}

impl<'a> Drive<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, demuxer: TsFile::new(data.len() as u64), at: 0, jumps: 0, bytes: 0 }
    }

    /// False when everything is read.
    fn step(&mut self) -> bool {
        if let Some(to) = self.demuxer.jump() {
            (self.at, self.jumps) = (to as usize, self.jumps + 1);
            assert!(self.at <= self.data.len());
        }
        let part = &self.data[self.at..(self.at + PART).min(self.data.len())];
        self.at += part.len();
        self.bytes += part.len();
        if part.is_empty() {
            self.demuxer.finish();
            if let Some(to) = self.demuxer.jump() {
                (self.at, self.jumps) = (to as usize, self.jumps + 1);
                return true;
            }
            return false;
        }
        self.demuxer.push(part);
        true
    }

    fn rest(&mut self) -> Vec<Packet> {
        let mut out = Vec::new();
        loop {
            let more = self.step();
            out.extend(std::iter::from_fn(|| self.demuxer.next_packet()));
            if !more {
                return out;
            }
            assert!(self.bytes < 20 * self.data.len() + (64 << 20), "läser om och om igen");
        }
    }
}

fn straight(data: &[u8]) -> Vec<Packet> {
    let mut demuxer = TsDemuxer::new();
    demuxer.push(data);
    demuxer.finish();
    std::iter::from_fn(|| demuxer.next_packet()).collect()
}

fn tv(seconds: u32, picture: &str, extra: &[&str]) -> Vec<u8> {
    let picture = format!("{picture}size=320x240:rate=25:duration={seconds}");
    let sound = format!("sine=440:duration={seconds}");
    let args = ["-threads", "2", "-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound];
    ffmpeg(&[&args[..], extra, &["-f", "mpegts"]].concat(), &[])
}

/// The same packets that ffprobe calls key frames.
fn keys(data: &[u8]) -> Vec<bool> {
    let file = common::Temp::with(&format!("nyckel-{:p}.ts", data), data);
    let rows = common::ffprobe(&["-select_streams", "v", "-show_entries", "packet=flags"], &file.0);
    rows.iter().filter_map(|r| r.get("flags")).map(|f| f.contains('K')).collect()
}

fn check(name: &str, data: &[u8], length: f64) {
    let all = straight(data);
    let mut drive = Drive::new(data);
    let whole = drive.rest();
    let start = drive.jumps;
    assert_eq!(whole.len(), all.len(), "{name}: ett hopp till slutet får inte tappa något");
    assert!(whole.iter().zip(&all).all(|(a, b)| a.data == b.data && a.discontinuity == b.discontinuity), "{name}");
    let duration = drive.demuxer.duration().unwrap_or_else(|| panic!("{name}: ingen längd")) as f64 / SECOND as f64;
    assert!((duration - length).abs() < 0.3, "{name}: {duration}");
    assert!(whole.iter().filter_map(|p| p.pts).min().unwrap() < SECOND / 10, "{name}: börjar vid noll");
    let video = drive.demuxer.tracks().iter().find(|t| t.codec.is_video()).map(|t| t.id);
    let lead = video.unwrap_or(drive.demuxer.tracks()[0].id);
    let pictures: Vec<&Packet> = whole.iter().filter(|p| p.track == lead).collect();
    let keys = if video.is_some() { keys(data) } else { vec![true; pictures.len()] };
    assert_eq!(keys.len(), pictures.len(), "{name}");
    let (mut most, mut bytes, mut count) = (0, 0, 0);
    for step in [0.0, 0.93, 0.5, 0.51, 0.02, 0.99, 0.31, 0.77, 0.25, 0.6] {
        let goal = (length * step * SECOND as f64) as u64;
        (drive.jumps, drive.bytes) = (0, 0);
        drive.demuxer.seek(goal, None);
        // First only up to the first packet, then the rest.
        let mut found = Vec::new();
        while found.is_empty() {
            let more = drive.step();
            found.extend(std::iter::from_fn(|| drive.demuxer.next_packet()));
            assert!(more || !found.is_empty(), "{name}: inget vid {step}");
        }
        (most, bytes, count) = (most.max(drive.jumps), bytes + drive.bytes, count + 1);
        found.extend(drive.rest());
        let after = (0..pictures.len()).find(|&n| keys[n] && pictures[n].pts.unwrap() > goal).unwrap_or(pictures.len());
        let want = (0..after).rfind(|&n| keys[n]).unwrap_or(0);
        let got: Vec<&Packet> = found.iter().filter(|p| p.track == lead).collect();
        let first = |p: &Packet| p.pts.unwrap() as f64 / SECOND as f64;
        assert!(got[0].data == pictures[want].data, "{name}: vid {step} kom {} och inte {}", first(got[0]), first(pictures[want]));
        assert!(got.iter().map(|p| (&p.data, p.pts)).eq(pictures[want..].iter().map(|p| (&p.data, p.pts))), "{name}: {step}");
        // Everything else from the key frame onward is included.
        let from = pictures[want].pts.unwrap();
        let count = |all: &[Packet]| all.iter().filter(|p| p.track != lead && p.pts.is_some_and(|t| t >= from + SECOND / 10)).count();
        assert_eq!(count(&found), count(&whole), "{name}: {step}");
    }
    println!("{name}: {start} hopp i början, högst {most} för en spolning, {} kB läst i snitt av {} kB", bytes / count / 1024, data.len() / 1024);
}

#[test]
fn hittar_ratt_nyckelbild() {
    let mpeg2 = ["-c:v", "mpeg2video", "-c:a", "mp2"];
    let h264 = ["-c:v", "libx264", "-preset", "ultrafast", "-bf", "2", "-c:a", "aac"];
    let films: Vec<(&str, Vec<&str>, &str)> = vec![
        ("mpeg-2", [&mpeg2[..], &["-g", "12", "-bf", "2"]].concat(), "testsrc2="),
        ("mpeg-2, fast takt", [&mpeg2[..], &["-b:v", "1M", "-maxrate", "1M", "-bufsize", "1M", "-muxrate", "4M"]].concat(), "testsrc2="),
        ("h.264", [&h264[..], &["-g", "50"]].concat(), "testsrc2="),
        ("h.264, tjugo sekunder mellan nycklarna", [&h264[..], &["-g", "500", "-sc_threshold", "0"]].concat(), "testsrc2="),
        ("h.264, öppna grupper", [&h264[..], &["-x264-params", "open-gop=1:keyint=40"]].concat(), "testsrc2="),
        ("hevc", vec!["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:keyint=60:pools=2", "-c:a", "ac3"], "testsrc2="),
        ("slår runt", [&mpeg2[..], &["-output_ts_offset", "95430"]].concat(), "testsrc2="),
        ("blu-ray", [&mpeg2[..], &["-mpegts_m2ts_mode", "1"]].concat(), "testsrc2="),
        ("bara ljud", vec!["-vn", "-c:a", "mp2"], "testsrc2="),
        // First black and then noise: the bit rate is a hundred times higher afterward.
        ("ojämn takt", [&mpeg2[..], &["-vf", "geq=lum='if(lt(T,40),16,random(1)*255)':cb=128:cr=128", "-q:v", "3"]].concat(), "color=black:"),
    ];
    std::thread::scope(|scope| {
        for part in films.chunks(3) {
            scope.spawn(move || {
                for (name, extra, picture) in part {
                    check(name, &tv(60, picture, extra), 60.0);
                }
            });
        }
    });
}

#[test]
fn korta_konstiga_och_trasiga() {
    let film = tv(20, "testsrc2=", &["-c:v", "mpeg2video", "-g", "12", "-c:a", "mp2"]);
    // Shorter than what is read ahead.
    check("kort", &tv(2, "testsrc2=", &["-c:v", "mpeg2video", "-c:a", "mp2"]), 2.0);
    // Two films with the same times after each other: the length is only that of one, but everything is
    // played.
    let twice = [&film[..], &film].concat();
    let mut drive = Drive::new(&twice);
    assert!(drive.rest().len() >= 2 * straight(&film).len() - 10);
    for _ in 0..3 {
        drive.demuxer.seek(15 * SECOND, None);
        assert!(!drive.rest().is_empty());
    }
    // Garbage at the end, only garbage, and nothing at all.
    let mut tail = film.clone();
    tail.extend(vec![0x55; 3 << 20]);
    let mut drive = Drive::new(&tail);
    drive.rest();
    assert!((drive.demuxer.duration().unwrap() / SECOND).abs_diff(20) < 2);
    for junk in [vec![0x47; 1 << 20], vec![1; 1 << 20], Vec::new()] {
        let mut drive = Drive::new(&junk);
        assert!(drive.rest().is_empty() && !drive.demuxer.can_seek());
    }
    let mut random = 0x5eedu64;
    let mut next = |limit: usize| {
        random ^= random << 13;
        random ^= random >> 7;
        random ^= random << 17;
        (random % limit as u64) as usize
    };
    let start = Instant::now();
    let (mut seeks, mut most) = (0, 0);
    for round in 0..150 {
        let mut data = film[..film.len() - next(film.len() / 2)].to_vec();
        for _ in 0..[3, 300, 20_000][round % 3] {
            let at = next(data.len());
            data[at] = next(256) as u8;
        }
        let from = next(data.len());
        let to = (from + next(400_000)).min(data.len());
        data.drain(from..to);
        let mut drive = Drive::new(&data);
        for _ in 0..30 {
            drive.step();
        }
        for _ in 0..4 {
            (drive.jumps, seeks) = (0, seeks + 1);
            // Outside the file, in the middle of a search, and while the end is examined.
            drive.demuxer.seek(next(30 * SECOND as usize) as u64, None);
            for _ in 0..next(40) {
                drive.step();
            }
            most = most.max(drive.jumps);
        }
        drive.rest();
    }
    println!("{seeks} spolningar i trasiga filer på {:?}, högst {most} hopp", start.elapsed());
    assert!(most <= 30, "{most}");
    assert!(film.len() > 1 << 20 && Codec::H264.is_video());
}

/// The length the file says it has, when it is read from a disk.
fn length(data: &[u8]) -> Option<f64> {
    let mut demuxer = Auto::new(Some(data.len() as u64), Keys::default());
    let mut at = 0;
    loop {
        if let Some((_, to)) = demuxer.next_jump() {
            at = to as usize;
        }
        let part = &data[at..(at + PART).min(data.len())];
        at += part.len();
        if part.is_empty() { demuxer.finish() } else { demuxer.push(part) }
        while demuxer.next_packet().is_some() {}
        if part.is_empty() && let Some((_, to)) = demuxer.next_jump() {
            at = to as usize;
        } else if part.is_empty() {
            return demuxer.duration().map(|d| d as f64 / SECOND as f64);
        }
    }
}

#[test]
fn langden_ar_det_langsta_av_sparen() {
    // The picture ends first, and then the sound.
    for (picture, sound) in [(6, 20), (20, 6)] {
        for (format, codecs) in [
            ("mpegts", ["mpeg2video", "mp2"]), ("mpeg", ["mpeg2video", "mp2"]), ("flv", ["libx264", "libmp3lame"]), ("asf", ["wmv2", "wmav2"]),
            ("matroska", ["mpeg2video", "mp2"]), ("mp4", ["mpeg2video", "aac"]), ("avi", ["mpeg4", "mp2"]),
        ] {
            let file = common::Temp::unique(&format!(".{format}"));
            let (picture, sound) = (format!("testsrc2=size=320x240:rate=25:duration={picture}"), format!("sine=440:sample_rate=44100:duration={sound}"));
            ffmpeg(&["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound, "-c:v", codecs[0], "-c:a", codecs[1], "-f", format, "-y", &file.0, "-map", "0", "-t", "0.1", "-f", "null"], &[]);
            let found = length(&file.read());
            println!("{format}, bild {picture}, ljud {sound}: {found:?}");
            assert!(found.is_some_and(|f| (f - 20.0).abs() < 0.3), "{format}: {found:?}");
        }
    }
}

/// A file that is written while it is read: the length keeps up, and seeking to the new part works.
#[test]
fn filen_vaxer() {
    let data = tv(40, "testsrc2=", &["-g", "25", "-b:v", "1M"]);
    let half = data.len() / 2 / 188 * 188 + 100; // In the middle of a packet.
    let seconds = |d: &TsFile| d.duration().unwrap() as f64 / SECOND as f64;
    for exact in [true, false] {
        let mut drive = Drive::new(&data[..half]);
        let begun: usize = drive.rest().len();
        let before = seconds(&drive.demuxer);
        assert!(begun > 100 && (before - 20.0).abs() < 3.0, "{before}");
        let tail = if exact { &data[data.len() - (256 << 10)..] } else { &[] };
        assert_eq!(drive.demuxer.grown(data.len() as u64, tail), exact);
        let after = seconds(&drive.demuxer);
        println!("från {before:.2} till {after:.2} s, med slutet: {exact}");
        // Without the end it is a guess from the size.
        assert!((after - 40.0).abs() < if exact { 0.1 } else { 5.0 }, "{after}");
        assert!(!drive.demuxer.grown(half as u64, &[]), "den krymper inte");
        drive.data = &data;
        drive.demuxer.seek(35 * SECOND, None);
        let first = drive.rest().iter().filter_map(|p| p.pts).min().unwrap() as f64 / SECOND as f64;
        // One key frame per second, and the pictures just before it that belong to the same group.
        assert!((33.9..=35.1).contains(&first), "{first}");
    }
    // Out of data for now, and then the rest comes: the same packets as in one sweep.
    let mut drive = Drive::new(&data[..half]);
    let mut out = Vec::new();
    while drive.at < half {
        drive.step();
        out.extend(std::iter::from_fn(|| drive.demuxer.next_packet()));
    }
    // It can be the end that was read ahead.
    while !drive.demuxer.rests() {
        assert!(drive.step());
        out.extend(std::iter::from_fn(|| drive.demuxer.next_packet()));
    }
    drive.data = &data;
    assert!(drive.demuxer.grown(data.len() as u64, &data[data.len() - (256 << 10)..]));
    out.extend(drive.rest());
    let all = straight(&data);
    assert!(out.len() == all.len() && out.iter().zip(&all).all(|(a, b)| a.data == b.data), "{} mot {}", out.len(), all.len());
}

/// The end is read ahead, and can have another table. Each packet must still be fetched while the
/// tracks that apply where it lies are in force, also when the change comes in the middle of what was
/// read.
#[test]
fn tabellen_galler_dar_den_star() {
    let sound = |codec: &str, at: &str| tv(4, "testsrc=", &["-c:v", "mpeg2video", "-c:a", codec, "-ar", "48000", "-output_ts_offset", at]);
    let first = sound("aac", "10");
    let data = [&first[..], &sound("ac3", "14")].concat();
    let whole = straight(&data);
    let all = [[0xff, 0xf1], [0x0b, 0x77]].map(|start| whole.iter().filter(|p| p.data[..2] == start).count());
    assert!(all[0] > 5 && all[1] > 10, "{all:?}");
    for part in [2 << 10, 16 << 10, 64 << 10, first.len() + 1880, 4 << 20] {
        let mut demuxer = TsFile::new(data.len() as u64);
        let (mut at, mut seen, mut over) = (0, [0, 0], false);
        loop {
            match demuxer.jump() {
                Some(to) => at = to as usize,
                None if over => break,
                None => {}
            }
            let end = (at + part).min(data.len());
            if at < end { demuxer.push(&data[at..end]) } else { demuxer.finish() }
            over = at == end;
            at = end;
            while let Some(packet) = demuxer.next_packet() {
                let codec = demuxer.tracks().iter().find(|t| t.id == packet.track).map(|t| t.codec);
                let (n, real) = match packet.data[..2] {
                    [0xff, 0xf1] => (0, Codec::Aac),
                    [0x0b, 0x77] => (1, Codec::Ac3),
                    _ => continue,
                };
                seen[n] += 1;
                assert_eq!(codec, Some(real), "{part}: {:?}", packet.pts);
            }
        }
        assert_eq!(seen, all, "{part}");
    }
}
