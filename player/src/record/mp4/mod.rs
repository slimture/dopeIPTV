//! MP4 (ISO 14496-12). Medan filen skrivs ligger den i bitar som var och en har sin
//! egen tabell, så att den går att spela även om programmet dör. När allt är klart
//! skrivs en vanlig tabell för hela filmen, och bitarna göms i en enda stor låda:
//!
//! ```text
//! ftyp free[........] moov (moof mdat) (moof mdat) ...        medan den skrivs
//! ftyp free moov free mdat[..........................]        klar, när tabellen fick plats
//! ftyp free mdat[....................................] moov   klar, annars
//! ```
//!
//! Bytet är en enda skrivning av fyra bytes.
mod boxes;
pub mod hls;

use super::Unit;
use super::container::Container;
use super::disk::Patch;
use super::media::{Media, Piece, Setup};
use super::timeline::SECOND;
use crate::demux::Track;
use boxes::{boxed, moof, moov};

/// Så mycket går som mest förlorat när programmet dör.
const PIECE: i64 = SECOND / 2;
/// Bytes per bild och ram i tabellen: storlek, längd och när den visas, med marginal.
const PER_PICTURE: f64 = 20.0;
const PER_SOUND: f64 = 5.0;
/// Så mycket reserveras som mest.
const MOST_ROOM: f64 = 64e6;
/// Minst så mycket behövs för bytet: huvudet till en tom låda och till den stora.
const LEAST_ROOM: usize = 24;

/// Lika värden i rad.
type Runs<T> = Vec<(u32, T)>;

fn push<T: PartialEq>(runs: &mut Runs<T>, value: T) {
    match runs.last_mut() {
        Some(last) if last.1 == value => last.0 += 1,
        _ => runs.push((1, value)),
    }
}

struct Entry {
    length: u32,
    size: u32,
    key: bool,
    shift: i32,
    setup: usize,
}

struct Held {
    piece: Piece,
    at: i64,
}

/// Ett spår: det som väntar på att skrivas, och tabellen över det som är skrivet.
struct Line {
    media: Media,
    video: bool,
    /// Steg i sekunden. Ljudet räknas i sina egna värden, så att inget avrundas.
    scale: i64,
    /// Står det i huvudet som gäller medan filen skrivs?
    listed: bool,
    /// Så långt in börjar tiden noll, när tiderna ska gälla rakt av och huvudet inte
    /// flyttar något. Då säger `now` vilken beskrivning som gäller.
    ahead: Option<i64>,
    now: usize,
    /// Spårets tid noll, och när den första bilden visas, i 90 kHz från filmens början.
    base: Option<(i64, i64)>,
    held: Option<Held>,
    ready: Vec<Entry>,
    data: Vec<u8>,
    /// Tiden där nästa bit börjar, och det som är skrivet i allt.
    begins: i64,
    end: i64,
    /// När det sista har visats, i spårets tid.
    until: i64,
    bytes: u64,
    sizes: Vec<u32>,
    lengths: Runs<u32>,
    /// Bilder i sekunden i det första som blev klart, för listan i HLS.
    rate: Option<(u32, u32)>,
    shifts: Runs<i32>,
    keys: Vec<u32>,
    /// Var varje rad av prov ligger, hur många de är och vilken beskrivning de har.
    chunks: Vec<(u64, u32, u32)>,
}

#[derive(Default)]
pub struct Mp4File {
    /// Bitarna får ligga som de är. Ingen kan ändra i dem efteråt.
    flowing: bool,
    lines: Vec<Line>,
    /// Så mycket är lämnat vidare.
    at: u64,
    /// Var platsen för tabellen ligger, och hur stor den är.
    room: Option<(u64, usize)>,
    seconds: Option<f64>,
    begun: i64,
    count: u32,
}

impl Line {
    fn new(track: &Track, ahead: Option<i64>) -> Self {
        Self {
            media: Media::new(track), video: track.codec.is_video(), scale: SECOND, listed: false, ahead, now: 0, base: None, held: None, ready: Vec::new(),
            data: Vec::new(), begins: 0, end: 0, until: 0, bytes: 0, sizes: Vec::new(), lengths: Vec::new(), rate: None, shifts: Vec::new(), keys: Vec::new(), chunks: Vec::new(),
        }
    }

    fn setups(&self) -> &[Setup] {
        &self.media.setups
    }

    /// Så långt in i filmen spåret börjar, i 90 kHz.
    fn late(&self) -> i64 {
        self.base.map_or(0, |b| b.1.max(0))
    }

    fn take(&mut self, piece: Piece) {
        let at = self.place(&piece);
        let Some(mut at) = at else { return };
        if let Some(held) = self.held.take() {
            let next = held.at + self.length(&held.piece);
            // Små fel i tiderna är avrundning.
            if !self.video && (at - next).abs() <= self.scale / 500 {
                at = next;
            }
            at = at.max(held.at + 1);
            self.enter(held, at);
        }
        self.held = Some(Held { piece, at });
    }

    /// När den ska avkodas, i spårets tid.
    fn place(&mut self, piece: &Piece) -> Option<i64> {
        let pts = piece.pts?;
        let (order, rate) = if self.video { (piece.order, SECOND) } else { (pts, self.rate(piece.setup)) };
        if self.base.is_none() {
            (self.scale, self.base) = (rate, Some((order, pts)));
        }
        let mut at = (order - self.base.map_or(0, |b| b.0)) * self.scale / SECOND;
        if !self.video {
            at = ((order - self.base.map_or(0, |b| b.0)) * self.scale + SECOND / 2).div_euclid(SECOND);
        }
        Some(at)
    }

    fn rate(&self, setup: usize) -> i64 {
        self.setups().get(setup).and_then(|s| s.audio).map_or(SECOND, |a| a.rate.max(1).into())
    }

    /// Så länge borde den räcka.
    fn length(&self, piece: &Piece) -> i64 {
        if self.video {
            return self.lengths.last().map_or(self.ready.last().map_or(3600, |r| r.length.into()), |l| l.1.into());
        }
        (i64::from(piece.samples) * self.scale / self.rate(piece.setup)).max(1)
    }

    fn enter(&mut self, held: Held, end: i64) {
        let Held { piece, at } = held;
        let base = self.base.map_or(0, |b| b.0);
        let shift = if self.video { piece.pts.unwrap_or(piece.order) - base - at } else { 0 };
        self.ready.push(Entry {
            length: (end - at).clamp(1, u32::MAX.into()) as u32,
            size: piece.data.len() as u32,
            key: piece.key,
            shift: shift.clamp(i32::MIN.into(), i32::MAX.into()) as i32,
            setup: piece.setup,
        });
        self.data.extend(piece.data);
    }

    fn finish(&mut self) {
        let mut pieces = Vec::new();
        self.media.finish(&mut pieces);
        pieces.into_iter().for_each(|p| self.take(p));
        if let Some(held) = self.held.take() {
            let end = held.at + self.length(&held.piece);
            self.enter(held, end);
        }
    }

    /// För in det som väntar i tabellen. Det hamnar vid `offset` i filen.
    fn settle(&mut self, mut offset: u64) {
        let mut before = None;
        for e in std::mem::take(&mut self.ready) {
            if before != Some(e.setup) {
                self.chunks.push((offset, 0, e.setup as u32));
                before = Some(e.setup);
            }
            if let Some(chunk) = self.chunks.last_mut() {
                chunk.1 += 1;
            }
            self.sizes.push(e.size);
            if e.key {
                self.keys.push(self.sizes.len() as u32);
            }
            push(&mut self.lengths, e.length);
            push(&mut self.shifts, e.shift);
            self.until = self.until.max(self.end + i64::from(e.shift) + i64::from(e.length));
            self.end += i64::from(e.length);
            self.bytes += u64::from(e.size);
            offset += u64::from(e.size);
        }
        self.begins = self.end;
        self.data.clear();
    }
}

impl Mp4File {
    pub fn new(flowing: bool) -> Self {
        Self { flowing, ..Self::default() }
    }

    /// Skriver det som väntar som en bit.
    fn flush(&mut self, out: &mut Vec<u8>) {
        if self.lines.iter().all(|l| l.ready.is_empty()) {
            return;
        }
        let from = out.len();
        if self.room.is_none() {
            self.head(out);
        }
        self.count += 1;
        moof(self.count, &self.lines.iter().collect::<Vec<_>>(), out);
        let size: usize = self.lines.iter().map(|l| l.data.len()).sum();
        out.extend((size as u32 + 8).to_be_bytes());
        out.extend(b"mdat");
        for line in &mut self.lines {
            let offset = self.at + (out.len() - from) as u64;
            out.extend_from_slice(&line.data);
            line.settle(offset);
        }
        self.at += (out.len() - from) as u64;
    }

    /// Filens början, med plats för tabellen om vi vet hur lång filmen blir.
    fn head(&mut self, out: &mut Vec<u8>) {
        boxed(out, b"ftyp", |out| out.extend(b"isom\0\0\x02\0isomiso2iso5iso6avc1mp41"));
        let need: f64 = self.lines.iter().map(|line| {
            let (count, time) = line.ready.iter().fold((0.0, 0.0), |(n, t), e| (n + 1.0, t + f64::from(e.length)));
            let each = if line.video { PER_PICTURE } else { PER_SOUND };
            // Varje halv sekund är dessutom en rad i tabellen.
            count * each / (time / line.scale as f64).max(0.1) + 50.0
        }).sum();
        let room = self.seconds.map_or(0.0, |s| need * s + 8192.0);
        let room = if room < MOST_ROOM { (room as usize).max(LEAST_ROOM) } else { LEAST_ROOM };
        self.room = Some((out.len() as u64, room));
        boxed(out, b"free", |out| out.resize(out.len() + room - 8, 0));
        for line in &mut self.lines {
            line.listed = !line.ready.is_empty();
        }
        moov(&self.lines.iter().collect::<Vec<_>>(), true, out);
    }
}

impl Container for Mp4File {
    fn add(&mut self, track: &Track) -> usize {
        self.lines.push(Line::new(track, None));
        self.lines.len() - 1
    }

    fn describe(&mut self, stream: usize, track: &Track) {
        self.lines[stream].media.describe(track);
    }

    fn expect(&mut self, seconds: f64) {
        self.seconds = Some(seconds);
    }

    fn write(&mut self, stream: usize, unit: Unit, out: &mut Vec<u8>) {
        if unit.order - self.begun >= PIECE {
            self.begun = unit.order;
            self.flush(out);
        }
        let line = &mut self.lines[stream];
        let mut pieces = Vec::new();
        line.media.take(unit, &mut pieces);
        pieces.into_iter().for_each(|p| line.take(p));
    }

    fn omitted(&self) -> Vec<String> {
        let silent = |l: &&Line| l.sizes.is_empty() && l.ready.is_empty() && l.held.is_none();
        // Den som tar emot löpande har redan fått huvudet, och kan inte få veta om fler spår.
        let late = |l: &&Line| self.flowing && !l.listed && !silent(l);
        let line = |l: &Line, why: &str| format!("{:?} {why}", l.media.track.codec);
        let silent = self.lines.iter().filter(silent).map(|l| line(l, "hade inget som gick att spara i MP4"));
        silent.chain(self.lines.iter().filter(late).map(|l| line(l, "kom efter filens huvud och är inte med i den löpande MP4-filen"))).collect()
    }

    fn finish(&mut self, out: &mut Vec<u8>) -> Vec<Patch> {
        self.lines.iter_mut().for_each(Line::finish);
        self.flush(out);
        let Some((place, room)) = self.room.filter(|_| !self.flowing) else { return Vec::new() };
        let mut table = Vec::new();
        moov(&self.lines.iter().collect::<Vec<_>>(), false, &mut table);
        let big = place + room as u64 - 16;
        let large = |end: u64| [&[0, 0, 0, 1][..], b"mdat", &(end - big).to_be_bytes()].concat();
        // Huvudet till den tomma lådan före, tabellen, och huvudet till den stora.
        match room.checked_sub(LEAST_ROOM + table.len()) {
            Some(left) if left == 0 || left >= 8 => {
                let mut patch = table;
                if left > 0 {
                    boxed(&mut patch, b"free", |out| out.resize(out.len() + left - 8, 0));
                }
                patch.extend(large(self.at));
                vec![(place + 8, patch), (place, 8u32.to_be_bytes().to_vec())]
            }
            _ => {
                // Göms i en tom låda tills bytet är gjort. Dess huvud hamnar sedan i den stora.
                boxed(out, b"free", |out| out.extend(&table));
                vec![(big, large(self.at + 8)), (place, (room as u32 - 16).to_be_bytes().to_vec())]
            }
        }
    }
}
