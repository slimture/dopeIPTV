//! Tolkningen av en ruta (tile): allt som läses med symbolavkodaren, från
//! decode_tile (5.11.2) och nedåt. Inga bildpunkter rörs här. Det som
//! återskapandet behöver läggs i `RowRec`, en rad av superblock i taget, och
//! det som gäller varje ruta om 4x4 bildpunkter skrivs i bildens rutnät.
//!
//! Strömmen kan vara vad som helst. Värden som standarden bara begränsar med
//! krav på strömmen hålls inom sina gränser här, eller ger `Err`.
mod coef;
mod filt;
mod modes;
mod palette;
mod resid;
#[cfg(test)]
mod tests;

use super::cdf::Cdfs;
use super::consts::*;
use super::header::FrameHeader;
use super::lf::{Cell, LevelParams, Rules};
use super::lr::LrUnit;
use super::mvpred::{MfMv, MvBlock, MvFrame, MvStack, OrderInfo};
use super::obu::Error;
use super::rec::*;
use super::symbol::{Cdf, SymbolDecoder};
use super::tables::*;
use super::types::*;

/// Det en ruta behöver för att tolkas.
pub struct TileSetup<'a> {
    pub hdr: &'a FrameHeader,
    /// Rutans data: det init_symbol får.
    pub data: &'a [u8],
    pub tile_row: usize,
    pub tile_col: usize,
    /// Bildens tabeller när rutan börjar; rutan tar en egen kopia.
    pub cdfs: &'a Cdfs,
    /// at(MiRow, MiCol). Raderna och kolumnerna räcker till MiRows och MiCols avrundat uppåt till 32.
    pub mi: GridMut<'a, Mi>,
    /// Det kantfiltret läser, per plan: at(row >> subY, col >> subX) med row och col i 4x4-rutor av luma,
    /// alltså planets egna 4x4-rutor. Räcker lika långt som `mi`.
    pub lf_cells: [GridMut<'a, Cell>; 3],
    /// cdef_idx: at(MiRow >> 4, MiCol >> 4), -1 betyder inget.
    pub cdef_idx: GridMut<'a, i8>,
    /// LrType, LrWiener, LrSgrSet och LrSgrXqd per plan: at(unitRow, unitCol). Tomt nät för plan utan filter.
    pub lr_units: [GridMut<'a, LrUnit>; 3],
    /// PrevSegmentIds: at(MiRow, MiCol). None betyder bara nollor.
    pub prev_segment_ids: Option<GridRef<'a, u8>>,
    /// MotionFieldMvs så som `mvpred::MvFrame::motion_field` vill ha det. None utan use_ref_frame_mvs.
    pub motion_field: Option<GridRef<'a, MfMv>>,
}

/// Superblocket är högst 32 rutor om 4x4 på varje håll.
const SB4_MAX: usize = 32;

/// Blockstorleken som plats i en tabell, vad som än står i rutnätet.
#[inline(always)]
fn bsz(size: u8) -> usize {
    usize::from(size).min(BLOCK_SIZES - 1)
}

/// Transformstorleken som plats i en tabell, vad som än står i rutnätet.
#[inline(always)]
fn txs(size: u8) -> usize {
    usize::from(size).min(TX_SIZES_ALL - 1)
}

/// Block_Width och Block_Height (10.additional.tables: fyra gånger
/// Num_4x4_Blocks_Wide och Num_4x4_Blocks_High).
#[inline(always)]
fn block_width(size: u8) -> usize {
    4 * usize::from(NUM_4X4_BLOCKS_WIDE[bsz(size)])
}

#[inline(always)]
fn block_height(size: u8) -> usize {
    4 * usize::from(NUM_4X4_BLOCKS_HIGH[bsz(size)])
}

/// Variablerna för blocket som avkodas (decode_block och mode_info).
#[derive(Clone, Copy, Default)]
struct Block {
    mi_row: usize,
    mi_col: usize,
    mi_size: u8,
    bw4: usize,
    bh4: usize,
    has_chroma: bool,
    avail_u: bool,
    avail_l: bool,
    skip: bool,
    skip_mode: bool,
    segment_id: u8,
    lossless: bool,
    is_inter: bool,
    use_intrabc: bool,
    y_mode: u8,
    uv_mode: u8,
    angle_delta: [i8; 2],
    cfl_alpha: [i8; 2],
    use_filter_intra: bool,
    filter_intra_mode: u8,
    palette_size: [u8; 2],
    /// palette_colors_y, palette_colors_u och palette_colors_v.
    palette_colors: [[u16; PALETTE_COLORS]; 3],
    ref_frame: [i8; 2],
    mv: [Mv; 2],
    interp_filter: [u8; 2],
    motion_mode: u8,
    compound_type: u8,
    interintra: bool,
    interintra_mode: u8,
    wedge_interintra: bool,
    wedge_index: u8,
    wedge_sign: u8,
    mask_type: u8,
    comp_group_idx: bool,
    compound_idx: bool,
    tx_size: u8,
    num_samples: u8,
    /// Grannarnas referensbilder, för kontexterna i bilder med förutsägelse
    /// från andra bilder (inter_frame_mode_info).
    left_ref: [i8; 2],
    above_ref: [i8; 2],
    left_intra: bool,
    above_intra: bool,
    left_single: bool,
    above_single: bool,
}

/// Det ur bildens huvud som kantfiltrets nivåer beror på.
fn level_params(hdr: &FrameHeader) -> LevelParams {
    let seq = &hdr.seq;
    let delta = |v: i32| v.clamp(-128, 127) as i8;
    LevelParams {
        subsampling_x: seq.subsampling_x,
        subsampling_y: seq.subsampling_y,
        num_planes: usize::from(seq.num_planes),
        loop_filter_level: hdr.loop_filter_level.map(|v| v.clamp(0, 255) as u8),
        loop_filter_delta_enabled: hdr.loop_filter_delta_enabled,
        loop_filter_ref_deltas: hdr.loop_filter_ref_deltas.map(delta),
        loop_filter_mode_deltas: hdr.loop_filter_mode_deltas.map(delta),
        delta_lf_present: hdr.delta_lf_present,
        delta_lf_multi: hdr.delta_lf_multi,
        segmentation_enabled: hdr.segmentation_enabled,
        feature_enabled: hdr.feature_enabled,
        feature_data: hdr.feature_data.map(|row| row.map(|v| v.clamp(-32768, 32767) as i16)),
    }
}

/// Tolkar en ruta, en rad av superblock i taget.
pub struct TileParser<'a> {
    hdr: &'a FrameHeader,
    sym: SymbolDecoder<'a>,
    data_bits: usize,
    cdfs: Box<Cdfs>,
    mi: GridMut<'a, Mi>,
    lf_cells: [GridMut<'a, Cell>; 3],
    lf_rules: Rules,
    /// Kantfiltrets nivåer för blocket som tolkas.
    lf_levels: [u8; 4],
    cdef_idx: GridMut<'a, i8>,
    lr_units: [GridMut<'a, LrUnit>; 3],
    prev_segment_ids: Option<GridRef<'a, u8>>,
    /// Det mvpred behöver om bilden och rutan.
    mvf: MvFrame<'a>,
    /// Satt när rutan inte går att tolka vidare.
    broken: Option<&'static str>,
    mi_rows: usize,
    mi_cols: usize,
    mi_row_start: usize,
    mi_row_end: usize,
    mi_col_start: usize,
    mi_col_end: usize,
    /// Superblockets sida i rutor om 4x4, och dess blockstorlek.
    sb4: usize,
    sb_size: u8,
    /// MiRow för nästa rad av superblock.
    next_row: usize,
    num_planes: usize,
    sub_x: usize,
    sub_y: usize,
    bit_depth: u32,
    /// is_scaled (5.11.27) för LAST_FRAME..=ALTREF_FRAME.
    scaled: [bool; 8],

    // Det standarden håller för hela rutan.
    current_q_index: i32,
    delta_lf: [i8; FRAME_LF_COUNT],
    read_deltas: bool,
    ref_sgr_xqd: [[i8; 2]; 3],
    ref_lr_wiener: [[[i8; 3]; 2]; 3],
    /// AboveLevelContext och AboveDcContext per plan, från rutans vänsterkant
    /// i planets egna rutor om 4x4.
    above_level: [Vec<u8>; 3],
    above_dc: [Vec<u8>; 3],
    /// AboveSegPredContext från rutans vänsterkant.
    above_seg_pred: Vec<u8>,
    /// Left-kontexterna per rad i superblocket (raden modulo 32).
    left_level: [[u8; SB4_MAX]; 3],
    left_dc: [[u8; SB4_MAX]; 3],
    left_seg_pred: [u8; SB4_MAX],
    /// PaletteColors för luma och U: det senaste blocket i varje kolumn och
    /// på varje rad. Antalet färger står i rutnätet.
    above_pal: [Vec<[u16; PALETTE_COLORS]>; 2],
    left_pal: [[[u16; PALETTE_COLORS]; SB4_MAX]; 2],
    /// TxTypes för superblocket som avkodas.
    tx_types: [[u8; SB4_MAX]; SB4_MAX],
    /// Vilka rutor i superblocket som är avkodade: en bit per kolumn.
    written: [u32; SB4_MAX],
    /// Quant under den första genomgången i coeffs, med nollor runt om.
    levels: Box<[u16; coef::LEVELS]>,
    /// Numren på de koefficienter i transformblocket som inte är noll.
    found: Box<[u16; coef::FOUND]>,
    stack: MvStack,
    /// CandList från find_warp_samples för blocket som avkodas.
    warp: [[i32; 4]; LEAST_SQUARES_SAMPLES_MAX],
    /// Kvantiseringen för blockets segment och CurrentQIndex.
    quant: resid::Quant,
}

impl<'a> TileParser<'a> {
    pub fn new(setup: TileSetup<'a>) -> Self {
        let hdr = setup.hdr;
        let seq = &hdr.seq;
        let sb4 = if seq.use_128x128_superblock { 32 } else { 16 };
        let num_planes = seq.num_planes.clamp(1, 3);
        let sub_x = usize::from(seq.subsampling_x.min(1));
        let sub_y = usize::from(seq.subsampling_y.min(1));
        let (mi_rows, mi_cols) = (hdr.mi_rows, hdr.mi_cols);
        let mut broken = None;

        // Rutans gränser. De ska ligga i bilden och börja på ett superblock.
        let mut bounds = (0, 0, 0, 0);
        if setup.tile_row < hdr.tile_rows.min(MAX_TILE_ROWS) && setup.tile_col < hdr.tile_cols.min(MAX_TILE_COLS) {
            let (r0, r1) = (hdr.mi_row_starts[setup.tile_row], hdr.mi_row_starts[setup.tile_row + 1].min(mi_rows));
            let (c0, c1) = (hdr.mi_col_starts[setup.tile_col], hdr.mi_col_starts[setup.tile_col + 1].min(mi_cols));
            if r0 < r1 && c0 < c1 && r0 % sb4 == 0 && c0 % sb4 == 0 {
                bounds = (r0, r1, c0, c1);
            } else {
                broken = Some("rutans gränser är omöjliga");
            }
        } else {
            broken = Some("rutan finns inte i bilden");
        }
        let (mi_row_start, mi_row_end, mi_col_start, mi_col_end) = bounds;

        // Näten ska räcka till hela superblock, så att inget block hamnar utanför.
        let need = |n: usize| n.div_ceil(SB4_MAX) * SB4_MAX;
        let (grid_rows, grid_cols) = (need(mi_rows), need(mi_cols));
        let mut fits = setup.mi.rows() >= grid_rows && setup.mi.cols() >= grid_cols;
        for (plane, grid) in setup.lf_cells.iter().enumerate().take(num_planes) {
            let (sx, sy) = if plane == 0 { (0, 0) } else { (sub_x, sub_y) };
            fits &= grid.rows() >= grid_rows >> sy && grid.cols() >= grid_cols >> sx;
        }
        fits &= setup.cdef_idx.rows() >= grid_rows >> 4 && setup.cdef_idx.cols() >= grid_cols >> 4;
        if let Some(prev) = &setup.prev_segment_ids {
            fits &= prev.rows() >= mi_rows && prev.cols() >= mi_cols;
        }
        // MiRows och MiCols är alltid jämna (5.9.9).
        if !fits || mi_rows == 0 || mi_cols == 0 || mi_rows > 1 << 16 || mi_cols > 1 << 16 || (mi_rows | mi_cols) & 1 != 0 {
            broken = Some("rutnäten räcker inte till bilden");
        }
        if !matches!(seq.bit_depth, 8 | 10 | 12) {
            broken = Some("omöjligt bitdjup");
        }

        // Kontexterna ovanför: rutans bredd i hela superblock, och lite till.
        let width = if broken.is_some() { 0 } else { need(mi_col_end) - mi_col_start + SB4_MAX };
        let above = |plane: usize| if plane < num_planes { vec![0u8; width] } else { Vec::new() };
        let pal_width = if hdr.allow_screen_content_tools { width } else { 0 };

        let mut cdfs = Box::new(setup.cdfs.clone());
        // 8.2.2 (init_symbol): den här tabellen börjar om i varje ruta.
        cdfs.reset_intra_frame_y_mode();

        let mut scaled = [false; 8];
        if !hdr.frame_is_intra {
            for (i, flag) in scaled.iter_mut().enumerate().skip(1) {
                // is_scaled, 5.11.27.
                let slot = &hdr.refs[hdr.ref_frame_idx[i - 1] % NUM_REF_FRAMES];
                let no_scale = 1usize << REF_SCALE_SHIFT;
                let (fw, fh) = (hdr.frame_width.max(1), hdr.frame_height.max(1));
                let x_scale = ((slot.ref_upscaled_width << REF_SCALE_SHIFT) + fw / 2) / fw;
                let y_scale = ((slot.ref_frame_height << REF_SCALE_SHIFT) + fh / 2) / fh;
                *flag = x_scale != no_scale || y_scale != no_scale;
            }
        }

        let mvf = MvFrame {
            mi: setup.mi.as_ref(),
            mi_rows,
            mi_cols,
            mi_row_start,
            mi_row_end,
            mi_col_start,
            mi_col_end,
            gm_type: hdr.gm_type,
            gm_params: hdr.gm_params,
            allow_high_precision_mv: hdr.allow_high_precision_mv,
            force_integer_mv: hdr.force_integer_mv,
            order: OrderInfo {
                enable_order_hint: seq.enable_order_hint,
                order_hint_bits: u32::from(seq.order_hint_bits),
                order_hint: hdr.order_hint,
                order_hints: hdr.order_hints,
            },
            motion_field: if hdr.use_ref_frame_mvs { setup.motion_field } else { None },
        };

        let mut ref_lr_wiener = [[[0i8; 3]; 2]; 3];
        for plane in &mut ref_lr_wiener {
            *plane = [WIENER_TAPS_MID; 2];
        }

        Self {
            hdr,
            sym: SymbolDecoder::new(setup.data, hdr.disable_cdf_update),
            data_bits: setup.data.len() * 8,
            cdfs,
            mi: setup.mi,
            lf_rules: Rules::new(&level_params(hdr)),
            lf_levels: [0; 4],
            lf_cells: setup.lf_cells,
            cdef_idx: setup.cdef_idx,
            lr_units: setup.lr_units,
            prev_segment_ids: setup.prev_segment_ids,
            mvf,
            broken,
            mi_rows,
            mi_cols,
            mi_row_start,
            mi_row_end,
            mi_col_start,
            mi_col_end,
            sb4,
            sb_size: if seq.use_128x128_superblock { BLOCK_128X128 } else { BLOCK_64X64 },
            next_row: mi_row_start,
            num_planes,
            sub_x,
            sub_y,
            bit_depth: u32::from(seq.bit_depth),
            scaled,
            current_q_index: hdr.base_q_idx,
            delta_lf: [0; FRAME_LF_COUNT],
            read_deltas: false,
            ref_sgr_xqd: [SGRPROJ_XQD_MID; 3],
            ref_lr_wiener,
            above_level: [above(0), above(1), above(2)],
            above_dc: [above(0), above(1), above(2)],
            above_seg_pred: vec![0; width],
            left_level: [[0; SB4_MAX]; 3],
            left_dc: [[0; SB4_MAX]; 3],
            left_seg_pred: [0; SB4_MAX],
            above_pal: [vec![[0; PALETTE_COLORS]; pal_width], vec![[0; PALETTE_COLORS]; pal_width]],
            left_pal: [[[0; PALETTE_COLORS]; SB4_MAX]; 2],
            tx_types: [[DCT_DCT; SB4_MAX]; SB4_MAX],
            written: [0; SB4_MAX],
            levels: Box::new([0; coef::LEVELS]),
            found: Box::new([0; coef::FOUND]),
            stack: MvStack::default(),
            warp: [[0; 4]; LEAST_SQUARES_SAMPLES_MAX],
            quant: resid::Quant::default(),
        }
    }

    /// Antal rader av superblock i rutan.
    pub fn sb_rows(&self) -> usize {
        (self.mi_row_end - self.mi_row_start).div_ceil(self.sb4)
    }

    /// Tolkar nästa rad av superblock i rutan och lägger den i `out`, som töms först.
    pub fn parse_sb_row(&mut self, out: &mut RowRec) -> Result<(), Error> {
        out.clear();
        if let Some(what) = self.broken {
            return Err(Error::Invalid(what));
        }
        if self.next_row >= self.mi_row_end {
            return Err(Error::Invalid("rutan har inga fler rader"));
        }
        match self.sb_row(self.next_row, out) {
            Ok(()) => {
                self.next_row += self.sb4;
                Ok(())
            }
            Err(error) => {
                self.broken = Some(match error {
                    Error::Invalid(what) => what,
                    _ => "rutan är trasig",
                });
                Err(error)
            }
        }
    }

    /// Efter sista raden: rutans tabeller som de blev, och om slutet stämde (SymbolDecoder::ends_cleanly).
    pub fn finish(self) -> (Box<Cdfs>, bool) {
        let clean = self.broken.is_none() && self.next_row >= self.mi_row_end && self.sym.ends_cleanly();
        (self.cdfs, clean)
    }

    /// 5.11.2: en rad av superblock ur decode_tile.
    fn sb_row(&mut self, r: usize, out: &mut RowRec) -> Result<(), Error> {
        // clear_left_context
        self.left_level = [[0; SB4_MAX]; 3];
        self.left_dc = [[0; SB4_MAX]; 3];
        self.left_seg_pred = [0; SB4_MAX];
        let mut c = self.mi_col_start;
        while c < self.mi_col_end {
            self.read_deltas = self.hdr.delta_q_present;
            self.clear_cdef(r, c);
            // clear_block_decoded_flags: här behövs bara vilka rutor som är avkodade.
            self.written = [0; SB4_MAX];
            self.read_lr(r, c);
            self.decode_partition(r, c, self.sb_size, out)?;
            // En ruta som slutar rent har aldrig läst förbi sitt slut (8.2.4).
            if self.sym.consumed() > self.data_bits {
                return Err(Error::Invalid("rutans data tog slut"));
            }
            c += self.sb4;
        }
        Ok(())
    }

    /// 5.11.4
    fn decode_partition(&mut self, r: usize, c: usize, b_size: u8, out: &mut RowRec) -> Result<(), Error> {
        if r >= self.mi_rows || c >= self.mi_cols {
            return Ok(());
        }
        let avail_u = r > self.mi_row_start;
        let avail_l = c > self.mi_col_start;
        let num4x4 = usize::from(NUM_4X4_BLOCKS_WIDE[bsz(b_size)]);
        let half = num4x4 >> 1;
        let quarter = half >> 1;
        let has_rows = r + half < self.mi_rows;
        let has_cols = c + half < self.mi_cols;
        let partition = if b_size < BLOCK_8X8 {
            PARTITION_NONE
        } else if !has_rows && !has_cols {
            PARTITION_SPLIT
        } else {
            // 8.3.2: partition, split_or_horz och split_or_vert har samma kontext.
            let bsl = usize::from(MI_WIDTH_LOG2[bsz(b_size)]);
            let above = avail_u && usize::from(MI_WIDTH_LOG2[bsz(self.mi.at(r - 1, c).mi_size)]) < bsl;
            let left = avail_l && usize::from(MI_HEIGHT_LOG2[bsz(self.mi.at(r, c - 1).mi_size)]) < bsl;
            let ctx = usize::from(left) * 2 + usize::from(above);
            let (sym, cdfs) = (&mut self.sym, &mut *self.cdfs);
            if has_rows && has_cols {
                let partition = match bsl {
                    1 => sym.symbol(&mut cdfs.partition_w8[ctx]),
                    2 => sym.symbol(&mut cdfs.partition_w16[ctx]),
                    3 => sym.symbol(&mut cdfs.partition_w32[ctx]),
                    4 => sym.symbol(&mut cdfs.partition_w64[ctx]),
                    _ => sym.symbol(&mut cdfs.partition_w128[ctx]),
                };
                partition as u8
            } else {
                // Sannolikheten för de delningar som går att välja vid bildens kant.
                let at = |part: usize| match bsl {
                    1 => cdfs.partition_w8[ctx].at(part),
                    2 => cdfs.partition_w16[ctx].at(part),
                    3 => cdfs.partition_w32[ctx].at(part),
                    4 => cdfs.partition_w64[ctx].at(part),
                    _ => cdfs.partition_w128[ctx].at(part),
                };
                let p = |part: u8| i32::from(at(usize::from(part))) - i32::from(at(usize::from(part) - 1));
                let mut psum = if has_cols {
                    p(PARTITION_VERT) + p(PARTITION_SPLIT) + p(PARTITION_HORZ_A) + p(PARTITION_VERT_A) + p(PARTITION_VERT_B)
                } else {
                    p(PARTITION_HORZ) + p(PARTITION_SPLIT) + p(PARTITION_HORZ_A) + p(PARTITION_HORZ_B) + p(PARTITION_VERT_A)
                };
                if b_size != BLOCK_128X128 {
                    psum += if has_cols { p(PARTITION_VERT_4) } else { p(PARTITION_HORZ_4) };
                }
                // PARTITION_NONE är aldrig med och har alltid någon bredd, så
                // psum är under 32768.
                let split = sym.symbol(&mut Cdf::<2, 2>::new(&[(32768 - psum).clamp(1, 32768) as u16, 32768, 0])) != 0;
                match (split, has_cols) {
                    (true, _) => PARTITION_SPLIT,
                    (false, true) => PARTITION_HORZ,
                    (false, false) => PARTITION_VERT,
                }
            }
        };
        let sub_size = PARTITION_SUBSIZE[usize::from(partition).min(9)][bsz(b_size)];
        let split_size = PARTITION_SUBSIZE[usize::from(PARTITION_SPLIT)][bsz(b_size)];
        // Krav på strömmen (6.10.4): blocket ska finnas, också i färgplanen.
        if usize::from(sub_size) >= BLOCK_SIZES
            || (partition != PARTITION_NONE && usize::from(split_size) >= BLOCK_SIZES)
            || SUBSAMPLED_SIZE[usize::from(sub_size)][self.sub_x][self.sub_y] == BLOCK_INVALID
        {
            return Err(Error::Invalid("omöjlig delning av ett block"));
        }
        match partition {
            PARTITION_NONE => self.decode_block(r, c, sub_size, out)?,
            PARTITION_HORZ => {
                self.decode_block(r, c, sub_size, out)?;
                if has_rows {
                    self.decode_block(r + half, c, sub_size, out)?;
                }
            }
            PARTITION_VERT => {
                self.decode_block(r, c, sub_size, out)?;
                if has_cols {
                    self.decode_block(r, c + half, sub_size, out)?;
                }
            }
            PARTITION_SPLIT => {
                self.decode_partition(r, c, sub_size, out)?;
                self.decode_partition(r, c + half, sub_size, out)?;
                self.decode_partition(r + half, c, sub_size, out)?;
                self.decode_partition(r + half, c + half, sub_size, out)?;
            }
            PARTITION_HORZ_A => {
                self.decode_block(r, c, split_size, out)?;
                self.decode_block(r, c + half, split_size, out)?;
                self.decode_block(r + half, c, sub_size, out)?;
            }
            PARTITION_HORZ_B => {
                self.decode_block(r, c, sub_size, out)?;
                self.decode_block(r + half, c, split_size, out)?;
                self.decode_block(r + half, c + half, split_size, out)?;
            }
            PARTITION_VERT_A => {
                self.decode_block(r, c, split_size, out)?;
                self.decode_block(r + half, c, split_size, out)?;
                self.decode_block(r, c + half, sub_size, out)?;
            }
            PARTITION_VERT_B => {
                self.decode_block(r, c, sub_size, out)?;
                self.decode_block(r, c + half, split_size, out)?;
                self.decode_block(r + half, c + half, split_size, out)?;
            }
            PARTITION_HORZ_4 => {
                self.decode_block(r, c, sub_size, out)?;
                self.decode_block(r + quarter, c, sub_size, out)?;
                self.decode_block(r + quarter * 2, c, sub_size, out)?;
                if r + quarter * 3 < self.mi_rows {
                    self.decode_block(r + quarter * 3, c, sub_size, out)?;
                }
            }
            _ => {
                self.decode_block(r, c, sub_size, out)?;
                self.decode_block(r, c + quarter, sub_size, out)?;
                self.decode_block(r, c + quarter * 2, sub_size, out)?;
                if c + quarter * 3 < self.mi_cols {
                    self.decode_block(r, c + quarter * 3, sub_size, out)?;
                }
            }
        }
        Ok(())
    }

    /// 5.11.5
    fn decode_block(&mut self, r: usize, c: usize, sub_size: u8, out: &mut RowRec) -> Result<(), Error> {
        let bw4 = usize::from(NUM_4X4_BLOCKS_WIDE[bsz(sub_size)]);
        let bh4 = usize::from(NUM_4X4_BLOCKS_HIGH[bsz(sub_size)]);
        let has_chroma = if (bh4 == 1 && self.sub_y != 0 && r & 1 == 0) || (bw4 == 1 && self.sub_x != 0 && c & 1 == 0) {
            false
        } else {
            self.num_planes > 1
        };
        let mut b = Block {
            mi_row: r,
            mi_col: c,
            mi_size: sub_size,
            bw4,
            bh4,
            has_chroma,
            avail_u: r > self.mi_row_start,
            avail_l: c > self.mi_col_start,
            ref_frame: [INTRA_FRAME, NONE],
            compound_type: COMPOUND_AVERAGE,
            compound_idx: true,
            ..Block::default()
        };
        // mode_info
        if self.hdr.frame_is_intra {
            self.intra_frame_mode_info(&mut b)?;
        } else {
            self.inter_frame_mode_info(&mut b)?;
        }
        for plane in 0..2 {
            let count = usize::from(b.palette_size[plane]);
            if count != 0 {
                out.palette_colors.extend_from_slice(&b.palette_colors[plane][..count]);
                if plane == 1 {
                    out.palette_colors.extend_from_slice(&b.palette_colors[2][..count]);
                }
            }
        }
        self.palette_tokens(&b, out);
        if b.motion_mode == LOCALWARP {
            out.warp.extend_from_slice(&self.warp[..usize::from(b.num_samples).min(LEAST_SQUARES_SAMPLES_MAX)]);
        }

        let mut flags = 0;
        for (set, flag) in [
            (b.skip, MI_SKIP),
            (b.is_inter, MI_INTER),
            (b.skip_mode, MI_SKIP_MODE),
            (b.comp_group_idx, MI_COMP_GROUP_IDX),
            (b.compound_idx, MI_COMPOUND_IDX),
        ] {
            if set {
                flags |= flag;
            }
        }
        let mut cell = Mi {
            mv: b.mv,
            ref_frame: b.ref_frame,
            mi_size: b.mi_size,
            y_mode: b.y_mode,
            uv_mode: b.uv_mode,
            flags,
            segment_id: b.segment_id,
            tx_size: TX_4X4,
            inter_tx_size: TX_4X4,
            interp_filter: b.interp_filter,
            palette_sizes: b.palette_size[0] | b.palette_size[1] << 4,
            delta_lf: self.delta_lf,
        };
        self.lf_levels = self.lf_rules.levels(&cell);
        // read_block_tx_size, 5.11.16. Blockets rutor skrivs här i stället för
        // efter residual: inget i blocket läser dem innan dess, utom
        // InterTxSizes som kontexten för txfm_split vill ha under tiden.
        if self.hdr.tx_mode == TX_MODE_SELECT && b.mi_size > BLOCK_4X4 && b.is_inter && !b.skip && !b.lossless {
            self.mi.fill_block(r, c, bh4, bw4, cell);
            let max_tx = MAX_TX_SIZE_RECT[bsz(b.mi_size)];
            let tx_w4 = usize::from(TX_WIDTH[txs(max_tx)]) / MI_SIZE;
            let tx_h4 = usize::from(TX_HEIGHT[txs(max_tx)]) / MI_SIZE;
            for row in (r..r + bh4).step_by(tx_h4) {
                for col in (c..c + bw4).step_by(tx_w4) {
                    self.read_var_tx_size(&mut b, row, col, max_tx, 0);
                }
            }
            let tx_size = b.tx_size;
            for row in r..(r + bh4).min(self.mi.rows()) {
                for m in self.mi.row_mut(row, c, bw4) {
                    m.tx_size = tx_size;
                }
            }
        } else {
            let allow_select = !b.skip || !b.is_inter;
            self.read_tx_size(&mut b, allow_select);
            cell.tx_size = b.tx_size;
            cell.inter_tx_size = b.tx_size;
            self.mi.fill_block(r, c, bh4, bw4, cell);
        }
        if b.skip {
            self.reset_block_context(&b);
        }

        // PaletteColors, och vilka rutor som nu är skrivna.
        for plane in 0..2 {
            if b.palette_size[plane] != 0 {
                let colors = b.palette_colors[plane];
                let from = (c - self.mi_col_start).min(self.above_pal[plane].len());
                let to = (from + bw4).min(self.above_pal[plane].len());
                self.above_pal[plane][from..to].fill(colors);
                for y in 0..bh4 {
                    self.left_pal[plane][(r + y) & (SB4_MAX - 1)] = colors;
                }
            }
        }
        let bits = (u32::MAX >> (32 - bw4.min(32))) << (c & (SB4_MAX - 1));
        for y in 0..bh4 {
            self.written[(r + y) & (SB4_MAX - 1)] |= bits;
        }

        let mut rec_flags = 0;
        for (set, flag) in [
            (b.is_inter, B_INTER),
            (b.skip, B_SKIP),
            (b.has_chroma, B_HAS_CHROMA),
            (b.use_intrabc, B_INTRABC),
            (b.lossless, B_LOSSLESS),
            (b.use_filter_intra, B_FILTER_INTRA),
            (b.interintra, B_INTER_INTRA),
            (b.interintra && b.wedge_interintra, B_WEDGE_INTER_INTRA),
        ] {
            if set {
                rec_flags |= flag;
            }
        }
        let at = out.blocks.len();
        let first_tx = out.txs.len();
        out.blocks.push(BlockRec {
            mi_row: r as u16,
            mi_col: c as u16,
            mi_size: b.mi_size,
            flags: rec_flags,
            y_mode: b.y_mode,
            uv_mode: b.uv_mode,
            angle_delta: b.angle_delta,
            filter_intra_mode: b.filter_intra_mode,
            cfl_alpha: b.cfl_alpha,
            palette_size: b.palette_size,
            interintra_mode: b.interintra_mode,
            wedge_index: b.wedge_index,
            wedge_sign: b.wedge_sign,
            mask_type: b.mask_type,
            compound_type: b.compound_type,
            motion_mode: b.motion_mode,
            num_samples: b.num_samples,
            tx_count: 0,
        });
        self.residual(&b, out)?;
        out.blocks[at].tx_count = (out.txs.len() - first_tx).min(usize::from(u16::MAX)) as u16;
        Ok(())
    }

    /// reset_block_context, 5.11.5.
    fn reset_block_context(&mut self, b: &Block) {
        for plane in 0..1 + 2 * usize::from(b.has_chroma) {
            let (sx, sy) = if plane == 0 { (0, 0) } else { (self.sub_x, self.sub_y) };
            let from = (b.mi_col >> sx) - (self.mi_col_start >> sx);
            let to = ((b.mi_col + b.bw4) >> sx) - (self.mi_col_start >> sx);
            let len = self.above_level[plane].len();
            self.above_level[plane][from.min(len)..to.min(len)].fill(0);
            self.above_dc[plane][from.min(len)..to.min(len)].fill(0);
            for i in b.mi_row >> sy..(b.mi_row + b.bh4) >> sy {
                self.left_level[plane][i & (SB4_MAX - 1)] = 0;
                self.left_dc[plane][i & (SB4_MAX - 1)] = 0;
            }
        }
    }

    /// Rutan snett upp till höger om blocket är avkodad (för 7.10.2 och 7.10.4).
    fn top_right_written(&self, b: &Block) -> bool {
        let row = b.mi_row & (self.sb4 - 1);
        let col = (b.mi_col & (self.sb4 - 1)) + b.bw4;
        if row == 0 {
            // Raden ovanför superblocket är klar så långt rutan räcker.
            true
        } else if col >= self.sb4 {
            false
        } else {
            (self.written[(b.mi_row - 1) & (SB4_MAX - 1)] >> ((b.mi_col + b.bw4) & (SB4_MAX - 1))) & 1 != 0
        }
    }

    fn mv_block(&self, b: &Block) -> MvBlock {
        MvBlock {
            mi_row: b.mi_row,
            mi_col: b.mi_col,
            mi_size: b.mi_size,
            ref_frame: b.ref_frame,
            top_right_written: self.top_right_written(b),
        }
    }
}

/// Avsökningen för ett transformblock: platserna i den ordning koefficienterna läses.
#[derive(Clone, Copy)]
enum Scan {
    Short(&'static [u8]),
    Long(&'static [u16]),
}

/// get_scan, 5.11.41.
fn get_scan(tx_size: u8, tx_type: u8) -> Scan {
    use Scan::{Long, Short};
    // Storlekar som bara har en avsökning. Dit hör 16x64, 64x16 och allt med
    // en sida på 64, som läses som sin lägre del.
    match tx_size {
        TX_16X64 | TX_16X32 => return Long(&DEFAULT_SCAN_16X32),
        TX_64X16 | TX_32X16 => return Long(&DEFAULT_SCAN_32X16),
        TX_64X64 | TX_32X64 | TX_64X32 | TX_32X32 => return Long(&DEFAULT_SCAN_32X32),
        TX_8X32 => return Short(&DEFAULT_SCAN_8X32),
        TX_32X8 => return Short(&DEFAULT_SCAN_32X8),
        _ => {}
    }
    let prefer_row = matches!(tx_type, V_DCT | V_ADST | V_FLIPADST);
    let prefer_col = matches!(tx_type, H_DCT | H_ADST | H_FLIPADST);
    let pick = |default: &'static [u8], mrow: &'static [u8], mcol: &'static [u8]| {
        Short(if prefer_row {
            mrow
        } else if prefer_col {
            mcol
        } else {
            default
        })
    };
    match tx_size {
        TX_4X4 => pick(&DEFAULT_SCAN_4X4, &MROW_SCAN_4X4, &MCOL_SCAN_4X4),
        TX_4X8 => pick(&DEFAULT_SCAN_4X8, &MROW_SCAN_4X8, &MCOL_SCAN_4X8),
        TX_8X4 => pick(&DEFAULT_SCAN_8X4, &MROW_SCAN_8X4, &MCOL_SCAN_8X4),
        TX_8X8 => pick(&DEFAULT_SCAN_8X8, &MROW_SCAN_8X8, &MCOL_SCAN_8X8),
        TX_8X16 => pick(&DEFAULT_SCAN_8X16, &MROW_SCAN_8X16, &MCOL_SCAN_8X16),
        TX_16X8 => pick(&DEFAULT_SCAN_16X8, &MROW_SCAN_16X8, &MCOL_SCAN_16X8),
        TX_16X16 => pick(&DEFAULT_SCAN_16X16, &MROW_SCAN_16X16, &MCOL_SCAN_16X16),
        TX_4X16 => pick(&DEFAULT_SCAN_4X16, &MROW_SCAN_4X16, &MCOL_SCAN_4X16),
        _ => pick(&DEFAULT_SCAN_16X4, &MROW_SCAN_16X4, &MCOL_SCAN_16X4),
    }
}

/// Lägger `coefs[c]` på `out[scan[c]]` med samma avsökning som tolkningen
/// läste med. `out` är Min(32, bredd) gånger Min(32, höjd) tal, redan nollat.
/// Inget hamnar utanför `out`, vad som än står i argumenten.
pub fn scatter(tx_size: u8, tx_type: u8, coefs: &[i32], out: &mut [i32]) {
    let tx_size = if usize::from(tx_size) < TX_SIZES_ALL { tx_size } else { TX_4X4 };
    match get_scan(tx_size, tx_type) {
        Scan::Short(scan) => {
            for (&value, &pos) in coefs.iter().zip(scan) {
                if let Some(slot) = out.get_mut(usize::from(pos)) {
                    *slot = value;
                }
            }
        }
        Scan::Long(scan) => {
            for (&value, &pos) in coefs.iter().zip(scan) {
                if let Some(slot) = out.get_mut(usize::from(pos)) {
                    *slot = value;
                }
            }
        }
    }
}

/// Färgkartans bredd och höjd så som den ligger i `RowRec::color_maps`, för
/// luma (plane 0) och för krominans (plane 1): blockWidth och blockHeight i
/// palette_tokens (5.11.49) efter justeringen för smala block.
pub fn color_map_size(mi_size: u8, plane: usize, subsampling_x: u8, subsampling_y: u8) -> (usize, usize) {
    let (mut width, mut height) = (block_width(mi_size), block_height(mi_size));
    if plane > 0 {
        width >>= subsampling_x.min(1);
        height >>= subsampling_y.min(1);
        if width < 4 {
            width += 2;
        }
        if height < 4 {
            height += 2;
        }
    }
    (width, height)
}
