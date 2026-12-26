//! Avkodaren: paket in, bilder ut i den ordning de kommer.
use std::sync::Arc;

use super::header::{Copy2, Fault, State};
use super::work::{Map, Picture, Slot};
use crate::demux::ColourInfo;
use crate::video::budget::Budget;
use crate::video::vp9::frame::{Format, Frame, Recycler};
use crate::video::vp9::pool::{Pool, Waker};
use crate::video::vp9::{ColourSpace, Simd};

/// Avkodar VP8 i programvara. Ett paket är en bild. Används precis som
/// avkodaren för VP9, och ger samma sorts bilder.
pub struct Decoder {
    state: State,
    /// Förra bilden, golden och altref.
    slots: [Option<Frame>; 3],
    map: Slot,
    /// Något saknas sedan den senaste nyckelbilden. Sannolikheterna följer
    /// med från bild till bild, så då kan allt vara fel fram till nästa.
    lost: bool,
    recycler: Arc<Recycler>,
    pub(in crate::video) budget: Budget,
    pool: Pool<Picture>,
    simd: Simd,
    /// Det filen säger om färgerna. Följer med bilderna som kommer efter.
    pub described: Option<ColourInfo>,
    /// Bilder som inte gick att avkoda.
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
        let map = Slot::default();
        let _ = map.set(Map::default());
        Self {
            state: State::default(),
            slots: Default::default(),
            map,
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
        // Ett tomt paket betyder att bilden är oförändrad.
        if data.is_empty() {
            return;
        }
        let h = match self.state.parse(data) {
            Ok(h) => h,
            Err(fault) => {
                if let Fault::Unsupported(what) = fault {
                    self.unsupported = Some(what);
                }
                self.dropped += 1;
                self.lost = true;
                return;
            }
        };
        if h.key {
            self.lost = false;
            self.slots = Default::default();
        } else if self.slots.iter().any(Option::is_none) {
            self.dropped += 1;
            return;
        }
        let format = Format { width: h.width, height: h.height, depth: 8, sx: 1, sy: 1 };
        let parsed = Picture::parsed(&format, data.len());
        if let Err(why) = self.pool.make_room(&mut self.budget, &self.recycler, format, parsed) {
            self.unsupported = Some(why);
            self.dropped += 1;
            self.lost = true;
            return;
        }
        let frame = Frame {
            buf: Arc::new(self.recycler.frame(format, &self.budget.lent)),
            pts,
            key: h.key,
            damaged: false,
            render: (h.width as u32, h.height as u32),
            // Det enda som finns (9.2).
            colour: ColourSpace::Bt601,
            full_range: false,
            described: self.described,
        };
        let refs = self.slots.each_ref().map(|slot| slot.as_ref().map(|frame| frame.buf.clone()));
        // 9.7. Altref byts först, som libvpx gör när båda byter med varandra.
        let [last, golden, alt] = &mut self.slots;
        match h.to_alt {
            Copy2::Last => alt.clone_from(last),
            Copy2::Other => alt.clone_from(golden),
            Copy2::None => {}
        }
        match h.to_golden {
            Copy2::Last => golden.clone_from(last),
            Copy2::Other => golden.clone_from(alt),
            Copy2::None => {}
        }
        for (slot, refresh) in [(last, h.refresh_last), (golden, h.refresh_golden), (alt, h.refresh_alt)] {
            if refresh {
                *slot = Some(frame.clone());
            }
        }
        let show = h.show;
        let mut picture = Picture::new(h, data.to_vec(), frame.buf.clone(), refs, self.map.clone(), self.simd, self.lost);
        picture.charge = Some(self.budget.lent.charge(parsed));
        self.map = picture.after.clone();
        if show {
            self.pool.output.push_back(frame);
        }
        self.pool.push(picture);
    }

    /// Något saknas före nästa paket. Bilder räknas som skadade tills en
    /// nyckelbild har kommit.
    pub fn discontinuity(&mut self) {
        self.lost = true;
    }

    /// Strömmen är slut. `next` väntar sedan in det sista.
    pub fn finish(&mut self) {
        self.pool.finish();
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
}
