//! A pretend audio device, for computers without audio and for tests.
use super::{Sink, mp2::Format};
use std::time::{Duration, Instant};

const CAPACITY: f64 = 0.5;

pub struct Silent {
    format: Format,
    /// The clock of a real audio device never runs exactly right.
    speed: f64,
    /// When everything received has been heard.
    until: Instant,
    paused: Option<Instant>,
}

impl Silent {
    pub fn new(speed: f64) -> Self {
        let format = Format { rate: 48_000, channels: 2 };
        Self { format, speed, until: Instant::now(), paused: None }
    }
}

impl Sink for Silent {
    fn configure(&mut self, format: Format) -> Result<(), String> {
        self.format = format;
        Ok(())
    }

    fn write(&mut self, samples: &[f32]) -> Result<(), String> {
        let frames = samples.len() / self.format.channels;
        let seconds = frames as f64 / f64::from(self.format.rate) / self.speed;
        self.until = self.until.max(Instant::now()) + Duration::from_secs_f64(seconds);
        let full = self.until.saturating_duration_since(Instant::now()).as_secs_f64() - CAPACITY;
        if full > 0.0 {
            std::thread::sleep(Duration::from_secs_f64(full));
        }
        Ok(())
    }

    fn delay(&mut self) -> f64 {
        let now = self.paused.unwrap_or_else(Instant::now);
        self.until.saturating_duration_since(now).as_secs_f64() * self.speed
    }

    fn flush(&mut self) {
        self.until = self.paused.unwrap_or_else(Instant::now);
    }

    fn pause(&mut self, paused: bool) {
        if paused {
            self.paused.get_or_insert_with(Instant::now);
        } else if let Some(since) = self.paused.take() {
            self.until += since.elapsed();
        }
    }
}
