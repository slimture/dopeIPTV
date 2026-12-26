//! Tolkningen för den som avkodar på ett grafikkort: huvudena, och vilka
//! bilder som finns kvar. Programvaran i `decoder.rs` läser dem själv.
use std::collections::VecDeque;
use std::sync::Arc;

use super::decoder::superframe;
use super::frame::Format;
use super::header::{Header, Parsed, State};
use crate::video::card::Event;

/// En kodad bild.
#[derive(Clone)]
pub struct Coded {
    pub id: u32,
    pub header: Header,
    /// Hela bilden, från det okomprimerade huvudet.
    pub data: Vec<u8>,
    pub pts: Option<u64>,
    /// Bilderna på de åtta platserna innan den här.
    pub held: [Option<u32>; 8],
    /// Rörelsen i förra bilden får användas (UsePrevFrameMvs).
    pub use_motion: bool,
    /// Data har saknats sedan senaste nyckelbilden.
    pub broken: bool,
}

impl Coded {
    /// Bilderna den hämtar ur: den förra, den gyllene och den alternativa.
    pub fn refs(&self) -> Vec<Option<u32>> {
        if self.header.intra { Vec::new() } else { self.header.refs.iter().map(|&slot| self.held[usize::from(slot)]).collect() }
    }
}

/// En bild att visa.
#[derive(Clone)]
pub struct Shown {
    pub id: u32,
    pub coded: Arc<Coded>,
    pub pts: Option<u64>,
    pub broken: bool,
    /// Den har visats förr, eller avkodats utan att visas, och det här bad om den.
    pub again: Option<Vec<u8>>,
}

#[derive(Default)]
pub struct Frontend {
    state: State,
    slots: [Option<Arc<Coded>>; 8],
    /// Förra bildens storlek, och om den visades.
    last: Option<((usize, usize), bool)>,
    count: u32,
    broken: bool,
    events: VecDeque<Event<Coded, Shown>>,
}

impl Frontend {
    pub fn next(&mut self) -> Option<Event<Coded, Shown>> {
        self.events.pop_front()
    }

    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        let (frames, whole) = superframe(data);
        for part in frames {
            self.frame(&data[part], pts);
        }
        if !whole {
            self.discontinuity();
        }
    }

    /// Något saknas före nästa paket.
    pub fn discontinuity(&mut self) {
        self.broken = true;
        self.events.push_back(Event::Lost);
    }

    fn frame(&mut self, data: &[u8], pts: Option<u64>) {
        let formats: [Option<Format>; 8] = self.slots.each_ref().map(|slot| slot.as_ref().map(|coded| coded.header.format));
        let header = match self.state.parse(data, &formats) {
            Ok(Parsed::Frame(header)) => *header,
            Ok(Parsed::Existing(slot)) => {
                if let Some(coded) = &self.slots[usize::from(slot & 7)] {
                    self.events.push_back(Event::Show(Shown { id: coded.id, coded: coded.clone(), pts, broken: self.broken, again: Some(data.to_vec()) }));
                }
                return;
            }
            Err(_) => return self.discontinuity(),
        };
        self.broken &= !header.key;
        self.count = self.count.wrapping_add(1);
        let size = (header.format.width, header.format.height);
        let held = self.slots.each_ref().map(|slot| slot.as_ref().map(|coded| coded.id));
        let use_motion = !header.independent() && self.last == Some((size, true));
        self.last = Some((size, header.show));
        let coded = Arc::new(Coded { id: self.count, header, data: data.to_vec(), pts, held, use_motion, broken: self.broken });
        self.events.push_back(Event::Decode(coded.clone()));
        if coded.header.show {
            self.events.push_back(Event::Show(Shown { id: coded.id, coded: coded.clone(), pts, broken: self.broken, again: None }));
        }
        for (i, slot) in self.slots.iter_mut().enumerate() {
            if coded.header.refresh >> i & 1 != 0 {
                *slot = Some(coded.clone());
            }
        }
        // Var bild släpps en gång, när den sista platsen har fått en annan.
        let mut before: Vec<u32> = held.into_iter().flatten().chain([coded.id]).collect();
        before.sort_unstable();
        before.dedup();
        before.retain(|&id| self.slots.iter().flatten().all(|coded| coded.id != id));
        self.events.extend(before.into_iter().map(Event::Free));
    }
}
