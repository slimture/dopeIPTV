//! Aligns the picture changes to the screen's own, so that each picture is visible for as long as it
//! should be. Without it chance decides, when a picture is ready exactly at a change.
//!
//! The changes of the screen are numbered. Each picture gets a number, and is let through well before
//! that very one. If the frame rate divides almost evenly into the screen's, like 25 in 60 (twelve
//! changes for five pictures), that pattern is followed until the error against the sound becomes too
//! large.
use super::{FOREIGN, SECOND, State};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// The picture is released this large a part of a change before its own, so that it has time to be
/// drawn.
const ROOM: f64 = 0.75;
/// The change must come this long after the drawing for it to have waited for the screen. Otherwise
/// the time only says when we ourselves drew.
const WAITED: f64 = 0.15;
/// How many changes are needed before we trust them, and how close they must be on average.
const KNOWN: u32 = 8;
const CLOSE: f64 = 0.12;
/// Further away than this the change is not the one we thought.
const ASTRAY: f64 = 0.25;
/// And how old the latest one may be.
const FRESH: f64 = 10.0;
/// How much the rate of the screen may differ from the stated one.
const STATED: f64 = 0.01;
/// How far from its right time a picture may end up before the pattern is moved, in changes, beyond
/// the half that the rounding can give.
const DRIFT: f64 = 0.35;
const FLIP: f64 = 0.65;
/// How close to evenly the frame rate must divide into the screen's, with this many pictures in the
/// pattern. It is enough for the American ones that are one thousandth too slow.
const EVEN: f64 = 0.0013;
const PATTERN: i64 = 5;
/// How much the speed may be changed to make it divide exactly evenly. An hour becomes at most seven
/// seconds shorter, and the pitch does not change at all.
pub const MOST_FIT: f64 = 0.002;
const STEER: f64 = 0.0005;
/// Pictures with distances this alike, in 90 kHz, belong together. MKV rounds to whole thousandths.
const ALIKE: f64 = 270.0;
const ENOUGH: i64 = 6;
/// From and to what frequency a screen can run, in Hz.
pub const SLOWEST: f64 = 10.0;
pub const FASTEST: f64 = 1000.0;

/// When the screen changes picture.
#[derive(Debug, Clone, Copy, Default)]
struct Display {
    stated: Option<f64>,
    /// Seconds between two changes.
    period: f64,
    /// A change and its number.
    at: Option<(Instant, i64)>,
    seen: u32,
    /// How far from the expected time the changes come, in fractions of the period.
    off: f64,
    astray: u32,
}

/// Seconds from b to a, also backwards.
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
                // The numbers continue, because pictures may already have got theirs.
                (self.at, self.seen, self.period, self.astray) = (Some((now, number + place.ceil() as i64)), 0, 1.0 / stated, 0);
            }
            return;
        }
        self.astray = 0;
        self.seen += 1;
        self.off += (error.abs() - self.off) / f64::from(self.seen.min(16));
        let near = error * self.period;
        // Fast at the start, and then smoothed.
        let part = (1.0 / f64::from(self.seen + 1)).max(0.1);
        let moved = whole * self.period + near * part;
        self.at = Some((if moved >= 0.0 { at + Duration::from_secs_f64(moved) } else { at }, number + whole as i64));
        let usual = 1.0 / stated;
        self.period = (self.period + near * part * part / 2.0 / whole.max(1.0)).clamp(usual * (1.0 - STATED), usual * (1.0 + STATED));
    }

    /// Where between two changes we are, if we know it.
    fn place(&self, now: Instant) -> Option<f64> {
        let (at, number) = self.at?;
        let since = between(now, at);
        (self.stated.is_some() && self.seen >= KNOWN && self.off < CLOSE && since < FRESH).then(|| number as f64 + since / self.period)
    }
}

/// Which change each picture should be visible at.
#[derive(Debug, Clone, Default)]
struct Cadence {
    /// The first and latest picture in an even sequence, and the number of steps between them.
    run: Option<(i64, i64, i64)>,
    /// This many changes for this many pictures.
    even: Option<(i64, i64)>,
    /// The position of the latest picture: in parts of the pattern, or as it is.
    step: i64,
    place: f64,
    /// How far after that position the clock wants the picture.
    off: f64,
    /// The pictures that have been given a number but have not been shown.
    slots: VecDeque<(i64, i64)>,
    shown: Option<i64>,
}

/// Do `per` changes per picture divide almost evenly?
fn even(per: f64) -> Option<(i64, i64)> {
    (1..=PATTERN).map(|q| ((per * q as f64).round() as i64, q)).find(|&(m, q)| m > 0 && (per * q as f64 / m as f64 - 1.0).abs() <= EVEN)
}

impl Cadence {
    /// The average distance between the pictures, when it is even.
    fn length(&self) -> Option<f64> {
        self.run.filter(|r| r.2 >= ENOUGH).map(|(first, last, count)| (last - first) as f64 / count as f64)
    }

    /// The picture after the previous one has come. Gives the distance to it.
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

    /// The picture at `time` should be visible at `wanted`. A tick is `scale` changes.
    fn slot(&mut self, time: i64, wanted: f64, scale: f64) -> i64 {
        if let Some(known) = self.slots.iter().find(|s| s.0 == time) {
            if (wanted - known.1 as f64).abs() <= 1.5 {
                return known.1;
            }
            self.slots.clear(); // The clock has jumped.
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
        // Never two in the same one, if the screen can keep up with all of them.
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
    /// How much the speed is changed, beyond 1.
    fit: f64,
}

impl Pace {
    /// The frequency of the screen, and whether the speed may be changed a little to make it divide
    /// evenly.
    pub fn set(&mut self, stated: Option<f64>, adapt: bool) {
        if stated != self.display.stated {
            self.display = Display { stated, period: stated.map_or(0.0, |hz| 1.0 / hz), ..Display::default() };
            self.cadence = Cadence::default();
        }
        (self.adapt, self.fit) = (adapt, 0.0);
    }

    /// The screen has changed to what was finished drawing at `drawn`.
    pub fn swapped(&mut self, drawn: Option<Instant>, now: Instant) {
        self.display.swapped(drawn, now);
    }

    /// Do the pictures come more densely than the screen changes, with this many seconds between them?
    pub fn crowded(&self, apart: f64) -> bool {
        self.display.stated.is_some_and(|hz| apart * hz < 0.99)
    }

    /// What the next channel benefits from.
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
    /// How long the first picture in the queue should wait for its change. None when the changes of the
    /// screen are unknown: then the picture's own time applies.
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
            // The screen does not have time to show it. It is only wrong if it otherwise does.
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

    /// Calculates the small change of the speed.
    fn fit(&mut self) {
        let usual = self.speed.0 == 1.0 && self.ease.0 == 1.0 && !self.untouched; // Untouched sound has only one speed.
        let pace = &mut self.pace;
        let per = pace.cadence.length().map(|length| length / (SECOND as f64 * pace.display.period));
        let fit = per.zip(pace.cadence.even).filter(|_| pace.adapt && usual).map(|(per, (m, q))| per * q as f64 / m as f64 - 1.0);
        pace.fit = match fit.filter(|fit| fit.abs() <= MOST_FIT) {
            // And a little more, so that the error against the sound disappears.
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

    /// Randomness that is the same every time, from 0 to 1.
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
        /// The times are whole thousandths, as in MKV.
        rounded: bool,
        /// The window does not wait for the screen, so the changes say nothing.
        blind: bool,
        /// When the screen changes picture, in fractions of a change.
        phase: f64,
        /// The sound goes untouched to an amplifier.
        untouched: bool,
    }

    #[derive(Debug, Clone, Copy)]
    struct Result {
        /// Times per minute that the pattern of changes was broken.
        breaks: f64,
        /// How unevenly the pictures came against their own times, in ms: on average and at most.
        uneven: f64,
        /// The picture after the sound, in ms, on average and at most in either direction.
        late: f64,
        most: f64,
        dropped: u64,
        shown: usize,
        fit: f64,
    }

    /// Plays for two minutes with the real `choose`, a screen that waits for its changes, an audio device
    /// that answers a little wrong and a thread that wakes a little late.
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
        // The screen's clock is not the computer's, and starts anywhere.
        let period = 1.0 / setup.hz * 1.000_06;
        let phase = setup.phase * period;
        let (mut now, mut sound, mut next) = (0.1, 0.0, 0);
        let mut heard = 0.0; // Where the sound is, in the seconds of the stream.
        let mut seen: Vec<(i64, i64)> = Vec::new();
        let mut late = Vec::new();
        s.clock.set(0.0, after(now));
        let (mut last, mut begun) = (now, 0); // Dropped while the screen was unknown.
        while now < LENGTH {
            // The audio device says where it is forty times per second.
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
                    // The one that was taken is the one before the one that is now first.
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
        // During the first seconds we learn the screen.
        seen.retain(|s| phase + s.0 as f64 * period > 20.0);
        let per = setup.hz / setup.fps;
        let (m, q) = (1..=25i64).map(|q| ((per * q as f64).round() as i64, q)).find(|&(m, q)| (per * q as f64 / m as f64 - 1.0).abs() < 0.0013).unwrap();
        let q = if per < 1.0 { m } else { q }; // Then only this many of them are visible.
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

    /// Average over when the screen changes. The maximum is the worst.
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
            // Never further from the sound than half a change and a little more.
            let byte = 1000.0 / hz;
            for r in [&after, &both] {
                assert!(r.most < byte * 0.95 + 4.0, "{fps} på {hz}: {r:?}");
                assert!(r.dropped == 0, "det som skärmen inte hinner med är inte tappat: {r:?}");
                assert!((r.fit - 1.0).abs() <= MOST_FIT);
            }
            if (fps, hz) == (25.0, 144.0) {
                continue; // Does not divide evenly in any short pattern.
            }
            // The error against the screen must be corrected sometimes: as often as it grows by one step in the
            // pattern.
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

    /// A window that does not wait for the screen says nothing about it. Then everything is as before.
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
        // Stated as 60, but it is 59.94.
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
        // A completely different rate than the stated one gives nothing.
        let mut wrong = Display { stated: Some(60.0), period: 1.0 / 60.0, ..Display::default() };
        for n in 0..1200 {
            let swap = start + Duration::from_secs_f64(f64::from(n) / 75.0);
            wrong.swapped(Some(swap - Duration::from_millis(8)), swap);
            assert_eq!(wrong.place(swap), None);
        }
    }
}
