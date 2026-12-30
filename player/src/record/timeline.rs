//! One single timeline for the recording, which only goes forward. The broadcast's own
//! times can jump, wrap around or start over, and then the new is joined to the old.
//! All tracks get the same offset, so that picture and sound do not drift apart.
use std::collections::HashMap;

pub const SECOND: i64 = 90_000;
/// The counter in TS wraps around here.
pub const WRAP: i64 = 1 << 33;
/// Gaps smaller than this after an interruption may remain: the times are probably the same.
pub const HOLE: i64 = SECOND;
/// If the broadcast changes, only rounding may remain.
pub const ROUNDING: i64 = SECOND / 10;
/// The tracks can lie this far apart in the same stream.
const APART: i64 = 10 * SECOND;
/// This many offsets apply at the same time: the sound reaches a jump after the picture.
const REMEMBER: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// The time increases for each packet.
    Steady,
    /// Pictures whose time for decoding is not known: the time jumps back and forth a little.
    Shuffled,
    /// Text, which comes now and then and never gets to decide anything.
    Sparse,
}

struct Offset {
    by: i64,
    number: u64,
}

struct Line {
    last: i64,
    step: i64,
    /// The number of the offset that the track used last.
    used: u64,
    broken: bool,
}

#[derive(Default)]
pub struct Timeline {
    /// The newest first.
    offsets: Vec<Offset>,
    lines: HashMap<u32, Line>,
    front: i64,
    tolerance: i64,
    /// The offset that applies after the interruption, when some track has got past it.
    settled: Option<u64>,
    /// Times the time was joined.
    pub joined: u64,
}

/// The time nearest `near`, whichever lap it is.
fn closest(time: i64, near: i64) -> i64 {
    near + (time - near + WRAP / 2).rem_euclid(WRAP) - WRAP / 2
}

impl Timeline {
    /// What comes now does not connect to what came before. If the time differs by more than
    /// `tolerance` it is recalculated.
    pub fn broken(&mut self, tolerance: i64) {
        self.lines.values_mut().for_each(|l| l.broken = true);
        (self.tolerance, self.settled) = (tolerance, None);
    }

    /// The track continues exactly where it ended.
    pub fn intact(&mut self, track: u32) {
        self.lines.get_mut(&track).into_iter().for_each(|l| l.broken = false);
    }

    /// From now on the track counts time in another way, so that the last lay here.
    pub fn recount(&mut self, track: u32, last: i64) {
        self.lines.get_mut(&track).into_iter().for_each(|l| l.last = last);
    }

    /// Something has shown where in time we are. Only then can a text be placed.
    pub fn has_begun(&self) -> bool {
        !self.offsets.is_empty()
    }

    /// The time in the recording, and how much of the beginning lies before what has already
    /// been taken. Nothing when all of it does. `length` is zero when it is not known.
    pub fn place(&mut self, track: u32, raw: u64, length: i64, kind: Kind) -> Option<(i64, i64)> {
        let raw = (raw as i64).rem_euclid(WRAP);
        let line = self.lines.get(&track).filter(|_| kind != Kind::Sparse);
        let expected = line.map_or(self.front, |l| l.last + l.step);
        let times = self.offsets.iter().map(|o| (closest(raw + o.by, expected), o.number));
        let best = times.min_by_key(|t| (t.0 - expected).abs());
        let fits = |&(time, number): &(i64, u64)| {
            let away = time - expected;
            let Some(line) = line else { return away.abs() <= APART };
            let shared = number > line.used || line.broken && self.settled == Some(number);
            match (shared, line.broken, kind) {
                (true, ..) => away.abs() <= APART,
                (_, true, _) => away.abs() <= self.tolerance,
                (.., Kind::Shuffled) => (-2 * SECOND..=APART).contains(&away),
                _ => (-ROUNDING..=APART).contains(&away),
            }
        };
        let (time, number) = match best.filter(fits) {
            Some(found) => found,
            None if kind == Kind::Sparse => return None,
            None => {
                let number = self.offsets.first().map_or(1, |o| o.number + 1);
                self.joined += u64::from(number > 1);
                self.offsets.insert(0, Offset { by: expected - raw, number });
                self.offsets.truncate(REMEMBER);
                (expected, number)
            }
        };
        if kind == Kind::Sparse {
            return Some((time, 0));
        }
        let line = self.lines.entry(track).or_insert(Line { last: i64::MIN, step: 0, used: number, broken: false });
        if line.broken && self.settled.is_none() {
            self.settled = Some(number);
        }
        // Before the track has caught up with itself it is the same content once more.
        let crossing = line.broken || number > line.used;
        let mut over = 0;
        if crossing {
            if time.max(time + length - 1) <= line.last {
                return None;
            }
            over = if length > 0 { (line.last + line.step - time).max(0) } else { 0 };
            if over >= length && length > 0 {
                return None;
            }
        }
        let time = if kind == Kind::Steady && over == 0 { time.max(line.last.saturating_add(1)) } else { time };
        if time > line.last {
            // A gap says nothing about how far a packet reaches.
            let hole = line.step > 0 && time - expected > ROUNDING;
            if !crossing && !hole && line.last != i64::MIN {
                line.step = (time - line.last).min(SECOND / 5);
            }
            line.last = time;
        }
        if length > 0 {
            line.step = length;
        }
        (line.used, line.broken) = (number, false);
        self.front = self.front.max(time);
        Some((time, over))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Kind::*;

    fn run(t: &mut Timeline, track: u32, raws: impl IntoIterator<Item = i64>) -> Vec<Option<i64>> {
        raws.into_iter().map(|raw| t.place(track, raw.rem_euclid(WRAP) as u64, 0, Steady).map(|p| p.0)).collect()
    }

    #[test]
    fn slar_runt_utan_skarv() {
        let mut t = Timeline::default();
        let got = run(&mut t, 1, (0..10).map(|n| WRAP - 10_000 + n * 3600));
        assert_eq!(got, (0..10).map(|n| Some(n * 3600)).collect::<Vec<_>>());
        assert_eq!(t.joined, 0);
    }

    #[test]
    fn ett_hopp_utan_forvarning_galler_alla_spar() {
        let mut t = Timeline::default();
        for n in 0..100 {
            run(&mut t, 1, [n * 3600]);
            run(&mut t, 2, [n * 3600 - 9000]); // The sound lies behind.
        }
        // The picture jumps first. The sound from before the jump comes late and belongs to the old.
        let far = 5_000_000_000;
        assert_eq!(run(&mut t, 1, [far, far + 3600]), [Some(360_000), Some(363_600)]);
        assert_eq!(run(&mut t, 2, [100 * 3600 - 9000]), [Some(351_000)]);
        assert_eq!(run(&mut t, 2, [far - 3600, far]), [Some(356_400), Some(360_000)]);
        // Backwards is also a jump.
        assert_eq!(run(&mut t, 1, [50, 3650]), [Some(367_200), Some(370_800)]);
        assert_eq!((run(&mut t, 2, [50]), t.joined), (vec![Some(367_200)], 2));
        // Text comes along, but times that fit nowhere are discarded.
        assert_eq!((t.place(3, 50, 0, Sparse), t.place(3, 1 << 32, 0, Sparse)), (Some((367_200, 0)), None));
    }

    #[test]
    fn efter_ett_avbrott() {
        let mut t = Timeline::default();
        for n in 0..100 {
            run(&mut t, 1, [n * 3600]);
            run(&mut t, 2, [n * 3600 + 1800]);
        }
        t.broken(HOLE);
        // Half a second is missing: the gap remains.
        assert_eq!(run(&mut t, 1, [112 * 3600]), [Some(112 * 3600)]);
        assert_eq!(run(&mut t, 2, [112 * 3600]), [Some(112 * 3600)]);
        t.broken(HOLE);
        // Five seconds are missing: they are joined, and the sound follows the picture although it is further away.
        assert_eq!(run(&mut t, 1, [250 * 3600]), [Some(113 * 3600)]);
        assert_eq!(run(&mut t, 2, [285 * 3600]), [Some(148 * 3600)]);
        t.broken(HOLE);
        // What comes again is discarded until the track has caught up.
        assert_eq!(run(&mut t, 1, [249 * 3600, 250 * 3600, 251 * 3600]), [None, None, Some(114 * 3600)]);
    }

    #[test]
    fn ljud_som_kommer_delvis_igen() {
        let mut t = Timeline::default();
        let put = |t: &mut Timeline, raw: u64| t.place(1, raw, 5760, Steady);
        assert_eq!((put(&mut t, 1000), put(&mut t, 6760)), (Some((0, 0)), Some((5760, 0))));
        t.broken(HOLE);
        // The end of the previous one was at 12,520.
        assert_eq!((put(&mut t, 6000), put(&mut t, 11_000), put(&mut t, 16_760)), (None, Some((10_000, 1520)), Some((15_760, 0))));
    }

    /// The pace after the gap is the same as before, so it is not a splice.
    #[test]
    fn ett_hal_utan_avbrott() {
        let mut t = Timeline::default();
        let raws: Vec<i64> = (0..100).map(|n| n * 2160 + if n >= 50 { 56_000 } else { 0 }).collect();
        assert_eq!(run(&mut t, 1, raws.clone()), raws.into_iter().map(Some).collect::<Vec<_>>());
        assert_eq!(t.joined, 0);
    }

    #[test]
    fn aldrig_bakat() {
        let mut t = Timeline::default();
        assert_eq!(run(&mut t, 1, [0, 3000, 2990, 3000, 6000]), [Some(0), Some(3000), Some(3001), Some(3002), Some(6000)]);
        let shuffled: Vec<_> = [0, 14_400, 7200, 3600, 10_800].map(|p| t.place(2, p, 0, Shuffled).unwrap().0).into();
        assert_eq!(shuffled, [0, 14_400, 7200, 3600, 10_800]);
    }
}
