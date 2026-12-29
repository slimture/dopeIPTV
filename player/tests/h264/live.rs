//! Direktsänd tv: börja mitt i strömmen, tappa paket, byta format. FFmpeg
//! är facit för vilka bilder som blir rätt: en bild är rätt om den är
//! lika, bildpunkt för bildpunkt, som när hela strömmen avkodas.
use crate::probe::{self, Pic, Script};
use crate::tools::{self, Output, Random};
use crate::writer;
use crate::x264;
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::{Event, Frontend, Kind, Trust};
use std::collections::{HashMap, HashSet};

const SOURCE: &str = "testsrc2=size=320x240:rate=25";
/// En IDR-bild var tolfte bild.
const CLOSED: &[&str] = &["-bf", "2", "-x264-params", "keyint=12:min-keyint=12:scenecut=0"];
/// I-bilder med återhämtningspunkt i stället, och B-bilder före dem
/// som hämtar ur bilderna innan.
const OPEN: &[&str] = &["-bf", "2", "-refs", "3", "-x264-params", "keyint=12:min-keyint=12:scenecut=0:open-gop=1"];
/// Inga I-bilder alls: en remsa i taget kodas om, och en
/// återhämtningspunkt lovar en hel bild elva bilder senare.
const REFRESH: &[&str] = &["-bf", "0", "-x264-params", "keyint=12:intra-refresh=1"];
const INTERLACED: &[&str] = &["-bf", "2", "-flags", "+ilme+ildct", "-x264-params", "keyint=12:min-keyint=12:scenecut=0"];
const ALL: [(&str, &[&str]); 4] = [("sluten", CLOSED), ("öppen", OPEN), ("uppfriskning", REFRESH), ("radsprång", INTERLACED)];

/// En ström som paket, och varje bilds innehåll (som kontrollsumma) när
/// allt avkodas, med bildens tid som värde.
struct Stream {
    packets: Vec<Packet>,
    truth: HashMap<String, u64>,
}

impl Stream {
    /// `ts` är strömmen som FFmpeg ska läsa tiderna ur.
    fn new(packets: Vec<Packet>, ts: &[u8]) -> Stream {
        let probed = tools::probe(ts, "mpegts", &[]);
        let hashes = tools::hashes(&elementary(&packets), "h264", false);
        assert_eq!(hashes.len(), probed.len());
        let truth: HashMap<_, _> = hashes.into_iter().zip(probed.iter().map(|f| f.pts.unwrap())).collect();
        assert_eq!(truth.len(), probed.len(), "alla bilder ska vara olika");
        Stream { packets, truth }
    }

    fn encode(frames: u32, options: &[&str]) -> Stream {
        let ts = tools::encode(SOURCE, frames, options);
        let stream = Stream::new(tools::packets(&ts), &ts);
        assert_eq!(stream.truth.len(), frames as usize);
        stream
    }

    /// Tiderna för bilderna som FFmpeg får rätt ur de här paketen när
    /// den visar allt den kan avkoda.
    fn right(&self, packets: &[Packet]) -> HashSet<u64> {
        self.times(&tools::hashes(&elementary(packets), "h264", true))
    }

    fn times(&self, hashes: &[String]) -> HashSet<u64> {
        hashes.iter().filter_map(|hash| self.truth.get(hash).copied()).collect()
    }
}

/// Paketens innehåll i följd: en byteström utan tider.
fn elementary(packets: &[Packet]) -> Vec<u8> {
    packets.iter().flat_map(|p| p.data.iter().copied()).collect()
}

/// Paketen utan NAL-enheterna som `drop` pekar ut. `drop` får paketets
/// nummer, enhetens nummer i paketet och enheten.
fn without(packets: &[Packet], drop: impl Fn(usize, usize, &[u8]) -> bool) -> Vec<Packet> {
    let filter = |(number, packet): (usize, &Packet)| {
        let units = tools::units(&packet.data);
        let kept = units.iter().enumerate().filter(|(n, unit)| !drop(number, *n, unit));
        let kept: Vec<Vec<u8>> = kept.map(|(_, unit)| unit.to_vec()).collect();
        Packet { data: writer::stream(&kept), ..packet.clone() }
    };
    packets.iter().enumerate().map(filter).collect()
}

/// Paketen utan dem från `at` och `length` framåt, med hålet anmält.
fn hole(packets: &[Packet], at: usize, length: usize) -> Vec<Packet> {
    let mut left = packets[..at].to_vec();
    left.extend_from_slice(&packets[at + length..]);
    left[at].discontinuity = true;
    left
}

/// Vad vi säger om de visade bilderna: tiderna för dem med nivån `level`.
fn judged(output: &Output, level: Trust) -> HashSet<u64> {
    let of = output.shown().into_iter().filter(|s| s.trust == level);
    of.map(|s| s.pts.expect("bilden har ingen tid")).collect()
}

fn count(output: &Output, level: Trust) -> usize {
    output.shown().iter().filter(|s| s.trust == level).count()
}

#[test]
fn borjar_mitt_i_strommen() {
    for (name, options) in ALL {
        let stream = Stream::encode(48, options);
        let (mut safe, mut broken) = (0, 0);
        for start in 0..26 {
            let packets = &stream.packets[start..];
            let output = tools::decode(packets);
            x264::events(&output);
            let ours = judged(&output, Trust::Safe);
            // Allt vi kallar säkert blir rätt, och allt som blir rätt har
            // vi kallat säkert.
            assert_eq!(ours, stream.right(packets), "{name}, start {start}");
            // Utan vidare visar FFmpeg just de bilderna.
            let chosen = stream.times(&tools::hashes(&elementary(packets), "h264", false));
            assert_eq!(ours, chosen, "{name}, start {start}");
            assert_eq!(ours.len(), count(&output, Trust::Safe));
            safe += ours.len();
            broken += count(&output, Trust::Broken);
            assert_eq!(output.shown().len(), ours.len() + count(&output, Trust::Broken), "{name}, start {start}");
        }
        eprintln!("{name}: 26 startpunkter, {safe} säkra och {broken} trasiga bilder");
        // B-bilderna före en öppen I-bild och bilderna innan en
        // uppfriskning är klar går inte att rädda.
        assert_eq!(broken > 0, name == "öppen" || name == "uppfriskning", "{name}");
        assert!(safe > 26 * 12);
    }
}

#[test]
fn i_bilder_utan_loften() {
    // Samma ström utan SEI: nu säger ingenting att det går att börja
    // på I-bilderna.
    let stream = unpromised();
    let (mut safe, mut probable) = (0, 0);
    for start in 1..26 {
        let packets = &stream.packets[start..];
        let output = tools::decode(packets);
        x264::events(&output);
        assert!(output.pictures().iter().all(|p| p.recovery_point.is_none() && !p.idr));
        // I-bilderna själva är säkra. Det som följer på dem är en
        // gissning, och här är gissningen rätt.
        let intra: HashSet<u64> = output.shown().iter().filter(|s| s.kind == Kind::I).map(|s| s.pts.unwrap()).collect();
        assert_eq!(judged(&output, Trust::Safe), intra, "start {start}");
        let guessed = judged(&output, Trust::Probable);
        let both: HashSet<u64> = intra.union(&guessed).copied().collect();
        assert_eq!(both, stream.right(packets), "start {start}");
        assert_eq!(count(&output, Trust::Uncertain), 0);
        safe += intra.len();
        probable += guessed.len();
    }
    eprintln!("utan SEI: 25 startpunkter, {safe} säkra och {probable} troliga bilder");
    assert!(probable > 5 * safe);
}

#[test]
fn vantar_inte_for_evigt() {
    // Utan SEI har en ström med uppfriskning ingenting att börja på.
    let ts = tools::encode(SOURCE, 48, REFRESH);
    let whole = Stream::new(tools::packets(&ts), &ts);
    let packets = without(&whole.packets[1..], |_, _, unit| unit[0] & 31 == 6);
    // Parametrarna kommer först med den tolfte bilden: 36 går att läsa.
    let output = tools::decode(&packets);
    assert_eq!((output.frontend.skipped, output.events.len()), (36, 0));
    // Med kortare tålamod avkodas resten, men utan löften.
    let mut frontend = Frontend::new();
    frontend.patience = 5;
    let output = tools::feed(frontend, &packets);
    x264::events(&output);
    assert_eq!((output.frontend.skipped, output.shown().len(), count(&output, Trust::Broken)), (5, 31, 31));
    // Bilderna blir rätt efter ett varv, fast ingen kan veta det.
    let right = judged(&output, Trust::Broken).intersection(&whole.right(&packets)).count();
    eprintln!("utan startpunkt: 31 bilder visas som trasiga, FFmpeg får {right} av dem rätt");
    assert!(right > 10);
}

#[test]
fn vantar_inte_heller_pa_blandade_bilder() {
    // Bilderna i ett manus börjar med en I-skiva och fortsätter med
    // P-skivor: de ser ut som startpunkter tills de är slut.
    let pics = std::iter::once(Pic::idr()).chain((1..=12).map(|n| Pic::p(n, 2 * n as i32, 1))).collect();
    let script = Script::new(probe::sps(false, 1, 0), pics);
    // Utan IDR-bilden finns ingenting att börja på.
    let nals: Vec<Vec<u8>> = script.nals().into_iter().filter(|(number, _)| *number != Some(0)).map(|(_, nal)| nal).collect();
    let packet = Packet { track: 0, pts: None, discontinuity: false, data: writer::stream(&nals), ..Packet::default() };
    let output = tools::decode(std::slice::from_ref(&packet));
    assert_eq!((output.frontend.skipped, output.events.len()), (12, 0));
    let mut frontend = Frontend::new();
    frontend.patience = 5;
    let output = tools::feed(frontend, &[packet]);
    x264::events(&output);
    assert_eq!((output.frontend.skipped, output.pictures().len(), count(&output, Trust::Broken)), (5, 7, 7));
}

/// Öppen GOP utan SEI: I-bilder som ingenting är lovat om.
fn unpromised() -> Stream {
    let ts = tools::encode(SOURCE, 48, OPEN);
    let whole = Stream::new(tools::packets(&ts), &ts);
    let packets = without(&whole.packets, |_, _, unit| unit[0] & 31 == 6);
    Stream { packets, truth: whole.truth }
}

#[test]
fn hal_i_strommen() {
    let mut streams: Vec<(&str, Stream)> = ALL.iter().map(|&(name, options)| (name, Stream::encode(48, options))).collect();
    streams.push(("utan SEI", unpromised()));
    for (name, stream) in streams {
        // Säkra, troliga, osäkra och trasiga bilder: hur många som blev
        // rätt och fel.
        let mut total = [[0usize; 2]; 4];
        for at in 1..40 {
            for length in 1..4 {
                let packets = hole(&stream.packets, at, length);
                let right = stream.right(&packets);
                let output = tools::decode(&packets);
                x264::events(&output);
                assert!(output.frontend.losses > 0);
                for (n, level) in [Trust::Safe, Trust::Probable, Trust::Uncertain, Trust::Broken].into_iter().enumerate() {
                    let ours = judged(&output, level);
                    let good = ours.intersection(&right).count();
                    total[n][0] += good;
                    total[n][1] += ours.len() - good;
                    // Det säkra ska vara rätt. Det troliga och det osäkra är
                    // det också i de här strömmarna, men det är uppmätt och
                    // inget löfte.
                    assert!(level == Trust::Broken || good == ours.len(), "{name}, hål {at}+{length}: {level:?} men fel");
                }
            }
        }
        let [safe, probable, uncertain, broken] = total;
        eprintln!("{name}: 117 hål, säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
        let right = safe[0] + probable[0] + uncertain[0] + broken[0];
        // Inte på tomgång: det mesta som blir rätt säger vi också går att
        // visa, och det som blir fel finns med bland det trasiga.
        assert!((safe[0] + probable[0]) * 10 > right * 9 && broken[0] * 20 < right && broken[1] > 100, "{name}");
        assert_eq!(probable[0] > 0, name == "utan SEI", "{name}");
    }
}

#[test]
fn tappat_paket_i_transportstrommen() {
    let ts = tools::encode(SOURCE, 48, CLOSED);
    let whole = tools::packets(&ts);
    let stream = Stream::new(whole.clone(), &ts);
    let video = whole[0].track;
    let pid = |packet: &[u8]| u32::from(packet[1] & 0x1f) << 8 | u32::from(packet[2]);
    let (mut tried, mut safe) = (0, 0);
    // Bara paket som bär något av bilden, och inte den sista bildens.
    let carries = |at: &usize| pid(&ts[188 * at..]) == video && ts[188 * at + 3] & 0x10 != 0;
    for at in (20..ts.len() / 188 - 40).step_by(7).filter(carries) {
        let mut damaged = ts[..188 * at].to_vec();
        damaged.extend_from_slice(&ts[188 * (at + 1)..]);
        let packets = tools::packets(&damaged);
        // Bilden som paketet hörde till bär märket och har kvar resten. Var
        // det bildens första paket är den borta, och bilden före bär märket.
        assert!(whole.len() - packets.len() <= 1, "paket {at}");
        assert_eq!(packets.iter().filter(|p| p.torn).count(), 1, "paket {at}");
        assert!(!packets.iter().any(|p| p.discontinuity), "paket {at}");
        let output = tools::decode(&packets);
        x264::events(&output);
        assert_eq!(output.frontend.losses, 1 + output.pictures().iter().filter(|p| p.gap > 0).count() as u64);
        // FFmpeg läser samma skadade ström och avkodar även den halva bilden.
        let right = stream.times(&tools::hashes(&damaged, "mpegts", true));
        let ours = judged(&output, Trust::Safe);
        assert!(ours.is_subset(&right), "paket {at}");
        tried += 1;
        safe += ours.len();
    }
    eprintln!("tappade paket: {tried} försök, {safe} säkra bilder");
    assert!(tried >= 10 && safe > 30 * tried);
}

/// Två strömmar efter varandra, den andra i ett annat format och med
/// tider som börjar efter den förstas.
fn spliced() -> (Vec<Packet>, Vec<Packet>, Stream) {
    let first = tools::encode(SOURCE, 24, CLOSED);
    let options = [CLOSED, &["-output_ts_offset", "2"]].concat();
    let second = tools::encode("testsrc2=size=480x272:rate=25", 24, &options);
    let (a, b) = (tools::packets(&first), tools::packets(&second));
    let stream = Stream::new([&a[..], &b[..]].concat(), &[&first[..], &second[..]].concat());
    (a, b, stream)
}

/// Ytorna som är avkodade men inte släppta när bild nummer `picture`
/// ska avkodas, och hur många bilder som har visats då.
fn before(output: &Output, picture: usize) -> (HashSet<u32>, usize) {
    let (mut live, mut shown, mut decoded) = (HashSet::new(), 0, 0);
    for event in &output.events {
        match event {
            Event::Decode(_) if decoded == picture => break,
            Event::Decode(p) => {
                live.insert(p.id);
                decoded += 1;
            }
            Event::Show(_) => shown += 1,
            Event::Free(id) => {
                live.remove(id);
            }
        }
    }
    (live, shown)
}

#[test]
fn byter_format_mitt_i_strommen() {
    let (_, _, stream) = spliced();
    let output = tools::decode(&stream.packets);
    let es = elementary(&stream.packets);
    let mut checked = x264::Checked::default();
    x264::headers(&output, &tools::trace(&es, "h264"), &mut checked);
    x264::memory(&output, &tools::debug(&es, "h264"), &mut checked);
    x264::events(&output);
    eprintln!("byte av format: {checked:?}");
    assert_eq!((checked.sps, checked.slices, checked.dpb), (4, 48, 48));
    let pictures = output.pictures();
    let sizes: Vec<_> = pictures.iter().map(|p| p.sps.coded_size()).collect();
    assert!(sizes[..24].iter().all(|&s| s == (320, 240)) && sizes[24..].iter().all(|&s| s == (480, 272)));
    // Bara den första bilden i varje format säger att något är nytt, och
    // då är allt det gamla visat och släppt.
    let new: Vec<usize> = (0..48).filter(|&n| pictures[n].new_sequence).collect();
    assert_eq!(new, [0, 24]);
    assert_eq!(before(&output, 24), (HashSet::new(), 24));
    // Visningsordningen går inte över bytet.
    let times: Vec<u64> = output.shown().iter().map(|s| s.pts.unwrap()).collect();
    assert!(times.is_sorted() && times.len() == 48);
    assert_eq!(judged(&output, Trust::Safe), stream.right(&stream.packets));
    assert_eq!(count(&output, Trust::Safe), 48);
}

#[test]
fn nytt_format_utan_idr_bild() {
    // Den andra strömmens första bild går förlorad, men inte parametrarna.
    let (a, _, whole) = spliced();
    let packets = without(&whole.packets, |packet, _, unit| packet == a.len() && unit[0] & 31 == 5);
    let stream = Stream { packets, truth: whole.truth };
    let output = tools::decode(&stream.packets);
    x264::events(&output);
    // Det nya formatet går inte att avkoda förrän nästa IDR-bild: elva
    // bilder hoppas över, och ingen av dem lämnas ut i fel format.
    let pictures = output.pictures();
    assert_eq!((pictures.len(), output.frontend.skipped, output.frontend.losses), (36, 11, 1));
    let new: Vec<usize> = (0..36).filter(|&n| pictures[n].new_sequence).collect();
    assert_eq!(new, [0, 24]);
    assert!(pictures[24].idr && pictures[24].sps.coded_size() == (480, 272));
    assert_eq!(before(&output, 24), (HashSet::new(), 24));
    let ours = judged(&output, Trust::Safe);
    assert_eq!((ours.len(), count(&output, Trust::Safe), output.shown().len()), (36, 36, 36));
    assert_eq!(ours, stream.right(&stream.packets));
}

/// Allt som kommer ut, som text att jämföra.
fn text(output: &Output) -> String {
    format!("{:?}", output.events)
}

#[test]
fn styckningen_spelar_ingen_roll() {
    let ts = tools::encode(SOURCE, 30, &["-bf", "2", "-flags", "+ilme+ildct", "-x264-params", "slices=3"]);
    let packets = tools::packets(&ts);
    let expected = tools::decode(&packets);
    assert_eq!((expected.pictures().len(), expected.shown().len()), (30, 30));
    // Varje paket i två bitar efter första startkoden, där bara den
    // första biten bär tiden.
    let mut random = Random(0x9e3779b97f4a7c15);
    for _ in 0..5 {
        let mut pieces = Vec::new();
        for packet in &packets {
            let at = 4 + random.below(packet.data.len() - 3);
            pieces.push(Packet { data: packet.data[..at].to_vec(), ..packet.clone() });
            pieces.push(Packet { data: packet.data[at..].to_vec(), pts: None, ..packet.clone() });
        }
        assert!(text(&tools::decode(&pieces)) == text(&expected), "delade paket ger något annat");
    }
    // En byteström utan tider, i bitar av alla storlekar.
    let es = elementary(&packets);
    let chunked = |size: usize| -> Vec<Packet> {
        es.chunks(size).map(|data| Packet { track: 0, pts: None, discontinuity: false, data: data.to_vec(), ..Packet::default() }).collect()
    };
    let plain = text(&tools::decode(&chunked(es.len())));
    for size in [1, 2, 3, 5, 188, 1000, 4096] {
        assert!(text(&tools::decode(&chunked(size))) == plain, "bitar om {size} byte ger något annat");
    }
}

#[test]
fn enheter_en_och_en() {
    let ts = tools::encode(SOURCE, 36, OPEN);
    let packets = tools::packets(&ts);
    let expected = tools::decode(&packets);
    // Samma sak NAL-enhet för NAL-enhet, som ur en fil med ett paket per
    // bild. Då behöver ingen bild vänta på nästa.
    let mut frontend = Frontend::new();
    let mut events = Vec::new();
    for (n, packet) in packets.iter().enumerate() {
        for unit in tools::units(&packet.data) {
            frontend.push_nal(unit, packet.pts);
        }
        frontend.end_of_access_unit();
        events.extend(std::iter::from_fn(|| frontend.next()));
        let decoded = events.iter().filter(|e| matches!(e, Event::Decode(_))).count();
        assert_eq!(decoded, n + 1, "bilden kommer när dess paket är slut");
    }
    frontend.finish();
    events.extend(std::iter::from_fn(|| frontend.next()));
    let output = Output { events, frontend };
    assert!(text(&output) == text(&expected), "push_nal ger något annat än push");
    // Ett hål anmäls med `discontinuity` och ger samma omdömen som
    // paketets märke.
    let (mut uncertain, mut broken) = (0, 0);
    for (at, length) in [(13, 1), (14, 1), (15, 1), (16, 2)] {
        let expected = tools::decode(&hole(&packets, at, length));
        let mut frontend = Frontend::new();
        let mut events = Vec::new();
        for (n, packet) in packets.iter().enumerate().filter(|(n, _)| !(at..at + length).contains(n)) {
            if n == at + length {
                frontend.discontinuity();
            }
            for unit in tools::units(&packet.data) {
                frontend.push_nal(unit, packet.pts);
            }
            frontend.end_of_access_unit();
            events.extend(std::iter::from_fn(|| frontend.next()));
        }
        frontend.finish();
        events.extend(std::iter::from_fn(|| frontend.next()));
        let output = Output { events, frontend };
        assert!(text(&output) == text(&expected), "discontinuity ger något annat än paketets märke, hål {at}+{length}");
        uncertain += count(&output, Trust::Uncertain);
        broken += count(&output, Trust::Broken);
    }
    eprintln!("anmälda hål: {uncertain} osäkra och {broken} trasiga bilder");
    assert!(uncertain > 0 && broken > 0);
}

#[test]
fn tappade_skivor() {
    // Fyra skivor per bild. Enheterna i ett paket: avgränsare, SEI och
    // sedan skivorna.
    let ts = tools::encode(SOURCE, 24, &["-bf", "0", "-x264-params", "slices=4:keyint=12:min-keyint=12:scenecut=0"]);
    let whole = Stream::new(tools::packets(&ts), &ts);
    let slices = |packet: &Packet| tools::units(&packet.data).iter().filter(|u| u[0] & 31 == 1).count();
    assert!(whole.packets[1..12].iter().all(|p| slices(p) == 4));
    let time = whole.packets[5].pts.unwrap();
    let fifth = tools::units(&whole.packets[5].data);
    let fifth: Vec<Vec<u8>> = fifth.into_iter().filter(|u| u[0] & 31 == 1).map(<[u8]>::to_vec).collect();
    // first_mb_in_slice är noll i den första skivan och bara där.
    assert!(fifth[0][1] & 0x80 != 0 && fifth[1..].iter().all(|u| u[1] & 0x80 == 0));
    for lost in 0..4 {
        // Skivan försvinner ur bild 5 utan att något anmäls.
        let packets = without(&whole.packets, |packet, _, unit| packet == 5 && unit == &fifth[lost][..]);
        let right = whole.right(&packets);
        let output = tools::decode(&packets);
        x264::events(&output);
        let pictures = output.pictures();
        assert_eq!((pictures.len(), pictures[5].slices.len(), pictures[4].slices.len()), (24, 3, 4));
        assert_eq!(pictures[5].pts, Some(time), "bilden behåller sin tid");
        let safe = judged(&output, Trust::Safe);
        if lost == 0 {
            // Utan första skivan syns det att bilden inte är hel: den och
            // allt som bygger på den är trasigt fram till nästa IDR-bild.
            assert_eq!(pictures[5].trust, Trust::Broken);
            assert_eq!((safe.len(), count(&output, Trust::Broken)), (17, 7));
            assert_eq!(safe, right);
        } else {
            // Känd lucka: en skiva som försvinner spårlöst senare i bilden
            // märks inte utan att avkoda makroblocken. Bilden kallas säker
            // fast FFmpeg får den fel.
            assert_eq!(safe.len(), 24);
            assert!(right.len() < 24 && !right.contains(&time));
        }
    }
    // En skiva som kommer fram men inte går att läsa märks alltid.
    let mut damaged = whole.packets.clone();
    let mut units: Vec<Vec<u8>> = tools::units(&damaged[5].data).into_iter().map(<[u8]>::to_vec).collect();
    let third = units.iter().position(|u| u[0] & 31 == 1).unwrap() + 2;
    units[third][0] |= 0x80;
    damaged[5].data = writer::stream(&units);
    let output = tools::decode(&damaged);
    assert_eq!((output.pictures()[5].trust, output.pictures()[5].slices.len(), output.frontend.dropped), (Trust::Broken, 3, 1));
    assert_eq!(judged(&output, Trust::Safe).len(), 17);
}

/// Bilderna på `threads` trådar, som luma rad för rad.
fn luma(packets: &[Packet], threads: usize) -> Vec<(Option<u64>, Vec<u8>)> {
    use dopeplayer::video::{Decoder, Samples};
    let mut decoder = Decoder::with_threads(dopeplayer::demux::Codec::H264, &[], threads).unwrap();
    for packet in packets {
        decoder.push(packet);
    }
    decoder.finish();
    let mut out = Vec::new();
    while let Some(picture) = decoder.next_picture(true) {
        let (width, height) = picture.format.plane(0);
        let view = picture.plane(0);
        let Samples::U8(samples) = view.samples else { panic!("åtta bitar") };
        out.push((picture.pts, (0..height).flat_map(|y| &samples[y * view.stride..][..width]).copied().collect()));
    }
    out
}

/// En kamera som sveper, och en skiva mitt i bilden som inte kom fram: det
/// som lånas ur bilden intill följer med i svepet i stället för att stå still.
#[test]
fn det_som_saknas_foljer_rorelsen() {
    let sweep = "mandelbrot=size=640x480:rate=1:start_scale=0.3:end_pts=1,trim=end_frame=1,loop=-1:1,setpts=N/25/TB,fps=25,crop=320:256:4*n:64";
    for (name, extra) in [("helbild", &[][..]), ("radsprång", &["-flags", "+ilme+ildct"][..])] {
        let mut options = vec!["-bf", "0", "-x264-params", "slices=4:keyint=30:min-keyint=30:scenecut=0"];
        options.extend(extra);
        let packets = tools::packets(&tools::encode(sweep, 24, &options));
        let whole = luma(&packets, 1);
        let third = tools::units(&packets[12].data).into_iter().filter(|u| u[0] & 31 == 1).nth(2).unwrap().to_vec();
        let lost = without(&packets, |packet, _, unit| packet == 12 && unit == &third[..]);
        let mended = luma(&lost, 1);
        assert!(mended == luma(&lost, 8), "{name}: antalet trådar ändrar bilden");
        assert_eq!(whole.len(), mended.len());
        let noise = |a: &[u8], b: &[u8]| a.iter().zip(b).map(|(a, b)| f64::from(a.abs_diff(*b)).powi(2)).sum::<f64>() / a.len() as f64;
        let hurt = noise(&whole[12].1, &mended[12].1);
        // Så fel blir samma rader om de står kvar som i bilden före.
        let rows = 320 * 128..320 * 192;
        let still = noise(&whole[12].1[rows.clone()], &whole[11].1[rows]) / 4.0;
        eprintln!("{name}: {hurt:.1} med rörelsen, {still:.1} om det stod still");
        assert!(hurt > 0.0 && hurt < still / 4.0, "{name}: {hurt} mot {still}");
    }
}
