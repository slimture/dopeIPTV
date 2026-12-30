//! The coefficients of a transform block: coeffs (5.11.39), transform_type
//! (5.11.47), compute_tx_type (5.11.40) and get_tx_set (5.11.48), with
//! the contexts in 8.3.2. The coefficients are left dequantized (7.12.3 step 1).
use super::super::consts::*;
#[cfg(target_arch = "x86_64")]
use super::super::cpu;
use super::super::obu::Error;
use super::super::rec::Coef;
use super::super::symbol::{Cdf, SymbolDecoder};
use super::super::tables::*;
#[cfg(target_arch = "x86_64")]
pub(super) use super::levels::Work;
use super::{Block, SB4_MAX, Scan, TileParser, bsz, get_scan, txs};
use std::sync::OnceLock;

/// How far to the right of and below a position the contexts read
/// (Sig_Ref_Diff_Offset).
const PAD: usize = 4;

/// The row in `levels` is equally long for all transform blocks, so that the neighbors
/// are at fixed distances.
const STRIDE: usize = 32 + PAD;

/// Quant during the first pass: at most 32 by 32 positions, with
/// zeros to the right and below so that the neighbors can always be read.
/// Each position has the level in the low eight bits and Min( the level, 3 ) in the
/// high ones, so that a sum of neighbors gives the sums of both contexts at once.
///
/// So large that every position that fits in `AT` can be read without a check.
pub(super) const LEVELS: usize = AT as usize + 1 + 4 * STRIDE + 1;

/// The largest number of coefficients a transform block has.
pub(super) const FOUND: usize = 1024;

/// The work area for a transform block.
#[cfg(not(target_arch = "x86_64"))]
pub(super) struct Work {
    pub(super) levels: [u16; LEVELS],
    /// The entries in the plan for the coefficients that are not zero, from the back.
    pub(super) found: [u32; FOUND],
}

#[cfg(not(target_arch = "x86_64"))]
impl Work {
    pub(super) fn new() -> Box<Self> {
        Box::new(Self { levels: [0; LEVELS], found: [0; FOUND] })
    }
}

/// NUM_BASE_LEVELS + COEFF_BASE_RANGE: above this the level continues with a Golomb code.
const LEVEL_MAX: u32 = (NUM_BASE_LEVELS + COEFF_BASE_RANGE) as u32;

/// The longest Golomb code the stream may have (6.10.34).
const GOLOMB_MAX: u32 = 20;

/// What is the same for all coefficients in a transform block.
struct TxInfo {
    tx: usize,
    ptype: usize,
    tx_sz_ctx: usize,
    class: u8,
    /// The number of positions in Adjusted_Tx_Size.
    area: usize,
    dc_sign_ctx: usize,
    dc_q: u32,
    ac_q: u32,
    qm: Option<&'static [u8]>,
    dq_shift: u32,
    /// ( 1 << ( 7 + BitDepth ) ) - 1
    max: i32,
}

/// get_tx_class, 8.3.2.
fn get_tx_class(tx_type: u8) -> u8 {
    match tx_type {
        V_DCT | V_ADST | V_FLIPADST => TX_CLASS_VERT,
        H_DCT | H_ADST | H_FLIPADST => TX_CLASS_HORIZ,
        _ => TX_CLASS_2D,
    }
}

/// dqDenom in 7.12.3 as the number of steps to shift.
pub(super) fn dq_shift(tx_sz: u8) -> u32 {
    match tx_sz {
        TX_32X32 | TX_16X32 | TX_32X16 | TX_16X64 | TX_64X16 => 1,
        TX_64X64 | TX_32X64 | TX_64X32 => 2,
        _ => 0,
    }
}

/// q2 in 7.12.3 when a quantizer matrix is used.
#[inline(always)]
pub(super) fn weigh(q: u32, weight: u8) -> u32 {
    (q * u32::from(weight) + 16) >> 5
}

/// The weights in Quantizer_Matrix for a transform block (7.12.3), or None
/// when no matrix applies: level 15, IDTX and the one-directional transforms.
pub(super) fn qm_weights(qm_level: usize, ptype: usize, tx: usize, tx_type: u8) -> Option<&'static [u8]> {
    if qm_level >= 15 || tx_type >= IDTX {
        return None;
    }
    let tx = tx.min(TX_SIZES_ALL - 1);
    let adjusted = txs(ADJUSTED_TX_SIZE[tx]);
    let area = usize::from(TX_WIDTH[adjusted]) * usize::from(TX_HEIGHT[adjusted]);
    let from = usize::from(QM_OFFSET[tx]);
    QUANTIZER_MATRIX[qm_level][ptype.min(1)].get(from..from + area)
}

/// Dequant in 7.12.3 for one coefficient: `level` is the magnitude of Quant.
#[inline(always)]
pub(super) fn dequant(level: u32, negative: bool, q2: u32, shift: u32, max: i32) -> i32 {
    let dq = ((u64::from(level) * u64::from(q2)) & 0xFF_FFFF) >> shift;
    let dq = dq as i32;
    if negative { -dq.min(max + 1) } else { dq.min(max) }
}

/// The neighbors that the contexts look at for a class of transforms, as distances
/// in `levels`: the three that coeff_br uses (Mag_Ref_Offset_With_Tx_Class)
/// and the two that coeff_base uses in addition (Sig_Ref_Diff_Offset).
pub(super) const fn neighbours(class: usize) -> ([usize; 3], [usize; 2]) {
    let mut three = [0; 3];
    let mut i = 0;
    while i < 3 {
        let d = MAG_REF_OFFSET_WITH_TX_CLASS[class][i];
        three[i] = d[0] as usize * STRIDE + d[1] as usize;
        i += 1;
    }
    let mut two = [0; 2];
    let (mut i, mut n) = (0, 0);
    while i < 5 {
        let d = SIG_REF_DIFF_OFFSET[class][i];
        let at = d[0] as usize * STRIDE + d[1] as usize;
        if at != three[0] && at != three[1] && at != three[2] {
            // The build stops here if one table is not contained in the other.
            two[n] = at;
            n += 1;
        }
        i += 1;
    }
    assert!(n == 2);
    (three, two)
}

/// How far from a position its neighbors are, plus one.
const fn reach(class: usize) -> usize {
    let (three, two) = neighbours(class);
    let mut most = 0;
    let mut i = 0;
    while i < 5 {
        let at = if i < 3 { three[i] } else { two[i - 3] };
        if at > most {
            most = at;
        }
        i += 1;
    }
    most + 1
}

/// The neighbors for each of the three classes, for code that does not know the
/// class until run time.
const NEAR: [([usize; 3], [usize; 2]); 3] = [neighbours(0), neighbours(1), neighbours(2)];

/// The position in `levels` from an entry in the plan.
const AT: u32 = 0x7ff;

/// The position in the transform block from an entry in the plan.
#[inline(always)]
fn pos_of(e: u32) -> usize {
    (e >> 11 & 0x3ff) as usize
}

/// The addition to the context for coeff_base from an entry in the plan.
#[inline(always)]
fn base_of(e: u32) -> u32 {
    e >> 26
}

/// The addition to the context for coeff_br from an entry in the plan.
#[inline(always)]
fn br_of(e: u32) -> u32 {
    7 * (e >> 21 & 3)
}

/// What depends only on where in the transform block a coefficient is,
/// computed once for each transform size and class: one entry for each
/// number in the scan, with the position in `levels` in the low bits (`AT`),
/// then the position in the transform block and the additions to the contexts for
/// coeff_br and coeff_base (8.3.2).
struct Plans {
    all: Vec<u32>,
    /// Where in `all` each plan starts, and how long it is.
    at: [[(usize, usize); 3]; TX_SIZES_ALL],
}

/// An entry in the plan. The kernel in levels.rs does not check the entries, so this rejects
/// a position whose neighbors do not fit in `levels`, and additions to the contexts
/// (`base` for coeff_base and `br` for coeff_br) that point outside the tables.
fn entry(class: u8, at: usize, pos: usize, base: u8, br: usize) -> u32 {
    let reach = [reach(0), reach(1), reach(2)][usize::from(class)];
    assert!(at <= AT as usize && at + reach <= LEVELS, "the place does not fit in levels");
    assert!(pos < FOUND, "the place is outside the transform block");
    assert!(usize::from(base) + 4 < SIG_COEF_CONTEXTS, "the table for coeff_base does not exist");
    assert!(7 * br + 6 < LEVEL_CONTEXTS, "the table for coeff_br does not exist");
    at as u32 | (pos as u32) << 11 | (br as u32) << 21 | u32::from(base) << 26
}

static PLANS: OnceLock<Plans> = OnceLock::new();

impl Plans {
    fn new() -> Self {
        let mut plans = Self { all: Vec::new(), at: [[(0, 0); 3]; TX_SIZES_ALL] };
        for tx in 0..TX_SIZES_ALL {
            let bwl = usize::from(TX_WIDTH_LOG2[txs(ADJUSTED_TX_SIZE[tx])]);
            // One transform type from each class: the scan is the same within the class.
            for (class, tx_type) in [(TX_CLASS_2D, DCT_DCT), (TX_CLASS_HORIZ, H_DCT), (TX_CLASS_VERT, V_DCT)] {
                let from = plans.all.len();
                let mut add = |pos: usize| {
                    let (row, col) = (pos >> bwl, pos & ((1 << bwl) - 1));
                    let base = match class {
                        TX_CLASS_2D if pos == 0 => 0,
                        TX_CLASS_2D => COEFF_BASE_CTX_OFFSET[tx][row.min(4)][col.min(4)],
                        TX_CLASS_VERT => COEFF_BASE_POS_CTX_OFFSET[row.min(2)],
                        _ => COEFF_BASE_POS_CTX_OFFSET[col.min(2)],
                    };
                    let close = match class {
                        TX_CLASS_2D => row < 2 && col < 2,
                        TX_CLASS_HORIZ => col == 0,
                        _ => row == 0,
                    };
                    let br = if pos == 0 {
                        0
                    } else if close {
                        1
                    } else {
                        2
                    };
                    plans.all.push(entry(class, row * STRIDE + col, pos, base, br));
                };
                match get_scan(tx as u8, tx_type) {
                    Scan::Short(scan) => scan.iter().for_each(|&pos| add(usize::from(pos))),
                    Scan::Long(scan) => scan.iter().for_each(|&pos| add(usize::from(pos))),
                }
                plans.at[tx][usize::from(class)] = (from, plans.all.len() - from);
            }
        }
        plans
    }
}

/// The plan for a transform size and a class.
fn plan(tx: usize, class: u8) -> &'static [u32] {
    let plans = PLANS.get_or_init(Plans::new);
    let (from, len) = plans.at[tx.min(TX_SIZES_ALL - 1)][usize::from(class).min(2)];
    &plans.all[from..from + len]
}

/// coeff_br: the rest of a level that is above NUM_BASE_LEVELS. At most four
/// symbols: the level starts at three and grows by at most three at a time.
#[inline(always)]
fn read_range(sym: &mut SymbolDecoder<'_>, cdf: &mut Cdf<4, 4>, mut level: usize) -> usize {
    loop {
        let coeff_br = sym.symbol(cdf);
        level += coeff_br;
        if coeff_br < BR_CDF_SIZE - 1 || level > LEVEL_MAX as usize {
            return level;
        }
    }
}

/// The level of a coefficient in the first pass, any coefficient.
/// `e` is its entry in the plan, and `eob_ctx` the context when it is the
/// last one before eob. The last one and the first one (DC) are read here; those in between
/// are read in `read_levels`, which does the same thing faster.
fn read_level(
    sym: &mut SymbolDecoder<'_>,
    levels: &mut [u16; LEVELS],
    e: u32,
    class: u8,
    eob_ctx: Option<usize>,
    eob_cdfs: &mut [Cdf<3, 4>; SIG_COEF_CONTEXTS_EOB],
    base_cdfs: &mut [Cdf<4, 4>; SIG_COEF_CONTEXTS],
    br_cdfs: &mut [Cdf<4, 4>; LEVEL_CONTEXTS],
) -> usize {
    let (three, two) = NEAR[usize::from(class).min(2)];
    let at = (e & AT) as usize;
    let near = |d: usize| u32::from(levels[at + d]);
    let sum3 = near(three[0]) + near(three[1]) + near(three[2]);
    let mut level = match eob_ctx {
        // 8.3.2: coeff_base_eob
        Some(ctx) => sym.symbol(&mut eob_cdfs[ctx]) + 1,
        // 8.3.2: coeff_base
        None => {
            let sum5 = sum3 + near(two[0]) + near(two[1]);
            let mag = (((sum5 >> 8) + 1) >> 1).min(4);
            // The top left position has its own context in the 2D class.
            let ctx = if at == 0 && class == TX_CLASS_2D { 0 } else { mag + base_of(e) };
            sym.symbol(&mut base_cdfs[ctx as usize])
        }
    };
    if level > NUM_BASE_LEVELS as usize {
        // 8.3.2: coeff_br. The levels are at most 15 here, so Min in the standard does nothing.
        let mag = (((sum3 & 0xff) + 1) >> 1).min(6);
        level = read_range(sym, &mut br_cdfs[(mag + br_of(e)) as usize], level);
    }
    levels[at] = (level | level.min(3) << 8) as u16;
    level
}

/// The first pass in coeffs for the coefficients between the first one
/// (DC) and the last one before eob, from the back. `plan` is their entries. Puts
/// the levels in `levels` and the entries of those that are not zero after the `count`
/// already in `found`, and returns how many are there afterwards.
///
/// The loop is the hottest in the decoder. It is separate, with its own copy of
/// the symbol decoder and the class known at build time, so that what changes for
/// each symbol can stay in registers.
#[inline(always)]
fn levels_between<const CLASS: usize, const UPDATE: bool>(
    sym: &mut SymbolDecoder<'_>,
    levels: &mut [u16; LEVELS],
    found: &mut [u32; FOUND],
    mut count: usize,
    plan: &[u32],
    base_cdfs: &mut [Cdf<4, 4>; SIG_COEF_CONTEXTS],
    br_cdfs: &mut [Cdf<4, 4>; LEVEL_CONTEXTS],
) -> usize {
    let (three, two) = const { neighbours(CLASS) };
    let reach = const { reach(CLASS) };
    let mut s = sym.clone();
    for &e in plan.iter().rev() {
        let at = (e & AT) as usize;
        let near = &mut levels[at..at + reach];
        let sum3 = u32::from(near[three[0]]) + u32::from(near[three[1]]) + u32::from(near[three[2]]);
        let sum5 = sum3 + u32::from(near[two[0]]) + u32::from(near[two[1]]);
        // 8.3.2: coeff_base. The sum of Min( the level, 3 ) is in the high bits.
        let ctx = ((sum5 + 0x100) >> 9).min(4) + base_of(e);
        let mut level = s.read::<4, 4, UPDATE>(&mut base_cdfs[ctx as usize]);
        near[0] = if level > NUM_BASE_LEVELS as usize {
            // 8.3.2: coeff_br
            let mag = (((sum3 & 0xff) + 1) >> 1).min(6);
            let cdf = &mut br_cdfs[(mag + br_of(e)) as usize];
            loop {
                let coeff_br = s.read::<4, 4, UPDATE>(cdf);
                level += coeff_br;
                if coeff_br < BR_CDF_SIZE - 1 || level > LEVEL_MAX as usize {
                    break;
                }
            }
            (level | 0x300) as u16
        } else {
            (level * 0x101) as u16
        };
        found[count & (FOUND - 1)] = e;
        count += usize::from(level != 0);
    }
    *sym = s;
    count
}

type LevelCdfs<'a> = (&'a mut [Cdf<4, 4>; SIG_COEF_CONTEXTS], &'a mut [Cdf<4, 4>; LEVEL_CONTEXTS]);

/// `levels_between` built for all processors.
#[inline(never)]
fn read_levels<const CLASS: usize>(sym: &mut SymbolDecoder<'_>, work: &mut Work, count: usize, plan: &[u32], cdfs: LevelCdfs<'_>) -> usize {
    if sym.updates() {
        levels_between::<CLASS, true>(sym, &mut work.levels, &mut work.found, count, plan, cdfs.0, cdfs.1)
    } else {
        levels_between::<CLASS, false>(sym, &mut work.levels, &mut work.found, count, plan, cdfs.0, cdfs.1)
    }
}

/// `levels_between` for processors with BMI2 and LZCNT: the handwritten
/// loop when the tables adapt, as they almost always do.
#[cfg(target_arch = "x86_64")]
#[inline(never)]
#[target_feature(enable = "avx2,bmi1,bmi2,lzcnt")]
fn read_levels_fast<const CLASS: usize>(sym: &mut SymbolDecoder<'_>, work: &mut Work, count: usize, plan: &'static [u32], cdfs: LevelCdfs<'_>) -> usize {
    if sym.updates() {
        // SAFETY: the processor has what is required, and the entries come from `plan`.
        unsafe { super::levels::levels::<CLASS>(sym, work, count, plan, cdfs.0, cdfs.1) }
    } else {
        levels_between::<CLASS, false>(sym, &mut work.levels, &mut work.found, count, plan, cdfs.0, cdfs.1)
    }
}

/// Chooses the build by processor.
#[inline(always)]
fn levels_by_cpu<const CLASS: usize>(sym: &mut SymbolDecoder<'_>, work: &mut Work, count: usize, plan: &'static [u32], cdfs: LevelCdfs<'_>) -> usize {
    #[cfg(target_arch = "x86_64")]
    if cpu::level() == cpu::Level::Avx2 {
        // SAFETY: cpu::level() has seen that the processor has what the build requires.
        return unsafe { read_levels_fast::<CLASS>(sym, work, count, plan, cdfs) };
    }
    read_levels::<CLASS>(sym, work, count, plan, cdfs)
}

/// The rest of a level that is above LEVEL_MAX: the Golomb code in 5.11.39. Takes and
/// returns the decoder by value, so that the loop in `signs` can keep it in registers.
#[cold]
#[inline(never)]
fn golomb(mut s: SymbolDecoder<'_>) -> (SymbolDecoder<'_>, Option<u32>) {
    let mut length = 0;
    loop {
        length += 1;
        if s.bool() {
            break;
        }
        if length == GOLOMB_MAX {
            return (s, None);
        }
    }
    let level = ((1 << (length - 1)) | s.literal(length - 1)) + LEVEL_MAX;
    (s, Some(level & 0xF_FFFF))
}

/// The second pass in coeffs: the signs and the rest of the large levels,
/// from the front, only for those that are not zero. Puts the dequantized
/// coefficients in `out`, as long as `found`, and zeroes `levels` for the next transform block.
/// Returns culLevel and dcCategory.
#[inline(always)]
fn signs(
    sym: &mut SymbolDecoder<'_>,
    levels: &mut [u16; LEVELS],
    found: &[u32],
    t: &TxInfo,
    dc_sign_cdf: &mut Cdf<2, 2>,
    out: &mut [Coef],
) -> Result<(u32, u8), Error> {
    let mut found = found;
    let mut out = out;
    let mut dc = (0, 0);
    // DC is last in `found` if it is not zero, and has its own sign and
    // its own quantization.
    if let (Some((&e, rest)), Some(first)) = (found.split_last(), out.first_mut())
        && pos_of(e) == 0
    {
        let mut level = u32::from(std::mem::take(&mut levels[0]) & 0xff);
        let negative = sym.symbol(dc_sign_cdf) != 0;
        if level > LEVEL_MAX {
            let more;
            (*sym, more) = golomb(sym.clone());
            level = more.ok_or_else(|| too_long(levels))?;
        }
        let q2 = t.qm.map_or(t.dc_q, |matrix| weigh(t.dc_q, matrix[0]));
        *first = Coef::new(0, dequant(level, negative, q2, t.dq_shift, t.max));
        if rest.is_empty() {
            *first = first.ending();
        }
        dc = (level, if negative { 1 } else { 2 });
        found = rest;
        out = &mut out[1..];
    }
    let ac = match t.qm {
        Some(matrix) => ac_signs(sym, levels, found, t, |pos| weigh(t.ac_q, matrix[pos]), out),
        None => ac_signs(sym, levels, found, t, |_| t.ac_q, out),
    };
    match ac {
        Some(cul_level) => Ok((dc.0 + cul_level, dc.1)),
        None => Err(too_long(levels)),
    }
}

/// The error for a Golomb code that does not end. What remains in `levels` must
/// not follow along to the next block.
#[cold]
fn too_long(levels: &mut [u16; LEVELS]) -> Error {
    levels.fill(0);
    Error::Invalid("too long a golomb code in a coefficient")
}

/// `signs` for all but DC. Returns the sum of the levels, or None if a
/// Golomb code is too long.
#[inline(always)]
fn ac_signs(
    sym: &mut SymbolDecoder<'_>,
    levels: &mut [u16; LEVELS],
    found: &[u32],
    t: &TxInfo,
    q2: impl Fn(usize) -> u32,
    out: &mut [Coef],
) -> Option<u32> {
    let mut s = sym.clone();
    let (shift, max) = (t.dq_shift, t.max);
    let mut cul_level = 0;
    for (&e, out) in found.iter().rev().zip(out.iter_mut()) {
        let (at, pos) = ((e & AT) as usize, pos_of(e));
        let mut level = u32::from(std::mem::take(&mut levels[at]) & 0xff);
        let negative = s.bool();
        if level > LEVEL_MAX {
            let more;
            (s, more) = golomb(s);
            level = more?;
        }
        cul_level += level;
        // 7.12.3, step 1
        *out = Coef::new(pos, dequant(level, negative, q2(pos), shift, max));
    }
    if let Some(last) = out.last_mut() {
        *last = last.ending();
    }
    *sym = s;
    Some(cul_level)
}

/// `signs` built for all processors.
#[inline(never)]
fn read_signs(
    sym: &mut SymbolDecoder<'_>,
    levels: &mut [u16; LEVELS],
    found: &[u32],
    t: &TxInfo,
    dc_sign_cdf: &mut Cdf<2, 2>,
    out: &mut [Coef],
) -> Result<(u32, u8), Error> {
    signs(sym, levels, found, t, dc_sign_cdf, out)
}

/// `signs` built for processors with BMI2 and LZCNT.
#[cfg(target_arch = "x86_64")]
#[inline(never)]
#[target_feature(enable = "avx2,bmi1,bmi2,lzcnt")]
fn read_signs_fast(
    sym: &mut SymbolDecoder<'_>,
    levels: &mut [u16; LEVELS],
    found: &[u32],
    t: &TxInfo,
    dc_sign_cdf: &mut Cdf<2, 2>,
    out: &mut [Coef],
) -> Result<(u32, u8), Error> {
    signs(sym, levels, found, t, dc_sign_cdf, out)
}

/// The contexts along an edge of a transform block: all bits set, and
/// the number of positive DCs minus the number of negative ones.
#[inline(always)]
fn edge(cells: &[u8]) -> (u8, i32) {
    const ONES: u64 = 0x0101_0101_0101_0101;
    let word = |v: u64| {
        let count = |bit: u32| ((v >> bit & ONES).wrapping_mul(ONES) >> 56) as i32;
        let any = v | v >> 32;
        let any = any | any >> 16;
        ((any | any >> 8) as u8, count(7) - count(6))
    };
    // The edge is 1, 2, 4, 8 or 16 cells, except where the picture ends.
    match *cells {
        [a] => word(a.into()),
        [a, b] => word(u16::from_le_bytes([a, b]).into()),
        [a, b, c, d] => word(u32::from_le_bytes([a, b, c, d]).into()),
        [a, b, c, d, e, f, g, h] => word(u64::from_le_bytes([a, b, c, d, e, f, g, h])),
        _ => {
            let (words, rest) = cells.as_chunks::<8>();
            let all = words.iter().map(|&v| u64::from_le_bytes(v)).chain(rest.iter().map(|&v| v.into()));
            all.map(word).fold((0, 0), |sum, one| (sum.0 | one.0, sum.1 + one.1))
        }
    }
}

/// `fill` without a call for the lengths a transform block has.
#[inline(always)]
pub(super) fn put_all(cells: &mut [u8], value: u8) {
    #[inline(always)]
    fn exactly<const N: usize>(cells: &mut [u8], value: u8) {
        if let Some(cells) = cells.first_chunk_mut::<N>() {
            *cells = [value; N];
        }
    }
    match cells.len() {
        1 => exactly::<1>(cells, value),
        2 => exactly::<2>(cells, value),
        4 => exactly::<4>(cells, value),
        8 => exactly::<8>(cells, value),
        16 => exactly::<16>(cells, value),
        32 => exactly::<32>(cells, value),
        _ => cells.fill(value),
    }
}

impl TileParser<'_> {
    /// 5.11.39. `x4` and `y4` are startX / 4 and startY / 4. Returns eob and
    /// PlaneTxType, and appends the coefficients to `coefs`.
    pub(super) fn coeffs(&mut self, b: &Block, plane: usize, x4: usize, y4: usize, tx_sz: u8, coefs: &mut Vec<Coef>) -> Result<(usize, u8), Error> {
        let tx = txs(tx_sz);
        let (sx, sy) = if plane == 0 { (0, 0) } else { (self.sub_x, self.sub_y) };
        let (w, h) = (usize::from(TX_WIDTH[tx]), usize::from(TX_HEIGHT[tx]));
        let (w4, h4) = (w >> 2, h >> 2);
        // The positions in the contexts above and to the left. The whole block
        // is written, but only what lies in the picture is read (8.3.2).
        let len = self.above_coef[plane].len();
        let a0 = x4.saturating_sub(self.mi_col_start >> sx).min(len);
        let a1 = (a0 + w4).min(len);
        let a_in = (a0 + w4.min((self.mi_cols >> sx).saturating_sub(x4))).min(len);
        let l0 = y4 & (SB4_MAX - 1);
        let l1 = (l0 + h4).min(SB4_MAX);
        let l_in = (l0 + h4.min((self.mi_rows >> sy).saturating_sub(y4))).min(SB4_MAX);

        let above = edge(&self.above_coef[plane][a0..a_in]);
        let left = edge(&self.left_coef[plane][l0..l_in]);
        // 8.3.2: all_zero
        let ctx = {
            let plane_size = bsz(SUBSAMPLED_SIZE[bsz(b.mi_size)][sx][sy]);
            let bw = 4 * usize::from(NUM_4X4_BLOCKS_WIDE[plane_size]);
            let bh = 4 * usize::from(NUM_4X4_BLOCKS_HIGH[plane_size]);
            if plane == 0 {
                if bw == w && bh == h {
                    0
                } else {
                    // The largest level is zero, at most three or more: that shows
                    // in the bits that are set in any of them.
                    let size = |any: u8| usize::from(any & 0x3f != 0) + usize::from(any & 0x3c != 0);
                    [[1, 2, 3], [2, 4, 5], [3, 5, 6]][size(above.0)][size(left.0)]
                }
            } else {
                7 + usize::from(above.0 != 0) + usize::from(left.0 != 0) + if bw * bh > w * h { 3 } else { 0 }
            }
        };
        let tx_sz_ctx = (usize::from(TX_SIZE_SQR[tx]) + usize::from(TX_SIZE_SQR_UP[tx]) + 1) >> 1;
        if self.sym.symbol(&mut self.cdfs.txb_skip[tx_sz_ctx][ctx]) != 0 {
            if plane == 0 {
                self.set_tx_types(x4, y4, w4, h4, DCT_DCT);
            }
            self.set_coef_contexts(plane, [a0, a1, l0, l1], 0, 0);
            return Ok((0, DCT_DCT));
        }

        if plane == 0 {
            self.transform_type(b, x4, y4, tx);
        }
        let tx_type = self.compute_tx_type(b, plane, tx, x4, y4);
        let class = get_tx_class(tx_type);
        let ptype = usize::from(plane > 0);

        // eob
        let log2w = usize::from(TX_WIDTH_LOG2[tx]);
        let log2h = usize::from(TX_HEIGHT_LOG2[tx]);
        let eob_ctx = usize::from(class != TX_CLASS_2D);
        let cdfs = &mut *self.cdfs;
        let eob_pt = 1 + match log2w.min(5) + log2h.min(5) - 4 {
            0 => self.sym.symbol(&mut cdfs.eob_pt_16[ptype][eob_ctx]),
            1 => self.sym.symbol(&mut cdfs.eob_pt_32[ptype][eob_ctx]),
            2 => self.sym.symbol(&mut cdfs.eob_pt_64[ptype][eob_ctx]),
            3 => self.sym.symbol(&mut cdfs.eob_pt_128[ptype][eob_ctx]),
            4 => self.sym.symbol(&mut cdfs.eob_pt_256[ptype][eob_ctx]),
            5 => self.sym.symbol(&mut cdfs.eob_pt_512[ptype]),
            _ => self.sym.symbol(&mut cdfs.eob_pt_1024[ptype]),
        };
        let mut eob = if eob_pt < 2 { eob_pt } else { (1 << (eob_pt - 2)) + 1 };
        if eob_pt >= 3 {
            let shift = eob_pt - 3;
            if self.sym.symbol(&mut cdfs.eob_extra[tx_sz_ctx][ptype][shift.min(8)]) != 0 {
                eob += 1 << shift;
            }
            for i in 1..eob_pt - 2 {
                if self.sym.literal(1) != 0 {
                    eob += 1 << (eob_pt - 3 - i);
                }
            }
        }

        // 8.3.2: dc_sign
        let dc_sign_ctx = match above.1 + left.1 {
            ..0 => 1,
            0 => 0,
            _ => 2,
        };

        let adjusted = txs(ADJUSTED_TX_SIZE[tx]);
        let bwl = usize::from(TX_WIDTH_LOG2[adjusted]);
        let area = usize::from(TX_HEIGHT[adjusted]) << bwl;
        // 7.12.3: the matrix does not apply to IDTX and the transforms that only go in one direction.
        let qm = qm_weights(usize::from(self.quant.qm_level[plane]), ptype, tx, tx_type);
        let info = TxInfo {
            tx,
            ptype,
            tx_sz_ctx,
            class,
            area,
            dc_sign_ctx,
            dc_q: self.quant.dc[plane],
            ac_q: self.quant.ac[plane],
            qm,
            dq_shift: dq_shift(tx as u8),
            max: (1 << (7 + self.bit_depth)) - 1,
        };
        let (eob, cul_level, dc_category) = self.read_coefs(eob, &info, coefs)?;
        self.set_coef_contexts(plane, [a0, a1, l0, l1], cul_level.min(63) as u8, dc_category);
        Ok((eob, tx_type))
    }

    /// The two passes in coeffs: first the levels from the back, then the signs
    /// and the rest of the large levels from the front. Returns eob, culLevel
    /// and dcCategory.
    fn read_coefs(&mut self, eob: usize, t: &TxInfo, coefs: &mut Vec<Coef>) -> Result<(usize, u32, u8), Error> {
        let plan = plan(t.tx, t.class);
        let eob = eob.clamp(1, plan.len().min(t.area).min(FOUND));
        let plan = &plan[..eob];
        let last = eob - 1;
        let cdfs = &mut *self.cdfs;
        let eob_cdfs = &mut cdfs.coeff_base_eob[t.tx_sz_ctx][t.ptype];
        let base_cdfs = &mut cdfs.coeff_base[t.tx_sz_ctx][t.ptype];
        let br_cdfs = &mut cdfs.coeff_br[t.tx_sz_ctx.min(3)][t.ptype];
        let (sym, work) = (&mut self.sym, &mut *self.work);

        // The last one before eob is never zero.
        let eob_ctx = if last == 0 {
            0
        } else if last <= t.area / 8 {
            1
        } else if last <= t.area / 4 {
            2
        } else {
            3
        };
        read_level(sym, &mut work.levels, plan[last], t.class, Some(eob_ctx), eob_cdfs, base_cdfs, br_cdfs);
        work.found[0] = plan[last];
        let mut count = 1;
        if last > 1 {
            let middle = &plan[1..last];
            let cdfs = (&mut *base_cdfs, &mut *br_cdfs);
            count = match t.class {
                TX_CLASS_2D => levels_by_cpu::<{ TX_CLASS_2D as usize }>(sym, work, count, middle, cdfs),
                TX_CLASS_HORIZ => levels_by_cpu::<{ TX_CLASS_HORIZ as usize }>(sym, work, count, middle, cdfs),
                _ => levels_by_cpu::<{ TX_CLASS_VERT as usize }>(sym, work, count, middle, cdfs),
            };
        }
        if last > 0 {
            let level = read_level(sym, &mut work.levels, plan[0], t.class, None, eob_cdfs, base_cdfs, br_cdfs);
            work.found[count.min(FOUND - 1)] = plan[0];
            count += usize::from(level != 0);
        }

        let start = coefs.len();
        let dc_sign_cdf = &mut cdfs.dc_sign[t.ptype][t.dc_sign_ctx];
        let (levels, found) = (&mut work.levels, &work.found[..count.min(eob)]);
        coefs.resize(start + found.len(), Coef::default());
        let out = &mut coefs[start..];
        #[cfg(target_arch = "x86_64")]
        if cpu::level() == cpu::Level::Avx2 {
            // SAFETY: cpu::level() has seen that the processor has what the build requires.
            let (cul_level, dc_category) = unsafe { read_signs_fast(sym, levels, found, t, dc_sign_cdf, out) }?;
            return Ok((eob, cul_level, dc_category));
        }
        let (cul_level, dc_category) = read_signs(sym, levels, found, t, dc_sign_cdf, out)?;
        Ok((eob, cul_level, dc_category))
    }

    /// AboveLevelContext, AboveDcContext, LeftLevelContext and LeftDcContext
    /// after a transform block. `at` is where the block starts and ends in them.
    fn set_coef_contexts(&mut self, plane: usize, at: [usize; 4], cul_level: u8, dc_category: u8) {
        let [a0, a1, l0, l1] = at;
        let value = cul_level | dc_category << 6;
        put_all(&mut self.above_coef[plane][a0..a1], value);
        put_all(&mut self.left_coef[plane][l0..l1], value);
    }

    /// TxTypes for a luma transform block.
    fn set_tx_types(&mut self, x4: usize, y4: usize, w4: usize, h4: usize, tx_type: u8) {
        let x0 = x4 & (SB4_MAX - 1);
        let x1 = (x0 + w4).min(SB4_MAX);
        for j in 0..h4 {
            put_all(&mut self.tx_types[(y4 + j) & (SB4_MAX - 1)][x0..x1], tx_type);
        }
    }

    /// 5.11.47
    fn transform_type(&mut self, b: &Block, x4: usize, y4: usize, tx: usize) {
        let hdr = self.hdr;
        let set = self.get_tx_set(b, tx);
        let qindex = if hdr.segmentation_enabled {
            hdr.get_qindex(true, usize::from(b.segment_id), self.current_q_index)
        } else {
            hdr.base_q_idx
        };
        let tx_type = if set > 0 && qindex > 0 {
            // 8.3.2: the tables have one row for each Tx_Size_Sqr that can have the set.
            let sqr = usize::from(TX_SIZE_SQR[tx]);
            if b.is_inter {
                match set {
                    TX_SET_INTER_1 => TX_TYPE_INTER_INV_SET1[self.sym.symbol(&mut self.cdfs.inter_tx_type_set1[sqr.min(1)]).min(15)],
                    TX_SET_INTER_2 => TX_TYPE_INTER_INV_SET2[self.sym.symbol(&mut self.cdfs.inter_tx_type_set2).min(11)],
                    _ => TX_TYPE_INTER_INV_SET3[self.sym.symbol(&mut self.cdfs.inter_tx_type_set3[sqr.min(3)]).min(1)],
                }
            } else {
                let intra_dir = if b.use_filter_intra {
                    FILTER_INTRA_MODE_TO_INTRA_DIR[usize::from(b.filter_intra_mode).min(INTRA_FILTER_MODES - 1)]
                } else {
                    b.y_mode
                };
                let intra_dir = usize::from(intra_dir).min(INTRA_MODES - 1);
                if set == TX_SET_INTRA_1 {
                    TX_TYPE_INTRA_INV_SET1[self.sym.symbol(&mut self.cdfs.intra_tx_type_set1[sqr.min(1)][intra_dir]).min(6)]
                } else {
                    TX_TYPE_INTRA_INV_SET2[self.sym.symbol(&mut self.cdfs.intra_tx_type_set2[sqr.min(2)][intra_dir]).min(4)]
                }
            }
        } else {
            DCT_DCT
        };
        let w4 = usize::from(TX_WIDTH[tx]) >> 2;
        let h4 = usize::from(TX_HEIGHT[tx]) >> 2;
        self.set_tx_types(x4, y4, w4, h4, tx_type);
    }

    /// 5.11.40
    fn compute_tx_type(&self, b: &Block, plane: usize, tx: usize, block_x: usize, block_y: usize) -> u8 {
        if b.lossless || TX_SIZE_SQR_UP[tx] > TX_32X32 {
            return DCT_DCT;
        }
        let at = |y4: usize, x4: usize| self.tx_types[y4 & (SB4_MAX - 1)][x4 & (SB4_MAX - 1)] & 15;
        if plane == 0 {
            return at(block_y, block_x);
        }
        let tx_set = usize::from(self.get_tx_set(b, tx));
        let (tx_type, in_set) = if b.is_inter {
            let x4 = b.mi_col.max(block_x << self.sub_x);
            let y4 = b.mi_row.max(block_y << self.sub_y);
            let tx_type = at(y4, x4);
            (tx_type, TX_TYPE_IN_SET_INTER[tx_set.min(TX_SET_TYPES_INTER - 1)][usize::from(tx_type)])
        } else {
            let tx_type = MODE_TO_TXFM[usize::from(b.uv_mode).min(UV_INTRA_MODES_CFL_ALLOWED - 1)];
            (tx_type, TX_TYPE_IN_SET_INTRA[tx_set.min(TX_SET_TYPES_INTRA - 1)][usize::from(tx_type) & 15])
        };
        if in_set != 0 { tx_type } else { DCT_DCT }
    }

    /// 5.11.48
    fn get_tx_set(&self, b: &Block, tx: usize) -> u8 {
        let tx_sz_sqr = TX_SIZE_SQR[tx];
        let tx_sz_sqr_up = TX_SIZE_SQR_UP[tx];
        if tx_sz_sqr_up > TX_32X32 {
            return TX_SET_DCTONLY;
        }
        if b.is_inter {
            if self.hdr.reduced_tx_set || tx_sz_sqr_up == TX_32X32 {
                TX_SET_INTER_3
            } else if tx_sz_sqr == TX_16X16 {
                TX_SET_INTER_2
            } else {
                TX_SET_INTER_1
            }
        } else if tx_sz_sqr_up == TX_32X32 {
            TX_SET_DCTONLY
        } else if self.hdr.reduced_tx_set || tx_sz_sqr == TX_16X16 {
            TX_SET_INTRA_2
        } else {
            TX_SET_INTRA_1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Random numbers that are the same every time.
    fn next(seed: &mut u64) -> u64 {
        *seed ^= *seed << 13;
        *seed ^= *seed >> 7;
        *seed ^= *seed << 17;
        *seed
    }

    /// Tables where all symbols are equally likely from the start.
    fn even<const N: usize, const L: usize, const K: usize>() -> [Cdf<N, L>; K] {
        let row: Vec<u16> = (1..=N).map(|i| (32768 * i / N) as u16).chain([0]).collect();
        [Cdf::new(&row); K]
    }

    type Tables = ([Cdf<3, 4>; SIG_COEF_CONTEXTS_EOB], [Cdf<4, 4>; SIG_COEF_CONTEXTS], [Cdf<4, 4>; LEVEL_CONTEXTS]);

    /// The coefficients between the first and the last, one at a time with the
    /// general function.
    fn one_by_one(sym: &mut SymbolDecoder<'_>, levels: &mut [u16; LEVELS], found: &mut [u32; FOUND], plan: &[u32], class: u8, t: &mut Tables) -> usize {
        let mut count = 1;
        for c in (1..plan.len() - 1).rev() {
            let level = read_level(sym, levels, plan[c], class, None, &mut t.0, &mut t.1, &mut t.2);
            found[count] = plan[c];
            count += usize::from(level != 0);
        }
        count
    }

    #[test]
    fn slingan_ger_samma_nivåer_som_en_koefficient_i_taget() {
        let mut seed = 0x9e37_79b9_7f4a_7c15u64;
        for round in 0..600 {
            let tx = (next(&mut seed) % TX_SIZES_ALL as u64) as usize;
            let class = (round % 3) as u8;
            let whole = plan(tx, class);
            let eob = 1 + (next(&mut seed) as usize % whole.len());
            let plan = &whole[..eob];
            if eob < 3 {
                continue;
            }
            // Sometimes mostly zeros and sometimes mostly high levels: data with few ones gives zeros.
            let thin = next(&mut seed) % 4;
            // Every other tile ends in the middle, and zeros are then read.
            let len = if round % 2 == 0 { 4096 } else { next(&mut seed) % 200 };
            let data: Vec<u8> = (0..len).map(|_| (next(&mut seed) & next(&mut seed) >> (8 * thin)) as u8).collect();
            let update = round % 5 != 0;

            let mut want = (SymbolDecoder::new(&data, !update), Box::new([0u16; LEVELS]), Box::new([0u32; FOUND]), (even(), even(), even()));
            let count = one_by_one(&mut want.0, &mut want.1, &mut want.2, plan, class, &mut want.3);

            #[cfg(target_arch = "x86_64")]
            let builds: &[bool] = if cpu::best() == cpu::Level::Avx2 { &[false, true] } else { &[false] };
            #[cfg(not(target_arch = "x86_64"))]
            let builds: &[bool] = &[false];
            for &fast in builds {
                let mut sym = SymbolDecoder::new(&data, !update);
                let mut work = Work::new();
                let mut t: Tables = (even(), even(), even());
                let middle = &plan[1..eob - 1];
                let run = |class: u8, sym: &mut SymbolDecoder<'_>, work: &mut Work, t: &mut Tables| {
                    let cdfs = (&mut t.1, &mut t.2);
                    #[cfg(target_arch = "x86_64")]
                    if fast {
                        // SAFETY: only when the processor has what the build requires.
                        return unsafe {
                            match class {
                                TX_CLASS_2D => read_levels_fast::<{ TX_CLASS_2D as usize }>(sym, work, 1, middle, cdfs),
                                TX_CLASS_HORIZ => read_levels_fast::<{ TX_CLASS_HORIZ as usize }>(sym, work, 1, middle, cdfs),
                                _ => read_levels_fast::<{ TX_CLASS_VERT as usize }>(sym, work, 1, middle, cdfs),
                            }
                        };
                    }
                    match class {
                        TX_CLASS_2D => read_levels::<{ TX_CLASS_2D as usize }>(sym, work, 1, middle, cdfs),
                        TX_CLASS_HORIZ => read_levels::<{ TX_CLASS_HORIZ as usize }>(sym, work, 1, middle, cdfs),
                        _ => read_levels::<{ TX_CLASS_VERT as usize }>(sym, work, 1, middle, cdfs),
                    }
                };
                let got = run(class, &mut sym, &mut work, &mut t);
                let what = format!("omgång {round}, tx {tx}, klass {class}, eob {eob}, snabb {fast}");
                assert_eq!(got, count, "antal, {what}");
                assert_eq!(work.found[1..got], want.2[1..count], "funna, {what}");
                assert!(work.levels[..] == want.1[..], "nivåer, {what}");
                assert!(t == want.3, "tabeller, {what}");
                assert_eq!(sym.consumed(), want.0.consumed(), "förbrukat, {what}");
                let mut same = want.0.clone();
                assert_eq!(sym.literal(24), same.literal(24), "avkodarens läge, {what}");
            }
        }
    }

    #[test]
    fn en_post_med_fel_plats_eller_tabell_nekas() {
        let ok = |class: u8, at: usize, pos: usize, base: u8, br: usize| std::panic::catch_unwind(|| entry(class, at, pos, base, br)).is_ok();
        for class in 0..3 {
            let last = (LEVELS - [reach(0), reach(1), reach(2)][usize::from(class)]).min(AT as usize);
            let (base, br) = ((SIG_COEF_CONTEXTS - 5) as u8, LEVEL_CONTEXTS / 7 - 1);
            assert!(ok(class, last, FOUND - 1, base, br), "det sista som ryms, klass {class}");
            assert!(!ok(class, last + 1, 0, 0, 0), "plats, klass {class}");
            assert!(!ok(class, 0, FOUND, 0, 0), "plats i transformblocket, klass {class}");
            assert!(!ok(class, 0, 0, base + 1, 0), "tabell för coeff_base, klass {class}");
            assert!(!ok(class, 0, 0, 0, br + 1), "tabell för coeff_br, klass {class}");
        }
    }

    #[test]
    fn planen_följer_avsökningen_och_håller_sig_i_levels() {
        for tx in 0..TX_SIZES_ALL {
            let adjusted = txs(ADJUSTED_TX_SIZE[tx]);
            let (bwl, height) = (usize::from(TX_WIDTH_LOG2[adjusted]), usize::from(TX_HEIGHT[adjusted]));
            for class in [TX_CLASS_2D, TX_CLASS_HORIZ, TX_CLASS_VERT] {
                let plan = plan(tx, class);
                assert_eq!(plan.len(), height << bwl, "tx {tx}, klass {class}");
                let reach = [reach(0), reach(1), reach(2)][usize::from(class)];
                let mut seen = vec![false; LEVELS];
                for (c, &e) in plan.iter().enumerate() {
                    let at = (e & AT) as usize;
                    assert!(at + reach <= LEVELS && at % STRIDE < 1 << bwl && at / STRIDE < height);
                    assert!(!std::mem::replace(&mut seen[at], true), "samma plats två gånger");
                    assert_eq!(at == 0, c == 0);
                    assert!(base_of(e) as usize + 4 < SIG_COEF_CONTEXTS && br_of(e) as usize + 6 < LEVEL_CONTEXTS);
                    assert_eq!(at, (pos_of(e) >> bwl) * STRIDE + (pos_of(e) & ((1 << bwl) - 1)));
                }
            }
        }
    }
}
