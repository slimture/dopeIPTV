//! Files that are still being written, in formats other than TS, and finished files in the same
//! formats.
use super::common::fair;
use super::mp4::whole;
use super::nat::{alone, net, server::{Server, file, respond}};
use super::ts::{growing, recorded};
use super::{Seen, film, watch};
use std::time::Duration;

/// To a pipe, so the length of the segment is not in the file. That is how an MKV looks while it is
/// being written.
const MKV: &[&str] = &["-g", "25", "-f", "matroska"];
/// In fragments, with a header that does not say how long it is.
const MP4: &[&str] = &["-g", "25", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof"];

fn still(seen: &Seen) -> f64 {
    seen.shown.windows(2).map(|w| (w[1] - w[0]).as_secs_f64()).fold(0.0, f64::max)
}

#[test]
fn en_inspelning_som_pagar_i_mkv_och_mp4() {
    fair(|| {
        std::thread::scope(|scope| {
            for (name, extra) in [("mkv", MKV), ("mp4", MP4)] {
                for through_net in [false, true] {
                    scope.spawn(move || {
                        let data = film(20, extra);
                        let seen = if through_net {
                            let server = growing(data, 20.0, false, |t| 8.0 + t);
                            let seen = watch(net(&server.url("/film")), 1.0, |_, _| {});
                            alone(&server);
                            seen
                        } else {
                            recorded(&data, 20.0, 8.0, Duration::from_secs(30), |_, _| {})
                        };
                        let name = format!("{name}, genom nätet: {through_net}");
                        println!("{name}: {} bilder på {:.2} s, {:.2} s still, {:?}", seen.shown.len(), seen.length.as_secs_f64(), still(&seen), seen.stats);
                        assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (500, 0, 0, 0), "{name}");
                        assert!(seen.error.is_none() && still(&seen) < 0.1 && seen.length.as_secs_f64() < 20.6, "{name}: {:?} {:?}", seen.error, seen.length);
                    });
                }
            }
        });
    });
}

/// The same formats, but finished: they end when the last picture has been shown.
#[test]
fn en_fardig_mkv_och_mp4_slutar_genast() {
    let kinds = [
        ("mkv till ett rör", MKV),
        ("mp4 i bitar", MP4),
        ("mp4 i bitar utan register", &["-g", "25", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof+skip_trailer"]),
        ("mp4", &["-g", "25", "-f", "mp4"]),
    ];
    fair(|| {
        std::thread::scope(|scope| {
            for (name, extra) in kinds {
                for (seconds, through_net) in [(1, false), (8, false), (1, true), (8, true)] {
                    scope.spawn(move || {
                        let data = film(seconds, extra);
                        let seen = if through_net {
                            let server = Server::single(move |r, s| file(r, s, &data));
                            let seen = watch(net(&server.url("/film")), 1.0, |_, _| {});
                            alone(&server);
                            seen
                        } else {
                            watch(whole(&data), 1.0, |_, _| {})
                        };
                        let over = seen.length.as_secs_f64() - f64::from(seconds);
                        println!("{name}, {seconds} s, genom nätet {through_net}: {over:.3} s över, {:?}", seen.stats);
                        assert_eq!((seen.stats.shown, seen.stats.stalls), (u64::from(25 * seconds), 0), "{name}");
                        assert!(over < 0.25 && seen.error.is_none(), "{name}, {seconds}: {over:.3} {:?}", seen.error);
                    });
                }
            }
        });
    });
}

/// The server has already said no when it is paused near the end. During the pause the file grows.
#[test]
fn paus_nara_slutet_av_en_fil_som_vaxer() {
    fair(|| {
        std::thread::scope(|scope| {
            for (name, extra) in [("ts", &["-g", "25", "-muxrate", "2M"][..]), ("mkv", MKV), ("mp4", MP4)] {
                scope.spawn(move || {
                    let server = growing(film(14, extra), 14.0, false, |t| if t < 7.0 { 7.0 } else { 14.0 });
                    // Three seconds are left when the pause starts.
                    let seen = watch(net(&server.url("/film")), 1.0, |player, time| player.pause((4.0..10.0).contains(&time.as_secs_f64())));
                    println!("{name}: {} bilder på {:.2} s, {:?}", seen.shown.len(), seen.length.as_secs_f64(), seen.stats);
                    assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (350, 0, 0), "{name}");
                    assert!(seen.error.is_none() && seen.length.as_secs_f64() < 21.0, "{name}: {:?}", seen.length);
                    alone(&server);
                });
            }
        });
    });
}

/// If the server says that the file is old one request is enough. Otherwise there can be one more just
/// before the end.
#[test]
fn en_gammal_film_far_en_enda_fraga_vid_slutet() {
    fair(|| {
        std::thread::scope(|scope| {
            for (changed, most) in [("Last-Modified: Mon, 28 Dec 2026 11:00:00 GMT\r\n", 1), ("Last-Modified: Mon, 28 Dec 2026 11:59:50 GMT\r\n", 2), ("", 2)] {
                scope.spawn(move || {
                    let data = film(8, &["-g", "25"]);
                    let server = Server::single(move |r, s| {
                        let Some((from, _)) = r.range.filter(|r| r.0 < data.len()) else { return file(r, s, &data) };
                        let head = format!("Date: Mon, 28 Dec 2026 12:00:00 GMT\r\n{changed}Content-Range: bytes {from}-{}/{}\r\n", data.len() - 1, data.len());
                        respond(s, "206 X", &head, &data[from..])
                    });
                    let seen = watch(net(&server.url("/film.ts")), 1.0, |_, _| {});
                    let over = seen.length.as_secs_f64() - 8.0;
                    let end = server.requests().iter().filter(|r| r.time.duration_since(server.requests()[0].time) > Duration::from_secs(1)).count();
                    println!("{changed:?}: {end} frågor vid slutet, {over:.3} s över");
                    assert_eq!((seen.stats.shown, seen.stats.stalls, end), (200, 0, most));
                    assert!(over < 0.25 && seen.error.is_none(), "{over:.3}");
                });
            }
        });
    });
}
