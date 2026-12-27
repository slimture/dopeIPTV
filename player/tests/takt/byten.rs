//! Inspelningen när ljudet eller bilden byter form mitt i: allt ska höras och synas, i takt.
use super::hls::{Files, pieces};
use super::mp4::whole;
use super::nat::{net, server::{Server, respond}};
use super::{check, common::{Temp, ffmpeg}, film, watch};
use dopeplayer::demux::keys::Keys;
use dopeplayer::player::Source;
use dopeplayer::record::{self, Format, Goal, Options, Phase, Sound, Status};
use std::collections::HashMap;

const AAC: &[&str] = &["-c:a", "aac", "-b:a", "128k", "-ac", "2"];
const AC3: &[&str] = &["-c:a", "ac3", "-b:a", "192k", "-ac", "2"];
const SWE: &[&str] = &["-metadata:s:a:0", "language=swe"];
const ENG: &[&str] = &["-metadata:s:a:0", "language=eng"];
const H264: &[&str] = &["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"];
const HEVC: &[&str] = &["-c:v", "libx265", "-preset", "veryfast", "-x265-params", "log-level=none:pools=2:frame-threads=1:open-gop=0", "-c:a", "aac"];

/// Fyra sekunder i taget, som en enda sändning: klockan och räknarna går vidare, men
/// tabellen säger något nytt.
fn sent(parts: &[&[&[&str]]]) -> Vec<u8> {
    let mut out = Vec::new();
    for (n, args) in parts.iter().enumerate() {
        let offset = (100 + 4 * n).to_string();
        out.extend(film(4, &[&args.concat()[..], &["-output_ts_offset", &offset]].concat()));
    }
    count(&mut out);
    out
}

/// Låter räknarna gå vidare, som om det var en enda sändning.
pub fn count(data: &mut [u8]) {
    let mut counters = HashMap::new();
    for p in data.chunks_mut(188) {
        let pid = u16::from(p[1] & 31) << 8 | u16::from(p[2]);
        let counter: &mut u8 = counters.entry(pid).or_insert(15);
        *counter = (*counter + (p[3] >> 4 & 1)) & 15;
        p[3] = p[3] & 0xf0 | *counter;
    }
}

fn save(name: &str, input: Source, goal: Goal, options: Options) -> Status {
    let recording = record::start_as(vec![input], goal, Keys::default(), options).unwrap();
    while !recording.is_over() {
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
    let status = recording.finish();
    println!("{name}: {status:?}");
    assert_eq!((status.phase, &status.error), (Phase::Done, &None), "{name}");
    status
}

fn saved(name: &str, data: &[u8], end: &str, options: Options) -> (Vec<u8>, Status) {
    let file = Temp::unique(&format!(".{end}"));
    let status = save(name, whole(data), Goal::File(file.0.clone()), options);
    (file.read(), status)
}

/// Samma sak till den som tar emot löpande, som en Chromecast.
fn flowing(name: &str, data: &[u8], options: Options) -> (Vec<u8>, Status) {
    let out = std::sync::Arc::new(std::sync::Mutex::new(Vec::new()));
    let to = out.clone();
    let taker = Box::new(move |_: Option<&str>, data: Option<&[u8]>| {
        to.lock().unwrap().extend(data.unwrap_or_default());
        true
    });
    let status = save(name, whole(data), Goal::Flow(taker), Options { format: Some(Format::Mp4), ..options });
    let data = out.lock().unwrap().clone();
    (data, status)
}

/// Ett pip och en blinkning i sekunden, från början till slut och i takt.
fn plays(name: &str, data: &[u8], seconds: usize) {
    let seen = watch(whole(data), 1.0, |_, _| {});
    println!("{name}: {} blinkningar, {} pip, {:.1} s", seen.flashes.len(), seen.beeps.len(), seen.length.as_secs_f64());
    // Pipet på skarven mellan två delar är kodat i två filer, och börjar 30 ms för tidigt i dem.
    check(name, &seen, seconds, 35.0);
    assert_eq!((seen.beeps.len(), seen.stats.dropped, seen.stats.stalls), (seconds, 0, 0), "{name}");
    assert!((seen.length.as_secs_f64() - seconds as f64).abs() < 0.6, "{name}: {:?}", seen.length);
}

/// Pipen i det första ljudspåret, så som ffmpeg hör dem.
fn beeps(name: &str, data: &[u8]) -> usize {
    let file = Temp::with(&format!("byten-{}", name.replace([' ', ':', '.'], "-")), data);
    let pcm = ffmpeg(&["-i", &file.0, "-map", "0:a:0", "-af", "aresample=async=1", "-ac", "1", "-ar", "48000", "-f", "f32le"], &[]);
    let (mut quiet, mut count) = (48_000, 0);
    for sample in pcm.chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())) {
        if sample.abs() > 0.1 {
            count += usize::from(quiet > 12_000);
            quiet = 0;
        } else {
            quiet += 1;
        }
    }
    println!("{name}: ffmpeg hör {count} pip");
    count
}

/// Varje sort för sig: som den sändes, sparad i TS, i MP4 och löpande till en mottagare.
/// `first` är hur många pip som ryms i spåret i MKV, när det som följer varken kan ligga där
/// eller göras om till något som kan det. Då ska det synas.
fn sound(name: &str, data: &[u8], seconds: usize, first: Option<usize>) {
    let run = |kind: &str| {
        let name = &format!("{name} {kind}");
        match kind {
            "sänd" => plays(name, data, seconds),
            "löpande" => {
                let (made, status) = flowing(name, data, Options { sound: Some(Sound::Aac), ..Options::default() });
                assert!(status.omitted.is_empty(), "{status:?}");
                assert_eq!(beeps(name, &made), seconds, "{name}");
                plays(name, &made, seconds);
            }
            "mkv" if let Some(first) = first => {
                let (made, status) = saved(name, data, kind, Options::default());
                assert_eq!((beeps(name, &made), status.omitted.len()), (first, 1), "{status:?}");
            }
            end => {
                let (made, status) = saved(name, data, end, Options::default());
                assert!(status.omitted.is_empty() && (status.seconds - seconds as f64).abs() < 0.2, "{status:?}");
                if first.is_some() && end == "mp4" {
                    // Två format i ett spår klarar vår spelare, men inte alla.
                    assert_eq!(status.notes.len(), 2, "{status:?}");
                } else if end != "ts" {
                    assert_eq!(beeps(name, &made), seconds, "{name}");
                }
                plays(name, &made, seconds);
            }
        }
    };
    let failed: Vec<&str> = std::thread::scope(|scope| {
        let all = ["sänd", "ts", "mp4", "mkv", "löpande"].map(|kind| (kind, scope.spawn(|| run(kind))));
        all.into_iter().filter_map(|(kind, thread)| thread.join().err().map(|_| kind)).collect()
    });
    assert!(failed.is_empty(), "{name}: {failed:?}");
}

/// Inspelningar från före rättelsen, och sändningar som gör så: ljudet byter nummer.
#[test]
fn ljudet_byter_nummer() {
    // Stort nog för att slutet ska läsas i förväg.
    let more: &[&str] = &["-muxrate", "2M"];
    let two: &[&str] = &["-streamid", "0:256", "-streamid", "1:258"];
    let all = [
        ("språk", sent(&[&[AAC, SWE], &[AAC, ENG, two], &[AAC, SWE]])),
        ("kodek", sent(&[&[AAC, SWE], &[&["-c:a", "mp2"], SWE, two]])),
        ("stor", sent(&[&[AAC, SWE, more], &[AAC, ENG, two, more], &[AAC, SWE, more]])),
    ];
    std::thread::scope(|scope| {
        for (name, data) in &all {
            scope.spawn(move || plays(&format!("nummer {name}"), data, if *name == "kodek" { 8 } else { 12 }));
        }
    });
}

#[test]
fn ljudet_byter_sprak() {
    sound("språk", &sent(&[&[AAC, SWE], &[AAC, ENG], &[AAC, SWE]]), 12, None);
}

#[test]
fn ljudet_byter_kodek() {
    sound("kodek", &sent(&[&[AAC, SWE], &[AC3, SWE], &[AAC, SWE]]), 12, None);
}

#[test]
fn ljudet_byter_kodek_utan_aac_forst() {
    sound("mp2 först", &sent(&[&[SWE], &[AC3, SWE], &[SWE]]), 12, Some(8));
}

#[test]
fn ljudet_byter_kanaler() {
    sound("kanaler", &sent(&[&[AAC], &[AAC, &["-ac", "6"]], &[AAC]]), 12, None);
}

/// 5.1 kan vi inte göra i AAC, så efter det går stereo inte att lägga i ett spår med en enda
/// beskrivning. Då ska det synas.
#[test]
fn ljudet_byter_fran_5_1() {
    let data = sent(&[&[AAC, &["-ac", "6"]], &[AAC]]);
    let (made, status) = saved("från 5.1 mp4", &data, "mp4", Options::default());
    assert!(status.omitted.is_empty());
    plays("från 5.1 mp4", &made, 8);
    let all = [saved("från 5.1 mkv", &data, "mkv", Options::default()).1, flowing("från 5.1 löpande", &data, Options::default()).1];
    for status in all {
        assert!(status.omitted.len() == 1 && status.omitted[0].starts_with("ljudet i AAC bytte takt eller antal kanaler"), "{status:?}");
    }
}

#[test]
fn bilden_byter_kodek() {
    let data = sent(&[&[H264], &[HEVC], &[H264]]);
    std::thread::scope(|scope| {
        for end in ["sänd", "ts", "mp4"] {
            let data = &data;
            scope.spawn(move || {
                let name = &format!("bild {end}");
                let made = if end == "sänd" { data.clone() } else { saved(name, data, end, Options::default()).0 };
                plays(name, &made, 12);
            });
        }
    });
    // Där det inte går syns det.
    let (_, status) = saved("bild mkv", &data, "mkv", Options::default());
    assert_eq!(status.omitted, ["bilden bytte till Hevc, som ligger i ett eget spår i MKV"]);
    let (_, status) = flowing("bild löpande", &data, Options::default());
    assert!(status.omitted.iter().any(|o| o.starts_with("Hevc kom efter")), "{status:?}");
}

/// En lista som går från bitar i TS till bitar i fMP4.
fn turning(mark: &str) -> Server {
    // Bitarna i TS börjar vid 2,88 sekunder. Utan besked fortsätter de i fMP4 där de slutar,
    // och med det börjar klockan om.
    let offset = if mark.is_empty() { "7.48" } else { "0" };
    let (one, two) = (film(6, H264_KEYS), film(6, &[H264_KEYS, &["-output_ts_offset", offset]].concat()));
    let mut files = Files::new();
    let count = pieces(&one, "a", &mut files);
    let folder = Temp::unique("-fmp4");
    std::fs::create_dir_all(&folder.0).unwrap();
    let list = format!("{}/b.m3u8", folder.0);
    ffmpeg(&["-i", "pipe:0", "-c", "copy", "-bsf:a", "aac_adtstoasc", "-copyts", "-f", "hls", "-hls_time", "1", "-hls_playlist_type", "vod", "-hls_segment_type", "fmp4", "-y", &list, "-f", "null"], &two);
    let mut text = "#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n".to_owned();
    let first: String = (0..count).map(|n| format!("#EXTINF:1,\na{n}.ts\n")).collect();
    text += &first;
    text += mark;
    let own = std::fs::read_to_string(&list).unwrap();
    own.lines().filter(|l| ["#EXT-X-MAP", "#EXTINF"].iter().any(|s| l.starts_with(s)) || !l.starts_with('#')).for_each(|l| text += &format!("{l}\n"));
    // Med besked kan det också gå tillbaka.
    text += &if mark.is_empty() { String::new() } else { format!("{mark}{first}") };
    text += "#EXT-X-ENDLIST\n";
    for file in std::fs::read_dir(&folder.0).unwrap().flatten() {
        files.insert(format!("/{}", file.file_name().to_string_lossy()), std::fs::read(file.path()).unwrap());
    }
    std::fs::remove_dir_all(&folder.0).unwrap();
    files.insert("/lista".into(), text.into_bytes());
    Server::single(move |r, s| match files.get(&r.path) {
        Some(data) => respond(s, "200 OK", "", data),
        None => respond(s, "404 Not Found", "", b""),
    })
}

const H264_KEYS: &[&str] = &["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-force_key_frames", "expr:gte(t,n_forced)"];

fn turned(name: &str, mark: &str, seconds: usize) {
    std::thread::scope(|scope| {
        for end in ["ts", "mp4"] {
            scope.spawn(move || {
                let name = &format!("{name} {end}");
                let (server, file) = (turning(mark), Temp::unique(&format!(".{end}")));
                let status = save(name, net(&server.url("/lista")), Goal::File(file.0.clone()), Options::default());
                assert!((status.seconds - seconds as f64).abs() < 0.3 && status.omitted.is_empty(), "{name}: {status:?}");
                plays(name, &file.read(), seconds);
            });
        }
        scope.spawn(move || {
            let server = turning(mark);
            let seen = watch(net(&server.url("/lista")), 1.0, |_, _| {});
            check(&format!("{name} spelad"), &seen, seconds, 35.0);
            assert_eq!((seen.beeps.len(), seen.stats.stalls), (seconds, 0), "{name} spelad");
        });
    });
}

#[test]
fn hls_fran_ts_till_fmp4_med_avbrott() {
    turned("med avbrott", "#EXT-X-DISCONTINUITY\n", 18);
}

#[test]
fn hls_fran_ts_till_fmp4_utan_avbrott() {
    turned("utan avbrott", "", 12);
}
