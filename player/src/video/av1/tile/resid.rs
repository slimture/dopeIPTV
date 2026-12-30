//! The residual after the prediction: residual (5.11.34), transform_block
//! (5.11.35), transform_tree (5.11.36) and get_tx_size (5.11.37), and
//! the quantizer values for the block (7.12.2).
use super::super::consts::*;
use super::super::header::FrameHeader;
use super::super::obu::Error;
use super::super::rec::{RowRec, TxRec};
use super::super::tables::*;
use super::{Block, TileParser, block_height, block_width, bsz, txs};

/// get_dc_quant and get_ac_quant (7.12.2) for a segment at a certain
/// CurrentQIndex, and which quantizer matrix applies.
#[derive(Clone, Copy, Default)]
pub(super) struct Quant {
    valid: bool,
    segment_id: u8,
    q_index: i32,
    pub(super) dc: [u32; 3],
    pub(super) ac: [u32; 3],
    /// SegQMLevel per plane. 15 means no matrix.
    pub(super) qm_level: [u8; 3],
}

impl Quant {
    /// Recomputes the values if the segment or CurrentQIndex has changed.
    pub(super) fn update(&mut self, hdr: &FrameHeader, segment_id: u8, current_q_index: i32, bit_depth: u32) {
        if self.valid && self.segment_id == segment_id && self.q_index == current_q_index {
            return;
        }
        let segment = usize::from(segment_id).min(MAX_SEGMENTS - 1);
        let qindex = hdr.get_qindex(false, segment, current_q_index);
        let depth = ((bit_depth.clamp(8, 12) - 8) >> 1) as usize;
        // dc_q and ac_q, 7.12.2.
        let dc_q = |b: i32| u32::from(DC_QLOOKUP[depth][b.clamp(0, 255) as usize]);
        let ac_q = |b: i32| u32::from(AC_QLOOKUP[depth][b.clamp(0, 255) as usize]);
        self.dc = [dc_q(qindex + hdr.delta_q_y_dc), dc_q(qindex + hdr.delta_q_u_dc), dc_q(qindex + hdr.delta_q_v_dc)];
        self.ac = [ac_q(qindex), ac_q(qindex + hdr.delta_q_u_ac), ac_q(qindex + hdr.delta_q_v_ac)];
        for plane in 0..3 {
            self.qm_level[plane] = if hdr.using_qmatrix { hdr.seg_qm_level[plane][segment].min(15) } else { 15 };
        }
        self.valid = true;
        self.segment_id = segment_id;
        self.q_index = current_q_index;
    }
}

/// find_tx_size, 5.11.36.
fn find_tx_size(w: usize, h: usize) -> Option<u8> {
    (0..TX_SIZES_ALL).find(|&tx| usize::from(TX_WIDTH[tx]) == w && usize::from(TX_HEIGHT[tx]) == h).map(|tx| tx as u8)
}

impl TileParser<'_> {
    /// 5.11.34
    pub(super) fn residual(&mut self, b: &Block, out: &mut RowRec) -> Result<(), Error> {
        if !b.skip {
            self.quant.update(self.hdr, b.segment_id, self.current_q_index, self.bit_depth);
        } else if b.is_inter && self.one_transform(b) {
            for plane in 0..1 + 2 * usize::from(b.has_chroma) {
                let (sx, sy) = if plane == 0 { (0, 0) } else { (self.sub_x, self.sub_y) };
                let (x, y) = ((b.mi_col >> sx) * MI_SIZE, (b.mi_row >> sy) * MI_SIZE);
                self.transform_block(b, plane, x, y, self.get_tx_size(b, plane), out)?;
            }
            return Ok(());
        }
        let width_chunks = (block_width(b.mi_size) >> 6).max(1);
        let height_chunks = (block_height(b.mi_size) >> 6).max(1);
        let mi_size_chunk = if width_chunks > 1 || height_chunks > 1 { BLOCK_64X64 } else { b.mi_size };
        let planes = 1 + 2 * usize::from(b.has_chroma);
        for chunk_y in 0..height_chunks {
            for chunk_x in 0..width_chunks {
                let mi_row_chunk = b.mi_row + (chunk_y << 4);
                let mi_col_chunk = b.mi_col + (chunk_x << 4);
                for plane in 0..planes {
                    let (sx, sy) = if plane == 0 { (0, 0) } else { (self.sub_x, self.sub_y) };
                    let tx_sz = if b.lossless { TX_4X4 } else { self.get_tx_size(b, plane) };
                    let step_x = usize::from(TX_WIDTH[txs(tx_sz)]) >> 2;
                    let step_y = usize::from(TX_HEIGHT[txs(tx_sz)]) >> 2;
                    // get_plane_residual_size, 5.11.38
                    let plane_sz = SUBSAMPLED_SIZE[bsz(mi_size_chunk)][sx][sy];
                    if usize::from(plane_sz) >= BLOCK_SIZES {
                        return Err(Error::Invalid("impossible block size in a chroma plane"));
                    }
                    let num4x4_w = usize::from(NUM_4X4_BLOCKS_WIDE[bsz(plane_sz)]);
                    let num4x4_h = usize::from(NUM_4X4_BLOCKS_HIGH[bsz(plane_sz)]);
                    if b.is_inter && !b.lossless && plane == 0 {
                        let base_x = mi_col_chunk * MI_SIZE;
                        let base_y = mi_row_chunk * MI_SIZE;
                        self.transform_tree(b, base_x, base_y, num4x4_w * 4, num4x4_h * 4, out)?;
                    } else {
                        let base_x = (b.mi_col >> sx) * MI_SIZE;
                        let base_y = (b.mi_row >> sy) * MI_SIZE;
                        for y in (0..num4x4_h).step_by(step_y) {
                            for x in (0..num4x4_w).step_by(step_x) {
                                let x = x + ((chunk_x << 4) >> sx);
                                let y = y + ((chunk_y << 4) >> sy);
                                self.transform_block(b, plane, base_x + 4 * x, base_y + 4 * y, tx_sz, out)?;
                            }
                        }
                    }
                }
            }
        }
        Ok(())
    }

    /// Is the block a single transform block in each plane? That is so in most
    /// inter blocks without coefficients, and no loops are then needed.
    #[inline]
    fn one_transform(&self, b: &Block) -> bool {
        let covers = |plane: usize, sx: usize, sy: usize| {
            let plane_sz = usize::from(SUBSAMPLED_SIZE[bsz(b.mi_size)][sx][sy]);
            let tx = txs(self.get_tx_size(b, plane));
            plane_sz < BLOCK_SIZES
                && usize::from(TX_WIDTH[tx]) == MI_SIZE * usize::from(NUM_4X4_BLOCKS_WIDE[plane_sz])
                && usize::from(TX_HEIGHT[tx]) == MI_SIZE * usize::from(NUM_4X4_BLOCKS_HIGH[plane_sz])
        };
        !b.lossless && covers(0, 0, 0) && (!b.has_chroma || covers(1, self.sub_x, self.sub_y))
    }

    /// 5.11.35, without the prediction and the reconstruction. `start_x` and `start_y`
    /// are in the plane's own pixels.
    fn transform_block(&mut self, b: &Block, plane: usize, start_x: usize, start_y: usize, tx_sz: u8, out: &mut RowRec) -> Result<(), Error> {
        let (sx, sy) = if plane == 0 { (0, 0) } else { (self.sub_x, self.sub_y) };
        let max_x = (self.mi_cols * MI_SIZE) >> sx;
        let max_y = (self.mi_rows * MI_SIZE) >> sy;
        if start_x >= max_x || start_y >= max_y {
            return Ok(());
        }
        let (x4, y4) = (start_x >> 2, start_y >> 2);
        let (eob, tx_type) = if b.skip { (0, DCT_DCT) } else { self.coeffs(b, plane, x4, y4, tx_sz, &mut out.coefs)? };
        out.txs.push(TxRec::new(plane, x4, y4, tx_sz, tx_type, eob));
        // LoopfilterTxSizes, and the rest that the deblocking filter wants to know.
        if self.lf_rules.filters(plane) {
            let step_x = usize::from(TX_WIDTH[txs(tx_sz)]) >> 2;
            let step_y = usize::from(TX_HEIGHT[txs(tx_sz)]) >> 2;
            let whole = (b.skip && b.ref_frame[0] > INTRA_FRAME).then_some(b.mi_size);
            let cell = self.lf_rules.cell(plane, tx_sz, whole, self.lf_levels);
            self.lf_cells[plane].fill(y4, x4, step_y, step_x, cell);
        }
        Ok(())
    }

    /// 5.11.36
    fn transform_tree(&mut self, b: &Block, start_x: usize, start_y: usize, w: usize, h: usize, out: &mut RowRec) -> Result<(), Error> {
        let max_x = self.mi_cols * MI_SIZE;
        let max_y = self.mi_rows * MI_SIZE;
        if start_x >= max_x || start_y >= max_y {
            return Ok(());
        }
        let luma_tx = txs(self.mi.at(start_y >> 2, start_x >> 2).inter_tx_size);
        let luma_w = usize::from(TX_WIDTH[luma_tx]);
        let luma_h = usize::from(TX_HEIGHT[luma_tx]);
        if w <= luma_w && h <= luma_h {
            let Some(tx_sz) = find_tx_size(w, h) else {
                return Err(Error::Invalid("impossible transform size"));
            };
            self.transform_block(b, 0, start_x, start_y, tx_sz, out)
        } else if w > h {
            self.transform_tree(b, start_x, start_y, w / 2, h, out)?;
            self.transform_tree(b, start_x + w / 2, start_y, w / 2, h, out)
        } else if w < h {
            self.transform_tree(b, start_x, start_y, w, h / 2, out)?;
            self.transform_tree(b, start_x, start_y + h / 2, w, h / 2, out)
        } else {
            self.transform_tree(b, start_x, start_y, w / 2, h / 2, out)?;
            self.transform_tree(b, start_x + w / 2, start_y, w / 2, h / 2, out)?;
            self.transform_tree(b, start_x, start_y + h / 2, w / 2, h / 2, out)?;
            self.transform_tree(b, start_x + w / 2, start_y + h / 2, w / 2, h / 2, out)
        }
    }

    /// get_tx_size( plane, TxSize ), 5.11.37.
    fn get_tx_size(&self, b: &Block, plane: usize) -> u8 {
        if plane == 0 {
            return b.tx_size;
        }
        let uv_tx = MAX_TX_SIZE_RECT[bsz(SUBSAMPLED_SIZE[bsz(b.mi_size)][self.sub_x][self.sub_y])];
        let (w, h) = (TX_WIDTH[txs(uv_tx)], TX_HEIGHT[txs(uv_tx)]);
        if w == 64 || h == 64 {
            if w == 16 {
                return TX_16X32;
            }
            if h == 16 {
                return TX_32X16;
            }
            return TX_32X32;
        }
        uv_tx
    }
}
