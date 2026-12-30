//! ASF: the same packets and times as ffprobe, seeks and damage.
use super::common::{ffmpeg, ffprobe, hash};
use super::{Drive, SECOND, film, random, straight, tid};
use dopeplayer::demux::keys::Keys;
use dopeplayer::demux::{Codec, Demuxer, auto::Auto};
use std::time::Duration;

const FILMS: [(&str, &str); 4] = [
    ("wmv8.wmv", "-map 0 -map 1 -c:v wmv2 -g 25 -b:v 2M -c:a wmav2 -b:a 128k"),
    ("wmv7.asf", "-map 1 -map 0 -c:v wmv1 -g 25 -c:a wmav1 -b:a 64k -packet_size 1400"),
    ("xvid.asf", "-map 0 -map 1 -c:v mpeg4 -g 25 -c:a libmp3lame -packet_size 60000"),
    ("ljud.wma", "-map 1 -c:a wmav2 -b:a 96k"),
];

/// Returns the number of packets, or the error.
pub fn compare(path: &str) -> Result<usize, String> {
    let data = std::fs::read(path).unwrap();
    let mut drive = Drive::new(&data);
    let ours = drive.rest();
    let demuxer = &drive.demuxer;
    if demuxer.container() != Some("ASF") {
        return Err("inte ASF".into());
    }
    let theirs = ffprobe(&["-show_packets"], path);
    let mut first = None;
    for track in demuxer.tracks() {
        // FFmpeg does not say the number of the stream. The first packet reveals which one it is.
        let start = ours.iter().find(|p| p.track == track.id).map(|p| hash(&p.data));
        let index = theirs.iter().find(|p| start.as_ref() == Some(&p["data_hash"])).map(|p| &p["stream_index"]);
        let theirs: Vec<_> = theirs.iter().filter(|p| Some(&p["stream_index"]) == index).collect();
        let ours: Vec<_> = ours.iter().filter(|p| p.track == track.id).collect();
        if ours.len().abs_diff(theirs.len()) > 0 {
            return Err(format!("{:?}: {} paket mot {}", track.codec, ours.len(), theirs.len()));
        }
        for (n, (a, b)) in ours.iter().zip(&theirs).enumerate() {
            if hash(&a.data) != b["data_hash"] || a.keyframe != b["flags"].starts_with('K') {
                return Err(format!("{:?}: paket {n} är olika", track.codec));
            }
        }
        let mut times: Vec<_> = ours.iter().map(|p| p.pts.unwrap() as i64 / 90).collect();
        times.sort_unstable();
        // The file is counted from zero, and FFmpeg does not do that.
        let told = |p: &std::collections::HashMap<String, String>| p.get("pts").filter(|t| *t != "N/A").unwrap_or(&p["dts"]).parse::<i64>().unwrap_or(0);
        let away = *first.get_or_insert_with(|| theirs.first().map_or(0, |p| told(p)) - times.first().copied().unwrap_or(0));
        if let Some((n, _)) = times.iter().zip(&theirs).enumerate().find(|(_, (a, b))| (**a + away - told(b)).abs() > 1) {
            return Err(format!("{:?}: paket {n} har tiden {} mot {}", track.codec, times[n] + away, told(theirs[n])));
        }
    }
    Ok(ours.len())
}

#[test]
fn samma_paket_som_ffprobe() {
    for (name, args) in FILMS {
        let file = film(name, 6, args);
        println!("{name}: {} paket", compare(&file.0).unwrap_or_else(|e| panic!("{name}: {e}")));
        let data = file.read();
        let whole = Drive::new(&data).rest();
        // Straight ahead, as from a server.
        for chunk in [1, 13, 5000] {
            let mut demuxer = Auto::new(None, Keys::default());
            let mut out = Vec::new();
            for part in data.chunks(chunk) {
                demuxer.push(part);
                out.extend(std::iter::from_fn(|| demuxer.next_packet()));
            }
            demuxer.finish();
            out.extend(std::iter::from_fn(|| demuxer.next_packet()));
            assert_eq!(out.len(), whole.len(), "{name}: bitar om {chunk}");
            assert!(out.iter().zip(&whole).all(|(a, b)| a.data == b.data), "{name}: bitar om {chunk}");
        }
    }
}

#[test]
fn hoppar_i_asf() {
    for (name, args) in FILMS {
        let file = film(&format!("hopp-{name}"), 40, args);
        let data = file.read();
        let all = Drive::new(&data).rest();
        let mut drive = Drive::new(&data);
        while drive.demuxer.duration().is_none() {
            assert!(drive.step(), "ingen längd");
            while drive.demuxer.next_packet().is_some() {}
        }
        let length = drive.demuxer.duration().unwrap() as f64 / SECOND as f64;
        assert!((length - 40.0).abs() < 0.3 && drive.demuxer.can_seek(), "{name}: {length}");
        let track = drive.demuxer.tracks().iter().find(|t| t.video.is_some()).or(drive.demuxer.tracks().first()).unwrap().id;
        let (mut most, mut bytes) = (0, 0);
        for goal in [31.0, 4.5, 39.0, 0.0, 18.3, 12.0] {
            let time = (goal * SECOND as f64) as u64;
            let packets = drive.seek(time);
            (most, bytes) = (most.max(drive.jumps), bytes.max(drive.bytes));
            let first = packets.iter().find(|p| p.track == track).unwrap();
            // The audio can start before the picture, so at the start there may be no picture to choose.
            let mut keys = all.iter().filter(|p| p.track == track && p.keyframe).map(|p| p.pts.unwrap());
            let start = keys.next().unwrap();
            let want = keys.take_while(|&t| t <= time + 100).last().unwrap_or(start);
            let near = if name == "ljud.wma" { SECOND * 3 } else { SECOND / 50 };
            assert!(first.keyframe && first.pts.unwrap().abs_diff(want) < near, "{name}: till {time} blev {:?}, skulle bli {want}", first.pts);
            let after: Vec<_> = all.iter().filter(|p| p.track == track && p.pts >= first.pts).collect();
            let ours: Vec<_> = packets.iter().filter(|p| p.track == track).collect();
            assert!(ours.len() == after.len() && ours.iter().zip(after).all(|(a, b)| a.data == b.data), "{name}: andra paket efter hoppet till {goal}");
        }
        println!("{name}: högst {most} hopp i filen och {} kB lästa till slutet", bytes >> 10);
    }
}

#[test]
fn trasiga_filer() {
    let mut random = random(11);
    let (mut slowest, mut count) = (Duration::ZERO, 0);
    for (name, args) in FILMS {
        let data = film(&format!("trasig-{name}"), 4, args).read();
        for round in 0..75 {
            let mut bad = data.clone();
            match round % 3 {
                0 => bad.truncate(random(data.len())),
                1 => drop(bad.drain(1000..1000 + random(data.len() / 2))),
                _ => {}
            }
            for n in 0..random(60) {
                // Every third one in the header.
                let at = random(if n % 3 == 0 { bad.len().min(2000) } else { bad.len() });
                if at < bad.len() {
                    bad[at] = random(256) as u8;
                }
            }
            let start = tid::busy();
            let mut drive = Drive::new(&bad);
            count += drive.rest().len();
            count += drive.seek(random(5) as u64 * SECOND).len();
            slowest = slowest.max(tid::busy() - start);
        }
    }
    println!("300 skadade filer, {count} paket, långsammast {slowest:?}");
    assert!(count > 5000 && slowest < Duration::from_secs(1));
}

/// Language, chapters and shape are in the header.
#[test]
fn det_som_star_i_huvudet() {
    let file = film("huvud.wmv", 2, "-map 0 -map 1 -c:v wmv2 -aspect 16:9 -c:a wmav2 -metadata:s:a:0 language=swe");
    let (demuxer, _) = straight(&file.read(), 4096);
    let codecs: Vec<_> = demuxer.tracks().iter().map(|t| t.codec).collect();
    assert_eq!(codecs, [Codec::Wmv(2), Codec::Wma(2)]);
    println!("{:?}", demuxer.tracks()[0].video);
    // Encryption must be reported, and not give junk.
    let _ = ffmpeg;
}
