//! The file being recorded. Written continuously, so that what is recorded remains even
//! if the program dies, and always ends at a whole piece. A file that is finished is on the
//! disk for real, so that it survives a power failure.
use super::fail::Fail;
use crate::net::Cause;
use std::collections::VecDeque;
use std::fs::{File, OpenOptions};
use std::io::{ErrorKind, Seek, SeekFrom, Write};
use std::path::Path;
use std::time::{Duration, Instant};

/// At most this much is gathered, and for this long, before it is written.
const GATHER: usize = 256 << 10;
const PATIENCE: Duration = Duration::from_millis(500);

pub trait Output: Write + Send {
    /// Shortens what is written to this many bytes.
    fn cut(&mut self, length: u64);
    /// Overwrites something that already exists.
    fn patch(&mut self, at: u64, data: &[u8]) -> std::io::Result<()>;
    /// Waits until everything is on the disk for real.
    fn settle(&mut self) -> std::io::Result<()>;
}

impl Output for File {
    fn cut(&mut self, length: u64) {
        let _ = self.set_len(length);
    }

    fn patch(&mut self, at: u64, data: &[u8]) -> std::io::Result<()> {
        self.seek(SeekFrom::Start(at))?;
        self.write_all(data)
    }

    fn settle(&mut self) -> std::io::Result<()> {
        self.sync_all()
    }
}

/// Something that is overwritten when everything else is finished: where, and with what.
pub type Patch = (u64, Vec<u8>);

pub struct Disk {
    output: Box<dyn Output>,
    waiting: Vec<u8>,
    since: Instant,
    /// The file contains this much.
    pub written: u64,
    /// Every whole piece is this long. Zero when what is written at once belongs together.
    grain: u64,
    /// Where the whole pieces that are waiting end, and the latest that is written.
    ends: VecDeque<u64>,
    whole: u64,
    /// Is the name on the disk yet?
    folder: Option<File>,
}

pub(crate) fn explain(error: &std::io::Error) -> String {
    match error.kind() {
        ErrorKind::StorageFull => "the disk is full".into(),
        ErrorKind::QuotaExceeded => "the space you may use on the disk is full".into(),
        ErrorKind::FileTooLarge => "the file is too large for the disk".into(),
        ErrorKind::PermissionDenied => "the folder can't be written to".into(),
        ErrorKind::ReadOnlyFilesystem => "the disk can only be read".into(),
        ErrorKind::NotFound => "the folder does not exist".into(),
        _ => format!("the file can't be written: {error}"),
    }
}

impl Disk {
    /// An empty file may already exist, but never one that has something in it.
    pub fn create(path: &str, grain: u64) -> Result<Self, Fail> {
        if std::fs::metadata(path).is_ok_and(|m| m.is_dir() || m.len() > 0) {
            return Err(Fail::new(Cause::Disk, "the file already exists"));
        }
        let file = OpenOptions::new().write(true).create(true).truncate(false).open(path).map_err(|e| Fail::disk(&e))?;
        let folder = Path::new(path).parent().map(|p| if p.as_os_str().is_empty() { Path::new(".") } else { p });
        // Windows does not open folders, and does not need it.
        let folder = folder.filter(|_| cfg!(unix)).and_then(|f| File::open(f).ok());
        Ok(Self { folder, ..Self::new(Box::new(file), grain) })
    }

    pub fn new(output: Box<dyn Output>, grain: u64) -> Self {
        Self { output, waiting: Vec::new(), since: Instant::now(), written: 0, grain, ends: VecDeque::new(), whole: 0, folder: None }
    }

    /// Takes care of everything in `data`, which ends at a whole piece, and empties it.
    pub fn write(&mut self, data: &mut Vec<u8>) -> Result<(), Fail> {
        if data.is_empty() && self.waiting.is_empty() {
            return Ok(());
        }
        if self.waiting.is_empty() {
            self.since = Instant::now();
        }
        self.waiting.append(data);
        if self.grain == 0 {
            self.ends.push_back(self.written + self.waiting.len() as u64);
        }
        if self.waiting.len() >= GATHER || self.since.elapsed() >= PATIENCE { self.flush() } else { Ok(()) }
    }

    pub fn flush(&mut self) -> Result<(), Fail> {
        let mut left = &self.waiting[..];
        while !left.is_empty() {
            let error = match self.output.write(left) {
                Ok(0) => ErrorKind::WriteZero.into(),
                Ok(count) => {
                    self.written += count as u64;
                    left = &left[count..];
                    continue;
                }
                Err(e) if e.kind() == ErrorKind::Interrupted => continue,
                Err(error) => error,
            };
            self.pass();
            self.written = if self.grain > 0 { self.written - self.written % self.grain } else { self.whole };
            self.output.cut(self.written);
            self.waiting.clear();
            return Err(Fail::disk(&error));
        }
        self.waiting.clear();
        self.pass();
        Ok(())
    }

    fn pass(&mut self) {
        while let Some(end) = self.ends.pop_front_if(|end| *end <= self.written) {
            self.whole = end;
        }
    }

    /// Writes the last part, and then the corrections one after another. Each step is on
    /// the disk before the next starts, so that the file can be read wherever it ends.
    pub fn finish(&mut self, patches: Vec<Patch>) -> Result<(), Fail> {
        self.flush()?;
        self.settle()?;
        for (at, data) in patches {
            self.output.patch(at, &data).map_err(|e| Fail::disk(&e))?;
            self.settle()?;
        }
        if let Some(folder) = self.folder.take() {
            let _ = folder.sync_all(); // Not all file systems can do that.
        }
        Ok(())
    }

    fn settle(&mut self) -> Result<(), Fail> {
        match self.output.settle() {
            // It is not an ordinary file, or a disk that cannot promise anything.
            Err(e) if !matches!(e.kind(), ErrorKind::InvalidInput | ErrorKind::Unsupported) => Err(Fail::disk(&e)),
            _ => Ok(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};

    /// The disk, how large it is, and how much was stored safely each time someone asked.
    struct Small(Arc<Mutex<Vec<u8>>>, usize, Arc<Mutex<Vec<Vec<u8>>>>);

    impl Write for Small {
        fn write(&mut self, data: &[u8]) -> std::io::Result<usize> {
            let mut all = self.0.lock().unwrap();
            let count = data.len().min(self.1 - all.len()).min(1000);
            if count == 0 {
                return Err(ErrorKind::StorageFull.into());
            }
            all.extend_from_slice(&data[..count]);
            Ok(count)
        }

        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    impl Output for Small {
        fn cut(&mut self, length: u64) {
            self.0.lock().unwrap().truncate(length as usize);
        }

        fn patch(&mut self, at: u64, data: &[u8]) -> std::io::Result<()> {
            self.0.lock().unwrap()[at as usize..][..data.len()].copy_from_slice(data);
            Ok(())
        }

        fn settle(&mut self) -> std::io::Result<()> {
            self.2.lock().unwrap().push(self.0.lock().unwrap().clone());
            Ok(())
        }
    }

    #[test]
    fn full_disk_lamnar_hela_paket() {
        let all = Arc::new(Mutex::new(Vec::new()));
        let mut disk = Disk::new(Box::new(Small(all.clone(), 100_000, Arc::default())), 188);
        disk.write(&mut vec![1; 188 * 100]).unwrap();
        disk.flush().unwrap();
        assert_eq!((disk.written, all.lock().unwrap().len()), (18_800, 18_800));
        let error = disk.write(&mut vec![2; 188 * 2000]).unwrap_err();
        let whole = 100_000 - 100_000 % 188;
        assert_eq!((&error.text[..], disk.written, all.lock().unwrap().len()), ("the disk is full", whole, whole as usize));
    }

    #[test]
    fn full_disk_lamnar_hela_bitar() {
        let all = Arc::new(Mutex::new(Vec::new()));
        let mut disk = Disk::new(Box::new(Small(all.clone(), 10_000, Arc::default())), 0);
        for size in [3000, 4000, 2500] {
            disk.write(&mut vec![1; size]).unwrap();
        }
        disk.flush().unwrap();
        disk.write(&mut vec![1; 400]).unwrap();
        disk.write(&mut vec![1; 400]).unwrap();
        assert_eq!(disk.flush().unwrap_err(), Fail::new(Cause::DiskFull, "the disk is full"));
        assert_eq!((disk.written, all.lock().unwrap().len()), (9900, 9900));
    }

    #[test]
    fn det_som_ar_klart_ligger_sakert() {
        let (all, safe) = (Arc::default(), Arc::new(Mutex::new(Vec::new())));
        let mut disk = Disk::new(Box::new(Small(all, 100, safe.clone())), 0);
        disk.write(&mut b"abcdef".to_vec()).unwrap();
        disk.finish(vec![(1, b"XY".to_vec()), (0, b"Z".to_vec())]).unwrap();
        // Each step by itself: the correction that applies last must not end up first.
        assert_eq!(*safe.lock().unwrap(), [b"abcdef", b"aXYdef", b"ZXYdef"]);
    }

    #[test]
    fn skriver_aldrig_over_nagot() {
        let folder = std::env::temp_dir().join(format!("dope-disk-{}", std::process::id()));
        std::fs::create_dir(&folder).unwrap();
        let path = folder.join("a.ts");
        let name = path.to_str().unwrap();
        std::fs::write(&path, b"").unwrap();
        assert!(Disk::create(name, 188).is_ok());
        std::fs::write(&path, b"film").unwrap();
        assert_eq!(Disk::create(name, 188).err().map(|e| e.text).as_deref(), Some("the file already exists"));
        assert_eq!(Disk::create(folder.join("saknas/a.ts").to_str().unwrap(), 188).err().map(|e| e.text).as_deref(), Some("the folder does not exist"));
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
