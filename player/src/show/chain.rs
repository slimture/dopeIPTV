//! When Windows is to show the picture as HDR, and what the screen is told about the film. Without
//! anything from Windows, so that the rules can be tested everywhere. The rest is in `dxgi.rs`.
//!
//! Ordinary picture is drawn as always in the window. HDR is drawn in a swap chain of its own that lies
//! on top, and that is built on the side while the film goes on converted. That way it can come and go
//! without the picture stopping, and if something goes wrong the window is still there underneath.
use crate::video::light::peak;
use crate::video::{Colour, Transfer};
use std::time::{Duration, Instant};

/// If it did not work we try again after this long.
const AGAIN: Duration = Duration::from_secs(5);
/// It may fail this many times in a row in the same window.
const TRIES: u32 = 3;
/// Something new may be said about the light of the film this often, because the screen may readjust from it.
const STEADY: Duration = Duration::from_secs(10);

/// What the next picture is to be drawn in.
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Step {
    /// The window, as before.
    Plain,
    /// The window, and the swap chain is to be built on the side.
    Build,
    /// The swap chain.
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
    /// `can`: the program has said yes and the screen is in HDR mode. `picture`: whether the picture is in
    /// HDR, or nothing when there is none. Then it stays as it was, so that nothing is switched twice between
    /// two films.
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

    /// The swap chain exists and is to remain, also when nothing is drawn in it right now.
    pub(super) fn keeps(&self) -> bool {
        self.phase == Phase::Ready
    }

    /// The swap chain is built. False when nobody wants it any longer.
    pub(super) fn built(&mut self) -> bool {
        let wanted = self.phase == Phase::Building;
        if wanted {
            self.phase = Phase::Ready;
        }
        wanted
    }

    /// It could not be built, or shown.
    pub(super) fn failed(&mut self, now: Instant) {
        (self.phase, self.wide, self.fails, self.rest) = (Phase::Rest, false, self.fails + 1, Some(now + AGAIN));
    }

    /// A picture got through in it.
    pub(super) fn worked(&mut self) {
        self.fails = 0;
    }
}

/// DXGI_HDR_METADATA_HDR10: the screen the film was made on and how bright it gets. The colors in steps of
/// 0.00002, the darkest pixel in steps of 0.0001 cd/m² and the rest in whole ones.
#[repr(C)]
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) struct Light {
    primaries: [[u16; 2]; 4],
    brightest: u32,
    darkest: u32,
    /// The brightest pixel and the brightest picture on average. Zero is unknown.
    point: u16,
    whole: u16,
}

const _: () = assert!(size_of::<Light>() == 28);

/// BT.2020 with white in D65.
const BT2020: [[u16; 2]; 4] = [[35400, 14600], [8500, 39850], [6550, 2300], [15635, 16450]];

impl Light {
    /// What is sent out is always PQ in BT.2020, so HLG is described as the screen it is converted for.
    pub(super) fn of(colour: &Colour) -> Option<Self> {
        if colour.transfer == Transfer::Sdr {
            return None;
        }
        let pq = colour.transfer == Transfer::Pq;
        let brightest = peak(colour).round() as u32;
        let plain = Self { primaries: BT2020, brightest, darkest: 50, point: 0, whole: 0 };
        let (point, whole) = colour.light.filter(|_| pq).unwrap_or_default();
        let told = colour.mastering.filter(|_| pq).filter(|m| {
            // Unreasonable values occur, as in `peak`.
            let nits = m.brightest / 10_000;
            (100..=10_000).contains(&nits) && m.darkest < m.brightest && m.primaries.iter().chain([&m.white]).all(|p| (1..=50_000).contains(&p.0) && (1..=50_000).contains(&p.1))
        });
        Some(told.map_or(Self { point, whole, ..plain }, |m| {
            let [red, green, blue] = m.primaries;
            Self { primaries: [red, green, blue, m.white].map(|(x, y)| [x, y]), brightest: m.brightest / 10_000, darkest: m.darkest, point, whole }
        }))
    }
}

/// What the screen was last told.
#[derive(Default)]
pub(super) struct Told(Option<(Light, Instant)>);

impl Told {
    /// Is this to be said now?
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

    /// Rules with a built swap chain that shows the picture.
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
        // If the film disappeared while it was being built, it may lie ready for the next one.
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
        // One that is no longer needed is not used.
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
        // A picture that got through restarts the count.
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
        // Unreasonable numbers, and HLG which is always converted for the same screen.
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
