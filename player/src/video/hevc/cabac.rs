//! The arithmetic decoder (ITU-T H.265, 9.3). The tables are taken from
//! the text of the standard with a script, not written by hand.
use std::hint::select_unpredictable;

/// Where the contexts of each syntax element begin.
pub const SAO_MERGE: usize = 0;
pub const SAO_TYPE: usize = SAO_MERGE + 1;
pub const SPLIT_CU: usize = SAO_TYPE + 1;
pub const CU_TRANSQUANT_BYPASS: usize = SPLIT_CU + 3;
pub const CU_SKIP: usize = CU_TRANSQUANT_BYPASS + 1;
pub const PRED_MODE: usize = CU_SKIP + 3;
pub const PART_MODE: usize = PRED_MODE + 1;
pub const PREV_INTRA_LUMA_PRED: usize = PART_MODE + 4;
pub const INTRA_CHROMA_PRED_MODE: usize = PREV_INTRA_LUMA_PRED + 1;
pub const RQT_ROOT_CBF: usize = INTRA_CHROMA_PRED_MODE + 1;
pub const MERGE_FLAG: usize = RQT_ROOT_CBF + 1;
pub const MERGE_IDX: usize = MERGE_FLAG + 1;
pub const INTER_PRED_IDC: usize = MERGE_IDX + 1;
pub const REF_IDX: usize = INTER_PRED_IDC + 5;
pub const MVP_FLAG: usize = REF_IDX + 2;
pub const SPLIT_TRANSFORM: usize = MVP_FLAG + 1;
pub const CBF_LUMA: usize = SPLIT_TRANSFORM + 3;
pub const CBF_CHROMA: usize = CBF_LUMA + 2;
pub const ABS_MVD_GREATER0: usize = CBF_CHROMA + 5;
pub const ABS_MVD_GREATER1: usize = ABS_MVD_GREATER0 + 1;
pub const CU_QP_DELTA_ABS: usize = ABS_MVD_GREATER1 + 1;
pub const TRANSFORM_SKIP: usize = CU_QP_DELTA_ABS + 2;
pub const LAST_X_PREFIX: usize = TRANSFORM_SKIP + 2;
pub const LAST_Y_PREFIX: usize = LAST_X_PREFIX + 18;
pub const CODED_SUB_BLOCK: usize = LAST_Y_PREFIX + 18;
pub const SIG_COEFF: usize = CODED_SUB_BLOCK + 4;
pub const GREATER1: usize = SIG_COEFF + 44;
pub const GREATER2: usize = GREATER1 + 24;
pub const EXPLICIT_RDPCM: usize = GREATER2 + 6;
pub const EXPLICIT_RDPCM_DIR: usize = EXPLICIT_RDPCM + 2;
pub const CU_CHROMA_QP_OFFSET_FLAG: usize = EXPLICIT_RDPCM_DIR + 2;
pub const CU_CHROMA_QP_OFFSET_IDX: usize = CU_CHROMA_QP_OFFSET_FLAG + 1;
pub const LOG2_RES_SCALE_ABS: usize = CU_CHROMA_QP_OFFSET_IDX + 1;
pub const RES_SCALE_SIGN: usize = LOG2_RES_SCALE_ABS + 8;
pub const CONTEXTS: usize = RES_SCALE_SIGN + 2;

/// Table 9-52: rangeTabLps[ pStateIdx ][ qRangeIdx ].
const RANGE_LPS: [[u8; 4]; 64] = [
    [128, 176, 208, 240],
    [128, 167, 197, 227],
    [128, 158, 187, 216],
    [123, 150, 178, 205],
    [116, 142, 169, 195],
    [111, 135, 160, 185],
    [105, 128, 152, 175],
    [100, 122, 144, 166],
    [95, 116, 137, 158],
    [90, 110, 130, 150],
    [85, 104, 123, 142],
    [81, 99, 117, 135],
    [77, 94, 111, 128],
    [73, 89, 105, 122],
    [69, 85, 100, 116],
    [66, 80, 95, 110],
    [62, 76, 90, 104],
    [59, 72, 86, 99],
    [56, 69, 81, 94],
    [53, 65, 77, 89],
    [51, 62, 73, 85],
    [48, 59, 69, 80],
    [46, 56, 66, 76],
    [43, 53, 63, 72],
    [41, 50, 59, 69],
    [39, 48, 56, 65],
    [37, 45, 54, 62],
    [35, 43, 51, 59],
    [33, 41, 48, 56],
    [32, 39, 46, 53],
    [30, 37, 43, 50],
    [29, 35, 41, 48],
    [27, 33, 39, 45],
    [26, 31, 37, 43],
    [24, 30, 35, 41],
    [23, 28, 33, 39],
    [22, 27, 32, 37],
    [21, 26, 30, 35],
    [20, 24, 29, 33],
    [19, 23, 27, 31],
    [18, 22, 26, 30],
    [17, 21, 25, 28],
    [16, 20, 23, 27],
    [15, 19, 22, 25],
    [14, 18, 21, 24],
    [14, 17, 20, 23],
    [13, 16, 19, 22],
    [12, 15, 18, 21],
    [12, 14, 17, 20],
    [11, 14, 16, 19],
    [11, 13, 15, 18],
    [10, 12, 15, 17],
    [10, 12, 14, 16],
    [9, 11, 13, 15],
    [9, 11, 12, 14],
    [8, 10, 12, 14],
    [8, 9, 11, 13],
    [7, 9, 11, 12],
    [7, 9, 10, 12],
    [7, 8, 10, 11],
    [6, 8, 9, 11],
    [6, 7, 9, 10],
    [6, 7, 8, 9],
    [2, 2, 2, 2],
];
/// Table 9-53: transIdxLps.
const TRANS_LPS: [u8; 64] = [
    0, 0, 1, 2, 2, 4, 4, 5, 6, 7, 8, 9, 9, 11, 11, 12, 13, 13, 15, 15, 16, 16, 18, 18, 19, 19,
    21, 21, 22, 22, 23, 24, 24, 25, 26, 26, 27, 27, 28, 29, 29, 30, 30, 30, 31, 32, 32, 33, 33,
    33, 34, 34, 35, 35, 35, 36, 36, 36, 37, 37, 37, 38, 38, 63,
];
/// Table 9-5.
const INIT_SAO_MERGE: [u8; 3] = [153, 153, 153];
/// Table 9-6.
const INIT_SAO_TYPE: [u8; 3] = [200, 185, 160];
/// Table 9-7.
const INIT_SPLIT_CU: [u8; 9] = [139, 141, 157, 107, 139, 126, 107, 139, 126];
/// Table 9-8.
const INIT_CU_TRANSQUANT_BYPASS: [u8; 3] = [154, 154, 154];
/// Table 9-9.
const INIT_CU_SKIP: [u8; 6] = [197, 185, 201, 197, 185, 201];
/// Table 9-10.
const INIT_PRED_MODE: [u8; 2] = [149, 134];
/// Table 9-11.
const INIT_PART_MODE: [u8; 9] = [184, 154, 139, 154, 154, 154, 139, 154, 154];
/// Table 9-12.
const INIT_PREV_INTRA_LUMA_PRED: [u8; 3] = [184, 154, 183];
/// Table 9-13.
const INIT_INTRA_CHROMA_PRED_MODE: [u8; 3] = [63, 152, 152];
/// Table 9-14.
const INIT_RQT_ROOT_CBF: [u8; 2] = [79, 79];
/// Table 9-15.
const INIT_MERGE_FLAG: [u8; 2] = [110, 154];
/// Table 9-16.
const INIT_MERGE_IDX: [u8; 2] = [122, 137];
/// Table 9-17.
const INIT_INTER_PRED_IDC: [u8; 10] = [95, 79, 63, 31, 31, 95, 79, 63, 31, 31];
/// Table 9-18.
const INIT_REF_IDX: [u8; 4] = [153, 153, 153, 153];
/// Table 9-19.
const INIT_MVP_FLAG: [u8; 2] = [168, 168];
/// Table 9-20.
const INIT_SPLIT_TRANSFORM: [u8; 9] = [153, 138, 138, 124, 138, 94, 224, 167, 122];
/// Table 9-21.
const INIT_CBF_LUMA: [u8; 6] = [111, 141, 153, 111, 153, 111];
/// Table 9-22.
const INIT_CBF_CHROMA: [u8; 15] = [
    94, 138, 182, 154, 149, 107, 167, 154, 149, 92, 167, 154, 154, 154, 154,
];
/// Table 9-23.
const INIT_ABS_MVD_GREATER: [u8; 4] = [140, 198, 169, 198];
/// Table 9-24.
const INIT_CU_QP_DELTA_ABS: [u8; 6] = [154, 154, 154, 154, 154, 154];
/// Table 9-25.
const INIT_TRANSFORM_SKIP: [u8; 6] = [139, 139, 139, 139, 139, 139];
/// Table 9-26.
const INIT_LAST_X_PREFIX: [u8; 54] = [
    110, 110, 124, 125, 140, 153, 125, 127, 140, 109, 111, 143, 127, 111, 79, 108, 123, 63, 125,
    110, 94, 110, 95, 79, 125, 111, 110, 78, 110, 111, 111, 95, 94, 108, 123, 108, 125, 110,
    124, 110, 95, 94, 125, 111, 111, 79, 125, 126, 111, 111, 79, 108, 123, 93,
];
/// Table 9-27.
const INIT_LAST_Y_PREFIX: [u8; 54] = [
    110, 110, 124, 125, 140, 153, 125, 127, 140, 109, 111, 143, 127, 111, 79, 108, 123, 63, 125,
    110, 94, 110, 95, 79, 125, 111, 110, 78, 110, 111, 111, 95, 94, 108, 123, 108, 125, 110,
    124, 110, 95, 94, 125, 111, 111, 79, 125, 126, 111, 111, 79, 108, 123, 93,
];
/// Table 9-28.
const INIT_CODED_SUB_BLOCK: [u8; 12] = [91, 171, 134, 141, 121, 140, 61, 154, 121, 140, 61, 154];
/// Table 9-29.
const INIT_SIG_COEFF: [u8; 132] = [
    111, 111, 125, 110, 110, 94, 124, 108, 124, 107, 125, 141, 179, 153, 125, 107, 125, 141,
    179, 153, 125, 107, 125, 141, 179, 153, 125, 140, 139, 182, 182, 152, 136, 152, 136, 153,
    136, 139, 111, 136, 139, 111, 155, 154, 139, 153, 139, 123, 123, 63, 153, 166, 183, 140,
    136, 153, 154, 166, 183, 140, 136, 153, 154, 166, 183, 140, 136, 153, 154, 170, 153, 123,
    123, 107, 121, 107, 121, 167, 151, 183, 140, 151, 183, 140, 170, 154, 139, 153, 139, 123,
    123, 63, 124, 166, 183, 140, 136, 153, 154, 166, 183, 140, 136, 153, 154, 166, 183, 140,
    136, 153, 154, 170, 153, 138, 138, 122, 121, 122, 121, 167, 151, 183, 140, 151, 183, 140,
    141, 111, 140, 140, 140, 140,
];
/// Table 9-30.
const INIT_GREATER1: [u8; 72] = [
    140, 92, 137, 138, 140, 152, 138, 139, 153, 74, 149, 92, 139, 107, 122, 152, 140, 179, 166,
    182, 140, 227, 122, 197, 154, 196, 196, 167, 154, 152, 167, 182, 182, 134, 149, 136, 153,
    121, 136, 137, 169, 194, 166, 167, 154, 167, 137, 182, 154, 196, 167, 167, 154, 152, 167,
    182, 182, 134, 149, 136, 153, 121, 136, 122, 169, 208, 166, 167, 154, 152, 167, 182,
];
/// Table 9-31.
const INIT_GREATER2: [u8; 18] = [
    138, 153, 136, 167, 152, 152, 107, 167, 91, 122, 107, 167, 107, 167, 91, 107, 107, 167,
];
/// Table 9-32.
const INIT_EXPLICIT_RDPCM: [u8; 4] = [139, 139, 139, 139];
/// Table 9-33.
const INIT_EXPLICIT_RDPCM_DIR: [u8; 4] = [139, 139, 139, 139];
/// Table 9-34.
const INIT_CU_CHROMA_QP_OFFSET_FLAG: [u8; 3] = [154, 154, 154];
/// Table 9-35.
const INIT_CU_CHROMA_QP_OFFSET_IDX: [u8; 3] = [154, 154, 154];
/// Table 9-36.
const INIT_LOG2_RES_SCALE_ABS: [u8; 24] = [
    154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154, 154,
    154, 154, 154, 154, 154, 154,
];
/// Table 9-37.
const INIT_RES_SCALE_SIGN: [u8; 6] = [154, 154, 154, 154, 154, 154];

const fn put(table: &mut [u8; CONTEXTS], at: usize, from: &[u8], start: usize, count: usize) {
    let mut i = 0;
    while i < count {
        table[at + i] = from[start + i];
        i += 1;
    }
}

/// initValue for each context and initType, laid out in our order (table 9-4).
const fn init_values(kind: usize) -> [u8; CONTEXTS] {
    let mut t = [154u8; CONTEXTS];
    put(&mut t, SAO_MERGE, &INIT_SAO_MERGE, kind, 1);
    put(&mut t, SAO_TYPE, &INIT_SAO_TYPE, kind, 1);
    put(&mut t, SPLIT_CU, &INIT_SPLIT_CU, 3 * kind, 3);
    put(&mut t, CU_TRANSQUANT_BYPASS, &INIT_CU_TRANSQUANT_BYPASS, kind, 1);
    put(&mut t, PREV_INTRA_LUMA_PRED, &INIT_PREV_INTRA_LUMA_PRED, kind, 1);
    put(&mut t, INTRA_CHROMA_PRED_MODE, &INIT_INTRA_CHROMA_PRED_MODE, kind, 1);
    put(&mut t, SPLIT_TRANSFORM, &INIT_SPLIT_TRANSFORM, 3 * kind, 3);
    put(&mut t, CBF_LUMA, &INIT_CBF_LUMA, 2 * kind, 2);
    put(&mut t, CBF_CHROMA, &INIT_CBF_CHROMA, 4 * kind, 4);
    put(&mut t, CBF_CHROMA + 4, &INIT_CBF_CHROMA, 12 + kind, 1);
    put(&mut t, CU_QP_DELTA_ABS, &INIT_CU_QP_DELTA_ABS, 2 * kind, 2);
    put(&mut t, TRANSFORM_SKIP, &INIT_TRANSFORM_SKIP, kind, 1);
    put(&mut t, TRANSFORM_SKIP + 1, &INIT_TRANSFORM_SKIP, 3 + kind, 1);
    put(&mut t, LAST_X_PREFIX, &INIT_LAST_X_PREFIX, 18 * kind, 18);
    put(&mut t, LAST_Y_PREFIX, &INIT_LAST_Y_PREFIX, 18 * kind, 18);
    put(&mut t, CODED_SUB_BLOCK, &INIT_CODED_SUB_BLOCK, 4 * kind, 4);
    put(&mut t, SIG_COEFF, &INIT_SIG_COEFF, 42 * kind, 42);
    put(&mut t, SIG_COEFF + 42, &INIT_SIG_COEFF, 126 + 2 * kind, 2);
    put(&mut t, GREATER1, &INIT_GREATER1, 24 * kind, 24);
    put(&mut t, GREATER2, &INIT_GREATER2, 6 * kind, 6);
    put(&mut t, CU_CHROMA_QP_OFFSET_FLAG, &INIT_CU_CHROMA_QP_OFFSET_FLAG, kind, 1);
    put(&mut t, CU_CHROMA_QP_OFFSET_IDX, &INIT_CU_CHROMA_QP_OFFSET_IDX, kind, 1);
    put(&mut t, LOG2_RES_SCALE_ABS, &INIT_LOG2_RES_SCALE_ABS, 8 * kind, 8);
    put(&mut t, RES_SCALE_SIGN, &INIT_RES_SCALE_SIGN, 2 * kind, 2);
    if kind == 0 {
        put(&mut t, PART_MODE, &INIT_PART_MODE, 0, 1);
    } else {
        // These exist only in slices with motion.
        let k = kind - 1;
        put(&mut t, PART_MODE, &INIT_PART_MODE, 1 + 4 * k, 4);
        put(&mut t, CU_SKIP, &INIT_CU_SKIP, 3 * k, 3);
        put(&mut t, PRED_MODE, &INIT_PRED_MODE, k, 1);
        put(&mut t, RQT_ROOT_CBF, &INIT_RQT_ROOT_CBF, k, 1);
        put(&mut t, MERGE_FLAG, &INIT_MERGE_FLAG, k, 1);
        put(&mut t, MERGE_IDX, &INIT_MERGE_IDX, k, 1);
        put(&mut t, INTER_PRED_IDC, &INIT_INTER_PRED_IDC, 5 * k, 5);
        put(&mut t, REF_IDX, &INIT_REF_IDX, 2 * k, 2);
        put(&mut t, MVP_FLAG, &INIT_MVP_FLAG, k, 1);
        put(&mut t, ABS_MVD_GREATER0, &INIT_ABS_MVD_GREATER, 2 * k, 1);
        put(&mut t, ABS_MVD_GREATER1, &INIT_ABS_MVD_GREATER, 2 * k + 1, 1);
        put(&mut t, EXPLICIT_RDPCM, &INIT_EXPLICIT_RDPCM, k, 1);
        put(&mut t, EXPLICIT_RDPCM + 1, &INIT_EXPLICIT_RDPCM, 2 + k, 1);
        put(&mut t, EXPLICIT_RDPCM_DIR, &INIT_EXPLICIT_RDPCM_DIR, k, 1);
        put(&mut t, EXPLICIT_RDPCM_DIR + 1, &INIT_EXPLICIT_RDPCM_DIR, 2 + k, 1);
    }
    t
}

static INIT: [[u8; CONTEXTS]; 3] = [init_values(0), init_values(1), init_values(2)];

/// A state is pStateIdx * 2 + valMps. This holds rangeTabLps for
/// each state and qRangeIdx.
const fn lps_ranges() -> [u8; 512] {
    let mut t = [0u8; 512];
    let mut i = 0;
    while i < 512 {
        t[i] = RANGE_LPS[i >> 3][i & 3];
        i += 1;
    }
    t
}

/// The next state after the probable and after the improbable symbol.
const fn transitions() -> [[u8; 2]; 128] {
    let mut t = [[0u8; 2]; 128];
    let mut i = 0;
    while i < 128 {
        let (state, mps) = (i >> 1, i & 1);
        let up = if state < 62 { state + 1 } else { state };
        t[i][0] = (up << 1 | mps) as u8;
        let mps = if state == 0 { mps ^ 1 } else { mps };
        t[i][1] = ((TRANS_LPS[state] as usize) << 1 | mps) as u8;
        i += 1;
    }
    t
}

static LPS: [u8; 512] = lps_ranges();
static NEXT: [[u8; 2]; 128] = transitions();

/// What the engine looks up in each step, one number per state: rangeTabLps for the
/// four parts of ivlCurrRange in one byte each, then the next state after the
/// improbable symbol and last after the probable one. Twice as long as it
/// needs to be, so that every byte is a position in it.
static STEPS: [u64; 256] = {
    let mut t = [0; 256];
    let mut i = 0;
    while i < 128 {
        t[i] = u32::from_le_bytes(RANGE_LPS[i >> 1]) as u64 | (NEXT[i][1] as u64) << 32 | (NEXT[i][0] as u64) << 40;
        i += 1;
    }
    t
};

/// The contexts and what goes with them when they are saved and read
/// back (9.3.2.4): also StatCoeff.
#[derive(Clone)]
pub struct Contexts {
    state: [u8; 256],
    pub stat_coeff: [u8; 4],
}

impl Contexts {
    /// 9.3.2.2: `kind` is initType and `qp` is SliceQpY.
    pub fn new(kind: usize, qp: i32) -> Self {
        let mut state = [0u8; 256];
        let qp = qp.clamp(0, 51);
        for (state, &value) in state.iter_mut().zip(&INIT[kind]) {
            let (slope, offset) = (i32::from(value >> 4), i32::from(value & 15));
            let pre = (((slope * 5 - 45) * qp >> 4) + (offset << 3) - 16).clamp(1, 126);
            *state = if pre > 63 { (pre - 64) << 1 | 1 } else { (63 - pre) << 1 } as u8;
        }
        Self { state, stat_coeff: [0; 4] }
    }

    /// For an encoder (the tests have one): rangeTabLps for the context at
    /// this width, and the probable symbol.
    pub fn lps(&self, ctx: usize, range: u32) -> (u32, bool) {
        let state = usize::from(self.state[ctx & 255] & 127);
        (u32::from(LPS[state << 2 | (range >> 6 & 3) as usize]), state & 1 != 0)
    }

    /// Moves the context after a symbol, as the decoder does.
    pub fn update(&mut self, ctx: usize, bin: bool) {
        let state = usize::from(self.state[ctx & 255] & 127);
        self.state[ctx & 255] = NEXT[state][usize::from(bin != (state & 1 != 0))];
    }
}

/// Where the decoder is. A copy can live in the processor's registers while a
/// whole block is read, and is then put back in `Cabac`.
#[derive(Clone, Copy)]
pub struct Engine {
    /// This many bytes have been read into `value`.
    pos: usize,
    /// ivlOffset followed by `bits` bits that are read ahead.
    value: u64,
    range: u32,
    bits: u32,
}

/// 2^34 divided by each width from 256 to 510, rounded up. `bypass_bits` divides
/// by them: the numerator is below 2^25, so the answer is always right.
static SHARES: [u32; 256] = {
    let mut t = [0; 256];
    let mut i = 0;
    while i < 256 {
        let range = 256 + i as u64;
        t[i] = (1u64 << 34).div_ceil(range) as u32;
        i += 1;
    }
    t
};

impl Engine {
    /// Makes sure that at least `least` bits are read ahead, at most 40.
    #[inline(always)]
    fn refill(&mut self, data: &[u8], least: u32) {
        if self.bits < least {
            // Whole bytes, as many as fit beside ivlOffset in 64 bits.
            let more = (64 - 9 - self.bits) & !7;
            self.value = self.value.wrapping_shl(more) | next(data, self.pos).wrapping_shr(64 - more);
            self.pos += (more / 8) as usize;
            self.bits += more;
        }
    }

    /// 9.3.4.3.2: a symbol with context. There is no branch on the outcome, since
    /// it cannot be guessed. Both outcomes are moved into place while the comparison
    /// is made: each symbol waits for the previous one, so it is the chain that takes time.
    #[inline(always)]
    pub fn bin(&mut self, data: &[u8], contexts: &mut Contexts, ctx: usize) -> u32 {
        // The width of the improbable symbol is at least two: seven steps.
        self.refill(data, 8);
        let slot = &mut contexts.state[ctx & 255];
        let old = *slot;
        let entry = STEPS[usize::from(old)];
        let lps = u32::from(entry.wrapping_shr(self.range >> 3 & 0x18) as u8);
        let mps = self.range.wrapping_sub(lps);
        let (rest, usual) = self.value.overflowing_sub(u64::from(mps).wrapping_shl(self.bits));
        self.value = select_unpredictable(usual, self.value, rest);
        *slot = (entry >> 32).wrapping_shr(8 * u32::from(usual)) as u8;
        let (few, many) = ((mps >> 8) ^ 1, lps.leading_zeros().wrapping_sub(23));
        self.range = select_unpredictable(usual, mps.wrapping_shl(few), lps.wrapping_shl(many));
        self.bits = self.bits.wrapping_sub(select_unpredictable(usual, few, many));
        u32::from((old ^ u8::from(!usual)) & 1)
    }

    /// 9.3.4.3.4: a symbol without context.
    #[inline(always)]
    pub fn bypass(&mut self, data: &[u8]) -> u32 {
        self.refill(data, 8);
        self.bits -= 1;
        let (rest, less) = self.value.overflowing_sub(u64::from(self.range).wrapping_shl(self.bits));
        self.value = select_unpredictable(less, self.value, rest);
        u32::from(!less)
    }

    /// The sixteen symbols without context that come next, the first at the top,
    /// without counting them as read. Each symbol is a digit in a binary
    /// division by the width, so all are taken at once. In broken data the numbers can
    /// be too large, and then the answer may be anything.
    #[inline(always)]
    pub fn peek(&mut self, data: &[u8]) -> u32 {
        self.refill(data, 16);
        let top = self.value >> (self.bits - 16);
        (top.wrapping_mul(SHARES[(self.range & 255) as usize].into()) >> 34) as u32 & 0xffff
    }

    /// Reads the first `count` of the symbols from `peek`. At most sixteen.
    #[inline(always)]
    pub fn take(&mut self, seen: u32, count: u32) -> u32 {
        let share = seen >> (16 - count);
        self.bits -= count;
        self.value = self.value.wrapping_sub((u64::from(share) * u64::from(self.range)).wrapping_shl(self.bits));
        share
    }

    /// Several symbols without context, the first at the top. At most 32.
    #[inline(always)]
    pub fn bypass_bits(&mut self, data: &[u8], mut count: u32) -> u32 {
        let mut value = 0;
        while count > 0 {
            let some = count.min(16);
            let seen = self.peek(data);
            value = value << some | self.take(seen, some);
            count -= some;
        }
        value
    }
}

/// The eight bytes from `pos`.
#[inline(always)]
fn next(data: &[u8], pos: usize) -> u64 {
    match data.get(pos..).and_then(|rest| rest.first_chunk::<8>()) {
        Some(bytes) => u64::from_be_bytes(*bytes),
        None => tail(data, pos),
    }
}

/// After the end come zeros.
#[cold]
#[inline(never)]
fn tail(data: &[u8], pos: usize) -> u64 {
    (0..8).fold(0, |all, i| all << 8 | u64::from(data.get(pos + i).copied().unwrap_or(0)))
}

pub struct Cabac {
    /// The slice segment without emulation prevention bytes.
    pub data: Vec<u8>,
    pub engine: Engine,
    pub contexts: Contexts,
}

impl Default for Cabac {
    fn default() -> Self {
        Self::new()
    }
}

impl Cabac {
    pub fn new() -> Self {
        Self { data: Vec::new(), engine: Engine { pos: 0, value: 0, range: 510, bits: 0 }, contexts: Contexts::new(0, 26) }
    }

    /// 9.3.2.6: starts over at byte `at` in `data`.
    pub fn start(&mut self, at: usize) {
        self.engine = Engine { pos: at + 7, value: next(&self.data, at) >> 8, range: 510, bits: 56 - 9 };
    }

    #[inline(always)]
    pub fn bin(&mut self, ctx: usize) -> u32 {
        self.engine.bin(&self.data, &mut self.contexts, ctx)
    }

    #[inline(always)]
    pub fn flag(&mut self, ctx: usize) -> bool {
        self.bin(ctx) != 0
    }

    #[inline(always)]
    pub fn bypass(&mut self) -> u32 {
        self.engine.bypass(&self.data)
    }

    #[inline]
    pub fn bypass_bits(&mut self, count: u32) -> u32 {
        self.engine.bypass_bits(&self.data, count)
    }

    /// 9.3.4.3.5: the symbol before an end. After a one the decoder is
    /// finished, and the next data begins at `aligned`.
    pub fn terminate(&mut self) -> bool {
        self.engine.range -= 2;
        let scaled = u64::from(self.engine.range) << self.engine.bits;
        if self.engine.value >= scaled {
            return true;
        }
        if self.engine.range < 256 {
            self.engine.range <<= 1;
            self.engine.refill(&self.data, 8);
            self.engine.bits -= 1;
        }
        false
    }

    /// The first whole byte after what the decoder has read.
    pub fn aligned(&self) -> usize {
        self.engine.pos - (self.engine.bits >> 3) as usize
    }

    /// After a one from `terminate`: the last bit read must be
    /// a one, and the rest of the byte zeros (9.3.4.3.5). Otherwise the data is
    /// broken, although it could be decoded.
    pub fn clean_end(&self) -> bool {
        let read = self.engine.pos * 8 - self.engine.bits as usize;
        let Some(&byte) = read.checked_sub(1).and_then(|last| self.data.get(last / 8)) else { return false };
        byte << ((read - 1) % 8) == 0x80
    }

    /// After the end of the slice come only zeros (cabac_zero_words).
    pub fn nothing_left(&self) -> bool {
        self.data.get(self.aligned()..).is_some_and(|rest| rest.iter().all(|&byte| byte == 0))
    }

    /// The decoder has read past the end: the data is broken.
    pub fn overrun(&self) -> bool {
        self.aligned() > self.data.len()
    }
}

#[cfg(test)]
mod prov {
    use super::*;

    #[test]
    fn flera_symboler_ar_som_en_i_taget() {
        let mut state = 0x9e37_79b9_7f4a_7c15u64;
        let mut next = || {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            state
        };
        for range in 256..=510 {
            for kind in 0..6 {
                let mut cabac = Cabac::new();
                cabac.data = (0..64).map(|_| [next() as u8, 0, 255][kind % 3]).collect();
                cabac.start(0);
                cabac.engine.range = range;
                // The largest possible and random starts.
                let first = if kind < 3 { u64::from(range) - 1 } else { next() % u64::from(range) };
                cabac.engine.value = first << cabac.engine.bits | cabac.engine.value & ((1 << cabac.engine.bits) - 1);
                let mut one = cabac.engine;
                for count in [1, 16, 7, 32, 0, 24, 13] {
                    let wanted = (0..count).fold(0, |v, _| v << 1 | one.bypass(&cabac.data));
                    assert_eq!(cabac.bypass_bits(count), wanted, "{range} {count}");
                }
                // How much is read ahead may differ, but not the position.
                assert_eq!(cabac.engine.pos * 8 - cabac.engine.bits as usize, one.pos * 8 - one.bits as usize);
            }
        }
    }
}
