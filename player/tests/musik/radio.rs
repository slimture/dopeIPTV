//! Web radio: the titles follow what is heard and never end up in the sound, and streams in Ogg
//! continue through changes of song.
use crate::server::Server;
use crate::verktyg::*;
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use std::io::Write;

fn net(url: &str, timeshift: usize) -> Source {
    let options = Options { waits: 0.05, timeshift, ..Options::default() };
    Source::Net(Box::new(Feed::new(url, options).unwrap()))
}

/// Each title, and where in the sound it started to show.
fn titles(playing: &Playing) -> Vec<(String, f64)> {
    let mut seen: Vec<(String, f64)> = Vec::new();
    playing.until(|player| {
        let title = player.tags().and_then(|t| t.get("title").map(String::from)).unwrap_or_default();
        if let Some(position) = player.position()
            && seen.last().is_none_or(|l| l.0 != title)
        {
            seen.push((title, position));
        }
        true
    });
    seen
}

#[test]
fn icy_titeln_byts_nar_laten_hors_och_ljudet_ar_orort() {
    // 128 kbit/s is 16,000 bytes per second, so the titles are 0.5 s apart.
    const EVERY: usize = 8000;
    let mp3 = file("radio.mp3", &music(6.0, 44_100), &["-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "0", "-write_xing", "0"]);
    let right = Reading::new(&mp3, false, 1000).finish().pcm;
    let mut stream = Vec::new();
    for (n, part) in mp3.chunks(EVERY).enumerate() {
        stream.extend_from_slice(part);
        if part.len() < EVERY {
            break;
        }
        let text: &[u8] = match n {
            1 => b"StreamTitle='Ett';StreamUrl='';",
            // Old character encoding, and an apostrophe in the title.
            5 => b"StreamTitle='Don't \xe5ka';StreamUrl='x';",
            // Broken: without an end, without a title, and only garbage as long as it can be.
            6 => b"StreamTitle='Halv",
            7 => b"\xff\xfe\0\0;;'';",
            8 => &[0xff; 4080],
            _ => b"",
        };
        stream.push(text.len().div_ceil(16) as u8);
        stream.extend_from_slice(text);
        stream.resize(stream.len() + text.len().next_multiple_of(16) - text.len(), 0);
    }
    for (status, timeshift) in [("HTTP/1.0 200 OK", 0), ("ICY 200 OK", 0), ("HTTP/1.1 200 OK", 16 << 20)] {
        let stream = stream.clone();
        let server = Server::single(move |r, s| {
            // Whoever does not ask for titles gets none.
            assert!(r.head.to_ascii_lowercase().contains("icy-metadata: 1\r\n"), "{}", r.head);
            if r.number > 0 {
                return false;
            }
            let head = format!("{status}\r\nContent-Type: audio/mpeg\r\nicy-name: Prov P1\r\nicy-metaint: {EVERY}\r\nContent-Length: {}\r\n\r\n", stream.len());
            s.write_all(head.as_bytes()).and_then(|()| s.write_all(&stream)).is_ok() && status.contains("1.1")
        });
        let playing = Playing::new();
        playing.player.change(net(&server.url("/radio"), timeshift));
        let seen = titles(&playing);
        println!("{status}: {seen:?}");
        let names: Vec<&str> = seen.iter().map(|s| &*s.0).collect();
        assert_eq!(names, ["", "Ett", "Don't åka"], "{status}: {:?}", playing.player.error());
        for ((_, at), right) in seen[1..].iter().zip([1.0, 3.0]) {
            assert!((at - right).abs() < 0.35, "{status}: vid {at} i stället för {right}");
        }
        assert_eq!(playing.player.tags().unwrap().get("station"), Some("Prov P1"));
        let heard = playing.pcm();
        // The audio device gets everything, and none of the texts has become crackle.
        assert!(heard.len().abs_diff(right.len()) <= 4 * 1152, "{} mot {}", heard.len(), right.len());
        assert!(worst(&heard, &right).0 < 0.001, "{status}: {:?}", worst(&heard, &right));
    }
}

#[test]
fn ogg_i_radio_byter_lat_utan_avbrott() {
    // Two songs after each other in the same response, and a broken connection in the middle of the third.
    let song = |n: usize, codec: &str| file(&format!("lat{n}.ogg"), &music(2.0, 48_000), &["-c:a", codec, "-metadata", &format!("title=Låt {n}")]);
    let first = [song(1, "libopus"), song(2, "libvorbis"), song(3, "libopus")].concat();
    let last = song(4, "libopus");
    let cut = first.len() - 8000;
    let server = Server::single(move |r, s| {
        let data = match r.number {
            0 => &first[..cut],
            1 => &last,
            _ => return false,
        };
        let _ = s.write_all(b"HTTP/1.0 200 OK\r\nContent-Type: application/ogg\r\n\r\n").and_then(|()| s.write_all(data));
        false
    });
    let playing = Playing::new();
    playing.player.change(net(&server.url("/radio"), 0));
    let mut seen: Vec<(String, f64)> = Vec::new();
    playing.until(|player| {
        let title = player.tags().and_then(|t| t.get("title").map(String::from)).unwrap_or_default();
        if let Some(position) = player.position() && seen.last().is_none_or(|l| l.0 != title) {
            seen.push((title, position));
        }
        // After the last one it tries to fetch more forever.
        player.position().is_none_or(|p| p < 6.9)
    });
    println!("{seen:?}");
    assert_eq!(seen.iter().map(|s| &*s.0).collect::<Vec<_>>(), ["Låt 1", "Låt 2", "Låt 3", "Låt 4"]);
    for (n, (_, at)) in seen.iter().enumerate().take(3) {
        assert!((at - 2.0 * n as f64).abs() < 0.3, "{seen:?}");
    }
    assert!((playing.player.stats().reconnects, playing.player.stats().stalls) >= (1, 0));
}
