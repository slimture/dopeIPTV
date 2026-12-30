//! From one sample rate to another, with a filter that only lets through what both rates can carry.
//! The audio comes neither earlier nor later than before.
use std::f64::consts::PI;

/// The filter has this many zeros on each side, counted at the lower rate.
const REACH: f64 = 48.0;
/// Where the filter starts to cut, as a fraction of the highest the lower rate can carry, and how
/// steeply (Kaiser). Everything above the limit gets at least 90 dB weaker.
const EDGE: f64 = 0.94;
const STEEP: f64 = 9.0;

pub struct Resampler {
    channels: usize,
    /// Each output sample is `step` parts after the previous one, where one input sample is `parts`.
    parts: usize,
    step: usize,
    /// This many input samples are combined into one output sample, and the weights for each position.
    width: usize,
    weights: Vec<f32>,
    /// What is not used up yet, and where in it the next output sample is.
    held: Vec<f32>,
    at: usize,
}

/// The Kaiser window: 1 in the middle and almost 0 at the edge.
fn kaiser(x: f64) -> f64 {
    let bessel = |x: f64| {
        let (mut sum, mut term) = (1.0, 1.0);
        for n in 1..40 {
            term *= (x / 2.0 / f64::from(n)).powi(2);
            sum += term;
        }
        sum
    };
    bessel(STEEP * (1.0 - x * x).max(0.0).sqrt()) / bessel(STEEP)
}

impl Resampler {
    /// The rates must not be zero.
    pub fn new(channels: usize, from: u32, to: u32) -> Self {
        // High rates are even hundreds. One that is not would need a table of hundreds of MB.
        let from = if from > 96_000 { (from + 50) / 100 * 100 } else { from };
        let (mut a, mut b) = (from, to);
        while b > 0 {
            (a, b) = (b, a % b);
        }
        let (parts, step) = ((to / a) as usize, (from / a) as usize);
        // The highest that may remain, where 1 is the highest at the input rate.
        let top = (f64::from(to) / f64::from(from)).min(1.0);
        let half = (REACH / top).ceil() as usize;
        let mut weights = Vec::new();
        if parts != step {
            for part in 0..parts {
                let row = (0..2 * half).map(|n| {
                    let x = n as f64 - (half - 1) as f64 - part as f64 / parts as f64;
                    let angle = PI * x * top * EDGE;
                    let wave = if x == 0.0 { 1.0 } else { angle.sin() / angle };
                    wave * kaiser(x / half as f64)
                });
                let row: Vec<f64> = row.collect();
                let sum: f64 = row.iter().sum();
                weights.extend(row.iter().map(|w| (w / sum) as f32));
            }
        }
        // Before the first sample there is silence, so that it lands in the middle of the filter.
        Self { channels, parts, step, width: 2 * half, weights, held: vec![0.0; (half - 1) * channels], at: 0 }
    }

    /// The channels are interleaved, in and out.
    pub fn push(&mut self, pcm: &[f32]) -> Vec<f32> {
        if self.parts == self.step {
            return pcm.to_vec();
        }
        self.held.extend_from_slice(pcm);
        let (channels, width) = (self.channels, self.width);
        let mut out = Vec::with_capacity(pcm.len() * self.parts / self.step + channels);
        while (self.at / self.parts + width) * channels <= self.held.len() {
            let weights = &self.weights[self.at % self.parts * width..][..width];
            let part = &self.held[self.at / self.parts * channels..][..width * channels];
            for channel in 0..channels {
                out.push(part[channel..].iter().step_by(channels).zip(weights).map(|(v, w)| v * w).sum());
            }
            self.at += self.step;
        }
        let used = (self.at / self.parts).min(self.held.len() / channels);
        self.held.drain(..used * channels);
        self.at -= used * self.parts;
        out
    }

    /// The last part, when nothing more is coming.
    pub fn finish(&mut self) -> Vec<f32> {
        if self.parts == self.step { Vec::new() } else { self.push(&vec![0.0; self.width / 2 * self.channels]) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn wave(rate: u32, hz: f64, count: usize) -> Vec<f32> {
        (0..count).map(|n| (n as f64 * hz * 2.0 * PI / f64::from(rate)).sin() as f32).collect()
    }

    fn through(from: u32, to: u32, pcm: &[f32], piece: usize) -> Vec<f32> {
        let mut resampler = Resampler::new(1, from, to);
        let mut out: Vec<f32> = pcm.chunks(piece).flat_map(|p| resampler.push(p)).collect();
        out.extend(resampler.finish());
        out
    }

    #[test]
    fn toner_kommer_fram_i_tid_och_inget_annat() {
        for (from, to) in [(48_000, 16_000), (44_100, 16_000), (44_100, 48_000), (22_050, 48_000), (96_000, 48_000), (192_000, 44_100), (8_000, 16_000)] {
            let top = f64::from(from.min(to)) / 2.0;
            let count = from as usize / 2;
            for hz in [100.0, 1000.0, top * 0.85] {
                let out = through(from, to, &wave(from, hz, count), 777);
                let right = wave(to, hz, out.len());
                assert!((out.len() as i64 - i64::from(to) / 2).abs() <= 1, "{from} {to}: {}", out.len());
                let middle = out.len() / 4..out.len() * 3 / 4;
                let worst = middle.map(|n| (out[n] - right[n]).abs()).fold(0.0, f32::max);
                assert!(worst < 1e-3, "{from} till {to}, {hz} Hz: {worst}");
            }
            if to < from {
                let out = through(from, to, &wave(from, top * 1.03, count), 1024);
                let left = out[out.len() / 4..out.len() * 3 / 4].iter().fold(0.0f32, |m, v| m.max(v.abs()));
                assert!(left < 1e-4, "{from} till {to}: {left} är kvar");
            }
        }
    }

    #[test]
    fn kanalerna_blandas_inte() {
        let pcm: Vec<f32> = wave(48_000, 440.0, 4800).into_iter().flat_map(|v| [v, -0.25]).collect();
        let mut resampler = Resampler::new(2, 48_000, 16_000);
        let out = resampler.push(&pcm);
        assert!(out.chunks(2).skip(200).all(|p| (p[1] + 0.25).abs() < 1e-5));
    }
}
