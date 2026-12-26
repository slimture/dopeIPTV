//! Fyller former med mjuka kanter. Varje linje lägger till hur stor del av
//! varje bildpunkt som ligger till höger om den.

/// Större än så är inget tecken och ingen knapp.
const MOST: f32 = 4096.0;

#[derive(Default)]
pub struct Shape {
    lines: Vec<[f32; 4]>,
}

impl Shape {
    pub fn line(&mut self, a: (f32, f32), b: (f32, f32)) {
        self.lines.push([a.0, a.1, b.0, b.1]);
    }

    /// En båge från `a` till `b`, dragen mot `bend`.
    pub fn curve(&mut self, a: (f32, f32), bend: (f32, f32), b: (f32, f32)) {
        let off = (a.0 - 2.0 * bend.0 + b.0).hypot(a.1 - 2.0 * bend.1 + b.1);
        let steps = (off.sqrt() * 2.0).ceil().clamp(1.0, 32.0);
        let mut from = a;
        for n in 1..=steps as usize {
            let t = n as f32 / steps;
            let at = |a: f32, m: f32, b: f32| (1.0 - t) * ((1.0 - t) * a + 2.0 * t * m) + t * t * b;
            let to = (at(a.0, bend.0, b.0), at(a.1, bend.1, b.1));
            self.line(from, to);
            from = to;
        }
    }

    /// En båge med två punkter som drar.
    pub fn cubic(&mut self, a: (f32, f32), p: (f32, f32), q: (f32, f32), b: (f32, f32)) {
        let bend = |a: (f32, f32), m: (f32, f32), b: (f32, f32)| (a.0 - 2.0 * m.0 + b.0).hypot(a.1 - 2.0 * m.1 + b.1);
        let steps = (bend(a, p, q).max(bend(p, q, b)).sqrt() * 3.0).ceil().clamp(1.0, 48.0);
        let mut from = a;
        for n in 1..=steps as usize {
            let t = n as f32 / steps;
            let at = |a: f32, p: f32, q: f32, b: f32| {
                let u = 1.0 - t;
                u * u * u * a + 3.0 * u * t * (u * p + t * q) + t * t * t * b
            };
            let to = (at(a.0, p.0, q.0, b.0), at(a.1, p.1, q.1, b.1));
            self.line(from, to);
            from = to;
        }
    }

    pub fn count(&self) -> usize {
        self.lines.len()
    }

    pub fn polygon(points: &[(f32, f32)]) -> Self {
        let mut shape = Self::default();
        for (n, &p) in points.iter().enumerate() {
            shape.line(p, points[(n + 1) % points.len()]);
        }
        shape
    }

    /// Vänsterkant, överkant, bredd och täckningen per bildpunkt.
    pub fn fill(&self) -> (i32, i32, usize, Vec<u8>) {
        self.fill_within(MOST)
    }

    /// Tomt om formen är större än `most` åt något håll.
    pub fn fill_within(&self, most: f32) -> (i32, i32, usize, Vec<u8>) {
        let all = |n: usize| self.lines.iter().flat_map(move |l| [l[n], l[n + 2]]);
        let (left, right) = all(0).fold((f32::MAX, f32::MIN), |(a, b), v| (a.min(v), b.max(v)));
        let (top, bottom) = all(1).fold((f32::MAX, f32::MIN), |(a, b), v| (a.min(v), b.max(v)));
        let fine = [left, right, top, bottom].iter().all(|v| v.is_finite());
        if self.lines.is_empty() || !fine || right - left > most || bottom - top > most {
            return (0, 0, 0, Vec::new());
        }
        let (left, top) = (left.floor(), top.floor());
        let width = (right - left).ceil() as usize + 1;
        let height = (bottom - top).ceil() as usize + 1;
        let mut change = vec![0f32; (width + 1) * height];
        for l in &self.lines {
            edge(&mut change, width + 1, [l[0] - left, l[1] - top, l[2] - left, l[3] - top]);
        }
        let mut cover = Vec::with_capacity(width * height);
        for row in change.chunks_exact(width + 1) {
            let mut sum = 0.0;
            cover.extend(row[..width].iter().map(|c| {
                sum += c;
                (sum.abs().min(1.0) * 255.0 + 0.5) as u8
            }));
        }
        (left as i32, top as i32, width, cover)
    }
}

fn edge(change: &mut [f32], stride: usize, [x0, y0, x1, y1]: [f32; 4]) {
    if y0 == y1 {
        return;
    }
    let (way, x0, y0, x1, y1) = if y0 < y1 { (1.0, x0, y0, x1, y1) } else { (-1.0, x1, y1, x0, y0) };
    let slope = (x1 - x0) / (y1 - y0);
    for y in y0 as usize..y1.ceil() as usize {
        let (from, to) = (y0.max(y as f32), y1.min(y as f32 + 1.0));
        let (a, b) = (x0 + (from - y0) * slope, x0 + (to - y0) * slope);
        let (a, b) = (a.min(b).max(0.0), a.max(b).max(0.0));
        // Ytan till höger om linjen, från vänster och fram till `x`.
        let area = |x: f32| {
            if x <= a {
                0.0
            } else if x < b {
                (x - a) * (x - a) / (2.0 * (b - a))
            } else {
                x - (a + b) / 2.0
            }
        };
        let row = &mut change[y * stride..][..stride];
        let mut before = 0.0;
        for x in a as usize..=(b.ceil() as usize).min(stride - 1) {
            let here = area(x as f32 + 1.0) - area(x as f32);
            row[x] += way * (to - from) * (here - before);
            before = here;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ytan_stammer() {
        // En ruta mellan bildpunkterna, åt båda hållen, och en trekant.
        let square = [(1.5, 1.25), (4.0, 1.25), (4.0, 3.0), (1.5, 3.0)];
        let back: Vec<_> = square.iter().rev().copied().collect();
        for (points, area) in [
            (&square[..], 2.5 * 1.75),
            (&back, 2.5 * 1.75),
            (&[(0.0, 0.0), (10.0, 5.0), (0.0, 10.0)], 50.0),
            (&[(-3.0, -7.0), (17.0, -6.0), (4.0, 9.0)], 156.5),
        ] {
            let (_, _, _, cover) = Shape::polygon(points).fill();
            let sum = cover.iter().map(|&c| f32::from(c)).sum::<f32>() / 255.0;
            assert!((sum - area).abs() < 0.1, "{sum} i stället för {area}");
        }
        let (left, top, width, cover) = Shape::polygon(&square).fill();
        assert_eq!((left, top), (1, 1));
        assert_eq!((cover[0], cover[1], cover[width], cover[width + 1]), (96, 191, 128, 255));
    }
}
