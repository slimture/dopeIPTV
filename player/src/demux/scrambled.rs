//! Broadcasts in TS that are locked for those without a card in the receiver. We have no key to them,
//! so that should be said instead of waiting forever.
use std::time::{Duration, Instant};

/// It may take this long before something comes in the clear. The first part can be encrypted.
const PATIENCE: Duration = Duration::from_secs(5);
pub const WHY: &str = "the broadcast is encrypted and the key is missing";

#[derive(Debug, Default)]
pub struct Wait(Option<Instant>);

impl Wait {
    /// Is it time to give up? `scrambled` is the reader's answer now, and with `last` nothing more is
    /// coming.
    pub fn is_over(&mut self, scrambled: bool, last: bool, now: Instant) -> bool {
        if !scrambled {
            self.0 = None;
            return false;
        }
        last || now.duration_since(*self.0.get_or_insert(now)) >= PATIENCE
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vantar_fran_det_forsta_lasta_och_borjar_om() {
        let (mut wait, start) = (Wait::default(), Instant::now());
        let mut at = |scrambled, seconds| wait.is_over(scrambled, false, start + Duration::from_secs(seconds));
        assert!(!at(false, 0) && !at(true, 10) && !at(true, 14) && at(true, 15));
        assert!(!at(false, 16) && !at(true, 17) && !at(true, 21) && at(true, 22));
        assert!(Wait::default().is_over(true, true, start) && !Wait::default().is_over(false, true, start));
    }
}
