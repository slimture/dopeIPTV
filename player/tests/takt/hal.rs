//! Gaps in the sound while the picture goes on: it must be silent for that long, and each picture must
//! be shown once at the right time.
use super::common::{fair, ffmpeg};
use super::mp4::whole;
use super::nat::{alone, net, server::{Server, live}};
use super::{Seen, check, film, stream, watch, watch_until};
use dopeplayer::player::tracks::Kind;
use std::io::{Cursor, Write};
use std::time::{Duration, Instant};

/// Film where the sound is missing between two times, in seconds.
pub fn holed(seconds: u32, from: f64, to: f64, extra: &[&str]) -> Vec<u8> {
    let drop = format!("noise=drop=gte(pts*tb\\,{from})*lt(pts*tb\\,{to})");
    film(seconds, &[&["-bsf:a", &drop], extra].concat())
}

/// Each picture once and at the right time, and beeps only where there is sound.
fn whole_picture(name: &str, seen: &Seen, seconds: usize, silent: std::ops::Range<usize>) {
    let at: Vec<f64> = seen.shown.iter().map(|s| (*s - seen.shown[0]).as_secs_f64()).collect();
    let most = at.windows(2).skip(1).map(|w| w[1] - w[0]).fold(0.0, f64::max);
    println!("{name}: {} bilder på {:.2} s, som mest {most:.3} s mellan två, {} pip, {:?}", at.len(), seen.length.as_secs_f64(), seen.beeps.len(), seen.stats);
    let frames: Vec<u64> = seen.pts.iter().map(|p| (p - seen.pts[0] + 900) / 3600).collect();
    assert!(frames.iter().copied().eq(0..seconds as u64 * 25), "{name}: {frames:?}");
    assert_eq!((seen.stats.dropped, seen.stats.stalls), (0, 0), "{name}");
    assert_eq!((seen.flashes.len(), seen.beeps.len()), (seconds, seconds - silent.len()), "{name}");
    // Only the flashes with a beep of their own can be compared with it.
    let heard = (0..seconds).filter(|s| !silent.contains(s));
    let errors: Vec<f64> = heard.zip(&seen.beeps).map(|(s, b)| {
        let flash = seen.flashes[s];
        if flash > *b { (flash - *b).as_secs_f64() * 1000.0 } else { -(*b - flash).as_secs_f64() * 1000.0 }
    }).collect();
    println!("{name}: ms efter ljudet {errors:.1?}");
    assert!((0..errors.len()).all(|n| super::on_time(n, errors[n], 30.0)), "{name}: {errors:?}");
    assert!(most < 0.1, "{name}: {most:.3} s mellan två bilder");
    assert!((seen.length.as_secs_f64() - seconds as f64).abs() < 0.6, "{name}: {:?}", seen.length);
}

const KINDS: [(&str, &[&str]); 3] = [("mkv", &["-f", "matroska"]), ("mp4", &["-f", "mp4", "-c:a", "aac"]), ("ts", &["-f", "mpegts"])];

#[test]
fn tystnad_i_halet() {
    fair(|| {
        std::thread::scope(|scope| {
            for (kind, extra) in KINDS {
                for (name, seconds, from, to) in [("1,6 s", 8, 2.2, 3.8), ("10 s", 15, 2.2, 12.2), ("ljudet börjar sent", 9, -9.0, 4.7), ("20 s", 25, 2.2, 22.2)] {
                    scope.spawn(move || {
                        let seen = watch(whole(&holed(seconds, from, to, extra)), 1.0, |_, _| {});
                        let from = if from < 0.0 { 0 } else { 3 };
                        whole_picture(&format!("{kind}, {name}"), &seen, seconds as usize, from..(to + 1.0) as usize);
                    });
                }
            }
        });
    });
}

/// Where in a TS each picture starts, and when it is shown counted from the first.
fn places(data: &[u8]) -> Vec<(usize, f64)> {
    let mut found: Vec<(usize, f64)> = Vec::new();
    let mut first = None;
    for (n, p) in data.chunks_exact(188).enumerate() {
        let pes = &p[4 + if p[3] & 0x20 != 0 { 1 + p[4] as usize } else { 0 }..];
        if p[1] & 0x5f == 0x41 && p[2] == 0 && pes.starts_with(&[0, 0, 1, 0xe0]) {
            let b = |i: usize| u64::from(pes[i]);
            let time = (b(9) >> 1 & 7) << 30 | b(10) << 22 | (b(11) >> 1) << 15 | b(12) << 7 | b(13) >> 1;
            let first = *first.get_or_insert(time);
            found.push((n * 188, (time as f64 - first as f64) / 90000.0));
        }
    }
    found
}

/// The same thing in a live stream, which comes at its own pace.
#[test]
fn tystnad_i_halet_i_en_sandning() {
    fair(|| {
        std::thread::scope(|scope| {
            for (name, seconds, from, to) in [("4 s", 12u32, 3.2, 7.2), ("14 s", 22, 3.2, 17.2)] {
                scope.spawn(move || {
                    let data = holed(seconds, from, to, &[]);
                    let places = places(&data);
                    assert!(places.len() == 25 * seconds as usize, "{}", places.len());
                    let server = Server::single(move |_, s| {
                        let begun = Instant::now();
                        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
                            && live(s, &data, 0, data.len(), || {
                                // Three seconds ahead, by the times in the stream and not by the size.
                                let now = begun.elapsed().as_secs_f64() + 3.0;
                                places.iter().find(|p| p.1 > now).map_or(1.0, |p| p.0 as f64 / data.len() as f64)
                            })
                    });
                    let seen = watch_until(net(&server.url("/1.ts")), 1.0, Duration::from_secs_f64(f64::from(seconds) - 0.5), |_, _| {});
                    let at: Vec<f64> = seen.shown.iter().map(|s| (*s - seen.shown[0]).as_secs_f64()).collect();
                    let most = at.windows(2).skip(1).map(|w| w[1] - w[0]).fold(0.0, f64::max);
                    println!("{name}: {} bilder, som mest {most:.3} s, {} pip, {:?}, {:.1?}", at.len(), seen.beeps.len(), seen.stats, super::errors(&seen));
                    let frames: Vec<u64> = seen.pts.iter().map(|p| (p - seen.pts[0] + 900) / 3600).collect();
                    assert!(frames.windows(2).all(|w| w[1] == w[0] + 1), "{name}: {frames:?}");
                    assert!(frames.len() > 25 * (seconds as usize - 2) && most < 0.15 && seen.stats.stalls == 0, "{name}");
                    // After the gap each beep still belongs to its flash.
                    let late = seen.beeps.iter().filter(|b| **b > seen.shown[0] + Duration::from_secs_f64(to));
                    let late: Vec<f64> = late.map(|b| seen.flashes.iter().map(|f| (*f.max(b) - *f.min(b)).as_secs_f64()).fold(9.0, f64::min)).collect();
                    assert!(late.len() >= 3 && late.iter().all(|l| *l < 0.04), "{name}: {late:.3?}");
                    alone(&server);
                });
            }
        });
    });
}

/// If the picture is missing too it is a jump, as before.
#[test]
fn hopp_nar_bilden_ocksa_saknas() {
    for smooth in [false, true] {
        let mut data = film(4, &[]);
        data.extend(film(4, &["-output_ts_offset", "9.4"]));
        let input = if smooth { stream(Cursor::new(data)) } else { whole(&data) };
        let seen = watch(input, 1.0, |_, _| {});
        check(&format!("båda hoppar, {smooth}"), &seen, 8, 40.0);
        assert!((seen.length.as_secs_f64() - 8.0).abs() < 0.6, "{:?}", seen.length);
    }
}

/// Two identical sounds, where only the first has a gap. Whoever switches in the silence hears the
/// other at once.
#[test]
fn byter_ljud_i_tystnaden() {
    fair(|| {
        let data = film(14, &["-f", "matroska"]);
        let drop = "noise=drop=gte(pts*tb\\,3.2)*lt(pts*tb\\,11.2)";
        let args = ["-i", "pipe:0", "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy", "-bsf:a:0", drop, "-f", "matroska"];
        let data = ffmpeg(&args, &data);
        let mut changed = false;
        let seen = watch(whole(&data), 1.0, |player, _| {
            if !changed && player.position().is_some_and(|p| p > 5.3) {
                let sounds: Vec<_> = player.choices().into_iter().filter(|c| c.kind == Kind::Audio).collect();
                changed = player.choose_audio(Some(sounds[1].id));
            }
        });
        let at: Vec<f64> = seen.beeps.iter().map(|b| (*b - seen.shown[0]).as_secs_f64()).collect();
        println!("pip {at:.2?}, {:?}", seen.stats);
        // 0 to 3, and then from 7: the switch is heard within a second.
        assert!(at.len() == 11 || at.len() == 12, "{at:.2?}");
        assert!(at[4] < 7.1 && at.iter().skip(1).all(|t| (t - t.round()).abs() < 0.04), "{at:.2?}");
        assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.stalls), (350, 0, 0));
    });
}

/// A sound that cannot be played says why. When switching to one that works the error is gone.
#[test]
fn felet_forsvinner_med_ljudet_som_hade_det() {
    fair(|| {
        let args = ["-i", "pipe:0", "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy", "-f", "matroska"];
        let mut data = ffmpeg(&args, &film(12, &["-c:a", "aac", "-f", "matroska"]));
        // The description of the second track's AAC is made into a kind that no one plays (type 3, SSR).
        let found: Vec<usize> = (0..data.len() - 8).filter(|&i| data[i..].starts_with(b"\x63\xa2") && data[i + 3] >> 3 == 2).collect();
        let [_, second] = found[..] else { panic!("{found:?}") };
        data[second + 3] = 3 << 3 | data[second + 3] & 7;
        let (mut step, mut told) = (0, None);
        let seen = watch(whole(&data), 1.0, |player, _| {
            let at = player.position().unwrap_or(0.0);
            let choose = |n: usize| {
                let sounds: Vec<_> = player.choices().into_iter().filter(|c| c.kind == Kind::Audio).collect();
                assert!(player.choose_audio(Some(sounds[n].id)));
            };
            if step == 0 && at > 2.3 {
                assert_eq!(player.error(), None);
                choose(1);
                step = 1;
            } else if step == 1 && at > 5.3 {
                told = player.error();
                choose(0);
                step = 2;
            } else if step == 2 && at > 8.0 {
                assert_eq!(player.error(), None, "felet var {told:?}");
                step = 3;
            }
        });
        println!("{told:?}, {} pip, {:?}", seen.beeps.len(), seen.stats);
        assert!(step == 3 && told.is_some_and(|t| t.starts_with("Sound: ")));
        assert!(seen.error.is_none() && (7..=10).contains(&seen.beeps.len()), "{:?} {}", seen.error, seen.beeps.len());
        assert_eq!((seen.stats.shown, seen.stats.stalls), (300, 0));
    });
}

/// Into the gap, out of it while it is silent, and a pause in the silence.
#[test]
fn spolar_och_pausar_i_tystnaden() {
    fair(|| {
        let data = holed(20, 3.2, 15.2, &["-g", "25", "-f", "matroska"]);
        let mut step = 0;
        let mut since = Instant::now();
        let seen = watch(whole(&data), 1.0, |player, time| {
            let at = player.position().unwrap_or(0.0);
            if step == 0 && time.as_millis() > 1500 {
                assert!(player.seek(8.5));
                (step, since) = (1, Instant::now());
            } else if step == 1 && since.elapsed().as_millis() > 1500 {
                assert!((9.7..10.2).contains(&at), "{at}");
                player.pause(true);
                (step, since) = (2, Instant::now());
            } else if step == 2 && since.elapsed().as_millis() > 1000 {
                assert!((9.7..10.2).contains(&at), "{at}");
                player.pause(false);
                (step, since) = (3, Instant::now());
            } else if step == 3 && since.elapsed().as_millis() > 1000 {
                assert!((10.7..11.2).contains(&at), "{at}");
                assert!(player.seek(16.5));
                step = 4;
            }
        });
        // 0 and 1, then 9, 10 and 11 without sound, and 17 to 19.
        println!("{} blink, {} pip, {:?}", seen.flashes.len(), seen.beeps.len(), seen.stats);
        assert_eq!((step, seen.beeps.len(), seen.stats.dropped, seen.stats.stalls), (4, 5, 0, 0));
        assert!((seen.length.as_secs_f64() - 8.5).abs() < 0.6, "{:?}", seen.length);
    });
}

/// More picture in the gap than may be read ahead. The sound joins in where the picture is.
#[test]
fn halet_ar_storre_an_forradet() {
    let noise = "drawbox=color=white:t=fill:enable=lt(mod(t\\,1)\\,0.04),scale=1280:720,noise=alls=60:allf=t";
    let data = holed(18, 2.2, 14.2, &["-vf", noise, "-q:v", "1", "-g", "1", "-bf", "0", "-f", "matroska"]);
    let rate = data.len() as f64 / 18.0;
    println!("{:.0} MB i hålet", rate * 12.0 / 1e6);
    assert!(rate * 11.0 > (64 << 20) as f64, "för liten film: {rate}");
    let mut most = 0.0f64;
    let seen = watch(whole(&data), 1.0, |player, _| most = most.max(player.buffered()));
    let frames: Vec<u64> = seen.pts.iter().map(|p| (p - seen.pts[0] + 900) / 3600).collect();
    let still = seen.shown.windows(2).skip(1).map(|w| (w[1] - w[0]).as_secs_f64()).fold(0.0, f64::max);
    println!("som mest {:.0} MB i förväg, {still:.3} s still, {:?}, {:.1?}", most * rate / 1e6, seen.stats, super::errors(&seen));
    assert!(frames.iter().copied().eq(0..450), "{frames:?}");
    // The queue gets 64 MB, and outside it lies what the decoder has taken: just under a second.
    assert!(still < 0.25 && seen.stats.stalls == 0 && most * rate < 95e6);
    assert_eq!(seen.beeps.len(), 6);
    let last = seen.flashes[17].max(seen.beeps[5]) - seen.flashes[17].min(seen.beeps[5]);
    assert!(last < Duration::from_millis(40), "{last:?}");
}
