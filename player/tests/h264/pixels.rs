//! Avkodade bilder jämförda med FFmpegs, bildpunkt för bildpunkt. Lika
//! betyder lika: inget mått på hur nära det är.
use crate::{probe, tools};
use dopeplayer::video::h264::{COVERAGE_NAMES, Coverage, Decoder, Planes, Stats};

/// Allt vår avkodare visar av en transportström, i visningsordning.
pub fn ours(ts: &[u8], threads: usize) -> (Vec<Planes>, Stats) {
    let mut decoder = Decoder::with_threads(threads);
    let mut pictures = Vec::new();
    for packet in tools::packets(ts) {
        decoder.push(&packet);
        while let Some(output) = decoder.poll() {
            assert!(!output.damaged, "bild {} är märkt som skadad: {:?}", pictures.len(), decoder.stats().first_fault);
            pictures.push(output.planes());
        }
    }
    decoder.finish();
    while let Some(output) = decoder.next() {
        assert!(!output.damaged, "bild {} är märkt som skadad: {:?}", pictures.len(), decoder.stats().first_fault);
        pictures.push(output.planes());
    }
    assert_eq!(decoder.panics(), 0, "avkodaren gick sönder");
    (pictures, decoder.stats())
}

/// FFmpegs namn på formatet, och byte per prov.
fn format(planes: &Planes) -> (&'static str, usize) {
    match (planes.chroma, planes.depth) {
        (0, 8) => ("gray", 1),
        (1, 8) => ("yuv420p", 1),
        (2, 8) => ("yuv422p", 1),
        (0, 10) => ("gray10le", 2),
        (1, 10) => ("yuv420p10le", 2),
        (2, 10) => ("yuv422p10le", 2),
        (0, 9) => ("gray9le", 2),
        (1, 9) => ("yuv420p9le", 2),
        (2, 9) => ("yuv422p9le", 2),
        (3, 8) => ("yuv444p", 1),
        (3, 9) => ("yuv444p9le", 2),
        (3, 10) => ("yuv444p10le", 2),
        other => panic!("okänt format {other:?}"),
    }
}

/// Jämför våra bilder med FFmpegs. Vid första skillnaden sägs var.
/// Med H264_JM, sökvägen till JM:s ldecod, jämförs de med JM också.
pub fn compare(ts: &[u8], ours: &[Planes]) {
    compare_as(ts, "mpegts", ours, false);
    if let Ok(decoder) = std::env::var("H264_JM") {
        let args = ["-hide_banner", "-loglevel", "error", "-f", "mpegts", "-i", "pipe:0", "-c:v", "copy", "-f", "h264", "pipe:1"];
        let (stream, _) = tools::run("ffmpeg", &args, ts);
        compare_jm(&decoder, &stream, ours);
    }
}

/// Samma för en ström i det format som sägs, så som FFmpeg kallar det.
/// Med `plain` räknar FFmpeg utan sin handskrivna maskinkod.
pub fn compare_as(stream: &[u8], container: &str, ours: &[Planes], plain: bool) {
    assert!(!ours.is_empty(), "inga bilder kom ut");
    let (name, _) = format(&ours[0]);
    let (theirs, complaints) = tools::raw_with(stream, container, name, false, plain);
    assert_eq!(complaints, "", "FFmpeg klagar på strömmen");
    compare_with(ours, &theirs, "FFmpeg");
}

/// Om FFmpeg ger precis våra bilder, utan att något går fel annars.
pub fn same_as(stream: &[u8], container: &str, ours: &[Planes], plain: bool) -> bool {
    let (name, bytes) = format(&ours[0]);
    let (theirs, _) = tools::raw_with(stream, container, name, false, plain);
    let samples = ours.iter().flat_map(|picture| picture.data.iter().flatten());
    let mine: Vec<u8> = if bytes == 1 { samples.map(|&v| v as u8).collect() } else { samples.flat_map(|v| v.to_le_bytes()).collect() };
    mine == theirs
}

/// Jämför våra bilder med standardens egen avkodare, JM. Den skriver
/// grått kroma i 4:2:0 också för bilder utan färg.
pub fn compare_jm(decoder: &str, stream: &[u8], ours: &[Planes]) {
    assert!(!ours.is_empty(), "inga bilder kom ut");
    let mut theirs = tools::jm(decoder, stream);
    let first = &ours[0];
    if first.chroma == 0 {
        let bytes = if first.depth == 8 { 1 } else { 2 };
        let luma = first.width * first.height * bytes;
        let whole = luma + 2 * first.width.div_ceil(2) * first.height.div_ceil(2) * bytes;
        theirs = theirs.chunks(whole).flat_map(|picture| &picture[..luma.min(picture.len())]).copied().collect();
    }
    compare_with(ours, &theirs, "JM");
}

/// Jämför våra bilder med någon annans, som råa prov plan för plan.
fn compare_with(ours: &[Planes], theirs: &[u8], who: &str) {
    let (_, bytes) = format(&ours[0]);
    let mut at = 0;
    for (number, picture) in ours.iter().enumerate() {
        for (plane, data) in picture.data.iter().enumerate() {
            let width = if plane == 0 || picture.chroma == 3 { picture.width } else { picture.width.div_ceil(2) };
            let size = data.len() * bytes;
            assert!(at + size <= theirs.len(), "{who} gav färre bilder än vi: vi har {}, bild {number} saknas där", ours.len());
            let reference = &theirs[at..at + size];
            let value = |i: usize| if bytes == 1 { u16::from(reference[i]) } else { u16::from_le_bytes([reference[2 * i], reference[2 * i + 1]]) };
            let wrong: Vec<usize> = (0..data.len()).filter(|&i| data[i] != value(i)).collect();
            if let Some(&first) = wrong.first() {
                let (x, y) = (first % width, first / width);
                let scale = if plane == 0 || picture.chroma == 3 { 16 } else { 8 };
                let rows = if plane > 0 && picture.chroma == 1 { 8 } else { 16 };
                let mut blocks: Vec<(usize, usize)> = wrong.iter().map(|&i| ((i % width) / scale, (i / width) / rows)).collect();
                blocks.dedup();
                blocks.sort_by_key(|&(x, y)| (y, x));
                blocks.dedup();
                // Trakten runt den första skillnaden, vår och den andras.
                let height = data.len() / width;
                let mut around = String::new();
                if std::env::var("H264_DIFFS").is_ok() {
                    around += &format!("\n  alla: {:?}", wrong.iter().map(|&i| (i % width, i / width, data[i], value(i))).collect::<Vec<_>>());
                }
                for row in y.saturating_sub(4)..(y + 5).min(height) {
                    let columns = x.saturating_sub(6)..(x + 7).min(width);
                    let ours: Vec<String> = columns.clone().map(|c| data[row * width + c].to_string()).collect();
                    let theirs: Vec<String> = columns.map(|c| value(row * width + c).to_string()).collect();
                    around += &format!("\n  rad {row}: {} | {}", ours.join(" "), theirs.join(" "));
                }
                panic!(
                    "bild {number} plan {plane}: {} prov skiljer, första i ({x}, {y}) där vi har {} och {who} {}. \
                     {} makroblock berörs, de första (x, y): {:?}{around}",
                    wrong.len(),
                    data[first],
                    value(first),
                    blocks.len(),
                    &blocks[..blocks.len().min(12)]
                );
            }
            at += size;
        }
    }
    assert_eq!(at, theirs.len(), "{who} gav fler bilder än vi: vi har {}", ours.len());
}

/// Avkodar strömmen med så många trådar och kräver samma bilder som
/// FFmpeg ger.
pub fn same(ts: &[u8], threads: usize) -> Stats {
    let (pictures, stats) = ours(ts, threads);
    compare(ts, &pictures);
    stats
}

/// Vad strömmarna innehöll, som text.
pub fn describe(stats: &Stats) -> String {
    let seen = COVERAGE_NAMES.iter().zip(stats.coverage.counts).filter(|(name, count)| !name.is_empty() && *count > 0);
    seen.map(|(name, count)| format!("{name}: {count}")).collect::<Vec<_>>().join(", ")
}

/// För felsökning: en ström efter önskemål, jämförd med FFmpeg.
///
///     H264_OPTIONS="-bf 2 -x264-params no-deblock=1" cargo test --test h264 en_egen -- --ignored --nocapture
#[test]
#[ignore = "felsökning: läser H264_SOURCE, H264_OPTIONS, H264_FRAMES och H264_THREADS"]
fn en_egen_strom_mot_ffmpeg() {
    let get = |name: &str, otherwise: &str| std::env::var(name).unwrap_or_else(|_| otherwise.to_string());
    let source = get("H264_SOURCE", "testsrc2=size=320x240:rate=25");
    let options = get("H264_OPTIONS", "");
    let options: Vec<&str> = options.split_whitespace().collect();
    let frames = get("H264_FRAMES", "30").parse().unwrap();
    let threads = get("H264_THREADS", "0").parse().unwrap();
    let ts = tools::encode(&source, frames, &options);
    // H264_DUMP="bild,x,y,bredd,höjd" skriver ut ljusheten där, vår och FFmpegs.
    if let Ok(dump) = std::env::var("H264_DUMP") {
        let n: Vec<usize> = dump.split(',').map(|v| v.parse().unwrap()).collect();
        let (pictures, _) = ours(&ts, threads);
        let (name, bytes) = format(&pictures[0]);
        let (theirs, _) = tools::raw_as(&ts, "mpegts", name, false);
        let picture = &pictures[n[0]];
        let size: usize = picture.data.iter().map(|d| d.len() * bytes).sum();
        for y in n[2]..n[2] + n[4] {
            let row = |x: usize| picture.data[0][y * picture.width + x];
            let their = |x: usize| u16::from(theirs[n[0] * size + (y * picture.width + x) * bytes]);
            let ours: Vec<String> = (n[1]..n[1] + n[3]).map(|x| format!("{:3}", row(x))).collect();
            let other: Vec<String> = (n[1]..n[1] + n[3]).map(|x| if their(x) == row(x) { "  .".to_string() } else { format!("{:3}", their(x)) }).collect();
            println!("{y:4}: {} | {}", ours.join(" "), other.join(" "));
        }
    }
    let stats = same(&ts, threads);
    println!("{} bilder lika. {}", stats.decoded, describe(&stats));
}

const MOVING: &str = "testsrc2=size=320x240:rate=25";
/// Rader från två olika ögonblick om vartannat, så att kodaren väljer fält.
const INTERLACED: &str = "testsrc2=size=320x240:rate=50,interlace";

/// Kodar med libx264 och kräver samma bilder som FFmpeg. Det som
/// förekom räknas in i `total`.
fn case(total: &mut Coverage, source: &str, frames: u32, options: &str) -> Stats {
    let options: Vec<&str> = options.split_whitespace().collect();
    println!("{options:?}");
    let ts = tools::encode(source, frames, &options);
    let stats = same(&ts, 0);
    assert!(stats.decoded >= u64::from(frames), "{options:?}: bara {} bilder", stats.decoded);
    total.add(&stats.coverage);
    stats
}

fn count(coverage: &Coverage, name: &str) -> u64 {
    coverage.counts[COVERAGE_NAMES.iter().position(|n| *n == name).unwrap_or_else(|| panic!("inget verktyg heter {name}"))]
}

/// Proven ska ha gått igenom det de säger sig prova.
pub fn covered(coverage: &Coverage, names: &[&str]) {
    let missing: Vec<&&str> = names.iter().filter(|name| count(coverage, name) == 0).collect();
    assert!(missing.is_empty(), "förekom aldrig: {missing:?}");
    let seen = COVERAGE_NAMES.iter().zip(coverage.counts).filter(|(name, count)| !name.is_empty() && *count > 0);
    println!("{}", seen.map(|(name, count)| format!("{name}: {count}")).collect::<Vec<_>>().join(", "));
}

#[test]
fn baslinjen_med_cavlc() {
    let mut total = Coverage::default();
    case(&mut total, MOVING, 12, "-profile:v baseline -g 1 -x264-params no-deblock=1");
    case(&mut total, MOVING, 12, "-profile:v baseline -g 1");
    case(&mut total, MOVING, 25, "-profile:v baseline -x264-params no-deblock=1:ref=4");
    case(&mut total, MOVING, 25, "-profile:v baseline -x264-params partitions=all:ref=4:me=umh:merange=32");
    case(&mut total, "testsrc2=size=320x240:rate=25,noise=alls=40:allf=t", 12, "-profile:v baseline -qp 4");
    case(&mut total, MOVING, 20, "-profile:v baseline -x264-params slices=5:constrained-intra=1:keyint=8");
    covered(
        &total,
        &[
            "I 4x4", "I 16x16", "P_Skip", "P 16x16", "P 16x8", "P 8x16", "P 8x8", "del 8x4", "del 4x8", "del 4x4", "CAVLC-bilder", "helbilder",
            "intra i P och B", "bilder med flera skivor", "ref_idx över 0", "constrained_intra_pred", "rörelse utanför bilden",
        ],
    );
    assert_eq!(count(&total, "CABAC-bilder"), 0);
}

#[test]
fn cabac_och_b_bilder() {
    let mut total = Coverage::default();
    case(&mut total, MOVING, 12, "-profile:v main -g 1");
    case(&mut total, MOVING, 25, "-profile:v main -bf 0");
    case(&mut total, MOVING, 25, "-profile:v main -bf 2 -x264-params direct=spatial:weightb=1:weightp=2:partitions=all");
    case(&mut total, MOVING, 25, "-profile:v main -bf 3 -x264-params direct=temporal:weightb=0:b-pyramid=normal:ref=4");
    case(&mut total, MOVING, 25, "-profile:v main -bf 2 -coder 0 -x264-params weightp=2:partitions=all");
    case(&mut total, "testsrc2=size=320x240:rate=25,fade=in:0:20", 25, "-profile:v main -bf 2 -x264-params weightp=2:cabac-idc=1");
    case(&mut total, MOVING, 20, "-profile:v main -bf 2 -x264-params cabac-idc=2:deblock=6,-6:chroma-qp-offset=-8");
    covered(
        &total,
        &[
            "B_Skip", "B_Direct_16x16", "B 16x16", "B 16x8", "B 8x16", "B 8x8", "del direkt", "direkt i rummet", "direkt i tiden",
            "två listor", "uttalade vikter", "underförstådda vikter", "CABAC-bilder", "CAVLC-bilder", "ref_idx över 0", "intra i P och B",
        ],
    );
}

#[test]
fn high_med_8x8_och_skalningslistor() {
    let mut total = Coverage::default();
    case(&mut total, MOVING, 12, "-profile:v high -g 1");
    case(&mut total, MOVING, 25, "-profile:v high -bf 3");
    case(&mut total, MOVING, 25, "-profile:v high -bf 3 -x264-params cqm=jvt:direct=temporal");
    case(&mut total, MOVING, 20, "-profile:v high -preset placebo");
    case(&mut total, MOVING, 40, "-profile:v high -x264-params ref=16:b-pyramid=normal:b-adapt=2:bframes=5");
    case(&mut total, MOVING, 25, "-profile:v high -x264-params intra-refresh=1:slices=3");
    case(&mut total, MOVING, 20, "-profile:v high -coder 0 -bf 2 -x264-params cqm=jvt");
    covered(&total, &["I 8x8", "8x8-transform", "egna skalningslistor", "direkt i tiden", "ref_idx över 0", "bilder med flera skivor"]);
}

#[test]
fn mbaff_med_falt_och_helbilder_i_samma_bild() {
    let mut total = Coverage::default();
    case(&mut total, INTERLACED, 12, "-profile:v high -g 1 -flags +ildct+ilme");
    case(&mut total, INTERLACED, 25, "-profile:v high -bf 2 -flags +ildct+ilme");
    case(&mut total, INTERLACED, 25, "-profile:v main -bf 2 -coder 0 -flags +ildct+ilme -x264-params partitions=all");
    case(&mut total, INTERLACED, 25, "-profile:v high -bf 3 -flags +ildct+ilme -x264-params direct=temporal:b-pyramid=normal:ref=4:weightp=2");
    case(&mut total, MOVING, 20, "-profile:v high -bf 2 -flags +ildct+ilme -x264-params slices=4:constrained-intra=1");
    case(&mut total, INTERLACED, 20, "-profile:v main -bf 1 -flags +ildct+ilme -x264-params bff=1:no-deblock=1");
    case(&mut total, "testsrc2=size=320x240:rate=50,interlace,noise=alls=30:allf=t", 16, "-profile:v high -b:v 3M -flags +ildct+ilme");
    covered(
        &total,
        &[
            "MBAFF-bilder", "fältmakroblock", "helbildsmakroblock i MBAFF", "grannpar av olika slag", "direkt i tiden", "direkt i rummet",
            "B_Skip", "P_Skip", "I 8x8", "8x8-transform", "CABAC-bilder", "CAVLC-bilder", "bilder med flera skivor",
        ],
    );
}

#[test]
fn fler_bitar_422_och_utan_farg() {
    let mut total = Coverage::default();
    case(&mut total, MOVING, 20, "-pix_fmt yuv420p10le -profile:v high10 -bf 2");
    case(&mut total, MOVING, 8, "-pix_fmt yuv420p10le -profile:v high10 -g 1 -coder 0");
    case(&mut total, MOVING, 20, "-pix_fmt yuv422p -profile:v high422 -bf 2");
    case(&mut total, INTERLACED, 20, "-pix_fmt yuv422p10le -profile:v high422 -bf 2 -flags +ildct+ilme");
    case(&mut total, INTERLACED, 16, "-pix_fmt yuv422p -profile:v high422 -bf 2 -coder 0 -flags +ildct+ilme");
    case(&mut total, MOVING, 16, "-pix_fmt gray -profile:v high -bf 2");
    case(&mut total, INTERLACED, 16, "-pix_fmt gray10le -profile:v high10 -bf 2 -coder 0 -flags +ildct+ilme");
    covered(&total, &["mer än 8 bitar", "4:2:2", "utan färg", "MBAFF-bilder", "fältmakroblock", "8x8-transform", "CAVLC-bilder", "CABAC-bilder"]);
}

/// I_PCM räknas som QPY 0 i kantfiltret (8.7.2.2), också vid fler än
/// 8 bitar där det lägsta steget är −QpBdOffset. Här står en ström
/// skriven för hand: två makroblock i tio bitar, till vänster Intra_16x16
/// utan grannar och utan rest (allt blir 512) med QPY 40, till höger
/// I_PCM med 520 i varje prov.
///
/// Över kanten mellan dem är bS 4 och qPav (40 + 0 + 1) >> 1 = 20. Då
/// är α 7·4 = 28 och β 3·4 = 12 (tabell 8-16), steget 8 är mindre än α,
/// och eftersom det också är mindre än (α >> 2) + 2 = 9 ändras tre prov
/// på var sida (8-475 till 8-486). Standardens egen avkodare, JM 19.1,
/// ger just de värdena.
///
/// libx264 och FFmpeg räknar i stället I_PCM som −12. Då blir qPav 14
/// och α 0, och ingenting filtreras: FFmpeg visar 512 och 520 orörda,
/// och libx264 kodar sina följande bilder från samma ofiltrerade bild.
#[test]
fn pcm_vid_tio_bitar_raknas_som_qp_noll_i_filtret() {
    use crate::probe::{self, Pic, Script};
    use crate::writer::{self, Writer};
    use dopeplayer::video::h264::slice::SliceType;
    let mut sps = probe::sps(false, 1, 0);
    (sps.profile_idc, sps.constraint_flags) = (110, 0);
    (sps.bit_depth_luma, sps.bit_depth_chroma) = (10, 10);
    let mut script = Script::new(sps, vec![Pic::idr()]);
    (script.sps.pic_width_in_mbs, script.sps.pic_height_in_map_units) = (2, 1);
    script.pps.pic_init_qp_minus26 = 14;
    let mut header = script.header(&script.pics[0], 0, SliceType::I);
    header.disable_deblocking_filter_idc = 0;
    let mut w = Writer::default();
    writer::slice_header(&mut w, &header, &script.sps, &script.pps);
    // Intra_16x16 med medelvärde och ingen rest: mb_type 3,
    // intra_chroma_pred_mode 0, mb_qp_delta 0 och ett tomt block.
    w.ue(3);
    w.ue(0);
    w.se(0);
    w.flag(true);
    // I_PCM: mb_type 25 och proven som de är, från en jämn byte.
    w.ue(25);
    w.align();
    for sample in 0..384 {
        w.bits(if sample < 256 { 520 } else { 512 }, 10);
    }
    let nals = [writer::sps(&script.sps, &[]), writer::pps(&script.pps, &script.sps, &[], false), w.nal(3, 5)];
    let (pictures, stats, damaged) = crate::conformance::decode(&writer::stream(&nals), 0);
    assert_eq!((pictures.len(), damaged), (1, vec![false]), "{:?}", stats.first_fault);
    covered(&stats.coverage, &["I_PCM", "I 16x16", "mer än 8 bitar"]);
    let mut row = [512u16; 32];
    row[13..19].copy_from_slice(&[513, 514, 515, 517, 518, 519]);
    row[19..].fill(520);
    for (y, line) in pictures[0].data[0].chunks(32).enumerate() {
        assert_eq!(line, row, "rad {y}");
    }
    assert!(pictures[0].data[1..].iter().flatten().all(|&v| v == 512), "kroma ska vara orört");
}

#[test]
fn udda_storlekar_beskars_ratt() {
    let mut total = Coverage::default();
    case(&mut total, "testsrc2=size=322x246:rate=25", 12, "-profile:v high -bf 2");
    case(&mut total, "testsrc2=size=16x16:rate=25", 12, "-profile:v high -bf 2");
    case(&mut total, "testsrc2=size=178x148:rate=50,interlace", 12, "-profile:v high -bf 2 -flags +ildct+ilme");
    case(&mut total, "testsrc2=size=1920x1080:rate=25", 4, "-profile:v high -bf 2 -preset fast");
    covered(&total, &["helbilder", "MBAFF-bilder"]);
}

#[test]
fn antalet_tradar_andrar_inga_bilder() {
    let options = ["-profile:v", "high", "-bf", "3", "-flags", "+ildct+ilme", "-x264-params", "slices=2:b-pyramid=normal:ref=4"];
    let ts = tools::encode("testsrc2=size=640x480:rate=50,interlace", 40, &options);
    let (one, _) = ours(&ts, 1);
    compare(&ts, &one);
    for threads in [2, 3, 12] {
        let (many, stats) = ours(&ts, threads);
        assert_eq!(many.len(), one.len(), "{threads} trådar");
        for (number, (a, b)) in one.iter().zip(&many).enumerate() {
            assert!(a.data == b.data, "bild {number} blir en annan med {threads} trådar");
        }
        assert_eq!(stats.damaged, 0);
    }
}

/// High 4:4:4 Predictive: Cb och Cr kodas som luman.
#[test]
fn hela_farger_444() {
    let mut total = Coverage::default();
    const HIGH: &str = "-pix_fmt yuv444p -profile:v high444";
    let mut run = |source: &str, frames: u32, options: &str| case(&mut total, source, frames, &format!("{HIGH} {options}"));
    run(MOVING, 6, "-g 1 -coder 0 -x264-params no-deblock=1:8x8dct=0");
    run(MOVING, 6, "-g 1 -coder 0 -x264-params no-deblock=1:8x8dct=1");
    run(MOVING, 6, "-g 1 -coder 1 -x264-params no-deblock=1:8x8dct=0");
    run(MOVING, 6, "-g 1 -coder 1 -x264-params no-deblock=1:8x8dct=1");
    run(MOVING, 6, "-g 1 -coder 1");
    run(MOVING, 25, "-coder 0 -bf 2 -x264-params partitions=all:weightp=2:ref=4");
    run(MOVING, 25, "-coder 1 -bf 3 -x264-params partitions=all:direct=temporal:weightb=1:ref=4");
    run(MOVING, 25, "-coder 1 -bf 2 -x264-params cqm=jvt:chroma-qp-offset=-4:slices=3:constrained-intra=1");
    run("testsrc2=size=320x240:rate=25,noise=alls=40:allf=t", 8, "-qp 4");
    run(INTERLACED, 20, "-flags +ildct+ilme -coder 1 -bf 2");
    run(INTERLACED, 20, "-flags +ildct+ilme -coder 0");
    run("testsrc2=size=318x238:rate=25", 10, "-coder 1");
    case(&mut total, MOVING, 20, "-pix_fmt yuv444p10le -profile:v high444 -bf 2");
    covered(&total, &["4:4:4", "I 4x4", "I 8x8", "I 16x16", "8x8-transform", "fältmakroblock", "CAVLC-bilder", "CABAC-bilder", "mer än 8 bitar", "egna skalningslistor", "B 8x8", "uttalade vikter", "constrained_intra_pred"]);
}

/// Förlustfritt: nivåerna är proven själva, utan skalning och transform.
#[test]
fn forlustfritt() {
    let mut total = Coverage::default();
    for format in ["yuv420p", "yuv422p", "yuv444p", "yuv420p10le", "yuv444p10le"] {
        for options in ["-coder 0", "-coder 1 -bf 2", "-coder 1 -g 1", "-coder 0 -g 1 -x264-params 8x8dct=0", "-flags +ildct+ilme"] {
            let format = format!("-pix_fmt {format} -profile:v high444 -qp 0 {options}");
            let source = if options.contains("ildct") { INTERLACED } else { MOVING };
            let options: Vec<&str> = format.split_whitespace().collect();
            let ts = tools::encode(source, 8, &options);
            let stats = same(&ts, 0);
            assert!(stats.coverage.counts[COVERAGE_NAMES.iter().position(|n| *n == "förlustfria makroblock").unwrap()] > 0, "{format}");
            total.add(&stats.coverage);
        }
    }
    covered(&total, &["förlustfria makroblock", "4:4:4", "4:2:2", "mer än 8 bitar", "I 4x4", "I 8x8", "I 16x16", "P 16x16", "CAVLC-bilder", "CABAC-bilder"]);
}

#[test]
fn det_avkodaren_inte_kan_sager_den_tydligt() {
    // Färgerna som tre bilder var för sig: ingen kodare vi har gör det, och FFmpeg läser det inte.
    let mut sps = probe::sps(false, 1, 0);
    (sps.profile_idc, sps.chroma_format_idc, sps.separate_colour_plane) = (244, 3, true);
    let script = probe::Script::new(sps, vec![probe::Pic::idr(), probe::Pic::p(1, 2, 1)]);
    let mut decoder = Decoder::with_threads(2);
    for (_, nal) in script.nals() {
        decoder.push_nal(&nal, None);
    }
    decoder.finish();
    assert!(decoder.next().is_none(), "ska inte ge några bilder");
    let stats = decoder.stats();
    let reason = stats.unsupported.expect("ska ge ett skäl");
    assert!(reason.contains("4:4:4"), "skälet är {reason:?}");
    assert_eq!((stats.decoded, stats.skipped), (0, 2));
}
