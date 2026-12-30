//! The header of a slice segment (ITU-T H.265, 7.3.6).
use super::bits::{Bits, Fault, Res};
use super::pps::Pps;
use super::sps::{ShortTermRps, Sps};

/// The most references a picture can point to (table A.8 gives at most 16 pictures in the
/// memory).
pub const MAX_REFS: usize = 16;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SliceType {
    B,
    P,
    I,
}

/// A long-term reference as the slice states it (7.4.7.1).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LongTerm {
    /// PocLsbLt.
    pub poc_lsb: u32,
    /// UsedByCurrPicLt.
    pub used: bool,
    /// DeltaPocMsbCycleLt, when delta_poc_msb_present_flag is set.
    pub msb_cycle: Option<u32>,
}

/// The weights for a position in a list (7.4.7.3), fully computed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Weight {
    pub luma_flag: bool,
    pub chroma_flag: bool,
    /// LumaWeight and luma_offset.
    pub luma: (i16, i16),
    /// ChromaWeight and ChromaOffset for Cb and Cr.
    pub chroma: [(i16, i16); 2],
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PredWeightTable {
    pub luma_log2_denom: u8,
    /// ChromaLog2WeightDenom.
    pub chroma_log2_denom: u8,
    pub lists: [Vec<Weight>; 2],
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SliceHeader {
    pub nal_unit_type: u8,
    pub temporal_id: u8,
    pub first_slice_segment_in_pic: bool,
    pub no_output_of_prior_pics: bool,
    pub pps_id: u8,
    pub dependent_slice_segment: bool,
    pub slice_segment_address: u32,
    // Everything from here to `entry_points` applies to the whole slice: a dependent segment has
    // it from the first segment of the slice.
    pub slice_type: SliceType,
    pub pic_output: bool,
    pub colour_plane_id: u8,
    pub pic_order_cnt_lsb: u32,
    pub short_term_ref_pic_set_sps: bool,
    pub short_term_ref_pic_set_idx: u8,
    /// The set that is in the header, when it is not taken from the sequence.
    pub short_term_rps: Option<ShortTermRps>,
    /// st_ref_pic_set( ) took this many bits in the header.
    pub short_term_ref_pic_set_bits: u32,
    pub num_long_term_sps: u8,
    /// First those that point into the sequence's list, then the slice's own.
    pub long_term: Vec<LongTerm>,
    pub temporal_mvp_enabled: bool,
    pub sao_luma: bool,
    pub sao_chroma: bool,
    pub num_ref_idx_active_override: bool,
    /// num_ref_idx_l0_active_minus1 + 1 and the same for list 1. Zero for a list that is not used.
    pub num_ref_idx_active: [u8; 2],
    /// list_entry_l0 and list_entry_l1, when the list is modified.
    pub list_entries: [Option<Vec<u8>>; 2],
    pub mvd_l1_zero: bool,
    pub cabac_init: bool,
    pub collocated_from_l0: bool,
    pub collocated_ref_idx: u8,
    pub weights: Option<Box<PredWeightTable>>,
    /// MaxNumMergeCand.
    pub max_num_merge_cand: u8,
    /// SliceQpY.
    pub qp: i8,
    pub cb_qp_offset: i8,
    pub cr_qp_offset: i8,
    pub cu_chroma_qp_offset_enabled: bool,
    pub deblocking_filter_override: bool,
    pub deblocking_filter_disabled: bool,
    pub beta_offset_div2: i8,
    pub tc_offset_div2: i8,
    pub loop_filter_across_slices_enabled: bool,
    /// NumPicTotalCurr.
    pub num_pic_total_curr: u8,
    /// entry_point_offset_minus1 + 1 for each entry point.
    pub offset_len: u8,
    pub entry_points: Vec<u32>,
    /// The length of the header in bits, after the NAL header and without emulation prevention
    /// bytes, and the number of such bytes in it. The slice data starts right after.
    pub header_bits: u32,
    pub header_escapes: u32,
}

/// Ceil( Log2( n ) ).
fn ceil_log2(n: u32) -> u32 {
    if n <= 1 { 0 } else { 32 - (n - 1).leading_zeros() }
}

/// Decoding can start at the picture (IRAP, types 16 to 23).
pub fn irap(nal_unit_type: u8) -> bool {
    (16..=23).contains(&nal_unit_type)
}

impl SliceHeader {
    /// slice_pic_parameter_set_id, needed to find the parameters that the rest of the header is
    /// parsed with.
    pub fn pps_id(nal: &[u8]) -> Res<u8> {
        let kind = nal.first().ok_or(Fault::End)? >> 1 & 63;
        let mut b = Bits::new(nal.get(2..).ok_or(Fault::End)?);
        b.flag()?;
        if irap(kind) {
            b.flag()?;
        }
        Ok(b.ue_max(63, "slice_pic_parameter_set_id")? as u8)
    }

    /// Parses the header in a NAL unit with a type below 32. `slice` is the header of the slice
    /// that a dependent segment continues.
    pub fn parse(nal: &[u8], sps: &Sps, pps: &Pps, slice: Option<&SliceHeader>) -> Res<Self> {
        let (&head, &second) = (nal.first().ok_or(Fault::End)?, nal.get(1).ok_or(Fault::End)?);
        let nal_unit_type = head >> 1 & 63;
        if second & 7 == 0 || nal_unit_type > 31 {
            return Err(Fault::Invalid("NAL-huvud"));
        }
        let mut bits = Bits::new(&nal[2..]);
        let b = &mut bits;
        let first_slice_segment_in_pic = b.flag()?;
        let no_output_of_prior_pics = irap(nal_unit_type) && b.flag()?;
        let pps_id = b.ue_max(63, "slice_pic_parameter_set_id")? as u8;
        let mut dependent_slice_segment = false;
        let mut slice_segment_address = 0;
        if !first_slice_segment_in_pic {
            dependent_slice_segment = pps.dependent_slice_segments_enabled && b.flag()?;
            let count = sps.ctb_count();
            slice_segment_address = b.bits(ceil_log2(count))?;
            if slice_segment_address >= count {
                return Err(Fault::Invalid("slice_segment_address"));
            }
        }
        let mut h = if dependent_slice_segment {
            // Without the first segment of the slice the rest cannot be parsed.
            let slice = slice.ok_or(Fault::Invalid("dependent_slice_segment_flag"))?;
            SliceHeader { entry_points: Vec::new(), offset_len: 0, ..slice.clone() }
        } else {
            SliceHeader::independent(b, nal_unit_type, sps, pps)?
        };
        h.nal_unit_type = nal_unit_type;
        h.temporal_id = (second & 7) - 1;
        h.first_slice_segment_in_pic = first_slice_segment_in_pic;
        h.no_output_of_prior_pics = no_output_of_prior_pics;
        h.pps_id = pps_id;
        h.dependent_slice_segment = dependent_slice_segment;
        h.slice_segment_address = slice_segment_address;
        if pps.tiles_enabled || pps.entropy_coding_sync_enabled {
            let (_, height) = sps.ctb_size();
            let columns = pps.tiles.columns.len() as u32 - 1;
            let most = match (pps.tiles_enabled, pps.entropy_coding_sync_enabled) {
                (false, _) => height,
                (true, false) => pps.tiles.count() as u32,
                (true, true) => columns * height,
            };
            let count = b.ue_max(most - 1, "num_entry_point_offsets")?;
            if count > 0 {
                h.offset_len = 1 + b.ue_max(31, "offset_len_minus1")? as u8;
                h.entry_points.reserve(count as usize);
                for _ in 0..count {
                    let offset = b.bits(u32::from(h.offset_len))?;
                    h.entry_points.push(offset.checked_add(1).ok_or(Fault::Invalid("entry_point_offset_minus1"))?);
                }
            }
        }
        if pps.slice_segment_header_extension_present {
            let length = b.ue_max(256, "slice_segment_header_extension_length")?;
            b.skip(8 * length)?;
        }
        // byte_alignment( ): a one and then zeros.
        if !b.flag()? {
            return Err(Fault::Invalid("byte_alignment"));
        }
        while !b.aligned() {
            if b.flag()? {
                return Err(Fault::Invalid("byte_alignment"));
            }
        }
        h.header_bits = b.position() as u32;
        h.header_escapes = b.removed() as u32;
        Ok(h)
    }

    /// What is in a segment that is not dependent.
    fn independent(b: &mut Bits, nal_unit_type: u8, sps: &Sps, pps: &Pps) -> Res<Self> {
        b.skip(u32::from(pps.num_extra_slice_header_bits))?;
        let slice_type = match b.ue_max(2, "slice_type")? {
            0 => SliceType::B,
            1 => SliceType::P,
            _ => SliceType::I,
        };
        if irap(nal_unit_type) && slice_type != SliceType::I {
            return Err(Fault::Invalid("slice_type"));
        }
        let pic_output = !pps.output_flag_present || b.flag()?;
        let colour_plane_id = if sps.separate_colour_plane { b.bits(2)? as u8 } else { 0 };
        let mut h = SliceHeader {
            nal_unit_type,
            temporal_id: 0,
            first_slice_segment_in_pic: false,
            no_output_of_prior_pics: false,
            pps_id: 0,
            dependent_slice_segment: false,
            slice_segment_address: 0,
            slice_type,
            pic_output,
            colour_plane_id,
            pic_order_cnt_lsb: 0,
            short_term_ref_pic_set_sps: false,
            short_term_ref_pic_set_idx: 0,
            short_term_rps: None,
            short_term_ref_pic_set_bits: 0,
            num_long_term_sps: 0,
            long_term: Vec::new(),
            temporal_mvp_enabled: false,
            sao_luma: false,
            sao_chroma: false,
            num_ref_idx_active_override: false,
            num_ref_idx_active: [0; 2],
            list_entries: [None, None],
            mvd_l1_zero: false,
            cabac_init: false,
            collocated_from_l0: true,
            collocated_ref_idx: 0,
            weights: None,
            max_num_merge_cand: 5,
            qp: 0,
            cb_qp_offset: 0,
            cr_qp_offset: 0,
            cu_chroma_qp_offset_enabled: false,
            deblocking_filter_override: false,
            deblocking_filter_disabled: pps.deblocking_filter_disabled,
            beta_offset_div2: pps.beta_offset_div2,
            tc_offset_div2: pps.tc_offset_div2,
            loop_filter_across_slices_enabled: pps.loop_filter_across_slices_enabled,
            num_pic_total_curr: 0,
            offset_len: 0,
            entry_points: Vec::new(),
            header_bits: 0,
            header_escapes: 0,
        };
        // IDR pictures have no picture order and no references.
        if !matches!(nal_unit_type, 19 | 20) {
            h.pic_order_cnt_lsb = b.bits(u32::from(sps.log2_max_poc_lsb))?;
            h.short_term_ref_pic_set_sps = b.flag()?;
            let sets = sps.short_term_rps.len();
            if !h.short_term_ref_pic_set_sps {
                let before = b.position();
                h.short_term_rps = Some(ShortTermRps::parse(b, sets, sets, &sps.short_term_rps, MAX_REFS)?);
                h.short_term_ref_pic_set_bits = (b.position() - before) as u32;
            } else {
                h.short_term_ref_pic_set_idx = b.bits(ceil_log2(sets as u32))? as u8;
                if usize::from(h.short_term_ref_pic_set_idx) >= sets {
                    return Err(Fault::Invalid("short_term_ref_pic_set_idx"));
                }
            }
            if sps.long_term_ref_pics_present {
                let known = sps.long_term_sps.len() as u32;
                let from_sps = if known > 0 { b.ue_max(known, "num_long_term_sps")? } else { 0 };
                let own = b.ue_max(MAX_REFS as u32, "num_long_term_pics")?;
                if (from_sps + own) as usize > MAX_REFS {
                    return Err(Fault::Invalid("num_long_term_pics"));
                }
                h.num_long_term_sps = from_sps as u8;
                let mut cycle = 0u32;
                for i in 0..from_sps + own {
                    let (poc_lsb, used) = if i < from_sps {
                        let index = b.bits(ceil_log2(known))? as usize;
                        *sps.long_term_sps.get(index).ok_or(Fault::Invalid("lt_idx_sps"))?
                    } else {
                        (b.bits(u32::from(sps.log2_max_poc_lsb))?, b.flag()?)
                    };
                    // (7-52): each group counts on from the previous one.
                    if i == 0 || i == from_sps {
                        cycle = 0;
                    }
                    let present = b.flag()?;
                    if present {
                        cycle = cycle.checked_add(b.ue()?).ok_or(Fault::Invalid("delta_poc_msb_cycle_lt"))?;
                    }
                    h.long_term.push(LongTerm { poc_lsb, used, msb_cycle: present.then_some(cycle) });
                }
            }
            h.temporal_mvp_enabled = sps.temporal_mvp_enabled && b.flag()?;
        }
        if sps.sample_adaptive_offset_enabled {
            h.sao_luma = b.flag()?;
            h.sao_chroma = sps.chroma_array_type() != 0 && b.flag()?;
        }
        if slice_type != SliceType::I {
            let two = slice_type == SliceType::B;
            h.num_ref_idx_active = [pps.num_ref_idx_default_active[0], if two { pps.num_ref_idx_default_active[1] } else { 0 }];
            h.num_ref_idx_active_override = b.flag()?;
            if h.num_ref_idx_active_override {
                h.num_ref_idx_active[0] = 1 + b.ue_max(14, "num_ref_idx_l0_active_minus1")? as u8;
                if two {
                    h.num_ref_idx_active[1] = 1 + b.ue_max(14, "num_ref_idx_l1_active_minus1")? as u8;
                }
            }
            // (7-55): the slice may point to this many pictures.
            let rps = h.rps(sps);
            let total = rps.used.iter().filter(|&&used| used).count() + h.long_term.iter().filter(|lt| lt.used).count();
            if total == 0 || total > MAX_REFS {
                return Err(Fault::Invalid("NumPicTotalCurr"));
            }
            h.num_pic_total_curr = total as u8;
            if pps.lists_modification_present && total > 1 {
                for list in 0..if two { 2 } else { 1 } {
                    if b.flag()? {
                        let mut entries = Vec::with_capacity(usize::from(h.num_ref_idx_active[list]));
                        for _ in 0..h.num_ref_idx_active[list] {
                            let entry = b.bits(ceil_log2(total as u32))?;
                            if entry as usize >= total {
                                return Err(Fault::Invalid("list_entry"));
                            }
                            entries.push(entry as u8);
                        }
                        h.list_entries[list] = Some(entries);
                    }
                }
            }
            h.mvd_l1_zero = two && b.flag()?;
            h.cabac_init = pps.cabac_init_present && b.flag()?;
            if h.temporal_mvp_enabled {
                h.collocated_from_l0 = !two || b.flag()?;
                let count = h.num_ref_idx_active[usize::from(!h.collocated_from_l0)];
                if count > 1 {
                    h.collocated_ref_idx = b.ue_max(u32::from(count) - 1, "collocated_ref_idx")? as u8;
                }
            }
            if if two { pps.weighted_bipred } else { pps.weighted_pred } {
                h.weights = Some(Box::new(PredWeightTable::parse(b, sps, h.num_ref_idx_active)?));
            }
            h.max_num_merge_cand = 5 - b.ue_max(4, "five_minus_max_num_merge_cand")? as u8;
        }
        let qp_bd_offset = 6 * (i32::from(sps.bit_depth_luma) - 8);
        let qp = i32::from(pps.init_qp) + b.se_range(-128, 127, "slice_qp_delta")?;
        if qp < -qp_bd_offset || qp > 51 {
            return Err(Fault::Invalid("slice_qp_delta"));
        }
        h.qp = qp as i8;
        if pps.slice_chroma_qp_offsets_present {
            h.cb_qp_offset = b.se_range(-12, 12, "slice_cb_qp_offset")? as i8;
            h.cr_qp_offset = b.se_range(-12, 12, "slice_cr_qp_offset")? as i8;
            let sums = [pps.cb_qp_offset + h.cb_qp_offset, pps.cr_qp_offset + h.cr_qp_offset];
            if sums.iter().any(|sum| !(-12..=12).contains(sum)) {
                return Err(Fault::Invalid("slice_cb_qp_offset"));
            }
        }
        h.cu_chroma_qp_offset_enabled = pps.range.chroma_qp_offset_list_enabled && b.flag()?;
        h.deblocking_filter_override = pps.deblocking_filter_override_enabled && b.flag()?;
        if h.deblocking_filter_override {
            h.deblocking_filter_disabled = b.flag()?;
            (h.beta_offset_div2, h.tc_offset_div2) = (0, 0);
            if !h.deblocking_filter_disabled {
                h.beta_offset_div2 = b.se_range(-6, 6, "slice_beta_offset_div2")? as i8;
                h.tc_offset_div2 = b.se_range(-6, 6, "slice_tc_offset_div2")? as i8;
            }
        }
        if pps.loop_filter_across_slices_enabled && (h.sao_luma || h.sao_chroma || !h.deblocking_filter_disabled) {
            h.loop_filter_across_slices_enabled = b.flag()?;
        }
        Ok(h)
    }

    /// The short-term reference picture set that applies to the picture.
    pub fn rps<'a>(&'a self, sps: &'a Sps) -> &'a ShortTermRps {
        const EMPTY: &ShortTermRps = &ShortTermRps { delta_poc: Vec::new(), used: Vec::new(), num_negative: 0, source_delta_pocs: 0 };
        match &self.short_term_rps {
            Some(rps) => rps,
            None if self.short_term_ref_pic_set_sps => &sps.short_term_rps[usize::from(self.short_term_ref_pic_set_idx)],
            None => EMPTY,
        }
    }

    pub fn idr(&self) -> bool {
        matches!(self.nal_unit_type, 19 | 20)
    }

    pub fn irap(&self) -> bool {
        irap(self.nal_unit_type)
    }

    /// RASL picture: can only be decoded if the pictures before its IRAP picture exist.
    pub fn rasl(&self) -> bool {
        matches!(self.nal_unit_type, 8 | 9)
    }

    /// RADL picture: shown before its IRAP picture but does not build on anything older.
    pub fn radl(&self) -> bool {
        matches!(self.nal_unit_type, 6 | 7)
    }

    /// No other picture in the same temporal layer builds on this one (7.4.2.2).
    pub fn sub_layer_non_reference(&self) -> bool {
        self.nal_unit_type < 16 && self.nal_unit_type % 2 == 0
    }
}

impl PredWeightTable {
    /// pred_weight_table( ) (7.3.6.3). Without pictures from other layers there are flags for each
    /// position in the lists.
    fn parse(b: &mut Bits, sps: &Sps, active: [u8; 2]) -> Res<Self> {
        let luma_log2_denom = b.ue_max(7, "luma_log2_weight_denom")? as u8;
        let chroma = sps.chroma_array_type() != 0;
        let chroma_log2_denom =
            if chroma { i32::from(luma_log2_denom) + b.se_range(-7, 7, "delta_chroma_log2_weight_denom")? } else { 0 };
        if !(0..=7).contains(&chroma_log2_denom) {
            return Err(Fault::Invalid("delta_chroma_log2_weight_denom"));
        }
        let high = sps.range.high_precision_offsets_enabled;
        // WpOffsetHalfRangeY and WpOffsetHalfRangeC.
        let half = [sps.bit_depth_luma, sps.bit_depth_chroma].map(|depth| 1i32 << if high { depth - 1 } else { 7 });
        let mut table = PredWeightTable { luma_log2_denom, chroma_log2_denom: chroma_log2_denom as u8, lists: [Vec::new(), Vec::new()] };
        let mut flags = 0;
        for (list, &count) in table.lists.iter_mut().zip(&active) {
            let unit = Weight { luma: (1 << luma_log2_denom, 0), chroma: [(1 << chroma_log2_denom, 0); 2], ..Weight::default() };
            list.resize(usize::from(count), unit);
            for weight in list.iter_mut() {
                weight.luma_flag = b.flag()?;
            }
            for weight in list.iter_mut().filter(|_| chroma) {
                weight.chroma_flag = b.flag()?;
            }
            for weight in list.iter_mut() {
                if weight.luma_flag {
                    weight.luma.0 += b.se_range(-128, 127, "delta_luma_weight")? as i16;
                    weight.luma.1 = b.se_range(-half[0], half[0] - 1, "luma_offset")? as i16;
                }
                let chroma_flag = weight.chroma_flag;
                for part in weight.chroma.iter_mut().filter(|_| chroma_flag) {
                    let scale = i32::from(part.0) + b.se_range(-128, 127, "delta_chroma_weight")?;
                    let delta = b.se_range(-4 * half[1], 4 * half[1] - 1, "delta_chroma_offset")?;
                    // (7-58)
                    let offset = half[1] + delta - ((half[1] * scale) >> chroma_log2_denom);
                    *part = (scale as i16, offset.clamp(-half[1], half[1] - 1) as i16);
                }
                flags += u32::from(weight.luma_flag) + 2 * u32::from(weight.chroma_flag);
            }
        }
        // sumWeightL0Flags + sumWeightL1Flags.
        if flags > 24 {
            return Err(Fault::Invalid("pred_weight_table"));
        }
        Ok(table)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn raknar_bitar_for_adresser() {
        assert_eq!([1, 2, 3, 4, 5, 8, 9, 1 << 20].map(ceil_log2), [0, 1, 2, 2, 3, 3, 4, 20]);
    }
}
