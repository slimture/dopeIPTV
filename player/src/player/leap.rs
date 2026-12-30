//! The sound jumps forward when a piece of it is missing, and the picture with it. The pictures in
//! between must be decoded but not shown. If they are queued one round at a time, those that belong
//! to the sound after the jump are too late when they are finally ready.
use super::{SECOND, State};
use std::time::{Duration, Instant};

/// For less than this the picture catches up anyway. And further away the time belongs to something
/// else.
const LEAST: f64 = 0.5 * SECOND as f64;
const MOST: f64 = super::FOREIGN;
/// How long the picture may stand still. If the decoder does not get there in time, what there is is
/// shown.
const PATIENCE: Duration = Duration::from_millis(500);
/// A picture this long before the target belongs to what is skipped.
const OLD: i64 = SECOND / 10;

/// Where the picture is going, and when the jump came.
#[derive(Clone, Copy)]
pub struct Leap(i64, Instant);

impl State {
    /// The clock was just reset by the sound, and showed `before` earlier. True at a jump.
    pub(super) fn leapt(&mut self, before: Option<f64>, now: Instant) -> bool {
        let Some((before, after)) = before.zip(self.time(now)) else { return false };
        if !self.has_video || !(LEAST..MOST).contains(&(after - before)) {
            return false;
        }
        let to = after as i64;
        self.leap = Some(Leap(to, now));
        while self.pictures.get(1).is_some_and(|next| next.0 <= to) {
            self.pictures.pop_front();
            self.stats.dropped += 1;
        }
        true
    }

    /// Where the picture is jumping to right now.
    pub(super) fn leaping(&self, now: Instant) -> Option<i64> {
        self.leap.filter(|l| now.saturating_duration_since(l.1) < PATIENCE).map(|l| l.0)
    }

    /// A picture is decoded, and is visible until `end`. True when it is skipped.
    pub(super) fn leaps_over(&mut self, end: i64, now: Instant) -> bool {
        let over = self.leaping(now).is_some_and(|to| end <= to);
        if over {
            self.stats.dropped += 1;
        } else {
            self.leap = None;
        }
        over
    }

    /// Is the only finished picture from before the jump, while the right ones are on their way?
    pub(super) fn awaits_leap(&self, now: Instant) -> bool {
        self.pictures.len() == 1
            && !self.video.is_empty()
            && self.leaping(now).zip(self.pictures.front()).is_some_and(|(to, picture)| picture.0 < to - OLD)
    }
}

#[cfg(test)]
mod tests {
    use super::super::{Packet, Timed};
    use super::*;
    use std::sync::Arc;

    #[test]
    fn bilden_hoppar_med_ljudet() {
        let picture = Arc::new(super::super::pace::tests::blank());
        let start = Instant::now();
        let state = |to: i64| {
            let mut s = State { has_video: true, has_audio: true, ..State::default() };
            s.pictures = (0..4).map(|n| (n * SECOND / 25, picture.clone())).collect();
            s.video.push_back(Timed { time: None, item: Packet::default(), fresh: false, begins: false, format: None });
            s.set_time(0, start);
            let before = s.time(start);
            s.set_time(to, start);
            s.leapt(before, start);
            s
        };
        let mut s = state(SECOND);
        assert_eq!((s.pictures.len(), s.stats.dropped, s.awaits_leap(start)), (1, 3, true));
        assert!(s.leaps_over(SECOND, start) && !s.leaps_over(SECOND + 1, start) && !s.awaits_leap(start));
        assert!(!s.leaps_over(SECOND, start), "framme, så nu visas allt");
        // A slow decoder must not hold the picture still.
        let mut s = state(SECOND);
        let late = start + PATIENCE;
        assert!(!s.awaits_leap(late) && !s.leaps_over(SECOND / 2, late));
        // Small steps, backwards, and a completely different time.
        for to in [SECOND / 4, -SECOND, 20 * SECOND] {
            let mut s = state(to);
            assert!(s.pictures.len() == 4 && !s.leaps_over(0, start), "{to}");
        }
    }
}
