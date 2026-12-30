//! FLAC (RFC 9639). A packet is a frame, as in Matroska.
use super::aac::Speaker::{self, *};
use super::bits::Bits;
use super::{layout, md5::Md5, mp2::Format};

/// What applies to the whole stream, when the frame does not say otherwise.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct StreamInfo {
    pub rate: u32,
    pub channels: usize,
    pub bits: u32,
    /// Number of samples per channel, zero when it is unknown.
    pub length: u64,
    /// Each frame has this many samples per channel, or at most this many when it varies.
    pub block: usize,
    pub md5: [u8; 16],
}

pub struct Frame {
    pub format: Format,
    pub bits: u32,
    pub speakers: Vec<Speaker>,
    /// The channels interleaved, in `bits` bits.
    pub samples: Vec<i32>,
    /// Broken: the right number of samples, but silent.
    pub damaged: bool,
}

pub(crate) struct Header {
    pub format: Format,
    pub block: usize,
    /// The number of the first sample.
    pub start: u64,
    /// 8, 9 and 10 are two channels where one is the difference.
    assignment: u32,
    pub bits: u32,
    /// Where the subframes start.
    body: usize,
}

pub struct Decoder {
    info: Option<StreamInfo>,
    speakers: Option<Vec<Speaker>>,
    /// Computes the sum over all audio, if someone wants to know whether it is intact.
    sum: Option<Md5>,
    pub damaged: u64,
}

impl Decoder {
    /// `private` is the header of the file, with or without "fLaC" first.
    pub fn new(private: &[u8]) -> Self {
        let mut decoder = Self { info: None, speakers: None, sum: None, damaged: 0 };
        let mut rest = private.strip_prefix(b"fLaC").unwrap_or(private);
        while let [kind, a, b, c, after @ ..] = rest {
            let length = usize::from(*a) << 16 | usize::from(*b) << 8 | usize::from(*c);
            let (body, next) = after.split_at_checked(length).unwrap_or((after, &[]));
            match kind & 0x7f {
                0 => decoder.info = stream_info(body).or(decoder.info),
                4 => decoder.speakers = channel_mask(body),
                _ => {}
            }
            rest = next;
        }
        decoder
    }

    pub fn info(&self) -> Option<StreamInfo> {
        self.info
    }

    /// Start computing the sum over all audio. Must be done before the first frame.
    pub fn verify(&mut self) {
        self.sum = Some(Md5::new());
    }

    /// Is all audio exactly what was encoded? No answer if the file does not state the sum.
    pub fn intact(&mut self) -> Option<bool> {
        let wanted = self.info.map(|i| i.md5).filter(|&m| m != [0; 16])?;
        Some(self.sum.take()?.finish() == wanted)
    }

    /// Nothing if the packet does not start like a frame.
    pub fn decode(&mut self, packet: &[u8]) -> Option<Frame> {
        let header = header(self.info, packet)?;
        let samples = decode(&header, packet);
        self.damaged += u64::from(samples.is_none());
        if let (Some(sum), Some(samples)) = (&mut self.sum, &samples) {
            let width = header.bits.div_ceil(8) as usize;
            let bytes: Vec<u8> = samples.iter().flat_map(|v| v.to_le_bytes().into_iter().take(width)).collect();
            sum.push(&bytes);
        }
        let speakers = match &self.speakers {
            Some(speakers) if speakers.len() == header.format.channels => speakers.clone(),
            _ => layout::wave(header.format.channels).to_vec(),
        };
        Some(Frame {
            format: header.format,
            bits: header.bits,
            speakers,
            damaged: samples.is_none(),
            samples: samples.unwrap_or_else(|| vec![0; header.block * header.format.channels]),
        })
    }
}

/// Section 9.1. Sixteen bytes are always enough.
pub(crate) fn header(info: Option<StreamInfo>, d: &[u8]) -> Option<Header> {
    let mut bits = Bits::new(d);
    if bits.take(15) != 0x7ffc {
        return None;
    }
    let variable = bits.flag();
    let (block, rate) = (bits.take(4), bits.take(4));
    let assignment = bits.take(4);
    let depth = bits.take(3);
    let reserved = bits.flag();
    // The number of the frame, written like a character in UTF-8 but longer.
    let first = bits.take(8) as u8;
    let extra = match first.leading_ones() {
        0 => 0,
        n @ 2..=7 => n - 1,
        _ => return None,
    };
    let mut number = u64::from(first & if extra == 0 { 0x7f } else { 0x3f >> extra });
    for _ in 0..extra {
        number = number << 6 | u64::from(bits.take(8) & 0x3f);
    }
    let block = match block {
        0 => return None,
        1 => 192,
        2..=5 => 144 << block,
        6 => bits.take(8) as usize + 1,
        7 => bits.take(16) as usize + 1,
        _ => 1 << block,
    };
    let rate = match rate {
        0 => info?.rate,
        1..=11 => [
            88_200, 176_400, 192_000, 8000, 16_000, 22_050, 24_000, 32_000, 44_100, 48_000, 96_000,
        ][rate as usize - 1],
        12 => bits.take(8) * 1000,
        13 => bits.take(16),
        14 => bits.take(16) * 10,
        _ => return None,
    };
    let sum = bits.take(8);
    let body = bits.at / 8;
    let depth = match depth {
        0 => info?.bits,
        3 => return None,
        _ => [8, 12, 0, 16, 20, 24, 32][depth as usize - 1],
    };
    // With a fixed size it is the frame's number, otherwise the first sample's.
    let start = if variable { number } else { number * info.map_or(block, |i| i.block.max(16)) as u64 };
    let channels = if assignment < 8 { assignment as usize + 1 } else { 2 };
    let fits = !reserved && assignment <= 10 && rate > 0 && (4..=32).contains(&depth) && !bits.overrun();
    if !fits || u32::from(crc8(&d[..body - 1])) != sum {
        return None;
    }
    Some(Header { format: Format { rate, channels }, block, start, assignment, bits: depth, body })
}

fn decode(h: &Header, packet: &[u8]) -> Option<Vec<i32>> {
    let mut bits = Bits::new(packet);
    bits.at = 8 * h.body;
    let mut channels = Vec::with_capacity(h.format.channels);
    for ch in 0..h.format.channels {
        // The difference between two channels needs one more bit.
        let side = matches!((h.assignment, ch), (8 | 10, 1) | (9, 0));
        channels.push(subframe(&mut bits, h.block, h.bits + u32::from(side))?);
    }
    bits.align();
    let end = bits.at / 8;
    if packet.get(end..end + 2)? != crc16(&packet[..end]).to_be_bytes() {
        return None;
    }
    if let [a, b] = &mut channels[..] {
        for (a, b) in a.iter_mut().zip(b) {
            (*a, *b) = match h.assignment {
                8 => (*a, *a - *b),
                9 => (*a + *b, *b),
                10 => {
                    // The middle has lost its last bit, which is the same as in the difference.
                    let middle = *a << 1 | *b & 1;
                    ((middle + *b) >> 1, (middle - *b) >> 1)
                }
                _ => (*a, *b),
            };
        }
    }
    let mut samples = Vec::with_capacity(h.block * channels.len());
    for n in 0..h.block {
        samples.extend(channels.iter().map(|c| c[n] as i32));
    }
    Some(samples)
}

/// At most 33 bits, signed.
fn wide(bits: &mut Bits, count: u32) -> i64 {
    if count <= 32 {
        return bits.signed(count).into();
    }
    i64::from(bits.signed(count - 32)) << 32 | i64::from(bits.take(32))
}

/// Number of zeros before the next one bit. Nothing if they run out.
fn zeros(bits: &mut Bits) -> Option<u32> {
    let mut count = 0;
    loop {
        let next = bits.peek32().leading_zeros();
        count += next;
        if next < 32 {
            bits.skip(next as usize + 1);
            return (!bits.overrun()).then_some(count);
        }
        bits.skip(32);
        if bits.overrun() {
            return None;
        }
    }
}

/// Section 9.2.
fn subframe(bits: &mut Bits, block: usize, depth: u32) -> Option<Vec<i64>> {
    if bits.flag() {
        return None;
    }
    let kind = bits.take(6) as usize;
    // Bits at the end that are always zero.
    let wasted = if bits.flag() { zeros(bits)? + 1 } else { 0 };
    let depth = depth.checked_sub(wasted).filter(|&d| d > 0)?;
    let mut samples = Vec::new();
    match kind {
        0 => {
            let value = wide(bits, depth);
            (!bits.overrun()).then(|| samples.resize(block, value))?;
        }
        1 => {
            if bits.left() < block * depth as usize {
                return None;
            }
            samples.extend((0..block).map(|_| wide(bits, depth)));
        }
        8..=12 | 32.. => {
            let order = if kind < 32 { kind - 8 } else { kind - 31 };
            if order > block || bits.left() < order * depth as usize {
                return None;
            }
            samples.reserve(block);
            samples.extend((0..order).map(|_| wide(bits, depth)));
            let (weights, shift): (Vec<i64>, u32) = if kind < 32 {
                let fixed: &[i64] = [&[][..], &[1], &[2, -1], &[3, -3, 1], &[4, -6, 4, -1]][order];
                (fixed.to_vec(), 0)
            } else {
                let precision = bits.take(4) + 1;
                let shift = bits.signed(5);
                if precision == 16 || shift < 0 {
                    return None;
                }
                ((0..order).map(|_| bits.signed(precision).into()).collect(), shift as u32)
            };
            residual(bits, block, order, &mut samples)?;
            restore(&mut samples, &weights, shift);
        }
        _ => return None,
    }
    if wasted > 0 {
        samples.iter_mut().for_each(|v| *v <<= wasted);
    }
    Some(samples)
}

/// What differs from the prediction, in parts with a code each (9.2.7).
fn residual(bits: &mut Bits, block: usize, order: usize, out: &mut Vec<i64>) -> Option<()> {
    let size = match bits.take(2) {
        0 => 4,
        1 => 5,
        _ => return None,
    };
    let parts = 1usize << bits.take(4);
    let length = block / parts;
    if !block.is_multiple_of(parts) || length < order {
        return None;
    }
    for part in 0..parts {
        let count = if part == 0 { length - order } else { length };
        let parameter = bits.take(size);
        if parameter == (1 << size) - 1 {
            let width = bits.take(5);
            if bits.left() < count * width as usize {
                return None;
            }
            out.extend((0..count).map(|_| i64::from(bits.signed(width))));
            continue;
        }
        for _ in 0..count {
            let next = bits.peek32();
            let high = next.leading_zeros();
            // Almost always everything fits in what has already been read.
            let value = if high + 1 + parameter <= 32 {
                bits.skip((high + 1 + parameter) as usize);
                u64::from(high) << parameter | u64::from(next) << (high + 1) >> (32 - parameter) & ((1 << parameter) - 1)
            } else {
                u64::from(zeros(bits)?) << parameter | u64::from(bits.take(parameter))
            };
            out.push((value >> 1) as i64 ^ -((value & 1) as i64));
        }
        if bits.overrun() {
            return None;
        }
    }
    Some(())
}

fn restore(samples: &mut [i64], weights: &[i64], shift: u32) {
    /// A known number of weights is much faster.
    fn run<const N: usize>(samples: &mut [i64], weights: &[i64], shift: u32) {
        let mut reversed = [0i64; N];
        for (slot, weight) in reversed.iter_mut().zip(weights.iter().rev()) {
            *slot = *weight;
        }
        for at in N..samples.len() {
            let before: &[i64; N] = samples[at - N..].first_chunk().unwrap();
            let guess = before.iter().zip(&reversed).fold(0i64, |s, (a, b)| s.wrapping_add(a.wrapping_mul(*b)));
            samples[at] = samples[at].wrapping_add(guess >> shift);
        }
    }
    macro_rules! orders {
        ($($n:literal)*) => { match weights.len() { $($n => run::<$n>(samples, weights, shift),)* _ => {} } };
    }
    orders!(1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31 32);
}

fn crc8(data: &[u8]) -> u8 {
    data.iter().fold(0, |crc, &byte| {
        (0..8).fold(crc ^ byte, |c, _| if c & 0x80 != 0 { c << 1 ^ 7 } else { c << 1 })
    })
}

/// Zero when the sum at the end of the frame is included and is right.
pub(crate) fn crc16(data: &[u8]) -> u16 {
    const TABLE: [u16; 256] = {
        let mut table = [0; 256];
        let mut n = 0;
        while n < 256 {
            let mut c = (n as u16) << 8;
            let mut bit = 0;
            while bit < 8 {
                c = if c & 0x8000 != 0 { c << 1 ^ 0x8005 } else { c << 1 };
                bit += 1;
            }
            table[n] = c;
            n += 1;
        }
        table
    };
    data.iter().fold(0, |crc, &byte| crc << 8 ^ TABLE[usize::from((crc >> 8) as u8 ^ byte)])
}

/// Section 8.2.
pub(crate) fn stream_info(d: &[u8]) -> Option<StreamInfo> {
    let d: &[u8; 34] = d.first_chunk()?;
    let mut bits = Bits::new(d);
    bits.skip(16);
    let block = bits.take(16) as usize;
    bits.skip(48);
    let (rate, channels, depth) = (bits.take(20), bits.take(3) as usize + 1, bits.take(5) + 1);
    let length = u64::from(bits.take(4)) << 32 | u64::from(bits.take(32));
    Some(StreamInfo { rate, channels, bits: depth, length, block, md5: *d[18..].first_chunk()? })
}

/// A text line can say that the channels are somewhere else (8.6.2).
fn channel_mask(d: &[u8]) -> Option<Vec<Speaker>> {
    const NAME: &str = "WAVEFORMATEXTENSIBLE_CHANNEL_MASK=";
    const ORDER: [Speaker; 11] = [
        FrontLeft, FrontRight, FrontCenter, Lfe, BackLeft, BackRight, FrontLeftOfCenter, FrontRightOfCenter,
        BackCenter, SideLeft, SideRight,
    ];
    let field = |at: usize| -> Option<&[u8]> {
        let length = u32::from_le_bytes(*d.get(at..)?.first_chunk()?) as usize;
        d.get(at + 4..at.checked_add(4)?.checked_add(length)?)
    };
    let mut at = 4 + field(0)?.len();
    let count = u32::from_le_bytes(*d.get(at..)?.first_chunk()?);
    at += 4;
    for _ in 0..count {
        let text = field(at)?;
        at += 4 + text.len();
        let Some((name, value)) = std::str::from_utf8(text).ok().and_then(|t| t.split_at_checked(NAME.len())) else {
            continue;
        };
        if name.eq_ignore_ascii_case(NAME) {
            let mask = u32::from_str_radix(value.trim_start_matches("0x").trim_start_matches("0X"), 16).ok()?;
            let speakers = ORDER.iter().enumerate().filter(|(n, _)| mask >> n & 1 != 0).map(|(_, &s)| s);
            return (mask != 0 && mask >> ORDER.len() == 0).then(|| speakers.collect());
        }
    }
    None
}
