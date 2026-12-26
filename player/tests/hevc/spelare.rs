//! Avkodaren så som spelaren använder den: `video::Decoder` med HEVC,
//! från paket till bilden som visas.
use crate::slump::{Wish, generate};
use crate::tools::{self, Random, kind, packets, raw, run};
use crate::trasigt;
use crate::vagar::{matroska, record, remux};
use dopeplayer::demux::auto::Auto;
use dopeplayer::demux::{Codec, Demuxer, Packet};
use dopeplayer::video::{Decoder, Matrix, Picture, Samples};
use std::sync::mpsc;
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::Duration;

/// Avkodaren får inte ha gått sönder på vägen.
fn sound(decoder: &mut Decoder) {
    let Decoder::Hevc(playback) = decoder else { panic!("fel avkodare") };
    assert_eq!(playback.decoder().crashes, 0, "avkodaren gick sönder");
}

/// Som spelarens tråd gör: efter varje paket hämtas det som är färdigt,
/// och på slutet väntas resten in.
fn play(private: &[u8], packets: &[Packet]) -> Vec<Arc<Picture>> {
    let mut decoder = Decoder::new(Codec::Hevc, private).expect("ingen avkodare för HEVC");
    let mut pictures = Vec::new();
    for packet in packets {
        decoder.push(packet);
        pictures.extend(std::iter::from_fn(|| decoder.next_picture(false)));
    }
    decoder.finish();
    pictures.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    sound(&mut decoder);
    pictures
}

/// Den synliga bilden, plan för plan.
fn shown(picture: &Picture) -> Vec<u8> {
    let mut out = Vec::new();
    picture.write(&mut out).unwrap();
    out
}

fn times(pictures: &[Arc<Picture>]) -> Vec<u64> {
    pictures.iter().map(|picture| picture.pts.expect("bilden har ingen tid")).collect()
}

/// Hela vägen som i programmet: en fil i något av formaten, i bitar som
/// från nätet, till bilder.
fn watch(file: &[u8]) -> Vec<Arc<Picture>> {
    let mut demuxer = Auto::new(None, Default::default());
    let mut decoder: Option<(u32, Decoder)> = None;
    let mut pictures = Vec::new();
    let mut pieces = file.chunks(20_000);
    loop {
        let piece = pieces.next();
        match piece {
            Some(piece) => demuxer.push(piece),
            None => demuxer.finish(),
        }
        while let Some(packet) = demuxer.next_packet() {
            if decoder.is_none() {
                let track = demuxer.tracks().iter().find(|track| Decoder::can_play(track.codec)).expect("inget spår att visa");
                assert_eq!(track.codec, Codec::Hevc);
                decoder = Some((track.id, Decoder::new(track.codec, &track.private).expect("ingen avkodare för HEVC")));
            }
            let (track, decoder) = decoder.as_mut().unwrap();
            if *track == packet.track {
                decoder.push(&packet);
                pictures.extend(std::iter::from_fn(|| decoder.next_picture(false)));
            }
        }
        if piece.is_none() {
            break;
        }
    }
    let (_, mut decoder) = decoder.expect("inga paket");
    decoder.finish();
    pictures.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    sound(&mut decoder);
    pictures
}

#[test]
fn spelaren_far_ffmpegs_bilder() {
    assert!(Decoder::can_play(Codec::Hevc));
    // En del av den kodade bilden ska inte synas, och bildpunkterna är
    // inte kvadratiska.
    let file = tools::encode_as("testsrc2=size=318x238:rate=25", 24, &["-aspect", "16:9"], "bframes=3:keyint=10", "matroska");
    let (facit, complaints) = raw(&file, "matroska", false);
    assert!(complaints.is_empty(), "FFmpeg klagar: {complaints}");
    let (private, found) = matroska(&file);
    let ts = remux(&file, "matroska", "mpegts");
    // MP4 i stycken går att skriva till ett rör. Med hvc1 står
    // parametrarna bara i spårets beskrivning, med hev1 också i strömmen.
    let mp4 = |tag: &str| {
        let args = ["-hide_banner", "-loglevel", "error", "-f", "matroska", "-i", "pipe:0", "-c", "copy", "-tag:v", tag];
        run("ffmpeg", &[&args[..], &["-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"]].concat(), &file).0
    };
    let ways = [
        ("Matroska", play(&private, &found)),
        ("TS", play(&[], &packets(&ts))),
        ("Matroska som fil", watch(&file)),
        ("TS som fil", watch(&ts)),
        ("MP4 med hvc1", watch(&mp4("hvc1"))),
        ("MP4 med hev1", watch(&mp4("hev1"))),
    ];
    for (way, pictures) in ways {
        assert_eq!(pictures.len(), 24, "{way}");
        let ours: Vec<u8> = pictures.iter().flat_map(|picture| shown(picture)).collect();
        assert!(ours == facit, "{way}: bilderna är inte FFmpegs");
        for picture in &pictures {
            let format = picture.format;
            assert_eq!((format.width, format.height, format.aspect, format.rate), (318, 238, (16, 9), (25, 1)), "{way}");
            assert!(format.progressive && picture.progressive && !picture.damaged, "{way}");
        }
        let times = times(&pictures);
        assert!(times.windows(2).all(|pair| pair[1] == pair[0] + 3600), "{way}: {times:?}");
    }
}

#[test]
fn trasig_beskrivning_men_parametrar_i_strommen() {
    // Som i MP4 med hev1: parametrarna står också i strömmen, och då gör
    // det inget att spårets beskrivning är avhuggen.
    let ts = tools::encode("testsrc2=size=320x240:rate=25", 12, &[], "bframes=2:keyint=6");
    let (facit, _) = raw(&ts, "mpegts", false);
    let found = packets(&ts);
    let all: Vec<&[u8]> = found.iter().flat_map(|packet| tools::units(&packet.data)).collect();
    let parameters: Vec<&[u8]> = all.iter().copied().filter(|unit| (32..=34).contains(&kind(unit))).collect();
    let whole = record(&parameters, 4);
    let samples: Vec<Packet> = found
        .iter()
        .map(|packet| {
            let data = tools::units(&packet.data).into_iter().flat_map(|unit| [&(unit.len() as u32).to_be_bytes()[..], unit].concat()).collect();
            Packet { data, pts: packet.pts, ..Packet::default() }
        })
        .collect();
    for private in [&whole[..], &whole[..22], &whole[..whole.len() - 3]] {
        let pictures = play(private, &samples);
        assert_eq!(pictures.len(), 12, "{} byte av beskrivningen", private.len());
        let ours: Vec<u8> = pictures.iter().flat_map(|picture| shown(picture)).collect();
        assert!(ours == facit, "{} byte av beskrivningen", private.len());
    }
}

/// En bild i avkodarens eget format (plan för plan, två byte per punkt
/// med låg byte först när något plan har fler än åtta bitar), omräknad så
/// som spelaren visar den: avrundad till åtta bitar, och färgen som
/// medelvärdet av de punkter som blir en. `depths` är bitarna i ljushet
/// och färg, och `sub` hur färgen är glesad åt varje håll, eller inget
/// för bilder utan färg. Räknat punkt för punkt med division, inte så
/// som avkodaren gör.
fn narrowed(theirs: &[u8], (width, height): (usize, usize), depths: (u32, u32), sub: Option<(usize, usize)>) -> Vec<u8> {
    let bytes = if depths.0.max(depths.1) > 8 { 2 } else { 1 };
    let sample = |plane: &[u8], at: usize| match bytes {
        2 => u32::from(u16::from_le_bytes([plane[2 * at], plane[2 * at + 1]])),
        _ => u32::from(plane[at]),
    };
    let unit = 1u32 << (depths.0 - 8);
    let (luma, colour) = theirs.split_at(width * height * bytes);
    let mut out: Vec<u8> = (0..width * height).map(|at| ((sample(luma, at) + unit / 2) / unit).min(255) as u8).collect();
    let (cw, ch) = (width.div_ceil(2), height.div_ceil(2));
    let Some((sx, sy)) = sub else {
        assert!(colour.is_empty());
        out.resize(out.len() + 2 * cw * ch, 128);
        return out;
    };
    // Färgplanen som de är, och hur många av deras punkter som blir en.
    let (pw, ph) = (width.div_ceil(sx), height.div_ceil(sy));
    let (fx, fy) = (2 / sx, 2 / sy);
    let unit = 1u32 << (depths.1 - 8);
    assert_eq!(colour.len(), 2 * pw * ph * bytes);
    for plane in colour.chunks_exact(pw * ph * bytes) {
        for y in 0..ch {
            for x in 0..cw {
                let (mut sum, mut count) = (0, 0);
                for py in (y * fy..(y + 1) * fy).filter(|&py| py < ph) {
                    for px in (x * fx..(x + 1) * fx).filter(|&px| px < pw) {
                        sum += sample(plane, py * pw + px);
                        count += 1;
                    }
                }
                out.push(((sum + count * unit / 2) / (count * unit)).min(255) as u8);
            }
        }
    }
    out
}

#[test]
fn fler_bitar_och_tatare_farg_raknas_om() {
    // Pixelformat, bitar, färgens glesning och det som sägs om färgerna.
    type Case = (&'static str, u32, Option<(usize, usize)>, &'static [&'static str]);
    let cases: [Case; 8] = [
        ("yuv420p10le", 10, Some((2, 2)), &["-colorspace", "bt2020nc", "-color_range", "pc"]),
        ("yuv420p12le", 12, Some((2, 2)), &["-colorspace", "bt709", "-color_range", "tv"]),
        ("yuv422p", 8, Some((2, 1)), &["-colorspace", "smpte170m"]),
        ("yuv422p10le", 10, Some((2, 1)), &["-colorspace", "bt470bg"]),
        ("yuv444p", 8, Some((1, 1)), &[]),
        ("yuv444p12le", 12, Some((1, 1)), &["-colorspace", "bt709"]),
        ("gray", 8, None, &[]),
        ("gray10le", 10, None, &[]),
    ];
    let (width, height) = (318, 238);
    let mut seen = Vec::new();
    for (pixels, depth, sub, colour) in cases {
        let options = [&["-pix_fmt", pixels][..], colour].concat();
        let file = tools::encode_as(&format!("testsrc2=size={width}x{height}:rate=25"), 6, &options, "bframes=2", "matroska");
        let (facit, complaints) = raw(&file, "matroska", false);
        assert!(complaints.is_empty(), "{pixels}: FFmpeg klagar: {complaints}");
        let (private, found) = matroska(&file);
        let pictures = play(&private, &found);
        assert_eq!(pictures.len(), 6, "{pixels}");
        let theirs: Vec<&[u8]> = facit.chunks_exact(facit.len() / 6).collect();
        // Vad FFmpeg läser ut om färgerna.
        let info = tools::stream_info(&file, "matroska");
        let told = |key: &str| info.iter().find(|(name, _)| name == key).map_or("", |(_, value)| value.as_str());
        let matrix = match told("color_space") {
            "bt709" => Matrix::Bt709,
            "smpte170m" | "bt470bg" => Matrix::Bt601,
            "bt2020nc" => Matrix::Bt2020,
            _ => Matrix::Unspecified,
        };
        let full = told("color_range") == "pc";
        seen.push((matrix, full));
        for (number, (picture, theirs)) in pictures.iter().zip(theirs).enumerate() {
            let format = picture.format;
            assert_eq!((format.width, format.height), (width, height), "{pixels}");
            assert_eq!((format.colour.matrix, format.colour.full_range), (matrix, full), "{pixels}");
            assert!(shown(picture) == narrowed(theirs, (width, height), (depth, depth), sub), "{pixels}: bild {number}");
        }
    }
    for matrix in [Matrix::Unspecified, Matrix::Bt601, Matrix::Bt709, Matrix::Bt2020] {
        assert!(seen.iter().any(|&(other, _)| other == matrix), "provet har inget med {matrix:?}");
    }
    assert!(seen.iter().any(|&(_, full)| full) && seen.iter().any(|&(_, full)| !full));
}

#[test]
fn omrakningen_vid_kanterna() {
    // libx265 gör bara bilder med jämn bredd och höjd. Våra egna strömmar
    // har alla storlekar, och där är det färre punkter som blir en vid
    // kanten. Bilden före omräkningen är den som proven i `slump` jämför
    // med facit.
    let count = std::env::var("HEVC_OMGANGAR").ok().map_or(240, |count| count.parse().expect("ett tal"));
    let (mut frames, mut odd, mut deep) = (0, [0; 4], 0);
    for seed in 9000..9000 + count {
        let wish = Wish { inter: seed % 2 == 0, parts: false, range: true, pictures: 2, safe: false, large: false };
        let made = generate(seed, &wish);
        let (decoded, _) = tools::decode(&[tools::packet(&made.stream)]);
        for frame in &decoded {
            let format = frame.format();
            let (_, _, width, height) = frame.crop;
            let sub = match format.chroma {
                0 => None,
                1 => Some((2, 2)),
                2 => Some((2, 1)),
                _ => Some((1, 1)),
            };
            let depths = (u32::from(format.depth_luma), u32::from(format.depth_chroma));
            let picture = frame.picture();
            assert_eq!((picture.format.width, picture.format.height), (width, height), "frö {seed}");
            assert!(shown(&picture) == narrowed(&tools::bytes(frame), (width, height), depths, sub), "frö {seed}: {}", made.summary);
            odd[usize::from(format.chroma)] += usize::from(width % 2 == 1 || height % 2 == 1);
            deep += usize::from(depths.0 > 8);
        }
        frames += decoded.len();
    }
    eprintln!("omräkningen: {frames} bilder, udda storlek per färgformat {odd:?}, {deep} med fler än åtta bitar");
    if count >= 240 {
        assert!(frames > 300 && odd[0] > 3 && odd[2] > 3 && odd[3] > 3 && deep > 50, "{frames} {odd:?} {deep}");
    }
}

/// Två av FFmpegs fält (4:2:0, åtta bitar) som en bild med radsprång.
fn woven(top: &[u8], bottom: &[u8], width: usize, height: usize) -> Vec<u8> {
    let mut out = Vec::new();
    let mut at = 0;
    for (w, h) in [(width, height), (width / 2, height / 2), (width / 2, height / 2)] {
        for row in 0..h {
            out.extend(&top[at + row * w..][..w]);
            out.extend(&bottom[at + row * w..][..w]);
        }
        at += w * h;
    }
    out
}

/// En ström där varje bild är ett fält med halva höjden.
fn fields(order: &str, size: &str, count: u32) -> Vec<u8> {
    tools::encode(&format!("testsrc2=size={size}:rate=50"), count, &[], &format!("interlace={order}:bframes=2:keyint=8"))
}

#[test]
fn falt_blir_hela_bilder() {
    for (order, top_first) in [("tff", true), ("bff", false)] {
        // Tretton fält: det sista får inget par.
        let ts = fields(order, "320x120", 13);
        let (facit, complaints) = raw(&ts, "mpegts", false);
        assert!(complaints.is_empty(), "{order}: FFmpeg klagar: {complaints}");
        let theirs: Vec<&[u8]> = facit.chunks_exact(320 * 120 * 3 / 2).collect();
        assert_eq!(theirs.len(), 13, "{order}");
        // FFmpeg säger vilka fält som är de övre.
        let tops: Vec<bool> = tools::frames_info(&ts, "mpegts").iter().map(|frame| frame["top_field_first"] == "1").collect();
        assert!(tops.iter().enumerate().all(|(n, &top)| top == (top_first == (n % 2 == 0))), "{order}: {tops:?}");
        let found = packets(&ts);
        let pictures = play(&[], &found);
        assert_eq!(pictures.len(), 7, "{order}");
        // Fältens tider i den ordning de visas.
        let mut shown_at: Vec<u64> = found.iter().map(|packet| packet.pts.expect("paketet har ingen tid")).collect();
        shown_at.sort_unstable();
        for (number, picture) in pictures.iter().enumerate() {
            let (first, second) = (theirs[2 * number], theirs.get(2 * number + 1));
            let expected = match second {
                Some(second) if top_first => woven(first, second, 320, 120),
                Some(second) => woven(second, first, 320, 120),
                // Ett ensamt fält visas med varje rad två gånger.
                None => woven(first, first, 320, 120),
            };
            let what = format!("{order}: bild {number}");
            assert!(shown(picture) == expected, "{what}");
            let format = picture.format;
            assert_eq!((format.width, format.height, format.aspect, format.progressive), (320, 240, (4, 3), false), "{what}");
            // Två fält är en bild: hälften så många i sekunden.
            assert_eq!(format.rate, (50, 2), "{what}");
            assert_eq!(picture.progressive, second.is_none(), "{what}");
            assert!(second.is_none() || picture.top_first == top_first, "{what}");
            assert_eq!(picture.pts, Some(shown_at[2 * number]), "{what}");
            assert!(!picture.damaged, "{what}");
        }
    }
}

#[test]
fn skadade_bilder_visas_lagade() {
    // Fem bilder i sekunden: två sekunder är tio bilder.
    let ts = tools::encode("testsrc2=size=160x120:rate=5", 30, &[], "bframes=0:ref=1:keyint=25:min-keyint=25:scenecut=0");
    let (facit, complaints) = raw(&ts, "mpegts", false);
    assert!(complaints.is_empty(), "FFmpeg klagar: {complaints}");
    let theirs: Vec<&[u8]> = facit.chunks_exact(160 * 120 * 3 / 2).collect();
    let mut found = packets(&ts);
    assert_eq!((theirs.len(), found.len()), (30, 30));
    let all: Vec<u64> = found.iter().map(|packet| packet.pts.expect("paketet har ingen tid")).collect();
    assert!(all.windows(2).all(|pair| pair[1] == pair[0] + 18_000), "{all:?}");
    // Bild 5 kommer aldrig fram.
    found.remove(5);
    found[5].discontinuity = true;
    let pictures = play(&[], &found);
    // Allt fram till nästa nyckelbild bygger på den som saknas. Bilden går
    // vidare ändå, märkt som skadad, och är hel igen med nyckelbilden.
    let expected: Vec<usize> = (0..5).chain(6..30).collect();
    let got: Vec<Option<usize>> = times(&pictures).iter().map(|time| all.iter().position(|other| other == time)).collect();
    assert_eq!(got, expected.iter().map(|&number| Some(number)).collect::<Vec<_>>());
    for (picture, number) in pictures.iter().zip(expected) {
        let broken = (6..25).contains(&number);
        assert_eq!(picture.damaged, broken, "bild {number}");
        if !broken {
            assert!(shown(picture) == theirs[number], "bild {number}");
        }
    }
}

#[test]
fn bilderna_kommer_utan_att_nagon_fragar() {
    // Utan bilder som byter plats ska varje bild komma så snart dess
    // paket är inne, och avkodaren säger själv till när den är färdig.
    let ts = tools::encode("testsrc2=size=320x240:rate=25", 30, &[], "bframes=0:keyint=10");
    let (facit, _) = raw(&ts, "mpegts", false);
    let found = packets(&ts);
    assert_eq!(found.len(), 30);
    let mut decoder = Decoder::new(Codec::Hevc, &[]).expect("ingen avkodare för HEVC");
    let woken = Arc::new((Mutex::new(0u32), Condvar::new()));
    let signal = woken.clone();
    decoder.set_waker(Arc::new(move || {
        *signal.0.lock().unwrap() += 1;
        signal.1.notify_all();
    }));
    let mut pictures = Vec::new();
    let mut queue = found.iter();
    // Så många gånger har avkodaren sagt till, vad vi har sett.
    let mut heard = 0;
    // Som spelarens tråd: hämta det som är färdigt, annars mata in,
    // annars sov tills avkodaren säger till. Strömmen avslutas aldrig.
    while pictures.len() < found.len() {
        if decoder.ready() {
            let before = pictures.len();
            pictures.extend(std::iter::from_fn(|| decoder.next_picture(false)));
            assert!(pictures.len() > before, "färdig, men ingen bild kom");
        } else if let Some(packet) = queue.next() {
            decoder.push(packet);
            pictures.extend(std::iter::from_fn(|| decoder.next_picture(false)));
        } else {
            let guard = woken.0.lock().unwrap();
            let (guard, result) = woken.1.wait_timeout_while(guard, Duration::from_secs(30), |count| *count == heard).unwrap();
            assert!(!result.timed_out(), "{} av {} bilder kom, och ingen säger till om resten", pictures.len(), found.len());
            heard = *guard;
        }
    }
    assert!(decoder.next_picture(false).is_none());
    let ours: Vec<u8> = pictures.iter().flat_map(|picture| shown(picture)).collect();
    assert!(ours == facit, "bilderna är inte FFmpegs");
    let times = times(&pictures);
    assert!(times.windows(2).all(|pair| pair[1] == pair[0] + 3600), "{times:?}");
    sound(&mut decoder);
}

const SEED: u64 = 0x5eed_91a7_0bad_2026;

/// Små strömmar att förstöra, som NAL-enheter utan startkod: de från
/// `trasigt`, och en med fält.
fn sources() -> &'static [Vec<Vec<u8>>] {
    static STREAMS: OnceLock<Vec<Vec<Vec<u8>>>> = OnceLock::new();
    STREAMS.get_or_init(|| {
        let mut streams = trasigt::sources()[..trasigt::OWN].to_vec();
        let with_fields: Vec<u8> = packets(&fields("tff", "96x40", 24)).iter().flat_map(|packet| packet.data.clone()).collect();
        streams.push(tools::units(&with_fields).into_iter().map(<[u8]>::to_vec).collect());
        streams
    })
}

/// Vad omgångarna gav, så att testet inte går igenom på tomgång.
#[derive(Debug, Default)]
struct Totals {
    pictures: usize,
    damaged: usize,
    woven: usize,
    narrowed: usize,
}

/// Börjar en ny åtkomstenhet med den här NAL-enheten, om det redan
/// finns bilddata i den förra?
fn begins(unit: &[u8]) -> bool {
    match unit.first().map(|_| kind(unit)) {
        Some(0..=31) => unit.get(2).is_some_and(|byte| byte & 0x80 != 0),
        Some(32..=39) => true,
        _ => false,
    }
}

/// En omgång: en ström, förstörd, genom spelarens avkodare på ett av
/// tre sätt.
fn round(n: u64, totals: &mut Totals) {
    let mut r = Random::round(SEED, n);
    let which = r.below(sources().len());
    let mut nals = sources()[which].clone();
    if r.below(8) != 0 {
        for _ in 0..1 + r.below(6) {
            trasigt::damage(&mut r, &mut nals, sources());
        }
    }
    // Åtkomstenheterna, så gott det går att se utifrån.
    let mut groups: Vec<Vec<&[u8]>> = Vec::new();
    let mut pictured = true;
    for unit in &nals {
        if pictured && begins(unit) || groups.is_empty() {
            groups.push(Vec::new());
            pictured = false;
        }
        pictured |= unit.first().is_some_and(|_| kind(unit) < 32);
        groups.last_mut().unwrap().push(unit);
    }
    // I var tredje omgång går tiden så fort att tålamodet med skadade
    // bilder tar slut.
    let pace = [4000, 4000, 60_000][r.below(3)];
    let mut clock = 0;
    let mut packet = |r: &mut Random, data: Vec<u8>| {
        clock += r.below(pace) as u64;
        Packet { pts: (r.below(8) > 0).then_some(clock), discontinuity: r.below(40) == 0, data, ..Packet::default() }
    };
    let delimiter: &[u8] = &[0x46, 0x01, 0x50];
    let way = r.below(3);
    let (private, list): (Vec<u8>, Vec<Packet>) = match way {
        // Matroska och MP4: parametrarna i spårets beskrivning, som
        // ibland är trasig den också, och längder i stället för startkoder.
        0 => {
            let parameters: Vec<&[u8]> = nals.iter().map(Vec::as_slice).filter(|unit| !unit.is_empty() && (32..=34).contains(&kind(unit))).collect();
            let mut private = record(&parameters, 4);
            if r.below(4) == 0 {
                let at = r.below(private.len());
                private[at] ^= 1 << r.below(8);
            }
            let sample = |group: &Vec<&[u8]>| group.iter().flat_map(|unit| [&(unit.len() as u32).to_be_bytes()[..], unit].concat()).collect();
            (private, groups.iter().map(|group| packet(&mut r, sample(group))).collect())
        }
        // En transportström där varje paket börjar med en avgränsare.
        1 => {
            let whole = |group: &Vec<&[u8]>| tools::stream([delimiter].into_iter().chain(group.iter().copied()));
            (Vec::new(), groups.iter().map(|group| packet(&mut r, whole(group))).collect())
        }
        // En byteström styckad var som helst.
        _ => {
            let stream = tools::stream(nals.iter().map(Vec::as_slice));
            let mut list = Vec::new();
            let mut rest = &stream[..];
            while !rest.is_empty() {
                let (data, after) = rest.split_at((1 + r.below(3000)).min(rest.len()));
                list.push(packet(&mut r, data.to_vec()));
                rest = after;
            }
            (Vec::new(), list)
        }
    };
    let Some(mut decoder) = Decoder::new(Codec::Hevc, &private) else { panic!("ingen avkodare för HEVC") };
    let mut pictures = Vec::new();
    for packet in &list {
        decoder.push(packet);
        pictures.extend(std::iter::from_fn(|| decoder.next_picture(false)));
    }
    decoder.finish();
    pictures.extend(std::iter::from_fn(|| decoder.next_picture(true)));
    sound(&mut decoder);
    assert!(pictures.len() <= nals.len(), "{} bilder ur {} enheter", pictures.len(), nals.len());
    // Det den som ritar räknar med: planen är minst så stora som bilden,
    // och takten går att dela med.
    for picture in &pictures {
        let format = picture.format;
        assert!(format.width > 0 && format.height > 0 && format.rate.0 > 0 && format.rate.1 > 0, "{format:?}");
        let plain = picture.plain();
        for (index, picture) in (0..3).flat_map(|i| [(i, picture), (i, &plain)]) {
            let (plane, (w, h)) = (picture.plane(index), picture.format.plane(index));
            let length = match plane.samples {
                Samples::U8(samples) => samples.len(),
                Samples::U16(samples) => samples.len(),
            };
            assert_eq!((plane.width, plane.height), (w, h), "{format:?}");
            assert!(h == 0 || plane.stride >= w && length >= plane.stride * (h - 1) + w, "{format:?}: plan om {length} punkter, {} per rad", plane.stride);
        }
        totals.damaged += usize::from(picture.damaged);
        totals.woven += usize::from(!picture.progressive);
    }
    totals.pictures += pictures.len();
    totals.narrowed += if (2..5).contains(&which) { pictures.len() } else { 0 };
}

#[test]
fn trasiga_strommar_genom_spelaren() {
    // Med HEVC_OMGANG körs bara den omgången, och med HEVC_OMGANGAR så
    // många som den säger.
    let number = |name: &str| std::env::var(name).ok().map(|n| n.parse::<u64>().expect("ett tal"));
    let rounds = number("HEVC_OMGANGAR").unwrap_or(150);
    let only = number("HEVC_OMGANG");
    sources();
    // Omgångarna går i en egen tråd, så att en som hänger sig märks.
    let (report, progress) = mpsc::channel();
    let worker = std::thread::spawn(move || {
        let mut totals = Totals::default();
        for n in only.map_or(0..rounds, |n| n..n + 1) {
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| round(n, &mut totals)));
            if let Err(panic) = result {
                eprintln!("omgång {n} gick fel");
                std::panic::resume_unwind(panic);
            }
            let _ = report.send(n);
        }
        totals
    });
    let mut last = 0;
    loop {
        match progress.recv_timeout(Duration::from_secs(60)) {
            Ok(n) => last = n,
            Err(mpsc::RecvTimeoutError::Timeout) => panic!("omgången efter {last} hänger sig"),
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
    let totals = match worker.join() {
        Ok(totals) => totals,
        Err(panic) => std::panic::resume_unwind(panic),
    };
    eprintln!("trasiga strömmar genom spelaren, {rounds} omgångar: {totals:?}");
    if only.is_none() && rounds >= 150 {
        assert!(totals.pictures > 800 && totals.damaged > 20 && totals.woven > 30 && totals.narrowed > 200, "{totals:?}");
    }
}
