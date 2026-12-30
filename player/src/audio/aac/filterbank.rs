//! From spectrum to audio: inverse MDCT, windows and overlap.
use super::dct::{Dct4, Work};
use std::f64::consts::PI;
use std::sync::OnceLock;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Sequence {
    Long,
    Start,
    Short,
    Stop,
}

struct Shared {
    long: Dct4,
    short: Dct4,
    /// Rising window halves: sine and Kaiser-Bessel.
    long_windows: [Vec<f32>; 2],
    short_windows: [Vec<f32>; 2],
}

fn sine(half: usize) -> Vec<f32> {
    (0..half).map(|n| (PI / (2 * half) as f64 * (n as f64 + 0.5)).sin() as f32).collect()
}

fn kaiser(half: usize, alpha: f64) -> Vec<f32> {
    // Bessel's function of order zero, as a series.
    let bessel = |x: f64| {
        let (mut sum, mut term, mut k) = (1.0, 1.0, 1.0);
        while term > sum * 1e-17 {
            term *= (x / 2.0 / k) * (x / 2.0 / k);
            sum += term;
            k += 1.0;
        }
        sum
    };
    let middle = half as f64 / 2.0;
    let kernel: Vec<f64> = (0..=half)
        .map(|p| bessel(PI * alpha * (1.0 - ((p as f64 - middle) / middle).powi(2)).max(0.0).sqrt()))
        .collect();
    let total: f64 = kernel.iter().sum();
    let mut sum = 0.0;
    kernel[..half]
        .iter()
        .map(|k| {
            sum += k;
            (sum / total).sqrt() as f32
        })
        .collect()
}

fn shared() -> &'static Shared {
    static SHARED: OnceLock<Shared> = OnceLock::new();
    // 2/N from the standard, and from 16-bit levels to -1..1.
    SHARED.get_or_init(|| Shared {
        long: Dct4::new(1024, 1.0 / 1024.0 / 32768.0),
        short: Dct4::new(128, 1.0 / 128.0 / 32768.0),
        long_windows: [sine(1024), kaiser(1024, 4.0)],
        short_windows: [sine(128), kaiser(128, 6.0)],
    })
}

/// Unfolds half of the result to the whole window, which is mirrored.
fn unfold(d: &[f32], x: &mut [f32]) {
    let m = d.len();
    let h = m / 2;
    x[..h].copy_from_slice(&d[h..]);
    for (x, d) in x[h..h + m].iter_mut().zip(d.iter().rev()) {
        *x = -d;
    }
    for (x, d) in x[h + m..].iter_mut().zip(&d[..h]) {
        *x = -d;
    }
}

/// Folds the window to half, the opposite of `unfold`.
fn fold(x: &[f32], d: &mut [f32]) {
    let m = d.len();
    let h = m / 2;
    for (d, (a, b)) in d[h..].iter_mut().zip(x[..h].iter().zip(x[h..m].iter().rev())) {
        *d = a - b;
    }
    for (d, (a, b)) in d[..h].iter_mut().zip(x[m..h + m].iter().rev().zip(&x[h + m..])) {
        *d = -a - b;
    }
}

/// From 2048 samples to spectrum. Backwards it becomes the sine part instead, if
/// every other value changes sign. The windows rise like `old` and fall like `shape`.
pub struct Analysis {
    long: Dct4,
    short: Dct4,
    block: Vec<f32>,
    work: Work,
}

impl Analysis {
    pub fn new() -> Self {
        Self { long: Dct4::new(1024, 2.0 * 32768.0), short: Dct4::new(128, 2.0 * 32768.0), block: vec![0.0; 2048], work: Work::default() }
    }

    pub fn run(&mut self, pcm: &[f32], sequence: Sequence, [old, shape]: [usize; 2], backwards: bool, spectrum: &mut [f32]) {
        let s = shared();
        let mut one = |pcm: &[f32], dct: &Dct4, rise: &dyn Fn(usize) -> f32, fall: &dyn Fn(usize) -> f32, out: &mut [f32]| {
            let half = out.len();
            let x = &mut self.block[..2 * half];
            let (up, down) = x.split_at_mut(half);
            up.iter_mut().zip(pcm).enumerate().for_each(|(n, (x, p))| *x = p * rise(n));
            down.iter_mut().zip(&pcm[half..]).enumerate().for_each(|(n, (x, p))| *x = p * fall(half - 1 - n));
            if backwards {
                x.reverse();
            }
            fold(x, out);
            dct.run(out, &mut self.work);
        };
        if sequence == Sequence::Short {
            for (w, out) in spectrum.chunks_exact_mut(128).enumerate() {
                let rise = &s.short_windows[if w == 0 { old } else { shape }];
                one(&pcm[448 + 128 * w..], &self.short, &|n| rise[n], &|n| s.short_windows[shape][n], out);
            }
            return;
        }
        // A short window in the middle of the half, with zeros before and ones after.
        let narrow = |window: &[f32], n: usize| if n < 448 { 0.0 } else { window.get(n - 448).copied().unwrap_or(1.0) };
        let edge = |narrowed: bool, shape: usize| move |n: usize| if narrowed { narrow(&s.short_windows[shape], n) } else { s.long_windows[shape][n] };
        one(pcm, &self.long, &edge(sequence == Sequence::Stop, old), &edge(sequence == Sequence::Start, shape), spectrum);
    }
}

/// What a channel remembers between the frames.
#[derive(Clone)]
pub struct Filterbank {
    overlap: Vec<f32>,
    shape: usize,
    block: Vec<f32>,
    work: Work,
}

impl Filterbank {
    pub fn new() -> Self {
        Self { overlap: vec![0.0; 1024], shape: 0, block: vec![0.0; 2048], work: Work::default() }
    }

    /// `spectrum` is used as scratch memory.
    pub fn run(&mut self, spectrum: &mut [f32], sequence: Sequence, shape: usize, out: &mut [f32]) {
        let s = shared();
        let old = std::mem::replace(&mut self.shape, shape);
        let x = &mut self.block[..];
        if sequence == Sequence::Short {
            x.fill(0.0);
            let mut part = [0.0; 256];
            for (w, spectrum) in spectrum.chunks_exact_mut(128).enumerate() {
                s.short.run(spectrum, &mut self.work);
                unfold(spectrum, &mut part);
                let rise = &s.short_windows[if w == 0 { old } else { shape }];
                let fall = &s.short_windows[shape];
                let x = &mut x[448 + 128 * w..][..256];
                for n in 0..128 {
                    x[n] += part[n] * rise[n];
                    x[128 + n] += part[128 + n] * fall[127 - n];
                }
            }
        } else {
            s.long.run(spectrum, &mut self.work);
            unfold(spectrum, x);
            if sequence == Sequence::Stop {
                x[..448].fill(0.0);
                x[448..576].iter_mut().zip(&s.short_windows[old]).for_each(|(x, w)| *x *= w);
            } else {
                x[..1024].iter_mut().zip(&s.long_windows[old]).for_each(|(x, w)| *x *= w);
            }
            if sequence == Sequence::Start {
                x[1472..1600].iter_mut().zip(s.short_windows[shape].iter().rev()).for_each(|(x, w)| *x *= w);
                x[1600..].fill(0.0);
            } else {
                x[1024..].iter_mut().zip(s.long_windows[shape].iter().rev()).for_each(|(x, w)| *x *= w);
            }
        }
        for ((out, x), old) in out.iter_mut().zip(&x[..1024]).zip(&self.overlap) {
            *out = x + old;
        }
        self.overlap.copy_from_slice(&x[1024..]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// There and back gives the same audio, through all kinds of windows.
    #[test]
    fn fram_och_tillbaka() {
        use Sequence::*;
        let pcm: Vec<f32> = (0..9 * 1024).map(|i| ((i * i * 7 + 3) % 1001) as f32 / 500.0 - 1.0).collect();
        let (mut there, mut back) = (Analysis::new(), Filterbank::new());
        let (mut spectrum, mut out) = (vec![0.0; 1024], vec![0.0; 1024]);
        let mut old = 0;
        for (n, (sequence, shape)) in [(Long, 0), (Start, 1), (Short, 0), (Short, 1), (Stop, 0), (Long, 1), (Long, 0)].into_iter().enumerate() {
            there.run(&pcm[n * 1024..], sequence, [old, shape], false, &mut spectrum);
            back.run(&mut spectrum, sequence, shape, &mut out);
            old = shape;
            if n > 0 {
                let worst = out.iter().zip(&pcm[n * 1024..]).map(|(a, b)| (a - b).abs()).fold(0.0, f32::max);
                assert!(worst < 1e-5, "{n}: {worst}");
            }
        }
    }

    /// A single frequency must become the standard's formula, times the window.
    #[test]
    fn samma_som_definitionen() {
        for k in [0, 18, 57, 500, 1023] {
            let mut spectrum = vec![0.0; 1024];
            spectrum[k] = 32768.0;
            let mut bank = Filterbank::new();
            let mut out = vec![0.0; 1024];
            bank.run(&mut spectrum, Sequence::Long, 0, &mut out);
            out.extend_from_slice(&bank.overlap);
            for (n, value) in out.iter().enumerate() {
                let (n, k) = (n as f64, k as f64);
                let wave = (PI / 1024.0 * (n + 512.5) * (k + 0.5)).cos() / 1024.0;
                let exact = wave * (PI / 2048.0 * (n + 0.5)).sin();
                assert!((exact - f64::from(*value)).abs() < 1e-9, "{k} {n}: {exact} {value}");
            }
        }
    }
}
