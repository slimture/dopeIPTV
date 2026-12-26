//! Från frekvens till ljud (6.9), via en komplex FFT i en fjärdedels längd.
use std::f32::consts::TAU;

struct Fft {
    size: usize,
    order: Vec<usize>,
    /// Vridningarna för varje steg, efter varandra.
    twiddles: Vec<(f32, f32)>,
    /// Vridningen före och efter.
    turn: Vec<(f32, f32)>,
}

impl Fft {
    fn new(size: usize) -> Self {
        let bits = size.trailing_zeros();
        let mut twiddles = Vec::new();
        let mut half = 1;
        while half < size {
            twiddles.extend((0..half).map(|k| angle(k as f64 / (2 * half) as f64)));
            half *= 2;
        }
        Self {
            size,
            order: (0..size).map(|i| i.reverse_bits() >> (usize::BITS - bits)).collect(),
            twiddles,
            turn: (0..size)
                .map(|k| angle((8 * k + 1) as f64 / (32 * size) as f64))
                .map(|(c, s)| (-c, -s))
                .collect(),
        }
    }

    /// `step` 2 tar varannan koefficient, för de korta blocken.
    fn run(&self, input: &[f32], step: usize, re: &mut [f32], im: &mut [f32]) {
        let n = self.size;
        let (re, im) = (&mut re[..n], &mut im[..n]);
        for (k, (&(c, s), &to)) in self.turn.iter().zip(&self.order).enumerate() {
            let a = input[(2 * n - 1 - 2 * k) * step];
            let b = input[2 * k * step];
            re[to] = a * c - b * s;
            im[to] = b * c + a * s;
        }
        let mut half = 1;
        while half < n {
            let twiddles = &self.twiddles[half - 1..2 * half - 1];
            for (re, im) in re.chunks_exact_mut(2 * half).zip(im.chunks_exact_mut(2 * half)) {
                let (re0, re1) = re.split_at_mut(half);
                let (im0, im1) = im.split_at_mut(half);
                for i in 0..half {
                    let (c, s) = twiddles[i];
                    let r = re1[i] * c - im1[i] * s;
                    let j = im1[i] * c + re1[i] * s;
                    re1[i] = re0[i] - r;
                    im1[i] = im0[i] - j;
                    re0[i] += r;
                    im0[i] += j;
                }
            }
            half *= 2;
        }
        for (i, &(c, s)) in self.turn.iter().enumerate() {
            (re[i], im[i]) = (re[i] * c - im[i] * s, im[i] * c + re[i] * s);
        }
    }
}

fn angle(turns: f64) -> (f32, f32) {
    let (s, c) = (turns * std::f64::consts::TAU).sin_cos();
    (c as f32, s as f32)
}

pub struct Transform {
    long: Fft,
    short: Fft,
    /// Första halvan; den andra är dess spegelbild.
    pub window: [f32; 256],
}

impl Transform {
    pub fn new() -> Self {
        // Standardens tabell 6.33 är ett Kaiser-Bessel-fönster med alfa 5.
        let bessel = |x: f64| {
            let mut term = 1.0;
            (1..50).fold(1.0, |sum, k| {
                term *= (x / 2.0 / k as f64).powi(2);
                sum + term
            })
        };
        let kernel: Vec<f64> = (0..=256)
            .map(|n| bessel(5.0 * f64::from(TAU) / 2.0 * (1.0 - (n as f64 / 128.0 - 1.0).powi(2)).sqrt()))
            .collect();
        let total: f64 = kernel.iter().sum();
        let mut sum = 0.0;
        let window = std::array::from_fn(|n| {
            sum += kernel[n];
            (sum / total).sqrt() as f32
        });
        Self { long: Fft::new(128), short: Fft::new(64), window }
    }

    /// 256 koefficienter blir 256 prov, som skrivs på var `stride`:e plats.
    pub fn run(
        &self, input: &[f32], short: bool, gain: f32, delay: &mut [f32; 256], out: &mut [f32], stride: usize,
    ) {
        let w = &self.window;
        let (mut re, mut im) = ([0.0; 128], [0.0; 128]);
        let mut x = [0.0f32; 512];
        if short {
            let (mut re2, mut im2) = ([0.0; 64], [0.0; 64]);
            self.short.run(input, 2, &mut re, &mut im);
            self.short.run(&input[1..], 2, &mut re2, &mut im2);
            for n in 0..64 {
                x[2 * n] = -im[n];
                x[2 * n + 1] = re[63 - n];
                x[128 + 2 * n] = -re[n];
                x[128 + 2 * n + 1] = im[63 - n];
                x[256 + 2 * n] = -re2[n];
                x[256 + 2 * n + 1] = im2[63 - n];
                x[384 + 2 * n] = im2[n];
                x[384 + 2 * n + 1] = -re2[63 - n];
            }
        } else {
            self.long.run(input, 1, &mut re, &mut im);
            for n in 0..64 {
                x[2 * n] = -im[64 + n];
                x[2 * n + 1] = re[63 - n];
                x[128 + 2 * n] = -re[n];
                x[128 + 2 * n + 1] = im[127 - n];
                x[256 + 2 * n] = -re[64 + n];
                x[256 + 2 * n + 1] = im[63 - n];
                x[384 + 2 * n] = im[n];
                x[384 + 2 * n + 1] = -re[127 - n];
            }
        }
        for n in 0..256 {
            out[n * stride] = 2.0 * (x[n] * gain * w[n] + delay[n]);
            delay[n] = x[256 + n] * gain * w[255 - n];
        }
    }
}
