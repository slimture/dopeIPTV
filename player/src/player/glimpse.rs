//! While a seek takes its time, the latest picture on the way there is shown. To reach the exact place
//! everything from the whole picture before it must be fetched and decoded, and over a slow network that
//! takes seconds. It is only something to look at meanwhile: the clock, the sound and the numbers do not
//! know about it, and the place is still the one that was asked for.
use super::{Hop, SECOND, State};
use crate::video::Picture;
use std::sync::Arc;
use std::time::{Duration, Instant};

/// The picture may stand still for this long first. A seek that is faster looks the same as ever.
const PATIENCE: Duration = Duration::from_millis(500);
/// Closer to the place than this it is not worth it: the right one is here in a moment.
const LEAST: i64 = SECOND * 3 / 10;

impl Hop {
    /// Since when nothing new has been shown, also when someone seeks again and again.
    pub(super) fn after(before: Option<&Self>, now: Instant) -> Instant {
        before.map_or(now, |hop| hop.still)
    }
}

impl State {
    /// A picture is decoded, but it is before the place we are going to.
    pub(super) fn passes(&mut self, time: i64, picture: &Arc<Picture>) {
        // One is enough on the way, otherwise it would look like fast forward.
        if self.hop.is_some_and(|hop| !hop.glimpsed) && !picture.damaged {
            self.glimpse = self.from.filter(|from| from - time >= LEAST).map(|_| picture.clone());
        }
    }

    /// The picture to show while we wait for the right one.
    pub(super) fn glimpses(&mut self, now: Instant) -> Option<Arc<Picture>> {
        let hop = self.hop.as_mut().filter(|_| self.pictures.is_empty())?;
        if now.saturating_duration_since(hop.still) < PATIENCE {
            return None;
        }
        let picture = self.glimpse.take()?;
        (hop.glimpsed, hop.still) = (true, now);
        Some(picture)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn en_bild_pa_vagen_nar_det_drojer() {
        let start = Instant::now();
        let picture = |damaged| {
            let mut picture = super::super::pace::tests::blank();
            picture.damaged = damaged;
            Arc::new(picture)
        };
        let (whole, broken) = (picture(false), picture(true));
        let hop = |before: Option<&Hop>, now| Hop { to: 0, since: now, waited: Duration::ZERO, unseen: 0, still: Hop::after(before, now), glimpsed: false, haul: Default::default() };
        let state = || State { from: Some(5 * SECOND), hop: Some(hop(None, start)), ..State::default() };
        let at = |ms| start + Duration::from_millis(ms);

        let mut s = state();
        assert!(s.glimpses(at(900)).is_none(), "inget är avkodat");
        s.passes(SECOND, &whole);
        assert!(s.glimpses(at(499)).is_none(), "för tidigt");
        assert!(s.glimpses(at(500)).is_some());
        s.passes(2 * SECOND, &whole);
        assert!(s.glimpses(at(5000)).is_none(), "bara en på vägen");
        // Again and again: at most two each second, but not none at all.
        s.hop = Some(hop(s.hop.as_ref(), at(600)));
        s.passes(SECOND, &whole);
        assert!(s.glimpses(at(999)).is_none() && s.glimpses(at(1000)).is_some());

        // A broken one is never shown, and not one that is almost there.
        let mut s = state();
        s.passes(SECOND, &broken);
        assert!(s.glimpses(at(900)).is_none());
        s.passes(SECOND, &whole);
        s.passes(5 * SECOND - LEAST + 1, &whole);
        assert!(s.glimpses(at(900)).is_none());
        // The right one is ready, or nobody has asked for a seek.
        let mut s = state();
        s.passes(SECOND, &whole);
        s.pictures.push_back((5 * SECOND, whole.clone()));
        assert!(s.glimpses(at(900)).is_none());
        let mut s = State { hop: None, ..state() };
        s.passes(SECOND, &whole);
        assert!(s.glimpse.is_none() && s.glimpses(at(900)).is_none());
    }
}
