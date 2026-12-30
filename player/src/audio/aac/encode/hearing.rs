//! What the ear does not hear: how strong a noise each band can carry. Computed from the audio's own
//! strength, how much tone there is in it, and how strong tones hide their neighbors.
use super::super::channel::MAX_BANDS;

/// This much weaker than a tone, and than a noise, the coding noise must be (dB).
const UNDER_TONE: f32 = 24.0;
const UNDER_NOISE: f32 = 10.0;
/// How much the width of the bands matters for how much noise they may have.
const TILT: f32 = 0.5;
/// A full-scale sine has this energy in our spectrum, and is assumed to be played
/// this loud.
const FULL: f32 = 150.5;
const LOUD: f32 = 105.0;

/// Critical bands (Zwicker and Terhardt).
fn bark(hz: f32) -> f32 {
    13.0 * (0.00076 * hz).atan() + 3.5 * (hz / 7500.0).powi(2).atan()
}

/// The weakest that is heard in silence, in dB (Terhardt).
fn quiet(hz: f32) -> f32 {
    let k = (hz / 1000.0).max(0.02);
    3.64 * k.powf(-0.8) - 6.5 * (-0.6 * (k - 3.3).powi(2)).exp() + 0.001 * k.powi(4)
}

fn power(db: f32) -> f32 {
    10f32.powf(db / 10.0)
}

/// What depends only on the rate and the length of the window.
pub struct Ear {
    offsets: &'static [u16],
    floor: Vec<f32>,
    /// How much each band hides in the others: `spread[to][from]`.
    spread: Vec<Vec<f32>>,
    /// This much more noise the bands high up may have. They take many bits for little of what
    /// is heard.
    tilt: Vec<f32>,
    /// How much noise in one of mid and side is hidden by the other.
    apart: Vec<f32>,
}

/// What a band tolerates.
#[derive(Clone)]
pub struct Limits {
    pub energy: [f32; MAX_BANDS],
    pub noise: [f32; MAX_BANDS],
}

impl Ear {
    pub fn new(rate: u32, offsets: &'static [u16]) -> Self {
        let size = f32::from(offsets[offsets.len() - 1]);
        let hz = |bin: f32| bin * rate as f32 / 2.0 / size;
        let middles: Vec<f32> = offsets.windows(2).map(|w| bark(hz(f32::from(w[0] + w[1]) / 2.0))).collect();
        // Short windows capture an eighth as much of the tone.
        let full = FULL - LOUD - 10.0 * crate::audio::decimal(1024.0 / size) * 2.0;
        let floor = offsets.windows(2).map(|w| {
            let least = (w[0]..w[1]).map(|bin| quiet(hz(f32::from(bin) + 0.5))).fold(f32::MAX, f32::min);
            power(least.min(70.0) + full)
        });
        // Schroeder's curve: steep downwards in frequency, flat upwards.
        let curve = |up: f32| power(15.81 + 7.5 * (up + 0.474) - 17.5 * (1.0 + (up + 0.474).powi(2)).sqrt());
        let spread = middles.iter().map(|to| {
            let row: Vec<f32> = middles.iter().map(|from| curve(to - from)).collect();
            let sum: f32 = row.iter().sum();
            row.iter().map(|v| v / sum).collect()
        });
        let apart = middles.iter().map(|z| 10f32.powf(1.25 * (1.0 - (std::f32::consts::PI * z.min(15.5) / 15.5).cos()) - 2.5));
        let tilt = offsets.windows(2).map(|w| {
            let khz = hz(f32::from(w[0] + w[1]) / 2.0) / 1000.0;
            // The width of the critical band in Hz, according to Zwicker, against the one at 1 kHz.
            ((25.0 + 75.0 * (1.0 + 1.4 * khz * khz).powf(0.69)) / 162.0).powf(TILT)
        });
        Self { tilt: tilt.collect(), offsets, floor: floor.collect(), spread: spread.collect(), apart: apart.collect() }
    }

    /// Noise that is never heard in the band.
    pub fn floor(&self, band: usize) -> f32 {
        self.floor.get(band).copied().unwrap_or(0.0)
    }

    /// How much tone there is around the band, from 0 to 1: tones give a few high
    /// peaks, and noise is even.
    fn tone(&self, strength: &[f32], logs: &[f32], band: usize) -> f32 {
        let (low, high) = (usize::from(self.offsets[band]), usize::from(self.offsets[band + 1]));
        let more = (16usize.saturating_sub(high - low)).div_ceil(2);
        let range = low.saturating_sub(more)..(high + more).min(strength.len());
        let count = range.len() as f32;
        let mean = strength[range.clone()].iter().sum::<f32>() / count;
        let flatness = (logs[range].iter().sum::<f32>() / count - (mean + 1.0).log2()) * 3.01;
        ((-flatness - 3.5) / 10.0).clamp(0.0, 1.0)
    }

    /// `strength` is the strength of each frequency in a window.
    pub fn listen(&self, strength: &[f32]) -> Limits {
        let logs: Vec<f32> = strength.iter().map(|p| (p + 1.0).log2()).collect();
        let bands = self.floor.len();
        let mut limits = Limits { energy: [0.0; MAX_BANDS], noise: [0.0; MAX_BANDS] };
        let mut hides = [0.0; MAX_BANDS];
        for b in 0..bands {
            let range = usize::from(self.offsets[b])..usize::from(self.offsets[b + 1]);
            limits.energy[b] = strength[range].iter().sum();
            let tone = self.tone(strength, &logs, b);
            hides[b] = limits.energy[b] * power(-(UNDER_NOISE + tone * (UNDER_TONE - UNDER_NOISE)));
        }
        for b in 0..bands {
            let spread: f32 = self.spread[b].iter().zip(&hides).map(|(s, h)| s * h).sum();
            limits.noise[b] = (spread * self.tilt[b]).max(self.floor[b]);
        }
        limits
    }

    /// The noise that mid and side tolerate. It ends up in both ears, and is heard more easily
    /// when it comes from another direction than the audio.
    pub fn share(&self, [left, right]: [&Limits; 2], [middle, side]: [&mut Limits; 2]) {
        for b in 0..self.floor.len() {
            let most = left.noise[b].min(right.noise[b]) / 2.0;
            let (m, s) = (middle.noise[b], side.noise[b]);
            middle.noise[b] = most.min(m.max(self.apart[b] * s));
            side.noise[b] = most.min(s.max(self.apart[b] * m)).max(self.floor[b] / 2.0);
        }
    }
}
