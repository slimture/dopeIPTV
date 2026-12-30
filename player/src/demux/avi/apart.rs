//! Files that are not interleaved: the audio is stored far from the picture it belongs to.
//!
//! Then a few seconds of one stream at a time are read, with a jump between each, so that everything
//! arrives in time. This requires an index and a seekable source. If any of that is missing the file
//! is played the way it is stored.
use super::index::Index;
use super::seek::APART;
use super::{AviDemuxer, Mode};

/// If the times differ by this much the file is not interleaved.
const FAR: u64 = 4 * 90_000;
/// One stream at a time is read this far past the others.
const WINDOW: u64 = 4 * 90_000;
/// Better to read this little extra than to jump.
const SMALL: u64 = 256 << 10;

/// Where playback was when the index was needed.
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

    /// Is any stream far behind another, although it has not ended?
    pub(super) fn drifts(&self) -> bool {
        let time = |n: usize| self.streams[n].time(self.streams[n].count);
        let goes_on = |n: usize| self.streams[n].length == 0 || self.streams[n].count < self.streams[n].length;
        let Some(main) = self.main().filter(|_| self.can_jump) else { return false };
        self.played().into_iter().any(|n| time(n) + FAR < time(main) && goes_on(n) || time(main) + FAR < time(n) && goes_on(main))
    }

    /// Fetches what is behind, if the index knows where it is.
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

    /// Someone seeks before the index has arrived: as if it was never needed.
    pub(super) fn forget(&mut self) {
        if let Some(back) = self.back.take() {
            (self.covered, self.places, self.indexed) = (back.covered, back.places, false);
            self.streams.iter_mut().zip(back.streams).for_each(|(s, b)| (s.count, s.index) = b);
        }
    }

    /// The index has been fetched, or did not exist.
    pub(super) fn back(&mut self, back: Back) {
        let main = self.main().unwrap_or(0);
        // If the index says something other than what we have read it cannot be trusted.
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

    /// Streams that have more left in the index, and how far they have come.
    fn left(&self) -> Vec<(u64, usize)> {
        let left = self.played().into_iter().filter(|&n| self.streams[n].count < self.streams[n].index.end());
        left.map(|n| (self.streams[n].time(self.streams[n].count), n)).collect()
    }

    /// Are they far from each other? A stream that has ended does not count.
    fn is_apart(&self) -> bool {
        let left = self.left();
        left.iter().max().zip(left.iter().min()).is_some_and(|(last, first)| last.0 - first.0 > FAR)
    }

    /// Is the audio at `time` far from the picture at the position `at`?
    pub(super) fn is_apart_at(&self, main: usize, at: u64, time: u64) -> bool {
        self.can_jump && self.played().into_iter().filter(|&n| n != main).any(|n| {
            let s = &self.streams[n];
            let (here, wanted) = (s.index.count_at(at), s.at(time).min(s.index.end()));
            let before = s.index.key(wanted).map_or(0, |k| at.saturating_sub(k.0));
            s.time(here).abs_diff(s.time(wanted)) > FAR || before > APART
        })
    }

    /// Reads on in the stream that has come the shortest way.
    pub(super) fn run(&mut self, jump: bool) {
        let mut left = self.left();
        left.sort();
        let Some(&(_, n)) = left.first() else {
            // Everything in the index has been read. If there is more after it, that is played as usual.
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

    /// Here ends what was to be read of the stream.
    pub(super) fn run_over(&mut self, n: usize, end: u64) {
        self.streams[n].count = self.streams[n].index.count_at(end);
        self.run(false);
    }

    /// The file is shorter than the index says.
    pub(super) fn run_cut(&mut self, n: usize) {
        self.streams[n].count = self.streams[n].index.end();
        self.run(true);
    }
}
