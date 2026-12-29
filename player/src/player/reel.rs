//! Var i tiden det finns bild. Saknas ljudet en stund säger det om det bara ska vara
//! tyst så länge, eller om hela strömmen har hoppat.
use super::{SECOND, State};
use std::collections::VecDeque;

/// Så långt kan det vara mellan två bilder som hör ihop.
const GAP: i64 = SECOND;
const MOST: usize = 32;
/// Fattas så mycket, fast det inte är mer än `GAP`, är det ett hål i en och samma bild.
const HOLE: i64 = SECOND / 4;
/// Och så mycket i ljudet, som kan ligga i ganska stora paket.
const SILENT: i64 = 2 * SECOND / 5;

/// Från och till vilken tid det är läst utan avbrott, det senaste sist.
#[derive(Default)]
pub(super) struct Reel(VecDeque<(i64, i64)>, Holes, Missing);

/// Var ljudet senast fattades, och hit är det som fattas i båda redan räknat.
#[derive(Default)]
struct Missing {
    sound: Option<(i64, i64)>,
    until: Option<i64>,
}

/// Mellan vilka tider det fattas bilder.
type Holes = VecDeque<(i64, i64)>;

impl Reel {
    pub fn add(&mut self, time: i64) {
        // Den som visas sist i en grupp läses först, så hålet kan krympa eller fyllas efteråt.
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
        self.1.clear();
        self.2 = Missing::default();
    }

    /// Nästa ljud hör till `to`, och det förra till `from`.
    pub fn sound(&mut self, from: i64, to: i64) {
        if to - from > SILENT {
            self.2.sound = Some((from, to));
        }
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
    /// Så många sekunder av både bilden och ljudet saknas i det som just kom, och aldrig kommer.
    /// Bild och ljud räcker nu till `front`.
    pub(super) fn missing(&mut self, front: i64) -> f64 {
        let before = self.reel.2.until.replace(front).unwrap_or(front);
        let sound = if self.has_audio { self.reel.2.sound } else { Some((before, front)) };
        let Some(sound) = sound.filter(|sound| sound.1 > before) else { return 0.0 };
        let Some(picture) = self.picture_hole(sound.0, sound.1) else { return 0.0 };
        let (from, to) = (sound.0.max(picture.0), sound.1.min(picture.1));
        if front < to || to - from <= HOLE {
            return 0.0;
        }
        self.reel.2.sound = None; // Räknas en gång.
        (to - from) as f64 / SECOND as f64
    }

    /// Mellan vilka tider det säkert fattas bild, när ljudet fattas från `from` till `to`.
    pub(super) fn picture_hole(&self, from: i64, to: i64) -> Option<(i64, i64)> {
        if !self.has_video {
            return Some((from, to));
        }
        let apart = self.apart_by();
        let hole = self.reel.1.iter().rfind(|(a, b)| *a < to + apart && *b > from + apart)?;
        Some((hole.0 - apart, hole.1 - apart))
    }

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

    #[test]
    fn korta_hal_i_bilden() {
        let mut state = State { has_video: true, ..State::default() };
        let at = |n: i64| n * SECOND / 25;
        [0, 3, 1, 2, 6, 4, 5].iter().for_each(|n| state.reel.add(at(*n)));
        assert_eq!(state.picture_hole(at(6), at(30)), None);
        // Bild 21 läses före 18-20, men 7-17 kommer aldrig.
        state.reel.add(at(21));
        assert_eq!(state.picture_hole(at(5), at(30)), Some((at(6), at(21))));
        (18..21).rev().for_each(|n| state.reel.add(at(n)));
        assert_eq!(state.picture_hole(at(5), at(30)), Some((at(6), at(18))));
        // En grupp som bara låg i en annan ordning är inget hål.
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
        // Ljudet efter stycket kommer först, och bilden sedan.
        state.reel.sound(at(8), at(37));
        assert_eq!(state.missing(at(9)), 0.0);
        state.reel.add(at(35));
        assert_eq!((state.missing(at(37)), state.missing(at(38))), (26.0 / 25.0, 0.0));
        // Bara ljudet tystnar.
        (36..80).for_each(|n| state.reel.add(at(n)));
        state.reel.sound(at(40), at(70));
        assert_eq!(state.missing(at(70)), 0.0);
    }
}
