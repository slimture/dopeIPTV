//! Recording of a file that is still being written: everything must be included, and a finished film
//! must not wait.
use super::common::Temp;
use super::server::{Server, file, respond};
use super::spelas::{over, play, player};
use super::{FILM, film, net, pictures};
use dopeplayer::demux::keys::Keys;
use dopeplayer::player::Source;
use dopeplayer::record::{self, Phase, Status};
use std::io::Write;
use std::time::{Duration, Instant, SystemTime};

const SECONDS: f64 = 14.0;
const KINDS: [(&str, &[&str]); 3] = [
    ("ts", &[]),
    ("mkv", &["-f", "matroska"]),
    ("mp4", &["-f", "mp4", "-movflags", "frag_keyframe+delay_moov+default_base_moof"]),
];

fn made(extra: &[&str]) -> Vec<u8> {
    let mut args = FILM.to_vec();
    args.extend(extra);
    film(SECONDS as usize, &args)
}

/// Records everything, in the player or with a connection of its own. Also returns how long it took, and
/// the pictures in the result.
fn recorded(name: &str, input: Source, own: bool) -> (Status, f64, Vec<String>) {
    let out = Temp::unique(".ts");
    let begun = Instant::now();
    if own {
        let recording = record::start(input, &out.0, Keys::default(), &[]).unwrap();
        while !matches!(recording.status().phase, Phase::Done | Phase::Failed) {
            assert!(begun.elapsed() < Duration::from_secs(60), "{name}: {:?}", recording.status());
            std::thread::sleep(Duration::from_millis(10));
        }
        let took = begun.elapsed().as_secs_f64();
        return (recording.status(), took, pictures(&out.0));
    }
    let player = player();
    player.change(input);
    play(&player, name, |p| p.record(&out.0).is_ok());
    play(&player, name, over);
    let took = begun.elapsed().as_secs_f64();
    (player.recording().unwrap(), took, pictures(&out.0))
}

/// All pictures up to and including the last. In the player the first two seconds may be missing: the
/// sound is decoded a bit ahead when the recording starts, and then it waits for the next key frame.
fn check(name: &str, data: &[u8], own: bool, (status, took, ours): (Status, f64, Vec<String>), most: f64) {
    println!("{name}: {:.2} s inspelat på {took:.2} s, {} bilder", status.seconds, ours.len());
    assert_eq!((status.phase, status.dropped, &status.error), (Phase::Done, 0, &None), "{name}: {status:?}");
    let file = Temp::unique(".film");
    std::fs::write(&file.0, data).unwrap();
    let right = pictures(&file.0);
    assert!(right.ends_with(&ours), "{name}: fel bilder");
    let missing = right.len() - ours.len();
    assert!(right.len() == 25 * SECONDS as usize && missing <= if own { 0 } else { 50 }, "{name}: {missing} av {} saknas", right.len());
    assert!(took < most, "{name}: tog {took:.2} s");
}

/// Six seconds exist, and the rest is written in real time.
#[test]
fn en_fil_som_vaxer_spelas_in_till_slutet() {
    std::thread::scope(|scope| {
        for (kind, extra) in KINDS {
            for (own, through_net) in [(false, false), (false, true), (true, false), (true, true)] {
                scope.spawn(move || {
                    let name = format!("{kind}, egen förbindelse {own}, genom nätet {through_net}");
                    let data = made(extra);
                    let all = data.clone();
                    let begun = Instant::now();
                    let size = move |all: usize| ((all as f64 * (6.0 + begun.elapsed().as_secs_f64()) / SECONDS) as usize).min(all);
                    if through_net {
                        let server = Server::single(move |r, s| {
                            let total = size(data.len());
                            let Some((from, _)) = r.range.filter(|r| r.0 < total) else { return respond(s, "416 X", "", b"") };
                            respond(s, "206 X", &format!("Content-Range: bytes {from}-{}/{total}\r\n", total - 1), &data[from..total])
                        });
                        check(&name, &all, own, recorded(&name, net(&server.url("/film")), own), 30.0);
                        return;
                    }
                    let from = Temp::unique(".ts");
                    let mut at = size(data.len());
                    std::fs::write(&from.0, &data[..at]).unwrap();
                    let mut out = std::fs::OpenOptions::new().append(true).open(&from.0).unwrap();
                    let input = Source::File(Box::new(std::fs::File::open(&from.0).unwrap()));
                    std::thread::scope(|scope| {
                        scope.spawn(move || {
                            while at < data.len() {
                                std::thread::sleep(Duration::from_millis(100));
                                let to = size(data.len());
                                out.write_all(&data[at..to]).unwrap();
                                at = to;
                            }
                        });
                        check(&name, &all, own, recorded(&name, input, own), 30.0);
                    });
                });
            }
        }
    });
}

/// No one has written to it for an hour, so there is nothing to wait for.
#[test]
fn en_fardig_film_spelas_in_utan_att_vanta() {
    std::thread::scope(|scope| {
        for (kind, extra) in KINDS {
            for (own, through_net) in [(false, false), (false, true), (true, false), (true, true)] {
                scope.spawn(move || {
                    let name = format!("färdig {kind}, egen förbindelse {own}, genom nätet {through_net}");
                    let data = made(extra);
                    let all = data.clone();
                    if through_net {
                        let server = Server::single(move |r, s| {
                            let dates = "Date: Mon, 28 Dec 2026 12:00:00 GMT\r\nLast-Modified: Mon, 28 Dec 2026 11:00:00 GMT\r\n";
                            let Some((from, _)) = r.range.filter(|r| r.0 < data.len()) else { return file(r, s, &data) };
                            respond(s, "206 X", &format!("{dates}Content-Range: bytes {from}-{}/{}\r\n", data.len() - 1, data.len()), &data[from..])
                        });
                        check(&name, &all, own, recorded(&name, net(&server.url("/film")), own), 1.5);
                        return;
                    }
                    let from = Temp::unique(".ts");
                    std::fs::write(&from.0, &data).unwrap();
                    let input = std::fs::File::options().read(true).write(true).open(&from.0).unwrap();
                    input.set_modified(SystemTime::now() - Duration::from_secs(3600)).unwrap();
                    check(&name, &all, own, recorded(&name, Source::File(Box::new(input)), own), 1.5);
                });
            }
        }
    });
}
