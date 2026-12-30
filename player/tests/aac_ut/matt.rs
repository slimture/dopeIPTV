//! Measures how well an encoded sound resembles the original, with a simple model of
//! the ear of our own, which is not the one the encoder uses.
use super::ljuden::RATE;
use std::f32::consts::PI;

/// The level of each frequency in a window, with an ordinary FFT.
fn spectrum(part: impl Iterator<Item = f32>, size: usize) -> Vec<f32> {
    let mut re: Vec<f32> = part.take(size).enumerate().map(|(n, x)| x * (0.5 - 0.5 * (2.0 * PI * n as f32 / size as f32).cos())).collect();
    re.resize(size, 0.0);
    let mut im = vec![0.0; size];
    let bits = size.trailing_zeros();
    for n in 0..size {
        let other = n.reverse_bits() >> (usize::BITS - bits);
        if other > n {
            re.swap(n, other);
        }
    }
    let mut half = 1;
    while half < size {
        for k in 0..half {
            let (s, c) = (-PI * k as f32 / half as f32).sin_cos();
            for a in (k..size).step_by(2 * half) {
                let b = a + half;
                let (r, i) = (re[b] * c - im[b] * s, re[b] * s + im[b] * c);
                (re[b], im[b], re[a], im[a]) = (re[a] - r, im[a] - i, re[a] + r, im[a] + i);
            }
        }
        half *= 2;
    }
    (0..size / 2).map(|k| (re[k] * re[k] + im[k] * im[k]) / size as f32).collect()
}

const BANDS: usize = 24;

fn bark(hz: f32) -> f32 {
    26.81 * hz / (1960.0 + hz) - 0.53
}

fn bands(power: &[f32]) -> [f32; BANDS] {
    let mut out = [0.0; BANDS];
    for (k, p) in power.iter().enumerate() {
        let hz = (k as f32 + 0.5) * RATE as f32 / 2.0 / power.len() as f32;
        out[(bark(hz).max(0.0) as usize).min(BANDS - 1)] += p;
    }
    out
}

pub struct Report {
    /// The level of the noise against the original in each band, in dB.
    pub noise: [f32; BANDS],
    /// How far above what is masked the noise reaches, in dB: on average over the bands, and in
    /// the worst twentieth of all windows and bands.
    pub heard: f32,
    pub worst: f32,
    /// The same thing with short windows, where noise before a hit shows.
    pub early: f32,
}

/// Noise against what is masked, for each window and band.
fn over(right: &[f32], ours: &[f32], size: usize) -> Vec<f32> {
    let mut all = Vec::new();
    let mut before = [0.0; BANDS];
    for from in (0..right.len().min(ours.len()) - size).step_by(size / 2) {
        let own = bands(&spectrum(right[from..].iter().copied(), size));
        let error = bands(&spectrum(right[from..].iter().zip(&ours[from..]).map(|(a, b)| a - b), size));
        for b in 0..BANDS {
            // The neighbors mask: 25 dB per band downwards and 10 upwards. And what just sounded.
            let near = (0..BANDS).map(|o| own[o] * 10f32.powf(if o > b { -2.5 } else { -1.0 } * o.abs_diff(b) as f32)).sum::<f32>();
            let hides = near.max(before[b] * 0.3);
            before[b] = hides;
            // About 13 dB below what masks it, and never below the quietest that can be heard.
            all.push(10.0 * (error[b] / (hides * 0.05 + 2e-9) + 1e-4).log10());
        }
    }
    all
}

fn mean(all: &[f32]) -> f32 {
    all.iter().sum::<f32>() / all.len().max(1) as f32
}

/// `ours` in the same position as `right`, both with two interleaved channels.
pub fn compare(right: &[f32], ours: &[f32]) -> Report {
    let side = |pcm: &[f32], n: usize| pcm.iter().skip(n).step_by(2).copied().collect::<Vec<f32>>();
    let pairs = [0, 1].map(|n| (side(right, n), side(ours, n)));
    let (mut own, mut error) = ([1e-12f32; BANDS], [1e-12f32; BANDS]);
    for (a, b) in &pairs {
        for from in (0..a.len().min(b.len()) - 2048).step_by(1024) {
            let own_ = bands(&spectrum(a[from..].iter().copied(), 2048));
            let error_ = bands(&spectrum(a[from..].iter().zip(&b[from..]).map(|(a, b)| a - b), 2048));
            (0..BANDS).for_each(|n| {
                own[n] += own_[n];
                error[n] += error_[n];
            });
        }
    }
    let mut long: Vec<f32> = pairs.iter().flat_map(|(a, b)| over(a, b, 2048)).collect();
    let heard = mean(&long);
    long.sort_by(f32::total_cmp);
    let mut short: Vec<f32> = pairs.iter().flat_map(|(a, b)| over(a, b, 256)).collect();
    short.sort_by(f32::total_cmp);
    let top = |all: &[f32]| mean(&all[all.len() - all.len() / 20..]);
    Report { noise: std::array::from_fn(|n| 10.0 * (error[n] / own[n]).log10()), heard, worst: top(&long), early: top(&short) }
}
