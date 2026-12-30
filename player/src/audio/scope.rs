//! Data for drawing the music: how loud each pitch is and what the wave looks like, just as it is
//! heard. The audio is only saved while someone is asking, and only computed then.
use super::mp2::Format;
use std::f32::consts::TAU;
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// The tones are computed over this many samples. At 48 kHz it is 85 ms.
const SIZE: usize = 4096;
/// This much is saved, in seconds: everything the audio device can hold, and a little more.
const KEPT: f64 = 1.0;
/// It is saved for this long after the latest request.
const PATIENCE: Duration = Duration::from_secs(2);
/// The lowest and highest tone, and the weakest that counts, in decibels.
const LOWEST: f32 = 30.0;
const HIGHEST: f32 = 16_000.0;
pub const FLOOR: f32 = -100.0;

#[derive(Default)]
struct Tape {
    asked: Option<Instant>,
    rate: u32,
    /// Left and right, in a ring.
    ring: Vec<[f32; 2]>,
    /// This many samples have been put there.
    written: u64,
    /// This many seconds of them were left to hear, and when.
    left: f64,
    at: Option<Instant>,
}

impl Tape {
    /// The last `count` samples that have been heard.
    fn heard(&self, count: usize, now: Instant) -> Vec<[f32; 2]> {
        let passed = self.at.map_or(0.0, |at| now.saturating_duration_since(at).as_secs_f64());
        let left = ((self.left - passed).max(0.0) * f64::from(self.rate)) as u64;
        let end = self.written.saturating_sub(left);
        let oldest = self.written.saturating_sub(self.ring.len() as u64);
        let from = end as i64 - count as i64;
        let sample = |n: i64| if n < oldest as i64 || n >= self.written as i64 { [0.0; 2] } else { self.ring[(n as u64 % self.ring.len() as u64) as usize] };
        (from..from + count as i64).map(sample).collect()
    }
}

#[derive(Default)]
pub struct Scope(Mutex<Tape>);

impl Scope {
    fn lock(&self) -> MutexGuard<'_, Tape> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Audio on its way to the device.
    pub fn push(&self, format: Format, pcm: &[f32]) {
        let mut tape = self.lock();
        if tape.asked.is_none_or(|asked| asked.elapsed() > PATIENCE) {
            if !tape.ring.is_empty() {
                *tape = Tape::default();
            }
            return;
        }
        if tape.rate != format.rate || tape.ring.is_empty() {
            tape.ring = vec![[0.0; 2]; ((f64::from(format.rate) * KEPT) as usize).max(SIZE)];
            (tape.rate, tape.written) = (format.rate, 0);
        }
        let size = tape.ring.len() as u64;
        for frame in pcm.chunks_exact(format.channels) {
            let pair = match *frame {
                [one] => [one; 2],
                // The center is heard in both.
                [left, right, middle, ..] => [left + 0.7 * middle, right + 0.7 * middle],
                [left, right] => [left, right],
                [] => continue,
            };
            let at = (tape.written % size) as usize;
            tape.ring[at] = pair;
            tape.written += 1;
        }
    }

    /// This many seconds of what has arrived have not been heard yet. If the clock is not running it is
    /// paused.
    pub fn left(&self, seconds: f64, running: bool, now: Instant) {
        let mut tape = self.lock();
        (tape.left, tape.at) = (seconds, running.then_some(now));
    }

    /// None of what is waiting will be heard.
    pub fn clear(&self) {
        let mut tape = self.lock();
        *tape = Tape { asked: tape.asked, ..Tape::default() };
    }

    /// What is heard now. `bands` gets the loudness in decibels, where 0 is a full-scale tone, from 30 to
    /// 16,000 Hz with equally many octaves each. `wave` gets the latest samples. Returns the sample rate,
    /// or zero when nothing has been heard since the first request.
    pub fn look(&self, bands: &mut [f32], wave: &mut [[f32; 2]]) -> u32 {
        let now = Instant::now();
        let mut tape = self.lock();
        tape.asked = Some(now);
        let rate = tape.rate;
        bands.fill(FLOOR);
        wave.fill([0.0; 2]);
        if rate == 0 {
            return 0;
        }
        let count = wave.len().min(tape.ring.len());
        let skip = wave.len() - count;
        let pcm = tape.heard(count.max(SIZE), now);
        drop(tape); // The feeding must not wait for the computation.
        wave[skip..].copy_from_slice(&pcm[pcm.len() - count..]);
        if !bands.is_empty() {
            measure(&pcm[pcm.len() - SIZE..], rate, bands);
        }
        rate
    }
}

/// The strength in each band, as the strongest tone in it.
fn measure(pcm: &[[f32; 2]], rate: u32, bands: &mut [f32]) {
    // Both channels at once: left as the real part and right as the imaginary one.
    let mut wave: Vec<[f32; 2]> = pcm.iter().enumerate().map(|(n, [l, r])| {
        let window = 0.5 - 0.5 * (TAU * n as f32 / SIZE as f32).cos();
        [l * window, r * window]
    }).collect();
    transform(&mut wave);
    let power = |[re, im]: [f32; 2]| re * re + im * im;
    // A full-scale tone in both channels becomes 1.
    let full = (SIZE as f32 / 4.0).powi(2) * 4.0;
    let level: Vec<f32> = (0..=SIZE / 2).map(|k| (power(wave[k % SIZE]) + power(wave[(SIZE - k) % SIZE])) / full).collect();
    let step = rate as f32 / SIZE as f32;
    let edge = |n: usize| LOWEST * (HIGHEST / LOWEST).powf(n as f32 / bands.len() as f32) / step;
    let edges: Vec<f32> = (0..=bands.len()).map(edge).collect();
    for (band, edge) in bands.iter_mut().zip(edges.windows(2)) {
        let (from, to) = (edge[0].round() as usize, edge[1].round() as usize);
        // At the very bottom the bands are narrower than what can be told apart.
        let most = level.get(from..to.max(from + 1).min(level.len())).unwrap_or(&[]).iter().copied().fold(0.0, f32::max);
        *band = (10.0 * crate::audio::decimal(most.max(1e-12))).clamp(FLOOR, 0.0);
    }
}

/// Fast Fourier transform in place, with the bits in reverse order first.
fn transform(wave: &mut [[f32; 2]]) {
    let size = wave.len();
    let shift = usize::BITS - size.trailing_zeros();
    for n in 0..size {
        let to = n.reverse_bits() >> shift;
        if n < to {
            wave.swap(n, to);
        }
    }
    let turns: Vec<[f32; 2]> = (0..size / 2).map(|n| (TAU * n as f32 / size as f32).sin_cos()).map(|(s, c)| [c, -s]).collect();
    let mut half = 1;
    while half < size {
        for block in wave.chunks_exact_mut(2 * half) {
            let (low, high) = block.split_at_mut(half);
            for ((a, b), [c, s]) in low.iter_mut().zip(high).zip(turns.iter().step_by(size / 2 / half)) {
                let turned = [b[0] * c - b[1] * s, b[0] * s + b[1] * c];
                (*a, *b) = ([a[0] + turned[0], a[1] + turned[1]], [a[0] - turned[0], a[1] - turned[1]]);
            }
        }
        half *= 2;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FORMAT: Format = Format { rate: 48_000, channels: 2 };

    fn tone(hz: f32, level: f32, count: usize) -> Vec<f32> {
        (0..count).flat_map(|n| [level * (n as f64 * f64::from(hz) * std::f64::consts::TAU / 48_000.0).sin() as f32; 2]).collect()
    }

    #[test]
    fn tonen_syns_i_sitt_band_med_ratt_styrka() {
        let scope = Scope::default();
        let (mut bands, mut wave) = ([0.0; 32], [[0.0; 2]; 512]);
        scope.push(FORMAT, &tone(1000.0, 1.0, 48_000));
        assert_eq!(scope.look(&mut bands, &mut wave), 0, "ingen har frågat, så inget är sparat");
        for (hz, level) in [(60.0, 1.0), (1000.0, 0.1), (9000.0, 0.5)] {
            scope.push(FORMAT, &tone(hz, level, 48_000));
            assert_eq!(scope.look(&mut bands, &mut wave), 48_000);
            let (at, most) = bands.iter().copied().enumerate().max_by(|a, b| a.1.total_cmp(&b.1)).unwrap();
            let right = ((hz / LOWEST).ln() / (HIGHEST / LOWEST).ln() * 32.0) as usize;
            println!("{hz} Hz: band {at} av {right}, {most:.2} dB");
            assert!(at.abs_diff(right) <= 1 && (most - 20.0 * f32::log10(level)).abs() < 1.5);
            assert!(bands.iter().enumerate().all(|(n, b)| n.abs_diff(at) < 4 || *b < most - 50.0));
        }
        let started = Instant::now();
        for _ in 0..100 {
            scope.look(&mut bands, &mut wave);
        }
        println!("{:?} per fråga", started.elapsed() / 100);
        scope.clear();
        assert_eq!(scope.look(&mut bands, &mut wave), 0);
        assert!(bands.iter().all(|b| *b == FLOOR));
    }

    #[test]
    fn det_som_inte_har_horts_syns_inte() {
        let scope = Scope::default();
        let mut wave = [[0.0; 2]; 4];
        scope.look(&mut [], &mut wave);
        let steps: Vec<f32> = (0..24_000).flat_map(|n| [n as f32, -(n as f32)]).collect();
        scope.push(FORMAT, &steps);
        scope.left(0.25, false, Instant::now());
        scope.look(&mut [], &mut wave);
        assert_eq!(wave, [11_996.0, 11_997.0, 11_998.0, 11_999.0f32].map(|v| [v, -v]));
        // More than there are, and more than one second left.
        let mut long = vec![[1.0; 2]; 100_000];
        scope.look(&mut [], &mut long);
        assert!(long[0] == [0.0; 2] && long[99_999] == [11_999.0, -11_999.0]);
        scope.left(1e9, true, Instant::now());
        scope.look(&mut [0.0; 3], &mut wave);
        assert_eq!(wave, [[0.0; 2]; 4]);
    }
}
