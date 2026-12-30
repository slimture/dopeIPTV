//! Finds, in a file with only audio frames such as MP3, how long it is and where a time is. The
//! frames do not state their time, so it is counted from the start where possible.

/// The position of a frame is saved this often.
const STEP: u64 = 64;
/// This many frames are decoded before the target: in MP3 a part of a frame is stored in the previous
/// ones.
const ROLL: u64 = 10;
/// The MP3 decoder's own delay, in samples.
const DECODER: u64 = 529;

/// The encoder's notes in the first frame.
#[derive(Default)]
struct Notes {
    frames: Option<u64>,
    /// Where each hundredth of the time is, in 256ths of the file.
    table: Option<[u8; 100]>,
    /// Samples at the start and the end that the encoder added.
    padding: Option<(u64, u64)>,
}

/// A frame that is not audio but the encoder's notes.
fn notes(d: &[u8]) -> Option<Notes> {
    let number = |at: usize| Some(u32::from_be_bytes(*d.get(at..)?.first_chunk()?).into());
    if d.get(36..).is_some_and(|d| d.starts_with(b"VBRI")) {
        return Some(Notes { frames: number(50), ..Notes::default() });
    }
    let (one, mono) = (d.get(1)? >> 3 & 3 == 3, d.get(3)? >> 6 == 3);
    let side = match (one, mono) {
        (true, false) => 32,
        (false, true) => 9,
        _ => 17,
    };
    let at = 4 + if d[1] & 1 == 0 { 2 } else { 0 } + side;
    let tag = d.get(at..).filter(|t| t.starts_with(b"Xing") || t.starts_with(b"Info"))?;
    let flags = *tag.get(7)?;
    let mut notes = Notes::default();
    let mut at = at + 8;
    if flags & 1 != 0 {
        notes.frames = number(at).filter(|n| *n > 0);
        at += 4;
    }
    if flags & 2 != 0 {
        at += 4;
    }
    if flags & 4 != 0 {
        notes.table = d.get(at..).and_then(|t| t.first_chunk().copied()).filter(|t| t.is_sorted());
        at += 100;
    }
    if flags & 8 != 0 {
        at += 4;
    }
    if let Some(&[a, b, c]) = d.get(at + 21..).and_then(|t| t.first_chunk()).filter(|t| **t != [0; 3]) {
        notes.padding = Some((u64::from(a) << 4 | u64::from(b >> 4), u64::from(b & 15) << 8 | u64::from(c)));
    }
    Some(notes)
}

pub struct Guide {
    /// Samples in each frame, and bytes on average when the frame states it exactly.
    per: u64,
    pace: f64,
    /// Where the audio starts and ends in the file.
    first: u64,
    pub end: u64,
    /// The position of every 64th frame, as far as the file has been read in one go.
    marks: Vec<u64>,
    frames: u64,
    read: u64,
    /// Are all frames the same size?
    even: bool,
    size: u64,
    notes: Notes,
    noted: bool,
}

impl Guide {
    pub fn new(per: u32, pace: f64, first: u64, end: u64) -> Self {
        Self { per: per.into(), pace, first, end, marks: Vec::new(), frames: 0, read: first, even: true, size: 0, notes: Notes::default(), noted: false }
    }

    /// Are these the encoder's notes? Then it is not audio.
    pub fn note(&mut self, at: u64, frame: &[u8]) -> bool {
        if self.frames > 0 || self.noted {
            return false;
        }
        self.noted = true;
        let Some(notes) = notes(frame) else { return false };
        self.notes = notes;
        self.first = at + frame.len() as u64;
        self.read = self.first;
        true
    }

    /// One more frame, where the previous one ended.
    pub fn count(&mut self, at: u64, size: u64) {
        if at < self.read {
            return;
        }
        if self.frames % STEP == 0 {
            self.marks.push(at);
        }
        if self.frames == 0 {
            self.size = size;
        }
        self.even &= size.abs_diff(self.size) <= 1;
        (self.frames, self.read) = (self.frames + 1, at + size);
    }

    /// Bytes per frame on average.
    fn average(&self) -> f64 {
        let whole = self.end.saturating_sub(self.first) as f64;
        match self.notes.frames {
            _ if self.even && self.pace > 0.0 => self.pace,
            Some(frames) => whole / frames as f64,
            None => (self.read - self.first) as f64 / self.frames.max(1) as f64,
        }
        .max(1.0)
    }

    fn total(&self) -> u64 {
        self.notes.frames.unwrap_or_else(|| (self.end.saturating_sub(self.first) as f64 / self.average()).round() as u64)
    }

    /// From and up to which sample out of the decoder it is music.
    pub fn heard(&self) -> (u64, u64) {
        match self.notes.padding {
            Some((start, end)) if self.notes.frames.is_some() => {
                let from = start + DECODER;
                (from, (from + self.total() * self.per).saturating_sub(start + end).max(from))
            }
            _ => (0, u64::MAX),
        }
    }

    pub fn length(&self) -> Option<u64> {
        let (from, to) = self.heard();
        (self.frames > 0).then(|| if to == u64::MAX { self.total() * self.per } else { to - from })
    }

    /// Where reading must start to reach a sample, and which frame is there. No number when it is not
    /// certain which one it is.
    pub fn place(&self, sample: u64) -> (u64, Option<u64>) {
        let frame = (sample / self.per).saturating_sub(ROLL);
        if let Some(&at) = self.marks.get((frame / STEP) as usize) {
            return (at, Some(frame / STEP * STEP));
        }
        let into = match self.table() {
            Some(table) => {
                let part = frame as f64 / self.total().max(1) as f64 * 100.0;
                let n = (part as usize).min(99);
                let edge = |n: usize| table.get(n).map_or(256.0, |v| f64::from(*v));
                (edge(n) + (edge(n + 1) - edge(n)) * (part - n as f64).min(1.0)) / 256.0 * self.end.saturating_sub(self.first) as f64
            }
            None => frame as f64 * self.average(),
        };
        // Better half a frame too early than in the middle of the one we wanted.
        let into = (into - self.average() / 2.0).max(0.0) as u64;
        ((self.first + into).min(self.end), None)
    }

    fn table(&self) -> Option<&[u8; 100]> {
        self.notes.table.as_ref().filter(|_| !self.even || self.pace <= 0.0)
    }

    /// Which frame is the one at `at`? Exact when all are the same size.
    pub fn frame_at(&self, at: u64) -> u64 {
        let into = at.saturating_sub(self.first) as f64;
        let Some(table) = self.table() else { return (into / self.average()).round() as u64 };
        let part = into / self.end.saturating_sub(self.first).max(1) as f64 * 256.0;
        let n = table.partition_point(|v| f64::from(*v) <= part).saturating_sub(1);
        let edge = |n: usize| table.get(n).map_or(256.0, |v| f64::from(*v));
        let inside = ((part - edge(n)) / (edge(n + 1) - edge(n)).max(1.0)).clamp(0.0, 1.0);
        ((n as f64 + inside) / 100.0 * self.total() as f64).round() as u64
    }
}
