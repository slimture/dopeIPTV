//! Gränser: vad det värsta en ström kan hitta på får kosta i minne och
//! tid.
use crate::probe::{self, Pic, Script};
use crate::writer::{self, Writer};
use dopeplayer::demux::Packet;
use dopeplayer::video::h264::pps::SliceGroups;
use dopeplayer::video::h264::slice::{SliceHeader, SliceType};
use dopeplayer::video::h264::{Decoder, Event, Frontend};
use std::alloc::{GlobalAlloc, Layout, System};
use std::cell::Cell;
use std::time::Instant;

/// Räknar minnet som varje tråd har begärt, så att ett test ser sin
/// egen topp fast andra tester kör samtidigt.
struct Counting;

thread_local! {
    static NOW: Cell<usize> = const { Cell::new(0) };
    static PEAK: Cell<usize> = const { Cell::new(0) };
}

fn count(added: usize, removed: usize) {
    let _ = NOW.try_with(|now| {
        now.set((now.get() + added).saturating_sub(removed));
        let _ = PEAK.try_with(|peak| peak.set(peak.get().max(now.get())));
    });
}

unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        count(layout.size(), 0);
        unsafe { System.alloc(layout) }
    }

    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        count(0, layout.size());
        unsafe { System.dealloc(ptr, layout) }
    }

    unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        count(size, layout.size());
        unsafe { System.realloc(ptr, layout, size) }
    }
}

#[global_allocator]
static COUNTING: Counting = Counting;

const MIB: usize = 1 << 20;

/// Kör `work` och säger hur mycket minne tråden som mest höll utöver
/// det den hade före.
pub fn measured<R>(work: impl FnOnce() -> R) -> (R, usize) {
    let before = NOW.with(Cell::get);
    PEAK.with(|peak| peak.set(before));
    let result = work();
    (result, PEAK.with(Cell::get).saturating_sub(before))
}

/// Vad en körning kostade: mest minne utöver det som fanns före, antal
/// bilder som kom ut, och byte per sekund.
#[derive(Debug, Clone, Copy)]
struct Cost {
    peak: usize,
    pictures: usize,
    speed: f64,
}

/// Matar en ny `Frontend` med `first` och sedan `total` byte som `fill`
/// lägger i paket om `size` byte. Det som kommer ut kastas genast.
fn feed(first: &[u8], total: usize, size: usize, mut fill: impl FnMut(&mut Vec<u8>)) -> Cost {
    let mut packet = Packet { track: 0, pts: None, discontinuity: false, data: Vec::with_capacity(2 * size + first.len()), ..Packet::default() };
    let before = NOW.with(Cell::get);
    PEAK.with(|peak| peak.set(before));
    let started = Instant::now();
    let mut frontend = Frontend::new();
    packet.data.extend(first);
    let (mut fed, mut pictures) = (0, 0);
    while fed < total {
        while packet.data.len() < size {
            fill(&mut packet.data);
        }
        fed += packet.data.len();
        frontend.push(&packet);
        while let Some(event) = frontend.next() {
            pictures += usize::from(matches!(event, Event::Decode(_)));
        }
        packet.data.clear();
    }
    Cost { peak: PEAK.with(Cell::get) - before, pictures, speed: fed as f64 / started.elapsed().as_secs_f64() }
}

/// En skiva med startkod: huvudet och sedan `fill` byte.
fn slice(script: &Script, header: &SliceHeader, fill: usize) -> Vec<u8> {
    let mut w = Writer::default();
    writer::slice_header(&mut w, header, &script.sps, &script.pps);
    w.flag(true);
    w.align();
    w.bytes(&vec![0x55; fill]);
    let mut nal = vec![0, 0, 1];
    nal.extend(w.nal(header.nal_ref_idc, if header.idr { 5 } else { 1 }));
    nal
}

/// Parametrarna och en IDR-bild att börja med.
fn start(script: &Script) -> Vec<u8> {
    let mut stream = writer::stream(&[writer::sps(&script.sps, &[]), writer::pps(&script.pps, &script.sps, &[], false)]);
    stream.extend(slice(script, &script.header(&Pic::idr(), 0, SliceType::I), 8));
    stream
}

/// Ett manus med en så stor PPS som vi tar emot: en skivgrupp per
/// makroblock i en bild om 250 gånger 250.
fn heavy() -> Script {
    let mut script = Script::new(probe::sps(false, 16, 0), Vec::new());
    (script.sps.pic_width_in_mbs, script.sps.pic_height_in_map_units, script.sps.level_idc) = (250, 250, 52);
    let groups = SliceGroups { num_slice_groups: 2, map_type: 6, slice_group_id: vec![1; 62_500], ..SliceGroups::default() };
    script.pps.slice_groups = Some(groups);
    script
}

#[test]
fn det_varsta_en_strom_kan_gora() {
    // Debugbygget är långsamt: där räcker det att gränserna nås.
    let slow = if cfg!(debug_assertions) { 8 } else { 1 };
    let mut costs: Vec<(&str, Cost)> = Vec::new();
    let mut run = |name: &'static str, cost: Cost| {
        let (peak, speed) = (cost.peak as f64 / MIB as f64, cost.speed / MIB as f64);
        eprintln!("{name}: {peak:.1} MiB som mest, {} bilder, {speed:.1} MiB/s", cost.pictures);
        costs.push((name, cost));
    };
    let unit = [0, 0, 1, 0x65];
    run("ingen startkod", feed(&[], 24 * MIB, 65536, |data| data.extend([0x55; 4096])));
    run("bara nollor", feed(&[], 24 * MIB, 65536, |data| data.extend([0; 4096])));
    run("en enhet utan slut", feed(&unit, 24 * MIB, 65536, |data| data.extend([0xaa; 4096])));
    run("en byte i taget", feed(&unit, 9 * MIB, 1, |data| data.push(0xaa)));
    run("tomma enheter", feed(&[], 24 * MIB, 65536, |data| data.extend([0, 0, 1])));
    run("skräp", feed(&[], 24 * MIB, 65536, |data| data.extend([0, 0, 1, 0xe7, 0xff, 0xff, 0x41, 0xff])));

    // En bild som aldrig tar slut: alla skivor fortsätter den första.
    let mut script = Script::new(probe::sps(false, 16, 0), Vec::new());
    script.sps.pic_width_in_mbs = 2;
    let next = script.header(&Pic::idr(), 1, SliceType::I);
    let (large, small) = (slice(&script, &next, 100_000), slice(&script, &next, 10));
    run("en bild utan slut", feed(&start(&script), 40 * MIB, 65536, |data| data.extend(&large)));
    run("skivor utan slut", feed(&start(&script), 24 * MIB, 65536, |data| data.extend(&small)));

    // Största möjliga lucka i frame_num före varje bild.
    let mut script = Script::new(probe::sps(false, 16, 0), Vec::new());
    (script.sps.log2_max_frame_num, script.sps.gaps_in_frame_num_value_allowed) = (16, true);
    let mut frame_num = 0;
    let gaps = feed(&start(&script), 2 * MIB / slow, 4096, |data| {
        frame_num = (frame_num + 65535) % 65536;
        data.extend(slice(&script, &script.header(&Pic::p(frame_num, 2, 1), 0, SliceType::P), 0));
    });
    run("luckor", gaps);

    // Sekvensen byts före varje bild, så att den stora PPS:en måste
    // tolkas om var gång.
    let script = heavy();
    let mut other = heavy();
    other.sps.max_num_ref_frames = 15;
    let pps = writer::stream(&[writer::pps(&script.pps, &script.sps, &[], false)]);
    let mut turn = 0;
    let changes = feed(&pps, MIB / 2 / slow, 4096, |data| {
        turn += 1;
        let script = if turn % 2 == 0 { &script } else { &other };
        data.extend(writer::stream(&[writer::sps(&script.sps, &[])]));
        data.extend(slice(script, &script.header(&Pic::idr(), 0, SliceType::I), 0));
    });
    run("sekvensbyten", changes);

    // Allt på en gång: alla 256 PPS så stora de får vara och använda,
    // och sedan en bild av så stora skivor som ryms.
    let mut script = heavy();
    let mut first = writer::stream(&[writer::sps(&script.sps, &[])]);
    for id in 0..=255 {
        script.pps.id = id;
        first.extend(writer::stream(&[writer::pps(&script.pps, &script.sps, &[], false)]));
        first.extend(slice(&script, &script.header(&Pic::idr(), 0, SliceType::I), 0));
    }
    let huge = slice(&script, &script.header(&Pic::idr(), 1, SliceType::I), 7 * MIB);
    let all = feed(&first, 40 * MIB, 65536, |data| data.extend(&huge));
    run("allt på en gång", all);

    let cost = |name: &str| costs.iter().find(|(n, _)| *n == name).unwrap().1;
    // Gränserna nås: en enhet på 8 MiB, en bild på 16 MiB.
    assert!(cost("en enhet utan slut").peak >= 8 * MIB && cost("en bild utan slut").peak >= 16 * MIB);
    assert_eq!((cost("en bild utan slut").pictures, cost("allt på en gång").pictures), (0, 255));
    assert!(cost("luckor").pictures > 20_000 && cost("sekvensbyten").pictures > 1000);
    // Och längre än så här växer det aldrig.
    let worst = costs.iter().map(|(_, cost)| cost.peak).max().unwrap();
    assert!(worst <= 80 * MIB, "{} MiB", worst / MIB);
    // Inget får gå i stå. Måttet är grovt, för andra tester kör samtidigt.
    for (name, cost) in &costs {
        assert!(cost.speed * slow as f64 > 20_000.0, "{name}: {:.0} byte i sekunden", cost.speed);
    }
}

/// Tusentals bilder i ett enda paket: små i strömmen, stora i minnet.
/// Avkodaren ska hålla ett fast antal och låta resten ligga tills
/// bilderna hämtas, och ändå ge allihop.
#[test]
fn avkodaren_haller_inte_fler_bilder_an_den_far() {
    let mut script = Script::new(probe::sps(false, 4, 0), Vec::new());
    (script.sps.pic_width_in_mbs, script.sps.pic_height_in_map_units, script.sps.level_idc) = (80, 45, 40);
    let count = if cfg!(debug_assertions) { 600 } else { 3000 };
    let mut stream = start(&script);
    for n in 1..=count {
        stream.extend(slice(&script, &script.header(&Pic::p(n % 16, 2 * n as i32 % 64, 1), 0, SliceType::P), 0));
    }
    // En yta: ljushet och färg med kant, och det som sparas per makroblock.
    let surface = 80 * 45 * 1024;
    for threads in [0, 4] {
        let ((waiting, pictures), peak) = measured(|| {
            let mut decoder = Decoder::with_threads(threads);
            decoder.push(&Packet { data: stream.clone(), ..Packet::default() });
            decoder.finish();
            let waiting = decoder.pending();
            let mut pictures = 0;
            while decoder.next().is_some() {
                pictures += 1;
            }
            assert_eq!(decoder.panics(), 0);
            (waiting, pictures)
        });
        eprintln!("{threads} trådar: {waiting} bilder väntade, {pictures} kom ut, {:.1} MiB som mest", peak as f64 / MIB as f64);
        assert!(waiting <= 32, "{waiting} bilder väntar");
        assert_eq!(pictures, count as usize + 1);
        // De som väntar, bildminnet och de som är på gång.
        assert!(peak < 60 * surface + 2 * stream.len(), "{} MiB", peak / MIB);
    }
}
