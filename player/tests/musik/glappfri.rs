//! Song after song without gaps, to the exact sample, and when they cannot be spliced.
use crate::common::Temp;
use crate::server::{self, Server};
use crate::verktyg::*;
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::{Opener, Source};
use std::sync::Arc;

fn opener(data: &[u8]) -> Opener {
    let data: Arc<[u8]> = data.into();
    Arc::new(move || Ok(source(&data)))
}

/// The time from the start to `end`, or from there to the end, as a song of its own.
fn part(name: &str, wav: &[u8], start: usize, end: Option<usize>, args: &[&str]) -> Vec<u8> {
    let end = end.map_or(String::new(), |end| format!(":end_sample={end}"));
    let cut = format!("atrim=start_sample={start}{end},asetpts=PTS-STARTPTS");
    file(name, wav, &[&["-af", &cut, "-metadata", &format!("title={name}")], args].concat())
}

fn title(playing: &Playing) -> String {
    playing.player.tags().and_then(|t| t.get("title").map(String::from)).unwrap_or_default()
}

/// What was heard against what should be heard. The start is faded in.
fn same(name: &str, heard: &[f32], right: &[f32], most: f32) {
    let worst = worst(&heard[2048.min(heard.len())..], &right[2048..]);
    println!("{name}: {} prov, {} väntade, störst fel {worst:?}", heard.len(), right.len());
    assert!(heard.len() == right.len() && worst.0 <= most, "{name}");
}

#[test]
fn skarven_hors_inte() {
    let wav = music(5.0, 44_100);
    let sorts: &[(&str, &[&str], f32)] = &[
        ("flac", &["-c:a", "flac"], 0.0),
        ("wav", &["-c:a", "pcm_s16le"], 0.0),
        ("mp3", &["-c:a", "libmp3lame", "-b:a", "192k"], 0.0001),
        ("m4a", &["-c:a", "aac", "-b:a", "192k"], 0.0001),
        ("ogg", &["-c:a", "libvorbis", "-q:a", "6"], 0.0001),
        ("opus", &["-c:a", "libopus", "-b:a", "160k"], 0.001),
    ];
    std::thread::scope(|scope| {
        for (name, args, most) in sorts {
            let wav = &wav;
            scope.spawn(move || {
                let first = part(&format!("ett.{name}"), wav, 0, Some(100_123), args);
                let last = part(&format!("två.{name}"), wav, 100_123, None, args);
                let ends = reference(&first, &format!("1.{name}"));
                let right = [ends.clone(), reference(&last, &format!("2.{name}"))].concat();
                let playing = Playing::new();
                playing.player.change(source(&first));
                playing.player.queue(Some(opener(&last)));
                let mut switch = None;
                let mut before = 0.0;
                playing.until(|player| {
                    if player.passed() == 0 {
                        assert_eq!(player.duration().map(|d| d.round()), player.duration().map(|_| 2.0), "{name}: längden byttes för tidigt");
                        before = player.position().unwrap_or(0.0);
                        assert!(title(&playing) != format!("två.{name}") || before > 2.0, "{name}: titeln byttes vid {before}");
                    } else {
                        switch.get_or_insert((before, player.position().unwrap(), player.duration(), title(&playing)));
                    }
                    true
                });
                let switch = switch.unwrap();
                println!("{name}: bytte vid {switch:?}");
                assert!((2.1..2.35).contains(&switch.0) && switch.1 < 0.2 && switch.3 == format!("två.{name}"));
                assert_eq!(playing.player.passed(), 1);
                same(name, &playing.pcm(), &right, *most);
                assert_eq!(playing.tape.lock().unwrap().configures, 1);
            });
        }
    });
}

#[test]
fn sent_sagt_andrat_och_angrat() {
    let wav = music(6.0, 44_100);
    let args = ["-c:a", "flac"];
    let songs: Vec<Vec<u8>> = (0..3).map(|n| part(&format!("{n}.flac"), &wav, n * 60_000, Some((n + 1) * 60_000), &args)).collect();
    let right: Vec<Vec<f32>> = songs.iter().map(|s| reference(s, "sent.flac")).collect();
    std::thread::scope(|scope| {
        scope.spawn(|| {
            // Everything was read long ago, and only 0.3 s is left.
            let playing = Playing::new();
            playing.player.change(source(&songs[0]));
            playing.until(|p| p.position().is_none_or(|p| p < 1.06));
            playing.player.queue(Some(opener(&songs[1])));
            playing.until(|p| p.passed() == 0);
            // And one more when it is running.
            playing.player.queue(Some(opener(&songs[2])));
            playing.until(|_| true);
            assert_eq!(playing.player.passed(), 2);
            same("sent", &playing.pcm(), &right.concat(), 0.0);
        });
        scope.spawn(|| {
            // The next is replaced while already in the queue, and is then removed.
            let playing = Playing::new();
            playing.player.change(source(&songs[0]));
            playing.player.queue(Some(opener(&songs[1])));
            playing.until(|p| p.position().is_none_or(|p| p < 0.3));
            playing.player.queue(Some(opener(&songs[2])));
            playing.until(|p| p.passed() == 0);
            assert_eq!(title(&playing), "2.flac");
            playing.until(|_| true);
            same("utbytt", &playing.pcm(), &[&right[0][..], &right[2]].concat(), 0.0);
            playing.player.change(source(&songs[0]));
            playing.player.queue(Some(opener(&songs[1])));
            playing.until(|p| p.position().is_none_or(|p| p < 0.3));
            playing.player.queue(None);
            assert_eq!(playing.player.duration().map(|d| (d * 1000.0) as i64), Some(1360));
            playing.until(|_| true);
            assert_eq!((playing.player.passed(), &*title(&playing)), (0, "0.flac"));
        });
        scope.spawn(|| {
            // Seeks in the one being heard when the next is already read in, and then in the next.
            let playing = Playing::new();
            playing.player.change(source(&songs[0]));
            playing.player.queue(Some(opener(&songs[1])));
            playing.until(|p| p.position().is_none_or(|p| p < 0.8));
            assert!(playing.player.seek(0.5));
            playing.until(|p| p.position().is_none_or(|p| p < 0.7));
            assert_eq!((playing.player.passed(), &*title(&playing)), (0, "0.flac"));
            playing.until(|p| p.passed() == 0);
            assert_eq!(title(&playing), "1.flac");
            playing.until(|p| p.position().is_none_or(|p| p < 0.4));
            playing.tape.lock().unwrap().pcm.clear();
            assert!(playing.player.seek(1.0));
            assert_eq!(title(&playing), "1.flac");
            playing.until(|p| {
                assert!(p.position().is_none_or(|p| p > 0.95), "{:?}", p.position());
                true
            });
            let heard = playing.pcm();
            let tail = &right[1][2 * 44_100..];
            let heard = &heard[heard.len() - tail.len()..];
            same("spolat", heard, tail, 0.0);
        });
        scope.spawn(|| {
            // If the song is repeated the next has to wait until someone says otherwise.
            let playing = Playing::new();
            playing.player.change(source(&songs[0]));
            playing.player.queue(Some(opener(&songs[1])));
            playing.until(|p| p.position().is_none_or(|p| p < 0.3));
            assert!(playing.player.repeat(Some((0.9, None))));
            let mut again = 0;
            let mut last = 0.0;
            playing.until(|p| {
                let now = p.position().unwrap_or(last);
                again += u32::from(now < last - 0.2);
                last = now;
                again < 2
            });
            assert_eq!(playing.player.passed(), 0);
            playing.player.repeat(None);
            playing.until(|p| p.passed() == 0);
            assert_eq!(title(&playing), "1.flac");
        });
    });
}

/// Someone who only listens never has to ask for pictures, not even when the next is given too late.
#[test]
fn musik_fortsatter_utan_att_nagon_fragar() {
    let wav = music(2.0, 44_100);
    let songs = [0, 1].map(|n| part(&format!("tyst{n}.flac"), &wav, n * 30_000, Some((n + 1) * 30_000), &["-c:a", "flac"]));
    let playing = Playing::new();
    let heard = || playing.pcm().len();
    let wait = |count: usize| {
        let since = std::time::Instant::now();
        while heard() < count {
            assert!(since.elapsed().as_secs() < 30, "{} av {count}", heard());
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
    };
    playing.player.change(source(&songs[0]));
    wait(60_000);
    // Everything was heard long ago.
    std::thread::sleep(std::time::Duration::from_millis(900));
    playing.player.queue(Some(opener(&songs[1])));
    wait(120_000);
    std::thread::sleep(std::time::Duration::from_millis(100));
    assert_eq!((playing.player.passed(), &*title(&playing)), (1, "tyst1.flac"));
    assert!(playing.player.position().is_some_and(|p| p < 0.75), "{:?}", playing.player.position());
    playing.until(|_| true);
    same("för sent", &playing.pcm(), &songs.map(|s| reference(&s, "tyst.flac")).concat(), 0.0);
}

#[test]
fn det_som_inte_gar_att_skarva_byts_anda() {
    let wav = music(2.0, 44_100);
    let song = file("först.flac", &wav, &["-c:a", "flac", "-metadata", "title=först"]);
    let film = {
        let out = Temp::new("film.mkv");
        let args = ["-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=1", "-f", "lavfi", "-i", "sine=d=1", "-c:v", "libx264", "-c:a", "aac", &out.0];
        assert!(std::process::Command::new("ffmpeg").args(args).status().unwrap().success());
        out.read()
    };
    // A film after a song, and a song after a film.
    let playing = Playing::new();
    playing.player.change(source(&song));
    playing.player.queue(Some(opener(&film)));
    playing.until(|p| p.passed() == 0);
    playing.player.queue(Some(opener(&song)));
    playing.until(|p| p.passed() == 1);
    assert!(playing.player.stats().shown >= 1 || playing.player.passed() == 2);
    playing.until(|_| true);
    assert_eq!((playing.player.passed(), &*title(&playing)), (2, "först"));
    // Garbage and what does not exist: the error is reported, and the song before is played to the end.
    let missing: Opener = Arc::new(|| Err("filen finns inte".into()));
    for (n, next) in [opener(&[7; 5000]), missing].into_iter().enumerate() {
        let playing = Playing::new();
        playing.player.change(source(&song));
        playing.player.queue(Some(next));
        playing.until(|_| true);
        assert_eq!(playing.pcm().len(), 2 * 88_200);
        println!("{n}: {:?}", playing.player.error());
        assert!(playing.player.error().is_some() && playing.player.has_failed());
    }
    // Another rate: the audio device is reconfigured, but nothing disappears.
    let other = file("takt.flac", &wav, &["-c:a", "flac", "-ar", "48000"]);
    let playing = Playing::new();
    playing.player.change(source(&song));
    playing.player.queue(Some(opener(&other)));
    playing.until(|_| true);
    let right = [reference(&song, "takt1"), reference(&other, "takt2")].concat();
    same("annan takt", &playing.pcm(), &right, 0.0);
}

#[test]
fn hela_listan_fran_natet() {
    let wav = music(6.0, 44_100);
    let args = ["-c:a", "libmp3lame", "-b:a", "192k"];
    let songs: Vec<Vec<u8>> = (0..3).map(|n| part(&format!("{n}.mp3"), &wav, n * 60_000, Some((n + 1) * 60_000), &args)).collect();
    let right: Vec<f32> = songs.iter().flat_map(|s| reference(s, "nat.mp3")).collect();
    let server = Server::single(move |r, s| {
        let n: usize = r.head.split(['/', ' ']).nth(2).unwrap().parse().unwrap();
        server::file(r, s, &songs[n])
    });
    let net = |n: usize| -> Opener {
        let url = server.url(&format!("/{n}"));
        Arc::new(move || Ok(Source::Net(Box::new(Feed::new(&url, Options::default()).unwrap()))))
    };
    let playing = Playing::new();
    playing.player.change(net(0)().unwrap());
    for n in 1..3 {
        playing.player.queue(Some(net(n)));
        playing.until(|p| p.passed() < n as u64);
    }
    playing.until(|_| true);
    same("nätet", &playing.pcm(), &right, 0.0001);
    // Closing in the middle of a splice leaves no threads or connections.
    playing.player.change(net(0)().unwrap());
    playing.player.queue(Some(net(1)));
    playing.until(|p| p.position().is_none_or(|p| p < 0.3));
    drop(playing);
    std::thread::sleep(std::time::Duration::from_millis(200));
    assert_eq!(server.open_now(), 0);
}
