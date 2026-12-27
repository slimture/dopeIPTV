//! Återskapar blocken i en rad av superblock ur det tolkningen lämnade:
//! förutsägelsen (compute_prediction, 5.11.33) och sedan transformblocken ett
//! i taget (transform_block, 5.11.35), i samma ordning som strömmen har dem.
use super::consts::*;
use super::frame::Layout;
use super::inter::{InterBlock, InterFrame, InterScratch, inter_rows_needed, predict_inter};
use super::intra::{CflParams, IntraParams, filter_type, predict_chroma_from_luma, predict_intra};
use super::itx::inverse_transform_add;
use super::plane::{Pixel, PlaneMut, PlaneRef};
use super::rec::*;
use super::tables::*;
use super::tile::{color_map_size, scatter};
use super::types::MiView;

/// En rutas (tile) kanter i rutor om 4x4.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(super) struct TileArea {
    pub mi_row_start: usize,
    pub mi_row_end: usize,
    pub mi_col_start: usize,
    pub mi_col_end: usize,
}

/// Det som gäller hela bilden.
pub(super) struct ReconFrame<'a, P: Pixel> {
    pub layout: Layout,
    pub enable_intra_edge_filter: bool,
    pub mi: MiView<'a>,
    pub inter: InterFrame<'a, P>,
}

/// BlockDecoded har en rad och en kolumn före superblocket och en efter.
const FLAGS: usize = 34;

/// BlockDecoded för ett plan, med plats `i + 1` för `i`: en rad är ett tal,
/// och kolumnen en bit i det. Så fylls en ruta med en räkning per rad.
struct Flags([u64; FLAGS]);

impl Flags {
    /// Platser utanför räknas som den sista.
    #[inline(always)]
    fn get(&self, row: usize, col: usize) -> bool {
        self.0[row.min(FLAGS - 1)] >> col.min(FLAGS - 1) & 1 != 0
    }

    #[inline(always)]
    fn set(&mut self, row: usize, col: usize, h: usize, w: usize) {
        let end = (row + h).min(FLAGS);
        let bits = bits(w) << (col & 63);
        for line in &mut self.0[row.min(end)..end] {
            *line |= bits;
        }
    }
}

/// De `count` nedersta bitarna, högst 63.
#[inline(always)]
fn bits(count: usize) -> u64 {
    (1 << count.min(63)) - 1
}

/// Arbetsminne för återskapandet, ett per tråd.
pub(super) struct ReconScratch {
    scratch: InterScratch,
    /// Ett transformblocks koefficienter, alltid nollade mellan anropen.
    coefs: Box<[i32; 1024]>,
    /// BlockDecoded för superblocket som avkodas, med plats `i + 1` för `i`.
    decoded: [Flags; 3],
    /// Superblocket som flaggorna gäller.
    sb: Option<(usize, usize)>,
}

impl ReconScratch {
    pub fn new() -> Self {
        Self {
            scratch: InterScratch::new(),
            coefs: Box::new([0; 1024]),
            decoded: [const { Flags([0; FLAGS]) }; 3],
            sb: None,
        }
    }

    /// clear_block_decoded_flags, 5.11.3: raden ovanför finns så långt rutan
    /// räcker, kolumnen till vänster likaså, och inget annat än.
    fn clear_block_decoded_flags(&mut self, layout: &Layout, area: &TileArea, r: usize, c: usize) {
        for plane in 0..layout.planes() {
            let (sx, sy) = layout.sub_of(plane);
            let sb_width4 = area.mi_col_end.saturating_sub(c) >> sx;
            let sb_height4 = area.mi_row_end.saturating_sub(r) >> sy;
            let (rows, cols) = (layout.sb4 >> sy, layout.sb4 >> sx);
            let flags = &mut self.decoded[plane];
            flags.0[0] = bits((sb_width4 + 1).min(cols + 2));
            for (y, row) in flags.0[1..rows + 2].iter_mut().enumerate() {
                *row = u64::from(y < sb_height4 && y < rows);
            }
        }
    }
}

/// Läser framåt i ett led, eller säger att det tog slut.
fn take<'a, T>(list: &'a [T], at: &mut usize, count: usize) -> Result<&'a [T], &'static str> {
    let part = list.get(*at..at.saturating_add(count)).ok_or("ledet från tolkningen tog slut")?;
    *at += count;
    Ok(part)
}

/// Blockets palett: färgerna per plan och kartorna för luma och krominans.
#[derive(Default)]
struct Palette<'a> {
    colors: [&'a [u16]; 3],
    maps: [&'a [u8]; 2],
    widths: [usize; 2],
}

/// Blocket så som förutsägelsen mellan bilder vill ha det. Provpunkterna för
/// lokal warp tas ur sitt led.
fn inter_block(b: &BlockRec, area: &TileArea, warp: &[[i32; 4]], warp_at: &mut usize) -> Result<InterBlock, &'static str> {
    let (mi_row, mi_col) = (usize::from(b.mi_row), usize::from(b.mi_col));
    let mut ib = InterBlock {
        mi_row,
        mi_col,
        mi_size: b.mi_size,
        y_mode: b.y_mode,
        use_intrabc: b.has(B_INTRABC),
        is_inter_intra: b.has(B_INTER_INTRA),
        interintra_mode: b.interintra_mode,
        wedge_interintra: b.has(B_WEDGE_INTER_INTRA),
        wedge_index: b.wedge_index,
        wedge_sign: b.wedge_sign,
        mask_type: b.mask_type,
        compound_type: b.compound_type,
        motion_mode: b.motion_mode,
        num_samples: usize::from(b.num_samples).min(LEAST_SQUARES_SAMPLES_MAX),
        cand_list: [[0; 4]; LEAST_SQUARES_SAMPLES_MAX],
        avail_u: mi_row > area.mi_row_start,
        avail_l: mi_col > area.mi_col_start,
    };
    if b.motion_mode == LOCALWARP {
        let samples = take(warp, warp_at, ib.num_samples)?;
        ib.cand_list[..samples.len()].copy_from_slice(samples);
    }
    Ok(ib)
}

/// En bit av ett block som förutsägs för sig (compute_prediction, 5.11.33).
struct Piece {
    x: usize,
    y: usize,
    w: usize,
    h: usize,
    cand_row: usize,
    cand_col: usize,
}

/// Bitarna som ett block mellan bilder förutsägs i, i ett plan. Oftast en
/// enda; ett litet block i ett förminskat färgplan delas när alla block som
/// ligger över samma färgruta hämtar från andra bilder.
fn inter_pieces(layout: &Layout, mi: MiView<'_>, b: &BlockRec, plane: usize, mut each: impl FnMut(Piece)) -> Result<(), &'static str> {
    let (mi_row, mi_col) = (usize::from(b.mi_row), usize::from(b.mi_col));
    let bsize = usize::from(b.mi_size);
    let (sx, sy) = layout.sub_of(plane);
    let plane_sz = usize::from(SUBSAMPLED_SIZE[bsize][sx][sy]);
    if plane_sz >= BLOCK_SIZES {
        return Err("blockstorlek som inte finns i färgplanen");
    }
    let num4x4_w = usize::from(NUM_4X4_BLOCKS_WIDE[plane_sz]);
    let num4x4_h = usize::from(NUM_4X4_BLOCKS_HIGH[plane_sz]);
    let base_x = (mi_col >> sx) * MI_SIZE;
    let base_y = (mi_row >> sy) * MI_SIZE;
    let mut pred_w = (usize::from(NUM_4X4_BLOCKS_WIDE[bsize]) * MI_SIZE) >> sx;
    let mut pred_h = (usize::from(NUM_4X4_BLOCKS_HIGH[bsize]) * MI_SIZE) >> sy;
    let mut cand_row = (mi_row >> sy) << sy;
    let mut cand_col = (mi_col >> sx) << sx;
    // Är förutsägelsen lika stor som färgrutan täcker den bara blocket självt.
    // Annars ligger färgrutan över upp till fyra block, och alla ses över.
    // Rutor utanför bilden hör till samma block som de innanför, så det
    // räcker att se på dem som finns.
    if pred_w == num4x4_w * MI_SIZE && pred_h == num4x4_h * MI_SIZE {
        each(Piece { x: base_x, y: base_y, w: pred_w, h: pred_h, cand_row, cand_col });
        return Ok(());
    }
    let mut some_use_intra = false;
    for r in cand_row..(cand_row + (num4x4_h << sy)).min(layout.mi_rows) {
        for c in cand_col..(cand_col + (num4x4_w << sx)).min(layout.mi_cols) {
            some_use_intra |= mi.at(r, c).ref_frame[0] == INTRA_FRAME;
        }
    }
    if some_use_intra {
        pred_w = num4x4_w * MI_SIZE;
        pred_h = num4x4_h * MI_SIZE;
        cand_row = mi_row;
        cand_col = mi_col;
    }
    if pred_w == 0 || pred_h == 0 {
        return Err("block utan storlek");
    }
    for (r, y) in (0..num4x4_h * MI_SIZE).step_by(pred_h).enumerate() {
        for (c, x) in (0..num4x4_w * MI_SIZE).step_by(pred_w).enumerate() {
            each(Piece { x: base_x + x, y: base_y + y, w: pred_w, h: pred_h, cand_row: cand_row + r, cand_col: cand_col + c });
        }
    }
    Ok(())
}

/// Hur många lumarader uppifrån som måste vara färdiga i var och en av
/// referenserna innan raden i `rec` kan återskapas. Noll där inget läses.
pub(super) fn rows_needed<P: Pixel>(f: &ReconFrame<'_, P>, area: &TileArea, st: &mut ReconScratch, rec: &RowRec) -> [usize; REFS_PER_FRAME] {
    let layout = &f.layout;
    let mut need = [0; REFS_PER_FRAME];
    let mut warp_at = 0;
    for b in &rec.blocks {
        if !b.has(B_INTER) || usize::from(b.mi_size) >= BLOCK_SIZES {
            continue;
        }
        if usize::from(b.mi_row) >= layout.mi_rows || usize::from(b.mi_col) >= layout.mi_cols {
            continue;
        }
        let Ok(ib) = inter_block(b, area, &rec.warp, &mut warp_at) else { break };
        if ib.use_intrabc {
            continue;
        }
        let planes = if b.has(B_HAS_CHROMA) && !layout.mono { 3 } else { 1 };
        for plane in 0..planes {
            let sy = layout.sub_of(plane).1;
            let scratch = &mut st.scratch;
            let _ = inter_pieces(layout, f.mi, b, plane, |p| {
                let rows = inter_rows_needed(&f.inter, &ib, scratch, plane, p.x, p.y, p.w, p.h, p.cand_row, p.cand_col);
                for (need, row) in need.iter_mut().zip(rows) {
                    if let Some(row) = row {
                        *need = (*need).max((row + 1) << sy);
                    }
                }
            });
        }
    }
    need
}

/// Fyller en rad av superblock i en ruta när datat inte gick att använda:
/// samma punkter ur `from` om den finns och är lika stor, annars grått.
pub(super) fn conceal<P: Pixel>(
    layout: &Layout,
    area: &TileArea,
    sb_row: usize,
    cur: &mut [PlaneMut<'_, P>; 3],
    from: Option<&[PlaneRef<'_, P>; 3]>,
) {
    let row0 = area.mi_row_start + sb_row * layout.sb4;
    let row1 = (row0 + layout.sb4).min(area.mi_row_end);
    let grey = P::from_i32(1 << (layout.bit_depth - 1));
    for plane in 0..layout.planes() {
        let (sx, sy) = layout.sub_of(plane);
        let dst = &mut cur[plane];
        let (x0, x1) = ((area.mi_col_start * MI_SIZE) >> sx, ((area.mi_col_end * MI_SIZE) >> sx).min(dst.width()));
        let (y0, y1) = ((row0 * MI_SIZE) >> sy, ((row1 * MI_SIZE) >> sy).min(dst.height()));
        if x0 >= x1 {
            continue;
        }
        for y in y0..y1 {
            let out = dst.row_mut(x0, y, x1 - x0);
            match from {
                Some(from) if from[plane].width() >= x1 && from[plane].height() > y => out.copy_from_slice(&from[plane].row(y)[x0..x1]),
                _ => out.fill(grey),
            }
        }
    }
}

/// Sparar den nedersta raden i en rad av superblock i en ruta, som den är före
/// filtren: nästa rad förutsägs ur den. Så kan filtren gå på genast, medan
/// raden de ska filtrera ligger kvar nära. Efter rutans sista rad behövs inget.
pub(super) fn keep_last_row<P: Pixel>(layout: &Layout, area: &TileArea, sb_row: usize, cur: &[PlaneMut<'_, P>; 3], over: &mut [Vec<P>; 3]) {
    let end = area.mi_row_start + (sb_row + 1) * layout.sb4;
    for (plane, over) in over.iter_mut().enumerate().take(layout.planes()) {
        over.clear();
        if end < area.mi_row_end {
            let (sx, sy) = layout.sub_of(plane);
            let cur = &cur[plane];
            let (x0, y) = ((area.mi_col_start * MI_SIZE) >> sx, ((end * MI_SIZE) >> sy) - 1);
            // Blocken får sticka ut till höger om bilden, så långt planet räcker.
            let x1 = if area.mi_col_end >= layout.mi_cols { cur.width() } else { (area.mi_col_end * MI_SIZE) >> sx };
            over.extend_from_slice(cur.row(x0, y, x1 - x0));
        }
    }
}

/// Återskapar en rad av superblock i en ruta. `cur` är bilden som avkodas;
/// raden skriver bara i sin egen del och läser bara det som redan är
/// återskapat i samma ruta. `over` är raden närmast ovanför, om den är sparad
/// (se `keep_last_row`).
pub(super) fn recon_row<P: Pixel>(
    f: &ReconFrame<'_, P>,
    area: &TileArea,
    st: &mut ReconScratch,
    cur: &mut [PlaneMut<'_, P>; 3],
    over: &[Vec<P>; 3],
    rec: &RowRec,
) -> Result<(), &'static str> {
    let layout = &f.layout;
    let sb_mask = layout.sb4 - 1;
    let (mut tx_at, mut coef_at, mut color_at, mut map_at, mut warp_at) = (0, 0, 0, 0, 0);
    st.sb = None;
    // Den sparade raden, för det som ligger överst i raden av superblock.
    let top = |plane: usize, y: usize| {
        let (sx, sy) = layout.sub_of(plane);
        let first = y & (((layout.sb4 * MI_SIZE) >> sy) - 1) == 0;
        (first && !over[plane].is_empty()).then(|| (&over[plane][..], (area.mi_col_start * MI_SIZE) >> sx))
    };
    for b in &rec.blocks {
        let (mi_row, mi_col) = (usize::from(b.mi_row), usize::from(b.mi_col));
        let bsize = usize::from(b.mi_size);
        if bsize >= BLOCK_SIZES || mi_row >= layout.mi_rows || mi_col >= layout.mi_cols {
            return Err("block utanför bilden");
        }
        let sb = (mi_row & !sb_mask, mi_col & !sb_mask);
        if st.sb != Some(sb) {
            st.clear_block_decoded_flags(layout, area, sb.0, sb.1);
            st.sb = Some(sb);
        }
        let bw4 = usize::from(NUM_4X4_BLOCKS_WIDE[bsize]);
        let bh4 = usize::from(NUM_4X4_BLOCKS_HIGH[bsize]);
        let has_chroma = b.has(B_HAS_CHROMA) && !layout.mono;
        let planes = if has_chroma { 3 } else { 1 };
        let is_inter = b.has(B_INTER);
        // AvailU och AvailL, och samma för färgplanen (decode_block).
        let avail_u = mi_row > area.mi_row_start;
        let avail_l = mi_col > area.mi_col_start;
        let avail_u_chroma =
            has_chroma && if layout.sub.1 != 0 && bh4 == 1 { mi_row >= area.mi_row_start + 2 } else { avail_u };
        let avail_l_chroma =
            has_chroma && if layout.sub.0 != 0 && bw4 == 1 { mi_col >= area.mi_col_start + 2 } else { avail_l };
        let avail = |plane: usize| if plane == 0 { (avail_u, avail_l) } else { (avail_u_chroma, avail_l_chroma) };

        // Paletten och provpunkterna för lokal warp ligger i egna led.
        let mut palette = Palette::default();
        for kind in 0..2 {
            let count = usize::from(b.palette_size[kind]);
            if count == 0 {
                continue;
            }
            if count > PALETTE_COLORS || is_inter {
                return Err("omöjlig palett");
            }
            palette.colors[kind] = take(&rec.palette_colors, &mut color_at, count)?;
            if kind == 1 {
                palette.colors[2] = take(&rec.palette_colors, &mut color_at, count)?;
            }
        }
        for kind in 0..2 {
            if b.palette_size[kind] != 0 {
                let (w, h) = color_map_size(b.mi_size, kind, layout.sub.0, layout.sub.1);
                palette.maps[kind] = take(&rec.color_maps, &mut map_at, w * h)?;
                palette.widths[kind] = w;
            }
        }

        if is_inter {
            let ib = inter_block(b, area, &rec.warp, &mut warp_at)?;
            for plane in 0..planes {
                let (sx, sy) = layout.sub_of(plane);
                if ib.is_inter_intra {
                    let plane_sz = usize::from(SUBSAMPLED_SIZE[bsize][sx][sy]);
                    if plane_sz >= BLOCK_SIZES {
                        return Err("blockstorlek som inte finns i färgplanen");
                    }
                    let num4x4_w = usize::from(NUM_4X4_BLOCKS_WIDE[plane_sz]);
                    let num4x4_h = usize::from(NUM_4X4_BLOCKS_HIGH[plane_sz]);
                    let mode = match b.interintra_mode {
                        II_DC_PRED => DC_PRED,
                        II_V_PRED => V_PRED,
                        II_H_PRED => H_PRED,
                        _ => SMOOTH_PRED,
                    };
                    let row = ((mi_row & sb_mask) >> sy) + 1;
                    let col = ((mi_col & sb_mask) >> sx) + 1;
                    let flags = &st.decoded[plane];
                    let above_rt = flags.get(row - 1, col + num4x4_w);
                    let below_lft = flags.get(row + num4x4_h, col - 1);
                    let (up, left) = avail(plane);
                    let params = IntraParams {
                        plane: plane as u8,
                        subsampling_x: layout.sub.0,
                        subsampling_y: layout.sub.1,
                        bit_depth: layout.bit_depth,
                        mi_cols: layout.mi_cols,
                        mi_rows: layout.mi_rows,
                        enable_intra_edge_filter: f.enable_intra_edge_filter,
                        angle_delta: 0,
                        use_filter_intra: false,
                        filter_intra_mode: 0,
                        filter_type: false,
                    };
                    let log2_w = MI_SIZE_LOG2 + usize::from(MI_WIDTH_LOG2[plane_sz]);
                    let log2_h = MI_SIZE_LOG2 + usize::from(MI_HEIGHT_LOG2[plane_sz]);
                    let (base_x, base_y) = ((mi_col >> sx) * MI_SIZE, (mi_row >> sy) * MI_SIZE);
                    predict_intra(&mut cur[plane], base_x, base_y, left, up, above_rt, below_lft, mode, log2_w, log2_h, top(plane, base_y), &params);
                }
                let scratch = &mut st.scratch;
                inter_pieces(layout, f.mi, b, plane, |p| {
                    predict_inter(&f.inter, &ib, scratch, cur, plane, p.x, p.y, p.w, p.h, p.cand_row, p.cand_col);
                })?;
            }
        }

        // Kantfiltrets styrka beror på grannarna (7.11.2.8), en gång per block.
        let edge = !is_inter && f.enable_intra_edge_filter;
        let smooth = [
            edge && filter_type(f.mi, mi_row, mi_col, 0, layout.sub.0, layout.sub.1, avail_u, avail_l),
            edge && has_chroma && filter_type(f.mi, mi_row, mi_col, 1, layout.sub.0, layout.sub.1, avail_u_chroma, avail_l_chroma),
        ];
        let (mut max_luma_w, mut max_luma_h) = (0, 0);
        for t in take(&rec.txs, &mut tx_at, usize::from(b.tx_count))? {
            let plane = t.plane();
            let tx_size = usize::from(t.tx_size);
            if plane >= planes || tx_size >= TX_SIZES_ALL {
                return Err("omöjligt transformblock");
            }
            let (sx, sy) = layout.sub_of(plane);
            let (start_x, start_y) = (usize::from(t.x4) * MI_SIZE, usize::from(t.y4) * MI_SIZE);
            let (w, h) = (usize::from(TX_WIDTH[tx_size]), usize::from(TX_HEIGHT[tx_size]));
            let (step_x, step_y) = (w >> 2, h >> 2);
            let (base_x, base_y) = ((mi_col >> sx) * MI_SIZE, (mi_row >> sy) * MI_SIZE);
            let dst = &mut cur[plane];
            if start_x < base_x || start_y < base_y || start_x + w > dst.width() || start_y + h > dst.height() {
                return Err("transformblock utanför blocket");
            }
            // Platsen i superblocket, i planets rutor om 4x4, plus marginalen.
            let row = (usize::from(t.y4) & ((layout.sb4 >> sy) - 1)) + 1;
            let col = (usize::from(t.x4) & ((layout.sb4 >> sx) - 1)) + 1;
            if !is_inter {
                let kind = usize::from(plane > 0);
                if b.palette_size[kind] != 0 {
                    // 7.11.4.
                    let (colors, map, map_w) = (palette.colors[plane], palette.maps[kind], palette.widths[kind]);
                    for i in 0..h {
                        let from = (start_y - base_y + i) * map_w + (start_x - base_x);
                        let indexes = map.get(from..from + w).ok_or("färgkartan är för liten")?;
                        for (out, &index) in dst.row_mut(start_x, start_y + i, w).iter_mut().zip(indexes) {
                            *out = P::from_i32(i32::from(*colors.get(usize::from(index)).ok_or("färg utanför paletten")?));
                        }
                    }
                } else {
                    let is_cfl = plane > 0 && b.uv_mode == UV_CFL_PRED;
                    let mode = match plane {
                        0 => b.y_mode,
                        _ if is_cfl => DC_PRED,
                        _ => b.uv_mode,
                    };
                    let (up, left) = avail(plane);
                    let flags = &st.decoded[plane];
                    let above_rt = flags.get(row - 1, col + step_x);
                    let below_lft = flags.get(row + step_y, col - 1);
                    let params = IntraParams {
                        plane: plane as u8,
                        subsampling_x: layout.sub.0,
                        subsampling_y: layout.sub.1,
                        bit_depth: layout.bit_depth,
                        mi_cols: layout.mi_cols,
                        mi_rows: layout.mi_rows,
                        enable_intra_edge_filter: f.enable_intra_edge_filter,
                        angle_delta: b.angle_delta[kind],
                        use_filter_intra: plane == 0 && b.has(B_FILTER_INTRA),
                        filter_intra_mode: b.filter_intra_mode,
                        filter_type: smooth[kind],
                    };
                    let (log2_w, log2_h) = (usize::from(TX_WIDTH_LOG2[tx_size]), usize::from(TX_HEIGHT_LOG2[tx_size]));
                    predict_intra(
                        dst,
                        start_x,
                        start_y,
                        left || start_x > base_x,
                        up || start_y > base_y,
                        above_rt,
                        below_lft,
                        mode,
                        log2_w,
                        log2_h,
                        top(plane, start_y),
                        &params,
                    );
                    if is_cfl {
                        let params = CflParams {
                            alpha: b.cfl_alpha[plane - 1],
                            max_luma_w,
                            max_luma_h,
                            subsampling_x: layout.sub.0,
                            subsampling_y: layout.sub.1,
                            bit_depth: layout.bit_depth,
                        };
                        let (luma, rest) = cur.split_at_mut(1);
                        predict_chroma_from_luma(luma[0].as_ref(), &mut rest[plane - 1], start_x, start_y, log2_w, log2_h, &params);
                    }
                }
                if plane == 0 {
                    max_luma_w = start_x + step_x * 4;
                    max_luma_h = start_y + step_y * 4;
                }
            }
            let eob = usize::from(t.eob);
            if eob > 0 {
                // 7.12.3 från steg 2: koefficienterna är redan avkvantiserade.
                let area = w.min(32) * h.min(32);
                if eob > area {
                    return Err("fler koefficienter än transformblocket rymmer");
                }
                let coefs = &mut st.coefs[..area];
                let left = rec.coefs.get(coef_at..).unwrap_or_default();
                let Some((count, furthest)) = scatter(left, coefs) else {
                    coefs.fill(0);
                    return Err("ledet från tolkningen tog slut");
                };
                coef_at += count;
                // Bara DC, eller annars så många rader som har något. Efter det
                // är allt noll, och det är vad transformen använder eob till.
                let eob = if furthest == 0 { 1 } else { eob.min((furthest >> w.min(32).ilog2()) + 1).max(2) };
                inverse_transform_add(
                    &mut cur[plane],
                    start_x,
                    start_y,
                    t.tx_size,
                    t.tx_type(),
                    b.has(B_LOSSLESS),
                    layout.bit_depth,
                    coefs,
                    eob,
                );
            }
            st.decoded[plane].set(row, col, step_y, step_x);
        }
    }
    Ok(())
}
