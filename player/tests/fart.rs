//! How fast the video is decoded in software, next to FFmpeg on the same films. Not measured
//! routinely, since the time depends on what else the computer is doing:
//!
//!     cargo test --release --test fart -- --ignored --nocapture
//!
//! On the Mac in the build queue: write `fart --ignored` in mac/del.
use dopeplayer::demux::{Demuxer, auto::Auto, keys::Keys};
use dopeplayer::video::Decoder;
use std::process::Command;
use std::time::Instant;

mod common;
use common::{Temp, ffmpeg};

/// Each measurement is made this many times, alternating, and the fastest counts: everything else
/// that the computer does can only make it slower.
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

/// The time is FFmpeg's own, and the time to open the file is included. That is measured with a single
/// picture.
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

/// The search for closed captions is done in every picture, also where there are none.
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

/// Where the time goes when a heavy film in 4K is converted to H.264 in 1080p: each step by itself, and
/// the decoding both in software and on the GPU. Steps two and three get finished pictures.
#[test]
#[ignore = "mätning"]
fn omkodningens_delar() {
    use dopeplayer::video::card::Choice;
    use dopeplayer::video::h264::encode::{Encoder, Rate, Settings};
    use dopeplayer::video::prepare::{Preparer, Wish};
    const FRAMES: usize = 72;
    let hdr = "log-level=none:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:vbv-maxrate=80000:vbv-bufsize=80000";
    for (name, colour) in [("HDR10", hdr), ("10 bitar SDR", "log-level=none")] {
        let to = Temp::new("delar.mkv");
        let source = format!("testsrc2=size=3840x2160:rate=24:duration=3,noise=alls=14:allf=t");
        ffmpeg(&["-f", "lavfi", "-i", &source, "-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-b:v", "60M", "-x265-params", colour, "-y", &to.0, "-map", "0:v", "-t", "0.1", "-f", "null"], &[]);
        let data = to.read();
        println!("MÄTT {name}: 2160p24 HEVC, {:.0} Mbit/s", data.len() as f64 * 8.0 / 3e6);
        let mut demuxer = Auto::new(None, Keys::default());
        demuxer.push(&data);
        demuxer.finish();
        let track = demuxer.tracks()[0].clone();
        let packets: Vec<_> = std::iter::from_fn(|| demuxer.next_packet()).collect();
        let speed = |count: usize, took: f64| format!("{:.0} bilder/s, {:.2} gånger takten", count as f64 / took, count as f64 / took / 24.0);
        for threads in [6, 8] {
            for (way, choice) in [("programvara", Choice::No), ("grafikkort", Choice::Auto)] {
                let start = Instant::now();
                let mut decoder = Decoder::with_threads(track.codec, &track.private, threads).unwrap();
                decoder.use_card(&choice);
                let (mut count, mut some) = (0, Vec::new());
                let mut keep = |picture| {
                    count += 1;
                    if some.len() < 12 {
                        some.push(picture);
                    }
                };
                for packet in &packets {
                    decoder.push(packet);
                    std::iter::from_fn(|| decoder.next_picture(false)).for_each(&mut keep);
                }
                decoder.finish();
                std::iter::from_fn(|| decoder.next_picture(true)).for_each(&mut keep);
                println!("MÄTT   {threads} trådar, avkodning i {way}: {}, {:?}", speed(count, start.elapsed().as_secs_f64()), decoder.news().map(|r| (r.card, r.why)));
                assert_eq!(count, FRAMES);
                let mut preparer = Preparer::new(&some[0].format, Wish { width: 1920, height: 1080, threads, ..Wish::default() });
                let start = Instant::now();
                let ready: Vec<_> = some.iter().cycle().take(FRAMES).enumerate().map(|(n, picture)| {
                    let mut picture = dopeplayer::video::Picture::clone(picture);
                    picture.pts = Some(n as u64 * 3750);
                    preparer.push(&picture.into());
                    preparer.next_picture(None).unwrap()
                }).collect();
                println!("MÄTT   {threads} trådar, förminskning och färger: {}", speed(FRAMES, start.elapsed().as_secs_f64()));
                let mut encoder = Encoder::new(Settings {
                    rate_control: Rate::Target { average: 6_000_000, most: 7_500_000, buffer: 7_500_000 }, threads, b_pictures: 2, ..Settings::new(preparer.format())
                });
                let start = Instant::now();
                ready.iter().for_each(|picture| encoder.push(picture, false));
                encoder.finish();
                println!("MÄTT   {threads} trådar, kodning: {}", speed(FRAMES, start.elapsed().as_secs_f64()));
            }
        }
    }
}

/// All the way from a heavy film in 4K to MP4 in 1080p, with and without the GPU.
#[test]
#[ignore = "mätning"]
fn omkodning_av_4k() {
    use dopeplayer::player::Source;
    use dopeplayer::record::{Goal, Options, Phase, Pictures, Way, start_as};
    use dopeplayer::video::card::Choice;
    const SECONDS: f64 = 10.0;
    let from = Temp::new("tung.mkv");
    let source = format!("testsrc2=size=3840x2160:rate=24:duration={SECONDS},noise=alls=14:allf=t");
    let hdr = "log-level=none:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:vbv-maxrate=80000:vbv-bufsize=80000";
    ffmpeg(&["-f", "lavfi", "-i", &source, "-pix_fmt", "yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-b:v", "60M", "-x265-params", hdr, "-y", &from.0, "-map", "0:v", "-t", "0.1", "-f", "null"], &[]);
    let data = from.read();
    println!("MÄTT 2160p24 HEVC HDR10, {:.0} Mbit/s", data.len() as f64 * 8.0 / SECONDS / 1e6);
    for round in 0..2 {
        for card in [Choice::No, Choice::Auto] {
            let to = Temp::new("tung-ut.mp4");
            let pictures = Pictures { way: Some(Way::H264), height: Some(1080), card: card.clone(), ..Pictures::default() };
            let start = Instant::now();
            let recording = start_as(vec![Source::File(Box::new(std::io::Cursor::new(data.clone())))], Goal::File(to.0.clone().into()), Keys::default(), Options { pictures, ..Options::default() }).unwrap();
            while !recording.is_over() {
                std::thread::sleep(std::time::Duration::from_millis(5));
            }
            let status = recording.finish();
            let took = start.elapsed().as_secs_f64();
            assert_eq!(status.phase, Phase::Done, "{status:?}");
            println!("MÄTT varv {round}, {card:?}: {:.2} gånger filmens takt, {:?}", SECONDS / took, status.notes.iter().map(|n| &n.2).collect::<Vec<_>>());
        }
    }
}
