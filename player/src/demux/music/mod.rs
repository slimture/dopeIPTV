//! Music files: audio without picture, in the containers that only music has.
pub mod flac;
pub mod guide;
pub mod ogg;
pub mod pcm;
pub mod tags;

use super::mp4::boxes::{Boxes, Kind};

/// Closer than this, what is in between is read instead of making a new request.
const NEAR: u64 = 256 << 10;
/// The search starts this little before the guess, so that it usually lands right.
const BACK: u64 = 24 << 10;
/// At most this many positions are tried.
const TRIES: u32 = 24;

fn boxes(data: &[u8]) -> impl Iterator<Item = (Kind, &[u8])> {
    Boxes(data)
}

/// What has been fetched but not used, and where in the file it is.
#[derive(Default)]
pub(super) struct Reel {
    data: Vec<u8>,
    start: usize,
    pub(super) at: u64,
    /// This much of what comes is to be discarded.
    skip: u64,
    pub(super) jump: Option<u64>,
    /// The length of the file, when it can be read anywhere.
    pub(super) length: Option<u64>,
}

impl Reel {
    pub(super) fn new(length: Option<u64>) -> Self {
        Self { length, ..Self::default() }
    }

    pub(super) fn push(&mut self, data: &[u8]) {
        let skip = self.skip.min(data.len() as u64);
        self.skip -= skip;
        if self.start > self.data.len() / 2 {
            self.data.drain(..self.start);
            self.start = 0;
        }
        self.data.extend_from_slice(&data[skip as usize..]);
    }

    pub(super) fn data(&self) -> &[u8] {
        &self.data[self.start..]
    }

    /// Goes past this many bytes, even ones that have not arrived.
    pub(super) fn pass(&mut self, count: u64) {
        let here = count.min(self.data().len() as u64);
        self.start += here as usize;
        self.at += here;
        let left = count - here;
        if self.length.is_some() && left > NEAR {
            self.go(self.at.saturating_add(left));
        } else {
            self.skip += left;
            self.at += left;
        }
    }

    pub(super) fn take(&mut self, count: usize) -> Vec<u8> {
        let data = self.data()[..count].to_vec();
        self.pass(count as u64);
        data
    }

    /// Continues at another position in the file.
    pub(super) fn go(&mut self, offset: u64) {
        self.clear();
        (self.at, self.jump) = (offset, Some(offset));
    }

    pub(super) fn clear(&mut self) {
        self.at += self.data().len() as u64;
        self.data.clear();
        (self.start, self.skip) = (0, 0);
    }
}

/// Searches for a time in a file where each frame states its own. The time is in samples.
struct Search {
    goal: u64,
    /// Here it is certainly earlier than the target, and here it is later.
    low: (u64, u64),
    high: (u64, Option<u64>),
    /// Where the latest attempt started, and how close to the target is good enough.
    from: u64,
    near: u64,
    left: u32,
    settled: bool,
}

impl Search {
    /// Where the first attempt is made.
    fn new(goal: u64, low: (u64, u64), high: (u64, Option<u64>), near: u64) -> (Self, u64) {
        let mut search = Self { goal, low, high, from: low.0, near, left: TRIES, settled: false };
        let first = search.guess();
        (search, first)
    }

    fn guess(&mut self) -> u64 {
        let span = self.high.0.saturating_sub(self.low.0);
        let whole = self.high.1.map(|time| time.saturating_sub(self.low.1)).filter(|t| *t > 0);
        let part = whole.map_or(0.5, |whole| ((self.goal - self.low.1) as f64 / whole as f64).min(1.0));
        // Half every other time, in case the file is uneven.
        let part = if self.left % 4 == 1 { 0.5 } else { part };
        self.from = self.low.0 + ((span as f64 * part) as u64).saturating_sub(BACK);
        self.settled = self.from == self.low.0;
        self.left -= 1;
        self.from
    }

    /// From byte `at` the time is counted from `time`. The next position to try, or None when it can be
    /// played from here.
    fn found(&mut self, at: u64, time: u64) -> Option<u64> {
        if self.settled || time <= self.goal && (self.goal - time <= self.near || self.left == 0) {
            return None;
        }
        if time <= self.goal && at > self.low.0 {
            self.low = (at, time);
        } else {
            self.high = (self.from, Some(time));
        }
        Some(self.next())
    }

    /// There was nothing more after the latest attempt.
    fn missed(&mut self) -> Option<u64> {
        if self.settled {
            return None;
        }
        self.high = (self.from, None);
        Some(self.next())
    }

    fn next(&mut self) -> u64 {
        if self.left == 0 || self.high.0 <= self.low.0 + BACK {
            (self.from, self.settled) = (self.low.0, true);
            return self.low.0;
        }
        self.guess()
    }
}

/// Samples to 90 kHz, rounded down.
pub(super) fn ticks(samples: u64, rate: u32) -> u64 {
    (u128::from(samples) * 90_000 / u128::from(rate.max(1))) as u64
}

pub(super) fn samples(ticks: u64, rate: u32) -> u64 {
    (u128::from(ticks) * u128::from(rate) / 90_000) as u64
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sokningen_hittar_ratt_i_ojamna_filer() {
        // Frames of 1000 samples with different sizes: first small, then large.
        let places: Vec<u64> = (0..5000u64).scan(77, |at, n| { let here = *at; *at += if n < 3000 { 300 } else { 9000 }; Some(here) }).collect();
        let end = places[4999] + 9000;
        for goal in [0, 1, 999, 1000, 2_345_678, 3_100_000, 4_999_999] {
            for known in [Some(5_000_000), None] {
                let (mut search, mut from) = Search::new(goal, (77, 0), (end, known), 20_000);
                let mut tries = 0;
                let landed = loop {
                    tries += 1;
                    let next = match places.iter().position(|p| *p >= from) {
                        Some(n) => search.found(places[n], n as u64 * 1000).map_or(Err(n as u64 * 1000), Ok),
                        None => search.missed().map_or(Err(5_000_000), Ok),
                    };
                    match next {
                        Ok(next) => from = next,
                        Err(time) => break time,
                    }
                };
                assert!(landed <= goal && goal - landed < 120_000, "{goal} {known:?}: {landed}");
                assert!(tries < 20, "{goal} {known:?}: {tries} försök");
            }
        }
    }
}
