//! The time in the stream right now, in 90 kHz. The audio device sets the speed, and between its
//! reports it runs by the computer's clock.
use std::time::Instant;

pub const SECOND: i64 = 90_000;
/// Errors larger than this are corrected at once, smaller ones are smoothed out.
const JUMP: f64 = 0.03 * SECOND as f64;

#[derive(Debug, Default)]
pub struct Clock {
    at: Option<(f64, Instant)>,
    /// This far we have already shown. A small correction must not go backwards.
    floor: Option<f64>,
    stopped: bool,
    /// How many seconds of the stream pass in one real second.
    rate: Factor,
}

/// A number to multiply by, which is 1 from the start.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Factor(pub f64);

impl Default for Factor {
    fn default() -> Self {
        Self(1.0)
    }
}

pub fn ticks(seconds: f64) -> f64 {
    seconds * SECOND as f64
}

impl Clock {
    pub fn now(&self, now: Instant) -> Option<f64> {
        self.raw(now).map(|time| self.floor.map_or(time, |floor| time.max(floor)))
    }

    fn raw(&self, now: Instant) -> Option<f64> {
        let (time, since) = self.at?;
        let passed = if self.stopped { 0.0 } else { now.saturating_duration_since(since).as_secs_f64() };
        Some(time + ticks(passed * self.rate.0))
    }

    pub fn clear(&mut self) {
        *self = Self { rate: self.rate, ..Self::default() };
    }

    pub fn rate(&self) -> f64 {
        self.rate.0
    }

    pub fn set_rate(&mut self, rate: f64, now: Instant) {
        if rate != self.rate.0 {
            self.at = self.raw(now).map(|time| (time, now));
            self.rate = Factor(rate);
        }
    }

    pub fn set(&mut self, time: f64, now: Instant) {
        (self.at, self.floor) = (Some((time, now)), None);
    }

    /// The audio device says where it is. The reports jump a little, hence the smoothing.
    pub fn correct(&mut self, time: f64, now: Instant) {
        self.floor = self.now(now).filter(|shown| (0.0..JUMP).contains(&(shown - time)));
        let time = match self.raw(now) {
            Some(ours) if !self.stopped && (time - ours).abs() < JUMP => ours + (time - ours) / 8.0,
            _ => time,
        };
        self.at = Some((time, now));
        self.stopped = false;
    }

    pub fn is_stopped(&self) -> bool {
        self.stopped
    }

    pub fn stop(&mut self, now: Instant) {
        if let Some(time) = self.now(now) {
            self.at = Some((time, now));
        }
        self.stopped = true;
    }

    pub fn go(&mut self, now: Instant) {
        if let Some(time) = self.now(now) {
            self.at = Some((time, now));
        }
        self.stopped = false;
    }
}

/// The counter in TS wraps around after 2^33. Turns it into one that only grows.
#[derive(Clone, Default)]
pub struct Unwrapper {
    last: Option<i64>,
}

impl Unwrapper {
    pub fn unwrap(&mut self, pts: u64) -> i64 {
        const ROUND: i64 = 1 << 33;
        let pts = pts as i64;
        let time = match self.last {
            // The lap that ends up closest to the previous one.
            Some(last) => pts + (last - pts + ROUND / 2).div_euclid(ROUND) * ROUND,
            None => pts,
        };
        self.last = Some(time);
        time
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn raknaren_slar_runt() {
        let mut u = Unwrapper::default();
        let top = (1u64 << 33) - 10;
        assert_eq!(u.unwrap(top), top as i64);
        assert_eq!(u.unwrap(5), top as i64 + 15);
        assert_eq!(u.unwrap(top), top as i64, "en sen bild från före varvet");
        assert_eq!(u.unwrap(100), top as i64 + 110);
    }

    #[test]
    fn klockan_foljer_ljudkortet_och_star_still() {
        let start = Instant::now();
        let after = |ms| start + Duration::from_millis(ms);
        let mut c = Clock::default();
        assert_eq!(c.now(start), None);
        c.correct(1000.0, start);
        assert_eq!(c.now(after(100)), Some(1000.0 + ticks(0.1)));
        // A small error is smoothed out, a large one is corrected directly.
        c.correct(1000.0 + ticks(0.108), after(100));
        assert!((c.now(after(100)).unwrap() - 1000.0 - ticks(0.101)).abs() < 0.01);
        c.correct(ticks(5.0), after(200));
        assert_eq!(c.now(after(200)), Some(ticks(5.0)));
        c.stop(after(300));
        assert_eq!(c.now(after(900)), c.now(after(300)));
        c.go(after(900));
        assert!((c.now(after(1000)).unwrap() - ticks(5.2)).abs() < 0.01);
    }

    #[test]
    fn klockan_kan_ga_i_annan_fart() {
        let start = Instant::now();
        let after = |ms| start + Duration::from_millis(ms);
        let mut c = Clock::default();
        c.set(0.0, start);
        c.set_rate(0.5, after(1000));
        assert!((c.now(after(3000)).unwrap() - ticks(2.0)).abs() < 0.01);
        c.set_rate(2.0, after(3000));
        assert!((c.now(after(4000)).unwrap() - ticks(4.0)).abs() < 0.01);
    }

    #[test]
    fn sma_rattelser_gar_inte_baklanges() {
        let start = Instant::now();
        let after = |ms| start + Duration::from_millis(ms);
        let mut c = Clock::default();
        c.set(0.0, start);
        c.stop(start);
        c.correct(ticks(-0.002), start);
        assert_eq!(c.now(start), Some(0.0));
        assert!((c.now(after(12)).unwrap() - ticks(0.01)).abs() < 0.01, "ikapp igen, utan att ha tappat takten");
        let before = c.now(after(100)).unwrap();
        c.correct(ticks(0.08), after(100));
        assert_eq!(c.now(after(100)), Some(before));
        c.correct(ticks(-1.0), after(100));
        assert_eq!(c.now(after(100)), Some(ticks(-1.0)), "ett stort hopp gäller direkt");
    }
}
