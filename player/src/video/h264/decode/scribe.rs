//! For the tests: a source that makes up the macroblocks itself and writes
//! them down, with CAVLC or CABAC, while the decoder goes through the slice as
//! usual. This gives the tests streams that no encoder makes, for example with
//! field pictures, and another decoder gets to say what they should become.
//!
//! Everything chosen here is allowed by the standard: modes that the neighbors
//! permit, motion within the limits in Annex A, and levels that stay
//! within what 8.5 allows on the way through scaling and transform.
use super::cabac::{CODED, CONTEXTS, LAST_FIELD, LAST_FRAME, LEVEL, MOVES, SIG_FIELD, SIG_FRAME};
use super::mb::room8;
use super::picture::{Frame, SliceCtx};
use super::pixel::Pixel;
use super::syntax::{CHROMA_DC, CbpCtx, Hint, Source, UNFLAGGED};
use super::tables::{
    CBP_CHROMA, CBP_LUMA, LAST_8X8, RANGE_LPS, RUN_BEFORE, SIG_8X8_FIELD, SIG_8X8_FRAME, TOKEN_0, TOKEN_2, TOKEN_4, TOKEN_8,
    TOKEN_DC_420, TOKEN_DC_422, TOTAL_ZEROS_1, TOTAL_ZEROS_8, TOTAL_ZEROS_DC_420, TOTAL_ZEROS_DC_422,
};
use crate::video::h264::bits::Res;

/// Randomness that can be repeated (splitmix64).
pub struct Dice(u64);

impl Dice {
    pub fn new(seed: u64) -> Self {
        Self(seed)
    }

    pub fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }

    /// A number from 0 up to, but not including, `limit`.
    fn below(&mut self, limit: u32) -> u32 {
        (((self.next() >> 32) * u64::from(limit)) >> 32) as u32
    }

    fn chance(&mut self, percent: u32) -> bool {
        self.below(100) < percent
    }

    fn flag(&mut self) -> bool {
        self.next() >> 63 != 0
    }

    /// A number from `low` through `high`.
    fn range(&mut self, low: i32, high: i32) -> i32 {
        low + self.below((high - low + 1).max(1) as u32) as i32
    }

    fn pick(&mut self, of: &[u32]) -> u32 {
        of[self.below(of.len() as u32) as usize]
    }

    /// One of the bits set in `mask`.
    fn one_of(&mut self, mask: u32) -> u32 {
        let mut skip = self.below(mask.count_ones().max(1));
        for bit in 0..32 {
            if mask >> bit & 1 != 0 {
                if skip == 0 {
                    return bit;
                }
                skip -= 1;
            }
        }
        0
    }
}

/// Bits in a row, most significant first.
#[derive(Default)]
pub(super) struct Bits {
    pub bytes: Vec<u8>,
    /// Free bits in the last byte.
    free: u32,
}

impl Bits {
    pub fn flag(&mut self, bit: bool) {
        if self.free == 0 {
            self.bytes.push(0);
            self.free = 8;
        }
        self.free -= 1;
        *self.bytes.last_mut().unwrap() |= u8::from(bit) << self.free;
    }

    fn put(&mut self, value: u64, count: u32) {
        for bit in (0..count).rev() {
            self.flag(value >> bit & 1 != 0);
        }
    }

    /// ue(v) (9.1).
    fn ue(&mut self, value: u32) {
        let code = u64::from(value) + 1;
        let length = 64 - code.leading_zeros();
        self.put(0, length - 1);
        self.put(code, length);
    }

    /// se(v) (9.1.1).
    fn se(&mut self, value: i32) {
        let value = i64::from(value);
        self.ue(if value > 0 { 2 * value - 1 } else { -2 * value } as u32);
    }

    /// A codeword from the tables.
    fn code(&mut self, code: &str) {
        for bit in code.bytes() {
            self.flag(bit == b'1');
        }
    }

    fn align(&mut self) {
        self.free = 0;
    }

    /// The number of bits so far.
    pub fn len(&self) -> usize {
        8 * self.bytes.len() - self.free as usize
    }

    /// Removes everything after the first `len` bits.
    fn rewind(&mut self, len: usize) {
        self.bytes.truncate(len.div_ceil(8));
        self.free = (8 * self.bytes.len() - len) as u32;
        if let Some(last) = self.bytes.last_mut() {
            *last &= !((1u16 << self.free) - 1) as u8;
        }
    }
}

/// The arithmetic encoder (9.3.4): what the decoder in cabac.rs does, in the
/// other direction.
#[derive(Clone)]
pub(super) struct Arith {
    /// codILow and codIRange.
    low: u32,
    range: u32,
    /// Bits waiting to find out whether a carry is coming.
    outstanding: u32,
    first: bool,
    pub states: [u8; CONTEXTS],
    /// Bits the decoder fetches for what is coded (9.3.3.2.2 and
    /// 9.3.3.2.3): this is how the size of a macroblock is counted (Annex A.3.1 j).
    pub shifts: usize,
    /// The number of bins, which 7.4.2.10 sets a limit for.
    pub bins: usize,
}

impl Arith {
    /// `table` is 0 for I slices and otherwise cabac_init_idc + 1.
    pub fn new(table: usize, slice_qp: i32) -> Self {
        let states = MOVES.start[table * 52 + slice_qp.clamp(0, 51) as usize];
        Self { low: 0, range: 510, outstanding: 0, first: true, states, shifts: 0, bins: 0 }
    }

    /// Starts over after the samples in an I_PCM block (9.3.1.2).
    fn restart(&mut self) {
        (self.low, self.range, self.outstanding, self.first) = (0, 510, 0, true);
    }

    /// PutBit: the first bit is never written, and waiting bits become
    /// the opposite of the one that came.
    fn put(&mut self, out: &mut Bits, bit: bool) {
        if self.first {
            self.first = false;
        } else {
            out.flag(bit);
        }
        for _ in 0..std::mem::take(&mut self.outstanding) {
            out.flag(!bit);
        }
    }

    /// RenormE.
    fn renorm(&mut self, out: &mut Bits) {
        while self.range < 256 {
            if self.low < 256 {
                self.put(out, false);
            } else if self.low >= 512 {
                self.low -= 512;
                self.put(out, true);
            } else {
                self.low -= 256;
                self.outstanding += 1;
            }
            self.range <<= 1;
            self.low <<= 1;
            self.shifts += 1;
        }
    }

    /// EncodeDecision (9.3.4.2).
    pub fn decide(&mut self, out: &mut Bits, ctx: usize, bit: bool) {
        let state = self.states[ctx];
        let lps = u32::from(RANGE_LPS[usize::from(state >> 1)][(self.range >> 6 & 3) as usize]);
        self.range -= lps;
        if bit != (state & 1 != 0) {
            self.low += self.range;
            self.range = lps;
            self.states[ctx] = MOVES.lps[usize::from(state)];
        } else {
            self.states[ctx] = MOVES.mps[usize::from(state)];
        }
        self.renorm(out);
        self.bins += 1;
    }

    /// EncodeBypass (9.3.4.4).
    pub fn bypass(&mut self, out: &mut Bits, bit: bool) {
        self.low <<= 1;
        if bit {
            self.low += self.range;
        }
        if self.low >= 1024 {
            self.put(out, true);
            self.low -= 1024;
        } else if self.low < 512 {
            self.put(out, false);
        } else {
            self.low -= 512;
            self.outstanding += 1;
        }
        self.shifts += 1;
        self.bins += 1;
    }

    /// EncodeTerminate (9.3.4.5). A one empties the encoder, and the last thing
    /// written is then a one: rbsp_stop_one_bit when the slice is over.
    pub fn terminate(&mut self, out: &mut Bits, bit: bool) {
        self.range -= 2;
        self.bins += 1;
        if !bit {
            self.renorm(out);
            return;
        }
        self.low += self.range;
        // EncodeFlush. The decoder fetches nothing more after a one.
        let shifts = self.shifts;
        self.range = 2;
        self.renorm(out);
        self.shifts = shifts;
        self.put(out, self.low >> 9 & 1 != 0);
        out.flag(self.low >> 8 & 1 != 0);
        out.flag(true);
    }
}

/// How a slice is set up: chances in percent.
struct Mood {
    skip: u32,
    intra: u32,
    pcm: u32,
    direct: u32,
    /// Four 8x8 parts instead of larger ones.
    split: u32,
    field: u32,
    transform8: u32,
    /// The motion becomes as predicted.
    still: u32,
    /// The motion goes to the limit of what is allowed.
    far: u32,
    /// A block becomes empty.
    empty: u32,
    /// A level becomes as large as fits.
    big: u32,
    qp: u32,
    /// coded_block_pattern without luma, or without chroma.
    bare: u32,
}

/// coeff_token for `total` coefficients of which `ones` are trailing ones.
fn token(table: usize, total: usize, ones: usize) -> &'static str {
    let codes: &[(&str, u8, u8)] = match table {
        0 => &TOKEN_0,
        1 => &TOKEN_2,
        2 => &TOKEN_4,
        3 => &TOKEN_8,
        4 => &TOKEN_DC_420,
        _ => &TOKEN_DC_422,
    };
    codes.iter().find(|c| usize::from(c.1) == ones && usize::from(c.2) == total).map_or("", |c| c.0)
}

/// Writes with CAVLC, or with CABAC when `C` is true.
pub struct Scribe<const C: bool> {
    dice: Dice,
    out: Bits,
    /// The encoder that the bits go through with CABAC.
    arith: Arith,
    mood: Mood,
    mbaff: bool,
    chroma: bool,
    /// Chroma is sixteen rows high in the macroblock (4:2:2).
    tall: bool,
    /// Cb and Cr are coded like luma (4:4:4).
    whole: bool,
    /// Write nothing that FFmpeg decodes differently from the standard.
    wary: bool,
    /// I_PCM may occur.
    pcm: bool,
    /// level_prefix above 15 exists only in High and up (9.2.2.1).
    long_levels: bool,
    /// This far, in quarter samples, it is to the other side of the picture.
    reach: [i32; 2],
    /// There is a picture at the first position in the lists the slice has.
    inter: bool,
    /// mb_skip_run so far.
    run: u32,
    last: bool,
    /// Queries about the end of the slice so far: in a picture with pairs two come per
    /// pair with CAVLC, and only the second can be the end.
    ends: u32,
    /// Macroblocks in the slice so far, for the limit in 7.4.2.10.
    mbs: usize,
    around: ([bool; 2], bool, bool, bool),
    /// The macroblock being written is predicted within the picture.
    intra: bool,
    /// It has transform 8x8, and these bits for luma in
    /// coded_block_pattern.
    large: bool,
    luma: u32,
    /// Highest QPY where a level fits in an 8x8 block, within the picture and
    /// between pictures.
    top8: [i32; 2],
    motion: (i32, i32, i32),
    qp: (i32, i32),
    room: i32,
    refs: u32,
    direct: bool,
    /// A macroblock is started. It began at `start`, in bits, and
    /// may become this large: 128 bits more than the same macroblock as I_PCM
    /// (Annex A.3.1 j).
    open: bool,
    start: usize,
    most: usize,
}

impl<const C: bool> Scribe<C> {
    /// `header` is the slice's NAL unit without emulation prevention bytes, where the first
    /// `header_bits` bits are the header that must remain.
    pub fn new<P: Pixel>(seed: u64, wary: bool, frame: &Frame<P>, s: &SliceCtx, header: &[u8], header_bits: usize) -> Self {
        let mut dice = Dice::new(seed);
        let mood = Mood {
            skip: dice.pick(&[0, 10, 30, 70]),
            intra: dice.pick(&[0, 5, 20, 60]),
            pcm: dice.pick(&[0, 0, 3, 15]),
            direct: dice.pick(&[0, 15, 40]),
            split: dice.pick(&[10, 30, 70]),
            field: dice.pick(&[0, 30, 50, 100]),
            transform8: dice.pick(&[0, 50, 100]),
            still: dice.pick(&[10, 40, 80]),
            far: dice.pick(&[0, 3, 15]),
            empty: dice.pick(&[20, 50, 85]),
            big: dice.pick(&[0, 2, 10]),
            qp: dice.pick(&[0, 15, 60]),
            bare: dice.pick(&[5, 30, 70]),
        };
        let mut out = Bits::default();
        for bit in 0..header_bits {
            out.flag(header.get(bit / 8).is_some_and(|byte| byte >> (7 - bit % 8) & 1 != 0));
        }
        // cabac_alignment_one_bit (7.3.4).
        while C && out.free != 0 {
            out.flag(true);
        }
        let g = frame.geometry;
        let lowest = -frame.qp_offset;
        let first = |list: usize| s.lists[list].first().is_some_and(|entry| !entry.missing);
        Self {
            dice,
            out,
            arith: Arith::new(s.cabac_table, s.qp),
            mood,
            mbaff: frame.mbaff,
            chroma: g.sparse(),
            whole: g.chroma == 3,
            tall: g.chroma == 2,
            wary,
            // With more than 8 bits FFmpeg counts I_PCM as the lowest
            // step in the deblocking filter and not as 0 (8.7.2.2), so there
            // only pictures that are not filtered at all can be compared.
            pcm: !wary || g.depth == 8 || frame.picture.slices.iter().all(|slice| slice.header.disable_deblocking_filter_idc == 1),
            long_levels: frame.picture.sps.profile_idc >= 100,
            reach: [64 * g.mbw as i32 + 80, 64 * g.mbh as i32 + 80],
            inter: s.kind == 2 || (first(0) && (s.kind == 0 || first(1))),
            run: 0,
            last: false,
            ends: 0,
            mbs: 0,
            around: ([false; 2], false, false, false),
            intra: false,
            large: false,
            luma: 0,
            top8: [true, false].map(|intra| (lowest..=51).rev().find(|&qp| room8(frame, usize::from(!intra), qp - lowest) > 0).unwrap_or(lowest)),
            motion: (0, 0, 0),
            qp: (0, 0),
            room: 0,
            refs: 1,
            direct: true,
            open: false,
            start: 0,
            most: 128 + usize::from(g.depth) * (256 + if g.chroma == 0 { 0 } else { 2 * g.chroma_width() * g.chroma_height() }),
        }
    }

    /// Only half the column to the left may be used: a field next to
    /// a pair of frame macroblocks where one is inter, with constrained_intra_pred.
    fn half(&self) -> bool {
        self.around.0[0] != self.around.0[1]
    }

    /// Bits so far, the way the size of a macroblock is counted.
    fn spent(&self) -> usize {
        if C { self.arith.shifts } else { self.out.len() }
    }

    /// Bits left of the macroblock when `spare` is set aside for the rest.
    fn left(&self, spare: usize) -> usize {
        (self.start + self.most).saturating_sub(self.spent() + spare)
    }

    /// The macroblock is finished, if one was started.
    fn close(&mut self) {
        if std::mem::take(&mut self.open) {
            assert!(self.spent() - self.start <= self.most, "a macroblock became larger than allowed");
        }
    }

    /// The slice as a NAL unit: what was written, the ending and emulation prevention bytes.
    pub fn finish(mut self) -> Vec<u8> {
        // With CABAC the encoder's last bit is the terminating one.
        if !C {
            self.out.flag(true);
        }
        let mut nal = Vec::with_capacity(self.out.bytes.len() + 16);
        let mut zeros = 0;
        for &byte in &self.out.bytes {
            if zeros >= 2 && byte <= 3 {
                nal.push(3);
                zeros = 0;
            }
            zeros = if byte == 0 { zeros + 1 } else { 0 };
            nal.push(byte);
        }
        if C {
            // Many bins in few bytes must be balanced with cabac_zero_word
            // (7.4.2.10 and 9.3.4.6). The limit applies to the picture; if it is kept in
            // each slice for its macroblocks, it is kept there too.
            let raw = self.most - 128;
            let needed = (3 * (32 * self.arith.bins).saturating_sub(raw * self.mbs)).div_ceil(1024);
            let mut words = needed.saturating_sub(nal.len()).div_ceil(3);
            // And sometimes there are a few even though they are not needed.
            if self.dice.chance(5) {
                words += 1 + self.dice.below(3) as usize;
            }
            // After two zeros comes the emulation prevention byte, also at the end (7.4.1).
            for _ in 0..words {
                nal.extend([0, 0, 3]);
            }
        }
        nal
    }

    /// mb_type among the I types (table 7-11).
    fn intra_type(&mut self) -> u32 {
        if self.dice.chance(self.mood.pcm) && self.pcm {
            return 25;
        }
        if self.dice.flag() {
            return 0;
        }
        // Intra_16x16: vertical, horizontal, DC and plane.
        let (left, top, corner, _) = self.around;
        let left = left[0] && left[1];
        let modes = u32::from(top) | u32::from(left) << 1 | 4 | u32::from(left && top && corner) << 3;
        let colour = if self.chroma { self.dice.below(3) } else { 0 };
        1 + self.dice.one_of(modes) + 4 * colour + 12 * self.dice.below(2)
    }

    /// The size of a level: usually small.
    fn size(&mut self) -> i32 {
        let roll = self.dice.below(100);
        if roll < self.mood.big {
            let bits = 1 + self.dice.below(15);
            1 + (self.dice.next() & ((1 << bits) - 1)) as i32
        } else if roll < 60 {
            1
        } else if roll < 85 {
            2 + self.dice.below(3) as i32
        } else {
            5 + self.dice.below(20) as i32
        }
    }

    /// level_prefix and level_suffix for a level code (9.2.2.1, backwards).
    fn level(&mut self, code: u32, suffix_length: u32) {
        // A level_prefix below 15 reaches this far.
        let plain = if suffix_length == 0 { 14 } else { 15 << suffix_length };
        if code < plain {
            self.out.put(1, (code >> suffix_length) + 1);
            self.out.put(u64::from(code & ((1 << suffix_length) - 1)), suffix_length);
        } else if suffix_length == 0 && code < 30 {
            self.out.put(1, 15);
            self.out.put(u64::from(code - 14), 4);
        } else {
            // level_prefix 15 carries twelve bits, and each step above it one
            // bit more.
            let rest = code - if suffix_length == 0 { 30 } else { plain };
            let extra = (rest + 4096).ilog2() - 12;
            self.out.put(1, 16 + extra);
            self.out.put(u64::from(rest + 4096 - (4096 << extra)), 12 + extra);
        }
    }

    /// A bin with the state `ctx`.
    fn bin(&mut self, ctx: usize, bit: bool) {
        self.arith.decide(&mut self.out, ctx, bit);
    }

    /// A bin without state.
    fn raw(&mut self, bit: bool) {
        self.arith.bypass(&mut self.out, bit);
    }

    /// Unary code as in `Cabac::unary`: `value` ones and then a zero,
    /// except when `max` is reached.
    fn unary(&mut self, first: usize, second: usize, rest: usize, value: u32, max: u32) {
        let mut ctx = first;
        for i in 0..value {
            self.bin(ctx, true);
            ctx = if i == 0 { second } else { rest };
        }
        if value < max {
            self.bin(ctx, false);
        }
    }

    /// Exp-Golomb of order `k` without state (9.3.2.3).
    fn golomb(&mut self, mut k: u32, mut value: u32) {
        while value >= 1 << k {
            self.raw(true);
            value -= 1 << k;
            k += 1;
        }
        self.raw(false);
        for bit in (0..k).rev() {
            self.raw(value >> bit & 1 != 0);
        }
    }

    /// mb_type within the picture (table 9-36), with the states as in
    /// `Cabac::mb_type_intra`.
    fn intra_bins(&mut self, value: u32, first: usize, ctx: [usize; 5]) {
        self.bin(first, value != 0);
        if value == 0 {
            return;
        }
        self.arith.terminate(&mut self.out, value == 25);
        if value == 25 {
            return;
        }
        let (luma, colour, mode) = ((value - 1) / 12, (value - 1) / 4 % 3, (value - 1) % 4);
        self.bin(ctx[0], luma != 0);
        self.bin(ctx[1], colour != 0);
        if colour != 0 {
            self.bin(ctx[2], colour == 2);
        }
        self.bin(ctx[3], mode >> 1 != 0);
        self.bin(ctx[4], mode & 1 != 0);
    }

    /// mb_type (tables 9-36 and 9-37).
    fn type_bins(&mut self, slice: usize, inc: usize, value: u32) {
        match (slice, value) {
            (2, _) => self.intra_bins(value, 3 + inc, [6, 7, 8, 9, 10]),
            (0, 5..) => {
                self.bin(14, true);
                self.intra_bins(value - 5, 17, [18, 19, 19, 20, 20]);
            }
            (0, _) => {
                // 16x16, 16x8, 8x16 and 8x8: 000, 011, 010 and 001.
                let halves = value == 1 || value == 2;
                self.bin(14, false);
                self.bin(15, halves);
                if halves { self.bin(17, value == 1) } else { self.bin(16, value == 3) }
            }
            (_, 0) => self.bin(27 + inc, false),
            (_, 1 | 2) => {
                self.bin(27 + inc, true);
                self.bin(30, false);
                self.bin(32, value == 2);
            }
            _ => {
                self.bin(27 + inc, true);
                self.bin(30, true);
                // Four bits, and for some types a fifth.
                let (bits, more) = match value {
                    3..=10 => (value - 3, None),
                    11 => (14, None),
                    22 => (15, None),
                    12..=21 => (8 | (value - 12) >> 1, Some((value - 12) & 1 != 0)),
                    _ => (13, None),
                };
                self.bin(31, bits >> 3 != 0);
                for bit in (0..3).rev() {
                    self.bin(32, bits >> bit & 1 != 0);
                }
                if let Some(more) = more {
                    self.bin(32, more);
                }
                if value >= 23 {
                    self.intra_bins(value - 23, 32, [33, 34, 34, 35, 35]);
                }
            }
        }
    }

    /// sub_mb_type (tables 9-37 and 9-38).
    fn sub_bins(&mut self, b_slice: bool, value: u32) {
        if !b_slice {
            // 8x8, 8x4, 4x8 and 4x4: 1, 00, 011 and 010.
            self.bin(21, value == 0);
            if value != 0 {
                self.bin(22, value != 1);
                if value != 1 {
                    self.bin(23, value == 2);
                }
            }
            return;
        }
        self.bin(36, value != 0);
        if value == 0 {
            return;
        }
        self.bin(37, value > 2);
        if value <= 2 {
            return self.bin(39, value == 2);
        }
        self.bin(38, value > 6);
        let rest = match value {
            3..=6 => value - 3,
            7..=10 => {
                self.bin(39, false);
                value - 7
            }
            _ => {
                self.bin(39, true);
                return self.bin(39, value == 12);
            }
        };
        self.bin(39, rest >> 1 != 0);
        self.bin(39, rest & 1 != 0);
    }

    /// One component of mvd (UEG3 with uCoff 9), as `Cabac::mvd` reads it.
    fn mvd_bins(&mut self, vertical: bool, sum: u32, delta: i32) {
        let base = if vertical { 47 } else { 40 };
        let size = delta.unsigned_abs();
        let mut ctx = base + if sum < 3 { 0 } else if sum <= 32 { 1 } else { 2 };
        for i in 0..size.min(9) as usize {
            self.bin(ctx, true);
            ctx = (base + 3 + i).min(base + 6);
        }
        if size < 9 {
            self.bin(ctx, false);
        } else {
            self.golomb(3, size - 9);
        }
        if size != 0 {
            self.raw(delta < 0);
        }
    }

    /// A block that has coefficients (7.3.5.3.3): where they are, and
    /// then the levels. Both lists have the last position first.
    fn coefficients(&mut self, cat: usize, max: usize, field: bool, places: &[usize], levels: &[i32]) {
        let (sig, last) = if field { (SIG_FIELD[cat], LAST_FIELD[cat]) } else { (SIG_FRAME[cat], LAST_FRAME[cat]) };
        let mut next = places.len();
        for i in 0..max - 1 {
            let (sig_inc, last_inc) = match cat {
                // Chroma DC: Min(levelListIdx / NumC8x8, 2).
                3 => {
                    let inc = (i / (max / 4)).min(2);
                    (inc, inc)
                }
                5 | 9 | 13 => (usize::from(if field { SIG_8X8_FIELD[i] } else { SIG_8X8_FRAME[i] }), usize::from(LAST_8X8[i])),
                _ => (i, i),
            };
            let here = places[next - 1] == i;
            self.bin(sig + sig_inc, here);
            if here {
                next -= 1;
                self.bin(last + last_inc, next == 0);
                if next == 0 {
                    break;
                }
            }
        }
        let level = LEVEL[cat];
        let most = if cat == 3 { 3 } else { 4 };
        let (mut ones, mut larger) = (0usize, 0usize);
        for &value in levels {
            let size = value.unsigned_abs();
            self.bin(level + if larger != 0 { 0 } else { (1 + ones).min(4) }, size > 1);
            if size > 1 {
                // Up to fourteen ones with state, then Exp-Golomb.
                let ctx = level + 5 + larger.min(most);
                for _ in 0..(size - 2).min(13) {
                    self.bin(ctx, true);
                }
                if size < 15 {
                    self.bin(ctx, false);
                } else {
                    self.golomb(0, size - 15);
                }
                larger += 1;
            } else {
                ones += 1;
            }
            self.raw(value < 0);
        }
    }

    /// A block with CAVLC (9.2). If it costs more than `budget` bits
    /// an empty block is written instead, and the answer is false.
    fn tokens(&mut self, table: usize, max: usize, levels: &[i32], zeros: usize, runs: &[usize], budget: usize) -> bool {
        let total = levels.len();
        let ones = levels.iter().take(3).take_while(|level| level.abs() == 1).count();
        let before = self.out.len();
        self.out.code(token(table, total, ones));
        if total == 0 {
            return true;
        }
        for level in &levels[..ones] {
            self.out.flag(*level < 0);
        }
        let mut suffix_length = u32::from(total > 10 && ones < 3);
        for (i, &level) in levels.iter().enumerate().skip(ones) {
            let mut code = if level > 0 { 2 * level - 2 } else { -2 * level - 1 } as u32;
            // After fewer than three ones the next level cannot be a one.
            if i == ones && ones < 3 {
                code -= 2;
            }
            self.level(code, suffix_length);
            if suffix_length == 0 {
                suffix_length = 1;
            }
            if level.unsigned_abs() > 3 << (suffix_length - 1) && suffix_length < 6 {
                suffix_length += 1;
            }
        }
        // The zeros before and between the levels (9.2.3).
        let mut zeros = zeros;
        if total < max {
            let codes = match table {
                4 => TOTAL_ZEROS_DC_420[total - 1],
                5 => TOTAL_ZEROS_DC_422[total - 1],
                _ if total < 8 => TOTAL_ZEROS_1[total - 1],
                _ => TOTAL_ZEROS_8[total - 8],
            };
            self.out.code(codes[zeros]);
        }
        for &run in &runs[..total - 1] {
            if zeros > 0 {
                self.out.code(RUN_BEFORE[zeros.min(7) - 1][run]);
                zeros -= run;
            }
        }
        if self.out.len() - before > budget {
            self.out.rewind(before);
            self.out.code(token(table, 0, 0));
            return false;
        }
        true
    }
}

impl<const C: bool> Source for Scribe<C> {
    const CABAC: bool = C;
    const WRITES: bool = true;

    fn hint(&mut self, hint: Hint) {
        match hint {
            Hint::Around(left, top, corner, stray) => self.around = (left, top, corner, stray),
            Hint::Motion { predicted, low, high } => self.motion = (predicted, low, high),
            Hint::Qp { now, lowest } => self.qp = (now, lowest),
            Hint::Step(room) => self.room = room,
            Hint::Refs(mask) => self.refs = mask,
            Hint::Direct(fits) => self.direct = fits,
            Hint::Last => self.last = true,
        }
    }

    fn skip(&mut self, b_slice: bool, inc: usize) -> Res<bool> {
        self.close();
        let skip = self.inter && (!b_slice || self.direct) && self.dice.chance(self.mood.skip);
        if C {
            self.bin(if b_slice { 24 } else { 11 } + inc, skip);
        } else if skip {
            self.run += 1;
        } else {
            self.out.ue(self.run);
            self.run = 0;
        }
        Ok(skip)
    }

    fn field(&mut self, inc: usize) -> Res<bool> {
        self.close();
        let field = self.dice.chance(self.mood.field);
        if C { self.bin(70 + inc, field) } else { self.out.flag(field) }
        Ok(field)
    }

    fn end(&mut self) -> Res<bool> {
        self.close();
        self.ends += 1;
        if C {
            // end_of_slice_flag, after each macroblock or pair.
            self.mbs += if self.mbaff { 2 } else { 1 };
            let last = std::mem::take(&mut self.last);
            self.arith.terminate(&mut self.out, last);
            return Ok(last);
        }
        if self.mbaff && self.ends % 2 == 1 {
            return Ok(false);
        }
        let last = std::mem::take(&mut self.last);
        if last && self.run > 0 {
            self.out.ue(self.run);
            self.run = 0;
        }
        Ok(last)
    }

    fn mb_type(&mut self, slice: usize, inc: usize) -> Res<u32> {
        self.close();
        // With half the left edge FFmpeg computes chroma in 4:2:2 in its
        // own way, so nothing within the picture is written there if possible.
        let intra = self.dice.chance(self.mood.intra) && !(self.wary && self.half() && self.tall);
        let value = if slice == 2 || !self.inter || intra {
            [5, 23, 0][slice] + self.intra_type()
        } else if slice == 0 {
            // P_8x8, and P_8x8ref0 which only exists with CAVLC, or one of
            // the three larger ones.
            if !self.dice.chance(self.mood.split) {
                self.dice.below(3)
            } else if C {
                3
            } else {
                3 + self.dice.below(2)
            }
        } else if self.direct && self.dice.chance(self.mood.direct) {
            0
        } else if self.dice.chance(self.mood.split) {
            22
        } else if self.dice.chance(40) {
            1 + self.dice.below(3)
        } else {
            4 + self.dice.below(18)
        };
        self.intra = slice == 2 || value >= [5, 23][slice];
        (self.large, self.luma) = (false, 0);
        (self.open, self.start) = (true, self.spent());
        if C { self.type_bins(slice, inc, value) } else { self.out.ue(value) }
        Ok(value)
    }

    fn sub_type(&mut self, b_slice: bool) -> Res<u32> {
        let value = if !b_slice {
            self.dice.below(4)
        } else if self.direct && self.dice.chance(self.mood.direct) {
            0
        } else {
            1 + self.dice.below(12)
        };
        if C { self.sub_bins(b_slice, value) } else { self.out.ue(value) }
        Ok(value)
    }

    fn transform8(&mut self, inc: usize) -> Res<bool> {
        // The sample diagonally up to the left of row 8 belongs to the upper one in
        // the pair to the left when a field is next to frame macroblocks, and
        // to the lower field when a frame macroblock is next to fields
        // (table 6-4). FFmpeg counts it to the same macroblock as the
        // rows below. Intra_8x8 smooths the edge with that sample, so
        // where the two disagree no Intra_8x8 is written.
        let flag = self.dice.chance(self.mood.transform8) && !(self.wary && self.intra && self.around.3);
        self.large = flag;
        if C { self.bin(399 + inc, flag) } else { self.out.flag(flag) }
        Ok(flag)
    }

    fn intra_mode(&mut self, predicted: u8, allowed: u16) -> Res<u8> {
        let mode = if allowed >> predicted & 1 != 0 && self.dice.chance(35) { predicted } else { self.dice.one_of(u32::from(allowed)) as u8 };
        let rem = mode - u8::from(mode > predicted);
        if C {
            // The three bits come least significant first.
            self.bin(68, mode == predicted);
            for bit in 0..if mode == predicted { 0 } else { 3 } {
                self.bin(69, rem >> bit & 1 != 0);
            }
        } else {
            self.out.flag(mode == predicted);
            if mode != predicted {
                self.out.put(u64::from(rem), 3);
            }
        }
        Ok(mode)
    }

    fn chroma_mode(&mut self, inc: usize, allowed: u8) -> Res<u8> {
        // With half the left edge FFmpeg always computes the mean, even
        // when the stream says straight down (8.3.4.3). That cannot be
        // compared, so only the mean is written.
        let allowed = if self.wary && self.half() { 1 } else { allowed };
        let mode = self.dice.one_of(u32::from(allowed));
        if C { self.unary(64 + inc, 67, 67, mode, 3) } else { self.out.ue(mode) }
        Ok(mode as u8)
    }

    fn ref_idx(&mut self, inc: usize, count: u32) -> Res<u32> {
        let value = if self.refs & 1 != 0 && self.dice.chance(40) { 0 } else { self.dice.one_of(self.refs) };
        if C {
            self.unary(54 + inc, 58, 59, value, 32);
        } else if count == 2 {
            // te(v): an inverted bit when only 0 and 1 exist.
            self.out.flag(value == 0);
        } else {
            self.out.ue(value);
        }
        Ok(value)
    }

    fn mvd(&mut self, vertical: bool, sum: u32) -> Res<i32> {
        let (predicted, low, high) = self.motion;
        let roll = self.dice.below(100);
        let target = if roll < self.mood.still {
            predicted
        } else if roll >= 100 - self.mood.far {
            match self.dice.below(4) {
                0 => low,
                1 => high,
                2 => self.dice.range(low, high),
                _ => {
                    let reach = self.reach[usize::from(vertical)];
                    self.dice.range(-reach, reach)
                }
            }
        } else {
            let span = [2, 8, 40][self.dice.below(3) as usize];
            predicted + self.dice.range(-span, span)
        };
        let mut delta = target.clamp(low, high) - predicted;
        // A long vector must not use up what the macroblock may cost:
        // the rest of the header and empty blocks must also fit.
        if C {
            let before = (self.out.len(), self.arith.clone());
            self.mvd_bins(vertical, sum, delta);
            if delta != 0 && self.left(700) == 0 {
                self.out.rewind(before.0);
                self.arith = before.1;
                delta = 0;
                self.mvd_bins(vertical, sum, 0);
            }
            return Ok(delta);
        }
        if 2 * (2 * delta.unsigned_abs() + 1).ilog2() as usize + 1 > self.left(700) {
            delta = 0;
        }
        self.out.se(delta);
        Ok(delta)
    }

    fn cbp(&mut self, intra: bool, chroma: bool, ctx: &CbpCtx) -> Res<u8> {
        let luma = if self.dice.chance(self.mood.bare) {
            0
        } else if self.dice.chance(30) {
            15
        } else {
            self.dice.below(16)
        };
        let colour = if chroma && !self.dice.chance(self.mood.bare) { 1 + self.dice.below(2) } else { 0 };
        let value = (luma | colour << 4) as u8;
        self.luma = luma;
        if C {
            for block in 0..4 {
                // Within the macroblock a neighbor whose bit is zero counts.
                let a = if block & 1 != 0 { luma >> (block - 1) & 1 == 0 } else { ctx.a[block >> 1] };
                let b = if block & 2 != 0 { luma >> (block - 2) & 1 == 0 } else { ctx.b[block & 1] };
                self.bin(73 + usize::from(a) + 2 * usize::from(b), luma >> block & 1 != 0);
            }
            if chroma {
                self.bin(77 + usize::from(ctx.chroma_a[0]) + 2 * usize::from(ctx.chroma_b[0]), colour != 0);
                if colour != 0 {
                    self.bin(81 + usize::from(ctx.chroma_a[1]) + 2 * usize::from(ctx.chroma_b[1]), colour == 2);
                }
            }
            return Ok(value);
        }
        let table = usize::from(!intra);
        let code = if chroma { CBP_CHROMA[table].iter().position(|&v| v == value) } else { CBP_LUMA[table].iter().position(|&v| v == value) };
        self.out.ue(code.unwrap_or(0) as u32);
        Ok(value)
    }

    fn qp_delta(&mut self, inc: usize) -> Res<i32> {
        let (now, lowest) = self.qp;
        let (half, all) = (26 - lowest / 2, 52 - lowest);
        let mut delta = if !self.dice.chance(self.mood.qp) {
            0
        } else if self.dice.flag() {
            self.dice.range(-3, 3)
        } else {
            // The new value wraps around (7-37), so every target can be reached.
            (self.dice.range(lowest, 51) - now + half).rem_euclid(all) - half
        };
        if !C {
            self.out.se(delta);
            return Ok(delta);
        }
        // An 8x8 block has no coded_block_flag here: if it is included
        // it has at least one level, which must fit at the QP that results.
        let highest = self.top8[usize::from(!self.intra)];
        if self.large && self.luma != 0 && (now + delta - lowest).rem_euclid(all) + lowest > highest {
            delta = (self.dice.range(lowest, highest) - now + half).rem_euclid(all) - half;
        }
        // Table 9-3: 1, -1, 2, -2 and so on.
        let code = if delta > 0 { 2 * delta - 1 } else { -2 * delta } as u32;
        self.unary(60 + inc, 62, 63, code, 256);
        Ok(delta)
    }

    fn pcm(&mut self, bits: u32, out: &mut [i32]) -> Res<()> {
        self.out.align();
        let top = (1u32 << bits) - 1;
        let style = self.dice.below(4);
        let flat = self.dice.below(top + 1);
        for sample in out.iter_mut() {
            let value = match style {
                0 => flat,
                1 => top * self.dice.below(2),
                _ => self.dice.below(top + 1),
            };
            self.out.put(u64::from(value), bits);
            *sample = value as i32;
        }
        // The encoder starts over after the samples (9.3.1.2).
        self.arith.restart();
        Ok(())
    }

    fn block(&mut self, cat: usize, ctx: u32, max: usize, field: bool, mut put: impl FnMut(usize, i32)) -> Res<u8> {
        // With CABAC an 8x8 block has no coded_block_flag outside
        // 4:4:4, so it cannot be empty.
        let flagged = !C || ctx != UNFLAGGED;
        // The levels, the last in the block first (9.2.2).
        let mut levels = [0i32; 64];
        let mut total = 0;
        if !flagged || !self.dice.chance(self.mood.empty) {
            let wanted = 1 + self.dice.below(max as u32).min(self.dice.below(max as u32)) as usize;
            let most = if C || self.long_levels { i32::MAX } else { 2063 };
            while total < wanted && self.room > 0 {
                let size = self.size().min(self.room).min(most);
                self.room -= size;
                levels[total] = if self.dice.flag() { -size } else { size };
                total += 1;
            }
        }
        assert!(flagged || total > 0, "a block that must not be empty has no room");
        // The zeros before and between the levels (9.2.3), and the positions they give.
        let mut zeros = 0;
        let mut runs = [0usize; 64];
        let mut places = [0usize; 64];
        if total > 0 {
            if total < max {
                let spare = (max - total) as u32;
                zeros = self.dice.below(spare + 1).min(self.dice.below(spare + 1)) as usize;
            }
            let mut left = zeros;
            let mut at = total + zeros - 1;
            for i in 0..total {
                places[i] = at;
                if i + 1 == total {
                    break;
                }
                if left > 0 {
                    runs[i] = self.dice.below(left as u32 + 1) as usize;
                    left -= runs[i];
                }
                at -= runs[i] + 1;
            }
        }
        // This is how much the block may cost: the blocks that come after must
        // fit as empty ones, with at most six bits each.
        let budget = self.left(if self.whole { 600 } else { 300 });
        if C {
            let before = (self.out.len(), self.arith.clone(), self.spent());
            let flag = if flagged { CODED[cat] + ctx as usize } else { 0 };
            if flagged {
                self.bin(flag, total != 0);
            }
            if total == 0 {
                return Ok(0);
            }
            self.coefficients(cat, max, field, &places[..total], &levels[..total]);
            if self.spent() - before.2 > budget {
                // Too expensive: the block becomes empty instead, or gets a
                // single level at the first position.
                self.out.rewind(before.0);
                self.arith = before.1;
                if flagged {
                    self.bin(flag, false);
                    return Ok(0);
                }
                (total, places[0], levels[0]) = (1, 0, levels[0].signum());
                self.coefficients(cat, max, field, &places[..1], &levels[..1]);
            }
        } else {
            let table = match (cat, max, ctx) {
                (CHROMA_DC, 4, _) => 4,
                (CHROMA_DC, ..) => 5,
                (_, _, 0..=1) => 0,
                (_, _, 2..=3) => 1,
                (_, _, 4..=7) => 2,
                _ => 3,
            };
            if !self.tokens(table, max, &levels[..total], zeros, &runs, budget) {
                return Ok(0);
            }
        }
        for (&place, &level) in places.iter().zip(&levels[..total]) {
            put(place, level);
        }
        // The decoder wants TotalCoeff with CAVLC and otherwise a flag.
        Ok(if C { 1 } else { total as u8 })
    }

    fn overrun(&self) -> bool {
        false
    }

    fn finished(&self) -> bool {
        true
    }
}

#[cfg(test)]
mod tests {
    use crate::video::h264::decode::syntax::LUMA_8X8;
    use super::super::bits::{Reader, unescape};
    use super::super::cavlc::{self, Context, TABLES};
    use super::super::syntax::{CHROMA_AC, CabacSource, LUMA_4X4, LUMA_AC, LUMA_DC};
    use super::*;

    fn scribe<const C: bool>(seed: u64, long_levels: bool) -> Scribe<C> {
        let mut dice = Dice::new(seed);
        let mood = Mood {
            skip: 0,
            intra: 0,
            pcm: 0,
            direct: 0,
            split: 0,
            field: 0,
            transform8: 0,
            still: 0,
            far: 0,
            empty: dice.pick(&[0, 30]),
            big: dice.pick(&[0, 10, 60]),
            qp: 0,
            bare: 0,
        };
        Scribe {
            dice,
            out: Bits::default(),
            arith: Arith::new(0, 26),
            mood,
            mbaff: false,
            chroma: true,
            tall: false,
            whole: false,
            wary: false,
            pcm: true,
            long_levels,
            reach: [0; 2],
            inter: true,
            run: 0,
            last: false,
            ends: 0,
            mbs: 0,
            around: ([false; 2], false, false, false),
            intra: false,
            large: false,
            luma: 0,
            top8: [51; 2],
            motion: (0, 0, 0),
            qp: (0, 0),
            room: 0,
            refs: 1,
            direct: true,
            open: false,
            start: 0,
            most: usize::MAX / 2,
        }
    }

    #[test]
    fn ett_block_som_kostar_for_mycket_blir_tomt() {
        // A macroblock may cost 3200 bits at eight bits and 4:2:0.
        for seed in 0..200u64 {
            let mut scribe = scribe::<false>(seed, true);
            scribe.mood.empty = 0;
            scribe.mood.big = 100;
            scribe.most = 3200;
            let mut written = 0;
            for _ in 0..40 {
                scribe.room = 1 << 20;
                written += u32::from(scribe.block(LUMA_4X4, 0, 16, false, |_, _| {}).unwrap());
                assert!(scribe.out.len() <= 3200, "frö {seed}: {} bitar", scribe.out.len());
            }
            assert!(written > 0);
        }
    }

    #[test]
    fn bitar_gar_att_ta_tillbaka() {
        let mut bits = Bits::default();
        bits.put(0b1011, 4);
        bits.put(0xfff, 12);
        bits.rewind(5);
        assert_eq!((bits.len(), bits.bytes.clone()), (5, vec![0b1011_1000]));
        bits.put(0b01, 2);
        bits.rewind(8);
        bits.put(0xa5, 8);
        assert_eq!(bits.bytes, [0b1011_1010, 0xa5]);
    }

    #[test]
    fn det_som_skrivs_gar_att_lasa() {
        let mut biggest = 0;
        let mut filled = [0u32; 17];
        for seed in 0..4000u64 {
            let mut scribe = scribe::<false>(seed, seed % 2 == 0);
            let mut blocks = Vec::new();
            for _ in 0..12 {
                let (cat, max, context) = match scribe.dice.below(5) {
                    0 => (LUMA_4X4, 16, Context::Count(scribe.dice.below(17))),
                    1 => (LUMA_AC, 15, Context::Count(scribe.dice.below(17))),
                    2 => (CHROMA_AC, 15, Context::Count(scribe.dice.below(17))),
                    3 => (CHROMA_DC, 4, Context::ChromaDc420),
                    _ => (CHROMA_DC, 8, Context::ChromaDc422),
                };
                scribe.room = [3, 40, 2000, 40000][scribe.dice.below(4) as usize];
                let room = scribe.room;
                let mut list = vec![0; max];
                let ctx = if let Context::Count(n) = context { n } else { 0 };
                let total = scribe.block(cat, ctx, max, false, |at, level| list[at] = level).unwrap();
                assert_eq!(usize::from(total), list.iter().filter(|&&level| level != 0).count());
                assert!(list.iter().map(|level| level.abs()).sum::<i32>() <= room, "nivåerna går över det som ryms");
                biggest = biggest.max(list.iter().map(|level| level.abs()).max().unwrap_or(0));
                filled[usize::from(total)] += 1;
                blocks.push((context, max, list));
            }
            let nal = scribe.finish();
            let mut data = Vec::new();
            unescape(&nal, &mut data);
            let mut bits = Reader::new(&data, 0);
            for (number, (context, max, written)) in blocks.iter().enumerate() {
                let mut read = vec![0; *max];
                cavlc::residual(&mut bits, &TABLES, *context, *max, |at, level| read[at] = level).unwrap();
                assert_eq!(&read, written, "frö {seed}, block {number}");
            }
            assert!(!bits.more_data() && !bits.overrun(), "frö {seed}: fel antal bitar");
        }
        // Both full blocks and levels that require long prefixes have been tested.
        assert!(filled.iter().all(|&count| count > 0), "{filled:?}");
        assert!(biggest > 20000, "{biggest}");
    }

    /// Goes through a made-up sequence of syntax elements, with queries that do not
    /// depend on the source, and returns all the answers.
    fn walk<S: Source>(src: &mut S, seed: u64, kinds: &mut [u32; 13]) -> Vec<i64> {
        let mut r = Dice::new(seed);
        let mut seen = Vec::new();
        for _ in 0..300 {
            let kind = r.below(13) as usize;
            kinds[kind] += 1;
            match kind {
                0 => seen.push(i64::from(src.skip(r.flag(), r.below(3) as usize).unwrap())),
                1 => seen.push(i64::from(src.field(r.below(3) as usize).unwrap())),
                2 => {
                    let slice = r.below(3) as usize;
                    src.hint(Hint::Around([r.flag(); 2], r.flag(), r.flag(), false));
                    src.hint(Hint::Direct(r.flag()));
                    let value = src.mb_type(slice, r.below(3) as usize).unwrap();
                    seen.push(i64::from(value));
                    if value == [30, 48, 25][slice] {
                        let mut samples = [0; 384];
                        src.pcm(8 + r.below(3), &mut samples).unwrap();
                        seen.extend(samples.map(i64::from));
                    }
                }
                3 => seen.push(i64::from(src.sub_type(r.flag()).unwrap())),
                4 => seen.push(i64::from(src.transform8(r.below(3) as usize).unwrap())),
                5 => seen.push(i64::from(src.intra_mode(r.below(9) as u8, 1 + r.below(511) as u16).unwrap())),
                6 => seen.push(i64::from(src.chroma_mode(r.below(3) as usize, 1 + r.below(15) as u8).unwrap())),
                7 => {
                    src.hint(Hint::Refs(1 + r.below(u32::MAX)));
                    seen.push(i64::from(src.ref_idx(r.below(4) as usize, 32).unwrap()));
                }
                8 => {
                    let reach = [20, 300, 8000][r.below(3) as usize];
                    src.hint(Hint::Motion { predicted: r.range(-100, 100), low: -reach, high: reach });
                    seen.push(i64::from(src.mvd(r.flag(), r.below(70)).unwrap()));
                }
                9 => {
                    let ctx = CbpCtx { a: [r.flag(), r.flag()], b: [r.flag(), r.flag()], chroma_a: [r.flag(), r.flag()], chroma_b: [r.flag(), r.flag()] };
                    seen.push(i64::from(src.cbp(r.flag(), r.flag(), &ctx).unwrap()));
                }
                10 => {
                    src.hint(Hint::Qp { now: r.range(-12, 51), lowest: -12 });
                    seen.push(i64::from(src.qp_delta(r.below(2) as usize).unwrap()));
                }
                11 => {
                    const CATS: [(usize, usize); 15] = [
                        (LUMA_DC, 16), (LUMA_AC, 15), (LUMA_4X4, 16), (CHROMA_DC, 4), (CHROMA_DC, 8), (CHROMA_AC, 15), (LUMA_8X8, 64),
                        (6, 16), (7, 15), (8, 16), (9, 64), (10, 16), (11, 15), (12, 16), (13, 64),
                    ];
                    let (cat, max) = CATS[r.below(15) as usize];
                    let ctx = if S::CABAC && cat == LUMA_8X8 && r.flag() { UNFLAGGED } else { r.below(4) };
                    src.hint(Hint::Step([3, 40, 2000, 40000][r.below(4) as usize]));
                    let mut list = vec![0i64; max];
                    let found = src.block(cat, ctx, max, r.flag(), |at, level| list[at] = i64::from(level)).unwrap();
                    assert_eq!(found != 0, list.iter().any(|&level| level != 0));
                    seen.extend(list);
                }
                _ => seen.push(i64::from(src.end().unwrap())),
            }
        }
        src.hint(Hint::Last);
        seen.push(i64::from(src.end().unwrap()));
        seen
    }

    #[test]
    fn det_som_skrivs_med_cabac_gar_att_lasa() {
        let mut kinds = [0; 13];
        let (mut pcm, mut padded) = (0, 0);
        for seed in 0..3000u64 {
            let mut scribe = scribe::<true>(seed, true);
            let (table, qp) = ((seed % 4) as usize, (seed % 52) as i32);
            scribe.arith = Arith::new(table, qp);
            scribe.most = 1 << 30;
            scribe.mood = Mood {
                skip: 30,
                intra: 40,
                pcm: 10,
                direct: 30,
                split: 50,
                field: 50,
                transform8: 50,
                still: 30,
                far: 10,
                empty: 30,
                big: [0, 10, 60][seed as usize % 3],
                qp: 60,
                bare: 30,
            };
            let written = walk(&mut scribe, seed ^ 0x5eed, &mut kinds);
            let nal = scribe.finish();
            padded += u32::from(nal.ends_with(&[0, 0, 3]));
            let mut data = Vec::new();
            unescape(&nal, &mut data);
            let mut reader = CabacSource::new(&data, 0, table, qp);
            let read = walk(&mut reader, seed ^ 0x5eed, &mut [0; 13]);
            assert!(read == written, "frö {seed}: det som lästes är inte det som skrevs");
            assert!(reader.finished() && !reader.overrun(), "frö {seed}: fel antal bitar");
            pcm += written.len() / 384;
        }
        // Everything has occurred, also I_PCM and zeros after the end of the slice.
        assert!(kinds.iter().all(|&count| count > 1000), "{kinds:?}");
        assert!(pcm > 100 && padded > 50, "{pcm} {padded}");
    }

    #[test]
    fn makroblock_med_cabac_haller_sig_inom_gransen() {
        // 3200 bits at eight bits and 4:2:0, and a tighter limit that
        // is not in the standard, to make space run short more often.
        // The 8x8 blocks have no coded_block_flag and therefore never become
        // empty: when they do not fit they become a single one at the first
        // position.
        let (mut nearly, mut cut) = (0, 0);
        for seed in 0..300u64 {
            let mut scribe = scribe::<true>(seed, true);
            scribe.mood.empty = 0;
            scribe.mood.big = 100;
            scribe.most = [3200, 1500][seed as usize % 2];
            for _ in 0..4 {
                scribe.mb_type(2, 0).unwrap();
                for _ in 0..4 {
                    scribe.room = 1 << 20;
                    let mut sum = 0;
                    assert_eq!(scribe.block(LUMA_8X8, UNFLAGGED, 64, seed % 2 == 0, |at, level| sum += (64 * at as i32 + 1) * level.abs()).unwrap(), 1);
                    assert!(sum > 0);
                    cut += u32::from(sum == 1);
                }
                for (cat, max) in [(CHROMA_DC, 4), (CHROMA_DC, 4), (CHROMA_AC, 15), (CHROMA_AC, 15), (CHROMA_AC, 15), (CHROMA_AC, 15)] {
                    scribe.room = 1 << 20;
                    scribe.block(cat, 0, max, false, |_, _| {}).unwrap();
                }
                let size = scribe.spent() - scribe.start;
                assert!(size <= scribe.most, "frö {seed}: {size} bitar");
                nearly += u32::from(size > scribe.most - 600);
                scribe.end().unwrap();
            }
        }
        assert!(nearly > 100 && cut > 100, "{nearly} {cut}");
    }

    #[test]
    fn manga_val_pa_fa_byte_vags_upp_med_nollor() {
        // Fifty thousand skipped macroblocks fit in a few hundred bytes.
        // If the slice is said to have only one macroblock, that is too many bins
        // (7.4.2.10), and the slice must then be padded.
        let mut scribe = scribe::<true>(1, true);
        scribe.mood.skip = 100;
        scribe.most = 128 + 3072;
        for _ in 0..50_000 {
            assert!(scribe.skip(false, 0).unwrap());
        }
        scribe.last = true;
        assert!(scribe.end().unwrap());
        let (bins, coded) = (scribe.arith.bins, scribe.out.bytes.len());
        let nal = scribe.finish();
        assert!(bins == 50_001 && coded < 400, "{bins} val på {coded} byte");
        assert!(3 * (32 * bins - 3072) <= 1024 * nal.len(), "{} byte", nal.len());
        assert!(nal.len() < 4800 && nal.ends_with(&[0, 0, 3, 0, 0, 3]));
        let mut data = Vec::new();
        unescape(&nal, &mut data);
        let mut reader = CabacSource::new(&data, 0, 0, 26);
        for _ in 0..50_000 {
            assert!(reader.skip(false, 0).unwrap());
        }
        assert!(reader.end().unwrap() && reader.finished());
    }
}
