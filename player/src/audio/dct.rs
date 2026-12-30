//! Cosine transform of type IV for lengths made of 2, 3 and 5. Opus and Vorbis
//! convert back from frequencies with it.
use std::f64::consts::PI;

type Pair = (f32, f32);

fn turn(angle: f64) -> Pair {
    (angle.cos() as f32, angle.sin() as f32)
}

fn times(a: Pair, b: Pair) -> Pair {
    (a.0 * b.0 - a.1 * b.1, a.0 * b.1 + a.1 * b.0)
}

struct Step {
    radix: usize,
    /// All rotations within the step, `radix` at a time.
    turns: Vec<Pair>,
    /// The rotations in a transform of length `radix`.
    roots: Vec<Pair>,
}

/// X[k] = scale * sum x[n] cos(pi/N (n + 1/2)(k + 1/2))
pub struct Dct4 {
    size: usize,
    scale: f32,
    twist: Vec<Pair>,
    steps: Vec<Step>,
    work: [Vec<Pair>; 2],
}

impl Dct4 {
    pub fn new(size: usize, scale: f32) -> Self {
        assert!(size >= 4 && size.is_multiple_of(2));
        let twist = (0..size / 2).map(|n| turn(-PI * (8 * n + 1) as f64 / (8 * size) as f64)).collect();
        let (mut left, mut steps) = (size / 2, Vec::new());
        while left > 1 {
            let radix = [4, 2, 3, 5].into_iter().find(|r| left.is_multiple_of(*r)).expect("a length made of 2, 3 and 5");
            let angle = |k: usize, j: usize, n: usize| turn(-2.0 * PI * (k * j % n) as f64 / n as f64);
            let turns = (0..left / radix).flat_map(|k| (0..radix).map(move |j| (k, j))).map(|(k, j)| angle(k, j, left));
            let roots = (0..radix).map(|j| angle(j, 1, radix)).collect();
            steps.push(Step { radix, turns: turns.collect(), roots });
            left /= radix;
        }
        Self { size, scale, twist, steps, work: [vec![(0.0, 0.0); size / 2], vec![(0.0, 0.0); size / 2]] }
    }

    pub fn run(&mut self, data: &mut [f32]) {
        let size = self.size;
        let data = &mut data[..size];
        let [now, next] = &mut self.work;
        for (n, (out, &turn)) in now.iter_mut().zip(&self.twist).enumerate() {
            *out = times((data[2 * n], data[size - 1 - 2 * n]), turn);
        }
        // Stockham's FFT: every step writes in order, so nothing needs to be reordered.
        let mut stride = 1;
        for step in &self.steps {
            let (radix, part) = (step.radix, size / 2 / step.radix);
            let blocks = next.chunks_exact_mut(radix * stride).zip(step.turns.chunks_exact(radix));
            for (k, (out, turns)) in blocks.enumerate() {
                for q in 0..stride {
                    let x = |l: usize| now[k * stride + q + l * part];
                    match radix {
                        2 => {
                            let (a, b) = (x(0), x(1));
                            out[q] = (a.0 + b.0, a.1 + b.1);
                            out[q + stride] = times((a.0 - b.0, a.1 - b.1), turns[1]);
                        }
                        4 => {
                            let (a, b, c, d) = (x(0), x(1), x(2), x(3));
                            let (s, t) = ((a.0 + c.0, a.1 + c.1), (a.0 - c.0, a.1 - c.1));
                            let (u, v) = ((b.0 + d.0, b.1 + d.1), (b.1 - d.1, d.0 - b.0));
                            out[q] = (s.0 + u.0, s.1 + u.1);
                            out[q + stride] = times((t.0 + v.0, t.1 + v.1), turns[1]);
                            out[q + 2 * stride] = times((s.0 - u.0, s.1 - u.1), turns[2]);
                            out[q + 3 * stride] = times((t.0 - v.0, t.1 - v.1), turns[3]);
                        }
                        _ => {
                            for (j, &turn) in turns.iter().enumerate() {
                                let mut sum = x(0);
                                for l in 1..radix {
                                    let v = times(x(l), step.roots[j * l % radix]);
                                    sum = (sum.0 + v.0, sum.1 + v.1);
                                }
                                out[q + j * stride] = times(sum, turn);
                            }
                        }
                    }
                }
            }
            std::mem::swap(now, next);
            stride *= radix;
        }
        for (k, (&value, &turn)) in now.iter().zip(&self.twist).enumerate() {
            let v = times(value, turn);
            data[2 * k] = v.0 * self.scale;
            data[size - 1 - 2 * k] = -v.1 * self.scale;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn samma_som_definitionen() {
        for size in [4, 6, 32, 120, 240, 480, 900, 960, 2048] {
            let input: Vec<f32> = (0..size).map(|n| ((n * n * 7 + 3 * n) % 101) as f32 / 101.0 - 0.5).collect();
            let mut fast = input.clone();
            Dct4::new(size, 0.5).run(&mut fast);
            for k in (0..size).step_by(size / 4) {
                let exact: f64 = (0..size)
                    .map(|n| input[n] as f64 * (PI / size as f64 * (n as f64 + 0.5) * (k as f64 + 0.5)).cos())
                    .sum();
                assert!((fast[k] as f64 - exact * 0.5).abs() < 1e-4, "{size} {k}: {} {}", fast[k], exact * 0.5);
            }
        }
    }
}
