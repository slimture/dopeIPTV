//! The server closes in the middle of a film without it showing on the connection. Then it is the file
//! itself that says that something is missing.
use super::common::{Temp, ffmpeg};
use super::server::Server;
use super::spelas::{log, over, play, player};
use super::{Keys, film, net, wait};
use dopeplayer::net::Cause;
use dopeplayer::player::Source;
use dopeplayer::record::{Goal, Options, Phase, Status, start_as};
use std::io::Write;
use std::sync::LazyLock;

const SECONDS: f64 = 12.0;
const TEXT: &str = "the file ended too early";

fn made(film: &[u8], name: &str, args: &[&str]) -> Vec<u8> {
    let (from, to) = (Temp::with(&format!("avhuggen-in-{name}"), film), Temp::new(&format!("avhuggen-ut-{name}")));
    ffmpeg(&[&["-i", &from.0, "-map", "0", "-c", "copy"], args, &["-y", &to.0, "-map", "0", "-t", "0.1", "-f", "null"]].concat(), &[]);
    to.read()
}

/// This much of the file, and then closed. No length is given.
fn closing(data: &[u8], part: f64) -> Server {
    let data = data[..(data.len() as f64 * part) as usize].to_vec();
    Server::single(move |_, s| {
        let _ = s.write_all(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n").and_then(|()| s.write_all(&data));
        false
    })
}

fn saved(name: &str, inputs: Vec<Source>) -> (Status, Temp) {
    let path = Temp::new(&format!("avhuggen-{}.mp4", name.replace(' ', "-")));
    let recording = start_as(inputs, Goal::File(path.0.clone()), Keys::default(), Options::default()).unwrap();
    wait(name, &recording, |_| false);
    let status = recording.finish();
    println!("{name}: {status:?}");
    (status, path)
}

type Film = (&'static str, Vec<u8>, bool);
static FILMS: LazyLock<Vec<Film>> = LazyLock::new(films);

fn films() -> Vec<Film> {
    let film = film(SECONDS as usize, &["-map", "0", "-map", "1", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-c:a", "aac", "-f", "matroska"]);
    let bits = "frag_keyframe+empty_moov+default_base_moof";
    // Does the file itself say how long it is?
    vec![
        ("mp4", made(&film, "mp4", &["-f", "mp4", "-movflags", "faststart"]), true),
        ("mkv", made(&film, "mkv", &["-f", "matroska"]), true),
        ("mp4 med index", made(&film, "index", &["-f", "mp4", "-movflags", &format!("{bits}+global_sidx")]), true),
        ("mp4 i bitar", made(&film, "bitar", &["-f", "mp4", "-movflags", bits]), false),
        ("mkv utan längd", made(&film, "live", &["-f", "matroska", "-live", "1"]), false),
        ("ts", made(&film, "ts", &["-f", "mpegts"]), false),
    ]
}

#[test]
fn en_halv_fil_ar_ett_fel_och_en_hel_ar_det_inte() {
    std::thread::scope(|scope| {
        for &(name, ref data, says) in FILMS.iter() {
            scope.spawn(move || {
                // Whole, almost whole, and half.
                for (part, wanted) in [(1.0, false), (0.97, false), (0.5, says)] {
                    if name.starts_with("ts") && part < 1.0 {
                        continue; // There we reconnect.
                    }
                    let what = format!("{name} {part}");
                    let server = closing(data, part);
                    let (status, path) = saved(&what, vec![net(&server.url("/f"))]);
                    if wanted {
                        assert_eq!((status.phase, status.cause, status.error.as_deref()), (Phase::Failed, Some(Cause::Cut), Some(TEXT)), "{what}");
                    } else {
                        assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{what}");
                    }
                    // What came is still there, and can be read.
                    let near = if part == 0.5 { 2.5 } else { 1.0 };
                    assert!((status.seconds - SECONDS * part).abs() < near, "{what}: {}", status.seconds);
                    assert!(super::lines(&path.0).iter().all(|l| !l.pieces.is_empty()), "{what}");
                }
            });
        }
    });
}

/// The sound is before all the video, so the sound is whole although the video is half.
#[test]
fn bilden_saknas_fast_ljudet_ar_helt() {
    let apart = made(&FILMS[0].1, "isar", &["-f", "mp4", "-movflags", "faststart", "-max_interleave_delta", "0", "-chunk_duration", "60000000"]);
    let server = closing(&apart, 0.6);
    let (status, _) = saved("isär", vec![net(&server.url("/f"))]);
    assert_eq!((status.phase, status.cause), (Phase::Failed, Some(Cause::Cut)));
}

/// The next film may not be put after a half one.
#[test]
fn en_halv_film_forst_i_en_lista() {
    let data = &FILMS[1].1;
    let (half, whole) = (closing(data, 0.5), closing(data, 1.0));
    let (status, _) = saved("lista", vec![net(&half.url("/a")), net(&whole.url("/b"))]);
    assert_eq!((status.phase, status.cause), (Phase::Failed, Some(Cause::Cut)));
    assert!(status.seconds < 8.0 && whole.requests().len() <= 1);
    let (a, b) = (closing(data, 1.0), closing(data, 1.0));
    let (status, _) = saved("hel lista", vec![net(&a.url("/a")), net(&b.url("/b"))]);
    assert!(status.phase == Phase::Done && (status.seconds - 2.0 * SECONDS).abs() < 0.5, "{status:?}");
}

/// The same thing when what is playing is saved. The playback itself reports no error.
#[test]
fn det_som_spelas_och_sparas() {
    for (name, data, _) in FILMS.iter().take(2) {
        for (part, phase) in [(1.0, Phase::Done), (0.5, Phase::Failed)] {
            let server = closing(data, part);
            let path = Temp::new(&format!("avhuggen-spelas-{name}-{part}.mkv"));
            let player = player();
            player.change(net(&server.url("/f")));
            player.record(&path.0).unwrap();
            play(&player, name, over);
            let status = player.recording().unwrap();
            println!("{name} {part}: {status:?} {:?}", log(&player));
            assert_eq!((status.phase, player.error()), (phase, None), "{name} {part}");
        }
    }
}
