//! Fast cosine transform of type IV. Both AAC's filterbank and SBR's
//! frequency bands are converted to it.
use std::f64::consts::PI;

/// X[k] = scale * sum x[n] cos(pi/M (n + 1/2)(k + 1/2))
pub struct Dct4 {
    size: usize,
    twist: Vec<(f32, f32)>,
    /// Rotations for each step of the FFT, one after another.
    turns: Vec<(f32, f32)>,
    scale: f32,
}

/// Scratch memory, so that nothing needs to be created for each block.
#[derive(Clone, Default)]
pub struct Work([Vec<f32>; 4]);

fn turn(angle: f64) -> (f32, f32) {
    (angle.cos() as f32, angle.sin() as f32)
}

impl Dct4 {
    pub fn new(size: usize, scale: f32) -> Self {
        assert!(size.is_power_of_two() && size >= 4);
        let twist = (0..size / 2).map(|n| turn(-PI * (8 * n + 1) as f64 / (8 * size) as f64)).collect();
        let mut turns = Vec::new();
        let mut n = size / 2;
        while n > 1 {
            turns.extend((0..n / 2).map(|p| turn(-2.0 * PI * p as f64 / n as f64)));
            n /= 2;
        }
        Self { size, twist, turns, scale }
    }

    pub fn run(&self, data: &mut [f32], work: &mut Work) {
        let (size, half) = (self.size, self.size / 2);
        let data = &mut data[..size];
        for w in &mut work.0 {
            w.resize(half, 0.0);
        }
        let [re, im, re2, im2] = &mut work.0;
        for (n, &(c, s)) in self.twist.iter().enumerate() {
            let (a, b) = (data[2 * n], data[size - 1 - 2 * n]);
            re[n] = a * c - b * s;
            im[n] = a * s + b * c;
        }
        // Stockham's FFT: every step writes in order, so nothing needs to be reordered.
        let (mut n, mut stride, mut turns) = (half, 1, &self.turns[..]);
        let (mut re, mut im, mut re2, mut im2) = (re, im, re2, im2);
        while n > 1 {
            let m = n / 2;
            let (now, rest) = turns.split_at(m);
            turns = rest;
            let (ar, br) = re.split_at(half / 2);
            let (ai, bi) = im.split_at(half / 2);
            for (p, &(c, s)) in now.iter().enumerate() {
                let r = p * stride..(p + 1) * stride;
                let (ar, br, ai, bi) = (&ar[r.clone()], &br[r.clone()], &ai[r.clone()], &bi[r]);
                let (or, qr) = re2[2 * p * stride..2 * (p + 1) * stride].split_at_mut(stride);
                let (oi, qi) = im2[2 * p * stride..2 * (p + 1) * stride].split_at_mut(stride);
                for q in 0..stride {
                    let (dr, di) = (ar[q] - br[q], ai[q] - bi[q]);
                    or[q] = ar[q] + br[q];
                    oi[q] = ai[q] + bi[q];
                    qr[q] = dr * c - di * s;
                    qi[q] = dr * s + di * c;
                }
            }
            std::mem::swap(&mut re, &mut re2);
            std::mem::swap(&mut im, &mut im2);
            n = m;
            stride *= 2;
        }
        for (k, &(c, s)) in self.twist.iter().enumerate() {
            data[2 * k] = (re[k] * c - im[k] * s) * self.scale;
            data[size - 1 - 2 * k] = -(re[k] * s + im[k] * c) * self.scale;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn samma_som_definitionen() {
        for size in [4, 32, 64, 128, 1024] {
            let input: Vec<f32> = (0..size).map(|i| ((i * i * 7 + 3) % 101) as f32 / 50.0 - 1.0).collect();
            let mut fast = input.clone();
            Dct4::new(size, 0.5).run(&mut fast, &mut Work::default());
            for (k, value) in fast.iter().enumerate() {
                let exact: f64 = (0..size)
                    .map(|n| f64::from(input[n]) * (PI / size as f64 * (n as f64 + 0.5) * (k as f64 + 0.5)).cos())
                    .sum();
                assert!((exact * 0.5 - f64::from(*value)).abs() < 1e-5, "{size} {k}: {exact} {value}");
            }
        }
    }
}
