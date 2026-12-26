//! Registren: `idx1` sist i den första delen, och OpenDML:s egna i varje del.
use super::{AviDemuxer, Mode, Name, number, u16_at, u32_at};

/// Fler delar än så finns inte ens i en fil på flera terabyte.
const MOST_PLACES: usize = 4096;

/// Var bitarna i en ström börjar, och hur många enheter som ligger före.
#[derive(Default)]
pub struct Index {
    /// Den lägsta biten i platsen säger om det går att börja avkoda där.
    entries: Vec<(u64, u64)>,
    /// Enheter till och med den sista.
    end: u64,
}

impl Index {
    pub fn add(&mut self, at: u64, count: u64, units: u64, key: bool) {
        if self.entries.last().is_none_or(|l| l.0 >> 1 < at) {
            self.entries.push((at << 1 | u64::from(key), count));
            self.end = count + units;
        }
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    pub fn end(&self) -> u64 {
        self.end
    }

    /// Den sista nyckelbilden till och med `count`, annars den första som finns.
    pub fn key(&self, count: u64) -> Option<(u64, u64)> {
        let after = self.entries.partition_point(|e| e.1 <= count);
        let key = |e: &&(u64, u64)| e.0 & 1 == 1;
        self.entries[..after].iter().rev().find(key).or(self.entries[after..].iter().find(key)).map(|e| (e.0 >> 1, e.1))
    }

    /// Var den första biten med enheten `count` eller senare ligger.
    pub fn place(&self, count: u64) -> Option<u64> {
        self.entries.get(self.entries.partition_point(|e| e.1 < count)).map(|e| e.0 >> 1)
    }

    /// Platsen för den sista biten.
    pub fn last(&self) -> u64 {
        self.entries.last().map_or(0, |e| e.0 >> 1)
    }

    /// Antalet före den första biten på eller efter platsen.
    pub fn count_at(&self, at: u64) -> u64 {
        self.entries.get(self.entries.partition_point(|e| e.0 >> 1 < at)).map_or(self.end, |e| e.1)
    }
}

impl AviDemuxer {
    /// `indx` i huvudet: var de riktiga registren ligger, eller ett sådant direkt.
    pub(super) fn super_index(&mut self, stream: usize, d: &[u8]) {
        if d.get(3) != Some(&0) {
            return;
        }
        let used = u32_at(d, 4).unwrap_or(0) as usize;
        for entry in d.get(24..).unwrap_or(&[]).chunks_exact(16).take(used) {
            let at = u64::from_le_bytes(*entry.first_chunk().unwrap());
            if at > 0 && self.places.len() < MOST_PLACES {
                self.places.push((stream, at));
            }
        }
    }

    pub(super) fn index_chunk(&mut self, name: Name, d: &[u8], at: u64) {
        let Mode::Index { goal } = self.mode else { return };
        if &name == b"idx1" {
            self.first_index(d);
        } else if let Some((stream, _)) = self.places.pop_if(|p| p.1 == at) {
            self.part_index(stream, d);
        } else {
            return; // Ett annat register, på väg till `idx1`.
        }
        self.next_index(goal);
    }

    /// Sexton bytes per bit: namn, flaggor, plats och längd.
    fn first_index(&mut self, d: &[u8]) {
        let movi = self.movi.unwrap_or(0);
        let entries = || d.chunks_exact(16).filter_map(|e| Some((*e.first_chunk::<4>()?, u32_at(e, 4)?, u32_at(e, 8)?, u32_at(e, 12)?)));
        // Platserna räknas från "movi", men i en del filer från filens början.
        let first = entries().filter(|e| number(e.0).is_some()).map(|e| u64::from(e.2)).min().unwrap_or(0);
        let base = if first >= movi { 0 } else { movi };
        self.clear_index();
        let mut last = 0;
        for (name, flags, at, size) in entries() {
            let Some(stream) = number(name).and_then(|n| self.streams.get_mut(n)).filter(|_| &name[2..] != b"pc") else { continue };
            let at = base + u64::from(at);
            let units = stream.units(size);
            stream.index.add(at, stream.count, units, flags & 0x10 != 0 || !stream.video);
            stream.count += units;
            last = last.max(at + 1);
        }
        self.covered = last;
    }

    /// Ett register för en ström i en del av filen. Platserna är innehållets,
    /// åtta bytes efter bitens början.
    fn part_index(&mut self, stream: usize, d: &[u8]) {
        let (Some(words), Some(used), Some(base)) = (u16_at(d, 0), u32_at(d, 4), d.get(12..20)) else { return };
        let base = u64::from_le_bytes(*base.first_chunk().unwrap());
        let (Some(stream), true) = (self.streams.get_mut(stream), words >= 2 && d.get(3) == Some(&1)) else { return };
        for entry in d.get(24..).unwrap_or(&[]).chunks_exact(words as usize * 4).take(used as usize) {
            let (Some(at), Some(size)) = (u32_at(entry, 0), u32_at(entry, 4)) else { return };
            let at = base.saturating_add(at.into()).saturating_sub(8);
            let units = stream.units(size & 0x7fff_ffff);
            stream.index.add(at, stream.count, units, size >> 31 == 0);
            stream.count += units;
            self.covered = self.covered.max(at + 1);
        }
    }

    pub(super) fn clear_index(&mut self) {
        for stream in &mut self.streams {
            stream.index = Index::default();
            stream.count = 0;
        }
        self.covered = self.movi.map_or(0, |m| m + 4);
    }
}
