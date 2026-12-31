//! `moof`: a fragment of the film with its own tables (ISO 14496-12, section 8.8), and the indexes of
//! the fragments (`sidx` and `tfra`).
use super::boxes::{Boxes, Fields, find};
use super::crypt::{Guard, Secret, Secrets};
use super::table::Sample;

/// A fragment may have this many samples. More means a broken length.
const MAX_SAMPLES: u32 = 1 << 20;

/// What applies when the sample itself says nothing.
#[derive(Debug, Clone, Copy, Default)]
pub struct Defaults {
    duration: u32,
    size: u32,
    flags: u32,
}

impl Defaults {
    /// From `trex`, with the number of the track.
    pub fn extends(mut fields: Fields) -> Option<(u32, Self)> {
        let id = fields.u32()?;
        fields.u32()?;
        Some((id, Self { duration: fields.u32()?, size: fields.u32()?, flags: fields.u32()? }))
    }
}

#[derive(Clone)]
/// Samples stored in a row in the file.
pub struct Run {
    data: Vec<u8>,
    /// Bytes per sample in `data`.
    width: usize,
    version: u8,
    flags: u32,
    defaults: Defaults,
    first_flags: Option<u32>,
    at: u32,
    count: u32,
    pub offset: u64,
    time: i64,
    group: u32,
    /// How the samples are encrypted, and which of them is the first of the run.
    secrets: Secrets,
    first: u32,
}

impl Run {
    pub fn secret(&self) -> Option<&Secret> {
        self.secrets.get(self.first + self.at)
    }

    pub fn next(&self) -> Option<Sample> {
        if self.at >= self.count {
            return None;
        }
        let mut fields = Fields(self.data.get(self.at as usize * self.width..).unwrap_or(&[]));
        let mut get = |flag: u32, other: u32| if self.flags & flag != 0 { fields.u32() } else { Some(other) };
        let duration = get(0x100, self.defaults.duration)?;
        let size = get(0x200, self.defaults.size)?;
        let first = self.first_flags.filter(|_| self.at == 0).unwrap_or(self.defaults.flags);
        let flags = get(0x400, first)?;
        let shift = get(0x800, 0)?;
        let shift = if self.version == 0 { i64::from(shift) } else { i64::from(shift as i32) };
        // One audio sample per sample, all the same size. Otherwise they are already combined.
        let same = self.width == 0 && duration == 1;
        let count = if same { self.group.min(self.count - self.at) } else { 1 };
        Some(Sample {
            offset: self.offset,
            size: size.checked_mul(count).unwrap_or(u32::MAX),
            decode: self.time,
            show: self.time + shift,
            duration: i64::from(duration) * i64::from(count),
            key: flags & 0x1_0000 == 0,
            count,
            setup: 0,
        })
    }

    pub fn pass(&mut self, sample: &Sample) {
        self.at += sample.count;
        self.offset = self.offset.saturating_add(sample.size.into());
        self.time = self.time.saturating_add(sample.duration);
    }

    /// Where and when the run ends.
    pub(super) fn end(&self) -> (u64, i64) {
        if self.width == 0 {
            let count = self.count - self.at;
            let size = u64::from(self.defaults.size) * u64::from(count);
            let time = i64::from(self.defaults.duration) * i64::from(count);
            return (self.offset.saturating_add(size), self.time.saturating_add(time));
        }
        let mut end = (self.offset, self.time);
        for sample in self.data.chunks_exact(self.width).skip(self.at as usize) {
            let mut fields = Fields(sample);
            let mut get = |flag: u32, other: u32| if self.flags & flag != 0 { fields.u32().unwrap_or(0) } else { other };
            end.1 = end.1.saturating_add(get(0x100, self.defaults.duration).into());
            end.0 = end.0.saturating_add(get(0x200, self.defaults.size).into());
        }
        end
    }
}

/// One track's part of a fragment.
pub struct Part {
    pub track: u32,
    pub runs: Vec<Run>,
    /// The time where the next fragment takes over.
    pub end: i64,
    /// The fragment itself says when it starts.
    pub timed: bool,
}

/// `known` gives the defaults of the track, where the time is and how many samples become one packet.
/// `start` is where `moof` starts, and `base` is where the file it belongs to does.
pub fn read<'g>(
    moof: &[u8], start: u64, base: u64, known: impl Fn(u32) -> Option<(Defaults, i64, u32, Option<&'g Guard>)>,
) -> Vec<Part> {
    let mut parts: Vec<Part> = Vec::new();
    let mut room = MAX_SAMPLES;
    // Where the data of the previous track ended, for the oldest rules.
    let mut last_end = start;
    for (_, traf) in Boxes(moof).filter(|b| &b.0 == b"traf").take(512) {
        let Some((_, flags, mut header)) = find(traf, b"tfhd").and_then(Fields::full) else { continue };
        let Some(id) = header.u32() else { continue };
        let Some((mut defaults, clock, group, guard)) = known(id) else { continue };
        let place = (|| {
            let own = if flags & 1 != 0 { Some(header.u64()?) } else { None };
            header.take(if flags & 2 != 0 { 4 } else { 0 })?;
            for (flag, value) in [(8, &mut defaults.duration), (0x10, &mut defaults.size), (0x20, &mut defaults.flags)] {
                if flags & flag != 0 {
                    *value = header.u32()?;
                }
            }
            Some(match own {
                Some(own) => base.saturating_add(own),
                None if flags & 0x2_0000 != 0 => start,
                None => last_end,
            })
        })();
        let Some(place) = place else { continue };
        let said = find(traf, b"tfdt").and_then(Fields::full).and_then(|(version, _, mut f)| f.time(version));
        let said = said.and_then(|t| i64::try_from(t).ok()).filter(|&t| t < 1 << 60);
        // The same track can come several times in the same fragment.
        let before = parts.iter().rev().find(|p| p.track == id).map_or(clock, |p| p.end);
        let mut time = said.unwrap_or(before);
        let (mut offset, mut runs) = (place, Vec::new());
        for (_, trun) in Boxes(traf).filter(|b| &b.0 == b"trun") {
            let Some(mut run) = run(trun, place, offset, defaults) else { continue };
            (run.time, run.group) = (time, group);
            if run.count > room {
                break;
            }
            room -= run.count;
            (offset, time) = run.end();
            runs.push(run);
        }
        if let Some(guard) = guard {
            let count = runs.iter().map(|r: &Run| r.count).sum();
            // Counted like the positions of the samples: preferably from the header of the fragment, which is
            // the only one we have here.
            let inside = |at: u64, size: usize| {
                let at = usize::try_from(place.checked_add(at)?.checked_sub(start + 8)?).ok()?;
                moof.get(at..at.checked_add(size)?)
            };
            let secrets = guard.secrets(traf, count, &inside);
            let mut first = 0;
            for run in &mut runs {
                (run.secrets, run.first) = (secrets.clone(), first);
                first += run.count;
            }
        }
        last_end = offset;
        parts.push(Part { track: id, runs, end: time, timed: said.is_some() });
    }
    parts
}

fn run(trun: &[u8], place: u64, follows: u64, defaults: Defaults) -> Option<Run> {
    let (version, flags, mut fields) = Fields::full(trun)?;
    let mut count = fields.u32()?;
    let offset = match flags & 1 {
        0 => follows,
        _ => place.saturating_add_signed((fields.u32()? as i32).into()),
    };
    let first_flags = if flags & 4 != 0 { Some(fields.u32()?) } else { None };
    let width = [0x100, 0x200, 0x400, 0x800].iter().filter(|&f| flags & f != 0).count() * 4;
    if width > 0 {
        count = count.min(u32::try_from(fields.0.len() / width).unwrap_or(u32::MAX));
    } else if defaults.size == 0 {
        return None; // Billions of samples without content, for example.
    }
    let data = fields.0[..count as usize * width].to_vec();
    Some(Run { data, width, version, flags, defaults, first_flags, at: 0, count, offset, time: 0, group: 1, secrets: Secrets::default(), first: 0 })
}

/// The index of the fragments in a `sidx`.
pub struct Segments {
    pub track: u32,
    /// The clock the times are counted in.
    pub timescale: u32,
    /// Time and position.
    pub entries: Vec<(u64, u64)>,
    /// When the last one ends.
    pub end: u64,
}

/// `end` is where the box ends.
pub fn segments(sidx: &[u8], end: u64) -> Option<Segments> {
    let (version, _, mut fields) = Fields::full(sidx)?;
    let track = fields.u32()?;
    let timescale = fields.u32().filter(|&t| t > 0)?;
    let mut time = fields.time(version)?;
    let mut offset = end.saturating_add(fields.time(version)?);
    let count = fields.u32()? & 0xffff;
    let mut entries = Vec::new();
    for _ in 0..count {
        let (size, duration) = (fields.u32()? & 0x7fff_ffff, fields.u32()?);
        fields.u32()?;
        entries.push((time, offset));
        time = time.saturating_add(duration.into());
        offset = offset.saturating_add(size.into());
    }
    Some(Segments { track, timescale, entries, end: time })
}

/// Time and position for the key frames in a track, from `mfra`.
pub fn random_access(mfra: &[u8], track: u32) -> Vec<(u64, u64)> {
    let mut entries = Vec::new();
    for (_, tfra) in Boxes(mfra).filter(|b| &b.0 == b"tfra") {
        let Some((version, _, mut fields)) = Fields::full(tfra) else { continue };
        if fields.u32() != Some(track) {
            continue;
        }
        let (Some(widths), Some(count)) = (fields.u32(), fields.u32()) else { continue };
        let rest: u32 = [4, 2, 0].iter().map(|shift| (widths >> shift & 3) + 1).sum();
        for _ in 0..count {
            let entry = (|| Some((fields.time(version)?, fields.time(version)?, fields.take(rest as usize)?)))();
            let Some((time, offset, _)) = entry else { break };
            if entries.last() != Some(&(time, offset)) {
                entries.push((time, offset));
            }
        }
    }
    entries
}
