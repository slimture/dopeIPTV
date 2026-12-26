//! Direct3D 11 på låtsas: bilderna byggs av det som Windows skulle få (DXVA) och
//! avkodas av vår programvara. Det som DXVA inte säger, för att drivrutinen inte
//! behöver det, tas ur strömmens egna huvuden. VP9 och AV1 har hela huvudet i
//! strömmen, så där granskas att DXVA säger detsamma.
use super::strom::{Decoded, Parameters, Reference, Soft, Std};
use crate::common::{Seen, play, same};
use dopeplayer::demux::{Codec, Packet};
use dopeplayer::video::card::{Choice, Engine, Fault, Reply, Route};
use dopeplayer::video::d3d11::{Buffers, Card, Mapped, Needs, STAGES, Session, System, dxva::*};
use dopeplayer::video::gpu::vk::*;
use dopeplayer::video::{av1, h264, hevc, vp9};
use std::collections::HashSet;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

type Res<T> = Result<T, String>;

/// Vad som går fel, och vid vilken gång i ordningen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fail {
    Open,
    Decode,
    Copy,
    Read,
    Hang,
}

/// Hur ett låtsaskort är.
#[derive(Debug, Clone, Copy, Default)]
pub struct Setup {
    /// Extra byte efter var rad.
    pub gap: usize,
    /// Så många gånger är bilden inte klar när någon frågar.
    pub late: usize,
    pub fail: Option<(Fail, usize)>,
}

pub fn setups() -> Vec<Setup> {
    vec![Setup::default(), Setup { gap: 112, late: 2, fail: None }]
}

/// Bilden som just nu lämnas till kortet, så som strömmen beskriver den.
enum Truth {
    H264(Box<h264::Picture>),
    Hevc(Box<hevc::Picture>),
    Vp9(Box<vp9::Coded>),
    Av1(Box<av1::Coded>),
}

#[derive(Default)]
pub struct World {
    setup: Setup,
    /// Bilderna i den ordning de kommer: två när de är fält.
    truth: Mutex<Vec<Truth>>,
    pub wrong: Mutex<Vec<String>>,
    pub decoded: AtomicUsize,
    alive: AtomicUsize,
    copies: AtomicUsize,
    reads: AtomicUsize,
}

impl World {
    fn fails(&self, how: Fail, at: usize) -> Result<(), Fault> {
        if self.setup.fail == Some((how, at)) { Err(Fault::Gone(format!("låtsasfel: {how:?}"))) } else { Ok(()) }
    }

    fn complain(&self, why: String) -> Fault {
        self.wrong.lock().unwrap().push(why.clone());
        Fault::Gone(why)
    }
}

/// Lägger undan det som strömmen säger innan kortet får bilden.
struct Watch(Card<Fake>, Arc<World>);

impl Watch {
    fn tell(&self, truth: Vec<Truth>) {
        *self.1.truth.lock().unwrap() = truth;
    }
}

impl Engine for Watch {
    fn name(&self) -> String {
        self.0.name()
    }

    fn h264(&mut self, fields: &[&h264::Picture], reply: Reply) -> Result<(), Fault> {
        self.tell(fields.iter().map(|&f| Truth::H264(Box::new(f.clone()))).collect());
        self.0.h264(fields, reply)
    }

    fn hevc(&mut self, picture: &hevc::Picture, reply: Reply) -> Result<(), Fault> {
        self.tell(vec![Truth::Hevc(Box::new(picture.clone()))]);
        self.0.hevc(picture, reply)
    }

    fn vp9(&mut self, picture: &vp9::Coded, reply: Reply) -> Result<(), Fault> {
        self.tell(vec![Truth::Vp9(Box::new(picture.clone()))]);
        self.0.vp9(picture, reply)
    }

    fn av1(&mut self, picture: &av1::Coded, reply: Reply) -> Result<(), Fault> {
        self.tell(vec![Truth::Av1(Box::new(picture.clone()))]);
        self.0.av1(picture, reply)
    }
}

struct Fake(Arc<World>);

impl System for Fake {
    type Session = FakeSession;

    fn name(&self) -> String {
        "låtsaskort".into()
    }

    fn open(&self, needs: &Needs) -> Result<FakeSession, Fault> {
        self.0.fails(Fail::Open, 0)?;
        let (width, height) = needs.room();
        if width < needs.width || height < needs.height || width % 16 != 0 || height % 16 != 0 || !matches!(needs.depth, 8 | 10) {
            return Err(self.0.complain(format!("konstiga mått: {needs:?}")));
        }
        self.0.alive.fetch_add(1, Ordering::Relaxed);
        Ok(FakeSession {
            world: self.0.clone(),
            needs: *needs,
            state: Mutex::new(State { soft: Soft::default(), surfaces: (0..needs.surfaces).map(|_| None).collect(), half: None, number: 0 }),
            stages: std::array::from_fn(|_| Mutex::new(None)),
        })
    }
}

/// Det som ligger på en yta.
struct Surface {
    /// Ett nytt nummer för varje bild, och strömmens eget.
    id: u32,
    name: u32,
    picture: Option<Arc<Decoded>>,
}

struct State {
    soft: Soft,
    surfaces: Vec<Option<Surface>>,
    /// Ytan som har fått ett fält och väntar på det andra.
    half: Option<usize>,
    number: u32,
}

pub struct FakeSession {
    world: Arc<World>,
    needs: Needs,
    state: Mutex<State>,
    /// Bilden, och hur många gånger till den inte är klar.
    stages: [Mutex<Option<(Arc<Decoded>, usize)>>; STAGES],
}

impl Drop for FakeSession {
    fn drop(&mut self) {
        self.world.alive.fetch_sub(1, Ordering::Relaxed);
    }
}

impl Session for FakeSession {
    fn decode(&self, surface: usize, buffers: &Buffers) -> Result<(), Fault> {
        self.world.fails(Fail::Decode, self.world.decoded.fetch_add(1, Ordering::Relaxed))?;
        let truth = self.world.truth.lock().unwrap().remove(0);
        let mut state = self.state.lock().unwrap();
        state.number += 1;
        state.decode(&self.needs, surface, buffers, &truth).map_err(|why| self.world.complain(why))
    }

    fn copy(&self, surface: usize, stage: usize) -> Result<(), Fault> {
        self.world.fails(Fail::Copy, self.world.copies.fetch_add(1, Ordering::Relaxed))?;
        let state = self.state.lock().unwrap();
        let picture = state.surfaces[surface].as_ref().and_then(|s| s.picture.clone()).ok_or_else(|| self.world.complain("ytan är tom, eller har bara ett fält".into()))?;
        if self.stages[stage].lock().unwrap().replace((picture, self.world.setup.late)).is_some() {
            return Err(self.world.complain("bilden i minnet skrevs över".into()));
        }
        Ok(())
    }

    fn read(&self, stage: usize, take: &mut dyn FnMut(Mapped)) -> Result<bool, Fault> {
        let at = self.world.reads.load(Ordering::Relaxed);
        if self.world.setup.fail == Some((Fail::Hang, at)) {
            return Ok(false);
        }
        let mut place = self.stages[stage].lock().unwrap();
        let (picture, late) = place.as_mut().ok_or_else(|| self.world.complain("ingen bild att läsa".into()))?;
        if *late > 0 {
            *late -= 1;
            return Ok(false);
        }
        let picture = picture.clone();
        *place = None;
        self.world.reads.fetch_add(1, Ordering::Relaxed);
        self.world.fails(Fail::Read, at)?;
        let size = if self.needs.depth > 8 { 2 } else { 1 };
        if (picture.width, picture.height, picture.luma.len()) != (self.needs.width as usize, self.needs.height as usize, picture.width * picture.height * size) {
            return Err(self.world.complain(format!("bilden är {}x{}, men {:?}", picture.width, picture.height, self.needs)));
        }
        let row = picture.width * size;
        let pitch = self.needs.room().0 as usize * size + self.world.setup.gap;
        let spread = |rows: &[u8]| rows.chunks(row).flat_map(|r| r.iter().copied().chain(std::iter::repeat_n(0xa5, pitch - row))).collect::<Vec<u8>>();
        let (luma, chroma) = (spread(&picture.luma), spread(&picture.chroma));
        // Efter sista raden finns inget att läsa.
        take(Mapped { luma: &luma[..luma.len() - (pitch - row)], chroma: &chroma[..chroma.len() - (pitch - row)], pitch });
        Ok(true)
    }
}

/// Skivorna, som ligger tätt och börjar med en startkod.
fn slices(buffers: &Buffers) -> Res<Vec<u32>> {
    let mut end = 0;
    let mut starts = Vec::new();
    for slice in buffers.control.chunks(10) {
        let slice = DXVA_Slice_Short::read(slice).ok_or("en halv skiva")?;
        let (start, size, chopped) = (slice.BSNALunitDataLocation, slice.SliceBytesInBuffer, slice.wBadSliceChopping);
        if start != end || chopped != 0 {
            return Err(format!("skivan börjar på {start} och inte {end}"));
        }
        end = start + size;
        starts.push(start);
    }
    if end as usize != buffers.data.len() || end % 128 != 0 || starts.is_empty() {
        return Err(format!("skivorna slutar på {end} av {}", buffers.data.len()));
    }
    Ok(starts)
}

/// Så många bitar från en plats, som ett tal.
fn bits(value: u32, at: u32, count: u32) -> u32 {
    value >> at & ((1 << count) - 1)
}

/// Bitarna i ordning, och inget efter dem.
fn told(value: u32, list: &[bool]) -> bool {
    list.iter().enumerate().all(|(at, &on)| (value >> at & 1 != 0) == on) && value >> list.len() == 0
}

fn judge(what: &str, list: &[(&str, bool)]) -> Res<()> {
    list.iter().find(|(_, right)| !right).map_or(Ok(()), |(name, _)| Err(format!("{what}: {name} stämmer inte")))
}

impl State {
    fn decode(&mut self, needs: &Needs, surface: usize, buffers: &Buffers, truth: &Truth) -> Res<()> {
        if surface >= self.surfaces.len() {
            return Err("ytan finns inte".into());
        }
        match truth {
            Truth::H264(truth) => self.h264(needs, surface, buffers, truth),
            Truth::Hevc(truth) => self.hevc(needs, surface, buffers, truth),
            Truth::Vp9(truth) => self.vp9(surface, buffers, truth),
            Truth::Av1(truth) => self.av1(surface, buffers, truth),
        }
    }

    /// Den nya bilden på ytan, som tar bort det som låg där.
    fn place(&mut self, surface: usize, name: u32) -> u32 {
        self.surfaces[surface] = Some(Surface { id: self.number, name, picture: None });
        self.number
    }

    fn live(&self) -> HashSet<u32> {
        self.surfaces.iter().flatten().map(|s| s.id).collect()
    }

    fn done(&mut self, surface: usize, picture: Decoded) {
        self.surfaces[surface].as_mut().unwrap().picture = Some(Arc::new(picture));
    }

    /// Bilden på en yta som kortet får namnet på.
    fn there(&self, entry: u8) -> Res<&Surface> {
        self.surfaces.get(usize::from(entry & 0x7f)).and_then(Option::as_ref).ok_or(format!("yta {entry:#x} är tom"))
    }

    fn h264(&mut self, needs: &Needs, surface: usize, buffers: &Buffers, truth: &h264::Picture) -> Res<()> {
        let p = DXVA_PicParams_H264::read(buffers.picture).ok_or("fel storlek på bildens tal")?;
        let q = DXVA_Qmatrix_H264::read(buffers.matrix.ok_or("tabellerna saknas")?).ok_or("fel storlek på tabellerna")?;
        let flags = u32::from(p.wBitFields);
        let flag = |at| bits(flags, at, 1) != 0;
        let (field, bottom) = (flag(0), p.CurrPic >> 7 != 0);
        let number = p.StatusReportFeedbackNumber;
        judge("H.264", &[
            ("ytan", usize::from(p.CurrPic & 0x7f) == surface),
            ("numret", number != 0),
            ("det som aldrig ändras", bits(flags, 2, 2) == 0 && flag(11) && p.ContinuationFlag == 1 && p.Reserved16Bits == 3 && p.num_slice_groups_minus1 == 0),
            ("måtten", (u32::from(p.wFrameWidthInMbsMinus1) + 1, u32::from(p.wFrameHeightInMbsMinus1) + 1) == (needs.width / 16, needs.height / 16)),
            ("bara ett av fält och mbaff", !(field && flag(1))),
            ("egna block", flag(15) == (truth.kind == h264::Kind::I)),
        ])?;
        let frame_only = flag(12);
        // Utan fält i bilden är MbaffFrameFlag det som sekvensen säger.
        let mbaff = if field { truth.sps.mb_adaptive_frame_field } else { flag(1) };
        let sps = h264::Sps {
            chroma_format_idc: bits(flags, 4, 2) as u8,
            bit_depth_luma: 8 + p.bit_depth_luma_minus8,
            bit_depth_chroma: 8 + p.bit_depth_chroma_minus8,
            log2_max_frame_num: 4 + p.log2_max_frame_num_minus4,
            pic_order_cnt_type: p.pic_order_cnt_type,
            log2_max_pic_order_cnt_lsb: 4 + p.log2_max_pic_order_cnt_lsb_minus4,
            delta_pic_order_always_zero: p.delta_pic_order_always_zero_flag != 0,
            max_num_ref_frames: p.num_ref_frames,
            pic_width_in_mbs: u32::from(p.wFrameWidthInMbsMinus1) + 1,
            pic_height_in_map_units: (u32::from(p.wFrameHeightInMbsMinus1) + 1) / if frame_only { 1 } else { 2 },
            frame_mbs_only: frame_only,
            mb_adaptive_frame_field: mbaff,
            direct_8x8_inference: p.direct_8x8_inference_flag != 0,
            ..(*truth.sps).clone()
        };
        let mut scaling = h264::sps::ScalingLists { l4x4: q.bScalingLists4x4, l8x8: truth.pps.scaling.l8x8 };
        scaling.l8x8[..2].copy_from_slice(&{ q.bScalingLists8x8 });
        let pps = h264::Pps {
            entropy_coding_mode: p.entropy_coding_mode_flag != 0,
            bottom_field_pic_order_in_frame_present: p.pic_order_present_flag != 0,
            slice_groups: None,
            num_ref_idx_default_active: [1 + p.num_ref_idx_l0_active_minus1, 1 + p.num_ref_idx_l1_active_minus1],
            weighted_pred: flag(8),
            weighted_bipred_idc: bits(flags, 9, 2) as u8,
            pic_init_qp_minus26: p.pic_init_qp_minus26,
            pic_init_qs_minus26: p.pic_init_qs_minus26,
            chroma_qp_index_offset: p.chroma_qp_index_offset,
            second_chroma_qp_index_offset: p.second_chroma_qp_index_offset,
            deblocking_filter_control_present: p.deblocking_filter_control_present_flag != 0,
            constrained_intra_pred: flag(7),
            redundant_pic_cnt_present: p.redundant_pic_cnt_present_flag != 0,
            transform_8x8_mode: flag(13),
            scaling,
            ..(*truth.pps).clone()
        };
        let second = field && self.half.take() == Some(surface);
        let id = if second { self.surfaces[surface].as_ref().unwrap().id } else { self.place(surface, truth.id) };
        let used = p.UsedForReferenceFlags;
        let mut refs = Vec::new();
        for (n, &entry) in p.RefFrameList.iter().enumerate() {
            let marks = bits(used, 2 * n as u32, 2);
            let (order, frame) = ({ p.FieldOrderCntList }[n], { p.FrameNumList }[n]);
            if entry == NONE {
                judge("en tom referens", &[("inget sägs om den", marks == 0 && order == [0; 2] && frame == 0)])?;
                continue;
            }
            use StdVideoDecodeH264ReferenceInfoFlags as R;
            let there = self.there(entry)?.id;
            let mut flags = if entry >> 7 != 0 { R::used_for_long_term_reference } else { 0 };
            match marks {
                0 => return Err("en referens som inte används".into()),
                1 => flags |= R::top_field_flag,
                2 => flags |= R::bottom_field_flag,
                _ => {}
            }
            let h264 = StdVideoDecodeH264ReferenceInfo { flags: StdVideoDecodeH264ReferenceInfoFlags(flags), FrameNum: frame, PicOrderCnt: order, ..Default::default() };
            refs.push(Reference { id: there, slot: n as i32, h264, hevc: Default::default(), av1: Default::default() });
        }
        let offsets = slices(buffers)?;
        use StdVideoDecodeH264PictureInfoFlags as P;
        let idr = buffers.data[3] & 31 == 5;
        let list = [(field, P::field_pic_flag), (flag(15), P::is_intra), (idr, P::IdrPicFlag), (bottom, P::bottom_field_flag), (flag(6), P::is_reference), (second, P::complementary_field_pair)];
        let std = StdVideoDecodeH264PictureInfo {
            flags: StdVideoDecodeH264PictureInfoFlags(list.iter().filter(|f| f.0).map(|f| f.1).sum()),
            seq_parameter_set_id: sps.id,
            pic_parameter_set_id: pps.id,
            frame_num: p.frame_num,
            PicOrderCnt: p.CurrFieldOrderCnt,
            ..Default::default()
        };
        let live = self.live();
        match self.soft.decode(&Parameters::H264(Arc::new(sps), Arc::new(pps)), &Std::H264(std), &refs, &live, id, second, buffers.data, &offsets)? {
            Some(picture) => self.done(surface, picture),
            None => self.half = Some(surface),
        }
        Ok(())
    }

    fn hevc(&mut self, needs: &Needs, surface: usize, buffers: &Buffers, truth: &hevc::Picture) -> Res<()> {
        let p = DXVA_PicParams_HEVC::read(buffers.picture).ok_or("fel storlek på bildens tal")?;
        let format = u32::from(p.wFormatAndSequenceInfoFlags);
        let (tools, settings) = (p.dwCodingParamToolFlags, p.dwCodingSettingPicturePropertyFlags);
        let tool = |at| bits(tools, at, 1) != 0;
        let set = |at| bits(settings, at, 1) != 0;
        let own = &truth.sps;
        let min_cb = 3 + p.log2_min_luma_coding_block_size_minus3;
        let min_tb = 2 + p.log2_min_transform_block_size_minus2;
        let (width, height) = (u32::from(p.PicWidthInMinCbsY) << min_cb, u32::from(p.PicHeightInMinCbsY) << min_cb);
        let number = p.StatusReportFeedbackNumber;
        judge("HEVC", &[
            ("ytan", usize::from(p.CurrPic) == surface),
            ("numret", number != 0),
            ("måtten", (width, height) == (needs.width, needs.height)),
            ("det som är ledigt", format >> 13 == 0 && tools >> 27 == 0 && settings >> 19 == 0),
            ("antalet uppsättningar", usize::from(p.num_short_term_ref_pic_sets) == own.short_term_rps.len() && usize::from(p.num_long_term_ref_pics_sps) == own.long_term_sps.len()),
            ("bildminnet", own.ordering.last().is_some_and(|o| o.0 == p.sps_max_dec_pic_buffering_minus1 + 1)),
        ])?;
        let min_pcm = 3 + bits(tools, 12, 2) as u8;
        let lists = match buffers.matrix {
            None => None,
            Some(data) => {
                let q = DXVA_Qmatrix_HEVC::read(data).ok_or("fel storlek på tabellerna")?;
                let mut out = hevc::sps::ScalingList::default();
                for m in 0..6 {
                    out.lists[0][m][..16].copy_from_slice(&{ q.ucScalingLists0 }[m]);
                }
                (out.lists[1], out.lists[2], out.dc[0]) = (q.ucScalingLists1, q.ucScalingLists2, q.ucScalingListDCCoefSizeID2);
                for m in 0..2 {
                    (out.lists[3][3 * m], out.dc[1][3 * m]) = ({ q.ucScalingLists3 }[m], { q.ucScalingListDCCoefSizeID3 }[m]);
                }
                Some(Box::new(out))
            }
        };
        if tool(0) != lists.is_some() {
            return Err("HEVC: tabellerna och flaggan stämmer inte".into());
        }
        let sps = hevc::Sps {
            chroma_format_idc: bits(format, 0, 2) as u8,
            separate_colour_plane: bits(format, 2, 1) != 0,
            width,
            height,
            bit_depth_luma: 8 + bits(format, 3, 3) as u8,
            bit_depth_chroma: 8 + bits(format, 6, 3) as u8,
            log2_max_poc_lsb: 4 + bits(format, 9, 4) as u8,
            log2_min_cb: min_cb,
            log2_ctb: min_cb + p.log2_diff_max_min_luma_coding_block_size,
            log2_min_tb: min_tb,
            log2_max_tb: min_tb + p.log2_diff_max_min_transform_block_size,
            max_transform_hierarchy_depth_inter: p.max_transform_hierarchy_depth_inter,
            max_transform_hierarchy_depth_intra: p.max_transform_hierarchy_depth_intra,
            scaling_list_enabled: tool(0),
            scaling_list: None,
            amp_enabled: tool(1),
            sample_adaptive_offset_enabled: tool(2),
            pcm: tool(3).then_some(hevc::sps::Pcm {
                bit_depth_luma: 1 + bits(tools, 4, 4) as u8,
                bit_depth_chroma: 1 + bits(tools, 8, 4) as u8,
                log2_min_cb: min_pcm,
                log2_max_cb: min_pcm + bits(tools, 14, 2) as u8,
                loop_filter_disabled: tool(16),
            }),
            long_term_ref_pics_present: tool(17),
            temporal_mvp_enabled: tool(18),
            strong_intra_smoothing_enabled: tool(19),
            ..(**own).clone()
        };
        let (across, down) = sps.ctb_size();
        let (columns, rows) = (u32::from(p.num_tile_columns_minus1) + 1, u32::from(p.num_tile_rows_minus1) + 1);
        // Jämna rutor räknas ut som i 6.5.1.
        let bounds = |count: u32, end: u32, sizes: &[u16]| -> Vec<u32> {
            if set(9) || count == 1 {
                return (0..=count).map(|n| n * end / count).collect();
            }
            let mut at = 0;
            let inner = sizes[..count as usize - 1].iter().map(|&size| { at += 1 + u32::from(size); at });
            [0].into_iter().chain(inner).chain([end]).collect()
        };
        let tiles = hevc::pps::Tiles::new(&sps, bounds(columns, across, &{ p.column_width_minus1 }), bounds(rows, down, &{ p.row_height_minus1 }), !set(7) || set(9), !set(7) || set(10));
        let pps = hevc::Pps {
            dependent_slice_segments_enabled: tool(20),
            output_flag_present: tool(21),
            num_extra_slice_header_bits: bits(tools, 22, 3) as u8,
            sign_data_hiding_enabled: tool(25),
            cabac_init_present: tool(26),
            num_ref_idx_default_active: [1 + p.num_ref_idx_l0_default_active_minus1, 1 + p.num_ref_idx_l1_default_active_minus1],
            init_qp: 26 + p.init_qp_minus26,
            constrained_intra_pred: set(0),
            transform_skip_enabled: set(1),
            cu_qp_delta_enabled: set(2),
            diff_cu_qp_delta_depth: p.diff_cu_qp_delta_depth,
            cb_qp_offset: p.pps_cb_qp_offset,
            cr_qp_offset: p.pps_cr_qp_offset,
            slice_chroma_qp_offsets_present: set(3),
            weighted_pred: set(4),
            weighted_bipred: set(5),
            transquant_bypass_enabled: set(6),
            tiles_enabled: set(7),
            entropy_coding_sync_enabled: set(8),
            tiles,
            loop_filter_across_slices_enabled: set(11),
            deblocking_filter_override_enabled: set(12),
            deblocking_filter_disabled: set(13),
            beta_offset_div2: p.pps_beta_offset_div2,
            tc_offset_div2: p.pps_tc_offset_div2,
            scaling_list: lists,
            lists_modification_present: set(14),
            log2_parallel_merge_level: 2 + p.log2_parallel_merge_level_minus2,
            slice_segment_header_extension_present: set(15),
            ..(*truth.pps).clone()
        };
        let id = self.place(surface, truth.id);
        let mut refs = Vec::new();
        let mut set_of = |indices: [u8; 8]| -> Res<[u8; 8]> {
            let mut out = [NONE; 8];
            for (out, &index) in out.iter_mut().zip(indices.iter().take_while(|&&index| index != NONE)) {
                let entry = *{ p.RefPicList }.get(usize::from(index)).filter(|&&entry| entry != NONE).ok_or("en referens utanför listan")?;
                let mut hevc = StdVideoDecodeH265ReferenceInfo { PicOrderCntVal: { p.PicOrderCntValList }[usize::from(index)], ..Default::default() };
                hevc.flags.0 = if entry >> 7 != 0 { StdVideoDecodeH265ReferenceInfoFlags::used_for_long_term_reference } else { 0 };
                refs.push(Reference { id: self.there(entry)?.id, slot: index.into(), h264: Default::default(), hevc, av1: Default::default() });
                *out = index;
            }
            Ok(out)
        };
        let sets = [set_of(p.RefPicSetStCurrBefore)?, set_of(p.RefPicSetStCurrAfter)?, set_of(p.RefPicSetLtCurr)?];
        for entry in { p.RefPicList }.into_iter().filter(|&entry| entry != NONE) {
            self.there(entry)?;
        }
        let header = &truth.slices[0].header;
        let in_header = header.short_term_rps.as_ref().filter(|_| !header.short_term_ref_pic_set_sps);
        if in_header.map_or(0, |set| set.source_delta_pocs) != p.ucNumDeltaPocsOfRefRpsIdx || set(18) != set(16) {
            return Err("HEVC: uppsättningen i skivans huvud".into());
        }
        use StdVideoDecodeH265PictureInfoFlags as P;
        let list = [(set(16), P::IrapPicFlag), (set(17), P::IdrPicFlag), (true, P::IsReference), (header.short_term_ref_pic_set_sps, P::short_term_ref_pic_set_sps_flag)];
        let std = StdVideoDecodeH265PictureInfo {
            flags: StdVideoDecodeH265PictureInfoFlags(list.iter().filter(|f| f.0).map(|f| f.1).sum()),
            sps_video_parameter_set_id: sps.vps_id,
            pps_seq_parameter_set_id: sps.id,
            pps_pic_parameter_set_id: pps.id,
            NumDeltaPocsOfRefRpsIdx: p.ucNumDeltaPocsOfRefRpsIdx,
            PicOrderCntVal: p.CurrPicOrderCntVal,
            NumBitsForSTRefPicSetInSlice: p.wNumBitsForShortTermRPSInSlice,
            RefPicSetStCurrBefore: sets[0],
            RefPicSetStCurrAfter: sets[1],
            RefPicSetLtCurr: sets[2],
            ..Default::default()
        };
        let (offsets, live) = (slices(buffers)?, self.live());
        let picture = self.soft.decode(&Parameters::Hevc(Arc::new(sps), Arc::new(pps)), &Std::Hevc(std), &refs, &live, id, false, buffers.data, &offsets)?;
        self.done(surface, picture.ok_or("ingen bild")?);
        Ok(())
    }

    /// Strömmens namn på bilden på varje yta i listan.
    fn names(&self, map: [u8; 8]) -> [Option<u32>; 8] {
        map.map(|entry| if entry == NONE { None } else { self.there(entry).ok().map(|s| s.name) })
    }

    /// En bild från före kortets start finns inte där.
    fn has(&self, name: u32) -> bool {
        self.surfaces.iter().flatten().any(|s| s.name == name)
    }

    fn vp9(&mut self, surface: usize, buffers: &Buffers, truth: &vp9::Coded) -> Res<()> {
        let p = DXVA_PicParams_VP9::read(buffers.picture).ok_or("fel storlek på bildens tal")?;
        let slice = DXVA_Slice_Short::read(buffers.control).ok_or("fel storlek på skivan")?;
        let (h, s, own) = (&truth.header, p.stVP9Segments, &truth.header.segmentation);
        let (format, start, size) = (u32::from(p.wFormatAndPictureInfoFlags), slice.BSNALunitDataLocation, slice.SliceBytesInBuffer as usize);
        let sizes = (p.width as usize, p.height as usize);
        let (widths, heights, number) = (p.ref_frame_coded_width, p.ref_frame_coded_height, p.StatusReportFeedbackNumber);
        let (first, second, base) = (p.uncompressed_header_size_byte_aligned, p.first_partition_size, p.base_qindex);
        let map = p.ref_frame_map;
        let features = std::array::from_fn::<_, 8, _>(|n| {
            let data = |k: usize| (s.feature_mask[n] >> k & 1 != 0).then_some({ s.feature_data }[n][k]);
            vp9::Segment { quant: data(0), filter: data(1), reference: data(2).map(|v| v as u8), skip: data(3).is_some() }
        });
        judge("VP9", &[
            ("ytan", usize::from(p.CurrPic) == surface && number != 0),
            ("måtten", sizes == (h.format.width, h.format.height) && (p.BitDepthMinus8Luma + 8, p.BitDepthMinus8Chroma + 8) == (h.format.depth, h.format.depth)),
            ("sorten", p.profile == h.profile && (bits(format, 0, 1) == 0) == h.key && (bits(format, 8, 1) != 0) == (h.intra && !h.key)),
            ("flaggorna", (bits(format, 1, 1) != 0, bits(format, 2, 1) != 0, bits(format, 6, 1) != 0, bits(format, 7, 1) != 0) == (h.show, h.error_resilient, h.refresh_context, h.parallel)),
            ("färgerna", bits(format, 3, 3) == 3),
            ("sammanhanget", (bits(format, 9, 2), bits(format, 11, 2)) == (h.context.into(), h.reset_code.into()) && (bits(format, 13, 1) != 0) == h.high_precision && format >> 14 == 0),
            ("filtret", p.interp_filter == h.filter),
            ("platserna", (0..8).all(|n| self.names(map)[n] == truth.held[n].filter(|&id| self.has(id)))),
            ("platsernas mått", (0..8).all(|n| if map[n] == NONE { (widths[n], heights[n]) == (0, 0) } else { (widths[n] as usize, heights[n] as usize) == sizes })),
            ("referenserna", if h.intra { p.frame_refs == [NONE; 3] } else { (0..3).all(|n| p.frame_refs[n] == map[usize::from(h.refs[n])] && p.frame_refs[n] != NONE) }),
            ("riktningen", p.ref_frame_sign_bias.map(|v| v != 0) == h.sign_bias),
            ("kanterna", (p.filter_level as u8, p.sharpness_level as u8, p.ref_deltas, p.mode_deltas) == (h.loop_filter.level, h.loop_filter.sharpness, h.loop_filter.reference, h.loop_filter.mode)),
            ("kanternas flaggor", told(p.wControlInfoFlags.into(), &[h.loop_filter.deltas, h.loop_filter.changed.is_some(), truth.use_motion])),
            ("stegen", (i32::from(base), p.y_dc_delta_q, p.uv_dc_delta_q, p.uv_ac_delta_q) == (h.base_quant.into(), h.y_dc, h.uv_dc, h.uv_ac)),
            ("delarna", told(s.wSegmentInfoFlags.into(), &[own.enabled, own.update_map, own.temporal, own.absolute]) && features == own.segments),
            ("delarnas sannolikheter", if own.enabled { (s.tree_probs, s.pred_probs) == (own.tree, own.predicted) } else { (s.tree_probs, s.pred_probs) == ([255; 7], [255; 3]) }),
            ("rutorna", (p.log2_tile_cols, p.log2_tile_rows) == h.tiles),
            ("huvudenas längd", (usize::from(first), usize::from(first) + usize::from(second)) == (h.compressed, h.payload)),
            ("strömmen", start == 0 && buffers.data.get(..size) == Some(&truth.data[..]) && buffers.data.len() % 128 == 0 && buffers.matrix.is_none()),
        ])?;
        self.place(surface, truth.id);
        let picture = self.soft.run_vp9(h, &buffers.data[..size])?;
        self.done(surface, picture);
        Ok(())
    }

    fn av1(&mut self, surface: usize, buffers: &Buffers, truth: &av1::Coded) -> Res<()> {
        let p = DXVA_PicParams_AV1::read(buffers.picture).ok_or("fel storlek på bildens tal")?;
        let (h, seq) = (&truth.header, &truth.header.seq);
        let (tools, number) = (p.CodingParamToolFlags, p.StatusReportFeedbackNumber);
        let (tiles, filter, steps, cdef, parts, refs) = (p.tiles, p.loop_filter, p.quantization, p.cdef, p.segmentation, p.frame_refs);
        let block = if seq.use_128x128_superblock { 32 } else { 16 };
        // Rutornas storlek läggs ihop till var de börjar.
        let starts = |sizes: [u16; 64], own: &[usize]| own.windows(2).enumerate().all(|(n, w)| w[0] + usize::from(sizes[n]) * block >= w[1] && w[0] + (usize::from(sizes[n]) - 1) * block < w[1]) && sizes[own.len() - 1..].iter().all(|&s| s == 0);
        let list = [
            seq.use_128x128_superblock, seq.enable_intra_edge_filter, seq.enable_interintra_compound, seq.enable_masked_compound, h.allow_warped_motion,
            seq.enable_dual_filter, seq.enable_jnt_comp, h.allow_screen_content_tools, h.force_integer_mv, seq.enable_cdef,
            seq.enable_restoration, seq.film_grain_params_present, h.allow_intrabc, h.allow_high_precision_mv, h.is_motion_mode_switchable,
            seq.enable_filter_intra, h.disable_frame_end_update_cdf, h.disable_cdf_update, h.reference_select, h.skip_mode_present,
            h.reduced_tx_set, false, h.tx_mode & 1 != 0, h.tx_mode & 2 != 0, h.use_ref_frame_mvs, seq.enable_ref_frame_mvs, true,
        ];
        let strengths = |all: [u8; 8], first: [i32; 8], second: [i32; 8]| (0..8).all(|n| i32::from(all[n] & 63) == first[n] && [0, 1, 2, 4][usize::from(all[n] >> 6)] == second[n]);
        let signed = |a: &[i8], b: &[i32]| a.iter().zip(b).all(|(&a, &b)| i32::from(a) == b);
        let level = [filter.filter_level[0], filter.filter_level[1], filter.filter_level_u, filter.filter_level_v].map(i32::from);
        let (size, maximum, context, units) = ((p.width as usize, p.height as usize), (p.max_width, p.max_height), tiles.context_update_id, filter.log2_restoration_unit_size);
        let names = self.names(p.RefFrameMapTextureIndex);
        let mut offset = 0;
        let mut found = Vec::new();
        for tile in buffers.control.chunks(16) {
            let tile = DXVA_Tile_AV1::read(tile).ok_or("en halv ruta")?;
            let (start, size, row, column) = (tile.DataOffset, tile.DataSize, tile.row, tile.column);
            let (at, count) = *truth.tiles.get(found.len()).ok_or("för många rutor")?;
            let data = buffers.data.get(start as usize..(start + size) as usize);
            found.push(start == offset && data == truth.data.get(at as usize..(at + count) as usize) && usize::from(row) * h.tile_cols + usize::from(column) == found.len() && tile.anchor_frame == NONE);
            offset += size;
        }
        judge("AV1", &[
            ("ytan", usize::from(p.CurrPicTextureIndex) == surface && number != 0),
            ("måtten", size == (h.upscaled_width, h.frame_height) && maximum == (seq.max_frame_width_minus_1 + 1, seq.max_frame_height_minus_1 + 1) && p.superres_denom == 8),
            ("färgerna", (p.bitdepth, p.seq_profile) == (seq.bit_depth, 0)),
            ("antalet rutor", (usize::from(tiles.cols), usize::from(tiles.rows), usize::from(context)) == (h.tile_cols, h.tile_rows, h.context_update_tile_id)),
            ("rutornas mått", starts(tiles.widths, &h.mi_col_starts[..=h.tile_cols]) && starts(tiles.heights, &h.mi_row_starts[..=h.tile_rows])),
            ("verktygen", told(tools, &list)),
            ("sorten", told(p.FormatAndPictureInfoFlags.into(), &[h.frame_type & 1 != 0, h.frame_type & 2 != 0, h.show_frame, h.showable_frame, true, true])),
            ("ordningen", (usize::from(p.primary_ref_frame), i32::from(p.order_hint), p.order_hint_bits) == (h.primary_ref_frame, h.order_hint, seq.order_hint_bits)),
            ("platserna", (0..8).all(|n| names[n] == truth.held[n].as_ref().map(|held| held.id).filter(|&id| self.has(id)))),
            ("referenserna", (0..7).all(|n| {
                let r = refs[n];
                let (size, warp) = ((r.width as usize, r.height as usize), r.wmmat);
                if h.frame_is_intra { return r.Index == NONE && size == (0, 0); }
                let held = truth.held[h.ref_frame_idx[n]].as_ref().unwrap();
                usize::from(r.Index) == h.ref_frame_idx[n] && names[usize::from(r.Index)] == Some(held.id) && size == (held.header.upscaled_width, held.header.frame_height)
                    && warp == h.gm_params[n + 1] && r.GlobalMotionFlags >> 1 == h.gm_type[n + 1] && (r.GlobalMotionFlags & 1 == 0) == h.warp_valid(n + 1)
            })),
            ("kanterna", level == h.loop_filter_level && i32::from(filter.sharpness_level) == h.loop_filter_sharpness && signed(&filter.ref_deltas, &h.loop_filter_ref_deltas) && signed(&filter.mode_deltas, &h.loop_filter_mode_deltas)),
            ("kanternas flaggor", told(filter.ControlFlags.into(), &[h.loop_filter_delta_enabled, h.loop_filter_delta_update, h.delta_lf_multi, h.delta_lf_present]) && filter.delta_lf_res == h.delta_lf_res),
            ("lagningen", filter.frame_restoration_type == h.frame_restoration_type && units.map(|u| 1usize << u) == h.loop_restoration_size),
            ("stegen", told(steps.ControlFlags.into(), &[h.delta_q_present, h.delta_q_res & 1 != 0, h.delta_q_res & 2 != 0]) && i32::from(steps.base_qindex) == h.base_q_idx && signed(&[steps.y_dc_delta_q, steps.u_dc_delta_q, steps.v_dc_delta_q, steps.u_ac_delta_q, steps.v_ac_delta_q], &[h.delta_q_y_dc, h.delta_q_u_dc, h.delta_q_v_dc, h.delta_q_u_ac, h.delta_q_v_ac])),
            ("stegens tabeller", (steps.qm_y, steps.qm_u, steps.qm_v) == if h.using_qmatrix { (h.qm_y, h.qm_u, h.qm_v) } else { (NONE, NONE, NONE) }),
            ("cdef", cdef.ControlFlags == h.cdef_damping_minus_3 | h.cdef_bits << 2 && strengths(cdef.y_strengths, h.cdef_y_pri_strength, h.cdef_y_sec_strength) && strengths(cdef.uv_strengths, h.cdef_uv_pri_strength, h.cdef_uv_sec_strength)),
            ("filtret", p.interp_filter == h.interpolation_filter),
            ("delarna", told(parts.ControlFlags.into(), &[h.segmentation_enabled, h.segmentation_update_map, h.segmentation_update_data, h.segmentation_temporal_update]) && (0..8).all(|n| told(parts.feature_mask[n].into(), &h.feature_enabled[n]) && { parts.feature_data }[n].map(i32::from) == h.feature_data[n])),
            ("kornet", !h.film_grain_params.apply_grain && p.film_grain.all == [0; 158]),
            ("rutorna", found.len() == truth.tiles.len() && found.iter().all(|&right| right)),
            ("strömmen", buffers.data.len() == (offset as usize).next_multiple_of(128) && buffers.matrix.is_none()),
        ])?;
        self.place(surface, truth.id);
        let picture = self.soft.run_av1(&truth.data)?;
        self.done(surface, picture);
        Ok(())
    }
}

const LONG: Duration = Duration::from_secs(600);

/// Spelar strömmen på kort som är som `setup` säger. Inget får ha gjorts fel eller vara kvar.
pub fn run(codec: Codec, private: &[u8], packets: &[Packet], retry: Duration, what: &str, setup: impl Fn(usize) -> Setup + Send + Sync + 'static) -> (Vec<Seen>, Vec<Route>, Vec<Arc<World>>) {
    let worlds = Arc::new(Mutex::new(Vec::new()));
    let made = worlds.clone();
    let make = move |_| -> Result<Box<dyn Engine>, Fault> {
        let mut made = made.lock().unwrap();
        let world = Arc::new(World { setup: setup(made.len()), ..World::default() });
        made.push(world.clone());
        Ok(Box::new(Watch(Card::new(Fake(world.clone())), world)))
    };
    let (pictures, routes) = play(codec, private, packets, &Choice::Engine(Arc::new(make), retry), Duration::ZERO);
    let worlds = std::mem::take(&mut *worlds.lock().unwrap());
    for world in &worlds {
        assert_eq!(*world.wrong.lock().unwrap(), Vec::<String>::new(), "{what}: {:?}", world.setup);
        assert_eq!(world.alive.load(Ordering::Relaxed), 0, "{what}: kortet är inte rivet, {:?}", world.setup);
    }
    (pictures, routes, worlds)
}

/// Som `either` för Vulkan: strömmen får ta slut på kortet när som helst.
pub fn either(codec: Codec, packets: &[Packet], setup: Setup, what: &str, compare: impl FnOnce(&[Seen], &str)) -> usize {
    let (pictures, _, worlds) = run(codec, &[], packets, LONG, what, move |_| setup);
    compare(&pictures, what);
    worlds.iter().map(|w| w.copies.load(Ordering::Relaxed)).sum()
}

/// Hela strömmen avkodas på kortet, med samma bilder som i programvaran.
pub fn whole(codec: Codec, packets: &[Packet], what: &str) -> usize {
    let software = crate::common::alone(codec, &[], packets);
    let mut count = 0;
    for setup in setups() {
        let (pictures, routes, worlds) = run(codec, &[], packets, LONG, what, move |_| setup);
        same(&pictures, &software, &format!("{what}: {setup:?}"));
        assert!(routes.len() == 1 && routes[0].card.is_some(), "{what}: {routes:?}");
        count = worlds[0].copies.load(Ordering::Relaxed);
    }
    assert!(count > 5, "{what}: bara {count} bilder på kortet");
    count
}

/// Hela strömmen, och kort som går sönder på alla sätt och ställen.
pub fn all(codec: Codec, packets: &[Packet], what: &str) {
    let software = crate::common::alone(codec, &[], packets);
    let count = whole(codec, packets, what);
    for how in [Fail::Open, Fail::Decode, Fail::Copy, Fail::Read, Fail::Hang] {
        let places = match how {
            Fail::Open => vec![0],
            // Att vänta på ett kort som hänger tar två sekunder.
            Fail::Hang => vec![count / 2],
            _ => vec![0, 1, 2, count / 3, count / 2, count - 1],
        };
        for at in places {
            let (pictures, routes, _) = run(codec, &[], packets, LONG, what, move |_| Setup { fail: Some((how, at)), ..Setup::default() });
            same(&pictures, &software, &format!("{what}: {how:?} {at}"));
            assert!(routes.last().is_some_and(|r| r.card.is_none() && !r.why.is_empty()), "{what}: {routes:?} vid {how:?} {at}");
        }
    }
    println!("{what}: {} bilder, {count} på kortet", software.len());
}

/// Kortet försvinner en gång, och tas i bruk igen vid nästa startpunkt.
pub fn back(codec: Codec, packets: &[Packet], what: &str) {
    let (pictures, routes, _) = run(codec, &[], packets, Duration::ZERO, what, move |n| Setup { fail: (n == 0).then_some((Fail::Decode, 3)), ..Setup::default() });
    same(&pictures, &crate::common::alone(codec, &[], packets), &format!("{what}: tillbaka"));
    assert_eq!(routes.iter().map(|r| r.card.is_some()).collect::<Vec<_>>(), [true, false, true], "{what}: {routes:?}");
}

/// Trasiga strömmar ger samma bilder som genom Vulkan, på ett kort som inte
/// heller säger hur det gick. Byts kortet ut mitt i beror det på tiden hur
/// många bilder det hann med, så då jämförs de inte. Ger antalet jämförda
/// strömmar och bilder på kortet.
pub fn as_vulkan(codec: Codec, packets: &[Packet], what: &str) -> (usize, usize) {
    let mut vulkan = Vec::new();
    super::either(codec, packets, super::Setup { status: false, ..Default::default() }, what, |card, _| vulkan = card.to_vec());
    let (pictures, routes, worlds) = run(codec, &[], packets, LONG, what, |_| Setup::default());
    let whole = routes.len() == 1;
    if whole {
        same(&pictures, &vulkan, what);
    }
    (whole.into(), worlds.iter().map(|w| w.copies.load(Ordering::Relaxed)).sum())
}
