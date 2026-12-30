//! DTS, written from ETSI TS 102 114: the core, and the extensions for more channels,
//! better audio, double the rate and lossless.
mod core;
mod extensions;
mod filter;
mod lossless;
pub(crate) mod split;
pub(crate) mod substream;
mod tables;

use super::aac::Speaker::{self, *};
use super::bits::Bits;
use super::mp2::Format;
use self::core::{BANDS, Bands, Header, Part, Set};
use extensions::WIDE;
use filter::{Bass, Shared, Synthesis};
use split::Splitter;
use std::f32::consts::FRAC_1_SQRT_2;

/// The bands are computed in 24-bit integers.
const SCALE: f32 = 1.0 / (1 << 23) as f32;

const SYNC: u32 = 0x7ffe_8001;
const EXTRA_CENTER: u32 = 0x5a5a_5a5a;
const EXTRA_CHANNELS: u32 = 0x4700_4a03;
const DOUBLE_RATE: u32 = 0x1d95_f262;

/// Annex B. With the sum itself last the answer is zero.
fn crc(data: &[u8]) -> u16 {
    data.iter().fold(0xffff, |crc, &byte| {
        (0..8).fold(crc ^ u16::from(byte) << 8, |crc, _| crc << 1 ^ if crc >> 15 != 0 { 0x1021 } else { 0 })
    })
}

/// The places of the channels are bits in table 6-22. What does not exist in an ordinary
/// speaker layout gets the nearest place.
fn speaker(place: u32) -> Speaker {
    match place {
        0 => FrontCenter,
        1 => FrontLeft,
        2 => FrontRight,
        5 | 16 => Lfe,
        7 => BackLeft,
        8 => BackRight,
        11 | 17 => FrontLeftOfCenter,
        12 | 18 => FrontRightOfCenter,
        3 | 9 | 13 | 20 | 23 | 26 => SideLeft,
        4 | 10 | 15 | 21 | 24 | 27 => SideRight,
        _ => BackCenter,
    }
}

/// The core's channels in the order they are sent, as places (table 5-4).
fn arrangement(code: u32) -> Option<&'static [u32]> {
    Some(match code {
        0 => &[0],
        1..=4 => &[1, 2],
        5 => &[0, 1, 2],
        6 => &[1, 2, 6],
        7 => &[0, 1, 2, 6],
        8 => &[1, 2, 3, 4],
        9 => &[0, 1, 2, 3, 4],
        _ => return None,
    })
}

struct Channel {
    bands: Bands,
    wide: Bands<WIDE>,
    narrow: Synthesis<BANDS>,
    broad: Synthesis<WIDE>,
}

impl Channel {
    fn new() -> Self {
        Self { bands: Bands::new(), wide: Bands::new(), narrow: Synthesis::new(), broad: Synthesis::new() }
    }
}

/// Channels that are coded together: the core, or an extension with more.
struct Group {
    places: Vec<u32>,
    /// Nothing if the group is broken.
    parts: Option<Vec<Part>>,
    /// The strengths in finer steps.
    fine: Vec<bool>,
    /// What is to be added to the bands.
    added: Vec<Vec<[f32; BANDS]>>,
    active: Vec<usize>,
    /// The active bands in X96, if they exist.
    wide: Option<Vec<usize>>,
    mix: Mix,
}

/// How a group is mixed into the earlier ones.
#[derive(Default)]
struct Mix {
    /// The inverse of how much the earlier ones were lowered.
    raise: f32,
    /// Channel in the group, place among the earlier ones and share.
    parts: Vec<(usize, u32, f32)>,
}

/// Audio per place, as 24-bit integers but with decimals.
type Planes = Vec<(u32, Vec<f32>)>;

pub struct Decoder {
    input: Splitter,
    /// Where the latest frame started.
    pub position: u64,
    /// The previous frame had an extension stream.
    extended: bool,
    shared: Shared,
    groups: Vec<Vec<Channel>>,
    bass: Bass,
    noise: u32,
    lossless: lossless::Buffer,
    /// Lossless audio has double the core's rate.
    double: bool,
    feeds: bool,
    /// Rate, samples and channels in the previous frame, for silence when one breaks.
    last: Option<(Format, usize)>,
    speakers: Vec<Speaker>,
    /// Speech is this many decibels below full scale, in the latest frame with a core.
    pub dialogue: Option<u8>,
    pub damaged: u64,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self {
            input: Splitter::default(),
            position: 0,
            extended: false,
            shared: Shared::new(),
            groups: Vec::new(),
            bass: Bass::new(),
            noise: 1,
            lossless: lossless::Buffer::default(),
            double: false,
            feeds: true,
            last: None,
            speakers: Vec::new(),
            dialogue: None,
            damaged: 0,
        }
    }

    pub fn push(&mut self, data: &[u8]) {
        self.input.push(data);
    }

    pub fn speakers(&self) -> &[Speaker] {
        &self.speakers
    }

    pub fn reset(&mut self) {
        self.input.reset();
        self.lossless.clear();
        self.silence();
    }

    fn silence(&mut self) {
        self.groups.clear();
        self.bass = Bass::new();
    }

    /// The next frame, all channels interleaved.
    pub fn next_frame(&mut self, end: bool) -> Option<Result<(Format, Vec<f32>), String>> {
        loop {
            let unit = self.input.next(end)?;
            self.position = unit.position;
            self.extended = !unit.more.is_empty();
            if let Some(done) = self.frame(unit.core, &unit.more) {
                return Some(done);
            }
        }
    }

    /// No answer if the frame has no audio yet.
    fn frame(&mut self, core: Option<(Header, Vec<u8>)>, more: &[u8]) -> Option<Result<(Format, Vec<f32>), String>> {
        let found = if more.is_empty() { None } else { substream::parts(more) };
        let broken = !more.is_empty() && found.is_none();
        let found = found.unwrap_or_default();
        self.feeds = found.speakers.unwrap_or(self.feeds);
        // The core can also be in the extension stream, with another mark.
        let core = core.or_else(|| {
            let data = [&SYNC.to_be_bytes(), found.core?.get(4..)?].concat();
            Some((Header::read(&mut Bits::new(&data))?, data))
        });
        let mut lossless = None;
        if let Some(data) = found.lossless {
            lossless = self.lossless.next(data, found.sync);
        } else if !more.is_empty() || !self.extended {
            self.lossless.clear();
        }
        let lossless = lossless.map(|data| lossless::frame(&data, self.feeds));
        let mut damaged = broken || lossless.as_ref().is_some_and(|l| l.as_ref().is_none_or(|l| l.damaged));
        let lossless = lossless.flatten();
        let mut planes = Vec::new();
        let mut rate = 0;
        if let Some((header, data)) = &core {
            let Some(places) = arrangement(header.arrangement) else {
                self.silence();
                return Some(Err(format!("DTS with channel layout {} is not supported", header.arrangement)));
            };
            if let Some(lossless) = &lossless {
                self.double = lossless.rate == 2 * header.rate;
            } else if found.lossless.is_none() {
                self.double = false;
            }
            rate = header.rate;
            self.dialogue = Some(header.dialogue);
            let length = header.slots * BANDS;
            planes = self.core(header, places, data, &found, lossless.is_some(), &mut damaged).unwrap_or_else(|| {
                damaged = true;
                self.silence();
                let bass = (header.bass > 0).then_some(5);
                let length = if self.double { 2 * length } else { length };
                places.iter().copied().chain(bass).map(|p| (p, vec![0.0; length])).collect()
            });
            rate = rate * planes[0].1.len() as u32 / length as u32;
        }
        if let Some(lossless) = lossless.filter(|l| core.is_none() || l.rate == rate) {
            rate = lossless.rate;
            let (joined, complete) = lossless.join(|place| {
                // Back and side are the same channels in the core.
                let near = |p: u32| planes.iter().find(|c| c.0 == p).map(|c| c.1.clone());
                near(place).or_else(|| match place {
                    9 | 10 => near(place - 6),
                    3 | 4 => near(place + 6),
                    7 | 8 => near(place - 4),
                    _ => None,
                })
            });
            // Without the core, what it lacked is just noise.
            if complete || planes.is_empty() {
                damaged |= !complete;
                planes = joined;
            }
        }
        self.damaged += u64::from(damaged);
        if planes.is_empty() {
            if found.small {
                return Some(Err("DTS Express is not supported".into()));
            }
            let (format, length) = self.last.filter(|_| damaged)?;
            return Some(Ok((format, vec![0.0; length * format.channels])));
        }
        planes.sort_by_key(|p| p.0);
        self.speakers = planes.iter().map(|p| speaker(p.0)).collect();
        let format = Format { rate, channels: planes.len() };
        let length = planes[0].1.len();
        self.last = Some((format, length));
        let pcm = (0..length).flat_map(|i| planes.iter().map(move |p| p.1[i] * SCALE)).collect();
        Some(Ok((format, pcm)))
    }

    fn group(&mut self, number: usize, channels: usize) -> &mut Vec<Channel> {
        while self.groups.len() <= number {
            self.groups.push(Vec::new());
        }
        let group = &mut self.groups[number];
        if group.len() != channels {
            *group = (0..channels).map(|_| Channel::new()).collect();
        }
        group
    }

    /// No answer means that the header is broken. If the subframes break the
    /// rest of the frame is silent.
    fn core(
        &mut self, header: &Header, places: &[u32], data: &[u8], found: &substream::Parts, plain: bool,
        damaged: &mut bool,
    ) -> Option<Planes> {
        let mut bits = Bits::new(data);
        Header::read(&mut bits)?;
        let (subframes, set) = core::set(&mut bits, header)?;
        if set.channels() != places.len() {
            return None;
        }
        let mut bass = core::BassValues { whole: plain, ..Default::default() };
        let mut bands = take(self.group(0, places.len()));
        let parts = core::frame(&mut bits, header, &set, subframes, &mut bands, &mut bass);
        give(&mut self.groups[0], bands);
        let mut groups = vec![Group::new(places.to_vec(), parts, &set)];
        if groups[0].parts.is_none() {
            *damaged = true;
        } else if self.extensions(header, data, bits.at.div_ceil(32) * 4, found, &mut groups).is_none() {
            *damaged = true;
        }
        self.groups.truncate(groups.len());
        if plain {
            // The lossless part adds what was missing in the core as it is,
            // without X96, and itself separates what is mixed together.
            for group in &mut groups {
                group.wide = None;
                group.mix = Mix { raise: 1.0, parts: Vec::new() };
            }
        }

        let double = self.double || groups.iter().any(|g| g.wide.is_some());
        let mut planes = Planes::new();
        for (group, channels) in groups.iter().zip(&mut self.groups) {
            let find = |place: u32| group.places.iter().position(|p| *p == place);
            let front = find(1).zip(find(2)).filter(|_| header.front && planes.is_empty());
            let back = find(3).zip(find(4)).filter(|_| header.back && planes.is_empty());
            let mut out: Planes = group.places.iter().map(|&p| (p, Vec::with_capacity(header.slots * WIDE))).collect();
            for slot in 0..header.slots {
                let mut now: Vec<[f32; BANDS]> = channels.iter().map(|c| *c.bands.slot(slot)).collect();
                if group.parts.is_none() && !planes.is_empty() {
                    now.iter_mut().for_each(|n| n.fill(0.0));
                }
                for (now, added) in now.iter_mut().zip(&group.added) {
                    now.iter_mut().zip(&added[slot]).for_each(|(n, a)| *n += a);
                }
                if !double {
                    apart(&mut now, [front, back]);
                    for ((channel, plane), now) in channels.iter_mut().zip(&mut out).zip(&mut now) {
                        plane.1.extend(channel.narrow.run(&mut self.shared, header.exact, now));
                    }
                    continue;
                }
                let mut all: Vec<[f32; WIDE]> = channels
                    .iter()
                    .map(|c| if group.wide.is_some() { *c.wide.slot(slot) } else { [0.0; WIDE] })
                    .collect();
                for (all, now) in all.iter_mut().zip(&now) {
                    all.iter_mut().zip(now).for_each(|(a, n)| *a += n);
                }
                apart(&mut all, [front, back]);
                for ((channel, plane), all) in channels.iter_mut().zip(&mut out).zip(&mut all) {
                    plane.1.extend(channel.broad.run(&mut self.shared, header.exact, all));
                }
            }
            for (_, plane) in &mut planes {
                plane.iter_mut().for_each(|v| *v *= group.mix.raise);
            }
            for &(channel, place, part) in &group.mix.parts {
                if let Some((_, plane)) = planes.iter_mut().find(|p: &&mut (u32, Vec<f32>)| p.0 == place) {
                    plane.iter_mut().zip(&out[channel].1).for_each(|(v, o)| *v -= part * o);
                }
            }
            planes.append(&mut out);
        }
        if header.bass > 0 {
            let mut plane = Vec::with_capacity(header.slots * BANDS);
            bass.list.resize(header.slots * header.bass / 4, 0.0);
            bass.list.iter().for_each(|&v| self.bass.run(&self.shared, v, 128 / header.bass, plain && header.bass == 2, &mut plane));
            plane.resize(header.slots * BANDS, 0.0);
            // It is in the core, and is lowered like everything else there.
            let raise: f32 = groups.iter().map(|g| g.mix.raise).product();
            plane.iter_mut().for_each(|v| *v *= raise);
            planes.push((5, if double { self.bass.double(&plane) } else { plane }));
        }
        Some(planes)
    }

    /// Everything that makes the core better, in the core's own frame from `from` and in the extension
    /// stream.
    fn extensions(
        &mut self, header: &Header, data: &[u8], from: usize, found: &substream::Parts, groups: &mut Vec<Group>,
    ) -> Option<()> {
        let data = &data[..header.size.min(data.len())];
        let mut center = None;
        let mut inside = None;
        let mut more = found.channels;
        if header.extension.is_some() {
            for at in (from..data.len()).step_by(4) {
                let left = data.len() - at;
                let mut bits = Bits::new(&data[at..]);
                match bits.take(32) {
                    EXTRA_CENTER if [left, left - 1].contains(&(bits.take(10) as usize)) => center = Some(at),
                    DOUBLE_RATE if bits.take(12) as usize + 1 == left => inside = Some(at),
                    EXTRA_CHANNELS if channels_header(&data[at..]).is_some() => more = Some(&data[at..]),
                    _ => {}
                }
            }
        }
        if let Some(at) = center {
            let mut bits = Bits::new(&data[at..]);
            bits.skip(46);
            let channels = bits.take(3) as usize + 1;
            let set = Set::read(&mut bits, channels, groups[0].places.len(), 0).filter(|_| channels == 1)?;
            if header.crc {
                bits.skip(16);
            }
            let mix = Mix { raise: 1.0, parts: vec![(0, 3, FRAC_1_SQRT_2), (0, 4, FRAC_1_SQRT_2)] };
            self.more(&mut bits, header, &set, vec![6], mix, groups);
        }
        if let Some(data) = more {
            let (mut at, mask, core, sizes) = channels_header(data)?;
            for (group, bit) in groups[0].places.iter_mut().zip((0..32).filter(|n| core >> n & 1 != 0 && *n != 5)) {
                *group = bit;
            }
            for size in sizes {
                let data = data.get(at..at + size)?;
                at += size;
                let mut bits = Bits::new(data);
                let head = bits.take(7) as usize + 1;
                let channels = bits.take(3) as usize + 1;
                let places = bits.take(mask.checked_sub(6)?) << 6;
                let places: Vec<u32> = (0..32).filter(|n| places >> n & 1 != 0).collect();
                let mut mix = Mix { raise: 1.0, parts: Vec::new() };
                if bits.flag() {
                    let embedded = bits.flag();
                    // The same table as in XLL, but only every fourth strength.
                    let fine = |code: u32| (code << 2 & 0x100) | (4 * (code & 0x3f)).saturating_sub(3);
                    let raise = lossless::raise(fine(bits.take(6) | 0x40))?;
                    let maps: Vec<u32> = (0..channels).map(|_| bits.take(mask)).collect();
                    for (channel, map) in maps.into_iter().enumerate() {
                        for place in (0..32).filter(|n| map >> n & 1 != 0) {
                            let part = lossless::undo(raise, fine(bits.take(7)))?;
                            mix.parts.push((channel, place, part as f32 / 32768.0));
                        }
                    }
                    mix.raise = raise as f32 / 65536.0;
                    if !embedded {
                        mix = Mix { raise: 1.0, parts: Vec::new() };
                    }
                }
                let before = groups.iter().map(|g| g.places.len()).sum();
                let set = Set::read(&mut bits, channels, before, before).filter(|_| places.len() == channels)?;
                bits.at = 8 * head;
                self.more(&mut bits, header, &set, places, mix, groups);
            }
        }
        if let Some(data) = found.finer {
            self.finer(header, data, groups)?;
        }
        if let Some(data) = inside.map(|at| &data[at..]) {
            let mut bits = Bits::new(data);
            bits.skip(44);
            let revision = bits.take(4);
            self.wide(&mut bits, header, revision, false, groups, 0)?;
        } else if let Some(data) = found.wide {
            let mut bits = Bits::new(data);
            let sync = bits.take(32);
            let head = bits.take(6) as usize + 1;
            if sync != DOUBLE_RATE || crc(data.get(4..head)?) != 0 {
                return None;
            }
            let revision = bits.take(4);
            bits.skip(1);
            let count = bits.take(2) as usize + 1;
            let sizes: Vec<usize> = (0..count).map(|_| bits.take(12) as usize + 1).collect();
            let mut at = head;
            for (number, size) in sizes.into_iter().enumerate().take(groups.len()) {
                let mut bits = Bits::new(data.get(at..at + size)?);
                self.wide(&mut bits, header, revision, true, groups, number)?;
                at += size;
            }
        }
        Some(())
    }

    fn more(&mut self, bits: &mut Bits, header: &Header, set: &Set, places: Vec<u32>, mix: Mix, groups: &mut Vec<Group>) {
        self.group(groups.len(), places.len());
        self.groups.truncate(groups.len() + 1);
        let mut bands: Vec<Bands> = self.groups.iter_mut().flat_map(|g| take(g)).collect();
        let active: Vec<usize> = groups.iter().flat_map(|g| &g.active).chain(&set.active).copied().collect();
        let parts = groups[0].parts.as_deref();
        let parts = parts.and_then(|p| core::extra(bits, header, set, &active, p, &mut bands));
        let mut bands = bands.into_iter();
        self.groups.iter_mut().for_each(|g| give(g, bands.by_ref()));
        let mut group = Group::new(places, parts, set);
        group.mix = mix;
        groups.push(group);
    }

    fn finer(&mut self, header: &Header, data: &[u8], groups: &mut [Group]) -> Option<()> {
        let mut bits = Bits::new(data);
        let sync = bits.take(32);
        let head = bits.take(6) as usize + 1;
        if sync != 0x655e_315e || crc(data.get(4..head)?) != 0 {
            return None;
        }
        let count = bits.take(2) as usize + 1;
        let sizes: Vec<usize> = (0..count).map(|_| bits.take(14) as usize + 1).collect();
        let transients = bits.flag();
        let mut at = head;
        for (size, group) in sizes.into_iter().zip(groups) {
            let channels = bits.take(3) as usize + 1;
            let field = bits.take(2) + 5;
            let active: Vec<usize> = (0..channels).map(|_| bits.take(field) as usize + 1).collect();
            let mut part = Bits::new(data.get(at..at + size)?);
            at += size;
            if channels != group.places.len() || active.iter().any(|&a| a > BANDS) {
                return None;
            }
            let Some(parts) = &group.parts else { continue };
            group.added = vec![vec![[0.0; BANDS]; header.slots]; channels];
            let done = extensions::finer(&mut part, header, &active, &group.fine, transients, parts, &mut group.added);
            if done.is_none() {
                group.added.clear();
                return None;
            }
        }
        Some(())
    }

    fn wide(
        &mut self, bits: &mut Bits, header: &Header, revision: u32, substream: bool, groups: &mut [Group], number: usize,
    ) -> Option<()> {
        let Some(parts) = groups[number].parts.as_ref().filter(|_| revision < 9) else { return Some(()) };
        // All earlier groups have X96 if this one does.
        let before: Vec<usize> = groups[..number].iter().filter_map(|g| g.wide.clone()).flatten().collect();
        let mut channels: Vec<&mut Channel> = self.groups[..=number].iter_mut().flatten().collect();
        if before.len() + groups[number].places.len() != channels.len() {
            return None;
        }
        let mut bands: Vec<Bands<WIDE>> =
            channels.iter_mut().map(|c| std::mem::replace(&mut c.wide, Bands::new())).collect();
        let done = extensions::wide(bits, header, revision, substream, parts, &mut self.noise, &before, &mut bands);
        channels.iter_mut().zip(bands).for_each(|(c, b)| c.wide = b);
        groups[number].wide = Some(done?);
        Some(())
    }
}

impl Group {
    fn new(places: Vec<u32>, parts: Option<Vec<Part>>, set: &Set) -> Self {
        let fine = set.scales.iter().map(|&s| s == 6).collect();
        let active = set.active.clone();
        Self { places, parts, fine, active, added: Vec::new(), wide: None, mix: Mix { raise: 1.0, parts: Vec::new() } }
    }
}

/// From sum and difference to left and right.
fn apart<const N: usize>(bands: &mut [[f32; N]], pairs: [Option<(usize, usize)>; 2]) {
    for (a, b) in pairs.into_iter().flatten() {
        for n in 0..N {
            (bands[a][n], bands[b][n]) = (bands[a][n] + bands[b][n], bands[a][n] - bands[b][n]);
        }
    }
}

fn take(channels: &mut [Channel]) -> Vec<Bands> {
    channels.iter_mut().map(|c| std::mem::replace(&mut c.bands, Bands::new())).collect()
}

fn give(channels: &mut [Channel], bands: impl IntoIterator<Item = Bands>) {
    channels.iter_mut().zip(bands).for_each(|(c, b)| c.bands = b);
}

/// The header for more channels (6.5.2): its length, bits in a mask, the core's places
/// and the size of each group.
fn channels_header(data: &[u8]) -> Option<(usize, u32, u32, Vec<usize>)> {
    let mut bits = Bits::new(data);
    let sync = bits.take(32);
    let head = bits.take(6) as usize + 1;
    if sync != EXTRA_CHANNELS || head < 8 || crc(data.get(4..head)?) != 0 {
        return None;
    }
    bits.skip(1);
    let mask = bits.take(5) + 1;
    let count = bits.take(2) + 1;
    let sizes = (0..count).map(|_| bits.take(14) as usize + 1).collect();
    Some((head, mask, bits.take(mask), sizes))
}
