//! Undertexter i TTML som egna filer: en hel, eller små bitar som i DASH. Varje bit är en hel
//! fil, med tider som räknas från samma ställe som bildens.
use super::{Codec, Demuxer, Packet, Track};
use crate::text::{to_text, ttml};
use std::collections::VecDeque;

const MOST: usize = 16 << 20;
/// Så långt in ska den yttersta taggen börja.
const HEAD: usize = 4096;

pub fn looks_like(data: &[u8]) -> bool {
    is_marked(data) && ttml::looks_like(to_text(&data[..data.len().min(HEAD)]).trim_start())
}

/// Är det XML där den yttersta taggen inte har kommit än?
pub fn is_unsure(data: &[u8]) -> bool {
    data.len() < HEAD && is_marked(data) && ttml::is_unsure(to_text(data).trim_start())
}

/// Billigt att se: XML börjar med en tagg, i UTF-8 eller UTF-16.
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

    /// Filen lämnas hel, för stilarna och rutorna gäller allt i den.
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
