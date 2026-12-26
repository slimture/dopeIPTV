//! Vad som händer med bilder som saknar delar. Det som fattas är redan ifyllt
//! från en annan bild, så när kanalen rullar är en lagad bild bättre än en som
//! står still. Men utan något helt att laga från blir det bara skräp.

/// Så länge, i 90 kHz, får bilden stå still i väntan på en hel bild
/// innan en skadad visas ändå.
const PATIENCE: u64 = 2 * 90_000;
/// Saknas mer än så här mellan två bilder är det förra inget att laga från.
const NEAR: u64 = 90_000 / 2;
/// Så länge ska det mesta ha varit trasigt innan strömmen får skulden.
const USELESS: u64 = 90_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Hold {
    Show,
    /// Den förra får stå kvar.
    Wait,
    /// Inget helt har kommit på länge. Visa den, om inte någon annan kan försöka.
    Late,
}

#[derive(Default)]
pub(super) struct Holding {
    /// Tiden för den senaste hela bilden, och för den första skadade sedan dess.
    whole: Option<u64>,
    since: Option<u64>,
    last: Option<u64>,
    /// Något helt har visats och inget större stycke har saknats efter det.
    mends: bool,
    /// Bilderna sedan den senaste hela, och hur många som är sönder i sig själva.
    count: u32,
    torn: u32,
}

impl Holding {
    /// Den som avkodar nu har inget att laga från förrän en hel bild har kommit.
    pub fn cut(&mut self) {
        self.mends = false;
    }

    /// Det mesta som kommer är skräp, också när bilden rör sig. En enstaka lucka
    /// räcker inte: då ärver bilderna efter den bara sitt fel.
    pub fn useless(&self) -> bool {
        let long = self.last.zip(self.since).is_some_and(|(last, since)| last.saturating_sub(since) >= USELESS);
        long && 2 * self.torn >= self.count
    }

    pub fn next(&mut self, time: Option<u64>, broken: bool, torn: bool) -> Hold {
        let now = time.or(self.last).unwrap_or(0);
        let last = self.last.replace(now).unwrap_or(now);
        if !broken {
            *self = Self { whole: Some(now), since: None, last: Some(now), mends: true, count: 0, torn: 0 };
            return Hold::Show;
        }
        self.count += 1;
        self.torn += u32::from(torn);
        self.mends &= now.abs_diff(last) <= NEAR;
        let since = *self.since.get_or_insert(now);
        if now.saturating_sub(self.whole.unwrap_or(since)) >= PATIENCE {
            return Hold::Late;
        }
        if self.mends { Hold::Show } else { Hold::Wait }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const PICTURE: u64 = 3600;

    #[test]
    fn lagade_bilder_visas_nar_det_finns_nagot_att_laga_fran() {
        let mut holding = Holding::default();
        assert_eq!(holding.next(Some(0), false, false), Hold::Show);
        assert!((1..50).all(|n| holding.next(Some(n * PICTURE), true, false) == Hold::Show));
        assert_eq!(holding.next(Some(50 * PICTURE), true, false), Hold::Late);
        assert_eq!(holding.next(Some(51 * PICTURE), false, false), Hold::Show);
        assert_eq!(holding.next(None, true, false), Hold::Show);
    }

    #[test]
    fn i_borjan_och_efter_en_lucka_vantar_vi_pa_en_hel() {
        let mut holding = Holding::default();
        assert!((0..50).all(|n| holding.next(Some(n * PICTURE), true, false) == Hold::Wait));
        assert_eq!(holding.next(Some(50 * PICTURE), true, false), Hold::Late);
        assert_eq!(holding.next(Some(51 * PICTURE), false, false), Hold::Show);
        // En sekund saknas. Det blir inte bättre förrän en hel har kommit.
        assert!((76..100).all(|n| holding.next(Some(n * PICTURE), true, false) == Hold::Wait));
        assert_eq!(holding.next(Some(100 * PICTURE), false, false), Hold::Show);
        assert_eq!(holding.next(Some(101 * PICTURE), true, false), Hold::Show);
    }

    #[test]
    fn bara_nar_det_mesta_ar_sonder_far_strommen_skulden() {
        let run = |torn: fn(u64) -> bool| {
            let mut holding = Holding::default();
            holding.next(Some(0), false, false);
            (1..48).for_each(|n| _ = holding.next(Some(n * PICTURE), true, torn(n)));
            holding.useless()
        };
        assert!(run(|n| n % 3 != 0) && !run(|n| n == 1) && !run(|n| n % 3 == 0));
    }
}
