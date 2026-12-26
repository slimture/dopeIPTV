//! Från ljud till frekvens (7.2.3), och var det kommer slag (7.2.2).
use super::super::transform::Transform;
use super::{BLOCK, Values};
use crate::audio::dct::Dct4;

/// Så många delar jämförs i varje block.
const PART: usize = BLOCK / 4;
/// Så mycket starkare än det som var före är ett slag.
const SUDDEN: f32 = 15.0;
/// Svagare än så här hörs inget slag.
const LEAST: f32 = 1e-6 * PART as f32;

#[derive(Default, Clone)]
pub struct Watch {
    last: f32,
    average: f32,
}

impl Watch {
    /// Kommer det ett slag i det här blocket? Bara diskanten räknas.
    pub fn look(&mut self, pcm: &[f32]) -> bool {
        let mut found = false;
        for part in pcm.chunks_exact(PART) {
            let mut energy = 0.0;
            for &x in part {
                let high = x - std::mem::replace(&mut self.last, x);
                energy += high * high;
            }
            found |= energy > LEAST && energy > SUDDEN * self.average;
            self.average = 0.7 * self.average.max(0.3 * energy) + 0.3 * energy;
        }
        found
    }
}

pub struct Forward {
    long: Dct4,
    short: Dct4,
    window: [f32; BLOCK],
}

impl Forward {
    pub fn new() -> Self {
        let scale = |size: usize| -1.0 / size as f32;
        Self { long: Dct4::new(BLOCK, scale(BLOCK)), short: Dct4::new(BLOCK / 2, scale(BLOCK / 2)), window: Transform::new().window }
    }

    /// 512 prov blir 256 värden. Två korta fönster läggs varvade.
    pub fn run(&mut self, pcm: &[f32], short: bool) -> Values {
        let x = |n: usize| pcm[n] * self.window[if n < BLOCK { n } else { 2 * BLOCK - 1 - n }];
        const HALF: usize = BLOCK / 2;
        let mut out = [0.0; BLOCK];
        if short {
            let mut first: [f32; HALF] = std::array::from_fn(|n| x(n) - x(BLOCK - 1 - n));
            let mut second: [f32; HALF] = std::array::from_fn(|n| -x(BLOCK + HALF - 1 - n) - x(BLOCK + HALF + n));
            self.short.run(&mut first);
            self.short.run(&mut second);
            for n in 0..HALF {
                (out[2 * n], out[2 * n + 1]) = (first[n], second[n]);
            }
        } else {
            for n in 0..HALF {
                out[n] = -x(3 * HALF - 1 - n) - x(3 * HALF + n);
                out[HALF + n] = x(n) - x(BLOCK - 1 - n);
            }
            self.long.run(&mut out);
        }
        out
    }
}
