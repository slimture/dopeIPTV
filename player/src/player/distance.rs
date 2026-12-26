//! Hur långt efter sändningen kanalen behöver ligga för att bilden inte ska
//! stanna. Växer bara när en störning har kostat ett stopp, eller nästan, och
//! krymper sakta när det har varit lugnt länge.
use std::time::{Duration, Instant};

/// Längre efter än så lägger vi oss aldrig.
pub const MOST: f64 = 30.0;
/// En ensam händelse ger högst så mycket. Kommer den igen får det bli mer.
const ONCE: f64 = 4.0;
/// Så kort får ett uppehåll vara utan att räknas som nästan ett stopp.
const SMALL: f64 = 1.0;
/// Så länge ska det vara lugnt innan det krymper, och så sakta går det sedan.
const CALM: f64 = 1800.0;
const SHRINK: f64 = 3600.0;
/// Ett uppehåll som behöver så stor del av avståndet visar att det behövs.
const NEEDED: f64 = 0.7;
/// Mindre än så är inget att hålla reda på.
pub const LEAST: f64 = 0.5;

#[derive(Debug, Default)]
pub struct Distance {
    value: f64,
    /// Så många sekunder har det spelats sedan avståndet behövdes.
    calm: f64,
    /// Förrådet före uppehållet som pågår, och som minst under det.
    high: f64,
    low: f64,
    stalled: Option<Instant>,
    last: Option<Instant>,
}

impl Distance {
    pub fn remember(&mut self, value: f64, calm: f64) {
        (self.value, self.calm) = (value.clamp(0.0, MOST), calm.max(0.0));
    }

    /// Så många sekunder efter sändningen vill vi ligga, och hur länge det har varit lugnt.
    pub fn value(&self) -> f64 {
        self.value
    }

    pub fn calm(&self) -> f64 {
        self.calm
    }

    /// Paus eller spolning: det som finns säger inget om nätet.
    pub fn rest(&mut self) {
        (self.high, self.low, self.stalled, self.last) = (0.0, 0.0, None, None);
    }

    pub fn stalled(&mut self, now: Instant) {
        self.stalled = Some(now);
    }

    /// Det finns `here` sekunder. Ger det nya avståndet när det har vuxit.
    pub fn stock(&mut self, here: f64, now: Instant) -> Option<f64> {
        if let Some(since) = self.stalled {
            if here < 0.1 + self.low.min(0.1) {
                return None; // Inget har kommit än.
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
        // Det kom igen.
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

    /// Med så mycket mer i förråd hade det inte märkts.
    fn cost(&mut self, need: f64) -> Option<f64> {
        if need > MOST * 1.5 {
            return None; // Inget avstånd hade räckt.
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

    /// Spelar en kanal där `there` säger hur mycket som finns av den. Ger stoppen,
    /// tiden i dem och hur långt efter vi ligger till slut.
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

    /// Tyst så länge i slutet av varje varv.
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
        // Den växer till före den första tystnaden, utan att bilden stannar.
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
        // Halvtimmen därpå är den kvar, sedan krymper den sakta.
        play(&mut distance, 1700, 12.0, |t| t + 12.0);
        assert_eq!(distance.value(), bad);
        play(&mut distance, 3600, 12.0, |t| t + 12.0);
        assert!((0.3..0.5).contains(&(distance.value() / bad)), "{}", distance.value());
        play(&mut distance, 4 * 3600, 12.0, |t| t + 12.0);
        assert_eq!(distance.value(), 0.0);
        // Behövs den fortfarande krymper den inte, fast det inte blir några stopp.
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
