//! SBR: the high frequencies are created from the low ones, following a description that is
//! much smaller than the audio itself. It is what makes AAC into HE-AAC.
use super::channel::Broken;
use super::huffman::{Bits, Book};
use super::ps::{self, Ps};
use super::qmf::{Analysis, Complex, Synthesis, multiply};
use super::sbr_bands::{Bands, Header};
use super::sbr_tables as tables;
use std::sync::OnceLock;

/// Time steps in a frame, and how many of the next frame's that can be started.
const SLOTS: usize = 32;
const LATE: usize = 8;
/// What is read before time step zero when the high bands are created.
const BEFORE: usize = 2;

pub type Slot = [Complex; 64];
const EMPTY: Slot = [(0.0, 0.0); 64];

struct Books {
    /// Fine and coarse scale, each: time, band, and the same for balance.
    levels: [[Book; 4]; 2],
    noise: [Book; 2],
}

fn books() -> &'static Books {
    static BOOKS: OnceLock<Books> = OnceLock::new();
    BOOKS.get_or_init(|| {
        let four = |b: [&super::huffman::Canonical; 4]| b.map(|b| Book::new(&b.codes()));
        Books {
            levels: [
                four([&tables::TIME_15, &tables::BAND_15, &tables::PAN_TIME_15, &tables::PAN_BAND_15]),
                four([&tables::TIME_30, &tables::BAND_30, &tables::PAN_TIME_30, &tables::PAN_BAND_30]),
            ],
            noise: [Book::new(&tables::NOISE_TIME.codes()), Book::new(&tables::PAN_NOISE_TIME.codes())],
        }
    })
}

/// How a frame is divided in time. The borders are counted in pairs of time steps.
#[derive(Clone, Default)]
struct Grid {
    borders: Vec<usize>,
    /// Fine or coarse bands, for each part.
    fine: Vec<bool>,
    noise_borders: Vec<usize>,
    /// The part where something suddenly happens.
    transient: Option<usize>,
    fixed_single: bool,
}

impl Grid {
    fn read(bits: &mut Bits) -> Result<Self, Broken> {
        let class = bits.take(2);
        let border = |bits: &mut Bits| 2 * bits.take(2) as usize + 2;
        let (mut borders, fine, pointer);
        if class == 0 {
            let count = 1 << bits.take(2);
            if count > 4 {
                return Err(Broken);
            }
            fine = vec![bits.flag(); count];
            borders = (0..=count).map(|l| l * 16 / count).collect();
            pointer = 0;
        } else {
            let start = if class & 2 != 0 { bits.take(2) as usize } else { 0 };
            let stop = 16 + if class & 1 != 0 { bits.take(2) as usize } else { 0 };
            let after_start = if class & 2 != 0 { bits.take(2) } else { 0 };
            let before_stop = if class & 1 != 0 { bits.take(2) } else { 0 };
            borders = vec![start];
            for _ in 0..after_start {
                borders.push(borders[borders.len() - 1] + border(bits));
            }
            let mut late = vec![stop];
            for _ in 0..before_stop {
                late.push(late[late.len() - 1].checked_sub(border(bits)).ok_or(Broken)?);
            }
            borders.extend(late.iter().rev());
            let count = borders.len() - 1;
            // The pointer has room for one step more than the number of parts.
            pointer = bits.take(usize::BITS - count.leading_zeros()) as usize;
            let mut flags: Vec<bool> = (0..count).map(|_| bits.flag()).collect();
            if class == 1 {
                flags.reverse();
            }
            fine = flags;
        }
        let count = fine.len();
        if count > 5 || pointer > count + 1 || borders.windows(2).any(|w| w[0] >= w[1]) {
            return Err(Broken);
        }
        let transient = match (class, pointer) {
            (_, 0) | (2, 1) => None,
            (2, _) => Some(pointer - 1),
            _ => Some(count + 1 - pointer),
        };
        let mut noise_borders = vec![borders[0], borders[count]];
        if count > 1 {
            let middle = match (class, pointer) {
                (0, _) => count / 2,
                (2, 0) => 1,
                (2, 1) => count - 1,
                (2, _) => pointer - 1,
                (_, 0 | 1) => count - 1,
                _ => count + 1 - pointer,
            };
            noise_borders.insert(1, borders[middle]);
        }
        Ok(Self { borders, fine, noise_borders, transient, fixed_single: class == 0 && count == 1 })
    }
}

/// What is sent about a channel in a frame, as integers.
#[derive(Clone, Default)]
struct Sent {
    grid: Grid,
    coarse: bool,
    /// Difference from the previous time instead of from the band below.
    by_time: Vec<bool>,
    noise_by_time: Vec<bool>,
    filter: Vec<usize>,
    levels: Vec<Vec<i32>>,
    noise: Vec<Vec<i32>>,
    tones: Vec<bool>,
}

/// What a channel remembers between the frames.
#[derive(Clone)]
struct Channel {
    analysis: Analysis,
    synthesis: Synthesis,
    low: Vec<Slot>,
    high: Vec<Slot>,
    /// How far into this frame the previous one reached, and its first band.
    reach: usize,
    first: usize,
    last_levels: Vec<i32>,
    last_noise: Vec<i32>,
    filter: Vec<usize>,
    bandwidth: Vec<f32>,
    gains: [[(f32, f32); 64]; 4],
    /// The bands' tones at the end of the previous frame.
    tones: [bool; 64],
    /// The previous frame ended with something sudden.
    late_transient: bool,
    noise_at: usize,
    tone_at: usize,
}

impl Channel {
    fn new(size: usize) -> Self {
        Self {
            analysis: Analysis::new(),
            synthesis: Synthesis::new(size),
            low: vec![EMPTY; SLOTS + LATE],
            high: vec![EMPTY; SLOTS + LATE],
            reach: 0,
            first: 32,
            last_levels: Vec::new(),
            last_noise: Vec::new(),
            filter: Vec::new(),
            bandwidth: Vec::new(),
            gains: [[(0.0, 0.0); 64]; 4],
            tones: [false; 64],
            late_transient: false,
            noise_at: 0,
            tone_at: 3,
        }
    }
}

pub struct Sbr {
    rate: u32,
    header: Option<Header>,
    bands: Option<Bands>,
    fresh: bool,
    channels: Vec<Channel>,
    /// Read but not yet used.
    sent: Option<Vec<Sent>>,
    coupled: bool,
    /// Only for a single channel, when the stream has PS.
    ps: Option<Box<Ps>>,
    right: Option<Synthesis>,
}

/// Partly computed for a time section.
struct Part {
    /// Strength, noise and tone for each band.
    values: [(f32, f32, f32); 64],
    /// Neither smoothing nor noise here.
    sharp: bool,
}

impl Sbr {
    /// `rate` is the output rate, and `size` the number of bands: 64, or 32 if the rate
    /// is not to be doubled.
    pub fn new(rate: u32, channels: usize, size: usize) -> Self {
        Self {
            rate,
            header: None,
            bands: None,
            fresh: true,
            channels: vec![Channel::new(size); channels],
            sent: None,
            coupled: false,
            ps: None,
            right: None,
        }
    }

    /// The part of the frame that belongs to SBR.
    pub fn read(&mut self, data: &[u8], checksum: bool) -> Result<(), Broken> {
        self.sent = None;
        let mut bits = Bits::new(data);
        if checksum {
            bits.skip(10);
        }
        if bits.flag() {
            let header = Header::read(&mut bits);
            if self.bands.is_none() || !self.header.is_some_and(|h| h == header) {
                let same = self.bands.is_some() && self.header.is_some_and(|h| h.same_bands(&header));
                self.header = Some(header);
                self.bands = None;
                self.bands = Some(Bands::new(&header, self.rate)?);
                self.fresh |= !same;
            }
        }
        // Without a header the rest cannot be read. It comes at regular intervals.
        let (Some(header), Some(bands)) = (self.header, &self.bands) else { return Ok(()) };
        if self.fresh {
            for channel in &mut self.channels {
                channel.last_levels = vec![0; 64];
                channel.last_noise = vec![0; 5];
                channel.filter = vec![0; 5];
                channel.bandwidth = vec![0.0; 5];
            }
        }
        let pair = self.channels.len() == 2;
        let mut sent = vec![Sent { coarse: header.coarse, ..Sent::default() }; self.channels.len()];
        if bits.flag() {
            bits.skip(if pair { 8 } else { 4 });
        }
        self.coupled = pair && bits.flag();
        for at in 0..sent.len() {
            sent[at].grid = if at == 1 && self.coupled { sent[0].grid.clone() } else { Grid::read(&mut bits)? };
            sent[at].coarse &= !sent[at].grid.fixed_single;
        }
        for s in &mut sent {
            s.by_time = s.grid.fine.iter().map(|_| bits.flag()).collect();
            s.noise_by_time = s.grid.noise_borders[1..].iter().map(|_| bits.flag()).collect();
        }
        for at in 0..sent.len() {
            sent[at].filter = if at == 1 && self.coupled {
                sent[0].filter.clone()
            } else {
                bands.noise[1..].iter().map(|_| bits.take(2) as usize).collect()
            };
        }
        if self.coupled {
            for (at, s) in sent.iter_mut().enumerate() {
                read_levels(&mut bits, s, bands, &mut self.channels[at].last_levels, at == 1)?;
                read_noise(&mut bits, s, bands, &mut self.channels[at].last_noise, at == 1)?;
            }
        } else {
            for (s, channel) in sent.iter_mut().zip(&mut self.channels) {
                read_levels(&mut bits, s, bands, &mut channel.last_levels, false)?;
            }
            for (s, channel) in sent.iter_mut().zip(&mut self.channels) {
                read_noise(&mut bits, s, bands, &mut channel.last_noise, false)?;
            }
        }
        for s in &mut sent {
            let any = bits.flag();
            s.tones = bands.edges[1][1..].iter().map(|_| any && bits.flag()).collect();
        }
        let mut stereo = Ok(());
        if bits.flag() {
            let mut size = bits.take(4) as usize;
            if size == 15 {
                size += bits.take(8) as usize;
            }
            let part = bits.copy(8 * size);
            let mut part = Bits::new(&part);
            // The only thing sent here is PS, which has number two.
            if !pair && size > 0 && part.take(2) == 2 {
                stereo = self.ps.get_or_insert_with(|| Box::new(Ps::new())).read(&mut part);
            }
        }
        if bits.overrun() {
            return Err(Broken);
        }
        // If only the stereo is broken the rest can be used.
        self.sent = Some(sent);
        stereo
    }

    /// Does the single channel have a description of how it becomes stereo?
    pub fn has_stereo(&self) -> bool {
        self.ps.as_ref().is_some_and(|ps| ps.started())
    }

    /// From the channels' audio to the finished one, at double the rate. A single channel
    /// can become two.
    pub fn run(&mut self, input: &[Vec<f32>], out: &mut [Vec<f32>]) {
        let sent = self.sent.take();
        let widen = out.len() > self.channels.len();
        let levels = sent.as_ref().map(|s| scale(s, self.coupled));
        for (at, channel) in self.channels.iter_mut().enumerate() {
            channel.low.copy_within(SLOTS.., 0);
            channel.high.copy_within(SLOTS.., 0);
            for (slot, samples) in channel.low[LATE..].iter_mut().zip(input[at].chunks_exact(32)) {
                channel.analysis.run(samples, slot);
            }
            let (split, before) = (channel.reach, channel.first);
            match (&sent, &levels, &self.bands, &self.header) {
                (Some(sent), Some(levels), Some(bands), Some(header)) => {
                    generate(channel, &sent[at], bands);
                    adjust(channel, &sent[at], &levels[at], bands, header, self.fresh);
                    channel.first = bands.first();
                    channel.reach = 2 * sent[at].grid.borders[sent[at].grid.fine.len()] - SLOTS;
                }
                _ => {
                    // Nothing to go by: just the low ones, the way they came.
                    channel.high[split..].fill(EMPTY);
                    channel.first = 32;
                    channel.reach = 0;
                    channel.late_transient = false;
                }
            }
            // What lies after the frame only has the low bands so far.
            let mut slots = [EMPTY; SLOTS + ps::AHEAD];
            for (i, slot) in slots.iter_mut().enumerate() {
                if i < SLOTS {
                    *slot = channel.high[i];
                }
                let first = if i < split { before } else { channel.first };
                slot[..first].copy_from_slice(&channel.low[i + BEFORE][..first]);
            }
            let size = out[at].len() / SLOTS;
            if widen {
                let right = self.right.get_or_insert_with(|| channel.synthesis.clone());
                let mut sides = [[EMPTY; SLOTS]; 2];
                let [a, b] = &mut sides;
                match &mut self.ps {
                    Some(ps) if ps.started() => ps.run(&slots, a, b),
                    _ => sides = [slots[..SLOTS].try_into().unwrap(); 2],
                }
                for ((side, bank), out) in sides.iter().zip([&mut channel.synthesis, right]).zip(&mut *out) {
                    side.iter().zip(out.chunks_exact_mut(size)).for_each(|(slot, out)| bank.run(slot, out));
                }
            } else {
                slots.iter().zip(out[at].chunks_exact_mut(size)).for_each(|(slot, out)| channel.synthesis.run(slot, out));
            }
        }
        if sent.is_some() {
            self.fresh = false;
        }
    }
}

fn read_levels(bits: &mut Bits, s: &mut Sent, bands: &Bands, last: &mut [i32], pan: bool) -> Result<(), Broken> {
    let books = &books().levels[usize::from(s.coarse)][if pan { 2 } else { 0 }..];
    let middle = match (s.coarse, pan) {
        (false, false) => 60,
        (true, false) => 31,
        (false, true) => 24,
        (true, true) => 12,
    };
    let step = if pan { 2 } else { 1 };
    let size = 7 - u32::from(s.coarse) - u32::from(pan);
    // The values of the previous time, one for each frequency band so that the division does not matter.
    for (&fine, &by_time) in s.grid.fine.iter().zip(&s.by_time) {
        let edges = &bands.edges[usize::from(fine)];
        let mut row: Vec<i32> = Vec::with_capacity(edges.len() - 1);
        for (k, &edge) in edges[..edges.len() - 1].iter().enumerate() {
            let value = if by_time {
                last[edge - bands.first()] + step * (books[0].read(bits) as i32 - middle)
            } else if k == 0 {
                step * bits.take(size) as i32
            } else {
                row[k - 1] + step * (books[1].read(bits) as i32 - middle)
            };
            if !(0..128).contains(&value) {
                return Err(Broken);
            }
            row.push(value);
        }
        for (k, w) in edges.windows(2).enumerate() {
            last[w[0] - bands.first()..w[1] - bands.first()].fill(row[k]);
        }
        s.levels.push(row);
    }
    Ok(())
}

fn read_noise(bits: &mut Bits, s: &mut Sent, bands: &Bands, last: &mut [i32], pan: bool) -> Result<(), Broken> {
    let (by_time_book, by_band_book) =
        (&books().noise[usize::from(pan)], &books().levels[1][if pan { 3 } else { 1 }]);
    let (middle, step) = if pan { (12, 2) } else { (31, 1) };
    for &by_time in &s.noise_by_time {
        for k in 0..bands.noise.len() - 1 {
            last[k] = if by_time {
                last[k] + step * (by_time_book.read(bits) as i32 - middle)
            } else if k == 0 {
                step * bits.take(5) as i32
            } else {
                last[k - 1] + step * (by_band_book.read(bits) as i32 - middle)
            };
            if !(0..=30).contains(&last[k]) {
                return Err(Broken);
            }
        }
        s.noise.push(last[..bands.noise.len() - 1].to_vec());
    }
    Ok(())
}

/// Strength and noise as real numbers.
struct Levels {
    levels: Vec<Vec<f32>>,
    noise: Vec<Vec<f32>>,
}

fn scale(sent: &[Sent], coupled: bool) -> Vec<Levels> {
    let power = |s: &Sent, value: i32| if s.coarse { value as f32 } else { value as f32 / 2.0 };
    let table = |rows: &[Vec<i32>], f: &dyn Fn(i32) -> f32| -> Vec<Vec<f32>> {
        rows.iter().map(|row| row.iter().map(|&v| f(v)).collect()).collect()
    };
    if !coupled {
        return sent
            .iter()
            .map(|s| Levels {
                // Higher than this just becomes infinite.
                levels: table(&s.levels, &|v| (6.0 + power(s, v)).min(60.0).exp2()),
                noise: table(&s.noise, &|v| (6.0 - v as f32).exp2()),
            })
            .collect();
    }
    let both = |sum: &[Vec<i32>], pan: &[Vec<i32>], sign: f32, f: &dyn Fn(i32, i32) -> (f32, f32)| {
        let pair = |(&s, &p): (&i32, &i32)| {
            let (total, balance) = f(s, p);
            total.min(61.0).exp2() / (1.0 + (sign * balance).exp2())
        };
        sum.iter().zip(pan).map(|(s, p)| s.iter().zip(p).map(pair).collect()).collect()
    };
    let (a, b) = (&sent[0], &sent[1]);
    [1.0, -1.0]
        .map(|sign| Levels {
            levels: both(&a.levels, &b.levels, sign, &|s, p| (7.0 + power(a, s), 12.0 - power(a, p))),
            noise: both(&a.noise, &b.noise, sign, &|s, p| (7.0 - s as f32, 12.0 - p as f32)),
        })
        .into()
}

fn add(a: Complex, b: Complex) -> Complex {
    (a.0 + b.0, a.1 + b.1)
}

fn power(a: Complex) -> f32 {
    a.0 * a.0 + a.1 * a.1
}

/// Predicts a band from its two previous values, to be able to attenuate tones.
/// A pure tone makes the denominator almost zero, so it is computed in double precision.
fn prediction(low: &[Slot], k: usize) -> [Complex; 2] {
    let at = |n: usize| (f64::from(low[n][k].0), f64::from(low[n][k].1));
    // The sums over the frame of the value at time n-i times the one at n-j.
    let sum = |i: usize, j: usize| {
        (0..SLOTS + 6).fold((0.0, 0.0), |s, n| {
            let (a, b) = (at(n + 2 - i), at(n + 2 - j));
            (s.0 + a.0 * b.0 + a.1 * b.1, s.1 + a.1 * b.0 - a.0 * b.1)
        })
    };
    let (p01, p02, p12, p11, p22) = (sum(0, 1), sum(0, 2), sum(1, 2), sum(1, 1).0, sum(2, 2).0);
    let d = p22 * p11 - (p12.0 * p12.0 + p12.1 * p12.1) / (1.0 + 1e-6);
    let a1 = if d == 0.0 {
        (0.0, 0.0)
    } else {
        let x = (p01.0 * p12.0 - p01.1 * p12.1, p01.0 * p12.1 + p01.1 * p12.0);
        ((x.0 - p02.0 * p11) / d, (x.1 - p02.1 * p11) / d)
    };
    let a0 = if p11 == 0.0 {
        (0.0, 0.0)
    } else {
        let x = (a1.0 * p12.0 + a1.1 * p12.1, a1.1 * p12.0 - a1.0 * p12.1);
        (-(p01.0 + x.0) / p11, -(p01.1 + x.1) / p11)
    };
    let small = |a: (f64, f64)| (a.0 as f32, a.1 as f32);
    let (a0, a1) = (small(a0), small(a1));
    if power(a0) >= 16.0 || power(a1) >= 16.0 { [(0.0, 0.0); 2] } else { [a0, a1] }
}

/// Copies low bands up to high ones.
fn generate(channel: &mut Channel, sent: &Sent, bands: &Bands) {
    for (k, &now) in sent.filter.iter().enumerate() {
        let before = std::mem::replace(&mut channel.filter[k], now);
        let target = match (before, now) {
            (1, 0) | (0, 1) => 0.6,
            (_, 0) => 0.0,
            (_, 1) => 0.75,
            (_, 2) => 0.9,
            _ => 0.98,
        };
        let old = channel.bandwidth[k];
        let mixed = if target < old { 0.75 * target + 0.25 * old } else { 0.90625 * target + 0.09375 * old };
        channel.bandwidth[k] = if mixed < 0.015625 { 0.0 } else { mixed.min(0.99609375) };
    }
    let borders = &sent.grid.borders;
    let (start, stop) = (2 * borders[0], 2 * borders[borders.len() - 1]);
    for slot in &mut channel.high[channel.reach..] {
        *slot = EMPTY;
    }
    let mut to = bands.first();
    let mut predictions: [Option<[Complex; 2]>; 32] = [None; 32];
    for patch in &bands.patches {
        for from in patch.from..patch.from + patch.count {
            let g = bands.noise[1..].iter().position(|&edge| to < edge).unwrap_or(0);
            let width = channel.bandwidth[g];
            let low = &channel.low;
            let [a0, a1] = *predictions[from].get_or_insert_with(|| prediction(low, from));
            let (a0, a1) = ((a0.0 * width, a0.1 * width), (a1.0 * width * width, a1.1 * width * width));
            for i in start..stop {
                let mut value = channel.low[i + BEFORE][from];
                if width > 0.0 {
                    value = add(value, multiply(a0, channel.low[i + 1][from]));
                    value = add(value, multiply(a1, channel.low[i][from]));
                }
                channel.high[i][to] = value;
            }
            to += 1;
        }
    }
}

/// Gives the copied bands the right strength, and adds noise and tones.
fn adjust(channel: &mut Channel, sent: &Sent, levels: &Levels, bands: &Bands, header: &Header, fresh: bool) {
    let (first, count) = (bands.first(), bands.count());
    let grid = &sent.grid;
    let borders = &grid.borders;
    let parts = grid.fine.len();
    if fresh {
        channel.noise_at = 0;
    }
    // The tones are in the middle of their bands.
    let mut tones = [false; 64];
    for (w, _) in bands.edges[1].windows(2).zip(&sent.tones).filter(|(_, tone)| **tone) {
        tones[(w[0] + w[1]) / 2 - first] = true;
    }
    let before = channel.tones;
    let was_late = std::mem::replace(&mut channel.late_transient, grid.transient == Some(parts));
    for part in 0..parts {
        let (start, stop) = (2 * borders[part], 2 * borders[part + 1]);
        let started = grid.transient.is_none_or(|t| part >= t);
        let mut now = [false; 64];
        for (m, tone) in now[..count].iter_mut().enumerate() {
            *tone = tones[m] && (started || before[m]);
        }
        let sharp = grid.transient == Some(part) || part == 0 && was_late;
        let noise_part = usize::from(grid.noise_borders.len() > 2 && borders[part] >= grid.noise_borders[1]);
        let noise = &levels.noise[noise_part];
        let edges = &bands.edges[usize::from(grid.fine[part])];

        let spread = 1.0 / (stop - start) as f32;
        let mut energy = [0.0; 64];
        for slot in &channel.high[start..stop] {
            for (e, &value) in energy.iter_mut().zip(&slot[first..first + count]) {
                *e += power(value) * spread;
            }
        }
        // (target, noise, tone in the band) for each frequency band.
        let mut goal = [(0.0f32, 0.0f32, false); 64];
        for (w, &level) in edges.windows(2).zip(&levels.levels[part]) {
            let range = w[0] - first..w[1] - first;
            let tone = now[range.clone()].iter().any(|t| *t);
            if !header.interpolate {
                let mean = energy[range.clone()].iter().sum::<f32>() / range.len() as f32;
                energy[range.clone()].fill(mean);
            }
            for m in range {
                let g = bands.noise[1..].iter().position(|&edge| m + first < edge).unwrap_or(0);
                goal[m] = (level, noise[g], tone);
            }
        }

        let mut out = Part { values: [(0.0, 0.0, 0.0); 64], sharp };
        for w in bands.limiter.windows(2) {
            let range = w[0]..w[1].min(count);
            let (mut wanted, mut have) = (1e-12, 1e-12);
            for m in range.clone() {
                wanted += goal[m].0;
                have += energy[m];
            }
            let most = ((wanted / have).sqrt() * [0.70795, 1.0, 1.41254, 1e10][header.limiter_gain]).min(1e5);
            let mut total = 1e-12;
            for m in range.clone() {
                let (level, noise, tone) = goal[m];
                let share = level / (1.0 + noise);
                let mut added = (share * noise).sqrt();
                let strength = if now[m] { share.sqrt() } else { 0.0 };
                let mut gain = share / (1.0 + energy[m]);
                if tone {
                    gain *= noise;
                } else if sharp {
                    // No noise is added here, so the copy has to give everything.
                    gain *= 1.0 + noise;
                }
                let mut gain = gain.sqrt();
                if gain > most {
                    added *= most / gain;
                    gain = most;
                }
                total += energy[m] * gain * gain + strength * strength;
                if strength == 0.0 && !sharp {
                    total += added * added;
                }
                out.values[m] = (gain, added, strength);
            }
            let boost = (wanted / total).sqrt().min(1.584_893_2);
            for value in &mut out.values[range] {
                *value = (value.0 * boost, value.1 * boost, value.2 * boost);
            }
        }
        if part == 0 && fresh {
            channel.gains = [out.values.map(|v| (v.0, v.1)); 4];
        }
        assemble(channel, &out, header.smooth, start..stop, first, count);
        if part == parts - 1 {
            channel.tones = now;
        }
    }
}

fn assemble(channel: &mut Channel, part: &Part, smooth: bool, slots: std::ops::Range<usize>, first: usize, count: usize) {
    const WEIGHTS: [f32; 5] = [0.03183050093751, 0.11516383427084, 0.21816949906249, 0.30150283239582, 1.0 / 3.0];
    for i in slots {
        channel.tone_at = (channel.tone_at + 1) % 4;
        for (m, &(gain, added, tone)) in part.values[..count].iter().enumerate() {
            let (mut gain, mut added) = (gain, added);
            if smooth && !part.sharp {
                gain *= WEIGHTS[4];
                added *= WEIGHTS[4];
                for (row, weight) in channel.gains.iter().zip(WEIGHTS) {
                    gain += row[m].0 * weight;
                    added += row[m].1 * weight;
                }
            }
            channel.noise_at = (channel.noise_at + 1) % 512;
            let value = &mut channel.high[i][first + m];
            *value = (value.0 * gain, value.1 * gain);
            if tone != 0.0 {
                // The tone rotates a quarter turn per step, in opposite directions in every other band.
                let flip = if (first + m) % 2 == 1 { -tone } else { tone };
                match channel.tone_at {
                    0 => value.0 += tone,
                    1 => value.1 += flip,
                    2 => value.0 -= tone,
                    _ => value.1 -= flip,
                }
            } else if !part.sharp {
                let noise = tables::NOISE[channel.noise_at];
                *value = (value.0 + added * noise.0, value.1 + added * noise.1);
            }
        }
        channel.gains.rotate_left(1);
        channel.gains[3] = part.values.map(|v| (v.0, v.1));
    }
}
