//! The older formats in sync, straight ahead and seeked.
use super::mp4::{seeks, whole};
use super::{common::fair, check, film, stream, watch};
use super::bygge::unmixed;
use std::io::Cursor;
use std::time::Duration;

// MP3 in AVI is 27 ms late in itself: the file cannot say how much the encoder added.
#[test]
fn aldre_format_i_takt() {
    fair(aldre_format_i_takt_en_gang);
}

fn aldre_format_i_takt_en_gang() {
    // All films are encoded before the first is played, and they do not start all at once.
    std::thread::scope(|scope| {
        let films: Vec<_> = [
            ("MPEG-4 i AVI", &["-c:v", "mpeg4", "-c:a", "ac3", "-f", "avi"][..]),
            ("Xvid i AVI", &["-c:v", "libxvid", "-bf", "0", "-c:a", "ac3", "-f", "avi"]),
            ("MJPEG i AVI", &["-c:v", "mjpeg", "-pix_fmt", "yuvj420p", "-bf", "0", "-c:a", "ac3", "-f", "avi"]),
            ("DivX 3 i AVI", &["-c:v", "msmpeg4", "-bf", "0", "-c:a", "ac3", "-f", "avi"]),
            ("WMV7 i ASF", &["-c:v", "wmv1", "-bf", "0", "-c:a", "ac3", "-f", "asf"]),
            ("WMV7 och WMA 2 i ASF", &["-c:v", "wmv1", "-bf", "0", "-c:a", "wmav2", "-b:a", "128k", "-f", "asf"]),
            ("WMV7 och WMA 1 i ASF", &["-c:v", "wmv1", "-bf", "0", "-c:a", "wmav1", "-b:a", "128k", "-f", "asf"]),
            ("MPEG-4 i Matroska", &["-c:v", "mpeg4", "-f", "matroska"]),
            ("MPEG-4 i MP4", &["-c:v", "mpeg4", "-movflags", "faststart", "-c:a", "aac", "-f", "mp4"]),
            ("MPEG-4 i TS", &["-c:v", "mpeg4", "-f", "mpegts"]),
            ("MPEG-1 i programström", &["-c:v", "mpeg1video", "-f", "mpeg"]),
            ("MPEG-2 och AC-3 i VOB", &["-c:a", "ac3", "-f", "vob"]),
            ("MPEG-2 och LPCM i VOB", &["-c:a", "pcm_dvd", "-f", "vob"]),
            ("H.264 och AAC i FLV", &["-c:v", "libx264", "-c:a", "aac", "-f", "flv"]),
        ].into_iter().map(|(name, extra)| (name, scope.spawn(move || film(6, extra)))).collect();
        let films: Vec<_> = films.into_iter().map(|(name, film)| (name, film.join().unwrap())).collect();
        for (n, (name, film)) in films.into_iter().enumerate() {
            scope.spawn(move || {
                std::thread::sleep(Duration::from_millis(100 * n as u64));
                let seen = watch(stream(Cursor::new(film)), 1.0, |_, _| {});
                check(name, &seen, 6, 20.0);
                // When and how long it was to the next picture, in ms.
                let gaps: Vec<_> = seen.shown.windows(2).map(|t| ((t[0] - seen.shown[0]).as_millis(), (t[1] - t[0]).as_millis())).filter(|g| g.1 > 60).collect();
                assert_eq!((seen.stats.dropped, seen.stats.damaged), (0, 0), "{name}, uppehåll {gaps:?}, {:?}", seen.pts);
                assert!((149..=150).contains(&seen.stats.shown), "{name}: {}", seen.stats.shown);
            });
        }
    });
}

#[test]
fn spolar_i_aldre_format() {
    fair(spolar_i_aldre_format_en_gang);
}

fn spolar_i_aldre_format_en_gang() {
    std::thread::scope(|scope| {
        for (name, extra) in [
            ("MPEG-4 i AVI", &["-c:v", "mpeg4", "-g", "50", "-c:a", "ac3", "-f", "avi"][..]),
            ("Xvid i AVI", &["-c:v", "libxvid", "-bf", "0", "-g", "50", "-c:a", "ac3", "-f", "avi"]),
            ("DivX 3 i AVI", &["-c:v", "msmpeg4", "-bf", "0", "-g", "50", "-c:a", "ac3", "-f", "avi"]),
            ("WMV7 i ASF", &["-c:v", "wmv1", "-bf", "0", "-g", "50", "-c:a", "ac3", "-f", "asf"]),
            ("WMV7 och WMA 2 i ASF", &["-c:v", "wmv1", "-bf", "0", "-g", "50", "-c:a", "wmav2", "-b:a", "128k", "-f", "asf"]),
            ("MPEG-1 i programström", &["-c:v", "mpeg1video", "-g", "50", "-f", "mpeg"]),
            ("MPEG-2 och AC-3 i VOB", &["-g", "50", "-c:a", "ac3", "-f", "vob"]),
            ("H.264 och AAC i FLV", &["-c:v", "libx264", "-g", "50", "-c:a", "aac", "-f", "flv"]),
        ] {
            scope.spawn(move || {
                let seen = watch(whole(&film(12, extra)), 1.0, seeks(true));
                check(name, &seen, 8, 20.0);
                assert_eq!((seen.stats.damaged, seen.stats.stalls), (0, 0), "{name}");
                assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{name}: {:?}", seen.length);
            });
        }
    });
}

/// The sound lies after all the picture, or before.
#[test]
fn avi_som_inte_ar_varvad() {
    let args = ["-c:v", "mpeg4", "-g", "50", "-b:v", "3M", "-c:a", "ac3", "-f", "avi"];
    let film = film(12, &args);
    std::thread::scope(|scope| {
        for sound_first in [false, true] {
            let data = unmixed(&film, sound_first);
            scope.spawn(move || {
                let name = if sound_first { "ljudet först" } else { "bilden först" };
                let seen = watch(whole(&data), 1.0, |_, _| {});
                check(name, &seen, 12, 20.0);
                assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                let seen = watch(whole(&data), 1.0, seeks(true));
                check(&format!("{name}, spolad"), &seen, 8, 20.0);
                assert_eq!((seen.stats.damaged, seen.stats.stalls), (0, 0), "{name}");
            });
        }
    });
}
