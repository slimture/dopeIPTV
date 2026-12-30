//! Streams written by hand from the standard, for what libx264
//! never does. What must come out is derived from the standard and is
//! written as text in each test; FFmpeg decodes the same stream as a check.
use crate::probe::{self, Pic, Script};
use crate::tools::{self, Output};
use crate::writer::{self, Mb};
use crate::x264;
use dopeplayer::video::h264::slice::{Marking, Mmco, Modification, SliceHeader, SliceType};
use dopeplayer::video::h264::sps::Sps;
use dopeplayer::video::h264::{Picture, Structure, Trust};

#[test]
fn enkla_helbilder() {
    // Two references: picture 1 drops out when picture 4 is decoded.
    let pics = vec![Pic::idr(), Pic::p(1, 4, 1), Pic::b(2, 2, 1, 1), Pic::p(2, 8, 2), Pic::b(3, 6, 2, 2)];
    let (shown, _) = probe::run(&Script::new(probe::sps(false, 2, 1), pics));
    assert_eq!(shown, "1; 3 1 2; 2 1; 5 2 4 4 2; 4 2 1");
}

#[test]
fn faltpar_med_p_falt() {
    // Each field has its place in the list: first one of the same parity as the one
    // being decoded, then alternating (8.2.4.2.5). Two frames fit.
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 2, 2).top(),
        Pic::p(1, 3, 3).bottom(),
        Pic::p(2, 4, 4).top(),
        Pic::p(2, 5, 3).bottom(),
    ];
    let (shown, output) = probe::run(&Script::new(probe::sps(true, 2, 0), pics));
    assert_eq!(shown, "1 / 2 1; 3 1 2 / 4 2 3 1; 5 3 4 1 2 / 6 4 5 3");
    let pictures = output.pictures();
    assert!(pictures.iter().all(|p| p.second_field == (p.structure == Structure::Bottom)));
    assert_eq!(pictures.iter().map(|p| p.id).collect::<Vec<_>>(), [0, 0, 1, 1, 2, 2]);
    assert!(output.shown().iter().all(|s| s.field_coded && !s.bottom_field_first()));
}

#[test]
fn faltpar_med_b_falt() {
    // B fields order their lists by picture order (8.2.4.2.4). Pictures 9
    // and 10 are a B pair that is itself a reference: the second field has
    // the first in its lists.
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 8, 2).top(),
        Pic::p(1, 9, 3).bottom(),
        Pic::b(2, 4, 4, 4).top(),
        Pic::b(2, 5, 4, 4).bottom(),
        Pic::p(2, 16, 4).top(),
        Pic::p(2, 17, 5).bottom(),
        Pic::b(3, 12, 6, 6).top().used(),
        Pic::b(3, 13, 5, 5).bottom().used(),
    ];
    let (shown, output) = probe::run(&Script::new(probe::sps(true, 3, 1), pics));
    let frames = [
        "1 / 2 1",
        "5 1 2 3 4 3 4 1 2 / 6 2 1 4 3 4 3 2 1",
        "3 1 2 / 4 2 3 1",
        "9 3 4 1 2 7 8 7 8 3 4 1 2 / 10 4 9 8 3 7 8 7 4 9 3",
        "7 3 4 1 2 / 8 4 7 2 3 1",
    ];
    assert_eq!(shown, frames.join("; "));
    let orders: Vec<i32> = output.pictures().iter().map(|p| p.poc[usize::from(p.structure == Structure::Bottom)]).collect();
    assert_eq!(orders, [0, 1, 8, 9, 4, 5, 16, 17, 12, 13]);
}

#[test]
fn helbilder_och_faltpar_om_vartannat() {
    // A frame fetches each row from the field the row belongs to, and a field
    // sees a frame as two fields.
    let pics = vec![
        Pic::idr(),
        Pic::p(1, 2, 2).top(),
        Pic::p(1, 3, 3).bottom(),
        Pic::p(2, 4, 2),
        Pic::p(3, 8, 4).top(),
        Pic::p(3, 9, 5).bottom(),
        Pic::b(4, 6, 3, 3),
    ];
    let (shown, _) = probe::run(&Script::new(probe::sps(true, 3, 1), pics));
    let frames = ["1", "2 1 1 / 3 1 2 1", "4 2 1 / 4 3 1", "7 4 2 5 5 4 2 / 7 4 3 6 6 4 3", "5 4 4 2 3 / 6 4 5 3 4 2"];
    assert_eq!(shown, frames.join("; "));
}

#[test]
fn ensamt_falt_bland_faltpar() {
    // Picture 3 is a top field that never gets a bottom one. The fields after
    // it can fetch from it as from any field.
    let pics =
        vec![Pic::idr().top(), Pic::p(0, 1, 1).bottom(), Pic::p(1, 2, 2).top(), Pic::p(2, 4, 3).top(), Pic::p(2, 5, 4).bottom()];
    let script = Script::new(probe::sps(true, 3, 0), pics);
    let (ours, output) = probe::ours(&script);
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / -; 4 3 2 1 / 5 2 4 3 1");
    let lone = output.shown()[1];
    assert_eq!((lone.poc, lone.field_coded, lone.bottom_field_first()), ([Some(2), None], true, false));
    // FFmpeg never shows a lone field, but keeps it as a reference.
    let paired: Vec<_> = ours.into_iter().filter(|rows| rows.iter().all(Option::is_some)).collect();
    let theirs = probe::seen(&script, &script.stream());
    assert!(probe::same(&paired, &theirs), "FFmpeg: {}", probe::text(&theirs));
}

#[test]
fn ensamt_falt_fore_helbild() {
    // Picture 5 is a lone top field. Frames cannot fetch from it
    // (8.2.4.2.1), but it counts in the sliding window, and fields can
    // fetch from it. Here there is no reference beyond the standard: FFmpeg
    // puts the field in the list of the frames and then calls it missing.
    let pics = vec![
        Pic::idr(),
        Pic::p(1, 2, 2).top(),
        Pic::p(1, 3, 3).bottom(),
        Pic::p(2, 4, 2),
        Pic::p(3, 6, 4).top(),
        Pic::p(4, 8, 2),
        Pic::p(5, 10, 5).top(),
        Pic::p(5, 11, 4).bottom(),
    ];
    let (ours, _) = probe::ours(&Script::new(probe::sps(true, 3, 0), pics));
    let frames = ["1", "2 1 1 / 3 1 2 1", "4 2 1 / 4 3 1", "5 4 4 2 3 / -", "6 4 2 / 6 4 3", "7 6 6 5 4 4 / 8 6 7 6 5"];
    assert_eq!(probe::text(&ours), frames.join("; "));
}

#[test]
fn langa_referenser_och_alla_operationer() {
    // Picture 1 is a long-term reference from the start. Then one operation at a time.
    let pics = vec![
        Pic { marking: Marking::Idr { no_output_of_prior_pics: false, long_term_reference: true }, ..Pic::idr() },
        Pic::p(1, 2, 1),
        // 4: three long-term indices. 3: picture 2 becomes long-term with index 1.
        Pic::p(2, 4, 2).mmco(&[Mmco::MaxLongIndex(3), Mmco::ShortToLong(0, 1)]),
        // 6: the picture itself becomes long-term with index 2.
        Pic::p(3, 6, 3).mmco(&[Mmco::CurrentToLong(2)]),
        // 2: long-term picture 2 is released. 1: short-term picture 3 is released.
        Pic::p(4, 8, 4).mmco(&[Mmco::ForgetLong(1), Mmco::ForgetShort(1)]),
        // 4: only index 0 may remain, so picture 4 is released.
        Pic::p(5, 10, 3).mmco(&[Mmco::MaxLongIndex(1)]),
        // 3: picture 5 takes over index 0 from picture 1.
        Pic::p(6, 12, 3).mmco(&[Mmco::ShortToLong(1, 0)]),
        // 5: everything is released, and the picture counts as number 0 with picture order 0.
        Pic::p(7, 14, 3).mmco(&[Mmco::Reset]),
        Pic::p(1, 2, 1),
    ];
    let (shown, output) = probe::run(&Script::new(probe::sps(false, 4, 0), pics));
    assert_eq!(shown, "1; 2 1; 3 2 1; 4 3 1 2; 5 3 1 2 4; 6 5 1 4; 7 6 5 1; 8 7 6 5; 9 8");
    assert_eq!(output.frontend.overflows(), 0);
}

#[test]
fn langa_referenser_i_falt() {
    // Fields are numbered 2n+1 for the same parity as the one being decoded and 2n for
    // the other parity, both short-term (PicNum) and long-term (LongTermPicNum).
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        // Both fields in the first picture become long-term with index 0.
        Pic::p(1, 2, 2).top().mmco(&[Mmco::MaxLongIndex(1), Mmco::ShortToLong(1, 0), Mmco::ShortToLong(2, 0)]),
        // The top one of them is released again: it has number 0 seen from a bottom field.
        Pic::p(1, 3, 3).bottom().mmco(&[Mmco::ForgetLong(0)]),
        Pic::p(2, 4, 3).top(),
        // The picture with frame_num 1 becomes long-term with index 1.
        Pic::p(2, 5, 4).bottom().mmco(&[Mmco::MaxLongIndex(2), Mmco::ShortToLong(1, 1), Mmco::ShortToLong(2, 1)]),
        // Full: the only short-term picture falls out of the window after picture 7.
        Pic::p(3, 6, 5).top(),
        // Only index 0 may remain.
        Pic::p(3, 7, 4).bottom().mmco(&[Mmco::MaxLongIndex(1)]),
        Pic::p(4, 8, 3).top(),
        Pic::p(4, 9, 4).bottom(),
    ];
    let (shown, output) = probe::run(&Script::new(probe::sps(true, 3, 0), pics));
    let frames = ["1 / 2 1", "3 1 2 / 4 3 2 1", "5 3 4 2 / 6 4 5 3 2", "7 5 6 3 2 4 / 8 7 2 3 4", "9 7 8 2 / 10 8 9 7 2"];
    assert_eq!(shown, frames.join("; "));
    assert_eq!(output.frontend.overflows(), 0);
}

#[test]
fn operationer_pa_bildens_egna_falt() {
    // The second field releases its first field (picture 6) or a field in
    // another picture (picture 8). A picture with only one field left exists for fields
    // but not for frames.
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 2, 2).top(),
        Pic::p(1, 3, 3).bottom(),
        Pic::p(2, 4, 4).top().mmco(&[Mmco::MaxLongIndex(1), Mmco::ShortToLong(1, 0), Mmco::ShortToLong(2, 0)]),
        Pic::p(2, 5, 5).bottom().mmco(&[Mmco::ForgetShort(0)]),
        Pic::p(3, 6, 5).top(),
        Pic::p(3, 7, 6).bottom().mmco(&[Mmco::ForgetShort(1)]),
        Pic::p(4, 8, 3),
    ];
    let (shown, _) = probe::run(&Script::new(probe::sps(true, 4, 0), pics));
    let frames = ["1 / 2 1", "3 1 2 / 4 2 3 1", "5 3 4 1 2 / 6 2 5 1 4 3", "7 1 6 2 3 4 / 8 6 7 2 1 4 3", "9 7 1 3 / 9 8 2 4"];
    assert_eq!(shown, frames.join("; "));
}

#[test]
fn langt_faltpar_dar_andra_faltet_sager_det() {
    // When the first field in a pair is a long-term reference the second must say
    // the same with operation 6 (7.4.3.3), and then both fields are long-term
    // (8.2.5.4.6). Here there is no reference beyond the standard: FFmpeg
    // releases the first field when the second comes with operation 6.
    let long = Marking::Idr { no_output_of_prior_pics: false, long_term_reference: true };
    // The first picture is long-term from the start.
    let pics = vec![
        Pic { marking: long, ..Pic::idr() }.top(),
        Pic::p(0, 1, 1).bottom().mmco(&[Mmco::CurrentToLong(0)]),
        Pic::p(1, 8, 2).top(),
        Pic::p(1, 9, 3).bottom(),
    ];
    let (ours, _) = probe::ours(&Script::new(probe::sps(true, 4, 1), pics));
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / 4 3 2 1");
    // A pair becomes long-term when it is decoded (pictures 5 and 6).
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 2, 2).top().mmco(&[Mmco::MaxLongIndex(1), Mmco::ShortToLong(1, 0), Mmco::ShortToLong(2, 0)]),
        Pic::p(1, 3, 3).bottom().mmco(&[Mmco::ForgetLong(0)]),
        Pic::p(2, 4, 3).top().mmco(&[Mmco::MaxLongIndex(2), Mmco::CurrentToLong(1)]),
        Pic::p(2, 5, 4).bottom().mmco(&[Mmco::CurrentToLong(1)]),
        Pic::p(3, 6, 5).top(),
        Pic::p(3, 7, 4).bottom(),
    ];
    let (ours, _) = probe::ours(&Script::new(probe::sps(true, 3, 0), pics));
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / 4 3 2 1; 5 3 4 2 / 6 4 3 2 5; 7 3 4 5 2 6 / 8 7 2 5 6");
    // The second field first makes the first one long-term (operation 3) and then itself.
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 2, 2).top(),
        Pic::p(1, 3, 3).bottom().mmco(&[Mmco::MaxLongIndex(1), Mmco::ShortToLong(0, 0), Mmco::CurrentToLong(0)]),
        Pic::p(2, 4, 4).top(),
        Pic::p(2, 5, 5).bottom(),
        Pic::p(3, 6, 3),
    ];
    let (ours, _) = probe::ours(&Script::new(probe::sps(true, 4, 0), pics));
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / 4 2 3 1; 5 1 2 3 4 / 6 2 5 1 4 3; 7 5 1 3 / 7 6 2 4");
}

#[test]
fn andrade_listor_over_nummergransen() {
    // frame_num wraps after 16 pictures, and the changes in the list
    // count past the limit in both directions (8.2.4.3.1).
    let mut pics = vec![Pic::idr()];
    let mut frames = vec!["1".to_string()];
    for n in 2..=16u32 {
        pics.push(Pic::p(n - 1, 2 * (n as i32 - 1), (n - 1).min(4) as u8));
        frames.push((n.saturating_sub(4).max(1)..=n).rev().map(|n| n.to_string()).collect::<Vec<_>>().join(" "));
    }
    // Picture 17 has frame_num 0: 0 - 3 becomes 13, then 14, then 12.
    pics.push(Pic::p(0, 32, 4).change(0, &[Modification::Subtract(2), Modification::Add(0), Modification::Subtract(1)]));
    frames.push("17 14 15 13 16".into());
    // Picture 18 has frame_num 1: 1 - 2 becomes 15, and 15 + 16 becomes 15 again.
    // The same picture is then in two places.
    pics.push(Pic::p(1, 34, 4).change(0, &[Modification::Subtract(1), Modification::Add(15)]));
    frames.push("18 16 16 17 15".into());
    let (shown, _) = probe::run(&Script::new(probe::sps(false, 4, 0), pics));
    assert_eq!(shown, frames.join("; "));
}

#[test]
fn b_falt_med_langa_referenser_och_andrade_listor() {
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 8, 2).top().mmco(&[Mmco::MaxLongIndex(1), Mmco::ShortToLong(1, 0), Mmco::ShortToLong(2, 0)]),
        Pic::p(1, 9, 3).bottom(),
        Pic::p(2, 16, 4).top(),
        Pic::p(2, 17, 5).bottom(),
        // Long-term number 1 is the top field in picture 1; short-term number 7 - 5 = 2
        // is the bottom field in the picture with frame_num 1.
        Pic::b(3, 12, 6, 6).top().change(0, &[Modification::LongTerm(1)]).change(1, &[Modification::Subtract(4)]),
        Pic::b(3, 13, 2, 2).bottom(),
    ];
    let (shown, _) = probe::run(&Script::new(probe::sps(true, 4, 1), pics));
    let frames = ["1 / 2 1", "3 1 2 / 4 3 2 1", "7 1 3 4 5 6 2 4 5 6 3 1 2 / 8 4 3 6 5", "5 3 4 1 2 / 6 4 5 3 2 1"];
    assert_eq!(shown, frames.join("; "));
}

#[test]
fn lika_listor_byter_plats_pa_de_tva_forsta() {
    // When everything is before the B picture, list 1 becomes the same as list 0, and then
    // its first two places are swapped, before the truncation (8.2.4.2.3).
    let long = Marking::Idr { no_output_of_prior_pics: false, long_term_reference: true };
    let pics = vec![
        Pic { marking: long, ..Pic::idr() },
        Pic::p(1, 4, 1),
        Pic::p(2, 8, 2),
        Pic::b(3, 12, 3, 3),
        Pic::b(3, 10, 2, 1),
        Pic::b(3, 6, 1, 2),
    ];
    let (shown, _) = probe::run(&Script::new(probe::sps(false, 3, 3), pics));
    assert_eq!(shown, "1; 2 1; 6 2 3 2; 3 2 1; 5 3 2 2; 4 3 2 1 2 3 1");
}

/// The picture order of each decoded picture: the field's own, or top and
/// bottom for a frame.
fn orders(output: &Output) -> Vec<Vec<i32>> {
    let own = |p: &Picture| match p.structure {
        Structure::Frame => p.poc.to_vec(),
        Structure::Top => vec![p.poc[0]],
        Structure::Bottom => vec![p.poc[1]],
    };
    output.pictures().into_iter().map(own).collect()
}

#[test]
fn bildordning_typ_1_i_helbilder() {
    // The picture order is computed from frame_num (8.2.1.2): the reference pictures go
    // in a cycle of +4 and +8, and other pictures are 2 before.
    let sps = Sps {
        pic_order_cnt_type: 1,
        offset_for_non_ref_pic: -2,
        offset_for_top_to_bottom_field: 1,
        offset_for_ref_frame: vec![4, 8],
        ..probe::sps(false, 2, 1)
    };
    let mut pics = vec![
        Pic::idr(),
        // delta_pic_order_cnt[ 1 ] moves only the bottom field: 4 + 1 + 2 = 7.
        Pic::p(1, 0, 1).delta(2),
        Pic::b(2, 0, 1, 1),
        Pic::p(2, 0, 2),
        // delta_pic_order_cnt[ 0 ] moves the picture: 12 - 2 - 3 = 7. Here
        // the bottom field comes before the top one: 7 + 1 - 2 = 6.
        Pic::b(3, -3, 2, 2).delta(-2),
        Pic::b(3, 0, 2, 2),
        Pic::p(3, 2, 2),
    ];
    // frame_num wraps, and FrameNumOffset keeps the count.
    pics.extend((4..18).map(|n| Pic::p(n % 16, 0, 2)));
    pics.extend([Pic::b(2, 0, 2, 2), Pic::p(2, 0, 2)]);
    let script = Script::new(sps, pics);
    let (shown, output) = probe::run(&script);
    let first = ["1", "3 1 2", "2 1", "5 2 4 4 2", "6 2 4 4 2", "4 2 1", "7 4 2", "8 7 4"];
    let mut frames: Vec<String> = first.map(String::from).to_vec();
    frames.extend((9..=20).map(|n| format!("{n} {} {}", n - 1, n - 2)));
    frames.extend(["22 20 21 21 20", "21 20 19", "23 21 20"].map(String::from));
    assert_eq!(shown, frames.join("; "));
    let mut tops = vec![0, 4, 2, 12, 7, 10, 18];
    // absFrameNum 4 to 17: twelve per cycle, and 4 or 12 into the cycle.
    tops.extend((4..18).map(|n| 12 * ((n - 1) / 2) + if n % 2 == 1 { 4 } else { 12 }));
    tops.extend([98, 108]);
    let mut expected: Vec<Vec<i32>> = tops.iter().map(|&top| vec![top, top + 1]).collect();
    (expected[1][1], expected[4][1]) = (7, 6);
    assert_eq!(orders(&output), expected);
    let first: Vec<bool> = output.shown().iter().map(|s| s.bottom_field_first()).collect();
    assert_eq!(first.iter().position(|&bottom| bottom), Some(3));
    assert_eq!(first.iter().filter(|&&bottom| bottom).count(), 1);
    let mut checked = x264::Checked::default();
    x264::memory(&output, &tools::debug(&script.stream(), "h264"), &mut checked);
    assert_eq!(checked.dpb, output.pictures().iter().map(|p| p.slices.len()).sum::<usize>());
}

#[test]
fn bildordning_typ_1_i_falt() {
    let sps = Sps {
        pic_order_cnt_type: 1,
        offset_for_non_ref_pic: -4,
        offset_for_top_to_bottom_field: 1,
        offset_for_ref_frame: vec![8],
        ..probe::sps(true, 2, 1)
    };
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 0, 1).bottom(),
        Pic::p(1, 0, 2).top(),
        Pic::p(1, 0, 3).bottom(),
        Pic::b(2, 0, 4, 4).top(),
        Pic::b(2, 0, 4, 4).bottom(),
        Pic::p(2, 2, 4).top(),
        Pic::p(2, 2, 3).bottom(),
    ];
    let (shown, output) = probe::run(&Script::new(sps, pics));
    let frames = ["1 / 2 1", "5 1 2 3 4 3 4 1 2 / 6 2 1 4 3 4 3 2 1", "3 1 2 / 4 2 3 1", "7 3 4 1 2 / 8 4 7 3"];
    assert_eq!(shown, frames.join("; "));
    assert_eq!(orders(&output).concat(), [0, 1, 8, 9, 4, 5, 18, 19]);
}

#[test]
fn bildordning_typ_2_i_falt() {
    // The picture order is the decoding order: twice the picture's number in
    // the count of the references, and one less for other pictures (8.2.1.3).
    let mut pics = vec![Pic::idr().top(), Pic::p(0, 0, 1).bottom()];
    let mut frames = vec!["1 / 2 1".to_string()];
    let mut expected = vec![0, 0];
    // The top field in the latest reference pair.
    let mut last = 1;
    for n in 1..=20u32 {
        let top = pics.len() + 1;
        pics.extend([Pic::p(n % 16, 0, 2).top(), Pic::p(n % 16, 0, 3).bottom()]);
        frames.push(format!("{top} {last} {} / {} {} {top} {last}", last + 1, top + 1, last + 1));
        expected.extend([2 * n as i32; 2]);
        last = top;
        if n % 4 == 0 {
            // A pair that is not a reference has the frame_num of the next reference picture.
            let top = pics.len() + 1;
            pics.extend([Pic::p((n + 1) % 16, 0, 2).top().unused(), Pic::p((n + 1) % 16, 0, 2).bottom().unused()]);
            frames.push(format!("{top} {last} {} / {} {} {last}", last + 1, top + 1, last + 1));
            expected.extend([2 * n as i32 + 1; 2]);
        }
    }
    let sps = Sps { pic_order_cnt_type: 2, ..probe::sps(true, 2, 0) };
    let (shown, output) = probe::run(&Script::new(sps, pics));
    assert_eq!(shown, frames.join("; "));
    assert_eq!(orders(&output).concat(), expected);
}

#[test]
fn luckor_i_frame_num() {
    // The stream may skip numbers. The missing pictures take up places in
    // the window (8.2.5.2) and are in the P lists, but not in the B lists
    // when the picture order is of type 0. The blocks fetch only from pictures
    // that exist.
    let pics = |b: Pic| {
        vec![
            Pic::idr(),
            Pic::p(1, 2, 1),
            Pic::p(2, 4, 2),
            // Numbers 3 and 4 are missing: the list is [4, 3, picture 3].
            Pic::p(5, 10, 3).only(&[2], &[]),
            Pic::p(6, 12, 3).only(&[0], &[]),
            b,
            Pic::p(7, 14, 3).only(&[0, 1], &[]),
        ]
    };
    let sps = Sps { gaps_in_frame_num_value_allowed: true, ..probe::sps(false, 3, 1) };
    let (ours, output) = probe::ours(&Script::new(sps.clone(), pics(Pic::b(7, 11, 2, 2))));
    assert_eq!(probe::text(&ours), "1; 2 1; 3 2 1; 4 3; 6 4 5 5 4; 5 4; 7 5 4");
    let pictures = output.pictures();
    assert_eq!(pictures.iter().map(|p| p.gap).collect::<Vec<_>>(), [0, 0, 0, 2, 0, 0, 0]);
    // The missing pictures are visible among the references, without a surface.
    let missing = |n: usize| pictures[n].refs.iter().filter(|f| f.non_existing).map(|f| f.frame_num).collect::<Vec<_>>();
    assert_eq!([missing(3), missing(4), missing(5), missing(6)], [vec![3, 4], vec![3, 4], vec![4], vec![4]]);
    let numbers = |n: usize| -> Vec<_> {
        let list = &pictures[n].slices[1].ref_lists[0];
        list.iter().map(|e| e.map(|e| pictures[n].refs[usize::from(e.index)].frame_num)).collect()
    };
    assert_eq!(numbers(3), [Some(4), Some(3), Some(2)]);
    assert_eq!((output.frontend.losses, output.shown().len()), (0, 7));
    assert!(output.shown().iter().all(|s| s.trust == Trust::Safe));
    // FFmpeg makes real pictures of the missing ones and puts them
    // in the B lists too. Without the block in that place we agree.
    let (shown, _) = probe::run(&Script::new(sps, pics(Pic::b(7, 11, 2, 2).only(&[0], &[0, 1]))));
    assert_eq!(shown, "1; 2 1; 3 2 1; 4 3; 6 4 5 4; 5 4; 7 5 4");
}

#[test]
fn luckor_med_bildordning_typ_1() {
    // With picture order of type 1 the missing pictures get a picture order,
    // and are then in the B lists too: [no. 4, no. 3, picture 4] and reversed.
    let sps = Sps {
        pic_order_cnt_type: 1,
        offset_for_non_ref_pic: -2,
        offset_for_ref_frame: vec![4],
        gaps_in_frame_num_value_allowed: true,
        ..probe::sps(false, 3, 1)
    };
    let pics = vec![
        Pic::idr(),
        Pic::p(1, 0, 1),
        Pic::p(2, 0, 2),
        Pic::p(5, 0, 3).only(&[2], &[]),
        Pic::b(6, 0, 3, 3).only(&[2], &[0]),
        Pic::p(6, 0, 3).only(&[0], &[]),
    ];
    let (shown, output) = probe::run(&Script::new(sps, pics));
    assert_eq!(shown, "1; 2 1; 3 2 1; 5 4 4; 4 3; 6 4");
    assert_eq!(orders(&output).iter().map(|o| o[0]).collect::<Vec<_>>(), [0, 4, 8, 20, 18, 24]);
    let b = output.pictures()[4];
    let gaps: Vec<_> = b.refs.iter().filter(|f| f.non_existing).map(|f| (f.frame_num, f.fields[0].poc)).collect();
    assert_eq!(gaps, [(3, 12), (4, 16)]);
}

#[test]
fn bildordning_och_frame_num_gar_runt() {
    // I P B P B ... with 16 as the limit for both pic_order_cnt_lsb and
    // frame_num. P picture k is picture 2k and the B picture before it picture 2k+1.
    let mut pics = vec![Pic::idr()];
    let mut frames = vec!["1".to_string()];
    for k in 1..=40i32 {
        let (p, before) = (2 * k, (2 * k - 2).max(1));
        pics.push(Pic::p(k as u32 % 16, 4 * k % 16, if k == 1 { 1 } else { 2 }));
        pics.push(Pic::b((k as u32 + 1) % 16, (4 * k - 2) % 16, 2, 2));
        frames.push(format!("{} {before} {p} {p} {before}", p + 1));
        frames.push(if k == 1 { "2 1".into() } else { format!("{p} {before} {}", (before - 2).max(1)) });
    }
    let sps = Sps { log2_max_pic_order_cnt_lsb: 4, ..probe::sps(false, 2, 1) };
    let script = Script::new(sps, pics);
    let (shown, output) = probe::run(&script);
    assert_eq!(shown, frames.join("; "));
    let expected: Vec<i32> = std::iter::once(0).chain((1..=40).flat_map(|k| [4 * k, 4 * k - 2])).collect();
    assert_eq!(orders(&output), expected.iter().map(|&order| vec![order; 2]).collect::<Vec<_>>());
    let mut checked = x264::Checked::default();
    x264::memory(&output, &tools::debug(&script.stream(), "h264"), &mut checked);
}

#[test]
fn bild_fore_idr_bilden_i_visningsordning() {
    // pic_order_cnt_lsb 62 of 64 right after 4 is two steps back: -2.
    let pics = vec![Pic::idr(), Pic::p(1, 4, 1), Pic::b(2, 62, 2, 2)];
    let (shown, output) = probe::run(&Script::new(probe::sps(false, 2, 2), pics));
    assert_eq!(shown, "3 1 2 2 1; 1; 2 1");
    assert_eq!(orders(&output), [[0, 0], [4, 4], [-2, -2]]);
}

#[test]
fn idr_bild_som_kastar_det_som_inte_visats() {
    // no_output_of_prior_pics_flag: pictures 2 and 3 are waiting to be shown when
    // picture 4 comes, and must then go without being shown (C.4.4). Here there is
    // no reference beyond the standard: FFmpeg shows them anyway.
    let quiet = Marking::Idr { no_output_of_prior_pics: true, long_term_reference: false };
    let pics = vec![
        Pic::idr(),
        Pic::p(1, 8, 1),
        Pic::b(2, 4, 1, 1),
        Pic { marking: quiet, idr_pic_id: 1, ..Pic::idr() },
        Pic::p(1, 4, 1),
    ];
    let (ours, output) = probe::ours(&Script::new(probe::sps(false, 2, 2), pics));
    assert_eq!(probe::text(&ours), "1; 4; 5 4");
    assert!(output.pictures().iter().all(|p| p.trust == Trust::Safe));
}

#[test]
fn slut_pa_sekvensen_och_nollstallning() {
    // At the end of a sequence (NAL type 10) everything waiting is shown, and
    // likewise before a picture with operation 5, which then counts from zero.
    let pics = |last: Pic| {
        vec![
            Pic::idr(),
            Pic::p(1, 8, 1),
            Pic::b(2, 4, 1, 1),
            Pic { before: vec![writer::end_of_sequence()], idr_pic_id: 1, ..Pic::idr() },
            Pic::p(1, 8, 1),
            Pic::b(2, 4, 1, 1),
            Pic::p(2, 12, 2).mmco(&[Mmco::Reset]),
            Pic::p(1, 8, 1),
            last,
        ]
    };
    let (shown, output) = probe::run(&Script::new(probe::sps(false, 2, 2), pics(Pic::p(2, 12, 2))));
    assert_eq!(shown, "1; 3 1 2; 2 1; 4; 6 4 5; 5 4; 7 5 4; 8 7; 9 8 7");
    assert_eq!(orders(&output).iter().map(|o| o[0]).collect::<Vec<_>>(), [0, 8, 4, 0, 8, 4, 12, 8, 12]);
    let new: Vec<bool> = output.pictures().iter().map(|p| p.new_sequence).collect();
    assert_eq!(new, [true, false, false, false, false, false, false, false, false]);
    // A B picture after the reset sees picture 7 with picture order 0, before
    // itself (8.2.1, note 1). Here there is no reference beyond the standard:
    // FFmpeg orders the lists by the picture's old picture order.
    let (ours, _) = probe::ours(&Script::new(probe::sps(false, 2, 2), pics(Pic::b(2, 4, 1, 1))));
    assert_eq!(probe::text(&ours), "1; 3 1 2; 2 1; 4; 6 4 5; 5 4; 7 5 4; 9 7 8; 8 7");
}

#[test]
fn falt_som_inte_bildar_par() {
    // Two fields are a pair only if both are references or neither of them
    // is (3.36, 3.37). Picture 3 is a top field that is not a reference
    // and picture 4 a bottom one that is, with the same frame_num: they are shown
    // separately, and picture 4 remains as a lone field to fetch from.
    // Here there is no reference beyond the standard: FFmpeg does not accept
    // reference and non-reference in the same picture.
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 2, 2).top().unused(),
        Pic::p(1, 3, 2).bottom(),
        Pic::p(2, 4, 3).top(),
        Pic::p(2, 5, 4).bottom(),
    ];
    let (ours, output) = probe::ours(&Script::new(probe::sps(true, 3, 0), pics));
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / -; - / 4 2 1; 5 1 4 2 / 6 4 5 2 1");
    assert_eq!(output.pictures().iter().map(|p| p.second_field).collect::<Vec<_>>(), [false, true, false, false, false, true]);
    assert_eq!(output.shown()[2].bottom_field_first(), true);
    // Two top fields in a row are not a pair either.
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        Pic::p(1, 2, 2).top().unused(),
        Pic::p(1, 4, 2).top().unused(),
        Pic::p(1, 6, 2).top(),
        Pic::p(1, 7, 3).bottom(),
    ];
    let (ours, output) = probe::ours(&Script::new(probe::sps(true, 3, 0), pics));
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / -; 4 1 2 / -; 5 1 2 / 6 2 5 1");
    assert_eq!(output.pictures().iter().map(|p| p.id).collect::<Vec<_>>(), [0, 0, 1, 2, 3, 3]);
}

#[test]
fn extra_kopior_av_bilden_hoppas_over() {
    // Pictures 2 and 3 come once more as "redundant pictures", with
    // other content and other lists. Only the first copies apply.
    let mut script = Script::new(probe::sps(false, 2, 0), vec![Pic::idr(), Pic::p(1, 2, 1), Pic::p(2, 4, 2), Pic::p(3, 6, 2)]);
    script.pps.redundant_pic_cnt_present = true;
    for number in [1, 2] {
        let copy = |(mut header, mb): (SliceHeader, Mb)| {
            header.redundant_pic_cnt = 1;
            header.modifications[0] = if header.slice_type == SliceType::P { vec![Modification::Subtract(1)] } else { Vec::new() };
            writer::slice(&header, &script.sps, &script.pps, if let Mb::Pcm(_) = mb { Mb::Pcm(99) } else { mb })
        };
        script.pics[number + 1].before = script.slices(number).into_iter().map(copy).collect();
    }
    let (ours, output) = probe::ours(&script);
    assert_eq!(probe::text(&ours), "1; 2 1; 3 2 1; 4 3 2");
    // FFmpeg shows the same pictures. The copies end up in packets of their own there,
    // and it complains that those packets give no picture.
    let (theirs, complaints) = probe::seen_anyway(&script, &script.stream());
    assert!(probe::same(&ours, &theirs), "FFmpeg: {}", probe::text(&theirs));
    let known = ["no frame!", "Decoding error", "Last message repeated"];
    assert!(complaints.lines().all(|line| known.iter().any(|k| line.contains(k))), "{complaints}");
    assert_eq!(output.pictures().iter().map(|p| p.slices.len()).collect::<Vec<_>>(), [3, 3, 3, 3]);
    assert!(output.pictures().iter().flat_map(|p| &p.slices).all(|s| s.header.redundant_pic_cnt == 0));
    assert_eq!((output.frontend.dropped, output.frontend.losses), (0, 0));
}
