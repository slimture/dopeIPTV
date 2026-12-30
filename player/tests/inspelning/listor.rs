//! HLS, DASH, RTSP and encrypted films.
use super::cenc::{BITS, KEY, KID, lock, repair};
use super::common::{Temp, ffmpeg};
use super::rtsp_server::{How, record as pack, serve};
use super::server::{Server, file, respond};
use super::{Keys, about, alike, all, film, lines, net, record, sound, wait, whole};
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use std::collections::HashMap;

pub type Files = HashMap<String, Vec<u8>>;

/// Everything in a folder that ffmpeg has filled.
pub fn folder(name: &str, film: &[u8], args: &[&str]) -> Files {
    let folder = Temp::new(name);
    std::fs::create_dir_all(&folder.0).unwrap();
    std::fs::write(format!("{}/k", folder.0), b"en nyckel, 16 b!").unwrap();
    std::fs::write(format!("{}/info", folder.0), format!("/k\n{}/k\n", folder.0)).unwrap();
    let args: Vec<String> = args.iter().map(|a| a.replace("MAPP", &folder.0)).collect();
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    ffmpeg(&[&["-i", "pipe:0"], &args[..], &["-map", "0:a", "-t", "0.1", "-f", "null"]].concat(), film);
    let files = std::fs::read_dir(&folder.0).unwrap().map(|e| e.unwrap().path());
    let files = files.map(|p| (format!("/{}", p.file_name().unwrap().to_str().unwrap()), std::fs::read(p).unwrap())).collect();
    std::fs::remove_dir_all(&folder.0).unwrap();
    files
}

pub fn give(files: Files) -> Server {
    Server::single(move |r, s| match files.get(&r.path) {
        Some(data) => file(r, s, data),
        None => respond(s, "404 Not Found", "", b""),
    })
}

pub const ONE_SOUND: &[&str] = &["-map", "0", "-map", "1", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "2", "-c:a", "aac", "-f", "matroska"];

#[test]
fn hls_och_dash() {
    let film = film(8, ONE_SOUND);
    let right = Temp::with("facit-listor.ts", &ffmpeg(&["-i", "pipe:0", "-map", "0", "-c", "copy", "-f", "mpegts"], &film));
    let hls = ["-map", "0", "-c", "copy", "-f", "hls", "-hls_time", "2", "-hls_list_size", "0", "-hls_playlist_type", "vod"];
    std::thread::scope(|scope| {
        for (name, args) in [
            ("hls", [&hls[..], &["-hls_segment_filename", "MAPP/%d.ts", "MAPP/m"]].concat()),
            ("hls aes-128", [&hls[..], &["-hls_key_info_file", "MAPP/info", "-hls_segment_filename", "MAPP/%d.ts", "MAPP/m"]].concat()),
            ("hls fmp4", [&hls[..], &["-hls_segment_type", "fmp4", "-hls_segment_filename", "MAPP/%d.m4s", "MAPP/m"]].concat()),
            ("hls ljud för sig", [&hls[..], &["-hls_segment_type", "fmp4", "-master_pl_name", "m", "-var_stream_map", "v:0,agroup:a a:0,agroup:a,default:yes", "-hls_segment_filename", "MAPP/%v-%d.m4s", "MAPP/l%v.m3u8"]].concat()),
            ("dash", vec!["-map", "0", "-c", "copy", "-f", "dash", "-seg_duration", "2", "MAPP/m"]),
        ] {
            let (film, right) = (&film, &right);
            scope.spawn(move || {
                let server = give(folder(&format!("mapp-{name}"), film, &args));
                let to = Temp::new(&format!("till-{name}.ts"));
                let status = all(name, net(&server.url("/m")), Keys::default(), &to.0);
                alike(name, &right.0, &to.0);
                assert!(status.joined == 0 && (status.seconds - 8.0).abs() < 0.2, "{name}: {status:?}");
                assert_eq!((server.most_open(), server.refused(), server.open_now()), (1, 0, 0), "{name}");
            });
        }
        // Video and sound from separate addresses, as yt-dlp gives them.
        for (name, form) in [("par i mp4", "mp4"), ("par i mkv", "matroska")] {
            let (film, right) = (&film, &right);
            scope.spawn(move || {
                let [picture, sound] = ["0:v", "0:a"].map(|part| {
                    let to = Temp::new(&format!("{name}-{}", &part[2..]));
                    ffmpeg(&["-i", "pipe:0", "-map", part, "-c", "copy", "-f", form, "-y", &to.0, "-map", "0", "-t", "0.1", "-f", "null"], film);
                    let data = to.read();
                    Server::single(move |r, s| file(r, s, &data))
                });
                let to = Temp::new(&format!("till-{name}.ts"));
                let feed = |s: &Server| Feed::new(&s.url("/m"), Options::default()).unwrap();
                let status = all(name, Source::Net(Box::new(Feed::pair(feed(&picture), feed(&sound)))), Keys::default(), &to.0);
                alike(name, &right.0, &to.0);
                assert!(status.joined == 0 && (status.seconds - 8.0).abs() < 0.2, "{name}: {status:?}");
                assert_eq!([&picture, &sound].map(|s| (s.most_open(), s.refused(), s.open_now())), [(1, 0, 0); 2], "{name}");
            });
        }
        scope.spawn(|| {
            let clear = Temp::new("clearkey.mp4");
            ffmpeg(&["-i", "pipe:0", "-map", "0", "-c", "copy", "-movflags", "frag_keyframe+empty_moov", "-y", &clear.0, "-map", "0", "-t", "0.1", "-f", "null"], &film);
            let locked = repair(&lock(&clear, "clearkey-last.mp4", BITS).read());
            let to = Temp::new("till-clearkey.ts");
            all("clearkey", whole(&locked), Keys::parse(&format!("{KID}:{KEY}")).unwrap(), &to.0);
            alike("clearkey", &right.0, &to.0);
            // Without a key it is an error, and not a file with noise.
            let to = Temp::new("till-last.ts");
            let recording = record::start(whole(&locked), &to.0, Keys::default(), &[]).unwrap();
            wait("låst", &recording, |_| false);
            let status = recording.finish();
            println!("utan nyckel: {status:?}");
            assert!(status.error.is_some_and(|e| e.contains("encrypted")) && status.bytes == 0);
        });
    });
}

#[test]
fn rtsp() {
    let film = film(8, ONE_SOUND);
    let show = pack(&film, &[&["-map", "0:v", "-c", "copy", "-f", "rtp"], &["-map", "0:a", "-c", "copy", "-f", "rtp"]]);
    let (server, _seen) = serve(show, How { length: Some(8.0), reports: false, ..How::default() });
    let to = Temp::new("till-rtsp.ts");
    let recording = record::start(net(&format!("rtsp://127.0.0.1:{}/a", server.port)), &to.0, Keys::default(), &[]).unwrap();
    wait("rtsp", &recording, |s| s.seconds > 6.9);
    let status = recording.finish();
    assert_eq!((status.joined, status.skipped, &status.error), (0, 0, &None), "{status:?}");
    sound("rtsp", &to.0);
    // The pictures are the same after decoding. The reference is ffmpeg on the original.
    let pictures = |input: &[u8]| ffmpeg(&["-i", "pipe:0", "-map", "0:v", "-f", "rawvideo", "-pix_fmt", "yuv420p"], input);
    let (ours, right) = (pictures(&to.read()), pictures(&film));
    let size = 320 * 240 * 3 / 2;
    let wrong: Vec<usize> = ours.chunks(size).zip(right.chunks(size)).enumerate().filter(|(_, (a, b))| a != b).map(|(n, _)| n).collect();
    assert!((160 * size..=right.len()).contains(&ours.len()) && wrong.is_empty(), "{} av {} bilder, fel i {wrong:?}, {status:?}", ours.len() / size, right.len() / size);
    assert_eq!(about(&lines(&to.0)), [("h264", None), ("aac", None)]);
    assert_eq!((server.most_open(), server.connections()), (1, 1));
}
