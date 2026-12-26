//! De officiella provströmmarna (JCTVC-HEVC_V1 med flera) ligger inte i
//! repot. Peka ut mappen med HEVC_KONFORMANS för att köra dem.
use crate::tools::{Output, bytes, decode, packet, parse};
use dopeplayer::video::hevc::Event;
use dopeplayer::video::hevc::hash::Md5;
use std::sync::Mutex;
use std::sync::atomic::{AtomicUsize, Ordering};

/// Alla strömmar i mappen: namn och innehåll.
pub fn streams() -> Vec<(String, Vec<u8>)> {
    let Ok(root) = std::env::var("HEVC_KONFORMANS") else { return Vec::new() };
    let only = std::env::var("HEVC_STROM").ok();
    let mut found = Vec::new();
    let mut folders: Vec<_> = std::fs::read_dir(&root).expect("mappen finns inte").flatten().map(|e| e.path()).collect();
    folders.sort();
    for folder in folders.iter().filter(|f| f.is_dir()) {
        let name = folder.file_name().unwrap().to_string_lossy().into_owned();
        if only.as_ref().is_some_and(|only| !name.contains(only.as_str())) {
            continue;
        }
        let mut files: Vec<_> = std::fs::read_dir(folder).unwrap().flatten().map(|e| e.path()).collect();
        files.sort();
        let stream = files.iter().find(|f| matches!(f.extension().and_then(|e| e.to_str()), Some("bit" | "bin")));
        if let Some(stream) = stream {
            found.push((name, std::fs::read(stream).unwrap()));
        }
    }
    found
}

#[test]
fn tolkar_provstrommarna() {
    for (name, data) in streams() {
        let Output { events, frontend } = parse(&[packet(&data)]);
        let pictures = events.iter().filter(|e| matches!(e, Event::Decode(_))).count();
        let shown = events.iter().filter(|e| matches!(e, Event::Show(_))).count();
        println!(
            "{name}: {pictures} bilder, {shown} visade, {} överhoppade, {} tappade, {} som inte stöds",
            frontend.skipped, frontend.dropped, frontend.unsupported
        );
    }
}

fn hex(sum: [u8; 16]) -> String {
    sum.iter().map(|byte| format!("{byte:02x}")).collect()
}

/// Strömmar där FFmpegs program inte går att jämföra med: i den första
/// byter bilden storlek, och då skalar det om bilderna. De andra har både
/// vågor och rutor (WPP och tiles), och där stämmer FFmpegs bilder varken
/// med strömmens egna summor eller med filmens.
const NOT_FFMPEG: [&str; 2] = ["VPSSPSPPS_A", "WPP_AND_TILE_"];

/// Avkodar varje provström och jämför med tre facit: FFmpegs summa för
/// varje bild (HEVC_FACIT pekar ut mappen med framemd5-filer), summan för
/// hela filmen som följer med strömmen, och summorna i strömmen själv.
#[test]
fn avkodar_provstrommarna() {
    let streams = streams();
    if streams.is_empty() {
        return;
    }
    let root = std::env::var("HEVC_KONFORMANS").unwrap();
    let facit = std::env::var("HEVC_FACIT").ok();
    let next = AtomicUsize::new(0);
    let lines = Mutex::new(Vec::new());
    let threads = std::env::var("HEVC_TRADAR").ok().and_then(|t| t.parse().ok()).unwrap_or(6);
    std::thread::scope(|scope| {
        for _ in 0..threads {
            scope.spawn(|| {
                loop {
                    let index = next.fetch_add(1, Ordering::Relaxed);
                    let Some((name, data)) = streams.get(index) else { break };
                    let started = std::time::Instant::now();
                    let result = std::panic::catch_unwind(|| {
                        let (frames, decoder) = decode(&[packet(data)]);
                        let mut whole = Md5::new();
                        let mut sums = Vec::new();
                        for frame in &frames {
                            let bytes = bytes(frame);
                            whole.update(&bytes);
                            let mut one = Md5::new();
                            one.update(&bytes);
                            sums.push(hex(one.finish()));
                        }
                        let damaged = frames.iter().filter(|frame| frame.damaged).count();
                        (sums, hex(whole.finish()), damaged, decoder.hash_matches, decoder.hash_mismatches, decoder.unsupported)
                    });
                    let line = match result {
                        Err(_) => format!("FEL {name}: panik"),
                        Ok((sums, whole, damaged, matches, mismatches, unsupported)) => {
                            let mut verdict = Vec::new();
                            let mut bad = damaged > 0 || mismatches > 0;
                            if let Some(facit) = &facit {
                                let text = std::fs::read_to_string(format!("{facit}/{name}.framemd5")).unwrap_or_default();
                                let theirs: Vec<&str> =
                                    text.lines().filter(|l| !l.starts_with('#')).filter_map(|l| l.rsplit(',').next()).map(str::trim).collect();
                                let first = sums.iter().zip(&theirs).position(|(a, b)| a != b);
                                match first {
                                    Some(first) => {
                                        bad |= !NOT_FFMPEG.iter().any(|known| name.starts_with(known));
                                        verdict.push(format!("ffmpeg skiljer från bild {first}"));
                                    }
                                    None if sums.len() != theirs.len() => {
                                        verdict.push(format!("ffmpeg har {} bilder", theirs.len()));
                                    }
                                    None => verdict.push("ffmpeg lika".to_string()),
                                }
                            }
                            // Mappen har ofta två summor: en för strömmen och en för filmen.
                            let mut own = Md5::new();
                            own.update(data);
                            let own = hex(own.finish());
                            let mut sums_in_folder = Vec::new();
                            for path in std::fs::read_dir(format!("{root}/{name}")).unwrap().flatten().map(|e| e.path()) {
                                if !path.file_name().unwrap().to_string_lossy().to_lowercase().contains("md5") {
                                    continue;
                                }
                                let text = String::from_utf8_lossy(&std::fs::read(path).unwrap_or_default()).to_lowercase();
                                let words = text.split(|c: char| !c.is_ascii_hexdigit()).filter(|word| word.len() == 32);
                                sums_in_folder.extend(words.filter(|word| *word != own).map(str::to_string));
                            }
                            if sums_in_folder.is_empty() {
                                verdict.push("ingen summa för filmen".to_string());
                            } else if sums_in_folder.contains(&whole) {
                                verdict.push("filmens summa lika".to_string());
                            } else {
                                bad |= unsupported.is_none();
                                verdict.push("filmens summa skiljer".to_string());
                            }
                            if let Some(what) = unsupported {
                                verdict.push(format!("stöds inte: {what}"));
                            }
                            format!(
                                "{} {name}: {} bilder, {damaged} skadade, summor i strömmen {matches} rätt {mismatches} fel, {} ({} ms)",
                                if bad { "FEL" } else { "ok " },
                                sums.len(),
                                verdict.join(", "),
                                started.elapsed().as_millis()
                            )
                        }
                    };
                    println!("{line}");
                    lines.lock().unwrap().push(line);
                }
            });
        }
    });
    let lines = lines.into_inner().unwrap();
    let wrong = lines.iter().filter(|line| line.starts_with("FEL")).count();
    println!("{} strömmar, {wrong} fel", lines.len());
    assert_eq!(wrong, 0, "provströmmar som inte stämmer");
}
