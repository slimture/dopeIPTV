//! From bands to audio (annexes C.3.6 and C.3.7).
use super::super::dct::Dct4;
use super::tables;

/// The filter is this many times longer than the number of bands.
const LENGTH: usize = 16;

/// The whole filter from its first half.
fn mirrored(half: &[f32], sign: f32) -> Vec<f32> {
    half.iter().copied().chain(half.iter().rev().map(|v| v * sign)).collect()
}

/// What all channels have in common.
pub struct Shared {
    narrow: Dct4,
    exact: Vec<f32>,
    near: Vec<f32>,
    broad: Dct4,
    wide: Vec<f32>,
    bass: Vec<f32>,
    residual: Vec<f32>,
}

impl Shared {
    pub fn new() -> Self {
        // The text says nothing about the level. This one is measured against FFmpeg.
        let level = 32.0 * std::f32::consts::SQRT_2;
        Self {
            narrow: Dct4::new(32, level),
            exact: mirrored(&tables::EXACT, -1.0),
            near: mirrored(&tables::NEAR, -1.0),
            broad: Dct4::new(64, 2.0 * level),
            wide: mirrored(&tables::WIDE, -1.0),
            bass: mirrored(&tables::BASS, 1.0),
            residual: residual(),
        }
    }
}

/// The filter for the bass when the lossless part is to be added to it. It is sharper than
/// the one in annex D.8, and the text does not mention it. The shape is measured on what
/// FFmpeg outputs and described with six oscillations, to within 1.3e-4.
fn residual() -> Vec<f32> {
    const WAVES: [f64; 6] = [0.124_999, 0.250_381, 0.220_486, 0.122_881, 0.029_633, 0.001_508];
    let at = |n: usize| {
        let angle = std::f64::consts::TAU * (n as f64 - 255.5) / 512.0;
        let sum: f64 = WAVES.iter().enumerate().map(|(m, a)| a * (m as f64 * angle).cos()).sum();
        // The outermost ones are twice as large.
        if n == 0 || n == 511 { 2.0 * sum } else { sum }
    };
    (0..512).map(|n| at(n) as f32).collect()
}

/// A channel's memory for `N` bands. The newest is first, from `at`.
pub struct Synthesis<const N: usize> {
    past: Vec<f32>,
    at: usize,
}

impl<const N: usize> Synthesis<N> {
    pub fn new() -> Self {
        Self { past: vec![0.0; 4 * LENGTH * N], at: 3 * LENGTH * N }
    }

    /// One number from each band becomes equally many samples.
    pub fn run(&mut self, shared: &mut Shared, exact: bool, bands: &mut [f32; N]) -> [f32; N] {
        let taps = LENGTH * N;
        if self.at < N {
            self.past.copy_within(self.at..self.at + taps - N, 3 * taps + N);
            self.at = 3 * taps + N;
        }
        self.at -= N;
        if N == 32 { &mut shared.narrow } else { &mut shared.broad }.run(bands);
        self.past[self.at..self.at + N].copy_from_slice(bands);
        let past = &self.past[self.at..self.at + taps];
        let filter = match (N, exact) {
            (32, true) => &shared.exact,
            (32, false) => &shared.near,
            _ => &shared.wide,
        };
        let mut out = [0.0; N];
        for (past, filter) in past.chunks_exact(2 * N).zip(filter.chunks_exact(2 * N)) {
            let ((a, b), (f, g)) = (past.split_at(N), filter.split_at(N));
            for i in 0..N {
                out[i] += f[i] * (a[i] - a[N - 1 - i]) - g[i] * (b[i] + b[N - 1 - i]);
            }
        }
        out
    }
}

/// The bass channel is sent with every 64th or every 128th sample.
pub struct Bass {
    past: [f32; 8],
    double: [f32; 3],
}

impl Bass {
    pub fn new() -> Self {
        Self { past: [0.0; 8], double: [0.0; 3] }
    }

    /// To double the rate (table 6-11).
    pub fn double(&mut self, plane: &[f32]) -> Vec<f32> {
        let mut out = Vec::with_capacity(2 * plane.len());
        for &v in plane {
            self.double = [v, self.double[0], self.double[1]];
            let [a, b, c] = self.double;
            out.push(0.125_536_77 * (a + c) + 0.748_928_17 * b);
            out.push(0.499_999_14 * (a + b));
        }
        out
    }

    pub fn run(&mut self, shared: &Shared, value: f32, times: usize, residual: bool, out: &mut Vec<f32>) {
        self.past.copy_within(..7, 1);
        self.past[0] = value;
        // The filter for 128 is the same as for 64 but twice as strong, and spans fewer values.
        let strength = times as f32 / 64.0;
        let filter = if residual { &shared.residual } else { &shared.bass };
        for k in 0..times {
            let taps = filter[k..].iter().step_by(times);
            out.push(taps.zip(&self.past).map(|(f, v)| f * v).sum::<f32>() * strength);
        }
    }
}
