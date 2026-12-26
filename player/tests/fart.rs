//! Hur fort bilden avkodas i programvara, bredvid FFmpeg på samma filmer. Mäts inte till
//! vardags, för tiden beror på vad annat datorn gör:
//!
//!     cargo test --release --test fart -- --ignored --nocapture
//!
//! På Macen i byggkön: skriv `fart --ignored` i mac/del.
use dopeplayer::demux::{Demuxer, auto::Auto, keys::Keys};
use dopeplayer::video::Decoder;
use std::process::Command;
use std::time::Instant;

mod common;
use common::{Temp, ffmpeg};

/// Varje mätning görs så här många gånger, växelvis, och den snabbaste gäller: allt annat
/// som datorn gör kan bara göra den långsammare.
const ROUNDS: usize = 4;

fn ours(data: &[u8], threads: usize) -> (usize, f64) {
    let mut demuxer = Auto::new(None, Keys::default());
    demuxer.push(data);
    demuxer.finish();
    let track = demuxer.tracks().iter().find(|t| Decoder::can_play(t.codec)).expect("ingen bild").clone();
    let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == track.id).collect();
    let start = Instant::now();
    let mut decoder = Decoder::with_threads(track.codec, &track.private, threads).unwrap();
    let mut count = 0;
    for packet in &packets {
        decoder.push(packet);
        while decoder.next_picture(false).is_some() {
            count += 1;
        }
    }
    decoder.finish();
    while decoder.next_picture(true).is_some() {
        count += 1;
    }
    (count, start.elapsed().as_secs_f64())
}

/// Tiden är FFmpegs egen, och tiden för att öppna filen är med. Den mäts med en enda bild.
fn theirs(path: &str, threads: usize) -> f64 {
    let run = |frames: &[&str]| {
        let threads = threads.to_string();
        let args = [&["-v", "info", "-benchmark", "-threads", &threads, "-i", path, "-map", "0:v"][..], frames, &["-fps_mode", "passthrough", "-f", "null", "-"]].concat();
        let out = Command::new("ffmpeg").args(args).output().unwrap();
        let said = String::from_utf8_lossy(&out.stderr).into_owned();
        said.split("rtime=").nth(1).and_then(|t| t.split('s').next()?.trim().parse::<f64>().ok()).unwrap_or_else(|| panic!("{said}"))
    };
    run(&[]) - run(&["-frames:v", "1"]).min(0.1)
}

#[test]
#[ignore = "mätning"]
fn fart() {
    let x264 = ["-c:v", "libx264", "-preset", "medium"];
    let x265 = ["-c:v", "libx265", "-preset", "fast", "-x265-params", "log-level=none"];
    let svt = ["-c:v", "libsvtav1", "-preset", "8"];
    let vp9 = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "6", "-row-mt", "1"];
    let mpeg2 = ["-c:v", "mpeg2video", "-flags", "+ildct+ilme", "-bf", "2", "-g", "12"];
    let (hd, uhd) = (("1920x1080", 250, "8M"), ("3840x2160", 100, "20M"));
    println!("{:<22}{:>8}{:>8}{:>10}{:>7}   bilder i sekunden", "", "trådar", "vi", "FFmpeg", "vi/FF");
    for (name, (size, frames, rate), pixels, codec) in [
        ("H.264 1080p", hd, "yuv420p", &x264[..]),
        ("H.264 1080p 10 bitar", hd, "yuv420p10le", &x264),
        ("H.264 4K", uhd, "yuv420p", &x264),
        ("HEVC 1080p", hd, "yuv420p", &x265),
        ("HEVC 4K 10 bitar", uhd, "yuv420p10le", &x265),
        ("AV1 1080p", hd, "yuv420p", &svt),
        ("AV1 4K 10 bitar", uhd, "yuv420p10le", &svt),
        ("VP9 1080p", hd, "yuv420p", &vp9),
        ("MPEG-2 1080i", hd, "yuv420p", &mpeg2),
    ] {
        let film = Temp::unique(".mkv");
        let picture = format!("testsrc2=size={size}:rate=50,noise=alls=8:allf=t,format={pixels}");
        let frames = frames.to_string();
        ffmpeg(&[&["-f", "lavfi", "-i", &picture, "-frames:v", &frames][..], codec, &["-b:v", rate, "-y", &film.0, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
        let data = film.read();
        for threads in [1, 8] {
            let (mut count, mut we, mut they) = (0, f64::MAX, f64::MAX);
            for _ in 0..ROUNDS {
                let (pictures, time) = ours(&data, threads);
                (count, we, they) = (pictures, we.min(time), they.min(theirs(&film.0, threads)));
            }
            assert_eq!(count.to_string(), frames, "{name}");
            println!("{name:<22}{threads:>8}{:>8.0}{:>10.0}{:>7.2}", count as f64 / we, count as f64 / they, they / we);
        }
    }
}

/// Letandet efter dold textning görs i varje bild, även där den inte finns.
#[test]
#[ignore = "mätning"]
fn letandet_efter_textning() {
    use dopeplayer::demux::captions::Carrier;
    for (name, codec) in [
        ("H.264", &["-c:v", "libx264", "-preset", "veryfast"][..]),
        ("HEVC", &["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none"]),
        ("MPEG-2", &["-c:v", "mpeg2video", "-bf", "2", "-g", "12"]),
    ] {
        let picture = "testsrc2=size=1920x1080:rate=50,noise=alls=8:allf=t,format=yuv420p";
        let data = ffmpeg(&[&["-f", "lavfi", "-i", picture, "-frames:v", "250"][..], codec, &["-b:v", "15M", "-f", "mpegts"]].concat(), &[]);
        let (mut packets, mut track) = (Vec::new(), None);
        let (mut split, mut look) = (f64::MAX, f64::MAX);
        for _ in 0..20 {
            let start = Instant::now();
            let mut demuxer = Auto::new(None, Keys::default());
            demuxer.push(&data);
            demuxer.finish();
            packets = std::iter::from_fn(|| demuxer.next_packet()).collect();
            split = split.min(start.elapsed().as_secs_f64());
            track = demuxer.tracks().first().cloned();
            let carrier = track.as_ref().and_then(|t| Carrier::new(t.codec, &t.private)).unwrap();
            let start = Instant::now();
            assert!(packets.iter().all(|p| carrier.read(&p.data).is_empty()));
            look = look.min(start.elapsed().as_secs_f64());
        }
        let bytes: usize = packets.iter().map(|p| p.data.len()).sum();
        let (count, decode) = ours(&data, 1);
        println!(
            "{name}: {:.0} Mbit/s, {:.1} GB/s, {:.1} µs per bild; att dela upp strömmen {:.1} och att avkoda {:.0} µs",
            bytes as f64 * 8.0 / 5e6, bytes as f64 / look / 1e9, look * 1e6 / count as f64, split * 1e6 / count as f64, decode * 1e6 / count as f64,
        );
        assert!(track.is_some() && look < decode / 50.0, "{name}");
    }
}
