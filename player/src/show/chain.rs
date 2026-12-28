//! När Windows ska visa bilden som HDR, och vad skärmen får veta om filmen. Utan något från
//! Windows, så att reglerna går att prova överallt. Resten ligger i `dxgi.rs`.
//!
//! Vanlig bild ritas som alltid i fönstret. HDR ritas i en egen svängkedja som ligger ovanpå, och
//! den byggs vid sidan om medan filmen går vidare omräknad. Så kan den komma och gå utan att
//! bilden stannar, och går något fel ligger fönstret kvar under.
use crate::video::light::peak;
use crate::video::{Colour, Transfer};
use std::time::{Duration, Instant};

/// Gick det inte försöker vi igen efter så lång tid.
const AGAIN: Duration = Duration::from_secs(5);
/// Så många gånger i rad får det gå fel i samma fönster.
const TRIES: u32 = 3;
/// Så ofta får det sägas nytt om filmens ljus, för skärmen kan ställa om sig av det.
const STEADY: Duration = Duration::from_secs(10);

/// Vad nästa bild ska ritas i.
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Step {
    /// Fönstret, som förut.
    Plain,
    /// Fönstret, och svängkedjan ska byggas vid sidan om.
    Build,
    /// Svängkedjan.
    Wide,
}

#[derive(Clone, Copy, PartialEq, Debug, Default)]
enum Phase {
    #[default]
    Rest,
    Building,
    Ready,
}

#[derive(Default)]
pub(super) struct Rules {
    phase: Phase,
    wide: bool,
    fails: u32,
    rest: Option<Instant>,
}

impl Rules {
    /// `can`: programmet har sagt ja och skärmen är i HDR-läge. `picture`: är bilden i HDR, eller
    /// inget när det inte finns någon. Då är det som det var, så att inget byts två gånger mellan
    /// två filmer.
    pub(super) fn next(&mut self, can: bool, picture: Option<bool>, now: Instant) -> Step {
        if !can || picture == Some(false) {
            (self.phase, self.wide) = (Phase::Rest, false);
            return Step::Plain;
        }
        let want = picture.unwrap_or(self.wide);
        match self.phase {
            Phase::Ready if want => {
                self.wide = true;
                Step::Wide
            }
            Phase::Rest if want && self.fails < TRIES && self.rest.is_none_or(|until| now >= until) => {
                self.phase = Phase::Building;
                Step::Build
            }
            _ => Step::Plain,
        }
    }

    /// Svängkedjan finns och ska vara kvar, också när inget ritas i den just nu.
    pub(super) fn keeps(&self) -> bool {
        self.phase == Phase::Ready
    }

    /// Svängkedjan är byggd. Falskt när ingen vill ha den längre.
    pub(super) fn built(&mut self) -> bool {
        let wanted = self.phase == Phase::Building;
        if wanted {
            self.phase = Phase::Ready;
        }
        wanted
    }

    /// Den gick inte att bygga, eller att visa.
    pub(super) fn failed(&mut self, now: Instant) {
        (self.phase, self.wide, self.fails, self.rest) = (Phase::Rest, false, self.fails + 1, Some(now + AGAIN));
    }

    /// En bild kom fram i den.
    pub(super) fn worked(&mut self) {
        self.fails = 0;
    }
}

/// DXGI_HDR_METADATA_HDR10: skärmen filmen gjordes på och hur ljus den blir. Färgerna i steg om
/// 0,00002, den mörkaste punkten i steg om 0,0001 cd/m² och resten i hela.
#[repr(C)]
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) struct Light {
    primaries: [[u16; 2]; 4],
    brightest: u32,
    darkest: u32,
    /// Ljusaste punkten och ljusaste bilden i genomsnitt. Noll är okänt.
    point: u16,
    whole: u16,
}

const _: () = assert!(size_of::<Light>() == 28);

/// BT.2020 med vitt i D65.
const BT2020: [[u16; 2]; 4] = [[35400, 14600], [8500, 39850], [6550, 2300], [15635, 16450]];

impl Light {
    /// Det som skickas ut är alltid PQ i BT.2020, så HLG beskrivs som skärmen det räknas om för.
    pub(super) fn of(colour: &Colour) -> Option<Self> {
        if colour.transfer == Transfer::Sdr {
            return None;
        }
        let pq = colour.transfer == Transfer::Pq;
        let brightest = peak(colour).round() as u32;
        let plain = Self { primaries: BT2020, brightest, darkest: 50, point: 0, whole: 0 };
        let (point, whole) = colour.light.filter(|_| pq).unwrap_or_default();
        let told = colour.mastering.filter(|_| pq).filter(|m| {
            // Orimliga värden förekommer, som i `peak`.
            let nits = m.brightest / 10_000;
            (100..=10_000).contains(&nits) && m.darkest < m.brightest && m.primaries.iter().chain([&m.white]).all(|p| (1..=50_000).contains(&p.0) && (1..=50_000).contains(&p.1))
        });
        Some(told.map_or(Self { point, whole, ..plain }, |m| {
            let [red, green, blue] = m.primaries;
            Self { primaries: [red, green, blue, m.white].map(|(x, y)| [x, y]), brightest: m.brightest / 10_000, darkest: m.darkest, point, whole }
        }))
    }
}

/// Det som skärmen fick veta senast.
#[derive(Default)]
pub(super) struct Told(Option<(Light, Instant)>);

impl Told {
    /// Ska det här sägas nu?
    pub(super) fn news(&mut self, light: Light, now: Instant) -> bool {
        let new = self.0.is_none_or(|(old, at)| old != light && now.saturating_duration_since(at) >= STEADY);
        if new {
            self.0 = Some((light, now));
        }
        new
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::demux::Mastering;

    const HDR: Option<bool> = Some(true);
    const SDR: Option<bool> = Some(false);

    /// Regler med en byggd svängkedja som visar bilden.
    fn wide(now: Instant) -> Rules {
        let mut rules = Rules::default();
        assert_eq!(rules.next(true, HDR, now), Step::Build);
        assert!(rules.built());
        assert_eq!(rules.next(true, HDR, now), Step::Wide);
        rules
    }

    #[test]
    fn filmen_gar_som_forut_tills_allt_ar_byggt() {
        let (mut rules, now) = (Rules::default(), Instant::now());
        for picture in [None, SDR, HDR] {
            assert_eq!(rules.next(false, picture, now), Step::Plain, "programmet eller skärmen sa nej");
        }
        assert_eq!(rules.next(true, None, now), Step::Plain);
        assert_eq!(rules.next(true, SDR, now), Step::Plain);
        assert_eq!(rules.next(true, HDR, now), Step::Build);
        for s in 0..100 {
            assert_eq!(rules.next(true, HDR, now + Duration::from_secs(s)), Step::Plain, "en i taget, och ingen väntan");
        }
        assert!(rules.built() && rules.keeps());
        assert_eq!(rules.next(true, HDR, now), Step::Wide);
    }

    #[test]
    fn mellan_tva_filmer_byts_inget() {
        let now = Instant::now();
        let mut rules = wide(now);
        assert_eq!(rules.next(true, None, now), Step::Wide, "svart i samma svängkedja");
        assert_eq!(rules.next(true, HDR, now), Step::Wide);
        assert_eq!(rules.next(true, SDR, now), Step::Plain);
        assert!(!rules.keeps());
        assert_eq!(rules.next(true, None, now), Step::Plain);
        assert_eq!(rules.next(true, HDR, now), Step::Build, "genast");
        // Försvann filmen medan den byggdes får den ligga redo till nästa.
        assert_eq!(rules.next(true, None, now), Step::Plain);
        assert!(rules.built());
        assert_eq!(rules.next(true, None, now), Step::Plain, "det var aldrig HDR");
        assert!(rules.keeps());
        assert_eq!(rules.next(true, HDR, now), Step::Wide);
    }

    #[test]
    fn skarmen_lamnar_hdr() {
        let now = Instant::now();
        let mut rules = wide(now);
        assert_eq!(rules.next(false, HDR, now), Step::Plain);
        assert_eq!(rules.next(true, HDR, now), Step::Build);
        // Den som inte längre behövs används inte.
        assert_eq!(rules.next(false, HDR, now), Step::Plain);
        assert!(!rules.built());
        assert_eq!(rules.next(true, HDR, now), Step::Build);
    }

    #[test]
    fn det_som_inte_gar_provas_tre_ganger() {
        let (mut rules, mut now) = (Rules::default(), Instant::now());
        for _ in 0..TRIES {
            assert_eq!(rules.next(true, HDR, now), Step::Build);
            rules.failed(now);
            assert_eq!(rules.next(true, HDR, now + AGAIN / 2), Step::Plain);
            now += AGAIN;
        }
        assert_eq!(rules.next(true, HDR, now + AGAIN * 100), Step::Plain);
        // En bild som kom fram börjar om räkningen.
        let mut rules = wide(now);
        rules.failed(now);
        rules.failed(now);
        rules.worked();
        rules.failed(now);
        assert_eq!(rules.next(true, HDR, now + AGAIN), Step::Build);
    }

    #[test]
    fn skarmen_far_veta_filmens_ljus() {
        let plain = Colour { transfer: Transfer::Pq, ..Colour::default() };
        assert_eq!(Light::of(&Colour::default()), None);
        let usual = Light { primaries: BT2020, brightest: 1000, darkest: 50, point: 0, whole: 0 };
        assert_eq!(Light::of(&plain), Some(usual));
        let mastering = Mastering { primaries: [(34000, 16000), (13250, 34500), (7500, 3000)], white: (15635, 16450), brightest: 40_000_000, darkest: 50 };
        let film = Colour { mastering: Some(mastering), light: Some((2800, 400)), ..plain };
        let told = Light { primaries: [[34000, 16000], [13250, 34500], [7500, 3000], [15635, 16450]], brightest: 4000, darkest: 50, point: 2800, whole: 400 };
        assert_eq!(Light::of(&film), Some(told));
        // Orimliga tal, och HLG som alltid räknas om för samma skärm.
        let odd = [Mastering { brightest: 0, ..mastering }, Mastering { brightest: u32::MAX, ..mastering }, Mastering { darkest: u32::MAX, ..mastering }, Mastering { white: (0, 0), ..mastering }];
        for mastering in odd {
            let light = Light::of(&Colour { mastering: Some(mastering), ..plain }).unwrap();
            assert_eq!((light.primaries, light.darkest), (BT2020, 50));
            assert!((100..=10_000).contains(&light.brightest));
        }
        assert_eq!(Light::of(&Colour { transfer: Transfer::Hlg, ..film }), Some(usual));

        let (mut last, now, told) = (Told::default(), Instant::now(), told);
        assert!(last.news(usual, now));
        assert!(!last.news(usual, now + STEADY));
        assert!(!last.news(told, now + STEADY / 2), "inte hela tiden");
        assert!(last.news(told, now + STEADY));
    }
}
