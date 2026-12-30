//! How close to the limit the decoding is, so that it is possible to warn before pictures are
//! dropped.
use super::{Player, SECOND};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// How much film it is calculated over, in pieces of this much.
const SPAN: i64 = 4 * SECOND;
const PART: i64 = SECOND / 2;
/// Less than this says nothing: a key frame costs several times more than the others.
const LEAST: i64 = SECOND;
/// How long we remember that pictures were skipped.
const LATELY: Duration = Duration::from_secs(10);

/// The decoding right now, averaged over the latest four seconds of film.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Load {
    /// The share of the processor that the decoding needs to keep up, of the cores it can use. Above 1 it
    /// does not work. None until a second of film has been decoded.
    pub share: Option<f64>,
    /// Processor time for a picture, in all threads together, and the time between two pictures as they
    /// are played. Milliseconds.
    pub picture: f64,
    pub interval: f64,
    /// How many cores the decoder can use.
    pub cores: usize,
    /// Pictures that were not visible because the decoding did not keep up, since opening and in the
    /// latest ten seconds.
    pub skipped: u64,
    pub lately: u64,
    /// Pictures, or fields, that became a little coarser so that the decoding would keep up, in the same
    /// way.
    pub coarse: u64,
    pub coarse_lately: u64,
    /// Pictures in the latest ten seconds that were shown when almost nothing was finished after them. It
    /// also notices that other things take the processor, and threads that wait for each other.
    pub thin: u64,
    /// The GPU decodes, so the numbers only apply to what is left for the processor.
    pub on_card: bool,
}

/// From this large a share it is close. Measured in `docs/ide.md`: below it nothing was dropped.
const NEAR: f64 = 0.7;

/// How many times in ten seconds the buffer of finished pictures may almost run out.
const THIN: u64 = 5;

/// How strained the computer is by decoding.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Strain {
    Calm,
    /// Nothing has been skipped lately, but a heavier scene can become too much.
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
    /// The processor time in nanoseconds, and the pictures that it was enough for.
    work: u64,
    pictures: u32,
    /// This long a stretch of film, and all pictures in it, including those that were skipped.
    film: i64,
    all: u32,
}

#[derive(Default)]
pub(super) struct Meter {
    parts: VecDeque<Part>,
    last: Option<i64>,
    /// Skipped since the latest picture.
    pending: u32,
    total: u64,
    skips: VecDeque<(Instant, u32)>,
    coarsened: u64,
    coarse: VecDeque<(Instant, u32)>,
    /// All pictures that were not visible, including those that whoever shows them was late with.
    lost: VecDeque<(Instant, u32)>,
    thin: VecDeque<(Instant, u32)>,
    /// The buffer of finished pictures has been full since it started over.
    filled: bool,
    pub cores: usize,
    pub on_card: bool,
}

impl Meter {
    /// A picture is decoded, and this much work has been done since the previous one.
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
        // If the time jumps it says nothing about the rate.
        if (1..SECOND).contains(&step) {
            part.film += step;
            part.all += 1 + skipped;
        }
    }

    /// What comes now is something other than the previous.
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

    /// This many became coarser.
    pub fn coarse(&mut self, count: u32, now: Instant) {
        self.coarsened += u64::from(count);
        self.forget(now);
        self.coarse.push_back((now, count));
    }

    /// A picture is shown, and this many are finished out of those that fit. `more` is whether the
    /// decoder has something to do: otherwise it is data that is missing.
    pub fn ready(&mut self, count: usize, room: usize, more: bool, now: Instant) {
        self.filled |= count + 1 >= room;
        if self.filled && more && 3 * count <= room {
            self.forget(now);
            self.thin.push_back((now, 1));
        }
    }

    /// This many pictures were not visible, and of them this many were decoded but too late. Gives how
    /// many have not been visible in the latest ten seconds.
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
    /// Cheap to ask often. The numbers remain during a pause.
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
        // Every other one is skipped: the others cost the same, and the time between the pictures is the
        // same.
        for n in 250..500 {
            meter.skip(1, start);
            meter.picture(n * 3600, 24_000_000);
        }
        let load = meter.now(1.0, start);
        assert!((load.share.unwrap() - 0.6).abs() < 0.01, "{load:?}");
        assert_eq!((load.skipped, load.lately, meter.now(1.0, start + LATELY * 2).lately), (250, 250, 0));
        // Coarser pictures are counted separately: then it is close, but nothing is missing.
        let later = start + LATELY * 2;
        meter.coarse(3, later);
        let load = Load { share: None, ..meter.now(1.0, later) };
        assert_eq!((load.coarse, load.coarse_lately, load.skipped, load.strain()), (3, 3, 250, Strain::Near));
        // A different time is a different stream, and gives no value of its own.
        meter.picture(1 << 40, 24_000_000);
        assert!((meter.now(1.0, start).interval - 20.0).abs() < 0.1);
        meter.restart();
        assert_eq!(meter.now(1.0, start).share, None);
    }
}
