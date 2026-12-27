//! Enhetstester för tolkningen av en ruta.
//!
//! De som behöver ett bildhuvud skriver ett själva, bit för bit (5.5 och
//! 5.9), och låter `obu::Parser` läsa det: då är huvudet precis ett sådant
//! som tolkningen får i drift. De som behöver en ruta med känt innehåll
//! kodar den med `Coder`, som är symbolavkodningen i 8.2 gjord baklänges.
//! Riktiga strömmar från kodarna prövas i tests/av1/rutor.rs.
use std::sync::Arc;
use std::time::{Duration, Instant};

use super::super::lr::count_units_in_frame;
use super::super::obu::{Obu, Parser};
use super::coef::{dequant, dq_shift, weigh};
use super::modes::neg_deinterleave;
use super::*;

// ---------------------------------------------------------------------------
// Hjälp: slump, bitar och huvuden
// ---------------------------------------------------------------------------

struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0.wrapping_mul(0x2545_f491_4f6c_dd1d)
    }

    fn below(&mut self, n: usize) -> usize {
        (self.next() >> 33) as usize % n.max(1)
    }

    fn flag(&mut self) -> bool {
        self.next() >> 63 != 0
    }

    /// Sant en gång på `of`.
    fn chance(&mut self, of: usize) -> bool {
        self.below(of) == 0
    }
}

/// Skriver bitar med den högsta först, så som f(n) läser dem.
#[derive(Default)]
struct Bits {
    bytes: Vec<u8>,
    used: usize,
}

impl Bits {
    /// f(n)
    fn f(&mut self, n: u32, value: u32) {
        for i in (0..n).rev() {
            if self.used.is_multiple_of(8) {
                self.bytes.push(0);
            }
            if (value >> i) & 1 != 0 {
                *self.bytes.last_mut().unwrap() |= 0x80 >> (self.used % 8);
            }
            self.used += 1;
        }
    }

    fn flag(&mut self, on: bool) {
        self.f(1, u32::from(on));
    }

    /// su(n)
    fn su(&mut self, n: u32, value: i32) {
        self.f(n, value as u32 & ((1u32 << n) - 1));
    }

    /// trailing_bits, och OBU:ns huvud med storleksfält framför.
    fn obu(mut self, obu_type: u8) -> Vec<u8> {
        self.flag(true);
        let mut out = vec![obu_type << 3 | 2];
        let mut size = self.bytes.len();
        loop {
            let more = size > 0x7f;
            out.push((size & 0x7f) as u8 | if more { 0x80 } else { 0 });
            size >>= 7;
            if !more {
                break;
            }
        }
        out.extend(self.bytes);
        out
    }
}

/// OrderHintBits i sekvenserna här.
const ORDER_HINT_BITS: u32 = 7;

/// Det i sekvenshuvudet som tolkningen av en ruta bryr sig om.
#[derive(Clone, Copy, Debug)]
struct Seq {
    width: u32,
    height: u32,
    /// 0: 4:2:0. 1: 4:4:4. 2: 4:2:2, eller vad som helst med 12 bitar.
    profile: u32,
    high_bitdepth: bool,
    twelve_bit: bool,
    mono: bool,
    /// Bara för profil 2 med 12 bitar; annars följer de av profilen.
    sub_x: bool,
    sub_y: bool,
    sb128: bool,
    filter_intra: bool,
    interintra: bool,
    masked: bool,
    warped: bool,
    dual_filter: bool,
    order_hint: bool,
    jnt_comp: bool,
    ref_frame_mvs: bool,
    superres: bool,
    cdef: bool,
    restoration: bool,
    separate_uv_delta_q: bool,
}

/// 64x64 i 4:2:0 med åtta bitar och alla verktyg avslagna.
const SEQ: Seq = Seq {
    width: 64,
    height: 64,
    profile: 0,
    high_bitdepth: false,
    twelve_bit: false,
    mono: false,
    sub_x: true,
    sub_y: true,
    sb128: false,
    filter_intra: false,
    interintra: false,
    masked: false,
    warped: false,
    dual_filter: false,
    order_hint: false,
    jnt_comp: false,
    ref_frame_mvs: false,
    superres: false,
    cdef: false,
    restoration: false,
    separate_uv_delta_q: false,
};

impl Seq {
    /// mono_chrome finns inte i profil 1.
    fn mono(&self) -> bool {
        self.mono && self.profile != 1
    }

    fn twelve(&self) -> bool {
        self.profile == 2 && self.high_bitdepth && self.twelve_bit
    }

    /// subsampling_x och subsampling_y så som color_config (5.5.2) ger dem.
    fn sub(&self) -> (bool, bool) {
        match self.profile {
            _ if self.mono() => (true, true),
            0 => (true, true),
            1 => (false, false),
            _ if self.twelve() => (self.sub_x, self.sub_x && self.sub_y),
            _ => (true, false),
        }
    }

    /// 5.5.1
    fn obu(&self) -> Vec<u8> {
        let mut w = Bits::default();
        w.f(3, self.profile);
        w.flag(false); // still_picture
        w.flag(false); // reduced_still_picture_header
        w.flag(false); // timing_info_present_flag
        w.flag(false); // initial_display_delay_present_flag
        w.f(5, 0); // operating_points_cnt_minus_1
        w.f(12, 0); // operating_point_idc[ 0 ]
        w.f(5, 0); // seq_level_idx[ 0 ]
        w.f(4, 15); // frame_width_bits_minus_1
        w.f(4, 15); // frame_height_bits_minus_1
        w.f(16, self.width - 1);
        w.f(16, self.height - 1);
        w.flag(false); // frame_id_numbers_present_flag
        w.flag(self.sb128);
        w.flag(self.filter_intra);
        w.flag(false); // enable_intra_edge_filter
        w.flag(self.interintra);
        w.flag(self.masked);
        w.flag(self.warped);
        w.flag(self.dual_filter);
        w.flag(self.order_hint);
        if self.order_hint {
            w.flag(self.jnt_comp);
            w.flag(self.ref_frame_mvs);
        }
        w.flag(true); // seq_choose_screen_content_tools
        w.flag(true); // seq_choose_integer_mv
        if self.order_hint {
            w.f(3, ORDER_HINT_BITS - 1);
        }
        w.flag(self.superres);
        w.flag(self.cdef);
        w.flag(self.restoration);
        // color_config
        w.flag(self.high_bitdepth);
        if self.profile == 2 && self.high_bitdepth {
            w.flag(self.twelve_bit);
        }
        if self.profile != 1 {
            w.flag(self.mono);
        }
        w.flag(false); // color_description_present_flag
        w.flag(false); // color_range
        if !self.mono() {
            if self.twelve() {
                w.flag(self.sub_x);
                if self.sub_x {
                    w.flag(self.sub_y);
                }
            }
            if self.sub() == (true, true) {
                w.f(2, 0); // chroma_sample_position
            }
            w.flag(self.separate_uv_delta_q);
        }
        w.flag(false); // film_grain_params_present
        w.obu(OBU_SEQUENCE_HEADER)
    }
}

/// Segmentens del av bildhuvudet (5.9.14).
#[derive(Clone, Copy, Debug)]
struct Seg {
    update_map: bool,
    temporal_update: bool,
    update_data: bool,
    /// feature_value där feature_enabled är satt.
    features: [[Option<i32>; SEG_LVL_MAX]; MAX_SEGMENTS],
}

/// Det i bildhuvudet som går att välja här. Resten är noll.
#[derive(Clone, Copy, Debug)]
struct Frame {
    frame_type: u8,
    show_frame: bool,
    error_resilient: bool,
    disable_cdf_update: bool,
    screen_content: bool,
    force_integer_mv: bool,
    order_hint: u32,
    /// 7 betyder ingen.
    primary_ref_frame: u32,
    refresh: u32,
    ref_idx: [u32; 7],
    /// frame_size_override_flag, med bredd och höjd.
    size: Option<(u32, u32)>,
    /// use_superres, med coded_denom.
    superres: Option<u32>,
    intrabc: bool,
    high_precision_mv: bool,
    /// None är is_filter_switchable.
    interp: Option<u32>,
    motion_mode_switchable: bool,
    use_ref_frame_mvs: bool,
    disable_frame_end_update_cdf: bool,
    tile_cols_log2: u32,
    tile_rows_log2: u32,
    base_q_idx: u32,
    /// delta_q_y_dc, delta_q_u_dc, delta_q_u_ac, delta_q_v_dc och delta_q_v_ac.
    delta_q: [i32; 5],
    /// qm_y, qm_u och qm_v.
    qm: Option<[u32; 3]>,
    seg: Option<Seg>,
    delta_q_res: Option<u32>,
    /// delta_lf_res och delta_lf_multi.
    delta_lf: Option<(u32, bool)>,
    cdef_bits: u32,
    lr_type: [u32; 3],
    /// lr_unit_shift, lr_unit_extra_shift och lr_uv_shift.
    lr_shift: [bool; 3],
    tx_select: bool,
    reference_select: bool,
    skip_mode: bool,
    warped: bool,
    reduced_tx_set: bool,
    /// GmType för LAST_FRAME..=ALTREF_FRAME, och slump till parametrarna.
    gm: [u8; 7],
    gm_bits: u64,
}

/// En visad nyckelbild med TX_MODE_LARGEST och inga verktyg.
const KEY: Frame = Frame {
    frame_type: KEY_FRAME,
    show_frame: true,
    error_resilient: false,
    disable_cdf_update: false,
    screen_content: false,
    force_integer_mv: false,
    order_hint: 0,
    primary_ref_frame: 7,
    refresh: 0xff,
    ref_idx: [0; 7],
    size: None,
    superres: None,
    intrabc: false,
    high_precision_mv: false,
    interp: Some(0),
    motion_mode_switchable: false,
    use_ref_frame_mvs: false,
    disable_frame_end_update_cdf: false,
    tile_cols_log2: 0,
    tile_rows_log2: 0,
    base_q_idx: 100,
    delta_q: [0; 5],
    qm: None,
    seg: None,
    delta_q_res: None,
    delta_lf: None,
    cdef_bits: 0,
    lr_type: [0; 3],
    lr_shift: [false; 3],
    tx_select: false,
    reference_select: false,
    skip_mode: false,
    warped: false,
    reduced_tx_set: false,
    gm: [IDENTITY; 7],
    gm_bits: 0,
};

/// tile_log2, 5.9.16.
fn tile_log2(blk_size: u32, target: u32) -> u32 {
    let mut k = 0;
    while (blk_size << k) < target {
        k += 1;
    }
    k
}

impl Frame {
    fn intra(&self) -> bool {
        self.frame_type == KEY_FRAME || self.frame_type == INTRA_ONLY_FRAME
    }

    fn shown_key(&self) -> bool {
        self.frame_type == KEY_FRAME && self.show_frame
    }

    /// UpscaledWidth, FrameWidth och FrameHeight (5.9.5 och 5.9.8).
    fn dims(&self, seq: &Seq) -> (u32, u32, u32) {
        let (upscaled, height) = self.size.unwrap_or((seq.width, seq.height));
        let width = match self.superres {
            Some(coded) if seq.superres => {
                let denom = coded + 9;
                ((upscaled * 8 + denom / 2) / denom).max(upscaled.min(16))
            }
            _ => upscaled,
        };
        (upscaled, width, height)
    }

    /// 5.9.2, som en OBU. `hints` är RefOrderHint för platserna, och
    /// `skip_mode_bit` säger om skip_mode_present ska finnas med.
    fn obu(&self, seq: &Seq, hints: &[u32; 8], skip_mode_bit: bool) -> Vec<u8> {
        let mut w = Bits::default();
        let intra = self.intra();
        let error_resilient = self.shown_key() || self.error_resilient;
        let refresh = if self.shown_key() { 0xff } else { self.refresh };
        let (upscaled, width, height) = self.dims(seq);
        w.flag(false); // show_existing_frame
        w.f(2, u32::from(self.frame_type));
        w.flag(self.show_frame);
        if !self.show_frame {
            w.flag(true); // showable_frame
        }
        if !self.shown_key() {
            w.flag(self.error_resilient);
        }
        w.flag(self.disable_cdf_update);
        w.flag(self.screen_content);
        if self.screen_content {
            w.flag(self.force_integer_mv);
        }
        let force_integer_mv = intra || (self.screen_content && self.force_integer_mv);
        w.flag(self.size.is_some()); // frame_size_override_flag
        if seq.order_hint {
            w.f(ORDER_HINT_BITS, self.order_hint);
        }
        let primary_ref_none = intra || error_resilient || self.primary_ref_frame == 7;
        if !(intra || error_resilient) {
            w.f(3, self.primary_ref_frame);
        }
        if !self.shown_key() {
            w.f(8, self.refresh);
        }
        if (!intra || refresh != 0xff) && error_resilient && seq.order_hint {
            for &hint in hints {
                w.f(ORDER_HINT_BITS, hint);
            }
        }
        // frame_size och superres_params
        let size = |w: &mut Bits| {
            if let Some((frame_width, frame_height)) = self.size {
                w.f(16, frame_width - 1);
                w.f(16, frame_height - 1);
            }
            if seq.superres {
                w.flag(self.superres.is_some());
                if let Some(coded_denom) = self.superres {
                    w.f(3, coded_denom);
                }
            }
        };
        let mut intrabc = false;
        if intra {
            size(&mut w);
            w.flag(false); // render_and_frame_size_different
            if self.screen_content && upscaled == width {
                w.flag(self.intrabc);
                intrabc = self.intrabc;
            }
        } else {
            if seq.order_hint {
                w.flag(false); // frame_refs_short_signaling
            }
            for &idx in &self.ref_idx {
                w.f(3, idx);
            }
            if self.size.is_some() && !error_resilient {
                // frame_size_with_refs: storleken tas inte från någon referens.
                for _ in 0..7 {
                    w.flag(false); // found_ref
                }
            }
            size(&mut w);
            w.flag(false); // render_and_frame_size_different
            if !force_integer_mv {
                w.flag(self.high_precision_mv);
            }
            w.flag(self.interp.is_none());
            if let Some(filter) = self.interp {
                w.f(2, filter);
            }
            w.flag(self.motion_mode_switchable);
            if !error_resilient && seq.order_hint && seq.ref_frame_mvs {
                w.flag(self.use_ref_frame_mvs);
            }
        }
        if !self.disable_cdf_update {
            w.flag(self.disable_frame_end_update_cdf);
        }
        // tile_info med jämnt fördelade rutor
        let sb_shift = if seq.sb128 { 5 } else { 4 };
        let sbs = |pixels: u32| (2 * ((pixels + 7) >> 3) + (1 << sb_shift) - 1) >> sb_shift;
        let max_cols_log2 = tile_log2(1, sbs(width).min(64));
        let max_rows_log2 = tile_log2(1, sbs(height).min(64));
        let cols_log2 = self.tile_cols_log2.min(max_cols_log2);
        let rows_log2 = self.tile_rows_log2.min(max_rows_log2);
        w.flag(true); // uniform_tile_spacing_flag
        for (log2, max) in [(cols_log2, max_cols_log2), (rows_log2, max_rows_log2)] {
            for _ in 0..log2 {
                w.flag(true); // increment_tile_cols_log2 och increment_tile_rows_log2
            }
            if log2 < max {
                w.flag(false);
            }
        }
        if cols_log2 > 0 || rows_log2 > 0 {
            w.f(cols_log2 + rows_log2, 0); // context_update_tile_id
            w.f(2, 3); // tile_size_bytes_minus_1
        }
        // quantization_params
        let delta = |w: &mut Bits, value: i32| {
            w.flag(value != 0);
            if value != 0 {
                w.su(7, value);
            }
        };
        w.f(8, self.base_q_idx);
        delta(&mut w, self.delta_q[0]);
        let mut deltas = [self.delta_q[0], 0, 0, 0, 0];
        if !seq.mono() {
            let diff_uv_delta = seq.separate_uv_delta_q && self.delta_q[3..] != self.delta_q[1..3];
            if seq.separate_uv_delta_q {
                w.flag(diff_uv_delta);
            }
            delta(&mut w, self.delta_q[1]);
            delta(&mut w, self.delta_q[2]);
            deltas[1..3].copy_from_slice(&self.delta_q[1..3]);
            if diff_uv_delta {
                delta(&mut w, self.delta_q[3]);
                delta(&mut w, self.delta_q[4]);
                deltas[3..].copy_from_slice(&self.delta_q[3..]);
            }
        }
        w.flag(self.qm.is_some());
        if let Some(qm) = self.qm {
            w.f(4, qm[0]);
            w.f(4, qm[1]);
            if !seq.mono() && seq.separate_uv_delta_q {
                w.f(4, qm[2]);
            }
        }
        // segmentation_params
        w.flag(self.seg.is_some());
        if let Some(seg) = &self.seg {
            let mut update_data = true;
            if !primary_ref_none {
                w.flag(seg.update_map);
                if seg.update_map {
                    w.flag(seg.temporal_update);
                }
                w.flag(seg.update_data);
                update_data = seg.update_data;
            }
            if update_data {
                for segment in &seg.features {
                    for (feature, value) in segment.iter().enumerate() {
                        w.flag(value.is_some());
                        if let Some(value) = *value {
                            let bits = [8, 6, 6, 6, 6, 3, 0, 0][feature];
                            if feature < SEG_LVL_REF_FRAME {
                                w.su(1 + bits, value);
                            } else {
                                w.f(bits, value as u32);
                            }
                        }
                    }
                }
            }
        }
        // delta_q_params och delta_lf_params
        let delta_q_present = self.base_q_idx > 0 && self.delta_q_res.is_some();
        if self.base_q_idx > 0 {
            w.flag(delta_q_present);
        }
        if let (true, Some(res)) = (delta_q_present, self.delta_q_res) {
            w.f(2, res);
            if !intrabc {
                w.flag(self.delta_lf.is_some());
                if let Some((res, multi)) = self.delta_lf {
                    w.f(2, res);
                    w.flag(multi);
                }
            }
        }
        // Den som väljer värdena ser till att inget segment med ALT_Q gör
        // bilden förlustfri eller tvärtom; då räcker det här.
        let coded_lossless = self.base_q_idx == 0 && deltas == [0; 5];
        let all_lossless = coded_lossless && upscaled == width;
        // loop_filter_params
        if !(coded_lossless || intrabc) {
            w.f(6, 0); // loop_filter_level[ 0 ]
            w.f(6, 0); // loop_filter_level[ 1 ]
            w.f(3, 0); // loop_filter_sharpness
            w.flag(false); // loop_filter_delta_enabled
        }
        // cdef_params
        if !(coded_lossless || intrabc || !seq.cdef) {
            w.f(2, 0); // cdef_damping_minus_3
            w.f(2, self.cdef_bits);
            for _ in 0..1 << self.cdef_bits {
                w.f(6, 0); // cdef_y_pri_strength och cdef_y_sec_strength
                if !seq.mono() {
                    w.f(6, 0);
                }
            }
        }
        // lr_params
        if !(all_lossless || intrabc || !seq.restoration) {
            let planes = if seq.mono() { 1 } else { 3 };
            for &lr_type in &self.lr_type[..planes] {
                w.f(2, lr_type);
            }
            if self.lr_type[..planes].iter().any(|&lr_type| lr_type != 0) {
                w.flag(self.lr_shift[0]);
                if !seq.sb128 && self.lr_shift[0] {
                    w.flag(self.lr_shift[1]);
                }
                if seq.sub() == (true, true) && self.lr_type[1..planes].iter().any(|&lr_type| lr_type != 0) {
                    w.flag(self.lr_shift[2]);
                }
            }
        }
        if !coded_lossless {
            w.flag(self.tx_select);
        }
        if !intra {
            w.flag(self.reference_select);
        }
        if skip_mode_bit {
            w.flag(self.skip_mode);
        }
        if !intra && !error_resilient && seq.warped {
            w.flag(self.warped);
        }
        w.flag(self.reduced_tx_set);
        // global_motion_params
        if !intra {
            let mut bits = self.gm_bits;
            for &gm_type in &self.gm {
                let params = match gm_type {
                    TRANSLATION => {
                        w.f(3, 0b101);
                        2
                    }
                    ROTZOOM => {
                        w.f(2, 0b11);
                        4
                    }
                    AFFINE => {
                        w.f(3, 0b100);
                        6
                    }
                    _ => {
                        w.flag(false); // is_global
                        0
                    }
                };
                for _ in 0..params {
                    // decode_subexp: subexp_more_bits = 0 och tre bitar.
                    w.flag(false);
                    w.f(3, (bits & 7) as u32);
                    bits = bits.rotate_right(3);
                }
            }
        }
        w.obu(OBU_FRAME_HEADER)
    }
}

/// En ström under uppbyggnad. Huvudena går genom `obu::Parser`, som i drift.
struct Stream {
    seq: Seq,
    parser: Parser,
    /// RefOrderHint för varje plats.
    hints: [u32; 8],
}

impl Stream {
    fn new(seq: Seq) -> Self {
        let mut parser = Parser::new();
        parser.obu_whole(&seq.obu()).expect("sekvenshuvudet ska gå att läsa");
        Self { seq, parser, hints: [0; 8] }
    }

    /// Läser bildhuvudet för `f` och låter bilden räknas som avkodad.
    fn frame(&mut self, f: &Frame) -> Arc<FrameHeader> {
        let mut last = String::new();
        // skip_mode_present finns bara när skipModeAllowed är 1, och det
        // beror på referenserna: pröva utan och med.
        for skip_mode_bit in [false, true] {
            let mut parser = self.parser.clone();
            match parser.obu_whole(&f.obu(&self.seq, &self.hints, skip_mode_bit)) {
                Ok(Obu::FrameHeader(hdr)) if hdr.skip_mode_allowed == skip_mode_bit => {
                    assert!(parser.end_frame(&hdr));
                    self.parser = parser;
                    let refresh = if f.shown_key() { 0xff } else { f.refresh };
                    for (i, hint) in self.hints.iter_mut().enumerate() {
                        if refresh >> i & 1 != 0 {
                            *hint = if self.seq.order_hint { f.order_hint } else { 0 };
                        }
                    }
                    return hdr;
                }
                Ok(_) => last = "skip_mode_present på fel plats".into(),
                Err(error) => last = error.to_string(),
            }
        }
        panic!("bildhuvudet gick inte att läsa: {last}\n{:?}\n{f:?}", self.seq)
    }
}

/// Bildens rutnät runt en ruta.
struct Grids {
    hdr: Arc<FrameHeader>,
    cdfs: Box<Cdfs>,
    rows: usize,
    cols: usize,
    mi: MiGrid,
    tx: [Vec<Cell>; 3],
    cdef: Vec<i8>,
    lr: [Vec<LrUnit>; 3],
    lr_dims: [(usize, usize); 3],
    prev_segment_ids: Option<Vec<u8>>,
    motion_field: Vec<MfMv>,
    /// DeltaLFs för varje block i den ruta som tolkades sist.
    delta_lf: Vec<[i8; 4]>,
}

/// Det som blev av en ruta: raderna som gick att tolka, felet om det blev
/// ett, och om slutet stämde.
struct Parsed {
    rows: Vec<RowRec>,
    error: Option<Error>,
    clean: bool,
}

impl Grids {
    fn new(hdr: &Arc<FrameHeader>) -> Self {
        let seq = &hdr.seq;
        let rows = hdr.mi_rows.div_ceil(32) * 32;
        let cols = hdr.mi_cols.div_ceil(32) * 32;
        let sub = |plane: usize| if plane == 0 { (0, 0) } else { (usize::from(seq.subsampling_x), usize::from(seq.subsampling_y)) };
        let lr_dims = std::array::from_fn(|plane| {
            if plane >= seq.num_planes || hdr.frame_restoration_type[plane] == RESTORE_NONE {
                return (0, 0);
            }
            let (sx, sy) = sub(plane);
            let size = hdr.loop_restoration_size[plane];
            (count_units_in_frame(size, (hdr.frame_height + sy) >> sy), count_units_in_frame(size, (hdr.upscaled_width + sx) >> sx))
        });
        Self {
            hdr: hdr.clone(),
            cdfs: Cdfs::new(hdr.base_q_idx),
            rows,
            cols,
            mi: MiGrid::new(rows, cols, Mi::default()),
            tx: std::array::from_fn(|plane| {
                let (sx, sy) = sub(plane);
                if plane < seq.num_planes { vec![Cell::default(); (rows >> sy) * (cols >> sx)] } else { Vec::new() }
            }),
            cdef: vec![-1; (rows >> 4) * (cols >> 4)],
            lr: std::array::from_fn(|plane| vec![LrUnit::default(); lr_dims[plane].0 * lr_dims[plane].1]),
            lr_dims,
            prev_segment_ids: None,
            motion_field: vec![MfMv::default(); (hdr.mi_rows >> 1) * (hdr.mi_cols >> 1)],
            delta_lf: Vec::new(),
        }
    }

    /// Tolkar rutan `tile` ur `data`.
    fn parse(&mut self, tile: usize, data: &[u8]) -> Parsed {
        let hdr = self.hdr.clone();
        let seq = &hdr.seq;
        let (rows, cols) = (self.rows, self.cols);
        let (sx, sy) = (usize::from(seq.subsampling_x), usize::from(seq.subsampling_y));
        let (c_rows, c_cols) = if seq.num_planes > 1 { (rows >> sy, cols >> sx) } else { (0, 0) };
        let [tx0, tx1, tx2] = &mut self.tx;
        let [lr0, lr1, lr2] = &mut self.lr;
        let lr = self.lr_dims;
        let setup = TileSetup {
            hdr: &hdr,
            data,
            tile_row: tile / hdr.tile_cols.max(1),
            tile_col: tile % hdr.tile_cols.max(1),
            cdfs: &self.cdfs,
            mi: self.mi.view_mut(),
            lf_cells: [
                GridMut::from_slice(tx0, cols, rows, cols),
                GridMut::from_slice(tx1, c_cols, c_rows, c_cols),
                GridMut::from_slice(tx2, c_cols, c_rows, c_cols),
            ],
            cdef_idx: GridMut::from_slice(&mut self.cdef, cols >> 4, rows >> 4, cols >> 4),
            lr_units: [
                GridMut::from_slice(lr0, lr[0].1, lr[0].0, lr[0].1),
                GridMut::from_slice(lr1, lr[1].1, lr[1].0, lr[1].1),
                GridMut::from_slice(lr2, lr[2].1, lr[2].0, lr[2].1),
            ],
            prev_segment_ids: self.prev_segment_ids.as_ref().map(|ids| GridRef::from_slice(ids, hdr.mi_cols, hdr.mi_rows, hdr.mi_cols)),
            motion_field: hdr
                .use_ref_frame_mvs
                .then(|| GridRef::from_slice(&self.motion_field, hdr.mi_cols >> 1, hdr.mi_rows >> 1, hdr.mi_cols >> 1)),
        };
        let mut parser = TileParser::new(setup);
        let mut parsed = Parsed { rows: Vec::new(), error: None, clean: false };
        // Minst ett anrop, också när rutan inte har några rader att ge.
        for _ in 0..parser.sb_rows().max(1) {
            let mut rec = RowRec::default();
            match parser.parse_sb_row(&mut rec) {
                Ok(()) => parsed.rows.push(rec),
                Err(error) => {
                    parsed.error = Some(error);
                    // Efter ett fel går rutan inte att fortsätta med.
                    assert!(parser.parse_sb_row(&mut rec).is_err());
                    break;
                }
            }
        }
        if parsed.error.is_none() {
            assert_eq!(parser.parse_sb_row(&mut RowRec::default()), Err(Error::Invalid("rutan har inga fler rader")));
        }
        self.delta_lf = std::mem::take(&mut parser.seen_delta_lf);
        parsed.clean = parser.finish().1;
        parsed
    }

    fn mi(&self, row: usize, col: usize) -> &Mi {
        self.mi.view().at(row, col)
    }
}

/// Det återskapandet litar på i raderna som tolkningen lämnar ifrån sig,
/// vad strömmen än innehöll: leden räcker precis, och inget pekar utanför
/// bilden, paletten eller tabellerna.
fn check(rows: &[RowRec], hdr: &FrameHeader) {
    let seq = &hdr.seq;
    let top = 1i32 << (7 + seq.bit_depth);
    for rec in rows {
        let (mut txs, mut coefs, mut colors, mut maps, mut warp) = (0, 0, 0, 0, 0);
        for b in &rec.blocks {
            let (row, col) = (usize::from(b.mi_row), usize::from(b.mi_col));
            assert!(row < hdr.mi_rows && col < hdr.mi_cols && usize::from(b.mi_size) < BLOCK_SIZES, "block utanför bilden");
            for (plane, &size) in b.palette_size.iter().enumerate() {
                if size == 0 {
                    continue;
                }
                assert!((2..=8).contains(&size), "palett med {size} färger");
                let count = usize::from(size) * (1 + plane);
                assert!(rec.palette_colors[colors..colors + count].iter().all(|&c| u32::from(c) >> seq.bit_depth == 0), "färg över bitdjupet");
                colors += count;
            }
            for (plane, &size) in b.palette_size.iter().enumerate() {
                if size == 0 {
                    continue;
                }
                let (w, h) = color_map_size(b.mi_size, plane, seq.subsampling_x, seq.subsampling_y);
                assert!(rec.color_maps[maps..maps + w * h].iter().all(|&index| index < size), "färgkartan pekar utanför paletten");
                maps += w * h;
            }
            if b.motion_mode == LOCALWARP {
                assert!((1..=LEAST_SQUARES_SAMPLES_MAX).contains(&usize::from(b.num_samples)), "LOCALWARP utan prov");
                warp += usize::from(b.num_samples);
            }
            assert!(b.motion_mode <= LOCALWARP && b.compound_type <= COMPOUND_DISTANCE && b.wedge_index < 16 && b.wedge_sign < 2 && b.mask_type < 2);
            assert!(b.y_mode <= NEW_NEWMV && usize::from(b.uv_mode) < UV_INTRA_MODES_CFL_ALLOWED && b.filter_intra_mode < 5 && b.interintra_mode < 4);
            assert!(b.angle_delta.iter().all(|d| (-3..=3).contains(d)) && b.cfl_alpha.iter().all(|a| (-16..=16).contains(a)));
            let planes = if b.has(B_HAS_CHROMA) { 3 } else { 1 };
            for t in &rec.txs[txs..txs + usize::from(b.tx_count)] {
                assert!(t.plane() < planes && usize::from(t.tx_size) < TX_SIZES_ALL && t.tx_type() < 16, "omöjligt transformblock");
                let (sx, sy) = if t.plane() == 0 { (0, 0) } else { (usize::from(seq.subsampling_x), usize::from(seq.subsampling_y)) };
                assert!(usize::from(t.x4) < hdr.mi_cols >> sx && usize::from(t.y4) < hdr.mi_rows >> sy, "transformblock utanför bilden");
                let area = usize::from(TX_WIDTH[usize::from(t.tx_size)]).min(32) * usize::from(TX_HEIGHT[usize::from(t.tx_size)]).min(32);
                let eob = usize::from(t.eob);
                assert!(eob <= area && (eob == 0 || !b.has(B_SKIP)), "eob {eob} i ett transformblock med {area} platser");
                if eob > 0 {
                    let count = 1 + rec.coefs[coefs..].iter().position(|v| v.last()).expect("ingen sista koefficient");
                    let own = &rec.coefs[coefs..coefs + count];
                    assert!(count <= eob, "fler koefficienter än eob");
                    assert!(own.iter().all(|v| (-top..top).contains(&v.value()) && v.pos() < area), "koefficient utanför sitt område");
                    coefs += count;
                }
            }
            txs += usize::from(b.tx_count);
        }
        let used = (txs, coefs, colors, maps, warp);
        assert_eq!(used, (rec.txs.len(), rec.coefs.len(), rec.palette_colors.len(), rec.color_maps.len(), rec.warp.len()), "leden räcker inte precis");
    }
}

/// Rutnätet efter en ruta som gick att tolka: allt i rutan är skrivet och
/// inget värde pekar utanför en tabell.
fn check_grid(grids: &Grids, tile: usize) {
    let hdr = &grids.hdr;
    assert!(grids.delta_lf.iter().flatten().all(|&d| (-MAX_LOOP_FILTER..=MAX_LOOP_FILTER).contains(&i32::from(d))));
    let (tile_row, tile_col) = (tile / hdr.tile_cols, tile % hdr.tile_cols);
    for row in hdr.mi_row_starts[tile_row]..hdr.mi_row_starts[tile_row + 1].min(hdr.mi_rows) {
        for col in hdr.mi_col_starts[tile_col]..hdr.mi_col_starts[tile_col + 1].min(hdr.mi_cols) {
            let mi = grids.mi(row, col);
            assert!(usize::from(mi.mi_size) < BLOCK_SIZES && usize::from(mi.inter_tx_size) < TX_SIZES_ALL);
            assert!(usize::from(mi.segment_id()) < MAX_SEGMENTS && mi.palette_size(0).max(mi.palette_size(1)) <= 8);
            assert!((INTRA_FRAME..=ALTREF_FRAME).contains(&mi.ref_frame[0]) && (NONE..=ALTREF_FRAME).contains(&mi.ref_frame[1]));
            assert!(mi.y_mode <= NEW_NEWMV && (!mi.is_inter() || mi.interp_filter().iter().all(|&f| f < 4)));
            if mi.flags & MI_INTER == 0 {
                assert_eq!(mi.ref_frame, [INTRA_FRAME, NONE]);
                continue;
            }
            // Vektorerna som används håller sig inom det is_mv_valid tillåter
            // (5.11.26), och har bildens noggrannhet: hela bildpunkter med
            // force_integer_mv och med intrabc, annars kvartar om inte
            // allow_high_precision_mv är satt.
            let step = if hdr.force_integer_mv || mi.ref_frame[0] == INTRA_FRAME {
                8
            } else if hdr.allow_high_precision_mv {
                1
            } else {
                2
            };
            for list in 0..1 + usize::from(mi.ref_frame[1] > INTRA_FRAME) {
                for comp in mi.mv[list] {
                    assert!(i32::from(comp).abs() < 1 << 14, "vektor utanför det tillåtna: {:?}", mi.mv[list]);
                    assert!(i32::from(comp) % step == 0, "vektor med för fina steg: {:?} när steget är {step}", mi.mv[list]);
                }
            }
        }
    }
}

/// Räknar vad blocken i `rows` använde, så att proven med slumpat data kan
/// visa att de når alla delar av tolkningen.
fn reach(reached: &mut std::collections::BTreeMap<&'static str, usize>, rows: &[RowRec], hdr: &FrameHeader) {
    let mut mark = |name: &'static str, on: bool| *reached.entry(name).or_default() += usize::from(on);
    for rec in rows {
        let mut txs = rec.txs.iter();
        for b in &rec.blocks {
            let inter = b.has(B_INTER) && !b.has(B_INTRABC);
            let compound = inter && b.y_mode >= NEAREST_NEARESTMV;
            mark("block inom bilden", !b.has(B_INTER));
            mark("block mellan bilder", inter);
            mark("intrabc", b.has(B_INTRABC));
            mark("skip", b.has(B_SKIP));
            mark("förlustfritt block", b.has(B_LOSSLESS));
            mark("block utan krominans", !b.has(B_HAS_CHROMA) && hdr.seq.num_planes > 1);
            mark("palett i luma", b.palette_size[0] > 0);
            mark("palett i krominans", b.palette_size[1] > 0);
            mark("palett med åtta färger", b.palette_size.contains(&8));
            mark("filter intra", b.has(B_FILTER_INTRA));
            mark("cfl", !b.has(B_INTER) && b.has(B_HAS_CHROMA) && b.uv_mode == UV_CFL_PRED);
            mark("vinkel", !b.has(B_INTER) && b.angle_delta != [0, 0]);
            mark("newmv", inter && matches!(b.y_mode, NEWMV | NEW_NEWMV));
            mark("nearmv", inter && matches!(b.y_mode, NEARMV | NEAR_NEARMV));
            mark("globalmv", inter && matches!(b.y_mode, GLOBALMV | GLOBAL_GLOBALMV));
            mark("två referenser", compound);
            mark("compound wedge", compound && b.compound_type == COMPOUND_WEDGE);
            mark("compound diffwtd", compound && b.compound_type == COMPOUND_DIFFWTD);
            mark("compound distance", compound && b.compound_type == COMPOUND_DISTANCE);
            mark("compound average", compound && b.compound_type == COMPOUND_AVERAGE);
            mark("interintra", b.has(B_INTER_INTRA));
            mark("interintra wedge", b.has(B_WEDGE_INTER_INTRA));
            mark("obmc", b.motion_mode == OBMC);
            mark("localwarp", b.motion_mode == LOCALWARP);
            mark("block 128", usize::from(b.mi_size) >= usize::from(BLOCK_64X128));
            mark("block 4x4", b.mi_size == BLOCK_4X4);
            let max_tx = MAX_TX_SIZE_RECT[usize::from(b.mi_size)];
            for t in txs.by_ref().take(usize::from(b.tx_count)) {
                let smaller = t.plane() == 0 && !b.has(B_LOSSLESS) && t.tx_size != max_tx;
                mark("vald transformstorlek inom bilden", smaller && !b.has(B_INTER));
                mark("delad transform mellan bilder", smaller && b.has(B_INTER));
                mark("transformblock med koefficienter", t.eob > 0);
                mark("fler än 256 koefficienter", t.eob > 256);
                mark("transform 64", TX_WIDTH[usize::from(t.tx_size)].max(TX_HEIGHT[usize::from(t.tx_size)]) == 64);
                mark("transform 4:1", matches!(t.tx_size, TX_4X16 | TX_16X4 | TX_8X32 | TX_32X8 | TX_16X64 | TX_64X16));
                mark("IDTX", t.tx_type() == IDTX);
                mark("transform åt ett håll", t.tx_type() > IDTX);
                mark("annan transform än DCT", (1..IDTX).contains(&t.tx_type()));
                mark("koefficienter i krominans", t.plane() > 0 && t.eob > 0);
            }
        }
    }
}

/// Det som bara syns i rutnätet, efter en ruta som gick att tolka.
fn reach_grid(reached: &mut std::collections::BTreeMap<&'static str, usize>, grids: &Grids, tile: usize) {
    let hdr = &grids.hdr;
    let mut mark = |name: &'static str, on: bool| *reached.entry(name).or_default() += usize::from(on);
    let (tile_row, tile_col) = (tile / hdr.tile_cols, tile % hdr.tile_cols);
    for row in hdr.mi_row_starts[tile_row]..hdr.mi_row_starts[tile_row + 1].min(hdr.mi_rows) {
        for col in hdr.mi_col_starts[tile_col]..hdr.mi_col_starts[tile_col + 1].min(hdr.mi_cols) {
            let mi = grids.mi(row, col);
            let inter = mi.flags & MI_INTER != 0 && mi.ref_frame[0] > INTRA_FRAME;
            mark("olika filter åt de två hållen", inter && mi.interp_filter()[0] != mi.interp_filter()[1]);
            mark("vektor i hela bildpunkter mellan bilder", inter && hdr.force_integer_mv && mi.mv[0] != [0, 0]);
            mark("vektor i åttondelar", inter && mi.mv[0].iter().any(|&comp| comp & 1 != 0));
            mark("skip_mode", mi.flags & MI_SKIP_MODE != 0);
            mark("segment över noll", mi.segment_id() > 0);
        }
    }
    for delta_lf in &grids.delta_lf {
        mark("delta_lf", delta_lf[0] != 0);
        mark("delta_lf för flera filter", delta_lf[1..].iter().any(|&d| d != 0));
    }
    mark("cdef_idx över noll", grids.cdef.iter().any(|&idx| idx > 0));
    mark("loop restoration med Wiener", grids.lr.iter().flatten().any(|unit| unit.kind == RESTORE_WIENER));
    mark("loop restoration med self-guided", grids.lr.iter().flatten().any(|unit| unit.kind == RESTORE_SGRPROJ));
}

// ---------------------------------------------------------------------------
// Hjälp: en kodare som skriver det SymbolDecoder läser
// ---------------------------------------------------------------------------

/// Symbolavkodningen i 8.2.6 gjord baklänges. `low` är var i det möjliga
/// området vi står, med alla bitar kvar så att en minnessiffra kan vandra
/// hur långt upp som helst; strömmen är `low` med bitarna omvända.
struct Coder {
    /// Den högsta biten först.
    low: Vec<bool>,
    rng: u32,
}

impl Coder {
    fn new() -> Self {
        Self { low: vec![false; 15], rng: 0x8000 }
    }

    fn add(&mut self, mut value: u32) {
        let mut carry = false;
        for bit in self.low.iter_mut().rev() {
            if value == 0 && !carry {
                return;
            }
            let sum = u32::from(*bit) + (value & 1) + u32::from(carry);
            *bit = sum & 1 != 0;
            carry = sum > 1;
            value >>= 1;
        }
        assert!(value == 0 && !carry, "kodaren gick utanför sitt område");
    }

    /// En symbol ur en tabell så som de ligger i `Cdfs`. Tabellen ändras
    /// inte, så det här gäller bilder med disable_cdf_update.
    fn symbol(&mut self, cdf: &[u16], symbol: usize) {
        let n = cdf.len() - 1;
        assert!(symbol < n);
        let r = self.rng >> 8;
        let limit = |s: usize| ((r * ((32768 - u32::from(cdf[s])) >> 6)) >> 1) + 4 * (n - s - 1) as u32;
        let prev = if symbol == 0 { self.rng } else { limit(symbol - 1) };
        let cur = if symbol + 1 == n { 0 } else { limit(symbol) };
        assert!(cur < prev, "symbolen har ingen plats i tabellen");
        self.add(cur);
        let range = prev - cur;
        let bits = (range as u16).leading_zeros();
        self.rng = range << bits;
        self.low.extend(std::iter::repeat_n(false, bits as usize));
    }

    /// En bit med read_bool.
    fn bit(&mut self, bit: bool) {
        self.symbol(&[1 << 14, 1 << 15, 0], usize::from(bit));
    }

    fn bits(&mut self, bits: &[u8]) {
        for &bit in bits {
            self.bit(bit != 0);
        }
    }

    /// L(n)
    fn literal(&mut self, n: u32, value: u32) {
        for i in (0..n).rev() {
            self.bit((value >> i) & 1 != 0);
        }
    }

    /// Rutans data, avslutad som 8.2.4 kräver: där avkodaren står kommer en
    /// etta och sedan bara nollor. Avkodaren har då läst 15 bitar längre än
    /// den har förbrukat, och det närmaste talet uppåt som slutar så ligger
    /// alltid i området, som är minst 1 << 15 brett. Nollorna efter ettan
    /// behövs inte, så svaret är den kortaste rutan med de här symbolerna.
    fn finish(mut self) -> Vec<u8> {
        let tail = self.low[self.low.len() - 15..].iter().fold(0u32, |acc, &bit| acc << 1 | u32::from(bit));
        self.add((0x3fff + 0x8000 - tail) & 0x7fff);
        let mut bytes = vec![0u8; self.low.len().div_ceil(8)];
        for (i, &bit) in self.low.iter().enumerate() {
            if !bit {
                bytes[i / 8] |= 0x80 >> (i % 8);
            }
        }
        while bytes.last() == Some(&0) {
            bytes.pop();
        }
        bytes
    }
}

/// Bitarna i en golombkod för `x` (minst 1), som coeffs läser dem.
fn golomb(x: u32) -> Vec<u8> {
    let length = 32 - x.leading_zeros();
    let mut bits = vec![0; length as usize - 1];
    bits.push(1);
    bits.extend((0..length - 1).rev().map(|i| (x >> i & 1) as u8));
    bits
}

// ---------------------------------------------------------------------------
// Små funktioner mot standardens text
// ---------------------------------------------------------------------------

#[test]
fn tolkaren_kan_lamnas_till_en_annan_trad() {
    fn sendable<T: Send>() {}
    sendable::<TileParser<'static>>();
}

/// 5.11.9: varje skillnad ger ett eget segment under max, och skillnaden noll ger det förutsagda.
#[test]
fn neg_deinterleave_ger_varje_segment_en_gang() {
    for max in 1..=8 {
        for reference in 0..max {
            let mut seen = [false; 8];
            for diff in 0..max {
                let value = neg_deinterleave(diff, reference, max);
                assert!((0..max).contains(&value), "max {max} ref {reference} diff {diff} gav {value}");
                assert!(!std::mem::replace(&mut seen[value as usize], true), "max {max} ref {reference}: {value} två gånger");
            }
            assert_eq!(neg_deinterleave(0, reference, max), reference);
        }
    }
    // Räknat för hand ur 5.11.9.
    let mapped = |reference: i32| -> Vec<i32> { (0..8).map(|diff| neg_deinterleave(diff, reference, 8)).collect() };
    assert_eq!(mapped(0), [0, 1, 2, 3, 4, 5, 6, 7]);
    assert_eq!(mapped(3), [3, 4, 2, 5, 1, 6, 0, 7]);
    assert_eq!(mapped(6), [6, 7, 5, 4, 3, 2, 1, 0]);
    assert_eq!(mapped(7), [7, 6, 5, 4, 3, 2, 1, 0]);
}

/// CeilLog2 (4.7) och inverse_recenter (5.9.29). Båda är hjälp inne i
/// palette.rs och filt.rs, och behöver synas hit (`pub(super)`).
#[test]
fn ceil_log2_och_inverse_recenter() {
    use super::filt::inverse_recenter;
    use super::palette::ceil_log2;
    // 4.7: det minsta k med x <= 1 << k.
    let expected = [0, 0, 1, 2, 2, 3, 3, 3, 3, 4];
    for (x, &k) in expected.iter().enumerate() {
        assert_eq!(ceil_log2(x as u32), k, "CeilLog2({x})");
    }
    assert_eq!(ceil_log2(1 << 12), 12);
    assert_eq!(ceil_log2((1 << 12) + 1), 13);
    // 5.9.29
    assert_eq!(inverse_recenter(8, 0), 8);
    assert_eq!(inverse_recenter(8, 1), 7);
    assert_eq!(inverse_recenter(8, 2), 9);
    assert_eq!(inverse_recenter(8, 15), 0);
    assert_eq!(inverse_recenter(8, 16), 16);
    assert_eq!(inverse_recenter(8, 17), 17);
    assert_eq!(inverse_recenter(0, 5), 5);
    // Varje v under 2r + 1 ger ett eget värde i 0..=2r.
    for r in 0..20 {
        let mut seen = vec![false; 2 * r as usize + 1];
        for v in 0..=2 * r {
            assert!(!std::mem::replace(&mut seen[inverse_recenter(r, v) as usize], true));
        }
    }
}

/// get_scan (5.11.41): varje avsökning besöker varje plats en gång, och de
/// tre sorterna väljs som standarden säger.
#[test]
fn avsokningarna_ar_hela_och_ratt_valda() {
    for tx_size in 0..TX_SIZES_ALL as u8 {
        let area = usize::from(TX_WIDTH[usize::from(tx_size)]).min(32) * usize::from(TX_HEIGHT[usize::from(tx_size)]).min(32);
        for tx_type in 0..16 {
            let positions: Vec<usize> = match get_scan(tx_size, tx_type) {
                Scan::Short(scan) => scan.iter().map(|&pos| usize::from(pos)).collect(),
                Scan::Long(scan) => scan.iter().map(|&pos| usize::from(pos)).collect(),
            };
            assert_eq!(positions.len(), area, "storlek {tx_size} sort {tx_type}");
            let mut seen = vec![false; area];
            for pos in positions {
                assert!(!std::mem::replace(&mut seen[pos], true), "storlek {tx_size} sort {tx_type}: plats {pos} två gånger");
            }
        }
    }
    let scan = |tx_size: u8, tx_type: u8| -> Vec<i32> {
        let mut out = vec![-1; 16];
        let positions: Vec<usize> = match get_scan(tx_size, tx_type) {
            Scan::Short(scan) => scan.iter().map(|&pos| usize::from(pos)).collect(),
            Scan::Long(scan) => scan.iter().map(|&pos| usize::from(pos)).collect(),
        };
        for (c, &pos) in positions[..6].iter().enumerate() {
            out[pos] = c as i32;
        }
        out
    };
    // Default_Scan_4x4 börjar 0, 1, 4, 8, 5, 2. Mrow går rad för rad och Mcol kolumn för kolumn.
    assert_eq!(scan(TX_4X4, DCT_DCT), [0, 1, 5, -1, 2, 4, -1, -1, 3, -1, -1, -1, -1, -1, -1, -1]);
    assert_eq!(scan(TX_4X4, IDTX), scan(TX_4X4, DCT_DCT));
    assert_eq!(scan(TX_4X4, ADST_ADST), scan(TX_4X4, DCT_DCT));
    for tx_type in [V_DCT, V_ADST, V_FLIPADST] {
        assert_eq!(scan(TX_4X4, tx_type), [0, 1, 2, 3, 4, 5, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1]);
    }
    for tx_type in [H_DCT, H_ADST, H_FLIPADST] {
        assert_eq!(scan(TX_4X4, tx_type), [0, 4, -1, -1, 1, 5, -1, -1, 2, -1, -1, -1, 3, -1, -1, -1]);
    }
    // De med en sida på 64 läses som sin lägre del, med bara en avsökning.
    for tx_type in 0..16 {
        assert!(matches!(get_scan(TX_64X64, tx_type), Scan::Long(scan) if scan.len() == 1024));
        assert!(matches!(get_scan(TX_16X64, tx_type), Scan::Long(scan) if scan.len() == 512));
        assert!(matches!(get_scan(TX_64X16, tx_type), Scan::Long(scan) if scan.len() == 512));
    }
}

/// scatter lägger aldrig något utanför `out`, och bara till och med den märkta.
#[test]
fn scatter_haller_sig_inom_out() {
    let mut rng = Rng(0x5ca7_7e12);
    for _ in 0..2000 {
        let size = rng.below(1100);
        let count = 1 + rng.below(40);
        let mut coefs: Vec<Coef> = (0..count).map(|_| Coef::new(rng.below(1024), rng.below(1 << 20) as i32 - (1 << 19))).collect();
        let mut out = vec![0i32; size];
        assert_eq!(scatter(&coefs, &mut out), None, "ingen är märkt");
        let end = rng.below(count);
        coefs[end] = coefs[end].ending();
        let mut out = vec![0i32; size];
        let answer = scatter(&coefs, &mut out);
        let own = &coefs[..=end];
        let mut want = vec![0i32; size];
        if own.iter().all(|c| c.pos() < size) {
            own.iter().for_each(|c| want[c.pos()] = c.value());
            assert_eq!(answer, Some((end + 1, own.iter().map(|c| c.pos()).max().unwrap())));
            assert_eq!(out, want);
        } else {
            assert_eq!(answer, None);
        }
    }
    assert_eq!(scatter(&[], &mut [0; 16]), None);
    for value in [-(1 << 19), -1, 0, 1, (1 << 19) - 1] {
        for pos in [0, 1, 1023] {
            let coef = Coef::new(pos, value);
            assert_eq!((coef.pos(), coef.value(), coef.last()), (pos, value, false));
            assert_eq!((coef.ending().pos(), coef.ending().value(), coef.ending().last()), (pos, value, true));
        }
    }
}

/// blockWidth och blockHeight i palette_tokens (5.11.49).
#[test]
fn fargkartans_matt() {
    assert_eq!(color_map_size(BLOCK_8X8, 0, 1, 1), (8, 8));
    assert_eq!(color_map_size(BLOCK_8X8, 1, 1, 1), (4, 4));
    assert_eq!(color_map_size(BLOCK_8X8, 1, 1, 0), (4, 8));
    assert_eq!(color_map_size(BLOCK_8X8, 1, 0, 0), (8, 8));
    assert_eq!(color_map_size(BLOCK_64X64, 0, 1, 1), (64, 64));
    assert_eq!(color_map_size(BLOCK_64X64, 1, 1, 1), (32, 32));
    assert_eq!(color_map_size(BLOCK_16X64, 1, 1, 1), (8, 32));
    assert_eq!(color_map_size(BLOCK_32X8, 1, 1, 1), (16, 4));
    // Under fyra punkter läggs två till.
    assert_eq!(color_map_size(BLOCK_4X16, 1, 1, 1), (4, 8));
    assert_eq!(color_map_size(BLOCK_16X4, 1, 1, 1), (8, 4));
    assert_eq!(color_map_size(BLOCK_4X4, 1, 1, 1), (4, 4));
    assert_eq!(color_map_size(BLOCK_4X4, 0, 1, 1), (4, 4));
    // Omöjliga värden ger ändå ett mått som går att använda.
    for mi_size in [22u8, 100, 255] {
        for plane in [0, 1, 2, 9] {
            let (w, h) = color_map_size(mi_size, plane, 7, 9);
            assert!((1..=128).contains(&w) && (1..=128).contains(&h));
        }
    }
}

/// 7.12.3, steg 1, räknat för hand.
#[test]
fn omkvantiseringen_klipper_och_maskar() {
    let (max8, max10, max12) = ((1 << 15) - 1, (1 << 17) - 1, (1 << 19) - 1);
    assert_eq!(dequant(3, false, 100, 0, max8), 300);
    assert_eq!(dequant(3, true, 100, 0, max8), -300);
    // Klippningen: - ( 1 << ( 7 + BitDepth ) ) till ( 1 << ( 7 + BitDepth ) ) - 1.
    assert_eq!(dequant(1000, false, 1000, 0, max8), 32767);
    assert_eq!(dequant(1000, true, 1000, 0, max8), -32768);
    assert_eq!(dequant(1000, false, 1000, 0, max10), 131071);
    assert_eq!(dequant(1000, true, 1000, 0, max10), -131072);
    assert_eq!(dequant(1000, false, 1000, 0, max12), 524287);
    assert_eq!(dequant(1000, true, 1000, 0, max12), -524288);
    assert_eq!(dequant(1, false, 32767, 0, max8), 32767);
    assert_eq!(dequant(1, true, 32767, 0, max8), -32767);
    assert_eq!(dequant(1, true, 32768, 0, max8), -32768);
    // dq & 0xFFFFFF: 0x80001 * 32 = 0x1000020.
    assert_eq!(dequant(0x80000, false, 32, 0, max12), 0);
    assert_eq!(dequant(0x80001, false, 32, 0, max12), 32);
    assert_eq!(dequant(0x80001, true, 32, 0, max12), -32);
    // 12558 * 1336 = 16777488 = ( 1 << 24 ) + 272
    assert_eq!(dequant(12558, false, 1336, 0, max8), 272);
    // Det största som går: 0xFFFFF gånger den största vikten, Round2( 29247 * 255, 5 ) = 233062,
    // ryms inte i 32 bitar. 233062 = 16 * 14566 + 6, så produkten är 6 * ( 1 << 20 ) - 233062 efter masken.
    assert_eq!(dequant(0xf_ffff, false, 233_062, 0, 0xff_ffff), 6_058_394);
    assert_eq!(dequant(0xf_ffff, true, 233_062, 0, 0xff_ffff), -6_058_394);
    assert_eq!(dequant(0xf_ffff, false, 233_062, 0, max12), 524287);
    // dqDenom 2 och 4, med delningen mot noll.
    assert_eq!(dequant(7, false, 1, 1, max8), 3);
    assert_eq!(dequant(7, true, 1, 1, max8), -3);
    assert_eq!(dequant(7, false, 1, 2, max8), 1);
    assert_eq!(dequant(7, true, 1, 2, max8), -1);
    assert_eq!(dequant(0x80001, true, 32, 1, max12), -16);
    // Maskningen kommer före delningen: 0x80002 * 34 = 0x1100044, och 0x100044 / 4 = 262161.
    assert_eq!(dequant(0x80002, false, 34, 2, max12), 262_161);
    assert_eq!(dequant(0x80002, true, 34, 2, max12), -262_161);
    for tx_size in 0..TX_SIZES_ALL as u8 {
        let expected = match tx_size {
            TX_32X32 | TX_16X32 | TX_32X16 | TX_16X64 | TX_64X16 => 1,
            TX_64X64 | TX_32X64 | TX_64X32 => 2,
            _ => 0,
        };
        assert_eq!(dq_shift(tx_size), expected, "storlek {tx_size}");
    }
}

/// Kvantiseringsmatriserna: Round2( q * vikt, 5 ) och rätt vikt för platsen.
/// Vikterna är avlästa i standardens tabell Quantizer_Matrix. Valet av
/// matris ligger i `qm_weights` i coef.rs för att kunna prövas här.
#[test]
fn kvantiseringsmatrisen_mot_handraknat() {
    use super::coef::qm_weights;
    // Round2( q * vikt, AOM_QM_BITS )
    assert_eq!(weigh(100, 32), 100);
    assert_eq!(weigh(100, 43), 134);
    assert_eq!(weigh(104, 38), 124); // 123,5 avrundas uppåt
    assert_eq!(weigh(1, 15), 0);
    assert_eq!(weigh(1, 16), 1);
    assert_eq!(weigh(29247, 255), 233_062);
    // Nivå 0, luma, 4x4: första raden är 32, 43, 73, 97.
    let m = qm_weights(0, 0, usize::from(TX_4X4), DCT_DCT).unwrap();
    assert_eq!(m.len(), 16);
    assert_eq!(m[..5], [32, 43, 73, 97, 43]);
    assert_eq!(m[15], 200);
    // Nivå 0, luma, 8x8: tredje raden börjar 38, 40, 54 och sista platsen är 220.
    let m = qm_weights(0, 0, usize::from(TX_8X8), ADST_ADST).unwrap();
    assert_eq!(m.len(), 64);
    assert_eq!(m[16..19], [38, 40, 54]);
    assert_eq!(m[63], 220);
    // Andra nivåer och plan, på platser som är avlästa en och en.
    assert_eq!(qm_weights(0, 1, usize::from(TX_4X4), DCT_DCT).unwrap()[1], 46);
    assert_eq!(qm_weights(7, 0, usize::from(TX_8X8), DCT_DCT).unwrap()[63], 105);
    assert_eq!(qm_weights(3, 1, usize::from(TX_16X16), DCT_DCT).unwrap()[17], 31);
    assert_eq!(qm_weights(5, 0, usize::from(TX_4X16), DCT_DCT).unwrap()[63], 136);
    assert_eq!(qm_weights(14, 0, usize::from(TX_32X32), DCT_DCT).unwrap()[1023], 32);
    // De med en sida på 64 har samma matris som sin lägre del.
    assert_eq!(qm_weights(9, 1, usize::from(TX_64X16), DCT_DCT).unwrap()[40], 34);
    for level in 0..15 {
        for ptype in 0..2 {
            let same = |a: u8, b: u8| {
                assert_eq!(qm_weights(level, ptype, usize::from(a), DCT_DCT), qm_weights(level, ptype, usize::from(b), DCT_DCT));
            };
            same(TX_64X64, TX_32X32);
            same(TX_64X32, TX_32X32);
            same(TX_32X64, TX_32X32);
            same(TX_16X64, TX_16X32);
            same(TX_64X16, TX_32X16);
            // Varje storlek får precis så många vikter som den har platser.
            for tx in 0..TX_SIZES_ALL {
                let area = usize::from(TX_WIDTH[tx]).min(32) * usize::from(TX_HEIGHT[tx]).min(32);
                assert_eq!(qm_weights(level, ptype, tx, DCT_DCT).map(<[u8]>::len), Some(area), "nivå {level} storlek {tx}");
            }
        }
    }
    // Ingen matris: nivå 15, IDTX och transformerna åt ett håll.
    assert!(qm_weights(15, 0, usize::from(TX_8X8), DCT_DCT).is_none());
    for tx_type in IDTX..16 {
        assert!(qm_weights(0, 0, usize::from(TX_8X8), tx_type).is_none());
    }
    for tx_type in 0..IDTX {
        assert!(qm_weights(0, 0, usize::from(TX_8X8), tx_type).is_some());
    }
}

// ---------------------------------------------------------------------------
// Handgjorda rutor: varje symbol vald, svaret räknat för hand
// ---------------------------------------------------------------------------

/// En nyckelbild utan tabelluppdatering, så att varje symbol läses med
/// tabellernas startvärden.
fn still(seq: Seq, f: Frame) -> (Grids, Box<Cdfs>) {
    let hdr = Stream::new(seq).frame(&Frame { disable_cdf_update: true, ..f });
    let cdfs = Cdfs::new(hdr.base_q_idx);
    (Grids::new(&hdr), cdfs)
}

/// Den minsta rutan: 64x64 i gråskala, ett block utan koefficienter.
#[test]
fn en_handgjord_ruta_slutar_rent() {
    let (mut grids, cdfs) = still(Seq { mono: true, ..SEQ }, KEY);
    std::sync::Arc::make_mut(&mut grids.hdr).loop_filter_level = [20, 30, 0, 0];
    let mut c = Coder::new();
    c.symbol(&cdfs.partition_w64[0].table(), usize::from(PARTITION_NONE));
    c.symbol(&cdfs.skip[0].table(), 1);
    c.symbol(&cdfs.intra_frame_y_mode[0][0].table(), usize::from(DC_PRED));
    let data = c.finish();
    let parsed = grids.parse(0, &data);
    assert_eq!(parsed.error, None);
    assert!(parsed.clean, "slutet ska stämma: {data:02x?}");
    assert_eq!(parsed.rows.len(), 1);
    let rec = &parsed.rows[0];
    assert_eq!(rec.blocks.len(), 1);
    let b = &rec.blocks[0];
    assert_eq!((b.mi_row, b.mi_col, b.mi_size, b.y_mode, b.flags, b.tx_count), (0, 0, BLOCK_64X64, DC_PRED, B_SKIP, 1));
    // Transformblocket finns med fast det saknar koefficienter.
    assert_eq!(rec.txs, [TxRec::new(0, 0, 0, TX_64X64, DCT_DCT, 0)]);
    assert!(rec.coefs.is_empty() && rec.palette_colors.is_empty() && rec.color_maps.is_empty() && rec.warp.is_empty());
    check(&parsed.rows, &grids.hdr);
    check_grid(&grids, 0);
    for (row, col) in [(0, 0), (7, 9), (15, 15)] {
        let mi = grids.mi(row, col);
        // CompGroupIdxs och CompoundIdxs läses aldrig från block inom bilden, så de prövas inte.
        let flags = mi.flags & (MI_SKIP | MI_INTER | MI_SKIP_MODE);
        assert_eq!((mi.mi_size, mi.inter_tx_size, flags, mi.ref_frame, mi.y_mode), (BLOCK_64X64, TX_64X64, MI_SKIP, [INTRA_FRAME, NONE], DC_PRED));
        let rules = Rules::new(&level_params(&grids.hdr));
        assert_eq!(grids.tx[0][row * grids.cols + col], rules.cell(0, TX_64X64, None, rules.levels(&mi, [0; 4])));
        assert_ne!(grids.tx[0][row * grids.cols + col], Cell::default());
    }

    // Utfyllnad med nollor efter slutet är tillåten (8.2.4).
    let mut padded = data.clone();
    padded.extend([0, 0, 0]);
    let parsed = grids.parse(0, &padded);
    assert!(parsed.error.is_none() && parsed.clean);
    // Samma symboler men något annat efter dem: då stämmer inte slutet.
    let mut longer = data.clone();
    longer.push(0x01);
    let parsed = grids.parse(0, &longer);
    assert!(parsed.error.is_none() && !parsed.clean);
    padded.push(0x80);
    assert!(!grids.parse(0, &padded).clean);
    // Utan data finns ingen ruta.
    let parsed = grids.parse(0, &[]);
    assert_eq!(parsed.error, Some(Error::Invalid("rutans data tog slut")));
    assert!(!parsed.clean);
}

/// En handgjord ruta med skador: avklippt ger den aldrig ett rent slut, och
/// med en bit ändrad får det bli vad som helst utom panik.
fn damage(grids: &mut Grids, data: &[u8]) {
    let hdr = grids.hdr.clone();
    assert!(data.last().is_some_and(|&last| last != 0), "rutan ska vara den kortaste");
    for len in 0..data.len() {
        let parsed = grids.parse(0, &data[..len]);
        assert!(!parsed.clean, "{len} byte av {} slutade rent", data.len());
        check(&parsed.rows, &hdr);
    }
    for bit in 0..data.len() * 8 {
        let mut flipped = data.to_vec();
        flipped[bit / 8] ^= 0x80 >> (bit % 8);
        let parsed = grids.parse(0, &flipped);
        check(&parsed.rows, &hdr);
        if parsed.error.is_none() {
            check_grid(grids, 0);
        }
    }
}

/// Allt fram till koefficienterna i en bild om 8x8 i gråskala: ett block
/// och ett transformblock om 8x8 i luma.
fn block_8x8(c: &mut Coder, cdfs: &Cdfs, tx_type_symbol: usize) {
    // 64, 32 och 16 delas utan symbol eftersom de sticker ut ur bilden.
    c.symbol(&cdfs.partition_w8[0].table(), usize::from(PARTITION_NONE));
    c.symbol(&cdfs.skip[0].table(), 0);
    c.symbol(&cdfs.intra_frame_y_mode[0][0].table(), usize::from(DC_PRED));
    // all_zero: txSzCtx 1 för 8x8, och ctx 0 när transformblocket är hela blocket.
    c.symbol(&cdfs.txb_skip[1][0].table(), 0);
    // intra_tx_type: TX_SET_INTRA_1, Tx_Size_Sqr 8x8 och intraDir DC_PRED.
    // Tx_Type_Intra_Inv_Set1 börjar IDTX, DCT_DCT, V_DCT.
    c.symbol(&cdfs.intra_tx_type_set1[1][usize::from(DC_PRED)].table(), tx_type_symbol);
}

/// En enda koefficient på plats 0, så stor att den fortsätter med en golombkod.
fn dc_with_golomb(base_q_idx: u32, negative: bool, golomb_bits: &[u8]) -> Parsed {
    let (mut grids, cdfs) = still(Seq { width: 8, height: 8, mono: true, ..SEQ }, Frame { base_q_idx, ..KEY });
    let mut c = Coder::new();
    block_8x8(&mut c, &cdfs, 1);
    // eob_pt: 8x8 har eobMultisize 2, och ctx 0 för transformer åt två håll. Symbol 0 ger eob 1.
    c.symbol(&cdfs.eob_pt_64[0][0].table(), 0);
    // coeff_base_eob med ctx 0 för c == 0: symbol 2 ger nivå 3.
    c.symbol(&cdfs.coeff_base_eob[1][0][0].table(), 2);
    // coeff_br fyra gånger med 3, ctx 0 för plats 0 utan grannar: nivå 15.
    for _ in 0..4 {
        c.symbol(&cdfs.coeff_br[1][0][0].table(), 3);
    }
    c.symbol(&cdfs.dc_sign[0][0].table(), usize::from(negative));
    c.bits(golomb_bits);
    let parsed = grids.parse(0, &c.finish());
    check(&parsed.rows, &grids.hdr);
    parsed
}

/// Golombkoden i coeffs (5.11.39) och 7.12.3 efter den, mot handräknat.
/// Dc_Qlookup[ 0 ] är 8 för index 1 och 1336 för index 255.
#[test]
fn golombkoden_och_omkvantiseringen_i_en_handgjord_ruta() {
    let dc = |base_q_idx: u32, negative: bool, x: u32| -> i32 {
        let parsed = dc_with_golomb(base_q_idx, negative, &golomb(x));
        assert_eq!(parsed.error, None, "x = {x}");
        assert!(parsed.clean, "x = {x}");
        let rec = &parsed.rows[0];
        assert_eq!(rec.txs, [TxRec::new(0, 0, 0, TX_8X8, DCT_DCT, 1)]);
        assert_eq!(rec.coefs.len(), 1);
        rec.coefs[0].value()
    };
    // Nivån är x + 14, och koefficienten nivån gånger 8.
    assert_eq!(dc(1, false, 1), 15 * 8);
    assert_eq!(dc(1, true, 1), -15 * 8);
    assert_eq!(dc(1, false, 2), 16 * 8);
    assert_eq!(dc(1, false, 3), 17 * 8);
    assert_eq!(dc(1, true, 1000), -1014 * 8);
    // Klippningen för åtta bitar.
    assert_eq!(dc(1, false, 4081), 4095 * 8);
    assert_eq!(dc(1, false, 4082), 32767);
    assert_eq!(dc(1, true, 4082), -32768);
    assert_eq!(dc(1, true, 4083), -32768);
    // dq & 0xFFFFFF: 12558 * 1336 = ( 1 << 24 ) + 272.
    assert_eq!(dc(255, false, 12544), 272);
    assert_eq!(dc(255, true, 12544), -272);
    // Den längsta koden som får finnas har 20 bitar i sin längd. Med bara
    // ettor efter blir nivån 0xFFFFF + 14, och Quant & 0xFFFFF gör den till 13.
    assert_eq!(dc(1, false, 0xf_ffff), 13 * 8);
    assert_eq!(dc(1, true, 1 << 19), -32768);
    // En nolla till och koden är för lång (6.10.34).
    for zeros in [20, 21, 32, 100] {
        let parsed = dc_with_golomb(1, false, &vec![0; zeros]);
        assert_eq!(parsed.error, Some(Error::Invalid("för lång golombkod i en koefficient")));
        assert!(!parsed.clean && parsed.rows.is_empty());
    }
}

/// En koefficient på plats 16 i ett transformblock om 8x8 (rad 2, kolumn 0):
/// där är vikten 38 i Quantizer_Matrix[ 0 ][ 0 ]. Ac_Qlookup[ 0 ][ 96 ] är 104.
#[test]
fn kvantiseringsmatrisen_i_en_handgjord_ruta() {
    let run = |qm: Option<[u32; 3]>, tx_type_symbol: usize, negative: bool| -> (usize, i32, u8) {
        let (mut grids, cdfs) = still(Seq { width: 8, height: 8, mono: true, ..SEQ }, Frame { base_q_idx: 96, qm, ..KEY });
        let mut c = Coder::new();
        block_8x8(&mut c, &cdfs, tx_type_symbol);
        // eob_pt 3 ger eob 3, och eob_extra lägger till 1: eob 4. Default_Scan_8x8 börjar 0, 1, 8, 16.
        c.symbol(&cdfs.eob_pt_64[0][0].table(), 2);
        c.symbol(&cdfs.eob_extra[1][0][0].table(), 1);
        // c = 3, plats 16: coeff_base_eob med ctx 1 (c <= 64 / 8). Symbol 2 ger nivå 3.
        c.symbol(&cdfs.coeff_base_eob[1][0][1].table(), 2);
        // coeff_br: inga grannar, och platsen ligger utanför de två första raderna och kolumnerna: ctx 14.
        c.symbol(&cdfs.coeff_br[1][0][14].table(), 0);
        // c = 2, plats 8 (rad 1, kolumn 0): grannen två rader ner har nivå 3, så
        // mag är 3 och ctx ( 3 + 1 ) >> 1 plus Coeff_Base_Ctx_Offset[ TX_8X8 ][ 1 ][ 0 ] = 2 + 1.
        c.symbol(&cdfs.coeff_base[1][0][3].table(), 0);
        // c = 1, plats 1 (rad 0, kolumn 1): inga grannar, ctx 0 plus Coeff_Base_Ctx_Offset[ TX_8X8 ][ 0 ][ 1 ] = 1.
        c.symbol(&cdfs.coeff_base[1][0][1].table(), 0);
        // c = 0, plats 0: ctx 0.
        c.symbol(&cdfs.coeff_base[1][0][0].table(), 0);
        // sign_bit för den enda koefficienten som inte är noll.
        c.bit(negative);
        let data = c.finish();
        let parsed = grids.parse(0, &data);
        assert_eq!(parsed.error, None);
        assert!(parsed.clean);
        check(&parsed.rows, &grids.hdr);
        damage(&mut grids, &data);
        let rec = &parsed.rows[0];
        assert_eq!(rec.txs.len(), 1);
        assert_eq!((rec.txs[0].eob, rec.txs[0].tx_size), (4, TX_8X8));
        assert_eq!(rec.coefs.len(), 1);
        assert!(rec.coefs[0].last());
        (rec.coefs[0].pos(), rec.coefs[0].value(), rec.txs[0].tx_type())
    };
    // Utan matris: 3 * 104.
    assert_eq!(run(None, 1, false), (16, 312, DCT_DCT));
    // Med matris: q2 = Round2( 104 * 38, 5 ) = 124, och 3 * 124.
    assert_eq!(run(Some([0, 0, 0]), 1, false), (16, 372, DCT_DCT));
    assert_eq!(run(Some([0, 0, 0]), 1, true), (16, -372, DCT_DCT));
    assert_eq!(run(Some([0, 0, 0]), 4, false), (16, 372, ADST_ADST));
    // Nivå 15 är ingen matris, och IDTX får aldrig någon.
    assert_eq!(run(Some([15, 0, 0]), 1, false), (16, 312, DCT_DCT));
    assert_eq!(run(Some([0, 0, 0]), 0, false), (16, 312, IDTX));
}

/// read_lr_unit (5.11.58) med decode_signed_subexp_with_ref_bool, NS(n) och
/// inverse_recenter: tre enheter efter varandra, räknade för hand.
#[test]
fn loop_restoration_i_en_handgjord_ruta() {
    // lr_type 1 är RESTORE_SWITCHABLE, och enheterna blir 64 punkter breda.
    let seq = Seq { width: 192, mono: true, restoration: true, ..SEQ };
    let (mut grids, cdfs) = still(seq, Frame { lr_type: [1, 0, 0], ..KEY });
    assert_eq!(grids.lr_dims[0], (1, 3));
    let block = |c: &mut Coder, left: usize| {
        c.symbol(&cdfs.partition_w64[0].table(), usize::from(PARTITION_NONE));
        c.symbol(&cdfs.skip[left].table(), 1);
        c.symbol(&cdfs.intra_frame_y_mode[0][0].table(), usize::from(DC_PRED));
    };
    let mut c = Coder::new();

    // Första enheten: Wiener. Förra värdet är Wiener_Taps_Mid = 3, -7, 15.
    c.symbol(&cdfs.restoration_type.table(), usize::from(RESTORE_WIENER));
    // j = 0: området är -5..=10 (16 värden), k = 1 och r = 8. Två gånger
    // subexp_more_bools ger mk = 4, och 16 <= 4 + 3 * 4: NS( 12 ). L(3) = 7 är
    // minst m = 4, så en bit till: ( 7 << 1 ) - 4 + 1 = 11. v = 15 är udda:
    // 8 - 8 = 0, alltså det minsta värdet -5.
    c.bits(&[1, 1, 1, 1, 1, 1]);
    // j = 1: -23..=8 (32 värden), k = 2 och r = 16. Ingen mer bit: L(2) = 3,
    // udda: 16 - 2 = 14, alltså -9.
    c.bits(&[0, 1, 1]);
    // j = 2: -17..=46 (64 värden), k = 3 och r = 32. En mer bit ger mk = 8,
    // sedan L(3) = 5: v = 13, udda: 32 - 7 = 25, alltså 8.
    c.bits(&[1, 0, 1, 0, 1]);
    // Andra passet börjar om från Wiener_Taps_Mid.
    // j = 0: L(1) = 0 ger v = 0 och samma som förra: 3.
    c.bits(&[0, 0]);
    // j = 1: två mer bitar ger mk = 8 och 32 <= 8 + 3 * 8: NS( 24 ) med m = 8.
    // L(4) = 2 är mindre än m: v = 10, jämnt: 16 + 5 = 21, alltså -2.
    c.bits(&[1, 1, 0, 0, 1, 0]);
    // j = 2: två mer bitar ger mk = 16 och 64 <= 16 + 3 * 16: NS( 48 ) med
    // m = 16. L(5) = 31 och en bit till: 62 - 16 + 1 = 47. v = 63, udda:
    // 32 - 32 = 0, alltså det minsta värdet -17.
    c.bits(&[1, 1, 1, 1, 1, 1, 1, 1]);
    block(&mut c, 0);

    // Andra enheten: self-guided. lr_sgr_set = 14 har r0 = 2 och r1 = 0.
    c.symbol(&cdfs.restoration_type.table(), usize::from(RESTORE_SGRPROJ));
    c.literal(4, 14);
    // i = 0: -96..=31 (128 värden), k = 4, förra värdet -32 och r = 64. Två
    // mer bitar ger mk = 32 och 128 <= 32 + 3 * 32: NS( 96 ) med m = 32.
    // L(6) = 40 och en bit 0: 80 - 32 = 48. v = 80, jämnt: 64 + 40 = 104,
    // alltså 8. i = 1 läses inte: Clip3( -32, 95, 128 - 8 ) = 95.
    c.bits(&[1, 1, 1, 0, 1, 0, 0, 0, 0]);
    block(&mut c, 1);

    // Tredje enheten: Wiener igen, nu räknat från den första.
    c.symbol(&cdfs.restoration_type.table(), usize::from(RESTORE_WIENER));
    // j = 0: förra -5, r = 0. L(1) = 1: v = 1 är större än 2r: 1, alltså -4.
    c.bits(&[0, 1]);
    // j = 1: förra -9, r = 14. En mer bit ger mk = 4, sedan L(2) = 1: v = 5,
    // udda: 14 - 3 = 11, alltså -12.
    c.bits(&[1, 0, 0, 1]);
    // j = 2: förra 8, r = 25. L(3) = 0: samma som förra.
    c.bits(&[0, 0, 0, 0]);
    // Andra passet. j = 0: förra 3, r = 8. L(1) = 1: 8 - 1 = 7, alltså 2.
    c.bits(&[0, 1]);
    // j = 1: förra -2, r = 21, och 2r är större än 32: räknat från andra
    // hållet, 31 - inverse_recenter( 10, v ). L(2) = 2: 10 + 1 = 11 och
    // 31 - 11 = 20, alltså -3.
    c.bits(&[0, 1, 0]);
    // j = 2: förra -17, r = 0. En mer bit ger mk = 8, sedan L(3) = 7: v = 15,
    // alltså -2.
    c.bits(&[1, 0, 1, 1, 1]);
    block(&mut c, 1);

    let data = c.finish();
    let parsed = grids.parse(0, &data);
    assert_eq!(parsed.error, None);
    assert!(parsed.clean);
    assert_eq!(parsed.rows[0].blocks.len(), 3);
    check(&parsed.rows, &grids.hdr);
    assert_eq!(
        grids.lr[0],
        [
            LrUnit { kind: RESTORE_WIENER, wiener: [[-5, -9, 8], [3, -2, -17]], ..LrUnit::default() },
            LrUnit { kind: RESTORE_SGRPROJ, sgr_set: 14, sgr_xqd: [8, 95], ..LrUnit::default() },
            LrUnit { kind: RESTORE_WIENER, wiener: [[-4, -12, 8], [2, -3, -2]], ..LrUnit::default() },
        ]
    );
    damage(&mut grids, &data);
}

/// read_delta_lf (5.11.13) med delta_lf_multi, som ingen av kodarna i
/// tests/av1/rutor.rs använder: ett värde per filter, vart och ett med sin
/// tabell, och klippt till MAX_LOOP_FILTER.
#[test]
fn delta_lf_multi_i_en_handgjord_ruta() {
    let run = |seq: Seq, multi: bool, deltas: usize| -> [i8; 4] {
        let f = Frame { delta_q_res: Some(0), delta_lf: Some((1, multi)), ..KEY };
        let (mut grids, cdfs) = still(Seq { width: 8, height: 8, ..seq }, f);
        assert!(grids.hdr.delta_lf_present && grids.hdr.delta_lf_multi == multi);
        let mut c = Coder::new();
        c.symbol(&cdfs.partition_w8[0].table(), usize::from(PARTITION_NONE));
        c.symbol(&cdfs.skip[0].table(), 1);
        // delta_q_abs = 0
        c.symbol(&cdfs.delta_q.table(), 0);
        for i in 0..deltas {
            let cdf = &if multi { cdfs.delta_lf_multi[i] } else { cdfs.delta_lf }.table();
            match i {
                // 2, plus: 2 << delta_lf_res = 4
                0 => {
                    c.symbol(cdf, 2);
                    c.bit(false);
                }
                // DELTA_LF_SMALL: delta_lf_rem_bits = 2 ger n = 3, och
                // delta_lf_abs_bits = 5: 5 + 8 + 1 = 14, minus: -28
                1 => {
                    c.symbol(cdf, 3);
                    c.literal(3, 2);
                    c.literal(3, 5);
                    c.bit(true);
                }
                // 0: inget tecken läses
                2 => c.symbol(cdf, 0),
                // det största som går att skriva: 255 + 256 + 1 = 512, plus: klipps till 63
                _ => {
                    c.symbol(cdf, 3);
                    c.literal(3, 7);
                    c.literal(8, 255);
                    c.bit(false);
                }
            }
        }
        c.symbol(&cdfs.intra_frame_y_mode[0][0].table(), usize::from(DC_PRED));
        if !seq.mono {
            // uv_mode: 8x8 får använda CfL, och YMode är DC_PRED.
            c.symbol(&cdfs.uv_mode_cfl_allowed[usize::from(DC_PRED)].table(), usize::from(DC_PRED));
        }
        let data = c.finish();
        let parsed = grids.parse(0, &data);
        assert_eq!(parsed.error, None);
        assert!(parsed.clean);
        check_grid(&grids, 0);
        assert_eq!(grids.delta_lf.len(), 1);
        let delta_lf = grids.delta_lf[0];
        damage(&mut grids, &data);
        delta_lf
    };
    // Tre plan: FRAME_LF_COUNT värden. Ett plan: två färre. Utan multi: ett.
    assert_eq!(run(SEQ, true, 4), [4, -28, 0, 63]);
    assert_eq!(run(Seq { mono: true, ..SEQ }, true, 2), [4, -28, 0, 0]);
    assert_eq!(run(SEQ, false, 1), [4, 0, 0, 0]);
    assert_eq!(run(Seq { mono: true, ..SEQ }, false, 1), [4, 0, 0, 0]);
}

/// En bild som förutsäger från en nyckelbild, utan tabelluppdatering och
/// med tabellernas startvärden.
fn moving(seq: Seq, f: Frame) -> (Grids, Box<Cdfs>) {
    let mut stream = Stream::new(seq);
    stream.frame(&KEY);
    let hdr = stream.frame(&Frame { frame_type: INTER_FRAME, refresh: 0, disable_cdf_update: true, ..f });
    assert!(!hdr.frame_is_intra);
    let cdfs = Cdfs::new(hdr.base_q_idx);
    (Grids::new(&hdr), cdfs)
}

/// Två block om 8x4 i en bild som förutsäger från en annan: det övre med
/// NEWMV utan grannar, det undre med NEWMV räknat från det övre (7.10.2).
/// Vektorerna läses i hela bildpunkter (force_integer_mv), i kvartar och i
/// åttondelar, och filtret läses för båda hållen (enable_dual_filter).
/// Ingen av kodarna i tests/av1/rutor.rs ger hela bildpunkter eller två
/// filter i bilder som förutsäger från andra, så de prövas här.
#[test]
fn vektorer_och_tva_filter_i_en_handgjord_ruta() {
    let run = |integer: bool, hp: bool| -> [Mv; 2] {
        let seq = Seq { width: 8, height: 8, mono: true, dual_filter: true, ..SEQ };
        let f = Frame { screen_content: integer, force_integer_mv: integer, high_precision_mv: hp, interp: None, ..KEY };
        let (mut grids, cdfs) = moving(seq, f);
        let hdr = grids.hdr.clone();
        assert_eq!((hdr.force_integer_mv, hdr.allow_high_precision_mv), (integer, hp));
        assert!(hdr.seq.enable_dual_filter && hdr.interpolation_filter == SWITCHABLE);
        let mut c = Coder::new();
        // Delarna under en hel bildpunkt, när bilden har dem: mv_fr och mv_hp,
        // eller mv_class0_fr och mv_class0_hp.
        let fraction = |c: &mut Coder, fr_cdf: &[u16], fr: usize, hp_cdf: &[u16], hp_bit: usize| {
            if !integer {
                c.symbol(fr_cdf, fr);
            }
            if hp {
                c.symbol(hp_cdf, hp_bit);
            }
        };
        c.symbol(&cdfs.partition_w8[0].table(), usize::from(PARTITION_HORZ));

        // Övre blocket har inga grannar.
        c.symbol(&cdfs.skip[0].table(), 1);
        c.symbol(&cdfs.is_inter[0].table(), 1);
        // single_ref_p1: lika många grannar framåt som bakåt (inga) ger ctx 1. Bakåt.
        c.symbol(&cdfs.single_ref[1][0].table(), 1);
        // single_ref_p2, på samma sätt ctx 1: ALTREF_FRAME.
        c.symbol(&cdfs.single_ref[1][1].table(), 1);
        // Inga kandidater: NewMvContext är 0, och drl_mode läses inte.
        c.symbol(&cdfs.new_mv[0].table(), 0);
        c.symbol(&cdfs.mv_joint[0].table(), usize::from(MV_JOINT_HNZVNZ));
        // Lodrätt: minus, klass 4 med bitarna 0, 0, 0, 1 (d = 8):
        // CLASS0_SIZE << 6 = 128, plus ( d << 3 | mv_fr << 1 | mv_hp ) + 1.
        c.symbol(&cdfs.mv_sign[0][0].table(), 1);
        c.symbol(&cdfs.mv_class[0][0].table(), 4);
        for (i, bit) in [0, 0, 0, 1].into_iter().enumerate() {
            c.symbol(&cdfs.mv_bit[0][0][i].table(), bit);
        }
        fraction(&mut c, &cdfs.mv_fr[0][0].table(), 2, &cdfs.mv_hp[0][0].table(), 0);
        // Vågrätt: plus, MV_CLASS_0 med mv_class0_bit 1: ( 8 | mv_class0_fr << 1 | mv_class0_hp ) + 1.
        c.symbol(&cdfs.mv_sign[0][1].table(), 0);
        c.symbol(&cdfs.mv_class[0][1].table(), usize::from(MV_CLASS_0));
        c.symbol(&cdfs.mv_class0_bit[0][1].table(), 1);
        fraction(&mut c, &cdfs.mv_class0_fr[0][1][1].table(), 1, &cdfs.mv_class0_hp[0][1].table(), 0);
        // interp_filter: utan grannar är typen 3 åt båda hållen, så ctx är
        // 3 för dir 0 och 2 * 4 + 3 för dir 1.
        c.symbol(&cdfs.interp_filter[3].table(), usize::from(EIGHTTAP_SHARP));
        c.symbol(&cdfs.interp_filter[11].table(), usize::from(EIGHTTAP_SMOOTH));

        // Undre blocket: grannen ovanför har skip, förutsäger från en annan
        // bild och har ALTREF_FRAME.
        c.symbol(&cdfs.skip[1].table(), 1);
        c.symbol(&cdfs.is_inter[0].table(), 1);
        // single_ref_p1: en granne bakåt och ingen framåt ger ctx 0.
        c.symbol(&cdfs.single_ref[0][0].table(), 1);
        // single_ref_p2: ingen med BWDREF_FRAME eller ALTREF2_FRAME mot en med ALTREF_FRAME ger ctx 0.
        c.symbol(&cdfs.single_ref[0][1].table(), 1);
        // En kandidat, i raden ovanför, och den var NEWMV: CloseMatches är 1
        // och NewMvContext 3 - 1. NumMvFound är 1, så drl_mode läses inte.
        c.symbol(&cdfs.new_mv[2].table(), 0);
        c.symbol(&cdfs.mv_joint[0].table(), usize::from(MV_JOINT_HNZVZ));
        // Vågrätt: minus, klass 1 med biten 1: CLASS0_SIZE << 3 = 16, plus ( 8 | mv_fr << 1 | mv_hp ) + 1.
        c.symbol(&cdfs.mv_sign[0][1].table(), 1);
        c.symbol(&cdfs.mv_class[0][1].table(), 1);
        c.symbol(&cdfs.mv_bit[0][1][0].table(), 1);
        fraction(&mut c, &cdfs.mv_fr[0][1].table(), 0, &cdfs.mv_hp[0][1].table(), 1);
        // interp_filter: grannen ovanför har samma referens, så dess filter
        // är typen: ctx 2 för dir 0 och 2 * 4 + 1 för dir 1.
        c.symbol(&cdfs.interp_filter[2].table(), usize::from(EIGHTTAP));
        c.symbol(&cdfs.interp_filter[9].table(), usize::from(EIGHTTAP_SHARP));

        let data = c.finish();
        let parsed = grids.parse(0, &data);
        assert_eq!(parsed.error, None);
        assert!(parsed.clean, "slutet ska stämma med hela bildpunkter {integer} och åttondelar {hp}");
        check(&parsed.rows, &hdr);
        check_grid(&grids, 0);
        let rec = &parsed.rows[0];
        assert_eq!(rec.blocks.len(), 2);
        for (row, b) in rec.blocks.iter().enumerate() {
            assert_eq!((usize::from(b.mi_row), b.mi_col, b.mi_size, b.y_mode, b.flags), (row, 0, BLOCK_8X4, NEWMV, B_INTER | B_SKIP));
            assert_eq!((b.motion_mode, b.compound_type, b.tx_count), (SIMPLE, COMPOUND_AVERAGE, 1));
            let t = rec.txs[row];
            assert_eq!((t.plane(), t.x4, usize::from(t.y4), t.tx_size, t.eob), (0, 0, row, TX_8X4, 0));
        }
        let filters = [[EIGHTTAP_SHARP, EIGHTTAP_SMOOTH], [EIGHTTAP, EIGHTTAP_SHARP]];
        for (row, filter) in filters.into_iter().enumerate() {
            for col in 0..2 {
                let mi = grids.mi(row, col);
                assert_eq!((mi.ref_frame, mi.y_mode, mi.interp_filter()), ([ALTREF_FRAME, NONE], NEWMV, filter));
                assert_eq!(mi.flags & (MI_INTER | MI_SKIP | MI_SKIP_MODE), MI_INTER | MI_SKIP);
                assert_eq!(mi.mv[0], grids.mi(row, 0).mv[0]);
            }
        }
        let mvs = [grids.mi(0, 0).mv[0], grids.mi(1, 0).mv[0]];
        damage(&mut grids, &data);
        mvs
    };
    // Hela bildpunkter: mv_fr är 3 och mv_hp 1 utan att läsas.
    // Övre: -( 128 + ( 64 | 6 | 1 ) + 1 ) = -200 och ( 8 | 6 | 1 ) + 1 = 16.
    // Undre: kandidaten klipps lodrätt till -( MiRow * 32 ) - ( MV_BORDER + 4 * 8 ) = -192,
    // och vågrätt 16 - ( 16 + ( 8 | 6 | 1 ) + 1 ) = -16.
    assert_eq!(run(true, false), [[-200, 16], [-192, -16]]);
    // Kvartar: mv_hp är 1 utan att läsas.
    // Övre: -( 128 + ( 64 | 4 | 1 ) + 1 ) = -198 och ( 8 | 2 | 1 ) + 1 = 12.
    // Undre: 12 - ( 16 + ( 8 | 0 | 1 ) + 1 ) = -14.
    assert_eq!(run(false, false), [[-198, 12], [-192, -14]]);
    // Åttondelar: -( 128 + ( 64 | 4 | 0 ) + 1 ) = -197 och ( 8 | 2 | 0 ) + 1 = 11.
    // Undre: 11 - ( 16 + ( 8 | 0 | 1 ) + 1 ) = -15.
    assert_eq!(run(false, true), [[-197, 11], [-192, -15]]);
}

// ---------------------------------------------------------------------------
// Trasiga rutor
// ---------------------------------------------------------------------------

/// Slumpade värden i sekvenshuvudet: alla format och verktyg, små bilder
/// med alla sorters mått.
fn random_seq(rng: &mut Rng) -> Seq {
    let side = |rng: &mut Rng| -> u32 {
        // De största behövs för intrabc, som bara får peka minst 256 bildpunkter bakåt.
        let base = [1, 8, 16, 24, 40, 64, 72, 96, 128, 136, 200, 256, 328, 456][rng.below(14)];
        if rng.chance(3) { base + rng.below(8) as u32 } else { base }
    };
    Seq {
        width: side(rng),
        height: side(rng),
        profile: rng.below(3) as u32,
        high_bitdepth: rng.flag(),
        twelve_bit: rng.flag(),
        mono: rng.chance(6),
        sub_x: rng.flag(),
        sub_y: rng.flag(),
        sb128: rng.flag(),
        filter_intra: rng.flag(),
        interintra: rng.flag(),
        masked: rng.flag(),
        warped: rng.flag(),
        dual_filter: rng.flag(),
        order_hint: !rng.chance(4),
        jnt_comp: rng.flag(),
        ref_frame_mvs: rng.flag(),
        superres: rng.chance(3),
        cdef: rng.flag(),
        restoration: rng.flag(),
        separate_uv_delta_q: rng.flag(),
    }
}

/// Slumpade värden i ett bildhuvud, så att alla grenar i tolkningen går att
/// nå. Det som `base` bestämmer (sorten, referenserna, storleken) står kvar.
fn random_frame(rng: &mut Rng, seq: &Seq, base: Frame) -> Frame {
    let lossless = rng.chance(8);
    let base_q_idx = if lossless { 0 } else { 1 + rng.below(255) as u32 };
    let mut delta_q = [0; 5];
    if !lossless && rng.chance(3) {
        delta_q = std::array::from_fn(|_| rng.below(127) as i32 - 63);
    }
    let seg = (!rng.chance(3)).then(|| {
        let mut features = [[None; SEG_LVL_MAX]; MAX_SEGMENTS];
        for (segment, row) in features.iter_mut().enumerate() {
            for (feature, value) in row.iter_mut().enumerate() {
                if !rng.chance(5) {
                    continue;
                }
                *value = match feature {
                    // Segment 0 behåller bildens kvantiserare, så att bilden
                    // är förlustfri precis när base_q_idx är noll.
                    SEG_LVL_ALT_Q if lossless || segment == 0 => None,
                    // Ibland precis så att segmentet blir förlustfritt.
                    SEG_LVL_ALT_Q if rng.chance(3) => Some(-(base_q_idx as i32)),
                    SEG_LVL_ALT_Q => Some(rng.below(511) as i32 - 255),
                    SEG_LVL_REF_FRAME => Some(rng.below(8) as i32),
                    SEG_LVL_SKIP | SEG_LVL_GLOBALMV => Some(0),
                    _ => Some(rng.below(127) as i32 - 63),
                };
            }
        }
        Seg { update_map: rng.flag(), temporal_update: rng.flag(), update_data: lossless || !rng.chance(3), features }
    });
    Frame {
        disable_cdf_update: rng.chance(4),
        screen_content: rng.flag(),
        force_integer_mv: rng.flag(),
        primary_ref_frame: if base.primary_ref_frame == 7 { 7 } else { [7, 0, 3, 6][rng.below(4)] },
        superres: (base.size.is_none() && seq.superres && seq.width >= 32 && rng.flag()).then(|| rng.below(8) as u32),
        intrabc: rng.flag(),
        high_precision_mv: rng.flag(),
        interp: if rng.flag() { None } else { Some(rng.below(4) as u32) },
        motion_mode_switchable: rng.flag(),
        use_ref_frame_mvs: rng.flag(),
        disable_frame_end_update_cdf: rng.flag(),
        tile_cols_log2: rng.below(3) as u32,
        tile_rows_log2: rng.below(3) as u32,
        base_q_idx,
        delta_q,
        qm: rng.chance(3).then(|| std::array::from_fn(|_| rng.below(16) as u32)),
        seg,
        delta_q_res: (!lossless && rng.flag()).then(|| rng.below(4) as u32),
        delta_lf: rng.flag().then(|| (rng.below(4) as u32, rng.flag())),
        cdef_bits: rng.below(4) as u32,
        lr_type: std::array::from_fn(|_| rng.below(4) as u32),
        lr_shift: std::array::from_fn(|_| rng.flag()),
        tx_select: rng.flag(),
        reference_select: rng.flag(),
        skip_mode: rng.flag(),
        warped: rng.flag(),
        reduced_tx_set: rng.flag(),
        gm: std::array::from_fn(|_| if rng.chance(3) { rng.below(4) as u8 } else { IDENTITY }),
        gm_bits: rng.next(),
        ..base
    }
}

/// Data till en ruta: slump i olika former, av olika längd.
fn random_data(rng: &mut Rng, cells: usize) -> Vec<u8> {
    let scale = 1 + rng.below(3);
    let len = 1 + rng.below(8 + cells.min(4096) * scale);
    let mut data: Vec<u8> = (0..len).map(|_| rng.next() as u8).collect();
    match rng.below(10) {
        // Bara nollor ger alltid den första symbolen, bara ettor den sista.
        0 => data.fill(0x00),
        1 => data.fill(0xff),
        // Få olika byte: långa följder av samma symboler.
        2 => {
            for byte in &mut data {
                *byte = [0x00, 0xff, 0x55, 0x80][usize::from(*byte & 3)];
            }
        }
        // Slump först, sedan samma byte till slutet.
        3 | 4 => {
            let from = rng.below(len);
            let fill = [0x00, 0xff, rng.next() as u8][rng.below(3)];
            data[from..].fill(fill);
        }
        // Mest nollor, eller mest ettor.
        5 => {
            for byte in &mut data {
                *byte &= rng.next() as u8 & rng.next() as u8;
            }
        }
        6 => {
            for byte in &mut data {
                *byte |= rng.next() as u8 | rng.next() as u8;
            }
        }
        _ => {}
    }
    data
}

/// Det bilden ärver av andra bilder, med vad som helst i: segment över det
/// tillåtna och rörelsevektorer åt alla håll.
fn random_inheritance(rng: &mut Rng, grids: &mut Grids) {
    let hdr = grids.hdr.clone();
    grids.prev_segment_ids = (!rng.chance(3)).then(|| {
        let wild = rng.chance(4);
        (0..hdr.mi_rows * hdr.mi_cols).map(|_| if wild { rng.next() as u8 } else { rng.below(8) as u8 }).collect()
    });
    let wild = rng.chance(4);
    for mf in &mut grids.motion_field {
        let reach = if wild { 65536 } else { 512 };
        *mf = MfMv {
            mv: [(rng.below(reach) as i32 - reach as i32 / 2) as i16, (rng.below(reach) as i32 - reach as i32 / 2) as i16],
            ref_offset: if rng.chance(3) { 0 } else { rng.below(32) as u8 },
        };
    }
}

/// Slumpade rutor mot slumpade huvuden: nyckelbilder, bilder som förutsäger
/// från andra, bilder bara inom sig själva och bilder med annan storlek än
/// sina referenser. Tolkningen får aldrig ge panik, aldrig fastna, och det
/// den lämnar ifrån sig ska hänga ihop vad datat än var.
#[test]
fn slumpade_rutor_ger_aldrig_panik() {
    let started = Instant::now();
    let mut rng = Rng(0x0dd5_eed5_1234_5678);
    let (mut tiles, mut failed, mut whole, mut longest) = (0usize, 0usize, 0usize, Duration::ZERO);
    let mut reasons = std::collections::BTreeMap::<&'static str, usize>::new();
    let mut reached = std::collections::BTreeMap::<&'static str, usize>::new();
    let mut seen = [0usize; 8];
    for _ in 0..1500 {
        let seq = random_seq(&mut rng);
        let mut stream = Stream::new(seq);
        let (w, h) = (seq.width, seq.height);
        // En annan storlek än sekvensens: aldrig större än den, och inom det
        // dubbla av varandra så att bilderna får vara referenser åt varandra.
        let resized = |rng: &mut Rng| {
            let side = |rng: &mut Rng, side: u32| side.div_ceil(2) + rng.below((side / 2 + 1) as usize) as u32;
            (side(rng, w), side(rng, h))
        };
        // En nyckelbild på alla platser, sedan en bild som lägger sig på plats 1 till 3 med ett senare ordningstal.
        let key = Frame { order_hint: 1, size: rng.chance(4).then(|| resized(&mut rng)), ..KEY };
        let key = random_frame(&mut rng, &seq, key);
        let inter = Frame { frame_type: INTER_FRAME, primary_ref_frame: 0, ..KEY };
        let later = Frame { order_hint: 5, refresh: 0x0e, error_resilient: rng.chance(4), ..inter };
        let later = random_frame(&mut rng, &seq, later);
        // Mellan de två: referenser både framåt och bakåt.
        let between = Frame { order_hint: 3, refresh: 0x10, ref_idx: [0, 0, 0, 0, 1, 2, 3], error_resilient: rng.chance(6), ..inter };
        let between = random_frame(&mut rng, &seq, between);
        let intra_only = Frame { frame_type: INTRA_ONLY_FRAME, order_hint: 4, refresh: 0x20, ..KEY };
        let intra_only = random_frame(&mut rng, &seq, intra_only);
        // En annan storlek än referenserna.
        let scaled = Frame { order_hint: 6, refresh: 0x40, ref_idx: [0, 1, 2, 3, 0, 1, 2], size: Some(resized(&mut rng)), ..inter };
        let scaled = random_frame(&mut rng, &seq, scaled);
        for (kind, f) in [key, later, between, intra_only, scaled].iter().enumerate() {
            let hdr = stream.frame(f);
            seen[0] += usize::from(hdr.delta_lf_present && hdr.delta_lf_multi);
            seen[1] += usize::from(!hdr.frame_is_intra && hdr.seq.enable_dual_filter && hdr.interpolation_filter == SWITCHABLE);
            seen[2] += usize::from(!hdr.frame_is_intra && hdr.force_integer_mv);
            seen[3] += usize::from(hdr.segmentation_enabled && hdr.seg_id_pre_skip);
            seen[4] += usize::from(hdr.skip_mode_present);
            seen[5] += usize::from(hdr.allow_intrabc);
            seen[6] += usize::from(hdr.coded_lossless);
            seen[7] += usize::from(kind == 4 && hdr.frame_width != w as usize);
            let mut grids = Grids::new(&hdr);
            let cells = hdr.mi_rows * hdr.mi_cols;
            for round in 0..3 {
                random_inheritance(&mut rng, &mut grids);
                for tile in 0..hdr.tile_cols * hdr.tile_rows {
                    let data = random_data(&mut rng, cells);
                    let before = Instant::now();
                    let parsed = grids.parse(tile, &data);
                    longest = longest.max(before.elapsed());
                    check(&parsed.rows, &hdr);
                    reach(&mut reached, &parsed.rows, &hdr);
                    tiles += 1;
                    match parsed.error {
                        Some(Error::Invalid(what)) => {
                            failed += 1;
                            *reasons.entry(what).or_default() += 1;
                            assert!(!parsed.clean);
                        }
                        Some(other) => panic!("oväntat fel: {other}"),
                        None => {
                            whole += 1;
                            check_grid(&grids, tile);
                            reach_grid(&mut reached, &grids, tile);
                        }
                    }
                    // Samma data en gång till ger samma svar: inget hänger kvar mellan rutorna.
                    if round == 0 && tile == 0 {
                        let again = grids.parse(tile, &data);
                        assert_eq!((again.error, again.clean, again.rows.len()), (parsed.error, parsed.clean, parsed.rows.len()));
                        for (a, b) in again.rows.iter().zip(&parsed.rows) {
                            assert!(a.blocks == b.blocks && a.txs == b.txs && a.coefs == b.coefs && a.color_maps == b.color_maps);
                        }
                    }
                }
            }
        }
    }
    println!("{tiles} rutor: {failed} gav fel, {whole} gick att tolka till slutet; längsta tog {longest:?}");
    println!("fel: {reasons:?}");
    println!("nått: {reached:?}");
    let missed: Vec<_> = reached.iter().filter(|&(_, &count)| count == 0).map(|(&name, _)| name).collect();
    assert!(missed.is_empty(), "slumpat data når inte: {missed:?}");
    println!("huvuden med delta_lf_multi, dual filter, heltalsvektorer, segment före skip, skip_mode, intrabc, förlustfritt, annan storlek: {seen:?}");
    assert!(tiles >= 20_000, "för få rutor prövades: {tiles}");
    assert!(failed >= tiles / 20 && whole >= tiles / 20, "båda utfallen ska prövas: {failed} fel och {whole} hela av {tiles}");
    assert!(seen.iter().all(|&count| count >= 100), "huvudena prövar för lite: {seen:?}");
    println!("provet tog {:?}", started.elapsed());
    // En trasig ruta ska ge upp fort. Gränsen är vid så att en upptagen dator inte fäller provet.
    assert!(longest < Duration::from_secs(5), "en ruta tog {longest:?}");
}

/// Det som inte är strömmens fel utan anroparens: rutor som inte finns,
/// rutnät som är för små och data som saknas helt.
#[test]
fn omojliga_anrop_ger_fel_och_inte_panik() {
    let hdr = Stream::new(Seq { width: 200, height: 136, ..SEQ }).frame(&Frame { tile_cols_log2: 1, tile_rows_log2: 1, ..KEY });
    assert_eq!((hdr.tile_cols, hdr.tile_rows), (2, 2));
    let cdfs = Cdfs::new(hdr.base_q_idx);
    let (rows, cols) = (hdr.mi_rows.div_ceil(32) * 32, hdr.mi_cols.div_ceil(32) * 32);
    // Kör en ruta med rutnät av de mått som ges. Svarar med felet.
    type Dims = (usize, usize);
    let run = |tile_row: usize, tile_col: usize, mi_dims: Dims, tx_dims: Dims, cdef_dims: Dims, prev_dims: Option<Dims>, data: &[u8]| {
        let mut mi = MiGrid::new(mi_dims.0, mi_dims.1, Mi::default());
        let mut tx: [Vec<Cell>; 3] = std::array::from_fn(|_| vec![Cell::default(); tx_dims.0 * tx_dims.1]);
        let mut cdef = vec![-1i8; cdef_dims.0 * cdef_dims.1];
        let prev = prev_dims.map(|(r, c)| (vec![9u8; r * c], r, c));
        let [tx0, tx1, tx2] = &mut tx;
        let setup = TileSetup {
            hdr: &hdr,
            data,
            tile_row,
            tile_col,
            cdfs: &cdfs,
            mi: mi.view_mut(),
            lf_cells: [
                GridMut::from_slice(tx0, tx_dims.1, tx_dims.0, tx_dims.1),
                GridMut::from_slice(tx1, tx_dims.1, tx_dims.0, tx_dims.1),
                GridMut::from_slice(tx2, tx_dims.1, tx_dims.0, tx_dims.1),
            ],
            cdef_idx: GridMut::from_slice(&mut cdef, cdef_dims.1, cdef_dims.0, cdef_dims.1),
            lr_units: std::array::from_fn(|_| GridMut::from_slice(&mut [], 0, 0, 0)),
            prev_segment_ids: prev.as_ref().map(|(ids, r, c)| GridRef::from_slice(ids, *c, *r, *c)),
            motion_field: None,
        };
        let mut parser = TileParser::new(setup);
        let mut rec = RowRec::default();
        let mut result = Ok(());
        for _ in 0..parser.sb_rows().max(1) {
            result = parser.parse_sb_row(&mut rec);
            if result.is_err() {
                break;
            }
        }
        let clean = parser.finish().1;
        assert!(result.is_ok() || !clean);
        result
    };
    let full = ((rows, cols), (rows, cols), (rows >> 4, cols >> 4));
    let data = [0x5au8; 600];
    // Rätt mått: rutan går att börja på, vad datat än ger.
    let fine = run(1, 1, full.0, full.1, full.2, Some((hdr.mi_rows, hdr.mi_cols)), &data);
    assert!(!matches!(fine, Err(Error::Invalid("rutnäten räcker inte till bilden" | "rutan finns inte i bilden"))), "{fine:?}");
    // Rutor som inte finns.
    for (tile_row, tile_col) in [(2, 0), (0, 2), (7, 7), (usize::MAX, 0), (0, usize::MAX)] {
        assert_eq!(run(tile_row, tile_col, full.0, full.1, full.2, None, &data), Err(Error::Invalid("rutan finns inte i bilden")));
    }
    // Rutnät som är för små, ett i taget.
    let short = Err(Error::Invalid("rutnäten räcker inte till bilden"));
    assert_eq!(run(0, 0, (rows - 1, cols), full.1, full.2, None, &data), short);
    assert_eq!(run(0, 0, (rows, cols - 1), full.1, full.2, None, &data), short);
    assert_eq!(run(0, 0, (hdr.mi_rows, hdr.mi_cols), full.1, full.2, None, &data), short);
    assert_eq!(run(0, 0, (0, 0), full.1, full.2, None, &data), short);
    assert_eq!(run(0, 0, full.0, (rows >> 1, cols >> 1), full.2, None, &data), short);
    assert_eq!(run(0, 0, full.0, (0, 0), full.2, None, &data), short);
    assert_eq!(run(0, 0, full.0, full.1, ((rows >> 4) - 1, cols >> 4), None, &data), short);
    assert_eq!(run(0, 0, full.0, full.1, (0, 0), None, &data), short);
    assert_eq!(run(0, 0, full.0, full.1, full.2, Some((hdr.mi_rows - 1, hdr.mi_cols)), &data), short);
    assert_eq!(run(0, 0, full.0, full.1, full.2, Some((0, 0)), &data), short);
    // Inget data alls: bara nollor läses, och rutan tar slut direkt.
    assert_eq!(run(0, 0, full.0, full.1, full.2, None, &[]), Err(Error::Invalid("rutans data tog slut")));
    // Näten för loop restoration får vara tomma fast huvudet har filtret på.
    let seq = Seq { restoration: true, ..SEQ };
    let hdr = Stream::new(seq).frame(&Frame { lr_type: [2, 3, 1], ..KEY });
    assert!(hdr.frame_restoration_type.iter().all(|&kind| kind != RESTORE_NONE));
    let mut grids = Grids::new(&hdr);
    grids.lr = Default::default();
    grids.lr_dims = [(0, 0); 3];
    let mut rng = Rng(77);
    for _ in 0..50 {
        let data = random_data(&mut rng, 256);
        let parsed = grids.parse(0, &data);
        check(&parsed.rows, &hdr);
    }
}
