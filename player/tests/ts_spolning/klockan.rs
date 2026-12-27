//! TS-filer där klockan börjar om eller hoppar mitt i: längd, spolning och jämna tider.
use super::common::{ffmpeg, hash};
use super::{Drive, SECOND, straight};
use dopeplayer::demux::{Demuxer, Packet};
use std::collections::HashMap;

/// En fil av stycken med var sin klocka, och när varje bild och ljud egentligen ska komma.
struct Film {
    data: Vec<u8>,
    seconds: f64,
    real: HashMap<String, f64>,
}

const MPEG2: &[&str] = &["-c:v", "mpeg2video", "-g", "25", "-c:a", "mp2"];

/// Styckena är så här långa, med klockan ställd på det andra talet. Bild och ljud är olika i
/// varje, så att allt går att känna igen.
fn film(parts: &[(u32, f64)], extra: &[&str]) -> Film {
    let mut film = Film { data: Vec::new(), seconds: 0.0, real: HashMap::new() };
    for (n, (seconds, clock)) in parts.iter().enumerate() {
        let picture = format!("testsrc2=size=320x240:rate=25:duration={seconds},hue=h={}", 37 * n + 5);
        let sound = format!("anoisesrc=seed={n}:amplitude=0.1:duration={seconds}");
        let clock = clock.to_string();
        let args = ["-threads", "2", "-f", "lavfi", "-i", &picture, "-f", "lavfi", "-i", &sound];
        let data = ffmpeg(&[&args[..], extra, &["-output_ts_offset", &clock, "-f", "mpegts"]].concat(), &[]);
        film.add(data, f64::from(*seconds));
    }
    film
}

impl Film {
    fn add(&mut self, data: Vec<u8>, seconds: f64) {
        let packets = straight(&data);
        let zero = packets.iter().find_map(|p| p.pts).unwrap();
        for packet in packets.iter().filter(|p| p.pts.is_some()) {
            let away = (packet.pts.unwrap() + (1 << 33) - zero + 30 * SECOND) % (1 << 33);
            self.real.insert(hash(&packet.data), self.seconds + away as f64 / SECOND as f64 - 30.0);
        }
        self.data.extend(data);
        self.seconds += seconds;
    }

    /// Hur långt från sin riktiga plats det värsta paketet säger att det är.
    fn off(&self, packets: &[Packet]) -> f64 {
        let one = |p: &Packet| Some(p.pts? as f64 / SECOND as f64 - self.real.get(&hash(&p.data))?);
        packets.iter().filter_map(one).map(f64::abs).fold(0.0, f64::max)
    }
}

fn length(drive: &Drive) -> f64 {
    drive.demuxer.duration().map_or(0.0, |d| d as f64 / SECOND as f64)
}

/// Läser början som spelaren gör, tills slutet är undersökt.
fn begin(drive: &mut Drive) {
    while drive.demuxer.duration().is_none() && drive.step() {
        while drive.demuxer.next_packet().is_some() {}
    }
}

fn idle(drive: &mut Drive) {
    // Spelaren tar emot en bit till innan den ser att det är fullt.
    drive.step();
    while drive.demuxer.look_around() && drive.step() {
        while drive.demuxer.next_packet().is_some() {}
    }
}

/// Spolar och ger den riktiga tiden för den första bilden, och hur fel tiderna är.
fn land(drive: &mut Drive, film: &Film, goal: f64) -> Option<(f64, f64)> {
    drive.demuxer.seek((goal * SECOND as f64) as u64, None);
    let mut found = Vec::new();
    while found.len() < 400 && drive.step() {
        found.extend(std::iter::from_fn(|| drive.demuxer.next_packet()));
    }
    let video = drive.demuxer.tracks().iter().find(|t| t.codec.is_video())?.id;
    let first = found.iter().filter(|p| p.track == video).find_map(|p| film.real.get(&hash(&p.data)))?;
    Some((*first, film.off(&found)))
}

/// Spolar fram och tillbaka: största felet i plats och i tider, och hur många som inte gick.
fn around(drive: &mut Drive, film: &Film) -> (f64, f64, usize) {
    let (mut place, mut times, mut lost) = (0.0_f64, 0.0_f64, 0);
    for step in [0.9, 0.1, 0.55, 0.45, 0.97, 0.02, 0.7, 0.3, 0.51, 0.49] {
        let goal = film.seconds * step;
        match land(drive, film, goal) {
            // Till nyckelbilden före, och de kommer varje sekund.
            Some((at, off)) => (place, times) = (place.max((goal - 0.5 - at).abs() - 0.5), times.max(off)),
            None => lost += 1,
        }
    }
    (place, times, lost)
}

/// `early` är falskt när hoppet är för litet för att märkas innan det har lästs.
fn check(name: &str, film: &Film, early: bool) {
    let good = |(place, times, lost): (f64, f64, usize)| lost == 0 && place < 0.3 && times < 0.15;
    // Rakt igenom: allt kommer, och tiden går jämnt.
    let all = straight(&film.data);
    let mut drive = Drive::new(&film.data);
    let whole = drive.rest();
    let (off, after) = (film.off(&whole), length(&drive));
    let same = whole.len() == all.len() && whole.iter().zip(&all).all(|(a, b)| a.data == b.data);
    let known = around(&mut drive, film);
    // Bara början är läst, som i en lång film.
    let mut drive = Drive::new(&film.data);
    begin(&mut drive);
    let (start, asked) = (length(&drive), drive.jumps);
    idle(&mut drive);
    let (found, more) = (length(&drive), drive.jumps - asked);
    let worst = around(&mut drive, film);
    println!(
        "{name}: {:.0} s. Vid start {start:.1} efter {asked} hopp, sedan {found:.1} efter {more} till, genomläst {after:.1}. \
         Spolning {:.2} s fel, tider {:.2}, {} gick inte. Rakt igenom {off:.2} fel, spolat efter det {:.2}",
        film.seconds, worst.0, worst.1, worst.2, known.0
    );
    assert!(same, "{name}: {} av {}", whole.len(), all.len());
    assert!(off < 0.15 && (after - film.seconds).abs() < 0.3 && good(known), "{name}: {known:?}");
    assert!(asked <= 2, "{name}: {asked}");
    if early {
        assert!((found - film.seconds).abs() < 0.3 && good(worst), "{name}: {found} {worst:?}");
    }
}

#[test]
fn klockan_hoppar() {
    let cases: [(&str, &[(u32, f64)]); 15] = [
        ("till noll mitt i", &[(60, 5000.0), (60, 0.0)]),
        ("samma tid igen", &[(60, 0.0), (60, 0.0)]),
        ("två omstarter", &[(40, 0.0), (40, 0.0), (40, 0.0)]),
        ("fram 110 s", &[(60, 0.0), (60, 170.0)]),
        ("fram en timme", &[(60, 0.0), (60, 3660.0)]),
        ("bakåt fem sekunder", &[(60, 100.0), (60, 155.0)]),
        ("nära början", &[(6, 900.0), (114, 0.0)]),
        ("nära början, från noll", &[(6, 0.0), (114, 0.0)]),
        ("nära slutet", &[(114, 900.0), (6, 0.0)]),
        ("nära slutet, från noll", &[(114, 0.0), (6, 0.0)]),
        ("allra sist", &[(118, 900.0), (2, 0.0)]),
        ("fram och bakåt", &[(40, 1000.0), (40, 9000.0), (40, 3.0)]),
        ("ett varv och en omstart", &[(60, 95_413.0), (60, 7.0)]),
        ("fem stycken", &[(25, 300.0), (25, 0.0), (25, 70_000.0), (25, 100.0), (25, 2000.0)]),
        ("ett varv utan hopp", &[(60, 95_413.0), (60, 95_473.0)]),
    ];
    std::thread::scope(|scope| {
        for part in cases.chunks(4) {
            scope.spawn(move || {
                for (name, parts) in part {
                    let late = ["bakåt fem sekunder", "nära början, från noll", "ett varv och en omstart"].contains(name);
                    check(name, &film(parts, MPEG2), !late);
                }
            });
        }
    });
}

/// Ärliga filer där takten växlar, eller ett spår gör uppehåll. Ger början, längden och
/// spolningarna: de ska vara som de var innan hoppen fanns.
#[test]
fn ojamn_takt_ar_inget_hopp() {
    let noise = |when: &str| format!("color=gray:size=320x240:rate=25:duration=60,geq=lum='if({when},random(1)*255,16)':cb=128:cr=128");
    // Efter namnet: så lång var filen, och så många hopp tog det att få veta det, innan hoppen i
    // klockan räknades. Det sista är fel, men ska inte ändras av det här.
    let films: [(&str, f64, usize, String, &[&str]); 9] = [
        ("stillbild, sedan rörligt", 60.01, 1, noise("gt(T,30)"), MPEG2),
        ("rörligt, sedan stillbild", 60.01, 1, noise("lt(T,30)"), MPEG2),
        ("rörligt i mitten", 60.01, 1, noise("between(T,20,40)"), MPEG2),
        ("stillbild i mitten", 60.01, 1, noise("lt(T,20)+gt(T,40)"), MPEG2),
        ("rörligt en stund", 60.01, 1, noise("between(T,50,52)"), MPEG2),
        ("radio", 60.0, 1, noise("0"), &["-vn", "-c:a", "mp2"]),
        ("en bild var femtonde sekund", 60.0, 1, "testsrc2=size=320x240:rate=1/15:duration=60".into(), &["-c:v", "mpeg2video", "-g", "1", "-c:a", "mp2"]),
        ("bara en bild var femtonde sekund", 196.0, 1, "testsrc2=size=320x240:rate=1/15:duration=300".into(), &["-an", "-c:v", "libx264", "-g", "1", "-b:v", "1M"]),
        ("ett hål i bilden", 60.01, 1, format!("{},select='lt(t,20)+gt(t,40)'", noise("1")), &["-c:v", "mpeg2video", "-g", "25", "-fps_mode", "passthrough", "-c:a", "mp2"]),
    ];
    std::thread::scope(|scope| {
        for (name, seconds, jumps, picture, extra) in &films {
            scope.spawn(move || {
                let sound = "anoisesrc=amplitude=0.1:duration=60";
                let args = ["-threads", "2", "-f", "lavfi", "-i", picture, "-f", "lavfi", "-i", sound];
                let data = ffmpeg(&[&args[..], extra, &["-f", "mpegts"]].concat(), &[]);
                let mut drive = Drive::new(&data);
                begin(&mut drive);
                let (start, asked, bytes) = (length(&drive), drive.jumps, drive.bytes);
                idle(&mut drive);
                let (found, more) = (length(&drive), drive.jumps - asked);
                let mut landed = Vec::new();
                for goal in [55.0, 5.0, 33.0, 27.0, 45.0, 51.0] {
                    drive.demuxer.seek((goal * SECOND as f64) as u64, None);
                    let first = loop {
                        let more = drive.step();
                        if let Some(packet) = drive.demuxer.next_packet() {
                            break packet.pts.unwrap();
                        }
                        assert!(more, "{name}: {goal}");
                    };
                    landed.push(first as f64 / SECOND as f64);
                }
                let all = straight(&data);
                let whole = Drive::new(&data).rest();
                let zero = all.iter().zip(&whole).find_map(|(a, b)| Some(a.pts? - b.pts?)).unwrap();
                println!("{name}: {} kB, {start:.2} s efter {asked} hopp och {} kB, sedan {found:.2} efter {more} till, spolat till {landed:.2?}", data.len() / 1024, bytes / 1024);
                assert!(all.len() == whole.len() && all.iter().zip(&whole).all(|(a, b)| a.data == b.data && a.pts == b.pts.map(|p| p + zero)), "{name}");
                assert!((start - seconds).abs() < 0.01 && start == found && asked == *jumps, "{name}");
            });
        }
    });
}

/// Så mycket av slutet läses här när filen har vuxit. Mindre än spelaren tar, för det är korta
/// filmer: ibland börjar det före hoppet och ibland alldeles efter.
const TAIL: usize = 100 << 10;

/// Filen växer förbi hoppet medan allt som finns är läst, eller bara början.
#[test]
fn filen_vaxer_forbi_ett_hopp() {
    for (name, parts) in [("bakåt", [(20, 900.0), (20, 3.0)]), ("sju sekunder", [(20, 0.0), (20, 13.0)]), ("fram", [(20, 0.0), (20, 500.0)])] {
        let film = film(&parts, MPEG2);
        // Spelas den samtidigt läses det nya, i bitar av olika storlek.
        for (whole, step) in [(true, 0), (false, 0), (false, 1), (false, 2), (false, 3), (false, 5), (false, 7), (false, 11)] {
            let half = film.data.len() * 3 / 10 / 188 * 188;
            let mut drive = Drive::new(&film.data[..half]);
            if whole { drop(drive.rest()) } else { begin(&mut drive) }
            let mut worst = 0.0_f64;
            for part in (31..=100).step_by(step.max(1)).chain([100]).filter(|part| film.data.len() * part / 100 > half) {
                let size = film.data.len() * part / 100;
                let tail = &film.data[size.saturating_sub(TAIL)..size];
                drive.demuxer.grown(size as u64, tail);
                let off = length(&drive) - film.seconds * part as f64 / 100.0;
                // Ligger hoppet mellan det lästa och slutet syns det först när det läses.
                let middle = film.data.len() / 2;
                let unseen = step > 0 && drive.at < middle && size > middle + TAIL;
                let off = if unseen { 0.0 } else { off };
                worst = worst.max(off.abs());
                assert!(off.abs() < 3.0, "{name}, allt läst {whole}: {off:.1} s fel vid {part} %");
                drive.data = &film.data[..size];
                while step > 0 && drive.at < size {
                    drive.step();
                    while drive.demuxer.next_packet().is_some() {}
                    let off = length(&drive) - film.seconds * part as f64 / 100.0;
                    assert!(off.abs() < 3.0 || drive.at < size, "{name}, i steg om {step}: {off:.1} s fel vid {part} %");
                }
            }
            drive.data = &film.data;
            let after = length(&drive);
            let found = land(&mut drive, &film, 35.0).unwrap();
            println!("{name}, allt läst {whole}, steg {step}: som mest {worst:.1} s fel, {after:.1} på slutet, spolat till {found:.2?}");
            assert!((34.0..=35.0).contains(&found.0) && found.1 < 0.15, "{name}");
        }
    }
}

/// Det sista som är känt om slutet är från före hoppet, och sedan läses det förbi. Slutets tid
/// hör fortfarande till den gamla klockan.
#[test]
fn slutet_fore_ett_hopp_behaller_sin_klocka() {
    for (name, parts) in [("bakåt", [(20, 900.0), (20, 3.0)]), ("sju sekunder", [(20, 0.0), (20, 13.0)]), ("fram", [(20, 0.0), (20, 500.0)])] {
        let film = film(&parts, MPEG2);
        for percent in [44, 48, 49, 50, 51] {
            let size = film.data.len() * percent / 100;
            let mut drive = Drive::new(&film.data[..film.data.len() * 3 / 10 / 188 * 188]);
            drop(drive.rest());
            drive.demuxer.grown(size as u64, &film.data[size - TAIL..size]);
            drive.data = &film.data;
            while drive.at < film.data.len() {
                drive.step();
                while drive.demuxer.next_packet().is_some() {}
                let real = film.seconds * percent as f64 / 100.0;
                assert!((length(&drive) - real).abs() < 1.0, "{name}, {percent} %: {:.1} s, men slutet låg vid {real:.1}", length(&drive));
            }
        }
    }
}
