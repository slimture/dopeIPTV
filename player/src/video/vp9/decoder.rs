//! The decoder: packets in, pictures out in the order they are to be shown.
use std::sync::Arc;

use crate::demux::ColourInfo;
use crate::video::budget::Budget;

use super::frame::{Format, Frame, FrameBuf, Recycler};
use super::header::{ColourSpace, Fault, Header, Parsed, State};
use super::pool::{Pool, Waker};
use super::simd::Simd;
use super::work::{Entropy, Picture, Slot};

/// A slot for a picture that others refer to.
#[derive(Clone)]
struct Held {
    frame: Frame,
    /// Data has been missing since it came, so the stream may have meant another.
    stale: bool,
}

/// The previous picture, for what is inherited between pictures.
#[derive(Clone, Copy)]
struct Last {
    size: (usize, usize),
    shown: bool,
    key: bool,
}

/// Decodes VP9 in software. A packet is what is in one block in
/// Matroska or one sample in MP4: a picture, or several in a superframe.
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
    /// What the file says about the colors. Goes with the pictures that come after.
    pub described: Option<ColourInfo>,
    /// Pictures that could not be decoded: broken, or referring to pictures
    /// that never came.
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
        let (frames, whole) = superframe(data);
        for part in frames {
            self.frame(&data[part], pts);
        }
        if !whole {
            self.lose();
        }
    }

    /// A picture that is already extracted from the packet.
    pub(crate) fn push_frame(&mut self, data: &[u8], pts: Option<u64>) {
        self.frame(data, pts);
    }

    /// Something is missing before the next packet. Pictures are counted as damaged until a
    /// key frame has come.
    pub fn discontinuity(&mut self) {
        for held in self.slots.iter_mut().flatten() {
            held.stale = true;
        }
        self.lost = true;
    }

    /// The stream is over. `next` then waits for what is left.
    pub fn finish(&mut self) {
        self.pool.finish();
    }

    /// This many pictures are waiting to be fetched, finished or not.
    pub(crate) fn waiting(&self) -> usize {
        self.pool.output.len()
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
            // The old ones that should have been replaced must not block those to come.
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

/// Before the first picture.
fn first() -> Slot {
    let slot = Slot::default();
    let _ = slot.set(Entropy::default());
    slot
}

/// Can the pictures in the packet be decoded? None when none of them stands on its own.
pub fn verdict(data: &[u8]) -> Option<Result<(), &'static str>> {
    superframe(data).0.into_iter().find_map(|part| match State::default().parse(&data[part], &[None; 8]) {
        Ok(Parsed::Frame(header)) if header.key => Some(Ok(())),
        Err(Fault::Unsupported(why)) => Some(Err(why)),
        _ => None,
    })
}

/// The pictures in a packet (annex B), and whether the index could be followed.
pub(super) fn superframe(data: &[u8]) -> (Vec<std::ops::Range<usize>>, bool) {
    let whole = |ok| (std::iter::once(0..data.len()).filter(|part| !part.is_empty()).collect(), ok);
    let Some(&last) = data.last() else { return whole(true) };
    if last & 0xe0 != 0xc0 {
        return whole(true);
    }
    let (count, bytes) = (usize::from(last & 7) + 1, usize::from(last >> 3 & 3) + 1);
    let index = 2 + count * bytes;
    if data.len() == 1 {
        // A lone marker, which the encoder writes instead of nothing.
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

/// Only for those who want to know what is coming: the shape of the next picture.
pub fn describe(data: &[u8]) -> Option<(Format, ColourSpace, bool)> {
    let part = superframe(data).0.into_iter().next()?;
    match State::default().parse(&data[part], &[None; 8]) {
        Ok(Parsed::Frame(h)) => Some((h.format, h.colour, h.full_range)),
        _ => None,
    }
}
