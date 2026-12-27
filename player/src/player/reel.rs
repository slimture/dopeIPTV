//! Var i tiden det finns bild. Saknas ljudet en stund säger det om det bara ska vara
//! tyst så länge, eller om hela strömmen har hoppat.
use super::{SECOND, State};
use std::collections::VecDeque;

/// Så långt kan det vara mellan två bilder som hör ihop.
const GAP: i64 = SECOND;
const MOST: usize = 32;

/// Från och till vilken tid det är läst utan avbrott, det senaste sist.
#[derive(Default)]
pub(super) struct Reel(VecDeque<(i64, i64)>);

impl Reel {
    pub fn add(&mut self, time: i64) {
        match self.0.back_mut() {
            // Bilder kommer inte i den ordning de visas.
            Some((from, to)) if (*to - GAP..=*to + GAP).contains(&time) => (*from, *to) = ((*from).min(time), (*to).max(time)),
            _ => self.0.push_back((time, time)),
        }
        if self.0.len() > MOST {
            self.0.pop_front();
        }
    }

    pub fn clear(&mut self) {
        self.0.clear();
    }

    /// Så långt räcker bilden från `time`, och om det är säkert att den tar slut där.
    fn reach(&self, time: i64) -> (i64, bool) {
        let at = self.0.iter().rposition(|(from, to)| (from - GAP..=to + GAP).contains(&time));
        match at {
            Some(at) => (self.0[at].1.max(time), at + 1 < self.0.len()),
            None => (time, self.0.iter().any(|(from, _)| *from > time)),
        }
    }
}

impl State {
    /// Så långt räcker bilden från en tid i ljudet, och om det är säkert att den tar slut där.
    pub(super) fn picture_reaches(&self, time: i64) -> (i64, bool) {
        if !self.has_video {
            return (time, true);
        }
        let (to, over) = self.reel.reach(time + self.apart_by());
        (to - self.apart_by(), over || self.read || self.video_done)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bilden_racker_till_nasta_avbrott() {
        let mut reel = Reel::default();
        assert_eq!(reel.reach(0), (0, false), "inget är läst än");
        for n in [0, 3, 1, 2, 6, 4, 5] {
            reel.add(n * SECOND / 5);
        }
        assert_eq!(reel.reach(SECOND / 2), (6 * SECOND / 5, false));
        assert_eq!(reel.reach(9 * SECOND), (9 * SECOND, false), "dit har bilden inte kommit");
        // Ett hopp framåt, och sedan börjar tiden om.
        (0..5).for_each(|n| reel.add(5 * SECOND + n * SECOND / 5));
        assert_eq!(reel.reach(SECOND / 2), (6 * SECOND / 5, true));
        assert_eq!(reel.reach(3 * SECOND), (3 * SECOND, true));
        assert_eq!(reel.reach(5 * SECOND), (5 * SECOND + 4 * SECOND / 5, false));
        reel.add(0);
        reel.add(SECOND / 5);
        assert_eq!(reel.reach(0), (SECOND / 5, false), "det senaste gäller");
    }
}
