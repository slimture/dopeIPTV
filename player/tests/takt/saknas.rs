//! Direktsänd HLS där bitar saknas hos servern, kommer för sent eller är borta för att nätet
//! är det. Bilden får stå still så lite som det går, och inget som finns får hoppas över.
use super::hls::{Files, all, pieces};
use super::nat::{alone, server::{Server, reset, respond}};
use super::{Seen, common::fair, film, watch_until};
use dopeplayer::net::{Feed, Options};
use dopeplayer::player::Source;
use std::sync::{Arc, LazyLock};
use std::time::{Duration, Instant};

const SECONDS: usize = 64;
/// Bild och ljud i samma bitar, en sekund långa.
static WHOLE: LazyLock<Arc<Files>> = LazyLock::new(|| {
    let mut files = Files::new();
    assert_eq!(pieces(&film(SECONDS as u32, &["-force_key_frames", "expr:gte(t,n_forced)"]), "allt", &mut files), SECONDS);
    Arc::new(files)
});
/// Bilden och ljudet i varsin lista.
static APART: LazyLock<Arc<Files>> = LazyLock::new(|| Arc::new(all(SECONDS)));

/// Det servern gör med en fråga.
#[derive(Clone, Copy, PartialEq)]
enum Does {
    Give,
    Says(&'static str),
    /// Förbindelsen dör utan svar.
    Dies,
}
use Does::{Dies, Give, Says};
const MISSING: Does = Says("404 Not Found");

/// En fråga: vilken sorts bit, eller inget när det är listan, numret, hur länge sedan den
/// syntes i listan, och hur länge sedan provet började.
struct Asked<'a> {
    kind: Option<&'a str>,
    number: usize,
    listed: f64,
    time: f64,
}

/// En sändning där varje bit är `each` sekunder och listan har de senaste `window` bitarna.
/// Den första bilden kommer ur bit `window - 3`.
fn channel(files: Arc<Files>, each: usize, window: usize, does: impl Fn(&Asked) -> Does + Send + Sync + 'static) -> Server {
    let begun = Instant::now();
    Server::single(move |r, s| {
        let time = begun.elapsed().as_secs_f64();
        let path = r.path.trim_start_matches('/');
        if path == "m" {
            let text = "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"English\",DEFAULT=YES,AUTOSELECT=YES,URI=\"en.m3u8\"\n\
                #EXT-X-STREAM-INF:BANDWIDTH=2000000,AUDIO=\"a\"\nbild.m3u8\n";
            return respond(s, "200 OK", "", text.as_bytes());
        }
        let name = path.strip_suffix(".m3u8");
        let piece = path.trim_end_matches(".ts");
        let kind = piece.trim_end_matches(|c: char| c.is_ascii_digit());
        let number: usize = piece[kind.len()..].parse().unwrap_or(0);
        let listed = time - (number + 1).saturating_sub(window) as f64 * each as f64;
        match does(&Asked { kind: if name.is_some() { None } else { Some(kind) }, number, listed, time }) {
            Give => {}
            Says(status) => return respond(s, status, "", b""),
            Dies => {
                reset(s);
                return false;
            }
        }
        if let Some(name) = name {
            let end = window + (time / each as f64) as usize;
            let mut text = format!("#EXTM3U\n#EXT-X-TARGETDURATION:{each}\n#EXT-X-MEDIA-SEQUENCE:{}\n", end - window);
            (end - window..end).for_each(|n| text += &format!("#EXTINF:{each},\n{name}{n}.ts\n"));
            return respond(s, "200 OK", "", text.as_bytes());
        }
        let data: Vec<u8> = (number * each..(number + 1) * each).filter_map(|n| files.get(&format!("/{kind}{n}.ts"))).flatten().copied().collect();
        respond(s, "200 OK", "", &data)
    })
}

/// Vad tittaren märker.
#[derive(Debug)]
struct Felt {
    /// Så länge stod bilden still som mest, i sekunder.
    still: f64,
    /// Så stora hål finns det i bildernas tider, i sekunder. Ett längre hål fogar spelaren ihop.
    lost: f64,
    stalls: u64,
}

fn feel(name: &str, server: &Server, path: &str, timeshift: usize, stop: f64) -> (Felt, Seen) {
    let feed = Feed::new(&server.url(path), Options { timeshift, ..Options::default() }).unwrap();
    let (mut log, mut last) = (Vec::new(), 0);
    let seen = watch_until(Source::Net(Box::new(feed)), 1.0, Duration::from_secs_f64(stop), |player, _| {
        while let Some((number, at, event)) = player.event(last) {
            last = number;
            log.push(format!("{:.1} s: {event}", at.as_secs_f64()));
        }
    });
    // Också om den aldrig kom i gång igen.
    let end = seen.length.as_secs_f64() - seen.shown.last().map_or(0.0, |l| (*l - seen.shown[0]).as_secs_f64()) - 0.1;
    let still = seen.shown.windows(2).map(|w| (w[1] - w[0]).as_secs_f64()).fold(end, f64::max);
    let mut asked = std::collections::BTreeMap::<String, usize>::new();
    server.requests().iter().for_each(|r| *asked.entry(r.path.clone()).or_default() += 1);
    let again: Vec<_> = asked.iter().filter(|a| *a.1 > 1 && !a.0.contains("m3u8")).collect();
    let steps: f64 = seen.pts.windows(2).map(|w| (w[1] as f64 - w[0] as f64) / 90_000.0 - 0.04).filter(|s| *s > 0.02).sum();
    let felt = Felt { still, lost: steps, stalls: seen.stats.stalls };
    println!("{name}: {felt:.2?}, {} bilder, {} frågor, frågade igen {again:?}, {:?}\n   {}", seen.shown.len(), server.requests().len(), seen.error, log.join("\n   "));
    (felt, seen)
}

type Case = (&'static str, usize, usize, f64, fn(&Asked) -> Does);

/// Alla fallen på en gång. `right` ser på varje.
fn all_of(cases: &[Case], right: impl Fn(&str, &Felt, &Seen) + Sync) {
    LazyLock::force(&WHOLE);
    std::thread::scope(|scope| {
        for &(name, each, window, stop, does) in cases {
            for timeshift in [0, 64 << 20] {
                let right = &right;
                scope.spawn(move || {
                    let server = channel(WHOLE.clone(), each, window, does);
                    let name = format!("{name}{}", if timeshift > 0 { ", sparat" } else { "" });
                    let (felt, seen) = feel(&name, &server, "/allt.m3u8", timeshift, stop);
                    right(&name, &felt, &seen);
                    alone(&server);
                });
            }
        }
    });
}

fn is(asked: &Asked, gone: &[usize]) -> bool {
    asked.kind.is_some() && gone.contains(&asked.number)
}

/// Bitar som aldrig kommer. Det som finns efter dem ska synas direkt när de skulle ha visats.
#[test]
fn bitar_som_ar_borta_i_en_sandning() {
    fair(|| {
        let cases: [Case; 7] = [
            ("en av 1 s", 1, 6, 12.0, |a| if is(a, &[8]) { MISSING } else { Give }),
            ("två av 1 s", 1, 6, 14.0, |a| if is(a, &[8, 9]) { MISSING } else { Give }),
            ("två av 4 s", 4, 4, 26.0, |a| if is(a, &[4, 5]) { MISSING } else { Give }),
            ("tre av 2 s", 2, 6, 20.0, |a| if is(a, &[6, 7, 8]) { MISSING } else { Give }),
            ("två av 1 s, 410", 1, 6, 14.0, |a| if is(a, &[8, 9]) { Says("410 Gone") } else { Give }),
            ("två av 6 s", 6, 4, 34.0, |a| if is(a, &[4, 5]) { MISSING } else { Give }),
            ("varannan av 1 s", 1, 6, 16.0, |a| if is(a, &[8, 10, 12]) { MISSING } else { Give }),
        ];
        // Tre bitar finns i förväg. Efter dem kan bilden inte gå förrän nästa bit som finns har sänts,
        // och efter ett stopp samlas det i en sekund. Ett hål på högst en sekund får stå kvar.
        let most = [("en av 1 s", 1.25), ("två av 1 s", 1.4), ("två av 4 s", 0.6), ("två av 6 s", 0.6), ("tre av 2 s", 2.6), ("varannan av 1 s", 1.4)];
        all_of(&cases, |name, felt, seen| {
            let most = most.iter().find(|m| name.starts_with(m.0)).unwrap().1;
            assert!(felt.still < most && felt.stalls <= 1 && seen.error.is_none(), "{name}: {felt:?}");
        });
    });
}

/// Bitar som kommer lite efter att de har synts i listan, och en server som är borta ett tag.
/// Inget av det får hoppas över.
#[test]
fn bitar_som_drojer_i_en_sandning() {
    fair(|| {
        let cases: [Case; 7] = [
            ("bitarnas server borta i 4 s", 2, 6, 20.0, |a| if a.kind.is_some() && (4.0..8.0).contains(&a.time) { Dies } else { Give }),
            ("404 på alla bitar i 4 s", 2, 6, 20.0, |a| if a.kind.is_some() && (4.0..8.0).contains(&a.time) { MISSING } else { Give }),
            ("0,7 s för sent", 2, 6, 16.0, |a| if a.kind.is_some() && a.number > 5 && a.listed < 0.7 { MISSING } else { Give }),
            ("en bit 1,5 s för sent", 2, 6, 16.0, |a| if is(a, &[7]) && a.listed < 1.5 { MISSING } else { Give }),
            ("nätet borta i 5 s", 2, 6, 20.0, |a| if (4.0..9.0).contains(&a.time) { Dies } else { Give }),
            ("503 i 4 s", 2, 6, 20.0, |a| if (4.0..8.0).contains(&a.time) { Says("503 Busy") } else { Give }),
            ("404 på allt i 4 s", 2, 6, 20.0, |a| if (4.0..8.0).contains(&a.time) { MISSING } else { Give }),
        ];
        all_of(&cases, |name, felt, seen| {
            // En bit frågas det efter varje halv sekund när bilden väntar. När listan också är borta
            // tar det upp till två sekunder innan det märks att den är tillbaka.
            let most = if name.contains("för sent") { 0.12 } else if name.contains("bitar") { 0.8 } else { 1.7 };
            assert!(felt.still < most && felt.lost < 0.25 && seen.error.is_none(), "{name}: {felt:?}");
        });
    });
}

/// Bilden och ljudet i varsin lista: samma del saknas i båda, eller bara i den ena.
#[test]
fn bitar_som_ar_borta_i_en_av_tva_listor() {
    fair(|| {
        LazyLock::force(&APART);
        std::thread::scope(|scope| {
            let cases: [(&str, fn(&Asked) -> bool); 3] = [("båda", |_| true), ("bara ljudet", |a| a.kind == Some("en")), ("bara bilden", |a| a.kind == Some("bild"))];
            for (name, which) in cases {
                scope.spawn(move || {
                    let server = channel(APART.clone(), 1, 6, move |a| if is(a, &[8, 9]) && which(a) { MISSING } else { Give });
                    let (felt, seen) = feel(name, &server, "/m", 0, 14.0);
                    // Saknas bara bilden står den stilla medan ljudet går, i två sekunder.
                    let most = if name == "bara bilden" { 2.4 } else { 1.4 };
                    assert!(felt.still < most && felt.stalls <= 1 && seen.error.is_none(), "{name}: {felt:?}");
                    alone(&server);
                });
            }
        });
    });
}
