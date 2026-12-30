//! Finds the frames (access units) in a stream, and reads the major header that
//! comes at regular intervals. Decoding can only start at one of those.
use super::super::ac3;
use std::ops::Range;

/// The first three bytes of the mark. The fourth says which of the formats it is.
const SYNC: [u8; 3] = [0xf8, 0x72, 0x6f];
const TRUEHD: u8 = 0xba;
const MLP: u8 = 0xbb;
/// Rates and samples per frame at 48,000 or 44,100, for each doubling.
const BLOCK: usize = 40;
pub const MOST_STREAMS: usize = 4;

/// The major header.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Header {
    pub truehd: bool,
    pub rate: u32,
    /// Samples per channel in each frame.
    pub samples: usize,
    pub streams: usize,
    /// The speakers for six channels and for eight, as bits. In MLP a number.
    pub places: [u16; 2],
    /// The fourth substream has objects (Atmos).
    pub objects: bool,
    size: usize,
}

impl Header {
    const SIZE: usize = 28;

    /// `data` starts with the mark.
    pub fn read(data: &[u8]) -> Option<Self> {
        if data.len() < Self::SIZE || data[..3] != SYNC {
            return None;
        }
        let word = |at: usize| u16::from_be_bytes([data[at], data[at + 1]]);
        let truehd = data[3] == TRUEHD;
        if !truehd && data[3] != MLP || word(8) != 0xb752 {
            return None;
        }
        let code = if truehd { data[4] >> 4 } else { data[5] >> 4 };
        let doubled = u32::from(code & 7);
        if doubled > 2 {
            return None;
        }
        let rate = if code & 8 == 0 { 48_000 } else { 44_100 } << doubled;
        let places = if truehd { [word(5) >> 7 & 0x1f, word(6) & 0x1fff] } else { [word(6) & 0x1f, 0] };
        let more = if truehd && data[25] & 1 != 0 { 2 + 2 * usize::from(data[26] >> 4) } else { 0 };
        let size = Self::SIZE + more;
        let streams = usize::from(data[16] >> 4);
        let whole = data.len() >= size && check(&data[..size]);
        (whole && (1..=MOST_STREAMS).contains(&streams)).then_some(Self { truehd, rate, samples: BLOCK << doubled, streams, places, objects: truehd && streams == 4 && data[17] & 0x80 != 0, size })
    }
}

/// The checksum at the end of the major header.
fn check(data: &[u8]) -> bool {
    let (body, end) = data.split_at(data.len() - 4);
    let crc = body.iter().fold(0u16, |crc, &byte| {
        (0..8).fold(crc ^ u16::from(byte) << 8, |crc, _| crc << 1 ^ if crc >> 15 != 0 { 0x2d } else { 0 })
    });
    crc ^ u16::from_be_bytes([end[0], end[1]]) == u16::from_be_bytes([end[2], end[3]])
}

/// A substream in a frame, and what the frame says about it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Part {
    pub range: Range<usize>,
    /// It ends with a checksum.
    pub checked: bool,
}

/// A frame.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unit {
    /// Where in everything fed in it started.
    pub position: u64,
    /// When it is to enter the receiver's buffer, in samples.
    pub timing: u16,
    /// The latest major header, and whether it came in this frame.
    pub header: Header,
    pub begins: bool,
    pub parts: Vec<Part>,
    pub data: Vec<u8>,
}

#[derive(Default)]
pub struct Splitter {
    data: Vec<u8>,
    start: u64,
    /// The latest major header, as long as the frames follow one another.
    header: Option<Header>,
    /// Times that the frames were not continuous.
    pub damaged: u64,
}

impl Splitter {
    pub fn push(&mut self, data: &[u8]) {
        self.data.extend_from_slice(data);
    }

    pub fn reset(&mut self) {
        self.drop(self.data.len());
        self.header = None;
    }

    pub fn rest(&self) -> &[u8] {
        &self.data
    }

    fn drop(&mut self, count: usize) {
        self.data.drain(..count);
        self.start += count as u64;
    }

    /// The next whole frame.
    pub fn next(&mut self, end: bool) -> Option<Unit> {
        loop {
            if self.header.is_none() {
                // The start is four bytes before the mark.
                let found = self.data.windows(7).position(|w| w[4..] == SYNC);
                self.drop(found.unwrap_or(self.data.len().saturating_sub(if end { 0 } else { 6 })));
                found?;
            }
            match self.dolby(end) {
                Some(0) => {}
                Some(size) => {
                    self.drop(size);
                    continue;
                }
                None => return None,
            }
            let size = usize::from(u16::from_be_bytes([*self.data.first()?, *self.data.get(1)?]) & 0xfff) * 2;
            if size >= 6 && self.data.len() < size {
                if !end {
                    return None;
                }
                self.drop(self.data.len());
                return None;
            }
            let unit = if size >= 6 { self.unit(size) } else { None };
            let Some(unit) = unit else {
                self.damaged += u64::from(self.header.take().is_some());
                self.drop(1);
                continue;
            };
            self.header = Some(unit.header);
            self.drop(size);
            return Some(unit);
        }
    }

    /// Blu-ray mixes in ordinary AC-3 for receivers that cannot handle TrueHD. Gives how
    /// much is to be skipped, or nothing if it is not possible to know yet.
    fn dolby(&self, end: bool) -> Option<usize> {
        const START: [u8; 2] = [0x0b, 0x77];
        let there = self.data.len().min(2);
        if self.data[..there] != START[..there] {
            return Some(0);
        }
        if self.data.len() < ac3::header::Header::BYTES {
            return end.then_some(0);
        }
        let Some(header) = ac3::header::Header::parse(&self.data) else { return Some(0) };
        match self.data.get(2..header.size) {
            Some(frame) => Some(if ac3::header::crc(frame) == 0 { header.size } else { 0 }),
            None => end.then_some(0),
        }
    }

    fn unit(&self, size: usize) -> Option<Unit> {
        let data = &self.data[..size];
        let new = Header::read(&data[4..]);
        let header = new.or(self.header)?;
        let mut at = 4 + new.map_or(0, |h| h.size);
        let mut parity = data[..4].iter().fold(0, |p, b| p ^ b);
        let mut ends = Vec::with_capacity(header.streams);
        for _ in 0..header.streams {
            let entry = u16::from_be_bytes([*data.get(at)?, *data.get(at + 1)?]);
            // One more word, about how loud it is to be.
            let length = if entry & 0x8000 != 0 { 4 } else { 2 };
            parity = data.get(at..at + length)?.iter().fold(parity, |p, b| p ^ b);
            at += length;
            // The next bit says that the substream does not start over here, although the header is major.
            if (entry & 0x4000 == 0) != new.is_some() {
                return None;
            }
            ends.push((usize::from(entry & 0xfff) * 2, entry & 0x2000 != 0));
        }
        let mut from = at;
        let mut parts = Vec::with_capacity(ends.len());
        for (end, checked) in ends {
            let to = at + end;
            if to < from || to > size {
                return None;
            }
            parts.push(Part { range: from..to, checked });
            from = to;
        }
        let whole = (parity >> 4 ^ parity) & 15 == 15;
        let timing = u16::from_be_bytes([data[2], data[3]]);
        whole.then(|| Unit { position: self.start, timing, header, begins: new.is_some(), parts, data: data.to_vec() })
    }
}
