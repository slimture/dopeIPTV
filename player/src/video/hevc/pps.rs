//! Picture parameter set (ITU-T H.265, 7.3.2.3) and how the picture is divided into tiles
//! (6.5.1).
use super::bits::{Bits, Fault, Res};
use crate::video::Raw;
use super::sps::{ScalingList, Sps};

/// pps_range_extension( ) (7.3.2.3.2).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PpsRange {
    /// Log2MaxTransformSkipSize.
    pub log2_max_transform_skip_size: u8,
    pub cross_component_prediction_enabled: bool,
    pub chroma_qp_offset_list_enabled: bool,
    pub diff_cu_chroma_qp_offset_depth: u8,
    /// cb_qp_offset_list and cr_qp_offset_list.
    pub chroma_qp_offset_list: Vec<(i8, i8)>,
    pub log2_sao_offset_scale_luma: u8,
    pub log2_sao_offset_scale_chroma: u8,
}

impl Default for PpsRange {
    fn default() -> Self {
        Self {
            log2_max_transform_skip_size: 2,
            cross_component_prediction_enabled: false,
            chroma_qp_offset_list_enabled: false,
            diff_cu_chroma_qp_offset_depth: 0,
            chroma_qp_offset_list: Vec::new(),
            log2_sao_offset_scale_luma: 0,
            log2_sao_offset_scale_chroma: 0,
        }
    }
}

/// The tiles and the order the CTUs are decoded in.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Tiles {
    pub uniform_spacing: bool,
    /// colBd and rowBd: where each column and row starts, in CTUs, and last the picture's width and
    /// height.
    pub columns: Vec<u32>,
    pub rows: Vec<u32>,
    pub loop_filter_across: bool,
    /// CtbAddrRsToTs and CtbAddrTsToRs.
    pub rs_to_ts: Vec<u32>,
    pub ts_to_rs: Vec<u32>,
    /// TileId for each address in tile order.
    pub tile_id: Vec<u16>,
}

impl Tiles {
    #[doc(hidden)]
    pub fn new(sps: &Sps, columns: Vec<u32>, rows: Vec<u32>, uniform_spacing: bool, loop_filter_across: bool) -> Self {
        let (width, height) = sps.ctb_size();
        let count = (width * height) as usize;
        let mut tiles =
            Tiles { uniform_spacing, loop_filter_across, rs_to_ts: vec![0; count], ts_to_rs: vec![0; count], tile_id: vec![0; count], columns, rows };
        let mut ts = 0;
        let mut tile = 0;
        for row in tiles.rows.windows(2) {
            for column in tiles.columns.windows(2) {
                for y in row[0]..row[1] {
                    for x in column[0]..column[1] {
                        let rs = y * width + x;
                        tiles.rs_to_ts[rs as usize] = ts;
                        tiles.ts_to_rs[ts as usize] = rs;
                        tiles.tile_id[ts as usize] = tile;
                        ts += 1;
                    }
                }
                tile += 1;
            }
        }
        tiles
    }

    pub fn count(&self) -> usize {
        (self.columns.len() - 1) * (self.rows.len() - 1)
    }
}

/// The boundaries of `count` equally large parts of `size` (6-3 and 6-4).
fn uniform(count: u32, size: u32) -> Vec<u32> {
    (0..=count).map(|i| i * size / count).collect()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pps {
    /// The NAL unit it was read from, for chips that want it that way.
    pub raw: Raw,
    pub id: u8,
    pub sps_id: u8,
    pub dependent_slice_segments_enabled: bool,
    pub output_flag_present: bool,
    pub num_extra_slice_header_bits: u8,
    pub sign_data_hiding_enabled: bool,
    pub cabac_init_present: bool,
    /// num_ref_idx_l0_default_active_minus1 + 1 and the same for list 1.
    pub num_ref_idx_default_active: [u8; 2],
    /// 26 + init_qp_minus26.
    pub init_qp: i8,
    pub constrained_intra_pred: bool,
    pub transform_skip_enabled: bool,
    pub cu_qp_delta_enabled: bool,
    pub diff_cu_qp_delta_depth: u8,
    pub cb_qp_offset: i8,
    pub cr_qp_offset: i8,
    pub slice_chroma_qp_offsets_present: bool,
    pub weighted_pred: bool,
    pub weighted_bipred: bool,
    pub transquant_bypass_enabled: bool,
    pub tiles_enabled: bool,
    pub entropy_coding_sync_enabled: bool,
    pub tiles: Tiles,
    pub loop_filter_across_slices_enabled: bool,
    pub deblocking_filter_control_present: bool,
    pub deblocking_filter_override_enabled: bool,
    pub deblocking_filter_disabled: bool,
    pub beta_offset_div2: i8,
    pub tc_offset_div2: i8,
    /// Lists that are here take precedence over the sequence's.
    pub scaling_list: Option<Box<ScalingList>>,
    pub lists_modification_present: bool,
    /// Log2ParMrgLevel.
    pub log2_parallel_merge_level: u8,
    pub slice_segment_header_extension_present: bool,
    pub range: PpsRange,
}

impl Pps {
    /// pps_pic_parameter_set_id and pps_seq_parameter_set_id, which can be read without the
    /// sequence.
    pub fn ids(nal: &[u8]) -> Res<(u8, u8)> {
        let mut b = Bits::new(nal.get(2..).ok_or(Fault::End)?);
        Ok((b.ue_max(63, "pps_pic_parameter_set_id")? as u8, b.ue_max(15, "pps_seq_parameter_set_id")? as u8))
    }

    /// Parses a whole NAL unit of type 34, with its header, against its sequence.
    pub fn parse(nal: &[u8], sps: &Sps) -> Res<Self> {
        let mut bits = Bits::new(nal.get(2..).ok_or(Fault::End)?);
        let b = &mut bits;
        let id = b.ue_max(63, "pps_pic_parameter_set_id")? as u8;
        let sps_id = b.ue_max(15, "pps_seq_parameter_set_id")? as u8;
        let dependent_slice_segments_enabled = b.flag()?;
        let output_flag_present = b.flag()?;
        let num_extra_slice_header_bits = b.bits(3)? as u8;
        let sign_data_hiding_enabled = b.flag()?;
        let cabac_init_present = b.flag()?;
        let num_ref_idx_default_active = [
            1 + b.ue_max(14, "num_ref_idx_l0_default_active_minus1")? as u8,
            1 + b.ue_max(14, "num_ref_idx_l1_default_active_minus1")? as u8,
        ];
        let qp_bd_offset = 6 * (i32::from(sps.bit_depth_luma) - 8);
        let init_qp = (26 + b.se_range(-(26 + qp_bd_offset), 25, "init_qp_minus26")?) as i8;
        let constrained_intra_pred = b.flag()?;
        let transform_skip_enabled = b.flag()?;
        let cu_qp_delta_enabled = b.flag()?;
        let depth = u32::from(sps.log2_ctb - sps.log2_min_cb);
        let diff_cu_qp_delta_depth = if cu_qp_delta_enabled { b.ue_max(depth, "diff_cu_qp_delta_depth")? as u8 } else { 0 };
        let cb_qp_offset = b.se_range(-12, 12, "pps_cb_qp_offset")? as i8;
        let cr_qp_offset = b.se_range(-12, 12, "pps_cr_qp_offset")? as i8;
        let slice_chroma_qp_offsets_present = b.flag()?;
        let weighted_pred = b.flag()?;
        let weighted_bipred = b.flag()?;
        let transquant_bypass_enabled = b.flag()?;
        let tiles_enabled = b.flag()?;
        let entropy_coding_sync_enabled = b.flag()?;
        let (width, height) = sps.ctb_size();
        let tiles = if tiles_enabled {
            let columns = 1 + b.ue_max(width - 1, "num_tile_columns_minus1")?;
            let rows = 1 + b.ue_max(height - 1, "num_tile_rows_minus1")?;
            let uniform_spacing = b.flag()?;
            let (columns, rows) = if uniform_spacing {
                (uniform(columns, width), uniform(rows, height))
            } else {
                let mut edges = [vec![0], vec![0]];
                for (edges, (count, size)) in edges.iter_mut().zip([(columns, width), (rows, height)]) {
                    let mut at = 0;
                    for _ in 1..count {
                        // The last one gets what is left over, and that must be something.
                        let most = (size - at).checked_sub(2).ok_or(Fault::Invalid("column_width_minus1"))?;
                        at += 1 + b.ue_max(most, "column_width_minus1")?;
                        edges.push(at);
                    }
                    edges.push(size);
                }
                let [columns, rows] = edges;
                (columns, rows)
            };
            Tiles::new(sps, columns, rows, uniform_spacing, b.flag()?)
        } else {
            Tiles::new(sps, vec![0, width], vec![0, height], true, true)
        };
        let loop_filter_across_slices_enabled = b.flag()?;
        let deblocking_filter_control_present = b.flag()?;
        let (mut deblocking_filter_override_enabled, mut deblocking_filter_disabled) = (false, false);
        let (mut beta_offset_div2, mut tc_offset_div2) = (0, 0);
        if deblocking_filter_control_present {
            deblocking_filter_override_enabled = b.flag()?;
            deblocking_filter_disabled = b.flag()?;
            if !deblocking_filter_disabled {
                beta_offset_div2 = b.se_range(-6, 6, "pps_beta_offset_div2")? as i8;
                tc_offset_div2 = b.se_range(-6, 6, "pps_tc_offset_div2")? as i8;
            }
        }
        let scaling_list = if b.flag()? { Some(Box::new(ScalingList::parse(b)?)) } else { None };
        let lists_modification_present = b.flag()?;
        let log2_parallel_merge_level = 2 + b.ue_max(u32::from(sps.log2_ctb) - 2, "log2_parallel_merge_level_minus2")? as u8;
        let slice_segment_header_extension_present = b.flag()?;
        let mut range = PpsRange::default();
        if b.flag()? {
            let flags = b.bits(8)?;
            if flags & 0x80 != 0 {
                if transform_skip_enabled {
                    range.log2_max_transform_skip_size =
                        2 + b.ue_max(u32::from(sps.log2_max_tb) - 2, "log2_max_transform_skip_block_size_minus2")? as u8;
                }
                range.cross_component_prediction_enabled = b.flag()?;
                range.chroma_qp_offset_list_enabled = b.flag()?;
                if range.chroma_qp_offset_list_enabled {
                    range.diff_cu_chroma_qp_offset_depth = b.ue_max(depth, "diff_cu_chroma_qp_offset_depth")? as u8;
                    for _ in 0..=b.ue_max(5, "chroma_qp_offset_list_len_minus1")? {
                        let cb = b.se_range(-12, 12, "cb_qp_offset_list")? as i8;
                        range.chroma_qp_offset_list.push((cb, b.se_range(-12, 12, "cr_qp_offset_list")? as i8));
                    }
                }
                let most = |depth: u8| u32::from(depth.saturating_sub(10));
                range.log2_sao_offset_scale_luma = b.ue_max(most(sps.bit_depth_luma), "log2_sao_offset_scale_luma")? as u8;
                range.log2_sao_offset_scale_chroma = b.ue_max(most(sps.bit_depth_chroma), "log2_sao_offset_scale_chroma")? as u8;
                // Only for 4:4:4 (7.4.3.3.2).
                if sps.chroma_array_type() != 3 && range.cross_component_prediction_enabled {
                    return Err(Fault::Invalid("cross_component_prediction_enabled_flag"));
                }
                if sps.chroma_array_type() == 0 && range.chroma_qp_offset_list_enabled {
                    return Err(Fault::Invalid("chroma_qp_offset_list_enabled_flag"));
                }
            }
            // Multiple layers (F.7.3.2.3.4) and 3D cannot be skipped without being parsed.
            if flags & 0x60 != 0 {
                return Err(Fault::Unsupported("extensions for several layers"));
            }
            // Screen content (7.3.2.3.3): fine as long as none of it is used.
            if flags & 0x10 != 0 {
                let (curr_pic_ref, colour_transform) = (b.flag()?, b.flag()?);
                if curr_pic_ref || colour_transform || b.flag()? {
                    return Err(Fault::Unsupported("the extension for screen content"));
                }
            }
        }
        Ok(Pps {
            raw: nal.into(),
            id,
            sps_id,
            dependent_slice_segments_enabled,
            output_flag_present,
            num_extra_slice_header_bits,
            sign_data_hiding_enabled,
            cabac_init_present,
            num_ref_idx_default_active,
            init_qp,
            constrained_intra_pred,
            transform_skip_enabled,
            cu_qp_delta_enabled,
            diff_cu_qp_delta_depth,
            cb_qp_offset,
            cr_qp_offset,
            slice_chroma_qp_offsets_present,
            weighted_pred,
            weighted_bipred,
            transquant_bypass_enabled,
            tiles_enabled,
            entropy_coding_sync_enabled,
            tiles,
            loop_filter_across_slices_enabled,
            deblocking_filter_control_present,
            deblocking_filter_override_enabled,
            deblocking_filter_disabled,
            beta_offset_div2,
            tc_offset_div2,
            scaling_list,
            lists_modification_present,
            log2_parallel_merge_level,
            slice_segment_header_extension_present,
            range,
        })
    }

    /// Log2MinCuQpDeltaSize.
    pub fn log2_min_cu_qp_delta_size(&self, sps: &Sps) -> u8 {
        sps.log2_ctb - self.diff_cu_qp_delta_depth
    }

    /// Log2MinCuChromaQpOffsetSize.
    pub fn log2_min_cu_chroma_qp_offset_size(&self, sps: &Sps) -> u8 {
        sps.log2_ctb - self.range.diff_cu_chroma_qp_offset_depth
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn jamna_rutor_delar_som_standarden() {
        // (6-3): ( ( i + 1 ) * size ) / count − ( i * size ) / count.
        assert_eq!(uniform(3, 10), [0, 3, 6, 10]);
        assert_eq!(uniform(4, 7), [0, 1, 3, 5, 7]);
        assert_eq!(uniform(1, 5), [0, 5]);
    }
}
