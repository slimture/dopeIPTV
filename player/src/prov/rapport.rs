//! Provar grafikkortet: samma film på kortet och i programvara, bild för bild.
//! Rapporten går att skicka vidare. Den säger inget om filen eller vem som provade.
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto};
use dopeplayer::video::card::{self, Choice, Route};
use dopeplayer::video::{Decoder, gpu};
use std::fs::File;
use std::hash::{DefaultHasher, Hasher};
use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// Så mycket av filen provas som mest.
const MOST: usize = 256 << 20;

type Res<T> = Result<T, String>;

/// En provström, och hur många gånger den spelas när farten mäts.
pub struct Sample {
    pub name: &'static str,
    codec: Codec,
    data: &'static [u8],
    again: usize,
}

macro_rules! samples {
    ($($name:literal $codec:ident $file:literal $again:literal,)*) => {
        &[$(Sample { name: $name, codec: Codec::$codec, data: include_bytes!(concat!("strommar/", $file)), again: $again },)*]
    };
}

/// Gjorda av strommar/gor.sh.
pub const SAMPLES: &[Sample] = samples! {
    "H.264 1280x720" H264 "h264_720p.264" 6,
    "H.264 1920x1080" H264 "h264_1080p.264" 5,
    "H.264 1920x1080 sammanflätad" H264 "h264_1080i.264" 5,
    "H.264, fälten var för sig och annat udda" H264 "h264_udda.264" 0,
    "H.264 3840x2160" H264 "h264_4k.264" 4,
    "HEVC 1920x1080" Hevc "hevc_1080p.265" 5,
    "HEVC 1920x1080 tio bitar" Hevc "hevc_1080p10.265" 5,
    "HEVC 1920x1080 i fält" Hevc "hevc_1080i.265" 5,
    "HEVC 3840x2160 tio bitar" Hevc "hevc_4k10.265" 4,
    "VP9 1920x1080" Vp9 "vp9_1080p.ivf" 4,
    "VP9 3840x2160 tio bitar" Vp9 "vp9_4k10.ivf" 3,
    "AV1 1920x1080" Av1 "av1_1080p.ivf" 4,
    "AV1 1920x1080 tio bitar med filmkorn" Av1 "av1_1080p10_korn.ivf" 4,
    "AV1 3840x2160 tio bitar" Av1 "av1_4k10.ivf" 3,
};

/// De som också ritas direkt ur kortets minne, efter alla andra delar.
const SHOWN: &[&str] = if cfg!(target_os = "linux") { &["H.264 1280x720", "HEVC 1920x1080", "HEVC 3840x2160 tio bitar", "VP9 1920x1080", "AV1 1920x1080"] } else { &[] };

impl Sample {
    /// En bild i taget, som när den kommer från nätet.
    pub fn packets(&self) -> Vec<Packet> {
        let marker: &[u8] = if self.codec == Codec::H264 { &[0, 0, 0, 1, 9] } else { &[0, 0, 0, 1, 0x46] };
        let parts: Vec<&[u8]> = if self.data.starts_with(b"DKIF") {
            ivf(self.data)
        } else {
            // Varje bild börjar med en AUD.
            let mut starts: Vec<usize> = (0..self.data.len()).filter(|&at| self.data[at..].starts_with(marker)).collect();
            starts.push(self.data.len());
            starts.windows(2).map(|w| &self.data[w[0]..w[1]]).collect()
        };
        parts.iter().enumerate().map(|(n, data)| Packet { data: data.to_vec(), pts: Some(90_000 + n as u64 * 1800), ..Packet::default() }).collect()
    }

    #[allow(dead_code)]
    pub fn codec(&self) -> Codec {
        self.codec
    }

    pub fn compare(&self, choice: &Choice, speed: bool, out: &mut impl Write) -> Res<bool> {
        compare(self.codec, &[], &self.packets(), if speed { self.again } else { 0 }, choice, out)
    }
}

/// IVF: 32 byte först, och tolv före varje bild där de fyra första är längden.
fn ivf(data: &[u8]) -> Vec<&[u8]> {
    let mut rest = &data[32..];
    let mut parts = Vec::new();
    while let Some((head, tail)) = rest.split_at_checked(12) {
        let (part, next) = tail.split_at(u32::from_le_bytes([head[0], head[1], head[2], head[3]]) as usize);
        parts.push(part);
        rest = next;
    }
    parts
}

/// En egen inspelning mot kortet.
pub fn file(file: File) -> Res<()> {
    print!("{}", gpu::describe());
    let (codec, private, packets) = read(file)?;
    let good = compare(codec, &private, &packets, 1, &Choice::Auto, &mut std::io::stdout())?;
    if good { Ok(()) } else { Err("Kortet klarade inte allt. Skicka gärna hela rapporten.".into()) }
}

/// Rapporten hamnar i projektmappen, där git inte ser den.
const REPORT: &str = "grafikkort.txt";
/// Så länge får en del hålla på, och allt tillsammans.
const PART: Duration = Duration::from_secs(12);
const ALL: Duration = Duration::from_secs(55);

/// Provar allt. Varje del är ett eget program, så att en drivrutin som kraschar
/// eller hänger står i rapporten och inte stoppar resten.
pub fn all() -> Res<()> {
    let folder = std::env::var_os("CARGO_MANIFEST_DIR").map(std::path::PathBuf::from).unwrap_or_default();
    let path = folder.join(REPORT);
    let program = std::env::current_exe().map_err(|e| e.to_string())?;
    let wrong = |e: std::io::Error| format!("{REPORT}: {e}");
    let mut report = File::create(&path).map_err(wrong)?;
    let start = Instant::now();
    let version = Command::new("git").args(["rev-parse", "--short", "HEAD"]).current_dir(if folder.as_os_str().is_empty() { ".".as_ref() } else { folder.as_path() }).output();
    let version = version.map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
    writeln!(report, "Prov av grafikkortet, projektmappen på {version}").map_err(wrong)?;
    let mut bad = Vec::new();
    for part in 0..=SAMPLES.len() + SHOWN.len() {
        let name = match part.checked_sub(1) {
            None => "Kortet".into(),
            Some(n) => SAMPLES.get(n).map_or_else(|| format!("Direkt från kortet: {}", SHOWN[n - SAMPLES.len()]), |s| s.name.into()),
        };
        eprintln!("{name} …");
        writeln!(report, "\n== {name}").map_err(wrong)?;
        let left = ALL.saturating_sub(start.elapsed()).min(PART);
        let result = if left.is_zero() { Err("hann inte".into()) } else { one(&program, part, &report, left) };
        if let Err(why) = result {
            writeln!(report, "FEL: {why}").map_err(wrong)?;
            bad.push(name);
        }
    }
    let end = match &bad[..] {
        [] => format!("ALLT RÄTT: {} strömmar på kortet, varje bild exakt som i programvaran, och {} ritade direkt", SAMPLES.len(), SHOWN.len()),
        bad => format!("INTE RÄTT: {}", bad.join(", ")),
    };
    writeln!(report, "\n{end}\nDet tog {:.0} s.", start.elapsed().as_secs_f64()).map_err(wrong)?;
    drop(report);
    // Drivrutiner kan skriva sökvägar med användarens namn i.
    let mut text = String::from_utf8_lossy(&std::fs::read(&path).map_err(wrong)?).into_owned();
    if let Some(home) = std::env::var("HOME").ok().filter(|home| home.len() > 1) {
        text = text.replace(&home, "~");
    }
    std::fs::write(&path, &text).map_err(wrong)?;
    println!("{text}\nRapporten ligger i {REPORT} i projektmappen.");
    Ok(())
}

/// Kör en del och låter den skriva själv, så att det syns hur långt den kom.
fn one(program: &std::path::Path, part: usize, report: &File, time: Duration) -> Res<()> {
    let output = || report.try_clone().map_err(|e| e.to_string());
    let mut child = Command::new(program).args(["--grafikkort-del", &part.to_string()]).stdin(Stdio::null()).stdout(output()?).stderr(output()?).spawn().map_err(|e| e.to_string())?;
    let start = Instant::now();
    loop {
        match child.try_wait().map_err(|e| e.to_string())? {
            Some(status) if status.success() => return Ok(()),
            Some(status) if status.code() == Some(1) => return Err("kortet klarade inte allt".into()),
            Some(status) => return Err(format!("programmet kraschade ({status})")),
            None if start.elapsed() > time => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("blev inte klar på {} s", time.as_secs()));
            }
            None => std::thread::sleep(Duration::from_millis(20)),
        }
    }
}

pub fn part(number: &str) -> Res<()> {
    let number: usize = number.parse().map_err(|_| "vilken del?")?;
    if number == 0 {
        print!("{}", gpu::describe());
        return Ok(());
    }
    if let Some(name) = (number - 1).checked_sub(SAMPLES.len()).and_then(|n| SHOWN.get(n)) {
        let sample = SAMPLES.iter().find(|s| s.name == *name).ok_or("vilken del?")?;
        let mut text = String::new();
        let good = crate::direkt::run(sample.codec, &sample.packets(), sample.again, &mut text);
        print!("{text}");
        return if good? { Ok(()) } else { Err("se ovan".into()) };
    }
    let sample = SAMPLES.get(number - 1).ok_or("vilken del?")?;
    if sample.compare(&Choice::Auto, true, &mut std::io::stdout())? { Ok(()) } else { Err("se ovan".into()) }
}

/// En av strömmarna, eller en fil, genom VA-API, också där Vulkan annars går före: genom minnet, med
/// farten den första gången, och direkt från kortet.
pub fn vaapi(number: &str, times: &str) -> Res<()> {
    let (name, codec, private, packets, again) = match number.parse::<usize>() {
        Ok(n) => {
            let sample = n.checked_sub(1).and_then(|n| SAMPLES.get(n)).ok_or("vilken del?")?;
            (sample.name, sample.codec, Vec::new(), sample.packets(), sample.again)
        }
        Err(_) => {
            let (codec, private, packets) = read(File::open(number).map_err(|e| e.to_string())?)?;
            ("Egen fil", codec, private, packets, 1)
        }
    };
    let times: usize = times.parse().map_err(|_| "hur många gånger?")?;
    println!("== {name}");
    let (copied, direct) = (card::vaapi(false)?, card::vaapi(true)?);
    let (mut minnet, mut direkt) = (0, 0);
    for time in 0..times {
        minnet += usize::from(compare(codec, &private, &packets, if time == 0 { again } else { 0 }, &copied, &mut std::io::stdout())?);
        let mut text = String::new();
        let good = crate::direkt::run_with(codec, &packets, if time == 0 { again } else { 0 }, &direct, &mut text);
        print!("{text}");
        match good {
            Ok(good) => direkt += usize::from(good),
            Err(why) => println!("{why}"),
        }
    }
    println!("RÄTT: {minnet} av {times} genom minnet, {direkt} av {times} direkt");
    if (minnet, direkt) == (times, times) { Ok(()) } else { Err("se ovan".into()) }
}

/// Bildens paket ur filen.
fn read(mut input: File) -> Res<(Codec, Vec<u8>, Vec<Packet>)> {
    let mut demuxer = Auto::new(None, Default::default());
    let mut video = None;
    let mut packets = Vec::new();
    let mut size = 0;
    let mut chunk = vec![0; 64 * 1024];
    loop {
        let count = input.read(&mut chunk).map_err(|e| e.to_string())?;
        if count == 0 {
            demuxer.finish();
        } else {
            demuxer.push(&chunk[..count]);
        }
        while let Some(packet) = demuxer.next_packet() {
            if video.is_none() {
                video = demuxer.tracks().iter().find(|t| Decoder::can_play(t.codec)).map(|t| (t.id, t.codec, t.private.clone()));
            }
            if video.as_ref().is_some_and(|v| v.0 == packet.track) {
                size += packet.data.len();
                packets.push(packet);
            }
        }
        if count == 0 || size > MOST {
            break;
        }
    }
    let (_, codec, private) = video.ok_or("Ingen bild vi kan avkoda hittades.")?;
    Ok((codec, private, packets))
}

struct Sum(DefaultHasher);

impl Write for Sum {
    fn write(&mut self, data: &[u8]) -> std::io::Result<usize> {
        self.0.write(data);
        Ok(data.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// Processortiden hittills. `None` där det inte går att fråga så.
pub fn processor() -> Option<Duration> {
    let stat = std::fs::read_to_string("/proc/self/stat").ok()?;
    let mut fields = stat.rsplit(')').next()?.split_whitespace().skip(11);
    let ticks: u64 = fields.next()?.parse::<u64>().ok()? + fields.next()?.parse::<u64>().ok()?;
    Some(Duration::from_millis(ticks * 10))
}

#[derive(Default)]
struct Played {
    count: usize,
    /// En summa för varje bild, om de ska jämföras.
    sums: Vec<(Option<u64>, u64)>,
    /// Vem som avkodade, från vilken bild.
    routes: Vec<(usize, Route)>,
    time: Duration,
    first: Option<Duration>,
    processor: Option<Duration>,
}

fn play(codec: Codec, private: &[u8], packets: &[Packet], choice: &Choice, sums: bool) -> Res<Played> {
    let mut decoder = Decoder::new(codec, private).ok_or("Avkodaren går inte att starta.")?;
    let mut played = Played::default();
    let (start, used) = (Instant::now(), processor());
    played.routes.extend(decoder.use_card(choice).map(|route| (0, route)));
    let mut take = |decoder: &mut Decoder, end| {
        loop {
            let picture = decoder.next_picture(end);
            while let Some(route) = decoder.news() {
                played.routes.push((played.count, route));
            }
            let Some(picture) = picture else { break };
            played.count += 1;
            played.first.get_or_insert_with(|| start.elapsed());
            if sums {
                let mut sum = Sum(DefaultHasher::new());
                let _ = picture.write(&mut sum);
                played.sums.push((picture.pts, sum.0.finish()));
            }
        }
    };
    for packet in packets {
        decoder.push(packet);
        take(&mut decoder, false);
    }
    decoder.finish();
    take(&mut decoder, true);
    played.time = start.elapsed();
    played.processor = processor().zip(used).map(|(now, then)| now - then);
    Ok(played)
}

/// `again` är hur många gånger strömmen spelas när farten mäts.
/// Sant när kortet avkodade allt, och varje bild blev som i programvaran.
pub fn compare(codec: Codec, private: &[u8], packets: &[Packet], again: usize, choice: &Choice, out: &mut impl Write) -> Res<bool> {
    let card = play(codec, private, packets, choice, true)?;
    let mut text = format!("{codec:?}, {} bilder\n", card.count);
    for (at, route) in &card.routes {
        text += &format!("  från bild {at}: {route}\n");
    }
    let whole = card.routes.len() == 1 && card.routes[0].1.card.is_some();
    if card.routes.iter().all(|(_, route)| route.card.is_none()) {
        text += "Kortet användes aldrig, så det finns inget att jämföra.\n";
        out.write_all(text.as_bytes()).map_err(|e| e.to_string())?;
        return Ok(false);
    }
    // Skrivs genast, om något går sönder sedan.
    out.write_all(text.as_bytes()).and_then(|()| out.flush()).map_err(|e| e.to_string())?;
    let software = play(codec, private, packets, &Choice::No, true)?;
    let mut text = String::new();
    let same = card.sums.iter().zip(&software.sums).filter(|(a, b)| a == b).count();
    text += &format!("{same} av {} bilder är exakt lika", software.count.max(card.count));
    if let Some(at) = (0..software.count.max(card.count)).find(|&at| card.sums.get(at) != software.sums.get(at)) {
        text += &format!(", den första som skiljer är bild {at}");
    }
    text += "\n";
    let other: Vec<_> = (0..software.count.max(card.count)).filter(|&at| card.sums.get(at) != software.sums.get(at)).collect();
    if !other.is_empty() && other.len() <= 30 {
        text += &format!("  bilder som skiljer: {other:?}\n");
    }
    // Farten för sig, utan summorna. Rör sig om allt på en gång, inte i takt.
    let longer = vec![packets; again].concat();
    for (name, choice) in [("på kortet", choice), ("i programvara", &Choice::No)].into_iter().filter(|_| again > 0) {
        let p = play(codec, private, &longer, choice, false)?;
        let each = |time: Duration| time.as_secs_f64() * 1e3 / p.count.max(1) as f64;
        text += &format!("  {name}: {:.0} bilder/s, den första efter {} ms", p.count as f64 / p.time.as_secs_f64().max(1e-6), p.first.unwrap_or_default().as_millis());
        if let Some(processor) = p.processor {
            text += &format!(", {:.2} ms processortid per bild", each(processor));
        }
        text += "\n";
    }
    out.write_all(text.as_bytes()).map_err(|e| e.to_string())?;
    Ok(whole && same == software.count.max(card.count))
}
