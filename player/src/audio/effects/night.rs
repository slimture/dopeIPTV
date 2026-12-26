//! Nattläget: starka ställen sänks så att det går att ha på lågt utan att missa
//! talet. Tre steg efter varandra, som i appen: ett som sakta följer hur starkt
//! programmet är, ett för scener och ett för smällar. Det blir aldrig starkare.
use super::step;
use crate::audio::mp2::Format;

/// Gräns (1 är fullt), hur mycket det trycks ihop över den, och tiderna i
/// sekunder för att följa uppåt och nedåt.
const STAGES: [(f64, f64, f64, f64); 3] = [(0.133, 4.0, 2.0, 9.0), (0.25, 8.0, 0.05, 1.0), (0.35, 20.0, 0.005, 0.4)];
/// Mätaren når ungefär 98 procent på den tid som är sagd.
const REACH: f64 = 4.0;

struct Stage {
    /// Gränsen i kvadrat, och hur mycket av överskottet som ska bort.
    edge: f64,
    slope: f64,
    rise: f64,
    fall: f64,
    /// Ljudets styrka i kvadrat, utjämnad.
    level: f64,
}

pub struct Night {
    rate: u32,
    channels: usize,
    stages: [Stage; 3],
    /// Hur mycket av det som är på, från 0 till 1.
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
