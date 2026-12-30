//! Unpacks zlib (RFC 1950 and 1951).

/// Gives None if the data is broken or becomes larger than `limit`.
pub fn zlib(data: &[u8], limit: usize) -> Option<Vec<u8>> {
    let [cmf, flags, rest @ ..] = data else { return None };
    let header = u32::from(*cmf) << 8 | u32::from(*flags);
    // Method 8 is the only one, and there is no way to get hold of a preset dictionary.
    if cmf & 0x0f != 8 || cmf >> 4 > 7 || header % 31 != 0 || flags & 0x20 != 0 {
        return None;
    }
    let (out, used) = inflate(rest, limit)?;
    let sum = rest.get(used..used + 4)?;
    (adler32(&out).to_be_bytes() == sum).then_some(out)
}

/// The unpacked data and how many bytes were used.
pub fn inflate(data: &[u8], limit: usize) -> Option<(Vec<u8>, usize)> {
    let mut bits = Bits { data, at: 0, held: 0, count: 0 };
    let mut out = Vec::new();
    loop {
        let last = bits.take(1)? == 1;
        match bits.take(2)? {
            0 => {
                bits.align();
                let length = bits.take(16)?;
                if bits.take(16)? != length ^ 0xffff {
                    return None;
                }
                // After 16 + 16 bits nothing is left in the bit buffer.
                let part = data.get(bits.at..bits.at + length as usize)?;
                if out.len() + part.len() > limit {
                    return None;
                }
                out.extend_from_slice(part);
                bits.at += part.len();
            }
            1 => {
                let mut lengths = [8u8; 288];
                lengths[144..256].fill(9);
                lengths[256..280].fill(7);
                codes(&mut bits, &Huffman::new(&lengths)?, &Huffman::new(&[5; 30])?, &mut out, limit)?;
            }
            2 => {
                let (literals, distances) = tables(&mut bits)?;
                codes(&mut bits, &literals, &distances, &mut out, limit)?;
            }
            _ => return None,
        }
        if last {
            return Some((out, bits.at));
        }
    }
}

struct Bits<'a> {
    data: &'a [u8],
    at: usize,
    held: u32,
    count: u32,
}

impl Bits<'_> {
    /// At most 16 bits, lowest bit first.
    fn take(&mut self, n: u32) -> Option<u32> {
        while self.count < n {
            self.held |= u32::from(*self.data.get(self.at)?) << self.count;
            self.at += 1;
            self.count += 8;
        }
        let value = self.held & ((1 << n) - 1);
        self.held >>= n;
        self.count -= n;
        Some(value)
    }

    /// Skips to the next whole byte. More than one started byte is never held.
    fn align(&mut self) {
        self.held = 0;
        self.count = 0;
    }
}

/// The codes in order, and how many there are of each length.
struct Huffman {
    counts: [u16; 16],
    symbols: Vec<u16>,
}

impl Huffman {
    fn new(lengths: &[u8]) -> Option<Self> {
        let mut counts = [0u16; 16];
        for &length in lengths {
            counts[usize::from(length)] += 1;
        }
        counts[0] = 0;
        // More codes than fit is an error. Fewer is allowed for distances.
        let mut left = 1i32;
        for &count in &counts[1..] {
            left = (left << 1) - i32::from(count);
            if left < 0 {
                return None;
            }
        }
        let mut symbols = Vec::new();
        for wanted in 1..16 {
            symbols.extend((0u16..).zip(lengths).filter(|&(_, &l)| l == wanted).map(|(s, _)| s));
        }
        Some(Self { counts, symbols })
    }

    fn read(&self, bits: &mut Bits) -> Option<usize> {
        let (mut code, mut first, mut index) = (0usize, 0usize, 0usize);
        for &count in &self.counts[1..] {
            let count = usize::from(count);
            code |= bits.take(1)? as usize;
            if code < first + count {
                return Some(self.symbols[index + code - first].into());
            }
            index += count;
            first = (first + count) << 1;
            code <<= 1;
        }
        None
    }
}

fn tables(bits: &mut Bits) -> Option<(Huffman, Huffman)> {
    const ORDER: [usize; 19] = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];
    let literals = bits.take(5)? as usize + 257;
    let distances = bits.take(5)? as usize + 1;
    let count = bits.take(4)? as usize + 4;
    if literals > 286 || distances > 30 {
        return None;
    }
    let mut lengths = [0u8; 19];
    for &at in &ORDER[..count] {
        lengths[at] = bits.take(3)? as u8;
    }
    let packed = Huffman::new(&lengths)?;
    let mut lengths = Vec::new();
    while lengths.len() < literals + distances {
        let (value, repeat) = match packed.read(bits)? {
            16 => (*lengths.last()?, 3 + bits.take(2)?),
            17 => (0, 3 + bits.take(3)?),
            18 => (0, 11 + bits.take(7)?),
            length => (length as u8, 1),
        };
        lengths.extend(std::iter::repeat_n(value, repeat as usize));
    }
    if lengths.len() > literals + distances {
        return None;
    }
    Some((Huffman::new(&lengths[..literals])?, Huffman::new(&lengths[literals..])?))
}

fn codes(bits: &mut Bits, literals: &Huffman, distances: &Huffman, out: &mut Vec<u8>, limit: usize) -> Option<()> {
    loop {
        let symbol = literals.read(bits)?;
        if symbol == 256 {
            return Some(());
        }
        if symbol < 256 {
            if out.len() >= limit {
                return None;
            }
            out.push(symbol as u8);
            continue;
        }
        let length = match symbol - 257 {
            n @ 0..8 => 3 + n,
            n @ 8..28 => {
                let extra = n as u32 / 4 - 1;
                3 + ((4 + n % 4) << extra) + bits.take(extra)? as usize
            }
            28 => 258,
            _ => return None,
        };
        let distance = match distances.read(bits)? {
            n @ 0..4 => 1 + n,
            n @ 4..30 => {
                let extra = n as u32 / 2 - 1;
                1 + ((2 + n % 2) << extra) + bits.take(extra)? as usize
            }
            _ => return None,
        };
        let from = out.len().checked_sub(distance)?;
        if out.len() + length > limit {
            return None;
        }
        // One byte at a time: the source may run into what is being written.
        for at in from..from + length {
            out.push(out[at]);
        }
    }
}

fn adler32(data: &[u8]) -> u32 {
    let (mut a, mut b) = (1u32, 0u32);
    for part in data.chunks(5552) {
        for &byte in part {
            a += u32::from(byte);
            b += a;
        }
        a %= 65521;
        b %= 65521;
    }
    b << 16 | a
}
