//! Our MP4 reader against ffprobe, which is only used as the reference, and against files that are
//! built by hand.
#[path = "../common/mod.rs"]
mod common;
#[path = "../common/cenc.rs"]
mod cenc;

mod built;
mod garbage;
mod kapitel;
mod krypt;
mod probe;
mod seek;

use common::{Temp, ffmpeg};
use dopeplayer::demux::{Demuxer, Packet, mp4::Mp4Demuxer};

const VIDEO: &str = "testsrc2=s=320x240:r=25:d=6";
const SOUND: &str = "sine=440:r=48000:d=6";
const TEXT: &str = "1\n00:00:00,500 --> 00:00:01,500\nHej å ä ö\n\n2\n00:00:02,000 --> 00:00:05,250\nTvå\nrader\n";

/// Makes a real file: everything except flags for a stream is written as in an ordinary film.
fn film(name: &str, args: &str) -> Temp {
    let text = Temp::with(&format!("{name}.srt"), TEXT.as_bytes());
    let file = Temp::new(name);
    let inputs = ["-f", "lavfi", "-i", VIDEO, "-f", "lavfi", "-i", SOUND, "-i", &text.0];
    let args: Vec<_> = args.split_whitespace().collect();
    ffmpeg(&[&inputs[..], &args, &["-y", &file.0, "-map", "1", "-t", "0.1", "-f", "null"]].concat(), &[]);
    file
}

struct Played {
    packets: Vec<Packet>,
    jumps: usize,
    /// Bytes read before the first packet came.
    before: usize,
}

/// Does what a player does: reads where the reader wants, to the end of the file.
fn play(demuxer: &mut dyn Demuxer, data: &[u8], chunk: usize) -> Played {
    play_from(demuxer, chunk, |at| {
        let at = usize::try_from(at).unwrap_or(usize::MAX);
        data.get(at..data.len().min(at.saturating_add(chunk))).unwrap_or(&[]).to_vec()
    })
}

fn play_from(demuxer: &mut dyn Demuxer, chunk: usize, mut read: impl FnMut(u64) -> Vec<u8>) -> Played {
    let mut played = Played { packets: Vec::new(), jumps: 0, before: 0 };
    let (mut at, mut fed) = (0, 0);
    loop {
        if let Some(offset) = demuxer.jump() {
            at = offset;
            played.jumps += 1;
            assert!(played.jumps < 2000, "hoppar utan slut");
        }
        let part = read(at);
        assert!(part.len() <= chunk);
        if part.is_empty() { demuxer.finish() } else { demuxer.push(&part) }
        at += part.len() as u64;
        fed += part.len();
        if played.packets.is_empty() {
            played.before = fed;
        }
        assert!(fed < 100 << 20, "läser utan slut");
        played.packets.extend(std::iter::from_fn(|| demuxer.next_packet()));
        if part.is_empty() {
            match demuxer.jump() {
                Some(offset) => at = offset,
                None => return played,
            }
            played.jumps += 1;
        }
    }
}

fn read(data: &[u8], chunk: usize) -> (Mp4Demuxer, Vec<Packet>) {
    let mut demuxer = Mp4Demuxer::new();
    let packets = play(&mut demuxer, data, chunk).packets;
    (demuxer, packets)
}
