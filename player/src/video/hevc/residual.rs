//! Koefficienterna i ett transformblock (ITU-T H.265, 7.3.8.11) och
//! skalningen av dem (8.6.3).
use super::bits::{Fault, Res};
use super::cabac::{self, Engine};
use super::ctu::Dec;
use super::frame::Pixel;
use super::tables::{COEFF_INDEX, COEFF_SCAN, QPC, SUB_BLOCK_INDEX, SUB_BLOCK_SCAN};

/// Det som behövs för att göra en rest av koefficienterna.
#[derive(Clone, Copy)]
pub(super) struct Block {
    pub transform_skip: bool,
    /// Resten byggs på längs raden (1) eller kolumnen (2), se 8.6.5.
    pub rdpcm: u8,
    /// Sista kolumnen och raden med någon koefficient.
    pub max_x: usize,
    pub max_y: usize,
}

/// Tabell 9-50: ctxIdxMap.
static CTX_IDX_MAP: [u8; 16] = [0, 1, 4, 5, 2, 3, 4, 5, 6, 6, 8, 8, 7, 7, 8, 0];

/// 9.3.4.2.5: sigCtx inom ett delblock, efter vilka grannar som är kodade
/// (bit 0 till höger, bit 1 under) och platsen y * 4 + x.
static SIG_PATTERN: [[u8; 16]; 4] = {
    let mut table = [[0u8; 16]; 4];
    let mut i = 0;
    while i < 16 {
        let (x, y) = (i & 3, i >> 2);
        table[0][i] = if x + y == 0 { 2 } else if x + y < 3 { 1 } else { 0 };
        table[1][i] = if y == 0 { 2 } else if y == 1 { 1 } else { 0 };
        table[2][i] = if x == 0 { 2 } else if x == 1 { 1 } else { 0 };
        table[3][i] = 2;
        i += 1;
    }
    table
};

const LEVEL_SCALE: [i64; 6] = [40, 45, 51, 57, 64, 72];

/// 9.3.3.11
#[inline(always)]
fn remaining(engine: &mut Engine, data: &[u8], rice: u32) -> Res<i32> {
    let mut prefix = 0;
    while prefix < 4 && engine.bypass(data) == 1 {
        prefix += 1;
    }
    if prefix < 4 {
        return Ok(((prefix << rice) + engine.bypass_bits(data, rice)) as i32);
    }
    long_remaining(engine, data, rice)
}

#[cold]
#[inline(never)]
fn long_remaining(engine: &mut Engine, data: &[u8], rice: u32) -> Res<i32> {
    if rice > 16 {
        return Err(Fault::Invalid("coeff_abs_level_remaining"));
    }
    // 9.3.3.3, en Exp-Golomb-kod.
    let (mut value, mut k) = (4 << rice, rice + 1);
    while engine.bypass(data) == 1 {
        value += 1 << k;
        k += 1;
        if k > 24 {
            return Err(Fault::Invalid("för långt värde"));
        }
    }
    Ok((value + engine.bypass_bits(data, k)) as i32)
}

impl<P: Pixel> Dec<'_, P> {
    /// qP för en färgkomponent (8.6.1 och 8.6.2).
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

    /// Läser koefficienterna för ett block till `self.coeffs`, skalade
    /// (utom när kodenheten går förbi kvantiseringen).
    pub(super) fn residual_coding(&mut self, log2: usize, c: usize, mode: usize) -> Res<Block> {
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
        // last_sig_coeff_x_prefix och last_sig_coeff_y_prefix (9.3.4.2.3).
        let (offset, shift) = if c == 0 { (3 * (log2 - 2) + ((log2 - 1) >> 2), (log2 + 1) >> 2) } else { (15, log2 - 2) };
        let most = (log2 << 1) - 1;
        let mut prefix = [0usize; 2];
        for (value, first) in prefix.iter_mut().zip([cabac::LAST_X_PREFIX, cabac::LAST_Y_PREFIX]) {
            while *value < most && self.cabac.flag(first + offset + (*value >> shift)) {
                *value += 1;
            }
        }
        let mut last = [0usize; 2];
        for (last, &prefix) in last.iter_mut().zip(&prefix) {
            *last = prefix;
            if prefix > 3 {
                let bits = (prefix >> 1) - 1;
                *last = (1 << bits) * (2 + (prefix & 1)) + self.cabac.bypass_bits(bits as u32) as usize;
            }
        }
        // 7.4.9.11: ordningen följer intraläget i små block.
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
        let pos_scan = &COEFF_SCAN[scan];
        let last_sub = usize::from(SUB_BLOCK_INDEX[log2 - 2][scan][(last_y >> 2) * 8 + (last_x >> 2)]);
        let last_pos = usize::from(COEFF_INDEX[scan][(last_y & 3) * 4 + (last_x & 3)]);

        // Skalningen (8.6.3).
        let depth = if c == 0 { self.depth_luma } else { self.depth_chroma };
        let qp = self.qp(c);
        let scale = LEVEL_SCALE[qp.rem_euclid(6) as usize] << (qp.max(0) / 6);
        let bd_shift = depth + log2 as u32 - 5;
        let round = 1i64 << (bd_shift - 1);
        let lists = self.sps.scaling_list_enabled && !(transform_skip && size > 4);
        let matrix = self.scaling_offset(log2, if cu.intra { c } else { 3 + c });

        let simple_context = extension.transform_skip_context_enabled && (transform_skip || cu.bypass);
        let sig_base = cabac::SIG_COEFF + 27 * chroma;
        let hiding = self.pps.sign_data_hiding_enabled
            && !(cu.bypass || (cu.intra && extension.implicit_rdpcm_enabled && transform_skip && (mode == 10 || mode == 26)) || explicit);
        let persistent = extension.persistent_rice_adaptation_enabled;
        let sb_type = 2 * usize::from(c == 0) + usize::from(transform_skip || cu.bypass);

        // Avkodaren hålls lokalt, så att den kan ligga i register.
        let mut engine = self.cabac.engine;
        let (data, contexts) = (&self.cabac.data[..], &mut self.cabac.contexts);

        // coded_sub_block_flag med en tom kant till höger och under.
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
            // sig_coeff_flag: platserna i den ordning de avkodas.
            let mut places = [0u8; 16];
            let mut count = 0;
            let mut highest = 15;
            let mut start = 16;
            if i == last_sub {
                places[0] = pos_scan[last_pos];
                count = 1;
                highest = last_pos;
                start = last_pos;
            }
            let pattern = &SIG_PATTERN[neighbours];
            let sub_base = if c == 0 {
                sig_base + if i > 0 { 3 } else { 0 } + if log2 == 3 { if scan == 0 { 9 } else { 15 } } else { 21 }
            } else {
                sig_base + if log2 == 3 { 9 } else { 12 }
            };
            let mut lowest = highest;
            for n in (0..start).rev() {
                let place = pos_scan[n];
                let significant = if n > 0 || !infer_dc {
                    let ctx = if simple_context {
                        cabac::SIG_COEFF + 42 + chroma
                    } else if log2 == 2 {
                        sig_base + usize::from(CTX_IDX_MAP[usize::from(place)])
                    } else if n == 0 && i == 0 {
                        sig_base
                    } else {
                        sub_base + usize::from(pattern[usize::from(place)])
                    };
                    engine.bin(data, contexts, ctx) != 0
                } else {
                    true
                };
                if significant {
                    if count == 0 {
                        highest = n;
                    }
                    places[count] = place;
                    count += 1;
                    lowest = n;
                    infer_dc = false;
                }
            }
            if count == 0 {
                continue;
            }
            // coeff_abs_level_greater1_flag och coeff_abs_level_greater2_flag (9.3.4.2.6, 9.3.4.2.7).
            let set = if i == 0 || c > 0 { 0 } else { 2 } + usize::from(i != last_sub && greater1_zero);
            let mut context = 1usize;
            let mut levels = [1i32; 16];
            let mut first_greater = usize::MAX;
            for (k, level) in levels.iter_mut().enumerate().take(count.min(8)) {
                if engine.bin(data, contexts, cabac::GREATER1 + 16 * chroma + 4 * set + context.min(3)) != 0 {
                    *level = 2;
                    context = 0;
                    if first_greater == usize::MAX {
                        first_greater = k;
                    }
                } else if context > 0 {
                    context += 1;
                }
            }
            greater1_zero = context == 0;
            if first_greater != usize::MAX && engine.bin(data, contexts, cabac::GREATER2 + 4 * chroma + set) != 0 {
                levels[first_greater] = 3;
            }
            let hidden = hiding && highest - lowest > 3;
            let signed = count - usize::from(hidden);
            let signs = engine.bypass_bits(data, signed as u32) << (16 - signed);
            let mut rice = if persistent { u32::from(contexts.stat_coeff[sb_type]) / 4 } else { 0 };
            let mut first_remaining = true;
            let mut sum = 0;
            for k in 0..count {
                let mut level = levels[k];
                let threshold = if k >= 8 {
                    1
                } else if k == first_greater {
                    3
                } else {
                    2
                };
                if level == threshold {
                    let remaining = remaining(&mut engine, data, rice)?;
                    level += remaining;
                    if level > 3 * (1 << rice) {
                        rice = if persistent { rice + 1 } else { (rice + 1).min(4) };
                    }
                    if persistent && first_remaining {
                        let stat = &mut contexts.stat_coeff[sb_type];
                        if remaining >= 3 << (*stat / 4) {
                            *stat += 1;
                        } else if 2 * remaining < 1 << (*stat / 4) && *stat > 0 {
                            *stat -= 1;
                        }
                    }
                    first_remaining = false;
                }
                sum += level;
                let mut negative = signs >> (15 - k) & 1 != 0;
                if hidden && k == count - 1 {
                    negative = sum & 1 != 0;
                }
                let level = i64::from(if negative { -level } else { level }.clamp(-32768, 32767));
                let (x, y) = (xs * 4 + usize::from(places[k] & 3), ys * 4 + usize::from(places[k] >> 2));
                (max_x, max_y) = (max_x.max(x), max_y.max(y));
                let at = y * size + x;
                self.coeffs[at] = if cu.bypass {
                    level as i16
                } else {
                    let factor = if lists { i64::from(self.info.scaling[matrix + at]) } else { 16 };
                    ((level * factor * scale + round) >> bd_shift).clamp(-32768, 32767) as i16
                };
            }
        }
        self.cabac.engine = engine;
        Ok(Block { transform_skip, rdpcm, max_x, max_y })
    }
}
