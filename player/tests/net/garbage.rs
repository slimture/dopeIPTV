//! Garbage with seeds: nothing may crash, hang or eat memory.
use super::everything;
use super::server::{Server, respond};
use dopeplayer::net::hls::playlist;
use dopeplayer::net::url::Url;
use dopeplayer::net::{Feed, Options};
use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;
use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::Write;
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// Remembers the largest piece of memory the thread has asked for.
struct Watching;

thread_local!(static LARGEST: Cell<usize> = const { Cell::new(0) });

fn note(size: usize) {
    let _ = LARGEST.try_with(|l| l.set(l.get().max(size)));
}

// SAFETY: everything is passed on to the system.
unsafe impl GlobalAlloc for Watching {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        note(layout.size());
        unsafe { System.alloc(layout) }
    }
    unsafe fn dealloc(&self, at: *mut u8, layout: Layout) {
        unsafe { System.dealloc(at, layout) }
    }
    unsafe fn realloc(&self, at: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        note(size);
        unsafe { System.realloc(at, layout, size) }
    }
}

#[global_allocator]
static WATCHING: Watching = Watching;

struct Random(u64);

impl Random {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }

    fn below(&mut self, limit: usize) -> usize {
        (self.next() % limit.max(1) as u64) as usize
    }

    /// Changes, removes, duplicates and inserts a little here and there.
    fn spoil(&mut self, data: &mut Vec<u8>, words: &[&str]) {
        for _ in 0..1 + self.below(6) {
            let at = self.below(data.len());
            match self.below(5) {
                0 if !data.is_empty() => data[at] = self.next() as u8,
                1 => data.truncate(at),
                2 => {
                    let word = words[self.below(words.len())];
                    data.splice(at..at, word.bytes());
                }
                3 => {
                    let to = (at + self.below(40)).min(data.len());
                    data.drain(at..to);
                }
                _ => {
                    let to = (at + self.below(200)).min(data.len());
                    let copy = data[at..to].to_vec();
                    data.splice(at..at, copy);
                }
            }
        }
    }
}

const LIST: &str = "#EXTM3U\n#EXT-X-VERSION:4\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:7\n#EXT-X-KEY:METHOD=AES-128,\
    URI=\"k\",IV=0x10\n#EXTINF:1.0,a\n#EXT-X-BYTERANGE:188@188\na.ts\n#EXT-X-KEY:METHOD=NONE\n#EXT-X-DISCONTINUITY\n\
    #EXT-X-MAP:URI=\"m\",BYTERANGE=\"188@0\"\n#EXT-X-PROGRAM-DATE-TIME:2026-12-24T15:00:00.5+01:00\n\
    #EXTINF:1.0,\n../b.ts?x=1\n#EXT-X-ENDLIST\n";
const MASTER: &str = "#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID=\"a\",NAME=\"n\",LANGUAGE=\"sv\",URI=\"b\"\n\
    #EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"t\",FORCED=YES,URI=\"t\"\n\
    #EXT-X-STREAM-INF:BANDWIDTH=9000000,AUDIO=\"a\",SUBTITLES=\"t\",RESOLUTION=1x1\n/1/l\n#EXT-X-STREAM-INF:BANDWIDTH=1\n/2/l\n";
const WORDS: [&str; 18] = [
    "18446744073709551615", "-1", "0", "1e308", "NaN", "\n", "\"", ",", "=", "#EXT-X-MEDIA-SEQUENCE:4611686018427387903\n",
    "#EXT-X-DISCONTINUITY\n", "T99:99:99+99:99", "å", "@", "\r\n\r\n", ":", "ffffffffffffffff", "#EXTINF:",
];

#[test]
fn spellistor() {
    let mut random = Random(0x5eed);
    let start = Instant::now();
    let (mut good, mut bad) = (0, 0);
    LARGEST.set(0);
    for round in 0..200_000 {
        let mut data = if round % 2 == 0 { LIST } else { MASTER }.as_bytes().to_vec();
        random.spoil(&mut data, &WORDS);
        if playlist::parse(&data).is_ok() { good += 1 } else { bad += 1 }
        let text = String::from_utf8_lossy(&data);
        let base = Url::parse("http://a/b/c?d").unwrap();
        for line in text.lines() {
            if let Ok(url) = base.join(line) {
                assert!(url.target.bytes().all(|b| b.is_ascii_graphic()), "{}", url.target);
            }
        }
    }
    println!("{good} gick att tolka, {bad} inte, på {:?}, största bit minne {}", start.elapsed(), LARGEST.get());
    assert!(good > 10_000 && bad > 10_000);
    assert!(LARGEST.get() < 64 << 10);
    // Eight megabytes of what takes the most space.
    let large = format!("#EXTM3U\n{}", "a\n".repeat(playlist::MAX / 2 - 10));
    let start = Instant::now();
    assert!(playlist::parse(large.as_bytes()).is_err());
    let quotes = format!("#EXTM3U\n#EXT-X-STREAM-INF:{}\nx\n", "A=\"".repeat(1 << 20));
    let _ = playlist::parse(quotes.as_bytes());
    assert!(start.elapsed() < Duration::from_secs(2), "{:?}", start.elapsed());
}

const MPD: &str = "<?xml version='1.0'?>\n<MPD type='dynamic' availabilityStartTime='2026-01-01T00:00:00Z' timeShiftBufferDepth='PT1M'>\
    <Period id='1' start='PT5S'><AdaptationSet mimeType='video/mp4' lang='sv'><SegmentTemplate media='$Number%05d$-$Time$' timescale='10' startNumber='7' \
    presentationTimeOffset='100'><SegmentTimeline><S t='100' d='20' r='3'/><S d='10' r='-1'/></SegmentTimeline></SegmentTemplate>\
    <Representation id='a' bandwidth='5'/></AdaptationSet></Period><Period id='2' start='PT1M' duration='PT30S'><AdaptationSet contentType='audio'>\
    <SegmentTemplate media='$Number$' duration='3' timescale='2'/><Representation id='b' mimeType='audio/mp4'><BaseURL>x/</BaseURL></Representation></AdaptationSet>\
    <AdaptationSet mimeType='video/mp4'><SegmentList duration='2'><SegmentURL media='q' mediaRange='1-5'/></SegmentList><Representation id='c'/></AdaptationSet></Period></MPD>";

#[test]
fn beskrivningar_i_dash() {
    use dopeplayer::net::dash::mpd;
    let words = [
        "18446744073709551615", "-1", "0", "1e308", "PT99999999H", "r='9223372036854775807'", "'", "\"", "<", "/>", "<S d='1'/>", "&#x110000;",
        "timescale='1099511627776'", "duration='1'", "$", "%99999999d", "<Period>", "</Period>", "<!--", "d='18446744073709551615'",
    ];
    let url = Url::parse("http://a/b").unwrap();
    let mut random = Random(0xda5);
    let start = Instant::now();
    LARGEST.set(0);
    let (mut good, mut bad, mut count) = (0, 0, 0);
    for _ in 0..60_000 {
        let mut data = MPD.as_bytes().to_vec();
        random.spoil(&mut data, &words);
        let Ok(mpd) = mpd::parse(&data, &url) else {
            bad += 1;
            continue;
        };
        good += 1;
        for period in &mpd.periods {
            for form in period.sets.iter().flat_map(|s| &s.forms) {
                let ready = Some(random.below(500) as f64).filter(|_| mpd.dynamic);
                let list = form.pieces.list(form, random.below(50) as f64, period.end.map(|e| e - period.start), ready);
                count += list.map_or(0, |l| l.len());
            }
        }
    }
    println!("{good} gick att tolka, {bad} inte, {count} bitar på {:?}, största bit minne {}", start.elapsed(), LARGEST.get());
    assert!(good > 5000 && bad > 5000);
    assert!(LARGEST.get() < 32 << 20 && start.elapsed() < Duration::from_secs(20));
}

/// Sound without a container and WebVTT, whole and broken, in pieces of different sizes.
#[test]
fn rent_ljud_och_text() {
    use dopeplayer::demux::{Demuxer, auto::Auto};
    let id3 = b"ID3\x04\0\0\0\0\0\x3fPRIV\0\0\0\x35\0\0com.apple.streaming.transportStreamTimestamp\0\0\0\0\0\0\x01\x5f\x90";
    let mut adts = id3.to_vec();
    let mut layer = Vec::new();
    for n in 0..20u8 {
        adts.extend([0xff, 0xf1, 0x50, 0x80, 0x02, 0x1f, 0xfc]);
        adts.extend([n; 9]);
        layer.extend([0xff, 0xfd, 0x84, 0x04]);
        layer.extend([n; 380]);
    }
    let text = b"WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:900000,LOCAL:00:00:00.000\n\n1\n00:01.000 --> 00:02.000 line:10%\nHej\n\n00:03.000 --> 00:04.000\nigen\n";
    let mut random = Random(0xbad);
    let start = Instant::now();
    LARGEST.set(0);
    let mut packets = 0;
    for round in 0..30_000 {
        let mut data = [&adts[..], &layer, text][round % 3].to_vec();
        if round >= 3 {
            random.spoil(&mut data, &["ID3\x04\0\0\x7f\x7f\x7f\x7f", "MPEGTS:99999999999999999999", "LOCAL:-9", "-->", "99999999:00:00.000", "\n\n", "\u{b}w"]);
        }
        let mut demuxer = Auto::new(None, Default::default());
        for part in data.chunks(1 + random.below(300)) {
            demuxer.push(part);
        }
        if random.below(2) == 0 { demuxer.boundary() } else { demuxer.discontinuity() }
        demuxer.finish();
        let count = std::iter::from_fn(|| demuxer.next_packet()).count();
        packets += count;
    }
    println!("{packets} paket på {:?}, största bit minne {}", start.elapsed(), LARGEST.get());
    assert!(packets > 30_000 && LARGEST.get() < 256 << 10 && start.elapsed() < Duration::from_secs(10));
}

#[test]
fn svar() {
    let head = "HTTP/1.1 206 Partial Content\r\nContent-Type: video/mp2t\r\nContent-Range: bytes 0-1879/1880\r\n";
    let asked = Mutex::new(HashMap::new());
    let server = Server::new(move |r, s| {
        // The same response every time the test runs: the address and the count decide.
        let times = *asked.lock().unwrap().entry(r.path.clone()).and_modify(|n| *n += 1).or_insert(0u64);
        let mut hasher = DefaultHasher::new();
        (&r.path, times).hash(&mut hasher);
        let mut random = Random(hasher.finish() | 1);
        let list = if random.below(3) == 0 { MASTER } else { LIST };
        let body = match random.below(3) {
            0 => super::packets(10),
            _ => list.as_bytes().to_vec(),
        };
        let mut data = match random.below(4) {
            0 => format!("{head}Content-Length: {}\r\n\r\n", body.len()).into_bytes(),
            1 => b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n50\r\n".to_vec(),
            2 => format!("HTTP/1.1 302 Found\r\nLocation: /{}\r\nContent-Length: 0\r\n\r\n", random.next()).into_bytes(),
            _ => format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", body.len()).into_bytes(),
        };
        data.extend(body);
        if random.below(4) != 0 {
            random.spoil(&mut data, &WORDS);
        }
        if random.below(20) == 0 {
            return respond(s, "200 OK", "", &data);
        }
        s.write_all(&data).is_ok() && random.below(2) == 0
    });
    let start = Instant::now();
    // Each thread counts its own memory.
    let largest = std::thread::scope(|scope| {
        let threads: Vec<_> = (0..4)
            .map(|thread| {
                let server = &server;
                scope.spawn(move || {
                    let options = Options {
                        waits: 0.0,
                        response_timeout: Duration::from_millis(30),
                        silence: Duration::from_millis(30),
                        ..Options::default()
                    };
                    LARGEST.set(0);
                    for i in 0..120 {
                        let mut feed = Feed::new(&server.url(&format!("/{thread}-{i}")), options.clone()).unwrap();
                        let cancel = feed.cancel();
                        // A live stream never ends, so stop after a while.
                        let (done, wait) = std::sync::mpsc::channel::<()>();
                        let timer = std::thread::spawn(move || {
                            let _ = wait.recv_timeout(Duration::from_millis(60));
                            cancel.cancel();
                        });
                        let start = Instant::now();
                        let _ = everything(&mut feed);
                        drop(done);
                        timer.join().unwrap();
                        assert!(start.elapsed() < Duration::from_millis(500), "hängde: {:?}", start.elapsed());
                    }
                    LARGEST.get()
                })
            })
            .collect();
        threads.into_iter().map(|t| t.join().unwrap()).max().unwrap()
    });
    println!("{} svar på {:?}, största bit minne {largest}", server.requests().len(), start.elapsed());
    // `everything` collects all it gets, hence a few megabytes at most.
    assert!(largest < 32 << 20);
}
