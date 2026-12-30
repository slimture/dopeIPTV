//! Who does what. A picture is four kinds of work for each row of
//! macroblocks, and the threads take whatever can be done:
//!
//! - choose how the blocks are encoded, two blocks behind the row above,
//! - write it with CABAC, row after row,
//! - smooth the edges, when the row below is chosen, since it is predicted from
//!   the pixels as they were,
//! - compute the samples in between, which the next picture searches among.
//!
//! The result is the same no matter how many threads there are.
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
    /// Rows that are chosen, and the next to start choosing.
    chosen: Vec<bool>,
    next: usize,
    written: usize,
    writing: bool,
    smoothed: usize,
    smoothing: bool,
    /// Rows in between that are started.
    between: usize,
}

pub struct Board {
    rows: usize,
    state: Mutex<State>,
    more: Condvar,
    /// This many blocks are chosen in each row.
    progress: Vec<AtomicUsize>,
}

impl Board {
    /// With `whole` the picture is to be finished, so that others can be predicted from it.
    pub fn new(rows: usize, whole: bool) -> Self {
        let done = if whole { 0 } else { rows };
        let state = State { chosen: vec![false; rows], smoothed: done, between: done, ..State::default() };
        Self { rows, state: Mutex::new(state), more: Condvar::new(), progress: (0..rows).map(|_| AtomicUsize::new(0)).collect() }
    }

    /// The next work, or nothing when everything is done or started.
    pub fn next(&self) -> Option<Work> {
        let mut s = self.state.lock().unwrap_or_else(|e| e.into_inner());
        loop {
            if !s.writing && s.written < self.rows && s.chosen[s.written] {
                s.writing = true;
                return Some(Work::Write(s.written));
            }
            let row = s.smoothed;
            // The filter needs the blocks' final QP, which the writing knows.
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

    /// Waits until the row has this many blocks chosen. It is always soon.
    pub fn wait(&self, row: usize, count: usize) {
        let mut spins = 0;
        while self.progress[row].load(Ordering::Acquire) < count {
            spins += 1;
            if spins < 200 { std::hint::spin_loop() } else { std::thread::yield_now() }
        }
    }
}
