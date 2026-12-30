//! Surfaces that are lent to the one that draws, for the GPUs in `surfaces.rs`.
//!
//! The decoder may read a lent surface as a reference, but the surface gets no new picture until
//! the loan is released. The session therefore has as many extra surfaces as there may be loans, and
//! the decoder never runs out. If the loans run out the next picture goes through system memory.
use std::sync::{Arc, Mutex};

use super::pixels::black;
use super::surfaces::{Mapped, Needs, Session, Shared, lock};
use crate::video::{Card, Pixels};

/// How much of the GPU's memory the lent surfaces may take, as in the Vulkan path.
const MEMORY: u64 = 640 << 20;
/// Pictures waiting for their turn, being decoded or drawn. On top of them the stream keeps its references.
pub const OWN: u32 = 12;
/// How many more can be finished in advance.
const AHEAD: usize = 12;

/// How many surfaces may be lent out at once.
pub fn most(needs: &Needs, refs: u32) -> usize {
    let (width, height) = needs.room();
    let bytes = u64::from(width) * u64::from(height) * 3 / 2 * if needs.depth > 8 { 2 } else { 1 };
    ((MEMORY / bytes.max(1)) as usize).clamp(6, refs as usize + OWN as usize + AHEAD)
}

/// How it went to lend out a surface.
pub enum Lend {
    /// The GPU is not done with the picture yet.
    Later,
    /// The picture, once it has got its loan.
    Ready(Box<dyn FnOnce(Loan) -> Arc<dyn Card>>),
    /// It has to go through system memory, and the rest of the stream with it.
    Not(&'static str),
}

/// The surfaces that are lent out right now.
pub struct Lent {
    pub most: usize,
    refs: usize,
    out: Mutex<Vec<usize>>,
    refused: Mutex<Option<&'static str>>,
}

impl Lent {
    pub fn new(most: usize, refs: u32) -> Self {
        Self { most, refs: refs as usize, out: Mutex::default(), refused: Mutex::new(None) }
    }

    pub fn none(why: &'static str) -> Self {
        Self { refused: Mutex::new(Some(why)), ..Self::new(0, 0) }
    }

    pub fn has(&self, surface: usize) -> bool {
        lock(&self.out).contains(&surface)
    }

    pub fn refuse(&self, why: &'static str) {
        *lock(&self.refused) = Some(why);
    }
}

/// A session, seen from the one that has borrowed a surface.
trait Lender: Send + Sync {
    fn back(&self, surface: usize);
    fn pixels(&self, surface: usize) -> Pixels;
    fn spare(&self) -> usize;
}

impl<T: Session> Lender for Shared<T> {
    fn back(&self, surface: usize) {
        lock(&self.lent.out).retain(|&s| s != surface);
    }

    fn pixels(&self, surface: usize) -> Pixels {
        let mut pixels = None;
        let loaded = self.session.load(surface, &mut |m: Mapped| pixels = Some(self.planes(m)));
        loaded.ok().and(pixels).unwrap_or_else(|| black(self.needs.width as usize, self.needs.height as usize, self.needs.depth > 8))
    }

    fn spare(&self) -> usize {
        self.lent.most.saturating_sub(self.lent.refs + OWN as usize)
    }
}

/// A lent surface. The decoder gets it back when the loan is dropped.
pub struct Loan {
    lender: Arc<dyn Lender>,
    surface: usize,
}

impl Drop for Loan {
    fn drop(&mut self) {
        self.lender.back(self.surface);
    }
}

impl Loan {
    pub(super) fn new<T: Session>(shared: &Arc<Shared<T>>, surface: usize) -> Result<Self, &'static str> {
        if let Some(why) = *lock(&shared.lent.refused) {
            return Err(why);
        }
        let mut out = lock(&shared.lent.out);
        if out.len() >= shared.lent.most {
            return Err("the memory on the GPU was not enough for a picture");
        }
        out.push(surface);
        Ok(Self { lender: shared.clone(), surface })
    }

    /// The whole coded picture in system memory. Black when the GPU is gone and the picture with it.
    pub fn pixels(&self) -> Pixels {
        self.lender.pixels(self.surface)
    }

    /// How many finished pictures may wait in advance without the loans running out.
    pub fn spare(&self) -> usize {
        self.lender.spare()
    }
}
