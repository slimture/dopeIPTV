//! Night mode: loud passages are lowered so that you can listen at a low volume without missing
//! speech. Three stages after one another, as in the app: one that slowly follows how loud
//! the program is, one for scenes and one for bangs. It never gets louder.
use super::step;
use crate::audio::mp2::Format;

/// Limit (1 is full scale), how much it is compressed above it, and the times in
/// seconds for following upwards and downwards.
const STAGES: [(f64, f64, f64, f64); 3] = [(0.133, 4.0, 2.0, 9.0), (0.25, 8.0, 0.05, 1.0), (0.35, 20.0, 0.005, 0.4)];
/// The meter reaches about 98 percent in the time that is stated.
const REACH: f64 = 4.0;

struct Stage {
    /// The limit squared, and how much of the excess is to be removed.
    edge: f64,
    slope: f64,
    rise: f64,
    fall: f64,
    /// The strength of the audio squared, smoothed.
    level: f64,
}

pub struct Night {
    rate: u32,
    channels: usize,
    stages: [Stage; 3],
    /// How much of it is on, from 0 to 1.
    mix: f32,
}

impl Night {
    pub fn new(format: Format, on: bool) -> Self {
        let pace = |seconds: f64| (REACH / (seconds * f64::from(format.rate))).min(1.0);
        let stages = STAGES.map(|(edge, ratio, attack, release)| Stage {
            edge: edge * edge,
            slope: (1.0 / ratio - 1.0) / 2.0,
            rise: pace(attack),
            fall: pace(release),
            level: 0.0,
        });
        Self { rate: format.rate, channels: format.channels, stages, mix: if on { 1.0 } else { 0.0 } }
    }

    pub fn run(&mut self, on: bool, pcm: &mut [f32]) {
        if !on && self.mix == 0.0 {
            self.stages.iter_mut().for_each(|s| s.level = 0.0);
            return;
        }
        for frame in pcm.chunks_exact_mut(self.channels) {
            self.mix = step(self.mix, on, self.rate);
            let mut loud = frame.iter().map(|v| f64::from(v.abs())).sum::<f64>() / self.channels as f64;
            let mut gain = 1.0;
            for stage in &mut self.stages {
                let power = loud * loud;
                stage.level += (power - stage.level) * if power > stage.level { stage.rise } else { stage.fall };
                if stage.level > stage.edge {
                    let down = (stage.level / stage.edge).powf(stage.slope);
                    gain *= down;
                    loud *= down;
                }
            }
            let gain = 1.0 + (gain as f32 - 1.0) * self.mix;
            frame.iter_mut().for_each(|v| *v *= gain);
        }
    }
}
