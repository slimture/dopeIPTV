//! The mock driver's decoding: parameters and pictures are built only from what
//! Vulkan gets (StdVideo and the slices), and are decoded by our software.
use dopeplayer::video::gpu::vk::*;
use dopeplayer::video::{Picture as Shared, Pixels, Samples, av1, h264, hevc, vp9};
use dopeplayer::video::card::Event;
use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::Arc;

type Res<T> = Result<T, String>;

fn list<'a, T>(data: *const T, count: impl Into<u64>) -> &'a [T] {
    let count = count.into() as usize;
    // SAFETY: the caller of Vulkan promises that there are this many there.
    if count == 0 || data.is_null() { &[] } else { unsafe { std::slice::from_raw_parts(data, count) } }
}

fn get<'a, T>(data: *const T, what: &str) -> Res<&'a T> {
    // SAFETY: as above.
    unsafe { data.as_ref() }.ok_or(format!("{what} saknas"))
}

/// The parameters in a VkVideoSessionParametersKHR.
pub enum Parameters {
    H264(Arc<h264::Sps>, Arc<h264::Pps>),
    Hevc(Arc<hevc::Sps>, Arc<hevc::Pps>),
    Av1(Box<(StdVideoAV1SequenceHeader, StdVideoAV1ColorConfig, Option<StdVideoAV1TimingInfo>)>),
    /// VP9 has none.
    None,
}

// SAFETY: the pointers in the sequence header are never read.
unsafe impl Send for Parameters {}
unsafe impl Sync for Parameters {}

impl Parameters {
    /// Do they say the same thing?
    pub fn same(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::H264(a, b), Self::H264(c, d)) => a == c && b == d,
            (Self::Hevc(a, b), Self::Hevc(c, d)) => a == c && b == d,
            (Self::Av1(a), Self::Av1(b)) => {
                let head = |s: &StdVideoAV1SequenceHeader| (s.flags, s.seq_profile, s.max_frame_width_minus_1, s.max_frame_height_minus_1, s.order_hint_bits_minus_1, s.pColorConfig);
                let colour = |c: &StdVideoAV1ColorConfig| (c.flags, c.BitDepth, c.subsampling_x, c.subsampling_y, c.color_primaries, c.transfer_characteristics, c.matrix_coefficients);
                let timing = |t: &StdVideoAV1TimingInfo| (t.flags, t.num_units_in_display_tick, t.time_scale, t.num_ticks_per_picture_minus_1);
                head(&a.0) == head(&b.0) && colour(&a.1) == colour(&b.1) && a.2.as_ref().map(timing) == b.2.as_ref().map(timing)
            }
            (Self::None, Self::None) => true,
            _ => false,
        }
    }
}

pub fn av1_parameters(info: &VkVideoDecodeAV1SessionParametersCreateInfoKHR) -> Res<Parameters> {
    let s = get(info.pStdSequenceHeader, "pStdSequenceHeader")?;
    // SAFETY: as above.
    let timing = unsafe { s.pTimingInfo.as_ref() }.copied();
    Ok(Parameters::Av1(Box::new((*s, *get(s.pColorConfig, "pColorConfig")?, timing))))
}

fn h264_lists(lists: *const StdVideoH264ScalingLists) -> Option<h264::sps::ScalingLists> {
    // SAFETY: as above.
    let lists = unsafe { lists.as_ref() }?;
    assert_eq!((lists.scaling_list_present_mask, lists.use_default_scaling_matrix_mask), (0xff, 0), "låtsaskortet vill ha färdiga listor");
    Some(h264::sps::ScalingLists { l4x4: lists.ScalingList4x4, l8x8: lists.ScalingList8x8 })
}

const H264_LEVELS: [u8; 19] = [10, 11, 12, 13, 20, 21, 22, 30, 31, 32, 40, 41, 42, 50, 51, 52, 60, 61, 62];
const HEVC_LEVELS: [u8; 13] = [30, 60, 63, 90, 93, 120, 123, 150, 153, 156, 180, 183, 186];

pub fn h264_parameters(info: &VkVideoDecodeH264SessionParametersCreateInfoKHR) -> Res<Parameters> {
    use StdVideoH264PpsFlags as P;
    use StdVideoH264SpsFlags as S;
    let add = get(info.pParametersAddInfo, "pParametersAddInfo")?;
    if (add.stdSPSCount, add.stdPPSCount) != (1, 1) || info.maxStdSPSCount < 1 || info.maxStdPPSCount < 1 {
        return Err("en SPS och en PPS väntades".into());
    }
    let (s, p) = (get(add.pStdSPSs, "SPS")?, get(add.pStdPPSs, "PPS")?);
    if p.seq_parameter_set_id != s.seq_parameter_set_id {
        return Err("PPS hör till en annan SPS".into());
    }
    let has = |mask| s.flags.0 & mask != 0;
    let flat = || h264::sps::ScalingLists { l4x4: [[16; 16]; 6], l8x8: [[16; 64]; 6] };
    let scaling = h264_lists(s.pScalingLists);
    if scaling.is_some() != has(S::seq_scaling_matrix_present_flag) {
        return Err("pScalingLists och flaggan stämmer inte".into());
    }
    let sets = [S::constraint_set0_flag, S::constraint_set1_flag, S::constraint_set2_flag, S::constraint_set3_flag, S::constraint_set4_flag, S::constraint_set5_flag];
    let sps = h264::Sps {
        profile_idc: s.profile_idc as u8,
        constraint_flags: sets.iter().enumerate().map(|(n, &mask)| u8::from(has(mask)) << (7 - n)).sum(),
        level_idc: *H264_LEVELS.get(s.level_idc as usize).ok_or("level_idc")?,
        id: s.seq_parameter_set_id,
        chroma_format_idc: s.chroma_format_idc as u8,
        separate_colour_plane: false,
        bit_depth_luma: 8 + s.bit_depth_luma_minus8,
        bit_depth_chroma: 8 + s.bit_depth_chroma_minus8,
        qpprime_y_zero_transform_bypass: has(S::qpprime_y_zero_transform_bypass_flag),
        scaling_matrix_present: scaling.is_some(),
        scaling: scaling.unwrap_or_else(flat),
        log2_max_frame_num: 4 + s.log2_max_frame_num_minus4,
        pic_order_cnt_type: s.pic_order_cnt_type as u8,
        log2_max_pic_order_cnt_lsb: 4 + s.log2_max_pic_order_cnt_lsb_minus4,
        delta_pic_order_always_zero: has(S::delta_pic_order_always_zero_flag),
        offset_for_non_ref_pic: s.offset_for_non_ref_pic,
        offset_for_top_to_bottom_field: s.offset_for_top_to_bottom_field,
        offset_for_ref_frame: list(s.pOffsetForRefFrame, s.num_ref_frames_in_pic_order_cnt_cycle).to_vec(),
        max_num_ref_frames: s.max_num_ref_frames,
        gaps_in_frame_num_value_allowed: has(S::gaps_in_frame_num_value_allowed_flag),
        pic_width_in_mbs: 1 + s.pic_width_in_mbs_minus1,
        pic_height_in_map_units: 1 + s.pic_height_in_map_units_minus1,
        frame_mbs_only: has(S::frame_mbs_only_flag),
        mb_adaptive_frame_field: has(S::mb_adaptive_frame_field_flag),
        direct_8x8_inference: has(S::direct_8x8_inference_flag),
        frame_cropping: has(S::frame_cropping_flag),
        crop: [s.frame_crop_left_offset, s.frame_crop_right_offset, s.frame_crop_top_offset, s.frame_crop_bottom_offset],
        vui: None,
        raw: Default::default(),
    };
    let has = |mask| p.flags.0 & mask != 0;
    let own = h264_lists(p.pScalingLists);
    if own.is_some() != has(P::pic_scaling_matrix_present_flag) {
        return Err("bildens pScalingLists och flaggan stämmer inte".into());
    }
    let pps = h264::Pps {
        id: p.pic_parameter_set_id,
        sps_id: p.seq_parameter_set_id,
        entropy_coding_mode: has(P::entropy_coding_mode_flag),
        bottom_field_pic_order_in_frame_present: has(P::bottom_field_pic_order_in_frame_present_flag),
        slice_groups: None,
        num_ref_idx_default_active: [1 + p.num_ref_idx_l0_default_active_minus1, 1 + p.num_ref_idx_l1_default_active_minus1],
        weighted_pred: has(P::weighted_pred_flag),
        weighted_bipred_idc: p.weighted_bipred_idc as u8,
        pic_init_qp_minus26: p.pic_init_qp_minus26,
        pic_init_qs_minus26: p.pic_init_qs_minus26,
        chroma_qp_index_offset: p.chroma_qp_index_offset,
        deblocking_filter_control_present: has(P::deblocking_filter_control_present_flag),
        constrained_intra_pred: has(P::constrained_intra_pred_flag),
        redundant_pic_cnt_present: has(P::redundant_pic_cnt_present_flag),
        transform_8x8_mode: has(P::transform_8x8_mode_flag),
        scaling_matrix_present: own.is_some(),
        scaling: own.unwrap_or_else(|| sps.scaling.clone()),
        second_chroma_qp_index_offset: p.second_chroma_qp_index_offset,
        raw: Default::default(),
    };
    Ok(Parameters::H264(Arc::new(sps), Arc::new(pps)))
}

fn hevc_lists(lists: *const StdVideoH265ScalingLists) -> Option<Box<hevc::sps::ScalingList>> {
    // SAFETY: as above.
    let lists = unsafe { lists.as_ref() }?;
    let mut out = hevc::sps::ScalingList::default();
    for m in 0..6 {
        out.lists[0][m][..16].copy_from_slice(&lists.ScalingList4x4[m]);
        (out.lists[1][m], out.lists[2][m], out.dc[0][m]) = (lists.ScalingList8x8[m], lists.ScalingList16x16[m], lists.ScalingListDCCoef16x16[m]);
    }
    for m in 0..2 {
        (out.lists[3][3 * m], out.dc[1][3 * m]) = (lists.ScalingList32x32[m], lists.ScalingListDCCoef32x32[m]);
    }
    Some(Box::new(out))
}

fn hevc_set(set: &StdVideoH265ShortTermRefPicSet) -> hevc::sps::ShortTermRps {
    assert_eq!(set.flags.0, 0, "låtsaskortet vill ha uppsättningarna färdiga");
    let mut out = hevc::sps::ShortTermRps { num_negative: set.num_negative_pics.into(), ..Default::default() };
    for (steps, used, count, sign) in [
        (&set.delta_poc_s0_minus1, set.used_by_curr_pic_s0_flag, set.num_negative_pics, -1),
        (&set.delta_poc_s1_minus1, set.used_by_curr_pic_s1_flag, set.num_positive_pics, 1),
    ] {
        let mut at = 0;
        for i in 0..usize::from(count) {
            at += sign * (1 + i32::from(steps[i]));
            out.delta_poc.push(at);
            out.used.push(used >> i & 1 != 0);
        }
    }
    out
}

pub fn hevc_parameters(info: &VkVideoDecodeH265SessionParametersCreateInfoKHR) -> Res<Parameters> {
    use StdVideoH265PpsFlags as P;
    use StdVideoH265SpsFlags as S;
    let add = get(info.pParametersAddInfo, "pParametersAddInfo")?;
    if (add.stdVPSCount, add.stdSPSCount, add.stdPPSCount) != (1, 1, 1) {
        return Err("en av varje väntades".into());
    }
    let (v, s, p) = (get(add.pStdVPSs, "VPS")?, get(add.pStdSPSs, "SPS")?, get(add.pStdPPSs, "PPS")?);
    if (p.pps_seq_parameter_set_id, p.sps_video_parameter_set_id, s.sps_video_parameter_set_id) != (s.sps_seq_parameter_set_id, v.vps_video_parameter_set_id, v.vps_video_parameter_set_id) {
        return Err("parametrarna hör inte ihop".into());
    }
    get(v.pDecPicBufMgr, "VPS pDecPicBufMgr")?;
    get(v.pProfileTierLevel, "VPS pProfileTierLevel")?;
    let (tier, buffers) = (get(s.pProfileTierLevel, "SPS pProfileTierLevel")?, get(s.pDecPicBufMgr, "SPS pDecPicBufMgr")?);
    let has = |mask| s.flags.0 & mask != 0;
    // SAFETY: as above.
    let long = unsafe { s.pLongTermRefPicsSps.as_ref() }.copied().unwrap_or_default();
    let min_cb = 3 + s.log2_min_luma_coding_block_size_minus3;
    let min_tb = 2 + s.log2_min_luma_transform_block_size_minus2;
    let min_pcm = 3 + s.log2_min_pcm_luma_coding_block_size_minus3;
    let layers = 1 + s.sps_max_sub_layers_minus1;
    let sps = hevc::Sps {
        raw: Default::default(),
        vps_id: s.sps_video_parameter_set_id,
        max_sub_layers: layers,
        temporal_id_nesting: has(S::sps_temporal_id_nesting_flag),
        ptl: hevc::sps::ProfileTierLevel { profile_idc: tier.general_profile_idc as u8, level_idc: HEVC_LEVELS[tier.general_level_idc as usize], ..Default::default() },
        id: s.sps_seq_parameter_set_id,
        chroma_format_idc: s.chroma_format_idc as u8,
        separate_colour_plane: false,
        width: s.pic_width_in_luma_samples,
        height: s.pic_height_in_luma_samples,
        conformance_window: has(S::conformance_window_flag).then_some([s.conf_win_left_offset, s.conf_win_right_offset, s.conf_win_top_offset, s.conf_win_bottom_offset]),
        bit_depth_luma: 8 + s.bit_depth_luma_minus8,
        bit_depth_chroma: 8 + s.bit_depth_chroma_minus8,
        log2_max_poc_lsb: 4 + s.log2_max_pic_order_cnt_lsb_minus4,
        sub_layer_ordering_info_present: has(S::sps_sub_layer_ordering_info_present_flag),
        ordering: (0..usize::from(layers)).map(|i| (1 + buffers.max_dec_pic_buffering_minus1[i], buffers.max_num_reorder_pics[i], buffers.max_latency_increase_plus1[i])).collect(),
        log2_min_cb: min_cb,
        log2_ctb: min_cb + s.log2_diff_max_min_luma_coding_block_size,
        log2_min_tb: min_tb,
        log2_max_tb: min_tb + s.log2_diff_max_min_luma_transform_block_size,
        max_transform_hierarchy_depth_inter: s.max_transform_hierarchy_depth_inter,
        max_transform_hierarchy_depth_intra: s.max_transform_hierarchy_depth_intra,
        scaling_list_enabled: has(S::scaling_list_enabled_flag),
        scaling_list: hevc_lists(s.pScalingLists).filter(|_| has(S::sps_scaling_list_data_present_flag)),
        amp_enabled: has(S::amp_enabled_flag),
        sample_adaptive_offset_enabled: has(S::sample_adaptive_offset_enabled_flag),
        pcm: has(S::pcm_enabled_flag).then_some(hevc::sps::Pcm {
            bit_depth_luma: 1 + s.pcm_sample_bit_depth_luma_minus1,
            bit_depth_chroma: 1 + s.pcm_sample_bit_depth_chroma_minus1,
            log2_min_cb: min_pcm,
            log2_max_cb: min_pcm + s.log2_diff_max_min_pcm_luma_coding_block_size,
            loop_filter_disabled: has(S::pcm_loop_filter_disabled_flag),
        }),
        short_term_rps: list(s.pShortTermRefPicSet, s.num_short_term_ref_pic_sets).iter().map(hevc_set).collect(),
        long_term_ref_pics_present: has(S::long_term_ref_pics_present_flag),
        long_term_sps: (0..usize::from(s.num_long_term_ref_pics_sps)).map(|i| (long.lt_ref_pic_poc_lsb_sps[i], long.used_by_curr_pic_lt_sps_flag >> i & 1 != 0)).collect(),
        temporal_mvp_enabled: has(S::sps_temporal_mvp_enabled_flag),
        strong_intra_smoothing_enabled: has(S::strong_intra_smoothing_enabled_flag),
        vui: None,
        range: Default::default(),
        extension_flags: 0,
    };
    let has = |mask| p.flags.0 & mask != 0;
    let (width, height) = sps.ctb_size();
    let bounds = |steps: &[u16], end| {
        let mut out = vec![0];
        out.extend(steps.iter().scan(0, |at, &step| {
            *at += 1 + u32::from(step);
            Some(*at)
        }));
        out.push(end);
        out
    };
    let columns = bounds(&p.column_width_minus1[..p.num_tile_columns_minus1.into()], width);
    let rows = bounds(&p.row_height_minus1[..p.num_tile_rows_minus1.into()], height);
    let pps = hevc::Pps {
        raw: Default::default(),
        id: p.pps_pic_parameter_set_id,
        sps_id: p.pps_seq_parameter_set_id,
        dependent_slice_segments_enabled: has(P::dependent_slice_segments_enabled_flag),
        output_flag_present: has(P::output_flag_present_flag),
        num_extra_slice_header_bits: p.num_extra_slice_header_bits,
        sign_data_hiding_enabled: has(P::sign_data_hiding_enabled_flag),
        cabac_init_present: has(P::cabac_init_present_flag),
        num_ref_idx_default_active: [1 + p.num_ref_idx_l0_default_active_minus1, 1 + p.num_ref_idx_l1_default_active_minus1],
        init_qp: 26 + p.init_qp_minus26,
        constrained_intra_pred: has(P::constrained_intra_pred_flag),
        transform_skip_enabled: has(P::transform_skip_enabled_flag),
        cu_qp_delta_enabled: has(P::cu_qp_delta_enabled_flag),
        diff_cu_qp_delta_depth: p.diff_cu_qp_delta_depth,
        cb_qp_offset: p.pps_cb_qp_offset,
        cr_qp_offset: p.pps_cr_qp_offset,
        slice_chroma_qp_offsets_present: has(P::pps_slice_chroma_qp_offsets_present_flag),
        weighted_pred: has(P::weighted_pred_flag),
        weighted_bipred: has(P::weighted_bipred_flag),
        transquant_bypass_enabled: has(P::transquant_bypass_enabled_flag),
        tiles_enabled: has(P::tiles_enabled_flag),
        entropy_coding_sync_enabled: has(P::entropy_coding_sync_enabled_flag),
        tiles: hevc::pps::Tiles::new(&sps, columns, rows, has(P::uniform_spacing_flag), has(P::loop_filter_across_tiles_enabled_flag)),
        loop_filter_across_slices_enabled: has(P::pps_loop_filter_across_slices_enabled_flag),
        deblocking_filter_control_present: has(P::deblocking_filter_control_present_flag),
        deblocking_filter_override_enabled: has(P::deblocking_filter_override_enabled_flag),
        deblocking_filter_disabled: has(P::pps_deblocking_filter_disabled_flag),
        beta_offset_div2: p.pps_beta_offset_div2,
        tc_offset_div2: p.pps_tc_offset_div2,
        scaling_list: hevc_lists(p.pScalingLists).filter(|_| has(P::pps_scaling_list_data_present_flag)),
        lists_modification_present: has(P::lists_modification_present_flag),
        log2_parallel_merge_level: 2 + p.log2_parallel_merge_level_minus2,
        slice_segment_header_extension_present: has(P::slice_segment_header_extension_present_flag),
        range: Default::default(),
    };
    Ok(Parameters::Hevc(Arc::new(sps), Arc::new(pps)))
}

/// A reference: the number of the surface, its slot, and what is said about it.
#[derive(Clone, Copy)]
pub struct Reference {
    pub id: u32,
    pub slot: i32,
    pub h264: StdVideoDecodeH264ReferenceInfo,
    pub hevc: StdVideoDecodeH265ReferenceInfo,
    pub av1: StdVideoDecodeAV1ReferenceInfo,
}

#[derive(Clone)]
pub enum Std {
    H264(StdVideoDecodeH264PictureInfo),
    Hevc(StdVideoDecodeH265PictureInfo),
    Vp9(Vp9Std),
    Av1(Box<Av1Std>),
}

/// What a picture in VP9 gets, with what the header points to.
#[derive(Clone, Copy)]
pub struct Vp9Std {
    info: StdVideoDecodeVP9PictureInfo,
    colour: StdVideoVP9ColorConfig,
    filter: StdVideoVP9LoopFilter,
    segments: StdVideoVP9Segmentation,
    slots: [i32; 3],
    starts: [u32; 3],
}

// SAFETY: the pointers in `info` are never read.
unsafe impl Send for Vp9Std {}

impl Vp9Std {
    pub fn new(p: &VkVideoDecodeVP9PictureInfoKHR) -> Res<Self> {
        let info = *get(p.pStdPictureInfo, "pStdPictureInfo")?;
        let (colour, filter, segments) = (get(info.pColorConfig, "pColorConfig")?, get(info.pLoopFilter, "pLoopFilter")?, get(info.pSegmentation, "pSegmentation")?);
        Ok(Self { info, colour: *colour, filter: *filter, segments: *segments, slots: p.referenceNameSlotIndices, starts: [p.uncompressedHeaderOffset, p.compressedHeaderOffset, p.tilesOffset] })
    }

    /// Does Vulkan say the same thing as the picture's own header?
    fn check(&self, picture: &vp9::Coded) -> Res<()> {
        use {StdVideoDecodeVP9PictureInfoFlags as P, StdVideoVP9LoopFilterFlags as L, StdVideoVP9SegmentationFlags as S};
        let (h, i, f, s) = (&picture.header, &self.info, &self.filter, &self.segments);
        let flag = |mask| i.flags.0 & mask != 0;
        let filter = |mask| f.flags.0 & mask != 0;
        let segment = |mask| s.flags.0 & mask != 0;
        let own = &h.segmentation;
        let bias = [1, 2, 3].map(|n| i.ref_frame_sign_bias_mask >> n & 1 != 0);
        let features = std::array::from_fn::<_, 8, _>(|n| {
            let data = |k: usize| (s.FeatureEnabled[n] >> k & 1 != 0).then_some(s.FeatureData[n][k]);
            vp9::Segment { quant: data(0), filter: data(1), reference: data(2).map(|v| v as u8), skip: data(3).is_some() }
        });
        let list = [
            ("flaggor", flag(P::error_resilient_mode) == h.error_resilient && flag(P::intra_only) == (h.intra && !h.key) && flag(P::allow_high_precision_mv) == h.high_precision),
            ("sammanhang", flag(P::refresh_frame_context) == h.refresh_context && flag(P::frame_parallel_decoding_mode) == h.parallel && i.frame_context_idx == h.context),
            ("visning", flag(P::show_frame) == h.show && flag(P::UsePrevFrameMvs) == picture.use_motion),
            ("sort", i.profile == h.profile as i32 && (i.frame_type == STD_VIDEO_VP9_FRAME_TYPE_KEY) == h.key && i.refresh_frame_flags == h.refresh),
            ("nollställning", i.reset_frame_context == h.reset_code && (h.reset_contexts == 0 || h.key || h.error_resilient || i.reset_frame_context >= 2)),
            ("riktning", bias == h.sign_bias[1..] && i.ref_frame_sign_bias_mask & 0xf1 == 0),
            ("filter", i.interpolation_filter == h.filter.into()),
            ("steg", (i.base_q_idx, i.delta_q_y_dc, i.delta_q_uv_dc, i.delta_q_uv_ac) == (h.base_quant, h.y_dc, h.uv_dc, h.uv_ac)),
            ("rutor", (i.tile_cols_log2, i.tile_rows_log2) == h.tiles),
            ("färger", (self.colour.BitDepth, self.colour.subsampling_x, self.colour.subsampling_y) == (h.format.depth, 1, 1) && self.colour.color_space == h.colour as i32 && (self.colour.flags.0 == 1) == h.full_range),
            ("kanter", (f.loop_filter_level, f.loop_filter_sharpness, f.loop_filter_ref_deltas, f.loop_filter_mode_deltas) == (h.loop_filter.level, h.loop_filter.sharpness, h.loop_filter.reference, h.loop_filter.mode)),
            ("kanternas skillnader", filter(L::loop_filter_delta_enabled) == h.loop_filter.deltas && filter(L::loop_filter_delta_update).then_some((f.update_ref_delta, f.update_mode_delta)) == h.loop_filter.changed),
            ("delar", flag(P::segmentation_enabled) == own.enabled && segment(S::segmentation_update_map) == own.update_map && segment(S::segmentation_temporal_update) == own.temporal),
            ("delarnas värden", segment(S::segmentation_update_data) == own.new_values && segment(S::segmentation_abs_or_delta_update) == own.absolute && features == own.segments),
            ("delarnas sannolikheter", (s.segmentation_tree_probs, s.segmentation_pred_prob) == (own.tree, own.predicted)),
            ("lägen", self.starts == [0, h.compressed as u32, h.payload as u32]),
        ];
        list.iter().find(|(_, right)| !right).map_or(Ok(()), |(what, _)| Err(format!("VP9: {what} stämmer inte")))
    }
}

/// What a picture in AV1 gets, with what the header points to.
#[derive(Clone)]
pub struct Av1Std {
    info: StdVideoDecodeAV1PictureInfo,
    tiles: StdVideoAV1TileInfo,
    starts: [Vec<u16>; 2],
    sizes: [Vec<u16>; 2],
    quant: StdVideoAV1Quantization,
    segments: StdVideoAV1Segmentation,
    filter: StdVideoAV1LoopFilter,
    cdef: StdVideoAV1CDEF,
    restoration: StdVideoAV1LoopRestoration,
    motion: StdVideoAV1GlobalMotion,
    grain: StdVideoAV1FilmGrain,
    slots: [i32; 7],
    start: u32,
    places: Vec<(u32, u32)>,
}

// SAFETY: the pointers in `info` are never read.
unsafe impl Send for Av1Std {}

/// Does Vulkan say the same thing as the sequence header?
fn sequence((s, c, t): &(StdVideoAV1SequenceHeader, StdVideoAV1ColorConfig, Option<StdVideoAV1TimingInfo>), h: &av1::header::SequenceHeader) -> Res<()> {
    let bits = |value: u32, list: &[bool]| list.iter().enumerate().all(|(i, &on)| (value >> i & 1 != 0) == on) && value >> list.len() == 0;
    // In the order that the bits have in vulkan_video_codec_av1std.h.
    let flags = [
        h.still_picture, h.reduced_still_picture_header, h.use_128x128_superblock, h.enable_filter_intra, h.enable_intra_edge_filter,
        h.enable_interintra_compound, h.enable_masked_compound, h.enable_warped_motion, h.enable_dual_filter, h.enable_order_hint,
        h.enable_jnt_comp, h.enable_ref_frame_mvs, h.frame_id_numbers_present_flag, h.enable_superres, h.enable_cdef,
        h.enable_restoration, h.film_grain_params_present, h.timing_info_present_flag, h.initial_display_delay_present_flag,
    ];
    let list = [
        ("flaggor", bits(s.flags.0, &flags)),
        ("mått", (s.max_frame_width_minus_1.into(), s.max_frame_height_minus_1.into(), s.frame_width_bits_minus_1, s.frame_height_bits_minus_1) == (h.max_frame_width_minus_1, h.max_frame_height_minus_1, h.frame_width_bits_minus_1, h.frame_height_bits_minus_1)),
        ("nummer", (s.delta_frame_id_length_minus_2, s.additional_frame_id_length_minus_1, s.order_hint_bits_minus_1) == (h.delta_frame_id_length_minus_2, h.additional_frame_id_length_minus_1, h.order_hint_bits_minus_1)),
        ("tvingat", (s.seq_force_integer_mv, s.seq_force_screen_content_tools, s.seq_profile) == (h.seq_force_integer_mv, h.seq_force_screen_content_tools, h.seq_profile.into())),
        ("färger", bits(c.flags.0, &[h.mono_chrome, h.color_range, h.separate_uv_delta_q, h.color_description_present_flag]) && (c.BitDepth, c.subsampling_x, c.subsampling_y) == (h.bit_depth, 1, 1)),
        ("färgernas namn", [c.color_primaries as u8, c.transfer_characteristics as u8, c.matrix_coefficients as u8, c.chroma_sample_position as u8] == [h.color_primaries, h.transfer_characteristics, h.matrix_coefficients, h.chroma_sample_position]),
        ("takt", t.is_some() == h.timing_info_present_flag && t.is_none_or(|t| (t.num_units_in_display_tick, t.time_scale, t.num_ticks_per_picture_minus_1, t.flags.0 == 1) == (h.num_units_in_display_tick, h.time_scale, h.num_ticks_per_picture_minus_1, h.equal_picture_interval))),
    ];
    list.iter().find(|(_, right)| !right).map_or(Ok(()), |(what, _)| Err(format!("AV1, sekvensen: {what} stämmer inte")))
}

impl Av1Std {
    pub fn new(p: &VkVideoDecodeAV1PictureInfoKHR) -> Res<Self> {
        let info = *get(p.pStdPictureInfo, "pStdPictureInfo")?;
        let tiles = *get(info.pTileInfo, "pTileInfo")?;
        let copy = |data, count: u8| list(data, count).to_vec();
        Ok(Self {
            info,
            tiles,
            starts: [copy(tiles.pMiColStarts, tiles.TileCols), copy(tiles.pMiRowStarts, tiles.TileRows)],
            sizes: [copy(tiles.pWidthInSbsMinus1, tiles.TileCols), copy(tiles.pHeightInSbsMinus1, tiles.TileRows)],
            quant: *get(info.pQuantization, "pQuantization")?,
            segments: *get(info.pSegmentation, "pSegmentation")?,
            filter: *get(info.pLoopFilter, "pLoopFilter")?,
            cdef: *get(info.pCDEF, "pCDEF")?,
            restoration: *get(info.pLoopRestoration, "pLoopRestoration")?,
            motion: *get(info.pGlobalMotion, "pGlobalMotion")?,
            grain: *get(info.pFilmGrain, "pFilmGrain")?,
            slots: p.referenceNameSlotIndices,
            start: p.frameHeaderOffset,
            places: list(p.pTileOffsets, p.tileCount).iter().copied().zip(list(p.pTileSizes, p.tileCount).iter().copied()).collect(),
        })
    }

    /// Does Vulkan say the same thing as the picture's own header?
    fn check(&self, picture: &av1::Coded) -> Res<()> {
        let (h, i, q, f, c, g) = (&picture.header, &self.info, &self.quant, &self.filter, &self.cdef, &self.grain);
        let own = &h.film_grain_params;
        let bits = |value: u32, list: &[bool]| list.iter().enumerate().all(|(i, &on)| (value >> i & 1 != 0) == on) && value >> list.len() == 0;
        // In the order that the bits have in vulkan_video_codec_av1std_decode.h.
        let flags = [
            h.error_resilient_mode, h.disable_cdf_update, h.use_superres, h.render_and_frame_size_different, h.allow_screen_content_tools,
            h.is_filter_switchable, h.force_integer_mv, h.frame_size_override_flag, h.buffer_removal_time_present_flag, h.allow_intrabc,
            h.frame_refs_short_signaling, h.allow_high_precision_mv, h.is_motion_mode_switchable, h.use_ref_frame_mvs, h.disable_frame_end_update_cdf,
            h.allow_warped_motion, h.reduced_tx_set, h.reference_select, h.skip_mode_present, h.delta_q_present,
            h.delta_lf_present, h.delta_lf_multi, h.segmentation_enabled, h.segmentation_update_map, h.segmentation_temporal_update,
            h.segmentation_update_data, h.uses_lr, h.uses_chroma_lr, own.apply_grain,
        ];
        let small = |a: &[u8], b: &[i32]| a.iter().zip(b).all(|(&a, &b)| i32::from(a) == b);
        let signed = |a: &[i8], b: &[i32]| a.iter().zip(b).all(|(&a, &b)| i32::from(a) == b);
        // The value 3 in the stream means strength 4.
        let second = |a: &[u8; 8], b: &[i32; 8]| small(&a.map(|v| if v == 3 { 4 } else { v }), b) && !a.contains(&4);
        let coeffs = |a: &[i8], b: &[u8]| a.iter().zip(b).all(|(&a, &b)| a as u8 == b);
        let block = if h.seq.use_128x128_superblock { 32 } else { 16 };
        let tiles = |starts: &[u16], sizes: &[u16], own: &[usize], end: usize| {
            let ends = starts.iter().skip(1).map(|&s| usize::from(s)).chain([end]);
            starts.iter().zip(own).all(|(&a, &b)| usize::from(a) == b) && starts.iter().zip(ends).zip(sizes).all(|((&start, end), &size)| (end - usize::from(start)).div_ceil(block) == usize::from(size) + 1)
        };
        // The frontend puts the sequence header before a key frame once more.
        let moved = picture.start as u32 - self.start;
        let places = self.places.iter().map(|&(at, size)| (at + moved, size)).eq(picture.tiles.iter().copied());
        let list = [
            ("flaggor", bits(i.flags.0, &flags)),
            ("sort", i.frame_type == h.frame_type.into() && i.refresh_frame_flags == h.refresh_frame_flags && usize::from(i.primary_ref_frame) == h.primary_ref_frame),
            ("ordning", i.OrderHint == h.order_hint as u8 && (0..8).all(|n| i.OrderHints[n] == h.order_hints[n] as u8)),
            ("nummer", i.current_frame_id == h.current_frame_id && i.expectedFrameId[1..] == h.expected_frame_id),
            ("filter", (i.interpolation_filter, i.TxMode) == (h.interpolation_filter.into(), h.tx_mode.into())),
            ("skillnader", (i.delta_q_res, i.delta_lf_res, i.coded_denom) == (h.delta_q_res, h.delta_lf_res, h.coded_denom)),
            ("hoppa över", !h.skip_mode_present || (0..2).all(|n| i32::from(i.SkipModeFrame[n]) == i32::from(h.skip_mode_frame[n]))),
            ("antal rutor", (usize::from(self.tiles.TileCols), usize::from(self.tiles.TileRows)) == (h.tile_cols, h.tile_rows) && usize::from(self.tiles.context_update_tile_id) == h.context_update_tile_id && self.tiles.tile_size_bytes_minus_1 == h.tile_size_bytes_minus_1 && (self.tiles.flags.0 == 1) == h.uniform_tile_spacing_flag),
            ("rutornas mått", tiles(&self.starts[0], &self.sizes[0], &h.mi_col_starts, h.mi_cols) && tiles(&self.starts[1], &self.sizes[1], &h.mi_row_starts, h.mi_rows)),
            ("rutornas lägen", places && self.places.len() == h.tile_cols * h.tile_rows),
            ("huvudets läge", matches!(picture.data[picture.start] >> 3 & 15, 3 | 6)),
            ("steg", i32::from(q.base_q_idx) == h.base_q_idx && signed(&[q.DeltaQYDc, q.DeltaQUDc, q.DeltaQUAc, q.DeltaQVDc, q.DeltaQVAc], &[h.delta_q_y_dc, h.delta_q_u_dc, h.delta_q_u_ac, h.delta_q_v_dc, h.delta_q_v_ac])),
            ("stegens tabeller", bits(q.flags.0, &[h.using_qmatrix, h.diff_uv_delta]) && (q.qm_y, q.qm_u, q.qm_v) == (h.qm_y, h.qm_u, h.qm_v)),
            ("delar", (0..8).all(|s| (0..8).all(|n| (self.segments.FeatureEnabled[s] >> n & 1 != 0) == h.feature_enabled[s][n] && i32::from(self.segments.FeatureData[s][n]) == h.feature_data[s][n]))),
            ("kanter", bits(f.flags.0, &[h.loop_filter_delta_enabled, h.loop_filter_delta_update]) && small(&f.loop_filter_level, &h.loop_filter_level) && i32::from(f.loop_filter_sharpness) == h.loop_filter_sharpness),
            ("kanternas skillnader", signed(&f.loop_filter_ref_deltas, &h.loop_filter_ref_deltas) && signed(&f.loop_filter_mode_deltas, &h.loop_filter_mode_deltas) && (f.update_ref_delta == 0xff) == h.loop_filter_delta_update),
            ("cdef", (c.cdef_damping_minus_3, c.cdef_bits) == (h.cdef_damping_minus_3, h.cdef_bits) && small(&c.cdef_y_pri_strength, &h.cdef_y_pri_strength) && small(&c.cdef_uv_pri_strength, &h.cdef_uv_pri_strength)),
            ("cdef, andra", second(&c.cdef_y_sec_strength, &h.cdef_y_sec_strength) && second(&c.cdef_uv_sec_strength, &h.cdef_uv_sec_strength)),
            ("lagning", (0..3).all(|n| self.restoration.FrameRestorationType[n] == h.frame_restoration_type[n].into() && 32usize << self.restoration.LoopRestorationSize[n] == h.loop_restoration_size[n])),
            ("rörelse", self.motion.GmType == h.gm_type && self.motion.gm_params == h.gm_params),
            ("korn", bits(g.flags.0, &[own.chroma_scaling_from_luma, own.overlap_flag, own.clip_to_restricted_range, own.update_grain]) && (g.grain_seed, g.grain_scaling_minus_8, g.ar_coeff_lag, g.ar_coeff_shift_minus_6, g.grain_scale_shift) == (own.grain_seed, own.grain_scaling_minus_8, own.ar_coeff_lag, own.ar_coeff_shift_minus_6, own.grain_scale_shift)),
            ("kornets punkter", (g.num_y_points, g.point_y_value, g.point_y_scaling) == (own.num_y_points, own.point_y_value, own.point_y_scaling) && (g.num_cb_points, g.point_cb_value, g.point_cb_scaling) == (own.num_cb_points, own.point_cb_value, own.point_cb_scaling) && (g.num_cr_points, g.point_cr_value, g.point_cr_scaling) == (own.num_cr_points, own.point_cr_value, own.point_cr_scaling)),
            ("kornets tal", coeffs(&g.ar_coeffs_y_plus_128, &own.ar_coeffs_y_plus_128) && coeffs(&g.ar_coeffs_cb_plus_128, &own.ar_coeffs_cb_plus_128) && coeffs(&g.ar_coeffs_cr_plus_128, &own.ar_coeffs_cr_plus_128)),
            ("kornets färger", (g.cb_mult, g.cb_luma_mult, g.cb_offset, g.cr_mult, g.cr_luma_mult, g.cr_offset) == (own.cb_mult, own.cb_luma_mult, own.cb_offset, own.cr_mult, own.cr_luma_mult, own.cr_offset)),
        ];
        list.iter().find(|(_, right)| !right).map_or(Ok(()), |(what, _)| Err(format!("AV1: {what} stämmer inte")))
    }
}

impl Std {
    /// The picture is a field, and in that case whether it is the bottom one.
    pub fn field(&self) -> Option<bool> {
        use StdVideoDecodeH264PictureInfoFlags as F;
        match self {
            Self::H264(std) => (std.flags.0 & F::field_pic_flag != 0).then_some(std.flags.0 & F::bottom_field_flag != 0),
            _ => None,
        }
    }

    /// The picture to show must get film grain.
    pub fn grain(&self) -> bool {
        matches!(self, Self::Av1(std) if std.info.flags.0 & StdVideoDecodeAV1PictureInfoFlags::apply_grain != 0)
    }

    pub fn reference(&self) -> bool {
        match self {
            Self::H264(std) => std.flags.0 & StdVideoDecodeH264PictureInfoFlags::is_reference != 0,
            Self::Hevc(std) => std.flags.0 & StdVideoDecodeH265PictureInfoFlags::IsReference != 0,
            Self::Vp9(std) => std.info.refresh_frame_flags != 0,
            Self::Av1(std) => std.info.refresh_frame_flags != 0,
        }
    }
}

/// The decoder in a session, with the surfaces it has.
pub struct Soft {
    h264: h264::Decoder,
    hevc: hevc::Decoder,
    held: HashSet<u32>,
    /// The frontend reads the header again, and the surface in each of the eight slots.
    vp9: (vp9::Frontend, vp9::Decoder, [Option<u32>; 8]),
    /// As for VP9, and the surface for each of the frontend's numbers.
    av1: (av1::Frontend, av1::Decoder, HashMap<u32, u32>),
}

/// A decoded picture as the GPU lays it out: luma, and then Cb and Cr
/// interleaved. Ten bits are at the top of sixteen.
pub struct Decoded {
    pub width: usize,
    pub height: usize,
    pub luma: Vec<u8>,
    pub chroma: Vec<u8>,
    pub sound: bool,
}

fn decoded(picture: &Shared, width: usize, height: usize, sound: bool) -> Decoded {
    let Pixels::Memory { owner, .. } = &picture.pixels else { unreachable!() };
    let [luma, cb, cr] = [0, 1, 2].map(|i| {
        let (w, h) = if i == 0 { (width, height) } else { (width / 2, height / 2) };
        let view = owner.plane(i);
        let mut out: Vec<[u8; 2]> = Vec::with_capacity(w * h);
        for y in 0..h {
            match view.samples {
                Samples::U8(s) => out.extend(s[y * view.stride..][..w].iter().map(|&v| [v, 0])),
                Samples::U16(s) => out.extend(s[y * view.stride..][..w].iter().map(|&v| (v << 6).to_le_bytes())),
            }
        }
        out
    });
    joined([luma, cb, cr], width, height, if matches!(owner.plane(0).samples, Samples::U8(_)) { 1 } else { 2 }, sound)
}

fn joined([luma, cb, cr]: [Vec<[u8; 2]>; 3], width: usize, height: usize, size: usize, sound: bool) -> Decoded {
    let bytes = |list: &mut dyn Iterator<Item = [u8; 2]>| list.flat_map(|v| v.into_iter().take(size)).collect::<Vec<u8>>();
    Decoded { width, height, luma: bytes(&mut luma.into_iter()), chroma: bytes(&mut cb.into_iter().zip(cr).flat_map(|(a, b)| [a, b])), sound }
}

impl Default for Soft {
    fn default() -> Self {
        let mut hevc = hevc::Decoder::new();
        (hevc.verify_hash, hevc.survive) = (false, true);
        Self { h264: h264::Decoder::with_threads(0), hevc, held: HashSet::new(), vp9: Default::default(), av1: (Default::default(), av1::Decoder::new(av1::Settings { hidden: true, all_layers: true, ..Default::default() }), HashMap::new()) }
    }
}

/// The NAL units in `data`, which start with a start code at each position.
fn nals(data: &[u8], offsets: &[u32]) -> Res<Vec<std::ops::Range<usize>>> {
    let ends = offsets.iter().skip(1).map(|&o| o as usize).chain([data.len()]);
    offsets
        .iter()
        .zip(ends)
        .map(|(&start, end)| {
            let start = start as usize;
            if data.get(start..start + 3) != Some(&[0, 0, 1]) || end <= start + 3 {
                return Err(format!("ingen startkod på {start}"));
            }
            let last = data[start + 3..end].iter().rposition(|&b| b != 0).ok_or("tom skiva")?;
            Ok(start + 3..start + 4 + last)
        })
        .collect()
}

impl Soft {
    fn release(&mut self, live: &HashSet<u32>, id: u32) -> Vec<u32> {
        let gone = self.held.iter().copied().filter(|held| !live.contains(held) && *held != id).collect();
        self.held.retain(|held| live.contains(held));
        self.held.insert(id);
        gone
    }

    /// Decodes to the surface `id`. `live` is the surfaces that are still in the picture memory.
    /// `None` after the first field of two.
    #[allow(clippy::too_many_arguments)]
    pub fn decode(&mut self, parameters: &Parameters, std: &Std, refs: &[Reference], live: &HashSet<u32>, id: u32, second: bool, data: &[u8], offsets: &[u32]) -> Res<Option<Decoded>> {
        match (parameters, std) {
            (Parameters::H264(sps, pps), Std::H264(std)) => self.h264(sps, pps, std, refs, live, id, second, data, offsets),
            (Parameters::Hevc(sps, pps), Std::Hevc(std)) => self.hevc(sps, pps, std, refs, live, id, data, offsets).map(Some),
            (Parameters::None, Std::Vp9(std)) => self.vp9(std, refs, id, data).map(Some),
            (Parameters::Av1(seq), Std::Av1(std)) => self.av1(seq, std, refs, id, data).map(Some),
            _ => Err("parametrar för ett annat format".into()),
        }
    }

    /// The whole stream comes with the picture, so what is checked is that what
    /// Vulkan gets says the same, and that the references are where they should be.
    fn vp9(&mut self, std: &Vp9Std, refs: &[Reference], id: u32, data: &[u8]) -> Res<Decoded> {
        let (front, _, slots) = &mut self.vp9;
        front.push(data, None);
        let picture = std::iter::from_fn(|| front.next()).find_map(|event| if let Event::Decode(picture) = event { Some(picture) } else { None });
        let picture = picture.ok_or("inte en bild i VP9")?;
        let h = &picture.header;
        std.check(&picture)?;
        if !h.intra {
            for (n, (&slot, name)) in std.slots.iter().zip(h.refs).enumerate() {
                let there = refs.iter().find(|r| r.slot == slot).ok_or(format!("referens {n} är inte med"))?;
                if Some(there.id) != slots[usize::from(name)] {
                    return Err(format!("referens {n} är fel bild"));
                }
            }
        } else if std.slots != [-1; 3] || !refs.is_empty() {
            return Err("en fristående bild har referenser".into());
        }
        for (n, slot) in slots.iter_mut().enumerate() {
            if h.refresh >> n & 1 != 0 {
                *slot = Some(id);
            }
        }
        self.run_vp9(h, data)
    }

    /// Decodes a whole picture in VP9, also when it is hidden.
    pub fn run_vp9(&mut self, h: &vp9::Header, data: &[u8]) -> Res<Decoded> {
        let decoder = &mut self.vp9.1;
        decoder.push(data, None);
        if !h.show {
            // Asks for the hidden picture, as a stream can do.
            let slot = h.refresh.trailing_zeros() as u8;
            decoder.push(&[0x88 | (h.profile & 1) << 5 | (h.profile & 2) << 3 | slot & 7], None);
        }
        let frame = decoder.next().ok_or("bilden gick inte att avkoda")?;
        Ok(decoded(&frame.picture(), h.format.width, h.format.height, !frame.damaged))
    }

    /// Like `vp9`. The shown picture gets grain, if Vulkan asks for it.
    #[allow(clippy::type_complexity)]
    fn av1(&mut self, seq: &(StdVideoAV1SequenceHeader, StdVideoAV1ColorConfig, Option<StdVideoAV1TimingInfo>), std: &Av1Std, refs: &[Reference], id: u32, data: &[u8]) -> Res<Decoded> {
        let (front, _, surfaces) = &mut self.av1;
        front.push(data, None);
        let picture = std::iter::from_fn(|| front.next()).filter_map(|event| if let Event::Decode(picture) = event { Some(picture) } else { None }).last();
        let picture = picture.ok_or("inte en bild i AV1")?;
        let h = &picture.header;
        sequence(seq, &h.seq)?;
        std.check(&picture)?;
        let wanted = picture.refs();
        if wanted.is_empty() && (std.slots != [-1; 7] || !refs.is_empty()) {
            return Err("en fristående bild har referenser".into());
        }
        for (n, (slot, held)) in std.slots.iter().zip(&wanted).enumerate() {
            let held = held.ok_or("förledet saknar en referens")?;
            let there = refs.iter().find(|r| r.slot == *slot).ok_or(format!("referens {n} är inte med"))?;
            if surfaces.get(&held.id) != Some(&there.id) {
                return Err(format!("referens {n} är fel bild"));
            }
            let (r, h) = (&there.av1, &held.header);
            let bias = (0..8).all(|i| (r.RefFrameSignBias >> i & 1 != 0) == h.ref_frame_sign_bias[i]);
            let hints = r.OrderHint == h.order_hint as u8 && (0..8).all(|i| r.SavedOrderHints[i] == h.order_hints[i] as u8);
            let flags = (r.flags.0 & 1 != 0, r.flags.0 & 2 != 0) == (h.disable_frame_end_update_cdf, h.segmentation_enabled);
            if !bias || !hints || !flags || r.frame_type != h.frame_type {
                return Err(format!("referens {n} är fel beskriven"));
            }
        }
        surfaces.insert(picture.id, id);
        self.run_av1(data)
    }

    /// Decodes a whole picture in AV1, also when it is hidden.
    pub fn run_av1(&mut self, data: &[u8]) -> Res<Decoded> {
        let decoder = &mut self.av1.1;
        decoder.push(data, None);
        let frame = std::iter::from_fn(|| decoder.next()).last().ok_or("bilden gick inte att avkoda")?;
        let (width, height, sound) = (frame.width, frame.height, !frame.damaged);
        let planes = [0, 1, 2].map(|i| {
            let view = frame.plane(i);
            let mut out: Vec<[u8; 2]> = Vec::new();
            for y in 0..view.height {
                match view.samples {
                    Samples::U8(s) => out.extend(s[y * view.stride..][..view.width].iter().map(|&v| [v, 0])),
                    Samples::U16(s) => out.extend(s[y * view.stride..][..view.width].iter().map(|&v| (v << 6).to_le_bytes())),
                }
            }
            out
        });
        Ok(joined(planes, width, height, if frame.bit_depth == 8 { 1 } else { 2 }, sound))
    }

    #[allow(clippy::too_many_arguments)]
    fn h264(&mut self, sps: &Arc<h264::Sps>, pps: &Arc<h264::Pps>, std: &StdVideoDecodeH264PictureInfo, refs: &[Reference], live: &HashSet<u32>, id: u32, second: bool, data: &[u8], offsets: &[u32]) -> Res<Option<Decoded>> {
        use StdVideoDecodeH264PictureInfoFlags as F;
        use StdVideoDecodeH264ReferenceInfoFlags as R;
        use h264::{Event, Kind, Mark, RefField, RefFrame, Structure, Trust};
        if (std.seq_parameter_set_id, std.pic_parameter_set_id) != (sps.id, pps.id) {
            return Err("bilden pekar på andra parametrar".into());
        }
        let has = |mask| std.flags.0 & mask != 0;
        let structure = match (has(F::field_pic_flag), has(F::bottom_field_flag)) {
            (false, false) => Structure::Frame,
            (true, false) => Structure::Top,
            (true, true) => Structure::Bottom,
            _ => return Err("ett nedre fält som inte är ett fält".into()),
        };
        let refs: Vec<RefFrame> = refs
            .iter()
            .map(|r| {
                let flag = |mask| r.h264.flags.0 & mask != 0;
                let (top, bottom, long) = (flag(R::top_field_flag), flag(R::bottom_field_flag), flag(R::used_for_long_term_reference));
                let mark = |on: bool| if !on { Mark::Unused } else if long { Mark::Long } else { Mark::Short };
                let whole = !top && !bottom;
                let mut fields = [RefField::whole(r.h264.PicOrderCnt[0], mark(whole || top)), RefField::whole(r.h264.PicOrderCnt[1], mark(whole || bottom))];
                if r.id == id {
                    // Of the picture itself only the first field exists.
                    fields[usize::from(structure == Structure::Bottom)].decoded = false;
                }
                RefFrame {
                    id: r.id,
                    frame_num: if long { 0 } else { r.h264.FrameNum.into() },
                    long_term_frame_idx: if long { r.h264.FrameNum.into() } else { 0 },
                    fields,
                    non_existing: flag(R::is_non_existing),
                }
            })
            .collect();
        let mut slices = Vec::new();
        for nal in nals(data, offsets)? {
            let header = h264::slice::SliceHeader::parse(&data[nal.clone()], sps, pps).map_err(|e| format!("skivans huvud: {e:?}"))?;
            let told = (std.frame_num.into(), has(F::IdrPicFlag), has(F::field_pic_flag), has(F::bottom_field_flag), has(F::is_reference));
            if told != (header.frame_num, header.idr, header.field_pic, header.bottom_field, header.nal_ref_idc != 0) {
                return Err(format!("skivan säger något annat än StdVideo: {told:?}"));
            }
            let ref_lists = h264::lists_from(&header, sps, id, std.PicOrderCnt, &refs);
            slices.push(h264::Slice { nal, header, ref_lists });
        }
        let first = &slices.first().ok_or("inga skivor")?.header;
        let kind = slices.iter().map(|s| match s.header.slice_type {
            h264::slice::SliceType::I | h264::slice::SliceType::Si => Kind::I,
            h264::slice::SliceType::P | h264::slice::SliceType::Sp => Kind::P,
            h264::slice::SliceType::B => Kind::B,
        });
        let kind = kind.max().unwrap();
        if has(F::is_intra) != (kind == Kind::I) {
            return Err("is_intra stämmer inte".into());
        }
        let mut events: VecDeque<Event> = self.release(live, id).into_iter().map(Event::Free).collect();
        events.push_back(Event::Decode(Box::new(h264::Picture {
            id,
            known: Arc::default(),
            structure,
            second_field: second,
            idr: has(F::IdrPicFlag),
            nal_ref_idc: first.nal_ref_idc,
            kind,
            sps: sps.clone(),
            pps: pps.clone(),
            new_sequence: false,
            frame_num: std.frame_num.into(),
            poc: std.PicOrderCnt,
            pts: None,
            trust: Trust::Safe,
            gap: 0,
            recovery_point: None,
            pic_timing: None,
            refs,
            slices,
            data: data.to_vec(),
        })));
        let whole = structure == Structure::Frame || second;
        if whole {
            events.push_back(Event::Show(h264::Shown {
                id,
                pts: None,
                poc: std.PicOrderCnt.map(Some),
                trust: Trust::Safe,
                idr: false,
                key: false,
                kind,
                field_coded: second,
                pic_struct: None,
                sps: sps.clone(),
            }));
        }
        self.h264.resume(h264::Frontend::new(), events);
        if !whole {
            return Ok(None);
        }
        let output = self.h264.next().ok_or_else(|| format!("ingen bild: {:?}", self.h264.stats().unsupported))?;
        let (width, height) = sps.coded_size();
        Ok(Some(decoded(&output.picture(), width as usize, height as usize, !output.damaged)))
    }

    #[allow(clippy::too_many_arguments)]
    fn hevc(&mut self, sps: &Arc<hevc::Sps>, pps: &Arc<hevc::Pps>, std: &StdVideoDecodeH265PictureInfo, refs: &[Reference], live: &HashSet<u32>, id: u32, data: &[u8], offsets: &[u32]) -> Res<Decoded> {
        use StdVideoDecodeH265PictureInfoFlags as F;
        use hevc::{Event, Kind, RefPic, Trust};
        if (std.pps_seq_parameter_set_id, std.pps_pic_parameter_set_id, std.sps_video_parameter_set_id) != (sps.id, pps.id, sps.vps_id) {
            return Err("bilden pekar på andra parametrar".into());
        }
        let has = |mask| std.flags.0 & mask != 0;
        let mut listed = Vec::new();
        let mut sets = [Vec::new(), Vec::new(), Vec::new()];
        for (n, (set, slots)) in sets.iter_mut().zip([&std.RefPicSetStCurrBefore, &std.RefPicSetStCurrAfter, &std.RefPicSetLtCurr]).enumerate() {
            for &slot in slots.iter().take_while(|&&slot| slot != 0xff) {
                let r = refs.iter().find(|r| r.slot == i32::from(slot)).ok_or(format!("plats {slot} är inte bunden"))?;
                let long = r.hevc.flags.0 & StdVideoDecodeH265ReferenceInfoFlags::used_for_long_term_reference != 0;
                let side = if n == 0 { r.hevc.PicOrderCntVal < std.PicOrderCntVal } else { r.hevc.PicOrderCntVal > std.PicOrderCntVal };
                if long != (n == 2) || n < 2 && !side {
                    return Err("en referens i fel uppsättning".into());
                }
                set.push(listed.len() as u8);
                listed.push(RefPic::whole(r.id, r.hevc.PicOrderCntVal, long));
            }
        }
        if listed.len() != refs.len() {
            return Err("fler referenser än uppsättningarna nämner".into());
        }
        let mut slices: Vec<hevc::Slice> = Vec::new();
        for nal in nals(data, offsets)? {
            let before = slices.last().map(|s| &s.header);
            let header = hevc::slice::SliceHeader::parse(&data[nal.clone()], sps, pps, before).map_err(|e| format!("skivans huvud: {e:?}"))?;
            if (header.irap(), header.idr()) != (has(F::IrapPicFlag), has(F::IdrPicFlag)) {
                return Err("skivan säger något annat än StdVideo".into());
            }
            let in_header = header.short_term_rps.as_ref().filter(|_| !header.short_term_ref_pic_set_sps);
            let bits = in_header.map_or(0, |_| header.short_term_ref_pic_set_bits);
            if header.short_term_ref_pic_set_sps != has(F::short_term_ref_pic_set_sps_flag) || u32::from(std.NumBitsForSTRefPicSetInSlice) != bits {
                return Err("uppsättningen i skivans huvud".into());
            }
            let ref_lists = hevc::ref_lists(&header, &sets[0], &sets[1], &sets[2]);
            slices.push(hevc::Slice { nal, header, ref_lists });
        }
        let first = &slices.first().ok_or("inga skivor")?.header;
        let (nal_unit_type, irap, idr) = (first.nal_unit_type, first.irap(), first.idr());
        let mut events: VecDeque<Event> = self.release(live, id).into_iter().map(Event::Free).collect();
        let [st_curr_before, st_curr_after, lt_curr] = sets;
        events.push_back(Event::Decode(Box::new(hevc::Picture {
            id,
            known: Arc::default(),
            nal_unit_type,
            temporal_id: 0,
            irap,
            idr,
            no_rasl_output: false,
            kind: Kind::B,
            vps: None,
            sps: sps.clone(),
            pps: pps.clone(),
            new_sequence: false,
            poc: std.PicOrderCntVal,
            pts: None,
            trust: Trust::Safe,
            output: true,
            recovery_point: None,
            pic_timing: None,
            hash: None,
            colour: Default::default(),
            refs: listed,
            st_curr_before,
            st_curr_after,
            lt_curr,
            slices,
            data: data.to_vec(),
        })));
        events.push_back(Event::Show(hevc::Shown {
            id,
            pts: None,
            poc: std.PicOrderCntVal,
            trust: Trust::Safe,
            irap,
            key: false,
            kind: Kind::B,
            pic_timing: None,
            colour: Default::default(),
            sps: sps.clone(),
        }));
        self.hevc.resume(hevc::Frontend::new(), events);
        let frame = self.hevc.wait_frame().ok_or_else(|| format!("ingen bild: {:?}", self.hevc.unsupported))?;
        Ok(decoded(&frame.picture(), sps.width as usize, sps.height as usize, !frame.damaged))
    }
}
