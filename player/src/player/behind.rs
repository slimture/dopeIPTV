//! Märker när datorn inte hinner avkoda, så att en lättare kvalitet kan väljas.
use super::SECOND;
use std::time::{Duration, Instant};

/// Så sen är en bild som inte hanns med, och så här nära räknas den som i tid.
const LATE: f64 = 0.25 * SECOND as f64;
const NEAR: f64 = 0.1 * SECOND as f64;
/// Så länge ska det ha varit så. Ett enstaka hack är något annat.
const PATIENCE: Duration = Duration::from_secs(2);
/// Bilderna räknas så här länge i taget.
const WINDOW: Duration = Duration::from_secs(1);
/// Fler tappade än en på så många är för tungt, också när resten är i tid: en
/// avkodare nära gränsen hoppar i kapp gång på gång och blir aldrig riktigt sen.
const MANY: u32 = 4;

#[derive(Default)]
pub struct Behind {
    since: Option<Instant>,
    /// Höjden på bilden som var för tung, tills en annan kommer eller vi är i kapp.
    told: Option<usize>,
    window: Option<Instant>,
    shown: u32,
    dropped: u32,
    /// Så många fönster i rad har tappat för många.
    bad: u32,
}

impl Behind {
    /// En bild visas `late` efter sin tid. `waiting`: avkodaren har mer att
    /// göra och ingen annan bild är klar, så det är den som är för långsam.
    /// Sant när det är dags att välja något lättare än bilden på `height` rader.
    pub fn shown(&mut self, late: f64, waiting: bool, height: usize, now: Instant) -> bool {
        if late < NEAR {
            (self.since, self.told) = (None, self.told.filter(|_| self.bad > 0));
        }
        if late < LATE || !waiting {
            return false;
        }
        let since = *self.since.get_or_insert(now);
        if now - since < PATIENCE || self.told == Some(height) {
            return false;
        }
        (self.told, self.since) = (Some(height), Some(now));
        true
    }

    /// En bild visas och `dropped` före den hanns inte med, för att avkodaren
    /// inte hade dem klara i tid. Sant som i `shown`.
    pub fn counted(&mut self, dropped: u32, height: usize, now: Instant) -> bool {
        let since = *self.window.get_or_insert(now);
        self.shown += 1;
        self.dropped += dropped;
        if now - since < WINDOW {
            return false;
        }
        // Ett uppehåll säger inget om avkodaren.
        let many = self.dropped * MANY > self.dropped + self.shown && now - since < WINDOW * 2;
        self.bad = if many { self.bad + 1 } else { 0 };
        (self.window, self.shown, self.dropped) = (Some(now), 0, 0);
        if WINDOW * self.bad < PATIENCE || self.told == Some(height) {
            return false;
        }
        self.told = Some(height);
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sags_en_gang_per_storlek_och_bara_nar_avkodaren_ar_sen() {
        let start = Instant::now();
        let run = |behind: &mut Behind, from: u64, late: f64, waiting: bool, height: usize| {
            (0..100).filter(|n| behind.shown(late * SECOND as f64, waiting, height, start + Duration::from_millis(from + n * 40))).count()
        };
        let mut behind = Behind::default();
        assert_eq!(run(&mut behind, 0, 0.02, true, 2160), 0);
        assert_eq!(run(&mut behind, 4000, 0.5, false, 2160), 0, "den som visar är långsam, inte avkodaren");
        assert_eq!(run(&mut behind, 8000, 0.5, true, 2160), 1);
        assert_eq!(run(&mut behind, 12_000, 3.0, true, 2160), 0, "det som redan är hämtat är lika tungt");
        assert_eq!(run(&mut behind, 16_000, 3.0, true, 1080), 1);
        assert_eq!(run(&mut behind, 20_000, 0.0, true, 1080), 0);
        assert_eq!(run(&mut behind, 24_000, 0.5, true, 1080), 1);
        // I tid, men bara för att varannan hoppas över.
        let count = |behind: &mut Behind, seconds: u64, dropped: u32, height: usize| {
            (0..seconds * 25).filter(|n| {
                let now = start + Duration::from_millis(n * 40);
                assert!(!behind.shown(0.0, true, height, now));
                behind.counted(dropped, height, now)
            }).count()
        };
        assert_eq!(count(&mut Behind::default(), 10, 1, 2160), 1);
        assert_eq!(count(&mut Behind::default(), 10, 0, 2160), 0);
        assert_eq!(count(&mut Behind::default(), 2, 1, 2160), 0, "en kort topp");
        // Ett hack på en sekund är inget att bry sig om.
        let mut behind = Behind::default();
        assert!(!(0..25).any(|n| behind.shown(LATE * 2.0, true, 720, start + Duration::from_millis(n * 40))));
    }
}
