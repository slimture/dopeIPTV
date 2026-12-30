//! A fake VA-API on top of `ytor.rs`: what the driver would get is read back.
//! H.264 and HEVC are decoded with parameter sets built from it. The slices' own numbers are also
//! in the stream, so there we check that both say the same. The same goes for VP9 and AV1.
use super::strom::{Parameters, Reference, Std};
use super::ytor::{Language, Res, State, bits, judge, told};
use dopeplayer::video::card::numbers::Plain;
use dopeplayer::video::card::surfaces::{Buffers, Needs};
use dopeplayer::video::gpu::vk::*;
use dopeplayer::video::vaapi::params::*;
use dopeplayer::video::{av1, h264, hevc, vp9};
use std::sync::Arc;

/// The slices are packed tightly, without start codes. Returns them with start codes, and where they
/// begin.
fn slices<T: Plain>(buffers: &Buffers, place: impl Fn(&T) -> (u32, u32, u32)) -> Res<(Vec<T>, Vec<u8>, Vec<u32>)> {
    let (mut list, mut data, mut offsets, mut end) = (Vec::new(), Vec::new(), Vec::new(), 0);
    for slice in buffers.control.chunks(size_of::<T>()) {
        let slice = T::read(slice).ok_or("en halv skiva")?;
        let (size, start, flag) = place(&slice);
        if start != end || flag != 0 || size == 0 {
            return Err(format!("skivan börjar på {start} och inte {end}, eller är delad"));
        }
        end = start + size;
        offsets.push(data.len() as u32);
        data.extend([0, 0, 1]);
        data.extend(buffers.data.get(start as usize..end as usize).ok_or("a slice outside the picture")?);
        list.push(slice);
    }
    if end as usize != buffers.data.len() || list.is_empty() {
        return Err(format!("skivorna slutar på {end} av {}", buffers.data.len()));
    }
    Ok((list, data, offsets))
}

/// Back to the order of the stream.
fn zigzag<const N: usize>(rows: &[u8; N]) -> [u8; N] {
    let side = N.isqrt();
    let mut places: Vec<_> = (0..N).map(|at| (at / side, at % side)).collect();
    // The diagonal changes direction: upwards when the sum is even.
    places.sort_by_key(|&(y, x)| (y + x, if (y + x) % 2 == 0 { x } else { y }));
    std::array::from_fn(|n| rows[places[n].0 * side + places[n].1])
}

impl Language for Va {
    const FIRST: u32 = 0x4000_0100;
    const LENDS: bool = cfg!(target_os = "linux");

    fn h264(state: &mut State, needs: &Needs, surface: usize, buffers: &Buffers, truth: &h264::Picture) -> Res<()> {
        use h264::Structure;
        let p = VAPictureParameterBufferH264::read(&buffers.picture).ok_or("fel storlek på bildens tal")?;
        let q = VAIQMatrixBufferH264::read(buffers.matrix.as_ref().ok_or("tabellerna saknas")?).ok_or("fel storlek på tabellerna")?;
        let (seq, pic) = (p.seq_fields, p.pic_fields);
        let (s, f) = (|at| bits(seq, at, 1) != 0, |at| bits(pic, at, 1) != 0);
        let field = f(5);
        let own = p.CurrPic;
        judge("H.264", &[
            ("ytan", own.picture_id == Self::FIRST + surface as u32),
            ("måtten", (u32::from(p.picture_width_in_mbs_minus1) + 1, u32::from(p.picture_height_in_mbs_minus1) + 1) == (needs.width / 16, needs.height / 16)),
            ("fältet", own.flags == match truth.structure { Structure::Frame => 0, Structure::Top => 2, Structure::Bottom => 4 } && field == (own.flags != 0)),
            ("det som är ledigt", seq >> 19 == 0 && pic >> 11 == 0 && !s(2) && p.num_slice_groups_minus1 == 0 && p.va_reserved == [0; 8]),
            ("numret", own.frame_idx == truth.frame_num && u32::from(p.frame_num) == truth.frame_num),
        ])?;
        let sps = h264::Sps {
            chroma_format_idc: bits(seq, 0, 2) as u8,
            gaps_in_frame_num_value_allowed: s(3),
            frame_mbs_only: s(4),
            mb_adaptive_frame_field: s(5),
            direct_8x8_inference: s(6),
            log2_max_frame_num: 4 + bits(seq, 8, 4) as u8,
            pic_order_cnt_type: bits(seq, 12, 2) as u8,
            log2_max_pic_order_cnt_lsb: 4 + bits(seq, 14, 4) as u8,
            delta_pic_order_always_zero: s(18),
            bit_depth_luma: 8 + p.bit_depth_luma_minus8,
            bit_depth_chroma: 8 + p.bit_depth_chroma_minus8,
            max_num_ref_frames: p.num_ref_frames,
            pic_width_in_mbs: u32::from(p.picture_width_in_mbs_minus1) + 1,
            pic_height_in_map_units: (u32::from(p.picture_height_in_mbs_minus1) + 1) / if s(4) { 1 } else { 2 },
            ..(*truth.sps).clone()
        };
        let mut scaling = h264::sps::ScalingLists { l4x4: q.ScalingList4x4.map(|l| zigzag(&l)), l8x8: truth.pps.scaling.l8x8 };
        scaling.l8x8[..2].copy_from_slice(&q.ScalingList8x8.map(|l| zigzag(&l)));
        let pps = h264::Pps {
            entropy_coding_mode: f(0),
            weighted_pred: f(1),
            weighted_bipred_idc: bits(pic, 2, 2) as u8,
            transform_8x8_mode: f(4),
            constrained_intra_pred: f(6),
            bottom_field_pic_order_in_frame_present: f(7),
            deblocking_filter_control_present: f(8),
            redundant_pic_cnt_present: f(9),
            pic_init_qp_minus26: p.pic_init_qp_minus26,
            pic_init_qs_minus26: p.pic_init_qs_minus26,
            chroma_qp_index_offset: p.chroma_qp_index_offset,
            second_chroma_qp_index_offset: p.second_chroma_qp_index_offset,
            slice_groups: None,
            scaling,
            ..(*truth.pps).clone()
        };
        let second = field && state.half.take() == Some(surface);
        let id = if second { state.surfaces[surface].as_ref().unwrap().id } else { state.place(surface, truth.id) };
        let mut refs = Vec::new();
        for (n, r) in p.ReferenceFrames.iter().enumerate() {
            let order = [r.TopFieldOrderCnt, r.BottomFieldOrderCnt];
            if r.picture_id == NONE {
                judge("en tom referens", &[("inget sägs om den", r.flags == h264_flags::INVALID && order == [0; 2] && r.frame_idx == 0)])?;
                continue;
            }
            use StdVideoDecodeH264ReferenceInfoFlags as R;
            let long = r.flags & h264_flags::LONG_TERM != 0;
            if long == (r.flags & h264_flags::SHORT_TERM != 0) || r.flags & 6 == 6 || r.flags >> 5 != 0 || r.flags & 1 != 0 {
                return Err(format!("en referens med flaggorna {:#x}", r.flags));
            }
            let flags = if long { R::used_for_long_term_reference } else { 0 }
                | if r.flags & h264_flags::TOP_FIELD != 0 { R::top_field_flag } else { 0 }
                | if r.flags & h264_flags::BOTTOM_FIELD != 0 { R::bottom_field_flag } else { 0 };
            let h264 = StdVideoDecodeH264ReferenceInfo { flags: StdVideoDecodeH264ReferenceInfoFlags(flags), FrameNum: r.frame_idx as u16, PicOrderCnt: order, ..Default::default() };
            refs.push(Reference { id: state.there(r.picture_id)?.id, slot: n as i32, h264, hevc: Default::default(), av1: Default::default() });
        }
        let (list, data, offsets) = slices::<VASliceParameterBufferH264>(buffers, |s| (s.slice_data_size, s.slice_data_offset, s.slice_data_flag))?;
        if list.len() != truth.slices.len() {
            return Err("fel antal skivor".into());
        }
        for (slice, right) in list.iter().zip(&truth.slices) {
            let h = &right.header;
            // Every place in the lists: the right picture, the right field and the same numbers as in the
            // picture's own list.
            let named = |list: usize| {
                let (theirs, ours) = (&slice.RefPicList[list], &right.ref_lists[list]);
                theirs.iter().enumerate().all(|(n, entry)| {
                    let Some(want) = ours.get(n).copied().flatten() else { return entry.picture_id == NONE && entry.flags == h264_flags::INVALID };
                    let kind = if want.long_term { h264_flags::LONG_TERM } else { h264_flags::SHORT_TERM };
                    let part = match want.part { Structure::Frame => 0, Structure::Top => 2, Structure::Bottom => 4 };
                    let frame = p.ReferenceFrames.iter().find(|r| r.picture_id == entry.picture_id);
                    state.there(entry.picture_id).is_ok_and(|s| s.name == truth.refs[usize::from(want.index)].id)
                        && entry.flags == kind | part
                        && frame.is_some_and(|r| (r.frame_idx, r.TopFieldOrderCnt, r.BottomFieldOrderCnt) == (entry.frame_idx, entry.TopFieldOrderCnt, entry.BottomFieldOrderCnt))
                })
            };
            let weighted = |list: usize| {
                let (theirs, denominators) = (&slice.weights[list], (slice.luma_log2_weight_denom, slice.chroma_log2_weight_denom));
                let Some(all) = &h.weights else { return denominators == (0, 0) && theirs.bytes().iter().all(|&b| b == 0) };
                let ours = if list == 0 { &all.l0 } else { &all.l1 };
                let one = [1i16 << all.luma_log2_weight_denom, 1 << all.chroma_log2_weight_denom];
                denominators == (all.luma_log2_weight_denom, all.chroma_log2_weight_denom)
                    && (theirs.luma_weight_flag != 0, theirs.chroma_weight_flag != 0) == (ours.iter().any(|w| w.luma.is_some()), ours.iter().any(|w| w.chroma.is_some()))
                    && ours.iter().enumerate().all(|(n, w)| {
                        let luma = w.luma.map_or((one[0], 0), |(a, b)| (i16::from(a), i16::from(b)));
                        let chroma = w.chroma.map_or([(one[1], 0); 2], |c| c.map(|(a, b)| (i16::from(a), i16::from(b))));
                        (theirs.luma_weight[n], theirs.luma_offset[n]) == luma && (0..2).all(|c| (theirs.chroma_weight[n][c], theirs.chroma_offset[n][c]) == chroma[c])
                    })
            };
            judge("H.264-skivan", &[
                ("början", u32::from(slice.slice_data_bit_offset) == h.header_bits && u32::from(slice.first_mb_in_slice) == h.first_mb_in_slice),
                ("sorten", slice.slice_type == h.slice_type_raw % 5 && (slice.direct_spatial_mv_pred_flag != 0) == h.direct_spatial_mv_pred),
                ("listornas längd", (0..2).all(|n| slice.num_ref_idx_active_minus1[n] == h.num_ref_idx_active[n].max(1) - 1)),
                ("stegen", (slice.cabac_init_idc, slice.slice_qp_delta) == (h.cabac_init_idc, h.slice_qp_delta)),
                ("kanterna", (slice.disable_deblocking_filter_idc, slice.slice_alpha_c0_offset_div2, slice.slice_beta_offset_div2) == (h.disable_deblocking_filter_idc, h.slice_alpha_c0_offset_div2, h.slice_beta_offset_div2)),
                ("listorna", named(0) && named(1)),
                ("vikterna", weighted(0) && weighted(1)),
            ])?;
        }
        use StdVideoDecodeH264PictureInfoFlags as P;
        let set = [(field, P::field_pic_flag), (truth.kind == h264::Kind::I, P::is_intra), (data[3] & 31 == 5, P::IdrPicFlag), (own.flags == 4, P::bottom_field_flag), (f(10), P::is_reference), (second, P::complementary_field_pair)];
        let std = StdVideoDecodeH264PictureInfo {
            flags: StdVideoDecodeH264PictureInfoFlags(set.iter().filter(|f| f.0).map(|f| f.1).sum()),
            seq_parameter_set_id: sps.id,
            pic_parameter_set_id: pps.id,
            frame_num: p.frame_num,
            PicOrderCnt: [own.TopFieldOrderCnt, own.BottomFieldOrderCnt],
            ..Default::default()
        };
        let live = state.live();
        match state.soft.decode(&Parameters::H264(Arc::new(sps), Arc::new(pps)), &Std::H264(std), &refs, &live, id, second, &data, &offsets)? {
            Some(picture) => state.done(surface, picture),
            None => state.half = Some(surface),
        }
        Ok(())
    }

    fn hevc(state: &mut State, needs: &Needs, surface: usize, buffers: &Buffers, truth: &hevc::Picture) -> Res<()> {
        let p = VAPictureParameterBufferHEVC::read(&buffers.picture).ok_or("fel storlek på bildens tal")?;
        let (pic, parse) = (p.pic_fields, p.slice_parsing_fields);
        let (f, g) = (|at| bits(pic, at, 1) != 0, |at| bits(parse, at, 1) != 0);
        let own = &truth.sps;
        let (width, height) = (u32::from(p.pic_width_in_luma_samples), u32::from(p.pic_height_in_luma_samples));
        judge("HEVC", &[
            ("ytan", p.CurrPic.picture_id == Self::FIRST + surface as u32 && p.CurrPic.flags == 0),
            ("måtten", (width, height) == (needs.width, needs.height)),
            ("det som är ledigt", pic >> 19 == 0 && parse >> 14 == 0 && p.va_reserved == [0; 8]),
            ("antalet uppsättningar", usize::from(p.num_short_term_ref_pic_sets) == own.short_term_rps.len() && usize::from(p.num_long_term_ref_pic_sps) == own.long_term_sps.len()),
            ("bildminnet", own.ordering.last().is_some_and(|o| o.0 == p.sps_max_dec_pic_buffering_minus1 + 1)),
            ("helbilden", (g(11), g(12), g(13)) == (truth.irap, truth.idr, truth.irap)),
        ])?;
        let lists = match &buffers.matrix {
            None => None,
            Some(data) => {
                let q = VAIQMatrixBufferHEVC::read(data).ok_or("fel storlek på tabellerna")?;
                let mut out = hevc::sps::ScalingList::default();
                for m in 0..6 {
                    out.lists[0][m][..16].copy_from_slice(&q.ScalingList4x4[m]);
                }
                (out.lists[1], out.lists[2], out.dc[0]) = (q.ScalingList8x8, q.ScalingList16x16, q.ScalingListDC16x16);
                for m in 0..2 {
                    (out.lists[3][3 * m], out.dc[1][3 * m]) = (q.ScalingList32x32[m], q.ScalingListDC32x32[m]);
                }
                Some(Box::new(out))
            }
        };
        if f(4) != lists.is_some() {
            return Err("HEVC: tabellerna och flaggan stämmer inte".into());
        }
        let (min_cb, min_tb, min_pcm) = (3 + p.log2_min_luma_coding_block_size_minus3, 2 + p.log2_min_transform_block_size_minus2, 3 + p.log2_min_pcm_luma_coding_block_size_minus3);
        let sps = hevc::Sps {
            chroma_format_idc: bits(pic, 0, 2) as u8,
            separate_colour_plane: f(2),
            width,
            height,
            bit_depth_luma: 8 + p.bit_depth_luma_minus8,
            bit_depth_chroma: 8 + p.bit_depth_chroma_minus8,
            log2_max_poc_lsb: 4 + p.log2_max_pic_order_cnt_lsb_minus4,
            log2_min_cb: min_cb,
            log2_ctb: min_cb + p.log2_diff_max_min_luma_coding_block_size,
            log2_min_tb: min_tb,
            log2_max_tb: min_tb + p.log2_diff_max_min_transform_block_size,
            max_transform_hierarchy_depth_inter: p.max_transform_hierarchy_depth_inter,
            max_transform_hierarchy_depth_intra: p.max_transform_hierarchy_depth_intra,
            scaling_list_enabled: f(4),
            scaling_list: None,
            amp_enabled: f(6),
            strong_intra_smoothing_enabled: f(7),
            sample_adaptive_offset_enabled: g(7),
            long_term_ref_pics_present: g(1),
            temporal_mvp_enabled: g(2),
            pcm: f(3).then_some(hevc::sps::Pcm {
                bit_depth_luma: 1 + p.pcm_sample_bit_depth_luma_minus1,
                bit_depth_chroma: 1 + p.pcm_sample_bit_depth_chroma_minus1,
                log2_min_cb: min_pcm,
                log2_max_cb: min_pcm + p.log2_diff_max_min_pcm_luma_coding_block_size,
                loop_filter_disabled: f(18),
            }),
            ..(**own).clone()
        };
        let (across, down) = sps.ctb_size();
        let bounds = |last: u8, end: u32, sizes: &[u16]| -> Vec<u32> {
            let mut at = 0;
            let inner = sizes[..usize::from(last)].iter().map(|&size| { at += 1 + u32::from(size); at });
            [0].into_iter().chain(inner).chain([end]).collect()
        };
        // What the GPU gets does not say whether the tiles are uniform, but the sizes do.
        let tiles = hevc::pps::Tiles::new(&sps, bounds(p.num_tile_columns_minus1, across, &p.column_width_minus1), bounds(p.num_tile_rows_minus1, down, &p.row_height_minus1), truth.pps.tiles.uniform_spacing, !f(14) || f(17));
        let pps = hevc::Pps {
            transform_skip_enabled: f(5),
            sign_data_hiding_enabled: f(8),
            constrained_intra_pred: f(9),
            cu_qp_delta_enabled: f(10),
            weighted_pred: f(11),
            weighted_bipred: f(12),
            transquant_bypass_enabled: f(13),
            tiles_enabled: f(14),
            entropy_coding_sync_enabled: f(15),
            loop_filter_across_slices_enabled: f(16),
            lists_modification_present: g(0),
            cabac_init_present: g(3),
            output_flag_present: g(4),
            dependent_slice_segments_enabled: g(5),
            slice_chroma_qp_offsets_present: g(6),
            deblocking_filter_override_enabled: g(8),
            deblocking_filter_disabled: g(9),
            slice_segment_header_extension_present: g(10),
            num_extra_slice_header_bits: p.num_extra_slice_header_bits,
            num_ref_idx_default_active: [1 + p.num_ref_idx_l0_default_active_minus1, 1 + p.num_ref_idx_l1_default_active_minus1],
            init_qp: 26 + p.init_qp_minus26,
            diff_cu_qp_delta_depth: p.diff_cu_qp_delta_depth,
            cb_qp_offset: p.pps_cb_qp_offset,
            cr_qp_offset: p.pps_cr_qp_offset,
            tiles,
            beta_offset_div2: p.pps_beta_offset_div2,
            tc_offset_div2: p.pps_tc_offset_div2,
            scaling_list: lists,
            log2_parallel_merge_level: 2 + p.log2_parallel_merge_level_minus2,
            ..(*truth.pps).clone()
        };
        let id = state.place(surface, truth.id);
        let mut refs = Vec::new();
        let mut sets = [[0xff; 8]; 3];
        let mut counts = [0; 3];
        for (n, r) in p.ReferenceFrames.iter().enumerate() {
            if r.picture_id == NONE {
                judge("en tom referens", &[("inget sägs om den", r.flags == hevc_flags::INVALID && r.pic_order_cnt == 0)])?;
                continue;
            }
            let there = state.there(r.picture_id)?.id;
            let kinds = [hevc_flags::CURR_BEFORE, hevc_flags::CURR_AFTER, hevc_flags::LT_CURR].map(|flag| r.flags & flag != 0);
            if kinds.iter().filter(|&&k| k).count() > 1 || r.flags & 7 != 0 || r.flags >> 7 != 0 {
                return Err(format!("en referens med flaggorna {:#x}", r.flags));
            }
            let Some(kind) = kinds.iter().position(|&k| k) else { continue };
            sets[kind][counts[kind]] = n as u8;
            counts[kind] += 1;
            let mut hevc = StdVideoDecodeH265ReferenceInfo { PicOrderCntVal: r.pic_order_cnt, ..Default::default() };
            hevc.flags.0 = if r.flags & hevc_flags::LONG_TERM != 0 { StdVideoDecodeH265ReferenceInfoFlags::used_for_long_term_reference } else { 0 };
            refs.push(Reference { id: there, slot: n as i32, h264: Default::default(), hevc, av1: Default::default() });
        }
        let (list, data, offsets) = slices::<VASliceParameterBufferHEVC>(buffers, |s| (s.slice_data_size, s.slice_data_offset, s.slice_data_flag))?;
        if list.len() != truth.slices.len() {
            return Err("fel antal skivor".into());
        }
        let header = &truth.slices[0].header;
        if p.st_rps_bits != if header.short_term_ref_pic_set_sps { 0 } else { header.short_term_ref_pic_set_bits } {
            return Err("HEVC: uppsättningen i skivans huvud".into());
        }
        for (n, (slice, right)) in list.iter().zip(&truth.slices).enumerate() {
            use hevc::slice::SliceType;
            let h = &right.header;
            let kind = match h.slice_type { SliceType::B => 0, SliceType::P => 1, SliceType::I => 2 };
            let named = |list: usize| {
                let ours = &right.ref_lists[list];
                slice.RefPicList[list].iter().enumerate().all(|(n, &entry)| {
                    let Some(&want) = ours.get(n) else { return entry == 0xff };
                    let frame = p.ReferenceFrames.get(usize::from(entry));
                    frame.is_some_and(|r| state.there(r.picture_id).is_ok_and(|s| Some(s.name) == truth.refs[usize::from(want)].id))
                })
            };
            let weighted = |list: usize| {
                let theirs = &slice.weights[list];
                let Some(all) = &h.weights else { return theirs.bytes().iter().all(|&b| b == 0) && slice.luma_log2_weight_denom == 0 };
                let chroma = slice.luma_log2_weight_denom as i8 + slice.delta_chroma_log2_weight_denom;
                (slice.luma_log2_weight_denom, chroma as u8) == (all.luma_log2_denom, all.chroma_log2_denom)
                    && all.lists[list].iter().enumerate().all(|(n, w)| {
                        (i16::from(theirs.delta_luma_weight[n]) + (1 << all.luma_log2_denom), i16::from(theirs.luma_offset[n])) == w.luma
                            && (0..2).all(|c| (i16::from(theirs.delta_chroma_weight[n][c]) + (1 << all.chroma_log2_denom), i16::from(theirs.ChromaOffset[n][c])) == w.chroma[c])
                    })
            };
            let flags = slice.LongSliceFlags;
            let rest = [h.sao_luma, h.sao_chroma, h.mvd_l1_zero, h.cabac_init, h.temporal_mvp_enabled, h.deblocking_filter_disabled, h.collocated_from_l0, h.loop_filter_across_slices_enabled];
            // The slice data starts after a one and zeros up to the next whole byte.
            let nal = &truth.data[right.nal.clone()];
            let raw = (slice.slice_data_byte_offset + u32::from(slice.slice_data_num_emu_prevn_bytes)) as usize;
            judge("HEVC-skivan", &[
                ("början", slice.slice_data_byte_offset == 2 + h.header_bits / 8 && h.header_bits % 8 == 0 && u32::from(slice.slice_data_num_emu_prevn_bytes) == h.header_escapes && nal[raw - 1] != 0 && nal[raw - 1].trailing_zeros() < 8),
                ("platsen", slice.slice_segment_address == h.slice_segment_address && (bits(flags, 0, 1) != 0) == (n + 1 == list.len()) && (bits(flags, 1, 1) != 0) == h.dependent_slice_segment),
                ("sorten", bits(flags, 2, 2) == kind && bits(flags, 4, 2) == u32::from(h.colour_plane_id)),
                ("flaggorna", told(flags >> 6, &rest)),
                ("rörelsen", slice.collocated_ref_idx == if h.temporal_mvp_enabled { h.collocated_ref_idx } else { 0xff }),
                ("listornas längd", (0..2).all(|n| slice.num_ref_idx_active_minus1[n] == h.num_ref_idx_active[n].max(1) - 1)),
                ("stegen", (truth.pps.init_qp + slice.slice_qp_delta, slice.slice_cb_qp_offset, slice.slice_cr_qp_offset) == (h.qp, h.cb_qp_offset, h.cr_qp_offset)),
                ("kanterna", (slice.slice_beta_offset_div2, slice.slice_tc_offset_div2) == (h.beta_offset_div2, h.tc_offset_div2)),
                ("sammanslagningen", kind == 2 || 5 - slice.five_minus_max_num_merge_cand == h.max_num_merge_cand),
                ("listorna", named(0) && named(1)),
                ("vikterna", weighted(0) && weighted(1)),
                ("ingångarna", (slice.num_entry_point_offsets, slice.entry_offset_to_subset_array, slice.va_reserved) == (0, 0, [0; 2])),
            ])?;
        }
        use StdVideoDecodeH265PictureInfoFlags as P;
        let set = [(g(11), P::IrapPicFlag), (g(12), P::IdrPicFlag), (true, P::IsReference), (header.short_term_ref_pic_set_sps, P::short_term_ref_pic_set_sps_flag)];
        let std = StdVideoDecodeH265PictureInfo {
            flags: StdVideoDecodeH265PictureInfoFlags(set.iter().filter(|f| f.0).map(|f| f.1).sum()),
            sps_video_parameter_set_id: sps.vps_id,
            pps_seq_parameter_set_id: sps.id,
            pps_pic_parameter_set_id: pps.id,
            NumDeltaPocsOfRefRpsIdx: header.short_term_rps.as_ref().filter(|_| !header.short_term_ref_pic_set_sps).map_or(0, |set| set.source_delta_pocs),
            PicOrderCntVal: p.CurrPic.pic_order_cnt,
            NumBitsForSTRefPicSetInSlice: p.st_rps_bits as u16,
            RefPicSetStCurrBefore: sets[0],
            RefPicSetStCurrAfter: sets[1],
            RefPicSetLtCurr: sets[2],
            ..Default::default()
        };
        let live = state.live();
        let picture = state.soft.decode(&Parameters::Hevc(Arc::new(sps), Arc::new(pps)), &Std::Hevc(std), &refs, &live, id, false, &data, &offsets)?;
        state.done(surface, picture.ok_or("ingen bild")?);
        Ok(())
    }

    fn vp9(state: &mut State, surface: usize, buffers: &Buffers, truth: &vp9::Coded) -> Res<()> {
        let p = VADecPictureParameterBufferVP9::read(&buffers.picture).ok_or("fel storlek på bildens tal")?;
        let slice = VASliceParameterBufferVP9::read(&buffers.control).ok_or("fel storlek på skivan")?;
        let (h, own, f) = (&truth.header, &truth.header.segmentation, p.pic_fields);
        let flag = |at| bits(f, at, 1) != 0;
        let names = p.reference_frames.map(|id| if id == NONE { None } else { state.there(id).ok().map(|s| s.name) });
        let slots = [19, 23, 27].map(|at| bits(f, at, 3) as u8);
        let biases = [22, 26, 30].map(flag);
        let parts = |n: usize| {
            let (theirs, ours) = (&slice.seg_param[n], own.segments[n]);
            if n > 0 && !own.enabled {
                return theirs.bytes().iter().all(|&b| b == 0);
            }
            let ours = if own.enabled { ours } else { Default::default() };
            let flags = u32::from(theirs.segment_flags);
            // The steps grow with the number in the stream, and the strength of the edges comes from 8.8.1.
            let level = ours.filter.map_or(i32::from(h.loop_filter.level), |v| (i32::from(v) + if own.absolute { 0 } else { i32::from(h.loop_filter.level) }).clamp(0, 63));
            let shift = h.loop_filter.level >> 5;
            let filter = (0..4).all(|r| (0..2).all(|m| {
                let delta = if !h.loop_filter.deltas { 0 } else { i32::from(h.loop_filter.reference[r]) + if r > 0 { i32::from(h.loop_filter.mode[m]) } else { 0 } };
                i32::from(theirs.filter_level[r][m]) == (level + (delta << shift)).clamp(0, 63)
            }));
            let steps = [theirs.luma_dc_quant_scale, theirs.luma_ac_quant_scale, theirs.chroma_dc_quant_scale, theirs.chroma_ac_quant_scale];
            // With eight bits the table for the higher numbers starts at four, and then it is linear for a while.
            let known = |index: i32| match index {
                ..=0 => Some(4),
                1..=95 => Some(index as i16 + 7),
                255.. => Some(1828),
                _ => None,
            };
            let q = h.quant_index(n);
            let whole = h.format.depth != 8 || [(steps[1], q), (steps[3], q + i32::from(h.uv_ac))].iter().all(|&(step, index)| known(index).is_none_or(|v| v == step));
            told(flags, &[ours.reference.is_some(), ours.reference.unwrap_or(0) & 1 != 0, ours.reference.unwrap_or(0) & 2 != 0, ours.skip]) && filter && steps.iter().all(|&s| s >= 4) && whole
        };
        judge("VP9", &[
            ("måtten", (usize::from(p.frame_width), usize::from(p.frame_height)) == (h.format.width, h.format.height) && (p.profile, p.bit_depth) == (h.profile, h.format.depth)),
            ("färgerna", flag(0) && flag(1)),
            ("sorten", (!flag(2), flag(3), flag(4), flag(5)) == (h.key, h.show, h.error_resilient, h.intra && !h.key)),
            ("rörelsen", flag(6) == h.high_precision && bits(f, 7, 3) == h.filter.into()),
            ("sammanhanget", (flag(10), bits(f, 11, 2), flag(13), bits(f, 14, 2)) == (h.parallel, h.reset_code.into(), h.refresh_context, h.context.into())),
            ("delarna", if own.enabled { flag(16) && (flag(17), flag(18)) == (own.temporal, own.update_map) } else { bits(f, 16, 3) == 0 }),
            ("platserna", (0..8).all(|n| names[n] == truth.held[n].filter(|&id| state.has(id)))),
            ("referenserna", if h.intra { slots == [0; 3] && biases == [false; 3] } else { slots == h.refs && biases[..] == h.sign_bias[1..] && slots.iter().all(|&s| names[usize::from(s)].is_some()) }),
            ("utan förlust", flag(31) == h.lossless),
            ("kanterna", (p.filter_level, p.sharpness_level) == (h.loop_filter.level, h.loop_filter.sharpness)),
            ("rutorna", (p.log2_tile_columns, p.log2_tile_rows) == h.tiles),
            ("huvudenas längd", (usize::from(p.frame_header_length_in_bytes), usize::from(p.frame_header_length_in_bytes) + usize::from(p.first_partition_size)) == (h.compressed, h.payload)),
            ("delarnas sannolikheter", (p.mb_segment_tree_probs, p.segment_pred_probs) == if own.enabled { (own.tree, own.predicted) } else { ([255; 7], [255; 3]) }),
            ("delarnas tal", (0..8).all(parts)),
            ("strömmen", (slice.slice_data_size as usize, slice.slice_data_offset, slice.slice_data_flag) == (truth.data.len(), 0, 0) && buffers.data == truth.data && buffers.matrix.is_none()),
        ])?;
        state.place(surface, truth.id);
        let picture = state.soft.run_vp9(h, &buffers.data)?;
        state.done(surface, picture);
        Ok(())
    }

    fn av1(state: &mut State, surface: usize, buffers: &Buffers, truth: &av1::Coded) -> Res<()> {
        let p = VADecPictureParameterBufferAV1::read(&buffers.picture).ok_or("fel storlek på bildens tal")?;
        let (h, seq) = (&truth.header, &truth.header.seq);
        let id = Self::FIRST + surface as u32;
        let names = p.ref_frame_map.map(|id| if id == NONE { None } else { state.there(id).ok().map(|s| s.name) });
        let block = if seq.use_128x128_superblock { 32 } else { 16 };
        let starts = |sizes: [u16; 63], own: &[usize]| {
            let mut at = 0;
            let all = own.windows(2).zip(sizes).all(|(w, size)| {
                let right = w[0] == at;
                at += (usize::from(size) + 1) * block;
                right && w[1] <= at && w[1] + block > at
            });
            all && sizes[own.len() - 1..].iter().all(|&s| s == 0)
        };
        let two = |v: u8| [v & 1 != 0, v & 2 != 0];
        let ([type0, type1], [step0, step1], [edge0, edge1], [mode0, mode1]) = (two(h.frame_type), two(h.delta_q_res), two(h.delta_lf_res), two(h.tx_mode));
        let strengths = |all: [u8; 8], first: [i32; 8], second: [i32; 8]| (0..8).all(|n| i32::from(all[n] >> 2) == first[n] && [0, 1, 2, 4][usize::from(all[n] & 3)] == second[n]);
        let signed = |a: &[i8], b: &[i32]| a.iter().zip(b).all(|(&a, &b)| i32::from(a) == b);
        let level = [p.filter_level[0], p.filter_level[1], p.filter_level_u, p.filter_level_v].map(i32::from);
        let (loops, matrices, repair) = (u32::from(p.loop_filter_info_fields), u32::from(p.qmatrix_fields), u32::from(p.loop_restoration_fields));
        let whole = 64usize << bits(repair, 6, 2);
        let mut end = 0;
        let mut found = Vec::new();
        for tile in buffers.control.chunks(size_of::<VASliceParameterBufferAV1>()) {
            let tile = VASliceParameterBufferAV1::read(tile).ok_or("en halv ruta")?;
            let (at, count) = *truth.tiles.get(found.len()).ok_or("för många rutor")?;
            let (start, size) = (tile.slice_data_offset, tile.slice_data_size);
            let data = buffers.data.get(start as usize..(start + size) as usize);
            found.push(start == end && tile.slice_data_flag == 0 && data == truth.data.get(at as usize..(at + count) as usize) && usize::from(tile.tile_row) * h.tile_cols + usize::from(tile.tile_column) == found.len());
            end += size;
        }
        judge("AV1", &[
            ("ytan", (p.current_frame, p.current_display_picture) == (id, id)),
            ("måtten", (usize::from(p.frame_width_minus1) + 1, usize::from(p.frame_height_minus1) + 1, p.superres_scale_denominator) == (h.upscaled_width, h.frame_height, 8)),
            ("färgerna", (p.profile, 8 + 2 * p.bit_depth_idx, p.matrix_coefficients) == (0, seq.bit_depth, seq.matrix_coefficients)),
            ("sekvensen", told(p.seq_info_fields, &[
                seq.still_picture, seq.use_128x128_superblock, seq.enable_filter_intra, seq.enable_intra_edge_filter, seq.enable_interintra_compound, seq.enable_masked_compound,
                seq.enable_dual_filter, seq.enable_order_hint, seq.enable_jnt_comp, seq.enable_cdef, false, seq.color_range, true, true, false, seq.film_grain_params_present,
            ])),
            ("jättemånga rutor", (p.anchor_frames_num, p.anchor_frames_list, p.tile_count_minus_1) == (0, 0, 0)),
            ("ordningen", (usize::from(p.primary_ref_frame), i32::from(p.order_hint)) == (h.primary_ref_frame, h.order_hint) && (!seq.enable_order_hint || p.order_hint_bits_minus_1 + 1 == seq.order_hint_bits)),
            ("platserna", (0..8).all(|n| names[n] == truth.held[n].as_ref().map(|held| held.id).filter(|&id| state.has(id)))),
            ("referenserna", if h.frame_is_intra { p.ref_frame_idx == [0; 7] } else { (0..7).all(|n| usize::from(p.ref_frame_idx[n]) == h.ref_frame_idx[n] && names[h.ref_frame_idx[n]].is_some()) }),
            ("antalet rutor", (usize::from(p.tile_cols), usize::from(p.tile_rows), usize::from(p.context_update_tile_id)) == (h.tile_cols, h.tile_rows, h.context_update_tile_id)),
            ("rutornas mått", starts(p.width_in_sbs_minus_1, &h.mi_col_starts[..=h.tile_cols]) && starts(p.height_in_sbs_minus_1, &h.mi_row_starts[..=h.tile_rows])),
            ("verktygen", told(p.pic_info_fields, &[
                type0, type1, h.show_frame, h.showable_frame, h.error_resilient_mode, h.disable_cdf_update, h.allow_screen_content_tools, h.force_integer_mv, h.allow_intrabc, false,
                h.allow_high_precision_mv, h.is_motion_mode_switchable, h.use_ref_frame_mvs, h.disable_frame_end_update_cdf, h.uniform_tile_spacing_flag, h.allow_warped_motion,
            ])),
            ("lägena", told(p.mode_control_fields, &[h.delta_q_present, step0, step1, h.delta_lf_present, edge0, edge1, h.delta_lf_multi, mode0, mode1, h.reference_select, h.reduced_tx_set, h.skip_mode_present])),
            ("filtret", p.interp_filter == h.interpolation_filter),
            ("kanterna", level == h.loop_filter_level && bits(loops, 0, 3) as i32 == h.loop_filter_sharpness && told(loops >> 3, &[h.loop_filter_delta_enabled, h.loop_filter_delta_update])),
            ("kanternas ändringar", signed(&p.ref_deltas, &h.loop_filter_ref_deltas) && signed(&p.mode_deltas, &h.loop_filter_mode_deltas)),
            ("stegen", i32::from(p.base_qindex) == h.base_q_idx && signed(&[p.y_dc_delta_q, p.u_dc_delta_q, p.v_dc_delta_q, p.u_ac_delta_q, p.v_ac_delta_q], &[h.delta_q_y_dc, h.delta_q_u_dc, h.delta_q_v_dc, h.delta_q_u_ac, h.delta_q_v_ac])),
            ("stegens tabeller", if h.using_qmatrix { [1, 5, 9].map(|at| bits(matrices, at, 4) as u8) == [h.qm_y, h.qm_u, h.qm_v] && matrices & 1 == 1 } else { matrices == 0 }),
            ("cdef", (p.cdef_damping_minus_3, p.cdef_bits) == (h.cdef_damping_minus_3, h.cdef_bits) && strengths(p.cdef_y_strengths, h.cdef_y_pri_strength, h.cdef_y_sec_strength) && strengths(p.cdef_uv_strengths, h.cdef_uv_pri_strength, h.cdef_uv_sec_strength)),
            ("lagningen", [0, 2, 4].map(|at| bits(repair, at, 2) as u8) == h.frame_restoration_type && repair >> 9 == 0),
            ("lagningens mått", h.frame_restoration_type == [0; 3] || [whole, whole >> bits(repair, 8, 1), whole >> bits(repair, 8, 1)] == h.loop_restoration_size),
            ("delarna", told(p.seg_info.segment_info_fields, &[h.segmentation_enabled, h.segmentation_update_map, h.segmentation_temporal_update, h.segmentation_update_data])),
            ("delarnas tal", (0..8).all(|n| told(p.seg_info.feature_mask[n].into(), &h.feature_enabled[n]) && p.seg_info.feature_data[n].map(i32::from) == h.feature_data[n])),
            ("rörelsen", p.wm.iter().enumerate().all(|(n, w)| w.wmtype == u32::from(h.gm_type[n + 1]) && w.wmmat[..6] == h.gm_params[n + 1] && w.wmmat[6..] == [0; 2] && (w.invalid == 0) == h.warp_valid(n + 1))),
            ("kornet", !h.film_grain_params.apply_grain && p.film_grain_info == [0; 44]),
            ("rutorna", found.len() == truth.tiles.len() && found.iter().all(|&right| right)),
            ("strömmen", buffers.data.len() == end as usize && buffers.matrix.is_none()),
        ])?;
        state.place(surface, truth.id);
        let picture = state.soft.run_av1(&truth.data)?;
        state.done(surface, picture);
        Ok(())
    }
}
