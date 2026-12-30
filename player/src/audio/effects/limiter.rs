//! Keeps the peaks below full scale when the audio is amplified. It looks slightly ahead, so
//! that it has time to lower smoothly before a peak instead of clipping it.
use super::step;
use crate::audio::mp2::Format;
use std::collections::VecDeque;

/// At most this strong, just below full scale.
const CEILING: f32 = 0.985;
/// This far ahead, and it takes this long to come back, in seconds.
const AHEAD: f64 = 0.0025;
const RELEASE: f64 = 0.15;
/// It turns on this many times faster than everything else changes.
const HURRY: u32 = 6;

/// The mean of the latest ones.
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
    /// The audio that is waiting, in a ring, and where in it we are.
    late: Vec<f32>,
    at: usize,
    /// The lowest gain ahead: when, and what.
    least: VecDeque<(u64, f32)>,
    now: u64,
    /// The one that slowly goes back, and it smoothed twice so that it bends gently.
    held: f32,
    smooth: [Mean; 2],
    back: f32,
    /// How much of it is on, from 0 to 1.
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
            // On before what is to be limited has had time to get strong.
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
            // Gets down just when the peak arrives.
            let gain = self.smooth.iter_mut().fold(self.held, |gain, mean| mean.push(gain));
            for (v, late) in frame.iter_mut().zip(late) {
                let through = std::mem::replace(late, *v) * gain;
                // If it is on its way in or out it is mixed with the audio without delay.
                *v = if self.mix == 1.0 { through } else { through * share + *v * (1.0 - share) };
            }
            self.at = (self.at + 1) % self.ahead;
        }
        if self.mix == 0.0 {
            // Next time it starts over from the beginning.
            self.least.clear();
            self.held = 1.0;
            self.smooth.iter_mut().for_each(Mean::clear);
        }
    }
}
