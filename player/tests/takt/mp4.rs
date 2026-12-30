//! MP4 in sync: whole, seeked, cut and in fragments, from a file and over the network.
use super::nat::{alone, net, server::{Request, Server, file, respond}};
use super::{common::fair, check, common::{Temp, ffmpeg}, film, stream, watch};
use dopeplayer::player::{Player, Source};
use std::collections::HashMap;
use std::io::Cursor;
use std::net::TcpStream;
use std::time::{Duration, Instant};

const BITS: [&str; 2] = ["-movflags", "frag_keyframe+delay_moov+default_base_moof"];

pub fn whole(data: &[u8]) -> Source {
    Source::File(Box::new(Cursor::new(data.to_vec())))
}

#[test]
fn mp4_i_takt() {
    fair(mp4_i_takt_en_gang);
}

fn mp4_i_takt_en_gang() {
    std::thread::scope(|scope| {
        let first = ["-movflags", "faststart"];
        // The last column: straight ahead, as from a pipe.
        for (name, extra, forward) in [
            ("aac, huvudet sist", &["-c:a", "aac"][..], false),
            ("ac3, huvudet sist", &["-c:a", "ac3"], false),
            ("mp2, huvudet först", &first, true),
            ("aac i bitar", &[&BITS[..], &["-c:a", "aac"]].concat(), true),
            ("eac3 i bitar", &[&BITS[..], &["-c:a", "eac3", "-ac", "6"]].concat(), true),
        ] {
            let data = film(6, &[extra, &["-f", "mp4"]].concat());
            scope.spawn(move || {
                let input = if forward { stream(Cursor::new(data)) } else { whole(&data) };
                let seen = watch(input, 1.0, |_, _| {});
                check(name, &seen, 6, 20.0);
                assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (150, 0, 0), "{name}");
            });
        }
        scope.spawn(|| {
            // Without being able to seek it does not work, and that must be said at once.
            let seen = watch(stream(Cursor::new(film(4, &["-f", "mp4"]))), 1.0, |_, _| {});
            assert!(seen.error.unwrap().contains("is at the end") && seen.length < Duration::from_secs(1));
        });
        scope.spawn(|| {
            let key = "00112233445566778899aabbccddeeff";
            let locked = ["-encryption_scheme", "cenc-aes-ctr", "-encryption_key", key, "-encryption_kid", key];
            let data = film(4, &[&["-vn", "-c:a", "aac", "-f", "mp4"][..], &locked].concat());
            let seen = watch(whole(&data), 1.0, |_, _| {});
            assert!(seen.error.unwrap().contains("encrypted") && seen.length < Duration::from_secs(1));
        });
        scope.spawn(|| {
            let seen = watch(whole(&film(4, &["-vn", "-c:a", "aac", "-f", "mp4"])), 1.0, |_, _| {});
            assert_eq!((seen.beeps.len(), seen.stats.shown, seen.error), (4, 0, None));
        });
    });
}

/// Forward to 8.5 after two seconds, then back to 9.5 at 11.5. `length`: is the length of the file in
/// it?
pub fn seeks(length: bool) -> impl FnMut(&Player, Duration) {
    let (mut forward, mut back) = (false, false);
    move |player, time| {
        if !forward && time.as_millis() > 2500 {
            assert_eq!(player.duration().map(f64::round), length.then_some(12.0));
            forward = player.seek(8.5);
            assert!(forward);
        } else if !back && player.position().is_some_and(|p| p > 11.5) {
            back = player.seek(9.5);
        }
    }
}

#[test]
fn spolar_i_mp4() {
    fair(spolar_i_mp4_en_gang);
}

fn spolar_i_mp4_en_gang() {
    let common = ["-g", "50", "-c:a", "aac", "-f", "mp4"];
    let films = [
        ("tabeller", film(12, &common)),
        ("bitar", film(12, &[&BITS[..], &common].concat())),
        ("bitar med sidx", film(12, &[&["-movflags", "frag_keyframe+empty_moov+dash+global_sidx"][..], &common].concat())),
    ];
    std::thread::scope(|scope| {
        for (name, data) in &films {
            for through_net in [false, true] {
                scope.spawn(move || {
                    let copy = data.clone();
                    let server = Server::single(move |r, s| file(r, s, &copy));
                    let input = if through_net { net(&server.url("/film.mp4")) } else { whole(data) };
                    let seen = watch(input, 1.0, seeks(true));
                    // 0, 1, 2 | 9, 10, 11 | 10, 11
                    check(&format!("{name}, genom nätet: {through_net}"), &seen, 8, 20.0);
                    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                    assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{:?}", seen.length);
                    if through_net {
                        println!("{name}: {} frågor på {} förbindelser", server.requests().len(), server.connections());
                        alone(&server);
                    }
                });
            }
        }
    });
}

/// Cut halfway between two key frames: what is only to be decoded is not shown.
#[test]
fn klippt_film_borjar_dar_den_ska() {
    fair(klippt_film_borjar_dar_den_ska_en_gang);
}

fn klippt_film_borjar_dar_den_ska_en_gang() {
    let source = Temp::with("oklippt-takt.mp4", &film(8, &["-g", "50", "-bf", "0", "-c:a", "aac", "-f", "mp4"]));
    let cut = Temp::new("klippt-takt.mp4");
    ffmpeg(&["-ss", "2.6", "-i", &source.0, "-c", "copy", "-y", &cut.0, "-t", "0.1", "-f", "null"], &[]);
    let seen = watch(whole(&cut.read()), 1.0, |_, _| {});
    // Flashes at 3, 4, 5, 6 and 7. From 2.6 to 8 it is 135 pictures.
    check("klippt", &seen, 5, 20.0);
    assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (135, 0, 0));
    assert!((seen.length.as_secs_f64() - 5.4).abs() < 0.3, "{:?}", seen.length);
}

pub type Files = HashMap<String, Vec<u8>>;

/// HLS from ffmpeg, in segments of one second, with a list of the lists in `/m`.
pub fn hls(name: &str, film: &[u8], extra: &[&str]) -> Files {
    let folder = Temp::unique(name);
    std::fs::create_dir_all(&folder.0).unwrap();
    let list = format!("{}/{}.m3u8", folder.0, if extra.contains(&APART[0]) { "%v" } else { "allt" });
    let args = ["-i", "pipe:0", "-c", "copy", "-map", "0:v", "-map", "0:a", "-master_pl_name", "m", "-f", "hls", "-hls_time", "1", "-hls_list_size", "0"];
    ffmpeg(&[&args[..], extra, &["-y", &list, "-map", "0:a", "-t", "0.1", "-f", "null"]].concat(), film);
    let files = std::fs::read_dir(&folder.0).unwrap().map(|e| e.unwrap().path());
    let files = files.map(|p| (format!("/{}", p.file_name().unwrap().to_str().unwrap()), std::fs::read(p).unwrap())).collect();
    std::fs::remove_dir_all(&folder.0).unwrap();
    files
}

pub fn give(files: &Files, r: &Request, s: &mut TcpStream) -> bool {
    match files.get(&r.path) {
        Some(data) => file(r, s, data),
        None => respond(s, "404 Not Found", "", b""),
    }
}

pub const APART: [&str; 2] = ["-var_stream_map", "v:0,agroup:a,name:bild a:0,agroup:a,name:ljud"];
pub const FMP4: [&str; 2] = ["-hls_segment_type", "fmp4"];
pub const SECONDS: [&str; 2] = ["-force_key_frames", "expr:gte(t,n_forced)"];

#[test]
fn hls_med_fmp4_och_ljudet_for_sig() {
    let films = [
        ("fmp4", "aac", FMP4.to_vec()),
        ("fmp4 i en fil", "ac3", [FMP4, ["-hls_flags", "single_file"]].concat()),
        ("ts, ljudet för sig", "mp2", APART.to_vec()),
        ("fmp4, ljudet för sig", "aac", [APART, FMP4].concat()),
    ];
    std::thread::scope(|scope| {
        for (number, (name, codec, extra)) in films.into_iter().enumerate() {
            let film = film(10, &[&SECONDS[..], &["-c:a", codec, "-f", "matroska"]].concat());
            let files = hls(&format!("hls-{number}"), &film, &[&extra[..], &["-output_ts_offset", "900"]].concat());
            scope.spawn(move || {
                assert_eq!(files.contains_key("/ljud.m3u8"), name.ends_with("för sig"), "{name}");
                let server = Server::single(move |r, s| give(&files, r, s));
                let mut done = false;
                let seen = watch(net(&server.url("/m")), 1.0, |player, time| {
                    if !done && time.as_millis() > 2500 {
                        let at = player.position().unwrap();
                        assert!((at - time.as_secs_f64()).abs() < 0.3, "{name}: räknat från filmens början: {at}");
                        assert_eq!(player.duration().map(f64::round), Some(10.0));
                        done = player.seek(6.5);
                        assert!(done);
                    }
                });
                // 0, 1, 2 | 7, 8, 9
                check(name, &seen, 6, 20.0);
                assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                assert!((seen.length.as_secs_f64() - 6.0).abs() < 0.6, "{name} {:?}", seen.length);
                println!("{name}: {} frågor på {} förbindelser", server.requests().len(), server.connections());
                alone(&server);
            });
        }
    });
}

/// A live stream where the sound is separate, which changes source midway: other times, another header
/// and other channels.
#[test]
fn hls_direkt_med_ljudet_for_sig() {
    let part = |seconds, channels, offset| {
        let film = film(seconds, &[&SECONDS[..], &["-c:a", "aac", "-ac", channels, "-f", "matroska"]].concat());
        hls(&format!("hls-direkt-{offset}"), &film, &[&APART[..], &FMP4, &["-output_ts_offset", offset]].concat())
    };
    let (first, second) = (part(5, "2", "0"), part(9, "6", "700"));
    // What the segment is called in its list, and how long it is.
    let entries = |files: &Files, list: &str| -> Vec<(String, String)> {
        let text = String::from_utf8(files[list].clone()).unwrap();
        let lengths = text.lines().filter_map(|l| l.strip_prefix("#EXTINF:")).map(str::to_owned);
        lengths.zip(text.lines().filter(|l| !l.starts_with('#')).map(str::to_owned)).collect()
    };
    let map = |files: &Files, list: &str| {
        let text = String::from_utf8(files[list].clone()).unwrap();
        text.lines().find_map(|l| l.strip_prefix("#EXT-X-MAP:URI=\"")).unwrap().trim_end_matches('"').to_owned()
    };
    let begun = Instant::now();
    let server = Server::single(move |r, s| {
        if let Some(name) = r.path.strip_prefix("/2") {
            return respond(s, "200 OK", "", &second[name]);
        }
        if !matches!(r.path.as_str(), "/bild.m3u8" | "/ljud.m3u8") {
            return give(&first, r, s);
        }
        let mut lines = Vec::new();
        for (files, folder) in [(&first, ""), (&second, "2/")] {
            for (n, (length, name)) in entries(files, &r.path).into_iter().enumerate() {
                let new = if n == 0 && folder == "2/" { "#EXT-X-DISCONTINUITY\n" } else { "" };
                lines.push(format!("{new}#EXT-X-MAP:URI=\"{folder}{}\"\n#EXTINF:{length}\n{folder}{name}\n", map(files, &r.path)));
            }
        }
        // The sound can have got one more segment, at the end.
        let last = lines.len();
        let end = (4 + begun.elapsed().as_secs() as usize).min(last);
        let start = end - 4;
        let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{start}\n") + &lines[start..end].concat();
        text += if end == last { "#EXT-X-ENDLIST\n" } else { "" };
        respond(s, "200 OK", "", text.as_bytes())
    });
    let seen = watch(net(&server.url("/m")), 1.0, |_, _| {});
    check("hls direkt, ljudet för sig", &seen, 13, 30.0);
    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
    assert_eq!(seen.stats.shown, 13 * 25);
    println!("{} förbindelser, {} frågor", server.connections(), server.requests().len());
    alone(&server);
}
