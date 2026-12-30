//! Subtitles in WebVTT as separate files: a whole one, or small segments as in HLS. Each segment is a
//! whole file, and can say how its times relate to those of the picture (`X-TIMESTAMP-MAP`, RFC 8216,
//! 3.5).
use super::{Codec, Demuxer, Packet, Track};
use crate::text::vtt;
use std::collections::VecDeque;

const MOST: usize = 16 << 20;

pub fn looks_like(data: &[u8]) -> bool {
    data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(data).starts_with(b"WEBVTT")
}

pub struct VttDemuxer {
    buffer: Vec<u8>,
    tracks: Vec<Track>,
    out: VecDeque<Packet>,
}

/// The clock in 90 kHz when the clock of the texts shows zero.
fn map(text: &str) -> Option<i64> {
    let line = text.lines().take_while(|l| !l.trim().is_empty()).find_map(|l| l.strip_prefix("X-TIMESTAMP-MAP="))?;
    let get = |name: &str| line.split(',').find_map(|p| p.trim().strip_prefix(name)?.strip_prefix(':'));
    let clock = get("MPEGTS")?.trim().parse::<u64>().ok()? & ((1 << 33) - 1);
    Some(clock as i64 - crate::text::srt::time(get("LOCAL")?.trim())?)
}

impl VttDemuxer {
    pub fn new() -> Self {
        Self { buffer: Vec::new(), tracks: vec![Track::new(1, Codec::WebVtt)], out: VecDeque::new() }
    }

    fn file(&mut self) {
        let data = std::mem::take(&mut self.buffer);
        let text = String::from_utf8_lossy(&data);
        let zero = map(&text);
        for cue in vtt::raw(&text) {
            // The time may be just before zero, before the counter has wrapped around.
            let start = cue.start + zero.unwrap_or(0);
            let pts = if zero.is_some() { start.rem_euclid(1 << 33) } else { start.max(0) };
            self.out.push_back(Packet {
                track: 1,
                pts: Some(pts as u64),
                placed: zero.is_none(),
                duration: Some((cue.end - cue.start) as u64),
                keyframe: true,
                data: cue.body.into_bytes(),
                settings: cue.settings.as_bytes().to_vec(),
                ..Packet::default()
            });
        }
    }
}

impl Demuxer for VttDemuxer {
    fn push(&mut self, data: &[u8]) {
        if self.buffer.len() + data.len() <= MOST {
            self.buffer.extend_from_slice(data);
        }
    }

    fn finish(&mut self) {
        self.file();
    }

    fn boundary(&mut self) {
        self.file();
    }

    fn discontinuity(&mut self) {
        self.buffer.clear();
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }
}
