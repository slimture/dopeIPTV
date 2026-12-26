//! Kodar till AAC-LC (ISO 14496-3), i mono och stereo.
//!
//! Varje ram om 1024 prov blir ett spektrum. `hearing` säger hur mycket brus varje
//! band tål, och `levels` avrundar så att det som hörs och bitarna tillsammans
//! kostar minst. Priset på en bit är nästan detsamma hela tiden, så att svåra
//! ställen får mer. Det som lätta ställen inte använde sparas till dem, inom det
//! som en avkodare måste ha plats för.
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
/// Fönstret som är bäst på att hålla isär toner (Kaiser-Bessel).
const SHAPE: usize = 1;
/// Så många bitar per kanal måste en avkodare ha plats för.
const ROOM: usize = 6144;
/// Så mycket starkare får bruset vara än i förra ramen, och i förra korta fönstret.
const GROWTH: f32 = 2.0;
const GROWTH_SHORT: f32 = 4.0;
/// Så snabbt följer priset takten, och hur mycket det beror på vad som är sparat.
const FOLLOW: f32 = 0.03;
const PULL: f32 = 1.2;
const WASTE: f32 = 0.2;
/// Lägre pris än så ger inget som hörs, och högre inget som går att lyssna på.
const PRICES: std::ops::RangeInclusive<f32> = -6.0..=7.0;

pub struct Encoder {
    index: usize,
    rate: u32,
    /// Bitar per ram i genomsnitt, och så många som är sparade.
    mean: f32,
    saved: f32,
    /// Logaritmen av priset på en bit.
    price: f32,
    /// Band som skrivs, i långa och korta fönster.
    bands: [usize; 2],
    ears: [Ear; 2],
    analysis: Analysis,
    /// En kanal i taget: ramen före, den här och nästa.
    pcm: Vec<Vec<f32>>,
    watches: Vec<Watch>,
    /// Slag i de tre ramarnas båda halvor.
    attacks: [[bool; 2]; 3],
    sequence: Sequence,
    /// Vad varje kanal tålde i förra ramen, om den hade ett långt fönster.
    before: Vec<Option<Limits>>,
    fed: u64,
    made: u64,
}

/// Så ojämnt i tiden ska ljudet vara för att bruset ska formas, och så mycket får
/// det kosta, i halva bitar per värde.
const UNEVEN: f32 = 1.5;
const DEAR: f32 = 1.0;

/// En kanals spektrum: cosinusdelen som skrivs, sinusdelen, och vad varje fönster tål.
struct Wave {
    cos: Vec<f32>,
    sin: Vec<f32>,
    limits: Vec<Limits>,
    /// Hur ojämnt ljudet är i tiden. Ett är helt jämnt.
    uneven: f32,
}

/// Högsta tonen som är värd sina bitar, vid så många bitar i sekunden per kanal.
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
    /// Så många prov tystnad kommer ut före ljudet.
    pub const DELAY: usize = FRAME;

    /// `bitrate` i bitar per sekund. Tar de takter som AAC har, och en eller två kanaler.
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

    /// AudioSpecificConfig, som MP4 och MKV vill ha.
    pub fn config(&self) -> [u8; 2] {
        [2 << 3 | (self.index >> 1) as u8, (self.index as u8) << 7 | (self.pcm.len() as u8) << 3]
    }

    /// Huvudet före en ram i ADTS.
    pub fn header(&self, frame: &[u8]) -> [u8; 7] {
        let (size, channels) = (frame.len() + 7, self.pcm.len() as u8);
        [0xff, 0xf1, 1 << 6 | (self.index as u8) << 2, channels << 6 | (size >> 11) as u8 & 3, (size >> 3) as u8, (size << 5) as u8 | 0x1f, 0xfc]
    }

    /// Ljudet, med kanalerna varvade.
    pub fn push(&mut self, pcm: &[f32]) {
        let channels = self.pcm.len();
        for (n, channel) in self.pcm.iter_mut().enumerate() {
            channel.extend(pcm.iter().skip(n).step_by(channels).map(|x| if x.is_finite() { x.clamp(-8.0, 8.0) } else { 0.0 }));
        }
        self.fed += (pcm.len() / channels) as u64;
    }

    /// Nästa ram utan huvud. Den första är till för den andra, se `DELAY`. `end` när
    /// inget mer kommer.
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
        // Ett slag sent i en ram ligger i nästa rams korta fönster.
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
            // Bruset växer när filtret tas bort. Det ska spektrum ha krympt lika mycket av.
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

    /// Spektrum, och vad som hörs i det.
    fn wave(&mut self, channel: usize) -> Wave {
        let [mut cos, mut sin] = [vec![0.0; FRAME], vec![0.0; FRAME]];
        let pcm = &self.pcm[channel][..2 * FRAME];
        self.analysis.run(pcm, self.sequence, [SHAPE; 2], false, &mut cos);
        self.analysis.run(pcm, self.sequence, [SHAPE; 2], true, &mut sin);
        sin.iter_mut().skip(1).step_by(2).for_each(|s| *s = -*s);
        let mut wave = Wave { cos, sin, limits: Vec::new(), uneven: attack::uneven(pcm) };
        self.listen(&mut wave);
        // Det som var tyst nyss får inte höras före det starka.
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

    /// Vad mitten och skillnaden mellan kanalerna tål.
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

    /// Lägger ihop det till kanaler att skriva, och skriver dem.
    fn write(&mut self, info: &mut Info, waves: &[Wave], shared: Option<&[Vec<Limits>; 2]>, filters: &[Option<Filter>]) -> Vec<u8> {
        let bits = |limits: &[Limits], b: usize| limits.iter().map(|l| (l.energy[b] / l.noise[b]).max(1.0).log2()).sum::<f32>();
        // Mitt och sida i de band där det tar färre bitar.
        let marks: Vec<bool> = info.cells().map(|(g, b)| {
            let (Some([middle, side]), [left, right]) = (shared, waves) else { return false };
            let (first, count) = info.groups[g];
            let range = first..first + count;
            bits(&middle[range.clone()], b) + bits(&side[range.clone()], b) < bits(&left.limits[range.clone()], b) + bits(&right.limits[range], b)
        }).collect();
        // Filtret tar bort en del av styrkan, och lika stor del av det tillåtna bruset.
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
                out.put(0, 1); // Inga toppar för sig.
                out.put(filter.is_some().into(), 1);
                filter.iter().for_each(|f| f.write(out));
                out.put(0, 1);
            });
        }
        out.put(7, 3);
        out.finish()
    }

    /// Väljer priset på en bit, så att ramen får plats och takten hålls.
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
        // Det som inte får plats att spara går förlorat, så då är priset för högt.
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
    // En etta för varje fönster som hör till samma grupp som det förra.
    out.put((1..8).fold(0, |all, w| all << 1 | u32::from(info.groups.iter().all(|g| g.0 != w))), 7);
}
