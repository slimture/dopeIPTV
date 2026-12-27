//! En TS-fil som fortfarande skrivs, till exempel en inspelning som pågår. Läsaren når
//! slutet långt före tittaren, så det är inte säkert att det är slut då.
use super::{Source, State};
use crate::demux::{Demuxer, auto::Auto};
use std::io::{Read, Seek, SeekFrom};
use std::time::{Duration, Instant};

/// Så ofta ses det efter hur stor filen är.
const LOOK: Duration = Duration::from_secs(2);
/// När så här mycket är kvar att spela måste det vara klart om filen är slut. Det ska
/// räcka för att avkoda det sista.
const LEFT: f64 = 2.0;
/// Har filen vuxit får den stå still så här länge innan den är slut.
const PATIENCE: Duration = Duration::from_secs(4);
/// Så länge väntar ett kort klipp på att börja spelas.
const BEGIN: Duration = Duration::from_secs(1);
/// Så ofta provas det om det har kommit mer.
const NAP: Duration = Duration::from_millis(100);
const PAUSED: Duration = Duration::from_secs(1);
/// Så mycket av slutet läses för att få veta hur lång den är nu, och mer om det inte räcker.
const TAILS: [u64; 3] = [256 << 10, 1 << 20, 4 << 20];

/// Över nätet ställs den första frågan när så här mycket är kvar att spela: så sent som
/// möjligt, för då hinner mest komma till, men utan att bilden behöver vänta på svaret.
const FIRST: f64 = 5.0;
/// Har den vuxit frågas det från så här långt före slutet, och aldrig tätare än `LOOK`.
const AGAIN: f64 = 10.0;
/// Så många nej i rad får en fil som har vuxit.
const REFUSALS: usize = 3;

/// Vad som ska göras när en fil över nätet är läst till slutet.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Turn {
    Wait,
    Ask,
    Over,
}

pub(super) struct Growth {
    size: u64,
    looked: Instant,
    /// När filen senast var större än förut.
    grew: Option<Instant>,
    /// Allt som finns är läst, sedan dess.
    rests: Option<Instant>,
    /// När servern senast fick frågan, och hur många nej i rad det har blivit.
    asked: Option<Instant>,
    refused: usize,
}

impl Growth {
    pub fn new(size: Option<u64>) -> Self {
        Self { size: size.unwrap_or(0), looked: Instant::now(), grew: None, rests: None, asked: None, refused: 0 }
    }

    /// Är det dags att se efter hur stor filen är?
    pub fn is_due(&self) -> bool {
        self.looked.elapsed() >= LOOK
    }

    /// Har filen vuxit får läsaren veta det, och hur lång den är nu.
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
        let _ = file.seek(SeekFrom::Start(at)); // Går det inte sägs det vid nästa läsning.
    }

    /// Är det slut på riktigt, om det inte finns mer att läsa nu?
    pub fn is_over(&self, state: &State, now: Instant) -> bool {
        // Den som spelar in väntar på slutet, och musiken på att skarva nästa låt.
        if state.tap.is_some() || state.has_next() && !state.has_video {
            return true;
        }
        match state.here(now).map(|here| here / state.rate()) {
            Some(left) => left <= LEFT && self.grew.is_none_or(|grew| now.saturating_duration_since(grew) > PATIENCE),
            None => self.rests.is_some_and(|since| now.saturating_duration_since(since) > BEGIN),
        }
    }

    /// Så stor är filen enligt servern.
    pub fn sized(&mut self, size: Option<u64>) {
        if let Some(size) = size.filter(|size| *size > self.size) {
            if self.size > 0 {
                self.grew = Some(Instant::now());
            }
            self.size = size;
        }
    }

    /// Ska servern få frågan om det finns mer?
    pub fn turn(&self, state: &State, now: Instant) -> Turn {
        let left = state.here(now).map(|here| here / state.rate());
        let enough = if self.grew.is_some() { self.refused >= REFUSALS && left.is_none_or(|left| left <= LEFT) } else { self.refused > 0 };
        if enough || state.tap.is_some() || state.has_next() && !state.has_video {
            return Turn::Over;
        }
        let near = match left {
            _ if state.paused && state.origin.is_some() => false,
            Some(left) => left <= if self.grew.is_some() { AGAIN } else { FIRST },
            None => self.rests.is_some_and(|since| now.saturating_duration_since(since) > BEGIN),
        };
        let rested = self.asked.is_none_or(|asked| now.saturating_duration_since(asked) >= LOOK);
        if near && rested { Turn::Ask } else { Turn::Wait }
    }

    pub fn has_grown(&self) -> bool {
        self.grew.is_some()
    }

    /// Servern har svarat.
    pub fn answered(&mut self, more: bool) {
        self.asked = Some(Instant::now());
        self.refused = if more { 0 } else { self.refused + 1 };
    }

    /// Det fanns inget mer att läsa.
    pub fn rest(&mut self) {
        self.rests.get_or_insert_with(Instant::now);
    }

    /// Det kom data. Var det slut nyss har filen vuxit.
    pub fn came(&mut self) {
        if self.rests.take().is_some() {
            self.grew = Some(Instant::now());
        }
    }

    /// Någon har spolat.
    pub fn restart(&mut self) {
        (self.rests, self.refused) = (None, 0);
    }

    /// Så länge dröjer det tills det är värt att prova igen.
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
        let mut growth = Growth::new(Some(1000));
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
        // Inget har visats än: ett kort klipp får en stund på sig.
        let blank = State::default();
        growth.rest();
        assert!(!growth.is_over(&blank, start) && growth.is_over(&blank, start + 2 * BEGIN));
    }
}
