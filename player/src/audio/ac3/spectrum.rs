//! Spectral extension (E.2.6): the treble is built from copies of lower frequencies.
use super::bits::Bits;
use super::frame::read_structure;
use super::{Error, Noise};

const DEFAULT: u32 = 1 << 8 | 1 << 10 | 1 << 12 | 1 << 14 | 1 << 16;

/// Merges subbands into bands; a one belongs to the band before.
pub fn bands(first: usize, last: usize, structure: u32, edge: impl Fn(usize) -> usize) -> Vec<(usize, usize)> {
    let mut list: Vec<(usize, usize)> = Vec::new();
    for sub in first..last {
        match list.last_mut() {
            Some(band) if structure >> sub & 1 == 1 => band.1 = edge(sub + 1),
            _ => list.push((edge(sub), edge(sub + 1))),
        }
    }
    list
}

fn edge(sub: usize) -> usize {
    25 + 12 * sub
}

pub struct Extension {
    pub on: bool,
    pub members: [bool; 5],
    pub first: [bool; 5],
    /// The stream's code for where the extension starts, which the coupling uses too.
    pub code: u32,
    pub begin: usize,
    pub attenuation: [Option<u32>; 5],
    copy: usize,
    end: usize,
    structure: u32,
    bands: Vec<(usize, usize)>,
    /// Gain, share of noise and share of copy, per channel and band.
    gains: [[(f32, f32, f32); 17]; 5],
}

impl Extension {
    pub fn new() -> Self {
        Self {
            on: false,
            members: [false; 5],
            first: [true; 5],
            code: 0,
            begin: 0,
            attenuation: [None; 5],
            copy: 0,
            end: 0,
            structure: DEFAULT,
            bands: Vec::new(),
            gains: [[(0.0, 0.0, 0.0); 17]; 5],
        }
    }

    pub fn read_range(&mut self, bits: &mut Bits) -> Result<(), Error> {
        self.copy = edge(bits.take(2) as usize);
        self.code = bits.take(3);
        let first = if self.code < 6 { self.code + 2 } else { self.code * 2 - 3 } as usize;
        let code = bits.take(3);
        let last = if code < 3 { code + 5 } else { code * 2 + 3 } as usize;
        (self.begin, self.end) = (edge(first), edge(last));
        if self.begin >= self.end || self.copy >= self.begin {
            return Err(Error::Damaged("the spectral extension has no bands"));
        }
        if bits.flag() {
            self.structure = read_structure(bits, first + 1, last, self.structure);
        }
        self.bands = bands(first, last, self.structure, edge);
        Ok(())
    }

    pub fn read_gains(&mut self, ch: usize, bits: &mut Bits) {
        let blend = bits.take(5) as f32 / 32.0;
        let master = 3 * bits.take(2) as i32;
        for (gain, &(from, to)) in self.gains[ch].iter_mut().zip(&self.bands) {
            let exponent = bits.take(4) as i32;
            let mantissa = bits.take(2) as f32;
            let value = if exponent == 15 { mantissa / 4.0 } else { (mantissa + 4.0) / 8.0 };
            // More noise the higher up the band is.
            let noise = ((from + to) as f32 / 2.0 / self.end as f32 - blend).clamp(0.0, 1.0);
            *gain = (32.0 * value * 2f32.powi(-exponent - master), noise.sqrt(), (1.0 - noise).sqrt());
        }
    }

    pub fn synthesize(&self, ch: usize, values: &mut [f32; 256], noise: &mut Noise) {
        let mut from = self.copy;
        let mut wrapped = [false; 17];
        let mut levels = [0.0; 17];
        for (i, &(start, end)) in self.bands.iter().enumerate() {
            if from + end - start > self.begin {
                from = self.copy;
                wrapped[i] = true;
            }
            let mut energy = 0.0;
            for bin in start..end {
                if from == self.begin {
                    from = self.copy;
                }
                values[bin] = values[from];
                energy += values[bin] * values[bin];
                from += 1;
            }
            levels[i] = (energy / (end - start) as f32).sqrt();
        }
        if let Some(code) = self.attenuation[ch] {
            // Smooths the splices. The standard's table E.2.12 is these powers.
            let step = |n: i32| 2f32.powf(-(n * (code as i32 + 1)) as f32 / 15.0);
            for (i, &(start, _)) in self.bands.iter().enumerate() {
                if i == 0 || wrapped[i] {
                    for (value, n) in values[start - 2..start + 3].iter_mut().zip([1, 2, 3, 2, 1]) {
                        *value *= step(n);
                    }
                }
            }
        }
        for (i, &(start, end)) in self.bands.iter().enumerate() {
            let (gain, noisy, clean) = self.gains[ch][i];
            for value in &mut values[start..end] {
                *value = gain * (*value * clean + noise.unit() * levels[i] * noisy);
            }
        }
    }
}
