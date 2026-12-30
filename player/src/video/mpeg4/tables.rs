//! The tables in ISO 14496-2, annex B, and the fixed matrices.
use crate::video::mpeg2::bits::Bits;
use crate::video::mpeg2::tables::{ALTERNATE, MOTION, Vlc, zigzag};
use std::sync::LazyLock;

pub static TABLES: LazyLock<Tables> = LazyLock::new(Tables::new);

/// The macroblock type, in the order the standard counts them.
pub const INTER_QUANT: u8 = 1;
pub const FOUR: u8 = 2;
pub const INTRA: u8 = 3;
pub const INTRA_QUANT: u8 = 4;
/// Stuffing without content.
pub const STUFFING: u8 = 5;

const COLOUR_I: &[(&str, (u8, u8))] = &[
    ("1", (3, 0)), ("001", (3, 1)), ("010", (3, 2)), ("011", (3, 3)), ("0001", (4, 0)), ("000001", (4, 1)), ("000010", (4, 2)),
    ("000011", (4, 3)), ("000000001", (STUFFING, 0)),
];
const COLOUR_P: &[(&str, (u8, u8))] = &[
    ("1", (0, 0)), ("0011", (0, 1)), ("0010", (0, 2)), ("000101", (0, 3)), ("011", (1, 0)), ("0000111", (1, 1)), ("0000110", (1, 2)),
    ("000000101", (1, 3)), ("010", (2, 0)), ("0000101", (2, 1)), ("0000100", (2, 2)), ("00000101", (2, 3)), ("00011", (3, 0)),
    ("00000100", (3, 1)), ("00000011", (3, 2)), ("0000011", (3, 3)), ("000100", (4, 0)), ("000000100", (4, 1)), ("000000011", (4, 2)),
    ("000000010", (4, 3)), ("000000001", (STUFFING, 0)),
];

/// Which of the four luma blocks have something, in intra.
const LIGHT: [&str; 16] = [
    "0011", "00101", "00100", "1001", "00011", "0111", "000010", "1011", "00010", "000011", "0101", "1010", "0100", "1000", "0110", "11",
];

/// After the first seventeen, which are as in MPEG-2.
const MORE_MOTION: [&str; 16] = [
    "0000001011", "0000001010", "0000001001", "0000001000", "0000000111", "0000000110", "0000000101", "0000000100", "00000000111",
    "00000000110", "00000000101", "00000000100", "00000000011", "00000000010", "000000000011", "000000000010",
];

pub const DC_LUMA: [&str; 13] = [
    "011", "11", "10", "010", "001", "0001", "00001", "000001", "0000001", "00000001", "000000001", "0000000001", "00000000001",
];
pub const DC_CHROMA: [&str; 13] = [
    "11", "10", "01", "001", "0001", "00001", "000001", "0000001", "00000001", "000000001", "0000000001", "00000000001", "000000000001",
];

const SPRITE: [&str; 15] = [
    "00", "010", "011", "100", "101", "110", "1110", "11110", "111110", "1111110", "11111110", "111111110", "1111111110", "11111111110",
    "111111111110",
];

// One row per number of zeros before, and in it the magnitudes from 1. LAST applies to the
// last value in the block.
const INTER_FIRST: &[&str] = &[
    "10 1111 010101 0010111 00011111 000100101 000100100 0000100001 0000100000 00000000111 00000000110 00000100000",
    "110 010100 00011110 0000001111 00000100001 000001010000", "1110 00011101 0000001110 000001010001",
    "01101 000100011 0000001101", "01100 000100010 000001010010", "01011 0000001100 000001010011",
    "010011 0000001011 000001010100", "010010 0000001010", "010001 0000001001", "010000 0000001000",
    "0010110 000001010101", "0010101", "0010100", "00011100", "00011011", "000100001", "000100000", "000011111",
    "000011110", "000011101", "000011100", "000011011", "000011010", "00000100010", "00000100011", "000001010110",
    "000001010111",
];
const INTER_LAST: &[&str] = &[
    "0111 000011001 00000000101", "001111 00000000100", "001110", "001101", "001100", "0010011", "0010010", "0010001",
    "0010000", "00011010", "00011001", "00011000", "00010111", "00010110", "00010101", "00010100", "00010011",
    "000011000", "000010111", "000010110", "000010101", "000010100", "000010011", "000010010", "000010001",
    "0000000111", "0000000110", "0000000101", "0000000100", "00000100100", "00000100101", "00000100110",
    "00000100111", "000001011000", "000001011001", "000001011010", "000001011011", "000001011100", "000001011101",
    "000001011110", "000001011111",
];
const INTRA_FIRST: &[&str] = &[
   
    "10 110 1111 01101 01100 010101 010011 010010 0010111 00011111 00011110 00011101 000100101 000100100 000100011 000100001 0000100001 0000100000 0000001111 0000001110 00000000111 00000000110 00000100000 00000100001 000001010000 000001010001 000001010010",
    "1110 010100 0010110 00011100 000100000 000011111 0000001101 00000100010 000001010011 000001010101",
    "01011 0010101 000011110 0000001100 000001010110", "010001 00011011 000011101 0000001011",
    "010000 000100010 0000001010", "001101 000011100 0000001000", "0010010 000011011 000001010100",
    "0010100 000011010 000001010111", "00011001 0000001001", "00011000 00000100011", "00010111", "000011001",
    "000011000", "0000000111", "000001011000",
];
const INTRA_LAST: &[&str] = &[
    "0111 001100 00010110 000010111 0000000110 00000000101 00000000100 000001011001", "001111 000010110 0000000101",
    "001110 0000000100", "0010001 00000100100", "0010000 00000100101", "0010011 000001011010",
    "00010101 000001011011", "00010100", "00010011", "00011010", "000010101", "000010100", "000010011", "000010010",
    "000010001", "00000100110", "00000100111", "000001011100", "000001011101", "000001011110", "000001011111",
];
const ESCAPE: &str = "0000011";

const HORIZONTAL: [u8; 64] = [
    0, 1, 2, 3, 8, 9, 16, 17, 10, 11, 4, 5, 6, 7, 15, 14, 13, 12, 19, 18, 24, 25, 32, 33, 26, 27, 20, 21, 22, 23, 28, 29, 30, 31, 34,
    35, 40, 41, 48, 49, 42, 43, 36, 37, 38, 39, 44, 45, 46, 47, 50, 51, 56, 57, 58, 59, 52, 53, 54, 55, 60, 61, 62, 63,
];

pub const INTRA_MATRIX: [u8; 64] = [
    8, 17, 18, 19, 21, 23, 25, 27, 17, 18, 19, 21, 23, 25, 27, 28, 20, 21, 22, 23, 24, 26, 28, 30, 21, 22, 23, 24, 26, 28, 30, 32, 22, 23,
    24, 26, 28, 30, 32, 35, 23, 24, 26, 28, 30, 32, 35, 38, 25, 26, 28, 30, 32, 35, 38, 41, 27, 28, 30, 32, 35, 38, 41, 45,
];
pub const INTER_MATRIX: [u8; 64] = [
    16, 17, 18, 19, 20, 21, 22, 23, 17, 18, 19, 20, 21, 22, 23, 24, 18, 19, 20, 21, 22, 23, 24, 25, 19, 20, 21, 22, 23, 24, 26, 27, 20, 21,
    22, 23, 25, 26, 27, 28, 21, 22, 23, 24, 26, 27, 28, 30, 22, 23, 24, 26, 27, 28, 30, 31, 23, 24, 25, 27, 28, 30, 31, 33,
];

/// Zeros before, the value with sign, and whether it is the last in the block.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Coefficient {
    pub run: u8,
    pub level: i16,
    pub last: bool,
}

/// The coefficients in intra or inter.
pub struct Coefficients {
    /// The length of the code word with the sign, zero when it does not exist.
    table: Vec<(u8, Coefficient)>,
    /// The largest value for each number of zeros, and vice versa.
    levels: [[u8; 64]; 2],
    runs: [[u8; 64]; 2],
}

/// The longest code word with sign, and the number that means that something else follows.
const LONGEST: u32 = 13;
const ESCAPED: u8 = 255;

impl Coefficients {
    fn new(rows: [&[&str]; 2]) -> Self {
        let empty = Coefficient { run: 0, level: 0, last: false };
        let mut this = Self { table: vec![(0, empty); 1 << LONGEST], levels: [[0; 64]; 2], runs: [[0; 64]; 2] };
        for (last, rows) in rows.into_iter().enumerate() {
            for (run, row) in rows.iter().enumerate() {
                for (level, code) in row.split(' ').enumerate() {
                    let level = level + 1;
                    this.levels[last][run] = level as u8;
                    this.runs[last][level] = run as u8;
                    for (sign, level) in [("0", level as i16), ("1", -(level as i16))] {
                        this.fill(&[code, sign].concat(), Coefficient { run: run as u8, level, last: last == 1 });
                    }
                }
            }
        }
        this.fill(ESCAPE, Coefficient { run: ESCAPED, ..empty });
        this
    }

    fn fill(&mut self, code: &str, value: Coefficient) {
        let free = LONGEST as usize - code.len();
        let first = usize::from_str_radix(code, 2).unwrap() << free;
        self.table[first..first + (1 << free)].fill((code.len() as u8, value));
    }

    #[inline]
    fn plain(&self, bits: &mut Bits) -> Option<Coefficient> {
        let (length, value) = self.table[bits.peek(LONGEST) as usize];
        bits.skip(length.into());
        (length > 0).then_some(value)
    }

    /// 7.4.1.3: what is too large for the table is added in three ways.
    #[inline]
    pub fn read(&self, bits: &mut Bits) -> Option<Coefficient> {
        let value = self.plain(bits)?;
        if value.run != ESCAPED {
            return Some(value);
        }
        if !bits.flag() {
            let v = self.plain(bits).filter(|v| v.run != ESCAPED)?;
            let more = i16::from(self.levels[usize::from(v.last)][usize::from(v.run)]);
            return Some(Coefficient { level: v.level + more * v.level.signum(), ..v });
        }
        if !bits.flag() {
            let v = self.plain(bits).filter(|v| v.run != ESCAPED)?;
            let more = self.runs[usize::from(v.last)][usize::from(v.level.unsigned_abs())] + 1;
            return Some(Coefficient { run: v.run + more, ..v });
        }
        let last = bits.flag();
        let run = bits.take(6) as u8;
        bits.skip(1);
        let level = ((bits.take(12) << 20).cast_signed() >> 20) as i16;
        bits.skip(1);
        Some(Coefficient { run, level, last })
    }
}

pub struct Tables {
    /// Type and the two chroma blocks, in pictures without motion and with.
    pub colour: [Vlc<(u8, u8)>; 2],
    pub light: Vlc<u8>,
    pub motion: Vlc<u8>,
    pub dc_size: [Vlc<u8>; 2],
    pub sprite: Vlc<u8>,
    /// Intra and inter.
    pub coefficients: [Coefficients; 2],
    /// Diagonally, along the rows and along the columns.
    pub scans: [[u8; 64]; 3],
}

impl Tables {
    fn new() -> Self {
        let numbered = |codes: &[&'static str]| Vlc::new(codes.iter().enumerate().map(|(i, &code)| (code, i as u8)));
        Self {
            colour: [COLOUR_I, COLOUR_P].map(|codes| Vlc::new(codes.iter().copied())),
            light: numbered(&LIGHT),
            motion: numbered(&[&MOTION[..], &MORE_MOTION].concat()),
            dc_size: [numbered(&DC_LUMA), numbered(&DC_CHROMA)],
            sprite: numbered(&SPRITE),
            coefficients: [Coefficients::new([INTRA_FIRST, INTRA_LAST]), Coefficients::new([INTER_FIRST, INTER_LAST])],
            scans: [zigzag(), HORIZONTAL, ALTERNATE],
        }
    }
}
