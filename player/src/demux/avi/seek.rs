//! Hopp i filen, se `MkvDemuxer` för hur anroparen gör sin del.
use super::{AviDemuxer, Mode, Stream};
use crate::demux::Codec;
use std::cmp::Reverse;

/// Ljudet får ligga så här långt före bilden det hör till. Längre bort är filen
/// inte varvad, och då läses strömmarna var för sig, se `apart`.
pub const APART: u64 = 16 << 20;
/// Så mycket får saknas i registret utan att filen läses för det.
const NEAR: u64 = 90_000;

impl AviDemuxer {
    /// Strömmen som hoppen rättar sig efter: helst bilden.
    pub(super) fn main(&self) -> Option<usize> {
        let sound = || self.tracks.iter().position(|t| t.audio.is_some());
        self.streams.iter().position(|s| s.video).or_else(sound)
    }

    /// Det längsta av bild och ljud, för vilket som helst kan ta slut sist. Ljud i ett okänt
    /// format hörs aldrig, så det räknas inte.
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
        // En ström i taget, för varje del av registret fortsätter den förra.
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
        // Räcker det inte till målet får resten läsas.
        let end = stream.time(stream.index.end());
        // Ljudet kan vara längre, men det är bildens register som avgör.
        let whole = if stream.length > 0 { Some(stream.time(stream.length)) } else { self.duration };
        if goal >= end && whole.is_none_or(|d| d > end + NEAR) { self.scan(goal) } else { self.land(goal) }
    }

    /// Registret pekar fel. Då byggs det om av det som ligger i filen.
    pub(super) fn distrust(&mut self, goal: u64) {
        self.places.clear();
        self.clear_index();
        if let Some(back) = self.back.take() {
            return self.back(back);
        }
        self.wrong += 1;
        if self.wrong > 3 {
            // Filen ändras under oss: spela det som kommer.
            return self.mode = Mode::Play;
        }
        self.scan(goal);
    }

    /// Läser vidare från där registret tar slut: vid den sista biten som står i det.
    fn scan(&mut self, goal: u64) {
        let known = self.streams.iter().any(|s| !s.index.is_empty());
        let from = self.covered - u64::from(known);
        self.streams.iter_mut().for_each(|s| s.count = s.index.count_at(from));
        self.jump_to(from, Mode::Scan { goal });
    }

    /// Går till den sista nyckelbilden före målet, eller lite före för ljudets skull.
    pub(super) fn land(&mut self, goal: u64) {
        let Some(main) = self.main() else { return };
        if let Some((stream, at)) = self.unread() {
            return self.jump_to(at, Mode::Text { goal, stream });
        }
        self.streams.iter_mut().for_each(|s| s.order.reset());
        let Some((key, count)) = self.streams[main].index.key(self.streams[main].at(goal)) else {
            // Ingen nyckelbild alls: från början.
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

    /// Slut på data. Under ett hopp är det också ett svar.
    pub(super) fn end_reached(&mut self) {
        if self.duration.is_none() && matches!(self.mode, Mode::Play | Mode::Scan { .. }) {
            // Huvudet sa inget, för att inspelningen bröts. Nu vet vi.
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
