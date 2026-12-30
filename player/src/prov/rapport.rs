//! Tests the GPU: the same film on the GPU and in software, picture by picture.
//! The report can be passed on. It says nothing about the file or who ran the test.
use dopeplayer::demux::{Codec, Demuxer, Packet, auto::Auto};
use dopeplayer::video::card::{self, Choice, Route};
use dopeplayer::video::{Decoder, gpu};
use std::fs::File;
use std::hash::{DefaultHasher, Hasher};
use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// At most this much of the file is tested.
const MOST: usize = 256 << 20;

type Res<T> = Result<T, String>;

/// A test stream, and how many times it is played when the speed is measured.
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

/// Made by strommar/gor.sh.
pub const SAMPLES: &[Sample] = samples! {
    "H.264 1280x720" H264 "h264_720p.264" 6,
    "H.264 1920x1080" H264 "h264_1080p.264" 5,
    "H.264 1920x1080 interlaced" H264 "h264_1080i.264" 5,
    "H.264, separate fields and other oddities" H264 "h264_udda.264" 0,
    "H.264 3840x2160" H264 "h264_4k.264" 4,
    "HEVC 1920x1080" Hevc "hevc_1080p.265" 5,
    "HEVC 1920x1080 ten bits" Hevc "hevc_1080p10.265" 5,
    "HEVC 1920x1080 in fields" Hevc "hevc_1080i.265" 5,
    "HEVC 3840x2160 ten bits" Hevc "hevc_4k10.265" 4,
    "VP9 1920x1080" Vp9 "vp9_1080p.ivf" 4,
    "VP9 3840x2160 ten bits" Vp9 "vp9_4k10.ivf" 3,
    "AV1 1920x1080" Av1 "av1_1080p.ivf" 4,
    "AV1 1920x1080 ten bits with film grain" Av1 "av1_1080p10_korn.ivf" 4,
    "AV1 3840x2160 ten bits" Av1 "av1_4k10.ivf" 3,
};

/// Those that are also drawn directly from the GPU's memory, after all other parts.
const SHOWN: &[&str] = if cfg!(target_os = "linux") { &["H.264 1280x720", "HEVC 1920x1080", "HEVC 3840x2160 ten bits", "VP9 1920x1080", "AV1 1920x1080"] } else { &[] };

impl Sample {
    /// One picture at a time, as when it comes from the network.
    pub fn packets(&self) -> Vec<Packet> {
        let marker: &[u8] = if self.codec == Codec::H264 { &[0, 0, 0, 1, 9] } else { &[0, 0, 0, 1, 0x46] };
        let parts: Vec<&[u8]> = if self.data.starts_with(b"DKIF") {
            ivf(self.data)
        } else {
            // Every picture starts with an AUD.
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

/// IVF: 32 bytes first, and twelve before each picture where the first four are the length.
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

/// A recording of the user's own against the GPU.
pub fn file(file: File) -> Res<()> {
    print!("{}", gpu::describe());
    let (codec, private, packets) = read(file)?;
    let good = compare(codec, &private, &packets, 1, &Choice::Auto, &mut std::io::stdout())?;
    if good { Ok(()) } else { Err("The GPU did not manage everything. Please send the whole report.".into()) }
}

/// The report ends up in the project folder, where git does not see it.
const REPORT: &str = "grafikkort.txt";
/// One part may go on this long, and everything together.
const PART: Duration = Duration::from_secs(12);
const ALL: Duration = Duration::from_secs(55);

/// Tests everything. Each part is a program of its own, so that a driver that crashes
/// or hangs shows up in the report and does not stop the rest.
pub fn all() -> Res<()> {
    let folder = std::env::var_os("CARGO_MANIFEST_DIR").map(std::path::PathBuf::from).unwrap_or_default();
    let path = folder.join(REPORT);
    let program = std::env::current_exe().map_err(|e| e.to_string())?;
    let wrong = |e: std::io::Error| format!("{REPORT}: {e}");
    let mut report = File::create(&path).map_err(wrong)?;
    let start = Instant::now();
    let version = Command::new("git").args(["rev-parse", "--short", "HEAD"]).current_dir(if folder.as_os_str().is_empty() { ".".as_ref() } else { folder.as_path() }).output();
    let version = version.map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
    writeln!(report, "Test of the GPU, project folder at {version}").map_err(wrong)?;
    let mut bad = Vec::new();
    for part in 0..=SAMPLES.len() + SHOWN.len() {
        let name = match part.checked_sub(1) {
            None => "The GPU".into(),
            Some(n) => SAMPLES.get(n).map_or_else(|| format!("Straight from the GPU: {}", SHOWN[n - SAMPLES.len()]), |s| s.name.into()),
        };
        eprintln!("{name} …");
        writeln!(report, "\n== {name}").map_err(wrong)?;
        let left = ALL.saturating_sub(start.elapsed()).min(PART);
        let result = if left.is_zero() { Err("ran out of time".into()) } else { one(&program, part, &report, left) };
        if let Err(why) = result {
            writeln!(report, "WRONG: {why}").map_err(wrong)?;
            bad.push(name);
        }
    }
    let end = match &bad[..] {
        [] => format!("ALL CORRECT: {} streams on the GPU, every picture exactly as in the software, and {} drawn straight", SAMPLES.len(), SHOWN.len()),
        bad => format!("NOT CORRECT: {}", bad.join(", ")),
    };
    writeln!(report, "\n{end}\nIt took {:.0} s.", start.elapsed().as_secs_f64()).map_err(wrong)?;
    drop(report);
    // Drivers can print paths with the user's name in them.
    let mut text = String::from_utf8_lossy(&std::fs::read(&path).map_err(wrong)?).into_owned();
    if let Some(home) = std::env::var("HOME").ok().filter(|home| home.len() > 1) {
        text = text.replace(&home, "~");
    }
    std::fs::write(&path, &text).map_err(wrong)?;
    println!("{text}\nThe report is in {REPORT} in the project folder.");
    Ok(())
}

/// Runs one part and lets it write by itself, so that it shows how far it got.
fn one(program: &std::path::Path, part: usize, report: &File, time: Duration) -> Res<()> {
    let output = || report.try_clone().map_err(|e| e.to_string());
    let mut child = Command::new(program).args(["--grafikkort-del", &part.to_string()]).stdin(Stdio::null()).stdout(output()?).stderr(output()?).spawn().map_err(|e| e.to_string())?;
    let start = Instant::now();
    loop {
        match child.try_wait().map_err(|e| e.to_string())? {
            Some(status) if status.success() => return Ok(()),
            Some(status) if status.code() == Some(1) => return Err("the GPU did not manage everything".into()),
            Some(status) => return Err(format!("the program crashed ({status})")),
            None if start.elapsed() > time => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(format!("did not finish in {} s", time.as_secs()));
            }
            None => std::thread::sleep(Duration::from_millis(20)),
        }
    }
}

pub fn part(number: &str) -> Res<()> {
    let number: usize = number.parse().map_err(|_| "which part?")?;
    if number == 0 {
        print!("{}", gpu::describe());
        return Ok(());
    }
    if let Some(name) = (number - 1).checked_sub(SAMPLES.len()).and_then(|n| SHOWN.get(n)) {
        let sample = SAMPLES.iter().find(|s| s.name == *name).ok_or("which part?")?;
        let mut text = String::new();
        let good = crate::direkt::run(sample.codec, &sample.packets(), sample.again, &mut text);
        print!("{text}");
        return if good? { Ok(()) } else { Err("see above".into()) };
    }
    let sample = SAMPLES.get(number - 1).ok_or("which part?")?;
    if sample.compare(&Choice::Auto, true, &mut std::io::stdout())? { Ok(()) } else { Err("see above".into()) }
}

/// One of the streams, or a file, through VA-API, also where Vulkan otherwise goes first: through memory,
/// with the speed the first time, and directly from the GPU.
pub fn vaapi(number: &str, times: &str) -> Res<()> {
    let (name, codec, private, packets, again) = match number.parse::<usize>() {
        Ok(n) => {
            let sample = n.checked_sub(1).and_then(|n| SAMPLES.get(n)).ok_or("which part?")?;
            (sample.name, sample.codec, Vec::new(), sample.packets(), sample.again)
        }
        Err(_) => {
            let (codec, private, packets) = read(File::open(number).map_err(|e| e.to_string())?)?;
            ("Your own file", codec, private, packets, 1)
        }
    };
    let times: usize = times.parse().map_err(|_| "how many times?")?;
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
    println!("CORRECT: {minnet} of {times} through memory, {direkt} of {times} straight");
    if (minnet, direkt) == (times, times) { Ok(()) } else { Err("see above".into()) }
}

/// The packets of the picture from the file.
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
    let (_, codec, private) = video.ok_or("No picture we can decode was found.")?;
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

/// The CPU time so far. `None` where it cannot be asked for that way.
pub fn processor() -> Option<Duration> {
    let stat = std::fs::read_to_string("/proc/self/stat").ok()?;
    let mut fields = stat.rsplit(')').next()?.split_whitespace().skip(11);
    let ticks: u64 = fields.next()?.parse::<u64>().ok()? + fields.next()?.parse::<u64>().ok()?;
    Some(Duration::from_millis(ticks * 10))
}

#[derive(Default)]
struct Played {
    count: usize,
    /// A sum for each picture, if they are to be compared.
    sums: Vec<(Option<u64>, u64)>,
    /// Who decoded, from which picture.
    routes: Vec<(usize, Route)>,
    time: Duration,
    first: Option<Duration>,
    processor: Option<Duration>,
}

fn play(codec: Codec, private: &[u8], packets: &[Packet], choice: &Choice, sums: bool) -> Res<Played> {
    let mut decoder = Decoder::new(codec, private).ok_or("The decoder can't be started.")?;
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

/// `again` is how many times the stream is played when the speed is measured.
/// True when the GPU decoded everything, and every picture came out as in software.
pub fn compare(codec: Codec, private: &[u8], packets: &[Packet], again: usize, choice: &Choice, out: &mut impl Write) -> Res<bool> {
    let card = play(codec, private, packets, choice, true)?;
    let mut text = format!("{codec:?}, {} pictures\n", card.count);
    for (at, route) in &card.routes {
        text += &format!("  from picture {at}: {route}\n");
    }
    let whole = card.routes.len() == 1 && card.routes[0].1.card.is_some();
    if card.routes.iter().all(|(_, route)| route.card.is_none()) {
        text += "The GPU was never used, so there is nothing to compare.\n";
        out.write_all(text.as_bytes()).map_err(|e| e.to_string())?;
        return Ok(false);
    }
    // Written at once, in case something breaks later.
    out.write_all(text.as_bytes()).and_then(|()| out.flush()).map_err(|e| e.to_string())?;
    let software = play(codec, private, packets, &Choice::No, true)?;
    let mut text = String::new();
    let same = card.sums.iter().zip(&software.sums).filter(|(a, b)| a == b).count();
    text += &format!("{same} of {} pictures are exactly equal", software.count.max(card.count));
    if let Some(at) = (0..software.count.max(card.count)).find(|&at| card.sums.get(at) != software.sums.get(at)) {
        text += &format!(", the first that differs is picture {at}");
    }
    text += "\n";
    let other: Vec<_> = (0..software.count.max(card.count)).filter(|&at| card.sums.get(at) != software.sums.get(at)).collect();
    if !other.is_empty() && other.len() <= 30 {
        text += &format!("  pictures that differ: {other:?}\n");
    }
    // The speed by itself, without the sums. It concerns everything at once, not in pace.
    let longer = vec![packets; again].concat();
    for (name, choice) in [("on the GPU", choice), ("i programvara", &Choice::No)].into_iter().filter(|_| again > 0) {
        let p = play(codec, private, &longer, choice, false)?;
        let each = |time: Duration| time.as_secs_f64() * 1e3 / p.count.max(1) as f64;
        text += &format!("  {name}: {:.0} pictures/s, the first after {} ms", p.count as f64 / p.time.as_secs_f64().max(1e-6), p.first.unwrap_or_default().as_millis());
        if let Some(processor) = p.processor {
            text += &format!(", {:.2} ms of processor time per picture", each(processor));
        }
        text += "\n";
    }
    out.write_all(text.as_bytes()).map_err(|e| e.to_string())?;
    Ok(whole && same == software.count.max(card.count))
}
