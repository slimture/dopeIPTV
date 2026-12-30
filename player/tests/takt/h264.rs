//! H.264 in sync: from TS, MKV and MP4, seeked and cut, and over the network as a live stream in
//! segments with a discontinuity and with channel changes.
use super::nat::{alone, channel, net, pieces, server::{Server, respond}};
use super::{check, on_time, common::{Temp, fair, ffmpeg}, errors, film, stream, watch};
use dopeplayer::audio::silent::Silent;
use dopeplayer::player::{Player, Poll, Source};
use std::io::{Cursor, Read};
use std::sync::Arc;
use std::time::{Duration, Instant};

const H264: [&str; 6] = ["-c:v", "libx264", "-preset", "veryfast", "-g", "25"];

#[test]
fn h264_i_takt() {
    fair(h264_i_takt_en_gang);
}

fn h264_i_takt_en_gang() {
    std::thread::scope(|scope| {
        for (name, extra) in [
            ("h264 i ts", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25"][..]),
            ("h264 med fält i ts", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-flags", "+ildct+ilme"]),
            ("h264 utan b-bilder i ts", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-bf", "0", "-tune", "zerolatency"]),
            ("h264 i 4:4:4", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-pix_fmt", "yuv444p"]),
            ("h264 i 4:4:4 med fält", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-pix_fmt", "yuv444p", "-flags", "+ildct+ilme"]),
            ("h264 förlustfritt", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-qp", "0"]),
            ("h264 i mkv", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-f", "matroska"]),
            ("h264 och aac i mp4", &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-c:a", "aac", "-movflags", "faststart", "-f", "mp4"]),
        ] {
            scope.spawn(move || {
                let seen = watch(stream(Cursor::new(film(6, extra))), 1.0, |_, _| {});
                check(name, &seen, 6, 20.0);
                // Fields become whole frames, twice as many and evenly spread.
                let twice = if name.contains("fält") { 2 } else { 1 };
                assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (150 * twice, 0, 0), "{name}");
                assert!(seen.pts.windows(2).all(|w| w[1] - w[0] == 3600 / twice), "{name}: {:?}", seen.pts);
            });
        }
    });
}

#[test]
fn spolar_med_h264() {
    fair(spolar_med_h264_en_gang);
}

fn spolar_med_h264_en_gang() {
    std::thread::scope(|scope| {
        for (name, extra) in [("mkv", &["-f", "matroska"][..]), ("mp4", &["-c:a", "aac", "-f", "mp4"])] {
            scope.spawn(move || {
                let film = film(12, &[&["-c:v", "libx264", "-preset", "veryfast", "-g", "50"][..], extra].concat());
                // Forward to 8.5 after two seconds, then back to 9.5 at 11.5.
                let (mut forward, mut back) = (false, false);
                let seen = watch(Source::File(Box::new(Cursor::new(film))), 1.0, |player, time| {
                    if !forward && time.as_millis() > 2500 {
                        forward = player.seek(8.5);
                        assert!(forward, "{name}");
                    } else if !back && player.position().is_some_and(|p| p > 11.5) {
                        back = player.seek(9.5);
                    }
                });
                assert!(back, "{name}");
                // 0, 1, 2 | 9, 10, 11 | 10, 11
                check(&format!("spolat i h264 i {name}"), &seen, 8, 20.0);
                assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{name}: {:?}", seen.length);
            });
        }
    });
}

/// Cut halfway between two key frames, with B pictures: what is only to be decoded is not shown,
/// although the pictures change places on the way.
#[test]
fn klippt_h264_borjar_dar_den_ska() {
    fair(klippt_h264_borjar_dar_den_ska_en_gang);
}

fn klippt_h264_borjar_dar_den_ska_en_gang() {
    let whole = film(8, &["-c:v", "libx264", "-preset", "veryfast", "-g", "50", "-c:a", "aac", "-f", "mp4"]);
    let source = Temp::with("oklippt-h264.mp4", &whole);
    let cut = Temp::new("klippt-h264.mp4");
    ffmpeg(&["-ss", "2.6", "-i", &source.0, "-c", "copy", "-y", &cut.0, "-t", "0.1", "-f", "null"], &[]);
    let seen = watch(Source::File(Box::new(Cursor::new(cut.read()))), 1.0, |_, _| {});
    // Flashes at 3, 4, 5, 6 and 7. From 2.6 to 8 it is 135 pictures.
    check("klippt h264", &seen, 5, 20.0);
    assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (135, 0, 0));
    assert!((seen.length.as_secs_f64() - 5.4).abs() < 0.3, "{:?}", seen.length);
}

#[test]
fn hls_direkt_med_h264_och_ett_avbrott() {
    // Five seconds of one broadcast, then another with other times.
    let seconds = ["-force_key_frames", "expr:gte(t,n_forced)"];
    let mut all = pieces(&film(5, &[&H264[..], &seconds].concat()));
    let change = all.len();
    all.extend(pieces(&film(9, &[&H264[..], &seconds, &["-output_ts_offset", "3"]].concat())));
    assert_eq!((change, all.len()), (5, 14));
    let begun = Instant::now();
    let server = Server::single(move |r, s| {
        if !r.path.ends_with(".m3u8") {
            return respond(s, "200 OK", "", &all[r.path[1..].parse::<usize>().unwrap()]);
        }
        let end = (4 + begun.elapsed().as_secs() as usize).min(all.len());
        let first = end - 4;
        let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{first}\n");
        for n in first..end {
            text += if n == change { "#EXT-X-DISCONTINUITY\n" } else { "" };
            text += &format!("#EXTINF:1,\n/{n}\n");
        }
        text += if end == all.len() { "#EXT-X-ENDLIST\n" } else { "" };
        respond(s, "200 OK", "", text.as_bytes())
    });
    let seen = watch(net(&server.url("/tv.m3u8")), 1.0, |_, _| {});
    // Starts three segments from the end, that is at number 1.
    check("hls med h264 och avbrott", &seen, 13, 30.0);
    assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0));
    assert_eq!(seen.stats.shown, 13 * 25);
    alone(&server);
}

/// The channels start in the middle of a group of pictures: what comes before the first key frame is
/// never shown, and the picture still comes quickly.
#[test]
fn kanalbyten_med_h264() {
    let data = Arc::new(film(16, &H264));
    let begun = Instant::now() - Duration::from_secs(2);
    let server = Server::single(move |_, s| channel(s, &data, begun, 1.5, 99.0));
    let sink = || -> Box<dyn dopeplayer::audio::Sink> { Box::new(Silent::new(1.0)) };
    let player = Player::open(net(&server.url("/0")), Box::new(sink));
    let mut times = Vec::new();
    for number in 1..=8 {
        let start = Instant::now();
        while player.stats().first_picture.is_none() || start.elapsed() < Duration::from_millis(600) {
            assert!(start.elapsed() < Duration::from_secs(5), "{:?}", player.error());
            match player.poll(Instant::now()) {
                Poll::Show(_) => {}
                Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(2))),
                Poll::Ended => panic!("{:?}", player.error()),
            }
        }
        times.push(player.stats().first_picture.unwrap());
        assert_eq!(player.stats().damaged, 0);
        player.change(net(&server.url(&format!("/{number}"))));
    }
    drop(player);
    let ms: Vec<String> = times.iter().map(|t| format!("{:.1}", t.as_secs_f64() * 1000.0)).collect();
    println!("h264, från byte till bild, utan nätets fördröjning: {} ms", ms.join(" "));
    assert!(times.iter().all(|t| *t < Duration::from_millis(500)));
    alone(&server);
}

/// Gives a little at a time, as the network does.
struct Trickle(Cursor<Vec<u8>>);

impl Read for Trickle {
    fn read(&mut self, out: &mut [u8]) -> std::io::Result<usize> {
        let most = out.len().min(7 * 188);
        self.0.read(&mut out[..most])
    }
}

/// A broadcast that changes video format midway, without an interruption: each decoder gets only its
/// own, and no picture is shown broken. What was read in the same piece as the change can be lost,
/// hence the small pieces.
#[test]
fn byter_bildformat_mitt_i() {
    std::thread::scope(|scope| {
        for h264_first in [false, true] {
            scope.spawn(move || {
                let (first, second) = if h264_first { (&H264[..], &[][..]) } else { (&[][..], &H264[..]) };
                let mut data = film(6, first);
                data.extend(film(6, &[second, &["-output_ts_offset", "6"]].concat()));
                let seen = watch(stream(Trickle(Cursor::new(data))), 1.0, |_, _| {});
                let name = if h264_first { "h264 och sedan mpeg2" } else { "mpeg2 och sedan h264" };
                let errors = errors(&seen);
                println!("{name}: ms efter ljudet: {errors:.1?}; {:?}", seen.stats);
                let between: Vec<_> = seen.flashes.windows(2).map(|w| (w[1] - w[0]).as_millis()).collect();
                assert_eq!((seen.error.as_ref(), seen.flashes.len()), (None, 12), "{name}: ms mellan blinkningarna {between:?}, {:?}", seen.stats);
                // At the splice the new film starts a picture or two wrong, and the first beep can disappear when the
                // sound is corrected to match.
                assert!(errors.iter().enumerate().all(|(n, e)| n == 6 || on_time(n, *e, 20.0)), "{name}: {errors:?}");
                assert!(seen.stats.shown >= 295 && seen.stats.dropped <= 2 && seen.stats.damaged == 0, "{name}: {:?}", seen.stats);
            });
        }
    });
}
