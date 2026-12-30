//! What happens to pictures that lack parts. What is missing is already filled in from another
//! picture, so when the channel is running a mended picture is better than one that stands
//! still. But without anything whole to mend from, it is just garbage.

/// The picture may stand still for this long, in 90 kHz, waiting for a whole picture before a
/// damaged one is shown anyway.
const PATIENCE: u64 = 2 * 90_000;
/// If more than this is missing between two pictures, the previous one is nothing to mend from.
const NEAR: u64 = 90_000 / 2;
/// Most of it must have been broken for this long before the stream gets the blame.
const USELESS: u64 = 90_000;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Hold {
    Show,
    /// The previous one stays.
    Wait,
    /// Nothing whole has come for a long time. Show it, unless someone else can try.
    Late,
}

#[derive(Default)]
pub(super) struct Holding {
    /// The time of the latest whole picture, and of the first damaged one since then.
    whole: Option<u64>,
    since: Option<u64>,
    last: Option<u64>,
    /// Something whole has been shown and no larger piece has been missing after it.
    mends: bool,
    /// The pictures since the latest whole one, and how many are broken in themselves.
    count: u32,
    torn: u32,
}

impl Holding {
    /// Whoever decodes now has nothing to mend from until a whole picture has come.
    pub fn cut(&mut self) {
        self.mends = false;
    }

    /// Most of what comes is garbage, even when the picture is moving. A single gap is not enough:
    /// then the pictures after it only inherit its error.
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
        // One second is missing. It does not get better until a whole one has come.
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
