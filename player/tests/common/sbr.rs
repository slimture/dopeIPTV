//! Writes random but valid SBR, with the same division as the decoder computes.
use crate::made::{Random, Writer, codes};
use dopeplayer::audio::aac::huffman::{Bits, Canonical};
use dopeplayer::audio::aac::sbr_bands::{Bands, Header};
use dopeplayer::audio::aac::sbr_tables as tables;

/// What may be chosen at random.
#[derive(Clone, Copy)]
pub struct Allow {
    pub grids: bool,
    pub tones: bool,
    pub coupled: bool,
    pub filters: bool,
    pub smooth: bool,
    /// Lowest and highest noise; 30 is almost nothing.
    pub noise: (i32, i32),
}

pub const ALL: Allow =
    Allow { grids: true, tones: true, coupled: true, filters: true, smooth: true, noise: (0, 20) };

#[derive(Default, Clone)]
struct Last {
    levels: Vec<i32>,
    noise: Vec<i32>,
}

struct Grid {
    bits: Writer,
    /// Number of finely divided and coarse parts, in order.
    fine: Vec<bool>,
    single: bool,
}

pub struct Source {
    allow: Allow,
    header: Writer,
    coarse: bool,
    bands: Bands,
    last: [Last; 2],
    /// Where the previous frame ended, in pairs of time steps.
    end: [usize; 2],
    fresh: bool,
}

fn put(out: &mut Writer, book: &Canonical, value: i32) {
    let (size, code) = codes(book)[value as usize];
    out.put(code, size);
}

impl Source {
    /// `rate` is the output sample rate.
    pub fn new(random: &mut Random, rate: u32, allow: Allow) -> Self {
        loop {
            let mut header = Writer::default();
            let coarse = random.one_in(2);
            header.put(usize::from(coarse), 1);
            header.put(random.below(16), 4);
            header.put(random.below(16), 4);
            header.put(random.below(3), 3);
            header.put(0, 2);
            let extra = random.below(4);
            header.put(extra, 2);
            if extra & 2 != 0 {
                header.put(random.below(32), 5);
            }
            if extra & 1 != 0 {
                header.put(random.below(32), 5);
                header.put(usize::from(!allow.smooth || random.one_in(2)), 1);
            }
            if let Ok(bands) = Bands::new(&Header::read(&mut Bits::new(&header.bytes())), rate) {
                return Self::with(allow, header, coarse, bands);
            }
        }
    }

    fn with(allow: Allow, header: Writer, coarse: bool, bands: Bands) -> Self {
        let last = Last { levels: vec![0; 64], noise: vec![0; 5] };
        Self { allow, header, coarse, bands, last: [last.clone(), last], end: [16; 2], fresh: true }
    }

    fn grid(&mut self, random: &mut Random, channel: usize) -> Grid {
        let mut bits = Writer::default();
        // A frame must start where the previous one ended.
        let start = self.end[channel] - 16;
        let class = if !self.allow.grids { 0 } else { random.below(2) + if start > 0 { 2 } else { 2 * random.below(2) } };
        bits.put(class, 2);
        if class == 0 {
            let size = if self.allow.grids { random.below(3) } else { 0 };
            bits.put(size, 2);
            let fine = random.one_in(2);
            bits.put(usize::from(fine), 1);
            self.end[channel] = 16;
            return Grid { bits, fine: vec![fine; 1 << size], single: size == 0 };
        }
        let stop = 16 + if class & 1 != 0 { random.below(4) } else { 0 };
        self.end[channel] = stop;
        let (mut left, mut right) = (Vec::new(), Vec::new());
        let mut room = stop - start;
        for (list, there) in [(&mut left, class & 2 != 0), (&mut right, class & 1 != 0)] {
            let count = if there { random.below(3) } else { 0 };
            for _ in 0..count {
                let step = 2 * random.below(4) + 2;
                if step + 2 < room {
                    room -= step;
                    list.push(step);
                }
            }
        }
        if class & 2 != 0 {
            bits.put(start, 2);
        }
        if class & 1 != 0 {
            bits.put(stop - 16, 2);
        }
        if class & 2 != 0 {
            bits.put(left.len(), 2);
        }
        if class & 1 != 0 {
            bits.put(right.len(), 2);
        }
        left.iter().chain(&right).for_each(|step| bits.put(step / 2 - 1, 2));
        let count = left.len() + right.len() + 1;
        let size = usize::BITS - count.leading_zeros();
        bits.put(random.below(count + 1), size);
        let mut fine: Vec<bool> = (0..count).map(|_| random.one_in(2)).collect();
        fine.iter().for_each(|&f| bits.put(usize::from(f), 1));
        if class == 1 {
            fine.reverse();
        }
        Grid { bits, fine, single: false }
    }

    fn levels(&mut self, out: &mut Writer, random: &mut Random, channel: usize, grid: &Grid, flags: &[bool], pan: bool) {
        let coarse = self.coarse && !grid.single;
        let step = if pan { 2 } else { 1 };
        let first = self.bands.first();
        let (by_time, by_band, middle) = match (coarse, pan) {
            (false, false) => (&tables::TIME_15, &tables::BAND_15, 60),
            (false, true) => (&tables::PAN_TIME_15, &tables::PAN_BAND_15, 24),
            (true, false) => (&tables::TIME_30, &tables::BAND_30, 31),
            (true, true) => (&tables::PAN_TIME_30, &tables::PAN_BAND_30, 12),
        };
        let size = 7 - u32::from(coarse) - u32::from(pan);
        // Between about -40 and 0 dB, and the balance over its whole range.
        let (low, high) = match (coarse, pan) {
            (false, false) => (0, 44),
            (true, false) => (0, 22),
            (false, true) => (0, 48),
            (true, true) => (0, 24),
        };
        let last = &mut self.last[channel].levels;
        for (&fine, &time) in grid.fine.iter().zip(flags) {
            let edges = &self.bands.edges[usize::from(fine)];
            let mut below = 0;
            for (k, w) in edges.windows(2).enumerate() {
                let from = if time { last[w[0] - first] } else { below };
                let mut value = (low + random.below((high - low) as usize + 1) as i32) / step * step;
                if !time && k == 0 {
                    out.put((value / step) as usize, size);
                } else {
                    let change = ((value - from) / step).clamp(-middle, middle);
                    value = from + change * step;
                    put(out, if time { by_time } else { by_band }, change + middle);
                }
                below = value;
                last[w[0] - first..w[1] - first].fill(value);
            }
        }
    }

    fn noise(&mut self, out: &mut Writer, random: &mut Random, channel: usize, flags: &[bool], pan: bool) {
        let (by_time, by_band, middle, step) = if pan {
            (&tables::PAN_NOISE_TIME, &tables::PAN_BAND_30, 12, 2)
        } else {
            (&tables::NOISE_TIME, &tables::BAND_30, 31, 1)
        };
        let (low, high) = if pan { (0, 24) } else { self.allow.noise };
        let last = &mut self.last[channel].noise;
        for &time in flags {
            for k in 0..self.bands.noise.len() - 1 {
                let mut value = (low + random.below((high - low) as usize + 1) as i32) / step * step;
                if !time && k == 0 {
                    out.put((value / step) as usize, 5);
                } else {
                    let from = if time { last[k] } else { last[k - 1] };
                    let change = ((value - from) / step).clamp(-middle, middle);
                    value = from + change * step;
                    put(out, if time { by_time } else { by_band }, change + middle);
                }
                last[k] = value;
            }
        }
    }

    /// A frame for one or two channels. `extra` is put in the extension.
    pub fn frame(&mut self, random: &mut Random, channels: usize, extra: Option<&Writer>) -> Writer {
        loop {
            // What does not fit in a fill element has to be redone.
            let before = (self.last.clone(), self.end, self.fresh);
            let frame = self.try_frame(random, channels, extra);
            if frame.len() + 4 <= 269 * 8 {
                return frame;
            }
            (self.last, self.end, self.fresh) = before;
        }
    }

    fn try_frame(&mut self, random: &mut Random, channels: usize, extra: Option<&Writer>) -> Writer {
        let mut out = Writer::default();
        let header = self.fresh || random.one_in(8);
        out.put(usize::from(header), 1);
        if header {
            out.add(&self.header);
        }
        out.put(0, 1);
        // Coupled channels share the division, so they must start at the same place.
        let coupled = channels == 2 && self.allow.coupled && self.end[0] == self.end[1] && random.one_in(2);
        if channels == 2 {
            out.put(usize::from(coupled), 1);
        }
        let mut grids = vec![self.grid(random, 0)];
        if channels == 2 && !coupled {
            grids.push(self.grid(random, 1));
        }
        self.end[1] = if channels == 2 && !coupled { self.end[1] } else { self.end[0] };
        grids.iter().for_each(|g| out.add(&g.bits));
        if coupled {
            grids.push(Grid { bits: Writer::default(), fine: grids[0].fine.clone(), single: grids[0].single });
        }
        let mut flags = Vec::new();
        for grid in &grids {
            let noise = if grid.fine.len() > 1 { 2 } else { 1 };
            // The first frame has nothing before it.
            let row: Vec<bool> = (0..grid.fine.len() + noise).map(|_| !self.fresh && random.one_in(2)).collect();
            row.iter().for_each(|&f| out.put(usize::from(f), 1));
            flags.push(row);
        }
        for _ in 0..if coupled { 1 } else { channels } {
            for _ in 1..self.bands.noise.len() {
                out.put(if self.allow.filters { random.below(4) } else { 0 }, 2);
            }
        }
        for step in 0..2 {
            for channel in 0..channels {
                let grid = &grids[channel];
                let (levels, noise) = flags[channel].split_at(grid.fine.len());
                let pan = coupled && channel == 1;
                if coupled && step == 0 || !coupled && step == 0 {
                    self.levels(&mut out, random, channel, grid, levels, pan);
                }
                if coupled && step == 0 || !coupled && step == 1 {
                    self.noise(&mut out, random, channel, noise, pan);
                }
            }
        }
        for _ in 0..channels {
            let tones = self.allow.tones && random.one_in(3);
            out.put(usize::from(tones), 1);
            if tones {
                (1..self.bands.edges[1].len()).for_each(|_| out.put(usize::from(random.one_in(4)), 1));
            }
        }
        out.put(usize::from(extra.is_some()), 1);
        if let Some(extra) = extra {
            let size = extra.len().div_ceil(8);
            out.put(size.min(15), 4);
            if size >= 15 {
                out.put(size - 15, 8);
            }
            let mut extra = extra.clone();
            extra.align();
            out.add(&extra);
        }
        self.fresh = false;
        out
    }
}

/// Puts SBR as a fill element after an element.
pub fn fill(payload: &Writer) -> Writer {
    let mut body = Writer::default();
    body.put(13, 4);
    body.add(payload);
    body.align();
    let size = body.len() / 8;
    let mut out = Writer::default();
    out.put(6, 3);
    out.put(size.min(15), 4);
    if size >= 15 {
        out.put(size - 14, 8);
    }
    out.add(&body);
    out
}
