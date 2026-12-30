//! Finds the frames in a stream with DTS, in the four ways the core can be laid out.
use super::super::bits::Bits;
use super::core::Header;
use super::substream;

#[derive(Clone, Copy, PartialEq)]
enum Order {
    Big,
    Little,
    /// 14 bits in every 16, as on DTS CDs.
    Big14,
    Little14,
}

impl Order {
    fn find(data: &[u8]) -> Option<Self> {
        match *data {
            [0x7f, 0xfe, 0x80, 0x01, ..] => Some(Self::Big),
            [0xfe, 0x7f, 0x01, 0x80, ..] => Some(Self::Little),
            [0x1f, 0xff, 0xe8, 0x00, 0x07, b, ..] if b >> 4 == 15 => Some(Self::Big14),
            [0xff, 0x1f, 0x00, 0xe8, b, 0x07, ..] if b >> 4 == 15 => Some(Self::Little14),
            _ => None,
        }
    }

    /// This many bytes in the stream become `size` bytes in the frame.
    fn raw(self, size: usize) -> usize {
        match self {
            Self::Big | Self::Little => size,
            _ => (size * 8).div_ceil(14) * 2,
        }
    }

    /// Always with the most significant bit first, and 16 bits in every 16.
    fn plain(self, data: &[u8]) -> Vec<u8> {
        let words = data.chunks(2).map(|w| {
            let (a, b) = (w[0], w.get(1).copied().unwrap_or(0));
            if matches!(self, Self::Little | Self::Little14) { [b, a] } else { [a, b] }
        });
        if matches!(self, Self::Big | Self::Little) {
            return words.flatten().collect();
        }
        let (mut out, mut held, mut count) = (Vec::with_capacity(data.len()), 0u32, 0);
        for word in words {
            held = held << 14 | u32::from(u16::from_be_bytes(word) & 0x3fff);
            count += 14;
            while count >= 8 {
                count -= 8;
                out.push((held >> count) as u8);
            }
        }
        out
    }
}

fn word(data: &[u8], at: usize) -> Option<u32> {
    data.get(at..).and_then(|d| d.first_chunk::<4>()).map(|b| u32::from_be_bytes(*b))
}

/// What starts here.
enum Start {
    Core(Order, Header),
    Substream(usize),
}

/// A frame the way it is in the stream: the core, in ordinary order, and the extension stream.
pub(crate) struct Unit {
    pub core: Option<(Header, Vec<u8>)>,
    pub more: Vec<u8>,
    pub position: u64,
}

/// Finds the frames in what is fed in.
#[derive(Default)]
pub(crate) struct Splitter {
    data: Vec<u8>,
    /// Where in everything fed in `data` starts.
    start: u64,
    /// The previous frame ended where the next one should start.
    locked: bool,
    /// The previous frame had an extension stream.
    extended: bool,
}

impl Splitter {
    pub fn push(&mut self, data: &[u8]) {
        self.data.extend_from_slice(data);
    }

    pub fn reset(&mut self) {
        self.start += self.data.len() as u64;
        self.data.clear();
        self.locked = false;
    }

    /// What is fed in but does not belong to any frame yet.
    pub fn rest(&self) -> &[u8] {
        &self.data
    }

    fn drop(&mut self, count: usize) {
        self.data.drain(..count);
        self.start += count as u64;
    }

    pub fn next(&mut self, end: bool) -> Option<Unit> {
        loop {
            let marked = |data: &[u8]| Order::find(data).is_some() || word(data, 0) == Some(substream::SYNC);
            let Some(at) = (0..self.data.len()).find(|&i| marked(&self.data[i..])) else {
                // The end can be the start of a mark.
                let keep = if end { 0 } else { self.data.len().min(5) };
                self.drop(self.data.len() - keep);
                return None;
            };
            if at > 0 {
                // Zeros fill the space between frames.
                self.locked &= at < 4 && self.data[..at].iter().all(|b| *b == 0);
                self.drop(at);
            }
            let order = Order::find(&self.data);
            let first = order.map_or(10, |o| o.raw(Header::SIZE));
            if self.data.len() < first {
                if end {
                    self.drop(self.data.len());
                }
                return None;
            }
            let start = match order {
                Some(order) => Header::read(&mut Bits::new(&order.plain(&self.data[..first]))).map(|h| Start::Core(order, h)),
                None => substream::size(&self.data).map(Start::Substream),
            };
            let Some(start) = start else {
                self.locked = false;
                self.drop(2);
                continue;
            };
            let size = match &start {
                Start::Core(order, header) => order.raw(header.size),
                Start::Substream(size) => *size,
            };
            if self.data.len() < size {
                if end {
                    self.drop(self.data.len());
                }
                return None;
            }
            // What follows shows whether the mark was real, and whether there are extensions to the frame.
            let rest = &self.data[size..];
            let zeros = rest.iter().take(3).take_while(|b| **b == 0).count();
            if !end && rest.len() < zeros + 6 && (!self.locked || self.extended) {
                return None;
            }
            let follows = (0..=zeros).any(|at| marked(&rest[at.min(rest.len())..]));
            if !self.locked && rest.len() >= zeros + 6 && !follows {
                // The mark can occur in the middle of the audio too.
                self.drop(2);
                continue;
            }
            // The extension stream is aligned to four bytes.
            let gap = (0..=zeros).find(|&at| word(rest, at) == Some(substream::SYNC));
            let mut more = Vec::new();
            let mut total = size;
            if let (Start::Core(..), Some(gap)) = (&start, gap) {
                let from = size + gap;
                let known = self.data.len() >= from + 10;
                let length = if known { substream::size(&self.data[from..]) } else { None };
                let there = length.is_some_and(|length| self.data.len() >= from + length);
                if !end && (!known || length.is_some() && !there) {
                    return None;
                }
                if let Some(length) = length.filter(|_| there) {
                    more = self.data[from..from + length].to_vec();
                    total = from + length;
                }
            }
            let core = match start {
                Start::Core(order, header) => Some((header, order.plain(&self.data[..size]))),
                Start::Substream(size) => {
                    more = self.data[..size].to_vec();
                    None
                }
            };
            let unit = Unit { core, more, position: self.start };
            self.extended = !unit.more.is_empty();
            self.drop(total);
            self.locked = true;
            return Some(unit);
        }
    }
}
