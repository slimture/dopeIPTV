//! Where the saved data is: in memory, or in files in a folder. What arrives is always in memory
//! first, and a thread of its own moves it to the disk. A slow or full disk therefore never disturbs
//! what is playing: less is saved instead.
use std::fs::{File, OpenOptions};
use std::io;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex, MutexGuard, Weak};
use std::time::Duration;

/// Pieces of this size are written at once, and discarded at once.
const PART: usize = 256 << 10;
const LEAST_PART: usize = 4 << 10;
/// This much may wait in memory for the disk.
const MEMORY: usize = 64 << 20;
/// The old data is discarded one file at a time. More files are smoother, but cost more open ones.
const FILES: usize = 16;
const LEAST_FILE: u64 = 4 << 20;
const ENDING: &str = ".buffert";

enum Place {
    Memory(Arc<Vec<u8>>),
    Disk(Arc<Room>, u64, usize),
}

/// A piece of the saved data. It grows until it is handed to the disk.
pub struct Body(Mutex<Place>);

impl Body {
    pub fn new(data: Vec<u8>) -> Arc<Self> {
        Arc::new(Self(Mutex::new(Place::Memory(Arc::new(data)))))
    }

    fn lock(&self) -> MutexGuard<'_, Place> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn len(&self) -> usize {
        match &*self.lock() {
            Place::Memory(data) => data.len(),
            Place::Disk(_, _, length) => *length,
        }
    }

    fn grow(&self, data: &[u8]) {
        if let Place::Memory(old) = &mut *self.lock() {
            Arc::make_mut(old).extend_from_slice(data);
        }
    }

    /// Reads from `at` onwards, as much as fits.
    pub fn read(&self, at: usize, out: &mut [u8]) -> io::Result<usize> {
        let place = self.lock();
        match &*place {
            Place::Memory(data) => {
                let data = data.get(at..).unwrap_or(&[]);
                let count = data.len().min(out.len());
                out[..count].copy_from_slice(&data[..count]);
                Ok(count)
            }
            Place::Disk(room, from, length) => {
                let (room, from, count) = (room.clone(), from + at as u64, length.saturating_sub(at).min(out.len()));
                drop(place);
                read_all(&room.file, from, &mut out[..count]).map(|()| count)
            }
        }
    }
}

#[cfg(unix)]
fn read_all(file: &File, at: u64, out: &mut [u8]) -> io::Result<()> {
    std::os::unix::fs::FileExt::read_exact_at(file, out, at)
}

#[cfg(unix)]
fn write_all(file: &File, at: u64, data: &[u8]) -> io::Result<()> {
    std::os::unix::fs::FileExt::write_all_at(file, data, at)
}

#[cfg(windows)]
fn read_all(file: &File, mut at: u64, mut out: &mut [u8]) -> io::Result<()> {
    use std::os::windows::fs::FileExt;
    while !out.is_empty() {
        let count = file.seek_read(out, at)?;
        if count == 0 {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        (out, at) = (&mut out[count..], at + count as u64);
    }
    Ok(())
}

#[cfg(windows)]
fn write_all(file: &File, mut at: u64, mut data: &[u8]) -> io::Result<()> {
    use std::os::windows::fs::FileExt;
    while !data.is_empty() {
        let count = file.seek_write(data, at)?;
        if count == 0 {
            return Err(io::ErrorKind::WriteZero.into());
        }
        (data, at) = (&data[count..], at + count as u64);
    }
    Ok(())
}

/// A file on disk. It has no name while it is in use, so the system removes it even when the program
/// crashes. Where that does not work it keeps its name.
struct Room {
    file: File,
    named: Option<PathBuf>,
}

impl Drop for Room {
    fn drop(&mut self) {
        if let Some(path) = &self.named {
            let _ = std::fs::remove_file(path);
        }
    }
}

impl Room {
    fn new(folder: &Path) -> io::Result<Self> {
        static NUMBER: AtomicU64 = AtomicU64::new(0);
        loop {
            let path = folder.join(format!("dopeplayer-{}-{}{ENDING}", std::process::id(), NUMBER.fetch_add(1, Ordering::Relaxed)));
            let mut options = OpenOptions::new();
            options.read(true).write(true).create_new(true);
            #[cfg(unix)]
            std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
            #[cfg(windows)]
            std::os::windows::fs::OpenOptionsExt::custom_flags(&mut options, 0x0400_0000); // FILE_FLAG_DELETE_ON_CLOSE
            let file = match options.open(&path) {
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue, // From a crash, or another computer.
                file => file?,
            };
            let named = if cfg!(windows) || std::fs::remove_file(&path).is_ok() { None } else { Some(path) };
            if named.is_some() {
                let _ = file.try_lock(); // So that nobody else thinks it is abandoned.
            }
            return Ok(Self { file, named });
        }
    }
}

/// Removes files that a crash has left behind. The one in use is locked.
fn sweep(folder: &Path) {
    for entry in std::fs::read_dir(folder).into_iter().flatten().flatten() {
        let name = entry.file_name();
        let ours = name.to_str().is_some_and(|n| n.starts_with("dopeplayer-") && n.ends_with(ENDING));
        if ours && entry.file_type().is_ok_and(|t| t.is_file()) && File::open(entry.path()).is_ok_and(|f| f.try_lock().is_ok()) {
            let _ = std::fs::remove_file(entry.path());
        }
    }
}

/// How much may be saved, and where.
#[derive(Debug, Clone, Default)]
pub struct Limits {
    pub most: usize,
    pub folder: Option<PathBuf>,
    /// In seconds.
    pub time: Option<f64>,
}

#[derive(Default)]
struct Status {
    waiting: AtomicUsize,
    quit: AtomicBool,
    failures: AtomicUsize,
    error: Mutex<Option<io::Error>>,
    /// Nothing more may be written.
    sealed: AtomicBool,
}

pub struct Store {
    most: usize,
    part: usize,
    time: Option<f64>,
    disk: Option<(Sender<(Weak<Body>, usize)>, Arc<Status>)>,
    /// How many errors we have adapted to.
    failures: usize,
}

impl Store {
    pub fn new(limits: &Limits) -> Self {
        let disk = limits.folder.clone().map(|folder| {
            let (send, receive) = channel();
            let status = Arc::new(Status::default());
            let (s, size) = (status.clone(), (limits.most / FILES) as u64);
            std::thread::spawn(move || write(&folder, size.max(LEAST_FILE), &receive, &s));
            (send, status)
        });
        // The oldest file remains until everything in it is discarded.
        let most = if disk.is_some() { limits.most - (limits.most / FILES).max(LEAST_FILE as usize).min(limits.most / 2) } else { limits.most };
        Self { most, part: (most / 64).clamp(LEAST_PART, PART), time: limits.time, disk, failures: 0 }
    }

    /// Appends to `last`, or gives a new piece when it is full.
    pub fn add(&self, last: Option<&Arc<Body>>, data: &[u8]) -> Option<Arc<Body>> {
        if let Some(last) = last {
            if last.len() < self.part {
                last.grow(data);
                return None;
            }
            self.close(last);
        }
        Some(Body::new(data.to_vec()))
    }

    /// The piece grows no more, and may be moved to the disk.
    pub fn close(&self, body: &Arc<Body>) {
        if let Some((send, status)) = &self.disk {
            if status.sealed.load(Ordering::Relaxed) {
                return;
            }
            let length = body.len();
            status.waiting.fetch_add(length, Ordering::Relaxed);
            let _ = send.send((Arc::downgrade(body), length));
        }
    }

    /// What comes is copy protected, so it may only be in memory. True the first time, when it would
    /// otherwise have ended up on disk.
    pub fn seal(&mut self) -> bool {
        let Some((_, status)) = &self.disk else { return false };
        let new = !status.sealed.swap(true, Ordering::Relaxed);
        self.most = self.most.min(MEMORY);
        new
    }

    /// Is there too much, when it is already this much and this long?
    pub fn is_full(&mut self, bytes: usize, seconds: f64) -> bool {
        if let Some((_, status)) = &self.disk {
            let failures = status.failures.load(Ordering::Relaxed);
            if failures != self.failures {
                self.failures = failures;
                // The disk is full, or gone. What is discarded makes room for the new.
                self.most = self.most.min(bytes / 8 * 7).max(MEMORY.min(self.most));
            }
            if status.waiting.load(Ordering::Relaxed) > MEMORY && bytes > MEMORY {
                return true;
            }
        }
        bytes > self.most || self.time.is_some_and(|most| seconds > most)
    }

    /// What has gone wrong since last time.
    pub fn trouble(&self) -> Option<io::Error> {
        self.disk.as_ref()?.1.error.lock().unwrap_or_else(|e| e.into_inner()).take()
    }
}

impl Drop for Store {
    fn drop(&mut self) {
        if let Some((_, status)) = &self.disk {
            status.quit.store(true, Ordering::Relaxed);
        }
    }
}

fn write(folder: &Path, size: u64, bodies: &Receiver<(Weak<Body>, usize)>, status: &Status) {
    sweep(folder);
    let mut room: Option<(Arc<Room>, u64)> = None;
    let mut told = false;
    for (body, length) in bodies {
        // If it is already discarded there is nothing to save.
        while !status.quit.load(Ordering::Relaxed) && !status.sealed.load(Ordering::Relaxed) && let Some(body) = body.upgrade() {
            match keep(folder, size, &mut room, &body) {
                Ok(()) => {
                    told = false;
                    break;
                }
                Err(error) => {
                    room = None;
                    if !std::mem::replace(&mut told, true) {
                        *status.error.lock().unwrap_or_else(|e| e.into_inner()) = Some(error);
                    }
                    status.failures.fetch_add(1, Ordering::Relaxed);
                    drop(body);
                    (0..20).take_while(|_| !status.quit.load(Ordering::Relaxed)).for_each(|_| std::thread::sleep(Duration::from_millis(50)));
                }
            }
        }
        status.waiting.fetch_sub(length, Ordering::Relaxed);
    }
}

fn keep(folder: &Path, size: u64, room: &mut Option<(Arc<Room>, u64)>, body: &Body) -> io::Result<()> {
    // It no longer grows, so it can be read while it is being written.
    let data = match &*body.lock() {
        Place::Memory(data) => data.clone(),
        Place::Disk(..) => return Ok(()),
    };
    if room.as_ref().is_none_or(|r| r.1 >= size) {
        *room = Some((Arc::new(Room::new(folder)?), 0));
    }
    let Some((file, end)) = room else { return Ok(()) };
    write_all(&file.file, *end, &data)?;
    *body.lock() = Place::Disk(file.clone(), *end, data.len());
    *end += data.len() as u64;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Instant;

    fn folder(name: &str) -> PathBuf {
        let folder = std::env::temp_dir().join(format!("dope-store-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        folder
    }

    fn until(done: impl Fn() -> bool) {
        let since = Instant::now();
        while !done() {
            assert!(since.elapsed() < Duration::from_secs(20));
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    #[test]
    fn det_kopieringsskyddade_stannar_i_minnet() {
        let folder = folder("skydd");
        let mut store = Store::new(&Limits { most: MEMORY + (64 << 20), folder: Some(folder.clone()), time: None });
        assert!(store.seal() && !store.seal(), "det sägs en gång");
        let mut all: Vec<Arc<Body>> = Vec::new();
        for _ in 0..40 {
            all.extend(store.add(all.last(), &[7; 100_000]));
        }
        all.iter().for_each(|b| store.close(b));
        std::thread::sleep(Duration::from_millis(200));
        assert!(all.iter().all(|b| matches!(&*b.lock(), Place::Memory(_))));
        assert_eq!(std::fs::read_dir(&folder).unwrap().map(|f| f.unwrap().metadata().unwrap().len()).sum::<u64>(), 0);
        // And then the limit for memory applies.
        assert!(!store.is_full(MEMORY / 2, 1.0) && store.is_full(MEMORY + 1, 1.0));
        assert!(!Store::new(&Limits { most: 1 << 20, folder: None, time: None }).seal());
        drop((store, all));
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn delarna_flyttas_till_disken_och_lases_dar() {
        let folder = folder("disk");
        // Someone's crash, and one that is in use right now.
        std::fs::write(folder.join("dopeplayer-1-0.buffert"), b"gammalt").unwrap();
        let used = File::create(folder.join("dopeplayer-1-1.buffert")).unwrap();
        used.try_lock().unwrap();
        std::fs::write(folder.join("annat.buffert"), b"inte vart").unwrap();
        let store = Store::new(&Limits { most: 64 << 20, folder: Some(folder.clone()), time: None });
        let mut all: Vec<Arc<Body>> = Vec::new();
        for n in 0..4000u32 {
            all.extend(store.add(all.last(), &n.to_le_bytes().repeat(500)));
        }
        let last = all.len() - 1;
        until(|| all[..last].iter().all(|b| matches!(&*b.lock(), Place::Disk(..))));
        assert!(matches!(&*all[last].lock(), Place::Memory(_)));
        let mut data: Vec<u8> = Vec::new();
        for body in &all {
            let mut out = vec![0; body.len() + 10];
            let count = body.read(3, &mut out[3..]).unwrap();
            assert_eq!((count + 3, body.read(0, &mut out[..3]).unwrap()), (body.len(), 3));
            data.extend(&out[..body.len()]);
        }
        assert!(data.chunks(2000).enumerate().all(|(n, d)| d == (n as u32).to_le_bytes().repeat(500)));
        let names = || {
            let mut names: Vec<_> = std::fs::read_dir(&folder).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
            names.sort();
            names
        };
        if cfg!(windows) {
            // There the file has a name as long as it is in use, and is removed when it is closed.
            drop((store, all));
            until(|| names().len() <= 2);
        }
        assert_eq!(names(), ["annat.buffert", "dopeplayer-1-1.buffert"]);
        drop(used);
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn utan_disk_haller_det_sig_i_minnet() {
        let mut store = Store::new(&Limits { most: 1 << 30, folder: Some("/finns/inte".into()), time: None });
        let mut all = std::collections::VecDeque::new();
        let mut bytes = 0;
        for _ in 0..500 {
            let part = vec![7; PART];
            bytes += part.len();
            all.extend(store.add(all.back(), &part));
            while store.is_full(bytes, 0.0) {
                bytes -= all.pop_front().map_or(0, |b| b.len());
            }
        }
        assert!(bytes <= MEMORY, "{bytes}");
        until(|| store.trouble().is_some());
        assert_eq!(all.back().unwrap().read(0, &mut [0; 10]).unwrap(), 10);
    }
}
