//! What the driver in Windows is given about a picture (DXVA), and how it is filled in from
//! our headers. The names are Microsoft's. The sizes are checked against dxva.h.
#![allow(non_snake_case, non_camel_case_types)]
use crate::video::card::Fault;
use crate::video::card::surfaces::{Buffers, Words};
use crate::video::card::numbers::{Plain, flags, pack};
use crate::video::{av1, h264, hevc, vp9};

type Res<T> = Result<T, Fault>;

macro_rules! plain {
    ($($(#[$doc:meta])* $name:ident: $size:literal { $($field:ident: $type:ty,)* })*) => {$(
        $(#[$doc])*
        #[repr(C, packed)]
        #[derive(Clone, Copy)]
        pub struct $name { $(pub $field: $type,)* }
        const _: () = assert!(size_of::<$name>() == $size);
        // SAFETY: packed, and only numbers or other structures like this.
        unsafe impl Plain for $name {}
    )*};
}

/// A free place in a list.
pub const NONE: u8 = 0xff;

plain! {
    DXVA_PicParams_H264: 1040 {
        wFrameWidthInMbsMinus1: u16,
        wFrameHeightInMbsMinus1: u16,
        CurrPic: u8,
        num_ref_frames: u8,
        wBitFields: u16,
        bit_depth_luma_minus8: u8,
        bit_depth_chroma_minus8: u8,
        Reserved16Bits: u16,
        StatusReportFeedbackNumber: u32,
        RefFrameList: [u8; 16],
        CurrFieldOrderCnt: [i32; 2],
        FieldOrderCntList: [[i32; 2]; 16],
        pic_init_qs_minus26: i8,
        chroma_qp_index_offset: i8,
        second_chroma_qp_index_offset: i8,
        ContinuationFlag: u8,
        pic_init_qp_minus26: i8,
        num_ref_idx_l0_active_minus1: u8,
        num_ref_idx_l1_active_minus1: u8,
        Reserved8BitsA: u8,
        FrameNumList: [u16; 16],
        UsedForReferenceFlags: u32,
        NonExistingFrameFlags: u16,
        frame_num: u16,
        log2_max_frame_num_minus4: u8,
        pic_order_cnt_type: u8,
        log2_max_pic_order_cnt_lsb_minus4: u8,
        delta_pic_order_always_zero_flag: u8,
        direct_8x8_inference_flag: u8,
        entropy_coding_mode_flag: u8,
        pic_order_present_flag: u8,
        num_slice_groups_minus1: u8,
        slice_group_map_type: u8,
        deblocking_filter_control_present_flag: u8,
        redundant_pic_cnt_present_flag: u8,
        Reserved8BitsB: u8,
        slice_group_change_rate_minus1: u16,
        SliceGroupMap: [u8; 810],
    }
    DXVA_Qmatrix_H264: 224 {
        bScalingLists4x4: [[u8; 16]; 6],
        bScalingLists8x8: [[u8; 64]; 2],
    }
    /// The same for H.264, HEVC and VP9.
    DXVA_Slice_Short: 10 {
        BSNALunitDataLocation: u32,
        SliceBytesInBuffer: u32,
        wBadSliceChopping: u16,
    }
    DXVA_PicParams_HEVC: 232 {
        PicWidthInMinCbsY: u16,
        PicHeightInMinCbsY: u16,
        wFormatAndSequenceInfoFlags: u16,
        CurrPic: u8,
        sps_max_dec_pic_buffering_minus1: u8,
        log2_min_luma_coding_block_size_minus3: u8,
        log2_diff_max_min_luma_coding_block_size: u8,
        log2_min_transform_block_size_minus2: u8,
        log2_diff_max_min_transform_block_size: u8,
        max_transform_hierarchy_depth_inter: u8,
        max_transform_hierarchy_depth_intra: u8,
        num_short_term_ref_pic_sets: u8,
        num_long_term_ref_pics_sps: u8,
        num_ref_idx_l0_default_active_minus1: u8,
        num_ref_idx_l1_default_active_minus1: u8,
        init_qp_minus26: i8,
        ucNumDeltaPocsOfRefRpsIdx: u8,
        wNumBitsForShortTermRPSInSlice: u16,
        ReservedBits2: u16,
        dwCodingParamToolFlags: u32,
        dwCodingSettingPicturePropertyFlags: u32,
        pps_cb_qp_offset: i8,
        pps_cr_qp_offset: i8,
        num_tile_columns_minus1: u8,
        num_tile_rows_minus1: u8,
        column_width_minus1: [u16; 19],
        row_height_minus1: [u16; 21],
        diff_cu_qp_delta_depth: u8,
        pps_beta_offset_div2: i8,
        pps_tc_offset_div2: i8,
        log2_parallel_merge_level_minus2: u8,
        CurrPicOrderCntVal: i32,
        RefPicList: [u8; 15],
        ReservedBits5: u8,
        PicOrderCntValList: [i32; 15],
        RefPicSetStCurrBefore: [u8; 8],
        RefPicSetStCurrAfter: [u8; 8],
        RefPicSetLtCurr: [u8; 8],
        ReservedBits6: u16,
        ReservedBits7: u16,
        StatusReportFeedbackNumber: u32,
    }
    DXVA_Qmatrix_HEVC: 1000 {
        ucScalingLists0: [[u8; 16]; 6],
        ucScalingLists1: [[u8; 64]; 6],
        ucScalingLists2: [[u8; 64]; 6],
        ucScalingLists3: [[u8; 64]; 2],
        ucScalingListDCCoefSizeID2: [u8; 6],
        ucScalingListDCCoefSizeID3: [u8; 2],
    }
    DXVA_segmentation_VP9: 83 {
        wSegmentInfoFlags: u8,
        tree_probs: [u8; 7],
        pred_probs: [u8; 3],
        feature_data: [[i16; 4]; 8],
        feature_mask: [u8; 8],
    }
    DXVA_PicParams_VP9: 208 {
        CurrPic: u8,
        profile: u8,
        wFormatAndPictureInfoFlags: u16,
        width: u32,
        height: u32,
        BitDepthMinus8Luma: u8,
        BitDepthMinus8Chroma: u8,
        interp_filter: u8,
        Reserved8Bits: u8,
        ref_frame_map: [u8; 8],
        ref_frame_coded_width: [u32; 8],
        ref_frame_coded_height: [u32; 8],
        frame_refs: [u8; 3],
        ref_frame_sign_bias: [i8; 4],
        filter_level: i8,
        sharpness_level: i8,
        wControlInfoFlags: u8,
        ref_deltas: [i8; 4],
        mode_deltas: [i8; 2],
        base_qindex: i16,
        y_dc_delta_q: i8,
        uv_dc_delta_q: i8,
        uv_ac_delta_q: i8,
        stVP9Segments: DXVA_segmentation_VP9,
        log2_tile_cols: u8,
        log2_tile_rows: u8,
        uncompressed_header_size_byte_aligned: u16,
        first_partition_size: u16,
        Reserved16Bits: u16,
        Reserved32Bits: u32,
        StatusReportFeedbackNumber: u32,
    }
    DXVA_PicEntry_AV1: 36 {
        width: u32,
        height: u32,
        wmmat: [i32; 6],
        GlobalMotionFlags: u8,
        Index: u8,
        Reserved16Bits: u16,
    }
    AV1_tiles: 260 {
        cols: u8,
        rows: u8,
        context_update_id: u16,
        widths: [u16; 64],
        heights: [u16; 64],
    }
    AV1_loop_filter: 28 {
        filter_level: [u8; 2],
        filter_level_u: u8,
        filter_level_v: u8,
        sharpness_level: u8,
        ControlFlags: u8,
        ref_deltas: [i8; 8],
        mode_deltas: [i8; 2],
        delta_lf_res: u8,
        frame_restoration_type: [u8; 3],
        log2_restoration_unit_size: [u16; 3],
        Reserved16Bits: u16,
    }
    AV1_quantization: 12 {
        ControlFlags: u8,
        base_qindex: u8,
        y_dc_delta_q: i8,
        u_dc_delta_q: i8,
        v_dc_delta_q: i8,
        u_ac_delta_q: i8,
        v_ac_delta_q: i8,
        qm_y: u8,
        qm_u: u8,
        qm_v: u8,
        Reserved16Bits: u16,
    }
    AV1_cdef: 17 {
        ControlFlags: u8,
        y_strengths: [u8; 8],
        uv_strengths: [u8; 8],
    }
    AV1_segmentation: 140 {
        ControlFlags: u8,
        Reserved24Bits: [u8; 3],
        feature_mask: [u8; 8],
        feature_data: [[i16; 8]; 8],
    }
    /// Only zeros: pictures with film grain are decoded in software.
    AV1_film_grain: 158 {
        all: [u8; 158],
    }
    DXVA_PicParams_AV1: 912 {
        width: u32,
        height: u32,
        max_width: u32,
        max_height: u32,
        CurrPicTextureIndex: u8,
        superres_denom: u8,
        bitdepth: u8,
        seq_profile: u8,
        tiles: AV1_tiles,
        CodingParamToolFlags: u32,
        FormatAndPictureInfoFlags: u8,
        primary_ref_frame: u8,
        order_hint: u8,
        order_hint_bits: u8,
        frame_refs: [DXVA_PicEntry_AV1; 7],
        RefFrameMapTextureIndex: [u8; 8],
        loop_filter: AV1_loop_filter,
        quantization: AV1_quantization,
        cdef: AV1_cdef,
        interp_filter: u8,
        segmentation: AV1_segmentation,
        film_grain: AV1_film_grain,
        Reserved32Bits: u32,
        StatusReportFeedbackNumber: u32,
    }
    DXVA_Tile_AV1: 16 {
        DataOffset: u32,
        DataSize: u32,
        row: u16,
        column: u16,
        Reserved16Bits: u16,
        anchor_frame: u8,
        Reserved8Bits: u8,
    }
}

const _: () = {
    use std::mem::offset_of;
    assert!(offset_of!(DXVA_PicParams_H264, FieldOrderCntList) == 40 && offset_of!(DXVA_PicParams_H264, FrameNumList) == 176);
    assert!(offset_of!(DXVA_PicParams_H264, UsedForReferenceFlags) == 208 && offset_of!(DXVA_PicParams_H264, SliceGroupMap) == 230);
    assert!(offset_of!(DXVA_PicParams_HEVC, dwCodingParamToolFlags) == 24 && offset_of!(DXVA_PicParams_HEVC, column_width_minus1) == 36);
    assert!(offset_of!(DXVA_PicParams_HEVC, CurrPicOrderCntVal) == 120 && offset_of!(DXVA_PicParams_HEVC, PicOrderCntValList) == 140);
    assert!(offset_of!(DXVA_PicParams_VP9, frame_refs) == 88 && offset_of!(DXVA_PicParams_VP9, base_qindex) == 104);
    assert!(offset_of!(DXVA_PicParams_VP9, stVP9Segments) == 109);
    assert!(offset_of!(DXVA_PicParams_AV1, CodingParamToolFlags) == 280 && offset_of!(DXVA_PicParams_AV1, frame_refs) == 288);
    assert!(offset_of!(DXVA_PicParams_AV1, loop_filter) == 548 && offset_of!(DXVA_PicParams_AV1, quantization) == 576);
    assert!(offset_of!(DXVA_PicParams_AV1, cdef) == 588 && offset_of!(DXVA_PicParams_AV1, segmentation) == 606 && offset_of!(DXVA_PicParams_AV1, film_grain) == 746);
};

/// Surface in seven bits, and a flag at the top.
fn entry(surface: u32, flag: bool) -> u8 {
    surface as u8 | u8::from(flag) << 7
}

pub fn h264(picture: &h264::Picture, refs: &[h264::RefFrame], number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<(DXVA_PicParams_H264, DXVA_Qmatrix_H264)> {
    use h264::{Kind, Mark, Structure};
    let (sps, pps) = (&picture.sps, &picture.pps);
    let field = picture.structure != Structure::Frame;
    let missing = || Fault::Gone("a reference is not on the GPU".into());
    let mut p = DXVA_PicParams_H264 {
        wFrameWidthInMbsMinus1: (sps.mb_width() - 1) as u16,
        wFrameHeightInMbsMinus1: (sps.mb_height() - 1) as u16,
        CurrPic: entry(surface(picture.id).ok_or_else(missing)?, picture.structure == Structure::Bottom),
        num_ref_frames: sps.max_num_ref_frames,
        wBitFields: pack(&[
            (field.into(), 1),
            ((sps.mb_adaptive_frame_field && !field).into(), 1),
            (0, 2),
            (sps.chroma_format_idc.into(), 2),
            ((picture.nal_ref_idc != 0).into(), 1),
            (pps.constrained_intra_pred.into(), 1),
            (pps.weighted_pred.into(), 1),
            (pps.weighted_bipred_idc.into(), 2),
            // Always, when slice groups are not used.
            (1, 1),
            (sps.frame_mbs_only.into(), 1),
            (pps.transform_8x8_mode.into(), 1),
            // MinLumaBipredSize8x8Flag, which follows from the level (A.3.3.2).
            ((sps.level_idc >= 31).into(), 1),
            ((picture.kind == Kind::I).into(), 1),
        ]) as u16,
        // This is how the one decoding from the bits of the stream says that it follows the standard.
        Reserved16Bits: 3,
        StatusReportFeedbackNumber: number,
        RefFrameList: [NONE; 16],
        CurrFieldOrderCnt: match picture.structure {
            Structure::Frame => picture.poc,
            Structure::Top => [picture.poc[0], 0],
            Structure::Bottom => [0, picture.poc[1]],
        },
        pic_init_qs_minus26: pps.pic_init_qs_minus26,
        chroma_qp_index_offset: pps.chroma_qp_index_offset,
        second_chroma_qp_index_offset: pps.second_chroma_qp_index_offset,
        // The rest of the fields are included.
        ContinuationFlag: 1,
        pic_init_qp_minus26: pps.pic_init_qp_minus26,
        num_ref_idx_l0_active_minus1: pps.num_ref_idx_default_active[0] - 1,
        num_ref_idx_l1_active_minus1: pps.num_ref_idx_default_active[1] - 1,
        frame_num: picture.frame_num as u16,
        log2_max_frame_num_minus4: sps.log2_max_frame_num.saturating_sub(4),
        pic_order_cnt_type: sps.pic_order_cnt_type,
        log2_max_pic_order_cnt_lsb_minus4: sps.log2_max_pic_order_cnt_lsb.saturating_sub(4),
        delta_pic_order_always_zero_flag: sps.delta_pic_order_always_zero.into(),
        direct_8x8_inference_flag: sps.direct_8x8_inference.into(),
        entropy_coding_mode_flag: pps.entropy_coding_mode.into(),
        pic_order_present_flag: pps.bottom_field_pic_order_in_frame_present.into(),
        deblocking_filter_control_present_flag: pps.deblocking_filter_control_present.into(),
        redundant_pic_cnt_present_flag: pps.redundant_pic_cnt_present.into(),
        ..Plain::zero()
    };
    if refs.len() > 16 {
        return Err("too many references".into());
    }
    for (n, r) in refs.iter().enumerate() {
        let used = r.fields.map(|f| f.mark != Mark::Unused);
        let long = r.fields.iter().any(|f| f.mark == Mark::Long);
        p.RefFrameList[n] = entry(surface(r.id).ok_or_else(missing)?, long);
        let mut orders = p.FieldOrderCntList;
        orders[n] = [0, 1].map(|i| if used[i] { r.fields[i].poc } else { 0 });
        p.FieldOrderCntList = orders;
        let mut numbers = p.FrameNumList;
        numbers[n] = if long { r.long_term_frame_idx } else { r.frame_num } as u16;
        p.FrameNumList = numbers;
        p.UsedForReferenceFlags |= flags(&used) << (2 * n);
    }
    let lists = &pps.scaling;
    Ok((p, DXVA_Qmatrix_H264 { bScalingLists4x4: lists.l4x4, bScalingLists8x8: [lists.l8x8[0], lists.l8x8[1]] }))
}

pub fn hevc(picture: &hevc::Picture, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<(DXVA_PicParams_HEVC, Option<DXVA_Qmatrix_HEVC>)> {
    let (sps, pps) = (&picture.sps, &picture.pps);
    let missing = || Fault::Gone("a reference is not on the GPU".into());
    let header = &picture.slices.first().ok_or("a picture without slices")?.header;
    let own_set = header.short_term_rps.as_ref().filter(|_| !header.short_term_ref_pic_set_sps);
    let pcm = sps.pcm.as_ref();
    let (columns, rows) = (&pps.tiles.columns, &pps.tiles.rows);
    let mut p = DXVA_PicParams_HEVC {
        PicWidthInMinCbsY: (sps.width >> sps.log2_min_cb) as u16,
        PicHeightInMinCbsY: (sps.height >> sps.log2_min_cb) as u16,
        wFormatAndSequenceInfoFlags: pack(&[
            (sps.chroma_format_idc.into(), 2),
            (sps.separate_colour_plane.into(), 1),
            (u32::from(sps.bit_depth_luma) - 8, 3),
            (u32::from(sps.bit_depth_chroma) - 8, 3),
            (u32::from(sps.log2_max_poc_lsb) - 4, 4),
        ]) as u16,
        CurrPic: entry(surface(picture.id).ok_or_else(missing)?, false),
        sps_max_dec_pic_buffering_minus1: sps.ordering.last().map_or(15, |o| o.0.saturating_sub(1)),
        log2_min_luma_coding_block_size_minus3: sps.log2_min_cb - 3,
        log2_diff_max_min_luma_coding_block_size: sps.log2_ctb - sps.log2_min_cb,
        log2_min_transform_block_size_minus2: sps.log2_min_tb - 2,
        log2_diff_max_min_transform_block_size: sps.log2_max_tb - sps.log2_min_tb,
        max_transform_hierarchy_depth_inter: sps.max_transform_hierarchy_depth_inter,
        max_transform_hierarchy_depth_intra: sps.max_transform_hierarchy_depth_intra,
        num_short_term_ref_pic_sets: sps.short_term_rps.len() as u8,
        num_long_term_ref_pics_sps: sps.long_term_sps.len() as u8,
        num_ref_idx_l0_default_active_minus1: pps.num_ref_idx_default_active[0] - 1,
        num_ref_idx_l1_default_active_minus1: pps.num_ref_idx_default_active[1] - 1,
        init_qp_minus26: pps.init_qp - 26,
        // Needed to read past the set in the slice header.
        ucNumDeltaPocsOfRefRpsIdx: own_set.map_or(0, |set| set.source_delta_pocs),
        wNumBitsForShortTermRPSInSlice: own_set.map_or(0, |_| header.short_term_ref_pic_set_bits as u16),
        dwCodingParamToolFlags: pack(&[
            (sps.scaling_list_enabled.into(), 1),
            (sps.amp_enabled.into(), 1),
            (sps.sample_adaptive_offset_enabled.into(), 1),
            (pcm.is_some().into(), 1),
            (pcm.map_or(0, |p| u32::from(p.bit_depth_luma) - 1), 4),
            (pcm.map_or(0, |p| u32::from(p.bit_depth_chroma) - 1), 4),
            (pcm.map_or(0, |p| u32::from(p.log2_min_cb) - 3), 2),
            (pcm.map_or(0, |p| u32::from(p.log2_max_cb - p.log2_min_cb)), 2),
            (pcm.is_some_and(|p| p.loop_filter_disabled).into(), 1),
            (sps.long_term_ref_pics_present.into(), 1),
            (sps.temporal_mvp_enabled.into(), 1),
            (sps.strong_intra_smoothing_enabled.into(), 1),
            (pps.dependent_slice_segments_enabled.into(), 1),
            (pps.output_flag_present.into(), 1),
            (pps.num_extra_slice_header_bits.into(), 3),
            (pps.sign_data_hiding_enabled.into(), 1),
            (pps.cabac_init_present.into(), 1),
        ]),
        dwCodingSettingPicturePropertyFlags: flags(&[
            pps.constrained_intra_pred,
            pps.transform_skip_enabled,
            pps.cu_qp_delta_enabled,
            pps.slice_chroma_qp_offsets_present,
            pps.weighted_pred,
            pps.weighted_bipred,
            pps.transquant_bypass_enabled,
            pps.tiles_enabled,
            pps.entropy_coding_sync_enabled,
            pps.tiles_enabled && pps.tiles.uniform_spacing,
            pps.tiles_enabled && pps.tiles.loop_filter_across,
            pps.loop_filter_across_slices_enabled,
            pps.deblocking_filter_override_enabled,
            pps.deblocking_filter_disabled,
            pps.lists_modification_present,
            pps.slice_segment_header_extension_present,
            picture.irap,
            picture.idr,
            // IntraPicFlag: what is sure to have only intra blocks.
            picture.irap,
        ]),
        pps_cb_qp_offset: pps.cb_qp_offset,
        pps_cr_qp_offset: pps.cr_qp_offset,
        diff_cu_qp_delta_depth: pps.diff_cu_qp_delta_depth,
        pps_beta_offset_div2: pps.beta_offset_div2,
        pps_tc_offset_div2: pps.tc_offset_div2,
        log2_parallel_merge_level_minus2: pps.log2_parallel_merge_level - 2,
        CurrPicOrderCntVal: picture.poc,
        RefPicList: [NONE; 15],
        RefPicSetStCurrBefore: [NONE; 8],
        RefPicSetStCurrAfter: [NONE; 8],
        RefPicSetLtCurr: [NONE; 8],
        StatusReportFeedbackNumber: number,
        ..Plain::zero()
    };
    if pps.tiles_enabled {
        if columns.len() > 21 || rows.len() > 23 {
            return Err("too many tiles".into());
        }
        p.num_tile_columns_minus1 = columns.len().saturating_sub(2) as u8;
        p.num_tile_rows_minus1 = rows.len().saturating_sub(2) as u8;
        // The last one is what is left over, and the GPU works out uniform tiles by itself.
        if !pps.tiles.uniform_spacing {
            let size = |bounds: &[u32], n: usize| if n + 2 < bounds.len() { (bounds[n + 1] - bounds[n] - 1) as u16 } else { 0 };
            p.column_width_minus1 = std::array::from_fn(|n| size(columns, n));
            p.row_height_minus1 = std::array::from_fn(|n| size(rows, n));
        }
    }
    let mut count = 0;
    // The place in the list for every reference that is on the GPU.
    let mut places = vec![None; picture.refs.len()];
    let mut orders = [0; 15];
    for (place, r) in places.iter_mut().zip(&picture.refs) {
        let Some(surface) = r.id.and_then(&surface) else { continue };
        if count == 15 {
            return Err("too many references".into());
        }
        p.RefPicList[count] = entry(surface, r.long_term);
        orders[count] = r.poc;
        *place = Some(count as u8);
        count += 1;
    }
    p.PicOrderCntValList = orders;
    let set = |indices: &[u8]| {
        let mut out = [NONE; 8];
        if indices.len() > out.len() {
            return Err(Fault::from("too many references"));
        }
        for (out, &index) in out.iter_mut().zip(indices) {
            *out = places[usize::from(index)].ok_or_else(missing)?;
        }
        Ok(out)
    };
    p.RefPicSetStCurrBefore = set(&picture.st_curr_before)?;
    p.RefPicSetStCurrAfter = set(&picture.st_curr_after)?;
    p.RefPicSetLtCurr = set(&picture.lt_curr)?;
    let matrix = sps.scaling_list_enabled.then(|| {
        let list = pps.scaling_list.as_deref().or(sps.scaling_list.as_deref()).cloned().unwrap_or_default();
        DXVA_Qmatrix_HEVC {
            ucScalingLists0: list.lists[0].map(|l| std::array::from_fn(|i| l[i])),
            ucScalingLists1: list.lists[1],
            ucScalingLists2: list.lists[2],
            ucScalingLists3: [list.lists[3][0], list.lists[3][3]],
            ucScalingListDCCoefSizeID2: list.dc[0],
            ucScalingListDCCoefSizeID3: [list.dc[1][0], list.dc[1][3]],
        }
    });
    Ok((p, matrix))
}

pub fn vp9(picture: &vp9::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<DXVA_PicParams_VP9> {
    let h = &picture.header;
    let (f, s) = (&h.loop_filter, &h.segmentation);
    let (width, height) = (h.format.width as u32, h.format.height as u32);
    let missing = || Fault::Gone("a reference is not on the GPU".into());
    let map = picture.held.map(|id| id.and_then(&surface).map_or(NONE, |surface| entry(surface, false)));
    let mut refs = [NONE; 3];
    if !h.intra {
        refs = h.refs.map(|slot| map[usize::from(slot)]);
        if refs.contains(&NONE) {
            return Err(missing());
        }
    }
    let sizes = |size: u32| map.map(|entry| if entry == NONE { 0 } else { size });
    Ok(DXVA_PicParams_VP9 {
        CurrPic: entry(surface(picture.id).ok_or_else(missing)?, false),
        profile: h.profile,
        wFormatAndPictureInfoFlags: pack(&[
            ((!h.key).into(), 1),
            (h.show.into(), 1),
            (h.error_resilient.into(), 1),
            (h.format.sx.into(), 1),
            (h.format.sy.into(), 1),
            (0, 1),
            (h.refresh_context.into(), 1),
            (h.parallel.into(), 1),
            ((h.intra && !h.key).into(), 1),
            (h.context.into(), 2),
            (h.reset_code.into(), 2),
            (h.high_precision.into(), 1),
        ]) as u16,
        width,
        height,
        BitDepthMinus8Luma: h.format.depth - 8,
        BitDepthMinus8Chroma: h.format.depth - 8,
        interp_filter: h.filter,
        ref_frame_map: map,
        // Pictures of another size than this one are never on the GPU.
        ref_frame_coded_width: sizes(width),
        ref_frame_coded_height: sizes(height),
        frame_refs: refs,
        ref_frame_sign_bias: h.sign_bias.map(i8::from),
        filter_level: f.level as i8,
        sharpness_level: f.sharpness as i8,
        wControlInfoFlags: flags(&[f.deltas, f.changed.is_some(), picture.use_motion]) as u8,
        ref_deltas: f.reference,
        mode_deltas: f.mode,
        base_qindex: h.base_quant.into(),
        y_dc_delta_q: h.y_dc,
        uv_dc_delta_q: h.uv_dc,
        uv_ac_delta_q: h.uv_ac,
        stVP9Segments: DXVA_segmentation_VP9 {
            wSegmentInfoFlags: flags(&[s.enabled, s.update_map, s.temporal, s.absolute]) as u8,
            tree_probs: if s.enabled { s.tree } else { [255; 7] },
            pred_probs: if s.enabled { s.predicted } else { [255; 3] },
            feature_data: s.segments.map(|s| [s.quant.unwrap_or(0), s.filter.unwrap_or(0), s.reference.unwrap_or(0).into(), 0]),
            feature_mask: s.segments.map(|s| flags(&[s.quant.is_some(), s.filter.is_some(), s.reference.is_some(), s.skip]) as u8),
        },
        log2_tile_cols: h.tiles.0,
        log2_tile_rows: h.tiles.1,
        uncompressed_header_size_byte_aligned: h.compressed as u16,
        first_partition_size: (h.payload - h.compressed) as u16,
        StatusReportFeedbackNumber: number,
        ..Plain::zero()
    })
}

pub fn av1(picture: &av1::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<DXVA_PicParams_AV1> {
    let (h, seq) = (&picture.header, &picture.header.seq);
    if h.film_grain_params.apply_grain {
        // The GPU puts the grain in a picture of its own next to the one that others build on.
        return Err("AV1 with film grain".into());
    }
    if h.use_superres {
        return Err("AV1 with changed width (superres)".into());
    }
    let missing = || Fault::Gone("a reference is not on the GPU".into());
    let (width, height) = (h.upscaled_width as u32, h.frame_height as u32);
    let map: [u8; 8] = std::array::from_fn(|n| picture.held[n].as_ref().and_then(|held| surface(held.id)).map_or(NONE, |surface| surface as u8));
    let mut refs = [DXVA_PicEntry_AV1 { Index: NONE, ..Plain::zero() }; 7];
    if !h.frame_is_intra {
        for (n, out) in refs.iter_mut().enumerate() {
            let slot = h.ref_frame_idx[n];
            let held = picture.held[slot].as_ref().filter(|_| map[slot] != NONE).ok_or_else(missing)?;
            *out = DXVA_PicEntry_AV1 {
                width: held.header.upscaled_width as u32,
                height: held.header.frame_height as u32,
                wmmat: h.gm_params[n + 1],
                GlobalMotionFlags: pack(&[((!h.warp_valid(n + 1)).into(), 1), (h.gm_type[n + 1].into(), 2)]) as u8,
                // The place among the stream's eight, not the surface.
                Index: slot as u8,
                Reserved16Bits: 0,
            };
        }
    }
    let block = if seq.use_128x128_superblock { 32 } else { 16 };
    let sizes = |starts: &[usize]| {
        let mut out = [0; 64];
        out.iter_mut().zip(starts.windows(2)).for_each(|(out, w)| *out = (w[1] - w[0]).div_ceil(block) as u16);
        out
    };
    let level = |n: usize| h.loop_filter_level[n] as u8;
    // Strength 4 is written as 3 in the stream, and that is how it must be here.
    let strengths = |first: [i32; 8], second: [i32; 8]| std::array::from_fn(|n| pack(&[(first[n] as u32, 6), (second[n].min(3) as u32, 2)]) as u8);
    Ok(DXVA_PicParams_AV1 {
        width,
        height,
        max_width: seq.max_frame_width_minus_1 + 1,
        max_height: seq.max_frame_height_minus_1 + 1,
        CurrPicTextureIndex: surface(picture.id).ok_or_else(missing)? as u8,
        superres_denom: h.superres_denom as u8,
        bitdepth: seq.bit_depth,
        seq_profile: seq.seq_profile,
        tiles: AV1_tiles {
            cols: h.tile_cols as u8,
            rows: h.tile_rows as u8,
            context_update_id: h.context_update_tile_id as u16,
            widths: sizes(&h.mi_col_starts[..=h.tile_cols]),
            heights: sizes(&h.mi_row_starts[..=h.tile_rows]),
        },
        CodingParamToolFlags: pack(&[
            (seq.use_128x128_superblock.into(), 1),
            (seq.enable_intra_edge_filter.into(), 1),
            (seq.enable_interintra_compound.into(), 1),
            (seq.enable_masked_compound.into(), 1),
            (h.allow_warped_motion.into(), 1),
            (seq.enable_dual_filter.into(), 1),
            (seq.enable_jnt_comp.into(), 1),
            (h.allow_screen_content_tools.into(), 1),
            (h.force_integer_mv.into(), 1),
            (seq.enable_cdef.into(), 1),
            (seq.enable_restoration.into(), 1),
            (seq.film_grain_params_present.into(), 1),
            (h.allow_intrabc.into(), 1),
            (h.allow_high_precision_mv.into(), 1),
            (h.is_motion_mode_switchable.into(), 1),
            (seq.enable_filter_intra.into(), 1),
            (h.disable_frame_end_update_cdf.into(), 1),
            (h.disable_cdf_update.into(), 1),
            (h.reference_select.into(), 1),
            (h.skip_mode_present.into(), 1),
            (h.reduced_tx_set.into(), 1),
            (h.use_superres.into(), 1),
            (h.tx_mode.into(), 2),
            (h.use_ref_frame_mvs.into(), 1),
            (seq.enable_ref_frame_mvs.into(), 1),
            // Zero only for a picture that is shown again, and such a picture is never decoded.
            (1, 1),
        ]),
        FormatAndPictureInfoFlags: pack(&[
            (h.frame_type.into(), 2),
            (h.show_frame.into(), 1),
            (h.showable_frame.into(), 1),
            (seq.subsampling_x.into(), 1),
            (seq.subsampling_y.into(), 1),
            (seq.mono_chrome.into(), 1),
        ]) as u8,
        primary_ref_frame: h.primary_ref_frame as u8,
        order_hint: h.order_hint as u8,
        order_hint_bits: if seq.enable_order_hint { seq.order_hint_bits_minus_1 + 1 } else { 0 },
        frame_refs: refs,
        RefFrameMapTextureIndex: map,
        loop_filter: AV1_loop_filter {
            filter_level: [level(0), level(1)],
            filter_level_u: level(2),
            filter_level_v: level(3),
            sharpness_level: h.loop_filter_sharpness as u8,
            ControlFlags: flags(&[h.loop_filter_delta_enabled, h.loop_filter_delta_update, h.delta_lf_multi, h.delta_lf_present]) as u8,
            ref_deltas: h.loop_filter_ref_deltas.map(|v| v as i8),
            mode_deltas: h.loop_filter_mode_deltas.map(|v| v as i8),
            delta_lf_res: h.delta_lf_res,
            frame_restoration_type: h.frame_restoration_type,
            // 256 when no restoration is done.
            log2_restoration_unit_size: h.loop_restoration_size.map(|size| size.max(1).ilog2() as u16),
            Reserved16Bits: 0,
        },
        quantization: AV1_quantization {
            ControlFlags: pack(&[(h.delta_q_present.into(), 1), (h.delta_q_res.into(), 2)]) as u8,
            base_qindex: h.base_q_idx as u8,
            y_dc_delta_q: h.delta_q_y_dc as i8,
            u_dc_delta_q: h.delta_q_u_dc as i8,
            v_dc_delta_q: h.delta_q_v_dc as i8,
            u_ac_delta_q: h.delta_q_u_ac as i8,
            v_ac_delta_q: h.delta_q_v_ac as i8,
            qm_y: if h.using_qmatrix { h.qm_y } else { NONE },
            qm_u: if h.using_qmatrix { h.qm_u } else { NONE },
            qm_v: if h.using_qmatrix { h.qm_v } else { NONE },
            Reserved16Bits: 0,
        },
        cdef: AV1_cdef {
            ControlFlags: pack(&[(h.cdef_damping_minus_3.into(), 2), (h.cdef_bits.into(), 2)]) as u8,
            y_strengths: strengths(h.cdef_y_pri_strength, h.cdef_y_sec_strength),
            uv_strengths: strengths(h.cdef_uv_pri_strength, h.cdef_uv_sec_strength),
        },
        interp_filter: h.interpolation_filter,
        segmentation: AV1_segmentation {
            ControlFlags: flags(&[h.segmentation_enabled, h.segmentation_update_map, h.segmentation_update_data, h.segmentation_temporal_update]) as u8,
            Reserved24Bits: [0; 3],
            feature_mask: h.feature_enabled.map(|s| flags(&s) as u8),
            feature_data: h.feature_data.map(|s| s.map(|v| v as i16)),
        },
        StatusReportFeedbackNumber: number,
        ..Plain::zero()
    })
}

/// DXVA, the way `card/surfaces.rs` fills it in.
pub struct Dxva;

fn buffers(picture: &impl Plain, matrix: Option<&[u8]>, stream: Stream) -> Buffers {
    Buffers { picture: picture.bytes().to_vec(), matrix: matrix.map(<[u8]>::to_vec), control: stream.control, data: stream.data }
}

impl Words for Dxva {
    const NAME: &str = "D3D11VA";
    const SPARE: u32 = 4;
    const HOLDS: bool = false;

    fn h264(picture: &h264::Picture, refs: &[h264::RefFrame], number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        let (info, matrix) = h264(picture, refs, number, surface)?;
        Ok(buffers(&info, Some(matrix.bytes()), slices(picture.slices.iter().map(|s| &picture.data[s.nal.clone()]))))
    }

    fn hevc(picture: &hevc::Picture, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        let (info, matrix) = hevc(picture, number, surface)?;
        Ok(buffers(&info, matrix.as_ref().map(Plain::bytes), slices(picture.slices.iter().map(|s| &picture.data[s.nal.clone()]))))
    }

    fn vp9(picture: &vp9::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        Ok(buffers(&vp9(picture, number, surface)?, None, whole(&picture.data)))
    }

    fn av1(picture: &av1::Coded, number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        Ok(buffers(&av1(picture, number, surface)?, None, tiles(picture)?))
    }
}

/// The slices or tiles, and the bits of the stream that they point into.
pub struct Stream {
    pub control: Vec<u8>,
    pub data: Vec<u8>,
}

/// The driver wants the stream in whole blocks.
const BLOCK: usize = 128;

/// The NAL units, with a start code before each one.
pub fn slices<'a>(nals: impl Iterator<Item = &'a [u8]>) -> Stream {
    let mut data = Vec::new();
    let mut list = Vec::new();
    for nal in nals {
        let start = data.len();
        data.extend([0, 0, 1]);
        data.extend(nal);
        list.push([start, data.len() - start]);
    }
    let length = data.len().next_multiple_of(BLOCK);
    // The last slice includes the zeros after it.
    if let Some(last) = list.last_mut() {
        last[1] = length - last[0];
    }
    data.resize(length, 0);
    let slice = |&[start, size]: &[usize; 2]| DXVA_Slice_Short { BSNALunitDataLocation: start as u32, SliceBytesInBuffer: size as u32, wBadSliceChopping: 0 };
    Stream { control: list.iter().flat_map(|s| slice(s).bytes().to_vec()).collect(), data }
}

/// A whole picture in VP9.
pub fn whole(picture: &[u8]) -> Stream {
    let mut data = picture.to_vec();
    data.resize(data.len().next_multiple_of(BLOCK), 0);
    Stream { control: DXVA_Slice_Short { BSNALunitDataLocation: 0, SliceBytesInBuffer: picture.len() as u32, wBadSliceChopping: 0 }.bytes().to_vec(), data }
}

/// The tiles in AV1, packed one after the other.
pub fn tiles(picture: &av1::Coded) -> Res<Stream> {
    let (mut data, mut control) = (Vec::new(), Vec::new());
    for (n, &(start, size)) in picture.tiles.iter().enumerate() {
        let tile = picture.data.get(start as usize..).and_then(|d| d.get(..size as usize)).ok_or("a tile outside the picture")?;
        let columns = picture.header.tile_cols;
        let tile_info = DXVA_Tile_AV1 {
            DataOffset: data.len() as u32,
            DataSize: size,
            row: (n / columns) as u16,
            column: (n % columns) as u16,
            anchor_frame: NONE,
            ..Plain::zero()
        };
        control.extend(tile_info.bytes());
        data.extend(tile);
    }
    data.resize(data.len().next_multiple_of(BLOCK), 0);
    Ok(Stream { control, data })
}
