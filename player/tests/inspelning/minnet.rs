//! Recording of a broadcast that is kept in memory: pausing and seeking do not show in the
//! file, and the start can be taken from further back. Never more than one connection.
use super::avbrott::channel;
use super::cenc::{BITS, KEY, KID, convert, find, lock, repair};
use super::common::{Temp, ffmpeg};
use super::listor::ONE_SOUND;
use super::server::{Server, file, live, respond};
use super::spelas::{after, log, over, piece_of, play, player};
use super::{FILM, Line, all, film, lines, net, pictures, sound};
use dopeplayer::demux::keys::Keys;
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use dopeplayer::record::Phase;
use std::io::Write;
use std::time::{Duration, Instant};

pub fn kept(address: &str, most: usize) -> Source {
    Source::Net(Box::new(Feed::new(address, Options { timeshift: most, ..Options::default() }).unwrap()))
}

#[test]
fn paus_och_spolning_marks_inte_i_filen() {
    let data = film(40, FILM);
    let from = Temp::with("fran-minnet.ts", &data);
    // Twelve seconds have already been broadcast.
    let begun = Instant::now() - Duration::from_secs(12);
    let server = Server::single(move |r, s| match &r.path[..] {
        "/1.ts" => {
            s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
                && live(s, &data, 0, data.len(), || (begun.elapsed().as_secs_f64() / 40.0).min(1.0))
        }
        _ => respond(s, "404 Not Found", "", b""),
    });
    let [one, two] = ["till-minnet-1.ts", "till-minnet-2.ts"].map(Temp::new);
    let player = player();
    player.change(kept(&server.url("/1.ts"), 200 << 20));
    play(&player, "start", |p| p.stats().shown > 100);
    let place = |p: &dopeplayer::player::Player| p.position().unwrap() - p.window().unwrap().0;
    let seen = place(&player);
    player.record(&one.0).unwrap();
    play(&player, "spelar", after(1.0));
    player.pause(true);
    let before = player.recording().unwrap();
    assert!(player.record(&two.0).is_err() && player.recorded().unwrap() > 0);
    play(&player, "paus", after(5.0));
    let status = player.recording().unwrap();
    assert!(status.seconds > before.seconds + 4.0 && status.phase == Phase::Recording, "{before:?} {status:?}");
    assert!(player.seek(player.window().unwrap().0 + 1.0));
    player.pause(false);
    play(&player, "bakåt", after(2.0));
    assert!(place(&player) < 8.0, "{:?} {:?}", player.position(), player.window());
    assert!(player.seek(player.window().unwrap().1));
    play(&player, "framåt", after(1.0));
    player.stop_recording();
    play(&player, "klart", over);
    let first = player.recording().unwrap();
    assert!(player.recorded().is_none());
    let told = log(&player);
    assert!(told.iter().any(|l| l.contains("the recording is done") && !l.contains("ended early")), "{told:?}");
    // Three seconds into what there is, although the viewer is at the live edge. Ends with the channel.
    player.record_from(&two.0, Some(player.window().unwrap().0 + 3.0)).unwrap();
    play(&player, "igen", after(1.0));
    player.change(net(&server.url("/2.ts")));
    play(&player, "byte", over);
    let second = player.recording().unwrap();
    assert!(log(&player).iter().filter(|l| l.contains("the recording is done")).count() == 2, "{:?}", log(&player));
    drop(player);
    let right = lines(&from.0);
    let mut starts = Vec::new();
    for (name, file, status) in [("ett", &one, first), ("två", &two, second)] {
        assert_eq!((status.phase, status.joined, status.skipped, status.dropped, &status.error), (Phase::Done, 0, 0, 0, &None), "{name}: {status:?}");
        sound(name, &file.0);
        starts.push(piece_of(name, &right, &lines(&file.0)));
        println!("{name}: från {:.2} s in i sändningen, {:.2} s lång", starts.last().unwrap(), status.seconds);
        assert!(status.seconds > 15.0);
    }
    // From the picture that was shown, or just before.
    assert!(starts[0] <= seen + 0.05 && starts[0] > seen - 4.0, "{starts:?} {seen}");
    assert!(starts[1] <= 3.05, "{starts:?}");
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// The broadcast starts in the middle of a packet.
#[test]
fn borjar_vid_ett_helt_paket_och_skriver_inte_over() {
    let data = film(5, FILM);
    let (from, to) = (Temp::with("fran-halvt.ts", &data), Temp::new("till-halvt.ts"));
    let status = all("halvt", super::whole(&data[188 * 3 + 100..]), Keys::default(), &to.0);
    let ours = to.read();
    assert!(status.error.is_none() && ours.len() as u64 == status.bytes && ours.len() % 188 == 0 && ours.chunks(188).all(|p| p[0] == 0x47));
    piece_of("halvt", &lines(&from.0), &lines(&to.0));
    let player = player();
    player.change(super::whole(&data));
    play(&player, "start", |p| p.stats().shown > 5);
    assert_eq!(player.record(&to.0), Err("the file already exists".into()));
    assert!(player.recorded().is_none() && to.read() == ours);
}

/// The connection breaks during a pause and comes back with three seconds once more.
#[test]
fn ett_avbrott_medan_sandningen_sparas() {
    let data = film(20, FILM);
    let from = Temp::with("fran-minnet-avbrott.ts", &data);
    let begun = Instant::now() - Duration::from_secs(6);
    let server = Server::single(move |r, s| {
        let now = begun.elapsed().as_secs_f64();
        let (start, until) = if r.connection == 0 { (0.0, 9.0) } else { (now - 3.0, 20.0) };
        channel(s, &data, begun, 1.0, start, until) && r.connection > 0
    });
    let to = Temp::new("till-minnet-avbrott.ts");
    let player = player();
    player.change(kept(&server.url("/1.ts"), 200 << 20));
    play(&player, "start", |p| p.stats().shown > 10);
    player.record(&to.0).unwrap();
    player.pause(true);
    play(&player, "avbrott", |p| p.recording().unwrap().seconds > 13.0);
    player.stop_recording();
    play(&player, "klart", over);
    let status = player.recording().unwrap();
    assert_eq!((status.phase, status.reconnects, status.joined, status.skipped, status.dropped), (Phase::Done, 1, 0, 0, 0), "{status:?}");
    drop(player);
    sound("avbrott", &to.0);
    piece_of("avbrott", &lines(&from.0), &lines(&to.0));
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}

/// Where each fragment is in a fragmented file, with its length. The first one is the header.
fn pieces(d: &[u8]) -> Vec<(usize, usize)> {
    let mut starts: Vec<usize> = find(d, (0, d.len()), b"moof").iter().map(|m| m.0).collect();
    starts.insert(0, 0);
    let end = find(d, (0, d.len()), b"mdat").last().unwrap().1;
    starts.push(end);
    starts.windows(2).map(|w| (w[0], w[1] - w[0])).collect()
}

/// An encrypted channel in HLS with the sound separate, six seconds back. It is saved on disk
/// and recorded from there during a pause, further back than the playlist. And without being saved.
#[test]
fn en_last_kanal_sparas_och_spelas_in() {
    const LENGTH: usize = 40;
    let film = film(LENGTH, ONE_SOUND);
    let right = Temp::with("facit-last-kanal.ts", &ffmpeg(&["-i", "pipe:0", "-map", "0", "-c", "copy", "-f", "mpegts"], &film));
    let locked = |name: &str, args: &[&str], bits: &str| {
        let clear = Temp::new(&format!("last-kanal-{name}.mp4"));
        ffmpeg(&[&["-i", "pipe:0"], args, &["-c", "copy", "-movflags", "frag_keyframe+empty_moov", "-y", &clear.0, "-map", "0:a", "-t", "0.1", "-f", "null"]].concat(), &film);
        repair(&lock(&clear, &format!("last-kanal-{name}-last.mp4"), bits).read())
    };
    let (picture, sound_file) = (locked("bild", &["-map", "0:v"], BITS), locked("ljud", &["-map", "0:a"], "-movflags empty_moov+default_base_moof -frag_duration 1000000"));
    let hashes = |line: &Line| line.pieces.iter().map(|p| p.hash.clone()).collect::<Vec<_>>();
    let times = |line: &Line| line.pieces.iter().filter_map(|p| p.pts).collect::<Vec<_>>();
    let sorted = |file: &str| {
        let mut all = lines(file);
        all.sort_by_key(|l| l.codec == "aac");
        [(pictures(file), times(&all[0])), (hashes(&all[1]), times(&all[1]))]
    };
    let right = sorted(&right.0);
    let folder = Temp::new("last-kanal-mapp");
    std::fs::create_dir_all(&folder.0).unwrap();
    std::thread::scope(|scope| {
        for (name, scheme, fetched, stored) in [("given nyckel", b"cenc", false, true), ("hämtad nyckel", b"cbcs", true, true), ("utan att sparas", b"cenc", false, false)] {
            let (sorted, picture, sound_file, right, folder) = (&sorted, &picture, &sound_file, &right, &folder);
            scope.spawn(move || {
                let films = [picture, sound_file].map(|d| if fetched { convert(d, scheme, true) } else { d.clone() });
                let parts = films.each_ref().map(|d| pieces(d));
                let begun = Instant::now() - Duration::from_secs(8);
                let server = Server::single(move |r, s| {
                    let list = |n: usize| {
                        let end = (begun.elapsed().as_secs() as usize).min(LENGTH);
                        let first = end.saturating_sub(6);
                        let key = if fetched { "#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"/k\"\n" } else { "" };
                        let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{first}\n{key}#EXT-X-MAP:URI=\"/{n}\",BYTERANGE=\"{}@0\"\n", parts[n][0].1);
                        parts[n][1 + first..1 + end].iter().for_each(|(at, size)| text += &format!("#EXTINF:1,\n#EXT-X-BYTERANGE:{size}@{at}\n/{n}\n"));
                        text
                    };
                    match &r.path[..] {
                        "/m" => respond(s, "200 OK", "", b"#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"Ljud\",DEFAULT=YES,URI=\"l1\"\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO=\"a\"\nl0\n"),
                        "/l0" => respond(s, "200 OK", "", list(0).as_bytes()),
                        "/l1" => respond(s, "200 OK", "", list(1).as_bytes()),
                        "/0" => file(r, s, &films[0]),
                        "/1" => file(r, s, &films[1]),
                        "/k" => respond(s, "200 OK", "", &(0..16).map(|i| u8::from_str_radix(&KEY[2 * i..2 * i + 2], 16).unwrap()).collect::<Vec<_>>()),
                        _ => respond(s, "404 Not Found", "", b""),
                    }
                });
                let to = Temp::new(&format!("till-last-{name}.ts"));
                let player = player();
                player.set_keys(Keys::parse(&if fetched { String::new() } else { format!("{KID}:{KEY}") }).unwrap());
                let options = Options { timeshift: if stored { 64 << 20 } else { 0 }, timeshift_folder: Some(folder.0.clone().into()), ..Options::default() };
                player.change(Source::Net(Box::new(Feed::new(&server.url("/m"), options).unwrap())));
                play(&player, "start", |p| p.stats().shown > 25);
                if stored {
                    player.pause(true);
                    play(&player, "paus", after(10.0));
                    player.record_from(&to.0, Some(player.window().unwrap().0)).unwrap();
                    play(&player, "inspelning", |p| p.recording().unwrap().seconds > 14.0);
                    player.pause(false);
                } else {
                    player.record(&to.0).unwrap();
                }
                play(&player, "vidare", after(5.0));
                player.stop_recording();
                play(&player, "klart", over);
                let (status, stats) = (player.recording().unwrap(), player.stats());
                println!("{name}: {status:?} {stats:?}");
                drop(player);
                assert_eq!((status.phase, status.joined, status.skipped, status.dropped, &status.error), (Phase::Done, 0, 0, 0, &None), "{name}");
                assert_eq!((stats.dropped, stats.damaged, stats.stalls), (0, 0, 0), "{name}");
                sound(name, &to.0);
                // A continuous piece of the original, decoded for the video and untouched for the sound.
                let ours = sorted(&to.0);
                let from = [0, 1].map(|n| right[n].0.iter().position(|h| *h == ours[n].0[0]).unwrap_or_else(|| panic!("{name}: {n}")));
                assert!((0..2).all(|n| right[n].0[from[n]..].starts_with(&ours[n].0) && ours[n].0.len() > 100), "{name}: {from:?}");
                let moved = [0, 1].map(|n| ours[n].1[0] - right[n].1[from[n]]);
                // ffmpeg moves the video two frames forward and the sound by one priming, when they are put in
                // separate files.
                assert!((moved[0] - moved[1] - 7200 + 1890).abs() <= 180, "{name}: {moved:?}");
                assert!(!stored || status.seconds > 17.0 && from[0] < 150, "{name}: från {from:?}");
                assert_eq!((server.most_open(), server.refused()), (1, 0));
            });
        }
    });
    std::fs::remove_dir_all(&folder.0).unwrap();
}
