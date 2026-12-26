//! Strömmar skrivna för hand efter standarden, för det som libx264
//! aldrig gör. Vad som ska komma ut är härlett ur standarden och står
//! som text i varje test; FFmpeg avkodar samma ström som kontroll.
use crate::probe::{self, Pic, Script};
use crate::tools::{self, Output};
use crate::writer::{self, Mb};
use crate::x264;
use dopeplayer::video::h264::slice::{Marking, Mmco, Modification, SliceHeader, SliceType};
use dopeplayer::video::h264::sps::Sps;
use dopeplayer::video::h264::{Picture, Structure, Trust};

#[test]
fn enkla_helbilder() {
    // Två referenser: bild 1 faller bort när bild 4 är avkodad.
    let pics = vec![Pic::idr(), Pic::p(1, 4, 1), Pic::b(2, 2, 1, 1), Pic::p(2, 8, 2), Pic::b(3, 6, 2, 2)];
    let (shown, _) = probe::run(&Script::new(probe::sps(false, 2, 1), pics));
    assert_eq!(shown, "1; 3 1 2; 2 1; 5 2 4 4 2; 4 2 1");
}

#[test]
fn faltpar_med_p_falt() {
    // Varje fält har sin plats i listan: först ett av samma slag som det
    // som avkodas, sedan vartannat (8.2.4.2.5). Två helbilder ryms.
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
    // B-fält ordnar sina listor efter bildordning (8.2.4.2.4). Bild 9
    // och 10 är ett B-par som själv är referens: det andra fältet har
    // det första i sina listor.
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
    // En helbild hämtar varje rad ur fältet raden hör till, och ett fält
    // ser en helbild som två fält.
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
    // Bild 3 är ett övre fält som aldrig får något nedre. Fälten efter
    // det kan hämta från det som från vilket fält som helst.
    let pics =
        vec![Pic::idr().top(), Pic::p(0, 1, 1).bottom(), Pic::p(1, 2, 2).top(), Pic::p(2, 4, 3).top(), Pic::p(2, 5, 4).bottom()];
    let script = Script::new(probe::sps(true, 3, 0), pics);
    let (ours, output) = probe::ours(&script);
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / -; 4 3 2 1 / 5 2 4 3 1");
    let lone = output.shown()[1];
    assert_eq!((lone.poc, lone.field_coded, lone.bottom_field_first()), ([Some(2), None], true, false));
    // FFmpeg visar aldrig ett ensamt fält, men har det kvar som referens.
    let paired: Vec<_> = ours.into_iter().filter(|rows| rows.iter().all(Option::is_some)).collect();
    let theirs = probe::seen(&script, &script.stream());
    assert!(probe::same(&paired, &theirs), "FFmpeg: {}", probe::text(&theirs));
}

#[test]
fn ensamt_falt_fore_helbild() {
    // Bild 5 är ett ensamt övre fält. Helbilder kan inte hämta från det
    // (8.2.4.2.1), men det räknas i det glidande fönstret, och fält kan
    // hämta från det. Här finns inget facit utöver standarden: FFmpeg
    // ställer fältet i helbildernas lista och kallar det sedan saknat.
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
    // Bild 1 är lång referens från början. Sedan en operation i taget.
    let pics = vec![
        Pic { marking: Marking::Idr { no_output_of_prior_pics: false, long_term_reference: true }, ..Pic::idr() },
        Pic::p(1, 2, 1),
        // 4: tre långa index. 3: bild 2 blir lång med index 1.
        Pic::p(2, 4, 2).mmco(&[Mmco::MaxLongIndex(3), Mmco::ShortToLong(0, 1)]),
        // 6: bilden själv blir lång med index 2.
        Pic::p(3, 6, 3).mmco(&[Mmco::CurrentToLong(2)]),
        // 2: långa bild 2 släpps. 1: korta bild 3 släpps.
        Pic::p(4, 8, 4).mmco(&[Mmco::ForgetLong(1), Mmco::ForgetShort(1)]),
        // 4: bara index 0 får finnas kvar, så bild 4 släpps.
        Pic::p(5, 10, 3).mmco(&[Mmco::MaxLongIndex(1)]),
        // 3: bild 5 tar över index 0 från bild 1.
        Pic::p(6, 12, 3).mmco(&[Mmco::ShortToLong(1, 0)]),
        // 5: allt släpps, och bilden räknas som nummer 0 med bildordning 0.
        Pic::p(7, 14, 3).mmco(&[Mmco::Reset]),
        Pic::p(1, 2, 1),
    ];
    let (shown, output) = probe::run(&Script::new(probe::sps(false, 4, 0), pics));
    assert_eq!(shown, "1; 2 1; 3 2 1; 4 3 1 2; 5 3 1 2 4; 6 5 1 4; 7 6 5 1; 8 7 6 5; 9 8");
    assert_eq!(output.frontend.overflows(), 0);
}

#[test]
fn langa_referenser_i_falt() {
    // Fält numreras 2n+1 för samma slag som det som avkodas och 2n för
    // det andra slaget, både korta (PicNum) och långa (LongTermPicNum).
    let pics = vec![
        Pic::idr().top(),
        Pic::p(0, 1, 1).bottom(),
        // Båda fälten i första bilden blir långa med index 0.
        Pic::p(1, 2, 2).top().mmco(&[Mmco::MaxLongIndex(1), Mmco::ShortToLong(1, 0), Mmco::ShortToLong(2, 0)]),
        // Det övre av dem släpps igen: det har nummer 0 sett från ett nedre fält.
        Pic::p(1, 3, 3).bottom().mmco(&[Mmco::ForgetLong(0)]),
        Pic::p(2, 4, 3).top(),
        // Bilden med frame_num 1 blir lång med index 1.
        Pic::p(2, 5, 4).bottom().mmco(&[Mmco::MaxLongIndex(2), Mmco::ShortToLong(1, 1), Mmco::ShortToLong(2, 1)]),
        // Fullt: den enda korta bilden faller ur fönstret efter bild 7.
        Pic::p(3, 6, 5).top(),
        // Bara index 0 får finnas kvar.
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
    // Andra fältet släpper sitt första fält (bild 6) eller ett fält i en
    // annan bild (bild 8). En bild med bara ett fält kvar finns för fält
    // men inte för helbilder.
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
    // När första fältet i ett par är lång referens ska det andra säga
    // samma sak med operation 6 (7.4.3.3), och då är båda fälten långa
    // (8.2.5.4.6). Här finns inget facit utöver standarden: FFmpeg
    // släpper det första fältet när det andra kommer med operation 6.
    let long = Marking::Idr { no_output_of_prior_pics: false, long_term_reference: true };
    // Första bilden är lång från början.
    let pics = vec![
        Pic { marking: long, ..Pic::idr() }.top(),
        Pic::p(0, 1, 1).bottom().mmco(&[Mmco::CurrentToLong(0)]),
        Pic::p(1, 8, 2).top(),
        Pic::p(1, 9, 3).bottom(),
    ];
    let (ours, _) = probe::ours(&Script::new(probe::sps(true, 4, 1), pics));
    assert_eq!(probe::text(&ours), "1 / 2 1; 3 1 2 / 4 3 2 1");
    // Ett par blir långt när det avkodas (bild 5 och 6).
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
    // Andra fältet gör först det första långt (operation 3) och sedan sig självt.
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
    // frame_num går runt efter 16 bilder, och ändringarna i listan
    // räknar förbi gränsen åt båda håll (8.2.4.3.1).
    let mut pics = vec![Pic::idr()];
    let mut frames = vec!["1".to_string()];
    for n in 2..=16u32 {
        pics.push(Pic::p(n - 1, 2 * (n as i32 - 1), (n - 1).min(4) as u8));
        frames.push((n.saturating_sub(4).max(1)..=n).rev().map(|n| n.to_string()).collect::<Vec<_>>().join(" "));
    }
    // Bild 17 har frame_num 0: 0 - 3 blir 13, sedan 14, sedan 12.
    pics.push(Pic::p(0, 32, 4).change(0, &[Modification::Subtract(2), Modification::Add(0), Modification::Subtract(1)]));
    frames.push("17 14 15 13 16".into());
    // Bild 18 har frame_num 1: 1 - 2 blir 15, och 15 + 16 blir 15 igen.
    // Samma bild får då stå på två platser.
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
        // Långa nummer 1 är övre fältet i bild 1; korta nummer 7 - 5 = 2
        // är nedre fältet i bilden med frame_num 1.
        Pic::b(3, 12, 6, 6).top().change(0, &[Modification::LongTerm(1)]).change(1, &[Modification::Subtract(4)]),
        Pic::b(3, 13, 2, 2).bottom(),
    ];
    let (shown, _) = probe::run(&Script::new(probe::sps(true, 4, 1), pics));
    let frames = ["1 / 2 1", "3 1 2 / 4 3 2 1", "7 1 3 4 5 6 2 4 5 6 3 1 2 / 8 4 3 6 5", "5 3 4 1 2 / 6 4 5 3 2 1"];
    assert_eq!(shown, frames.join("; "));
}

#[test]
fn lika_listor_byter_plats_pa_de_tva_forsta() {
    // När allt ligger före B-bilden blir lista 1 som lista 0, och då
    // byter dess två första plats, före avkortningen (8.2.4.2.3).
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

/// Bildordningen för varje avkodad bild: fältets egen, eller övre och
/// nedre för en helbild.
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
    // Bildordningen räknas ur frame_num (8.2.1.2): referensbilderna går
    // i en cykel om +4 och +8, och andra bilder ligger 2 före.
    let sps = Sps {
        pic_order_cnt_type: 1,
        offset_for_non_ref_pic: -2,
        offset_for_top_to_bottom_field: 1,
        offset_for_ref_frame: vec![4, 8],
        ..probe::sps(false, 2, 1)
    };
    let mut pics = vec![
        Pic::idr(),
        // delta_pic_order_cnt[ 1 ] flyttar bara det nedre fältet: 4 + 1 + 2 = 7.
        Pic::p(1, 0, 1).delta(2),
        Pic::b(2, 0, 1, 1),
        Pic::p(2, 0, 2),
        // delta_pic_order_cnt[ 0 ] flyttar bilden: 12 - 2 - 3 = 7. Här
        // kommer det nedre fältet före det övre: 7 + 1 - 2 = 6.
        Pic::b(3, -3, 2, 2).delta(-2),
        Pic::b(3, 0, 2, 2),
        Pic::p(3, 2, 2),
    ];
    // frame_num går runt, och FrameNumOffset håller räkningen.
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
    // absFrameNum 4 till 17: tolv per varv, och 4 eller 12 in i varvet.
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
    // Bildordningen är avkodningsordningen: två gånger bildens nummer i
    // referensernas räkning, och ett mindre för andra bilder (8.2.1.3).
    let mut pics = vec![Pic::idr().top(), Pic::p(0, 0, 1).bottom()];
    let mut frames = vec!["1 / 2 1".to_string()];
    let mut expected = vec![0, 0];
    // Övre fältet i det senaste referensparet.
    let mut last = 1;
    for n in 1..=20u32 {
        let top = pics.len() + 1;
        pics.extend([Pic::p(n % 16, 0, 2).top(), Pic::p(n % 16, 0, 3).bottom()]);
        frames.push(format!("{top} {last} {} / {} {} {top} {last}", last + 1, top + 1, last + 1));
        expected.extend([2 * n as i32; 2]);
        last = top;
        if n % 4 == 0 {
            // Ett par som inte är referens har nästa referensbilds frame_num.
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
    // Strömmen får hoppa över nummer. Bilderna som saknas tar plats i
    // fönstret (8.2.5.2) och står i P-listorna, men inte i B-listorna
    // när bildordningen är av typ 0. Blocken hämtar bara från bilder
    // som finns.
    let pics = |b: Pic| {
        vec![
            Pic::idr(),
            Pic::p(1, 2, 1),
            Pic::p(2, 4, 2),
            // Nummer 3 och 4 saknas: listan är [4, 3, bild 3].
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
    // Bilderna som saknas syns bland referenserna, utan yta.
    let missing = |n: usize| pictures[n].refs.iter().filter(|f| f.non_existing).map(|f| f.frame_num).collect::<Vec<_>>();
    assert_eq!([missing(3), missing(4), missing(5), missing(6)], [vec![3, 4], vec![3, 4], vec![4], vec![4]]);
    let numbers = |n: usize| -> Vec<_> {
        let list = &pictures[n].slices[1].ref_lists[0];
        list.iter().map(|e| e.map(|e| pictures[n].refs[usize::from(e.index)].frame_num)).collect()
    };
    assert_eq!(numbers(3), [Some(4), Some(3), Some(2)]);
    assert_eq!((output.frontend.losses, output.shown().len()), (0, 7));
    assert!(output.shown().iter().all(|s| s.trust == Trust::Safe));
    // FFmpeg gör riktiga bilder av dem som saknas och ställer dem också
    // i B-listorna. Utan blocket på den platsen är vi överens.
    let (shown, _) = probe::run(&Script::new(sps, pics(Pic::b(7, 11, 2, 2).only(&[0], &[0, 1]))));
    assert_eq!(shown, "1; 2 1; 3 2 1; 4 3; 6 4 5 4; 5 4; 7 5 4");
}

#[test]
fn luckor_med_bildordning_typ_1() {
    // Med bildordning av typ 1 får bilderna som saknas en bildordning,
    // och står då också i B-listorna: [nr 4, nr 3, bild 4] och omvänt.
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
    // I P B P B ... med 16 som gräns för både pic_order_cnt_lsb och
    // frame_num. P-bild k är bild 2k och B-bilden före den bild 2k+1.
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
    // pic_order_cnt_lsb 62 av 64 strax efter 4 är två steg bakåt: -2.
    let pics = vec![Pic::idr(), Pic::p(1, 4, 1), Pic::b(2, 62, 2, 2)];
    let (shown, output) = probe::run(&Script::new(probe::sps(false, 2, 2), pics));
    assert_eq!(shown, "3 1 2 2 1; 1; 2 1");
    assert_eq!(orders(&output), [[0, 0], [4, 4], [-2, -2]]);
}

#[test]
fn idr_bild_som_kastar_det_som_inte_visats() {
    // no_output_of_prior_pics_flag: bild 2 och 3 väntar på att visas när
    // bild 4 kommer, och ska då bort utan att visas (C.4.4). Här finns
    // inget facit utöver standarden: FFmpeg visar dem ändå.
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
    // Vid slutet på en sekvens (NAL-typ 10) visas allt som väntar, och
    // likaså före en bild med operation 5, som sedan räknas från noll.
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
    // En B-bild efter nollställningen ser bild 7 med bildordning 0, före
    // sig själv (8.2.1, not 1). Här finns inget facit utöver standarden:
    // FFmpeg ordnar listorna efter bildens gamla bildordning.
    let (ours, _) = probe::ours(&Script::new(probe::sps(false, 2, 2), pics(Pic::b(2, 4, 1, 1))));
    assert_eq!(probe::text(&ours), "1; 3 1 2; 2 1; 4; 6 4 5; 5 4; 7 5 4; 9 7 8; 8 7");
}

#[test]
fn falt_som_inte_bildar_par() {
    // Två fält är ett par bara om båda är referenser eller ingen av dem
    // är det (3.36, 3.37). Bild 3 är ett övre fält som inte är referens
    // och bild 4 ett nedre som är det, med samma frame_num: de visas var
    // för sig, och bild 4 står kvar som ett ensamt fält att hämta från.
    // Här finns inget facit utöver standarden: FFmpeg tar inte emot
    // referens och icke-referens i samma bild.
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
    // Två övre fält i följd är inte heller något par.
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
    // Bild 2 och 3 kommer en gång till som "redundant pictures", med
    // annat innehåll och andra listor. Bara de första kopiorna gäller.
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
    // FFmpeg visar samma bilder. Kopiorna hamnar i egna paket hos den,
    // och den klagar på att de paketen inte ger någon bild.
    let (theirs, complaints) = probe::seen_anyway(&script, &script.stream());
    assert!(probe::same(&ours, &theirs), "FFmpeg: {}", probe::text(&theirs));
    let known = ["no frame!", "Decoding error", "Last message repeated"];
    assert!(complaints.lines().all(|line| known.iter().any(|k| line.contains(k))), "{complaints}");
    assert_eq!(output.pictures().iter().map(|p| p.slices.len()).collect::<Vec<_>>(), [3, 3, 3, 3]);
    assert!(output.pictures().iter().flat_map(|p| &p.slices).all(|s| s.header.redundant_pic_cnt == 0));
    assert_eq!((output.frontend.dropped, output.frontend.losses), (0, 0));
}
