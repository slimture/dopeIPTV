//! FLV: the same packets as ffprobe, seeks and damage.
use super::common::{ffmpeg, ffprobe};
use super::tid;
use super::{Drive, SECOND, film, random};
use dopeplayer::demux::ts_file::Unindexed;
use dopeplayer::demux::{Codec, Demuxer, Packet, flv::FlvDemuxer};
use dopeplayer::video::Decoder;
use std::time::Duration;

const FILMS: [(&str, &str, Codec, Codec); 5] = [
    ("h264-aac.flv", "-c:v libx264 -preset veryfast -bf 2 -g 25 -c:a aac -f flv", Codec::H264, Codec::Aac),
    ("h264-mp3.flv", "-c:v libx264 -preset veryfast -bf 0 -g 25 -ar 44100 -c:a mp3 -f flv", Codec::H264, Codec::MpegAudio),
    ("h264-pcm.flv", "-c:v libx264 -preset veryfast -g 25 -ar 44100 -c:a pcm_s16le -f flv", Codec::H264, Codec::Pcm { big_endian: false, float: false }),
    ("hevc-aac.flv", "-c:v libx265 -preset ultrafast -x265-params log-level=none -g 25 -c:a aac -f flv", Codec::Hevc, Codec::Aac),
    ("vp9-ac3.flv", "-c:v libvpx-vp9 -deadline realtime -cpu-used 8 -g 25 -c:a ac3 -f flv", Codec::Vp9, Codec::Ac3),
];

fn straight(data: &[u8], chunk: usize) -> (FlvDemuxer, Vec<Packet>) {
    let mut demuxer = FlvDemuxer::new();
    let mut out = Vec::new();
    for part in data.chunks(chunk) {
        demuxer.push(part);
        out.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    out.extend(std::iter::from_fn(|| demuxer.next_packet()));
    (demuxer, out)
}

fn pictures(packets: &[Packet], track: u32, codec: Codec, private: &[u8]) -> (usize, usize) {
    let mut decoder = Decoder::new(codec, private).unwrap();
    let mut out = Vec::new();
    for packet in packets.iter().filter(|p| p.track == track) {
        decoder.push(packet);
        out.extend(std::iter::from_fn(|| decoder.next_picture(false)));
    }
    decoder.finish();
    out.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    (out.len(), out.iter().filter(|p| p.damaged).count())
}

#[test]
fn samma_paket_som_ffprobe() {
    std::thread::scope(|scope| {
        for (name, args, video, audio) in FILMS {
            scope.spawn(move || {
                let file = film(name, 5, &format!("-map 0 -map 1 {args}"));
                let data = file.read();
                let (demuxer, packets) = straight(&data, 4096);
                for chunk in [1, 13, 1 << 20] {
                    assert!(straight(&data, chunk).1 == packets, "{name}: bitar om {chunk}");
                }
                assert_eq!(demuxer.tracks().iter().map(|t| t.codec).collect::<Vec<_>>(), [video, audio], "{name}");
                assert_eq!(demuxer.losses, 0, "{name}");
                for (track, which) in demuxer.tracks().iter().zip(["v", "a"]) {
                    let theirs = ffprobe(&["-select_streams", which, "-show_entries", "packet=pts,size,flags"], &file.0);
                    let ours: Vec<_> = packets.iter().filter(|p| p.track == track.id).collect();
                    assert_eq!(ours.len(), theirs.len(), "{name}: {which}");
                    for (a, b) in ours.iter().zip(&theirs) {
                        assert_eq!(a.pts.unwrap(), b["pts"].parse::<u64>().unwrap() * 90, "{name}: {which}");
                        // With start codes and parameters the picture gets a little longer.
                        let size: usize = b["size"].parse().unwrap();
                        assert!(a.data.len() == size || track.codec.is_video() && a.data.len() > size, "{name}: {} {size}", a.data.len());
                        assert!(which == "a" || a.keyframe == b["flags"].starts_with('K'), "{name}");
                    }
                }
                let (count, bad) = pictures(&packets, 9, video, &demuxer.tracks()[0].private);
                assert_eq!((count, bad), (125, 0), "{name}");
                println!("{name}: {} paket", packets.len());
            });
        }
    });
}

#[test]
fn hoppar_i_flv() {
    let (name, args, ..) = FILMS[0];
    let data = film(&format!("hopp-{name}"), 40, &format!("-map 0 -map 1 {args}")).read();
    let mut drive = Drive::new(&data);
    while drive.demuxer.duration().is_none() {
        assert!(drive.step(), "ingen längd");
        while drive.demuxer.next_packet().is_some() {}
    }
    let length = drive.demuxer.duration().unwrap() as f64 / SECOND as f64;
    assert!((length - 40.0).abs() < 0.15 && drive.demuxer.can_seek(), "{length}");
    let mut most = 0;
    for goal in [31.0, 4.5, 39.0, 0.0, 18.3, 12.0] {
        let packets = drive.seek((goal * SECOND as f64) as u64);
        most = most.max(drive.jumps);
        let first = packets.iter().find(|p| p.track == 9).unwrap();
        let at = first.pts.unwrap() as f64 / SECOND as f64;
        assert!(first.keyframe && at <= goal + 0.1 && goal - at < 1.2, "till {goal} blev {at}");
        let sound = packets.iter().find(|p| p.track == 8).unwrap().pts.unwrap() as f64 / SECOND as f64;
        assert!((sound - at).abs() < 0.2, "ljudet börjar vid {sound} och bilden vid {at}");
        assert_eq!(pictures(&packets, 9, Codec::H264, &[]).1, 0, "skadad efter hopp till {goal}");
    }
    println!("högst {most} hopp i filen");
}

/// A server that restarts sends a new header, and junk must not stop anything.
#[test]
fn trasig_och_omstartad_flv() {
    let data = film("trasig.flv", 4, &format!("-map 0 -map 1 {}", FILMS[0].1)).read();
    let other = ffmpeg(
        &["-f", "lavfi", "-i", "testsrc2=s=640x360:r=25:d=2", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-f", "flv"],
        &[],
    );
    let (_, packets) = straight(&[&data[..], &other].concat(), 5000);
    assert_eq!(pictures(&packets, 9, Codec::H264, &[]), (150, 0), "the picture changes size midway");
    let mut random = random(3);
    let mut slowest = Duration::ZERO;
    let mut count = 0;
    for round in 0..200 {
        let mut bad = data.clone();
        match round % 3 {
            0 => bad.truncate(random(data.len())),
            1 => drop(bad.drain(1000..1000 + random(data.len() / 2))),
            _ => {}
        }
        for _ in 0..random(40) {
            let at = random(bad.len());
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
    println!("200 skadade filer, {count} paket, långsammast {slowest:?}");
    assert!(count > 20_000 && slowest < Duration::from_secs(1));
    // A new reader in the middle of the file already knows what to do.
    let mut fork = straight(&data, 5000).0.fork();
    fork.discontinuity();
    fork.push(&data[data.len() / 2..]);
    fork.finish();
    let first = std::iter::from_fn(|| fork.next_packet()).find(|p| p.track == 9).unwrap();
    assert!(first.discontinuity && first.data.starts_with(&[0, 0, 0, 1]));
}
