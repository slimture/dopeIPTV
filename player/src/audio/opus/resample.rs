//! Från 8, 12 eller 16 kHz till 48. Fördröjningen är bestämd (RFC 6716, tabell
//! 54), för annars stämmer inte SILK med CELT. Den är för kort för ett brant
//! symmetriskt filter, så första fördubblingen görs med två kedjor av
//! allpassfilter och resten med ett filter som har just den fördröjning som är kvar.
use std::f64::consts::PI;

const STAGES: usize = 3;
/// Tal in per tal ut i det andra filtret.
const SPAN: usize = 12;

pub struct Resampler {
    /// Andra filtrets steg uppåt och nedåt.
    up: usize,
    down: usize,
    taps: Vec<f32>,
    chains: [[f32; STAGES]; 2],
    /// Förra värdet in till varje steg, och ut ur det sista.
    memory: [[[f32; 2]; STAGES + 1]; 2],
    /// Äldre tal som ligger först i historien mellan paketen.
    kept: usize,
    history: Vec<[f32; 2]>,
}

/// Allpassfiltren i ett elliptiskt halvbandsfilter. `transition` är bredden
/// på övergången, som del av takten ut.
fn half_band(transition: f64) -> [f64; 2 * STAGES] {
    let k = ((1.0 - 2.0 * transition) * PI / 4.0).tan().powi(2);
    let root = (1.0 - k * k).powf(0.25);
    let e = 0.5 * (1.0 - root) / (1.0 + root);
    let q = e + 2.0 * e.powi(5) + 15.0 * e.powi(9) + 150.0 * e.powi(13);
    std::array::from_fn(|i| {
        let angle = (i + 1) as f64 * PI / (4 * STAGES + 1) as f64;
        let sign = |n: i32| if n % 2 == 0 { 1.0 } else { -1.0 };
        let above: f64 = (0..6).map(|n| sign(n) * q.powi(n * (n + 1)) * ((2 * n + 1) as f64 * angle).sin()).sum();
        let below: f64 = (1..6).map(|n| sign(n) * q.powi(n * n) * ((2 * n) as f64 * angle).cos()).sum();
        let w = (2.0 * q.powf(0.25) * above / (1.0 + 2.0 * below)).powi(2);
        let r = ((1.0 - w * k) * (1.0 - w / k)).sqrt() / (1.0 + w);
        (1.0 - r) / (1.0 + r)
    })
}

fn sine_over(x: f64, k: f64) -> f64 {
    if k.abs() < 1e-9 { x } else { (x * k).sin() / k }
}

/// Filtret som ligger närmast en ren fördröjning, i minsta kvadrat.
fn design(length: usize, factor: usize, delay: f64) -> Vec<f32> {
    let pass = 0.6 * PI / factor as f64;
    let stop = 2.0 * PI / factor as f64 - pass;
    let row = |k: usize| {
        let extra = if k == 0 { 1e-7 } else { 0.0 };
        sine_over(pass, k as f64) + sine_over(PI, k as f64) - sine_over(stop, k as f64) + extra
    };
    let goal = |i: usize| sine_over(pass, i as f64 - delay);
    // Levinsons metod: lösningen växer med en rad i taget.
    let (mut x, mut a) = (vec![goal(0) / row(0)], vec![1.0]);
    let mut error = row(0);
    for n in 1..length {
        let reflection = -(0..n).map(|k| a[k] * row(n - k)).sum::<f64>() / error;
        a.push(0.0);
        let old = a.clone();
        (1..=n).for_each(|k| a[k] = old[k] + reflection * old[n - k]);
        error *= 1.0 - reflection * reflection;
        let missing = goal(n) - (0..n).map(|k| x[k] * row(n - k)).sum::<f64>();
        x.push(0.0);
        (0..=n).for_each(|k| x[k] += missing / error * a[n - k]);
    }
    x.iter().map(|x| (x * factor as f64) as f32).collect()
}

impl Resampler {
    pub fn new(rate: usize) -> Self {
        let (delay, up, down) = match rate {
            8 => (0.538, 3, 1),
            12 => (0.692, 2, 1),
            _ => (0.706, 3, 2),
        };
        let all = half_band(0.07);
        // Så mycket fördröjer kedjorna låga frekvenser, i tal vid dubbla takten.
        let used = 0.5 + all.iter().map(|a| (1.0 - a) / (1.0 + a)).sum::<f64>();
        let left = delay * 2.0 * rate as f64 - used;
        // Hela steg tas av att historien börjar längre bak.
        let kept = SPAN - 1 + (left - SPAN as f64 / 2.0).max(0.0) as usize;
        let left = (left - (kept + 1 - SPAN) as f64) * up as f64;
        let chains = std::array::from_fn(|c| std::array::from_fn(|i| all[2 * i + c] as f32));
        let taps = design(SPAN * up, up, left);
        Self { up, down, taps, chains, memory: Default::default(), kept, history: vec![[0.0; 2]; kept] }
    }

    pub fn reset(&mut self) {
        self.memory = Default::default();
        self.history.clear();
        self.history.resize(self.kept, [0.0; 2]);
    }

    /// Lägger ljudet till `out`, som har en eller två kanaler.
    pub fn add(&mut self, input: &[[f32; 2]], out: &mut [f32], channels: usize) {
        for x in input {
            for (chain, memory) in self.chains.iter().zip(&mut self.memory) {
                let mut value = *x;
                for i in 0..STAGES {
                    let (old_in, old_out) = (memory[i], memory[i + 1]);
                    memory[i] = value;
                    value = [0, 1].map(|c| chain[i] * (value[c] - old_out[c]) + old_in[c]);
                }
                memory[STAGES] = value;
                self.history.push(value);
            }
        }
        for (i, out) in out.chunks_exact_mut(channels).enumerate() {
            let place = i * self.down;
            let (newest, phase) = (place / self.up + SPAN - 1, place % self.up);
            let Some(old) = self.history.get(newest + 1 - SPAN..=newest) else { break };
            let mut sum = [0.0; 2];
            for (x, tap) in old.iter().rev().zip(self.taps[phase..].iter().step_by(self.up)) {
                sum[0] += x[0] * tap;
                sum[1] += x[1] * tap;
            }
            if channels == 1 {
                out[0] += 0.5 * (sum[0] + sum[1]);
            } else {
                out[0] += sum[0];
                out[1] += sum[1];
            }
        }
        self.history.drain(..2 * input.len());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Styrkan ut för en ton in, i decibel, och fördröjningen i millisekunder.
    fn tone(rate: usize, frequency: f64) -> (f64, f64) {
        let count = rate * 200;
        let input: Vec<_> = (0..count)
            .map(|n| [(2.0 * PI * frequency * n as f64 / (rate * 1000) as f64).sin() as f32; 2])
            .collect();
        let mut out = vec![0.0; count * 48 / rate];
        let mut resampler = Resampler::new(rate);
        // Uppdelningen i delar får inte märkas.
        for (input, out) in input.chunks(5 * rate).zip(out.chunks_mut(240)) {
            resampler.add(input, out, 1);
        }
        let (mut re, mut im) = (0.0, 0.0);
        let from = out.len() / 2;
        for (n, v) in out.iter().enumerate().skip(from) {
            let (sin, cos) = (2.0 * PI * frequency * n as f64 / 48000.0).sin_cos();
            re += *v as f64 * sin;
            im += *v as f64 * cos;
        }
        let half = (out.len() - from) as f64 / 2.0;
        (20.0 * (re.hypot(im) / half).log10(), -im.atan2(re) / (2.0 * PI * frequency) * 1000.0)
    }

    #[test]
    fn jamn_styrka_och_ratt_fordrojning() {
        for (rate, delay) in [(8, 0.538), (12, 0.692), (16, 0.706)] {
            for part in [0.01, 0.1, 0.4, 0.7, 0.85] {
                let (level, _) = tone(rate, part * rate as f64 * 500.0);
                assert!(level.abs() < 0.05, "{rate} kHz vid {part}: {level} dB");
            }
            let (_, measured) = tone(rate, 100.0);
            assert!((measured - delay).abs() < 0.003, "{rate} kHz: {measured} ms");
        }
    }
}
