//! What a VA-API driver is given about a picture, and how it is filled in from our headers.
//! The names are those of libvas (MIT). The sizes are checked against its header files with a C compiler.
#![allow(non_snake_case)]
use crate::video::card::Fault;
use crate::video::card::numbers::{Plain, flags, pack};
use crate::video::card::surfaces::{Buffers, Res, STAGES, Words};
use crate::video::vp9::Derived;
use crate::video::{av1, h264, hevc, vp9};

macro_rules! plain {
    ($($(#[$doc:meta])* $name:ident: $size:literal { $($field:ident: $type:ty,)* })*) => {$(
        $(#[$doc])*
        #[repr(C)]
        #[derive(Clone, Copy)]
        pub struct $name { $(pub $field: $type,)* }
        // The fields fill the whole struct: all padding is written out as `pad`.
        const _: () = assert!(size_of::<$name>() == $size && 0 $(+ size_of::<$type>())* == $size);
        // SAFETY: no padding, and only numbers or other structs of this kind.
        unsafe impl Plain for $name {}
    )*};
}

/// No surface.
pub const NONE: u32 = u32::MAX;

/// Flags in `VAPictureH264`.
pub mod h264_flags {
    pub const INVALID: u32 = 1;
    pub const TOP_FIELD: u32 = 2;
    pub const BOTTOM_FIELD: u32 = 4;
    pub const SHORT_TERM: u32 = 8;
    pub const LONG_TERM: u32 = 16;
}

/// Flags in `VAPictureHEVC`.
pub mod hevc_flags {
    pub const INVALID: u32 = 1;
    pub const LONG_TERM: u32 = 8;
    pub const CURR_BEFORE: u32 = 16;
    pub const CURR_AFTER: u32 = 32;
    pub const LT_CURR: u32 = 64;
}

plain! {
    VAPictureH264: 36 {
        picture_id: u32,
        frame_idx: u32,
        flags: u32,
        TopFieldOrderCnt: i32,
        BottomFieldOrderCnt: i32,
        va_reserved: [u32; 4],
    }
    VAPictureParameterBufferH264: 672 {
        CurrPic: VAPictureH264,
        ReferenceFrames: [VAPictureH264; 16],
        picture_width_in_mbs_minus1: u16,
        picture_height_in_mbs_minus1: u16,
        bit_depth_luma_minus8: u8,
        bit_depth_chroma_minus8: u8,
        num_ref_frames: u8,
        pad0: u8,
        seq_fields: u32,
        num_slice_groups_minus1: u8,
        slice_group_map_type: u8,
        slice_group_change_rate_minus1: u16,
        pic_init_qp_minus26: i8,
        pic_init_qs_minus26: i8,
        chroma_qp_index_offset: i8,
        second_chroma_qp_index_offset: i8,
        pic_fields: u32,
        frame_num: u16,
        pad1: u16,
        va_reserved: [u32; 8],
    }
    /// The rows in order, not in zigzag.
    VAIQMatrixBufferH264: 240 {
        ScalingList4x4: [[u8; 16]; 6],
        ScalingList8x8: [[u8; 64]; 2],
        va_reserved: [u32; 4],
    }
    VASliceParameterBufferH264: 3128 {
        slice_data_size: u32,
        slice_data_offset: u32,
        slice_data_flag: u32,
        slice_data_bit_offset: u16,
        first_mb_in_slice: u16,
        slice_type: u8,
        direct_spatial_mv_pred_flag: u8,
        num_ref_idx_active_minus1: [u8; 2],
        cabac_init_idc: u8,
        slice_qp_delta: i8,
        disable_deblocking_filter_idc: u8,
        slice_alpha_c0_offset_div2: i8,
        slice_beta_offset_div2: i8,
        pad0: [u8; 3],
        RefPicList: [[VAPictureH264; 32]; 2],
        luma_log2_weight_denom: u8,
        chroma_log2_weight_denom: u8,
        weights: [Weights; 2],
        pad1: u16,
        va_reserved: [u32; 4],
    }
    /// The weights for one of the lists.
    Weights: 388 {
        luma_weight_flag: u8,
        pad0: u8,
        luma_weight: [i16; 32],
        luma_offset: [i16; 32],
        chroma_weight_flag: u8,
        pad1: u8,
        chroma_weight: [[i16; 2]; 32],
        chroma_offset: [[i16; 2]; 32],
    }
    VAPictureHEVC: 28 {
        picture_id: u32,
        pic_order_cnt: i32,
        flags: u32,
        va_reserved: [u32; 4],
    }
    VAPictureParameterBufferHEVC: 604 {
        CurrPic: VAPictureHEVC,
        ReferenceFrames: [VAPictureHEVC; 15],
        pic_width_in_luma_samples: u16,
        pic_height_in_luma_samples: u16,
        pic_fields: u32,
        sps_max_dec_pic_buffering_minus1: u8,
        bit_depth_luma_minus8: u8,
        bit_depth_chroma_minus8: u8,
        pcm_sample_bit_depth_luma_minus1: u8,
        pcm_sample_bit_depth_chroma_minus1: u8,
        log2_min_luma_coding_block_size_minus3: u8,
        log2_diff_max_min_luma_coding_block_size: u8,
        log2_min_transform_block_size_minus2: u8,
        log2_diff_max_min_transform_block_size: u8,
        log2_min_pcm_luma_coding_block_size_minus3: u8,
        log2_diff_max_min_pcm_luma_coding_block_size: u8,
        max_transform_hierarchy_depth_intra: u8,
        max_transform_hierarchy_depth_inter: u8,
        init_qp_minus26: i8,
        diff_cu_qp_delta_depth: u8,
        pps_cb_qp_offset: i8,
        pps_cr_qp_offset: i8,
        log2_parallel_merge_level_minus2: u8,
        num_tile_columns_minus1: u8,
        num_tile_rows_minus1: u8,
        column_width_minus1: [u16; 19],
        row_height_minus1: [u16; 21],
        slice_parsing_fields: u32,
        log2_max_pic_order_cnt_lsb_minus4: u8,
        num_short_term_ref_pic_sets: u8,
        num_long_term_ref_pic_sps: u8,
        num_ref_idx_l0_default_active_minus1: u8,
        num_ref_idx_l1_default_active_minus1: u8,
        pps_beta_offset_div2: i8,
        pps_tc_offset_div2: i8,
        num_extra_slice_header_bits: u8,
        st_rps_bits: u32,
        va_reserved: [u32; 8],
    }
    VASliceParameterBufferHEVC: 264 {
        slice_data_size: u32,
        slice_data_offset: u32,
        slice_data_flag: u32,
        slice_data_byte_offset: u32,
        slice_segment_address: u32,
        RefPicList: [[u8; 15]; 2],
        pad0: u16,
        LongSliceFlags: u32,
        collocated_ref_idx: u8,
        num_ref_idx_active_minus1: [u8; 2],
        slice_qp_delta: i8,
        slice_cb_qp_offset: i8,
        slice_cr_qp_offset: i8,
        slice_beta_offset_div2: i8,
        slice_tc_offset_div2: i8,
        luma_log2_weight_denom: u8,
        delta_chroma_log2_weight_denom: i8,
        weights: [Deltas; 2],
        five_minus_max_num_merge_cand: u8,
        pad1: u8,
        num_entry_point_offsets: u16,
        entry_offset_to_subset_array: u16,
        slice_data_num_emu_prevn_bytes: u16,
        pad2: u16,
        va_reserved: [u32; 2],
    }
    /// The weights for one of the lists, as they are written in the stream.
    Deltas: 90 {
        delta_luma_weight: [i8; 15],
        luma_offset: [i8; 15],
        delta_chroma_weight: [[i8; 2]; 15],
        ChromaOffset: [[i8; 2]; 15],
    }
    VAIQMatrixBufferHEVC: 1016 {
        ScalingList4x4: [[u8; 16]; 6],
        ScalingList8x8: [[u8; 64]; 6],
        ScalingList16x16: [[u8; 64]; 6],
        ScalingList32x32: [[u8; 64]; 2],
        ScalingListDC16x16: [u8; 6],
        ScalingListDC32x32: [u8; 2],
        va_reserved: [u32; 4],
    }
    VADecPictureParameterBufferVP9: 92 {
        frame_width: u16,
        frame_height: u16,
        reference_frames: [u32; 8],
        pic_fields: u32,
        filter_level: u8,
        sharpness_level: u8,
        log2_tile_rows: u8,
        log2_tile_columns: u8,
        frame_header_length_in_bytes: u8,
        pad0: u8,
        first_partition_size: u16,
        mb_segment_tree_probs: [u8; 7],
        segment_pred_probs: [u8; 3],
        profile: u8,
        bit_depth: u8,
        va_reserved: [u32; 8],
    }
    VASegmentParameterVP9: 36 {
        segment_flags: u16,
        filter_level: [[u8; 2]; 4],
        luma_ac_quant_scale: i16,
        luma_dc_quant_scale: i16,
        chroma_ac_quant_scale: i16,
        chroma_dc_quant_scale: i16,
        pad0: u16,
        va_reserved: [u32; 4],
    }
    VASliceParameterBufferVP9: 316 {
        slice_data_size: u32,
        slice_data_offset: u32,
        slice_data_flag: u32,
        seg_param: [VASegmentParameterVP9; 8],
        va_reserved: [u32; 4],
    }
    VASegmentationStructAV1: 156 {
        segment_info_fields: u32,
        feature_data: [[i16; 8]; 8],
        feature_mask: [u8; 8],
        va_reserved: [u32; 4],
    }
    VAWarpedMotionParamsAV1: 56 {
        wmtype: u32,
        wmmat: [i32; 8],
        invalid: u8,
        pad0: [u8; 3],
        va_reserved: [u32; 4],
    }
    VADecPictureParameterBufferAV1: 1160 {
        profile: u8,
        order_hint_bits_minus_1: u8,
        bit_depth_idx: u8,
        matrix_coefficients: u8,
        seq_info_fields: u32,
        current_frame: u32,
        current_display_picture: u32,
        anchor_frames_num: u8,
        pad0: [u8; 7],
        // A pointer, used only for pictures in very many tiles.
        anchor_frames_list: u64,
        frame_width_minus1: u16,
        frame_height_minus1: u16,
        output_frame_width_in_tiles_minus_1: u16,
        output_frame_height_in_tiles_minus_1: u16,
        ref_frame_map: [u32; 8],
        ref_frame_idx: [u8; 7],
        primary_ref_frame: u8,
        order_hint: u8,
        pad1: [u8; 3],
        seg_info: VASegmentationStructAV1,
        // Only zeros: pictures with film grain are decoded in software.
        film_grain_info: [u32; 44],
        tile_cols: u8,
        tile_rows: u8,
        width_in_sbs_minus_1: [u16; 63],
        height_in_sbs_minus_1: [u16; 63],
        tile_count_minus_1: u16,
        context_update_tile_id: u16,
        pad2: u16,
        pic_info_fields: u32,
        superres_scale_denominator: u8,
        interp_filter: u8,
        filter_level: [u8; 2],
        filter_level_u: u8,
        filter_level_v: u8,
        loop_filter_info_fields: u8,
        ref_deltas: [i8; 8],
        mode_deltas: [i8; 2],
        base_qindex: u8,
        y_dc_delta_q: i8,
        u_dc_delta_q: i8,
        u_ac_delta_q: i8,
        v_dc_delta_q: i8,
        v_ac_delta_q: i8,
        pad3: u8,
        qmatrix_fields: u16,
        pad4: u16,
        mode_control_fields: u32,
        cdef_damping_minus_3: u8,
        cdef_bits: u8,
        cdef_y_strengths: [u8; 8],
        cdef_uv_strengths: [u8; 8],
        loop_restoration_fields: u16,
        wm: [VAWarpedMotionParamsAV1; 7],
        va_reserved: [u32; 8],
        pad5: u32,
    }
    /// A tile.
    VASliceParameterBufferAV1: 40 {
        slice_data_size: u32,
        slice_data_offset: u32,
        slice_data_flag: u32,
        tile_row: u16,
        tile_column: u16,
        tg_start: u16,
        tg_end: u16,
        anchor_frame_idx: u8,
        pad0: u8,
        tile_idx_in_tile_list: u16,
        va_reserved: [u32; 4],
    }
}

const _: () = {
    use std::mem::offset_of;
    assert!(offset_of!(VAPictureParameterBufferH264, seq_fields) == 620 && offset_of!(VAPictureParameterBufferH264, pic_fields) == 632);
    assert!(offset_of!(VAPictureParameterBufferH264, pic_init_qp_minus26) == 628 && offset_of!(VAPictureParameterBufferH264, va_reserved) == 640);
    assert!(offset_of!(VASliceParameterBufferH264, slice_beta_offset_div2) == 24 && offset_of!(VASliceParameterBufferH264, RefPicList) == 28);
    assert!(offset_of!(VASliceParameterBufferH264, luma_log2_weight_denom) == 2332 && offset_of!(VASliceParameterBufferH264, va_reserved) == 3112);
    assert!(offset_of!(Weights, luma_weight) == 2 && offset_of!(Weights, chroma_weight) == 132 && offset_of!(VASliceParameterBufferH264, weights) == 2334);
    assert!(offset_of!(VAPictureParameterBufferHEVC, pic_fields) == 452 && offset_of!(VAPictureParameterBufferHEVC, column_width_minus1) == 476);
    assert!(offset_of!(VAPictureParameterBufferHEVC, slice_parsing_fields) == 556 && offset_of!(VAPictureParameterBufferHEVC, st_rps_bits) == 568);
    assert!(offset_of!(VASliceParameterBufferHEVC, LongSliceFlags) == 52 && offset_of!(VASliceParameterBufferHEVC, five_minus_max_num_merge_cand) == 246);
    assert!(offset_of!(VASliceParameterBufferHEVC, slice_data_num_emu_prevn_bytes) == 252 && offset_of!(VAIQMatrixBufferHEVC, ScalingListDC16x16) == 992);
    assert!(offset_of!(VADecPictureParameterBufferVP9, frame_header_length_in_bytes) == 44 && offset_of!(VADecPictureParameterBufferVP9, bit_depth) == 59);
    assert!(offset_of!(VASegmentParameterVP9, luma_ac_quant_scale) == 10 && offset_of!(VASegmentParameterVP9, va_reserved) == 20);
    assert!(offset_of!(VADecPictureParameterBufferAV1, anchor_frames_list) == 24 && offset_of!(VADecPictureParameterBufferAV1, ref_frame_map) == 40);
    assert!(offset_of!(VADecPictureParameterBufferAV1, seg_info) == 84 && offset_of!(VADecPictureParameterBufferAV1, film_grain_info) == 240);
    assert!(offset_of!(VADecPictureParameterBufferAV1, tile_cols) == 416 && offset_of!(VADecPictureParameterBufferAV1, context_update_tile_id) == 672);
    assert!(offset_of!(VADecPictureParameterBufferAV1, pic_info_fields) == 676 && offset_of!(VADecPictureParameterBufferAV1, ref_deltas) == 687);
    assert!(offset_of!(VADecPictureParameterBufferAV1, base_qindex) == 697 && offset_of!(VADecPictureParameterBufferAV1, qmatrix_fields) == 704);
    assert!(offset_of!(VADecPictureParameterBufferAV1, mode_control_fields) == 708 && offset_of!(VADecPictureParameterBufferAV1, loop_restoration_fields) == 730);
    assert!(offset_of!(VADecPictureParameterBufferAV1, wm) == 732 && offset_of!(VADecPictureParameterBufferAV1, va_reserved) == 1124);
    assert!(offset_of!(VAWarpedMotionParamsAV1, invalid) == 36 && offset_of!(VASliceParameterBufferAV1, anchor_frame_idx) == 20);
};

fn missing() -> Fault {
    Fault::Gone("a reference is not on the GPU".into())
}

/// The slices or tiles packed one after another, without start codes.
#[derive(Default)]
struct Stream {
    control: Vec<u8>,
    data: Vec<u8>,
}

impl Stream {
    /// `make` is given where the data begins and how long it is.
    fn add<T: Plain>(&mut self, data: &[u8], make: impl FnOnce(u32, u32) -> Res<T>) -> Res<()> {
        self.control.extend(make(self.data.len() as u32, data.len() as u32)?.bytes());
        self.data.extend(data);
        Ok(())
    }

    fn with(self, picture: &impl Plain, matrix: Option<&[u8]>) -> Buffers {
        Buffers { picture: picture.bytes().to_vec(), matrix: matrix.map(<[u8]>::to_vec), control: self.control, data: self.data }
    }
}

/// VA-API, the way `card/surfaces.rs` fills it in.
pub struct Va;

impl Words for Va {
    const NAME: &str = "VA-API";
    /// The pictures are fetched from the surfaces, so each one on its way holds one.
    const SPARE: u32 = STAGES as u32;
    const HOLDS: bool = true;

    fn h264(picture: &h264::Picture, refs: &[h264::RefFrame], _number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        use h264::{Kind, Mark, Structure};
        const EMPTY: VAPictureH264 = VAPictureH264 { picture_id: NONE, frame_idx: 0, flags: h264_flags::INVALID, TopFieldOrderCnt: 0, BottomFieldOrderCnt: 0, va_reserved: [0; 4] };
        let (sps, pps) = (&picture.sps, &picture.pps);
        let part = |structure| match structure {
            Structure::Frame => 0,
            Structure::Top => h264_flags::TOP_FIELD,
            Structure::Bottom => h264_flags::BOTTOM_FIELD,
        };
        let field = picture.structure != Structure::Frame;
        if refs.len() > 16 {
            return Err("too many references".into());
        }
        let mut frames = [EMPTY; 16];
        for (out, r) in frames.iter_mut().zip(refs) {
            let used = r.fields.map(|f| f.mark != Mark::Unused);
            let long = r.fields.iter().any(|f| f.mark == Mark::Long);
            let order = |n: usize| if used[n] { r.fields[n].poc } else { 0 };
            *out = VAPictureH264 {
                picture_id: surface(r.id).ok_or_else(missing)?,
                frame_idx: if long { r.long_term_frame_idx } else { r.frame_num },
                flags: if long { h264_flags::LONG_TERM } else { h264_flags::SHORT_TERM }
                    | match used {
                        [true, false] => h264_flags::TOP_FIELD,
                        [false, true] => h264_flags::BOTTOM_FIELD,
                        _ => 0,
                    },
                TopFieldOrderCnt: order(0),
                BottomFieldOrderCnt: order(1),
                va_reserved: [0; 4],
            };
        }
        let info = VAPictureParameterBufferH264 {
            CurrPic: VAPictureH264 {
                picture_id: surface(picture.id).ok_or_else(missing)?,
                frame_idx: picture.frame_num,
                flags: part(picture.structure),
                TopFieldOrderCnt: if picture.structure == Structure::Bottom { 0 } else { picture.poc[0] },
                BottomFieldOrderCnt: if picture.structure == Structure::Top { 0 } else { picture.poc[1] },
                va_reserved: [0; 4],
            },
            ReferenceFrames: frames,
            picture_width_in_mbs_minus1: (sps.mb_width() - 1) as u16,
            picture_height_in_mbs_minus1: (sps.mb_height() - 1) as u16,
            num_ref_frames: sps.max_num_ref_frames,
            seq_fields: pack(&[
                (sps.chroma_format_idc.into(), 2),
                (0, 1),
                (sps.gaps_in_frame_num_value_allowed.into(), 1),
                (sps.frame_mbs_only.into(), 1),
                (sps.mb_adaptive_frame_field.into(), 1),
                (sps.direct_8x8_inference.into(), 1),
                // MinLumaBiPredSize8x8, which follows from the level (A.3.3.2).
                ((sps.level_idc >= 31).into(), 1),
                (u32::from(sps.log2_max_frame_num.saturating_sub(4)), 4),
                (sps.pic_order_cnt_type.into(), 2),
                (u32::from(sps.log2_max_pic_order_cnt_lsb.saturating_sub(4)), 4),
                (sps.delta_pic_order_always_zero.into(), 1),
            ]),
            pic_init_qp_minus26: pps.pic_init_qp_minus26,
            pic_init_qs_minus26: pps.pic_init_qs_minus26,
            chroma_qp_index_offset: pps.chroma_qp_index_offset,
            second_chroma_qp_index_offset: pps.second_chroma_qp_index_offset,
            pic_fields: pack(&[
                (pps.entropy_coding_mode.into(), 1),
                (pps.weighted_pred.into(), 1),
                (pps.weighted_bipred_idc.into(), 2),
                (pps.transform_8x8_mode.into(), 1),
                (field.into(), 1),
                (pps.constrained_intra_pred.into(), 1),
                (pps.bottom_field_pic_order_in_frame_present.into(), 1),
                (pps.deblocking_filter_control_present.into(), 1),
                (pps.redundant_pic_cnt_present.into(), 1),
                ((picture.nal_ref_idc != 0).into(), 1),
            ]),
            frame_num: picture.frame_num as u16,
            ..Plain::zero()
        };
        debug_assert!(picture.kind != Kind::I || picture.slices.iter().all(|s| s.header.slice_type.intra()));
        let mut matrix = VAIQMatrixBufferH264::zero();
        for (out, list) in matrix.ScalingList4x4.iter_mut().zip(&pps.scaling.l4x4) {
            h264::SCAN_4X4[0].iter().zip(list).for_each(|(&at, &value)| out[usize::from(at)] = value);
        }
        for (out, list) in matrix.ScalingList8x8.iter_mut().zip(&pps.scaling.l8x8) {
            h264::SCAN_8X8[0].iter().zip(list).for_each(|(&at, &value)| out[usize::from(at)] = value);
        }
        let mut stream = Stream::default();
        for slice in &picture.slices {
            let h = &slice.header;
            let mut lists = [[EMPTY; 32]; 2];
            for (out, list) in lists.iter_mut().zip(&slice.ref_lists) {
                for (out, entry) in out.iter_mut().zip(list) {
                    let Some(entry) = entry else { continue };
                    let id = picture.refs[usize::from(entry.index)].id;
                    let at = refs.iter().position(|r| r.id == id).ok_or_else(missing)?;
                    let kind = if entry.long_term { h264_flags::LONG_TERM } else { h264_flags::SHORT_TERM };
                    *out = VAPictureH264 { flags: kind | part(entry.part), ..frames[at] };
                }
            }
            let weights = h.weights.as_ref();
            let of = |table: Option<&Vec<h264::slice::Weight>>| {
                let mut out = Weights::zero();
                let (Some(table), Some(all)) = (table.filter(|t| !t.is_empty()), weights) else { return out };
                out.luma_weight_flag = table.iter().any(|w| w.luma.is_some()).into();
                out.chroma_weight_flag = table.iter().any(|w| w.chroma.is_some()).into();
                for (n, w) in table.iter().take(32).enumerate() {
                    // Without its own weights, one applies, in the stream's scale. 128 does not fit in
                    // eight bits.
                    let (weight, offset) = w.luma.map_or((1 << all.luma_log2_weight_denom, 0), |(w, o)| (w.into(), o.into()));
                    (out.luma_weight[n], out.luma_offset[n]) = (weight, offset);
                    let chroma = w.chroma.map_or([(1 << all.chroma_log2_weight_denom, 0); 2], |c| c.map(|(w, o)| (w.into(), o.into())));
                    (out.chroma_weight[n], out.chroma_offset[n]) = (chroma.map(|c| c.0), chroma.map(|c| c.1));
                }
                out
            };
            let place = |value: u32| u16::try_from(value).map_err(|_| Fault::from("the slice's header is too long"));
            stream.add(&picture.data[slice.nal.clone()], |start, size| {
                Ok(VASliceParameterBufferH264 {
                    slice_data_size: size,
                    slice_data_offset: start,
                    slice_data_bit_offset: place(h.header_bits)?,
                    first_mb_in_slice: place(h.first_mb_in_slice)?,
                    slice_type: h.slice_type_raw % 5,
                    direct_spatial_mv_pred_flag: h.direct_spatial_mv_pred.into(),
                    num_ref_idx_active_minus1: h.num_ref_idx_active.map(|n| n.saturating_sub(1)),
                    cabac_init_idc: h.cabac_init_idc,
                    slice_qp_delta: h.slice_qp_delta,
                    disable_deblocking_filter_idc: h.disable_deblocking_filter_idc,
                    slice_alpha_c0_offset_div2: h.slice_alpha_c0_offset_div2,
                    slice_beta_offset_div2: h.slice_beta_offset_div2,
                    RefPicList: lists,
                    luma_log2_weight_denom: weights.map_or(0, |w| w.luma_log2_weight_denom),
                    chroma_log2_weight_denom: weights.map_or(0, |w| w.chroma_log2_weight_denom),
                    weights: [of(weights.map(|w| &w.l0)), of(weights.map(|w| &w.l1))],
                    ..Plain::zero()
                })
            })?;
        }
        Ok(stream.with(&info, Some(matrix.bytes())))
    }

    fn hevc(picture: &hevc::Picture, _number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        const EMPTY: VAPictureHEVC = VAPictureHEVC { picture_id: NONE, pic_order_cnt: 0, flags: hevc_flags::INVALID, va_reserved: [0; 4] };
        let (sps, pps) = (&picture.sps, &picture.pps);
        let first = &picture.slices.first().ok_or("a picture without slices")?.header;
        let pcm = sps.pcm.as_ref();
        let (columns, rows) = (&pps.tiles.columns, &pps.tiles.rows);
        // The place in the list for each reference that is on the GPU.
        let mut places = vec![None; picture.refs.len()];
        let mut frames = [EMPTY; 15];
        let mut count = 0;
        for (n, r) in picture.refs.iter().enumerate() {
            let Some(id) = r.id.and_then(&surface) else { continue };
            let within = |set: &[u8], flag: u32| if set.iter().any(|&at| usize::from(at) == n) { flag } else { 0 };
            *frames.get_mut(count).ok_or("too many references")? = VAPictureHEVC {
                picture_id: id,
                pic_order_cnt: r.poc,
                flags: within(&picture.st_curr_before, hevc_flags::CURR_BEFORE)
                    | within(&picture.st_curr_after, hevc_flags::CURR_AFTER)
                    | within(&picture.lt_curr, hevc_flags::LT_CURR)
                    | if r.long_term { hevc_flags::LONG_TERM } else { 0 },
                va_reserved: [0; 4],
            };
            places[n] = Some(count as u8);
            count += 1;
        }
        let used = [&picture.st_curr_before, &picture.st_curr_after, &picture.lt_curr];
        if used.iter().any(|set| set.iter().any(|&at| places[usize::from(at)].is_none())) {
            return Err(missing());
        }
        if columns.len() > 21 || rows.len() > 23 {
            return Err("too many tiles".into());
        }
        // The last one is what is left over.
        let size = |bounds: &[u32], n: usize| if pps.tiles_enabled && n + 2 < bounds.len() { (bounds[n + 1] - bounds[n] - 1) as u16 } else { 0 };
        let mut info = VAPictureParameterBufferHEVC {
            CurrPic: VAPictureHEVC { picture_id: surface(picture.id).ok_or_else(missing)?, pic_order_cnt: picture.poc, flags: 0, va_reserved: [0; 4] },
            ReferenceFrames: frames,
            pic_width_in_luma_samples: sps.width as u16,
            pic_height_in_luma_samples: sps.height as u16,
            pic_fields: pack(&[
                (sps.chroma_format_idc.into(), 2),
                (sps.separate_colour_plane.into(), 1),
                (pcm.is_some().into(), 1),
                (sps.scaling_list_enabled.into(), 1),
                (pps.transform_skip_enabled.into(), 1),
                (sps.amp_enabled.into(), 1),
                (sps.strong_intra_smoothing_enabled.into(), 1),
                (pps.sign_data_hiding_enabled.into(), 1),
                (pps.constrained_intra_pred.into(), 1),
                (pps.cu_qp_delta_enabled.into(), 1),
                (pps.weighted_pred.into(), 1),
                (pps.weighted_bipred.into(), 1),
                (pps.transquant_bypass_enabled.into(), 1),
                (pps.tiles_enabled.into(), 1),
                (pps.entropy_coding_sync_enabled.into(), 1),
                (pps.loop_filter_across_slices_enabled.into(), 1),
                ((pps.tiles_enabled && pps.tiles.loop_filter_across).into(), 1),
                (pcm.is_some_and(|p| p.loop_filter_disabled).into(), 1),
                // NoPicReorderingFlag and NoBiPredFlag are only hints.
            ]),
            sps_max_dec_pic_buffering_minus1: sps.ordering.last().map_or(15, |o| o.0.saturating_sub(1)),
            bit_depth_luma_minus8: sps.bit_depth_luma - 8,
            bit_depth_chroma_minus8: sps.bit_depth_chroma - 8,
            pcm_sample_bit_depth_luma_minus1: pcm.map_or(0, |p| p.bit_depth_luma - 1),
            pcm_sample_bit_depth_chroma_minus1: pcm.map_or(0, |p| p.bit_depth_chroma - 1),
            log2_min_luma_coding_block_size_minus3: sps.log2_min_cb - 3,
            log2_diff_max_min_luma_coding_block_size: sps.log2_ctb - sps.log2_min_cb,
            log2_min_transform_block_size_minus2: sps.log2_min_tb - 2,
            log2_diff_max_min_transform_block_size: sps.log2_max_tb - sps.log2_min_tb,
            log2_min_pcm_luma_coding_block_size_minus3: pcm.map_or(0, |p| p.log2_min_cb - 3),
            log2_diff_max_min_pcm_luma_coding_block_size: pcm.map_or(0, |p| p.log2_max_cb - p.log2_min_cb),
            max_transform_hierarchy_depth_intra: sps.max_transform_hierarchy_depth_intra,
            max_transform_hierarchy_depth_inter: sps.max_transform_hierarchy_depth_inter,
            init_qp_minus26: pps.init_qp - 26,
            diff_cu_qp_delta_depth: pps.diff_cu_qp_delta_depth,
            pps_cb_qp_offset: pps.cb_qp_offset,
            pps_cr_qp_offset: pps.cr_qp_offset,
            log2_parallel_merge_level_minus2: pps.log2_parallel_merge_level - 2,
            column_width_minus1: std::array::from_fn(|n| size(columns, n)),
            row_height_minus1: std::array::from_fn(|n| size(rows, n)),
            slice_parsing_fields: flags(&[
                pps.lists_modification_present,
                sps.long_term_ref_pics_present,
                sps.temporal_mvp_enabled,
                pps.cabac_init_present,
                pps.output_flag_present,
                pps.dependent_slice_segments_enabled,
                pps.slice_chroma_qp_offsets_present,
                sps.sample_adaptive_offset_enabled,
                pps.deblocking_filter_override_enabled,
                pps.deblocking_filter_disabled,
                pps.slice_segment_header_extension_present,
                picture.irap,
                picture.idr,
                // IntraPicFlag: what certainly has only intra blocks.
                picture.irap,
            ]),
            log2_max_pic_order_cnt_lsb_minus4: sps.log2_max_poc_lsb - 4,
            num_short_term_ref_pic_sets: sps.short_term_rps.len() as u8,
            num_long_term_ref_pic_sps: sps.long_term_sps.len() as u8,
            num_ref_idx_l0_default_active_minus1: pps.num_ref_idx_default_active[0] - 1,
            num_ref_idx_l1_default_active_minus1: pps.num_ref_idx_default_active[1] - 1,
            pps_beta_offset_div2: pps.beta_offset_div2,
            pps_tc_offset_div2: pps.tc_offset_div2,
            num_extra_slice_header_bits: pps.num_extra_slice_header_bits,
            st_rps_bits: if first.short_term_ref_pic_set_sps { 0 } else { first.short_term_ref_pic_set_bits },
            ..Plain::zero()
        };
        if pps.tiles_enabled {
            info.num_tile_columns_minus1 = columns.len().saturating_sub(2) as u8;
            info.num_tile_rows_minus1 = rows.len().saturating_sub(2) as u8;
        }
        let matrix = sps.scaling_list_enabled.then(|| {
            let list = pps.scaling_list.as_deref().or(sps.scaling_list.as_deref()).cloned().unwrap_or_default();
            VAIQMatrixBufferHEVC {
                ScalingList4x4: list.lists[0].map(|l| std::array::from_fn(|i| l[i])),
                ScalingList8x8: list.lists[1],
                ScalingList16x16: list.lists[2],
                ScalingList32x32: [list.lists[3][0], list.lists[3][3]],
                ScalingListDC16x16: list.dc[0],
                ScalingListDC32x32: [list.dc[1][0], list.dc[1][3]],
                va_reserved: [0; 4],
            }
        });
        let mut stream = Stream::default();
        for (n, slice) in picture.slices.iter().enumerate() {
            let h = &slice.header;
            let mut lists = [[0xff; 15]; 2];
            for (out, list) in lists.iter_mut().zip(&slice.ref_lists) {
                if list.len() > out.len() {
                    return Err("too long reference lists".into());
                }
                for (out, &at) in out.iter_mut().zip(list) {
                    *out = places[usize::from(at)].ok_or_else(missing)?;
                }
            }
            let weights = h.weights.as_deref();
            let deltas = |list: usize| {
                let mut out = Deltas::zero();
                let Some(all) = weights else { return out };
                for (n, w) in all.lists[list].iter().take(15).enumerate() {
                    out.delta_luma_weight[n] = (w.luma.0 - (1 << all.luma_log2_denom)) as i8;
                    out.luma_offset[n] = w.luma.1 as i8;
                    out.delta_chroma_weight[n] = w.chroma.map(|c| (c.0 - (1 << all.chroma_log2_denom)) as i8);
                    out.ChromaOffset[n] = w.chroma.map(|c| c.1 as i8);
                }
                out
            };
            use hevc::slice::SliceType;
            let kind = match h.slice_type {
                SliceType::B => 0,
                SliceType::P => 1,
                SliceType::I => 2,
            };
            stream.add(&picture.data[slice.nal.clone()], |start, size| {
                Ok(VASliceParameterBufferHEVC {
                    slice_data_size: size,
                    slice_data_offset: start,
                    // The NAL header is two bytes.
                    slice_data_byte_offset: 2 + h.header_bits / 8,
                    slice_segment_address: h.slice_segment_address,
                    RefPicList: lists,
                    LongSliceFlags: pack(&[
                        ((n + 1 == picture.slices.len()).into(), 1),
                        (h.dependent_slice_segment.into(), 1),
                        (kind, 2),
                        (h.colour_plane_id.into(), 2),
                        (h.sao_luma.into(), 1),
                        (h.sao_chroma.into(), 1),
                        (h.mvd_l1_zero.into(), 1),
                        (h.cabac_init.into(), 1),
                        (h.temporal_mvp_enabled.into(), 1),
                        (h.deblocking_filter_disabled.into(), 1),
                        (h.collocated_from_l0.into(), 1),
                        (h.loop_filter_across_slices_enabled.into(), 1),
                    ]),
                    collocated_ref_idx: if h.temporal_mvp_enabled { h.collocated_ref_idx } else { 0xff },
                    num_ref_idx_active_minus1: h.num_ref_idx_active.map(|n| n.saturating_sub(1)),
                    slice_qp_delta: h.qp - pps.init_qp,
                    slice_cb_qp_offset: h.cb_qp_offset,
                    slice_cr_qp_offset: h.cr_qp_offset,
                    slice_beta_offset_div2: h.beta_offset_div2,
                    slice_tc_offset_div2: h.tc_offset_div2,
                    luma_log2_weight_denom: weights.map_or(0, |w| w.luma_log2_denom),
                    delta_chroma_log2_weight_denom: weights.map_or(0, |w| w.chroma_log2_denom as i8 - w.luma_log2_denom as i8),
                    weights: [deltas(0), deltas(1)],
                    five_minus_max_num_merge_cand: if kind == 2 { 0 } else { 5 - h.max_num_merge_cand },
                    slice_data_num_emu_prevn_bytes: h.header_escapes as u16,
                    // The entry points belong in a separate buffer, which we do not send.
                    ..Plain::zero()
                })
            })?;
        }
        Ok(stream.with(&info, matrix.as_ref().map(Plain::bytes)))
    }

    fn vp9(picture: &vp9::Coded, _number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        let h = &picture.header;
        let s = &h.segmentation;
        let map = picture.held.map(|id| id.and_then(&surface).unwrap_or(NONE));
        if !h.intra && h.refs.iter().any(|&slot| map[usize::from(slot)] == NONE) {
            return Err(missing());
        }
        let refs = if h.intra { [0; 3] } else { h.refs };
        let bias = |n: usize| u32::from(!h.intra && h.sign_bias[n]);
        let info = VADecPictureParameterBufferVP9 {
            frame_width: h.format.width as u16,
            frame_height: h.format.height as u16,
            reference_frames: map,
            pic_fields: pack(&[
                (h.format.sx.into(), 1),
                (h.format.sy.into(), 1),
                ((!h.key).into(), 1),
                (h.show.into(), 1),
                (h.error_resilient.into(), 1),
                ((h.intra && !h.key).into(), 1),
                (h.high_precision.into(), 1),
                (h.filter.into(), 3),
                (h.parallel.into(), 1),
                (h.reset_code.into(), 2),
                (h.refresh_context.into(), 1),
                (h.context.into(), 2),
                (s.enabled.into(), 1),
                ((s.enabled && s.temporal).into(), 1),
                ((s.enabled && s.update_map).into(), 1),
                (refs[0].into(), 3),
                (bias(1), 1),
                (refs[1].into(), 3),
                (bias(2), 1),
                (refs[2].into(), 3),
                (bias(3), 1),
                (h.lossless.into(), 1),
            ]),
            filter_level: h.loop_filter.level,
            sharpness_level: h.loop_filter.sharpness,
            log2_tile_rows: h.tiles.1,
            log2_tile_columns: h.tiles.0,
            frame_header_length_in_bytes: u8::try_from(h.compressed).map_err(|_| Fault::from("the picture's header is too long"))?,
            first_partition_size: (h.payload - h.compressed) as u16,
            mb_segment_tree_probs: if s.enabled { s.tree } else { [255; 7] },
            segment_pred_probs: if s.enabled { s.predicted } else { [255; 3] },
            profile: h.profile,
            bit_depth: h.format.depth,
            ..Plain::zero()
        };
        // The GPU gets the strengths and steps of the edges precomputed for each segment.
        let derived = Derived::new(h);
        let mut parts = [VASegmentParameterVP9::zero(); 8];
        for (n, out) in parts.iter_mut().enumerate().take(if s.enabled { 8 } else { 1 }) {
            let own = s.segments[n];
            let [[luma_dc, luma_ac], [chroma_dc, chroma_ac]] = derived.quant[n].map(|q| q.map(|v| v as i16));
            *out = VASegmentParameterVP9 {
                segment_flags: pack(&[
                    ((s.enabled && own.reference.is_some()).into(), 1),
                    (own.reference.filter(|_| s.enabled).unwrap_or(0).into(), 2),
                    ((s.enabled && own.skip).into(), 1),
                ]) as u16,
                filter_level: derived.level[n],
                luma_ac_quant_scale: luma_ac,
                luma_dc_quant_scale: luma_dc,
                chroma_ac_quant_scale: chroma_ac,
                chroma_dc_quant_scale: chroma_dc,
                ..Plain::zero()
            };
        }
        let mut stream = Stream::default();
        stream.add(&picture.data, |start, size| Ok(VASliceParameterBufferVP9 { slice_data_size: size, slice_data_offset: start, seg_param: parts, ..Plain::zero() }))?;
        Ok(stream.with(&info, None))
    }

    fn av1(picture: &av1::Coded, _number: u32, surface: impl Fn(u32) -> Option<u32>) -> Res<Buffers> {
        let (h, seq) = (&picture.header, &picture.header.seq);
        if h.film_grain_params.apply_grain {
            // The GPU puts the grain in a separate picture beside the one others refer to.
            return Err("AV1 with film grain".into());
        }
        if h.use_superres {
            return Err("AV1 with changed width (superres)".into());
        }
        let map: [u32; 8] = std::array::from_fn(|n| picture.held[n].as_ref().and_then(|held| surface(held.id)).unwrap_or(NONE));
        if !h.frame_is_intra && h.ref_frame_idx.iter().any(|&slot| map[slot] == NONE) {
            return Err(missing());
        }
        let block = if seq.use_128x128_superblock { 32 } else { 16 };
        let sizes = |starts: &[usize]| {
            let mut out = [0; 63];
            out.iter_mut().zip(starts.windows(2)).for_each(|(out, w)| *out = ((w[1] - w[0]).div_ceil(block) - 1) as u16);
            out
        };
        let level = |n: usize| h.loop_filter_level[n] as u8;
        // The strength 4 is written as 3 in the stream, and that is how it must be here.
        let strengths = |first: [i32; 8], second: [i32; 8]| std::array::from_fn(|n| pack(&[(second[n].min(3) as u32, 2), (first[n] as u32, 4)]) as u8);
        let current = surface(picture.id).ok_or_else(missing)?;
        let info = VADecPictureParameterBufferAV1 {
            profile: seq.seq_profile,
            order_hint_bits_minus_1: if seq.enable_order_hint { seq.order_hint_bits_minus_1 } else { 0 },
            bit_depth_idx: (seq.bit_depth - 8) / 2,
            matrix_coefficients: seq.matrix_coefficients,
            seq_info_fields: flags(&[
                seq.still_picture,
                seq.use_128x128_superblock,
                seq.enable_filter_intra,
                seq.enable_intra_edge_filter,
                seq.enable_interintra_compound,
                seq.enable_masked_compound,
                seq.enable_dual_filter,
                seq.enable_order_hint,
                seq.enable_jnt_comp,
                seq.enable_cdef,
                seq.mono_chrome,
                seq.color_range,
                seq.subsampling_x != 0,
                seq.subsampling_y != 0,
                false,
                seq.film_grain_params_present,
            ]),
            current_frame: current,
            current_display_picture: current,
            frame_width_minus1: (h.upscaled_width - 1) as u16,
            frame_height_minus1: (h.frame_height - 1) as u16,
            ref_frame_map: map,
            ref_frame_idx: if h.frame_is_intra { [0; 7] } else { h.ref_frame_idx.map(|slot| slot as u8) },
            primary_ref_frame: h.primary_ref_frame as u8,
            order_hint: h.order_hint as u8,
            seg_info: VASegmentationStructAV1 {
                segment_info_fields: flags(&[h.segmentation_enabled, h.segmentation_update_map, h.segmentation_temporal_update, h.segmentation_update_data]),
                feature_data: h.feature_data.map(|s| s.map(|v| v as i16)),
                feature_mask: h.feature_enabled.map(|s| flags(&s) as u8),
                va_reserved: [0; 4],
            },
            tile_cols: h.tile_cols as u8,
            tile_rows: h.tile_rows as u8,
            width_in_sbs_minus_1: sizes(&h.mi_col_starts[..=h.tile_cols]),
            height_in_sbs_minus_1: sizes(&h.mi_row_starts[..=h.tile_rows]),
            context_update_tile_id: h.context_update_tile_id as u16,
            pic_info_fields: pack(&[
                (h.frame_type.into(), 2),
                (h.show_frame.into(), 1),
                (h.showable_frame.into(), 1),
                (h.error_resilient_mode.into(), 1),
                (h.disable_cdf_update.into(), 1),
                (h.allow_screen_content_tools.into(), 1),
                (h.force_integer_mv.into(), 1),
                (h.allow_intrabc.into(), 1),
                (h.use_superres.into(), 1),
                (h.allow_high_precision_mv.into(), 1),
                (h.is_motion_mode_switchable.into(), 1),
                (h.use_ref_frame_mvs.into(), 1),
                (h.disable_frame_end_update_cdf.into(), 1),
                (h.uniform_tile_spacing_flag.into(), 1),
                (h.allow_warped_motion.into(), 1),
            ]),
            superres_scale_denominator: h.superres_denom as u8,
            interp_filter: h.interpolation_filter,
            filter_level: [level(0), level(1)],
            filter_level_u: level(2),
            filter_level_v: level(3),
            loop_filter_info_fields: pack(&[(h.loop_filter_sharpness as u32, 3), (h.loop_filter_delta_enabled.into(), 1), (h.loop_filter_delta_update.into(), 1)]) as u8,
            ref_deltas: h.loop_filter_ref_deltas.map(|v| v as i8),
            mode_deltas: h.loop_filter_mode_deltas.map(|v| v as i8),
            base_qindex: h.base_q_idx as u8,
            y_dc_delta_q: h.delta_q_y_dc as i8,
            u_dc_delta_q: h.delta_q_u_dc as i8,
            u_ac_delta_q: h.delta_q_u_ac as i8,
            v_dc_delta_q: h.delta_q_v_dc as i8,
            v_ac_delta_q: h.delta_q_v_ac as i8,
            qmatrix_fields: if h.using_qmatrix { pack(&[(1, 1), (h.qm_y.into(), 4), (h.qm_u.into(), 4), (h.qm_v.into(), 4)]) as u16 } else { 0 },
            mode_control_fields: pack(&[
                (h.delta_q_present.into(), 1),
                (h.delta_q_res.into(), 2),
                (h.delta_lf_present.into(), 1),
                (h.delta_lf_res.into(), 2),
                (h.delta_lf_multi.into(), 1),
                (h.tx_mode.into(), 2),
                (h.reference_select.into(), 1),
                (h.reduced_tx_set.into(), 1),
                (h.skip_mode_present.into(), 1),
            ]),
            cdef_damping_minus_3: h.cdef_damping_minus_3,
            cdef_bits: h.cdef_bits,
            cdef_y_strengths: strengths(h.cdef_y_pri_strength, h.cdef_y_sec_strength),
            cdef_uv_strengths: strengths(h.cdef_uv_pri_strength, h.cdef_uv_sec_strength),
            loop_restoration_fields: pack(&[
                (h.frame_restoration_type[0].into(), 2),
                (h.frame_restoration_type[1].into(), 2),
                (h.frame_restoration_type[2].into(), 2),
                (h.lr_unit_shift.into(), 2),
                (h.lr_uv_shift.into(), 1),
            ]) as u16,
            wm: std::array::from_fn(|n| {
                let own = h.gm_params[n + 1];
                VAWarpedMotionParamsAV1 {
                    wmtype: h.gm_type[n + 1].into(),
                    wmmat: std::array::from_fn(|i| own.get(i).copied().unwrap_or(0)),
                    invalid: (!h.warp_valid(n + 1)).into(),
                    ..Plain::zero()
                }
            }),
            ..Plain::zero()
        };
        let mut stream = Stream::default();
        for (n, &(at, count)) in picture.tiles.iter().enumerate() {
            let tile = picture.data.get(at as usize..).and_then(|d| d.get(..count as usize)).ok_or("a tile outside the picture")?;
            stream.add(tile, |start, size| {
                Ok(VASliceParameterBufferAV1 {
                    slice_data_size: size,
                    slice_data_offset: start,
                    tile_row: (n / h.tile_cols) as u16,
                    tile_column: (n % h.tile_cols) as u16,
                    tg_end: (picture.tiles.len() - 1) as u16,
                    ..Plain::zero()
                })
            })?;
        }
        Ok(stream.with(&info, None))
    }
}
