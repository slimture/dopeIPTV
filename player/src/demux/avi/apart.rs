//! Filer som inte är varvade: ljudet ligger långt från bilden det hör till.
//!
//! Då läses några sekunder av en ström i taget, med ett hopp mellan varje, så
//! att allt kommer i tid. Det kräver ett register och en källa som går att
//! hoppa i. Saknas något av det spelas filen som den ligger.
use super::index::Index;
use super::seek::APART;
use super::{AviDemuxer, Mode};

/// Skiljer det så här mycket i tid är filen inte varvad.
const FAR: u64 = 4 * 90_000;
/// Så långt förbi de andra läses en ström i taget.
const WINDOW: u64 = 4 * 90_000;
/// Hellre läsa förbi så här lite än att hoppa.
const SMALL: u64 = 256 << 10;

/// Där uppspelningen var när registret behövdes.
pub struct Back {
    position: u64,
    covered: u64,
    places: Vec<(usize, u64)>,
    streams: Vec<(u64, Index)>,
}

impl AviDemuxer {
    fn is_played(&self, n: usize) -> bool {
        Some(n) == self.main() || self.tracks[n].audio.is_some()
    }

    fn played(&self) -> Vec<usize> {
        (0..self.streams.len()).filter(|&n| self.is_played(n)).collect()
    }

    /// Ligger någon ström långt efter en annan, fast den inte är slut?
    pub(super) fn drifts(&self) -> bool {
        let time = |n: usize| self.streams[n].time(self.streams[n].count);
        let goes_on = |n: usize| self.streams[n].length == 0 || self.streams[n].count < self.streams[n].length;
        let Some(main) = self.main().filter(|_| self.can_jump) else { return false };
        self.played().into_iter().any(|n| time(n) + FAR < time(main) && goes_on(n) || time(main) + FAR < time(n) && goes_on(main))
    }

    /// Hämtar det som ligger efter, om registret vet var det finns.
    pub(super) fn catch_up(&mut self) {
        if self.indexed {
            if self.is_apart() {
                self.run(false);
            }
            return;
        }
        self.indexed = true;
        let streams = self.streams.iter_mut().map(|s| (s.count, std::mem::take(&mut s.index))).collect();
        self.back = Some(Back { position: self.position, covered: self.covered, places: self.places.clone(), streams });
        self.fetch_index(0);
    }

    /// Någon spolar innan registret har kommit: som om det aldrig behövdes.
    pub(super) fn forget(&mut self) {
        if let Some(back) = self.back.take() {
            (self.covered, self.places, self.indexed) = (back.covered, back.places, false);
            self.streams.iter_mut().zip(back.streams).for_each(|(s, b)| (s.count, s.index) = b);
        }
    }

    /// Registret är hämtat, eller fanns inte.
    pub(super) fn back(&mut self, back: Back) {
        let main = self.main().unwrap_or(0);
        // Säger registret något annat än det vi har läst går det inte att lita på.
        let fits = self.streams[main].index.key(u64::MAX).is_some() && self.streams[main].index.count_at(back.position) == back.streams[main].0;
        if !fits {
            self.places.clear();
            self.covered = back.covered;
        }
        for (stream, (count, index)) in self.streams.iter_mut().zip(back.streams) {
            stream.count = count;
            if !fits {
                stream.index = index;
            }
        }
        self.jump_to(back.position, Mode::Play);
        if fits && self.is_apart() {
            self.run(true);
        }
    }

    /// Strömmar som har mer kvar i registret, och hur långt de har kommit.
    fn left(&self) -> Vec<(u64, usize)> {
        let left = self.played().into_iter().filter(|&n| self.streams[n].count < self.streams[n].index.end());
        left.map(|n| (self.streams[n].time(self.streams[n].count), n)).collect()
    }

    /// Ligger de långt från varandra? En ström som är slut räknas inte.
    fn is_apart(&self) -> bool {
        let left = self.left();
        left.iter().max().zip(left.iter().min()).is_some_and(|(last, first)| last.0 - first.0 > FAR)
    }

    /// Ligger ljudet vid `time` långt från bilden på platsen `at`?
    pub(super) fn is_apart_at(&self, main: usize, at: u64, time: u64) -> bool {
        self.can_jump && self.played().into_iter().filter(|&n| n != main).any(|n| {
            let s = &self.streams[n];
            let (here, wanted) = (s.index.count_at(at), s.at(time).min(s.index.end()));
            let before = s.index.key(wanted).map_or(0, |k| at.saturating_sub(k.0));
            s.time(here).abs_diff(s.time(wanted)) > FAR || before > APART
        })
    }

    /// Läser vidare i den ström som har kommit kortast.
    pub(super) fn run(&mut self, jump: bool) {
        let mut left = self.left();
        left.sort();
        let Some(&(_, n)) = left.first() else {
            // Allt i registret är läst. Finns det mer efter det spelas det som vanligt.
            let last = self.covered.saturating_sub(1);
            for stream in &mut self.streams {
                stream.gate = stream.index.end();
                stream.count = stream.index.count_at(last);
            }
            return self.go(last, Mode::Play, jump);
        };
        let stream = &self.streams[n];
        let until = left.get(1).map(|o| o.0).map_or(u64::MAX, |t| stream.at(t + WINDOW).max(stream.count + 1));
        let end = stream.index.place(until).unwrap_or(stream.index.last() + 1);
        let from = stream.index.place(stream.count).unwrap_or(end);
        self.go(from, Mode::Run { stream: n, end, fresh: true }, jump);
    }

    fn go(&mut self, at: u64, mode: Mode, jump: bool) {
        if jump || at < self.position || at - self.position > SMALL {
            return self.jump_to(at, mode);
        }
        (self.skip, self.searching, self.mode) = (at - self.position, false, mode);
    }

    /// Där slutar det som skulle läsas av strömmen.
    pub(super) fn run_over(&mut self, n: usize, end: u64) {
        self.streams[n].count = self.streams[n].index.count_at(end);
        self.run(false);
    }

    /// Filen är kortare än registret säger.
    pub(super) fn run_cut(&mut self, n: usize) {
        self.streams[n].count = self.streams[n].index.end();
        self.run(true);
    }
}
