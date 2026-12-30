//! Streams that the tests build themselves, for what libx265 does not do:
//! PCM, tiles, dependent segments, long-term references, modified lists,
//! predicted picture sets, the tools in the format range extensions and
//! all block sizes. Each stream is generated at random from a seed, and
//! our pictures must be FFmpeg's.
use crate::kodare::{B, Coder, I, Layout, P, Pcm, Pic, Seq, Slice};
use crate::skrivare::{Writer, escape, nal};
use crate::tools::Random;

pub const TRAIL_N: u8 = 0;
pub const TRAIL_R: u8 = 1;
pub const RADL_N: u8 = 6;
pub const RADL_R: u8 = 7;
pub const RASL_N: u8 = 8;
pub const RASL_R: u8 = 9;
pub const BLA_W_LP: u8 = 16;
pub const BLA_W_RADL: u8 = 17;
pub const BLA_N_LP: u8 = 18;
pub const IDR_W_RADL: u8 = 19;
pub const IDR_N_LP: u8 = 20;
pub const CRA: u8 = 21;

/// What a stream may contain.
#[derive(Clone, Copy, Debug)]
pub struct Wish {
    /// Pictures that build on others.
    pub inter: bool,
    /// Several slices, tiles and wavefronts.
    pub parts: bool,
    /// Other chroma formats and depths, and the tools in the range extensions.
    pub range: bool,
    pub pictures: usize,
    /// Avoid what FFmpeg decodes wrong (see `prov`).
    pub safe: bool,
    /// Large pictures, which take time to decode: wide with few CTU rows
    /// or tall with many.
    pub large: bool,
}

/// A short-term picture set: distance in picture order and whether the picture
/// is used, the closest first.
#[derive(Clone, PartialEq, Debug, Default)]
pub struct Rps {
    pub negative: Vec<(i32, bool)>,
    pub positive: Vec<(i32, bool)>,
}

impl Rps {
    fn new(current: i32, short: &[(i32, bool)]) -> Self {
        let mut negative: Vec<(i32, bool)> = short.iter().filter(|s| s.0 < current).map(|s| (s.0 - current, s.1)).collect();
        let mut positive: Vec<(i32, bool)> = short.iter().filter(|s| s.0 > current).map(|s| (s.0 - current, s.1)).collect();
        negative.sort_by_key(|s| -s.0);
        positive.sort_by_key(|s| s.0);
        Self { negative, positive }
    }

    fn all(&self) -> Vec<(i32, bool)> {
        self.negative.iter().chain(&self.positive).copied().collect()
    }

    /// 7.3.7. `sets` is the sequence's sets before this one, and
    /// `own` says whether it is in the header of a slice.
    fn write(&self, w: &mut Writer, r: &mut Random, sets: &[Rps], own: bool, predict: bool) {
        if !sets.is_empty() {
            // Prediction from another set, when possible.
            let mut found = None;
            for _ in 0..if predict { 4 } else { 0 } {
                let back = if own { r.below(sets.len()) } else { 0 };
                let base: Vec<i32> = sets[sets.len() - 1 - back].all().iter().map(|s| s.0).chain([0]).collect();
                let wanted = self.all();
                let mut steps: Vec<i32> = wanted.iter().flat_map(|t| base.iter().map(move |b| t.0 - b)).filter(|&d| d != 0).collect();
                steps.retain(|&d| wanted.iter().all(|t| base.contains(&(t.0 - d))));
                if !steps.is_empty() {
                    let step = steps[r.below(steps.len())];
                    let flags: Vec<Option<bool>> = base.iter().map(|b| wanted.iter().find(|t| t.0 == b + step).map(|t| t.1)).collect();
                    found = Some((back, step, flags));
                    break;
                }
            }
            w.flag("inter_ref_pic_set_prediction_flag", found.is_some());
            if let Some((back, step, flags)) = found {
                if own {
                    w.ue("delta_idx_minus1", back as u32);
                }
                w.flag("delta_rps_sign", step < 0);
                w.ue("abs_delta_rps_minus1", step.unsigned_abs() - 1);
                for (j, flag) in flags.iter().enumerate() {
                    w.flag(&format!("used_by_curr_pic_flag[{j}]"), *flag == Some(true));
                    if *flag != Some(true) {
                        w.flag(&format!("use_delta_flag[{j}]"), flag.is_some());
                    }
                }
                return;
            }
        }
        w.ue("num_negative_pics", self.negative.len() as u32);
        w.ue("num_positive_pics", self.positive.len() as u32);
        for (list, name) in [(&self.negative, "s0"), (&self.positive, "s1")] {
            let mut previous = 0;
            for (i, &(delta, used)) in list.iter().enumerate() {
                w.ue(&format!("delta_poc_{name}_minus1[{i}]"), (delta - previous).unsigned_abs() - 1);
                w.flag(&format!("used_by_curr_pic_{name}_flag[{i}]"), used);
                previous = delta;
            }
        }
    }
}

#[derive(Debug)]
pub struct Sps {
    pub seq: Seq,
    pub vps_id: u32,
    pub id: u32,
    pub crop: Option<[u32; 4]>,
    pub log2_poc: u32,
    /// sps_max_dec_pic_buffering_minus1, sps_max_num_reorder_pics and
    /// sps_max_latency_increase_plus1.
    pub buffering: [u32; 3],
    /// 0 without lists, 1 with the standard's, 2 with its own.
    pub scaling: u32,
    pub sao: bool,
    pub pcm_loop_filter_disabled: bool,
    pub sets: Vec<Rps>,
    pub predict_sets: bool,
    /// lt_ref_pic_poc_lsb_sps and used_by_curr_pic_lt_sps_flag.
    pub long_term: Option<Vec<(u32, bool)>>,
    pub tmvp: bool,
    pub strong: bool,
    pub vui: bool,
    pub rotation: bool,
    pub smoothing_disabled: bool,
    pub high_precision: bool,
    /// Some PPS goes outside the profiles Main and Main 10: tiles that are
    /// smaller than they allow (A.4.2) or an extension. Then another
    /// profile is in the stream.
    pub beyond_main: bool,
    pub seed: u64,
}

impl Sps {
    fn random(r: &mut Random, wish: &Wish) -> Self {
        let chroma: u32 = if wish.range { [0, 1, 1, 2, 3][r.below(5)] } else { 1 };
        let depth: i64 = if wish.range { [8, 8, 9, 10, 12][r.below(5)] } else { [8, 8, 10][r.below(3)] };
        let log2_min_cb: i64 = [3, 3, 3, 4, 5][r.below(5)];
        let log2_ctb = r.range(log2_min_cb.max(4), 6);
        let (unit, ctb) = (1 << log2_min_cb, 1 << log2_ctb);
        let wide = wish.large && r.flag();
        let tall = wish.large && !wide;
        let columns = if wide { (8 * ctb / unit, (16 * ctb).min(1024) / unit) } else { (1, (4 * ctb).min(192) / unit) };
        let rows = if tall { (8 * ctb / unit, (12 * ctb).min(512) / unit) } else { (1, (3 * ctb).min(136) / unit) };
        let width = unit * r.range(columns.0, columns.1);
        let height = unit * r.range(rows.0, rows.1);
        // In 4:2:2 FFmpeg predicts the chroma blocks wrong from the neighbors when the
        // smallest transform blocks are larger than 4.
        let log2_min_tb = if wish.safe && chroma == 2 { 2 } else { r.range(2, (log2_min_cb - 1).min(5)) };
        let log2_max_tb = r.range(log2_min_tb, log2_ctb.min(5));
        let pcm = (r.below(5) < 2).then(|| {
            let log2_min = r.range(log2_min_cb.min(5), log2_ctb.min(5));
            let bits = [r.range(1, depth) as u32, r.range(1, depth) as u32];
            Pcm { bits, log2_min: log2_min as u32, log2_max: r.range(log2_min, log2_ctb.min(5)) as u32 }
        });
        let tool = |r: &mut Random| wish.range && r.below(5) < 2;
        let seq = Seq {
            chroma,
            width: width as u32,
            height: height as u32,
            depth: depth as u32,
            log2_min_cb: log2_min_cb as u32,
            log2_ctb: log2_ctb as u32,
            log2_min_tb: log2_min_tb as u32,
            log2_max_tb: log2_max_tb as u32,
            depth_inter: r.range(0, log2_ctb - log2_min_tb) as u32,
            depth_intra: r.range(0, log2_ctb - log2_min_tb) as u32,
            amp: r.flag(),
            pcm,
            ts_context: tool(r),
            implicit_rdpcm: tool(r),
            explicit_rdpcm: tool(r),
            rice: tool(r),
        };
        // The cropping is counted in chroma samples.
        let (sx, sy) = (if chroma == 1 || chroma == 2 { 2 } else { 1 }, if chroma == 1 { 2 } else { 1 });
        let crop = (r.below(3) == 0).then(|| {
            let (across, down) = ((seq.width / sx - 4) / 2, (seq.height / sy - 4) / 2);
            [r.below(4).min(across as usize), r.below(4).min(across as usize), r.below(4).min(down as usize), r.below(4).min(down as usize)].map(|v| v as u32)
        });
        Self {
            vps_id: r.below(16) as u32,
            id: r.below(16) as u32,
            crop,
            log2_poc: 4,
            buffering: [0; 3],
            scaling: [0, 0, 0, 1, 2, 2][r.below(6)],
            sao: r.flag(),
            pcm_loop_filter_disabled: r.flag(),
            sets: Vec::new(),
            predict_sets: r.flag(),
            long_term: None,
            tmvp: wish.inter && r.below(4) != 0,
            strong: r.flag(),
            vui: r.below(3) == 0,
            rotation: tool(r),
            smoothing_disabled: tool(r),
            // FFmpeg does not have high_precision_offsets_enabled_flag.
            high_precision: tool(r) && !wish.safe,
            beyond_main: false,
            seed: r.next(),
            seq,
        }
    }

    fn extension(&self) -> bool {
        let s = &self.seq;
        self.rotation || s.ts_context || s.implicit_rdpcm || s.explicit_rdpcm || self.smoothing_disabled || self.high_precision || s.rice
    }

    /// 7.3.3.
    fn profile_tier_level(&self, w: &mut Writer) {
        let s = &self.seq;
        let profile = if s.chroma != 1 || s.depth > 10 || self.extension() || self.beyond_main {
            4
        } else if s.depth > 8 {
            2
        } else {
            1
        };
        w.u("general_profile_space", 2, 0);
        w.flag("general_tier_flag", false);
        w.u("general_profile_idc", 5, profile);
        for j in 0..32 {
            w.flag(&format!("general_profile_compatibility_flag[{j}]"), j == profile || (profile == 1 && j == 2));
        }
        w.flag("general_progressive_source_flag", true);
        w.flag("general_interlaced_source_flag", false);
        w.flag("general_non_packed_constraint_flag", false);
        w.flag("general_frame_only_constraint_flag", true);
        if profile == 4 {
            // Main 4:4:4 12, which holds all formats and tools here.
            w.flag("general_max_12bit_constraint_flag", true);
            w.flag("general_max_10bit_constraint_flag", false);
            w.flag("general_max_8bit_constraint_flag", false);
            w.flag("general_max_422chroma_constraint_flag", false);
            w.flag("general_max_420chroma_constraint_flag", false);
            w.flag("general_max_monochrome_constraint_flag", false);
            w.flag("general_intra_constraint_flag", false);
            w.flag("general_one_picture_only_constraint_flag", false);
            w.flag("general_lower_bit_rate_constraint_flag", true);
            w.u("general_reserved_zero_34bits", 24, 0);
            w.u("general_reserved_zero_34bits", 10, 0);
        } else {
            // Flags for other profiles are here.
            w.u("general_reserved_zero_7bits", 7, 0);
            w.flag("general_one_picture_only_constraint_flag", false);
            w.u("general_reserved_zero_35bits", 24, 0);
            w.u("general_reserved_zero_35bits", 11, 0);
        }
        w.flag("general_inbld_flag", false);
        w.u("general_level_idc", 8, 123);
    }

    fn ordering(&self, w: &mut Writer, prefix: &str) {
        w.flag(&format!("{prefix}_sub_layer_ordering_info_present_flag"), true);
        w.ue(&format!("{prefix}_max_dec_pic_buffering_minus1[0]"), self.buffering[0]);
        w.ue(&format!("{prefix}_max_num_reorder_pics[0]"), self.buffering[1]);
        w.ue(&format!("{prefix}_max_latency_increase_plus1[0]"), self.buffering[2]);
    }

    /// 7.3.2.1.
    fn vps(&self) -> Writer {
        let mut w = Writer::new();
        let mut r = Random::round(self.seed, 1);
        w.u("vps_video_parameter_set_id", 4, u64::from(self.vps_id));
        w.flag("vps_base_layer_internal_flag", true);
        w.flag("vps_base_layer_available_flag", true);
        w.u("vps_max_layers_minus1", 6, 0);
        w.u("vps_max_sub_layers_minus1", 3, 0);
        w.flag("vps_temporal_id_nesting_flag", true);
        w.u("vps_reserved_0xffff_16bits", 16, 0xffff);
        self.profile_tier_level(&mut w);
        self.ordering(&mut w, "vps");
        w.u("vps_max_layer_id", 6, 0);
        w.ue("vps_num_layer_sets_minus1", 0);
        let timing = r.flag();
        w.flag("vps_timing_info_present_flag", timing);
        if timing {
            w.u("vps_num_units_in_tick", 32, 1001);
            w.u("vps_time_scale", 32, 30000);
            let proportional = r.flag();
            w.flag("vps_poc_proportional_to_timing_flag", proportional);
            if proportional {
                w.ue("vps_num_ticks_poc_diff_one_minus1", r.below(3) as u32);
            }
            w.ue("vps_num_hrd_parameters", 0);
        }
        w.flag("vps_extension_flag", false);
        w.trailing();
        w
    }

    /// 7.3.4.
    fn scaling_list_data(w: &mut Writer, r: &mut Random) {
        for size in 0..4 {
            for matrix in (0..6).step_by(if size == 3 { 3 } else { 1 }) {
                let coded = r.flag();
                w.flag(&format!("scaling_list_pred_mode_flag[{size}][{matrix}]"), coded);
                if !coded {
                    let most = if size == 3 { matrix / 3 } else { matrix };
                    w.ue(&format!("scaling_list_pred_matrix_id_delta[{size}][{matrix}]"), r.below(most + 1) as u32);
                    continue;
                }
                let wanted = |r: &mut Random| if r.below(4) == 0 { r.range(1, 255) } else { r.range(8, 40) } as i32;
                let mut next = 8;
                if size > 1 {
                    next = wanted(r);
                    w.se(&format!("scaling_list_dc_coef_minus8[{}][{matrix}]", size - 2), next - 8);
                }
                for _ in 0..64.min(1 << (4 + (size << 1))) {
                    let value = wanted(r);
                    w.se("scaling_list_delta_coef", (value - next + 128).rem_euclid(256) - 128);
                    next = value;
                }
            }
        }
    }

    /// E.2.1, without HRD.
    fn vui_parameters(&self, w: &mut Writer, r: &mut Random) {
        let aspect = r.flag();
        w.flag("aspect_ratio_info_present_flag", aspect);
        if aspect {
            let idc = [1, 2, 14, 255][r.below(4)];
            w.u("aspect_ratio_idc", 8, idc);
            if idc == 255 {
                // Not narrower than a quarter: FFmpeg complains when a
                // small picture then becomes zero pixels wide.
                let across = r.range(1, 300);
                w.u("sar_width", 16, across as u64);
                w.u("sar_height", 16, r.range((across + 3) / 4, across * 4) as u64);
            }
        }
        let overscan = r.flag();
        w.flag("overscan_info_present_flag", overscan);
        if overscan {
            w.flag("overscan_appropriate_flag", r.flag());
        }
        let signal = r.flag();
        w.flag("video_signal_type_present_flag", signal);
        if signal {
            w.u("video_format", 3, r.below(6) as u64);
            w.flag("video_full_range_flag", r.flag());
            let colours = r.flag();
            w.flag("colour_description_present_flag", colours);
            if colours {
                w.u("colour_primaries", 8, [1, 5, 6, 9, 12][r.below(5)]);
                w.u("transfer_characteristics", 8, [1, 6, 14, 16, 18][r.below(5)]);
                w.u("matrix_coeffs", 8, [1, 5, 6, 9][r.below(4)]);
            }
        }
        let location = self.seq.chroma == 1 && r.flag();
        w.flag("chroma_loc_info_present_flag", location);
        if location {
            w.ue("chroma_sample_loc_type_top_field", r.below(6) as u32);
            w.ue("chroma_sample_loc_type_bottom_field", r.below(6) as u32);
        }
        w.flag("neutral_chroma_indication_flag", r.flag());
        w.flag("field_seq_flag", false);
        w.flag("frame_field_info_present_flag", false);
        let window = r.below(4) == 0;
        w.flag("default_display_window_flag", window);
        if window {
            for side in ["left", "right", "top", "bottom"] {
                w.ue(&format!("def_disp_win_{side}_offset"), r.below(2) as u32);
            }
        }
        let timing = r.flag();
        w.flag("vui_timing_info_present_flag", timing);
        if timing {
            w.u("vui_num_units_in_tick", 32, 1);
            w.u("vui_time_scale", 32, [24, 25, 50, 60][r.below(4)]);
            let proportional = r.flag();
            w.flag("vui_poc_proportional_to_timing_flag", proportional);
            if proportional {
                w.ue("vui_num_ticks_poc_diff_one_minus1", r.below(3) as u32);
            }
            w.flag("vui_hrd_parameters_present_flag", false);
        }
        let restriction = r.flag();
        w.flag("bitstream_restriction_flag", restriction);
        if restriction {
            w.flag("tiles_fixed_structure_flag", false);
            w.flag("motion_vectors_over_pic_boundaries_flag", true);
            w.flag("restricted_ref_pic_lists_flag", false);
            w.ue("min_spatial_segmentation_idc", r.below(5) as u32);
            w.ue("max_bytes_per_pic_denom", r.below(17) as u32);
            w.ue("max_bits_per_min_cu_denom", r.below(17) as u32);
            w.ue("log2_max_mv_length_horizontal", 15);
            w.ue("log2_max_mv_length_vertical", 15);
        }
    }

    /// 7.3.2.2.
    fn write(&self) -> Writer {
        let (mut w, s) = (Writer::new(), &self.seq);
        let mut r = Random::round(self.seed, 2);
        w.u("sps_video_parameter_set_id", 4, u64::from(self.vps_id));
        w.u("sps_max_sub_layers_minus1", 3, 0);
        w.flag("sps_temporal_id_nesting_flag", true);
        self.profile_tier_level(&mut w);
        w.ue("sps_seq_parameter_set_id", self.id);
        w.ue("chroma_format_idc", s.chroma);
        if s.chroma == 3 {
            w.flag("separate_colour_plane_flag", false);
        }
        w.ue("pic_width_in_luma_samples", s.width);
        w.ue("pic_height_in_luma_samples", s.height);
        w.flag("conformance_window_flag", self.crop.is_some());
        if let Some(crop) = self.crop {
            for (side, value) in ["left", "right", "top", "bottom"].iter().zip(crop) {
                w.ue(&format!("conf_win_{side}_offset"), value);
            }
        }
        w.ue("bit_depth_luma_minus8", s.depth - 8);
        w.ue("bit_depth_chroma_minus8", s.depth - 8);
        w.ue("log2_max_pic_order_cnt_lsb_minus4", self.log2_poc - 4);
        self.ordering(&mut w, "sps");
        w.ue("log2_min_luma_coding_block_size_minus3", s.log2_min_cb - 3);
        w.ue("log2_diff_max_min_luma_coding_block_size", s.log2_ctb - s.log2_min_cb);
        w.ue("log2_min_luma_transform_block_size_minus2", s.log2_min_tb - 2);
        w.ue("log2_diff_max_min_luma_transform_block_size", s.log2_max_tb - s.log2_min_tb);
        w.ue("max_transform_hierarchy_depth_inter", s.depth_inter);
        w.ue("max_transform_hierarchy_depth_intra", s.depth_intra);
        w.flag("scaling_list_enabled_flag", self.scaling != 0);
        if self.scaling != 0 {
            w.flag("sps_scaling_list_data_present_flag", self.scaling == 2);
            if self.scaling == 2 {
                Self::scaling_list_data(&mut w, &mut r);
            }
        }
        w.flag("amp_enabled_flag", s.amp);
        w.flag("sample_adaptive_offset_enabled_flag", self.sao);
        w.flag("pcm_enabled_flag", s.pcm.is_some());
        if let Some(pcm) = &s.pcm {
            w.u("pcm_sample_bit_depth_luma_minus1", 4, u64::from(pcm.bits[0] - 1));
            w.u("pcm_sample_bit_depth_chroma_minus1", 4, u64::from(pcm.bits[1] - 1));
            w.ue("log2_min_pcm_luma_coding_block_size_minus3", pcm.log2_min - 3);
            w.ue("log2_diff_max_min_pcm_luma_coding_block_size", pcm.log2_max - pcm.log2_min);
            w.flag("pcm_loop_filter_disabled_flag", self.pcm_loop_filter_disabled);
        }
        w.ue("num_short_term_ref_pic_sets", self.sets.len() as u32);
        for (i, set) in self.sets.iter().enumerate() {
            set.write(&mut w, &mut r, &self.sets[..i], false, self.predict_sets);
        }
        w.flag("long_term_ref_pics_present_flag", self.long_term.is_some());
        if let Some(long_term) = &self.long_term {
            w.ue("num_long_term_ref_pics_sps", long_term.len() as u32);
            for (i, &(lsb, used)) in long_term.iter().enumerate() {
                w.u(&format!("lt_ref_pic_poc_lsb_sps[{i}]"), self.log2_poc, u64::from(lsb));
                w.flag(&format!("used_by_curr_pic_lt_sps_flag[{i}]"), used);
            }
        }
        w.flag("sps_temporal_mvp_enabled_flag", self.tmvp);
        w.flag("strong_intra_smoothing_enabled_flag", self.strong);
        w.flag("vui_parameters_present_flag", self.vui);
        if self.vui {
            self.vui_parameters(&mut w, &mut r);
        }
        w.flag("sps_extension_present_flag", self.extension());
        if self.extension() {
            w.flag("sps_range_extension_flag", true);
            w.flag("sps_multilayer_extension_flag", false);
            w.flag("sps_3d_extension_flag", false);
            w.flag("sps_scc_extension_flag", false);
            w.u("sps_extension_4bits", 4, 0);
            w.flag("transform_skip_rotation_enabled_flag", self.rotation);
            w.flag("transform_skip_context_enabled_flag", s.ts_context);
            w.flag("implicit_rdpcm_enabled_flag", s.implicit_rdpcm);
            w.flag("explicit_rdpcm_enabled_flag", s.explicit_rdpcm);
            w.flag("extended_precision_processing_flag", false);
            w.flag("intra_smoothing_disabled_flag", self.smoothing_disabled);
            w.flag("high_precision_offsets_enabled_flag", self.high_precision);
            w.flag("persistent_rice_adaptation_enabled_flag", s.rice);
            w.flag("cabac_bypass_alignment_enabled_flag", false);
        }
        w.trailing();
        w
    }
}

#[derive(Debug)]
pub struct Pps {
    pub pic: Pic,
    pub id: u32,
    pub output_flag: bool,
    pub extra_bits: u32,
    pub cabac_init: bool,
    pub default_refs: [u32; 2],
    pub init_qp: i32,
    pub constrained_intra: bool,
    pub chroma_offset: [i32; 2],
    pub slice_chroma_offsets: bool,
    pub weighted: [bool; 2],
    pub uniform: bool,
    pub across_tiles: bool,
    pub across_slices: bool,
    /// deblocking_filter_override_enabled_flag,
    /// pps_deblocking_filter_disabled_flag and the two steps.
    pub deblocking: Option<(bool, bool, i32, i32)>,
    pub scaling: bool,
    pub lists_modification: bool,
    pub parallel_merge: u32,
    pub header_extension: bool,
    pub offset_list: Vec<(i32, i32)>,
    pub sao_scale: [u32; 2],
    pub seed: u64,
}

impl Pps {
    fn random(r: &mut Random, wish: &Wish, sps: &Sps, id: u32) -> Self {
        let s = &sps.seq;
        let (w, h) = (s.width.div_ceil(1 << s.log2_ctb), s.height.div_ceil(1 << s.log2_ctb));
        // Tiles, wavefronts or both. With both FFmpeg decodes wrong.
        let layout = if wish.parts { r.below(if wish.safe { 3 } else { 4 }) } else { 0 };
        let (mut columns, mut rows, mut uniform) = (vec![w], vec![h], false);
        if layout % 2 == 1 && w * h > 1 {
            uniform = r.flag();
            loop {
                let (across, down) = (r.range(1, i64::from(w.min(4))) as u32, r.range(1, i64::from(h.min(3))) as u32);
                if across * down == 1 {
                    continue;
                }
                let mut sizes = |total: u32, count: u32| -> Vec<u32> {
                    if uniform {
                        return (0..count).map(|i| (i + 1) * total / count - i * total / count).collect();
                    }
                    let mut sizes = vec![1; count as usize];
                    for _ in count..total {
                        sizes[r.below(count as usize)] += 1;
                    }
                    sizes
                };
                columns = sizes(w, across);
                rows = sizes(h, down);
                break;
            }
        }
        // FFmpeg computes the sums in RDPCM in 16 bits. With skipped transform
        // the sum over a row stays within them when 2 * log2 + depth <= 15.
        let narrow = wish.safe && (s.implicit_rdpcm || s.explicit_rdpcm);
        let transform_skip = r.flag() && !(narrow && s.depth > 11);
        let most = s.log2_max_tb.min(15 - s.depth).min(if narrow { (15 - s.depth) / 2 } else { 5 }).max(2);
        // FFmpeg has lists of chroma steps but says itself that they are
        // untested, and the pictures differ from the standard's.
        let lists = wish.range && s.chroma != 0 && r.below(3) == 0 && !wish.safe;
        let pic = Pic {
            sign_hiding: r.flag(),
            transform_skip,
            log2_max_ts: if wish.range && r.flag() { r.range(2, i64::from(most)) as u32 } else { 2 },
            qp_delta_depth: r.flag().then(|| r.range(0, i64::from(s.log2_ctb - s.log2_min_cb)) as u32),
            // In lossless blocks FFmpeg does not rotate the residual, and
            // sums it along a direction that does not apply to the block.
            transquant_bypass: r.below(3) == 0 && !(wish.safe && (sps.rotation || s.implicit_rdpcm)),
            cross_component: wish.range && s.chroma == 3 && r.flag(),
            chroma_offset_depth: if lists { r.range(0, i64::from(s.log2_ctb - s.log2_min_cb)) as u32 } else { 0 },
            chroma_offsets: if lists { 1 + r.below(6) as u32 } else { 0 },
            columns,
            rows,
            wpp: layout >= 2,
            dependent: wish.parts && r.flag(),
        };
        // FFmpeg computes tC wrong for the chroma edges when QpY and the picture's
        // step together go above 57 (table 8-10 has no such limit).
        let limit = if wish.safe && s.chroma == 1 { 6 } else { 12 };
        let offset = |r: &mut Random| if r.below(3) == 0 { r.range(-12, 12).min(limit) as i32 } else { r.range(-2, 2) as i32 };
        let offset_list = (0..pic.chroma_offsets).map(|_| (r.range(-12, 12) as i32, r.range(-12, 12) as i32)).collect();
        let high = i64::from(s.depth.saturating_sub(10));
        Self {
            id,
            output_flag: r.below(5) == 0,
            extra_bits: [0, 0, 0, 1, 2, 7][r.below(6)],
            cabac_init: r.flag(),
            default_refs: [[1, 1, 2, 3, 6, 15][r.below(6)], [1, 1, 2, 3, 6, 15][r.below(6)]],
            init_qp: r.range(-(6 * (i64::from(s.depth) - 8)), 51) as i32,
            // FFmpeg sees the neighbors to the left as unusable when
            // the transform blocks are smaller than the smallest prediction blocks.
            constrained_intra: r.below(3) == 0 && !(wish.safe && s.log2_min_tb + 1 < s.log2_min_cb),
            chroma_offset: [offset(r), offset(r)],
            slice_chroma_offsets: r.flag() && s.chroma != 0,
            weighted: [r.flag(), r.flag()],
            uniform,
            across_tiles: r.flag(),
            across_slices: r.flag(),
            deblocking: (r.below(3) != 0).then(|| (r.flag(), r.below(4) == 0, r.range(-6, 6) as i32, r.range(-6, 6) as i32)),
            scaling: sps.scaling != 0 && r.below(3) == 0,
            lists_modification: r.flag(),
            parallel_merge: if r.flag() { 0 } else { r.range(0, i64::from(s.log2_ctb) - 2) as u32 },
            header_extension: r.below(5) == 0,
            offset_list,
            sao_scale: if wish.range { [r.range(0, high) as u32, r.range(0, high) as u32] } else { [0; 2] },
            seed: r.next(),
            pic,
        }
    }

    fn tiles(&self) -> bool {
        self.pic.columns.len() * self.pic.rows.len() > 1
    }

    fn extension(&self) -> bool {
        (self.pic.transform_skip && self.pic.log2_max_ts != 2) || self.pic.cross_component || self.pic.chroma_offsets != 0 || self.sao_scale != [0; 2]
    }

    /// 7.3.2.3.
    fn write(&self, sps: &Sps) -> Writer {
        let (mut w, p) = (Writer::new(), &self.pic);
        let mut r = Random::round(self.seed, 3);
        w.ue("pps_pic_parameter_set_id", self.id);
        w.ue("pps_seq_parameter_set_id", sps.id);
        w.flag("dependent_slice_segments_enabled_flag", p.dependent);
        w.flag("output_flag_present_flag", self.output_flag);
        w.u("num_extra_slice_header_bits", 3, u64::from(self.extra_bits));
        w.flag("sign_data_hiding_enabled_flag", p.sign_hiding);
        w.flag("cabac_init_present_flag", self.cabac_init);
        w.ue("num_ref_idx_l0_default_active_minus1", self.default_refs[0] - 1);
        w.ue("num_ref_idx_l1_default_active_minus1", self.default_refs[1] - 1);
        w.se("init_qp_minus26", self.init_qp - 26);
        w.flag("constrained_intra_pred_flag", self.constrained_intra);
        w.flag("transform_skip_enabled_flag", p.transform_skip);
        w.flag("cu_qp_delta_enabled_flag", p.qp_delta_depth.is_some());
        if let Some(depth) = p.qp_delta_depth {
            w.ue("diff_cu_qp_delta_depth", depth);
        }
        w.se("pps_cb_qp_offset", self.chroma_offset[0]);
        w.se("pps_cr_qp_offset", self.chroma_offset[1]);
        w.flag("pps_slice_chroma_qp_offsets_present_flag", self.slice_chroma_offsets);
        w.flag("weighted_pred_flag", self.weighted[0]);
        w.flag("weighted_bipred_flag", self.weighted[1]);
        w.flag("transquant_bypass_enabled_flag", p.transquant_bypass);
        w.flag("tiles_enabled_flag", self.tiles());
        w.flag("entropy_coding_sync_enabled_flag", p.wpp);
        if self.tiles() {
            w.ue("num_tile_columns_minus1", p.columns.len() as u32 - 1);
            w.ue("num_tile_rows_minus1", p.rows.len() as u32 - 1);
            w.flag("uniform_spacing_flag", self.uniform);
            if !self.uniform {
                for (i, width) in p.columns[..p.columns.len() - 1].iter().enumerate() {
                    w.ue(&format!("column_width_minus1[{i}]"), width - 1);
                }
                for (i, height) in p.rows[..p.rows.len() - 1].iter().enumerate() {
                    w.ue(&format!("row_height_minus1[{i}]"), height - 1);
                }
            }
            w.flag("loop_filter_across_tiles_enabled_flag", self.across_tiles);
        }
        w.flag("pps_loop_filter_across_slices_enabled_flag", self.across_slices);
        w.flag("deblocking_filter_control_present_flag", self.deblocking.is_some());
        if let Some((overridable, disabled, beta, tc)) = self.deblocking {
            w.flag("deblocking_filter_override_enabled_flag", overridable);
            w.flag("pps_deblocking_filter_disabled_flag", disabled);
            if !disabled {
                w.se("pps_beta_offset_div2", beta);
                w.se("pps_tc_offset_div2", tc);
            }
        }
        w.flag("pps_scaling_list_data_present_flag", self.scaling);
        if self.scaling {
            Sps::scaling_list_data(&mut w, &mut r);
        }
        w.flag("lists_modification_present_flag", self.lists_modification);
        w.ue("log2_parallel_merge_level_minus2", self.parallel_merge);
        w.flag("slice_segment_header_extension_present_flag", self.header_extension);
        w.flag("pps_extension_present_flag", self.extension());
        if self.extension() {
            w.flag("pps_range_extension_flag", true);
            w.flag("pps_multilayer_extension_flag", false);
            w.flag("pps_3d_extension_flag", false);
            w.flag("pps_scc_extension_flag", false);
            w.u("pps_extension_4bits", 4, 0);
            if p.transform_skip {
                w.ue("log2_max_transform_skip_block_size_minus2", p.log2_max_ts - 2);
            }
            w.flag("cross_component_prediction_enabled_flag", p.cross_component);
            w.flag("chroma_qp_offset_list_enabled_flag", p.chroma_offsets != 0);
            if p.chroma_offsets != 0 {
                w.ue("diff_cu_chroma_qp_offset_depth", p.chroma_offset_depth);
                w.ue("chroma_qp_offset_list_len_minus1", p.chroma_offsets - 1);
                for (i, &(cb, cr)) in self.offset_list.iter().enumerate() {
                    w.se(&format!("cb_qp_offset_list[{i}]"), cb);
                    w.se(&format!("cr_qp_offset_list[{i}]"), cr);
                }
            }
            w.ue("log2_sao_offset_scale_luma", self.sao_scale[0]);
            w.ue("log2_sao_offset_scale_chroma", self.sao_scale[1]);
        }
        w.trailing();
        w
    }
}

/// A picture in the plan, in decoding order.
#[derive(Clone, Debug, Default)]
pub struct Planned {
    pub kind: u8,
    pub poc: i32,
    /// A unit for the end of the sequence is before the picture.
    pub eos: bool,
    /// The picture resets the picture order (NoRaslOutputFlag).
    pub resets: bool,
    /// Short-term and long-term references: picture order and whether they are used.
    pub short: Vec<(i32, bool)>,
    pub long: Vec<(i32, bool)>,
    /// A RASL picture that decoders skip.
    pub skipped: bool,
}

#[derive(Clone, Debug)]
struct Held {
    poc: i32,
    long: bool,
    /// No longer exists for the decoder.
    phantom: bool,
    index: usize,
    kind: u8,
}

fn leading(kind: u8) -> bool {
    (RADL_N..=RASL_R).contains(&kind)
}

fn rasl(kind: u8) -> bool {
    kind == RASL_N || kind == RASL_R
}

fn irap(kind: u8) -> bool {
    (BLA_W_LP..=CRA).contains(&kind)
}

fn idr(kind: u8) -> bool {
    kind == IDR_W_RADL || kind == IDR_N_LP
}

/// Pictures that are not references for others in their layer.
fn disposable(kind: u8) -> bool {
    kind < 16 && kind % 2 == 0
}

/// Generates a random series of pictures that follow the rules in 7.4.2.2 and 8.3.2.
fn plan(r: &mut Random, wish: &Wish, long_term: bool) -> Vec<Planned> {
    let most = 1 + r.below(5);
    let mut out: Vec<Planned> = Vec::new();
    let mut held: Vec<Held> = Vec::new();
    let mut top = 0;
    // The latest picture one can start at, or zero after an end.
    let mut entry = 0;
    // Chooses what the picture keeps and uses of what remains.
    let choose = |r: &mut Random, held: &mut Vec<Held>, poc: i32, keep: &dyn Fn(&Held) -> bool, usable: &dyn Fn(&Held) -> bool| {
        held.retain(|h| keep(h) && r.below(100) < 88);
        while held.len() > most {
            held.remove(0);
        }
        let mut longs = held.iter().filter(|h| h.long).count();
        let (mut short, mut long) = (Vec::new(), Vec::new());
        for h in held.iter_mut() {
            if long_term && !h.long && !h.phantom && h.poc < poc && longs < 2 && r.below(100) < 20 {
                h.long = true;
                longs += 1;
            }
            let used = wish.inter && usable(h) && r.below(100) < 75;
            if h.long { long.push((h.poc, used)) } else { short.push((h.poc, used)) }
        }
        (short, long)
    };
    while out.len() < wish.pictures {
        let first = out.is_empty();
        let kind = match first {
            true => [IDR_W_RADL, IDR_N_LP, CRA][r.below(3)],
            false => [IDR_W_RADL, IDR_N_LP, CRA, CRA, CRA, BLA_W_LP, BLA_W_RADL, BLA_N_LP][r.below(8)],
        };
        let eos = !first && kind == CRA && r.below(3) == 0;
        let resets = first || eos || kind != CRA;
        let ahead = if kind == IDR_N_LP || kind == BLA_N_LP || !wish.inter { 0 } else { r.below(4) };
        let room = ahead as i32 * 2 + 1;
        // FFmpeg cannot take a new sequence that starts with BLA or CRA
        // having the same picture order as a picture in the previous one.
        let poc = match kind {
            IDR_W_RADL | IDR_N_LP => 0,
            _ if resets && (first || !wish.safe) => room + r.below(6) as i32,
            _ => top + room + r.below(3) as i32,
        };
        if idr(kind) {
            held.clear();
        } else if resets {
            // What existed is gone for the decoder, but may remain in the
            // picture's set, with a picture order below the leading ones.
            // The standard's decoder (HM) requires that what a later
            // picture mentions is not before the previous entry point, here too.
            let gone = if first { r.below(3) } else { held.iter().filter(|h| !h.long).count() };
            let floor = if eos { 0 } else { entry };
            let gone = if poc > floor { gone.min((poc - room - floor).max(0) as usize) } else { gone };
            held = (0..gone).map(|k| Held { poc: poc - room - 1 - k as i32, long: false, phantom: true, index: 0, kind: TRAIL_R }).collect();
        }
        let (short, long) = if idr(kind) { (Vec::new(), Vec::new()) } else { choose(r, &mut held, poc, &|_| true, &|_| false) };
        let start = out.len();
        entry = poc;
        out.push(Planned { kind, poc, eos, resets, short, long, skipped: false });
        held.push(Held { poc, long: false, phantom: false, index: start, kind });
        // Leading pictures: RASL before RADL in picture order, any order in the stream.
        let mut pocs: Vec<i32> = (poc - room + 1..poc).collect();
        while pocs.len() > ahead {
            pocs.remove(r.below(pocs.len()));
        }
        let skippable = if kind == CRA || kind == BLA_W_LP { r.below(ahead + 1) } else { 0 };
        let mut order: Vec<(i32, bool)> = pocs.iter().enumerate().map(|(i, &poc)| (poc, i < skippable)).collect();
        for i in (1..order.len()).rev() {
            order.swap(i, r.below(i + 1));
        }
        for (poc, is_rasl) in order {
            let kind = match (is_rasl, r.flag()) {
                (true, true) => RASL_R,
                (true, false) => RASL_N,
                (false, true) => RADL_R,
                (false, false) => RADL_N,
            };
            let usable = |h: &Held| is_rasl || (!h.phantom && h.index >= start && !rasl(h.kind));
            let (short, long) = choose(r, &mut held, poc, &|_| true, &usable);
            out.push(Planned { kind, poc, eos: false, resets: false, short, long, skipped: is_rasl && resets });
            if !disposable(kind) {
                held.push(Held { poc, long: false, phantom: false, index: out.len() - 1, kind });
            }
        }
        top = poc;
        // What follows, in small groups where the last picture comes first.
        'groups: for _ in 0..1 + r.below(4) {
            let size = if wish.inter { 1 + r.below(4) } else { 1 };
            let step = 1 + r.below(2) as i32;
            let mut pocs: Vec<i32> = (1..=size as i32).map(|k| top + k * step).collect();
            top = *pocs.last().unwrap();
            pocs.rotate_right(1);
            for i in (2..pocs.len()).rev() {
                pocs.swap(i, 1 + r.below(i));
            }
            for (n, &poc) in pocs.iter().enumerate() {
                let kind = if n == 0 || r.flag() { TRAIL_R } else { TRAIL_N };
                let keep = |h: &Held| h.index >= start && !h.phantom && !leading(h.kind);
                let (short, long) = choose(r, &mut held, poc, &keep, &|_| true);
                out.push(Planned { kind, poc, eos: false, resets: false, short, long, skipped: false });
                if kind == TRAIL_R {
                    held.push(Held { poc, long: false, phantom: false, index: out.len() - 1, kind });
                }
                if out.len() >= wish.pictures {
                    break 'groups;
                }
            }
        }
    }
    out
}

/// What the tests know about a slice segment without asking a decoder.
#[derive(Clone, Debug)]
pub struct Truth {
    /// The picture's place in the plan.
    pub picture: usize,
    pub poc: i32,
    pub address: u32,
    pub dependent: bool,
    pub kind: u8,
    pub qp: i32,
    /// The lengths of the substreams in bytes, all except the last.
    pub entries: Vec<u32>,
    /// The length of the header in bits, without the NAL unit's header and emulation prevention bytes.
    pub header_bits: usize,
    /// Where the slice data starts in the NAL unit, with header and emulation prevention bytes.
    pub data: usize,
}

/// Name, value and position of each field in a NAL unit.
pub type Fields = Vec<(String, i64, usize)>;

pub struct Generated {
    pub stream: Vec<u8>,
    pub summary: String,
    /// All choices in the parameters, for debugging.
    pub details: String,
    pub plan: Vec<Planned>,
    pub slices: Vec<Truth>,
    /// The fields in each NAL unit, in the order of the stream.
    pub fields: Vec<(u8, Fields)>,
}

/// What is the same in all slices in a picture.
struct Shared {
    pps: usize,
    output: bool,
    no_output_of_prior: bool,
    /// Coded as an index into the sequence, or in the header (with prediction).
    set: Result<usize, bool>,
    /// lt_idx_sps or none, picture order, used, and number of cycles when
    /// delta_poc_msb_present_flag is set.
    long: Vec<(Option<usize>, i32, bool, Option<u32>)>,
    tmvp: bool,
    collocated: Option<i32>,
    /// slice_loop_filter_across_slices_enabled_flag when all slices must have the same.
    across: bool,
}

struct Builder {
    r: Random,
    wish: Wish,
    sps: Sps,
    pps: Vec<Pps>,
    coder: Coder,
    /// Picture order of the pictures since the latest reset.
    seen: Vec<i32>,
    /// No earlier picture may give motion vectors to later pictures.
    barrier: usize,
    units: Vec<(Vec<u8>, Fields)>,
    slices: Vec<Truth>,
}

fn bits_for(count: usize) -> u32 {
    count.next_power_of_two().trailing_zeros()
}

impl Builder {
    fn picture(&mut self, plan: &[Planned], n: usize) {
        let p = &plan[n];
        let max_lsb = 1 << self.sps.log2_poc;
        if p.resets {
            self.seen.clear();
            self.barrier = n;
        }
        self.seen.push(p.poc);
        let pps_index = self.r.below(self.pps.len());
        // Long-term references: from the sequence's list when they are there.
        let mut long: Vec<(Option<usize>, i32, bool, Option<u32>)> = Vec::new();
        for &(poc, used) in &p.long {
            let lsb = poc.rem_euclid(max_lsb);
            let listed = self.sps.long_term.as_ref().and_then(|list| list.iter().position(|&l| l == (lsb as u32, used)));
            let unclear = self.seen.iter().any(|&other| other != poc && other.rem_euclid(max_lsb) == lsb);
            let cycles = ((p.poc - p.poc.rem_euclid(max_lsb)) - (poc - lsb)) / max_lsb;
            assert!(cycles >= 0);
            long.push((listed.filter(|_| self.r.flag()), poc, used, (unclear || self.r.below(4) == 0).then_some(cycles as u32)));
        }
        // First those from the sequence, and in each group with a growing number of cycles.
        long.sort_by_key(|l| (l.0.is_none(), l.3.unwrap_or(0)));
        let rps = Rps::new(p.poc, &p.short);
        let listed = self.sps.sets.iter().position(|set| *set == rps);
        let used: Vec<i32> = p.short.iter().chain(&p.long).filter(|s| s.1).map(|s| s.0).collect();
        let index_of = |poc: i32| plan[..n].iter().rposition(|other| other.poc == poc);
        let candidates: Vec<i32> = used.iter().copied().filter(|&poc| index_of(poc).is_none_or(|i| i >= self.barrier)).collect();
        let tmvp = self.sps.tmvp && !idr(p.kind) && !candidates.is_empty() && self.r.below(4) != 0;
        if !tmvp {
            self.barrier = n;
        }
        let shared = Shared {
            pps: pps_index,
            output: self.r.below(8) != 0,
            no_output_of_prior: irap(p.kind) && self.r.below(6) == 0,
            set: match listed {
                Some(index) if self.r.below(4) != 0 => Ok(index),
                _ => Err(self.r.flag()),
            },
            long,
            tmvp,
            collocated: tmvp.then(|| candidates[self.r.below(candidates.len())]),
            across: self.r.flag(),
        };
        let pps = &self.pps[pps_index];
        self.coder.picture(&pps.pic);
        let layout = Layout::new(&self.sps.seq, &pps.pic);
        let total = layout.w * layout.h;
        // Splits the picture into segments, as 6.3.1 and 7.4.7.1 allow.
        let eager = [0, 0, 5, 20, 60][self.r.below(5)];
        let mut segments: Vec<(usize, usize, bool)> = Vec::new();
        let (mut begin, mut dependent) = (0, false);
        // Whether the segment and the slice started first in a tile and on a
        // row, and whether they have crossed a boundary between tiles.
        let (mut segment_start, mut slice_start) = ((true, true), (true, true));
        let (mut segment_crossed, mut slice_crossed) = (false, false);
        for ts in 0..total {
            if ts + 1 == total {
                segments.push((begin, total, dependent));
                break;
            }
            let tile_end = layout.tile[ts + 1] != layout.tile[ts];
            let row_end = layout.ts_to_rs[ts + 1] % layout.w == 0 || layout.ts_to_rs[ts + 1] != layout.ts_to_rs[ts] + 1;
            let forced = (tile_end && !segment_start.0) || (pps.pic.wpp && row_end && !segment_start.1);
            let allowed = (tile_end || !segment_crossed) && (tile_end || !slice_crossed || pps.pic.dependent);
            if forced || (self.wish.parts && allowed && self.r.below(100) < eager) {
                segments.push((begin, ts + 1, dependent));
                begin = ts + 1;
                let fresh = (tile_end && !slice_start.0) || (pps.pic.wpp && row_end && !slice_start.1) || !pps.pic.dependent;
                let bound = !tile_end && slice_crossed;
                assert!(!(fresh && bound));
                dependent = !fresh && (bound || self.r.flag());
                segment_start = (tile_end, row_end);
                segment_crossed = false;
                if dependent {
                    slice_crossed |= tile_end;
                } else {
                    slice_start = segment_start;
                    slice_crossed = false;
                }
            } else if tile_end {
                segment_crossed = true;
                slice_crossed = true;
            }
        }
        let mut slice = Slice::default();
        let mut header = Writer::new();
        for (i, &(first, last, dependent)) in segments.iter().enumerate() {
            let address = layout.ts_to_rs[first] as u32;
            if !dependent {
                (slice, header) = self.slice(plan, n, &shared, address);
            }
            let parts = self.coder.segment(&slice, first, last, dependent);
            let pps = &self.pps[pps_index];
            let mut w = Writer::new();
            w.flag("first_slice_segment_in_pic_flag", i == 0);
            if irap(p.kind) {
                w.flag("no_output_of_prior_pics_flag", shared.no_output_of_prior);
            }
            w.ue("slice_pic_parameter_set_id", pps.id);
            if i != 0 {
                if pps.pic.dependent {
                    w.flag("dependent_slice_segment_flag", dependent);
                }
                w.u("slice_segment_address", bits_for(total), u64::from(address));
            }
            if !dependent {
                let base = w.len();
                for &(value, count) in &header.pieces() {
                    w.put(value, count);
                }
                w.fields.extend(header.fields.iter().map(|(name, value, at)| (name.clone(), *value, at + base)));
            }
            let sizes: Vec<u32> = parts.iter().map(|part| escape(part).len() as u32).collect();
            if pps.tiles() || pps.pic.wpp {
                w.ue("num_entry_point_offsets", parts.len() as u32 - 1);
                if parts.len() > 1 {
                    let needed = 32 - (sizes[..sizes.len() - 1].iter().max().unwrap() - 1).leading_zeros();
                    let length = (needed.max(1) + self.r.below(3) as u32).min(32);
                    w.ue("offset_len_minus1", length - 1);
                    for (k, size) in sizes[..sizes.len() - 1].iter().enumerate() {
                        w.u(&format!("entry_point_offset_minus1[{k}]"), length, u64::from(size - 1));
                    }
                }
            }
            if pps.header_extension {
                let length = self.r.below(4) as u32;
                w.ue("slice_segment_header_extension_length", length);
                for k in 0..length {
                    w.u(&format!("slice_segment_header_extension_data_byte[{k}]"), 8, self.r.below(256) as u64);
                }
            }
            let header_bits = w.len();
            w.trailing();
            let data = 2 + escape(&w.bytes).len();
            for part in &parts {
                w.append(part);
            }
            // cabac_zero_words.
            for _ in 0..if self.r.below(10) == 0 { 1 + self.r.below(3) } else { 0 } {
                w.append(&[0, 0]);
            }
            self.units.push((nal(p.kind, 0, &w.bytes), w.fields));
            self.slices.push(Truth {
                picture: n,
                poc: p.poc,
                address,
                dependent,
                kind: slice.kind,
                qp: slice.qp,
                entries: sizes[..sizes.len() - 1].to_vec(),
                header_bits,
                data,
            });
        }
    }

    /// What is in the header of a slice after the address and before the entry points,
    /// and the part of it that the encoder needs.
    fn slice(&mut self, plan: &[Planned], n: usize, shared: &Shared, address: u32) -> (Slice, Writer) {
        let (p, sps, pps) = (&plan[n], &self.sps, &self.pps[shared.pps]);
        let (s, r) = (&sps.seq, &mut self.r);
        let mut w = Writer::new();
        let max_lsb = 1 << sps.log2_poc;
        // RefPicSetStCurrBefore, RefPicSetStCurrAfter and RefPicSetLtCurr.
        let rps = Rps::new(p.poc, &p.short);
        let before: Vec<i32> = rps.negative.iter().filter(|s| s.1).map(|s| p.poc + s.0).collect();
        let after: Vec<i32> = rps.positive.iter().filter(|s| s.1).map(|s| p.poc + s.0).collect();
        let lasting: Vec<i32> = shared.long.iter().filter(|l| l.2).map(|l| l.1).collect();
        let total = before.len() + after.len() + lasting.len();
        let kind = match total {
            _ if irap(p.kind) => I,
            0 => I,
            _ => [I, P, P, B, B, B][r.below(6)],
        };
        for i in 0..pps.extra_bits {
            w.flag(&format!("slice_reserved_flag[{i}]"), r.flag());
        }
        w.ue("slice_type", u32::from(kind));
        if pps.output_flag {
            w.flag("pic_output_flag", shared.output);
        }
        if !idr(p.kind) {
            w.u("slice_pic_order_cnt_lsb", sps.log2_poc, p.poc.rem_euclid(max_lsb) as u64);
            w.flag("short_term_ref_pic_set_sps_flag", shared.set.is_ok());
            match shared.set {
                Ok(index) if sps.sets.len() > 1 => w.u("short_term_ref_pic_set_idx", bits_for(sps.sets.len()), index as u64),
                Ok(_) => {}
                // The same bits in all the slices of the picture.
                Err(predict) => rps.write(&mut w, &mut Random::round(sps.seed, 1000 + n as u64), &sps.sets, true, predict),
            }
            if let Some(listed) = &sps.long_term {
                let from_sps = shared.long.iter().filter(|l| l.0.is_some()).count();
                if !listed.is_empty() {
                    w.ue("num_long_term_sps", from_sps as u32);
                }
                w.ue("num_long_term_pics", (shared.long.len() - from_sps) as u32);
                let mut turns = 0;
                for (i, &(index, poc, used, cycles)) in shared.long.iter().enumerate() {
                    match index {
                        Some(index) if listed.len() > 1 => w.u(&format!("lt_idx_sps[{i}]"), bits_for(listed.len()), index as u64),
                        Some(_) => {}
                        None => {
                            w.u(&format!("poc_lsb_lt[{i}]"), sps.log2_poc, poc.rem_euclid(max_lsb) as u64);
                            w.flag(&format!("used_by_curr_pic_lt_flag[{i}]"), used);
                        }
                    }
                    if i == 0 || i == from_sps {
                        turns = 0;
                    }
                    w.flag(&format!("delta_poc_msb_present_flag[{i}]"), cycles.is_some());
                    if let Some(cycles) = cycles {
                        w.ue(&format!("delta_poc_msb_cycle_lt[{i}]"), cycles - turns);
                        turns = cycles;
                    }
                }
            } else {
                assert!(shared.long.is_empty());
            }
            if sps.tmvp {
                w.flag("slice_temporal_mvp_enabled_flag", shared.tmvp);
            }
        }
        let mut sao = [false; 2];
        if sps.sao {
            sao[0] = r.below(4) != 0;
            w.flag("slice_sao_luma_flag", sao[0]);
            if s.chroma != 0 {
                // FFmpeg applies SAO to the chroma in blocks that must be left untouched.
                let untouched = pps.pic.transquant_bypass || (s.pcm.is_some() && sps.pcm_loop_filter_disabled);
                sao[1] = r.below(4) != 0 && !(self.wish.safe && untouched && s.chroma != 3);
                w.flag("slice_sao_chroma_flag", sao[1]);
            }
        }
        let mut refs = [0, 0];
        let mut cabac_init = false;
        let (mut merge, mut mvd_l1_zero) = (5, false);
        if kind != I {
            // The lists, as 8.3.4 builds them.
            refs = [pps.default_refs[0], if kind == B { pps.default_refs[1] } else { 0 }];
            let mut overridden = r.flag();
            if overridden {
                let count = |r: &mut Random| {
                    let most = if r.below(4) == 0 { 15 } else { 4 };
                    1 + r.below(most) as u32
                };
                refs = [count(r), if kind == B { count(r) } else { 0 }];
            }
            let build = |r: &mut Random, list: usize, count: u32, changed: bool| -> (Vec<i32>, Vec<usize>) {
                let order: Vec<i32> = match list {
                    0 => before.iter().chain(&after).chain(&lasting).copied().collect(),
                    _ => after.iter().chain(&before).chain(&lasting).copied().collect(),
                };
                let entries: Vec<usize> = (0..count as usize).map(|i| if changed { r.below(total) } else { i % total }).collect();
                (entries.iter().map(|&entry| order[entry % total]).collect(), entries)
            };
            let changeable = pps.lists_modification && total > 1;
            let mut changed = [changeable && r.flag(), changeable && kind == B && r.flag()];
            let mut lists = [build(r, 0, refs[0], changed[0]), build(r, 1, refs[1], changed[1])];
            // The picture that gives motion vectors must be in a list.
            let mut collocated = None;
            if let Some(wanted) = shared.collocated {
                if !lists[0].0.contains(&wanted) && !lists[1].0.contains(&wanted) {
                    overridden = true;
                    refs[0] = total as u32;
                    changed[0] = false;
                    lists[0] = build(r, 0, refs[0], false);
                }
                let from_l1 = kind == B && lists[1].0.contains(&wanted) && (r.flag() || !lists[0].0.contains(&wanted));
                let places: Vec<usize> = (0..lists[usize::from(from_l1)].0.len()).filter(|&i| lists[usize::from(from_l1)].0[i] == wanted).collect();
                collocated = Some((from_l1, places[r.below(places.len())]));
            }
            w.flag("num_ref_idx_active_override_flag", overridden);
            if overridden {
                w.ue("num_ref_idx_l0_active_minus1", refs[0] - 1);
                if kind == B {
                    w.ue("num_ref_idx_l1_active_minus1", refs[1] - 1);
                }
            }
            if changeable {
                for list in 0..if kind == B { 2 } else { 1 } {
                    w.flag(&format!("ref_pic_list_modification_flag_l{list}"), changed[list]);
                    if changed[list] {
                        for (i, &entry) in lists[list].1.iter().enumerate() {
                            w.u(&format!("list_entry_l{list}[{i}]"), bits_for(total), entry as u64);
                        }
                    }
                }
            }
            if kind == B {
                mvd_l1_zero = r.below(4) == 0;
                w.flag("mvd_l1_zero_flag", mvd_l1_zero);
            }
            if pps.cabac_init {
                cabac_init = r.flag();
                w.flag("cabac_init_flag", cabac_init);
            }
            if let Some((from_l1, place)) = collocated {
                if kind == B {
                    w.flag("collocated_from_l0_flag", !from_l1);
                }
                if refs[usize::from(from_l1)] > 1 {
                    w.ue("collocated_ref_idx", place as u32);
                } else {
                    assert_eq!(place, 0);
                }
            }
            if (pps.weighted[0] && kind == P) || (pps.weighted[1] && kind == B) {
                // 7.3.6.3. At most 24 flags counted as in 7.4.7.3.
                let mut budget = 24;
                let luma_denom = r.below(8) as i32;
                w.ue("luma_log2_weight_denom", luma_denom as u32);
                if s.chroma != 0 {
                    w.se("delta_chroma_log2_weight_denom", r.below(8) as i32 - luma_denom);
                }
                let half = |depth: u32| if sps.high_precision { 1i64 << (depth - 1) } else { 128 };
                for list in 0..if kind == B { 2 } else { 1 } {
                    let count = refs[list] as usize;
                    let mut flags = |r: &mut Random, cost: i32| -> Vec<bool> {
                        (0..count)
                            .map(|_| {
                                let set = budget >= cost && r.below(3) == 0;
                                budget -= if set { cost } else { 0 };
                                set
                            })
                            .collect()
                    };
                    let luma = flags(r, 1);
                    let chroma = if s.chroma != 0 { flags(r, 2) } else { vec![false; count] };
                    for (i, &flag) in luma.iter().enumerate() {
                        w.flag(&format!("luma_weight_l{list}_flag[{i}]"), flag);
                    }
                    if s.chroma != 0 {
                        for (i, &flag) in chroma.iter().enumerate() {
                            w.flag(&format!("chroma_weight_l{list}_flag[{i}]"), flag);
                        }
                    }
                    for i in 0..count {
                        let weight = |r: &mut Random| if r.below(4) == 0 { r.range(-128, 127) as i32 } else { r.range(-8, 8) as i32 };
                        if luma[i] {
                            w.se(&format!("delta_luma_weight_l{list}[{i}]"), weight(r));
                            let limit = half(s.depth);
                            w.se(&format!("luma_offset_l{list}[{i}]"), if r.below(4) == 0 { r.range(-limit, limit - 1) } else { r.range(-4, 4) } as i32);
                        }
                        if chroma[i] {
                            for j in 0..2 {
                                w.se(&format!("delta_chroma_weight_l{list}[{i}][{j}]"), weight(r));
                                let limit = 4 * half(s.depth);
                                let offset = if r.below(4) == 0 { r.range(-limit, limit - 1) } else { r.range(-4, 4) };
                                w.se(&format!("delta_chroma_offset_l{list}[{i}][{j}]"), offset as i32);
                            }
                        }
                    }
                }
            }
            merge = 1 + r.below(5) as u32;
            w.ue("five_minus_max_num_merge_cand", 5 - merge);
        }
        let low = -(6 * (s.depth as i32 - 8));
        let mut qp = match r.below(6) {
            0 => r.range(i64::from(low), 51) as i32,
            _ => r.range(18, 40) as i32,
        };
        // FFmpeg computes wrong with QP 50 and 51 at twelve bits, in luma and chroma.
        let tight = self.wish.safe && s.depth == 12;
        let roof = if s.chroma == 1 { 55 } else { 49 };
        let mut sums = if s.chroma == 0 { [0; 2] } else { pps.chroma_offset };
        if tight {
            qp = qp.min(49);
            if !pps.slice_chroma_offsets {
                qp = qp.min(roof - sums[0].max(sums[1]));
            }
        }
        w.se("slice_qp_delta", qp - pps.init_qp);
        if pps.slice_chroma_offsets {
            for (i, (name, base)) in ["cb", "cr"].iter().zip(pps.chroma_offset).enumerate() {
                let mut offset = r.range(i64::from((-12 - base).max(-12)), i64::from((12 - base).min(12))) as i32;
                if tight {
                    offset = offset.min(roof - qp - base);
                }
                sums[i] = base + offset;
                w.se(&format!("slice_{name}_qp_offset"), offset);
            }
        }
        let qp_most = if tight { (roof - sums[0].max(sums[1])).min(49) } else { 51 };
        let mut chroma_offset = false;
        if pps.pic.chroma_offsets != 0 {
            chroma_offset = r.flag();
            w.flag("cu_chroma_qp_offset_enabled_flag", chroma_offset);
        }
        let mut deblocking_off = pps.deblocking.is_some_and(|d| d.1);
        if pps.deblocking.is_some_and(|d| d.0) {
            let overridden = r.flag();
            w.flag("deblocking_filter_override_flag", overridden);
            if overridden {
                deblocking_off = r.below(3) == 0;
                w.flag("slice_deblocking_filter_disabled_flag", deblocking_off);
                if !deblocking_off {
                    w.se("slice_beta_offset_div2", r.range(-6, 6) as i32);
                    w.se("slice_tc_offset_div2", r.range(-6, 6) as i32);
                }
            }
        }
        if pps.across_slices && (sao[0] || sao[1] || !deblocking_off) {
            // FFmpeg lets SAO follow its own slice's flag also towards
            // a later slice, where the later one's should apply. Then all
            // slices in the picture get the same value, and what applies when
            // the flag is missing if it can be missing in any slice.
            let across = r.flag();
            let certain = pps.deblocking.is_none_or(|d| !d.0 && !d.1);
            w.flag("slice_loop_filter_across_slices_enabled_flag", if self.wish.safe { shared.across || !certain } else { across });
        }
        let init = match (kind, cabac_init) {
            (I, _) => 0,
            (P, false) | (B, true) => 1,
            _ => 2,
        };
        (Slice { kind, refs, merge, mvd_l1_zero, sao, chroma_offset, init, qp, qp_most, calm: self.wish.safe, address }, w)
    }
}

impl Writer {
    /// The bits in whole bytes and the rest, to be put into another writer.
    fn pieces(&self) -> Vec<(u64, u32)> {
        let whole = self.len() / 8;
        let mut pieces: Vec<(u64, u32)> = self.bytes[..whole].iter().map(|&byte| (u64::from(byte), 8)).collect();
        let rest = (self.len() % 8) as u32;
        if rest != 0 {
            pieces.push((u64::from(self.bytes[whole] >> (8 - rest)), rest));
        }
        pieces
    }
}

/// Builds a stream from the seed.
pub fn generate(seed: u64, wish: &Wish) -> Generated {
    let mut r = Random::round(seed, 0);
    let mut sps = Sps::random(&mut r, wish);
    let long_term = wish.inter && r.below(3) == 0;
    let plan = plan(&mut r, wish, long_term);
    // The bits of the picture order must be enough for the distances in the plan (8.3.1 and C.4).
    let mut widest = 8;
    let (mut anchor, mut since) = (0, 0);
    for (n, p) in plan.iter().enumerate() {
        if p.resets {
            (anchor, since) = (0, n);
            widest = widest.max(p.poc + 1);
        }
        let near = plan[n.saturating_sub(8).max(since)..=n].iter().filter(|other| !other.skipped).map(|other| other.poc);
        let all: Vec<i32> = p.short.iter().map(|s| s.0).chain(near).chain([anchor, p.poc]).collect();
        widest = widest.max(2 * (all.iter().max().unwrap() - all.iter().min().unwrap()) + 1);
        if !leading(p.kind) && !disposable(p.kind) {
            anchor = p.poc;
        }
    }
    sps.log2_poc = (bits_for(widest as usize + 1) + [0, 0, 1, 4][r.below(4)]).clamp(4, 16);
    let max_lsb = 1 << sps.log2_poc;
    // Sets and long-term references that the plan needs, some of them.
    let mut sets: Vec<Rps> = Vec::new();
    let mut long: Vec<(u32, bool)> = Vec::new();
    for p in &plan {
        let set = Rps::new(p.poc, &p.short);
        if !idr(p.kind) && !sets.contains(&set) && r.below(3) != 0 && sets.len() < 64 {
            sets.push(set);
        }
        for &(poc, used) in &p.long {
            let entry = (poc.rem_euclid(max_lsb) as u32, used);
            if !long.contains(&entry) && r.flag() && long.len() < 32 {
                long.push(entry);
            }
        }
    }
    for i in (1..sets.len()).rev() {
        sets.swap(i, r.below(i + 1));
    }
    sps.sets = sets;
    sps.long_term = long_term.then_some(long);
    // How many pictures are waiting to be shown, and how many are kept.
    let mut reorder = 0;
    let mut start = 0;
    for (n, p) in plan.iter().enumerate() {
        if p.resets {
            start = n;
        }
        reorder = reorder.max(plan[start..n].iter().filter(|earlier| earlier.poc > p.poc).count());
    }
    let kept = plan.iter().map(|p| p.short.len() + p.long.len()).max().unwrap();
    let buffering = (kept + reorder + r.below(3)).clamp(1, 15);
    sps.buffering = [buffering as u32, reorder as u32, [0, 0, 1 + wish.pictures as u32][r.below(3)]];
    let ids: Vec<u32> = (0..1 + r.below(3)).map(|i| (r.below(21) * 3 + i) as u32).collect();
    let pps: Vec<Pps> = ids.iter().map(|&id| Pps::random(&mut r, wish, &sps, id)).collect();
    sps.beyond_main = pps.iter().any(|p| p.tiles() || p.extension());
    let summary = format!(
        "{}x{} färg {} djup {} ctb {} cb {} tb {}..{} pcm {:?} poc {} bitar, {} uppsättningar, {} pps: {}",
        sps.seq.width,
        sps.seq.height,
        sps.seq.chroma,
        sps.seq.depth,
        1 << sps.seq.log2_ctb,
        1 << sps.seq.log2_min_cb,
        1 << sps.seq.log2_min_tb,
        1 << sps.seq.log2_max_tb,
        sps.seq.pcm,
        sps.log2_poc,
        sps.sets.len(),
        pps.len(),
        pps.iter().map(|p| format!("{}x{} kakel{}{}", p.pic.columns.len(), p.pic.rows.len(), if p.pic.wpp { " vågor" } else { "" }, if p.pic.dependent { " beroende" } else { "" })).collect::<Vec<_>>().join(", ")
    );
    let details = format!("{sps:?} {pps:?} {plan:?}");
    let coder = Coder::new(&sps.seq, seed);
    let mut b = Builder { r, wish: *wish, sps, pps, coder, seen: Vec::new(), barrier: 0, units: Vec::new(), slices: Vec::new() };
    let mut stream = Vec::new();
    let mut fields = Vec::new();
    let aud = b.r.flag();
    let wrap = |kind: u8, w: Writer| (nal(kind, 0, &w.bytes), w.fields);
    for n in 0..plan.len() {
        let mut units: Vec<(Vec<u8>, Fields)> = Vec::new();
        if plan[n].eos {
            units.push((vec![36 << 1, 1], Vec::new()));
        }
        if aud {
            units.push((vec![35 << 1, 1, 0x50], vec![("pic_type".into(), 2, 0)]));
        }
        if n == 0 || (irap(plan[n].kind) && b.r.flag()) {
            units.push(wrap(32, b.sps.vps()));
            units.push(wrap(33, b.sps.write()));
            units.extend(b.pps.iter().map(|pps| wrap(34, pps.write(&b.sps))));
        }
        b.picture(&plan, n);
        units.append(&mut b.units);
        for (i, (unit, named)) in units.into_iter().enumerate() {
            stream.extend(if i == 0 || unit[0] >> 1 >= 32 || b.r.flag() { &[0, 0, 0, 1][..] } else { &[0, 0, 1][..] });
            stream.extend(&unit);
            fields.push((unit[0] >> 1, named));
        }
    }
    Generated { stream, summary, details, plan, slices: b.slices, fields }
}

#[cfg(test)]
mod prov {
    use super::*;
    use crate::tools::{Field, bytes, decode, decode_with, differ, packet, parse, run, trace};
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// FFmpeg's pictures with one thread, and what it complains about.
    fn reference(stream: &[u8]) -> (Vec<u8>, String) {
        let args = ["-hide_banner", "-loglevel", "warning", "-threads", "1", "-f", "hevc", "-i", "pipe:0"];
        run("ffmpeg", &[&args[..], &["-f", "rawvideo", "-fps_mode", "passthrough", "pipe:1"]].concat(), stream)
    }

    /// The standard's own decoder (HM), when HEVC_HM points out the program.
    /// It is not in the repo and is used only on the side. Then
    /// the streams are randomized without regard to FFmpeg, unless HEVC_FORSIKTIG
    /// is set. HEVC_FRO selects a single seed, HEVC_OMGANGAR the number and
    /// HEVC_SPARA a folder for the streams and our pictures. With HEVC_STORA
    /// the pictures are large.
    fn model(program: &str, stream: &[u8], seed: u64) -> Vec<u8> {
        let folder = std::env::var("HEVC_SPARA").map_or_else(|_| std::env::temp_dir(), std::path::PathBuf::from);
        let name = folder.join(format!("hevc-slump-{}-{seed}", std::process::id()));
        let (input, output) = (name.with_extension("hevc"), name.with_extension("hm.yuv"));
        std::fs::write(&input, stream).unwrap();
        let (_, log) = run(program, &["-b", input.to_str().unwrap(), "-o", output.to_str().unwrap(), "-d", "0"], &[]);
        let frames = std::fs::read(&output).unwrap_or_else(|_| panic!("frö {seed}: HM gav inga bilder: {log}"));
        let _ = (std::fs::remove_file(&input), std::fs::remove_file(&output));
        frames
    }

    static DISPUTED: AtomicUsize = AtomicUsize::new(0);

    /// What we say about the stream's parameters, to help when something goes wrong.
    fn parameters(stream: &[u8]) -> String {
        use dopeplayer::video::hevc::{Pps, Sps};
        let mut said = Vec::new();
        let mut sps = None;
        for unit in crate::tools::units(stream) {
            match crate::tools::kind(unit) {
                33 => match Sps::parse(unit) {
                    Ok(parsed) => sps = Some(parsed),
                    Err(fault) => said.push(format!("SPS: {fault:?}")),
                },
                34 => {
                    if let Some(Err(fault)) = sps.as_ref().map(|sps| Pps::parse(unit, sps)) {
                        said.push(format!("PPS: {fault:?}"));
                    }
                }
                _ => {}
            }
        }
        said.join(", ")
    }

    /// Builds the stream for a seed and requires that our pictures are FFmpeg's,
    /// or HM's when it is available: then the stream may also contain what
    /// FFmpeg does wrong.
    fn round(seed: u64, wish: &Wish) -> usize {
        let hm = std::env::var("HEVC_HM").ok();
        let safe = hm.is_none() || std::env::var("HEVC_FORSIKTIG").is_ok();
        let made = generate(seed, &Wish { safe, large: wish.large || std::env::var("HEVC_STORA").is_ok(), ..*wish });
        if let Ok(folder) = std::env::var("HEVC_SPARA") {
            std::fs::write(format!("{folder}/{seed}.hevc"), &made.stream).unwrap();
        }
        let (ours, decoder) = decode(&[packet(&made.stream)]);
        if let Ok(folder) = std::env::var("HEVC_SPARA") {
            std::fs::write(format!("{folder}/{seed}.yuv"), ours.iter().flat_map(bytes).collect::<Vec<u8>>()).unwrap();
        }
        let (theirs, complaints) = reference(&made.stream);
        // FFmpeg says so when a picture mentions one that does not exist, and
        // pictures may do that after a new start and after skipped pictures.
        let (mut present, mut missing) = (Vec::new(), false);
        for p in &made.plan {
            if p.resets {
                present.clear();
            }
            missing |= !p.skipped && p.short.iter().chain(&p.long).any(|entry| !present.contains(&entry.0));
            if !p.skipped {
                present.push(p.poc);
            }
        }
        let expected = |line: &&str| missing && (line.contains("Could not find ref with POC") || line.contains("Last message repeated"));
        let complaints = complaints.lines().filter(|line| !expected(line)).collect::<Vec<_>>().join("\n");
        let what = format!("frö {seed}: {}", made.summary);
        match hm {
            Some(program) => {
                let facit = model(&program, &made.stream, seed);
                if let Some(difference) = differ(&ours, &facit) {
                    let mut decoder = decoder;
                    let (unsupported, refused) = (decoder.unsupported, decoder.refused);
                    let state = format!("{unsupported:?} vägrade {refused} tappade {}, {}", decoder.frontend().dropped, parameters(&made.stream));
                    panic!("{what}: mot HM: {difference} ({state})\n{}", made.details);
                }
                if facit != theirs || !complaints.is_empty() {
                    DISPUTED.fetch_add(1, Ordering::Relaxed);
                    eprintln!("FFmpeg skiljer sig från HM och oss: {what}: {:?} {complaints}", differ(&ours, &theirs));
                }
            }
            None => {
                assert!(complaints.is_empty(), "{what}: FFmpeg klagar: {complaints}");
                if let Some(difference) = differ(&ours, &theirs) {
                    panic!("{what}: {difference}\n{}", made.details);
                }
            }
        }
        assert_eq!(decoder.unsupported, None, "{what}");
        assert!(ours.iter().all(|frame| !frame.damaged), "{what}: skadade bilder");
        ours.len()
    }

    fn rounds(first: u64, count: u64, wish: Wish) {
        let only = std::env::var("HEVC_FRO").ok().map(|seed| seed.parse::<u64>().expect("a number"));
        let count = std::env::var("HEVC_OMGANGAR").ok().map_or(count, |count| count.parse().expect("a number"));
        let mut frames = 0;
        for seed in first..first + count {
            if only.is_none_or(|only| only == seed) {
                frames += round(seed, &wish);
            }
        }
        assert!(only.is_some() || frames as u64 > count, "för få bilder: {frames}");
        if std::env::var("HEVC_HM").is_ok() {
            eprintln!("{count} strömmar, {frames} bilder, FFmpeg skiljer sig i {}", DISPUTED.load(Ordering::Relaxed));
        }
    }

    /// FFmpeg reads the same fields with the same values at the same positions as
    /// the stream was written with, in all units except the slice data.
    fn fields(seed: u64, wish: &Wish) -> usize {
        let made = generate(seed, wish);
        let traced = trace(&made.stream, "hevc");
        // FFmpeg does not print the end of the sequence.
        let units: Vec<&(u8, Fields)> = made.fields.iter().filter(|unit| unit.0 != 36).collect();
        assert_eq!(traced.len(), units.len(), "frö {seed}: antal enheter");
        // FFmpeg has its own names for some fields, and a number on every value in a list.
        let plain = |name: &str| -> String {
            let name = name.replace("delta_chroma_offset_l", "chroma_offset_l").replace("matrix_coeffs", "matrix_coefficients");
            if name.starts_with("scaling_list_delta_coef") { "scaling_list_delta_coef".into() } else { name }
        };
        let mut count = 0;
        for (unit, (kind, written)) in traced.iter().zip(units) {
            let what = format!("frö {seed}, {} ({kind})", unit.kind);
            let closing = |name: &str| name.starts_with("rbsp_") || name.starts_with("alignment_bit") || name.starts_with("cabac_zero");
            let read: Vec<&Field> = unit.fields.iter().filter(|f| f.pos >= 16 && !closing(&f.name)).collect();
            for (f, (name, value, at)) in read.iter().zip(written) {
                assert_eq!((plain(&f.name), f.value, f.pos), (plain(name), *value, at + 16), "{what}");
            }
            assert_eq!(read.len(), written.len(), "{what}: antal fält");
            count += read.len();
        }
        count
    }

    /// What our parsing says about each slice is what was written: address,
    /// type, quantization, entry points, where the data starts, and the picture's
    /// order and set of references.
    fn headers(seed: u64, wish: &Wish) -> usize {
        let made = generate(seed, wish);
        let out = parse(&[packet(&made.stream)]);
        let mut truths = made.slices.iter().filter(|truth| !made.plan[truth.picture].skipped);
        let mut count = 0;
        for picture in out.pictures() {
            for slice in &picture.slices {
                let truth = truths.next().unwrap_or_else(|| panic!("frö {seed}: för många skivor"));
                let (h, planned) = (&slice.header, &made.plan[truth.picture]);
                let what = format!("frö {seed}, bild {} adress {}", truth.picture, truth.address);
                assert_eq!((picture.poc, picture.nal_unit_type), (truth.poc, planned.kind), "{what}");
                assert_eq!((h.slice_segment_address, h.dependent_slice_segment), (truth.address, truth.dependent), "{what}");
                assert_eq!((h.slice_type as u8, i32::from(h.qp)), (truth.kind, truth.qp), "{what}");
                assert_eq!(h.entry_points, truth.entries, "{what}: ingångar");
                assert_eq!(h.header_bits as usize, (truth.header_bits / 8 + 1) * 8, "{what}: huvudets längd");
                assert_eq!(2 + (h.header_bits / 8 + h.header_escapes) as usize, truth.data, "{what}: datats början");
                let pocs = |places: &[u8]| -> Vec<i32> { places.iter().map(|&place| picture.refs[usize::from(place)].poc).collect() };
                let rps = Rps::new(planned.poc, &planned.short);
                let used = |side: &[(i32, bool)]| -> Vec<i32> { side.iter().filter(|s| s.1).map(|s| planned.poc + s.0).collect() };
                assert_eq!(pocs(&picture.st_curr_before), used(&rps.negative), "{what}: före");
                assert_eq!(pocs(&picture.st_curr_after), used(&rps.positive), "{what}: efter");
                let mut lasting = pocs(&picture.lt_curr);
                lasting.sort();
                let mut wanted: Vec<i32> = planned.long.iter().filter(|l| l.1).map(|l| l.0).collect();
                wanted.sort();
                assert_eq!(lasting, wanted, "{what}: långa");
                let mut all: Vec<(i32, bool)> = picture.refs.iter().map(|r| (r.poc, r.long_term)).collect();
                all.sort();
                let mut wanted: Vec<(i32, bool)> = planned.short.iter().map(|s| (s.0, false)).chain(planned.long.iter().map(|l| (l.0, true))).collect();
                wanted.sort();
                assert_eq!(all, wanted, "{what}: uppsättningen");
                count += 1;
            }
        }
        assert!(truths.next().is_none(), "frö {seed}: skivor saknas");
        count
    }

    #[test]
    fn egna_strommars_falt_och_huvuden() {
        let (mut read, mut slices) = (0, 0);
        for seed in 2000..2000 + std::env::var("HEVC_OMGANGAR").ok().map_or(40, |count| count.parse().expect("a number")) {
            let wish = Wish { inter: true, parts: true, range: seed % 2 == 0, pictures: 6, safe: false, large: false };
            read += fields(seed, &wish);
            slices += headers(seed, &wish);
        }
        eprintln!("{read} fält och {slices} skivor");
        assert!(read > 10_000 && slices > 300, "{read} fält och {slices} skivor");
    }

    #[test]
    fn egna_strommar_med_ensamma_bilder() {
        rounds(1000, 30, Wish { inter: false, parts: false, range: false, pictures: 4, safe: true, large: false });
    }

    #[test]
    fn egna_strommar_med_referenser() {
        rounds(3000, 30, Wish { inter: true, parts: false, range: false, pictures: 8, safe: true, large: false });
    }

    #[test]
    fn egna_strommar_i_delar() {
        rounds(4000, 30, Wish { inter: true, parts: true, range: false, pictures: 6, safe: true, large: false });
    }

    #[test]
    fn egna_strommar_med_fler_format() {
        rounds(5000, 30, Wish { inter: true, parts: true, range: true, pictures: 6, safe: true, large: false });
    }

    /// Several threads give the same pictures as one. The motion often points far
    /// outside the picture, and most of the pictures are so large that the next one
    /// starts while the previous one is being decoded. The decoder checks along
    /// the way that the rows it reads from other pictures have been released.
    #[test]
    fn egna_strommar_med_flera_tradar() {
        let count = std::env::var("HEVC_OMGANGAR").ok().map_or(250, |count| count.parse().expect("a number"));
        let told = |frames: &[dopeplayer::video::hevc::Frame]| -> Vec<(Vec<u8>, i32, bool)> {
            frames.iter().map(|frame| (bytes(frame), frame.poc, frame.damaged)).collect()
        };
        let mut frames = 0;
        for seed in 7000..7000 + count {
            let wish = Wish { inter: true, parts: true, range: seed % 3 == 0, pictures: 8, safe: false, large: seed % 4 != 0 };
            let made = generate(seed, &wish);
            let input = [packet(&made.stream)];
            let alone = told(&decode_with(&input, 1).0);
            assert!(alone.iter().all(|frame| !frame.2), "frö {seed}: skadade bilder: {}", made.summary);
            for threads in [2, 4] {
                let together = told(&decode_with(&input, threads).0);
                assert!(together == alone, "frö {seed} med {threads} trådar: {}", made.summary);
            }
            frames += alone.len();
        }
        assert!(frames as u64 > 3 * count, "för få bilder: {frames}");
    }
}
