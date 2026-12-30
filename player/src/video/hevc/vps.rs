//! Video parameter set (ITU-T H.265, 7.3.2.1). Nothing in the decoding of a single layer
//! depends on it, but it says what the stream contains.
use super::bits::{Bits, Fault, Res};
use crate::video::Raw;
use super::sps::{ProfileTierLevel, Timing};

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Vps {
    pub id: u8,
    pub base_layer_internal: bool,
    pub base_layer_available: bool,
    pub max_layers: u8,
    pub max_sub_layers: u8,
    pub temporal_id_nesting: bool,
    pub ptl: ProfileTierLevel,
    pub sub_layer_ordering_info_present: bool,
    /// vps_max_dec_pic_buffering_minus1 + 1, vps_max_num_reorder_pics and
    /// vps_max_latency_increase_plus1 for each layer.
    pub ordering: Vec<(u8, u8, u32)>,
    pub timing: Option<Timing>,
    /// The NAL unit it was read from, for chips that want it that way.
    pub raw: Raw,
}

impl Vps {
    /// Parses a whole NAL unit of type 32, with its header.
    pub fn parse(nal: &[u8]) -> Res<Self> {
        let mut bits = Bits::new(nal.get(2..).ok_or(Fault::End)?);
        let b = &mut bits;
        let id = b.bits(4)? as u8;
        let base_layer_internal = b.flag()?;
        let base_layer_available = b.flag()?;
        let max_layers = 1 + b.bits(6)? as u8;
        let max_sub_layers_minus1 = b.bits(3)?;
        if max_sub_layers_minus1 > 6 {
            return Err(Fault::Invalid("vps_max_sub_layers_minus1"));
        }
        let temporal_id_nesting = b.flag()?;
        b.skip(16)?;
        let ptl = ProfileTierLevel::parse(b, max_sub_layers_minus1)?;
        let sub_layer_ordering_info_present = b.flag()?;
        let layers = max_sub_layers_minus1 as usize + 1;
        let mut ordering = vec![(0, 0, 0); layers];
        let first = if sub_layer_ordering_info_present { 0 } else { layers - 1 };
        for i in first..layers {
            let buffering = 1 + b.ue_max(15, "vps_max_dec_pic_buffering_minus1")? as u8;
            let reorder = b.ue_max(u32::from(buffering) - 1, "vps_max_num_reorder_pics")? as u8;
            ordering[i] = (buffering, reorder, b.ue_max(u32::MAX - 1, "vps_max_latency_increase_plus1")?);
        }
        for i in 0..first {
            ordering[i] = ordering[first];
        }
        let max_layer_id = b.bits(6)?;
        let layer_sets = b.ue_max(1023, "vps_num_layer_sets_minus1")?;
        for _ in 0..layer_sets {
            b.skip(max_layer_id + 1)?;
        }
        let mut timing = None;
        if b.flag()? {
            let (num_units_in_tick, time_scale) = (b.bits(32)?, b.bits(32)?);
            let num_ticks_poc_diff_one_minus1 = if b.flag()? { Some(b.ue()?) } else { None };
            timing = Some(Timing { num_units_in_tick, time_scale, num_ticks_poc_diff_one_minus1 });
        }
        Ok(Vps {
            raw: nal.into(),
            id,
            base_layer_internal,
            base_layer_available,
            max_layers,
            max_sub_layers: layers as u8,
            temporal_id_nesting,
            ptl,
            sub_layer_ordering_info_present,
            ordering,
            timing,
        })
    }
}
