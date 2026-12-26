//! Spelar ljud snabbare eller långsammare med samma tonhöjd. Mellan skarvarna
//! är ljudet orört, och vid fart 1 är det bit för bit detsamma, utan fördröjning.
//!
//! Vid en skarv hoppar vi över en bit, eller spelar den igen, och glider över
//! mellan två ställen där vågen ser likadan ut. Är de för olika väntar skarven
//! på ett bättre läge.
use super::mp2::Format;

/// Långsammare och snabbare än så låter det inget vidare.
pub const SLOWEST: f64 = 0.25;
pub const FASTEST: f64 = 4.0;

/// Så lång är övergången, i sekunder.
const FADE: f64 = 0.010;
/// Så långt åt båda håll letar vi efter en likadan våg.
const SEARCH: f64 = 0.010;
/// Minst så lång är en överhoppad bit, och så lång per ändrad fart.
const LEAST: f64 = 0.015;
const PER_SPEED: f64 = 0.030;
/// Så långt bakåt finns ljudet kvar: den längsta biten med marginal.
const HISTORY: f64 = 0.070;
/// Så länge väntar vi mellan försöken, och så mycket fel tid får det bli.
const AGAIN: f64 = 0.005;
const PATIENCE: f64 = 0.012;
/// Så lika ska vågorna vara när vi har tid att vänta.
const ALIKE: f32 = 0.97;
/// Så mycket är det värt att hoppa lagom långt.
const NEARER: f32 = 0.02;
/// En mindre ändring än så är spelaren som vårdar sin reserv.
const SLIGHT: f64 = 0.1;
/// Är farten 1 igen rättas det lilla felet i tiden så här fort.
const SETTLE: f64 = 0.005;

pub struct Stretch {
    channels: usize,
    rate: f64,
    speed: f64,
    buffer: Vec<f32>,
    /// Nästa ram ut, och hur många ramar före den vi egentligen borde vara.
    at: usize,
    debt: f64,
    /// Så långt innan nästa försök.
    wait: usize,
}

impl Stretch {
    pub fn new(format: Format) -> Self {
        Self { channels: format.channels.max(1), rate: f64::from(format.rate.max(1)), speed: 1.0, buffer: Vec::new(), at: 0, debt: 0.0, wait: 0 }
    }

    /// Gäller från nästa ram ut. Går att ändra hur ofta som helst.
    pub fn set_speed(&mut self, speed: f64) {
        self.speed = if speed.is_finite() { speed.clamp(SLOWEST, FASTEST) } else { 1.0 };
    }

    /// Lägger till ljud, och skriver det som blev klart sist i `out`.
    pub fn push(&mut self, pcm: &[f32], out: &mut Vec<f32>) {
        self.buffer.extend_from_slice(pcm);
        self.run(out, false);
        let old = self.at.saturating_sub(self.frames(HISTORY));
        // Inte varje gång, för det kostar en flytt.
        if old > self.frames(HISTORY) {
            self.buffer.drain(..old * self.channels);
            self.at -= old;
        }
    }

    /// Resten, när inget mer kommer eller formatet byts.
    pub fn finish(&mut self, out: &mut Vec<f32>) {
        self.run(out, true);
        self.clear();
    }

    /// Glömmer allt, som efter en spolning.
    pub fn clear(&mut self) {
        self.buffer.clear();
        (self.at, self.debt, self.wait) = (0, 0.0, 0);
    }

    /// Hur många sekunder av det som har kommit in som inte har kommit ut, i
    /// ljudets egen tid. Ändras mjukt, även över skarvarna.
    pub fn held(&self) -> f64 {
        ((self.len() - self.at) as f64 - self.debt) / self.rate
    }

    fn len(&self) -> usize {
        self.buffer.len() / self.channels
    }

    fn frames(&self, seconds: f64) -> usize {
        (seconds * self.rate) as usize
    }

    fn copy(&mut self, count: usize, out: &mut Vec<f32>) {
        out.extend_from_slice(&self.buffer[self.at * self.channels..(self.at + count) * self.channels]);
        self.at += count;
        self.debt += count as f64 * (self.speed - 1.0);
        self.wait = self.wait.saturating_sub(count);
    }

    fn run(&mut self, out: &mut Vec<f32>, end: bool) {
        let change = self.speed - 1.0;
        loop {
            let left = self.len() - self.at;
            if left == 0 {
                return;
            }
            if change.abs() < 1e-6 {
                self.copy(left, out);
                let back = (left as f64 * SETTLE).min(self.debt.abs());
                self.debt -= back.copysign(self.debt);
                return;
            }
            let piece = LEAST.max(change.abs() * PER_SPEED) * self.rate;
            let over = self.debt * change.signum() - piece / 2.0;
            let wait = self.wait.max(if over < 0.0 { (-over / change.abs()).ceil() as usize } else { 0 });
            if wait > 0 {
                self.copy(wait.min(left), out);
                continue;
            }
            let (fade, search) = (self.frames(FADE).max(1), self.frames(SEARCH));
            let (least, most) = ((piece as usize).saturating_sub(search).max(1), piece as usize + search);
            let needed = if change > 0.0 { fade + most } else { fade };
            if left < needed {
                if end {
                    self.copy(left, out);
                }
                return;
            }
            // Just i början finns inget att spela igen.
            let most = if change > 0.0 { most } else { most.min(self.at) };
            // Bland lika bra: korta hopp när farten bara justeras, för då märks tiden mest.
            let aim = if change.abs() < SLIGHT { least } else { piece as usize };
            let found = (most > least).then(|| self.alike(least, most, fade, aim, change > 0.0));
            let wanted = ALIKE * (1.0 - (over.max(0.0) / (PATIENCE * self.speed.min(1.0) * self.rate)) as f32);
            match found {
                Some((lag, likeness)) if likeness >= wanted => self.splice(lag, fade, change > 0.0, out),
                _ => self.wait = self.frames(AGAIN).max(1),
            }
        }
    }

    /// Ljudet i en kanal, glesare, från ram `from`.
    fn mono(&self, from: usize, count: usize, step: usize) -> Vec<f32> {
        let frames = &self.buffer[from * self.channels..(from + count) * self.channels];
        frames.chunks_exact(step * self.channels).map(|f| f.iter().sum()).collect()
    }

    /// Hur långt bort vågen är mest lik den här, och hur lik: 1 är exakt.
    fn alike(&self, least: usize, most: usize, fade: usize, aim: usize, ahead: bool) -> (usize, f32) {
        let best = |step: usize, least: usize, most: usize| {
            let here = self.mono(self.at, fade, step);
            let from = if ahead { self.at + least } else { self.at - most };
            let there = self.mono(from, most - least + fade, step);
            let own: f32 = here.iter().map(|a| a * a).sum();
            let lag = |n: usize| if ahead { least + n * step } else { most.saturating_sub(n * step) };
            let off = |n: usize| NEARER * lag(n).abs_diff(aim) as f32 / self.frames(SEARCH) as f32;
            let all = there.windows(here.len()).enumerate().map(|(n, there)| {
                let (mut both, mut other) = ([0.0f32; 8], [0.0f32; 8]);
                for (a, b) in here.chunks_exact(8).zip(there.chunks_exact(8)) {
                    for i in 0..8 {
                        both[i] += a[i] * b[i];
                        other[i] += b[i] * b[i];
                    }
                }
                let (both, power) = (both.iter().sum::<f32>(), own + other.iter().sum::<f32>());
                // Tystnad är alltid lika.
                (n * step, if power < 1e-6 { 1.0 } else { 2.0 * both / power })
            });
            let (n, likeness) = all.max_by(|a, b| (a.1 - off(a.0 / step)).total_cmp(&(b.1 - off(b.0 / step)))).unwrap_or((0, 0.0));
            (if ahead { least + n } else { most - n }, likeness)
        };
        // Först grovt i 16 kHz, sedan exakt däromkring.
        let step = ((self.rate / 16_000.0) as usize).max(1);
        let (near, likeness) = best(step, least, most);
        if step == 1 {
            return (near, likeness);
        }
        best(1, near.saturating_sub(step).max(least), (near + step).min(most))
    }

    fn splice(&mut self, lag: usize, fade: usize, ahead: bool, out: &mut Vec<f32>) {
        let to = if ahead { self.at + lag } else { self.at - lag };
        for n in 0..fade {
            let part = 0.5 - 0.5 * (std::f32::consts::PI * (n as f32 + 0.5) / fade as f32).cos();
            for c in 0..self.channels {
                let (old, new) = (self.buffer[(self.at + n) * self.channels + c], self.buffer[(to + n) * self.channels + c]);
                out.push(old + (new - old) * part);
            }
        }
        self.at = to + fade;
        self.debt += fade as f64 * (self.speed - 1.0) - if ahead { lag as f64 } else { -(lag as f64) };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FORMAT: Format = Format { rate: 48_000, channels: 2 };

    /// Något som liknar en röst: övertoner som glider och pauser mellan orden.
    fn voice(seconds: f64) -> Vec<f32> {
        let mut turn = 0.0f64;
        let frame = |n: usize| {
            let t = n as f64 / 48_000.0;
            turn += (150.0 + 40.0 * (t * 2.0).sin()) / 48_000.0;
            let word = ((t * 3.0).sin() * 3.0).clamp(0.0, 1.0);
            let sum: f64 = (1..12).map(|h| (turn * f64::from(h) * std::f64::consts::TAU).sin() / f64::from(h)).sum();
            (sum * word * 0.3) as f32
        };
        (0..(seconds * 48_000.0) as usize).map(frame).flat_map(|s| [s, s * 0.5]).collect()
    }

    fn tone(hz: f64, seconds: f64) -> Vec<f32> {
        (0..(seconds * 48_000.0) as usize).flat_map(|n| [(n as f64 * hz / 48_000.0 * std::f64::consts::TAU).sin() as f32 * 0.5; 2]).collect()
    }

    fn stretch(input: &[f32], speed: impl Fn(f64) -> f64) -> Vec<f32> {
        let (mut stretch, mut out) = (Stretch::new(FORMAT), Vec::new());
        for (n, part) in input.chunks(2 * 1024).enumerate() {
            stretch.set_speed(speed(n as f64 * 1024.0 / 48_000.0));
            stretch.push(part, &mut out);
        }
        stretch.finish(&mut out);
        out
    }

    /// Det största språnget i vågens lutning: ett klick är ett stort sådant.
    fn sharpest(pcm: &[f32]) -> f32 {
        let left: Vec<f32> = pcm.iter().step_by(2).copied().collect();
        left.windows(3).map(|w| (w[0] - 2.0 * w[1] + w[2]).abs()).fold(0.0, f32::max)
    }

    #[test]
    fn fart_ett_ar_orord_och_utan_vantan() {
        let input = voice(1.0);
        let (mut stretch, mut out) = (Stretch::new(FORMAT), Vec::new());
        stretch.push(&input, &mut out);
        assert!(out == input && stretch.held() == 0.0);
    }

    #[test]
    fn langden_blir_ratt_och_inget_klickar() {
        for (name, input) in [("röst", voice(20.0)), ("ton", tone(440.0, 20.0)), ("bas", tone(50.0, 20.0))] {
            for speed in [0.5, 0.8, 0.95, 0.98, 1.02, 1.05, 1.5, 2.0] {
                let out = stretch(&input, |_| speed);
                let error = out.len() as f64 / 96_000.0 - 20.0 / speed;
                let sharp = sharpest(&out) / sharpest(&input);
                println!("{name} {speed}: {error:.3} s fel, språng {sharp:.2}");
                assert!(error.abs() < 0.1, "{name} {speed}: {error}");
                // Bland övertoner kan två vågor aldrig bli helt lika.
                assert!(sharp < if name == "röst" { 1.35 } else { 1.1 }, "{name} {speed}: {sharp}");
            }
        }
    }

    #[test]
    fn tonhojden_ar_kvar() {
        for speed in [0.5, 0.96, 1.04, 2.0] {
            let out = stretch(&tone(440.0, 10.0), |_| speed);
            let left: Vec<f32> = out.iter().step_by(2).copied().collect();
            let crossings = left.windows(2).filter(|w| w[0] < 0.0 && w[1] >= 0.0).count();
            let hz = crossings as f64 / (left.len() as f64 / 48_000.0);
            assert!((hz - 440.0).abs() < 1.0, "{speed}: {hz}");
        }
    }

    #[test]
    fn korta_ljud_finns_kvar_pa_ratt_plats() {
        // Pip på 40 ms, två i sekunden, som inte faller i takt med skarvarna.
        let pips = 40;
        let place = |n: usize| 0.3 + n as f64 * 0.5137;
        let mut input = vec![0.0f32; 2 * 48_000 * 22];
        for n in 0..pips {
            let from = (place(n) * 48_000.0) as usize * 2;
            input[from..from + 2 * 1920].copy_from_slice(&tone(1000.0, 0.04)[..2 * 1920]);
        }
        for speed in [0.25, 0.5, 0.75, 0.95, 0.98, 1.02, 1.05, 1.5, 2.0] {
            let out = stretch(&input, |_| speed);
            let frames: Vec<bool> = out.chunks(2).map(|f| f[0].abs() > 0.1).collect();
            let mut found = Vec::new();
            let mut quiet = 48_000;
            for (n, loud) in frames.iter().enumerate() {
                if *loud && quiet > 4800 {
                    found.push(n as f64 / 48_000.0);
                }
                quiet = if *loud { 0 } else { quiet + 1 };
            }
            let error = |n: usize| found.iter().map(|f| f - place(n) / speed).min_by(|a, b| a.abs().total_cmp(&b.abs())).unwrap_or(9.0);
            let worst = (0..pips).map(error).fold(0.0f64, |a, b| a.max(b.abs()));
            println!("fart {speed}: {} av {pips} pip, högst {:.1} ms fel", found.len(), worst * 1000.0);
            assert!(found.len() == pips && worst < if speed < 0.5 { 0.09 } else if (speed - 1.0).abs() < 0.1 { 0.012 } else { 0.03 }, "{speed}");
        }
    }

    #[test]
    fn farten_kan_andras_hela_tiden() {
        let input = voice(20.0);
        let out = stretch(&input, |t| 1.0 + 0.04 * (t * 2.0).sin().round());
        assert!(sharpest(&out) < sharpest(&input) * 1.35);
        assert!((out.len() as f64 / input.len() as f64 - 1.0).abs() < 0.02);
        // Tiden som återstår glider, den hoppar aldrig.
        let (mut stretch, mut out) = (Stretch::new(FORMAT), Vec::new());
        stretch.set_speed(0.97);
        let (mut pushed, mut last) = (0.0, 0.0);
        for part in input.chunks(2 * 480) {
            let before = out.len();
            stretch.push(part, &mut out);
            pushed += part.len() as f64 / 96_000.0;
            let position = pushed - stretch.held();
            let step = (out.len() - before) as f64 / 96_000.0 * 0.97;
            assert!((position - last - step).abs() < 1e-3, "{position} {last} {step}");
            last = position;
        }
    }

    #[test]
    fn gar_fort_att_rakna() {
        let format = Format { rate: 48_000, channels: 6 };
        let input: Vec<f32> = voice(30.0).chunks(2).flat_map(|f| [f[0]; 6]).collect();
        let (mut stretch, mut out) = (Stretch::new(format), Vec::new());
        stretch.set_speed(0.96);
        let start = std::time::Instant::now();
        input.chunks(6 * 1024).for_each(|p| stretch.push(p, &mut out));
        println!("30 s ljud i 5.1: {:?}", start.elapsed());
        assert!(start.elapsed().as_secs_f64() < 3.0);
    }

    /// Skärmens takt ändrar farten högst två promille. Då ska nästan allt vara orört.
    #[test]
    fn tva_promille_hors_inte() {
        let format = Format { rate: 48_000, channels: 1 };
        let tone = |i: usize, hz: f64| (std::f64::consts::TAU * hz * i as f64 / 48_000.0).sin();
        let sound: Vec<f32> = (0..48_000 * 60).map(|i| (0.3 * tone(i, 220.0) + 0.2 * tone(i, 277.2) + 0.15 * tone(i, 329.6) + 0.05 * tone(i, 1760.0)) as f32).collect();
        for speed in [0.998, 1.001, 1.002] {
            let (mut stretch, mut out) = (Stretch::new(format), Vec::new());
            stretch.set_speed(speed);
            sound.chunks(1024).for_each(|part| stretch.push(part, &mut out));
            stretch.finish(&mut out);
            // Följ var i originalet vi är, och räkna det som inte är bit för bit lika.
            let (mut at, mut i, mut changed, mut seams) = (0usize, 0, 0, 0);
            while i < out.len() {
                if sound.get(at) == Some(&out[i]) {
                    (at, i) = (at + 1, i + 1);
                    continue;
                }
                let near = |i: usize| (at.saturating_sub(3000)..(at + 3000).min(sound.len() - 64)).find(|&a| out.get(i..i + 64).is_some_and(|o| *o == sound[a..a + 64]));
                let Some((later, place)) = (i..(i + 1000).min(out.len())).find_map(|j| near(j).map(|a| (j, a))) else { break };
                (changed, seams, i, at) = (changed + later - i, seams + 1, later, place);
            }
            println!("fart {speed}: {seams} skarvar på en minut, {:.3} % av ljudet är ändrat", changed as f64 * 100.0 / out.len() as f64);
            assert!(i + 1000 > out.len() && seams <= 10 && changed * 500 < out.len());
            assert!((out.len() as f64 * speed / sound.len() as f64 - 1.0).abs() < 5e-4);
        }
    }
}
