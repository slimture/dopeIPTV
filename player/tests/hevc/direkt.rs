//! Direktsänd tv: börja mitt i strömmen, tappa paket, byta format. En bild
//! är rätt om den är lika, punkt för punkt, som när hela strömmen avkodas,
//! och hela strömmen är jämförd med FFmpeg.
use crate::tools::{self, Random, bytes, decode, differ, kind, md5, packet, units};
use dopeplayer::demux::Packet;
use dopeplayer::video::hevc::{Decoder, Frame, Trust};
use std::collections::{HashMap, HashSet};

const SOURCE: &str = "testsrc2=size=320x240:rate=25";
/// En IDR-bild var tolfte bild.
const CLOSED: &str = "keyint=12:min-keyint=12:scenecut=0:open-gop=0:bframes=3";
/// CRA-bilder i stället, med B-bilder före som hämtar ur bilderna innan.
const OPEN: &str = "keyint=12:min-keyint=12:scenecut=0:open-gop=1:bframes=3";
/// Tre skivor i varje bild.
const SLICED: &str = "keyint=12:min-keyint=12:scenecut=0:bframes=0:slices=3";
const ALL: [(&str, &str); 3] = [("sluten", CLOSED), ("öppen", OPEN), ("skivor", SLICED)];

/// En ström som paket, och varje bilds innehåll (som kontrollsumma) när
/// allt avkodas, med bildens tid som värde.
struct Stream {
    packets: Vec<Packet>,
    truth: HashMap<String, u64>,
}

impl Stream {
    fn encode(frames: u32, params: &str) -> Stream {
        let ts = tools::encode(SOURCE, frames, &[], params);
        let packets = tools::packets(&ts);
        let (ours, _) = decode(&packets);
        let (theirs, complaints) = tools::raw(&ts, "mpegts", false);
        assert!(complaints.is_empty(), "{params}: FFmpeg klagar: {complaints}");
        if let Some(difference) = differ(&ours, &theirs) {
            panic!("{params}: {difference}");
        }
        assert!(ours.iter().all(|frame| frame.trust == Trust::Safe && !frame.damaged), "{params}");
        let truth: HashMap<_, _> = ours.iter().map(|frame| (md5(&bytes(frame)), frame.pts.unwrap())).collect();
        assert_eq!(truth.len(), frames as usize, "alla bilder ska vara olika");
        Stream { packets, truth }
    }

    /// Tiderna för bilderna som FFmpeg visar ur de här paketen, och som
    /// är rätt.
    fn chosen(&self, packets: &[Packet]) -> HashSet<u64> {
        let hashes = tools::hashes(&elementary(packets), "hevc", false);
        hashes.iter().filter_map(|hash| self.truth.get(hash).copied()).collect()
    }

    /// Är bilden den som hör till sin tid?
    fn right(&self, frame: &Frame) -> bool {
        frame.pts.is_some() && self.truth.get(&md5(&bytes(frame))).copied() == frame.pts
    }
}

/// Paketens innehåll i följd: en byteström utan tider.
fn elementary(packets: &[Packet]) -> Vec<u8> {
    packets.iter().flat_map(|p| p.data.iter().copied()).collect()
}

/// Bilderna vi går i god för: säkra enligt strömmen och hela enligt
/// avkodaren.
fn vouched(frames: &[Frame]) -> Vec<&Frame> {
    frames.iter().filter(|frame| frame.trust == Trust::Safe && !frame.damaged).collect()
}

fn times(frames: &[&Frame]) -> HashSet<u64> {
    frames.iter().map(|frame| frame.pts.expect("bilden har ingen tid")).collect()
}

/// Paketen utan dem från `at` och `length` framåt. Med `told` är hålet
/// anmält, som när transportströmmens räknare hoppar.
fn hole(packets: &[Packet], at: usize, length: usize, told: bool) -> Vec<Packet> {
    let mut left = packets[..at].to_vec();
    left.extend_from_slice(&packets[at + length..]);
    if let Some(next) = left.get_mut(at) {
        next.discontinuity = told;
    }
    left
}

#[test]
fn borjar_mitt_i_strommen() {
    for (name, params) in ALL {
        let stream = Stream::encode(40, params);
        let (mut safe, mut other, mut skipped, mut dropped) = (0, 0, 0, 0);
        for start in 0..14 {
            let packets = &stream.packets[start..];
            let (frames, mut decoder) = decode(packets);
            let ours = vouched(&frames);
            // Allt vi går i god för är rätt.
            assert!(ours.iter().all(|frame| stream.right(frame)), "{name}, start {start}");
            // Utan vidare visar FFmpeg just de bilderna.
            assert_eq!(times(&ours), stream.chosen(packets), "{name}, start {start}");
            // Inget annat kommer ut: det som inte går att avkoda hoppas över.
            assert_eq!(frames.len(), ours.len(), "{name}, start {start}");
            assert_eq!(decoder.hash_mismatches, 0);
            safe += ours.len();
            other += frames.len() - ours.len();
            skipped += decoder.frontend().skipped;
            dropped += decoder.frontend().dropped;
        }
        eprintln!("{name}: 14 startpunkter, {safe} säkra bilder, {other} andra, {skipped} överhoppade, {dropped} enheter kastade");
        assert!(safe > 14 * 20, "{name}");
        // Före första startpunkten finns inga parametrar att tolka med.
        assert!(dropped > 0, "{name}");
        // Bilderna före en öppen startpunkt hämtar ur det som inte finns.
        assert_eq!(skipped > 0, name == "öppen", "{name}");
    }
}

/// Paketen med varje NAL-enhet omgjord av `change`. `None` tar bort den.
fn rewrite(packets: &[Packet], change: impl Fn(&[u8]) -> Option<Vec<u8>>) -> Vec<Packet> {
    let one = |packet: &Packet| {
        let kept: Vec<Vec<u8>> = units(&packet.data).into_iter().filter_map(&change).collect();
        Packet { data: tools::stream(kept.iter().map(|unit| &unit[..])), ..packet.clone() }
    };
    packets.iter().map(one).collect()
}

/// Samma enhet med en annan typ.
fn retyped(unit: &[u8], to: u8) -> Vec<u8> {
    let mut unit = unit.to_vec();
    unit[0] = unit[0] & 0x81 | to << 1;
    unit
}

/// Parametrarna ur strömmens början, som ett paket.
fn parameters(packets: &[Packet]) -> Packet {
    let found = units(&packets[0].data).into_iter().filter(|unit| (32..=34).contains(&kind(unit)));
    packet(&tools::stream(found))
}

#[test]
fn borjar_mitt_i_strommen_med_kanda_parametrar() {
    // Som en kanal där parametrarna kommer oftare än startpunkterna.
    for (name, params) in ALL {
        let stream = Stream::encode(40, params);
        for start in 1..12 {
            let mut packets = vec![parameters(&stream.packets)];
            packets.extend_from_slice(&stream.packets[start..]);
            let (frames, mut decoder) = decode(&packets);
            let ours = vouched(&frames);
            assert!(ours.iter().all(|frame| stream.right(frame)), "{name}, start {start}");
            // Bilderna före första startpunkten hoppas över: ingenting
            // visas som inte är rätt.
            assert_eq!(frames.len(), ours.len(), "{name}, start {start}");
            assert!(decoder.frontend().skipped > 0, "{name}, start {start}");
            assert!(ours.len() >= 16, "{name}, start {start}: {} bilder", ours.len());
        }
    }
}

#[test]
fn talamodet_tar_slut() {
    // Ingen startpunkt på länge: efter tre bilder avkodas det som kommer,
    // men ingenting av det går vi i god för förrän startpunkten har kommit.
    let stream = Stream::encode(40, "keyint=30:min-keyint=30:scenecut=0:bframes=0");
    let mut packets = vec![parameters(&stream.packets)];
    packets.extend_from_slice(&stream.packets[5..]);
    let mut decoder = Decoder::new();
    decoder.set_threads(tools::threads());
    decoder.frontend().patience = 3;
    let mut frames = Vec::new();
    for packet in &packets {
        decoder.push(packet);
        frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    }
    decoder.finish();
    frames.extend(std::iter::from_fn(|| decoder.next_frame()));
    assert_eq!(decoder.frontend().skipped, 3);
    assert_eq!(frames.len(), 32);
    let ours = vouched(&frames);
    assert!(ours.iter().all(|frame| stream.right(frame)));
    // Bild 30 är startpunkten: de tio sista är säkra, de 22 före är det inte.
    assert_eq!(ours.len(), 10);
    assert!(frames[..22].iter().all(|frame| frame.trust == Trust::Broken && frame.damaged && !frame.key));
    assert!(frames[22].key && frames[22].trust == Trust::Safe);
}

#[test]
fn bla_och_slut_pa_sekvensen() {
    let stream = Stream::encode(40, OPEN);
    let same = |name: &str, packets: &[Packet], count: usize| {
        let (frames, _) = decode(packets);
        let (theirs, complaints) = tools::raw(&elementary(packets), "hevc", false);
        assert!(complaints.is_empty(), "{name}: FFmpeg klagar: {complaints}");
        if let Some(difference) = differ(&frames, &theirs) {
            panic!("{name}: {difference}");
        }
        assert_eq!(frames.len(), count, "{name}");
        assert_eq!(vouched(&frames).len(), count, "{name}");
        frames
    };
    let leading = stream.packets.iter().flat_map(|packet| units(&packet.data)).filter(|unit| matches!(kind(unit), 8 | 9)).count();
    assert_eq!(leading, 9);

    // BLA_W_LP: bilderna som visas före hämtar ur en annan ström, och ska bort.
    let bla = rewrite(&stream.packets, |unit| Some(if kind(unit) == 21 { retyped(unit, 16) } else { unit.to_vec() }));
    let frames = same("BLA med ledande bilder", &bla, 40 - leading);
    assert!(frames.iter().all(|frame| stream.right(frame)));

    // BLA_N_LP: inga ledande bilder alls.
    let lean = rewrite(&stream.packets, |unit| match kind(unit) {
        21 => Some(retyped(unit, 18)),
        8 | 9 => None,
        _ => Some(unit.to_vec()),
    });
    same("BLA utan ledande bilder", &lean, 40 - leading);

    // Slut på sekvensen (end of sequence) efter bilden före varje CRA-bild:
    // den börjar då om, och bilderna som väntade på att visas kastas (C.5.2.2).
    let mut ended = stream.packets.clone();
    for packet in ended.iter_mut().filter(|packet| units(&packet.data).iter().any(|unit| kind(unit) == 21)) {
        packet.data.splice(0..0, [0, 0, 0, 1, 36 << 1, 1]);
    }
    let (frames, _) = decode(&ended);
    let theirs = tools::hashes(&elementary(&ended), "hevc", false);
    let ours: Vec<String> = frames.iter().map(|frame| md5(&bytes(frame))).collect();
    assert_eq!(ours, theirs, "slut på sekvensen");
    assert!(frames.len() < 40 - leading && frames.len() > 20, "{} bilder", frames.len());
    assert!(frames.iter().all(|frame| stream.right(frame)));
}

#[test]
fn tappade_paket() {
    for (name, params) in ALL {
        let stream = Stream::encode(40, params);
        let mut order: Vec<u64> = stream.truth.values().copied().collect();
        order.sort();
        for told in [true, false] {
            let (mut safe, mut right, mut wrong, mut total) = (0, 0, 0, 0);
            for (at, length) in [(1, 1), (2, 3), (3, 1), (5, 2), (8, 1), (9, 1), (10, 4), (12, 1), (13, 1), (14, 2), (17, 3), (19, 1)] {
                let packets = hole(&stream.packets, at, length, told);
                let (frames, mut decoder) = decode(&packets);
                let ours = vouched(&frames);
                assert!(ours.iter().all(|frame| stream.right(frame)), "{name}, hål vid {at} om {length}, anmält {told}");
                assert_eq!(decoder.frontend().losses > 0, told);
                // Från startpunkten efter hålet är allt som förut.
                let late = times(&ours).into_iter().filter(|&time| time >= order[24]).count();
                assert_eq!(late, 16, "{name}, hål vid {at} om {length}, anmält {told}");
                safe += ours.len();
                total += frames.len();
                for frame in frames.iter().filter(|frame| frame.trust != Trust::Safe || frame.damaged) {
                    if stream.right(frame) { right += 1 } else { wrong += 1 }
                }
            }
            let how = if told { "anmälda" } else { "tysta" };
            eprintln!("{name}, tolv {how} hål: {total} bilder, {safe} säkra, {right} osäkra som var rätt, {wrong} som var fel");
            assert!(wrong > 0, "{name}");
        }
    }
}

/// Vänder några bitar i bilddata i ett eller två av de tjugo första
/// paketen.
fn flipped(packets: &[Packet], random: &mut Random) -> Vec<Packet> {
    let mut packets = packets.to_vec();
    for _ in 0..1 + random.below(2) {
        let packet = &mut packets[random.below(20)];
        // Bara det som följer på startkoden för en skiva.
        let slice = |i: usize| packet.data[i..i + 3] == [0, 0, 1] && packet.data[i + 3] >> 1 < 32;
        let starts: Vec<usize> = (0..packet.data.len() - 4).filter(|&i| slice(i)).collect();
        let from = starts[random.below(starts.len())] + 3;
        let end = (from + 3..packet.data.len() - 2).find(|&i| packet.data[i..i + 3] == [0, 0, 1]).unwrap_or(packet.data.len());
        for _ in 0..1 + random.below(3) {
            let at = from + random.below(end - from);
            packet.data[at] ^= 1 << random.below(8);
        }
    }
    packets
}

/// Avkodar strömmen med vända bitar, många gånger. Ger antalet bilder vi
/// gick i god för som var rätt och som var fel, och antalet andra som
/// var rätt och fel.
fn flip(stream: &Stream, rounds: u64, verify: bool) -> [usize; 4] {
    let mut order: Vec<u64> = stream.truth.values().copied().collect();
    order.sort();
    let mut counts = [0; 4];
    for round in 0..rounds {
        let packets = flipped(&stream.packets, &mut Random::round(0x4845_5643, round));
        let mut decoder = Decoder::new();
        decoder.set_threads(tools::threads());
        decoder.verify_hash = verify;
        let mut frames = Vec::new();
        for packet in &packets {
            decoder.push(packet);
            frames.extend(std::iter::from_fn(|| decoder.next_frame()));
        }
        decoder.finish();
        frames.extend(std::iter::from_fn(|| decoder.next_frame()));
        for frame in &frames {
            let vouched = frame.trust == Trust::Safe && !frame.damaged;
            counts[usize::from(!vouched) * 2 + usize::from(!stream.right(frame))] += 1;
        }
        // Från startpunkten efter det trasiga är allt som förut.
        let late = times(&vouched(&frames)).into_iter().filter(|&time| time >= order[24]).count();
        assert_eq!(late, 16, "omgång {round}");
    }
    counts
}

#[test]
fn trasiga_bilder_med_kontrollsumma() {
    // Med en summa för varje bild i strömmen vet vi vilka som är rätt,
    // vad som än har hänt med dem.
    let stream = Stream::encode(40, "keyint=12:min-keyint=12:scenecut=0:bframes=3:slices=2:hash=1");
    let [safe, missed, right, wrong] = flip(&stream, 60, true);
    eprintln!("60 omgångar med summor: {safe} säkra bilder, {right} osäkra som var rätt, {wrong} som var fel");
    assert_eq!(missed, 0, "bilder vi gick i god för var fel");
    assert!(wrong > 60);
    // Utan summorna går det som är fel men ändå följer reglerna inte att
    // upptäcka. Här mäts hur mycket det är.
    let rounds = std::env::var("HEVC_OMGANGAR").ok().map_or(60, |rounds| rounds.parse().expect("ett tal"));
    let [safe, missed, right, wrong] = flip(&stream, rounds, false);
    eprintln!("{rounds} omgångar utan summor: {safe} säkra bilder, {missed} av dem fel, {right} osäkra som var rätt, {wrong} som var fel");
    assert!(wrong > missed);
}

#[test]
fn byter_format_mitt_i_strommen() {
    let parts: [(&str, &[&str], &str); 6] = [
        ("testsrc2=size=320x240:rate=25", &[], "bframes=2:keyint=6"),
        ("testsrc2=size=160x120:rate=25", &["-pix_fmt", "yuv422p10le"], "bframes=0:ctu=16"),
        ("testsrc2=size=320x240:rate=25", &["-pix_fmt", "yuv420p10le"], "bframes=3:open-gop=1:keyint=4:min-keyint=4:scenecut=0"),
        ("testsrc2=size=322x246:rate=25", &[], "bframes=1:ctu=32:cu-lossless=1:weightp=1"),
        ("testsrc2=size=320x240:rate=25", &["-pix_fmt", "gray"], "bframes=2:signhide=0:scaling-list=default"),
        ("testsrc2=size=320x240:rate=25", &["-pix_fmt", "yuv444p12le"], "bframes=2"),
    ];
    let mut whole = Vec::new();
    let mut facit = Vec::new();
    for (source, options, params) in parts {
        let stream = tools::encode_as(source, 7, options, params, "hevc");
        let (theirs, complaints) = tools::raw(&stream, "hevc", false);
        assert!(complaints.is_empty(), "{params}: FFmpeg klagar: {complaints}");
        facit.push(theirs);
        whole.extend(stream);
    }
    // FFmpeg ensam får inte hela strömmen: den skalar om bilderna när
    // storleken ändras. Varje del är jämförd för sig.
    for size in [whole.len(), 1500] {
        let pieces: Vec<Packet> = whole.chunks(size).map(packet).collect();
        let (frames, mut decoder) = decode(&pieces);
        assert_eq!(frames.len(), 7 * parts.len());
        for (part, theirs) in facit.iter().enumerate() {
            if let Some(difference) = differ(&frames[7 * part..7 * part + 7], theirs) {
                panic!("del {part}: {difference}");
            }
        }
        assert!(frames.iter().all(|frame| frame.trust == Trust::Safe && !frame.damaged));
        assert_eq!((decoder.frontend().losses, decoder.frontend().skipped, decoder.refused), (0, 0, 0));
        let formats: HashSet<_> = frames.iter().map(|frame| (frame.format().width, frame.format().chroma, frame.format().depth_luma)).collect();
        assert_eq!(formats.len(), 6);
    }
}
