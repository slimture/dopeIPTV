//! Arithmetic decoding (ITU-T H.264, 9.3): the engine and the syntax elements
//! that do not need to know anything about the neighbors.
use std::cell::Cell;
use std::hint::select_unpredictable;
use std::marker::PhantomData;
use std::sync::LazyLock;

use crate::video::lanes::{Lanes, Path, Work};
use super::pixel::Coef;
use super::tables::{CTX_INIT, LAST_8X8, NEXT_LPS, RANGE_LPS, SIG_8X8_FIELD, SIG_8X8_FRAME};
use super::transform::Spread;

/// Number of states. The first 460 are enough without 4:4:4.
pub const CONTEXTS: usize = 1024;

/// States as `pStateIdx << 1 | valMPS`, and where they go.
pub struct Moves {
    pub mps: [u8; 128],
    pub lps: [u8; 128],
    /// Initial states for every table (I and cabac_init_idc 0 to 2)
    /// and SliceQPY (9.3.1.1).
    pub start: Vec<[u8; CONTEXTS]>,
}

/// The first state for every kind of block (tables 9-34 and 9-40):
/// significant_coeff_flag and last_significant_coeff_flag for frame
/// and field, and last coeff_abs_level_minus1.
/// Kinds 6 to 9 are Cb in 4:4:4 (DC, AC, 4x4 and 8x8) and 10 to 13 Cr.
pub const SIG_FRAME: [usize; 14] =
    [105, 105 + 15, 105 + 29, 105 + 44, 105 + 47, 402, 484, 484 + 15, 484 + 29, 660, 528, 528 + 15, 528 + 29, 718];
pub const SIG_FIELD: [usize; 14] =
    [277, 277 + 15, 277 + 29, 277 + 44, 277 + 47, 436, 776, 776 + 15, 776 + 29, 675, 820, 820 + 15, 820 + 29, 733];
pub const LAST_FRAME: [usize; 14] =
    [166, 166 + 15, 166 + 29, 166 + 44, 166 + 47, 417, 572, 572 + 15, 572 + 29, 690, 616, 616 + 15, 616 + 29, 748];
pub const LAST_FIELD: [usize; 14] =
    [338, 338 + 15, 338 + 29, 338 + 44, 338 + 47, 451, 864, 864 + 15, 864 + 29, 699, 908, 908 + 15, 908 + 29, 757];
pub const LEVEL: [usize; 14] = [227, 227 + 10, 227 + 20, 227 + 30, 227 + 39, 426, 952, 952 + 10, 952 + 20, 708, 982, 982 + 10, 982 + 20, 766];
/// coded_block_flag. For 8x8 blocks it is only present in 4:4:4.
pub const CODED: [usize; 14] = [85, 89, 93, 97, 101, 1012, 460, 464, 468, 1016, 472, 476, 480, 1020];

/// The states for Cb and Cr start at the same values as those of luma (tables 9-24
/// to 9-33): where they start, how many they are and which ones they resemble.
const ALIKE: [(usize, usize, usize); 25] = [
    (460, 12, 85),
    (472, 12, 85),
    (484, 44, 105),
    (528, 44, 105),
    (572, 44, 166),
    (616, 44, 166),
    (660, 15, 402),
    (675, 15, 436),
    (690, 9, 417),
    (699, 9, 451),
    (708, 10, 426),
    (718, 15, 402),
    (733, 15, 436),
    (748, 9, 417),
    (757, 9, 451),
    (766, 10, 426),
    (776, 44, 277),
    (820, 44, 277),
    (864, 44, 338),
    (908, 44, 338),
    (952, 30, 227),
    (982, 30, 227),
    // The flag of the 8x8 blocks, for luma, Cb and Cr, starts like that of the 4x4 blocks.
    (1012, 4, 93),
    (1016, 4, 93),
    (1020, 4, 93),
];

pub static MOVES: LazyLock<Moves> = LazyLock::new(|| {
    let (mut mps, mut lps) = ([0; 128], [0; 128]);
    for state in 0..64usize {
        for bit in 0..2usize {
            let packed = state << 1 | bit;
            // transIdxMPS: the next state, but 62 is the last one that is reached.
            let next = if state == 63 { 63 } else { (state + 1).min(62) };
            mps[packed] = (next << 1 | bit) as u8;
            // In state 0 the most probable outcome switches sides.
            let flipped = if state == 0 { 1 - bit } else { bit };
            lps[packed] = NEXT_LPS[state] << 1 | flipped as u8;
        }
    }
    let mut start = Vec::with_capacity(4 * 52);
    for table in &CTX_INIT {
        for qp in 0..52i32 {
            let mut states = [0u8; CONTEXTS];
            for (state, &(m, n)) in states.iter_mut().zip(table) {
                let pre = (((i32::from(m) * qp) >> 4) + i32::from(n)).clamp(1, 126);
                *state = if pre <= 63 { ((63 - pre) << 1) as u8 } else { ((pre - 64) << 1 | 1) as u8 };
            }
            for (to, count, from) in ALIKE {
                states.copy_within(from..from + count, to);
            }
            // end_of_slice_flag does not adapt.
            states[276] = 63 << 1;
            start.push(states);
        }
    }
    Moves { mps, lps, start }
});

/// What the engine looks up in every step, one number per state. At the bottom the next
/// state after the most probable outcome and then after the least probable one, with
/// the bit itself at the top of each byte. At the top rangeTabLPS for the four parts
/// of codIRange, so that the shift by 0, 8, 16 or 24 puts the right value where
/// `Engine::range` has its own.
///
/// The bit is carried along into the state, which is why everything is there twice.
type Tables = [u64; 256];

static TABLES: Tables = {
    let mut out = [0; 256];
    let mut i = 0;
    while i < 256 {
        let (state, bit) = (i % 128 >> 1, (i & 1) as u8);
        // In state 0 the most probable outcome switches sides.
        let lps = NEXT_LPS[state] << 1 | if state == 0 { 1 - bit } else { bit } | (1 - bit) << 7;
        // transIdxMPS: the next state, but 62 is the last one that is reached.
        let mps = (if state >= 62 { state as u8 } else { state as u8 + 1 }) << 1 | bit | bit << 7;
        let mut quarter = 0;
        while quarter < 4 {
            out[i] |= (RANGE_LPS[state][quarter] as u64) << (UNIT - 8 * quarter as u32);
            quarter += 1;
        }
        out[i] |= (lps as u64) << 8 | mps as u64;
        i += 1;
    }
    out
};

/// How the shifts are done. Outside `lanes` the code is built for the simplest
/// processor, and there they are expensive on x86.
pub trait Shift: Copy {
    /// Zeros at the top.
    fn zeros(x: u64) -> u32;
    /// `x << by`, with `by` below 64.
    fn left(x: u64, by: u32) -> u64;
}

#[derive(Clone, Copy)]
pub struct Native;

impl Shift for Native {
    #[inline(always)]
    fn zeros(x: u64) -> u32 {
        x.leading_zeros()
    }

    #[inline(always)]
    fn left(x: u64, by: u32) -> u64 {
        x.wrapping_shl(by)
    }
}

/// LZCNT and SHLX. Exists only in a `Cabac` from `quick`, which has asked
/// the processor.
#[cfg(target_arch = "x86_64")]
#[derive(Clone, Copy)]
pub struct Bmi;

#[cfg(target_arch = "x86_64")]
impl Shift for Bmi {
    #[inline(always)]
    fn zeros(x: u64) -> u32 {
        let out: u64;
        // SAFETY: only registers, and `quick` has seen that LZCNT exists.
        unsafe { std::arch::asm!("lzcnt {}, {}", lateout(reg) out, in(reg) x, options(pure, nomem, nostack)) };
        out as u32
    }

    #[inline(always)]
    fn left(x: u64, by: u32) -> u64 {
        let out: u64;
        // SAFETY: only registers, and `quick` has seen that BMI2 exists.
        unsafe { std::arch::asm!("shlx {}, {}, {:r}", lateout(reg) out, in(reg) x, in(reg) by, options(pure, nomem, nostack, preserves_flags)) };
        out
    }
}

/// The engine without the states and the data, so that a loop can keep it in
/// the registers.
///
/// `range` is codIRange and `value` codIOffset, both with their nine bits at the top
/// of 64. Below them in `value` are bits that are fetched but unused. They can then be
/// compared as they are, and moved equally far after every step.
#[derive(Clone, Copy)]
struct Engine<S> {
    value: u64,
    range: u64,
    /// Unused bits in `value`. Below them a few more may already be there, but
    /// only such that are fetched again.
    bits: u32,
    shift: PhantomData<S>,
}

/// What the engine fetches from. Needed only every fortieth bit or so, and may
/// stay in memory.
struct Feed<'a> {
    data: &'a [u8],
    /// The next byte to fetch.
    pos: usize,
}

impl Feed<'_> {
    #[inline(always)]
    fn next(&self) -> u64 {
        match self.data.get(self.pos..).and_then(|rest| rest.first_chunk::<8>()) {
            Some(bytes) => u64::from_be_bytes(*bytes),
            None => tail(self.data, self.pos),
        }
    }
}

/// How many bits a step can use at most.
const STEP: u32 = 8;

/// The position of the lowest bit in codIRange.
const UNIT: u32 = 64 - 9;

/// The eight bytes from `pos`, when the data ends among them.
#[cold]
#[inline(never)]
fn tail(data: &[u8], pos: usize) -> u64 {
    let mut bytes = [0; 8];
    let rest = data.get(pos..).unwrap_or(&[]);
    let count = rest.len().min(8);
    bytes[..count].copy_from_slice(&rest[..count]);
    u64::from_be_bytes(bytes)
}

impl<S: Shift> Engine<S> {
    /// 9.3.1.2: nine bits to codIOffset.
    fn new(feed: &mut Feed) -> Self {
        let value = feed.next();
        feed.pos += 7;
        if value >> UNIT >= 510 {
            // Must not exist, and does not fit below `range`: the slice is broken.
            // It then counts as ended, so that it is concealed.
            feed.pos = feed.data.len() + 64;
        }
        Self { value, range: 510 << UNIT, bits: 56 - 9, shift: PhantomData }
    }

    /// Makes sure that there are at least `least` bits, at most 40.
    #[inline(always)]
    fn refill(&mut self, feed: &mut Feed, least: u32) {
        if self.bits >= least {
            return;
        }
        self.value |= feed.next().wrapping_shr(9 + self.bits);
        // Whole bytes, as many as fit.
        let more = (UNIT - self.bits) & !7;
        feed.pos += (more / 8) as usize;
        self.bits += more;
    }

    /// DecodeDecision (9.3.3.2.1), without branching on the outcome. `refill` must have promised
    /// `STEP` bits.
    #[inline(always)]
    fn step(&mut self, tables: &Tables, state: &Cell<u8>) -> bool {
        let entry = tables[usize::from(state.get())];
        let lps = S::left(entry, (self.range >> (UNIT + 3)) as u32 & 0x18) & 0xff << UNIT;
        let mps = self.range.wrapping_sub(lps);
        let (rest, usual) = self.value.overflowing_sub(mps);
        let (value, range) = (select_unpredictable(usual, self.value, rest), select_unpredictable(usual, mps, lps));
        let next = select_unpredictable(usual, entry, entry >> 8) as u8;
        state.set(next);
        let by = S::zeros(range);
        (self.value, self.range) = (S::left(value, by), S::left(range, by));
        self.bits = self.bits.wrapping_sub(by);
        next & 0x80 != 0
    }

    #[inline(always)]
    fn decide(&mut self, feed: &mut Feed, tables: &Tables, state: &Cell<u8>) -> bool {
        self.refill(feed, STEP);
        self.step(tables, state)
    }

    /// DecodeBypass (9.3.3.2.3).
    #[inline(always)]
    fn bypass(&mut self, feed: &mut Feed) -> bool {
        self.refill(feed, STEP);
        self.bits -= 1;
        // Half of codIRange instead of double codIOffset, which does not fit.
        let (rest, less) = self.value.overflowing_sub(self.range >> 1);
        self.value = select_unpredictable(less, self.value, rest) << 1;
        !less
    }

    /// Exp-Golomb of order `k` in bypass mode (9.3.2.3). `None`
    /// if the code is longer than any valid value.
    #[inline(never)]
    fn exp_golomb(mut self, feed: &mut Feed, mut k: u32) -> (Self, Option<u32>) {
        let mut value = 0u32;
        while self.bypass(feed) {
            value += 1 << k;
            k += 1;
            if k > 24 {
                return (self, None);
            }
        }
        while k > 0 {
            k -= 1;
            value += u32::from(self.bypass(feed)) << k;
        }
        (self, Some(value))
    }
}

pub struct Cabac<'a, S = Native> {
    engine: Engine<S>,
    feed: Feed<'a>,
    pub states: [u8; CONTEXTS],
}

struct Residual<'c, 'a, S, const KIND: u8, F> {
    cabac: &'c mut Cabac<'a, S>,
    cat: usize,
    count: usize,
    field: bool,
    put: F,
}

impl<S: Shift, const KIND: u8, F: FnMut(usize, i32)> Work for Residual<'_, '_, S, KIND, F> {
    type Out = bool;

    #[inline(never)]
    fn plain(self) -> bool {
        self.cabac.residual_as::<KIND>(self.cat, self.count, self.field, self.put)
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> bool {
        self.cabac.residual_as::<KIND>(self.cat, self.count, self.field, self.put)
    }
}

struct Small<'c, 'a, 'p, S, C> {
    cabac: &'c mut Cabac<'a, S>,
    cat: usize,
    field: bool,
    place: Spread<'p>,
    out: &'c mut [C; 16],
}

impl<S: Shift, C: Coef> Small<'_, '_, '_, S, C> {
    #[inline(always)]
    fn read(self) -> u32 {
        let Self { cabac, cat, field, place, out } = self;
        let mut places = 0u32;
        let fine = cabac.residual_as::<EACH>(cat, 16 - place.skip, field, |k, level| {
            places |= 1 << ((k + place.skip) % 16);
            place.put(out, k, level);
        });
        if fine { places } else { 0 }
    }
}

impl<S: Shift, C: Coef> Work for Small<'_, '_, '_, S, C> {
    type Out = u32;

    #[inline(never)]
    fn plain(self) -> u32 {
        self.read()
    }

    #[inline(always)]
    unsafe fn run<V: Lanes, H: Lanes>(self) -> u32 {
        self.read()
    }
}

/// How the positions of a block correspond to states (9.3.3.1.3).
const EACH: u8 = 0;
/// Chroma DC: Min(levelListIdx / NumC8x8, 2).
const COLOUR: u8 = 1;
/// 8x8 blocks, with table 9-43.
const LARGE: u8 = 2;

impl<'a> Cabac<'a> {
    /// Starts at byte `start`. `table` is 0 for I slices and otherwise
    /// cabac_init_idc + 1.
    pub fn new(data: &'a [u8], start: usize, table: usize, slice_qp: i32) -> Self {
        Self::from(data, start, table, slice_qp)
    }
}

#[cfg(target_arch = "x86_64")]
impl<'a> Cabac<'a, Bmi> {
    /// Like `new`, for processors with the AVX2 path, which promises BMI2 and LZCNT.
    pub fn quick(data: &'a [u8], start: usize, table: usize, slice_qp: i32) -> Option<Self> {
        Path::chosen().avx2().then(|| Self::from(data, start, table, slice_qp))
    }
}

impl<'a, S: Shift> Cabac<'a, S> {
    fn from(data: &'a [u8], start: usize, table: usize, slice_qp: i32) -> Self {
        let states = MOVES.start[table * 52 + slice_qp.clamp(0, 51) as usize];
        let mut feed = Feed { data, pos: start };
        Self { engine: Engine::new(&mut feed), feed, states }
    }

    /// 9.3.1.2: nine bits to codIOffset.
    pub fn restart(&mut self, start: usize) {
        self.feed.pos = start;
        self.engine = Engine::new(&mut self.feed);
    }

    /// Bits that the decoder in the standard would have read so far.
    pub fn consumed(&self) -> usize {
        (self.feed.pos * 8).wrapping_sub(self.engine.bits as usize)
    }

    /// Have we read past the end of the data?
    pub fn overrun(&self) -> bool {
        self.consumed() > self.feed.data.len() * 8
    }

    /// DecodeDecision (9.3.3.2.1).
    #[inline]
    pub fn decide(&mut self, ctx: usize) -> bool {
        self.engine.decide(&mut self.feed, &TABLES, Cell::from_mut(&mut self.states[ctx % CONTEXTS]))
    }

    /// DecodeBypass (9.3.3.2.3).
    #[inline]
    pub fn bypass(&mut self) -> bool {
        self.engine.bypass(&mut self.feed)
    }

    /// DecodeTerminate (9.3.3.2.4).
    pub fn terminate(&mut self) -> bool {
        let e = &mut self.engine;
        e.refill(&mut self.feed, STEP);
        e.range -= 2 << UNIT;
        if e.value >= e.range {
            return true;
        }
        let small = u32::from(e.range < 256 << UNIT);
        (e.value, e.range) = (e.value << small, e.range << small);
        e.bits -= small;
        false
    }

    /// After an I_PCM block in `terminate`: where the sample values start.
    pub fn pcm_start(&self) -> usize {
        self.consumed().div_ceil(8)
    }

    /// Unary code with one state for the first bit, one for the second and
    /// one for the rest, at most `max` ones.
    fn unary(&mut self, first: usize, second: usize, rest: usize, max: u32) -> u32 {
        if !self.decide(first) {
            return 0;
        }
        let mut value = 1;
        let mut ctx = second;
        while value < max && self.decide(ctx) {
            value += 1;
            ctx = rest;
        }
        value
    }

    /// mb_type in an I slice, or the rest of mb_type for an
    /// intra block in a P or B slice (table 9-36). `first` is
    /// the state for the first bit and `ctx` those for the others:
    /// luma, chroma, chroma again and the two bits for the mode.
    /// The answer is mb_type 0 to 25 as in table 7-11.
    pub fn mb_type_intra(&mut self, first: usize, ctx: [usize; 5]) -> u32 {
        if !self.decide(first) {
            return 0;
        }
        if self.terminate() {
            return 25;
        }
        let luma = u32::from(self.decide(ctx[0]));
        let mut chroma = 0;
        if self.decide(ctx[1]) {
            chroma = 1 + u32::from(self.decide(ctx[2]));
        }
        let mode = u32::from(self.decide(ctx[3])) << 1 | u32::from(self.decide(ctx[4]));
        1 + mode + 4 * chroma + 12 * luma
    }

    /// mb_type in an I slice. `inc` is ctxIdxInc for the first bit.
    pub fn mb_type_i(&mut self, inc: usize) -> u32 {
        self.mb_type_intra(3 + inc, [6, 7, 8, 9, 10])
    }

    /// mb_type in a P slice: 0 to 3, and 5 to 30 for intra.
    pub fn mb_type_p(&mut self) -> u32 {
        if self.decide(14) {
            return 5 + self.mb_type_intra(17, [18, 19, 19, 20, 20]);
        }
        if !self.decide(15) {
            3 * u32::from(self.decide(16))
        } else {
            2 - u32::from(self.decide(17))
        }
    }

    /// mb_type in a B slice: 0 to 22, and 23 to 48 for intra
    /// (table 9-37).
    pub fn mb_type_b(&mut self, inc: usize) -> u32 {
        if !self.decide(27 + inc) {
            return 0;
        }
        if !self.decide(30) {
            return 1 + u32::from(self.decide(32));
        }
        let mut bits = u32::from(self.decide(31)) << 3;
        bits |= u32::from(self.decide(32)) << 2;
        bits |= u32::from(self.decide(32)) << 1;
        bits |= u32::from(self.decide(32));
        match bits {
            0..=7 => 3 + bits,
            13 => 23 + self.mb_type_intra(32, [33, 34, 34, 35, 35]),
            14 => 11,
            15 => 22,
            _ => 12 + ((bits & 7) << 1 | u32::from(self.decide(32))),
        }
    }

    /// sub_mb_type in a P slice (table 9-38).
    pub fn sub_mb_type_p(&mut self) -> u32 {
        if self.decide(21) {
            0
        } else if !self.decide(22) {
            1
        } else {
            3 - u32::from(self.decide(23))
        }
    }

    /// sub_mb_type in a B slice.
    pub fn sub_mb_type_b(&mut self) -> u32 {
        if !self.decide(36) {
            return 0;
        }
        if !self.decide(37) {
            return 1 + u32::from(self.decide(39));
        }
        if !self.decide(38) {
            return 3 + (u32::from(self.decide(39)) << 1 | u32::from(self.decide(39)));
        }
        if self.decide(39) {
            return 11 + u32::from(self.decide(39));
        }
        7 + (u32::from(self.decide(39)) << 1 | u32::from(self.decide(39)))
    }

    /// ref_idx_l0 or ref_idx_l1. `None` if the value is unreasonably large.
    pub fn ref_idx(&mut self, inc: usize) -> Option<u32> {
        let value = self.unary(54 + inc, 58, 59, 32);
        (value < 32).then_some(value)
    }

    /// A component of mvd_l0 or mvd_l1 (UEG3 with uCoff 9). `base`
    /// is 40 for the horizontal and 47 for the vertical one, `inc` 0 to 2.
    pub fn mvd(&mut self, base: usize, inc: usize) -> Option<i32> {
        if !self.decide(base + inc) {
            return Some(0);
        }
        let mut size = 1;
        let mut ctx = base + 3;
        while size < 9 && self.decide(ctx) {
            size += 1;
            ctx = (ctx + 1).min(base + 6);
        }
        if size == 9 {
            let (engine, more) = self.engine.exp_golomb(&mut self.feed, 3);
            self.engine = engine;
            size += more?;
        }
        let size = size as i32;
        Some(if self.bypass() { -size } else { size })
    }

    /// mb_qp_delta. `inc` is 1 if the previous macroblock changed QP.
    pub fn mb_qp_delta(&mut self, inc: usize) -> Option<i32> {
        let code = self.unary(60 + inc, 62, 63, 256) as i32;
        // Table 9-3: 1, -1, 2, -2 and so on.
        (code < 256).then_some(if code & 1 != 0 { (code + 1) >> 1 } else { -(code >> 1) })
    }

    /// intra_chroma_pred_mode.
    pub fn intra_chroma_pred_mode(&mut self, inc: usize) -> u32 {
        self.unary(64 + inc, 67, 67, 3)
    }

    /// prev_intra4x4_pred_mode_flag and rem_intra4x4_pred_mode, and
    /// the same for 8x8. `None` means: use the predicted mode.
    pub fn intra_pred_mode(&mut self) -> Option<u8> {
        if self.decide(68) {
            return None;
        }
        let mut mode = u8::from(self.decide(69));
        mode |= u8::from(self.decide(69)) << 1;
        mode |= u8::from(self.decide(69)) << 2;
        Some(mode)
    }

    /// The sign and size of the levels in a block that has
    /// coefficients (7.3.5.3.3). `cat` is ctxBlockCat (0 to 5),
    /// `count` maxNumCoeff and `field` whether the macroblock is a field.
    /// Every level is passed to `put` with its position in the list. False if
    /// a level is unreasonably large.
    #[inline]
    pub fn residual(&mut self, cat: usize, count: usize, field: bool, put: impl FnMut(usize, i32)) -> bool {
        // The loop is the same on all paths, but built for more
        // instructions where they exist.
        let path = Path::chosen();
        match cat {
            3 => path.run(Residual::<S, COLOUR, _> { cabac: self, cat, count, field, put }),
            5 | 9 | 13 => path.run(Residual::<S, LARGE, _> { cabac: self, cat, count, field, put }),
            _ => path.run(Residual::<S, EACH, _> { cabac: self, cat, count, field, put }),
        }
    }

    /// `residual` for a 4x4 block, with or without DC. All such blocks
    /// go through the same code, so that it stays closest to the processor.
    /// The answer has a bit for each position in the list that has a level, or is
    /// zero if a level is unreasonably large.
    pub fn residual_small<C: Coef>(&mut self, cat: usize, field: bool, place: Spread, out: &mut [C; 16]) -> u32 {
        Path::chosen().run(Small { cabac: self, cat, field, place, out })
    }

    #[inline(always)]
    fn residual_as<const KIND: u8>(&mut self, cat: usize, count: usize, field: bool, mut put: impl FnMut(usize, i32)) -> bool {
        let (sig, last) = if field { (SIG_FIELD[cat], LAST_FIELD[cat]) } else { (SIG_FRAME[cat], LAST_FRAME[cat]) };
        let sig_large = if field { &SIG_8X8_FIELD } else { &SIG_8X8_FRAME };
        let mut e = self.engine;
        let feed = &mut self.feed;
        let tables = &TABLES;
        let states = Cell::from_mut(&mut self.states).as_array_of_cells();
        let near = |first: usize| states[first % CONTEXTS..].first_chunk::<16>().unwrap_or(states.first_chunk().unwrap());
        let (sig, last) = (near(sig), near(last));
        // Which positions have a coefficient, the last position first.
        let mut found = [0u8; 64];
        let mut total = 0;
        let end = count.clamp(1, if KIND == LARGE { 64 } else { 16 }) - 1;
        let mut i = 0;
        while i < end {
            let (sig_inc, last_inc) = match KIND {
                COLOUR => {
                    let inc = (i / (count / 4).max(1)).min(2);
                    (inc, inc)
                }
                LARGE => (usize::from(sig_large[i]), usize::from(LAST_8X8[i])),
                _ => (i, i),
            };
            e.refill(feed, 2 * STEP);
            if e.step(tables, &sig[sig_inc % 16]) {
                found[total % 64] = i as u8;
                total += 1;
                if e.step(tables, &last[last_inc % 16]) {
                    break;
                }
            }
            i += 1;
        }
        if i == end {
            // The last position has a coefficient if none before it was
            // the last.
            found[total % 64] = i as u8;
            total += 1;
        }
        // The levels come in reverse order (9.3.3.1.3). The state for the first
        // bit is one more than the number of ones so far, at most four, until a
        // larger level has come.
        let level = near(LEVEL[cat]);
        let most = if KIND == COLOUR { 3 } else { 4 };
        let (mut first, mut larger) = (1usize, 0usize);
        let mut left = total;
        while left > 0 {
            left -= 1;
            let mut size = 1i32;
            if e.decide(feed, tables, &level[first % 16]) {
                let state = &level[(5 + larger) % 16];
                size = 2;
                while size < 15 && e.decide(feed, tables, state) {
                    size += 1;
                }
                if size == 15 {
                    let more;
                    (e, more) = e.exp_golomb(feed, 0);
                    let Some(more) = more else {
                        self.engine = e;
                        return false;
                    };
                    size += more as i32;
                }
                larger = (larger + 1).min(most);
                first = 0;
            } else if first != 0 {
                first = (first + 1).min(4);
            }
            let negative = -i32::from(e.bypass(feed));
            put(usize::from(found[left % 64]), (size ^ negative) - negative);
        }
        self.engine = e;
        true
    }
}

#[cfg(test)]
mod tests {
    use super::super::scribe::{Arith, Bits};
    use super::*;

    fn random(seed: &mut u64) -> u64 {
        *seed ^= *seed << 13;
        *seed ^= *seed >> 7;
        *seed ^= *seed << 17;
        *seed
    }

    #[test]
    fn avkodar_det_kodaren_skrev() {
        for round in 0..40u64 {
            let mut seed = 0x9e37_79b9_7f4a_7c15 ^ round;
            let (table, qp) = ((round % 4) as usize, (round * 7 % 52) as i32);
            // The encoder in 9.3.4 is written from another part of the standard.
            let mut encoder = Arith::new(table, qp);
            let mut out = Bits::default();
            // Skewed choices, so that the states wander in both directions.
            let mut script = Vec::new();
            for _ in 0..3000 {
                let r = random(&mut seed);
                let kind = r % 16;
                let bit = (r >> 8) % 100 < (r >> 20) % 100;
                if kind < 12 {
                    let ctx = ((r >> 32) % 64) as usize * 7 % CONTEXTS;
                    encoder.decide(&mut out, ctx, bit);
                    script.push((Some(ctx), bit));
                } else if kind < 15 {
                    encoder.bypass(&mut out, bit);
                    script.push((None, bit));
                } else {
                    encoder.terminate(&mut out, false);
                    script.push((Some(276), false));
                }
            }
            encoder.terminate(&mut out, true);
            let mut cabac = Cabac::new(&out.bytes, 0, table, qp);
            for (i, &(ctx, bit)) in script.iter().enumerate() {
                let got = match ctx {
                    Some(276) => cabac.terminate(),
                    Some(ctx) => cabac.decide(ctx),
                    None => cabac.bypass(),
                };
                assert_eq!(got, bit, "omgång {round}, steg {i}");
            }
            assert!(cabac.terminate());
            // The last bit read is the terminating one.
            assert_eq!(cabac.consumed(), out.len(), "omgång {round}");
            // And the encoder has counted the bits that the decoder fetched after
            // the first nine.
            assert_eq!(encoder.shifts + 9, out.len(), "omgång {round}");
            assert_eq!(encoder.bins, script.len() + 1);
            assert!(!cabac.overrun());
            // At the top of every state is the latest bit.
            assert_eq!(cabac.states.map(|state| state & 0x7f), encoder.states);
        }
    }

    #[test]
    fn starttillstand_efter_formeln() {
        // ctxIdx 70 in an I slice has m = 0 and n = 11: preCtxState 11,
        // thus pStateIdx 52 and valMPS 0.
        let cabac = Cabac::new(&[0; 4], 0, 0, 30);
        assert_eq!(cabac.states[70], 52 << 1);
        // ctxIdx 0: m = 20, n = -15. With QP 26: (20 * 26 >> 4) - 15 = 17.
        assert_eq!(Cabac::new(&[0; 4], 0, 0, 26).states[0], (63 - 17) << 1);
        // ctxIdx 6: m = -28, n = 127. With QP 0: 127 becomes 126, thus 62 and 1.
        assert_eq!(Cabac::new(&[0; 4], 0, 0, 0).states[6], 62 << 1 | 1);
        assert_eq!(Cabac::new(&[0; 4], 0, 2, 51).states[276], 126);
    }

    #[test]
    fn otillaten_start_raknas_som_slut() {
        // codIOffset 509 works, but not 510 and 511 (9.3.1.2).
        for (first, bad) in [([0xfe, 0xff], false), ([0xff, 0x00], true), ([0xff, 0x80], true)] {
            let mut data = [0; 40];
            data[..2].copy_from_slice(&first);
            assert_eq!(Cabac::new(&data, 0, 0, 26).overrun(), bad);
        }
    }

    #[test]
    fn tar_slut_utan_att_fastna() {
        let mut cabac = Cabac::new(&[0xff; 3], 0, 1, 20);
        for i in 0..2000 {
            cabac.decide(i % CONTEXTS);
            cabac.bypass();
        }
        assert!(cabac.overrun());
        // After the end come zeros, and everything can still be read.
        cabac.mvd(40, 0);
        cabac.mb_qp_delta(0);
        cabac.ref_idx(0);
        assert!(cabac.residual(5, 64, false, |_, _| {}) || cabac.overrun());
    }
}
