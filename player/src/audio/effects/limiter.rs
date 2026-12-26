//! Håller topparna under fullt när ljudet förstärks. Den ser lite i förväg, så
//! att den hinner sänka mjukt före en topp i stället för att klippa den.
use super::step;
use crate::audio::mp2::Format;
use std::collections::VecDeque;

/// Högst så här starkt, strax under fullt.
const CEILING: f32 = 0.985;
/// Så långt i förväg, och så lång tid tar det att komma tillbaka, i sekunder.
const AHEAD: f64 = 0.0025;
const RELEASE: f64 = 0.15;
/// Så många gånger snabbare går den på än allt annat ändras.
const HURRY: u32 = 6;

/// Medelvärdet över de senaste.
struct Mean {
    past: Vec<f32>,
    sum: f64,
    at: usize,
}

impl Mean {
    fn new(size: usize) -> Self {
        Self { past: vec![1.0; size], sum: size as f64, at: 0 }
    }

    fn push(&mut self, value: f32) -> f32 {
        let old = std::mem::replace(&mut self.past[self.at], value);
        self.at = (self.at + 1) % self.past.len();
        self.sum += f64::from(value) - f64::from(old);
        (self.sum / self.past.len() as f64) as f32
    }

    fn clear(&mut self) {
        self.past.fill(1.0);
        self.sum = self.past.len() as f64;
    }
}

pub struct Limiter {
    rate: u32,
    channels: usize,
    ahead: usize,
    /// Ljudet som väntar, i en ring, och var i den vi är.
    late: Vec<f32>,
    at: usize,
    /// Den lägsta förstärkningen framåt: när, och vad.
    least: VecDeque<(u64, f32)>,
    now: u64,
    /// Den som sakta går tillbaka, och den utjämnad två gånger så att den böjer sig mjukt.
    held: f32,
    smooth: [Mean; 2],
    back: f32,
    /// Hur mycket av det som är på, från 0 till 1.
    mix: f32,
}

impl Limiter {
    pub fn new(format: Format, on: bool) -> Self {
        let ahead = (AHEAD * f64::from(format.rate)).ceil().max(1.0) as usize;
        Self {
            rate: format.rate,
            channels: format.channels,
            ahead,
            late: vec![0.0; ahead * format.channels],
            at: 0,
            least: VecDeque::new(),
            now: 0,
            held: 1.0,
            smooth: [ahead.div_ceil(2), ahead / 2 + 1].map(Mean::new),
            back: (1.0 / (RELEASE * f64::from(format.rate))) as f32,
            mix: if on { 1.0 } else { 0.0 },
        }
    }

    pub fn run(&mut self, on: bool, pcm: &mut [f32]) {
        let idle = !on && self.mix == 0.0;
        for frame in pcm.chunks_exact_mut(self.channels) {
            let slot = self.at * self.channels;
            let late = &mut self.late[slot..slot + self.channels];
            if idle {
                late.copy_from_slice(frame);
                self.at = (self.at + 1) % self.ahead;
                continue;
            }
            // På innan det som ska begränsas har hunnit bli starkt.
            self.mix = step(self.mix, on, if on { self.rate / HURRY } else { self.rate });
            let share = self.mix * self.mix * (3.0 - 2.0 * self.mix);
            let peak = frame.iter().fold(0.0f32, |m, v| m.max(v.abs()));
            let need = if peak > CEILING { CEILING / peak } else { 1.0 };
            while self.least.back().is_some_and(|l| l.1 >= need) {
                self.least.pop_back();
            }
            self.least.push_back((self.now, need));
            while self.least.front().is_some_and(|l| l.0 + (self.ahead as u64) < self.now) {
                self.least.pop_front();
            }
            self.now += 1;
            let low = self.least.front().map_or(1.0, |l| l.1);
            self.held = low.min(self.held + (1.0 - self.held) * self.back);
            // Når ned just när toppen kommer fram.
            let gain = self.smooth.iter_mut().fold(self.held, |gain, mean| mean.push(gain));
            for (v, late) in frame.iter_mut().zip(late) {
                let through = std::mem::replace(late, *v) * gain;
                // Är den på väg in eller ut blandas det med ljudet utan fördröjning.
                *v = if self.mix == 1.0 { through } else { through * share + *v * (1.0 - share) };
            }
            self.at = (self.at + 1) % self.ahead;
        }
        if self.mix == 0.0 {
            // Nästa gång börjar den om från början.
            self.least.clear();
            self.held = 1.0;
            self.smooth.iter_mut().for_each(Mean::clear);
        }
    }
}
