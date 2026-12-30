//! Writes H.264 bit by bit from the syntax tables of the standard (7.3), so
//! that the tests can make streams that no encoder makes.
use dopeplayer::video::h264::sei::{ClockTimestamp, PicTiming, RecoveryPoint};
use dopeplayer::video::h264::slice::{Marking, Mmco, Modification, SliceHeader, SliceType, Weight};
use dopeplayer::video::h264::sps::{Hrd, Sps, Vui};
use dopeplayer::video::h264::Pps;

#[derive(Default)]
pub struct Writer {
    bytes: Vec<u8>,
    /// Free bits in the last byte.
    free: u32,
}

impl Writer {
    pub fn flag(&mut self, bit: bool) {
        if self.free == 0 {
            self.bytes.push(0);
            self.free = 8;
        }
        self.free -= 1;
        *self.bytes.last_mut().unwrap() |= u8::from(bit) << self.free;
    }

    /// u(n): `count` bits, the most significant first.
    pub fn bits(&mut self, value: u64, count: u32) {
        assert!(count == 64 || value >> count == 0, "{value} ryms inte i {count} bitar");
        for bit in (0..count).rev() {
            self.flag(value >> bit & 1 != 0);
        }
    }

    /// ue(v) (9.1).
    pub fn ue(&mut self, value: u32) {
        let code = u64::from(value) + 1;
        let length = 64 - code.leading_zeros();
        self.bits(0, length - 1);
        self.bits(code, length);
    }

    /// se(v) (9.1.1).
    pub fn se(&mut self, value: i32) {
        let value = i64::from(value);
        self.ue(if value > 0 { 2 * value - 1 } else { -2 * value } as u32);
    }

    /// te(v) (9.1): one inverted bit when only 0 and 1 exist, otherwise ue(v).
    pub fn te(&mut self, value: u32, max: u32) {
        assert!(value <= max && max > 0);
        if max == 1 { self.flag(value == 0) } else { self.ue(value) }
    }

    pub fn aligned(&self) -> bool {
        self.free == 0
    }

    pub fn align(&mut self) {
        self.free = 0;
    }

    pub fn bytes(&mut self, data: &[u8]) {
        assert!(self.aligned());
        self.bytes.extend(data);
    }

    /// i(n): two's complement.
    pub fn signed(&mut self, value: i32, count: u32) {
        self.bits((value as u32 as u64) & ((1 << count) - 1), count);
    }

    /// rbsp_trailing_bits and then a finished NAL unit with emulation prevention bytes
    /// (7.3.1, 7.4.1).
    pub fn nal(mut self, ref_idc: u8, kind: u8) -> Vec<u8> {
        self.flag(true);
        self.align();
        raw_nal(ref_idc, kind, &self.bytes)
    }
}

/// A NAL unit around finished content.
pub fn raw_nal(ref_idc: u8, kind: u8, rbsp: &[u8]) -> Vec<u8> {
    let mut nal = vec![ref_idc << 5 | kind];
    let mut zeros = 0;
    for &byte in rbsp {
        if zeros >= 2 && byte <= 3 {
            nal.push(3);
            zeros = 0;
        }
        zeros = if byte == 0 { zeros + 1 } else { 0 };
        nal.push(byte);
    }
    // If the content ends with zero (cabac_zero_words) there must be a three last.
    if rbsp.last() == Some(&0) {
        nal.push(3);
    }
    nal
}

/// NAL units in a row as a byte stream (Annex B).
pub fn stream<'a>(nals: impl IntoIterator<Item = &'a Vec<u8>>) -> Vec<u8> {
    let mut out = Vec::new();
    for nal in nals {
        out.extend([0, 0, 0, 1]);
        out.extend(nal);
    }
    out
}

/// A scaling list as it is in the stream.
#[derive(Debug, Clone, PartialEq)]
pub enum List {
    /// The flag is zero: the list is inherited according to table 7-2.
    Absent,
    /// The first delta_scale gives zero: the default list.
    Default,
    /// Values in zigzag. If they are fewer than the list the last one is repeated.
    Values(Vec<u8>),
}

fn scaling_lists(w: &mut Writer, lists: &[List], count: usize) {
    for i in 0..count {
        let size = if i < 6 { 16 } else { 64 };
        match lists.get(i).unwrap_or(&List::Absent) {
            List::Absent => w.flag(false),
            List::Default => {
                w.flag(true);
                w.se(-8);
            }
            List::Values(values) => {
                w.flag(true);
                assert!(!values.is_empty() && values.len() <= size && !values.contains(&0));
                let mut last = 8i32;
                for &value in values {
                    let delta = (i32::from(value) - last + 128).rem_euclid(256) - 128;
                    w.se(delta);
                    last = i32::from(value);
                }
                if values.len() < size {
                    w.se((-last + 128).rem_euclid(256) - 128);
                }
            }
        }
    }
}

fn high(profile_idc: u8) -> bool {
    matches!(profile_idc, 100 | 110 | 122 | 244 | 44 | 83 | 86 | 118 | 128 | 138 | 139 | 134 | 135)
}

/// seq_parameter_set_rbsp (7.3.2.1). `lists` is the scaling lists as
/// they are to be written, when `scaling_matrix_present` is set.
pub fn sps(s: &Sps, lists: &[List]) -> Vec<u8> {
    let mut w = Writer::default();
    w.bits(u64::from(s.profile_idc), 8);
    w.bits(u64::from(s.constraint_flags), 8);
    w.bits(u64::from(s.level_idc), 8);
    w.ue(u32::from(s.id));
    if high(s.profile_idc) {
        w.ue(u32::from(s.chroma_format_idc));
        if s.chroma_format_idc == 3 {
            w.flag(s.separate_colour_plane);
        }
        w.ue(u32::from(s.bit_depth_luma - 8));
        w.ue(u32::from(s.bit_depth_chroma - 8));
        w.flag(s.qpprime_y_zero_transform_bypass);
        w.flag(s.scaling_matrix_present);
        if s.scaling_matrix_present {
            scaling_lists(&mut w, lists, if s.chroma_format_idc != 3 { 8 } else { 12 });
        }
    }
    w.ue(u32::from(s.log2_max_frame_num - 4));
    w.ue(u32::from(s.pic_order_cnt_type));
    if s.pic_order_cnt_type == 0 {
        w.ue(u32::from(s.log2_max_pic_order_cnt_lsb - 4));
    } else if s.pic_order_cnt_type == 1 {
        w.flag(s.delta_pic_order_always_zero);
        w.se(s.offset_for_non_ref_pic);
        w.se(s.offset_for_top_to_bottom_field);
        w.ue(s.offset_for_ref_frame.len() as u32);
        for &offset in &s.offset_for_ref_frame {
            w.se(offset);
        }
    }
    w.ue(u32::from(s.max_num_ref_frames));
    w.flag(s.gaps_in_frame_num_value_allowed);
    w.ue(s.pic_width_in_mbs - 1);
    w.ue(s.pic_height_in_map_units - 1);
    w.flag(s.frame_mbs_only);
    if !s.frame_mbs_only {
        w.flag(s.mb_adaptive_frame_field);
    }
    w.flag(s.direct_8x8_inference);
    w.flag(s.frame_cropping);
    if s.frame_cropping {
        for edge in s.crop {
            w.ue(edge);
        }
    }
    w.flag(s.vui.is_some());
    if let Some(v) = &s.vui {
        vui(&mut w, v);
    }
    w.nal(3, 7)
}

/// vui_parameters (E.1.1).
fn vui(w: &mut Writer, v: &Vui) {
    w.flag(v.aspect_ratio_info_present);
    if v.aspect_ratio_info_present {
        w.bits(u64::from(v.aspect_ratio_idc), 8);
        if v.aspect_ratio_idc == 255 {
            w.bits(u64::from(v.sar.0), 16);
            w.bits(u64::from(v.sar.1), 16);
        }
    }
    w.flag(v.overscan_appropriate.is_some());
    if let Some(appropriate) = v.overscan_appropriate {
        w.flag(appropriate);
    }
    w.flag(v.video_signal_type_present);
    if v.video_signal_type_present {
        w.bits(u64::from(v.video_format), 3);
        w.flag(v.full_range);
        w.flag(v.colour_description_present);
        if v.colour_description_present {
            w.bits(u64::from(v.colour_primaries), 8);
            w.bits(u64::from(v.transfer_characteristics), 8);
            w.bits(u64::from(v.matrix_coefficients), 8);
        }
    }
    w.flag(v.chroma_loc.is_some());
    if let Some((top, bottom)) = v.chroma_loc {
        w.ue(u32::from(top));
        w.ue(u32::from(bottom));
    }
    w.flag(v.timing.is_some());
    if let Some(timing) = v.timing {
        w.bits(u64::from(timing.num_units_in_tick), 32);
        w.bits(u64::from(timing.time_scale), 32);
        w.flag(timing.fixed_frame_rate);
    }
    for hrd in [&v.nal_hrd, &v.vcl_hrd] {
        w.flag(hrd.is_some());
        if let Some(hrd) = hrd {
            hrd_parameters(w, hrd);
        }
    }
    if v.nal_hrd.is_some() || v.vcl_hrd.is_some() {
        w.flag(v.low_delay_hrd);
    }
    w.flag(v.pic_struct_present);
    w.flag(v.restriction.is_some());
    if let Some(r) = v.restriction {
        w.flag(r.motion_vectors_over_pic_boundaries);
        w.ue(u32::from(r.max_bytes_per_pic_denom));
        w.ue(u32::from(r.max_bits_per_mb_denom));
        w.ue(u32::from(r.log2_max_mv_length_horizontal));
        w.ue(u32::from(r.log2_max_mv_length_vertical));
        w.ue(r.max_num_reorder_frames);
        w.ue(r.max_dec_frame_buffering);
    }
}

/// hrd_parameters (E.1.2).
fn hrd_parameters(w: &mut Writer, hrd: &Hrd) {
    w.ue(hrd.cpb.len() as u32 - 1);
    w.bits(u64::from(hrd.bit_rate_scale), 4);
    w.bits(u64::from(hrd.cpb_size_scale), 4);
    for &(bit_rate, cpb_size, cbr) in &hrd.cpb {
        w.ue(bit_rate);
        w.ue(cpb_size);
        w.flag(cbr);
    }
    w.bits(u64::from(hrd.initial_cpb_removal_delay_length - 1), 5);
    w.bits(u64::from(hrd.cpb_removal_delay_length - 1), 5);
    w.bits(u64::from(hrd.dpb_output_delay_length - 1), 5);
    w.bits(u64::from(hrd.time_offset_length), 5);
}

/// pic_parameter_set_rbsp (7.3.2.2). With `extension` the part that came
/// with the High profiles is written too.
pub fn pps(p: &Pps, s: &Sps, lists: &[List], extension: bool) -> Vec<u8> {
    let mut w = Writer::default();
    w.ue(u32::from(p.id));
    w.ue(u32::from(p.sps_id));
    w.flag(p.entropy_coding_mode);
    w.flag(p.bottom_field_pic_order_in_frame_present);
    w.ue(p.slice_groups.as_ref().map_or(0, |g| u32::from(g.num_slice_groups) - 1));
    if let Some(g) = &p.slice_groups {
        let groups = u32::from(g.num_slice_groups);
        w.ue(u32::from(g.map_type));
        match g.map_type {
            0 => g.run_length_minus1.iter().for_each(|&run| w.ue(run)),
            2 => {
                for (&top_left, &bottom_right) in g.top_left.iter().zip(&g.bottom_right) {
                    w.ue(top_left);
                    w.ue(bottom_right);
                }
            }
            3..=5 => {
                w.flag(g.change_direction);
                w.ue(g.change_rate_minus1);
            }
            6 => {
                w.ue(g.slice_group_id.len() as u32 - 1);
                // Ceil( Log2( num_slice_groups_minus1 + 1 ) ) bits.
                let width = (0..4).find(|&n| 1 << n >= groups).unwrap();
                g.slice_group_id.iter().for_each(|&id| w.bits(u64::from(id), width));
            }
            _ => {}
        }
    }
    w.ue(u32::from(p.num_ref_idx_default_active[0]) - 1);
    w.ue(u32::from(p.num_ref_idx_default_active[1]) - 1);
    w.flag(p.weighted_pred);
    w.bits(u64::from(p.weighted_bipred_idc), 2);
    w.se(i32::from(p.pic_init_qp_minus26));
    w.se(i32::from(p.pic_init_qs_minus26));
    w.se(i32::from(p.chroma_qp_index_offset));
    w.flag(p.deblocking_filter_control_present);
    w.flag(p.constrained_intra_pred);
    w.flag(p.redundant_pic_cnt_present);
    if extension {
        w.flag(p.transform_8x8_mode);
        w.flag(p.scaling_matrix_present);
        if p.scaling_matrix_present {
            let eights = if s.chroma_format_idc != 3 { 2 } else { 6 };
            scaling_lists(&mut w, lists, 6 + if p.transform_8x8_mode { eights } else { 0 });
        }
        w.se(i32::from(p.second_chroma_qp_index_offset));
    }
    w.nal(3, 8)
}

/// slice_header (7.3.3).
pub fn slice_header(w: &mut Writer, h: &SliceHeader, s: &Sps, p: &Pps) {
    w.ue(h.first_mb_in_slice);
    w.ue(u32::from(h.slice_type_raw));
    w.ue(u32::from(h.pps_id));
    if s.separate_colour_plane {
        w.bits(u64::from(h.colour_plane_id), 2);
    }
    w.bits(u64::from(h.frame_num), u32::from(s.log2_max_frame_num));
    if !s.frame_mbs_only {
        w.flag(h.field_pic);
        if h.field_pic {
            w.flag(h.bottom_field);
        }
    }
    if h.idr {
        w.ue(h.idr_pic_id);
    }
    if s.pic_order_cnt_type == 0 {
        w.bits(u64::from(h.pic_order_cnt_lsb), u32::from(s.log2_max_pic_order_cnt_lsb));
        if p.bottom_field_pic_order_in_frame_present && !h.field_pic {
            w.se(h.delta_pic_order_cnt_bottom);
        }
    }
    if s.pic_order_cnt_type == 1 && !s.delta_pic_order_always_zero {
        w.se(h.delta_pic_order_cnt[0]);
        if p.bottom_field_pic_order_in_frame_present && !h.field_pic {
            w.se(h.delta_pic_order_cnt[1]);
        }
    }
    if p.redundant_pic_cnt_present {
        w.ue(u32::from(h.redundant_pic_cnt));
    }
    let kind = h.slice_type_raw % 5;
    if kind == 1 {
        w.flag(h.direct_spatial_mv_pred);
    }
    if matches!(kind, 0 | 1 | 3) {
        w.flag(h.num_ref_idx_active_override);
        if h.num_ref_idx_active_override {
            w.ue(u32::from(h.num_ref_idx_active[0]) - 1);
            if kind == 1 {
                w.ue(u32::from(h.num_ref_idx_active[1]) - 1);
            }
        }
    }
    // ref_pic_list_modification (7.3.3.1)
    for list in 0..2 {
        if (list == 0 && kind != 2 && kind != 4) || (list == 1 && kind == 1) {
            let ops = &h.modifications[list];
            w.flag(!ops.is_empty());
            if !ops.is_empty() {
                for op in ops {
                    let (idc, value) = match *op {
                        Modification::Subtract(value) => (0, value),
                        Modification::Add(value) => (1, value),
                        Modification::LongTerm(value) => (2, value),
                    };
                    w.ue(idc);
                    w.ue(value);
                }
                w.ue(3);
            }
        }
    }
    if (p.weighted_pred && matches!(kind, 0 | 3)) || (p.weighted_bipred_idc == 1 && kind == 1) {
        // pred_weight_table (7.3.3.2)
        let table = h.weights.as_ref().expect("skivan ska ha vikter");
        let chroma = s.chroma_array_type() != 0;
        w.ue(u32::from(table.luma_log2_weight_denom));
        if chroma {
            w.ue(u32::from(table.chroma_log2_weight_denom));
        }
        let mut weights = |list: &[Weight]| {
            for weight in list {
                w.flag(weight.luma.is_some());
                if let Some((weight, offset)) = weight.luma {
                    w.se(i32::from(weight));
                    w.se(i32::from(offset));
                }
                if chroma {
                    w.flag(weight.chroma.is_some());
                    for (weight, offset) in weight.chroma.into_iter().flatten() {
                        w.se(i32::from(weight));
                        w.se(i32::from(offset));
                    }
                }
            }
        };
        weights(&table.l0);
        if kind == 1 {
            weights(&table.l1);
        }
    }
    if h.nal_ref_idc != 0 {
        // dec_ref_pic_marking (7.3.3.3)
        match &h.marking {
            Marking::Idr { no_output_of_prior_pics, long_term_reference } => {
                w.flag(*no_output_of_prior_pics);
                w.flag(*long_term_reference);
            }
            Marking::SlidingWindow => w.flag(false),
            Marking::Adaptive(ops) => {
                w.flag(true);
                for op in ops {
                    match *op {
                        Mmco::ForgetShort(difference) => [1, difference].map(|v| w.ue(v)),
                        Mmco::ForgetLong(number) => [2, number].map(|v| w.ue(v)),
                        Mmco::ShortToLong(difference, idx) => {
                            w.ue(3);
                            [difference, idx].map(|v| w.ue(v))
                        }
                        Mmco::MaxLongIndex(count) => [4, count].map(|v| w.ue(v)),
                        Mmco::Reset => [w.ue(5), ()],
                        Mmco::CurrentToLong(idx) => [6, idx].map(|v| w.ue(v)),
                    };
                }
                w.ue(0);
            }
            Marking::None => panic!("en referensbild ska ha en märkning"),
        }
    }
    if p.entropy_coding_mode && kind != 2 && kind != 4 {
        w.ue(u32::from(h.cabac_init_idc));
    }
    w.se(i32::from(h.slice_qp_delta));
    if matches!(kind, 3 | 4) {
        if kind == 3 {
            w.flag(h.sp_for_switch);
        }
        w.se(i32::from(h.slice_qs_delta));
    }
    if p.deblocking_filter_control_present {
        w.ue(u32::from(h.disable_deblocking_filter_idc));
        if h.disable_deblocking_filter_idc != 1 {
            w.se(i32::from(h.slice_alpha_c0_offset_div2));
            w.se(i32::from(h.slice_beta_offset_div2));
        }
    }
    if let Some(g) = p.slice_groups.as_ref().filter(|g| (3..=5).contains(&g.map_type)) {
        // Ceil( Log2( PicSizeInMapUnits ÷ SliceGroupChangeRate + 1 ) ) bits (7-35).
        let units = u64::from(s.pic_width_in_mbs * s.pic_height_in_map_units);
        let steps = units.div_ceil(u64::from(g.change_rate_minus1) + 1) + 1;
        let width = (0..40).find(|&n| 1u64 << n >= steps).unwrap();
        w.bits(u64::from(h.slice_group_change_cycle), width);
    }
}

/// A macroblock in a test, coded with CAVLC (7.3.5).
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Mb {
    /// I_PCM with the same value in all luma samples and gray in the chroma.
    Pcm(u8),
    /// A 16x16 block fetched from list 0 or 1, without residual: place in
    /// the list and motion in whole pixels.
    Copy { list: usize, ref_idx: u32, x: i32, y: i32 },
}

/// A slice with a single macroblock. The motion is written as it is, since
/// the block has no neighbors in its slice to predict from.
pub fn slice(h: &SliceHeader, s: &Sps, p: &Pps, mb: Mb) -> Vec<u8> {
    assert!(!p.entropy_coding_mode && (s.chroma_format_idc == 1 || s.separate_colour_plane) && s.bit_depth_luma == 8);
    let mut w = Writer::default();
    slice_header(&mut w, h, s, p);
    if !h.slice_type.intra() {
        w.ue(0); // mb_skip_run
    }
    match mb {
        Mb::Pcm(value) => {
            // mb_type I_PCM is 25 among the I types, which in P slices
            // come after 5 others and in B slices after 23 (7.4.5).
            w.ue(match h.slice_type {
                SliceType::I => 25,
                SliceType::P => 30,
                SliceType::B => 48,
                _ => unimplemented!(),
            });
            w.align();
            w.bytes(&[value; 256]);
            w.bytes(&[128; 128]);
        }
        Mb::Copy { list, ref_idx, x, y } => {
            // P_L0_16x16 is 0 in P slices; B_L0_16x16 and B_L1_16x16 are
            // 1 and 2 in B slices (tables 7-13 and 7-14).
            w.ue(match (h.slice_type, list) {
                (SliceType::P, 0) => 0,
                (SliceType::B, 0) => 1,
                (SliceType::B, 1) => 2,
                _ => unimplemented!(),
            });
            let most = u32::from(h.num_ref_idx_active[list]) - 1;
            if most > 0 {
                w.te(ref_idx, most);
            }
            // mvd in quarter pixels.
            w.se(4 * x);
            w.se(4 * y);
            w.ue(0); // coded_block_pattern 0 for inter (table 9-4)
        }
    }
    w.nal(h.nal_ref_idc, if h.idr { 5 } else { 1 })
}

/// An SEI unit with these messages: type and content (7.3.2.3).
pub fn sei(messages: &[(u32, Vec<u8>)]) -> Vec<u8> {
    let mut w = Writer::default();
    for (kind, payload) in messages {
        for mut number in [*kind, payload.len() as u32] {
            while number >= 255 {
                w.bits(0xff, 8);
                number -= 255;
            }
            w.bits(u64::from(number), 8);
        }
        w.bytes(payload);
    }
    w.nal(0, 6)
}

/// Pads an SEI message to whole bytes (7.3.2.3.1).
fn payload(mut w: Writer) -> Vec<u8> {
    if !w.aligned() {
        w.flag(true);
        w.align();
    }
    w.bytes
}

/// recovery_point (D.1.8), message 6.
pub fn recovery_point(point: &RecoveryPoint) -> (u32, Vec<u8>) {
    let mut w = Writer::default();
    w.ue(point.recovery_frame_cnt);
    w.flag(point.exact_match);
    w.flag(point.broken_link);
    w.bits(u64::from(point.changing_slice_group_idc), 2);
    (6, payload(w))
}

/// pic_timing (D.1.3), message 1.
pub fn pic_timing(timing: &PicTiming, s: &Sps) -> (u32, Vec<u8>) {
    let mut w = Writer::default();
    let vui = s.vui.as_ref().expect("pic_timing behöver VUI");
    let hrd = vui.nal_hrd.as_ref().or(vui.vcl_hrd.as_ref());
    if let Some(hrd) = hrd {
        let (removal, output) = timing.delays.unwrap();
        w.bits(u64::from(removal), u32::from(hrd.cpb_removal_delay_length));
        w.bits(u64::from(output), u32::from(hrd.dpb_output_delay_length));
    }
    if vui.pic_struct_present {
        let pic_struct = timing.pic_struct.unwrap();
        w.bits(u64::from(pic_struct), 4);
        // NumClockTS (table D-1).
        let count = [1, 1, 1, 2, 2, 3, 3, 2, 3][usize::from(pic_struct)];
        for clock in &timing.clock[..count] {
            w.flag(clock.is_some());
            if let Some(clock) = clock {
                clock_timestamp(&mut w, clock, hrd.map_or(24, |h| u32::from(h.time_offset_length)));
            }
        }
    }
    (1, payload(w))
}

fn clock_timestamp(w: &mut Writer, c: &ClockTimestamp, offset_length: u32) {
    w.bits(u64::from(c.ct_type), 2);
    w.flag(c.nuit_field_based);
    w.bits(u64::from(c.counting_type), 5);
    w.flag(c.full_timestamp);
    w.flag(c.discontinuity);
    w.flag(c.cnt_dropped);
    w.bits(u64::from(c.n_frames), 8);
    if c.full_timestamp {
        w.bits(u64::from(c.seconds.unwrap()), 6);
        w.bits(u64::from(c.minutes.unwrap()), 6);
        w.bits(u64::from(c.hours.unwrap()), 5);
    } else {
        w.flag(c.seconds.is_some());
        if let Some(seconds) = c.seconds {
            w.bits(u64::from(seconds), 6);
            w.flag(c.minutes.is_some());
            if let Some(minutes) = c.minutes {
                w.bits(u64::from(minutes), 6);
                w.flag(c.hours.is_some());
                if let Some(hours) = c.hours {
                    w.bits(u64::from(hours), 5);
                }
            }
        }
    }
    if offset_length > 0 {
        w.signed(c.time_offset, offset_length);
    }
}

/// Delimiter between access units (7.3.2.4), with primary_pic_type 7.
pub fn delimiter() -> Vec<u8> {
    vec![9, 0xf0]
}

/// End of the sequence (7.3.2.5).
pub fn end_of_sequence() -> Vec<u8> {
    vec![10]
}
