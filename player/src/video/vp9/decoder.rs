//! Avkodaren: paket in, bilder ut i den ordning de ska visas.
use std::sync::Arc;

use crate::demux::ColourInfo;
use crate::video::budget::Budget;

use super::frame::{Format, Frame, FrameBuf, Recycler};
use super::header::{ColourSpace, Fault, Header, Parsed, State};
use super::pool::{Pool, Waker};
use super::simd::Simd;
use super::work::{Entropy, Picture, Slot};

/// En plats för en bild som andra bygger på.
#[derive(Clone)]
struct Held {
    frame: Frame,
    /// Data har saknats sedan den kom, så strömmen kan ha menat en annan.
    stale: bool,
}

/// Förra bilden, för det som ärvs mellan bilder.
#[derive(Clone, Copy)]
struct Last {
    size: (usize, usize),
    shown: bool,
    key: bool,
}

/// Avkodar VP9 i programvara. Ett paket är det som ligger i ett block i
/// Matroska eller en sample i MP4: en bild, eller flera i en superframe.
pub struct Decoder {
    state: State,
    slots: [Option<Held>; 8],
    last: Option<Last>,
    entropy: Slot,
    lost: bool,
    recycler: Arc<Recycler>,
    pub(in crate::video) budget: Budget,
    pool: Pool<Picture>,
    simd: Simd,
    /// Det filen säger om färgerna. Följer med bilderna som kommer efter.
    pub described: Option<ColourInfo>,
    /// Bilder som inte gick att avkoda: trasiga, eller byggda på bilder
    /// som aldrig kom.
    pub dropped: u64,
    /// Det senaste i strömmen som vi inte stöder.
    pub unsupported: Option<&'static str>,
}

impl Default for Decoder {
    fn default() -> Self {
        Self::new()
    }
}

impl Decoder {
    pub fn new() -> Self {
        Self {
            state: State::default(),
            slots: Default::default(),
            last: None,
            entropy: first(),
            lost: false,
            recycler: Arc::default(),
            budget: Budget::default(),
            pool: Pool::default(),
            simd: Simd::default(),
            described: None,
            dropped: 0,
            unsupported: None,
        }
    }

    /// Med en tråd görs allt i `push`. Med fler görs det vid sidan om, och
    /// flera bilder på en gång.
    pub fn set_threads(&mut self, threads: usize) {
        self.pool.set_threads(threads);
    }

    /// För prov: räkna på ett visst sätt.
    pub fn set_simd(&mut self, simd: Simd) {
        self.simd = simd;
    }

    /// Anropas från en annan tråd när en bild har blivit färdig.
    pub fn set_waker(&mut self, waker: Waker) {
        self.pool.set_waker(waker);
    }

    /// Ett paket. Är det redan fullt med arbete väntar den på plats.
    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        let (frames, whole) = superframe(data);
        for part in frames {
            self.frame(&data[part], pts);
        }
        if !whole {
            self.lose();
        }
    }

    /// En bild som redan är utplockad ur paketet.
    pub(crate) fn push_frame(&mut self, data: &[u8], pts: Option<u64>) {
        self.frame(data, pts);
    }

    /// Något saknas före nästa paket. Bilder räknas som skadade tills en
    /// nyckelbild har kommit.
    pub fn discontinuity(&mut self) {
        for held in self.slots.iter_mut().flatten() {
            held.stale = true;
        }
        self.lost = true;
    }

    /// Strömmen är slut. `next` väntar sedan in det sista.
    pub fn finish(&mut self) {
        self.pool.finish();
    }

    /// Så många bilder väntar på att hämtas, färdiga eller inte.
    pub(crate) fn waiting(&self) -> usize {
        self.pool.output.len()
    }

    /// Finns en bild att hämta utan att vänta?
    pub fn ready(&self) -> bool {
        self.pool.ready()
    }

    /// Nästa bild, om den är färdig.
    pub fn poll(&mut self) -> Option<Frame> {
        if self.ready() { self.next() } else { None }
    }

    /// Nästa bild. Väntar om den är på gång.
    #[allow(clippy::should_implement_trait)]
    pub fn next(&mut self) -> Option<Frame> {
        self.pool.next()
    }

    fn lose(&mut self) {
        self.dropped += 1;
        self.discontinuity();
    }

    fn frame(&mut self, data: &[u8], pts: Option<u64>) {
        let slots = self.slots.each_ref().map(|slot| slot.as_ref().map(|held| held.frame.format()));
        match self.state.parse(data, &slots) {
            Ok(Parsed::Frame(header)) => self.decode(*header, data, pts),
            Ok(Parsed::Existing(slot)) => match &self.slots[usize::from(slot & 7)] {
                Some(held) => self.pool.output.push_back(Frame { pts, damaged: held.stale, key: false, ..held.frame.clone() }),
                None => self.dropped += 1,
            },
            Err(fault) => {
                if let Fault::Unsupported(what) = fault {
                    self.unsupported = Some(what);
                }
                self.lose();
            }
        }
    }

    fn decode(&mut self, h: Header, data: &[u8], pts: Option<u64>) {
        let parsed = Picture::parsed(&h.format, data.len());
        if let Err(why) = self.pool.make_room(&mut self.budget, &self.recycler, h.format, parsed) {
            self.unsupported = Some(why);
            self.lose();
            // De gamla som skulle ha bytts ut får inte hindra dem som kommer.
            self.slots.iter_mut().enumerate().filter(|(i, _)| h.refresh >> i & 1 != 0).for_each(|(_, slot)| *slot = None);
            return;
        }
        let frame = Frame {
            buf: Arc::new(self.recycler.frame(h.format, &self.budget.lent)),
            pts,
            key: h.key,
            damaged: false,
            render: h.render,
            colour: h.colour,
            full_range: h.full_range,
            described: self.described,
        };
        let held = |i: usize| self.slots[usize::from(h.refs[i])].as_ref().filter(|_| !h.intra);
        let refs: [Option<Arc<FrameBuf>>; 3] = [0, 1, 2].map(|i| held(i).map(|held| held.frame.buf.clone()));
        let stale = (0..3).map(|i| u8::from(held(i).is_some_and(|held| held.stale)) << i).sum();
        let size = (h.format.width, h.format.height);
        let last = self.last.filter(|last| last.size == size);
        let (show, key, refresh, resilient) = (h.show, h.key, h.refresh, h.error_resilient);
        let mut picture = Picture::new(h, data.to_vec(), frame.buf.clone(), refs, self.entropy.clone());
        picture.simd = self.simd;
        picture.charge = Some(self.budget.lent.charge(parsed));
        picture.stale = stale;
        picture.lost = self.lost;
        picture.same_size = last.is_some();
        picture.use_motion = !resilient && last.is_some_and(|last| last.shown);
        picture.after_key = self.last.is_some_and(|last| last.key);
        self.lost = false;
        self.last = Some(Last { size, shown: show, key });
        self.entropy = picture.after.clone();
        for (i, slot) in self.slots.iter_mut().enumerate() {
            if refresh >> i & 1 != 0 {
                *slot = Some(Held { frame: frame.clone(), stale: false });
            }
        }
        if show {
            self.pool.output.push_back(frame);
        }
        self.pool.push(picture);
    }
}

/// Före den första bilden.
fn first() -> Slot {
    let slot = Slot::default();
    let _ = slot.set(Entropy::default());
    slot
}

/// Går bilderna i paketet att avkoda? Inget när ingen av dem står på egna ben.
pub fn verdict(data: &[u8]) -> Option<Result<(), &'static str>> {
    superframe(data).0.into_iter().find_map(|part| match State::default().parse(&data[part], &[None; 8]) {
        Ok(Parsed::Frame(header)) if header.key => Some(Ok(())),
        Err(Fault::Unsupported(why)) => Some(Err(why)),
        _ => None,
    })
}

/// Bilderna i ett paket (bilaga B), och om indexet gick att följa.
pub(super) fn superframe(data: &[u8]) -> (Vec<std::ops::Range<usize>>, bool) {
    let whole = |ok| (std::iter::once(0..data.len()).filter(|part| !part.is_empty()).collect(), ok);
    let Some(&last) = data.last() else { return whole(true) };
    if last & 0xe0 != 0xc0 {
        return whole(true);
    }
    let (count, bytes) = (usize::from(last & 7) + 1, usize::from(last >> 3 & 3) + 1);
    let index = 2 + count * bytes;
    if data.len() == 1 {
        // Ett ensamt märke, som kodaren skriver i stället för ingenting.
        return (Vec::new(), true);
    }
    if data.len() < index || data[data.len() - index] != last {
        return whole(true);
    }
    let end = data.len() - index;
    let sizes = &data[end + 1..data.len() - 1];
    let mut at = 0;
    let mut parts = Vec::new();
    for size in sizes.chunks(bytes) {
        let size = size.iter().rev().fold(0, |sum, &byte| sum << 8 | usize::from(byte));
        if size > end - at {
            return (parts, false);
        }
        if size > 0 {
            parts.push(at..at + size);
        }
        at += size;
    }
    (parts, true)
}

/// Bara för den som vill veta vad som kommer: formen på nästa bild.
pub fn describe(data: &[u8]) -> Option<(Format, ColourSpace, bool)> {
    let part = superframe(data).0.into_iter().next()?;
    match State::default().parse(&data[part], &[None; 8]) {
        Ok(Parsed::Frame(h)) => Some((h.format, h.colour, h.full_range)),
        _ => None,
    }
}
