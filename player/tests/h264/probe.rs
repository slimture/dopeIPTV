//! Handskrivna strömmar som visar sina egna referenslistor. Första
//! makroblocket i varje bild är fyllt med bildens nummer, och efter det
//! kommer ett block per plats i listorna som hämtar just det blocket ur
//! bilden som står där. I den avkodade bilden går det alltså att läsa
//! vilken bild varje plats pekade på, och FFmpeg får avkoda.
use crate::tools::{self, Output};
use crate::x264;
use crate::writer::{self, Mb};
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::slice::{Marking, Mmco, Modification, SliceHeader, SliceType};
use dopeplayer::video::h264::sps::{Restriction, ScalingLists, Sps, Vui};
use dopeplayer::video::h264::{Event, Pps, Structure};
use std::collections::HashMap;

/// Värdet i makroblock som inte visar något.
const FILL: u8 = 255;

/// En bild i ett manus. Bilderna numreras från 1 i den ordning de står.
#[derive(Debug, Clone)]
pub struct Pic {
    pub structure: Structure,
    pub kind: SliceType,
    pub idr: bool,
    pub reference: bool,
    pub frame_num: u32,
    /// pic_order_cnt_lsb, eller delta_pic_order_cnt[ 0 ] med bildordning
    /// av typ 1.
    pub order: i32,
    /// delta_pic_order_cnt_bottom, eller delta_pic_order_cnt[ 1 ].
    pub bottom: i32,
    /// Listornas längd.
    pub active: [u8; 2],
    /// Platserna som får var sitt block. `None` är alla.
    pub probes: Option<[Vec<u32>; 2]>,
    pub modifications: [Vec<Modification>; 2],
    pub marking: Marking,
    pub idr_pic_id: u32,
    /// SEI före bilden: typ och innehåll.
    pub sei: Vec<(u32, Vec<u8>)>,
    /// Andra NAL-enheter före bilden.
    pub before: Vec<Vec<u8>>,
}

impl Pic {
    pub fn i(frame_num: u32, order: i32) -> Pic {
        Pic {
            structure: Structure::Frame,
            kind: SliceType::I,
            idr: false,
            reference: true,
            frame_num,
            order,
            bottom: 0,
            active: [0; 2],
            probes: None,
            modifications: [Vec::new(), Vec::new()],
            marking: Marking::SlidingWindow,
            idr_pic_id: 0,
            sei: Vec::new(),
            before: Vec::new(),
        }
    }

    pub fn idr() -> Pic {
        let marking = Marking::Idr { no_output_of_prior_pics: false, long_term_reference: false };
        Pic { idr: true, marking, ..Pic::i(0, 0) }
    }

    /// En P-bild med `refs` platser i lista 0.
    pub fn p(frame_num: u32, order: i32, refs: u8) -> Pic {
        Pic { kind: SliceType::P, active: [refs, 0], ..Pic::i(frame_num, order) }
    }

    /// En B-bild som inte är referens.
    pub fn b(frame_num: u32, order: i32, l0: u8, l1: u8) -> Pic {
        Pic { kind: SliceType::B, active: [l0, l1], ..Pic::i(frame_num, order) }.unused()
    }

    pub fn top(self) -> Pic {
        Pic { structure: Structure::Top, ..self }
    }

    pub fn bottom(self) -> Pic {
        Pic { structure: Structure::Bottom, ..self }
    }

    /// Ingen referens (nal_ref_idc 0).
    pub fn unused(self) -> Pic {
        Pic { reference: false, marking: Marking::None, ..self }
    }

    pub fn used(self) -> Pic {
        Pic { reference: true, marking: Marking::SlidingWindow, ..self }
    }

    pub fn mmco(self, ops: &[Mmco]) -> Pic {
        Pic { reference: true, marking: Marking::Adaptive(ops.to_vec()), ..self }
    }

    pub fn change(mut self, list: usize, ops: &[Modification]) -> Pic {
        self.modifications[list] = ops.to_vec();
        self
    }

    /// Prova bara de här platserna.
    pub fn only(self, l0: &[u32], l1: &[u32]) -> Pic {
        Pic { probes: Some([l0.to_vec(), l1.to_vec()]), ..self }
    }

    /// Flytta det nedre fältet i en helbild så här långt i bildordningen.
    pub fn delta(self, bottom: i32) -> Pic {
        Pic { bottom, ..self }
    }

    fn probes(&self) -> [Vec<u32>; 2] {
        self.probes.clone().unwrap_or_else(|| self.active.map(|n| (0..u32::from(n)).collect()))
    }
}

/// En sekvens för proven: Main, CAVLC, en rad makroblock per fält.
pub fn sps(fields: bool, max_refs: u8, reorder: u32) -> Sps {
    let restriction = Restriction {
        motion_vectors_over_pic_boundaries: true,
        max_bytes_per_pic_denom: 0,
        max_bits_per_mb_denom: 0,
        log2_max_mv_length_horizontal: 10,
        log2_max_mv_length_vertical: 10,
        max_num_reorder_frames: reorder,
        max_dec_frame_buffering: (u32::from(max_refs) + reorder).clamp(1, 16),
    };
    Sps {
        raw: Default::default(),
        profile_idc: 77,
        constraint_flags: 0x40,
        level_idc: 30,
        id: 0,
        chroma_format_idc: 1,
        separate_colour_plane: false,
        bit_depth_luma: 8,
        bit_depth_chroma: 8,
        qpprime_y_zero_transform_bypass: false,
        scaling_matrix_present: false,
        scaling: ScalingLists::FLAT,
        log2_max_frame_num: 4,
        pic_order_cnt_type: 0,
        log2_max_pic_order_cnt_lsb: 6,
        delta_pic_order_always_zero: false,
        offset_for_non_ref_pic: 0,
        offset_for_top_to_bottom_field: 0,
        offset_for_ref_frame: Vec::new(),
        max_num_ref_frames: max_refs,
        gaps_in_frame_num_value_allowed: false,
        pic_width_in_mbs: 1,
        pic_height_in_map_units: 1,
        frame_mbs_only: !fields,
        mb_adaptive_frame_field: false,
        direct_8x8_inference: true,
        frame_cropping: false,
        crop: [0; 4],
        vui: Some(Vui {
            video_format: 5,
            colour_primaries: 2,
            transfer_characteristics: 2,
            matrix_coefficients: 2,
            restriction: Some(restriction),
            ..Vui::default()
        }),
    }
}

pub fn pps() -> Pps {
    Pps {
        raw: Default::default(),
        id: 0,
        sps_id: 0,
        entropy_coding_mode: false,
        bottom_field_pic_order_in_frame_present: false,
        slice_groups: None,
        num_ref_idx_default_active: [1, 1],
        weighted_pred: false,
        weighted_bipred_idc: 0,
        pic_init_qp_minus26: 0,
        pic_init_qs_minus26: 0,
        chroma_qp_index_offset: 0,
        deblocking_filter_control_present: true,
        constrained_intra_pred: false,
        redundant_pic_cnt_present: false,
        transform_8x8_mode: false,
        scaling_matrix_present: false,
        scaling: ScalingLists::FLAT,
        second_chroma_qp_index_offset: 0,
    }
}

/// Ett manus: en ström bild för bild.
pub struct Script {
    pub sps: Sps,
    pub pps: Pps,
    pub pics: Vec<Pic>,
    /// Sätt en avgränsare (NAL-typ 9) före varje bild.
    pub delimiters: bool,
}

/// En visad bild: värdet i varje makroblock på översta raden, i övre
/// och i nedre fältet. `None` för ett fält som aldrig kom.
pub type Rows = [Option<Vec<u8>>; 2];

impl Script {
    pub fn new(sps: Sps, pics: Vec<Pic>) -> Script {
        let mut script = Script { sps, pps: pps(), pics, delimiters: true };
        let widest = script.pics.iter().map(|p| p.probes().iter().map(Vec::len).sum::<usize>()).max().unwrap_or(0);
        script.sps.pic_width_in_mbs = 1 + widest as u32;
        script.pps.bottom_field_pic_order_in_frame_present = script.pics.iter().any(|p| p.bottom != 0);
        script
    }

    /// Huvudet för en skiva i bilden.
    pub fn header(&self, pic: &Pic, first_mb: u32, kind: SliceType) -> SliceHeader {
        let poc0 = self.sps.pic_order_cnt_type == 0;
        let inter = !kind.intra();
        let two = kind == SliceType::B;
        SliceHeader {
            nal_ref_idc: if !pic.reference { 0 } else if pic.idr { 3 } else { 2 },
            idr: pic.idr,
            first_mb_in_slice: first_mb,
            slice_type: kind,
            slice_type_raw: match kind {
                SliceType::P => 0,
                SliceType::B => 1,
                _ => 2,
            },
            pps_id: self.pps.id,
            colour_plane_id: 0,
            frame_num: pic.frame_num,
            field_pic: pic.structure != Structure::Frame,
            bottom_field: pic.structure == Structure::Bottom,
            idr_pic_id: pic.idr_pic_id,
            pic_order_cnt_lsb: if poc0 { pic.order as u32 } else { 0 },
            delta_pic_order_cnt_bottom: if poc0 { pic.bottom } else { 0 },
            delta_pic_order_cnt: if poc0 { [0; 2] } else { [pic.order, pic.bottom] },
            redundant_pic_cnt: 0,
            direct_spatial_mv_pred: two,
            num_ref_idx_active_override: inter,
            num_ref_idx_active: [if inter { pic.active[0] } else { 0 }, if two { pic.active[1] } else { 0 }],
            modifications: [
                if inter { pic.modifications[0].clone() } else { Vec::new() },
                if two { pic.modifications[1].clone() } else { Vec::new() },
            ],
            weights: None,
            marking: pic.marking.clone(),
            cabac_init_idc: 0,
            slice_qp_delta: 0,
            sp_for_switch: false,
            slice_qs_delta: 0,
            disable_deblocking_filter_idc: 1,
            slice_alpha_c0_offset_div2: 0,
            slice_beta_offset_div2: 0,
            slice_group_change_cycle: 0,
            header_bits: 0,
            header_escapes: 0,
        }
    }

    /// Bildens skivor: huvud och makroblock, ett block per skiva.
    pub fn slices(&self, number: usize) -> Vec<(SliceHeader, Mb)> {
        let pic = &self.pics[number];
        let width = self.sps.pic_width_in_mbs;
        let rows = if pic.structure == Structure::Frame && !self.sps.frame_mbs_only { 2 } else { 1 };
        let value = u8::try_from(number + 1).ok().filter(|&v| v != FILL).expect("för många bilder");
        let mut blocks = vec![Mb::Pcm(value)];
        for (list, probes) in pic.probes().iter().enumerate() {
            for &ref_idx in probes {
                blocks.push(Mb::Copy { list, ref_idx, x: -16 * blocks.len() as i32, y: 0 });
            }
        }
        blocks.resize(width as usize, Mb::Pcm(FILL));
        // Nedre raden i en helbild: numret igen, så att båda fälten bär det.
        if rows == 2 {
            blocks.push(Mb::Pcm(value));
            blocks.resize(2 * width as usize, Mb::Pcm(FILL));
        }
        let kind = |mb: &Mb| if matches!(mb, Mb::Pcm(_)) { SliceType::I } else { pic.kind };
        blocks.iter().enumerate().map(|(at, mb)| (self.header(pic, at as u32, kind(mb)), *mb)).collect()
    }

    /// Strömmens NAL-enheter, och vilken bild var och en hör till
    /// (`None` för parametrarna först).
    pub fn nals(&self) -> Vec<(Option<usize>, Vec<u8>)> {
        let mut nals = vec![(None, writer::sps(&self.sps, &[])), (None, writer::pps(&self.pps, &self.sps, &[], false))];
        for (number, pic) in self.pics.iter().enumerate() {
            let mut push = |nal: Vec<u8>| nals.push((Some(number), nal));
            pic.before.iter().cloned().for_each(&mut push);
            if self.delimiters {
                push(writer::delimiter());
            }
            if !pic.sei.is_empty() {
                push(writer::sei(&pic.sei));
            }
            for (header, mb) in self.slices(number) {
                push(writer::slice(&header, &self.sps, &self.pps, mb));
            }
        }
        nals
    }

    pub fn stream(&self) -> Vec<u8> {
        writer::stream(self.nals().iter().map(|(_, nal)| nal))
    }

    /// Bildens storlek i bildpunkter.
    pub fn size(&self) -> (usize, usize) {
        let (width, height) = self.sps.coded_size();
        (width as usize, height as usize)
    }
}

/// Vår avkodning av en ström i ett enda paket.
pub fn decode(stream: &[u8]) -> Output {
    tools::decode(&[Packet { track: 0, pts: None, discontinuity: false, data: stream.to_vec(), ..Packet::default() }])
}

/// Vad de visade bilderna ska innehålla om listorna vi lämnar ut är
/// rätt, i den ordning vi visar dem. `numbers` säger vilken bild i
/// manuset varje avkodad bild är.
pub fn expected(script: &Script, output: &Output, numbers: &[usize]) -> Vec<Rows> {
    let width = script.sps.pic_width_in_mbs as usize;
    let mut surfaces: HashMap<u32, Rows> = HashMap::new();
    let mut shown = Vec::new();
    let mut pictures = numbers.iter();
    for event in &output.events {
        match event {
            Event::Decode(picture) => {
                let &number = pictures.next().expect("fler avkodade bilder än manuset har");
                let pic = &script.pics[number];
                let parts = match picture.structure {
                    Structure::Frame => 0..2,
                    Structure::Top => 0..1,
                    Structure::Bottom => 1..2,
                };
                let mut rows = surfaces.remove(&picture.id).unwrap_or_default();
                for part in parts {
                    let mut row = vec![number as u8 + 1];
                    let inter = picture.slices.iter().filter(|s| !s.header.slice_type.intra());
                    for slice in inter.filter(|s| s.header.first_mb_in_slice < width as u32) {
                        let block = slice.header.first_mb_in_slice as usize;
                        let probes = pic.probes();
                        let [first, second] = &probes;
                        let (list, ref_idx) =
                            if block <= first.len() { (0, first[block - 1]) } else { (1, second[block - 1 - first.len()]) };
                        let place = format!("bild {}: plats {ref_idx} i lista {list}", number + 1);
                        let entry = slice.ref_lists[list][ref_idx as usize].unwrap_or_else(|| panic!("{place} är tom"));
                        let frame = &picture.refs[usize::from(entry.index)];
                        assert!(!frame.non_existing, "{place} pekar på en bild som saknas");
                        // En helbild hämtar varje rad ur samma fält som raden själv hör till.
                        let from = match entry.part {
                            Structure::Frame => part,
                            Structure::Top => 0,
                            Structure::Bottom => 1,
                        };
                        let source = if frame.id == picture.id { &rows } else { &surfaces[&frame.id] };
                        let value = source[from].as_ref().expect("referensens fält är inte avkodat")[0];
                        assert_eq!(row.len(), block, "skivorna står i ordning");
                        row.push(value);
                    }
                    rows[part] = Some(row);
                }
                surfaces.insert(picture.id, rows);
            }
            Event::Show(frame) => shown.push(surfaces[&frame.id].clone()),
            Event::Free(id) => {
                surfaces.remove(id).expect("släpper en yta som inte finns");
            }
        }
    }
    assert!(pictures.next().is_none(), "färre avkodade bilder än manuset har");
    shown
}

/// Samma sak ur FFmpegs avkodade bilder.
pub fn seen(script: &Script, stream: &[u8]) -> Vec<Rows> {
    let (rows, complaints) = seen_anyway(script, stream);
    assert!(complaints.is_empty(), "FFmpeg klagar:\n{complaints}\nFFmpeg: {}", text(&rows));
    rows
}

/// FFmpegs bilder också när FFmpeg klagar på strömmen, och klagomålen.
pub fn seen_anyway(script: &Script, stream: &[u8]) -> (Vec<Rows>, String) {
    seen_with(script, stream, false)
}

/// Med `all` visar FFmpeg också bilder den själv räknar som trasiga.
pub fn seen_with(script: &Script, stream: &[u8], all: bool) -> (Vec<Rows>, String) {
    let (width, height) = script.size();
    let (frames, complaints) = tools::raw(stream, "h264", all);
    // Ljusheten först i varje bild, sedan färgen som är hälften så stor.
    let size = width * height * 3 / 2;
    assert_eq!(frames.len() % size, 0, "FFmpeg gav bilder av annan storlek");
    let row = |frame: &[u8], y: usize| -> Vec<u8> {
        let mut values: Vec<u8> = (0..width / 16).map(|block| frame[y * width + 16 * block + 8]).collect();
        while values.last() == Some(&FILL) {
            values.pop();
        }
        values
    };
    (frames.chunks(size).map(|frame| [Some(row(frame, 0)), Some(row(frame, 1))]).collect(), complaints)
}

/// Jämför två följder av bilder, utom fält som aldrig kom.
pub fn same(ours: &[Rows], theirs: &[Rows]) -> bool {
    ours.len() == theirs.len()
        && ours.iter().zip(theirs).all(|(a, b)| a.iter().zip(b).all(|(a, b)| a.is_none() || b.is_none() || a == b))
}

/// Skriver bilder som i testerna: "1; 3 1; 2 1 3 / 2 1 4", med raderna
/// åtskilda av snedstreck när fälten skiljer sig.
pub fn text(frames: &[Rows]) -> String {
    let row = |row: &Option<Vec<u8>>| match row {
        Some(values) => values.iter().map(|v| v.to_string()).collect::<Vec<_>>().join(" "),
        None => "-".into(),
    };
    let frame = |rows: &Rows| if rows[0] == rows[1] { row(&rows[0]) } else { format!("{} / {}", row(&rows[0]), row(&rows[1])) };
    frames.iter().map(frame).collect::<Vec<_>>().join("; ")
}

/// Kör ett manus genom oss och kräver att varje fält i varje huvud är
/// det som skrevs, och det FFmpeg läser. Ger tillbaka bilderna vi visar.
pub fn ours(script: &Script) -> (Vec<Rows>, Output) {
    let stream = script.stream();
    // Med H264_DUMP satt till en mapp sparas strömmen där, för felsökning.
    if let Ok(dir) = std::env::var("H264_DUMP") {
        let name = std::thread::current().name().unwrap_or("test").replace("::", "_");
        std::fs::write(format!("{dir}/{name}.h264"), &stream).unwrap();
    }
    let output = decode(&stream);
    let written = (0..script.pics.len()).flat_map(|number| script.slices(number));
    let read = output.pictures().into_iter().flat_map(|p| &p.slices);
    for (n, ((mut written, _), read)) in written.zip(read).enumerate() {
        (written.header_bits, written.header_escapes) = (read.header.header_bits, read.header.header_escapes);
        assert_eq!(read.header, written, "skiva {n}");
    }
    let mut checked = x264::Checked::default();
    x264::headers(&output, &tools::trace(&stream, "h264"), &mut checked);
    assert_eq!(checked.slices, (0..script.pics.len()).map(|number| script.slices(number).len()).sum::<usize>());
    x264::events(&output);
    let numbers: Vec<usize> = (0..script.pics.len()).collect();
    let ours = expected(script, &output, &numbers);
    // Utan avgränsare mellan bilderna ska allt bli likadant.
    if script.delimiters {
        let bare = Script { sps: script.sps.clone(), pps: script.pps.clone(), pics: script.pics.clone(), delimiters: false };
        let plain = decode(&bare.stream());
        assert_eq!(text(&expected(&bare, &plain, &numbers)), text(&ours), "utan avgränsare");
    }
    (ours, output)
}

/// Som `ours`, och kräver dessutom att FFmpeg visar samma bilder i
/// samma ordning. Ger tillbaka bilderna som text.
pub fn run(script: &Script) -> (String, Output) {
    let (ours, output) = ours(script);
    let (theirs, complaints) = seen_anyway(script, &script.stream());
    assert!(same(&ours, &theirs) && complaints.is_empty(), "vi:     {}\nFFmpeg: {}\n{complaints}", text(&ours), text(&theirs));
    (text(&ours), output)
}
