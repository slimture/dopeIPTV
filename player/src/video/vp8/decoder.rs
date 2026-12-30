//! The decoder: packets in, pictures out in the order they come.
use std::sync::Arc;

use super::header::{Copy2, Fault, State};
use super::work::{Map, Picture, Slot};
use crate::demux::ColourInfo;
use crate::video::budget::Budget;
use crate::video::vp9::frame::{Format, Frame, Recycler};
use crate::video::vp9::pool::{Pool, Waker};
use crate::video::vp9::{ColourSpace, Simd};

/// Decodes VP8 in software. One packet is one picture. Used exactly like
/// the VP9 decoder, and gives the same kind of pictures.
pub struct Decoder {
    state: State,
    /// The previous picture, golden and altref.
    slots: [Option<Frame>; 3],
    map: Slot,
    /// Something is missing since the latest key frame. The probabilities carry over
    /// from picture to picture, so everything may be wrong until the next one.
    lost: bool,
    recycler: Arc<Recycler>,
    pub(in crate::video) budget: Budget,
    pool: Pool<Picture>,
    simd: Simd,
    /// What the file says about the colors. Goes with the pictures that come after.
    pub described: Option<ColourInfo>,
    /// Pictures that could not be decoded.
    pub dropped: u64,
    /// The latest thing in the stream that we do not support.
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

    /// With one thread everything is done in `push`. With more it is done on the side, and
    /// several pictures at once.
    pub fn set_threads(&mut self, threads: usize) {
        self.pool.set_threads(threads);
    }

    /// For tests: compute in a certain way.
    pub fn set_simd(&mut self, simd: Simd) {
        self.simd = simd;
    }

    /// Called from another thread when a picture has been finished.
    pub fn set_waker(&mut self, waker: Waker) {
        self.pool.set_waker(waker);
    }

    /// A packet. If there is already a full load of work, it waits on the spot.
    pub fn push(&mut self, data: &[u8], pts: Option<u64>) {
        // An empty packet means that the picture is unchanged.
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
            // The only one there is (9.2).
            colour: ColourSpace::Bt601,
            full_range: false,
            described: self.described,
        };
        let refs = self.slots.each_ref().map(|slot| slot.as_ref().map(|frame| frame.buf.clone()));
        // 9.7. Altref is swapped first, as libvpx does when both swap with each other.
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

    /// Something is missing before the next packet. Pictures are counted as damaged until a
    /// key frame has come.
    pub fn discontinuity(&mut self) {
        self.lost = true;
    }

    /// The stream is over. `next` then waits for what is left.
    pub fn finish(&mut self) {
        self.pool.finish();
    }

    /// Is there a picture to fetch without waiting?
    pub fn ready(&self) -> bool {
        self.pool.ready()
    }

    /// The next picture, if it is finished.
    pub fn poll(&mut self) -> Option<Frame> {
        if self.ready() { self.next() } else { None }
    }

    /// The next picture. Waits if it is on its way.
    #[allow(clippy::should_implement_trait)]
    pub fn next(&mut self) -> Option<Frame> {
        self.pool.next()
    }
}
