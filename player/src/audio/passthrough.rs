//! Ljud som skickas orört till en förstärkare, förpackat enligt IEC 61937 så att
//! det ser ut som vanligt ljud om 16 bitar på vägen över HDMI eller S/PDIF.
use super::ac3::{self, header::Kind as Part};
use super::dts::{split, substream};
use super::mlp::split as mlp;
use super::mp2::Format;
use crate::demux::Codec;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    Ac3,
    Eac3,
    /// Bara kärnan, som alla förstärkare kan.
    Dts,
    DtsHd,
    TrueHd,
}
use Kind::*;

impl Kind {
    const ALL: [(Self, &str); 5] = [(Ac3, "ac3"), (Eac3, "eac3"), (Dts, "dts"), (DtsHd, "dts-hd"), (TrueHd, "truehd")];
}

impl std::fmt::Display for Kind {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str(match self {
            Ac3 => "Dolby Digital",
            Eac3 => "Dolby Digital Plus",
            Dts => "DTS",
            DtsHd => "DTS-HD",
            TrueHd => "Dolby TrueHD",
        })
    }
}

/// Några av formaten.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct Kinds(u8);

impl Kinds {
    /// Samma namn som i mpv, med komma mellan. Inget om ett av dem är okänt.
    pub fn parse(text: &str) -> Option<Self> {
        let mut names = text.split(',').map(str::trim).filter(|n| !n.is_empty());
        names.try_fold(Self::default(), |all, name| Some(all.with(Kind::ALL.iter().find(|k| k.1 == name)?.0)))
    }

    pub fn has(self, kind: Kind) -> bool {
        self.0 >> kind as u8 & 1 != 0
    }

    #[must_use]
    pub fn with(self, kind: Kind) -> Self {
        Self(self.0 | 1 << kind as u8)
    }

    #[must_use]
    pub fn without(self, others: Self) -> Self {
        Self(self.0 & !others.0)
    }

    /// Finns det något här för ett spår i det formatet?
    pub fn suits(self, codec: Codec) -> bool {
        match codec {
            Codec::Ac3 => self.has(Ac3),
            Codec::Eac3 => self.has(Eac3),
            Codec::Dts => self.has(Dts) || self.has(DtsHd),
            Codec::TrueHd => self.has(TrueHd),
            _ => false,
        }
    }
}

/// Vad som går på ledningen, och hur den ska gå: takt och kanaler om 16 bitar.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Line {
    pub kind: Kind,
    pub format: Format,
}

impl Line {
    /// `times` är ledningens takt mot ljudets. Mer än fyra gånger ryms bara på
    /// fyra par av kanaler.
    fn new(kind: Kind, rate: u32, times: u32) -> Self {
        let pairs = times.div_ceil(4);
        Self { kind, format: Format { rate: rate * times / pairs, channels: 2 * pairs as usize } }
    }

    pub fn seconds(&self, bytes: usize) -> f64 {
        (bytes / self.frame()) as f64 / f64::from(self.format.rate)
    }

    /// Byte för ett prov i alla kanaler.
    pub fn frame(&self) -> usize {
        2 * self.format.channels
    }
}

/// Ett helt varv på ledningen: ljudet, och nollor tills nästa ska komma.
pub struct Burst {
    pub line: Line,
    /// Var i allt som matats in ljudet började.
    pub position: u64,
    /// Med den minst viktiga byten först, som ljudkorten tar det.
    pub data: Vec<u8>,
    /// Ljudet som det kom, för att kunna avkodas om ingen vill ha det orört.
    pub raw: Vec<u8>,
}

/// Fyra byte per varv för ett par kanaler.
const PAIR: usize = 4;
const PREAMBLE: usize = 8;

/// Märket, vad det är och hur långt. Längden är i bitar eller byte, olika för olika format.
fn preamble(kind: u16, length: usize) -> [u8; PREAMBLE] {
    let [a, b] = kind.to_be_bytes();
    let [c, d] = (length as u16).to_be_bytes();
    [0xf8, 0x72, 0x4e, 0x1f, a, b, c, d]
}

/// Byter plats på byten i varje par.
fn swap(data: &mut [u8]) {
    data.chunks_exact_mut(2).for_each(|w| w.swap(0, 1));
}

/// Ett varv om `size` byte, eller inget om ljudet inte ryms.
fn wrap(kind: u16, length: usize, parts: &[&[u8]], size: usize) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(size);
    out.extend(preamble(kind, length));
    parts.iter().for_each(|p| out.extend_from_slice(p));
    if out.len() > size {
        return None;
    }
    out.resize(size, 0);
    swap(&mut out);
    Some(out)
}

enum Input {
    Dolby(Box<ac3::Decoder>),
    Dts(split::Splitter),
    TrueHd(mlp::Splitter, Mat),
}

/// Packar in en ström, ram för ram.
pub struct Packer {
    input: Input,
    /// Det som väntar på fler ramar till samma varv, var det började och hur många block det är.
    held: Vec<u8>,
    from: u64,
    blocks: usize,
    /// En gång DTS-HD i strömmen, alltid DTS-HD, så att ledningen inte öppnas om.
    high: Option<Line>,
    /// Det som får skickas.
    pub allowed: Kinds,
}

/// Strömmen har något som inte går att skicka orört.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Unsuited;

impl Packer {
    pub fn new(codec: Codec, allowed: Kinds) -> Option<Self> {
        let input = match codec {
            Codec::Ac3 | Codec::Eac3 => Input::Dolby(Box::default()),
            Codec::Dts => Input::Dts(split::Splitter::default()),
            Codec::TrueHd => Input::TrueHd(mlp::Splitter::default(), Mat::new()),
            _ => return None,
        };
        Some(Self { input, held: Vec::new(), from: 0, blocks: 0, high: None, allowed })
    }

    pub fn push(&mut self, data: &[u8]) {
        match &mut self.input {
            Input::Dolby(d) => d.push(data),
            Input::Dts(d) => d.push(data),
            Input::TrueHd(d, _) => d.push(data),
        }
    }

    /// Något gick förlorat: börja om vid nästa hela ram.
    pub fn reset(&mut self) {
        self.held.clear();
        self.blocks = 0;
        match &mut self.input {
            Input::Dolby(d) => d.reset(),
            Input::Dts(d) => d.reset(),
            Input::TrueHd(d, mat) => {
                d.reset();
                *mat = Mat::new();
            }
        }
    }

    /// Allt som är inmatat men inte har lämnats ut.
    pub fn rest(&self) -> Vec<u8> {
        let mut rest = self.held.clone();
        match &self.input {
            Input::Dolby(d) => rest.extend(d.rest()),
            Input::Dts(d) => rest.extend(d.rest()),
            Input::TrueHd(d, mat) => {
                rest.extend(&mat.raw);
                rest.extend(d.rest());
            }
        }
        rest
    }

    /// Var det i `rest` började, efter `Unsuited`.
    pub fn from(&self) -> u64 {
        self.from
    }

    /// Nästa varv. Efter `Unsuited` har `rest` kvar det som inte gick.
    pub fn next_burst(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        match &self.input {
            Input::Dolby(_) => self.dolby(end),
            Input::Dts(_) => self.dts(end),
            Input::TrueHd(..) => self.truehd(end),
        }
    }

    fn unsuited<T>(&mut self, position: u64, raw: Vec<u8>) -> Option<Result<T, Unsuited>> {
        if self.held.is_empty() {
            self.from = position;
        }
        self.held.extend(raw);
        Some(Err(Unsuited))
    }

    fn dolby(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        const BLOCKS: usize = 6;
        const SAMPLES: usize = 256;
        loop {
            let Input::Dolby(input) = &mut self.input else { return None };
            let parts = input.next_parts(end)?;
            let (position, header) = (input.position, parts[0].0);
            // På Blu-ray ligger kanaler utöver 5.1, och Atmos, som E-AC-3 efter en ram AC-3. De går bara fram som
            // E-AC-3. Tar mottagaren inte det får den ramen i AC-3 för sig.
            let mixed = header.kind == Part::Ac3 && parts.len() > 1;
            let first = parts[0].1.len();
            let raw: Vec<u8> = parts.into_iter().flat_map(|p| p.1).collect();
            let kind = if header.kind != Part::Ac3 || mixed && self.allowed.has(Eac3) { Eac3 } else { Ac3 };
            if header.unsupported.is_some() || !self.allowed.has(kind) {
                return self.unsuited(position, raw);
            }
            if kind == Ac3 {
                let line = Line::new(Ac3, header.rate, 1);
                let code = 1 | u16::from(raw[5] & 7) << 8;
                let data = wrap(code, 8 * first, &[&raw[..first]], BLOCKS * SAMPLES * PAIR);
                self.held.clear();
                return Some(data.map(|data| Burst { line, position, data, raw }).ok_or(Unsuited));
            }
            // Ett varv är alltid sex block, i en eller flera ramar.
            if self.held.is_empty() {
                (self.from, self.blocks) = (position, 0);
            }
            self.held.extend(raw);
            self.blocks += header.blocks;
            if self.blocks < BLOCKS {
                continue;
            }
            let line = Line::new(Eac3, header.rate, 4);
            let raw = std::mem::take(&mut self.held);
            let Some(data) = wrap(0x15, raw.len(), &[&raw], 4 * BLOCKS * SAMPLES * PAIR) else {
                return self.unsuited(position, raw);
            };
            return Some(Ok(Burst { line, position: self.from, data, raw }));
        }
    }

    fn dts(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        let Input::Dts(input) = &mut self.input else { return None };
        let split::Unit { core, more, position } = input.next(end)?;
        let Some((header, mut core)) = core else { return self.unsuited(position, more) };
        // Kärnan ligger på jämna fyra byte när den följs av något.
        let raw = || [&core[..], &vec![0; if more.is_empty() { 0 } else { core.len().wrapping_neg() % 4 }], &more].concat();
        let samples = 32 * header.slots;
        let code = match samples {
            512 => 0x0b,
            1024 => 0x0c,
            2048 => 0x0d,
            _ => 0,
        };
        let known = matches!(header.rate, 32_000 | 44_100 | 48_000) && code != 0;
        if !more.is_empty() && self.allowed.has(DtsHd) && known {
            let lossless = substream::parts(&more).is_some_and(|p| p.lossless.is_some());
            // Det förlustfria kan ta mer än vad ett par kanaler rymmer.
            let line = Line::new(DtsHd, header.rate, if lossless { 16 } else { 4 });
            if self.high.is_none_or(|h| h.format.channels < line.format.channels) {
                self.high = Some(line);
            }
        }
        if let Some(line) = self.high.filter(|l| known && self.allowed.has(DtsHd) && l.format.rate.is_multiple_of(header.rate)) {
            let raw = raw();
            let times = line.format.rate as usize * line.format.channels / 2 / header.rate as usize;
            let period = samples * times;
            // Blir det för mycket går bara kärnan med just den gången.
            let data = [&raw, &core].into_iter().find_map(|sound| high(sound, period));
            return Some(data.map(|data| Burst { line, position, data, raw: raw.clone() }).ok_or(Unsuited));
        }
        if !known || !(self.allowed.has(Dts) || self.allowed.has(DtsHd)) {
            let raw = raw();
            return self.unsuited(position, raw);
        }
        let raw = raw();
        if core.len() % 2 != 0 {
            core.push(0);
        }
        let line = Line::new(Dts, header.rate, 1);
        let size = samples * PAIR;
        // Ljudet från en DTS-CD fyller hela varvet, och är sitt eget märke.
        let data = if core.len() == size {
            swap(&mut core);
            Some(core)
        } else {
            wrap(code, 8 * core.len(), &[&core], size)
        };
        match data {
            Some(data) => Some(Ok(Burst { line, position, data, raw })),
            None => self.unsuited(position, raw),
        }
    }

    fn truehd(&mut self, end: bool) -> Option<Result<Burst, Unsuited>> {
        let Input::TrueHd(input, mat) = &mut self.input else { return None };
        loop {
            if let Some(burst) = mat.ready.pop() {
                return Some(Ok(burst));
            }
            match input.next(end) {
                Some(unit) if unit.header.truehd && self.allowed.has(TrueHd) => mat.add(&unit),
                Some(unit) => {
                    let raw = [std::mem::take(&mut mat.raw), unit.data].concat();
                    return self.unsuited(unit.position, raw);
                }
                None if end && !mat.raw.is_empty() => mat.finish(),
                None => return None,
            }
        }
    }
}

/// DTS-HD har ett eget litet huvud i varvet, och säger längden så att nästa varv
/// börjar på jämna 16 byte.
fn high(sound: &[u8], period: usize) -> Option<Vec<u8>> {
    const START: [u8; 10] = [1, 0, 0, 0, 0, 0, 0, 0, 0xfe, 0xfe];
    let code = (period / 512).ilog2() as u16;
    if !(512..=16_384).contains(&period) || !period.is_power_of_two() {
        return None;
    }
    let length = START.len() + 2 + sound.len();
    let size = u16::try_from(sound.len()).ok()?.to_be_bytes();
    wrap(0x11 | code << 8, (length + 8).next_multiple_of(16) - 8, &[&START, &size, sound], period * PAIR)
}

/// TrueHD går i ramar om 20 ms med fasta märken i början, mitten och slutet. Varje
/// ram av ljudet ligger där dess egen tid säger, så att mottagarens buffert räcker.
struct Mat {
    /// Varvet som fylls, och hur långt.
    out: Vec<u8>,
    at: usize,
    /// Var i varvet nästa ram skulle ligga om den kom i jämn takt, och den förra ramens tid.
    due: i64,
    timing: Option<u16>,
    /// Ljudet som väntar, och var det började.
    raw: Vec<u8>,
    from: u64,
    line: Option<Line>,
    /// Det senaste först. En ram kan inte fylla mer än två varv.
    ready: Vec<Burst>,
}

const MAT: usize = 61_440;
/// Märkena, och var de ligger i varvet.
const MARKS: [(usize, &[u8]); 3] = [
    (PREAMBLE, &[0x07, 0x9e, 0x00, 0x03, 0x84, 0x01, 0x01, 0x01, 0x80, 0x00, 0x56, 0xa5, 0x3b, 0xf4, 0x81, 0x83, 0x49, 0x80, 0x77, 0xe0]),
    (PREAMBLE + 30_708, &[0xc3, 0xc1, 0x42, 0x49, 0x3b, 0xfa, 0x82, 0x83, 0x49, 0x80, 0x77, 0xe0]),
    (PREAMBLE + 61_408, &[0xc3, 0xc2, 0xc0, 0xc4, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x97, 0x11]),
];
/// Så långt räcker en ram av ljudet i jämn takt.
const SHARE: i64 = 2560;

impl Mat {
    fn new() -> Self {
        Self { out: Self::empty(), at: 0, due: PREAMBLE as i64, timing: None, raw: Vec::new(), from: 0, line: None, ready: Vec::new() }
    }

    fn empty() -> Vec<u8> {
        let mut out = vec![0; MAT];
        out[..PREAMBLE].copy_from_slice(&preamble(0x16, MAT - 16));
        MARKS.iter().for_each(|(at, mark)| out[*at..at + mark.len()].copy_from_slice(mark));
        out
    }

    fn add(&mut self, unit: &mlp::Unit) {
        if let Some(last) = self.timing.replace(unit.timing) {
            let passed = i64::from(unit.timing.wrapping_sub(last)) * SHARE / unit.header.samples as i64;
            self.due += passed;
            // Tiden har hoppat: då räknas det härifrån.
            if !(0..MAT as i64 / 2).contains(&(self.due - self.at as i64)) {
                self.due = self.at as i64;
            }
        }
        // Är det trångt ligger ramen direkt efter den förra.
        while self.due >= MAT as i64 {
            self.turn();
        }
        self.at = self.at.max(self.due as usize);
        if self.raw.is_empty() {
            self.from = unit.position;
        }
        self.line = Some(Line::new(TrueHd, unit.header.rate / (unit.header.samples as u32 / 40), 16));
        self.raw.extend(&unit.data);
        let mut data = &unit.data[..];
        while !data.is_empty() {
            // Till nästa märke, som inte får skrivas över.
            let mark = MARKS.iter().find(|(at, mark)| self.at < at + mark.len());
            match mark {
                None => self.turn(),
                Some((at, mark)) if self.at >= *at || self.at < PREAMBLE => self.at = at + mark.len(),
                Some((at, _)) => {
                    let (now, rest) = data.split_at(data.len().min(at - self.at));
                    self.out[self.at..self.at + now.len()].copy_from_slice(now);
                    self.at += now.len();
                    data = rest;
                }
            }
        }
    }

    /// Varvet är fullt.
    fn turn(&mut self) {
        let mut data = std::mem::replace(&mut self.out, Self::empty());
        swap(&mut data);
        (self.at, self.due) = (self.at.saturating_sub(MAT), self.due - MAT as i64);
        if let Some(line) = self.line {
            self.ready.insert(0, Burst { line, position: self.from, data, raw: std::mem::take(&mut self.raw) });
        }
    }

    /// Det sista varvet blir inte fullt.
    fn finish(&mut self) {
        self.turn();
        *self = Self { ready: std::mem::take(&mut self.ready), ..Self::new() };
    }
}
