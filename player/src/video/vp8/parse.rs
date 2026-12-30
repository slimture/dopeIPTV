//! From data to macroblocks with modes, motion and coefficients.
use super::header::Header;
use super::tables::{AC_QUANT, DC_QUANT, KEY_BLOCK_MODES};
use crate::video::vp9::bits::BoolDecoder;

/// Row and column, in eighths of a pixel. Always even for luma.
pub type Mv = [i16; 2];

pub const DC: u8 = 0;
pub const VERTICAL: u8 = 1;
pub const HORIZONTAL: u8 = 2;
pub const TRUE_MOTION: u8 = 3;
/// Each 4x4 block has its own mode.
pub const BLOCKS: u8 = 4;

/// Modes for 4x4 (11.2).
pub const B_DC: u8 = 0;
pub const B_TM: u8 = 1;
pub const B_VE: u8 = 2;
pub const B_HE: u8 = 3;
pub const B_LD: u8 = 4;
pub const B_RD: u8 = 5;
pub const B_VR: u8 = 6;
pub const B_VL: u8 = 7;
pub const B_HD: u8 = 8;
pub const B_HU: u8 = 9;

/// How a macroblock is split when each part has its own vector.
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub enum Split {
    #[default]
    Whole,
    /// Parts of at least 8x8.
    Large,
    Small,
}

#[derive(Clone, Copy, Default)]
pub struct Macroblock {
    /// 0 is none, then the previous picture, golden and altref.
    pub reference: u8,
    pub luma: u8,
    pub chroma: u8,
    pub split: Split,
    /// The deblocking filter's strength, 0 is no filter.
    pub level: u8,
    /// Also filter the edges inside.
    pub inner: bool,
    /// Blocks with coefficients, one bit each: 16 luma, 4 Cb and 4 Cr.
    pub coded: u32,
    /// Those of them that have only the first one.
    pub flat: u32,
    pub modes: [u8; 16],
    pub mvs: [Mv; 16],
}

impl Macroblock {
    /// The first coefficient of the luma blocks is in a block of its own.
    fn has_second(&self) -> bool {
        if self.reference == 0 { self.luma != BLOCKS } else { self.split == Split::Whole }
    }
}

/// A row of macroblocks.
#[derive(Default)]
pub struct Row {
    pub blocks: Vec<Macroblock>,
    /// Sixteen at a time, for each block that has any, already scaled.
    pub coefs: Vec<[i16; 16]>,
}

const ZIGZAG: [u8; 16] = [0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15];
const BANDS: [u8; 17] = [0, 1, 2, 3, 6, 4, 5, 6, 6, 6, 6, 6, 6, 6, 6, 7, 0];
/// 16.3
const MODE_CONTEXTS: [[u8; 4]; 6] =
    [[7, 1, 1, 143], [14, 18, 14, 107], [135, 64, 57, 68], [60, 56, 128, 65], [159, 134, 128, 34], [234, 188, 128, 28]];
/// 16.4
const SUB_MODES: [[u8; 3]; 5] = [[147, 136, 18], [106, 145, 1], [179, 121, 1], [223, 1, 34], [208, 1, 1]];
/// Which part each block belongs to, for 16x8, 8x16, 8x8 and 4x4.
const PARTS: [[u8; 16]; 4] = [
    [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1],
    [0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1, 1],
    [0, 0, 1, 1, 0, 0, 1, 1, 2, 2, 3, 3, 2, 2, 3, 3],
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
];

/// The quantization for a segment: the first coefficient and the rest, for
/// luma, the second block and chroma (9.6 and 14.1).
type Quant = [[i32; 2]; 3];

fn quant(h: &Header, base: i32) -> Quant {
    let at = |delta: i32| (base + delta).clamp(0, 127) as usize;
    let [y_dc, y2_dc, y2_ac, uv_dc, uv_ac] = h.quant_deltas;
    let (dc, ac) = (|d| i32::from(DC_QUANT[at(d)]), |d| i32::from(AC_QUANT[at(d)]));
    [[dc(y_dc), ac(0)], [2 * dc(y2_dc), (ac(y2_ac) * 155 / 100).max(8)], [dc(uv_dc).min(132), ac(uv_ac)]]
}

pub struct Parser<'a> {
    h: &'a Header,
    /// Modes and motion.
    r: BoolDecoder<'a>,
    parts: Vec<BoolDecoder<'a>>,
    quant: [Quant; 4],
    /// The filter strength per segment.
    levels: [i32; 4],
    /// The previous row and this one, with an empty entry to the left.
    above: Vec<Macroblock>,
    row: Vec<Macroblock>,
    /// Which blocks had coefficients: 4 luma, 2 Cb, 2 Cr and the second
    /// block, at the bottom and at the far right.
    above_coded: Vec<[u8; 9]>,
}

impl<'a> Parser<'a> {
    pub fn new(h: &'a Header, data: &'a [u8]) -> Self {
        let s = &h.segmentation;
        let pick = |base: i32, value: i32| match (s.enabled, s.absolute) {
            (false, _) => base,
            (true, true) => value,
            (true, false) => base + value,
        };
        let (columns, _) = h.blocks();
        // An empty part is read as zeros, and counts as damaged.
        let part = |range: &std::ops::Range<usize>| BoolDecoder::plain(&data[range.clone()]).unwrap_or_else(|| BoolDecoder::plain(&[0]).expect("one byte"));
        Self {
            r: BoolDecoder::resume(&data[h.first.clone()], h.parked),
            parts: h.parts.iter().map(part).collect(),
            quant: s.quant.map(|q| quant(h, pick(h.quant, q).clamp(0, 127))),
            levels: s.level.map(|l| pick(h.level, l).clamp(0, 63)),
            above: vec![Macroblock::default(); columns + 1],
            row: vec![Macroblock::default(); columns + 1],
            above_coded: vec![[0; 9]; columns],
            h,
        }
    }

    /// Has something been read that did not exist?
    pub fn overrun(&self) -> bool {
        self.r.overrun() || self.parts.iter().any(BoolDecoder::overrun)
    }

    /// The next row. `map` is the segments in the row, changed if the picture says so.
    pub fn row(&mut self, row: usize, map: &mut [u8], mut out: Row) -> Row {
        out.blocks.clear();
        out.coefs.clear();
        std::mem::swap(&mut self.above, &mut self.row);
        self.row[0] = Macroblock::default();
        let mut left_coded = [0; 9];
        let part = row & (self.parts.len() - 1);
        for (column, segment) in map.iter_mut().enumerate() {
            let s = &self.h.segmentation;
            if s.update_map {
                let high = self.r.read(s.probs[0]);
                *segment = 2 * u8::from(high) + u8::from(self.r.read(s.probs[1 + usize::from(high)]));
            }
            let segment = if s.enabled { usize::from(*segment & 3) } else { 0 };
            let skip = self.h.skip.is_some_and(|prob| self.r.read(prob));
            let mut mb = self.modes(row, column);
            let near = (&mut self.above_coded[column], &mut left_coded);
            if skip {
                let count = if mb.has_second() { 9 } else { 8 };
                near.0[..count].fill(0);
                near.1[..count].fill(0);
            } else {
                coefs(&mut self.parts[part], &self.h.probs.coefs, &self.quant[segment], near, &mut mb, &mut out.coefs);
            }
            // Here `inner` tells whether anything was coded.
            mb.inner |= !mb.has_second();
            mb.level = self.level(&mb, self.levels[segment]);
            self.row[column + 1] = mb;
            out.blocks.push(mb);
        }
        out
    }

    /// The filter strength by what the block refers to (9.4).
    fn level(&self, mb: &Macroblock, mut level: i32) -> u8 {
        let d = &self.h.deltas;
        if self.h.level == 0 {
            return 0;
        }
        if d.enabled {
            level += d.refs[usize::from(mb.reference & 3)];
            level += match (mb.reference, mb.split) {
                (0, _) => if mb.luma == BLOCKS { d.modes[0] } else { 0 },
                (_, Split::Whole) => d.modes[if mb.luma == ZERO { 1 } else { 2 }],
                _ => d.modes[3],
            };
        }
        level.clamp(0, 63) as u8
    }

    fn modes(&mut self, row: usize, column: usize) -> Macroblock {
        let mut mb = Macroblock::default();
        let r = &mut self.r;
        if self.h.key {
            // 11.2
            mb.luma = match r.read(145) {
                false => BLOCKS,
                true if !r.read(156) => if r.read(163) { VERTICAL } else { DC },
                true => if r.read(128) { TRUE_MOTION } else { HORIZONTAL },
            };
            if mb.luma == BLOCKS {
                for i in 0..16 {
                    let above = if i < 4 { self.above[column + 1].modes[i + 12] } else { mb.modes[i - 4] };
                    let left = if i % 4 == 0 { self.row[column].modes[i + 3] } else { mb.modes[i - 1] };
                    mb.modes[i] = block_mode(r, &KEY_BLOCK_MODES[usize::from(above)][usize::from(left)]);
                }
            } else {
                mb.modes = [[B_DC, B_VE, B_HE, B_TM][usize::from(mb.luma)]; 16];
            }
            mb.chroma = chroma_mode(r, &[142, 114, 183]);
        } else if r.read(self.h.intra) {
            mb.reference = if !r.read(self.h.last) { 1 } else { 2 + u8::from(r.read(self.h.golden)) };
            self.motion(row, column, &mut mb);
        } else {
            // 16.1
            let probs = &self.h.probs;
            mb.luma = match r.read(probs.luma[0]) {
                false => DC,
                true if !r.read(probs.luma[1]) => if r.read(probs.luma[2]) { HORIZONTAL } else { VERTICAL },
                true => if r.read(probs.luma[3]) { BLOCKS } else { TRUE_MOTION },
            };
            if mb.luma == BLOCKS {
                mb.modes = std::array::from_fn(|_| block_mode(r, &[120, 90, 79, 133, 87, 85, 80, 111, 151]));
            }
            mb.chroma = chroma_mode(r, &probs.chroma);
        }
        mb
    }

    /// 16.2 to 16.4
    fn motion(&mut self, row: usize, column: usize, mb: &mut Macroblock) {
        let (above, left, corner) = (&self.above[column + 1], &self.row[column], &self.above[column]);
        // The surrounding vectors, and how much each one weighs. Slot 0 is
        // for zeros.
        let mut found = [[0i16; 2]; 4];
        let mut weight = [0usize; 4];
        let mut last = 0;
        for (near, worth) in [(above, 2), (left, 2), (corner, 1)] {
            if near.reference == 0 {
                continue;
            }
            let mut mv = near.mvs[15];
            if mv == [0, 0] {
                weight[0] += worth;
                continue;
            }
            let bias = |reference: u8| self.h.sign_bias[usize::from(reference & 3)];
            if bias(near.reference) != bias(mb.reference) {
                mv = mv.map(i16::wrapping_neg);
            }
            if last == 0 || mv != found[last] {
                last += 1;
                found[last] = mv;
            }
            weight[last] += worth;
        }
        if weight[3] > 0 && found[3] == found[1] {
            weight[1] += 1;
        }
        let split = |near: &Macroblock| usize::from(near.split != Split::Whole);
        weight[3] = 2 * (split(above) + split(left)) + split(corner);
        if weight[2] > weight[1] {
            weight.swap(1, 2);
            found.swap(1, 2);
        }
        if weight[1] >= weight[0] {
            found[0] = found[1];
        }
        // At most one macroblock outside the picture.
        let (columns, rows) = self.h.blocks();
        let clamp = |mv: Mv| {
            let one = |v: i16, at: usize, count: usize| {
                let (at, count) = (at as i32, count as i32);
                i32::from(v).clamp(-(at + 1) * 128, (count - at) * 128) as i16
            };
            [one(mv[0], row, rows), one(mv[1], column, columns)]
        };
        let best = clamp(found[0]);
        let r = &mut self.r;
        let probs: [u8; 4] = std::array::from_fn(|i| MODE_CONTEXTS[weight[i].min(5)][i]);
        let probs_mv = &self.h.probs.motion;
        mb.luma = OTHER;
        let mv = if !r.read(probs[0]) {
            mb.luma = ZERO;
            [0, 0]
        } else if !r.read(probs[1]) {
            clamp(found[1])
        } else if !r.read(probs[2]) {
            clamp(found[2])
        } else if !r.read(probs[3]) {
            vector(r, probs_mv, best)
        } else {
            let kind = if !r.read(110) {
                3
            } else if !r.read(111) {
                2
            } else {
                usize::from(r.read(150))
            };
            mb.split = if kind == 3 { Split::Small } else { Split::Large };
            let parts = &PARTS[kind];
            for part in 0..[2, 2, 4, 16][kind] {
                let i = parts.iter().position(|&p| p == part).unwrap_or(0);
                let left = if i % 4 == 0 { left.mvs[i + 3] } else { mb.mvs[i - 1] };
                let above = if i < 4 { above.mvs[i + 12] } else { mb.mvs[i - 4] };
                let context = match (left == above, above == [0, 0], left == [0, 0]) {
                    (true, true, _) => 4,
                    (true, ..) => 3,
                    (_, true, _) => 2,
                    (_, _, true) => 1,
                    _ => 0,
                };
                let probs = &SUB_MODES[context];
                let mv = if !r.read(probs[0]) {
                    left
                } else if !r.read(probs[1]) {
                    above
                } else if !r.read(probs[2]) {
                    [0, 0]
                } else {
                    vector(r, probs_mv, best)
                };
                for (to, _) in mb.mvs.iter_mut().zip(parts).filter(|(_, p)| **p == part) {
                    *to = mv;
                }
            }
            return;
        };
        mb.mvs = [mv; 16];
    }
}

/// Modes for whole blocks with motion, in the same field as the other modes.
const ZERO: u8 = 5;
const OTHER: u8 = 6;

/// bmode_tree in 11.2.
fn block_mode(r: &mut BoolDecoder, p: &[u8; 9]) -> u8 {
    if !r.read(p[0]) {
        B_DC
    } else if !r.read(p[1]) {
        B_TM
    } else if !r.read(p[2]) {
        B_VE
    } else if !r.read(p[3]) {
        if !r.read(p[4]) {
            B_HE
        } else if !r.read(p[5]) {
            B_RD
        } else {
            B_VR
        }
    } else if !r.read(p[6]) {
        B_LD
    } else if !r.read(p[7]) {
        B_VL
    } else if !r.read(p[8]) {
        B_HD
    } else {
        B_HU
    }
}

/// uv_mode_tree in 11.4.
fn chroma_mode(r: &mut BoolDecoder, p: &[u8; 3]) -> u8 {
    if !r.read(p[0]) {
        DC
    } else if !r.read(p[1]) {
        VERTICAL
    } else if !r.read(p[2]) {
        HORIZONTAL
    } else {
        TRUE_MOTION
    }
}

/// A vector, relative to `best` (17.1).
fn vector(r: &mut BoolDecoder, probs: &[[u8; 19]; 2], best: Mv) -> Mv {
    let mut one = |p: &[u8; 19]| {
        let value = if r.read(p[0]) {
            let mut value = 0;
            for i in [0, 1, 2, 9, 8, 7, 6, 5, 4] {
                value |= i16::from(r.read(p[9 + i])) << i;
            }
            // If it is only seven bits long the fourth must be set.
            if value & !15 == 0 || r.read(p[9 + 3]) {
                value |= 8;
            }
            value
        } else {
            // A tree with three levels.
            let high = usize::from(r.read(p[2]));
            let middle = usize::from(r.read(p[3 + 3 * high]));
            let low = usize::from(r.read(p[4 + 3 * high + middle]));
            (4 * high + 2 * middle + low) as i16
        };
        2 * if value != 0 && r.read(p[1]) { -value } else { value }
    };
    let (row, column) = (one(&probs[0]), one(&probs[1]));
    [best[0].wrapping_add(row), best[1].wrapping_add(column)]
}

/// The coefficients in a macroblock (section 13).
fn coefs(
    r: &mut BoolDecoder,
    probs: &[[[[u8; 11]; 3]; 8]; 4],
    quant: &Quant,
    (above, left): (&mut [u8; 9], &mut [u8; 9]),
    mb: &mut Macroblock,
    out: &mut Vec<[i16; 16]>,
) {
    let mut second = [0i16; 16];
    let mut any = false;
    let has_second = mb.has_second();
    let (first, kind) = if has_second { (1, 0) } else { (0, 3) };
    if has_second {
        let end = block(r, &probs[1], usize::from(above[8] + left[8]), 0, &quant[1], &mut second);
        (above[8], left[8]) = (u8::from(end > 0), u8::from(end > 0));
        any = end > 0;
        match end {
            0 => {}
            1 => second = [((i32::from(second[0]) + 3) >> 3) as i16; 16],
            _ => second = walsh(&second),
        }
    }
    for i in 0..24 {
        // The place in `above` and `left`: 4 luma, 2 Cb and 2 Cr.
        let (a, l, kind, first, quant) = match i {
            0..16 => (i % 4, i / 4, kind, first, &quant[0]),
            _ => (4 + (i - 16) / 4 * 2 + i % 2, 4 + (i - 16) / 4 * 2 + i % 4 / 2, 2, 0, &quant[2]),
        };
        let mut coefs = [0; 16];
        let end = block(r, &probs[kind], usize::from(above[a] + left[l]), first, quant, &mut coefs);
        let coded = end > first;
        (above[a], left[l]) = (u8::from(coded), u8::from(coded));
        any |= coded;
        if has_second && i < 16 {
            coefs[0] = second[i];
        }
        if coded || coefs[0] != 0 {
            mb.coded |= 1 << i;
            mb.flat |= u32::from(end <= 1) << i;
            out.push(coefs);
        }
    }
    mb.inner = any;
}

/// A 4x4 block. Tells where it ended: 0 means empty, as does `first`
/// when it begins at one.
#[inline(always)]
fn block(r: &mut BoolDecoder, probs: &[[[u8; 11]; 3]; 8], mut context: usize, first: usize, quant: &[i32; 2], out: &mut [i16; 16]) -> usize {
    let mut at = first;
    let mut p = &probs[usize::from(BANDS[at])][context];
    while at < 16 {
        if !r.read(p[0]) {
            return at;
        }
        while !r.read(p[1]) {
            at += 1;
            if at == 16 {
                return 16;
            }
            p = &probs[usize::from(BANDS[at])][0];
        }
        let value = if !r.read(p[2]) {
            context = 1;
            1
        } else {
            context = 2;
            large(r, p)
        };
        let value = if r.bit() { -value } else { value };
        out[usize::from(ZIGZAG[at])] = (value * quant[usize::from(at > 0)]) as i16;
        at += 1;
        p = &probs[usize::from(BANDS[at])][context];
    }
    16
}

/// Values from two and up (13.2).
fn large(r: &mut BoolDecoder, p: &[u8; 11]) -> i32 {
    let mut extra = |base: i32, probs: &[u8]| base + probs.iter().fold(0, |v, &p| 2 * v + i32::from(r.read(p)));
    if extra(0, &p[3..4]) == 0 {
        if extra(0, &p[4..5]) == 0 { 2 } else { extra(3, &p[5..6]) }
    } else if extra(0, &p[6..7]) == 0 {
        if extra(0, &p[7..8]) == 0 { extra(5, &[159]) } else { extra(7, &[165, 145]) }
    } else if extra(0, &p[8..9]) == 0 {
        if extra(0, &p[9..10]) == 0 { extra(11, &[173, 148, 140]) } else { extra(19, &[176, 155, 140, 135]) }
    } else if extra(0, &p[10..11]) == 0 {
        extra(35, &[180, 157, 141, 134, 130])
    } else {
        extra(67, &[254, 254, 243, 230, 196, 177, 153, 140, 133, 130, 129])
    }
}

/// The first coefficient for each of the luma blocks (14.3).
fn walsh(input: &[i16; 16]) -> [i16; 16] {
    let one = |[a, b, c, d]: [i32; 4]| {
        let (ad, bc, bmc, amd) = (a + d, b + c, b - c, a - d);
        [ad + bc, bmc + amd, ad - bc, amd - bmc]
    };
    let mut middle = [0i32; 16];
    for i in 0..4 {
        let column = one(std::array::from_fn(|j| input[4 * j + i].into()));
        // The intermediate values have sixteen bits.
        (0..4).for_each(|j| middle[4 * j + i] = i32::from(column[j] as i16));
    }
    let mut out = [0; 16];
    for (out, row) in out.chunks_exact_mut(4).zip(middle.chunks_exact(4)) {
        let row = one([row[0], row[1], row[2], row[3]]);
        (0..4).for_each(|j| out[j] = ((row[j] + 3) >> 3) as i16);
    }
    out
}
