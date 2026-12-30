//! HLS: the choice of quality and language while playing.
use super::server::{Server, respond};
use super::hasty;
use dopeplayer::net::{Chunk, Feed, Options};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

const MASTER: &str = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000\n/tung/l\n#EXT-X-STREAM-INF:BANDWIDTH=100000\n/latt/l\n";

/// Segments of a tenth, where the heavy one is slow the first `slow` times.
fn server(count: usize, slow: u64) -> Server {
    let heavy = AtomicU64::new(0);
    Server::single(move |r, s| {
        if r.path == "/m" {
            return respond(s, "200 OK", "", MASTER.as_bytes());
        }
        if r.path.ends_with("/l") {
            let bits: String = (0..count).map(|n| format!("#EXTINF:0.1,\n{n}\n")).collect();
            return respond(s, "200 OK", "", format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n{bits}#EXT-X-ENDLIST\n").as_bytes());
        }
        let late = r.path.starts_with("/tung") && heavy.fetch_add(1, Ordering::SeqCst) < slow;
        std::thread::sleep(Duration::from_millis(if late { 170 } else { 10 }));
        respond(s, "200 OK", "", &super::packets(20))
    })
}

/// Which variant the segments came from, one letter per segment, and how many switches were reported.
fn taken(waits: f32, count: usize, slow: u64) -> (String, usize) {
    let server = server(count, slow);
    let mut feed = Feed::new(&server.url("/m"), Options { waits, ..hasty() }).unwrap();
    let (data, events) = super::everything(&mut feed).unwrap();
    assert_eq!(data.len(), count * 20 * 188, "varje bit en gång");
    let pieces: Vec<String> = server.requests().iter().map(|r| r.path.clone()).filter(|p| p != "/m" && !p.ends_with("/l")).collect();
    let numbers: Vec<usize> = pieces.iter().map(|p| p.rsplit('/').next().unwrap().parse().unwrap()).collect();
    assert!(numbers.iter().copied().eq(0..count), "{pieces:?}");
    assert_eq!((server.most_open(), server.refused()), (1, 0));
    (pieces.iter().map(|p| &p[1..2]).collect(), events.iter().filter(|e| **e == Chunk::New).count())
}

#[test]
fn tillbaka_till_den_tyngre_nar_natet_racker_igen() {
    // The calm is 20 s times 0.02, and twice as long after a drop.
    let start = Instant::now();
    let (taken, breaks) = taken(0.02, 160, 2);
    println!("{taken} på {:?}", start.elapsed());
    assert!(taken.starts_with("ttlllll") && taken.ends_with("tttttttttt"), "{taken}");
    let light = taken.matches('l').count();
    assert!((40..100).contains(&light), "{light}: varken för tidigt eller för sent");
    assert_eq!(breaks, 2);
}

#[test]
fn pendlar_aldrig() {
    // The heavy one is never enough. Without waiting the limit on the number of attempts shows.
    let (taken, breaks) = taken(0.0, 100, u64::MAX);
    assert_eq!(taken, format!("tt{0}tt{0}tt{1}", "llll", "l".repeat(100 - 14)));
    assert_eq!(breaks, 5);
}

#[test]
fn spraket_som_onskas() {
    let server = Server::single(|r, s| {
        let media = |name: &str, language: &str, more: &str| {
            format!("#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"{name}\",LANGUAGE=\"{language}\",URI=\"/{name}/l\"{more}\n")
        };
        let list = "#EXTM3U\n#EXTINF:1,\nbit\n#EXT-X-ENDLIST\n";
        match r.path.as_str() {
            "/m" => {
                let described = ",CHARACTERISTICS=\"public.accessibility.describes-video\"";
                let sounds = [media("eng", "en", ",DEFAULT=YES"), media("syn", "sv", described), media("sve", "sv-SE", ""), media("fin", "fi", "")];
                respond(s, "200 OK", "", format!("#EXTM3U\n{}#EXT-X-STREAM-INF:BANDWIDTH=1,AUDIO=\"a\"\n/bild/l\n", sounds.concat()).as_bytes())
            }
            p if p.ends_with("/l") => respond(s, "200 OK", "", list.as_bytes()),
            _ => respond(s, "200 OK", "", &super::packets(3)),
        }
    });
    for (languages, want) in [(vec![], "/eng/"), (vec!["swe"], "/sve/"), (vec!["nor", "fin"], "/fin/"), (vec!["tyska"], "/eng/")] {
        let before = server.requests().len();
        let languages = languages.into_iter().map(String::from).collect();
        let mut feed = Feed::new(&server.url("/m"), Options { languages, ..hasty() }).unwrap();
        super::everything(&mut feed).unwrap();
        let asked: Vec<String> = server.requests()[before..].iter().map(|r| r.path.clone()).collect();
        // Only the lists that are needed: the main list, the picture and one sound.
        assert_eq!(asked.len(), 5, "{asked:?}");
        assert_eq!(asked.iter().filter(|p| p.starts_with(want)).count(), 2, "{asked:?}");
        assert_eq!(feed.listed().len(), 4);
    }
    assert_eq!((server.most_open(), server.refused()), (1, 0));
}
