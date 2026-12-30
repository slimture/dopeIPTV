//! Codewords of varying length, and the coefficients built from them.
use super::tables::{self, Codes};
use crate::video::mpeg2::bits::Bits;
use std::sync::LazyLock;

/// This many bits are looked up directly. Longer codewords are rare, and are searched for.
const DIRECT: u32 = 11;

/// The codewords in a table. The value is the place in it.
pub struct Vlc {
    /// The length, zero when the codeword is longer or does not exist, and the value.
    direct: Vec<(u8, u16)>,
    /// The long ones, in order: the codeword shifted to the left, the length and the value.
    long: Vec<(u32, u8, u16)>,
}

impl Vlc {
    pub fn new(codes: &Codes) -> Self {
        let mut this = Self { direct: vec![(0, 0); 1 << DIRECT], long: Vec::new() };
        for (value, &(code, length)) in codes.iter().enumerate() {
            if u32::from(length) <= DIRECT {
                let free = DIRECT - u32::from(length);
                let first = (code << free) as usize;
                this.direct[first..first + (1 << free)].fill((length, value as u16));
            } else {
                this.long.push((code << (32 - u32::from(length)), length, value as u16));
            }
        }
        this.long.sort_unstable();
        this
    }

    /// The codewords written as text, for the small tables.
    pub fn text(codes: &str) -> Self {
        let codes: Vec<_> = codes.split_whitespace().map(|c| (u32::from_str_radix(c, 2).unwrap(), c.len() as u8)).collect();
        Self::new(&codes)
    }

    #[inline]
    pub fn read(&self, bits: &mut Bits) -> Option<usize> {
        let (length, value) = self.direct[bits.peek(DIRECT) as usize];
        if length > 0 {
            bits.skip(length.into());
            return Some(value.into());
        }
        let next = bits.peek(32);
        let &(code, length, value) = self.long.get(self.long.partition_point(|l| l.0 <= next).checked_sub(1)?)?;
        if (next ^ code) >> (32 - u32::from(length)) != 0 {
            return None;
        }
        bits.skip(length.into());
        Some(value.into())
    }
}

/// For headers, where there is no hurry.
pub fn short<T: Copy>(bits: &mut Bits, codes: &[(&str, T)]) -> Option<T> {
    codes.iter().find(|(code, _)| bits.peek(code.len() as u32) == code.bytes().fold(0, |v, b| v << 1 | u32::from(b == b'1'))).map(|&(code, value)| {
        bits.skip(code.len() as u32);
        value
    })
}

/// Zeros before, the signed value, and whether it is the block's last.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Coefficient {
    pub run: u8,
    pub level: i16,
    pub last: bool,
}

/// How long the largest values are, given the first time one comes.
#[derive(Clone, Copy, Default)]
pub struct Sizes {
    /// The quantization is low or varies, so the values can be larger.
    pub wide: bool,
    /// A length that is zero is followed by this many more bits.
    more: u32,
    known: Option<(u32, u32)>,
}

impl Sizes {
    pub fn new(wide: bool) -> Self {
        Self { wide, more: 2, known: None }
    }

    /// In WMV7.
    pub fn old(wide: bool) -> Self {
        Self { more: 1, ..Self::new(wide) }
    }

    /// Tables 59 to 61.
    pub fn read(&mut self, bits: &mut Bits) -> Option<(u32, u32)> {
        if self.known.is_none() {
            let level = if self.wide {
                match bits.take(3) {
                    0 => 8 + bits.take(self.more),
                    n => n,
                }
            } else {
                (2..8).find(|_| bits.flag()).unwrap_or(8)
            };
            self.known = Some((level, 3 + bits.take(2)));
        }
        self.known
    }
}

pub struct Coefficients {
    vlc: Vlc,
    values: Vec<Coefficient>,
    /// The largest value for each number of zeros, and vice versa.
    levels: [[u8; 64]; 2],
    runs: [[u8; 64]; 2],
}

impl Coefficients {
    fn new(set: &tables::Set) -> Self {
        let mut this = Self { vlc: Vlc::new(set.codes), values: Vec::new(), levels: [[0; 64]; 2], runs: [[0; 64]; 2] };
        for (last, pairs) in [set.inside, set.last].into_iter().enumerate() {
            for &(run, level) in pairs {
                this.values.push(Coefficient { run, level: level.into(), last: last == 1 });
                let (most_level, most_run) = (&mut this.levels[last][usize::from(run)], &mut this.runs[last][usize::from(level)]);
                (*most_level, *most_run) = (level.max(*most_level), run.max(*most_run));
            }
        }
        this
    }

    /// 8.1.3.4: what is too large for the table is added in three ways.
    #[inline]
    pub fn read(&self, bits: &mut Bits, sizes: &mut Sizes) -> Option<Coefficient> {
        self.with(bits, 1, |bits| {
            let last = bits.flag();
            let (level, run) = sizes.read(bits)?;
            let run = bits.take(run) as u8;
            let negative = bits.flag();
            let level = bits.take(level) as i16;
            Some(Coefficient { run, level: if negative { -level } else { level }, last })
        })
    }

    /// Like `with`, but what is not in the table is always written out separately.
    pub fn bare(&self, bits: &mut Bits, whole: impl FnOnce(&mut Bits) -> Option<Coefficient>) -> Option<Coefficient> {
        let Some(&value) = self.values.get(self.vlc.read(bits)?) else { return whole(bits) };
        Some(Coefficient { level: if bits.flag() { -value.level } else { value.level }, ..value })
    }

    /// The way they are also read in Microsoft's older formats. `more` is how much
    /// longer than the longest run of zeros the second way reaches, and
    /// `whole` reads the third, where everything is written out.
    #[inline(always)]
    pub fn with(&self, bits: &mut Bits, more: u8, whole: impl FnOnce(&mut Bits) -> Option<Coefficient>) -> Option<Coefficient> {
        let signed = |bits: &mut Bits, c: Coefficient| Coefficient { level: if bits.flag() { -c.level } else { c.level }, ..c };
        let first = self.vlc.read(bits)?;
        if let Some(&value) = self.values.get(first) {
            return Some(signed(bits, value));
        }
        if bits.flag() {
            let mut value = *self.values.get(self.vlc.read(bits)?)?;
            value.level += i16::from(self.levels[usize::from(value.last)][usize::from(value.run)]);
            return Some(signed(bits, value));
        }
        if bits.flag() {
            let mut value = *self.values.get(self.vlc.read(bits)?)?;
            value.run += self.runs[usize::from(value.last)][value.level as usize] + more;
            return Some(signed(bits, value));
        }
        whole(bits)
    }
}

/// How a block is split: in one, in two vertically, in two horizontally or in
/// four. And which of the parts have something: the first in the lowest bit.
pub type Split = (u32, u8);

/// In the order the codewords are below, eight for each.
pub const SPLITS: [Split; 8] = [(0, 1), (1, 2), (1, 1), (1, 3), (2, 2), (2, 1), (2, 3), (3, 0)];

// Tables 54 to 56: first those that apply only to the first block.
const TTMB: [&str; 3] = [
    "11 101110 1011111 00 10110 10101 01 100 10100 1011110001 101111001 101111011 101111000000 101111000001 10111100001 101111010",
    "110 0110 0011 0111 1111 1110 000 010 10 0010100 0010001 001011 001001 00100001 0010101 00100000",
    "110 000 1110 00101 010 011 0011 1111 10 0010000001 00100001 001001 00100000001 001000001 0010001 00100000000",
];
// Tables 62 to 64.
const TTBLK: [&str; 3] =
    ["11 10001 10000 00 10010 10011 01 101", "11 1000 1001 011 000 001 101 010", "01 100 1011 1010 110 111 000 001"];
// Tables 65 to 67: one to fifteen, where the first part is the highest bit.
const QUARTERS: [&str; 3] = [
    "01110 01100 00111 01011 01001 011010 0010 01010 011011 01000 0000 00110 0001 01111 1",
    "1110 000 1000 1111 1010 00100 10111 1101 00101 1001 11001 0011 11000 10110 01",
    "101 110 0010 010 1000 00000 11100 011 00001 0011 11101 0001 10011 10010 1111",
];

/// Which of the three applies, by the picture's quantization.
pub fn rate(quant: u32) -> usize {
    usize::from(quant > 4) + usize::from(quant > 12)
}

pub static TABLES: LazyLock<Tables> = LazyLock::new(Tables::new);

pub struct Tables {
    /// Low and high motion, medium and high quality; intra and inter of each.
    pub coefficients: [[Coefficients; 2]; 4],
    pub dc: [Vlc; 4],
    pub pattern_i: Vlc,
    pub pattern_p: [Vlc; 4],
    pub vectors: [Vlc; 4],
    pub macroblock_split: [Vlc; 3],
    pub block_split: [Vlc; 3],
    quarters: [Vlc; 3],
    pub woven: Woven,
}

/// What only interlaced pictures have.
pub struct Woven {
    pub four: [Vlc; 4],
    pub two: [Vlc; 4],
    pub pattern: [Vlc; 8],
    /// When the field fetches from one other, and when it fetches from two.
    pub vectors_one: [Vlc; 4],
    pub vectors_two: [Vlc; 8],
    /// The macroblock types in fields: at most one motion, and at most four.
    pub modes: [[Vlc; 8]; 2],
    /// And in frames: at most two, and at most four.
    pub frame_modes: [[Vlc; 4]; 2],
}

impl Tables {
    fn new() -> Self {
        Self {
            coefficients: std::array::from_fn(|n| std::array::from_fn(|k| Coefficients::new(&tables::SETS[n][k]))),
            dc: tables::DC.map(Vlc::new),
            pattern_i: Vlc::new(tables::PATTERN_I),
            pattern_p: tables::PATTERN_P.map(Vlc::new),
            vectors: tables::VECTORS.map(Vlc::new),
            macroblock_split: TTMB.map(Vlc::text),
            block_split: TTBLK.map(Vlc::text),
            quarters: QUARTERS.map(Vlc::text),
            woven: Woven {
                four: tables::MOVED_FOUR.map(Vlc::new),
                two: tables::MOVED_TWO.map(Vlc::new),
                pattern: tables::PATTERN_WOVEN.map(Vlc::new),
                vectors_one: tables::VECTORS_ONE.map(Vlc::new),
                vectors_two: tables::VECTORS_TWO.map(Vlc::new),
                modes: [tables::MODES_ONE.map(Vlc::new), tables::MODES_MIXED.map(Vlc::new)],
                frame_modes: [tables::MODES_TWO.map(Vlc::new), tables::MODES_FOUR.map(Vlc::new)],
            },
        }
    }

    /// Which parts have something, when it is given separately (tables 65 to 68).
    pub fn parts(&self, bits: &mut Bits, kind: u32, rate: usize) -> Option<u8> {
        match kind {
            0 => Some(1),
            3 => self.quarters[rate].read(bits).map(|n| ((n as u8 + 1) << 4).reverse_bits()),
            _ if !bits.flag() => Some(3),
            _ => Some(if bits.flag() { 1 } else { 2 }),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn de_sma_tabellerna_ar_hela() {
        for codes in TTMB.iter().chain(&TTBLK).chain(&QUARTERS) {
            let sum: f64 = codes.split_whitespace().map(|c| 0.5f64.powi(c.len() as i32)).sum();
            assert_eq!(sum, 1.0, "{codes}");
        }
    }
}
