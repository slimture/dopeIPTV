//! Where a job with a start really begins, segments that are missing, and the errors that must be
//! reported.
use super::common::{Temp, ffmpeg};
use super::listor::{Files, folder, give};
use super::server::{Server, file, respond};
use super::{Keys, film, is_picture, lines, net, wait, whole};
use dopeplayer::look;
use dopeplayer::net::{Cause, Feed, Options as Net};
use dopeplayer::player::Source;
use super::hls;
use dopeplayer::record::{Format, Goal, Options, Phase, Status, start_as};
use std::time::Instant;

/// A key frame every other second.
const SPARSE: &[&str] = &["-map", "0", "-map", "1", "-c:v", "libx264", "-preset", "veryfast", "-g", "50", "-keyint_min", "50", "-bf", "2", "-c:a", "aac"];

fn run(name: &str, input: Source, goal: Goal, options: Options) -> Status {
    let recording = start_as(vec![input], goal, Keys::default(), options).unwrap();
    wait(name, &recording, |_| false);
    recording.finish()
}

fn to(path: &Temp) -> Goal {
    Goal::File(path.0.clone())
}

fn copied(film: &[u8], name: &str, args: &[&str]) -> Vec<u8> {
    let (from, to) = (Temp::with(&format!("fel-in-{name}"), film), Temp::new(&format!("fel-ut-{name}")));
    ffmpeg(&[&["-i", &from.0], args, &["-y", &to.0, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
    to.read()
}

/// Video and sound start at the same place, and it says where that is.
fn starts(name: &str, input: Source, right: f64) {
    let path = Temp::new(&format!("start-{}.mkv", name.replace(' ', "-")));
    let status = run(name, input, to(&path), Options { start: 3.0, ..Options::default() });
    assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{name}");
    let lines = lines(&path.0);
    let first = |picture: bool| lines.iter().find(|l| is_picture(l) == picture).unwrap().pieces[0].pts.unwrap() as f64 / 90_000.0;
    println!("{name}: börjar vid {:.3?}, ljudet {:.0} ms efter bilden, {:.2} s", status.started, (first(false) - first(true)) * 1000.0, status.seconds);
    assert!((first(false) - first(true)).abs() < 0.05, "{name}: {} {}", first(true), first(false));
    assert!((status.seconds - 7.0).abs() < 0.15, "{name}: {status:?}");
    assert!((status.started.unwrap() - right).abs() < 0.03, "{name}: {status:?}");
}

#[test]
fn start_borjar_med_bade_bild_och_ljud() {
    let film = film(9, &[SPARSE, &["-f", "matroska"]].concat());
    let copy = ["-map", "0", "-c", "copy"];
    std::thread::scope(|scope| {
        for (name, args) in [
            ("mp4", vec!["-f", "mp4", "-movflags", "faststart"]),
            ("mp4 sist", vec!["-f", "mp4"]),
            ("mp4 i bitar", vec!["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof"]),
            ("mp4 i korta bitar", vec!["-f", "mp4", "-movflags", "empty_moov+default_base_moof", "-frag_duration", "500000"]),
            ("mp4 med index", vec!["-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof+global_sidx"]),
            ("mkv", vec!["-f", "matroska"]),
            ("ts", vec!["-f", "mpegts"]),
        ] {
            let film = &film;
            scope.spawn(move || {
                let data = copied(film, &name.replace(' ', "-"), &[&copy[..], &args].concat());
                // These do not start at zero, according to ffprobe.
                let right = if name.contains("bitar") || name.contains("index") { 2.08 } else { 2.0 };
                starts(name, whole(&data), right);
                let server = Server::single(move |r, s| file(r, s, &data));
                starts(&format!("{name} från nätet"), net(&server.url("/a")), right);
            });
        }
        // The sound from an address of its own.
        for (name, args) in [
            ("par i mp4", &["-f", "mp4", "-movflags", "faststart"][..]), ("par i mkv", &["-f", "matroska"]),
            ("par i bitar", &["-f", "mp4", "-movflags", "empty_moov+default_base_moof", "-frag_duration", "1000000"]),
        ] {
            let film = &film;
            scope.spawn(move || {
                let [picture, sound] = ["0:v", "0:a"].map(|part| {
                    let data = copied(film, &format!("{name}-{}", &part[2..]).replace(' ', "-"), &[&["-map", part, "-c", "copy"], args].concat());
                    Server::single(move |r, s| file(r, s, &data))
                });
                let feed = |s: &Server| Feed::new(&s.url("/m"), Net::default()).unwrap();
                starts(name, Source::Net(Box::new(Feed::pair(feed(&picture), feed(&sound)))), if name == "par i bitar" { 2.08 } else { 2.0 });
            });
        }
        let film = &film;
        for (name, args) in [
            ("hls", vec!["-f", "hls", "-hls_segment_filename", "MAPP/%d.ts", "MAPP/m"]),
            ("hls ljud för sig", vec!["-f", "hls", "-hls_segment_type", "fmp4", "-master_pl_name", "m", "-var_stream_map", "v:0,agroup:a a:0,agroup:a,default:yes", "-hls_segment_filename", "MAPP/%v-%d.m4s", "MAPP/l%v.m3u8"]),
            ("dash", vec!["-f", "dash", "-seg_duration", "2", "MAPP/m"]),
        ] {
            scope.spawn(move || {
                let hls = ["-hls_time", "2", "-hls_list_size", "0", "-hls_playlist_type", "vod"];
                let args = [&copy[..], if name == "dash" { &[] } else { &hls }, &args].concat();
                let server = give(folder(&format!("start-{name}"), film, &args));
                starts(name, net(&server.url("/m")), 2.0);
            });
        }
    });
    // From the beginning it is zero, and in a stream without length that can be known too.
    let path = Temp::new("start-noll.ts");
    let status = run("noll", whole(&film), to(&path), Options::default());
    assert!(status.started.unwrap() < 0.03, "{status:?}");
}

/// The list with the segments in `gone` missing. How long it took, and how it went.
fn holed(name: &str, files: &Files, gone: &[&str]) -> (Status, f64, Temp) {
    let mut files = files.clone();
    gone.iter().for_each(|g| assert!(files.remove(*g).is_some(), "{g}: {:?}", files.keys()));
    let server = give(files);
    let path = Temp::new(&format!("hal-{}.mkv", name.replace(' ', "-")));
    let begun = Instant::now();
    let status = run(name, net(&server.url("/m")), to(&path), Options::default());
    let took = begun.elapsed().as_secs_f64();
    println!("{name}: {took:.2} s, {status:?}");
    assert_eq!((server.most_open(), server.refused(), server.open_now()), (1, 0, 0), "{name}");
    (status, took, path)
}

/// This far apart video and sound end, in seconds.
fn ends_apart(path: &Temp) -> f64 {
    let lines = lines(&path.0);
    let end = |picture: bool| lines.iter().find(|l| is_picture(l) == picture).unwrap().pieces.iter().filter_map(|p| p.pts).max().unwrap();
    (end(true) - end(false)) as f64 / 90_000.0
}

#[test]
fn bitar_som_saknas_i_en_fardig_lista() {
    let film = film(12, &[SPARSE, &["-f", "matroska"]].concat());
    let hls = ["-map", "0", "-c", "copy", "-f", "hls", "-hls_time", "2", "-hls_list_size", "0", "-hls_playlist_type", "vod"];
    let one = folder("hal-en", &film, &[&hls[..], &["-hls_segment_filename", "MAPP/%d.ts", "MAPP/m"]].concat());
    let two = ["-hls_segment_type", "fmp4", "-master_pl_name", "m", "-var_stream_map", "v:0,agroup:a a:0,agroup:a,default:yes", "-hls_segment_filename", "MAPP/%v-%d.m4s", "MAPP/l%v.m3u8"];
    let two = folder("hal-tva", &film, &[&hls[..], &two].concat());
    std::thread::scope(|scope| {
        for (name, files, gone, seconds, missing) in [
            ("en", &one, vec!["/2.ts"], 10.0, 1),
            ("två i rad", &one, vec!["/2.ts", "/3.ts"], 8.0, 2),
            ("den första", &one, vec!["/0.ts"], 10.0, 1),
            ("den sista", &one, vec!["/5.ts"], 10.0, 1),
            ("bild för sig", &two, vec!["/0-2.m4s"], 12.0, 1),
            ("ljud för sig", &two, vec!["/1-2.m4s"], 12.0, 1),
            ("båda för sig", &two, vec!["/0-2.m4s", "/1-2.m4s"], 10.0, 2),
        ] {
            scope.spawn(move || {
                let (status, took, path) = holed(name, files, &gone);
                assert_eq!((status.phase, &status.error, status.missing), (Phase::Done, &None, missing), "{name}");
                assert!((status.seconds - seconds).abs() < 0.3 && took < 5.0, "{name}: {status:?}");
                let told = status.told().unwrap();
                assert!(told.cause == Cause::Missing && told.text.contains("missing") && !told.text.contains("127"), "{name}: {told}");
                assert!(ends_apart(&path).abs() < 0.12, "{name}: {}", ends_apart(&path));
                let start = if name == "den första" { 2.0 } else { 0.0 };
                assert!((status.started.unwrap() - start).abs() < 0.05, "{name}");
            });
        }
        // If there is no segment at all it is an error, and it says what.
        let all: Vec<&str> = one.keys().map(String::as_str).filter(|k| k.ends_with(".ts")).collect();
        let (status, took, _path) = holed("alla", &one, &all);
        assert!(status.phase == Phase::Failed && status.cause == Some(Cause::Missing) && status.error.unwrap().contains("404") && took < 5.0);
    });
}

#[test]
fn ratt_fel_utan_adress() {
    std::thread::scope(|scope| {
        for (answer, cause) in [
            ("401 Unauthorized", Cause::Login), ("403 Forbidden", Cause::Blocked), ("404 Not Found", Cause::Missing), ("503 Upptagen", Cause::Down),
        ] {
            scope.spawn(move || {
                let server = Server::new(move |_, s| respond(s, answer, "", b"nej"));
                let address = server.url("/live/hemlis/losen/1.ts");
                let feed = || Source::Net(Box::new(Feed::new(&address, Net { waits: 0.01, ..Net::default() }).unwrap()));
                let path = Temp::new(&format!("nekad-{}.mp4", &answer[..3]));
                let status = run(answer, feed(), to(&path), Options::default());
                println!("{answer}: {:?} {:?}", status.cause, status.error);
                let text = status.error.unwrap();
                assert_eq!((status.phase, status.cause), (Phase::Failed, Some(cause)), "{answer}: {text}");
                assert!(text.contains(&answer[..3]) && !text.contains("127.0.0.1") && !text.contains("hemlis") && !text.contains("//"), "{text}");
                let error = look::contents(feed(), &Keys::default()).err().unwrap();
                assert_eq!((error.text, error.cause), (text, cause));
            });
        }
    });
}

#[test]
fn en_last_kanal_sager_att_nyckeln_saknas() {
    let mut data = film(4, &[]);
    for packet in data.chunks_mut(188).filter(|p| p[1] & 31 == 1 && p[3] & 0x10 != 0) {
        packet[3] |= 0x80;
    }
    let path = Temp::new("last-kanal.mp4");
    let status = run("låst", whole(&data), to(&path), Options::default());
    assert_eq!((status.phase, status.cause), (Phase::Failed, Some(Cause::Key)), "{:?}", status.error);
}

#[test]
fn det_som_inte_ryms_har_en_egen_kod() {
    let film = film(2, &["-map", "0", "-map", "1", "-c:v", "libvpx-vp9", "-deadline", "realtime", "-c:a", "flac", "-f", "matroska"]);
    for (format, words) in [(Format::Ts, "can't be saved in TS"), (Format::Mp4, "can't be saved in MP4")] {
        let path = Temp::new("ryms-inte");
        let status = run("ryms inte", whole(&film), to(&path), Options { format: Some(format), ..Options::default() });
        println!("{format:?}: {:?} {:?}", status.cause, status.error);
        assert_eq!((status.phase, status.cause), (Phase::Failed, Some(Cause::Container)));
        assert!(status.error.unwrap().contains(words));
    }
    // If a part fits it is done, with the same code for what is not included.
    let film = super::film(2, &["-map", "0", "-map", "1", "-c:v", "libx264", "-c:a", "flac", "-f", "matroska"]);
    let path = Temp::new("ryms-delvis.ts");
    let status = run("ryms delvis", whole(&film), to(&path), Options::default());
    assert!(status.phase == Phase::Done && status.error.is_none() && status.told().unwrap().cause == Cause::Container, "{status:?}");
    // Garbage is another error.
    let path = Temp::new("skrap.ts");
    let status = run("skräp", whole(&[7; 5000]), to(&path), Options::default());
    assert_eq!(status.cause, Some(Cause::Format), "{status:?}");
}

/// The layers can be told apart, although the name is the same.
#[test]
fn lagret_i_mpeg() {
    for (codec, layer) in [("mp2", 2), ("libmp3lame", 3), ("aac", 0)] {
        let film = film(2, &["-map", "0", "-map", "1", "-c:v", "mpeg2video", "-c:a", codec, "-f", "matroska"]);
        let found = look::contents(whole(&film), &Keys::default()).unwrap();
        assert_eq!(found.lines[1].layer, layer, "{codec}");
    }
}

/// The pitch of the tone in hertz in a track, computed from how often the wave crosses zero.
fn pitch(path: &str, sound: usize) -> f64 {
    let raw = ffmpeg(&["-i", path, "-map", &format!("0:a:{sound}"), "-ac", "1", "-ar", "48000", "-f", "f32le"], &[]);
    let pcm: Vec<f32> = raw.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).skip(9600).take(48_000).collect();
    pcm.windows(2).filter(|w| w[0] < 0.0 && w[1] >= 0.0).count() as f64 * 48_000.0 / pcm.len() as f64
}

/// Four sounds, three of them in the same language, each with its own tone: 300, 400, 500 and 600 Hz.
fn four(codecs: [&str; 4], extra: &[&str]) -> Vec<u8> {
    let tones = [300, 400, 500, 600].map(|hz| format!("sine=frequency={hz}:duration=8:sample_rate=48000"));
    let mut args = vec!["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=8"];
    tones.iter().for_each(|t| args.extend(["-f", "lavfi", "-i", t]));
    args.extend(["-map", "0", "-map", "1", "-map", "2", "-map", "3", "-map", "4", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2"]);
    args.extend(["-c:a:0", codecs[0], "-c:a:1", codecs[1], "-c:a:2", codecs[2], "-c:a:3", codecs[3], "-ac", "2"]);
    args.extend(["-metadata:s:a:0", "language=swe", "-metadata:s:a:1", "language=swe", "-metadata:s:a:2", "language=eng", "-metadata:s:a:3", "language=swe"]);
    args.extend(extra);
    let to = Temp::new(&format!("fyra-{}", extra.len() + codecs[1].len()));
    ffmpeg(&[&args[..], &["-f", "matroska", "-y", &to.0, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
    to.read()
}

fn only(sounds: &[usize]) -> Options {
    Options { sounds: sounds.to_vec(), ..Options::default() }
}

#[test]
fn ljud_valjs_med_nummer() {
    let film = four(["aac"; 4], &[]);
    let right = [300.0, 400.0, 500.0, 600.0];
    let near = |name: &str, path: &str, at: usize, hz: f64| {
        let got = pitch(path, at);
        println!("{name}: {got:.0} Hz");
        assert!((got - hz).abs() < 6.0, "{name}: {got} i stället för {hz}");
    };
    std::thread::scope(|scope| {
        for (end, args) in [("mp4", &["-f", "mp4"][..]), ("ts", &["-f", "mpegts"]), ("mkv", &["-f", "matroska"])] {
            let (film, near) = (&film, &near);
            scope.spawn(move || {
                let data = copied(film, &format!("fyra-{end}"), &[&["-map", "0", "-c", "copy"], args].concat());
                let seen = look::contents(whole(&data), &Keys::default()).unwrap();
                assert_eq!(seen.lines.len(), 5);
                for n in [1, 3] {
                    let path = Temp::new(&format!("val-{n}-{end}.mkv"));
                    let status = run(end, whole(&data), to(&path), only(&[n]));
                    assert!(status.phase == Phase::Done && status.told().is_none() && lines(&path.0).len() == 2, "{end}: {status:?}");
                    near(end, &path.0, 0, right[n]);
                }
                let path = Temp::new(&format!("val-tva-{end}.mkv"));
                let status = run(end, whole(&data), to(&path), only(&[3, 0]));
                assert!(status.told().is_none() && lines(&path.0).len() == 3);
                near(end, &path.0, 0, 300.0);
                near(end, &path.0, 1, 600.0);
                // For WAV the number goes before the language.
                let path = Temp::new(&format!("val-{end}.wav"));
                run(end, whole(&data), to(&path), Options { languages: vec!["swe".into()], ..only(&[2]) });
                near("wav", &path.0, 0, 500.0);
                // A number that does not exist.
                let path = Temp::new(&format!("val-borta-{end}.mkv"));
                let status = run(end, whole(&data), to(&path), only(&[7]));
                assert_eq!((status.phase, status.told().map(|t| (t.cause, t.text))), (Phase::Done, Some((Cause::Missing, "audio track 7 does not exist".into()))));
            });
        }
        // HLS and DASH, where each sound is separate. The second sound is silent: it has nothing in it.
        let hls = ["-map", "0", "-c", "copy", "-f", "hls", "-hls_time", "2", "-hls_list_size", "0", "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4", "-master_pl_name", "m",
            "-var_stream_map", "v:0,agroup:a a:0,agroup:a,language:swe,name:ett a:1,agroup:a,language:swe,name:tva a:2,agroup:a,language:eng,default:yes,name:tre a:3,agroup:a,language:swe,name:fyra",
            "-hls_segment_filename", "MAPP/%v-%d.m4s", "MAPP/l%v.m3u8"];
        for (name, args) in [("hls", &hls[..]), ("dash", &["-map", "0", "-c", "copy", "-f", "dash", "-seg_duration", "2", "MAPP/m"])] {
            let files = folder(&format!("fyra-{name}"), &film, args);
            let near = &near;
            scope.spawn(move || {
                let server = give(files);
                for n in 0..4 {
                    let path = Temp::new(&format!("val-{n}-{name}.mkv"));
                    let status = run(name, net(&server.url("/m")), to(&path), only(&[n]));
                    let all = lines(&path.0);
                    let sound = all.iter().find(|l| !is_picture(l)).unwrap();
                    println!("{name} {n}: {status:?}, ljudet börjar vid {:?}", sound.pieces[0].pts);
                    assert!(status.told().is_none() && all.len() == 2 && (status.seconds - 8.0).abs() < 0.1, "{name} {n}: {status:?}");
                    assert!(sound.pieces[0].pts.unwrap() < 4000 && ends_apart(&path).abs() < 0.1, "{name} {n}");
                    near(name, &path.0, 0, right[n]);
                }
                let path = Temp::new(&format!("val-start-{name}.mkv"));
                let status = run(name, net(&server.url("/m")), to(&path), Options { start: 4.5, ..only(&[3]) });
                assert!((status.seconds - 4.0).abs() < 0.1 && (status.started.unwrap() - 4.0).abs() < 0.05 && ends_apart(&path).abs() < 0.1, "{status:?}");
                assert!(lines(&path.0).iter().all(|l| l.pieces[0].pts.unwrap() < 4000), "{name}");
                near(name, &path.0, 0, 600.0);
                assert_eq!((server.most_open(), server.refused()), (1, 0), "{name}");
            });
        }
    });
}

/// CODECS in the master playlist is right for each sound, and the languages are found anyway.
#[test]
fn huvudlistan_har_en_grupp_per_format() {
    let film = four(["aac", "ac3", "eac3", "aac"], &["-disposition:a:0", "default", "-disposition:a:1", "0"]);
    let (files, status) = hls::hls("grupper", vec![whole(&film)], Options { segment: 2.0, ..Options::default() });
    let master = hls::text(&files, "master.m3u8");
    println!("{master}");
    assert!(status.told().is_none(), "{status:?}");
    let variants: Vec<&str> = master.lines().filter(|l| l.starts_with("#EXT-X-STREAM-INF")).collect();
    assert_eq!(variants.len(), 3);
    for (variant, codec) in variants.iter().zip(["mp4a.40.2", "ac-3", "ec-3"]) {
        assert!(variant.contains(&format!(",{codec}\",")) && variant.matches(['-', 'm']).count() > 0, "{variant}");
        let group = variant.split("AUDIO=\"").nth(1).unwrap().split('"').next().unwrap();
        let sounds = master.lines().filter(|l| l.contains("TYPE=AUDIO") && l.contains(&format!("GROUP-ID=\"{group}\""))).count();
        assert_eq!(sounds, if codec.starts_with("mp4a") { 2 } else { 1 }, "{group}");
        assert_eq!(["mp4a", "ac-3", "ec-3"].iter().filter(|c| variant.contains(**c)).count(), 1, "{variant}");
    }
    // ffmpeg reads it, and our own reader finds the English although it is in a group of its own.
    let folder = hls::Folder::new("grupper", &files);
    assert_eq!(lines(&format!("{}/master.m3u8", folder.0)).iter().filter(|l| !is_picture(l)).map(|l| &l.codec[..]).collect::<Vec<_>>().len(), 4);
    let server = hls::give(files);
    for (languages, hz) in [(vec![], 300.0), (vec!["eng".to_owned()], 500.0), (vec!["swe".to_owned()], 300.0)] {
        let path = Temp::new("grupper.mkv");
        let status = run("grupper", net(&server.url("/master.m3u8")), to(&path), Options { languages, ..Options::default() });
        assert!((pitch(&path.0, 0) - hz).abs() < 6.0, "{status:?}");
    }
}

/// A track that is listed in the file but never says anything does not move the numbers of the others.
#[test]
fn ett_tyst_spar_flyttar_inga_nummer() {
    let film = four(["aac"; 4], &["-filter:a:1", "atrim=end_sample=0"]);
    let seen = look::contents(whole(&film), &Keys::default()).unwrap();
    assert_eq!(seen.lines.len(), 5);
    let path = Temp::new("tyst.mkv");
    run("tyst", whole(&film), to(&path), only(&[2]));
    assert!((pitch(&path.0, 0) - 500.0).abs() < 6.0);
    let path = Temp::new("tyst-1.mkv");
    let status = run("tyst", whole(&film), to(&path), only(&[1]));
    assert_eq!(status.told().map(|t| (t.cause, t.text)), Some((Cause::Missing, "audio track 1 has no sound".into())));
    let (files, status) = hls::hls("tyst", vec![whole(&film)], Options { segment: 2.0, ..Options::default() });
    println!("{status:?} {:?}", status.told());
    let lists: Vec<bool> = (1..=4).map(|n| files.contains_key(&format!("audio{n}.m3u8"))).collect();
    assert_eq!(lists, [true, false, true, true]);
}

/// A file in TS without length, from a server that does not give ranges, becomes a whole film.
#[test]
fn en_fil_utan_langd_blir_klar() {
    let film = film(6, &[]);
    let right = Temp::with("utan-langd-facit.ts", &film);
    for end in ["mp4", "ts"] {
        let film = film.clone();
        let server = Server::single(move |_, s| {
            use std::io::Write;
            let _ = s.write_all(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n").and_then(|()| s.write_all(&film));
            false
        });
        let path = Temp::new(&format!("utan-langd.{end}"));
        let status = run(end, net(&server.url("/film")), to(&path), Options::default());
        println!("{end}: {} frågor, {status:?}", server.requests().len());
        assert!(status.phase == Phase::Done && status.told().is_none() && status.joined == 0 && (status.seconds - 6.0).abs() < 0.1, "{status:?}");
        assert!(server.requests().len() <= 2 && server.refused() == 0);
        assert_eq!(super::pictures(&path.0), super::pictures(&right.0));
    }
}

/// An MP4 with the content index last, from a server that can only give it from the beginning: a
/// clear error, and not an empty film.
#[test]
fn huvudet_sist_utan_spolning() {
    let film = film(6, &["-c:v", "libx264", "-c:a", "aac", "-f", "mp4"]);
    for (name, head) in [("med längd", format!("Content-Length: {}\r\n", film.len())), ("stängs", String::new())] {
        let film = film.clone();
        let server = Server::single(move |_, s| {
            use std::io::Write;
            let _ = s.write_all(format!("HTTP/1.1 200 OK\r\n{head}Connection: close\r\n\r\n").as_bytes()).and_then(|()| s.write_all(&film));
            false
        });
        let path = Temp::new(&format!("huvudet-sist-{}.mkv", name.len()));
        let status = run(name, net(&server.url("/film.mp4")), to(&path), Options::default());
        let seen = dopeplayer::look::contents(net(&server.url("/film.mp4")), &Keys::default());
        println!("{name}: {} frågor, {status:?}\n  {:?}", server.requests().len(), seen.map(|s| s.seconds));
        assert!(status.phase == Phase::Failed && status.told().is_some_and(|t| t.text.contains("header is at the end")), "{status:?}");
        assert!(matches!(status.cause, Some(Cause::Format)), "{status:?}");
    }
}
