//! Broadcasts that break, jump in time and wrap around.
use super::common::{Temp, ffmpeg};
use super::server::{Server, live, reset, respond};
use super::{FILM, Keys, Line, all, film, lines, net, record, same, sound, wait, whole};
use dopeplayer::demux::{Demuxer, ts::TsDemuxer};
use dopeplayer::record::Phase;
use std::io::Write;
use std::net::TcpStream;
use std::time::{Duration, Instant};

const SECONDS: f64 = 20.0;
/// This much faster than in reality.
const SPEED: f64 = 4.0;

/// A channel of twenty seconds from `from` to `to`, in step with the clock.
pub fn channel(s: &mut TcpStream, data: &[u8], begun: Instant, speed: f64, from: f64, to: f64) -> bool {
    if s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_err() {
        return false;
    }
    let place = |time: f64| (time / SECONDS * data.len() as f64).clamp(0.0, data.len() as f64) as usize / 188 * 188;
    live(s, data, place(from), place(to), || (begun.elapsed().as_secs_f64() * speed / SECONDS).min(1.0))
}

fn hashes(line: &Line) -> Vec<&str> {
    line.pieces.iter().map(|p| &p.hash[..]).collect()
}

/// Nothing stands still or jumps further than `most` seconds in any track.
fn even(name: &str, ours: &[Line], most: f64) {
    for line in ours {
        let mut times: Vec<i64> = line.pieces.iter().filter_map(|p| p.pts).collect();
        times.sort_unstable();
        let worst = times.windows(2).map(|w| w[1] - w[0]).max().unwrap();
        assert!(worst as f64 <= most * 90_000.0, "{name}: {} har ett hål på {worst}", line.codec);
    }
}

#[test]
fn bryts_med_overlapp_och_inget_saknas() {
    let data = film(SECONDS as usize, FILM);
    let from = Temp::with("fran-overlapp.ts", &data);
    const SPEED: f64 = 2.0; // The second reconnect waits three seconds.
    let begun = Instant::now();
    let server = Server::single(move |r, s| {
        let now = begun.elapsed().as_secs_f64() * SPEED;
        let Some(&until) = [7.0, 13.0, SECONDS].get(r.connection) else { return respond(s, "404 Not Found", "", b"") };
        channel(s, &data, begun, SPEED, now - 9.0, until);
        if r.connection == 1 {
            reset(s);
        }
        false
    });
    let to = Temp::new("till-overlapp.ts");
    let recording = record::start(net(&server.url("/1.ts")), &to.0, Keys::default(), &[]).unwrap();
    wait("överlapp", &recording, |s| s.reconnects == 2 && s.seconds > SECONDS - 1.5);
    let status = recording.finish();
    assert_eq!((status.phase, status.reconnects, status.joined, status.skipped), (Phase::Done, 2, 0, 0), "{status:?}");
    sound("överlapp", &to.0);
    let (mut right, ours) = (lines(&from.0), lines(&to.0));
    let start = right[0].pieces[0].pts.unwrap();
    for (right, ours) in right.iter_mut().zip(&ours) {
        right.pieces.retain(|p| p.pts.unwrap() >= start - 90);
        right.pieces.truncate(ours.pieces.len());
        assert!(ours.pieces.len() > 400, "{}", ours.pieces.len());
    }
    same("överlapp", &right, &ours);
    assert_eq!((server.most_open(), server.refused(), server.open_now()), (1, 0, 0));
}

/// What was broadcast during the interruption is gone, or it comes back with other times.
#[test]
fn bryts_och_nagot_saknas() {
    let (first, second) = (film(SECONDS as usize, FILM), film(SECONDS as usize, &[FILM, &["-output_ts_offset", "7000"]].concat()));
    std::thread::scope(|scope| {
        for (name, after) in [("samma tider", &first), ("andra tider", &second)] {
            let (first, after) = (first.clone(), after.clone());
            scope.spawn(move || {
                let (a, b) = (Temp::with(&format!("fran-{name}-a.ts"), &first), Temp::with(&format!("fran-{name}-b.ts"), &after));
                let begun = Instant::now();
                let server = Server::single(move |r, s| match r.connection {
                    0 => channel(s, &first, begun, SPEED, 0.0, 6.0) && false,
                    // Between two key frames.
                    1 => channel(s, &after, begun - Duration::from_secs(3), SPEED, 12.5, SECONDS) && false,
                    _ => respond(s, "404 Not Found", "", b""),
                });
                let to = Temp::new(&format!("till-{name}.ts"));
                let recording = record::start(net(&server.url("/1.ts")), &to.0, Keys::default(), &[]).unwrap();
                wait(name, &recording, |s| s.reconnects == 1 && s.seconds > 11.0);
                let status = recording.finish();
                assert_eq!((status.phase, status.reconnects, status.joined), (Phase::Done, 1, 1), "{name}: {status:?}");
                assert!(status.skipped > 0 && status.skipped < 26, "{name}: {status:?}");
                sound(name, &to.0);
                let (a, b, ours) = (lines(&a.0), lines(&b.0), lines(&to.0));
                // The picture is gone until the next key frame, but the sound is heard.
                even(name, &ours[..1], 1.1);
                even(name, &ours[1..], 0.3);
                for (at, line) in ours.iter().enumerate() {
                    let (got, before, later) = (hashes(line), hashes(&a[at]), hashes(&b[at]));
                    let skip = before.iter().position(|h| *h == got[0]).unwrap();
                    let same = got.iter().zip(&before[skip..]).take_while(|(a, b)| a == b).count();
                    let from = later.windows(3).position(|w| *w == got[same..same + 3]).unwrap_or_else(|| panic!("{name}: spår {at}, {same} av {}: {:?}", got.len(), &line.pieces[same - 2..same + 4]));
                    let good = got[same..].iter().zip(&later[from..]).take_while(|(a, b)| a == b).count();
                    assert_eq!(good, got.len() - same, "{name}: spår {at}: {:?}", &line.pieces[same + good - 1..][..3]);
                    assert!(same > 100 && got.len() - same > 100, "{name}: {same} av {}", got.len());
                    assert!(at > 0 || line.pieces[same].key, "{name}: fortsätter inte vid en nyckelbild");
                }
                assert_eq!((server.most_open(), server.refused()), (1, 0));
            });
        }
    });
}

/// The counters in TS continue across the splice, as when a sender just changes source.
pub fn joined(parts: &[Vec<u8>]) -> Vec<u8> {
    let (mut data, mut counters) = (parts.concat(), std::collections::HashMap::new());
    for p in data.chunks_mut(188) {
        let count = counters.entry((p[1] & 31, p[2])).or_insert(0u8);
        *count = count.wrapping_add(p[3] >> 4 & 1);
        p[3] = p[3] & 0xf0 | *count & 15;
    }
    data
}

/// The times jump forward and then back in the middle of the same connection.
#[test]
fn tiderna_hoppar_utan_avbrott() {
    let parts = ["100", "50000", "3"].map(|offset| film(4, &[FILM, &["-output_ts_offset", offset]].concat()));
    let sources: Vec<Vec<Line>> = parts.iter().enumerate().map(|(n, p)| lines(&Temp::with(&format!("fran-hopp-{n}.ts"), p).0)).collect();
    let to = Temp::new("till-hopp.ts");
    let status = all("hopp", whole(&joined(&parts)), Keys::default(), &to.0);
    let ours = lines(&to.0);
    assert_eq!(status.joined, 2, "{status:?}");
    assert!((status.seconds - 12.0).abs() < 0.5, "{status:?}");
    even("hopp", &ours, 0.15);
    let mut at = [0; 3];
    for (n, part) in sources.iter().enumerate() {
        let mut moved = Vec::new();
        for (line, (right, ours)) in part.iter().zip(&ours).enumerate() {
            // The first part is gone where the sound starts before the picture.
            let skip = right.pieces.iter().position(|p| p.hash == ours.pieces[at[line]].hash).unwrap();
            assert!(skip <= 3, "del {n}, spår {line}: {skip} borta");
            for (a, b) in right.pieces[skip..].iter().zip(&ours.pieces[at[line]..]) {
                assert_eq!((&a.hash, a.key), (&b.hash, b.key), "del {n}, spår {line}");
                moved.push(b.pts.unwrap() - a.pts.unwrap());
            }
            at[line] += right.pieces.len() - skip;
        }
        // Picture and sound belong together as before in each part.
        let (least, most) = (moved.iter().min().unwrap(), moved.iter().max().unwrap());
        assert!(most - least < 900, "del {n}: {least} {most}");
    }
    assert_eq!(at.to_vec(), ours.iter().map(|l| l.pieces.len()).collect::<Vec<_>>());
}

/// The counter in TS wraps after 26.5 hours. That is not a jump.
#[test]
fn tiden_slar_runt() {
    let data = film(8, &[FILM, &["-output_ts_offset", "95438"]].concat());
    let (from, to) = (Temp::with("fran-varv.ts", &data), Temp::new("till-varv.ts"));
    let pts = |data: &[u8]| {
        let mut demuxer = TsDemuxer::new();
        demuxer.push(data);
        demuxer.finish();
        std::iter::from_fn(|| demuxer.next_packet()).filter_map(|p| p.pts).collect::<Vec<_>>()
    };
    let raw = pts(&data);
    assert!(raw.iter().max().unwrap() - raw.iter().min().unwrap() > 1 << 32, "provet slår inte runt");
    let status = all("varv", whole(&data), Keys::default(), &to.0);
    assert_eq!((status.joined, status.skipped), (0, 0));
    same("varv", &lines(&from.0), &lines(&to.0));
    assert!(pts(&to.read()).iter().all(|&t| t < 20 * 90_000));
    // And ffmpeg decodes all of it without an error.
    let raw = ffmpeg(&["-xerror", "-i", &to.0, "-map", "0:v", "-f", "rawvideo", "-pix_fmt", "gray"], &[]);
    assert_eq!(raw.len(), 200 * 320 * 240);
}
