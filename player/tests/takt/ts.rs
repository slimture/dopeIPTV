//! TS i en fil: spolad från början av filen, lokalt och genom nätet.
use super::mp4::{seeks, whole};
use super::nat::{alone, net, server::{Server, file, respond}};
use super::{Seen, common::{Temp, fair}, check, film, watch, watch_until};
use dopeplayer::player::{Player, Poll, Source};
use std::io::Write;
use std::time::Duration;

#[test]
fn spolar_i_ts() {
    fair(spolar_i_ts_en_gang);
}

fn spolar_i_ts_en_gang() {
    // Utfyllt till 2 Mbit/s, så att filen är större än det som läses i början.
    let films = [
        ("vanlig", film(12, &["-g", "50", "-muxrate", "2M"])),
        ("räknaren slår runt", film(12, &["-g", "50", "-muxrate", "2M", "-output_ts_offset", "95437"])),
        ("aac", film(12, &["-g", "50", "-c:a", "aac"])),
    ];
    std::thread::scope(|scope| {
        for (name, data) in &films {
            for through_net in [false, true] {
                scope.spawn(move || {
                    let copy = data.clone();
                    let server = Server::single(move |r, s| file(r, s, &copy));
                    let input = if through_net { net(&server.url("/film.ts")) } else { whole(data) };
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

/// En inspelning på `seconds` som pågår: `ready` sekunder finns redan, och resten skrivs i verklig takt.
pub fn recorded(data: &[u8], seconds: f64, ready: f64, stop: Duration, each: impl FnMut(&Player, Duration)) -> Seen {
    let file = Temp::unique(".ts");
    let place = |time: f64| ((time / seconds * data.len() as f64) as usize).min(data.len());
    std::fs::write(&file.0, &data[..place(ready)]).unwrap();
    let mut out = std::fs::OpenOptions::new().append(true).open(&file.0).unwrap();
    std::thread::scope(|scope| {
        scope.spawn(move || {
            let (begun, mut at) = (std::time::Instant::now(), place(ready));
            while at < data.len() && begun.elapsed() < stop {
                std::thread::sleep(Duration::from_millis(100));
                let to = place(ready + begun.elapsed().as_secs_f64());
                out.write_all(&data[at..to]).unwrap();
                at = to;
            }
        });
        watch_until(Source::File(Box::new(std::fs::File::open(&file.0).unwrap())), 1.0, stop, each)
    })
}

/// Hela filen ryms i det som läses i förväg, så slutet är nått redan när det börjar.
#[test]
fn en_inspelning_som_pagar_tar_inte_slut() {
    fair(|| {
        let data = film(20, &["-g", "25"]);
        std::thread::scope(|scope| {
            scope.spawn(|| {
                let mut lengths = Vec::new();
                let seen = recorded(&data, 20.0, 8.0, Duration::from_secs(30), |player, time| {
                    if lengths.last().is_none_or(|l: &(f64, f64)| time.as_secs_f64() - l.0 > 2.0) {
                        lengths.extend(player.duration().map(|d| (time.as_secs_f64(), d)));
                    }
                });
                println!("längden {lengths:.1?}");
                check("inspelning som pågår", &seen, 20, 30.0);
                assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (500, 0, 0, 0));
                // Längden följer med, högst några sekunder efter.
                assert!(lengths.iter().all(|(time, length)| (length - (8.0 + time).min(20.0)).abs() < 4.0), "{lengths:.1?}");
                assert!(seen.length.as_secs_f64() < 20.6, "{:?}", seen.length);
            });
            scope.spawn(|| {
                // Dit fanns det inget när filen öppnades.
                let mut done = false;
                let seen = recorded(&data, 20.0, 6.0, Duration::from_secs(30), |player, time| {
                    if !done && time.as_secs_f64() > 8.0 {
                        done = player.seek(11.5);
                        assert!(done && player.position() == Some(11.5), "{:?} av {:?}", player.position(), player.duration());
                    }
                });
                // 0 till 7 eller 8, och 12 till 19.
                println!("spolat förbi: {} blink, {:?}", seen.flashes.len(), seen.stats);
                assert!((16..=17).contains(&seen.flashes.len()) && seen.stats.dropped == 0 && seen.stats.damaged == 0, "{:?}", seen.stats);
            });
            scope.spawn(|| {
                // Nästan i kapp: det får stå still ibland, men inte ta slut.
                let mut done = false;
                let seen = recorded(&data, 20.0, 9.0, Duration::from_secs(30), |player, time| {
                    if !done && time.as_secs_f64() > 1.0 {
                        done = player.seek(9.0);
                    }
                });
                println!("nästan i kapp: {} bilder på {:?}, {:?}", seen.shown.len(), seen.length, seen.stats);
                assert!(seen.length.as_secs_f64() > 11.0 && seen.stats.damaged == 0 && seen.stats.dropped <= 1, "{:?}", seen.stats);
                assert_eq!(seen.pts.last().map(|p| (p + 1800) / 3600 % 25), Some(24), "till den sista bilden");
            });
        });
    });
}

/// Ett arkiv som slutar "nu" är större för varje fråga. Det är ändå samma film.
#[test]
fn ett_arkiv_som_vaxer_gar_att_spola() {
    fair(|| {
        let data = film(30, &["-g", "25", "-muxrate", "2M"]);
        let begun = std::time::Instant::now();
        let server = Server::single(move |r, s| {
            let ready = ((15.0 + begun.elapsed().as_secs_f64()) / 30.0).min(1.0);
            file(r, s, &data[..(data.len() as f64 * ready) as usize])
        });
        let mut step = 0;
        let seen = watch_until(net(&server.url("/arkiv.ts")), 1.0, Duration::from_secs(12), |player, time| {
            let at = player.position().unwrap_or(0.0);
            if step == 0 && time.as_secs_f64() > 3.0 {
                assert!(player.seek(10.5));
                step = 1;
            } else if step == 1 && at > 12.6 {
                // Längre än filen var från början, för den växte vid förra hoppet.
                assert!(player.duration().is_some_and(|d| d > 16.0), "{:?}", player.duration());
                assert!(player.seek(16.5));
                step = 2;
            }
        });
        let still = seen.shown.windows(2).map(|w| (w[1] - w[0]).as_secs_f64()).fold(0.0, f64::max);
        println!("{} blink, som mest {still:.2} s still, {} frågor, {:?}", seen.flashes.len(), server.requests().len(), seen.stats);
        assert!(step == 2 && still < 0.5 && seen.stats.damaged == 0 && seen.error.is_none(), "{:?}", seen.error);
        alone(&server);
    });
}

/// Så mycket av filen finns efter så här många sekunder, och med vilket märke.
pub fn growing(data: Vec<u8>, seconds: f64, renames: bool, ready: impl Fn(f64) -> f64 + Send + Sync + 'static) -> Server {
    let begun = std::time::Instant::now();
    Server::single(move |r, s| {
        let total = (data.len() as f64 * (ready(begun.elapsed().as_secs_f64()) / seconds).min(1.0)) as usize;
        let Some((from, _)) = r.range.filter(|r| r.0 < total) else { return respond(s, "416 X", "", b"") };
        let tag = if renames { format!("ETag: \"{total}\"\r\n") } else { String::new() };
        respond(s, "206 X", &format!("{tag}Content-Range: bytes {from}-{}/{total}\r\n", total - 1), &data[from..total])
    })
}

/// Allt som finns är läst långt innan det har visats, och under tiden kommer det mer.
#[test]
fn slutet_av_ett_arkiv_som_vaxer() {
    fair(|| {
        std::thread::scope(|scope| {
            type Ready = fn(f64) -> f64;
            let cases: [(&str, u32, u32, Ready); 4] = [
                ("långt efter", 24, 0, |t| 12.0 + t),
                ("nästan i kapp", 16, 0, |t| 4.0 + t),
                ("sex sekunder i taget", 24, 0, |t| 12.0 + (t / 6.0).floor() * 6.0),
                ("paus", 14, 6, |t| if t < 5.0 { 7.0 } else { 14.0 }),
            ];
            for (name, seconds, pause, ready) in cases {
                for renames in [false, true] {
                    scope.spawn(move || {
                        let server = growing(film(seconds, &["-g", "25", "-muxrate", "2M"]), f64::from(seconds), renames, ready);
                        let mut paused = pause == 0;
                        let seen = watch(net(&server.url("/arkiv.ts")), 1.0, |player, time| {
                            if !paused && time.as_secs() >= 1 {
                                player.pause(true);
                                paused = true;
                            } else if pause > 0 && time.as_secs() >= u64::from(1 + pause) {
                                player.pause(false);
                            }
                        });
                        // Den som är i kapp står stilla vid slutet tills servern har sagt nej tre gånger. Annars aldrig.
                        let near = name == "nästan i kapp";
                        let gaps: Vec<f64> = seen.shown.windows(2).map(|w| (w[1] - w[0]).as_secs_f64()).filter(|g| *g < f64::from(pause.max(5)) - 0.5).collect();
                        let end = gaps.len() - 3;
                        let still = gaps[..end].iter().copied().fold(0.0, f64::max);
                        let over = gaps[end..].iter().copied().fold(0.0, f64::max);
                        let times: Vec<f64> = server.requests().windows(2).map(|w| (w[1].time - w[0].time).as_secs_f64()).collect();
                        println!("{name}, nytt märke {renames}: {} bilder, {still:.2} s still, {over:.2} vid slutet, frågor efter {times:.1?} s, {:?}", seen.shown.len(), seen.stats);
                        assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (u64::from(25 * seconds), 0, 0, u64::from(near)), "{name}");
                        assert!(seen.error.is_none() && still < 0.1 && over < if near { 4.5 } else { 0.1 }, "{name}: {:?}", seen.error);
                        // Högst en fråga varannan sekund, om det inte är märket som ska redas ut.
                        assert!(times.iter().skip_while(|t| **t < 0.5).skip(1).all(|t| *t < 0.1 && renames || *t > 1.9), "{name}: {times:?}");
                        assert!(times.len() < 5 + seconds as usize / 2, "{name}: {times:?}");
                        alone(&server);
                    });
                }
            }
        });
    });
}

/// En färdig film får en enda fråga vid slutet, och tar slut när den sista bilden har synts.
#[test]
fn en_fardig_ts_over_natet_slutar_genast() {
    fair(|| {
        std::thread::scope(|scope| {
            for (seconds, hangs) in [(1, false), (3, false), (8, false), (12, false), (8, true)] {
                scope.spawn(move || {
                    let data = film(seconds, &["-g", "25"]);
                    let server = Server::single(move |r, s| {
                        let over = r.range.is_some_and(|r| r.0 >= data.len());
                        if over && hangs {
                            std::thread::sleep(Duration::from_secs(6));
                            return false;
                        }
                        file(r, s, &data)
                    });
                    let seen = watch(net(&server.url("/film.ts")), 1.0, |_, _| {});
                    let over = seen.length.as_secs_f64() - f64::from(seconds);
                    let first = seen.stats.first_picture;
                    let asked = server.requests().iter().filter(|r| r.range.is_some_and(|r| r.0 > 0)).count();
                    println!("{seconds} s, svarar inte {hangs}: {over:.3} s över, första bilden {first:.1?}, {asked} frågor efter den första, {:?}", seen.stats);
                    assert_eq!((seen.stats.shown, seen.stats.stalls), (u64::from(25 * seconds), 0));
                    assert!(over < 0.25 && seen.error.is_none(), "{seconds}: {over:.3}");
                    alone(&server);
                });
            }
        });
    });
}

/// Tre minuters paus: servern lägger på under tiden, och när det spelar igen är filen dubbelt så stor.
#[test]
#[ignore = "tar tre och en halv minut"]
fn lang_paus_pa_ett_arkiv_som_vaxer() {
    // Mer än vad som får läsas i förväg, så att läsningen verkligen stannar.
    let noise = "drawbox=color=white:t=fill:enable=lt(mod(t\\,1)\\,0.04),scale=1280:720,noise=alls=60:allf=t";
    let data = film(16, &["-vf", noise, "-q:v", "1", "-g", "1", "-bf", "0"]);
    println!("{} MB", data.len() / 1_000_000);
    let begun = std::time::Instant::now();
    let server = Server::single(move |r, s| {
        let _ = s.set_write_timeout(Some(Duration::from_secs(45)));
        let ready = (0.5 + begun.elapsed().as_secs_f64() / 300.0).min(1.0);
        println!("fråga efter {:.0} s, filen är {:.0} %", begun.elapsed().as_secs_f64(), ready * 100.0);
        file(r, s, &data[..(data.len() as f64 * ready) as usize])
    });
    let player = Player::new(Box::new(|| Box::new(super::listening(1.0, Default::default()))));
    player.change(net(&server.url("/arkiv.ts")));
    let start = std::time::Instant::now();
    let (mut times, mut step) = (Vec::new(), 0);
    loop {
        let time = start.elapsed().as_secs();
        assert!(time < 260, "spelaren fastnade: {:?}", player.stats());
        if step == 0 && time >= 2 || step == 1 && time >= 182 {
            step += 1;
            player.pause(step == 1);
        }
        match player.poll(std::time::Instant::now()) {
            Poll::Show(picture) => times.extend(picture.pts),
            Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(5))),
            Poll::Ended => break,
        }
    }
    let frames: Vec<u64> = times.iter().map(|p| (p - times[0] + 900) / 3600).collect();
    println!("{} bilder, {:?}, {:?}", frames.len(), player.stats(), player.error());
    assert!(frames.iter().copied().eq(0..400), "{:?}", frames.last());
    assert_eq!((player.stats().dropped, player.stats().damaged), (0, 0));
    assert!(player.error().is_none() && server.requests().len() > 1);
}

/// En färdig fil slutar när den sista bilden har synts, vad den än heter och hur kort den än är.
#[test]
fn en_fardig_ts_slutar_genast() {
    fair(|| {
        std::thread::scope(|scope| {
            for (seconds, extra) in [(1, &[][..]), (3, &[]), (6, &[]), (6, &["-an"]), (6, &["-vn"])] {
                scope.spawn(move || {
                    let data = film(seconds, extra);
                    let seen = watch(whole(&data), 1.0, |_, _| {});
                    let over = seen.length.as_secs_f64() - f64::from(seconds);
                    println!("{seconds} s {extra:?}: {over:.3} s över, {:?}", seen.stats);
                    assert!(over < 0.25 && seen.stats.stalls == 0, "{seconds} {extra:?}: {over:.3}");
                });
            }
        });
    });
}

/// Två delar i en fil, där bara klockan visar att det är två.
fn joined(first: Vec<u8>, second: Vec<u8>) -> Vec<u8> {
    let mut out = [first, second].concat();
    super::byten::count(&mut out);
    out
}

/// Klockan börjar om eller hoppar mitt i filen. Det ska inte märkas, och det ska gå att spola
/// förbi och tillbaka.
#[test]
fn klockan_hoppar_mitt_i() {
    fair(|| {
        let part = |clock: &str| film(8, &["-g", "25", "-muxrate", "2M", "-output_ts_offset", clock]);
        let films = [
            ("till noll", joined(part("9000"), part("0"))),
            ("samma tid", joined(part("0"), part("0"))),
            ("fram 110 s", joined(part("0"), part("118"))),
            ("bakåt 5 s", joined(part("100"), part("103"))),
        ];
        std::thread::scope(|scope| {
            for (name, data) in &films {
                for through_net in [false, true] {
                    scope.spawn(move || {
                        let copy = data.clone();
                        let server = Server::single(move |r, s| file(r, s, &copy));
                        let input = || if through_net { net(&server.url("/film.ts")) } else { whole(data) };
                        // Rakt igenom: platsen går i takt med verkligheten.
                        let mut places: Vec<(f64, f64)> = Vec::new();
                        let seen = watch(input(), 1.0, |player, time| places.extend(player.position().map(|p| (time.as_secs_f64(), p))));
                        check(&format!("{name}, genom nätet: {through_net}"), &seen, 16, 35.0);
                        assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (400, 0, 0, 0), "{name}");
                        let still = seen.shown.windows(2).map(|w| (w[1] - w[0]).as_secs_f64()).fold(0.0, f64::max);
                        let step = places.windows(2).map(|w| (w[1].1 - w[0].1) - (w[1].0 - w[0].0)).fold(0.0, |a: f64, b| a.max(b.abs()));
                        let asked = server.requests().len();
                        println!("{name}, genom nätet: {through_net}: som mest {still:.3} s mellan två bilder, platsen hoppar {step:.3} s, {asked} frågor");
                        // Två av frågorna är om filen har vuxit, för servern säger inte när den ändrades.
                        assert!(still < 0.12 && step < 0.1 && asked <= 5, "{name}");
                        // Förbi hoppet, tillbaka före det, och strax före så att det spelas igenom.
                        let mut step = 0;
                        let seen = watch(input(), 1.0, |player, _| {
                            let at = player.position().unwrap_or(0.0);
                            let (from, to) = [(1.6, 11.5), (13.6, 2.5), (4.6, 6.5), (f64::MAX, 0.0)][step];
                            if at > from {
                                assert_eq!(player.duration().map(f64::round), Some(16.0), "{name}");
                                assert!(player.seek(to), "{name}");
                                step += 1;
                            }
                        });
                        // 0, 1 | 12, 13 | 3, 4 | 7 till 15
                        check(&format!("{name}, spolat, genom nätet: {through_net}"), &seen, 15, 35.0);
                        assert_eq!((seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (0, 0, 0), "{name}");
                        if through_net {
                            alone(&server);
                        }
                    });
                }
            }
        });
    });
}

/// En inspelning som pågår, där klockan börjar om medan den spelas.
#[test]
fn en_inspelning_som_pagar_dar_klockan_borjar_om() {
    fair(|| {
        let data = joined(film(10, &["-g", "25"]), film(10, &["-g", "25", "-output_ts_offset", "3"]));
        let mut lengths = Vec::new();
        let seen = recorded(&data, 20.0, 8.0, Duration::from_secs(30), |player, time| {
            if lengths.last().is_none_or(|l: &(f64, f64)| time.as_secs_f64() - l.0 > 2.0) {
                lengths.extend(player.duration().map(|d| (time.as_secs_f64(), d)));
            }
        });
        println!("längden {lengths:.1?}");
        check("inspelning där klockan börjar om", &seen, 20, 35.0);
        assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (500, 0, 0, 0));
        assert!(lengths.iter().all(|(time, length)| (length - (8.0 + time).min(20.0)).abs() < 4.0), "{lengths:.1?}");
    });
}

/// En film som är längre än det som läses i förväg. Hoppet hittas ändå, när ingen väntar.
/// Går klockan rätt blir det inga frågor till.
#[test]
fn hoppet_hittas_innan_det_har_lasts() {
    fair(|| {
        let part = |clock: &str| film(120, &["-g", "25", "-muxrate", "1M", "-output_ts_offset", clock]);
        let films = [("samma tid", joined(part("0"), part("0")), 14), ("utan hopp", film(240, &["-g", "25", "-muxrate", "1M"]), 3)];
        std::thread::scope(|scope| {
            for (name, data, most) in &films {
                scope.spawn(move || {
                    let copy = data.clone();
                    let server = Server::single(move |r, s| file(r, s, &copy));
                    let mut step = 0;
                    let mut asked = 0;
                    let seen = watch_until(net(&server.url("/film.ts")), 1.0, Duration::from_secs(9), |player, time| {
                        if step == 0 && time.as_secs_f64() > 4.0 {
                            asked = server.requests().len();
                            println!("{name}: {:?} s efter {asked} frågor", player.duration());
                            assert!(player.duration().is_some_and(|d| (d - 240.0).abs() < 0.2) && asked <= *most, "{name}");
                            assert!(player.seek(200.5));
                            step = 1;
                        }
                    });
                    // 0 till 3 eller 4, och 201 till 204 eller 205.
                    assert!((8..=10).contains(&seen.flashes.len()) && seen.stats.dropped == 0 && seen.stats.damaged == 0 && seen.stats.stalls == 0, "{name}: {} {:?}", seen.flashes.len(), seen.stats);
                    assert!(super::errors(&seen).iter().skip(1).all(|e| e.abs() < 35.0), "{name}: {:?}", super::errors(&seen));
                    alone(&server);
                });
            }
        });
    });
}
