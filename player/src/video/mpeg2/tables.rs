//! The tables in ISO 13818-2, annex B, and the fixed matrices.
use super::bits::{Bits, Window};

/// Looks up a variable-length code word from the nearest 16 bits.
pub struct Vlc<T> {
    table: Vec<(u8, T)>,
    /// Code words of at most `SHORT` bits, kept separately so that they fit in the cache.
    short: Box<[(u8, T); 1 << SHORT]>,
}

const SHORT: u32 = 10;

impl<T: Copy + Default> Vlc<T> {
    pub fn new(codes: impl IntoIterator<Item = (&'static str, T)>) -> Self {
        let mut table = vec![(0, T::default()); 1 << 16];
        for (code, value) in codes {
            let free = 16 - code.len();
            let first = usize::from_str_radix(code, 2).unwrap() << free;
            for slot in &mut table[first..first + (1 << free)] {
                debug_assert_eq!(slot.0, 0, "{code} krockar");
                *slot = (code.len() as u8, value);
            }
        }
        let short = Box::new(std::array::from_fn(|i| {
            let entry = table[i << (16 - SHORT)];
            if u32::from(entry.0) <= SHORT { entry } else { (0, T::default()) }
        }));
        Self { table, short }
    }

    /// The length and value of the code word that `next` starts with. The length is zero when there
    /// is none.
    #[inline(always)]
    pub fn look(&self, next: u16) -> (u32, T) {
        let mut entry = self.short[usize::from(next >> (16 - SHORT))];
        if entry.0 == 0 {
            entry = self.table[usize::from(next)];
        }
        (entry.0.into(), entry.1)
    }

    #[inline]
    pub fn read(&self, bits: &mut Bits) -> Option<T> {
        let (length, value) = self.look(bits.peek(16) as u16);
        bits.skip(length);
        (length != 0).then_some(value)
    }

    /// Like `read`. Sixteen bits must be in the window.
    #[inline(always)]
    pub fn next(&self, bits: &mut Window) -> Option<T> {
        let (length, value) = self.look((bits.bits() >> 48) as u16);
        bits.skip(length);
        (length != 0).then_some(value)
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct MbType {
    pub quant: bool,
    pub forward: bool,
    pub backward: bool,
    pub pattern: bool,
    pub intra: bool,
}

/// `q` new quantization, `f` forward, `b` backward, `p` pattern, `i` intra.
fn mb_types(codes: &'static [(&str, &str)]) -> Vlc<MbType> {
    Vlc::new(codes.iter().map(|&(code, flags)| {
        let has = |c| flags.contains(c);
        let kind = MbType {
            quant: has('q'), forward: has('f'), backward: has('b'), pattern: has('p'), intra: has('i'),
        };
        (code, kind)
    }))
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum Coefficient {
    #[default]
    End,
    Escape,
    /// Zeros before, and the magnitude. The sign follows.
    Value(u8, u8),
}

/// The code words of the coefficients with the sign included, ready to multiply.
///
/// An entry is the length, the zeros before (seven bits and at most 31) and two times the
/// level, with another half step outside intra. What is not a value has `END`, `ESCAPE` or
/// `WRONG` instead of zeros.
pub struct Levels {
    /// Code words of at most eleven bits.
    short: [u32; 1 << 11],
    /// The rest start with seven zeros.
    long: [u32; 1 << 10],
}

pub const END: usize = 64;
pub const ESCAPE: usize = 128;
pub const WRONG: usize = 192;

impl Levels {
    fn new(codes: &Vlc<Coefficient>, intra: bool) -> Self {
        // `next` is 17 bits: the longest code word and the sign.
        let entry = |next: u32| {
            let (length, code) = codes.look((next >> 1) as u16);
            let pack = |length: u32, run: usize, level: i32| length | (run as u32) << 8 | (level as u32) << 16;
            if length == 0 {
                return pack(0, WRONG, 0);
            }
            match code {
                Coefficient::End => pack(length, END, 0),
                Coefficient::Escape => pack(length, ESCAPE, 0),
                Coefficient::Value(run, level) => {
                    let level = 2 * i32::from(level) + i32::from(!intra);
                    pack(length + 1, run.into(), if next >> (16 - length) & 1 != 0 { -level } else { level })
                }
            }
        };
        Self {
            short: std::array::from_fn(|i| {
                let entry = entry((i as u32) << 6);
                if entry & 255 <= 11 { entry } else { (WRONG as u32) << 8 }
            }),
            long: std::array::from_fn(|i| entry(i as u32)),
        }
    }

    /// The length, the zeros before and the level of what `bits` starts with.
    #[inline(always)]
    pub fn look(&self, bits: u64) -> (u32, usize, i32) {
        let mut entry = self.short[(bits >> 53) as usize];
        if entry & 255 == 0 {
            // Anything but seven zeros first is no code word at all.
            entry = self.long.get((bits >> 47) as usize).copied().unwrap_or((WRONG as u32) << 8);
        }
        (entry & 255, (entry >> 8 & 255) as usize, entry as i32 >> 16)
    }
}

pub struct Tables {
    /// 0 is the escape that adds 33.
    pub increment: Vlc<u8>,
    pub types: [Vlc<MbType>; 3],
    pub pattern: Vlc<u8>,
    pub motion: Vlc<u8>,
    pub dc_size: [Vlc<u8>; 2],
    /// Intra with the usual and the other table, and everything else.
    pub intra: [Levels; 2],
    pub inter: Levels,
    pub scans: [[u8; 64]; 2],
}

const INCREMENT: [&str; 34] = [
    "00000001000", "1", "011", "010", "0011", "0010", "00011", "00010", "0000111", "0000110",
    "00001011", "00001010", "00001001", "00001000", "00000111", "00000110", "0000010111",
    "0000010110", "0000010101", "0000010100", "0000010011", "0000010010", "00000100011",
    "00000100010", "00000100001", "00000100000", "00000011111", "00000011110", "00000011101",
    "00000011100", "00000011011", "00000011010", "00000011001", "00000011000",
];

const PATTERN: [&str; 64] = [
    "000000001", "01011", "01001", "001101", "1101", "0010111", "0010011", "00011111",
    "1100", "0010110", "0010010", "00011110", "10011", "00011011", "00010111", "00010011",
    "1011", "0010101", "0010001", "00011101", "10001", "00011001", "00010101", "00010001",
    "001111", "00001111", "00001101", "000000011", "01111", "00001011", "00000111", "000000111",
    "1010", "0010100", "0010000", "00011100", "001110", "00001110", "00001100", "000000010",
    "10000", "00011000", "00010100", "00010000", "01110", "00001010", "00000110", "000000110",
    "10010", "00011010", "00010110", "00010010", "01101", "00001001", "00000101", "000000101",
    "01100", "00001000", "00000100", "000000100", "111", "01010", "01000", "001100",
];

pub const MOTION: [&str; 17] = [
    "1", "01", "001", "0001", "000011", "0000101", "0000100", "0000011", "000001011", "000001010",
    "000001001", "0000010001", "0000010000", "0000001111", "0000001110", "0000001101", "0000001100",
];

const DC_LUMA: [&str; 12] = [
    "100", "00", "01", "101", "110", "1110", "11110", "111110", "1111110", "11111110", "111111110",
    "111111111",
];
const DC_CHROMA: [&str; 12] = [
    "00", "01", "10", "110", "1110", "11110", "111110", "1111110", "11111110", "111111110",
    "1111111110", "1111111111",
];

// The row is the number of zeros before, the column is the magnitude from 1.
const SHORT_ZERO: &[(&str, u8, u8)] = &[
    ("11", 0, 1), ("0100", 0, 2), ("00101", 0, 3), ("0000110", 0, 4), ("00100110", 0, 5),
    ("00100001", 0, 6), ("0000001010", 0, 7), ("000000011101", 0, 8), ("000000011000", 0, 9),
    ("000000010011", 0, 10), ("000000010000", 0, 11), ("0000000011010", 0, 12),
    ("0000000011001", 0, 13), ("0000000011000", 0, 14), ("0000000010111", 0, 15),
    ("011", 1, 1), ("000110", 1, 2), ("00100101", 1, 3), ("0000001100", 1, 4),
    ("000000011011", 1, 5), ("0101", 2, 1), ("0000100", 2, 2), ("0000001011", 2, 3),
    ("000000010100", 2, 4), ("00111", 3, 1), ("00100100", 3, 2), ("00110", 4, 1),
    ("0000001111", 4, 2), ("000111", 5, 1), ("0000001001", 5, 2), ("000101", 6, 1),
    ("000100", 7, 1), ("0000111", 8, 1), ("0000101", 9, 1), ("00100111", 10, 1),
    ("00100011", 11, 1), ("00100010", 12, 1), ("00100000", 13, 1), ("0000001110", 14, 1),
    ("0000001101", 15, 1), ("0000001000", 16, 1),
];
const SHORT_ONE: &[(&str, u8, u8)] = &[
    ("10", 0, 1), ("110", 0, 2), ("0111", 0, 3), ("11100", 0, 4), ("11101", 0, 5), ("000101", 0, 6),
    ("000100", 0, 7), ("1111011", 0, 8), ("1111100", 0, 9), ("00100011", 0, 10),
    ("00100010", 0, 11), ("11111010", 0, 12), ("11111011", 0, 13), ("11111110", 0, 14),
    ("11111111", 0, 15), ("010", 1, 1), ("00110", 1, 2), ("1111001", 1, 3), ("00100111", 1, 4),
    ("00100000", 1, 5), ("00101", 2, 1), ("0000111", 2, 2), ("11111100", 2, 3),
    ("0000001100", 2, 4), ("00111", 3, 1), ("00100110", 3, 2), ("000110", 4, 1),
    ("11111101", 4, 2), ("000111", 5, 1), ("000000100", 5, 2), ("0000110", 6, 1),
    ("0000100", 7, 1), ("0000101", 8, 1), ("1111000", 9, 1), ("1111010", 10, 1),
    ("00100001", 11, 1), ("00100101", 12, 1), ("00100100", 13, 1), ("000000101", 14, 1),
    ("000000111", 15, 1), ("0000001101", 16, 1),
];
/// The same in both tables.
const LONG: &[(&str, u8, u8)] = &[
    ("000000011100", 3, 3), ("000000010010", 4, 3), ("000000011110", 6, 2), ("000000010101", 7, 2),
    ("000000010001", 8, 2), ("000000011111", 17, 1), ("000000011010", 18, 1),
    ("000000011001", 19, 1), ("000000010111", 20, 1), ("000000010110", 21, 1),
    ("0000000010110", 1, 6), ("0000000010101", 1, 7), ("0000000010100", 2, 5),
    ("0000000010011", 3, 4), ("0000000010010", 5, 3), ("0000000010001", 9, 2),
    ("0000000010000", 10, 2), ("0000000011111", 22, 1), ("0000000011110", 23, 1),
    ("0000000011101", 24, 1), ("0000000011100", 25, 1), ("0000000011011", 26, 1),
    ("00000000011111", 0, 16), ("00000000011110", 0, 17), ("00000000011101", 0, 18),
    ("00000000011100", 0, 19), ("00000000011011", 0, 20), ("00000000011010", 0, 21),
    ("00000000011001", 0, 22), ("00000000011000", 0, 23), ("00000000010111", 0, 24),
    ("00000000010110", 0, 25), ("00000000010101", 0, 26), ("00000000010100", 0, 27),
    ("00000000010011", 0, 28), ("00000000010010", 0, 29), ("00000000010001", 0, 30),
    ("00000000010000", 0, 31), ("000000000011000", 0, 32), ("000000000010111", 0, 33),
    ("000000000010110", 0, 34), ("000000000010101", 0, 35), ("000000000010100", 0, 36),
    ("000000000010011", 0, 37), ("000000000010010", 0, 38), ("000000000010001", 0, 39),
    ("000000000010000", 0, 40), ("000000000011111", 1, 8), ("000000000011110", 1, 9),
    ("000000000011101", 1, 10), ("000000000011100", 1, 11), ("000000000011011", 1, 12),
    ("000000000011010", 1, 13), ("000000000011001", 1, 14), ("0000000000010011", 1, 15),
    ("0000000000010010", 1, 16), ("0000000000010001", 1, 17), ("0000000000010000", 1, 18),
    ("0000000000010100", 6, 3), ("0000000000011010", 11, 2), ("0000000000011001", 12, 2),
    ("0000000000011000", 13, 2), ("0000000000010111", 14, 2), ("0000000000010110", 15, 2),
    ("0000000000010101", 16, 2), ("0000000000011111", 27, 1), ("0000000000011110", 28, 1),
    ("0000000000011101", 29, 1), ("0000000000011100", 30, 1), ("0000000000011011", 31, 1),
];

pub const ALTERNATE: [u8; 64] = [
    0, 8, 16, 24, 1, 9, 2, 10, 17, 25, 32, 40, 48, 56, 57, 49, 41, 33, 26, 18, 3, 11, 4, 12, 19, 27,
    34, 42, 50, 58, 35, 43, 51, 59, 20, 28, 5, 13, 6, 14, 21, 29, 36, 44, 52, 60, 37, 45, 53, 61,
    22, 30, 7, 15, 23, 31, 38, 46, 54, 62, 39, 47, 55, 63,
];

pub const INTRA_MATRIX: [u8; 64] = [
    8, 16, 19, 22, 26, 27, 29, 34, 16, 16, 22, 24, 27, 29, 34, 37, 19, 22, 26, 27, 29, 34, 34, 38,
    22, 22, 26, 27, 29, 34, 37, 40, 22, 26, 27, 29, 32, 35, 40, 48, 26, 27, 29, 32, 35, 40, 48, 58,
    26, 27, 29, 34, 38, 46, 56, 69, 27, 29, 35, 38, 46, 56, 69, 83,
];

pub const NON_LINEAR: [i32; 32] = [
    0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20, 22, 24, 28, 32, 36, 40, 44, 48, 52, 56, 64,
    72, 80, 88, 96, 104, 112,
];

pub fn zigzag() -> [u8; 64] {
    let mut order: Vec<u8> = (0..64).collect();
    order.sort_by_key(|&i| {
        let (x, y) = (i % 8, i / 8);
        (x + y, if (x + y) % 2 == 0 { x } else { y })
    });
    order.try_into().unwrap()
}

impl Tables {
    pub fn new() -> Self {
        let numbered = |codes: &'static [&'static str]| {
            Vlc::new(codes.iter().enumerate().map(|(i, &code)| (code, i as u8)))
        };
        let coefficients = |end, short: &'static [(&'static str, u8, u8)]| {
            let values = short.iter().chain(LONG).map(|&(c, run, level)| (c, Coefficient::Value(run, level)));
            Vlc::new([(end, Coefficient::End), ("000001", Coefficient::Escape)].into_iter().chain(values))
        };
        let coefficients = [coefficients("10", SHORT_ZERO), coefficients("0110", SHORT_ONE)];
        Self {
            increment: numbered(&INCREMENT),
            types: [
                mb_types(&[("1", "i"), ("01", "iq")]),
                mb_types(&[
                    ("1", "fp"), ("01", "p"), ("001", "f"), ("00011", "i"), ("00010", "fpq"),
                    ("00001", "pq"), ("000001", "iq"),
                ]),
                mb_types(&[
                    ("10", "fb"), ("11", "fbp"), ("010", "b"), ("011", "bp"), ("0010", "f"),
                    ("0011", "fp"), ("00011", "i"), ("00010", "fbpq"), ("000011", "fpq"),
                    ("000010", "bpq"), ("000001", "iq"),
                ]),
            ],
            pattern: numbered(&PATTERN),
            motion: numbered(&MOTION),
            dc_size: [numbered(&DC_LUMA), numbered(&DC_CHROMA)],
            intra: [0, 1].map(|i| Levels::new(&coefficients[i], true)),
            inter: Levels::new(&coefficients[0], false),
            scans: [zigzag(), ALTERNATE],
        }
    }
}

#[cfg(test)]
mod prov {
    use super::*;

    #[test]
    fn styrkorna_ar_kodorden() {
        let tables = Tables::new();
        for (levels, short, end, extra) in [
            (&tables.intra[0], SHORT_ZERO, "10", 0),
            (&tables.intra[1], SHORT_ONE, "0110", 0),
            (&tables.inter, SHORT_ZERO, "10", 1),
        ] {
            let top = |code: &str, rest: u64| u64::from_str_radix(code, 2).unwrap() << (64 - code.len()) | rest >> code.len();
            for rest in [0, u64::MAX, 0x1234_5678_9abc_def0] {
                for &(code, run, level) in short.iter().chain(LONG) {
                    let (level, length) = (2 * i32::from(level) + extra, code.len() as u32 + 1);
                    assert_eq!(levels.look(top(&format!("{code}0"), rest)), (length, run.into(), level), "{code}");
                    assert_eq!(levels.look(top(&format!("{code}1"), rest)), (length, run.into(), -level), "{code}");
                }
                assert_eq!(levels.look(top(end, rest)), (end.len() as u32, END, 0));
                assert_eq!(levels.look(top("000001", rest)), (6, ESCAPE, 0));
                assert_eq!(levels.look(top("000000000000", rest & 0x0fff_ffff_ffff_ffff)).1, WRONG);
            }
        }
    }
}
