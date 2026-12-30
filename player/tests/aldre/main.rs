//! Older film formats: AVI, MPEG program stream and FLV, and MPEG-4 part 2.
//! Compared with FFmpeg, which is only used as the reference.
use dopeplayer::demux::keys::Keys;
use dopeplayer::demux::{Demuxer, Packet, auto::Auto};

mod asf;
mod avi;
mod avi_isar;
mod bild;
mod flv;
mod microsoft;
mod mjpeg;
mod mpeg4;
mod ps;
mod riktiga;
mod wma;
mod wmalossless;
mod wmapro;
#[path = "../common/mod.rs"]
mod common;
#[path = "../common/avi.rs"]
mod bygge;
#[path = "../common/tid.rs"]
mod tid;
use common::{Temp, ffmpeg};

pub const SECOND: u64 = 90_000;
const PART: usize = 64 << 10;

/// Reads as the player does, and counts the seeks and everything that was read.
pub struct Drive<'a> {
    data: &'a [u8],
    pub demuxer: Auto,
    at: usize,
    pub jumps: usize,
    pub bytes: usize,
}

impl<'a> Drive<'a> {
    pub fn new(data: &'a [u8]) -> Self {
        Self { data, demuxer: Auto::new(Some(data.len() as u64), Keys::default()), at: 0, jumps: 0, bytes: 0 }
    }

    /// False when everything is read.
    pub fn step(&mut self) -> bool {
        if let Some(to) = self.demuxer.jump() {
            (self.at, self.jumps) = (to as usize, self.jumps + 1);
        }
        let part = self.data.get(self.at..(self.at + PART).min(self.data.len())).unwrap_or(&[]);
        self.at += part.len();
        self.bytes += part.len();
        if part.is_empty() {
            self.demuxer.finish();
            let Some(to) = self.demuxer.jump() else { return false };
            (self.at, self.jumps) = (to as usize, self.jumps + 1);
        }
        self.demuxer.push(part);
        true
    }

    pub fn rest(&mut self) -> Vec<Packet> {
        let mut out = Vec::new();
        loop {
            let more = self.step();
            out.extend(std::iter::from_fn(|| self.demuxer.next_packet()));
            if !more {
                return out;
            }
            assert!(self.jumps < 1000 && self.bytes < 20 * self.data.len() + (64 << 20), "läser om och om igen");
        }
    }

    /// Seeks, and reads until something comes.
    pub fn seek(&mut self, time: u64) -> Vec<Packet> {
        (self.jumps, self.bytes) = (0, 0);
        self.demuxer.seek(time, Some(self.data.len() as u64));
        self.rest()
    }
}

/// Everything in one stream, in pieces of `chunk` bytes.
pub fn straight(data: &[u8], chunk: usize) -> (Auto, Vec<Packet>) {
    let mut demuxer = Auto::new(Some(data.len() as u64), Keys::default());
    let mut out = Vec::new();
    for part in data.chunks(chunk) {
        demuxer.push(part);
        out.extend(std::iter::from_fn(|| demuxer.next_packet()));
    }
    demuxer.finish();
    out.extend(std::iter::from_fn(|| demuxer.next_packet()));
    (demuxer, out)
}

/// A film with video and audio in a real file, so that indexes and lengths are included.
pub fn film(name: &str, seconds: u32, args: &str) -> Temp {
    let file = Temp::new(name);
    let video = format!("testsrc2=s=352x288:r=25:d={seconds},noise=alls=8:allf=t");
    let sound = format!("sine=440:r=48000:d={seconds}");
    let args: Vec<_> = args.split_whitespace().collect();
    let inputs = ["-f", "lavfi", "-i", &video, "-f", "lavfi", "-i", &sound];
    ffmpeg(&[&inputs[..], &args, &["-y", &file.0, "-map", "0:v", "-t", "0", "-f", "null"]].concat(), &[]);
    file
}

/// Random numbers that are the same every time.
pub fn random(mut seed: u64) -> impl FnMut(usize) -> usize {
    move |limit| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed % limit.max(1) as u64) as usize
    }
}
