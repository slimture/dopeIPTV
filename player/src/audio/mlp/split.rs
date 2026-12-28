//! Hittar ramarna (access units) i en ström, och läser det stora huvudet som
//! kommer med jämna mellanrum. Avkodningen kan bara börja vid ett sådant.
use super::super::ac3;
use std::ops::Range;

/// De tre första byten i märket. Den fjärde säger vilket av formaten det är.
const SYNC: [u8; 3] = [0xf8, 0x72, 0x6f];
const TRUEHD: u8 = 0xba;
const MLP: u8 = 0xbb;
/// Takter och prov per ram i 48 000 eller 44 100, för varje dubbling.
const BLOCK: usize = 40;
pub const MOST_STREAMS: usize = 4;

/// Det stora huvudet.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Header {
    pub truehd: bool,
    pub rate: u32,
    /// Prov per kanal i varje ram.
    pub samples: usize,
    pub streams: usize,
    /// Högtalarna för sex kanaler och för åtta, som bitar. I MLP ett nummer.
    pub places: [u16; 2],
    /// Den fjärde delströmmen har objekt (Atmos).
    pub objects: bool,
    size: usize,
}

impl Header {
    const SIZE: usize = 28;

    /// `data` börjar med märket.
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

/// Kontrollsumman i slutet av det stora huvudet.
fn check(data: &[u8]) -> bool {
    let (body, end) = data.split_at(data.len() - 4);
    let crc = body.iter().fold(0u16, |crc, &byte| {
        (0..8).fold(crc ^ u16::from(byte) << 8, |crc, _| crc << 1 ^ if crc >> 15 != 0 { 0x2d } else { 0 })
    });
    crc ^ u16::from_be_bytes([end[0], end[1]]) == u16::from_be_bytes([end[2], end[3]])
}

/// En delström i en ram, och vad ramen säger om den.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Part {
    pub range: Range<usize>,
    /// Den slutar med en kontrollsumma.
    pub checked: bool,
}

/// En ram.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Unit {
    /// Var i allt som matats in den började.
    pub position: u64,
    /// När den ska in i mottagarens buffert, i ljudprov.
    pub timing: u16,
    /// Det senaste stora huvudet, och om det kom i den här ramen.
    pub header: Header,
    pub begins: bool,
    pub parts: Vec<Part>,
    pub data: Vec<u8>,
}

#[derive(Default)]
pub struct Splitter {
    data: Vec<u8>,
    start: u64,
    /// Det senaste stora huvudet, så länge ramarna följer på varandra.
    header: Option<Header>,
    /// Gånger som ramarna inte hängde ihop.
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

    /// Nästa hela ram.
    pub fn next(&mut self, end: bool) -> Option<Unit> {
        loop {
            if self.header.is_none() {
                // Början är fyra byte före märket.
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

    /// Blu-ray blandar in vanlig AC-3 för mottagare som inte kan TrueHD. Ger hur
    /// mycket som ska hoppas över, eller inget om det inte går att veta än.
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
            // Ett ord till, om hur starkt det ska vara.
            let length = if entry & 0x8000 != 0 { 4 } else { 2 };
            parity = data.get(at..at + length)?.iter().fold(parity, |p, b| p ^ b);
            at += length;
            // Biten näst efter säger att delströmmen inte börjar om här, fast huvudet är stort.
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
