//! AV1: sequence header, frame header, metadata and the header state of the
//! reference slots (sections 5.5, 5.8, 5.9, 7.8, 7.20 and 7.21 of the standard).
//!
//! The fields are named as in the standard, in lowercase. What the standard leaves
//! untouched when something is not read is zeroed here, unless the field says otherwise.

use std::sync::Arc;

use super::consts::*;
use super::obu::{BitReader, Error};
use super::tables::{REF_FRAME_LIST, REMAP_LR_TYPE, SEGMENTATION_FEATURE_BITS, SEGMENTATION_FEATURE_MAX, SEGMENTATION_FEATURE_SIGNED};
use super::types::FilmGrainParams;

/// The largest picture accepted (UpscaledWidth x FrameHeight).
pub const MAX_WIDTH: usize = 16384;
pub const MAX_HEIGHT: usize = 8704;

/// SCALABILITY_SS from the table in 6.7.5.
const SCALABILITY_SS: u32 = 14;

/// At most this many operating points (operating_points_cnt_minus_1 is five bits).
pub const MAX_OPERATING_POINTS: usize = 32;

const LAST: usize = LAST_FRAME as usize;

/// 5.5: sequence_header_obu() with color_config(), timing_info() and
/// decoder_model_info().
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SequenceHeader {
    pub seq_profile: u8,
    pub still_picture: bool,
    pub reduced_still_picture_header: bool,
    pub timing_info_present_flag: bool,
    /// Can be 0 in a broken stream: the requirement of greater than 0 is not checked.
    pub num_units_in_display_tick: u32,
    /// Can be 0 in a broken stream.
    pub time_scale: u32,
    pub equal_picture_interval: bool,
    pub num_ticks_per_picture_minus_1: u32,
    pub decoder_model_info_present_flag: bool,
    pub buffer_delay_length_minus_1: u8,
    pub num_units_in_decoding_tick: u32,
    pub buffer_removal_time_length_minus_1: u8,
    pub frame_presentation_time_length_minus_1: u8,
    pub initial_display_delay_present_flag: bool,
    pub operating_points_cnt_minus_1: u8,
    pub operating_point_idc: [u16; MAX_OPERATING_POINTS],
    pub seq_level_idx: [u8; MAX_OPERATING_POINTS],
    pub seq_tier: [u8; MAX_OPERATING_POINTS],
    pub decoder_model_present_for_this_op: [bool; MAX_OPERATING_POINTS],
    pub decoder_buffer_delay: [u32; MAX_OPERATING_POINTS],
    pub encoder_buffer_delay: [u32; MAX_OPERATING_POINTS],
    pub low_delay_mode_flag: [bool; MAX_OPERATING_POINTS],
    pub initial_display_delay_present_for_this_op: [bool; MAX_OPERATING_POINTS],
    /// BUFFER_POOL_MAX_SIZE - 1 where the value is not sent.
    pub initial_display_delay_minus_1: [u8; MAX_OPERATING_POINTS],
    /// operatingPoint: the chosen operating point.
    pub operating_point: usize,
    /// OperatingPointIdc: operating_point_idc for the chosen point.
    pub operating_point_idc_selected: u16,
    pub frame_width_bits_minus_1: u8,
    pub frame_height_bits_minus_1: u8,
    pub max_frame_width_minus_1: u32,
    pub max_frame_height_minus_1: u32,
    pub frame_id_numbers_present_flag: bool,
    pub delta_frame_id_length_minus_2: u8,
    pub additional_frame_id_length_minus_1: u8,
    pub use_128x128_superblock: bool,
    pub enable_filter_intra: bool,
    pub enable_intra_edge_filter: bool,
    pub enable_interintra_compound: bool,
    pub enable_masked_compound: bool,
    pub enable_warped_motion: bool,
    pub enable_dual_filter: bool,
    pub enable_order_hint: bool,
    pub enable_jnt_comp: bool,
    pub enable_ref_frame_mvs: bool,
    pub seq_choose_screen_content_tools: bool,
    /// 0, 1 or SELECT_SCREEN_CONTENT_TOOLS.
    pub seq_force_screen_content_tools: u8,
    pub seq_choose_integer_mv: bool,
    /// 0, 1 or SELECT_INTEGER_MV.
    pub seq_force_integer_mv: u8,
    pub order_hint_bits_minus_1: u8,
    /// OrderHintBits
    pub order_hint_bits: u8,
    pub enable_superres: bool,
    pub enable_cdef: bool,
    pub enable_restoration: bool,
    pub high_bitdepth: bool,
    pub twelve_bit: bool,
    /// BitDepth: 8, 10 or 12.
    pub bit_depth: u8,
    pub mono_chrome: bool,
    /// NumPlanes: 1 or 3.
    pub num_planes: usize,
    pub color_description_present_flag: bool,
    pub color_primaries: u8,
    pub transfer_characteristics: u8,
    pub matrix_coefficients: u8,
    /// True for the full range (full swing).
    pub color_range: bool,
    pub subsampling_x: u8,
    pub subsampling_y: u8,
    pub chroma_sample_position: u8,
    pub separate_uv_delta_q: bool,
    pub film_grain_params_present: bool,
}

impl SequenceHeader {
    /// Pictures per second as a fraction, when the stream says so.
    pub fn rate(&self) -> Option<(u32, u32)> {
        let per_picture = u64::from(self.num_units_in_display_tick) * (u64::from(self.num_ticks_per_picture_minus_1) + 1);
        (self.timing_info_present_flag && self.equal_picture_interval && self.time_scale > 0 && per_picture > 0)
            .then(|| u32::try_from(per_picture).ok().map(|per_picture| (self.time_scale, per_picture)))
            .flatten()
    }

    fn blank() -> Self {
        Self {
            seq_profile: 0,
            still_picture: false,
            reduced_still_picture_header: false,
            timing_info_present_flag: false,
            num_units_in_display_tick: 0,
            time_scale: 0,
            equal_picture_interval: false,
            num_ticks_per_picture_minus_1: 0,
            decoder_model_info_present_flag: false,
            buffer_delay_length_minus_1: 0,
            num_units_in_decoding_tick: 0,
            buffer_removal_time_length_minus_1: 0,
            frame_presentation_time_length_minus_1: 0,
            initial_display_delay_present_flag: false,
            operating_points_cnt_minus_1: 0,
            operating_point_idc: [0; MAX_OPERATING_POINTS],
            seq_level_idx: [0; MAX_OPERATING_POINTS],
            seq_tier: [0; MAX_OPERATING_POINTS],
            decoder_model_present_for_this_op: [false; MAX_OPERATING_POINTS],
            decoder_buffer_delay: [0; MAX_OPERATING_POINTS],
            encoder_buffer_delay: [0; MAX_OPERATING_POINTS],
            low_delay_mode_flag: [false; MAX_OPERATING_POINTS],
            initial_display_delay_present_for_this_op: [false; MAX_OPERATING_POINTS],
            initial_display_delay_minus_1: [(BUFFER_POOL_MAX_SIZE - 1) as u8; MAX_OPERATING_POINTS],
            operating_point: 0,
            operating_point_idc_selected: 0,
            frame_width_bits_minus_1: 0,
            frame_height_bits_minus_1: 0,
            max_frame_width_minus_1: 0,
            max_frame_height_minus_1: 0,
            frame_id_numbers_present_flag: false,
            delta_frame_id_length_minus_2: 0,
            additional_frame_id_length_minus_1: 0,
            use_128x128_superblock: false,
            enable_filter_intra: false,
            enable_intra_edge_filter: false,
            enable_interintra_compound: false,
            enable_masked_compound: false,
            enable_warped_motion: false,
            enable_dual_filter: false,
            enable_order_hint: false,
            enable_jnt_comp: false,
            enable_ref_frame_mvs: false,
            seq_choose_screen_content_tools: false,
            seq_force_screen_content_tools: 0,
            seq_choose_integer_mv: false,
            seq_force_integer_mv: 0,
            order_hint_bits_minus_1: 0,
            order_hint_bits: 0,
            enable_superres: false,
            enable_cdef: false,
            enable_restoration: false,
            high_bitdepth: false,
            twelve_bit: false,
            bit_depth: 8,
            mono_chrome: false,
            num_planes: 3,
            color_description_present_flag: false,
            color_primaries: CP_UNSPECIFIED,
            transfer_characteristics: TC_UNSPECIFIED,
            matrix_coefficients: MC_UNSPECIFIED,
            color_range: false,
            subsampling_x: 0,
            subsampling_y: 0,
            chroma_sample_position: CSP_UNKNOWN,
            separate_uv_delta_q: false,
            film_grain_params_present: false,
        }
    }

    /// 5.9.3: get_relative_dist( a, b ).
    pub fn get_relative_dist(&self, a: i32, b: i32) -> i32 {
        if !self.enable_order_hint {
            return 0;
        }
        let diff = a.wrapping_sub(b);
        let m = 1 << (self.order_hint_bits.clamp(1, 8) - 1);
        (diff & (m - 1)) - (diff & m)
    }

    /// 7.5: true when the headers are equal in everything except operating_parameters_info,
    /// that is, belong to the same coded video sequence.
    pub fn same_sequence(&self, other: &SequenceHeader) -> bool {
        let strip = |seq: &SequenceHeader| {
            let mut seq = seq.clone();
            seq.decoder_buffer_delay = [0; MAX_OPERATING_POINTS];
            seq.encoder_buffer_delay = [0; MAX_OPERATING_POINTS];
            seq.low_delay_mode_flag = [false; MAX_OPERATING_POINTS];
            seq
        };
        strip(self) == strip(other)
    }
}

/// 5.5.1: sequence_header_obu(). The caller reads the trailing bits.
pub(super) fn sequence_header_obu(r: &mut BitReader<'_>) -> Result<SequenceHeader, Error> {
    let mut s = SequenceHeader::blank();
    s.seq_profile = r.f(3)? as u8;
    // Requirement in 6.4.1. Without it the bit depth is undefined.
    if s.seq_profile > 2 {
        return Err(Error::Invalid("seq_profile"));
    }
    s.still_picture = r.flag()?;
    s.reduced_still_picture_header = r.flag()?;
    if s.reduced_still_picture_header {
        // Requirement in 6.4.1.
        if !s.still_picture {
            return Err(Error::Invalid("reduced_still_picture_header"));
        }
        s.seq_level_idx[0] = r.f(5)? as u8;
    } else {
        s.timing_info_present_flag = r.flag()?;
        if s.timing_info_present_flag {
            // 5.5.3: timing_info()
            s.num_units_in_display_tick = r.f(32)?;
            s.time_scale = r.f(32)?;
            s.equal_picture_interval = r.flag()?;
            if s.equal_picture_interval {
                s.num_ticks_per_picture_minus_1 = r.uvlc()?;
            }
            s.decoder_model_info_present_flag = r.flag()?;
            if s.decoder_model_info_present_flag {
                // 5.5.4: decoder_model_info()
                s.buffer_delay_length_minus_1 = r.f(5)? as u8;
                s.num_units_in_decoding_tick = r.f(32)?;
                s.buffer_removal_time_length_minus_1 = r.f(5)? as u8;
                s.frame_presentation_time_length_minus_1 = r.f(5)? as u8;
            }
        }
        s.initial_display_delay_present_flag = r.flag()?;
        s.operating_points_cnt_minus_1 = r.f(5)? as u8;
        for i in 0..=usize::from(s.operating_points_cnt_minus_1) {
            s.operating_point_idc[i] = r.f(12)? as u16;
            s.seq_level_idx[i] = r.f(5)? as u8;
            if s.seq_level_idx[i] > 7 {
                s.seq_tier[i] = r.f(1)? as u8;
            }
            if s.decoder_model_info_present_flag {
                s.decoder_model_present_for_this_op[i] = r.flag()?;
                if s.decoder_model_present_for_this_op[i] {
                    // 5.5.5: operating_parameters_info( i )
                    let n = u32::from(s.buffer_delay_length_minus_1) + 1;
                    s.decoder_buffer_delay[i] = r.f(n)?;
                    s.encoder_buffer_delay[i] = r.f(n)?;
                    s.low_delay_mode_flag[i] = r.flag()?;
                }
            }
            if s.initial_display_delay_present_flag {
                s.initial_display_delay_present_for_this_op[i] = r.flag()?;
                if s.initial_display_delay_present_for_this_op[i] {
                    s.initial_display_delay_minus_1[i] = r.f(4)? as u8;
                }
            }
        }
    }
    // choose_operating_point(): always the first one.
    s.operating_point = 0;
    s.operating_point_idc_selected = s.operating_point_idc[s.operating_point];
    s.frame_width_bits_minus_1 = r.f(4)? as u8;
    s.frame_height_bits_minus_1 = r.f(4)? as u8;
    s.max_frame_width_minus_1 = r.f(u32::from(s.frame_width_bits_minus_1) + 1)?;
    s.max_frame_height_minus_1 = r.f(u32::from(s.frame_height_bits_minus_1) + 1)?;
    if !s.reduced_still_picture_header {
        s.frame_id_numbers_present_flag = r.flag()?;
    }
    if s.frame_id_numbers_present_flag {
        s.delta_frame_id_length_minus_2 = r.f(4)? as u8;
        s.additional_frame_id_length_minus_1 = r.f(3)? as u8;
        // Requirement in 6.8.2: idLen <= 16.
        if s.additional_frame_id_length_minus_1 + s.delta_frame_id_length_minus_2 + 3 > 16 {
            return Err(Error::Invalid("idLen"));
        }
    }
    s.use_128x128_superblock = r.flag()?;
    s.enable_filter_intra = r.flag()?;
    s.enable_intra_edge_filter = r.flag()?;
    if s.reduced_still_picture_header {
        s.seq_force_screen_content_tools = SELECT_SCREEN_CONTENT_TOOLS as u8;
        s.seq_force_integer_mv = SELECT_INTEGER_MV as u8;
    } else {
        s.enable_interintra_compound = r.flag()?;
        s.enable_masked_compound = r.flag()?;
        s.enable_warped_motion = r.flag()?;
        s.enable_dual_filter = r.flag()?;
        s.enable_order_hint = r.flag()?;
        if s.enable_order_hint {
            s.enable_jnt_comp = r.flag()?;
            s.enable_ref_frame_mvs = r.flag()?;
        }
        s.seq_choose_screen_content_tools = r.flag()?;
        if s.seq_choose_screen_content_tools {
            s.seq_force_screen_content_tools = SELECT_SCREEN_CONTENT_TOOLS as u8;
        } else {
            s.seq_force_screen_content_tools = r.f(1)? as u8;
        }
        if s.seq_force_screen_content_tools > 0 {
            s.seq_choose_integer_mv = r.flag()?;
            if s.seq_choose_integer_mv {
                s.seq_force_integer_mv = SELECT_INTEGER_MV as u8;
            } else {
                s.seq_force_integer_mv = r.f(1)? as u8;
            }
        } else {
            s.seq_force_integer_mv = SELECT_INTEGER_MV as u8;
        }
        if s.enable_order_hint {
            s.order_hint_bits_minus_1 = r.f(3)? as u8;
            s.order_hint_bits = s.order_hint_bits_minus_1 + 1;
        }
    }
    s.enable_superres = r.flag()?;
    s.enable_cdef = r.flag()?;
    s.enable_restoration = r.flag()?;
    color_config(r, &mut s)?;
    s.film_grain_params_present = r.flag()?;
    Ok(s)
}

/// 5.5.2: color_config()
fn color_config(r: &mut BitReader<'_>, s: &mut SequenceHeader) -> Result<(), Error> {
    s.high_bitdepth = r.flag()?;
    if s.seq_profile == 2 && s.high_bitdepth {
        s.twelve_bit = r.flag()?;
        s.bit_depth = if s.twelve_bit { 12 } else { 10 };
    } else {
        s.bit_depth = if s.high_bitdepth { 10 } else { 8 };
    }
    if s.seq_profile != 1 {
        s.mono_chrome = r.flag()?;
    }
    s.num_planes = if s.mono_chrome { 1 } else { 3 };
    s.color_description_present_flag = r.flag()?;
    if s.color_description_present_flag {
        s.color_primaries = r.f(8)? as u8;
        s.transfer_characteristics = r.f(8)? as u8;
        s.matrix_coefficients = r.f(8)? as u8;
    }
    if s.mono_chrome {
        s.color_range = r.flag()?;
        s.subsampling_x = 1;
        s.subsampling_y = 1;
        s.chroma_sample_position = CSP_UNKNOWN;
        s.separate_uv_delta_q = false;
    } else {
        if s.color_primaries == CP_BT_709 && s.transfer_characteristics == TC_SRGB && s.matrix_coefficients == MC_IDENTITY {
            s.color_range = true;
            s.subsampling_x = 0;
            s.subsampling_y = 0;
        } else {
            s.color_range = r.flag()?;
            if s.seq_profile == 0 {
                s.subsampling_x = 1;
                s.subsampling_y = 1;
            } else if s.seq_profile == 1 {
                s.subsampling_x = 0;
                s.subsampling_y = 0;
            } else if s.bit_depth == 12 {
                s.subsampling_x = r.f(1)? as u8;
                if s.subsampling_x != 0 {
                    s.subsampling_y = r.f(1)? as u8;
                }
            } else {
                s.subsampling_x = 1;
                s.subsampling_y = 0;
            }
            if s.subsampling_x != 0 && s.subsampling_y != 0 {
                s.chroma_sample_position = r.f(2)? as u8;
            }
        }
        s.separate_uv_delta_q = r.flag()?;
    }
    // 6.4.2 allows MC_IDENTITY only when the chroma planes are as large as the luma plane.
    // The picture can be decoded anyway, so the marking counts as not stated instead.
    if s.matrix_coefficients == MC_IDENTITY && (s.subsampling_x != 0 || s.subsampling_y != 0) {
        s.matrix_coefficients = MC_UNSPECIFIED;
    }
    Ok(())
}

/// The header state in a reference slot: what 7.20 saves that is not
/// pixels, CDFs, motion vectors or segment maps.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RefSlot {
    /// RefValid. When it is false nothing of the rest applies.
    pub ref_valid: bool,
    pub ref_frame_id: u32,
    pub ref_upscaled_width: usize,
    pub ref_frame_width: usize,
    pub ref_frame_height: usize,
    pub ref_render_width: usize,
    pub ref_render_height: usize,
    pub ref_mi_cols: usize,
    pub ref_mi_rows: usize,
    pub ref_frame_type: u8,
    pub ref_subsampling_x: u8,
    pub ref_subsampling_y: u8,
    pub ref_bit_depth: u8,
    pub ref_order_hint: i32,
    /// SavedOrderHints[ slot ][ ref ], with ref from LAST_FRAME to ALTREF_FRAME.
    pub saved_order_hints: [i32; NUM_REF_FRAMES],
    /// SavedGmParams
    pub saved_gm_params: [[i32; 6]; NUM_REF_FRAMES],
    /// What save_loop_filter_params saves.
    pub loop_filter_ref_deltas: [i32; TOTAL_REFS_PER_FRAME],
    pub loop_filter_mode_deltas: [i32; 2],
    /// What save_segmentation_params saves.
    pub feature_enabled: [[bool; SEG_LVL_MAX]; MAX_SEGMENTS],
    pub feature_data: [[i32; SEG_LVL_MAX]; MAX_SEGMENTS],
    /// What save_grain_params saves.
    pub film_grain_params: FilmGrainParams,
    /// The picture's showable_frame, and false when a key frame has been shown with
    /// show_existing_frame (it may be shown that way at most once).
    pub showable_frame: bool,
    /// The picture's mono_chrome. Not in the standard: needed to recognize a
    /// reference without chroma planes.
    pub mono_chrome: bool,
    /// The picture's seq_profile. Not in the standard.
    pub seq_profile: u8,
}

impl RefSlot {
    fn empty() -> Self {
        Self {
            ref_valid: false,
            ref_frame_id: 0,
            ref_upscaled_width: 0,
            ref_frame_width: 0,
            ref_frame_height: 0,
            ref_render_width: 0,
            ref_render_height: 0,
            ref_mi_cols: 0,
            ref_mi_rows: 0,
            ref_frame_type: KEY_FRAME,
            ref_subsampling_x: 0,
            ref_subsampling_y: 0,
            ref_bit_depth: 0,
            ref_order_hint: 0,
            saved_order_hints: [0; NUM_REF_FRAMES],
            saved_gm_params: [[0; 6]; NUM_REF_FRAMES],
            loop_filter_ref_deltas: [0; TOTAL_REFS_PER_FRAME],
            loop_filter_mode_deltas: [0; 2],
            feature_enabled: [[false; SEG_LVL_MAX]; MAX_SEGMENTS],
            feature_data: [[0; SEG_LVL_MAX]; MAX_SEGMENTS],
            film_grain_params: FilmGrainParams::default(),
            showable_frame: false,
            mono_chrome: false,
            seq_profile: 0,
        }
    }
}

/// What persists between frame headers.
#[derive(Clone, Debug)]
pub(super) struct State {
    pub refs: [Arc<RefSlot>; NUM_REF_FRAMES],
    /// OrderHints: the standard overwrites them only in inter pictures, so the
    /// old values follow into the SavedOrderHints of other pictures.
    order_hints: [i32; NUM_REF_FRAMES],
    /// current_frame_id from the previous header (PrevFrameID).
    current_frame_id: u32,
    /// Not read in pictures without loop filter, and then keeps its value.
    loop_filter_delta_enabled: bool,
}

impl State {
    pub fn new() -> Self {
        let empty = Arc::new(RefSlot::empty());
        Self { refs: std::array::from_fn(|_| empty.clone()), order_hints: [0; NUM_REF_FRAMES], current_frame_id: 0, loop_filter_delta_enabled: false }
    }
}

/// The slots in `mask` no longer have what the stream counts on.
pub(super) fn invalidate(st: &mut State, mask: u8) {
    for i in 0..NUM_REF_FRAMES {
        if (mask >> i) & 1 != 0 && st.refs[i].ref_valid {
            Arc::make_mut(&mut st.refs[i]).ref_valid = false;
        }
    }
}

/// 5.9: uncompressed_header() with everything it reads and computes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FrameHeader {
    /// The sequence header that applied when the frame header was read.
    pub seq: Arc<SequenceHeader>,
    /// The reference slots when the header had been read: after what the header itself does
    /// with RefValid and RefOrderHint, before the picture's own update (7.20).
    pub refs: [Arc<RefSlot>; NUM_REF_FRAMES],
    /// From the extension of the OBU header, 0 without it.
    pub temporal_id: u8,
    pub spatial_id: u8,

    /// When it is set only frame_to_show_map_idx, display_frame_id,
    /// frame_presentation_time, refresh_frame_flags and film_grain_params
    /// count as read. frame_type, sizes, order_hint, order_hints, gm_params,
    /// loop filter deltas and segment values are then copies from the slot being shown
    /// (what 7.21 loads), and bit depth and more are in
    /// `refs[frame_to_show_map_idx]`.
    pub show_existing_frame: bool,
    pub frame_to_show_map_idx: usize,
    /// temporal_point_info(), 0 when it is not sent.
    pub frame_presentation_time: u32,
    pub display_frame_id: u32,
    pub frame_type: u8,
    /// FrameIsIntra
    pub frame_is_intra: bool,
    /// True also for show_existing_frame: the picture is to be shown.
    pub show_frame: bool,
    pub showable_frame: bool,
    /// True with reduced_still_picture_header, where the standard does not set it.
    pub error_resilient_mode: bool,
    pub disable_cdf_update: bool,
    pub allow_screen_content_tools: bool,
    pub force_integer_mv: bool,
    pub current_frame_id: u32,
    pub frame_size_override_flag: bool,
    /// OrderHint
    pub order_hint: i32,
    /// PRIMARY_REF_NONE or an index into ref_frame_idx.
    pub primary_ref_frame: usize,
    pub buffer_removal_time_present_flag: bool,
    pub buffer_removal_time: [u32; MAX_OPERATING_POINTS],
    pub allow_high_precision_mv: bool,
    pub use_ref_frame_mvs: bool,
    pub allow_intrabc: bool,
    pub refresh_frame_flags: u8,
    /// As read. Zeros when they are not sent.
    pub ref_order_hint: [i32; NUM_REF_FRAMES],
    pub frame_refs_short_signaling: bool,
    pub last_frame_idx: usize,
    pub gold_frame_idx: usize,
    /// ref_frame_idx[ i ] belongs to the reference LAST_FRAME + i. Every slot
    /// pointed to is valid and has the picture's format.
    pub ref_frame_idx: [usize; REFS_PER_FRAME],
    pub delta_frame_id_minus_1: [u32; REFS_PER_FRAME],
    /// expectedFrameId
    pub expected_frame_id: [u32; REFS_PER_FRAME],
    /// found_ref[ i ] from frame_size_with_refs(): the size was taken from reference i.
    pub found_ref: [bool; REFS_PER_FRAME],

    pub frame_width_minus_1: u32,
    pub frame_height_minus_1: u32,
    /// FrameWidth: the width that is coded, after superres.
    pub frame_width: usize,
    /// FrameHeight
    pub frame_height: usize,
    /// UpscaledWidth: the width that is shown and saved.
    pub upscaled_width: usize,
    pub use_superres: bool,
    pub coded_denom: u8,
    /// SuperresDenom
    pub superres_denom: i32,
    pub render_and_frame_size_different: bool,
    pub render_width_minus_1: u32,
    pub render_height_minus_1: u32,
    /// RenderWidth
    pub render_width: usize,
    /// RenderHeight
    pub render_height: usize,
    /// MiCols
    pub mi_cols: usize,
    /// MiRows
    pub mi_rows: usize,
    pub is_filter_switchable: bool,
    pub interpolation_filter: u8,
    pub is_motion_mode_switchable: bool,
    /// OrderHints[ ref ]. In pictures without inter it is the values from an earlier
    /// picture, as in the standard.
    pub order_hints: [i32; NUM_REF_FRAMES],
    /// RefFrameSignBias[ ref ]
    pub ref_frame_sign_bias: [bool; NUM_REF_FRAMES],
    pub disable_frame_end_update_cdf: bool,

    pub uniform_tile_spacing_flag: bool,
    /// TileColsLog2
    pub tile_cols_log2: usize,
    /// TileRowsLog2
    pub tile_rows_log2: usize,
    /// TileCols, at most MAX_TILE_COLS.
    pub tile_cols: usize,
    /// TileRows, at most MAX_TILE_ROWS.
    pub tile_rows: usize,
    /// MiColStarts[ 0..=tile_cols ]
    pub mi_col_starts: [usize; MAX_TILE_COLS + 1],
    /// MiRowStarts[ 0..=tile_rows ]
    pub mi_row_starts: [usize; MAX_TILE_ROWS + 1],
    pub context_update_tile_id: usize,
    pub tile_size_bytes_minus_1: u8,
    /// TileSizeBytes. 0 when the picture has only one tile.
    pub tile_size_bytes: usize,

    pub base_q_idx: i32,
    /// DeltaQYDc
    pub delta_q_y_dc: i32,
    pub diff_uv_delta: bool,
    /// DeltaQUDc
    pub delta_q_u_dc: i32,
    /// DeltaQUAc
    pub delta_q_u_ac: i32,
    /// DeltaQVDc
    pub delta_q_v_dc: i32,
    /// DeltaQVAc
    pub delta_q_v_ac: i32,
    pub using_qmatrix: bool,
    pub qm_y: u8,
    pub qm_u: u8,
    pub qm_v: u8,

    pub segmentation_enabled: bool,
    pub segmentation_update_map: bool,
    pub segmentation_temporal_update: bool,
    pub segmentation_update_data: bool,
    /// FeatureEnabled[ segment ][ feature ]
    pub feature_enabled: [[bool; SEG_LVL_MAX]; MAX_SEGMENTS],
    /// FeatureData[ segment ][ feature ], clipped.
    pub feature_data: [[i32; SEG_LVL_MAX]; MAX_SEGMENTS],
    /// SegIdPreSkip
    pub seg_id_pre_skip: bool,
    /// LastActiveSegId
    pub last_active_seg_id: u8,

    pub delta_q_present: bool,
    pub delta_q_res: u8,
    pub delta_lf_present: bool,
    pub delta_lf_res: u8,
    pub delta_lf_multi: bool,

    /// CodedLossless
    pub coded_lossless: bool,
    /// AllLossless
    pub all_lossless: bool,
    /// LosslessArray[ segment ]
    pub lossless_array: [bool; MAX_SEGMENTS],
    /// SegQMLevel[ plane ][ segment ]. 15 (no matrix) without using_qmatrix.
    pub seg_qm_level: [[u8; MAX_SEGMENTS]; 3],

    /// [ 2 ] and [ 3 ] are 0 when they are not sent.
    pub loop_filter_level: [i32; 4],
    pub loop_filter_sharpness: i32,
    /// Keeps the previous picture's value when the loop filter is off.
    pub loop_filter_delta_enabled: bool,
    pub loop_filter_delta_update: bool,
    pub loop_filter_ref_deltas: [i32; TOTAL_REFS_PER_FRAME],
    pub loop_filter_mode_deltas: [i32; 2],

    pub cdef_damping_minus_3: u8,
    /// CdefDamping
    pub cdef_damping: i32,
    pub cdef_bits: u8,
    pub cdef_y_pri_strength: [i32; 8],
    /// After 3 has become 4.
    pub cdef_y_sec_strength: [i32; 8],
    pub cdef_uv_pri_strength: [i32; 8],
    pub cdef_uv_sec_strength: [i32; 8],

    /// As read, per plane.
    pub lr_type: [u8; 3],
    /// FrameRestorationType[ plane ]
    pub frame_restoration_type: [u8; 3],
    /// UsesLr
    pub uses_lr: bool,
    /// usesChromaLr
    pub uses_chroma_lr: bool,
    /// The final value: 0, 1 or 2.
    pub lr_unit_shift: u8,
    pub lr_unit_extra_shift: bool,
    pub lr_uv_shift: u8,
    /// LoopRestorationSize[ plane ]. RESTORATION_TILESIZE_MAX without loop restoration.
    pub loop_restoration_size: [usize; 3],

    pub tx_mode_select: bool,
    /// TxMode
    pub tx_mode: u8,
    pub reference_select: bool,
    /// skipModeAllowed
    pub skip_mode_allowed: bool,
    pub skip_mode_present: bool,
    /// SkipModeFrame. NONE when skip mode is not allowed.
    pub skip_mode_frame: [i8; 2],
    pub allow_warped_motion: bool,
    pub reduced_tx_set: bool,

    /// GmType[ ref ]
    pub gm_type: [u8; NUM_REF_FRAMES],
    /// gm_params[ ref ][ i ]
    pub gm_params: [[i32; 6]; NUM_REF_FRAMES],
    /// PrevGmParams[ ref ][ i ]
    pub prev_gm_params: [[i32; 6]; NUM_REF_FRAMES],

    /// What applies to the picture after load_grain_params: apply_grain says whether
    /// grain is to be applied, grain_seed is the picture's own. Zeroed when grain
    /// is not used.
    pub film_grain_params: FilmGrainParams,
    /// Set when update_grain was read as 0 and the values came from a slot.
    pub film_grain_params_ref_idx: Option<u8>,
}

/// The identity matrix that global motion starts from.
const DEFAULT_GM_PARAMS: [[i32; 6]; NUM_REF_FRAMES] = {
    let one = 1 << WARPEDMODEL_PREC_BITS;
    [[0, 0, one, 0, 0, one]; NUM_REF_FRAMES]
};

/// loop_filter_ref_deltas and loop_filter_mode_deltas from setup_past_independence.
const DEFAULT_REF_DELTAS: [i32; TOTAL_REFS_PER_FRAME] = [1, 0, 0, 0, -1, 0, -1, -1];

impl FrameHeader {
    /// Can the motion of the whole picture be done with two shears (warpValid)?
    pub fn warp_valid(&self, reference: usize) -> bool {
        super::warp::setup_shear(&self.gm_params[reference]).valid
    }

    fn blank(seq: Arc<SequenceHeader>, refs: [Arc<RefSlot>; NUM_REF_FRAMES]) -> Self {
        Self {
            seq,
            refs,
            temporal_id: 0,
            spatial_id: 0,
            show_existing_frame: false,
            frame_to_show_map_idx: 0,
            frame_presentation_time: 0,
            display_frame_id: 0,
            frame_type: KEY_FRAME,
            frame_is_intra: false,
            show_frame: false,
            showable_frame: false,
            error_resilient_mode: false,
            disable_cdf_update: false,
            allow_screen_content_tools: false,
            force_integer_mv: false,
            current_frame_id: 0,
            frame_size_override_flag: false,
            order_hint: 0,
            primary_ref_frame: PRIMARY_REF_NONE,
            buffer_removal_time_present_flag: false,
            buffer_removal_time: [0; MAX_OPERATING_POINTS],
            allow_high_precision_mv: false,
            use_ref_frame_mvs: false,
            allow_intrabc: false,
            refresh_frame_flags: 0,
            ref_order_hint: [0; NUM_REF_FRAMES],
            frame_refs_short_signaling: false,
            last_frame_idx: 0,
            gold_frame_idx: 0,
            ref_frame_idx: [0; REFS_PER_FRAME],
            delta_frame_id_minus_1: [0; REFS_PER_FRAME],
            expected_frame_id: [0; REFS_PER_FRAME],
            found_ref: [false; REFS_PER_FRAME],
            frame_width_minus_1: 0,
            frame_height_minus_1: 0,
            frame_width: 0,
            frame_height: 0,
            upscaled_width: 0,
            use_superres: false,
            coded_denom: 0,
            superres_denom: SUPERRES_NUM,
            render_and_frame_size_different: false,
            render_width_minus_1: 0,
            render_height_minus_1: 0,
            render_width: 0,
            render_height: 0,
            mi_cols: 0,
            mi_rows: 0,
            is_filter_switchable: false,
            interpolation_filter: EIGHTTAP,
            is_motion_mode_switchable: false,
            order_hints: [0; NUM_REF_FRAMES],
            ref_frame_sign_bias: [false; NUM_REF_FRAMES],
            disable_frame_end_update_cdf: false,
            uniform_tile_spacing_flag: false,
            tile_cols_log2: 0,
            tile_rows_log2: 0,
            tile_cols: 1,
            tile_rows: 1,
            mi_col_starts: [0; MAX_TILE_COLS + 1],
            mi_row_starts: [0; MAX_TILE_ROWS + 1],
            context_update_tile_id: 0,
            tile_size_bytes_minus_1: 0,
            tile_size_bytes: 0,
            base_q_idx: 0,
            delta_q_y_dc: 0,
            diff_uv_delta: false,
            delta_q_u_dc: 0,
            delta_q_u_ac: 0,
            delta_q_v_dc: 0,
            delta_q_v_ac: 0,
            using_qmatrix: false,
            qm_y: 0,
            qm_u: 0,
            qm_v: 0,
            segmentation_enabled: false,
            segmentation_update_map: false,
            segmentation_temporal_update: false,
            segmentation_update_data: false,
            feature_enabled: [[false; SEG_LVL_MAX]; MAX_SEGMENTS],
            feature_data: [[0; SEG_LVL_MAX]; MAX_SEGMENTS],
            seg_id_pre_skip: false,
            last_active_seg_id: 0,
            delta_q_present: false,
            delta_q_res: 0,
            delta_lf_present: false,
            delta_lf_res: 0,
            delta_lf_multi: false,
            coded_lossless: false,
            all_lossless: false,
            lossless_array: [false; MAX_SEGMENTS],
            seg_qm_level: [[15; MAX_SEGMENTS]; 3],
            loop_filter_level: [0; 4],
            loop_filter_sharpness: 0,
            loop_filter_delta_enabled: false,
            loop_filter_delta_update: false,
            loop_filter_ref_deltas: DEFAULT_REF_DELTAS,
            loop_filter_mode_deltas: [0; 2],
            cdef_damping_minus_3: 0,
            cdef_damping: 3,
            cdef_bits: 0,
            cdef_y_pri_strength: [0; 8],
            cdef_y_sec_strength: [0; 8],
            cdef_uv_pri_strength: [0; 8],
            cdef_uv_sec_strength: [0; 8],
            lr_type: [0; 3],
            frame_restoration_type: [RESTORE_NONE; 3],
            uses_lr: false,
            uses_chroma_lr: false,
            lr_unit_shift: 0,
            lr_unit_extra_shift: false,
            lr_uv_shift: 0,
            loop_restoration_size: [RESTORATION_TILESIZE_MAX; 3],
            tx_mode_select: false,
            tx_mode: ONLY_4X4,
            reference_select: false,
            skip_mode_allowed: false,
            skip_mode_present: false,
            skip_mode_frame: [NONE; 2],
            allow_warped_motion: false,
            reduced_tx_set: false,
            gm_type: [IDENTITY; NUM_REF_FRAMES],
            gm_params: DEFAULT_GM_PARAMS,
            prev_gm_params: DEFAULT_GM_PARAMS,
            film_grain_params: FilmGrainParams::default(),
            film_grain_params_ref_idx: None,
        }
    }

    /// NumTiles
    pub fn num_tiles(&self) -> usize {
        self.tile_cols * self.tile_rows
    }

    /// 5.11.14: seg_feature_active_idx( idx, feature ).
    pub fn seg_feature_active_idx(&self, idx: usize, feature: usize) -> bool {
        self.segmentation_enabled && self.feature_enabled[idx % MAX_SEGMENTS][feature % SEG_LVL_MAX]
    }

    /// 7.12.2: get_qindex( ignoreDeltaQ, segmentId ). `current_q_index` is
    /// CurrentQIndex and is used only when ignore_delta_q is false.
    pub fn get_qindex(&self, ignore_delta_q: bool, segment_id: usize, current_q_index: i32) -> i32 {
        if self.seg_feature_active_idx(segment_id, SEG_LVL_ALT_Q) {
            let data = self.feature_data[segment_id % MAX_SEGMENTS][SEG_LVL_ALT_Q];
            let mut qindex = self.base_q_idx + data;
            if !ignore_delta_q && self.delta_q_present {
                qindex = current_q_index + data;
            }
            qindex.clamp(0, 255)
        } else if !ignore_delta_q && self.delta_q_present {
            current_q_index
        } else {
            self.base_q_idx
        }
    }
}

/// 5.9.2: uncompressed_header(). Changes only `st`, which the caller discards on
/// error. `refresh` is set as soon as refresh_frame_flags is known.
pub(super) fn uncompressed_header(
    r: &mut BitReader<'_>,
    seq: &Arc<SequenceHeader>,
    st: &mut State,
    temporal_id: u8,
    spatial_id: u8,
    refresh: &mut Option<u8>,
) -> Result<FrameHeader, Error> {
    let s: &SequenceHeader = seq;
    let mut h = FrameHeader::blank(seq.clone(), st.refs.clone());
    h.temporal_id = temporal_id;
    h.spatial_id = spatial_id;
    let id_len = u32::from(s.additional_frame_id_length_minus_1) + u32::from(s.delta_frame_id_length_minus_2) + 3;
    let all_frames = ((1u32 << NUM_REF_FRAMES) - 1) as u8;
    if s.reduced_still_picture_header {
        h.frame_type = KEY_FRAME;
        h.frame_is_intra = true;
        h.show_frame = true;
        h.showable_frame = false;
        // The standard does not set it here. A shown key frame otherwise has it set.
        h.error_resilient_mode = true;
    } else {
        h.show_existing_frame = r.flag()?;
        if h.show_existing_frame {
            show_existing_frame(r, s, st, &mut h, id_len)?;
            return Ok(h);
        }
        h.frame_type = r.f(2)? as u8;
        h.frame_is_intra = h.frame_type == INTRA_ONLY_FRAME || h.frame_type == KEY_FRAME;
        h.show_frame = r.flag()?;
        if h.show_frame && s.decoder_model_info_present_flag && !s.equal_picture_interval {
            temporal_point_info(r, s, &mut h)?;
        }
        if h.show_frame {
            h.showable_frame = h.frame_type != KEY_FRAME;
        } else {
            h.showable_frame = r.flag()?;
        }
        if h.frame_type == SWITCH_FRAME || (h.frame_type == KEY_FRAME && h.show_frame) {
            h.error_resilient_mode = true;
        } else {
            h.error_resilient_mode = r.flag()?;
        }
    }
    if h.frame_type == KEY_FRAME && h.show_frame {
        for slot in &mut st.refs {
            let slot = Arc::make_mut(slot);
            slot.ref_valid = false;
            slot.ref_order_hint = 0;
        }
        for i in 0..REFS_PER_FRAME {
            st.order_hints[LAST + i] = 0;
        }
    }
    h.disable_cdf_update = r.flag()?;
    if usize::from(s.seq_force_screen_content_tools) == SELECT_SCREEN_CONTENT_TOOLS {
        h.allow_screen_content_tools = r.flag()?;
    } else {
        h.allow_screen_content_tools = s.seq_force_screen_content_tools != 0;
    }
    if h.allow_screen_content_tools {
        if usize::from(s.seq_force_integer_mv) == SELECT_INTEGER_MV {
            h.force_integer_mv = r.flag()?;
        } else {
            h.force_integer_mv = s.seq_force_integer_mv != 0;
        }
    }
    if h.frame_is_intra {
        h.force_integer_mv = true;
    }
    if s.frame_id_numbers_present_flag {
        // PrevFrameID = current_frame_id: the requirement on the distance to it is not checked.
        h.current_frame_id = r.f(id_len)?;
        mark_ref_frames(s, st, h.current_frame_id, id_len);
    }
    st.current_frame_id = h.current_frame_id;
    if h.frame_type == SWITCH_FRAME {
        h.frame_size_override_flag = true;
    } else if !s.reduced_still_picture_header {
        h.frame_size_override_flag = r.flag()?;
    }
    h.order_hint = r.f(u32::from(s.order_hint_bits))? as i32;
    if h.frame_is_intra || h.error_resilient_mode {
        h.primary_ref_frame = PRIMARY_REF_NONE;
    } else {
        h.primary_ref_frame = r.f(3)? as usize;
    }
    if s.decoder_model_info_present_flag {
        h.buffer_removal_time_present_flag = r.flag()?;
        if h.buffer_removal_time_present_flag {
            for op_num in 0..=usize::from(s.operating_points_cnt_minus_1) {
                if s.decoder_model_present_for_this_op[op_num] {
                    let op_pt_idc = u32::from(s.operating_point_idc[op_num]);
                    let in_temporal_layer = (op_pt_idc >> temporal_id.min(7)) & 1 != 0;
                    let in_spatial_layer = (op_pt_idc >> (spatial_id.min(3) + 8)) & 1 != 0;
                    if op_pt_idc == 0 || (in_temporal_layer && in_spatial_layer) {
                        let n = u32::from(s.buffer_removal_time_length_minus_1) + 1;
                        h.buffer_removal_time[op_num] = r.f(n)?;
                    }
                }
            }
        }
    }
    if h.frame_type == SWITCH_FRAME || (h.frame_type == KEY_FRAME && h.show_frame) {
        h.refresh_frame_flags = all_frames;
    } else {
        h.refresh_frame_flags = r.f(8)? as u8;
    }
    *refresh = Some(h.refresh_frame_flags);
    if (!h.frame_is_intra || h.refresh_frame_flags != all_frames) && h.error_resilient_mode && s.enable_order_hint {
        for i in 0..NUM_REF_FRAMES {
            h.ref_order_hint[i] = r.f(u32::from(s.order_hint_bits))? as i32;
            if h.ref_order_hint[i] != st.refs[i].ref_order_hint {
                let slot = Arc::make_mut(&mut st.refs[i]);
                slot.ref_valid = false;
                // Annex C: then set_frame_refs picks the same slots as the encoder.
                slot.ref_order_hint = h.ref_order_hint[i];
            }
        }
    }
    if h.frame_is_intra {
        frame_size(r, s, &mut h)?;
        render_size(r, &mut h)?;
        if h.allow_screen_content_tools && h.upscaled_width == h.frame_width {
            h.allow_intrabc = r.flag()?;
        }
    } else {
        if s.enable_order_hint {
            h.frame_refs_short_signaling = r.flag()?;
            if h.frame_refs_short_signaling {
                h.last_frame_idx = r.f(3)? as usize;
                h.gold_frame_idx = r.f(3)? as usize;
                set_frame_refs(s, st, &mut h);
            }
        }
        for i in 0..REFS_PER_FRAME {
            if !h.frame_refs_short_signaling {
                h.ref_frame_idx[i] = r.f(3)? as usize;
            }
            if s.frame_id_numbers_present_flag {
                let n = u32::from(s.delta_frame_id_length_minus_2) + 2;
                h.delta_frame_id_minus_1[i] = r.f(n)?;
                let delta_frame_id = i64::from(h.delta_frame_id_minus_1[i]) + 1;
                let span = 1i64 << id_len;
                h.expected_frame_id[i] = (i64::from(h.current_frame_id) + span - delta_frame_id).rem_euclid(span) as u32;
            }
        }
        check_refs(s, st, &h)?;
        if h.frame_size_override_flag && !h.error_resilient_mode {
            frame_size_with_refs(r, s, st, &mut h)?;
        } else {
            frame_size(r, s, &mut h)?;
            render_size(r, &mut h)?;
        }
        check_ref_sizes(st, &h)?;
        if !h.force_integer_mv {
            h.allow_high_precision_mv = r.flag()?;
        }
        // 5.9.10: read_interpolation_filter()
        h.is_filter_switchable = r.flag()?;
        if h.is_filter_switchable {
            h.interpolation_filter = SWITCHABLE;
        } else {
            h.interpolation_filter = r.f(2)? as u8;
        }
        h.is_motion_mode_switchable = r.flag()?;
        if !h.error_resilient_mode && s.enable_ref_frame_mvs {
            h.use_ref_frame_mvs = r.flag()?;
        }
        for i in 0..REFS_PER_FRAME {
            let ref_frame = LAST + i;
            let hint = st.refs[h.ref_frame_idx[i]].ref_order_hint;
            st.order_hints[ref_frame] = hint;
            h.ref_frame_sign_bias[ref_frame] = s.enable_order_hint && s.get_relative_dist(hint, h.order_hint) > 0;
        }
    }
    h.order_hints = st.order_hints;
    if s.reduced_still_picture_header || h.disable_cdf_update {
        h.disable_frame_end_update_cdf = true;
    } else {
        h.disable_frame_end_update_cdf = r.flag()?;
    }
    if h.primary_ref_frame == PRIMARY_REF_NONE {
        // setup_past_independence(): the values in blank() are already these.
        st.loop_filter_delta_enabled = true;
    } else {
        // load_previous()
        let prev = &st.refs[h.ref_frame_idx[h.primary_ref_frame % REFS_PER_FRAME]];
        h.prev_gm_params = prev.saved_gm_params;
        h.loop_filter_ref_deltas = prev.loop_filter_ref_deltas;
        h.loop_filter_mode_deltas = prev.loop_filter_mode_deltas;
        h.feature_enabled = prev.feature_enabled;
        h.feature_data = prev.feature_data;
    }
    tile_info(r, s, &mut h)?;
    quantization_params(r, s, &mut h)?;
    segmentation_params(r, &mut h)?;
    // 5.9.17: delta_q_params()
    if h.base_q_idx > 0 {
        h.delta_q_present = r.flag()?;
    }
    if h.delta_q_present {
        h.delta_q_res = r.f(2)? as u8;
    }
    // 5.9.18: delta_lf_params()
    if h.delta_q_present {
        if !h.allow_intrabc {
            h.delta_lf_present = r.flag()?;
        }
        if h.delta_lf_present {
            h.delta_lf_res = r.f(2)? as u8;
            h.delta_lf_multi = r.flag()?;
        }
    }
    h.coded_lossless = true;
    for segment_id in 0..MAX_SEGMENTS {
        let qindex = h.get_qindex(true, segment_id, 0);
        h.lossless_array[segment_id] =
            qindex == 0 && h.delta_q_y_dc == 0 && h.delta_q_u_ac == 0 && h.delta_q_u_dc == 0 && h.delta_q_v_ac == 0 && h.delta_q_v_dc == 0;
        if !h.lossless_array[segment_id] {
            h.coded_lossless = false;
        }
        if h.using_qmatrix {
            let levels = if h.lossless_array[segment_id] { [15, 15, 15] } else { [h.qm_y, h.qm_u, h.qm_v] };
            for plane in 0..3 {
                h.seg_qm_level[plane][segment_id] = levels[plane];
            }
        }
    }
    // Requirement in 6.8.2.
    if h.coded_lossless && h.delta_q_present {
        return Err(Error::Invalid("delta_q_present"));
    }
    h.all_lossless = h.coded_lossless && h.frame_width == h.upscaled_width;
    loop_filter_params(r, s, st, &mut h)?;
    cdef_params(r, s, &mut h)?;
    lr_params(r, s, &mut h)?;
    // 5.9.21: read_tx_mode()
    if h.coded_lossless {
        h.tx_mode = ONLY_4X4;
    } else {
        h.tx_mode_select = r.flag()?;
        h.tx_mode = if h.tx_mode_select { TX_MODE_SELECT } else { TX_MODE_LARGEST };
    }
    // 5.9.23: frame_reference_mode()
    if !h.frame_is_intra {
        h.reference_select = r.flag()?;
    }
    skip_mode_params(r, s, st, &mut h)?;
    if !h.frame_is_intra && !h.error_resilient_mode && s.enable_warped_motion {
        h.allow_warped_motion = r.flag()?;
    }
    h.reduced_tx_set = r.flag()?;
    global_motion_params(r, &mut h)?;
    film_grain_params(r, s, st, &mut h)?;
    h.refs = st.refs.clone();
    Ok(h)
}

/// The show_existing_frame branch in 5.9.2, and what decode_frame_wrapup (7.4) does
/// with the header state right after it.
fn show_existing_frame(r: &mut BitReader<'_>, s: &SequenceHeader, st: &mut State, h: &mut FrameHeader, id_len: u32) -> Result<(), Error> {
    let idx = r.f(3)? as usize;
    h.frame_to_show_map_idx = idx;
    if s.decoder_model_info_present_flag && !s.equal_picture_interval {
        temporal_point_info(r, s, h)?;
    }
    if s.frame_id_numbers_present_flag {
        h.display_frame_id = r.f(id_len)?;
    }
    let slot = st.refs[idx].clone();
    // Requirement in 6.8.2. Without a frame id RefValid is not explicitly required,
    // but a slot without a picture cannot be shown.
    if !slot.ref_valid || (s.frame_id_numbers_present_flag && h.display_frame_id != slot.ref_frame_id) {
        return Err(Error::MissingReference(idx));
    }
    // Requirement in 6.8.2, and that a key frame is shown this way at most once.
    if !slot.showable_frame {
        return Err(Error::Invalid("showable_frame"));
    }
    h.frame_type = slot.ref_frame_type;
    h.frame_is_intra = h.frame_type == INTRA_ONLY_FRAME || h.frame_type == KEY_FRAME;
    h.show_frame = true;
    h.refresh_frame_flags = if h.frame_type == KEY_FRAME { 0xFF } else { 0 };
    if s.film_grain_params_present {
        // load_grain_params( frame_to_show_map_idx )
        h.film_grain_params = slot.film_grain_params.clone();
    }
    // What 7.21 loads, so that the header describes the picture being shown.
    h.current_frame_id = slot.ref_frame_id;
    h.upscaled_width = slot.ref_upscaled_width;
    h.frame_width = slot.ref_frame_width;
    h.frame_height = slot.ref_frame_height;
    h.render_width = slot.ref_render_width;
    h.render_height = slot.ref_render_height;
    h.mi_cols = slot.ref_mi_cols;
    h.mi_rows = slot.ref_mi_rows;
    h.order_hint = slot.ref_order_hint;
    h.order_hints = slot.saved_order_hints;
    h.gm_params = slot.saved_gm_params;
    h.loop_filter_ref_deltas = slot.loop_filter_ref_deltas;
    h.loop_filter_mode_deltas = slot.loop_filter_mode_deltas;
    h.feature_enabled = slot.feature_enabled;
    h.feature_data = slot.feature_data;
    if h.frame_type == KEY_FRAME {
        // 7.21 and then 7.20 with refresh_frame_flags = allFrames: every slot
        // becomes a copy of the one being shown.
        st.current_frame_id = slot.ref_frame_id;
        st.order_hints = slot.saved_order_hints;
        let mut shown = (*slot).clone();
        shown.showable_frame = false;
        let shown = Arc::new(shown);
        for i in 0..NUM_REF_FRAMES {
            if s.film_grain_params_present {
                st.refs[i] = shown.clone();
            } else {
                // save_grain_params is not run: the slot keeps its own grain values.
                let mut own = (*shown).clone();
                own.film_grain_params = st.refs[i].film_grain_params.clone();
                st.refs[i] = Arc::new(own);
            }
        }
    }
    Ok(())
}

/// 5.9.31: temporal_point_info()
fn temporal_point_info(r: &mut BitReader<'_>, s: &SequenceHeader, h: &mut FrameHeader) -> Result<(), Error> {
    h.frame_presentation_time = r.f(u32::from(s.frame_presentation_time_length_minus_1) + 1)?;
    Ok(())
}

/// 5.9.4: mark_ref_frames( idLen )
fn mark_ref_frames(s: &SequenceHeader, st: &mut State, current_frame_id: u32, id_len: u32) {
    let diff_len = u32::from(s.delta_frame_id_length_minus_2) + 2;
    let current = i64::from(current_frame_id);
    for slot in &mut st.refs {
        let id = i64::from(slot.ref_frame_id);
        let lost = if current > (1 << diff_len) {
            id > current || id < current - (1 << diff_len)
        } else {
            id > current && id < (1 << id_len) + current - (1 << diff_len)
        };
        if lost && slot.ref_valid {
            Arc::make_mut(slot).ref_valid = false;
        }
    }
}

/// The requirements in 6.8.2 on ref_frame_idx: the slots are valid, have the right id and
/// the same format as the picture.
fn check_refs(s: &SequenceHeader, st: &State, h: &FrameHeader) -> Result<(), Error> {
    for i in 0..REFS_PER_FRAME {
        let idx = h.ref_frame_idx[i];
        let slot = &st.refs[idx];
        if !slot.ref_valid || (s.frame_id_numbers_present_flag && h.expected_frame_id[i] != slot.ref_frame_id) {
            return Err(Error::MissingReference(idx));
        }
        if slot.ref_bit_depth != s.bit_depth
            || slot.ref_subsampling_x != s.subsampling_x
            || slot.ref_subsampling_y != s.subsampling_y
            || slot.mono_chrome != s.mono_chrome
            || slot.seq_profile != s.seq_profile
        {
            return Err(Error::ReferenceFormat(idx));
        }
    }
    Ok(())
}

/// The requirements in 6.8.6 (and 7.11.3.3) on the size of the references.
fn check_ref_sizes(st: &State, h: &FrameHeader) -> Result<(), Error> {
    for &idx in &h.ref_frame_idx {
        let slot = &st.refs[idx];
        if 2 * h.frame_width < slot.ref_upscaled_width
            || 2 * h.frame_height < slot.ref_frame_height
            || h.frame_width > 16 * slot.ref_upscaled_width
            || h.frame_height > 16 * slot.ref_frame_height
        {
            return Err(Error::ReferenceScale(idx));
        }
    }
    Ok(())
}

/// 7.8: set frame refs process
fn set_frame_refs(s: &SequenceHeader, st: &State, h: &mut FrameHeader) {
    let mut ref_frame_idx = [-1i32; REFS_PER_FRAME];
    ref_frame_idx[0] = h.last_frame_idx as i32;
    ref_frame_idx[(GOLDEN_FRAME - LAST_FRAME) as usize] = h.gold_frame_idx as i32;
    let mut used_frame = [false; NUM_REF_FRAMES];
    used_frame[h.last_frame_idx] = true;
    used_frame[h.gold_frame_idx] = true;
    let cur_frame_hint = 1 << (s.order_hint_bits.clamp(1, 8) - 1);
    let mut shifted_order_hints = [0i32; NUM_REF_FRAMES];
    for i in 0..NUM_REF_FRAMES {
        shifted_order_hints[i] = cur_frame_hint + s.get_relative_dist(st.refs[i].ref_order_hint, h.order_hint);
    }
    // The requirements that lastOrderHint and goldOrderHint are less than curFrameHint
    // are not checked: everything can be computed anyway.

    // find_latest_backward(), find_earliest_backward() and find_latest_forward()
    let find = |used_frame: &[bool; NUM_REF_FRAMES], backward: bool, latest: bool| -> i32 {
        let mut found = -1;
        let mut best = 0;
        for i in 0..NUM_REF_FRAMES {
            let hint = shifted_order_hints[i];
            let side = if backward { hint >= cur_frame_hint } else { hint < cur_frame_hint };
            let better = if latest { hint >= best } else { hint < best };
            if !used_frame[i] && side && (found < 0 || better) {
                found = i as i32;
                best = hint;
            }
        }
        found
    };
    let assign = |ref_frame: i8, found: i32, ref_frame_idx: &mut [i32; REFS_PER_FRAME], used_frame: &mut [bool; NUM_REF_FRAMES]| {
        if found >= 0 {
            ref_frame_idx[(ref_frame - LAST_FRAME) as usize] = found;
            used_frame[found as usize] = true;
        }
    };
    let found = find(&used_frame, true, true);
    assign(ALTREF_FRAME, found, &mut ref_frame_idx, &mut used_frame);
    let found = find(&used_frame, true, false);
    assign(BWDREF_FRAME, found, &mut ref_frame_idx, &mut used_frame);
    let found = find(&used_frame, true, false);
    assign(ALTREF2_FRAME, found, &mut ref_frame_idx, &mut used_frame);
    for &ref_frame in &REF_FRAME_LIST {
        if ref_frame_idx[usize::from(ref_frame) - LAST] < 0 {
            let found = find(&used_frame, false, true);
            assign(ref_frame as i8, found, &mut ref_frame_idx, &mut used_frame);
        }
    }
    let mut earliest = 0;
    for i in 0..NUM_REF_FRAMES {
        if shifted_order_hints[i] < shifted_order_hints[earliest] {
            earliest = i;
        }
    }
    for i in 0..REFS_PER_FRAME {
        h.ref_frame_idx[i] = if ref_frame_idx[i] < 0 { earliest } else { ref_frame_idx[i] as usize };
    }
}

/// 5.9.5: frame_size()
fn frame_size(r: &mut BitReader<'_>, s: &SequenceHeader, h: &mut FrameHeader) -> Result<(), Error> {
    if h.frame_size_override_flag {
        h.frame_width_minus_1 = r.f(u32::from(s.frame_width_bits_minus_1) + 1)?;
        h.frame_height_minus_1 = r.f(u32::from(s.frame_height_bits_minus_1) + 1)?;
        // Requirement in 6.8.4.
        if h.frame_width_minus_1 > s.max_frame_width_minus_1 {
            return Err(Error::Invalid("frame_width_minus_1"));
        }
        if h.frame_height_minus_1 > s.max_frame_height_minus_1 {
            return Err(Error::Invalid("frame_height_minus_1"));
        }
        h.frame_width = h.frame_width_minus_1 as usize + 1;
        h.frame_height = h.frame_height_minus_1 as usize + 1;
    } else {
        h.frame_width = s.max_frame_width_minus_1 as usize + 1;
        h.frame_height = s.max_frame_height_minus_1 as usize + 1;
    }
    superres_params(r, s, h)?;
    compute_image_size(h);
    Ok(())
}

/// 5.9.6: render_size()
fn render_size(r: &mut BitReader<'_>, h: &mut FrameHeader) -> Result<(), Error> {
    h.render_and_frame_size_different = r.flag()?;
    if h.render_and_frame_size_different {
        h.render_width_minus_1 = r.f(16)?;
        h.render_height_minus_1 = r.f(16)?;
        h.render_width = h.render_width_minus_1 as usize + 1;
        h.render_height = h.render_height_minus_1 as usize + 1;
    } else {
        h.render_width = h.upscaled_width;
        h.render_height = h.frame_height;
    }
    Ok(())
}

/// 5.9.7: frame_size_with_refs()
fn frame_size_with_refs(r: &mut BitReader<'_>, s: &SequenceHeader, st: &State, h: &mut FrameHeader) -> Result<(), Error> {
    for i in 0..REFS_PER_FRAME {
        h.found_ref[i] = r.flag()?;
        if h.found_ref[i] {
            let slot = &st.refs[h.ref_frame_idx[i]];
            h.upscaled_width = slot.ref_upscaled_width;
            h.frame_width = h.upscaled_width;
            h.frame_height = slot.ref_frame_height;
            h.render_width = slot.ref_render_width;
            h.render_height = slot.ref_render_height;
            superres_params(r, s, h)?;
            compute_image_size(h);
            return Ok(());
        }
    }
    frame_size(r, s, h)?;
    render_size(r, h)
}

/// 5.9.8: superres_params(), and the limits on the picture size.
fn superres_params(r: &mut BitReader<'_>, s: &SequenceHeader, h: &mut FrameHeader) -> Result<(), Error> {
    if s.enable_superres {
        h.use_superres = r.flag()?;
    }
    if h.use_superres {
        h.coded_denom = r.f(SUPERRES_DENOM_BITS as u32)? as u8;
        h.superres_denom = i32::from(h.coded_denom) + SUPERRES_DENOM_MIN;
    } else {
        h.superres_denom = SUPERRES_NUM;
    }
    h.upscaled_width = h.frame_width;
    if h.upscaled_width > MAX_WIDTH || h.frame_height > MAX_HEIGHT {
        return Err(Error::Unsupported("picture size"));
    }
    let denom = h.superres_denom as usize;
    h.frame_width = (h.upscaled_width * SUPERRES_NUM as usize + denom / 2) / denom;
    if h.use_superres {
        // Annex A requires FrameWidth to be at least 16. The formula in 5.9.8 can give
        // less for narrow pictures, and then both libaom and dav1d do this:
        // the width becomes at least 16, or the whole width if it is less than that,
        // and a picture that did not become narrower counts as one without superres.
        h.frame_width = h.frame_width.max(h.upscaled_width.min(16));
        if h.frame_width == h.upscaled_width {
            h.use_superres = false;
            h.superres_denom = SUPERRES_NUM;
        }
    }
    if h.use_superres {
        // Requirement in 7.16: every plane must become wider from the upscaling.
        let planes = if s.mono_chrome { 1 } else { 2 };
        for plane in 0..planes {
            let sub_x = if plane > 0 { usize::from(s.subsampling_x) } else { 0 };
            if (h.upscaled_width + sub_x) >> sub_x <= (h.frame_width + sub_x) >> sub_x {
                return Err(Error::Invalid("superres"));
            }
        }
    }
    Ok(())
}

/// 5.9.9: compute_image_size()
fn compute_image_size(h: &mut FrameHeader) {
    h.mi_cols = 2 * ((h.frame_width + 7) >> 3);
    h.mi_rows = 2 * ((h.frame_height + 7) >> 3);
}

/// 5.9.16: tile_log2( blkSize, target )
fn tile_log2(blk_size: usize, target: usize) -> usize {
    let mut k = 0;
    while (blk_size << k) < target {
        k += 1;
    }
    k
}

/// 5.9.15: tile_info()
fn tile_info(r: &mut BitReader<'_>, s: &SequenceHeader, h: &mut FrameHeader) -> Result<(), Error> {
    let sb_cols = if s.use_128x128_superblock { (h.mi_cols + 31) >> 5 } else { (h.mi_cols + 15) >> 4 };
    let sb_rows = if s.use_128x128_superblock { (h.mi_rows + 31) >> 5 } else { (h.mi_rows + 15) >> 4 };
    let sb_shift = if s.use_128x128_superblock { 5 } else { 4 };
    let sb_size = sb_shift + 2;
    let max_tile_width_sb = MAX_TILE_WIDTH >> sb_size;
    let mut max_tile_area_sb = MAX_TILE_AREA >> (2 * sb_size);
    let min_log2_tile_cols = tile_log2(max_tile_width_sb, sb_cols);
    let max_log2_tile_cols = tile_log2(1, sb_cols.min(MAX_TILE_COLS));
    let max_log2_tile_rows = tile_log2(1, sb_rows.min(MAX_TILE_ROWS));
    let min_log2_tiles = min_log2_tile_cols.max(tile_log2(max_tile_area_sb, sb_rows * sb_cols));

    h.uniform_tile_spacing_flag = r.flag()?;
    if h.uniform_tile_spacing_flag {
        h.tile_cols_log2 = min_log2_tile_cols;
        while h.tile_cols_log2 < max_log2_tile_cols {
            let increment_tile_cols_log2 = r.flag()?;
            if !increment_tile_cols_log2 {
                break;
            }
            h.tile_cols_log2 += 1;
        }
        let tile_width_sb = (sb_cols + (1 << h.tile_cols_log2) - 1) >> h.tile_cols_log2;
        let mut i = 0;
        let mut start_sb = 0;
        while start_sb < sb_cols {
            // Requirement in 6.8.14: at most MAX_TILE_COLS.
            if i >= MAX_TILE_COLS || tile_width_sb == 0 {
                return Err(Error::Invalid("TileCols"));
            }
            h.mi_col_starts[i] = start_sb << sb_shift;
            i += 1;
            start_sb += tile_width_sb;
        }
        h.mi_col_starts[i] = h.mi_cols;
        h.tile_cols = i;

        let min_log2_tile_rows = min_log2_tiles.saturating_sub(h.tile_cols_log2);
        h.tile_rows_log2 = min_log2_tile_rows;
        while h.tile_rows_log2 < max_log2_tile_rows {
            let increment_tile_rows_log2 = r.flag()?;
            if !increment_tile_rows_log2 {
                break;
            }
            h.tile_rows_log2 += 1;
        }
        let tile_height_sb = (sb_rows + (1 << h.tile_rows_log2) - 1) >> h.tile_rows_log2;
        let mut i = 0;
        let mut start_sb = 0;
        while start_sb < sb_rows {
            if i >= MAX_TILE_ROWS || tile_height_sb == 0 {
                return Err(Error::Invalid("TileRows"));
            }
            h.mi_row_starts[i] = start_sb << sb_shift;
            i += 1;
            start_sb += tile_height_sb;
        }
        h.mi_row_starts[i] = h.mi_rows;
        h.tile_rows = i;
        // Requirement in 6.8.14.
        if tile_width_sb > max_tile_width_sb {
            return Err(Error::Invalid("tileWidthSb"));
        }
        if tile_width_sb * tile_height_sb > max_tile_area_sb {
            return Err(Error::Invalid("tileHeightSb"));
        }
    } else {
        let mut widest_tile_sb = 0;
        let mut start_sb = 0;
        let mut i = 0;
        while start_sb < sb_cols {
            if i >= MAX_TILE_COLS {
                return Err(Error::Invalid("TileCols"));
            }
            h.mi_col_starts[i] = start_sb << sb_shift;
            let max_width = (sb_cols - start_sb).min(max_tile_width_sb);
            let width_in_sbs_minus_1 = r.ns(max_width as u32)? as usize;
            let size_sb = width_in_sbs_minus_1 + 1;
            widest_tile_sb = widest_tile_sb.max(size_sb);
            start_sb += size_sb;
            i += 1;
        }
        h.mi_col_starts[i] = h.mi_cols;
        h.tile_cols = i;
        h.tile_cols_log2 = tile_log2(1, h.tile_cols);

        if min_log2_tiles > 0 {
            max_tile_area_sb = (sb_rows * sb_cols) >> (min_log2_tiles + 1);
        } else {
            max_tile_area_sb = sb_rows * sb_cols;
        }
        let max_tile_height_sb = (max_tile_area_sb / widest_tile_sb.max(1)).max(1);

        let mut start_sb = 0;
        let mut i = 0;
        while start_sb < sb_rows {
            if i >= MAX_TILE_ROWS {
                return Err(Error::Invalid("TileRows"));
            }
            h.mi_row_starts[i] = start_sb << sb_shift;
            let max_height = (sb_rows - start_sb).min(max_tile_height_sb);
            let height_in_sbs_minus_1 = r.ns(max_height as u32)? as usize;
            let size_sb = height_in_sbs_minus_1 + 1;
            start_sb += size_sb;
            i += 1;
        }
        h.mi_row_starts[i] = h.mi_rows;
        h.tile_rows = i;
        h.tile_rows_log2 = tile_log2(1, h.tile_rows);
    }
    if h.tile_cols_log2 > 0 || h.tile_rows_log2 > 0 {
        h.context_update_tile_id = r.f((h.tile_rows_log2 + h.tile_cols_log2) as u32)? as usize;
        // Requirement in 6.8.14.
        if h.context_update_tile_id >= h.tile_cols * h.tile_rows {
            return Err(Error::Invalid("context_update_tile_id"));
        }
        h.tile_size_bytes_minus_1 = r.f(2)? as u8;
        h.tile_size_bytes = usize::from(h.tile_size_bytes_minus_1) + 1;
    }
    Ok(())
}

/// 5.9.13: read_delta_q()
fn read_delta_q(r: &mut BitReader<'_>) -> Result<i32, Error> {
    let delta_coded = r.flag()?;
    if delta_coded { r.su(1 + 6) } else { Ok(0) }
}

/// 5.9.12: quantization_params()
fn quantization_params(r: &mut BitReader<'_>, s: &SequenceHeader, h: &mut FrameHeader) -> Result<(), Error> {
    h.base_q_idx = r.f(8)? as i32;
    h.delta_q_y_dc = read_delta_q(r)?;
    if s.num_planes > 1 {
        if s.separate_uv_delta_q {
            h.diff_uv_delta = r.flag()?;
        }
        h.delta_q_u_dc = read_delta_q(r)?;
        h.delta_q_u_ac = read_delta_q(r)?;
        if h.diff_uv_delta {
            h.delta_q_v_dc = read_delta_q(r)?;
            h.delta_q_v_ac = read_delta_q(r)?;
        } else {
            h.delta_q_v_dc = h.delta_q_u_dc;
            h.delta_q_v_ac = h.delta_q_u_ac;
        }
    }
    h.using_qmatrix = r.flag()?;
    if h.using_qmatrix {
        h.qm_y = r.f(4)? as u8;
        h.qm_u = r.f(4)? as u8;
        if s.separate_uv_delta_q {
            h.qm_v = r.f(4)? as u8;
        } else {
            h.qm_v = h.qm_u;
        }
    }
    Ok(())
}

/// 5.9.14: segmentation_params()
fn segmentation_params(r: &mut BitReader<'_>, h: &mut FrameHeader) -> Result<(), Error> {
    h.segmentation_enabled = r.flag()?;
    if h.segmentation_enabled {
        if h.primary_ref_frame == PRIMARY_REF_NONE {
            h.segmentation_update_map = true;
            h.segmentation_temporal_update = false;
            h.segmentation_update_data = true;
        } else {
            h.segmentation_update_map = r.flag()?;
            if h.segmentation_update_map {
                h.segmentation_temporal_update = r.flag()?;
            }
            h.segmentation_update_data = r.flag()?;
        }
        if h.segmentation_update_data {
            for i in 0..MAX_SEGMENTS {
                for j in 0..SEG_LVL_MAX {
                    let feature_enabled = r.flag()?;
                    h.feature_enabled[i][j] = feature_enabled;
                    let mut clipped_value = 0;
                    if feature_enabled {
                        let bits_to_read = u32::from(SEGMENTATION_FEATURE_BITS[j]);
                        let limit = i32::from(SEGMENTATION_FEATURE_MAX[j]);
                        if SEGMENTATION_FEATURE_SIGNED[j] == 1 {
                            let feature_value = r.su(1 + bits_to_read)?;
                            clipped_value = feature_value.clamp(-limit, limit);
                        } else {
                            let feature_value = r.f(bits_to_read)? as i32;
                            clipped_value = feature_value.clamp(0, limit);
                        }
                    }
                    h.feature_data[i][j] = clipped_value;
                }
            }
        }
    } else {
        h.feature_enabled = [[false; SEG_LVL_MAX]; MAX_SEGMENTS];
        h.feature_data = [[0; SEG_LVL_MAX]; MAX_SEGMENTS];
    }
    h.seg_id_pre_skip = false;
    h.last_active_seg_id = 0;
    for i in 0..MAX_SEGMENTS {
        for j in 0..SEG_LVL_MAX {
            if h.feature_enabled[i][j] {
                h.last_active_seg_id = i as u8;
                if j >= SEG_LVL_REF_FRAME {
                    h.seg_id_pre_skip = true;
                }
            }
        }
    }
    Ok(())
}

/// 5.9.11: loop_filter_params()
fn loop_filter_params(r: &mut BitReader<'_>, s: &SequenceHeader, st: &mut State, h: &mut FrameHeader) -> Result<(), Error> {
    if h.coded_lossless || h.allow_intrabc {
        h.loop_filter_ref_deltas = DEFAULT_REF_DELTAS;
        h.loop_filter_mode_deltas = [0; 2];
        h.loop_filter_delta_enabled = st.loop_filter_delta_enabled;
        return Ok(());
    }
    h.loop_filter_level[0] = r.f(6)? as i32;
    h.loop_filter_level[1] = r.f(6)? as i32;
    if s.num_planes > 1 && (h.loop_filter_level[0] != 0 || h.loop_filter_level[1] != 0) {
        h.loop_filter_level[2] = r.f(6)? as i32;
        h.loop_filter_level[3] = r.f(6)? as i32;
    }
    h.loop_filter_sharpness = r.f(3)? as i32;
    h.loop_filter_delta_enabled = r.flag()?;
    st.loop_filter_delta_enabled = h.loop_filter_delta_enabled;
    if h.loop_filter_delta_enabled {
        h.loop_filter_delta_update = r.flag()?;
        if h.loop_filter_delta_update {
            for i in 0..TOTAL_REFS_PER_FRAME {
                let update_ref_delta = r.flag()?;
                if update_ref_delta {
                    h.loop_filter_ref_deltas[i] = r.su(1 + 6)?;
                }
            }
            for i in 0..2 {
                let update_mode_delta = r.flag()?;
                if update_mode_delta {
                    h.loop_filter_mode_deltas[i] = r.su(1 + 6)?;
                }
            }
        }
    }
    Ok(())
}

/// 5.9.19: cdef_params()
fn cdef_params(r: &mut BitReader<'_>, s: &SequenceHeader, h: &mut FrameHeader) -> Result<(), Error> {
    if h.coded_lossless || h.allow_intrabc || !s.enable_cdef {
        // cdef_bits, the strengths and CdefDamping = 3 are already so.
        return Ok(());
    }
    h.cdef_damping_minus_3 = r.f(2)? as u8;
    h.cdef_damping = i32::from(h.cdef_damping_minus_3) + 3;
    h.cdef_bits = r.f(2)? as u8;
    for i in 0..1usize << h.cdef_bits {
        h.cdef_y_pri_strength[i] = r.f(4)? as i32;
        h.cdef_y_sec_strength[i] = r.f(2)? as i32;
        if h.cdef_y_sec_strength[i] == 3 {
            h.cdef_y_sec_strength[i] += 1;
        }
        if s.num_planes > 1 {
            h.cdef_uv_pri_strength[i] = r.f(4)? as i32;
            h.cdef_uv_sec_strength[i] = r.f(2)? as i32;
            if h.cdef_uv_sec_strength[i] == 3 {
                h.cdef_uv_sec_strength[i] += 1;
            }
        }
    }
    Ok(())
}

/// 5.9.20: lr_params()
fn lr_params(r: &mut BitReader<'_>, s: &SequenceHeader, h: &mut FrameHeader) -> Result<(), Error> {
    if h.all_lossless || h.allow_intrabc || !s.enable_restoration {
        return Ok(());
    }
    for i in 0..s.num_planes.min(3) {
        h.lr_type[i] = r.f(2)? as u8;
        h.frame_restoration_type[i] = REMAP_LR_TYPE[usize::from(h.lr_type[i])];
        if h.frame_restoration_type[i] != RESTORE_NONE {
            h.uses_lr = true;
            if i > 0 {
                h.uses_chroma_lr = true;
            }
        }
    }
    if h.uses_lr {
        if s.use_128x128_superblock {
            h.lr_unit_shift = r.f(1)? as u8;
            h.lr_unit_shift += 1;
        } else {
            h.lr_unit_shift = r.f(1)? as u8;
            if h.lr_unit_shift != 0 {
                h.lr_unit_extra_shift = r.flag()?;
                h.lr_unit_shift += u8::from(h.lr_unit_extra_shift);
            }
        }
        h.loop_restoration_size[0] = RESTORATION_TILESIZE_MAX >> (2 - h.lr_unit_shift);
        if s.subsampling_x != 0 && s.subsampling_y != 0 && h.uses_chroma_lr {
            h.lr_uv_shift = r.f(1)? as u8;
        }
        h.loop_restoration_size[1] = h.loop_restoration_size[0] >> h.lr_uv_shift;
        h.loop_restoration_size[2] = h.loop_restoration_size[0] >> h.lr_uv_shift;
    }
    Ok(())
}

/// 5.9.22: skip_mode_params()
fn skip_mode_params(r: &mut BitReader<'_>, s: &SequenceHeader, st: &State, h: &mut FrameHeader) -> Result<(), Error> {
    if !h.frame_is_intra && h.reference_select && s.enable_order_hint {
        let ref_hint = |i: usize| st.refs[h.ref_frame_idx[i]].ref_order_hint;
        let mut forward: Option<(usize, i32)> = None;
        let mut backward: Option<(usize, i32)> = None;
        for i in 0..REFS_PER_FRAME {
            let hint = ref_hint(i);
            if s.get_relative_dist(hint, h.order_hint) < 0 {
                if forward.is_none_or(|(_, forward_hint)| s.get_relative_dist(hint, forward_hint) > 0) {
                    forward = Some((i, hint));
                }
            } else if s.get_relative_dist(hint, h.order_hint) > 0 && backward.is_none_or(|(_, backward_hint)| s.get_relative_dist(hint, backward_hint) < 0)
            {
                backward = Some((i, hint));
            }
        }
        let mut pair = None;
        if let Some((forward_idx, forward_hint)) = forward {
            if let Some((backward_idx, _)) = backward {
                pair = Some((forward_idx, backward_idx));
            } else {
                let mut second_forward: Option<(usize, i32)> = None;
                for i in 0..REFS_PER_FRAME {
                    let hint = ref_hint(i);
                    if s.get_relative_dist(hint, forward_hint) < 0
                        && second_forward.is_none_or(|(_, second_hint)| s.get_relative_dist(hint, second_hint) > 0)
                    {
                        second_forward = Some((i, hint));
                    }
                }
                if let Some((second_forward_idx, _)) = second_forward {
                    pair = Some((forward_idx, second_forward_idx));
                }
            }
        }
        if let Some((a, b)) = pair {
            h.skip_mode_allowed = true;
            h.skip_mode_frame = [LAST_FRAME + a.min(b) as i8, LAST_FRAME + a.max(b) as i8];
        }
    }
    if h.skip_mode_allowed {
        h.skip_mode_present = r.flag()?;
    }
    Ok(())
}

/// 5.9.24: global_motion_params()
fn global_motion_params(r: &mut BitReader<'_>, h: &mut FrameHeader) -> Result<(), Error> {
    // GmType = IDENTITY and the identity matrix are already in the header.
    if h.frame_is_intra {
        return Ok(());
    }
    for ref_frame in LAST..=ALTREF_FRAME as usize {
        let is_global = r.flag()?;
        let gm_type = if is_global {
            let is_rot_zoom = r.flag()?;
            if is_rot_zoom {
                ROTZOOM
            } else {
                let is_translation = r.flag()?;
                if is_translation { TRANSLATION } else { AFFINE }
            }
        } else {
            IDENTITY
        };
        h.gm_type[ref_frame] = gm_type;
        if gm_type >= ROTZOOM {
            read_global_param(r, h, gm_type, ref_frame, 2)?;
            read_global_param(r, h, gm_type, ref_frame, 3)?;
            if gm_type == AFFINE {
                read_global_param(r, h, gm_type, ref_frame, 4)?;
                read_global_param(r, h, gm_type, ref_frame, 5)?;
            } else {
                h.gm_params[ref_frame][4] = -h.gm_params[ref_frame][3];
                h.gm_params[ref_frame][5] = h.gm_params[ref_frame][2];
            }
        }
        if gm_type >= TRANSLATION {
            read_global_param(r, h, gm_type, ref_frame, 0)?;
            read_global_param(r, h, gm_type, ref_frame, 1)?;
        }
    }
    Ok(())
}

/// 5.9.25: read_global_param( type, ref, idx )
fn read_global_param(r: &mut BitReader<'_>, h: &mut FrameHeader, gm_type: u8, ref_frame: usize, idx: usize) -> Result<(), Error> {
    let mut abs_bits = GM_ABS_ALPHA_BITS;
    let mut prec_bits = GM_ALPHA_PREC_BITS;
    if idx < 2 {
        if gm_type == TRANSLATION {
            abs_bits = GM_ABS_TRANS_ONLY_BITS - i32::from(!h.allow_high_precision_mv);
            prec_bits = GM_TRANS_ONLY_PREC_BITS - i32::from(!h.allow_high_precision_mv);
        } else {
            abs_bits = GM_ABS_TRANS_BITS;
            prec_bits = GM_TRANS_PREC_BITS;
        }
    }
    let prec_diff = WARPEDMODEL_PREC_BITS - prec_bits;
    let round = if idx % 3 == 2 { 1 << WARPEDMODEL_PREC_BITS } else { 0 };
    let sub = if idx % 3 == 2 { 1 << prec_bits } else { 0 };
    let mx = 1 << abs_bits;
    let reference = (h.prev_gm_params[ref_frame][idx] >> prec_diff) - sub;
    h.gm_params[ref_frame][idx] = (decode_signed_subexp_with_ref(r, -mx, mx + 1, reference)? << prec_diff) + round;
    Ok(())
}

/// 5.9.26: decode_signed_subexp_with_ref( low, high, r )
fn decode_signed_subexp_with_ref(r: &mut BitReader<'_>, low: i32, high: i32, reference: i32) -> Result<i32, Error> {
    let x = decode_unsigned_subexp_with_ref(r, high - low, reference - low)?;
    Ok(x + low)
}

/// 5.9.27: decode_unsigned_subexp_with_ref( mx, r )
fn decode_unsigned_subexp_with_ref(r: &mut BitReader<'_>, mx: i32, reference: i32) -> Result<i32, Error> {
    let v = decode_subexp(r, mx)?;
    if (reference << 1) <= mx {
        Ok(inverse_recenter(reference, v))
    } else {
        Ok(mx - 1 - inverse_recenter(mx - 1 - reference, v))
    }
}

/// 5.9.28: decode_subexp( numSyms ). Assumes numSyms >= 1.
fn decode_subexp(r: &mut BitReader<'_>, num_syms: i32) -> Result<i32, Error> {
    let mut i = 0;
    let mut mk = 0;
    let k = 3;
    loop {
        let b2 = if i != 0 { k + i - 1 } else { k };
        let a = 1 << b2;
        if num_syms <= mk + 3 * a {
            let subexp_final_bits = r.ns((num_syms - mk).max(1) as u32)? as i32;
            return Ok(subexp_final_bits + mk);
        }
        let subexp_more_bits = r.flag()?;
        if subexp_more_bits {
            i += 1;
            mk += a;
        } else {
            let subexp_bits = r.f(b2 as u32)? as i32;
            return Ok(subexp_bits + mk);
        }
    }
}

/// 5.9.29: inverse_recenter( r, v )
fn inverse_recenter(r: i32, v: i32) -> i32 {
    if v > 2 * r {
        v
    } else if v & 1 != 0 {
        r - ((v + 1) >> 1)
    } else {
        r + (v >> 1)
    }
}

/// 5.9.30: film_grain_params()
fn film_grain_params(r: &mut BitReader<'_>, s: &SequenceHeader, st: &State, h: &mut FrameHeader) -> Result<(), Error> {
    // reset_grain_params(): the header begins with everything zeroed.
    if !s.film_grain_params_present || (!h.show_frame && !h.showable_frame) {
        return Ok(());
    }
    let apply_grain = r.flag()?;
    if !apply_grain {
        return Ok(());
    }
    let mut g = FilmGrainParams { apply_grain, ..FilmGrainParams::default() };
    g.grain_seed = r.f(16)? as u16;
    if h.frame_type == INTER_FRAME {
        g.update_grain = r.flag()?;
    } else {
        g.update_grain = true;
    }
    if !g.update_grain {
        let film_grain_params_ref_idx = r.f(3)? as usize;
        // Requirement in 6.8.20: the slot is one of the picture's references (which are all valid).
        if !h.ref_frame_idx.contains(&film_grain_params_ref_idx) {
            return Err(Error::Invalid("film_grain_params_ref_idx"));
        }
        // load_grain_params(): everything except grain_seed comes from the slot, also
        // apply_grain and update_grain as they were saved.
        let temp_grain_seed = g.grain_seed;
        h.film_grain_params = st.refs[film_grain_params_ref_idx].film_grain_params.clone();
        h.film_grain_params.grain_seed = temp_grain_seed;
        h.film_grain_params_ref_idx = Some(film_grain_params_ref_idx as u8);
        return Ok(());
    }
    g.num_y_points = r.f(4)? as u8;
    // Requirements in 6.8.20 here and below: the number of points, and that they are in increasing order.
    if g.num_y_points > 14 {
        return Err(Error::Invalid("num_y_points"));
    }
    for i in 0..usize::from(g.num_y_points) {
        g.point_y_value[i] = r.f(8)? as u8;
        if i > 0 && g.point_y_value[i] <= g.point_y_value[i - 1] {
            return Err(Error::Invalid("point_y_value"));
        }
        g.point_y_scaling[i] = r.f(8)? as u8;
    }
    if !s.mono_chrome {
        g.chroma_scaling_from_luma = r.flag()?;
    }
    if s.mono_chrome || g.chroma_scaling_from_luma || (s.subsampling_x == 1 && s.subsampling_y == 1 && g.num_y_points == 0) {
        g.num_cb_points = 0;
        g.num_cr_points = 0;
    } else {
        g.num_cb_points = r.f(4)? as u8;
        if g.num_cb_points > 10 {
            return Err(Error::Invalid("num_cb_points"));
        }
        for i in 0..usize::from(g.num_cb_points) {
            g.point_cb_value[i] = r.f(8)? as u8;
            if i > 0 && g.point_cb_value[i] <= g.point_cb_value[i - 1] {
                return Err(Error::Invalid("point_cb_value"));
            }
            g.point_cb_scaling[i] = r.f(8)? as u8;
        }
        g.num_cr_points = r.f(4)? as u8;
        if g.num_cr_points > 10 {
            return Err(Error::Invalid("num_cr_points"));
        }
        // With 4:2:0 both chroma planes get grain, or neither of them.
        if s.subsampling_x == 1 && s.subsampling_y == 1 && (g.num_cb_points == 0) != (g.num_cr_points == 0) {
            return Err(Error::Invalid("num_cr_points"));
        }
        for i in 0..usize::from(g.num_cr_points) {
            g.point_cr_value[i] = r.f(8)? as u8;
            if i > 0 && g.point_cr_value[i] <= g.point_cr_value[i - 1] {
                return Err(Error::Invalid("point_cr_value"));
            }
            g.point_cr_scaling[i] = r.f(8)? as u8;
        }
    }
    g.grain_scaling_minus_8 = r.f(2)? as u8;
    g.ar_coeff_lag = r.f(2)? as u8;
    let num_pos_luma = 2 * usize::from(g.ar_coeff_lag) * (usize::from(g.ar_coeff_lag) + 1);
    let num_pos_chroma;
    if g.num_y_points != 0 {
        num_pos_chroma = num_pos_luma + 1;
        for i in 0..num_pos_luma {
            g.ar_coeffs_y_plus_128[i] = r.f(8)? as u8;
        }
    } else {
        num_pos_chroma = num_pos_luma;
    }
    if g.chroma_scaling_from_luma || g.num_cb_points != 0 {
        for i in 0..num_pos_chroma {
            g.ar_coeffs_cb_plus_128[i] = r.f(8)? as u8;
        }
    }
    if g.chroma_scaling_from_luma || g.num_cr_points != 0 {
        for i in 0..num_pos_chroma {
            g.ar_coeffs_cr_plus_128[i] = r.f(8)? as u8;
        }
    }
    g.ar_coeff_shift_minus_6 = r.f(2)? as u8;
    g.grain_scale_shift = r.f(2)? as u8;
    if g.num_cb_points != 0 {
        g.cb_mult = r.f(8)? as u8;
        g.cb_luma_mult = r.f(8)? as u8;
        g.cb_offset = r.f(9)? as u16;
    }
    if g.num_cr_points != 0 {
        g.cr_mult = r.f(8)? as u8;
        g.cr_luma_mult = r.f(8)? as u8;
        g.cr_offset = r.f(9)? as u16;
    }
    g.overlap_flag = r.flag()?;
    g.clip_to_restricted_range = r.flag()?;
    h.film_grain_params = g;
    Ok(())
}

/// 7.20: reference frame update process, the part that is header state.
pub(super) fn reference_frame_update(st: &mut State, h: &FrameHeader) {
    if h.show_existing_frame || h.refresh_frame_flags == 0 {
        // show_existing_frame is handled when the header is read.
        return;
    }
    let s = &h.seq;
    let slot = Arc::new(RefSlot {
        ref_valid: true,
        ref_frame_id: h.current_frame_id,
        ref_upscaled_width: h.upscaled_width,
        ref_frame_width: h.frame_width,
        ref_frame_height: h.frame_height,
        ref_render_width: h.render_width,
        ref_render_height: h.render_height,
        ref_mi_cols: h.mi_cols,
        ref_mi_rows: h.mi_rows,
        ref_frame_type: h.frame_type,
        ref_subsampling_x: s.subsampling_x,
        ref_subsampling_y: s.subsampling_y,
        ref_bit_depth: s.bit_depth,
        ref_order_hint: h.order_hint,
        saved_order_hints: h.order_hints,
        saved_gm_params: h.gm_params,
        loop_filter_ref_deltas: h.loop_filter_ref_deltas,
        loop_filter_mode_deltas: h.loop_filter_mode_deltas,
        feature_enabled: h.feature_enabled,
        feature_data: h.feature_data,
        film_grain_params: h.film_grain_params.clone(),
        showable_frame: h.showable_frame,
        mono_chrome: s.mono_chrome,
        seq_profile: s.seq_profile,
    });
    for i in 0..NUM_REF_FRAMES {
        if (h.refresh_frame_flags >> i) & 1 == 0 {
            continue;
        }
        if s.film_grain_params_present {
            st.refs[i] = slot.clone();
        } else {
            // save_grain_params is not run: the slot keeps its own grain values.
            let mut own = (*slot).clone();
            own.film_grain_params = st.refs[i].film_grain_params.clone();
            st.refs[i] = Arc::new(own);
        }
    }
}

/// 5.8: metadata that is useful to the decoder.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Metadata {
    /// 5.8.3: metadata_hdr_cll()
    HdrCll { max_cll: u16, max_fall: u16 },
    /// 5.8.4: metadata_hdr_mdcv(). Indexes 0, 1, 2 are red, green and blue.
    HdrMdcv {
        primary_chromaticity_x: [u16; 3],
        primary_chromaticity_y: [u16; 3],
        white_point_chromaticity_x: u16,
        white_point_chromaticity_y: u16,
        luminance_max: u32,
        luminance_min: u32,
    },
    /// 5.8.2: metadata_itut_t35(), raw: itu_t_t35_country_code, the extension byte
    /// if the country code is 0xFF, and then itu_t_t35_payload_bytes without the OBU's
    /// trailing bits.
    ItutT35(Arc<[u8]>),
    /// 5.8.5: read and discarded.
    Scalability,
    /// 5.8.7: read and discarded.
    Timecode,
    /// A metadata_type that the standard does not describe.
    Unknown(u32),
}

/// 5.8.1: metadata_obu()
pub(super) fn metadata_obu(payload: &[u8]) -> Result<Metadata, Error> {
    let mut r = BitReader::new(payload);
    let metadata_type = r.leb128()?;
    match u8::try_from(metadata_type) {
        Ok(METADATA_TYPE_ITUT_T35) => {
            let start = r.position() / 8;
            let itu_t_t35_country_code = r.f(8)?;
            if itu_t_t35_country_code == 0xFF {
                r.f(8)?; // itu_t_t35_country_code_extension_byte
            }
            // 5.8.2: the last byte with content is the last one that is not zero, and
            // it carries the trailing one bit.
            let mut end = payload.len();
            while end > r.position() / 8 && payload[end - 1] == 0 {
                end -= 1;
            }
            if end > r.position() / 8 && payload[end - 1] == 0x80 {
                end -= 1;
            }
            Ok(Metadata::ItutT35(payload[start..end].into()))
        }
        Ok(METADATA_TYPE_HDR_CLL) => Ok(Metadata::HdrCll { max_cll: r.f(16)? as u16, max_fall: r.f(16)? as u16 }),
        Ok(METADATA_TYPE_HDR_MDCV) => {
            let mut primary_chromaticity_x = [0; 3];
            let mut primary_chromaticity_y = [0; 3];
            for i in 0..3 {
                primary_chromaticity_x[i] = r.f(16)? as u16;
                primary_chromaticity_y[i] = r.f(16)? as u16;
            }
            Ok(Metadata::HdrMdcv {
                primary_chromaticity_x,
                primary_chromaticity_y,
                white_point_chromaticity_x: r.f(16)? as u16,
                white_point_chromaticity_y: r.f(16)? as u16,
                luminance_max: r.f(32)?,
                luminance_min: r.f(32)?,
            })
        }
        Ok(METADATA_TYPE_SCALABILITY) => {
            // 5.8.5: metadata_scalability()
            let scalability_mode_idc = r.f(8)?;
            if scalability_mode_idc == SCALABILITY_SS {
                scalability_structure(&mut r)?;
            }
            Ok(Metadata::Scalability)
        }
        Ok(METADATA_TYPE_TIMECODE) => {
            metadata_timecode(&mut r)?;
            Ok(Metadata::Timecode)
        }
        _ => Ok(Metadata::Unknown(metadata_type)),
    }
}

/// 5.8.6: scalability_structure()
fn scalability_structure(r: &mut BitReader<'_>) -> Result<(), Error> {
    let spatial_layers_cnt_minus_1 = r.f(2)?;
    let spatial_layer_dimensions_present_flag = r.flag()?;
    let spatial_layer_description_present_flag = r.flag()?;
    let temporal_group_description_present_flag = r.flag()?;
    r.f(3)?; // scalability_structure_reserved_3bits
    if spatial_layer_dimensions_present_flag {
        for _ in 0..=spatial_layers_cnt_minus_1 {
            r.f(16)?; // spatial_layer_max_width
            r.f(16)?; // spatial_layer_max_height
        }
    }
    if spatial_layer_description_present_flag {
        for _ in 0..=spatial_layers_cnt_minus_1 {
            r.f(8)?; // spatial_layer_ref_id
        }
    }
    if temporal_group_description_present_flag {
        let temporal_group_size = r.f(8)?;
        for _ in 0..temporal_group_size {
            r.f(3)?; // temporal_group_temporal_id
            r.f(1)?; // temporal_group_temporal_switching_up_point_flag
            r.f(1)?; // temporal_group_spatial_switching_up_point_flag
            let temporal_group_ref_cnt = r.f(3)?;
            for _ in 0..temporal_group_ref_cnt {
                r.f(8)?; // temporal_group_ref_pic_diff
            }
        }
    }
    Ok(())
}

/// 5.8.7: metadata_timecode()
fn metadata_timecode(r: &mut BitReader<'_>) -> Result<(), Error> {
    r.f(5)?; // counting_type
    let full_timestamp_flag = r.flag()?;
    r.f(1)?; // discontinuity_flag
    r.f(1)?; // cnt_dropped_flag
    r.f(9)?; // n_frames
    if full_timestamp_flag {
        r.f(6)?; // seconds_value
        r.f(6)?; // minutes_value
        r.f(5)?; // hours_value
    } else {
        let seconds_flag = r.flag()?;
        if seconds_flag {
            r.f(6)?; // seconds_value
            let minutes_flag = r.flag()?;
            if minutes_flag {
                r.f(6)?; // minutes_value
                let hours_flag = r.flag()?;
                if hours_flag {
                    r.f(5)?; // hours_value
                }
            }
        }
    }
    let time_offset_length = r.f(5)?;
    if time_offset_length > 0 {
        r.f(time_offset_length)?; // time_offset_value
    }
    Ok(())
}
