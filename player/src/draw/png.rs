//! Writes PNG (the W3C specification) with our own compression (RFC 1950 and 1951).

/// How far back a repeat can be, and how long it may be.
const WINDOW: usize = 32 << 10;
const LONGEST: usize = 258;
/// How many earlier places are tried.
const TRIES: usize = 24;
/// How many symbols share the same codes.
const BLOCK: usize = 1 << 15;
const HASH: u32 = 15;

/// Red, green and blue, eight bits each, row by row without gaps.
/// `None` when the dimensions do not match the data.
pub fn encode(width: usize, height: usize, rgb: &[u8]) -> Option<Vec<u8>> {
    let line = width.checked_mul(3).filter(|&l| l > 0)?;
    if height == 0 || line.checked_mul(height)? != rgb.len() {
        return None;
    }
    let mut head = Vec::new();
    head.extend(u32::try_from(width).ok()?.to_be_bytes());
    head.extend(u32::try_from(height).ok()?.to_be_bytes());
    head.extend([8, 2, 0, 0, 0]);
    let mut out = b"\x89PNG\r\n\x1a\n".to_vec();
    chunk(&mut out, b"IHDR", &head);
    chunk(&mut out, b"sRGB", &[0]);
    let mut raw = Vec::with_capacity(rgb.len() + height);
    let mut before = &vec![0; line][..];
    let mut tries = [const { Vec::new() }; 5];
    for row in rgb.chunks_exact(line) {
        for (kind, new) in tries.iter_mut().enumerate() {
            filter(kind, row, before, new);
        }
        // The one with the smallest amplitude usually compresses best.
        let cost = |d: &[u8]| d.iter().map(|&b| u64::from((b as i8).unsigned_abs())).sum::<u64>();
        let best = (0..5).min_by_key(|&k| cost(&tries[k])).unwrap_or(0);
        raw.push(best as u8);
        raw.extend_from_slice(&tries[best]);
        before = row;
    }
    chunk(&mut out, b"IDAT", &zlib(&raw));
    chunk(&mut out, b"IEND", &[]);
    Some(out)
}

fn chunk(out: &mut Vec<u8>, kind: &[u8; 4], data: &[u8]) {
    out.extend((data.len() as u32).to_be_bytes());
    let from = out.len();
    out.extend(kind);
    out.extend(data);
    let table = crc_table();
    let crc = out[from..].iter().fold(!0u32, |crc, &b| table[((crc ^ u32::from(b)) & 255) as usize] ^ crc >> 8);
    out.extend((!crc).to_be_bytes());
}

fn crc_table() -> [u32; 256] {
    std::array::from_fn(|n| (0..8).fold(n as u32, |c, _| if c & 1 != 0 { c >> 1 ^ 0xedb8_8320 } else { c >> 1 }))
}

fn filter(kind: usize, row: &[u8], above: &[u8], out: &mut Vec<u8>) {
    out.clear();
    out.extend(row.iter().enumerate().map(|(n, &v)| {
        let (left, corner) = if n >= 3 { (row[n - 3], above[n - 3]) } else { (0, 0) };
        let up = above[n];
        v.wrapping_sub(match kind {
            0 => 0,
            1 => left,
            2 => up,
            3 => ((u16::from(left) + u16::from(up)) / 2) as u8,
            _ => {
                let (a, b, c) = (i16::from(left), i16::from(up), i16::from(corner));
                let (pa, pb, pc) = ((b - c).abs(), (a - c).abs(), (a + b - 2 * c).abs());
                if pa <= pb && pa <= pc { left } else if pb <= pc { up } else { corner }
            }
        })
    }));
}

#[derive(Default)]
struct Bits {
    out: Vec<u8>,
    held: u64,
    count: u32,
}

impl Bits {
    fn put(&mut self, value: u32, count: u32) {
        self.held |= u64::from(value) << self.count;
        self.count += count;
        while self.count >= 8 {
            self.out.push(self.held as u8);
            self.held >>= 8;
            self.count -= 8;
        }
    }

    fn end(&mut self) {
        if self.count > 0 {
            self.put(0, 8 - self.count);
        }
    }
}

/// The first value in each class, and how many bits select within it.
fn classes(lengths: bool) -> Vec<(usize, u32)> {
    if lengths {
        let mut all: Vec<(usize, u32)> = Vec::new();
        let mut at = 3;
        for n in 0..28u32 {
            let bits = if n < 8 { 0 } else { n / 4 - 1 };
            all.push((at, bits));
            at += 1 << bits;
        }
        all.push((LONGEST, 0));
        return all;
    }
    let mut at = 1;
    let mut all = Vec::new();
    for n in 0..30u32 {
        let bits = if n < 4 { 0 } else { n / 2 - 1 };
        all.push((at, bits));
        at += 1 << bits;
    }
    all
}

fn class(all: &[(usize, u32)], value: usize) -> usize {
    all.partition_point(|c| c.0 <= value) - 1
}

/// A byte, or a repeat: length and distance.
enum Step {
    Byte(u8),
    Copy(usize, usize),
}

fn zlib(data: &[u8]) -> Vec<u8> {
    let mut bits = Bits { out: vec![0x78, 0x9c], ..Bits::default() };
    let (lengths, distances) = (classes(true), classes(false));
    let mut first = vec![usize::MAX; 1 << HASH];
    let mut chain = vec![usize::MAX; WINDOW];
    let key = |at: usize| {
        let word = u32::from(data[at]) | u32::from(data[at + 1]) << 8 | u32::from(data[at + 2]) << 16;
        (word.wrapping_mul(0x9e37_79b1) >> (32 - HASH)) as usize
    };
    let mut at = 0;
    loop {
        let mut steps = Vec::with_capacity(BLOCK);
        while at < data.len() && steps.len() < BLOCK {
            let most = LONGEST.min(data.len() - at);
            let mut best = (0, 0);
            if most >= 3 {
                let mut from = first[key(at)];
                for _ in 0..TRIES {
                    if from == usize::MAX || at - from > WINDOW - LONGEST {
                        break;
                    }
                    let same = (0..most).take_while(|&n| data[from + n] == data[at + n]).count();
                    if same > best.0 {
                        best = (same, at - from);
                    }
                    if same == most {
                        break;
                    }
                    from = chain[from % WINDOW];
                }
            }
            // Three alike far away cost more than they save.
            let taken = if best.0 < 3 || best.0 == 3 && best.1 > 4096 { 1 } else { best.0 };
            steps.push(if taken == 1 { Step::Byte(data[at]) } else { Step::Copy(best.0, best.1) });
            for n in at..(at + taken).min(data.len().saturating_sub(2)) {
                let slot = &mut first[key(n)];
                chain[n % WINDOW] = *slot;
                *slot = n;
            }
            at += taken;
        }
        let last = at == data.len();
        block(&mut bits, &steps, last, &lengths, &distances);
        if last {
            break;
        }
    }
    bits.end();
    let (mut a, mut b) = (1u32, 0u32);
    for part in data.chunks(5000) {
        for &byte in part {
            a += u32::from(byte);
            b += a;
        }
        (a, b) = (a % 65521, b % 65521);
    }
    bits.out.extend((b << 16 | a).to_be_bytes());
    bits.out
}

fn block(bits: &mut Bits, steps: &[Step], last: bool, lengths: &[(usize, u32)], distances: &[(usize, u32)]) {
    let (mut used, mut far) = ([0u32; 286], [0u32; 30]);
    used[256] = 1;
    for step in steps {
        match step {
            Step::Byte(b) => used[usize::from(*b)] += 1,
            Step::Copy(length, distance) => {
                used[257 + class(lengths, *length)] += 1;
                far[class(distances, *distance)] += 1;
            }
        }
    }
    let (letters, far) = (Codes::new(&used, 15), Codes::new(&far, 15));
    let all: Vec<u8> = letters.lengths.iter().chain(&far.lengths).copied().collect();
    let mut counts = [0u32; 19];
    all.iter().for_each(|&l| counts[usize::from(l)] += 1);
    let inner = Codes::new(&counts, 7);
    bits.put(u32::from(last), 1);
    bits.put(2, 2);
    bits.put(286 - 257, 5);
    bits.put(30 - 1, 5);
    bits.put(19 - 4, 4);
    for n in [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15] {
        bits.put(inner.lengths[n].into(), 3);
    }
    all.iter().for_each(|&l| inner.put(bits, l.into()));
    for step in steps {
        match step {
            Step::Byte(b) => letters.put(bits, usize::from(*b)),
            Step::Copy(length, distance) => {
                let n = class(lengths, *length);
                letters.put(bits, 257 + n);
                bits.put((length - lengths[n].0) as u32, lengths[n].1);
                let n = class(distances, *distance);
                far.put(bits, n);
                bits.put((distance - distances[n].0) as u32, distances[n].1);
            }
        }
    }
    letters.put(bits, 256);
}

/// Huffman codes, reversed so that the first bit is lowest.
struct Codes {
    lengths: Vec<u8>,
    codes: Vec<u32>,
}

impl Codes {
    fn new(counts: &[u32], most: u8) -> Self {
        let mut counts = counts.to_vec();
        // At least two codes: a single one is not accepted by everyone.
        for n in 0..2 {
            if counts.iter().filter(|&&c| c > 0).count() < 2 && counts[n] == 0 {
                counts[n] = 1;
            }
        }
        let lengths = loop {
            let lengths = depths(&counts);
            if lengths.iter().all(|&l| l <= most) {
                break lengths;
            }
            // Too deep: even it out and try again.
            counts.iter_mut().filter(|c| **c > 0).for_each(|c| *c = *c / 2 + 1);
        };
        let mut next = 0u32;
        let mut codes = vec![0; lengths.len()];
        for length in 1..=most {
            next <<= 1;
            for (n, _) in lengths.iter().enumerate().filter(|l| *l.1 == length) {
                codes[n] = next.reverse_bits() >> (32 - u32::from(length));
                next += 1;
            }
        }
        Self { lengths, codes }
    }

    fn put(&self, bits: &mut Bits, n: usize) {
        bits.put(self.codes[n], self.lengths[n].into());
    }
}

/// How long each code is: the two rarest are merged, over and over.
fn depths(counts: &[u32]) -> Vec<u8> {
    use std::cmp::Reverse;
    let used = |n: &usize| counts[*n] > 0;
    let mut heap: std::collections::BinaryHeap<_> =
        (0..counts.len()).filter(used).map(|n| Reverse((u64::from(counts[n]), n))).collect();
    let mut parents = vec![usize::MAX; counts.len()];
    while heap.len() > 1 {
        let (Some(Reverse(a)), Some(Reverse(b))) = (heap.pop(), heap.pop()) else { break };
        let node = parents.len();
        parents.push(usize::MAX);
        (parents[a.1], parents[b.1]) = (node, node);
        heap.push(Reverse((a.0 + b.0, node)));
    }
    let mut deep = vec![0u8; parents.len()];
    for n in (0..parents.len()).rev() {
        if parents[n] != usize::MAX {
            deep[n] = deep[parents[n]].saturating_add(1);
        }
    }
    deep.truncate(counts.len());
    deep
}
