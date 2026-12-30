//! Random parameters, SEI and slice headers. What we read must be what
//! was written, and what FFmpeg reads. This tests what libx264
//! never writes: slice groups, all parts of VUI, clock timestamps and more.
use crate::probe;
use crate::tools::{self, Random};
use crate::writer::{self, List, Writer};
use crate::x264;
use dopeplayer::video::h264::pps::SliceGroups;
use dopeplayer::video::h264::sei::{ClockTimestamp, PicTiming, RecoveryPoint};
use dopeplayer::video::h264::slice::{Marking, Mmco, Modification, SliceHeader, SliceType, Weight, WeightTable};
use dopeplayer::video::h264::sps::{Hrd, Restriction, ScalingLists, Sps, Timing, Vui};
use dopeplayer::video::h264::Pps;
use std::collections::HashSet;

/// A signed number: mostly small, sometimes anything that fits.
fn signed(r: &mut Random) -> i32 {
    let most = if r.flag() { 70 } else { i64::from(i32::MAX) };
    r.range(-most, most) as i32
}

/// A number that can be written as ue(v): mostly small.
fn unsigned(r: &mut Random) -> u32 {
    if r.flag() { r.below(1000) as u32 } else { r.range(0, i64::from(u32::MAX) - 1) as u32 }
}

fn lists(r: &mut Random, count: usize) -> Vec<List> {
    let list = |i: usize, r: &mut Random| match r.below(5) {
        0 | 1 => List::Absent,
        2 => List::Default,
        _ => List::Values((0..1 + r.below(if i < 6 { 16 } else { 64 })).map(|_| 1 + r.below(255) as u8).collect()),
    };
    (0..count).map(|i| list(i, r)).collect()
}

fn hrd(r: &mut Random) -> Hrd {
    Hrd {
        bit_rate_scale: r.below(16) as u8,
        cpb_size_scale: r.below(16) as u8,
        cpb: (0..[1, 1, 2, 32][r.below(4)]).map(|_| (unsigned(r), unsigned(r), r.flag())).collect(),
        initial_cpb_removal_delay_length: 1 + r.below(32) as u8,
        cpb_removal_delay_length: 1 + r.below(32) as u8,
        dpb_output_delay_length: 1 + r.below(32) as u8,
        time_offset_length: r.below(32) as u8,
    }
}

fn vui(r: &mut Random) -> Vui {
    let aspect_ratio_info_present = r.flag();
    let aspect_ratio_idc = if aspect_ratio_info_present { [0, 1, 4, 16, 17, 200, 255, 255][r.below(8)] } else { 0 };
    let video_signal_type_present = r.flag();
    let colour_description_present = video_signal_type_present && r.flag();
    let colour = |r: &mut Random| if colour_description_present { r.below(256) as u8 } else { 2 };
    let buffering = r.below(17) as u32;
    let restriction = Restriction {
        motion_vectors_over_pic_boundaries: r.flag(),
        max_bytes_per_pic_denom: r.below(17) as u8,
        max_bits_per_mb_denom: r.below(17) as u8,
        log2_max_mv_length_horizontal: r.below(17) as u8,
        log2_max_mv_length_vertical: r.below(17) as u8,
        max_num_reorder_frames: r.below(buffering as usize + 1) as u32,
        max_dec_frame_buffering: buffering,
    };
    let (nal_hrd, vcl_hrd) = (r.flag().then(|| hrd(r)), r.flag().then(|| hrd(r)));
    Vui {
        aspect_ratio_info_present,
        aspect_ratio_idc,
        // The values of the table are filled in from what we read.
        sar: if aspect_ratio_idc == 255 { (r.below(65536) as u16, r.below(65536) as u16) } else { (0, 0) },
        overscan_appropriate: r.flag().then(|| r.flag()),
        video_signal_type_present,
        video_format: if video_signal_type_present { r.below(8) as u8 } else { 5 },
        full_range: video_signal_type_present && r.flag(),
        colour_description_present,
        colour_primaries: colour(r),
        transfer_characteristics: colour(r),
        matrix_coefficients: colour(r),
        chroma_loc: r.flag().then(|| (r.below(6) as u8, r.below(6) as u8)),
        timing: r.flag().then(|| {
            let (num_units_in_tick, time_scale) = (1 + unsigned(r), 1 + unsigned(r));
            Timing { num_units_in_tick, time_scale, fixed_frame_rate: r.flag() }
        }),
        low_delay_hrd: (nal_hrd.is_some() || vcl_hrd.is_some()) && r.flag(),
        nal_hrd,
        vcl_hrd,
        pic_struct_present: r.flag(),
        restriction: r.flag().then_some(restriction),
    }
}

pub fn sps(r: &mut Random) -> (Sps, Vec<List>) {
    let profile_idc = [66, 77, 88, 100, 110, 122, 244][r.below(7)];
    let high = profile_idc >= 100;
    let chroma_format_idc = if high { r.below(4) as u8 } else { 1 };
    let frame_mbs_only = r.flag();
    let pic_order_cnt_type = r.below(3) as u8;
    let scaling_matrix_present = high && r.flag();
    let lists = if scaling_matrix_present { lists(r, if chroma_format_idc == 3 { 12 } else { 8 }) } else { Vec::new() };
    let cycle = if pic_order_cnt_type == 1 { [0, 1, 2, 7, 255][r.below(5)] } else { 0 };
    let frame_cropping = r.flag();
    let sps = Sps {
        raw: Default::default(),
        profile_idc,
        constraint_flags: (r.below(64) as u8) << 2,
        level_idc: [10, 11, 13, 21, 30, 31, 40, 42, 51, 52][r.below(10)],
        id: [0, 0, 1, 7, 31][r.below(5)],
        chroma_format_idc,
        separate_colour_plane: chroma_format_idc == 3 && r.flag(),
        bit_depth_luma: if high { 8 + r.below(7) as u8 } else { 8 },
        bit_depth_chroma: if high { 8 + r.below(7) as u8 } else { 8 },
        qpprime_y_zero_transform_bypass: high && r.flag(),
        scaling_matrix_present,
        // Filled in from what we read; the lists are compared with FFmpeg.
        scaling: ScalingLists::FLAT,
        log2_max_frame_num: 4 + r.below(13) as u8,
        pic_order_cnt_type,
        log2_max_pic_order_cnt_lsb: if pic_order_cnt_type == 0 { 4 + r.below(13) as u8 } else { 4 },
        delta_pic_order_always_zero: pic_order_cnt_type == 1 && r.flag(),
        offset_for_non_ref_pic: if pic_order_cnt_type == 1 { signed(r) } else { 0 },
        offset_for_top_to_bottom_field: if pic_order_cnt_type == 1 { signed(r) } else { 0 },
        offset_for_ref_frame: (0..cycle).map(|_| signed(r)).collect(),
        max_num_ref_frames: r.below(17) as u8,
        gaps_in_frame_num_value_allowed: r.flag(),
        pic_width_in_mbs: 1 + r.below(12) as u32,
        pic_height_in_map_units: 1 + r.below(8) as u32,
        frame_mbs_only,
        mb_adaptive_frame_field: !frame_mbs_only && r.flag(),
        // Must be set when fields can occur (7.4.2.1.1).
        direct_8x8_inference: !frame_mbs_only || r.flag(),
        frame_cropping,
        crop: if frame_cropping { [r.below(4), r.below(4), r.below(2), r.below(2)].map(|edge| edge as u32) } else { [0; 4] },
        vui: r.flag().then(|| vui(r)),
    };
    (sps, lists)
}

fn slice_groups(r: &mut Random, sps: &Sps) -> SliceGroups {
    let (width, height) = (sps.pic_width_in_mbs, sps.pic_height_in_map_units);
    let units = (width * height) as usize;
    let map_type = r.below(7) as u8;
    let groups = if (3..=5).contains(&map_type) { 2 } else { 2 + r.below(7) };
    let mut sg = SliceGroups { num_slice_groups: groups as u8, map_type, ..Default::default() };
    match map_type {
        0 => sg.run_length_minus1 = (0..groups).map(|_| r.below(units) as u32).collect(),
        2 => {
            for _ in 0..groups - 1 {
                let corner = |r: &mut Random, size: u32| -> (u32, u32) {
                    let first = r.below(size as usize) as u32;
                    (first, first + r.below((size - first) as usize) as u32)
                };
                let ((left, right), (top, bottom)) = (corner(r, width), corner(r, height));
                sg.top_left.push(top * width + left);
                sg.bottom_right.push(bottom * width + right);
            }
        }
        3..=5 => {
            sg.change_direction = r.flag();
            sg.change_rate_minus1 = r.below(units) as u32;
        }
        6 => sg.slice_group_id = (0..units).map(|_| r.below(groups) as u8).collect(),
        _ => {}
    }
    sg
}

/// A PPS for the sequence, how its lists are to be written, and whether the part that came
/// with the High profiles is to be written.
pub fn pps(r: &mut Random, sps: &Sps) -> (Pps, Vec<List>, bool) {
    let extension = r.flag();
    let transform_8x8_mode = extension && r.flag();
    let scaling_matrix_present = extension && r.flag();
    let eights = if sps.chroma_format_idc == 3 { 6 } else { 2 };
    let count = 6 + if transform_8x8_mode { eights } else { 0 };
    let chroma_qp_index_offset = r.range(-12, 12) as i8;
    let pps = Pps {
        raw: Default::default(),
        id: [0, 1, 2, 100, 255][r.below(5)],
        sps_id: sps.id,
        entropy_coding_mode: r.flag(),
        bottom_field_pic_order_in_frame_present: r.flag(),
        slice_groups: (r.below(4) == 0).then(|| slice_groups(r, sps)),
        num_ref_idx_default_active: [1 + r.below(32) as u8, 1 + r.below(32) as u8],
        weighted_pred: r.flag(),
        weighted_bipred_idc: r.below(3) as u8,
        pic_init_qp_minus26: r.range(-26 - 6 * (i64::from(sps.bit_depth_luma) - 8), 25) as i8,
        pic_init_qs_minus26: r.range(-26, 25) as i8,
        chroma_qp_index_offset,
        deblocking_filter_control_present: r.flag(),
        constrained_intra_pred: r.flag(),
        redundant_pic_cnt_present: r.flag(),
        transform_8x8_mode,
        scaling_matrix_present,
        scaling: ScalingLists::FLAT,
        second_chroma_qp_index_offset: if extension { r.range(-12, 12) as i8 } else { chroma_qp_index_offset },
    };
    let lists = if scaling_matrix_present { lists(r, count) } else { Vec::new() };
    (pps, lists, extension)
}

fn weights(r: &mut Random, count: u8, chroma: bool) -> Vec<Weight> {
    let pair = |r: &mut Random| (r.range(-128, 127) as i8, r.range(-128, 127) as i8);
    let weight = |r: &mut Random| {
        let luma = r.flag().then(|| pair(r));
        Weight { luma, chroma: (chroma && r.flag()).then(|| [pair(r), pair(r)]) }
    };
    (0..count).map(|_| weight(r)).collect()
}

/// A picture number to point to: mostly close, sometimes any at all.
fn near(r: &mut Random, limit: u32) -> u32 {
    let reach = if r.below(4) > 0 { limit.min(6) } else { limit };
    r.below(reach as usize) as u32
}

fn marking(r: &mut Random, sps: &Sps, max_pic_num: u32) -> Marking {
    if r.flag() {
        return Marking::SlidingWindow;
    }
    // Without references there are no long-term indices to give (FFmpeg requires it).
    let refs = usize::from(sps.max_num_ref_frames);
    let kinds: &[u8] = if refs == 0 { &[1, 4, 5] } else { &[1, 1, 1, 2, 2, 3, 3, 3, 4, 6, 6, 5] };
    let op = |r: &mut Random| match kinds[r.below(kinds.len())] {
        1 => Mmco::ForgetShort(near(r, max_pic_num)),
        2 => Mmco::ForgetLong(r.below(refs) as u32),
        3 => Mmco::ShortToLong(near(r, max_pic_num), r.below(refs) as u32),
        4 => Mmco::MaxLongIndex(r.below(refs + 1) as u32),
        5 => Mmco::Reset,
        _ => Mmco::CurrentToLong(r.below(refs) as u32),
    };
    Marking::Adaptive((0..r.below(5)).map(|_| op(r)).collect())
}

/// What the stream may want to decide in a header. The rest is random.
#[derive(Debug, Clone, Copy, Default)]
pub struct Fixed {
    pub idr: bool,
    pub reference: Option<bool>,
    pub frame_num: Option<u32>,
    /// A frame (`Some(None)`) or a field, the bottom one if true.
    pub field: Option<Option<bool>>,
    pub pic_order_cnt_lsb: Option<u32>,
}

/// A slice header that the syntax allows, whatever it would mean.
pub fn header(r: &mut Random, sps: &Sps, pps: &Pps, fixed: Fixed) -> SliceHeader {
    let idr = fixed.idr;
    // SP and SI are uncommon, and an IDR picture has only I and SI.
    let slice_type_raw = match (idr, r.below(10)) {
        (true, 0) => 4,
        (true, n) => [2, 7][n % 2],
        (false, 0) => [3, 4, 8, 9][r.below(4)],
        (false, n) => [0, 1, 2, 5, 6, 7][n % 6],
    };
    let slice_type = [SliceType::P, SliceType::B, SliceType::I, SliceType::Sp, SliceType::Si][usize::from(slice_type_raw % 5)];
    let (inter, two) = (!slice_type.intra(), slice_type == SliceType::B);
    let reference = idr || fixed.reference.unwrap_or_else(|| r.below(3) > 0);
    let nal_ref_idc = if reference { 1 + r.below(3) as u8 } else { 0 };
    let field = fixed.field.unwrap_or_else(|| (!sps.frame_mbs_only && r.flag()).then(|| r.flag()));
    let field_pic = field.is_some();
    let max_pic_num = sps.max_frame_num() << u32::from(field_pic);
    let bottom_delta = pps.bottom_field_pic_order_in_frame_present && !field_pic;
    let poc = sps.pic_order_cnt_type;
    // Lists longer than the picture type allows must be shortened by the slice itself.
    let longest = if field_pic { 32 } else { 16 };
    let defaults = pps.num_ref_idx_default_active;
    let fits = defaults[0] <= longest && (!two || defaults[1] <= longest);
    let num_ref_idx_active_override = inter && (r.flag() || !fits);
    let mut active = |list: usize| {
        if num_ref_idx_active_override { 1 + r.below(usize::from(longest)) as u8 } else { defaults[list] }
    };
    let num_ref_idx_active = [if inter { active(0) } else { 0 }, if two { active(1) } else { 0 }];
    let refs = usize::from(sps.max_num_ref_frames);
    let mut modifications = [Vec::new(), Vec::new()];
    for list in 0..usize::from(inter) + usize::from(two) {
        if r.flag() {
            let op = |r: &mut Random| match r.below(if refs == 0 { 2 } else { 3 }) {
                0 => Modification::Subtract(near(r, max_pic_num)),
                1 => Modification::Add(near(r, max_pic_num)),
                _ => Modification::LongTerm(r.below(refs) as u32),
            };
            modifications[list] = (0..1 + r.below(usize::from(num_ref_idx_active[list]).min(5))).map(|_| op(r)).collect();
        }
    }
    let chroma = sps.chroma_array_type() != 0;
    let one = pps.weighted_pred && matches!(slice_type, SliceType::P | SliceType::Sp);
    let weighted = one || (pps.weighted_bipred_idc == 1 && two);
    let table = |r: &mut Random| WeightTable {
        luma_log2_weight_denom: r.below(8) as u8,
        chroma_log2_weight_denom: if chroma { r.below(8) as u8 } else { 0 },
        l0: weights(r, num_ref_idx_active[0], chroma),
        l1: weights(r, num_ref_idx_active[1], chroma),
    };
    let depth = 6 * (i64::from(sps.bit_depth_luma) - 8);
    let disable_deblocking_filter_idc = if pps.deblocking_filter_control_present { r.below(3) as u8 } else { 0 };
    let filtered = pps.deblocking_filter_control_present && disable_deblocking_filter_idc != 1;
    let offset = |r: &mut Random| if filtered { r.range(-6, 6) as i8 } else { 0 };
    let cycles = pps.slice_groups.as_ref().filter(|g| (3..=5).contains(&g.map_type)).map(|g| {
        (sps.pic_width_in_mbs * sps.pic_height_in_map_units).div_ceil(g.change_rate_minus1 + 1)
    });
    let lsb = |r: &mut Random| fixed.pic_order_cnt_lsb.unwrap_or_else(|| r.below(1 << sps.log2_max_pic_order_cnt_lsb) as u32);
    SliceHeader {
        nal_ref_idc,
        idr,
        first_mb_in_slice: 0,
        slice_type,
        slice_type_raw,
        pps_id: pps.id,
        colour_plane_id: if sps.separate_colour_plane { r.below(3) as u8 } else { 0 },
        frame_num: if idr { 0 } else { fixed.frame_num.unwrap_or_else(|| r.below(sps.max_frame_num() as usize) as u32) },
        field_pic,
        bottom_field: field == Some(true),
        idr_pic_id: if idr { r.below(65536) as u32 } else { 0 },
        pic_order_cnt_lsb: if poc == 0 { lsb(r) } else { 0 },
        delta_pic_order_cnt_bottom: if poc == 0 && bottom_delta { signed(r) } else { 0 },
        delta_pic_order_cnt: match (poc == 1 && !sps.delta_pic_order_always_zero, bottom_delta) {
            (true, true) => [signed(r), signed(r)],
            (true, false) => [signed(r), 0],
            _ => [0; 2],
        },
        redundant_pic_cnt: 0,
        direct_spatial_mv_pred: two && r.flag(),
        num_ref_idx_active_override,
        num_ref_idx_active,
        modifications,
        weights: weighted.then(|| table(r)),
        marking: match (nal_ref_idc, idr) {
            (0, _) => Marking::None,
            (_, true) => Marking::Idr { no_output_of_prior_pics: r.flag(), long_term_reference: r.flag() },
            _ => marking(r, sps, max_pic_num),
        },
        cabac_init_idc: if pps.entropy_coding_mode && inter { r.below(3) as u8 } else { 0 },
        slice_qp_delta: (r.range(-depth, 51) - 26 - i64::from(pps.pic_init_qp_minus26)) as i8,
        sp_for_switch: slice_type == SliceType::Sp && r.flag(),
        slice_qs_delta: match slice_type {
            SliceType::Sp | SliceType::Si => (r.range(0, 51) - 26 - i64::from(pps.pic_init_qs_minus26)) as i8,
            _ => 0,
        },
        disable_deblocking_filter_idc,
        slice_alpha_c0_offset_div2: offset(r),
        slice_beta_offset_div2: offset(r),
        slice_group_change_cycle: cycles.map_or(0, |most| r.below(most as usize + 1) as u32),
        header_bits: 0,
        header_escapes: 0,
    }
}

/// Headers for all the slices of the picture. What tells pictures apart
/// (7.4.1.2.4) is the same in them, the rest is randomized again for each slice.
pub fn headers(r: &mut Random, sps: &Sps, pps: &Pps, fixed: Fixed) -> Vec<SliceHeader> {
    let first = header(r, sps, pps, fixed);
    let mbs = sps.pic_width_in_mbs * sps.pic_height_in_map_units * if sps.frame_mbs_only || first.field_pic { 1 } else { 2 };
    let places = mbs / if first.mbaff(sps) { 2 } else { 1 };
    let fixed = Fixed {
        reference: Some(first.nal_ref_idc != 0),
        frame_num: Some(first.frame_num),
        field: Some(first.field_pic.then_some(first.bottom_field)),
        pic_order_cnt_lsb: Some(first.pic_order_cnt_lsb),
        ..fixed
    };
    let more = if places > 1 { [0, 0, 1, 1, 2, 5][r.below(6)] } else { 0 };
    let mut all = vec![first.clone()];
    for _ in 0..more {
        all.push(SliceHeader {
            first_mb_in_slice: 1 + r.below(places as usize - 1) as u32,
            idr_pic_id: first.idr_pic_id,
            delta_pic_order_cnt_bottom: first.delta_pic_order_cnt_bottom,
            delta_pic_order_cnt: first.delta_pic_order_cnt,
            ..header(r, sps, pps, fixed)
        });
    }
    all
}

/// The header and then a few bytes that stand in for the content of the slice.
pub fn slice(r: &mut Random, h: &SliceHeader, sps: &Sps, pps: &Pps) -> Vec<u8> {
    let mut w = Writer::default();
    writer::slice_header(&mut w, h, sps, pps);
    while pps.entropy_coding_mode && !w.aligned() {
        w.flag(true);
    }
    // FFmpeg wants something to follow the header.
    for _ in 0..1 + r.below(5) {
        w.bits(1 + r.below(255) as u64, 8);
    }
    w.nal(h.nal_ref_idc, if h.idr { 5 } else { 1 })
}

fn clock(r: &mut Random, offset_length: u32) -> ClockTimestamp {
    let full_timestamp = r.flag();
    let seconds = (full_timestamp || r.flag()).then(|| r.below(60) as u8);
    let minutes = (full_timestamp || (seconds.is_some() && r.flag())).then(|| r.below(60) as u8);
    let hours = (full_timestamp || (minutes.is_some() && r.flag())).then(|| r.below(24) as u8);
    let half = 1i64 << offset_length.max(1) - 1;
    ClockTimestamp {
        ct_type: r.below(3) as u8,
        nuit_field_based: r.flag(),
        counting_type: r.below(7) as u8,
        full_timestamp,
        discontinuity: r.flag(),
        cnt_dropped: r.flag(),
        n_frames: r.below(256) as u8,
        seconds,
        minutes,
        hours,
        time_offset: if offset_length > 0 { r.range(-half, half - 1) as i32 } else { 0 },
    }
}

/// pic_timing, if the sequence has anything to put in it.
fn timing(r: &mut Random, sps: &Sps) -> Option<PicTiming> {
    let vui = sps.vui.as_ref()?;
    let hrd = vui.hrd();
    if hrd.is_none() && !vui.pic_struct_present {
        return None;
    }
    let delay = |r: &mut Random, length: u8| (r.next() & ((1u64 << length) - 1)) as u32;
    let delays = hrd.map(|h| (delay(r, h.cpb_removal_delay_length), delay(r, h.dpb_output_delay_length)));
    let mut timing = PicTiming { delays, ..Default::default() };
    if vui.pic_struct_present {
        let pic_struct = r.below(9);
        timing.pic_struct = Some(pic_struct as u8);
        // NumClockTS (table D-1).
        let count = [1, 1, 1, 2, 2, 3, 3, 2, 3][pic_struct];
        for stamp in timing.clock.iter_mut().take(count) {
            *stamp = r.flag().then(|| clock(r, hrd.map_or(24, |h| u32::from(h.time_offset_length))));
        }
    }
    Some(timing)
}

/// A picture as it was written.
pub struct Written {
    pub sps: Sps,
    pub pps: Pps,
    pub recovery_point: Option<RecoveryPoint>,
    pub pic_timing: Option<PicTiming>,
    pub slices: Vec<SliceHeader>,
}

/// A stream with `groups` sequences: SPS, PPS, an IDR picture and a few
/// more pictures, all with random headers.
pub fn stream(r: &mut Random, groups: usize) -> (Vec<Vec<u8>>, Vec<Written>) {
    let (mut nals, mut written) = (Vec::new(), Vec::new());
    for _ in 0..groups {
        let (sps, sps_lists) = sps(r);
        let (pps, pps_lists, extension) = pps(r, &sps);
        nals.push(writer::sps(&sps, &sps_lists));
        nals.push(writer::pps(&pps, &sps, &pps_lists, extension));
        for picture in 0..1 + r.below(5) {
            let recovery_point = (r.below(4) == 0).then(|| RecoveryPoint {
                recovery_frame_cnt: if r.flag() { r.below(4) as u32 } else { r.below(65536) as u32 },
                exact_match: r.flag(),
                broken_link: r.flag(),
                changing_slice_group_idc: r.below(3) as u8,
            });
            // FFmpeg parses pic_timing against the sequence last used
            // by a slice: wait until after the IDR picture.
            let pic_timing = if picture > 0 && r.flag() { timing(r, &sps) } else { None };
            let timings = pic_timing.iter().map(|t| writer::pic_timing(t, &sps));
            let messages: Vec<_> = recovery_point.iter().map(writer::recovery_point).chain(timings).collect();
            if !messages.is_empty() {
                nals.push(writer::sei(&messages));
            }
            let slices = headers(r, &sps, &pps, Fixed { idr: picture == 0, ..Fixed::default() });
            for header in &slices {
                nals.push(slice(r, header, &sps, &pps));
            }
            written.push(Written { sps: sps.clone(), pps: pps.clone(), recovery_point, pic_timing, slices });
        }
    }
    (nals, written)
}

/// A stream where the pictures follow each other as in a real one: frame_num
/// counts up, fields come in pairs and the picture order goes forward. Everything
/// else is random.
pub fn sequence(r: &mut Random, pictures: usize) -> Vec<Vec<u8>> {
    let (sps, sps_lists) = sps(r);
    let (pps, pps_lists, extension) = pps(r, &sps);
    let mut nals = vec![writer::sps(&sps, &sps_lists), writer::pps(&pps, &sps, &pps_lists, extension)];
    let (max, lsb) = (sps.max_frame_num(), 1 << sps.log2_max_pic_order_cnt_lsb);
    let (mut frame_num, mut shown) = (0, 0);
    for picture in 0..pictures {
        let idr = picture == 0 || r.below(30) == 0;
        if idr {
            (frame_num, shown) = (0, 0);
        }
        let reference = idr || r.below(3) > 0;
        // A frame, a field pair or a lone field.
        let bottom = r.flag();
        let fields = match r.below(if sps.frame_mbs_only { 1 } else { 8 }) {
            0..=2 => vec![None],
            3..=6 => vec![Some(bottom), Some(!bottom)],
            _ => vec![Some(bottom)],
        };
        let pic_order_cnt_lsb = Some((2 * shown + r.below(6) as u32) % lsb);
        let mut reset = false;
        for (i, &field) in fields.iter().enumerate() {
            if r.below(6) == 0 {
                nals.push(writer::delimiter());
            }
            if r.below(10) == 0 {
                let (recovery_frame_cnt, exact_match, broken_link) = (r.below(3) as u32, r.flag(), r.below(8) == 0);
                let point = RecoveryPoint { recovery_frame_cnt, exact_match, broken_link, changing_slice_group_idc: 0 };
                nals.push(writer::sei(&[writer::recovery_point(&point)]));
            }
            let fixed = Fixed {
                idr: idr && i == 0,
                reference: Some(reference),
                frame_num: Some(frame_num),
                field: Some(field),
                pic_order_cnt_lsb,
            };
            for mut header in headers(r, &sps, &pps, fixed) {
                reset |= matches!(&header.marking, Marking::Adaptive(ops) if ops.contains(&Mmco::Reset));
                nals.push(slice(r, &header, &sps, &pps));
                // Sometimes an extra copy of the slice (redundant picture).
                if pps.redundant_pic_cnt_present && r.below(8) == 0 {
                    header.redundant_pic_cnt = 1 + r.below(3) as u8;
                    nals.push(slice(r, &header, &sps, &pps));
                }
            }
        }
        // After a reset (MMCO 5) everything is counted from zero again.
        if reset {
            (frame_num, shown) = (0, 0);
        }
        frame_num = (frame_num + u32::from(reference)) % max;
        shown += 1;
    }
    nals
}

#[test]
fn slumpade_huvuden() {
    let mut r = Random(0x2545f4914f6cdd1d);
    let mut checked = x264::Checked::default();
    let mut all = Vec::new();
    for _ in 0..8 {
        let (nals, written) = stream(&mut r, 120);
        let bytes = writer::stream(&nals);
        let output = probe::decode(&bytes);
        // What we read is what was written.
        let pictures = output.pictures();
        assert_eq!(pictures.len(), written.len());
        for (n, (read, written)) in pictures.iter().zip(&written).enumerate() {
            // Scaling lists and table values are computed when reading.
            let mut sps = written.sps.clone();
            sps.scaling = read.sps.scaling.clone();
            if let (Some(vui), Some(read)) = (&mut sps.vui, &read.sps.vui) {
                vui.sar = if vui.aspect_ratio_idc == 255 { vui.sar } else { read.sar };
            }
            assert_eq!(*read.sps, sps, "SPS, bild {n}");
            let pps = Pps { scaling: read.pps.scaling.clone(), ..written.pps.clone() };
            assert_eq!(*read.pps, pps, "PPS, bild {n}");
            assert_eq!((&read.recovery_point, &read.pic_timing), (&written.recovery_point, &written.pic_timing), "SEI, bild {n}");
            assert_eq!(read.slices.len(), written.slices.len(), "bild {n}");
            for (read, written) in read.slices.iter().zip(&written.slices) {
                let (header_bits, header_escapes) = (read.header.header_bits, read.header.header_escapes);
                let expected = SliceHeader { header_bits, header_escapes, ..written.clone() };
                assert_eq!(read.header, expected, "bild {n}");
            }
        }
        // And what FFmpeg reads.
        x264::headers(&output, &tools::trace(&bytes, "h264"), &mut checked);
        all.extend(written);
    }
    // What libx264 never writes must have been included.
    let count = |test: &dyn Fn(&Written) -> bool| all.iter().filter(|w| test(w)).count();
    let maps: HashSet<u8> = all.iter().filter_map(|w| w.pps.slice_groups.as_ref()).map(|g| g.map_type).collect();
    let kinds: HashSet<u8> = all.iter().flat_map(|w| &w.slices).map(|s| s.slice_type_raw).collect();
    let clocks = all.iter().filter_map(|w| w.pic_timing.as_ref()).flat_map(|t| t.clock.iter().flatten()).count();
    let hrd = count(&|w| w.sps.vui.as_ref().is_some_and(|v| v.hrd().is_some()));
    let weights = all.iter().flat_map(|w| &w.slices).filter(|s| s.weights.is_some()).count();
    eprintln!("slumpade huvuden: {checked:?}, {clocks} klockslag, {hrd} bilder med HRD, {weights} skivor med vikter");
    assert_eq!((checked.sps, checked.pps, maps.len(), kinds.len()), (960, 960, 7, 10));
    assert!(checked.slices > 5000 && checked.sei > 800 && clocks > 150 && hrd > 800 && weights > 1000);
    assert!(count(&|w| w.sps.scaling_matrix_present) > 300 && count(&|w| w.pps.scaling_matrix_present) > 300);
}
