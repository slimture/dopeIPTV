//! The music files are read, seeked and have the right length, tags and covers.
use crate::common::{Temp, ffmpeg};
use crate::verktyg::*;
use dopeplayer::demux::Demuxer;

struct Sort {
    name: &'static str,
    args: &'static [&'static str],
    container: &'static str,
    /// How large the error against ffmpeg may be.
    most: f32,
    /// And the time after a seek, in seconds.
    exact: f64,
}

const SORTS: &[Sort] = &[
    Sort { name: "a.flac", args: &["-c:a", "flac"], container: "FLAC", most: 0.0, exact: 0.0001 },
    Sort { name: "b.flac", args: &["-c:a", "flac", "-sample_fmt", "s32", "-ar", "96000"], container: "FLAC", most: 0.0, exact: 0.0001 },
    Sort { name: "a.wav", args: &["-c:a", "pcm_s16le"], container: "WAV", most: 0.0, exact: 0.0001 },
    Sort { name: "b.wav", args: &["-c:a", "pcm_s24le"], container: "WAV", most: 0.0, exact: 0.0001 },
    Sort { name: "c.wav", args: &["-c:a", "pcm_f32le"], container: "WAV", most: 0.0, exact: 0.0001 },
    Sort { name: "d.wav", args: &["-c:a", "pcm_u8"], container: "WAV", most: 0.0, exact: 0.0001 },
    Sort { name: "e.wav", args: &["-c:a", "pcm_alaw"], container: "WAV", most: 0.0, exact: 0.0001 },
    Sort { name: "f.wav", args: &["-c:a", "pcm_mulaw"], container: "WAV", most: 0.0, exact: 0.0001 },
    Sort { name: "g.wav", args: &["-c:a", "pcm_s16le", "-rf64", "always"], container: "WAV", most: 0.0, exact: 0.0001 },
    Sort { name: "a.aiff", args: &["-c:a", "pcm_s16be"], container: "AIFF", most: 0.0, exact: 0.0001 },
    Sort { name: "b.aiff", args: &["-c:a", "pcm_s24be"], container: "AIFF", most: 0.0, exact: 0.0001 },
    Sort { name: "c.aiff", args: &["-c:a", "pcm_s8"], container: "AIFF", most: 0.0, exact: 0.0001 },
    Sort { name: "d.aiff", args: &["-c:a", "pcm_f32be"], container: "AIFF", most: 0.0, exact: 0.0001 },
    Sort { name: "e.aiff", args: &["-c:a", "pcm_s16le"], container: "AIFF", most: 0.0, exact: 0.0001 },
    Sort { name: "a.ogg", args: &["-c:a", "libvorbis"], container: "Ogg", most: 0.001, exact: 0.0001 },
    Sort { name: "b.ogg", args: &["-c:a", "flac"], container: "Ogg", most: 0.0, exact: 0.0001 },
    Sort { name: "a.opus", args: &["-c:a", "libopus"], container: "Ogg", most: 0.001, exact: 0.0001 },
    Sort { name: "a.mp3", args: &["-c:a", "libmp3lame", "-b:a", "128k"], container: "MPEG", most: 0.001, exact: 0.0001 },
    Sort { name: "b.mp3", args: &["-c:a", "libmp3lame", "-q:a", "3"], container: "MPEG", most: 0.001, exact: 0.6 },
    Sort { name: "a.aac", args: &["-c:a", "aac"], container: "ADTS", most: 0.001, exact: 0.6 },
    Sort { name: "a.ac3", args: &["-c:a", "ac3"], container: "AC-3", most: 0.05, exact: 0.0001 },
];

#[test]
fn varje_sort_later_som_i_ffmpeg() {
    let wav = music(40.0, 44_100);
    std::thread::scope(|scope| {
        for sort in SORTS {
            let wav = &wav;
            scope.spawn(move || check(sort, wav));
        }
    });
}

fn check(sort: &Sort, wav: &[u8]) {
    let name = sort.name;
    let data = file(name, wav, sort.args);
    let right = reference(&data, name);
    let heard = hear(&data);
    assert_eq!((heard.container, heard.error.as_deref()), (Some(sort.container), None), "{name}");
    let length = right.len() as f64 / heard.channels as f64 / f64::from(heard.rate);
    let (error, at) = worst(&heard.pcm, &right);
    let duration = heard.duration.unwrap_or(0.0);
    println!("{name}: {} prov, ffmpeg {}, fel {error} vid {at}, längd {duration:.4} mot {length:.4}, {} hopp, drift {:.5}", heard.pcm.len(), right.len(), heard.jumps, heard.drift);
    assert_eq!(heard.pcm.len(), right.len(), "{name}");
    assert!(error <= sort.most, "{name}: {error} vid {at}");
    assert!((duration - length).abs() < if sort.exact < 0.01 { 0.002 } else { 0.4 }, "{name}: {duration} mot {length}");
    assert!(heard.first.unwrap() < 0.0001 && heard.drift < 0.001, "{name}: {:?} {}", heard.first, heard.drift);
    for goal in [0.0, 0.5, 7.3, 21.0, 39.7, 12.0] {
        let after = seek(&data, goal);
        let from = after.first.unwrap();
        let (rate, channels) = (f64::from(after.rate), after.channels);
        // Skip past what is only needed to get going, and compare with the right place.
        let late = goal + 0.05;
        let own = &after.pcm[(((late - from) * rate).round() as usize * channels).min(after.pcm.len())..];
        let theirs = &right[(late * rate).round() as usize * channels..];
        assert!(from <= goal + sort.exact + 0.001, "{name} till {goal}: började vid {from}");
        assert!(after.read < data.len() - (data.len() as f64 * goal / 40.0) as usize + 700_000, "{name} till {goal}: läste {} av {}", after.read, data.len());
        if sort.exact < 0.01 {
            // One ninety-thousandth is slightly more than a sample at 96 kHz.
            assert!(own.len().abs_diff(theirs.len()) <= channels, "{name} till {goal}: {} mot {}", own.len(), theirs.len());
            let (error, at) = worst(own, &right[right.len() - own.len()..]);
            assert!(error <= if name == "a.opus" { 0.03 } else { sort.most.max(1e-6) }, "{name} till {goal}: {error} vid {at}");
        } else {
            assert!((own.len() as f64 - theirs.len() as f64).abs() / channels as f64 / rate < sort.exact, "{name} till {goal}: {} mot {}", own.len(), theirs.len());
        }
    }
}

#[test]
fn okand_langd_i_ett_ror() {
    // Written to a pipe: WAV and FLAC then do not know how long they are.
    let wav = music(6.0, 44_100);
    let right: Vec<f32> = ffmpeg(&["-i", "pipe:0", "-f", "f32le"], &wav).chunks_exact(4).map(|b| f32::from_le_bytes(b.try_into().unwrap())).collect();
    for kind in ["wav", "flac"] {
        let data = ffmpeg(&["-i", "pipe:0", "-f", kind], &wav);
        for whole in [true, false] {
            let heard = Reading::new(&data, whole, 4096).finish();
            assert_eq!((heard.pcm.len(), worst(&heard.pcm, &right).0), (right.len(), 0.0), "{kind}");
        }
    }
}

/// Eight times eight pixels, as JPEG.
fn cover() -> Temp {
    Temp::with("omslag.jpg", &ffmpeg(&["-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", "-f", "mjpeg"], &[]))
}

#[test]
fn taggar_langd_och_omslag() {
    let (wav, cover) = (music(3.0, 44_100), cover());
    let picture = ["-i", &cover.0, "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic"];
    let text = ["-metadata", "title=Åska & regn", "-metadata", "artist=Prov", "-metadata", "album=Skivan", "-metadata", "track=3/12", "-metadata", "genre=Rock", "-metadata", "date=2024"];
    let gain = ["-metadata", "REPLAYGAIN_TRACK_GAIN=-6.5 dB", "-metadata", "REPLAYGAIN_ALBUM_PEAK=0.75"];
    // Name, options, whether there is a cover and whether the level can be written.
    let sorts: [(&str, &[&str], bool, bool); 9] = [
        ("t.flac", &["-c:a", "flac"], true, true),
        ("t.mp3", &["-c:a", "libmp3lame"], true, true),
        ("t3.mp3", &["-c:a", "libmp3lame", "-id3v2_version", "3"], true, true),
        ("t.aiff", &["-c:a", "pcm_s16be", "-write_id3v2", "1"], true, true),
        ("t.wav", &["-c:a", "pcm_s16le"], false, false),
        ("t.ogg", &["-c:a", "libvorbis"], false, true),
        ("t.opus", &["-c:a", "libopus"], false, true),
        ("t.m4a", &["-c:a", "aac"], true, false),
        ("t.mka", &["-c:a", "flac"], false, true),
    ];
    for (name, codec, pictured, gained) in sorts {
        let args = [if pictured { &picture[..] } else { &[] }, &text, &gain, codec].concat();
        let heard = hear(&file(name, &wav, &args));
        let tags = heard.tags.unwrap_or_else(|| panic!("{name}: inga taggar"));
        println!("{name}: {:?} {:?} omslag {:?}", tags.get("title"), tags.gains, tags.cover.as_ref().map(|c| c.data.len()));
        let got = ["title", "artist", "album", "genre"].map(|n| tags.get(n));
        assert_eq!(got, [Some("Åska & regn"), Some("Prov"), Some("Skivan"), Some("Rock")], "{name}");
        assert!(tags.get("track").is_some_and(|t| t.starts_with('3')) && tags.get("date") == Some("2024"), "{name}: {:?} {:?}", tags.get("track"), tags.get("date"));
        if pictured {
            assert_eq!(tags.cover.as_ref().map(|c| (&*c.mime, &c.data[..])), Some(("image/jpeg", &cover.read()[..])), "{name}");
        }
        if gained {
            assert_eq!((tags.gains.track, tags.gains.album_peak), (Some(-6.5), Some(0.75)), "{name}");
        }
        assert!((heard.duration.unwrap() - 3.0).abs() < 0.05, "{name}: {:?}", heard.duration);
    }
}

#[test]
fn marken_sist_i_filen_och_omslag_fore_flac() {
    let wav = music(3.0, 44_100);
    let mp3 = file("sist.mp3", &wav, &["-c:a", "libmp3lame", "-b:a", "128k", "-id3v2_version", "0"]);
    let old = [&b"TAGGammal"[..], &[0; 24], &[0; 94], &[17]].concat();
    let mp3 = [mp3, old].concat();
    let right = hear(&mp3);
    assert_eq!(right.tags.as_ref().and_then(|t| t.get("title")), Some("Gammal"));
    // mp3gain writes its own before ID3v1.
    let item = |key: &str, value: &str| [&(value.len() as u32).to_le_bytes()[..], &[0; 4], key.as_bytes(), &[0], value.as_bytes()].concat();
    let items = [item("replaygain_track_gain", "-3.25 dB"), item("Title", "Ny")].concat();
    let foot = [&b"APETAGEX\xd0\x07\0\0"[..], &(items.len() as u32 + 32).to_le_bytes(), &2u32.to_le_bytes(), &[0; 12]].concat();
    let (sound, old) = mp3.split_at(mp3.len() - 128);
    let heard = hear(&[sound, &items, &foot, old].concat());
    let tags = heard.tags.unwrap();
    assert_eq!((tags.get("title"), tags.get("genre"), tags.gains.track), (Some("Ny"), Some("Rock"), Some(-3.25)));
    assert!(heard.pcm == right.pcm && heard.duration == right.duration, "{} {:?} mot {} {:?}", heard.pcm.len(), heard.duration, right.pcm.len(), right.duration);
    // A tag of one megabyte before fLaC.
    let flac = file("fore.flac", &wav, &["-c:a", "flac"]);
    let size = 1 << 20;
    let tag = [&b"ID3\x04\0\0"[..], &[0, (size >> 14) as u8, 0, 0], &vec![0; size]].concat();
    let heard = hear(&[&tag[..], &flac].concat());
    assert_eq!((heard.container, heard.pcm.len()), (Some("FLAC"), right.pcm.len()));
}

/// Streams of different kinds in a row, like a radio station that changes song.
fn chain() -> (Vec<u8>, usize) {
    let part = |name: &str, args: &[&str], seconds: f64| file(name, &music(seconds, 48_000), &[args, &["-metadata", &format!("title={name}")]].concat());
    let parts = [part("1.opus", &["-c:a", "libopus"], 2.0), part("2.ogg", &["-c:a", "libvorbis"], 3.0), part("3.ogg", &["-c:a", "flac"], 1.0), part("4.opus", &["-c:a", "libopus"], 2.5)];
    (parts.concat(), (8.5 * 48_000.0) as usize * 2)
}

#[test]
fn kedjade_strommar_blir_en_lang() {
    let (radio, samples) = chain();
    for whole in [false, true] {
        let mut reading = Reading::new(&radio, whole, 1000);
        let mut titles: Vec<String> = Vec::new();
        while reading.read() {
            let title = reading.demuxer.tags().and_then(|t| t.get("title")).map(String::from);
            titles.extend(title.filter(|t| titles.last() != Some(t)));
        }
        assert_eq!(titles, ["1.opus", "2.ogg", "3.ogg", "4.opus"]);
        let heard = reading.finish();
        println!("{} prov av {samples}, drift {}", heard.pcm.len(), heard.drift);
        assert!(!heard.can_seek && heard.duration.is_none() && heard.drift < 0.001);
        assert_eq!(heard.pcm.len(), samples);
    }
}

#[test]
fn skadade_filer_kraschar_inte_och_fastnar_inte() {
    let wav = music(4.0, 44_100);
    let mut files: Vec<(String, Vec<u8>)> = SORTS.iter().map(|s| (s.name.into(), file(&format!("skadad-{}", s.name), &wav, s.args))).collect();
    files.push(("kedjan".into(), chain().0));
    let begun = std::time::Instant::now();
    std::thread::scope(|scope| {
        for (name, data) in &files {
            scope.spawn(move || {
                let mut seed = 7u64;
                let mut next = move |below: usize| {
                    seed = seed.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
                    (seed >> 33) as usize % below.max(1)
                };
                for round in 0..150 {
                    let mut bad = data.clone();
                    // Many damages in the headers, some in the rest, and sometimes a piece gone.
                    let near = if round % 2 == 0 { 600 } else { bad.len() };
                    (0..next(12) + 1).for_each(|_| { let at = next(near.min(bad.len())); bad[at] = next(256) as u8; });
                    if round % 3 == 0 {
                        let from = next(bad.len());
                        bad.drain(from..(from + next(20_000)).min(data.len()));
                    }
                    let whole = round % 4 != 0;
                    let mut reading = Reading::new(&bad, whole, next(9000) + 1);
                    let mut reads = 0;
                    while reading.read() {
                        reads += 1;
                        assert!(reads < 2_000_000, "{name} {round}: tar aldrig slut");
                        if whole && next(40) == 0 && reads < 2000 && reading.demuxer.can_seek() {
                            reading.demuxer.seek(next(400_000) as u64, Some(bad.len() as u64));
                        }
                    }
                }
            });
        }
    });
    println!("{} skadade filer på {:?}", files.len() * 150, begun.elapsed());
}
