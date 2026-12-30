//! Chapters and rotation, with ffprobe as the reference.
use super::common::{Temp, ffmpeg, ffprobe};
use super::play;
use dopeplayer::demux::{Demuxer, chapters::complete, mp4::Mp4Demuxer};

pub const LIST: &str = ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=1500\ntitle=Början\n\
    [CHAPTER]\nTIMEBASE=1/1000\nSTART=1500\nEND=2700\ntitle=Mitten 日本\n\
    [CHAPTER]\nTIMEBASE=1/1000\nSTART=2700\nEND=6000\ntitle=Slutet å\n";

pub fn film(name: &str, extra: &[&str]) -> Vec<u8> {
    let list = Temp::with(&format!("{name}.txt"), LIST.as_bytes());
    let file = Temp::new(name);
    let inputs = ["-f", "lavfi", "-i", super::VIDEO, "-f", "lavfi", "-i", super::SOUND, "-i", &list.0, "-map", "0", "-map", "1"];
    let codecs = ["-map_chapters", "2", "-c:v", "mpeg2video", "-b:v", "3M", "-c:a", "aac"];
    ffmpeg(&[&inputs[..], &codecs, extra, &["-y", &file.0, "-map", "1", "-t", "0.1", "-f", "null"]].concat(), &[]);
    file.read()
}

fn replaced(data: &[u8], from: &[u8; 4], to: &[u8; 4]) -> Vec<u8> {
    let at: Vec<usize> = data.windows(4).enumerate().filter(|w| w.1 == from).map(|w| w.0).collect();
    assert!(!at.is_empty(), "{from:?} saknas");
    let mut data = data.to_vec();
    at.iter().for_each(|&at| data[at..at + 4].copy_from_slice(to));
    data
}

#[test]
fn kapitel_som_i_ffprobe() {
    let both = film("kapitel.mp4", &[]);
    let files = [
        ("bara listan", replaced(&both, b"chap", b"xxxx")),
        ("bara spåret", replaced(&both, b"chpl", b"xxxx")),
        ("båda", both),
        ("mov med huvudet först", film("kapitel-2.mov", &["-movflags", "faststart"])),
    ];
    for (name, data) in files {
        let file = Temp::with("kapitel-facit.mp4", &data);
        let theirs = ffprobe(&["-show_chapters"], &file.0);
        assert_eq!(theirs.len(), 3, "{name}");
        for seek in [None, Some(4 * 90_000)] {
            let mut demuxer = Mp4Demuxer::new();
            if let Some(time) = seek {
                // Seeks as soon as the header is read, before the names are fetched.
                let mut at = 0;
                while demuxer.tracks().is_empty() {
                    let from = demuxer.jump().map_or(at, |j| j as usize);
                    at = from + 64;
                    demuxer.push(&data[from..data.len().min(at)]);
                }
                demuxer.seek(time, Some(data.len() as u64));
            }
            let played = play(&mut demuxer, &data, 4096);
            // If nothing points to the text track it is an ordinary subtitle.
            assert_eq!(played.packets.iter().any(|p| p.track == 3), name == "bara listan", "{name}: namnen är inga paket");
            println!("{name}: {} hopp, {:?}", played.jumps, demuxer.chapters());
            let ours = complete(demuxer.chapters().to_vec(), demuxer.duration());
            assert_eq!(ours.len(), 3, "{name}");
            for (a, b) in ours.iter().zip(&theirs) {
                assert_eq!(a.title.as_ref(), b.get("tag:title"), "{name} {seek:?}");
                assert!((a.start as f64 / 90_000.0 - b["start_time"].parse::<f64>().unwrap()).abs() < 0.0011, "{name}");
                assert!((a.end.unwrap() as f64 / 90_000.0 - b["end_time"].parse::<f64>().unwrap()).abs() < 0.03, "{name}: {a:?} {b:?}");
            }
        }
    }
}
