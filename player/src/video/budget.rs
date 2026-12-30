//! How much memory a decoder may take for pictures. A stream can ask for far more than
//! it shows: sixteen references in 8K with full color are several gigabytes out of a few kilobytes.
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

/// Phones and TV boxes have 2 to 4 GB for everything, and the system stops an app that takes
/// too much. 4K in 10 bits took 320 to 550 MB in the test (see docs/ide.md). A 32-bit
/// program cannot reach more than that anywhere else either.
const SMALL: bool = cfg!(any(target_os = "android", target_os = "ios", target_os = "tvos", target_pointer_width = "32"));

/// How many bytes the pictures may take when nobody has said otherwise.
pub const USUAL: usize = if SMALL { 768 << 20 } else { 3 << 30 };

/// The error for a picture that does not fit.
pub const TOO_MUCH: &str = "the picture needs more memory than the decoder may take";

/// The largest picture that is accepted, in luma pixels: 8192x4352, level 6 in HEVC.
pub const MAX_AREA: usize = 35_651_584;

/// Does any decoder accept pictures this large?
pub fn is_size(width: usize, height: usize) -> bool {
    width > 0 && height > 0 && width.saturating_mul(height) <= MAX_AREA
}

/// How many bytes are lent out right now, for one decoder.
#[derive(Clone, Default)]
pub struct Ledger(Arc<AtomicUsize>);

impl Ledger {
    pub fn bytes(&self) -> usize {
        self.0.load(Ordering::Acquire)
    }

    /// Records `bytes` until the returned value is dropped.
    pub fn charge(&self, bytes: usize) -> Charge {
        self.0.fetch_add(bytes, Ordering::AcqRel);
        Charge { ledger: self.clone(), bytes }
    }
}

/// An entry in the ledger.
pub struct Charge {
    ledger: Ledger,
    bytes: usize,
}

impl Drop for Charge {
    fn drop(&mut self) {
        self.ledger.0.fetch_sub(self.bytes, Ordering::AcqRel);
    }
}

/// What a decoder may take, and how it has gone. From two thirds of it fewer pictures are
/// decoded at the same time, and a picture that still does not fit is not decoded.
#[derive(Clone)]
pub struct Budget {
    pub most: usize,
    /// The pictures that somebody holds: the references, those being decoded and those waiting to
    /// be shown or being shown.
    pub lent: Ledger,
    /// Pictures that did not fit.
    pub refused: u64,
}

impl Default for Budget {
    fn default() -> Self {
        Self::new(USUAL)
    }
}

impl Budget {
    pub fn new(most: usize) -> Self {
        Self { most, lent: Ledger::default(), refused: 0 }
    }

    /// Makes sure that `need` more bytes fit, if necessary by waiting for pictures in
    /// progress. `fewer` waits until one of them is finished, and is false when there are already at
    /// most as many as it was told. `shrink` releases what is free down to that many bytes.
    pub fn make_room(&self, need: usize, mut fewer: impl FnMut(usize) -> bool, shrink: impl FnOnce(usize)) -> Result<(), &'static str> {
        let roomy = self.most / 3 * 2;
        let over = |limit: usize| self.lent.bytes().saturating_add(need) > limit;
        // One picture may be in progress next to the new one as long as possible, so that the threads
        // have work also when one picture is not enough for all of them.
        while over(roomy) && fewer(1) {}
        while over(self.most) && fewer(0) {}
        // What is free counts toward the same space.
        shrink(roomy.saturating_sub(self.lent.bytes()));
        if over(self.most) { Err(TOO_MUCH) } else { Ok(()) }
    }
}

/// Releases the oldest free ones until at most `most` bytes are left. Gives how many are left.
pub fn shrink<T>(free: &mut Vec<T>, most: usize, size: impl Fn(&T) -> usize) -> usize {
    let mut bytes: usize = free.iter().map(&size).sum();
    let mut gone = 0;
    while bytes > most && gone < free.len() {
        bytes -= size(&free[gone]);
        gone += 1;
    }
    free.drain(..gone);
    bytes
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn farre_pa_en_gang_innan_nagot_nekas() {
        let budget = Budget::new(900);
        let mut running: Vec<Charge> = (0..4).map(|_| budget.lent.charge(200)).collect();
        let mut asked = Vec::new();
        let mut free = usize::MAX;
        let mut fewer = |least: usize| {
            asked.push(least);
            running.len() > least && { running.pop(); true }
        };
        // 800 and 200 more is over 600: two have to finish, so that 400 and 200 fit.
        assert_eq!(budget.make_room(200, &mut fewer, |most| free = most), Ok(()));
        assert_eq!((budget.lent.bytes(), free), (400, 200));
        // One may be in progress as long as the ceiling holds, and none when it does not.
        assert_eq!(budget.make_room(600, &mut fewer, drop), Ok(()));
        assert_eq!(budget.lent.bytes(), 200);
        assert_eq!(budget.make_room(900, &mut fewer, drop), Ok(()));
        let _held = budget.lent.charge(1);
        assert_eq!(budget.make_room(900, &mut fewer, drop), Err(TOO_MUCH));
        assert_eq!(budget.make_room(usize::MAX, &mut fewer, drop), Err(TOO_MUCH));
        assert_eq!(asked, [1, 1, 1, 1, 1, 0, 1, 0, 1, 0]);
    }

    #[test]
    fn det_aldsta_lediga_slapps_forst() {
        let mut free = vec![5, 4, 3];
        assert_eq!((shrink(&mut free, 7, |n| *n), &free[..]), (7, &[4, 3][..]));
        assert_eq!((shrink(&mut free, 0, |n| *n), free.len()), (0, 0));
    }
}
