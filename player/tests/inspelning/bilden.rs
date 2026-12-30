//! Video that is transcoded to H.264 on its way to the file, read by ffmpeg and by our own reader.
use super::avbrott::joined;
use super::common::{Temp, ffmpeg, ffprobe};
use super::hls::{Files, Folder, give, hls, text};
use super::server::{Server, live};
use super::utgang::keep;
use super::writer::{Region, Ts, clut, composition, dvb_pes};
use super::{Keys, Line, lines, net, wait, whole};
use dopeplayer::demux::{Demuxer, ts::TsDemuxer};
use dopeplayer::player::Source;
use dopeplayer::record::{Format, Goal, Options, Phase, Pictures, Sound, Status, Way, start_as};
use std::io::Write;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::{Duration, Instant};

const HDR: &str = "log-level=error:keyint=25:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50):max-cll=1000,400";

/// A film where the picture turns white and it beeps at the same time, every whole second.
fn blinking(seconds: usize, size: &str, rate: &str, filter: &str, extra: &[&str]) -> Vec<u8> {
    let picture = format!("testsrc2=size={size}:rate={rate}:duration={seconds}");
    let sound = format!("aevalsrc='0.5*sin(2*PI*1000*t)*lt(mod(t,1),0.2)':s=48000:d={seconds}");
    let filter = format!("drawbox=c=white:t=fill:enable='lt(mod(t+0.0001,1),0.2)'{filter}");
    let to = Temp::unique("");
    let mut args = vec!["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound, "-vf", &filter];
    args.extend(extra);
    args.extend(["-y", &to.0, "-map", "0", "-t", "0.1", "-f", "null"]);
    ffmpeg(&args, &[]);
    to.read()
}

const TV: &[&str] = &["-c:v", "mpeg2video", "-flags", "+ildct+ilme", "-b:v", "6M", "-g", "12", "-bf", "2", "-c:a", "mp2", "-f", "mpegts"];
const OLD: &[&str] = &["-c:v", "mpeg2video", "-b:v", "6M", "-g", "12", "-bf", "2", "-c:a", "mp2", "-f", "mpegts"];
const PLAIN: &[&str] = &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2", "-c:a", "aac", "-f", "mpegts"];

/// When the picture turns white, in seconds, and how many pictures there are.
fn flashes(path: &str) -> (Vec<f64>, usize) {
    let out = ffmpeg(&["-copyts", "-i", path, "-map", "0:v:0", "-vf", "format=gray,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-", "-fps_mode", "passthrough", "-f", "null"], &[]);
    let out = String::from_utf8(out).unwrap();
    let (mut time, mut white, mut count, mut found) = (0.0, true, 0, Vec::new());
    for line in out.lines() {
        if let Some(t) = line.split("pts_time:").nth(1) {
            (time, count) = (t.trim().parse().unwrap(), count + 1);
        } else if let Some(y) = line.split("YAVG=").nth(1) {
            let now = y.parse::<f64>().unwrap() > 180.0;
            if now && !white {
                found.push(time);
            }
            white = now;
        }
    }
    (found, count)
}

/// When it starts beeping.
fn beeps(path: &str) -> Vec<f64> {
    // What overlaps is cut, and gaps are filled.
    let filter = "aresample=48000:async=48000:min_hard_comp=0.001:first_pts=0,aformat=channel_layouts=mono";
    let sound = ffmpeg(&["-copyts", "-i", path, "-map", "0:a:0", "-af", filter, "-f", "f32le"], &[]);
    let sound: Vec<f32> = sound.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect();
    let (mut quiet, mut found) = (0, Vec::new());
    for (n, s) in sound.iter().enumerate() {
        if s.abs() > 0.1 {
            if quiet > 4800 {
                found.push(n as f64 / 48_000.0);
            }
            quiet = 0;
        } else {
            quiet += 1;
        }
    }
    found
}

/// This much later than the sound the picture comes, in ms, at each flash.
fn lag(path: &str) -> Vec<f64> {
    let beeps = beeps(path);
    let near = |t: f64| beeps.iter().map(|b| (t - b) * 1000.0).min_by(|a, b| a.abs().total_cmp(&b.abs())).unwrap_or(f64::NAN);
    flashes(path).0.into_iter().map(near).collect()
}

/// Like `lag`, but not where a new part starts, every fourth second: the sound of the previous one
/// reaches a little into it, and cuts the start of the beep.
fn lag_inside(path: &str) -> Vec<f64> {
    let begins = lines(path).iter().find(|l| super::is_picture(l)).unwrap().pieces[0].pts.unwrap() as f64 / 90_000.0;
    flashes(path).0.into_iter().zip(lag(path)).filter(|(t, _)| (t - begins + 0.05).rem_euclid(4.0) > 0.1).map(|f| f.1).collect()
}

fn picture(lines: &[Line]) -> &Line {
    lines.iter().find(|l| l.codec == "h264").unwrap_or_else(|| panic!("ingen h264: {:?}", lines.iter().map(|l| &l.codec).collect::<Vec<_>>()))
}

/// ffmpeg can decode the video without complaint. That the times go forward is checked by `steady`.
fn clean(name: &str, path: &str) {
    let out = std::process::Command::new("ffmpeg").args(["-v", "error", "-i", path, "-map", "0:v", "-fps_mode", "passthrough", "-f", "rawvideo", "-y", "/dev/null"]).output().unwrap();
    let said = String::from_utf8_lossy(&out.stderr);
    let said: Vec<_> = said.lines().filter(|l| !l.contains("non monoton") && !l.contains("Last message")).collect();
    assert!(out.status.success() && said.is_empty(), "{name}: {said:?}");
}

/// The times go forward, at an even pace except in `holes` jumps.
fn steady(name: &str, line: &Line, rate: f64, holes: usize) {
    let dts: Vec<i64> = line.pieces.iter().filter_map(|p| p.dts).collect(); // Not in MKV.
    assert!(dts.windows(2).all(|w| w[0] < w[1]), "{name}: dts går bakåt");
    assert!(line.pieces.iter().all(|p| p.dts.is_none() || p.pts >= p.dts), "{name}: visas innan den är avkodad");
    let mut pts: Vec<i64> = line.pieces.iter().map(|p| p.pts.unwrap()).collect();
    pts.sort_unstable();
    let odd: Vec<_> = pts.windows(2).map(|w| w[1] - w[0]).enumerate().filter(|(_, d)| (*d as f64 - 90_000.0 / rate).abs() > 180.0).collect();
    assert!(odd.len() <= holes, "{name}: ojämnt {odd:?}");
    assert!(line.pieces[0].key, "{name}: börjar inte med en nyckelbild");
}

fn pictures(way: Way) -> Pictures {
    Pictures { way: Some(way), ..Pictures::default() }
}

fn wide(path: &str) -> (usize, usize) {
    let s = &ffprobe(&["-select_streams", "v", "-show_entries", "stream=width,height"], path)[0];
    (s["width"].parse().unwrap(), s["height"].parse().unwrap())
}

#[test]
fn allt_blir_h264_i_alla_format() {
    let hevc = ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-x265-params", HDR, "-c:a", "eac3", "-f", "matroska"];
    let vp9 = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-g", "50", "-c:a", "libopus", "-f", "matroska"];
    let mp4 = [&PLAIN[..PLAIN.len() - 1], &["mp4"]].concat();
    let sources: [(&str, &str, &str, &str, &[&str], f64); 4] = [
        ("mpeg2", "720x576", "50", ",tinterlace=interleave_top,setsar=16/11,setfield=tff", TV, 50.0),
        ("hevc", "640x360", "24000/1001", "", &hevc, 24000.0 / 1001.0),
        ("h264", "640x360", "25", "", &mp4, 25.0),
        ("vp9", "320x180", "30", "", &vp9, 30.0),
    ];
    std::thread::scope(|scope| {
        for (name, size, rate, filter, args, out) in sources {
            scope.spawn(move || {
                let data = blinking(6, size, rate, filter, args);
                let from = Temp::with(&format!("bild-{name}-in"), &data);
                let right = lag(&from.0);
                for end in ["ts", "mp4", "mkv", "hls"] {
                    let title = format!("{name} till {end}");
                    let options = Options { segment: 2.0, sound: Some(Sound::Aac), pictures: pictures(Way::H264), ..Options::default() };
                    let (to, _folder): (String, Box<dyn std::any::Any>) = if end == "hls" {
                        let (files, status) = hls(&title, vec![whole(&data)], options);
                        checked(&title, &status, 6.0);
                        cut(&title, &files, 2.0);
                        let folder = Folder::new(&title, &files);
                        (format!("{}/master.m3u8", folder.0), Box::new(folder))
                    } else {
                        let to = Temp::new(&format!("bild-{name}.{end}"));
                        checked(&title, &keep(&title, vec![whole(&data)], &to.0, Keys::default(), options), 6.0);
                        (to.0.clone(), Box::new(to))
                    };
                    clean(&title, &to);
                    let lines = lines(&to);
                    steady(&title, picture(&lines), out, 0);
                    let count = picture(&lines).pieces.len() as f64;
                    assert!((count - 6.0 * out).abs() <= 2.0, "{title}: {count} bilder");
                    let ours = lag(&to);
                    println!("{title}: {count} bilder, bild mot ljud {ours:.1?} ms, förut {right:.1?}");
                    assert!(ours.len() >= 5 && ours.iter().zip(&right).all(|(a, b)| (a - b).abs() < 20.0), "{title}");
                }
            });
        }
    });
}

/// Video and sound are transcoded at once, and belong together from the first picture, also in the
/// middle of a film.
#[test]
fn bild_och_ljud_samtidigt() {
    let args = ["-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le", "-x265-params", HDR, "-ac", "6", "-c:a", "dca", "-strict", "-2", "-b:a", "768k", "-f", "matroska"];
    let data = blinking(8, "640x360", "25", "", &args);
    let from = Temp::with("bada-in.mkv", &data);
    println!("förut: {:.1?} ms", lag(&from.0));
    for (start, seconds) in [(0.0, 8.0), (3.4, 5.0)] {
        for end in ["mp4", "hls"] {
            let title = format!("båda från {start} till {end}");
            let options = Options { segment: 2.0, start, sound: Some(Sound::Ac3), pictures: pictures(Way::H264), ..Options::default() };
            let (to, status, _held): (String, Status, Box<dyn std::any::Any>) = if end == "hls" {
                let (files, status) = hls(&title, vec![whole(&data)], options);
                cut(&title, &files, 2.0);
                assert!(text(&files, "master.m3u8").contains(",ac-3\""), "{title}");
                let folder = Folder::new(&title, &files);
                (format!("{}/master.m3u8", folder.0), status, Box::new(folder))
            } else {
                let to = Temp::new("bada.mp4");
                let status = keep(&title, vec![whole(&data)], &to.0, Keys::default(), options);
                (to.0.clone(), status, Box::new(to))
            };
            checked(&title, &status, seconds);
            clean(&title, &to);
            let lines = lines(&to);
            let sound = lines.iter().find(|l| l.codec == "ac3").unwrap();
            steady(&title, picture(&lines), 25.0, 0);
            let first = |l: &Line| l.pieces.iter().filter_map(|p| p.pts).min().unwrap() as f64 / 90.0;
            let (begins, lag) = (first(sound) - first(picture(&lines)), lag(&to));
            println!("{title}: ljudet börjar {begins:.1} ms efter bilden, bild mot ljud {lag:.1?} ms, började vid {:?}", status.started);
            assert!(begins.abs() < 33.0 && lag.len() >= seconds as usize - 1 && lag.iter().all(|l| l.abs() < 20.0), "{title}");
        }
    }
}

fn checked(name: &str, status: &Status, seconds: f64) {
    assert!((status.seconds - seconds).abs() < 0.15 && status.dropped == 0 && status.omitted.is_empty(), "{name}: {status:?}");
    assert!(status.notes.iter().any(|n| n.2.contains("the picture is converted")), "{name}: {:?}", status.notes);
}

/// All segments except the last are exactly as long as they should be, and the master playlist is right.
fn cut(name: &str, files: &Files, segment: f64) {
    let (master, list) = (text(files, "master.m3u8"), text(files, "main.m3u8"));
    let long: Vec<f64> = list.lines().filter_map(|l| l.strip_prefix("#EXTINF:")).map(|l| l.trim_end_matches(',').parse().unwrap()).collect();
    println!("{name}: {long:?}\n{master}");
    assert!(long.len() > 1 && long[..long.len() - 1].iter().all(|l| (l - segment).abs() < 0.05), "{name}: {long:?}");
    assert!(master.contains("CODECS=\"avc1.") && !master.contains("hvc1") && master.contains("VIDEO-RANGE=SDR"), "{name}: {master}");
}

/// Our own reader gets the same pictures out of it as ffmpeg sees.
#[test]
fn vi_laser_det_sjalva() {
    let data = blinking(5, "640x360", "25", "", PLAIN);
    let options = || Options { segment: 2.0, pictures: pictures(Way::H264), ..Options::default() };
    let (files, _) = hls("egen", vec![whole(&data)], options());
    let folder = Folder::new("egen", &files);
    let server = give(files);
    let back = Temp::new("bild-egen.ts");
    super::all("egen", net(&server.url("/master.m3u8")), Keys::default(), &back.0);
    assert_eq!(super::pictures(&format!("{}/master.m3u8", folder.0)), super::pictures(&back.0));
    for end in ["mkv", "mp4", "ts"] {
        let (to, back) = (Temp::new(&format!("bild-egen-1.{end}")), Temp::new(&format!("bild-egen-2-{end}.ts")));
        keep(end, vec![whole(&data)], &to.0, Keys::default(), options());
        super::all(end, whole(&to.read()), Keys::default(), &back.0);
        assert_eq!(super::pictures(&to.0), super::pictures(&back.0), "{end}");
    }
}

/// In the middle of a film, with a gap, and with another size and another format at the end.
#[test]
fn start_mitt_i_hal_och_byten() {
    let part = |size: &str, from: &str, args: &[&str]| blinking(4, size, "25", "", &[&args[..args.len() - 2], &["-output_ts_offset", from, "-f", "mpegts"]].concat());
    let hevc = ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error:keyint=25", "-c:a", "aac", "-f", "mpegts"];
    let hole = joined(&[part("640x360", "10", PLAIN), part("640x360", "15", PLAIN)]);
    let sizes = joined(&[part("640x360", "10", PLAIN), part("480x360", "14", PLAIN), part("1280x720", "18", PLAIN)]);
    let codecs = joined(&[part("640x360", "10", PLAIN), part("640x360", "14", &hevc), part("640x360", "18", &[&OLD[..OLD.len() - 3], &["aac", "-f", "mpegts"]].concat())]);
    let jump = joined(&[part("640x360", "5000", PLAIN), part("640x360", "10", PLAIN)]);
    std::thread::scope(|scope| {
        for (name, data, start, seconds, holes) in [
            ("mitt i", &sizes, 2.5, 9.5, 2), ("hål", &hole, 0.0, 9.0, 1), ("storlekar", &sizes, 0.0, 12.0, 2), ("format", &codecs, 0.0, 12.0, 4), ("hopp", &jump, 0.0, 8.0, 2),
        ] {
            scope.spawn(move || {
                for end in ["ts", "mp4", "mkv", "hls"] {
                    let title = format!("{name} till {end}");
                    let options = Options { segment: 2.0, start, sound: Some(Sound::Aac), pictures: pictures(Way::H264), ..Options::default() };
                    let (to, status, _held): (String, Status, Box<dyn std::any::Any>) = if end == "hls" {
                        let (files, status) = hls(&title, vec![whole(data)], options);
                        let folder = Folder::new(&title, &files);
                        (format!("{}/main.m3u8", folder.0), status, Box::new(folder))
                    } else {
                        let to = Temp::new(&format!("bild-{}.{end}", name.replace(' ', "-")));
                        let status = keep(&title, vec![whole(data)], &to.0, Keys::default(), options);
                        (to.0.clone(), status, Box::new(to))
                    };
                    clean(&title, &to);
                    let lines = lines(&to);
                    steady(&title, picture(&lines), 25.0, holes);
                    let lag = lag_inside(&to);
                    if lag.iter().any(|l| l.abs() > 20.0) && let Ok(folder) = std::env::var("BILD_MAPP") {
                        let _ = std::fs::copy(&to, format!("{folder}/{}", title.replace(' ', "-")));
                    }
                    println!("{title}: {:.2} s, {} bilder, bild mot ljud {lag:.1?} ms", status.seconds, picture(&lines).pieces.len());
                    // A film starts at the key frame before.
                    assert!((status.seconds - seconds).abs() < 1.1, "{title}: {status:?}");
                    assert!(lag.len() >= 6 && lag.iter().all(|l| l.abs() < 20.0), "{title}: {lag:?}");
                }
            });
        }
    });
}

/// `Fit` touches only what needs it.
#[test]
fn bara_nar_det_behovs() {
    let plain = blinking(3, "1280x720", "50", "", PLAIN);
    let ten = blinking(3, "640x360", "25", "", &["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p10le", "-c:a", "aac", "-f", "mpegts"]);
    let old = blinking(3, "640x360", "25", "", OLD);
    let fit = pictures(Way::Fit);
    for (name, data, wanted, size, rate, untouched) in [
        ("får vara", &plain, fit.clone(), (1280, 720), 50.0, true),
        ("ryms", &plain, Pictures { height: Some(720), rate: Some(50), ..Pictures::default() }, (1280, 720), 50.0, true),
        ("för stor", &plain, Pictures { height: Some(480), ..Pictures::default() }, (853, 480), 50.0, false),
        ("för tät", &plain, Pictures { rate: Some(30), ..fit.clone() }, (1280, 720), 25.0, false),
        ("tio bitar", &ten, fit.clone(), (640, 360), 25.0, false),
        ("mpeg2", &old, fit.clone(), (640, 360), 25.0, false),
        ("orörd", &old, pictures(Way::Same), (640, 360), 25.0, true),
        ("inget valt", &old, Pictures::default(), (640, 360), 25.0, true),
    ] {
        let (from, to) = (Temp::with("bild-fit.ts", data), Temp::new("bild-fit-till.mkv"));
        let status = keep(name, vec![whole(data)], &to.0, Keys::default(), Options { pictures: wanted, ..Options::default() });
        clean(name, &to.0);
        let (wide, high) = wide(&to.0);
        println!("{name}: {wide}x{high}, {:?}", status.notes);
        assert!(wide.abs_diff(size.0) <= 2 && high == size.1, "{name}: {wide}x{high}");
        assert_eq!(status.notes.is_empty(), untouched, "{name}");
        assert_eq!(super::pictures(&from.0) == super::pictures(&to.0), untouched, "{name}");
        steady(name, lines(&to.0).iter().find(|l| super::is_picture(l)).unwrap(), rate, 0);
    }
}

/// The light in the middle of the box at the bottom of the picture, at a given time.
fn light(path: &str, at: &str) -> u8 {
    let out = ffmpeg(&["-i", path, "-ss", at, "-map", "0:v", "-frames:v", "1", "-vf", "crop=iw/8:ih/48:iw/2-iw/16:ih*0.915,scale=1:1:flags=area,format=gray", "-f", "rawvideo"], &[]);
    out[0]
}

/// A box of 360x100 in the middle of the bottom edge of 720x576, like a subtitle in PGS.
fn pgs(shown: bool, seconds: u32) -> Vec<u8> {
    let time = (seconds * 90_000).to_be_bytes();
    let part = |kind: u8, body: &[u8]| [b"PG", &time[..], &[0; 4], &[kind], &(body.len() as u16).to_be_bytes(), body].concat();
    let place = [0, 0, 0, 0, 0, 180, 1, 184];
    let head = [2, 0xd0, 2, 0x40, 0x10, 0, u8::from(shown), 0x80, 0, 0, u8::from(shown)];
    let mut all = part(0x16, &[&head[..], if shown { &place } else { &[] }].concat());
    if shown {
        all.extend(part(0x17, &[1, 0, 0, 180, 1, 184, 1, 104, 0, 100]));
        all.extend(part(0x14, &[0, 0, 1, 235, 128, 128, 255]));
        // 360 pixels in color 1, and end of line.
        let dots = [0, 0xc0 | (360u16 >> 8) as u8, 360u16 as u8, 1, 0, 0].repeat(100);
        let long = (dots.len() as u32 + 4).to_be_bytes();
        all.extend(part(0x15, &[&[0, 0, 0, 0xc0][..], &long[1..], &360u16.to_be_bytes(), &100u16.to_be_bytes(), &dots].concat()));
    }
    all.extend(part(0x80, &[]));
    all
}

#[test]
fn undertexten_brann_in() {
    let dark = |args: &[&str]| {
        let srt = Temp::with(&format!("brand-{}.srt", args.len()), "1\n00:00:02,000 --> 00:00:04,000\n████████████████████\n\n".as_bytes());
        let to = Temp::new(&format!("brand-{}", args.len()));
        let inputs = ["-f", "lavfi", "-i", "color=black:s=720x576:r=25:d=6", "-f", "lavfi", "-i", "sine=d=6", "-i", &srt.0, "-map", "0", "-map", "1"];
        ffmpeg(&[&inputs[..], args, &["-y", &to.0, "-map", "0:0", "-t", "0.1", "-f", "null"]].concat(), &[]);
        to.read()
    };
    let video = ["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-c:a", "aac"];
    let srt = dark(&[&["-map", "2", "-c:s", "srt"][..], &video, &["-f", "matroska"]].concat());
    let bare = dark(&[&video[..], &["-f", "mpegts"]].concat());
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&bare);
    demuxer.finish();
    let dvb = [&[0x59, 8][..], b"nor", &[0x10, 0, 2, 0, 3]].concat();
    let mut ts = Ts::new(&[(0x101, 0x1b, vec![]), (0x103, 6, dvb)]);
    let video = demuxer.tracks().iter().find(|t| t.codec.is_video()).unwrap().id;
    let (mut zero, mut sent) = (None, 0);
    while let Some(packet) = demuxer.next_packet() {
        if packet.track != video {
            continue;
        }
        let pts = packet.pts.unwrap();
        let begin = *zero.get_or_insert(pts);
        let due = [2 * 90_000, 4 * 90_000].iter().filter(|t| pts >= begin + **t).count();
        if due > sent {
            sent = due;
            let region = Region { id: 1, width: 360, height: 100, depth: 4, clut: 0, fill: Some(1), objects: vec![] };
            let on = [composition(2, 30, 2, &[(1, 180, 440)]), region.write(2), clut(2, 0, 4, true, &[(1, [235, 128, 128, 0])])];
            ts.pes(0x103, begin + 180_000 * due as u64, &dvb_pes(&if due == 1 { on.to_vec() } else { vec![composition(2, 30, 2, &[])] }));
        }
        ts.pes(0x101, pts, &packet.data);
    }
    let from = Temp::with("brand-bild.ts", &ts.data);
    let sup = Temp::with("brand.sup", &[pgs(true, 2), pgs(false, 4)].concat());
    let blu = Temp::new("brand-pgs.mkv");
    ffmpeg(&["-i", &from.0, "-itsoffset", "2", "-i", &sup.0, "-map", "0:v", "-map", "0:s", "-map", "1", "-c", "copy", "-y", &blu.0, "-map", "0:v", "-t", "0.1", "-f", "null"], &[]);
    let disc = Temp::new("brand-vobsub.mkv");
    ffmpeg(&["-i", &blu.0, "-map", "0:v", "-map", "0:s:1", "-c:v", "copy", "-c:s", "dvdsub", "-s:s", "720x576", "-y", &disc.0, "-map", "0:v", "-t", "0.1", "-f", "null"], &[]);
    for (name, data, number) in [("srt", &srt, 0), ("dvb", &ts.data, 0), ("pgs", &blu.read(), 1), ("vobsub", &disc.read(), 0)] {
        for (height, end) in [(576, "mp4"), (288, "ts")] {
            let to = Temp::new(&format!("brand-{name}.{end}"));
            let wanted = Pictures { burn: Some(number), height: Some(height), ..Pictures::default() };
            let status = keep(name, vec![whole(data)], &to.0, Keys::default(), Options { pictures: wanted, ..Options::default() });
            clean(name, &to.0);
            if let Ok(folder) = std::env::var("BILD_MAPP") {
                std::fs::copy(&to.0, format!("{folder}/brand-{name}.{end}")).unwrap();
            }
            let seen = ["1.5", "2.3", "3.7", "4.4"].map(|t| light(&to.0, t));
            println!("{name} till {end}: {seen:?}, {:?}", status.omitted);
            // FFmpeg writes no end in VobSub here.
            assert!(seen[0] < 30 && seen[1] > 150 && seen[2] > 150 && (seen[3] < 30 || name == "vobsub"), "{name}: {seen:?}");
            // The burned-in one is not missing, and is not there a second time.
            assert!(!status.omitted.iter().any(|o| o.to_lowercase().contains(name)), "{name}: {status:?}");
        }
    }
    let wanted = Pictures { burn: Some(7), ..Pictures::default() };
    let to = Temp::new("brand-fel.mkv");
    let status = keep("finns inte", vec![whole(&srt)], &to.0, Keys::default(), Options { pictures: wanted, ..Options::default() });
    assert_eq!(status.lacks, ["the subtitle to burn in does not exist"]);
}

/// A film that is read faster than it can be transcoded, or than anyone receives.
struct Counted(std::io::Cursor<Vec<u8>>, Arc<AtomicU64>);

impl std::io::Read for Counted {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        let count = self.0.read(out)?;
        self.1.fetch_add(count as u64, Ordering::Relaxed);
        Ok(count)
    }
}

fn is_over(status: &Status) -> bool {
    matches!(status.phase, Phase::Done | Phase::Failed)
}

#[test]
fn minnet_vaxer_inte_och_avbrott_gar_fort() {
    let rough = ["-c:v", "mpeg2video", "-qmin", "1", "-qmax", "2", "-b:v", "300M", "-maxrate", "300M", "-bufsize", "60M", "-g", "12", "-c:a", "mp2", "-f", "mpegts"];
    let data = blinking(10, "1920x1080", "25", ",noise=alls=40:allf=t", &rough);
    println!("{} MB", data.len() >> 20);
    for (name, threads, slow) in [("kodaren är långsam", 1, false), ("mottagaren är långsam", 4, true), ("avbrott direkt", 2, false)] {
        let read = Arc::new(AtomicU64::new(0));
        let source = Source::Stream(Box::new(Counted(std::io::Cursor::new(data.clone()), read.clone())));
        let options = Options { format: Some(Format::Ts), pictures: Pictures { threads: Some(threads), ..pictures(Way::H264) }, ..Options::default() };
        let goal = Goal::Flow(Box::new(move |_, _| {
            if slow {
                std::thread::sleep(Duration::from_millis(100));
            }
            true
        }));
        let job = start_as(vec![source], goal, Keys::default(), options).unwrap();
        std::thread::sleep(Duration::from_millis(if name == "avbrott direkt" { 300 } else { 4000 }));
        let taken = read.load(Ordering::Relaxed) >> 20;
        assert!(!is_over(&job.status()), "{name}: klar redan, {:?}", job.status());
        let begun = Instant::now();
        job.stop();
        while !job.is_over() {
            assert!(begun.elapsed() < Duration::from_secs(10), "{name}");
            std::thread::sleep(Duration::from_millis(2));
        }
        println!("{name}: {taken} MB läst, slut efter {:?}, {:.2} s klart", begun.elapsed(), job.status().seconds);
        // A queue of 32 MB and what is on its way.
        let waiting = taken as f64 - job.status().seconds / 10.0 * (data.len() >> 20) as f64;
        assert!(waiting < 60.0 && taken < 250, "{name}: {taken}");
        assert!(begun.elapsed() < Duration::from_millis(300), "{name}: {:?}", begun.elapsed());
    }
}

/// A broadcast that is too heavy: pictures are skipped and it is reported, and it does not get later
/// and later.
#[test]
fn direktsant_pa_en_langsam_dator() {
    const SECONDS: usize = 24;
    let args = ["-c:v", "libx264", "-preset", "ultrafast", "-b:v", "12M", "-maxrate", "12M", "-bufsize", "3M", "-g", "50", "-c:a", "aac", "-f", "mpegts"];
    let data = Arc::new(blinking(SECONDS, "1920x1080", "50", ",noise=alls=20:allf=t", &args));
    let (gone, sent) = (Arc::new(AtomicBool::new(false)), data.clone());
    let stop = gone.clone();
    let server = Server::new(move |_, s| {
        let begun = Instant::now();
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
            && live(s, &sent, 0, sent.len(), || (begun.elapsed().as_secs_f64() / SECONDS as f64).min(1.0))
            && { while !stop.load(Ordering::Relaxed) { std::thread::sleep(Duration::from_millis(20)); } false }
    });
    let to = Temp::new("bild-direkt.ts");
    let options = Options { pictures: Pictures { threads: Some(1), ..pictures(Way::H264) }, ..Options::default() };
    let begun = Instant::now();
    let job = start_as(vec![net(&server.url("/live.ts"))], Goal::File(to.0.clone()), Keys::default(), options).unwrap();
    let mut late = Vec::new();
    while begun.elapsed().as_secs_f64() < SECONDS as f64 - 0.5 {
        std::thread::sleep(Duration::from_secs(1));
        late.push(begun.elapsed().as_secs_f64() - job.status().seconds);
    }
    let status = job.status();
    println!("efter: {late:.1?}\nhoppade över {}, {:?}", status.dropped, status.notes);
    job.stop();
    wait("direkt", &job, |_| false);
    gone.store(true, Ordering::Relaxed);
    assert!(status.dropped > 0 && status.notes.iter().any(|n| n.2.contains("can't convert")), "{status:?}");
    assert!(late.iter().all(|l| *l < 6.0), "{late:?}");
    clean("direkt", &to.0);
    let lag = lag(&to.0);
    println!("bild mot ljud {lag:.0?} ms");
}

/// Damaged input may give errors, but never crash or hang.
#[test]
fn trasigt_in() {
    let hevc = ["-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=error:keyint=25", "-c:a", "ac3", "-f", "matroska"];
    let vp9 = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus", "-f", "matroska"];
    let wmv = ["-c:v", "wmv1", "-c:a", "aac", "-f", "matroska"];
    std::thread::scope(|scope| {
        for (name, args) in [("h264", PLAIN), ("mpeg2", TV), ("hevc", &hevc), ("vp9", &vp9), ("wmv", &wmv)] {
            scope.spawn(move || {
                let good = blinking(3, "320x240", "25", "", args);
                let mut random = 12345u32;
                for (round, share) in [20_000, 5_000, 1_000, 300].into_iter().enumerate() {
                    let mut data = good.clone();
                    for _ in 0..data.len() / share + 1 {
                        random = random.wrapping_mul(1_103_515_245).wrapping_add(12_345);
                        let at = (random >> 8) as usize % data.len();
                        data[at] ^= (random >> 3) as u8 | 1;
                    }
                    let end = ["mp4", "ts", "mkv", "mp4"][round];
                    let to = Temp::new(&format!("trasig-{name}-{round}.{end}"));
                    let options = Options { sound: Some(Sound::Aac), pictures: pictures(Way::H264), ..Options::default() };
                    let Ok(job) = start_as(vec![whole(&data)], Goal::File(to.0.clone()), Keys::default(), options) else { continue };
                    wait(name, &job, |_| false);
                    let status = job.finish();
                    println!("{name} {round}: {:?} {:.2} s, {:?}", status.phase, status.seconds, status.error);
                    assert!(status.error.iter().all(|e| !e.contains("internal")), "{name}: {status:?}");
                    // If the file's header is damaged the video track may be gone, and then only the sound is left.
                    if status.phase == Phase::Done && status.seconds > 0.0 && lines(&to.0).iter().any(super::is_picture) {
                        clean(name, &to.0);
                    }
                }
            });
        }
    });
}

/// The video has a format that we do not have, or whose name is damaged in the file. The sound is
/// saved, and it says why the video is not included. Before, it said nothing.
#[test]
fn bild_i_okant_format_star_i_loggen() {
    let ffv1 = blinking(3, "320x240", "25", "", &["-c:v", "ffv1", "-c:a", "aac", "-f", "matroska"]);
    let vp9 = |kind| blinking(3, "320x240", "25", "", &["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "aac", "-f", kind]);
    let renamed = |mut data: Vec<u8>, from: &[u8], to: &[u8]| {
        let at = data.windows(from.len()).position(|w| w == from).unwrap();
        data[at..at + to.len()].copy_from_slice(to);
        data
    };
    let films = [
        ("ffv1", ffv1, Some("V_FFV1")),
        ("skadat mkv", renamed(vp9("matroska"), b"V_VP9", b"V_XP9"), Some("V_XP9")),
        ("namnet borta", renamed(vp9("matroska"), b"\x86\x85V_VP9", b"\xec"), Some("V_UNKNOWN")),
        ("skadat mp4", renamed(vp9("mp4"), b"vp09", b"xp09"), Some("xp09")),
        ("bara ljud", blinking(3, "320x240", "25", "", &["-vn", "-c:a", "aac", "-f", "matroska"]), None),
        ("vp9", vp9("matroska"), None),
    ];
    for (name, data, format) in &films {
        for (way, end) in [(Pictures::default(), "mkv"), (pictures(Way::H264), "mp4")] {
            let to = Temp::new(&format!("okand-{}.{end}", name.replace(' ', "-")));
            let options = Options { sound: Some(Sound::Aac), pictures: way, ..Options::default() };
            let job = start_as(vec![whole(data)], Goal::File(to.0.clone()), Keys::default(), options).unwrap();
            wait(name, &job, |_| false);
            let status = job.finish();
            let notes: Vec<&str> = status.notes.iter().map(|n| &n.2[..]).filter(|n| n.starts_with("the picture is not included")).collect();
            println!("{name}, {end}: {:?} {:.2} s {:?}", status.phase, status.seconds, status.notes);
            assert!(status.phase == Phase::Done && status.seconds > 2.8, "{name}: {status:?}");
            let wanted: Vec<String> = format.iter().map(|f| format!("the picture is not included: {f} is not supported")).collect();
            assert_eq!(notes, wanted, "{name}");
        }
    }
}

/// The whole chain, from file to MP4, in pictures per second. BILD_MAPP is where the sources may be put.
#[test]
#[ignore = "mätning"]
fn hur_fort_det_gar() {
    let folder = std::env::var("BILD_MAPP").unwrap();
    let hevc = ["-c:v", "libx265", "-preset", "ultrafast", "-b:v", "20M", "-pix_fmt", "yuv420p10le", "-x265-params", HDR, "-c:a", "eac3", "-f", "matroska"];
    let tv = ["-c:v", "mpeg2video", "-flags", "+ildct+ilme", "-b:v", "12M", "-g", "12", "-bf", "2", "-c:a", "mp2", "-f", "mpegts"];
    for (name, seconds, size, rate, filter, args, height) in [
        ("1080i25 MPEG-2", 30, "1920x1080", "50", ",noise=alls=6:allf=t,tinterlace=interleave_top,setfield=tff", &tv[..], &[720, 1080][..]),
        ("2160p25 HEVC HDR", 12, "3840x2160", "25", ",noise=alls=6:allf=t", &hevc, &[1080]),
    ] {
        let path = format!("{folder}/{}", name.replace(' ', "-"));
        if !std::path::Path::new(&path).exists() {
            std::fs::write(&path, blinking(seconds, size, rate, filter, args)).unwrap();
        }
        let data = std::fs::read(&path).unwrap();
        for &height in height {
            for threads in [4, 8] {
                let to = Temp::new("matning.mp4");
                let options = Options { pictures: Pictures { height: Some(height), threads: Some(threads), ..pictures(Way::H264) }, ..Options::default() };
                let begun = Instant::now();
                keep(name, vec![whole(&data)], &to.0, Keys::default(), options);
                let took = begun.elapsed().as_secs_f64();
                let count = picture(&lines(&to.0)).pieces.len();
                println!("{name} till {height}p, {threads} trådar: {:.0} bilder i sekunden, {:.1} gånger verklig tid", count as f64 / took, seconds as f64 / took);
            }
        }
    }
}

#[test]
#[ignore = "mätning: hur fort en film görs om, med och utan inbränd bildtext"]
fn omkodningens_fart() {
    let sup = Temp::with("fart.sup", &(0..10).flat_map(|n| [pgs(true, 2 * n), pgs(false, 2 * n + 1)]).flatten().collect::<Vec<u8>>());
    let film = |name: &str, size: &str, codec: &[&str]| {
        let to = Temp::new(&format!("fart-{name}.mkv"));
        let picture = format!("testsrc2=size={size}:rate=24:duration=20,noise=alls=12:allf=t");
        let inputs = ["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", "sine=d=20", "-i", &sup.0, "-map", "0:v", "-map", "1:a", "-map", "2:s"];
        ffmpeg(&[&inputs[..], codec, &["-c:a", "aac", "-c:s", "copy", "-y", &to.0, "-map", "0:v", "-t", "0.1", "-f", "null"]].concat(), &[]);
        to.read()
    };
    let h264 = ["-c:v", "libx264", "-preset", "veryfast", "-b:v", "12M", "-bf", "2"];
    let hdr = ["-c:v", "libx265", "-preset", "ultrafast", "-b:v", "15M", "-pix_fmt", "yuv420p10le", "-x265-params", HDR];
    for (name, size, codec, burn, live) in [
        ("h264-1080p", "1920x1080", &h264[..], None, false),
        ("h264-1080p", "1920x1080", &h264, Some(0), false),
        ("h264-1080p", "1920x1080", &h264, Some(0), true),
        ("hdr-1080p", "1920x1080", &hdr, Some(0), false),
        ("hdr-2160p", "3840x2160", &hdr, Some(0), false),
    ] {
        let data = film(name, size, codec);
        for threads in [None, Some(4)] {
            let options = Options { pictures: Pictures { burn, height: Some(1080), live: Some(live), threads, ..pictures(Way::H264) }, ..Options::default() };
            let to = Temp::new(&format!("fart-{name}.mp4"));
            let begun = Instant::now();
            let status = keep(name, vec![whole(&data)], &to.0, Keys::default(), options);
            let took = begun.elapsed().as_secs_f64();
            println!("MÄTT {name} text {burn:?} live {live} trådar {threads:?}: 20 s film på {took:.2} s, {:.2} gånger filmens takt", 20.0 / took);
            println!("     {:?}", status.omitted);
        }
    }
}

/// The key frames must come every two seconds, but at 23.976 the boundary falls right between two
/// pictures after 22 seconds. No extra picture may be inserted there.
#[test]
fn en_jamn_film_far_inga_extra_bilder() {
    for (rate, frames) in [("24000/1001", 24000.0 / 1001.0), ("30000/1001", 30000.0 / 1001.0)] {
        let data = blinking(44, "160x90", rate, "", PLAIN);
        let to = Temp::new("jamn.mp4");
        keep(rate, vec![whole(&data)], &to.0, Keys::default(), Options { pictures: pictures(Way::H264), ..Options::default() });
        steady(rate, picture(&lines(&to.0)), frames, 0);
    }
}
