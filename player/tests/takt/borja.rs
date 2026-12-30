//! Starts directly at a place in the film, without showing or fetching the beginning first.
use super::dash::dash;
use super::mp4::{FMP4, SECONDS, give, hls, whole};
use super::nat::{alone, net, server::{Server, file}};
use super::{FILM, Seen, check, film, listening, stream, watch_from};
use dopeplayer::demux::keys::Keys;
use dopeplayer::player::Source;
use std::io::Cursor;
use std::time::{Duration, Instant};

fn from(start: f64, input: Source, stop: Duration) -> (Seen, f64) {
    let begun = Instant::now();
    let mut waited = None;
    let seen = watch_from(Some(start), move |beeps| Box::new(listening(1.0, beeps)), input, Keys::default(), stop, |player, _| {
        if player.stats().shown > 0 {
            waited.get_or_insert(begun.elapsed().as_secs_f64());
        }
    });
    (seen, waited.unwrap_or(99.0))
}

/// The film is 12 s and flashes in only one picture every second, so the first picture shown at 7.0 is
/// bright only if it is exactly that one.
fn right(name: &str, shown: u32, (seen, waited): (Seen, f64)) {
    println!("{name}: första bilden efter {waited:.3} s, {} bilder", seen.stats.shown);
    check(name, &seen, 5, 20.0); // 7, 8, 9, 10, 11
    assert_eq!((seen.stats.shown, seen.stats.dropped, seen.stats.damaged), (shown.into(), 0, 0), "{name}");
    assert!((seen.length.as_secs_f64() - 5.0).abs() < 1.0, "{name}: {:?}", seen.length);
}

#[test]
fn borjar_pa_platsen() {
    let files = [
        ("mp4", 125, film(12, &["-c:a", "aac", "-f", "mp4"])),
        ("mkv", 125, film(12, &["-c:a", "aac", "-f", "matroska"])),
        // Here the sound starts 10 ms before the picture, so at 7.0 the picture before is still showing.
        ("ts", 126, film(12, &["-muxrate", "2M"])),
    ];
    let source = film(12, &[&SECONDS[..], &["-c:a", "aac", "-f", "matroska"]].concat());
    let lists = [
        ("hls ts", hls("borja-ts", &source, &[])),
        ("hls fmp4", hls("borja-fmp4", &source, &FMP4)),
        ("dash", dash("borja-dash", &source, &[])),
    ];
    std::thread::scope(|scope| {
        for (name, shown, data) in &files {
            scope.spawn(move || right(name, *shown, from(7.0, whole(data), Duration::MAX)));
            scope.spawn(move || {
                let copy = data.clone();
                let server = Server::single(move |r, s| file(r, s, &copy));
                right(&format!("{name} genom nätet"), *shown, from(7.0, net(&server.url("/film")), Duration::MAX));
                alone(&server);
            });
        }
        for (name, files) in lists {
            scope.spawn(move || {
                let server = Server::single(move |r, s| give(&files, r, s));
                right(name, 125, from(7.0, net(&server.url("/m")), Duration::MAX));
                alone(&server);
                let asked: Vec<String> = server.requests().iter().map(|r| r.path.clone()).collect();
                println!("{name}: {asked:?}");
                assert!(!asked.iter().any(|p| p.contains("allt0.") || p.contains("00001.")), "{name}: början hämtades: {asked:?}");
            });
        }
    });
}

#[test]
fn borjar_fran_borjan_nar_det_inte_gar_att_hoppa() {
    let (seen, _) = from(7.0, stream(Cursor::new(FILM.clone())), Duration::MAX);
    check("från ett rör", &seen, 12, 20.0);
    assert_eq!(seen.stats.shown, 300);
}
