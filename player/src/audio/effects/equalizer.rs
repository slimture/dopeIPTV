//! Ten bands one octave apart, as in the app. Each band is a filter that raises
//! or lowers around its center (Robert Bristow-Johnson's recipe for audio filters).
use super::FADE;
use crate::audio::mp2::Format;
use std::f64::consts::{LN_2, TAU};

pub const BANDS: [f64; 10] = [31.0, 62.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16_000.0];
pub type Bands = [f32; BANDS.len()];
/// Each band is this wide, in octaves.
const WIDTH: f64 = 1.0;
/// During a change the filters are recomputed this often, in samples.
const STEP: usize = 4;
/// A smaller difference than this from what came in is never heard, and then the filter rests.
const REST: f64 = 1e-7;

/// The two latest samples in and out. This makes it possible to change the filter midway.
#[derive(Clone, Copy, Default)]
struct Past {
    x: [f64; 2],
    y: [f64; 2],
}

struct Band {
    hz: f64,
    /// What it is now, on its way to the chosen value.
    gain: f64,
    /// b0, b1, b2, a1 and a2, divided by a0.
    parts: [f64; 5],
    past: Vec<Past>,
    active: bool,
}

impl Band {
    fn tune(&mut self, rate: f64) {
        let turn = TAU * self.hz / rate;
        let (sin, cos) = turn.sin_cos();
        // sinh written with exp: the ready-made one does not exist in older Linux.
        let wide = (LN_2 / 2.0 * WIDTH * turn / sin).exp();
        let alpha = sin * (wide - 1.0 / wide) / 2.0;
        let level = 10f64.powf(self.gain / 40.0);
        let whole = 1.0 + alpha / level;
        self.parts = [1.0 + alpha * level, -2.0 * cos, 1.0 - alpha * level, -2.0 * cos, 1.0 - alpha / level].map(|v| v / whole);
    }

    /// The result is how far from what came in the latest output was.
    fn run(&mut self, pcm: &mut [f64], channels: usize) -> f64 {
        let [b0, b1, b2, a1, a2] = self.parts;
        let mut most = 0.0f64;
        for (ch, past) in self.past.iter_mut().enumerate() {
            let Past { x: [mut x1, mut x2], y: [mut y1, mut y2] } = *past;
            for v in pcm[ch..].iter_mut().step_by(channels) {
                let x = *v;
                let y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2;
                (x2, x1, y2, y1) = (x1, x, y1, y);
                *v = y;
            }
            most = most.max((y1 - x1).abs()).max((y2 - x2).abs());
            *past = Past { x: [x1, x2], y: [y1, y2] };
        }
        most
    }
}

pub struct Equalizer {
    rate: f64,
    channels: usize,
    bands: Vec<Band>,
    work: Vec<f64>,
}

impl Equalizer {
    pub fn new(format: Format, wanted: &Bands) -> Self {
        let rate = f64::from(format.rate);
        // Bands that the audio does not reach up to do not exist.
        let bands = BANDS.iter().zip(wanted).filter(|(hz, _)| **hz < rate * 0.499).map(|(&hz, &gain)| {
            let mut band = Band { hz, gain: gain.into(), parts: [0.0; 5], past: vec![Past::default(); format.channels], active: gain != 0.0 };
            band.tune(rate);
            band
        });
        Self { rate, channels: format.channels, bands: bands.collect(), work: Vec::new() }
    }

    pub fn run(&mut self, wanted: &Bands, pcm: &mut [f32]) {
        let still = |b: &Band, to: &f32| !b.active && *to == 0.0;
        if self.bands.iter().zip(wanted).all(|(b, to)| still(b, to)) {
            // So that a filter that is turned on continues from what was played.
            return self.remember(pcm);
        }
        self.work.clear();
        self.work.extend(pcm.iter().map(|&v| f64::from(v)));
        // As many decibels per step as make the largest jump take the same time as a small one.
        let most = 24.0 * STEP as f64 / (FADE * self.rate);
        for (band, &to) in self.bands.iter_mut().zip(wanted) {
            let to = f64::from(to);
            if still(band, &(to as f32)) {
                band.keep(&self.work, self.channels);
                continue;
            }
            band.active = true;
            let mut rest = &mut self.work[..];
            let mut off = 0.0;
            while !rest.is_empty() {
                let moving = band.gain != to;
                if moving {
                    band.gain += (to - band.gain).clamp(-most, most);
                    band.tune(self.rate);
                }
                let (part, after) = rest.split_at_mut(if moving { (STEP * self.channels).min(rest.len()) } else { rest.len() });
                off = band.run(part, self.channels);
                rest = after;
            }
            band.active = band.gain != 0.0 || to != 0.0 || off > REST;
        }
        pcm.iter_mut().zip(&self.work).for_each(|(v, &w)| *v = w as f32);
    }

    fn remember(&mut self, pcm: &[f32]) {
        let last: Vec<f64> = pcm[pcm.len().saturating_sub(2 * self.channels)..].iter().map(|&v| f64::from(v)).collect();
        self.bands.iter_mut().for_each(|b| b.keep(&last, self.channels));
    }
}

impl Band {
    /// The audio passed through untouched.
    fn keep(&mut self, pcm: &[f64], channels: usize) {
        let mut frames = pcm.rchunks_exact(channels);
        let (Some(a), Some(b)) = (frames.next(), frames.next()) else { return };
        for (ch, past) in self.past.iter_mut().enumerate() {
            let x = [a[ch], b[ch]];
            *past = Past { x, y: x };
        }
    }
}
