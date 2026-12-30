//! Splits the audio into frequency bands over time, and back. SBR and PS work there.
use super::dct::{Dct4, Work};
use super::sbr_tables::WINDOW;
use std::f64::consts::PI;
use std::sync::OnceLock;

pub type Complex = (f32, f32);

pub fn multiply(a: Complex, b: Complex) -> Complex {
    (a.0 * b.0 - a.1 * b.1, a.0 * b.1 + a.1 * b.0)
}

pub fn turn(angle: f64) -> Complex {
    (angle.cos() as f32, angle.sin() as f32)
}

struct Shared {
    window: [f32; 640],
    small: Dct4,
    large: Dct4,
    /// Corrects the phase after the splitting.
    twist: [Complex; 32],
    /// Half a value later, so that the small audio is every other value of the large one.
    late: [Complex; 32],
}

fn shared() -> &'static Shared {
    static SHARED: OnceLock<Shared> = OnceLock::new();
    SHARED.get_or_init(|| Shared {
        window: std::array::from_fn(|n| {
            let value = (WINDOW[n.min(640 - n)] as f64 / 1e10) as f32;
            if n / 128 % 2 == 1 { -value } else { value }
        }),
        small: Dct4::new(32, 1.0),
        large: Dct4::new(64, 1.0),
        // SBR counts in 16-bit levels.
        twist: std::array::from_fn(|k| {
            let (re, im) = turn(-PI * 3.0 * (k as f64 + 0.5) / 128.0);
            (re * 65536.0, im * 65536.0)
        }),
        late: std::array::from_fn(|k| turn(-PI * (k as f64 + 0.5) / 128.0)),
    })
}

/// 32 values become 32 bands.
#[derive(Clone)]
pub struct Analysis {
    /// The newest first.
    history: [f32; 320],
    work: Work,
}

impl Analysis {
    pub fn new() -> Self {
        Self { history: [0.0; 320], work: Work::default() }
    }

    pub fn run(&mut self, samples: &[f32], out: &mut [Complex]) {
        let s = shared();
        self.history.copy_within(..288, 32);
        for (slot, value) in self.history[..32].iter_mut().rev().zip(samples) {
            *slot = *value;
        }
        let mut sums = [0.0; 64];
        for (row, part) in self.history.chunks_exact(64).enumerate() {
            for (n, (sum, value)) in sums.iter_mut().zip(part).enumerate() {
                *sum += value * s.window[2 * (row * 64 + n)];
            }
        }
        // The cosine and sine parts are each a transform over half.
        let mut even: [f32; 32] = std::array::from_fn(|n| sums[n] - sums[63 - n]);
        let mut odd: [f32; 32] = std::array::from_fn(|n| sums[31 - n] + sums[32 + n]);
        s.small.run(&mut even, &mut self.work);
        s.small.run(&mut odd, &mut self.work);
        for (k, out) in out[..32].iter_mut().enumerate() {
            let im = if k % 2 == 1 { -odd[k] } else { odd[k] };
            *out = multiply((even[k], im), s.twist[k]);
        }
    }
}

/// 64 bands become 64 values, or the 32 lowest become 32.
#[derive(Clone)]
pub struct Synthesis {
    size: usize,
    /// Ten blocks of double size, in a ring.
    history: Vec<f32>,
    head: usize,
    work: Work,
}

impl Synthesis {
    pub fn new(size: usize) -> Self {
        Self { size, history: vec![0.0; 20 * size], head: 0, work: Work::default() }
    }

    pub fn run(&mut self, bands: &[Complex], out: &mut [f32]) {
        let s = shared();
        let size = self.size;
        let mut even = [0.0; 64];
        let mut odd = [0.0; 64];
        for (k, band) in bands[..size].iter().enumerate() {
            let band = if size == 32 { multiply(*band, s.late[k]) } else { *band };
            even[k] = band.0;
            odd[size - 1 - k] = band.1;
        }
        let transform = if size == 64 { &s.large } else { &s.small };
        transform.run(&mut even[..size], &mut self.work);
        transform.run(&mut odd[..size], &mut self.work);
        self.head = (self.head + 9) % 10;
        let scale = 1.0 / 64.0 / 32768.0;
        let block = &mut self.history[self.head * 2 * size..][..2 * size];
        for n in 0..size {
            let sine = if n % 2 == 1 { -odd[n] } else { odd[n] };
            block[n] = (sine - even[n]) * scale;
            block[2 * size - 1 - n] = (sine + even[n]) * scale;
        }
        let out = &mut out[..size];
        out.fill(0.0);
        for row in 0..10 {
            let block = &self.history[(self.head + row) % 10 * 2 * size..][..2 * size];
            let part = &block[if row % 2 == 1 { size } else { 0 }..][..size];
            let window = s.window[row * 64..][..64].iter().step_by(64 / size);
            for ((out, value), window) in out.iter_mut().zip(part).zip(window) {
                *out += value * window;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Splits and puts together: the same audio, later and at double the rate.
    #[test]
    fn ljudet_kommer_tillbaka() {
        for size in [32, 64] {
            let step = size / 32;
            let wave = |n: f32| (n * 0.05 / step as f32).sin() + 0.3 * (n * 0.9 / step as f32).cos();
            let (mut analysis, mut synthesis) = (Analysis::new(), Synthesis::new(size));
            let (mut ours, mut part) = (Vec::new(), vec![0.0; size]);
            for block in 0..60 {
                let input: Vec<f32> = (0..32).map(|n| wave(((block * 32 + n) * step) as f32)).collect();
                let mut bands = [(0.0, 0.0); 64];
                analysis.run(&input, &mut bands);
                synthesis.run(&bands, &mut part);
                ours.extend_from_slice(&part);
            }
            let error =
                |delay: f32| (1000..1800).map(|n| (ours[n] - wave(n as f32 - delay)).abs()).fold(0.0, f32::max);
            let quarters = (0..2400).map(|d| d as f32 / 4.0);
            let best = quarters.min_by(|&a, &b| error(a).total_cmp(&error(b))).unwrap();
            println!("Fördröjning {best} värden, störst fel {}", error(best));
            assert!(error(best) < 4e-3);
        }
    }
}
