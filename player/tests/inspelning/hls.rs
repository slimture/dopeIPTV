//! What we write as HLS, read by ffmpeg and by our own reader.
use super::common::{Temp, ffmpeg, ffprobe};
use super::server::{Server, file, respond};
use super::{Keys, alike, film, lines, net, pictures, whole};
use dopeplayer::record::{Format, Goal, Options, Phase, Pictures, Sound, Status, Way, start_as};
use dopeplayer::player::Source;
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

pub type Files = HashMap<String, Vec<u8>>;

/// Everything in memory, as it looks when it is done. The playlists are checked every time.
pub fn hls(name: &str, inputs: Vec<Source>, options: Options) -> (Files, Status) {
    let files = Arc::new(Mutex::new(Files::new()));
    let (all, title) = (files.clone(), name.to_owned());
    let mut targets = HashMap::new();
    let goal = Goal::Flow(Box::new(move |name, data| {
        let mut all = all.lock().unwrap();
        let name = name.unwrap().to_owned();
        let Some(data) = data else { return all.remove(&name).is_some() };
        if name.ends_with(".m3u8") {
            whole_list(&title, &name, std::str::from_utf8(data).unwrap(), &all, &mut targets);
        }
        all.insert(name, data.to_vec());
        true
    }));
    let options = Options { format: Some(Format::Hls), ..options };
    let status = start_as(inputs, goal, Keys::default(), options).unwrap();
    super::wait(name, &status, |_| false);
    let status = status.finish();
    assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{name}: {status:?}");
    let files = std::mem::take(&mut *files.lock().unwrap());
    (files, status)
}

/// Everything the playlist points to must exist, and the promises must be kept.
fn whole_list(title: &str, name: &str, text: &str, all: &Files, targets: &mut HashMap<String, u64>) {
    let mut target = 0;
    for line in text.lines() {
        if let Some(t) = line.strip_prefix("#EXT-X-TARGETDURATION:") {
            target = t.parse().unwrap();
            assert_eq!(*targets.entry(name.into()).or_insert(target), target, "{title}: {name} ändrar sitt löfte");
        }
        if let Some(t) = line.strip_prefix("#EXTINF:") {
            let long: f64 = t.trim_end_matches(',').parse().unwrap();
            assert!(long.round() as u64 <= target, "{title}: {name}: {long} är mer än {target}");
        }
        let quoted = line.split("URI=\"").nth(1).and_then(|u| u.split('"').next());
        if let Some(uri) = quoted.or(Some(line).filter(|l| !l.is_empty() && !l.starts_with('#'))) {
            assert!(all.contains_key(uri), "{title}: {name} pekar på {uri} som inte finns");
        }
    }
}

/// In a folder of its own, for ffmpeg.
pub struct Folder(pub String);

impl Folder {
    pub fn new(name: &str, files: &Files) -> Self {
        let path = format!("{}/hls-{}-{}", env!("CARGO_TARGET_TMPDIR"), std::process::id(), name.replace(' ', "-"));
        std::fs::create_dir_all(&path).unwrap();
        files.iter().for_each(|(name, data)| std::fs::write(format!("{path}/{name}"), data).unwrap());
        Self(path)
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

pub fn text(files: &Files, name: &str) -> String {
    String::from_utf8(files.get(name).unwrap_or_else(|| panic!("{name} saknas: {:?}", files.keys())).clone()).unwrap()
}

const PICTURE: &[&str] = &["-map", "0", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2"];

#[test]
fn hls_ar_orord() {
    let hevc = ["-map", "0", "-map", "1", "-c:v", "libx265", "-x265-params", "log-level=none:keyint=25:bframes=3", "-preset", "ultrafast"];
    let h264 = [PICTURE, &["-map", "1"]].concat();
    std::thread::scope(|scope| {
        for (name, args) in [
            ("aac", [&h264[..], &["-c:a", "aac"]].concat()),
            ("ac3", [&h264[..], &["-c:a", "ac3"]].concat()),
            ("hevc eac3", [&hevc[..], &["-c:a", "eac3"]].concat()),
            ("mp4", [&h264[..], &["-c:a", "aac", "-f", "mp4"]].concat()),
            ("mkv", [&h264[..], &["-c:a", "ac3", "-f", "matroska"]].concat()),
        ] {
            scope.spawn(move || {
                let film = film(9, &args);
                let plain = Temp::with(&format!("hls-in-{}", name.replace(' ', "-")), &film);
                let facit = Temp::with(&format!("facit-hls-{}.ts", name.replace(' ', "-")), &ffmpeg(&["-i", &plain.0, "-map", "0", "-c", "copy", "-f", "mpegts"], &[]));
                let (files, status) = hls(name, vec![whole(&film)], Options { segment: 2.0, ..Options::default() });
                assert!((status.seconds - 9.0).abs() < 0.1 && status.omitted.is_empty(), "{name}: {status:?}");
                let (master, list) = (text(&files, "master.m3u8"), text(&files, "main.m3u8"));
                println!("{name}:\n{master}{list}");
                assert_eq!(list.matches("#EXTINF:2.00000").count(), 4, "{name}");
                assert!(list.ends_with("#EXT-X-ENDLIST\n") && list.contains("PLAYLIST-TYPE:VOD") && master.contains("FRAME-RATE=25.000"));
                let folder = Folder::new(name, &files);
                assert_eq!(pictures(&facit.0), pictures(&format!("{}/master.m3u8", folder.0)), "{name}");
                // The sound untouched, according to ffmpeg.
                let (right, ours) = (lines(&facit.0), lines(&format!("{}/main.m3u8", folder.0)));
                let hash = |lines: &[super::Line]| -> Vec<String> { lines[1].pieces.iter().map(|p| p.hash.clone()).collect() };
                let (right, ours) = (hash(&right), hash(&ours));
                if name.contains("ac3") || name == "mkv" {
                    assert!(right.ends_with(&ours) && right.len() - ours.len() <= 1, "{name}: {} {}", right.len(), ours.len());
                }
                // And through our own reader, with the times.
                let server = give(files);
                let to = Temp::new(&format!("ur-hls-{}.ts", name.replace(' ', "-")));
                let status = super::all(name, net(&server.url("/master.m3u8")), Keys::default(), &to.0);
                assert_eq!((status.joined, status.skipped), (0, 0), "{name}");
                alike(name, &facit.0, &to.0);
            });
        }
    });
}

pub fn give(files: Files) -> Server {
    Server::new(move |r, s| match files.get(r.path.trim_start_matches('/')) {
        Some(data) => file(r, s, data),
        None => respond(s, "404 Not Found", "", b""),
    })
}

/// If the conversion starts in the middle of the film the text already visible there must be included
/// from zero.
#[test]
fn texten_som_redan_syns_ar_med() {
    // Key frames every second: from 5.5 it starts at 5.0. The first text has ended by then.
    let srt = "1\n00:00:01,000 --> 00:00:04,900\nBorta\n\n2\n00:00:04,500 --> 00:00:06,500\nSyns\n\n3\n00:00:07,000 --> 00:00:08,000\nSedan\n\n";
    let srt = Temp::with("hls-mitt-i.srt", srt.as_bytes());
    for (kind, codec) in [("matroska", "srt"), ("matroska", "ass"), ("mp4", "mov_text")] {
        let film = film(9, &[&["-i", &srt.0], PICTURE, &["-map", "1", "-map", "2", "-c:a", "aac", "-c:s", codec, "-f", kind]].concat());
        // To a file and not a pipe, so that the index is included.
        let (plain, whole_film) = (Temp::with(&format!("mitt-i-rör-{kind}-{codec}"), &film), Temp::new(&format!("mitt-i-fil-{kind}-{codec}")));
        ffmpeg(&["-i", &plain.0, "-map", "0", "-c", "copy", "-f", kind, "-y", &whole_film.0, "-map", "0:v", "-t", "0.1", "-f", "null"], &[]);
        let film = whole_film.read();
        let options = || Options { segment: 2.0, start: 5.5, ..Options::default() };
        let (files, _) = hls("mitt i", vec![whole(&film)], options());
        let first = text(&files, "text1-00000.vtt");
        println!("{kind} {codec}:\n{first}");
        assert!(first.contains("00:00:00.000 --> 00:00:01.500\nSyns\n") && !first.contains("Borta"), "{kind} {codec}: {first}");
        assert!(text(&files, "text1-00001.vtt").contains("00:00:02.000 --> 00:00:03.000\nSedan\n"), "{kind} {codec}");
        // The same in a film, where the text has a length that must be shortened.
        let to = Temp::new(&format!("mitt-i-{kind}-{codec}.mkv"));
        super::utgang::keep("mitt i", vec![whole(&film)], &to.0, Keys::default(), Options { format: Some(Format::Mkv), ..options() });
        let got = String::from_utf8(ffmpeg(&["-i", &to.0, "-map", "0:s", "-f", "srt"], &[])).unwrap();
        println!("{got}");
        assert!(got.contains("00:00:00,000 --> 00:00:01,500") && got.contains("Syns") && !got.contains("Borta"), "{kind} {codec}: {got}");
    }
}

const TEXT: &str = "1\n00:00:01,000 --> 00:00:03,500\nHej <i>du</i> & jag\n\n2\n00:00:05,000 --> 00:00:06,000\nTvå\nrader\n\n";

#[test]
fn hls_med_flera_ljud_och_text() {
    let srt = Temp::with("hls-text.srt", TEXT.as_bytes());
    let args = [PICTURE, &["-map", "1", "-map", "1", "-map", "2", "-c:a:0", "mp2", "-c:a:1", "aac", "-c:s", "srt", "-metadata:s:a:0", "language=swe",
        "-metadata:s:a:1", "language=eng", "-metadata:s:s:0", "language=swe", "-f", "matroska"]].concat();
    let film = film(8, &[&["-i", &srt.0], &args[..]].concat());
    let (files, status) = hls("flera", vec![whole(&film)], Options { segment: 2.0, ..Options::default() });
    assert!(status.omitted.is_empty(), "{status:?}");
    let master = text(&files, "master.m3u8");
    println!("{master}{}{}", text(&files, "text1.m3u8"), text(&files, "text1-00000.vtt"));
    for wanted in ["CODECS=\"avc1.", ",mp4a.40.2\"", "AUDIO=\"audio\"", "SUBTITLES=\"text\"", "LANGUAGE=\"swe\"", "LANGUAGE=\"eng\"", "RESOLUTION=320x240", "VIDEO-RANGE=SDR"] {
        assert!(master.contains(wanted), "{wanted}");
    }
    // The text is in each segment where it is visible, with the same times.
    let both = "00:00:01.000 --> 00:00:03.500\nHej <i>du</i> &amp; jag\n";
    assert!(["text1-00000.vtt", "text1-00001.vtt"].iter().all(|n| text(&files, n).contains(both)));
    assert!(text(&files, "text1-00002.vtt").contains("00:00:05.000 --> 00:00:06.000\nTvå\nrader\n") && !text(&files, "text1-00003.vtt").contains("-->"));
    let folder = Folder::new("flera", &files);
    let streams = lines(&format!("{}/master.m3u8", folder.0));
    let names: Vec<&str> = streams.iter().map(|l| &l.codec[..]).collect();
    assert_eq!(names.iter().filter(|n| **n == "aac").count(), 2, "{names:?}");
    // MP2 became AAC, and is heard at the same time: the same noise in both sounds.
    let pcm = |list: &str| -> Vec<f32> {
        let raw = ffmpeg(&["-i", &format!("{}/{list}", folder.0), "-map", "0:a", "-ac", "1", "-ar", "48000", "-f", "f32le"], &[]);
        raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect()
    };
    let (one, two) = (pcm("audio1.m3u8"), pcm("audio2.m3u8"));
    let begins = |list: &str| lines(&format!("{}/{list}", folder.0))[0].pieces[0].pts.unwrap();
    let apart = ((begins("audio2.m3u8") - begins("audio1.m3u8")) as f64 * 48.0 / 90.0).round() as i64;
    let match_at = |by: i64| -> f64 {
        let (from, count) = (100_000i64, 20_000i64);
        let (mut ab, mut aa, mut bb) = (0.0, 0.0, 0.0);
        for n in from..from + count {
            let (a, b) = (f64::from(one[(n + apart + by) as usize]), f64::from(two[n as usize]));
            (ab, aa, bb) = (ab + a * b, aa + a * a, bb + b * b);
        }
        ab / (aa * bb).sqrt()
    };
    let best = (-2000..2000).map(|by| (match_at(by), by)).max_by(|a, b| a.0.total_cmp(&b.0)).unwrap();
    println!("ljuden ligger {} prov isär, likhet {:.3}", best.1, best.0);
    assert!(best.0 > 0.8 && best.1.abs() <= 48, "{best:?}");
}

/// A broadcast that changes picture size and sound midway, with a sliding playlist.
#[test]
fn hls_sandning_som_byter_form() {
    let part = |size: &str, codec: &str| {
        let picture = format!("testsrc2=size={size}:rate=25:duration=9");
        ffmpeg(&["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", "sine=duration=9:sample_rate=48000", "-c:v", "libx264", "-preset", "veryfast", "-g", "25",
            "-c:a", codec, "-ac", "2", "-f", "mpegts"], &[])
    };
    let (one, two) = (part("320x240", "aac"), part("640x360", "aac"));
    let options = || Options { segment: 2.0, window: 3, ..Options::default() };
    let (files, status) = hls("byter", vec![whole(&one), whole(&two), whole(&one)], options());
    let list = text(&files, "main.m3u8");
    println!("{list}{status:?}");
    assert!((status.seconds - 27.0).abs() < 0.2, "{status:?}");
    assert_eq!(list.matches("#EXTINF").count(), 3);
    assert!(list.contains("#EXT-X-DISCONTINUITY-SEQUENCE:") && list.contains("#EXT-X-MEDIA-SEQUENCE:") && !list.contains("PLAYLIST-TYPE"));
    assert!(files.keys().filter(|n| n.ends_with(".m4s")).count() <= 8, "{:?}", files.keys());
    // With everything kept all of it can be played, and every picture is included.
    let (files, _) = hls("byter allt", vec![whole(&one), whole(&two), whole(&one)], Options { window: 0, ..options() });
    let folder = Folder::new("byter", &files);
    assert_eq!(text(&files, "main.m3u8").matches("#EXT-X-DISCONTINUITY\n").count(), 2);
    let count = lines(&format!("{}/main.m3u8", folder.0)).iter().find(|l| l.codec == "h264").unwrap().pieces.len();
    assert_eq!(count, 3 * 225);
    let server = give(files);
    let to = Temp::new("byter.ts");
    let status = super::all("byter", net(&server.url("/master.m3u8")), Keys::default(), &to.0);
    assert!((status.seconds - 27.0).abs() < 0.2, "{status:?}");
    assert_eq!(pictures(&to.0).len(), 3 * 225);
}

/// To files in a folder, with a name that may not be written as it is in a playlist.
#[test]
fn hls_i_filer() {
    let film = film(5, &[PICTURE, &["-map", "1", "-c:a", "mp2"]].concat());
    let folder = Folder::new("filer", &Files::new());
    let path = format!("{}/Å 1%.m3u8", folder.0);
    let recording = start_as(vec![whole(&film)], Goal::File(path.clone()), Keys::default(), Options { segment: 2.0, ..Options::default() }).unwrap();
    super::wait("filer", &recording, |_| false);
    let status = recording.finish();
    assert_eq!(status.phase, Phase::Done, "{status:?}");
    let names: Vec<String> = std::fs::read_dir(&folder.0).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
    println!("{names:?}\n{}", std::fs::read_to_string(&path).unwrap());
    assert!(names.contains(&"Å 1%-main-00000.m4s".to_owned()) && names.iter().all(|n| !n.ends_with(".tmp")));
    // The way a browser fetches them.
    let read = |n: &String| (n.bytes().map(|b| if b.is_ascii_alphanumeric() || b"-.".contains(&b) { char::from(b).to_string() } else { format!("%{b:02X}") }).collect(), std::fs::read(format!("{}/{n}", folder.0)).unwrap());
    let server = give(names.iter().map(read).collect());
    let address = server.url("/%C3%85%201%25.m3u8");
    let streams = ffprobe(&["-show_entries", "stream=codec_name,profile,sample_rate,channels"], &address);
    assert!(streams.iter().any(|s| s.get("codec_name").is_some_and(|c| c == "aac") && s["channels"] == "2"), "{streams:?}");
    assert_eq!(pictures(&address).len(), 125);
    assert_eq!(start_as(vec![whole(&film)], Goal::File(path), Keys::default(), Options::default()).err().as_deref(), Some("the file already exists"));
}

/// DTS in 5.1 to E-AC-3: the master playlist says what it is, and there are six channels.
#[test]
fn hls_med_dolby() {
    let film = film(6, &[PICTURE, &["-map", "1", "-ac", "6", "-c:a", "dca", "-strict", "-2", "-f", "matroska"]].concat());
    for (sound, codec, name) in [(Sound::Eac3, "ec-3", "eac3"), (Sound::Ac3, "ac-3", "ac3")] {
        let (files, status) = hls(name, vec![whole(&film)], Options { sound: Some(sound), segment: 2.0, ..Options::default() });
        assert!(status.omitted.is_empty(), "{status:?}");
        let master = text(&files, "master.m3u8");
        assert!(master.contains(&format!(",{codec}\"")), "{master}");
        let folder = Folder::new(&format!("dolby-{name}"), &files);
        let told = ffprobe(&["-select_streams", "a", "-show_entries", "stream=codec_name,channels"], &format!("{}/master.m3u8", folder.0));
        assert_eq!((&told[0]["codec_name"][..], &told[0]["channels"][..]), (name, "6"));
    }
}

/// Matroska counts in whole milliseconds, so at 23.976 the pictures are 41 and 42 long.
#[test]
fn takten_i_listan_ar_filmens() {
    for (rate, right) in [("24000/1001", "23.976"), ("30000/1001", "29.970"), ("50", "50.000"), ("60000/1001", "59.940")] {
        let picture = format!("testsrc2=size=160x90:rate={rate}:duration=5");
        let data = ffmpeg(&["-f", "lavfi", "-i", &picture, "-c:v", "libx264", "-preset", "veryfast", "-g", "24", "-bf", "2", "-f", "matroska"], &[]);
        let (files, _) = hls(rate, vec![whole(&data)], Options { segment: 2.0, ..Options::default() });
        let master = text(&files, "master.m3u8");
        assert!(master.contains(&format!("FRAME-RATE={right}")), "{rate}: {master}");
    }
}

/// With a hard limit no segment is longer, wherever the key frames are, and nothing is lost.
#[test]
fn ingen_bit_ar_langre_an_gransen() {
    let long = ["-map", "0", "-map", "1", "-c:v", "libx264", "-preset", "veryfast", "-g", "250", "-keyint_min", "250", "-sc_threshold", "0", "-bf", "3", "-c:a", "aac"];
    let hevc = ["-map", "0", "-map", "1", "-c:v", "libx265", "-x265-params", "log-level=none:keyint=250:min-keyint=250:scenecut=0:bframes=3", "-preset", "ultrafast", "-c:a", "ac3"];
    let often = [PICTURE, &["-map", "1", "-c:a", "aac"]].concat();
    let sound = ["-map", "1", "-c:a", "aac"];
    let h264 = || Pictures { way: Some(Way::H264), ..Pictures::default() };
    let same = Pictures::default;
    std::thread::scope(|scope| {
        for (name, args, rate, segment, most, target, pictures_how) in [
            ("glest", &long[..], "25", 6.0, 2.5, 3, same()),
            ("glest, två sekunder", &long, "25", 2.0, 2.0, 2, same()),
            ("glest, en halv", &long, "25", 6.0, 0.5, 1, same()),
            ("glest, 23,976", &long, "24000/1001", 6.0, 2.0, 2, same()),
            ("hevc", &hevc, "50", 6.0, 3.0, 3, same()),
            ("tätt", &often, "25", 2.0, 2.5, 3, same()),
            ("bara ljud", &sound, "25", 6.0, 2.0, 2, same()),
            ("omgjord", &long, "24000/1001", 6.0, 2.0, 2, h264()),
        ] {
            scope.spawn(move || {
                let film = film(12, &[&["-r", rate], args, &["-f", "matroska"]].concat());
                let remade = pictures_how.way.is_some();
                let (files, status) = hls(name, vec![whole(&film)], Options { segment, most: Some(most), pictures: pictures_how, ..Options::default() });
                let first = if name == "bara ljud" { "audio1" } else { "main" };
                let list = text(&files, &format!("{first}.m3u8"));
                let long: Vec<f64> = list.lines().filter_map(|l| l.strip_prefix("#EXTINF:")?.trim_end_matches(',').parse().ok()).collect();
                println!("{name}: {long:?}");
                assert!(list.contains(&format!("TARGETDURATION:{target}\n")) && !text(&files, "master.m3u8").contains("INDEPENDENT"), "{name}: {list}");
                // One millisecond is the rounding in Matroska. The last one may get a little more sound.
                assert!(long[..long.len() - 1].iter().all(|&s| s <= most + 0.0011) && long[long.len() - 1] <= most + 0.1, "{name}: {long:?}");
                assert!((long.iter().sum::<f64>() - 12.0).abs() < 0.15 && (status.seconds - 12.0).abs() < 0.15, "{name}: {status:?}");
                // Only as many as needed: no small leftover segments.
                assert!(long.len() <= (12.0 / (most.min(segment) - 0.25)).ceil() as usize + 1, "{name}: {long:?}");
                let folder = Folder::new(&format!("gräns-{}", name.replace([',', ' '], "-")), &files);
                let key = |n: usize| {
                    let part = [&files[&format!("{first}-init.mp4")][..], &files[&format!("{first}-{n:05}.m4s")]].concat();
                    let part = Temp::with(&format!("gräns-{}-{n}.mp4", name.replace([',', ' '], "-")), &part);
                    ffprobe(&["-select_streams", "v", "-show_entries", "packet=flags"], &part.0)[0]["flags"].starts_with('K')
                };
                if name == "tätt" || remade {
                    assert!((0..long.len() - 1).all(key), "{name}: börjar inte på nyckelbilder");
                }
                if remade || first != "main" {
                    return;
                }
                let plain = Temp::with(&format!("gräns-in-{}.mkv", name.replace([',', ' '], "-")), &film);
                assert_eq!(pictures(&plain.0), pictures(&format!("{}/master.m3u8", folder.0)), "{name}");
                let facit = Temp::with(&format!("gräns-facit-{}.ts", name.replace([',', ' '], "-")), &ffmpeg(&["-i", &plain.0, "-map", "0", "-c", "copy", "-f", "mpegts"], &[]));
                let server = give(files);
                let to = Temp::new(&format!("gräns-ut-{}.ts", name.replace([',', ' '], "-")));
                let status = super::all(name, net(&server.url("/master.m3u8")), Keys::default(), &to.0);
                assert_eq!((status.joined, status.skipped), (0, 0), "{name}");
                alike(name, &facit.0, &to.0);
            });
        }
    });
}

/// The sound continues for seven seconds when the video has ended.
#[test]
fn gransen_galler_ocksa_nar_bara_ljudet_ar_kvar() {
    let data = ffmpeg(&["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=5", "-f", "lavfi", "-i", "anoisesrc=duration=12:r=48000:seed=1:a=0.3",
        "-c:v", "libx264", "-preset", "veryfast", "-g", "250", "-bf", "2", "-c:a", "aac", "-f", "matroska"], &[]);
    let (files, status) = hls("långt ljud", vec![whole(&data)], Options { most: Some(2.0), ..Options::default() });
    let long: Vec<f64> = text(&files, "main.m3u8").lines().filter_map(|l| l.strip_prefix("#EXTINF:")?.trim_end_matches(',').parse().ok()).collect();
    println!("{long:?}");
    assert!(long.iter().all(|&s| s <= 2.1) && (long.iter().sum::<f64>() - 12.0).abs() < 0.1, "{long:?} {status:?}");
    let folder = Folder::new("långt-ljud", &files);
    let list = lines(&format!("{}/main.m3u8", folder.0));
    let film = Temp::with("långt-ljud.mkv", &data);
    let right = lines(&film.0);
    let hash = |all: &[super::Line], n: usize| -> Vec<String> { all[n].pieces.iter().map(|p| p.hash.clone()).collect() };
    // The first packet in AAC is only the priming, and is before zero.
    let (right, ours) = (hash(&right, 1), hash(&list, 1));
    assert!(right.ends_with(&ours) && right.len() - ours.len() <= 1, "{} {}", right.len(), ours.len());
    assert_eq!(pictures(&film.0), pictures(&format!("{}/main.m3u8", folder.0)));
    let server = give(files);
    let to = Temp::new("långt-ljud-ut.ts");
    let status = super::all("långt ljud", net(&server.url("/master.m3u8")), Keys::default(), &to.0);
    assert!((status.seconds - 12.0).abs() < 0.1 && (status.joined, status.skipped) == (0, 0), "{status:?}");
}
