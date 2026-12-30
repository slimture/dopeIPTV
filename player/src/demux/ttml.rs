//! Subtitles in TTML as separate files: a whole one, or small segments as in DASH. Each segment is a
//! whole file, with times counted from the same place as those of the picture.
use super::{Codec, Demuxer, Packet, Track};
use crate::text::{to_text, ttml};
use std::collections::VecDeque;

const MOST: usize = 16 << 20;
/// The outermost tag must start within this distance.
const HEAD: usize = 4096;

pub fn looks_like(data: &[u8]) -> bool {
    is_marked(data) && ttml::looks_like(to_text(&data[..data.len().min(HEAD)]).trim_start())
}

/// Is it XML where the outermost tag has not arrived yet?
pub fn is_unsure(data: &[u8]) -> bool {
    data.len() < HEAD && is_marked(data) && ttml::is_unsure(to_text(data).trim_start())
}

/// Cheap to see: XML starts with a tag, in UTF-8 or UTF-16.
fn is_marked(data: &[u8]) -> bool {
    let first = data.iter().find(|b| !matches!(b, 0 | 0xef | 0xbb | 0xbf | 0xfe | 0xff | b' ' | b'\t' | b'\r' | b'\n'));
    first == Some(&b'<')
}

pub struct TtmlDemuxer {
    buffer: Vec<u8>,
    tracks: Vec<Track>,
    out: VecDeque<Packet>,
}

impl TtmlDemuxer {
    pub fn new() -> Self {
        Self { buffer: Vec::new(), tracks: vec![Track::new(1, Codec::Ttml)], out: VecDeque::new() }
    }

    /// The file is handed out whole, because the styles and the regions apply to everything in it.
    fn file(&mut self) {
        let data = std::mem::take(&mut self.buffer);
        if data.is_empty() {
            return;
        }
        let cues = ttml::file(to_text(&data).trim_start());
        let Some(start) = cues.first().map(|c| c.start) else { return };
        let end = cues.iter().map(|c| c.end).try_fold(start, |last, end| Some(last.max(end?)));
        self.out.push_back(Packet {
            track: 1,
            pts: Some(start as u64),
            placed: true,
            duration: end.map(|e| (e - start) as u64),
            keyframe: true,
            data,
            settings: start.to_string().into_bytes(),
            ..Packet::default()
        });
    }
}

impl Demuxer for TtmlDemuxer {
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
