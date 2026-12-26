//! Ljudet hoppar fram när en bit av det saknas, och bilden med det. Bilderna
//! däremellan ska avkodas men inte visas. Ställs de i kö en omgång i taget är de
//! som hör till ljudet efter hoppet för sena när de väl är klara.
use super::{SECOND, State};
use std::time::{Duration, Instant};

/// Mindre än så hinner bilden ikapp ändå. Och längre bort hör tiden till något annat.
const LEAST: f64 = 0.5 * SECOND as f64;
const MOST: f64 = super::FOREIGN;
/// Så länge får bilden stå still. Hinner avkodaren inte fram visas det som finns.
const PATIENCE: Duration = Duration::from_millis(500);
/// En bild så långt före målet hör till det som hoppas över.
const OLD: i64 = SECOND / 10;

/// Hit ska bilden, och när hoppet kom.
#[derive(Clone, Copy)]
pub struct Leap(i64, Instant);

impl State {
    /// Klockan ställdes nyss om efter ljudet, och visade `before` innan. Sant vid ett hopp.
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

    /// Hit hoppar bilden just nu.
    pub(super) fn leaping(&self, now: Instant) -> Option<i64> {
        self.leap.filter(|l| now.saturating_duration_since(l.1) < PATIENCE).map(|l| l.0)
    }

    /// En bild är avkodad, och syns fram till `end`. Sant när den hoppas över.
    pub(super) fn leaps_over(&mut self, end: i64, now: Instant) -> bool {
        let over = self.leaping(now).is_some_and(|to| end <= to);
        if over {
            self.stats.dropped += 1;
        } else {
            self.leap = None;
        }
        over
    }

    /// Är den enda färdiga bilden från före hoppet, medan de rätta är på väg?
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
        // En långsam avkodare får inte hålla bilden still.
        let mut s = state(SECOND);
        let late = start + PATIENCE;
        assert!(!s.awaits_leap(late) && !s.leaps_over(SECOND / 2, late));
        // Små steg, bakåt, och en helt annan tid.
        for to in [SECOND / 4, -SECOND, 20 * SECOND] {
            let mut s = state(to);
            assert!(s.pictures.len() == 4 && !s.leaps_over(0, start), "{to}");
        }
    }
}
