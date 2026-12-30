//! Where the finished parts go: a file, several in the same folder, or the receiver.
use super::container::{Format, Leaf};
use super::disk::{Disk, Patch};
use super::fail::Fail;
use super::options::{Goal, Taker};
use std::fs::File;
use std::path::{Path, PathBuf};

enum Way {
    File(Disk),
    /// The folder, and the files that are to be safely on the disk when everything is finished.
    Folder(PathBuf, Vec<String>),
    Flow(Taker),
}

pub struct Place {
    way: Way,
    /// Bytes that are written.
    written: u64,
}

impl Place {
    pub fn new(goal: Goal, format: Format) -> Result<Self, Fail> {
        let way = match goal {
            Goal::Flow(taker) => Way::Flow(taker),
            Goal::File(path) => {
                // Also reports at once if the folder cannot be written to.
                let disk = Disk::create(&path, format.grain())?;
                if format == Format::Hls {
                    Way::Folder(Path::new(&path).parent().map(Path::to_owned).unwrap_or_default(), Vec::new())
                } else {
                    Way::File(disk)
                }
            }
        };
        Ok(Self { way, written: 0 })
    }

    pub fn written(&self) -> u64 {
        if let Way::File(disk) = &self.way { disk.written } else { self.written }
    }

    /// Takes care of everything that is finished.
    pub fn write(&mut self, data: &mut Vec<u8>, leaves: Vec<Leaf>) -> Result<(), Fail> {
        match &mut self.way {
            Way::File(disk) => return disk.write(data),
            Way::Flow(taker) => {
                let whole = std::mem::take(data);
                let mut taken = whole.is_empty() || taker(None, Some(&whole));
                self.written += whole.len() as u64;
                for (name, data) in leaves {
                    taken = taken && taker(Some(&name), data.as_deref());
                    self.written += data.map_or(0, |d| d.len() as u64);
                }
                if !taken {
                    return Err("the receiver did not want any more".into());
                }
            }
            Way::Folder(folder, all) => {
                for (name, data) in leaves {
                    let path = folder.join(&name);
                    let Some(data) = data else {
                        let _ = std::fs::remove_file(path);
                        all.retain(|n| *n != name);
                        continue;
                    };
                    // Whoever reads must never see half a file.
                    let half = folder.join(format!("{name}.tmp"));
                    let done = std::fs::write(&half, &data).and_then(|()| std::fs::rename(&half, path));
                    if let Err(error) = done {
                        let _ = std::fs::remove_file(half);
                        return Err(Fail::disk(&error));
                    }
                    self.written += data.len() as u64;
                    if !all.contains(&name) {
                        all.push(name);
                    }
                }
            }
        }
        Ok(())
    }

    pub fn finish(&mut self, patches: Vec<Patch>) -> Result<(), Fail> {
        match &mut self.way {
            Way::File(disk) => disk.finish(patches),
            Way::Folder(folder, all) => {
                for name in all.drain(..) {
                    // Not all file systems can promise anything.
                    let _ = File::open(folder.join(name)).and_then(|f| f.sync_all());
                }
                Ok(())
            }
            Way::Flow(_) => Ok(()),
        }
    }
}
