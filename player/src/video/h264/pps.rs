//! Picture parameter set (ITU-T H.264, 7.3.2.2).
use super::bits::{Bits, Fault, Res};
use crate::video::Raw;
use super::sps::{ScalingLists, Sps};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pps {
    pub id: u8,
    pub sps_id: u8,
    /// CABAC if true, otherwise CAVLC.
    pub entropy_coding_mode: bool,
    pub bottom_field_pic_order_in_frame_present: bool,
    /// Only when the picture is divided into several slice groups (FMO).
    pub slice_groups: Option<SliceGroups>,
    /// num_ref_idx_l0_default_active_minus1 + 1 and the same for list 1.
    pub num_ref_idx_default_active: [u8; 2],
    pub weighted_pred: bool,
    pub weighted_bipred_idc: u8,
    pub pic_init_qp_minus26: i8,
    pub pic_init_qs_minus26: i8,
    pub chroma_qp_index_offset: i8,
    pub deblocking_filter_control_present: bool,
    pub constrained_intra_pred: bool,
    pub redundant_pic_cnt_present: bool,
    pub transform_8x8_mode: bool,
    pub scaling_matrix_present: bool,
    /// The lists that apply to the picture: its own, or the sequence's.
    pub scaling: ScalingLists,
    pub second_chroma_qp_index_offset: i8,
    /// The NAL unit it was read from, for hardware that wants it that way.
    pub raw: Raw,
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct SliceGroups {
    pub num_slice_groups: u8,
    pub map_type: u8,
    pub run_length_minus1: Vec<u32>,
    pub top_left: Vec<u32>,
    pub bottom_right: Vec<u32>,
    pub change_direction: bool,
    pub change_rate_minus1: u32,
    pub slice_group_id: Vec<u8>,
}

impl Pps {
    /// The two numbers first in a PPS: its own and the sequence's.
    pub fn ids(nal: &[u8]) -> Res<(u8, u8)> {
        let mut bits = Bits::new(nal.get(1..).ok_or(Fault::End)?);
        let id = bits.ue_max(255, "pic_parameter_set_id")? as u8;
        Ok((id, bits.ue_max(31, "seq_parameter_set_id")? as u8))
    }

    /// Parses a whole NAL unit of type 8. The content depends on the sequence
    /// it belongs to.
    pub fn parse(nal: &[u8], sps: &Sps) -> Res<Self> {
        let (id, sps_id) = Self::ids(nal)?;
        let mut bits = Bits::new(&nal[1..]);
        let b = &mut bits;
        b.ue()?;
        b.ue()?;
        let entropy_coding_mode = b.flag()?;
        let bottom_field_pic_order_in_frame_present = b.flag()?;
        let groups = 1 + b.ue_max(7, "num_slice_groups_minus1")?;
        let slice_groups = if groups > 1 { Some(SliceGroups::parse(b, groups, sps)?) } else { None };
        let l0 = 1 + b.ue_max(31, "num_ref_idx_l0_default_active_minus1")? as u8;
        let l1 = 1 + b.ue_max(31, "num_ref_idx_l1_default_active_minus1")? as u8;
        let weighted_pred = b.flag()?;
        let weighted_bipred_idc = b.bits(2)? as u8;
        if weighted_bipred_idc > 2 {
            return Err(Fault::Invalid("weighted_bipred_idc"));
        }
        let lowest = -26 - 6 * (i32::from(sps.bit_depth_luma) - 8);
        let pic_init_qp_minus26 = b.se_range(lowest, 25, "pic_init_qp_minus26")? as i8;
        let pic_init_qs_minus26 = b.se_range(-26, 25, "pic_init_qs_minus26")? as i8;
        let chroma_qp_index_offset = b.se_range(-12, 12, "chroma_qp_index_offset")? as i8;
        let mut pps = Pps {
            raw: nal.into(),
            id,
            sps_id,
            entropy_coding_mode,
            bottom_field_pic_order_in_frame_present,
            slice_groups,
            num_ref_idx_default_active: [l0, l1],
            weighted_pred,
            weighted_bipred_idc,
            pic_init_qp_minus26,
            pic_init_qs_minus26,
            chroma_qp_index_offset,
            deblocking_filter_control_present: b.flag()?,
            constrained_intra_pred: b.flag()?,
            redundant_pic_cnt_present: b.flag()?,
            transform_8x8_mode: false,
            scaling_matrix_present: false,
            scaling: sps.scaling.clone(),
            second_chroma_qp_index_offset: chroma_qp_index_offset,
        };
        if b.more_rbsp_data() {
            pps.transform_8x8_mode = b.flag()?;
            pps.scaling_matrix_present = b.flag()?;
            if pps.scaling_matrix_present {
                let eights = if sps.chroma_format_idc == 3 { 6 } else { 2 };
                let count = 6 + if pps.transform_8x8_mode { eights } else { 0 };
                let seq = sps.scaling_matrix_present.then_some(&sps.scaling);
                pps.scaling = ScalingLists::parse(b, count, seq)?;
            }
            pps.second_chroma_qp_index_offset = b.se_range(-12, 12, "second_chroma_qp_index_offset")? as i8;
        }
        Ok(pps)
    }
}

impl SliceGroups {
    fn parse(b: &mut Bits, groups: u32, sps: &Sps) -> Res<Self> {
        let units = sps.pic_width_in_mbs * sps.pic_height_in_map_units;
        let mut sg = SliceGroups { num_slice_groups: groups as u8, ..Default::default() };
        sg.map_type = b.ue_max(6, "slice_group_map_type")? as u8;
        match sg.map_type {
            0 => {
                for _ in 0..groups {
                    sg.run_length_minus1.push(b.ue_max(units - 1, "run_length_minus1")?);
                }
            }
            2 => {
                for _ in 0..groups - 1 {
                    let top_left = b.ue_max(units - 1, "top_left")?;
                    let bottom_right = b.ue_max(units - 1, "bottom_right")?;
                    if top_left > bottom_right || top_left % sps.pic_width_in_mbs > bottom_right % sps.pic_width_in_mbs {
                        return Err(Fault::Invalid("top_left"));
                    }
                    sg.top_left.push(top_left);
                    sg.bottom_right.push(bottom_right);
                }
            }
            3..=5 => {
                if groups != 2 {
                    return Err(Fault::Invalid("slice_group_map_type"));
                }
                sg.change_direction = b.flag()?;
                sg.change_rate_minus1 = b.ue_max(units - 1, "slice_group_change_rate_minus1")?;
            }
            6 => {
                if b.ue()? != units - 1 {
                    return Err(Fault::Invalid("pic_size_in_map_units_minus1"));
                }
                let width = u32::BITS - (groups - 1).leading_zeros();
                for _ in 0..units {
                    let group = b.bits(width)?;
                    if group >= groups {
                        return Err(Fault::Invalid("slice_group_id"));
                    }
                    sg.slice_group_id.push(group as u8);
                }
            }
            _ => {}
        }
        Ok(sg)
    }
}
