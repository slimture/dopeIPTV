//! Streams from libx264, where FFmpeg is the reference for everything: every field in
//! parameters and slice headers, picture order, picture buffer and display order.
use crate::fields;
use crate::tools::{self, Output, Unit};
use dopeplayer::video::h264::slice::{Marking, SliceType};
use dopeplayer::video::h264::{Event, Kind, Mark, Picture, Structure, Trust};
use std::collections::HashSet;

/// How much was compared, so that no test passes while idling.
#[derive(Debug, Default)]
pub struct Checked {
    pub sps: usize,
    pub pps: usize,
    pub slices: usize,
    pub fields: usize,
    pub sei: usize,
    pub frames: usize,
    pub dpb: usize,
}

/// Compares everything we get out of the stream with what FFmpeg gets out of it.
pub fn check(ts: &[u8]) -> (Output, Checked) {
    let output = tools::decode(&tools::packets(ts));
    let mut checked = Checked::default();
    headers(&output, &tools::trace(ts, "mpegts"), &mut checked);
    order(&output, &tools::probe(ts, "mpegts", &[]), &mut checked);
    memory(&output, &tools::debug(ts, "mpegts"), &mut checked);
    events(&output);
    // What is computed from the sequence: size, format, color and frame rate.
    let info = tools::stream_info(ts, "mpegts");
    for (key, ours) in described(&output) {
        let theirs = info.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str());
        assert_eq!(Some(ours.as_str()), theirs, "{key}");
    }
    (output, checked)
}

/// What we compute from the first sequence, in ffprobe's words for it.
/// The field order is not included: it is compared picture by picture in `order`.
fn described(output: &Output) -> Vec<(&'static str, String)> {
    let sps = &output.pictures()[0].sps;
    let (_, _, width, height) = sps.visible();
    let vui = sps.vui.clone().unwrap_or_default();
    let profile = match (sps.profile_idc, sps.constraint_set(1)) {
        (66, true) => "Constrained Baseline",
        (66, false) => "Baseline",
        (77, _) => "Main",
        (100, _) => "High",
        (110, _) => "High 10",
        (122, _) => "High 4:2:2",
        (244, _) => "High 4:4:4 Predictive",
        other => panic!("okänd profil {other:?}"),
    };
    let pix_fmt = match (sps.chroma_format_idc, sps.bit_depth_luma) {
        (1, 8) => "yuv420p",
        (2, 10) => "yuv422p10le",
        (3, 8) => "yuv444p",
        other => panic!("okänt bildformat {other:?}"),
    };
    let gcd = |mut a: u32, mut b: u32| {
        while b != 0 {
            (a, b) = (b, a % b);
        }
        a.max(1)
    };
    let colour = |value: u8| match value {
        1 => "bt709",
        2 => "unknown",
        other => panic!("okänd färg {other}"),
    };
    let range = match (vui.video_signal_type_present, vui.full_range) {
        (false, _) => "unknown",
        (true, false) => "tv",
        (true, true) => "pc",
    };
    let location = match vui.chroma_loc {
        None => "left",
        Some((0, _)) => "left",
        Some((1, _)) => "center",
        Some((2, _)) => "topleft",
        Some((3, _)) => "top",
        Some((4, _)) => "bottomleft",
        Some(_) => "bottom",
    };
    let rate = sps.frame_rate().map_or("0/0".into(), |(n, d)| format!("{}/{}", n / gcd(n, d), d / gcd(n, d)));
    vec![
        ("profile", profile.into()),
        ("level", sps.level_idc.to_string()),
        ("width", width.to_string()),
        ("height", height.to_string()),
        ("has_b_frames", sps.reorder_frames().to_string()),
        ("sample_aspect_ratio", format!("{}:{}", vui.sar.0, vui.sar.1)),
        ("pix_fmt", pix_fmt.into()),
        ("color_range", range.into()),
        ("color_space", colour(vui.matrix_coefficients).into()),
        ("color_transfer", colour(vui.transfer_characteristics).into()),
        ("color_primaries", colour(vui.colour_primaries).into()),
        ("chroma_location", location.into()),
        ("avg_frame_rate", rate.clone()),
        ("r_frame_rate", rate),
    ]
}

/// Parameters, SEI and slice headers against trace_headers, field by field.
pub fn headers(output: &Output, units: &[Unit], checked: &mut Checked) {
    let pictures = output.pictures();
    let mut slices = pictures.iter().flat_map(|p| p.slices.iter().enumerate().map(move |(i, s)| (*p, i, s))).peekable();
    let mut sei: Vec<&Unit> = Vec::new();
    for unit in units {
        // Parameters and SEI belong to the picture that the next slice begins.
        let next = slices.peek().map(|&(p, _, _)| p);
        match unit.kind.as_str() {
            "Sequence Parameter Set" => {
                let sps = &next.expect("SPS efter sista bilden").sps;
                assert_eq!(fields::traced(unit), fields::sps(sps), "SPS");
                let count = if sps.chroma_format_idc == 3 { 12 } else { 8 };
                if sps.scaling_matrix_present {
                    assert_eq!(sps.scaling, fields::scaling(unit, "seq_scaling_list_present_flag", count, None), "listor i SPS");
                }
                checked.sps += 1;
                checked.fields += unit.fields.len();
            }
            "Picture Parameter Set" => {
                let picture = next.expect("PPS efter sista bilden");
                let (sps, pps) = (&picture.sps, &picture.pps);
                assert_eq!(fields::traced(unit), fields::pps(pps, unit.get("transform_8x8_mode_flag").is_some()), "PPS");
                if pps.scaling_matrix_present {
                    let count = 6 + if !pps.transform_8x8_mode { 0 } else if sps.chroma_format_idc == 3 { 6 } else { 2 };
                    let seq = sps.scaling_matrix_present.then_some(&sps.scaling);
                    assert_eq!(pps.scaling, fields::scaling(unit, "pic_scaling_list_present_flag", count, seq), "listor i PPS");
                } else {
                    assert_eq!(pps.scaling, sps.scaling);
                }
                checked.pps += 1;
                checked.fields += unit.fields.len();
            }
            "Recovery Point" | "Picture Timing" => sei.push(unit),
            // We do not give out extra copies of the picture (redundant pictures).
            "Slice Header" if unit.get("redundant_pic_cnt").is_some_and(|count| count > 0) => {}
            "Slice Header" => {
                let (picture, index, slice) = slices.next().expect("fler skivor hos FFmpeg än hos oss");
                let what = format!("skiva {index} i bild {} (frame_num {})", checked.slices, picture.frame_num);
                if index == 0 {
                    let recovery = sei.iter().find(|u| u.kind == "Recovery Point").map(|u| fields::traced(u));
                    assert_eq!(recovery, picture.recovery_point.as_ref().map(fields::recovery_point), "recovery point, {what}");
                    let timing = sei.iter().find(|u| u.kind == "Picture Timing").map(|u| fields::traced(u));
                    let ours = picture.pic_timing.as_ref().map(|t| fields::pic_timing(t, &picture.sps));
                    assert_eq!(timing, ours, "pic_timing, {what}");
                    checked.sei += sei.len();
                    checked.fields += sei.drain(..).map(|u| u.fields.len()).sum::<usize>();
                }
                let header = &slice.header;
                assert_eq!(fields::traced(unit), fields::slice(header, &picture.sps, &picture.pps), "{what}");
                assert_eq!(unit.get("nal_ref_idc"), Some(i64::from(header.nal_ref_idc)), "{what}");
                assert_eq!(unit.get("nal_unit_type"), Some(if header.idr { 5 } else { 1 }), "{what}");
                // The header ends where FFmpeg stops reading, before the padding to a whole byte.
                let fill = unit.fields.iter().find(|f| f.name == "cabac_alignment_one_bit").map(|f| f.pos);
                let end = fill.unwrap_or_else(|| unit.fields.last().map(|f| f.pos + f.bits).unwrap());
                assert_eq!(header.header_bits as usize, end, "huvudets längd, {what}");
                // The slice data is in the picture as it was in the stream.
                let nal = &picture.data[slice.nal.clone()];
                assert_eq!(picture.data[slice.nal.start - 3..slice.nal.start], [0, 0, 1], "{what}");
                assert_eq!(nal[0] & 31, if header.idr { 5 } else { 1 }, "{what}");
                checked.slices += 1;
                checked.fields += unit.fields.len();
            }
            _ => {}
        }
    }
    assert!(slices.next().is_none(), "fler skivor hos oss än hos FFmpeg");
}

/// Display order, time and picture type against ffprobe.
pub fn order(output: &Output, probed: &[tools::Probed], checked: &mut Checked) {
    let shown = output.shown();
    assert_eq!(shown.len(), probed.len(), "antal visade bilder");
    for (n, (ours, theirs)) in shown.iter().zip(probed).enumerate() {
        let kind = match ours.kind {
            Kind::I => 'I',
            Kind::P => 'P',
            Kind::B => 'B',
        };
        assert_eq!((ours.pts, kind, ours.key), (theirs.pts, theirs.kind, theirs.key), "bild {n} i visningsordning");
        if theirs.interlaced {
            assert_eq!(!ours.bottom_field_first(), theirs.top_field_first, "fältens ordning, bild {n}");
        }
        checked.frames += 1;
    }
}

/// Picture order and the contents of the picture buffer against FFmpeg's decoder, slice by
/// slice. Only for streams without lone fields.
pub fn memory(output: &Output, seen: &[tools::Seen], checked: &mut Checked) {
    let pictures = output.pictures();
    let slices: Vec<_> = pictures.iter().flat_map(|p| p.slices.iter().map(move |s| (*p, s))).collect();
    assert_eq!(slices.len(), seen.len(), "antal skivor i FFmpegs avkodare");
    for (n, ((picture, slice), theirs)) in slices.iter().zip(seen).enumerate() {
        let what = format!("skiva {n} (frame_num {})", picture.frame_num);
        // With picture order of type 0 FFmpeg starts counting at 65536 (measured).
        let base = if picture.sps.pic_order_cnt_type == 0 { 1 << 16 } else { 0 };
        assert_eq!(picture.frame_num, theirs.frame_num, "{what}");
        assert_eq!(picture.poc.map(|poc| poc + base), theirs.poc, "bildordning, {what}");
        // For list 1 FFmpeg says something certain only in B slices.
        let lists = if slice.header.slice_type == SliceType::B { 2 } else { 1 };
        let active = slice.header.num_ref_idx_active.map(u32::from);
        assert_eq!(active[..lists], theirs.refs[..lists], "listornas längd, {what}");
        let whole = |mark: Mark| picture.refs.iter().filter(move |f| f.fields.iter().all(|field| field.mark == mark));
        let order = |f: &dopeplayer::video::h264::RefFrame| f.fields[0].poc.min(f.fields[1].poc) + base;
        let short: HashSet<_> = whole(Mark::Short).map(|f| (f.frame_num, order(f))).collect();
        assert_eq!(short, theirs.short.iter().copied().collect(), "korta referenser, {what}");
        let long: HashSet<_> = whole(Mark::Long).map(|f| (f.long_term_frame_idx, f.frame_num, order(f))).collect();
        assert_eq!(long, theirs.long.iter().copied().collect(), "långa referenser, {what}");
        checked.dpb += 1;
    }
}

/// What must hold for every stream: each surface is decoded, shown once
/// and released once, in that order, and the lists point right.
pub fn events(output: &Output) {
    let mut live = HashSet::new();
    let mut shown = HashSet::new();
    for event in &output.events {
        match event {
            Event::Decode(picture) => {
                assert_eq!(live.insert(picture.id), !picture.second_field, "yta {}", picture.id);
                assert!(picture.refs.len() <= 16);
                for slice in &picture.slices {
                    for (list, active) in slice.ref_lists.iter().zip(slice.header.num_ref_idx_active) {
                        assert_eq!(list.len(), usize::from(active));
                        for entry in list.iter().flatten() {
                            let frame = &picture.refs[usize::from(entry.index)];
                            let fields = match entry.part {
                                Structure::Frame => &frame.fields[..],
                                Structure::Top => &frame.fields[..1],
                                Structure::Bottom => &frame.fields[1..],
                            };
                            let mark = if entry.long_term { Mark::Long } else { Mark::Short };
                            assert!(fields.iter().all(|f| f.mark == mark), "listan pekar på en bild som inte är referens");
                            assert_eq!(entry.part == Structure::Frame, picture.structure == Structure::Frame);
                        }
                    }
                }
            }
            Event::Show(frame) => {
                assert!(live.contains(&frame.id), "visar yta {} som inte är avkodad", frame.id);
                assert!(shown.insert(frame.id), "yta {} visas två gånger", frame.id);
            }
            Event::Free(id) => assert!(live.remove(id), "släpper yta {id} som inte finns"),
        }
    }
    assert!(live.is_empty(), "ytor som aldrig släpptes: {live:?}");
}

const SOURCE: &str = "testsrc2=size=320x240:rate=25";

/// How many of the pictures that have something specific.
fn count(output: &Output, test: impl Fn(&Picture) -> bool) -> usize {
    output.pictures().into_iter().filter(|p| test(p)).count()
}

fn adaptive(picture: &Picture) -> bool {
    matches!(picture.slices[0].header.marking, Marking::Adaptive(_))
}

#[test]
fn vanlig_strom_som_ffmpeg() {
    let ts = tools::encode(SOURCE, 60, &["-bf", "2", "-g", "30"]);
    let (output, checked) = check(&ts);
    eprintln!("vanlig: {checked:?}");
    assert_eq!((checked.frames, checked.slices, checked.dpb), (60, 60, 60));
    assert!(count(&output, |p| p.kind == Kind::B) > 20);
    assert_eq!(count(&output, |p| p.idr), 2);
    assert!(output.shown().iter().all(|s| s.trust == Trust::Safe));
    let sps = &output.pictures()[0].sps;
    assert_eq!((sps.visible(), sps.frame_rate()), ((0, 0, 320, 240), Some((50, 2))));
}

#[test]
fn beskuren_bild_och_manga_skivor() {
    let ts = tools::encode("testsrc2=size=318x238:rate=30000/1001", 40, &["-x264-params", "slices=4:bframes=1"]);
    let (output, checked) = check(&ts);
    eprintln!("skivor: {checked:?}");
    assert_eq!((checked.frames, checked.slices), (40, 160));
    let sps = &output.pictures()[0].sps;
    assert_eq!((sps.coded_size(), sps.visible()), ((320, 240), (0, 0, 318, 238)));
    assert_eq!(sps.frame_rate(), Some((60000, 2002)));
}

#[test]
fn radsprang_med_mbaff() {
    for (field, delta) in [("tff", 1), ("bff", -1)] {
        let source = format!("{SOURCE},setfield={field}");
        let ts = tools::encode(&source, 50, &["-flags", "+ilme+ildct", "-x264-params", "bframes=2:ref=3:weightp=0"]);
        let (output, checked) = check(&ts);
        eprintln!("mbaff {field}: {checked:?}");
        assert_eq!((checked.frames, checked.sei), (50, 50));
        let pictures = output.pictures();
        assert!(pictures.iter().all(|p| p.sps.mb_adaptive_frame_field && p.structure == Structure::Frame));
        // The fields each have their place in the picture order, and it decides which
        // is shown first: x264 mostly writes pic_struct 3 in both cases.
        assert!(pictures.iter().all(|p| p.poc[1] == p.poc[0] + delta));
        assert!(output.shown().iter().all(|s| matches!(s.pic_struct, Some(3 | 4)) && !s.field_coded));
        assert!(output.shown().iter().filter(|s| s.pic_struct == Some(3)).count() > 40);
        assert!(output.shown().iter().all(|s| s.bottom_field_first() == (delta < 0)));
        let probed = tools::probe(&ts, "mpegts", &[]);
        assert!(probed.iter().all(|f| f.interlaced && f.top_field_first == (delta > 0)));
    }
}

#[test]
fn b_pyramid_och_oppen_gop() {
    let options = ["-bf", "3", "-x264-params", "b-pyramid=normal:open-gop=1:keyint=24:min-keyint=24:scenecut=0:ref=4"];
    let ts = tools::encode(SOURCE, 96, &options);
    let (output, checked) = check(&ts);
    eprintln!("öppen gop: {checked:?}");
    assert_eq!(checked.frames, 96);
    // B pictures that are themselves references, and starting points that are not IDR.
    assert!(count(&output, |p| p.kind == Kind::B && p.nal_ref_idc != 0) > 10);
    assert_eq!(count(&output, |p| p.idr), 1);
    assert_eq!(count(&output, |p| p.recovery_point.is_some() && p.kind == Kind::I), 3);
    assert!(count(&output, adaptive) > 0);
    assert!(output.shown().iter().all(|s| s.trust == Trust::Safe));
}

#[test]
fn manga_referenser_och_andrade_listor() {
    let options = ["-preset", "slower", "-bf", "3", "-x264-params", "ref=16:b-pyramid=normal:keyint=60"];
    let ts = tools::encode("testsrc2=size=176x144:rate=25", 90, &options);
    let (output, checked) = check(&ts);
    eprintln!("många referenser: {checked:?}");
    let pictures = output.pictures();
    assert_eq!(pictures[0].sps.max_num_ref_frames, 16);
    assert!(pictures.iter().map(|p| p.refs.len()).max() == Some(16));
    assert!(count(&output, |p| p.slices.iter().any(|s| !s.header.modifications[0].is_empty())) > 0);
    assert!(pictures.iter().flat_map(|p| &p.slices).map(|s| s.ref_lists[0].len()).max() > Some(8));
}

#[test]
fn viktad_prediktion() {
    // The picture fades in and out, so that the encoder benefits from weights.
    let source = "testsrc2=size=320x240:rate=25,fade=in:0:30,fade=out:50:30";
    let ts = tools::encode(source, 80, &["-x264-params", "weightp=2:weightb=1:bframes=2:ref=3"]);
    let (output, checked) = check(&ts);
    eprintln!("vikter: {checked:?}");
    let weighted = |p: &Picture| {
        let mut tables = p.slices.iter().filter_map(|s| s.header.weights.as_ref());
        tables.any(|w| w.l0.iter().any(|w| w.luma.is_some()))
    };
    assert!(count(&output, weighted) > 5);
    assert!(output.pictures().iter().any(|p| p.pps.weighted_bipred_idc == 2));
}

#[test]
fn baseline_med_bildordning_typ_2() {
    let ts = tools::encode(SOURCE, 40, &["-profile:v", "baseline", "-x264-params", "ref=3"]);
    let (output, checked) = check(&ts);
    eprintln!("baseline: {checked:?}");
    let pictures = output.pictures();
    assert!(pictures.iter().all(|p| p.sps.pic_order_cnt_type == 2 && !p.pps.entropy_coding_mode));
    // Without reordered pictures each picture is shown as soon as it is decoded.
    let order: Vec<u32> = output.events.iter().filter_map(|e| if let Event::Show(s) = e { Some(s.id) } else { None }).collect();
    assert_eq!(order, pictures.iter().map(|p| p.id).collect::<Vec<_>>());
    assert!(output.events.windows(2).all(|w| !matches!(w, [Event::Decode(_), Event::Decode(_)])));
}

#[test]
fn farg_tid_och_buffertar_i_vui() {
    let params = "nal-hrd=vbr:vbv-maxrate=500:vbv-bufsize=500:pic-struct=1:bframes=2:colorprim=bt709:transfer=bt709:\
                  colormatrix=bt709:fullrange=off:overscan=crop:videoformat=pal:chromaloc=2";
    let ts = tools::encode(&format!("{SOURCE},setsar=16/11"), 40, &["-x264-params", params]);
    let (output, checked) = check(&ts);
    eprintln!("vui: {checked:?}");
    let pictures = output.pictures();
    let vui = pictures[0].sps.vui.as_ref().unwrap();
    assert_eq!((vui.sar, vui.video_format, vui.full_range), ((16, 11), 1, false));
    assert_eq!((vui.colour_primaries, vui.transfer_characteristics, vui.matrix_coefficients), (1, 1, 1));
    assert_eq!((vui.chroma_loc, vui.overscan_appropriate), (Some((2, 2)), Some(true)));
    assert!(vui.nal_hrd.is_some() && vui.pic_struct_present);
    // Every picture has its timing information.
    assert!(pictures.iter().all(|p| p.pic_timing.as_ref().is_some_and(|t| t.pic_struct == Some(0) && t.delays.is_some())));
    assert_eq!(checked.sei, 40);
}

/// 4x4 blocks in the order they are read in the stream (zigzag, figure 6-10).
const ZIGZAG: [usize; 16] = [0, 1, 4, 8, 5, 2, 3, 6, 9, 12, 13, 10, 7, 11, 14, 15];

#[test]
fn egna_skalningslistor() {
    // The lists are given row by row to the encoder and must come out in zigzag.
    let intra: Vec<u8> = (16..32).collect();
    let inter: Vec<u8> = (16..32).rev().collect();
    let text = |list: &[u8]| list.iter().map(|v| v.to_string()).collect::<Vec<_>>().join(",");
    let params = format!("cqm4i={}:cqm4p={}:cqm8i={}:bframes=1", text(&intra), text(&inter), text(&(20..84).collect::<Vec<u8>>()));
    let ts = tools::encode("testsrc2=size=64x64:rate=25", 10, &["-x264-params", &params]);
    let (output, checked) = check(&ts);
    eprintln!("listor: {checked:?}");
    let pps = &output.pictures()[0].pps;
    assert!(pps.scaling_matrix_present && pps.transform_8x8_mode);
    assert_eq!(pps.scaling.l4x4[0], ZIGZAG.map(|at| intra[at]));
    assert_eq!(pps.scaling.l4x4[3], ZIGZAG.map(|at| inter[at]));
    // The chroma lists inherit those of luma (table 7-2).
    assert_eq!(pps.scaling.l4x4[2], pps.scaling.l4x4[0]);
    assert_eq!(pps.scaling.l4x4[5], pps.scaling.l4x4[3]);
    let mut eight = pps.scaling.l8x8[0];
    eight.sort();
    assert_eq!(eight.to_vec(), (20..84).collect::<Vec<u8>>());
}

#[test]
fn standardlistor_och_fler_format() {
    // cqm=jvt gives the default lists through the rule for lists that are not sent.
    let ts = tools::encode(SOURCE, 10, &["-x264-params", "cqm=jvt:bframes=1"]);
    let (output, _) = check(&ts);
    let pps = &output.pictures()[0].pps;
    assert!(pps.scaling_matrix_present);
    assert_eq!(pps.scaling.l4x4[1][..4], [6, 13, 13, 20]);
    assert_eq!(pps.scaling.l8x8[1][60..], [32, 33, 33, 35]);
    // 4:4:4 with twelve lists, and ten bits.
    let ts = tools::encode(SOURCE, 10, &["-pix_fmt", "yuv444p", "-x264-params", "cqm=jvt:bframes=1"]);
    let (output, _) = check(&ts);
    let picture = output.pictures()[0];
    assert_eq!((picture.sps.profile_idc, picture.sps.chroma_format_idc), (244, 3));
    assert_eq!(picture.pps.scaling.l8x8[4][..4], [6, 10, 10, 13]);
    let ts = tools::encode(SOURCE, 10, &["-pix_fmt", "yuv422p10le", "-x264-params", "bframes=1"]);
    let (output, _) = check(&ts);
    let sps = &output.pictures()[0].sps;
    assert_eq!((sps.profile_idc, sps.chroma_format_idc, sps.bit_depth_luma, sps.bit_depth_chroma), (122, 2, 10, 10));
}
