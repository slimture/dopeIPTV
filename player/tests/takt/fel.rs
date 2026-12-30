//! Whose fault it is when the picture stops, for each way it can go wrong.
use super::nat::{alone, net, server::{Request, Server, live, respond}};
use super::{film, watch_until};
use dopeplayer::net::{Cause, Feed, Options};
use dopeplayer::player::{Source, fault::Fault};
use std::io::Write;
use std::net::TcpStream;
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

const LONG: f64 = 20.0;
static CHANNEL: LazyLock<Arc<Vec<u8>>> = LazyLock::new(|| Arc::new(film(LONG as u32, &["-vf", "noise=alls=40:allf=t", "-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-b:v", "1M", "-c:a", "aac"])));
/// Here something breaks, and this much exists ahead.
const BREAKS: f64 = 4.0;
const LEAD: f64 = 1.0;

fn hello(s: &mut TcpStream) -> bool {
    s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\n\r\n").is_ok()
}

/// Sends with a head start. `clock` converts the time to how much exists.
fn send(s: &mut TcpStream, data: &[u8], until: f64, clock: impl Fn(f64) -> f64) -> bool {
    let begun = Instant::now();
    let end = (until / LONG * data.len() as f64) as usize / 188 * 188;
    hello(s) && live(s, data, 0, end, || (clock(begun.elapsed().as_secs_f64()) / LONG).min(1.0))
}

/// All different answers in order, with when they first came.
fn faults(seconds: f64, serve: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> Vec<(f64, Fault)> {
    until_still(seconds, serve).0
}

/// Like `faults`, and when the last picture was shown.
fn until_still(seconds: f64, serve: impl Fn(&Request, &mut TcpStream) -> bool + Send + Sync + 'static) -> (Vec<(f64, Fault)>, f64) {
    let server = Server::single(serve);
    let mut found: Vec<(f64, Fault)> = Vec::new();
    let mut start = Instant::now();
    let seen = watch_until(net(&server.url("/1.ts")), 1.0, Duration::from_secs_f64(seconds), |player, time| {
        start = Instant::now() - time;
        if let Some(fault) = player.fault().filter(|f| found.last().is_none_or(|l| l.1 != *f)) {
            found.push((time.as_secs_f64(), fault));
        }
    });
    let gaps: Vec<_> = seen.pts.windows(2).filter(|w| w[1] > w[0] + 9000).map(|w| ((w[0] - seen.pts[0]) / 9000, (w[1] - w[0]) / 9000)).collect();
    println!("{found:.1?} hål i tiondelar {gaps:?} {:?}", seen.stats);
    alone(&server);
    (found, seen.shown.last().map_or(0.0, |last| last.duration_since(start).as_secs_f64()))
}

/// The last thing said is `wanted`, and it is not said while the picture is moving. The film ends a few
/// milliseconds before `BREAKS`, so it is the last picture that decides and not the clock. It and the
/// error can come in the same round here in the test, and the error is read first.
fn only((found, still): &(Vec<(f64, Fault)>, f64), wanted: Fault) {
    let (at, fault) = found.last().copied().expect("ska säga något");
    assert_eq!(fault, wanted, "{found:?}");
    assert!(*still > BREAKS - 0.5 && at > *still - 0.01 && at < BREAKS + 4.0, "inte innan bilden står still, {still:.3}: {found:?}");
}

#[test]
fn servern_stanger_och_ar_trasig() {
    let data = CHANNEL.clone();
    only(&until_still(8.0, move |r, s| if r.connection == 0 { send(s, &data, BREAKS, |t| t + LEAD) && false } else { respond(s, "502 Bad Gateway", "", b"") }), Fault::Server);
}

#[test]
fn namnet_gar_inte_att_sla_upp() {
    let data = CHANNEL.clone();
    // The first time it works, then the server points to a name that does not exist.
    only(&until_still(9.0, move |r, s| if r.connection == 0 { send(s, &data, BREAKS, |t| t + LEAD) && false } else { respond(s, "302 Found", "Location: http://finns-inte.invalid/1.ts\r\n", b"") }), Fault::Connection);
}

#[test]
fn kontot_ar_upptaget() {
    let data = CHANNEL.clone();
    only(&until_still(8.0, move |r, s| if r.connection == 0 { send(s, &data, BREAKS, |t| t + LEAD) && false } else { respond(s, "401 Unauthorized", "", b"") }), Fault::Account);
}

#[test]
fn for_langsamt_eller_tyst_pekar_inte_ut_nagon() {
    let data = CHANNEL.clone();
    let slow = faults(9.0, move |_, s| send(s, &data, LONG, |t| if t < BREAKS { t + LEAD } else { BREAKS + LEAD + (t - BREAKS) * 0.4 }));
    assert!(!slow.is_empty() && slow.iter().all(|f| f.1 == Fault::Slow), "{slow:?}");
    let data = CHANNEL.clone();
    let silent = faults(8.0, move |_, s| send(s, &data, LONG, |t| (t + LEAD).min(BREAKS + LEAD)));
    assert!(!silent.is_empty() && silent.iter().all(|f| f.1 == Fault::Slow), "{silent:?}");
}

#[test]
fn data_kommer_men_ar_skrap() {
    // Everything after a point is random: the right speed, but nothing to play.
    let mut data = CHANNEL.to_vec();
    let from = (BREAKS / LONG * data.len() as f64) as usize;
    let mut seed = 1u32;
    data[from..].iter_mut().for_each(|b| {
        seed = seed.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        *b = (seed >> 24) as u8;
    });
    only(&until_still(9.0, move |_, s| send(s, &data, LONG, |t| t + LEAD)), Fault::Stream);
}

#[test]
fn bilden_ar_trasig_men_ljudet_gar() {
    // The pictures keep their times, but the content is zeros for two seconds.
    let mut data = CHANNEL.to_vec();
    let place = |t: f64| (t / LONG * data.len() as f64) as usize / 188;
    let (from, to) = (place(BREAKS), place(BREAKS + 2.5));
    for packet in data.chunks_mut(188).skip(from).take(to - from) {
        let picture = u16::from_be_bytes([packet[1] & 31, packet[2]]) == 256;
        if picture && packet[1] & 0x40 == 0 {
            packet[60..].fill(0x55);
        }
    }
    let found = faults(12.0, move |_, s| send(s, &data, LONG, |t| t + LEAD));
    assert!(!found.is_empty() && found.iter().all(|f| f.1 == Fault::Stream), "{found:?}");
}

#[test]
fn appens_server_vet_vad_som_ar_fel_bakom_den() {
    // Silent for seven seconds. The usual limit is five, but reconnecting does not help.
    let data = CHANNEL.clone();
    let server = Server::single(move |_, s| send(s, &data, LONG, |t| if t > BREAKS && t < BREAKS + 7.0 { BREAKS + LEAD } else { t + LEAD }));
    let source = Source::Net(Box::new(Feed::new(&server.url("/1.ts"), Options { relay: true, ..Options::default() }).unwrap()));
    let mut found = Vec::new();
    let seen = watch_until(source, 1.0, Duration::from_secs(14), |player, time| {
        let time = time.as_secs_f64();
        player.blame((BREAKS..BREAKS + 7.0).contains(&time).then_some(Cause::Unreachable));
        found.extend(player.fault().map(|f| (time, f)));
        if time > BREAKS + 2.0 && time < BREAKS + 6.0 {
            assert_eq!(player.cause(), Some(Cause::Unreachable));
        }
    });
    alone(&server);
    assert_eq!((server.requests().len(), seen.stats.stalls, seen.stats.reconnects), (1, 1, 0));
    let told: Vec<_> = found.iter().filter(|f| f.0 < BREAKS + 6.9).collect();
    assert!(!told.is_empty() && told.iter().all(|f| f.0 > BREAKS && f.1 == Fault::Connection), "{:?}", told.first());
}

#[test]
fn inget_sags_nar_forradet_racker() {
    let data = CHANNEL.clone();
    // Breaks and is refused for one second, with three seconds in the buffer.
    let begun = Instant::now();
    let found = faults(9.0, move |r, s| {
        let now = begun.elapsed().as_secs_f64();
        match r.connection {
            0 => send(s, &data, BREAKS + 3.0, |t| t + 3.0) && false,
            _ if now < BREAKS + 1.0 => respond(s, "503 Service Unavailable", "", b""),
            _ => {
                let at = (3.0 / LONG * data.len() as f64) as usize / 188 * 188;
                hello(s) && live(s, &data, at, data.len(), || ((begun.elapsed().as_secs_f64() + 3.0) / LONG).min(1.0))
            }
        }
    });
    assert_eq!(found, []);
}
