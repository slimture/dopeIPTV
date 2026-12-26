//! Formar bruset i tiden (TNS). Ett förlopp som ändrar sig snabbt inom ramen ger
//! ett spektrum där varje värde går att förutsäga av de förra. Bara felet i den
//! förutsägelsen skrivs, och då följer bruset ljudets egen styrka.
use super::writer::Writer;
use std::f32::consts::PI;

const ORDER: usize = 12;
/// Så grovt följer filtret tiden.
const SMOOTH: f32 = 0.08;
/// Under det här formas inget, där är örat för långsamt.
const LOWEST: f32 = 1500.0;

pub struct Filter {
    steps: Vec<i32>,
    factors: Vec<f32>,
    /// Så mycket starkare blir bruset när filtret tas bort igen.
    pub gain: f32,
    pub from: usize,
    to: usize,
    /// Banden från toppen som filtret täcker, och de från toppen som inte rörs.
    length: usize,
    above: usize,
}

/// Vinkeln som ett steg betyder i strömmen, med fyra bitar.
fn reflection(step: i32) -> f32 {
    (step as f32 * PI / 2.0 / if step >= 0 { 7.5 } else { 8.5 }).sin()
}

impl Filter {
    /// Ett filter för långa fönster, om det lönar sig. `most` är banden som får formas.
    pub fn find(spectrum: &[f32], offsets: &[u16], rate: u32, most: usize) -> Option<Self> {
        let edge = |band: usize| usize::from(offsets[band]);
        let first = (0..most).find(|&b| edge(b) as f32 * rate as f32 / 2048.0 >= LOWEST)?;
        // Varje band väger lika, annars bestämmer det starkaste allt.
        let mut flat = Vec::with_capacity(1024);
        for b in first..most {
            let part = &spectrum[edge(b)..edge(b + 1)];
            let energy = part.iter().map(|x| x * x).sum::<f32>() / part.len() as f32;
            let scale = 1.0 / (energy + 1e4).sqrt();
            flat.extend(part.iter().map(|x| x * scale));
        }
        let mut alike = [0.0; ORDER + 1];
        for (lag, sum) in alike.iter_mut().enumerate() {
            *sum = flat.iter().zip(flat.get(lag..)?).map(|(a, b)| a * b).sum::<f32>();
        }
        if alike[0] < 1.0 {
            return None;
        }
        // Slätar ut förloppet, så att filtret inte ringer.
        alike.iter_mut().enumerate().for_each(|(n, a)| *a *= (-0.5 * (SMOOTH * n as f32).powi(2)).exp());
        let mut left = alike[0] * 1.001;
        let mut factors: Vec<f32> = Vec::new();
        let mut steps = Vec::new();
        for m in 0..ORDER {
            let sum: f32 = alike[m + 1] + factors.iter().enumerate().map(|(i, f)| f * alike[m - i]).sum::<f32>();
            let turn = (-sum / left).clamp(-0.99, 0.99);
            let step = ((f64::from(turn).asin() as f32) * 2.0 / PI * if turn >= 0.0 { 7.5 } else { 8.5 }).round() as i32;
            let turn = reflection(step);
            let old = factors.clone();
            factors.iter_mut().enumerate().for_each(|(i, f)| *f += turn * old[m - 1 - i]);
            factors.push(turn);
            steps.push(step);
            left *= 1.0 - turn * turn;
        }
        let used = steps.iter().rposition(|s| *s != 0)? + 1;
        steps.truncate(used);
        factors.truncate(used);
        let mut echo = vec![1.0f32];
        for _ in 0..200 {
            echo.push(-echo.iter().rev().zip(&factors).map(|(e, f)| e * f).sum::<f32>());
        }
        let gain = echo.iter().map(|e| e * e).sum();
        Some(Self { steps, factors, gain, from: edge(first), to: edge(most), length: most - first, above: offsets.len() - 1 - most })
    }

    pub fn run(&self, spectrum: &mut [f32]) {
        for at in (self.from..self.to).rev() {
            let before = spectrum[self.from..at].iter().rev().zip(&self.factors);
            spectrum[at] += before.map(|(x, f)| x * f).sum::<f32>();
        }
    }

    /// Så många bitar tar det.
    pub fn bits(&self) -> usize {
        3 + 11 * usize::from(self.above > 0) + 13 + 4 * self.steps.len()
    }

    pub fn write(&self, out: &mut Writer) {
        let skip = u32::from(self.above > 0);
        out.put(1 + skip, 2);
        out.put(1, 1); // Fyra bitar per steg.
        if skip > 0 {
            out.put((self.above as u32) << 5, 11);
        }
        out.put(self.length as u32, 6);
        out.put(self.steps.len() as u32, 5);
        out.put(0, 2); // Uppåt i frekvens, och alla bitar med.
        self.steps.iter().for_each(|&s| out.put(s as u32 & 15, 4));
    }
}
