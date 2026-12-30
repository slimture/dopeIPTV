//! Invented streams. The headers are random here, the macroblocks are made up by
//! the decoder while it rewrites the slices (`Decoder::rewriting`)
//! with CAVLC or CABAC, and FFmpeg gets to say what the pictures should be. This
//! tests what libx264 does not write: field pictures, I_PCM, all modes
//! and partitions mixed, motion far outside the picture and levels as
//! large as they may be.
//!
//! Our own stream parsing is asked about the picture buffer before each picture, so
//! that lists, modifications and markings point to pictures that exist.
//!
//! Where FFmpeg does something other than the standard nothing like that is written, since then
//! there is no reference to compare with. What is avoided, and where to read more:
//! - a field pair that becomes a long-term reference with operation 6 (`frame`;
//!   hand.rs computes what should apply),
//! - a P slice after a B slice in the same picture, where FFmpeg's deblocking filter
//!   only sees list 0 (`picture`),
//! - temporal direct prediction from a picture whose slices have different
//!   lists, since FFmpeg remembers only one slice's (`col_safe`),
//! - two long-term references that FFmpeg's deblocking filter does not tell apart
//!   (`picture`),
//! - a field next to a pair of frame macroblocks where only one is intra, with
//!   constrained_intra_pred: vertical chroma, all chroma in 4:2:2 and
//!   Intra_8x8 (scribe.rs; intra.rs has tests for the first two),
//! - I_PCM at more than 8 bits in a picture that is filtered (scribe.rs;
//!   pixels.rs has a test computed by hand),
//! - weights so large that FFmpeg's machine code saturates: there its
//!   C code has to be the reference (`round`).
//!
//! With H264_JM=<path to ldecod> the standard's own decoder, JM,
//! is the reference instead. Then none of this is avoided, and it is counted how
//! often FFmpeg gives other pictures:
//!
//!     H264_JM=/var/tmp/jm/bin/ldecod_static H264_ROUNDS=30000 cargo test --test h264 pahittade -- --nocapture
//!
//! JM is at https://vcgit.hhi.fraunhofer.de/jvet/JM and is not
//! in the repo. Without H264_JM 120 rounds are run against FFmpeg; H264_ROUNDS=<n>
//! gives more, H264_ROUND=<n> a single one and H264_DUMP=<folder> saves it.
use crate::pixels;
use crate::probe;
use crate::tools::Random;
use crate::writer::{self, List, Writer};
use dopeplayer::video::h264::slice::{Marking, Mmco, Modification, SliceHeader, SliceType, Weight, WeightTable};
use dopeplayer::video::h264::{Coverage, Decoder, Mark, Picture, Planes, Pps, RefFrame, RefPic, Sps, Stats, Structure};
use std::collections::HashMap;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};

const SEED: u64 = 0x5eed_0264;
/// The rounds from here on are in 4:4:4.
const WHOLE: u64 = 1_000_000;

/// Scaling lists: mostly moderate values, sometimes anything.
fn lists(r: &mut Random, count: usize) -> Vec<List> {
    let list = |i: usize, r: &mut Random| match r.below(4) {
        0 => List::Absent,
        1 => List::Default,
        _ => {
            let (low, high) = if r.below(4) == 0 { (1, 255) } else { (8, 40) };
            List::Values((0..1 + r.below(if i < 6 { 16 } else { 64 })).map(|_| r.range(low, high) as u8).collect())
        }
    };
    (0..count).map(|i| list(i, r)).collect()
}

/// A sequence: size, format and whether fields may occur.
fn sequence(r: &mut Random, whole: bool) -> (Sps, Vec<List>) {
    let fields = r.below(3) > 0;
    let (profile_idc, chroma, depth) = match r.below(12) {
        0 => (100, 0, 8),
        1 => (122, 2, 8),
        2 => (110, 1, 10),
        3 => (122, 2, 10),
        4 => (110, 1, 9),
        5 => (77, 1, 8),
        _ => (100, 1, 8),
    };
    let (profile_idc, chroma, depth) = if whole { (244, 3, [8, 8, 9, 10][r.below(4) as usize]) } else { (profile_idc, chroma, depth) };
    let mut sps = probe::sps(fields, 1 + r.below(4) as u8, 2);
    sps.profile_idc = profile_idc;
    sps.constraint_flags = 0;
    // Level 2.2 has fields, and neither a limit on the number of vectors nor a requirement
    // for direct_8x8_inference (tables A-1 and A-4).
    sps.level_idc = 22;
    sps.chroma_format_idc = chroma;
    (sps.bit_depth_luma, sps.bit_depth_chroma) = (depth, depth);
    sps.log2_max_frame_num = 4 + r.below(5) as u8;
    sps.log2_max_pic_order_cnt_lsb = 6 + r.below(4) as u8;
    sps.pic_width_in_mbs = 2 + r.below(5) as u32;
    sps.pic_height_in_map_units = 1 + r.below(if fields { 3 } else { 5 }) as u32;
    sps.mb_adaptive_frame_field = fields && r.flag();
    sps.direct_8x8_inference = fields || r.flag();
    sps.scaling_matrix_present = profile_idc >= 100 && r.below(3) == 0;
    let lists = if sps.scaling_matrix_present { lists(r, if whole { 12 } else { 8 }) } else { Vec::new() };
    (sps, lists)
}

/// Picture parameters, and whether the part that came with High is to be written. The choices that
/// belong to CABAC come from a random flow of their own, `side`, so that
/// the streams with CAVLC are the same as before CABAC existed here.
fn parameters(r: &mut Random, side: &mut Random, sps: &Sps, id: u8) -> (Pps, Vec<List>, bool) {
    let extension = sps.profile_idc >= 100;
    let mut pps = probe::pps();
    pps.id = id;
    pps.entropy_coding_mode = side.below(3) > 0;
    pps.bottom_field_pic_order_in_frame_present = r.flag();
    pps.num_ref_idx_default_active = [1 + r.below(3) as u8, 1 + r.below(3) as u8];
    pps.weighted_pred = r.below(3) == 0;
    pps.weighted_bipred_idc = r.below(3) as u8;
    pps.pic_init_qp_minus26 = r.range(-8, 8) as i8;
    pps.chroma_qp_index_offset = r.range(-12, 12) as i8;
    pps.constrained_intra_pred = r.below(4) == 0;
    pps.transform_8x8_mode = extension && r.flag();
    pps.second_chroma_qp_index_offset = if extension { r.range(-12, 12) as i8 } else { pps.chroma_qp_index_offset };
    pps.scaling_matrix_present = extension && r.below(3) == 0;
    let lists = if pps.scaling_matrix_present { lists(r, if !pps.transform_8x8_mode { 6 } else if sps.chroma_format_idc == 3 { 12 } else { 8 }) } else { Vec::new() };
    (pps, lists, extension)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Kind {
    I,
    P,
    B,
}

/// A frame in the stream, in decoding order.
#[derive(Debug, Clone, Copy)]
struct Plan {
    /// Place in display order, counted from the latest IDR picture.
    display: i32,
    kind: Kind,
    idr: bool,
    reference: bool,
    /// Two fields, and if so whether the bottom one comes first.
    pair: Option<bool>,
    frame_num: u32,
}

/// The frames of the stream: an IDR picture first, then P or I pictures with
/// B pictures before them in display order.
fn plans(r: &mut Random, sps: &Sps, frames: usize) -> Vec<Plan> {
    let with_b = r.below(3) > 0;
    let mut out: Vec<Plan> = Vec::new();
    let (mut display, mut frame_num) = (0, 0);
    let mut add = |r: &mut Random, display: i32, kind: Kind, idr: bool, reference: bool, frame_num: &mut u32| {
        let pair = if sps.frame_mbs_only { None } else { [None, None, Some(false), Some(false), Some(true)][r.below(5)] };
        out.push(Plan { display, kind, idr, reference, pair, frame_num: *frame_num });
        if reference {
            *frame_num = (*frame_num + 1) % sps.max_frame_num();
        }
        out.len()
    };
    add(r, 0, Kind::I, true, true, &mut frame_num);
    loop {
        if r.below(14) == 0 {
            // A new IDR picture: everything starts over.
            (display, frame_num) = (0, 0);
            if add(r, 0, Kind::I, true, true, &mut frame_num) >= frames {
                break;
            }
            continue;
        }
        let between = if with_b { [0, 1, 1, 2, 3][r.below(5)] } else { 0 };
        let kind = if r.below(8) == 0 { Kind::I } else { Kind::P };
        let reference = between > 0 || r.below(10) > 0;
        let mut count = add(r, display + between + 1, kind, false, reference, &mut frame_num);
        for step in 1..=between {
            let reference = r.below(4) == 0;
            count = add(r, display + step, Kind::B, false, reference, &mut frame_num);
        }
        display += between + 1;
        if count >= frames {
            break;
        }
    }
    out
}

/// A picture: a frame or a field.
#[derive(Debug, Clone)]
struct Shot {
    structure: Structure,
    kind: Kind,
    idr: bool,
    reference: bool,
    frame_num: u32,
    /// Picture order for the top and bottom field.
    poc: [i32; 2],
    /// The picture is to become a long-term reference with this index.
    long: Option<u32>,
    /// The second field in its frame.
    second: bool,
}

/// A picture that can be pointed to: PicNum or LongTermPicNum as this
/// picture counts them (8.2.4.1), and which surface and part it is.
#[derive(Debug, Clone, Copy, PartialEq)]
struct Target {
    long: bool,
    number: i32,
    id: u32,
    part: Structure,
}

struct Maker<'a> {
    r: &'a mut Random,
    side: &'a mut Random,
    sps: Sps,
    pps: Vec<Pps>,
    nals: Vec<Vec<u8>>,
    /// max_long_term_frame_idx_plus1 as it stands right now.
    long_indexes: u32,
    idr_pic_id: u32,
    delimiters: bool,
    /// FFmpeg is the reference: what it decodes differently from the standard
    /// is not written.
    wary: bool,
    /// Pictures where all slices have the same lists, by the picture's id. Only
    /// such pictures may be first in list 1 when direct prediction is temporal:
    /// FFmpeg remembers a single slice's lists for the whole picture, so with different
    /// lists in the co-located picture it looks up the wrong picture (8.4.1.2.3).
    col_safe: HashMap<u32, bool>,
}

impl Maker<'_> {
    fn slice(&self, h: &SliceHeader, pps: &Pps) -> Vec<u8> {
        let mut w = Writer::default();
        writer::slice_header(&mut w, h, &self.sps, pps);
        w.nal(h.nal_ref_idc, if h.idr { 5 } else { 1 })
    }

    /// The picture as the stream parsing sees it, with these slices last.
    fn ask(&self, slices: &[Vec<u8>]) -> Picture {
        let output = probe::decode(&writer::stream(self.nals.iter().chain(slices)));
        (*output.pictures().last().expect("ingen bild kom ut ur strömtolkningen")).clone()
    }

    /// FrameNumWrap (8-27).
    fn wrap(&self, shot: &Shot, frame_num: u32) -> i32 {
        frame_num as i32 - if frame_num > shot.frame_num { self.sps.max_frame_num() as i32 } else { 0 }
    }

    /// What the picture can point to in its lists.
    fn targets(&self, shot: &Shot, seen: &Picture) -> Vec<Target> {
        let mut out = Vec::new();
        for frame in seen.refs.iter().filter(|frame| !frame.non_existing) {
            let marks = [frame.fields[0].mark, frame.fields[1].mark];
            let (short, long) = (self.wrap(shot, frame.frame_num), frame.long_term_frame_idx as i32);
            if shot.structure == Structure::Frame {
                if marks == [Mark::Short; 2] {
                    out.push(Target { long: false, number: short, id: frame.id, part: Structure::Frame });
                } else if marks == [Mark::Long; 2] {
                    out.push(Target { long: true, number: long, id: frame.id, part: Structure::Frame });
                }
                continue;
            }
            for (parity, part) in [Structure::Top, Structure::Bottom].into_iter().enumerate() {
                // Fields of the same parity as this one have odd numbers (8-30 to 8-33).
                let same = i32::from(part == shot.structure);
                match marks[parity] {
                    Mark::Short => out.push(Target { long: false, number: 2 * short + same, id: frame.id, part }),
                    Mark::Long => out.push(Target { long: true, number: 2 * long + same, id: frame.id, part }),
                    Mark::Unused => {}
                }
            }
        }
        out
    }

    /// CurrPicNum and MaxPicNum (7.4.3).
    fn numbers(&self, shot: &Shot) -> (i32, i32) {
        let max = self.sps.max_frame_num() as i32;
        if shot.structure == Structure::Frame { (shot.frame_num as i32, max) } else { (2 * shot.frame_num as i32 + 1, 2 * max) }
    }

    /// Operations that release a whole picture from the buffer.
    fn forget(&self, shot: &Shot, frame: &RefFrame, ops: &mut Vec<Mmco>) {
        let (current, _) = self.numbers(shot);
        let marks = [frame.fields[0].mark, frame.fields[1].mark];
        let (short, long) = (self.wrap(shot, frame.frame_num), frame.long_term_frame_idx);
        if shot.structure == Structure::Frame {
            match marks {
                [Mark::Short, Mark::Short] => ops.push(Mmco::ForgetShort((current - short - 1) as u32)),
                [Mark::Long, Mark::Long] => ops.push(Mmco::ForgetLong(long)),
                other => panic!("en bild med fälten märkta {other:?} går inte att släppa från en helbild"),
            }
            return;
        }
        for (parity, part) in [Structure::Top, Structure::Bottom].into_iter().enumerate() {
            let same = u32::from(part == shot.structure);
            match marks[parity] {
                Mark::Short => ops.push(Mmco::ForgetShort((current - (2 * short + same as i32) - 1) as u32)),
                Mark::Long => ops.push(Mmco::ForgetLong(2 * long + same)),
                Mark::Unused => {}
            }
        }
    }

    /// Operations that make a short-term picture long-term (operation 3). From a field
    /// both fields of the picture must be included, with the same index (7.4.3.3).
    fn keep(&self, shot: &Shot, frame: &RefFrame, index: u32, ops: &mut Vec<Mmco>) {
        let (current, _) = self.numbers(shot);
        let short = self.wrap(shot, frame.frame_num);
        if shot.structure == Structure::Frame {
            ops.push(Mmco::ShortToLong((current - short - 1) as u32, index));
            return;
        }
        for part in [Structure::Top, Structure::Bottom] {
            let same = i32::from(part == shot.structure);
            ops.push(Mmco::ShortToLong((current - (2 * short + same) - 1) as u32, index));
        }
    }

    /// Makes sure that long-term indices up to this one may exist (operation 4).
    fn raise(&mut self, index: u32, ops: &mut Vec<Mmco>) {
        if self.long_indexes <= index {
            let most = u32::from(self.sps.max_num_ref_frames);
            self.long_indexes = (index + 1 + self.r.below(2) as u32).min(most);
            ops.push(Mmco::MaxLongIndex(self.long_indexes));
        }
    }

    /// What happens to the references after the picture (7.3.3.3). The
    /// sliding window is mostly enough; sometimes the picture or an older
    /// picture becomes a long-term reference, or another one is released early.
    fn marking(&mut self, shot: &Shot, seen: &Picture) -> Marking {
        if !shot.reference {
            return Marking::None;
        }
        let marked = |frame: &&RefFrame| frame.id != seen.id && !frame.non_existing && frame.fields.iter().any(|f| f.mark != Mark::Unused);
        let others: Vec<&RefFrame> = seen.refs.iter().filter(marked).collect();
        let short = |frame: &RefFrame| frame.fields.iter().all(|f| f.mark == Mark::Short);
        let most = usize::from(self.sps.max_num_ref_frames);
        let mut gone = (!shot.second && !others.is_empty() && self.r.below(8) == 0).then(|| self.r.below(others.len()));
        let kept = (self.r.below(10) == 0).then(|| self.r.below(most) as u32);
        // The second field may not give away the index that the first one has:
        // then only one field remains as a long-term reference, and no frame can
        // point out such a picture afterwards.
        let kept = kept.filter(|&index| !(shot.second && shot.long == Some(index)));
        // Full buffer: something must go before this picture fits.
        if !shot.second && others.len() >= most && gone.is_none() {
            // The sliding window releases only short-term references (8.2.5.3).
            if shot.long.is_none() && kept.is_none() && others.iter().any(|frame| short(frame)) {
                return Marking::SlidingWindow;
            }
            gone = Some(self.r.below(others.len()));
        }
        let mut ops = Vec::new();
        if let Some(at) = gone {
            self.forget(shot, others[at], &mut ops);
        }
        if let Some(index) = kept {
            let able: Vec<&RefFrame> = others.iter().enumerate().filter(|(at, frame)| Some(*at) != gone && short(frame)).map(|(_, frame)| *frame).collect();
            if !able.is_empty() {
                self.raise(index, &mut ops);
                let at = self.r.below(able.len());
                self.keep(shot, able[at], index, &mut ops);
            }
        }
        if let Some(index) = shot.long {
            self.raise(index, &mut ops);
            ops.push(Mmco::CurrentToLong(index));
        }
        if ops.is_empty() { Marking::SlidingWindow } else { Marking::Adaptive(ops) }
    }

    /// Modifications that put some of the pictures first in a list
    /// (7.3.3.1 and 8.2.4.3).
    fn modifications(&mut self, shot: &Shot, targets: &[Target], count: usize) -> (Vec<Modification>, Vec<Target>) {
        let (current, max) = self.numbers(shot);
        let mut predicted = current;
        let mut chosen = Vec::new();
        let ops = (0..count)
            .map(|_| {
                let target = targets[self.r.below(targets.len())];
                chosen.push(target);
                if target.long {
                    return Modification::LongTerm(target.number as u32);
                }
                let wanted = target.number.rem_euclid(max);
                let step = wanted - predicted;
                predicted = wanted;
                match step {
                    0 => Modification::Subtract(max as u32 - 1),
                    step if step < 0 => Modification::Subtract((-step - 1) as u32),
                    step => Modification::Add((step - 1) as u32),
                }
            })
            .collect();
        (ops, chosen)
    }

    /// A weight close to the one that changes nothing, or any at all.
    fn weight(&mut self, denom: u8, both: bool) -> (i8, i8) {
        // Two weights that are used together may not get too large (8-298).
        let (low, high) = if both { (-64, if denom == 7 { 63 } else { 64 }) } else { (-128, 127) };
        let weight = if self.r.below(4) == 0 { self.r.range(low, high) } else { ((1 << denom) + self.r.range(-6, 6)).clamp(low, high) };
        let offset = if self.r.below(4) == 0 { self.r.range(-128, 127) } else { self.r.range(-12, 12) };
        (weight as i8, offset as i8)
    }

    fn weights(&mut self, counts: [u8; 2], both: bool) -> WeightTable {
        let chroma = self.sps.chroma_format_idc != 0;
        let (luma_denom, chroma_denom) = (self.r.below(8) as u8, self.r.below(8) as u8);
        let list = |maker: &mut Self, count: u8| -> Vec<Weight> {
            (0..count)
                .map(|_| {
                    // Without a weight of its own 1 << denom applies, which is too large
                    // for two together when denom is 7.
                    let luma = (maker.r.flag() || (both && luma_denom == 7)).then(|| maker.weight(luma_denom, both));
                    let colour = chroma && (maker.r.flag() || (both && chroma_denom == 7));
                    Weight { luma, chroma: colour.then(|| [maker.weight(chroma_denom, both), maker.weight(chroma_denom, both)]) }
                })
                .collect()
        };
        let (l0, l1) = (list(self, counts[0]), list(self, counts[1]));
        WeightTable { luma_log2_weight_denom: luma_denom, chroma_log2_weight_denom: chroma_denom, l0, l1 }
    }

    /// Writes a picture: asks what there is to point to, and then
    /// randomizes the slices and their headers.
    fn picture(&mut self, shot: &Shot) {
        let pps = self.pps[self.r.below(self.pps.len())].clone();
        let sps = self.sps.clone();
        let field = shot.structure != Structure::Frame;
        let own = usize::from(shot.structure == Structure::Bottom);
        let depth_offset = 6 * (i64::from(sps.bit_depth_luma) - 8);
        let whole_delta = pps.bottom_field_pic_order_in_frame_present && !field;
        let base = SliceHeader {
            nal_ref_idc: if !shot.reference { 0 } else if shot.idr { 3 } else { 1 + self.r.below(3) as u8 },
            idr: shot.idr,
            first_mb_in_slice: 0,
            slice_type: SliceType::I,
            slice_type_raw: 2,
            pps_id: pps.id,
            colour_plane_id: 0,
            frame_num: shot.frame_num,
            field_pic: field,
            bottom_field: shot.structure == Structure::Bottom,
            idr_pic_id: self.idr_pic_id,
            pic_order_cnt_lsb: (shot.poc[if field { own } else { 0 }] as u32) & ((1 << sps.log2_max_pic_order_cnt_lsb) - 1),
            delta_pic_order_cnt_bottom: if whole_delta { shot.poc[1] - shot.poc[0] } else { 0 },
            delta_pic_order_cnt: [0; 2],
            redundant_pic_cnt: 0,
            direct_spatial_mv_pred: false,
            num_ref_idx_active_override: false,
            num_ref_idx_active: [0; 2],
            modifications: [Vec::new(), Vec::new()],
            weights: None,
            marking: if !shot.reference {
                Marking::None
            } else if shot.idr {
                Marking::Idr { no_output_of_prior_pics: false, long_term_reference: false }
            } else {
                Marking::SlidingWindow
            },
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
        let plain = |count: u8| WeightTable {
            luma_log2_weight_denom: 0,
            chroma_log2_weight_denom: 0,
            l0: vec![Weight::default(); usize::from(count)],
            l1: vec![Weight::default(); usize::from(count)],
        };
        let inter = |kind: SliceType, counts: [u8; 2], base: &SliceHeader| SliceHeader {
            slice_type: kind,
            slice_type_raw: if kind == SliceType::B { 1 } else { 0 },
            num_ref_idx_active_override: true,
            num_ref_idx_active: counts,
            weights: match kind {
                SliceType::P if pps.weighted_pred => Some(plain(counts[0])),
                SliceType::B if pps.weighted_bipred_idc == 1 => Some(plain(counts[0].max(counts[1]))),
                _ => None,
            },
            ..base.clone()
        };
        // The picture buffer before the picture: a P slice and a B slice with lists as
        // long as possible show everything there is.
        let mut targets = Vec::new();
        let marking;
        if shot.idr {
            self.long_indexes = u32::from(shot.long.is_some());
            marking = Marking::Idr { no_output_of_prior_pics: false, long_term_reference: shot.long.is_some() };
        } else {
            let all = if field { 32 } else { 16 };
            let p = inter(SliceType::P, [all, 0], &base);
            let b = SliceHeader { first_mb_in_slice: 1, direct_spatial_mv_pred: true, ..inter(SliceType::B, [all, all], &base) };
            let seen = self.ask(&[self.slice(&p, &pps), self.slice(&b, &pps)]);
            assert_eq!(seen.frame_num, shot.frame_num, "strömtolkningen ser en annan bild än den vi skriver");
            targets = self.targets(shot, &seen);
            for (slice, list) in [(0, 0), (1, 0), (1, 1)] {
                let real = seen.slices[slice].ref_lists[list].iter().flatten().count();
                assert_eq!(real, targets.len(), "lista {list} i skiva {slice} har inte det vi räknade med: {:?}", seen.refs);
            }
            marking = self.marking(shot, &seen);
        }
        let base = SliceHeader { marking, ..base };
        // The slices: where they start and of which type they are.
        let rows = if field || sps.mb_adaptive_frame_field { sps.pic_height_in_map_units } else { sps.mb_height() };
        let units = (sps.mb_width() * rows) as usize;
        let mut starts = vec![0];
        for _ in 0..[0, 0, 0, 1, 1, 2, 3][self.r.below(7)] {
            let at = 1 + self.r.below(units - 1);
            if !starts.contains(&at) {
                starts.push(at);
            }
        }
        starts.sort_unstable();
        let mut slices = Vec::new();
        let mut expected = Vec::new();
        let mut after_b = false;
        for &first in &starts {
            let mut kind = match shot.kind {
                _ if targets.is_empty() => SliceType::I,
                Kind::I => SliceType::I,
                Kind::P => [SliceType::P, SliceType::P, SliceType::P, SliceType::P, SliceType::P, SliceType::P, SliceType::I][self.r.below(7)],
                Kind::B => [SliceType::B, SliceType::B, SliceType::B, SliceType::B, SliceType::B, SliceType::B, SliceType::P, SliceType::I][self.r.below(8)],
            };
            // A P slice after a B slice in the same picture is not written: there
            // FFmpeg compares only list 0 when the deblocking filter chooses strength,
            // although the neighbor may have the same picture in list 1 (8.7.2.1).
            if kind == SliceType::P && after_b && self.wary {
                kind = SliceType::B;
            }
            after_b |= kind == SliceType::B;
            let lowest = -depth_offset;
            let qp = match self.r.below(6) {
                0 => self.r.range(lowest, 51),
                1 => self.r.range(lowest, lowest + 10),
                _ => self.r.range(14, 40),
            };
            let mut header = SliceHeader {
                first_mb_in_slice: first as u32,
                slice_qp_delta: (qp - 26 - i64::from(pps.pic_init_qp_minus26)) as i8,
                disable_deblocking_filter_idc: [0, 0, 0, 1, 2][self.r.below(5)],
                slice_alpha_c0_offset_div2: self.r.range(-6, 6) as i8,
                slice_beta_offset_div2: self.r.range(-6, 6) as i8,
                ..base.clone()
            };
            if header.disable_deblocking_filter_idc == 1 {
                (header.slice_alpha_c0_offset_div2, header.slice_beta_offset_div2) = (0, 0);
            }
            let mut moved: [Vec<Target>; 2] = [Vec::new(), Vec::new()];
            if kind != SliceType::I {
                let most = targets.len().min(if field { 32 } else { 16 });
                let count = |r: &mut Random| (1 + if r.below(4) == 0 { r.below(most) } else { r.below(most.min(4)) }) as u8;
                let counts = [count(self.r), if kind == SliceType::B { count(self.r) } else { 0 }];
                header = inter(kind, counts, &header);
                if pps.entropy_coding_mode {
                    header.cabac_init_idc = self.side.below(3) as u8;
                }
                header.direct_spatial_mv_pred = kind == SliceType::B && self.r.flag();
                for list in 0..if kind == SliceType::B { 2 } else { 1 } {
                    if self.r.below(3) == 0 {
                        let ops = 1 + self.r.below(usize::from(counts[list]).min(3));
                        (header.modifications[list], moved[list]) = self.modifications(shot, &targets, ops);
                    }
                }
                if header.weights.is_some() {
                    header.weights = Some(self.weights(counts, kind == SliceType::B));
                }
            }
            slices.push(header);
            expected.push(moved);
        }
        // slice_type above 4 promises that all slices in the picture are of the same type.
        if slices.iter().all(|h| h.slice_type == slices[0].slice_type) && self.r.flag() {
            slices.iter_mut().for_each(|h| h.slice_type_raw += 5);
        }
        let mut written: Vec<Vec<u8>> = slices.iter().map(|h| self.slice(h, &pps)).collect();
        let seen = self.ask(&written);
        let entries = |slice: usize, list: usize| -> Vec<Option<(u32, Structure, bool)>> {
            let entry = |entry: &Option<RefPic>| entry.map(|entry| (seen.refs[usize::from(entry.index)].id, entry.part, entry.long_term));
            seen.slices[slice].ref_lists[list].iter().map(entry).collect()
        };
        // The modifications must have put the pictures we chose first in the lists.
        for (slice, moved) in expected.iter().enumerate() {
            for (list, moved) in moved.iter().enumerate() {
                let real = entries(slice, list);
                for (at, target) in moved.iter().enumerate().take(real.len()) {
                    assert_eq!(real[at], Some((target.id, target.part, target.long)), "plats {at} i lista {list} efter ändringarna");
                }
            }
        }
        // Do all slices have the same lists? And if a picture that does not is
        // first in list 1, direct prediction has to be spatial instead.
        let mut first: [Option<Vec<Option<(u32, Structure, bool)>>>; 2] = [None, None];
        let mut uniform = true;
        for (slice, h) in slices.iter_mut().enumerate() {
            for list in 0..usize::from(h.slice_type != SliceType::I) + usize::from(h.slice_type == SliceType::B) {
                let own = entries(slice, list);
                match &first[list] {
                    Some(first) => uniform &= *first == own,
                    None => first[list] = Some(own),
                }
            }
            if h.slice_type == SliceType::B && !h.direct_spatial_mv_pred && self.wary {
                let col = entries(slice, 1)[0].map(|(id, ..)| id);
                if col.is_none_or(|id| !self.col_safe.get(&id).copied().unwrap_or(true)) {
                    h.direct_spatial_mv_pred = true;
                    written[slice] = self.slice(h, &pps);
                }
            }
        }
        if shot.idr {
            self.col_safe.clear();
        }
        let safe = uniform && (!shot.second || self.col_safe.get(&seen.id).copied().unwrap_or(true));
        self.col_safe.insert(seen.id, safe);
        // FFmpeg's deblocking filter only recognizes a long-term reference whose
        // LongTermFrameIdx is less than the number of long-term references. It counts all
        // others as one and the same picture, and two blocks that
        // fetch from different ones then get no edge between them (8.7.2.1).
        // If the picture points to two such references it is not filtered at all.
        let longs = seen.refs.iter().filter(|frame| frame.fields.iter().any(|field| field.mark == Mark::Long)).count() as u32;
        let mut hidden: Vec<u32> = Vec::new();
        for entry in seen.slices.iter().flat_map(|slice| slice.ref_lists.iter().flatten().flatten()) {
            let frame = &seen.refs[usize::from(entry.index)];
            if entry.long_term && frame.long_term_frame_idx >= longs && !hidden.contains(&frame.id) {
                hidden.push(frame.id);
            }
        }
        if hidden.len() > 1 && self.wary {
            for (h, written) in slices.iter_mut().zip(&mut written) {
                (h.disable_deblocking_filter_idc, h.slice_alpha_c0_offset_div2, h.slice_beta_offset_div2) = (1, 0, 0);
                *written = self.slice(h, &pps);
            }
        }
        // With H264_VERBOSE the script is printed, for debugging.
        if std::env::var("H264_VERBOSE").is_ok() {
            println!("{shot:?}\n  kan peka på {targets:?}\n  {:?}", slices[0].marking);
            for h in &slices {
                println!(
                    "  skiva vid {}: {:?} pps {} listor {:?} ändringar {:?} qp {} filter {} rumsdirekt {} vikter {}",
                    h.first_mb_in_slice,
                    h.slice_type,
                    h.pps_id,
                    h.num_ref_idx_active,
                    h.modifications,
                    26 + i32::from(pps.pic_init_qp_minus26) + i32::from(h.slice_qp_delta),
                    h.disable_deblocking_filter_idc,
                    h.direct_spatial_mv_pred,
                    h.weights.is_some(),
                );
            }
        }
        if self.delimiters {
            self.nals.push(writer::delimiter());
        }
        self.nals.extend(written);
        if shot.idr {
            self.idr_pic_id += 1;
        }
    }

    /// A frame in the stream: one picture, or two fields.
    fn frame(&mut self, plan: &Plan) {
        let most = u32::from(self.sps.max_num_ref_frames);
        // Only frames become long-term at once. When both fields in a pair
        // say so with operation 6 FFmpeg goes wrong (see hand.rs), and then
        // there is no reference.
        let long = match (plan.reference && (plan.pair.is_none() || !self.wary), plan.idr) {
            (false, _) => None,
            (true, true) => (self.r.below(5) == 0).then_some(0),
            (true, false) => (self.r.below(6) == 0).then(|| self.r.below(most as usize) as u32),
        };
        let shot = Shot {
            structure: Structure::Frame,
            kind: plan.kind,
            idr: plan.idr,
            reference: plan.reference,
            frame_num: plan.frame_num,
            poc: [2 * plan.display, 2 * plan.display + self.r.below(2) as i32],
            long,
            second: false,
        };
        let Some(bottom_first) = plan.pair else {
            self.picture(&shot);
            return;
        };
        let order = if bottom_first { [Structure::Bottom, Structure::Top] } else { [Structure::Top, Structure::Bottom] };
        let poc = [2 * plan.display + i32::from(bottom_first), 2 * plan.display + i32::from(!bottom_first)];
        self.picture(&Shot { structure: order[0], poc, ..shot.clone() });
        // The second field in an IDR picture is not an IDR picture, and after an
        // I field there is mostly a P field.
        let kind = if plan.kind == Kind::I && self.r.below(3) > 0 { Kind::P } else { plan.kind };
        self.picture(&Shot { structure: order[1], kind, idr: false, poc, second: true, ..shot });
    }
}

/// A whole stream with real headers and empty slices.
fn script(r: &mut Random, side: &mut Random, wary: bool, whole: bool) -> Vec<Vec<u8>> {
    let (sps, sps_lists) = sequence(r, whole);
    let mut nals = vec![writer::sps(&sps, &sps_lists)];
    let mut pps = Vec::new();
    for id in 0..1 + r.below(2) as u8 {
        let (one, lists, extension) = parameters(r, side, &sps, id);
        nals.push(writer::pps(&one, &sps, &lists, extension));
        pps.push(one);
    }
    let frames = 3 + r.below(8);
    let plans = plans(r, &sps, frames);
    let delimiters = r.flag();
    if std::env::var("H264_VERBOSE").is_ok() {
        println!(
            "{}x{} makroblock, profil {}, färg {}, {} bitar, fält {}, par {}, direkt 8x8 {}, {} referenser, listor {}",
            sps.mb_width(),
            sps.mb_height(),
            sps.profile_idc,
            sps.chroma_format_idc,
            sps.bit_depth_luma,
            !sps.frame_mbs_only,
            sps.mb_adaptive_frame_field,
            sps.direct_8x8_inference,
            sps.max_num_ref_frames,
            sps.scaling_matrix_present,
        );
        for p in &pps {
            println!(
                "pps {}: cabac {}, vikter {} och {}, 8x8 {}, constrained_intra {}, kroma {} och {}, listor {}, nedre ordning {}",
                p.id,
                p.entropy_coding_mode,
                p.weighted_pred,
                p.weighted_bipred_idc,
                p.transform_8x8_mode,
                p.constrained_intra_pred,
                p.chroma_qp_index_offset,
                p.second_chroma_qp_index_offset,
                p.scaling_matrix_present,
                p.bottom_field_pic_order_in_frame_present,
            );
        }
    }
    let mut maker = Maker { r, side, sps, pps, nals, long_indexes: 0, idr_pic_id: 0, delimiters, wary, col_safe: HashMap::new() };
    for plan in &plans {
        maker.frame(plan);
    }
    maker.nals
}

/// Everything a decoder shows of the stream, and what it has counted.
fn decode(mut decoder: Decoder, nals: &[Vec<u8>]) -> (Vec<Planes>, Stats, Vec<(Vec<u8>, Vec<u8>)>) {
    let mut pictures = Vec::new();
    let mut take = |output: dopeplayer::video::h264::Output, stats: Stats| {
        assert!(!output.damaged, "bild {} är märkt som skadad: {:?}", pictures.len(), stats.first_fault);
        pictures.push(output.planes());
    };
    for nal in nals {
        decoder.push_nal(nal, None);
        while let Some(output) = decoder.poll() {
            take(output, decoder.stats());
        }
    }
    decoder.finish();
    while let Some(output) = decoder.next() {
        take(output, decoder.stats());
    }
    assert_eq!(decoder.panics(), 0, "avkodaren gick sönder");
    let stats = decoder.stats();
    assert_eq!((stats.damaged, stats.skipped, stats.unsupported), (0, 0, None), "{:?}", stats.first_fault);
    (pictures, stats, decoder.rewritten())
}

/// An invented stream, and the pictures in it.
fn script_round(n: u64, wary: bool) -> (Vec<Vec<u8>>, Vec<Planes>) {
    let mut r = Random::round(SEED, n);
    let headers = script(&mut r, &mut Random::round(SEED ^ 0xcabac, n), wary, n >= WHOLE);
    let (invented, _, rewritten) = decode(Decoder::rewriting(r.next(), wary), &headers);
    let mut rewritten = rewritten.into_iter().peekable();
    let nals: Vec<Vec<u8>> = headers.into_iter().map(|nal| rewritten.next_if(|(old, _)| *old == nal).map_or(nal, |(_, new)| new)).collect();
    assert!(rewritten.next().is_none(), "alla omskrivna skivor fick inte plats i strömmen");
    (nals, invented)
}

/// The same stream as in round `n`, for other tests.
pub fn made(n: u64) -> Vec<Vec<u8>> {
    script_round(n, true).0
}

/// One round: a stream is invented, decoded by us in two ways and by
/// FFmpeg, and everything must give the same pictures. With H264_JM the standard's
/// own decoder is the reference instead, and then everything is written.
fn round(n: u64) -> (Stats, bool) {
    let jm = std::env::var("H264_JM").ok();
    let (nals, invented) = script_round(n, jm.is_none());
    let stream = writer::stream(&nals);
    if let Ok(dir) = std::env::var("H264_DUMP") {
        std::fs::write(format!("{dir}/invented-{n}.h264"), &stream).unwrap();
    }
    let (pictures, stats, _) = decode(Decoder::with_threads([0, 3][n as usize % 2]), &nals);
    assert!(!pictures.is_empty(), "inga bilder kom ut");
    if let Ok(dir) = std::env::var("H264_DUMP") {
        let samples = pictures.iter().flat_map(|p| p.data.iter().flatten());
        let bytes: Vec<u8> = if pictures[0].depth == 8 { samples.map(|&v| v as u8).collect() } else { samples.flat_map(|v| v.to_le_bytes()).collect() };
        std::fs::write(format!("{dir}/invented-{n}.yuv"), bytes).unwrap();
    }
    assert!(pictures == invented, "strömmen avkodas inte till det som skrevs");
    // FFmpeg's handwritten machine code computes weighted prediction in 16 bits
    // and saturates at large weights and offsets (8-301 can take them).
    // Its C code does as the standard, so it has to be the reference here. And with
    // several threads FFmpeg remembers only the first slice's lists for
    // temporal direct prediction; on one thread it is the last one's.
    match jm {
        Some(decoder) => {
            pixels::compare_jm(&decoder, &stream, &pictures);
            // How often FFmpeg does something else is counted, but it is not an error.
            (stats, !pixels::same_as(&stream, "h264", &pictures, true))
        }
        None => {
            pixels::compare_as(&stream, "h264", &pictures, true);
            (stats, false)
        }
    }
}

/// Runs the rounds on a few threads and adds up what they contained. If
/// a round fails it says which, so that it can be rerun alone.
fn rounds(from: u64, count: u64) -> (Coverage, u64, u64) {
    if let Some(only) = std::env::var("H264_ROUND").ok().and_then(|v| v.parse().ok()) {
        let (stats, departs) = round(only);
        return (stats.coverage, stats.decoded, u64::from(departs));
    }
    let next = AtomicU64::new(from);
    let total = Mutex::new((Coverage::default(), 0, 0));
    let failed = Mutex::new(Vec::new());
    std::thread::scope(|scope| {
        for _ in 0..8 {
            scope.spawn(|| {
                loop {
                    let n = next.fetch_add(1, Ordering::Relaxed);
                    if n >= from + count || !failed.lock().unwrap().is_empty() {
                        break;
                    }
                    match std::panic::catch_unwind(|| round(n)) {
                        Ok((stats, departs)) => {
                            let mut total = total.lock().unwrap();
                            total.0.add(&stats.coverage);
                            total.1 += stats.decoded;
                            total.2 += u64::from(departs);
                        }
                        Err(_) => failed.lock().unwrap().push(n),
                    }
                }
            });
        }
    });
    let failed = failed.into_inner().unwrap();
    assert!(failed.is_empty(), "omgång {failed:?} gick fel: kör om med H264_ROUND={}", failed[0]);
    total.into_inner().unwrap()
}

#[test]
fn pahittade_strommar_blir_samma_bilder_som_hos_ffmpeg() {
    let count = std::env::var("H264_ROUNDS").ok().and_then(|v| v.parse().ok()).unwrap_or(120);
    let (coverage, pictures, departs) = rounds(0, count);
    if std::env::var("H264_JM").is_ok() {
        println!("JM är facit. FFmpeg ger andra bilder i {departs} strömmar.");
    }
    if std::env::var("H264_ROUND").is_ok() {
        println!("{pictures} bilder. {}", pixels::describe(&Stats { coverage, ..Stats::default() }));
        return;
    }
    println!("{count} strömmar, {pictures} bilder.");
    pixels::covered(
        &coverage,
        &[
            "I 4x4", "I 8x8", "I 16x16", "I_PCM", "P_Skip", "P 16x16", "P 16x8", "P 8x16", "P 8x8", "B_Skip", "B_Direct_16x16",
            "B 16x16", "B 16x8", "B 8x16", "B 8x8", "del 8x4", "del 4x8", "del 4x4", "partly direct", "spatial direct",
            "temporal direct", "two lists", "8x8-transform", "field macroblocks", "frame macroblocks in MBAFF",
            "neighbor pairs of different kinds", "explicit weights", "implicit weights", "CABAC pictures", "CAVLC pictures", "field pictures",
            "MBAFF pictures", "frame pictures",
            "intra in P and B", "pictures with several slices", "long-term reference", "ref_idx above 0", "own first field as a reference",
            "more than 8 bits", "4:2:2", "without color", "own scaling lists", "constrained_intra_pred", "motion outside the picture",
        ],
    );
}

/// The same in 4:4:4: field pictures, I_PCM, all modes and twelve scaling lists.
#[test]
fn pahittade_strommar_i_444() {
    let count = std::env::var("H264_ROUNDS").ok().and_then(|v| v.parse().ok()).unwrap_or(60);
    let (coverage, pictures, _) = rounds(WHOLE, count);
    println!("{count} strömmar, {pictures} bilder.");
    if std::env::var("H264_ROUND").is_err() {
        pixels::covered(&coverage, &["4:4:4", "I 8x8", "I_PCM", "B 8x8", "temporal direct", "field pictures", "MBAFF pictures", "neighbor pairs of different kinds", "CABAC pictures", "CAVLC pictures", "more than 8 bits", "own scaling lists", "explicit weights"]);
    }
}
