//! Musikfiler: ljud utan bild, i de förpackningar som bara musik har.
pub mod flac;
pub mod guide;
pub mod ogg;
pub mod pcm;
pub mod tags;

use super::mp4::boxes::{Boxes, Kind};

/// Närmare än så läses det mellan i stället för att fråga på nytt.
const NEAR: u64 = 256 << 10;
/// Sökningen börjar så här lite före gissningen, så att den oftast hamnar rätt.
const BACK: u64 = 24 << 10;
/// Så många platser provas som mest.
const TRIES: u32 = 24;

fn boxes(data: &[u8]) -> impl Iterator<Item = (Kind, &[u8])> {
    Boxes(data)
}

/// Det som är hämtat men inte använt, och var i filen det ligger.
#[derive(Default)]
pub(super) struct Reel {
    data: Vec<u8>,
    start: usize,
    pub(super) at: u64,
    /// Så mycket av det som kommer ska kastas.
    skip: u64,
    pub(super) jump: Option<u64>,
    /// Filens längd, när det går att läsa var som helst i den.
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

    /// Går förbi så många bytes, även sådana som inte har kommit.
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

    /// Fortsätter på en annan plats i filen.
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

/// Letar efter en tid i en fil där varje ram säger sin egen. Tiden är i prov.
struct Search {
    goal: u64,
    /// Här är det säkert tidigare än målet, och här är det senare.
    low: (u64, u64),
    high: (u64, Option<u64>),
    /// Där det senaste provet började, och så nära målet duger.
    from: u64,
    near: u64,
    left: u32,
    settled: bool,
}

impl Search {
    /// Var det första provet tas.
    fn new(goal: u64, low: (u64, u64), high: (u64, Option<u64>), near: u64) -> (Self, u64) {
        let mut search = Self { goal, low, high, from: low.0, near, left: TRIES, settled: false };
        let first = search.guess();
        (search, first)
    }

    fn guess(&mut self) -> u64 {
        let span = self.high.0.saturating_sub(self.low.0);
        let whole = self.high.1.map(|time| time.saturating_sub(self.low.1)).filter(|t| *t > 0);
        let part = whole.map_or(0.5, |whole| ((self.goal - self.low.1) as f64 / whole as f64).min(1.0));
        // Hälften i varannan gång, om filen är ojämn.
        let part = if self.left % 4 == 1 { 0.5 } else { part };
        self.from = self.low.0 + ((span as f64 * part) as u64).saturating_sub(BACK);
        self.settled = self.from == self.low.0;
        self.left -= 1;
        self.from
    }

    /// Från byte `at` räknas tiden från `time`. Nästa plats att prova, eller
    /// inget när det går att spela härifrån.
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

    /// Det fanns inget mer efter det senaste provet.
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

/// Prov till 90 kHz, avrundat nedåt.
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
        // Ramar på 1000 prov med olika storlek: först små, sedan stora.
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
