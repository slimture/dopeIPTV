//! A file that is still being written, for example a recording in progress. The reader reaches the
//! end long before the viewer, so it is not certain that it is over then.
use super::{Source, State};
use crate::demux::{Demuxer, auto::Auto};
use std::io::{Read, Seek, SeekFrom};
use std::time::{Duration, Instant};

/// How often the size of the file is checked.
const LOOK: Duration = Duration::from_secs(2);
/// When this much is left to play it must be settled whether the file is over. It must be enough to
/// decode the last of it.
const LEFT: f64 = 2.0;
/// If the file has grown it may stand still this long before it is over.
const PATIENCE: Duration = Duration::from_secs(4);
/// How long a short clip waits to start playing.
const BEGIN: Duration = Duration::from_secs(1);
/// How often it is checked whether more has arrived.
const NAP: Duration = Duration::from_millis(100);
const PAUSED: Duration = Duration::from_secs(1);
/// How much of the end is read to learn how long it is now, and more if that is not enough.
const TAILS: [u64; 3] = [256 << 10, 1 << 20, 4 << 20];

/// Over the network the first question is asked when this much is left to play: as late as possible,
/// because then the most has time to be added, but without the picture having to wait for the answer.
const FIRST: f64 = 5.0;
/// If it has grown the question is asked from this long before the end, and never more often than
/// `LOOK`.
const AGAIN: f64 = 10.0;
/// How many refusals in a row a file that has grown gets.
const REFUSALS: usize = 3;

/// What to do when a file over the network has been read to the end.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Turn {
    Wait,
    /// `last`: if the server says no it is over now.
    Ask { last: bool },
    Over,
}

pub(super) struct Growth {
    size: u64,
    looked: Instant,
    /// It had been finished for a long time when it was opened.
    settled: bool,
    /// When the file was last larger than before.
    grew: Option<Instant>,
    /// Everything there is has been read, since then.
    rests: Option<Instant>,
    /// When the server was last asked, and how many refusals in a row there have been.
    asked: Option<Instant>,
    refused: usize,
}

impl Growth {
    pub fn new(size: Option<u64>, settled: bool) -> Self {
        Self { size: size.unwrap_or(0), looked: Instant::now(), settled, grew: None, rests: None, asked: None, refused: 0 }
    }

    /// Is it time to check how large the file is?
    pub fn is_due(&self) -> bool {
        self.looked.elapsed() >= LOOK
    }

    /// If the file has grown the reader is told, and how long it is now.
    pub fn look(&mut self, input: &mut Source, demuxer: &mut Auto, length: &mut Option<u64>) {
        self.looked = Instant::now();
        let Source::File(file) = input else { return };
        if !demuxer.may_grow() {
            return;
        }
        let Ok(at) = file.stream_position() else { return };
        if let Some(size) = file.seek(SeekFrom::End(0)).ok().filter(|size| *size > self.size) {
            (self.size, self.grew, *length) = (size, Some(Instant::now()), Some(size));
            TAILS.iter().any(|most| {
                let mut tail = Vec::new();
                let from = size.saturating_sub(*most);
                let read = file.seek(SeekFrom::Start(from)).and_then(|_| file.by_ref().take(size - from).read_to_end(&mut tail));
                read.is_ok() && demuxer.grown(size, &tail) || from == 0
            });
        }
        let _ = file.seek(SeekFrom::Start(at)); // If it does not work that is reported at the next read.
    }

    /// Is it really over, if there is nothing more to read now?
    pub fn is_over(&self, state: &State, now: Instant) -> bool {
        // The music is waiting to splice the next song.
        if state.has_next() && !state.has_video {
            return true;
        }
        // Whoever records waits for the end, so a finished film should not wait for the viewer.
        let rested = self.rests.is_some_and(|since| now.saturating_duration_since(since) > PATIENCE);
        if state.tap.is_some() && self.grew.is_none() && (self.settled || rested) {
            return true;
        }
        match state.here(now).map(|here| here / state.rate()) {
            Some(left) => left <= LEFT && self.grew.is_none_or(|grew| now.saturating_duration_since(grew) > PATIENCE),
            None => self.rests.is_some_and(|since| now.saturating_duration_since(since) > BEGIN),
        }
    }

    /// This is how large the file is according to the server. Only when it has answered do we know
    /// whether someone just wrote to it.
    pub fn sized(&mut self, size: Option<u64>, fresh: bool) {
        if let Some(size) = size.filter(|size| *size > self.size) {
            if self.size > 0 {
                self.grew = Some(Instant::now());
            } else {
                self.settled = !fresh;
            }
            self.size = size;
        }
    }

    /// Should the server be asked whether there is more?
    pub fn turn(&self, state: &State, now: Instant) -> Turn {
        let left = state.here(now).map(|here| here / state.rate());
        let ends = left.is_none_or(|left| left <= LEFT);
        let since = self.asked.map(|asked| now.saturating_duration_since(asked));
        // After a pause the old answer says nothing.
        let refused = self.refused > 0 && since.is_none_or(|since| since <= 2 * LOOK);
        let enough = if self.grew.is_some() { self.refused >= REFUSALS } else { refused };
        if enough && ends || state.has_next() && !state.has_video {
            return Turn::Over;
        }
        let rested = since.is_none_or(|since| since >= LOOK);
        // Whoever records waits for the end, so then the question is asked at once, twice.
        if state.tap.is_some() && self.grew.is_none() {
            return match self.refused {
                _ if self.settled => Turn::Over,
                0 | 1 if rested => Turn::Ask { last: self.refused == 1 },
                0 | 1 => Turn::Wait,
                _ => Turn::Over,
            };
        }
        let near = match left {
            _ if state.paused && state.origin.is_some() => false,
            // Nobody has written to it for a long time, so one refusal is enough.
            _ if self.settled && self.grew.is_none() && refused => false,
            Some(left) => left <= if self.grew.is_some() { AGAIN } else { FIRST },
            None => self.rests.is_some_and(|since| now.saturating_duration_since(since) > BEGIN),
        };
        if near && rested { Turn::Ask { last: ends && self.grew.is_none() } } else { Turn::Wait }
    }

    /// The server has answered.
    pub fn answered(&mut self, more: bool) {
        self.asked = Some(Instant::now());
        self.refused = if more { 0 } else { self.refused + 1 };
    }

    /// There was nothing more to read.
    pub fn rest(&mut self) {
        self.rests.get_or_insert_with(Instant::now);
    }

    /// Data arrived. If it was over just now, the file has grown.
    pub fn came(&mut self) {
        if self.rests.take().is_some() {
            self.grew = Some(Instant::now());
        }
    }

    /// Someone has seeked.
    pub fn restart(&mut self) {
        (self.rests, self.refused) = (None, 0);
    }

    /// How long it is until it is worth trying again.
    pub fn nap(&self, state: &State) -> Option<Duration> {
        self.rests.map(|_| if state.paused && state.origin.is_some() { PAUSED } else { NAP })
    }
}

#[cfg(test)]
mod tests {
    use super::super::SECOND;
    use super::*;

    #[test]
    fn slutet_vantar_bara_pa_en_fil_som_har_vuxit() {
        let start = Instant::now();
        let mut growth = Growth::new(Some(1000), false);
        let left = |seconds: i64| {
            let mut s = State { has_video: true, ..State::default() };
            s.fronts[0] = Some(seconds * SECOND);
            s.set_time(0, start);
            s
        };
        assert!(!growth.is_over(&left(8), start) && growth.is_over(&left(1), start));
        growth.grew = Some(start);
        assert!(!growth.is_over(&left(1), start));
        let mut later = left(1);
        later.set_time(0, start + 2 * PATIENCE);
        assert!(growth.is_over(&later, start + 2 * PATIENCE));
        // Nothing has been shown yet: a short clip gets a little time.
        let blank = State::default();
        growth.rest();
        assert!(!growth.is_over(&blank, start) && growth.is_over(&blank, start + 2 * BEGIN));
    }
}
