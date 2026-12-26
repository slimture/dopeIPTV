//! Windows Media Audio version 1 och 2. En ram är 512, 1024 eller 2048 punkter
//! per kanal och kan delas i kortare block. Styrkan sägs band för band eller
//! som en kurva, och det som inte får plats högst upp ersätts av brus.
mod tables;

use super::aac::tables::SCALE_FACTORS;
use super::bits::{Bits, Codes};
use super::dct::Dct4;
use super::mp2::Format;
use crate::demux::windows::Wave;
use std::f32::consts::PI;
use std::sync::LazyLock;

/// Gränserna mellan banden i hörseln, i hertz (Zwicker).
const BARK: [usize; 25] = [
    100, 200, 300, 400, 510, 630, 770, 920, 1080, 1270, 1480, 1720, 2000, 2320, 2700, 3150, 3700, 4400, 5300, 6400, 7700, 9500, 12000, 15500,
    24500,
];
/// Det kortaste blocket är 128 punkter.
const SHORTEST: u32 = 7;
/// Längre än så kan ett paket som väntar inte vara.
const HELD: usize = 1 << 16;

static CODES: LazyLock<All> = LazyLock::new(|| {
    let ordered = |lengths: Vec<u8>| {
        let mut at = 0u32;
        let codes = lengths.iter().zip(0..).map(|(&length, value)| {
            let code = at >> (24 - length);
            at += 1 << (24 - length);
            (value, code, length)
        });
        Codes::new(&codes.collect::<Vec<_>>())
    };
    All {
        coefficients: tables::COEFFICIENTS.map(|t| ordered(t.iter().map(|c| c.0).collect())),
        noise: ordered(tables::NOISE.iter().map(|c| c.0).collect()),
        steps: Codes::new(&SCALE_FACTORS.codes().into_iter().map(|(length, code, value)| (value, code, length as u8)).collect::<Vec<_>>()),
    }
});

struct All {
    coefficients: [Codes; 6],
    noise: Codes,
    /// Skillnaden i styrka mellan banden: samma kodord som i AAC.
    steps: Codes,
}

/// Det som beror på hur långt ett block är.
struct Size {
    bits: u32,
    bands: Vec<usize>,
    /// Där det slutar finnas koefficienter.
    end: usize,
    /// Där bruset kan ta över, och hur breda dess band är.
    high: usize,
    noisy: Vec<usize>,
    transform: Dct4,
    /// Stigande halva av fönstret.
    slope: Vec<f32>,
}

#[derive(Default)]
struct Channel {
    /// Styrkan för varje tal, i den längd den sades i, och den största.
    curve: Vec<f32>,
    curve_size: usize,
    strongest: f32,
    /// Ljudet som är färdigt till hälften.
    wave: Vec<f32>,
}

pub struct Decoder {
    pub format: Format,
    old: bool,
    /// Paketens längd i bytes.
    block: usize,
    frame_bits: u32,
    /// Koefficienterna börjar efter så här många.
    start: usize,
    by_band: bool,
    varies: bool,
    /// Ramar går över paketgränserna, och så många bitar säger hur långt.
    spills: Option<u32>,
    /// Hur starkt bruset är, när det finns.
    noise: Option<f32>,
    /// Kodtabellerna, efter hur mycket plats det finns.
    quality: usize,
    /// Det längsta blocket först.
    sizes: Vec<Size>,
    channels: Vec<Channel>,
    /// Förra blockets längd, det här och nästa. Inget efter ett hopp.
    lengths: Option<[usize; 3]>,
    /// Slutet av förra paketet, och hur många bitar av den första byten som är lästa.
    held: Vec<u8>,
    held_from: usize,
    random: u32,
    pub damaged: u64,
}

impl Decoder {
    /// `private` är en hel WAVEFORMATEX.
    pub fn new(private: &[u8]) -> Result<Self, String> {
        let wave = Wave::parse(private).ok_or("WMA saknar sin beskrivning")?;
        let (channels, rate) = (wave.info.channels as usize, wave.info.rate as usize);
        if !(1..=2).contains(&channels) || !(4000..=50_000).contains(&rate) {
            return Err(format!("WMA med {channels} kanaler i {rate} Hz stöds inte"));
        }
        let old = wave.tag == 0x160;
        let extra = private.get(18..).unwrap_or(&[]);
        let flags = extra.get(if old { 2..4 } else { 4..6 }).map_or(0, |f| u16::from_le_bytes([f[0], f[1]]));
        let per_second = u32::from_le_bytes(private[8..12].try_into().unwrap()) as f32 * 8.0;

        let frame_bits = match rate {
            ..=16_000 => 9,
            ..=22_050 => 10,
            ..=32_000 if old => 10,
            _ => 11,
        };
        // Vissa filer säger att blocken varierar fast de inte gör det.
        let varies = flags & 4 != 0 && !(!old && extra.len() >= 8 && flags == 0xd);
        let count = if varies {
            let told = u32::from(flags >> 3 & 3) + 1 + if per_second / channels as f32 >= 32_000.0 { 2 } else { 0 };
            told.min(frame_bits - SHORTEST) + 1
        } else {
            1
        };

        // Bitar per punkt styr vilka tabeller som används och var bruset börjar.
        let per_sample = per_second / (channels * rate) as f32;
        let joint = if channels == 2 { per_sample * 1.6 } else { per_sample };
        let near = if old { rate } else { [44_100, 22_050, 16_000, 11_025, 8_000].into_iter().find(|&r| rate >= r).unwrap_or(rate) };
        let noisy_from = match near {
            44_100 if joint >= 0.61 => None,
            44_100 => Some(0.4),
            22_050 if joint >= 1.16 => None,
            22_050 if joint >= 0.72 => Some(0.7),
            22_050 => Some(0.6),
            16_000 if per_sample > 0.5 => Some(0.5),
            16_000 => Some(0.3),
            11_025 => Some(0.7),
            8_000 if per_sample <= 0.625 => Some(0.5),
            8_000 if per_sample > 0.75 => None,
            8_000 => Some(0.65),
            _ if per_sample >= 0.8 => Some(0.75),
            _ if per_sample >= 0.6 => Some(0.6),
            _ => Some(0.5),
        };
        let quality = match joint {
            _ if rate < 32_000 => 2,
            ..0.72 => 0,
            ..1.16 => 1,
            _ => 2,
        };
        let by_band = flags & 1 != 0;
        let start = if old { 3 } else { 0 };
        let high = rate as f32 * 0.5 * noisy_from.unwrap_or(1.0);
        let sizes = (0..count).map(|n| Size::new(frame_bits - n, frame_bits, rate, old, high)).collect();
        let frame = 1usize << frame_bits;
        let bytes = (per_sample * frame as f32 / 8.0 + 0.5) as u32;
        Ok(Self {
            format: Format { rate: rate as u32, channels },
            old, block: (wave.block as usize).max(1), frame_bits, start, by_band, varies, quality, sizes,
            spills: (flags & 2 != 0).then(|| bytes.max(1).ilog2() + 2),
            noise: noisy_from.map(|_| if by_band { 0.02 } else { 0.04 }),
            channels: (0..channels).map(|_| Channel { wave: vec![0.0; 2 * frame], ..Channel::default() }).collect(),
            lengths: None, held: Vec::new(), held_from: 0, random: 1, damaged: 0,
        })
    }

    /// Nästa paket hör inte ihop med det förra.
    pub fn reset(&mut self) {
        self.held.clear();
        self.lengths = None;
        self.channels.iter_mut().for_each(|c| {
            c.wave.fill(0.0);
            c.curve.clear();
        });
    }

    /// Ramarna som blev klara, varvade. Ett paket kan bara vara en fortsättning.
    pub fn decode(&mut self, packet: &[u8]) -> Vec<f32> {
        let mut out = Vec::new();
        // ASF kan lägga flera i samma, och alla är lika långa.
        for packet in packet.chunks(self.block) {
            if self.packet(packet, &mut out).is_none() {
                self.damaged += 1;
                self.reset();
            }
        }
        out
    }

    fn packet(&mut self, packet: &[u8], out: &mut Vec<f32>) -> Option<()> {
        let mut bits = Bits::new(packet);
        let Some(size) = self.spills else { return self.frame(&mut bits, out) };
        bits.skip(4);
        let mut frames = bits.take(4) as usize;
        if self.held.is_empty() {
            // Den första hör till något som inte finns.
            frames = frames.checked_sub(1)?;
        }
        if frames == 0 {
            // Bara en fortsättning.
            let rest = packet.get(1..)?;
            if self.held.is_empty() || self.held.len() + rest.len() > HELD {
                return None;
            }
            self.held.extend(rest);
            return Some(());
        }
        let spill = bits.take(size + 3) as usize;
        if spill > bits.left() {
            return None;
        }
        if !self.held.is_empty() {
            let mut joined = std::mem::take(&mut self.held);
            let mut left = spill;
            while left > 0 {
                let part = left.min(8) as u32;
                joined.push((bits.take(part) << (8 - part)) as u8);
                left -= part as usize;
            }
            let mut before = Bits::new(&joined);
            before.skip(self.held_from);
            self.frame(&mut before, out)?;
            frames -= 1;
        } else {
            bits.skip(spill);
        }
        self.lengths = None;
        for _ in 0..frames {
            self.frame(&mut bits, out)?;
        }
        (self.held_from, self.held) = (bits.at % 8, packet[bits.at / 8..].to_vec());
        Some(())
    }

    fn frame(&mut self, bits: &mut Bits, out: &mut Vec<f32>) -> Option<()> {
        let frame = 1 << self.frame_bits;
        let mut at = 0;
        while at < frame {
            at += self.block(bits, at)?;
        }
        let channels = self.channels.len();
        let from = out.len();
        out.resize(from + frame * channels, 0.0);
        for (c, channel) in self.channels.iter_mut().enumerate() {
            out[from..].iter_mut().skip(c).step_by(channels).zip(&channel.wave).for_each(|(o, &v)| *o = v);
            channel.wave.copy_within(frame.., 0);
            channel.wave[frame..].fill(0.0);
        }
        Some(())
    }

    /// Ett block från `at` i ramen. Ger dess längd.
    fn block(&mut self, bits: &mut Bits, at: usize) -> Option<usize> {
        let frame = 1usize << self.frame_bits;
        let [before, size, after] = if self.varies {
            let width = (self.sizes.len() - 1).max(1).ilog2() + 1;
            let mut next = || Some(bits.take(width) as usize).filter(|&n| n < self.sizes.len());
            match self.lengths {
                None => [next()?, next()?, next()?],
                Some([_, now, after]) => [now, after, next()?],
            }
        } else {
            [0; 3]
        };
        self.lengths = Some([before, size, after]);
        let length = 1usize << self.sizes[size].bits;
        if at + length > frame {
            return None;
        }

        let channels = self.channels.len();
        let joint = channels == 2 && bits.flag();
        let mut coded = [false; 2];
        coded[..channels].iter_mut().for_each(|c| *c = bits.flag());
        let mut spectra = [Vec::new(), Vec::new()];
        if coded.contains(&true) {
            self.spectra(bits, size, joint, &mut coded, &mut spectra)?;
        }
        if bits.overrun() {
            return None;
        }

        // Varje block når en halv längd utanför sig själv åt båda håll.
        let slopes = [before.max(size), after.max(size)].map(|n| std::mem::take(&mut self.sizes[n].slope));
        let slopes_at = [before.max(size), after.max(size)];
        let slope = |n: usize| if slopes[n].is_empty() { &slopes[0] } else { &slopes[n] };
        for (channel, spectrum) in self.channels.iter_mut().zip(&mut spectra).filter(|c| !c.1.is_empty()) {
            self.sizes[size].transform.run(spectrum);
            let start = frame / 2 + at - length / 2;
            let half = length / 2;
            let wave = &mut channel.wave[start..start + 2 * length];
            let up = slope(0);
            let edge = (length - up.len()) / 2;
            for (n, v) in wave[..length].iter_mut().enumerate().skip(edge) {
                let own = if n < half { spectrum[n + half] } else { -spectrum[length + half - 1 - n] };
                *v += own * up.get(n - edge).unwrap_or(&1.0);
            }
            let down = slope(1);
            let edge = (length - down.len()) / 2;
            for (n, v) in wave[length..].iter_mut().enumerate().take(length - edge) {
                let own = if n < half { -spectrum[half - 1 - n] } else { -spectrum[n - half] };
                *v += if n < edge { own } else { own * down[down.len() - 1 - (n - edge)] };
            }
        }
        for (n, slope) in slopes_at.into_iter().zip(slopes).rev() {
            if !slope.is_empty() {
                self.sizes[n].slope = slope;
            }
        }
        Some(length)
    }

    fn spectra(&mut self, bits: &mut Bits, size: usize, joint: bool, coded: &mut [bool; 2], spectra: &mut [Vec<f32>; 2]) -> Option<()> {
        let this = &self.sizes[size];
        let length = 1usize << this.bits;
        let mut gain = 1;
        loop {
            let more = bits.take(7);
            gain += more;
            if more != 127 {
                break;
            }
            if bits.overrun() {
                return None;
            }
        }
        let wide = match gain {
            ..15 => 13,
            15..32 => 12,
            32..40 => 11,
            40..45 => 10,
            _ => 9,
        };
        let count = self.channels.len();
        let all = this.end - self.start;
        // Vilka band som är brus, och hur starkt det är i decibel.
        let mut noisy: [Vec<Option<i32>>; 2] = Default::default();
        let mut counts = [all; 2];
        if self.noise.is_some() {
            for c in (0..count).filter(|&c| coded[c]) {
                noisy[c] = this.noisy.iter().map(|_| bits.flag().then_some(0)).collect();
                counts[c] -= noisy[c].iter().zip(&this.noisy).filter(|n| n.0.is_some()).map(|n| n.1).sum::<usize>();
            }
            for c in (0..count).filter(|&c| coded[c]) {
                let mut last = None;
                for value in noisy[c].iter_mut().flatten() {
                    *value = match last {
                        None => bits.take(7) as i32 - 19,
                        Some(last) => last + i32::from(tables::NOISE[CODES.noise.take(bits)? as usize].1) - 18,
                    };
                    last = Some(*value);
                }
            }
        }
        if size == 0 || bits.flag() {
            for c in (0..count).filter(|&c| coded[c]) {
                let channel = &mut self.channels[c];
                channel.curve = if self.by_band { by_band(bits, this, self.old)? } else { curve(bits, length) };
                channel.curve_size = size;
                channel.strongest = channel.curve.iter().fold(0.0, |a: f32, &b| a.max(b));
            }
        }
        for c in (0..count).filter(|&c| coded[c]) {
            if self.channels[c].curve.is_empty() {
                return None;
            }
            let table = 2 * self.quality + usize::from(c == 1 && joint);
            let mut told = vec![0.0f32; length];
            let mut at = 0;
            loop {
                let (_, mut run, mut level) = tables::COEFFICIENTS[table][CODES.coefficients[table].take(bits)? as usize];
                if level == tables::END {
                    break;
                }
                if level == tables::ESCAPE {
                    level = bits.take(wide) as u16;
                    run = bits.take(self.frame_bits) as u16;
                }
                at += usize::from(run);
                let positive = bits.flag();
                if at >= counts[c] || bits.overrun() {
                    return None;
                }
                told[at] = if positive { level.into() } else { -f32::from(level) };
                at += 1;
                if at >= counts[c] {
                    break;
                }
            }
            if self.old && count == 2 {
                bits.align();
            }
            spectra[c] = told;
        }

        // Samma skala som i formatet, och minus för att transformen är vänd.
        let mut scale = -2.0 / length as f32 / 32768.0;
        if self.old {
            scale *= (length as f32 / 2.0).sqrt();
        }
        for c in (0..count).filter(|&c| coded[c]) {
            let channel = &self.channels[c];
            let (curve, strongest) = (&channel.curve, channel.strongest);
            // Kurvan kan vara sagd för ett block av en annan längd.
            let at = |n: usize| curve[n << size >> channel.curve_size];
            let level = 10f32.powf(gain as f32 * 0.05) / strongest * scale;
            let told = std::mem::take(&mut spectra[c]);
            let Some(noise) = self.noise else {
                let mut out = vec![0.0; length];
                for (n, v) in told[..all].iter().enumerate() {
                    out[self.start + n] = v * at(n) * level;
                }
                spectra[c] = out;
                continue;
            };
            let random = &mut self.random;
            // Jämnt fördelat, med effekten ett.
            let mut hiss = || {
                *random = random.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
                (*random as i32) as f32 / 2f32.powi(31) * 3f32.sqrt()
            };
            let mut out: Vec<f32> = (0..self.start).map(|n| hiss() * noise * at(n) * level).collect();
            let mut told = told.into_iter();
            for n in self.start..this.high.max(self.start) {
                out.push((told.next()? + hiss() * noise) * at(n) * level);
            }
            // Bruset räknas mot det sista av banden med brus.
            let power = |from: usize, wide: usize| (from..from + wide).map(|n| at(n) * at(n)).sum::<f32>() / wide as f32;
            let places: Vec<(usize, usize)> = this.noisy.iter().scan(this.high.max(self.start), |from, &w| Some((std::mem::replace(from, *from + w), w))).collect();
            let last = noisy[c].iter().rposition(Option::is_some).map_or(1.0, |n| power(places[n].0, places[n].1));
            for (&(from, wide), &told_noise) in places.iter().zip(&noisy[c]) {
                match told_noise {
                    Some(decibel) => {
                        let level = (power(from, wide) / last).sqrt() * 10f32.powf(decibel as f32 * 0.05) / strongest * scale;
                        out.extend((from..from + wide).map(|n| hiss() * at(n) * level));
                    }
                    None => {
                        for n in from..from + wide {
                            out.push((told.next()? + hiss() * noise) * at(n) * level);
                        }
                    }
                }
            }
            let edge = at(this.end - 1) * level;
            out.resize_with(length, || hiss() * noise * edge);
            spectra[c] = out;
        }
        if joint && coded[1] {
            if !coded[0] {
                spectra[0] = vec![0.0; length];
                coded[0] = true;
            }
            let [first, second] = spectra;
            first.iter_mut().zip(second).for_each(|(a, b)| (*a, *b) = (*a + *b, *a - *b));
        } else if joint {
            // Ingen skillnad alls: samma i båda.
            spectra[1] = spectra[0].clone();
        }
        Some(())
    }
}

impl Size {
    fn new(bits: u32, frame_bits: u32, rate: usize, old: bool, high: f32) -> Self {
        let (length, frame) = (1usize << bits, 1usize << frame_bits);
        let measured = match rate {
            44_100.. => 0,
            32_000.. => 1,
            22_050.. => 2,
            _ => 3,
        };
        let bands = if old {
            edges(length, |hertz| (length * 2 * hertz + rate / 2) / rate)
        } else if let Some(bands) = tables::BANDS.get(measured).and_then(|b| b.get(bits as usize - SHORTEST as usize)) {
            bands.iter().map(|&b| b.into()).collect()
        } else {
            // Alltid jämna fyrtal.
            edges(length, |hertz| (length * 2 * hertz + 2 * rate) / (4 * rate) * 4)
        };
        let end = (frame - frame * 9 / 100) >> (frame_bits - bits);
        let high = ((length * 2) as f32 * high / rate as f32 + 0.5) as usize;
        let mut from = 0;
        let mut noisy = Vec::new();
        for &band in &bands {
            let (start, stop) = (from.max(high), (from + band).min(end));
            if stop > start {
                noisy.push(stop - start);
            }
            from += band;
        }
        let slope = (0..length).map(|n| ((n as f32 + 0.5) * PI / (2 * length) as f32).sin()).collect();
        Self { bits, bands, end, high: high.min(end), noisy, transform: Dct4::new(length, 1.0), slope }
    }
}

/// Bredden på de band som `place` lägger gränserna för, till och med `length`.
fn edges(length: usize, place: impl Fn(usize) -> usize) -> Vec<usize> {
    let mut out = Vec::new();
    let mut last = 0;
    for hertz in BARK {
        let next = place(hertz).min(length);
        if next > last {
            out.push(next - last);
        }
        last = next;
        if next == length {
            break;
        }
    }
    out
}

/// Ett steg är en sextondels tiopotens. I version 1 sägs det första bandet för sig.
fn by_band(bits: &mut Bits, size: &Size, old: bool) -> Option<Vec<f32>> {
    let length = 1usize << size.bits;
    let mut out = Vec::with_capacity(length);
    let mut last = 36;
    let mut bands = size.bands.iter();
    if old {
        last = bits.take(5) as i32 + 10;
        out.resize(*bands.next()?, 10f32.powf(last as f32 / 16.0));
    }
    for band in bands {
        last += i32::from(CODES.steps.take(bits)?) - 60;
        if !(-60..=130).contains(&last) {
            return None;
        }
        out.resize(out.len() + band, 10f32.powf(last as f32 / 16.0));
    }
    let end = *out.last()?;
    out.resize(length, end);
    Some(out)
}

/// Kurvan ur tio linjespektralfrekvenser, som i talkodare.
/// Den täcker hela blocket även när det är kort. FFmpeg läser där bara början av
/// kurvan, vilket ger för stark diskant (se docs/ide.md).
fn curve(bits: &mut Bits, length: usize) -> Vec<f32> {
    let l: [f32; 10] = std::array::from_fn(|n| tables::CURVE[n][bits.take(if n == 0 || n >= 8 { 3 } else { 4 }) as usize]);
    (0..length)
        .map(|n| {
            let w = 2.0 * (PI * n as f32 / length as f32).cos();
            let half = |from: usize| l[from..].iter().step_by(2).fold(0.5, |v, l| v * (w - l));
            let (p, q) = (half(1), half(0));
            (p * p * (2.0 - w) + q * q * (2.0 + w)).powf(-0.25)
        })
        .collect()
}
