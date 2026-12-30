//! Switching sound and subtitle while it plays.
use super::*;
use crate::{nat::net, server::{Server, respond}};
use dopeplayer::player::tracks::{Kind, Pick, Wishes};
use dopeplayer::net::{Options, url::Url};
use dopeplayer::player::TextFrom;
use dopeplayer::text::{Align, Content, Cue, Look};

/// Sound number two beeps halfway between the flashes.
fn two_sounds(format: &str, codec: &str) -> Vec<u8> {
    let other = "aevalsrc=if(lt(mod(t+0.5\\,1)\\,0.04)\\,0.8*sin(2*PI*700*t+1)\\,0):s=48000:d=12";
    ffmpeg(
        &["-f", "matroska", "-i", "pipe:0", "-f", "lavfi", "-i", other, "-map", "0:v", "-map", "0:a", "-map", "1:a",
          "-c:v", "copy", "-c:a", codec, "-b:a", "192k", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1",
          "language=swe", "-f", format],
        &film(12, &["-f", "matroska"]),
    )
}

/// When the beeps were heard, in seconds from the first flash.
fn heard(seen: &Seen) -> Vec<f64> {
    let start = seen.flashes[0];
    seen.beeps.iter().map(|&b| if b > start { (b - start).as_secs_f64() } else { -(start - b).as_secs_f64() }).collect()
}

fn same(name: &str, got: &[f64], right: &[f64]) {
    println!("{name}: {got:.3?}");
    assert!(got.len() == right.len() && got.iter().zip(right).all(|(a, b)| (a - b).abs() < 0.03), "{name}: {got:.3?}");
}

#[test]
fn byter_ljud_genast_och_haller_takten() {
    std::thread::scope(|scope| {
        for (format, codec) in [("mpegts", "mp2"), ("mpegts", "ac3"), ("matroska", "aac")] {
            scope.spawn(move || {
                // Three seconds are always read ahead, as in a live stream.
                let live = Live { data: two_sounds(format, codec), at: 0, start: None, seconds: 12.0, lead: 3.0, gap: None };
                // A switch is heard after what is already on its way to the audio device, a quarter of a second.
                let mut step = 0;
                let seen = watch(stream(live), 1.0, |player, _| {
                    let at = player.position().unwrap_or(0.0);
                    let at = at - if format == "mpegts" { 1.4 } else { 0.0 }; // FFmpeg starts TS there.
                    let sounds = || player.choices().into_iter().filter(|c| c.kind == Kind::Audio).collect::<Vec<_>>();
                    if step == 0 && at > 4.1 {
                        let all = sounds();
                        let languages: Vec<_> = all.iter().map(|c| c.language.as_deref().unwrap()).collect();
                        assert_eq!(languages, ["eng", "swe"]);
                        assert!(all.len() == 2 && all[0].selected && !all[1].selected, "{all:?}");
                        assert!(!player.choose_audio(Some((9999, 0))));
                        assert!(player.choose_audio(Some(all[1].id)) && sounds()[1].selected);
                        step = 1;
                    } else if step == 1 && at > 8.1 {
                        player.wish(Wishes { audio: vec!["en".into()], text: vec![] });
                        assert!(player.choose_audio(None) && sounds()[0].selected);
                        step = 2;
                    }
                });
                let name = format!("{format} {codec}");
                assert_eq!((seen.flashes.len(), seen.error.clone(), seen.stats.dropped), (12, None, 0), "{name}");
                same(&name, &heard(&seen), &[0.0, 1.0, 2.0, 3.0, 4.0, 4.5, 5.5, 6.5, 7.5, 9.0, 10.0, 11.0]);
            });
        }
        scope.spawn(|| {
            // The wanted language applies from the first sound.
            let live = Live { data: two_sounds("mpegts", "mp2"), at: 0, start: None, seconds: 12.0, lead: 1.0, gap: None };
            let seen = watch_until(stream(live), 1.0, Duration::from_secs(4), |player, time| {
                if time < Duration::from_millis(5) {
                    player.wish(Wishes { audio: vec!["sv".into()], text: vec![] });
                }
            });
            let heard = heard(&seen);
            same("svenska", &heard[..3], &[0.5, 1.5, 2.5]);
        });
    });
}

#[test]
fn undertexten_foljer_bilden() {
    let list = |mark: &str| {
        let line = |n: usize| format!("{}\n00:00:{n:02},000 --> 00:00:{n:02},600\n{mark}{n}\n\n", n + 1);
        common::Temp::with(&format!("{mark}.srt"), (0..12).map(line).collect::<String>().as_bytes())
    };
    let (swedish, english) = (list("s"), list("e"));
    let data = ffmpeg(
        &["-f", "matroska", "-i", "pipe:0", "-i", &swedish.0, "-i", &english.0, "-map", "0", "-map", "1", "-map", "2",
          "-c", "copy", "-metadata:s:s:0", "language=swe", "-metadata:s:s:1", "language=eng", "-disposition:s:0", "0", "-f", "matroska"],
        &film(12, &["-f", "matroska"]),
    );
    // Every time the text changes: where we were, and what was visible.
    let mut changes: Vec<(f64, String)> = Vec::new();
    let mut step = 0;
    let seen = watch(Source::File(Box::new(Cursor::new(data))), 1.0, |player, time| {
        if time < Duration::from_millis(5) {
            player.wish(Wishes { audio: vec![], text: vec!["sv".into()] });
        }
        let Some(at) = player.position() else { return };
        let text = || match player.text().as_deref().map(|c| &c[0].content) {
            Some(Content::Text(t)) => t.plain(),
            _ => String::new(),
        };
        let now = text();
        if changes.last().map_or("", |c| &c.1) != now {
            changes.push((at, now));
        }
        let texts = || player.choices().into_iter().filter(|c| c.kind == Kind::Text).collect::<Vec<_>>();
        if step == 0 && at > 2.3 {
            // In the middle of a text: the other one shows at once.
            assert!(texts()[0].selected && player.choose_text(Pick::This(texts()[1].id)));
            assert_eq!(text(), "e2");
            step = 1;
        } else if step == 1 && at > 3.8 {
            assert!(player.choose_text(Pick::Off) && texts().iter().all(|t| !t.selected));
            step = 2;
        } else if step == 2 && at > 4.3 {
            assert!(player.choose_text(Pick::Auto) && player.seek(9.2));
            step = 3;
        }
    });
    assert_eq!(seen.error, None);
    println!("{changes:.3?}");
    let right = [
        (0.0, "s0"), (0.6, ""), (1.0, "s1"), (1.6, ""), (2.0, "s2"), (2.3, "e2"), (2.6, ""), (3.0, "e3"), (3.6, ""),
        (9.2, "s9"), (9.6, ""), (10.0, "s10"), (10.6, ""), (11.0, "s11"), (11.6, ""),
    ];
    // The text in the middle of the seek shows only if the file is read from its beginning.
    let got: Vec<_> = changes.iter().filter(|c| c.0 < 9.0 || c.0 > 9.7).collect();
    let right: Vec<_> = right.iter().filter(|c| c.0 < 9.0 || c.0 > 9.7).collect();
    assert_eq!(got.len(), right.len(), "{changes:.3?}");
    for (g, r) in got.iter().zip(&right) {
        assert!(g.1 == r.1 && (g.0 - r.0).abs() < 0.05, "{g:?} i stället för {r:?}");
    }
}

/// Twelve short texts, 0.6 s at the start of each second.
fn list(mark: &str) -> String {
    let line = |n: usize| format!("{}\n00:00:{n:02},000 --> 00:00:{n:02},600\n{mark}{n}\n\n", n + 1);
    (0..12).map(line).collect()
}

/// What is visible: the words, and whether they are at the top.
fn words(player: &Player) -> Vec<(String, bool)> {
    let text = |c: &Cue| match &c.content {
        Content::Text(t) => (t.plain(), t.place.vertical == Align::Start),
        Content::Bitmap(_) => panic!("a picture"),
    };
    player.text().iter().flat_map(|c| c.iter()).map(text).collect()
}

fn wait_for(what: &str, done: impl Fn() -> bool) {
    let start = Instant::now();
    while !done() {
        assert!(start.elapsed() < Duration::from_secs(10), "{what}");
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn egen_undertext_och_tva_samtidigt() {
    let (swedish, own) = (common::Temp::with("inne.srt", list("s").as_bytes()), common::Temp::with("egen.srt", list("e").as_bytes()));
    for format in ["matroska", "mpegts"] {
        // TS counts the time from 1.4 s, but the start of the film is still zero.
        let input = film(12, &["-f", "matroska"]);
        let data = if format == "matroska" {
            ffmpeg(&["-f", "matroska", "-i", "pipe:0", "-i", &swedish.0, "-map", "0", "-map", "1", "-c", "copy", "-metadata:s:s:0", "language=swe",
                "-disposition:s:0", "0", "-f", format], &input)
        } else {
            film(12, &[])
        };
        let mut changes: Vec<(f64, Vec<(String, bool)>)> = Vec::new();
        let (mut step, mut id, mut first) = (0, (0, 0), None);
        let seen = watch(Source::File(Box::new(Cursor::new(data))), 1.0, |player, _| {
            if step == 0 {
                let from = TextFrom::File(own.0.clone().into());
                id = player.add_text(from, Some("eng".into()), Some("Min".into()));
                assert!(player.choose_text(Pick::This(id)), "går att välja innan den är läst");
                step = 1;
            }
            let Some(at) = player.position() else { return };
            let at = at - *first.get_or_insert(at);
            let now = words(player);
            if changes.last().map_or(&[][..], |c| &c.1) != now {
                changes.push((at, now.clone()));
            }
            if format != "matroska" {
                return;
            }
            let texts: Vec<_> = player.choices().into_iter().filter(|c| c.kind == Kind::Text).collect();
            if step == 1 && at > 2.2 {
                assert!(texts.len() == 2 && texts[1].id == id && texts[1].selected && texts[1].name.as_deref() == Some("Min"), "{texts:?}");
                assert!(!player.choose_second_text(Some(id)) && !player.choose_second_text(Some((77, 0))));
                assert!(player.choose_second_text(Some(texts[0].id)) && player.choices().iter().any(|c| c.second && c.id == texts[0].id));
                assert_eq!(words(player), [("e2".into(), false), ("s2".into(), true)]);
                step = 2;
            } else if step == 2 && at > 4.2 {
                player.set_text_look(Look { color: Some([1, 2, 3, 255]), scale: 1.5, ..Look::default() });
                let shown = player.text().unwrap();
                let styled = |c: &Cue| matches!(&c.content, Content::Text(t) if t.scale == Some(1.5) && t.lines[0].spans[0].style.color == Some([1, 2, 3, 255]));
                assert!(shown.len() == 2 && shown.iter().all(styled), "{shown:?}");
                let language = |c: &Cue| if let Content::Text(t) = &c.content { t.language.clone().unwrap_or_default().to_string() } else { String::new() };
                assert_eq!([language(&shown[0]), language(&shown[1])], ["eng", "swe"]);
                assert!(player.choose_second_text(None) && words(player).len() == 1 && player.seek(9.2));
                // The whole file is read, so it shows although we seeked into the middle of it.
                assert_eq!(words(player), [("e9".into(), false)]);
                step = 3;
            }
        });
        assert_eq!(seen.error, None);
        println!("{format}: {changes:.3?}");
        let texts: Vec<_> = changes.iter().filter(|c| c.1.first().is_some_and(|t| t.0.starts_with('e'))).collect();
        assert!(texts.len() >= 7, "{format}");
        for (at, words) in texts {
            let start: f64 = words[0].0[1..].parse().unwrap();
            assert!((start - 0.01..start + 0.65).contains(at), "{format}: {words:?} vid {at}");
        }
        if format == "mpegts" {
            assert!((0..12).all(|n| changes.iter().any(|c| c.1.first().is_some_and(|t| t.0 == format!("e{n}") && (c.0 - f64::from(n)).abs() < 0.06))));
        }
    }
}

#[test]
fn undertext_fran_natet_och_det_som_inte_gar() {
    let server = nat::server::Server::new(|r, s| match r.path.as_str() {
        // Czech in Windows-1250, because the language decides how it is read.
        "/hemlis/cs.srt" => nat::server::respond(s, "200 OK", "", b"1\n00:00:00,000 --> 00:01:00,000\nP\xf8\xedli\x9a \x9elu\x9dou\xe8k\xfd\n"),
        "/hemlis/sida.srt" => nat::server::respond(s, "200 OK", "", b"<html><body>Logga in</body></html>"),
        "/hemlis/trog.srt" => {
            std::thread::sleep(Duration::from_secs(3));
            false
        }
        _ => nat::server::respond(s, "404 Not Found", "", b""),
    });
    let from = |path: &str| TextFrom::Net(Box::new(Url::parse(&server.url(path)).unwrap()), Options::default());
    let data = film(12, &["-f", "matroska"]);
    let open = || Source::File(Box::new(Cursor::new(data.clone())));
    let player = Player::open(open(), Box::new(|| Box::new(Silent::new(1.0))));
    wait_for("bild", || matches!(player.poll(Instant::now()), Poll::Show(_)));
    player.pause(true);
    let texts = || player.choices().iter().filter(|c| c.kind == Kind::Text).count();
    let good = player.add_text(from("/hemlis/cs.srt"), Some("cze".into()), None);
    assert!(player.choose_text(Pick::This(good)));
    wait_for("texten", || player.text().is_some());
    assert_eq!(words(&player)[0].0, "Příliš žluťoučký");
    for (path, why) in [("/hemlis/sida.srt", "no subtitles"), ("/hemlis/404.srt", "404")] {
        let bad = player.add_text(from(path), None, None);
        assert!(bad != good && texts() == 2 && player.choose_second_text(Some(bad)));
        wait_for(why, || texts() == 1);
        let error = player.error().unwrap();
        assert!(error.contains(why) && !error.contains("hemlis") && !player.choose_text(Pick::This(bad)), "{error}");
        assert!(!player.has_failed() && player.text().is_some(), "den andra syns ändå");
    }
    player.add_text(TextFrom::File("/finns/inte.srt".into()), None, None);
    wait_for("filen", || texts() == 1 && player.error().is_some_and(|e| !e.contains("404")));
    // A channel change cancels what is being fetched, and removes our own.
    let before = server.connections();
    player.add_text(from("/hemlis/trog.srt"), None, None);
    wait_for("förbindelsen", || server.connections() > before);
    let start = Instant::now();
    player.change(open());
    wait_for("stängd", || server.open_now() == 0);
    assert!(start.elapsed() < Duration::from_secs(2) && texts() == 0 && player.text().is_none());
}

#[test]
fn loggen_namner_spar_som_inte_gar_att_spela() {
    let log = |source: Source| {
        let (mut log, mut last) = (Vec::new(), 0);
        let mut each = |player: &Player| {
            while let Some((number, _, event)) = player.event(last) {
                last = number;
                log.push(event.to_string());
            }
        };
        let seen = watch(source, 1.0, |player, _| each(player));
        println!("{log:?}");
        // The sound is played, and the viewer must be told why there is no picture.
        let missing = log.iter().find_map(|l| l.strip_prefix("can't play the picture: format "));
        assert_eq!((seen.error, seen.beeps.len()), (missing.map(|f| format!("the picture can't be shown: {f} is not supported")), 3));
        log.retain(|l| ["can't", "skips", "the stream has"].iter().any(|s| l.starts_with(s)));
        log
    };
    let film = film(3, &["-f", "matroska"]);
    let make = |extra: &[&str]| {
        ffmpeg(&[&["-f", "matroska", "-i", "pipe:0", "-map", "0", "-c:a", "aac", "-strict", "-2"], extra].concat(), &film)
    };
    let play = |extra: &[&str]| log(stream(std::io::Cursor::new(make(extra))));
    let old = make(&["-c:v", "vc2", "-f", "mpegts"]);
    let picture = "can't play the picture: format";
    assert_eq!(log(stream(std::io::Cursor::new(old.clone()))), [format!("{picture} 0xd1 drac (Dirac)")]);
    assert_eq!(play(&["-c:v", "prores", "-f", "matroska"]), [format!("{picture} V_PRORES")]);
    assert_eq!(play(&["-c:v", "flv1", "-f", "matroska"]), [format!("{picture} V_MS/VFW/FOURCC FLV1")]);
    let mp4 = ["-movflags", "frag_keyframe+empty_moov", "-f"];
    assert_eq!(play(&[&["-c:v", "png"], &mp4[..], &["mp4"]].concat()), [format!("{picture} mp4v 0x6d")]);
    assert_eq!(play(&[&["-c:v", "prores"], &mp4[..], &["mov"]].concat()), [format!("{picture} apcn (ProRes)")]);
    assert_eq!(play(&["-vn", "-f", "mpegts"]), ["the stream has only sound"]);
    assert_eq!(play(&["-c:v", "copy", "-f", "matroska"]), [""; 0]);

    let server = Server::single(move |r, s| match &r.path[..] {
        "/kalle/m" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-TARGETDURATION:3\n#EXTINF:3,\n1.ts\n#EXT-X-ENDLIST\n"),
        _ => respond(s, "200 OK", "", &old),
    });
    assert_eq!(log(net(&server.url("/kalle/m"))), [format!("{picture} 0xd1 drac (Dirac)")]);
}

/// A subtitle that is counted in pictures gets its frame rate from the film, also when the times are
/// rounded and when it is added before anything is read.
#[test]
fn microdvd_foljer_filmens_bildfrekvens() {
    let words = crate::common::Temp::with("bilder.sub", "{0}{48}Ett\n{4800}{4848}Två\n".as_bytes());
    for (rate, real, format) in [("25", 25.0, "mpegts"), ("24000/1001", 24_000.0 / 1001.0, "matroska"), ("30", 30.0, "matroska")] {
        let data = ffmpeg(&["-f", "lavfi", "-i", &format!("testsrc2=size=320x240:rate={rate}:duration=6"), "-c:v", "mpeg2video", "-f", format], &[]);
        let player = Player::open(Source::File(Box::new(Cursor::new(data))), Box::new(|| Box::new(Silent::new(1.0))));
        let own = player.add_text(TextFrom::File(words.0.clone().into()), None, None);
        assert!(player.choose_text(Pick::This(own)));
        wait_for("texten", || {
            player.poll(Instant::now());
            player.text().is_some()
        });
        let text = player.text().unwrap();
        let right = 48.0 / real * 90_000.0;
        println!("{rate} i {format}: slutar vid {:?}, rätt är {right:.0}", text[0].end);
        assert!((text[0].end.unwrap() as f64 - right).abs() < 2.0);
    }
}

/// The text file is in an AVI. After a seek the one that has already started shows too.
#[test]
fn undertext_i_avi() {
    let film = film(12, &["-c:v", "mpeg4", "-c:a", "ac3", "-f", "avi"]);
    let data = crate::bygge::rebuild(&film, &[crate::bygge::gab2("Svenska", list("s").as_bytes())], |_| {});
    let mut changes: Vec<(f64, String)> = Vec::new();
    let mut step = 0;
    let seen = watch(mp4::whole(&data), 1.0, |player, _| {
        let Some(at) = player.position() else { return };
        let choices = player.choices();
        let Some(text) = choices.iter().find(|c| c.kind == Kind::Text) else { return };
        if step == 0 {
            assert!(player.choose_text(Pick::This(text.id)));
            step = 1;
        } else if step == 1 && at > 2.8 {
            assert!(player.seek(9.2));
            step = 2;
            return; // `at` is the place before the seek.
        }
        let now = words(player).first().map_or(String::new(), |w| w.0.clone());
        if changes.last().is_none_or(|c| c.1 != now) {
            changes.push((at, now));
        }
    });
    assert_eq!(seen.error, None);
    println!("{changes:.3?}");
    changes.retain(|c| !c.1.is_empty());
    let right = [(0.0, "s0"), (1.0, "s1"), (2.0, "s2"), (9.2, "s9"), (10.0, "s10"), (11.0, "s11")];
    assert_eq!(changes.len(), right.len());
    for (got, right) in changes.iter().zip(&right) {
        assert!(got.1 == right.1 && (got.0 - right.0).abs() < 0.25, "{got:?} i stället för {right:?}");
    }
}
