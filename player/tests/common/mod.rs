use std::io::Write;
use std::process::{Command, Stdio};

#[allow(dead_code)]
pub fn ffmpeg(args: &[&str], input: &[u8]) -> Vec<u8> {
    // The encoders take all cores, and must not disturb what is measured in real time meanwhile.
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

/// A file that is removed when the test is done.
#[allow(dead_code)]
pub struct Temp(pub String);

/// The library's own tests get no folder from cargo, and the build can be somewhere else.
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

    /// A name nobody else gets. The clock is not good enough: on a Mac it moves in such large steps
    /// that two threads can read the same time.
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

/// A port for another program, or for the player. The system only hands out higher numbers than
/// these to those that do not care, so nobody else gets it before it is taken into use.
#[allow(dead_code)]
pub fn free_port() -> u16 {
    use std::net::{TcpListener, UdpSocket};
    use std::sync::atomic::{AtomicU32, Ordering};
    static NEXT: AtomicU32 = AtomicU32::new(0);
    loop {
        // Several test programs run at the same time and start at different places.
        let number = std::process::id().wrapping_mul(211).wrapping_add(NEXT.fetch_add(1, Ordering::Relaxed));
        let port = 12_000 + (number % 20_000) as u16;
        if UdpSocket::bind(("0.0.0.0", port)).is_ok() && TcpListener::bind(("0.0.0.0", port)).is_ok() {
            return port;
        }
    }
}

/// As below, for UDP.
#[allow(dead_code)]
pub fn wait_for_udp(port: u16) {
    let begun = std::time::Instant::now();
    let row = format!(":{port:04X} ");
    loop {
        let Ok(table) = std::fs::read_to_string("/proc/net/udp") else {
            return std::thread::sleep(std::time::Duration::from_millis(500));
        };
        // The local address is the second one in the row.
        if table.lines().any(|l| l.split_whitespace().nth(1).is_some_and(|own| format!("{own} ").ends_with(&row))) {
            return;
        }
        assert!(begun.elapsed().as_secs() < 20, "ingen tar emot");
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
}

/// Waits until someone accepts on the port, without connecting to it.
#[allow(dead_code)]
pub fn wait_for_listener(port: u16) {
    let begun = std::time::Instant::now();
    // 0A is a port that is listening.
    let row = format!(":{port:04X} 00000000:0000 0A ");
    // Without /proc: the port cannot be taken when someone else has it.
    let taken = || std::net::TcpListener::bind(("127.0.0.1", port)).is_err();
    while !std::fs::read_to_string("/proc/net/tcp").map_or_else(|_| taken(), |t| t.contains(&row)) {
        assert!(begun.elapsed().as_secs() < 20, "ingen tar emot");
        std::thread::sleep(std::time::Duration::from_millis(5));
    }
}

/// Each line as pairs of name and value.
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

/// The same checksum that ffprobe writes with crc32.
#[allow(dead_code)]
pub fn hash(data: &[u8]) -> String {
    let crc = data.iter().fold(!0u32, |crc, &byte| {
        (0..8).fold(crc ^ u32::from(byte), |c, _| if c & 1 != 0 { c >> 1 ^ 0xedb8_8320 } else { c >> 1 })
    });
    format!("CRC32:{:08x}", !crc)
}

/// The library that was built with the test.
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

/// This is how long one of our threads may wait for a processor before milliseconds cannot
/// be measured. Half a picture is 20 ms, and that is the smallest limit in the tests.
const STARVED: f64 = 10.0;

/// The longest time, in milliseconds, that one of our threads was ready to run but did not
/// get a processor, while `f` runs. Without such counting in the system it is zero.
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
                    // A new thread started at zero, but those that already existed are counted from here.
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

/// For tests that measure milliseconds. If it fails, and it is measured that the computer let our
/// threads wait for a processor meanwhile, the measurement says nothing about the player and is
/// redone. If the threads got to run the error counts at once, and the fourth time it always counts.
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
