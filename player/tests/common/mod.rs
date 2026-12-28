use std::io::Write;
use std::process::{Command, Stdio};

pub fn ffmpeg(args: &[&str], input: &[u8]) -> Vec<u8> {
    // Kodarna tar alla kärnor, och ska inte störa det som samtidigt mäts i verklig tid.
    let mut child = if cfg!(unix) { Command::new("nice") } else { Command::new("ffmpeg") };
    if cfg!(unix) {
        child.args(["-n", "10", "ffmpeg"]);
    }
    let mut child = child
        .args(["-hide_banner", "-loglevel", "error"])
        .args(args)
        .arg("pipe:1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .expect("testerna behöver ffmpeg");
    let mut stdin = child.stdin.take().unwrap();
    let input = input.to_vec();
    let writer = std::thread::spawn(move || {
        let _ = stdin.write_all(&input);
    });
    let output = child.wait_with_output().unwrap();
    writer.join().unwrap();
    assert!(output.status.success(), "ffmpeg misslyckades: {args:?}");
    output.stdout
}

/// En fil som tas bort när testet är klart.
#[allow(dead_code)]
pub struct Temp(pub String);

/// Bibliotekets egna prov får ingen mapp av cargo, och bygget kan ligga någon annanstans.
#[allow(dead_code)]
fn folder() -> &'static str {
    option_env!("CARGO_TARGET_TMPDIR").unwrap_or_else(|| {
        std::fs::create_dir_all("target/tmp").unwrap();
        "target/tmp"
    })
}

#[allow(dead_code)]
impl Temp {
    pub fn new(name: &str) -> Self {
        Self(format!("{}/{}-{name}", folder(), std::process::id()))
    }

    /// Ett namn ingen annan får. Klockan duger inte: på en Mac går den i så stora steg
    /// att två trådar kan läsa samma tid.
    pub fn unique(end: &str) -> Self {
        static COUNT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
        Self::new(&format!("unik-{}{end}", COUNT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)))
    }

    pub fn with(name: &str, data: &[u8]) -> Self {
        let file = Self::new(name);
        std::fs::write(&file.0, data).unwrap();
        file
    }

    pub fn read(&self) -> Vec<u8> {
        std::fs::read(&self.0).unwrap()
    }
}

impl Drop for Temp {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

/// En port åt ett annat program, eller åt spelaren. Systemet delar bara ut högre nummer än
/// de här till den som inte bryr sig, så ingen annan får den innan den tas i bruk.
#[allow(dead_code)]
pub fn free_port() -> u16 {
    use std::net::{TcpListener, UdpSocket};
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(0);
    loop {
        // Flera provprogram körs samtidigt och börjar på olika ställen.
        let number = std::process::id().wrapping_mul(211).wrapping_add(NEXT.fetch_add(1, Ordering::Relaxed));
        let port = 12_000 + (number % 20_000) as u16;
        if UdpSocket::bind(("0.0.0.0", port)).is_ok() && TcpListener::bind(("0.0.0.0", port)).is_ok() {
            return port;
        }
    }
}

/// Som nedan, för UDP.
#[allow(dead_code)]
pub fn wait_for_udp(port: u16) {
    let begun = std::time::Instant::now();
    let row = format!(":{port:04X} ");
    loop {
        let Ok(table) = std::fs::read_to_string("/proc/net/udp") else {
            return std::thread::sleep(std::time::Duration::from_millis(500));
        };
        // Den egna adressen är den andra i raden.
        if table.lines().any(|l| l.split_whitespace().nth(1).is_some_and(|own| format!("{own} ").ends_with(&row))) {
            return;
        }
        assert!(begun.elapsed().as_secs() < 20, "ingen tar emot");
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
}

/// Väntar tills någon tar emot på porten, utan att själv ringa dit.
#[allow(dead_code)]
pub fn wait_for_listener(port: u16) {
    let begun = std::time::Instant::now();
    // 0A är en port som väntar på samtal.
    let row = format!(":{port:04X} 00000000:0000 0A ");
    // Utan /proc: porten går inte att ta när någon annan har den.
    let taken = || std::net::TcpListener::bind(("127.0.0.1", port)).is_err();
    while !std::fs::read_to_string("/proc/net/tcp").map_or_else(|_| taken(), |t| t.contains(&row)) {
        assert!(begun.elapsed().as_secs() < 20, "ingen tar emot");
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
}

/// Varje rad som par av namn och värde.
#[allow(dead_code)]
pub fn ffprobe(args: &[&str], path: &str) -> Vec<std::collections::HashMap<String, String>> {
    let output = Command::new("ffprobe")
        .args(["-v", "error", "-of", "compact=p=0", "-show_data_hash", "crc32"])
        .args(args)
        .arg(path)
        .output()
        .expect("testerna behöver ffprobe");
    assert!(output.status.success(), "ffprobe misslyckades: {args:?}");
    String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .filter(|l| !l.is_empty())
        .map(|l| l.split('|').filter_map(|p| p.split_once('=')).map(|(a, b)| (a.into(), b.into())).collect())
        .collect()
}

/// Samma summa som ffprobe skriver med crc32.
#[allow(dead_code)]
pub fn hash(data: &[u8]) -> String {
    let crc = data.iter().fold(!0u32, |crc, &byte| {
        (0..8).fold(crc ^ u32::from(byte), |c, _| if c & 1 != 0 { c >> 1 ^ 0xedb8_8320 } else { c >> 1 })
    });
    format!("CRC32:{:08x}", !crc)
}

/// Biblioteket som byggdes med testet.
#[allow(dead_code)]
pub fn library() -> std::path::PathBuf {
    use std::env::consts::{DLL_PREFIX, DLL_SUFFIX};
    let folder = std::env::current_exe().unwrap().parent().unwrap().to_path_buf();
    let start = format!("{DLL_PREFIX}dopeplayer");
    std::fs::read_dir(&folder)
        .unwrap()
        .map(|e| e.unwrap().path())
        .chain([folder.with_file_name(format!("{start}{DLL_SUFFIX}"))])
        .filter(|p| p.file_name().is_some_and(|n| n.to_string_lossy().starts_with(&start) && n.to_string_lossy().ends_with(DLL_SUFFIX)))
        .max_by_key(|p| p.metadata().and_then(|m| m.modified()).ok())
        .expect("biblioteket")
}

/// Så länge får en av våra trådar vänta på en processor innan millisekunder inte går
/// att mäta. En halv bild är 20 ms, och det är den minsta gränsen i proven.
const STARVED: f64 = 10.0;

/// Den längsta gången, i millisekunder, som en av våra trådar var redo att köra men inte
/// fick någon processor, medan `f` körs. Utan sådan räkning i systemet blir det noll.
fn starved<T>(f: impl FnOnce() -> T) -> (T, f64) {
    use std::sync::atomic::{AtomicBool, Ordering};
    let done = AtomicBool::new(false);
    std::thread::scope(|scope| {
        let watch = scope.spawn(|| {
            let (mut before, mut worst) = (std::collections::HashMap::new(), 0u64);
            let mut first = true;
            while !done.load(Ordering::Relaxed) {
                for task in std::fs::read_dir("/proc/self/task").into_iter().flatten().flatten() {
                    let text = std::fs::read_to_string(task.path().join("schedstat")).unwrap_or_default();
                    let Some(waited) = text.split(' ').nth(1).and_then(|n| n.parse::<u64>().ok()) else { continue };
                    let old = before.insert(task.file_name(), waited);
                    // En ny tråd började på noll, men de som fanns redan räknas härifrån.
                    let old = old.unwrap_or(if first { waited } else { 0 });
                    worst = worst.max(waited.saturating_sub(old));
                }
                first = false;
                std::thread::sleep(std::time::Duration::from_millis(5));
            }
            worst as f64 / 1e6
        });
        let result = f();
        done.store(true, Ordering::Relaxed);
        (result, watch.join().unwrap())
    })
}

/// För prov som mäter millisekunder. Går det fel, och det är uppmätt att datorn lät våra
/// trådar vänta på en processor under tiden, säger mätningen inget om spelaren och görs
/// om. Fick trådarna köra gäller felet direkt, och fjärde gången gäller det alltid.
#[allow(dead_code)]
pub fn fair<T>(f: impl Fn() -> T) -> T {
    for left in (0..4).rev() {
        let (result, worst) = starved(|| std::panic::catch_unwind(std::panic::AssertUnwindSafe(&f)));
        match result {
            Ok(value) => return value,
            Err(why) if left == 0 || worst < STARVED => {
                eprintln!("gäller: som mest väntade en tråd {worst:.0} ms på en processor");
                std::panic::resume_unwind(why);
            }
            Err(_) => eprintln!("mäts om: {}, en tråd fick vänta {worst:.0} ms på en processor", std::thread::current().name().unwrap_or("")),
        }
    }
    unreachable!()
}
