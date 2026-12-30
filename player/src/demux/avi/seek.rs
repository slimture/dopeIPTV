//! Seeking in the file, see `MkvDemuxer` for how the caller does its part.
use super::{AviDemuxer, Mode, Stream};
use crate::demux::Codec;
use std::cmp::Reverse;

/// The audio may be this far before the picture it belongs to. Further away the file is not
/// interleaved, and then the streams are read separately, see `apart`.
pub const APART: u64 = 16 << 20;
/// This much may be missing from the index without the file being read because of it.
const NEAR: u64 = 90_000;

impl AviDemuxer {
    /// The stream that seeking goes by: preferably the picture.
    pub(super) fn main(&self) -> Option<usize> {
        let sound = || self.tracks.iter().position(|t| t.audio.is_some());
        self.streams.iter().position(|s| s.video).or_else(sound)
    }

    /// The longest of picture and audio, because either can end last. Audio in an unknown format is never
    /// heard, so it does not count.
    pub(super) fn longest(&self, end: impl Fn(&Stream) -> u64) -> Option<u64> {
        self.streams.iter().zip(&self.tracks).filter(|(s, t)| s.video || t.audio.is_some() && !matches!(t.codec, Codec::Unknown(_))).map(|(s, _)| end(s)).max()
    }

    pub(super) fn jump_to(&mut self, at: u64, mode: Mode) {
        self.buffer.clear();
        (self.start, self.position, self.skip, self.searching) = (0, at, 0, false);
        (self.mode, self.jump) = (mode, Some(at));
    }

    pub(super) fn go_to(&mut self, goal: u64) {
        let Some(main) = self.main() else { return };
        if self.streams[main].time(self.streams[main].index.end()) > goal {
            return self.land(goal);
        }
        if self.indexed {
            return self.scan(goal);
        }
        self.indexed = true;
        self.fetch_index(goal);
    }

    pub(super) fn fetch_index(&mut self, goal: u64) {
        if self.places.is_empty() {
            return self.jump_to(self.movi_end, Mode::Index { goal });
        }
        self.clear_index();
        // One stream at a time, because each part of the index continues the previous one.
        self.places.sort_by_key(|p| Reverse(*p));
        self.next_index(goal);
    }

    pub(super) fn next_index(&mut self, goal: u64) {
        if let Some(place) = self.places.last() {
            return self.jump_to(place.1, Mode::Index { goal });
        }
        if let Some(back) = self.back.take() {
            return self.back(back);
        }
        let Some(stream) = self.main().map(|m| &self.streams[m]) else { return };
        if stream.index.key(u64::MAX).is_none() {
            return self.distrust(goal);
        }
        // If it does not reach the target the rest has to be read.
        let end = stream.time(stream.index.end());
        // The audio can be longer, but it is the index of the picture that decides.
        let whole = if stream.length > 0 { Some(stream.time(stream.length)) } else { self.duration };
        if goal >= end && whole.is_none_or(|d| d > end + NEAR) { self.scan(goal) } else { self.land(goal) }
    }

    /// The index points wrong. Then it is rebuilt from what is in the file.
    pub(super) fn distrust(&mut self, goal: u64) {
        self.places.clear();
        self.clear_index();
        if let Some(back) = self.back.take() {
            return self.back(back);
        }
        self.wrong += 1;
        if self.wrong > 3 {
            // The file is changing under us: play what comes.
            return self.mode = Mode::Play;
        }
        self.scan(goal);
    }

    /// Reads on from where the index ends: at the last chunk listed in it.
    fn scan(&mut self, goal: u64) {
        let known = self.streams.iter().any(|s| !s.index.is_empty());
        let from = self.covered - u64::from(known);
        self.streams.iter_mut().for_each(|s| s.count = s.index.count_at(from));
        self.jump_to(from, Mode::Scan { goal });
    }

    /// Goes to the last key frame before the target, or a little earlier for the sake of the audio.
    pub(super) fn land(&mut self, goal: u64) {
        let Some(main) = self.main() else { return };
        if let Some((stream, at)) = self.unread() {
            return self.jump_to(at, Mode::Text { goal, stream });
        }
        self.streams.iter_mut().for_each(|s| s.order.reset());
        let Some((key, count)) = self.streams[main].index.key(self.streams[main].at(goal)) else {
            // No key frame at all: from the beginning.
            let first = self.movi.map_or(0, |m| m + 4);
            self.streams.iter_mut().for_each(|s| (s.count, s.gate, s.lost) = (0, 0, true));
            self.streams.iter_mut().filter_map(|s| s.texts.as_mut()).for_each(|t| t.seek(0));
            return self.jump_to(first, Mode::Play);
        };
        let time = self.streams[main].time(count);
        self.streams.iter_mut().filter_map(|s| s.texts.as_mut()).for_each(|t| t.seek(time));
        if self.is_apart_at(main, key, time) {
            for (n, stream) in self.streams.iter_mut().enumerate() {
                let first = if n == main { Some(count) } else { stream.index.key(stream.at(time)).map(|k| k.1) };
                (stream.count, stream.gate, stream.lost) = (first.unwrap_or(0), 0, true);
            }
            return self.run(true);
        }
        let mut from = key;
        for (n, stream) in self.streams.iter_mut().enumerate() {
            let (at, gate) = if n == main { (key, count) } else { stream.index.key(stream.at(time)).unwrap_or((key, 0)) };
            if at < from && key - at <= APART {
                from = at;
            }
            stream.gate = gate;
        }
        for stream in &mut self.streams {
            stream.count = stream.index.count_at(from);
            stream.lost = true;
        }
        self.jump_to(from, Mode::Land { goal });
    }

    /// End of data. During a seek that is also an answer.
    pub(super) fn end_reached(&mut self) {
        if self.duration.is_none() && matches!(self.mode, Mode::Play | Mode::Scan { .. }) {
            // The header said nothing, because the recording was interrupted. Now we know.
            self.duration = self.longest(|s| s.time(s.count));
        }
        match self.mode {
            Mode::Play => {}
            Mode::Index { goal } if self.places.is_empty() => self.distrust(goal),
            Mode::Index { goal } => {
                self.places.pop();
                self.next_index(goal);
            }
            Mode::Land { goal } => self.distrust(goal),
            Mode::Text { goal, .. } => self.land(goal),
            Mode::Run { stream, .. } => self.run_cut(stream),
            Mode::Scan { goal } => self.land(goal),
        }
    }
}
