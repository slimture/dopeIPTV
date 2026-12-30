//! AVI: the same packets and times as ffprobe, and seeks with and without an index.
use super::common::{ffprobe, hash};
use super::tid;
use super::{Drive, SECOND, film, random, straight};
use dopeplayer::demux::{Codec, Demuxer, Packet};
use std::time::Duration;

fn seconds(text: &str) -> f64 {
    text.parse().unwrap()
}

fn compare(name: &str, path: &str) {
    let data = std::fs::read(path).unwrap();
    let (demuxer, ours) = straight(&data, 5000);
    let streams = ffprobe(&["-show_streams"], path);
    assert_eq!((demuxer.container(), demuxer.tracks().len()), (Some("AVI"), streams.len()), "{name}");
    let mut worst = 0f64;
    for (n, (track, stream)) in demuxer.tracks().iter().zip(&streams).enumerate() {
        let theirs = ffprobe(&["-show_packets", "-select_streams", &n.to_string()], path);
        let ours: Vec<&Packet> = ours.iter().filter(|p| p.track == track.id).collect();
        assert_eq!(ours.len(), theirs.len(), "{name} {:?}", track.codec);
        let mut times = Vec::new();
        for (a, b) in ours.iter().zip(&theirs) {
            assert_eq!((a.data.len().to_string(), hash(&a.data)), (b["size"].clone(), b["data_hash"].clone()), "{name} {:?}", track.codec);
            // What is a key frame shows in the picture, if we know the format.
            assert!(matches!(track.codec, Codec::Unknown(_)) || a.keyframe == b["flags"].starts_with('K'), "{name}");
            times.push((a.pts.unwrap() as f64 / SECOND as f64, seconds(&b["dts_time"])));
        }
        if track.video.is_some() {
            // FFmpeg only knows when the pictures are to be decoded. We show them at the same times, in another
            // order.
            let mut shown: Vec<f64> = times.iter().map(|t| t.0).collect();
            shown.sort_by(f64::total_cmp);
            times.iter_mut().zip(shown).for_each(|(t, s)| t.0 = s);
            assert_eq!(track.video.unwrap().width.to_string(), stream["width"]);
            // The longest of the tracks, since the audio can go on when the video has ended.
            let length = demuxer.duration().unwrap() as f64 / SECOND as f64;
            let longest = streams.iter().filter_map(|s| s["duration"].parse::<f64>().ok()).fold(0.0, f64::max);
            assert!((length - longest).abs() < 0.001, "{name} {length} {longest}");
        } else {
            let info = track.audio.unwrap();
            assert_eq!((info.rate.to_string(), info.channels.to_string()), (stream["sample_rate"].clone(), stream["channels"].clone()), "{name}");
            if track.codec == Codec::Dts {
                // FFmpeg reads the wrong times from its own file. A frame is 512 samples.
                times.iter_mut().enumerate().for_each(|(n, t)| t.1 = n as f64 * 512.0 / 48_000.0);
            }
        }
        worst = times.iter().map(|t| (t.0 - t.1).abs()).fold(worst, f64::max);
    }
    println!("{name}: {} paket, störst skillnad i tid {:.1} µs", ours.len(), worst * 1e6);
    assert!(worst < 0.000_02, "{name} {worst}");
}

const FILMS: [(&str, &str); 9] = [
    ("mp3.avi", "-map 0 -map 1 -c:v mpeg4 -g 25 -c:a libmp3lame"),
    ("ojämn.avi", "-map 0 -map 1 -c:v mpeg4 -vtag XVID -bf 2 -g 25 -c:a libmp3lame -q:a 4"),
    ("ac3.avi", "-map 0 -map 1 -c:v libxvid -g 50 -c:a ac3"),
    ("aac.avi", "-map 0 -map 1 -c:v mpeg4 -vtag DX50 -g 25 -c:a aac"),
    ("pcm.avi", "-map 0 -map 1 -c:v mpeg2video -g 25 -c:a pcm_s16le"),
    ("dts.avi", "-map 0 -map 1 -c:v mpeg4 -g 25 -strict -2 -ac 2 -c:a dca"),
    ("h264.avi", "-map 0 -map 1 -map 1 -c:v libx264 -preset veryfast -bf 3 -g 25 -c:a:0 mp2 -c:a:1 flac"),
    ("okänt.avi", "-map 0 -map 1 -c:v msmpeg4 -g 25 -c:a adpcm_ms"),
    ("ljud.avi", "-map 1 -c:a libmp3lame"),
];

#[test]
fn samma_paket_som_ffprobe() {
    std::thread::scope(|scope| {
        for (name, args) in FILMS {
            scope.spawn(move || {
                let file = film(name, 6, args);
                compare(name, &file.0);
                let data = file.read();
                let whole = straight(&data, data.len()).1;
                for chunk in [1, 7, 4096] {
                    assert!(straight(&data, chunk).1 == whole, "{name}: bitar om {chunk}");
                }
            });
        }
    });
}

/// With B pictures the times must come in the order the pictures are shown.
#[test]
fn tiderna_foljer_visningen() {
    for (codec, args) in [(Codec::Mpeg4, "-c:v mpeg4 -bf 2"), (Codec::H264, "-c:v libx264 -preset veryfast -bf 3 -b-pyramid normal")] {
        let name = format!("ordning-{codec:?}.avi");
        let file = film(&name, 4, &format!("-map 0 {args} -g 25"));
        let (_, ours) = straight(&file.read(), 5000);
        // The same stream in Matroska says when each picture is shown.
        let right = film(&format!("{name}.mkv"), 4, &format!("-map 0 {args} -g 25"));
        let right = straight(&right.read(), 5000).1;
        assert!(ours.len() == right.len() && ours.windows(2).any(|w| w[1].pts < w[0].pts));
        let first = right[0].pts.unwrap();
        for (a, b) in ours.iter().zip(&right) {
            assert!(a.pts.unwrap().abs_diff(b.pts.unwrap() - first) < 100, "{name}: {:?} {:?}", a.pts, b.pts);
        }
    }
}

/// Seeks here and there: the right key frame, and from there the same packets as when everything is
/// read.
fn check_seeking(name: &str, data: &[u8], seconds: u64) -> (usize, usize) {
    check_against(name, data, data, seconds)
}

/// `mixed` is the same film in a file that can be read straight ahead.
pub fn check_against(name: &str, data: &[u8], mixed: &[u8], seconds: u64) -> (usize, usize) {
    let (whole, all) = straight(mixed, 65_536);
    let main = whole.tracks().iter().find(|t| t.video.is_some()).unwrap_or(&whole.tracks()[0]).id;
    let keys: Vec<u64> = all.iter().filter(|p| p.track == main && p.keyframe).map(|p| p.pts.unwrap()).collect();
    let mut drive = Drive::new(data);
    drive.step();
    let mut most = (0, 0);
    let mut random = random(77);
    for n in 0..12 {
        let time = random((seconds * SECOND) as usize) as u64;
        // Sometimes in the middle of playback, sometimes at once.
        if n == 6 {
            drive = Drive::new(data);
            (0..3).for_each(|_| { drive.step(); });
        }
        let packets = drive.seek(time);
        most = (most.0.max(drive.jumps), most.1.max(drive.bytes));
        let want = *keys.iter().rev().find(|&&k| k <= time).unwrap_or(&keys[0]);
        let first = packets.iter().find(|p| p.track == main).unwrap();
        // With B pictures the key frame is shown a little later than it is decoded.
        assert!(first.keyframe && first.discontinuity && first.pts.unwrap().abs_diff(want) <= SECOND / 5, "{name}: {time} {:?} {want}", first.pts);
        for track in whole.tracks() {
            let ours: Vec<_> = packets.iter().filter(|p| p.track == track.id).collect();
            let right: Vec<_> = all.iter().filter(|p| p.track == track.id).collect();
            assert!(!ours.is_empty() && ours.len() <= right.len(), "{name}: {time}, spår {}: {} av {}", track.id, ours.len(), right.len());
            for (n, (a, b)) in ours.iter().zip(&right[right.len() - ours.len()..]).enumerate() {
                assert!(a.pts == b.pts && (a.data == b.data || n == 0 && a.data.ends_with(&b.data)), "{name}: {time}, paket {n}: {:?} {:?}", a.pts, b.pts);
            }
            if track.audio.is_some() {
                assert!(ours[0].pts.unwrap() <= first.pts.unwrap() + 1, "{name}: {time}, ljudet börjar för sent");
            }
        }
    }
    println!("{name}: {} nyckelbilder, som mest {} hopp och {} kB lästa till slutet", keys.len(), most.0, most.1 >> 10);
    most
}

#[test]
fn hoppar_till_ratt_nyckelbild() {
    std::thread::scope(|scope| {
        // Only the index knows where the key frames are in an unknown format.
        for (name, args) in FILMS.into_iter().filter(|f| f.0 != "okänt.avi") {
            scope.spawn(move || {
                let file = film(&format!("hopp-{name}"), 20, args);
                let data = file.read();
                assert!(check_seeking(name, &data, 20).0 <= 2);
                if name != "mp3.avi" {
                    return;
                }
                let index = data.windows(4).rposition(|w| w == b"idx1").unwrap();
                // The index is missing, points wrong, or counts from the start of the file.
                check_seeking("utan register", &data[..index], 20);
                let mut wrong = data.clone();
                let movi = data.windows(4).position(|w| w == b"movi").unwrap() as u32;
                let shift = |data: &mut [u8], by: u32| {
                    for entry in data[index + 8..].chunks_exact_mut(16) {
                        let at = u32::from_le_bytes(entry[8..12].try_into().unwrap());
                        entry[8..12].copy_from_slice(&(at + by).to_le_bytes());
                    }
                };
                shift(&mut wrong, 6);
                check_seeking("fel register", &wrong, 20);
                wrong.copy_from_slice(&data);
                shift(&mut wrong, movi);
                assert!(check_seeking("från början", &wrong, 20).0 <= 2);
                // A recording that died: no lengths in the header.
                let mut dead = data[..index].to_vec();
                dead[movi as usize - 4..movi as usize].fill(0);
                let first = dead.windows(4).position(|w| w == b"strh").unwrap();
                dead[first + 8 + 32..first + 8 + 36].fill(0);
                let sound = first + 8 + dead[first + 8..].windows(4).position(|w| w == b"strh").unwrap();
                dead[sound + 8 + 32..sound + 8 + 36].fill(0);
                check_seeking("avbruten", &dead, 20);
                // FFmpeg puts an empty picture last.
                assert_eq!(straight(&dead, 5000).0.duration(), Some(20 * SECOND + SECOND / 25));
            });
        }
    });
}

/// OpenDML: several parts, with an index in each.
#[test]
fn filer_i_flera_delar() {
    let film = film("delar.avi", 8, "-map 0 -map 1 -c:v mpeg4 -g 25 -c:a ac3");
    let data = film.read();
    let whole = straight(&data, 65_536).1;
    let huge = opendml(&data, 3);
    assert!(straight(&huge, 5000).1 == whole);
    assert!(check_seeking("OpenDML", &huge, 8).0 <= 8);
    // The last part is cut off, and one of the indexes with it.
    check_seeking("OpenDML, avklippt", &huge[..huge.len() * 9 / 10], 7);
}

/// Rebuilds an ordinary AVI into `parts` parts, where each part has its own indexes.
pub fn opendml(data: &[u8], parts: usize) -> Vec<u8> {
    let u32_at = |at: usize| u32::from_le_bytes(data[at..at + 4].try_into().unwrap()) as usize;
    let movi = data.windows(4).position(|w| w == b"movi").unwrap();
    let mut chunks = Vec::new();
    let mut at = movi + 4;
    while at < movi + u32_at(movi - 4) {
        let size = u32_at(at + 4);
        chunks.push((data[at + 1] - b'0', &data[at..at + 8 + size + size % 2]));
        at += 8 + size + size % 2;
    }
    let sized = |name: &[u8], body: &[u8]| [name, &(body.len() as u32).to_le_bytes(), body].concat();
    // Two indexes with room for all parts are put last in a stream list each.
    let header = |places: &[Vec<u64>; 2]| {
        let mut lists = Vec::new();
        let mut at = 24;
        while at + 8 < 12 + u32_at(16) {
            let size = u32_at(at + 4);
            let mut body = data[at + 8..at + 8 + size].to_vec();
            if body.starts_with(b"strl") {
                let n = lists.iter().filter(|l: &&Vec<u8>| l[8..].starts_with(b"strl")).count();
                // The empty space that FFmpeg leaves for the index.
                if let Some(junk) = body.windows(4).position(|w| w == b"JUNK") {
                    body.truncate(junk);
                }
                let mut index = vec![4, 0, 0, 0];
                index.extend((places[n].len() as u32).to_le_bytes());
                index.extend([b'0', b'0' + n as u8, b'd', b'c', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
                places[n].iter().for_each(|p| index.extend([p.to_le_bytes(), [0; 8]].concat()));
                body.extend(sized(b"indx", &index));
            }
            lists.push(sized(&data[at..at + 4], &body));
            at += 8 + size + size % 2;
        }
        sized(b"LIST", &[b"hdrl".to_vec(), lists.concat()].concat())
    };
    let size = header(&[vec![0; parts], vec![0; parts]]).len();
    let mut places = [Vec::new(), Vec::new()];
    let mut out = vec![0; 12 + size];
    for (n, part) in chunks.chunks(chunks.len().div_ceil(parts)).enumerate() {
        if n > 0 {
            out.extend(b"RIFF\0\0\0\0AVIX");
        }
        let start = out.len();
        out.extend(b"LIST\0\0\0\0movi");
        let mut entries = [Vec::new(), Vec::new()];
        for (stream, chunk) in part {
            let key = *stream == 1 || chunk[8..].windows(5).any(|w| w[..4] == [0, 0, 1, 0xb6] && w[4] >> 6 == 0);
            entries[usize::from(*stream)].push((out.len() + 8 - start, u32::from_le_bytes(chunk[4..8].try_into().unwrap()) | u32::from(!key) << 31));
            out.extend(*chunk);
        }
        for (stream, entries) in entries.iter().enumerate() {
            places[stream].push(out.len() as u64);
            let mut index = vec![2, 0, 0, 1];
            index.extend((entries.len() as u32).to_le_bytes());
            index.extend([b'0', b'0' + stream as u8, b'd', b'c']);
            index.extend((start as u64).to_le_bytes());
            index.extend([0; 4]);
            entries.iter().for_each(|e| index.extend([(e.0 as u32).to_le_bytes(), e.1.to_le_bytes()].concat()));
            out.extend(sized(&[b'i', b'x', b'0', b'0' + stream as u8], &index));
        }
        let length = (out.len() - start - 8) as u32;
        out[start + 4..start + 8].copy_from_slice(&length.to_le_bytes());
    }
    out[..12].copy_from_slice(b"RIFF\0\0\0\0AVI ");
    let header = header(&places);
    out[12..12 + size].copy_from_slice(&header);
    out
}

#[test]
fn trasiga_filer() {
    let films = [FILMS[1], FILMS[6]].map(|(name, args)| film(&format!("trasig-{name}"), 8, args).read());
    let films = [films[0].clone(), films[1].clone(), opendml(&film("trasig.avi", 8, "-map 0 -map 1 -c:v mpeg4 -c:a mp2").read(), 3)];
    let mut random = random(0x5eed);
    let (start, mut slowest, mut most) = (tid::busy(), Duration::ZERO, 0);
    for round in 0..300 {
        let film = &films[round % 3];
        let mut data = film[..film.len() - random(film.len() / 2)].to_vec();
        for _ in 0..[3, 100, 5000][round / 3 % 3] {
            // Half of the errors hit the header or the index.
            let at = match random(4) {
                0 => random(6000),
                1 => data.len() - 1 - random(8000),
                _ => random(data.len()),
            };
            data[at] = random(256) as u8;
        }
        let began = tid::busy();
        let mut drive = Drive::new(&data);
        drive.step();
        for _ in 0..4 {
            drive.jumps = 0;
            drive.demuxer.seek(random(12 * SECOND as usize) as u64, None);
            (0..random(20)).for_each(|_| { drive.step(); });
            most = most.max(drive.jumps);
        }
        drive.rest();
        slowest = slowest.max(tid::busy() - began);
    }
    println!("300 trasiga filer på {:?}, högst {:?} och {most} hopp", (tid::busy() - start), slowest);
    assert!(most < 40 && slowest < Duration::from_secs(5));
}
