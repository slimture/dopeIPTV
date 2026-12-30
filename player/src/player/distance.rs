//! How far behind live the channel needs to be for the picture not to stop. Grows only when a
//! disturbance has cost a stall, or nearly so, and shrinks slowly when it has been calm for a long
//! time.
use std::time::{Duration, Instant};

/// We never go further behind than this.
pub const MOST: f64 = 30.0;
/// A single event gives at most this much. If it comes again it may be more.
const ONCE: f64 = 4.0;
/// How short a pause may be without counting as nearly a stall.
const SMALL: f64 = 1.0;
/// How long it must be calm before it shrinks, and how slowly it then goes.
const CALM: f64 = 1800.0;
const SHRINK: f64 = 3600.0;
/// A pause that needs this large a part of the distance shows that it is needed.
const NEEDED: f64 = 0.7;
/// Less than this is nothing to keep track of.
pub const LEAST: f64 = 0.5;

#[derive(Debug, Default)]
pub struct Distance {
    value: f64,
    /// How many seconds have been played since the distance was needed.
    calm: f64,
    /// The buffer before the pause in progress, and its minimum during it.
    high: f64,
    low: f64,
    stalled: Option<Instant>,
    last: Option<Instant>,
}

impl Distance {
    pub fn remember(&mut self, value: f64, calm: f64) {
        (self.value, self.calm) = (value.clamp(0.0, MOST), calm.max(0.0));
    }

    /// How many seconds behind live we want to be, and how long it has been calm.
    pub fn value(&self) -> f64 {
        self.value
    }

    pub fn calm(&self) -> f64 {
        self.calm
    }

    /// Pause or seeking: what is there says nothing about the network.
    pub fn rest(&mut self) {
        (self.high, self.low, self.stalled, self.last) = (0.0, 0.0, None, None);
    }

    pub fn stalled(&mut self, now: Instant) {
        self.stalled = Some(now);
    }

    /// There are `here` seconds. Gives the new distance when it has grown.
    pub fn stock(&mut self, here: f64, now: Instant) -> Option<f64> {
        if let Some(since) = self.stalled {
            if here < 0.1 + self.low.min(0.1) {
                return None; // Nothing has arrived yet.
            }
            let need = self.high + now.saturating_duration_since(since).as_secs_f64();
            self.rest();
            return self.cost(need);
        }
        let time = self.last.replace(now).map_or(0.0, |last| now.saturating_duration_since(last).min(Duration::from_secs(1)).as_secs_f64());
        self.calm += time;
        if self.calm > CALM {
            self.value -= self.value * time / SHRINK;
            if self.value < LEAST {
                self.value = 0.0;
            }
        }
        self.low = self.low.min(here);
        let need = self.high - self.low;
        if need < 0.3 || here - self.low < (need / 2.0).min(SMALL) {
            if here > self.high {
                (self.high, self.low) = (here, here);
            }
            return None;
        }
        // It came again.
        let low = self.low;
        (self.high, self.low) = (here, here);
        if need >= SMALL && low < (need * 0.1).max(0.3) {
            return self.cost(need);
        }
        if enough(need) >= self.value * NEEDED {
            self.calm = 0.0;
        }
        None
    }

    /// With this much more in the buffer it would not have been noticed.
    fn cost(&mut self, need: f64) -> Option<f64> {
        if need > MOST * 1.5 {
            return None; // No distance would have been enough.
        }
        self.calm = 0.0;
        let before = self.value;
        self.value = before.max(enough(need).min(before * 2.0 + ONCE)).min(MOST);
        (self.value > before + 0.3).then_some(self.value)
    }
}

fn enough(need: f64) -> f64 {
    need * 1.2 + 0.5
}

#[cfg(test)]
mod tests {
    use super::super::ease::{Reserve, speed};
    use super::*;

    /// Plays a channel where `there` says how much of it exists. Gives the stalls, the time in them and
    /// how far behind we are in the end.
    fn play(distance: &mut Distance, seconds: u32, lead: f64, there: impl Fn(f64) -> f64) -> (u32, f64, f64) {
        const STEP: f64 = 0.1;
        let start = Instant::now();
        distance.rest();
        let (mut at, mut rate, mut stops, mut still, mut stopped) = (0.0, 1.0, 0, 0.0, false);
        for n in 0..seconds * 10 {
            let wall = f64::from(n) * STEP;
            let now = start + Duration::from_secs_f64(wall);
            let here = there(wall) - at;
            distance.stock(here, now);
            if stopped {
                still += STEP;
                stopped = here < 0.3;
                continue;
            }
            if here <= STEP {
                (stopped, stops) = (true, stops + 1);
                distance.stalled(now);
                continue;
            }
            rate = speed(rate, Reserve { lead: wall + lead - at, here, wanted: distance.value().max(0.2), given: lead, losing: 0.0, live: true });
            at += STEP * rate;
        }
        (stops, still, f64::from(seconds) + lead - at)
    }

    /// Silent for this long at the end of each lap.
    fn silent(every: f64, still: f64, lead: f64) -> impl Fn(f64) -> f64 {
        move |t| lead + if t % every > every - still { t - t % every + every - still } else { t }
    }

    #[test]
    fn en_ryckig_kanal_stannar_mindre_nasta_gang() {
        let channel = |lead| silent(90.0, 6.0, lead);
        let mut distance = Distance::default();
        let first = play(&mut distance, 1200, 2.0, channel(2.0));
        let (value, calm) = (distance.value(), distance.calm());
        let mut again = Distance::default();
        again.remember(value, calm);
        let second = play(&mut again, 1200, 2.0, channel(2.0));
        println!("första gången {first:.1?}, sedan {second:.1?}, avstånd {value:.1} s");
        assert!((1..=2).contains(&first.0), "{first:?}");
        // It grows before the first silence, without the picture stopping.
        assert!(second.0 <= 1 && second.1 < first.1 / 2.0, "{second:?}");
        assert!((6.0..10.0).contains(&value), "{value}");
    }

    #[test]
    fn en_lugn_kanal_ligger_kvar() {
        for (every, still, lead) in [(10.0, 0.0, 1.0), (3.0, 0.5, 1.5), (15.0, 4.0, 8.0)] {
            let mut distance = Distance::default();
            let (stops, _, behind) = play(&mut distance, 1800, lead, silent(every, still, lead));
            assert_eq!((stops, distance.value()), (0, 0.0), "{every} {still} {lead}");
            assert!((behind - lead).abs() < 0.2, "{behind}");
        }
    }

    #[test]
    fn en_dalig_kvall_glommas() {
        let mut distance = Distance::default();
        play(&mut distance, 900, 2.0, silent(60.0, 10.0, 2.0));
        let bad = distance.value();
        assert!(bad > 9.0, "{bad}");
        // For the next half hour it remains, then it shrinks slowly.
        play(&mut distance, 1700, 12.0, |t| t + 12.0);
        assert_eq!(distance.value(), bad);
        play(&mut distance, 3600, 12.0, |t| t + 12.0);
        assert!((0.3..0.5).contains(&(distance.value() / bad)), "{}", distance.value());
        play(&mut distance, 4 * 3600, 12.0, |t| t + 12.0);
        assert_eq!(distance.value(), 0.0);
        // If it is still needed it does not shrink, although there are no stalls.
        distance.remember(bad, 0.0);
        let (stops, _, _) = play(&mut distance, 3 * 3600, 13.0, silent(60.0, 10.0, 13.0));
        assert!(stops == 0 && distance.value() > bad * 0.9, "{stops} {}", distance.value());
    }

    #[test]
    fn en_enda_handelse_ger_lite() {
        let now = Instant::now();
        let mut distance = Distance::default();
        let mut stop = |seconds: u64| {
            distance.stock(3.0, now);
            distance.stalled(now);
            distance.stock(0.0, now);
            distance.stock(5.0, now + Duration::from_secs(seconds))
        };
        assert_eq!(stop(20), Some(4.0));
        assert_eq!(stop(20), Some(12.0));
        assert_eq!(stop(20), Some(28.0));
        assert_eq!(stop(40), Some(MOST));
        assert_eq!(stop(600), None, "inget avstånd hjälper mot en server som är borta");
    }
}
