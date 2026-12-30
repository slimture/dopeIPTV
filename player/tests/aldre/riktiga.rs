//! Real files against FFmpeg. They must not be in the repo, so this only tests
//! the folder in `PROVA_FILER`, and says so when it does not exist. The files that
//! were used are listed in `docs/ide.md`.
use super::bild::{play, share};
use super::common::ffmpeg;
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::Picture;
use std::path::{Path, PathBuf};
use std::sync::Arc;

fn files(folder: &Path, out: &mut Vec<PathBuf>) {
    let mut all: Vec<_> = std::fs::read_dir(folder).unwrap().map(|e| e.unwrap().path()).collect();
    all.sort();
    for path in all {
        if path.is_dir() { files(&path, out) } else { out.push(path) }
    }
}

/// VC-1 without a container: start codes in `.vc1`, and annex L of the standard in `.rcv`.
fn bare(kind: &str, data: &[u8]) -> Option<(Codec, Vec<Arc<Picture>>)> {
    let (codec, packets, private) = packets_of(kind, data)?;
    Some((codec, super::bild::decode(codec, &packets, &private)))
}

fn packets_of(kind: &str, data: &[u8]) -> Option<(Codec, Vec<Packet>, Vec<u8>)> {
    let word = |at: usize| data.get(at..at + 4).map(|w| u32::from_le_bytes(w.try_into().unwrap()));
    let packet = |n: usize, data: &[u8]| Packet { pts: Some(n as u64 * 3600), data: data.into(), ..Packet::default() };
    let (mut packets, mut private) = (Vec::new(), Vec::new());
    match kind {
        "vc1" => {
            // A packet ends where something other than parts of the picture comes.
            let starts = (0..data.len() - 3).filter(|&n| data[n..n + 3] == [0, 0, 1]);
            let (mut from, mut pictured) = (0, false);
            for at in starts {
                if pictured && !matches!(data[at + 3], 0x0b | 0x0c | 0x1b..=0x1d) {
                    packets.push(packet(packets.len(), &data[from..at]));
                    (from, pictured) = (at, false);
                }
                pictured |= data[at + 3] == 0x0d;
            }
            packets.push(packet(packets.len(), &data[from..]));
        }
        "rcv" => {
            let long = 8 + word(4)? as usize;
            private = [&data[long + 4..long + 8], &data[long..long + 4], &data[8..long]].concat();
            let mut at = long + 24;
            while let Some(size) = word(at) {
                let size = (size & 0xff_ffff) as usize;
                let Some(body) = data.get(at + 8..at + 8 + size) else { break };
                packets.push(packet(packets.len(), body));
                at += 8 + size;
            }
        }
        _ => return None,
    }
    let codec = if kind == "vc1" { Codec::Vc1 } else { Codec::Wmv3 };
    Some((codec, packets, private))
}

/// The pictures in each file, or the first of them with `PROVA_BILDER`.
#[test]
fn riktiga_filer() {
    let Ok(folder) = std::env::var("PROVA_FILER") else { return println!("PROVA_FILER är inte satt: inget provat") };
    let most: usize = std::env::var("PROVA_BILDER").ok().and_then(|n| n.parse().ok()).unwrap_or(500);
    let mut all = Vec::new();
    if Path::new(&folder).is_dir() { files(Path::new(&folder), &mut all) } else { all.push(folder.into()) }
    let mut bad = Vec::new();
    for path in all {
        let name = path.file_name().unwrap().to_string_lossy().into_owned();
        let data = std::fs::read(&path).unwrap();
        let bare = path.extension().and_then(|e| bare(e.to_str()?, &data));
        let started = super::tid::busy();
        let Some((codec, mut ours)) = bare.or_else(|| play(&data)) else {
            println!("{name}: ingen bild vi kan");
            continue;
        };
        let spent = super::tid::busy() - started;
        let (count, broken) = (ours.len(), ours.iter().filter(|p| p.damaged).count());
        ours.truncate(most);
        let Some(first) = ours.first() else {
            bad.push(name);
            continue;
        };
        let pixels = match (codec, first.format.sampling) {
            (Codec::Mjpeg, dopeplayer::video::Sampling::C422) => "yuvj422p",
            (Codec::Mjpeg, dopeplayer::video::Sampling::C444) => "yuvj444p",
            (Codec::Mjpeg, _) => "yuvj420p",
            _ => "yuv420p",
        };
        // WMV8 has an integer transform of its own.
        let transform = if codec == Codec::Wmv(2) { "auto" } else { "faani" };
        let raw = ffmpeg(
            &[
                "-threads", "1", "-flags", "+bitexact", "-idct", transform, "-i", &path.to_string_lossy(), "-map", "0:v:0", "-frames:v", &most.to_string(),
                "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", pixels,
            ],
            &[],
        );
        let (worst, part, wrong) = share(&ours, &raw);
        let size = super::bild::visible(first).len();
        println!("{name}: {codec:?}, {count} bilder ({broken} skadade), FFmpeg {}, störst skillnad {worst}, {:.4} % av punkterna, första fel {wrong:?}, {:.2} ms per bild", raw.len() / size, part * 100.0, spent.as_secs_f64() * 1000.0 / count as f64);
        if worst > 2 {
            bad.push(name);
        }
    }
    println!("skiljer: {bad:?}");
}

#[test]
fn riktiga_asf() {
    let Ok(folder) = std::env::var("PROVA_FILER") else { return println!("PROVA_FILER är inte satt: inget provat") };
    let mut all = Vec::new();
    if Path::new(&folder).is_dir() { files(Path::new(&folder), &mut all) } else { all.push(folder.into()) }
    for path in all.iter().filter(|p| p.extension().is_some_and(|e| e == "wmv" || e == "asf" || e == "wma")) {
        println!("{}: {:?}", path.file_name().unwrap().to_string_lossy(), super::asf::compare(&path.to_string_lossy()));
    }
}

/// Cut and changed packets must not crash or take a long time.
#[test]
fn riktiga_skadade() {
    let Ok(folder) = std::env::var("PROVA_FILER") else { return println!("PROVA_FILER är inte satt: inget provat") };
    let mut all = Vec::new();
    if Path::new(&folder).is_dir() { files(Path::new(&folder), &mut all) } else { all.push(folder.into()) }
    for path in all {
        let data = std::fs::read(&path).unwrap();
        let bare = path.extension().and_then(|e| packets_of(e.to_str()?, &data));
        let Some((codec, mut packets, private)) = bare.or_else(|| super::bild::packets(&data)) else { continue };
        packets.truncate(40);
        let (pictures, damaged, slowest) = super::bild::damage(codec, &packets, &private, 40);
        println!("{}: {pictures} bilder ur skadade paket, {damaged} märkta, längst {slowest:?} per paket", path.file_name().unwrap().to_string_lossy());
    }
}

/// How close to FFmpeg the audio in each file comes.
#[test]
fn riktiga_ljud() {
    let Ok(folder) = std::env::var("PROVA_FILER") else { return println!("PROVA_FILER är inte satt: inget provat") };
    let mut all = Vec::new();
    if Path::new(&folder).is_dir() { files(Path::new(&folder), &mut all) } else { all.push(folder.into()) }
    for path in all {
        let name = path.file_name().unwrap().to_string_lossy().into_owned();
        let Some((packets, private)) = super::wma::packets(&std::fs::read(&path).unwrap()) else { continue };
        let started = super::tid::busy();
        let (ours, damaged) = super::wma::decode(&packets, &private);
        let spent = super::tid::busy() - started;
        let channels = usize::from(private[2]);
        let facit = super::wma::facit(&path.to_string_lossy());
        let (level, skip) = super::wma::distance(&ours, &facit, channels);
        let same = ours.iter().zip(&facit).take_while(|(a, b)| a == b).count();
        println!("{name}: {same} av {} punkter bit för bit lika, vi har {}", facit.len(), ours.len());
        let rate = u32::from_le_bytes(private[4..8].try_into().unwrap());
        let seconds = ours.len() as f64 / channels as f64 / f64::from(rate);
        println!("{name}: WMA {}, {rate} Hz, {channels} kanaler, {} kbit/s, flaggor {:?}: {seconds:.1} s, {damaged} skadade, {level:.1} dB, {skip} in, {:.2} ms räknetid per sekund", private[0] - 0x5f, u32::from_le_bytes(private[8..12].try_into().unwrap()) / 125, &private[18..], spent.as_secs_f64() * 1000.0 / seconds);
    }
}
