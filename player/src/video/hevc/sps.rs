//! Sequence parameter set (ITU-T H.265, 7.3.2.2, 7.3.3, 7.3.4, 7.3.7 and annex E).
use super::bits::{Bits, Fault, Res};
use crate::video::Raw;

/// The largest picture we accept: level 6.2 (table A.8), and no side longer than that level
/// allows.
pub const MAX_LUMA_SAMPLES: u64 = 35_651_584;
pub const MAX_SIDE: u32 = 16_888;

/// profile_tier_level (7.3.3).
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ProfileTierLevel {
    pub profile_space: u8,
    pub tier: bool,
    pub profile_idc: u8,
    /// general_profile_compatibility_flag[ j ] in bit 31 − j.
    pub compatibility: u32,
    pub progressive_source: bool,
    pub interlaced_source: bool,
    pub non_packed_constraint: bool,
    pub frame_only_constraint: bool,
    /// The 43 bits after that, the first most significant, and the last bit (general_inbld_flag or
    /// a reserved zero).
    pub constraint_bits: u64,
    pub inbld: bool,
    pub level_idc: u8,
    /// sub_layer_level_idc for the layers that have a level of their own.
    pub sub_layer_levels: Vec<Option<u8>>,
}

impl ProfileTierLevel {
    pub(super) fn parse(b: &mut Bits, max_sub_layers_minus1: u32) -> Res<Self> {
        let mut ptl = ProfileTierLevel { profile_space: b.bits(2)? as u8, tier: b.flag()?, profile_idc: b.bits(5)? as u8, ..Default::default() };
        ptl.compatibility = b.bits(32)?;
        ptl.progressive_source = b.flag()?;
        ptl.interlaced_source = b.flag()?;
        ptl.non_packed_constraint = b.flag()?;
        ptl.frame_only_constraint = b.flag()?;
        ptl.constraint_bits = u64::from(b.bits(32)?) << 11 | u64::from(b.bits(11)?);
        ptl.inbld = b.flag()?;
        ptl.level_idc = b.bits(8)? as u8;
        let mut present = Vec::new();
        for _ in 0..max_sub_layers_minus1 {
            present.push((b.flag()?, b.flag()?));
        }
        if max_sub_layers_minus1 > 0 {
            b.skip(2 * (8 - max_sub_layers_minus1))?;
        }
        for (profile, level) in present {
            if profile {
                b.skip(88)?;
            }
            ptl.sub_layer_levels.push(if level { Some(b.bits(8)? as u8) } else { None });
        }
        Ok(ptl)
    }

    /// The profile applies, either as the stream's own or as one it claims to be compatible with.
    pub fn compatible(&self, profile: u8) -> bool {
        self.profile_idc == profile || self.compatibility >> (31 - u32::from(profile)) & 1 != 0
    }

    /// Bit `n` of the 43, counted from general_max_12bit_constraint_flag when the profile has those
    /// flags.
    pub fn constraint(&self, n: u32) -> bool {
        self.constraint_bits >> (42 - n) & 1 != 0
    }

    /// general_one_picture_only_constraint_flag: the stream is a single picture.
    pub fn one_picture_only(&self) -> bool {
        self.constraint(7) && (2..=11).any(|profile| self.compatible(profile))
    }
}

/// A candidate short-term reference picture set (7.4.8), fully computed.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct ShortTermRps {
    /// DeltaPocS0 and then DeltaPocS1.
    pub delta_poc: Vec<i32>,
    /// UsedByCurrPicS0 and then UsedByCurrPicS1.
    pub used: Vec<bool>,
    pub num_negative: usize,
    /// NumDeltaPocs for the set this one builds on, or zero when it stands on its own.
    pub source_delta_pocs: u8,
}

impl ShortTermRps {
    pub fn num_positive(&self) -> usize {
        self.delta_poc.len() - self.num_negative
    }

    /// st_ref_pic_set( idx ). `sets` are those the sequence already has and `count` is
    /// num_short_term_ref_pic_sets; `limit` is the most the picture memory holds.
    pub(super) fn parse(b: &mut Bits, idx: usize, count: usize, sets: &[ShortTermRps], limit: usize) -> Res<Self> {
        let mut rps = ShortTermRps::default();
        if idx != 0 && b.flag()? {
            let delta_idx = if idx == count { 1 + b.ue_max(idx as u32 - 1, "delta_idx_minus1")? as usize } else { 1 };
            let source = sets.get(idx - delta_idx).ok_or(Fault::Invalid("delta_idx_minus1"))?;
            let sign = b.flag()?;
            let delta = 1 + b.ue_max((1 << 15) - 1, "abs_delta_rps_minus1")? as i32;
            let delta = if sign { -delta } else { delta };
            let total = source.delta_poc.len();
            rps.source_delta_pocs = total as u8;
            let mut flags = Vec::with_capacity(total + 1);
            for _ in 0..=total {
                let used = b.flag()?;
                flags.push((used, used || b.flag()?));
            }
            let negative = source.num_negative;
            // (7-61): first those before the picture, nearest first.
            let add = |rps: &mut ShortTermRps, d: i32, j: usize, keep: bool| {
                if keep && flags[j].1 {
                    rps.delta_poc.push(d);
                    rps.used.push(flags[j].0);
                }
            };
            for j in (negative..total).rev() {
                let d = source.delta_poc[j] + delta;
                add(&mut rps, d, j, d < 0);
            }
            add(&mut rps, delta, total, delta < 0);
            for j in 0..negative {
                let d = source.delta_poc[j] + delta;
                add(&mut rps, d, j, d < 0);
            }
            rps.num_negative = rps.delta_poc.len();
            // (7-62): then those after.
            for j in (0..negative).rev() {
                let d = source.delta_poc[j] + delta;
                add(&mut rps, d, j, d > 0);
            }
            add(&mut rps, delta, total, delta > 0);
            for j in negative..total {
                let d = source.delta_poc[j] + delta;
                add(&mut rps, d, j, d > 0);
            }
        } else {
            let negative = b.ue_max(limit as u32, "num_negative_pics")? as usize;
            let positive = b.ue_max((limit - negative) as u32, "num_positive_pics")? as usize;
            rps.num_negative = negative;
            for (count, sign) in [(negative, -1), (positive, 1)] {
                let mut poc = 0;
                for _ in 0..count {
                    poc += sign * (1 + b.ue_max((1 << 15) - 1, "delta_poc_minus1")? as i32);
                    rps.delta_poc.push(poc);
                    rps.used.push(b.flag()?);
                }
            }
        }
        // There cannot be more than the picture memory holds.
        if rps.delta_poc.len() > limit {
            return Err(Fault::Invalid("st_ref_pic_set"));
        }
        Ok(rps)
    }
}

/// The scaling lists as they are in the stream, in diagonal order (7.3.4).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScalingList {
    /// ScalingList[ sizeId ][ matrixId ][ i ]. For 4x4 the first 16 apply. For 32x32 only matrices
    /// 0 and 3 are in the stream.
    pub lists: [[[u8; 64]; 6]; 4],
    /// scaling_list_dc_coef_minus8 + 8 for 16x16 and 32x32.
    pub dc: [[u8; 6]; 2],
}

/// Table 7-6: the default list for intra and for inter.
const DEFAULT_8X8: [[u8; 64]; 2] = [
    [
        16, 16, 16, 16, 16, 16, 16, 16, 16, 16, 17, 16, 17, 16, 17, 18, 17, 18, 18, 17, 18, 21, 19, 20, 21, 20, 19, 21, 24, 22, 22,
        24, 24, 22, 22, 24, 25, 25, 27, 30, 27, 25, 25, 29, 31, 35, 35, 31, 29, 36, 41, 44, 41, 36, 47, 54, 54, 47, 65, 70, 65, 88,
        88, 115,
    ],
    [
        16, 16, 16, 16, 16, 16, 16, 16, 16, 16, 17, 17, 17, 17, 17, 18, 18, 18, 18, 18, 18, 20, 20, 20, 20, 20, 20, 20, 24, 24, 24,
        24, 24, 24, 24, 24, 25, 25, 25, 25, 25, 25, 25, 28, 28, 28, 28, 28, 28, 33, 33, 33, 33, 33, 41, 41, 41, 41, 54, 54, 54, 71,
        71, 91,
    ],
];

impl Default for ScalingList {
    /// The default lists (tables 7-5 and 7-6).
    fn default() -> Self {
        let mut lists = [[[16; 64]; 6]; 4];
        for size in &mut lists[1..] {
            for (matrix, list) in size.iter_mut().enumerate() {
                *list = DEFAULT_8X8[matrix / 3];
            }
        }
        Self { lists, dc: [[16; 6]; 2] }
    }
}

impl ScalingList {
    /// scaling_list_data( ) (7.3.4, 7.4.5).
    pub(super) fn parse(b: &mut Bits) -> Res<Self> {
        let mut data = Self::default();
        for size in 0..4 {
            let step = if size == 3 { 3 } else { 1 };
            for matrix in (0..6).step_by(step) {
                let count = if size == 0 { 16 } else { 64 };
                if !b.flag()? {
                    let delta = b.ue_max((matrix / step) as u32, "scaling_list_pred_matrix_id_delta")? as usize;
                    if delta > 0 {
                        let from = matrix - delta * step;
                        data.lists[size][matrix] = data.lists[size][from];
                        if size > 1 {
                            data.dc[size - 2][matrix] = data.dc[size - 2][from];
                        }
                    } else {
                        data.lists[size][matrix] = if size == 0 { [16; 64] } else { DEFAULT_8X8[matrix / 3] };
                        if size > 1 {
                            data.dc[size - 2][matrix] = 16;
                        }
                    }
                } else {
                    let mut next = 8;
                    if size > 1 {
                        next = 8 + b.se_range(-7, 247, "scaling_list_dc_coef_minus8")?;
                        data.dc[size - 2][matrix] = next as u8;
                    }
                    for i in 0..count {
                        next = (next + b.se_range(-128, 127, "scaling_list_delta_coef")? + 256) % 256;
                        // Zero is not allowed, and would give a picture without content.
                        if next == 0 {
                            return Err(Fault::Invalid("scaling_list_delta_coef"));
                        }
                        data.lists[size][matrix][i] = next as u8;
                    }
                }
            }
        }
        // 32x32 for chroma (only 4:4:4) is taken from 16x16 (7-50, 7-51).
        for matrix in [1, 2, 4, 5] {
            data.lists[3][matrix] = data.lists[2][matrix];
            data.dc[1][matrix] = data.dc[0][matrix];
        }
        Ok(data)
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Vui {
    pub aspect_ratio_info_present: bool,
    pub aspect_ratio_idc: u8,
    /// The pixel shape, width:height. (0, 0) if it is not given.
    pub sar: (u16, u16),
    pub overscan_appropriate: Option<bool>,
    pub video_signal_type_present: bool,
    pub video_format: u8,
    pub full_range: bool,
    pub colour_description_present: bool,
    pub colour_primaries: u8,
    pub transfer_characteristics: u8,
    pub matrix_coeffs: u8,
    /// chroma_sample_loc_type for the top and bottom field.
    pub chroma_loc: Option<(u8, u8)>,
    pub neutral_chroma_indication: bool,
    /// The pictures are fields, not frames.
    pub field_seq: bool,
    pub frame_field_info_present: bool,
    /// Left, right, top, bottom, in the stream's units.
    pub default_display_window: Option<[u32; 4]>,
    pub timing: Option<Timing>,
    pub hrd: Option<Hrd>,
    pub restriction: Option<Restriction>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Timing {
    pub num_units_in_tick: u32,
    pub time_scale: u32,
    /// num_ticks_poc_diff_one_minus1, when the picture order follows the time.
    pub num_ticks_poc_diff_one_minus1: Option<u32>,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Hrd {
    pub nal_present: bool,
    pub vcl_present: bool,
    pub sub_pic: Option<SubPicHrd>,
    pub bit_rate_scale: u8,
    pub cpb_size_scale: u8,
    pub cpb_size_du_scale: u8,
    pub initial_cpb_removal_delay_length: u8,
    pub au_cpb_removal_delay_length: u8,
    pub dpb_output_delay_length: u8,
    pub sub_layers: Vec<SubLayerHrd>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SubPicHrd {
    pub tick_divisor_minus2: u8,
    pub du_cpb_removal_delay_increment_length: u8,
    pub sub_pic_cpb_params_in_pic_timing_sei: bool,
    pub dpb_output_delay_du_length: u8,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct SubLayerHrd {
    pub fixed_pic_rate_general: bool,
    pub fixed_pic_rate_within_cvs: bool,
    pub elemental_duration_in_tc_minus1: u32,
    pub low_delay: bool,
    pub cpb_cnt: u32,
    /// bit_rate_value_minus1, cpb_size_value_minus1 and cbr_flag per buffer, first for NAL and then
    /// for VCL.
    pub cpb: Vec<(u32, u32, bool)>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Restriction {
    pub tiles_fixed_structure: bool,
    pub motion_vectors_over_pic_boundaries: bool,
    pub restricted_ref_pic_lists: bool,
    pub min_spatial_segmentation_idc: u32,
    pub max_bytes_per_pic_denom: u8,
    pub max_bits_per_min_cu_denom: u8,
    pub log2_max_mv_length_horizontal: u8,
    pub log2_max_mv_length_vertical: u8,
}

/// The pixel shape for aspect_ratio_idc 1 to 16 (table E.1).
const SAR: [(u16, u16); 17] = [
    (0, 0), (1, 1), (12, 11), (10, 11), (16, 11), (40, 33), (24, 11), (20, 11), (32, 11), (80, 33), (18, 11),
    (15, 11), (64, 33), (160, 99), (4, 3), (3, 2), (2, 1),
];

impl Hrd {
    /// hrd_parameters( ) (E.2.2).
    pub(super) fn parse(b: &mut Bits, common: bool, max_sub_layers_minus1: u32) -> Res<Self> {
        let mut hrd = Hrd::default();
        if common {
            hrd.nal_present = b.flag()?;
            hrd.vcl_present = b.flag()?;
            if hrd.nal_present || hrd.vcl_present {
                if b.flag()? {
                    hrd.sub_pic = Some(SubPicHrd {
                        tick_divisor_minus2: b.bits(8)? as u8,
                        du_cpb_removal_delay_increment_length: 1 + b.bits(5)? as u8,
                        sub_pic_cpb_params_in_pic_timing_sei: b.flag()?,
                        dpb_output_delay_du_length: 1 + b.bits(5)? as u8,
                    });
                }
                hrd.bit_rate_scale = b.bits(4)? as u8;
                hrd.cpb_size_scale = b.bits(4)? as u8;
                if hrd.sub_pic.is_some() {
                    hrd.cpb_size_du_scale = b.bits(4)? as u8;
                }
                hrd.initial_cpb_removal_delay_length = 1 + b.bits(5)? as u8;
                hrd.au_cpb_removal_delay_length = 1 + b.bits(5)? as u8;
                hrd.dpb_output_delay_length = 1 + b.bits(5)? as u8;
            }
        }
        for _ in 0..=max_sub_layers_minus1 {
            let mut layer = SubLayerHrd { fixed_pic_rate_general: b.flag()?, cpb_cnt: 1, ..Default::default() };
            layer.fixed_pic_rate_within_cvs = layer.fixed_pic_rate_general || b.flag()?;
            if layer.fixed_pic_rate_within_cvs {
                layer.elemental_duration_in_tc_minus1 = b.ue_max(2047, "elemental_duration_in_tc_minus1")?;
            } else {
                layer.low_delay = b.flag()?;
            }
            if !layer.low_delay {
                layer.cpb_cnt = 1 + b.ue_max(31, "cpb_cnt_minus1")?;
            }
            for present in [hrd.nal_present, hrd.vcl_present] {
                for _ in 0..if present { layer.cpb_cnt } else { 0 } {
                    let (rate, size) = (b.ue()?, b.ue()?);
                    if hrd.sub_pic.is_some() {
                        b.ue()?;
                        b.ue()?;
                    }
                    layer.cpb.push((rate, size, b.flag()?));
                }
            }
            hrd.sub_layers.push(layer);
        }
        Ok(hrd)
    }
}

impl Vui {
    fn parse(b: &mut Bits, max_sub_layers_minus1: u32) -> Res<Self> {
        let mut vui =
            Vui { video_format: 5, colour_primaries: 2, transfer_characteristics: 2, matrix_coeffs: 2, ..Vui::default() };
        vui.aspect_ratio_info_present = b.flag()?;
        if vui.aspect_ratio_info_present {
            vui.aspect_ratio_idc = b.bits(8)? as u8;
            vui.sar = match vui.aspect_ratio_idc {
                255 => (b.bits(16)? as u16, b.bits(16)? as u16),
                idc => SAR.get(usize::from(idc)).copied().unwrap_or((0, 0)),
            };
        }
        if b.flag()? {
            vui.overscan_appropriate = Some(b.flag()?);
        }
        vui.video_signal_type_present = b.flag()?;
        if vui.video_signal_type_present {
            vui.video_format = b.bits(3)? as u8;
            vui.full_range = b.flag()?;
            vui.colour_description_present = b.flag()?;
            if vui.colour_description_present {
                vui.colour_primaries = b.bits(8)? as u8;
                vui.transfer_characteristics = b.bits(8)? as u8;
                vui.matrix_coeffs = b.bits(8)? as u8;
            }
        }
        if b.flag()? {
            let top = b.ue_max(5, "chroma_sample_loc_type_top_field")? as u8;
            vui.chroma_loc = Some((top, b.ue_max(5, "chroma_sample_loc_type_bottom_field")? as u8));
        }
        vui.neutral_chroma_indication = b.flag()?;
        vui.field_seq = b.flag()?;
        vui.frame_field_info_present = b.flag()?;
        if b.flag()? {
            let mut window = [0; 4];
            for edge in &mut window {
                *edge = b.ue_max(MAX_SIDE, "def_disp_win_offset")?;
            }
            vui.default_display_window = Some(window);
        }
        if b.flag()? {
            let (num_units_in_tick, time_scale) = (b.bits(32)?, b.bits(32)?);
            let num_ticks_poc_diff_one_minus1 = if b.flag()? { Some(b.ue()?) } else { None };
            vui.timing = Some(Timing { num_units_in_tick, time_scale, num_ticks_poc_diff_one_minus1 });
            if b.flag()? {
                vui.hrd = Some(Hrd::parse(b, true, max_sub_layers_minus1)?);
            }
        }
        if b.flag()? {
            vui.restriction = Some(Restriction {
                tiles_fixed_structure: b.flag()?,
                motion_vectors_over_pic_boundaries: b.flag()?,
                restricted_ref_pic_lists: b.flag()?,
                min_spatial_segmentation_idc: b.ue_max(4095, "min_spatial_segmentation_idc")?,
                max_bytes_per_pic_denom: b.ue_max(16, "max_bytes_per_pic_denom")? as u8,
                max_bits_per_min_cu_denom: b.ue_max(16, "max_bits_per_min_cu_denom")? as u8,
                log2_max_mv_length_horizontal: b.ue_max(16, "log2_max_mv_length_horizontal")? as u8,
                log2_max_mv_length_vertical: b.ue_max(16, "log2_max_mv_length_vertical")? as u8,
            });
        }
        Ok(vui)
    }
}

/// sps_range_extension( ) (7.3.2.2.2).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct SpsRange {
    pub transform_skip_rotation_enabled: bool,
    pub transform_skip_context_enabled: bool,
    pub implicit_rdpcm_enabled: bool,
    pub explicit_rdpcm_enabled: bool,
    pub extended_precision_processing: bool,
    pub intra_smoothing_disabled: bool,
    pub high_precision_offsets_enabled: bool,
    pub persistent_rice_adaptation_enabled: bool,
    pub cabac_bypass_alignment_enabled: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Pcm {
    pub bit_depth_luma: u8,
    pub bit_depth_chroma: u8,
    /// Log2MinIpcmCbSizeY and Log2MaxIpcmCbSizeY.
    pub log2_min_cb: u8,
    pub log2_max_cb: u8,
    pub loop_filter_disabled: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sps {
    /// The NAL unit it was read from, for chips that want it that way.
    pub raw: Raw,
    pub vps_id: u8,
    pub max_sub_layers: u8,
    pub temporal_id_nesting: bool,
    pub ptl: ProfileTierLevel,
    pub id: u8,
    pub chroma_format_idc: u8,
    pub separate_colour_plane: bool,
    /// pic_width_in_luma_samples and pic_height_in_luma_samples.
    pub width: u32,
    pub height: u32,
    /// The conf_win offsets: left, right, top, bottom, in the stream's units.
    pub conformance_window: Option<[u32; 4]>,
    pub bit_depth_luma: u8,
    pub bit_depth_chroma: u8,
    pub log2_max_poc_lsb: u8,
    pub sub_layer_ordering_info_present: bool,
    /// sps_max_dec_pic_buffering_minus1 + 1, sps_max_num_reorder_pics and
    /// sps_max_latency_increase_plus1 for each layer.
    pub ordering: Vec<(u8, u8, u32)>,
    /// MinCbLog2SizeY, CtbLog2SizeY, MinTbLog2SizeY and MaxTbLog2SizeY.
    pub log2_min_cb: u8,
    pub log2_ctb: u8,
    pub log2_min_tb: u8,
    pub log2_max_tb: u8,
    pub max_transform_hierarchy_depth_inter: u8,
    pub max_transform_hierarchy_depth_intra: u8,
    pub scaling_list_enabled: bool,
    /// Lists that are in the sequence. If they are missing the default lists apply.
    pub scaling_list: Option<Box<ScalingList>>,
    pub amp_enabled: bool,
    pub sample_adaptive_offset_enabled: bool,
    pub pcm: Option<Pcm>,
    pub short_term_rps: Vec<ShortTermRps>,
    pub long_term_ref_pics_present: bool,
    /// lt_ref_pic_poc_lsb_sps and used_by_curr_pic_lt_sps_flag.
    pub long_term_sps: Vec<(u32, bool)>,
    pub temporal_mvp_enabled: bool,
    pub strong_intra_smoothing_enabled: bool,
    pub vui: Option<Vui>,
    pub range: SpsRange,
    /// The sps_extension_4bits bits and the flags of the other extensions that were in the stream.
    pub extension_flags: u8,
}

impl Sps {
    /// Parses a whole NAL unit of type 33, with its header.
    pub fn parse(nal: &[u8]) -> Res<Self> {
        let mut bits = Bits::new(nal.get(2..).ok_or(Fault::End)?);
        let b = &mut bits;
        let vps_id = b.bits(4)? as u8;
        let max_sub_layers_minus1 = b.bits(3)?;
        if max_sub_layers_minus1 > 6 {
            return Err(Fault::Invalid("sps_max_sub_layers_minus1"));
        }
        let temporal_id_nesting = b.flag()?;
        let ptl = ProfileTierLevel::parse(b, max_sub_layers_minus1)?;
        let id = b.ue_max(15, "sps_seq_parameter_set_id")? as u8;
        let chroma_format_idc = b.ue_max(3, "chroma_format_idc")? as u8;
        let separate_colour_plane = chroma_format_idc == 3 && b.flag()?;
        let width = b.ue_max(MAX_SIDE, "pic_width_in_luma_samples")?;
        let height = b.ue_max(MAX_SIDE, "pic_height_in_luma_samples")?;
        if width == 0 || height == 0 {
            return Err(Fault::Invalid("pic_width_in_luma_samples"));
        }
        if u64::from(width) * u64::from(height) > MAX_LUMA_SAMPLES {
            return Err(Fault::Unsupported("picture size"));
        }
        let mut conformance_window = None;
        if b.flag()? {
            let mut window = [0; 4];
            for edge in &mut window {
                *edge = b.ue_max(MAX_SIDE, "conf_win_offset")?;
            }
            conformance_window = Some(window);
        }
        let bit_depth_luma = 8 + b.ue_max(8, "bit_depth_luma_minus8")? as u8;
        let bit_depth_chroma = 8 + b.ue_max(8, "bit_depth_chroma_minus8")? as u8;
        let log2_max_poc_lsb = 4 + b.ue_max(12, "log2_max_pic_order_cnt_lsb_minus4")? as u8;
        let sub_layer_ordering_info_present = b.flag()?;
        let layers = max_sub_layers_minus1 as usize + 1;
        let mut ordering = vec![(0, 0, 0); layers];
        let first = if sub_layer_ordering_info_present { 0 } else { layers - 1 };
        for i in first..layers {
            let buffering = 1 + b.ue_max(15, "sps_max_dec_pic_buffering_minus1")? as u8;
            let reorder = b.ue_max(u32::from(buffering) - 1, "sps_max_num_reorder_pics")? as u8;
            ordering[i] = (buffering, reorder, b.ue_max(u32::MAX - 1, "sps_max_latency_increase_plus1")?);
        }
        for i in 0..first {
            ordering[i] = ordering[first];
        }
        let log2_min_cb = 3 + b.ue_max(3, "log2_min_luma_coding_block_size_minus3")? as u8;
        let log2_ctb = log2_min_cb + b.ue_max(3, "log2_diff_max_min_luma_coding_block_size")? as u8;
        // The profiles allow 16 to 64.
        if !(4..=6).contains(&log2_ctb) {
            return Err(Fault::Invalid("log2_diff_max_min_luma_coding_block_size"));
        }
        let min_cb = 1u32 << log2_min_cb;
        if width % min_cb != 0 || height % min_cb != 0 {
            return Err(Fault::Invalid("pic_width_in_luma_samples"));
        }
        let log2_min_tb = 2 + b.ue_max(3, "log2_min_luma_transform_block_size_minus2")? as u8;
        if log2_min_tb >= log2_min_cb {
            return Err(Fault::Invalid("log2_min_luma_transform_block_size_minus2"));
        }
        let log2_max_tb = log2_min_tb + b.ue_max(3, "log2_diff_max_min_luma_transform_block_size")? as u8;
        if log2_max_tb > log2_ctb.min(5) {
            return Err(Fault::Invalid("log2_diff_max_min_luma_transform_block_size"));
        }
        let deepest = u32::from(log2_ctb - log2_min_tb);
        let max_transform_hierarchy_depth_inter = b.ue_max(deepest, "max_transform_hierarchy_depth_inter")? as u8;
        let max_transform_hierarchy_depth_intra = b.ue_max(deepest, "max_transform_hierarchy_depth_intra")? as u8;
        let scaling_list_enabled = b.flag()?;
        let mut scaling_list = None;
        if scaling_list_enabled && b.flag()? {
            scaling_list = Some(Box::new(ScalingList::parse(b)?));
        }
        let amp_enabled = b.flag()?;
        let sample_adaptive_offset_enabled = b.flag()?;
        let mut pcm = None;
        if b.flag()? {
            let bit_depth = (1 + b.bits(4)? as u8, 1 + b.bits(4)? as u8);
            let log2_min = 3 + b.ue_max(2, "log2_min_pcm_luma_coding_block_size_minus3")? as u8;
            let log2_max = log2_min + b.ue_max(2, "log2_diff_max_min_pcm_luma_coding_block_size")? as u8;
            if bit_depth.0 > bit_depth_luma || (chroma_format_idc != 0 && bit_depth.1 > bit_depth_chroma) {
                return Err(Fault::Invalid("pcm_sample_bit_depth"));
            }
            if log2_min < log2_min_cb.min(5) || log2_max > log2_ctb.min(5) {
                return Err(Fault::Invalid("log2_min_pcm_luma_coding_block_size_minus3"));
            }
            pcm = Some(Pcm {
                bit_depth_luma: bit_depth.0,
                bit_depth_chroma: bit_depth.1,
                log2_min_cb: log2_min,
                log2_max_cb: log2_max,
                loop_filter_disabled: b.flag()?,
            });
        }
        let count = b.ue_max(64, "num_short_term_ref_pic_sets")? as usize;
        let mut short_term_rps = Vec::with_capacity(count);
        for i in 0..count {
            // The size of the picture memory sets the limit, but streams that go too far can still be
            // decoded.
            let rps = ShortTermRps::parse(b, i, count, &short_term_rps, 16)?;
            short_term_rps.push(rps);
        }
        let long_term_ref_pics_present = b.flag()?;
        let mut long_term_sps = Vec::new();
        if long_term_ref_pics_present {
            for _ in 0..b.ue_max(32, "num_long_term_ref_pics_sps")? {
                long_term_sps.push((b.bits(u32::from(log2_max_poc_lsb))?, b.flag()?));
            }
        }
        let temporal_mvp_enabled = b.flag()?;
        let strong_intra_smoothing_enabled = b.flag()?;
        let vui = if b.flag()? { Some(Vui::parse(b, max_sub_layers_minus1)?) } else { None };
        let mut range = SpsRange::default();
        let mut extension_flags = 0;
        if b.flag()? {
            extension_flags = b.bits(8)? as u8;
            if extension_flags & 0x80 != 0 {
                range = SpsRange {
                    transform_skip_rotation_enabled: b.flag()?,
                    transform_skip_context_enabled: b.flag()?,
                    implicit_rdpcm_enabled: b.flag()?,
                    explicit_rdpcm_enabled: b.flag()?,
                    extended_precision_processing: b.flag()?,
                    intra_smoothing_disabled: b.flag()?,
                    high_precision_offsets_enabled: b.flag()?,
                    persistent_rice_adaptation_enabled: b.flag()?,
                    cabac_bypass_alignment_enabled: b.flag()?,
                };
            }
            // Multiple layers: one bit (F.7.3.2.2.4).
            if extension_flags & 0x40 != 0 {
                b.flag()?;
            }
            if extension_flags & 0x20 != 0 {
                return Err(Fault::Unsupported("the 3D extension"));
            }
            // Screen content (7.3.2.2.3): fine as long as none of it is used.
            if extension_flags & 0x10 != 0 {
                let (curr_pic_ref, palette) = (b.flag()?, b.flag()?);
                if curr_pic_ref || palette || b.bits(2)? != 0 || b.flag()? {
                    return Err(Fault::Unsupported("the extension for screen content"));
                }
            }
        }
        Ok(Sps {
            raw: nal.into(),
            vps_id,
            max_sub_layers: layers as u8,
            temporal_id_nesting,
            ptl,
            id,
            chroma_format_idc,
            separate_colour_plane,
            width,
            height,
            conformance_window,
            bit_depth_luma,
            bit_depth_chroma,
            log2_max_poc_lsb,
            sub_layer_ordering_info_present,
            ordering,
            log2_min_cb,
            log2_ctb,
            log2_min_tb,
            log2_max_tb,
            max_transform_hierarchy_depth_inter,
            max_transform_hierarchy_depth_intra,
            scaling_list_enabled,
            scaling_list,
            amp_enabled,
            sample_adaptive_offset_enabled,
            pcm,
            short_term_rps,
            long_term_ref_pics_present,
            long_term_sps,
            temporal_mvp_enabled,
            strong_intra_smoothing_enabled,
            vui,
            range,
            extension_flags,
        })
    }

    /// ChromaArrayType.
    pub fn chroma_array_type(&self) -> u8 {
        if self.separate_colour_plane { 0 } else { self.chroma_format_idc }
    }

    /// Log2 of SubWidthC and SubHeightC (table 6-1) for ChromaArrayType.
    pub fn chroma_shift(&self) -> (u32, u32) {
        match self.chroma_array_type() {
            1 => (1, 1),
            2 => (1, 0),
            _ => (0, 0),
        }
    }

    /// PicWidthInCtbsY and PicHeightInCtbsY.
    pub fn ctb_size(&self) -> (u32, u32) {
        let ctb = 1u32 << self.log2_ctb;
        (self.width.div_ceil(ctb), self.height.div_ceil(ctb))
    }

    /// PicSizeInCtbsY.
    pub fn ctb_count(&self) -> u32 {
        let (width, height) = self.ctb_size();
        width * height
    }

    /// The unit the windows are counted in (SubWidthC and SubHeightC).
    fn window_unit(&self) -> (u32, u32) {
        match self.chroma_format_idc {
            1 => (2, 2),
            2 => (2, 1),
            _ => (1, 1),
        }
    }

    /// The part to show: x, y, width and height in pixels. A window that leaves nothing does not
    /// count.
    pub fn visible(&self) -> (u32, u32, u32, u32) {
        let (unit_x, unit_y) = self.window_unit();
        let [left, right, top, bottom] = self.conformance_window.unwrap_or([0; 4]);
        let (x, y) = (u64::from(unit_x) * u64::from(left), u64::from(unit_y) * u64::from(top));
        let (cut_x, cut_y) = (x + u64::from(unit_x) * u64::from(right), y + u64::from(unit_y) * u64::from(bottom));
        if cut_x >= u64::from(self.width) || cut_y >= u64::from(self.height) {
            return (0, 0, self.width, self.height);
        }
        (x as u32, y as u32, self.width - cut_x as u32, self.height - cut_y as u32)
    }

    /// The size of the picture memory, how many pictures can change places, and
    /// SpsMaxLatencyPictures, for the highest layer.
    pub fn dpb_size(&self) -> usize {
        usize::from(self.ordering[self.ordering.len() - 1].0)
    }

    pub fn reorder_pics(&self) -> usize {
        usize::from(self.ordering[self.ordering.len() - 1].1)
    }

    pub fn max_latency_pics(&self) -> Option<u32> {
        let (_, reorder, latency) = self.ordering[self.ordering.len() - 1];
        (latency != 0).then(|| u32::from(reorder).saturating_add(latency - 1))
    }

    /// Pictures per second as numerator and denominator, if the timing is in the stream.
    pub fn frame_rate(&self) -> Option<(u32, u32)> {
        let timing = self.vui.as_ref()?.timing?;
        (timing.num_units_in_tick > 0 && timing.time_scale > 0).then_some((timing.time_scale, timing.num_units_in_tick))
    }

    /// What we cannot decode, although it could be parsed.
    pub fn unsupported(&self) -> Option<&'static str> {
        if self.separate_colour_plane {
            Some("separate color planes")
        } else if self.range.extended_precision_processing {
            Some("extended precision")
        } else if self.bit_depth_luma > 12 || self.bit_depth_chroma > 12 {
            Some("more than 12 bits")
        } else {
            None
        }
    }
}
