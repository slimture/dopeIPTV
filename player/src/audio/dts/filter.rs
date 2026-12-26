//! Från band till ljud (bilaga C.3.6 och C.3.7).
use super::super::dct::Dct4;
use super::tables;

/// Så många gånger längre än antalet band filtret är.
const LENGTH: usize = 16;

/// Hela filtret ur sin första halva.
fn mirrored(half: &[f32], sign: f32) -> Vec<f32> {
    half.iter().copied().chain(half.iter().rev().map(|v| v * sign)).collect()
}

/// Det som alla kanaler har gemensamt.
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
        // Texten säger inget om nivån. Den här är uppmätt mot FFmpeg.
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

/// Filtret för basen när det förlustfria ska läggas till den. Det är skarpare än
/// det i bilaga D.8, och texten nämner det inte. Formen är mätt på vad
/// FFmpeg ger ut och beskriven med sex svängningar, på 1,3e-4 när.
fn residual() -> Vec<f32> {
    const WAVES: [f64; 6] = [0.124_999, 0.250_381, 0.220_486, 0.122_881, 0.029_633, 0.001_508];
    let at = |n: usize| {
        let angle = std::f64::consts::TAU * (n as f64 - 255.5) / 512.0;
        let sum: f64 = WAVES.iter().enumerate().map(|(m, a)| a * (m as f64 * angle).cos()).sum();
        // De yttersta är dubbelt så stora.
        if n == 0 || n == 511 { 2.0 * sum } else { sum }
    };
    (0..512).map(|n| at(n) as f32).collect()
}

/// En kanals minne för `N` band. Det nyaste ligger först, från `at`.
pub struct Synthesis<const N: usize> {
    past: Vec<f32>,
    at: usize,
}

impl<const N: usize> Synthesis<N> {
    pub fn new() -> Self {
        Self { past: vec![0.0; 4 * LENGTH * N], at: 3 * LENGTH * N }
    }

    /// Ett tal ur varje band blir lika många prov.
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

/// Baskanalen sänds med vart 64:e eller vart 128:e prov.
pub struct Bass {
    past: [f32; 8],
    double: [f32; 3],
}

impl Bass {
    pub fn new() -> Self {
        Self { past: [0.0; 8], double: [0.0; 3] }
    }

    /// Till dubbla takten (tabell 6-11).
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
        // Filtret för 128 är samma som för 64 men dubbelt så starkt, och når över färre värden.
        let strength = times as f32 / 64.0;
        let filter = if residual { &shared.residual } else { &shared.bass };
        for k in 0..times {
            let taps = filter[k..].iter().step_by(times);
            out.push(taps.zip(&self.past).map(|(f, v)| f * v).sum::<f32>() * strength);
        }
    }
}
