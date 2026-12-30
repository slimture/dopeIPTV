//! Slice header (ITU-T H.264, 7.3.3).
use super::bits::{Bits, Fault, Res};
use super::pps::Pps;
use super::sps::Sps;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SliceType {
    P,
    B,
    I,
    Sp,
    Si,
}

impl SliceType {
    pub fn intra(self) -> bool {
        matches!(self, SliceType::I | SliceType::Si)
    }
}

/// A modification of a reference list (ref_pic_list_modification).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Modification {
    /// modification_of_pic_nums_idc 0, with abs_diff_pic_num_minus1.
    Subtract(u32),
    /// modification_of_pic_nums_idc 1, with abs_diff_pic_num_minus1.
    Add(u32),
    /// modification_of_pic_nums_idc 2, with long_term_pic_num.
    LongTerm(u32),
}

/// memory_management_control_operation 1 to 6.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mmco {
    /// 1: a short-term reference is released (difference_of_pic_nums_minus1).
    ForgetShort(u32),
    /// 2: a long-term reference is released (long_term_pic_num).
    ForgetLong(u32),
    /// 3: a short-term reference becomes long-term (difference_of_pic_nums_minus1,
    /// long_term_frame_idx).
    ShortToLong(u32, u32),
    /// 4: highest long-term index (max_long_term_frame_idx_plus1).
    MaxLongIndex(u32),
    /// 5: all references are released.
    Reset,
    /// 6: this picture becomes long-term (long_term_frame_idx).
    CurrentToLong(u32),
}

/// dec_ref_pic_marking: what happens to the references after the picture.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Marking {
    /// The picture is not a reference.
    None,
    Idr { no_output_of_prior_pics: bool, long_term_reference: bool },
    /// The oldest short-term reference drops out when it is full.
    SlidingWindow,
    Adaptive(Vec<Mmco>),
}

/// Weights for a position in a reference list. `None` means that nothing
/// is in the stream: weight 1 and offset 0.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Weight {
    /// Weight and offset.
    pub luma: Option<(i8, i8)>,
    /// Weight and offset for Cb and for Cr.
    pub chroma: Option<[(i8, i8); 2]>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WeightTable {
    pub luma_log2_weight_denom: u8,
    pub chroma_log2_weight_denom: u8,
    pub l0: Vec<Weight>,
    pub l1: Vec<Weight>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SliceHeader {
    pub nal_ref_idc: u8,
    /// NAL type 5.
    pub idr: bool,
    pub first_mb_in_slice: u32,
    pub slice_type: SliceType,
    /// slice_type as it is in the stream, 0 to 9.
    pub slice_type_raw: u8,
    pub pps_id: u8,
    pub colour_plane_id: u8,
    pub frame_num: u32,
    pub field_pic: bool,
    pub bottom_field: bool,
    pub idr_pic_id: u32,
    pub pic_order_cnt_lsb: u32,
    pub delta_pic_order_cnt_bottom: i32,
    pub delta_pic_order_cnt: [i32; 2],
    pub redundant_pic_cnt: u8,
    pub direct_spatial_mv_pred: bool,
    pub num_ref_idx_active_override: bool,
    /// The length of the lists in this slice, 0 for a list that is not used.
    pub num_ref_idx_active: [u8; 2],
    pub modifications: [Vec<Modification>; 2],
    pub weights: Option<WeightTable>,
    pub marking: Marking,
    pub cabac_init_idc: u8,
    pub slice_qp_delta: i8,
    pub sp_for_switch: bool,
    pub slice_qs_delta: i8,
    pub disable_deblocking_filter_idc: u8,
    pub slice_alpha_c0_offset_div2: i8,
    pub slice_beta_offset_div2: i8,
    pub slice_group_change_cycle: u32,
    /// Bits from the start of the NAL unit to slice_data(), counted without
    /// emulation prevention bytes (0x03).
    pub header_bits: u32,
    /// Emulation prevention bytes in that stretch.
    pub header_escapes: u32,
}

/// A real stream cannot need more operations than this.
const MAX_MMCO: usize = 68;

impl SliceHeader {
    /// pic_parameter_set_id, which is needed to be able to parse the rest.
    pub fn pps_id(nal: &[u8]) -> Res<u8> {
        let mut bits = Bits::new(nal.get(1..).ok_or(Fault::End)?);
        bits.ue()?;
        bits.ue_max(9, "slice_type")?;
        Ok(bits.ue_max(255, "pic_parameter_set_id")? as u8)
    }

    /// Parses the header of a NAL unit of type 1 or 5.
    pub fn parse(nal: &[u8], sps: &Sps, pps: &Pps) -> Res<Self> {
        let head = *nal.first().ok_or(Fault::End)?;
        let nal_ref_idc = head >> 5 & 3;
        let idr = head & 31 == 5;
        let mut bits = Bits::new(&nal[1..]);
        let b = &mut bits;
        let first_mb_in_slice = b.ue()?;
        let slice_type_raw = b.ue_max(9, "slice_type")? as u8;
        let slice_type = [SliceType::P, SliceType::B, SliceType::I, SliceType::Sp, SliceType::Si][usize::from(slice_type_raw % 5)];
        let pps_id = b.ue_max(255, "pic_parameter_set_id")? as u8;
        if idr && (nal_ref_idc == 0 || !slice_type.intra()) {
            return Err(Fault::Invalid("IDR"));
        }
        let mut h = SliceHeader {
            nal_ref_idc,
            idr,
            first_mb_in_slice,
            slice_type,
            slice_type_raw,
            pps_id,
            colour_plane_id: 0,
            frame_num: 0,
            field_pic: false,
            bottom_field: false,
            idr_pic_id: 0,
            pic_order_cnt_lsb: 0,
            delta_pic_order_cnt_bottom: 0,
            delta_pic_order_cnt: [0; 2],
            redundant_pic_cnt: 0,
            direct_spatial_mv_pred: false,
            num_ref_idx_active_override: false,
            num_ref_idx_active: [0; 2],
            modifications: [Vec::new(), Vec::new()],
            weights: None,
            marking: Marking::None,
            cabac_init_idc: 0,
            slice_qp_delta: 0,
            sp_for_switch: false,
            slice_qs_delta: 0,
            disable_deblocking_filter_idc: 0,
            slice_alpha_c0_offset_div2: 0,
            slice_beta_offset_div2: 0,
            slice_group_change_cycle: 0,
            header_bits: 0,
            header_escapes: 0,
        };
        if sps.separate_colour_plane {
            h.colour_plane_id = b.bits(2)? as u8;
            if h.colour_plane_id > 2 {
                return Err(Fault::Invalid("colour_plane_id"));
            }
        }
        h.frame_num = b.bits(u32::from(sps.log2_max_frame_num))?;
        if idr && h.frame_num != 0 {
            return Err(Fault::Invalid("frame_num"));
        }
        if !sps.frame_mbs_only {
            h.field_pic = b.flag()?;
            if h.field_pic {
                h.bottom_field = b.flag()?;
            }
        }
        // Macroblocks in the picture, and in MBAFF they are counted in pairs.
        let mbs = sps.pic_width_in_mbs * sps.pic_height_in_map_units * if sps.frame_mbs_only || h.field_pic { 1 } else { 2 };
        let mbaff = sps.mb_adaptive_frame_field && !h.field_pic;
        if first_mb_in_slice >= mbs / if mbaff { 2 } else { 1 } {
            return Err(Fault::Invalid("first_mb_in_slice"));
        }
        if idr {
            h.idr_pic_id = b.ue_max(65535, "idr_pic_id")?;
        }
        let bottom_delta = pps.bottom_field_pic_order_in_frame_present && !h.field_pic;
        if sps.pic_order_cnt_type == 0 {
            h.pic_order_cnt_lsb = b.bits(u32::from(sps.log2_max_pic_order_cnt_lsb))?;
            if bottom_delta {
                h.delta_pic_order_cnt_bottom = b.se()?;
            }
        }
        if sps.pic_order_cnt_type == 1 && !sps.delta_pic_order_always_zero {
            h.delta_pic_order_cnt[0] = b.se()?;
            if bottom_delta {
                h.delta_pic_order_cnt[1] = b.se()?;
            }
        }
        if pps.redundant_pic_cnt_present {
            h.redundant_pic_cnt = b.ue_max(127, "redundant_pic_cnt")? as u8;
        }
        let b_slice = slice_type == SliceType::B;
        if b_slice {
            h.direct_spatial_mv_pred = b.flag()?;
        }
        if !slice_type.intra() {
            let longest = if h.field_pic { 32 } else { 16 };
            h.num_ref_idx_active_override = b.flag()?;
            let [first, second] = pps.num_ref_idx_default_active;
            h.num_ref_idx_active = [first, if b_slice { second } else { 0 }];
            if h.num_ref_idx_active_override {
                h.num_ref_idx_active[0] = 1 + b.ue_max(longest - 1, "num_ref_idx_l0_active_minus1")? as u8;
                if b_slice {
                    h.num_ref_idx_active[1] = 1 + b.ue_max(longest - 1, "num_ref_idx_l1_active_minus1")? as u8;
                }
            }
            if h.num_ref_idx_active.iter().any(|&n| u32::from(n) > longest) {
                return Err(Fault::Invalid("num_ref_idx_active"));
            }
            let max_pic_num = sps.max_frame_num() << u32::from(h.field_pic);
            for list in 0..if b_slice { 2 } else { 1 } {
                if b.flag()? {
                    h.modifications[list] = modifications(b, usize::from(h.num_ref_idx_active[list]), max_pic_num)?;
                }
            }
        }
        if (pps.weighted_pred && matches!(slice_type, SliceType::P | SliceType::Sp)) || (pps.weighted_bipred_idc == 1 && b_slice) {
            h.weights = Some(WeightTable::parse(b, sps.chroma_array_type() != 0, h.num_ref_idx_active)?);
        }
        if nal_ref_idc != 0 {
            h.marking = Marking::parse(b, idr, sps.max_frame_num() << u32::from(h.field_pic))?;
        }
        if pps.entropy_coding_mode && !slice_type.intra() {
            h.cabac_init_idc = b.ue_max(2, "cabac_init_idc")? as u8;
        }
        let depth = 6 * (i32::from(sps.bit_depth_luma) - 8);
        let qp = b.se_range(-128, 127, "slice_qp_delta")?;
        if !(-depth..=51).contains(&(26 + i32::from(pps.pic_init_qp_minus26) + qp)) {
            return Err(Fault::Invalid("slice_qp_delta"));
        }
        h.slice_qp_delta = qp as i8;
        if matches!(slice_type, SliceType::Sp | SliceType::Si) {
            if slice_type == SliceType::Sp {
                h.sp_for_switch = b.flag()?;
            }
            let qs = b.se_range(-128, 127, "slice_qs_delta")?;
            if !(0..=51).contains(&(26 + i32::from(pps.pic_init_qs_minus26) + qs)) {
                return Err(Fault::Invalid("slice_qs_delta"));
            }
            h.slice_qs_delta = qs as i8;
        }
        if pps.deblocking_filter_control_present {
            h.disable_deblocking_filter_idc = b.ue_max(2, "disable_deblocking_filter_idc")? as u8;
            if h.disable_deblocking_filter_idc != 1 {
                h.slice_alpha_c0_offset_div2 = b.se_range(-6, 6, "slice_alpha_c0_offset_div2")? as i8;
                h.slice_beta_offset_div2 = b.se_range(-6, 6, "slice_beta_offset_div2")? as i8;
            }
        }
        if let Some(groups) = pps.slice_groups.as_ref().filter(|g| (3..=5).contains(&g.map_type)) {
            // Ceil(Log2(PicSizeInMapUnits ÷ SliceGroupChangeRate + 1)) bits.
            let units = u64::from(sps.pic_width_in_mbs * sps.pic_height_in_map_units);
            let rate = u64::from(groups.change_rate_minus1) + 1;
            let width = (0..32).find(|&n| ((1u64 << n) - 1) * rate >= units).unwrap_or(32);
            h.slice_group_change_cycle = b.bits(width)?;
        }
        h.header_bits = 8 + b.position() as u32;
        h.header_escapes = b.removed() as u32;
        Ok(h)
    }

    /// MbaffFrameFlag.
    pub fn mbaff(&self, sps: &Sps) -> bool {
        sps.mb_adaptive_frame_field && !self.field_pic
    }

    /// Does the slice belong to the same picture as `other` (7.4.1.2.4)?
    pub fn same_picture(&self, other: &SliceHeader, sps: &Sps) -> bool {
        self.frame_num == other.frame_num
            && self.pps_id == other.pps_id
            && self.field_pic == other.field_pic
            && self.bottom_field == other.bottom_field
            && (self.nal_ref_idc == 0) == (other.nal_ref_idc == 0)
            && (sps.pic_order_cnt_type != 0
                || (self.pic_order_cnt_lsb == other.pic_order_cnt_lsb
                    && self.delta_pic_order_cnt_bottom == other.delta_pic_order_cnt_bottom))
            && (sps.pic_order_cnt_type != 1 || self.delta_pic_order_cnt == other.delta_pic_order_cnt)
            && self.idr == other.idr
            && (!self.idr || self.idr_pic_id == other.idr_pic_id)
    }
}

/// ref_pic_list_modification for one list (7.3.3.1).
fn modifications(b: &mut Bits, most: usize, max_pic_num: u32) -> Res<Vec<Modification>> {
    let mut list = Vec::new();
    loop {
        let op = match b.ue()? {
            0 => Modification::Subtract(b.ue_max(max_pic_num - 1, "abs_diff_pic_num_minus1")?),
            1 => Modification::Add(b.ue_max(max_pic_num - 1, "abs_diff_pic_num_minus1")?),
            2 => Modification::LongTerm(b.ue_max(32, "long_term_pic_num")?),
            3 => return Ok(list),
            _ => return Err(Fault::Invalid("modification_of_pic_nums_idc")),
        };
        if list.len() == most {
            return Err(Fault::Invalid("modification_of_pic_nums_idc"));
        }
        list.push(op);
    }
}

impl WeightTable {
    /// pred_weight_table (7.3.3.2).
    fn parse(b: &mut Bits, chroma: bool, active: [u8; 2]) -> Res<Self> {
        let mut table = WeightTable {
            luma_log2_weight_denom: b.ue_max(7, "luma_log2_weight_denom")? as u8,
            chroma_log2_weight_denom: 0,
            l0: Vec::new(),
            l1: Vec::new(),
        };
        if chroma {
            table.chroma_log2_weight_denom = b.ue_max(7, "chroma_log2_weight_denom")? as u8;
        }
        let pair = |b: &mut Bits| -> Res<(i8, i8)> {
            Ok((b.se_range(-128, 127, "weight")? as i8, b.se_range(-128, 127, "offset")? as i8))
        };
        for (list, count) in [(&mut table.l0, active[0]), (&mut table.l1, active[1])] {
            for _ in 0..count {
                let mut weight = Weight::default();
                if b.flag()? {
                    weight.luma = Some(pair(b)?);
                }
                if chroma && b.flag()? {
                    weight.chroma = Some([pair(b)?, pair(b)?]);
                }
                list.push(weight);
            }
        }
        Ok(table)
    }
}

impl Marking {
    /// dec_ref_pic_marking (7.3.3.3).
    fn parse(b: &mut Bits, idr: bool, max_pic_num: u32) -> Res<Self> {
        if idr {
            return Ok(Marking::Idr { no_output_of_prior_pics: b.flag()?, long_term_reference: b.flag()? });
        }
        if !b.flag()? {
            return Ok(Marking::SlidingWindow);
        }
        let mut ops = Vec::new();
        loop {
            let op = match b.ue()? {
                0 => return Ok(Marking::Adaptive(ops)),
                1 => Mmco::ForgetShort(b.ue_max(max_pic_num - 1, "difference_of_pic_nums_minus1")?),
                2 => Mmco::ForgetLong(b.ue_max(32, "long_term_pic_num")?),
                3 => {
                    let difference = b.ue_max(max_pic_num - 1, "difference_of_pic_nums_minus1")?;
                    Mmco::ShortToLong(difference, b.ue_max(15, "long_term_frame_idx")?)
                }
                4 => Mmco::MaxLongIndex(b.ue_max(16, "max_long_term_frame_idx_plus1")?),
                5 => Mmco::Reset,
                6 => Mmco::CurrentToLong(b.ue_max(15, "long_term_frame_idx")?),
                _ => return Err(Fault::Invalid("memory_management_control_operation")),
            };
            if ops.len() == MAX_MMCO {
                return Err(Fault::Invalid("memory_management_control_operation"));
            }
            ops.push(op);
        }
    }
}
