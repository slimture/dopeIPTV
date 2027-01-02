//! HLS with separate sound and subtitles: choice, switching, seeking in a live stream and sound without
//! a container. Always on one connection.
use super::nat::{alone, net, server::{Request, Server, respond}};
use super::{Seen, check, common::{Temp, fair, ffmpeg}, film, watch, watch_until};
use dopeplayer::demux::{Demuxer, ts::TsDemuxer};
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::tracks::{Kind, Pick, Wishes};
use dopeplayer::player::{Player, Source};
use dopeplayer::text::Content;
use std::collections::HashMap;
use std::net::TcpStream;
use std::time::{Duration, Instant};

pub type Files = HashMap<String, Vec<u8>>;

/// Splits a film into segments of one second: `namn0.ts` and so on.
pub fn pieces(film: &[u8], name: &str, files: &mut Files) -> usize {
    let folder = Temp::unique(&format!("-hls-{name}"));
    std::fs::create_dir_all(&folder.0).unwrap();
    let to = format!("{}/%d.ts", folder.0);
    ffmpeg(&["-i", "pipe:0", "-c", "copy", "-copyts", "-f", "segment", "-segment_time", "1", "-y", &to, "-f", "null"], film);
    let count = std::fs::read_dir(&folder.0).unwrap().count();
    for n in 0..count {
        files.insert(format!("/{name}{n}.ts"), std::fs::read(format!("{}/{n}.ts", folder.0)).unwrap());
    }
    std::fs::remove_dir_all(&folder.0).unwrap();
    count
}

/// AAC in ADTS with beeps `shift` seconds after each whole second, in segments with the time first,
/// where the film starts at `zero`.
fn bare(seconds: usize, shift: &str, zero: u64, name: &str, files: &mut Files) {
    let sound = format!("aevalsrc=if(lt(mod(t+{shift}\\,1)\\,0.04)\\,0.8*sin(2*PI*700*t+1)\\,0):s=48000:d={seconds}");
    let data = ffmpeg(&["-f", "lavfi", "-i", &sound, "-c:a", "aac", "-f", "adts"], &[]);
    let (mut at, mut frame) = (0, 0u64);
    let mut out: Vec<Vec<u8>> = vec![Vec::new(); seconds];
    while at < data.len() {
        let size = usize::from(data[at + 3] & 3) << 11 | usize::from(data[at + 4]) << 3 | usize::from(data[at + 5] >> 5);
        let piece = &mut out[((frame * 1024 / 48_000) as usize).min(seconds - 1)];
        if piece.is_empty() {
            // The first frame is the encoder's priming. RFC 8216, 3.4.
            let time = (zero + frame * 1920).wrapping_sub(1920) & ((1 << 33) - 1);
            let owner = b"com.apple.streaming.transportStreamTimestamp\0";
            let length = owner.len() + 8;
            piece.extend([b"ID3\x04\0\0\0\0\0".as_slice(), &[length as u8 + 10], b"PRIV\0\0\0", &[length as u8], b"\0\0", owner].concat());
            piece.extend(time.to_be_bytes());
        }
        piece.extend(&data[at..at + size]);
        (at, frame) = (at + size, frame + 1);
    }
    out.into_iter().enumerate().for_each(|(n, data)| drop(files.insert(format!("/{name}{n}.ts"), data)));
}

/// One text per second, 0.6 seconds long. The clock in the file starts at one hour.
fn words(seconds: usize, mark: &str, zero: u64, files: &mut Files) {
    let cue = |n: usize, hour: usize| format!("{hour:02}:{:02}:{:02}.000 --> {hour:02}:{:02}:{:02}.600\n{mark}{n}\n\n", n / 60, n % 60, n / 60, n % 60);
    for n in 0..seconds {
        let text = format!("WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:{zero},LOCAL:01:00:00.000\n\n{}", cue(n, 1));
        files.insert(format!("/{mark}{n}.ts"), text.into_bytes());
    }
    files.insert(format!("/hel-{mark}"), format!("WEBVTT\n\n{}", (0..seconds).map(|n| cue(n, 0)).collect::<String>()).into_bytes());
}

const MASTER: &str = "#EXTM3U\n\
    #EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"English\",LANGUAGE=\"en\",DEFAULT=YES,AUTOSELECT=YES,URI=\"en.m3u8\"\n\
    #EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"Svenska\",LANGUAGE=\"sv\",AUTOSELECT=YES,URI=\"sv.m3u8\"\n\
    #EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"t\",NAME=\"Svenska\",LANGUAGE=\"sv\",URI=\"s.m3u8\"\n\
    #EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"t\",NAME=\"English\",LANGUAGE=\"en\",URI=\"hel.m3u8\"\n\
    #EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"t\",NAME=\"Trasig\",LANGUAGE=\"fi\",URI=\"trasig.m3u8\"\n\
    #EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO=\"a\",SUBTITLES=\"t\"\nbild.m3u8\n";

/// Everything for a film: the picture separately, two sounds and two subtitles.
pub fn all(seconds: usize) -> Files {
    all_from(seconds, "900")
}

/// With the clock in the stream at a time of its own.
fn all_from(seconds: usize, clock: &str) -> Files {
    let mut files = Files::new();
    let picture = film(seconds as u32, &["-an", "-force_key_frames", "expr:gte(t,n_forced)", "-output_ts_offset", clock]);
    assert_eq!(pieces(&picture, "bild", &mut files), seconds);
    let mut demuxer = TsDemuxer::new();
    demuxer.push(&files["/bild0.ts"]);
    let zero = std::iter::from_fn(|| demuxer.next_packet()).filter_map(|p| p.pts).min().unwrap();
    bare(seconds, "0", zero, "en", &mut files);
    bare(seconds, "0.5", zero, "sv", &mut files);
    words(seconds, "s", zero, &mut files);
    words(seconds, "e", zero, &mut files);
    files
}

/// `end` is how many seconds have been sent. A film is complete from the start.
pub fn serve(files: Files, seconds: usize, window: usize, begun: Option<Instant>) -> Server {
    Server::single(answer(files, seconds, window, begun))
}

pub fn answer(files: Files, seconds: usize, window: usize, begun: Option<Instant>) -> impl Fn(&Request, &mut TcpStream) -> bool {
    move |r, s| {
        if r.path == "/m" {
            return respond(s, "200 OK", "", MASTER.as_bytes());
        }
        if r.path == "/hel.m3u8" {
            return respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:{seconds}\n#EXTINF:{seconds},\nhel-e\n#EXT-X-ENDLIST\n").as_bytes());
        }
        let Some(name) = r.path.strip_suffix(".m3u8").filter(|n| *n != "/trasig") else {
            return match files.get(&r.path) {
                Some(data) => respond(s, "200 OK", "", data),
                None => respond(s, "404 Not Found", "", b""),
            };
        };
        let end = begun.map_or(seconds, |b| (b.elapsed().as_secs() as usize).min(seconds));
        let first = end.saturating_sub(window);
        let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{first}\n");
        (first..end).for_each(|n| text += &format!("#EXTINF:1,\n{}{n}.ts\n", &name[1..]));
        text += if end == seconds { "#EXT-X-ENDLIST\n" } else { "" };
        respond(s, "200 OK", "", text.as_bytes())
    }
}

pub fn shown(player: &Player) -> String {
    match player.text().as_deref().map(|c| &c[0].content) {
        Some(Content::Text(t)) => t.plain(),
        _ => String::new(),
    }
}

fn beeps(seen: &Seen) -> Vec<f64> {
    let start = seen.flashes[0];
    seen.beeps.iter().map(|&b| if b > start { (b - start).as_secs_f64() } else { -(start - b).as_secs_f64() }).collect()
}

fn same(got: &[f64], right: &[f64]) {
    println!("{got:.3?}");
    assert!(got.len() == right.len() && got.iter().zip(right).all(|(a, b)| (a - b).abs() < 0.04), "{got:.3?}");
}

#[test]
fn hls_byter_ljud_och_text_som_ligger_for_sig() {
    let server = serve(all(12), 12, 12, None);
    let (mut step, mut changes) = (0, Vec::<(f64, String)>::new());
    let seen = watch(net(&server.url("/m")), 1.0, |player, _| {
        let Some(at) = player.position() else { return };
        let now = shown(player);
        if changes.last().map_or("", |c| &c.1) != now {
            changes.push((at, now));
        }
        let of = |kind| player.choices().into_iter().filter(|c| c.kind == kind).collect::<Vec<_>>();
        let (sounds, texts) = (of(Kind::Audio), of(Kind::Text));
        if step == 0 && at > 2.2 {
            let names: Vec<_> = sounds.iter().chain(&texts).map(|c| (c.name.clone().unwrap(), c.selected)).collect();
            let names: Vec<_> = names.iter().map(|n| (n.0.as_str(), n.1)).collect();
            assert_eq!(names, [("English", true), ("Svenska", false), ("Svenska", false), ("English", false), ("Trasig", false)]);
            // A text that does not exist disturbs nothing.
            assert!(player.choose_text(Pick::This(texts[2].id)));
            step = 1;
        } else if step == 1 && at > 4.2 {
            assert!(player.choose_audio(Some(sounds[1].id)) && player.choose_text(Pick::This(texts[0].id)));
            step = 2;
        } else if step == 2 && at > 8.2 {
            assert!(sounds[1].selected && player.choose_audio(Some(sounds[0].id)) && player.choose_text(Pick::This(texts[1].id)));
            step = 3;
        }
    });
    assert_eq!((seen.flashes.len(), seen.error.clone(), seen.stats.dropped, seen.stats.stalls), (12, None, 0, 0));
    same(&beeps(&seen), &[0.0, 1.0, 2.0, 3.0, 4.0, 4.5, 5.5, 6.5, 7.5, 9.0, 10.0, 11.0]);
    println!("{changes:.3?}");
    let right: Vec<(f64, String)> = (4..12)
        .flat_map(|n| {
            let mark = if n < 8 { "s" } else { "e" };
            let start = if n == 4 { 4.2 } else { n as f64 };
            let whole = vec![(start, format!("{mark}{n}")), (n as f64 + 0.6, String::new())];
            if n == 8 { vec![(8.0, "s8".into()), (8.2, "e8".into()), (8.6, String::new())] } else { whole }
        })
        .collect();
    // Right at the switch it may be empty for a short while.
    let short: Vec<bool> = changes.windows(2).map(|w| w[0].1.is_empty() && w[1].0 - w[0].0 < 0.03).chain([false]).collect();
    let mut short = short.into_iter();
    changes.retain(|_| !short.next().unwrap());
    assert_eq!(changes.len(), right.len(), "{changes:.3?}");
    for (g, r) in changes.iter().zip(&right) {
        assert!(g.1 == r.1 && (g.0 - r.0).abs() < 0.1, "{g:?} i stället för {r:?}");
    }
    println!("{} frågor på {} förbindelser", server.requests().len(), server.connections());
    alone(&server);
}

/// The viewer is far behind the live stream, and the player has already fetched past a discontinuity
/// when the sound is switched. The new sound must start where the viewer is, and the picture notice
/// nothing.
#[test]
fn hls_byter_ljud_fore_ett_avbrott_som_redan_ar_hamtat() {
    const BREAK: usize = 14;
    const SECONDS: usize = 23;
    let mut files = all(BREAK);
    for (name, data) in all_from(SECONDS - BREAK, "3000") {
        let at = name.find(|c: char| c.is_ascii_digit()).unwrap_or(0);
        if let Ok(n) = name[at..].trim_end_matches(".ts").parse::<usize>() {
            files.insert(format!("{}{}.ts", &name[..at], n + BREAK), data);
        }
    }
    std::thread::scope(|scope| {
        // The last one has everything saved when the sound is switched, because then the live stream has
        // ended.
        for (way, timeshift, over) in [("direkt", 0, 3), ("sparat", 64 << 20, 15), ("sparat och slut", 64 << 20, 3)] {
            let files = files.clone();
            scope.spawn(move || {
                let begun = Instant::now();
                let server = Server::single(move |r, s| {
                    if let Some(data) = files.get(&r.path) {
                        return respond(s, "200 OK", "", data);
                    }
                    let Some(name) = r.path.strip_suffix(".m3u8") else { return respond(s, "200 OK", "", MASTER.as_bytes()) };
                    let end = (SECONDS - 3 + begun.elapsed().as_secs() as usize).min(SECONDS);
                    let mut text = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-START:TIME-OFFSET=0\n".to_string();
                    for n in 0..end {
                        text += if n == BREAK { "#EXT-X-DISCONTINUITY\n" } else { "" };
                        text += &format!("#EXTINF:1,\n{}{n}.ts\n", &name[1..]);
                    }
                    text += if end == SECONDS && begun.elapsed().as_secs() >= over { "#EXT-X-ENDLIST\n" } else { "" };
                    respond(s, "200 OK", "", text.as_bytes())
                });
                let feed = Feed::new(&server.url("/m"), Options { timeshift, ..Options::default() }).unwrap();
                let (mut step, mut places) = (0, Vec::<f64>::new());
                let seen = watch(Source::Net(Box::new(feed)), 1.0, |player, time| {
                    let Some(at) = player.position() else { return };
                    places.push(at);
                    let sound = |n: usize| player.choices().into_iter().filter(|c| c.kind == Kind::Audio).nth(n).unwrap().id;
                    if step == 0 && at > 3.2 {
                        assert!(player.buffered() > 15.0, "{way}: avbrottet ska vara hämtat, {} vid {time:?}", player.buffered());
                        assert!(player.choose_audio(Some(sound(1))));
                        step = 1;
                    } else if step == 1 && at > 8.2 {
                        assert!(player.choose_audio(Some(sound(0))));
                        step = 2;
                    } else if step == 2 && at > 11.2 {
                        assert!(player.choose_audio(Some(sound(1))));
                        step = 3;
                    }
                });
                let still = seen.shown.windows(2).map(|w| w[1] - w[0]).max().unwrap();
                let (first, last) = (places.first().unwrap(), places.last().unwrap());
                let jump = places.windows(2).map(|w| (w[1] - w[0]).abs()).fold(0.0, f64::max);
                println!("{way}: {first:.1} till {last:.1}, största hoppet {jump:.2} s, bilden still som mest {still:?}, {:?}", seen.stats);
                let right = [0.0, 1.0, 2.0, 3.0, 3.5, 4.5, 5.5, 6.5, 7.5, 9.0, 10.0, 11.0].into_iter().chain((11..SECONDS).map(|n| n as f64 + 0.5));
                same(&beeps(&seen), &right.collect::<Vec<_>>());
                assert_eq!((seen.flashes.len(), &seen.error, seen.stats.dropped, seen.stats.stalls), (SECONDS, &None, 0, 0), "{way}");
                assert!(jump < 0.3 && still < Duration::from_millis(200), "{way}: {jump} {still:?}");
                alone(&server);
            });
        }
    });
}

/// A film where parts are missing goes on anyway, with picture and sound in the same pace.
#[test]
fn hls_film_med_bitar_som_saknas() {
    fair(hls_film_med_bitar_som_saknas_en_gang);
}

fn hls_film_med_bitar_som_saknas_en_gang() {
    let files = all(10);
    std::thread::scope(|scope| {
        // If only the sound is missing it is silent for that long, and each picture is shown.
        for (name, gone, flashes, beeping) in [
            ("bilden", vec!["/bild4.ts"], 9, 10), ("ljudet", vec!["/en4.ts"], 10, 9), ("båda", vec!["/bild4.ts", "/en4.ts", "/bild5.ts", "/en5.ts"], 8, 8),
            ("den första", vec!["/bild0.ts", "/en0.ts"], 9, 9), ("sist", vec!["/bild9.ts", "/en9.ts"], 9, 9),
        ] {
            let mut files = files.clone();
            gone.iter().for_each(|g| drop(files.remove(*g).unwrap()));
            scope.spawn(move || {
                let server = serve(files, 10, 10, None);
                let mut told = Vec::new();
                let begun = Instant::now();
                let seen = watch(net(&server.url("/m")), 1.0, |player, _| {
                    let after = told.last().map_or(0, |t: &(u64, String)| t.0);
                    told.extend(player.event(after).map(|e| (e.0, e.2.to_string())));
                });
                let frames: Vec<u64> = seen.pts.iter().map(|p| (p - seen.pts[0]) / 3600).collect();
                let white = |f: &u64| f.is_multiple_of(25);
                if name == "ljudet" {
                    assert!(frames.iter().copied().eq(0..250) && seen.stats.stalls == 0, "{frames:?} {:?}", seen.stats);
                }
                println!("{name}: {} blink, {} pip, {:.1} s, {:?}", seen.flashes.len(), seen.beeps.len(), begun.elapsed().as_secs_f64(), seen.stats);
                assert_eq!((seen.flashes.len(), seen.beeps.len(), &seen.error), (flashes, beeping, &None), "{name}");
                // Each beep must have its white picture.
                let near = |b: &Instant| seen.shown.iter().zip(&frames).any(|(s, f)| white(f) && s.max(b).duration_since(*s.min(b)).as_millis() < 40);
                assert!(seen.beeps.iter().filter(|b| !near(b)).count() <= beeping.saturating_sub(flashes), "{name}");
                let words: Vec<_> = told.iter().filter(|t| t.1.contains("missing")).collect();
                assert!(!words.is_empty() && words.iter().all(|w| w.1.contains("404") && !w.1.contains(".ts")), "{told:?}");
                alone(&server);
            });
        }
    });
}

#[test]
fn hls_direkt_med_onskat_sprak_och_spolning_bakat() {
    // Sent for 40 seconds, and the list reaches all the way.
    let server = serve(all(60), 60, 60, Some(Instant::now() - Duration::from_secs(40)));
    let mut step = 0;
    let mut texts = Vec::new();
    let seen = watch_until(net(&server.url("/m")), 1.0, Duration::from_secs(13), |player, time| {
        if time < Duration::from_millis(5) {
            player.wish(Wishes { audio: vec!["swe".into()], text: vec!["swe".into()] });
        }
        let Some(at) = player.position() else { return };
        let text = shown(player);
        if !text.is_empty() && !texts.contains(&(step, text.clone())) {
            assert!((at - text[1..].parse::<f64>().unwrap() - 0.3).abs() < 0.4, "{text} vid {at}");
            texts.push((step, text));
        }
        if step == 0 && time.as_millis() > 3000 {
            let (from, to) = player.window().unwrap();
            println!("vid {at:.2}, mellan {from} och {to}");
            assert!(player.can_seek() && player.duration().is_none());
            assert!((39.0..41.0).contains(&at) && from == 1.0 && (37.0..=41.0).contains(&to));
            assert!(player.seek(5.4));
            step = 1;
        } else if step == 1 && time.as_millis() > 7000 {
            assert!((8.5..9.7).contains(&at), "{at}");
            assert!(player.seek(1000.0));
            step = 2;
        }
    });
    println!("{texts:?} {:?}", seen.stats);
    assert_eq!((seen.error.clone(), seen.stats.dropped, seen.stats.damaged), (None, 0, 0));
    let count = |step| texts.iter().filter(|t| t.0 == step).count();
    assert!(count(0) >= 3 && count(1) >= 4 && count(2) >= 5);
    // Only Swedish sound: each beep is half a second from its flash.
    for beep in &seen.beeps[1..seen.beeps.len() - 1] {
        let near = seen.flashes.iter().map(|&f| (f.max(*beep) - f.min(*beep)).as_secs_f64()).min_by(f64::total_cmp).unwrap();
        assert!((near - 0.5).abs() < 0.06 || near > 0.6, "{near}");
    }
    assert!(!server.requests().iter().any(|r| r.path.starts_with("/en")));
    println!("första bilden {:?}, {} frågor på {} förbindelser", seen.stats.first_picture, server.requests().len(), server.connections());
    alone(&server);
}

#[test]
fn webbradio_utan_forpackning() {
    for (codec, format) in [("aac", "adts"), ("libmp3lame", "mp3"), ("ac3", "ac3")] {
        let sound = "aevalsrc=if(lt(mod(t\\,1)\\,0.04)\\,0.8*sin(2*PI*700*t+1)\\,0):s=48000:d=3";
        let data = ffmpeg(&["-f", "lavfi", "-i", sound, "-c:a", codec, "-b:a", "128k", "-f", format], &[]);
        let server = Server::single(move |_, s| respond(s, "200 OK", "", &data));
        let seen = watch(net(&server.url("/radio")), 1.0, |_, _| {});
        assert_eq!((seen.beeps.len(), &seen.error), (3, &None), "{format}");
        alone(&server);
    }
}

#[test]
fn hls_med_ljudet_i_dolby_utan_ts() {
    // The same path as AAC, but with another format in the segments.
    let mut files = all(4);
    let sound = "aevalsrc=if(lt(mod(t\\,1)\\,0.04)\\,0.8*sin(2*PI*700*t+1)\\,0):s=48000:d=4";
    let data = ffmpeg(&["-f", "lavfi", "-i", sound, "-c:a", "ac3", "-b:a", "192k", "-f", "ac3"], &[]);
    let tag = files["/en0.ts"][..10 + 10 + 45 + 8].to_vec();
    // Frames of 768 bytes and 32 ms, in segments where only the first has a tag.
    let piece = 768 * 31;
    for n in 0..4 {
        let part = &data[(n * piece).min(data.len())..if n == 3 { data.len() } else { (n + 1) * piece }];
        files.insert(format!("/en{n}.ts"), [if n == 0 { &tag[..] } else { &[] }, part].concat());
    }
    let server = serve(files, 4, 4, None);
    let seen = watch(net(&server.url("/m")), 1.0, |_, _| {});
    check("dolby utan förpackning", &seen, 4, 30.0);
    alone(&server);
}

/// The first variant is too slow on the network. The switch goes between different decoders, in both
/// directions, and must not be noticed in the pace. The segments stand on their own (`open-gop=0`):
/// otherwise two of the picture's neighbors lie in the segment that is never fetched.
#[test]
fn byter_mellan_hevc_och_h264_mitt_i() {
    let keys = ["-force_key_frames", "expr:gte(t,n_forced)", "-output_ts_offset", "900"];
    let hevc: &'static [&str] = &["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:keyint=25:open-gop=0"];
    let h264: &'static [&str] = &["-c:v", "libx264", "-preset", "veryfast"];
    std::thread::scope(|scope| {
        for (name, first, second) in [("hevc till h264", hevc, h264), ("h264 till hevc", h264, hevc)] {
            scope.spawn(move || {
                let mut files = Files::new();
                let count = pieces(&film(10, &[first, &keys].concat()), "a", &mut files);
                pieces(&film(10, &[second, &keys].concat()), "b", &mut files);
                let server = Server::single(move |r, s| {
                    let list = |n: &str| (0..count).map(|i| format!("#EXTINF:1,\n{n}{i}.ts\n")).collect::<String>();
                    match r.path.as_str() {
                        "/m" => {
                            let codec = |c: &[&str]| if c.contains(&"libx265") { "hvc1.1.6.L60" } else { "avc1.4d400d" };
                            let text = format!(
                                "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000,CODECS=\"{},mp4a.40.2\"\na\n#EXT-X-STREAM-INF:BANDWIDTH=300000,CODECS=\"{},mp4a.40.2\"\nb\n",
                                codec(first), codec(second),
                            );
                            respond(s, "200 OK", "", text.as_bytes())
                        }
                        "/a" | "/b" => respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{}#EXT-X-ENDLIST\n", list(&r.path[1..])).as_bytes()),
                        path => {
                            let data = &files[path];
                            // One segment that is slower than playback, after a few fast ones, and then there is
                            // too little left to wait for another.
                            if !matches!(path, "/a3.ts" | "/a4.ts") {
                                return respond(s, "200 OK", "", data);
                            }
                            use std::io::Write;
                            s.write_all(format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", data.len()).as_bytes()).unwrap();
                            data.chunks(data.len().div_ceil(16)).all(|part| {
                                std::thread::sleep(Duration::from_millis(100));
                                s.write_all(part).is_ok()
                            })
                        }
                    }
                });
                let seen = watch(net(&server.url("/m")), 1.0, |_, _| {});
                let asked: Vec<String> = server.requests().iter().map(|r| r.path.clone()).collect();
                assert!(asked.contains(&"/a3.ts".into()) && asked.contains(&"/b4.ts".into()) && !asked.contains(&"/a4.ts".into()), "{asked:?}");
                check(name, &seen, 10, 20.0);
                assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged, seen.stats.stalls), (250, 0, 0, 0), "{name}");
                alone(&server);
            });
        }
    });
}

/// 4K at 1000 pictures per second is too much for any computer (400 works on 24 threads). Then the
/// small picture is to be taken.
#[test]
fn tar_en_mindre_bild_nar_avkodaren_inte_hinner() {
    let short = |size: &str, rate: u32| {
        let picture = format!("testsrc2=s={size}:r={rate}:d=1");
        let args = ["-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", "sine=r=48000:d=1", "-c:v", "libx264", "-preset", "ultrafast", "-threads", "4", "-c:a", "mp2", "-f", "mpegts"];
        ffmpeg(&args, &[])
    };
    // The same second over and over, with new times.
    let whole = |data: &[u8], name: &str, files: &mut Files| {
        for n in 0..16 {
            let offset = format!("{}", 100 + n);
            files.insert(format!("/{name}{n}.ts"), ffmpeg(&["-i", "pipe:0", "-c", "copy", "-output_ts_offset", &offset, "-f", "mpegts"], data));
        }
    };
    let mut files = Files::new();
    whole(&short("3840x2160", 1000), "a", &mut files);
    whole(&short("640x360", 25), "b", &mut files);
    let begun = std::sync::OnceLock::new();
    let server = Server::single(move |r, s| {
        let list = |n: &str| (0..16).map(|i| format!("#EXTINF:1,\n{n}{i}.ts\n")).collect::<String>();
        match r.path.as_str() {
            "/m" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=90000000,RESOLUTION=3840x2160\na\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360\nb\n"),
            "/a" | "/b" => respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{}#EXT-X-ENDLIST\n", list(&r.path[1..])).as_bytes()),
            path => {
                // The segments exist one second ahead, as in a live stream.
                let n: u64 = path[2..].trim_end_matches(".ts").parse().unwrap();
                let begun: &Instant = begun.get_or_init(Instant::now);
                std::thread::sleep(Duration::from_secs(n.saturating_sub(1)).saturating_sub(begun.elapsed()));
                respond(s, "200 OK", "", &files[path])
            }
        }
    });
    let mut heights = Vec::new();
    let mut events = Vec::new();
    let player = Player::new(Box::new(|| Box::new(dopeplayer::audio::silent::Silent::new(1.0))));
    player.change(net(&server.url("/m")));
    let (start, mut last) = (Instant::now(), 0);
    let mut late = 0.0;
    loop {
        assert!(start.elapsed() < Duration::from_secs(40), "{:?}", player.stats());
        while let Some((n, at, event)) = player.event(last) {
            last = n;
            events.push(format!("{:.1} {event:?}", at.as_secs_f64()));
        }
        match player.poll(Instant::now()) {
            dopeplayer::player::Poll::Show(p) => {
                heights.push(p.format.height);
                late = player.position().unwrap() - p.pts.unwrap() as f64 / 90_000.0;
            }
            dopeplayer::player::Poll::Wait(time) => std::thread::sleep(time),
            dopeplayer::player::Poll::Ended => break,
        }
    }
    let asked: Vec<String> = server.requests().iter().map(|r| r.path.clone()).filter(|p| p.ends_with(".ts")).collect();
    println!("{asked:?}\n{events:?}\nsist {late:.3} s sent, {:?}", player.stats());
    assert_eq!((heights[0], heights.last()), (2160, Some(&360)));
    assert!(asked.iter().filter(|p| p.starts_with("/b")).count() >= 6, "{asked:?}");
    assert!(late < 0.1, "i kapp igen: {late}");
}

/// The encoder starts over with other times, and the list says nothing about it.
#[test]
fn hls_direkt_dar_tiderna_borjar_om_utan_forvarning() {
    fair(|| {
        std::thread::scope(|scope| {
            for (name, second) in [("bakåt", "100"), ("lite bakåt", "897"), ("framåt", "5000")] {
                for apart in [false, true] {
                    scope.spawn(move || {
                        const BEFORE: usize = 8;
                        let mut files = Files::new();
                        let muxed = |start: &str| film(10, &["-force_key_frames", "expr:gte(t,n_forced)", "-output_ts_offset", start]);
                        for (from, start) in [(0, "900"), (BEFORE, second)] {
                            let mut part = Files::new();
                            if apart { part = all_from(10, start); } else { pieces(&muxed(start), "bild", &mut part); }
                            for kind in ["bild", "en", "sv"].iter().take(if apart { 3 } else { 1 }) {
                                (0..10).for_each(|n| drop(files.insert(format!("/{kind}{}.ts", from + n), part[&format!("/{kind}{n}.ts")].clone())));
                            }
                        }
                        let server = serve(files, 18, 6, Some(Instant::now() - Duration::from_secs(6)));
                        let address = server.url(if apart { "/m" } else { "/bild.m3u8" });
                        let mut places: Vec<f64> = Vec::new();
                        let seen = watch_until(net(&address), 1.0, Duration::from_secs(13), |player, _| places.extend(player.position()));
                        let least = places.windows(2).map(|w| w[1] - w[0]).fold(9.0, f64::min);
                        let most = places.windows(2).map(|w| w[1] - w[0]).fold(0.0, f64::max);
                        let name = format!("{name}, ljudet för sig: {apart}");
                        let errors = super::errors(&seen);
                        println!("{name}: {} bilder, {} blink, {} pip, steg {least:.2} till {most:.2}, {errors:.0?}, {:?}", seen.shown.len(), seen.flashes.len(), seen.beeps.len(), seen.stats);
                        assert!(seen.stats.shown >= 25 * 11 && seen.stats.stalls == 0 && seen.stats.dropped <= 2, "{name}");
                        assert!(least > -0.05 && most < 0.3, "{name}: platsen hoppar");
                        assert!(seen.flashes.len() >= 11 && errors.iter().all(|e| e.abs() < 40.0), "{name}: {errors:?}");
                        alone(&server);
                    });
                }
            }
        });
    });
}

/// A sound that is chosen in a live stream starts a little before where we are. That is not a new
/// clock.
#[test]
fn hls_direkt_byter_ljud_fram_och_tillbaka() {
    fair(|| {
        let server = serve(all(30), 30, 20, Some(Instant::now() - Duration::from_secs(12)));
        let mut step = 0;
        let seen = watch_until(net(&server.url("/m")), 1.0, Duration::from_secs(12), |player, time| {
            if step < 3 && time.as_millis() > [3200, 6200, 9200][step] {
                let sounds: Vec<_> = player.choices().into_iter().filter(|c| c.kind == Kind::Audio).collect();
                assert!(player.choose_audio(Some(sounds[(step + 1) % 2].id)));
                step += 1;
            }
        });
        // The English beeps with the picture, the Swedish half a second after.
        let off: Vec<f64> = seen.beeps.iter().map(|b| {
            let after = (*b).max(seen.shown[0]) - seen.shown[0];
            (after.as_secs_f64() - (seen.flashes[0] - seen.shown[0]).as_secs_f64()).rem_euclid(1.0)
        }).collect();
        println!("{off:.2?} {:?}", seen.stats);
        assert_eq!((seen.stats.dropped, seen.stats.stalls), (0, 0));
        let near = |o: f64, to: f64| ((o - to + 0.5).rem_euclid(1.0) - 0.5).abs() < 0.04;
        assert!(off.iter().all(|o| near(*o, 0.0) || near(*o, 0.5)), "{off:.2?}");
        assert!(near(off[1], 0.0) && near(*off.last().unwrap(), 0.5), "{off:.2?}");
        alone(&server);
    });
}
