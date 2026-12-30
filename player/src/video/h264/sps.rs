//! Sequence parameter set (ITU-T H.264, 7.3.2.1.1 and Annex E).
use super::bits::{Bits, Fault, Res};
use crate::video::Raw;

/// Largest picture side in macroblocks (level 6.2).
const MAX_MBS_SIDE: u32 = 1055;
const MAX_MBS: u32 = 139_264;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Sps {
    pub profile_idc: u8,
    /// constraint_set0_flag to constraint_set5_flag in bits 7 to 2.
    pub constraint_flags: u8,
    pub level_idc: u8,
    pub id: u8,
    pub chroma_format_idc: u8,
    pub separate_colour_plane: bool,
    pub bit_depth_luma: u8,
    pub bit_depth_chroma: u8,
    pub qpprime_y_zero_transform_bypass: bool,
    pub scaling_matrix_present: bool,
    pub scaling: ScalingLists,
    pub log2_max_frame_num: u8,
    pub pic_order_cnt_type: u8,
    pub log2_max_pic_order_cnt_lsb: u8,
    pub delta_pic_order_always_zero: bool,
    pub offset_for_non_ref_pic: i32,
    pub offset_for_top_to_bottom_field: i32,
    pub offset_for_ref_frame: Vec<i32>,
    pub max_num_ref_frames: u8,
    pub gaps_in_frame_num_value_allowed: bool,
    pub pic_width_in_mbs: u32,
    pub pic_height_in_map_units: u32,
    pub frame_mbs_only: bool,
    pub mb_adaptive_frame_field: bool,
    pub direct_8x8_inference: bool,
    pub frame_cropping: bool,
    /// Left, right, top, bottom, in the units of the stream.
    pub crop: [u32; 4],
    pub vui: Option<Vui>,
    /// The NAL unit it was read from, for hardware that wants it that way.
    pub raw: Raw,
}

/// The scaling lists in the order of the stream (zigzag), after the rules for
/// lists that are not sent (table 7-2).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScalingLists {
    /// Intra Y, Cb, Cr and inter Y, Cb, Cr.
    pub l4x4: [[u8; 16]; 6],
    /// Intra Y, inter Y, and for 4:4:4 also Cb and Cr in the same way.
    pub l8x8: [[u8; 64]; 6],
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Vui {
    pub aspect_ratio_info_present: bool,
    pub aspect_ratio_idc: u8,
    /// The shape of the pixel, width:height. (0, 0) if it is not given.
    pub sar: (u16, u16),
    pub overscan_appropriate: Option<bool>,
    pub video_signal_type_present: bool,
    pub video_format: u8,
    pub full_range: bool,
    pub colour_description_present: bool,
    pub colour_primaries: u8,
    pub transfer_characteristics: u8,
    pub matrix_coefficients: u8,
    /// chroma_sample_loc_type for the top and bottom field.
    pub chroma_loc: Option<(u8, u8)>,
    pub timing: Option<Timing>,
    pub nal_hrd: Option<Hrd>,
    pub vcl_hrd: Option<Hrd>,
    pub low_delay_hrd: bool,
    pub pic_struct_present: bool,
    pub restriction: Option<Restriction>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Timing {
    pub num_units_in_tick: u32,
    pub time_scale: u32,
    pub fixed_frame_rate: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Hrd {
    pub bit_rate_scale: u8,
    pub cpb_size_scale: u8,
    /// bit_rate_value_minus1, cpb_size_value_minus1 and cbr_flag per buffer.
    pub cpb: Vec<(u32, u32, bool)>,
    pub initial_cpb_removal_delay_length: u8,
    pub cpb_removal_delay_length: u8,
    pub dpb_output_delay_length: u8,
    pub time_offset_length: u8,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Restriction {
    pub motion_vectors_over_pic_boundaries: bool,
    pub max_bytes_per_pic_denom: u8,
    pub max_bits_per_mb_denom: u8,
    pub log2_max_mv_length_horizontal: u8,
    pub log2_max_mv_length_vertical: u8,
    pub max_num_reorder_frames: u32,
    pub max_dec_frame_buffering: u32,
}

const DEFAULT_4X4: [[u8; 16]; 2] = [
    [6, 13, 13, 20, 20, 20, 28, 28, 28, 28, 32, 32, 32, 37, 37, 42],
    [10, 14, 14, 20, 20, 20, 24, 24, 24, 24, 27, 27, 27, 30, 30, 34],
];

const DEFAULT_8X8: [[u8; 64]; 2] = [
    [
        6, 10, 10, 13, 11, 13, 16, 16, 16, 16, 18, 18, 18, 18, 18, 23, 23, 23, 23, 23, 23, 25, 25, 25, 25, 25, 25,
        25, 27, 27, 27, 27, 27, 27, 27, 27, 29, 29, 29, 29, 29, 29, 29, 31, 31, 31, 31, 31, 31, 33, 33, 33, 33, 33,
        36, 36, 36, 36, 38, 38, 38, 40, 40, 42,
    ],
    [
        9, 13, 13, 15, 13, 15, 17, 17, 17, 17, 19, 19, 19, 19, 19, 21, 21, 21, 21, 21, 21, 22, 22, 22, 22, 22, 22,
        22, 24, 24, 24, 24, 24, 24, 24, 24, 25, 25, 25, 25, 25, 25, 25, 27, 27, 27, 27, 27, 27, 28, 28, 28, 28, 28,
        30, 30, 30, 30, 32, 32, 32, 33, 33, 35,
    ],
];

/// The shape of the pixel for aspect_ratio_idc 1 to 16 (table E-1).
const SAR: [(u16, u16); 17] = [
    (0, 0), (1, 1), (12, 11), (10, 11), (16, 11), (40, 33), (24, 11), (20, 11), (32, 11), (80, 33), (18, 11),
    (15, 11), (64, 33), (160, 99), (4, 3), (3, 2), (2, 1),
];

impl ScalingLists {
    /// Flat_4x4_16 and Flat_8x8_16.
    pub const FLAT: Self = Self { l4x4: [[16; 16]; 6], l8x8: [[16; 64]; 6] };

    /// Reads the lists. `count` is how many there can be in the stream and
    /// `seq` is the sequence's lists when rule B applies, otherwise rule A.
    pub(super) fn parse(bits: &mut Bits, count: usize, seq: Option<&Self>) -> Res<Self> {
        let mut lists = Self::FLAT;
        for i in 0..12 {
            let present = i < count && bits.flag()?;
            if i < 6 {
                let mut list = [0; 16];
                lists.l4x4[i] = match present {
                    true if scaling_list(bits, &mut list)? => DEFAULT_4X4[i / 3],
                    true => list,
                    false if i % 3 != 0 => lists.l4x4[i - 1],
                    false => seq.map_or(DEFAULT_4X4[i / 3], |s| s.l4x4[i]),
                };
            } else {
                let j = i - 6;
                let mut list = [0; 64];
                lists.l8x8[j] = match present {
                    true if scaling_list(bits, &mut list)? => DEFAULT_8X8[j % 2],
                    true => list,
                    false if j >= 2 => lists.l8x8[j - 2],
                    false => seq.map_or(DEFAULT_8X8[j], |s| s.l8x8[j]),
                };
            }
        }
        Ok(lists)
    }
}

/// scaling_list() in 7.3.2.1.1.1. True means: use the default list.
fn scaling_list(bits: &mut Bits, list: &mut [u8]) -> Res<bool> {
    let (mut last, mut next) = (8i32, 8i32);
    for j in 0..list.len() {
        if next != 0 {
            let delta = bits.se_range(-128, 127, "delta_scale")?;
            next = (last + delta + 256) % 256;
            if j == 0 && next == 0 {
                return Ok(true);
            }
        }
        if next != 0 {
            last = next;
        }
        list[j] = last as u8;
    }
    Ok(false)
}

impl Sps {
    /// Parses a whole NAL unit of type 7, with its header.
    pub fn parse(nal: &[u8]) -> Res<Self> {
        let mut bits = Bits::new(nal.get(1..).ok_or(Fault::End)?);
        let b = &mut bits;
        let profile_idc = b.bits(8)? as u8;
        let constraint_flags = b.bits(8)? as u8;
        let level_idc = b.bits(8)? as u8;
        let id = b.ue_max(31, "seq_parameter_set_id")? as u8;
        let mut sps = Sps {
            raw: nal.into(),
            profile_idc,
            constraint_flags,
            level_idc,
            id,
            chroma_format_idc: 1,
            separate_colour_plane: false,
            bit_depth_luma: 8,
            bit_depth_chroma: 8,
            qpprime_y_zero_transform_bypass: false,
            scaling_matrix_present: false,
            scaling: ScalingLists::FLAT,
            log2_max_frame_num: 4,
            pic_order_cnt_type: 0,
            log2_max_pic_order_cnt_lsb: 4,
            delta_pic_order_always_zero: false,
            offset_for_non_ref_pic: 0,
            offset_for_top_to_bottom_field: 0,
            offset_for_ref_frame: Vec::new(),
            max_num_ref_frames: 0,
            gaps_in_frame_num_value_allowed: false,
            pic_width_in_mbs: 0,
            pic_height_in_map_units: 0,
            frame_mbs_only: true,
            mb_adaptive_frame_field: false,
            direct_8x8_inference: false,
            frame_cropping: false,
            crop: [0; 4],
            vui: None,
        };
        if matches!(profile_idc, 100 | 110 | 122 | 244 | 44 | 83 | 86 | 118 | 128 | 138 | 139 | 134 | 135) {
            sps.chroma_format_idc = b.ue_max(3, "chroma_format_idc")? as u8;
            if sps.chroma_format_idc == 3 {
                sps.separate_colour_plane = b.flag()?;
            }
            sps.bit_depth_luma = 8 + b.ue_max(6, "bit_depth_luma_minus8")? as u8;
            sps.bit_depth_chroma = 8 + b.ue_max(6, "bit_depth_chroma_minus8")? as u8;
            sps.qpprime_y_zero_transform_bypass = b.flag()?;
            sps.scaling_matrix_present = b.flag()?;
            if sps.scaling_matrix_present {
                let count = if sps.chroma_format_idc == 3 { 12 } else { 8 };
                sps.scaling = ScalingLists::parse(b, count, None)?;
            }
        }
        sps.log2_max_frame_num = 4 + b.ue_max(12, "log2_max_frame_num_minus4")? as u8;
        sps.pic_order_cnt_type = b.ue_max(2, "pic_order_cnt_type")? as u8;
        if sps.pic_order_cnt_type == 0 {
            sps.log2_max_pic_order_cnt_lsb = 4 + b.ue_max(12, "log2_max_pic_order_cnt_lsb_minus4")? as u8;
        } else if sps.pic_order_cnt_type == 1 {
            sps.delta_pic_order_always_zero = b.flag()?;
            sps.offset_for_non_ref_pic = b.se_range(-i32::MAX, i32::MAX, "offset_for_non_ref_pic")?;
            sps.offset_for_top_to_bottom_field = b.se_range(-i32::MAX, i32::MAX, "offset_for_top_to_bottom_field")?;
            let count = b.ue_max(255, "num_ref_frames_in_pic_order_cnt_cycle")?;
            for _ in 0..count {
                sps.offset_for_ref_frame.push(b.se_range(-i32::MAX, i32::MAX, "offset_for_ref_frame")?);
            }
        }
        sps.max_num_ref_frames = b.ue_max(16, "max_num_ref_frames")? as u8;
        sps.gaps_in_frame_num_value_allowed = b.flag()?;
        sps.pic_width_in_mbs = 1 + b.ue_max(MAX_MBS_SIDE - 1, "pic_width_in_mbs_minus1")?;
        sps.pic_height_in_map_units = 1 + b.ue_max(MAX_MBS_SIDE - 1, "pic_height_in_map_units_minus1")?;
        sps.frame_mbs_only = b.flag()?;
        if !sps.frame_mbs_only {
            sps.mb_adaptive_frame_field = b.flag()?;
        }
        if sps.mb_height() > MAX_MBS_SIDE || sps.mb_width() * sps.mb_height() > MAX_MBS {
            return Err(Fault::Unsupported("picture size"));
        }
        sps.direct_8x8_inference = b.flag()?;
        sps.frame_cropping = b.flag()?;
        if sps.frame_cropping {
            for edge in &mut sps.crop {
                *edge = b.ue_max(MAX_MBS_SIDE * 16, "frame_crop_offset")?;
            }
            let (unit_x, unit_y) = sps.crop_unit();
            let (width, height) = sps.coded_size();
            if unit_x * (sps.crop[0] + sps.crop[1]) >= width || unit_y * (sps.crop[2] + sps.crop[3]) >= height {
                return Err(Fault::Invalid("frame_crop_offset"));
            }
        }
        if b.flag()? {
            sps.vui = Some(Vui::parse(b)?);
        }
        Ok(sps)
    }

    pub fn constraint_set(&self, n: u32) -> bool {
        self.constraint_flags >> (7 - n) & 1 != 0
    }

    /// What we cannot decode, although it could be parsed.
    pub fn unsupported(&self) -> Option<&'static str> {
        if self.separate_colour_plane {
            Some("4:4:4 and the colors separately (separate_colour_plane)")
        } else if self.bit_depth_luma != self.bit_depth_chroma {
            Some("different bit depths for luma and chroma")
        } else if self.bit_depth_luma > 10 {
            Some("more than 10 bits")
        } else {
            None
        }
    }

    /// ChromaArrayType.
    pub fn chroma_array_type(&self) -> u8 {
        if self.separate_colour_plane { 0 } else { self.chroma_format_idc }
    }

    /// PicWidthInMbs.
    pub fn mb_width(&self) -> u32 {
        self.pic_width_in_mbs
    }

    /// FrameHeightInMbs.
    pub fn mb_height(&self) -> u32 {
        self.pic_height_in_map_units * if self.frame_mbs_only { 1 } else { 2 }
    }

    /// The whole coded picture in pixels.
    pub fn coded_size(&self) -> (u32, u32) {
        (self.mb_width() * 16, self.mb_height() * 16)
    }

    fn crop_unit(&self) -> (u32, u32) {
        let (x, y) = match self.chroma_array_type() {
            1 => (2, 2),
            2 => (2, 1),
            _ => (1, 1),
        };
        (x, y * if self.frame_mbs_only { 1 } else { 2 })
    }

    /// The part to be shown: x, y, width and height in pixels.
    pub fn visible(&self) -> (u32, u32, u32, u32) {
        let (unit_x, unit_y) = self.crop_unit();
        let (width, height) = self.coded_size();
        let [left, right, top, bottom] = self.crop;
        (unit_x * left, unit_y * top, width - unit_x * (left + right), height - unit_y * (top + bottom))
    }

    /// MaxFrameNum.
    pub fn max_frame_num(&self) -> u32 {
        1 << self.log2_max_frame_num
    }

    /// MaxDpbFrames: this many frames fit in the decoded picture buffer at this
    /// level (table A-1).
    pub fn max_dpb_frames(&self) -> u32 {
        let level_1b = self.level_idc == 11 && self.constraint_set(3) && matches!(self.profile_idc, 66 | 77 | 88);
        let mbs = match self.level_idc {
            9 | 10 => 396,
            11 if level_1b => 396,
            11 => 900,
            12 | 13 | 20 => 2376,
            21 => 4752,
            22 | 30 => 8100,
            31 => 18_000,
            32 => 20_480,
            40 | 41 => 32_768,
            42 => 34_816,
            50 => 110_400,
            51 | 52 => 184_320,
            // Unknown level: assume the largest.
            _ => 696_320,
        };
        (mbs / (self.mb_width() * self.mb_height())).clamp(1, 16)
    }

    /// The size of the decoded picture buffer in frames: max_dec_frame_buffering if it
    /// is in the stream, otherwise the limit of the level. Never less than the number of
    /// reference frames.
    pub fn dpb_frames(&self) -> u32 {
        let restriction = self.vui.as_ref().and_then(|v| v.restriction);
        let size = restriction.map_or(self.max_dpb_frames(), |r| r.max_dec_frame_buffering);
        size.clamp(u32::from(self.max_num_ref_frames).max(1), 16)
    }

    /// How many frames can come before a picture in the stream but
    /// be shown after it (max_num_reorder_frames, E.2.1).
    pub fn reorder_frames(&self) -> u32 {
        if self.pic_order_cnt_type == 2 {
            // The display order is the decoding order.
            return 0;
        }
        if let Some(restriction) = self.vui.as_ref().and_then(|v| v.restriction) {
            return restriction.max_num_reorder_frames.min(self.dpb_frames());
        }
        let intra_only = matches!(self.profile_idc, 44 | 86 | 100 | 110 | 122 | 244) && self.constraint_set(3);
        if intra_only { 0 } else { self.dpb_frames() }
    }

    /// Frames per second as numerator and denominator, if the time is in
    /// the stream: time_scale / (2 * num_units_in_tick).
    pub fn frame_rate(&self) -> Option<(u32, u32)> {
        let timing = self.vui.as_ref()?.timing?;
        let known = timing.num_units_in_tick > 0 && timing.time_scale > 0;
        known.then_some((timing.time_scale, timing.num_units_in_tick.saturating_mul(2)))
    }
}

impl Vui {
    fn parse(b: &mut Bits) -> Res<Self> {
        let mut vui =
            Vui { video_format: 5, colour_primaries: 2, transfer_characteristics: 2, matrix_coefficients: 2, ..Vui::default() };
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
                vui.matrix_coefficients = b.bits(8)? as u8;
            }
        }
        if b.flag()? {
            let top = b.ue_max(5, "chroma_sample_loc_type_top_field")? as u8;
            vui.chroma_loc = Some((top, b.ue_max(5, "chroma_sample_loc_type_bottom_field")? as u8));
        }
        if b.flag()? {
            vui.timing = Some(Timing { num_units_in_tick: b.bits(32)?, time_scale: b.bits(32)?, fixed_frame_rate: b.flag()? });
        }
        if b.flag()? {
            vui.nal_hrd = Some(Hrd::parse(b)?);
        }
        if b.flag()? {
            vui.vcl_hrd = Some(Hrd::parse(b)?);
        }
        if vui.nal_hrd.is_some() || vui.vcl_hrd.is_some() {
            vui.low_delay_hrd = b.flag()?;
        }
        vui.pic_struct_present = b.flag()?;
        if b.flag()? {
            vui.restriction = Some(Restriction {
                motion_vectors_over_pic_boundaries: b.flag()?,
                max_bytes_per_pic_denom: b.ue_max(16, "max_bytes_per_pic_denom")? as u8,
                max_bits_per_mb_denom: b.ue_max(16, "max_bits_per_mb_denom")? as u8,
                log2_max_mv_length_horizontal: b.ue_max(16, "log2_max_mv_length_horizontal")? as u8,
                log2_max_mv_length_vertical: b.ue_max(16, "log2_max_mv_length_vertical")? as u8,
                max_num_reorder_frames: b.ue()?,
                max_dec_frame_buffering: b.ue()?,
            });
        }
        Ok(vui)
    }

    /// CpbDpbDelaysPresentFlag.
    pub fn hrd(&self) -> Option<&Hrd> {
        self.nal_hrd.as_ref().or(self.vcl_hrd.as_ref())
    }
}

impl Hrd {
    fn parse(b: &mut Bits) -> Res<Self> {
        let count = 1 + b.ue_max(31, "cpb_cnt_minus1")?;
        let bit_rate_scale = b.bits(4)? as u8;
        let cpb_size_scale = b.bits(4)? as u8;
        let mut cpb = Vec::with_capacity(count as usize);
        for _ in 0..count {
            cpb.push((b.ue()?, b.ue()?, b.flag()?));
        }
        Ok(Hrd {
            bit_rate_scale,
            cpb_size_scale,
            cpb,
            initial_cpb_removal_delay_length: 1 + b.bits(5)? as u8,
            cpb_removal_delay_length: 1 + b.bits(5)? as u8,
            dpb_output_delay_length: 1 + b.bits(5)? as u8,
            time_offset_length: b.bits(5)? as u8,
        })
    }
}
