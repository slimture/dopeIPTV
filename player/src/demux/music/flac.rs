//! FLAC-filer (RFC 9639): huvuden, sedan ramar utan längd efter varandra.
use super::{Reel, Search, samples, ticks};
use crate::audio::flac::{self, Header, StreamInfo};
use crate::demux::bare::tag;
use crate::demux::{AudioInfo, Codec, Demuxer, Packet, Tags, Track};
use std::collections::VecDeque;
use std::sync::Arc;

/// Så mycket behövs för att läsa ett ramhuvud.
const HEAD: usize = 16;
/// Så nära målet börjar vi hellre läsa än letar vidare, i sekunder.
const NEAR: u64 = 2;

pub fn looks_like(data: &[u8]) -> bool {
    let start = tag(data).unwrap_or(0);
    // Med ett stort omslag före syns det inte än, och då är MP3 troligare.
    data.get(start..).is_some_and(|d| d.starts_with(b"fLaC"))
}

/// Det som avkodaren behöver veta, med eller utan "fLaC" först.
pub(super) fn describe(info: StreamInfo) -> AudioInfo {
    AudioInfo { rate: info.rate, channels: info.channels as u32, bits: info.bits }
}

pub struct FlacDemuxer {
    reel: Reel,
    /// Där ramarna börjar, när huvudena är lästa.
    first: Option<u64>,
    info: Option<StreamInfo>,
    /// Huvudena som avkodaren vill ha, och platserna som filen räknar upp:
    /// första provet, och bytes från första ramen.
    private: Vec<u8>,
    places: Vec<(u64, u64)>,
    tracks: Vec<Track>,
    tags: Tags,
    shared: Option<Arc<Tags>>,
    out: VecDeque<Packet>,
    /// Så långt i ramen har vi letat efter nästa.
    looked: usize,
    lost: bool,
    search: Option<Search>,
    /// Ramar som slutar före det här provet behövs inte.
    from: u64,
    error: Option<String>,
}

impl FlacDemuxer {
    pub fn new(length: Option<u64>) -> Self {
        Self {
            reel: Reel::new(length),
            first: None,
            info: None,
            private: b"fLaC".to_vec(),
            places: Vec::new(),
            tracks: Vec::new(),
            tags: Tags::default(),
            shared: None,
            out: VecDeque::new(),
            looked: 1,
            lost: false,
            search: None,
            from: 0,
            error: None,
        }
    }

    fn process(&mut self, end: bool) {
        while self.first.is_none() {
            if self.error.is_some() || !self.head() {
                return;
            }
        }
        while self.frame(end) {}
    }

    /// Ett huvud till. Falskt när det behövs mer.
    fn head(&mut self) -> bool {
        let data = self.reel.data();
        if self.private.len() == 4 && data.starts_with(b"ID3") {
            let Some(size) = tag(data).filter(|s| data.len() >= *s) else { return false };
            self.tags.id3(&data[..size]);
            self.reel.pass(size as u64);
            return true;
        }
        let magic = if self.info.is_none() && data.starts_with(b"fLaC") { 4 } else { 0 };
        let Some(&[kind, a, b, c]) = data.get(magic..).and_then(<[u8]>::first_chunk) else { return false };
        let size = usize::from(a) << 16 | usize::from(b) << 8 | usize::from(c);
        let Some(body) = data.get(magic + 4..magic + 4 + size) else { return false };
        match kind & 0x7f {
            0 => self.info = flac::stream_info(body).filter(|i| i.rate > 0).or(self.info),
            3 => {
                let number = |d: &[u8]| d.iter().fold(0u64, |v, &b| v << 8 | u64::from(b));
                let places = body.chunks_exact(18).map(|p| (number(&p[..8]), number(&p[8..16])));
                self.places = places.filter(|p| p.0 != u64::MAX).collect();
            }
            4 => self.tags.comments(body),
            6 => self.tags.picture(body),
            _ => {}
        }
        if matches!(kind & 0x7f, 0 | 4) {
            self.private.extend_from_slice(&data[magic..magic + 4 + size]);
        }
        self.reel.pass((magic + 4 + size) as u64);
        let Some(info) = self.info else {
            self.error = Some("FLAC-filen saknar sitt första huvud".into());
            return false;
        };
        if kind & 0x80 != 0 {
            let track = Track { audio: Some(describe(info)), default: true, private: std::mem::take(&mut self.private), ..Track::new(1, Codec::Flac) };
            self.tracks = vec![track];
            self.first = Some(self.reel.at);
            self.shared = Some(Arc::new(std::mem::take(&mut self.tags))).filter(|t| !t.is_empty());
        }
        true
    }

    /// En ram här, av samma sort som resten av filen?
    fn here(&self, data: &[u8]) -> Option<Header> {
        let info = self.info?;
        if data.first() != Some(&0xff) {
            return None;
        }
        flac::header(self.info, data).filter(|h| h.format.rate == info.rate && h.format.channels == info.channels && h.bits == info.bits)
    }

    /// Nästa ram, eller ett steg närmare den. Falskt när det behövs mer.
    fn frame(&mut self, end: bool) -> bool {
        let data = self.reel.data();
        if data.is_empty() || data.len() < HEAD && !end {
            return false;
        }
        let Some(header) = self.here(data) else {
            let next = data[1..].iter().position(|b| *b == 0xff).map_or(data.len(), |n| n + 1);
            // "TAG" och tomrum efter sista ramen är inget fel.
            self.lost = true;
            self.reel.pass(next as u64);
            return true;
        };
        if let Some(search) = &mut self.search {
            if let Some(offset) = search.found(self.reel.at, header.start) {
                self.go(offset);
                return false;
            }
            self.search = None;
        }
        // Nästa ram ska börja där den här slutar. Numret visar att det inte är
        // något som bara liknar en, och annars gör summan det.
        let last = data.len().saturating_sub(if end { 0 } else { HEAD });
        let follows = |at: usize| {
            self.here(&data[at..]).is_some_and(|next| next.start == header.start + header.block as u64 || flac::crc16(&data[..at]) == 0)
        };
        let size = (self.looked..last).find(|&at| data[at] == 0xff && follows(at));
        let bound = header.block * header.format.channels * (header.bits as usize + 1) / 4 + 4096;
        let size = match size {
            Some(size) => size,
            None if end => data.len(),
            None if data.len() > bound => {
                self.lost = true;
                self.reel.pass(1);
                self.looked = 1;
                return true;
            }
            None => {
                self.looked = last.max(1);
                return false;
            }
        };
        let (rate, start, block) = (header.format.rate, header.start, header.block as u64);
        let data = self.reel.take(size);
        self.looked = 1;
        if start + block <= self.from {
            return true;
        }
        let pts = ticks(start, rate);
        self.out.push_back(Packet {
            track: 1,
            pts: Some(pts),
            duration: Some(ticks(start + block, rate) - pts),
            keyframe: true,
            discontinuity: std::mem::take(&mut self.lost),
            data,
            ..Packet::default()
        });
        true
    }

    fn go(&mut self, offset: u64) {
        self.reel.go(offset);
        (self.looked, self.lost) = (1, false);
    }
}

impl Demuxer for FlacDemuxer {
    fn push(&mut self, data: &[u8]) {
        self.reel.push(data);
        self.process(false);
    }

    fn finish(&mut self) {
        self.process(true);
        if let Some(offset) = self.search.as_mut().and_then(Search::missed) {
            self.go(offset);
        }
    }

    fn next_packet(&mut self) -> Option<Packet> {
        self.out.pop_front()
    }

    fn tracks(&self) -> &[Track] {
        &self.tracks
    }

    fn discontinuity(&mut self) {
        self.reel.clear();
        (self.looked, self.lost) = (1, true);
    }

    fn duration(&self) -> Option<u64> {
        self.info.filter(|i| i.length > 0 && self.first.is_some()).map(|i| ticks(i.length, i.rate))
    }

    fn tags(&self) -> Option<&Arc<Tags>> {
        self.shared.as_ref()
    }

    fn error(&self) -> Option<&str> {
        self.error.as_deref()
    }

    fn can_seek(&self) -> bool {
        self.first.is_some() && self.reel.length.is_some()
    }

    fn seek(&mut self, time: u64, _: Option<u64>) {
        let (Some(info), Some(first), Some(length)) = (self.info, self.first, self.reel.length) else { return };
        let goal = samples(time, info.rate);
        self.out.clear();
        self.from = goal;
        let next = self.places.partition_point(|p| p.0 <= goal);
        let place = |n: usize| self.places.get(n).map(|p| (first.saturating_add(p.1), p.0)).filter(|p| p.0 < length);
        let low = next.checked_sub(1).and_then(place).unwrap_or((first, 0));
        let end = (length, Some(info.length).filter(|l| *l > goal));
        let high = place(next).map_or(end, |p| (p.0, Some(p.1)));
        let (search, offset) = Search::new(goal, low, (high.0.max(low.0), high.1), NEAR * u64::from(info.rate));
        self.search = Some(search);
        self.go(offset);
    }

    fn jump(&mut self) -> Option<u64> {
        self.reel.jump.take()
    }
}
