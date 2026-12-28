//! Hur nära gränsen avkodningen ligger, så att det går att säga till innan bilder tappas.
use super::{Player, SECOND};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// Så mycket film räknas det på, i bitar om så mycket.
const SPAN: i64 = 4 * SECOND;
const PART: i64 = SECOND / 2;
/// Mindre än så säger inget: en nyckelbild kostar flera gånger mer än de andra.
const LEAST: i64 = SECOND;
/// Så länge minns vi att bilder hoppades över.
const LATELY: Duration = Duration::from_secs(10);

/// Avkodningen just nu, i medel över de senaste fyra sekunderna film.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Load {
    /// Den del av processorn som avkodningen behöver för att hinna, av de kärnor den kan
    /// använda. Över 1 går det inte. Inget förrän en sekund film är avkodad.
    pub share: Option<f64>,
    /// Processortid för en bild, i alla trådar tillsammans, och tiden mellan två bilder som
    /// de spelas. Millisekunder.
    pub picture: f64,
    pub interval: f64,
    /// Så många kärnor kan avkodaren använda.
    pub cores: usize,
    /// Bilder som inte syntes för att avkodningen inte hann, sedan öppningen och de senaste tio sekunderna.
    pub skipped: u64,
    pub lately: u64,
    /// Bilder, eller fält, som blev lite grövre för att avkodningen skulle hinna, på samma sätt.
    pub coarse: u64,
    pub coarse_lately: u64,
    /// Bilder de senaste tio sekunderna som visades när nästan inget var färdigt efter dem.
    /// Det märker också att annat tar processorn, och trådar som väntar på varandra.
    pub thin: u64,
    /// Grafikkortet avkodar, så talen gäller bara det som är kvar för processorn.
    pub on_card: bool,
}

/// Från så stor del är det nära. Mätt i `docs/ide.md`: under det tappades inget.
const NEAR: f64 = 0.7;

/// Så många gånger på tio sekunder får förrådet av färdiga bilder nästan ta slut.
const THIN: u64 = 5;

/// Hur ansträngd datorn är av att avkoda.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Strain {
    Calm,
    /// Inget har hoppats över på sistone, men en tyngre scen kan bli för mycket.
    Near,
    Skipping,
}

impl Load {
    pub fn strain(&self) -> Strain {
        match self.share {
            _ if self.lately > 0 => Strain::Skipping,
            Some(share) if share >= NEAR => Strain::Near,
            _ if self.thin >= THIN || self.coarse_lately > 0 => Strain::Near,
            _ => Strain::Calm,
        }
    }
}

#[derive(Default, Clone, Copy)]
struct Part {
    /// Processortiden i nanosekunder, och bilderna som den räckte till.
    work: u64,
    pictures: u32,
    /// Så lång film, och alla bilder i den, också de som hoppades över.
    film: i64,
    all: u32,
}

#[derive(Default)]
pub(super) struct Meter {
    parts: VecDeque<Part>,
    last: Option<i64>,
    /// Överhoppade sedan den senaste bilden.
    pending: u32,
    total: u64,
    skips: VecDeque<(Instant, u32)>,
    coarsened: u64,
    coarse: VecDeque<(Instant, u32)>,
    /// Alla bilder som inte syntes, också de som den som visar var sen med.
    lost: VecDeque<(Instant, u32)>,
    thin: VecDeque<(Instant, u32)>,
    /// Förrådet av färdiga bilder har varit fullt sedan det började om.
    filled: bool,
    pub cores: usize,
    pub on_card: bool,
}

impl Meter {
    /// En bild är avkodad, och så här mycket arbete har gjorts sedan den förra.
    pub fn picture(&mut self, time: i64, work: u64) {
        if self.parts.back().is_none_or(|p| p.film >= PART) {
            self.parts.push_back(Part::default());
            while self.parts.iter().skip(1).map(|p| p.film).sum::<i64>() > SPAN {
                self.parts.pop_front();
            }
        }
        let skipped = std::mem::take(&mut self.pending);
        let step = self.last.replace(time).map_or(0, |last| time - last);
        let Some(part) = self.parts.back_mut() else { return };
        part.work += work;
        part.pictures += 1;
        // Hoppar tiden säger den inget om takten.
        if (1..SECOND).contains(&step) {
            part.film += step;
            part.all += 1 + skipped;
        }
    }

    /// Det som kommer nu är något annat än det förra.
    pub fn restart(&mut self) {
        self.parts.clear();
        (self.last, self.pending, self.filled) = (None, 0, false);
    }

    pub fn skip(&mut self, count: u32, now: Instant) {
        self.pending += count;
        self.total += u64::from(count);
        self.forget(now);
        self.skips.push_back((now, count));
    }

    /// Så många blev grövre.
    pub fn coarse(&mut self, count: u32, now: Instant) {
        self.coarsened += u64::from(count);
        self.forget(now);
        self.coarse.push_back((now, count));
    }

    /// En bild visas, och så många är färdiga av dem som får plats. `more` är om avkodaren har
    /// något att göra: annars är det data som saknas.
    pub fn ready(&mut self, count: usize, room: usize, more: bool, now: Instant) {
        self.filled |= count + 1 >= room;
        if self.filled && more && 3 * count <= room {
            self.forget(now);
            self.thin.push_back((now, 1));
        }
    }

    /// Så många bilder syntes inte, och av dem var så många avkodade men för sent.
    /// Ger hur många som inte har synts de senaste tio sekunderna.
    pub fn missed(&mut self, lost: u32, late: u32, now: Instant) -> u64 {
        self.forget(now);
        if lost > 0 {
            self.lost.push_back((now, lost));
        }
        if late > 0 {
            self.total += u64::from(late);
            self.skips.push_back((now, late));
        }
        self.lost.iter().map(|s| u64::from(s.1)).sum()
    }

    fn forget(&mut self, now: Instant) {
        for list in [&mut self.skips, &mut self.lost, &mut self.thin, &mut self.coarse] {
            while list.front().is_some_and(|s| now.saturating_duration_since(s.0) > LATELY) {
                list.pop_front();
            }
        }
    }

    pub fn now(&mut self, rate: f64, now: Instant) -> Load {
        self.forget(now);
        let (mut film, mut all, mut work, mut pictures) = (0, 0, 0, 0);
        for part in &self.parts {
            (film, all, work, pictures) = (film + part.film, all + part.all, work + part.work, pictures + part.pictures);
        }
        let mut load = Load {
            cores: self.cores, on_card: self.on_card, skipped: self.total,
            thin: self.thin.len() as u64, lately: self.skips.iter().map(|s| u64::from(s.1)).sum(),
            coarse: self.coarsened, coarse_lately: self.coarse.iter().map(|s| u64::from(s.1)).sum(), ..Load::default()
        };
        if film >= LEAST {
            load.picture = work as f64 / 1e6 / f64::from(pictures);
            load.interval = film as f64 * 1000.0 / SECOND as f64 / f64::from(all) / rate.max(0.01);
            load.share = Some(load.picture / load.interval / self.cores.max(1) as f64);
        }
        load
    }
}

impl Player {
    /// Billig att fråga ofta. Talen står kvar i en paus.
    pub fn load(&self) -> Load {
        let mut state = self.shared.lock();
        let rate = state.speed.0;
        state.load.now(rate, Instant::now())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn overhoppade_bilder_gor_inte_att_det_ser_latt_ut() {
        let start = Instant::now();
        let mut meter = Meter { cores: 2, ..Meter::default() };
        meter.picture(0, 60_000_000);
        assert_eq!(meter.now(1.0, start).share, None, "en bild räcker inte");
        for n in 1..500 {
            meter.picture(n * 1800, 24_000_000);
        }
        let load = meter.now(1.0, start);
        assert!((load.share.unwrap() - 0.6).abs() < 0.01 && (load.interval - 20.0).abs() < 0.01 && (load.picture - 24.0).abs() < 0.01, "{load:?}");
        assert!((meter.now(2.0, start).share.unwrap() - 1.2).abs() < 0.02, "dubbel fart är dubbelt så mycket");
        assert!(meter.parts.len() < 12);
        // Varannan hoppas över: de andra är lika dyra, och tiden mellan bilderna är den samma.
        for n in 250..500 {
            meter.skip(1, start);
            meter.picture(n * 3600, 24_000_000);
        }
        let load = meter.now(1.0, start);
        assert!((load.share.unwrap() - 0.6).abs() < 0.01, "{load:?}");
        assert_eq!((load.skipped, load.lately, meter.now(1.0, start + LATELY * 2).lately), (250, 250, 0));
        // Grövre bilder räknas för sig: då är det nära, men inget saknas.
        let later = start + LATELY * 2;
        meter.coarse(3, later);
        let load = Load { share: None, ..meter.now(1.0, later) };
        assert_eq!((load.coarse, load.coarse_lately, load.skipped, load.strain()), (3, 3, 250, Strain::Near));
        // En annan tid är en annan ström, och ger inget eget värde.
        meter.picture(1 << 40, 24_000_000);
        assert!((meter.now(1.0, start).interval - 20.0).abs() < 0.1);
        meter.restart();
        assert_eq!(meter.now(1.0, start).share, None);
    }
}
