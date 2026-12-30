//! What we have parsed, laid out field by field the way FFmpeg's trace_headers
//! writes it, so that the two can be put side by side.
use crate::tools::Unit;
use dopeplayer::video::h264::sei::{PicTiming, RecoveryPoint};
use dopeplayer::video::h264::slice::{Marking, Mmco, Modification, SliceHeader, SliceType};
use dopeplayer::video::h264::sps::{Hrd, ScalingLists};
use dopeplayer::video::h264::{Pps, Sps};

pub type List = Vec<(String, i64)>;

struct Out(List);

impl Out {
    fn put(&mut self, name: &str, value: impl Into<i64>) {
        self.0.push((name.to_string(), value.into()));
    }
}

/// The fields in a unit from trace_headers, without the NAL header, padding,
/// scaling lists and the frame around the next SEI message in the same unit.
pub fn traced(unit: &Unit) -> List {
    let nal = ["forbidden_zero_bit", "nal_ref_idc", "nal_unit_type", "rbsp_stop_one_bit", "rbsp_alignment_zero_bit"];
    let sei = ["ff_byte", "last_payload_type_byte", "last_payload_size_byte"];
    let skip = [nal.as_slice(), sei.as_slice()].concat();
    let padding = ["cabac_alignment_one_bit", "bit_equal_to_"];
    let lists = ["delta_scale[", "seq_scaling_list_present_flag[", "pic_scaling_list_present_flag["];
    let keep = |name: &str| !skip.contains(&name) && !padding.iter().chain(&lists).any(|s| name.starts_with(s));
    unit.fields.iter().filter(|f| keep(&f.name)).map(|f| (f.name.clone(), f.value)).collect()
}

pub fn sps(s: &Sps) -> List {
    let mut o = Out(List::new());
    o.put("profile_idc", s.profile_idc);
    for n in 0..6 {
        o.put(&format!("constraint_set{n}_flag"), s.constraint_set(n));
    }
    o.put("reserved_zero_2bits", s.constraint_flags & 3);
    o.put("level_idc", s.level_idc);
    o.put("seq_parameter_set_id", s.id);
    if matches!(s.profile_idc, 100 | 110 | 122 | 244 | 44 | 83 | 86 | 118 | 128 | 138 | 139 | 134 | 135) {
        o.put("chroma_format_idc", s.chroma_format_idc);
        if s.chroma_format_idc == 3 {
            o.put("separate_colour_plane_flag", s.separate_colour_plane);
        }
        o.put("bit_depth_luma_minus8", s.bit_depth_luma - 8);
        o.put("bit_depth_chroma_minus8", s.bit_depth_chroma - 8);
        o.put("qpprime_y_zero_transform_bypass_flag", s.qpprime_y_zero_transform_bypass);
        o.put("seq_scaling_matrix_present_flag", s.scaling_matrix_present);
    }
    o.put("log2_max_frame_num_minus4", s.log2_max_frame_num - 4);
    o.put("pic_order_cnt_type", s.pic_order_cnt_type);
    if s.pic_order_cnt_type == 0 {
        o.put("log2_max_pic_order_cnt_lsb_minus4", s.log2_max_pic_order_cnt_lsb - 4);
    } else if s.pic_order_cnt_type == 1 {
        o.put("delta_pic_order_always_zero_flag", s.delta_pic_order_always_zero);
        o.put("offset_for_non_ref_pic", s.offset_for_non_ref_pic);
        o.put("offset_for_top_to_bottom_field", s.offset_for_top_to_bottom_field);
        o.put("num_ref_frames_in_pic_order_cnt_cycle", s.offset_for_ref_frame.len() as i64);
        for (i, &offset) in s.offset_for_ref_frame.iter().enumerate() {
            o.put(&format!("offset_for_ref_frame[{i}]"), offset);
        }
    }
    o.put("max_num_ref_frames", s.max_num_ref_frames);
    o.put("gaps_in_frame_num_allowed_flag", s.gaps_in_frame_num_value_allowed);
    o.put("pic_width_in_mbs_minus1", s.pic_width_in_mbs - 1);
    o.put("pic_height_in_map_units_minus1", s.pic_height_in_map_units - 1);
    o.put("frame_mbs_only_flag", s.frame_mbs_only);
    if !s.frame_mbs_only {
        o.put("mb_adaptive_frame_field_flag", s.mb_adaptive_frame_field);
    }
    o.put("direct_8x8_inference_flag", s.direct_8x8_inference);
    o.put("frame_cropping_flag", s.frame_cropping);
    if s.frame_cropping {
        for (name, value) in ["left", "right", "top", "bottom"].iter().zip(s.crop) {
            o.put(&format!("frame_crop_{name}_offset"), value);
        }
    }
    o.put("vui_parameters_present_flag", s.vui.is_some());
    let Some(v) = &s.vui else { return o.0 };
    o.put("aspect_ratio_info_present_flag", v.aspect_ratio_info_present);
    if v.aspect_ratio_info_present {
        o.put("aspect_ratio_idc", v.aspect_ratio_idc);
        if v.aspect_ratio_idc == 255 {
            o.put("sar_width", v.sar.0);
            o.put("sar_height", v.sar.1);
        }
    }
    o.put("overscan_info_present_flag", v.overscan_appropriate.is_some());
    if let Some(appropriate) = v.overscan_appropriate {
        o.put("overscan_appropriate_flag", appropriate);
    }
    o.put("video_signal_type_present_flag", v.video_signal_type_present);
    if v.video_signal_type_present {
        o.put("video_format", v.video_format);
        o.put("video_full_range_flag", v.full_range);
        o.put("colour_description_present_flag", v.colour_description_present);
        if v.colour_description_present {
            o.put("colour_primaries", v.colour_primaries);
            o.put("transfer_characteristics", v.transfer_characteristics);
            o.put("matrix_coefficients", v.matrix_coefficients);
        }
    }
    o.put("chroma_loc_info_present_flag", v.chroma_loc.is_some());
    if let Some((top, bottom)) = v.chroma_loc {
        o.put("chroma_sample_loc_type_top_field", top);
        o.put("chroma_sample_loc_type_bottom_field", bottom);
    }
    o.put("timing_info_present_flag", v.timing.is_some());
    if let Some(timing) = v.timing {
        o.put("num_units_in_tick", timing.num_units_in_tick);
        o.put("time_scale", timing.time_scale);
        o.put("fixed_frame_rate_flag", timing.fixed_frame_rate);
    }
    let hrd = |o: &mut Out, name: &str, hrd: &Option<Hrd>| {
        o.put(name, hrd.is_some());
        let Some(hrd) = hrd else { return };
        o.put("cpb_cnt_minus1", hrd.cpb.len() as i64 - 1);
        o.put("bit_rate_scale", hrd.bit_rate_scale);
        o.put("cpb_size_scale", hrd.cpb_size_scale);
        for (i, &(bit_rate, cpb_size, cbr)) in hrd.cpb.iter().enumerate() {
            o.put(&format!("bit_rate_value_minus1[{i}]"), bit_rate);
            o.put(&format!("cpb_size_value_minus1[{i}]"), cpb_size);
            o.put(&format!("cbr_flag[{i}]"), cbr);
        }
        o.put("initial_cpb_removal_delay_length_minus1", hrd.initial_cpb_removal_delay_length - 1);
        o.put("cpb_removal_delay_length_minus1", hrd.cpb_removal_delay_length - 1);
        o.put("dpb_output_delay_length_minus1", hrd.dpb_output_delay_length - 1);
        o.put("time_offset_length", hrd.time_offset_length);
    };
    hrd(&mut o, "nal_hrd_parameters_present_flag", &v.nal_hrd);
    hrd(&mut o, "vcl_hrd_parameters_present_flag", &v.vcl_hrd);
    if v.nal_hrd.is_some() || v.vcl_hrd.is_some() {
        o.put("low_delay_hrd_flag", v.low_delay_hrd);
    }
    o.put("pic_struct_present_flag", v.pic_struct_present);
    o.put("bitstream_restriction_flag", v.restriction.is_some());
    if let Some(r) = v.restriction {
        o.put("motion_vectors_over_pic_boundaries_flag", r.motion_vectors_over_pic_boundaries);
        o.put("max_bytes_per_pic_denom", r.max_bytes_per_pic_denom);
        o.put("max_bits_per_mb_denom", r.max_bits_per_mb_denom);
        o.put("log2_max_mv_length_horizontal", r.log2_max_mv_length_horizontal);
        o.put("log2_max_mv_length_vertical", r.log2_max_mv_length_vertical);
        o.put("max_num_reorder_frames", r.max_num_reorder_frames);
        o.put("max_dec_frame_buffering", r.max_dec_frame_buffering);
    }
    o.0
}

/// `extension` says whether the part after redundant_pic_cnt_present_flag
/// is in the stream; what we have parsed does not show it.
pub fn pps(p: &Pps, extension: bool) -> List {
    let mut o = Out(List::new());
    o.put("pic_parameter_set_id", p.id);
    o.put("seq_parameter_set_id", p.sps_id);
    o.put("entropy_coding_mode_flag", p.entropy_coding_mode);
    o.put("bottom_field_pic_order_in_frame_present_flag", p.bottom_field_pic_order_in_frame_present);
    o.put("num_slice_groups_minus1", p.slice_groups.as_ref().map_or(0, |g| g.num_slice_groups - 1));
    if let Some(g) = &p.slice_groups {
        o.put("slice_group_map_type", g.map_type);
        for (i, &run) in g.run_length_minus1.iter().enumerate() {
            o.put(&format!("run_length_minus1[{i}]"), run);
        }
        for (i, (&top_left, &bottom_right)) in g.top_left.iter().zip(&g.bottom_right).enumerate() {
            o.put(&format!("top_left[{i}]"), top_left);
            o.put(&format!("bottom_right[{i}]"), bottom_right);
        }
        if (3..=5).contains(&g.map_type) {
            o.put("slice_group_change_direction_flag", g.change_direction);
            o.put("slice_group_change_rate_minus1", g.change_rate_minus1);
        }
        if g.map_type == 6 {
            o.put("pic_size_in_map_units_minus1", g.slice_group_id.len() as i64 - 1);
            for (i, &id) in g.slice_group_id.iter().enumerate() {
                o.put(&format!("slice_group_id[{i}]"), id);
            }
        }
    }
    o.put("num_ref_idx_l0_default_active_minus1", p.num_ref_idx_default_active[0] - 1);
    o.put("num_ref_idx_l1_default_active_minus1", p.num_ref_idx_default_active[1] - 1);
    o.put("weighted_pred_flag", p.weighted_pred);
    o.put("weighted_bipred_idc", p.weighted_bipred_idc);
    o.put("pic_init_qp_minus26", p.pic_init_qp_minus26);
    o.put("pic_init_qs_minus26", p.pic_init_qs_minus26);
    o.put("chroma_qp_index_offset", p.chroma_qp_index_offset);
    o.put("deblocking_filter_control_present_flag", p.deblocking_filter_control_present);
    o.put("constrained_intra_pred_flag", p.constrained_intra_pred);
    o.put("redundant_pic_cnt_present_flag", p.redundant_pic_cnt_present);
    if extension {
        o.put("transform_8x8_mode_flag", p.transform_8x8_mode);
        o.put("pic_scaling_matrix_present_flag", p.scaling_matrix_present);
        o.put("second_chroma_qp_index_offset", p.second_chroma_qp_index_offset);
    } else {
        assert!(!p.transform_8x8_mode && !p.scaling_matrix_present);
        assert_eq!(p.second_chroma_qp_index_offset, p.chroma_qp_index_offset);
    }
    o.0
}

pub fn slice(h: &SliceHeader, s: &Sps, p: &Pps) -> List {
    let mut o = Out(List::new());
    let b_slice = h.slice_type == SliceType::B;
    o.put("first_mb_in_slice", h.first_mb_in_slice);
    o.put("slice_type", h.slice_type_raw);
    o.put("pic_parameter_set_id", h.pps_id);
    if s.separate_colour_plane {
        o.put("colour_plane_id", h.colour_plane_id);
    }
    o.put("frame_num", h.frame_num);
    if !s.frame_mbs_only {
        o.put("field_pic_flag", h.field_pic);
        if h.field_pic {
            o.put("bottom_field_flag", h.bottom_field);
        }
    }
    if h.idr {
        o.put("idr_pic_id", h.idr_pic_id);
    }
    let bottom = p.bottom_field_pic_order_in_frame_present && !h.field_pic;
    if s.pic_order_cnt_type == 0 {
        o.put("pic_order_cnt_lsb", h.pic_order_cnt_lsb);
        if bottom {
            o.put("delta_pic_order_cnt_bottom", h.delta_pic_order_cnt_bottom);
        }
    }
    if s.pic_order_cnt_type == 1 && !s.delta_pic_order_always_zero {
        o.put("delta_pic_order_cnt[0]", h.delta_pic_order_cnt[0]);
        if bottom {
            o.put("delta_pic_order_cnt[1]", h.delta_pic_order_cnt[1]);
        }
    }
    if p.redundant_pic_cnt_present {
        o.put("redundant_pic_cnt", h.redundant_pic_cnt);
    }
    if b_slice {
        o.put("direct_spatial_mv_pred_flag", h.direct_spatial_mv_pred);
    }
    if !h.slice_type.intra() {
        o.put("num_ref_idx_active_override_flag", h.num_ref_idx_active_override);
        if h.num_ref_idx_active_override {
            o.put("num_ref_idx_l0_active_minus1", h.num_ref_idx_active[0] - 1);
            if b_slice {
                o.put("num_ref_idx_l1_active_minus1", h.num_ref_idx_active[1] - 1);
            }
        }
        for (x, ops) in h.modifications.iter().enumerate().take(if b_slice { 2 } else { 1 }) {
            o.put(&format!("ref_pic_list_modification_flag_l{x}"), !ops.is_empty());
            for op in ops {
                let (idc, name, value) = match *op {
                    Modification::Subtract(n) => (0, "abs_diff_pic_num_minus1", n),
                    Modification::Add(n) => (1, "abs_diff_pic_num_minus1", n),
                    Modification::LongTerm(n) => (2, "long_term_pic_num", n),
                };
                o.put("modification_of_pic_nums_idc", idc);
                o.put(name, value);
            }
            if !ops.is_empty() {
                o.put("modification_of_pic_nums_idc", 3);
            }
        }
    }
    if let Some(table) = &h.weights {
        let chroma = s.chroma_array_type() != 0;
        o.put("luma_log2_weight_denom", table.luma_log2_weight_denom);
        if chroma {
            o.put("chroma_log2_weight_denom", table.chroma_log2_weight_denom);
        }
        for (x, list) in [&table.l0, &table.l1].iter().enumerate() {
            for (i, weight) in list.iter().enumerate() {
                o.put(&format!("luma_weight_l{x}_flag[{i}]"), weight.luma.is_some());
                if let Some((w, offset)) = weight.luma {
                    o.put(&format!("luma_weight_l{x}[{i}]"), w);
                    o.put(&format!("luma_offset_l{x}[{i}]"), offset);
                }
                if chroma {
                    o.put(&format!("chroma_weight_l{x}_flag[{i}]"), weight.chroma.is_some());
                    for (j, (w, offset)) in weight.chroma.into_iter().flatten().enumerate() {
                        o.put(&format!("chroma_weight_l{x}[{i}][{j}]"), w);
                        o.put(&format!("chroma_offset_l{x}[{i}][{j}]"), offset);
                    }
                }
            }
        }
    }
    match &h.marking {
        Marking::None => {}
        Marking::Idr { no_output_of_prior_pics, long_term_reference } => {
            o.put("no_output_of_prior_pics_flag", *no_output_of_prior_pics);
            o.put("long_term_reference_flag", *long_term_reference);
        }
        Marking::SlidingWindow => o.put("adaptive_ref_pic_marking_mode_flag", 0),
        Marking::Adaptive(ops) => {
            o.put("adaptive_ref_pic_marking_mode_flag", 1);
            for op in ops {
                let (number, values): (i64, Vec<(&str, u32)>) = match *op {
                    Mmco::ForgetShort(n) => (1, vec![("difference_of_pic_nums_minus1", n)]),
                    Mmco::ForgetLong(n) => (2, vec![("long_term_pic_num", n)]),
                    Mmco::ShortToLong(n, idx) => (3, vec![("difference_of_pic_nums_minus1", n), ("long_term_frame_idx", idx)]),
                    Mmco::MaxLongIndex(n) => (4, vec![("max_long_term_frame_idx_plus1", n)]),
                    Mmco::Reset => (5, vec![]),
                    Mmco::CurrentToLong(idx) => (6, vec![("long_term_frame_idx", idx)]),
                };
                o.put("memory_management_control_operation", number);
                for (name, value) in values {
                    o.put(name, value);
                }
            }
            o.put("memory_management_control_operation", 0);
        }
    }
    if p.entropy_coding_mode && !h.slice_type.intra() {
        o.put("cabac_init_idc", h.cabac_init_idc);
    }
    o.put("slice_qp_delta", h.slice_qp_delta);
    if matches!(h.slice_type, SliceType::Sp | SliceType::Si) {
        if h.slice_type == SliceType::Sp {
            o.put("sp_for_switch_flag", h.sp_for_switch);
        }
        o.put("slice_qs_delta", h.slice_qs_delta);
    }
    if p.deblocking_filter_control_present {
        o.put("disable_deblocking_filter_idc", h.disable_deblocking_filter_idc);
        if h.disable_deblocking_filter_idc != 1 {
            o.put("slice_alpha_c0_offset_div2", h.slice_alpha_c0_offset_div2);
            o.put("slice_beta_offset_div2", h.slice_beta_offset_div2);
        }
    }
    if p.slice_groups.as_ref().is_some_and(|g| (3..=5).contains(&g.map_type)) {
        o.put("slice_group_change_cycle", h.slice_group_change_cycle);
    }
    o.0
}

pub fn recovery_point(r: &RecoveryPoint) -> List {
    let mut o = Out(List::new());
    o.put("recovery_frame_cnt", r.recovery_frame_cnt);
    o.put("exact_match_flag", r.exact_match);
    o.put("broken_link_flag", r.broken_link);
    o.put("changing_slice_group_idc", r.changing_slice_group_idc);
    o.0
}

pub fn pic_timing(t: &PicTiming, s: &Sps) -> List {
    let mut o = Out(List::new());
    if let Some((removal, output)) = t.delays {
        o.put("cpb_removal_delay", removal);
        o.put("dpb_output_delay", output);
    }
    let Some(pic_struct) = t.pic_struct else { return o.0 };
    o.put("pic_struct", pic_struct);
    let count = [1, 1, 1, 2, 2, 3, 3, 2, 3].get(usize::from(pic_struct)).copied().unwrap_or(0);
    let offset_length = s.vui.as_ref().and_then(|v| v.hrd()).map_or(24, |h| h.time_offset_length);
    for (i, clock) in t.clock.iter().enumerate().take(count) {
        // Only the flag has a number in FFmpeg's printout.
        o.put(&format!("clock_timestamp_flag[{i}]"), clock.is_some());
        let Some(c) = clock else { continue };
        o.put("ct_type", c.ct_type);
        o.put("nuit_field_based_flag", c.nuit_field_based);
        o.put("counting_type", c.counting_type);
        o.put("full_timestamp_flag", c.full_timestamp);
        o.put("discontinuity_flag", c.discontinuity);
        o.put("cnt_dropped_flag", c.cnt_dropped);
        o.put("n_frames", c.n_frames);
        if c.full_timestamp {
            o.put("seconds_value", c.seconds.unwrap());
            o.put("minutes_value", c.minutes.unwrap());
            o.put("hours_value", c.hours.unwrap());
        } else {
            o.put("seconds_flag", c.seconds.is_some());
            if let Some(seconds) = c.seconds {
                o.put("seconds_value", seconds);
                o.put("minutes_flag", c.minutes.is_some());
                if let Some(minutes) = c.minutes {
                    o.put("minutes_value", minutes);
                    o.put("hours_flag", c.hours.is_some());
                    if let Some(hours) = c.hours {
                        o.put("hours_value", hours);
                    }
                }
            }
        }
        if offset_length > 0 {
            o.put("time_offset", c.time_offset);
        }
    }
    o.0
}

/// The scaling lists computed from what FFmpeg has read: flags and
/// delta_scale, then the rules in 7.3.2.1.1.1 and table 7-2. `seq` is
/// the lists of the sequence when rule B applies.
pub fn scaling(unit: &Unit, flag: &str, count: usize, seq: Option<&ScalingLists>) -> ScalingLists {
    const INTRA_4: [u8; 16] = [6, 13, 13, 20, 20, 20, 28, 28, 28, 28, 32, 32, 32, 37, 37, 42];
    const INTER_4: [u8; 16] = [10, 14, 14, 20, 20, 20, 24, 24, 24, 24, 27, 27, 27, 30, 30, 34];
    const INTRA_8: [u8; 64] = [
        6, 10, 10, 13, 11, 13, 16, 16, 16, 16, 18, 18, 18, 18, 18, 23, 23, 23, 23, 23, 23, 25, 25, 25, 25, 25, 25, 25, 27, 27,
        27, 27, 27, 27, 27, 27, 29, 29, 29, 29, 29, 29, 29, 31, 31, 31, 31, 31, 31, 33, 33, 33, 33, 33, 36, 36, 36, 36, 38, 38,
        38, 40, 40, 42,
    ];
    const INTER_8: [u8; 64] = [
        9, 13, 13, 15, 13, 15, 17, 17, 17, 17, 19, 19, 19, 19, 19, 21, 21, 21, 21, 21, 21, 22, 22, 22, 22, 22, 22, 22, 24, 24,
        24, 24, 24, 24, 24, 24, 25, 25, 25, 25, 25, 25, 25, 27, 27, 27, 27, 27, 27, 28, 28, 28, 28, 28, 30, 30, 30, 30, 32, 32,
        32, 33, 33, 35,
    ];
    let mut lists = ScalingLists::FLAT;
    let start = |i: usize| unit.fields.iter().position(|f| f.name == format!("{flag}[{i}]"));
    for i in 0..12 {
        let size = if i < 6 { 16 } else { 64 };
        let default: &[u8] = match i {
            0..=2 => &INTRA_4,
            3..=5 => &INTER_4,
            _ if i % 2 == 0 => &INTRA_8,
            _ => &INTER_8,
        };
        // A list that is in the stream, or `None` if it is to be inherited.
        let mut list = None;
        if let Some(at) = start(i).filter(|&at| i < count && unit.fields[at].value == 1) {
            let mut deltas = unit.fields[at + 1..].iter().take_while(|f| f.name.starts_with("delta_scale[")).map(|f| f.value);
            let (mut last, mut next) = (8i64, 8i64);
            let mut values = Vec::new();
            for j in 0..size {
                if next != 0 {
                    next = (last + deltas.next().expect("delta_scale saknas") + 256) % 256;
                    if j == 0 && next == 0 {
                        break;
                    }
                }
                last = if next == 0 { last } else { next };
                values.push(last as u8);
            }
            assert_eq!(deltas.next(), None, "för många delta_scale");
            list = Some(if values.is_empty() { default.to_vec() } else { values });
        }
        if i < 6 {
            let fallback = if i % 3 != 0 { lists.l4x4[i - 1] } else { seq.map_or(default.try_into().unwrap(), |s| s.l4x4[i]) };
            lists.l4x4[i] = list.map_or(fallback, |l| l.try_into().unwrap());
        } else {
            let j = i - 6;
            let fallback = if j >= 2 { lists.l8x8[j - 2] } else { seq.map_or(default.try_into().unwrap(), |s| s.l8x8[j]) };
            lists.l8x8[j] = list.map_or(fallback, |l| l.try_into().unwrap());
        }
    }
    lists
}
