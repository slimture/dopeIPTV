//! AV1 in sync from files and over the network, and seeked.
use super::dash::dash;
use super::mp4::{FMP4, SECONDS, give, hls, seeks, whole};
use super::nat::{alone, net, server::Server};
use super::{common::fair, check, film, stream, watch};
use std::io::Cursor;

const AV1: [&str; 8] = ["-c:v", "libsvtav1", "-preset", "12", "-crf", "40", "-g", "50"];

fn av1(seconds: u32, extra: &[&str]) -> Vec<u8> {
    film(seconds, &[&AV1[..], extra].concat())
}

#[test]
fn av1_i_takt() {
    fair(av1_i_takt_en_gang);
}

fn av1_i_takt_en_gang() {
    std::thread::scope(|scope| {
        for (name, extra) in [
            ("av1 och opus i webm", &["-c:a", "libopus", "-f", "webm"][..]),
            ("av1 i 10 bitar i mkv", &["-pix_fmt", "yuv420p10le", "-f", "matroska"]),
            ("av1 och aac i mp4", &["-c:a", "aac", "-movflags", "faststart", "-f", "mp4"]),
            ("av1 i ts", &["-f", "mpegts"]),
        ] {
            scope.spawn(move || {
                let seen = watch(stream(Cursor::new(av1(6, extra))), 1.0, |_, _| {});
                check(name, &seen, 6, 20.0);
                assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (150, 0, 0), "{name}");
            });
        }
    });
}

#[test]
fn spolar_med_av1() {
    fair(spolar_med_av1_en_gang);
}

fn spolar_med_av1_en_gang() {
    let common = [&SECONDS[..], &["-c:a", "aac"]].concat();
    let mkv = av1(12, &[&common[..], &["-f", "matroska"]].concat());
    let mp4 = av1(12, &[&common[..], &["-f", "mp4"]].concat());
    let nets = [("dash", dash("dash-av1", &mkv, &[])), ("hls", hls("hls-av1", &mkv, &FMP4))];
    let done = |name: &str, seen: super::Seen| {
        // 0, 1, 2 | 9, 10, 11 | 10, 11
        check(name, &seen, 8, 20.0);
        assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
    };
    std::thread::scope(|scope| {
        // Matroska to a pipe gets no length.
        for (name, data) in [("mkv", &mkv), ("mp4", &mp4)] {
            scope.spawn(move || done(name, watch(whole(data), 1.0, seeks(name == "mp4"))));
        }
        for (name, files) in nets {
            scope.spawn(move || {
                let server = Server::single(move |r, s| give(&files, r, s));
                done(name, watch(net(&server.url("/m")), 1.0, seeks(true)));
                alone(&server);
            });
        }
    });
}
