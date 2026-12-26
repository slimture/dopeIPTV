//! Lägger bildbytena efter skärmens egna, så att varje bild syns så länge som den
//! ska. Utan det avgör slumpen, när en bild blir klar precis vid ett byte.
//!
//! Skärmens byten numreras. Varje bild får ett nummer, och släpps fram i god tid
//! före just det. Går bildfrekvensen nästan jämnt upp i skärmens, som 25 i 60
//! (tolv byten på fem bilder), följs det mönstret tills felet mot ljudet blir för stort.
use super::{FOREIGN, SECOND, State};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// Så stor del av ett byte före sitt eget släpps bilden, så att den hinner ritas.
const ROOM: f64 = 0.75;
/// Så länge efter ritningen måste bytet komma för att det ska ha väntat på skärmen.
/// Annars säger tiden bara när vi själva ritade.
const WAITED: f64 = 0.15;
/// Så många byten behövs innan vi litar på dem, och så nära ska de i snitt ligga.
const KNOWN: u32 = 8;
const CLOSE: f64 = 0.12;
/// Längre bort än så är bytet inte det vi trodde.
const ASTRAY: f64 = 0.25;
/// Och så gammalt får det senaste vara.
const FRESH: f64 = 10.0;
/// Så mycket får skärmens takt skilja från den som är sagd.
const STATED: f64 = 0.01;
/// Så långt från sin rätta tid får en bild hamna innan mönstret flyttas, i byten,
/// utöver det halva som avrundningen kan ge.
const DRIFT: f64 = 0.35;
const FLIP: f64 = 0.65;
/// Så nära ska bildfrekvensen gå jämnt upp i skärmens, med så många bilder i mönstret.
/// Det räcker för de amerikanska som är en tusendel för långsamma.
const EVEN: f64 = 0.0013;
const PATTERN: i64 = 5;
/// Så mycket får farten ändras för att det ska gå precis jämnt upp. En timme blir
/// högst sju sekunder kortare, och tonhöjden ändras inte alls.
pub const MOST_FIT: f64 = 0.002;
const STEER: f64 = 0.0005;
/// Bilder med så lika avstånd, i 90 kHz, hör ihop. MKV avrundar till hela tusendelar.
const ALIKE: f64 = 270.0;
const ENOUGH: i64 = 6;
/// Från och till vilken frekvens en skärm kan gå, i Hz.
pub const SLOWEST: f64 = 10.0;
pub const FASTEST: f64 = 1000.0;

/// När skärmen byter bild.
#[derive(Debug, Clone, Copy, Default)]
struct Display {
    stated: Option<f64>,
    /// Sekunder mellan två byten.
    period: f64,
    /// Ett byte och dess nummer.
    at: Option<(Instant, i64)>,
    seen: u32,
    /// Så långt från väntad tid bytena kommer, i delar av perioden.
    off: f64,
    astray: u32,
}

/// Sekunder från b till a, även bakåt.
fn between(a: Instant, b: Instant) -> f64 {
    a.saturating_duration_since(b).as_secs_f64() - b.saturating_duration_since(a).as_secs_f64()
}

impl Display {
    fn swapped(&mut self, drawn: Option<Instant>, now: Instant) {
        let Some(stated) = self.stated else { return };
        if drawn.is_none_or(|drawn| between(now, drawn) < WAITED * self.period) {
            return;
        }
        let Some((at, number)) = self.at else {
            (self.at, self.seen, self.off, self.astray) = (Some((now, 0)), 0, 0.0, 0);
            return;
        };
        let place = between(now, at) / self.period;
        let (whole, error) = (place.round(), place - place.round());
        if error.abs() > ASTRAY {
            self.astray += 1;
            if self.astray > 4 {
                // Numren fortsätter, för bilder kan redan ha fått sina.
                (self.at, self.seen, self.period, self.astray) = (Some((now, number + place.ceil() as i64)), 0, 1.0 / stated, 0);
            }
            return;
        }
        self.astray = 0;
        self.seen += 1;
        self.off += (error.abs() - self.off) / f64::from(self.seen.min(16));
        let near = error * self.period;
        // Snabbt i början, och sedan utjämnat.
        let part = (1.0 / f64::from(self.seen + 1)).max(0.1);
        let moved = whole * self.period + near * part;
        self.at = Some((if moved >= 0.0 { at + Duration::from_secs_f64(moved) } else { at }, number + whole as i64));
        let usual = 1.0 / stated;
        self.period = (self.period + near * part * part / 2.0 / whole.max(1.0)).clamp(usual * (1.0 - STATED), usual * (1.0 + STATED));
    }

    /// Var mellan två byten vi är, om vi vet det.
    fn place(&self, now: Instant) -> Option<f64> {
        let (at, number) = self.at?;
        let since = between(now, at);
        (self.stated.is_some() && self.seen >= KNOWN && self.off < CLOSE && since < FRESH).then(|| number as f64 + since / self.period)
    }
}

/// Vilket byte varje bild ska synas vid.
#[derive(Debug, Clone, Default)]
struct Cadence {
    /// Första och senaste bilden i en jämn följd, och antalet steg däremellan.
    run: Option<(i64, i64, i64)>,
    /// Så många byten på så många bilder.
    even: Option<(i64, i64)>,
    /// Den senaste bildens plats: i delar av mönstret, eller som den är.
    step: i64,
    place: f64,
    /// Så långt efter den platsen vill klockan ha bilden.
    off: f64,
    /// Bilderna som har fått ett nummer men inte har visats.
    slots: VecDeque<(i64, i64)>,
    shown: Option<i64>,
}

/// Går `per` byten på en bild nästan jämnt upp?
fn even(per: f64) -> Option<(i64, i64)> {
    (1..=PATTERN).map(|q| ((per * q as f64).round() as i64, q)).find(|&(m, q)| m > 0 && (per * q as f64 / m as f64 - 1.0).abs() <= EVEN)
}

impl Cadence {
    /// Medelavståndet mellan bilderna, när det är jämnt.
    fn length(&self) -> Option<f64> {
        self.run.filter(|r| r.2 >= ENOUGH).map(|(first, last, count)| (last - first) as f64 / count as f64)
    }

    /// Bilden efter den förra har kommit. Ger avståndet dit.
    fn follow(&mut self, time: i64) -> Option<i64> {
        let Some((first, last, count)) = self.run else {
            self.run = Some((time, time, 0));
            return None;
        };
        let apart = time - last;
        let usual = if count > 0 { (last - first) as f64 / count as f64 } else { apart as f64 };
        if apart <= 0 || (apart as f64 - usual).abs() > ALIKE {
            self.run = Some((time, time, 0));
        } else if count >= 2000 {
            self.run = Some((first + (usual * 1000.0) as i64, time, count - 999));
        } else {
            self.run = Some((first, time, count + 1));
        }
        (apart > 0).then_some(apart)
    }

    /// Bilden vid `time` borde synas vid `wanted`. En tick är `scale` byten.
    fn slot(&mut self, time: i64, wanted: f64, scale: f64) -> i64 {
        if let Some(known) = self.slots.iter().find(|s| s.0 == time) {
            if (wanted - known.1 as f64).abs() <= 1.5 {
                return known.1;
            }
            self.slots.clear(); // Klockan har hoppat.
        }
        let apart = self.follow(time).map(|a| a as f64 * scale);
        let now_even = self.length().and_then(|length| even(length * scale));
        let same = apart.is_some() && now_even == self.even;
        self.even = now_even;
        let mut slot = if let Some((m, q)) = now_even {
            self.step += m;
            if !same || (wanted - self.step as f64 / q as f64).abs() > DRIFT.max(FLIP / q as f64) {
                self.step = (wanted * q as f64).round() as i64;
            }
            self.place = self.step as f64 / q as f64;
            self.off = wanted - self.place;
            (2 * self.step + q).div_euclid(2 * q)
        } else {
            self.place += apart.unwrap_or(f64::MAX);
            let off = wanted - self.place;
            self.place = if off.abs() > FLIP { wanted } else { self.place + off / 20.0 };
            self.place.round() as i64
        };
        // Aldrig två i samma, om skärmen hinner med alla.
        if let Some(last) = self.slots.back().map(|s| s.1).or(self.shown) {
            let crowded = apart.is_some_and(|a| a < 0.99);
            slot = slot.max(if crowded { last } else { last + 1 });
        }
        if self.slots.len() > 8 {
            self.slots.pop_front();
        }
        self.slots.push_back((time, slot));
        slot
    }
}

#[derive(Debug, Clone, Default)]
pub(super) struct Pace {
    display: Display,
    cadence: Cadence,
    adapt: bool,
    /// Så mycket ändras farten, utöver 1.
    fit: f64,
}

impl Pace {
    /// Skärmens frekvens, och om farten får ändras lite för att det ska gå jämnt upp.
    pub fn set(&mut self, stated: Option<f64>, adapt: bool) {
        if stated != self.display.stated {
            self.display = Display { stated, period: stated.map_or(0.0, |hz| 1.0 / hz), ..Display::default() };
            self.cadence = Cadence::default();
        }
        (self.adapt, self.fit) = (adapt, 0.0);
    }

    /// Skärmen har bytt till det som var färdigritat vid `drawn`.
    pub fn swapped(&mut self, drawn: Option<Instant>, now: Instant) {
        self.display.swapped(drawn, now);
    }

    /// Kommer bilderna tätare än skärmen byter, med så många sekunder emellan?
    pub fn crowded(&self, apart: f64) -> bool {
        self.display.stated.is_some_and(|hz| apart * hz < 0.99)
    }

    /// Det nästa kanal har nytta av.
    pub fn carried(&self) -> Self {
        Self { display: self.display, adapt: self.adapt, ..Self::default() }
    }

    pub fn fit(&self) -> f64 {
        1.0 + self.fit
    }

    fn rest(&mut self) {
        (self.cadence, self.fit) = (Cadence::default(), 0.0);
    }
}

impl State {
    /// Hur länge den första bilden i kön ska vänta på sitt byte. Inget när skärmens
    /// byten är okända: då gäller bildens egen tid.
    pub(super) fn paced(&mut self, now: Instant) -> Option<Duration> {
        let (place, clock) = (self.pace.display.place(now), self.time(now));
        let (Some(place), Some(clock), false) = (place, clock, self.clock.is_stopped()) else {
            self.pace.rest();
            return None;
        };
        let period = self.pace.display.period;
        let scale = 1.0 / (SECOND as f64 * self.clock.rate() * period);
        let wanted = |time: i64| place + (time as f64 - clock) * scale;
        let slot = loop {
            let Some(&(time, _)) = self.pictures.front() else { return Some(Duration::from_secs_f64(period / 4.0)) };
            let cadence = &mut self.pace.cadence;
            let slot = cadence.slot(time, wanted(time), scale);
            let next = self.pictures.get(1).map(|p| p.0).filter(|next| ((next - time) as f64).abs() < FOREIGN);
            let next = next.map(|next| (next, cadence.slot(next, wanted(next), scale)));
            let missed = cadence.shown.is_some_and(|shown| slot <= shown);
            if !missed && next.is_none_or(|next| next.1 > slot) {
                break slot;
            }
            // Skärmen hinner inte visa den. Det är bara fel om den gör det annars.
            let crowded = next.is_some_and(|next| ((next.0 - time) as f64) * scale < 0.99);
            self.stats.dropped += u64::from(missed && !crowded);
            self.pictures.pop_front();
            cadence.slots.retain(|s| s.0 != time);
        };
        self.fit();
        let wait = (slot as f64 - ROOM - place) * period;
        if wait > 0.0 {
            return Some(Duration::from_secs_f64(wait));
        }
        let cadence = &mut self.pace.cadence;
        cadence.slots.pop_front();
        cadence.shown = Some(slot.max(place.floor() as i64 + 1));
        Some(Duration::ZERO)
    }

    /// Räknar ut den lilla ändringen av farten.
    fn fit(&mut self) {
        let usual = self.speed.0 == 1.0 && self.ease.0 == 1.0 && !self.untouched; // Orört ljud har bara en fart.
        let pace = &mut self.pace;
        let per = pace.cadence.length().map(|length| length / (SECOND as f64 * pace.display.period));
        let fit = per.zip(pace.cadence.even).filter(|_| pace.adapt && usual).map(|(per, (m, q))| per * q as f64 / m as f64 - 1.0);
        pace.fit = match fit.filter(|fit| fit.abs() <= MOST_FIT) {
            // Och lite till, så att felet mot ljudet försvinner.
            Some(fit) => {
                let off = pace.cadence.off.clamp(-1.0, 1.0);
                ((fit + off * STEER).clamp(-MOST_FIT, MOST_FIT) * 1e5).round() / 1e5
            }
            None => 0.0,
        };
    }
}

#[cfg(test)]
pub mod tests {
    use super::super::{Poll, choose};
    use super::*;
    use crate::video::{Kind, Picture, Plane, VideoFormat};
    use std::sync::Arc;

    /// Slump som är lika varje gång, från 0 till 1.
    struct Dice(u64);

    impl Dice {
        fn roll(&mut self) -> f64 {
            self.0 ^= self.0 << 13;
            self.0 ^= self.0 >> 7;
            self.0 ^= self.0 << 17;
            (self.0 >> 11) as f64 / (1u64 << 53) as f64
        }
    }

    struct Setup {
        fps: f64,
        hz: f64,
        paced: bool,
        adapt: bool,
        /// Tiderna är hela tusendelar, som i MKV.
        rounded: bool,
        /// Fönstret väntar inte på skärmen, så bytena säger inget.
        blind: bool,
        /// När skärmen byter bild, i delar av ett byte.
        phase: f64,
        /// Ljudet går orört till en förstärkare.
        untouched: bool,
    }

    #[derive(Debug, Clone, Copy)]
    struct Result {
        /// Gånger i minuten som mönstret av byten bröts.
        breaks: f64,
        /// Hur ojämnt bilderna kom mot sina egna tider, i ms: i snitt och som mest.
        uneven: f64,
        /// Bilden efter ljudet, i ms, i snitt och som mest åt något håll.
        late: f64,
        most: f64,
        dropped: u64,
        shown: usize,
        fit: f64,
    }

    /// Spelar i två minuter med den riktiga `choose`, en skärm som väntar på sina
    /// byten, ett ljudkort som svarar lite fel och en tråd som vaknar lite sent.
    fn play(setup: &Setup) -> Result {
        const LENGTH: f64 = 120.0;
        let start = Instant::now();
        let after = |seconds: f64| start + Duration::from_secs_f64(seconds);
        let mut dice = Dice(0x9e37_79b9_7f4a_7c15);
        let picture = Arc::new(blank());
        let mut s = State { has_video: true, has_audio: true, origin: Some(0), untouched: setup.untouched, ..State::default() };
        s.pace.set(setup.paced.then_some(setup.hz), setup.adapt);
        let ticks = |n: i64| {
            let time = n as f64 / setup.fps;
            (if setup.rounded { (time * 1000.0).round() / 1000.0 } else { time } * SECOND as f64).round() as i64
        };
        // Skärmens klocka är inte datorns, och börjar var som helst.
        let period = 1.0 / setup.hz * 1.000_06;
        let phase = setup.phase * period;
        let (mut now, mut sound, mut next) = (0.1, 0.0, 0);
        let mut heard = 0.0; // Var ljudet är, i strömmens sekunder.
        let mut seen: Vec<(i64, i64)> = Vec::new();
        let mut late = Vec::new();
        s.clock.set(0.0, after(now));
        let (mut last, mut begun) = (now, 0); // Tappade medan skärmen var okänd.
        while now < LENGTH {
            // Ljudkortet säger var det är fyrtio gånger i sekunden.
            while sound < now {
                let rate = s.rate();
                heard += (sound - last).max(0.0) * rate;
                last = sound.max(last);
                if sound > 0.1 {
                    s.clock.correct((heard + (dice.roll() - 0.5) * 0.003) * SECOND as f64, after(sound));
                    s.clock.set_rate(rate, after(sound));
                }
                sound += 0.025;
            }
            while s.pictures.len() < 4 {
                s.pictures.push_back((ticks(next), picture.clone()));
                next += 1;
            }
            let time = s.pictures.front().unwrap().0;
            let times: Vec<i64> = s.pictures.iter().map(|p| p.0).collect();
            match choose(&mut s, after(now)) {
                Poll::Wait(wait) => now += wait.as_secs_f64() + 0.0001 + dice.roll().powi(4) * 0.003,
                Poll::Show(_) => {
                    // Den som togs är den före den som nu är först.
                    let taken = s.pictures.front().map_or(time, |f| times[times.iter().position(|t| *t == f.0).unwrap() - 1]);
                    now += 0.001 + dice.roll() * 0.003;
                    let drawn = now;
                    let number = ((now - phase) / period).ceil();
                    let swap = phase + number * period;
                    seen.push((number as i64, taken));
                    if swap <= 20.0 {
                        begun = s.stats.dropped;
                    } else {
                        let stream = heard + (swap - last) * s.rate();
                        late.push((stream - taken as f64 / SECOND as f64) * 1000.0);
                    }
                    now = if setup.blind { now + 0.0002 } else { swap + dice.roll() * 0.0004 };
                    s.pace.swapped(Some(after(drawn)), after(now));
                }
                Poll::Ended => unreachable!(),
            }
        }
        // De första sekunderna lär vi oss skärmen.
        seen.retain(|s| phase + s.0 as f64 * period > 20.0);
        let per = setup.hz / setup.fps;
        let (m, q) = (1..=25i64).map(|q| ((per * q as f64).round() as i64, q)).find(|&(m, q)| (per * q as f64 / m as f64 - 1.0).abs() < 0.0013).unwrap();
        let q = if per < 1.0 { m } else { q }; // Då syns bara så många av dem.
        let m = if per < 1.0 { q } else { m };
        let breaks = seen.windows(q as usize + 1).filter(|w| w[q as usize].0 - w[0].0 != m).count();
        let mean = late.iter().sum::<f64>() / late.len() as f64;
        let uneven = (late.iter().map(|l| (l - mean).powi(2)).sum::<f64>() / late.len() as f64).sqrt();
        Result {
            breaks: breaks as f64 / q as f64 * 60.0 / (LENGTH - 20.0),
            uneven, late: mean,
            most: late.iter().fold(0.0, |m, l| l.abs().max(m)),
            dropped: s.stats.dropped - begun, shown: seen.len(), fit: s.pace.fit(),
        }
    }

    pub fn blank() -> Picture {
        let format = VideoFormat { width: 2, height: 2, ..VideoFormat::default() };
        let planes = [0; 3].map(|_| Plane { data: vec![0u8; 4], stride: 2 });
        Picture { format, kind: Kind::I, pixels: planes.into(), pts: None, progressive: true, top_first: true, repeat_first: false, damaged: false, dolby: None }
    }

    /// Medel över när skärmen byter. Det mesta är det värsta.
    fn average(fps: f64, hz: f64, paced: bool, adapt: bool, rounded: bool, blind: bool) -> Result {
        const PHASES: usize = 10;
        let all: Vec<_> = (0..PHASES).map(|n| play(&Setup { fps, hz, paced, adapt, rounded, blind, phase: n as f64 / PHASES as f64, untouched: false })).collect();
        let mean = |part: fn(&Result) -> f64| all.iter().map(part).sum::<f64>() / PHASES as f64;
        Result {
            breaks: mean(|r| r.breaks), uneven: mean(|r| r.uneven), late: mean(|r| r.late),
            most: all.iter().fold(0.0, |m, r| r.most.max(m)),
            dropped: all.iter().map(|r| r.dropped).max().unwrap(), shown: all[0].shown, fit: all[0].fit,
        }
    }

    const NTSC: f64 = 1.0 / 1.001;

    #[test]
    fn jamnare_an_utan() {
        println!("{:>7} {:>7}         brott/min   ojämnt ms   efter ljudet ms (mest)  tappade  visade  fart", "fps", "Hz");
        let pairs = [
            (25.0, 60.0), (50.0, 60.0), (24.0 * NTSC, 24.0), (24.0 * NTSC, 60.0), (25.0, 60.0 * NTSC), (30.0 * NTSC, 60.0), (60.0 * NTSC, 60.0),
            (25.0, 50.0), (50.0, 50.0), (60.0, 60.0), (24.0, 75.0), (25.0, 144.0), (60.0, 50.0), (50.0, 24.0),
        ];
        for (fps, hz) in pairs {
            let run = |paced, adapt| average(fps, hz, paced, adapt, false, false);
            let (before, after, both) = (run(false, false), run(true, false), run(true, true));
            for (name, r) in [("före", &before), ("efter", &after), ("och ljud", &both)] {
                println!("{fps:7.3} {hz:7.3} {name:>8} {:9.1} {:11.2} {:11.1} ({:5.1}) {:12} {:7}  {:.5}", r.breaks, r.uneven, r.late, r.most, r.dropped, r.shown, r.fit);
            }
            // Aldrig längre från ljudet än ett halvt byte och lite till.
            let byte = 1000.0 / hz;
            for r in [&after, &both] {
                assert!(r.most < byte * 0.95 + 4.0, "{fps} på {hz}: {r:?}");
                assert!(r.dropped == 0, "det som skärmen inte hinner med är inte tappat: {r:?}");
                assert!((r.fit - 1.0).abs() <= MOST_FIT);
            }
            if (fps, hz) == (25.0, 144.0) {
                continue; // Går inte jämnt upp i något kort mönster.
            }
            // Felet mot skärmen måste rättas ibland: så ofta som det växer ett steg i mönstret.
            let (m, q) = (1..=5).map(|q| ((hz / fps * f64::from(q)).round(), f64::from(q))).find(|(m, q)| (hz / fps * q / m - 1.0).abs() < 0.002).unwrap_or((25.0, 12.0));
            let drift = (hz / fps * q / m - 1.0).abs() + 0.000_06;
            let needed = drift * hz.min(fps) * 60.0 * q.max(m / q);
            assert!(after.breaks <= needed + 1.0, "{fps} på {hz}: {} brott i minuten, {needed} behövs", after.breaks);
            assert!(after.breaks <= before.breaks + 0.5 && after.uneven <= before.uneven + 0.6, "{fps} på {hz}");
            if (hz / fps * q / m - 1.0).abs() < 0.0012 {
                assert!(both.breaks < 0.7, "{fps} på {hz}: {} brott i minuten när ljudet följer med", both.breaks);
            }
        }
    }

    #[test]
    fn orort_ljud_behaller_farten() {
        let run = |untouched| play(&Setup { fps: 25.0, hz: 60.0 * NTSC, paced: true, adapt: true, rounded: false, blind: false, phase: 0.3, untouched });
        let (own, amplifier) = (run(false), run(true));
        assert!(own.fit != 1.0 && amplifier.fit == 1.0 && amplifier.dropped == 0, "{own:?} {amplifier:?}");
    }

    #[test]
    fn tider_i_hela_tusendelar() {
        for (fps, hz) in [(24.0 * NTSC, 60.0), (25.0, 60.0), (60.0 * NTSC, 60.0)] {
            let [before, after] = [false, true].map(|paced| average(fps, hz, paced, paced, true, false));
            println!("{fps:.3} på {hz}: {:.1} brott i minuten före, {:.1} efter", before.breaks, after.breaks);
            assert!(after.breaks < 0.7 && after.breaks <= before.breaks);
        }
    }

    /// Ett fönster som inte väntar på skärmen säger inget om den. Då är allt som förut.
    #[test]
    fn utan_kanda_byten_som_forut() {
        for (fps, hz) in [(25.0, 60.0), (50.0, 50.0)] {
            let [before, after] = [false, true].map(|paced| average(fps, hz, paced, true, false, true));
            assert_eq!((before.breaks, before.late, after.fit), (after.breaks, after.late, 1.0));
        }
    }

    #[test]
    fn skarmens_takt_hittas() {
        let start = Instant::now();
        let mut dice = Dice(7);
        // Sagt 60, men det är 59,94.
        let mut display = Display { stated: Some(60.0), period: 1.0 / 60.0, ..Display::default() };
        let real = 1.001 / 60.0;
        assert_eq!(display.place(start), None);
        for n in 0..1200 {
            let swap = start + Duration::from_secs_f64(f64::from(n) * real + dice.roll() * 0.001);
            display.swapped(Some(swap - Duration::from_millis(8)), swap);
        }
        assert!((display.period / real - 1.0).abs() < 2e-4, "{} Hz", 1.0 / display.period);
        let place = display.place(start + Duration::from_secs_f64(1200.0 * real)).unwrap();
        assert!((place - place.round()).abs() < 0.08, "{place}");
        // En helt annan takt än den sagda ger inget.
        let mut wrong = Display { stated: Some(60.0), period: 1.0 / 60.0, ..Display::default() };
        for n in 0..1200 {
            let swap = start + Duration::from_secs_f64(f64::from(n) / 75.0);
            wrong.swapped(Some(swap - Duration::from_millis(8)), swap);
            assert_eq!(wrong.place(swap), None);
        }
    }
}
