//! Hinner datorn göra om en sändning i den takt den kommer? Annars hoppas bilder
//! över, så att den som tittar inte hamnar allt längre efter.
use std::time::{Duration, Instant};

/// Så länge ser vi efter innan något ändras.
const WINDOW: Duration = Duration::from_secs(3);
/// Kortare väntan än så är ojämnheter, och så här kort är ingen alls.
const LATE: Duration = Duration::from_secs(1);
const CALM: Duration = Duration::from_millis(300);
/// Så mycket fortare än sändningen räcker det att gå för att komma ikapp.
const ENOUGH: f64 = 1.02;
/// Så många lugna fönster behövs innan fler bilder provas igen, först och som mest.
const FIRST: u32 = 5;
const MOST: u32 = 80;
/// Har det gått bra så här många fönster lyckades försöket.
const SETTLED: u32 = 20;

/// Alla bilder är med på nivå noll. På den sista är det bara nyckelbilderna.
pub const LAST: usize = 4;

pub struct Pace {
    pub level: usize,
    /// När fönstret började, vilken bild det var, och den kortaste väntan sedan dess.
    window: Option<(Instant, i64)>,
    least: Duration,
    calm: u32,
    needed: u32,
    /// Fönster sedan fler bilder provades igen.
    tried: u32,
}

impl Default for Pace {
    fn default() -> Self {
        Self { level: 0, window: None, least: Duration::MAX, calm: 0, needed: FIRST, tried: SETTLED }
    }
}

impl Pace {
    /// Bilden med tiden `media` (90 kHz) står på tur, och kom vid `arrived`. Står det
    /// stilla för mottagarens skull hjälper det inte att hoppa över något: `blocked`.
    /// Svarar om nivån ändrades.
    pub fn seen(&mut self, now: Instant, arrived: Instant, media: i64, blocked: bool) -> bool {
        self.least = self.least.min(now.saturating_duration_since(arrived));
        let (begun, first) = *self.window.get_or_insert((now, media));
        if blocked || media < first {
            (self.window, self.least) = (None, Duration::MAX);
            return false;
        }
        let passed = now.saturating_duration_since(begun);
        if passed < WINDOW {
            return false;
        }
        let speed = (media - first) as f64 / 90_000.0 / passed.as_secs_f64();
        let least = std::mem::replace(&mut self.least, Duration::MAX);
        (self.window, self.tried) = (Some((now, media)), self.tried.saturating_add(1));
        if least > LATE && speed < ENOUGH && self.level < LAST {
            // Blev det för mycket igen direkt efter ett försök får nästa vänta längre.
            self.needed = if self.tried < SETTLED { (self.needed * 2).min(MOST) } else { FIRST };
            // Är den långt ifrån hjälper det inte att gå ett steg i taget.
            let step = if speed < 0.4 { 2 } else { 1 };
            (self.level, self.calm, self.tried) = ((self.level + step).min(LAST), 0, SETTLED);
            return true;
        }
        self.calm = if least < CALM { self.calm + 1 } else { 0 };
        if self.level > 0 && self.calm >= self.needed {
            (self.level, self.calm, self.tried) = (self.level - 1, 0, 0);
            return true;
        }
        false
    }

    /// Det blev så sent att allt fram till nästa nyckelbild i tid hoppades över.
    pub fn behind(&mut self, blocked: bool) -> bool {
        (self.window, self.least, self.calm) = (None, Duration::MAX, 0);
        let more = !blocked && self.level < LAST;
        if more {
            self.needed = if self.tried < SETTLED { (self.needed * 2).min(MOST) } else { FIRST };
            (self.level, self.tried) = (self.level + 1, SETTLED);
        }
        more
    }

    /// Var så många bild är med.
    pub fn every(&self) -> u32 {
        if self.level < LAST { self.level as u32 + 1 } else { 1 }
    }

    /// Så som det sägs till den som väntar.
    pub fn says(&self) -> &'static str {
        match self.level {
            0 => "datorn hinner med igen: alla bilder är med",
            1 => "datorn hinner inte göra om bilden lika fort som den sänds: bara varannan bild är med",
            2 => "datorn hinner inte göra om bilden lika fort som den sänds: bara var tredje bild är med",
            3 => "datorn hinner inte göra om bilden lika fort som den sänds: bara var fjärde bild är med",
            _ => "datorn hinner inte göra om bilden lika fort som den sänds: bara nyckelbilderna är med",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// En sändning i 50 bilder, i bitar om `piece` sekunder, och en dator som gör `speed`
    /// sekunder i sekunden när alla bilder är med. Ger nivån och väntan för varje sekund.
    fn run(piece: f64, seconds: usize, speed: impl Fn(f64) -> f64) -> Vec<(usize, f64)> {
        let (start, mut pace, mut free, mut out) = (Instant::now(), Pace::default(), 0.0f64, Vec::new());
        for n in 0..50 * seconds {
            let media = n as f64 / 50.0;
            let arrived = ((media / piece).floor() + 1.0) * piece;
            free = free.max(arrived);
            let at = |t: f64| start + Duration::from_secs_f64(t);
            pace.seen(at(free), at(arrived), (media * 90_000.0) as i64, false);
            if n % 50 == 0 {
                out.push((pace.level, free - arrived));
            }
            // Avkodningen är en femtedel av arbetet, och görs ändå.
            let share = if pace.level == LAST { 0.02 } else { 0.2 + 0.8 / f64::from(pace.every()) };
            free += share / 50.0 / speed(media);
        }
        out
    }

    #[test]
    fn hinner_den_andras_inget() {
        for piece in [0.02, 2.0, 6.0] {
            assert!(run(piece, 60, |_| 1.2).iter().all(|s| s.0 == 0), "{piece}");
        }
    }

    #[test]
    fn for_langsam_far_aldrig_vaxande_vantan() {
        for (speed, levels) in [(0.8, 1..=1), (0.45, 2..=3), (0.1, 4..=4)] {
            let all = run(0.02, 120, |_| speed);
            let worst = all.iter().map(|s| s.1).fold(0.0, f64::max);
            assert!(worst < 12.0 && all[119].1 < 3.0, "{speed}: {worst} {:?}", all[119]);
            let most = all.iter().map(|s| s.0).max().unwrap();
            assert!(levels.contains(&most), "{speed}: {most}");
        }
    }

    #[test]
    fn provar_igen_nar_det_gar_battre_men_allt_mer_sallan() {
        let all = run(0.02, 200, |t| if t < 20.0 { 0.7 } else { 2.0 });
        assert!(all[15].0 > 0 && all[100..].iter().all(|s| s.0 == 0), "{all:?}");
        let all = run(0.02, 1200, |_| 0.7);
        let tries = all.windows(2).filter(|w| w[1].0 < w[0].0).count();
        assert!((1..=8).contains(&tries), "{tries}");
    }

    #[test]
    fn mottagaren_som_ar_langsam_andrar_inget() {
        let (now, mut pace) = (Instant::now(), Pace::default());
        for n in 0..100u32 {
            assert!(!pace.seen(now + Duration::from_secs(n.into()), now, i64::from(n) * 900, true));
        }
    }
}
