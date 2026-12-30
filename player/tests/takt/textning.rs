//! Closed captions all the way through the player: from the picture, in the order it is shown.
use super::cc::{Coder, EDM, command, descriptor, with_captions};
use super::hls::{Files, pieces, shown};
use super::nat::{net, server::{Server, respond}};
use super::{Seen, common::{Temp, ffmpeg}, film, stream, watch, watch_until};
use dopeplayer::demux::{Codec, Demuxer, ts::TsDemuxer};
use dopeplayer::player::tracks::{Choice, Kind, Pick, Wishes};
use dopeplayer::player::{Player, Source};
use dopeplayer::text::Content;
use std::io::Cursor;
use std::sync::LazyLock;
use std::time::{Duration, Instant};

const FORMATS: [(&str, &[&str]); 3] = [
    ("mpeg2", &[]),
    ("h264", &["-c:v", "libx264", "-preset", "veryfast", "-x264-params", "b-adapt=0:bframes=3:b-pyramid=normal:keyint=25:scenecut=0"]),
    ("hevc", &["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "b-adapt=0:bframes=4:b-pyramid=1:keyint=25:scenecut=0:log-level=none"]),
];

/// One text every second from the first, 0.6 seconds long. Line 21 says `A1` in English in CC1 and `C1`
/// in Spanish in CC3, and the digital one `a1` in service 1.
fn words(seconds: usize, mark: &str, digital: bool) -> Coder {
    let mut coder = Coder::default();
    for n in 1..seconds {
        coder.pop(25 * n, 1, &[(15, 0, &format!("{mark}A{n}"))]);
        coder.line(25 * n + 15, 1, &command(1, EDM));
        coder.pop(25 * n, 3, &[(1, 0, &format!("{mark}C{n}"))]);
        coder.line(25 * n + 15, 3, &command(3, EDM));
        if digital {
            let window = [0x98, 0x20, 74, 105, 7 << 4, 31, 9];
            coder.service(25 * n, 1, &[&window[..], format!("{mark}a{n}").as_bytes()].concat());
            coder.service(25 * n + 15, 1, &[0x8c, 0xff]);
        }
    }
    coder
}

/// The film in the three formats, without captions.
static PLAIN: LazyLock<Vec<Vec<u8>>> = LazyLock::new(|| {
    FORMATS.iter().map(|f| film(8, &[f.1, &["-muxdelay", "0", "-muxpreload", "0"]].concat())).collect()
});

fn captioned(format: usize, about: &[u8], digital: bool) -> Vec<u8> {
    with_captions(&PLAIN[format], about, &words(8, "", digital))
}

fn texts(player: &Player) -> Vec<Choice> {
    player.choices().into_iter().filter(|c| c.kind == Kind::Text).collect()
}

type Changes = Vec<(f64, String)>;

/// Plays and notes where we were every time the text changed.
fn follow(input: Source, mut each: impl FnMut(&Player, f64)) -> (Seen, Changes, f64) {
    let mut changes = Changes::new();
    let mut begun = Vec::new();
    let seen = watch(input, 1.0, |player, _| {
        let Some(at) = player.position() else { return };
        let now = shown(player);
        if changes.last().map_or("", |c| &c.1) != now {
            if !now.is_empty() {
                begun.push(Instant::now());
            }
            changes.push((at, now));
        }
        each(player, at);
    });
    // All texts start at a whole second, and then the picture flashes.
    let near = |t: &Instant| seen.flashes.iter().map(|f| f.max(t).duration_since(*f.min(t)).as_secs_f64()).fold(9.0, f64::min);
    let apart = begun.iter().map(near).fold(0.0, f64::max);
    println!("som mest {:.1} ms från sin bild", apart * 1000.0);
    (seen, changes, apart)
}

fn same(name: &str, got: &Changes, right: &[(f64, String)]) {
    println!("{name}: {got:.3?}");
    assert_eq!(got.len(), right.len(), "{name}: {got:.3?}\n{right:.3?}");
    for (g, r) in got.iter().zip(right) {
        assert!(g.1 == r.1 && (g.0 - r.0).abs() < 0.05, "{name}: {g:?} i stället för {r:?}");
    }
}

fn every(mark: &str, seconds: std::ops::Range<usize>) -> Changes {
    seconds.flat_map(|n| [(n as f64, format!("{mark}{n}")), (n as f64 + 0.6, String::new())]).collect()
}

fn choose(player: &Player, name: &str) -> bool {
    texts(player).iter().find(|c| c.name.as_deref() == Some(name)).is_some_and(|c| player.choose_text(Pick::This(c.id)))
}

#[test]
fn textning_i_alla_format_i_den_ordning_bilden_visas() {
    std::thread::scope(|scope| {
        for (n, (format, _)) in FORMATS.iter().enumerate() {
            let data = captioned(n, &[], true);
            // The test is worth nothing if the pictures are not reordered.
            let mut demuxer = TsDemuxer::new();
            demuxer.push(&data);
            let times: Vec<u64> = std::iter::from_fn(|| demuxer.next_packet()).filter(|p| p.track == 0x100).filter_map(|p| p.pts).collect();
            assert!(times.windows(2).filter(|w| w[1] < w[0]).count() > 40, "{format}");
            let mut inputs = vec![(format!("{format} i TS"), data.clone())];
            if n > 0 {
                for container in ["mp4", "matroska"] {
                    let file = Temp::unique(".film");
                    ffmpeg(&["-f", "mpegts", "-i", "pipe:0", "-c", "copy", "-y", "-f", container, &file.0, "-map", "0", "-t", "0.1", "-f", "null"], &data);
                    inputs.push((format!("{format} i {container}"), file.read()));
                }
            }
            for (name, data) in inputs {
                scope.spawn(move || {
                    let mut found = None;
                    let (seen, changes, apart) = follow(Source::File(Box::new(Cursor::new(data))), |player, at| {
                        let all = texts(player);
                        if found.is_none() && !all.is_empty() {
                            // Nothing is selected by itself.
                            assert!(all.iter().all(|c| !c.selected) && shown(player).is_empty());
                            found = Some(at);
                        }
                        if at < 3.0 && all.len() == 3 && all.iter().all(|c| !c.selected) {
                            let mut names: Vec<_> = all.iter().map(|c| (c.name.clone().unwrap(), c.codec, c.language.clone())).collect();
                            names.sort_by(|a, b| a.0.cmp(&b.0));
                            let right = [("CC1", Codec::Cea608), ("CC3", Codec::Cea608), ("Service 1", Codec::Cea708)];
                            assert_eq!(names, right.map(|(n, c)| (n.to_string(), c, None)));
                            assert!(choose(player, "CC1"));
                        } else if at > 3.8 && at < 5.8 {
                            choose(player, "Service 1");
                        } else if at > 5.8 {
                            choose(player, "CC3");
                        }
                    });
                    assert_eq!((seen.error, seen.stats.shown, seen.stats.dropped), (None, 200, 0), "{name}");
                    assert!(apart < 0.03, "{name}: {apart}");
                    println!("{name}: hittad vid {found:?}");
                    let right = [every("A", 1..4), every("a", 4..6), every("C", 6..8)].concat();
                    same(&name, &changes, &right);
                });
            }
        }
    });
}

#[test]
fn spraket_i_tabellen_valjer_textning() {
    let about = descriptor(&[("eng", true, 1), ("eng", false, 1), ("spa", false, 3)]);
    let data = captioned(1, &about, false);
    std::thread::scope(|scope| {
        for (wish, right) in [("es", Some("C")), ("en", Some("A")), ("sv", None)] {
            let data = data.clone();
            scope.spawn(move || {
                let (seen, changes, apart) = follow(Source::File(Box::new(Cursor::new(data))), |player, at| {
                    if at < 0.2 {
                        player.wish(Wishes { audio: vec![], text: vec![wish.into()] });
                    } else {
                        let all = texts(player);
                        let languages: Vec<_> = all.iter().map(|c| c.language.as_deref().unwrap()).collect();
                        assert_eq!(languages, ["eng", "eng", "spa"]);
                        assert!(all.iter().all(|c| c.hearing_impaired) && all.iter().any(|c| c.selected) == right.is_some());
                    }
                });
                assert!(seen.error.is_none() && apart < 0.03, "{wish}: {apart}");
                // Service 1 is promised but not sent, so line 21 in the same language is used.
                same(wish, &changes, &right.map_or(Vec::new(), |mark| every(mark, 1..8)));
            });
        }
    });
}

#[test]
fn textningen_efter_spolning_och_kanalbyte() {
    let file = |data| Source::File(Box::new(Cursor::new(data)));
    let first = captioned(1, &[], false);
    // A text that is never removed, in a channel that is changed to one without captions.
    let mut stuck = Coder::default();
    stuck.pop(25, 1, &[(15, 0, "STUCK")]);
    let stuck = with_captions(&PLAIN[0], &[], &stuck);
    let second = with_captions(&PLAIN[2], &[], &words(8, "N", false));
    let mut step = 0;
    let mut wait = Instant::now();
    let mut changes = Changes::new();
    let seen = watch_until(file(first), 1.0, Duration::from_secs(30), |player, _| {
        let Some(at) = player.position() else { return };
        let now = shown(player);
        if changes.last().map_or("", |c| &c.1) != now {
            changes.push((at, now.clone()));
        }
        match step {
            0 if choose(player, "CC1") => step = 1,
            1 if at > 2.3 => {
                assert!(now == "A2" && player.seek(5.8));
                step = 2;
            }
            2 if at > 6.3 && at < 6.6 => {
                assert!(now == "A6" && player.seek(0.7));
                step = 3;
            }
            3 if at > 2.3 && at < 2.6 => {
                assert_eq!(now, "A2");
                player.change(file(stuck.clone()));
                step = 4;
            }
            4 if at < 0.9 => {
                // The choice applied to the previous channel.
                assert!(now.is_empty() && texts(player).iter().all(|c| !c.selected), "{now}");
                step = 5;
            }
            5 if at > 1.2 && choose(player, "CC1") => step = 6,
            6 if at > 2.0 => {
                assert_eq!(now, "STUCK");
                player.change(file(PLAIN[1].clone()));
                (step, wait) = (7, Instant::now());
            }
            7 if wait.elapsed() > Duration::from_millis(1500) => {
                assert!(now.is_empty() && texts(player).is_empty(), "{now}");
                player.change(file(second.clone()));
                step = 8;
            }
            8 if at > 1.1 && at < 1.4 && choose(player, "CC1") => step = 9,
            9 if at > 3.3 => {
                assert_eq!(now, "NA3");
                step = 10;
            }
            _ => {}
        }
    });
    println!("{changes:.3?}");
    assert_eq!((step, seen.error), (10, None));
    let words: Vec<&str> = changes.iter().map(|c| c.1.as_str()).filter(|w| !w.is_empty()).collect();
    assert_eq!(words, ["A1", "A2", "A6", "A1", "A2", "STUCK", "NA1", "NA2", "NA3", "NA4", "NA5", "NA6", "NA7"]);
}

#[test]
fn textningens_fordrojning_och_plats() {
    let (seen, changes, apart) = follow(stream(Cursor::new(captioned(0, &[], false))), |player, _| {
        player.delay_text(0.3);
        if texts(player).iter().all(|c| !c.selected) {
            choose(player, "CC3");
        }
        if let Some(cues) = player.text() {
            let Content::Text(text) = &cues[0].content else { panic!("a picture") };
            assert!(text.lines[0].cell.is_some_and(|c| c.0 < 5), "den sänds högst upp");
        }
    });
    assert!(seen.error.is_none() && (apart - 0.3).abs() < 0.03, "{apart}");
    // The text changes together with a picture, and they come every fortieth millisecond.
    let next = |time: f64| (time * 25.0 - 1e-6).ceil() / 25.0;
    same("0,3 s senare", &changes, &every("C", 1..8).into_iter().map(|c| (next(c.0 + 0.3), c.1)).collect::<Vec<_>>());
}

const MASTER: &str = "#EXTM3U\n\
    #EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID=\"c\",NAME=\"English CC\",LANGUAGE=\"en\",INSTREAM-ID=\"CC1\",DEFAULT=YES,AUTOSELECT=YES\n\
    #EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID=\"c\",NAME=\"Español\",LANGUAGE=\"es\",INSTREAM-ID=\"CC3\"\n\
    #EXT-X-STREAM-INF:BANDWIDTH=2000000,CLOSED-CAPTIONS=\"c\"\nbild.m3u8\n";

#[test]
fn textningen_i_spellistan() {
    let mut files = Files::new();
    let count = pieces(&captioned(1, &[], false), "bild", &mut files);
    assert_eq!(count, 8);
    let server = Server::single(move |r, s| match r.path.as_str() {
        "/m" => respond(s, "200 OK", "", MASTER.as_bytes()),
        "/bild.m3u8" => {
            let list: String = (0..count).map(|n| format!("#EXTINF:1,\nbild{n}.ts\n")).collect();
            respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{list}#EXT-X-ENDLIST\n").as_bytes())
        }
        path => respond(s, "200 OK", "", &files[path]),
    });
    let mut early = false;
    let (seen, changes, apart) = follow(net(&server.url("/m")), |player, at| {
        let names: Vec<_> = texts(player).iter().map(|c| (c.name.clone().unwrap(), c.language.clone().unwrap(), c.selected)).collect();
        early |= at < 0.5 && names.len() == 2;
        assert_eq!(names.iter().map(|n| (&n.0[..], &n.1[..])).collect::<Vec<_>>(), [("English CC", "en"), ("Español", "es")]);
        if at < 3.8 {
            assert!(names.iter().all(|n| !n.2), "DEFAULT räcker inte för att visa text");
        } else {
            player.wish(Wishes { audio: vec![], text: vec!["es".into()] });
        }
    });
    assert!(early && seen.error.is_none() && apart < 0.03);
    same("hls", &changes, &every("C", 4..8));
}
