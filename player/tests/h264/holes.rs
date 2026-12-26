//! Fältkodat (PAFF) som direktsänd tv: börja mitt i strömmen och tappa
//! fält. libx264 kodar aldrig fälten var för sig, så strömmarna är manus
//! som visar sina egna listor (se `probe`). Hela strömmen jämförs med
//! FFmpeg. För det som blir kvar efter ett hål är facit en uträkning:
//! ett fält blir rätt om det har samma listor som i hela strömmen och
//! bara hämtar ur fält som själva blir rätt. FFmpeg duger inte som facit
//! där, för den tappar mer än den behöver (uppmätt i `tappade_falt`).
use crate::probe::{self, Pic, Rows, Script};
use crate::tools::{self, Output};
use crate::writer;
use crate::x264;
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::sei::RecoveryPoint;
use dopeplayer::video::h264::slice::Modification;
use dopeplayer::video::h264::{Event, Structure, Trust};
use std::collections::{HashMap, HashSet};

/// Fyra bildgrupper som i en sändning: två B-bilder mellan ankarbilderna,
/// och varje bild som två fält med det övre först. Bokstaven säger vad
/// bilden är och talet var den står i visningsordning: D är en IDR-bild,
/// R en I-bild med återhämtningspunkt och I en I-bild som inget lovar.
/// J och K är som I och R, men med båda fälten intrakodade. Ett litet b
/// är en B-bild med fyra platser i sin första lista.
const BROADCAST: &str = "D0 P3 B1 B2 P6 B4 B5 P9 B7 B8 R12 B10 B11 P15 B13 B14 P18 B16 B17 P21 B19 B20 \
                         I24 B22 B23 P27 B25 B26 P30 B28 B29 P33 B31 B32 D0 P3 B1 B2";

/// Samma sak med den olovade I-bilden före återhämtningspunkten.
const SWAPPED: &str = "D0 P3 B1 B2 P6 B4 B5 P9 B7 B8 I12 B10 B11 P15 B13 B14 P18 B16 B17 P21 B19 B20 \
                       R24 B22 B23 P27 B25 B26 P30 B28 B29 P33 B31 B32 D0 P3 B1 B2";

/// Med båda fälten i I-bilderna intrakodade.
const BOTH: &str = "D0 P3 B1 B2 P6 B4 B5 J9 B7 B8 P12 B10 B11 P15 B13 B14 K18 B16 B17 P21 B19 B20 D0 P3 B1 B2";

/// Mest referenser, så att frame_num går ett helt varv på sexton bilder.
const LONG: &str = "D0 P1 P2 P3 P4 P5 P6 P7 P8 P9 P10 P11 P12 P13 P14 P15 P16 P17 P18 P19 P20 P21 P22 \
                    R25 B23 B24 P28 B26 B27 P31 B29 B30";

/// En ström efter en plan, och när varje fält ska visas (i fält räknat).
/// Med `crossing` hämtar P-bilden efter en olovad I-bild också ur
/// bilderna före den.
fn script(plan: &str, crossing: bool) -> (Script, Vec<u64>) {
    let (mut pics, mut times) = (Vec::new(), Vec::new());
    // Referenser sedan IDR-bilden och sedan I-bilden.
    let (mut refs, mut since, mut plain) = (0u32, 0, false);
    // Tiden för sekvensens första fält, och för det första efter den.
    let (mut base, mut end) = (0, 0);
    for word in plan.split_whitespace() {
        let (kind, place) = word.split_at(1);
        let place: i32 = place.parse().unwrap();
        let (top, bottom) = ((2 * place) % 64, (2 * place + 1) % 64);
        if kind == "D" {
            (refs, base) = (0, end);
        }
        let frame_num = refs % 16;
        let (first, second) = match kind {
            "D" => (Pic::idr(), Pic::p(0, bottom, 1)),
            "R" | "I" | "J" | "K" => {
                let mut first = Pic::i(frame_num, top);
                if kind == "R" || kind == "K" {
                    let (exact_match, broken_link) = (true, false);
                    let point = RecoveryPoint { recovery_frame_cnt: 0, exact_match, broken_link, changing_slice_group_idc: 0 };
                    first.sei.push(writer::recovery_point(&point));
                }
                // Andra fältet hämtar ur det första, inte ur bilden före.
                let second = Pic::p(frame_num, bottom, 1).change(0, &[Modification::Subtract(0)]);
                (first, if kind == "J" || kind == "K" { Pic::i(frame_num, bottom) } else { second })
            }
            "P" => {
                let active = if since > 1 || (crossing && plain) { 4 } else { 2 };
                (Pic::p(frame_num, top, active), Pic::p(frame_num, bottom, active))
            }
            "b" => (Pic::b(frame_num, top, 4, 2), Pic::b(frame_num, bottom, 4, 2)),
            _ => (Pic::b(frame_num, top, 2, 2), Pic::b(frame_num, bottom, 2, 2)),
        };
        match kind {
            "B" | "b" => {}
            "P" => (refs, since) = (refs + 1, since + 1),
            _ => (refs, since, plain) = (refs + 1, 1, kind == "I" || kind == "J"),
        }
        pics.extend([first.top(), second.bottom()]);
        let time = base + 2 * place as u64;
        times.extend([time, time + 1]);
        end = end.max(time + 2);
    }
    (Script::new(probe::sps(true, 3, 1), pics), times)
}

/// Sändningen som paket, ett per fält.
pub fn broadcast() -> Vec<Packet> {
    let (script, times) = script(BROADCAST, false);
    let nals = script.nals();
    let mut packets: Vec<Packet> = Vec::new();
    let mut waiting = Vec::new();
    for (number, nal) in nals {
        waiting.push(nal);
        if let Some(number) = number {
            packets.push(Packet { data: writer::stream(&waiting), pts: Some(times[number] * 1800), ..Packet::default() });
            waiting.clear();
        }
    }
    packets
}

/// Ett avkodat fält: värdet i dess första block och värdet som varje
/// plats i listorna hämtar, om listorna vi lämnar ut följs. `None` där
/// platsen är tom eller pekar på något som aldrig kom.
#[derive(Debug, Clone, PartialEq)]
struct Field {
    value: u8,
    row: Vec<Option<u8>>,
    trust: Trust,
    /// Så många bilder låg i bildminnet som referenser.
    refs: usize,
}

fn contents(output: &Output) -> Vec<Field> {
    let mut surfaces: HashMap<u32, [Option<u8>; 2]> = HashMap::new();
    let mut fields = Vec::new();
    for event in &output.events {
        match event {
            Event::Decode(picture) => {
                assert!(picture.structure != Structure::Frame);
                let part = usize::from(picture.structure == Structure::Bottom);
                // Första skivan är ett I_PCM-block: 256 värden, 128 för
                // färgen och en byte som avslutar.
                let first = &picture.data[picture.slices[0].nal.clone()];
                let value = first[first.len() - 130];
                let mut held = surfaces.get(&picture.id).copied().unwrap_or_default();
                let mut row = Vec::new();
                for slice in picture.slices.iter().filter(|s| !s.header.slice_type.intra()) {
                    // Ett block per plats: först lista 0, sedan lista 1.
                    let block = slice.header.first_mb_in_slice as usize - 1;
                    assert_eq!(block, row.len(), "skivorna står i ordning");
                    let first = usize::from(slice.header.num_ref_idx_active[0]);
                    let (list, ref_idx) = if block < first { (0, block) } else { (1, block - first) };
                    let entry = slice.ref_lists[list][ref_idx];
                    row.push(entry.and_then(|entry| {
                        let frame = &picture.refs[usize::from(entry.index)];
                        let from = usize::from(entry.part == Structure::Bottom);
                        if frame.non_existing {
                            None
                        } else if frame.id == picture.id {
                            held[from]
                        } else {
                            surfaces[&frame.id][from]
                        }
                    }));
                }
                held[part] = Some(value);
                surfaces.insert(picture.id, held);
                fields.push(Field { value, row, trust: picture.trust, refs: picture.refs.len() });
            }
            Event::Free(id) => {
                surfaces.remove(id);
            }
            Event::Show(_) => {}
        }
    }
    fields
}

/// En säker bild visas aldrig före en äldre, och ingen äldre efter den.
fn ordered(output: &Output) {
    let shown = output.shown();
    for (n, later) in shown.iter().enumerate() {
        for earlier in shown[..n].iter().filter(|earlier| earlier.trust == Trust::Safe || later.trust == Trust::Safe) {
            assert!(earlier.pts.unwrap() < later.pts.unwrap(), "{:?} visas före {:?}", earlier.pts, later.pts);
        }
    }
}

/// En ström och dess facit: varje fälts rad när allt kommer fram.
struct Truth {
    script: Script,
    parameters: Packet,
    /// Ett paket per fält.
    fields: Vec<Packet>,
    rows: HashMap<u8, Vec<Option<u8>>>,
}

impl Truth {
    fn new((script, times): (Script, Vec<u64>)) -> Truth {
        // Hela strömmen: våra listor ger samma bilder som FFmpeg avkodar.
        let (_, output) = probe::run(&script);
        let whole = contents(&output);
        assert!(whole.iter().all(|f| f.trust == Trust::Safe && f.row.iter().all(Option::is_some)));
        let rows = whole.into_iter().map(|f| (f.value, f.row)).collect();
        let mut fields = vec![Vec::new(); script.pics.len()];
        let mut parameters = Vec::new();
        for (number, nal) in script.nals() {
            number.map_or(&mut parameters, |number| &mut fields[number]).push(nal);
        }
        let packet = |nals: &Vec<Vec<u8>>, time: Option<u64>| {
            Packet { track: 0, pts: time.map(|t| 1800 * t), discontinuity: false, data: writer::stream(nals), ..Packet::default() }
        };
        let fields = fields.iter().zip(times).map(|(nals, time)| packet(nals, Some(time))).collect();
        Truth { script, parameters: packet(&parameters, None), fields, rows }
    }

    /// Strömmen från fält `start`.
    fn from(&self, start: usize) -> Vec<Packet> {
        [std::slice::from_ref(&self.parameters), &self.fields[start..]].concat()
    }

    /// Strömmen utan fälten från `at` och `length` framåt, med hålet anmält.
    fn without(&self, at: usize, length: usize) -> Vec<Packet> {
        let mut packets = self.from(0);
        packets.drain(1 + at..1 + at + length);
        packets[1 + at].discontinuity = true;
        packets
    }

    /// Vilka fält som blir rätt: de som har samma rad som i hela
    /// strömmen, och bara hämtar ur fält som själva blir rätt.
    fn right(&self, fields: &[Field]) -> HashSet<u8> {
        let mut right = HashSet::new();
        for field in fields {
            if self.same(field) && field.row.iter().all(|value| right.contains(&value.unwrap())) {
                right.insert(field.value);
            }
        }
        right
    }

    fn same(&self, field: &Field) -> bool {
        field.row == self.rows[&field.value]
    }

    /// Fälten som FFmpeg visar med samma rad som i hela strömmen, när
    /// den visar allt den avkodar.
    fn seen(&self, packets: &[Packet]) -> HashSet<u8> {
        let stream: Vec<u8> = packets.iter().flat_map(|p| p.data.iter().copied()).collect();
        let (frames, _) = probe::seen_with(&self.script, &stream, true);
        let mut right = HashSet::new();
        for (part, row) in frames.iter().flat_map(|frame: &Rows| frame.iter().enumerate()) {
            let Some((&value, rest)) = row.as_ref().and_then(|row| row.split_first()) else { continue };
            let Some(pic) = self.script.pics.get(usize::from(value).wrapping_sub(1)) else { continue };
            let here = (pic.structure == Structure::Bottom) == (part == 1);
            if here && rest.iter().map(|&v| Some(v)).eq(self.rows[&value].iter().copied()) {
                right.insert(value);
            }
        }
        right
    }
}

const LEVELS: [Trust; 4] = [Trust::Safe, Trust::Probable, Trust::Uncertain, Trust::Broken];

/// Räknar fälten per nivå: hur många som blev rätt och fel.
fn tally(fields: &[Field], right: &HashSet<u8>, total: &mut [[usize; 2]; 4]) {
    for field in fields {
        let level = LEVELS.iter().position(|&level| level == field.trust).unwrap();
        total[level][usize::from(!right.contains(&field.value))] += 1;
    }
}

/// Alla hål på upp till åtta fält i en ström: fälten per nivå, och med
/// `compare` också hur många fält som har rätt rad hos oss och hos
/// FFmpeg av dem som jämfördes.
fn holes(plan: &str, compare: bool) -> ([[usize; 2]; 4], [usize; 3]) {
    let truth = Truth::new(script(plan, false));
    let count = truth.fields.len();
    assert_eq!(count, 2 * plan.split_whitespace().count());
    let (mut total, mut rows) = ([[0; 2]; 4], [0; 3]);
    // Hål i de första paketen bedöms försiktigare: se `live`.
    let holes = (8..count).flat_map(|at| (1..=8).map(move |length| (at, length)));
    for (at, length) in holes.filter(|(at, length)| at + length < count) {
        let packets = truth.without(at, length);
        let output = tools::decode(&packets);
        x264::events(&output);
        ordered(&output);
        assert_eq!(output.frontend.losses, 1 + output.pictures().iter().filter(|p| p.gap > 0).count() as u64);
        let fields = contents(&output);
        let right = truth.right(&fields);
        tally(&fields, &right, &mut total);
        for field in &fields {
            // Det säkra ska bli rätt. Här stämmer resten också: allt som
            // blir rätt går att visa, och inget annat. Det är uppmätt
            // och inget löfte.
            let good = right.contains(&field.value);
            assert_eq!(good, field.trust != Trust::Broken, "hål {at}+{length}, fält {}: {:?}", field.value, field.trust);
        }
        if compare && length <= 3 {
            let seen = truth.seen(&packets);
            for field in &fields {
                // FFmpeg får aldrig en rad rätt som vi får fel.
                assert!(truth.same(field) || !seen.contains(&field.value), "hål {at}+{length}, fält {}", field.value);
                rows[0] += usize::from(truth.same(field));
                rows[1] += usize::from(seen.contains(&field.value));
            }
            rows[2] += fields.len();
        }
    }
    (total, rows)
}

#[test]
fn tappade_falt() {
    let ([safe, probable, uncertain, broken], [ours, theirs, compared]) = holes(BROADCAST, true);
    eprintln!("tappade fält: säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
    eprintln!("tappade fält: av {compared} fält har {ours} rätt listor hos oss och {theirs} hos FFmpeg");
    assert_eq!((safe, probable, uncertain, broken), ([26760, 0], [3648, 0], [1130, 0], [0, 4826]));
    assert!(theirs < ours && 10 * ours > 9 * compared);
    let ([safe, probable, uncertain, broken], _) = holes(SWAPPED, false);
    eprintln!("med I-bilden först: säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
    assert_eq!((safe, probable, uncertain, broken), ([28844, 0], [1564, 0], [1130, 0], [0, 4826]));
}

#[test]
fn borjar_mitt_bland_falten() {
    let truth = Truth::new(script(BROADCAST, false));
    let mut total = [[0usize; 2]; 4];
    for start in 1..=68 {
        let output = tools::decode(&truth.from(start));
        x264::events(&output);
        ordered(&output);
        let fields = contents(&output);
        // Allt hoppas över fram till återhämtningspunkten (fält 21),
        // I-bilden (45) eller IDR-bilden (69).
        let first = if start <= 20 { 21 } else if start <= 44 { 45 } else { 69 };
        assert_eq!((fields[0].value, fields[0].trust), (first, Trust::Safe), "start {start}");
        assert_eq!(output.frontend.skipped, u64::from(first) - 1 - start as u64, "start {start}");
        let right = truth.right(&fields);
        tally(&fields, &right, &mut total);
        for field in &fields {
            // Efter I-bilden som inget lovar är resten en gissning, och
            // här är gissningen rätt. B-bilderna före startpunkten i
            // visningsordning går inte att rädda.
            let expected = match field.value {
                value if !right.contains(&value) => Trust::Broken,
                45 | 69.. => Trust::Safe,
                _ if first == 45 => Trust::Probable,
                _ => Trust::Safe,
            };
            assert_eq!(field.trust, expected, "start {start}, fält {}", field.value);
        }
        let leading: Vec<u8> = fields.iter().filter(|f| f.trust == Trust::Broken).map(|f| f.value).collect();
        assert_eq!(leading, if first == 69 { vec![] } else { (first + 2..first + 6).collect() }, "start {start}");
    }
    let [safe, probable, uncertain, broken] = total;
    eprintln!("start bland fälten: säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
    assert_eq!((safe, probable, uncertain, broken), ([1448, 0], [456, 0], [0, 0], [0, 176]));
}

#[test]
fn start_mellan_i_bildens_falt() {
    let truth = Truth::new(script(BOTH, false));
    let broken = |fields: &[Field]| fields.iter().filter(|f| f.trust == Trust::Broken).map(|f| f.value).collect::<Vec<u8>>();
    let exact = |fields: &[Field], what: &str| {
        let right = truth.right(fields);
        for field in fields {
            assert_eq!(right.contains(&field.value), field.trust != Trust::Broken, "{what}, fält {}", field.value);
        }
    };
    // Strömmen börjar på I-bildens andra fält (fält 16). Det går att
    // avkoda för sig, men bilden finns bara till hälften och allt efter
    // den bygger på den: gissningen tas tillbaka när paret uteblir.
    let output = tools::decode(&truth.from(15));
    x264::events(&output);
    let fields = contents(&output);
    assert_eq!((fields[0].value, fields[0].trust), (16, Trust::Safe));
    exact(&fields, "början på fält 16");
    // Trasigt fram till återhämtningspunkten (fält 33), och B-bilderna
    // före den i visningsordning.
    assert_eq!(broken(&fields), (17..=32).chain(35..=38).collect::<Vec<u8>>());
    assert_eq!((output.frontend.skipped, output.frontend.losses), (0, 1));
    // Från första fältet håller gissningen, och den är rätt här. Bara
    // B-bilderna före I-bilden i visningsordning går inte att rädda.
    let fields = contents(&tools::decode(&truth.from(14)));
    assert_eq!((fields[0].value, fields[0].trust, fields[1].trust), (15, Trust::Safe, Trust::Safe));
    exact(&fields, "början på fält 15");
    assert_eq!(broken(&fields), (17..=20).collect::<Vec<u8>>());
    let guessed = |f: &&Field| (21..=32).contains(&f.value) || (35..=38).contains(&f.value);
    assert!(fields.iter().filter(guessed).all(|f| f.trust == Trust::Probable));
    // Samma sak efter punkten: dess andra fält (34) lovar ingenting.
    let output = tools::decode(&truth.from(33));
    let fields = contents(&output);
    assert_eq!((fields[0].value, fields[0].trust), (34, Trust::Safe));
    exact(&fields, "början på fält 34");
    assert_eq!(broken(&fields), (35..=44).collect::<Vec<u8>>());
    // Ett hål tar I-bildens första fält. Det andra är ensamt kvar, och
    // det är ingenting att börja på.
    let output = tools::decode(&truth.without(14, 1));
    let fields = contents(&output);
    exact(&fields, "hål på fält 15");
    assert_eq!(broken(&fields), (17..=32).chain(35..=38).collect::<Vec<u8>>());
    assert_eq!(fields.iter().find(|f| f.value == 16).unwrap().trust, Trust::Safe);
    assert_eq!(output.frontend.losses, 1);
    // Var strömmen än börjar: det som inte kallas trasigt blir rätt.
    let mut total = [[0usize; 2]; 4];
    for start in 1..=44 {
        let output = tools::decode(&truth.from(start));
        x264::events(&output);
        ordered(&output);
        let fields = contents(&output);
        exact(&fields, &format!("början på fält {}", start + 1));
        tally(&fields, &truth.right(&fields), &mut total);
    }
    let [safe, probable, uncertain, broken] = total;
    eprintln!("alla starter: säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
    assert_eq!((safe, probable, uncertain, broken), ([638, 0], [224, 0], [0, 0], [0, 154]));
}

#[test]
fn tappade_falt_med_tva_intrafalt() {
    let ([safe, probable, uncertain, broken], _) = holes(BOTH, false);
    eprintln!("två intrafält: säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
    assert_eq!((safe, probable, uncertain, broken), ([12081, 0], [336, 0], [470, 0], [0, 2165]));
}

#[test]
fn olovad_i_bild_ar_en_gissning() {
    // Här hämtar P-bilden efter I-bilden (fält 51 och 52) också ur
    // bilderna före den, och det kan ingen se på I-bilden.
    let truth = Truth::new(script(BROADCAST, true));
    let fields = contents(&tools::decode(&truth.from(30)));
    let right = truth.right(&fields);
    assert_eq!((fields[0].value, fields[0].trust, fields[1].trust), (45, Trust::Safe, Trust::Probable));
    // Platserna som pekade på bilderna före är tomma.
    let first = fields.iter().find(|f| f.value == 51).unwrap();
    assert_eq!(first.row, [Some(45), Some(46), None, None]);
    // Allt från P-bilden till IDR-bilden blir fel, och kallas troligt.
    let guessed = |f: &&Field| f.trust == Trust::Probable && !right.contains(&f.value);
    assert_eq!(fields.iter().filter(guessed).map(|f| f.value).collect::<Vec<u8>>(), (51..=68).collect::<Vec<u8>>());
    assert!(fields.iter().all(|f| f.trust != Trust::Safe || right.contains(&f.value)));
    // Med hål i strömmen: det säkra blir ändå alltid rätt.
    let mut total = [[0usize; 2]; 4];
    for at in 8..70 {
        let fields = contents(&tools::decode(&truth.without(at, 2)));
        let right = truth.right(&fields);
        tally(&fields, &right, &mut total);
        assert!(fields.iter().all(|f| f.trust != Trust::Safe || right.contains(&f.value)), "hål {at}");
    }
    let [safe, probable, uncertain, broken] = total;
    eprintln!("olovad I-bild: säkra {safe:?}, troliga {probable:?}, osäkra {uncertain:?}, trasiga {broken:?} (rätt, fel)");
    assert_eq!((safe, probable, uncertain, broken), ([3367, 0], [240, 216], [336, 0], [0, 429]));
}

#[test]
fn gissad_start_glommer_inte_forlusten() {
    // Nedre fältet i P-bilden före I-bilden (fält 16) försvinner.
    // I-bilden lovar ingenting, och efter den kommer en
    // återhämtningspunkt. B-bilderna före den i visningsordning (fält
    // 29 till 32) har fältet som saknas bland sina fyra platser.
    let truth = Truth::new(script("D0 P3 B1 B2 P6 B4 B5 P9 B7 B8 I12 B10 B11 R15 b13 b14 P18 B16 B17", false));
    assert_eq!(truth.rows[&29][..4], [Some(21), Some(22), Some(15), Some(16)]);
    let fields = contents(&tools::decode(&truth.without(15, 1)));
    let right = truth.right(&fields);
    let field = |value: u8| fields.iter().find(|f| f.value == value).unwrap();
    assert_eq!((field(21).trust, field(22).trust, field(27).trust), (Trust::Safe, Trust::Probable, Trust::Safe));
    // Platserna har flyttat sig utan att någon är tom.
    assert_eq!(field(29).row[..4], [Some(21), Some(22), Some(15), Some(28)]);
    for field in &fields {
        assert_eq!(right.contains(&field.value), field.trust != Trust::Broken, "fält {}: {:?}", field.value, field.trust);
    }
    assert!((29..=32).all(|value| field(value).trust == Trust::Broken));
}

#[test]
fn lang_forlust_som_inte_syns() {
    // Sexton referensbilder försvinner: frame_num har gått ett helt
    // varv, så ingenting saknas vad strömmen själv visar.
    let truth = Truth::new(script(LONG, false));
    let output = tools::decode(&truth.without(8, 32));
    x264::events(&output);
    ordered(&output);
    assert!(output.pictures().iter().all(|p| p.gap == 0) && output.frontend.losses == 1);
    let fields = contents(&output);
    let right = truth.right(&fields);
    let values: Vec<u8> = fields.iter().map(|f| f.value).collect();
    assert_eq!(values, (1..=8).chain(41..=64).collect::<Vec<u8>>());
    // Bilderna efter hålet hämtar ur bilderna före det. Det går inte
    // att se, så de är osäkra och inte trasiga, men fel blir de.
    for field in &fields[8..14] {
        assert_eq!((field.trust, right.contains(&field.value)), (Trust::Uncertain, false), "fält {}", field.value);
    }
    assert_eq!(fields[8].row, [Some(7), Some(8), Some(5), Some(6)]);
    // Återhämtningspunkten (fält 47) och allt den lovar är säkert och
    // rätt. B-bilderna före den hämtar ur de osäkra.
    for field in &fields[14..] {
        let leading = (49..=52).contains(&field.value);
        let expected = if leading { (Trust::Uncertain, false) } else { (Trust::Safe, true) };
        assert_eq!((field.trust, right.contains(&field.value)), expected, "fält {}", field.value);
    }
    // Bildordningen började om lägre efter hålet, men tiden gäller: det
    // som väntade från före hålet visas först.
    let orders: Vec<i32> = output.shown().iter().map(|s| s.poc[0].unwrap()).collect();
    assert_eq!(orders[..6], [0, 2, 4, 6, -24, -22]);
    let times: Vec<u64> = output.shown().iter().map(|s| s.pts.unwrap() / 3600).collect();
    assert_eq!(times, (0..4).chain(20..32).collect::<Vec<u64>>());
    // Utan tider i paketen finns bara bildordningen att gå efter. Då
    // kommer den gamla bilden (fält 7) sent, men före startpunkten
    // (fält 47) och det den lovar.
    let mut packets = truth.without(8, 32);
    packets.iter_mut().for_each(|packet| packet.pts = None);
    let output = tools::decode(&packets);
    let pictures = output.pictures();
    let first = |id: u32| contents(&output)[pictures.iter().position(|p| p.id == id).unwrap()].value;
    let shown: Vec<u8> = output.shown().iter().map(|s| first(s.id)).collect();
    assert_eq!(shown, [1, 3, 5, 41, 43, 45, 7, 49, 51, 47, 55, 57, 53, 61, 63, 59]);
}

#[test]
fn startpunkten_ser_inte_det_gamla() {
    // Återhämtningspunktens andra fält (fält 16) hämtar här ur bilden
    // före, tvärt emot vad punkten lovar: bara så syns skillnaden.
    let (mut script, times) = script("D0 P2 B1 P4 B3 P6 B5 R8 B7 P10 B9", false);
    script.pics[15] = Pic::p(4, 17, 2).bottom();
    let truth = Truth::new((script, times));
    assert_eq!(truth.rows[&16], [Some(12), Some(15)]);
    // Ett B-fält försvinner. Efter en förlust byggs listorna för punkten
    // och det den lovar som om avkodningen började där. Fältet kallas
    // säkert fast en plats är tom: om något block använder platsen syns
    // inte utan att avkoda blocken, så löftet får gälla.
    let output = tools::decode(&truth.without(12, 1));
    x264::events(&output);
    let fields = contents(&output);
    let field = |value: u8| fields.iter().find(|f| f.value == value).unwrap();
    assert_eq!((&field(16).row[..], field(16).trust, field(16).refs), (&[Some(15), None][..], Trust::Safe, 3));
    // B-bilden före punkten i visningsordning hämtar ur det gamla, som
    // ligger kvar så länge.
    for value in [17, 18] {
        assert!(truth.same(field(value)) && field(value).trust == Trust::Uncertain && field(value).refs == 3, "fält {value}");
    }
    // Sedan är det borta: P-bilden efter har bara punkten att hämta ur.
    assert!(truth.same(field(19)) && field(19).trust == Trust::Safe && field(19).refs == 1);
}
