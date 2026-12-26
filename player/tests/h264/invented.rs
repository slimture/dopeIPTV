//! Påhittade strömmar. Huvudena slumpas här, makroblocken hittar
//! avkodaren på medan den skriver om skivorna (`Decoder::rewriting`)
//! med CAVLC eller CABAC, och FFmpeg får säga vad bilderna ska bli. Så
//! prövas det som libx264 inte skriver: fältbilder, I_PCM, alla lägen
//! och delar om vartannat, rörelse långt utanför bilden och nivåer så
//! stora som de får vara.
//!
//! Bildminnet frågar vi vår egen strömtolkning om inför varje bild, så
//! att listor, ändringar och märkningar pekar på bilder som finns.
//!
//! Där FFmpeg gör annat än standarden skrivs inget sådant, för då finns
//! inget facit att jämföra med. Det som undviks, och var det står mer:
//! - ett fältpar som blir långtidsreferens med operation 6 (`frame`;
//!   hand.rs räknar ut vad som ska gälla),
//! - en P-skiva efter en B-skiva i samma bild, där FFmpegs kantfilter
//!   bara ser lista 0 (`picture`),
//! - direkt förutsägelse i tiden från en bild vars skivor har olika
//!   listor, för FFmpeg minns bara en skivas (`col_safe`),
//! - två långa referenser som FFmpegs kantfilter inte skiljer åt
//!   (`picture`),
//! - ett fält bredvid ett par helbilder där bara det ena är intra, med
//!   constrained_intra_pred: kroma rakt ner, all kroma i 4:2:2 och
//!   Intra_8x8 (scribe.rs; intra.rs har prov för de två första),
//! - I_PCM vid fler än 8 bitar i en bild som filtreras (scribe.rs;
//!   pixels.rs har ett prov uträknat för hand),
//! - vikter så stora att FFmpegs maskinkod slår i taket: där får dess
//!   C-kod vara facit (`round`).
//!
//! Med H264_JM=<sökväg till ldecod> är standardens egen avkodare, JM,
//! facit i stället. Då undviks ingenting av detta, och det räknas hur
//! ofta FFmpeg ger andra bilder:
//!
//!     H264_JM=/var/tmp/jm/bin/ldecod_static H264_ROUNDS=30000 cargo test --test h264 pahittade -- --nocapture
//!
//! JM finns på https://vcgit.hhi.fraunhofer.de/jvet/JM och ligger inte
//! i repot. Utan H264_JM körs 120 omgångar mot FFmpeg; H264_ROUNDS=<n>
//! ger fler, H264_ROUND=<n> en enda och H264_DUMP=<mapp> sparar den.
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
/// Omgångarna härifrån är i 4:4:4.
const WHOLE: u64 = 1_000_000;

/// Skalningslistor: oftast måttliga värden, ibland vad som helst.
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

/// En sekvens: storlek, format och om fält får förekomma.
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
    // Nivå 2.2 har fält, och varken gräns för antalet vektorer eller krav
    // på direct_8x8_inference (tabell A-1 och A-4).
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

/// Bildparametrar, och om delen som kom med High ska skrivas. Valen som
/// hör till CABAC kommer ur ett eget flöde av slump, `side`, så att
/// strömmarna med CAVLC är desamma som innan CABAC fanns här.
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

/// En helbild i strömmen, i avkodningsordning.
#[derive(Debug, Clone, Copy)]
struct Plan {
    /// Plats i visningsordning, räknat från den senaste IDR-bilden.
    display: i32,
    kind: Kind,
    idr: bool,
    reference: bool,
    /// Två fält, och i så fall om det nedre kommer först.
    pair: Option<bool>,
    frame_num: u32,
}

/// Strömmens helbilder: en IDR-bild först, sedan P- eller I-bilder med
/// B-bilder före sig i visningsordning.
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
            // En ny IDR-bild: allt börjar om.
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

/// En bild: en helbild eller ett fält.
#[derive(Debug, Clone)]
struct Shot {
    structure: Structure,
    kind: Kind,
    idr: bool,
    reference: bool,
    frame_num: u32,
    /// Bildordning för övre och nedre fältet.
    poc: [i32; 2],
    /// Bilden ska bli en lång referens med det här indexet.
    long: Option<u32>,
    /// Andra fältet i sin helbild.
    second: bool,
}

/// En bild som går att peka på: PicNum eller LongTermPicNum så som den
/// här bilden räknar dem (8.2.4.1), och vilken yta och del det är.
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
    /// max_long_term_frame_idx_plus1 som det står just nu.
    long_indexes: u32,
    idr_pic_id: u32,
    delimiters: bool,
    /// FFmpeg är facit: det den avkodar på annat sätt än standarden
    /// skrivs inte.
    wary: bool,
    /// Bilder där alla skivor har samma listor, efter bildens id. Bara
    /// sådana får stå först i lista 1 när direkt förutsägelse går i tiden:
    /// FFmpeg minns en enda skivas listor för hela bilden, så med olika
    /// listor i bilden på samma plats letar den upp fel bild (8.4.1.2.3).
    col_safe: HashMap<u32, bool>,
}

impl Maker<'_> {
    fn slice(&self, h: &SliceHeader, pps: &Pps) -> Vec<u8> {
        let mut w = Writer::default();
        writer::slice_header(&mut w, h, &self.sps, pps);
        w.nal(h.nal_ref_idc, if h.idr { 5 } else { 1 })
    }

    /// Bilden så som strömtolkningen ser den, med de här skivorna sist.
    fn ask(&self, slices: &[Vec<u8>]) -> Picture {
        let output = probe::decode(&writer::stream(self.nals.iter().chain(slices)));
        (*output.pictures().last().expect("ingen bild kom ut ur strömtolkningen")).clone()
    }

    /// FrameNumWrap (8-27).
    fn wrap(&self, shot: &Shot, frame_num: u32) -> i32 {
        frame_num as i32 - if frame_num > shot.frame_num { self.sps.max_frame_num() as i32 } else { 0 }
    }

    /// Det bilden kan peka på i sina listor.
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
                // Samma slags fält som det här har udda nummer (8-30 till 8-33).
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

    /// CurrPicNum och MaxPicNum (7.4.3).
    fn numbers(&self, shot: &Shot) -> (i32, i32) {
        let max = self.sps.max_frame_num() as i32;
        if shot.structure == Structure::Frame { (shot.frame_num as i32, max) } else { (2 * shot.frame_num as i32 + 1, 2 * max) }
    }

    /// Operationer som släpper en hel bild ur minnet.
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

    /// Operationer som gör en kort bild lång (operation 3). Från ett fält
    /// ska bildens båda fält med, med samma index (7.4.3.3).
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

    /// Ser till att långa index upp till det här får finnas (operation 4).
    fn raise(&mut self, index: u32, ops: &mut Vec<Mmco>) {
        if self.long_indexes <= index {
            let most = u32::from(self.sps.max_num_ref_frames);
            self.long_indexes = (index + 1 + self.r.below(2) as u32).min(most);
            ops.push(Mmco::MaxLongIndex(self.long_indexes));
        }
    }

    /// Vad som händer med referenserna efter bilden (7.3.3.3). Den
    /// glidande ramen räcker oftast; ibland blir bilden eller en äldre
    /// bild en lång referens, eller så släpps en annan i förtid.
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
        // Det andra fältet får inte ge bort indexet som det första har:
        // då blir bara ena fältet kvar som lång referens, och en sådan
        // bild kan ingen helbild peka ut sedan.
        let kept = kept.filter(|&index| !(shot.second && shot.long == Some(index)));
        // Fullt minne: något måste ut innan den här bilden får plats.
        if !shot.second && others.len() >= most && gone.is_none() {
            // Den glidande ramen släpper bara korta referenser (8.2.5.3).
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

    /// Ändringar som ställer några av bilderna först i en lista
    /// (7.3.3.1 och 8.2.4.3).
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

    /// En vikt nära det som inget ändrar, eller vilken som helst.
    fn weight(&mut self, denom: u8, both: bool) -> (i8, i8) {
        // Två vikter som används ihop får inte bli för stora (8-298).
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
                    // Utan egen vikt gäller 1 << denom, som är för stor
                    // för två ihop när denom är 7.
                    let luma = (maker.r.flag() || (both && luma_denom == 7)).then(|| maker.weight(luma_denom, both));
                    let colour = chroma && (maker.r.flag() || (both && chroma_denom == 7));
                    Weight { luma, chroma: colour.then(|| [maker.weight(chroma_denom, both), maker.weight(chroma_denom, both)]) }
                })
                .collect()
        };
        let (l0, l1) = (list(self, counts[0]), list(self, counts[1]));
        WeightTable { luma_log2_weight_denom: luma_denom, chroma_log2_weight_denom: chroma_denom, l0, l1 }
    }

    /// Skriver en bild: frågar vad som finns att peka på, och slumpar
    /// sedan skivorna och deras huvuden.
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
        // Bildminnet inför bilden: en P-skiva och en B-skiva med så långa
        // listor som går visar allt som finns.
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
        // Skivorna: var de börjar och av vilket slag de är.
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
            // En P-skiva efter en B-skiva i samma bild skrivs inte: där
            // jämför FFmpeg bara lista 0 när kantfiltret väljer styrka,
            // fast grannen kan ha samma bild i lista 1 (8.7.2.1).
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
        // slice_type över 4 lovar att alla skivor i bilden är av samma slag.
        if slices.iter().all(|h| h.slice_type == slices[0].slice_type) && self.r.flag() {
            slices.iter_mut().for_each(|h| h.slice_type_raw += 5);
        }
        let mut written: Vec<Vec<u8>> = slices.iter().map(|h| self.slice(h, &pps)).collect();
        let seen = self.ask(&written);
        let entries = |slice: usize, list: usize| -> Vec<Option<(u32, Structure, bool)>> {
            let entry = |entry: &Option<RefPic>| entry.map(|entry| (seen.refs[usize::from(entry.index)].id, entry.part, entry.long_term));
            seen.slices[slice].ref_lists[list].iter().map(entry).collect()
        };
        // Ändringarna ska ha ställt de bilder vi valde först i listorna.
        for (slice, moved) in expected.iter().enumerate() {
            for (list, moved) in moved.iter().enumerate() {
                let real = entries(slice, list);
                for (at, target) in moved.iter().enumerate().take(real.len()) {
                    assert_eq!(real[at], Some((target.id, target.part, target.long)), "plats {at} i lista {list} efter ändringarna");
                }
            }
        }
        // Har alla skivor samma listor? Och står en bild som inte har det
        // först i lista 1 får direkt förutsägelse gå i rummet i stället.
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
        // Kantfiltret hos FFmpeg känner bara igen en lång referens vars
        // LongTermFrameIdx är mindre än antalet långa referenser. Alla
        // andra räknar det som en och samma bild, och två block som
        // hämtar ur var sin får då ingen kant emellan sig (8.7.2.1).
        // Pekar bilden på två sådana filtreras den inte alls.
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
        // Med H264_VERBOSE skrivs manuset ut, för felsökning.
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

    /// En helbild i strömmen: en bild, eller två fält.
    fn frame(&mut self, plan: &Plan) {
        let most = u32::from(self.sps.max_num_ref_frames);
        // Bara helbilder blir långa på en gång. När båda fälten i ett par
        // säger det med operation 6 går FFmpeg fel (se hand.rs), och då
        // finns inget facit.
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
        // Det andra fältet i en IDR-bild är ingen IDR-bild, och efter ett
        // I-fält kommer oftast ett P-fält.
        let kind = if plan.kind == Kind::I && self.r.below(3) > 0 { Kind::P } else { plan.kind };
        self.picture(&Shot { structure: order[1], kind, idr: false, poc, second: true, ..shot });
    }
}

/// En hel ström med riktiga huvuden och tomma skivor.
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

/// Allt en avkodare visar av strömmen, och det den har räknat.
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

/// En påhittad ström, och bilderna i den.
fn script_round(n: u64, wary: bool) -> (Vec<Vec<u8>>, Vec<Planes>) {
    let mut r = Random::round(SEED, n);
    let headers = script(&mut r, &mut Random::round(SEED ^ 0xcabac, n), wary, n >= WHOLE);
    let (invented, _, rewritten) = decode(Decoder::rewriting(r.next(), wary), &headers);
    let mut rewritten = rewritten.into_iter().peekable();
    let nals: Vec<Vec<u8>> = headers.into_iter().map(|nal| rewritten.next_if(|(old, _)| *old == nal).map_or(nal, |(_, new)| new)).collect();
    assert!(rewritten.next().is_none(), "alla omskrivna skivor fick inte plats i strömmen");
    (nals, invented)
}

/// Samma ström som i omgång `n`, för andra prov.
pub fn made(n: u64) -> Vec<Vec<u8>> {
    script_round(n, true).0
}

/// En omgång: en ström hittas på, avkodas av oss på två sätt och av
/// FFmpeg, och allt ska bli samma bilder. Med H264_JM är standardens
/// egen avkodare facit i stället, och då skrivs allt.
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
    // FFmpegs handskrivna maskinkod räknar viktad prediktion i 16 bitar
    // och slår i taket vid stora vikter och tillägg (8-301 tål dem).
    // Dess C-kod gör som standarden, så den får vara facit här. Och med
    // flera trådar minns FFmpeg bara den första skivans listor till
    // direkt förutsägelse i tiden; på en tråd är det den sista.
    match jm {
        Some(decoder) => {
            pixels::compare_jm(&decoder, &stream, &pictures);
            // Hur ofta FFmpeg gör något annat räknas, men det är inget fel.
            (stats, !pixels::same_as(&stream, "h264", &pictures, true))
        }
        None => {
            pixels::compare_as(&stream, "h264", &pictures, true);
            (stats, false)
        }
    }
}

/// Kör omgångarna på några trådar och lägger ihop vad de innehöll. Går
/// en omgång fel sägs vilken, så att den kan köras om ensam.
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
            "B 16x16", "B 16x8", "B 8x16", "B 8x8", "del 8x4", "del 4x8", "del 4x4", "del direkt", "direkt i rummet",
            "direkt i tiden", "två listor", "8x8-transform", "fältmakroblock", "helbildsmakroblock i MBAFF",
            "grannpar av olika slag", "uttalade vikter", "underförstådda vikter", "CABAC-bilder", "CAVLC-bilder", "fältbilder",
            "MBAFF-bilder", "helbilder",
            "intra i P och B", "bilder med flera skivor", "långtidsreferens", "ref_idx över 0", "eget första fält som referens",
            "mer än 8 bitar", "4:2:2", "utan färg", "egna skalningslistor", "constrained_intra_pred", "rörelse utanför bilden",
        ],
    );
}

/// Samma i 4:4:4: fältbilder, I_PCM, alla lägen och tolv skalningslistor.
#[test]
fn pahittade_strommar_i_444() {
    let count = std::env::var("H264_ROUNDS").ok().and_then(|v| v.parse().ok()).unwrap_or(60);
    let (coverage, pictures, _) = rounds(WHOLE, count);
    println!("{count} strömmar, {pictures} bilder.");
    if std::env::var("H264_ROUND").is_err() {
        pixels::covered(&coverage, &["4:4:4", "I 8x8", "I_PCM", "B 8x8", "direkt i tiden", "fältbilder", "MBAFF-bilder", "grannpar av olika slag", "CABAC-bilder", "CAVLC-bilder", "mer än 8 bitar", "egna skalningslistor", "uttalade vikter"]);
    }
}
