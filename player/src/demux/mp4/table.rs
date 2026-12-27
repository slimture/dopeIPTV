//! Tabellerna som säger var varje prov ligger och när det gäller
//! (ISO 14496-12, kapitel 8.6 och 8.7). De läses där de ligger i stället för
//! att vecklas ut: en trasig fil kan annars påstå att den har miljarder prov.
use super::boxes::{Boxes, Fields};

/// Tider större än så är trasiga, och skulle inte gå att räkna med.
const MAX_TIME: i64 = 1 << 60;

/// En lista med lika breda tal.
#[derive(Default)]
struct Numbers {
    data: Vec<u8>,
    bits: usize,
    count: u32,
}

impl Numbers {
    /// Listan får vara avklippt: då finns bara det som ryms.
    fn new(data: &[u8], bits: usize, count: u32) -> Self {
        let count = count.min(u32::try_from(data.len() * 8 / bits).unwrap_or(u32::MAX));
        Self { data: data[..(count as usize * bits).div_ceil(8)].to_vec(), bits, count }
    }

    fn get(&self, at: u32) -> Option<u64> {
        if at >= self.count {
            return None;
        }
        let at = at as usize;
        if self.bits == 4 {
            return Some(u64::from(self.data[at / 2] >> (4 - at % 2 * 4) & 15));
        }
        let bytes = self.bits / 8;
        Fields(&self.data[at * bytes..]).uint(bytes)
    }

    /// Hur många av talen som är högst `value`, när listan är i ordning.
    fn up_to(&self, value: u64) -> u32 {
        let (mut low, mut high) = (0, self.count);
        while low < high {
            let at = low + (high - low) / 2;
            if self.get(at).is_some_and(|v| v <= value) { low = at + 1 } else { high = at }
        }
        low
    }
}

enum Sizes {
    Same(u32),
    Each(Numbers),
}

/// Lika många prov i varje klump, från en viss klump.
struct Chunks {
    first: u32,
    sample: u64,
    each: u32,
    setup: u32,
}

/// Lika långa prov, från ett visst prov.
struct Times {
    first: u32,
    time: i64,
    step: u32,
}

pub struct Table {
    pub count: u32,
    sizes: Sizes,
    times: Vec<Times>,
    /// Från vilket prov, och hur mycket senare det visas än det avkodas.
    shifts: Vec<(u32, i32)>,
    pub least_shift: i32,
    /// Saknas när alla är nyckelbilder.
    keys: Option<Numbers>,
    chunks: Vec<Chunks>,
    offsets: Numbers,
    /// Så många prov får bli ett paket: ljud utan packning har ett prov per punkt.
    group: u32,
}

/// Ett prov, eller flera som hör ihop.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Sample {
    pub offset: u64,
    pub size: u32,
    /// När det ska avkodas och visas, i spårets egna steg.
    pub decode: i64,
    pub show: i64,
    pub duration: i64,
    pub key: bool,
    pub count: u32,
    /// Vilken av spårets beskrivningar som gäller, räknat från noll.
    pub setup: u32,
}

/// Var i filen ett prov ligger, och hur många som följer direkt efter.
#[derive(Clone, Copy)]
pub struct Place {
    pub sample: u32,
    offset: u64,
    left: u32,
}

impl Table {
    /// `raw` är bytes per prov och hur många prov ett paket får ha, för ljud
    /// utan packning.
    pub fn new(stbl: &[u8], raw: Option<(u32, u32)>) -> Self {
        let mut table = Self {
            count: 0,
            sizes: Sizes::Same(0),
            times: Vec::new(),
            shifts: Vec::new(),
            least_shift: 0,
            keys: None,
            chunks: Vec::new(),
            offsets: Numbers::default(),
            group: 1,
        };
        let mut runs = Vec::new();
        for (kind, data) in Boxes(stbl) {
            let Some((version, _, fields)) = Fields::full(data) else { continue };
            // Det som är avklippt används så långt det räcker.
            let _ = match &kind {
                b"stsz" | b"stz2" => table.sizes(&kind, fields),
                b"stts" => table.times(fields),
                b"ctts" => table.shifts(version, fields),
                // I QuickTime står nyckelbilder med öppen början i en egen lista.
                b"stss" | b"stps" => list(fields, 32).map(|l| table.add_keys(l)),
                b"stco" => list(fields, 32).map(|l| table.offsets = l),
                b"co64" => list(fields, 64).map(|l| table.offsets = l),
                b"stsc" => list(fields, 96).map(|l| runs = l.data),
                _ => None,
            };
        }
        if let (Some((bytes, group)), Sizes::Same(size)) = (raw, &mut table.sizes) {
            (*size, table.group) = (bytes, group);
        }
        table.chunks(&runs);
        if matches!(table.sizes, Sizes::Same(0)) {
            table.count = 0; // Miljarder prov utan innehåll, till exempel.
        }
        table
    }

    fn sizes(&mut self, kind: &[u8; 4], mut fields: Fields) -> Option<()> {
        let same = fields.u32()?;
        let count = fields.u32()?;
        self.count = count;
        let bits = match kind {
            b"stsz" if same > 0 => {
                self.sizes = Sizes::Same(same);
                return Some(());
            }
            b"stsz" => 32,
            _ if matches!(same & 0xff, 4 | 8 | 16) => same as usize & 0xff,
            _ => return None,
        };
        let sizes = Numbers::new(fields.0, bits, count);
        self.count = sizes.count;
        self.sizes = Sizes::Each(sizes);
        Some(())
    }

    fn times(&mut self, mut fields: Fields) -> Option<()> {
        let count = fields.u32()?;
        let (mut first, mut time) = (0u32, 0i64);
        self.times.clear();
        for _ in 0..count {
            let (samples, step) = (fields.u32()?, fields.u32()?);
            // Så stora steg är egentligen under noll, vilket ingen kan spela.
            let step = if step > i32::MAX as u32 { 0 } else { step };
            if samples == 0 {
                continue;
            }
            self.times.push(Times { first, time, step });
            time = time.checked_add(i64::from(samples) * i64::from(step)).filter(|&t| t < MAX_TIME)?;
            first = first.checked_add(samples)?;
        }
        Some(())
    }

    fn shifts(&mut self, version: u8, mut fields: Fields) -> Option<()> {
        let count = fields.u32()?;
        let mut first = 0u32;
        self.shifts.clear();
        for _ in 0..count {
            let (samples, shift) = (fields.u32()?, fields.u32()? as i32);
            // Version 0 ska inte ha tal under noll, men en del filer har det ändå.
            let shift = if version == 0 && shift == i32::MIN { 0 } else { shift };
            if samples == 0 {
                continue;
            }
            self.shifts.push((first, shift));
            self.least_shift = self.least_shift.min(shift);
            first = first.checked_add(samples)?;
        }
        Some(())
    }

    fn add_keys(&mut self, more: Numbers) {
        let Some(keys) = self.keys.take() else { return self.keys = Some(more) };
        let mut all: Vec<_> = keys.data.chunks_exact(4).chain(more.data.chunks_exact(4)).collect();
        all.sort_unstable();
        self.keys = Some(Numbers::new(&all.concat(), 32, u32::MAX));
    }

    fn chunks(&mut self, runs: &[u8]) {
        let total = u64::from(self.offsets.count);
        let mut sample = 0u64;
        for (at, run) in runs.chunks_exact(12).enumerate() {
            let mut fields = Fields(run);
            let (Some(first), Some(each)) = (fields.u32(), fields.u32()) else { break };
            let next = runs.get(at * 12 + 12..).and_then(|r| Fields(r).u32()).map_or(total + 1, u64::from);
            let Some(first) = first.checked_sub(1) else { break };
            if u64::from(first) >= total || next <= u64::from(first) + 1 && at * 12 + 12 < runs.len() || each == 0 {
                break;
            }
            if self.chunks.is_empty() && first > 0 {
                break;
            }
            let setup = fields.u32().unwrap_or(1).saturating_sub(1);
            self.chunks.push(Chunks { first, sample, each, setup });
            sample += (next.min(total + 1) - 1 - u64::from(first)) * u64::from(each);
        }
        self.count = self.count.min(u32::try_from(sample).unwrap_or(u32::MAX));
    }

    fn size(&self, sample: u32) -> u32 {
        match &self.sizes {
            Sizes::Same(size) => *size,
            Sizes::Each(sizes) => sizes.get(sample).unwrap_or(0) as u32,
        }
    }

    /// Söker upp ett prov. Går bara att läsa vidare från när det finns.
    pub fn find(&self, sample: u32) -> Place {
        let nowhere = Place { sample: self.count, offset: 0, left: 0 };
        if sample >= self.count {
            return nowhere;
        }
        let at = self.chunks.partition_point(|c| c.sample <= sample.into());
        let Some(run) = at.checked_sub(1).map(|at| &self.chunks[at]) else { return nowhere };
        let after = u64::from(sample) - run.sample;
        let chunk = run.first + (after / u64::from(run.each)) as u32;
        let inside = (after % u64::from(run.each)) as u32;
        let before = match &self.sizes {
            Sizes::Same(size) => u64::from(*size) * u64::from(inside),
            Sizes::Each(_) => (sample - inside..sample).map(|s| u64::from(self.size(s))).sum(),
        };
        let Some(start) = self.offsets.get(chunk) else { return nowhere };
        Place { sample, offset: start.saturating_add(before), left: run.each - inside }
    }

    /// Går förbi det i klumpen som inte finns att läsa: det som börjar före
    /// `from`, eller resten om den ligger efter `to`.
    pub fn pass(&self, place: Place, from: u64, to: u64) -> Place {
        let count = match &self.sizes {
            _ if place.offset >= to => place.left,
            Sizes::Same(size) => {
                let count = from.saturating_sub(place.offset).div_ceil((*size).into());
                count.min(place.left.into()) as u32
            }
            Sizes::Each(_) => 0,
        };
        if count == 0 { place } else { self.find(place.sample.saturating_add(count)) }
    }

    /// Början av paketet som provet hör till, när flera prov blir ett.
    pub fn aligned(&self, sample: u32) -> u32 {
        if self.group == 1 {
            return sample;
        }
        let at = self.chunks.partition_point(|c| c.sample <= sample.into());
        let Some(run) = at.checked_sub(1).map(|at| &self.chunks[at]) else { return sample };
        let inside = (u64::from(sample) - run.sample) % u64::from(run.each);
        sample - (inside % u64::from(self.group)) as u32
    }

    /// Provet på en plats, om det finns, och platsen efter det.
    pub fn read(&self, place: &Place) -> Option<(Sample, Place)> {
        if place.sample >= self.count {
            return None;
        }
        let count = self.group.min(place.left).min(self.count - place.sample).max(1);
        // Bara lika stora prov slås ihop.
        let size = self.size(place.sample).checked_mul(count).unwrap_or(u32::MAX);
        let next = place.sample + count;
        let after = if count < place.left {
            Place { sample: next, offset: place.offset.saturating_add(size.into()), left: place.left - count, ..*place }
        } else {
            self.find(next)
        };
        let decode = self.time(place.sample);
        let duration = self.time(next) - decode;
        let sample = Sample {
            offset: place.offset,
            size,
            decode,
            show: decode + i64::from(self.shift(place.sample)),
            duration,
            key: self.is_key(place.sample),
            count,
            setup: self.setup(place.sample),
        };
        Some((sample, after))
    }

    fn setup(&self, sample: u32) -> u32 {
        let at = self.chunks.partition_point(|c| c.sample <= sample.into());
        at.checked_sub(1).map_or(0, |at| self.chunks[at].setup)
    }

    /// När provet ska avkodas. Efter tabellens slut fortsätter den sista takten.
    pub fn time(&self, sample: u32) -> i64 {
        let at = self.times.partition_point(|t| t.first <= sample);
        let Some(run) = at.checked_sub(1).map(|at| &self.times[at]) else { return 0 };
        run.time.saturating_add(i64::from(sample - run.first) * i64::from(run.step)).min(MAX_TIME)
    }

    fn shift(&self, sample: u32) -> i32 {
        let at = self.shifts.partition_point(|s| s.0 <= sample);
        at.checked_sub(1).map_or(0, |at| self.shifts[at].1)
    }

    pub fn show(&self, sample: u32) -> i64 {
        self.time(sample) + i64::from(self.shift(sample))
    }

    fn is_key(&self, sample: u32) -> bool {
        let Some(keys) = &self.keys else { return true };
        let number = u64::from(sample) + 1;
        keys.up_to(number).checked_sub(1).and_then(|at| keys.get(at)) == Some(number)
    }

    /// Det sista provet som avkodas vid eller före `time`.
    pub fn at(&self, time: i64) -> u32 {
        let at = self.times.partition_point(|t| t.time <= time);
        let Some(run) = at.checked_sub(1).map(|at| &self.times[at]) else { return 0 };
        let steps = if run.step == 0 { 0 } else { (time - run.time) / i64::from(run.step) };
        let end = self.times.get(at).map_or(self.count, |t| t.first).max(run.first + 1);
        let sample = i64::from(run.first).saturating_add(steps).min(i64::from(end) - 1);
        (sample as u32).min(self.count.saturating_sub(1))
    }

    /// Nyckelbilden vid eller före ett prov.
    pub fn key_before(&self, sample: u32) -> Option<u32> {
        let Some(keys) = &self.keys else { return Some(sample) };
        let at = keys.up_to(u64::from(sample) + 1).checked_sub(1)?;
        (keys.get(at)? as u32).checked_sub(1).filter(|&k| k <= sample)
    }

    /// Så mycket kortare än det förra är det sista provet.
    pub fn padding(&self, sample: &Sample) -> i64 {
        let [.., before, last] = &self.times[..] else { return 0 };
        let short = last.first + 1 == self.count && sample.decode == last.time;
        if short { (i64::from(before.step) - sample.duration).max(0) } else { 0 }
    }

    /// Den enda längden, om alla prov är lika långa.
    pub fn step(&self) -> Option<u32> {
        let [only] = &self.times[..] else { return None };
        Some(only.step).filter(|&s| s > 0)
    }
}

fn list(mut fields: Fields, bits: usize) -> Option<Numbers> {
    let count = fields.u32()?;
    Some(Numbers::new(fields.0, bits, count))
}
