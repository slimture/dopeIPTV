//! Offset, exact seeking, one picture at a time and repeat.
use super::{FILM, errors, film, stream, watch, watch_until};
use dopeplayer::audio::silent::Silent;
use dopeplayer::player::{Player, Poll, Source, tracks::{Kind, Pick, Wishes}};
use std::io::Cursor;
use std::sync::LazyLock;
use std::time::{Duration, Instant};

static MP4: LazyLock<Vec<u8>> = LazyLock::new(|| film(12, &["-f", "mp4"]));

fn file(data: &[u8]) -> Source {
    Source::File(Box::new(Cursor::new(data.to_vec())))
}

#[test]
fn ljudet_forskjuts() {
    std::thread::scope(|scope| {
        for (delay, jump) in [(0.3, false), (-0.3, false), (0.3, true), (-0.4, true)] {
            scope.spawn(move || {
                let mut done = false;
                let seen = watch_until(file(&MP4), 1.0, Duration::from_secs(7), |player, now| {
                    if !done && now > Duration::from_secs(1) {
                        player.delay_audio(delay);
                        done = !jump || player.seek(4.4);
                        assert!(done);
                    }
                });
                let errors = errors(&seen);
                println!("ljudet {delay} s senare, spolat {jump}: {errors:.1?}");
                // After the change the flash shows this much before the beep.
                let rest = &errors[2..];
                assert!(rest.len() >= 3 && rest.iter().all(|e| (e + delay * 1000.0).abs() < 25.0), "{errors:.1?}");
            });
        }
        // More than a second: then it is silent in the beginning instead of the picture jumping.
        scope.spawn(|| {
            let mut told = false;
            let seen = watch(stream(Cursor::new(FILM.clone())), 1.0, |player, _| {
                if !std::mem::replace(&mut told, true) {
                    player.delay_audio(2.4);
                }
            });
            let after = (seen.beeps[0] - seen.flashes[0]).as_secs_f64();
            println!("2,4 s senare: {after:.3} s, {:?}", seen.stats);
            assert!((after - 2.4).abs() < 0.03 && seen.flashes.len() == 12, "{after}");
        });
    });
}

fn silent(data: &[u8]) -> Player {
    Player::open(file(data), Box::new(|| Box::new(Silent::new(1.0))))
}

/// Waits for the next picture and returns its number.
fn next(player: &Player) -> Option<i64> {
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(10) {
        match player.poll(Instant::now()) {
            Poll::Show(picture) => return Some((picture.pts.unwrap() as f64 / 3600.0).round() as i64),
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(5))),
            Poll::Ended => return None,
        }
    }
    panic!("ingen bild");
}

#[test]
fn spolar_till_exakt_bild_och_stegar() {
    for name in ["mp4", "mpegts"] {
        let data = if name == "mp4" { MP4.clone() } else { FILM.clone() };
        let player = silent(&data);
        let first = next(&player).unwrap();
        player.pause(true);
        while !player.can_seek() {
            std::thread::sleep(Duration::from_millis(5));
        }
        // In the middle of a picture it is the one showing, and at the boundary the new one.
        let from = if name == "mp4" { 0.0 } else { player.position().unwrap() - first as f64 / 25.0 };
        for (frame, part) in [(100, 0.5), (3, 0.0), (299, 0.9), (131, 0.02), (0, 0.0), (250, 0.99)] {
            assert!(player.seek(from + (f64::from(frame) + part) / 25.0));
            assert_eq!(next(&player), Some(i64::from(frame) + if name == "mp4" { 0 } else { first }), "{name} {frame}");
        }
        if name != "mp4" {
            continue;
        }
        for frame in 251..262 {
            assert!(player.step(true));
            assert_eq!(next(&player), Some(frame));
            assert!((player.position().unwrap() - frame as f64 / 25.0).abs() < 0.001);
        }
        for frame in (255..261).rev() {
            assert!(player.step(false));
            assert_eq!(next(&player), Some(frame), "bakåt");
        }
        // Past the end: the last picture shows, and then it is over.
        assert!(player.seek(500.0));
        assert_eq!(next(&player), Some(299));
        player.pause(false);
        assert_eq!(next(&player), None);
        assert!(!player.step(true));
    }
}

#[test]
fn i_takt_efter_stegen() {
    let mut steps = 0;
    let seen = watch_until(file(&MP4), 1.0, Duration::from_secs(7), |player, now| {
        // Eight steps from 1.3 to 1.62 s, and then on.
        if now > Duration::from_millis(1300 + steps * 60) && steps < 8 {
            assert!(player.step(true));
            steps += 1;
        } else if steps == 8 && now > Duration::from_millis(2000) {
            player.pause(false);
            steps = 9;
        }
    });
    let errors = errors(&seen);
    println!("efter åtta steg: {errors:.1?}, {:?}", seen.stats);
    assert!(errors.len() >= 5 && errors.iter().all(|e| e.abs() < 25.0), "{errors:?}");
    // The picture does not stand waiting for the sound to play what has already been seen.
    let gap = (seen.flashes[2] - seen.flashes[1]).as_secs_f64();
    assert!((gap - 1.38).abs() < 0.12, "{gap}");
}

#[test]
fn upprepar_fran_a_till_b() {
    let mut told = false;
    let seen = watch_until(file(&MP4), 1.0, Duration::from_secs(6), |player, _| {
        if !told && player.can_seek() {
            told = player.repeat(Some((4.0, Some(5.0)))) && player.seek(4.0);
            assert!(told && !player.repeat(Some((5.0, Some(4.0)))));
        }
    });
    let frames: Vec<i64> = seen.pts.iter().map(|p| *p as i64 / 3600).skip_while(|f| *f < 100).collect();
    let laps: Vec<&[i64]> = frames.chunk_by(|a, b| a < b).collect();
    println!("varv: {:?}", laps.iter().map(|l| (l[0], l.len())).collect::<Vec<_>>());
    assert!(laps.len() >= 4 && laps[..laps.len() - 1].iter().all(|l| l[0] == 100 && l.last() == Some(&124)), "{laps:?}");
    // Without B it starts over from the end.
    let mut told = false;
    let seen = watch_until(file(&MP4), 1.0, Duration::from_secs(4), |player, _| {
        if !told && player.can_seek() {
            told = player.repeat(Some((11.0, None))) && player.seek(11.5);
        }
    });
    let again = seen.pts.windows(2).filter(|w| w[0] == 299 * 3600 && w[1] == 275 * 3600).count();
    assert!(again >= 2, "{:?}", seen.pts);
}

#[test]
fn i_takt_i_annan_fart() {
    std::thread::scope(|scope| {
        for speed in [0.5, 1.5, 2.0, 4.0] {
            scope.spawn(move || {
                let mut told = false;
                let seen = watch_until(file(&MP4), 1.0, Duration::from_secs(9), |player, now| {
                    if !told && now > Duration::from_millis(1500) {
                        player.set_speed(speed);
                        told = true;
                    }
                });
                let errors = errors(&seen);
                let gaps: Vec<f64> = seen.flashes.windows(2).map(|w| (w[1] - w[0]).as_secs_f64() * speed).collect();
                println!("fart {speed}: {errors:.1?}, mellan blinkningarna i strömmen {gaps:.3?}, {:?}", seen.stats);
                // At 4 the beeps are too close to be told apart.
                assert!(speed > 2.0 || errors.len() >= 5 && errors.iter().all(|e| e.abs() < 40.0), "{speed}: {errors:?}");
                assert!(seen.stats.dropped * 20 <= seen.stats.shown, "{speed}: {:?}", seen.stats);
                assert!(gaps[2..].iter().all(|g| (g - 1.0).abs() < 0.15), "{speed}: {gaps:?}");
            });
        }
    });
}

#[test]
fn texten_forskjuts() {
    let words = crate::common::Temp::with("forskjuten.srt", b"1\n00:00:01,000 --> 00:00:01,500\nHej\n");
    let movie = crate::common::Temp::with("forskjuten.mp4", &MP4);
    let data = crate::ffmpeg(&["-i", &movie.0, "-i", &words.0, "-c", "copy", "-f", "matroska"], &[]);
    std::thread::scope(|scope| {
        for delay in [0.0, 0.7, -0.6] {
            let data = &data;
            scope.spawn(move || {
                let mut seen: Vec<f64> = Vec::new();
                watch_until(file(data), 1.0, Duration::from_secs(3), |player, _| {
                    if seen.is_empty() {
                        player.delay_text(delay);
                        let text = player.choices().iter().find(|c| c.kind == Kind::Text).map(|c| c.id);
                        text.map(|id| player.choose_text(Pick::This(id)));
                    }
                    if player.text().is_some() {
                        seen.extend(player.position());
                    }
                });
                let (from, to) = (seen[0], seen[seen.len() - 1]);
                println!("texten {delay} s senare: {from:.3} till {to:.3}");
                assert!((from - 1.0 - delay).abs() < 0.03 && (to - 1.5 - delay).abs() < 0.03, "{delay}: {from} {to}");
            });
        }
    });
}

/// The measurements in `Player::info` against what is seen and heard, and against ffprobe.
#[test]
fn matten_stammer() {
    let movie = crate::common::Temp::with("matten.mp4", &MP4);
    let packets = crate::common::ffprobe(&["-show_packets", "-select_streams", "v"], &movie.0);
    let bytes: f64 = packets.iter().map(|p| p["size"].parse::<f64>().unwrap()).sum();
    let theirs = bytes * 8.0 / 12.0;
    for (delay, speed) in [(0.0, 1.0), (0.4, 1.0), (0.0, 1.5)] {
        let (mut told, mut rates) = (false, Vec::new());
        let mut syncs = Vec::new();
        let seen = watch_until(file(&MP4), 1.0, Duration::from_secs(6), |player, now| {
            if !std::mem::replace(&mut told, true) {
                player.delay_audio(delay);
                player.set_speed(speed);
            }
            let info = player.info();
            if now > Duration::from_secs(2) {
                syncs.push(info.sync.expect("både bild och ljud") * 1000.0);
                rates.extend(info.video_rate);
                assert_eq!((info.container, info.received), (Some("MP4"), 0));
            }
        });
        syncs.sort_by(f64::total_cmp);
        let ours = syncs[syncs.len() / 2];
        let mut real: Vec<f64> = errors(&seen)[1..].iter().map(|e| e * speed + delay * 1000.0).filter(|e| e.abs() < 200.0).collect();
        real.sort_by(f64::total_cmp);
        let rate = rates[rates.len() / 2] as f64;
        println!("{delay} s, fart {speed}: {ours:.1} ms, blinkningarna {real:.1?}; {rate:.0} bit/s mot {theirs:.0}");
        assert!((ours - real[real.len() / 2]).abs() < 15.0, "{ours} {real:?}");
        assert!((rate / theirs - 1.0).abs() < 0.15, "{rate} {theirs}");
    }
}

/// Only forced subtitles, in an MKV with both full and forced ones in the same language.
#[test]
fn bara_tvingade_texter() {
    let words = |text: &str| crate::common::Temp::with(&format!("{text}.srt"), format!("1\n00:00:00,200 --> 00:00:03,500\n{text}\n").as_bytes());
    let (all, some) = (words("Allt"), words("Skylt"));
    let movie = crate::common::Temp::with("tvingad.ts", &film(4, &[]));
    let args = ["-i", &movie.0, "-i", &all.0, "-i", &some.0, "-map", "0", "-map", "1", "-map", "2", "-c", "copy", "-c:s:1", "ass",
        "-metadata:s:s:0", "language=swe", "-metadata:s:s:1", "language=swe", "-disposition:s:1", "forced", "-f", "matroska"];
    let data = crate::ffmpeg(&args, &[]);
    let shown = std::sync::Mutex::new(Vec::new());
    let (mut step, mut whole) = (None, None);
    watch(crate::mp4::whole(&data), 1.0, |player, time| {
        if step.is_none() {
            player.wish(Wishes { audio: vec![], text: vec!["sv".into()] });
        }
        // Off, on, by hand, and on again.
        let at = (time.as_millis() / 700) as usize;
        if step != Some(at) && !player.choices().is_empty() {
            step = Some(at);
            player.only_forced_text(at != 1);
            whole = whole.or_else(|| player.choices().iter().find(|c| c.kind == Kind::Text && !c.forced).map(|c| c.id));
            player.choose_text(if at == 3 { Pick::This(whole.unwrap()) } else { Pick::Auto });
        }
        if let Some(cues) = player.text() {
            let dopeplayer::text::Content::Text(text) = &cues[0].content else { panic!() };
            let mut shown = shown.lock().unwrap();
            if shown.last() != Some(&text.plain()) {
                shown.push(text.plain());
            }
        }
    });
    assert_eq!(*shown.lock().unwrap(), ["Skylt", "Allt", "Skylt", "Allt", "Skylt"]);
}
