//! Hittar i en fil med bara ljudramar, som MP3: hur lång den är, och var en tid
//! ligger. Ramarna säger inte sin tid, så den räknas från början där det går.

/// Så ofta sparas en rams plats.
const STEP: u64 = 64;
/// Så många ramar avkodas före målet: i MP3 ligger en del av en ram i de förra.
const ROLL: u64 = 10;
/// MP3-avkodarens egen fördröjning, i prov.
const DECODER: u64 = 529;

/// Kodarens anteckningar i den första ramen.
#[derive(Default)]
struct Notes {
    frames: Option<u64>,
    /// Var varje hundradel av tiden ligger, i 256-delar av filen.
    table: Option<[u8; 100]>,
    /// Prov i början och slutet som kodaren lade till.
    padding: Option<(u64, u64)>,
}

/// En ram som inte är ljud utan kodarens anteckningar.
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
    /// Prov i varje ram, och bytes i snitt när ramen säger det exakt.
    per: u64,
    pace: f64,
    /// Där ljudet börjar och slutar i filen.
    first: u64,
    pub end: u64,
    /// Var 64:e rams plats, så långt filen är läst i ett svep.
    marks: Vec<u64>,
    frames: u64,
    read: u64,
    /// Är alla ramar lika stora?
    even: bool,
    size: u64,
    notes: Notes,
    noted: bool,
}

impl Guide {
    pub fn new(per: u32, pace: f64, first: u64, end: u64) -> Self {
        Self { per: per.into(), pace, first, end, marks: Vec::new(), frames: 0, read: first, even: true, size: 0, notes: Notes::default(), noted: false }
    }

    /// Är det här kodarens anteckningar? Då är det inget ljud.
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

    /// En ram till, där den förra slutade.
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

    /// Bytes per ram i snitt.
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

    /// Från och till vilket prov ur avkodaren det är musik.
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

    /// Var läsningen ska börja för att nå ett prov, och vilken ram som ligger
    /// där. Inget nummer när det inte är säkert vilken det är.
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
        // Hellre en halv ram för tidigt än mitt i den vi ville ha.
        let into = (into - self.average() / 2.0).max(0.0) as u64;
        ((self.first + into).min(self.end), None)
    }

    fn table(&self) -> Option<&[u8; 100]> {
        self.notes.table.as_ref().filter(|_| !self.even || self.pace <= 0.0)
    }

    /// Vilken ram är det som ligger vid `at`? Exakt när alla är lika stora.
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
