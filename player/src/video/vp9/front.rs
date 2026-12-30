//! The parsing for those who decode on a GPU: the headers, and which
//! pictures are kept. The software in `decoder.rs` reads them itself.
use std::collections::VecDeque;
use std::sync::Arc;

use super::decoder::superframe;
use super::frame::Format;
use super::header::{Header, Parsed, State};
use crate::video::card::Event;

/// A coded picture.
#[derive(Clone)]
pub struct Coded {
    pub id: u32,
    pub header: Header,
    /// The whole picture, from the uncompressed header.
    pub data: Vec<u8>,
    pub pts: Option<u64>,
    /// The pictures in the eight slots before this one.
    pub held: [Option<u32>; 8],
    /// The motion in the previous picture may be used (UsePrevFrameMvs).
    pub use_motion: bool,
    /// Data has been missing since the latest key frame.
    pub broken: bool,
}

impl Coded {
    /// The pictures it fetches from: last, golden and altref.
    pub fn refs(&self) -> Vec<Option<u32>> {
        if self.header.intra { Vec::new() } else { self.header.refs.iter().map(|&slot| self.held[usize::from(slot)]).collect() }
    }
}

/// A picture to show.
#[derive(Clone)]
pub struct Shown {
    pub id: u32,
    pub coded: Arc<Coded>,
    pub pts: Option<u64>,
    pub broken: bool,
    /// It has been shown before, or decoded without being shown, and this asked for it.
    pub again: Option<Vec<u8>>,
}

#[derive(Default)]
pub struct Frontend {
    state: State,
    slots: [Option<Arc<Coded>>; 8],
    /// The previous picture's size, and whether it was shown.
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

    /// Something is missing before the next packet.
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
        // Each picture is released once, when the last slot has got another.
        let mut before: Vec<u32> = held.into_iter().flatten().chain([coded.id]).collect();
        before.sort_unstable();
        before.dedup();
        before.retain(|&id| self.slots.iter().flatten().all(|coded| coded.id != id));
        self.events.extend(before.into_iter().map(Event::Free));
    }
}
