//! Notices when the computer cannot keep up with decoding, so that a lighter quality can be chosen.
use super::SECOND;
use std::time::{Duration, Instant};

/// How late a picture is that was not ready in time, and how close counts as on time.
const LATE: f64 = 0.25 * SECOND as f64;
const NEAR: f64 = 0.1 * SECOND as f64;
/// How long it must have been so. An occasional stutter is something else.
const PATIENCE: Duration = Duration::from_secs(2);
/// The pictures are counted for this long at a time.
const WINDOW: Duration = Duration::from_secs(1);
/// More dropped than one in this many is too heavy, even when the rest are on time: a decoder close
/// to the limit catches up by skipping time after time and never gets really late.
const MANY: u32 = 4;

#[derive(Default)]
pub struct Behind {
    since: Option<Instant>,
    /// The height of the picture that was too heavy, until another one comes or we have caught up.
    told: Option<usize>,
    window: Option<Instant>,
    shown: u32,
    dropped: u32,
    /// How many windows in a row have dropped too many.
    bad: u32,
}

impl Behind {
    /// A picture is shown `late` after its time. `waiting`: the decoder has more to do and no other
    /// picture is ready, so it is the one that is too slow. True when it is time to choose something
    /// lighter than the picture with `height` rows.
    pub fn shown(&mut self, late: f64, waiting: bool, height: usize, now: Instant) -> bool {
        if late < NEAR {
            (self.since, self.told) = (None, self.told.filter(|_| self.bad > 0));
        }
        if late < LATE || !waiting {
            return false;
        }
        let since = *self.since.get_or_insert(now);
        if now - since < PATIENCE || self.told == Some(height) {
            return false;
        }
        (self.told, self.since) = (Some(height), Some(now));
        true
    }

    /// A picture is shown and `dropped` before it were missed, because the decoder did not have them
    /// ready in time. True as in `shown`.
    pub fn counted(&mut self, dropped: u32, height: usize, now: Instant) -> bool {
        let since = *self.window.get_or_insert(now);
        self.shown += 1;
        self.dropped += dropped;
        if now - since < WINDOW {
            return false;
        }
        // A pause says nothing about the decoder.
        let many = self.dropped * MANY > self.dropped + self.shown && now - since < WINDOW * 2;
        self.bad = if many { self.bad + 1 } else { 0 };
        (self.window, self.shown, self.dropped) = (Some(now), 0, 0);
        if WINDOW * self.bad < PATIENCE || self.told == Some(height) {
            return false;
        }
        self.told = Some(height);
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sags_en_gang_per_storlek_och_bara_nar_avkodaren_ar_sen() {
        let start = Instant::now();
        let run = |behind: &mut Behind, from: u64, late: f64, waiting: bool, height: usize| {
            (0..100).filter(|n| behind.shown(late * SECOND as f64, waiting, height, start + Duration::from_millis(from + n * 40))).count()
        };
        let mut behind = Behind::default();
        assert_eq!(run(&mut behind, 0, 0.02, true, 2160), 0);
        assert_eq!(run(&mut behind, 4000, 0.5, false, 2160), 0, "den som visar är långsam, inte avkodaren");
        assert_eq!(run(&mut behind, 8000, 0.5, true, 2160), 1);
        assert_eq!(run(&mut behind, 12_000, 3.0, true, 2160), 0, "det som redan är hämtat är lika tungt");
        assert_eq!(run(&mut behind, 16_000, 3.0, true, 1080), 1);
        assert_eq!(run(&mut behind, 20_000, 0.0, true, 1080), 0);
        assert_eq!(run(&mut behind, 24_000, 0.5, true, 1080), 1);
        // On time, but only because every other one is skipped.
        let count = |behind: &mut Behind, seconds: u64, dropped: u32, height: usize| {
            (0..seconds * 25).filter(|n| {
                let now = start + Duration::from_millis(n * 40);
                assert!(!behind.shown(0.0, true, height, now));
                behind.counted(dropped, height, now)
            }).count()
        };
        assert_eq!(count(&mut Behind::default(), 10, 1, 2160), 1);
        assert_eq!(count(&mut Behind::default(), 10, 0, 2160), 0);
        assert_eq!(count(&mut Behind::default(), 2, 1, 2160), 0, "en kort topp");
        // A stutter of one second is nothing to care about.
        let mut behind = Behind::default();
        assert!(!(0..25).any(|n| behind.shown(LATE * 2.0, true, 720, start + Duration::from_millis(n * 40))));
    }
}
