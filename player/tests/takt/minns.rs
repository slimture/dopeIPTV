//! Live streams that are saved in memory: long pause and seeking, and never more than one connection.
//! The recording is tested in tests/inspelning/minnet.rs.
use super::nat::{alone, server::{Server, live}};
use super::{Seen, errors, film, watch_until};
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::{Player, Source};
use std::cell::{Cell, RefCell};
use std::io::Write;
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

const LONG: f64 = 60.0;
static CHANNEL: LazyLock<Arc<Vec<u8>>> = LazyLock::new(|| Arc::new(film(LONG as u32, &[])));

fn kept(address: &str, most: usize) -> Source {
    Source::Net(Box::new(Feed::new(address, Options { timeshift: most, ..Options::default() }).unwrap()))
}

/// A live stream that gives `ahead` seconds at once and then runs in real time.
fn channel(data: Arc<Vec<u8>>, seconds: f64, ahead: f64) -> Server {
    Server::single(move |_, s| {
        let begun = Instant::now();
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
            && live(s, &data, 0, data.len(), || ((begun.elapsed().as_secs_f64() + ahead) / seconds).min(1.0))
    })
}

/// Does the things in turn, each at its time.
type Step<'a> = (f64, Box<dyn FnMut(&Player) + 'a>);
fn play(source: Source, seconds: f64, mut steps: Vec<Step>) -> Seen {
    steps.reverse();
    watch_until(source, 1.0, Duration::from_secs_f64(seconds), |player, time| {
        if steps.last().is_some_and(|s| time.as_secs_f64() >= s.0) {
            (steps.pop().unwrap().1)(player);
        }
    })
}

/// Where the times of the pictures do not connect.
fn jumps(seen: &Seen) -> Vec<f64> {
    seen.pts.windows(2).map(|w| (w[1] as f64 - w[0] as f64) / 90_000.0).filter(|d| !(0.0..0.13).contains(d)).collect()
}

#[test]
fn lang_paus_tappar_inget_och_det_gar_att_spola() {
    let server = channel(CHANNEL.clone(), LONG, 34.0);
    let windows = RefCell::new(Vec::new());
    let look = |p: &Player| windows.borrow_mut().push((p.position().unwrap(), p.window().unwrap()));
    let seen = play(kept(&server.url("/1.ts"), 200 << 20), 21.0, vec![
        (3.0, Box::new(|p| { p.pause(true); look(p) })),
        // The reserve is full, but the live stream keeps coming.
        (9.0, Box::new(|p| { look(p); p.pause(false) })),
        (12.0, Box::new(|p| { look(p); assert!(p.seek(p.window().unwrap().0 + 1.0)) })),
        (15.0, Box::new(|p| { look(p); assert!(p.seek(p.window().unwrap().1)) })),
        (20.0, Box::new(look)),
    ]);
    let w = windows.into_inner();
    println!("plats och fönster: {w:.1?}\nhopp {:.1?}, bild mot ljud {:.0?}, {:?}", jumps(&seen), errors(&seen), seen.stats);
    assert!((5.0..7.0).contains(&(w[1].1.1 - w[0].1.1)), "fönstret växer under pausen");
    assert!((w[2].0 - w[1].0 - 3.0).abs() < 0.3, "ingen fart för att ta igen");
    assert!((3.0..5.0).contains(&(w[3].0 - w[3].1.0)), "från början");
    let jumps = jumps(&seen);
    assert!(jumps.len() == 2 && jumps[0] < -4.0 && jumps[1] > 30.0, "{jumps:?}");
    assert!(seen.stats.reconnects == 0 && errors(&seen).iter().filter(|e| e.abs() > 40.0).count() <= 2, "{:?}", seen.stats); // Right at the seek the flash can lack its beep.
    assert_eq!(server.connections(), 1);
    alone(&server);
}

#[test]
fn spolar_forbi_ett_hopp_i_tiden() {
    let data = [film(7, &["-output_ts_offset", "5000"]), film(20, &[])].concat();
    let server = channel(Arc::new(data), 27.0, 12.0);
    let seen = play(kept(&server.url("/1.ts"), 200 << 20), 15.0, vec![
        (0.5, Box::new(|p| assert!(p.seek(p.window().unwrap().1)))),
        (3.0, Box::new(|p| assert!(p.seek(p.window().unwrap().0 + 4.0)))),
    ]);
    println!("hopp {:.2?}, bild mot ljud {:.0?}, {:?}", jumps(&seen), errors(&seen), seen.stats);
    assert_eq!(jumps(&seen).len(), 2);
    assert!(seen.flashes.len() >= 12 && errors(&seen).iter().filter(|e| e.abs() > 40.0).count() <= 2, "{:?}", seen.stats);
    alone(&server);
}

#[test]
fn minnet_tar_slut_under_pausen() {
    let data = CHANNEL.clone();
    let rate = data.len() as f64 / LONG;
    let server = channel(data, LONG, 34.0);
    let window = Cell::new((0.0, 0.0));
    let seen = play(kept(&server.url("/1.ts"), (rate * 8.0) as usize), 16.0, vec![
        (1.0, Box::new(|p| p.pause(true))),
        (13.0, Box::new(|p| { window.set(p.window().unwrap()); p.pause(false) })),
    ]);
    println!("fönster {:.1?}, {:?}, {:?}", window.get(), seen.stats, seen.error);
    let (from, to) = window.get();
    assert!(to - from < 9.0 && seen.stats.stalls == 0 && seen.error.is_none());
    alone(&server);
}

fn stored(address: &str, most: usize, folder: &std::path::Path, time: Option<f64>) -> Source {
    let options = Options { timeshift: most, timeshift_folder: Some(folder.into()), timeshift_time: time, ..Options::default() };
    Source::Net(Box::new(Feed::new(address, options).unwrap()))
}

/// The texts that are shown, with the place then. The text says which second it is.
fn spoken(player: &Player, texts: &RefCell<Vec<(f64, f64)>>) {
    let text = super::hls::shown(player);
    if let (Some(at), Some(n)) = (player.position(), text.get(1..).and_then(|n| n.parse::<f64>().ok()))
        && texts.borrow().last().is_none_or(|t| t.1 != n)
    {
        texts.borrow_mut().push((at, n));
    }
}

/// How long after the flash each beep comes.
fn after_flash(seen: &Seen) -> Vec<f64> {
    let near = |b: &Instant| seen.flashes.iter().filter(|f| *f <= b).max().map(|f| (*b - *f).as_secs_f64());
    seen.beeps.iter().filter_map(near).map(|d| if d > 0.9 { d - 1.0 } else { d }).collect()
}

#[test]
fn hls_gar_att_pausa_och_spola_langre_an_listan() {
    super::common::fair(langre_an_listan);
}

fn langre_an_listan() {
    // The list reaches six seconds back, and picture, sound and text are separate.
    let files = super::hls::all(60);
    let folder = std::env::temp_dir().join(format!("dope-takt-minns-{}", std::process::id()));
    std::fs::create_dir_all(&folder).unwrap();
    for disk in [false, true] {
        let server = super::hls::serve(files.clone(), 60, 6, Some(Instant::now() - Duration::from_secs(10)));
        let source = if disk { stored(&server.url("/m"), 64 << 20, &folder, None) } else { kept(&server.url("/m"), 64 << 20) };
        let (texts, windows) = (RefCell::new(Vec::new()), RefCell::new(Vec::new()));
        let look = |p: &Player| windows.borrow_mut().push((p.position().unwrap(), p.window(), p.range().unwrap()));
        let sound = |p: &Player, n: usize| {
            let all: Vec<_> = p.choices().into_iter().filter(|c| c.kind == dopeplayer::player::tracks::Kind::Audio).collect();
            assert!(p.choose_audio(Some(all[n].id)));
        };
        let mut steps: Vec<Step> = vec![
            (3.0, Box::new(|p| { look(p); p.pause(true) })),
            // Twice as long as the list reaches.
            (15.0, Box::new(|p| { look(p); p.pause(false) })),
            (18.0, Box::new(|p| { look(p); assert!(p.seek(0.0)) })),
            (21.0, Box::new(|p| { look(p); sound(p, 1); assert!(p.seek(p.window().unwrap().1)) })),
            (25.0, Box::new(look)),
        ];
        steps.reverse();
        let seen = watch_until(source, 1.0, Duration::from_secs(26), |player, time| {
            if time < Duration::from_millis(5) {
                player.wish(dopeplayer::player::tracks::Wishes { audio: vec!["en".into()], text: vec!["sv".into()] });
            }
            spoken(player, &texts);
            if steps.last().is_some_and(|s| time.as_secs_f64() >= s.0) {
                (steps.pop().unwrap().1)(player);
            }
        });
        drop(steps);
        let (texts, w) = (texts.into_inner(), windows.into_inner());
        println!("{texts:.1?}\n{w:.1?}\nhopp {:.1?}, pip {:.2?} {:?}", jumps(&seen), after_flash(&seen), seen.stats);
        assert_eq!((seen.error.clone(), seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (None, 0, 0, 0));
        // The place agrees with what is shown, and nothing is missing after the pause. The time starts at zero
        // four seconds in, where the list began.
        assert!(texts.iter().all(|(at, n)| (at - n + 4.0).abs() < 0.1) && texts.len() > 8, "{texts:?}");
        let jump = jumps(&seen);
        assert!(jump.len() == 2 && jump[0] < -5.0 && jump[1] > 12.0, "{jump:?}");
        assert!((w[2].0 - w[1].0 - 3.0).abs() < 0.3 && w[1].2.1 - w[0].2.1 > 10.0, "{w:?}");
        assert!((w[3].0 - w[3].1.unwrap().0 - 3.0).abs() < 0.4, "från början: {w:?}");
        let sounds = after_flash(&seen);
        assert!(sounds[..8].iter().all(|d| d.abs() < 0.06) && sounds[sounds.len() - 3..].iter().all(|d| (d - 0.5).abs() < 0.05), "{sounds:?}");
        // Each segment has been fetched once.
        let mut paths: Vec<String> = server.requests().iter().map(|r| r.path.clone()).filter(|p| p.ends_with(".ts")).collect();
        let count = paths.len();
        paths.sort();
        paths.dedup();
        assert_eq!(paths.len(), count);
        // In Windows the file has a name until the one writing has closed it.
        let since = std::time::Instant::now();
        while cfg!(windows) && std::fs::read_dir(&folder).unwrap().count() > 0 && since.elapsed().as_secs() < 5 {
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        assert_eq!(std::fs::read_dir(&folder).unwrap().count(), 0, "filerna har inget namn");
        alone(&server);
    }
    std::fs::remove_dir_all(&folder).unwrap();
}

#[test]
fn dash_gar_att_spola_genom_perioderna_med_tak_i_tid() {
    // The list reaches six seconds, and the time is counted from its beginning. The new period comes soon
    // after.
    let server = super::dash::broadcast(super::dash::two_programs(), Instant::now() - Duration::from_secs_f64(34.5));
    let options = Options { timeshift: 64 << 20, timeshift_time: Some(12.0), ..Options::default() };
    let windows = RefCell::new(Vec::new());
    let look = |p: &Player| windows.borrow_mut().push((p.position().unwrap(), p.window().unwrap(), p.range().unwrap()));
    let seen = play(Source::Net(Box::new(Feed::new(&server.url("/t"), options).unwrap())), 26.0, vec![
        (9.0, Box::new(|p| { look(p); assert!(p.seek(8.0)) })),
        (15.0, Box::new(|p| { look(p); assert!(p.seek(1000.0)) })),
        (18.0, Box::new(|p| { look(p); assert!(p.seek(0.0)) })),
        (20.0, Box::new(look)),
    ]);
    let w = windows.into_inner();
    println!("{w:.2?} hopp {:.2?}, bild mot ljud {:.0?}, {:?}", jumps(&seen), errors(&seen), seen.stats);
    assert_eq!((seen.error.clone(), seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (None, 0, 0, 0));
    assert!((w[1].0 - 14.0).abs() < 0.3 && (11.0..13.0).contains(&w[0].0), "tiderna är exakta: {w:?}");
    assert!(w[0].1.0 < 4.0 && (9.0..15.0).contains(&(w[2].2.1 - w[2].2.0)), "taket gäller: {w:?}");
    assert!((w[3].0 - w[2].1.0 - 2.0).abs() < 1.5, "{w:?}");
    assert!(errors(&seen).iter().filter(|e| e.abs() > 40.0).count() <= 3);
    alone(&server);
}

#[test]
fn hls_med_langt_fonster_hamtar_bara_det_som_behovs() {
    // The server has everything from the start, so most of it can stay there.
    let server = super::hls::serve(super::hls::all(60), 60, 60, Some(Instant::now() - Duration::from_secs(40)));
    let (texts, windows) = (RefCell::new(Vec::new()), RefCell::new(Vec::new()));
    let mut steps: Vec<Step> = vec![
        (2.0, Box::new(|p| { windows.borrow_mut().push(p.window().unwrap()); assert!(p.seek(6.0)) })),
        (5.0, Box::new(|p| { windows.borrow_mut().push(p.window().unwrap()); assert!(p.seek(1000.0)) })),
        (8.0, Box::new(|p| { windows.borrow_mut().push(p.window().unwrap()); assert!(p.seek(7.0)) })),
    ];
    steps.reverse();
    let seen = watch_until(kept(&server.url("/m"), 64 << 20), 1.0, Duration::from_secs(11), |player, time| {
        if time < Duration::from_millis(5) {
            player.wish(dopeplayer::player::tracks::Wishes { audio: vec![], text: vec!["sv".into()] });
        }
        spoken(player, &texts);
        if steps.last().is_some_and(|s| time.as_secs_f64() >= s.0) {
            (steps.pop().unwrap().1)(player);
        }
    });
    drop(steps);
    let (texts, w) = (texts.into_inner(), windows.into_inner());
    println!("{texts:.1?}\n{w:.1?}\nhopp {:.1?}, bild mot ljud {:.0?} {:?}", jumps(&seen), errors(&seen), seen.stats);
    assert_eq!((seen.error.clone(), seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (None, 0, 0, 0));
    assert!(texts.iter().all(|(at, n)| (at - n).abs() < 0.25), "{texts:?}");
    assert!(texts.len() >= 9 && w.iter().all(|w| w.0 < 6.0 && w.1 > 36.0), "{w:?}");
    assert_eq!(jumps(&seen).len(), 3);
    alone(&server);
}

#[test]
fn hls_med_avbrott_langre_an_listan() {
    // No one answers between four and eleven seconds. Meanwhile what is saved is played.
    let files = super::hls::all(60);
    let begun = Instant::now();
    let answer = super::hls::answer(files, 60, 6, Some(begun - Duration::from_secs(16)));
    let up = move || !(4.0..11.0).contains(&begun.elapsed().as_secs_f64());
    let server = Server::single(move |r, s| up() && answer(r, s));
    let texts = RefCell::new(Vec::new());
    let mut paused = 0;
    let seen = watch_until(kept(&server.url("/m"), 64 << 20), 1.0, Duration::from_secs(24), |player, time| {
        if time < Duration::from_millis(5) {
            player.wish(dopeplayer::player::tracks::Wishes { audio: vec!["en".into()], text: vec!["sv".into()] });
        }
        spoken(player, &texts);
        if paused == 0 && time.as_secs_f64() > 1.0 || paused == 1 && time.as_secs_f64() > 3.5 {
            paused += 1;
            player.pause(paused == 1);
        } else if paused == 2 && time.as_secs_f64() > 20.0 {
            paused += 1;
            // Across the gap, to what came before it.
            assert!(player.seek(player.window().unwrap().0));
        }
    });
    let texts = texts.into_inner();
    println!("{texts:.1?}\nhopp {:.1?} {:?}", jumps(&seen), seen.stats);
    assert!(seen.error.is_none() && seen.stats.damaged == 0, "{:?}", seen.stats);
    let numbers: Vec<f64> = texts.iter().map(|t| t.1).collect();
    assert!(numbers.windows(2).any(|w| w[1] - w[0] > 2.0) && numbers.windows(2).filter(|w| w[1] < w[0]).count() == 1 && numbers.len() > 10, "{numbers:?}");
    alone(&server);
}

/// A lone file in TS from a server that neither gives the length nor gives ranges ends like a file,
/// with and without memory for seeking, and is not fetched over and over.
#[test]
fn en_fil_utan_langd_tar_slut() {
    let data = film(6, &[]);
    std::thread::scope(|scope| {
        for (name, chunked, most) in [("bitar", true, 0), ("stängs", false, 0), ("bitar med minne", true, 64 << 20), ("stängs med minne", false, 64 << 20)] {
            let data = data.clone();
            scope.spawn(move || {
                let server = Server::single(move |_, s| {
                    use std::io::Write;
                    if !chunked {
                        let _ = s.write_all(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n").and_then(|()| s.write_all(&data));
                        return false;
                    }
                    let head = format!("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n{:x}\r\n", data.len());
                    s.write_all(head.as_bytes()).and_then(|()| s.write_all(&data)).and_then(|()| s.write_all(b"\r\n0\r\n\r\n")).is_ok()
                });
                let begun = Instant::now();
                let seen = super::watch(kept(&server.url("/film.ts"), most), 1.0, |_, _| {});
                println!("{name}: {} blink, {} pip, {} frågor, {:.1} s, {:?} {:?}", seen.flashes.len(), seen.beeps.len(), server.requests().len(), begun.elapsed().as_secs_f64(), seen.stats, seen.error);
                assert_eq!((seen.flashes.len(), seen.beeps.len(), &seen.error, seen.stats.reconnects), (6, 6, &None, 0), "{name}");
                assert!(server.requests().len() <= 2 && begun.elapsed() < Duration::from_secs(9), "{name}");
                alone(&server);
            });
        }
    });
}

/// An MP4 with the header last, from a server that can only give it from the start, must say why it
/// cannot be played.
#[test]
fn huvudet_sist_utan_spolning() {
    let data = film(4, &["-c:v", "libx264", "-c:a", "aac", "-f", "mp4"]);
    for (name, head) in [("med längd", format!("Content-Length: {}\r\n", data.len())), ("stängs", String::new())] {
        let data = data.clone();
        let server = Server::single(move |_, s| {
            use std::io::Write;
            let _ = s.write_all(format!("HTTP/1.1 200 OK\r\n{head}Connection: close\r\n\r\n").as_bytes()).and_then(|()| s.write_all(&data));
            false
        });
        let begun = Instant::now();
        let seen = super::watch(kept(&server.url("/film.mp4"), 0), 1.0, |_, _| {});
        println!("{name}: {:.1} s, {} frågor, {:?} {:?}", begun.elapsed().as_secs_f64(), server.requests().len(), seen.stats, seen.error);
        assert!(seen.error.as_ref().is_some_and(|e| e.contains("header is at the end")), "{name}: {:?}", seen.error);
    }
}

/// Forward to the live edge over and over, at different times within the pictures. A picture always
/// comes, and it does not take long.
#[test]
fn fram_till_sandningen_ger_alltid_bild() {
    std::thread::scope(|scope| {
        for lane in 0..8 {
            scope.spawn(move || {
                let server = channel(CHANNEL.clone(), LONG, 20.0);
                let player = Player::open(kept(&server.url("/1.ts"), 200 << 20), Box::new(|| Box::new(dopeplayer::audio::silent::Silent::new(1.0))));
                let mut worst = Duration::ZERO;
                let run = |seconds: f64, until_picture: bool| {
                    let start = Instant::now();
                    while start.elapsed().as_secs_f64() < seconds {
                        match player.poll(Instant::now()) {
                            dopeplayer::player::Poll::Show(_) if until_picture => return Some(start.elapsed()),
                            dopeplayer::player::Poll::Wait(time) => std::thread::sleep(time.min(Duration::from_millis(5))),
                            _ => {}
                        }
                    }
                    None
                };
                run(1.5, false);
                for n in 0..40 {
                    let (from, to) = player.window().unwrap();
                    assert!(player.seek(if n % 2 == 0 { from + 1.0 } else { to }));
                    let time = run(5.0, true);
                    assert!(time.is_some(), "bana {lane}, hopp {n}: ingen bild vid {to:.2}, {:?}", player.stats());
                    worst = worst.max(time.unwrap());
                    run(0.013 * f64::from((n * 7 + lane * 3) % 23), false);
                }
                println!("längsta väntan på en bild: {worst:?}");
                drop(player);
                alone(&server);
            });
        }
    });
}
