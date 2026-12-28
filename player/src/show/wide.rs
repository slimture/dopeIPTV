//! När ett fönster som ritas med EGL ska gå över till HDR och tillbaka. Reglerna är desamma i Linux
//! och på Android, och har inget från något av systemen, så att de går att prova överallt.
//!
//! Filmen väntar aldrig på bytet: tills systemet har sagt ja räknas den om till vanlig bild, som förut.
//! Det som skickas är alltid PQ i BT.2020, också för HLG, som ritaren räknar om.
use crate::demux::Mastering;
use crate::video::{Transfer, VideoFormat, light};
use std::ffi::c_void;
use std::time::{Duration, Instant};

/// Så ofta får bara ljusuppgifterna bytas: en skärm kan blinka till när de ändras.
const STEADY: Duration = Duration::from_secs(10);
/// Säger systemet nej mitt i en film får det vara så minst så här länge.
const AGAIN: Duration = Duration::from_secs(2);

/// Det som systemet får veta om en bild i HDR.
#[derive(Clone, Copy, PartialEq, Debug)]
pub(crate) struct Light {
    /// Ljusaste punkten i cd/m², avrundad uppåt till femtio. Mellan 100 och 10 000.
    pub most: u32,
    /// Ljusaste bilden i genomsnitt, eller noll när det inte sägs. Aldrig över `most`.
    pub average: u32,
    /// Skärmen som filmen gjordes på, om uppgifterna är rimliga.
    pub screen: Option<Mastering>,
}

impl Light {
    /// Inget när bilden inte är i HDR.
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
    /// Nästa bild får vara HDR.
    Yes,
    /// Systemet har inte svarat än.
    Wait,
    /// Skärmen eller systemet kan inte.
    No,
}

/// Det som är eget för varje system. Allt anropas i visningstråden, och inget får vänta.
pub(crate) trait Dresser: Send {
    /// Fönstret från och med nu, eller noll. Det förra rörs inte mer.
    fn window(&mut self, window: usize);
    /// Går det att visa det här som HDR?
    fn ask(&mut self, light: &Light) -> Answer;
    /// Tar emot det som har kommit. Sant när det senaste `ask` ännu inte har fått sitt svar.
    fn waiting(&mut self) -> bool {
        false
    }
    /// Det som `eglCreateWindowSurface` ska få för en yta i HDR. Anropas precis före det.
    fn attributes(&mut self) -> &[i32] {
        &[0x3038]
    }
    /// EGL har gjort en ny yta på fönstret. Falskt när den inte går att använda för HDR.
    fn made(&mut self, _surface: *mut c_void, _wide: bool) -> bool {
        true
    }
    /// Anropas precis före bytet av buffert, och gäller bilden som då visas.
    fn show(&mut self, surface: *mut c_void, light: Option<&Light>);
}

/// Vad som gäller för nästa bild.
#[derive(Default)]
pub(crate) struct Rules {
    on: bool,
    /// Filmens sista bild, i HDR eller inte.
    want: Option<Light>,
    /// Det som visas som HDR nu.
    told: Option<Light>,
    changed: Option<Instant>,
    rest: Option<Instant>,
    /// Fönstret gick inte att rita i med tio bitar.
    broken: bool,
}

impl Rules {
    pub fn on(&mut self, on: bool) {
        if self.on != on {
            (self.on, self.broken, self.rest) = (on, false, None);
        }
    }

    /// Ett nytt fönster börjar om.
    pub fn window(&mut self) {
        (self.told, self.changed, self.rest, self.broken) = (None, None, None, false);
    }

    /// Ytan för HDR gick inte att göra. Det provas inte igen i samma fönster.
    pub fn broke(&mut self) {
        (self.told, self.broken) = (None, true);
    }

    /// Hur nästa bild ska visas. Utan bild är det som det var, så att inget byts två gånger mellan
    /// två filmer. `ask` anropas bara när filmen är i HDR och programmet har sagt att skärmen kan.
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
