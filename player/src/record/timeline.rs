//! En enda tidslinje för inspelningen, som bara går framåt. Sändningens egna
//! tider kan hoppa, slå runt eller börja om, och då fogas det nya till det förra.
//! Alla spår får samma förskjutning, så att bild och ljud inte glider isär.
use std::collections::HashMap;

pub const SECOND: i64 = 90_000;
/// Räknaren i TS slår runt här.
pub const WRAP: i64 = 1 << 33;
/// Mindre hål än så efter ett avbrott får stå kvar: tiderna är troligen desamma.
pub const HOLE: i64 = SECOND;
/// Byter sändningen är det bara avrundning som får stå kvar.
pub const ROUNDING: i64 = SECOND / 10;
/// Så långt isär kan spåren ligga i samma ström.
const APART: i64 = 10 * SECOND;
/// Så många förskjutningar gäller samtidigt: ljudet når ett hopp efter bilden.
const REMEMBER: usize = 4;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// Tiden ökar för varje paket.
    Steady,
    /// Bilder vars tid för avkodning inte är känd: tiden hoppar lite fram och tillbaka.
    Shuffled,
    /// Text, som kommer ibland och aldrig får bestämma något.
    Sparse,
}

struct Offset {
    by: i64,
    number: u64,
}

struct Line {
    last: i64,
    step: i64,
    /// Numret på förskjutningen som spåret använde sist.
    used: u64,
    broken: bool,
}

#[derive(Default)]
pub struct Timeline {
    /// Den nyaste först.
    offsets: Vec<Offset>,
    lines: HashMap<u32, Line>,
    front: i64,
    tolerance: i64,
    /// Förskjutningen som gäller efter avbrottet, när något spår har kommit förbi det.
    settled: Option<u64>,
    /// Gånger tiden fogades ihop.
    pub joined: u64,
}

/// Tiden närmast `near`, vilket varv det än är.
fn closest(time: i64, near: i64) -> i64 {
    near + (time - near + WRAP / 2).rem_euclid(WRAP) - WRAP / 2
}

impl Timeline {
    /// Det som kommer nu hänger inte ihop med det förra. Skiljer tiden mer än
    /// `tolerance` räknas den om.
    pub fn broken(&mut self, tolerance: i64) {
        self.lines.values_mut().for_each(|l| l.broken = true);
        (self.tolerance, self.settled) = (tolerance, None);
    }

    /// Spåret fortsätter precis där det slutade.
    pub fn intact(&mut self, track: u32) {
        self.lines.get_mut(&track).into_iter().for_each(|l| l.broken = false);
    }

    /// Spåret räknar från och med nu tiden på ett annat sätt, så att det sista låg här.
    pub fn recount(&mut self, track: u32, last: i64) {
        self.lines.get_mut(&track).into_iter().for_each(|l| l.last = last);
    }

    /// Något har visat var i tiden vi är. Först då går en text att placera.
    pub fn has_begun(&self) -> bool {
        !self.offsets.is_empty()
    }

    /// Tiden i inspelningen, och hur mycket av början som ligger före det som redan
    /// är taget. Inget när allt gör det. `length` är noll när den inte är känd.
    pub fn place(&mut self, track: u32, raw: u64, length: i64, kind: Kind) -> Option<(i64, i64)> {
        let raw = (raw as i64).rem_euclid(WRAP);
        let line = self.lines.get(&track).filter(|_| kind != Kind::Sparse);
        let expected = line.map_or(self.front, |l| l.last + l.step);
        let times = self.offsets.iter().map(|o| (closest(raw + o.by, expected), o.number));
        let best = times.min_by_key(|t| (t.0 - expected).abs());
        let fits = |&(time, number): &(i64, u64)| {
            let away = time - expected;
            let Some(line) = line else { return away.abs() <= APART };
            let shared = number > line.used || line.broken && self.settled == Some(number);
            match (shared, line.broken, kind) {
                (true, ..) => away.abs() <= APART,
                (_, true, _) => away.abs() <= self.tolerance,
                (.., Kind::Shuffled) => (-2 * SECOND..=APART).contains(&away),
                _ => (-ROUNDING..=APART).contains(&away),
            }
        };
        let (time, number) = match best.filter(fits) {
            Some(found) => found,
            None if kind == Kind::Sparse => return None,
            None => {
                let number = self.offsets.first().map_or(1, |o| o.number + 1);
                self.joined += u64::from(number > 1);
                self.offsets.insert(0, Offset { by: expected - raw, number });
                self.offsets.truncate(REMEMBER);
                (expected, number)
            }
        };
        if kind == Kind::Sparse {
            return Some((time, 0));
        }
        let line = self.lines.entry(track).or_insert(Line { last: i64::MIN, step: 0, used: number, broken: false });
        if line.broken && self.settled.is_none() {
            self.settled = Some(number);
        }
        // Innan spåret har kommit ikapp sig självt är det samma innehåll en gång till.
        let crossing = line.broken || number > line.used;
        let mut over = 0;
        if crossing {
            if time.max(time + length - 1) <= line.last {
                return None;
            }
            over = if length > 0 { (line.last + line.step - time).max(0) } else { 0 };
            if over >= length && length > 0 {
                return None;
            }
        }
        let time = if kind == Kind::Steady && over == 0 { time.max(line.last.saturating_add(1)) } else { time };
        if time > line.last {
            // Ett hål säger inget om hur långt ett paket räcker.
            let hole = line.step > 0 && time - expected > ROUNDING;
            if !crossing && !hole && line.last != i64::MIN {
                line.step = (time - line.last).min(SECOND / 5);
            }
            line.last = time;
        }
        if length > 0 {
            line.step = length;
        }
        (line.used, line.broken) = (number, false);
        self.front = self.front.max(time);
        Some((time, over))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Kind::*;

    fn run(t: &mut Timeline, track: u32, raws: impl IntoIterator<Item = i64>) -> Vec<Option<i64>> {
        raws.into_iter().map(|raw| t.place(track, raw.rem_euclid(WRAP) as u64, 0, Steady).map(|p| p.0)).collect()
    }

    #[test]
    fn slar_runt_utan_skarv() {
        let mut t = Timeline::default();
        let got = run(&mut t, 1, (0..10).map(|n| WRAP - 10_000 + n * 3600));
        assert_eq!(got, (0..10).map(|n| Some(n * 3600)).collect::<Vec<_>>());
        assert_eq!(t.joined, 0);
    }

    #[test]
    fn ett_hopp_utan_forvarning_galler_alla_spar() {
        let mut t = Timeline::default();
        for n in 0..100 {
            run(&mut t, 1, [n * 3600]);
            run(&mut t, 2, [n * 3600 - 9000]); // Ljudet ligger efter.
        }
        // Bilden hoppar först. Ljudet från före hoppet kommer sent och hör till det gamla.
        let far = 5_000_000_000;
        assert_eq!(run(&mut t, 1, [far, far + 3600]), [Some(360_000), Some(363_600)]);
        assert_eq!(run(&mut t, 2, [100 * 3600 - 9000]), [Some(351_000)]);
        assert_eq!(run(&mut t, 2, [far - 3600, far]), [Some(356_400), Some(360_000)]);
        // Bakåt är också ett hopp.
        assert_eq!(run(&mut t, 1, [50, 3650]), [Some(367_200), Some(370_800)]);
        assert_eq!((run(&mut t, 2, [50]), t.joined), (vec![Some(367_200)], 2));
        // Text följer med, men tider som inte passar någonstans kastas.
        assert_eq!((t.place(3, 50, 0, Sparse), t.place(3, 1 << 32, 0, Sparse)), (Some((367_200, 0)), None));
    }

    #[test]
    fn efter_ett_avbrott() {
        let mut t = Timeline::default();
        for n in 0..100 {
            run(&mut t, 1, [n * 3600]);
            run(&mut t, 2, [n * 3600 + 1800]);
        }
        t.broken(HOLE);
        // En halv sekund saknas: hålet står kvar.
        assert_eq!(run(&mut t, 1, [112 * 3600]), [Some(112 * 3600)]);
        assert_eq!(run(&mut t, 2, [112 * 3600]), [Some(112 * 3600)]);
        t.broken(HOLE);
        // Fem sekunder saknas: de fogas ihop, och ljudet följer bilden fast det är längre bort.
        assert_eq!(run(&mut t, 1, [250 * 3600]), [Some(113 * 3600)]);
        assert_eq!(run(&mut t, 2, [285 * 3600]), [Some(148 * 3600)]);
        t.broken(HOLE);
        // Det som kommer igen kastas tills spåret är ikapp.
        assert_eq!(run(&mut t, 1, [249 * 3600, 250 * 3600, 251 * 3600]), [None, None, Some(114 * 3600)]);
    }

    #[test]
    fn ljud_som_kommer_delvis_igen() {
        let mut t = Timeline::default();
        let put = |t: &mut Timeline, raw: u64| t.place(1, raw, 5760, Steady);
        assert_eq!((put(&mut t, 1000), put(&mut t, 6760)), (Some((0, 0)), Some((5760, 0))));
        t.broken(HOLE);
        // Slutet på det förra var vid 12 520.
        assert_eq!((put(&mut t, 6000), put(&mut t, 11_000), put(&mut t, 16_760)), (None, Some((10_000, 1520)), Some((15_760, 0))));
    }

    /// Takten efter hålet är densamma som före, så det är ingen skarv.
    #[test]
    fn ett_hal_utan_avbrott() {
        let mut t = Timeline::default();
        let raws: Vec<i64> = (0..100).map(|n| n * 2160 + if n >= 50 { 56_000 } else { 0 }).collect();
        assert_eq!(run(&mut t, 1, raws.clone()), raws.into_iter().map(Some).collect::<Vec<_>>());
        assert_eq!(t.joined, 0);
    }

    #[test]
    fn aldrig_bakat() {
        let mut t = Timeline::default();
        assert_eq!(run(&mut t, 1, [0, 3000, 2990, 3000, 6000]), [Some(0), Some(3000), Some(3001), Some(3002), Some(6000)]);
        let shuffled: Vec<_> = [0, 14_400, 7200, 3600, 10_800].map(|p| t.place(2, p, 0, Shuffled).unwrap().0).into();
        assert_eq!(shuffled, [0, 14_400, 7200, 3600, 10_800]);
    }
}
