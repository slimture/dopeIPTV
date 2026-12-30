//! Where in time there is picture. If the sound is missing for a while, this tells whether to just
//! stay silent that long, or whether the whole stream has jumped.
use super::{SECOND, State};
use std::collections::VecDeque;

/// Two pictures that belong together can be this far apart.
const GAP: i64 = SECOND;
const MOST: usize = 32;
/// If this much is missing, though no more than `GAP`, it is a gap within one and the same picture.
const HOLE: i64 = SECOND / 4;
/// And this much in the sound, which can come in rather large packets.
const SILENT: i64 = 2 * SECOND / 5;

/// From and to which time it has been read without interruption, the latest last.
#[derive(Default)]
pub(super) struct Reel(VecDeque<(i64, i64)>, Holes, Missing);

/// Where the sound was last missing, and up to here what is missing in both is already counted.
#[derive(Default)]
struct Missing {
    sound: Option<(i64, i64)>,
    until: Option<i64>,
}

/// Between which times pictures are missing.
type Holes = VecDeque<(i64, i64)>;

impl Reel {
    pub fn add(&mut self, time: i64) {
        // The one shown last in a group is read first, so the gap can shrink or be filled afterwards.
        if let Some(at) = self.1.iter().position(|(from, to)| (from + 1..*to).contains(&time)) {
            let (from, to) = self.1[at];
            self.1.remove(at);
            let left = [(from, time), (time, to)];
            left.into_iter().filter(|(a, b)| b - a > HOLE).rev().for_each(|part| self.1.insert(at, part));
        }
        if let Some((_, to)) = self.0.back().filter(|(_, to)| time - to > HOLE) {
            self.1.push_back((*to, time));
            if self.1.len() > MOST {
                self.1.pop_front();
            }
        }
        match self.0.back_mut() {
            // Pictures do not arrive in the order they are shown.
            Some((from, to)) if (*to - GAP..=*to + GAP).contains(&time) => (*from, *to) = ((*from).min(time), (*to).max(time)),
            _ => self.0.push_back((time, time)),
        }
        if self.0.len() > MOST {
            self.0.pop_front();
        }
    }

    pub fn clear(&mut self) {
        self.0.clear();
        self.1.clear();
        self.2 = Missing::default();
    }

    /// The next sound belongs to `to`, and the previous to `from`.
    pub fn sound(&mut self, from: i64, to: i64) {
        if to - from > SILENT {
            self.2.sound = Some((from, to));
        }
    }

    /// How far the picture reaches from `time`, and whether it is certain that it ends there.
    fn reach(&self, time: i64) -> (i64, bool) {
        let at = self.0.iter().rposition(|(from, to)| (from - GAP..=to + GAP).contains(&time));
        match at {
            Some(at) => (self.0[at].1.max(time), at + 1 < self.0.len()),
            None => (time, self.0.iter().any(|(from, _)| *from > time)),
        }
    }
}

impl State {
    /// This many seconds of both picture and sound are missing in what just arrived, and never come.
    /// Picture and sound now reach `front`.
    pub(super) fn missing(&mut self, front: i64) -> f64 {
        let before = self.reel.2.until.replace(front).unwrap_or(front);
        let sound = if self.has_audio { self.reel.2.sound } else { Some((before, front)) };
        let Some(sound) = sound.filter(|sound| sound.1 > before) else { return 0.0 };
        let Some(picture) = self.picture_hole(sound.0, sound.1) else { return 0.0 };
        let (from, to) = (sound.0.max(picture.0), sound.1.min(picture.1));
        if front < to || to - from <= HOLE {
            return 0.0;
        }
        self.reel.2.sound = None; // Counted once.
        (to - from) as f64 / SECOND as f64
    }

    /// Between which times picture is certainly missing, when the sound is missing from `from` to `to`.
    pub(super) fn picture_hole(&self, from: i64, to: i64) -> Option<(i64, i64)> {
        if !self.has_video {
            return Some((from, to));
        }
        let apart = self.apart_by();
        let hole = self.reel.1.iter().rfind(|(a, b)| *a < to + apart && *b > from + apart)?;
        Some((hole.0 - apart, hole.1 - apart))
    }

    /// How far the picture reaches from a time in the sound, and whether it is certain that it ends there.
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
        // A jump forward, and then the time starts over.
        (0..5).for_each(|n| reel.add(5 * SECOND + n * SECOND / 5));
        assert_eq!(reel.reach(SECOND / 2), (6 * SECOND / 5, true));
        assert_eq!(reel.reach(3 * SECOND), (3 * SECOND, true));
        assert_eq!(reel.reach(5 * SECOND), (5 * SECOND + 4 * SECOND / 5, false));
        reel.add(0);
        reel.add(SECOND / 5);
        assert_eq!(reel.reach(0), (SECOND / 5, false), "det senaste gäller");
    }

    #[test]
    fn korta_hal_i_bilden() {
        let mut state = State { has_video: true, ..State::default() };
        let at = |n: i64| n * SECOND / 25;
        [0, 3, 1, 2, 6, 4, 5].iter().for_each(|n| state.reel.add(at(*n)));
        assert_eq!(state.picture_hole(at(6), at(30)), None);
        // Picture 21 is read before 18-20, but 7-17 never come.
        state.reel.add(at(21));
        assert_eq!(state.picture_hole(at(5), at(30)), Some((at(6), at(21))));
        (18..21).rev().for_each(|n| state.reel.add(at(n)));
        assert_eq!(state.picture_hole(at(5), at(30)), Some((at(6), at(18))));
        // A group that was only in a different order is not a gap.
        (7..18).for_each(|n| state.reel.add(at(n)));
        assert_eq!(state.picture_hole(at(5), at(30)), None);
        state.has_video = false;
        assert_eq!(state.picture_hole(at(5), at(30)), Some((at(5), at(30))));
    }

    #[test]
    fn det_som_saknas_i_bada_raknas_en_gang() {
        let at = |n: i64| n * SECOND / 25;
        let mut state = State { has_video: true, has_audio: true, ..State::default() };
        (0..10).for_each(|n| state.reel.add(at(n)));
        assert_eq!(state.missing(at(8)), 0.0);
        // The sound after the piece comes first, and then the picture.
        state.reel.sound(at(8), at(37));
        assert_eq!(state.missing(at(9)), 0.0);
        state.reel.add(at(35));
        assert_eq!((state.missing(at(37)), state.missing(at(38))), (26.0 / 25.0, 0.0));
        // Only the sound goes silent.
        (36..80).for_each(|n| state.reel.add(at(n)));
        state.reel.sound(at(40), at(70));
        assert_eq!(state.missing(at(70)), 0.0);
    }
}
