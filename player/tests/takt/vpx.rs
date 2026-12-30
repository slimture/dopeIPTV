//! VP8 and VP9 in sync, from WebM and MP4, and seeked.
use super::{common::fair, check, film, stream, watch};
use dopeplayer::player::Source;
use std::io::Cursor;

const VP9: [&str; 10] = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "1M", "-g", "50"];
const VP8: [&str; 10] = ["-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8", "-b:v", "1M", "-g", "50"];

#[test]
fn vp8_och_vp9_i_takt() {
    fair(vp8_och_vp9_i_takt_en_gang);
}

fn vp8_och_vp9_i_takt_en_gang() {
    std::thread::scope(|scope| {
        for (name, codec, extra) in [
            ("vp9 och opus i webm", &VP9, &["-c:a", "libopus", "-f", "webm"][..]),
            ("vp9 i 10 bitar i mkv", &VP9, &["-pix_fmt", "yuv420p10le", "-profile:v", "2", "-f", "matroska"]),
            ("vp9 och aac i mp4", &VP9, &["-c:a", "aac", "-movflags", "faststart", "-f", "mp4"]),
            ("vp8 och vorbis i webm", &VP8, &["-c:a", "libvorbis", "-f", "webm"]),
        ] {
            scope.spawn(move || {
                let seen = watch(stream(Cursor::new(film(6, &[&codec[..], extra].concat()))), 1.0, |_, _| {});
                check(name, &seen, 6, 20.0);
                assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (150, 0, 0), "{name}");
            });
        }
    });
}

#[test]
fn spolar_med_vp9() {
    fair(spolar_med_vp9_en_gang);
}

fn spolar_med_vp9_en_gang() {
    let film = film(12, &[&VP9[..], &["-f", "webm", "-c:a", "libopus"]].concat());
    let mut forward = false;
    let seen = watch(Source::File(Box::new(Cursor::new(film))), 1.0, |player, time| {
        if !forward && time.as_millis() > 2500 {
            forward = player.seek(8.5);
            assert!(forward);
        }
    });
    // 0, 1, 2 | 9, 10, 11
    check("spolat i vp9", &seen, 6, 20.0);
    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
}
