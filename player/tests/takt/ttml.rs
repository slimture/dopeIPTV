//! Subtitles in TTML all the way through the player: as a file of its own in DASH, in segments, in
//! `stpp` in DASH and HLS and in an MP4 from ffmpeg. The text must come and go when it should, also
//! when it is split.
use super::common::{Temp, ffmpeg};
use super::cenc::{BITS, pieces};
use super::hls::shown;
use super::mp4::whole;
use super::nat::{alone, net, server::{Server, file, respond}};
use super::{film, watch};
use dopeplayer::demux::Codec;
use dopeplayer::player::Source;
use dopeplayer::player::tracks::{Kind, Pick};
use dopeplayer::record::{self, Format, Goal};
use std::sync::LazyLock;

const LONG: usize = 8;
/// The long one goes across the boundary between the segments.
const WORDS: [(f64, f64, &str); 4] = [(1.0, 1.6, "ett"), (2.2, 2.8, "två\nrader"), (3.5, 5.5, "lång"), (6.0, 6.6, "sist")];

static PICTURE: LazyLock<Vec<u8>> = LazyLock::new(|| {
    film(LONG as u32, &["-c:v", "libx264", "-preset", "veryfast", "-g", "25", "-sc_threshold", "0", "-bf", "0", "-c:a", "aac", "-movflags", BITS.split_once(' ').unwrap().1, "-f", "mp4"])
});

/// A whole file with what is visible between two times.
fn doc(from: f64, to: f64) -> String {
    let rows: String = WORDS.iter().filter(|w| w.0 < to && w.1 > from).map(|(a, b, t)| format!("<p region=\"r\" begin=\"{a}s\" end=\"{b}s\">{}</p>\n", t.replace('\n', "<br/>"))).collect();
    format!("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<tt:tt xmlns:tt=\"http://www.w3.org/ns/ttml\" xmlns=\"http://www.w3.org/ns/ttml\" xmlns:tts=\"http://www.w3.org/ns/ttml#styling\"><head><layout>\
        <region xml:id=\"r\" tts:origin=\"10% 80%\" tts:extent=\"80% 15%\" tts:displayAlign=\"after\"/></layout></head><body><div>{rows}</div></body></tt:tt>")
}

fn bx(kind: &[u8; 4], data: &[&[u8]]) -> Vec<u8> {
    let data = data.concat();
    [&(data.len() as u32 + 8).to_be_bytes()[..], kind, &data].concat()
}

fn full(kind: &[u8; 4], flags: u32, words: &[u32]) -> Vec<u8> {
    bx(kind, &[&flags.to_be_bytes(), &words.iter().flat_map(|w| w.to_be_bytes()).collect::<Vec<_>>()])
}

/// The header of a track with `stpp`, in thousandths.
fn head() -> Vec<u8> {
    let unit = [0x1_0000, 0, 0, 0, 0x1_0000, 0, 0, 0, 0x4000_0000];
    let stsd = bx(b"stsd", &[&[0; 7], &[1], &bx(b"stpp", &[&[0; 7], &[1], b"http://www.w3.org/ns/ttml\0\0\0"])]);
    let tables = [stsd, full(b"stts", 0, &[0]), full(b"stsc", 0, &[0]), full(b"stsz", 0, &[0, 0]), full(b"stco", 0, &[0])].concat();
    let link = bx(b"dinf", &[&bx(b"dref", &[&[0; 7], &[1], &full(b"url ", 1, &[])])]);
    let mdia = bx(b"mdia", &[&full(b"mdhd", 0, &[0, 0, 1000, 0, 0x55c4_0000]), &bx(b"hdlr", &[&[0; 8], b"subt", &[0; 13]]), &bx(b"minf", &[&link, &bx(b"stbl", &[&tables])])]);
    let trak = bx(b"trak", &[&full(b"tkhd", 3, &[&[0, 0, 1, 0, 0, 0, 0, 0, 0][..], &unit, &[0, 0]].concat()), &mdia]);
    let mvhd = full(b"mvhd", 0, &[&[0, 0, 1000, 0, 0x1_0000, 0x100_0000, 0, 0][..], &unit, &[0, 0, 0, 0, 0, 0, 2]].concat());
    [bx(b"ftyp", &[b"iso6\0\0\0\0iso6dash"]), bx(b"moov", &[&mvhd, &trak, &bx(b"mvex", &[&full(b"trex", 0, &[1, 1, 0, 0, 0])])])].concat()
}

/// A segment of one second, with a whole file as the only sample.
fn bit(n: usize) -> Vec<u8> {
    let text = doc(n as f64, n as f64 + 1.0);
    let moof = |offset: u32| {
        let run = full(b"trun", 0x301, &[1, offset, 1000, text.len() as u32]);
        bx(b"moof", &[&full(b"mfhd", 0, &[n as u32 + 1]), &bx(b"traf", &[&full(b"tfhd", 0x2_0000, &[1]), &full(b"tfdt", 0, &[1000 * n as u32]), &run])])
    };
    let size = moof(0).len() as u32 + 8;
    [moof(size), bx(b"mdat", &[text.as_bytes()])].concat()
}

fn serve() -> Server {
    let (head_size, parts) = pieces(&PICTURE);
    Server::single(move |r, s| {
        let dash = |mime: &str, more: &str| {
            let segments: String = parts.iter().map(|(at, size)| format!("<SegmentURL mediaRange=\"{at}-{}\"/>", at + size - 1)).collect();
            format!("<MPD xmlns=\"urn:mpeg:dash:schema:mpd:2011\" type=\"static\" mediaPresentationDuration=\"PT{LONG}S\"><Period><AdaptationSet mimeType=\"video/mp4\"><Representation id=\"v\" bandwidth=\"1000\"><BaseURL>/f</BaseURL>\
                <SegmentList duration=\"1\"><Initialization range=\"0-{}\"/>{segments}</SegmentList></Representation></AdaptationSet><AdaptationSet {mime} lang=\"sv\"><Representation id=\"t\" bandwidth=\"1\">{more}</Representation></AdaptationSet></Period></MPD>", head_size - 1)
        };
        let number = |from: &str| r.path.strip_prefix(from).and_then(|n| n.parse::<usize>().ok());
        let text = match &r.path[..] {
            "/f" => return file(r, s, &PICTURE),
            "/hel" => dash("mimeType=\"application/ttml+xml\"", "<BaseURL>/hel.ttml</BaseURL>"),
            "/bitar" => dash("mimeType=\"application/ttml+xml\"", "<SegmentTemplate duration=\"1\" startNumber=\"0\" media=\"/x$Number$\"/>"),
            "/stpp" => dash("mimeType=\"application/mp4\" codecs=\"stpp.ttml.im1t\"", "<SegmentTemplate duration=\"1\" startNumber=\"0\" media=\"/s$Number$\" initialization=\"/si\"/>"),
            "/hls" => "#EXTM3U\n#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID=\"t\",NAME=\"Svenska\",LANGUAGE=\"sv\",URI=\"/t.m3u8\"\n#EXT-X-STREAM-INF:BANDWIDTH=1000,CODECS=\"avc1.42c00d,mp4a.40.2,stpp.ttml.im1t\",SUBTITLES=\"t\"\n/v.m3u8\n".into(),
            "/v.m3u8" => {
                let parts: String = parts.iter().map(|(at, size)| format!("#EXTINF:1,\n#EXT-X-BYTERANGE:{size}@{at}\n/f\n")).collect();
                format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MAP:URI=\"/f\",BYTERANGE=\"{head_size}@0\"\n{parts}#EXT-X-ENDLIST\n")
            }
            "/t.m3u8" => format!("#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-MAP:URI=\"/si\"\n{}#EXT-X-ENDLIST\n", (0..LONG).map(|n| format!("#EXTINF:1,\n/s{n}\n")).collect::<String>()),
            // With a byte order mark first, as some programs write.
            "/hel.ttml" => format!("\u{feff}{}", doc(0.0, 99.0)),
            "/si" => return respond(s, "200 OK", "", &head()),
            _ => match (number("/x"), number("/s")) {
                (Some(n), _) => doc(n as f64, n as f64 + 1.0),
                (_, Some(n)) => return respond(s, "200 OK", "", &bit(n)),
                _ => return respond(s, "404 Not Found", "", b""),
            },
        };
        respond(s, "200 OK", "", text.as_bytes())
    })
}

/// What was visible, from and to. The track is selected as soon as the picture shows.
fn follow(name: &str, input: Source) -> Vec<(f64, f64, String)> {
    let (mut out, mut last): (Vec<(f64, f64, String)>, _) = (Vec::new(), String::new());
    let mut listed = None;
    let seen = watch(input, 1.0, |player, _| {
        if let Some(text) = player.choices().into_iter().find(|c| c.kind == Kind::Text) {
            if !text.selected && player.position().is_some() {
                player.choose_text(Pick::This(text.id));
            }
            listed = Some((text.codec, text.language));
        }
        let Some(at) = player.position() else { return };
        let now = shown(player);
        if now != last {
            if let Some(old) = out.last_mut().filter(|_| !last.is_empty()) {
                old.1 = at;
            }
            if !now.is_empty() {
                out.push((at, f64::MAX, now.clone()));
            }
            last = now;
        }
    });
    println!("{name}: {listed:?} {out:.2?} {:?}", seen.stats);
    assert_eq!((seen.error, seen.stats.damaged, seen.stats.shown + seen.stats.dropped), (None, 0, 200), "{name}");
    assert_eq!(listed.unwrap().0, Codec::Ttml, "{name}");
    out
}

fn right(name: &str, got: &[(f64, f64, String)]) {
    assert_eq!(got.len(), WORDS.len(), "{name}: {got:?}");
    for (g, w) in got.iter().zip(WORDS) {
        assert!(g.2 == w.2 && (g.0 - w.0).abs() < 0.06 && (g.1 - w.1).abs() < 0.06, "{name}: {g:?} i stället för {w:?}");
    }
}

/// The film with all texts in one single sample.
fn joined() -> Vec<u8> {
    // ffmpeg writes styles of its own, and the box on the words instead of on the paragraph.
    let clock = |t: f64| format!("00:00:{t:06.3}").replace('.', ",");
    let srt: String = WORDS.iter().enumerate().map(|(n, w)| format!("{}\n{} --> {}\n{}\n\n", n + 1, clock(w.0), clock(w.1), w.2)).collect();
    let (picture, words, joined) = (Temp::unique(".mp4"), Temp::unique(".srt"), Temp::unique(".ihop.mp4"));
    std::fs::write(&picture.0, &*PICTURE).unwrap();
    std::fs::write(&words.0, srt).unwrap();
    ffmpeg(&["-i", &picture.0, "-i", &words.0, "-map", "0", "-map", "1", "-c", "copy", "-c:s", "ttml", "-y", &joined.0, "-map", "0", "-t", "0.1", "-f", "null"], &[]);
    joined.read()
}

#[test]
fn ttml_i_dash_hls_och_mp4() {
    let _ = &*PICTURE;
    let joined = joined();
    std::thread::scope(|scope| {
        scope.spawn(|| right("mp4 från ffmpeg", &follow("mp4 från ffmpeg", whole(&joined))));
        for path in ["/hel", "/bitar", "/stpp", "/hls"] {
            scope.spawn(move || {
                let server = serve();
                right(path, &follow(path, net(&server.url(path))));
                alone(&server);
            });
        }
    });
}

/// Into a text file the right times remain.
#[test]
fn ttml_blir_webvtt() {
    let out = Temp::unique(".vtt");
    let options = record::Options { format: Some(Format::Vtt), ..record::Options::default() };
    let recording = record::start_as(vec![whole(&joined())], Goal::File(out.0.clone()), Default::default(), options).unwrap();
    while !recording.is_over() {
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
    let (status, text) = (recording.finish(), String::from_utf8(out.read()).unwrap());
    println!("{status:?}\n{text}");
    assert_eq!(status.error, None);
    let rows: Vec<_> = dopeplayer::text::vtt::file(&text).into_iter().map(|c| {
        let dopeplayer::text::Content::Text(t) = c.content else { panic!() };
        (c.start as f64 / 9e4, c.end.unwrap() as f64 / 9e4, t.plain())
    }).collect();
    right("webvtt", &rows);
}
