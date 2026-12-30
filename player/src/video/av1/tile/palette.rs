//! The palette: palette_mode_info (5.11.46), get_palette_cache and
//! palette_tokens (5.11.49) with get_palette_color_context (5.11.50).
use super::super::cdf::Cdfs;
use super::super::consts::*;
use super::super::rec::RowRec;
use super::super::symbol::SymbolDecoder;
use super::super::tables::*;
use super::{Block, SB4_MAX, TileParser, block_height, block_width, bsz};

/// Palette_Color_Context, 10.additional.tables (the conversion tables). The
/// negative positions are never reached and are zero here.
const PALETTE_COLOR_CONTEXT: [u8; PALETTE_MAX_COLOR_CONTEXT_HASH + 1] = [0, 0, 0, 0, 0, 4, 3, 2, 1];

/// CeilLog2, 4.7.
pub(super) fn ceil_log2(x: u32) -> u32 {
    if x < 2 { 0 } else { 32 - (x - 1).leading_zeros() }
}

/// palette_color_idx_y or palette_color_idx_uv (8.3.2).
#[inline]
fn color_idx(sym: &mut SymbolDecoder<'_>, cdfs: &mut Cdfs, uv: bool, n: usize, ctx: usize) -> usize {
    match (uv, n) {
        (false, 2) => sym.symbol(&mut cdfs.palette_size_2_y_color[ctx]),
        (false, 3) => sym.symbol(&mut cdfs.palette_size_3_y_color[ctx]),
        (false, 4) => sym.symbol(&mut cdfs.palette_size_4_y_color[ctx]),
        (false, 5) => sym.symbol(&mut cdfs.palette_size_5_y_color[ctx]),
        (false, 6) => sym.symbol(&mut cdfs.palette_size_6_y_color[ctx]),
        (false, 7) => sym.symbol(&mut cdfs.palette_size_7_y_color[ctx]),
        (false, _) => sym.symbol(&mut cdfs.palette_size_8_y_color[ctx]),
        (true, 2) => sym.symbol(&mut cdfs.palette_size_2_uv_color[ctx]),
        (true, 3) => sym.symbol(&mut cdfs.palette_size_3_uv_color[ctx]),
        (true, 4) => sym.symbol(&mut cdfs.palette_size_4_uv_color[ctx]),
        (true, 5) => sym.symbol(&mut cdfs.palette_size_5_uv_color[ctx]),
        (true, 6) => sym.symbol(&mut cdfs.palette_size_6_uv_color[ctx]),
        (true, 7) => sym.symbol(&mut cdfs.palette_size_7_uv_color[ctx]),
        (true, _) => sym.symbol(&mut cdfs.palette_size_8_uv_color[ctx]),
    }
}

impl TileParser<'_> {
    /// 5.11.46
    pub(super) fn palette_mode_info(&mut self, b: &mut Block) {
        let size = bsz(b.mi_size);
        let bsize_ctx = (usize::from(MI_WIDTH_LOG2[size]) + usize::from(MI_HEIGHT_LOG2[size]))
            .saturating_sub(2)
            .min(PALETTE_BLOCK_SIZE_CONTEXTS - 1);
        if b.y_mode == DC_PRED {
            let mut ctx = 0;
            if b.avail_u && self.mi.at(b.mi_row - 1, b.mi_col).palette_size(0) > 0 {
                ctx += 1;
            }
            if b.avail_l && self.mi.at(b.mi_row, b.mi_col - 1).palette_size(0) > 0 {
                ctx += 1;
            }
            if self.sym.symbol(&mut self.cdfs.palette_y_mode[bsize_ctx][ctx]) != 0 {
                let n = (self.sym.symbol(&mut self.cdfs.palette_y_size[bsize_ctx]) + 2).min(PALETTE_COLORS);
                b.palette_size[0] = n as u8;
                self.palette_colors(b, 0, n);
            }
        }
        if b.has_chroma && b.uv_mode == DC_PRED {
            let ctx = usize::from(b.palette_size[0] > 0);
            if self.sym.symbol(&mut self.cdfs.palette_uv_mode[ctx]) != 0 {
                let n = (self.sym.symbol(&mut self.cdfs.palette_uv_size[bsize_ctx]) + 2).min(PALETTE_COLORS);
                b.palette_size[1] = n as u8;
                self.palette_colors(b, 1, n);
                // palette_colors_v
                let bit_depth = self.bit_depth;
                let max_val = 1i32 << bit_depth;
                let v = &mut b.palette_colors[2];
                if self.sym.literal(1) != 0 {
                    let palette_bits = bit_depth - 4 + self.sym.literal(2);
                    v[0] = self.sym.literal(bit_depth) as u16;
                    for idx in 1..n {
                        let mut delta = self.sym.literal(palette_bits) as i32;
                        if delta != 0 && self.sym.literal(1) != 0 {
                            delta = -delta;
                        }
                        let mut val = i32::from(v[idx - 1]) + delta;
                        if val < 0 {
                            val += max_val;
                        }
                        if val >= max_val {
                            val -= max_val;
                        }
                        v[idx] = val.clamp(0, max_val - 1) as u16;
                    }
                } else {
                    for color in v[..n].iter_mut() {
                        *color = self.sym.literal(bit_depth) as u16;
                    }
                }
            }
        }
    }

    /// palette_colors_y (plane 0) or palette_colors_u (plane 1), 5.11.46.
    fn palette_colors(&mut self, b: &mut Block, plane: usize, n: usize) {
        let bit_depth = self.bit_depth;
        let max = (1i32 << bit_depth) - 1;
        let mut cache = [0u16; 2 * PALETTE_COLORS];
        let cache_n = self.get_palette_cache(b, plane, &mut cache);
        let colors = &mut b.palette_colors[plane];
        let mut idx = 0;
        for &cached in &cache[..cache_n] {
            if idx >= n {
                break;
            }
            if self.sym.literal(1) != 0 {
                colors[idx] = cached;
                idx += 1;
            }
        }
        if idx < n {
            colors[idx] = self.sym.literal(bit_depth) as u16;
            idx += 1;
        }
        if idx < n {
            let mut palette_bits = bit_depth - 3 + self.sym.literal(2);
            while idx < n {
                let mut delta = self.sym.literal(palette_bits) as i32;
                // Only luma adds one, and subtracts one from what is left.
                let one = i32::from(plane == 0);
                delta += one;
                let color = (i32::from(colors[idx - 1]) + delta).clamp(0, max);
                colors[idx] = color as u16;
                let range = max + 1 - color - one;
                palette_bits = palette_bits.min(ceil_log2(range.max(0) as u32));
                idx += 1;
            }
        }
        colors[..n].sort_unstable();
    }

    /// get_palette_cache, 5.11.46: the colors above and to the left in
    /// ascending order without duplicates.
    fn get_palette_cache(&self, b: &Block, plane: usize, cache: &mut [u16; 2 * PALETTE_COLORS]) -> usize {
        let above_n = if (b.mi_row * MI_SIZE) % 64 != 0 {
            usize::from(self.mi.at(b.mi_row - 1, b.mi_col).palette_size(plane)).min(PALETTE_COLORS)
        } else {
            0
        };
        let left_n = if b.avail_l {
            usize::from(self.mi.at(b.mi_row, b.mi_col - 1).palette_size(plane)).min(PALETTE_COLORS)
        } else {
            0
        };
        let above = self.above_pal[plane].get(b.mi_col - self.mi_col_start).copied().unwrap_or([0; PALETTE_COLORS]);
        let left = self.left_pal[plane][b.mi_row & (SB4_MAX - 1)];
        let (mut above_idx, mut left_idx, mut n) = (0, 0, 0);
        let mut push = |value: u16, n: &mut usize| {
            if *n == 0 || value != cache[*n - 1] {
                cache[*n] = value;
                *n += 1;
            }
        };
        while above_idx < above_n && left_idx < left_n {
            let above_c = above[above_idx];
            let left_c = left[left_idx];
            if left_c < above_c {
                push(left_c, &mut n);
                left_idx += 1;
            } else {
                push(above_c, &mut n);
                above_idx += 1;
                if left_c == above_c {
                    left_idx += 1;
                }
            }
        }
        while above_idx < above_n {
            push(above[above_idx], &mut n);
            above_idx += 1;
        }
        while left_idx < left_n {
            push(left[left_idx], &mut n);
            left_idx += 1;
        }
        n
    }

    /// 5.11.49. The maps are put in `out.color_maps`: first ColorMapY, then
    /// ColorMapUV, row by row with the full width and height of the block.
    pub(super) fn palette_tokens(&mut self, b: &Block, out: &mut RowRec) {
        if b.palette_size == [0, 0] {
            return;
        }
        let mut block_h = block_height(b.mi_size);
        let mut block_w = block_width(b.mi_size);
        let mut onscreen_h = block_h.min((self.mi_rows - b.mi_row) * MI_SIZE);
        let mut onscreen_w = block_w.min((self.mi_cols - b.mi_col) * MI_SIZE);
        if b.palette_size[0] != 0 {
            self.color_map(false, usize::from(b.palette_size[0]), [block_w, block_h, onscreen_w, onscreen_h], &mut out.color_maps);
        }
        if b.palette_size[1] != 0 {
            block_h >>= self.sub_y;
            block_w >>= self.sub_x;
            onscreen_h >>= self.sub_y;
            onscreen_w >>= self.sub_x;
            if block_w < 4 {
                block_w += 2;
                onscreen_w += 2;
            }
            if block_h < 4 {
                block_h += 2;
                onscreen_h += 2;
            }
            self.color_map(true, usize::from(b.palette_size[1]), [block_w, block_h, onscreen_w, onscreen_h], &mut out.color_maps);
        }
    }

    /// A color map from palette_tokens. `dims` is the width and height of the block and
    /// the part of them that lies in the picture.
    fn color_map(&mut self, uv: bool, n: usize, dims: [usize; 4], maps: &mut Vec<u8>) {
        let [block_w, block_h, onscreen_w, onscreen_h] = dims;
        let n = n.clamp(2, PALETTE_COLORS);
        let onscreen_w = onscreen_w.clamp(1, block_w);
        let onscreen_h = onscreen_h.clamp(1, block_h);
        let start = maps.len();
        maps.resize(start + block_w * block_h, 0);
        let map = &mut maps[start..];
        map[0] = self.sym.ns(n as u32) as u8;
        for i in 1..onscreen_h + onscreen_w - 1 {
            for j in (i.saturating_sub(onscreen_h - 1)..=i.min(onscreen_w - 1)).rev() {
                let (r, c) = (i - j, j);
                // get_palette_color_context, 5.11.50
                let mut scores = [0u8; PALETTE_COLORS];
                let mut order = [0u8, 1, 2, 3, 4, 5, 6, 7];
                if c > 0 {
                    scores[usize::from(map[r * block_w + c - 1]) & 7] += 2;
                }
                if r > 0 && c > 0 {
                    scores[usize::from(map[(r - 1) * block_w + c - 1]) & 7] += 1;
                }
                if r > 0 {
                    scores[usize::from(map[(r - 1) * block_w + c]) & 7] += 2;
                }
                let mut hash = 0;
                for i in 0..PALETTE_NUM_NEIGHBORS {
                    let mut max_score = scores[i];
                    let mut max_idx = i;
                    for j in i + 1..n {
                        if scores[j] > max_score {
                            max_score = scores[j];
                            max_idx = j;
                        }
                    }
                    if max_idx != i {
                        let max_color_order = order[max_idx];
                        for k in (i + 1..=max_idx).rev() {
                            scores[k] = scores[k - 1];
                            order[k] = order[k - 1];
                        }
                        scores[i] = max_score;
                        order[i] = max_color_order;
                    }
                    hash += usize::from(scores[i]) * usize::from(PALETTE_COLOR_HASH_MULTIPLIERS[i]);
                }
                let ctx = usize::from(PALETTE_COLOR_CONTEXT[hash.min(PALETTE_MAX_COLOR_CONTEXT_HASH)]);
                let idx = color_idx(&mut self.sym, &mut self.cdfs, uv, n, ctx);
                map[r * block_w + c] = order[idx.min(PALETTE_COLORS - 1)];
            }
        }
        // What lies outside the picture gets the colors of the edge.
        for i in 0..onscreen_h {
            let row = &mut map[i * block_w..(i + 1) * block_w];
            let edge = row[onscreen_w - 1];
            row[onscreen_w..].fill(edge);
        }
        for i in onscreen_h..block_h {
            map.copy_within((onscreen_h - 1) * block_w..onscreen_h * block_w, i * block_w);
        }
    }
}
