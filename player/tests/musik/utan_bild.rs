//! Only the sound from a film or channel: no picture is decoded, and it is not fetched needlessly.
use crate::common::Temp;
use crate::server::{Server, respond};
use crate::verktyg::*;
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use std::time::Duration;

fn film(name: &str, args: &[&str]) -> Vec<u8> {
    let out = Temp::new(name);
    let input = ["-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=640x360:r=25:d=3", "-f", "lavfi", "-i", "sine=d=3:r=48000", "-ac", "2"];
    let done = std::process::Command::new("ffmpeg").args(input).args(args).arg(&out.0).status().unwrap();
    assert!(done.success());
    out.read()
}

/// Plays without a picture, and returns how many seconds of sound there were.
fn blind(input: Source) -> f64 {
    let playing = Playing::new();
    playing.player.show_video(false);
    playing.player.change(input);
    playing.until(|p| {
        assert_eq!(p.stats().shown, 0);
        true
    });
    assert_eq!((playing.player.error(), playing.player.stats().first_picture), (None, None::<Duration>));
    let tape = playing.tape.lock().unwrap();
    let format = tape.format.unwrap();
    tape.pcm.len() as f64 / format.channels as f64 / f64::from(format.rate)
}

#[test]
fn bara_ljudet_ur_en_film() {
    for (name, args) in [
        ("blind.mkv", &["-c:v", "libx264", "-c:a", "aac"][..]),
        ("blind.mp4", &["-c:v", "libx264", "-c:a", "aac"]),
        ("blind.ts", &["-c:v", "mpeg2video", "-c:a", "ac3"]),
    ] {
        let length = blind(source(&film(name, args)));
        println!("{name}: {length} s");
        assert!((length - 3.0).abs() < 0.07, "{name}: {length}");
    }
}

#[test]
fn bilden_hamtas_inte_i_hls() {
    let picture = film("blind-v.ts", &["-c:v", "mpeg2video", "-an"]);
    let sound = film("blind-a.ts", &["-vn", "-c:a", "aac"]);
    let server = Server::new(move |r, s| {
        let list = |name: &str| format!("#EXTM3U\n#EXT-X-TARGETDURATION:3\n#EXTINF:3,\n{name}\n#EXT-X-ENDLIST\n");
        let head = "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"Ljud\",DEFAULT=YES,URI=\"al\"\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO=\"a\"\nvl\n";
        match r.path.as_str() {
            "/m" => respond(s, "200 OK", "", head.as_bytes()),
            "/al" => respond(s, "200 OK", "", list("a").as_bytes()),
            "/vl" => respond(s, "200 OK", "", list("v").as_bytes()),
            "/a" => respond(s, "200 OK", "", &sound),
            _ => respond(s, "200 OK", "", &picture),
        }
    });
    let length = blind(Source::Net(Box::new(Feed::new(&server.url("/m"), Options::default()).unwrap())));
    let asked: Vec<String> = server.requests().iter().map(|r| r.path.clone()).collect();
    println!("hls: {length} s, {asked:?}");
    assert!((length - 3.0).abs() < 0.07);
    assert_eq!(asked, ["/m", "/al", "/a"]);
}
