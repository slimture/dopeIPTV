//! Sound that is transcoded, WAV and VTT, several parts in a row, and what goes to the program.
use super::cenc::{BITS, KEY, KID, lock, repair};
use super::common::{Temp, ffmpeg, ffprobe, library};
use super::format::clean;
use super::server::{Server, file, respond};
use super::writer::{Flags, Ts, header, row, teletext_pes};
use super::{Keys, about, alike, film, lines, net, pictures, wait, whole};
use dopeplayer::audio::aac;
use dopeplayer::look;
use dopeplayer::player::Source;
use dopeplayer::record::{Format, Goal, Options, Phase, Sound, Status, start_as};
use std::process::Command;
use std::sync::{Arc, Mutex};

const PICTURE: &[&str] = &["-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2"];

pub fn keep(name: &str, inputs: Vec<Source>, path: &str, keys: Keys, options: Options) -> Status {
    let recording = start_as(inputs, Goal::File(path.into()), keys, options).unwrap();
    wait(name, &recording, |_| false);
    let status = recording.finish();
    assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{name}: {status:?}");
    status
}

pub fn flow(name: &str, inputs: Vec<Source>, keys: Keys, options: Options) -> (Vec<u8>, Status) {
    let all = Arc::new(Mutex::new(Vec::new()));
    let to = all.clone();
    let goal = Goal::Flow(Box::new(move |file, data| {
        assert!(file.is_none());
        to.lock().unwrap().extend_from_slice(data.unwrap());
        true
    }));
    let recording = start_as(inputs, goal, keys, options).unwrap();
    wait(name, &recording, |_| false);
    let status = recording.finish();
    assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{name}: {status:?}");
    let all = std::mem::take(&mut *all.lock().unwrap());
    assert_eq!(status.bytes, all.len() as u64, "{name}");
    (all, status)
}

pub fn mono(path: &str, rate: u32) -> Vec<f32> {
    // Like a player: the sound where the times say, counted from zero.
    let filter = format!("aresample={rate}:async=1:first_pts=0,aformat=channel_layouts=stereo,pan=mono|c0=0.5*c0+0.5*c1");
    let raw = ffmpeg(&["-copyts", "-i", path, "-map", "0:a:0", "-af", &filter, "-f", "f32le"], &[]);
    raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
}

/// This many samples later than in `a` the same sound is in `b`, and how similar it is.
/// Searches this far in each direction from `near`.
fn apart(a: &[f32], b: &[f32], near: i64, most: i64) -> (i64, f64) {
    let (from, count) = (a.len() as i64 / 3, 16_000);
    let like = |by: i64| {
        let (mut ab, mut aa, mut bb) = (0.0, 0.0, 1e-9);
        for n in from..from + count {
            let (x, y) = (f64::from(a[n as usize]), f64::from(b.get((n + by) as usize).copied().unwrap_or(0.0)));
            (ab, aa, bb) = (ab + x * y, aa + x * x, bb + y * y);
        }
        ab / (aa * bb).sqrt()
    };
    (near - most..=near + most).map(|by| (by, like(by))).max_by(|a, b| a.1.total_cmp(&b.1)).unwrap()
}

#[test]
fn ljud_som_blir_aac() {
    std::thread::scope(|scope| {
        for (n, (codec, extra)) in [
            ("ac3", &["-ac", "6"][..]), ("eac3", &["-ac", "6"]), ("mp2", &[]), ("dca", &["-strict", "-2"]), ("libopus", &[]), ("flac", &["-ar", "96000"]),
            ("libvorbis", &["-ar", "22050"]), ("pcm_s16le", &["-ac", "1"]), ("libmp3lame", &["-ar", "44100"]),
        ].into_iter().enumerate() {
            scope.spawn(move || {
                let args = [PICTURE, &["-map", "1", "-af", "lowpass=6000,volume=0.7", "-ar", "48000", "-c:a", codec], extra, &["-f", "matroska"]].concat();
                let from = Temp::with(&format!("om-{codec}-in.mkv"), &film(6, &args));
                let end = ["ts", "mp4", "mkv"][n % 3];
                let to = Temp::new(&format!("om-{codec}.{end}"));
                let options = Options { sound: Some(Sound::Aac), ..Options::default() };
                let status = keep(codec, vec![whole(&from.read())], &to.0, Keys::default(), options);
                assert!(status.omitted.is_empty() && (status.seconds - 6.0).abs() < 0.1, "{codec}: {status:?}");
                clean(codec, &to.0);
                let sound = ffprobe(&["-select_streams", "a", "-show_entries", "stream=codec_name,profile,channels,sample_rate"], &to.0);
                assert_eq!((&sound[0]["codec_name"][..], &sound[0]["channels"][..]), ("aac", "2"), "{codec}");
                // The video starts where it should relative to the sound.
                let begins = |path: &str| lines(path).iter().find(|l| l.codec == "h264").unwrap().pieces[0].pts.unwrap();
                let moved = (begins(&to.0) - begins(&from.0)) as f64 / 90_000.0;
                let (by, like) = apart(&mono(&from.0, 48_000), &mono(&to.0, 48_000), (moved * 48_000.0) as i64, 2000);
                let off = by as f64 / 48.0 - moved * 1000.0;
                println!("{codec} till {end}: {off:.2} ms fel, likhet {like:.4}, {} Hz", sound[0]["sample_rate"]);
                // Opus is not split in matroska, and FFmpeg's own encoders can be a few ms off.
                assert!(like > 0.9 && off.abs() < 3.0, "{codec}");
                assert_eq!(pictures(&from.0), pictures(&to.0), "{codec}");
            });
        }
    });
}

/// DTS, TrueHD and others to AC-3 and E-AC-3: 5.1 stays 5.1, each channel in its place
/// and equally loud, and the sound is right relative to the video.
#[test]
fn ljud_som_blir_dolby() {
    // A tone in each channel, in WAV order, and one that rises and shows the time.
    let hertz = [500, 800, 1100, 60, 1400, 1700];
    std::thread::scope(|scope| {
        for (n, (codec, channels, extra)) in [
            ("dca", 6, &["-strict", "-2"][..]), ("truehd", 6, &["-strict", "-2"]), ("flac", 6, &["-ar", "96000"]), ("aac", 2, &["-b:a", "256k"]),
            ("ac3", 6, &["-b:a", "640k"]), ("libmp3lame", 2, &["-ar", "44100"]), ("pcm_s16le", 1, &[]), ("libopus", 6, &["-b:a", "512k", "-mapping_family", "1"]),
        ].into_iter().enumerate() {
            scope.spawn(move || {
                let tones: Vec<String> = hertz[..channels].iter().map(|hz| format!("0.2*sin(2*PI*{hz}*t)+0.1*sin(2*PI*(200*t+150*t*t))")).collect();
                let layout = ["mono", "stereo", "", "", "", "5.1"][channels - 1];
                let source = format!("aevalsrc={}:s=48000:d=6:c={layout}", tones.join("|"));
                let picture = "testsrc2=s=320x180:r=25:d=6";
                let args = [&["-f", "lavfi", "-i", picture, "-f", "lavfi", "-i", &source, "-c:v", "libx264", "-g", "25", "-c:a", codec][..], extra, &["-f", "matroska"]].concat();
                let from = Temp::with(&format!("dolby-{codec}-in.mkv"), &ffmpeg(&args, &[]));
                for (enhanced, end) in [(false, ["ts", "mp4", "mkv"][n % 3]), (true, ["mp4", "mkv", "ts"][n % 3])] {
                    let (sound, wanted) = if enhanced { (Sound::Eac3, "eac3") } else { (Sound::Ac3, "ac3") };
                    let what = format!("{codec} till {wanted} i {end}");
                    let to = Temp::new(&format!("dolby-{codec}-{wanted}.{end}"));
                    let status = keep(&what, vec![whole(&from.read())], &to.0, Keys::default(), Options { sound: Some(sound), ..Options::default() });
                    assert!(status.omitted.is_empty() && (status.seconds - 6.0).abs() < 0.1, "{what}: {status:?}");
                    clean(&what, &to.0);
                    let told = &ffprobe(&["-select_streams", "a", "-show_entries", "stream=codec_name,channels,sample_rate,bit_rate"], &to.0)[0];
                    // AC-3 is already good enough, also when E-AC-3 is wanted.
                    let (wanted, count) = (if codec == "ac3" { "ac3" } else { wanted }, if channels == 6 { 6 } else { 2 });
                    assert_eq!((&told["codec_name"][..], &told["channels"][..]), (wanted, &count.to_string()[..]), "{what}");
                    let rate: usize = told["sample_rate"].parse().unwrap();
                    let samples = |path: &str, count: usize| -> Vec<Vec<f64>> {
                        let raw = ffmpeg(&["-drc_scale", "0", "-i", path, "-map", "0:a", "-ac", &count.to_string(), "-ar", "48000", "-f", "f32le"], &[]);
                        let all: Vec<f64> = raw.as_chunks().0.iter().map(|b| f64::from(f32::from_le_bytes(*b))).collect();
                        (0..count).map(|c| all.iter().skip(c).step_by(count).copied().collect()).collect()
                    };
                    let (right, ours) = (samples(&from.0, channels), samples(&to.0, count));
                    let begins = |path: &str| lines(path).iter().find(|l| l.codec == "h264").unwrap().pieces[0].pts.unwrap();
                    let moved = (begins(&to.0) - begins(&from.0)) as f64 / 90_000.0;
                    let (by, like) = apart(&mono(&from.0, 48_000), &mono(&to.0, 48_000), (moved * 48_000.0) as i64, 2000);
                    let off = by as f64 / 48.0 - moved * 1000.0;
                    // The strength of a tone, in the middle of the file.
                    let tone = |pcm: &[f64], hz: i32| {
                        let part = &pcm[48_000..48_000 * 5];
                        let turn = |n: usize| std::f64::consts::TAU * f64::from(hz) * n as f64 / 48_000.0;
                        let (c, s) = part.iter().enumerate().fold((0.0, 0.0), |(c, s), (n, v)| (c + v * turn(n).cos(), s + v * turn(n).sin()));
                        c.hypot(s) / part.len() as f64
                    };
                    let mut worst: f64 = 0.0;
                    for c in 0..count {
                        let hz = hertz[if channels == 1 { 0 } else { c }];
                        worst = worst.max((20.0 * (tone(&ours[c], hz) / tone(&right[c.min(channels - 1)], hz)).log10()).abs());
                        for (other, wrong) in hertz.into_iter().enumerate().filter(|(o, _)| channels > 1 && *o != c) {
                            assert!(tone(&ours[c], wrong) < 0.02 * tone(&ours[c], hz), "{what}: kanal {other} hörs i {c}");
                        }
                    }
                    println!("{what}: {off:.2} ms fel, likhet {like:.4}, nivån högst {worst:.2} dB fel, {rate} Hz, {} bit/s", told["bit_rate"]);
                    assert!(like > 0.98 && off.abs() < 3.0 && worst < 0.3, "{what}: {like} {off} {worst}");
                    assert_eq!(pictures(&from.0), pictures(&to.0), "{what}");
                }
            });
        }
    });
}

/// A gap in the sound must become silence, so that the rest is in the right place.
#[test]
fn hal_i_ljudet_som_gors_om() {
    let args = [PICTURE, &["-map", "1", "-af", "lowpass=6000", "-c:a", "mp2"]].concat();
    let part = |from: &str| film(3, &[&args[..], &["-output_ts_offset", from]].concat());
    // Three seconds, 0.6 missing, and three more.
    let data = super::avbrott::joined(&[part("10"), part("13.6")]);
    let (from, to) = (Temp::with("hal.ts", &data), Temp::new("hal-till.mkv"));
    keep("hål", vec![whole(&data)], &to.0, Keys::default(), Options { sound: Some(Sound::Aac), ..Options::default() });
    let sound = lines(&to.0).into_iter().find(|l| l.codec == "aac").unwrap();
    let jumps: Vec<_> = sound.pieces.windows(2).map(|w| (w[0].pts.unwrap(), w[1].pts.unwrap() - w[0].pts.unwrap())).filter(|w| (w.1 - 1920).abs() > 90).collect();
    println!("hål: {} ramar, {jumps:?}", sound.pieces.len());
    let last = sound.pieces.last().unwrap().pts.unwrap() - sound.pieces[0].pts.unwrap();
    assert!((last as f64 / 90_000.0 - 6.6).abs() < 0.1, "{last}");
    assert!(sound.pieces.windows(2).all(|w| (w[1].pts.unwrap() - w[0].pts.unwrap() - 1920).abs() <= 90));
    drop(from);
}

#[test]
fn wav_for_tal() {
    let args = [PICTURE, &["-map", "1", "-af", "lowpass=5000,volume=0.5", "-ac", "2", "-c:a", "ac3", "-b:a", "448k"]].concat();
    let film = film(10, &args);
    let (from, to) = (Temp::with("wav.ts", &film), Temp::new("wav-till.wav"));
    keep("wav", vec![whole(&film)], &to.0, Keys::default(), Options::default());
    let data = to.read();
    assert_eq!((&data[..4], u32::from_le_bytes(data[4..8].try_into().unwrap()) as usize, u32::from_le_bytes(data[40..44].try_into().unwrap()) as usize), (&b"RIFF"[..], data.len() - 8, data.len() - 44));
    let about = ffprobe(&["-show_entries", "stream=codec_name,channels,sample_rate"], &to.0);
    assert_eq!((&about[0]["codec_name"][..], &about[0]["channels"][..], &about[0]["sample_rate"][..]), ("pcm_s16le", "1", "16000"));
    let theirs = ffmpeg(&["-i", &from.0, "-map", "0:a", "-ac", "1", "-ar", "16000", "-f", "s16le"], &[]);
    let pcm = |d: &[u8]| -> Vec<f32> { d.chunks_exact(2).map(|b| f32::from(i16::from_le_bytes([b[0], b[1]])) / 32768.0).collect() };
    let (ours, right) = (pcm(&data[44..]), pcm(&theirs));
    let (by, like) = apart(&right, &ours, 0, 400);
    println!("wav: {} prov mot ffmpegs {}, {by} isär, likhet {like:.6}", ours.len(), right.len());
    assert!(ours.len().abs_diff(right.len()) < 100 && by.abs() <= 1 && like > 0.998);
}

#[test]
fn text_till_vtt() {
    let srt = "1\n00:00:01,000 --> 00:00:03,500\nHej <i>du</i>\n\n2\n00:00:04,000 --> 00:00:05,000\nTvå\nrader\n\n";
    let srt = Temp::with("till-vtt.srt", srt.as_bytes());
    let args = [&["-i", &srt.0][..], PICTURE, &["-map", "1", "-map", "2", "-map", "2", "-c:a", "aac", "-c:s:0", "srt", "-c:s:1", "ass", "-f", "matroska"]].concat();
    let film = film(6, &args);
    for text in 0..2 {
        let to = Temp::new(&format!("till-{text}.vtt"));
        keep("vtt", vec![whole(&film)], &to.0, Keys::default(), Options { text, ..Options::default() });
        let got = String::from_utf8(to.read()).unwrap();
        println!("{got}");
        assert!(got.starts_with("WEBVTT\n\n00:00:01.000 --> 00:00:03.500") && got.contains("Hej <i>du</i>") && got.contains("00:00:04.000 --> 00:00:05.000"), "{got}");
        let read = ffprobe(&["-show_packets", "-show_entries", "packet=pts_time"], &to.0);
        assert_eq!(read.len(), 2);
    }
    let to = Temp::new("till-3.vtt");
    let status = keep("ingen", vec![whole(&film)], &to.0, Keys::default(), Options { text: 5, ..Options::default() });
    assert_eq!(status.omitted, ["the text track does not exist"]);
}

/// Teletext in a broadcast, as pages that change and disappear.
#[test]
fn text_tv_till_vtt_och_hls() {
    let picture = film(8, &["-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "0"]);
    let mut demuxer = dopeplayer::demux::ts::TsDemuxer::new();
    use dopeplayer::demux::Demuxer;
    demuxer.push(&picture);
    demuxer.finish();
    let about = [&[0x56, 5][..], b"swe", &[2 << 3, 0x99]].concat();
    let mut ts = Ts::new(&[(0x101, 0x1b, vec![]), (0x103, 6, about)]);
    for n in 0.. {
        let Some(packet) = demuxer.next_packet() else { break };
        let pts = packet.pts.unwrap();
        ts.pes(0x101, pts, &packet.data);
        let flags = Flags { erase: true, subtitle: true, ..Flags::default() };
        // Seconds 1 to 3 one text, sent twice, and then nothing.
        let lines = match n {
            25 | 50 => vec![header(8, 0x99, flags, b""), row(8, 22, b"\x0d\x0b\x0bHej")],
            75 => vec![header(8, 0x99, flags, b"")],
            _ => continue,
        };
        ts.pes(0x103, pts, &teletext_pes(&[&lines[..], &[header(8, 0xff, Flags::default(), b"")]].concat()));
    }
    let to = Temp::new("text-tv.vtt");
    keep("text-tv", vec![whole(&ts.data)], &to.0, Keys::default(), Options::default());
    let got = String::from_utf8(to.read()).unwrap();
    println!("{got}");
    assert!(got.contains("00:00:01.000 --> 00:00:03.000\nHej\n") && got.matches("-->").count() == 1, "{got}");
    let (files, _) = super::hls::hls("text-tv", vec![whole(&ts.data)], Options { segment: 2.0, ..Options::default() });
    let part = |n: usize| super::hls::text(&files, &format!("text1-0000{n}.vtt"));
    let times: Vec<String> = (0..4).map(|n| part(n).lines().filter(|l| l.contains("-->")).collect::<String>()).collect();
    println!("{times:?}");
    assert!(times[0].starts_with("00:00:01.000 --> 00:00:0") && times[1].ends_with("--> 00:00:03.000") && times[2..] == ["", ""]);
}

#[test]
fn delar_i_rad_start_och_eget_format() {
    let whole_film = film(12, &[PICTURE, &["-map", "1", "-c:a", "aac"]].concat());
    // The same film in three parts, each with its own times from zero.
    let names = [0, 1, 2].map(|n| Temp::new(&format!("del-{n}.ts")));
    let pattern = names[0].0.replace("del-0", "del-%d");
    ffmpeg(&["-i", "pipe:0", "-map", "0", "-c", "copy", "-f", "segment", "-segment_time", "4", "-reset_timestamps", "1", &pattern, "-map", "0", "-t", "0.1", "-f", "null"], &whole_film);
    let parts = names.map(|n| n.read());
    let to = Temp::new("delar.ts.part");
    let options = Options { format: Some(Format::Mp4), ..Options::default() };
    let status = keep("delar", parts.iter().map(|p| whole(p)).collect(), &to.0, Keys::default(), options);
    println!("{status:?}");
    assert!(to.read()[4..].starts_with(b"ftyp") && (status.seconds - 12.0).abs() < 0.3 && status.skipped <= 6, "{status:?}");
    clean("delar", &to.0);
    let times: Vec<i64> = lines(&to.0)[0].pieces.iter().map(|p| p.dts.unwrap()).collect();
    assert!(times.windows(2).all(|w| (1800..=9900).contains(&(w[1] - w[0]))), "tiderna hoppar");
    // From a time in the film, in every form that can be seeked in.
    for end in ["ts", "mp4", "matroska"] {
        let from = Temp::new(&format!("start-{end}"));
        let film = Temp::with(&format!("start-in-{end}.ts"), &whole_film);
        ffmpeg(&["-i", &film.0, "-map", "0", "-c", "copy", "-f", if end == "ts" { "mpegts" } else { end }, "-y", &from.0, "-map", "0", "-t", "0.1", "-f", "null"], &[]);
        let to = Temp::new(&format!("start-till-{end}.ts"));
        let status = keep(end, vec![whole(&from.read())], &to.0, Keys::default(), Options { start: 7.4, ..Options::default() });
        assert!((status.seconds - 5.0).abs() < 0.15, "{end}: {status:?}");
        assert!(pictures(&film.0).ends_with(&pictures(&to.0)[..]), "{end}");
    }
    // Anything shorter cannot be seeked in: then everything is taken.
    let short = film(2, PICTURE);
    let to = Temp::new("start-kort.ts");
    let status = keep("kort", vec![whole(&short)], &to.0, Keys::default(), Options { start: 1.0, ..Options::default() });
    assert!(status.seconds > 0.9, "{status:?}");
}

/// Encrypted films and HLS become an open TS that goes to the program.
#[test]
fn ts_till_programmet() {
    let film = film(8, &[PICTURE, &["-map", "1", "-c:a", "aac"]].concat());
    let right = Temp::with("flode-facit.ts", &film);
    let (files, _) = super::hls::hls("till flöde", vec![whole(&film)], Options { segment: 2.0, ..Options::default() });
    let server = super::hls::give(files);
    let (data, _) = flow("hls", vec![net(&server.url("/master.m3u8"))], Keys::default(), Options::default());
    let to = Temp::with("flode-hls.ts", &data);
    alike("hls till ts", &right.0, &to.0);
    // The same HLS, only to see what it is and fetch a picture.
    let address = server.url("/master.m3u8");
    let seen = look::contents(net(&address), &Keys::default()).unwrap();
    println!("hls: {:?} {} s, {:?}", seen.container, seen.seconds, seen.lines.iter().map(|l| (&l.format, l.rate)).collect::<Vec<_>>());
    assert!((seen.seconds - 8.0).abs() < 0.1 && seen.lines.len() == 2 && seen.lines[0].rate == 25.0);
    for (seconds, number) in [(0.0, 0), (5.02, 125), (7.9, 197)] {
        let still = look::picture(net(&address), &Keys::default(), seconds, 0).unwrap();
        let filter = format!("select=gte(n\\,{}),scale=in_color_matrix=bt601", (number - 2i64).max(0));
        let frames = ffmpeg(&["-i", &right.0, "-map", "0:v", "-vf", &filter, "-frames:v", "5", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24"], &[]);
        let png = still.png().unwrap();
        let errors = frames.chunks(still.rgb.len()).map(|r| picture_error(&png, r)).zip((number - 2).max(0)..);
        assert_eq!(errors.max_by(|a, b| a.0.total_cmp(&b.0)).unwrap().1, number, "vid {seconds}");
    }
    let clear = Temp::new("flode-klar.mp4");
    ffmpeg(&["-i", &right.0, "-map", "0", "-c", "copy", "-bsf:a", "aac_adtstoasc", "-y", &clear.0, "-map", "0", "-t", "0.1", "-f", "null"], &[]);
    let locked = repair(&lock(&clear, "flode-last.mp4", BITS).read());
    let (data, _) = flow("clearkey", vec![whole(&locked)], Keys::parse(&format!("{KID}:{KEY}")).unwrap(), Options::default());
    let to = Temp::with("flode-last.ts", &data);
    alike("clearkey till ts", &right.0, &to.0);
    // Fragmented MP4 can be read from beginning to end without seeking.
    let (data, _) = flow("mp4", vec![whole(&film)], Keys::default(), Options { format: Some(Format::Mp4), ..Options::default() });
    let to = Temp::with("flode.mp4", &data);
    clean("mp4 i bitar", &to.0);
    assert_eq!(pictures(&to.0), pictures(&right.0));
    // Whoever wants no more may stop.
    let goal = Goal::Flow(Box::new(|_, _| false));
    let recording = start_as(vec![whole(&film)], goal, Keys::default(), Options::default()).unwrap();
    wait("nej", &recording, |_| false);
    assert_eq!(recording.finish().error.as_deref(), Some("the receiver did not want any more"));
}

/// The decoder's word for the sound that we have encoded ourselves.
#[test]
fn vart_eget_aac_avkodas() {
    let (data, _) = flow("eget", vec![whole(&film(3, &[PICTURE, &["-map", "1", "-c:a", "mp2"]].concat()))], Keys::default(), Options { sound: Some(Sound::Fit), format: Some(Format::Mp4), ..Options::default() });
    // MP2 fits in MP4, so nothing is transcoded here.
    let to = Temp::with("fit.mp4", &data);
    assert_eq!(about(&lines(&to.0)).iter().map(|l| l.0).collect::<Vec<_>>(), ["h264", "mp3"]); // This is what ffprobe calls all MPEG sound in MP4.
    let mut decoder = aac::Decoder::new(aac::Framing::Adts);
    let mut encoder = aac::Encoder::new(48_000, 2, 192_000).unwrap();
    encoder.push(&vec![0.25; 48_000]);
    while let Some(frame) = encoder.next_frame(true) {
        decoder.push(&encoder.header(&frame));
        decoder.push(&frame);
    }
    assert!(std::iter::from_fn(|| decoder.next_frame(true)).count() >= 20 && decoder.damaged == 0);
}

fn picture_error(png: &[u8], right: &[u8]) -> f64 {
    let rgb = ffmpeg(&["-f", "png_pipe", "-i", "pipe:0", "-f", "rawvideo", "-pix_fmt", "rgb24"], png);
    assert_eq!(rgb.len(), right.len());
    let sum: f64 = rgb.iter().zip(right).map(|(a, b)| (f64::from(*a) - f64::from(*b)).powi(2)).sum();
    10.0 * (255.0 * 255.0 / (sum / rgb.len() as f64)).log10()
}

#[test]
fn vad_filen_innehaller_och_en_bild() {
    let hevc = ["-map", "0", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none:keyint=50"];
    for (name, args, wanted) in [
        ("mpegts", [PICTURE, &["-map", "1", "-map", "1", "-c:a:0", "ac3", "-ac:a:0", "6", "-c:a:1", "aac", "-metadata:s:a:0", "language=swe"]].concat(), ("MPEG-TS", "avc1.", "ac-3", 6)),
        ("mp4", [&hevc[..], &["-map", "1", "-c:a", "aac", "-ar", "44100", "-tag:v", "hvc1"]].concat(), ("MP4", "hvc1.", "mp4a.40.2", 1)),
        ("matroska", [PICTURE, &["-map", "1", "-c:a", "libopus", "-ac", "2"]].concat(), ("Matroska", "avc1.", "opus", 2)),
    ] {
        let film = film(12, &[&args[..], &["-f", name]].concat());
        let from = Temp::with(&format!("titta-{name}"), &film);
        let begun = std::time::Instant::now();
        let seen = look::contents(whole(&film), &Keys::default()).unwrap();
        println!("{name}: {:?} {seen:?}", begun.elapsed());
        let (picture, sound) = (&seen.lines[0], &seen.lines[1]);
        let video = picture.video.unwrap();
        assert!((seen.seconds - 12.0).abs() < 0.1, "{name}: {}", seen.seconds);
        assert_eq!((seen.container, video.width, video.height, picture.rate), (Some(wanted.0), 320, 240, 25.0), "{name}");
        assert!(picture.format.as_deref().unwrap().starts_with(wanted.1) && sound.format.as_deref().unwrap_or("") == wanted.2, "{name}");
        assert_eq!(sound.audio.unwrap().channels, wanted.3, "{name}");
        // The start of the file is the first thing heard or seen.
        let begins = |of: &str| -> Vec<f64> { ffprobe(&["-show_entries", of], &from.0).iter().filter_map(|s| s.get("start_time")?.parse().ok()).collect() };
        let starts = begins("stream=start_time");
        let late = starts[0] - starts.iter().copied().fold(f64::MAX, f64::min);
        for (seconds, width) in [(0.0, 0), (5.0, 0), (7.52, 160), (11.9, 160)] {
            let begun = std::time::Instant::now();
            let still = look::picture(whole(&film), &Keys::default(), seconds, width).unwrap();
            let took = begun.elapsed();
            let number = ((seconds - late).max(0.0) * 25.0 + 0.03).floor() as i64;
            let first = (number - 2).max(0);
            let filter = format!("select=gte(n\\,{first}),scale={}:-2:flags=area:in_color_matrix=bt601", if width == 0 { 320 } else { width });
            let right = ffmpeg(&["-i", &from.0, "-map", "0:v", "-vf", &filter, "-frames:v", "5", "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24"], &[]);
            let png = still.png().unwrap();
            let errors = right.chunks(still.rgb.len()).map(|r| picture_error(&png, r));
            let (error, at) = errors.zip(first..).max_by(|a, b| a.0.total_cmp(&b.0)).unwrap();
            println!("{name} vid {seconds}: {}x{}, {error:.1} dB, {took:?}", still.width, still.height);
            assert!(at == number && error > 23.0, "{name} vid {seconds}: bild {at} i stället för {number}");
        }
    }
    // More than one line of garbage is not a film.
    assert!(look::contents(whole(&[7; 100_000]), &Keys::default()).is_err() && look::picture(whole(&[7; 100_000]), &Keys::default(), 1.0, 0).is_err());
    // Only sound, and a length that is computed.
    let sound = ffmpeg(&["-f", "lavfi", "-i", "sine=duration=5", "-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3"], &[]);
    println!("mp3: {:?}", look::contents(whole(&sound), &Keys::default()).unwrap());
}

const PROGRAM: &str = r#"
#include "dopeplayer.h"
#include <assert.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

struct both { FILE *in, *out; int files, lists, removed; };

static int64_t from(void *user, uint8_t *data, size_t size) {
    return (int64_t)fread(data, 1, size, ((struct both *)user)->in);
}
static int32_t to(void *user, const char *name, const uint8_t *data, size_t size) {
    struct both *b = user;
    if (!name) return fwrite(data, 1, size, b->out) != size;
    if (!data) b->removed++;
    else if (strstr(name, ".m3u8")) b->lists++;
    else b->files++;
    return 0;
}
static dope_recording end(dope_player *p) {
    dope_recording r;
    char text[300];
    do { usleep(5000); dope_get_recording(p, &r, sizeof r); } while (r.state == 1 || r.state == 2);
    dope_record_error(p, text, sizeof text);
    printf("state %d, %.2f s, %lld bytes, %s\n", r.state, r.seconds, (long long)r.bytes, text);
    return r;
}

int main(int argc, char **argv) {
    assert(argc == 4);
    dope_player *p = dope_new("null");
    struct both b = { fopen(argv[1], "rb"), fopen(argv[2], "wb"), 0, 0, 0 };
    dope_job job = { .read = from, .write = to, .user = &b };
    assert(dope_set(p, "record-format", "ogg") == -1 && dope_set(p, "record-window", "2") == -1 && dope_set(p, "record-segment-most", "61") == -1 && dope_set(p, "record-segment-most", "0") == 0 && dope_set(p, "record-x", "") == -1);
    assert(dope_set(p, "record-format", "ts") == 0 && dope_set(p, "record-audio", "eac3") == 0 && dope_set(p, "record-audio-bitrate", "640000") == 0 && dope_set(p, "record-audio", "aac") == 0 && dope_set(p, "record-audio-bitrate", "128000") == 0);
    assert(dope_record_job(p, &job, sizeof job) == 0);
    dope_recording first = end(p);
    assert(first.state == 3 && first.started >= 0 && first.started < 0.05 && first.missing == 0 && first.reason == 0);
    /* A program that was built earlier gets the old part and nothing more. */
    dope_recording old;
    memset(&old, 7, sizeof old);
    dope_get_recording(p, &old, offsetof(dope_recording, started));
    assert(old.state == 3 && ((char *)&old.started)[0] == 7);
    fclose(b.out);

    /* HLS with a window, from two files. */
    const char *two[] = { argv[1], argv[1] };
    dope_job next = { .addresses = two, .count = 2, .write = to, .user = &b };
    assert(dope_set(p, "record-format", "hls") == 0 && dope_set(p, "record-segment", "1") == 0 && dope_set(p, "record-window", "3") == 0);
    assert(dope_record_job(p, &next, sizeof next) == 0);
    dope_recording r = end(p);
    printf("%d filer, %d listor, %d borta\n", b.files, b.lists, b.removed);
    assert(r.state == 3 && r.seconds > 15 && b.files >= 16 && b.removed >= 6);

    /* Errors in the job. */
    dope_job wrong = { .addresses = two, .count = 2 };
    assert(dope_record_job(p, &wrong, sizeof wrong) == -1 && dope_record_job(p, NULL, sizeof wrong) == -1 && dope_record_job(p, &next, 8) == -1);
    wrong.write = to; wrong.path = argv[3];
    assert(dope_record_job(p, &wrong, sizeof wrong) == -1);
    dope_job playing = { .write = to, .user = &b };
    assert(dope_record_job(p, &playing, sizeof playing) == -1);

    dope_contents about;
    dope_content tracks[8];
    assert(dope_look(p, argv[1], &about, sizeof about, tracks, sizeof tracks[0], 8) == 0);
    printf("%s, %.2f s, %d spår, %s %s %dx%d %.2f, %s %d Hz\n", about.container, about.seconds, about.count, tracks[0].codec, tracks[0].format,
           tracks[0].width, tracks[0].height, tracks[0].rate, tracks[1].codec, tracks[1].sample_rate);
    assert(about.count == 2 && about.seconds > 7.9 && about.seconds < 8.1 && tracks[0].kind == 0 && tracks[0].rate == 25 && tracks[1].kind == DOPE_AUDIO);
    assert(tracks[0].audio_number == -1 && tracks[1].audio_number == 0 && tracks[1].layer == 0 && about.reason == 0);
    assert(dope_look(p, "/finns/inte", &about, sizeof about, NULL, 0, 0) == -1 && about.error[0] && about.reason == DOPE_REASON_FILE);
    dope_job full = { .addresses = two, .count = 1, .path = "/finns/inte/heller.ts" };
    assert(dope_set(p, "record-format", "ts") == 0 && dope_record_job(p, &full, sizeof full) == -1);
    dope_get_recording(p, &r, sizeof r);
    assert(r.reason == DOPE_REASON_DISK);
    size_t size;
    uint8_t *png = dope_picture(p, argv[1], 4, 160, &size);
    assert(png && size > 1000 && !memcmp(png, "\x89PNG", 4));
    dope_still_free(png, size);
    assert(!dope_picture(p, "/finns/inte", 4, 160, &size) && size == 0);
    dope_free(p);
    puts("klart");
    return 0;
}
"#;

const PYTHON: &str = r#"
import sys
sys.path.insert(0, sys.argv[1])
import dopeplayer
p = dopeplayer.Player("null")
source, address = sys.argv[2], sys.argv[3]
about, tracks = p.look(address)
assert about.container == b"MPEG-TS" and [t.kind for t in tracks] == [0, 1], (about.container, len(tracks))
assert p.picture(address, 2, 100)[:4] == b"\x89PNG"
file, parts = open(source, "rb"), []
p.set("record-format", "wav")
assert p.convert(file.read, lambda name, data: parts.append(data))
assert p.converted().state == 3
assert b"".join(parts)[:4] == b"RIFF" and abs(sum(map(len, parts)) - 8 * 32000) < 5000, sum(map(len, parts))
files = {}
def keep(name, data):
    if data is None: del files[name]
    else: files[name] = data
p.set("record-format", "hls")
assert p.convert(address, keep), p.record_error
assert abs(p.converted().started) < 0.05
assert "master.m3u8" in files and b"ENDLIST" in files["main.m3u8"], files.keys()
def broken(name, data): raise KeyError("nej")
assert p.convert([source, source], broken)
try: p.converted()
except KeyError: pass
else: assert False
assert tracks[1].audio_number == 0 and tracks[1].layer == 0
assert p.convert(address.replace("a.ts", "borta.ts"), keep)
try: p.converted()
except OSError as error: assert error.reason == 4 and "404" in str(error) and "127" not in str(error), error
else: assert False
p.close()
print("klart")
"#;

fn run(command: &mut Command) {
    let output = command.output().unwrap();
    let text = String::from_utf8_lossy(&[output.stdout, output.stderr].concat()).into_owned();
    assert!(output.status.success() && text.contains("klart"), "{text}");
    print!("{text}");
}

#[test]
#[cfg_attr(windows, ignore = "programmen körs av Linux under wine, och laddar ingen dll")]
fn jobb_fran_c_och_python() {
    let film = film(8, &[PICTURE, &["-map", "1", "-c:a", "ac3"]].concat());
    let from = Temp::with("jobb.ts", &film);
    let server = Server::new(move |r, s| if r.path == "/a.ts" { file(r, s, &film) } else { respond(s, "404 Not Found", "", b"") });
    let (source, program, to) = (Temp::with("jobb.c", PROGRAM.as_bytes()), Temp::new("jobb-c"), Temp::new("jobb-ut.ts"));
    let (library, root) = (library(), env!("CARGO_MANIFEST_DIR"));
    let built = Command::new("cc")
        .args(["-std=c11", "-D_DEFAULT_SOURCE", "-Wall", "-Wextra", "-Werror", "-I", &format!("{root}/include"), "-o", &program.0, &source.0])
        .arg(&library)
        .status()
        .unwrap();
    assert!(built.success());
    run(Command::new(&program.0).args([&from.0, &to.0, "/finns/inte.ts"]).env("LD_LIBRARY_PATH", library.parent().unwrap()));
    clean("jobb", &to.0);
    assert_eq!(about(&lines(&to.0)).iter().map(|l| l.0).collect::<Vec<_>>(), ["h264", "aac"]);
    run(Command::new("python3").args(["-c", PYTHON, &format!("{root}/python"), &from.0, &server.url("/a.ts")]).env("DOPEPLAYER_LIB", &library));
}
