//! The coefficients in a transform block (ITU-T H.265, 7.3.8.11) and their scaling (8.6.3).
use super::bits::{Fault, Res};
use super::cabac::{self, Contexts, Engine};
use super::ctu::Dec;
use super::frame::Pixel;
use super::step::{self, Step};
use super::tables::{COEFF_INDEX, COEFF_SCAN, QPC, SUB_BLOCK_INDEX, SUB_BLOCK_SCAN};
use std::array::from_fn;

/// What is needed to make a residual from the coefficients.
#[derive(Clone, Copy)]
pub(super) struct Block {
    pub transform_skip: bool,
    /// The residual accumulates along the row (1) or the column (2), see 8.6.5.
    pub rdpcm: u8,
    /// The last column and row with any coefficient.
    pub max_x: usize,
    pub max_y: usize,
}

/// Table 9-50: ctxIdxMap.
const CTX_IDX_MAP: [u8; 16] = [0, 1, 4, 5, 2, 3, 4, 5, 6, 6, 8, 8, 7, 7, 8, 0];

/// 9.3.4.2.5: sigCtx for each position in scan order, for the three orders. First within a
/// sub-block by which neighbors are coded (bit 0 to the right, bit 1 below), then in a 4x4
/// block, and last when all positions have the same.
static SIG_CTX: [[[u8; 16]; 6]; 3] = {
    let mut table = [[[0u8; 16]; 6]; 3];
    let mut scan = 0;
    while scan < 3 {
        let mut n = 0;
        while n < 16 {
            let place = COEFF_SCAN[scan][n] as usize;
            let (x, y) = (place & 3, place >> 2);
            table[scan][0][n] = if x + y == 0 { 2 } else if x + y < 3 { 1 } else { 0 };
            table[scan][1][n] = if y == 0 { 2 } else if y == 1 { 1 } else { 0 };
            table[scan][2][n] = if x == 0 { 2 } else if x == 1 { 1 } else { 0 };
            table[scan][3][n] = 2;
            table[scan][4][n] = CTX_IDX_MAP[place];
            n += 1;
        }
        scan += 1;
    }
    table
};

const LEVEL_SCALE: [i64; 6] = [40, 45, 51, 57, 64, 72];

/// sig_coeff_flag for the positions before `start`, last first, except the very first. Those
/// that are set are put in `found` after the `count` already there. Every position is written,
/// but only counted when the flag is set: then there is no branch to predict. A call of its
/// own, so that the decoder can stay in the registers.
#[inline(never)]
#[allow(clippy::too_many_arguments)]
fn significant(
    mut engine: Engine,
    data: &[u8],
    contexts: &mut Contexts,
    near: &[u8; 16],
    base: usize,
    start: usize,
    mut count: usize,
    found: &mut [u8; 16],
) -> (Engine, usize) {
    for n in (1..start.min(16)).rev() {
        found[count & 15] = n as u8;
        count += engine.bin(data, contexts, base + usize::from(near[n])) as usize;
    }
    (engine, count)
}

/// coeff_abs_level_greater1_flag for the first `count` levels, from the context `base`
/// (9.3.4.2.6). The result has one bit for each level greater than one, and whether any was.
#[inline(never)]
fn greater_than_one(mut engine: Engine, data: &[u8], contexts: &mut Contexts, base: usize, count: usize) -> (Engine, u32) {
    let (mut context, mut greater) = (1usize, 0u32);
    for k in 0..count.min(8) {
        let more = engine.bin(data, contexts, base + context);
        greater |= more << k;
        // After a greater one it is always zero, and otherwise one more, up to three.
        context = 0x3320 >> (4 * context) & 3 & (more as usize).wrapping_sub(1);
    }
    (engine, greater)
}

/// The positions in scan order, for each block size: `y * size + x` in the ten lowest bits, and
/// `y * 4 + x` in the four highest.
static PLACES: [[[u16; 16]; 3]; 4] = {
    let mut table = [[[0; 16]; 3]; 4];
    let mut i = 0;
    while i < 4 * 3 * 16 {
        let (size, scan, n) = (i / 48, i / 16 % 3, i % 16);
        let place = COEFF_SCAN[scan][n] as u16;
        table[size][scan][n] = place << 12 | (place >> 2) << (size + 2) | place & 3;
        i += 1;
    }
    table
};

/// Puts the levels of a sub-block in their places from `corner`, with the signs from `signs`,
/// the first one at the top. Without lists all get the same scaling (8.6.3): `( level * scale +
/// round ) >> shift`. The result has one bit for each position `y * 4 + x` that got a level.
#[inline(never)]
#[allow(clippy::too_many_arguments)]
fn put_levels(
    coeffs: &mut [i16; 1024],
    corner: usize,
    places: &[u16; 16],
    found: &[u8],
    levels: &[i32; 16],
    mut signs: u32,
    [scale, round]: [i64; 2],
    shift: u32,
) -> u32 {
    let mut taken = 0u32;
    for (&n, &level) in found.iter().zip(levels) {
        let place = places[usize::from(n & 15)];
        taken |= 1 << (place >> 12);
        let minus = signs as i32 >> 31;
        signs <<= 1;
        let level = ((level ^ minus) - minus).clamp(-32768, 32767);
        let value = (i64::from(level) * scale + round).wrapping_shr(shift);
        coeffs[(corner + usize::from(place & 0x3ff)) & 1023] = value.clamp(-32768, 32767) as i16;
    }
    taken
}

/// 9.3.3.11. The whole code is taken from the symbols that `peek` sees, when it fits there.
#[inline(always)]
fn remaining(engine: &mut Engine, data: &[u8], rice: u32) -> Res<i32> {
    let seen = engine.peek(data);
    let prefix = (seen << 16).leading_ones();
    if prefix < 4 && rice <= 4 {
        let count = prefix + 1 + rice;
        let low = engine.take(seen, count) & ((1 << rice) - 1);
        return Ok(((prefix << rice) + low) as i32);
    }
    if prefix >= 4 && rice <= 4 {
        // Four ones and then an Exp-Golomb code.
        let more = prefix - 4;
        let bits = rice + 1 + more;
        if prefix + 1 + bits <= 16 {
            let low = engine.take(seen, prefix + 1 + bits) & ((1 << bits) - 1);
            return Ok(((4 << rice) + (((1 << more) - 1) << (rice + 1)) + low) as i32);
        }
    }
    long_remaining(engine, data, rice)
}

#[cold]
#[inline(never)]
fn long_remaining(engine: &mut Engine, data: &[u8], rice: u32) -> Res<i32> {
    let mut prefix = 0;
    while prefix < 4 && engine.bypass(data) == 1 {
        prefix += 1;
    }
    if prefix < 4 {
        return Ok(((prefix << rice) + engine.bypass_bits(data, rice)) as i32);
    }
    if rice > 16 {
        return Err(Fault::Invalid("coeff_abs_level_remaining"));
    }
    // 9.3.3.3, an Exp-Golomb code.
    let (mut value, mut k) = (4 << rice, rice + 1);
    while engine.bypass(data) == 1 {
        value += 1 << k;
        k += 1;
        if k > 24 {
            return Err(Fault::Invalid("too long a value"));
        }
    }
    Ok((value + engine.bypass_bits(data, k)) as i32)
}

impl<P: Pixel> Dec<'_, P> {
    /// qP for a color component (8.6.1 and 8.6.2).
    pub(super) fn qp(&self, c: usize) -> i32 {
        if c == 0 {
            return self.qp_y + 6 * (self.depth_luma as i32 - 8);
        }
        let offset = 6 * (self.depth_chroma as i32 - 8);
        let (pps, slice) = if c == 1 {
            (self.pps.cb_qp_offset, self.header.cb_qp_offset)
        } else {
            (self.pps.cr_qp_offset, self.header.cr_qp_offset)
        };
        let index = (self.qp_y + i32::from(pps) + i32::from(slice) + self.cu_qp_offset[c - 1]).clamp(-offset, 57);
        let qp = match index {
            _ if self.chroma != 1 => index.min(51),
            ..30 => index,
            43.. => index - 6,
            _ => i32::from(QPC[index as usize - 30]),
        };
        qp + offset
    }

    /// Reads the coefficients of a block into `self.coeffs`, scaled (except when the coding unit
    /// bypasses the quantization).
    pub(super) fn residual_coding(&mut self, log2: usize, c: usize, mode: usize) -> Res<Block> {
        let _step = step::enter(Step::Coefficients);
        let cu = self.cu;
        let size = 1usize << log2;
        let chroma = usize::from(c > 0);
        self.coeffs[..size * size].fill(0);
        let extension = self.sps.range;
        let transform_skip = self.pps.transform_skip_enabled
            && !cu.bypass
            && log2 <= usize::from(self.pps.range.log2_max_transform_skip_size)
            && self.cabac.flag(cabac::TRANSFORM_SKIP + chroma);
        let mut rdpcm = 0;
        let mut explicit = false;
        if !cu.intra && extension.explicit_rdpcm_enabled && (transform_skip || cu.bypass) {
            explicit = self.cabac.flag(cabac::EXPLICIT_RDPCM + chroma);
            if explicit {
                rdpcm = 1 + self.cabac.bin(cabac::EXPLICIT_RDPCM_DIR + chroma) as u8;
            }
        }
        let implicit = cu.intra && extension.implicit_rdpcm_enabled && (transform_skip || cu.bypass) && (mode == 10 || mode == 26);
        if implicit {
            rdpcm = if mode == 10 { 1 } else { 2 };
        }
        let qp = self.qp(c);
        let matrix = self.scaling_offset(log2, if cu.intra { c } else { 3 + c });
        // The decoder is kept local, so that it can be in registers.
        let mut engine = self.cabac.engine;
        let (data, contexts) = (&self.cabac.data[..], &mut self.cabac.contexts);

        // last_sig_coeff_x_prefix and last_sig_coeff_y_prefix (9.3.4.2.3).
        let (offset, shift) = if c == 0 { (3 * (log2 - 2) + ((log2 - 1) >> 2), (log2 + 1) >> 2) } else { (15, log2 - 2) };
        let most = (log2 << 1) - 1;
        let mut prefix = [0usize; 2];
        for (value, first) in prefix.iter_mut().zip([cabac::LAST_X_PREFIX, cabac::LAST_Y_PREFIX]) {
            while *value < most && engine.bin(data, contexts, first + offset + (*value >> shift)) != 0 {
                *value += 1;
            }
        }
        let mut last = [0usize; 2];
        for (last, &prefix) in last.iter_mut().zip(&prefix) {
            *last = prefix;
            if prefix > 3 {
                let bits = (prefix >> 1) - 1;
                *last = (1 << bits) * (2 + (prefix & 1)) + engine.bypass_bits(data, bits as u32) as usize;
            }
        }
        // 7.4.9.11: the order follows the intra mode in small blocks.
        let scan = if cu.intra && (log2 == 2 || (log2 == 3 && (c == 0 || self.chroma == 3))) {
            match mode {
                6..=14 => 2,
                22..=30 => 1,
                _ => 0,
            }
        } else {
            0
        };
        let [mut last_x, mut last_y] = last;
        if scan == 2 {
            (last_x, last_y) = (last_y, last_x);
        }
        if last_x >= size || last_y >= size {
            return Err(Fault::Invalid("last_sig_coeff"));
        }
        let sub_scan = &SUB_BLOCK_SCAN[log2 - 2][scan];
        let places = &PLACES[log2 - 2][scan];
        let last_sub = usize::from(SUB_BLOCK_INDEX[log2 - 2][scan][(last_y >> 2) * 8 + (last_x >> 2)]);
        let last_pos = usize::from(COEFF_INDEX[scan][(last_y & 3) * 4 + (last_x & 3)]);

        // The scaling (8.6.3).
        let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
        let scale = LEVEL_SCALE[qp.rem_euclid(6) as usize] << (qp.max(0) / 6);
        let bd_shift = depth + log2 as u32 - 5;
        let round = 1i64 << (bd_shift - 1);
        let lists = self.sps.scaling_list_enabled && !(transform_skip && size > 4);

        let simple_context = extension.transform_skip_context_enabled && (transform_skip || cu.bypass);
        let sig_base = cabac::SIG_COEFF + 27 * chroma;
        let hiding = self.pps.sign_data_hiding_enabled
            && !(cu.bypass || (cu.intra && extension.implicit_rdpcm_enabled && transform_skip && (mode == 10 || mode == 26)) || explicit);
        let persistent = extension.persistent_rice_adaptation_enabled;
        let sb_type = 2 * usize::from(c == 0) + usize::from(transform_skip || cu.bypass);

        // coded_sub_block_flag with an empty margin to the right and below.
        let mut coded = [0u8; 81];
        let mut greater1_zero = false;
        let (mut max_x, mut max_y) = (0, 0);
        for i in (0..=last_sub).rev() {
            let (xs, ys) = (usize::from(sub_scan[i] & 7), usize::from(sub_scan[i] >> 3));
            let neighbours = usize::from(coded[ys * 9 + xs + 1] | coded[ys * 9 + xs + 9] << 1);
            let mut infer_dc = false;
            if i < last_sub && i > 0 {
                if engine.bin(data, contexts, cabac::CODED_SUB_BLOCK + 2 * chroma + usize::from(neighbours != 0)) == 0 {
                    continue;
                }
                infer_dc = true;
            }
            coded[ys * 9 + xs] = 1;
            // sig_coeff_flag: the positions in the order they are decoded, last first. Every position is
            // written, but only counted when the flag is set.
            let mut found = [0u8; 16];
            let mut count = 0;
            let mut start = 16;
            if i == last_sub {
                found[0] = last_pos as u8;
                count = 1;
                start = last_pos;
            }
            let near = &SIG_CTX[scan][if simple_context { 5 } else if log2 == 2 { 4 } else { neighbours }];
            let base = if simple_context {
                cabac::SIG_COEFF + 42 + chroma
            } else if log2 == 2 {
                sig_base
            } else if c == 0 {
                sig_base + if i > 0 { 3 } else { 0 } + if log2 == 3 { if scan == 0 { 9 } else { 15 } } else { 21 }
            } else {
                sig_base + if log2 == 3 { 9 } else { 12 }
            };
            (engine, count) = significant(engine, data, contexts, near, base, start, count, &mut found);
            if start > 0 {
                // The sub-block has at least one: if none is found it is the last.
                let significant = (infer_dc && count == 0) || {
                    let context = if i == 0 && !simple_context { sig_base } else { base + usize::from(near[0]) };
                    engine.bin(data, contexts, context) != 0
                };
                found[count & 15] = 0;
                count += usize::from(significant);
            }
            if count == 0 {
                continue;
            }
            // coeff_abs_level_greater1_flag and coeff_abs_level_greater2_flag (9.3.4.2.6, 9.3.4.2.7).
            let set = if i == 0 || c > 0 { 0 } else { 2 } + usize::from(i != last_sub && greater1_zero);
            // One bit for each level greater than one.
            let greater;
            (engine, greater) = greater_than_one(engine, data, contexts, cabac::GREATER1 + 16 * chroma + 4 * set, count);
            greater1_zero = greater != 0;
            // The levels, as far as the flags tell them.
            let mut levels: [i32; 16] = from_fn(|k| 1 + (greater >> k & 1) as i32);
            // Those with more to read: greater than one, and all after the first eight. The first greater
            // one has one more flag, which decides.
            let mut rest = greater | (0xffff << 8);
            if greater != 0 {
                let first = greater.trailing_zeros();
                let more = engine.bin(data, contexts, cabac::GREATER2 + 4 * chroma + set);
                levels[first as usize & 15] += more as i32;
                rest ^= (more ^ 1) << first;
            }
            rest &= (1 << count) - 1;
            let hidden = hiding && found[0] - found[count - 1] > 3;
            let signed = (count - usize::from(hidden)) as u32;
            let mut signs = engine.bypass_bits(data, signed) << (32 - signed);
            let mut rice = if persistent { u32::from(contexts.stat_coeff[sb_type]) / 4 } else { 0 };
            let mut first_remaining = true;
            while rest != 0 {
                let level = &mut levels[rest.trailing_zeros() as usize & 15];
                rest &= rest - 1;
                let remaining = remaining(&mut engine, data, rice)?;
                *level += remaining;
                rice += u32::from(*level > 3 << rice);
                if !persistent {
                    rice = rice.min(4);
                } else if first_remaining {
                    let stat = &mut contexts.stat_coeff[sb_type];
                    if remaining >= 3 << (*stat / 4) {
                        *stat += 1;
                    } else if 2 * remaining < 1 << (*stat / 4) && *stat > 0 {
                        *stat -= 1;
                    }
                }
                first_remaining = false;
            }
            if hidden {
                // If the sum is odd the last one is negative (7.3.8.11).
                let sum = levels[..count].iter().fold(0, |sum, level| sum ^ level);
                signs |= ((sum & 1) as u32) << (31 - signed);
            }
            let corner = ys * 4 * size + xs * 4;
            let taken = if cu.bypass {
                put_levels(&mut self.coeffs, corner, places, &found[..count], &levels, signs, [1, 0], 0)
            } else if !lists {
                put_levels(&mut self.coeffs, corner, places, &found[..count], &levels, signs, [16 * scale, round], bd_shift)
            } else {
                // Each position has its own scaling.
                let mut taken = 0;
                for (k, &n) in found[..count].iter().enumerate() {
                    let factor = self.info.scaling[matrix + corner + usize::from(places[usize::from(n & 15)] & 0x3ff)];
                    let one = [i64::from(factor) * scale, round];
                    taken |= put_levels(&mut self.coeffs, corner, places, &[n], &[levels[k]; 16], signs << k, one, bd_shift);
                }
                taken
            };
            let columns = (taken | taken >> 4 | taken >> 8 | taken >> 12) & 15;
            max_x = max_x.max(xs * 4 + columns.ilog2() as usize);
            max_y = max_y.max(ys * 4 + (taken.ilog2() >> 2) as usize);
        }
        self.cabac.engine = engine;
        Ok(Block { transform_skip, rdpcm, max_x, max_y })
    }
}
