//! What the listener does with the audio: equalizer, night mode and volume. Applied last,
//! just before the audio device, so that a change is heard at once. Everything changes smoothly, and
//! if nothing is chosen the audio passes through untouched, sample by sample.
mod equalizer;
mod limiter;
mod night;

use super::mp2::Format;
pub use equalizer::{BANDS, Bands};
use equalizer::Equalizer;
use limiter::Limiter;
use night::Night;

/// It takes this long to turn something on or off, in seconds.
const FADE: f64 = 0.03;

/// What the listener has chosen.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Wanted {
    /// Decibels for each band.
    pub bands: Bands,
    pub night: bool,
    /// Times every sample. Above one the limiter takes peaks that would otherwise be clipped.
    pub volume: f32,
}

impl Default for Wanted {
    fn default() -> Self {
        Self { bands: [0.0; BANDS.len()], night: false, volume: 1.0 }
    }
}

struct Chain {
    format: Format,
    equalizer: Equalizer,
    night: Night,
    limiter: Limiter,
}

pub struct Effects {
    chain: Option<Chain>,
    volume: f32,
}

impl Effects {
    pub fn new(volume: f32) -> Self {
        Self { chain: None, volume }
    }

    /// The next audio does not continue from the previous.
    pub fn clear(&mut self) {
        self.chain = None;
    }

    /// `seen` gets the audio before the volume is applied.
    pub fn run(&mut self, format: Format, wanted: &Wanted, pcm: &mut [f32], seen: impl FnOnce(&[f32])) {
        let limit = wanted.volume > 1.0 || wanted.bands.iter().any(|b| *b > 0.0);
        let chain = match &mut self.chain {
            Some(chain) if chain.format == format => chain,
            // The first audio starts with what is chosen, without a transition.
            chain => chain.insert(Chain {
                format,
                equalizer: Equalizer::new(format, &wanted.bands),
                night: Night::new(format, wanted.night),
                limiter: Limiter::new(format, limit),
            }),
        };
        chain.equalizer.run(&wanted.bands, pcm);
        chain.night.run(wanted.night, pcm);
        seen(pcm);
        let volume = std::mem::replace(&mut self.volume, wanted.volume);
        if (volume, wanted.volume) != (1.0, 1.0) {
            ramp(pcm, format.channels, volume, wanted.volume);
        }
        chain.limiter.run(limit, pcm);
    }
}

/// Smoothly from one strength to another, so that there is no click.
pub fn ramp(pcm: &mut [f32], channels: usize, from: f32, to: f32) {
    let count = (pcm.len() / channels) as f32;
    for (n, frame) in pcm.chunks_mut(channels).enumerate() {
        let now = from + (to - from) * n as f32 / count;
        frame.iter_mut().for_each(|v| *v *= now);
    }
}

/// One step closer to the target, which is reached in `FADE`.
fn step(now: f32, target: bool, rate: u32) -> f32 {
    let by = (1.0 / (FADE * f64::from(rate))) as f32;
    if target { (now + by).min(1.0) } else { (now - by).max(0.0) }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FORMAT: Format = Format { rate: 48_000, channels: 2 };

    fn tone(count: usize, hz: f64, level: f64) -> Vec<f32> {
        (0..count).flat_map(|n| [(level * (n as f64 * hz * std::f64::consts::TAU / 48_000.0).sin()) as f32; 2]).collect()
    }

    /// The largest difference from the neighbor, which reveals clicks.
    fn jump(pcm: &[f32]) -> f32 {
        pcm.windows(5).map(|w| (w[4] - 2.0 * w[2] + w[0]).abs()).fold(0.0, f32::max)
    }

    #[test]
    fn inget_valt_ror_ingenting() {
        let right = tone(48_000, 440.0, 0.9);
        let mut effects = Effects::new(1.0);
        let mut pcm = right.clone();
        pcm.chunks_mut(2 * 777).for_each(|part| effects.run(FORMAT, &Wanted::default(), part, |_| ()));
        assert_eq!(pcm, right);
        // Also after something has been on and been turned off.
        let on = Wanted { bands: [6.0; 10], night: true, volume: 1.5 };
        effects.run(FORMAT, &on, &mut tone(24_000, 440.0, 0.5), |_| ());
        effects.run(FORMAT, &Wanted::default(), &mut tone(96_000, 440.0, 0.5), |_| ());
        let mut pcm = right.clone();
        effects.run(FORMAT, &Wanted::default(), &mut pcm, |_| ());
        assert_eq!(pcm, right);
    }

    #[test]
    fn en_andring_mitt_i_knapper_inte() {
        let quiet = Wanted::default();
        let mut low = quiet;
        (low.bands[0], low.bands[5]) = (12.0, -12.0);
        let ways = [low, Wanted { bands: [12.0; 10], ..quiet }, Wanted { night: true, ..quiet }, Wanted { volume: 2.0, ..quiet }, Wanted { volume: 0.0, ..quiet }];
        for (n, way) in ways.iter().enumerate() {
            let mut effects = Effects::new(1.0);
            let mut pcm = tone(192_000, 100.0, 0.3);
            for (k, part) in pcm.chunks_mut(2 * 1024).enumerate() {
                // On and off several times a second, as when someone drags the controls.
                effects.run(FORMAT, if k / 10 % 2 == 1 { way } else { &quiet }, part, |_| ());
            }
            // The tone itself bends this much when it is at its strongest.
            let own = jump(&tone(48_000, 100.0, 1.2));
            println!("{n}: {} mot {own}", jump(&pcm));
            // A jump that is 60 dB below full scale is not heard next to the tone.
            assert!(jump(&pcm) < 0.001, "{n}: {} mot {own}", jump(&pcm));
        }
    }

    #[test]
    fn hog_volym_klipper_inte() {
        let mut effects = Effects::new(4.0);
        let wanted = Wanted { bands: [12.0; 10], volume: 4.0, ..Wanted::default() };
        let mut pcm: Vec<f32> = tone(96_000, 50.0, 0.9).iter().zip(tone(96_000, 3333.0, 0.1)).map(|(a, b)| a + b).collect();
        pcm.chunks_mut(2 * 500).for_each(|part| effects.run(FORMAT, &wanted, part, |_| ()));
        let peak = pcm.iter().fold(0.0f32, |m, v| m.max(v.abs()));
        let flat = pcm.windows(3).filter(|w| w[0].abs() > 0.95 && w[0] == w[2]).count();
        println!("topp {peak}, {flat} platta prov");
        assert!((0.9..=1.0).contains(&peak) && flat < 20);
    }
}
