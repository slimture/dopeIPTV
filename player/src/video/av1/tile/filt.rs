//! What the filters after the decoding need from the tile: cdef_idx (5.11.55 and
//! 5.11.56) and the units for loop restoration (5.11.57 and 5.11.58).
use super::super::consts::*;
use super::super::lr::{LrUnit, count_units_in_frame};
use super::super::tables::*;
use super::{Block, TileParser};

/// inverse_recenter, 5.9.29.
pub(super) fn inverse_recenter(r: i32, v: i32) -> i32 {
    if v > 2 * r {
        v
    } else if v & 1 != 0 {
        r - ((v + 1) >> 1)
    } else {
        r + (v >> 1)
    }
}

impl TileParser<'_> {
    /// 5.11.55
    pub(super) fn clear_cdef(&mut self, r: usize, c: usize) {
        let n = self.sb4 >> 4;
        self.cdef_idx.fill(r >> 4, c >> 4, n, n, -1);
    }

    /// 5.11.56
    pub(super) fn read_cdef(&mut self, b: &Block) {
        let hdr = self.hdr;
        if b.skip || hdr.coded_lossless || !hdr.seq.enable_cdef || hdr.allow_intrabc {
            return;
        }
        let (r, c) = (b.mi_row >> 4, b.mi_col >> 4);
        if r >= self.cdef_idx.rows() || c >= self.cdef_idx.cols() {
            return;
        }
        if *self.cdef_idx.at(r, c) == -1 {
            let value = self.sym.literal(u32::from(hdr.cdef_bits.min(3))) as i8;
            // A block that is wider or higher than 64 fills all its parts.
            self.cdef_idx.fill(r, c, b.bh4.div_ceil(16), b.bw4.div_ceil(16), value);
        }
    }

    /// 5.11.57, for the superblock at (r, c).
    pub(super) fn read_lr(&mut self, r: usize, c: usize) {
        let hdr = self.hdr;
        if hdr.allow_intrabc {
            return;
        }
        let (w, h) = (self.sb4, self.sb4);
        for plane in 0..self.num_planes {
            let unit_size = hdr.loop_restoration_size[plane];
            if hdr.frame_restoration_type[plane] == RESTORE_NONE || unit_size == 0 {
                continue;
            }
            let (sx, sy) = if plane == 0 { (0, 0) } else { (self.sub_x, self.sub_y) };
            let unit_rows = count_units_in_frame(unit_size, (hdr.frame_height + sy) >> sy);
            let unit_cols = count_units_in_frame(unit_size, (hdr.upscaled_width + sx) >> sx);
            let unit_row_start = (r * (MI_SIZE >> sy) + unit_size - 1) / unit_size;
            let unit_row_end = unit_rows.min(((r + h) * (MI_SIZE >> sy) + unit_size - 1) / unit_size);
            let (numerator, denominator) = if hdr.use_superres {
                ((MI_SIZE >> sx) * hdr.superres_denom.clamp(SUPERRES_NUM, 16) as usize, unit_size * SUPERRES_NUM as usize)
            } else {
                (MI_SIZE >> sx, unit_size)
            };
            let unit_col_start = (c * numerator + denominator - 1) / denominator;
            let unit_col_end = unit_cols.min(((c + w) * numerator + denominator - 1) / denominator);
            for unit_row in unit_row_start..unit_row_end {
                for unit_col in unit_col_start..unit_col_end {
                    self.read_lr_unit(plane, unit_row, unit_col);
                }
            }
        }
    }

    /// 5.11.58
    fn read_lr_unit(&mut self, plane: usize, unit_row: usize, unit_col: usize) {
        let restoration_type = match self.hdr.frame_restoration_type[plane] {
            RESTORE_WIENER => {
                if self.sym.symbol(&mut self.cdfs.use_wiener) != 0 {
                    RESTORE_WIENER
                } else {
                    RESTORE_NONE
                }
            }
            RESTORE_SGRPROJ => {
                if self.sym.symbol(&mut self.cdfs.use_sgrproj) != 0 {
                    RESTORE_SGRPROJ
                } else {
                    RESTORE_NONE
                }
            }
            _ => self.sym.symbol(&mut self.cdfs.restoration_type) as u8,
        };
        let mut unit = LrUnit { kind: restoration_type, ..LrUnit::default() };
        if restoration_type == RESTORE_WIENER {
            for pass in 0..2 {
                // In the chroma planes the first coefficient is always zero.
                let first_coeff = usize::from(plane > 0);
                for j in first_coeff..3 {
                    let min = i32::from(WIENER_TAPS_MIN[j]);
                    let max = i32::from(WIENER_TAPS_MAX[j]);
                    let k = u32::from(WIENER_TAPS_K[j]);
                    let reference = i32::from(self.ref_lr_wiener[plane][pass][j]);
                    let v = self.decode_signed_subexp_with_ref_bool(min, max + 1, k, reference) as i8;
                    unit.wiener[pass][j] = v;
                    self.ref_lr_wiener[plane][pass][j] = v;
                }
            }
        } else if restoration_type == RESTORE_SGRPROJ {
            let lr_sgr_set = self.sym.literal(SGRPROJ_PARAMS_BITS as u32) as usize & 15;
            unit.sgr_set = lr_sgr_set as u8;
            for i in 0..2 {
                let radius = SGR_PARAMS[lr_sgr_set][i * 2];
                let min = i32::from(SGRPROJ_XQD_MIN[i]);
                let max = i32::from(SGRPROJ_XQD_MAX[i]);
                let v = if radius != 0 {
                    let reference = i32::from(self.ref_sgr_xqd[plane][i]);
                    self.decode_signed_subexp_with_ref_bool(min, max + 1, SGRPROJ_PRJ_SUBEXP_K as u32, reference)
                } else if i == 1 {
                    ((1 << SGRPROJ_PRJ_BITS) - i32::from(self.ref_sgr_xqd[plane][0])).clamp(min, max)
                } else {
                    0
                };
                unit.sgr_xqd[i] = v as i8;
                self.ref_sgr_xqd[plane][i] = v as i8;
            }
        }
        let grid = &mut self.lr_units[plane];
        if unit_row < grid.rows() && unit_col < grid.cols() {
            *grid.at_mut(unit_row, unit_col) = unit;
        }
    }

    /// decode_signed_subexp_with_ref_bool, 5.11.58. The answer is always in
    /// low..high.
    pub(super) fn decode_signed_subexp_with_ref_bool(&mut self, low: i32, high: i32, k: u32, r: i32) -> i32 {
        let mx = high - low;
        let r = (r - low).clamp(0, mx - 1);
        // decode_unsigned_subexp_with_ref_bool
        let v = self.decode_subexp_bool(mx, k);
        let x = if (r << 1) <= mx { inverse_recenter(r, v) } else { mx - 1 - inverse_recenter(mx - 1 - r, v) };
        (x + low).clamp(low, high - 1)
    }

    /// decode_subexp_bool, 5.11.58.
    fn decode_subexp_bool(&mut self, num_syms: i32, k: u32) -> i32 {
        let mut mk = 0;
        // After a few rounds mk + 3 * a is larger than any num_syms there is.
        for i in 0..16 {
            let b2 = if i != 0 { k + i - 1 } else { k };
            let a = 1 << b2;
            if num_syms <= mk + 3 * a {
                return self.sym.ns((num_syms - mk).max(1) as u32) as i32 + mk;
            }
            if self.sym.literal(1) == 0 {
                return self.sym.literal(b2) as i32 + mk;
            }
            mk += a;
        }
        mk
    }
}
