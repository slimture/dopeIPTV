//! Encodes to AAC-LC (ISO 14496-3), in mono and stereo.
//!
//! Each frame of 1024 samples becomes a spectrum. `hearing` says how much noise each
//! band tolerates, and `levels` rounds so that what is heard and the bits together
//! cost the least. The price of a bit is almost the same all the time, so that difficult
//! passages get more. What easy passages did not use is saved for them, within what
//! a decoder must have room for.
mod attack;
mod hearing;
mod levels;
mod tns;
mod writer;

use super::channel::{Info, MAX_BANDS};
use super::filterbank::{Analysis, Sequence};
use super::tables;
use attack::{Watch, groups};
use hearing::{Ear, Limits};
use levels::{Cell, Channel, used};
use tns::Filter;
use writer::Writer;

const FRAME: usize = super::FRAME_SAMPLES;
/// The window that is best at keeping tones apart (Kaiser-Bessel).
const SHAPE: usize = 1;
/// A decoder must have room for this many bits per channel.
const ROOM: usize = 6144;
/// The noise may be this much stronger than in the previous frame, and in the previous short window.
const GROWTH: f32 = 2.0;
const GROWTH_SHORT: f32 = 4.0;
/// The price follows the bit rate this fast, and depends this much on what is saved.
const FOLLOW: f32 = 0.03;
const PULL: f32 = 1.2;
const WASTE: f32 = 0.2;
/// A lower price than this gives nothing that is heard, and a higher one nothing worth listening to.
const PRICES: std::ops::RangeInclusive<f32> = -6.0..=7.0;

pub struct Encoder {
    index: usize,
    rate: u32,
    /// Bits per frame on average, and how many are saved.
    mean: f32,
    saved: f32,
    /// The logarithm of the price of a bit.
    price: f32,
    /// Bands that are written, in long and short windows.
    bands: [usize; 2],
    ears: [Ear; 2],
    analysis: Analysis,
    /// One channel at a time: the frame before, this one and the next.
    pcm: Vec<Vec<f32>>,
    watches: Vec<Watch>,
    /// Attacks in both halves of the three frames.
    attacks: [[bool; 2]; 3],
    sequence: Sequence,
    /// What each channel tolerated in the previous frame, if it had a long window.
    before: Vec<Option<Limits>>,
    fed: u64,
    made: u64,
}

/// The audio must be this uneven in time for the noise to be shaped, and it may
/// cost this much, in half bits per value.
const UNEVEN: f32 = 1.5;
const DEAR: f32 = 1.0;

/// One channel's spectrum: the cosine part that is written, the sine part, and what each window
/// tolerates.
struct Wave {
    cos: Vec<f32>,
    sin: Vec<f32>,
    limits: Vec<Limits>,
    /// How uneven the audio is in time. One is completely even.
    uneven: f32,
}

/// The highest tone that is worth its bits, at this many bits per second per channel.
fn bandwidth(bitrate: u32) -> f32 {
    const STEPS: [(f32, f32); 6] = [(16e3, 6e3), (32e3, 11e3), (48e3, 15e3), (64e3, 17e3), (80e3, 19e3), (96e3, 20e3)];
    let rate = bitrate as f32;
    let after = STEPS.iter().position(|s| rate < s.0).unwrap_or(STEPS.len());
    match (after.checked_sub(1).map(|n| STEPS[n]), STEPS.get(after)) {
        (Some(a), Some(b)) => a.1 + (b.1 - a.1) * (rate - a.0) / (b.0 - a.0),
        (None, Some(b)) => b.1,
        (Some(a), None) => a.1,
        _ => 20e3,
    }
}

impl Encoder {
    /// This many samples of silence come out before the audio.
    pub const DELAY: usize = FRAME;

    /// `bitrate` in bits per second. Takes the rates that AAC has, and one or two channels.
    pub fn new(rate: u32, channels: usize, bitrate: u32) -> Option<Self> {
        let index = tables::RATES[..12].iter().position(|&r| r == rate).filter(|_| (1..=2).contains(&channels))?;
        let mean = (bitrate as f32 * FRAME as f32 / rate as f32).clamp(200.0, (ROOM * channels) as f32 * 0.9);
        let top = bandwidth((mean * rate as f32 / FRAME as f32) as u32 / channels as u32) / (rate as f32 / 2.0);
        let kinds = [false, true].map(|short| tables::bands(index, short).0);
        let bands = kinds.map(|offsets| {
            let edge = top * f32::from(offsets[offsets.len() - 1]);
            offsets[1..].iter().position(|&o| f32::from(o) >= edge).map_or(offsets.len() - 1, |b| b + 1)
        });
        Some(Self {
            index, rate, mean, saved: (ROOM * channels) as f32 / 2.0, price: -1.5, bands, ears: kinds.map(|offsets| Ear::new(rate, offsets)),
            analysis: Analysis::new(), pcm: vec![vec![0.0; FRAME]; channels], watches: vec![Watch::default(); channels],
            attacks: Default::default(), sequence: Sequence::Long, before: vec![None; channels], fed: 0, made: 0,
        })
    }

    /// AudioSpecificConfig, which MP4 and MKV want.
    pub fn config(&self) -> [u8; 2] {
        [2 << 3 | (self.index >> 1) as u8, (self.index as u8) << 7 | (self.pcm.len() as u8) << 3]
    }

    /// The header before a frame in ADTS.
    pub fn header(&self, frame: &[u8]) -> [u8; 7] {
        let (size, channels) = (frame.len() + 7, self.pcm.len() as u8);
        [0xff, 0xf1, 1 << 6 | (self.index as u8) << 2, channels << 6 | (size >> 11) as u8 & 3, (size >> 3) as u8, (size << 5) as u8 | 0x1f, 0xfc]
    }

    /// The audio, with the channels interleaved.
    pub fn push(&mut self, pcm: &[f32]) {
        let channels = self.pcm.len();
        for (n, channel) in self.pcm.iter_mut().enumerate() {
            channel.extend(pcm.iter().skip(n).step_by(channels).map(|x| if x.is_finite() { x.clamp(-8.0, 8.0) } else { 0.0 }));
        }
        self.fed += (pcm.len() / channels) as u64;
    }

    /// The next frame without a header. The first one is there for the second, see `DELAY`. `end` when
    /// nothing more is coming.
    pub fn next_frame(&mut self, end: bool) -> Option<Vec<u8>> {
        if self.pcm[0].len() < 3 * FRAME {
            if !end || self.fed == 0 || self.made > self.fed.div_ceil(FRAME as u64) {
                return None;
            }
            self.pcm.iter_mut().for_each(|c| c.resize(3 * FRAME, 0.0));
        }
        if self.made == 0 {
            self.look(FRAME);
        }
        self.look(2 * FRAME);
        let frame = self.frame();
        self.pcm.iter_mut().for_each(|c| drop(c.drain(..FRAME)));
        self.made += 1;
        Some(frame)
    }

    fn look(&mut self, from: usize) {
        let mut found = [false; 2];
        for (watch, pcm) in self.watches.iter_mut().zip(&self.pcm) {
            let one = watch.look(&pcm[from..from + FRAME]);
            found = [found[0] | one[0], found[1] | one[1]];
        }
        self.attacks = [self.attacks[1], self.attacks[2], found];
    }

    fn frame(&mut self) -> Vec<u8> {
        // An attack late in a frame is in the next frame's short windows.
        let [before, now, next] = self.attacks;
        self.sequence = attack::next(self.sequence, before[1] || now[0], now[1] || next[0]);
        let (sequence, short) = (self.sequence, self.sequence == Sequence::Short);
        let (offsets, tns_bands) = tables::bands(self.index, short);
        let mut info = Info { sequence, shape: SHAPE, bands: self.bands[usize::from(short)], groups: vec![(0, 1)], offsets, tns_bands };
        let mut waves: Vec<Wave> = (0..self.pcm.len()).map(|c| self.wave(c)).collect();
        if short {
            let energies = (0..8).map(|w| waves.iter().flat_map(|c| &c.limits[w].energy[..info.bands]).copied().collect()).collect::<Vec<Vec<f32>>>();
            info.groups = groups(&energies);
        }
        let shared = self.shared(&waves);
        let filters: Vec<Option<Filter>> = waves.iter_mut().map(|wave| {
            if short || wave.uneven < UNEVEN {
                return None;
            }
            let most = tns_bands.min(info.bands);
            let filter = Filter::find(&wave.cos, offsets, self.rate, most)?;
            let mut left = wave.cos.clone();
            filter.run(&mut left);
            // The noise grows when the filter is removed. The spectrum must have shrunk just as much from it.
            let (mut dear, mut count) = (0.0, 0.0);
            for b in 0..most {
                let range = usize::from(offsets[b])..usize::from(offsets[b + 1]);
                let size = range.len() as f32;
                let energy = |x: &[f32]| x.iter().map(|x| x * x).sum::<f32>() + 1.0;
                if range.start >= filter.from && wave.limits[0].energy[b] > wave.limits[0].noise[b] {
                    dear += size * (filter.gain * energy(&left[range.clone()]) / energy(&wave.cos[range])).log2();
                    count += size;
                }
            }
            if dear > DEAR * count {
                return None;
            }
            wave.cos = left;
            Some(filter)
        }).collect();
        self.write(&mut info, &waves, shared.as_ref(), &filters)
    }

    /// The spectrum, and what is heard in it.
    fn wave(&mut self, channel: usize) -> Wave {
        let [mut cos, mut sin] = [vec![0.0; FRAME], vec![0.0; FRAME]];
        let pcm = &self.pcm[channel][..2 * FRAME];
        self.analysis.run(pcm, self.sequence, [SHAPE; 2], false, &mut cos);
        self.analysis.run(pcm, self.sequence, [SHAPE; 2], true, &mut sin);
        sin.iter_mut().skip(1).step_by(2).for_each(|s| *s = -*s);
        let mut wave = Wave { cos, sin, limits: Vec::new(), uneven: attack::uneven(pcm) };
        self.listen(&mut wave);
        // What was silent just now must not be heard before the strong part.
        let ear = self.ear();
        let hold = |limits: &mut Limits, before: &Limits, growth: f32| {
            for b in 0..MAX_BANDS {
                limits.noise[b] = limits.noise[b].min(growth * before.noise[b]).max(ear.floor(b));
            }
        };
        if self.sequence == Sequence::Short {
            for w in 1..8 {
                let before = wave.limits[w - 1].clone();
                hold(&mut wave.limits[w], &before, GROWTH_SHORT);
            }
            self.before[channel] = None;
        } else {
            let own = wave.limits[0].clone();
            if let Some(before) = &self.before[channel] {
                hold(&mut wave.limits[0], before, GROWTH);
            }
            self.before[channel] = Some(own);
        }
        wave
    }

    fn ear(&self) -> &Ear {
        &self.ears[usize::from(self.sequence == Sequence::Short)]
    }

    fn listen(&self, wave: &mut Wave) {
        let size = if self.sequence == Sequence::Short { 128 } else { FRAME };
        let power: Vec<f32> = wave.cos.iter().zip(&wave.sin).map(|(c, s)| (c * c + s * s) / 2.0).collect();
        wave.limits = power.chunks_exact(size).map(|p| self.ear().listen(p)).collect();
    }

    /// What the middle and the difference between the channels tolerate.
    fn shared(&self, waves: &[Wave]) -> Option<[Vec<Limits>; 2]> {
        let [left, right] = waves else { return None };
        let mut both = [1.0, -1.0].map(|sign| {
            let mix = |a: &[f32], b: &[f32]| a.iter().zip(b).map(|(a, b)| (a + sign * b) / 2.0).collect();
            let mut wave = Wave { cos: mix(&left.cos, &right.cos), sin: mix(&left.sin, &right.sin), limits: Vec::new(), uneven: 1.0 };
            self.listen(&mut wave);
            wave.limits
        });
        let [middle, side] = &mut both;
        for (w, (m, s)) in middle.iter_mut().zip(side).enumerate() {
            self.ear().share([&left.limits[w], &right.limits[w]], [m, s]);
        }
        Some(both)
    }

    /// Puts it together into channels to write, and writes them.
    fn write(&mut self, info: &mut Info, waves: &[Wave], shared: Option<&[Vec<Limits>; 2]>, filters: &[Option<Filter>]) -> Vec<u8> {
        let bits = |limits: &[Limits], b: usize| limits.iter().map(|l| (l.energy[b] / l.noise[b]).max(1.0).log2()).sum::<f32>();
        // Mid and side in the bands where that takes fewer bits.
        let marks: Vec<bool> = info.cells().map(|(g, b)| {
            let (Some([middle, side]), [left, right]) = (shared, waves) else { return false };
            let (first, count) = info.groups[g];
            let range = first..first + count;
            bits(&middle[range.clone()], b) + bits(&side[range.clone()], b) < bits(&left.limits[range.clone()], b) + bits(&right.limits[range], b)
        }).collect();
        // The filter removes part of the strength, and an equally large part of the allowed noise.
        let scale = |c: usize, b: usize| {
            let Some(filter) = &filters[c] else { return 1.0 };
            let (range, wave) = (usize::from(info.offsets[b])..usize::from(info.offsets[b + 1]), &waves[c]);
            let left: f32 = wave.cos[range].iter().map(|x| x * x).sum();
            (left / wave.limits[0].energy[b].max(1.0)).min(1.0 / filter.gain)
        };
        let mut channels: Vec<Channel> = (0..waves.len()).map(|c| {
            let mut spectrum = Vec::with_capacity(FRAME);
            let cells = info.cells().zip(&marks).map(|((g, b), &mark)| {
                let from = spectrum.len();
                for range in info.ranges(g, b) {
                    if mark {
                        let sign = if c == 0 { 1.0 } else { -1.0 };
                        spectrum.extend(waves[0].cos[range.clone()].iter().zip(&waves[1].cos[range]).map(|(l, r)| (l + sign * r) / 2.0));
                    } else {
                        spectrum.extend(&waves[c].cos[range]);
                    }
                }
                let (first, count) = info.groups[g];
                let limits = shared.filter(|_| mark).map_or(&waves[c].limits, |s| &s[c]);
                let least = limits[first..first + count].iter().map(|l| l.noise[b]).fold(f32::MAX, f32::min);
                let scale = if mark { scale(0, b).min(scale(1, b)) } else { scale(c, b) };
                Cell { from, to: spectrum.len(), limit: least * count as f32 * scale }
            }).collect();
            Channel::new(spectrum, cells, info.bands, info.sequence == Sequence::Short)
        }).collect();
        let around = 60 + marks.len() + filters.iter().flatten().map(Filter::bits).sum::<usize>();
        let choices = self.spend(&mut channels, around);

        let row = info.bands;
        info.bands = choices.iter().map(|c| used(&c.bands, row)).max().unwrap_or(0);
        let mut out = Writer::default();
        let pair = channels.len() == 2;
        out.put(u32::from(pair) << 4, 7);
        if pair {
            out.put(1, 1);
            window(info, &mut out);
            let marks: Vec<bool> = marks.chunks(row).flat_map(|m| &m[..info.bands]).copied().collect();
            match marks.iter().filter(|m| **m).count() {
                0 => out.put(0, 2),
                all if all == marks.len() => out.put(2, 2),
                _ => {
                    out.put(1, 2);
                    marks.iter().for_each(|&m| out.put(m.into(), 1));
                }
            }
        }
        for ((channel, choice), filter) in channels.iter().zip(&choices).zip(filters) {
            out.put(choice.gain() as u32, 8);
            if !pair {
                window(info, &mut out);
            }
            channel.write(choice, info.bands, &mut out, |out| {
                out.put(0, 1); // No separate peaks.
                out.put(filter.is_some().into(), 1);
                filter.iter().for_each(|f| f.write(out));
                out.put(0, 1);
            });
        }
        out.put(7, 3);
        out.finish()
    }

    /// Chooses the price of a bit, so that the frame fits and the bit rate is kept.
    fn spend(&mut self, channels: &mut [Channel], around: usize) -> Vec<levels::Choice> {
        let most = (self.mean + self.saved).min((ROOM * channels.len()) as f32);
        let room = (ROOM * channels.len()) as f32 - self.mean;
        let mut run = |price: f32| {
            let choices: Vec<_> = channels.iter_mut().map(|c| c.choose(price.exp())).collect();
            let bits = (around + choices.iter().map(|c| c.bits).sum::<usize>()) as f32;
            (choices, bits)
        };
        let price = (self.price + PULL * (0.5 - self.saved / room)).clamp(*PRICES.start(), *PRICES.end());
        let (mut choices, mut bits) = run(price);
        if bits > most {
            let (mut low, mut high) = (price, *PRICES.end() + 6.0);
            (choices, bits) = run(high);
            while high - low > 0.1 {
                let middle = if high > low + 2.0 { low + 1.0 } else { (low + high) / 2.0 };
                let new = run(middle);
                if new.1 > most {
                    low = middle;
                } else {
                    (choices, bits, high) = (new.0, new.1, middle);
                }
            }
            self.price += (high - price) / 4.0;
        }
        // What there is no room to save is lost, so then the price is too high.
        let lost = (self.saved + self.mean - bits - room).max(0.0);
        self.price = (self.price + FOLLOW * (bits / self.mean - 1.0) - WASTE * lost / self.mean).clamp(*PRICES.start(), *PRICES.end());
        self.saved = (self.saved + self.mean - bits).clamp(0.0, room);
        choices
    }
}

fn window(info: &Info, out: &mut Writer) {
    out.put(info.sequence as u32, 3);
    out.put(info.shape as u32, 1);
    if info.sequence != Sequence::Short {
        return out.put((info.bands as u32) << 1, 7);
    }
    out.put(info.bands as u32, 4);
    // A one for each window that belongs to the same group as the previous one.
    out.put((1..8).fold(0, |all, w| all << 1 | u32::from(info.groups.iter().all(|g| g.0 != w))), 7);
}
