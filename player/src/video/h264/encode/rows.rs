//! Vem som gör vad. En bild är fyra slags arbete för varje rad av
//! makroblock, och trådarna tar det som går att göra:
//!
//! - välja hur blocken kodas, två block efter raden ovanför,
//! - skriva det med CABAC, rad efter rad,
//! - jämna ut kanterna, när raden under är vald, eftersom den förutsägs ur
//!   punkterna som de var,
//! - räkna ut proven mitt emellan, som nästa bild letar bland.
//!
//! Resultatet är detsamma hur många trådarna än är.
use super::code::RING;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Condvar, Mutex};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Work {
    Choose(usize),
    Write(usize),
    Smooth(usize),
    Between(usize),
}

#[derive(Default)]
struct State {
    /// Rader som är valda, och nästa att börja välja.
    chosen: Vec<bool>,
    next: usize,
    written: usize,
    writing: bool,
    smoothed: usize,
    smoothing: bool,
    /// Rader mitt emellan som är påbörjade.
    between: usize,
}

pub struct Board {
    rows: usize,
    state: Mutex<State>,
    more: Condvar,
    /// Så många block är valda i varje rad.
    progress: Vec<AtomicUsize>,
}

impl Board {
    /// Med `whole` ska bilden bli färdig, så att andra kan förutsägas från den.
    pub fn new(rows: usize, whole: bool) -> Self {
        let done = if whole { 0 } else { rows };
        let state = State { chosen: vec![false; rows], smoothed: done, between: done, ..State::default() };
        Self { rows, state: Mutex::new(state), more: Condvar::new(), progress: (0..rows).map(|_| AtomicUsize::new(0)).collect() }
    }

    /// Nästa arbete, eller inget när allt är gjort eller påbörjat.
    pub fn next(&self) -> Option<Work> {
        let mut s = self.state.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if !s.writing && s.written < self.rows && s.chosen[s.written] {
                s.writing = true;
                return Some(Work::Write(s.written));
            }
            let row = s.smoothed;
            // Filtret behöver blockens slutliga QP, som skrivningen vet.
            if !s.smoothing && row < self.rows && row < s.written && (row + 1 == self.rows || s.chosen[row + 1]) {
                s.smoothing = true;
                return Some(Work::Smooth(row));
            }
            if s.between < s.smoothed {
                s.between += 1;
                return Some(Work::Between(s.between - 1));
            }
            if s.next < self.rows && s.next < s.written + RING {
                s.next += 1;
                return Some(Work::Choose(s.next - 1));
            }
            if s.between == self.rows && s.written + usize::from(s.writing) == self.rows {
                return None;
            }
            s = self.more.wait(s).unwrap_or_else(|e| e.into_inner());
        }
    }

    pub fn done(&self, work: Work) {
        let mut s = self.state.lock().unwrap_or_else(|e| e.into_inner());
        match work {
            Work::Choose(row) => s.chosen[row] = true,
            Work::Write(_) => (s.written, s.writing) = (s.written + 1, false),
            Work::Smooth(_) => (s.smoothed, s.smoothing) = (s.smoothed + 1, false),
            Work::Between(_) => return,
        }
        drop(s);
        self.more.notify_all();
    }

    pub fn advance(&self, row: usize, count: usize) {
        self.progress[row].store(count, Ordering::Release);
    }

    /// Väntar tills raden har så många block valda. Det är alltid strax.
    pub fn wait(&self, row: usize, count: usize) {
        let mut spins = 0;
        while self.progress[row].load(Ordering::Acquire) < count {
            spins += 1;
            if spins < 200 { std::hint::spin_loop() } else { std::thread::yield_now() }
        }
    }
}
