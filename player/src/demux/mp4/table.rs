//! The tables that say where each sample is and when it applies (ISO 14496-12, sections 8.6 and 8.7).
//! They are read where they are instead of being expanded: a broken file could otherwise claim to
//! have billions of samples.
use super::boxes::{Boxes, Fields};

/// Times larger than this are broken, and could not be used in calculations.
const MAX_TIME: i64 = 1 << 60;

/// A list of numbers of equal width.
#[derive(Default)]
struct Numbers {
    data: Vec<u8>,
    bits: usize,
    count: u32,
}

impl Numbers {
    /// The list may be cut off: then only what fits is there.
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

    /// How many of the numbers are at most `value`, when the list is in order.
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

/// The same number of samples in each chunk, from a certain chunk.
struct Chunks {
    first: u32,
    sample: u64,
    each: u32,
    setup: u32,
}

/// Samples of equal length, from a certain sample.
struct Times {
    first: u32,
    time: i64,
    step: u32,
}

pub struct Table {
    pub count: u32,
    sizes: Sizes,
    times: Vec<Times>,
    /// From which sample, and how much later it is shown than it is decoded.
    shifts: Vec<(u32, i32)>,
    pub least_shift: i32,
    /// Missing when all are key frames.
    keys: Option<Numbers>,
    chunks: Vec<Chunks>,
    offsets: Numbers,
    /// This many samples may become one packet: uncompressed audio has one MP4 sample per audio sample.
    group: u32,
}

/// One sample, or several that belong together.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Sample {
    pub offset: u64,
    pub size: u32,
    /// When it is to be decoded and shown, in the track's own steps.
    pub decode: i64,
    pub show: i64,
    pub duration: i64,
    pub key: bool,
    pub count: u32,
    /// Which of the track's descriptions applies, counted from zero.
    pub setup: u32,
}

/// Where in the file a sample is, and how many follow directly after.
#[derive(Clone, Copy)]
pub struct Place {
    pub sample: u32,
    offset: u64,
    left: u32,
}

impl Table {
    /// `raw` is bytes per sample and how many samples a packet may have, for uncompressed audio.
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
            // What is cut off is used as far as it goes.
            let _ = match &kind {
                b"stsz" | b"stz2" => table.sizes(&kind, fields),
                b"stts" => table.times(fields),
                b"ctts" => table.shifts(version, fields),
                // In QuickTime, key frames with an open start are in a list of their own.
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
            table.count = 0; // Billions of samples without content, for example.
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
            // Steps this large are really below zero, which nobody can play.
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
            // Version 0 should not have numbers below zero, but some files have them anyway.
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

    /// Looks up a sample. It is only possible to read on from there when it exists.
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

    /// Goes past what in the chunk cannot be read: what starts before `from`, or the rest if it is after
    /// `to`.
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

    /// The start of the packet that the sample belongs to, when several samples become one.
    pub fn aligned(&self, sample: u32) -> u32 {
        if self.group == 1 {
            return sample;
        }
        let at = self.chunks.partition_point(|c| c.sample <= sample.into());
        let Some(run) = at.checked_sub(1).map(|at| &self.chunks[at]) else { return sample };
        let inside = (u64::from(sample) - run.sample) % u64::from(run.each);
        sample - (inside % u64::from(self.group)) as u32
    }

    /// The sample at a position, if it exists, and the position after it.
    pub fn read(&self, place: &Place) -> Option<(Sample, Place)> {
        if place.sample >= self.count {
            return None;
        }
        let count = self.group.min(place.left).min(self.count - place.sample).max(1);
        // Only samples of equal size are combined.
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

    /// When the sample is to be decoded. After the end of the table the last rate continues.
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

    /// The last sample decoded at or before `time`.
    pub fn at(&self, time: i64) -> u32 {
        let at = self.times.partition_point(|t| t.time <= time);
        let Some(run) = at.checked_sub(1).map(|at| &self.times[at]) else { return 0 };
        let steps = if run.step == 0 { 0 } else { (time - run.time) / i64::from(run.step) };
        let end = self.times.get(at).map_or(self.count, |t| t.first).max(run.first + 1);
        let sample = i64::from(run.first).saturating_add(steps).min(i64::from(end) - 1);
        (sample as u32).min(self.count.saturating_sub(1))
    }

    /// The key frame at or before a sample.
    pub fn key_before(&self, sample: u32) -> Option<u32> {
        let Some(keys) = &self.keys else { return Some(sample) };
        let at = keys.up_to(u64::from(sample) + 1).checked_sub(1)?;
        (keys.get(at)? as u32).checked_sub(1).filter(|&k| k <= sample)
    }

    /// The last sample is this much shorter than the previous one.
    pub fn padding(&self, sample: &Sample) -> i64 {
        let [.., before, last] = &self.times[..] else { return 0 };
        let short = last.first + 1 == self.count && sample.decode == last.time;
        if short { (i64::from(before.step) - sample.duration).max(0) } else { 0 }
    }

    /// The only length, if all samples are equally long.
    pub fn step(&self) -> Option<u32> {
        let [only] = &self.times[..] else { return None };
        Some(only.step).filter(|&s| s > 0)
    }
}

fn list(mut fields: Fields, bits: usize) -> Option<Numbers> {
    let count = fields.u32()?;
    Some(Numbers::new(fields.0, bits, count))
}
