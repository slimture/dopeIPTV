//! Filen som spelas in. Skrivs löpande, så att det som är inspelat finns kvar även
//! om programmet dör, och slutar alltid på en hel bit. En fil som är klar ligger på
//! disken på riktigt, så att den tål ett strömavbrott.
use super::fail::Fail;
use crate::net::Cause;
use std::collections::VecDeque;
use std::fs::{File, OpenOptions};
use std::io::{ErrorKind, Seek, SeekFrom, Write};
use std::path::Path;
use std::time::{Duration, Instant};

/// Så mycket samlas som mest, och så länge, innan det skrivs.
const GATHER: usize = 256 << 10;
const PATIENCE: Duration = Duration::from_millis(500);

pub trait Output: Write + Send {
    /// Kortar det som är skrivet till så många bytes.
    fn cut(&mut self, length: u64);
    /// Skriver över något som redan finns.
    fn patch(&mut self, at: u64, data: &[u8]) -> std::io::Result<()>;
    /// Väntar tills allt ligger på disken på riktigt.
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

/// Något som skrivs över när allt annat är klart: var, och med vad.
pub type Patch = (u64, Vec<u8>);

pub struct Disk {
    output: Box<dyn Output>,
    waiting: Vec<u8>,
    since: Instant,
    /// Så mycket finns i filen.
    pub written: u64,
    /// Så lång är varje hel bit. Noll när det som skrivs på en gång hör ihop.
    grain: u64,
    /// Var de hela bitarna som väntar slutar, och den senaste som är skriven.
    ends: VecDeque<u64>,
    whole: u64,
    /// Finns namnet på disken än?
    folder: Option<File>,
}

pub(crate) fn explain(error: &std::io::Error) -> String {
    match error.kind() {
        ErrorKind::StorageFull => "disken är full".into(),
        ErrorKind::QuotaExceeded => "utrymmet du får använda på disken är slut".into(),
        ErrorKind::FileTooLarge => "filen är för stor för disken".into(),
        ErrorKind::PermissionDenied => "det går inte att skriva i mappen".into(),
        ErrorKind::ReadOnlyFilesystem => "disken går bara att läsa".into(),
        ErrorKind::NotFound => "mappen finns inte".into(),
        _ => format!("filen går inte att skriva: {error}"),
    }
}

impl Disk {
    /// En tom fil får finnas redan, men aldrig en som har något i sig.
    pub fn create(path: &str, grain: u64) -> Result<Self, Fail> {
        if std::fs::metadata(path).is_ok_and(|m| m.is_dir() || m.len() > 0) {
            return Err(Fail::new(Cause::Disk, "filen finns redan"));
        }
        let file = OpenOptions::new().write(true).create(true).truncate(false).open(path).map_err(|e| Fail::disk(&e))?;
        let folder = Path::new(path).parent().map(|p| if p.as_os_str().is_empty() { Path::new(".") } else { p });
        // Windows öppnar inte mappar, och behöver det inte.
        let folder = folder.filter(|_| cfg!(unix)).and_then(|f| File::open(f).ok());
        Ok(Self { folder, ..Self::new(Box::new(file), grain) })
    }

    pub fn new(output: Box<dyn Output>, grain: u64) -> Self {
        Self { output, waiting: Vec::new(), since: Instant::now(), written: 0, grain, ends: VecDeque::new(), whole: 0, folder: None }
    }

    /// Tar hand om allt i `data`, som slutar på en hel bit, och tömmer den.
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

    /// Skriver det sista, och sedan rättelserna i tur och ordning. Varje steg ligger
    /// på disken innan nästa börjar, så att filen går att läsa var det än tar slut.
    pub fn finish(&mut self, patches: Vec<Patch>) -> Result<(), Fail> {
        self.flush()?;
        self.settle()?;
        for (at, data) in patches {
            self.output.patch(at, &data).map_err(|e| Fail::disk(&e))?;
            self.settle()?;
        }
        if let Some(folder) = self.folder.take() {
            let _ = folder.sync_all(); // Alla disksystem kan inte det.
        }
        Ok(())
    }

    fn settle(&mut self) -> Result<(), Fail> {
        match self.output.settle() {
            // Det är ingen vanlig fil, eller en disk som inte kan lova något.
            Err(e) if !matches!(e.kind(), ErrorKind::InvalidInput | ErrorKind::Unsupported) => Err(Fail::disk(&e)),
            _ => Ok(()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};

    /// Disken, hur stor den är, och hur mycket som låg säkert varje gång någon frågade.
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
        assert_eq!((&error.text[..], disk.written, all.lock().unwrap().len()), ("disken är full", whole, whole as usize));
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
        assert_eq!(disk.flush().unwrap_err(), Fail::new(Cause::DiskFull, "disken är full"));
        assert_eq!((disk.written, all.lock().unwrap().len()), (9900, 9900));
    }

    #[test]
    fn det_som_ar_klart_ligger_sakert() {
        let (all, safe) = (Arc::default(), Arc::new(Mutex::new(Vec::new())));
        let mut disk = Disk::new(Box::new(Small(all, 100, safe.clone())), 0);
        disk.write(&mut b"abcdef".to_vec()).unwrap();
        disk.finish(vec![(1, b"XY".to_vec()), (0, b"Z".to_vec())]).unwrap();
        // Varje steg för sig: rättelsen som gäller sist får inte hamna först.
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
        assert_eq!(Disk::create(name, 188).err().map(|e| e.text).as_deref(), Some("filen finns redan"));
        assert_eq!(Disk::create(folder.join("saknas/a.ts").to_str().unwrap(), 188).err().map(|e| e.text).as_deref(), Some("mappen finns inte"));
        std::fs::remove_dir_all(&folder).unwrap();
    }
}
