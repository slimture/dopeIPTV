//! When a window drawn with EGL should switch to HDR and back. The rules are the same on Linux
//! and Android, and have nothing from either system, so that they can be tested everywhere.
//!
//! The film never waits for the switch: until the system has said yes it is converted to a normal
//! picture, as before. What is sent is always PQ in BT.2020, also for HLG, which the renderer converts.
use crate::demux::Mastering;
use crate::video::{Transfer, VideoFormat, light};
use std::ffi::c_void;
use std::time::{Duration, Instant};

/// How often the light data alone may be changed: a display can flicker when it changes.
const STEADY: Duration = Duration::from_secs(10);
/// If the system says no in the middle of a film, it stays that way for at least this long.
const AGAIN: Duration = Duration::from_secs(2);

/// What the system is told about a picture in HDR.
#[derive(Clone, Copy, PartialEq, Debug)]
pub(crate) struct Light {
    /// The brightest pixel in cd/m², rounded up to the nearest fifty. Between 100 and 10,000.
    pub most: u32,
    /// The brightest picture on average, or zero when it is not stated. Never above `most`.
    pub average: u32,
    /// The display the film was made on, if the data is reasonable.
    pub screen: Option<Mastering>,
}

impl Light {
    /// Nothing when the picture is not in HDR.
    pub fn of(format: &VideoFormat) -> Option<Self> {
        let colour = format.colours();
        if colour.transfer == Transfer::Sdr {
            return None;
        }
        let most = ((light::peak(&colour) / 50.0).ceil() as u32 * 50).clamp(100, 10_000);
        let average = colour.light.map_or(0, |l| u32::from(l.1)).min(most);
        let inside = |(x, y): (u16, u16)| y > 0 && u32::from(x) + u32::from(y) <= 50_000;
        let sane = |m: &Mastering| {
            m.primaries.into_iter().chain([m.white]).all(inside)
                && (1_000_000..=100_000_000).contains(&m.brightest) && m.darkest <= 10_000
        };
        Some(Self { most, average, screen: colour.mastering.filter(sane) })
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub(crate) enum Answer {
    /// The next picture may be HDR.
    Yes,
    /// The system has not answered yet.
    Wait,
    /// The display or the system cannot do it.
    No,
}

/// What is specific to each system. Everything is called in the display thread, and nothing may wait.
pub(crate) trait Dresser: Send {
    /// The window from now on, or null. The previous one is not touched again.
    fn window(&mut self, window: usize);
    /// Can this be shown as HDR?
    fn ask(&mut self, light: &Light) -> Answer;
    /// Receives what has come. True when the latest `ask` has not got its answer yet.
    fn waiting(&mut self) -> bool {
        false
    }
    /// What `eglCreateWindowSurface` gets for a surface in HDR. Called right before it.
    fn attributes(&mut self) -> &[i32] {
        &[0x3038]
    }
    /// EGL has made a new surface on the window. False when it cannot be used for HDR.
    fn made(&mut self, _surface: *mut c_void, _wide: bool) -> bool {
        true
    }
    /// Called right before the buffer swap, and applies to the picture shown then.
    fn show(&mut self, surface: *mut c_void, light: Option<&Light>);
}

/// What applies to the next picture.
#[derive(Default)]
pub(crate) struct Rules {
    on: bool,
    /// The film's latest picture, in HDR or not.
    want: Option<Light>,
    /// What is shown as HDR now.
    told: Option<Light>,
    changed: Option<Instant>,
    rest: Option<Instant>,
    /// The window could not be drawn in with ten bits.
    broken: bool,
}

impl Rules {
    pub fn on(&mut self, on: bool) {
        if self.on != on {
            (self.on, self.broken, self.rest) = (on, false, None);
        }
    }

    /// A new window starts over.
    pub fn window(&mut self) {
        (self.told, self.changed, self.rest, self.broken) = (None, None, None, false);
    }

    /// The surface for HDR could not be made. It is not tried again in the same window.
    pub fn broke(&mut self) {
        (self.told, self.broken) = (None, true);
    }

    /// How the next picture is to be shown. Without a picture it stays as it was, so that nothing is
    /// switched twice between two films. `ask` is called only when the film is in HDR and the program has
    /// said that the display can do it.
    pub fn next(&mut self, picture: Option<Option<Light>>, ask: impl FnOnce(&Light) -> Answer, now: Instant) -> Option<Light> {
        if let Some(light) = picture {
            self.want = light;
        }
        let resting = self.rest.is_some_and(|until| now < until);
        let Some(mut want) = self.want.filter(|_| self.on && !self.broken && !resting) else {
            self.told = None;
            return None;
        };
        if let Some(told) = self.told
            && self.changed.is_some_and(|at| now.saturating_duration_since(at) < STEADY)
        {
            want = told;
        }
        match ask(&want) {
            Answer::Yes if self.told != Some(want) => (self.told, self.changed) = (Some(want), Some(now)),
            Answer::Yes | Answer::Wait => {}
            Answer::No => {
                if self.told.take().is_some() {
                    self.rest = Some(now + AGAIN);
                }
            }
        }
        self.told
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::video::{Colour, Primaries};

    pub fn light(most: u32) -> Light {
        Light { most, average: 0, screen: None }
    }

    fn never(_: &Light) -> Answer {
        panic!("ingen ska fråga")
    }

    const FILM: Option<Option<Light>> = Some(Some(Light { most: 1000, average: 0, screen: None }));

    #[test]
    fn utan_ett_ord_fran_programmet_ar_allt_som_forut() {
        let (mut rules, now) = (Rules::default(), Instant::now());
        assert_eq!(rules.next(FILM, never, now), None);
        rules.on(true);
        assert_eq!(rules.next(Some(None), never, now), None, "vanlig bild");
        assert_eq!(rules.next(None, never, now), None, "ingen bild än");
    }

    #[test]
    fn filmen_gar_omraknad_tills_systemet_svarar() {
        let (mut rules, now) = (Rules::default(), Instant::now());
        rules.on(true);
        assert_eq!(rules.next(FILM, |_| Answer::Wait, now), None);
        assert_eq!(rules.next(FILM, |_| Answer::Yes, now), Some(light(1000)));
        assert_eq!(rules.next(None, |_| Answer::Yes, now), Some(light(1000)), "svart mellan två filmer");
        assert_eq!(rules.next(FILM, |_| Answer::Wait, now), Some(light(1000)), "det som gäller står kvar");
        assert_eq!(rules.next(Some(None), never, now), None, "vanlig film, genast");
        assert_eq!(rules.next(FILM, |_| Answer::Yes, now), Some(light(1000)), "och tillbaka, genast");
        rules.on(false);
        assert_eq!(rules.next(FILM, never, now), None);
    }

    #[test]
    fn en_skarm_som_inte_kan_langre_far_vara_i_fred() {
        let (mut rules, now) = (Rules::default(), Instant::now());
        rules.on(true);
        assert_eq!(rules.next(FILM, |_| Answer::No, now), None);
        assert_eq!(rules.next(FILM, |_| Answer::Yes, now), Some(light(1000)), "ett nej före bytet kostar inget");
        assert_eq!(rules.next(FILM, |_| Answer::No, now), None);
        assert_eq!(rules.next(FILM, never, now + AGAIN / 2), None);
        assert_eq!(rules.next(FILM, |_| Answer::Yes, now + AGAIN), Some(light(1000)));
    }

    #[test]
    fn ett_fonster_som_inte_gar_provas_en_gang() {
        let (mut rules, now) = (Rules::default(), Instant::now());
        rules.on(true);
        assert!(rules.next(FILM, |_| Answer::Yes, now).is_some());
        rules.broke();
        assert_eq!(rules.next(FILM, never, now + STEADY), None);
        rules.window();
        assert!(rules.next(FILM, |_| Answer::Yes, now).is_some());
    }

    #[test]
    fn ljuset_byts_inte_hela_tiden() {
        let (mut rules, now) = (Rules::default(), Instant::now());
        rules.on(true);
        assert!(rules.next(FILM, |_| Answer::Yes, now).is_some());
        let other = Some(Some(light(4000)));
        let same = |asked: &Light| {
            assert_eq!(asked.most, 1000);
            Answer::Yes
        };
        assert_eq!(rules.next(other, same, now + STEADY / 2), Some(light(1000)));
        assert_eq!(rules.next(other, |_| Answer::Yes, now + STEADY), Some(light(4000)));
    }

    #[test]
    fn orimliga_uppgifter_skickas_inte() {
        let mut format = VideoFormat { width: 1920, height: 1080, ..VideoFormat::default() };
        assert_eq!(Light::of(&format), None);
        let good = Mastering { primaries: [(34_000, 16_000), (13_250, 34_500), (7500, 3000)], white: (15_635, 16_450), brightest: 10_000_000, darkest: 50 };
        let mut of = |mastering, light, transfer| {
            format.colour = Colour { transfer, primaries: Primaries::Bt2020, mastering, light, ..Colour::default() };
            Light::of(&format).unwrap()
        };
        assert_eq!(of(Some(good), Some((812, 200)), Transfer::Pq), Light { most: 850, average: 200, screen: Some(good) });
        assert_eq!(of(None, Some((812, 9000)), Transfer::Pq).average, 850);
        assert_eq!(of(None, None, Transfer::Hlg), light(1000));
        for bad in [
            Mastering { white: (0, 0), ..good }, Mastering { white: (40_000, 40_000), ..good }, Mastering { brightest: u32::MAX, ..good },
            Mastering { brightest: 0, ..good }, Mastering { darkest: 9_000_000, ..good },
        ] {
            assert_eq!(of(Some(bad), Some((0, 0)), Transfer::Pq).screen, None);
        }
    }
}
