//! Undertexter i text-tv (ETSI EN 300 706 V1.2.1, i TS enligt EN 300 472).
//!
//! Läser nivå 1 och 1.5: sidans tecken och färger, och tecken ur paket 26.
//! Av de högre nivåerna används valet av teckentabell, kursiv och fetstil.
use super::{Cue, Event, SECOND};
use charset::Charset;
use coding::{eight, four, triplet};

mod charset;
mod coding;
mod page;

/// Så länge ligger en text kvar om den varken sänds igen eller tas bort.
const LONGEST: i64 = 60 * SECOND;
/// En sida slutar när nästa börjar. Dröjer det visas den ändå.
const PATIENCE: i64 = SECOND / 2;

/// En sida så som den sänds.
#[derive(Clone)]
struct Stored {
    /// Rad 0 till 24. Fel tecken är `BAD`.
    rows: Vec<Option<[u8; 40]>>,
    /// Paket 26, efter ordningsnummer. En trasig trea är tom.
    extra: Vec<Option<[Option<u32>; 13]>>,
    /// Teckentabeller ur paket 28.
    charsets: Designation,
    /// C5 eller C6: bara det i rutor ska synas.
    boxed: bool,
    hide_header: bool,
    hide_all: bool,
    /// C12 till C14.
    option: u8,
}

const BAD: u8 = 0xff;

/// De två teckentabellerna, sju bitar var. Format 1 går före nivå 3.5.
#[derive(Clone, Copy, Default)]
struct Designation {
    first: Option<(u8, u8)>,
    second: Option<(u8, u8)>,
}

impl Designation {
    fn get(self) -> Option<(u8, u8)> {
        self.first.or(self.second)
    }
}

impl Default for Stored {
    fn default() -> Self {
        Self {
            rows: vec![None; 25],
            extra: vec![None; 16],
            charsets: Designation::default(),
            boxed: false,
            hide_header: false,
            hide_all: false,
            option: 0,
        }
    }
}

pub struct Teletext {
    /// Magasin 1 till 8 och sida. Utan önskemål gäller den första sidan som
    /// är märkt som undertext.
    wanted: Option<(u8, u8)>,
    found: Option<(u8, u8)>,
    group: u8,
    stored: Stored,
    subcode: Option<u16>,
    magazines: [Designation; 8],
    /// Tiden för sidan som tas emot just nu.
    open: Option<i64>,
    /// Något har kommit som inte är visat.
    fresh: bool,
    time: Option<i64>,
}

impl Teletext {
    /// Språket används bara för att gissa teckentabell.
    pub fn new(page: Option<(u8, u8)>, language: Option<&str>) -> Self {
        Self {
            wanted: page,
            found: None,
            group: Charset::group(language),
            stored: Stored::default(),
            subcode: None,
            magazines: Default::default(),
            open: None,
            fresh: false,
            time: None,
        }
    }

    pub fn reset(&mut self) {
        self.stored = Stored::default();
        self.subcode = None;
        self.open = None;
        self.fresh = false;
        self.time = None;
    }

    /// Ett helt paket ur TS-strömmen. `lost`: något saknas före det här.
    pub fn decode(&mut self, data: &[u8], time: Option<i64>, lost: bool) -> Vec<Event> {
        self.time = time.or(self.time);
        let mut events = Vec::new();
        if lost {
            // Sidans slut kan ha försvunnit: raderna som kommer nu kan vara en annans.
            events.extend(self.close());
        }
        let Some((&kind, mut rest)) = data.split_first() else { return events };
        if !(0x10..=0x1f).contains(&kind) {
            return events;
        }
        while let [unit, length, after @ ..] = rest {
            let Some((body, after)) = after.split_at_checked(usize::from(*length)) else { break };
            rest = after;
            // Fält, synk, adress och 40 tecken. Bitarna ligger i sändningens ordning.
            if matches!(unit, 2 | 3) && body.len() == 44 && body[1] == 0xe4 {
                let line: Vec<u8> = body[2..].iter().map(|b| b.reverse_bits()).collect();
                events.extend(self.line(&line));
            }
        }
        if let (Some(start), Some(now)) = (self.open, self.time)
            && self.fresh
            && now.saturating_sub(start) >= PATIENCE
        {
            events.extend(self.show(start));
        }
        events
    }

    pub fn finish(&mut self) -> Vec<Event> {
        self.close().into_iter().collect()
    }

    fn line(&mut self, d: &[u8]) -> Option<Event> {
        let address = eight(d)?;
        let magazine = if address & 7 == 0 { 8 } else { address & 7 };
        let (row, d) = (address >> 3, &d[2..]);
        if row == 0 {
            return self.header(magazine, d);
        }
        if row == 29 {
            designate(&mut self.magazines[usize::from(magazine - 1)], d);
            return None;
        }
        // Bara rader i samma magasin som en öppen sida hör till den.
        if self.open.is_none() || self.page().is_none_or(|p| p.0 != magazine) {
            return None;
        }
        match row {
            1..=24 => {
                let line = self.stored.rows[usize::from(row)].get_or_insert([BAD; 40]);
                for (to, &from) in line.iter_mut().zip(d) {
                    // Är tecknet trasigt får det som stod där förut stå kvar.
                    *to = coding::parity(from).unwrap_or(*to);
                }
                self.fresh = true;
            }
            26 => {
                let number = four(d[0])?;
                let triplets = std::array::from_fn(|n| triplet(&d[1 + 3 * n..]));
                self.stored.extra[usize::from(number)] = Some(triplets);
                self.fresh = true;
            }
            28 => {
                designate(&mut self.stored.charsets, d);
                self.fresh = true;
            }
            _ => {}
        }
        None
    }

    fn page(&self) -> Option<(u8, u8)> {
        self.wanted.or(self.found)
    }

    fn header(&mut self, magazine: u8, d: &[u8]) -> Option<Event> {
        // Går sidhuvudet inte att läsa kan det vara början på en annan sida.
        let number = eight(d);
        let codes: Option<Vec<u8>> = d[2..8].iter().map(|&b| four(b)).collect();
        let own = self.page().is_some_and(|p| p.0 == magazine);
        let (Some(number), Some(codes)) = (number, codes) else { return self.close().filter(|_| own) };
        let serial = codes[5] & 1 != 0;
        // I seriell sändning slutar sidan vid nästa huvud i vilket magasin som helst.
        let event = if own || serial { self.close() } else { None };
        let subtitle = codes[3] & 8 != 0;
        if self.page().is_none() && subtitle && number != 0xff {
            self.found = Some((magazine, number));
        }
        if self.page() != Some((magazine, number)) {
            return event;
        }
        let subcode = u16::from_le_bytes([codes[0] | (codes[1] & 7) << 4, codes[2] | (codes[3] & 3) << 4]);
        if codes[1] & 8 != 0 || self.subcode != Some(subcode) {
            self.stored = Stored::default();
        }
        self.subcode = Some(subcode);
        self.stored.boxed = codes[3] & 0b1100 != 0;
        self.stored.hide_header = codes[4] & 1 != 0;
        self.stored.hide_all = codes[4] & 8 != 0;
        self.stored.option = (codes[5] >> 1 & 1) << 2 | codes[5] >> 1 & 2 | codes[5] >> 3;
        let mut row = [b' '; 40];
        for (to, &from) in row[8..].iter_mut().zip(&d[8..]) {
            *to = coding::parity(from).unwrap_or(BAD);
        }
        self.stored.rows[0] = Some(row);
        self.open = self.time;
        self.fresh = true;
        event
    }

    fn close(&mut self) -> Option<Event> {
        let start = self.open.take()?;
        if self.fresh { self.show(start) } else { None }
    }

    fn show(&mut self, start: i64) -> Option<Event> {
        self.fresh = false;
        let magazine = self.page()?.0;
        let designated = self.stored.charsets.get().or(self.magazines[usize::from(magazine - 1)].get());
        Some(match page::render(&self.stored, designated, self.group) {
            Some(content) => Event::Page(Cue { start, end: Some(start.saturating_add(LONGEST)), content }),
            None => Event::Clear(start),
        })
    }
}

/// Teckentabellerna ur paket 28 och 29, ordningsnummer 0 och 4.
fn designate(target: &mut Designation, d: &[u8]) {
    let (Some(number), Some(one), Some(two)) = (four(d[0]), triplet(&d[1..]), triplet(&d[4..])) else { return };
    // De första sju bitarna är noll för en vanlig sida.
    if one & 0x7f != 0 {
        return;
    }
    let pair = ((one >> 7 & 0x7f) as u8, (one >> 14 & 0xf | (two & 7) << 4) as u8);
    match number {
        0 => target.first = Some(pair),
        4 => target.second = Some(pair),
        _ => {}
    }
}
