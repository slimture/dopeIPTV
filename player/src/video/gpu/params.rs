//! The parameters of the stream the way Vulkan wants them (StdVideo in Vulkan Video).
use std::any::Any;
use std::cell::RefCell;
use std::ffi::c_void;
use std::ptr::null;

use super::device::{Profile, Res};
use super::vk::*;
use crate::video::card::Codec;
use crate::video::{av1, h264, hevc, vp9};

/// What a VkVideoSessionParametersKHR was created from, in fixed places.
///
/// According to Vulkan the memory is ours again when the call is done. NVIDIA (620.85.02)
/// still reads `pColorConfig` in AV1 when later pictures are decoded, and without it they get
/// the wrong color. Everything in the chain therefore stays as long as the parameters.
#[derive(Default)]
pub struct Kept(RefCell<Vec<Box<dyn Any>>>);

// SAFETY: the pointers in what is here only point at other things that are here, and
// none of it changes.
unsafe impl Send for Kept {}

impl Kept {
    /// Puts `value` in a place that is valid as long as `self` exists, also when
    /// `self` is moved.
    fn put<T: 'static>(&self, value: T) -> *const T {
        let place: Box<T> = Box::new(value);
        // Through a raw pointer, so that the box may be moved into the list.
        let place = Box::into_raw(place);
        // SAFETY: the pointer just came out of a box.
        self.0.borrow_mut().push(unsafe { Box::from_raw(place) });
        place
    }

    /// Like `put`, for a list. Null when it is empty.
    fn list<T: 'static>(&self, values: Vec<T>) -> *const T {
        if values.is_empty() {
            return null();
        }
        // The box is the head of the list. What it points at does not move with it.
        let start = values.as_ptr();
        self.put(values);
        start
    }
}

/// The chain for VkVideoSessionParametersCreateInfoKHR.
pub struct Chain {
    pub start: *const c_void,
    pub kept: Kept,
}

/// Bit `mask` when `on`.
fn bit(on: bool, mask: u32) -> u32 {
    if on { mask } else { 0 }
}

/// Which profile the sequence requires, or why it does not work.
pub fn h264_profile(sps: &h264::Sps) -> Res<Profile> {
    if (sps.chroma_format_idc, sps.bit_depth_luma, sps.bit_depth_chroma) != (1, 8, 8) {
        return Err("H.264 with anything but 8 bits and 4:2:0".into());
    }
    let idc = match sps.profile_idc {
        66 => STD_VIDEO_H264_PROFILE_IDC_BASELINE,
        77 => STD_VIDEO_H264_PROFILE_IDC_MAIN,
        100 => STD_VIDEO_H264_PROFILE_IDC_HIGH,
        other => return Err(format!("H.264 profile {other}").into()),
    };
    Ok(Profile { codec: Codec::H264, idc: idc as u32, depth: 8, interlaced: !sps.frame_mbs_only, grain: false })
}

pub fn hevc_profile(sps: &hevc::Sps) -> Res<Profile> {
    if sps.chroma_array_type() != 1 || sps.bit_depth_luma != sps.bit_depth_chroma || !matches!(sps.bit_depth_luma, 8 | 10) {
        return Err("HEVC with anything but 4:2:0 in 8 or 10 bits".into());
    }
    if sps.extension_flags != 0 || sps.range != Default::default() {
        return Err("HEVC with extensions".into());
    }
    let idc = match sps.ptl.profile_idc {
        1 | 3 if sps.bit_depth_luma == 8 => STD_VIDEO_H265_PROFILE_IDC_MAIN,
        2 => STD_VIDEO_H265_PROFILE_IDC_MAIN_10,
        other => return Err(format!("HEVC profile {other}").into()),
    };
    Ok(Profile { codec: Codec::Hevc, idc: idc as u32, depth: sps.bit_depth_luma, interlaced: false, grain: false })
}

/// StdVideoH264LevelIdc and StdVideoH265LevelIdc are numbers in order.
pub fn h264_level(level_idc: u8) -> Res<u32> {
    const LEVELS: [u8; 19] = [10, 11, 12, 13, 20, 21, 22, 30, 31, 32, 40, 41, 42, 50, 51, 52, 60, 61, 62];
    LEVELS.iter().position(|&l| l == level_idc.max(10)).map(|i| i as u32).ok_or_else(|| format!("H.264 level {level_idc}").into())
}

pub fn hevc_level(level_idc: u8) -> Res<u32> {
    const LEVELS: [u8; 13] = [30, 60, 63, 90, 93, 120, 123, 150, 153, 156, 180, 183, 186];
    LEVELS.iter().position(|&l| l == level_idc).map(|i| i as u32).ok_or_else(|| format!("HEVC level {level_idc}").into())
}

/// The lists are already complete: all of them count as sent.
fn h264_scaling(lists: &h264::sps::ScalingLists) -> StdVideoH264ScalingLists {
    StdVideoH264ScalingLists { scaling_list_present_mask: 0xff, use_default_scaling_matrix_mask: 0, ScalingList4x4: lists.l4x4, ScalingList8x8: lists.l8x8 }
}

/// The parameters, as a chain.
pub fn h264_parameters(sps: &h264::Sps, pps: &h264::Pps) -> Res<Chain> {
    use StdVideoH264PpsFlags as P;
    use StdVideoH264SpsFlags as S;
    let kept = Kept::default();
    let set = |n: u8| sps.constraint_flags >> (7 - n) & 1 != 0;
    let flags = bit(set(0), S::constraint_set0_flag)
        | bit(set(1), S::constraint_set1_flag)
        | bit(set(2), S::constraint_set2_flag)
        | bit(set(3), S::constraint_set3_flag)
        | bit(set(4), S::constraint_set4_flag)
        | bit(set(5), S::constraint_set5_flag)
        | bit(sps.direct_8x8_inference, S::direct_8x8_inference_flag)
        | bit(sps.mb_adaptive_frame_field, S::mb_adaptive_frame_field_flag)
        | bit(sps.frame_mbs_only, S::frame_mbs_only_flag)
        | bit(sps.delta_pic_order_always_zero, S::delta_pic_order_always_zero_flag)
        | bit(sps.gaps_in_frame_num_value_allowed, S::gaps_in_frame_num_value_allowed_flag)
        | bit(sps.frame_cropping, S::frame_cropping_flag)
        | bit(sps.scaling_matrix_present, S::seq_scaling_matrix_present_flag);
    let std_sps = StdVideoH264SequenceParameterSet {
        flags: StdVideoH264SpsFlags(flags),
        profile_idc: sps.profile_idc.into(),
        level_idc: h264_level(sps.level_idc)? as _,
        chroma_format_idc: sps.chroma_format_idc.into(),
        seq_parameter_set_id: sps.id,
        bit_depth_luma_minus8: sps.bit_depth_luma - 8,
        bit_depth_chroma_minus8: sps.bit_depth_chroma - 8,
        log2_max_frame_num_minus4: sps.log2_max_frame_num.saturating_sub(4),
        pic_order_cnt_type: sps.pic_order_cnt_type.into(),
        offset_for_non_ref_pic: sps.offset_for_non_ref_pic,
        offset_for_top_to_bottom_field: sps.offset_for_top_to_bottom_field,
        log2_max_pic_order_cnt_lsb_minus4: sps.log2_max_pic_order_cnt_lsb.saturating_sub(4),
        num_ref_frames_in_pic_order_cnt_cycle: sps.offset_for_ref_frame.len() as u8,
        max_num_ref_frames: sps.max_num_ref_frames,
        pic_width_in_mbs_minus1: sps.pic_width_in_mbs - 1,
        pic_height_in_map_units_minus1: sps.pic_height_in_map_units - 1,
        frame_crop_left_offset: sps.crop[0],
        frame_crop_right_offset: sps.crop[1],
        frame_crop_top_offset: sps.crop[2],
        frame_crop_bottom_offset: sps.crop[3],
        pOffsetForRefFrame: kept.list(sps.offset_for_ref_frame.to_vec()),
        pScalingLists: if sps.scaling_matrix_present { kept.put(h264_scaling(&sps.scaling)) } else { null() },
        ..Default::default()
    };
    // The lists of the picture are the ones that apply, also when they come from the sequence.
    let own = pps.scaling_matrix_present || pps.scaling != sps.scaling;
    let flags = bit(pps.transform_8x8_mode, P::transform_8x8_mode_flag)
        | bit(pps.redundant_pic_cnt_present, P::redundant_pic_cnt_present_flag)
        | bit(pps.constrained_intra_pred, P::constrained_intra_pred_flag)
        | bit(pps.deblocking_filter_control_present, P::deblocking_filter_control_present_flag)
        | bit(pps.weighted_pred, P::weighted_pred_flag)
        | bit(pps.bottom_field_pic_order_in_frame_present, P::bottom_field_pic_order_in_frame_present_flag)
        | bit(pps.entropy_coding_mode, P::entropy_coding_mode_flag)
        | bit(own, P::pic_scaling_matrix_present_flag);
    let std_pps = StdVideoH264PictureParameterSet {
        flags: StdVideoH264PpsFlags(flags),
        seq_parameter_set_id: sps.id,
        pic_parameter_set_id: pps.id,
        num_ref_idx_l0_default_active_minus1: pps.num_ref_idx_default_active[0] - 1,
        num_ref_idx_l1_default_active_minus1: pps.num_ref_idx_default_active[1] - 1,
        weighted_bipred_idc: pps.weighted_bipred_idc.into(),
        pic_init_qp_minus26: pps.pic_init_qp_minus26,
        pic_init_qs_minus26: pps.pic_init_qs_minus26,
        chroma_qp_index_offset: pps.chroma_qp_index_offset,
        second_chroma_qp_index_offset: pps.second_chroma_qp_index_offset,
        pScalingLists: if own { kept.put(h264_scaling(&pps.scaling)) } else { null() },
    };
    let add = VkVideoDecodeH264SessionParametersAddInfoKHR { stdSPSCount: 1, pStdSPSs: kept.put(std_sps), stdPPSCount: 1, pStdPPSs: kept.put(std_pps), ..Default::default() };
    let create = VkVideoDecodeH264SessionParametersCreateInfoKHR { maxStdSPSCount: 1, maxStdPPSCount: 1, pParametersAddInfo: kept.put(add), ..Default::default() };
    Ok(Chain { start: kept.put(create).cast(), kept })
}

fn hevc_scaling(list: &hevc::sps::ScalingList) -> StdVideoH265ScalingLists {
    let mut out = StdVideoH265ScalingLists::default();
    for matrix in 0..6 {
        out.ScalingList4x4[matrix].copy_from_slice(&list.lists[0][matrix][..16]);
        out.ScalingList8x8[matrix] = list.lists[1][matrix];
        out.ScalingList16x16[matrix] = list.lists[2][matrix];
        out.ScalingListDCCoef16x16[matrix] = list.dc[0][matrix];
    }
    for matrix in 0..2 {
        out.ScalingList32x32[matrix] = list.lists[3][3 * matrix];
        out.ScalingListDCCoef32x32[matrix] = list.dc[1][3 * matrix];
    }
    out
}

fn hevc_tier(ptl: &hevc::sps::ProfileTierLevel) -> Res<StdVideoH265ProfileTierLevel> {
    use StdVideoH265ProfileTierLevelFlags as F;
    let flags = bit(ptl.tier, F::general_tier_flag)
        | bit(ptl.progressive_source, F::general_progressive_source_flag)
        | bit(ptl.interlaced_source, F::general_interlaced_source_flag)
        | bit(ptl.non_packed_constraint, F::general_non_packed_constraint_flag)
        | bit(ptl.frame_only_constraint, F::general_frame_only_constraint_flag);
    Ok(StdVideoH265ProfileTierLevel { flags: StdVideoH265ProfileTierLevelFlags(flags), general_profile_idc: ptl.profile_idc.into(), general_level_idc: hevc_level(ptl.level_idc)? as _ })
}

fn hevc_buffers(ordering: &[(u8, u8, u32)]) -> StdVideoH265DecPicBufMgr {
    let mut out = StdVideoH265DecPicBufMgr::default();
    for (i, &(size, reorder, latency)) in ordering.iter().enumerate().take(7) {
        (out.max_dec_pic_buffering_minus1[i], out.max_num_reorder_pics[i], out.max_latency_increase_plus1[i]) = (size.saturating_sub(1), reorder, latency);
    }
    out
}

fn hevc_set(set: &hevc::sps::ShortTermRps) -> StdVideoH265ShortTermRefPicSet {
    // The set is already computed, so nothing has to be predicted.
    let mut out = StdVideoH265ShortTermRefPicSet { num_negative_pics: set.num_negative as u8, num_positive_pics: set.num_positive() as u8, ..Default::default() };
    for (side, start) in [(0, 0), (1, set.num_negative)] {
        let end = if side == 0 { set.num_negative } else { set.delta_poc.len() };
        let mut before = 0;
        for (i, j) in (start..end).enumerate().take(16) {
            let step = (set.delta_poc[j] - before).unsigned_abs() - 1;
            before = set.delta_poc[j];
            let used = u16::from(set.used[j]) << i;
            if side == 0 {
                (out.delta_poc_s0_minus1[i], out.used_by_curr_pic_s0_flag) = (step as u16, out.used_by_curr_pic_s0_flag | used);
            } else {
                (out.delta_poc_s1_minus1[i], out.used_by_curr_pic_s1_flag) = (step as u16, out.used_by_curr_pic_s1_flag | used);
            }
        }
    }
    out
}

/// Like `h264_parameters`.
pub fn hevc_parameters(vps: Option<&hevc::Vps>, sps: &hevc::Sps, pps: &hevc::Pps) -> Res<Chain> {
    use StdVideoH265PpsFlags as P;
    use StdVideoH265SpsFlags as S;
    let kept = Kept::default();
    let sps_tier = hevc_tier(&sps.ptl)?;
    let sps_buffers = hevc_buffers(&sps.ordering);
    // If the VPS is missing in the stream, what the sequence says is enough.
    let vps_tier = vps.map_or(Ok(sps_tier), |vps| hevc_tier(&vps.ptl)).unwrap_or(sps_tier);
    let vps_buffers = vps.map_or(sps_buffers, |vps| hevc_buffers(&vps.ordering));
    let (layers, nesting, info) =
        vps.map_or((sps.max_sub_layers, sps.temporal_id_nesting, true), |v| (v.max_sub_layers, v.temporal_id_nesting, v.sub_layer_ordering_info_present));
    let std_vps = StdVideoH265VideoParameterSet {
        flags: StdVideoH265VpsFlags(
            bit(nesting, StdVideoH265VpsFlags::vps_temporal_id_nesting_flag) | bit(info, StdVideoH265VpsFlags::vps_sub_layer_ordering_info_present_flag),
        ),
        vps_video_parameter_set_id: sps.vps_id,
        vps_max_sub_layers_minus1: layers - 1,
        pDecPicBufMgr: kept.put(vps_buffers),
        pProfileTierLevel: kept.put(vps_tier),
        ..Default::default()
    };
    let sps_lists = hevc_scaling(&sps.scaling_list.as_deref().cloned().unwrap_or_default());
    let sets: Vec<_> = sps.short_term_rps.iter().map(hevc_set).collect();
    let mut long = StdVideoH265LongTermRefPicsSps::default();
    for (i, &(lsb, used)) in sps.long_term_sps.iter().enumerate().take(32) {
        long.lt_ref_pic_poc_lsb_sps[i] = lsb;
        long.used_by_curr_pic_lt_sps_flag |= u32::from(used) << i;
    }
    let window = sps.conformance_window.unwrap_or_default();
    let flags = bit(sps.temporal_id_nesting, S::sps_temporal_id_nesting_flag)
        | bit(sps.conformance_window.is_some(), S::conformance_window_flag)
        | bit(sps.sub_layer_ordering_info_present, S::sps_sub_layer_ordering_info_present_flag)
        | bit(sps.scaling_list_enabled, S::scaling_list_enabled_flag)
        | bit(sps.scaling_list.is_some(), S::sps_scaling_list_data_present_flag)
        | bit(sps.amp_enabled, S::amp_enabled_flag)
        | bit(sps.sample_adaptive_offset_enabled, S::sample_adaptive_offset_enabled_flag)
        | bit(sps.pcm.is_some(), S::pcm_enabled_flag)
        | bit(sps.pcm.is_some_and(|p| p.loop_filter_disabled), S::pcm_loop_filter_disabled_flag)
        | bit(sps.long_term_ref_pics_present, S::long_term_ref_pics_present_flag)
        | bit(sps.temporal_mvp_enabled, S::sps_temporal_mvp_enabled_flag)
        | bit(sps.strong_intra_smoothing_enabled, S::strong_intra_smoothing_enabled_flag);
    let mut std_sps = StdVideoH265SequenceParameterSet {
        flags: StdVideoH265SpsFlags(flags),
        chroma_format_idc: sps.chroma_format_idc.into(),
        pic_width_in_luma_samples: sps.width,
        pic_height_in_luma_samples: sps.height,
        sps_video_parameter_set_id: sps.vps_id,
        sps_max_sub_layers_minus1: sps.max_sub_layers - 1,
        sps_seq_parameter_set_id: sps.id,
        bit_depth_luma_minus8: sps.bit_depth_luma - 8,
        bit_depth_chroma_minus8: sps.bit_depth_chroma - 8,
        log2_max_pic_order_cnt_lsb_minus4: sps.log2_max_poc_lsb - 4,
        log2_min_luma_coding_block_size_minus3: sps.log2_min_cb - 3,
        log2_diff_max_min_luma_coding_block_size: sps.log2_ctb - sps.log2_min_cb,
        log2_min_luma_transform_block_size_minus2: sps.log2_min_tb - 2,
        log2_diff_max_min_luma_transform_block_size: sps.log2_max_tb - sps.log2_min_tb,
        max_transform_hierarchy_depth_inter: sps.max_transform_hierarchy_depth_inter,
        max_transform_hierarchy_depth_intra: sps.max_transform_hierarchy_depth_intra,
        num_short_term_ref_pic_sets: sets.len() as u8,
        num_long_term_ref_pics_sps: sps.long_term_sps.len() as u8,
        conf_win_left_offset: window[0],
        conf_win_right_offset: window[1],
        conf_win_top_offset: window[2],
        conf_win_bottom_offset: window[3],
        pProfileTierLevel: kept.put(sps_tier),
        pDecPicBufMgr: kept.put(sps_buffers),
        pScalingLists: if sps.scaling_list_enabled { kept.put(sps_lists) } else { null() },
        pShortTermRefPicSet: kept.list(sets),
        pLongTermRefPicsSps: if sps.long_term_ref_pics_present { kept.put(long) } else { null() },
        ..Default::default()
    };
    if let Some(pcm) = &sps.pcm {
        std_sps.pcm_sample_bit_depth_luma_minus1 = pcm.bit_depth_luma - 1;
        std_sps.pcm_sample_bit_depth_chroma_minus1 = pcm.bit_depth_chroma - 1;
        std_sps.log2_min_pcm_luma_coding_block_size_minus3 = pcm.log2_min_cb - 3;
        std_sps.log2_diff_max_min_pcm_luma_coding_block_size = pcm.log2_max_cb - pcm.log2_min_cb;
    }
    let pps_lists = pps.scaling_list.as_deref().map(hevc_scaling);
    let flags = bit(pps.dependent_slice_segments_enabled, P::dependent_slice_segments_enabled_flag)
        | bit(pps.output_flag_present, P::output_flag_present_flag)
        | bit(pps.sign_data_hiding_enabled, P::sign_data_hiding_enabled_flag)
        | bit(pps.cabac_init_present, P::cabac_init_present_flag)
        | bit(pps.constrained_intra_pred, P::constrained_intra_pred_flag)
        | bit(pps.transform_skip_enabled, P::transform_skip_enabled_flag)
        | bit(pps.cu_qp_delta_enabled, P::cu_qp_delta_enabled_flag)
        | bit(pps.slice_chroma_qp_offsets_present, P::pps_slice_chroma_qp_offsets_present_flag)
        | bit(pps.weighted_pred, P::weighted_pred_flag)
        | bit(pps.weighted_bipred, P::weighted_bipred_flag)
        | bit(pps.transquant_bypass_enabled, P::transquant_bypass_enabled_flag)
        | bit(pps.tiles_enabled, P::tiles_enabled_flag)
        | bit(pps.entropy_coding_sync_enabled, P::entropy_coding_sync_enabled_flag)
        | bit(pps.tiles.uniform_spacing, P::uniform_spacing_flag)
        | bit(pps.tiles.loop_filter_across, P::loop_filter_across_tiles_enabled_flag)
        | bit(pps.loop_filter_across_slices_enabled, P::pps_loop_filter_across_slices_enabled_flag)
        | bit(pps.deblocking_filter_control_present, P::deblocking_filter_control_present_flag)
        | bit(pps.deblocking_filter_override_enabled, P::deblocking_filter_override_enabled_flag)
        | bit(pps.deblocking_filter_disabled, P::pps_deblocking_filter_disabled_flag)
        | bit(pps_lists.is_some(), P::pps_scaling_list_data_present_flag)
        | bit(pps.lists_modification_present, P::lists_modification_present_flag)
        | bit(pps.slice_segment_header_extension_present, P::slice_segment_header_extension_present_flag);
    let mut std_pps = StdVideoH265PictureParameterSet {
        flags: StdVideoH265PpsFlags(flags),
        pps_pic_parameter_set_id: pps.id,
        pps_seq_parameter_set_id: sps.id,
        sps_video_parameter_set_id: sps.vps_id,
        num_extra_slice_header_bits: pps.num_extra_slice_header_bits,
        num_ref_idx_l0_default_active_minus1: pps.num_ref_idx_default_active[0] - 1,
        num_ref_idx_l1_default_active_minus1: pps.num_ref_idx_default_active[1] - 1,
        init_qp_minus26: pps.init_qp - 26,
        diff_cu_qp_delta_depth: pps.diff_cu_qp_delta_depth,
        pps_cb_qp_offset: pps.cb_qp_offset,
        pps_cr_qp_offset: pps.cr_qp_offset,
        pps_beta_offset_div2: pps.beta_offset_div2,
        pps_tc_offset_div2: pps.tc_offset_div2,
        log2_parallel_merge_level_minus2: pps.log2_parallel_merge_level - 2,
        num_tile_columns_minus1: pps.tiles.columns.len().saturating_sub(2) as u8,
        num_tile_rows_minus1: pps.tiles.rows.len().saturating_sub(2) as u8,
        pScalingLists: pps_lists.map_or(null(), |lists| kept.put(lists)),
        ..Default::default()
    };
    for (out, bounds) in [(&mut std_pps.column_width_minus1[..], &pps.tiles.columns), (&mut std_pps.row_height_minus1[..], &pps.tiles.rows)] {
        if bounds.len() - 1 > out.len() + 1 {
            return Err("too many tiles".into());
        }
        for (out, pair) in out.iter_mut().zip(bounds.windows(2)) {
            *out = (pair[1] - pair[0] - 1) as u16;
        }
    }
    let add = VkVideoDecodeH265SessionParametersAddInfoKHR {
        stdVPSCount: 1,
        pStdVPSs: kept.put(std_vps),
        stdSPSCount: 1,
        pStdSPSs: kept.put(std_sps),
        stdPPSCount: 1,
        pStdPPSs: kept.put(std_pps),
        ..Default::default()
    };
    let create = VkVideoDecodeH265SessionParametersCreateInfoKHR { maxStdVPSCount: 1, maxStdSPSCount: 1, maxStdPPSCount: 1, pParametersAddInfo: kept.put(add), ..Default::default() };
    Ok(Chain { start: kept.put(create).cast(), kept })
}

pub fn vp9_profile(header: &vp9::Header) -> Res<Profile> {
    let f = &header.format;
    if (f.sx, f.sy) != (1, 1) || !matches!((header.profile, f.depth), (0, 8) | (2, 10)) {
        return Err("VP9 with anything but 4:2:0 in 8 or 10 bits".into());
    }
    if f.width % 2 != 0 || f.height % 2 != 0 {
        return Err("VP9 with odd dimensions".into());
    }
    Ok(Profile { codec: Codec::Vp9, idc: header.profile.into(), depth: f.depth, interlaced: false, grain: false })
}

/// The header of the picture, and what it points at.
pub struct Vp9Info {
    info: StdVideoDecodeVP9PictureInfo,
    colour: StdVideoVP9ColorConfig,
    filter: StdVideoVP9LoopFilter,
    segments: StdVideoVP9Segmentation,
}

impl Vp9Info {
    pub fn new(picture: &vp9::Coded) -> Self {
        use {StdVideoDecodeVP9PictureInfoFlags as P, StdVideoVP9LoopFilterFlags as L, StdVideoVP9SegmentationFlags as S};
        let h = &picture.header;
        let (f, s) = (&h.loop_filter, &h.segmentation);
        let flags = [
            (h.error_resilient, P::error_resilient_mode),
            (h.intra && !h.key, P::intra_only),
            (h.high_precision, P::allow_high_precision_mv),
            (h.refresh_context, P::refresh_frame_context),
            (h.parallel, P::frame_parallel_decoding_mode),
            (s.enabled, P::segmentation_enabled),
            (h.show, P::show_frame),
            (picture.use_motion, P::UsePrevFrameMvs),
        ];
        let info = StdVideoDecodeVP9PictureInfo {
            flags: StdVideoDecodeVP9PictureInfoFlags(flags.iter().map(|&(on, mask)| bit(on, mask)).sum()),
            profile: h.profile as _,
            frame_type: if h.key { STD_VIDEO_VP9_FRAME_TYPE_KEY } else { STD_VIDEO_VP9_FRAME_TYPE_NON_KEY },
            frame_context_idx: h.context,
            reset_frame_context: h.reset_code,
            refresh_frame_flags: h.refresh,
            ref_frame_sign_bias_mask: h.sign_bias.iter().enumerate().map(|(i, &on)| u8::from(on) << i).sum(),
            interpolation_filter: h.filter as _,
            base_q_idx: h.base_quant,
            delta_q_y_dc: h.y_dc,
            delta_q_uv_dc: h.uv_dc,
            delta_q_uv_ac: h.uv_ac,
            tile_cols_log2: h.tiles.0,
            tile_rows_log2: h.tiles.1,
            ..Default::default()
        };
        let colour = StdVideoVP9ColorConfig {
            flags: StdVideoVP9ColorConfigFlags(bit(h.full_range, StdVideoVP9ColorConfigFlags::color_range)),
            BitDepth: h.format.depth,
            subsampling_x: h.format.sx,
            subsampling_y: h.format.sy,
            color_space: h.colour as _,
            ..Default::default()
        };
        let changed = f.changed.unwrap_or_default();
        let filter = StdVideoVP9LoopFilter {
            flags: StdVideoVP9LoopFilterFlags(bit(f.deltas, L::loop_filter_delta_enabled) | bit(f.changed.is_some(), L::loop_filter_delta_update)),
            loop_filter_level: f.level,
            loop_filter_sharpness: f.sharpness,
            update_ref_delta: changed.0,
            loop_filter_ref_deltas: f.reference,
            update_mode_delta: changed.1,
            loop_filter_mode_deltas: f.mode,
        };
        let segments = StdVideoVP9Segmentation {
            flags: StdVideoVP9SegmentationFlags(
                bit(s.update_map, S::segmentation_update_map)
                    | bit(s.temporal, S::segmentation_temporal_update)
                    | bit(s.new_values, S::segmentation_update_data)
                    | bit(s.absolute, S::segmentation_abs_or_delta_update),
            ),
            segmentation_tree_probs: s.tree,
            segmentation_pred_prob: s.predicted,
            FeatureEnabled: s.segments.map(|s| u8::from(s.quant.is_some()) | u8::from(s.filter.is_some()) << 1 | u8::from(s.reference.is_some()) << 2 | u8::from(s.skip) << 3),
            FeatureData: s.segments.map(|s| [s.quant.unwrap_or(0), s.filter.unwrap_or(0), s.reference.unwrap_or(0).into(), 0]),
        };
        Self { info, colour, filter, segments }
    }

    /// The way the GPU gets it. Valid as long as `self` stays in place.
    pub fn link(&self) -> StdVideoDecodeVP9PictureInfo {
        StdVideoDecodeVP9PictureInfo { pColorConfig: &self.colour, pLoopFilter: &self.filter, pSegmentation: &self.segments, ..self.info }
    }
}

pub fn av1_profile(seq: &av1::header::SequenceHeader) -> Res<Profile> {
    if seq.seq_profile != 0 || seq.mono_chrome || (seq.subsampling_x, seq.subsampling_y) != (1, 1) || !matches!(seq.bit_depth, 8 | 10) {
        return Err("AV1 with anything but 4:2:0 in 8 or 10 bits".into());
    }
    if seq.operating_point_idc_selected >> 8 > 1 {
        return Err("AV1 with spatial layers".into());
    }
    Ok(Profile { codec: Codec::Av1, idc: STD_VIDEO_AV1_PROFILE_MAIN as u32, depth: seq.bit_depth, interlaced: false, grain: seq.film_grain_params_present })
}

/// Like `h264_parameters`.
pub fn av1_parameters(seq: &av1::header::SequenceHeader) -> Chain {
    use {StdVideoAV1ColorConfigFlags as C, StdVideoAV1SequenceHeaderFlags as S};
    let kept = Kept::default();
    let colour = StdVideoAV1ColorConfig {
        flags: StdVideoAV1ColorConfigFlags(
            bit(seq.mono_chrome, C::mono_chrome)
                | bit(seq.color_range, C::color_range)
                | bit(seq.separate_uv_delta_q, C::separate_uv_delta_q)
                | bit(seq.color_description_present_flag, C::color_description_present_flag),
        ),
        BitDepth: seq.bit_depth,
        subsampling_x: seq.subsampling_x,
        subsampling_y: seq.subsampling_y,
        color_primaries: seq.color_primaries as _,
        transfer_characteristics: seq.transfer_characteristics as _,
        matrix_coefficients: seq.matrix_coefficients as _,
        chroma_sample_position: seq.chroma_sample_position as _,
        ..Default::default()
    };
    let timing = StdVideoAV1TimingInfo {
        flags: StdVideoAV1TimingInfoFlags(bit(seq.equal_picture_interval, StdVideoAV1TimingInfoFlags::equal_picture_interval)),
        num_units_in_display_tick: seq.num_units_in_display_tick,
        time_scale: seq.time_scale,
        num_ticks_per_picture_minus_1: seq.num_ticks_per_picture_minus_1,
    };
    let flags = [
        (seq.still_picture, S::still_picture),
        (seq.reduced_still_picture_header, S::reduced_still_picture_header),
        (seq.use_128x128_superblock, S::use_128x128_superblock),
        (seq.enable_filter_intra, S::enable_filter_intra),
        (seq.enable_intra_edge_filter, S::enable_intra_edge_filter),
        (seq.enable_interintra_compound, S::enable_interintra_compound),
        (seq.enable_masked_compound, S::enable_masked_compound),
        (seq.enable_warped_motion, S::enable_warped_motion),
        (seq.enable_dual_filter, S::enable_dual_filter),
        (seq.enable_order_hint, S::enable_order_hint),
        (seq.enable_jnt_comp, S::enable_jnt_comp),
        (seq.enable_ref_frame_mvs, S::enable_ref_frame_mvs),
        (seq.frame_id_numbers_present_flag, S::frame_id_numbers_present_flag),
        (seq.enable_superres, S::enable_superres),
        (seq.enable_cdef, S::enable_cdef),
        (seq.enable_restoration, S::enable_restoration),
        (seq.film_grain_params_present, S::film_grain_params_present),
        (seq.timing_info_present_flag, S::timing_info_present_flag),
        (seq.initial_display_delay_present_flag, S::initial_display_delay_present_flag),
    ];
    let header = StdVideoAV1SequenceHeader {
        flags: StdVideoAV1SequenceHeaderFlags(flags.iter().map(|&(on, mask)| bit(on, mask)).sum()),
        seq_profile: seq.seq_profile as _,
        frame_width_bits_minus_1: seq.frame_width_bits_minus_1,
        frame_height_bits_minus_1: seq.frame_height_bits_minus_1,
        max_frame_width_minus_1: seq.max_frame_width_minus_1 as u16,
        max_frame_height_minus_1: seq.max_frame_height_minus_1 as u16,
        delta_frame_id_length_minus_2: seq.delta_frame_id_length_minus_2,
        additional_frame_id_length_minus_1: seq.additional_frame_id_length_minus_1,
        order_hint_bits_minus_1: seq.order_hint_bits_minus_1,
        seq_force_integer_mv: seq.seq_force_integer_mv,
        seq_force_screen_content_tools: seq.seq_force_screen_content_tools,
        pColorConfig: kept.put(colour),
        pTimingInfo: if seq.timing_info_present_flag { kept.put(timing) } else { null() },
        ..Default::default()
    };
    let create = VkVideoDecodeAV1SessionParametersCreateInfoKHR { pStdSequenceHeader: kept.put(header), ..Default::default() };
    Chain { start: kept.put(create).cast(), kept }
}

/// What later pictures need to know about a picture.
pub fn av1_reference(h: &av1::header::FrameHeader) -> StdVideoDecodeAV1ReferenceInfo {
    use StdVideoDecodeAV1ReferenceInfoFlags as R;
    StdVideoDecodeAV1ReferenceInfo {
        flags: StdVideoDecodeAV1ReferenceInfoFlags(bit(h.disable_frame_end_update_cdf, R::disable_frame_end_update_cdf) | bit(h.segmentation_enabled, R::segmentation_enabled)),
        frame_type: h.frame_type,
        RefFrameSignBias: h.ref_frame_sign_bias.iter().enumerate().map(|(i, &on)| u8::from(on) << i).sum(),
        OrderHint: h.order_hint as u8,
        SavedOrderHints: h.order_hints.map(|hint| hint as u8),
    }
}

/// The header of the picture, and what it points at.
pub struct Av1Info {
    info: StdVideoDecodeAV1PictureInfo,
    tiles: StdVideoAV1TileInfo,
    /// Where the columns and rows start, in blocks, and how many superblocks they are.
    columns: [Vec<u16>; 2],
    rows: [Vec<u16>; 2],
    quant: StdVideoAV1Quantization,
    segments: StdVideoAV1Segmentation,
    filter: StdVideoAV1LoopFilter,
    cdef: StdVideoAV1CDEF,
    restoration: StdVideoAV1LoopRestoration,
    motion: StdVideoAV1GlobalMotion,
    grain: StdVideoAV1FilmGrain,
}

impl Av1Info {
    pub fn new(h: &av1::header::FrameHeader) -> Self {
        use {StdVideoAV1LoopFilterFlags as L, StdVideoAV1QuantizationFlags as Q, StdVideoDecodeAV1PictureInfoFlags as P};
        let flags = [
            (h.error_resilient_mode, P::error_resilient_mode),
            (h.disable_cdf_update, P::disable_cdf_update),
            (h.use_superres, P::use_superres),
            (h.render_and_frame_size_different, P::render_and_frame_size_different),
            (h.allow_screen_content_tools, P::allow_screen_content_tools),
            (h.is_filter_switchable, P::is_filter_switchable),
            (h.force_integer_mv, P::force_integer_mv),
            (h.frame_size_override_flag, P::frame_size_override_flag),
            (h.buffer_removal_time_present_flag, P::buffer_removal_time_present_flag),
            (h.allow_intrabc, P::allow_intrabc),
            (h.frame_refs_short_signaling, P::frame_refs_short_signaling),
            (h.allow_high_precision_mv, P::allow_high_precision_mv),
            (h.is_motion_mode_switchable, P::is_motion_mode_switchable),
            (h.use_ref_frame_mvs, P::use_ref_frame_mvs),
            (h.disable_frame_end_update_cdf, P::disable_frame_end_update_cdf),
            (h.allow_warped_motion, P::allow_warped_motion),
            (h.reduced_tx_set, P::reduced_tx_set),
            (h.reference_select, P::reference_select),
            (h.skip_mode_present, P::skip_mode_present),
            (h.delta_q_present, P::delta_q_present),
            (h.delta_lf_present, P::delta_lf_present),
            (h.delta_lf_multi, P::delta_lf_multi),
            (h.segmentation_enabled, P::segmentation_enabled),
            (h.segmentation_update_map, P::segmentation_update_map),
            (h.segmentation_temporal_update, P::segmentation_temporal_update),
            (h.segmentation_update_data, P::segmentation_update_data),
            (h.uses_lr, P::UsesLr),
            (h.uses_chroma_lr, P::usesChromaLr),
            (h.film_grain_params.apply_grain, P::apply_grain),
        ];
        let mut expected = [0; 8];
        expected[1..].copy_from_slice(&h.expected_frame_id);
        let info = StdVideoDecodeAV1PictureInfo {
            flags: StdVideoDecodeAV1PictureInfoFlags(flags.iter().map(|&(on, mask)| bit(on, mask)).sum()),
            frame_type: h.frame_type as _,
            current_frame_id: h.current_frame_id,
            OrderHint: h.order_hint as u8,
            primary_ref_frame: h.primary_ref_frame as u8,
            refresh_frame_flags: h.refresh_frame_flags,
            interpolation_filter: h.interpolation_filter as _,
            TxMode: h.tx_mode as _,
            delta_q_res: h.delta_q_res,
            delta_lf_res: h.delta_lf_res,
            SkipModeFrame: h.skip_mode_frame.map(|frame| frame.max(0) as u8),
            coded_denom: h.coded_denom,
            OrderHints: h.order_hints.map(|hint| hint as u8),
            expectedFrameId: expected,
            ..Default::default()
        };
        let block = if h.seq.use_128x128_superblock { 32 } else { 16 };
        let split = |starts: &[usize]| {
            let sizes = starts.windows(2).map(|w| ((w[1] - w[0]).div_ceil(block) - 1) as u16).collect();
            [starts.iter().map(|&at| at as u16).collect(), sizes]
        };
        let tiles = StdVideoAV1TileInfo {
            flags: StdVideoAV1TileInfoFlags(bit(h.uniform_tile_spacing_flag, StdVideoAV1TileInfoFlags::uniform_tile_spacing_flag)),
            TileCols: h.tile_cols as u8,
            TileRows: h.tile_rows as u8,
            context_update_tile_id: h.context_update_tile_id as u16,
            tile_size_bytes_minus_1: h.tile_size_bytes_minus_1,
            ..Default::default()
        };
        let quant = StdVideoAV1Quantization {
            flags: StdVideoAV1QuantizationFlags(bit(h.using_qmatrix, Q::using_qmatrix) | bit(h.diff_uv_delta, Q::diff_uv_delta)),
            base_q_idx: h.base_q_idx as u8,
            DeltaQYDc: h.delta_q_y_dc as i8,
            DeltaQUDc: h.delta_q_u_dc as i8,
            DeltaQUAc: h.delta_q_u_ac as i8,
            DeltaQVDc: h.delta_q_v_dc as i8,
            DeltaQVAc: h.delta_q_v_ac as i8,
            qm_y: h.qm_y,
            qm_u: h.qm_u,
            qm_v: h.qm_v,
        };
        let segments = StdVideoAV1Segmentation {
            FeatureEnabled: h.feature_enabled.map(|s| s.iter().enumerate().map(|(j, &on)| u8::from(on) << j).sum()),
            FeatureData: h.feature_data.map(|s| s.map(|v| v as i16)),
        };
        // All values are included, so if anything changes all count as new.
        let update = h.loop_filter_delta_update;
        let filter = StdVideoAV1LoopFilter {
            flags: StdVideoAV1LoopFilterFlags(bit(h.loop_filter_delta_enabled, L::loop_filter_delta_enabled) | bit(update, L::loop_filter_delta_update)),
            loop_filter_level: h.loop_filter_level.map(|v| v as u8),
            loop_filter_sharpness: h.loop_filter_sharpness as u8,
            update_ref_delta: if update { 0xff } else { 0 },
            loop_filter_ref_deltas: h.loop_filter_ref_deltas.map(|v| v as i8),
            update_mode_delta: if update { 3 } else { 0 },
            loop_filter_mode_deltas: h.loop_filter_mode_deltas.map(|v| v as i8),
        };
        // Strength 4 is written as 3 in the stream, and that is how Vulkan wants it.
        let second = |list: [i32; 8]| list.map(|v| if v == 4 { 3 } else { v as u8 });
        let cdef = StdVideoAV1CDEF {
            cdef_damping_minus_3: h.cdef_damping_minus_3,
            cdef_bits: h.cdef_bits,
            cdef_y_pri_strength: h.cdef_y_pri_strength.map(|v| v as u8),
            cdef_y_sec_strength: second(h.cdef_y_sec_strength),
            cdef_uv_pri_strength: h.cdef_uv_pri_strength.map(|v| v as u8),
            cdef_uv_sec_strength: second(h.cdef_uv_sec_strength),
        };
        let restoration = StdVideoAV1LoopRestoration {
            FrameRestorationType: h.frame_restoration_type.map(|v| v as _),
            // Size 32, 64, 128 or 256 as 0 to 3.
            LoopRestorationSize: h.loop_restoration_size.map(|size| (size.max(32).ilog2() - 5) as u16),
        };
        let motion = StdVideoAV1GlobalMotion { GmType: h.gm_type, gm_params: h.gm_params };
        Self { info, tiles, columns: split(&h.mi_col_starts[..=h.tile_cols]), rows: split(&h.mi_row_starts[..=h.tile_rows]), quant, segments, filter, cdef, restoration, motion, grain: grain(&h.film_grain_params) }
    }

    /// The way the GPU gets it: the tiles, and the picture without them. Valid as long as
    /// `self` stays in place.
    pub fn tiles(&self) -> StdVideoAV1TileInfo {
        StdVideoAV1TileInfo {
            pMiColStarts: self.columns[0].as_ptr(),
            pMiRowStarts: self.rows[0].as_ptr(),
            pWidthInSbsMinus1: self.columns[1].as_ptr(),
            pHeightInSbsMinus1: self.rows[1].as_ptr(),
            ..self.tiles
        }
    }

    pub fn link(&self, tiles: &StdVideoAV1TileInfo) -> StdVideoDecodeAV1PictureInfo {
        StdVideoDecodeAV1PictureInfo {
            pTileInfo: tiles,
            pQuantization: &self.quant,
            pSegmentation: &self.segments,
            pLoopFilter: &self.filter,
            pCDEF: &self.cdef,
            pLoopRestoration: &self.restoration,
            pGlobalMotion: &self.motion,
            pFilmGrain: &self.grain,
            ..self.info
        }
    }
}

fn grain(g: &av1::types::FilmGrainParams) -> StdVideoAV1FilmGrain {
    use StdVideoAV1FilmGrainFlags as F;
    StdVideoAV1FilmGrain {
        flags: StdVideoAV1FilmGrainFlags(
            bit(g.chroma_scaling_from_luma, F::chroma_scaling_from_luma)
                | bit(g.overlap_flag, F::overlap_flag)
                | bit(g.clip_to_restricted_range, F::clip_to_restricted_range)
                | bit(g.update_grain, F::update_grain),
        ),
        grain_scaling_minus_8: g.grain_scaling_minus_8,
        ar_coeff_lag: g.ar_coeff_lag,
        ar_coeff_shift_minus_6: g.ar_coeff_shift_minus_6,
        grain_scale_shift: g.grain_scale_shift,
        grain_seed: g.grain_seed,
        num_y_points: g.num_y_points,
        point_y_value: g.point_y_value,
        point_y_scaling: g.point_y_scaling,
        num_cb_points: g.num_cb_points,
        point_cb_value: g.point_cb_value,
        point_cb_scaling: g.point_cb_scaling,
        num_cr_points: g.num_cr_points,
        point_cr_value: g.point_cr_value,
        point_cr_scaling: g.point_cr_scaling,
        // The numbers have 128 added, in a signed type: the same bits.
        ar_coeffs_y_plus_128: g.ar_coeffs_y_plus_128.map(|v| v as i8),
        ar_coeffs_cb_plus_128: g.ar_coeffs_cb_plus_128.map(|v| v as i8),
        ar_coeffs_cr_plus_128: g.ar_coeffs_cr_plus_128.map(|v| v as i8),
        cb_mult: g.cb_mult,
        cb_luma_mult: g.cb_luma_mult,
        cb_offset: g.cb_offset,
        cr_mult: g.cr_mult,
        cr_luma_mult: g.cr_luma_mult,
        cr_offset: g.cr_offset,
        ..Default::default()
    }
}
