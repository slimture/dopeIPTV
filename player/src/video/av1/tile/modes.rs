//! Blockets lägen: mode_info (5.11.6) och allt under den utom paletten.
//! Kontexterna för varje symbol står i 8.3.2.
use super::super::consts::*;
use super::super::mvpred;
use super::super::obu::Error;
use super::super::tables::*;
// Tabellen, inte talet med samma namn bland konstanterna.
use super::super::tables::MAX_TX_DEPTH;
use super::super::types::*;
use super::{Block, SB4_MAX, TileParser, block_height, block_width, bsz, txs};

/// neg_deinterleave, 5.11.9.
pub(super) fn neg_deinterleave(diff: i32, reference: i32, max: i32) -> i32 {
    if reference == 0 {
        return diff;
    }
    if reference >= max - 1 {
        return max - diff - 1;
    }
    if 2 * reference < max {
        if diff <= 2 * reference {
            return if diff & 1 != 0 { reference + ((diff + 1) >> 1) } else { reference - (diff >> 1) };
        }
        diff
    } else {
        if diff <= 2 * (max - reference - 1) {
            return if diff & 1 != 0 { reference + ((diff + 1) >> 1) } else { reference - (diff >> 1) };
        }
        max - (diff + 1)
    }
}

/// ref_count_ctx, 8.3.2.
fn ref_count_ctx(counts0: u8, counts1: u8) -> usize {
    match counts0.cmp(&counts1) {
        std::cmp::Ordering::Less => 0,
        std::cmp::Ordering::Equal => 1,
        std::cmp::Ordering::Greater => 2,
    }
}

/// check_backward, 8.3.2.
fn check_backward(ref_frame: i8) -> bool {
    (BWDREF_FRAME..=ALTREF_FRAME).contains(&ref_frame)
}

/// is_samedir_ref_pair, 8.3.2.
fn is_samedir_ref_pair(ref0: i8, ref1: i8) -> bool {
    (ref0 >= BWDREF_FRAME) == (ref1 >= BWDREF_FRAME)
}

/// is_directional_mode, 5.11.44.
fn is_directional_mode(mode: u8) -> bool {
    (V_PRED..=D67_PRED).contains(&mode)
}

/// get_mode, 5.11.30.
fn get_mode(y_mode: u8, ref_list: usize) -> u8 {
    if ref_list == 0 {
        match y_mode {
            m if m < NEAREST_NEARESTMV => m,
            NEW_NEWMV | NEW_NEARESTMV | NEW_NEARMV => NEWMV,
            NEAREST_NEARESTMV | NEAREST_NEWMV => NEARESTMV,
            NEAR_NEARMV | NEAR_NEWMV => NEARMV,
            _ => GLOBALMV,
        }
    } else {
        match y_mode {
            NEW_NEWMV | NEAREST_NEWMV | NEAR_NEWMV => NEWMV,
            NEAREST_NEARESTMV | NEW_NEARESTMV => NEARESTMV,
            NEAR_NEARMV | NEW_NEARMV => NEARMV,
            _ => GLOBALMV,
        }
    }
}

impl TileParser<'_> {
    /// seg_feature_active, 5.11.14.
    fn seg_feature_active(&self, b: &Block, feature: usize) -> bool {
        self.hdr.seg_feature_active_idx(usize::from(b.segment_id), feature)
    }

    /// 5.11.7
    pub(super) fn intra_frame_mode_info(&mut self, b: &mut Block) -> Result<(), Error> {
        let hdr = self.hdr;
        b.skip = false;
        if hdr.seg_id_pre_skip {
            self.intra_segment_id(b)?;
        }
        b.skip_mode = false;
        self.read_skip(b);
        if !hdr.seg_id_pre_skip {
            self.intra_segment_id(b)?;
        }
        self.read_cdef(b);
        self.read_delta_qindex(b);
        self.read_delta_lf(b);
        self.read_deltas = false;
        b.ref_frame = [INTRA_FRAME, NONE];
        b.use_intrabc = hdr.allow_intrabc && self.sym.symbol(&mut self.cdfs.intrabc) != 0;
        if b.use_intrabc {
            b.is_inter = true;
            b.y_mode = DC_PRED;
            b.uv_mode = DC_PRED;
            b.motion_mode = SIMPLE;
            b.compound_type = COMPOUND_AVERAGE;
            b.palette_size = [0; 2];
            b.interp_filter = [BILINEAR; 2];
            let block = self.mv_block(b);
            mvpred::find_mv_stack(&self.mvf, &block, false, &mut self.stack);
            self.assign_mv(b, false)
        } else {
            b.is_inter = false;
            let above = if b.avail_u { self.mi.at(b.mi_row - 1, b.mi_col).y_mode } else { DC_PRED };
            let left = if b.avail_l { self.mi.at(b.mi_row, b.mi_col - 1).y_mode } else { DC_PRED };
            let above = usize::from(INTRA_MODE_CONTEXT[usize::from(above).min(INTRA_MODES - 1)]);
            let left = usize::from(INTRA_MODE_CONTEXT[usize::from(left).min(INTRA_MODES - 1)]);
            b.y_mode = self.sym.symbol(&mut self.cdfs.intra_frame_y_mode[above][left]) as u8;
            self.intra_modes_after_y(b);
            Ok(())
        }
    }

    /// Det intra_frame_mode_info och intra_block_mode_info har gemensamt
    /// efter YMode (5.11.7 och 5.11.22).
    fn intra_modes_after_y(&mut self, b: &mut Block) {
        self.intra_angle_info(b, 0);
        if b.has_chroma {
            // 8.3.2: uv_mode
            let cfl_allowed = if b.lossless {
                SUBSAMPLED_SIZE[bsz(b.mi_size)][self.sub_x][self.sub_y] == BLOCK_4X4
            } else {
                block_width(b.mi_size).max(block_height(b.mi_size)) <= 32
            };
            let y_mode = usize::from(b.y_mode).min(INTRA_MODES - 1);
            b.uv_mode = if cfl_allowed {
                self.sym.symbol(&mut self.cdfs.uv_mode_cfl_allowed[y_mode]) as u8
            } else {
                self.sym.symbol(&mut self.cdfs.uv_mode_cfl_not_allowed[y_mode]) as u8
            };
            if b.uv_mode == UV_CFL_PRED {
                self.read_cfl_alphas(b);
            }
            self.intra_angle_info(b, 1);
        }
        b.palette_size = [0; 2];
        if b.mi_size >= BLOCK_8X8
            && block_width(b.mi_size) <= 64
            && block_height(b.mi_size) <= 64
            && self.hdr.allow_screen_content_tools
        {
            self.palette_mode_info(b);
        }
        // filter_intra_mode_info, 5.11.24
        b.use_filter_intra = false;
        if self.hdr.seq.enable_filter_intra
            && b.y_mode == DC_PRED
            && b.palette_size[0] == 0
            && block_width(b.mi_size).max(block_height(b.mi_size)) <= 32
        {
            b.use_filter_intra = self.sym.symbol(&mut self.cdfs.filter_intra[bsz(b.mi_size)]) != 0;
            if b.use_filter_intra {
                b.filter_intra_mode = self.sym.symbol(&mut self.cdfs.filter_intra_mode) as u8;
            }
        }
    }

    /// intra_angle_info_y och intra_angle_info_uv, 5.11.42 och 5.11.43.
    fn intra_angle_info(&mut self, b: &mut Block, plane: usize) {
        let mode = if plane == 0 { b.y_mode } else { b.uv_mode };
        b.angle_delta[plane] = 0;
        if b.mi_size >= BLOCK_8X8 && is_directional_mode(mode) {
            let value = self.sym.symbol(&mut self.cdfs.angle_delta[usize::from(mode - V_PRED)]);
            b.angle_delta[plane] = (value as i32 - MAX_ANGLE_DELTA) as i8;
        }
    }

    /// 5.11.45
    fn read_cfl_alphas(&mut self, b: &mut Block) {
        let signs = self.sym.symbol(&mut self.cdfs.cfl_sign) + 1;
        let (sign_u, sign_v) = (signs / 3, signs % 3);
        for (plane, (sign, other)) in [(sign_u, sign_v), (sign_v, sign_u)].into_iter().enumerate() {
            b.cfl_alpha[plane] = 0;
            if sign != usize::from(CFL_SIGN_ZERO) {
                let ctx = ((sign - 1) * 3 + other).min(CFL_ALPHA_CONTEXTS - 1);
                let alpha = 1 + self.sym.symbol(&mut self.cdfs.cfl_alpha[ctx]) as i8;
                b.cfl_alpha[plane] = if sign == usize::from(CFL_SIGN_NEG) { -alpha } else { alpha };
            }
        }
    }

    /// 5.11.8
    fn intra_segment_id(&mut self, b: &mut Block) -> Result<(), Error> {
        if self.hdr.segmentation_enabled {
            self.read_segment_id(b)?;
        } else {
            b.segment_id = 0;
        }
        b.lossless = self.hdr.lossless_array[usize::from(b.segment_id)];
        Ok(())
    }

    /// 5.11.9
    fn read_segment_id(&mut self, b: &mut Block) -> Result<(), Error> {
        let (r, c) = (b.mi_row, b.mi_col);
        let seg = |row: usize, col: usize| i32::from(self.mi.at(row, col).segment_id.min(MAX_SEGMENTS as u8 - 1));
        let prev_ul = if b.avail_u && b.avail_l { seg(r - 1, c - 1) } else { -1 };
        let prev_u = if b.avail_u { seg(r - 1, c) } else { -1 };
        let prev_l = if b.avail_l { seg(r, c - 1) } else { -1 };
        let pred = if prev_u == -1 {
            prev_l.max(0)
        } else if prev_l == -1 || prev_ul == prev_u {
            prev_u
        } else {
            prev_l
        };
        if b.skip {
            b.segment_id = pred as u8;
            return Ok(());
        }
        let ctx = if prev_ul < 0 {
            0
        } else if prev_ul == prev_u && prev_ul == prev_l {
            2
        } else if prev_ul == prev_u || prev_ul == prev_l || prev_u == prev_l {
            1
        } else {
            0
        };
        let coded = self.sym.symbol(&mut self.cdfs.segment_id[ctx]) as i32;
        let last = i32::from(self.hdr.last_active_seg_id.min(MAX_SEGMENTS as u8 - 1));
        let id = neg_deinterleave(coded, pred, last + 1);
        // Krav på strömmen (6.10.9): 0..=LastActiveSegId.
        if !(0..=last).contains(&id) {
            return Err(Error::Invalid("segment_id utanför de segment som finns"));
        }
        b.segment_id = id as u8;
        Ok(())
    }

    /// 5.11.19
    fn inter_segment_id(&mut self, b: &mut Block, pre_skip: bool) -> Result<(), Error> {
        let hdr = self.hdr;
        if !hdr.segmentation_enabled {
            b.segment_id = 0;
            return Ok(());
        }
        let predicted = self.get_segment_id(b);
        if !hdr.segmentation_update_map {
            b.segment_id = predicted;
            return Ok(());
        }
        if pre_skip && !hdr.seg_id_pre_skip {
            b.segment_id = 0;
            return Ok(());
        }
        if !pre_skip && b.skip {
            self.set_seg_pred_context(b, 0);
            return self.read_segment_id(b);
        }
        if hdr.segmentation_temporal_update {
            let ctx = self.left_seg_pred[b.mi_row & (SB4_MAX - 1)]
                + self.above_seg_pred.get(b.mi_col - self.mi_col_start).copied().unwrap_or(0);
            let seg_id_predicted = self.sym.symbol(&mut self.cdfs.segment_id_predicted[usize::from(ctx).min(2)]) != 0;
            if seg_id_predicted {
                b.segment_id = predicted;
            } else {
                self.read_segment_id(b)?;
            }
            self.set_seg_pred_context(b, u8::from(seg_id_predicted));
            Ok(())
        } else {
            self.read_segment_id(b)
        }
    }

    /// AboveSegPredContext och LeftSegPredContext för blockets rutor.
    fn set_seg_pred_context(&mut self, b: &Block, value: u8) {
        let len = self.above_seg_pred.len();
        let from = (b.mi_col - self.mi_col_start).min(len);
        self.above_seg_pred[from..(from + b.bw4).min(len)].fill(value);
        for i in 0..b.bh4 {
            self.left_seg_pred[(b.mi_row + i) & (SB4_MAX - 1)] = value;
        }
    }

    /// 5.11.21: det minsta värdet i den del av blocket som ligger i bilden.
    fn get_segment_id(&self, b: &Block) -> u8 {
        let Some(prev) = &self.prev_segment_ids else { return 0 };
        let x_mis = (self.mi_cols - b.mi_col).min(b.bw4);
        let y_mis = (self.mi_rows - b.mi_row).min(b.bh4);
        let mut seg = MAX_SEGMENTS as u8 - 1;
        for y in 0..y_mis {
            for x in 0..x_mis {
                seg = seg.min(*prev.at(b.mi_row + y, b.mi_col + x));
            }
        }
        seg
    }

    /// 5.11.10
    fn read_skip_mode(&mut self, b: &mut Block) {
        if self.seg_feature_active(b, SEG_LVL_SKIP)
            || self.seg_feature_active(b, SEG_LVL_REF_FRAME)
            || self.seg_feature_active(b, SEG_LVL_GLOBALMV)
            || !self.hdr.skip_mode_present
            || block_width(b.mi_size) < 8
            || block_height(b.mi_size) < 8
        {
            b.skip_mode = false;
            return;
        }
        let mut ctx = 0;
        if b.avail_u {
            ctx += usize::from(self.mi.at(b.mi_row - 1, b.mi_col).skip_mode());
        }
        if b.avail_l {
            ctx += usize::from(self.mi.at(b.mi_row, b.mi_col - 1).skip_mode());
        }
        b.skip_mode = self.sym.symbol(&mut self.cdfs.skip_mode[ctx]) != 0;
    }

    /// 5.11.11
    fn read_skip(&mut self, b: &mut Block) {
        if self.hdr.seg_id_pre_skip && self.seg_feature_active(b, SEG_LVL_SKIP) {
            b.skip = true;
            return;
        }
        let mut ctx = 0;
        if b.avail_u {
            ctx += usize::from(self.mi.at(b.mi_row - 1, b.mi_col).skip());
        }
        if b.avail_l {
            ctx += usize::from(self.mi.at(b.mi_row, b.mi_col - 1).skip());
        }
        b.skip = self.sym.symbol(&mut self.cdfs.skip[ctx]) != 0;
    }

    /// 5.11.12
    fn read_delta_qindex(&mut self, b: &Block) {
        if (b.mi_size == self.sb_size && b.skip) || !self.read_deltas {
            return;
        }
        let mut delta_q_abs = self.sym.symbol(&mut self.cdfs.delta_q) as i32;
        if delta_q_abs == DELTA_Q_SMALL {
            let rem_bits = self.sym.literal(3) + 1;
            delta_q_abs = self.sym.literal(rem_bits) as i32 + (1 << rem_bits) + 1;
        }
        if delta_q_abs != 0 {
            let reduced = if self.sym.literal(1) != 0 { -delta_q_abs } else { delta_q_abs };
            let step = reduced << self.hdr.delta_q_res.min(3);
            self.current_q_index = (self.current_q_index + step).clamp(1, 255);
        }
    }

    /// 5.11.13
    fn read_delta_lf(&mut self, b: &Block) {
        let hdr = self.hdr;
        if (b.mi_size == self.sb_size && b.skip) || !self.read_deltas || !hdr.delta_lf_present {
            return;
        }
        let count = match (hdr.delta_lf_multi, self.num_planes > 1) {
            (false, _) => 1,
            (true, true) => FRAME_LF_COUNT,
            (true, false) => FRAME_LF_COUNT - 2,
        };
        for i in 0..count {
            let cdf = if hdr.delta_lf_multi { &mut self.cdfs.delta_lf_multi[i] } else { &mut self.cdfs.delta_lf };
            let mut delta_lf_abs = self.sym.symbol(cdf) as i32;
            if delta_lf_abs == DELTA_LF_SMALL {
                let n = self.sym.literal(3) + 1;
                delta_lf_abs = self.sym.literal(n) as i32 + (1 << n) + 1;
            }
            if delta_lf_abs != 0 {
                let reduced = if self.sym.literal(1) != 0 { -delta_lf_abs } else { delta_lf_abs };
                let level = i32::from(self.delta_lf[i]) + (reduced << hdr.delta_lf_res.min(3));
                self.delta_lf[i] = level.clamp(-MAX_LOOP_FILTER, MAX_LOOP_FILTER) as i8;
            }
        }
    }

    /// get_above_tx_width, 8.3.2 (txfm_split).
    fn get_above_tx_width(&self, b: &Block, row: usize, col: usize) -> usize {
        if row == b.mi_row {
            if !b.avail_u {
                return 64;
            }
            let above = self.mi.at(row - 1, col);
            if above.skip() && above.is_inter() {
                return block_width(above.mi_size);
            }
        }
        usize::from(TX_WIDTH[txs(self.mi.at(row - 1, col).inter_tx_size)])
    }

    /// get_left_tx_height, 8.3.2 (txfm_split).
    fn get_left_tx_height(&self, b: &Block, row: usize, col: usize) -> usize {
        if col == b.mi_col {
            if !b.avail_l {
                return 64;
            }
            let left = self.mi.at(row, col - 1);
            if left.skip() && left.is_inter() {
                return block_height(left.mi_size);
            }
        }
        usize::from(TX_HEIGHT[txs(self.mi.at(row, col - 1).inter_tx_size)])
    }

    /// 5.11.15
    pub(super) fn read_tx_size(&mut self, b: &mut Block, allow_select: bool) {
        if b.lossless {
            b.tx_size = TX_4X4;
            return;
        }
        let max_rect_tx_size = MAX_TX_SIZE_RECT[bsz(b.mi_size)];
        let max_tx_depth = MAX_TX_DEPTH[bsz(b.mi_size)];
        b.tx_size = max_rect_tx_size;
        if b.mi_size > BLOCK_4X4 && allow_select && self.hdr.tx_mode == TX_MODE_SELECT {
            // 8.3.2: tx_depth
            let max_tx_width = usize::from(TX_WIDTH[txs(max_rect_tx_size)]);
            let max_tx_height = usize::from(TX_HEIGHT[txs(max_rect_tx_size)]);
            let above_w = if b.avail_u {
                let above = self.mi.at(b.mi_row - 1, b.mi_col);
                if above.is_inter() { block_width(above.mi_size) } else { self.get_above_tx_width(b, b.mi_row, b.mi_col) }
            } else {
                0
            };
            let left_h = if b.avail_l {
                let left = self.mi.at(b.mi_row, b.mi_col - 1);
                if left.is_inter() { block_height(left.mi_size) } else { self.get_left_tx_height(b, b.mi_row, b.mi_col) }
            } else {
                0
            };
            let ctx = usize::from(above_w >= max_tx_width) + usize::from(left_h >= max_tx_height);
            let tx_depth = match max_tx_depth {
                4 => self.sym.symbol(&mut self.cdfs.tx_64x64[ctx]),
                3 => self.sym.symbol(&mut self.cdfs.tx_32x32[ctx]),
                2 => self.sym.symbol(&mut self.cdfs.tx_16x16[ctx]),
                _ => self.sym.symbol(&mut self.cdfs.tx_8x8[ctx]),
            };
            for _ in 0..tx_depth.min(2) {
                b.tx_size = SPLIT_TX_SIZE[txs(b.tx_size)];
            }
        }
    }

    /// 5.11.17
    pub(super) fn read_var_tx_size(&mut self, b: &mut Block, row: usize, col: usize, tx_sz: u8, depth: usize) {
        if row >= self.mi_rows || col >= self.mi_cols {
            return;
        }
        let w = usize::from(TX_WIDTH[txs(tx_sz)]);
        let h = usize::from(TX_HEIGHT[txs(tx_sz)]);
        let txfm_split = if tx_sz == TX_4X4 || depth == MAX_VARTX_DEPTH {
            false
        } else {
            let above = self.get_above_tx_width(b, row, col) < w;
            let left = self.get_left_tx_height(b, row, col) < h;
            // find_tx_size( size, size ) för size 8, 16, 32 och 64.
            let size = block_width(b.mi_size).max(block_height(b.mi_size)).min(64);
            let max_tx_sz = (size.trailing_zeros() as usize).clamp(3, 6) - 2;
            let tx_sz_sqr_up = usize::from(TX_SIZE_SQR_UP[txs(tx_sz)]);
            let ctx = usize::from(tx_sz_sqr_up != max_tx_sz) * 3 + (TX_SIZES - 1 - max_tx_sz) * 6 + usize::from(above) + usize::from(left);
            self.sym.symbol(&mut self.cdfs.txfm_split[ctx.min(TXFM_PARTITION_CONTEXTS - 1)]) != 0
        };
        let (w4, h4) = (w / MI_SIZE, h / MI_SIZE);
        if txfm_split {
            let sub_tx_sz = SPLIT_TX_SIZE[txs(tx_sz)];
            let step_w = usize::from(TX_WIDTH[txs(sub_tx_sz)]) / MI_SIZE;
            let step_h = usize::from(TX_HEIGHT[txs(sub_tx_sz)]) / MI_SIZE;
            for i in (0..h4).step_by(step_h) {
                for j in (0..w4).step_by(step_w) {
                    self.read_var_tx_size(b, row + i, col + j, sub_tx_sz, depth + 1);
                }
            }
        } else {
            for r in row..(row + h4).min(self.mi.rows()) {
                let len = w4.min(self.mi.cols() - col);
                for m in self.mi.row_mut(r, col, len) {
                    m.inter_tx_size = tx_sz;
                }
            }
            b.tx_size = tx_sz;
        }
    }

    /// 5.11.18
    pub(super) fn inter_frame_mode_info(&mut self, b: &mut Block) -> Result<(), Error> {
        let hdr = self.hdr;
        b.use_intrabc = false;
        b.left_ref = if b.avail_l { self.mi.at(b.mi_row, b.mi_col - 1).ref_frame } else { [INTRA_FRAME, NONE] };
        b.above_ref = if b.avail_u { self.mi.at(b.mi_row - 1, b.mi_col).ref_frame } else { [INTRA_FRAME, NONE] };
        b.left_intra = b.left_ref[0] <= INTRA_FRAME;
        b.above_intra = b.above_ref[0] <= INTRA_FRAME;
        b.left_single = b.left_ref[1] <= INTRA_FRAME;
        b.above_single = b.above_ref[1] <= INTRA_FRAME;
        b.skip = false;
        self.inter_segment_id(b, true)?;
        self.read_skip_mode(b);
        if b.skip_mode {
            b.skip = true;
        } else {
            self.read_skip(b);
        }
        if !hdr.seg_id_pre_skip {
            self.inter_segment_id(b, false)?;
        }
        b.lossless = hdr.lossless_array[usize::from(b.segment_id)];
        self.read_cdef(b);
        self.read_delta_qindex(b);
        self.read_delta_lf(b);
        self.read_deltas = false;
        self.read_is_inter(b);
        if b.is_inter {
            self.inter_block_mode_info(b)
        } else {
            // intra_block_mode_info, 5.11.22
            b.ref_frame = [INTRA_FRAME, NONE];
            let ctx = usize::from(SIZE_GROUP[bsz(b.mi_size)]).min(BLOCK_SIZE_GROUPS - 1);
            b.y_mode = self.sym.symbol(&mut self.cdfs.y_mode[ctx]) as u8;
            self.intra_modes_after_y(b);
            Ok(())
        }
    }

    /// 5.11.20
    fn read_is_inter(&mut self, b: &mut Block) {
        let hdr = self.hdr;
        b.is_inter = if b.skip_mode {
            true
        } else if self.seg_feature_active(b, SEG_LVL_REF_FRAME) {
            hdr.feature_data[usize::from(b.segment_id)][SEG_LVL_REF_FRAME] != i32::from(INTRA_FRAME)
        } else if self.seg_feature_active(b, SEG_LVL_GLOBALMV) {
            true
        } else {
            let ctx = if b.avail_u && b.avail_l {
                if b.left_intra && b.above_intra { 3 } else { usize::from(b.left_intra || b.above_intra) }
            } else if b.avail_u || b.avail_l {
                2 * usize::from(if b.avail_u { b.above_intra } else { b.left_intra })
            } else {
                0
            };
            self.sym.symbol(&mut self.cdfs.is_inter[ctx]) != 0
        };
    }

    /// 5.11.23
    fn inter_block_mode_info(&mut self, b: &mut Block) -> Result<(), Error> {
        let hdr = self.hdr;
        b.palette_size = [0; 2];
        self.read_ref_frames(b);
        // Allt efter det här slår i tabeller med referensbilden.
        if !(LAST_FRAME..=ALTREF_FRAME).contains(&b.ref_frame[0]) || !(NONE..=ALTREF_FRAME).contains(&b.ref_frame[1]) {
            return Err(Error::Invalid("omöjlig referensbild för ett block"));
        }
        let is_compound = b.ref_frame[1] > INTRA_FRAME;
        let block = self.mv_block(b);
        mvpred::find_mv_stack(&self.mvf, &block, is_compound, &mut self.stack);
        let new_mv_ctx = self.stack.new_mv_context.min(NEW_MV_CONTEXTS - 1);
        let ref_mv_ctx = self.stack.ref_mv_context.min(REF_MV_CONTEXTS - 1);
        let zero_mv_ctx = self.stack.zero_mv_context.min(ZERO_MV_CONTEXTS - 1);
        let num_mv_found = self.stack.num_mv_found;
        b.y_mode = if b.skip_mode {
            NEAREST_NEARESTMV
        } else if self.seg_feature_active(b, SEG_LVL_SKIP) || self.seg_feature_active(b, SEG_LVL_GLOBALMV) {
            GLOBALMV
        } else if is_compound {
            let ctx = COMPOUND_MODE_CTX_MAP[(ref_mv_ctx >> 1).min(2)][new_mv_ctx.min(COMP_NEWMV_CTXS - 1)];
            NEAREST_NEARESTMV + self.sym.symbol(&mut self.cdfs.compound_mode[usize::from(ctx).min(COMPOUND_MODE_CONTEXTS - 1)]) as u8
        } else if self.sym.symbol(&mut self.cdfs.new_mv[new_mv_ctx]) == 0 {
            NEWMV
        } else if self.sym.symbol(&mut self.cdfs.zero_mv[zero_mv_ctx]) == 0 {
            GLOBALMV
        } else if self.sym.symbol(&mut self.cdfs.ref_mv[ref_mv_ctx]) == 0 {
            NEARESTMV
        } else {
            NEARMV
        };
        let mut ref_mv_idx = 0;
        let has_nearmv = matches!(b.y_mode, NEARMV | NEAR_NEARMV | NEAR_NEWMV | NEW_NEARMV);
        let first = if b.y_mode == NEWMV || b.y_mode == NEW_NEWMV {
            Some(0)
        } else if has_nearmv {
            ref_mv_idx = 1;
            Some(1)
        } else {
            None
        };
        if let Some(first) = first {
            for idx in first..first + 2 {
                if num_mv_found > idx + 1 {
                    let ctx = self.stack.drl_ctx_stack[idx].min(DRL_MODE_CONTEXTS - 1);
                    if self.sym.symbol(&mut self.cdfs.drl_mode[ctx]) == 0 {
                        ref_mv_idx = idx;
                        break;
                    }
                    ref_mv_idx = idx + 1;
                }
            }
        }
        self.assign_mv_at(b, is_compound, ref_mv_idx)?;
        self.read_interintra_mode(b, is_compound);
        self.read_motion_mode(b, is_compound);
        self.read_compound_type(b, is_compound);
        if hdr.interpolation_filter == SWITCHABLE {
            let dirs = if hdr.seq.enable_dual_filter { 2 } else { 1 };
            for dir in 0..dirs {
                b.interp_filter[dir] = if self.needs_interp_filter(b) {
                    // 8.3.2: interp_filter
                    let mut ctx = ((dir & 1) * 2 + usize::from(b.ref_frame[1] > INTRA_FRAME)) * 4;
                    let kind = |avail: bool, row: usize, col: usize| {
                        if avail {
                            let m = self.mi.at(row, col);
                            if m.ref_frame[0] == b.ref_frame[0] || m.ref_frame[1] == b.ref_frame[0] {
                                return usize::from(m.interp_filter[dir]).min(3);
                            }
                        }
                        3
                    };
                    let left_type = kind(b.avail_l, b.mi_row, b.mi_col.wrapping_sub(1));
                    let above_type = kind(b.avail_u, b.mi_row.wrapping_sub(1), b.mi_col);
                    ctx += if left_type == above_type {
                        left_type
                    } else if left_type == 3 {
                        above_type
                    } else if above_type == 3 {
                        left_type
                    } else {
                        3
                    };
                    self.sym.symbol(&mut self.cdfs.interp_filter[ctx]) as u8
                } else {
                    EIGHTTAP
                };
            }
            if !hdr.seq.enable_dual_filter {
                b.interp_filter[1] = b.interp_filter[0];
            }
        } else {
            b.interp_filter = [hdr.interpolation_filter; 2];
        }
        Ok(())
    }

    /// needs_interp_filter, 5.11.23.
    fn needs_interp_filter(&self, b: &Block) -> bool {
        let large = block_width(b.mi_size).min(block_height(b.mi_size)) >= 8;
        let gm = |ref_frame: i8| self.hdr.gm_type[usize::from(ref_frame.clamp(0, 7) as u8)];
        if b.skip_mode || b.motion_mode == LOCALWARP {
            false
        } else if large && b.y_mode == GLOBALMV {
            gm(b.ref_frame[0]) == TRANSLATION
        } else if large && b.y_mode == GLOBAL_GLOBALMV {
            gm(b.ref_frame[0]) == TRANSLATION || gm(b.ref_frame[1]) == TRANSLATION
        } else {
            true
        }
    }

    /// 5.11.25
    fn read_ref_frames(&mut self, b: &mut Block) {
        let hdr = self.hdr;
        if b.skip_mode {
            b.ref_frame = hdr.skip_mode_frame;
            return;
        }
        if self.seg_feature_active(b, SEG_LVL_REF_FRAME) {
            b.ref_frame = [hdr.feature_data[usize::from(b.segment_id)][SEG_LVL_REF_FRAME].clamp(0, 7) as i8, NONE];
            return;
        }
        if self.seg_feature_active(b, SEG_LVL_SKIP) || self.seg_feature_active(b, SEG_LVL_GLOBALMV) {
            b.ref_frame = [LAST_FRAME, NONE];
            return;
        }
        // count_refs, 8.3.2, för varje referensbild.
        let mut count = [0u8; 8];
        for r in [b.above_ref[0], b.above_ref[1], b.left_ref[0], b.left_ref[1]] {
            if (LAST_FRAME..=ALTREF_FRAME).contains(&r) {
                count[r as usize] += 1;
            }
        }
        let n = |r: i8| count[r as usize];
        let fwd = n(LAST_FRAME) + n(LAST2_FRAME) + n(LAST3_FRAME) + n(GOLDEN_FRAME);
        let bwd = n(BWDREF_FRAME) + n(ALTREF2_FRAME) + n(ALTREF_FRAME);
        // Kontexterna i 8.3.2 med namn efter den symbol som först har dem.
        let ctx_p1 = ref_count_ctx(fwd, bwd);
        let ctx_comp_ref = ref_count_ctx(n(LAST_FRAME) + n(LAST2_FRAME), n(LAST3_FRAME) + n(GOLDEN_FRAME));
        let ctx_comp_ref_p1 = ref_count_ctx(n(LAST_FRAME), n(LAST2_FRAME));
        let ctx_comp_ref_p2 = ref_count_ctx(n(LAST3_FRAME), n(GOLDEN_FRAME));
        let ctx_comp_bwdref = ref_count_ctx(n(BWDREF_FRAME) + n(ALTREF2_FRAME), n(ALTREF_FRAME));
        let ctx_comp_bwdref_p1 = ref_count_ctx(n(BWDREF_FRAME), n(ALTREF2_FRAME));

        let comp_mode = if hdr.reference_select && b.bw4.min(b.bh4) >= 2 {
            let ctx = if b.avail_u && b.avail_l {
                if b.above_single && b.left_single {
                    usize::from(check_backward(b.above_ref[0]) ^ check_backward(b.left_ref[0]))
                } else if b.above_single {
                    2 + usize::from(check_backward(b.above_ref[0]) || b.above_intra)
                } else if b.left_single {
                    2 + usize::from(check_backward(b.left_ref[0]) || b.left_intra)
                } else {
                    4
                }
            } else if b.avail_u {
                if b.above_single { usize::from(check_backward(b.above_ref[0])) } else { 3 }
            } else if b.avail_l {
                if b.left_single { usize::from(check_backward(b.left_ref[0])) } else { 3 }
            } else {
                1
            };
            self.sym.symbol(&mut self.cdfs.comp_mode[ctx]) as u8
        } else {
            SINGLE_REFERENCE
        };
        if comp_mode == COMPOUND_REFERENCE {
            // 8.3.2: comp_ref_type
            let (above0, above1, left0, left1) = (b.above_ref[0], b.above_ref[1], b.left_ref[0], b.left_ref[1]);
            let above_comp_inter = b.avail_u && !b.above_intra && !b.above_single;
            let left_comp_inter = b.avail_l && !b.left_intra && !b.left_single;
            let above_uni_comp = above_comp_inter && is_samedir_ref_pair(above0, above1);
            let left_uni_comp = left_comp_inter && is_samedir_ref_pair(left0, left1);
            let ctx = if b.avail_u && !b.above_intra && b.avail_l && !b.left_intra {
                let samedir = usize::from(is_samedir_ref_pair(above0, left0));
                if !above_comp_inter && !left_comp_inter {
                    1 + 2 * samedir
                } else if !above_comp_inter {
                    if !left_uni_comp { 1 } else { 3 + samedir }
                } else if !left_comp_inter {
                    if !above_uni_comp { 1 } else { 3 + samedir }
                } else if !above_uni_comp && !left_uni_comp {
                    0
                } else if !above_uni_comp || !left_uni_comp {
                    2
                } else {
                    3 + usize::from((above0 == BWDREF_FRAME) == (left0 == BWDREF_FRAME))
                }
            } else if b.avail_u && b.avail_l {
                if above_comp_inter {
                    1 + 2 * usize::from(above_uni_comp)
                } else if left_comp_inter {
                    1 + 2 * usize::from(left_uni_comp)
                } else {
                    2
                }
            } else if above_comp_inter {
                4 * usize::from(above_uni_comp)
            } else if left_comp_inter {
                4 * usize::from(left_uni_comp)
            } else {
                2
            };
            let comp_ref_type = self.sym.symbol(&mut self.cdfs.comp_ref_type[ctx]) as u8;
            if comp_ref_type == UNIDIR_COMP_REFERENCE {
                if self.sym.symbol(&mut self.cdfs.uni_comp_ref[ctx_p1][0]) != 0 {
                    b.ref_frame = [BWDREF_FRAME, ALTREF_FRAME];
                } else {
                    let ctx = ref_count_ctx(n(LAST2_FRAME), n(LAST3_FRAME) + n(GOLDEN_FRAME));
                    if self.sym.symbol(&mut self.cdfs.uni_comp_ref[ctx][1]) != 0 {
                        if self.sym.symbol(&mut self.cdfs.uni_comp_ref[ctx_comp_ref_p2][2]) != 0 {
                            b.ref_frame = [LAST_FRAME, GOLDEN_FRAME];
                        } else {
                            b.ref_frame = [LAST_FRAME, LAST3_FRAME];
                        }
                    } else {
                        b.ref_frame = [LAST_FRAME, LAST2_FRAME];
                    }
                }
            } else {
                if self.sym.symbol(&mut self.cdfs.comp_ref[ctx_comp_ref][0]) == 0 {
                    let p1 = self.sym.symbol(&mut self.cdfs.comp_ref[ctx_comp_ref_p1][1]) != 0;
                    b.ref_frame[0] = if p1 { LAST2_FRAME } else { LAST_FRAME };
                } else {
                    let p2 = self.sym.symbol(&mut self.cdfs.comp_ref[ctx_comp_ref_p2][2]) != 0;
                    b.ref_frame[0] = if p2 { GOLDEN_FRAME } else { LAST3_FRAME };
                }
                if self.sym.symbol(&mut self.cdfs.comp_bwd_ref[ctx_comp_bwdref][0]) == 0 {
                    let p1 = self.sym.symbol(&mut self.cdfs.comp_bwd_ref[ctx_comp_bwdref_p1][1]) != 0;
                    b.ref_frame[1] = if p1 { ALTREF2_FRAME } else { BWDREF_FRAME };
                } else {
                    b.ref_frame[1] = ALTREF_FRAME;
                }
            }
        } else {
            if self.sym.symbol(&mut self.cdfs.single_ref[ctx_p1][0]) != 0 {
                if self.sym.symbol(&mut self.cdfs.single_ref[ctx_comp_bwdref][1]) == 0 {
                    let p6 = self.sym.symbol(&mut self.cdfs.single_ref[ctx_comp_bwdref_p1][5]) != 0;
                    b.ref_frame[0] = if p6 { ALTREF2_FRAME } else { BWDREF_FRAME };
                } else {
                    b.ref_frame[0] = ALTREF_FRAME;
                }
            } else if self.sym.symbol(&mut self.cdfs.single_ref[ctx_comp_ref][2]) != 0 {
                let p5 = self.sym.symbol(&mut self.cdfs.single_ref[ctx_comp_ref_p2][4]) != 0;
                b.ref_frame[0] = if p5 { GOLDEN_FRAME } else { LAST3_FRAME };
            } else {
                let p4 = self.sym.symbol(&mut self.cdfs.single_ref[ctx_comp_ref_p1][3]) != 0;
                b.ref_frame[0] = if p4 { LAST2_FRAME } else { LAST_FRAME };
            }
            b.ref_frame[1] = NONE;
        }
    }

    /// assign_mv (5.11.26) för intrabc, där RefMvIdx inte finns.
    fn assign_mv(&mut self, b: &mut Block, is_compound: bool) -> Result<(), Error> {
        self.assign_mv_at(b, is_compound, 0)
    }

    /// 5.11.26, och kravet i 6.10.25 på att vektorerna är giltiga.
    fn assign_mv_at(&mut self, b: &mut Block, is_compound: bool, ref_mv_idx: usize) -> Result<(), Error> {
        let mut mv = [[0i32; 2]; 2];
        for i in 0..1 + usize::from(is_compound) {
            let comp_mode = if b.use_intrabc { NEWMV } else { get_mode(b.y_mode, i) };
            let pred_mv = if b.use_intrabc {
                let mut pred = self.stack.ref_stack_mv[0][0];
                if pred == [0, 0] {
                    pred = self.stack.ref_stack_mv[1][0];
                }
                if pred == [0, 0] {
                    let sb_size4 = self.sb4 as i32;
                    if b.mi_row < self.mi_row_start + self.sb4 {
                        pred = [0, (-(sb_size4 * MI_SIZE as i32 + INTRABC_DELAY_PIXELS) * 8) as i16];
                    } else {
                        pred = [(-(sb_size4 * MI_SIZE as i32 * 8)) as i16, 0];
                    }
                }
                pred
            } else if comp_mode == GLOBALMV {
                self.stack.global_mvs[i]
            } else {
                let mut pos = if comp_mode == NEARESTMV { 0 } else { ref_mv_idx };
                if comp_mode == NEWMV && self.stack.num_mv_found <= 1 {
                    pos = 0;
                }
                self.stack.ref_stack_mv[pos.min(MAX_REF_MV_STACK_SIZE - 1)][i]
            };
            mv[i] = [i32::from(pred_mv[0]), i32::from(pred_mv[1])];
            if comp_mode == NEWMV {
                // read_mv, 5.11.31
                let mv_ctx = if b.use_intrabc { MV_INTRABC_CONTEXT } else { 0 };
                let mv_joint = self.sym.symbol(&mut self.cdfs.mv_joint[mv_ctx]) as u8;
                if mv_joint == MV_JOINT_HZVNZ || mv_joint == MV_JOINT_HNZVNZ {
                    mv[i][0] += self.read_mv_component(mv_ctx, 0);
                }
                if mv_joint == MV_JOINT_HNZVZ || mv_joint == MV_JOINT_HNZVNZ {
                    mv[i][1] += self.read_mv_component(mv_ctx, 1);
                }
            }
        }
        if !self.is_mv_valid(b, is_compound, &mv) {
            return Err(Error::Invalid(if b.use_intrabc {
                "intrabc pekar utanför det som får läsas"
            } else {
                "rörelsevektor utanför det tillåtna området"
            }));
        }
        b.mv = [[mv[0][0] as i16, mv[0][1] as i16], [mv[1][0] as i16, mv[1][1] as i16]];
        Ok(())
    }

    /// 5.11.32
    fn read_mv_component(&mut self, ctx: usize, comp: usize) -> i32 {
        let hdr = self.hdr;
        let mv_sign = self.sym.symbol(&mut self.cdfs.mv_sign[ctx][comp]) != 0;
        let mv_class = self.sym.symbol(&mut self.cdfs.mv_class[ctx][comp]).min(MV_CLASSES - 1);
        let mag = if mv_class == usize::from(MV_CLASS_0) {
            let mv_class0_bit = self.sym.symbol(&mut self.cdfs.mv_class0_bit[ctx][comp]);
            let mv_class0_fr = if hdr.force_integer_mv {
                3
            } else {
                self.sym.symbol(&mut self.cdfs.mv_class0_fr[ctx][comp][mv_class0_bit.min(1)])
            };
            let mv_class0_hp =
                if hdr.allow_high_precision_mv { self.sym.symbol(&mut self.cdfs.mv_class0_hp[ctx][comp]) } else { 1 };
            ((mv_class0_bit << 3) | (mv_class0_fr << 1) | mv_class0_hp) + 1
        } else {
            let mut d = 0;
            for i in 0..mv_class {
                d |= self.sym.symbol(&mut self.cdfs.mv_bit[ctx][comp][i]) << i;
            }
            let mv_fr = if hdr.force_integer_mv { 3 } else { self.sym.symbol(&mut self.cdfs.mv_fr[ctx][comp]) };
            let mv_hp = if hdr.allow_high_precision_mv { self.sym.symbol(&mut self.cdfs.mv_hp[ctx][comp]) } else { 1 };
            (CLASS0_SIZE << (mv_class + 2)) + ((d << 3) | (mv_fr << 1) | mv_hp) + 1
        };
        if mv_sign { -(mag as i32) } else { mag as i32 }
    }

    /// is_mv_valid, 6.10.25.
    fn is_mv_valid(&self, b: &Block, is_compound: bool, mv: &[[i32; 2]; 2]) -> bool {
        for v in mv.iter().take(1 + usize::from(is_compound)) {
            if v[0].abs() >= 1 << 14 || v[1].abs() >= 1 << 14 {
                return false;
            }
        }
        if !b.use_intrabc {
            return true;
        }
        let bw = block_width(b.mi_size) as i32;
        let bh = block_height(b.mi_size) as i32;
        if mv[0][0] & 7 != 0 || mv[0][1] & 7 != 0 {
            return false;
        }
        let delta_row = mv[0][0] >> 3;
        let delta_col = mv[0][1] >> 3;
        let mi = MI_SIZE as i32;
        let mut src_top_edge = b.mi_row as i32 * mi + delta_row;
        let mut src_left_edge = b.mi_col as i32 * mi + delta_col;
        let src_bottom_edge = src_top_edge + bh;
        let src_right_edge = src_left_edge + bw;
        if b.has_chroma {
            if bw < 8 && self.sub_x != 0 {
                src_left_edge -= 4;
            }
            if bh < 8 && self.sub_y != 0 {
                src_top_edge -= 4;
            }
        }
        if src_top_edge < self.mi_row_start as i32 * mi
            || src_left_edge < self.mi_col_start as i32 * mi
            || src_bottom_edge > self.mi_row_end as i32 * mi
            || src_right_edge > self.mi_col_end as i32 * mi
        {
            return false;
        }
        let sb_h = self.sb4 as i32 * mi;
        let active_sb_row = (b.mi_row as i32 * mi) / sb_h;
        let active_sb64_col = (b.mi_col as i32 * mi) >> 6;
        let src_sb_row = (src_bottom_edge - 1) / sb_h;
        let src_sb64_col = (src_right_edge - 1) >> 6;
        let total_sb64_per_row = i64::from((((self.mi_col_end - self.mi_col_start - 1) >> 4) + 1) as i32);
        let active_sb64 = i64::from(active_sb_row) * total_sb64_per_row + i64::from(active_sb64_col);
        let src_sb64 = i64::from(src_sb_row) * total_sb64_per_row + i64::from(src_sb64_col);
        if src_sb64 >= active_sb64 - INTRABC_DELAY_SB64 as i64 {
            return false;
        }
        let gradient = 1 + INTRABC_DELAY_SB64 as i32 + i32::from(self.sb4 == 32);
        let wf_offset = gradient * (active_sb_row - src_sb_row);
        !(src_sb_row > active_sb_row || src_sb64_col >= active_sb64_col - INTRABC_DELAY_SB64 as i32 + wf_offset)
    }

    /// 5.11.28
    fn read_interintra_mode(&mut self, b: &mut Block, is_compound: bool) {
        b.interintra = false;
        if !b.skip_mode
            && self.hdr.seq.enable_interintra_compound
            && !is_compound
            && b.mi_size >= BLOCK_8X8
            && b.mi_size <= BLOCK_32X32
        {
            let ctx = usize::from(SIZE_GROUP[bsz(b.mi_size)]).clamp(1, 3) - 1;
            b.interintra = self.sym.symbol(&mut self.cdfs.inter_intra[ctx]) != 0;
            if b.interintra {
                b.interintra_mode = self.sym.symbol(&mut self.cdfs.inter_intra_mode[ctx]) as u8;
                b.ref_frame[1] = INTRA_FRAME;
                b.angle_delta = [0; 2];
                b.use_filter_intra = false;
                b.wedge_interintra = self.sym.symbol(&mut self.cdfs.wedge_inter_intra[bsz(b.mi_size)]) != 0;
                if b.wedge_interintra {
                    b.wedge_index = self.sym.symbol(&mut self.cdfs.wedge_index[bsz(b.mi_size)]) as u8;
                    b.wedge_sign = 0;
                }
            }
        }
    }

    /// 5.11.27
    fn read_motion_mode(&mut self, b: &mut Block, is_compound: bool) {
        let hdr = self.hdr;
        b.motion_mode = SIMPLE;
        if b.skip_mode || !hdr.is_motion_mode_switchable || block_width(b.mi_size).min(block_height(b.mi_size)) < 8 {
            return;
        }
        let ref0 = usize::from(b.ref_frame[0].clamp(0, 7) as u8);
        if !hdr.force_integer_mv && (b.y_mode == GLOBALMV || b.y_mode == GLOBAL_GLOBALMV) && hdr.gm_type[ref0] > TRANSLATION {
            return;
        }
        let block = self.mv_block(b);
        if is_compound || b.ref_frame[1] == INTRA_FRAME || !mvpred::has_overlappable_candidates(&self.mvf, &block) {
            return;
        }
        let samples = mvpred::find_warp_samples(&self.mvf, &block, b.mv[0]);
        b.num_samples = samples.num_samples.min(LEAST_SQUARES_SAMPLES_MAX) as u8;
        if hdr.force_integer_mv || samples.num_samples == 0 || !hdr.allow_warped_motion || self.scaled[ref0] {
            let use_obmc = self.sym.symbol(&mut self.cdfs.use_obmc[bsz(b.mi_size)]) != 0;
            b.motion_mode = if use_obmc { OBMC } else { SIMPLE };
        } else {
            b.motion_mode = self.sym.symbol(&mut self.cdfs.motion_mode[bsz(b.mi_size)]) as u8;
        }
        if b.motion_mode == LOCALWARP {
            self.warp = samples.cand_list;
        }
    }

    /// 5.11.29
    fn read_compound_type(&mut self, b: &mut Block, is_compound: bool) {
        let hdr = self.hdr;
        b.comp_group_idx = false;
        b.compound_idx = true;
        if b.skip_mode {
            b.compound_type = COMPOUND_AVERAGE;
            return;
        }
        if !is_compound {
            b.compound_type = match (b.interintra, b.wedge_interintra) {
                (true, true) => COMPOUND_WEDGE,
                (true, false) => COMPOUND_INTRA,
                (false, _) => COMPOUND_AVERAGE,
            };
            return;
        }
        let n = WEDGE_BITS[bsz(b.mi_size)];
        // Grannarnas bidrag till kontexterna för comp_group_idx och compound_idx (8.3.2).
        let neighbor = |avail: bool, single: bool, ref0: i8, row: usize, col: usize, flag: u8, alt: usize| {
            if !avail {
                0
            } else if !single {
                usize::from(self.mi.at(row, col).flags & flag != 0)
            } else if ref0 == ALTREF_FRAME {
                alt
            } else {
                0
            }
        };
        let (r, c) = (b.mi_row, b.mi_col);
        if hdr.seq.enable_masked_compound {
            let ctx = neighbor(b.avail_u, b.above_single, b.above_ref[0], r.wrapping_sub(1), c, MI_COMP_GROUP_IDX, 3)
                + neighbor(b.avail_l, b.left_single, b.left_ref[0], r, c.wrapping_sub(1), MI_COMP_GROUP_IDX, 3);
            b.comp_group_idx = self.sym.symbol(&mut self.cdfs.comp_group_idx[ctx.min(5)]) != 0;
        }
        if !b.comp_group_idx {
            if hdr.seq.enable_jnt_comp {
                let dist = |ref_frame: i8| {
                    hdr.seq.get_relative_dist(hdr.order_hints[usize::from(ref_frame.clamp(0, 7) as u8)], hdr.order_hint).abs()
                };
                let ctx = (if dist(b.ref_frame[0]) == dist(b.ref_frame[1]) { 3 } else { 0 })
                    + neighbor(b.avail_u, b.above_single, b.above_ref[0], r.wrapping_sub(1), c, MI_COMPOUND_IDX, 1)
                    + neighbor(b.avail_l, b.left_single, b.left_ref[0], r, c.wrapping_sub(1), MI_COMPOUND_IDX, 1);
                b.compound_idx = self.sym.symbol(&mut self.cdfs.compound_idx[ctx.min(5)]) != 0;
                b.compound_type = if b.compound_idx { COMPOUND_AVERAGE } else { COMPOUND_DISTANCE };
            } else {
                b.compound_type = COMPOUND_AVERAGE;
            }
        } else if n == 0 {
            b.compound_type = COMPOUND_DIFFWTD;
        } else {
            b.compound_type = self.sym.symbol(&mut self.cdfs.compound_type[bsz(b.mi_size)]) as u8;
        }
        if b.compound_type == COMPOUND_WEDGE {
            b.wedge_index = self.sym.symbol(&mut self.cdfs.wedge_index[bsz(b.mi_size)]) as u8;
            b.wedge_sign = self.sym.literal(1) as u8;
        } else if b.compound_type == COMPOUND_DIFFWTD {
            b.mask_type = self.sym.literal(1) as u8;
        }
    }
}
