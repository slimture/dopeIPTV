//! Sändningar i TS som är låsta för den som inte har kort i mottagaren. Vi har ingen nyckel
//! till dem, så det ska sägas i stället för att vänta för alltid.
use std::time::{Duration, Instant};

/// Så länge får det dröja innan något kommer öppet. Den första biten kan vara låst.
const PATIENCE: Duration = Duration::from_secs(5);
pub const WHY: &str = "sändningen är krypterad och nyckeln saknas";

#[derive(Debug, Default)]
pub struct Wait(Option<Instant>);

impl Wait {
    /// Är det dags att ge upp? `scrambled` är läsarens svar nu, och med `last` kommer inget mer.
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
